import { state, hooks } from "./state.js";
import {
  $,
  esc,
  avatarHtml,
  syncSlidingPill,
  hasSubstantialContent,
  setSoftLoading,
  swapContentSmoothly,
  setInlineReveal,
  bindImeSafeInput,
  renderErrorRetryHtml,
} from "./utils.js";
import { apiGet } from "./api.js";

let _battleTopbarSig = "";
let _selectBattleReqSeq = 0;
let _battleCharReqSeq = 0;

const FOLD_KEY = "lqsn_dash_battle_folds_v2";
const BATTLE_LIST_INIT = 12;
const BATTLE_LIST_STEP = 15;
const CHAR_VERSION_INIT = 3;

const MODE_LABELS = {
  arena: "竞技场",
  group_pvp: "小组杯赛 BO3",
  guild_war: "协会赛",
  holy_mountain: "圣山模拟战",
};

function modeLabel(mode) {
  return MODE_LABELS[mode] || "竞技场";
}

function loadFoldPrefs() {
  try {
    const raw = localStorage.getItem(FOLD_KEY);
    return raw ? JSON.parse(raw) : { timeline: false };
  } catch (_) {
    return { timeline: false };
  }
}

function saveFoldPref(key, open) {
  try {
    const prefs = loadFoldPrefs();
    prefs[key] = Boolean(open);
    localStorage.setItem(FOLD_KEY, JSON.stringify(prefs));
  } catch (_) {}
}

function pctStr(made, att) {
  if (!att) return "-";
  return `${Math.round((made / att) * 100)}%`;
}

function fmtSec(sec) {
  const s = Math.max(0, Number(sec || 0));
  const m = Math.floor(s / 60);
  const r = s % 60;
  return `${String(m).padStart(2, "0")}:${String(r).padStart(2, "0")}`;
}

function shortDate(str) {
  const s = String(str || "");
  return /^\d{4}-\d{2}-\d{2}/.test(s) ? s.slice(5) : s;
}

function suitBadgeHtml(suit) {
  const s = String(suit || "-");
  if (s === "彩") return `<span class="badge badge-note-rainbow">彩</span>`;
  if (s === "金") return `<span class="badge badge-gold">金</span>`;
  if (s === "紫") return `<span class="badge badge-purple">紫</span>`;
  return `<span class="badge">${esc(s)}</span>`;
}

function styleTagHtml(style) {
  if (style === "速") return `<span class="badge badge-blue">⚡速</span>`;
  if (style === "技") return `<span class="badge badge-green">✦技</span>`;
  if (style === "力") return `<span class="badge badge-red">✊力</span>`;
  if (style === "无属性") return `<span class="badge badge-muted">○无属性</span>`;
  return "";
}

export async function ensureBattlesReady(forceReload = false) {
  if (!state.online) {
    renderBattlesRoot();
    return;
  }
  if (!state.battlesData || forceReload) {
    try {
      const url = forceReload ? "/api/battles?sync=1" : "/api/battles";
      state.battlesData = await apiGet(url);
      if (forceReload) {
        state.battleDetailCache = {};
        state.battleCharCache = {};
      }
    } catch (err) {
      const root = $("battles-root");
      if (root) {
        root.innerHTML = renderErrorRetryHtml(`加载战报失败：${err.message}`, {
          retryAttr: 'data-retry-action="reload-battles"',
          label: "重试",
        });
        root.querySelector('[data-retry-action="reload-battles"]')?.addEventListener("click", () => {
          ensureBattlesReady(true);
        });
      }
      return;
    }
  }
  renderBattlesRoot();
}

export function renderBattlesRoot() {
  const root = $("battles-root");
  if (!root) return;

  if (!state.online && !state.battlesData) {
    root.innerHTML = `
      <section class="panel battle-coldstart">
        <h2 class="panel-title">离线静态模式暂不支持读取本地战报缓存</h2>
        <p class="panel-sub" style="margin-top:6px">通过桌面控制台或 <code>python3 src/dashboard_server.py</code> 启动本地作战室即可自动收录竞技场、小组杯赛 BO3、协会赛与圣山模拟战记录。</p>
      </section>
    `;
    return;
  }

  const data = state.battlesData;
  if (!data) {
    root.innerHTML = `<div class="panel empty-state">正在同步本地战报…</div>`;
    return;
  }

  const counts = data.counts || { all: 0, arena: 0, group_pvp: 0, guild_war: 0, holy_mountain: 0 };
  if (counts.all === 0) {
    root.innerHTML = renderColdStartGuide(data);
    $("btn-battle-cold-sync")?.addEventListener("click", async () => {
      await ensureBattlesReady(true);
    });
    return;
  }

  const modeBtns = [
    { key: "all", label: `全部 (${counts.all || 0})` },
    { key: "arena", label: `竞技场 (${counts.arena || 0})` },
    { key: "group_pvp", label: `小组杯赛 BO3 (${counts.group_pvp || 0})` },
  ];
  if ((counts.guild_war || 0) > 0) {
    modeBtns.push({ key: "guild_war", label: `协会赛 (${counts.guild_war})` });
  }
  modeBtns.push({ key: "holy_mountain", label: `圣山模拟战 (${counts.holy_mountain || 0})` });

  if (!modeBtns.some((b) => b.key === state.battlesMode)) {
    state.battlesMode = "all";
  }

  const nextTopbarSig = modeBtns.map((b) => `${b.key}:${b.label}`).join("|");
  const hasTopbarShell = Boolean(
    root.querySelector(".battle-topbar") && $("battle-mode-seg") && $("battle-view-seg") && $("battle-workspace")
  );

  const renderWorkspace = (animate = false) => {
    const ws = $("battle-workspace");
    if (!ws) return;
    const paint = () => {
      if (state.battlesView === "char") {
        renderBattleCharWorkspace();
      } else {
        renderSingleBattleWorkspace();
      }
    };
    if (animate) {
      swapContentSmoothly(ws, paint, { animateHeight: false, fade: true });
    } else {
      paint();
    }
  };

  if (hasTopbarShell && _battleTopbarSig === nextTopbarSig) {
    // 顶部模式/视角栏常驻原位更新，滑块顺滑滑动不被重建打断
    const modeSeg = $("battle-mode-seg");
    if (modeSeg) {
      modeSeg.querySelectorAll(".seg-btn").forEach((b) => {
        b.classList.toggle("active", b.dataset.bmode === state.battlesMode);
      });
      syncSlidingPill(modeSeg, ".seg-btn.active", { immediate: false });
    }
    const viewSeg = $("battle-view-seg");
    if (viewSeg) {
      viewSeg.querySelectorAll(".seg-btn").forEach((b) => {
        b.classList.toggle("active", b.dataset.bview === state.battlesView);
      });
      syncSlidingPill(viewSeg, ".seg-btn.active", { immediate: false });
    }
    renderWorkspace(true);
    return;
  }

  _battleTopbarSig = nextTopbarSig;

  root.innerHTML = `
    <section class="panel battle-topbar">
      <div class="battle-topbar-row">
        <div class="seg" id="battle-mode-seg">
          ${modeBtns.map((b) => `<button type="button" class="seg-btn ${state.battlesMode === b.key ? "active" : ""}" data-bmode="${b.key}">${esc(b.label)}</button>`).join("")}
        </div>
        <div class="seg" id="battle-view-seg">
          <button type="button" class="seg-btn ${state.battlesView === "single" ? "active" : ""}" data-bview="single">单场战报</button>
          <button type="button" class="seg-btn ${state.battlesView === "char" ? "active" : ""}" data-bview="char">角色实战验收</button>
        </div>
      </div>
    </section>

    <div id="battle-workspace"></div>
  `;

  $("battle-mode-seg")?.querySelectorAll(".seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const nextMode = btn.dataset.bmode || "all";
      if (nextMode === state.battlesMode) return;
      state.battlesMode = nextMode;
      state.battlesListLimit = BATTLE_LIST_INIT;
      if (state.battlesView === "char" && state.battlesMode === "holy_mountain") {
        state.battlesView = "single";
      }
      renderBattlesRoot();
    });
  });

  $("battle-view-seg")?.querySelectorAll(".seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const nextView = btn.dataset.bview || "single";
      if (nextView === state.battlesView) return;
      state.battlesView = nextView;
      renderBattlesRoot();
    });
  });

  requestAnimationFrame(() => {
    syncSlidingPill($("battle-mode-seg"), ".seg-btn.active", { immediate: true });
    syncSlidingPill($("battle-view-seg"), ".seg-btn.active", { immediate: true });
  });

  renderWorkspace(false);
}

function renderColdStartGuide(data) {
  return `
    <section class="panel battle-coldstart">
      <div class="panel-head">
        <div>
          <h2 class="panel-title">尚未收录本地战斗战报</h2>
          <p class="panel-sub">100% 外部只读监听客户端明文回放与日志，零注入零风险</p>
        </div>
        <button id="btn-battle-cold-sync" class="action-btn action-btn-sm" type="button">🔄 立即扫描收录</button>
      </div>
      <div class="battle-coldstart-grid">
        <div class="battle-guide-card">
          <div class="battle-guide-step">01 · 竞技场</div>
          <div class="battle-guide-desc">游戏内打完竞技场后，点开战报详情触发本地明文回放，回到作战室点击右上角 🔄 刷新即可自动收录双方天梯分、10 人数据与回合流。</div>
        </div>
        <div class="battle-guide-card">
          <div class="battle-guide-step">02 · 小组杯赛 BO3 / 协会赛</div>
          <div class="battle-guide-desc">小组杯赛与协会赛明文回放自动按 BO3 系列赛归组，自动识别我方主/客队视角；真正协会赛额外附带整百投射加成统计。</div>
        </div>
        <div class="battle-guide-card">
          <div class="battle-guide-step">03 · 圣山模拟战</div>
          <div class="battle-guide-desc">每次挑战无论是否跳过都会自动收录总分与排名；对想复盘节奏的关键测试局播完动画，即可自动解锁破盾与大招时间轴。</div>
        </div>
      </div>
      <div class="panel-sub" style="margin-top:12px">
        目录状态：回放目录 ${data.docs_detected ? "✅ 已定位" : "⚠️ 未定位"} · 日志目录 ${data.logs_detected ? "✅ 已定位" : "⚠️ 未定位"}
      </div>
    </section>
  `;
}

function getFilteredBattles() {
  const all = (state.battlesData && state.battlesData.battles) || [];
  const kw = (state.battlesSearch || "").trim().toLowerCase();
  const charId = Number(state.battlesCharFilter || 0);
  const onlyIssues = Boolean(state.battlesOnlyIssues);

  return all.filter((b) => {
    if (state.battlesMode !== "all" && b.mode !== state.battlesMode) return false;
    if (onlyIssues) {
      if (b.win !== false) return false;
    }
    if (charId > 0) {
      if (b.mode === "holy_mountain") return false;
      const inMine = (b.my_chars || []).some((c) => Number(c.char_id) === charId);
      if (!inMine) return false;
    }
    if (kw) {
      const hay = [
        b.opp_team_name,
        b.my_team_name,
        b.boss_name,
        b.boss_short,
        b.note,
        b.date_str,
        ...(b.my_chars || []).map((c) => c.name),
        ...(b.opp_chars || []).map((c) => c.name),
      ]
        .filter(Boolean)
        .join(" ")
        .toLowerCase();
      if (!hay.includes(kw)) return false;
    }
    return true;
  });
}

