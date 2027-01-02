import { state, hooks } from "./state.js";
import {
  $,
  esc,
  setConnBadge,
  renderMarkdown,
  syncSlidingPill,
  syncAllSliders,
  triggerTempClass,
  showNoteUndoToast,
  swapContentSmoothly,
  bindImeSafeInput,
  openOverlayA11y,
  closeOverlayA11y,
  prefersReducedMotion,
} from "./utils.js";
import { apiGet, loadCoreData, loadProfilesStatus, switchActiveProfile, computeBoxPoolFingerprint, invalidateCompatCache, scheduleCompatPrewarm } from "./api.js";
import {
  isCelebrationEnabled,
  setCelebrationEnabled,
  syncCelebrationState,
  burstCelebration,
  bindBrandBallEasterEgg,
  exposeCelebrationHelpers,
} from "./celebrations.js";
import { initChristmasFestival } from "./festival.js";
import {
  initFeedbackModal,
  openFeedbackModal,
  closeFeedbackModal,
  isFeedbackModalOpen,
  syncFeedbackOnlineState,
} from "./feedback_modal.js";
import {
  renderOverview,
  playFreshOverviewCelebrationIfVisible,
  renderDailyPanel,
  refreshDailyProgressSilently,
  renderTrendChart,
  renderCloudSyncPanel,
  pollRosterLiveScan,
  stopRosterPollTimer,
  startRosterPollTimer,
  refreshRosterSummarySilently,
} from "./view_overview.js";
import {
  renderRunsList,
  selectRun,
  renderRunCompare,
  clearRunDetailCache,
  cancelRunsPrefetch,
  scheduleRunsPrefetch,
  syncRunsListSelectionState,
} from "./view_runs.js";
import {
  initBoxControls,
  loadPlanner,
  ensurePlannerReady,
  syncPlannerCharFromLive,
  openPlannerForChar,
  renderPlannerNotes,
  renderPlannerEquips,
} from "./view_planner.js";
import {
  _clearEquipLiveTimer,
  _clearNoteLiveTimer,
  _pollEquipLiveScan,
  _pollNoteLiveScan,
  renderBoxSubTab,
  playFreshRainbowNoteCelebrationIfVisible,
} from "./view_box.js";
import { ensureBattlesReady, renderBattlesRoot, selectBattle } from "./view_battles.js";
import { ensureCardSwapReady, renderCardSwapView, handleCardSwapPaste } from "./view_card_swap.js";
import {
  startLiveLoop,
  stopLiveLoop,
  startLiveKeepAlive,
  stopLiveKeepAlive,
  pollLiveBackground,
  pollLiveNow,
  renderLive,
  openLiveDrawer,
  closeLiveDrawer,
  toggleLiveDrawer,
  updateLivePulseUI,
  renderOverviewLiveBanner,
  isLivePopoutOpen,
  toggleLivePopout,
  toggleLiveDensity,
  toggleLiveCustomize,
} from "./view_live.js";
import {
  getCompatChar,
  charMatchesQuery,
  findBestAutoPairForCore,
  ensureCompatReady,
  syncCompatCoreFromLive,
  openCompatForCore,
  openCompatForCombo,
  openCompatReverseForNote,
  renderCompatView,
  openQuickPicker,
  closeQuickPicker,
  getPickerFilteredItems,
  renderQuickPicker,
} from "./view_compat.js";

const _viewScrollY = new Map();

function _isValidView(name) {
  return Boolean(name && document.querySelector(`.nav-btn[data-view="${name}"]`));
}

