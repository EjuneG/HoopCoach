import { state, hooks } from "./state.js";
import { $, esc, avatarHtml, equipIcoHtml, syncSlidingPill, openOverlayA11y, closeOverlayA11y } from "./utils.js";
import { apiGet } from "./api.js";

const KEEP_ALIVE_MS = 8000;
const LIVE_PREFS_KEY = "lqsn_live_panel_prefs_v1";

const LIVE_MODULES = [
  { key: "hero", label: "核心与六维" },
  { key: "advice", label: "军师判断" },
  { key: "states", label: "当前状态" },
  { key: "skills", label: "已获技能" },
  { key: "shop", label: "商店/扭蛋" },
  { key: "equips", label: "器材熟度" },
  { key: "logs", label: "日志流" },
];

const DEFAULT_SURFACE_PREFS = {
  drawer: {
    compact: false,
    skillDesc: false,
    modules: { hero: true, advice: true, states: true, skills: true, shop: true, equips: true, logs: true },
    collapsed: {},
  },
  popout: {
    compact: true,
    skillDesc: false,
    modules: { hero: true, advice: true, states: true, skills: true, shop: true, equips: true, logs: false },
    collapsed: {},
  },
};

let _livePrefsCache = null;
let _pipThemeObserver = null;
let _drawerCustomizeOpen = false;
let _popoutCustomizeOpen = false;

function cloneDefaultPrefs() {
  return {
    drawer: {
      compact: DEFAULT_SURFACE_PREFS.drawer.compact,
      skillDesc: DEFAULT_SURFACE_PREFS.drawer.skillDesc,
      modules: { ...DEFAULT_SURFACE_PREFS.drawer.modules },
      collapsed: {},
    },
    popout: {
      compact: DEFAULT_SURFACE_PREFS.popout.compact,
      skillDesc: DEFAULT_SURFACE_PREFS.popout.skillDesc,
      modules: { ...DEFAULT_SURFACE_PREFS.popout.modules },
      collapsed: {},
    },
  };
}

function getLivePrefs() {
  if (_livePrefsCache) return _livePrefsCache;
  const base = cloneDefaultPrefs();
  try {
    const raw = window.localStorage.getItem(LIVE_PREFS_KEY);
    if (raw) {
      const parsed = JSON.parse(raw);
      for (const surface of ["drawer", "popout"]) {
        const src = parsed && parsed[surface];
        if (!src || typeof src !== "object") continue;
        if (typeof src.compact === "boolean") base[surface].compact = src.compact;
        if (typeof src.skillDesc === "boolean") base[surface].skillDesc = src.skillDesc;
        if (src.modules && typeof src.modules === "object") {
          for (const m of LIVE_MODULES) {
            if (typeof src.modules[m.key] === "boolean") {
              base[surface].modules[m.key] = src.modules[m.key];
            }
          }
        }
        if (src.collapsed && typeof src.collapsed === "object") {
          base[surface].collapsed = { ...src.collapsed };
        }
      }
    }
  } catch (_) {}
  _livePrefsCache = base;
  return _livePrefsCache;
}

function saveLivePrefs() {
  if (!_livePrefsCache) return;
  try {
    window.localStorage.setItem(LIVE_PREFS_KEY, JSON.stringify(_livePrefsCache));
  } catch (_) {}
}

function getSurfacePref(surface) {
  const all = getLivePrefs();
  return surface === "popout" ? all.popout : all.drawer;
}

export function isLivePopoutOpen() {
  const w = state.livePopoutWin;
  return Boolean(w && !w.closed);
}

function isAnyLiveActive() {
  return Boolean(state.liveDrawerOpen || isLivePopoutOpen());
}

export function startLiveLoop() {
  stopLiveLoop();
  if (isAnyLiveActive() && state.livePollMs > 0 && state.online) {
    // 优先挂在前台置顶的 Document PiP 窗口上，避免主浏览器被遮挡/最小化后触发后台定时器节流
    const hostWin = isLivePopoutOpen() ? state.livePopoutWin : window;
    state.liveTimerHost = hostWin;
    state.liveTimer = hostWin.setInterval(() => {
      pollLiveNow();
    }, state.livePollMs);
  }
}

export function stopLiveLoop() {
  if (state.liveTimer != null) {
    const hostWin = state.liveTimerHost || window;
    try {
      hostWin.clearInterval(state.liveTimer);
    } catch (_) {
      try {
        window.clearInterval(state.liveTimer);
      } catch (_e) {}
    }
    state.liveTimer = null;
    state.liveTimerHost = null;
  }
}

export function startLiveKeepAlive() {
  stopLiveKeepAlive();
  if (!state.online) return;
  state.liveKeepAliveTimer = setInterval(() => {
    if (!state.online || isAnyLiveActive() || document.visibilityState === "hidden") return;
    pollLiveBackground();
  }, KEEP_ALIVE_MS);
}

export function stopLiveKeepAlive() {
  if (state.liveKeepAliveTimer) {
    clearInterval(state.liveKeepAliveTimer);
    state.liveKeepAliveTimer = null;
  }
}

export function updateLivePulseUI(data) {
  const btn = $("live-pulse-btn");
  const dot = $("live-pulse-dot");
  const textEl = $("conn-badge");
  if (!btn || !dot || !textEl) return;

  if (!state.online || !data) {
    dot.className = "live-pulse-dot offline";
    btn.className = "live-pulse-pill is-offline" + (state.liveDrawerOpen ? " is-open" : "");
    if (!state.online) {
      textEl.textContent = window.LQSN_DASHBOARD_SNAPSHOT ? "离线静态" : "未连接";
    }
    renderOverviewLiveBanner(null);
    return;
  }

  const e = data.edu || {};
  const isRun = data.status === "running_edu";
  const isPre = data.status === "lobby" && Boolean(e.is_pre_edu && e.main_char_id);
  const isSettle = data.status === "settlement";

  let label = "大厅待命";
  let dotCls = "live-pulse-dot idle";
  let btnCls = "live-pulse-pill is-online";

  if (isRun) {
    const rd = e.exp_round ? `R${String(e.exp_round).padStart(2, "0")}` : "";
    label = `育成中 · ${e.main_name || "对局"}${rd ? " " + rd : ""}`;
    dotCls = "live-pulse-dot running";
    btnCls += " is-running";
  } else if (isPre) {
    label = `备战选人 · ${e.main_name || ""}`;
    dotCls = "live-pulse-dot prep";
    btnCls += " is-prep";
  } else if (isSettle) {
    label = `结算中 · ${e.main_name || ""}`;
    dotCls = "live-pulse-dot prep";
  } else if (data.status === "offline") {
    label = "实时待机";
    dotCls = "live-pulse-dot idle";
  }

  dot.className = dotCls;
  btn.className = btnCls + (state.liveDrawerOpen ? " is-open" : "");
  // 正在执行刷新或展示短暂自动同步反馈时不覆盖进度文案
  if (!state.refreshing && Date.now() >= (state.autoSyncBadgeUntil || 0)) {
    textEl.textContent = label;
  }
  renderOverviewLiveBanner(data);
}

