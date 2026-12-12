import { state, hooks } from "./state.js";
import { $, esc, avatarHtml, equipIcoHtml, formatEquipTier, noteTierBadgeHtml } from "./utils.js";
import { apiGet } from "./api.js";
import {
  getPendingCelebrationsForChar,
  consumePendingKeys,
  renderCelebrationStampHtml,
  burstCelebration,
  triggerStampPop,
  flashHoloElement,
  bindStampReplayButtons,
} from "./celebrations.js";

let _plannerCelebratedChar = null;

let _plannerReqSeq = 0;
let _plannerLiveSyncInFlight = false;

function getBoxChar(cid) {
  if (!state.box || !cid) return null;
  return (state.box.characters || []).find((c) => Number(c.id) === Number(cid)) || null;
}

function getPlannerCharMeta(cid) {
  const bChar = getBoxChar(cid);
  const cChar = hooks.getCompatChar?.(cid) || null;
  if (!bChar && !cChar) return null;
  return {
    id: Number(cid),
    short_name: (bChar && bChar.short_name) || (cChar && cChar.short_name) || "",
    show_name: (bChar && bChar.show_name) || (cChar && cChar.show_name) || (bChar && bChar.short_name) || "",
    best_pos: (cChar && cChar.best_pos) || (bChar && bChar.pos) || (cChar && cChar.pos) || "",
    pos: (bChar && bChar.pos) || (cChar && cChar.pos) || "",
    head: (bChar && bChar.head) || (cChar && cChar.head) || "",
    owned: Boolean((bChar && bChar.owned) || (cChar && cChar.owned)),
    best_rank: Number((bChar && bChar.best_rank) || (cChar && cChar.best_rank) || 0),
    school: (cChar && cChar.school) || "",
    recommend_train: (cChar && cChar.recommend_train) || [],
    roles_str: "",
  };
}

function getLiveMainCharInfo(liveData = state.liveLast) {
  const edu = liveData && liveData.ok && liveData.edu ? liveData.edu : null;
  const cid = Number(edu && edu.main_char_id);
  if (!cid) return null;
  const meta = getPlannerCharMeta(cid);
  if (!meta) return null;
  return {
    id: cid,
    name: meta.short_name || String(edu.main_name || cid),
    isRunning: liveData.status === "running_edu",
    isPreEdu: Boolean(edu.is_pre_edu),
  };
}

function syncGapActiveHighlight() {
  const host = $("box-sub-body");
  if (!host || state.boxSubTab !== "gap") return;
  const curId = Number(state.plannerCharId || 0);
  host.querySelectorAll(".gap-card[data-cid]").forEach((el) => {
    el.classList.toggle("is-active", Number(el.dataset.cid) === curId);
  });
}

export function initBoxControls() {
  const box = state.box;
  if (!box) return;
  const chars = (box.characters || []).slice().sort((a, b) => Number(b.owned) - Number(a.owned) || b.best_rank - a.best_rank);
  syncPlannerCharFromLive(state.liveLast, false);
  if (!chars.some((c) => Number(c.id) === Number(state.plannerCharId)) && chars.length) {
    state.plannerCharId = Number(chars[0].id);
  }
  hooks.renderBoxSubTab?.();
  if (state.view === "box") {
    ensurePlannerReady(false);
  }
}

export function syncPlannerCharFromLive(liveData = state.liveLast, shouldLoad = true) {
  if (!state.box && !state.compat) return false;
  const liveInfo = getLiveMainCharInfo(liveData);
  if (!liveInfo) {
    if (shouldLoad && state.view === "box" && state.plannerData) {
      renderPlannerBannerFromState();
    }
    return false;
  }
  if (state.plannerCharManual) {
    if (shouldLoad && state.view === "box" && state.plannerData) {
      renderPlannerBannerFromState();
    }
    return false;
  }
  const changed = Number(state.plannerCharId) !== liveInfo.id;
  if (changed) {
    state.plannerCharId = liveInfo.id;
    syncGapActiveHighlight();
  }
  if (shouldLoad && state.view === "box") {
    const loadedId = Number(state.plannerData && state.plannerData.character && state.plannerData.character.id);
    if (changed || loadedId !== liveInfo.id) {
      loadPlanner();
    } else if (state.plannerData) {
      renderPlannerBannerFromState();
    }
  }
  return changed;
}