function _resolveViewFromLocation() {
  try {
    const h = (window.location.hash || "").replace(/^#/, "").trim();
    if (_isValidView(h)) return h;
    const q = (new URLSearchParams(window.location.search || "").get("view") || "").trim();
    if (_isValidView(q)) return q;
  } catch (_) {}
  return "";
}

function _syncNavScrollFade() {
  const nav = document.querySelector(".main-nav");
  if (!nav) return;
  const overflowing = nav.scrollWidth > nav.clientWidth + 2;
  nav.classList.toggle("is-overflowing", overflowing);
  nav.classList.toggle("can-scroll-left", overflowing && nav.scrollLeft > 2);
  nav.classList.toggle("can-scroll-right", overflowing && nav.scrollLeft + nav.clientWidth < nav.scrollWidth - 2);
}

function _syncViewHistory(viewName, { fromHistory = false, replaceHistory = false } = {}) {
  if (fromHistory) return;
  const targetHash = `#${viewName}`;
  try {
    if (replaceHistory) {
      window.history.replaceState({ view: viewName }, "", targetHash);
    } else if (window.location.hash !== targetHash) {
      window.history.pushState({ view: viewName }, "", targetHash);
    }
  } catch (_) {
    try {
      if (window.location.hash !== targetHash) {
        window.location.hash = targetHash;
      }
    } catch (__) {}
  }
}

function switchView(viewName, opts = {}) {
  const targetView = _isValidView(viewName) ? viewName : "overview";
  const prevView = state.view;
  const { fromHistory = false, replaceHistory = false, scrollTop = false } = opts || {};

  if (prevView && prevView !== targetView) {
    _viewScrollY.set(prevView, window.scrollY || window.pageYOffset || 0);
  }

  state.view = targetView;
  let activeNavBtn = null;
  document.querySelectorAll(".nav-btn").forEach((btn) => {
    const active = btn.dataset.view === targetView;
    btn.classList.toggle("active", active);
    btn.setAttribute("aria-selected", active ? "true" : "false");
    if (active) activeNavBtn = btn;
  });
  document.querySelectorAll(".view-panel").forEach((p) => {
    p.classList.toggle("active", p.id === "view-" + targetView);
  });

  if (scrollTop) {
    window.scrollTo({ top: 0, behavior: "auto" });
  } else if (prevView !== targetView) {
    const savedY = _viewScrollY.has(targetView) ? _viewScrollY.get(targetView) : 0;
    window.scrollTo({ top: savedY, behavior: "auto" });
  }

  _syncViewHistory(targetView, { fromHistory, replaceHistory });

  if (activeNavBtn && typeof activeNavBtn.scrollIntoView === "function") {
    try {
      activeNavBtn.scrollIntoView({
        inline: "center",
        block: "nearest",
        behavior: prefersReducedMotion() ? "auto" : "smooth",
      });
    } catch (_) {}
  }

  syncSlidingPill(document.querySelector(".main-nav"), ".nav-btn.active");
  requestAnimationFrame(() => {
    syncAllSliders(true);
    _syncNavScrollFade();
  });
  if (targetView === "overview") {
    requestAnimationFrame(() => playFreshOverviewCelebrationIfVisible());
    if (state.online && state.rosterLiveScan && state.rosterLiveScan.active && !state.rosterLiveScan.timer) {
      pollRosterLiveScan();
      startRosterPollTimer();
    } else if (state.online) {
      refreshRosterSummarySilently();
      refreshDailyProgressSilently();
    }
  }
  if (targetView === "runs") {
    if (!state.selectedRunId && state.overview && state.overview.runs.length) {
      const latest = state.overview.runs[state.overview.runs.length - 1];
      selectRun(latest.run_id);
    } else if (state.selectedRunId) {
      scheduleRunsPrefetch(state.selectedRunId);
    }
  } else {
    cancelRunsPrefetch();
  }
  if (targetView === "box") {
    ensurePlannerReady(false);
    requestAnimationFrame(() => playFreshRainbowNoteCelebrationIfVisible());
    if (state.online && state.equipLiveScan.active && !state.equipLiveScan.timer) {
      _pollEquipLiveScan();
      state.equipLiveScan.timer = setInterval(_pollEquipLiveScan, 550);
    }
    if (state.online && state.noteLiveScan.active && !state.noteLiveScan.timer) {
      _pollNoteLiveScan();
      state.noteLiveScan.timer = setInterval(_pollNoteLiveScan, 450);
    }
  } else {
    _clearEquipLiveTimer();
    _clearNoteLiveTimer();
  }
  if (targetView === "compat") {
    ensureCompatReady();
  }
  if (targetView === "plans") {
    renderPlansView();
  }
  if (targetView === "battles") {
    hooks.ensureBattlesReady?.();
  }
  if (targetView === "card_swap") {
    ensureCardSwapReady();
  }
}

function _formatPlanShortSource(relPath) {
  const raw = String(relPath || "").trim();
  if (!raw) return "";
  return raw.replace(/^(?:data\/plans|docs)\//i, "");
}

function renderPlansView() {
  const listEl = $("plans-list");
  const detailEl = $("plans-detail-area");
  const pillEl = $("plans-count-pill");
  if (!listEl || !detailEl) return;

  const plans = state.plans || [];
  if (pillEl) pillEl.textContent = `${plans.length} 份`;

  if (!plans.length) {
    listEl.innerHTML = `<div class="empty-state">data/plans/ 或 docs/ 下暂无计划与攻略文档</div>`;
    detailEl.innerHTML = `<div class="panel empty-state">把计划写进 data/plans/*.md 后点击右上角刷新即可显示</div>`;
    return;
  }

  if (!state.selectedPlanId || !plans.some((p) => p.id === state.selectedPlanId)) {
    state.selectedPlanId = plans[0].id;
  }

  listEl.innerHTML = plans.map((p) => {
    const active = p.id === state.selectedPlanId;
    const badgeCls = p.kind === "plan" ? "badge-accent" : "badge-gold";
    return `
      <div class="plan-card ${active ? "active" : ""}" data-plan-id="${esc(p.id)}">
        <div class="plan-card-top">
          <span class="badge ${badgeCls}">${esc(p.tag)}</span>
          <span class="plan-status">${esc(p.status)}</span>
        </div>
        <div class="plan-card-title">${esc(p.title)}</div>
        <div class="plan-card-summary">${esc(p.summary || "")}</div>
        <div class="plan-card-meta">
          <span class="plan-card-src" title="${esc(p.rel_path)}">${esc(_formatPlanShortSource(p.rel_path))}</span>
          <span class="plan-card-date">${esc(p.updated_at)}</span>
        </div>
      </div>
    `;
  }).join("");

  listEl.querySelectorAll("[data-plan-id]").forEach((el) => {
    el.addEventListener("click", () => {
      const nextId = el.dataset.planId;
      if (nextId === state.selectedPlanId) return;
      state.selectedPlanId = nextId;
      listEl.querySelectorAll("[data-plan-id]").forEach((card) => {
        card.classList.toggle("active", card.dataset.planId === nextId);
      });
      renderSelectedPlanDetail(plans, detailEl, { animate: true });
    });
  });

  renderSelectedPlanDetail(plans, detailEl, { animate: false });
}

function buildPlanCharResolver(cur) {
  const byKey = new Map();
  const register = (entry) => {
    if (!entry || !entry.id) return;
    const norm = {
      id: Number(entry.id),
      name: String(entry.name || ""),
      pos: String(entry.pos || ""),
      head: String(entry.head || ""),
    };
    const keys = new Set([
      String(norm.id),
      norm.name,
      entry.show_name || "",
      ...(Array.isArray(entry.aliases) ? entry.aliases : []),
    ]);
    for (const k of keys) {
      const t = String(k || "").trim();
      if (!t) continue;
      if (!byKey.has(t)) byKey.set(t, norm);
    }
  };

  for (const c of (state.compat && state.compat.characters) || []) {
    register({
      id: c.id,
      name: c.short_name || c.show_name || String(c.id),
      show_name: c.show_name,
      aliases: c.aliases,
      pos: c.pos || "",
      head: c.head || "",
    });
  }
  for (const c of (state.box && state.box.characters) || []) {
    register({
      id: c.id,
      name: c.short_name || c.show_name || String(c.id),
      show_name: c.show_name,
      pos: c.pos || "",
      head: c.head || "",
    });
  }
  for (const c of (cur && cur.related_chars) || []) {
    register({
      id: c.char_id,
      name: c.name || String(c.char_id),
      pos: c.position || "",
      head: c.head_url || "",
    });
  }

  return (rawKey) => {
    const k = String(rawKey || "").trim();
    if (!k) return null;
    if (byKey.has(k)) return byKey.get(k);
    // 兼容 "1038 降旗" 或 "降旗 (SF)" 写法
    const idMatch = k.match(/^(\d{4})\b/);
    if (idMatch && byKey.has(idMatch[1])) return byKey.get(idMatch[1]);
    const stripped = k.replace(/\s*[（(][^）)]*[）)]\s*$/, "").trim();
    if (stripped && byKey.has(stripped)) return byKey.get(stripped);
    return null;
  };
}

function renderSelectedPlanDetail(plans, detailEl, { animate = false } = {}) {
  const cur = plans.find((p) => p.id === state.selectedPlanId) || plans[0];
  if (!cur || !detailEl) return;
  const resolveChar = buildPlanCharResolver(cur);
  const hasChars = (cur.related_chars || []).length > 0;
  const charsRailHtml = hasChars
    ? `
      <aside class="panel plan-chars-rail" aria-label="快捷直达配装器">
        <div class="plan-chars-rail-head">
          <span class="plan-chars-rail-title">快捷直达配装器</span>
          <span class="panel-sub">${cur.related_chars.length} 位</span>
        </div>
        <div class="plan-chars-bar">
          ${cur.related_chars.map((c) => `
            <button type="button" class="plan-char-chip" data-jump-char="${c.char_id}" title="直达 ${esc(c.name)} 配装器">
              ${c.head_url ? `<img src="${esc(c.head_url)}" alt="${esc(c.name)}" />` : ""}
              <span class="chip-name">${esc(c.name)}</span>
              <span class="chip-pos">${esc(c.position)}</span>
            </button>
          `).join("")}
        </div>
      </aside>
    `
    : "";

  const paintDetail = () => {
    detailEl.innerHTML = `
      <div class="plan-doc-shell ${hasChars ? "has-rail" : ""}">
        <article class="panel plan-doc-panel">
          <div class="plan-doc-head">
            <div class="plan-doc-badges">
              <span class="badge ${cur.kind === "plan" ? "badge-accent" : "badge-gold"}">${esc(cur.tag)}</span>
              <span class="badge badge-green">${esc(cur.status)}</span>
              <span class="panel-sub">文件：<code>${esc(cur.rel_path)}</code> · 更新：${esc(cur.updated_at)}</span>
            </div>
          </div>
          <div class="md-body">${renderMarkdown(cur.markdown, { resolveChar })}</div>
        </article>
        ${charsRailHtml}
      </div>
    `;

    detailEl.querySelectorAll("[data-jump-char]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const cid = Number(btn.dataset.jumpChar);
        if (!cid) return;
        openPlannerForChar(cid, { manual: true, scrollTop: true });
      });
    });
  };

  if (animate) {
    swapContentSmoothly(detailEl, paintDetail, { animateHeight: false, fade: true });
  } else {
    paintDetail();
    triggerTempClass(detailEl, "hc-swap-in", 210);
  }
}

const THEME_STORAGE_KEY = "lqsn_dash_theme_v1";
const THEME_MODES = ["light", "dark", "system"];
const ICON_SUN_SVG = '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.3" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2 12h2M20 12h2M4.93 19.07l1.41-1.41M17.66 6.34l1.41-1.41"/></svg>';
const ICON_MOON_SVG = '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.3" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"/></svg>';
const ICON_SYSTEM_THEME_SVG = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.0" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M5 19L19 5"/><circle cx="7.5" cy="7.5" r="2.2"/><path d="M7.5 2.5v1M2.5 7.5h1M4.0 4.0l.7.7M11.0 4.0l-.7.7M4.0 11.0l.7-.7"/><path d="M21.1 17.2a4.3 4.3 0 1 1-4.7-4.7 3.35 3.35 0 0 0 4.7 4.7z"/></svg>';
const _themeMediaQuery = window.matchMedia ? window.matchMedia("(prefers-color-scheme: dark)") : null;

function getSystemTheme() {
  return _themeMediaQuery && _themeMediaQuery.matches ? "dark" : "light";
}

function normalizeThemeMode(mode) {
  return THEME_MODES.includes(mode) ? mode : "system";
}