export function renderOverviewLiveBanner(data) {
  const banner = $("overview-live-banner");
  if (!banner) return;
  if (!state.online || !data || data.status !== "running_edu" || !data.edu) {
    banner.classList.add("hidden");
    banner.innerHTML = "";
    return;
  }
  const e = data.edu;
  const maxRounds = Number(e.max_rounds || (e.chapter_cfg_id === 7 ? 43 : 49));
  const isBlizz = Boolean(e.is_blizzard || e.chapter_cfg_id === 6 || e.chapter_cfg_id === 7);
  const rd = e.exp_round ? `R${String(e.exp_round).padStart(2, "0")}/${maxRounds}` : "";
  const tempTxt = isBlizz && e.temperature != null ? ` · ${Math.round(Number(e.temperature))}°C` : "";
  banner.classList.remove("hidden");
  banner.innerHTML = `
    <span class="ov-live-main">
      <span class="live-pulse-dot running" aria-hidden="true"></span>
      <strong>育成进行中</strong>
      <span>${esc(e.main_name || "主力")} ${e.main_pos ? `(${esc(e.main_pos)})` : ""}</span>
      ${isBlizz ? `<span class="badge badge-ice">❄️ ${esc(e.scenario_label || (e.chapter_cfg_id === 7 ? "雪原普通" : "雪原大师"))}</span>` : ""}
      ${rd ? `<span class="badge badge-blue">${esc(rd)}</span>` : ""}
      <span class="ov-live-kv">体 ${e.ps}/${e.ps_max} · 金 ${e.gold}${tempTxt}${e.rank ? ` · 评 ${e.rank.toLocaleString()}` : ""}</span>
    </span>
    <span class="ov-live-cta">展开实时监测 →</span>
  `;
}

export function syncDrawerLiveControls() {
  const pref = getSurfacePref("drawer");
  const densityBtn = $("btn-live-density");
  if (densityBtn) {
    densityBtn.textContent = pref.compact ? "完整" : "简洁";
    densityBtn.title = pref.compact ? "切回完整抽屉视图" : "切换为紧凑精简视图";
    densityBtn.classList.toggle("is-active", Boolean(pref.compact));
  }
  const custBtn = $("btn-live-customize");
  if (custBtn) {
    custBtn.setAttribute("aria-expanded", _drawerCustomizeOpen ? "true" : "false");
    custBtn.classList.toggle("is-active", _drawerCustomizeOpen);
  }
  const custBar = $("live-drawer-customize");
  if (custBar) {
    custBar.classList.toggle("hidden", !_drawerCustomizeOpen);
    if (_drawerCustomizeOpen) {
      renderCustomizeBar(custBar, "drawer", () => {
        if (state.liveLast) renderLive(state.liveLast, { force: true });
      });
    }
  }
  const popBtn = $("btn-live-popout");
  if (popBtn) {
    const popped = isLivePopoutOpen();
    popBtn.classList.toggle("is-active", popped);
    const txt = popBtn.querySelector(".live-popout-btn-txt");
    if (txt) txt.textContent = popped ? "收回悬浮窗" : "弹出悬浮窗";
    popBtn.title = popped
      ? "关闭独立悬浮窗并返回主页面"
      : "一键弹出独立置顶悬浮侧栏（Edge/Chrome 原生置顶，其他浏览器自动降级独立小窗）";
  }
  const body = $("live-main-body");
  if (body) {
    body.classList.toggle("live-surface-compact", Boolean(pref.compact));
  }
}

function renderCustomizeBar(barEl, surface, onChange) {
  if (!barEl) return;
  const pref = getSurfacePref(surface);
  barEl.innerHTML = LIVE_MODULES.map((m) => {
    const on = pref.modules[m.key] !== false;
    return `<button type="button" class="live-mod-chip${on ? " is-on" : ""}" data-mod-key="${m.key}" aria-pressed="${on ? "true" : "false"}">${on ? "✓" : "+"} ${esc(m.label)}</button>`;
  }).join("");
  barEl.querySelectorAll(".live-mod-chip").forEach((chip) => {
    chip.addEventListener("click", () => {
      const k = chip.dataset.modKey;
      if (!k) return;
      const cur = pref.modules[k] !== false;
      pref.modules[k] = !cur;
      saveLivePrefs();
      renderCustomizeBar(barEl, surface, onChange);
      onChange?.();
    });
  });
}

export function toggleLiveDensity(surface = "drawer") {
  const pref = getSurfacePref(surface);
  pref.compact = !pref.compact;
  saveLivePrefs();
  if (surface === "drawer") {
    syncDrawerLiveControls();
  }
  if (state.liveLast) {
    renderLive(state.liveLast, { force: true });
  }
}

export function toggleLiveCustomize(surface = "drawer") {
  if (surface === "drawer") {
    _drawerCustomizeOpen = !_drawerCustomizeOpen;
    syncDrawerLiveControls();
  }
}

export function openLiveDrawer() {
  const backdrop = $("live-drawer-backdrop");
  const btn = $("live-pulse-btn");
  if (!backdrop) return;
  if (state.settingsDrawerOpen) {
    hooks.closeSettingsDrawer?.();
  }
  const triggerEl = (document.activeElement instanceof HTMLElement && document.activeElement !== document.body)
    ? document.activeElement
    : btn;
  state.liveDrawerOpen = true;
  backdrop.classList.remove("hidden");
  backdrop.setAttribute("aria-hidden", "false");
  openOverlayA11y(backdrop, { focusTarget: $("btn-live-drawer-close"), triggerEl });
  syncDrawerLiveControls();
  requestAnimationFrame(() => {
    backdrop.classList.add("open");
    syncSlidingPill($("live-poll-seg"), ".seg-btn.active", { immediate: true });
  });
  if (btn) {
    btn.setAttribute("aria-expanded", "true");
    btn.classList.add("is-open");
  }
  pollLiveNow();
  startLiveLoop();
}

export function closeLiveDrawer() {
  const backdrop = $("live-drawer-backdrop");
  const btn = $("live-pulse-btn");
  state.liveDrawerOpen = false;
  if (!isLivePopoutOpen()) {
    stopLiveLoop();
  }
  if (btn) {
    btn.setAttribute("aria-expanded", "false");
    btn.classList.remove("is-open");
  }
  if (!backdrop) return;
  backdrop.classList.remove("open");
  backdrop.setAttribute("aria-hidden", "true");
  closeOverlayA11y(backdrop);
  setTimeout(() => {
    if (!state.liveDrawerOpen) backdrop.classList.add("hidden");
  }, 200);
}

export function toggleLiveDrawer() {
  if (state.liveDrawerOpen) closeLiveDrawer();
  else openLiveDrawer();
}

export async function pollLiveBackground() {
  if (!state.online) return;
  try {
    const data = await apiGet("/api/live");
    state.liveLast = data;
    updateLivePulseUI(data);
    hooks.syncCompatCoreFromLive?.(data, state.view === "compat");
    hooks.syncPlannerCharFromLive?.(data, state.view === "box");
    if (data && data.sync_meta) {
      hooks.handleAutoSyncMeta?.(data.sync_meta);
    }
    if (state.view === "overview") {
      hooks.refreshDailyProgressSilently?.();
    }
  } catch (_) {}
}

export async function pollLiveNow() {
  if (!state.online) {
    if ($("live-status-label")) $("live-status-label").textContent = "离线静态模式无法读取实时日志";
    if ($("live-status-meta")) {
      $("live-status-meta").textContent = "在终端运行 python3 src/dashboard_server.py 后访问 http://127.0.0.1:8765 即可启用";
    }
    if ($("live-main-body")) {
      $("live-main-body").innerHTML = '<div class="panel empty-state">请通过本地服务打开作战室以启用实时育成监测</div>';
    }
    if (isLivePopoutOpen()) {
      const pBody = state.livePopoutWin.document.getElementById("live-popout-body");
      if (pBody) {
        pBody.innerHTML = '<div class="panel empty-state">请通过本地服务打开作战室以启用实时育成监测</div>';
      }
    }
    updateLivePulseUI(null);
    return;
  }
  try {
    const data = await apiGet("/api/live");
    state.liveLast = data;
    updateLivePulseUI(data);
    hooks.syncCompatCoreFromLive?.(data, state.view === "compat");
    hooks.syncPlannerCharFromLive?.(data, state.view === "box");
    if (data && data.sync_meta) {
      hooks.handleAutoSyncMeta?.(data.sync_meta);
    }
    renderLive(data);
  } catch (err) {
    if ($("live-status-label")) $("live-status-label").textContent = "读取实时状态失败";
    if ($("live-status-meta")) $("live-status-meta").textContent = err.message;
    if (isLivePopoutOpen()) {
      const pSub = state.livePopoutWin.document.getElementById("live-popout-sub");
      if (pSub) pSub.textContent = `连接失败：${err.message}`;
    }
  }
}

