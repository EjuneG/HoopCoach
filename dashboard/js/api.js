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

export async function loadCoreData() {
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
    setConnBadge(true, "本地服务在线");
  } catch (_) {
    state.online = false;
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

  syncCelebrationState(state.overview, state.box);
  hooks.renderOverview?.();
  hooks.renderRunsList?.();
  hooks.initBoxControls?.();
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