function readStoredThemeMode() {
  try {
    return normalizeThemeMode(localStorage.getItem(THEME_STORAGE_KEY));
  } catch (_) {
    return "system";
  }
}

function getCurrentThemeMode() {
  const attr = document.documentElement.getAttribute("data-theme-mode");
  if (THEME_MODES.includes(attr)) return attr;
  return readStoredThemeMode();
}

function resolveTheme(mode) {
  const m = normalizeThemeMode(mode);
  return m === "system" ? getSystemTheme() : m;
}

function syncCelebrationSettingControl(enabled) {
  const chk = $("setting-celebration-enabled");
  if (chk) chk.checked = Boolean(enabled);
}

function openSettingsDrawer() {
  const backdrop = $("settings-drawer-backdrop");
  const btn = $("btn-settings");
  if (!backdrop) return;
  if (state.liveDrawerOpen) {
    closeLiveDrawer();
  }
  state.settingsDrawerOpen = true;
  backdrop.classList.remove("hidden");
  backdrop.setAttribute("aria-hidden", "false");
  openOverlayA11y(backdrop, {
    focusTarget: $("btn-settings-drawer-close"),
    triggerEl: btn,
  });
  requestAnimationFrame(() => {
    backdrop.classList.add("open");
    syncSlidingPill($("setting-theme-seg"), ".seg-btn.active", { immediate: true });
  });
  if (btn) {
    btn.setAttribute("aria-expanded", "true");
    btn.classList.add("is-open");
  }
}

function closeSettingsDrawer() {
  const backdrop = $("settings-drawer-backdrop");
  const btn = $("btn-settings");
  state.settingsDrawerOpen = false;
  if (btn) {
    btn.setAttribute("aria-expanded", "false");
    btn.classList.remove("is-open");
  }
  if (!backdrop) return;
  closeOverlayA11y(backdrop);
  backdrop.classList.remove("open");
  backdrop.setAttribute("aria-hidden", "true");
  setTimeout(() => {
    if (!state.settingsDrawerOpen) backdrop.classList.add("hidden");
  }, 200);
}

function toggleSettingsDrawer() {
  if (state.settingsDrawerOpen) closeSettingsDrawer();
  else openSettingsDrawer();
}

function updateThemeControls(mode, resolved) {
  const m = normalizeThemeMode(mode);
  const res = resolved === "dark" ? "dark" : "light";
  const btn = $("btn-theme");
  if (btn) {
    if (m === "light") {
      btn.innerHTML = ICON_SUN_SVG;
      btn.title = "主题：日间（点击切换夜间）";
    } else if (m === "dark") {
      btn.innerHTML = ICON_MOON_SVG;
      btn.title = "主题：夜间（点击切换随系统）";
    } else {
      btn.innerHTML = ICON_SYSTEM_THEME_SVG;
      btn.title = `主题：随系统 · 当前${res === "dark" ? "深色" : "浅色"}（点击切换日间）`;
    }
    btn.dataset.themeMode = m;
    btn.setAttribute("aria-label", btn.title);
  }
  const seg = $("setting-theme-seg");
  if (seg) {
    seg.querySelectorAll(".seg-btn[data-theme-mode]").forEach((el) => {
      const active = el.dataset.themeMode === m;
      el.classList.toggle("active", active);
      el.setAttribute("aria-pressed", active ? "true" : "false");
    });
    syncSlidingPill(seg, ".seg-btn.active", { immediate: !state.settingsDrawerOpen });
  }
}

function applyThemeMode(nextMode, { persist = true, animateOriginEl = null, popBtn = false, toastOnSameResolved = false } = {}) {
  const mode = normalizeThemeMode(nextMode);
  const prevMode = document.documentElement.getAttribute("data-theme-mode");
  const prevResolved = document.documentElement.getAttribute("data-theme") || "light";
  const resolved = resolveTheme(mode);
  const resolvedChanged = prevResolved !== resolved;
  const modeChanged = prevMode !== mode;
  const btn = $("btn-theme");

  const commit = () => {
    document.documentElement.setAttribute("data-theme-mode", mode);
    document.documentElement.setAttribute("data-theme", resolved);
    if (persist) {
      try { localStorage.setItem(THEME_STORAGE_KEY, mode); } catch (_) {}
    }
    updateThemeControls(mode, resolved);
    if (popBtn && btn) triggerTempClass(btn, "is-theme-pop", 280);
    if (resolvedChanged) renderTrendChart();
  };

  const maybeNotifySameResolved = () => {
    if (!toastOnSameResolved || resolvedChanged || !modeChanged) return;
    if (mode === "system") {
      showNoteUndoToast(`主题：随系统（当前${resolved === "dark" ? "深色" : "浅色"}）`);
    } else if (mode === "light") {
      showNoteUndoToast("主题：已切换为日间模式");
    } else {
      showNoteUndoToast("主题：已切换为夜间模式");
    }
  };

  const reduceMotion = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  if (animateOriginEl && resolvedChanged && !reduceMotion && typeof document.startViewTransition === "function") {
    const rect = animateOriginEl.getBoundingClientRect();
    const cx = rect.left + rect.width / 2;
    const cy = rect.top + rect.height / 2;
    const endR = Math.hypot(Math.max(cx, window.innerWidth - cx), Math.max(cy, window.innerHeight - cy));
    try {
      const vt = document.startViewTransition(() => commit());
      vt.ready.then(() => {
        document.documentElement.animate(
          { clipPath: [`circle(0px at ${cx}px ${cy}px)`, `circle(${endR}px at ${cx}px ${cy}px)`] },
          { duration: 300, easing: "cubic-bezier(0.22, 1, 0.36, 1)", pseudoElement: "::view-transition-new(root)" }
        );
      }).catch(() => {});
      return;
    } catch (_) {}
  }

  commit();
  maybeNotifySameResolved();
}