export function ensurePlannerReady(forceReload = false) {
  syncPlannerCharFromLive(state.liveLast, false);
  const chars = (state.box && state.box.characters) || [];
  if (chars.length && !chars.some((c) => Number(c.id) === Number(state.plannerCharId))) {
    const sorted = chars.slice().sort((a, b) => Number(b.owned) - Number(a.owned) || b.best_rank - a.best_rank);
    state.plannerCharId = Number(sorted[0].id);
  }
  syncGapActiveHighlight();

  const loadedId = Number(state.plannerData && state.plannerData.character && state.plannerData.character.id);
  if (forceReload || !state.plannerData || loadedId !== Number(state.plannerCharId)) {
    loadPlanner();
  } else {
    renderPlannerBannerFromState();
  }

  // 在线时静默刷新一次 /api/live，确保换局或首开直切配装页也能自动对上最新角色/刷新「回到实时」提示
  if (state.online && !_plannerLiveSyncInFlight) {
    _plannerLiveSyncInFlight = true;
    apiGet("/api/live").then((d) => {
      state.liveLast = d;
      const navDot = $("nav-live-dot");
      if (navDot) {
        navDot.className = "live-indicator " + (d.status === "running_edu" ? "online" : (d.status === "lobby" || d.status === "settlement") ? "idle" : "");
      }
      hooks.syncCompatCoreFromLive?.(d, state.view === "compat");
      syncPlannerCharFromLive(d, state.view === "box");
    }).catch(() => {}).finally(() => {
      _plannerLiveSyncInFlight = false;
    });
  }
}

export function openPlannerForChar(charId, opts = {}) {
  const cid = Number(charId);
  if (!cid) return;
  state.plannerCharId = cid;
  state.plannerCharManual = opts.manual !== false;
  syncGapActiveHighlight();
  if (state.view !== "box") {
    hooks.switchView?.("box");
  } else {
    loadPlanner();
  }
  if (opts.scrollTop !== false) {
    window.scrollTo({ top: 0, behavior: "smooth" });
  }
}

export async function loadPlanner() {
  const reqId = ++_plannerReqSeq;
  const targetCid = Number(state.plannerCharId);
  const previewMeta = getPlannerCharMeta(targetCid);

  if (!state.online) {
    if (previewMeta) {
      renderPlannerBanner(previewMeta, { offline: true });
    }
    $("planner-notes-body").innerHTML = '<div class="empty-state">离线快照模式下不支持实时配对运算，请先启动本地作战室服务（下方仍可浏览自备/好友笔记与 SSR 器材池，或点击右侧跳转相性沙盒）</div>';
    $("planner-equips-body").innerHTML = '<div class="empty-state">离线快照模式下暂不可计算实盘配装</div>';
    return;
  }

  // 立即更新顶部角色横幅，避免换人时残留上一个角色头像造成滞后感
  const alreadyMatches = state.plannerData && Number(state.plannerData.character?.id) === targetCid;
  if (!alreadyMatches && previewMeta) {
    renderPlannerBanner(previewMeta, { loading: true });
  }
  $("planner-notes-body").innerHTML = '<div class="empty-state">正在计算最优笔记配对方案…</div>';
  $("planner-equips-body").innerHTML = '<div class="empty-state">正在计算最优器材配装方案…</div>';
  try {
    const qs = new URLSearchParams({
      char_id: String(targetCid),
      mode: state.plannerMode,
      focus: state.plannerFocus,
    });
    const data = await apiGet("/api/planner?" + qs.toString());
    if (reqId !== _plannerReqSeq) return;
    state.plannerData = data;
    renderPlanner();
  } catch (err) {
    if (reqId !== _plannerReqSeq) return;
    $("planner-notes-body").innerHTML = `<div class="empty-state">加载失败：${esc(err.message)}</div>`;
    $("planner-equips-body").innerHTML = `<div class="empty-state">加载失败：${esc(err.message)}</div>`;
  }
}