function renderSingleBattleWorkspace() {
  const ws = $("battle-workspace");
  if (!ws) return;
  const chars = (state.battlesData && state.battlesData.characters) || [];
  const list = getFilteredBattles();

  if (list.length && !list.some((b) => b.battle_id === state.selectedBattleId)) {
    state.selectedBattleId = list[0].battle_id;
  }

  ws.innerHTML = `
    <div class="battle-split">
      <aside class="panel battle-list-panel">
        <div class="battle-filter-bar">
          <input id="battle-search-input" class="ctrl-input" type="search" placeholder="搜索对手 / 角色 / 备注…" value="${esc(state.battlesSearch)}" />
          <div class="battle-filter-row">
            <select id="battle-char-select" class="ctrl-select">
              <option value="">全部主力</option>
              ${chars.map((c) => `<option value="${c.char_id}" ${Number(state.battlesCharFilter) === Number(c.char_id) ? "selected" : ""}>${esc(c.name)} (${c.count})</option>`).join("")}
            </select>
            <label class="battle-check">
              <input id="battle-issues-chk" type="checkbox" ${state.battlesOnlyIssues ? "checked" : ""} />
              <span>仅看落败</span>
            </label>
          </div>
        </div>
        <div class="battle-list-scroll" id="battle-list-items">
          ${renderBattleListCards(list)}
        </div>
      </aside>

      <div class="battle-detail-col" id="battle-detail-area">
        ${list.length ? `<div class="panel empty-state">正在加载战报详情…</div>` : `<div class="panel empty-state">当前筛选条件下暂无匹配战报</div>`}
      </div>
    </div>
  `;

  bindImeSafeInput($("battle-search-input"), (val) => {
    state.battlesSearch = val;
    state.battlesListLimit = BATTLE_LIST_INIT;
    refreshBattleListOnly();
  }, 160);
  $("battle-char-select")?.addEventListener("change", (e) => {
    state.battlesCharFilter = e.target.value;
    state.battlesListLimit = BATTLE_LIST_INIT;
    refreshBattleListOnly();
  });
  $("battle-issues-chk")?.addEventListener("change", (e) => {
    state.battlesOnlyIssues = e.target.checked;
    state.battlesListLimit = BATTLE_LIST_INIT;
    refreshBattleListOnly();
  });

  bindBattleListClicks();

  if (list.length && state.selectedBattleId) {
    selectBattle(state.selectedBattleId);
  }
}

function refreshBattleListOnly() {
  const list = getFilteredBattles();
  const host = $("battle-list-items");
  if (!host) return;
  if (list.length && !list.some((b) => b.battle_id === state.selectedBattleId)) {
    state.selectedBattleId = list[0].battle_id;
    selectBattle(state.selectedBattleId);
  } else if (!list.length) {
    const det = $("battle-detail-area");
    if (det) det.innerHTML = `<div class="panel empty-state">当前筛选条件下暂无匹配战报</div>`;
  }
  host.innerHTML = renderBattleListCards(list);
  bindBattleListClicks();
}

function bindBattleListClicks() {
  const host = $("battle-list-items");
  if (!host) return;
  host.querySelectorAll("[data-bid]").forEach((el) => {
    el.addEventListener("click", (e) => {
      e.stopPropagation();
      const bid = el.dataset.bid;
      if (bid) selectBattle(bid);
    });
  });
  $("btn-battle-load-more")?.addEventListener("click", () => {
    state.battlesListLimit = Math.max(BATTLE_LIST_INIT, Number(state.battlesListLimit || BATTLE_LIST_INIT)) + BATTLE_LIST_STEP;
    refreshBattleListOnly();
  });
  $("btn-battle-load-all")?.addEventListener("click", () => {
    state.battlesListLimit = 99999;
    refreshBattleListOnly();
  });
}

function buildBattleCardEntries(list) {
  const bo3Series = (state.battlesData && (state.battlesData.bo3_series || state.battlesData.guild_war_series)) || {};
  const renderedSeries = new Set();
  const entries = [];
  for (const b of list) {
    if ((b.mode === "group_pvp" || b.mode === "guild_war") && b.series_id && bo3Series[b.series_id]) {
      if (renderedSeries.has(b.series_id)) continue;
      renderedSeries.add(b.series_id);
      entries.push({ kind: "series", battle: b, series: bo3Series[b.series_id] });
    } else {
      entries.push({ kind: "single", battle: b });
    }
  }
  return entries;
}

function renderBattleListCards(list) {
  if (!list.length) {
    return `<div class="empty-state" style="padding:28px 12px">暂无匹配战报</div>`;
  }
  const entries = buildBattleCardEntries(list);
  let limit = Math.max(BATTLE_LIST_INIT, Number(state.battlesListLimit || BATTLE_LIST_INIT));
  // 若当前选中项来自反查跳转且落在折叠区间，自动扩到包含该条
  if (state.selectedBattleId && limit < entries.length) {
    const selIdx = entries.findIndex((ent) =>
      ent.kind === "series"
        ? ent.series.games.some((g) => g.battle_id === state.selectedBattleId)
        : ent.battle.battle_id === state.selectedBattleId
    );
    if (selIdx >= limit) {
      limit = selIdx + 1;
      state.battlesListLimit = limit;
    }
  }
  const visibleEntries = entries.slice(0, limit);
  const remaining = Math.max(0, entries.length - visibleEntries.length);
  const htmlParts = [];

  for (const ent of visibleEntries) {
    const b = ent.battle;
    const shortDt = shortDate(b.date_str);
    // 统一 3 行卡片骨架：顶部(结果/模式 + 核心数 + 日期) / 标题 / 底部紧凑辅助行
    if (ent.kind === "series") {
      const s = ent.series;
      const isSelectedSeries = s.games.some((g) => g.battle_id === state.selectedBattleId);
      const seriesBadge = s.series_win
        ? `<span class="badge badge-green">BO3 ${s.my_wins}:${s.opp_wins} 胜</span>`
        : `<span class="badge badge-red">BO3 ${s.my_wins}:${s.opp_wins}</span>`;
      const modeTag = b.mode === "guild_war" ? "协会赛" : "小组杯赛";
      htmlParts.push(`
        <div class="battle-card battle-card-series ${isSelectedSeries ? "active" : ""}" data-bid="${esc(s.games[0].battle_id)}">
          <div class="battle-card-top">
            ${seriesBadge}
            <span class="badge badge-purple">${modeTag}</span>
            <span class="battle-card-date num" title="${esc(b.date_str)}">${esc(shortDt)}</span>
          </div>
          <div class="battle-card-title">vs ${esc(b.opp_team_name || "对手球队")}</div>
          <div class="battle-card-foot">
            <div class="battle-avatar-strip">
              ${(b.my_chars || []).map((c) => avatarHtml(c.head, c.name, "avatar-xs")).join("")}
            </div>
            <div class="bo3-pill-row">
              ${s.games.map((g) => `
                <button type="button" class="bo3-game-pill ${g.battle_id === state.selectedBattleId ? "active" : ""} ${g.win ? "is-win" : "is-loss"}" data-bid="${esc(g.battle_id)}">
                  G${g.bo3_game} ${g.my_score}:${g.opp_score}
                </button>
              `).join("")}
            </div>
          </div>
        </div>
      `);
      continue;
    }

    const active = b.battle_id === state.selectedBattleId;

    if (b.mode === "holy_mountain") {
      const winBadge = b.win === true
        ? `<span class="badge badge-green">胜</span>`
        : b.win === false
          ? `<span class="badge badge-red">负</span>`
          : "";
      const pbBadge = b.playback_status === "full"
        ? `<span class="badge badge-green">完整</span>`
        : `<span class="badge badge-gold">跳过</span>`;
      const metaBits = [
        b.new_rank ? `#${b.new_rank}` : "",
        b.first_break_sec != null ? `💥${fmtSec(b.first_break_sec)}` : (b.break_count ? "💥已破盾" : ""),
      ].filter(Boolean).join(" · ");
      htmlParts.push(`
        <div class="battle-card ${active ? "active" : ""}" data-bid="${esc(b.battle_id)}">
          <div class="battle-card-top">
            <span class="badge badge-orange">圣山 · ${esc(b.level_label || "")}</span>
            <strong class="battle-card-score num">${Number(b.total_point || 0).toLocaleString()}</strong>
            <span class="battle-card-date num" title="${esc(b.date_str)}">${esc(shortDt)}</span>
          </div>
          <div class="battle-card-title">vs ${esc(b.boss_name)}</div>
          <div class="battle-card-foot">
            <div class="battle-hm-foot-left">
              ${avatarHtml(b.boss_head, b.boss_short, "avatar-xs")}
              ${winBadge}
              ${pbBadge}
              ${b.new_mark ? `<span class="badge badge-champ">NEW</span>` : ""}
              ${metaBits ? `<span class="battle-card-sub num">${esc(metaBits)}</span>` : ""}
            </div>
            ${b.note ? `<span class="battle-note-chip">🏷 ${esc(b.note)}</span>` : ""}
          </div>
        </div>
      `);
      continue;
    }

    // 竞技场 / 单场 PVP 卡片（统一 3 行骨架）
    const rdiff = Number(b.rank_diff || 0);
    const rdiffStr = `${rdiff >= 0 ? "+" : ""}${rdiff}`;
    const hasPvpScore = b.my_pvp_score != null && b.opp_pvp_score != null;
    const subMetric = hasPvpScore
      ? `天梯 ${b.my_pvp_score} vs ${b.opp_pvp_score}`
      : `战力 ${rdiffStr}`;
    htmlParts.push(`
      <div class="battle-card ${active ? "active" : ""}" data-bid="${esc(b.battle_id)}">
        <div class="battle-card-top">
          <span class="badge ${b.win ? "badge-green" : "badge-red"}">${b.win ? "胜" : "负"} ${b.my_score}:${b.opp_score}</span>
          <span class="battle-card-sub num">${esc(subMetric)}</span>
          <span class="battle-card-date num" title="${esc(b.date_str)}">${esc(shortDt)}</span>
        </div>
        <div class="battle-card-title">vs ${esc(b.opp_team_name || "对手球队")}</div>
        <div class="battle-card-foot">
          <div class="battle-avatar-strip">
            ${(b.my_chars || []).map((c) => avatarHtml(c.head, c.name, "avatar-xs")).join("")}
          </div>
        </div>
      </div>
    `);
  }

  if (remaining > 0) {
    const nextStep = Math.min(BATTLE_LIST_STEP, remaining);
    htmlParts.push(`
      <div class="battle-list-more">
        <span class="panel-sub">已显示最近 ${visibleEntries.length} / 共 ${entries.length} 条</span>
        <div class="battle-list-more-actions">
          <button type="button" class="action-btn action-btn-sm" id="btn-battle-load-more">更早记录 (+${nextStep})</button>
          ${remaining > BATTLE_LIST_STEP ? `<button type="button" class="battle-link-btn" id="btn-battle-load-all">全部</button>` : ""}
        </div>
      </div>
    `);
  } else if (entries.length > BATTLE_LIST_INIT) {
    htmlParts.push(`<div class="battle-list-end panel-sub">已全部显示（共 ${entries.length} 条）</div>`);
  }

  return htmlParts.join("");
}

