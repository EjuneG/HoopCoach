import { state, hooks, POS_ORDER } from "./state.js";
import {
  $,
  esc,
  avatarHtml,
  equipIcoHtml,
  formatEquipTier,
  noteTierBadgeHtml,
  renderScenarioFactorBadge,
  renderErrorRetryHtml,
  syncSlidingPill,
  showNoteUndoToast,
  hasSubstantialContent,
  setSoftLoading,
  swapContentSmoothly,
  setInlineReveal,
  setVerticalCollapse,
} from "./utils.js";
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
let _planModeToggleSeq = 0;
let _plannerLiveSyncInFlight = false;
let _plannerBannerLeftSig = "";
let _plannerBannerBackSig = "";
let _plannerSubControlsMounted = false;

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

export function initBoxControls(opts = {}) {
  const box = state.box;
  if (!box) return;
  const forceReloadPlanner = Boolean(opts && opts.forceReloadPlanner);
  const silentReload = Boolean(opts && opts.silentReload);
  const chars = (box.characters || []).slice().sort((a, b) => Number(b.owned) - Number(a.owned) || b.best_rank - a.best_rank);
  syncPlannerCharFromLive(state.liveLast, false);
  if (!chars.some((c) => Number(c.id) === Number(state.plannerCharId)) && chars.length) {
    state.plannerCharId = Number(chars[0].id);
  }
  hooks.renderBoxSubTab?.();
  if (state.view === "box") {
    if (silentReload) {
      ensurePlannerReady(forceReloadPlanner, { silent: true });
    } else {
      ensurePlannerReady(forceReloadPlanner);
    }
  } else if (forceReloadPlanner) {
    state.plannerData = null;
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
    state.plannerTargetPos = "";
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

export function ensurePlannerReady(forceReload = false, opts = {}) {
  syncPlannerCharFromLive(state.liveLast, false);
  const chars = (state.box && state.box.characters) || [];
  if (chars.length && !chars.some((c) => Number(c.id) === Number(state.plannerCharId))) {
    const sorted = chars.slice().sort((a, b) => Number(b.owned) - Number(a.owned) || b.best_rank - a.best_rank);
    state.plannerCharId = Number(sorted[0].id);
  }
  syncGapActiveHighlight();

  const loadedId = Number(state.plannerData && state.plannerData.character && state.plannerData.character.id);
  if (forceReload || !state.plannerData || loadedId !== Number(state.plannerCharId)) {
    loadPlanner({ silent: Boolean(opts && opts.silent) });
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
  if (Number(state.plannerCharId) !== cid) {
    state.plannerTargetPos = "";
  }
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

export async function loadPlanner(opts = {}) {
  const reqId = ++_plannerReqSeq;
  const targetCid = Number(state.plannerCharId);
  const previewMeta = getPlannerCharMeta(targetCid);
  const notesHost = $("planner-notes-body");
  const equipsHost = $("planner-equips-body");

  if (!state.online) {
    if (previewMeta) {
      renderPlannerBanner(previewMeta, { offline: true });
    }
    setSoftLoading(notesHost, false);
    setSoftLoading(equipsHost, false);
    if (notesHost) {
      notesHost.innerHTML = '<div class="empty-state">离线快照模式下不支持实时配对运算，请先启动本地作战室服务（下方仍可浏览自备/好友笔记与 SSR 器材池，或点击右侧跳转相性沙盒）</div>';
    }
    if (equipsHost) {
      equipsHost.innerHTML = '<div class="empty-state">离线快照模式下暂不可计算实盘配装</div>';
    }
    return;
  }

  // 立即更新顶部角色横幅，避免换人时残留上一个角色头像造成滞后感
  const alreadyMatches = state.plannerData && Number(state.plannerData.character?.id) === targetCid;
  const isSilentSameChar = Boolean(opts && opts.silent && alreadyMatches);
  if (!alreadyMatches && previewMeta) {
    renderPlannerBanner(previewMeta, {
      loading: true,
      skillMode: state.plannerPlanMode === "combat" ? "combat" : "score",
    });
  }

  // 柔光预载：已有内容时保持高度原地变柔淡，杜绝清空塌缩与整页跳动；后台静默同步同角色时零闪烁原地替换
  if (!isSilentSameChar) {
    if (hasSubstantialContent(notesHost)) {
      setSoftLoading(notesHost, true);
    } else if (notesHost) {
      notesHost.innerHTML = '<div class="empty-state">正在计算最优笔记配对方案…</div>';
    }
    if (hasSubstantialContent(equipsHost)) {
      setSoftLoading(equipsHost, true);
    } else if (equipsHost) {
      equipsHost.innerHTML = '<div class="empty-state">正在计算最优器材配装方案…</div>';
    }
  }

  try {
    const qs = new URLSearchParams({
      char_id: String(targetCid),
      focus: state.plannerFocus,
      borrow_scope: state.plannerBorrowScope || "auto",
      equip_tab: state.plannerEquipTab === "bis" ? "bis" : "owned",
    });
    if (state.plannerPlanMode === "score" || state.plannerPlanMode === "combat") {
      qs.set("plan_mode", state.plannerPlanMode);
      qs.set("equip_mode", "score");
      if (state.plannerPlanMode === "combat" && state.plannerTargetPos) {
        qs.set("target_pos", state.plannerTargetPos);
      }
    }
    const data = await apiGet("/api/planner?" + qs.toString());
    if (reqId !== _plannerReqSeq) return;
    state.plannerData = data;
    const effPlanMode = data.plan_mode === "combat" ? "combat" : "score";
    state.plannerPlanMode = effPlanMode;
    state.plannerMode = (data.equipments && data.equipments.mode) || "score";
    if (effPlanMode !== "combat") {
      state.plannerTargetPos = "";
    }
    renderPlanner({ immediate: Boolean(opts.immediate || isSilentSameChar) });
  } catch (err) {
    if (reqId !== _plannerReqSeq) return;
    setSoftLoading(notesHost, false);
    setSoftLoading(equipsHost, false);
    const errHtml = renderErrorRetryHtml(`加载失败：${err.message}`, {
      retryAttr: 'data-retry-action="reload-planner"',
      label: "重试计算",
    });
    if (notesHost) {
      notesHost.innerHTML = errHtml;
      notesHost.querySelector('[data-retry-action="reload-planner"]')?.addEventListener("click", () => loadPlanner());
    }
    if (equipsHost) {
      equipsHost.innerHTML = errHtml;
      equipsHost.querySelector('[data-retry-action="reload-planner"]')?.addEventListener("click", () => loadPlanner());
    }
  }
}

function syncPlannerSubControls({ modeOverride = null, immediate = false } = {}) {
  const p = state.plannerData;
  const effMode = modeOverride || (p && p.plan_mode) || state.plannerPlanMode || "score";
  const isCombat = effMode === "combat";
  const firstMount = !_plannerSubControlsMounted;
  _plannerSubControlsMounted = true;
  const skipAnim = Boolean(immediate || firstMount);

  const posWrap = $("planner-target-pos-wrap");
  const posSel = $("planner-target-pos-select");
  if (posSel) {
    if (isCombat) {
      const meta = getPlannerCharMeta(state.plannerCharId);
      const nativePos = String(
        (p && (p.native_pos || (p.character && p.character.pos))) || (meta && (meta.pos || meta.best_pos)) || ""
      ).trim().toUpperCase();
      const curTarget = String(
        state.plannerTargetPos || (p && p.target_pos) || nativePos
      ).trim().toUpperCase();
      const orderedPos = ["PG", "SG", "SF", "PF", "C"];
      const optsHtml = [
        `<option value="">位置：${esc(nativePos || "原生")}（原生）</option>`,
        ...orderedPos
          .filter((pos) => pos !== nativePos)
          .map((pos) => `<option value="${pos}">位置：转练 ${pos}</option>`),
      ].join("");
      if (posSel.innerHTML !== optsHtml) {
        posSel.innerHTML = optsHtml;
      }
      const wantVal = curTarget && curTarget !== nativePos ? curTarget : "";
      posSel.value = wantVal;
      posSel.classList.toggle("is-cross", Boolean(wantVal));
    }
    setInlineReveal(posWrap, isCombat, { immediate: skipAnim });
  }
}

function renderPlannerBannerFromState(opts = {}) {
  const p = state.plannerData;
  if (!p) return;
  const pvpNote = (p.equipments && p.equipments.wish_headline) || "";
  renderPlannerBanner(p.character, {
    offenseProfile: p.offense_profile || null,
    skillMode: p.plan_mode === "combat" ? "combat" : "score",
    pvpNote,
    immediate: Boolean(opts.immediate),
  });
}

function _ensurePlannerBannerShell(host) {
  if (!host || host.dataset.shellReady === "1") return false;
  host.dataset.shellReady = "1";
  host.innerHTML = `
    <div class="char-banner-main">
      <div class="char-banner-left char-banner-pick" id="btn-planner-pick-char" role="button" tabindex="0" title="点击打开极速选人浮层（支持中文 / 拼音首字母 / 位置秒搜）"></div>
      <div class="char-banner-top-right">
        <div class="hc-reveal-inline hc-reveal-right" id="planner-back-live-wrap" aria-hidden="true">
          <div class="hc-reveal-inline-inner" id="planner-back-live-slot"></div>
        </div>
        <div class="hc-reveal-inline hc-reveal-right" id="planner-skill-mode-wrap" aria-hidden="true">
          <div class="hc-reveal-inline-inner">
            <div class="skill-mode-bar" title="全局育成目标开关：同步驱动选技、笔记位置适性权衡、器材配装与游戏内 HUD">
              <span class="skill-mode-label">目标</span>
              <div class="seg" id="planner-skill-mode-seg">
                <button type="button" class="seg-btn active" data-smode="score" title="冲评分：笔记不计位置适性专注总评面板，器材冲评分，选技品质优先">🏆 评分</button>
                <button type="button" class="seg-btn" data-smode="combat" title="打实战：笔记计入金+5%/彩+10%位置适性权衡并支持跨位练卡，器材切 PVP，选技实战优先">⚔️ 实战</button>
              </div>
              <span id="planner-skill-mode-msg" class="skill-mode-msg" aria-live="polite"></span>
            </div>
          </div>
        </div>
        <button id="btn-jump-compat-core" class="action-btn action-btn-sm" type="button">▸ 查相性沙盒</button>
      </div>
    </div>
    <div class="hc-collapse char-banner-note-collapse" id="planner-banner-note-collapse" aria-hidden="true">
      <div class="hc-collapse-inner">
        <div class="char-banner-note panel-sub" id="planner-banner-note"></div>
      </div>
    </div>
  `;

  const openPicker = () => {
    const cid = Number(host.dataset.charId || state.plannerCharId || 0);
    hooks.openQuickPicker?.({
      target: "planner",
      title: "选择配装目标角色",
      allowNotes: false,
      currentId: cid,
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

  const jumpBtn = $("btn-jump-compat-core");
  if (jumpBtn) {
    jumpBtn.addEventListener("click", () => {
      const cid = Number(host.dataset.charId || state.plannerCharId || 0);
      if (cid) hooks.openCompatForCore?.(cid, true);
    });
  }

  const seg = $("planner-skill-mode-seg");
  if (seg) {
    seg.querySelectorAll("button[data-smode]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const nextMode = btn.dataset.smode === "combat" ? "combat" : "score";
        if (!state.online) {
          showNoteUndoToast("离线快照不支持同步全局模式");
          return;
        }
        if (state.plannerPlanMode === nextMode && state.plannerData && state.plannerData.plan_mode === nextMode) {
          return;
        }
        const toggleSeq = ++_planModeToggleSeq;
        const prevMode = state.plannerPlanMode === "combat" ? "combat" : "score";
        const prevTargetPos = state.plannerTargetPos;
        const prevEquipMode = state.plannerMode;

        // 1. 零延迟乐观过渡：滑块、条件子控件与内容柔光同步起动
        state.plannerPlanMode = nextMode;
        state.plannerMode = "score";
        if (nextMode === "score") {
          state.plannerTargetPos = "";
        }
        seg.querySelectorAll("button[data-smode]").forEach((b) => {
          b.classList.toggle("active", b.dataset.smode === nextMode);
        });
        syncSlidingPill(seg);
        syncPlannerSubControls({ modeOverride: nextMode });
        if (hasSubstantialContent($("planner-notes-body"))) setSoftLoading($("planner-notes-body"), true);
        if (hasSubstantialContent($("planner-equips-body"))) setSoftLoading($("planner-equips-body"), true);

        try {
          const resp = await fetch("/api/hud-config", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ skill_mode: nextMode }),
          });
          const data = await resp.json();
          if (toggleSeq !== _planModeToggleSeq) return;
          if (!resp.ok || !data.ok) {
            throw new Error(data.error || `HTTP ${resp.status}`);
          }
          const applied = data.skill_mode === "combat" ? "combat" : "score";
          if (applied !== nextMode) {
            state.plannerPlanMode = applied;
            seg.querySelectorAll("button[data-smode]").forEach((b) => {
              b.classList.toggle("active", b.dataset.smode === applied);
            });
            syncSlidingPill(seg);
            syncPlannerSubControls({ modeOverride: applied });
          }
          await loadPlanner();
          if (toggleSeq !== _planModeToggleSeq) return;
          showNoteUndoToast(applied === "combat" ? "已切实战 · 全局同步" : "已切评分 · 全局同步");
        } catch (err) {
          if (toggleSeq !== _planModeToggleSeq) return;
          // 失败回滚：平滑归位
          state.plannerPlanMode = prevMode;
          state.plannerTargetPos = prevTargetPos;
          state.plannerMode = prevEquipMode;
          seg.querySelectorAll("button[data-smode]").forEach((b) => {
            b.classList.toggle("active", b.dataset.smode === prevMode);
          });
          syncSlidingPill(seg);
          syncPlannerSubControls({ modeOverride: prevMode });
          setSoftLoading($("planner-notes-body"), false);
          setSoftLoading($("planner-equips-body"), false);
          showNoteUndoToast(`切换失败：${err.message}`);
        }
      });
    });
  }
  return true;
}

function renderPlannerBanner(c, opts = {}) {
  const host = $("planner-char-banner");
  if (!host || !c) return;
  const justMounted = _ensurePlannerBannerShell(host);
  const skipAnim = Boolean(justMounted || opts.immediate);
  host.dataset.charId = String(c.id || "");

  const meta = getPlannerCharMeta(c.id) || {};
  const op = opts.offenseProfile || null;
  const curSkillMode = opts.skillMode === "combat" ? "combat" : "score";
  const showSkillMode = !opts.offline;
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

  // 仅当左侧角色信息变化时局部更新，切换评分/实战时不重建头像与文案，零闪烁
  const leftHtml = `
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
  `;
  const pickEl = $("btn-planner-pick-char");
  if (pickEl && (justMounted || leftHtml !== _plannerBannerLeftSig)) {
    _plannerBannerLeftSig = leftHtml;
    pickEl.innerHTML = leftHtml;
    bindStampReplayButtons(pickEl);
  }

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

  // 右侧「回到实时」胶囊平滑展开/收拢
  const backWrap = $("planner-back-live-wrap");
  const backSlot = $("planner-back-live-slot");
  if (backWrap && backSlot) {
    const backSig = showBackToLive && liveInfo ? `${liveInfo.id}:${liveInfo.name}` : "";
    if (showBackToLive && liveInfo && backSig !== _plannerBannerBackSig) {
      _plannerBannerBackSig = backSig;
      backSlot.innerHTML = `<button id="btn-planner-back-live" class="action-btn action-btn-sm action-btn-live" type="button" title="切回实时面板中的当前主力（${esc(liveInfo.name)}）并恢复自动跟随">↺ 回到实时 · ${esc(liveInfo.name)}</button>`;
      const backLiveBtn = $("btn-planner-back-live");
      if (backLiveBtn) {
        backLiveBtn.addEventListener("click", () => {
          const latestLive = getLiveMainCharInfo(state.liveLast);
          if (!latestLive) return;
          state.plannerCharManual = false;
          state.plannerCharId = latestLive.id;
          state.plannerTargetPos = "";
          syncGapActiveHighlight();
          loadPlanner();
        });
      }
    }
    setInlineReveal(backWrap, showBackToLive, { immediate: skipAnim });
  }

  // 全局目标开关（评分 vs 实战）常驻不销毁，仅同步激活态与滑块位置
  const modeWrap = $("planner-skill-mode-wrap");
  const seg = $("planner-skill-mode-seg");
  if (seg && modeWrap) {
    const curActiveBtn = seg.querySelector("button[data-smode].active");
    const needChange = !curActiveBtn || curActiveBtn.dataset.smode !== curSkillMode;
    if (needChange) {
      seg.querySelectorAll("button[data-smode]").forEach((b) => {
        b.classList.toggle("active", b.dataset.smode === curSkillMode);
      });
    }
    setInlineReveal(modeWrap, showSkillMode, {
      immediate: skipAnim,
      onOpen: () => {
        // 已有滑块且刚由用户点击触发时不打断动画；首次挂载或服务端纠偏时同步
        const hasPill = Boolean(seg.querySelector(":scope > .slide-indicator.is-ready"));
        if (!hasPill || justMounted) {
          syncSlidingPill(seg, ".active", { immediate: true });
        } else if (needChange) {
          syncSlidingPill(seg, ".active", { immediate: Boolean(opts.immediate) });
        }
      },
    });
  }

  // 底部 PVP / 心愿提示条纵向平滑展开/收拢，不硬跳横幅高度
  const noteCollapse = $("planner-banner-note-collapse");
  const noteEl = $("planner-banner-note");
  if (noteCollapse && noteEl) {
    if (pvpNote) {
      noteEl.textContent = pvpNote;
    }
    setVerticalCollapse(noteCollapse, Boolean(pvpNote), { immediate: skipAnim });
  }
}

export function renderPlanner(opts = {}) {
  const p = state.plannerData;
  if (!p) return;
  const immediate = Boolean(opts.immediate);
  syncPlannerSubControls({ immediate });
  renderPlannerBannerFromState({ immediate });
  syncGapActiveHighlight();
  renderPlannerNotes({ immediate });
  renderPlannerEquips({ immediate });
}

export function renderPlannerNotes(opts = {}) {
  const p = state.plannerData;
  if (!p) return;
  const host = $("planner-notes-body");
  if (!host) return;
  const tab = state.plannerNoteTab;

  if (tab === "breeder") {
    const ab = p.notes.auto_breeders || {};
    const owned = ab.same_pos_owned || [];
    const fallbackAll = ab.same_pos_all || [];
    const rows = owned.length ? owned : fallbackAll;
    const isAllFallback = !owned.length && fallbackAll.length > 0;
    swapContentSmoothly(host, () => {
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
    }, { immediate: Boolean(opts.immediate) });
    return;
  }

  const ba = (p.notes && p.notes.borrow_availability) || {};
  const activeScope = String(ba.scope || state.plannerBorrowScope || "auto");
  const hasQuota = ba.friend_remaining != null || ba.guild_remaining != null;
  const fRem = ba.friend_remaining;
  const gRem = ba.guild_remaining;
  const fTar = Number(ba.friend_target || 3);
  const gTar = Number(ba.guild_target || 3);
  const fPool = Number(ba.friend_pool_count || 0);
  const gPool = Number(ba.guild_pool_count || 0);
  const hasBorrowPool = !p.notes.is_empty_pool && Number(ba.raw_borrow_count || 0) > 0;

  const renderBorrowScopeBar = () => {
    if (tab !== "borrow" || !hasBorrowPool) return "";
    const fLabel = hasQuota && fRem != null ? `好友 · 剩${fRem}/${fTar}` : `好友 (${fPool})`;
    const gLabel = hasQuota && gRem != null ? `协会 · 剩${gRem}/${gTar}` : `协会 (${gPool})`;
    const pills = [
      { key: "auto", label: "当前可借", title: "按今日好友/协会剩余次数自动筛选（好友用完自动切协会）" },
      { key: "guild", label: gLabel, title: `仅在协会笔记池（${gPool}本）中推荐`, depleted: hasQuota && gRem === 0 },
      { key: "friend", label: fLabel, title: `仅在好友笔记池（${fPool}本）中推荐`, depleted: hasQuota && fRem === 0 },
      { key: "all", label: "全部", title: "忽略今日额度与已借标记，展示全部助战理论顶配" },
    ];
    let noticeText = "";
    if (ba.status === "guild_only") {
      noticeText = `好友今日次数已用完（0/${fTar}），已自动切换为可借的协会笔记（协会剩 ${gRem}/${gTar}）`;
    } else if (ba.status === "friend_only") {
      noticeText = `协会今日次数已用完（0/${gTar}），当前仅在好友池内推荐（好友剩 ${fRem}/${fTar}）`;
    } else if (ba.status === "exhausted") {
      noticeText = `今日借用次数已用完（好友 0/${fTar} · 协会 0/${gTar}），建议切换「纯自备」或点「全部」预览理论顶配`;
    } else if (ba.empty_reason === "no_guild_notes") {
      noticeText = `好友次数已用完，协会剩 ${gRem != null ? `${gRem}/${gTar}` : "有次数"}，但暂未收录协会笔记（在协会助战列表扫码入库后即可自动推荐）`;
    } else if (ba.empty_reason === "no_friend_notes") {
      noticeText = `协会次数已用完，当前尚未收录好友笔记`;
    } else if (ba.empty_reason === "all_borrowed_today") {
      noticeText = `当前可借池内记录的助战笔记今日均已借过，可切换「纯自备」或点「全部」查看`;
    }
    return `
      <div class="planner-borrow-bar" role="group" aria-label="借用渠道筛选">
        <div class="borrow-scope-pills">
          ${pills.map((it) => `
            <button type="button" class="borrow-scope-pill${activeScope === it.key ? " active" : ""}${it.depleted ? " is-depleted" : ""}" data-bscope="${it.key}" title="${esc(it.title)}">${esc(it.label)}</button>
          `).join("")}
        </div>
        ${noticeText ? `<div class="planner-borrow-notice">${esc(noticeText)}</div>` : ""}
      </div>
    `;
  };

  const bindBorrowScopeControls = () => {
    host.querySelectorAll("[data-bscope]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const nextScope = String(btn.dataset.bscope || "auto");
        if (nextScope === (state.plannerBorrowScope || "auto")) return;
        state.plannerBorrowScope = nextScope;
        loadPlanner();
      });
    });
  };

  let combos = tab === "own" ? (p.notes.pure_own_combos || []) : (p.notes.borrow_combos || []);
  let isGenericFallback = false;
  const filteredBorrowEmpty = tab === "borrow" && !combos.length && hasBorrowPool && Boolean(ba.active);
  if (!combos.length && !filteredBorrowEmpty && (p.notes.generic_combos || []).length) {
    combos = p.notes.generic_combos;
    isGenericFallback = true;
  }
  if (!combos.length) {
    swapContentSmoothly(host, () => {
      if (filteredBorrowEmpty) {
        host.innerHTML = renderBorrowScopeBar() + `
          <div class="empty-state planner-borrow-empty">
            <div>当前筛选条件下暂无可借配对</div>
            <div class="planner-borrow-empty-actions">
              <button type="button" class="mini-btn" data-jump-own="1">查看纯自备方案</button>
              <button type="button" class="mini-btn" data-bscope="all">忽略额度看全部</button>
            </div>
          </div>
        `;
        bindBorrowScopeControls();
        const ownBtn = host.querySelector("[data-jump-own]");
        if (ownBtn) {
          ownBtn.addEventListener("click", () => {
            const tabEl = document.querySelector('#planner-note-tab button[data-ntab="own"]');
            if (tabEl) tabEl.click();
          });
        }
      } else {
        host.innerHTML = '<div class="empty-state">当前笔记池暂无可用配对</div>';
      }
    }, { immediate: Boolean(opts.immediate) });
    return;
  }

  const shownCombos = combos.slice(0, 5);
  const isCombat = p.plan_mode === "combat";
  const isCrossPos = Boolean(isCombat && p.is_cross_pos);
  const targetPos = String(p.target_pos || (p.character && p.character.pos) || "").trim();

  const fmtSigned = (val) => {
    const num = Math.round(Number(val || 0));
    return num > 0 ? `+${num}` : String(num);
  };

  const renderPosAptNoteBadge = (n) => {
    if (!isCombat || isGenericFallback || !n || !n.pos_apt_has || !targetPos) return "";
    if (n.pos_apt_known && n.pos_apt_star) {
      return `<span class="badge badge-pos-apt" title="日志实锤带 ${esc(targetPos)} 位置适性 ${n.pos_apt_star}★（单轮触发率 1★10% / 2★22% / 3★35%）">🎯 ${esc(targetPos)}适性 ${n.pos_apt_star}★</span>`;
    }
    return `<span class="badge badge-pos-apt is-front" title="正面视觉识别带 ${esc(targetPos)} 位置适性贴纸，星级未知（按 15% 保守先验计价）">🎯 ${esc(targetPos)}适性</span>`;
  };

  const renderNoteSkillBadge = (n) => {
    if (!isCombat || isGenericFallback || !n || !n.skill_known || !n.skill_primary) return "";
    const sp = n.skill_primary;
    const bonus = Number(sp.eval_bonus || 0);
    const upHint = sp.up_name ? `（含上位金技：${sp.up_name}）` : "";
    const starTxt = sp.star ? ` ${sp.star}★` : "";
    if (sp.passive_synergy) {
      const tip = `笔记技能「${sp.name}」${upHint}与目标角色专属机制直接联动（${sp.passive_label || "被动协同"}），实战等效 ${fmtSigned(bonus)}`;
      return `<span class="badge badge-skill-synergy is-passive" title="${esc(tip)}">⚡ ${esc(sp.name)}${starTxt}</span>`;
    }
    if (bonus >= 10) {
      const tip = `笔记技能「${sp.name}」${upHint}高度契合目标角色实战画像，实战等效 ${fmtSigned(bonus)}`;
      return `<span class="badge badge-skill-synergy is-core" title="${esc(tip)}">✦ ${esc(sp.name)}${starTxt}</span>`;
    }
    if (bonus <= -7) {
      const tip = `笔记技能「${sp.name}」${upHint}与目标角色打法偏错配（三选一时可绕开），实战折减 ${fmtSigned(bonus)}`;
      return `<span class="badge badge-muted" title="${esc(tip)}">${esc(sp.name)} 偏错配</span>`;
    }
    return "";
  };

  const renderPassiveStatBadge = (n) => {
    if (!isCombat || isGenericFallback || !n || !Array.isArray(n.combat_attr_tags)) return "";
    const linked = n.combat_attr_tags.find((t) => String(t).startsWith("被动联动·") || String(t).startsWith("绝技联动·"));
    if (!linked) return "";
    return `<span class="badge badge-passive-stat" title="命中目标角色专属被动/绝技受影响联动属性（实战重加权）">🔗 ${esc(linked)}</span>`;
  };

  const renderBorrowTagBadge = (n) => {
    if (!n.friend) return "";
    const srcShort = String(n.borrow_source_short || "");
    if (srcShort === "协") {
      return `<span class="badge badge-borrow-guild" title="协会助战笔记">协·${esc(n.friend)}</span>`;
    }
    if (srcShort === "友") {
      return `<span class="badge badge-gold badge-borrow-diff" title="好友助战笔记">友·${esc(n.friend)}</span>`;
    }
    if (srcShort === "友·协") {
      return `<span class="badge badge-gold badge-borrow-diff" title="同时在好友与协会列表可见">友协·${esc(n.friend)}</span>`;
    }
    return `<span class="badge badge-gold badge-borrow-diff">借:${esc(n.friend)}</span>`;
  };

  const renderMiniNote = (n, tag) => `
    <div class="note-mini${n.friend ? " is-borrow" : ""}">
      ${avatarHtml(n.head, n.actor_name, "avatar-sm")}
      <div class="note-mini-body">
        <div class="note-mini-title">
          <span>${esc(n.actor_name)}</span>
          ${n.rank ? noteTierBadgeHtml(n.rank, n.score) : '<span class="badge badge-own-quiet">通用搭档</span>'}
          ${n.friend ? renderBorrowTagBadge(n) : `<span class="badge badge-own-quiet">${esc(tag)}</span>`}
          ${renderPosAptNoteBadge(n)}
          ${renderNoteSkillBadge(n)}
          ${renderPassiveStatBadge(n)}
        </div>
        <div class="note-mini-sub">相性 ${n.rel}${n.harmony_bonus ? `+${n.harmony_bonus}` : ""}${n.highlights ? ` · ${esc(n.highlights)}` : (isGenericFallback ? " · 基础关系分" : "")}</div>
      </div>
    </div>
  `;

  const renderSpBadge = (cb) => {
    if (isGenericFallback || !(cb.sp_known_1 || cb.sp_known_2)) return "";
    const s1 = cb.sp_known_1 ? `${cb.sp_star_1}★` : "?";
    const s2 = cb.sp_known_2 ? `${cb.sp_star_2}★` : "?";
    const k1 = String(cb.sp_kind_1 || "");
    const k2 = String(cb.sp_kind_2 || "");
    const hasSnow = k1 === "snow_exp" || k2 === "snow_exp";
    const hasEast = k1 === "superpower" || k2 === "superpower";
    if (hasSnow && !hasEast) {
      return `<span class="badge badge-ice" title="两本笔记『雪原的历练』星级（可获取/升级踏雪游龙，任意等级优先于旧赛季超能力）">❄️ 雪原 ${s1}+${s2}</span>`;
    }
    if (hasSnow && hasEast) {
      const b1 = renderScenarioFactorBadge(k1, cb.sp_known_1 ? cb.sp_star_1 : null, { compact: true });
      const b2 = renderScenarioFactorBadge(k2, cb.sp_known_2 ? cb.sp_star_2 : null, { compact: true });
      return `${b1}${b2}`;
    }
    return `<span class="badge badge-legacy-sp" title="旧赛季东部剧本因子『经理的超能力』，雪原开荒期仅作过渡；有雪原笔记时优先替换">旧·超能力 ${s1}+${s2}</span>`;
  };

  const renderPosOutcomeBadge = (cb) => {
    if (!isCombat || isGenericFallback) return "";
    if (isCrossPos) {
      const pUnlock = Math.round(Number(cb.p_unlock || 0) * 100);
      const pPurple = Math.round(Number(cb.p_purple || 0) * 100);
      if (!cb.pos_apt_count || pUnlock <= 0) {
        return `<span class="badge badge-muted" title="未携带 ${esc(targetPos)} 位置适性笔记，无法解锁该位置上场">解锁 0%</span>`;
      }
      const cls = pUnlock >= 55 ? "badge badge-cross-unlock is-high" : "badge badge-cross-unlock";
      return `<span class="${cls}" title="跨位转练 ${esc(targetPos)}（按实机 56% 2轮 + 44% 3轮混合分布）：至少触发1次变灰解锁 ${pUnlock}%，触发≥2次变紫 ${pPurple}%">🔓 解锁${pUnlock}% · 紫${pPurple}%</span>`;
    }
    const pRain = Math.round(Number(cb.p_rainbow || 0) * 100);
    const pGold = Math.round(Number(cb.p_gold || 0) * 100);
    if (!cb.pos_apt_count) {
      return `<span class="badge badge-muted" title="未携带本位(${esc(targetPos)})位置适性词条，纯靠面板与剧本因子">无本位适性</span>`;
    }
    const cls = pRain >= 15 ? "badge badge-pos-outcome is-high" : "badge badge-pos-outcome";
    const altTag = cb.is_max_rainbow_alt
      ? `<span class="badge badge-rainbow-alt" title="池内高概率双本本位适性冲彩候选，方便毕业凹彩对照">🌈 最高冲彩</span>`
      : "";
    return `<span class="${cls}" title="本位 ${esc(targetPos)} 适性整局期望（56% 2轮 + 44% 3轮）：升彩(+10%全属性) ${pRain}% · 升金(+5%全属性) ${pGold}%">🌈 彩${pRain}% · 金${pGold}%</span>${altTag}`;
  };

  const renderCombatLedger = (cb, idx) => {
    if (!isCombat || isGenericFallback) return "";
    const d = cb.delta_vs_score_top1;
    if (!d) return "";
    if (d.is_same_as_score_top1) {
      return idx === 0 ? `<div class="combo-ledger is-same">与评分最优方案一致</div>` : "";
    }
    if (isCrossPos) {
      const extraBits = [`面板预期 <span>${fmtSigned(d.base_delta)}</span>`];
      if (Math.abs(Number(d.attr_delta || 0)) >= 0.5) extraBits.push(`主属性 <span>${fmtSigned(d.attr_delta)}</span>`);
      if (Math.abs(Number(d.skill_delta || 0)) >= 0.5) extraBits.push(`技能协同 <span>${fmtSigned(d.skill_delta)}</span>`);
      return `<div class="combo-ledger">较评分最优：${extraBits.join(" · ")} · 跨位转练 ${esc(targetPos)} 解锁上场优先</div>`;
    }
    const netNum = Number(d.net_delta || 0);
    const netCls = netNum > 0 ? "is-pos" : netNum < 0 ? "is-neg" : "";
    const parts = [`面板预期 <span>${fmtSigned(d.base_delta)}</span>`];
    if (Math.abs(Number(d.apt_delta || 0)) >= 0.5) parts.push(`适性 <span>${fmtSigned(d.apt_delta)}</span>`);
    if (Math.abs(Number(d.attr_delta || 0)) >= 0.5) parts.push(`主属性 <span>${fmtSigned(d.attr_delta)}</span>`);
    if (Math.abs(Number(d.skill_delta || 0)) >= 0.5) parts.push(`技能协同 <span>${fmtSigned(d.skill_delta)}</span>`);
    return `<div class="combo-ledger">较评分最优：${parts.join(" · ")} → 实战净 <strong class="${netCls}">${fmtSigned(d.net_delta)}</strong></div>`;
  };

  const renderCapSavedBadge = (cb, idx) => {
    if (isGenericFallback) return "";
    const parts = [];
    const saved = Math.round(Number(cb.cap_saved_rank || 0));
    if (saved >= 15) {
      const detail = Array.isArray(cb.dim_saved_detail)
        ? cb.dim_saved_detail.map((d) => `${d.stat_name} +${Math.round(Number(d.saved || 0))}`).join(" · ")
        : "";
      const tip = detail ? `供需截断上限救回明细：${detail}` : "对口上限词条在当前配装与流速下的预期终局 Rank 救回";
      parts.push(`<span class="badge badge-cap-saved" title="${esc(tip)}">顶救+${saved}</span>`);
    }
    if (idx === 0 && cb.snow_exp_count > 0 && Number(cb.snow_floor || 0) > 0) {
      const floorText = `${Number(cb.snow_floor)}雪保底`;
      const tip = cb.snow_policy_label ? `踏雪强化自适应：${cb.snow_policy_label}` : "踏雪强化自适应保底档位";
      parts.push(`<span class="badge badge-quiet" title="${esc(tip)}">${esc(floorText)}</span>`);
    }
    return parts.join("");
  };

  const bannerHtml = isGenericFallback
    ? '<div class="panel-sub" style="margin-bottom:8px">◆ 暂未同步个人笔记池，以下基于全角色关系矩阵给出通用最高契合双搭档参考（优先挑选带对应主属性上限词条的高分笔记）</div>'
    : (isCrossPos
      ? `<div class="panel-sub combo-cross-note">◆ 跨位转练 <strong>${esc(targetPos)}</strong>（原生 ${esc(p.native_pos || "")}）：优先保障解锁上场概率（0→灰），同时兼顾契合度与面板下限</div>`
      : "");

  swapContentSmoothly(host, () => {
    host.innerHTML = renderBorrowScopeBar() + bannerHtml + `<div class="combo-list">${shownCombos.map((cb, idx) => `
      <div class="combo-card${idx === 0 ? " is-top-pick" : ""}${cb.is_max_rainbow_alt ? " is-rainbow-alt" : ""}">
        <div class="combo-head">
          <div class="combo-head-left">
            <span class="badge ${idx === 0 ? "badge-green" : "badge-blue"}">#${idx + 1} 契合 ${cb.total_compat} (${esc(cb.rank_name)})</span>
            <span class="badge badge-quiet">${cb.learn_times}次学 · 期望 ${cb.expected_triggers} 词条</span>
            ${renderSpBadge(cb)}
            ${renderCapSavedBadge(cb, idx)}
            ${renderPosOutcomeBadge(cb)}
          </div>
          <div class="combo-head-right">
            <span class="panel-sub" style="margin:0">${isGenericFallback ? "全图鉴 0★ 基准相性" : `均分 ${cb.avg_note_score} · 匹配上限 +${cb.matched_cap_gain}`}</span>
            <button type="button" class="mini-btn btn-combo-sandbox" data-combo-idx="${idx}" title="将这组笔记直接载入相性查询沙盒进行替换微调">进沙盒 →</button>
          </div>
        </div>
        <div class="combo-pair">
          ${renderMiniNote(cb.note1, isGenericFallback ? "搭档1" : "自备")}
          ${renderMiniNote(cb.note2, isGenericFallback ? "搭档2" : (tab === "own" ? "自备" : "借用"))}
        </div>
        ${renderCombatLedger(cb, idx)}
      </div>
    `).join("")}</div>`;

    bindBorrowScopeControls();
    host.querySelectorAll(".btn-combo-sandbox").forEach((btn) => {
      btn.addEventListener("click", () => {
        const cb = shownCombos[Number(btn.dataset.comboIdx)];
        if (!cb || !p.character) return;
        hooks.openCompatForCombo?.(p.character.id, cb.note1, cb.note2, {
          planMode: p.plan_mode,
          targetPos: p.target_pos,
        });
      });
    });
  }, { immediate: Boolean(opts.immediate) });
}