function renderStrategyWarningHtml(edu) {
  const s = edu && edu.strategy;
  if (!s || !s.is_experimental) return "";
  const shortLabel = s.short_label || "非训练流";
  const repo = (s.github_repo || "EjuneG/HoopCoach").replace(/^\/+|\/+$/g, "");
  const issueUrl = `https://github.com/${repo}/issues/new?title=${encodeURIComponent(`[建议] ${shortLabel}策略实测反馈`)}`;
  return `
    <div class="strategy-exp-banner" role="alert">
      <div class="strategy-exp-title">🧪 实验版流派提醒：当前使用「${esc(shortLabel)}（实验版）」</div>
      <div class="strategy-exp-desc">
        当前流派仍处于持续实机校准阶段，节奏与估价可能不如<strong>训练流</strong>稳定，欢迎抢先试用。欢迎通过
        <a href="${esc(issueUrl)}" target="_blank" rel="noopener noreferrer">GitHub Issue</a>
        或桌面控制台反馈入口分享实测思路、建议或对局日志，一起参与工具建设！
      </div>
    </div>
  `;
}

function getLiveTempInfo(temp, explicitTier = "") {
  const raw = String(explicitTier || "").trim();
  const low = raw.toLowerCase();
  const n = (temp !== null && temp !== undefined && temp !== "" && !Number.isNaN(Number(temp)))
    ? Number(temp)
    : null;
  const txt = n !== null ? `${Math.round(n)}°C` : "—";
  if (low === "extreme_cold" || raw.includes("极") || (n !== null && n <= -31)) {
    return { txt, label: "极寒", color: "var(--red)" };
  }
  if (low === "severe_cold" || raw.includes("严") || raw.includes("冰") || (n !== null && n <= -21)) {
    return { txt, label: "严寒", color: "var(--ice-deep)" };
  }
  if (n !== null && n > -10) {
    return { txt, label: "安全", color: "var(--green)" };
  }
  if (low === "cold" || low === "frost" || raw.includes("寒") || raw.includes("霜") || (n !== null && n <= -10)) {
    return { txt, label: "寒冷", color: "var(--text)" };
  }
  return { txt, label: raw || "", color: "var(--text)" };
}

function renderActiveViewsFoldHtml(activeViews, compact) {
  if (compact || !Array.isArray(activeViews) || !activeViews.length) return "";
  return `<details class="live-debug-details" style="margin-top:8px"><summary class="panel-sub" style="cursor:pointer;user-select:none">调试界面栈（${activeViews.length}）</summary><div class="panel-sub" style="margin-top:4px;word-break:break-all">${esc(activeViews.join(" / "))}</div></details>`;
}

function liveLampIconSvg() {
  return `<svg viewBox="0 0 20 20" width="14" height="14" aria-hidden="true">
    <path fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" d="M7 3.5h6M8 3.5v2h4v-2M6.2 6.5h7.6l1 7.3a2 2 0 0 1-2 2.2H7.2a2 2 0 0 1-2-2.2l1-7.3zM7.5 16v1.5h5V16"/>
    <path fill="currentColor" d="M10 8.6c1.1 1.1 1.7 2 1.7 2.9a1.7 1.7 0 1 1-3.4 0c0-.9.6-1.8 1.7-2.9z"/>
  </svg>`;
}

function isSectionOpen(pref, sectionKey, defaultOpen = true) {
  if (pref && pref.collapsed && typeof pref.collapsed[sectionKey] === "boolean") {
    return !pref.collapsed[sectionKey];
  }
  return defaultOpen;
}

function renderFoldCard(pref, sectionKey, title, summaryBadgesHtml, rightHtml, bodyHtml, defaultOpen = true) {
  const openAttr = isSectionOpen(pref, sectionKey, defaultOpen) ? " open" : "";
  return `
    <details class="panel live-fold-card" data-live-section="${esc(sectionKey)}"${openAttr}>
      <summary class="live-fold-summary">
        <span class="live-fold-summary-main">
          <span class="live-fold-title">${esc(title)}</span>
          ${summaryBadgesHtml || ""}
        </span>
        ${rightHtml ? `<span class="live-fold-summary-right">${rightHtml}</span>` : ""}
      </summary>
      <div class="live-fold-content">${bodyHtml}</div>
    </details>
  `;
}

function renderStatesSectionHtml(e, pref) {
  if (pref.modules.states === false) return "";
  const list = Array.isArray(e.active_states) ? e.active_states : [];
  const negCnt = list.filter((s) => s.is_illness || s.polarity === "debuff").length;
  const badges = [
    `<span class="badge">${list.length}</span>`,
    negCnt > 0 ? `<span class="badge badge-red">含 ${negCnt} 负面</span>` : "",
  ].filter(Boolean).join("");

  const body = list.length
    ? `<div class="live-state-list">${list.map((s) => {
        const cls = s.is_illness
          ? "is-illness"
          : (s.polarity === "debuff" ? "is-debuff" : (s.polarity === "special" ? "is-special" : "is-buff"));
        const r = s.rounds;
        let roundTxt = "";
        if (typeof r === "number") {
          roundTxt = r < 0 ? "常驻" : `剩${r}回`;
        }
        const tagHtml = s.is_illness
          ? '<span class="badge badge-red">病症</span>'
          : (s.polarity === "debuff" ? '<span class="badge badge-red">负面</span>' : "");
        return `
          <div class="live-state-item ${cls}">
            <div class="live-state-main">
              <div class="live-state-head">
                <span class="live-state-name">${esc(s.name)}</span>
                ${tagHtml}
                ${s.conflict_note ? '<span class="badge badge-gold" title="游戏文案与服务端实效存在差异">实效</span>' : ""}
              </div>
              ${s.desc && s.desc !== s.name ? `<div class="live-state-desc">${esc(s.desc)}</div>` : ""}
              ${s.conflict_note ? `<div class="live-state-conflict">⚠️ ${esc(s.conflict_note)}</div>` : ""}
            </div>
            ${roundTxt ? `<span class="live-state-round num">${esc(roundTxt)}</span>` : ""}
          </div>
        `;
      }).join("")}</div>`
    : '<div class="panel-sub">当前暂无生效的局内状态 / Buff</div>';

  // 无状态时在紧凑模式下默认收起，省出宝贵侧栏高度
  const defaultOpen = list.length > 0 || !pref.compact;
  return renderFoldCard(pref, "states", "当前生效状态", badges, "", body, defaultOpen);
}

function getSkillRarityClass(rarity, quality) {
  if (rarity === "彩" || Number(quality) >= 4) return "rarity-rainbow";
  if (rarity === "金" || Number(quality) === 3) return "rarity-gold";
  if (rarity === "蓝" || Number(quality) === 2) return "rarity-blue";
  return "rarity-white";
}