export async function selectBattle(battleId) {
  state.selectedBattleId = battleId;
  // 更新左侧选中高亮
  $("battle-list-items")?.querySelectorAll(".battle-card, .bo3-game-pill").forEach((el) => {
    const isMe = el.dataset.bid === battleId;
    if (el.classList.contains("bo3-game-pill")) {
      el.classList.toggle("active", isMe);
    } else if (el.classList.contains("battle-card-series")) {
      const hasActive = Boolean(el.querySelector(`.bo3-game-pill[data-bid="${CSS.escape(battleId)}"]`));
      el.classList.toggle("active", hasActive);
    } else {
      el.classList.toggle("active", isMe);
    }
  });

  const reqSeq = ++_selectBattleReqSeq;
  const detHost = $("battle-detail-area");
  if (!detHost) return;

  let detail = state.battleDetailCache[battleId];
  if (!detail) {
    if (hasSubstantialContent(detHost)) {
      setSoftLoading(detHost, true);
    } else {
      detHost.innerHTML = `<div class="panel empty-state">正在读取战报明细…</div>`;
    }
    try {
      detail = await apiGet(`/api/battle/${encodeURIComponent(battleId)}`);
      if (reqSeq !== _selectBattleReqSeq) return;
      state.battleDetailCache[battleId] = detail;
    } catch (err) {
      if (reqSeq !== _selectBattleReqSeq) return;
      setSoftLoading(detHost, false);
      detHost.innerHTML = renderErrorRetryHtml(`加载战报明细失败：${err.message}`, {
        retryAttr: 'data-retry-action="reload-battle-detail"',
        label: "重试",
      });
      detHost.querySelector('[data-retry-action="reload-battle-detail"]')?.addEventListener("click", () => {
        selectBattle(battleId);
      });
      return;
    }
  }

  swapContentSmoothly(detHost, () => {
    if (detail.mode === "holy_mountain") {
      renderHolyMountainDetail(detHost, detail);
    } else {
      renderPvpDetail(detHost, detail);
    }
  }, { animateHeight: false, fade: true });
}

// ============================================================================
// 竞技场 / 小组杯赛 BO3 / 协会赛三层战报详情
// ============================================================================

function renderPvpDetail(host, d) {
  const isBo3Mode = d.mode === "group_pvp" || d.mode === "guild_war";
  const mt = d.my_totals || {};
  const ot = d.opp_totals || {};
  const folds = loadFoldPrefs();

  // BO3 系列赛顶部快切
  let seriesHtml = "";
  if (isBo3Mode && d.series_info && Array.isArray(d.series_info.games) && d.series_info.games.length > 1) {
    const sLabel = d.mode === "guild_war" ? "协会赛 BO3" : "小组杯赛 BO3";
    seriesHtml = `
      <div class="bo3-detail-bar">
        <span class="badge badge-purple">${sLabel} · ${d.series_info.my_wins}:${d.series_info.opp_wins}</span>
        ${d.series_info.games.map((g) => `
          <button type="button" class="bo3-game-pill ${g.battle_id === d.battle_id ? "active" : ""} ${g.win ? "is-win" : "is-loss"}" data-switch-bid="${esc(g.battle_id)}">
            第 ${g.bo3_game} 局 · ${g.my_score}:${g.opp_score} (${g.win ? "胜" : "负"})
          </button>
        `).join("")}
      </div>
    `;
  }

  // 6 项团队剪刀差对称对比条（纯客观事实）
  const teamBars = [
    { label: "投篮命中", my: mt.FG || 0, opp: ot.FG || 0, myTxt: `${mt.FG || 0}/${mt.FGA || 0} (${pctStr(mt.FG, mt.FGA)})`, oppTxt: `${ot.FG || 0}/${ot.FGA || 0} (${pctStr(ot.FG, ot.FGA)})` },
    { label: "三分命中", my: mt.TPM || 0, opp: ot.TPM || 0, myTxt: `${mt.TPM || 0}/${mt.TPA || 0}`, oppTxt: `${ot.TPM || 0}/${ot.TPA || 0}` },
    { label: "篮板 (前板)", my: mt.REB || 0, opp: ot.REB || 0, myTxt: `${mt.REB || 0} (前${mt.ORB || 0})`, oppTxt: `${ot.REB || 0} (前${ot.ORB || 0})` },
    { label: "团队助攻", my: mt.AST || 0, opp: ot.AST || 0, myTxt: `${mt.AST || 0}`, oppTxt: `${ot.AST || 0}` },
    { label: "抢断 + 盖帽", my: (mt.STL || 0) + (mt.BLK || 0), opp: (ot.STL || 0) + (ot.BLK || 0), myTxt: `${mt.STL || 0}断 ${mt.BLK || 0}帽`, oppTxt: `${ot.STL || 0}断 ${ot.BLK || 0}帽` },
    { label: "失误", my: mt.TOV || 0, opp: ot.TOV || 0, myTxt: `${mt.TOV || 0}`, oppTxt: `${ot.TOV || 0}`, invert: true },
  ];

  const barsHtml = teamBars.map((row) => {
    const sum = Math.max(1, row.my + row.opp);
    const myW = Math.round((row.my / sum) * 100);
    const oppW = 100 - myW;
    const myBetter = row.invert ? row.my < row.opp : row.my > row.opp;
    const oppBetter = row.invert ? row.opp < row.my : row.opp > row.my;
    return `
      <div class="sym-bar-row">
        <div class="sym-bar-meta">
          <span class="num ${myBetter ? "sym-win" : ""}">${esc(row.myTxt)}</span>
          <span class="sym-bar-label">${esc(row.label)}</span>
          <span class="num ${oppBetter ? "sym-loss" : ""}">${esc(row.oppTxt)}</span>
        </div>
        <div class="sym-bar-track">
          <div class="sym-bar-my" style="width:${myW}%"></div>
          <div class="sym-bar-opp" style="width:${oppW}%"></div>
        </div>
      </div>
    `;
  }).join("");

  const hasPvpScore = d.my_pvp_score != null && d.opp_pvp_score != null;
  const pvpScoreText = hasPvpScore
    ? ` · 天梯 ${d.my_pvp_score} vs ${d.opp_pvp_score} (${d.pvp_score_diff >= 0 ? "+" : ""}${d.pvp_score_diff})`
    : "";

  host.innerHTML = `
    <div class="battle-detail-stack">
      <!-- 第 1 层：战局抬头 + 6 项团队客观对比 -->
      <section class="panel">
        ${seriesHtml}
        <div class="battle-hero-row">
          <div class="battle-hero-side">
            <span class="badge ${d.win ? "badge-green" : "badge-red"} battle-verdict-badge">${d.win ? "VICTORY · 胜" : "DEFEAT · 负"}</span>
            <div>
              <div class="battle-hero-teams">
                <span>${esc(d.my_team_name)}</span>
                <span class="battle-hero-score num"><strong>${d.my_score}</strong> : ${d.opp_score}</span>
                <span>${esc(d.opp_team_name)}</span>
              </div>
              <div class="panel-sub">
                ${esc(modeLabel(d.mode))} · ${esc(d.date_str)} · 战力 ${Number(d.my_team_rank || 0).toLocaleString()} vs ${Number(d.opp_team_rank || 0).toLocaleString()}
                (${d.rank_diff >= 0 ? "+" : ""}${d.rank_diff})${esc(pvpScoreText)}
              </div>
            </div>
          </div>
        </div>

        <div class="sym-bars-grid">${barsHtml}</div>
      </section>

      <!-- 第 2 层：5v5 客观数据工作台 -->
      <section class="panel">
        <div class="panel-head" style="margin-bottom:12px">
          <div class="seg" id="battle-subtab-seg">
            <button type="button" class="seg-btn ${state.battleSubTab === "box" ? "active" : ""}" data-bsub="box">赛场数据 BoxScore</button>
            <button type="button" class="seg-btn ${state.battleSubTab === "build" ? "active" : ""}" data-bsub="build">对位配卡 Build</button>
            <button type="button" class="seg-btn ${state.battleSubTab === "triggers" ? "active" : ""}" data-bsub="triggers">技能实际触发</button>
          </div>
          <div class="hc-reveal-inline hc-reveal-right${state.battleSubTab === "box" ? " is-open" : ""}" id="battle-matchup-seg-wrap" aria-hidden="${state.battleSubTab === "box" ? "false" : "true"}">
            <div class="hc-reveal-inline-inner">
              <div class="seg" id="battle-matchup-seg">
                <button type="button" class="seg-btn ${state.battleMatchupMode === "teams" ? "active" : ""}" data-bmm="teams">分队表</button>
                <button type="button" class="seg-btn ${state.battleMatchupMode === "pairs" ? "active" : ""}" data-bmm="pairs">1v1 同位对位</button>
              </div>
            </div>
          </div>
        </div>
        <div id="battle-workbench-body">${renderWorkbenchBody(d)}</div>
      </section>

      <!-- 第 2.5 层：战术节奏轴（大招时间 + 精力/能量流向） -->
      ${renderTacticalAxisPanel(d)}

      <!-- 第 3 层：局势走势 & 关键回合流（折叠记忆） -->
      <details class="panel battle-fold-panel" id="battle-timeline-fold" ${folds.timeline ? "open" : ""}>
        <summary class="battle-fold-summary">
          <span>📈 比分差 / 士气走势与回合战报流（共 ${(d.rounds || []).length} 回合）</span>
        </summary>
        <div class="battle-fold-body">
          ${renderScoreMoraleSvg(d.timeline_points || [])}
          <div class="battle-rounds-head">
            <h4 class="sub-title">回合战报流</h4>
            <div class="seg" id="battle-rounds-seg">
              <button type="button" class="seg-btn ${state.battleRoundsOnlyKey ? "active" : ""}" data-rkey="1">关键回合</button>
              <button type="button" class="seg-btn ${!state.battleRoundsOnlyKey ? "active" : ""}" data-rkey="0">全部回合</button>
            </div>
          </div>
          <div id="battle-rounds-list">${renderRoundsFlow(d.rounds || [])}</div>
        </div>
      </details>
    </div>
  `;

  host.querySelectorAll("[data-switch-bid]").forEach((btn) => {
    btn.addEventListener("click", () => selectBattle(btn.dataset.switchBid));
  });

  const bindInspectCharBtns = (scope) => {
    scope.querySelectorAll("[data-inspect-char]").forEach((btn) => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        const cid = Number(btn.dataset.inspectChar || 0);
        if (cid > 0) {
          state.battleCharId = cid;
          state.battlesView = "char";
          renderBattlesRoot();
        }
      });
    });
  };
  bindInspectCharBtns(host);

  const refreshWorkbench = () => {
    const wb = $("battle-workbench-body");
    if (!wb) return;
    swapContentSmoothly(wb, () => {
      wb.innerHTML = renderWorkbenchBody(d);
      bindInspectCharBtns(wb);
    });
  };

  $("battle-subtab-seg")?.querySelectorAll(".seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const nextSub = btn.dataset.bsub || "box";
      if (nextSub === state.battleSubTab) return;
      state.battleSubTab = nextSub;
      const seg = $("battle-subtab-seg");
      seg.querySelectorAll(".seg-btn").forEach((x) => x.classList.toggle("active", x === btn));
      syncSlidingPill(seg);
      const matchupWrap = $("battle-matchup-seg-wrap");
      const matchupSeg = $("battle-matchup-seg");
      const wasOpen = Boolean(matchupWrap && matchupWrap.classList.contains("is-open"));
      setInlineReveal(matchupWrap, nextSub === "box", {
        onOpen: () => {
          if (matchupSeg && (!wasOpen || !matchupSeg.querySelector(":scope > .slide-indicator.is-ready"))) {
            syncSlidingPill(matchupSeg, ".seg-btn.active", { immediate: true });
          }
        },
      });
      refreshWorkbench();
    });
  });

  $("battle-matchup-seg")?.querySelectorAll(".seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const nextMm = btn.dataset.bmm || "teams";
      if (nextMm === state.battleMatchupMode) return;
      state.battleMatchupMode = nextMm;
      const seg = $("battle-matchup-seg");
      seg.querySelectorAll(".seg-btn").forEach((x) => x.classList.toggle("active", x === btn));
      syncSlidingPill(seg);
      refreshWorkbench();
    });
  });

  $("battle-rounds-seg")?.querySelectorAll(".seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const nextOnlyKey = btn.dataset.rkey === "1";
      if (nextOnlyKey === state.battleRoundsOnlyKey) return;
      state.battleRoundsOnlyKey = nextOnlyKey;
      const seg = $("battle-rounds-seg");
      seg.querySelectorAll(".seg-btn").forEach((x) => x.classList.toggle("active", x === btn));
      syncSlidingPill(seg);
      const rl = $("battle-rounds-list");
      if (rl) {
        swapContentSmoothly(rl, () => {
          rl.innerHTML = renderRoundsFlow(d.rounds || []);
        });
      }
    });
  });

  const refreshTacticalAxis = () => {
    const body = $("battle-axis-body");
    if (body) {
      swapContentSmoothly(body, () => {
        body.innerHTML = renderTacticalAxisBody(d);
      });
    }
  };

  $("battle-axis-filter-seg")?.querySelectorAll(".seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const nextAf = btn.dataset.af || "all";
      if (nextAf === state.battleAxisFilter) return;
      state.battleAxisFilter = nextAf;
      const seg = $("battle-axis-filter-seg");
      seg.querySelectorAll(".seg-btn").forEach((x) => x.classList.toggle("active", x === btn));
      syncSlidingPill(seg);
      refreshTacticalAxis();
    });
  });

  $("battle-axis-side-seg")?.querySelectorAll(".seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const nextAs = btn.dataset.as || "both";
      if (nextAs === state.battleAxisSide) return;
      state.battleAxisSide = nextAs;
      const seg = $("battle-axis-side-seg");
      seg.querySelectorAll(".seg-btn").forEach((x) => x.classList.toggle("active", x === btn));
      syncSlidingPill(seg);
      refreshTacticalAxis();
    });
  });

  $("battle-timeline-fold")?.addEventListener("toggle", (e) => {
    saveFoldPref("timeline", e.target.open);
  });

  setInlineReveal($("battle-matchup-seg-wrap"), state.battleSubTab === "box", { immediate: true });
  requestAnimationFrame(() => {
    syncSlidingPill($("battle-subtab-seg"), ".seg-btn.active", { immediate: true });
    if (state.battleSubTab === "box") {
      syncSlidingPill($("battle-matchup-seg"), ".seg-btn.active", { immediate: true });
    }
    syncSlidingPill($("battle-rounds-seg"), ".seg-btn.active", { immediate: true });
    syncSlidingPill($("battle-axis-filter-seg"), ".seg-btn.active", { immediate: true });
    syncSlidingPill($("battle-axis-side-seg"), ".seg-btn.active", { immediate: true });
  });
}