function bindEvents() {
  const navBtns = [...document.querySelectorAll(".nav-btn")];
  navBtns.forEach((btn, idx) => {
    btn.addEventListener("click", () => switchView(btn.dataset.view));
    btn.addEventListener("keydown", (e) => {
      if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(e.key)) return;
      e.preventDefault();
      let nextIdx = idx;
      if (e.key === "ArrowRight") nextIdx = (idx + 1) % navBtns.length;
      else if (e.key === "ArrowLeft") nextIdx = (idx - 1 + navBtns.length) % navBtns.length;
      else if (e.key === "Home") nextIdx = 0;
      else if (e.key === "End") nextIdx = navBtns.length - 1;
      const target = navBtns[nextIdx];
      if (target) {
        target.focus();
        switchView(target.dataset.view);
      }
    });
  });

  const celChk = $("setting-celebration-enabled");
  if (celChk) {
    celChk.addEventListener("change", () => {
      const next = setCelebrationEnabled(celChk.checked);
      syncCelebrationSettingControl(next);
      showNoteUndoToast(next ? "已开启突破纪念彩蛋动效" : "已静默纪念彩蛋动效（保留静态纪念章）");
    });
  }
  const celTestBtn = $("btn-setting-cel-test");
  if (celTestBtn) {
    celTestBtn.addEventListener("click", () => {
      if (!isCelebrationEnabled()) {
        showNoteUndoToast("当前已关闭动效，打开下方开关即可试放彩带");
        return;
      }
      burstCelebration(celTestBtn, { palette: "gold", count: 32 });
    });
  }

  bindBrandBallEasterEgg(document.querySelector(".brand-logo"));

  $("btn-theme").addEventListener("click", () => {
    const btn = $("btn-theme");
    const curMode = getCurrentThemeMode();
    const nextIdx = (THEME_MODES.indexOf(curMode) + 1) % THEME_MODES.length;
    applyThemeMode(THEME_MODES[nextIdx], {
      persist: true,
      animateOriginEl: btn,
      popBtn: true,
      toastOnSameResolved: true,
    });
  });

  const themeSeg = $("setting-theme-seg");
  if (themeSeg) {
    themeSeg.querySelectorAll(".seg-btn[data-theme-mode]").forEach((segBtn) => {
      segBtn.addEventListener("click", () => {
        const nextMode = segBtn.dataset.themeMode;
        if (nextMode === getCurrentThemeMode()) return;
        applyThemeMode(nextMode, {
          persist: true,
          animateOriginEl: segBtn,
          popBtn: true,
          toastOnSameResolved: true,
        });
      });
    });
  }

  const handleSystemThemeChange = () => {
    if (getCurrentThemeMode() !== "system") return;
    applyThemeMode("system", { persist: false, animateOriginEl: null, popBtn: false, toastOnSameResolved: false });
  };
  if (_themeMediaQuery) {
    if (typeof _themeMediaQuery.addEventListener === "function") {
      _themeMediaQuery.addEventListener("change", handleSystemThemeChange);
    } else if (typeof _themeMediaQuery.addListener === "function") {
      _themeMediaQuery.addListener(handleSystemThemeChange);
    }
  }

  window.addEventListener("storage", (e) => {
    if (e.key !== THEME_STORAGE_KEY) return;
    applyThemeMode(normalizeThemeMode(e.newValue), {
      persist: false,
      animateOriginEl: null,
      popBtn: false,
      toastOnSameResolved: false,
    });
  });

  const mainNav = document.querySelector(".main-nav");
  if (mainNav) {
    mainNav.addEventListener("scroll", _syncNavScrollFade, { passive: true });
  }

  const handleHistoryNav = (e) => {
    const fromState = e && e.state && e.state.view;
    const resolved = _isValidView(fromState) ? fromState : (_resolveViewFromLocation() || "overview");
    if (resolved !== state.view) {
      switchView(resolved, { fromHistory: true });
    }
  };
  window.addEventListener("popstate", handleHistoryNav);
  window.addEventListener("hashchange", handleHistoryNav);

  let resizeTimer = null;
  window.addEventListener("resize", () => {
    syncAllSliders(true);
    _syncNavScrollFade();
    if (state.view !== "overview") return;
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(() => renderTrendChart(), 120);
  });

  // 若浏览器保留了旧作战室标签页，应用重启后切回标签页时自动重连在线服务
  if (window.location && /^https?:$/i.test(window.location.protocol)) {
    let reconnectBusy = false;
    const tryAutoReconnect = async () => {
      if (state.online || state.refreshing || reconnectBusy) return;
      reconnectBusy = true;
      try {
        clearRunDetailCache();
        await loadCoreData();
        if (state.online) {
          if (state.liveDrawerOpen || isLivePopoutOpen()) startLiveLoop();
          startLiveKeepAlive();
          if (state.view === "box") ensurePlannerReady(true);
          if (state.view === "runs" && state.selectedRunId) selectRun(state.selectedRunId);
          if (state.view === "battles") hooks.ensureBattlesReady?.(true);
          if (state.view === "card_swap") ensureCardSwapReady({ forceServer: true });
        }
      } finally {
        reconnectBusy = false;
      }
    };
    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState === "visible") tryAutoReconnect();
    });
    window.addEventListener("focus", tryAutoReconnect);
  }

  const btnExportDiag = $("btn-export-diag");
  if (btnExportDiag) {
    btnExportDiag.addEventListener("click", () => {
      if (!state.online) {
        showNoteUndoToast("当前为离线静态快照模式，请通过桌面控制台启动本地作战室后再导出诊断包");
        return;
      }
      window.location.href = "/api/export-diag";
    });
  }

  const btnCopyAiPrompt = $("btn-copy-ai-prompt");
  if (btnCopyAiPrompt) {
    btnCopyAiPrompt.addEventListener("click", async () => {
      const promptEl = $("ai-collab-prompt-text");
      const tipEl = $("ai-collab-copy-tip");
      const txt = promptEl ? promptEl.textContent.trim() : "";
      if (!txt) return;
      try {
        if (navigator.clipboard && navigator.clipboard.writeText) {
          await navigator.clipboard.writeText(txt);
        } else {
          const ta = document.createElement("textarea");
          ta.value = txt;
          document.body.appendChild(ta);
          ta.select();
          document.execCommand("copy");
          document.body.removeChild(ta);
        }
        if (tipEl) tipEl.textContent = "✅ 已复制！直接粘贴发给你的 AI Agent 即可";
        const origLabel = btnCopyAiPrompt.dataset.origLabel || btnCopyAiPrompt.textContent;
        btnCopyAiPrompt.dataset.origLabel = origLabel;
        btnCopyAiPrompt.textContent = "✓ 已复制提示词";
        btnCopyAiPrompt.classList.add("is-copied");
        clearTimeout(btnCopyAiPrompt._copyResetTimer);
        btnCopyAiPrompt._copyResetTimer = setTimeout(() => {
          btnCopyAiPrompt.textContent = origLabel;
          btnCopyAiPrompt.classList.remove("is-copied");
        }, 1600);
      } catch (_) {
        if (tipEl) tipEl.textContent = "请手动选中上方提示词复制";
      }
    });
  }

  $("btn-refresh-all").addEventListener("click", async () => {
    if (state.refreshing) return;
    const btn = $("btn-refresh-all");
    state.refreshing = true;
    if (btn) {
      btn.disabled = true;
      btn.classList.add("is-spinning");
    }
    let refreshInfo = null;
    try {
      if (state.online) {
        setConnBadge(true, "正在扫描战绩与同步归档…");
        try {
          const resp = await fetch("/api/refresh", { method: "POST", cache: "no-store" });
          if (resp.ok) {
            refreshInfo = await resp.json();
            if (refreshInfo && refreshInfo.sync_meta) {
              state.lastSyncMeta = { ...refreshInfo.sync_meta };
            }
          }
        } catch (_) {}
      }
      clearRunDetailCache();
      if (state.view !== "box") {
        state.plannerData = null;
      }
      state.compatRevData = null;
      state.battlesData = null;
      state.battleDetailCache = {};
      state.battleCharCache = {};
      await loadCoreData({ refreshPlanner: true, refreshCompat: true });
      if (state.view === "runs") {
        const allRuns = (state.overview && state.overview.runs) || [];
        if (state.compareIds.length === 2) {
          renderRunCompare(state.compareIds[0], state.compareIds[1]);
        } else if (refreshInfo && refreshInfo.new_runs > 0 && allRuns.length) {
          selectRun(allRuns[allRuns.length - 1].run_id);
        } else if (state.selectedRunId && allRuns.some((r) => r.run_id === state.selectedRunId)) {
          selectRun(state.selectedRunId);
        } else if (allRuns.length) {
          selectRun(allRuns[allRuns.length - 1].run_id);
        }
      }
      if (state.view === "battles") hooks.ensureBattlesReady?.(true);
      if (state.view === "card_swap") ensureCardSwapReady({ forceServer: true });
      if (state.liveDrawerOpen || isLivePopoutOpen()) pollLiveNow();

      if (refreshInfo && refreshInfo.runs_error) {
        setConnBadge(false, "扫描异常：" + refreshInfo.runs_error);
      } else if (refreshInfo && refreshInfo.new_runs > 0) {
        setConnBadge(true, `✓ 新增 ${refreshInfo.new_runs} 局 (${refreshInfo.refreshed_at || ""})`);
        setTimeout(() => { if (!state.refreshing && state.liveLast) updateLivePulseUI(state.liveLast); }, 3500);
      } else if (refreshInfo && refreshInfo.runs_scanned) {
        setConnBadge(true, `✓ 已同步 ${refreshInfo.runs_total} 局`);
        setTimeout(() => { if (!state.refreshing && state.liveLast) updateLivePulseUI(state.liveLast); }, 2600);
      } else if (state.online) {
        setConnBadge(true, "✓ 已刷新");
        setTimeout(() => { if (!state.refreshing && state.liveLast) updateLivePulseUI(state.liveLast); }, 2200);
      }
    } finally {
      if (btn) {
        btn.classList.remove("is-spinning");
        btn.disabled = false;
      }
      state.refreshing = false;
    }
  });

  // 趋势图控制
  const trendSnowBtn = $("btn-trend-only-snow");
  if (trendSnowBtn) {
    trendSnowBtn.addEventListener("click", () => {
      state.trendOnlySnow = !state.trendOnlySnow;
      trendSnowBtn.classList.toggle("active", state.trendOnlySnow);
      trendSnowBtn.setAttribute("aria-pressed", state.trendOnlySnow ? "true" : "false");
      renderOverview();
      triggerTempClass($("trend-chart"), "hc-swap-in", 200);
    });
  }
  $("trend-char-filter").addEventListener("change", (e) => {
    state.trendChar = e.target.value;
    renderTrendChart();
    triggerTempClass($("trend-chart"), "hc-swap-in", 200);
  });
  $("trend-range-seg").querySelectorAll(".seg-btn").forEach((b) => {
    b.addEventListener("click", () => {
      if (b.classList.contains("active")) return;
      const seg = $("trend-range-seg");
      seg.querySelectorAll(".seg-btn").forEach((x) => x.classList.remove("active"));
      b.classList.add("active");
      syncSlidingPill(seg);
      state.trendLimit = Number(b.dataset.limit || 0);
      renderTrendChart();
      triggerTempClass($("trend-chart"), "hc-swap-in", 200);
    });
  });

  // 单局筛选
  bindImeSafeInput($("run-search"), (val) => {
    state.runSearch = val;
    renderRunsList();
  }, 160);
  const runChapterEl = $("run-chapter-filter");
  if (runChapterEl) {
    runChapterEl.addEventListener("change", (e) => {
      state.runChapter = e.target.value;
      renderRunsList();
    });
  }
  $("run-char-filter").addEventListener("change", (e) => {
    state.runChar = e.target.value;
    renderRunsList();
  });
  const sortRankEl = $("run-sort-rank");
  if (sortRankEl) {
    sortRankEl.addEventListener("change", (e) => {
      state.runSortByRank = e.target.checked;
      renderRunsList();
    });
  }
  $("btn-clear-compare").addEventListener("click", () => {
    state.compareIds = [];
    syncRunsListSelectionState();
    if (state.selectedRunId) selectRun(state.selectedRunId);
  });

  // 配对器控制（角色切换统一收口至顶部角色卡片点击，与笔记规划一致）
  $("planner-focus-select").addEventListener("change", (e) => {
    state.plannerFocus = e.target.value;
    loadPlanner();
  });
  const targetPosSel = $("planner-target-pos-select");
  if (targetPosSel) {
    targetPosSel.addEventListener("change", (e) => {
      state.plannerTargetPos = e.target.value || "";
      targetPosSel.classList.toggle("is-cross", Boolean(state.plannerTargetPos));
      loadPlanner({ syncTargetPos: true });
    });
  }
  $("planner-note-tab").querySelectorAll(".seg-btn").forEach((b) => {
    b.addEventListener("click", () => {
      if (b.classList.contains("active")) return;
      const seg = $("planner-note-tab");
      seg.querySelectorAll(".seg-btn").forEach((x) => x.classList.remove("active"));
      b.classList.add("active");
      syncSlidingPill(seg);
      state.plannerNoteTab = b.dataset.ntab;
      renderPlannerNotes();
    });
  });
  $("planner-equip-tab").querySelectorAll(".seg-btn").forEach((b) => {
    b.addEventListener("click", () => {
      if (b.classList.contains("active")) return;
      const seg = $("planner-equip-tab");
      seg.querySelectorAll(".seg-btn").forEach((x) => x.classList.remove("active"));
      b.classList.add("active");
      syncSlidingPill(seg);
      state.plannerEquipTab = b.dataset.etab;
      loadPlanner();
    });
  });

  // Box 下半区控制
  $("box-sub-seg").querySelectorAll(".seg-btn").forEach((b) => {
    b.addEventListener("click", () => {
      if (b.classList.contains("active")) return;
      const seg = $("box-sub-seg");
      seg.querySelectorAll(".seg-btn").forEach((x) => x.classList.remove("active"));
      b.classList.add("active");
      syncSlidingPill(seg);
      state.boxSubTab = b.dataset.btab;
      renderBoxSubTab({ animate: true });
    });
  });
  const boxSnowBtn = $("btn-box-only-snow");
  if (boxSnowBtn) {
    boxSnowBtn.addEventListener("click", () => {
      state.boxOnlySnow = !state.boxOnlySnow;
      boxSnowBtn.classList.toggle("active", state.boxOnlySnow);
      boxSnowBtn.setAttribute("aria-pressed", state.boxOnlySnow ? "true" : "false");
      renderBoxSubTab();
    });
  }
  bindImeSafeInput($("box-search"), (val) => {
    state.boxSearch = val;
    renderBoxSubTab();
  }, 160);

  // 笔记规划沙盒与工作台控制
  $("btn-compat-autofill").addEventListener("click", () => {
    if (!state.compat) {
      ensureCompatReady();
      return;
    }
    const [sA, sB] = findBestAutoPairForCore(state.compatCoreId);
    state.compatSlotA = sA;
    state.compatSlotB = sB;
    renderCompatView();
  });
  $("btn-compat-swap").addEventListener("click", () => {
    const tmp = state.compatSlotA;
    state.compatSlotA = state.compatSlotB;
    state.compatSlotB = tmp;
    renderCompatView();
  });
  $("btn-compat-clear").addEventListener("click", () => {
    state.compatSlotA = null;
    state.compatSlotB = null;
    renderCompatView();
  });
  const compatModeBtns = [...$("compat-mode-seg").querySelectorAll("[data-cmode]")];
  compatModeBtns.forEach((b, idx) => {
    b.addEventListener("click", () => {
      if (b.dataset.cmode === state.compatSubMode) return;
      state.compatSubMode = b.dataset.cmode;
      renderCompatView();
    });
    b.addEventListener("keydown", (e) => {
      if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(e.key)) return;
      e.preventDefault();
      let nextIdx = idx;
      if (e.key === "ArrowRight") nextIdx = (idx + 1) % compatModeBtns.length;
      else if (e.key === "ArrowLeft") nextIdx = (idx - 1 + compatModeBtns.length) % compatModeBtns.length;
      else if (e.key === "Home") nextIdx = 0;
      else if (e.key === "End") nextIdx = compatModeBtns.length - 1;
      const target = compatModeBtns[nextIdx];
      if (target) {
        target.focus();
        if (target.dataset.cmode !== state.compatSubMode) {
          state.compatSubMode = target.dataset.cmode;
          renderCompatView();
        }
      }
    });
  });

  // 极速选人 / 选笔记浮层控制
  $("btn-picker-close").addEventListener("click", closeQuickPicker);
  $("compat-picker-modal").addEventListener("click", (e) => {
    if (e.target === $("compat-picker-modal")) closeQuickPicker();
  });
  $("picker-source-seg").querySelectorAll(".seg-btn").forEach((b) => {
    b.addEventListener("click", () => {
      const seg = $("picker-source-seg");
      state.picker.source = b.dataset.psrc;
      seg.querySelectorAll(".seg-btn").forEach((x) => x.classList.remove("active"));
      b.classList.add("active");
      syncSlidingPill(seg);
      renderQuickPicker();
      $("picker-search-input").focus();
    });
  });
  bindImeSafeInput($("picker-search-input"), (val) => {
    state.picker.search = val;
    renderQuickPicker();
  }, 120);
  $("picker-search-input").addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      const items = getPickerFilteredItems();
      if (items.length) {
        e.preventDefault();
        const picked = items[0];
        const cb = state.picker.onPick;
        closeQuickPicker();
        if (cb) cb(picked);
      }
    }
  });

  const isTextInputTarget = (el) => {
    if (!el || !(el instanceof HTMLElement)) return false;
    if (el.isContentEditable) return true;
    const tag = el.tagName;
    if (tag === "TEXTAREA" || tag === "SELECT") return true;
    if (tag === "INPUT") {
      const t = (el.type || "text").toLowerCase();
      return !["checkbox", "radio", "button", "submit", "reset"].includes(t);
    }
    return false;
  };

  const hasOpenOverlay = () => (
    isFeedbackModalOpen()
    || Boolean(state.picker.open)
    || Boolean(state.settingsDrawerOpen)
    || Boolean(state.liveDrawerOpen)
    || Boolean(document.querySelector(".hc-confirm-backdrop.is-open"))
  );

  const focusCurrentViewSearch = () => {
    let target = null;
    if (state.view === "runs") {
      target = $("run-search");
    } else if (state.view === "battles") {
      target = state.battlesView === "char" ? $("battle-char-filter-inp") : $("battle-search-input");
    } else if (state.view === "box") {
      target = $("box-search");
    } else if (state.view === "compat") {
      target = $("compat-fwd-search");
    } else if (state.view === "overview") {
      target = $("roster-kw-filter");
    }
    if (target && target.getClientRects().length > 0 && !target.closest(".hc-collapse:not(.is-open)")) {
      target.focus();
      if (typeof target.select === "function") target.select();
      return true;
    }
    return false;
  };

  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      if (document.querySelector(".hc-confirm-backdrop.is-open")) return;
      if (isFeedbackModalOpen()) {
        closeFeedbackModal();
      } else if (state.picker.open) {
        closeQuickPicker();
      } else if (state.settingsDrawerOpen) {
        closeSettingsDrawer();
      } else if (state.liveDrawerOpen) {
        closeLiveDrawer();
      }
      return;
    }

    if ((e.ctrlKey || e.metaKey) && !e.altKey && !e.shiftKey && String(e.key || "").toLowerCase() === "k") {
      if (isFeedbackModalOpen() || document.querySelector(".hc-confirm-backdrop.is-open")) return;
      if (state.picker.open) {
        e.preventDefault();
        closeQuickPicker();
        return;
      }
      if (state.view === "runs" || state.view === "battles") {
        if (focusCurrentViewSearch()) {
          e.preventDefault();
        }
        return;
      }
      e.preventDefault();
      if (state.settingsDrawerOpen) closeSettingsDrawer();
      if (state.liveDrawerOpen) closeLiveDrawer();
      const inCompat = state.view === "compat";
      openQuickPicker({
        target: inCompat ? "core" : "planner",
        title: inCompat ? "极速切换主力 C" : "极速选人 · 直达配装",
        allowNotes: false,
        currentId: inCompat ? state.compatCoreId : state.plannerCharId,
        onPick: (picked) => {
          if (!picked || !picked.char) return;
          if (inCompat) {
            openCompatForCore(picked.char.id);
          } else {
            openPlannerForChar(picked.char.id, { manual: true, scrollTop: true });
          }
        },
      });
      return;
    }

    if (e.key === "/" && !e.ctrlKey && !e.metaKey && !e.altKey && !isTextInputTarget(e.target) && !hasOpenOverlay()) {
      if (focusCurrentViewSearch()) {
        e.preventDefault();
      }
    }
  });

  // 多端加密漫游设置交互（默认关闭 · 自愿开启）
  const cloudGenBtn = $("btn-cloud-gen-pass");
  const cloudSaveBtn = $("btn-cloud-save");
  const cloudSyncBtn = $("btn-cloud-sync-now");
  const cloudMsg = $("cloud-sync-status-msg");
  const setCloudMsg = (txt) => {
    if (!cloudMsg) return;
    cloudMsg.dataset.sticky = "1";
    cloudMsg.textContent = txt;
  };
  if (cloudGenBtn) {
    cloudGenBtn.addEventListener("click", async () => {
      cloudGenBtn.disabled = true;
      try {
        const resp = await fetch("/api/cloud-sync/config", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ generate_passphrase: true, save_generated: false }),
        });
        const data = await resp.json().catch(() => ({}));
        if (resp.ok && data && data.generated_passphrase) {
          const passInp = $("cloud-sync-passphrase");
          if (passInp) passInp.value = data.generated_passphrase;
          const chk = $("cloud-sync-enabled");
          if (chk) chk.checked = true;
          setCloudMsg(`已生成口令「${data.generated_passphrase}」，请记下后点「保存设置」生效。`);
        }
      } catch (err) {
        setCloudMsg("生成口令失败：" + (err && err.message ? err.message : err));
      } finally {
        cloudGenBtn.disabled = false;
      }
    });
  }
  if (cloudSaveBtn) {
    cloudSaveBtn.addEventListener("click", async () => {
      cloudSaveBtn.disabled = true;
      try {
        const enabled = Boolean($("cloud-sync-enabled")?.checked);
        const passphrase = ($("cloud-sync-passphrase")?.value || "").trim();
        const endpoint = ($("cloud-sync-endpoint")?.value || "").trim();
        const payload = { enabled };
        if (passphrase) payload.passphrase = passphrase;
        if (endpoint) payload.endpoint = endpoint;
        const resp = await fetch("/api/cloud-sync/config", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
        const data = await resp.json().catch(() => ({}));
        if (resp.ok && data && data.ok) {
          state.cloudSync = data.status;
          renderCloudSyncPanel(data.status);
          setCloudMsg(enabled ? "已保存多端加密漫游设置，可点「立即同步」验证。" : "已关闭多端加密漫游。");
        } else {
          setCloudMsg((data && data.error) ? `保存失败：${data.error}` : "保存失败");
        }
      } catch (err) {
        setCloudMsg("保存失败：" + (err && err.message ? err.message : err));
      } finally {
        cloudSaveBtn.disabled = false;
      }
    });
  }
  if (cloudSyncBtn) {
    cloudSyncBtn.addEventListener("click", async () => {
      cloudSyncBtn.disabled = true;
      setCloudMsg("正在端到端加密同步中…");
      try {
        const resp = await fetch("/api/cloud-sync/sync-now", { method: "POST" });
        const data = await resp.json().catch(() => ({}));
        if (data && data.cloud_status) {
          state.cloudSync = data.cloud_status;
          renderCloudSyncPanel(data.cloud_status);
        }
        if (resp.ok && data && data.ok) {
          await loadCoreData({ refreshPlanner: true, syncMeta: data.sync_meta });
          setCloudMsg(`同步成功 · 版本 v${data.version || 0}（${(data.size_bytes || 0)} 字节密文）`);
        } else {
          setCloudMsg((data && data.error) ? `同步失败：${data.error}` : "同步失败，请检查口令与网络");
        }
      } catch (err) {
        setCloudMsg("同步失败：" + (err && err.message ? err.message : err));
      } finally {
        cloudSyncBtn.disabled = false;
      }
    });
  }

  // 在「笔记与配装」页支持直接 Ctrl+V 贴图：SSR 器材池识器材，自备/好友笔记识笔记
  window.addEventListener("paste", (e) => {
    if (isFeedbackModalOpen()) return;
    if (!state.online || state.view !== "box") return;
    const isEquipTab = state.boxSubTab === "equips";
    const isNoteTab = state.boxSubTab === "own_notes" || state.boxSubTab === "bor_notes";
    if (!isEquipTab && !isNoteTab) return;
    if (isEquipTab && typeof state._runVisualEquipScan !== "function") return;
    if (isNoteTab && typeof state._runVisualNoteScan !== "function") return;
    const items = (e.clipboardData && e.clipboardData.items) || [];
    for (const it of items) {
      if (it.type && it.type.startsWith("image/")) {
        const blob = it.getAsFile();
        if (!blob) continue;
        e.preventDefault();
        const reader = new FileReader();
        reader.onload = () => {
          if (typeof reader.result === "string") {
            if (isEquipTab) {
              state._runVisualEquipScan({ image_base64: reader.result }, "检测到剪贴板截图，正在识别器材库…");
            } else {
              state._runVisualNoteScan({ image_b64: reader.result }, "检测到剪贴板截图，正在识别笔记页…");
            }
          }
        };
        reader.readAsDataURL(blob);
        break;
      }
    }
  });

  // Live 脉冲抽屉、设置抽屉与轮询控制
  $("live-pulse-btn")?.addEventListener("click", toggleLiveDrawer);
  $("btn-live-popout")?.addEventListener("click", async () => {
    const ok = await toggleLivePopout();
    if (!ok && !isLivePopoutOpen() && !(state.livePopoutFallbackWin && !state.livePopoutFallbackWin.closed)) {
      showNoteUndoToast("浏览器拦截了独立弹窗，请放行本机弹窗或直接访问 /live.html");
    }
  });
  $("btn-live-density")?.addEventListener("click", () => toggleLiveDensity("drawer"));
  $("btn-live-customize")?.addEventListener("click", () => toggleLiveCustomize("drawer"));
  $("btn-live-drawer-close")?.addEventListener("click", closeLiveDrawer);
  $("live-drawer-backdrop")?.addEventListener("click", (e) => {
    if (e.target === $("live-drawer-backdrop")) closeLiveDrawer();
  });
  $("btn-settings")?.addEventListener("click", toggleSettingsDrawer);
  $("btn-settings-drawer-close")?.addEventListener("click", closeSettingsDrawer);
  $("settings-drawer-backdrop")?.addEventListener("click", (e) => {
    if (e.target === $("settings-drawer-backdrop")) closeSettingsDrawer();
  });
  const ovLiveBanner = $("overview-live-banner");
  if (ovLiveBanner) {
    ovLiveBanner.addEventListener("click", () => openLiveDrawer());
    ovLiveBanner.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        openLiveDrawer();
      }
    });
  }
  $("live-poll-seg")?.querySelectorAll(".seg-btn").forEach((b) => {
    b.addEventListener("click", () => {
      const seg = $("live-poll-seg");
      seg.querySelectorAll(".seg-btn").forEach((x) => x.classList.remove("active"));
      b.classList.add("active");
      syncSlidingPill(seg);
      state.livePollMs = Number(b.dataset.ms || 0);
      startLiveLoop();
    });
  });
  $("btn-live-now")?.addEventListener("click", pollLiveNow);
}