function renderSkillsSectionHtml(e, pref) {
  if (pref.modules.skills === false) return "";
  const list = Array.isArray(e.learned_skills) ? e.learned_skills : [];
  let cRainbow = 0;
  let cGold = 0;
  let cBlue = 0;
  let cWhite = 0;
  for (const sk of list) {
    const q = Number(sk.quality || 1);
    if (sk.rarity === "彩" || q >= 4) cRainbow += 1;
    else if (sk.rarity === "金" || q === 3) cGold += 1;
    else if (sk.rarity === "蓝" || q === 2) cBlue += 1;
    else cWhite += 1;
  }
  const summaryParts = [];
  if (cRainbow) summaryParts.push(`${cRainbow}彩`);
  if (cGold) summaryParts.push(`${cGold}金`);
  if (cBlue) summaryParts.push(`${cBlue}蓝`);
  if (cWhite) summaryParts.push(`${cWhite}白`);

  const badges = [
    `<span class="badge">${list.length}</span>`,
    summaryParts.length ? `<span class="panel-sub" style="font-size:11px">${esc(summaryParts.join(" · "))}</span>` : "",
  ].filter(Boolean).join("");

  const showDesc = Boolean(pref.skillDesc);
  const rightCtrl = list.length
    ? `<button type="button" class="live-mini-toggle${showDesc ? " is-on" : ""}" data-live-action="toggle-skill-desc" title="切换显示技能简短说明">${showDesc ? "收起简述" : "展开简述"}</button>`
    : "";

  let body = '<div class="panel-sub">本局暂未获得技能</div>';
  if (list.length) {
    if (showDesc) {
      body = `<div class="live-skill-list">${list.map((sk) => {
        const rCls = getSkillRarityClass(sk.rarity, sk.quality);
        return `
          <div class="live-skill-row ${rCls}">
            <div class="live-skill-row-top">
              <span><span class="live-skill-rarity">${esc(sk.rarity || "白")}</span> ${esc(sk.name)}</span>
              ${sk.role_tag ? `<span class="badge">${esc(sk.role_tag)}</span>` : ""}
            </div>
            ${sk.desc ? `<div class="live-skill-row-desc">${esc(sk.desc)}</div>` : ""}
          </div>
        `;
      }).join("")}</div>`;
    } else {
      body = `<div class="live-skill-chips">${list.map((sk) => {
        const rCls = getSkillRarityClass(sk.rarity, sk.quality);
        const tip = [
          `${sk.rarity || "白"} · ${sk.name}`,
          sk.role_tag ? `[${sk.role_tag}]` : "",
          sk.desc || "",
        ].filter(Boolean).join(" — ");
        return `
          <span class="live-skill-chip ${rCls}" title="${esc(tip)}">
            <span class="live-skill-rarity">${esc(sk.rarity || "白")}</span>
            <span>${esc(sk.name)}</span>
          </span>
        `;
      }).join("")}</div>`;
    }
  }

  const defaultOpen = list.length > 0 || !pref.compact;
  return renderFoldCard(pref, "skills", "已获得技能", badges, rightCtrl, body, defaultOpen);
}

function renderShopAndGashaSectionHtml(e, pref) {
  if (pref.modules.shop === false) return "";
  const storeItems = Array.isArray(e.store_items) ? e.store_items : [];
  const gasha = (e.gashapon && typeof e.gashapon === "object") ? e.gashapon : { items: [] };
  const gashaItems = Array.isArray(gasha.items) ? gasha.items : [];
  const hasStore = Boolean(e.store_open || storeItems.length);
  const hasGasha = gashaItems.length > 0;
  if (!hasStore && !hasGasha) return "";

  const badges = [
    hasStore ? `<span class="badge badge-gold">商店 ${storeItems.filter((x) => Number(x.num) > 0).length}/${storeItems.length}</span>` : "",
    hasGasha ? `<span class="badge badge-purple">扭蛋 ${gashaItems.length}</span>` : "",
  ].filter(Boolean).join("");

  const blocks = [];
  if (hasGasha) {
    const gMeta = [];
    if (gasha.is_special) gMeta.push("平日特惠");
    if (gasha.is_continue) gMeta.push(`连抽第${Number(gasha.select_cnt || 0) + 1}发`);
    if (gasha.group_refresh_cnt != null) gMeta.push(`换组剩${gasha.group_refresh_cnt}`);
    if (Number(gasha.refresh_price || 0) > 0) gMeta.push(`刷新 ${gasha.refresh_price}金`);
    blocks.push(`
      <div class="live-shop-section">
        <div class="live-shop-group-head">
          <span>🎲 当前扭蛋货架</span>
          <span>${esc(gMeta.join(" · "))}</span>
        </div>
        <div class="live-shop-list">
          ${gashaItems.map((g) => `
            <div class="live-shop-row" title="${esc(g.detail || g.name)}">
              <span class="live-shop-name">${esc(g.name)}</span>
              <span class="live-shop-meta">
                ${Number(g.mates || 0) > 0 ? `<span class="badge">${g.mates}人</span>` : ""}
                <span class="live-shop-price">${g.price}金</span>
              </span>
            </div>
          `).join("")}
        </div>
      </div>
    `);
  }

  if (hasStore && storeItems.length) {
    blocks.push(`
      <div class="live-shop-section"${hasGasha ? ' style="margin-top:8px"' : ""}>
        <div class="live-shop-group-head">
          <span>🛒 当前商店货架</span>
          <span>可买 ${storeItems.filter((x) => Number(x.num) > 0).length} 件</span>
        </div>
        <div class="live-shop-list">
          ${storeItems.map((it) => {
            const soldOut = Number(it.num || 0) <= 0;
            const discounted = it.orig_price != null && Number(it.orig_price) > Number(it.price);
            const rarityKey = ["blue", "purple", "gold", "rainbow"].includes(it.rarity) ? ` rarity-${it.rarity}` : "";
            return `
              <div class="live-shop-row${rarityKey}${soldOut ? " is-soldout" : ""}">
                <span class="live-shop-name">${it.frozen ? "🧊 " : ""}${esc(it.name)}</span>
                <span class="live-shop-meta">
                  ${discounted ? `<span class="live-shop-orig">${it.orig_price}</span>` : ""}
                  <span class="live-shop-price">${it.price}金</span>
                  <span class="badge ${soldOut ? "" : "badge-green"}">${soldOut ? "售罄" : `×${it.num}`}</span>
                </span>
              </div>
            `;
          }).join("")}
        </div>
      </div>
    `);
  }

  return renderFoldCard(pref, "shop", "商店 / 扭蛋速览", badges, "", blocks.join(""), true);
}