function renderPlannerBannerFromState() {
  const p = state.plannerData;
  if (!p) return;
  const pvpNote = (p.equipments && (p.equipments.owned_pvp_note || p.equipments.wish_headline)) || "";
  renderPlannerBanner(p.character, {
    offenseProfile: p.offense_profile || null,
    skillMode: p.skill_mode === "combat" ? "combat" : "score",
    pvpNote,
  });
}

function renderPlannerBanner(c, opts = {}) {
  const host = $("planner-char-banner");
  if (!host || !c) return;
  const meta = getPlannerCharMeta(c.id) || {};
  const op = opts.offenseProfile || null;
  const curSkillMode = opts.skillMode === "combat" ? "combat" : "score";
  const showSkillMode = !opts.loading && !opts.offline;
  const stanceTip = "中投好手 / 近框擅长 / 远投擅长看的是起手选卡站位，与最终扣篮或投篮动作无关；冲筐扣篮/上篮手多在中距起手";

  const liveInfo = getLiveMainCharInfo(state.liveLast);
  const isLiveCurrent = Boolean(liveInfo && liveInfo.id === Number(c.id));
  const showBackToLive = Boolean(liveInfo && liveInfo.id !== Number(c.id));

  let offenseStripHtml = "";
  if (op && op.archetype_label) {
    const prefers = Array.isArray(op.prefer_hints) ? op.prefer_hints.filter(Boolean) : [];
    const avoids = Array.isArray(op.avoid_hints) ? op.avoid_hints.filter(Boolean) : [];
    const hintBits = [];
    if (prefers.length) {
      hintBits.push(`<span class="offense-hint offense-hint-good">高优：${esc(prefers.join(" · "))}</span>`);
    }
    if (avoids.length) {
      hintBits.push(`<span class="offense-hint offense-hint-avoid">慎选：${esc(avoids.join(" · "))}</span>`);
    }
    offenseStripHtml = `
      <div class="offense-profile-strip">
        <span class="badge badge-orange" title="角色终结主攻类型">🔥 ${esc(op.archetype_label)}</span>
        <span class="badge badge-blue" title="${esc(stanceTip)}">📍 ${esc(op.stance_label || "均衡站位")}</span>
        ${hintBits.join('<span class="offense-hint-sep">·</span>')}
      </div>
    `;
  }

  const subBits = [];
  if (c.roles_str) subBits.push(`定位：${c.roles_str}`);
  else if (meta.school) subBits.push(meta.school);
  const recTrain = (c.recommend_train && c.recommend_train.length) ? c.recommend_train : (meta.recommend_train || []);
  if (recTrain.length) subBits.push(`主练：${recTrain.join(" / ")}`);
  if (meta.best_rank) subBits.push(`历史最高 ${meta.best_rank.toLocaleString()}`);
  if (opts.loading) subBits.push("正在加载配装…");

  const pvpNote = opts.pvpNote || "";
  const charPos = c.best_pos || meta.best_pos || c.pos || meta.pos || "";
  const plannerVisible = state.view === "box" && document.visibilityState !== "hidden" && host.offsetParent !== null;
  const pendingItems = (!opts.loading && c.id && plannerVisible) ? getPendingCelebrationsForChar(c.id, charPos ? [charPos] : []) : [];
  let freshBannerEvent = null;
  if (pendingItems.length > 0) {
    const rainEv = pendingItems.find((x) => x.item && x.item.kind === "char_first_rainbow");
    const globalEv = pendingItems.find((x) => x.item && x.item.kind === "global_record");
    const posEv = pendingItems.find((x) => x.item && x.item.kind === "pos_record");
    const primary = (rainEv || globalEv || posEv)?.item;
    if (primary) {
      let label = "突破新高";
      let sub = "";
      let theme = "gold";
      let palette = "gold";
      if (primary.kind === "char_first_rainbow") {
        label = "首获 7 阶彩笔记";
        sub = primary.score ? `${primary.score}` : "";
        theme = "rainbow";
        palette = "rainbow";
      } else if (primary.kind === "global_record") {
        label = "全号新纪录";
        sub = primary.delta > 0 ? `+${primary.delta}` : "";
      } else if (primary.kind === "pos_record") {
        label = `${primary.pos} 新纪录`;
        sub = primary.delta > 0 ? `+${primary.delta}` : "";
      }
      freshBannerEvent = {
        cid: Number(c.id),
        label,
        sub,
        theme,
        palette,
        isRainbow: primary.kind === "char_first_rainbow",
      };
      _plannerCelebratedChar = freshBannerEvent;
      consumePendingKeys(pendingItems.map((x) => x.key));
    }
  } else if (_plannerCelebratedChar && _plannerCelebratedChar.cid !== Number(c.id)) {
    _plannerCelebratedChar = null;
  }

  const activeBannerCel = _plannerCelebratedChar && _plannerCelebratedChar.cid === Number(c.id) ? _plannerCelebratedChar : null;
  const bannerStampHtml = activeBannerCel
    ? renderCelebrationStampHtml({
        label: activeBannerCel.label,
        sub: activeBannerCel.sub,
        theme: activeBannerCel.theme,
        palette: activeBannerCel.palette,
        isFresh: Boolean(freshBannerEvent),
      })
    : "";

  host.innerHTML = `
    <div class="char-banner-main">
      <div class="char-banner-left char-banner-pick" id="btn-planner-pick-char" role="button" tabindex="0" title="点击打开极速选人浮层（支持中文 / 拼音首字母 / 位置秒搜）">
        <div class="char-banner-avatar-wrap">
          ${avatarHtml(c.head || meta.head, c.short_name || meta.short_name, "avatar-lg")}
        </div>
        <div class="char-banner-meta">
          <div class="char-banner-title-row">
            <span class="char-banner-name">${esc(c.show_name || c.short_name || meta.show_name || meta.short_name)}</span>
            <span class="badge badge-blue">${esc(charPos || "?")}</span>
            ${meta.owned ? '<span class="badge badge-green">已拥有</span>' : '<span class="badge">图鉴</span>'}
            ${bannerStampHtml}
            ${isLiveCurrent ? `<span class="badge badge-live" title="已自动对齐当前实时面板中的育成主力">● ${liveInfo.isRunning ? "实时对局" : liveInfo.isPreEdu ? "备战选人" : "最近对局"}</span>` : ""}
            <span class="mini-btn active char-banner-switch-pill">▸ 换人</span>
          </div>
          <div class="panel-sub">${esc(subBits.join(" · ") || "点击切换目标角色")}</div>
          ${offenseStripHtml}
        </div>
      </div>
      <div class="char-banner-top-right">
        ${showBackToLive ? `<button id="btn-planner-back-live" class="action-btn action-btn-sm action-btn-live" type="button" title="切回实时面板中的当前主力（${esc(liveInfo.name)}）并恢复自动跟随">↺ 回到实时 · ${esc(liveInfo.name)}</button>` : ""}
        ${showSkillMode ? `
          <div class="skill-mode-bar" title="切换选技模式后实时写入配置，同步游戏内 HUD 与控制台">
            <span class="skill-mode-label">选技</span>
            <div class="seg" id="planner-skill-mode-seg">
              <button type="button" class="seg-btn ${curSkillMode === "score" ? "active" : ""}" data-smode="score" title="品质优先保总评，同品质内按双维契合排序">🏆 评分</button>
              <button type="button" class="seg-btn ${curSkillMode === "combat" ? "active" : ""}" data-smode="combat" title="实战优先：契合核心白技可反超空转错配金卡">⚔️ 实战</button>
            </div>
            <span id="planner-skill-mode-msg" class="skill-mode-msg"></span>
          </div>
        ` : ""}
        <button id="btn-jump-compat-core" class="action-btn action-btn-sm" type="button">▸ 查相性沙盒</button>
      </div>
    </div>
    ${pvpNote ? `<div class="char-banner-note panel-sub">${esc(pvpNote)}</div>` : ""}
  `;

  const openPicker = () => {
    hooks.openQuickPicker?.({
      target: "planner",
      title: "选择配装目标角色",
      allowNotes: false,
      currentId: Number(c.id),
      onPick: (picked) => {
        if (!picked || !picked.char) return;
        openPlannerForChar(picked.char.id, { manual: true, scrollTop: false });
      },
    });
  };
  const pickEl = $("btn-planner-pick-char");
  if (pickEl) {
    pickEl.addEventListener("click", openPicker);
    pickEl.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        openPicker();
      }
    });
  }
  bindStampReplayButtons(host);
  if (freshBannerEvent) {
    requestAnimationFrame(() => {
      const stampEl = host.querySelector(".celebration-stamp");
      if (stampEl) triggerStampPop(stampEl);
      burstCelebration(stampEl || host, { palette: freshBannerEvent.palette || "gold", count: 34 });
      if (freshBannerEvent.isRainbow) {
        flashHoloElement(host, false);
      }
    });
  }

  const backLiveBtn = $("btn-planner-back-live");
  if (backLiveBtn && liveInfo) {
    backLiveBtn.addEventListener("click", () => {
      state.plannerCharManual = false;
      state.plannerCharId = liveInfo.id;
      syncGapActiveHighlight();
      loadPlanner();
    });
  }

  const seg = $("planner-skill-mode-seg");
  if (seg) {
    seg.querySelectorAll("button[data-smode]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const nextMode = btn.dataset.smode === "combat" ? "combat" : "score";
        const msgEl = $("planner-skill-mode-msg");
        if (!state.online) {
          if (msgEl) msgEl.textContent = "离线快照不支持同步";
          return;
        }
        if (state.plannerData && state.plannerData.skill_mode === nextMode) return;
        try {
          const resp = await fetch("/api/hud-config", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ skill_mode: nextMode }),
          });
          const data = await resp.json();
          if (!resp.ok || !data.ok) {
            throw new Error(data.error || `HTTP ${resp.status}`);
          }
          const applied = data.skill_mode === "combat" ? "combat" : "score";
          if (state.plannerData) state.plannerData.skill_mode = applied;
          seg.querySelectorAll("button[data-smode]").forEach((b) => {
            b.classList.toggle("active", b.dataset.smode === applied);
          });
          if (msgEl) {
            msgEl.textContent = applied === "combat" ? "已切实战 · HUD同步" : "已切评分 · HUD同步";
            clearTimeout(seg._msgTimer);
            seg._msgTimer = setTimeout(() => {
              if (msgEl) msgEl.textContent = "";
            }, 2000);
          }
        } catch (err) {
          if (msgEl) msgEl.textContent = `切换失败: ${err.message}`;
        }
      });
    });
  }

  const jumpBtn = $("btn-jump-compat-core");
  if (jumpBtn) {
    jumpBtn.addEventListener("click", () => {
      hooks.openCompatForCore?.(c.id, true);
    });
  }
}

