import { STAT_LIST, state } from "./state.js";
import { $, esc, avatarHtml, equipIcoHtml, computeRunRecords, noteTierName, attrTierBadgeHtml, triggerTempClass, hasSubstantialContent, setSoftLoading, swapContentSmoothly, renderErrorRetryHtml } from "./utils.js";
import { apiGet } from "./api.js";
import {
  getPendingCelebrationsForRun,
  consumePendingKeys,
  computeHistoricalHandoff,
  formatHandoffSummary,
  renderCelebrationStampHtml,
  burstCelebration,
  triggerStampPop,
  bindStampReplayButtons,
} from "./celebrations.js";

const RUN_FOLD_PREF_KEY = "lqsn_dash_run_folds_v1";

function loadRunFoldPrefs() {
  try {
    const raw = localStorage.getItem(RUN_FOLD_PREF_KEY);
    const parsed = raw ? JSON.parse(raw) : null;
    return parsed && typeof parsed === "object" ? parsed : {};
  } catch (_) {
    return {};
  }
}

function saveRunFoldPref(key, isOpen) {
  try {
    const prefs = loadRunFoldPrefs();
    prefs[key] = Boolean(isOpen);
    localStorage.setItem(RUN_FOLD_PREF_KEY, JSON.stringify(prefs));
  } catch (_) {}
}

function getRunChapterId(r) {
  if (!r) return 5;
  const ch = Number(r.chapter_cfg_id || 0);
  if (ch === 6 || ch === 7 || ch === 5) return ch;
  return r.is_blizzard ? 6 : 5;
}

function isBlizzardRun(r) {
  if (!r) return false;
  if (r.is_blizzard === true) return true;
  const ch = Number(r.chapter_cfg_id || 0);
  return ch === 6 || ch === 7;
}

function getRunModeLabel(r) {
  if (r && typeof r.mode_label === "string" && r.mode_label.trim()) {
    return r.mode_label.trim();
  }
  const ch = getRunChapterId(r);
  if (ch === 6) return "雪原大师";
  if (ch === 7) return "雪原普通";
  return "东部";
}

function getBlizzardBuildings(r) {
  const byMat = (r && r.building_levels_by_mat && typeof r.building_levels_by_mat === "object")
    ? r.building_levels_by_mat
    : {};
  const byId = (r && r.building_levels && typeof r.building_levels === "object")
    ? r.building_levels
    : {};
  const ch = getRunChapterId(r);
  const courtFallback = ch === 7 ? (byId["5"] ?? byId[5]) : (byId["2"] ?? byId[2]);
  const dinerFallback = ch === 7 ? (byId["6"] ?? byId[6]) : (byId["3"] ?? byId[3]);
  const campFallback = ch === 7 ? (byId["7"] ?? byId[7]) : (byId["4"] ?? byId[4]);

  const court = Number(byMat["23"] ?? byMat[23] ?? courtFallback ?? 0);
  const diner = Number(byMat["22"] ?? byMat[22] ?? dinerFallback ?? 0);
  const camp = Number(byMat["21"] ?? byMat[21] ?? campFallback ?? 0);
  const total = Number(r && r.building_total_level != null
    ? r.building_total_level
    : (byId["1"] ?? byId[1] ?? Math.floor((court + diner + camp) / 3)));

  return {
    court,
    diner,
    camp,
    total,
    hasAny: court > 0 || diner > 0 || camp > 0 || total > 0,
  };
}

function formatTempC(temp) {
  if (temp === null || temp === undefined || temp === "") return "—";
  const n = Number(temp);
  if (Number.isNaN(n)) return "—";
  return `${Math.round(n)}°C`;
}

function getTempTierInfo(temp, explicitTier = "") {
  const raw = String(explicitTier || "").trim();
  const low = raw.toLowerCase();
  const n = (temp !== null && temp !== undefined && temp !== "" && !Number.isNaN(Number(temp)))
    ? Number(temp)
    : null;
  if (low === "extreme_cold" || raw.includes("极") || (n !== null && n <= -31)) {
    return { cls: "is-extreme", shortTag: "极", label: "极寒" };
  }
  if (low === "severe_cold" || raw.includes("严") || raw.includes("冰") || (n !== null && n <= -21)) {
    return { cls: "is-severe", shortTag: "严", label: "严寒" };
  }
  if (n !== null && n > -10) {
    return { cls: "is-safe", shortTag: "", label: "安全" };
  }
  if (low === "cold" || low === "frost" || raw.includes("寒") || raw.includes("霜") || (n !== null && n <= -10)) {
    return { cls: "is-frost", shortTag: "", label: "寒冷" };
  }
  if (low === "normal" || low === "warm" || low === "safe" || raw.includes("温") || raw.includes("安")) {
    return { cls: "is-safe", shortTag: "", label: "安全" };
  }
  return { cls: "is-frost", shortTag: "", label: "" };
}

function getBlizzardStats(r) {
  const events = Array.isArray(r && r.blizzard_events) ? r.blizzard_events : [];
  const total = Number(r && r.blizzard_total_count != null ? r.blizzard_total_count : events.length);
  const pass = Number(
    r && r.blizzard_pass_count != null
      ? r.blizzard_pass_count
      : events.filter((e) => Number(e && e.result) >= 1).length
  );
  const great = Number(
    r && r.blizzard_great_count != null
      ? r.blizzard_great_count
      : events.filter((e) => Number(e && e.result) >= 2).length
  );
  const fail = Number(
    r && r.blizzard_fail_count != null
      ? r.blizzard_fail_count
      : events.filter((e) => Number(e && e.result) === 0).length
  );
  return { events, total, pass, great, fail };
}

function renderCollapsibleRunPanel({ foldKey, title, summaryText, bodyHtml, isOpen }) {
  if (!bodyHtml) {
    return `
      <section class="panel run-fold-panel run-fold-panel-static">
        <div class="run-fold-summary run-fold-summary-static">
          <div class="run-fold-left">
            <span class="panel-title run-fold-title">${esc(title)}</span>
            <span class="run-fold-meta">${esc(summaryText)}</span>
          </div>
        </div>
      </section>
    `;
  }
  return `
    <details class="panel run-fold-panel" data-fold-key="${esc(foldKey)}"${isOpen ? " open" : ""}>
      <summary class="run-fold-summary">
        <div class="run-fold-left">
          <span class="panel-title run-fold-title">${esc(title)}</span>
          <span class="run-fold-meta">${esc(summaryText)}</span>
        </div>
        <span class="run-fold-toggle" aria-hidden="true">
          <span class="run-fold-toggle-txt"></span>
          <svg class="run-fold-chevron" viewBox="0 0 16 16" width="14" height="14">
            <path fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" d="M4 6l4 4 4-4"/>
          </svg>
        </span>
      </summary>
      <div class="run-fold-body">
        ${bodyHtml}
      </div>
    </details>
  `;
}

export function noteEggIconSvg(kind) {
  if (kind === "picked") {
    // 实心笔记 + 右上角闪耀星芒
    return (
      '<svg class="note-egg-svg" viewBox="0 0 18 18" width="14" height="14" aria-hidden="true">' +
      '<path fill="currentColor" d="M3.2 2.8A1.6 1.6 0 0 1 4.8 1.2h6.1c.9 0 1.6.7 1.6 1.6v11.6a1.4 1.4 0 0 1-1.4 1.4H4.8a1.6 1.6 0 0 1-1.6-1.6V2.8Z"/>' +
      '<path fill="none" stroke="var(--surface, #fff)" stroke-width="1.3" stroke-linecap="round" d="M5.6 5.4h4.2M5.6 8.2h4.2M5.6 11h2.6"/>' +
      '<path fill="currentColor" d="M14.3 1.2l.55 1.65 1.65.55-1.65.55-.55 1.65-.55-1.65-1.65-.55 1.65-.55.55-1.65Z"/>' +
      '</svg>'
    );
  }
  if (kind === "missed") {
    // 实心笔记 + 右上角感叹号
    return (
      '<svg class="note-egg-svg" viewBox="0 0 18 18" width="14" height="14" aria-hidden="true">' +
      '<path fill="currentColor" d="M3.2 2.8A1.6 1.6 0 0 1 4.8 1.2h6.1c.9 0 1.6.7 1.6 1.6v11.6a1.4 1.4 0 0 1-1.4 1.4H4.8a1.6 1.6 0 0 1-1.6-1.6V2.8Z"/>' +
      '<path fill="none" stroke="var(--surface, #fff)" stroke-width="1.3" stroke-linecap="round" d="M5.6 5.4h4.2M5.6 8.2h4.2M5.6 11h2.6"/>' +
      '<path fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" d="M14.8 2.2v3.3"/>' +
      '<circle cx="14.8" cy="7.6" r="1.05" fill="currentColor"/>' +
      '</svg>'
    );
  }
  if (kind === "none") {
    // 空心浅灰笔记 + 斜杠
    return (
      '<svg class="note-egg-svg" viewBox="0 0 18 18" width="14" height="14" aria-hidden="true">' +
      '<rect x="3.4" y="2.2" width="10.2" height="13.4" rx="1.6" fill="none" stroke="currentColor" stroke-width="1.4"/>' +
      '<path fill="none" stroke="currentColor" stroke-width="1.2" stroke-linecap="round" d="M6 5.8h4.8M6 8.6h4.2M6 11.4h3"/>' +
      '<path fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" d="M2.2 15.2L15.4 2.4"/>' +
      '</svg>'
    );
  }
  // 旧归档未统计：虚线笔记 + 问号
  return (
    '<svg class="note-egg-svg" viewBox="0 0 18 18" width="14" height="14" aria-hidden="true">' +
    '<rect x="3.4" y="2.2" width="10.2" height="13.4" rx="1.6" fill="none" stroke="currentColor" stroke-width="1.3" stroke-dasharray="2.2 1.8"/>' +
    '<text x="8.5" y="11.6" text-anchor="middle" font-size="8.5" font-weight="700" fill="currentColor">?</text>' +
    '</svg>'
  );
}

export function renderNoteEggBadge(r, compact) {
  const seen = r && r.note_egg_seen;
  const seenCnt = Number((r && r.note_egg_seen_count) || 0);
  const pickedCnt = Number((r && r.note_egg_picked_count) || 0);
  const rounds = Array.isArray(r && r.note_egg_rounds) ? r.note_egg_rounds : [];
  const rTxt = rounds.length ? `（出现在 ${rounds.map((x) => "R" + x).join("、")}）` : "";
  if (seen === true) {
    if (pickedCnt > 0) {
      const cntS = seenCnt > 1 ? `×${seenCnt}` : "";
      const tip = `本局扭蛋刷出笔记继承彩蛋 ${seenCnt || 1} 次，已抽取 ${pickedCnt} 次${rTxt}`;
      if (compact) {
        const sup = seenCnt > 1 ? `<span class="note-egg-cnt">${seenCnt}</span>` : "";
        return `<span class="note-egg-icon-badge is-picked" title="${esc(tip)}" aria-label="${esc(tip)}">${noteEggIconSvg("picked")}${sup}</span>`;
      }
      return `<span class="badge badge-purple badge-with-icon" title="${esc(tip)}">${noteEggIconSvg("picked")}<span>出笔记继承彩蛋${cntS ? " " + cntS : ""}</span></span>`;
    }
    const tip = `本局扭蛋刷出笔记继承彩蛋 ${seenCnt || 1} 次，但未抽取${rTxt}`;
    if (compact) {
      return `<span class="note-egg-icon-badge is-missed" title="${esc(tip)}" aria-label="${esc(tip)}">${noteEggIconSvg("missed")}</span>`;
    }
    return `<span class="badge badge-orange badge-with-icon" title="${esc(tip)}">${noteEggIconSvg("missed")}<span>出笔记继承彩蛋(未抽)</span></span>`;
  }
  if (seen === false) {
    const tip = "本局扭蛋未刷出笔记继承彩蛋";
    if (compact) {
      return `<span class="note-egg-icon-badge is-none" title="${esc(tip)}" aria-label="${esc(tip)}">${noteEggIconSvg("none")}</span>`;
    }
    return `<span class="badge badge-muted badge-with-icon" title="${esc(tip)}">${noteEggIconSvg("none")}<span>未出笔记继承彩蛋</span></span>`;
  }
  const tip = "旧归档未统计笔记继承彩蛋，点击「同步日志」可补齐";
  if (compact) {
    return `<span class="note-egg-icon-badge is-unknown" title="${esc(tip)}" aria-label="${esc(tip)}">${noteEggIconSvg("unknown")}</span>`;
  }
  return `<span class="badge badge-muted badge-with-icon" title="${esc(tip)}">${noteEggIconSvg("unknown")}<span>笔记继承未统计</span></span>`;
}