function buildLiveSurfaceHtml(data, surface) {
  const pref = getSurfacePref(surface);
  const compact = Boolean(pref.compact);

  if (!data || !data.ok || !data.edu) {
    return `<div class="panel empty-state">${esc((data && data.error) || "暂未捕获到育成状态")}</div>`;
  }

  const e = data.edu;

  // 大厅 / 备战选人态：展示清爽的备战或待命视图，绝不混入上一局残留
  if (data.status === "lobby" || (data.status === "offline" && !e.exp_round)) {
    const isPre = Boolean(e.is_pre_edu && e.main_char_id);
    const leftPanelHtml = isPre
      ? `
        <div class="run-hero">
          <div class="run-hero-left">
            ${avatarHtml(e.main_head, e.main_name, "avatar-lg")}
            <div>
              <div style="font-size:${compact ? "15px" : "17px"};font-weight:800">
                ${esc(e.main_name)}
                ${e.main_pos ? `<span class="badge badge-blue">${esc(e.main_pos)}</span>` : ""}
                <span class="badge badge-gold">备战选人中</span>
              </div>
              <div class="panel-sub">已同步游戏内编队主力 · 等待开始育成</div>
            </div>
          </div>
        </div>
        <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:12px">
          <button data-live-action="open-planner" data-char-id="${e.main_char_id}" class="action-btn action-btn-sm" type="button">🧭 查看 ${esc(e.main_name)} 配装</button>
          <button data-live-action="open-compat" data-char-id="${e.main_char_id}" class="action-btn action-btn-sm" type="button">💞 打开相性沙盒</button>
        </div>
      `
      : `
        <div class="empty-state" style="padding:20px 12px">
          <div style="font-size:14px;font-weight:700;margin-bottom:5px">${esc(data.status_label || "大厅 / 准备开局")}</div>
          <div class="panel-sub">上一局已结束或尚未开局；在游戏里进入育成选人界面后会自动切入新对局。</div>
        </div>
      `;

    const logsHtml = pref.modules.logs !== false
      ? renderFoldCard(
          pref,
          "logs",
          "最新关键日志流",
          `<span class="badge">${(data.recent_lines || []).length}</span>`,
          "",
          `<div class="log-console">${esc((data.recent_lines || []).join("\n") || "暂无新事件")}</div>`,
          !compact,
        )
      : "";

    return `
      <div class="live-drawer-stack">
        ${renderStrategyWarningHtml(e)}
        <section class="panel">${leftPanelHtml}</section>
        ${pref.modules.advice !== false ? renderFoldCard(
          pref,
          "advice",
          "军师此刻判断",
          "",
          "",
          `<div class="advice-callout">${esc(e.next_action || "等待进入育成编队或开始新一局…")}</div>${renderActiveViewsFoldHtml(e.active_views, compact)}`,
          true,
        ) : ""}
        ${logsHtml}
      </div>
    `;
  }

  const psPct = e.ps_max > 0 ? Math.min(100, Math.round((e.ps / e.ps_max) * 100)) : 0;
  const psCls = e.ps <= 35 ? "low" : e.ps <= 65 ? "warn" : "";
  const isBlizz = Boolean(e.is_blizzard || e.chapter_cfg_id === 6 || e.chapter_cfg_id === 7);
  const maxRounds = Number(e.max_rounds || (e.chapter_cfg_id === 7 ? 43 : 49));
  const scenarioLabel = e.scenario_label || (e.chapter_cfg_id === 7 ? "雪原普通" : isBlizz ? "雪原大师" : "东部大赛");

  const statsHtml = (e.stats || []).map((st) => `
    <div class="stat-row">
      <div class="stat-row-top">
        <span class="stat-label">${esc(st.name)} <span class="badge">Lv.${st.level}</span></span>
        <span class="stat-num"><strong>${st.val}</strong> <span style="color:var(--text-dim)">/ ${st.cap}</span></span>
      </div>
      <div class="stat-track"><div class="stat-fill ${st.pct >= 96 ? "capped" : ""}" style="width:${st.pct}%"></div></div>
    </div>
  `).join("");

  const rawEquips = Array.isArray(e.equips) ? e.equips : [];
  const normalEquips = rawEquips.filter((eq) => Number(eq.cfg_id) !== 11010);
  const lampEq = rawEquips.find((eq) => Number(eq.cfg_id) === 11010) || null;
  const showLampChip = Boolean(lampEq || (isBlizz && e.has_lamp));
  const lampChipHtml = showLampChip ? (() => {
    const tram = Number((lampEq && lampEq.trammel != null) ? lampEq.trammel : (e.lamp_trammel || 0));
    const isMax = tram >= 100;
    const brk = Number((lampEq && lampEq.break_level != null) ? lampEq.break_level : (e.lamp_break_level || 0));
    const awk = Number((lampEq && lampEq.awake_level != null) ? lampEq.awake_level : (e.lamp_awake_level || 0));
    const starTxt = awk > 0 ? ` ${awk}★` : (brk > 0 ? ` ${brk}破` : "");
    const tip = `功能器材 · 薪火之灯${starTxt}${brk > 0 ? ` (${brk}破)` : ""} · 熟度 ${tram}/100`;
    const lampIconUrl = (lampEq && lampEq.icon) || e.lamp_icon || "";
    const icoHtml = lampIconUrl
      ? equipIcoHtml(lampIconUrl, "薪火之灯", "", 11010)
      : `<span class="equip-func-ico" aria-hidden="true">${liveLampIconSvg()}</span>`;
    return `
      <div class="equip-chip equip-chip-func${isMax ? "" : " is-unmaxed"}" title="${esc(tip)}">
        ${icoHtml}
        <span>薪火之灯${starTxt ? `<span style="font-size:11px;opacity:.85">${esc(starTxt)}</span>` : ""}</span>
        <span class="badge ${isMax ? "badge-ice" : "badge-muted"}">${isMax ? "满熟" : `${tram}/100`}</span>
      </div>
    `;
  })() : "";

  const equipsBodyHtml = (normalEquips.length || showLampChip) ? `
    <div class="equip-chip-row">
      ${normalEquips.map((eq) => `
        <div class="equip-chip">
          ${equipIcoHtml(eq.icon, eq.name)}
          <span>${esc(eq.name)}</span>
          <span class="badge ${eq.is_max ? "badge-green" : eq.trammel >= 70 ? "badge-gold" : ""}">${eq.trammel}/100</span>
        </div>
      `).join("")}
      ${lampChipHtml}
    </div>
  ` : '<div class="panel-sub">暂未读取到本局器材熟度</div>';

  const trainTopHtml = (e.train_top || []).length ? `
    <div class="table-wrap" style="margin-top:8px">
      <table class="data-table">
        <thead><tr><th>顺位</th><th>训练项</th><th>EV</th><th>精力</th><th>失败</th></tr></thead>
        <tbody>
          ${e.train_top.map((t, i) => {
            const psVal = Number(t.ps_cost || 0);
            const psTxt = psVal > 0 ? `+${psVal}` : `${psVal}`;
            const psStyle = psVal > 0 ? ' style="color:var(--green);font-weight:600"' : "";
            const failVal = Number(t.fail_rate || 0);
            const failStyle = failVal >= 25 ? ' style="color:var(--red);font-weight:600"' : (failVal > 0 ? ' style="color:var(--gold-text)"' : "");
            return `
            <tr>
              <td><span class="badge ${i === 0 ? "badge-green" : ""}">#${i + 1}</span></td>
              <td><strong>${esc(t.name)}</strong></td>
              <td class="num" style="font-weight:700;color:${i === 0 ? "var(--green)" : "inherit"}">${t.ev}</td>
              <td class="num"${psStyle}>${psTxt}</td>
              <td class="num"${failStyle}>${failVal}%</td>
            </tr>
          `;
          }).join("")}
        </tbody>
      </table>
    </div>
  ` : "";

  const scenarioBadgesHtml = isBlizz
    ? [
        `<span class="badge badge-ice">❄️ ${esc(scenarioLabel)}</span>`,
        e.is_onsen_scene ? '<span class="badge badge-gold">♨️ 温泉合宿</span>' : "",
        e.witch_burst
          ? `<span class="badge badge-gold">🏮 雪灯祭${e.witch_burst_left_rounds > 0 ? ` 剩${e.witch_burst_left_rounds}回` : ""}</span>`
          : "",
      ].filter(Boolean).join(" ")
    : "";

  const byMat = (e.building_levels_by_mat && typeof e.building_levels_by_mat === "object")
    ? e.building_levels_by_mat
    : {};
  const bCourt = Number(byMat["23"] ?? byMat[23] ?? 0);
  const bDiner = Number(byMat["22"] ?? byMat[22] ?? 0);
  const bCamp = Number(byMat["21"] ?? byMat[21] ?? 0);
  const bTotal = Number(e.building_total_level != null ? e.building_total_level : (bCourt + bDiner + bCamp));
  const tempInfo = getLiveTempInfo(e.temperature, e.temperature_tier);

  const metricStripHtml = isBlizz
    ? `
      <div class="metric-strip">
        <div class="metric-box">
          <div class="metric-box-label">金币</div>
          <div class="metric-box-val num" style="color:var(--gold-text)">${e.gold}</div>
        </div>
        <div class="metric-box">
          <div class="metric-box-label">气温${tempInfo.label ? ` · ${esc(tempInfo.label)}` : ""}</div>
          <div class="metric-box-val num" style="color:${tempInfo.color}">${esc(tempInfo.txt)}</div>
        </div>
        <div class="metric-box">
          <div class="metric-box-label">营地总级</div>
          <div class="metric-box-val num">Lv.${bTotal}</div>
          <div style="font-size:10.5px;color:var(--text-dim);margin-top:1px">球${bCourt}·餐${bDiner}·营${bCamp}</div>
        </div>
        <div class="metric-box"${e.witch_burst ? ' style="background:var(--gold-soft);border-color:var(--gold-border)"' : ""}>
          <div class="metric-box-label">${e.witch_burst ? "🏮 雪灯祭中" : "剩余回合"}</div>
          <div class="metric-box-val num"${e.witch_burst ? ' style="color:var(--gold-text)"' : ""}>${e.left_round}</div>
          ${e.witch_burst && e.witch_burst_left_rounds > 0 ? `<div style="font-size:10.5px;color:var(--gold-text);margin-top:1px">灯祭剩 ${e.witch_burst_left_rounds} 回</div>` : ""}
        </div>
      </div>
    `
    : `
      <div class="metric-strip">
        <div class="metric-box">
          <div class="metric-box-label">金币</div>
          <div class="metric-box-val num" style="color:var(--gold-text)">${e.gold}</div>
        </div>
        <div class="metric-box">
          <div class="metric-box-label">经理能量 / 爆发</div>
          <div class="metric-box-val num">${e.mgr_energy}% · ${e.mgr_explosive}次</div>
        </div>
        <div class="metric-box">
          <div class="metric-box-label">剩余回合</div>
          <div class="metric-box-val num">${e.left_round}</div>
        </div>
      </div>
    `;

  const heroSectionHtml = pref.modules.hero !== false ? `
    <section class="panel">
      <div class="run-hero">
        <div class="run-hero-left">
          ${avatarHtml(e.main_head, e.main_name, "avatar-lg")}
          <div>
            <div style="font-size:${compact ? "15px" : "17px"};font-weight:800;display:flex;align-items:center;gap:5px;flex-wrap:wrap">${esc(e.main_name)} <span class="badge badge-blue">${esc(e.main_pos || "?")}</span> ${scenarioBadgesHtml}</div>
            <div class="panel-sub">第 ${e.week_no || "—"} 周 · ${esc(e.day_label)} · 回合 ${e.exp_round}/${maxRounds}${!isBlizz && e.is_beach ? " · ★ 海滩集训" : ""}</div>
          </div>
        </div>
        <div style="text-align:right">
          <div class="run-hero-score num" style="font-size:${compact ? "20px" : "24px"}">${e.rank ? e.rank.toLocaleString() : "—"}</div>
          <div class="panel-sub">预估分</div>
        </div>
      </div>

      <div style="margin-top:${compact ? "8px" : "12px"}">
        <div style="display:flex;justify-content:space-between;font-size:${compact ? "12px" : "13px"}">
          <span>当前体力</span>
          <strong class="num">${e.ps} / ${e.ps_max}</strong>
        </div>
        <div class="stamina-bar"><div class="stamina-fill ${psCls}" style="width:${psPct}%"></div></div>
      </div>

      ${metricStripHtml}

      <div style="margin-top:${compact ? "10px" : "14px"}">
        ${compact ? "" : '<h3 class="sub-title" style="margin-bottom:8px">实时六维与设施等级</h3>'}
        <div class="stats-grid">${statsHtml}</div>
      </div>
    </section>
  ` : "";

  const adviceSectionHtml = pref.modules.advice !== false
    ? renderFoldCard(
        pref,
        "advice",
        "军师此刻判断",
        "",
        "",
        `<div class="advice-callout">${esc(e.next_action || "等待下一回合状态更新…")}</div>${renderActiveViewsFoldHtml(e.active_views, compact)}${trainTopHtml}`,
        true,
      )
    : "";

  const statesSectionHtml = renderStatesSectionHtml(e, pref);
  const skillsSectionHtml = renderSkillsSectionHtml(e, pref);
  const shopSectionHtml = renderShopAndGashaSectionHtml(e, pref);

  const equipsCount = normalEquips.length + (showLampChip ? 1 : 0);
  const equipsMaxed = normalEquips.filter((x) => x.is_max).length + (showLampChip && Number((lampEq && lampEq.trammel != null) ? lampEq.trammel : (e.lamp_trammel || 0)) >= 100 ? 1 : 0);
  const equipsSectionHtml = pref.modules.equips !== false
    ? renderFoldCard(
        pref,
        "equips",
        "器材熟度进度",
        equipsCount ? `<span class="badge ${equipsMaxed === equipsCount ? "badge-green" : ""}">${equipsMaxed}/${equipsCount}</span>` : "",
        "",
        equipsBodyHtml,
        true,
      )
    : "";

  const logsSectionHtml = pref.modules.logs !== false
    ? renderFoldCard(
        pref,
        "logs",
        "最新关键日志流",
        `<span class="badge">${(data.recent_lines || []).length}</span>`,
        "",
        `<div class="log-console">${esc((data.recent_lines || []).join("\n") || "暂无新事件")}</div>`,
        !compact,
      )
    : "";

  return `
    <div class="live-drawer-stack">
      ${renderStrategyWarningHtml(e)}
      ${heroSectionHtml}
      ${adviceSectionHtml}
      ${statesSectionHtml}
      ${skillsSectionHtml}
      ${shopSectionHtml}
      ${equipsSectionHtml}
      ${logsSectionHtml}
    </div>
  `;
}