let _lastProfileMeta = { rev: null, roleId: null, profileId: null };

function _syncLastProfileMetaFromActive(active) {
  if (!active || typeof active !== "object") return;
  if (active.revision !== undefined && active.revision !== null) {
    _lastProfileMeta.rev = Number(active.revision);
  }
  if (active.role_id !== undefined && active.role_id !== null) {
    _lastProfileMeta.roleId = String(active.role_id);
  }
  if (active.profile_id !== undefined && active.profile_id !== null) {
    _lastProfileMeta.profileId = String(active.profile_id);
  }
}

function renderProfileSwitcher(active, profiles) {
  _syncLastProfileMetaFromActive(active);
  const wrap = $("profile-switcher-wrap");
  const sel = $("profile-select");
  const pill = $("profile-pill");
  if (!wrap || !sel || !pill) return;
  const list = Array.isArray(profiles) ? profiles : [];
  if (!state.online || list.length === 0) {
    wrap.style.display = "none";
    return;
  }
  const activeId = (active && active.profile_id) || "default";
  if (list.length > 1) {
    sel.innerHTML = list
      .map((p) => {
        const pid = String(p.id || "");
        const label = String(p.display_name || p.role_name || pid || "默认账号");
        return `<option value="${esc(pid)}"${pid === activeId ? " selected" : ""}>${esc(label)}</option>`;
      })
      .join("");
    sel.value = activeId;
    sel.style.display = "inline-block";
    pill.style.display = "none";
    wrap.style.display = "inline-flex";
  } else {
    const only = list[0];
    const showLabel = String((active && active.display_name) || (only && only.display_name) || "").trim();
    if (showLabel && ((active && active.role_id) || (only && only.role_id))) {
      pill.textContent = showLabel;
      pill.title = `当前账号：${showLabel}`;
      pill.style.display = "inline-flex";
      sel.style.display = "none";
      wrap.style.display = "inline-flex";
    } else {
      wrap.style.display = "none";
    }
  }
}

