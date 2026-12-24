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
  const borSig = bor.map((n) => `${n.note_id}:${n.rank}:${n.score}:${n.friend || ""}:${n.last_seen || ""}:${n.highlights || ""}`).join("|");
  const eqSig = eqOwn.map((e) => `${e.cfg_id}:${e.level}:${e.awake_level}:${e.break_level}`).join("|");
  const eqBorSig = eqBor.map((e) => `${e.cfg_id}:${e.borrow_friend || ""}`).join("|");
  const eqExSig = eqEx.map((e) => `${e.cfg_id}`).join("|");
  return `${own.length}#${ownSig}##${bor.length}#${borSig}##${eqOwn.length}#${eqSig}##${eqBor.length}#${eqBorSig}##${eqEx.length}#${eqExSig}`;
}

export const computeBoxPoolFingerprint = _computeBoxPoolFingerprint;

export async function loadCoreData(opts = {}) {
  const prevBoxFp = state.box ? computeBoxPoolFingerprint(state.box) : "";
  try {
    const [ov, box, compat, plansRes] = await Promise.all([
      apiGet("/api/overview"),
      apiGet("/api/box"),
      apiGet("/api/compatibility"),
      apiGet("/api/plans").catch(() => ({ plans: [] })),
    ]);
    state.online = true;
    state.overview = ov;
    state.box = box;
    if (box && [5, 6, 7].includes(Number(box.note_scan_min_rank))) {
      state.noteScanMinRank = Number(box.note_scan_min_rank);
    }
    state.compat = compat;
    state.plans = (plansRes && plansRes.plans) || [];
    if (opts && opts.syncMeta && typeof opts.syncMeta === "object") {
      const m = opts.syncMeta;
      state.lastSyncMeta = {
        runs_rev: Number(m.runs_rev || 0),
        battles_rev: Number(m.battles_rev || 0),
        pools_rev: Number(m.pools_rev || 0),
        runs_mtime: Number(m.runs_mtime || 0),
        battles_mtime: Number(m.battles_mtime || 0),
        pools_mtime: Number(m.pools_mtime || 0),
        last_event: m.last_event || null,
      };
    }
    setConnBadge(true, "本地服务在线");
    hooks.syncFeedbackOnlineState?.(true);
  } catch (_) {
    state.online = false;
    hooks.syncFeedbackOnlineState?.(false);
    hooks.clearEquipLiveTimer?.();
    hooks.clearNoteLiveTimer?.();
    hooks.clearRosterLiveTimer?.();
    hooks.stopLiveLoop?.();
    hooks.stopLiveKeepAlive?.();
    const snap = window.LQSN_DASHBOARD_SNAPSHOT;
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
  if (shouldRefreshPlanner) {
    state.compatRevData = null;
    if (state.view !== "box") {
      state.plannerData = null;
    }
  }

  syncCelebrationState(state.overview, state.box);
  hooks.renderOverview?.();
  hooks.renderRunsList?.();
  hooks.initBoxControls?.({ forceReloadPlanner: shouldRefreshPlanner });
  if (state.view === "compat") {
    hooks.ensureCompatReady?.();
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
      if (state.liveDrawerOpen) {
        hooks.renderLive?.(d);
      }
    }).catch(() => {});
    hooks.startLiveKeepAlive?.();
    loadCloudSyncStatus();
  } else {
    const panel = $("cloud-sync-panel");
    if (panel) panel.classList.add("hidden");
  }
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