function renderWorkbenchBody(d) {
  const myP = d.my_players || [];
  const oppP = d.opp_players || [];
  const isGw = d.mode === "guild_war";

  if (state.battleSubTab === "build") {
    const renderBuildTable = (title, plist, isMine) => `
      <div class="sub-head" style="margin-top:${isMine ? "0" : "14px"}">
        <span class="sub-title">${esc(title)}</span>
      </div>
      <div class="table-wrap">
        <table class="data-table battle-table">
          <thead>
            <tr>
              <th>位</th><th>球员</th><th>总评</th><th>适性</th>
              <th>投射</th><th>弹跳</th><th>防守</th><th>体能</th><th>运控</th><th>意识</th>
              <th>技能拆口</th>
              ${isGw ? "<th>投射加成</th>" : ""}
            </tr>
          </thead>
          <tbody>
            ${plist.map((p) => {
              const s6 = p.stats_6d || {};
              const gw = p.guild_war_bonus || {};
              const sk = p.skills || {};
              const skTitle = [
                ...(sk.action_names || []).map((n) => `行为: ${n}`),
                ...(sk.passive_names || []).map((n) => `被动: ${n}`),
              ].join("\n");
              return `
                <tr>
                  <td><span class="badge">${esc(p.pos)}</span></td>
                  <td>
                    <div class="b-player-cell">
                      ${avatarHtml(p.head, p.name, "avatar-xs")}
                      <strong>${esc(p.name)}</strong>
                      ${p.star_level ? `<span class="b-star">${p.star_level}★</span>` : ""}
                    </div>
                  </td>
                  <td class="num"><strong>${Number(p.rank || 0).toLocaleString()}</strong></td>
                  <td>${suitBadgeHtml(p.suit)}</td>
                  <td class="num">${s6["101"] || 0}</td>
                  <td class="num">${s6["102"] || 0}</td>
                  <td class="num">${s6["103"] || 0}</td>
                  <td class="num">${s6["104"] || 0}</td>
                  <td class="num">${s6["105"] || 0}</td>
                  <td class="num">${s6["106"] || 0}</td>
                  <td title="${esc(skTitle)}"><span class="badge">${esc(sk.summary_text || "-")}</span></td>
                  ${isGw ? `<td class="num">${gw.bonus_pct ? `+${gw.bonus_pct}%` : "-"}</td>` : ""}
                </tr>
              `;
            }).join("")}
          </tbody>
        </table>
      </div>
    `;
    return renderBuildTable("🟦 我方 5 人配卡面板", myP, true) + renderBuildTable("🟥 敌方 5 人配卡面板（偷师参考）", oppP, false);
  }

  if (state.battleSubTab === "triggers") {
    const renderTrigGroup = (title, plist, isMine) => `
      <div class="sub-head" style="margin-top:${isMine ? "0" : "14px"}">
        <span class="sub-title">${esc(title)}</span>
      </div>
      <div class="trigger-cards-grid">
        ${plist.map((p) => {
          const topT = (p.top_triggers || []).map((t) => `
            <span class="badge ${t.cat === "ult" ? "badge-purple" : t.cat === "action" ? "badge-blue" : ""}">${esc(t.name)} ×${t.count}</span>
          `).join("") || `<span class="panel-sub">无显著触发记录</span>`;
          const zeroT = (p.zero_triggers || []).map((z) => `
            <span class="trigger-zero-chip">${esc(z.name)}</span>
          `).join("");
          const failT = (p.ult_fails || []).map((f) => `
            <span class="badge badge-muted">未开大:${esc(f.reason)}×${f.count}</span>
          `).join("");
          return `
            <div class="trigger-card">
              <div class="trigger-card-head">
                <div class="b-player-cell">
                  <span class="badge">${esc(p.pos)}</span>
                  ${avatarHtml(p.head, p.name, "avatar-xs")}
                  <strong>${esc(p.name)}</strong>
                </div>
                <div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap">
                  <span class="badge ${p.ult_triggers > 0 ? "badge-green" : "badge-muted"}">大招 ×${p.ult_triggers || 0}</span>
                  ${failT}
                </div>
              </div>
              <div class="trigger-chip-row">${topT}</div>
              ${zeroT ? `<div class="trigger-zero-row"><span class="trigger-zero-label">携带 0 触发：</span>${zeroT}</div>` : ""}
            </div>
          `;
        }).join("")}
      </div>
    `;
    return renderTrigGroup("🟦 我方技能实际触发", myP, true) + renderTrigGroup("🟥 敌方技能实际触发", oppP, false);
  }

  // 默认：BoxScore
  if (state.battleMatchupMode === "pairs") {
    return `
      <div class="matchup-pairs-list">
        ${myP.map((mp, idx) => {
          const op = oppP[idx] || { name: "?", pos: mp.pos, box: {} };
          const mb = mp.box || {};
          const ob = op.box || {};
          const ptsDiff = (mb.PTS || 0) - (ob.PTS || 0);
          return `
            <div class="matchup-pair-card">
              <div class="matchup-side is-mine">
                <div class="b-player-cell">
                  ${avatarHtml(mp.head, mp.name, "avatar-sm")}
                  <div>
                    <strong>${esc(mp.name)}</strong> ${mp.is_mvp ? `<span class="badge badge-champ">MVP</span>` : ""}
                    <div class="panel-sub">${mb.FG}/${mb.FGA}投 · ${mb.TPM}/${mb.TPA}三 · ${mb.REB}板(前${mb.ORB}) · ${mb.AST}助 · ${mb.STL}断${mb.BLK}帽 · ${mb.TOV}失</div>
                  </div>
                </div>
                <div class="matchup-pts num">${mb.PTS}分</div>
              </div>
              <div class="matchup-mid">
                <span class="badge badge-blue">${esc(mp.pos)}</span>
                <span class="num ${ptsDiff > 0 ? "sym-win" : ptsDiff < 0 ? "sym-loss" : ""}">${ptsDiff >= 0 ? "+" : ""}${ptsDiff}</span>
              </div>
              <div class="matchup-side is-opp">
                <div class="matchup-pts num">${ob.PTS || 0}分</div>
                <div class="b-player-cell" style="justify-content:flex-end;text-align:right">
                  <div>
                    <strong>${esc(op.name)}</strong> ${op.is_mvp ? `<span class="badge badge-champ">MVP</span>` : ""}
                    <div class="panel-sub">${ob.FG || 0}/${ob.FGA || 0}投 · ${ob.TPM || 0}/${ob.TPA || 0}三 · ${ob.REB || 0}板(前${ob.ORB || 0}) · ${ob.AST || 0}助 · ${ob.STL || 0}断${ob.BLK || 0}帽 · ${ob.TOV || 0}失</div>
                  </div>
                  ${avatarHtml(op.head, op.name, "avatar-sm")}
                </div>
              </div>
            </div>
          `;
        }).join("")}
      </div>
    `;
  }

  const renderBoxTable = (title, plist, isMine) => `
    <div class="sub-head" style="margin-top:${isMine ? "0" : "14px"}">
      <span class="sub-title">${esc(title)}</span>
    </div>
    <div class="table-wrap">
      <table class="data-table battle-table">
        <thead>
          <tr>
            <th>位</th><th>球员</th><th>得分</th><th>投篮</th><th>三分</th>
            <th>突/背</th><th>板(前)</th><th>助</th><th>断/帽</th><th>失误</th>
            <th>三色卡(速/力/技)</th><th>大招</th>
          </tr>
        </thead>
        <tbody>
          ${plist.map((p) => {
            const b = p.box || {};
            return `
              <tr>
                <td><span class="badge">${esc(p.pos)}</span></td>
                <td>
                  <div class="b-player-cell">
                    ${avatarHtml(p.head, p.name, "avatar-xs")}
                    ${isMine ? `<button type="button" class="b-char-link" data-inspect-char="${p.char_id}" title="查看 ${esc(p.name)} 跨场实战验收与多成卡对比"><strong>${esc(p.name)}</strong></button>` : `<strong>${esc(p.name)}</strong>`}
                    ${p.is_mvp ? `<span class="badge badge-champ">MVP</span>` : ""}
                  </div>
                </td>
                <td class="num"><strong>${b.PTS || 0}</strong></td>
                <td class="num">${b.FG || 0}/${b.FGA || 0}</td>
                <td class="num">${b.TPM || 0}/${b.TPA || 0}</td>
                <td class="num">${b.TPCG || 0}/${b.TP || 0} · ${b.BDCG || 0}/${b.BD || 0}</td>
                <td class="num">${b.REB || 0}${b.ORB ? `(${b.ORB})` : ""}</td>
                <td class="num">${b.AST || 0}</td>
                <td class="num">${b.STL || 0}/${b.BLK || 0}</td>
                <td class="num">${b.TOV || 0}</td>
                <td class="num"><span class="card-tri">${b.SKC || 0}/${b.LKC || 0}/${b.JKC || 0}</span></td>
                <td class="num"><span class="badge ${p.ult_triggers ? "badge-purple" : ""}">×${p.ult_triggers || 0}</span></td>
              </tr>
            `;
          }).join("")}
        </tbody>
      </table>
    </div>
  `;
  return renderBoxTable("🟦 我方赛场统计", myP, true) + renderBoxTable("🟥 敌方赛场统计", oppP, false);
}