hooks.renderProfileSwitcher = renderProfileSwitcher;

function _bindProfileSwitcher() {
  const sel = $("profile-select");
  if (!sel || sel.dataset.bound === "1") return;
  sel.dataset.bound = "1";
  sel.addEventListener("change", async () => {
    const nextId = String(sel.value || "").trim();
    const prevId = (state.activeProfile && state.activeProfile.profile_id) || "default";
    if (!nextId || nextId === prevId) return;
    sel.disabled = true;
    try {
      const res = await switchActiveProfile(nextId);
      const label = (res && res.active && res.active.display_name) || nextId;
      showNoteUndoToast(`已切换账号：${label}`);
      setTimeout(() => {
        window.location.reload();
      }, 220);
    } catch (err) {
      sel.value = prevId;
      sel.disabled = false;
      showNoteUndoToast(`切换账号失败：${(err && err.message) || err}`);
    }
  });
}

function _normalizeSyncMeta(meta) {
  if (!meta || typeof meta !== "object") return null;
  const rawRoleId = meta.role_id !== undefined && meta.role_id !== null
    ? String(meta.role_id)
    : (meta.active_role_id !== undefined && meta.active_role_id !== null ? String(meta.active_role_id) : null);
  return {
    runs_rev: Number(meta.runs_rev || 0),
    battles_rev: Number(meta.battles_rev || 0),
    pools_rev: Number(meta.pools_rev || 0),
    profile_rev: Number(meta.profile_rev || 0),
    profile_id: String(meta.profile_id || ""),
    role_id: rawRoleId,
    runs_mtime: Number(meta.runs_mtime || 0),
    battles_mtime: Number(meta.battles_mtime || 0),
    pools_mtime: Number(meta.pools_mtime || 0),
    last_event: meta.last_event || null,
  };
}

