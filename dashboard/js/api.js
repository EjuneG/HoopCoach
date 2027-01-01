import { state, hooks } from "./state.js";
import { $, setConnBadge } from "./utils.js";
import { syncCelebrationState } from "./celebrations.js";

export async function apiGet(url) {
  const resp = await fetch(url, { cache: "no-store" });
  if (!resp.ok) {
    throw new Error(`HTTP ${resp.status}`);
  }
  return resp.json();
}

function _computeBoxPoolFingerprint(box) {
  if (!box || typeof box !== "object") return "";
  const own = Array.isArray(box.own_notes) ? box.own_notes : [];
  const bor = Array.isArray(box.borrowed_notes) ? box.borrowed_notes : [];
  const eqOwn = Array.isArray(box.owned_equips) ? box.owned_equips : [];
  const eqBor = Array.isArray(box.borrowed_equips) ? box.borrowed_equips : [];
  const eqEx = Array.isArray(box.excluded_equips) ? box.excluded_equips : [];
  const ownSig = own.map((n) => `${n.note_id}:${n.rank}:${n.score}:${n.last_seen || ""}:${n.highlights || ""}`).join("|");
  const borSig = bor.map((n) => `${n.note_id}:${n.rank}:${n.score}:${n.friend || ""}:${(n.borrow_sources || []).join(",")}:${n.last_seen || ""}:${n.highlights || ""}`).join("|");
  const eqSig = eqOwn.map((e) => `${e.cfg_id}:${e.level}:${e.awake_level}:${e.break_level}`).join("|");
  const eqBorSig = eqBor.map((e) => `${e.cfg_id}:${e.borrow_friend || ""}`).join("|");
  const eqExSig = eqEx.map((e) => `${e.cfg_id}`).join("|");
  return `${own.length}#${ownSig}##${bor.length}#${borSig}##${eqOwn.length}#${eqSig}##${eqBor.length}#${eqBorSig}##${eqEx.length}#${eqExSig}`;
}

export const computeBoxPoolFingerprint = _computeBoxPoolFingerprint;

let _offlineSnapshotPromise = null;
let _compatInFlight = null;
let _compatVersion = 0;
let _compatPrewarmTimer = null;
let _compatPrewarmIdleId = null;

export function ensureOfflineSnapshotLoaded() {
  if (window.LQSN_DASHBOARD_SNAPSHOT) {
    return Promise.resolve(window.LQSN_DASHBOARD_SNAPSHOT);
  }
  if (_offlineSnapshotPromise) return _offlineSnapshotPromise;
  _offlineSnapshotPromise = new Promise((resolve) => {
    const existing = document.querySelector('script[data-lqsn-snapshot="1"]');
    if (existing) {
      if (window.LQSN_DASHBOARD_SNAPSHOT) {
        resolve(window.LQSN_DASHBOARD_SNAPSHOT);
        return;
      }
      existing.addEventListener("load", () => resolve(window.LQSN_DASHBOARD_SNAPSHOT || null), { once: true });
      existing.addEventListener("error", () => resolve(window.LQSN_DASHBOARD_SNAPSHOT || null), { once: true });
      return;
    }
    const sc = document.createElement("script");
    sc.src = "data/snapshot.js";
    sc.async = true;
    sc.dataset.lqsnSnapshot = "1";
    sc.onload = () => resolve(window.LQSN_DASHBOARD_SNAPSHOT || null);
    sc.onerror = () => resolve(null);
    (document.body || document.head || document.documentElement).appendChild(sc);
  }).finally(() => {
    if (!window.LQSN_DASHBOARD_SNAPSHOT) {
      _offlineSnapshotPromise = null;
    }
  });
  return _offlineSnapshotPromise;
}

export function cancelCompatPrewarm() {
  if (_compatPrewarmTimer !== null) {
    clearTimeout(_compatPrewarmTimer);
    _compatPrewarmTimer = null;
  }
  if (_compatPrewarmIdleId !== null && typeof window.cancelIdleCallback === "function") {
    try {
      window.cancelIdleCallback(_compatPrewarmIdleId);
    } catch (_) {}
    _compatPrewarmIdleId = null;
  }
}

