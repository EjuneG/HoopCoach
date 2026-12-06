import { state, hooks } from "./state.js";
import { $, esc, avatarHtml, equipIcoHtml } from "./utils.js";
import { apiGet } from "./api.js";

export function startLiveLoop() {
  stopLiveLoop();
  if (state.livePollMs > 0 && state.online) {
    state.liveTimer = setInterval(pollLiveNow, state.livePollMs);
  }
}

export function stopLiveLoop() {
  if (state.liveTimer) {
    clearInterval(state.liveTimer);
    state.liveTimer = null;
  }
}

export async function pollLiveNow() {
  if (!state.online) {
    $("live-status-label").textContent = "离线静态模式无法读取实时日志";
    $("live-status-meta").textContent = "在终端运行 python3 src/dashboard_server.py 后访问 http://127.0.0.1:8765 即可启用";
    $("live-main-body").innerHTML = '<div class="panel empty-state">请通过本地服务打开作战室以启用后台挂机监控</div>';
    return;
  }
  try {
    const data = await apiGet("/api/live");
    state.liveLast = data;
    hooks.syncCompatCoreFromLive?.(data, false);
    hooks.syncPlannerCharFromLive?.(data, false);
    renderLive(data);
  } catch (err) {
    $("live-status-label").textContent = "读取实时状态失败";
    $("live-status-meta").textContent = err.message;
  }
}