function renderTacticalAxisPanel(d) {
  const axis = d.tactical_axis || [];
  const ts = d.tactical_summary || {};
  if (!axis.length) return "";
  return `
    <section class="panel battle-axis-panel">
      <div class="panel-head battle-axis-head">
        <div>
          <h3 class="panel-title">⏱ 战术节奏轴</h3>
          <p class="panel-sub">大招释放时间（我方 ${ts.my_ult_count || 0} · 敌方 ${ts.opp_ult_count || 0}）与精力 / 能量实际流向</p>
        </div>
        <div class="battle-axis-controls">
          <div class="seg" id="battle-axis-filter-seg">
            <button type="button" class="seg-btn ${state.battleAxisFilter === "all" ? "active" : ""}" data-af="all">全部</button>
            <button type="button" class="seg-btn ${state.battleAxisFilter === "ult" ? "active" : ""}" data-af="ult">仅大招</button>
            <button type="button" class="seg-btn ${state.battleAxisFilter === "resource" ? "active" : ""}" data-af="resource">精力与能量</button>
          </div>
          <div class="seg" id="battle-axis-side-seg">
            <button type="button" class="seg-btn ${state.battleAxisSide === "both" ? "active" : ""}" data-as="both">双方</button>
            <button type="button" class="seg-btn ${state.battleAxisSide === "mine" ? "active" : ""}" data-as="mine">仅我方</button>
            <button type="button" class="seg-btn ${state.battleAxisSide === "opp" ? "active" : ""}" data-as="opp">仅敌方</button>
          </div>
        </div>
      </div>
      <div id="battle-axis-body">${renderTacticalAxisBody(d)}</div>
    </section>
  `;
}

function renderTacticalAxisBody(d) {
  const axis = d.tactical_axis || [];
  const ts = d.tactical_summary || {};
  const totalSec = Math.max(180, Number(ts.total_duration_sec || 180));
  const fType = state.battleAxisFilter || "all";
  const fSide = state.battleAxisSide || "both";

  const sideMatch = (ev) => {
    if (fSide === "mine") return Boolean(ev.is_mine);
    if (fSide === "opp") return !ev.is_mine;
    return true;
  };

  // 节奏轴按泳道末位追踪的贪心非碰撞分配（动态 1～4 泳道，按名字宽度留足间距，避免重叠与截字）
  const shortDotName = (raw) => {
    const s = String(raw || "?").trim();
    return s.length <= 4 ? s : `${s.slice(0, 3)}…`;
  };
  const estimateDotWidthPct = (label) => {
    let w = 0;
    for (const ch of String(label || "")) {
      w += ch.charCodeAt(0) > 127 ? 1.0 : 0.6;
    }
    return Math.max(9.5, Math.min(18, 4.8 + w * 2.15));
  };
  const assignTimelineTiers = (items, getSec, getLabel) => {
    const MAX_LANES = 4;
    const entries = items.map((ev, idx) => {
      const label = getLabel(ev);
      const widthPct = estimateDotWidthPct(label);
      const rawPct = (Number(getSec(ev) || 0) / totalSec) * 100;
      const pct = Math.min(96.0, Math.max(4.0, rawPct));
      return { ev, idx, label, widthPct, pct, tier: 0 };
    });
    const sorted = entries.slice().sort((a, b) => a.pct - b.pct || a.idx - b.idx);
    const laneEnds = [];
    for (const item of sorted) {
      const left = item.pct - item.widthPct / 2;
      const right = item.pct + item.widthPct / 2;
      let chosen = -1;
      for (let t = 0; t < laneEnds.length; t++) {
        if (left >= laneEnds[t]) {
          chosen = t;
          break;
        }
      }
      if (chosen < 0) {
        if (laneEnds.length < MAX_LANES) {
          chosen = laneEnds.length;
          laneEnds.push(right);
        } else {
          // 超过 4 层极端扎堆时选最早结束泳道，最小化重叠
          let minEnd = laneEnds[0];
          chosen = 0;
          for (let t = 1; t < laneEnds.length; t++) {
            if (laneEnds[t] < minEnd) {
              minEnd = laneEnds[t];
              chosen = t;
            }
          }
          laneEnds[chosen] = Math.max(laneEnds[chosen], right);
        }
      } else {
        laneEnds[chosen] = right;
      }
      item.tier = chosen;
    }
    return { entries, tierCount: Math.max(1, Math.min(MAX_LANES, laneEnds.length || 1)) };
  };

  // 1. 横向双轨大招节奏轨道（展示大招释放时间分布）
  const ultEvents = axis.filter((ev) => ev.type === "ult" && sideMatch(ev));
  const myUlts = ultEvents.filter((ev) => ev.is_mine);
  const oppUlts = ultEvents.filter((ev) => !ev.is_mine);

  const renderTrackDots = (items, isMine) => {
    const { entries, tierCount } = assignTimelineTiers(
      items,
      (ev) => ev.sort_sec,
      (ev) => shortDotName(ev.actor_name)
    );
    const html = entries.map(({ ev, label, pct, tier }) => {
      const effHint = (ev.effects || [])
        .map((e) => `${e.target_name} ${e.kind === "stamina" ? "精力" : "能量"}+${e.delta}(${e.before}→${e.after}${e.hit_cap ? " MAX" : ""})`)
        .join(" / ");
      const tip = `${ev.clock} R${ev.round} ${ev.actor_name}「${ev.skill_name}」${effHint ? " → " + effHint : ""}`;
      return `
        <span class="taxis-dot ${isMine ? "is-mine" : "is-opp"} tier-${tier} ${(ev.effects || []).length ? "has-eff" : ""}" style="left:${pct.toFixed(1)}%" title="${esc(tip)}">
          <span class="taxis-dot-label">${esc(label)}</span>
        </span>
      `;
    }).join("");
    return { html, tierCount };
  };

  const myTrack = fSide !== "opp" ? renderTrackDots(myUlts, true) : null;
  const oppTrack = fSide !== "mine" ? renderTrackDots(oppUlts, false) : null;
  const ticks = [0, 60, 120, 180];
  const hasOt = totalSec > 180.5;
  const trackHtml = `
    <div class="taxis-track-box">
      ${myTrack ? `
        <div class="taxis-lane">
          <span class="taxis-lane-tag is-mine">我方大招</span>
          <div class="taxis-lane-rail lanes-${myTrack.tierCount}">${myTrack.html}</div>
        </div>
      ` : ""}
      <div class="taxis-ruler">
        ${ticks.map((sec) => {
          const pct = (sec / totalSec) * 100;
          return `<span class="taxis-tick num" style="left:${pct.toFixed(1)}%">${fmtSec(sec)}</span>`;
        }).join("")}
        ${hasOt ? `<span class="taxis-tick is-ot num" style="left:100%">OT</span>` : ""}
      </div>
      ${oppTrack ? `
        <div class="taxis-lane">
          <span class="taxis-lane-tag is-opp">敌方大招</span>
          <div class="taxis-lane-rail lanes-${oppTrack.tierCount}">${oppTrack.html}</div>
        </div>
      ` : ""}
    </div>
  `;

  // 2. 精力 / 能量流向汇总（随阵营切换自动对应我方或敌方）
  const showOppSummary = fSide === "opp";
  const stamTargets = showOppSummary ? (ts.opp_stamina_targets || []) : (ts.my_stamina_targets || []);
  const enerTargets = showOppSummary ? (ts.opp_energy_targets || []) : (ts.my_energy_targets || []);
  const teamPrefix = showOppSummary ? "敌方" : "我方";

  const renderTargetPills = (list, kind) =>
    list.map((t) => `
      <span class="taxis-sum-pill is-${kind}">
        ${avatarHtml(t.head, t.name, "avatar-xs")}
        <span>${esc(t.name)}</span>
        <strong class="num">+${t.total}</strong>
        <em class="num">×${t.count}${t.hit_cap_count ? "·满" : ""}</em>
      </span>
    `).join("");

  const summaryRows = [];
  if (enerTargets.length) {
    summaryRows.push(`
      <div class="taxis-sum-row">
        <span class="taxis-sum-label">${teamPrefix}能量流向</span>
        <div class="taxis-sum-pills">${renderTargetPills(enerTargets, "energy")}</div>
      </div>
    `);
  }
  if (stamTargets.length) {
    summaryRows.push(`
      <div class="taxis-sum-row">
        <span class="taxis-sum-label">${teamPrefix}精力流向</span>
        <div class="taxis-sum-pills">${renderTargetPills(stamTargets, "stamina")}</div>
      </div>
    `);
  }
  const summaryHtml = summaryRows.length ? `<div class="taxis-summary-box">${summaryRows.join("")}</div>` : "";

  // 3. 逐节点战术时间流
  const filtered = axis.filter((ev) => {
    if (!sideMatch(ev)) return false;
    if (fType === "ult") return ev.type === "ult";
    if (fType === "resource") {
      return ev.type === "stamina" || ev.type === "energy" || (ev.effects && ev.effects.length > 0);
    }
    return true;
  });

  const typeBadge = (tp) => {
    if (tp === "ult") return `<span class="badge badge-purple">大招</span>`;
    if (tp === "energy") return `<span class="badge badge-gold">充能</span>`;
    return `<span class="badge badge-green">回体</span>`;
  };

  const listHtml = filtered.length
    ? `
      <div class="taxis-flow-list">
        ${filtered.map((ev) => {
          const effs = ev.effects || [];
          const effHtml = effs.length
            ? `
              <div class="taxis-eff-group">
                <span class="taxis-arrow">→</span>
                ${effs.map((ef) => {
                  const isEner = ef.kind === "energy";
                  const unit = isEner ? "能量" : "精力";
                  return `
                    <span class="taxis-eff-chip is-${esc(ef.kind)}" title="${esc(`${ef.target_pos} ${ef.target_name} ${unit} ${ef.before} → ${ef.after}${ef.cap ? " / " + ef.cap : ""}`)}">
                      ${avatarHtml(ef.target_head, ef.target_name, "avatar-xs")}
                      <span>${esc(ef.target_name)}</span>
                      <strong class="num">+${ef.delta}${unit}</strong>
                      <span class="taxis-eff-range num">${ef.before}→${ef.after}${ef.hit_cap ? " MAX" : ""}</span>
                    </span>
                  `;
                }).join("")}
              </div>
            `
            : "";
          return `
            <div class="taxis-item ${ev.is_mine ? "is-mine" : "is-opp"} is-type-${esc(ev.type)}">
              <div class="taxis-time-col num">
                <span class="taxis-clock">${esc(ev.clock || "00:00")}</span>
                <span class="taxis-round">R${String(ev.round || 0).padStart(2, "0")}</span>
              </div>
              <div class="taxis-actor-col">
                ${typeBadge(ev.type)}
                ${avatarHtml(ev.actor_head, ev.actor_name, "avatar-xs")}
                <strong class="taxis-actor-name">${esc(ev.actor_name)}</strong>
                <span class="taxis-skill-name">${esc(ev.skill_name)}</span>
              </div>
              ${effHtml}
            </div>
          `;
        }).join("")}
      </div>
    `
    : `<div class="panel-sub" style="padding:12px 0">当前筛选条件下无匹配节点</div>`;

  return `${trackHtml}${summaryHtml}${listHtml}`;
}