function formatRunTimeRange(d) {
  const s = String((d && d.started_at) || "").trim();
  const e = String((d && d.ended_at) || "").trim();
  const sHm = s.length >= 11 ? s.slice(0, 11) : "";
  const eHm = e.length >= 11 ? e.slice(0, 11) : "";
  if (sHm && eHm) {
    if (sHm === eHm) return eHm;
    if (sHm.slice(0, 5) === eHm.slice(0, 5)) {
      return `${sHm} → ${eHm.slice(6)}`;
    }
    return `${sHm} → ${eHm}`;
  }
  return (d && d.date_label) || "";
}

const RUNS_LIST_BATCH_SIZE = 45;

let _renderedRunIds = [];
let _runsListFull = [];
let _runsListRecords = null;
let _runsListFilterKey = "";
let _runsListLimit = RUNS_LIST_BATCH_SIZE;
let _runsListShownCount = 0;
let _runItemElById = new Map();
let _activeRunItemEl = null;
let _runCacheGen = 0;
const _runDetailInFlight = new Map();
let _hoverPrefetchTimer = null;
let _lastHoverRid = "";
let _idlePrefetchTimer = null;
let _idlePrefetchCbId = null;
let _prefetchRunToken = 0;

export function cancelRunsPrefetch() {
  _prefetchRunToken += 1;
  if (_hoverPrefetchTimer !== null) {
    clearTimeout(_hoverPrefetchTimer);
    _hoverPrefetchTimer = null;
  }
  _lastHoverRid = "";
  if (_idlePrefetchTimer !== null) {
    clearTimeout(_idlePrefetchTimer);
    _idlePrefetchTimer = null;
  }
  if (_idlePrefetchCbId !== null && typeof window.cancelIdleCallback === "function") {
    try {
      window.cancelIdleCallback(_idlePrefetchCbId);
    } catch (_) {}
    _idlePrefetchCbId = null;
  }
}

export function clearRunDetailCache() {
  _runCacheGen += 1;
  cancelRunsPrefetch();
  state.runDetailCache = {};
  _runDetailInFlight.clear();
}

function _updateCompareHeaderUI() {
  const cLen = state.compareIds.length;
  const hintEl = $("compare-hint");
  if (hintEl) {
    hintEl.textContent =
      cLen === 0 ? "勾选 2 局可对比" :
      cLen === 1 ? "已选 1 局，再勾 1 局" :
      "正在对比 2 局";
  }
  const clearBtn = $("btn-clear-compare");
  if (clearBtn) clearBtn.classList.toggle("hidden", cLen === 0);
}

export function syncRunsListSelectionState() {
  const listEl = $("runs-list");
  if (!listEl) return;
  _updateCompareHeaderUI();
  const nextActiveEl = (state.compareIds.length < 2 && state.selectedRunId)
    ? (_runItemElById.get(state.selectedRunId) || null)
    : null;
  if (_activeRunItemEl && _activeRunItemEl !== nextActiveEl) {
    _activeRunItemEl.classList.remove("active");
  }
  if (nextActiveEl) {
    nextActiveEl.classList.add("active");
  }
  _activeRunItemEl = nextActiveEl;

  const cmpSet = new Set(state.compareIds);
  listEl.querySelectorAll(".cmp-chk:checked").forEach((chk) => {
    if (!cmpSet.has(chk.dataset.rid)) {
      chk.checked = false;
    }
  });
  for (const rid of cmpSet) {
    const item = _runItemElById.get(rid);
    const chk = item ? item.querySelector(".cmp-chk") : null;
    if (chk && !chk.checked) chk.checked = true;
  }
}

function _renderRunItemHtml(r, rec) {
  const isActive = state.compareIds.length < 2 && state.selectedRunId === r.run_id;
  const isChecked = state.compareIds.includes(r.run_id);
  const isRecord = rec.posBestIds.has(r.run_id) || rec.charBestIds.has(r.run_id);
  const isBlizz = isBlizzardRun(r);
  const bld = isBlizz ? getBlizzardBuildings(r) : null;
  const timeLabel = r.time_estimated && Number(r.run_index || 0) > 1
    ? `${r.date_label} #${r.run_index}`
    : r.date_label;
  const timeTip = r.ended_at || r.started_at
    ? `第 ${r.seq_no} 局 · ${formatRunTimeRange(r)}`
    : `第 ${r.seq_no} 局 · 旧归档按日志时间排序`;
  const subRight = isBlizz
    ? `吻合 ${Number(r.coach_match_pct || 0).toFixed(0)}% · 球${bld.court}/餐${bld.diner}/营${bld.camp}`
    : `吻合 ${Number(r.coach_match_pct || 0).toFixed(0)}% · T15 ${r.crit_maxed_by_t15}/${r.crit_equip_total}`;
  return `
    <div class="run-item ${isActive ? "active" : ""}" data-rid="${esc(r.run_id)}">
      <input type="checkbox" class="cmp-chk" data-rid="${esc(r.run_id)}" ${isChecked ? "checked" : ""} title="勾选加入双局对比" aria-label="勾选 ${esc(r.main_name)} ${r.final_rank} 加入对比" />
      ${avatarHtml(r.main_head, r.main_name, "avatar-sm")}
      <div class="run-item-info">
        <div class="run-item-top">
          <span class="run-item-name">${esc(r.main_name)} <span class="run-item-pos">${esc(r.main_pos)}</span></span>
          <span class="run-item-right">
            ${renderNoteEggBadge(r, true)}
            <span class="run-item-score num ${isRecord ? "is-record" : ""}">${Number(r.final_rank || 0).toLocaleString()}</span>
          </span>
        </div>
        <div class="run-item-sub">
          <span title="${esc(timeTip)}">${esc(timeLabel)}</span>
          <span>${esc(subRight)}</span>
        </div>
      </div>
    </div>
  `;
}

function _renderRunsLoadMoreHtml(remaining) {
  if (remaining <= 0) return "";
  return `<div class="runs-load-more-wrap"><button type="button" class="runs-load-more-btn" data-action="load-more-runs">加载更多（剩余 ${remaining} 局）</button></div>`;
}

function _appendMoreRuns(listEl) {
  if (!listEl || !_runsListRecords) return;
  const total = _runsListFull.length;
  if (_runsListShownCount >= total) return;
  const nextCount = Math.min(total, _runsListShownCount + RUNS_LIST_BATCH_SIZE);
  _runsListLimit = Math.max(_runsListLimit, nextCount);
  const oldMore = listEl.querySelector(".runs-load-more-wrap");
  if (oldMore) oldMore.remove();
  const slice = _runsListFull.slice(_runsListShownCount, nextCount);
  if (slice.length) {
    const html = slice.map((r) => _renderRunItemHtml(r, _runsListRecords)).join("");
    listEl.insertAdjacentHTML("beforeend", html);
    const items = listEl.querySelectorAll(".run-item");
    for (let i = _runsListShownCount; i < items.length; i++) {
      const el = items[i];
      const rid = el.dataset ? el.dataset.rid : "";
      if (!rid) continue;
      _runItemElById.set(rid, el);
      if (el.classList.contains("active")) {
        _activeRunItemEl = el;
      }
    }
  }
  _runsListShownCount = nextCount;
  const remaining = total - _runsListShownCount;
  if (remaining > 0) {
    listEl.insertAdjacentHTML("beforeend", _renderRunsLoadMoreHtml(remaining));
  }
}

function _ensureRunsListDelegation(listEl) {
  if (!listEl || listEl.dataset.runsDelegated === "1") return;
  listEl.dataset.runsDelegated = "1";

  listEl.addEventListener("click", (e) => {
    const moreBtn = e.target && e.target.closest ? e.target.closest('[data-action="load-more-runs"]') : null;
    if (moreBtn) {
      e.preventDefault();
      _appendMoreRuns(listEl);
      return;
    }
    if (e.target && e.target.closest && e.target.closest(".cmp-chk")) return;
    const item = e.target && e.target.closest ? e.target.closest(".run-item") : null;
    if (!item || !item.dataset.rid) return;
    const rid = item.dataset.rid;
    if (state.compareIds.length >= 2) {
      state.compareIds = [];
    }
    selectRun(rid);
  });

  listEl.addEventListener("scroll", () => {
    if (_runsListShownCount >= _runsListFull.length) return;
    if (listEl.scrollHeight - listEl.scrollTop - listEl.clientHeight < 140) {
      _appendMoreRuns(listEl);
    }
  }, { passive: true });

  listEl.addEventListener("change", (e) => {
    const chk = e.target && e.target.closest ? e.target.closest(".cmp-chk") : null;
    if (!chk || !chk.dataset.rid) return;
    e.stopPropagation();
    const rid = chk.dataset.rid;
    if (chk.checked) {
      if (state.compareIds.length >= 2) {
        state.compareIds.shift();
      }
      if (!state.compareIds.includes(rid)) state.compareIds.push(rid);
    } else {
      state.compareIds = state.compareIds.filter((x) => x !== rid);
    }
    syncRunsListSelectionState();
    if (state.compareIds.length === 2) {
      renderRunCompare(state.compareIds[0], state.compareIds[1]);
    } else if (state.selectedRunId) {
      selectRun(state.selectedRunId);
    }
  });

  listEl.addEventListener("pointerover", (e) => {
    if (!state.online) return;
    const item = e.target && e.target.closest ? e.target.closest(".run-item") : null;
    const rid = item && item.dataset ? item.dataset.rid : "";
    if (!rid || rid === _lastHoverRid) return;
    _lastHoverRid = rid;
    if (state.runDetailCache[rid] || _runDetailInFlight.has(rid)) return;
    if (_hoverPrefetchTimer !== null) clearTimeout(_hoverPrefetchTimer);
    _hoverPrefetchTimer = setTimeout(() => {
      _hoverPrefetchTimer = null;
      if (_lastHoverRid === rid) {
        prefetchRunDetail(rid);
      }
    }, 40);
  });

  listEl.addEventListener("pointerleave", () => {
    _lastHoverRid = "";
    if (_hoverPrefetchTimer !== null) {
      clearTimeout(_hoverPrefetchTimer);
      _hoverPrefetchTimer = null;
    }
  });

  listEl.addEventListener("focusin", (e) => {
    if (!state.online) return;
    const item = e.target && e.target.closest ? e.target.closest(".run-item") : null;
    const rid = item && item.dataset ? item.dataset.rid : "";
    if (rid) prefetchRunDetail(rid);
  });
}

