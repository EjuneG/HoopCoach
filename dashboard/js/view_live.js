import { state, hooks } from "./state.js";
import { $, esc, avatarHtml, equipIcoHtml, syncSlidingPill, openOverlayA11y, closeOverlayA11y } from "./utils.js";
import { apiGet } from "./api.js";

const KEEP_ALIVE_MS = 8000;

export function startLiveLoop() {
  stopLiveLoop();
  if (state.liveDrawerOpen && state.livePollMs > 0 && state.online) {
    state.liveTimer = setInterval(pollLiveNow, state.livePollMs);
  }
}

export function stopLiveLoop() {
  if (state.liveTimer) {
    clearInterval(state.liveTimer);
    state.liveTimer = null;
  }
}

export function startLiveKeepAlive() {
  stopLiveKeepAlive();
  if (!state.online) return;
  state.liveKeepAliveTimer = setInterval(() => {
    if (!state.online || state.liveDrawerOpen || document.visibilityState === "hidden") return;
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
  stopLiveLoop();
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

function renderActiveViewsFoldHtml(activeViews) {
  if (!Array.isArray(activeViews) || !activeViews.length) return "";
  return `<details class="live-debug-details" style="margin-top:8px"><summary class="panel-sub" style="cursor:pointer;user-select:none">调试界面栈（${activeViews.length}）</summary><div class="panel-sub" style="margin-top:4px;word-break:break-all">${esc(activeViews.join(" / "))}</div></details>`;
}

function liveLampIconSvg() {
  return `<svg viewBox="0 0 20 20" width="14" height="14" aria-hidden="true">
    <path fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" d="M7 3.5h6M8 3.5v2h4v-2M6.2 6.5h7.6l1 7.3a2 2 0 0 1-2 2.2H7.2a2 2 0 0 1-2-2.2l1-7.3zM7.5 16v1.5h5V16"/>
    <path fill="currentColor" d="M10 8.6c1.1 1.1 1.7 2 1.7 2.9a1.7 1.7 0 1 1-3.4 0c0-.9.6-1.8 1.7-2.9z"/>
  </svg>`;
}

export function renderLive(data) {
  const dot = $("live-status-dot");
  const isRun = data.status === "running_edu";
  const isIdle = data.status === "lobby" || data.status === "settlement";

  if (dot) dot.className = "status-dot " + (isRun ? "running" : isIdle ? "lobby" : "");
  if ($("live-status-label")) $("live-status-label").textContent = data.status_label || "未知状态";
  if ($("live-status-meta")) {
    $("live-status-meta").textContent = data.log_file
      ? `监听日志：${data.log_file} · 距上次写入 ${data.idle_sec}s · 更新于 ${data.timestamp}`
      : (data.error || "暂无日志");
  }

  const pr = data.processes || {};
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

  const host = $("live-main-body");
  if (!host) return;
  if (!data.ok || !data.edu) {
    host.innerHTML = `<div class="panel empty-state">${esc(data.error || "暂未捕获到育成状态")}</div>`;
    return;
  }

  const e = data.edu;

  // 大厅 / 备战选人态：展示清爽的备战或待命视图，绝不混入上一局的体力/六维/器材残留
  if (data.status === "lobby" || (data.status === "offline" && !e.exp_round)) {
    const isPre = Boolean(e.is_pre_edu && e.main_char_id);
    const leftPanelHtml = isPre
      ? `
        <div class="run-hero">
          <div class="run-hero-left">
            ${avatarHtml(e.main_head, e.main_name, "avatar-lg")}
            <div>
              <div style="font-size:17px;font-weight:800">
                ${esc(e.main_name)}
                ${e.main_pos ? `<span class="badge badge-blue">${esc(e.main_pos)}</span>` : ""}
                <span class="badge badge-gold">备战选人中</span>
              </div>
              <div class="panel-sub">已同步游戏内编队主力 · 等待完成笔记/器材编队并点「开始育成」</div>
            </div>
          </div>
        </div>
        <div style="display:flex;gap:10px;flex-wrap:wrap;margin-top:16px">
          <button id="btn-live-open-planner" class="action-btn action-btn-sm" type="button">🧭 查看 ${esc(e.main_name)} 推荐配装</button>
          <button id="btn-live-open-compat" class="action-btn action-btn-sm" type="button">💞 打开 ${esc(e.main_name)} 相性沙盒</button>
        </div>
      `
      : `
        <div class="empty-state" style="padding:24px 14px">
          <div style="font-size:15px;font-weight:700;margin-bottom:6px">${esc(data.status_label || "大厅 / 准备开局")}</div>
          <div class="panel-sub">上一局已结束或尚未开局；在游戏里进入育成选人界面后，这里与配装器 / 相性沙盒会自动切到新角色。</div>
        </div>
      `;

    host.innerHTML = `
      <div class="live-drawer-stack">
        ${renderStrategyWarningHtml(e)}
        <section class="panel">${leftPanelHtml}</section>
        <section class="panel">
          <h3 class="panel-title" style="margin-bottom:10px">军师此刻判断</h3>
          <div class="advice-callout">
            ${esc(e.next_action || "等待进入育成编队或开始新一局…")}
          </div>
          ${renderActiveViewsFoldHtml(e.active_views)}
        </section>
        <section class="panel">
          <div class="panel-head" style="margin-bottom:8px">
            <h3 class="panel-title">最新关键日志流</h3>
            <span class="panel-sub">最近 ${(data.recent_lines || []).length} 条</span>
          </div>
          <div class="log-console">${esc((data.recent_lines || []).join("\n") || "暂无新事件")}</div>
        </section>
      </div>
    `;
    if (isPre) {
      $("btn-live-open-planner")?.addEventListener("click", () => {
        closeLiveDrawer();
        hooks.openPlannerForChar?.(e.main_char_id, { manual: false });
      });
      $("btn-live-open-compat")?.addEventListener("click", () => {
        closeLiveDrawer();
        hooks.openCompatForCore?.(e.main_char_id, true);
      });
    }
    return;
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

  const equipsHtml = (normalEquips.length || showLampChip) ? `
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
    <div class="table-wrap" style="margin-top:10px">
      <table class="data-table">
        <thead><tr><th>推荐顺位</th><th>训练项</th><th>EV</th><th>耗体</th><th>失败率</th></tr></thead>
        <tbody>
          ${e.train_top.map((t, i) => `
            <tr>
              <td><span class="badge ${i === 0 ? "badge-green" : ""}">#${i + 1}</span></td>
              <td><strong>${esc(t.name)}</strong></td>
              <td style="font-weight:700;color:${i === 0 ? "var(--green)" : "inherit"}">${t.ev}</td>
              <td>${t.ps_cost}</td>
              <td>${t.fail_rate}%</td>
            </tr>
          `).join("")}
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
          <div class="metric-box-label">当前气温${tempInfo.label ? ` · ${esc(tempInfo.label)}` : ""}</div>
          <div class="metric-box-val num" style="color:${tempInfo.color}">${esc(tempInfo.txt)}</div>
        </div>
        <div class="metric-box">
          <div class="metric-box-label">营地总级</div>
          <div class="metric-box-val num">Lv.${bTotal}</div>
          <div style="font-size:11px;color:var(--text-dim);margin-top:2px">球${bCourt}·餐${bDiner}·营${bCamp}</div>
        </div>
        <div class="metric-box"${e.witch_burst ? ' style="background:var(--gold-soft);border-color:var(--gold-border)"' : ""}>
          <div class="metric-box-label">${e.witch_burst ? "🏮 雪灯祭中" : "剩余回合"}</div>
          <div class="metric-box-val num"${e.witch_burst ? ' style="color:var(--gold-text)"' : ""}>${e.left_round}</div>
          ${e.witch_burst && e.witch_burst_left_rounds > 0 ? `<div style="font-size:11px;color:var(--gold-text);margin-top:2px">灯祭剩 ${e.witch_burst_left_rounds} 回</div>` : ""}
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

  host.innerHTML = `
    <div class="live-drawer-stack">
      ${renderStrategyWarningHtml(e)}
      <section class="panel">
        <div class="run-hero">
          <div class="run-hero-left">
            ${avatarHtml(e.main_head, e.main_name, "avatar-lg")}
            <div>
              <div style="font-size:17px;font-weight:800;display:flex;align-items:center;gap:6px;flex-wrap:wrap">${esc(e.main_name)} <span class="badge badge-blue">${esc(e.main_pos || "?")}</span> ${scenarioBadgesHtml}</div>
              <div class="panel-sub">第 ${e.week_no || "—"} 周 · ${esc(e.day_label)} · 回合 ${e.exp_round}/${maxRounds}${!isBlizz && e.is_beach ? " · ★ 海滩集训" : ""}</div>
            </div>
          </div>
          <div style="text-align:right">
            <div class="run-hero-score num" style="font-size:24px">${e.rank ? e.rank.toLocaleString() : "—"}</div>
            <div class="panel-sub">当前预估分</div>
          </div>
        </div>

        <div style="margin-top:12px">
          <div style="display:flex;justify-content:space-between;font-size:13px">
            <span>当前体力</span>
            <strong class="num">${e.ps} / ${e.ps_max}</strong>
          </div>
          <div class="stamina-bar"><div class="stamina-fill ${psCls}" style="width:${psPct}%"></div></div>
        </div>

        ${metricStripHtml}

        <div style="margin-top:14px">
          <h3 class="sub-title" style="margin-bottom:8px">实时六维与设施等级</h3>
          <div class="stats-grid">${statsHtml}</div>
        </div>
      </section>

      <section class="panel">
        <h3 class="panel-title" style="margin-bottom:10px">军师此刻判断</h3>
        <div class="advice-callout">
          ${esc(e.next_action || "等待下一回合状态更新…")}
        </div>
        ${renderActiveViewsFoldHtml(e.active_views)}
        ${trainTopHtml}
      </section>

      <section class="panel">
        <h3 class="panel-title" style="margin-bottom:4px">器材熟度进度</h3>
        ${equipsHtml}
      </section>

      <section class="panel">
        <div class="panel-head" style="margin-bottom:8px">
          <h3 class="panel-title">最新关键日志流</h3>
          <span class="panel-sub">最近 ${(data.recent_lines || []).length} 条</span>
        </div>
        <div class="log-console">${esc((data.recent_lines || []).join("\n") || "暂无新事件")}</div>
      </section>
    </div>
  `;
}