function bindLiveSurfaceInteractions(hostEl, surface, onRerender) {
  if (!hostEl || hostEl._liveInteractionsBound) return;
  hostEl._liveInteractionsBound = true;

  hostEl.addEventListener("toggle", (ev) => {
    const target = ev.target;
    if (!target || target.tagName !== "DETAILS" || !target.dataset || !target.dataset.liveSection) return;
    const pref = getSurfacePref(surface);
    pref.collapsed[target.dataset.liveSection] = !target.open;
    saveLivePrefs();
  }, { capture: true });

  hostEl.addEventListener("click", (ev) => {
    const btn = ev.target && ev.target.closest ? ev.target.closest("[data-live-action]") : null;
    if (!btn) return;
    const action = btn.dataset.liveAction;
    if (action === "toggle-skill-desc") {
      ev.preventDefault();
      ev.stopPropagation();
      const pref = getSurfacePref(surface);
      pref.skillDesc = !pref.skillDesc;
      saveLivePrefs();
      onRerender?.();
      return;
    }
    if (action === "open-planner") {
      const cid = Number(btn.dataset.charId || 0);
      if (!cid) return;
      if (surface === "popout") {
        try { window.focus(); } catch (_) {}
      } else {
        closeLiveDrawer();
      }
      hooks.openPlannerForChar?.(cid, { manual: false });
      return;
    }
    if (action === "open-compat") {
      const cid = Number(btn.dataset.charId || 0);
      if (!cid) return;
      if (surface === "popout") {
        try { window.focus(); } catch (_) {}
      } else {
        closeLiveDrawer();
      }
      hooks.openCompatForCore?.(cid, true);
    }
  });
}