export function invalidateCompatCache() {
  cancelCompatPrewarm();
  _compatVersion += 1;
  state.compat = null;
  state.compatRevData = null;
}

export async function ensureCompatDataLoaded(opts = {}) {
  const force = Boolean(opts && opts.force);
  if (!state.online) {
    return state.compat || null;
  }
  if (!force && state.compat) {
    return state.compat;
  }
  if (!force && _compatInFlight) {
    return _compatInFlight;
  }
  cancelCompatPrewarm();
  const reqVer = ++_compatVersion;
  let reqPromise = null;
  reqPromise = apiGet("/api/compatibility")
    .then((data) => {
      if (reqVer === _compatVersion && state.online) {
        state.compat = data;
      }
      return state.compat || data;
    })
    .catch(() => null)
    .finally(() => {
      if (_compatInFlight === reqPromise) {
        _compatInFlight = null;
      }
    });
  _compatInFlight = reqPromise;
  return reqPromise;
}

export function scheduleCompatPrewarm(delayMs = 950) {
  if (!state.online || state.compat || _compatInFlight) return;
  cancelCompatPrewarm();
  const runPrewarm = () => {
    _compatPrewarmIdleId = null;
    if (!state.online || state.compat || _compatInFlight) return;
    ensureCompatDataLoaded({ silent: true }).then((data) => {
      if (data && state.view === "compat") {
        hooks.ensureCompatReady?.();
      }
    });
  };
  _compatPrewarmTimer = setTimeout(() => {
    _compatPrewarmTimer = null;
    if (!state.online || state.compat || _compatInFlight) return;
    if (typeof window.requestIdleCallback === "function") {
      _compatPrewarmIdleId = window.requestIdleCallback(runPrewarm, { timeout: 2500 });
    } else {
      runPrewarm();
    }
  }, Math.max(0, Number(delayMs) || 0));
}