function renderScoreMoraleSvg(points) {
  if (!points.length) {
    return `<div class="panel-sub" style="padding:12px 0">该回放不含逐回合走势数据</div>`;
  }
  const W = 680;
  const H = 180;
  const padL = 38;
  const padR = 16;
  const padT = 18;
  const padB = 26;
  const innerW = W - padL - padR;
  const innerH = H - padT - padB;

  const diffs = points.map((p) => Number(p.diff || 0));
  const maxAbs = Math.max(6, ...diffs.map((x) => Math.abs(x)));
  const xOf = (i) => padL + (points.length === 1 ? innerW / 2 : (i / (points.length - 1)) * innerW);
  const yOfDiff = (v) => padT + innerH / 2 - (v / maxAbs) * (innerH / 2 - 4);
  const zeroY = padT + innerH / 2;

  const linePts = points.map((p, i) => `${xOf(i).toFixed(1)},${yOfDiff(p.diff).toFixed(1)}`).join(" ");

  // 士气差副线（虚线，归一化到下半区提示节奏）
  const moraleMax = Math.max(100, ...points.map((p) => Math.max(p.my_morale || 0, p.opp_morale || 0)));
  const yOfMorale = (v) => padT + innerH - (v / moraleMax) * innerH;
  const myMoralePts = points.map((p, i) => `${xOf(i).toFixed(1)},${yOfMorale(p.my_morale || 0).toFixed(1)}`).join(" ");

  const ultDots = points
    .map((p, i) => {
      if (!p.my_ult && !p.opp_ult) return "";
      const cx = xOf(i).toFixed(1);
      const cy = yOfDiff(p.diff).toFixed(1);
      const fill = p.my_ult ? "var(--accent)" : "var(--orange)";
      return `<circle cx="${cx}" cy="${cy}" r="4.2" fill="${fill}" stroke="var(--surface)" stroke-width="1.5"><title>R${p.round} 大招：${esc((p.ult_names || []).join("、"))} (分差 ${p.diff >= 0 ? "+" : ""}${p.diff})</title></circle>`;
    })
    .join("");

  return `
    <div class="battle-chart-box">
      <div class="battle-chart-legend">
        <span><i class="lg-dot" style="background:var(--chart-line)"></i>比分差（正值=我方领先）</span>
        <span><i class="lg-dot" style="background:var(--mint)"></i>我方士气轨迹</span>
        <span><i class="lg-dot" style="background:var(--accent)"></i>我方大招</span>
        <span><i class="lg-dot" style="background:var(--orange)"></i>敌方大招</span>
      </div>
      <svg viewBox="0 0 ${W} ${H}" class="battle-svg-chart" role="img" aria-label="比分差与士气走势图">
        <line x1="${padL}" y1="${zeroY}" x2="${W - padR}" y2="${zeroY}" stroke="var(--chart-ref-line)" stroke-dasharray="4 4" stroke-width="1.2" />
        <text x="6" y="${padT + 8}" fill="var(--chart-axis)" font-size="10">+${maxAbs}</text>
        <text x="12" y="${zeroY + 3}" fill="var(--chart-axis)" font-size="10">0</text>
        <text x="6" y="${padT + innerH}" fill="var(--chart-axis)" font-size="10">-${maxAbs}</text>
        <polyline fill="none" stroke="var(--mint)" stroke-width="1.4" stroke-dasharray="3 3" opacity="0.7" points="${myMoralePts}" />
        <polyline fill="none" stroke="var(--chart-line)" stroke-width="2.4" stroke-linejoin="round" stroke-linecap="round" points="${linePts}" />
        ${ultDots}
        <text x="${padL}" y="${H - 6}" fill="var(--chart-axis)" font-size="10">R1</text>
        <text x="${W - padR - 22}" y="${H - 6}" fill="var(--chart-axis)" font-size="10">R${points[points.length - 1].round}</text>
      </svg>
    </div>
  `;
}

function renderRoundsFlow(rounds) {
  const list = state.battleRoundsOnlyKey ? rounds.filter((r) => r.is_key) : rounds;
  if (!list.length) {
    return `<div class="panel-sub" style="padding:10px 0">暂无符合条件的回合</div>`;
  }
  return `
    <div class="rounds-flow-list">
      ${list.map((r) => `
        <div class="round-item ${r.d_my > 0 ? "is-my-score" : r.d_opp > 0 ? "is-opp-score" : ""}">
          <span class="round-idx num">R${String(r.round).padStart(2, "0")}</span>
          <span class="round-score num">${r.my_score}:${r.opp_score}</span>
          <div class="round-tags">
            ${(r.tags || []).map((t) => `<span class="badge ${t === "大招" ? "badge-purple" : t === "强克制" ? "badge-orange" : t === "三分" ? "badge-blue" : ""}">${esc(t)}</span>`).join("")}
          </div>
          <span class="round-summary">${esc(r.summary)}</span>
        </div>
      `).join("")}
    </div>
  `;
}

// ============================================================================
// 圣山模拟战详情（与竞技场 / 小组杯赛严格对齐 4 段式统一骨架）
// ============================================================================

function resolveCharHeadFallback(charId, explicitHead) {
  if (explicitHead) return explicitHead;
  const cid = Number(charId || 0);
  if (!cid) return "";
  const hit = ((state.battlesData && state.battlesData.characters) || []).find(
    (c) => Number(c.char_id) === cid
  );
  return (hit && hit.head) || "";
}

function renderHmTacticalAxisPanel(d) {
  const timeline = d.timeline || [];
  const isSkipped = d.playback_status === "skipped";
  const skipProgressText = d.played_rounds != null && d.total_rounds != null && d.played_rounds < d.total_rounds
    ? `播至 ${d.played_rounds}/${d.total_rounds} 回合（约第 ${d.duration_sec || 0} 秒）`
    : (d.played_rounds != null && d.total_rounds != null
      ? `中途快进跳过部分回合（约播 ${d.duration_sec || 0} 秒）`
      : `约播至第 ${d.duration_sec || 0} 秒`);
  const skipBannerHtml = isSkipped
    ? `
      <div class="hm-skip-notice">
        <strong>⏩ 中途跳过局（${skipProgressText}）</strong>
        <span>跳过后客户端不再输出后续大招/破盾日志，下方仅含跳过前片段；想录全整局节奏时播完动画即可。</span>
      </div>
    `
    : "";
  const breakSummaryText = d.first_break_sec != null
    ? `破盾 ${fmtSec(d.first_break_sec)}`
    : (d.break_count ? "已破盾" : (isSkipped ? "跳过前未破盾" : "未破盾"));

  return `
    <section class="panel battle-axis-panel">
      <div class="panel-head battle-axis-head">
        <div>
          <h3 class="panel-title">⏱ 战术节奏轴</h3>
          <p class="panel-sub">大招 ×${d.ult_count || 0} · ${breakSummaryText}${d.max_step ? ` · 最高 Step ${d.max_step}` : ""}</p>
        </div>
        ${timeline.length ? `
          <div class="battle-axis-controls">
            <div class="seg" id="hm-axis-filter-seg">
              <button type="button" class="seg-btn ${state.hmAxisFilter === "all" ? "active" : ""}" data-haf="all">全部</button>
              <button type="button" class="seg-btn ${state.hmAxisFilter === "key" ? "active" : ""}" data-haf="key">大招与破盾</button>
              <button type="button" class="seg-btn ${state.hmAxisFilter === "skill" ? "active" : ""}" data-haf="skill">动作技能</button>
            </div>
          </div>
        ` : ""}
      </div>
      ${skipBannerHtml}
      <div id="hm-axis-body">${renderHmTacticalAxisBody(d)}</div>
    </section>
  `;
}