export function renderPlanner() {
  const p = state.plannerData;
  if (!p) return;
  renderPlannerBannerFromState();
  syncGapActiveHighlight();
  renderPlannerNotes();
  renderPlannerEquips();
}

export function renderPlannerNotes() {
  const p = state.plannerData;
  if (!p) return;
  const host = $("planner-notes-body");
  const tab = state.plannerNoteTab;

  if (tab === "breeder") {
    const ab = p.notes.auto_breeders || {};
    const owned = ab.same_pos_owned || [];
    const fallbackAll = ab.same_pos_all || [];
    const rows = owned.length ? owned : fallbackAll;
    const isAllFallback = !owned.length && fallbackAll.length > 0;
    host.innerHTML = rows.length ? `
      ${isAllFallback ? '<div class="panel-sub" style="margin-bottom:8px">◆ 暂未同步个人角色池，以下展示全图鉴原生同位置高相性种马推荐</div>' : ""}
      <div class="table-wrap">
        <table class="data-table">
          <thead><tr><th>${isAllFallback ? "同位置种马（全图鉴）" : "同位置种马（已拥有）"}</th><th>双边关系分</th><th>现有自备最高</th><th>主练</th><th></th></tr></thead>
          <tbody>
            ${rows.slice(0, 8).map((x) => `
              <tr class="breeder-row" data-breeder-cid="${x.actor_id}" title="点击查看 ${esc(x.actor_name)} 的配装与笔记方案">
                <td style="display:flex;align-items:center;gap:8px">${avatarHtml(x.head, x.actor_name, "avatar-sm")}<strong>${esc(x.actor_name)}</strong></td>
                <td class="badge-blue" style="font-weight:700">${x.rel_to_core} / ${x.rel_from_core}</td>
                <td>${x.best_own_rank ? noteTierBadgeHtml(x.best_own_rank, x.best_own_score) : '<span style="color:var(--text-dim)">暂无</span>'}</td>
                <td style="color:var(--text-muted)">${esc((x.rec_train || []).join("/"))}</td>
                <td style="text-align:right"><button type="button" class="mini-btn" data-breeder-cid="${x.actor_id}">配装 →</button></td>
              </tr>
            `).join("")}
          </tbody>
        </table>
      </div>
    ` : '<div class="empty-state">暂无同位置种马数据</div>';

    host.querySelectorAll("[data-breeder-cid]").forEach((el) => {
      el.addEventListener("click", (e) => {
        e.stopPropagation();
        const cid = Number(el.dataset.breederCid);
        if (cid) openPlannerForChar(cid, { manual: true, scrollTop: true });
      });
    });
    return;
  }

  let combos = tab === "own" ? (p.notes.pure_own_combos || []) : (p.notes.borrow_combos || []);
  let isGenericFallback = false;
  if (!combos.length && (p.notes.generic_combos || []).length) {
    combos = p.notes.generic_combos;
    isGenericFallback = true;
  }
  if (!combos.length) {
    host.innerHTML = '<div class="empty-state">当前笔记池暂无可用配对</div>';
    return;
  }

  const shownCombos = combos.slice(0, 5);
  const renderMiniNote = (n, tag) => `
    <div class="note-mini">
      ${avatarHtml(n.head, n.actor_name, "avatar-sm")}
      <div class="note-mini-body">
        <div class="note-mini-title">
          <span>${esc(n.actor_name)}</span>
          ${n.rank ? noteTierBadgeHtml(n.rank, n.score) : '<span class="badge">通用搭档</span>'}
          ${n.friend ? `<span class="badge badge-gold">借:${esc(n.friend)}</span>` : `<span class="badge">${esc(tag)}</span>`}
        </div>
        <div class="note-mini-sub">相性 ${n.rel}${n.harmony_bonus ? `+${n.harmony_bonus}` : ""}${n.highlights ? ` · ${esc(n.highlights)}` : (isGenericFallback ? " · 基础关系分" : "")}</div>
      </div>
    </div>
  `;

  const renderSpBadge = (cb) => {
    if (isGenericFallback || !(cb.sp_known_1 || cb.sp_known_2)) return "";
    const s1 = cb.sp_known_1 ? `${cb.sp_star_1}★` : "?";
    const s2 = cb.sp_known_2 ? `${cb.sp_star_2}★` : "?";
    const knownSum = (cb.sp_known_1 ? Number(cb.sp_star_1 || 0) : 0) + (cb.sp_known_2 ? Number(cb.sp_star_2 || 0) : 0);
    const cls = knownSum >= 5 ? "badge badge-gold" : "badge";
    return `<span class="${cls}" title="两本笔记『经理的超能力』星级（彩3★单轮期望约+214原始，高于彩1★约+128）">✨ 超能力 ${s1}+${s2}</span>`;
  };

  const bannerHtml = isGenericFallback
    ? '<div class="panel-sub" style="margin-bottom:8px">◆ 暂未同步个人笔记池，以下基于全角色关系矩阵给出通用最高契合双搭档参考（优先挑选带对应主属性上限词条的高分笔记）</div>'
    : "";
  host.innerHTML = bannerHtml + `<div class="combo-list">${shownCombos.map((cb, idx) => `
    <div class="combo-card">
      <div class="combo-head">
        <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">
          <span class="badge ${idx === 0 ? "badge-green" : "badge-blue"}">#${idx + 1} 契合 ${cb.total_compat} (${esc(cb.rank_name)})</span>
          <span class="badge">${cb.learn_times}次学 · 期望 ${cb.expected_triggers} 词条</span>
          ${renderSpBadge(cb)}
        </div>
        <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
          <span class="panel-sub" style="margin:0">${isGenericFallback ? "全图鉴 0★ 基准相性" : `均分 ${cb.avg_note_score} · 匹配上限 +${cb.matched_cap_gain}`}</span>
          <button type="button" class="mini-btn btn-combo-sandbox" data-combo-idx="${idx}" title="将这组笔记直接载入相性查询沙盒进行替换微调">进沙盒 →</button>
        </div>
      </div>
      <div class="combo-pair">
        ${renderMiniNote(cb.note1, isGenericFallback ? "搭档1" : "自备")}
        ${renderMiniNote(cb.note2, isGenericFallback ? "搭档2" : (tab === "own" ? "自备" : "借用"))}
      </div>
    </div>
  `).join("")}</div>`;

  host.querySelectorAll(".btn-combo-sandbox").forEach((btn) => {
    btn.addEventListener("click", () => {
      const cb = shownCombos[Number(btn.dataset.comboIdx)];
      if (!cb || !p.character) return;
      hooks.openCompatForCombo?.(p.character.id, cb.note1, cb.note2);
    });
  });
}