export function renderPlannerEquips(opts = {}) {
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
    list = eq.bis_loadout || [];
    pat = eq.bis_pattern || {};
  }

  const host = $("planner-equips-body");
  if (!host) return;
  const fallbackHint = ownedEmptyFallback
    ? '<div class="panel-sub" style="margin-bottom:8px">◆ 暂未同步个人自有器材池，以下自动展示全图鉴通用毕业 5 卡方案作为参考</div>'
    : "";
  const activeCapCheck = (!isOwned || ownedEmptyFallback) ? (eq.bis_cap_check || eq.cap_check || {}) : (eq.cap_check || {});
  const capWarnShort = String(activeCapCheck.cap_warning_short || eq.cap_warning_short || "");
  const capWarnTip = capWarnShort && Array.isArray(activeCapCheck.overflow_dims) && activeCapCheck.overflow_dims.length
    ? `${activeCapCheck.overflow_dims.slice(0, 2).map((d) => `${d.stat_name}残余撞顶约${Math.round(Number(d.ov_after_notes || 0))}`).join(" · ")}`
    : "当前配装在现有笔记池下存在高撞顶风险";
  const capWarnBadge = capWarnShort
    ? ` <span class="badge badge-cap-warn" title="${esc(capWarnTip)}">${esc(capWarnShort)}</span>`
    : "";
  const patHtml = (pat && pat.tag) || capWarnBadge
    ? `<div style="margin-bottom:10px;display:flex;flex-wrap:wrap;gap:6px;align-items:center">${pat && pat.tag ? `<span class="badge badge-blue">${esc(pat.tag)}</span>` : ""}${capWarnBadge}</div>`
    : "";
  swapContentSmoothly(host, () => {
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
      const isLamp = Number(it.id) === 11010;
      const isLegacy = Number(it.id) === 11004;
      const lampBadge = isLamp
        ? `<span class="badge badge-ice" title="雪原剧本T0核心协助卡：3★解锁3/6/9建筑九宫格馈赠">❄️ 雪原核心${(it.is_borrow || Number(it.awake_level || 0) >= 3) ? " · 3★馈赠" : ""}</span>`
        : (isLegacy ? '<span class="badge badge-legacy-sp" title="东部老剧本专属协助卡，雪原育成请改带薪火之灯">旧赛季</span>' : "");
      const skillTitle = it.skill_reason || (it.skill_ok ? "金技能对当前球员生效" : "金技能与该球员定位不匹配");
      const warnSuffix = (!it.skill_ok && it.skill_reason) ? ` · ⚠️ ${it.skill_reason}` : "";
      return `
      <div class="equip-row-card ${it.is_borrow ? "borrow" : ""} ${isLamp ? "is-lamp-core" : ""} ${isLegacy ? "is-legacy-equip" : ""}">
        ${equipIcoHtml(it.icon, it.name, "", it.id)}
        <div class="equip-row-info">
          <div class="equip-row-title">
            <span>${esc(it.name)}</span>
            <span class="badge">${esc(it.preferred_training)}</span>
            ${lampBadge}
            ${borrowBadge}
            <span class="badge ${it.skill_ok ? "badge-green" : "badge-red"}" title="${esc(skillTitle)}">${it.skill_ok ? "金技生效" : "金技空转"}</span>
            ${verifyBadge}
          </div>
          <div class="equip-row-sub">${esc(it.skill_name || "")} · ${esc(it.train_match || "")} · ${esc(formatEquipTier(it.community_tier, it.stat_tier, "SSR"))}${esc(extraLendersHint)}${esc(warnSuffix)}</div>
        </div>
      </div>
    `;
    }).join("")}</div>`;
  }, { immediate: Boolean(opts.immediate) });
}