export async function loadCoreData(opts = {}) {
  const prevBoxFp = state.box ? computeBoxPoolFingerprint(state.box) : "";
  const isFileProtocol = Boolean(window.location && window.location.protocol === "file:");
  let loadedOnline = false;
  if (!isFileProtocol) {
    try {
      const [ov, box, plansRes] = await Promise.all([
        apiGet("/api/overview"),
        apiGet("/api/box"),
        apiGet("/api/plans").catch(() => ({ plans: [] })),
      ]);
      loadedOnline = true;
      state.online = true;
      state.overview = ov;
      state.box = box;
      if (box && [5, 6, 7].includes(Number(box.note_scan_min_rank))) {
        state.noteScanMinRank = Number(box.note_scan_min_rank);
      }
      state.plans = (plansRes && plansRes.plans) || [];
      if (opts && opts.syncMeta && typeof opts.syncMeta === "object") {
        const m = opts.syncMeta;
        state.lastSyncMeta = {
          runs_rev: Number(m.runs_rev || 0),
          battles_rev: Number(m.battles_rev || 0),
          pools_rev: Number(m.pools_rev || 0),
          profile_rev: Number(m.profile_rev || 0),
          profile_id: String(m.profile_id || ""),
          runs_mtime: Number(m.runs_mtime || 0),
          battles_mtime: Number(m.battles_mtime || 0),
          pools_mtime: Number(m.pools_mtime || 0),
          last_event: m.last_event || null,
        };
      }
      setConnBadge(true, "本地服务在线");
      hooks.syncFeedbackOnlineState?.(true);
    } catch (_) {
      loadedOnline = false;
    }
  }

  if (!loadedOnline) {
    cancelCompatPrewarm();
    state.online = false;
    hooks.syncFeedbackOnlineState?.(false);
    hooks.clearEquipLiveTimer?.();
    hooks.clearNoteLiveTimer?.();
    hooks.clearRosterLiveTimer?.();
    hooks.stopLiveLoop?.();
    hooks.stopLiveKeepAlive?.();
    const snap = await ensureOfflineSnapshotLoaded();
    if (snap) {
      state.overview = snap.overview;
      state.box = snap.box;
      state.compat = snap.compatibility || null;
      state.plans = (snap.plans && snap.plans.plans) || [];
      setConnBadge(false, "离线静态");
      hooks.updateLivePulseUI?.(null);
    } else {
      setConnBadge(false, "未连接");
      hooks.updateLivePulseUI?.(null);
      return;
    }
  }

  const nextBoxFp = state.box ? computeBoxPoolFingerprint(state.box) : "";
  const poolChanged = Boolean(prevBoxFp && nextBoxFp && prevBoxFp !== nextBoxFp);
  const shouldRefreshPlanner = Boolean((opts && opts.refreshPlanner) || poolChanged);
  const shouldRefreshCompat = Boolean((opts && (opts.refreshCompat || opts.refreshPlanner)) || poolChanged);
  if (shouldRefreshPlanner) {
    state.compatRevData = null;
    if (state.view !== "box") {
      state.plannerData = null;
    }
  }
  if (state.online && shouldRefreshCompat) {
    invalidateCompatCache();
  }

  syncCelebrationState(state.overview, state.box);
  hooks.renderOverview?.();
  hooks.renderRunsList?.();
  hooks.initBoxControls?.({ forceReloadPlanner: shouldRefreshPlanner });
  if (state.view === "compat") {
    hooks.ensureCompatReady?.({ force: shouldRefreshCompat });
  } else if (state.online && !state.compat) {
    scheduleCompatPrewarm(950);
  }
  if (state.view === "plans") {
    hooks.renderPlansView?.();
  }

  // 在线时静默探测一次 live 状态、启动 8s 低频保活与云漫游状态
  if (state.online) {
    apiGet("/api/live").then((d) => {
      state.liveLast = d;
      hooks.updateLivePulseUI?.(d);
      hooks.syncCompatCoreFromLive?.(d, state.view === "compat");
      hooks.syncPlannerCharFromLive?.(d, state.view === "box");
      if (d && d.sync_meta) {
        hooks.handleAutoSyncMeta?.(d.sync_meta);
      }
      if (state.liveDrawerOpen || hooks.isLivePopoutOpen?.()) {
        hooks.renderLive?.(d);
      }
    }).catch(() => {});
    hooks.startLiveKeepAlive?.();
    loadCloudSyncStatus();
    loadProfilesStatus();
  } else {
    const panel = $("cloud-sync-panel");
    if (panel) panel.classList.add("hidden");
    const wrap = $("profile-switcher-wrap");
    if (wrap) wrap.style.display = "none";
  }
}

export async function loadProfilesStatus() {
  try {
    const data = await apiGet("/api/profiles");
    if (data && data.ok) {
      state.activeProfile = data.active || null;
      state.profiles = Array.isArray(data.profiles) ? data.profiles : [];
      hooks.renderProfileSwitcher?.(state.activeProfile, state.profiles);
    }
  } catch (_) {}
}

export async function switchActiveProfile(profileId) {
  const resp = await fetch("/api/profiles/switch", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    cache: "no-store",
    body: JSON.stringify({ profile_id: String(profileId || "") }),
  });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok || !data || !data.ok) {
    throw new Error((data && data.error) || `HTTP ${resp.status}`);
  }
  state.activeProfile = data.active || null;
  state.profiles = Array.isArray(data.profiles) ? data.profiles : [];
  return data;
}

export async function loadCloudSyncStatus() {
  try {
    const data = await apiGet("/api/cloud-sync/status");
    if (data && data.ok) {
      state.cloudSync = data;
      hooks.renderCloudSyncPanel?.(data);
    }
  } catch (_) {}
}

export async function fetchFeedbackMeta() {
  return apiGet("/api/feedback/meta");
}

export async function submitFeedback(payload) {
  const resp = await fetch("/api/feedback", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    cache: "no-store",
    body: JSON.stringify(payload || {}),
  });
  const data = await resp.json().catch(() => ({}));
  return {
    ok: Boolean(resp.ok && data && data.ok),
    status: resp.status,
    data: data && typeof data === "object" ? data : {},
  };
}