function renderHmTacticalAxisBody(d) {
  const timeline = d.timeline || [];
  if (!timeline.length) {
    return `<div class="panel-sub" style="padding:12px 0">本局日志未记录到播片期技能事件（可能开局即跳过）</div>`;
  }
  const boss = d.boss_info || {};
  const bossHead = boss.head || d.boss_head || "";
  const bossShort = boss.short_name || d.boss_short || "Boss";
  const fType = state.hmAxisFilter || "all";

  const maxSec = Math.max(
    60,
    Number(d.duration_sec || 0),
    ...timeline.map((ev) => Number(ev.offset_sec || 0))
  );
  const totalSec = Math.ceil(maxSec / 30) * 30;

  // 1. 同款双轨横向节奏轨（上轨：我方大招；下轨：破盾节点）
  const ultEvents = timeline.filter((ev) => ev.type === "ult" || ev.type === "ult_step");
  const breakEvents = timeline.filter((ev) => ev.type === "boss_break");

  const shortHmLabel = (ev, kind) => {
    if (kind === "break") return "破盾";
    if (ev.char_name) {
      const s = String(ev.char_name).trim();
      return s.length <= 4 ? s : `${s.slice(0, 3)}…`;
    }
    return ev.step_id ? `S${ev.step_id}` : "绝技";
  };
  const estimateHmWidthPct = (label) => {
    let w = 0;
    for (const ch of String(label || "")) {
      w += ch.charCodeAt(0) > 127 ? 1.0 : 0.6;
    }
    return Math.max(9.5, Math.min(18, 4.8 + w * 2.15));
  };
  const renderHmDots = (items, kind) => {
    const MAX_LANES = 4;
    const entries = items.map((ev, idx) => {
      const label = shortHmLabel(ev, kind);
      const widthPct = estimateHmWidthPct(label);
      const rawPct = (Number(ev.offset_sec || 0) / totalSec) * 100;
      const pct = Math.min(96.0, Math.max(4.0, rawPct));
      return { ev, idx, label, widthPct, pct, tier: 0 };
    });
    const sorted = entries.slice().sort((a, b) => a.pct - b.pct || a.idx - b.idx);
    const laneEnds = [];
    for (const item of sorted) {
      const left = item.pct - item.widthPct / 2;
      const right = item.pct + item.widthPct / 2;
      let chosen = -1;
      for (let t = 0; t < laneEnds.length; t++) {
        if (left >= laneEnds[t]) {
          chosen = t;
          break;
        }
      }
      if (chosen < 0) {
        if (laneEnds.length < MAX_LANES) {
          chosen = laneEnds.length;
          laneEnds.push(right);
        } else {
          let minEnd = laneEnds[0];
          chosen = 0;
          for (let t = 1; t < laneEnds.length; t++) {
            if (laneEnds[t] < minEnd) {
              minEnd = laneEnds[t];
              chosen = t;
            }
          }
          laneEnds[chosen] = Math.max(laneEnds[chosen], right);
        }
      } else {
        laneEnds[chosen] = right;
      }
      item.tier = chosen;
    }
    const html = entries.map(({ ev, label, pct, tier }) => {
      const tip = `${fmtSec(ev.offset_sec)} ${ev.label || ""}${ev.style ? ` (${ev.style})` : ""}`;
      return `
        <span class="taxis-dot ${kind === "break" ? "is-opp has-eff" : "is-mine"} tier-${tier}" style="left:${pct.toFixed(1)}%" title="${esc(tip)}">
          <span class="taxis-dot-label">${esc(label)}</span>
        </span>
      `;
    }).join("");
    return { html, tierCount: Math.max(1, Math.min(MAX_LANES, laneEnds.length || 1)) };
  };

  const hmUltTrack = renderHmDots(ultEvents, "ult");
  const hmBreakTrack = renderHmDots(breakEvents, "break");
  const tickStep = totalSec <= 120 ? 30 : totalSec <= 240 ? 60 : 90;
  const ticks = [];
  for (let s = 0; s <= totalSec; s += tickStep) ticks.push(s);
  if (ticks[ticks.length - 1] !== totalSec) ticks.push(totalSec);

  const trackHtml = `
    <div class="taxis-track-box">
      <div class="taxis-lane">
        <span class="taxis-lane-tag is-mine">我方大招</span>
        <div class="taxis-lane-rail lanes-${hmUltTrack.tierCount}">${hmUltTrack.html}</div>
      </div>
      <div class="taxis-ruler">
        ${ticks.map((sec) => {
          const pct = (sec / totalSec) * 100;
          return `<span class="taxis-tick num" style="left:${pct.toFixed(1)}%">${fmtSec(sec)}</span>`;
        }).join("")}
      </div>
      <div class="taxis-lane">
        <span class="taxis-lane-tag is-opp">破盾节点</span>
        <div class="taxis-lane-rail lanes-${hmBreakTrack.tierCount}">${hmBreakTrack.html}</div>
      </div>
    </div>
  `;

  // 2. 同款汇总胶囊栏（大招角色头像统计 + 破盾色技能触发统计）
  const ultCounts = d.ult_char_counts || [];
  const styleCounts = d.style_action_counts || {};
  const summaryRows = [];
  if (ultCounts.length) {
    summaryRows.push(`
      <div class="taxis-sum-row">
        <span class="taxis-sum-label">大招分布</span>
        <div class="taxis-sum-pills">
          ${ultCounts.map((u) => {
            const hd = resolveCharHeadFallback(u.char_id, u.head);
            return `
              <span class="taxis-sum-pill is-energy">
                ${avatarHtml(hd, u.name, "avatar-xs")}
                <span>${esc(u.name)}</span>
                <strong class="num">×${u.count}</strong>
              </span>
            `;
          }).join("")}
        </div>
      </div>
    `);
  }
  const styleEntries = Object.entries(styleCounts).filter(([, cnt]) => Number(cnt) > 0);
  if (styleEntries.length) {
    summaryRows.push(`
      <div class="taxis-sum-row">
        <span class="taxis-sum-label">克制色统计</span>
        <div class="taxis-sum-pills">
          ${styleEntries.map(([st, cnt]) => `
            <span class="taxis-sum-pill is-stamina">
              ${styleTagHtml(st)}
              <strong class="num">×${cnt}</strong>
            </span>
          `).join("")}
        </div>
      </div>
    `);
  }
  const summaryHtml = summaryRows.length ? `<div class="taxis-summary-box">${summaryRows.join("")}</div>` : "";

  // 3. 同款逐节点卡片流（时间戳块 + 彩色标签 + 角色/Boss 头像 + 技能名 + 色标）
  const filtered = timeline.filter((ev) => {
    if (fType === "key") return ev.type === "ult" || ev.type === "ult_step" || ev.type === "boss_break";
    if (fType === "skill") return ev.type === "action_skill";
    return true;
  });

  const listHtml = filtered.length
    ? `
      <div class="taxis-flow-list">
        ${filtered.map((ev) => {
          const isBreak = ev.type === "boss_break";
          const isUlt = ev.type === "ult" || ev.type === "ult_step";
          const isSkill = ev.type === "action_skill";
          const isInit = ev.type === "boss_init";

          let badgeHtml = `<span class="badge badge-muted">开局</span>`;
          let itemCls = "is-mine is-type-stamina";
          if (isUlt) {
            badgeHtml = `<span class="badge badge-purple">大招</span>`;
            itemCls = "is-mine is-type-ult";
          } else if (isBreak) {
            badgeHtml = `<span class="badge badge-orange">破盾</span>`;
            itemCls = "is-opp is-type-energy";
          } else if (isSkill) {
            badgeHtml = `<span class="badge badge-blue">技能</span>`;
            itemCls = "is-mine is-type-stamina";
          }

          let actorHead = "";
          let actorName = "";
          let skillText = "";
          if (ev.type === "ult") {
            actorHead = resolveCharHeadFallback(ev.char_id, ev.char_head);
            actorName = ev.char_name || "球员";
            skillText = ev.skill_name || String(ev.label || "").replace(/^.*?释放大招[·•]\s*/, "");
          } else if (isBreak || isInit) {
            actorHead = bossHead;
            actorName = bossShort;
            skillText = String(ev.label || "").replace(/^💥\s*/, "");
          } else if (isSkill) {
            skillText = String(ev.label || "").replace(/^触发技能[·•]\s*/, "");
          } else {
            skillText = ev.label || "";
          }

          const stepTag = isBreak
            ? "BREAK"
            : ev.step_id
              ? `S${ev.step_id}`
              : ev.est_step
                ? `≈S${ev.est_step}`
                : isInit
                  ? "INIT"
                  : "LOG";

          return `
            <div class="taxis-item ${itemCls}">
              <div class="taxis-time-col num">
                <span class="taxis-clock">${fmtSec(ev.offset_sec)}</span>
                <span class="taxis-round">${esc(stepTag)}</span>
              </div>
              <div class="taxis-actor-col">
                ${badgeHtml}
                ${actorHead ? avatarHtml(actorHead, actorName || bossShort, "avatar-xs") : ""}
                ${actorName ? `<strong class="taxis-actor-name">${esc(actorName)}</strong>` : ""}
                <span class="taxis-skill-name">${esc(skillText)}</span>
                ${styleTagHtml(ev.style)}
              </div>
            </div>
          `;
        }).join("")}
      </div>
    `
    : `<div class="panel-sub" style="padding:12px 0">当前筛选条件下无匹配节点</div>`;

  return `${trackHtml}${summaryHtml}${listHtml}`;
}