function _sameSyncEvent(a, b) {
  if (!a && !b) return true;
  if (!a || !b) return false;
  return (
    String(a.kind || "") === String(b.kind || "")
    && String(a.label || "") === String(b.label || "")
    && String(a.ts || "") === String(b.ts || "")
    && Number(a.new_runs || 0) === Number(b.new_runs || 0)
    && Number(a.new_battles || 0) === Number(b.new_battles || 0)
  );
}

function _resolveAutoSyncTip(prev, next, flags) {
  const ev = next && next.last_event;
  const revAdvanced = Boolean(flags.runsRevChanged || flags.battlesRevChanged || flags.poolsRevChanged);
  if (ev && ev.label && revAdvanced && !_sameSyncEvent(prev && prev.last_event, ev)) {
    const kind = String(ev.kind || "");
    const kindMatches = (
      kind === "manual"
      || (kind === "edu" && flags.runsRevChanged)
      || (kind === "battle" && flags.battlesRevChanged)
      || (kind === "pools" && flags.poolsRevChanged)
    );
    if (kindMatches) {
      return `✓ ${ev.label}`;
    }
  }
  if (flags.runsChanged) return "✓ 已自动同步最新育成";
  if (flags.poolsChanged) return flags.boxPoolChanged ? "✓ 已自动同步最新笔记/仓库" : "✓ 已自动同步最新球员库";
  return "✓ 已自动同步最新战报";
}