export function renderPlannerEquips() {
  const p = state.plannerData;
  if (!p) return;
  const eq = p.equipments;
  const isOwned = state.plannerEquipTab === "owned";
  let list = eq.owned_loadout || [];
  let pat = eq.owned_pattern || {};
  let ownedEmptyFallback = false;
  if (isOwned && list.length <= 1 && (eq.bis_loadout || []).length) {
    list = eq.bis_loadout;
    pat = eq.bis_pattern || {};
    ownedEmptyFallback = true;
  } else if (!isOwned) {
    if (state.plannerMode === "pvp_22") {
      list = eq.pvp_22_loadout || eq.bis_loadout || [];
      pat = eq.pvp_22_pattern || {};
    } else if (state.plannerMode === "pvp_31") {
      list = eq.pvp_31_loadout || eq.bis_loadout || [];
      pat = eq.pvp_31_pattern || {};
    } else {
      list = eq.bis_loadout || [];
      pat = eq.bis_pattern || {};
    }
  }

  const host = $("planner-equips-body");
  const fallbackHint = ownedEmptyFallback
    ? '<div class="panel-sub" style="margin-bottom:8px">◆ 暂未同步个人自有器材池，以下自动展示全图鉴通用毕业 5 卡方案作为参考</div>'
    : "";
  const patHtml = pat && pat.tag ? `<div style="margin-bottom:10px"><span class="badge badge-blue">${esc(pat.tag)}</span></div>` : "";
  host.innerHTML = fallbackHint + patHtml + `<div class="equip-loadout-list">${list.map((it) => {
    const bFriends = Array.isArray(it.borrow_friends) ? it.borrow_friends.filter(Boolean) : [];
    const bLender = it.borrow_lender || (bFriends.length ? bFriends[0] : "");
    const borrowTitle = bFriends.length ? `可借好友：${bFriends.join("、")}` : "好友满破助战借用";
    const borrowBadge = it.is_borrow
      ? `<span class="badge badge-gold" title="${esc(borrowTitle)}">${bLender ? `借满破 · 找 ${esc(bLender)}` : "借满破"}</span>`
      : `<span class="badge badge-blue">${it.awake_level}觉</span>`;
    const extraLendersHint = (it.is_borrow && bFriends.length > 1)
      ? ` · 可借：${bFriends.slice(0, 3).join(" / ")}`
      : "";
    const verifyBadge = it.needs_verify
      ? `<span class="badge" style="opacity:.82" title="${esc(it.verify_hint || "部分字段待实机详情截图核验")}">待核验</span>`
      : "";
    return `
    <div class="equip-row-card ${it.is_borrow ? "borrow" : ""}">
      ${equipIcoHtml(it.icon, it.name)}
      <div class="equip-row-info">
        <div class="equip-row-title">
          <span>${esc(it.name)}</span>
          <span class="badge">${esc(it.preferred_training)}</span>
          ${borrowBadge}
          <span class="badge ${it.skill_ok ? "badge-green" : "badge-red"}">${it.skill_ok ? "金技生效" : "金技空转"}</span>
          ${verifyBadge}
        </div>
        <div class="equip-row-sub">${esc(it.skill_name || "")} · ${esc(it.train_match || "")} · ${esc(formatEquipTier(it.community_tier, it.stat_tier, "SSR"))}${esc(extraLendersHint)}</div>
      </div>
    </div>
  `;
  }).join("")}</div>`;
}