function renderHolyMountainDetail(host, d) {
  const boss = d.boss_info || {};
  const peers = d.same_boss_history || [];
  const isFull = d.playback_status === "full";
  const recentPeers = peers.slice(-8).reverse();

  const verdictBadge = d.win === true
    ? `<span class="badge badge-green battle-verdict-badge">VICTORY · 胜</span>`
    : d.win === false
      ? `<span class="badge badge-red battle-verdict-badge">DEFEAT · 负</span>`
      : `<span class="badge badge-orange battle-verdict-badge">圣山 · ${esc(d.level_label)}</span>`;

  host.innerHTML = `
    <div class="battle-detail-stack">
      <!-- 第 1 层：战果抬头 + 核心指标 + 自定义短标签（与 PVP 第 1 层体量对齐） -->
      <section class="panel">
        <div class="battle-hero-row">
          <div class="battle-hero-side">
            ${verdictBadge}
            ${avatarHtml(boss.head || d.boss_head, boss.name || d.boss_name, "avatar-md")}
            <div>
              <div class="battle-hero-teams">
                <span>${esc(d.boss_name)}</span>
                <span class="badge badge-orange">${esc(d.level_label)}</span>
                ${d.new_mark ? `<span class="badge badge-champ">NEW</span>` : ""}
                <span class="badge ${isFull ? "badge-green" : "badge-gold"}">${isFull ? "完整播片" : "中途跳过"}</span>
              </div>
              <div class="panel-sub">
                圣山模拟战 · ${esc(d.date_str)}
                ${d.win === true ? " · 胜场加成 +20%" : ""}
                ${d.crystal_layers ? ` · 初始结晶 ${d.crystal_layers} 层` : ""}
              </div>
            </div>
          </div>
          <div style="text-align:right">
            <div class="hm-hero-point num">${Number(d.total_point || 0).toLocaleString()}</div>
            <div class="panel-sub">${d.new_rank ? `当时排名 #${d.new_rank}` : "模拟战总分"}</div>
          </div>
        </div>

        <div class="hm-metrics-strip">
          <div class="hm-metric-cell"><span>破盾要求</span><strong>${esc(boss.break_label || "-")}</strong></div>
          <div class="hm-metric-cell"><span>破盾节点</span><strong class="num">${d.first_break_sec != null ? `已破盾 · ${fmtSec(d.first_break_sec)}` : (d.break_count ? "已破盾" : (isFull ? "未破盾" : "跳过前未破"))}</strong></div>
          <div class="hm-metric-cell"><span>大招释放</span><strong class="num">×${d.ult_count || 0}</strong></div>
          <div class="hm-metric-cell"><span>加分项</span><div class="hm-bonus-chips">${(boss.bonuses || []).map((b) => `<span class="badge badge-gold">${esc(b)}</span>`).join("") || "—"}</div></div>
        </div>

        <div class="hm-note-editor">
          <input id="hm-note-input" class="ctrl-input grow" type="text" maxlength="40" placeholder="给这把加个短标签方便对照（如：换远野+3觉千金一掷，最多40字）…" value="${esc(d.note || "")}" />
          <button id="btn-hm-note-save" class="action-btn action-btn-sm" type="button">保存标签</button>
          <span id="hm-note-status" class="panel-sub"></span>
        </div>
      </section>

      <!-- 第 2 层：同 Boss 多把并排对照表（与 PVP 第 2 层表格工作台对齐） -->
      <section class="panel">
        <div class="panel-head" style="margin-bottom:10px">
          <div>
            <h3 class="panel-title">同 Boss 多把对照${recentPeers.length > 1 ? `（最近 ${recentPeers.length} 把）` : ""}</h3>
            <p class="panel-sub">${esc(boss.tip || "")}</p>
          </div>
        </div>

        ${recentPeers.length > 1 ? `
          <div class="table-wrap">
            <table class="data-table battle-table">
              <thead>
                <tr><th>时间</th><th>总分</th><th>排名</th><th>胜负</th><th>完整度</th><th>破盾节点</th><th>大招</th><th>短标签备注</th></tr>
              </thead>
              <tbody>
                ${recentPeers.map((p) => `
                  <tr class="hm-peer-row ${p.battle_id === d.battle_id ? "is-current" : ""}" data-peer-bid="${esc(p.battle_id)}">
                    <td class="num">${esc(shortDate(p.date_str))}</td>
                    <td class="num"><strong style="color:var(--gold-text)">${Number(p.total_point || 0).toLocaleString()}</strong></td>
                    <td class="num">${p.new_rank ? `#${p.new_rank}` : "-"}</td>
                    <td>${p.win === true ? `<span class="badge badge-green">胜</span>` : p.win === false ? `<span class="badge badge-red">负</span>` : "-"}</td>
                    <td>${p.playback_status === "full" ? `<span class="badge badge-green">完整</span>` : `<span class="badge badge-gold">跳过</span>`}</td>
                    <td class="num">${p.first_break_sec != null ? fmtSec(p.first_break_sec) : (p.playback_status === "skipped" ? "—" : "未破")}</td>
                    <td class="num">×${p.ult_count || 0}</td>
                    <td>${p.note ? `<span class="battle-note-chip">${esc(p.note)}</span>` : `<span class="panel-sub">—</span>`}</td>
                  </tr>
                `).join("")}
              </tbody>
            </table>
          </div>
        ` : `<div class="panel-sub">该 Boss 当前仅有本局记录，继续挑战后将自动生成多把并排对照表。</div>`}
      </section>

      <!-- 第 3 层：⏱ 战术节奏轴（与 PVP 完全同款：双轨 + 头像汇总胶囊 + 带头像卡片流） -->
      ${renderHmTacticalAxisPanel(d)}
    </div>
  `;

  // 短标签保存
  const saveNote = async () => {
    const inp = $("hm-note-input");
    const st = $("hm-note-status");
    if (!inp) return;
    const val = inp.value.trim();
    if (st) st.textContent = "保存中…";
    try {
      const resp = await fetch("/api/battles/note", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ battle_id: d.battle_id, note: val }),
      });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const res = await resp.json();
      d.note = res.note || "";
      const bItem = (state.battlesData?.battles || []).find((x) => x.battle_id === d.battle_id);
      if (bItem) bItem.note = d.note;
      const peerItem = (d.same_boss_history || []).find((x) => x.battle_id === d.battle_id);
      if (peerItem) peerItem.note = d.note;
      refreshBattleListOnly();
      renderHolyMountainDetail(host, d);
      const st2 = $("hm-note-status");
      if (st2) st2.textContent = d.note ? "✓ 已保存" : "✓ 已清除";
    } catch (err) {
      if (st) st.textContent = `保存失败：${err.message}`;
    }
  };
  $("btn-hm-note-save")?.addEventListener("click", saveNote);
  $("hm-note-input")?.addEventListener("keydown", (e) => {
    if (e.key === "Enter") saveNote();
  });

  $("hm-axis-filter-seg")?.querySelectorAll(".seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const nextHaf = btn.dataset.haf || "all";
      if (nextHaf === state.hmAxisFilter) return;
      state.hmAxisFilter = nextHaf;
      const seg = $("hm-axis-filter-seg");
      seg.querySelectorAll(".seg-btn").forEach((x) => x.classList.toggle("active", x === btn));
      syncSlidingPill(seg);
      const body = $("hm-axis-body");
      if (body) {
        swapContentSmoothly(body, () => {
          body.innerHTML = renderHmTacticalAxisBody(d);
        });
      }
    });
  });

  host.querySelectorAll("[data-peer-bid]").forEach((el) => {
    el.addEventListener("click", () => selectBattle(el.dataset.peerBid));
  });

  requestAnimationFrame(() => {
    syncSlidingPill($("hm-axis-filter-seg"), ".seg-btn.active", { immediate: true });
  });
}

// ============================================================================
// 视角 B：角色实战验收（按成卡指纹跨场聚合横比 + 反查跳转）
// ============================================================================

const STAT_LABELS_MAP = {
  "101": "投射",
  "102": "弹跳",
  "103": "防守",
  "104": "体能",
  "105": "运控",
  "106": "意识",
};

export function renderBattleCharWorkspace() {
  const ws = $("battle-workspace");
  if (!ws) return;
  const chars = (state.battlesData && state.battlesData.characters) || [];
  if (!chars.length) {
    ws.innerHTML = `
      <section class="panel empty-state">
        暂无竞技场、小组杯赛或协会赛己方出战记录，收录任意对战回放后即可在此横向验货同角色多张历史成卡。
      </section>
    `;
    return;
  }

  if (!state.battleCharId || !chars.some((c) => Number(c.char_id) === Number(state.battleCharId))) {
    state.battleCharId = Number(chars[0].char_id);
  }

  ws.innerHTML = `
    <section class="panel battle-char-picker-panel">
      <div class="panel-head" style="margin-bottom:10px">
        <h3 class="panel-title">选择主力角色验货</h3>
        <input id="battle-char-filter-inp" class="ctrl-input" style="max-width:200px" type="search" placeholder="快速过滤角色名…" />
      </div>
      <div class="battle-char-strip" id="battle-char-strip">
        ${chars.map((c) => `
          <button type="button" class="b-char-pill ${Number(c.char_id) === Number(state.battleCharId) ? "active" : ""}" data-bcid="${c.char_id}" data-bname="${esc(c.name)}">
            ${avatarHtml(c.head, c.name, "avatar-xs")}
            <span>${esc(c.name)}</span>
            <span class="badge">${c.count}场</span>
          </button>
        `).join("")}
      </div>
    </section>

    <div id="battle-char-detail" style="margin-top:14px">
      <div class="panel empty-state">正在聚合该角色实战数据…</div>
    </div>
  `;

  bindImeSafeInput($("battle-char-filter-inp"), (val) => {
    const q = String(val || "").trim().toLowerCase();
    $("battle-char-strip")?.querySelectorAll(".b-char-pill").forEach((btn) => {
      const nm = (btn.dataset.bname || "").toLowerCase();
      btn.style.display = !q || nm.includes(q) ? "" : "none";
    });
  }, 160);

  $("battle-char-strip")?.querySelectorAll(".b-char-pill").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.battleCharId = Number(btn.dataset.bcid || 0);
      $("battle-char-strip")?.querySelectorAll(".b-char-pill").forEach((x) => {
        x.classList.toggle("active", x === btn);
      });
      loadAndRenderBattleCharDetail(state.battleCharId);
    });
  });

  loadAndRenderBattleCharDetail(state.battleCharId);
}

async function loadAndRenderBattleCharDetail(charId) {
  const reqSeq = ++_battleCharReqSeq;
  const host = $("battle-char-detail");
  if (!host || !charId) return;

  let data = state.battleCharCache[charId];
  if (!data) {
    if (hasSubstantialContent(host)) {
      setSoftLoading(host, true);
    } else {
      host.innerHTML = `<div class="panel empty-state">正在统计实战样本…</div>`;
    }
    try {
      data = await apiGet(`/api/battles/char/${charId}`);
      if (reqSeq !== _battleCharReqSeq) return;
      state.battleCharCache[charId] = data;
    } catch (err) {
      if (reqSeq !== _battleCharReqSeq) return;
      setSoftLoading(host, false);
      host.innerHTML = renderErrorRetryHtml(`读取角色实战数据失败：${err.message}`, {
        retryAttr: 'data-retry-action="reload-battle-char"',
        label: "重试",
      });
      host.querySelector('[data-retry-action="reload-battle-char"]')?.addEventListener("click", () => {
        loadAndRenderBattleCharDetail(charId);
      });
      return;
    }
  }

  const ov = data.overall || {};
  const versions = data.versions || [];

  const renderVersionCard = (v, idx) => {
    const m = v.metrics || {};
    const s6 = v.stats_6d || {};
    const deltas = v.stat_deltas || {};
    const goldDeltaBadge = v.gold_delta
      ? `<span class="badge ${v.gold_delta > 0 ? "badge-gold" : "badge-muted"}">${v.gold_delta > 0 ? "+" : ""}${v.gold_delta} 金行为卡</span>`
      : "";
    return `
      <div class="char-version-card">
        <div class="char-version-head">
          <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
            <span class="badge badge-blue">版本 #${idx + 1}</span>
            <strong class="num" style="font-size:16px">${Number(v.rank || 0).toLocaleString()}</strong>
            ${suitBadgeHtml(v.suit)}
            <span class="badge">${esc(v.main_pos || "-")}</span>
            ${v.star_level ? `<span class="b-star">${v.star_level}★</span>` : ""}
            <span class="badge">${esc((v.skills && v.skills.summary_text) || "-")}</span>
            ${v.is_baseline ? `<span class="badge badge-muted">高频基准卡</span>` : ""}
            ${goldDeltaBadge}
          </div>
          <div class="panel-sub">最近出战 ${esc(v.last_date || "-")} · 共 ${m.games || 0} 场</div>
        </div>

        <div class="char-version-body">
          <div class="char-version-metrics">
            <div class="cv-stat"><span>胜率</span><strong class="num" style="color:${(m.win_rate || 0) >= 55 ? "var(--green)" : "inherit"}">${m.win_rate || 0}%</strong></div>
            <div class="cv-stat"><span>场均得分</span><strong class="num">${m.pts || 0}</strong></div>
            <div class="cv-stat"><span>投篮 / 三分</span><strong class="num">${m.fg_pct || 0}% / ${m.tp_pct || 0}%</strong></div>
            <div class="cv-stat"><span>篮板 (前板)</span><strong class="num">${m.reb || 0} (${m.orb || 0})</strong></div>
            <div class="cv-stat"><span>助攻</span><strong class="num">${m.ast || 0}</strong></div>
            <div class="cv-stat"><span>断 + 帽</span><strong class="num">${m.stl_blk || 0}</strong></div>
            <div class="cv-stat"><span>失误</span><strong class="num">${m.tov || 0}</strong></div>
            <div class="cv-stat"><span>场均大招</span><strong class="num">${m.ult || 0}</strong></div>
          </div>

          <div class="char-version-6d">
            ${["101", "102", "103", "104", "105", "106"].map((k) => {
              const dv = deltas[k];
              return `
                <div class="cv-6d-chip">
                  <span class="cv-6d-k">${STAT_LABELS_MAP[k]}</span>
                  <strong class="num">${s6[k] || 0}</strong>
                  ${dv ? `<em class="num ${dv > 0 ? "sym-win" : "sym-loss"}">${dv > 0 ? "+" : ""}${dv}</em>` : ""}
                </div>
              `;
            }).join("")}
          </div>

          <div class="char-version-matches">
            <span class="panel-sub" style="margin-right:4px">反查出战战报：</span>
            ${(v.battles || []).slice(0, 6).map((mb) => `
              <button type="button" class="bo3-game-pill ${mb.win ? "is-win" : "is-loss"}" data-jump-bid="${esc(mb.battle_id)}" title="${esc(`${mb.date_str} vs ${mb.opp_team_name} · ${mb.pts}分 ${mb.reb}板 ${mb.ast}助`)}">
                ${mb.win ? "胜" : "负"} ${mb.my_score}:${mb.opp_score} · ${mb.pts}分
              </button>
            `).join("")}
          </div>
        </div>
      </div>
    `;
  };

  const recentVersions = versions.slice(0, CHAR_VERSION_INIT);
  const olderVersions = versions.slice(CHAR_VERSION_INIT);
  const versionsHtml = versions.length
    ? `
      ${recentVersions.map((v, idx) => renderVersionCard(v, idx)).join("")}
      ${olderVersions.length ? `
        <details class="battle-older-versions">
          <summary class="taxis-flow-summary">
            <span>展开更早的 ${olderVersions.length} 个历史成卡版本</span>
          </summary>
          <div class="char-versions-list" style="margin-top:10px">
            ${olderVersions.map((v, i) => renderVersionCard(v, i + CHAR_VERSION_INIT)).join("")}
          </div>
        </details>
      ` : ""}
    `
    : `<div class="empty-state">暂无成卡样本</div>`;

  swapContentSmoothly(host, () => {
    host.innerHTML = `
      <div class="battle-detail-stack">
        <section class="panel">
          <div class="battle-hero-row">
            <div class="battle-hero-side">
              ${avatarHtml(data.head, data.name, "avatar-lg")}
              <div>
                <div class="battle-hero-teams">
                  <span>${esc(data.show_name || data.name)}</span>
                  ${data.best_pos ? `<span class="badge badge-blue">${esc(data.best_pos)}</span>` : ""}
                  <span class="badge">${esc(data.style || "")}</span>
                  ${(data.role_type || []).map((r) => `<span class="badge badge-gold">${esc(r)}</span>`).join("")}
                </div>
                <div class="panel-sub">累计已采集 ${ov.games || 0} 场实战样本 · 共识别 ${data.version_count || 0} 张不同历史成卡</div>
              </div>
            </div>
          </div>
        </section>

        <section class="panel">
          <div class="panel-head" style="margin-bottom:12px">
            <h3 class="panel-title">成卡版本横向验收（共 ${versions.length} 版）</h3>
          </div>
          <div class="char-versions-list">${versionsHtml}</div>
        </section>
      </div>
    `;

    host.querySelectorAll("[data-jump-bid]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const bid = btn.dataset.jumpBid;
        if (!bid) return;
        state.battlesMode = "all";
        state.battlesView = "single";
        state.selectedBattleId = bid;
        renderBattlesRoot();
      });
    });
  }, { animateHeight: false, fade: true });
}