function renderLiveIntoHost(hostEl, data, surface, { force = false, onRerender = null } = {}) {
  if (!hostEl) return;
  const pref = getSurfacePref(surface);
  hostEl.classList.toggle("live-surface-compact", Boolean(pref.compact));
  bindLiveSurfaceInteractions(hostEl, surface, onRerender);

  const nextHtml = buildLiveSurfaceHtml(data, surface);
  if (!force && hostEl._lastLiveHtml === nextHtml) {
    return;
  }
  const prevScrollTop = hostEl.scrollTop;
  hostEl._lastLiveHtml = nextHtml;
  hostEl.innerHTML = nextHtml;
  hostEl.scrollTop = prevScrollTop;
}

function updatePopoutHeader(doc, data) {
  if (!doc || !data) return;
  const dot = doc.getElementById("live-popout-dot");
  const titleEl = doc.getElementById("live-popout-title");
  const subEl = doc.getElementById("live-popout-sub");
  const e = data.edu || {};
  const isRun = data.status === "running_edu";
  const isIdle = data.status === "lobby" || data.status === "settlement";
  if (dot) dot.className = "status-dot " + (isRun ? "running" : isIdle ? "lobby" : "");
  if (titleEl) {
    if (isRun && e.main_name) {
      const maxR = Number(e.max_rounds || (e.chapter_cfg_id === 7 ? 43 : 49));
      titleEl.textContent = `${e.main_name} · R${e.exp_round || 0}/${maxR}${e.rank ? ` · ${e.rank.toLocaleString()}` : ""}`;
    } else {
      titleEl.textContent = data.status_label || "实时育成悬浮栏";
    }
  }
  if (subEl) {
    if (isRun) {
      subEl.textContent = `体 ${e.ps}/${e.ps_max} · 金 ${e.gold} · 更新 ${data.timestamp || "—"}`;
    } else {
      subEl.textContent = data.timestamp ? `更新于 ${data.timestamp}` : (data.error || "等待对局");
    }
  }
}

export function renderLive(data, opts = {}) {
  const force = Boolean(opts && opts.force);
  const dot = $("live-status-dot");
  const isRun = data && data.status === "running_edu";
  const isIdle = data && (data.status === "lobby" || data.status === "settlement");

  if (dot) dot.className = "status-dot " + (isRun ? "running" : isIdle ? "lobby" : "");
  if ($("live-status-label")) $("live-status-label").textContent = (data && data.status_label) || "未知状态";
  if ($("live-status-meta")) {
    $("live-status-meta").textContent = (data && data.log_file)
      ? `监听日志：${data.log_file} · 距上次写入 ${data.idle_sec}s · 更新于 ${data.timestamp}`
      : ((data && data.error) || "暂无日志");
  }

  const pr = (data && data.processes) || {};
  const driverBadgeHtml = pr.driver_running
    ? '<span class="badge badge-blue">托管 运行中</span>'
    : "";
  if ($("live-proc-badges")) {
    $("live-proc-badges").innerHTML = `
      <span class="badge ${pr.game_running ? "badge-green" : ""}">游戏 ${pr.game_running ? "运行中" : "未开"}</span>
      ${driverBadgeHtml}
      <span class="badge ${pr.hud_running ? "badge-purple" : ""}">HUD ${pr.hud_running ? "开" : "关"}</span>
    `;
  }

  const drawerHost = $("live-main-body");
  if (drawerHost) {
    renderLiveIntoHost(drawerHost, data, "drawer", {
      force,
      onRerender: () => {
        if (state.liveLast) renderLive(state.liveLast, { force: true });
      },
    });
  }

  if (isLivePopoutOpen()) {
    const pDoc = state.livePopoutWin.document;
    updatePopoutHeader(pDoc, data);
    const pBody = pDoc.getElementById("live-popout-body");
    if (pBody) {
      renderLiveIntoHost(pBody, data, "popout", {
        force,
        onRerender: () => {
          if (state.liveLast) renderLive(state.liveLast, { force: true });
        },
      });
    }
  }
}

/* ==================== 一键独立悬浮窗（Document PiP + 弹窗降级） ==================== */

function copyThemeAttrsToDoc(targetDoc) {
  if (!targetDoc || !targetDoc.documentElement) return;
  const srcRoot = document.documentElement;
  const dstRoot = targetDoc.documentElement;
  dstRoot.lang = srcRoot.lang || "zh-CN";
  dstRoot.setAttribute("data-live-popout", "1");
  for (const attr of ["data-theme", "data-theme-mode", "data-festival"]) {
    const v = srcRoot.getAttribute(attr);
    if (v != null) dstRoot.setAttribute(attr, v);
    else dstRoot.removeAttribute(attr);
  }
}

export function syncLivePopoutTheme() {
  if (!isLivePopoutOpen()) return;
  try {
    copyThemeAttrsToDoc(state.livePopoutWin.document);
  } catch (_) {}
}

function cloneStylesToPopout(targetDoc) {
  const head = targetDoc.head;
  // 关键：Document PiP 窗口 URL 为 about:blank，注入 <base> 保障 /assets/... 图标与相对样式 100% 命中
  const baseEl = targetDoc.createElement("base");
  baseEl.href = window.location.href;
  head.appendChild(baseEl);

  const titleEl = targetDoc.createElement("title");
  titleEl.textContent = "实时育成悬浮栏 · HoopCoach";
  head.appendChild(titleEl);

  document.querySelectorAll('link[rel="stylesheet"]').forEach((link) => {
    const href = link.getAttribute("href");
    if (!href) return;
    const cloned = targetDoc.createElement("link");
    cloned.rel = "stylesheet";
    cloned.href = new URL(href, window.location.href).href;
    head.appendChild(cloned);
  });
  document.querySelectorAll("style").forEach((styleEl) => {
    const cloned = targetDoc.createElement("style");
    cloned.textContent = styleEl.textContent;
    head.appendChild(cloned);
  });
}

function syncPopoutShellControls(pDoc) {
  if (!pDoc) return;
  const pref = getSurfacePref("popout");
  const dBtn = pDoc.getElementById("btn-popout-density");
  if (dBtn) {
    dBtn.textContent = pref.compact ? "完整" : "简洁";
    dBtn.title = pref.compact ? "切换完整信息密度" : "切换紧凑侧栏密度";
  }
  const cBtn = pDoc.getElementById("btn-popout-customize");
  if (cBtn) {
    cBtn.setAttribute("aria-expanded", _popoutCustomizeOpen ? "true" : "false");
    cBtn.classList.toggle("is-active", _popoutCustomizeOpen);
  }
  const cBar = pDoc.getElementById("live-popout-customize");
  if (cBar) {
    cBar.classList.toggle("hidden", !_popoutCustomizeOpen);
    if (_popoutCustomizeOpen) {
      renderCustomizeBar(cBar, "popout", () => {
        if (state.liveLast) renderLive(state.liveLast, { force: true });
      });
    }
  }
  const body = pDoc.getElementById("live-popout-body");
  if (body) {
    body.classList.toggle("live-surface-compact", Boolean(pref.compact));
  }
}