export function renderRunsList() {
  const ov = state.overview;
  if (!ov) return;
  const rec = computeRunRecords(ov);
  const kw = state.runSearch.trim().toLowerCase();
  const chFilter = String(state.runChapter || "");
  const list = ov.runs
    .slice()
    .filter((r) => {
      if (state.runChar && r.main_name !== state.runChar) return false;
      if (chFilter === "blizzard" && !isBlizzardRun(r)) return false;
      if (chFilter === "6" && getRunChapterId(r) !== 6) return false;
      if (chFilter === "7" && getRunChapterId(r) !== 7) return false;
      if (chFilter === "5" && isBlizzardRun(r)) return false;
      if (kw) {
        const modeLbl = getRunModeLabel(r);
        const scenarioKw = isBlizzardRun(r)
          ? `雪原 ${modeLbl} ${r.witch_burst_triggered ? "雪灯祭" : ""}`
          : `东部 ${modeLbl}`;
        const hay = `${r.main_name} ${r.lineup} ${r.date_label} ${r.started_at || ""} ${r.ended_at || ""} #${r.seq_no} ${r.final_rank} ${scenarioKw}`.toLowerCase();
        if (!hay.includes(kw)) return false;
      }
      return true;
    });
  if (state.runSortByRank) {
    list.sort((a, b) => (b.final_rank - a.final_rank) || (b.seq_no - a.seq_no));
  } else {
    list.sort((a, b) => b.seq_no - a.seq_no);
  }

  const filterKey = `${kw}|${chFilter}|${state.runChar || ""}|${state.runSortByRank ? 1 : 0}`;
  if (filterKey !== _runsListFilterKey) {
    _runsListFilterKey = filterKey;
    _runsListLimit = RUNS_LIST_BATCH_SIZE;
  }

  // 若当前选中局或对比勾选局位于首批之外，自动扩展批次以保证高亮/勾选状态完整可见
  const mustShowIds = [state.selectedRunId, ...(state.compareIds || [])].filter(Boolean);
  for (const targetId of mustShowIds) {
    const idx = list.findIndex((r) => r.run_id === targetId);
    if (idx >= _runsListLimit) {
      _runsListLimit = Math.ceil((idx + 1) / RUNS_LIST_BATCH_SIZE) * RUNS_LIST_BATCH_SIZE;
    }
  }

  _runsListFull = list;
  _runsListRecords = rec;
  _renderedRunIds = list.map((r) => r.run_id);
  _updateCompareHeaderUI();

  const listEl = $("runs-list");
  if (!listEl) return;
  _ensureRunsListDelegation(listEl);

  const visibleCount = Math.min(list.length, Math.max(RUNS_LIST_BATCH_SIZE, _runsListLimit));
  _runsListShownCount = visibleCount;
  const visibleSlice = list.slice(0, visibleCount);
  const remaining = list.length - visibleCount;

  listEl.innerHTML = visibleSlice.length
    ? visibleSlice.map((r) => _renderRunItemHtml(r, rec)).join("") + _renderRunsLoadMoreHtml(remaining)
    : '<div class="empty-state">无匹配对局</div>';

  _runItemElById = new Map();
  _activeRunItemEl = null;
  for (const child of listEl.children) {
    const rid = child.dataset ? child.dataset.rid : "";
    if (!rid) continue;
    _runItemElById.set(rid, child);
    if (child.classList.contains("active")) {
      _activeRunItemEl = child;
    }
  }
}

export async function fetchRunDetail(runId) {
  if (!runId) return null;
  if (state.runDetailCache[runId]) return state.runDetailCache[runId];
  if (state.online) {
    const inflight = _runDetailInFlight.get(runId);
    if (inflight) return inflight;
    const gen = _runCacheGen;
    const req = apiGet("/api/run/" + encodeURIComponent(runId))
      .then((data) => {
        if (gen === _runCacheGen && data) {
          state.runDetailCache[runId] = data;
        }
        return data;
      })
      .finally(() => {
        if (_runDetailInFlight.get(runId) === req) {
          _runDetailInFlight.delete(runId);
        }
      });
    _runDetailInFlight.set(runId, req);
    return req;
  }
  const fallback = (state.overview.runs || []).find((r) => r.run_id === runId);
  return fallback ? Object.assign({ has_archive: false }, fallback) : null;
}

export function prefetchRunDetail(runId) {
  if (!state.online || !runId) return;
  if (state.runDetailCache[runId] || _runDetailInFlight.has(runId)) return;
  fetchRunDetail(runId).catch(() => null);
}

export function scheduleRunsPrefetch(anchorRunId = null, maxCount = 6) {
  if (!state.online || state.view !== "runs") return;
  const ids = _renderedRunIds.length
    ? _renderedRunIds
    : ((state.overview && state.overview.runs) || []).slice().reverse().map((r) => r.run_id);
  if (!ids.length) return;

  const anchor = anchorRunId || state.selectedRunId || ids[0];
  const anchorIdx = ids.indexOf(anchor);
  const candidates = [];
  if (anchorIdx >= 0) {
    const offsets = [1, 2, -1, 3, 4, -2, 5, 6];
    for (const off of offsets) {
      const idx = anchorIdx + off;
      if (idx >= 0 && idx < ids.length) candidates.push(ids[idx]);
    }
  } else {
    for (let i = 0; i < Math.min(maxCount, ids.length); i++) {
      candidates.push(ids[i]);
    }
  }
  const queue = candidates
    .filter((rid) => rid && !state.runDetailCache[rid] && !_runDetailInFlight.has(rid))
    .slice(0, maxCount);
  if (!queue.length) return;

  cancelRunsPrefetch();
  const token = _prefetchRunToken;
  const startBatch = async () => {
    _idlePrefetchCbId = null;
    if (token !== _prefetchRunToken || !state.online || state.view !== "runs") return;
    for (let i = 0; i < queue.length; i += 2) {
      if (token !== _prefetchRunToken || !state.online || state.view !== "runs") return;
      const chunk = queue.slice(i, i + 2).filter((rid) => !state.runDetailCache[rid] && !_runDetailInFlight.has(rid));
      if (chunk.length) {
        await Promise.all(chunk.map((rid) => fetchRunDetail(rid).catch(() => null)));
      }
      if (i + 2 < queue.length) {
        await new Promise((r) => setTimeout(r, 25));
      }
    }
  };

  _idlePrefetchTimer = setTimeout(() => {
    _idlePrefetchTimer = null;
    if (token !== _prefetchRunToken || !state.online || state.view !== "runs") return;
    if (typeof window.requestIdleCallback === "function") {
      _idlePrefetchCbId = window.requestIdleCallback(() => { startBatch(); }, { timeout: 1200 });
    } else {
      startBatch();
    }
  }, 60);
}

let _selectRunReqSeq = 0;
let _compareReqSeq = 0;

export async function selectRun(runId) {
  const reqSeq = ++_selectRunReqSeq;
  _compareReqSeq += 1;
  state.selectedRunId = runId;
  if (_runItemElById.size > 0 && _runItemElById.has(runId)) {
    syncRunsListSelectionState();
  } else {
    renderRunsList();
  }
  const area = $("runs-detail-area");
  const hadContent = hasSubstantialContent(area);
  const cached = state.runDetailCache[runId];
  if (cached) {
    renderSingleRunDetail(cached, { animate: !hadContent });
    scheduleRunsPrefetch(runId);
    return;
  }
  let softLoadTimer = null;
  if (hadContent) {
    softLoadTimer = setTimeout(() => {
      softLoadTimer = null;
      if (reqSeq === _selectRunReqSeq && hasSubstantialContent(area)) {
        setSoftLoading(area, true);
      }
    }, 120);
  } else {
    area.innerHTML = '<div class="panel empty-state">正在读取单局复盘数据…</div>';
  }
  try {
    const d = await fetchRunDetail(runId);
    if (softLoadTimer !== null) {
      clearTimeout(softLoadTimer);
      softLoadTimer = null;
    }
    if (reqSeq !== _selectRunReqSeq) return;
    setSoftLoading(area, false);
    if (!d) {
      area.innerHTML = '<div class="panel empty-state">未找到该局记录</div>';
      return;
    }
    renderSingleRunDetail(d, { animate: !hadContent });
    scheduleRunsPrefetch(runId);
  } catch (err) {
    if (softLoadTimer !== null) {
      clearTimeout(softLoadTimer);
      softLoadTimer = null;
    }
    if (reqSeq !== _selectRunReqSeq) return;
    setSoftLoading(area, false);
    area.innerHTML = `<section class="panel">${renderErrorRetryHtml(`读取单局复盘失败：${err.message || "网络异常"}`, { retryAttr: 'data-retry-action="retry-run"', label: "重试" })}</section>`;
    area.querySelector('[data-retry-action="retry-run"]')?.addEventListener("click", () => {
      selectRun(runId);
    });
  }
}

function lampIconSvg() {
  return (
    '<svg class="equip-func-svg" viewBox="0 0 18 18" width="14" height="14" aria-hidden="true">' +
    '<path fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" d="M6.5 2.4h5M9 2.4v1.4M6 15.6h6"/>' +
    '<rect x="5" y="4.2" width="8" height="9.4" rx="3" fill="none" stroke="currentColor" stroke-width="1.5"/>' +
    '<path fill="currentColor" d="M9 6.6c1.1 1.2 1.65 2.05 1.65 2.95a1.65 1.65 0 1 1-3.3 0C7.35 8.65 7.9 7.8 9 6.6Z"/>' +
    '</svg>'
  );
}

function renderBlizzardTempCellHtml(temp, isWitchBurst) {
  if (temp === null || temp === undefined || temp === "" || Number.isNaN(Number(temp))) {
    return '<span style="color:var(--text-dim)">—</span>';
  }
  const val = Math.round(Number(temp));
  const tier = getTempTierInfo(val);
  const tip = `${val}°C（${tier.label}）${isWitchBurst ? " · 雪灯祭生效回合" : ""}`;
  const tierBadge = tier.shortTag ? `<span class="tl-temp-tier">${esc(tier.shortTag)}</span>` : "";
  const lanternMark = isWitchBurst
    ? '<span class="tl-lantern-mark" title="雪灯祭生效回合" aria-label="雪灯祭">🏮</span>'
    : "";
  return `<span class="tl-temp ${tier.cls} num" title="${esc(tip)}">${val}°C${tierBadge}</span>${lanternMark}`;
}