async function handleAutoSyncMeta(rawMeta) {
  if (!state.online) return;
  const next = _normalizeSyncMeta(rawMeta);
  if (!next) return;
  const prev = state.lastSyncMeta;

  const knownProfileId = (prev && prev.profile_id) || _lastProfileMeta.profileId || "";
  const profileIdSwitched = Boolean(next.profile_id && knownProfileId && next.profile_id !== knownProfileId);
  const revChanged = _lastProfileMeta.rev !== null
    ? next.profile_rev !== _lastProfileMeta.rev
    : Boolean(prev && next.profile_rev !== prev.profile_rev);
  const roleChanged = next.role_id !== null && (
    _lastProfileMeta.roleId !== null
      ? next.role_id !== _lastProfileMeta.roleId
      : Boolean(prev && prev.role_id !== null && next.role_id !== prev.role_id)
  );
  const profileMetaChanged = profileIdSwitched || revChanged || roleChanged;

  if (_lastProfileMeta.rev === null) {
    _lastProfileMeta.rev = next.profile_rev;
  }
  if (_lastProfileMeta.profileId === null && next.profile_id) {
    _lastProfileMeta.profileId = next.profile_id;
  }
  if (_lastProfileMeta.roleId === null && next.role_id !== null) {
    _lastProfileMeta.roleId = next.role_id;
  }

  if (profileMetaChanged) {
    _lastProfileMeta.rev = next.profile_rev;
    if (next.profile_id) _lastProfileMeta.profileId = next.profile_id;
    if (next.role_id !== null) _lastProfileMeta.roleId = next.role_id;
    await loadProfilesStatus();
    if (profileIdSwitched) {
      state.lastSyncMeta = next;
      if (state.online && !state.refreshing) {
        showNoteUndoToast("检测到账号已切换，正在刷新…");
        setTimeout(() => window.location.reload(), 220);
      }
      return;
    }
  }

  if (!prev) {
    state.lastSyncMeta = next;
    return;
  }

  const runsRevChanged = next.runs_rev > prev.runs_rev;
  const battlesRevChanged = next.battles_rev > prev.battles_rev;
  const poolsRevChanged = next.pools_rev > prev.pools_rev;
  const runsChanged = runsRevChanged || (next.runs_mtime > 0 && next.runs_mtime > prev.runs_mtime + 0.001);
  const battlesChanged = battlesRevChanged || (next.battles_mtime > 0 && next.battles_mtime > prev.battles_mtime + 0.001);
  const poolsChanged = poolsRevChanged || (next.pools_mtime > 0 && next.pools_mtime > prev.pools_mtime + 0.001);
  if (!runsChanged && !battlesChanged && !poolsChanged) {
    if (profileMetaChanged) {
      state.lastSyncMeta = next;
    }
    return;
  }
  if (state.refreshing || state.autoRefreshing) {
    return;
  }

  state.lastSyncMeta = next;
  state.autoRefreshing = true;
  let boxPoolChanged = false;
  try {
    if (runsChanged || poolsChanged) {
      const prevRuns = (state.overview && state.overview.runs) || [];
      const prevLatestId = prevRuns.length ? prevRuns[prevRuns.length - 1].run_id : null;
      const wasViewingLatest = !state.selectedRunId || state.selectedRunId === prevLatestId;
      const prevBoxFp = state.box ? computeBoxPoolFingerprint(state.box) : "";

      if (runsChanged) {
        clearRunDetailCache();
      }
      if (state.view !== "box") {
        state.plannerData = null;
      }
      state.compatRevData = null;

      const [ov, box] = await Promise.all([
        apiGet("/api/overview"),
        apiGet("/api/box"),
      ]);
      state.overview = ov;
      state.box = box;
      const nextBoxFp = box ? computeBoxPoolFingerprint(box) : "";
      boxPoolChanged = !prevBoxFp || !nextBoxFp || prevBoxFp !== nextBoxFp;

      if (box && [5, 6, 7].includes(Number(box.note_scan_min_rank))) {
        state.noteScanMinRank = Number(box.note_scan_min_rank);
      }
      syncCelebrationState(state.overview, state.box);
      renderOverview();
      if (runsChanged) {
        renderRunsList();
      }
      if (boxPoolChanged || runsChanged || state.view !== "box") {
        initBoxControls({
          forceReloadPlanner: boxPoolChanged,
          silentReload: true,
        });
      }
      if (runsChanged && state.view === "runs") {
        const allRuns = (state.overview && state.overview.runs) || [];
        if (state.compareIds.length === 2) {
          renderRunCompare(state.compareIds[0], state.compareIds[1]);
        } else if (wasViewingLatest && allRuns.length) {
          selectRun(allRuns[allRuns.length - 1].run_id);
        } else if (state.selectedRunId && allRuns.some((r) => r.run_id === state.selectedRunId)) {
          selectRun(state.selectedRunId);
        }
      }
      if (boxPoolChanged || poolsChanged) {
        invalidateCompatCache();
      }
      if (state.view === "compat") {
        ensureCompatReady({ force: boxPoolChanged || poolsChanged });
      } else if ((boxPoolChanged || poolsChanged) && state.online) {
        scheduleCompatPrewarm(1000);
      }
    }

    if (battlesChanged) {
      state.battlesData = null;
      state.battleDetailCache = {};
      state.battleCharCache = {};
      if (state.view === "battles") {
        await ensureBattlesReady(false);
      } else if (state.view === "overview" && !runsChanged && !poolsChanged) {
        refreshDailyProgressSilently();
        refreshRosterSummarySilently();
      }
    }

    const tip = _resolveAutoSyncTip(prev, next, {
      runsRevChanged,
      battlesRevChanged,
      poolsRevChanged,
      runsChanged,
      battlesChanged,
      poolsChanged,
      boxPoolChanged,
    });
    state.autoSyncBadgeUntil = Date.now() + 2800;
    setConnBadge(true, tip);
    setTimeout(() => {
      if (!state.refreshing && Date.now() >= (state.autoSyncBadgeUntil || 0) && state.liveLast) {
        updateLivePulseUI(state.liveLast);
      }
    }, 2900);
  } catch (_) {
    // 静默失败，下次保活或手动刷新会自动追平
  } finally {
    state.autoRefreshing = false;
  }
}

Object.assign(hooks, {
  switchView,
  selectRun,
  loadPlanner,
  ensurePlannerReady,
  syncPlannerCharFromLive,
  openPlannerForChar,
  ensureCompatReady,
  syncCompatCoreFromLive,
  renderPlansView,
  renderOverview,
  renderDailyPanel,
  refreshDailyProgressSilently,
  renderRunsList,
  initBoxControls,
  renderCloudSyncPanel,
  getCompatChar,
  charMatchesQuery,
  openCompatForCore,
  openCompatForCombo,
  openCompatReverseForNote,
  openQuickPicker,
  renderBoxSubTab,
  stopLiveLoop,
  startLiveKeepAlive,
  stopLiveKeepAlive,
  updateLivePulseUI,
  renderOverviewLiveBanner,
  renderLive,
  handleAutoSyncMeta,
  openLiveDrawer,
  closeLiveDrawer,
  isLivePopoutOpen,
  openSettingsDrawer,
  closeSettingsDrawer,
  openFeedbackModal,
  closeFeedbackModal,
  syncFeedbackOnlineState,
  ensureBattlesReady,
  renderBattlesRoot,
  selectBattle,
  ensureCardSwapReady,
  renderCardSwapView,
  handleCardSwapPaste,
  clearEquipLiveTimer: _clearEquipLiveTimer,
  clearNoteLiveTimer: _clearNoteLiveTimer,
  clearRosterLiveTimer: stopRosterPollTimer,
});

function _pollLiveOnForeground() {
  if (!state.online || state.refreshing) return;
  const now = Date.now();
  if (now - (state.lastFocusPollAt || 0) < 1500) return;
  state.lastFocusPollAt = now;
  pollLiveBackground();
}

function boot() {
  const initMode = readStoredThemeMode();
  const initResolved = resolveTheme(initMode);
  document.documentElement.setAttribute("data-theme-mode", initMode);
  document.documentElement.setAttribute("data-theme", initResolved);
  updateThemeControls(initMode, initResolved);
  initChristmasFestival();
  syncCelebrationSettingControl(isCelebrationEnabled());
  exposeCelebrationHelpers();
  initFeedbackModal();
  bindEvents();
  window.addEventListener("focus", () => {
    if (!state.online) return;
    if (state.view === "overview") {
      refreshRosterSummarySilently();
    }
    _pollLiveOnForeground();
  });
  document.addEventListener("visibilitychange", () => {
    if (document.hidden || !state.online) return;
    if (state.view === "overview") {
      refreshRosterSummarySilently();
    }
    _pollLiveOnForeground();
  });
  requestAnimationFrame(() => {
    syncAllSliders(true);
    _syncNavScrollFade();
  });
  if (document.fonts && document.fonts.ready) {
    document.fonts.ready.then(() => {
      syncAllSliders(true);
      _syncNavScrollFade();
    }).catch(() => {});
  }
  const requestedView = _resolveViewFromLocation() || state.view || "overview";
  _syncViewHistory(requestedView, { replaceHistory: true });
  if (requestedView && requestedView !== state.view) {
    switchView(requestedView, { fromHistory: true, scrollTop: true });
  }
  _bindProfileSwitcher();
  loadCoreData().then(() => {
    if (state.view === "card_swap" && state.online) {
      ensureCardSwapReady({ forceServer: true });
    }
  });
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", boot);
} else {
  boot();
}