function mountPopoutShell(pipWin, { isStandalone = false } = {}) {
  const pDoc = pipWin.document;
  pDoc.body.innerHTML = `
    <div class="live-popout-shell">
      <header class="live-popout-topbar">
        <div class="live-popout-brand">
          <span class="status-dot" id="live-popout-dot"></span>
          <div class="live-popout-title-wrap">
            <div class="live-popout-title" id="live-popout-title">实时育成悬浮栏</div>
            <div class="live-popout-sub" id="live-popout-sub">正在同步对局数据…</div>
          </div>
        </div>
        <div class="live-popout-actions">
          <button id="btn-popout-density" class="action-btn action-btn-sm" type="button">完整</button>
          <button id="btn-popout-customize" class="action-btn action-btn-sm" type="button" aria-expanded="false">显示项</button>
          <button id="btn-popout-refresh" class="action-btn action-btn-sm" type="button" title="立即刷新">↻</button>
          ${isStandalone ? "" : '<button id="btn-popout-return" class="action-btn action-btn-sm" type="button" title="关闭悬浮窗并回到作战室">收回</button>'}
        </div>
      </header>
      <div id="live-popout-customize" class="live-customize-bar hidden" aria-label="悬浮窗显示模块"></div>
      <main id="live-popout-body" class="live-popout-body"></main>
    </div>
  `;

  syncPopoutShellControls(pDoc);

  pDoc.getElementById("btn-popout-density")?.addEventListener("click", () => {
    const pref = getSurfacePref("popout");
    pref.compact = !pref.compact;
    saveLivePrefs();
    syncPopoutShellControls(pDoc);
    if (isStandalone) {
      if (state.liveLast) {
        renderLiveIntoHost(pDoc.getElementById("live-popout-body"), state.liveLast, "popout", { force: true });
      }
    } else if (state.liveLast) {
      renderLive(state.liveLast, { force: true });
    }
  });

  pDoc.getElementById("btn-popout-customize")?.addEventListener("click", () => {
    _popoutCustomizeOpen = !_popoutCustomizeOpen;
    syncPopoutShellControls(pDoc);
  });

  pDoc.getElementById("btn-popout-refresh")?.addEventListener("click", () => {
    if (isStandalone) {
      pipWin._standalonePollNow?.();
    } else {
      pollLiveNow();
    }
  });

  pDoc.getElementById("btn-popout-return")?.addEventListener("click", () => {
    closeLivePopout({ reopenDrawer: true });
    try { window.focus(); } catch (_) {}
  });
}

function cleanupPopoutObserver() {
  if (_pipThemeObserver) {
    try { _pipThemeObserver.disconnect(); } catch (_) {}
    _pipThemeObserver = null;
  }
}

export function closeLivePopout({ reopenDrawer = false } = {}) {
  const pipWin = state.livePopoutWin;
  state.livePopoutWin = null;
  _popoutCustomizeOpen = false;
  cleanupPopoutObserver();
  if (pipWin && !pipWin.closed) {
    try { pipWin.close(); } catch (_) {}
  }
  if (state.livePopoutFallbackWin && !state.livePopoutFallbackWin.closed) {
    try { state.livePopoutFallbackWin.close(); } catch (_) {}
  }
  state.livePopoutFallbackWin = null;
  syncDrawerLiveControls();
  if (reopenDrawer) {
    openLiveDrawer();
  } else if (!state.liveDrawerOpen) {
    stopLiveLoop();
    startLiveKeepAlive();
  } else {
    startLiveLoop();
  }
}

export async function openLivePopout() {
  if (isLivePopoutOpen()) {
    try { state.livePopoutWin.focus(); } catch (_) {}
    return true;
  }

  // 优先走 Edge/Chrome 原生 Document Picture-in-Picture：真·系统级置顶、无地址栏、零打包依赖
  if (window.documentPictureInPicture && typeof window.documentPictureInPicture.requestWindow === "function") {
    try {
      const pipWin = await window.documentPictureInPicture.requestWindow({
        width: 416,
        height: 760,
      });
      state.livePopoutWin = pipWin;
      copyThemeAttrsToDoc(pipWin.document);
      cloneStylesToPopout(pipWin.document);
      mountPopoutShell(pipWin, { isStandalone: false });

      cleanupPopoutObserver();
      _pipThemeObserver = new MutationObserver(() => syncLivePopoutTheme());
      _pipThemeObserver.observe(document.documentElement, {
        attributes: true,
        attributeFilter: ["data-theme", "data-theme-mode", "data-festival"],
      });

      pipWin.addEventListener("pagehide", () => {
        if (state.livePopoutWin === pipWin) {
          state.livePopoutWin = null;
        }
        _popoutCustomizeOpen = false;
        cleanupPopoutObserver();
        syncDrawerLiveControls();
        if (state.liveDrawerOpen) {
          startLiveLoop();
        } else {
          stopLiveLoop();
          startLiveKeepAlive();
        }
      });

      // 自动收起主页面遮罩抽屉，让作战室立即可操作，同时维持前台 PiP 定时器刷新
      if (state.liveDrawerOpen) {
        closeLiveDrawer();
      }
      syncDrawerLiveControls();
      if (state.liveLast) {
        renderLive(state.liveLast, { force: true });
      }
      startLiveLoop();
      pollLiveNow();
      return true;
    } catch (err) {
      // 用户取消或环境受限则回退独立小窗
      console.warn("Document PiP request failed, falling back to popup window:", err);
    }
  }

  // 降级路径（Firefox / Safari / 不支持 Document PiP 环境）：弹出独立 /live.html 小窗
  try {
    const popup = window.open(
      "./live.html",
      "lqsn_live_popout",
      "popup=yes,width=416,height=760,resizable=yes,scrollbars=yes",
    );
    if (popup) {
      state.livePopoutFallbackWin = popup;
      try { popup.focus(); } catch (_) {}
      if (state.liveDrawerOpen) closeLiveDrawer();
      return true;
    }
  } catch (_) {}
  return false;
}

export async function toggleLivePopout() {
  if (isLivePopoutOpen()) {
    closeLivePopout({ reopenDrawer: false });
    return false;
  }
  return openLivePopout();
}

/* ==================== 独立 /live.html 页面入口（降级小窗 & 直达页复用） ==================== */

export function initStandaloneLivePage() {
  document.documentElement.setAttribute("data-live-popout", "1");
  state.online = window.location.protocol !== "file:";
  let timer = null;

  const pollOnce = async () => {
    const body = document.getElementById("live-popout-body");
    if (!state.online) {
      if (body) {
        body.innerHTML = '<div class="panel empty-state">请通过本地服务（http://127.0.0.1:8765/live.html）访问以启用实时同步</div>';
      }
      return;
    }
    try {
      const data = await apiGet("/api/live");
      state.liveLast = data;
      updatePopoutHeader(document, data);
      if (body) {
        renderLiveIntoHost(body, data, "popout", {
          onRerender: () => {
            if (state.liveLast) {
              renderLiveIntoHost(body, state.liveLast, "popout", { force: true });
            }
          },
        });
      }
    } catch (err) {
      const subEl = document.getElementById("live-popout-sub");
      if (subEl) subEl.textContent = `读取失败：${err.message}`;
    }
  };

  window._standalonePollNow = pollOnce;
  mountPopoutShell(window, { isStandalone: true });

  // 监听主窗口在 localStorage 中修改主题，实时跟随切换
  window.addEventListener("storage", (e) => {
    if (e.key === "lqsn_dash_theme_v1") {
      const mode = e.newValue || "system";
      const prefersDark = window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches;
      const resolved = mode === "dark" ? "dark" : (mode === "light" ? "light" : (prefersDark ? "dark" : "light"));
      document.documentElement.setAttribute("data-theme-mode", mode);
      document.documentElement.setAttribute("data-theme", resolved);
    }
  });

  pollOnce();
  timer = window.setInterval(pollOnce, state.livePollMs || 2500);
  window.addEventListener("beforeunload", () => {
    if (timer != null) window.clearInterval(timer);
  });
}