export function renderSingleRunDetail(d, { animate = false } = {}) {
  const area = $("runs-detail-area");
  const isBlizz = isBlizzardRun(d);
  const chId = getRunChapterId(d);
  const bld = isBlizz ? getBlizzardBuildings(d) : null;
  const blizzStats = isBlizz ? getBlizzardStats(d) : null;

  const statsHtml = STAT_LIST.map((st) => {
    const val = Number((d.final_stats || {})[st.id] || 0);
    const cap = Number((d.prop_max || {})[st.id] || 1500);
    const pct = cap > 0 ? Math.min(100, Math.round((val / cap) * 100)) : 0;
    const isCap = val >= cap - 15;
    const isShort = val < 1050;
    const fillCls = isCap ? "capped" : isShort ? "short" : val >= 1600 ? "high" : "";
    return `
      <div class="stat-row">
        <div class="stat-row-top">
          <span class="stat-label">${esc(st.name)}</span>
          <span class="stat-num">${attrTierBadgeHtml(val)}<strong>${val}</strong> <span style="color:var(--text-dim)">/ ${cap}</span></span>
        </div>
        <div class="stat-track"><div class="stat-fill ${fillCls}" style="width:${pct}%"></div></div>
      </div>
    `;
  }).join("");

  // 器材满级节奏芯片（雪原局将 11010 薪火之灯独立为功能器材浅冰蓝芯片）
  const rawEqNamed = d.equip_max_named || {};
  const lampNamedMeta = rawEqNamed["11010"] || null;
  const eqNamed = Object.entries(rawEqNamed)
    .filter(([eid]) => !(isBlizz && String(eid) === "11010"))
    .map(([, eq]) => eq)
    .sort((a, b) => (a.turn || 99) - (b.turn || 99));

  const lampMaxTurn = Number(d.lamp_max_turn || (lampNamedMeta && lampNamedMeta.turn) || 0);
  const lampTrammel = Number(d.lamp_trammel || 0);
  const lampMaxed = lampMaxTurn > 0 || lampTrammel >= 100;
  const showLampChip = isBlizz && Boolean(d.has_lamp);
  const lampChipHtml = showLampChip ? (() => {
    const lampTurnLbl = lampMaxTurn > 0
      ? `T${lampMaxTurn} 满熟`
      : (lampTrammel >= 100 ? "满熟" : `熟度 ${lampTrammel}`);
    const lampRoundNote = Number(d.lamp_max_round || 0) > 0 ? `（R${d.lamp_max_round}）` : "";
    const lampBreakNote = Number(d.lamp_break_level || 0) > 0 ? ` · ${d.lamp_break_level}破` : "";
    const lampAwakeNote = Number(d.lamp_awake_level || 0) > 0 ? ` · 觉醒${d.lamp_awake_level}` : "";
    const lampTip = `功能器材 · 薪火之灯 ${lampTurnLbl}${lampRoundNote}${lampBreakNote}${lampAwakeNote}（不计入暴击器材统计）`;
    const lampIconUrl = (lampNamedMeta && lampNamedMeta.icon) || d.lamp_icon || "";
    const icoHtml = lampIconUrl
      ? equipIcoHtml(lampIconUrl, "薪火之灯", "", 11010)
      : `<span class="equip-func-ico" aria-hidden="true">${lampIconSvg()}</span>`;
    return `
      <div class="equip-chip equip-chip-func${lampMaxed ? "" : " is-unmaxed"}" title="${esc(lampTip)}">
        ${icoHtml}
        <span>薪火之灯</span>
        <span class="badge ${lampMaxed ? "badge-ice" : "badge-muted"}">${esc(lampTurnLbl)}</span>
      </div>
    `;
  })() : "";

  const eqHtml = (eqNamed.length || showLampChip) ? `
    <div class="equip-chip-row">
      ${eqNamed.map((eq) => `
        <div class="equip-chip">
          ${equipIcoHtml(eq.icon, eq.name)}
          <span>${esc(eq.name)}</span>
          <span class="badge ${eq.turn <= 15 ? "badge-green" : "badge-gold"}">T${eq.turn} 满</span>
        </div>
      `).join("")}
      ${lampChipHtml}
    </div>
  ` : "";

  // 主要分歧回合（与军师首选 EV 差值较大的回合）
  const subTurns = d.top_suboptimal_turns || [];
  const subHtml = !d.has_archive
    ? '<p class="panel-sub">离线快照仅包含摘要；启动本地服务后可查看完整逐回合复盘。</p>'
    : subTurns.length === 0
    ? '<p class="panel-sub">本局无显著 EV 分歧回合</p>'
    : `
      <div class="table-wrap" tabindex="0" role="region" aria-label="主要分歧回合列表">
        <table class="data-table">
          <thead>
            <tr><th>回合</th><th>体力 / 金币</th><th>实际选择</th><th>军师首选</th><th>EV 差值</th></tr>
          </thead>
          <tbody>
            ${subTurns.slice(0, 10).map((t) => `
              <tr>
                <td>R${t.exp_round || t.turn_no || "?"}</td>
                <td>${t.ps ?? "—"} 体 · ${t.gold ?? "—"} 金</td>
                <td>${esc(t.chosen_name || t.chosen || "—")}</td>
                <td style="color:var(--green)">${esc(t.best_name || t.best || "—")}</td>
                <td class="diff-neg">-${Number(t.ev_loss || t.loss || 0).toFixed(1)}</td>
              </tr>
            `).join("")}
          </tbody>
        </table>
      </div>
    `;

  // 折叠逐回合时间线
  const wkList = d.weekend_timeline || [];
  const wdList = d.weekday_timeline || [];
  const hasLuckCol = wdList.some((t) => t.actual_stat_gain_est != null);
  const hasTempCol = wdList.some((t) => t.temperature != null);
  const hasWeekdayOuting = wkList.some((w) => w.is_weekday_outing);
  const timelineHtml = d.has_archive ? `
    <details class="fold-block">
      <summary>展开 7 周${hasWeekdayOuting ? "周末/野上外出" : "周末"}决策记录（${wkList.length} 条）</summary>
      <div class="table-wrap" tabindex="0" role="region" aria-label="周末决策记录表" style="margin-top:10px">
        <table class="data-table">
          <thead><tr><th>周次</th><th>体力 / 金币</th><th>实际行动</th><th>吻合</th><th>军师首选</th></tr></thead>
          <tbody>
            ${wkList.map((w) => `
              <tr>
                <td>${esc(w.day_tag || ("W" + w.wk_no))}</td>
                <td>${w.ps ?? "—"} / ${w.gold ?? "—"}</td>
                <td>${esc(w.chosen_bldg_name || "—")}</td>
                <td>${w.is_match ? '<span class="badge badge-green">一致</span>' : '<span class="badge badge-gold">分歧</span>'}</td>
                <td style="color:var(--text-muted);font-size:12px">${esc(w.best_headline || "—")}</td>
              </tr>
            `).join("")}
          </tbody>
        </table>
      </div>
    </details>
    <details class="fold-block">
      <summary>展开平日逐回合训练流（${wdList.length} 回合）</summary>
      <div class="table-wrap" tabindex="0" role="region" aria-label="平日逐回合训练流表" style="margin-top:10px">
        <table class="data-table">
          <thead><tr><th>回合</th><th>体 / 金</th>${hasTempCol ? '<th title="回合气温（极=极寒 ≤-31°C / 严=严寒 -30~-21°C，🏮=雪灯祭生效）">气温</th>' : ""}<th>选择训练</th><th>EV</th>${hasLuckCol ? '<th title="基于日志 total_bonus 推算的估算实得六维 vs 期望六维">属性 估/期</th>' : ""}<th>军师首选</th><th>EV 差</th></tr></thead>
          <tbody>
            ${wdList.map((t) => {
              const loss = Number(t.ev_loss || 0);
              const tempCell = hasTempCol
                ? `<td class="tl-temp-cell">${renderBlizzardTempCellHtml(t.temperature, Boolean(t.witch_burst))}</td>`
                : "";
              let luckCell = "";
              if (hasLuckCol) {
                if (t.actual_stat_gain_est != null && t.expected_stat_gain != null) {
                  const diffVal = Number(t.stat_luck_diff ?? (t.actual_stat_gain_est - t.expected_stat_gain));
                  const diffCls = diffVal >= 10 ? "diff-pos" : diffVal <= -10 ? "diff-neg" : "";
                  const diffTxt = (diffVal >= 0 ? "+" : "") + Math.round(diffVal);
                  const actTxt = t.train_failed ? '<span class="diff-neg">失败</span>' : String(Math.round(Number(t.actual_stat_gain_est)));
                  const bingoTip = t.is_bingo === true
                    ? ` · 表情一致${t.actual_bingo_multi ? " " + (Number(t.actual_bingo_multi) / 100).toFixed(2) + "×" : ""}`
                    : (t.is_bingo === false ? " · 表情未一致" : "");
                  const tip = `实出倍率 ${t.actual_bonus_pct ?? "?"}% vs 期望倍率 ${t.expected_bonus_pct ?? "?"}%${bingoTip}`;
                  luckCell = `<td title="${esc(tip)}">${actTxt} / ${Math.round(Number(t.expected_stat_gain))} <span class="${diffCls}">(${diffTxt})</span></td>`;
                } else {
                  luckCell = '<td style="color:var(--text-dim)">—</td>';
                }
              }
              return `
                <tr>
                  <td>T${t.turn_no} (R${t.exp_round})</td>
                  <td>${t.ps} / ${t.gold}</td>
                  ${tempCell}
                  <td>${esc(t.chosen_name || "—")}</td>
                  <td>${t.chosen_ev != null ? Number(t.chosen_ev).toFixed(1) : "—"}</td>
                  ${luckCell}
                  <td style="color:var(--text-muted)">${esc(t.best_name || "—")}</td>
                  <td class="${loss >= 15 ? "diff-neg" : ""}">${loss > 0.5 ? "-" + loss.toFixed(1) : "0"}</td>
                </tr>
              `;
            }).join("")}
          </tbody>
        </table>
      </div>
    </details>
  ` : "";

  // 计算全局历史有效合训对局的表情一致率均值与标准差，用于划分五档（超高/偏高/平均/偏低/超低）
  const bingoStats = (() => {
    const allRuns = (state.overview && Array.isArray(state.overview.runs)) ? state.overview.runs : [];
    const pcts = allRuns
      .filter((r) => Number(r.train_coop_turns || 0) > 0)
      .map((r) => Number(r.train_bingo_pct ?? (Number(r.train_bingo_count || 0) / Number(r.train_coop_turns) * 100)));
    if (pcts.length < 3) {
      return { avg: 55.0, std: 10.0, count: pcts.length };
    }
    const avg = pcts.reduce((a, b) => a + b, 0) / pcts.length;
    const variance = pcts.reduce((a, b) => a + Math.pow(b - avg, 2), 0) / pcts.length;
    return { avg, std: Math.sqrt(variance), count: pcts.length };
  })();

  const renderBingoMeter = (pct) => {
    const delta = pct - bingoStats.avg;
    const step = Math.max(4.0, Math.min(10.0, bingoStats.std * 0.55));
    let tier = 3;
    let label = "平均";
    if (delta >= step * 1.5) {
      tier = 5; label = "超高";
    } else if (delta >= step * 0.5) {
      tier = 4; label = "偏高";
    } else if (delta <= -step * 1.5) {
      tier = 1; label = "超低";
    } else if (delta <= -step * 0.5) {
      tier = 2; label = "偏低";
    }
    const bars = [1, 2, 3, 4, 5].map((i) => `<i class="${i <= tier ? "on" : ""}"></i>`).join("");
    const diffStr = `${delta >= 0 ? "+" : ""}${delta.toFixed(1)}pp`;
    return {
      tier,
      label,
      diffStr,
      html: `<span class="bingo-meter tier-${tier}" aria-label="${label}">${bars}</span>`,
    };
  };

  // 携带笔记渲染：支持东部单轨（超能力）与雪原双轨（踏雪游龙❄️★与经理的超能力）
  const renderNotesHtml = () => {
    let scores = Array.isArray(d.note_scores) ? d.note_scores.map((x) => Number(x)).filter((x) => x > 0) : [];
    const ranks = Array.isArray(d.note_ranks) ? d.note_ranks.map((x) => Number(x || 0)) : [];
    const spStars = Array.isArray(d.note_superpower_stars) ? d.note_superpower_stars.map((x) => Number(x || 0)) : [];
    const crStars = Array.isArray(d.note_cold_resist_stars) ? d.note_cold_resist_stars.map((x) => Number(x || 0)) : [];
    // 兼容未重建的旧归档：若无 note_ranks 且长度为 3 且存在借用重复项，去重为两本
    if (scores.length === 3 && ranks.length === 0) {
      if (scores[0] === scores[2]) scores = [scores[1], scores[0]];
      else if (scores[0] === scores[1]) scores = [scores[0], scores[2]];
      else if (scores[1] === scores[2]) scores = [scores[0], scores[1]];
    }
    if (!scores.length) return "—";
    const items = scores.slice(0, 2).map((sc, idx) => {
      const spCnt = Math.max(0, Math.min(6, Number(spStars[idx] || 0)));
      const crCnt = Math.max(0, Math.min(6, Number(crStars[idx] || 0)));
      const rk = Number(ranks[idx] || 0);
      const colorRank = rk >= 1 ? Math.min(7, rk) : 5;
      const rkName = noteTierName(rk);
      const rkPrefix = rkName ? `${rkName}阶笔记 · ` : "";

      if (isBlizz) {
        const crTip = `${rkPrefix}踏雪游龙（雪原的历练） ${crCnt}★`;
        const crHtml = crCnt > 0
          ? `<span class="note-stars note-stars-ice" title="${esc(crTip)}" aria-label="${esc(crTip)}">❄️${"★".repeat(crCnt)}</span>`
          : "";
        const spTip = `${rkPrefix}经理的超能力 ${spCnt}★`;
        const spHtml = spCnt > 0
          ? `<span class="note-stars note-stars-legacy rank-${colorRank}" title="${esc(spTip)}" aria-label="${esc(spTip)}">${"★".repeat(spCnt)}</span>`
          : "";
        return `<span class="note-score-item"><span>${sc}</span>${crHtml}${spHtml}</span>`;
      }

      const starTip = `${rkPrefix}经理的超能力 ${spCnt}★`;
      const starsHtml = spCnt > 0
        ? `<span class="note-stars rank-${colorRank}" title="${esc(starTip)}" aria-label="${esc(starTip)}">${"★".repeat(spCnt)}</span>`
        : "";
      return `<span class="note-score-item"><span>${sc}</span>${starsHtml}</span>`;
    });
    return `<span class="note-scores-row">${items.join('<span class="note-score-sep">+</span>')}</span>`;
  };
  const notesHtml = renderNotesHtml();
  const hasLuckBox = Number(d.train_luck_turns || 0) > 0;
  const hasBingoBox = Number(d.train_coop_turns || 0) > 0;

  // 构建自适应指标卡数组，按实际卡片数动态平衡 4 列网格
  const metricCards = [];
  metricCards.push({
    key: "match",
    label: "军师吻合率",
    valHtml: `${Number(d.coach_match_pct || 0).toFixed(1)}%`,
  });
  metricCards.push({
    key: "ev_loss",
    label: "回合平均 EV 差",
    valHtml: `${Number(d.avg_turn_ev_loss || 0).toFixed(1)}`,
  });
  if (hasLuckBox) {
    const ld = Number(d.train_luck_diff || 0);
    const lCls = ld >= 30 ? "diff-pos" : ld <= -30 ? "diff-neg" : "";
    const lTxt = (ld >= 0 ? "+" : "") + Math.round(ld);
    const failSub = Number(d.train_fail_count || 0) > 0 ? ` <span class="diff-neg" style="font-size:12px">(败${d.train_fail_count})</span>` : "";
    const lTip = `基于日志 total_bonus 近似推算（共 ${d.train_luck_turns} 训）：估算实得六维 ${Math.round(Number(d.train_actual_stat_est_sum || 0))} vs 期望 ${Math.round(Number(d.train_expected_stat_sum || 0))}，正值偏欧、负值偏黑`;
    metricCards.push({
      key: "luck",
      label: "训练运气 (估)",
      valHtml: `${lTxt}${failSub}`,
      valCls: lCls,
      title: lTip,
    });
  }
  if (hasBingoBox) {
    const bCnt = Number(d.train_bingo_count || 0);
    const cTurns = Number(d.train_coop_turns || 0);
    const bPct = Number(d.train_bingo_pct ?? (cTurns > 0 ? (bCnt / cTurns * 100) : 0));
    const totalTrains = Number(d.train_count || cTurns);
    const soloCnt = Math.max(0, totalTrains - cTurns - Number(d.train_fail_count || 0));
    const soloTxt = soloCnt > 0 ? `，另有 ${soloCnt} 训单人无同伴` : "";
    const meter = renderBingoMeter(bPct);
    const avgSrc = bingoStats.count >= 3 ? `历史 ${bingoStats.count} 局均值 ${bingoStats.avg.toFixed(1)}%` : `基准均值 ${bingoStats.avg.toFixed(1)}%`;
    const bTip = `全员表情一致 ${bCnt} 次 / 有效合训 ${cTurns} 训（总训练 ${totalTrains} 训${soloTxt}），一致率 ${bPct.toFixed(1)}% · 档位：${meter.label}（较${avgSrc} ${meter.diffStr}）`;
    metricCards.push({
      key: "bingo",
      label: "表情一致",
      valHtml: `${bCnt}/${cTurns} <span class="metric-sub">(${bPct.toFixed(1)}%)</span>${meter.html}`,
      title: bTip,
    });
  }
  metricCards.push({
    key: "equips",
    label: "器材 T12 / T15 满",
    valHtml: `${d.crit_maxed_by_t12} / ${d.crit_maxed_by_t15} <span class="metric-sub">(共${d.crit_equip_total})</span>`,
  });

  if (isBlizz) {
    // 雪原局保持与东部一致的 2 行 7 卡清爽节奏；营地建筑、暴风雪与薪火之灯分别归口到专属主面板与器材栏，零复读
    const buysCnt = Number(d.store_buys ?? d.normal_store_buy_cnt ?? 0);
    metricCards.push({
      key: "shop_buys",
      label: "商店购买",
      valHtml: `${buysCnt} <span class="metric-sub">件</span>`,
      title: `普通商店累计购买 ${buysCnt} 件`,
    });
  } else {
    // 东部局保留原卡
    const slotSuffix = (Number(d.slot_success_count || 0) + Number(d.slot_fail_count || 0)) > 0
      ? ` <span class="metric-sub">(${d.slot_success_count}中${d.slot_fail_count}黑)</span>`
      : "";
    metricCards.push({
      key: "shop_slot",
      label: "商店买 / 经理转盘",
      valHtml: `${d.store_buys} / ${d.slot_machines}${slotSuffix}`,
    });
  }

  metricCards.push({
    key: "notes",
    label: "携带笔记总分",
    valHtml: notesHtml,
  });

  // 根据总卡片数动态分配 span，确保 4 列网格严格齐整无孤儿位
  const cardCount = metricCards.length;
  const rem4 = cardCount % 4;
  if (rem4 === 3) {
    metricCards[cardCount - 1].spanCls = " metric-box-wide";
  } else if (rem4 === 2) {
    metricCards[cardCount - 2].spanCls = " metric-box-wide";
    metricCards[cardCount - 1].spanCls = " metric-box-wide";
  } else if (rem4 === 1) {
    metricCards[cardCount - 1].spanCls = " metric-box-full";
  }

  const metricStripHtml = metricCards.map((c) => `
    <div class="metric-box${c.spanCls || ""}"${c.title ? ` title="${esc(c.title)}"` : ""}>
      <div class="metric-box-label">${esc(c.label)}</div>
      <div class="metric-box-val num${c.valCls ? " " + c.valCls : ""}">${c.valHtml}</div>
    </div>
  `).join("");

  const rec = computeRunRecords(state.overview);
  const runsVisible = state.view === "runs" && document.visibilityState !== "hidden" && area.offsetParent !== null;
  const pendingRunCels = runsVisible ? getPendingCelebrationsForRun(d) : [];
  const hasFreshBreakthrough = pendingRunCels.length > 0;
  const handoffInfo = computeHistoricalHandoff(state.overview, d);
  const handoffText = formatHandoffSummary(handoffInfo);

  let recordBadge = "";
  let celPalette = "gold";
  if (d.run_id && d.run_id === rec.globalBestId) {
    const sub = handoffInfo && handoffInfo.delta > 0 ? `+${handoffInfo.delta}` : "";
    recordBadge = renderCelebrationStampHtml({
      label: "全号最高",
      sub,
      theme: "gold",
      palette: "gold",
      isFresh: hasFreshBreakthrough,
    });
  } else if (d.run_id && rec.posBestIds.has(d.run_id)) {
    const sub = handoffInfo && handoffInfo.delta > 0 ? `+${handoffInfo.delta}` : "";
    const posLbl = handoffInfo && handoffInfo.throne_change && hasFreshBreakthrough
      ? `${d.main_pos || "同位"} 新王`
      : `${d.main_pos || "同位"} 最高`;
    recordBadge = renderCelebrationStampHtml({
      label: posLbl,
      sub,
      theme: "gold",
      palette: "gold",
      isFresh: hasFreshBreakthrough,
    });
  } else if (d.run_id && rec.charBestIds.has(d.run_id)) {
    const sub = handoffInfo && handoffInfo.delta > 0 ? `+${handoffInfo.delta}` : "";
    recordBadge = renderCelebrationStampHtml({
      label: "角色最高",
      sub,
      theme: "emerald",
      palette: "emerald",
      isFresh: hasFreshBreakthrough,
    });
    celPalette = "emerald";
  } else if (hasFreshBreakthrough) {
    const firstItem = pendingRunCels[0].item;
    recordBadge = renderCelebrationStampHtml({
      label: firstItem.kind === "pos_record" ? `${firstItem.pos || "同位"} 新纪录` : "突破新高",
      sub: firstItem.delta > 0 ? `+${firstItem.delta}` : "",
      theme: "gold",
      palette: "gold",
      isFresh: true,
    });
  }
  const isRecordRun = Boolean(recordBadge);
  const handoffBannerHtml = (isRecordRun && handoffText)
    ? `<div class="celebration-handoff-bar${hasFreshBreakthrough ? " is-fresh" : ""}"><span class="celebration-handoff-dot" aria-hidden="true">✦</span><span>${esc(handoffText)}</span></div>`
    : "";

  const foldPrefs = loadRunFoldPrefs();

  // 雪原专属主面板（紧接六维实得，唯一信息源，零复读）：3 列建筑卡 + 3 列暴风雪考验 + 折叠升级流水
  const blizzardCampPanelHtml = isBlizz ? (() => {
    const tempStr = formatTempC(d.final_temperature);
    const tempTier = getTempTierInfo(d.final_temperature, d.final_temperature_tier);
    const headPills = [];
    headPills.push(
      `<span class="blizz-head-pill is-summary num" title="三栋建筑等级之和每 3 级 +1">营地总览 Lv${bld.total}</span>`
    );
    if (d.final_temperature != null) {
      headPills.push(
        `<span class="blizz-head-pill is-temp ${tempTier.cls} num">终温 ${esc(tempStr)}${tempTier.label ? ` · ${esc(tempTier.label)}` : ""}</span>`
      );
    }
    if (blizzStats.total > 0) {
      const bCls = blizzStats.fail > 0 ? "is-fail" : "is-pass";
      const extras = [];
      if (blizzStats.great > 0) extras.push(`${blizzStats.great}大成`);
      if (blizzStats.fail > 0) extras.push(`${blizzStats.fail}败`);
      const extraTxt = extras.length ? `（${extras.join(" / ")}）` : "";
      headPills.push(
        `<span class="blizz-head-pill ${bCls} num">暴风雪 ${blizzStats.pass}/${blizzStats.total} 过${esc(extraTxt)}</span>`
      );
    }
    if (chId === 6 && !d.witch_burst_triggered) {
      headPills.push('<span class="blizz-head-pill is-muted">未开雪灯祭</span>');
    }

    const milestonesAll = (d.building_milestone_rounds && typeof d.building_milestone_rounds === "object")
      ? d.building_milestone_rounds
      : {};
    const bldgDefs = [
      { role: "court", name: "球场", desc: "训练加成与属性", level: bld.court },
      { role: "diner", name: "餐车", desc: "商店与零用钱", level: bld.diner },
      { role: "camp", name: "营舍", desc: "扭蛋与属性", level: bld.camp },
    ];
    const renderMilestones = (role, curLv) => {
      const ms = milestonesAll[role] || {};
      return [3, 6, 9].map((lv) => {
        const rnd = ms[String(lv)] ?? ms[lv];
        if (rnd != null && Number(rnd) > 0) {
          return `<span class="blizz-ms-chip is-hit num">Lv${lv} · R${rnd}</span>`;
        }
        if (curLv >= lv) {
          return `<span class="blizz-ms-chip is-hit num">Lv${lv} · 已达</span>`;
        }
        return `<span class="blizz-ms-chip is-miss num">Lv${lv} · —</span>`;
      }).join("");
    };

    const bldgCardsHtml = `
      <div class="blizz-bldg-grid">
        ${bldgDefs.map((b) => {
          const pct = Math.max(0, Math.min(100, Math.round((b.level / 9) * 100)));
          return `
            <article class="blizz-bldg-card is-role-${b.role}">
              <div class="blizz-bldg-head">
                <div class="blizz-bldg-meta">
                  <span class="blizz-role-dot" aria-hidden="true"></span>
                  <span class="blizz-bldg-name">${esc(b.name)}</span>
                  <span class="blizz-bldg-role">${esc(b.desc)}</span>
                </div>
                <div class="blizz-bldg-lv num">Lv${b.level}</div>
              </div>
              <div class="blizz-bldg-track" aria-hidden="true"><div class="blizz-bldg-fill" style="width:${pct}%"></div></div>
              <div class="blizz-ms-row">${renderMilestones(b.role, b.level)}</div>
            </article>
          `;
        }).join("")}
      </div>
    `;

    const trialsHtml = blizzStats.events.length ? `
      <div class="blizz-trials-grid">
        ${blizzStats.events.map((ev, idx) => {
          const res = Number(ev.result ?? -1);
          const isGreat = res >= 2;
          const isOk = res === 1;
          const isFail = res === 0;
          const chipCls = isGreat ? "is-great" : (isOk ? "is-ok" : (isFail ? "is-fail" : ""));
          const badgeHtml = isGreat
            ? '<span class="badge badge-gold">★ 大成功</span>'
            : (isOk
              ? '<span class="badge badge-green">✓ 成功</span>'
              : (isFail
                ? '<span class="badge badge-red">✕ 失败</span>'
                : `<span class="badge badge-muted">${esc(ev.result_label || "未知")}</span>`));
          const seqNo = ev.index || idx + 1;
          const rndTxt = Number(ev.exp_round || 0) > 0 ? `R${ev.exp_round}` : "";
          const tBefore = formatTempC(ev.temp_before);
          const tAfter = formatTempC(ev.temp_after);
          const afterTier = getTempTierInfo(ev.temp_after);
          const chg = ev.change_temperature != null ? Number(ev.change_temperature) : null;
          let deltaTxt = "";
          let deltaCls = "is-cool";
          if (chg != null && chg < 0) {
            deltaTxt = `降温 ${Math.abs(Math.round(chg))}°C`;
            deltaCls = isFail ? "is-fail-drop" : "is-cool";
          } else if (chg != null && chg > 0) {
            deltaTxt = `升温 +${Math.round(chg)}°C`;
            deltaCls = "is-warm";
          }
          return `
            <article class="blizz-trial-card ${chipCls}">
              <div class="blizz-trial-head">
                <span class="blizz-trial-title num">暴风雪 #${seqNo}${rndTxt ? ` · ${esc(rndTxt)}` : ""}</span>
                ${badgeHtml}
              </div>
              <div class="blizz-trial-foot num">
                <span class="blizz-trial-range">
                  <span class="blizz-t-from">${esc(tBefore)}</span>
                  <span class="blizz-arrow" aria-hidden="true">→</span>
                  <strong class="blizz-t-to ${isFail ? "is-extreme" : afterTier.cls}">${esc(tAfter)}</strong>
                </span>
                ${deltaTxt ? `<span class="blizz-delta ${deltaCls}">${esc(deltaTxt)}</span>` : ""}
              </div>
            </article>
          `;
        }).join("")}
      </div>
    ` : '<p class="panel-sub" style="margin:10px 0 0">本局归档暂无暴风雪结算明细（同步日志后自动补齐）。</p>';

    const rawUpgEvents = Array.isArray(d.building_upgrade_events) ? d.building_upgrade_events : [];
    const realUpgEvents = rawUpgEvents.filter((u) => u && u.role !== "summary");
    const upgEvents = realUpgEvents.length ? realUpgEvents : rawUpgEvents;
    const upgHtml = upgEvents.length ? `
      <details class="fold-block blizz-upg-fold">
        <summary>展开建筑升级流水（${upgEvents.length} 次升级）</summary>
        <div class="blizz-upg-chips">
          ${upgEvents.map((u) => {
            const roleCls = u.role ? `is-role-${esc(u.role)}` : "";
            const lvNum = Number(u.build_level || 0);
            const msCls = (lvNum === 3 || lvNum === 6 || lvNum === 9) ? " is-milestone" : "";
            const tNote = u.temperature != null ? ` · ${Math.round(Number(u.temperature))}°C` : "";
            const lbl = u.label || ("建筑#" + u.build_id);
            return `<span class="blizz-upg-chip ${roleCls}${msCls}" title="R${u.exp_round || "?"}${tNote} · ${esc(lbl)} 升至 Lv${lvNum}">
              <span class="blizz-upg-dot" aria-hidden="true"></span>
              <span class="blizz-upg-rnd num">R${u.exp_round || "?"}</span>
              <span class="blizz-upg-lbl">${esc(lbl)}</span>
              <strong class="blizz-upg-lv num">Lv${lvNum}</strong>
            </span>`;
          }).join("")}
        </div>
      </details>
    ` : "";

    return `
      <section class="panel blizz-camp-panel">
        <div class="panel-head blizz-camp-head">
          <h3 class="panel-title">雪原营地与暴风雪</h3>
          <div class="blizz-head-pills">${headPills.join("")}</div>
        </div>
        ${bldgCardsHtml}
        ${trialsHtml}
        ${upgHtml}
      </section>
    `;
  })() : "";

  // 底部折叠面板 1（仅东部）：经理转盘记录
  const primaryMechPanelHtml = !isBlizz ? (() => {
    const slotList = Array.isArray(d.slot_machine_results) ? d.slot_machine_results : [];
    const totalSlots = slotList.length || Number(d.slot_machines || 0);
    if (totalSlots <= 0) return "";
    if (!slotList.length) {
      return renderCollapsibleRunPanel({
        foldKey: "slot_results",
        title: "经理转盘记录",
        summaryText: `共 ${totalSlots} 次 · 旧归档未记录明细，点击顶部「同步日志」可补齐`,
        bodyHtml: "",
        isOpen: false,
      });
    }
    const succCnt = slotList.filter((x) => x.reward_result === true).length;
    const failCnt = slotList.filter((x) => x.reward_result === false).length;
    const statGainSum = slotList.reduce((acc, x) => acc + (x.reward_type === "stat" && Number(x.delta || 0) > 0 ? Number(x.delta) : 0), 0);
    const goldGainSum = slotList.reduce((acc, x) => acc + (Number(x.gold_delta || 0) > 0 ? Number(x.gold_delta) : 0), 0);
    const sumParts = [`共 ${slotList.length} 次`, `成功 ${succCnt} / 失败 ${failCnt}`];
    if (statGainSum > 0) sumParts.push(`累计属性 +${statGainSum}`);
    if (goldGainSum > 0) sumParts.push(`累计金币 +${goldGainSum}`);
    const bodyHtml = `
      <div class="slot-results-grid">
        ${slotList.map((s) => {
          const isOk = s.reward_result === true;
          const isFail = s.reward_result === false;
          const cls = isOk ? "is-ok" : (isFail ? "is-fail" : "");
          const stBadge = isOk
            ? '<span class="badge badge-green">成功</span>'
            : (isFail ? '<span class="badge badge-red">失败</span>' : '<span class="badge badge-muted">未知</span>');
          const rndTag = Number(s.exp_round || 0) > 0 ? `R${s.exp_round}` : "";
          const tip = s.before != null && s.after != null
            ? `第 ${s.index} 次转盘${rndTag ? " (" + rndTag + ")" : ""}：${s.stat_name || ""} ${s.before} → ${s.after}`
            : `第 ${s.index} 次转盘${rndTag ? " (" + rndTag + ")" : ""}：${s.summary || ""}`;
          return `
            <div class="slot-result-chip ${cls}" title="${esc(tip)}">
              <div class="slot-result-head">
                <span class="slot-result-idx num">#${s.index}${rndTag ? " · " + rndTag : ""}</span>
                ${stBadge}
              </div>
              <div class="slot-result-body">${esc(s.summary || "—")}</div>
            </div>
          `;
        }).join("")}
      </div>
    `;
    return renderCollapsibleRunPanel({
      foldKey: "slot_results",
      title: "经理转盘记录",
      summaryText: sumParts.join(" · "),
      bodyHtml,
      isOpen: Boolean(foldPrefs.slot_results),
    });
  })() : "";

  // 底部折叠面板 2A：笔记 · 踏雪游龙（雪原的历练）及 318..499 自动捕获新剧本词条
  const coldResistPanelHtml = (() => {
    const crEvents = Array.isArray(d.note_cold_resist_events) ? d.note_cold_resist_events : [];
    const exEvents = Array.isArray(d.note_extra_scenario_events) ? d.note_extra_scenario_events : [];
    const crCarryStars = Number(d.note_cold_resist_carry_stars || 0);
    const crCarryCnt = Number(d.note_cold_resist_carry_count || 0);
    const crTrigStars = Number(d.note_cold_resist_trigger_stars || 0);
    const crTrigCnt = Number(d.note_cold_resist_trigger_count || 0);
    const crSettleCnt = crEvents.length || Number(d.note_cold_resist_settle_count || 0);
    const crSkillLv = d.note_cold_resist_skill_level != null && Number(d.note_cold_resist_skill_level) > 0
      ? Number(d.note_cold_resist_skill_level)
      : null;

    const exCarryStars = Number(d.note_extra_scenario_carry_stars || 0);
    const exTrigStars = Number(d.note_extra_scenario_trigger_stars || 0);
    const exTrigCnt = Number(d.note_extra_scenario_trigger_count || 0);

    const hasCr = crCarryStars > 0 || crTrigStars > 0 || crSkillLv != null
      || crEvents.some((ev) => Number(ev && (ev.stars || ev.count || 0)) > 0);
    const hasEx = exCarryStars > 0 || exTrigStars > 0 || exTrigCnt > 0 || exEvents.length > 0;
    if (!hasCr && !hasEx) return "";

    const sumParts = [];
    if (crSkillLv != null) sumParts.push(`踏雪游龙 Lv.${crSkillLv}`);
    if (hasCr) {
      sumParts.push(`触发总星数 ${crTrigStars}★`);
      sumParts.push(`触发 ${crTrigCnt} 次`);
      if (crCarryStars > 0) sumParts.push(`开局携带 ${crCarryStars}★ (${crCarryCnt}条)`);
      if (crSettleCnt > 0) sumParts.push(`共 ${crSettleCnt} 次笔记结算`);
    }
    if (hasEx) {
      sumParts.push(`捕获新剧本词条：携带 ${exCarryStars}★ · 触发 ${exTrigStars}★ (${exTrigCnt}次)`);
    }

    const renderNoteEventChips = (evList, emptyHint) => {
      if (!evList.length) return "";
      return `
        <div class="slot-results-grid note-settle-grid">
          ${evList.map((ev, idx) => {
            // 兼容聚合事件结构 ({index, exp_round, stars, items}) 与扁平单条结构 ({exp_round, entry_id, star, effect_value})
            if (Array.isArray(ev.items)) {
              const hit = Number(ev.stars || 0) > 0 || ev.items.length > 0;
              const cls = hit ? "is-ice" : "";
              const badge = hit
                ? `<span class="badge badge-ice">+${ev.stars || 0}★</span>`
                : '<span class="badge badge-muted">0★ 未触发</span>';
              const rndTag = Number(ev.exp_round || 0) > 0 ? `R${ev.exp_round}` : "";
              const bodyTxt = hit
                ? ev.items.map((x) => {
                  const idTxt = x.entry_id ? `#${x.entry_id} ` : "";
                  const valTxt = x.effect_value != null && Number(x.effect_value) > 0 ? `(+${x.effect_value})` : "";
                  return `${idTxt}${x.star || 0}★${valTxt}`;
                }).join(" + ")
                : emptyHint;
              return `
                <div class="slot-result-chip ${cls}">
                  <div class="slot-result-head">
                    <span class="slot-result-idx num">第${ev.index || idx + 1}次传承${rndTag ? " · " + rndTag : ""}</span>
                    ${badge}
                  </div>
                  <div class="slot-result-body">${esc(bodyTxt)}</div>
                </div>
              `;
            }
            const rndTag = Number(ev.exp_round || 0) > 0 ? `R${ev.exp_round}` : "";
            const st = Number(ev.star || ev.stars || 0);
            const valTxt = ev.effect_value != null && Number(ev.effect_value) > 0 ? ` · 效果 +${ev.effect_value}` : "";
            return `
              <div class="slot-result-chip is-ice">
                <div class="slot-result-head">
                  <span class="slot-result-idx num">词条 #${ev.entry_id || "?"}${rndTag ? " · " + rndTag : ""}</span>
                  <span class="badge badge-ice">${st > 0 ? `${st}★` : "捕获"}</span>
                </div>
                <div class="slot-result-body">${esc(`entry_id=${ev.entry_id || "?"}${valTxt}`)}</div>
              </div>
            `;
          }).join("")}
        </div>
      `;
    };

    const partsHtml = [];
    if (crEvents.length) {
      partsHtml.push(renderNoteEventChips(crEvents, "本次笔记传承未触发雪原的历练"));
    }
    if (exEvents.length) {
      partsHtml.push(
        `${crEvents.length ? '<div class="blizz-sub-label">自动捕获的新剧本词条（318～499）</div>' : ""}` +
        renderNoteEventChips(exEvents, "本次笔记传承未触发新剧本词条")
      );
    }

    return renderCollapsibleRunPanel({
      foldKey: "note_cold_resist",
      title: "笔记 · 踏雪游龙（雪原的历练）",
      summaryText: sumParts.join(" · "),
      bodyHtml: partsHtml.join(""),
      isOpen: Boolean(foldPrefs.note_cold_resist),
    });
  })();

  // 底部折叠面板 2B：笔记 · 经理的超能力（东部照旧；雪原仅在实际携带/触发时显示并降级标题）
  const superpowerPanelHtml = (() => {
    const hasSpField = d.note_superpower_trigger_stars != null || Array.isArray(d.note_superpower_events);
    const spEvents = Array.isArray(d.note_superpower_events) ? d.note_superpower_events : [];
    const trigStars = Number(d.note_superpower_trigger_stars || 0);
    const trigCnt = Number(d.note_superpower_trigger_count || 0);
    const carryStars = Number(d.note_superpower_carry_stars || 0);
    const carryCnt = Number(d.note_superpower_carry_count || 0);
    const statGain = Number(d.note_superpower_stat_gain || 0);
    const settleCnt = spEvents.length || Number(d.note_superpower_settle_count || 0);

    if (isBlizz) {
      // 雪原局去旧词条中心化：零携带且零触发时彻底不展示空壳与旧归档提示
      if (carryStars <= 0 && trigStars <= 0) return "";
    } else {
      if (!hasSpField) {
        return renderCollapsibleRunPanel({
          foldKey: "note_superpower",
          title: "笔记 · 经理的超能力",
          summaryText: "早期历史归档（原始游戏日志已被清理，无法回溯；现存日志与后续新局均已自动统计）",
          bodyHtml: "",
          isOpen: false,
        });
      }
      if (carryStars <= 0 && trigStars <= 0 && settleCnt <= 0) return "";
    }

    const sumParts = [
      `触发总星数 ${trigStars}★`,
      `触发 ${trigCnt} 次`,
    ];
    if (statGain > 0) sumParts.push(`累计全六维 +${statGain}`);
    if (carryStars > 0) sumParts.push(`开局携带 ${carryStars}★ (${carryCnt}条)`);
    if (settleCnt > 0) sumParts.push(`共 ${settleCnt} 次笔记结算`);
    const bodyHtml = spEvents.length ? `
      <div class="slot-results-grid note-settle-grid">
        ${spEvents.map((ev) => {
          const hit = Number(ev.stars || 0) > 0;
          const cls = hit ? "is-ok" : "";
          const badge = hit
            ? `<span class="badge badge-green">+${ev.stars}★</span>`
            : '<span class="badge badge-muted">0★ 未触发</span>';
          const rndTag = Number(ev.exp_round || 0) > 0 ? `R${ev.exp_round}` : "";
          const items = Array.isArray(ev.items) ? ev.items : [];
          const bodyTxt = hit
            ? `${items.map((x) => `${x.star}★(全+${x.per_stat})`).join(" + ")} · 共+${ev.stat_gain}`
            : "本次笔记传承未触发经理的超能力";
          return `
            <div class="slot-result-chip ${cls}">
              <div class="slot-result-head">
                <span class="slot-result-idx num">第${ev.index}次传承${rndTag ? " · " + rndTag : ""}</span>
                ${badge}
              </div>
              <div class="slot-result-body">${esc(bodyTxt)}</div>
            </div>
          `;
        }).join("")}
      </div>
    ` : "";
    return renderCollapsibleRunPanel({
      foldKey: "note_superpower",
      title: "笔记 · 经理的超能力",
      summaryText: sumParts.join(" · "),
      bodyHtml,
      isOpen: Boolean(foldPrefs.note_superpower),
    });
  })();

  const scenarioBadgeHtml = isBlizz
    ? `<span class="badge badge-ice" title="雪原越冬合训（${chId === 6 ? "大师" : "普通"}）">❄️ 雪原</span>`
    : `<span class="badge badge-muted">东部</span>`;
  const lanternBadgeHtml = (isBlizz && d.witch_burst_triggered)
    ? '<span class="badge badge-lantern" title="本局已开启雪灯祭">🏮 雪灯祭</span>'
    : "";

  const statsPanelSub = isBlizz
    ? `最低属性 ${d.min_stat} · 最高 ${d.max_stat}`
    : `爆发次数 ${d.mgr_explosive} · 最低属性 ${d.min_stat} · 最高 ${d.max_stat}`;

  area.innerHTML = `
    <section class="panel">
      <div class="run-hero">
        <div class="run-hero-left">
          ${avatarHtml(d.main_head, d.main_name, "avatar-lg")}
          <div>
            <div class="run-hero-title-row">
              <h2 class="panel-title" style="font-size:18px">${esc(d.main_name)}</h2>
              <span class="badge">${esc(d.main_pos || "?")}</span>
              ${scenarioBadgeHtml}
              ${lanternBadgeHtml}
              <span class="panel-sub" style="margin:0">${esc(formatRunTimeRange(d))} · #${d.seq_no}</span>
            </div>
            <div class="panel-sub" style="margin-top:4px">${esc(d.lineup)}</div>
          </div>
        </div>
        <div style="text-align:right">
          <div style="display:flex;align-items:center;justify-content:flex-end;gap:8px;flex-wrap:wrap">
            ${recordBadge}
            ${renderNoteEggBadge(d, false)}
            <div class="run-hero-score num ${isRecordRun ? "is-record" : ""}">${Number(d.final_rank || 0).toLocaleString()}</div>
          </div>
          <div class="panel-sub">六维总和 ${Number(d.stat_sum || 0).toLocaleString()}</div>
        </div>
      </div>
      ${handoffBannerHtml}

      <div class="metric-strip" data-count="${cardCount}">
        ${metricStripHtml}
      </div>
    </section>

    <section class="panel">
      <div class="panel-head">
        <h3 class="panel-title">六维实得 vs 属性上限</h3>
        <span class="panel-sub">${esc(statsPanelSub)}</span>
      </div>
      <div class="stats-grid">${statsHtml}</div>
      ${eqHtml}
    </section>

    ${blizzardCampPanelHtml}

    <section class="panel">
      <div class="panel-head">
        <h3 class="panel-title">主要分歧回合</h3>
      </div>
      ${subHtml}
      ${timelineHtml}
    </section>

    ${primaryMechPanelHtml}

    ${coldResistPanelHtml}

    ${superpowerPanelHtml}
  `;

  area.querySelectorAll("details.run-fold-panel[data-fold-key]").forEach((el) => {
    el.addEventListener("toggle", () => {
      saveRunFoldPref(el.dataset.foldKey, el.open);
    });
  });
  bindStampReplayButtons(area);
  if (hasFreshBreakthrough) {
    consumePendingKeys(pendingRunCels.map((x) => x.key));
    requestAnimationFrame(() => {
      const stampEl = area.querySelector(".celebration-stamp");
      if (stampEl) triggerStampPop(stampEl);
      burstCelebration(stampEl || area.querySelector(".run-hero-score") || area, {
        palette: celPalette,
        count: 34,
      });
    });
  }
  setSoftLoading(area, false);
  if (animate) {
    triggerTempClass(area, "hc-swap-in", 210);
  }
}

export async function renderRunCompare(idA, idB) {
  const reqSeq = ++_compareReqSeq;
  _selectRunReqSeq += 1;
  const area = $("runs-detail-area");
  const bothCached = Boolean(state.runDetailCache[idA] && state.runDetailCache[idB]);
  let cmpLoadTimer = null;
  if (!bothCached) {
    if (hasSubstantialContent(area)) {
      cmpLoadTimer = setTimeout(() => {
        cmpLoadTimer = null;
        if (reqSeq === _compareReqSeq && hasSubstantialContent(area)) {
          setSoftLoading(area, true);
        }
      }, 120);
    } else {
      area.innerHTML = '<div class="panel empty-state">正在加载双局对比…</div>';
    }
  }
  let a = null;
  let b = null;
  try {
    [a, b] = await Promise.all([fetchRunDetail(idA), fetchRunDetail(idB)]);
  } catch (err) {
    if (reqSeq !== _compareReqSeq) return;
    setSoftLoading(area, false);
    area.innerHTML = `<section class="panel">${renderErrorRetryHtml(`双局对比加载失败：${err.message || "网络异常"}`, { retryAttr: 'data-retry-action="retry-compare"', label: "重试" })}</section>`;
    area.querySelector('[data-retry-action="retry-compare"]')?.addEventListener("click", () => {
      renderRunCompare(idA, idB);
    });
    return;
  } finally {
    if (cmpLoadTimer !== null) {
      clearTimeout(cmpLoadTimer);
      cmpLoadTimer = null;
    }
    if (reqSeq === _compareReqSeq) {
      setSoftLoading(area, false);
    }
  }
  if (reqSeq !== _compareReqSeq) return;
  if (!a || !b) {
    area.innerHTML = `<section class="panel">${renderErrorRetryHtml("无法加载对比数据", { retryAttr: 'data-retry-action="retry-compare"', label: "重试" })}</section>`;
    area.querySelector('[data-retry-action="retry-compare"]')?.addEventListener("click", () => {
      renderRunCompare(idA, idB);
    });
    return;
  }

  const diffSpan = (v, invert) => {
    if (v === null || v === undefined || Number.isNaN(Number(v))) {
      return '<span style="color:var(--text-dim)">—</span>';
    }
    const n = Number(v);
    if (Math.abs(n) < 0.05) return '<span style="color:var(--text-dim)">0</span>';
    const good = invert ? n < 0 : n > 0;
    const sign = n > 0 ? "+" : "";
    const txt = Number.isInteger(n) ? `${sign}${n}` : `${sign}${n.toFixed(1)}`;
    return `<span class="${good ? "diff-pos" : "diff-neg"}">${txt}</span>`;
  };

  const isBlizzA = isBlizzardRun(a);
  const isBlizzB = isBlizzardRun(b);
  const anyBlizz = isBlizzA || isBlizzB;
  const anyEast = !isBlizzA || !isBlizzB;
  const chA = getRunChapterId(a);
  const chB = getRunChapterId(b);
  const anyMaster = chA === 6 || chB === 6;

  const bldA = isBlizzA ? getBlizzardBuildings(a) : null;
  const bldB = isBlizzB ? getBlizzardBuildings(b) : null;
  const bsA = isBlizzA ? getBlizzardStats(a) : null;
  const bsB = isBlizzB ? getBlizzardStats(b) : null;

  const fmtBlizzPass = (isBlz, bs) => {
    if (!isBlz) return "—";
    if (!bs || bs.total <= 0) return "未记录";
    const tags = [];
    if (bs.great > 0) tags.push(`${bs.great}大成`);
    if (bs.fail > 0) tags.push(`${bs.fail}败`);
    return `${bs.pass}/${bs.total} 过${tags.length ? ` (${tags.join("/")})` : ""}`;
  };

  const hasSlotA = Number(a.slot_machines || 0) > 0 || (Array.isArray(a.slot_machine_results) && a.slot_machine_results.length > 0);
  const hasSlotB = Number(b.slot_machines || 0) > 0 || (Array.isArray(b.slot_machine_results) && b.slot_machine_results.length > 0);
  const showSlotRow = anyEast || hasSlotA || hasSlotB;

  const hasCrA = Number(a.note_cold_resist_carry_stars || 0) > 0
    || Number(a.note_cold_resist_trigger_stars || 0) > 0
    || Number(a.note_cold_resist_skill_level || 0) > 0;
  const hasCrB = Number(b.note_cold_resist_carry_stars || 0) > 0
    || Number(b.note_cold_resist_trigger_stars || 0) > 0
    || Number(b.note_cold_resist_skill_level || 0) > 0;
  const showColdResistRow = hasCrA || hasCrB;

  const hasSpA = Number(a.note_superpower_carry_stars || 0) > 0 || Number(a.note_superpower_trigger_stars || 0) > 0;
  const hasSpB = Number(b.note_superpower_carry_stars || 0) > 0 || Number(b.note_superpower_trigger_stars || 0) > 0;
  const showSuperpowerRow = anyEast || hasSpA || hasSpB;

  const fmtColdResist = (r, hasCr) => {
    if (!hasCr) return "无";
    const lvPrefix = Number(r.note_cold_resist_skill_level || 0) > 0 ? `Lv.${r.note_cold_resist_skill_level} · ` : "";
    return `${lvPrefix}${Number(r.note_cold_resist_trigger_stars || 0)}★ (${Number(r.note_cold_resist_trigger_count || 0)}次 / 携${Number(r.note_cold_resist_carry_stars || 0)}★)`;
  };

  const rows = [
    ...(isBlizzA !== isBlizzB ? [["剧本模式", isBlizzA ? "雪原" : "东部", isBlizzB ? "雪原" : "东部", null, false]] : []),
    ["最终评分", a.final_rank, b.final_rank, b.final_rank - a.final_rank, false],
    ["六维总和", a.stat_sum, b.stat_sum, b.stat_sum - a.stat_sum, false],
    ...STAT_LIST.map((st) => {
      const va = Number((a.final_stats || {})[st.id] || 0);
      const vb = Number((b.final_stats || {})[st.id] || 0);
      return [`属性 · ${st.name}`, `${va} / ${(a.prop_max || {})[st.id] || "-"}`, `${vb} / ${(b.prop_max || {})[st.id] || "-"}`, vb - va, false];
    }),
    ["军师吻合率", Number(a.coach_match_pct || 0).toFixed(1) + "%", Number(b.coach_match_pct || 0).toFixed(1) + "%", Number(b.coach_match_pct || 0) - Number(a.coach_match_pct || 0), false],
    ["回合平均 EV 差", Number(a.avg_turn_ev_loss || 0).toFixed(1), Number(b.avg_turn_ev_loss || 0).toFixed(1), Number(b.avg_turn_ev_loss || 0) - Number(a.avg_turn_ev_loss || 0), true],
    ...(Number(a.train_luck_turns || 0) > 0 && Number(b.train_luck_turns || 0) > 0 ? [[
      "训练运气 (估)",
      (Number(a.train_luck_diff || 0) >= 0 ? "+" : "") + Math.round(Number(a.train_luck_diff || 0)),
      (Number(b.train_luck_diff || 0) >= 0 ? "+" : "") + Math.round(Number(b.train_luck_diff || 0)),
      Math.round(Number(b.train_luck_diff || 0) - Number(a.train_luck_diff || 0)),
      false,
    ]] : []),
    ...(Number(a.train_coop_turns || 0) > 0 && Number(b.train_coop_turns || 0) > 0 ? [[
      "表情一致",
      `${Number(a.train_bingo_count || 0)} / ${Number(a.train_coop_turns || 0)} (${Number(a.train_bingo_pct || 0).toFixed(1)}%)`,
      `${Number(b.train_bingo_count || 0)} / ${Number(b.train_coop_turns || 0)} (${Number(b.train_bingo_pct || 0).toFixed(1)}%)`,
      Number(b.train_bingo_pct || 0) - Number(a.train_bingo_pct || 0),
      false,
    ]] : []),
    ["器材 T15 满级数", a.crit_maxed_by_t15, b.crit_maxed_by_t15, b.crit_maxed_by_t15 - a.crit_maxed_by_t15, false],
    ["商店购买数", a.store_buys, b.store_buys, b.store_buys - a.store_buys, false],
    ...(anyBlizz ? [
      [
        "营地汇总等级",
        isBlizzA ? `Lv${bldA.total}` : "—",
        isBlizzB ? `Lv${bldB.total}` : "—",
        isBlizzA && isBlizzB ? bldB.total - bldA.total : null,
        false,
      ],
      [
        "建筑 · 球场 / 餐车 / 营舍",
        isBlizzA ? `球${bldA.court} / 餐${bldA.diner} / 营${bldA.camp}` : "—",
        isBlizzB ? `球${bldB.court} / 餐${bldB.diner} / 营${bldB.camp}` : "—",
        isBlizzA && isBlizzB ? (bldB.court + bldB.diner + bldB.camp) - (bldA.court + bldA.diner + bldA.camp) : null,
        false,
      ],
      [
        "终局温度",
        isBlizzA ? formatTempC(a.final_temperature) : "—",
        isBlizzB ? formatTempC(b.final_temperature) : "—",
        (isBlizzA && isBlizzB && a.final_temperature != null && b.final_temperature != null)
          ? Number(b.final_temperature) - Number(a.final_temperature)
          : null,
        false,
      ],
      [
        "暴风雪通关",
        fmtBlizzPass(isBlizzA, bsA),
        fmtBlizzPass(isBlizzB, bsB),
        (isBlizzA && isBlizzB && bsA.total > 0 && bsB.total > 0) ? bsB.pass - bsA.pass : null,
        false,
      ],
      ...(anyMaster ? [[
        "雪灯祭",
        chA === 6 ? (a.witch_burst_triggered ? "🏮 已开启" : "未开启") : "—",
        chB === 6 ? (b.witch_burst_triggered ? "🏮 已开启" : "未开启") : "—",
        null,
        false,
      ]] : []),
    ] : []),
    ...(showSlotRow ? [[
      "经理转盘",
      `${a.slot_machines}${Number(a.slot_success_count || 0) + Number(a.slot_fail_count || 0) > 0 ? ` (${a.slot_success_count}中${a.slot_fail_count}黑)` : ""}`,
      `${b.slot_machines}${Number(b.slot_success_count || 0) + Number(b.slot_fail_count || 0) > 0 ? ` (${b.slot_success_count}中${b.slot_fail_count}黑)` : ""}`,
      b.slot_machines - a.slot_machines,
      false,
    ]] : []),
    ["笔记继承彩蛋", a.note_egg_seen === true ? `有 (${a.note_egg_seen_count || 1}次)` : (a.note_egg_seen === false ? "无" : "未统计"), b.note_egg_seen === true ? `有 (${b.note_egg_seen_count || 1}次)` : (b.note_egg_seen === false ? "无" : "未统计"), Number(b.note_egg_seen_count || 0) - Number(a.note_egg_seen_count || 0), false],
    ...(showColdResistRow ? [[
      "踏雪游龙",
      fmtColdResist(a, hasCrA),
      fmtColdResist(b, hasCrB),
      Number(b.note_cold_resist_trigger_stars || 0) - Number(a.note_cold_resist_trigger_stars || 0),
      false,
    ]] : []),
    ...(showSuperpowerRow ? [[
      "经理的超能力",
      a.note_superpower_trigger_stars != null ? `${a.note_superpower_trigger_stars}★ (${a.note_superpower_trigger_count || 0}次/+${a.note_superpower_stat_gain || 0})` : "未统计",
      b.note_superpower_trigger_stars != null ? `${b.note_superpower_trigger_stars}★ (${b.note_superpower_trigger_count || 0}次/+${b.note_superpower_stat_gain || 0})` : "未统计",
      Number(b.note_superpower_trigger_stars || 0) - Number(a.note_superpower_trigger_stars || 0),
      false,
    ]] : []),
  ];

  swapContentSmoothly(area, () => {
    area.innerHTML = `
      <section class="panel">
        <div class="panel-head">
          <div>
            <h2 class="panel-title">双局对比（B 相对 A 差值）</h2>
            <p class="panel-sub">A：${esc(a.main_name)} ${a.final_rank} (${esc(a.date_label)}) &nbsp;vs&nbsp; B：${esc(b.main_name)} ${b.final_rank} (${esc(b.date_label)})</p>
          </div>
          <button type="button" class="action-btn" id="btn-exit-cmp">退出对比</button>
        </div>
        <div class="table-wrap" tabindex="0" role="region" aria-label="双局对比指标表">
          <table class="data-table">
            <thead>
              <tr>
                <th>指标</th>
                <th>A · ${esc(a.main_name)} (${a.final_rank})${anyBlizz ? ` <span class="badge ${isBlizzA ? "badge-ice" : "badge-muted"}" style="margin-left:4px">${isBlizzA ? "❄️ 雪原" : "东部"}</span>` : ""}</th>
                <th>B · ${esc(b.main_name)} (${b.final_rank})${anyBlizz ? ` <span class="badge ${isBlizzB ? "badge-ice" : "badge-muted"}" style="margin-left:4px">${isBlizzB ? "❄️ 雪原" : "东部"}</span>` : ""}</th>
                <th>B - A</th>
              </tr>
            </thead>
            <tbody>
              ${rows.map(([label, va, vb, diff, inv]) => `
                <tr>
                  <td style="font-weight:600">${esc(label)}</td>
                  <td>${esc(va)}</td>
                  <td>${esc(vb)}</td>
                  <td>${diffSpan(diff, inv)}</td>
                </tr>
              `).join("")}
            </tbody>
          </table>
        </div>
      </section>
    `;

    $("btn-exit-cmp").addEventListener("click", () => {
      state.compareIds = [];
      syncRunsListSelectionState();
      selectRun(b.run_id);
    });
  }, { animateHeight: false, fade: true });
}