export function renderLive(data) {
  const dot = $("live-status-dot");
  const navDot = $("nav-live-dot");
  const isRun = data.status === "running_edu";
  const isIdle = data.status === "lobby" || data.status === "settlement";

  dot.className = "status-dot " + (isRun ? "running" : isIdle ? "lobby" : "");
  navDot.className = "live-indicator " + (isRun ? "online" : isIdle ? "idle" : "");

  $("live-status-label").textContent = data.status_label || "未知状态";
  $("live-status-meta").textContent = data.log_file
    ? `监听日志：${data.log_file} · 距上次写入 ${data.idle_sec}s · 更新于 ${data.timestamp}`
    : (data.error || "暂无日志");

  const pr = data.processes || {};
  const driverBadgeHtml = pr.driver_running
    ? '<span class="badge badge-blue">托管 运行中</span>'
    : "";
  $("live-proc-badges").innerHTML = `
    <span class="badge ${pr.game_running ? "badge-green" : ""}">游戏 ${pr.game_running ? "运行中" : "未开"}</span>
    ${driverBadgeHtml}
    <span class="badge ${pr.hud_running ? "badge-purple" : ""}">HUD ${pr.hud_running ? "开" : "关"}</span>
  `;

  const host = $("live-main-body");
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
        <div class="empty-state" style="padding:28px 16px">
          <div style="font-size:15px;font-weight:700;margin-bottom:6px">${esc(data.status_label || "大厅 / 准备开局")}</div>
          <div class="panel-sub">上一局已结束或尚未开局；在游戏里进入育成选人界面后，这里与配装器 / 相性沙盒会自动切到新角色。</div>
        </div>
      `;

    host.innerHTML = `
      <div class="live-grid">
        <section class="panel">${leftPanelHtml}</section>
        <div style="display:flex;flex-direction:column;gap:14px">
          <section class="panel">
            <h3 class="panel-title" style="margin-bottom:10px">军师此刻判断</h3>
            <div class="advice-callout">
              ${esc(e.next_action || "等待进入育成编队或开始新一局…")}
            </div>
            ${e.active_views && e.active_views.length ? `<div class="panel-sub" style="margin-top:8px">当前界面：${esc(e.active_views.join(" / "))}</div>` : ""}
          </section>
        </div>
      </div>

      <section class="panel" style="margin-top:14px">
        <div class="panel-head" style="margin-bottom:8px">
          <h3 class="panel-title">最新关键日志流</h3>
          <span class="panel-sub">最近 ${(data.recent_lines || []).length} 条</span>
        </div>
        <div class="log-console">${esc((data.recent_lines || []).join("\n") || "暂无新事件")}</div>
      </section>
    `;
    if (isPre) {
      $("btn-live-open-planner")?.addEventListener("click", () => {
        hooks.openPlannerForChar?.(e.main_char_id, { manual: false });
      });
      $("btn-live-open-compat")?.addEventListener("click", () => {
        hooks.openCompatForCore?.(e.main_char_id, true);
      });
    }
    return;
  }

  const psPct = e.ps_max > 0 ? Math.min(100, Math.round((e.ps / e.ps_max) * 100)) : 0;
  const psCls = e.ps <= 35 ? "low" : e.ps <= 65 ? "warn" : "";

  const statsHtml = (e.stats || []).map((st) => `
    <div class="stat-row">
      <div class="stat-row-top">
        <span class="stat-label">${esc(st.name)} <span class="badge">Lv.${st.level}</span></span>
        <span class="stat-num"><strong>${st.val}</strong> <span style="color:var(--text-dim)">/ ${st.cap}</span></span>
      </div>
      <div class="stat-track"><div class="stat-fill ${st.pct >= 96 ? "capped" : ""}" style="width:${st.pct}%"></div></div>
    </div>
  `).join("");

  const equipsHtml = (e.equips || []).length ? `
    <div class="equip-chip-row">
      ${e.equips.map((eq) => `
        <div class="equip-chip">
          ${equipIcoHtml(eq.icon, eq.name)}
          <span>${esc(eq.name)}</span>
          <span class="badge ${eq.is_max ? "badge-green" : eq.trammel >= 70 ? "badge-gold" : ""}">${eq.trammel}/100</span>
        </div>
      `).join("")}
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

  host.innerHTML = `
    <div class="live-grid">
      <section class="panel">
        <div class="run-hero">
          <div class="run-hero-left">
            ${avatarHtml(e.main_head, e.main_name, "avatar-lg")}
            <div>
              <div style="font-size:17px;font-weight:800">${esc(e.main_name)} <span class="badge badge-blue">${esc(e.main_pos || "?")}</span></div>
              <div class="panel-sub">第 ${e.week_no || "—"} 周 · ${esc(e.day_label)} · 回合 ${e.exp_round}/49 ${e.is_beach ? "· ★ 海滩集训" : ""}</div>
            </div>
          </div>
          <div style="text-align:right">
            <div class="run-hero-score num" style="font-size:26px">${e.rank ? e.rank.toLocaleString() : "—"}</div>
            <div class="panel-sub">当前预估分</div>
          </div>
        </div>

        <div style="margin-top:14px">
          <div style="display:flex;justify-content:space-between;font-size:13px">
            <span>当前体力</span>
            <strong class="num">${e.ps} / ${e.ps_max}</strong>
          </div>
          <div class="stamina-bar"><div class="stamina-fill ${psCls}" style="width:${psPct}%"></div></div>
        </div>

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

        <div style="margin-top:16px">
          <h3 class="sub-title" style="margin-bottom:10px">实时六维与设施等级</h3>
          <div class="stats-grid">${statsHtml}</div>
        </div>
      </section>

      <div style="display:flex;flex-direction:column;gap:14px">
        <section class="panel">
          <h3 class="panel-title" style="margin-bottom:10px">军师此刻判断</h3>
          <div class="advice-callout">
            ${esc(e.next_action || "等待下一回合状态更新…")}
          </div>
          ${e.active_views && e.active_views.length ? `<div class="panel-sub" style="margin-top:8px">当前界面：${esc(e.active_views.join(" / "))}</div>` : ""}
          ${trainTopHtml}
        </section>

        <section class="panel">
          <h3 class="panel-title" style="margin-bottom:4px">器材熟度进度</h3>
          ${equipsHtml}
        </section>
      </div>
    </div>

    <section class="panel" style="margin-top:14px">
      <div class="panel-head" style="margin-bottom:8px">
        <h3 class="panel-title">最新关键日志流</h3>
        <span class="panel-sub">最近 ${(data.recent_lines || []).length} 条</span>
      </div>
      <div class="log-console">${esc((data.recent_lines || []).join("\n") || "暂无新事件")}</div>
    </section>
  `;
}
