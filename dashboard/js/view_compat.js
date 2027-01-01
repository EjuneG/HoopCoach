import { POS_ORDER, HARMONY_BONUS_DEFAULT, state, hooks } from "./state.js";
import { $, esc, avatarHtml, isSnowNote, renderScenarioFactorBadge, stripLeadingFactorFromHighlights, noteTierName, noteTierBadgeHtml, noteTierTextColor, syncSlidingPill, triggerTempClass, hasSubstantialContent, setSoftLoading, swapContentSmoothly, bindImeSafeInput, openOverlayA11y, closeOverlayA11y } from "./utils.js";

let _prevSandboxSig = null;
let _pickerCloseTimer = null;
let _pickerTriggerEl = null;
let _lastCompatLiveSig = "";
let _pendingCompatAutoFill = false;
let _pendingCompatCombo = null;
import { apiGet, ensureCompatDataLoaded } from "./api.js";

export function getCompatChar(cid) {
  if (!state.compat || !cid) return null;
  return (state.compat.characters || []).find((c) => Number(c.id) === Number(cid)) || null;
}

function getCompatBorrowChannelLabel(note) {
  if (!note) return "";
  const srcs = Array.isArray(note.borrow_sources) ? note.borrow_sources : [];
  const hasF = srcs.includes("friend");
  const hasG = srcs.includes("guild");
  if (hasF && hasG) return "好友/协会";
  if (hasG) return "协会";
  if (hasF) return "好友";
  return "";
}

function renderCompatBorrowBadge(note) {
  if (!note || !note.friend) return "";
  const ch = getCompatBorrowChannelLabel(note);
  if (ch === "协会") {
    return `<span class="badge badge-borrow-guild" title="协会助战笔记">协会·${esc(note.friend)}</span>`;
  }
  if (ch === "好友") {
    return `<span class="badge badge-gold" title="好友助战笔记">好友·${esc(note.friend)}</span>`;
  }
  if (ch === "好友/协会") {
    return `<span class="badge badge-gold" title="同时在好友与协会列表可见">好友/协会·${esc(note.friend)}</span>`;
  }
  return `<span class="badge badge-gold">借:${esc(note.friend)}</span>`;
}

export function getAllCompatNotes() {
  if (!state.compat) return [];
  return [...(state.compat.own_notes || []), ...(state.compat.borrowed_notes || [])];
}

export function findCompatNoteById(noteId) {
  if (!noteId || !state.compat) return null;
  return getAllCompatNotes().find((n) => String(n.note_id) === String(noteId)) || null;
}

export function getBestNoteForActor(actorId, preferOwn) {
  if (!state.compat) return null;
  const own = (state.compat.own_notes || []).filter((n) => Number(n.actor_id) === Number(actorId));
  const bor = (state.compat.borrowed_notes || []).filter((n) => Number(n.actor_id) === Number(actorId));
  if (preferOwn !== false && own.length) return own[0];
  if (bor.length) return bor[0];
  if (own.length) return own[0];
  return null;
}

export function getRelScore(coreId, partnerId) {
  if (!state.compat || !coreId || !partnerId || Number(coreId) === Number(partnerId)) return 0;
  const row = (state.compat.rel_scores || {})[String(coreId)];
  if (!row) return 0;
  return Number(row[String(partnerId)] || 0);
}

export function normalizeHarmonyStars(raw, maxLen = 6) {
  if (raw === null || raw === undefined || raw === "") return [];
  const arr = [];
  if (Array.isArray(raw)) {
    for (const v of raw) {
      const s = Number(v);
      if (Number.isInteger(s) && s >= 1 && s <= 3) arr.push(s);
    }
  } else if (typeof raw === "number") {
    if (Number.isInteger(raw) && raw >= 1 && raw <= 3) arr.push(raw);
  } else if (typeof raw === "string") {
    for (const tok of raw.split(/[,+/\s]+/)) {
      const s = Number(tok);
      if (Number.isInteger(s) && s >= 1 && s <= 3) arr.push(s);
    }
  }
  arr.sort((a, b) => b - a);
  return arr.slice(0, maxLen);
}

export function getNoteHarmonyStars(note, coreId) {
  if (!note || !coreId) return [];
  const key = String(coreId);
  const he = note.harmony_entries;
  if (he && Object.prototype.hasOwnProperty.call(he, key)) {
    const stars = normalizeHarmonyStars(he[key], 10);
    if (stars.length) return stars;
  }
  const ht = note.harmony_targets || {};
  return normalizeHarmonyStars(ht[key], 10);
}

export function formatHarmonyStars(raw) {
  const stars = normalizeHarmonyStars(raw, 10);
  if (!stars.length) return "0★";
  return stars.map((s) => `${s}★`).join("+");
}

export function getHarmonyBonus(starOrStars) {
  const map = (state.compat && state.compat.rules && state.compat.rules.harmony_bonus_by_star) || HARMONY_BONUS_DEFAULT;
  const stars = normalizeHarmonyStars(starOrStars, 10);
  return stars.reduce((acc, s) => acc + Number(map[String(s)] ?? HARMONY_BONUS_DEFAULT[s] ?? 0), 0);
}

export function charSearchHaystack(c) {
  if (!c) return "";
  return [
    c.short_name,
    c.show_name,
    c.en_name,
    ...(c.aliases || []),
    c.pinyin,
    c.pos,
    c.best_pos,
    c.school,
    ...(c.recommend_train || []),
    ...(c.rec_stats_names || []),
  ].filter(Boolean).join(" ").toLowerCase();
}

export function charMatchesQuery(c, kw) {
  const q = (kw || "").trim().toLowerCase();
  if (!q) return true;
  const hay = charSearchHaystack(c);
  return q.split(/\s+/).every((tok) => hay.includes(tok));
}

export function relBadgeClass(rel) {
  if (rel >= 18) return "rel-s";
  if (rel >= 14) return "rel-a";
  if (rel >= 10) return "rel-b";
  return "rel-c";
}

export function getSlotContribution(coreId, slot) {
  if (!slot || !slot.actorId) {
    return { rel: 0, star: 0, stars: [], starsText: "0★", bonus: 0, total: 0, isSameAsCore: false };
  }
  const aid = Number(slot.actorId);
  const isSame = Number(coreId) === aid;
  const rel = isSame ? 0 : getRelScore(coreId, aid);
  let stars = [];
  if (slot.mode === "note" && slot.note) {
    stars = getNoteHarmonyStars(slot.note, coreId);
  } else {
    stars = Array.isArray(slot.stars) ? normalizeHarmonyStars(slot.stars) : normalizeHarmonyStars(slot.star);
  }
  const star = stars.length ? Math.max(...stars) : 0;
  const bonus = getHarmonyBonus(stars);
  return {
    rel,
    star,
    stars,
    starsText: formatHarmonyStars(stars),
    bonus,
    total: rel + bonus,
    isSameAsCore: isSame,
  };
}

export function evaluateCompatNumbers(totalCompat) {
  const rules = (state.compat && state.compat.rules) || {};
  const levels = rules.harmony_levels || [
    { level: 1, rank_name: "无", min_compatibility_score: 0, inheritance_learn_times: 1 },
    { level: 2, rank_name: "差", min_compatibility_score: 1, inheritance_learn_times: 2 },
    { level: 3, rank_name: "一般", min_compatibility_score: 10, inheritance_learn_times: 3 },
    { level: 4, rank_name: "良", min_compatibility_score: 20, inheritance_learn_times: 4 },
    { level: 5, rank_name: "优", min_compatibility_score: 30, inheritance_learn_times: 5 },
    { level: 6, rank_name: "极", min_compatibility_score: 45, inheritance_learn_times: 5 },
  ];
  const triggers = rules.entry_triggers || [
    { required_compatibility_score: 0, min_triggered_entries: 2, max_triggered_entries: 4 },
    { required_compatibility_score: 5, min_triggered_entries: 3, max_triggered_entries: 5 },
    { required_compatibility_score: 10, min_triggered_entries: 4, max_triggered_entries: 6 },
    { required_compatibility_score: 15, min_triggered_entries: 4, max_triggered_entries: 7 },
    { required_compatibility_score: 20, min_triggered_entries: 4, max_triggered_entries: 8 },
    { required_compatibility_score: 40, min_triggered_entries: 5, max_triggered_entries: 10 },
    { required_compatibility_score: 60, min_triggered_entries: 5, max_triggered_entries: 11 },
  ];

  let curLv = levels[0];
  let nextLv = null;
  for (let i = 0; i < levels.length; i++) {
    if (totalCompat >= Number(levels[i].min_compatibility_score)) {
      curLv = levels[i];
      nextLv = i + 1 < levels.length ? levels[i + 1] : null;
    }
  }
  let curTr = triggers[0];
  for (let i = 0; i < triggers.length; i++) {
    if (totalCompat >= Number(triggers[i].required_compatibility_score)) {
      curTr = triggers[i];
    }
  }
  const learnTimes = Number(curLv.inheritance_learn_times);
  const trigMin = Number(curTr.min_triggered_entries);
  const trigMax = Number(curTr.max_triggered_entries);
  const expected = Number((learnTimes * (trigMin + trigMax) / 2).toFixed(1));
  let tierCls = "tier-none";
  if (totalCompat >= 60) tierCls = "tier-max";
  else if (totalCompat >= 40) tierCls = "tier-great";
  else if (totalCompat >= 30) tierCls = "tier-good";
  else if (totalCompat >= 20) tierCls = "tier-mid";
  else if (totalCompat >= 1) tierCls = "tier-low";

  return {
    totalCompat,
    rankName: curLv.rank_name,
    level: Number(curLv.level),
    learnTimes,
    trigMin,
    trigMax,
    expected,
    nextLv,
    tierCls,
  };
}

export function makeNoteSlot(noteObj) {
  if (!noteObj) return null;
  return {
    actorId: Number(noteObj.actor_id),
    mode: "note",
    star: 0,
    stars: [],
    note: noteObj,
  };
}

export function makeSimSlot(actorId, starOrStars) {
  const stars = normalizeHarmonyStars(starOrStars);
  return {
    actorId: Number(actorId),
    mode: "sim",
    star: stars.length ? Math.max(...stars) : 0,
    stars,
    note: null,
  };
}

export function findBestAutoPairForCore(coreId) {
  if (!state.compat || !coreId) return [null, null];
  const own = (state.compat.own_notes || []).filter((n) => Number(n.actor_id) !== Number(coreId));
  const bor = (state.compat.borrowed_notes || []).filter((n) => Number(n.actor_id) !== Number(coreId));

  const scorePair = (n1, n2) => {
    const c1 = getSlotContribution(coreId, makeNoteSlot(n1));
    const c2 = getSlotContribution(coreId, makeNoteSlot(n2));
    const tot = c1.total + c2.total;
    const ev = evaluateCompatNumbers(tot);
    const tierBonus = tot >= 60 ? 64 + (tot - 60) * 0.15 : tot >= 40 ? 54 + (tot - 40) * 0.15 : tot >= 30 ? 30 + (tot - 30) * 1.8 : tot;
    const avgSc = (Number(n1.score || 0) + Number(n2.score || 0)) / 2;
    return ev.expected * 8 + tierBonus + avgSc * 0.35;
  };

  let best = null;
  let bestVal = -1;
  // 1. 优先尝试 1自备 + 1好友借用
  for (const n1 of own) {
    for (const n2 of bor) {
      if (Number(n1.actor_id) === Number(n2.actor_id)) continue;
      const v = scorePair(n1, n2);
      if (v > bestVal) {
        bestVal = v;
        best = [makeNoteSlot(n1), makeNoteSlot(n2)];
      }
    }
  }
  // 2. 同时对比 2纯自备，若更强或无借用则选纯自备
  for (let i = 0; i < own.length; i++) {
    for (let j = i + 1; j < own.length; j++) {
      if (Number(own[i].actor_id) === Number(own[j].actor_id)) continue;
      const v = scorePair(own[i], own[j]);
      if (v > bestVal) {
        bestVal = v;
        best = [makeNoteSlot(own[i]), makeNoteSlot(own[j])];
      }
    }
  }
  if (best) return best;

  // 3. 空池优雅降级：取全图鉴基础关系分最高的 2 位角色
  const chars = (state.compat.characters || [])
    .filter((c) => Number(c.id) !== Number(coreId))
    .sort((a, b) => getRelScore(coreId, b.id) - getRelScore(coreId, a.id));
  if (chars.length >= 2) {
    return [makeSimSlot(chars[0].id, 0), makeSimSlot(chars[1].id, 0)];
  }
  return [null, null];
}

let _compatLiveSyncInFlight = false;

function getLiveMainCharInfo(liveData = state.liveLast) {
  const edu = liveData && liveData.ok && liveData.edu ? liveData.edu : null;
  const cid = Number(edu && edu.main_char_id);
  const ch = cid ? getCompatChar(cid) : null;
  if (!ch) return null;
  return {
    id: cid,
    name: ch.short_name || String(edu.main_name || cid),
    isRunning: liveData.status === "running_edu",
    isPreEdu: Boolean(edu.is_pre_edu),
  };
}

export function syncCompatCoreFromLive(liveData = state.liveLast, shouldRender = true) {
  if (!state.compat) return false;
  const liveInfo = getLiveMainCharInfo(liveData);
  const liveSig = liveInfo
    ? `${liveInfo.id}:${liveInfo.isRunning ? 1 : 0}:${liveInfo.isPreEdu ? 1 : 0}:${liveInfo.name}`
    : "";
  const liveSigChanged = liveSig !== _lastCompatLiveSig;
  const pickerOpen = Boolean(state.picker && state.picker.open);
  const shouldRefreshSandbox = Boolean(
    shouldRender &&
    state.view === "compat" &&
    state.compatSubMode === "forward" &&
    !pickerOpen &&
    liveSigChanged
  );

  if (!liveInfo) {
    if (!pickerOpen) _lastCompatLiveSig = liveSig;
    if (shouldRefreshSandbox) {
      renderCompatSandbox();
    }
    return false;
  }
  if (state.compatCoreManual) {
    if (!pickerOpen) _lastCompatLiveSig = liveSig;
    if (shouldRefreshSandbox) {
      renderCompatSandbox();
    }
    return false;
  }
  const liveCid = liveInfo.id;
  const changed = Number(state.compatCoreId) !== liveCid;
  if (!changed && (state.compatSlotA || state.compatSlotB)) {
    if (!pickerOpen) _lastCompatLiveSig = liveSig;
    if (shouldRefreshSandbox) {
      renderCompatSandbox();
    }
    return false;
  }
  state.compatCoreId = liveCid;
  const [sA, sB] = findBestAutoPairForCore(liveCid);
  state.compatSlotA = sA;
  state.compatSlotB = sB;
  if (!pickerOpen) {
    _lastCompatLiveSig = liveSig;
    if (shouldRender && state.view === "compat") {
      renderCompatView();
    }
  }
  return changed;
}

function _resolveCompatNoteSlot(n) {
  if (!n || !n.actor_id) return null;
  if (n.note_id) {
    const exact = findCompatNoteById(n.note_id);
    if (exact) return makeNoteSlot(exact);
  }
  const candidates = getAllCompatNotes().filter((x) =>
    Number(x.actor_id) === Number(n.actor_id) &&
    (!n.rank || Number(x.rank) === Number(n.rank)) &&
    (!n.score || Number(x.score) === Number(n.score)) &&
    String(x.friend || "") === String(n.friend || "")
  );
  if (candidates.length) return makeNoteSlot(candidates[0]);
  if (n.rank) {
    const fallbackNote = getBestNoteForActor(n.actor_id, !n.friend);
    if (fallbackNote) return makeNoteSlot(fallbackNote);
  }
  return makeSimSlot(n.actor_id, 0);
}

function _renderCompatLoadingState(msgHtml) {
  const planEl = $("compat-plan-body");
  const slotsEl = $("compat-sandbox-slots");
  const fwdEl = $("compat-forward-body");
  const revEl = $("compat-reverse-body");
  if (planEl) planEl.innerHTML = msgHtml;
  if (slotsEl) slotsEl.innerHTML = msgHtml;
  if (fwdEl) fwdEl.innerHTML = "";
  if (revEl) revEl.innerHTML = msgHtml;
}

function _reconcileCompatSlotsWithPool() {
  if (!state.compat) return;
  for (const key of ["compatSlotA", "compatSlotB"]) {
    const sl = state[key];
    if (sl && sl.mode === "note" && sl.note && sl.note.note_id) {
      const fresh = findCompatNoteById(sl.note.note_id);
      if (fresh) {
        sl.note = fresh;
      } else {
        state[key] = null;
      }
    }
  }
  if (state.compatRevType === "note" && state.compatRevNoteId && !findCompatNoteById(state.compatRevNoteId)) {
    state.compatRevNoteId = "";
  }
}

function _finishEnsureCompatReady() {
  if (!state.compat) return;
  _reconcileCompatSlotsWithPool();
  if (_pendingCompatCombo && Number(_pendingCompatCombo.charId) === Number(state.compatCoreId)) {
    const pending = _pendingCompatCombo;
    _pendingCompatCombo = null;
    _pendingCompatAutoFill = false;
    state.compatTargetPos = pending.targetPos || "";
    state.compatSlotA = _resolveCompatNoteSlot(pending.note1);
    state.compatSlotB = _resolveCompatNoteSlot(pending.note2);
  } else if (_pendingCompatAutoFill) {
    _pendingCompatAutoFill = false;
    const [sA, sB] = findBestAutoPairForCore(state.compatCoreId);
    state.compatSlotA = sA;
    state.compatSlotB = sB;
  }

  // 玩家尚未手动指定主力时，优先尝试自动对齐实时面板里的当前角色
  syncCompatCoreFromLive(state.liveLast, false);
  if (!getCompatChar(state.compatCoreId) && state.compat.characters.length) {
    state.compatCoreId = state.compat.characters[0].id;
  }
  if (!state.compatSlotA && !state.compatSlotB) {
    const [sA, sB] = findBestAutoPairForCore(state.compatCoreId);
    state.compatSlotA = sA;
    state.compatSlotB = sB;
  }
  // 初始化反查默认对象（优先取最高分自备彩笔记）
  if (!state.compatRevNoteId && state.compat.own_notes && state.compat.own_notes.length) {
    state.compatRevType = "note";
    state.compatRevNoteId = state.compat.own_notes[0].note_id;
    state.compatRevActorId = state.compat.own_notes[0].actor_id;
  } else if (!state.compatRevNoteId && state.compat.characters.length) {
    state.compatRevType = "actor";
    state.compatRevActorId = state.compat.characters[0].id;
  }
  renderCompatView();

  // 在线时静默刷新一次 /api/live，确保换局或首开直切相性页也能自动对上最新角色/刷新「回到实时」提示
  if (state.online && !_compatLiveSyncInFlight) {
    _compatLiveSyncInFlight = true;
    apiGet("/api/live").then((d) => {
      state.liveLast = d;
      const navDot = $("nav-live-dot");
      if (navDot) {
        navDot.className = "live-indicator " + (d.status === "running_edu" ? "online" : (d.status === "lobby" || d.status === "settlement") ? "idle" : "");
      }
      hooks.syncPlannerCharFromLive?.(d, state.view === "box");
      syncCompatCoreFromLive(d, state.view === "compat");
    }).catch(() => {}).finally(() => {
      _compatLiveSyncInFlight = false;
    });
  }
}

export function ensureCompatReady(opts = {}) {
  const force = Boolean(opts && opts.force);
  syncCompatModeSeg();
  if (!state.compat || (force && state.online)) {
    if (!state.compat) {
      _renderCompatLoadingState('<div class="empty-state">正在加载全角色相性矩阵…</div>');
    }
    if (!state.online) return;
    ensureCompatDataLoaded({ force }).then((data) => {
      if (data && state.compat) {
        if (state.view === "compat") {
          _finishEnsureCompatReady();
        }
      } else if (!state.compat && state.view === "compat") {
        _renderCompatLoadingState('<div class="empty-state">相性矩阵加载失败，请确认本地服务在线后点击右上角刷新重试。</div>');
      }
    });
    return;
  }
  _finishEnsureCompatReady();
}

export function openCompatForCore(charId, autoFill) {
  _pendingCompatCombo = null;
  state.compatCoreId = Number(charId);
  state.compatCoreManual = true;
  if (autoFill) {
    if (state.compat) {
      _pendingCompatAutoFill = false;
      const [sA, sB] = findBestAutoPairForCore(state.compatCoreId);
      state.compatSlotA = sA;
      state.compatSlotB = sB;
    } else {
      _pendingCompatAutoFill = true;
      state.compatSlotA = null;
      state.compatSlotB = null;
    }
  } else {
    _pendingCompatAutoFill = false;
  }
  state.compatSubMode = "forward";
  syncCompatModeSeg();
  hooks.switchView?.("compat");
  window.scrollTo({ top: 0, behavior: "smooth" });
}

export function openCompatForCombo(charId, note1, note2, opts = {}) {
  _pendingCompatAutoFill = false;
  state.compatCoreId = Number(charId);
  state.compatCoreManual = true;
  state.compatTargetPos = String(opts.targetPos || "").trim().toUpperCase();
  if (state.compat) {
    _pendingCompatCombo = null;
    state.compatSlotA = _resolveCompatNoteSlot(note1);
    state.compatSlotB = _resolveCompatNoteSlot(note2);
  } else {
    _pendingCompatCombo = {
      charId: Number(charId),
      note1,
      note2,
      targetPos: state.compatTargetPos,
    };
    state.compatSlotA = null;
    state.compatSlotB = null;
  }
  state.compatSubMode = "forward";
  syncCompatModeSeg();
  hooks.switchView?.("compat");
  window.scrollTo({ top: 0, behavior: "smooth" });
}

export function openCompatReverseForNote(noteId, actorId) {
  _pendingCompatCombo = null;
  _pendingCompatAutoFill = false;
  state.compatSubMode = "reverse";
  if (noteId) {
    state.compatRevType = "note";
    state.compatRevNoteId = String(noteId);
    if (actorId) state.compatRevActorId = Number(actorId);
  } else if (actorId) {
    state.compatRevType = "actor";
    state.compatRevNoteId = "";
    state.compatRevActorId = Number(actorId);
  }
  state.compatRevData = null;
  syncCompatModeSeg();
  hooks.switchView?.("compat");
  window.scrollTo({ top: 0, behavior: "smooth" });
}

export function syncCompatModeSeg() {
  const rawMode = state.compatSubMode || "plan";
  const mode = (rawMode === "plan" || rawMode === "breed" || rawMode === "forward" || rawMode === "reverse") ? rawMode : "plan";
  if (state.compatSubMode !== mode) {
    state.compatSubMode = mode;
  }
  const seg = $("compat-mode-seg");
  if (seg) {
    seg.querySelectorAll("[data-cmode]").forEach((b) => {
      const isActive = b.dataset.cmode === mode;
      b.classList.toggle("active", isActive);
      b.setAttribute("aria-selected", isActive ? "true" : "false");
    });
    syncSlidingPill(seg, "[data-cmode].active");
  }
  const panes = {
    plan: $("compat-pane-plan"),
    breed: $("compat-pane-breed"),
    forward: $("compat-pane-forward"),
    reverse: $("compat-pane-reverse"),
  };
  Object.entries(panes).forEach(([key, el]) => {
    if (el) el.classList.toggle("active", key === mode);
  });
}

export function openCompatBreedFor(carrierId, targetPos = "", targetIds = []) {
  if (carrierId) state.compatBreedCarrierId = Number(carrierId);
  state.compatBreedTargetPos = String(targetPos || "").trim().toUpperCase();
  state.compatBreedTargetIds = Array.isArray(targetIds)
    ? targetIds.map((x) => Number(x)).filter((x) => x > 0 && x !== Number(carrierId)).slice(0, 2)
    : [];
  state.compatSubMode = "breed";
  renderCompatView();
  window.scrollTo({ top: 0, behavior: "smooth" });
}

export function renderCompatView() {
  syncCompatModeSeg();
  if (!state.compat) return;
  if (state.compatSubMode === "breed") {
    renderNoteBreedingAdvisor();
  } else if (state.compatSubMode === "forward") {
    renderCompatSandbox();
    renderCompatForward();
  } else if (state.compatSubMode === "reverse") {
    renderCompatReverse();
  } else {
    renderNoteFarmingPlan();
  }
}

function getNotePosAptMap(noteObj) {
  if (!noteObj) return {};
  const map = (noteObj.pos_aptitudes && typeof noteObj.pos_aptitudes === "object") ? { ...noteObj.pos_aptitudes } : {};
  const st = String(noteObj.position_sticker || "").replace(/[★☆*]/g, "").trim().toUpperCase();
  if (st && POS_ORDER.includes(st) && !map[st]) {
    const pCfg = (state.compat && state.compat.rules && state.compat.rules.pos_apt) || {};
    map[st] = { star: null, known: false, trig_prob: Number(pCfg.unknown_prior_prob || 0.15) };
  }
  return map;
}

function getNoteCrossPosCodes(noteObj) {
  if (!noteObj) return [];
  if (Array.isArray(noteObj.cross_pos_codes)) return noteObj.cross_pos_codes;
  const nativePos = String(noteObj.pos || (getCompatChar(noteObj.actor_id)?.pos) || "").trim().toUpperCase();
  const map = getNotePosAptMap(noteObj);
  return POS_ORDER.filter((p) => Boolean(map[p]) && (!nativePos || p !== nativePos));
}

function formatPosAptLabel(pcode, apt) {
  if (!pcode) return "";
  if (apt && apt.known && apt.star) return `${pcode} ${apt.star}★`;
  return pcode;
}

function getNotePosAptForPos(noteObj, targetPos) {
  if (!noteObj || !targetPos) return null;
  const map = getNotePosAptMap(noteObj);
  return map[targetPos] || null;
}

function calcCompatPosAptOutcome(slotA, slotB, totalCompat, ev, nativePos, targetPos) {
  const effTarget = String(targetPos || nativePos || "").trim().toUpperCase();
  if (!effTarget) return null;
  const pa1 = slotA && slotA.mode === "note" && slotA.note ? getNotePosAptForPos(slotA.note, effTarget) : null;
  const pa2 = slotB && slotB.mode === "note" && slotB.note ? getNotePosAptForPos(slotB.note, effTarget) : null;
  if (!pa1 && !pa2) return null;

  const pCfg = (state.compat && state.compat.rules && state.compat.rules.pos_apt) || {};
  const roundMix = Array.isArray(pCfg.round_mix) && pCfg.round_mix.length ? pCfg.round_mix : [[2, 0.56], [3, 0.44]];
  const avgTrig = (Number(ev.trigMin || 2) + Number(ev.trigMax || 4)) / 2;
  let mult = 1.0;
  if (totalCompat >= 60) mult = 1.10;
  else if (totalCompat >= 40) mult = 1.06;
  else if (totalCompat >= 30) mult = 1.00;
  else mult = Math.max(0.30, Math.min(1.00, (avgTrig / 7.0) * (Number(ev.learnTimes || 1) / 5.0)));

  const p1 = pa1 ? Math.min(0.95, Number(pa1.trig_prob || 0) * mult) : 0;
  const p2 = pa2 ? Math.min(0.95, Number(pa2.trig_prob || 0) * mult) : 0;
  const step = [(1 - p1) * (1 - p2), p1 * (1 - p2) + (1 - p1) * p2, p1 * p2];
  const mixed = [0, 0, 0, 0, 0, 0, 0];
  for (const [rounds, weight] of roundMix) {
    let dist = [1];
    for (let r = 0; r < rounds; r++) {
      const nxt = new Array(dist.length + 2).fill(0);
      for (let k = 0; k < dist.length; k++) {
        if (!dist[k]) continue;
        nxt[k] += dist[k] * step[0];
        nxt[k + 1] += dist[k] * step[1];
        nxt[k + 2] += dist[k] * step[2];
      }
      dist = nxt;
    }
    for (let k = 0; k < dist.length && k < mixed.length; k++) {
      mixed[k] += weight * dist[k];
    }
  }
  const isCross = Boolean(nativePos && effTarget !== nativePos);
  if (isCross) {
    const pUnlock = mixed.slice(1).reduce((a, b) => a + b, 0);
    const pPurple = mixed.slice(2).reduce((a, b) => a + b, 0);
    return { targetPos: effTarget, isCross: true, pUnlock, pPurple, pa1, pa2 };
  }
  const pGold = mixed[1] || 0;
  const pRainbow = mixed.slice(2).reduce((a, b) => a + b, 0);
  return { targetPos: effTarget, isCross: false, pGold, pRainbow, pa1, pa2 };
}

export function renderCompatSandbox() {
  const core = getCompatChar(state.compatCoreId);
  const slotA = state.compatSlotA;
  const slotB = state.compatSlotB;
  const cA = getSlotContribution(state.compatCoreId, slotA);
  const cB = getSlotContribution(state.compatCoreId, slotB);
  const dupActors = Boolean(slotA && slotB && Number(slotA.actorId) === Number(slotB.actorId));
  const coreNativePos = String((core && core.pos) || "").trim().toUpperCase();
  const sandboxTargetPos = String(state.compatTargetPos || coreNativePos).trim().toUpperCase();

  const renderPartnerSlot = (which, slot, contrib) => {
    const label = which === "A" ? "笔记槽位 A" : "笔记槽位 B";
    if (!slot || !slot.actorId) {
      return `
        <div class="sandbox-slot is-empty" data-slot-key="${which}" data-slot-open="${which}">
          <div class="slot-head">
            <span class="slot-label">${label}</span>
            <span class="badge">空槽</span>
          </div>
          <div class="slot-empty-cta">
            <strong>+ 点击极速选人 / 选笔记</strong>
            <span>支持拼音首字母、位置与真实笔记池</span>
          </div>
        </div>
      `;
    }
    const ch = getCompatChar(slot.actorId);
    const isNote = slot.mode === "note" && slot.note;
    const n = slot.note;
    const warnCls = (contrib.isSameAsCore || dupActors) ? "is-warn" : "";
    const noteTag = isNote
      ? (n.friend ? renderCompatBorrowBadge(n) : '<span class="badge badge-purple">自备</span>')
      : '<span class="badge">自由模拟</span>';
    const scoreTag = isNote ? noteTierBadgeHtml(n.rank, n.score) : "";
    const paInfo = isNote ? getNotePosAptForPos(n, sandboxTargetPos) : null;
    const posAptTag = paInfo
      ? (paInfo.known && paInfo.star
        ? `<span class="badge badge-pos-apt">🎯 ${esc(sandboxTargetPos)}适性 ${paInfo.star}★</span>`
        : `<span class="badge badge-pos-apt is-front">🎯 ${esc(sandboxTargetPos)}适性</span>`)
      : "";

    const simStars = isNote ? [] : normalizeHarmonyStars(Array.isArray(slot.stars) ? slot.stars : slot.star);
    const simBonus = getHarmonyBonus(simStars);
    const simAtLimit = simStars.length >= 6;
    const footerHtml = isNote
      ? `
        <div class="slot-footer">
          <span style="font-size:11.5px;color:${contrib.bonus > 0 ? "var(--gold-text)" : "var(--text-dim)"}">
            ${contrib.bonus > 0 ? `★ 命中主力契合 ${esc(contrib.starsText)} (+${contrib.bonus})` : "无当前主力专属契合"}
          </span>
          <div style="display:flex;gap:4px">
            <button class="mini-btn" type="button" data-slot-tosim="${which}" title="切换为自由叠加多条契合模拟">切模拟</button>
            <button class="mini-btn" type="button" data-slot-clear="${which}" title="清空该槽位">×</button>
          </div>
        </div>
      `
      : `
        <div class="slot-footer slot-footer-multi">
          <div class="harmony-multi-ctrl">
            <div class="star-pills">
              ${[1, 2, 3].map((st) => {
                const b = getHarmonyBonus(st);
                return `<button type="button" class="star-pill star-pill-add" data-slot-add-star="${which}:${st}" ${simAtLimit ? "disabled" : ""} title="叠加一条 ${st}★ 专属契合 (+${b})">+${st}★</button>`;
              }).join("")}
            </div>
            <div class="harmony-chip-bar">
              ${simStars.length
                ? `${simStars.map((st, idx) => `<button type="button" class="harmony-chip" data-slot-rm-star="${which}:${idx}" title="点击移除该条 ${st}★ 契合">${st}★<span>×</span></button>`).join("")}<span class="harmony-chip-sum">+${simBonus}</span>${simStars.length >= 2 ? `<button type="button" class="mini-btn harmony-clear-btn" data-slot-clear-stars="${which}" title="清空全部契合词条">清空</button>` : ""}`
                : '<span class="harmony-chip-empty">未加契合（点左侧可叠加）</span>'}
            </div>
          </div>
          <button class="mini-btn" type="button" data-slot-clear="${which}" title="清空该槽位">×</button>
        </div>
      `;

    return `
      <div class="sandbox-slot ${warnCls}" data-slot-key="${which}">
        <div class="slot-head">
          <span class="slot-label">${label}</span>
          <div style="display:flex;align-items:center;gap:6px">
            <span class="badge ${contrib.total >= 18 ? "badge-green" : contrib.total >= 14 ? "badge-blue" : ""}">贡献 +${contrib.total}</span>
            <button class="mini-btn" type="button" data-slot-open="${which}">换人/笔记</button>
          </div>
        </div>
        <div class="slot-main" data-slot-open="${which}">
          ${avatarHtml(ch ? ch.head : (n ? n.head : ""), ch ? ch.short_name : "", "avatar")}
          <div class="slot-main-info">
            <div class="slot-char-name">
              <span>${esc(ch ? ch.short_name : (n ? n.actor_name : slot.actorId))}</span>
              ${ch ? `<span class="badge">${esc(ch.pos)}</span>` : ""}
              ${noteTag}
              ${scoreTag}
              ${isNote ? renderScenarioFactorBadge(n.sp_kind, n.sp_star, { compact: true }) : ""}
              ${posAptTag}
            </div>
            <div class="slot-char-sub">
              ${contrib.isSameAsCore ? '<span style="color:var(--red)">▲ 与主力同名，基础关系分为 0</span>' : `基础关系 +${contrib.rel}${contrib.bonus ? ` · 契合 +${contrib.bonus}` : ""}`}
              ${isNote && n.highlights ? (() => { const cl = stripLeadingFactorFromHighlights(n.highlights, n.sp_kind); return cl ? ` · ${esc(cl)}` : ""; })() : ""}
            </div>
          </div>
        </div>
        ${footerHtml}
      </div>
    `;
  };

  const liveInfo = getLiveMainCharInfo(state.liveLast);
  const isLiveCurrent = Boolean(core && liveInfo && liveInfo.id === Number(core.id));
  const showBackToLive = Boolean(core && liveInfo && liveInfo.id !== Number(core.id));

  const coreHtml = core ? `
    <div class="sandbox-slot is-core" data-slot-key="core">
      <div class="slot-head">
        <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">
          <span class="slot-label">目标主力</span>
          ${isLiveCurrent ? `<span class="badge badge-live" title="已自动对齐当前实时面板中的育成主力">● ${liveInfo.isRunning ? "实时对局" : liveInfo.isPreEdu ? "备战选人" : "最近对局"}</span>` : ""}
        </div>
        <div style="display:flex;align-items:center;gap:5px">
          ${showBackToLive ? `<button class="mini-btn is-live" type="button" id="btn-compat-back-live" title="切回实时面板中的当前主力（${esc(liveInfo.name)}）并恢复自动跟随">↺ ${esc(liveInfo.name)}</button>` : ""}
          <button class="mini-btn active" type="button" data-slot-open="core">▸ 换主力</button>
        </div>
      </div>
      <div class="slot-main" data-slot-open="core">
        ${avatarHtml(core.head, core.short_name, "avatar-lg")}
        <div class="slot-main-info">
          <div class="slot-char-name">
            <span>${esc(core.short_name)}</span>
            <span class="badge badge-blue">${esc(core.pos)}</span>
            ${core.owned ? '<span class="badge badge-green">已拥有</span>' : '<span class="badge">图鉴</span>'}
          </div>
          <div class="slot-char-sub">${esc(core.school || "—")} · 主练：${esc((core.recommend_train || []).join("/") || "—")}</div>
        </div>
      </div>
      <div class="slot-footer">
        <span style="font-size:11.5px;color:var(--text-muted)">历史最高 ${core.best_rank ? core.best_rank.toLocaleString() : "—"} · ${core.has_rainbow_note ? "已有彩笔记" : core.best_own_note_rank ? `最高 ${esc(noteTierName(core.best_own_note_rank))} ${core.best_own_note_score}` : "无自备笔记"}</span>
        <div style="display:flex;gap:5px;flex-wrap:wrap">
          <button class="mini-btn" type="button" id="btn-compat-goto-reverse" title="切换到单卡反查，看 TA 的笔记能激活谁">反查 TA →</button>
          <button class="mini-btn" type="button" id="btn-compat-goto-planner">配装参谋 →</button>
        </div>
      </div>
    </div>
  ` : "";

  $("compat-sandbox-slots").innerHTML = `
    ${coreHtml}
    <div class="compat-arrow" aria-hidden="true">←</div>
    ${renderPartnerSlot("A", slotA, cA)}
    ${renderPartnerSlot("B", slotB, cB)}
  `;

  const curSig = {
    core: core ? Number(core.id) : 0,
    A: slotA ? `${slotA.mode}:${slotA.actorId}:${slotA.note ? slotA.note.note_id : ""}:${(slotA.stars || []).join(",") || slotA.star || 0}` : "",
    B: slotB ? `${slotB.mode}:${slotB.actorId}:${slotB.note ? slotB.note.note_id : ""}:${(slotB.stars || []).join(",") || slotB.star || 0}` : "",
  };
  if (_prevSandboxSig) {
    for (const k of ["core", "A", "B"]) {
      if (_prevSandboxSig[k] !== curSig[k]) {
        const slotEl = $("compat-sandbox-slots").querySelector(`[data-slot-key="${k}"]`);
        if (slotEl) triggerTempClass(slotEl, "is-popping", 300);
      }
    }
  }
  const prevLevel = _prevSandboxSig ? _prevSandboxSig.level : null;
  _prevSandboxSig = { ...curSig, level: null };

  // 绑定沙盒槽位交互
  $("compat-sandbox-slots").querySelectorAll("[data-slot-open]").forEach((el) => {
    el.addEventListener("click", (e) => {
      e.stopPropagation();
      const target = el.dataset.slotOpen;
      if (target === "core") {
        openQuickPicker({
          target: "core",
          title: "选择目标主力",
          allowNotes: false,
          currentId: state.compatCoreId,
          onPick: (picked) => {
            state.compatCoreId = Number(picked.char.id);
            state.compatCoreManual = true;
            state.compatTargetPos = "";
            renderCompatView();
          },
        });
      } else {
        openQuickPicker({
          target,
          title: `为【${core ? core.short_name : "主力"}】选择笔记槽位 ${target}`,
          allowNotes: true,
          coreForRel: state.compatCoreId,
          onPick: (picked) => {
            const newSlot = picked.type === "note" ? makeNoteSlot(picked.note) : makeSimSlot(picked.char.id, 0);
            if (target === "A") state.compatSlotA = newSlot;
            else state.compatSlotB = newSlot;
            renderCompatView();
          },
        });
      }
    });
  });

  $("compat-sandbox-slots").querySelectorAll("[data-slot-add-star]").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      const [which, stStr] = btn.dataset.slotAddStar.split(":");
      const st = Number(stStr);
      const sl = which === "A" ? state.compatSlotA : state.compatSlotB;
      if (!sl || !(st >= 1 && st <= 3)) return;
      const cur = normalizeHarmonyStars(Array.isArray(sl.stars) ? sl.stars : sl.star);
      if (cur.length >= 6) return;
      const next = normalizeHarmonyStars([...cur, st]);
      sl.stars = next;
      sl.star = next.length ? Math.max(...next) : 0;
      renderCompatView();
    });
  });

  $("compat-sandbox-slots").querySelectorAll("[data-slot-rm-star]").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      const [which, idxStr] = btn.dataset.slotRmStar.split(":");
      const idx = Number(idxStr);
      const sl = which === "A" ? state.compatSlotA : state.compatSlotB;
      if (!sl) return;
      const cur = normalizeHarmonyStars(Array.isArray(sl.stars) ? sl.stars : sl.star);
      if (idx >= 0 && idx < cur.length) {
        cur.splice(idx, 1);
        sl.stars = cur;
        sl.star = cur.length ? Math.max(...cur) : 0;
        renderCompatView();
      }
    });
  });

  $("compat-sandbox-slots").querySelectorAll("[data-slot-clear-stars]").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      const which = btn.dataset.slotClearStars;
      const sl = which === "A" ? state.compatSlotA : state.compatSlotB;
      if (!sl) return;
      sl.stars = [];
      sl.star = 0;
      renderCompatView();
    });
  });

  $("compat-sandbox-slots").querySelectorAll("[data-slot-tosim]").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      const which = btn.dataset.slotTosim;
      const sl = which === "A" ? state.compatSlotA : state.compatSlotB;
      if (sl) {
        const curStars = getSlotContribution(state.compatCoreId, sl).stars;
        const next = makeSimSlot(sl.actorId, curStars);
        if (which === "A") state.compatSlotA = next;
        else state.compatSlotB = next;
        renderCompatView();
      }
    });
  });

  $("compat-sandbox-slots").querySelectorAll("[data-slot-clear]").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      if (btn.dataset.slotClear === "A") state.compatSlotA = null;
      else state.compatSlotB = null;
      renderCompatView();
    });
  });

  const gotoReverse = $("btn-compat-goto-reverse");
  if (gotoReverse && core) {
    gotoReverse.addEventListener("click", (e) => {
      e.stopPropagation();
      const bestNote = getBestNoteForActor(core.id, true);
      openCompatReverseForNote(bestNote ? bestNote.note_id : "", core.id);
    });
  }

  const backLiveBtn = $("btn-compat-back-live");
  if (backLiveBtn && liveInfo) {
    backLiveBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      state.compatCoreManual = false;
      state.compatCoreId = liveInfo.id;
      const [sA, sB] = findBestAutoPairForCore(liveInfo.id);
      state.compatSlotA = sA;
      state.compatSlotB = sB;
      renderCompatView();
    });
  }

  const gotoPlanner = $("btn-compat-goto-planner");
  if (gotoPlanner && core) {
    gotoPlanner.addEventListener("click", (e) => {
      e.stopPropagation();
      hooks.openPlannerForChar?.(core.id, { manual: true, scrollTop: true });
    });
  }

  // 渲染实时计算结果仪表条
  const relTotal = cA.rel + cB.rel;
  const bonusTotal = cA.bonus + cB.bonus;
  const totalCompat = relTotal + bonusTotal;
  const ev = evaluateCompatNumbers(totalCompat);
  const pct = Math.min(100, Math.round((totalCompat / 65) * 100));
  const posOut = calcCompatPosAptOutcome(slotA, slotB, totalCompat, ev, coreNativePos, sandboxTargetPos);
  const posOutBadgeHtml = posOut
    ? (posOut.isCross
      ? `<span class="badge badge-cross-unlock" title="跨位转练 ${esc(posOut.targetPos)}（56% 2轮 + 44% 3轮混合分布）">🔓 ${esc(posOut.targetPos)} 解锁${Math.round(posOut.pUnlock * 100)}% · 紫${Math.round(posOut.pPurple * 100)}%</span>`
      : `<span class="badge badge-pos-outcome" title="本位 ${esc(posOut.targetPos)} 适性整局期望（56% 2轮 + 44% 3轮混合分布）">🌈 ${esc(posOut.targetPos)} 彩${Math.round(posOut.pRainbow * 100)}% · 金${Math.round(posOut.pGold * 100)}%</span>`)
    : "";

  const ticks = [
    { v: 10, lbl: "10 一般" },
    { v: 20, lbl: "20 良" },
    { v: 30, lbl: "30 优·5次" },
    { v: 40, lbl: "40 满档" },
    { v: 45, lbl: "45 极" },
    { v: 60, lbl: "60 隐藏" },
  ];

  let hintCls = "";
  let hintText = "";
  if (dupActors) {
    hintCls = "is-warn";
    hintText = "▲ 槽位 A 与槽位 B 为同一名角色：游戏内开局不能同时装备两本同一角色的主笔记，请替换其中一个槽位。";
  } else if (cA.isSameAsCore || cB.isSameAsCore) {
    hintCls = "is-warn";
    hintText = "▲ 携带与育成主力同名的笔记时，该笔记的基础关系分按规则记为 0 分（专属契合词条仍正常加分）。";
  } else if (!slotA || !slotB) {
    hintText = "◆ 点击下方搭档列表中的任意角色即可补齐双槽位，实时查看总相性与词条触发期望。";
  } else if (totalCompat >= 60) {
    hintCls = "is-max";
    hintText = `★ 已突破 60 分隐藏档！每次继承触发 5～11 条词条（全场 5 次期望 ${ev.expected} 条）。`;
  } else if (totalCompat >= 40) {
    hintCls = "is-great";
    hintText = `◆ 已达 40 分满词条档（40～59 分均为 5 次继承 × 单次 5～10 条${totalCompat < 45 ? "，与 45 分『极』实机词条收益完全一致" : ""}，无需为凑虚分牺牲核心属性上限；距 60 隐藏档差 ${60 - totalCompat} 分）。`;
  } else if (totalCompat >= 30) {
    hintText = `◆ 已达 30 分「优」并拉满 5 次继承！再补 ${40 - totalCompat} 分可升至 40 分满档（单次 4～8 → 5～10 条，多出 1 条 2★/3★ 专属契合即可跨档）。`;
  } else {
    hintText = `▸ 距 30 分「优」（满 5 次继承）还差 ${30 - totalCompat} 分；可在下方搭档列表按关系分挑选高相性搭档。`;
  }

  $("compat-result-bar").innerHTML = `
    <div class="compat-result-top">
      <div class="compat-score-block">
        <span class="compat-score-num num">${totalCompat}</span>
        <span style="font-size:13px;color:var(--text-muted)">总相性分</span>
        <span class="compat-tier-badge ${ev.tierCls}">${esc(ev.rankName)} · Lv.${ev.level}</span>
        <span class="badge badge-blue">继承 ${ev.learnTimes} 次</span>
        <span class="badge">单次 ${ev.trigMin}～${ev.trigMax} 词条</span>
        <span class="badge badge-green">全场期望 ${ev.expected} 条</span>
        ${posOutBadgeHtml}
      </div>
      <div class="compat-formula-row num">
        <span>基础关系 <strong>${cA.rel} + ${cB.rel} = ${relTotal}</strong></span>
        <span>·</span>
        <span>专属契合 <strong>+${cA.bonus} + ${cB.bonus} = +${bonusTotal}</strong></span>
      </div>
    </div>

    <div class="compat-meter-wrap">
      <div class="compat-meter-track">
        <div class="compat-meter-fill" style="width:${pct}%"></div>
      </div>
      <div class="compat-meter-ticks">
        ${ticks.map((tk) => `
          <span class="compat-meter-tick ${totalCompat >= tk.v ? "reached" : ""}" style="left:${Math.min(96, Math.round((tk.v / 65) * 100))}%">${tk.lbl}</span>
        `).join("")}
      </div>
    </div>

    <div class="compat-hint-banner ${esc(hintCls)}">${esc(hintText)}</div>
  `;
  if (_prevSandboxSig) {
    _prevSandboxSig.level = ev.level;
    if (prevLevel !== null && ev.level !== prevLevel && totalCompat >= 30) {
      triggerTempClass($("compat-result-bar"), "is-tier-pop", 280);
    }
  }
}

function renderCompatForwardGrid() {
  const core = getCompatChar(state.compatCoreId);
  const gridHost = $("compat-fwd-grid-host");
  if (!gridHost || !core || !state.compat) return;

  const slotAId = state.compatSlotA ? Number(state.compatSlotA.actorId) : 0;
  const slotBId = state.compatSlotB ? Number(state.compatSlotB.actorId) : 0;

  const partners = (state.compat.characters || [])
    .filter((c) => Number(c.id) !== Number(core.id))
    .map((c) => ({
      ...c,
      rel: getRelScore(core.id, c.id),
      revRel: getRelScore(c.id, core.id),
      samePos: Boolean(core.pos && c.pos === core.pos),
      hasAnyNote: c.own_note_count > 0 || c.borrow_note_count > 0,
    }))
    .filter((c) => {
      if (state.compatFwdPos === "SAME" && !c.samePos) return false;
      if (state.compatFwdPos !== "ALL" && state.compatFwdPos !== "SAME" && c.pos !== state.compatFwdPos) return false;
      if (state.compatFwdOnlyOwned && !c.owned) return false;
      if (state.compatFwdOnlyHasNote && !c.hasAnyNote) return false;
      if (state.compatFwdSearch && !charMatchesQuery(c, state.compatFwdSearch)) return false;
      return true;
    })
    .sort((a, b) => b.rel - a.rel || Number(b.owned) - Number(a.owned) || b.best_own_note_score - a.best_own_note_score || a.id - b.id);

  gridHost.innerHTML = partners.length ? `
    <div class="compat-partner-grid">
      ${partners.map((p) => {
        const inA = p.id === slotAId;
        const inB = p.id === slotBId;
        const cardCls = inA ? "in-slot-a" : inB ? "in-slot-b" : "";
        const noteBadge = p.has_rainbow_note
          ? `<span class="badge badge-purple">彩 ${p.best_own_note_score}</span>`
          : p.best_own_note_rank
          ? `<span class="badge">自备 ${p.best_own_note_score}</span>`
          : "";
        const borBadge = p.best_borrow_score
          ? `<span class="badge badge-gold">借 ${p.best_borrow_score}</span>`
          : "";
        return `
          <div class="partner-card ${cardCls}" data-partner-cid="${p.id}">
            <div class="partner-card-top">
              ${avatarHtml(p.head, p.short_name, "avatar")}
              <div class="partner-card-meta">
                <div class="partner-card-name">
                  <span>${esc(p.short_name)}</span>
                  <span class="badge">${esc(p.pos)}</span>
                  ${p.owned ? '<span style="color:var(--green);font-size:11px" title="已拥有角色">★</span>' : ""}
                </div>
                <div class="partner-card-sub" title="练${esc(p.short_name)}时带${esc(core.short_name)}笔记的基础关系 +${p.revRel}">${esc(p.school || "—")} · 反喂 +${p.revRel}</div>
              </div>
              <span class="partner-rel-badge ${relBadgeClass(p.rel)}" title="对${esc(core.short_name)}基础关系分">+${p.rel}</span>
            </div>
            <div class="partner-card-foot">
              <div class="partner-badges">
                ${p.samePos ? '<span class="badge badge-blue">原生同位</span>' : ""}
                ${noteBadge}
                ${borBadge}
              </div>
              <div class="partner-card-actions">
                <button type="button" class="mini-btn ${inA ? "active" : ""}" data-put-slot="A:${p.id}">${inA ? "已在A" : "+槽A"}</button>
                <button type="button" class="mini-btn ${inB ? "active" : ""}" data-put-slot="B:${p.id}">${inB ? "已在B" : "+槽B"}</button>
              </div>
            </div>
          </div>
        `;
      }).join("")}
    </div>
  ` : '<div class="empty-state">当前筛选条件下无匹配搭档，可清空搜索或取消勾选筛选</div>';

  const assignPartnerToSlot = (which, cid) => {
    const bestN = getBestNoteForActor(cid, which === "A");
    const newSlot = bestN ? makeNoteSlot(bestN) : makeSimSlot(cid, 0);
    if (which === "A") state.compatSlotA = newSlot;
    else state.compatSlotB = newSlot;
    renderCompatView();
  };

  gridHost.querySelectorAll("[data-put-slot]").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      const [which, cidStr] = btn.dataset.putSlot.split(":");
      assignPartnerToSlot(which, Number(cidStr));
    });
  });

  gridHost.querySelectorAll(".partner-card[data-partner-cid]").forEach((card) => {
    card.addEventListener("click", () => {
      const cid = Number(card.dataset.partnerCid);
      if (cid === slotAId || cid === slotBId) return;
      const target = !state.compatSlotA ? "A" : !state.compatSlotB ? "B" : "B";
      assignPartnerToSlot(target, cid);
    });
  });
}

export function renderCompatForward() {
  const core = getCompatChar(state.compatCoreId);
  const host = $("compat-forward-body");
  const titleEl = $("compat-forward-title");
  const subEl = $("compat-forward-sub");
  if (!host) return;
  if (!core || !state.compat) {
    delete host.dataset.fwdShellReady;
    host.innerHTML = '<div class="empty-state">暂无角色数据</div>';
    return;
  }
  if (titleEl) titleEl.textContent = `谁最搭【${core.short_name}】`;
  if (subEl) subEl.textContent = `按对【${core.short_name}】的基础关系分降序，点击卡片智能填入上方槽位 A/B；每日 3 把托管优先选【原生同位】亲本`;

  const posFilters = [
    { key: "ALL", label: "全部" },
    { key: "SAME", label: `★原生同位 (${core.pos})` },
    ...POS_ORDER.map((p) => ({ key: p, label: p })),
  ];

  // 搜索框与筛选外壳仅首次挂载，后续重绘只更新下方网格，确保输入与中文 IME 不被销毁打断
  if (host.dataset.fwdShellReady !== "1" || !$("compat-fwd-search") || !$("compat-fwd-grid-host")) {
    host.dataset.fwdShellReady = "1";
    host.innerHTML = `
      <div class="compat-filter-bar">
        <div class="pill-group" id="compat-fwd-pos-pills"></div>
        <div class="head-controls">
          <input id="compat-fwd-search" class="ctrl-input" type="search" value="${esc(state.compatFwdSearch)}" placeholder="搜角色 / 拼音(lgs) / 学校…" />
          <label class="chk-pill"><input type="checkbox" id="compat-fwd-owned" ${state.compatFwdOnlyOwned ? "checked" : ""} /><span>仅已拥有</span></label>
          <label class="chk-pill"><input type="checkbox" id="compat-fwd-hasnote" ${state.compatFwdOnlyHasNote ? "checked" : ""} /><span>有自备/借用笔记</span></label>
        </div>
      </div>
      <div id="compat-fwd-grid-host"></div>
    `;

    const sInput = $("compat-fwd-search");
    if (sInput) {
      bindImeSafeInput(sInput, (val) => {
        state.compatFwdSearch = val;
        renderCompatForwardGrid();
      });
    }
    const ownChk = $("compat-fwd-owned");
    if (ownChk) {
      ownChk.addEventListener("change", (e) => {
        state.compatFwdOnlyOwned = e.target.checked;
        renderCompatForwardGrid();
      });
    }
    const noteChk = $("compat-fwd-hasnote");
    if (noteChk) {
      noteChk.addEventListener("change", (e) => {
        state.compatFwdOnlyHasNote = e.target.checked;
        renderCompatForwardGrid();
      });
    }
  } else {
    const sInput = $("compat-fwd-search");
    if (sInput && document.activeElement !== sInput && sInput.value !== state.compatFwdSearch) {
      sInput.value = state.compatFwdSearch;
    }
    const ownChk = $("compat-fwd-owned");
    if (ownChk) ownChk.checked = Boolean(state.compatFwdOnlyOwned);
    const noteChk = $("compat-fwd-hasnote");
    if (noteChk) noteChk.checked = Boolean(state.compatFwdOnlyHasNote);
  }

  const posPillsEl = $("compat-fwd-pos-pills");
  if (posPillsEl) {
    posPillsEl.innerHTML = posFilters
      .map((f) => `<button type="button" class="filter-pill ${state.compatFwdPos === f.key ? "active" : ""}" data-fwd-pos="${f.key}">${esc(f.label)}</button>`)
      .join("");
    posPillsEl.querySelectorAll("[data-fwd-pos]").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.compatFwdPos = btn.dataset.fwdPos;
        posPillsEl.querySelectorAll("[data-fwd-pos]").forEach((b) => {
          b.classList.toggle("active", b.dataset.fwdPos === state.compatFwdPos);
        });
        renderCompatForwardGrid();
      });
    });
  }

  renderCompatForwardGrid();
}

export function computeReverseActivationOffline() {
  if (!state.compat) return null;
  const isReal = state.compatRevType === "note" && state.compatRevNoteId;
  const realNote = isReal ? findCompatNoteById(state.compatRevNoteId) : null;
  const aid = realNote ? Number(realNote.actor_id) : Number(state.compatRevActorId);
  const ch = getCompatChar(aid);
  if (!ch) return null;

  const revStars = normalizeHarmonyStars(Array.isArray(state.compatRevStars) && state.compatRevStars.length ? state.compatRevStars : state.compatRevStar);
  const targetPosMap = realNote ? getNotePosAptMap(realNote) : {};
  const targetCrossCodes = realNote ? getNoteCrossPosCodes(realNote) : [];
  const targetNote = realNote ? {
    ...realNote,
    pos_aptitudes: targetPosMap,
    cross_pos_codes: targetCrossCodes,
    is_cross_pos_note: targetCrossCodes.length > 0,
  } : {
    note_id: `virtual_${aid}_${revStars.join("_") || "0"}`,
    actor_id: aid,
    actor_name: ch.short_name,
    pos: ch.pos,
    head: ch.head,
    rank: 0,
    score: 0,
    friend: "",
    position_sticker: "",
    pos_aptitudes: {},
    cross_pos_codes: [],
    is_cross_pos_note: false,
    harmony_targets: {},
    harmony_entries: {},
    harmony_str: revStars.length ? `假设全角色 ${formatHarmonyStars(revStars)}(+${getHarmonyBonus(revStars)})` : "0★ 基础关系分",
    highlights: "离线虚拟角色单卡推演",
  };

  const isTargetOwn = !realNote || realNote.source === "own";
  const ownPartners = (state.compat.own_notes || []).filter((n) => Number(n.actor_id) !== aid);
  const borPartners = (state.compat.borrowed_notes || []).filter((n) => Number(n.actor_id) !== aid);

  const calcList = (partners, minScore) => {
    const out = [];
    for (const c of state.compat.characters || []) {
      if (Number(c.id) === aid) continue;
      let best = null;
      for (const p of partners) {
        if (Number(p.actor_id) === Number(c.id)) continue;
        const r1 = getRelScore(c.id, aid);
        const stars1 = realNote ? getNoteHarmonyStars(realNote, c.id) : revStars;
        const s1 = stars1.length ? Math.max(...stars1) : 0;
        const b1 = getHarmonyBonus(stars1);
        const r2 = getRelScore(c.id, p.actor_id);
        const stars2 = getNoteHarmonyStars(p, c.id);
        const s2 = stars2.length ? Math.max(...stars2) : 0;
        const b2 = getHarmonyBonus(stars2);
        const tot = r1 + b1 + r2 + b2;
        const avgSc = (Number(targetNote.score || 0) + Number(p.score || 0)) / 2;
        if (!best || tot > best.total_compat || (tot === best.total_compat && avgSc > best.avg_note_score)) {
          const ev = evaluateCompatNumbers(tot);
          const matchedApt = c.pos ? (targetPosMap[c.pos] || null) : null;
          best = {
            char_id: c.id,
            char_name: c.short_name,
            pos: c.pos,
            head: c.head,
            owned: c.owned,
            matches_target_native_pos: Boolean(matchedApt),
            matches_cross_pos_apt: Boolean(c.pos && targetCrossCodes.includes(c.pos)),
            matched_pos_apt: matchedApt,
            total_compat: tot,
            rank_name: ev.rankName,
            level: ev.level,
            learn_times: ev.learnTimes,
            trig_min: ev.trigMin,
            trig_max: ev.trigMax,
            expected_triggers: ev.expected,
            r1, s1, stars1, b1, r2, s2, stars2, b2,
            avg_note_score: Number(avgSc.toFixed(1)),
            partner: p,
          };
        }
      }
      if (best && best.total_compat >= minScore) out.push(best);
    }
    return out.sort((a, b) => b.total_compat - a.total_compat || b.avg_note_score - a.avg_note_score).slice(0, 20);
  };

  const staticRankings = (state.compat.characters || [])
    .filter((c) => Number(c.id) !== aid)
    .map((c) => {
      const rel = getRelScore(c.id, aid);
      const hStars = realNote ? getNoteHarmonyStars(realNote, c.id) : revStars;
      const hs = hStars.length ? Math.max(...hStars) : 0;
      const hb = getHarmonyBonus(hStars);
      const matchedApt = c.pos ? (targetPosMap[c.pos] || null) : null;
      return {
        char_id: c.id,
        char_name: c.short_name,
        pos: c.pos,
        head: c.head,
        same_pos: Boolean(ch.pos && c.pos === ch.pos),
        matches_target_native_pos: Boolean(matchedApt),
        matches_cross_pos_apt: Boolean(c.pos && targetCrossCodes.includes(c.pos)),
        matched_pos_apt: matchedApt,
        owned: c.owned,
        rel,
        harmony_star: hs,
        harmony_stars: hStars,
        harmony_stars_text: hStars.length ? formatHarmonyStars(hStars) : "",
        harmony_bonus: hb,
        single_contrib: rel + hb,
      };
    })
    .sort((a, b) => b.single_contrib - a.single_contrib || b.rel - a.rel);

  const realBorrowCh = realNote ? getCompatBorrowChannelLabel(realNote) : "";
  return {
    ok: true,
    is_virtual: !realNote,
    source_tag: realNote ? (realNote.friend ? `${realBorrowCh ? `${realBorrowCh}·` : "借:"}${realNote.friend}` : "自备") : (revStars.length ? `角色推演 (${formatHarmonyStars(revStars)})` : "角色基础推演"),
    is_target_own: isTargetOwn,
    target_note: targetNote,
    own_activations: calcList(ownPartners, 26),
    borrow_activations: isTargetOwn ? calcList(borPartners, 28) : [],
    static_rankings: staticRankings,
  };
}

let _compatRevReqSeq = 0;

export async function loadCompatReverseData() {
  if (!state.compat) return;
  const reqSeq = ++_compatRevReqSeq;
  if (!state.online) {
    state.compatRevData = computeReverseActivationOffline();
    renderCompatReverse({ animate: true });
    return;
  }
  const host = $("compat-reverse-body");
  state.compatRevLoading = true;
  if (hasSubstantialContent(host)) {
    setSoftLoading(host, true);
  } else {
    renderCompatReverse();
  }
  try {
    const qs = new URLSearchParams();
    if (state.compatRevType === "note" && state.compatRevNoteId) {
      qs.set("note_id", state.compatRevNoteId);
    } else {
      const revStars = normalizeHarmonyStars(Array.isArray(state.compatRevStars) && state.compatRevStars.length ? state.compatRevStars : state.compatRevStar);
      qs.set("actor_id", String(state.compatRevActorId));
      qs.set("harmony_star", String(revStars.length ? Math.max(...revStars) : 0));
      if (revStars.length) qs.set("harmony_stars", revStars.join(","));
    }
    const nextData = await apiGet("/api/compatibility/note_activation?" + qs.toString());
    if (reqSeq !== _compatRevReqSeq) return;
    state.compatRevData = nextData;
  } catch (_) {
    if (reqSeq !== _compatRevReqSeq) return;
    state.compatRevData = computeReverseActivationOffline();
  } finally {
    if (reqSeq !== _compatRevReqSeq) return;
    state.compatRevLoading = false;
    setSoftLoading(host, false);
    renderCompatReverse({ animate: true });
  }
}

export function renderCompatReverse(opts = {}) {
  const host = $("compat-reverse-body");
  if (!state.compat || !host) return;
  if (!state.compatRevData && !state.compatRevLoading) {
    loadCompatReverseData();
    return;
  }

  const ownTop = (state.compat.own_notes || []).slice(0, 8);
  const borTop = (state.compat.borrowed_notes || []).slice(0, 4);
  const quickNotes = [...ownTop, ...borTop];

  const quickChipsHtml = quickNotes.length ? `
    <div class="reverse-quick-notes">
      <span style="font-size:12px;color:var(--text-muted);font-weight:600">快捷选卡：</span>
      ${quickNotes.map((n) => {
        const isAct = state.compatRevType === "note" && String(state.compatRevNoteId) === String(n.note_id);
        const crossCodes = getNoteCrossPosCodes(n);
        return `
          <button type="button" class="quick-note-chip ${isAct ? "active" : ""}${crossCodes.length ? " has-cross-pos" : ""}" data-qnote="${esc(n.note_id)}" data-qaid="${n.actor_id}">
            <span>${esc(n.actor_name)}</span>
            <span style="opacity:0.85">${esc(noteTierName(n.rank))}${n.score}</span>
            ${crossCodes.length ? `<span class="quick-note-cross" title="带跨位适性：${esc(crossCodes.join("/"))}">跨${esc(crossCodes.join("/"))}</span>` : ""}
            ${n.friend ? '<span class="quick-note-bor">借</span>' : ""}
          </button>
        `;
      }).join("")}
    </div>
  ` : "";

  const d = state.compatRevData;
  const tn = d && d.target_note ? d.target_note : null;
  const tnCrossCodes = tn ? getNoteCrossPosCodes(tn) : [];
  const tnPosMap = tn ? getNotePosAptMap(tn) : {};
  const tnIsCross = tnCrossCodes.length > 0;
  const tnCrossLabels = tnCrossCodes.map((p) => formatPosAptLabel(p, tnPosMap[p]));

  const curRevStars = normalizeHarmonyStars(Array.isArray(state.compatRevStars) && state.compatRevStars.length ? state.compatRevStars : state.compatRevStar);
  const curRevBonus = getHarmonyBonus(curRevStars);
  const revAtLimit = curRevStars.length >= 6;
  const starBarHtml = (state.compatRevType === "actor")
    ? `
      <div class="harmony-multi-ctrl is-reverse">
        <div class="star-pills">
          ${[1, 2, 3].map((st) => `<button type="button" class="star-pill star-pill-add" data-rev-add-star="${st}" ${revAtLimit ? "disabled" : ""} title="假设叠加一条 ${st}★ 专属契合 (+${getHarmonyBonus(st)})">+${st}★</button>`).join("")}
        </div>
        <div class="harmony-chip-bar">
          ${curRevStars.length
            ? `${curRevStars.map((st, idx) => `<button type="button" class="harmony-chip" data-rev-rm-star="${idx}" title="点击移除该条 ${st}★ 契合">${st}★<span>×</span></button>`).join("")}<span class="harmony-chip-sum">+${curRevBonus}</span>${curRevStars.length >= 2 ? '<button type="button" class="mini-btn harmony-clear-btn" data-rev-clear-stars="1" title="清空假设契合">清空</button>' : ""}`
            : '<span class="harmony-chip-empty">未加契合（点左侧叠加）</span>'}
        </div>
      </div>
    `
    : "";

  const heroHtml = `
    <div class="reverse-hero">
      <div class="reverse-hero-pick" id="btn-rev-pick-hero" role="button" tabindex="0" title="点击打开极速选人 / 选笔记浮层">
        ${tn ? avatarHtml(tn.head, tn.actor_name, "avatar-lg") : ""}
        <div>
          <div style="display:flex;align-items:center;gap:7px;flex-wrap:wrap;font-size:15px;font-weight:700">
            <span>${tn ? esc(tn.actor_name) : "请选择笔记或角色"}</span>
            ${tn && tn.pos ? `<span class="badge">${esc(tn.pos)}</span>` : ""}
            ${d ? `<span class="badge ${d.is_virtual ? "badge-blue" : "badge-purple"}">${esc(d.source_tag)}</span>` : ""}
            ${tn && tn.score ? noteTierBadgeHtml(tn.rank, tn.score, "分") : ""}
            ${tnIsCross ? `<span class="badge badge-cross-apt" title="本笔记带有非原主人原生位置的适性词条">🎯 跨位适性：${esc(tnCrossLabels.join(" / "))}</span>` : ""}
            ${tn && tn.sp_kind ? renderScenarioFactorBadge(tn.sp_kind, tn.sp_star, { compact: true }) : ""}
          </div>
          <div class="panel-sub" style="margin-top:3px">
            ${tn ? `${(() => { const hs = String(tn.harmony_str || "").trim(); return (!hs || hs.includes("无")) ? "无专属契合" : `专属契合：${esc(hs)}`; })()}${(() => { const cl = stripLeadingFactorFromHighlights(tn.highlights, tn.sp_kind); return cl ? ` · ${esc(cl)}` : ""; })()}` : "点击头像或右侧按钮选择笔记或角色"}
          </div>
        </div>
      </div>
      <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
        ${starBarHtml}
        ${tn ? `<button id="btn-rev-as-core" class="action-btn" type="button" title="切换到配对试算，查看 ${esc(tn.actor_name)} 作为目标主力的最优搭配">以 TA 为主力试算 →</button>` : ""}
        <button id="btn-rev-pick" class="action-btn action-btn-primary" type="button">▸ 换笔记 / 换角色</button>
      </div>
    </div>
  `;

  if (state.compatRevLoading) {
    host.innerHTML = heroHtml + quickChipsHtml + '<div class="empty-state">正在精确验算相性反查结果…</div>';
    bindReverseControls(host);
    return;
  }

  if (!d || !d.ok) {
    host.innerHTML = heroHtml + quickChipsHtml + `<div class="empty-state">${esc((d && d.error) || "暂无反查数据")}</div>`;
    bindReverseControls(host);
    return;
  }

  const filterFn = (it) => {
    if (state.compatRevOnlyOwned && !it.owned) return false;
    if (state.compatRevPos !== "ALL" && it.pos !== state.compatRevPos) return false;
    return true;
  };

  const ownActs = (d.own_activations || []).filter(filterFn);
  const borActs = (d.borrow_activations || []).filter(filterFn);
  const statics = (d.static_rankings || []).filter(filterFn);

  const crossMatchedStatics = tnIsCross
    ? (d.static_rankings || []).filter((s) => s.matches_cross_pos_apt || tnCrossCodes.includes(s.pos)).slice(0, 5)
    : [];
  const crossSummaryHtml = (tnIsCross && crossMatchedStatics.length)
    ? `
      <div class="reverse-cross-banner">
        <div class="reverse-cross-banner-head">
          <span class="badge badge-cross-apt">🎯 跨位适性匹配</span>
          <span>这本 <strong>${esc(tn.actor_name)}（原生 ${esc(tn.pos)}）</strong> 带有 <strong>${esc(tnCrossLabels.join(" / "))} 适性</strong>，正好能给以下同位主力吃满位置升彩：</span>
        </div>
        <div class="reverse-cross-targets">
          ${crossMatchedStatics.map((s) => `
            <button type="button" class="reverse-cross-chip" data-rev-setcore="${s.char_id}" title="点击以 ${esc(s.char_name)} 为主力带入试算">
              ${avatarHtml(s.head, s.char_name, "avatar-xs")}
              <span><strong>${esc(s.char_name)}</strong> <small>${esc(s.pos)}</small></span>
              <span class="reverse-cross-score">+${s.single_contrib}</span>
            </button>
          `).join("")}
        </div>
      </div>
    `
    : "";

  const renderActTable = (title, items) => {
    if (!items.length) return "";
    return `
      <div>
        <h3 class="sub-title" style="margin-bottom:8px">${esc(title)}</h3>
        <div class="table-wrap">
          <table class="data-table">
            <thead><tr><th>目标主力</th><th>总相性</th><th>配方拆解</th><th>试算</th></tr></thead>
            <tbody>
              ${items.slice(0, 12).map((it) => {
                const isCrossHit = Boolean(it.matches_cross_pos_apt || (tnIsCross && tnCrossCodes.includes(it.pos)));
                const aptObj = it.matched_pos_apt || (it.pos ? tnPosMap[it.pos] : null);
                return `
                <tr class="${isCrossHit ? "is-cross-match-row" : ""}">
                  <td>
                    <div style="display:flex;align-items:center;gap:7px;flex-wrap:wrap">
                      ${avatarHtml(it.head, it.char_name, "avatar-sm")}
                      <div>
                        <strong>${esc(it.char_name)}</strong> <span style="color:var(--text-dim);font-size:11px">${esc(it.pos)}</span>
                        ${it.owned ? '<span style="color:var(--green);font-size:11px">★</span>' : ""}
                      </div>
                      ${isCrossHit ? `<span class="badge badge-cross-apt" title="本卡携带的跨位适性正中该主力原生位置">🎯 跨位适性匹配${aptObj && aptObj.star ? ` · ${aptObj.star}★` : ""}</span>` : ""}
                    </div>
                  </td>
                  <td>
                    <span class="badge ${it.total_compat >= 40 ? "badge-green" : it.total_compat >= 30 ? "badge-blue" : "badge-gold"}">${it.total_compat} · ${esc(it.rank_name)}</span>
                  </td>
                  <td style="font-size:12px;color:var(--text-muted)">
                    本卡(+${it.r1}${it.b1 ? `+${it.b1}` : ""}) + ${esc(it.partner.actor_name)}${it.partner.friend ? `[${esc(it.partner.friend)}]` : ""}(+${it.r2}${it.b2 ? `+${it.b2}` : ""})
                  </td>
                  <td>
                    <button type="button" class="mini-btn btn-load-rev-pair"
                      data-core="${it.char_id}"
                      data-pnid="${esc(it.partner.note_id || "")}"
                      data-paid="${it.partner.actor_id}">进试算</button>
                  </td>
                </tr>
              `;
              }).join("")}
            </tbody>
          </table>
        </div>
      </div>
    `;
  };

  const actsHtml = (ownActs.length || borActs.length)
    ? `<div class="reverse-split ${ownActs.length && borActs.length ? "" : "is-single"}">
         ${renderActTable("◆ 搭配你的自备笔记直达高相性", ownActs)}
         ${renderActTable("★ 搭配好友助战笔记直达高相性", borActs)}
       </div>`
    : '<div class="panel-sub" style="margin-bottom:12px">◆ 当前池暂无可配对的其他高分笔记，以下展示全图鉴 37 名角色的单卡相性贡献排行：</div>';

  const paintReverse = () => {
    host.innerHTML = `
      ${heroHtml}
      ${crossSummaryHtml}
      ${quickChipsHtml}
      <div class="compat-filter-bar">
        <div class="pill-group">
          ${["ALL", ...POS_ORDER].map((p) => `<button type="button" class="filter-pill ${state.compatRevPos === p ? "active" : ""}" data-rev-pos="${esc(p)}">${esc(p === "ALL" ? "全部位置" : p)}</button>`).join("")}
        </div>
        <label class="chk-pill"><input type="checkbox" id="compat-rev-owned" ${state.compatRevOnlyOwned ? "checked" : ""} /><span>仅看已拥有角色</span></label>
      </div>
      ${actsHtml}
      <h3 class="sub-title" style="margin-bottom:10px">◆ 全图鉴单卡相性排行（点击角色可设为目标主力进入试算）</h3>
      <div class="compat-partner-grid">
        ${statics.map((s) => {
          const isCrossHit = Boolean(s.matches_cross_pos_apt || (tnIsCross && tnCrossCodes.includes(s.pos)));
          const aptObj = s.matched_pos_apt || (s.pos ? tnPosMap[s.pos] : null);
          return `
          <div class="partner-card${isCrossHit ? " is-cross-match" : ""}" data-rev-setcore="${s.char_id}">
            <div class="partner-card-top">
              ${avatarHtml(s.head, s.char_name, "avatar")}
              <div class="partner-card-meta">
                <div class="partner-card-name">
                  <span>${esc(s.char_name)}</span>
                  <span class="badge">${esc(s.pos)}</span>
                  ${s.owned ? '<span style="color:var(--green);font-size:11px">★</span>' : ""}
                </div>
                <div class="partner-card-sub">基础关系 +${s.rel}${s.harmony_bonus ? ` · ★专属 +${s.harmony_bonus}` : ""}</div>
              </div>
              <span class="partner-rel-badge ${relBadgeClass(s.single_contrib)}">+${s.single_contrib}</span>
            </div>
            <div class="partner-card-foot">
              <div class="partner-badges">
                ${isCrossHit ? `<span class="badge badge-cross-apt">🎯 跨位适性匹配${aptObj && aptObj.star ? ` ${aptObj.star}★` : ""}</span>` : (s.same_pos ? '<span class="badge badge-blue">原生同位</span>' : "")}
                ${s.harmony_bonus ? `<span class="badge badge-gold">${esc(s.harmony_stars_text || `${s.harmony_star}★`)}契合</span>` : ""}
              </div>
              <span style="font-size:11px;color:var(--accent)">进试算 →</span>
            </div>
          </div>
        `;
        }).join("")}
      </div>
    `;

    bindReverseControls(host);
  };

  if (opts && opts.animate) {
    swapContentSmoothly(host, paintReverse, { animateHeight: true, fade: true });
  } else {
    paintReverse();
  }
}

export function bindReverseControls(host) {
  const asCoreBtn = $("btn-rev-as-core");
  if (asCoreBtn) {
    asCoreBtn.addEventListener("click", () => {
      const d = state.compatRevData;
      const cid = d && d.target_note ? Number(d.target_note.actor_id) : Number(state.compatRevActorId);
      if (cid) openCompatForCore(cid, true);
    });
  }

  const openRevPicker = () => {
    openQuickPicker({
      target: "reverse",
      title: "选择要反查的笔记或角色",
      allowNotes: true,
      defaultSource: (state.compat.own_notes || []).length ? "own" : "chars",
      currentId: state.compatRevType === "actor" ? state.compatRevActorId : 0,
      onPick: (picked) => {
        if (picked.type === "note") {
          state.compatRevType = "note";
          state.compatRevNoteId = String(picked.note.note_id);
          state.compatRevActorId = Number(picked.note.actor_id);
        } else {
          state.compatRevType = "actor";
          state.compatRevNoteId = "";
          state.compatRevActorId = Number(picked.char.id);
        }
        state.compatRevData = null;
        loadCompatReverseData();
      },
    });
  };
  const pickBtn = $("btn-rev-pick");
  if (pickBtn) {
    pickBtn.addEventListener("click", openRevPicker);
  }
  const pickHero = $("btn-rev-pick-hero");
  if (pickHero) {
    pickHero.addEventListener("click", openRevPicker);
    pickHero.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        openRevPicker();
      }
    });
  }

  host.querySelectorAll("[data-qnote]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.compatRevType = "note";
      state.compatRevNoteId = btn.dataset.qnote;
      state.compatRevActorId = Number(btn.dataset.qaid);
      state.compatRevData = null;
      loadCompatReverseData();
    });
  });

  host.querySelectorAll("[data-rev-add-star]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const st = Number(btn.dataset.revAddStar);
      const cur = normalizeHarmonyStars(Array.isArray(state.compatRevStars) && state.compatRevStars.length ? state.compatRevStars : state.compatRevStar);
      if (!(st >= 1 && st <= 3) || cur.length >= 6) return;
      const next = normalizeHarmonyStars([...cur, st]);
      state.compatRevStars = next;
      state.compatRevStar = next.length ? Math.max(...next) : 0;
      state.compatRevData = null;
      loadCompatReverseData();
    });
  });

  host.querySelectorAll("[data-rev-rm-star]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const idx = Number(btn.dataset.revRmStar);
      const cur = normalizeHarmonyStars(Array.isArray(state.compatRevStars) && state.compatRevStars.length ? state.compatRevStars : state.compatRevStar);
      if (idx >= 0 && idx < cur.length) {
        cur.splice(idx, 1);
        state.compatRevStars = cur;
        state.compatRevStar = cur.length ? Math.max(...cur) : 0;
        state.compatRevData = null;
        loadCompatReverseData();
      }
    });
  });

  host.querySelectorAll("[data-rev-clear-stars]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.compatRevStars = [];
      state.compatRevStar = 0;
      state.compatRevData = null;
      loadCompatReverseData();
    });
  });

  host.querySelectorAll("[data-rev-pos]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.compatRevPos = btn.dataset.revPos;
      renderCompatReverse();
    });
  });

  const ownChk = $("compat-rev-owned");
  if (ownChk) {
    ownChk.addEventListener("change", (e) => {
      state.compatRevOnlyOwned = e.target.checked;
      renderCompatReverse();
    });
  }

  host.querySelectorAll(".btn-load-rev-pair").forEach((btn) => {
    btn.addEventListener("click", () => {
      const coreId = Number(btn.dataset.core);
      const pnid = btn.dataset.pnid;
      const paid = Number(btn.dataset.paid);
      const curNote = state.compatRevType === "note" ? findCompatNoteById(state.compatRevNoteId) : null;
      const revStars = normalizeHarmonyStars(Array.isArray(state.compatRevStars) && state.compatRevStars.length ? state.compatRevStars : state.compatRevStar);
      const slotA = curNote ? makeNoteSlot(curNote) : makeSimSlot(state.compatRevActorId, revStars);
      const pNote = findCompatNoteById(pnid);
      const slotB = pNote ? makeNoteSlot(pNote) : makeSimSlot(paid, 0);
      state.compatCoreId = coreId;
      state.compatCoreManual = true;
      state.compatSlotA = slotA;
      state.compatSlotB = slotB;
      state.compatSubMode = "forward";
      renderCompatView();
      window.scrollTo({ top: 0, behavior: "smooth" });
    });
  });

  host.querySelectorAll("[data-rev-setcore]").forEach((card) => {
    card.addEventListener("click", () => {
      const coreId = Number(card.dataset.revSetcore);
      const curNote = state.compatRevType === "note" ? findCompatNoteById(state.compatRevNoteId) : null;
      const revStars = normalizeHarmonyStars(Array.isArray(state.compatRevStars) && state.compatRevStars.length ? state.compatRevStars : state.compatRevStar);
      state.compatCoreId = coreId;
      state.compatCoreManual = true;
      state.compatSlotA = curNote ? makeNoteSlot(curNote) : makeSimSlot(state.compatRevActorId, revStars);
      state.compatSlotB = null;
      state.compatSubMode = "forward";
      renderCompatView();
      window.scrollTo({ top: 0, behavior: "smooth" });
    });
  });
}

function _findActorNotesForTargetPos(actorId, targetPos) {
  const aid = Number(actorId);
  const ownList = (state.compat.own_notes || []).filter((n) => Number(n.actor_id) === aid);
  const borList = (state.compat.borrowed_notes || []).filter((n) => Number(n.actor_id) === aid);

  const pickWithPos = (list) => {
    const matched = list
      .map((n) => ({ note: n, apt: getNotePosAptForPos(n, targetPos) }))
      .filter((x) => Boolean(x.apt));
    if (!matched.length) return null;
    matched.sort((a, b) => {
      const hiA = Number(a.note.rank || 0) >= 6 ? 1 : 0;
      const hiB = Number(b.note.rank || 0) >= 6 ? 1 : 0;
      if (hiA !== hiB) return hiB - hiA;
      const stA = Number(a.apt.star || 0);
      const stB = Number(b.apt.star || 0);
      if (stA !== stB) return stB - stA;
      if (Number(a.note.rank || 0) !== Number(b.note.rank || 0)) return Number(b.note.rank || 0) - Number(a.note.rank || 0);
      return Number(b.note.score || 0) - Number(a.note.score || 0);
    });
    return matched[0];
  };

  return {
    ownBest: ownList[0] || null,
    borBest: borList[0] || null,
    ownWithPos: targetPos ? pickWithPos(ownList) : null,
    borWithPos: targetPos ? pickWithPos(borList) : null,
  };
}

function _pickBestPoolPair(coreId, aidA, aidB, targetPos) {
  const ownA = (state.compat.own_notes || []).filter((n) => Number(n.actor_id) === Number(aidA));
  const borA = (state.compat.borrowed_notes || []).filter((n) => Number(n.actor_id) === Number(aidA));
  const ownB = (state.compat.own_notes || []).filter((n) => Number(n.actor_id) === Number(aidB));
  const borB = (state.compat.borrowed_notes || []).filter((n) => Number(n.actor_id) === Number(aidB));

  const evalNotes = (nA, nB, mode) => {
    const rA = getRelScore(coreId, aidA);
    const bA = getHarmonyBonus(getNoteHarmonyStars(nA, coreId));
    const rB = getRelScore(coreId, aidB);
    const bB = getHarmonyBonus(getNoteHarmonyStars(nB, coreId));
    const total = rA + bA + rB + bB;
    const crossHasApt = Boolean(getNotePosAptForPos(nB, targetPos));
    const avgScore = (Number(nA.score || 0) + Number(nB.score || 0)) / 2;
    return { mode, noteA: nA, noteB: nB, total, bA, bB, crossHasApt, avgScore };
  };

  let best = null;
  const tryPairs = (listA, listB, mode) => {
    for (const nA of listA.slice(0, 6)) {
      for (const nB of listB.slice(0, 6)) {
        const cand = evalNotes(nA, nB, mode);
        if (
          !best ||
          (cand.total >= 30) > (best.total >= 30) ||
          ((cand.total >= 30) === (best.total >= 30) && cand.crossHasApt > best.crossHasApt) ||
          ((cand.total >= 30) === (best.total >= 30) && cand.crossHasApt === best.crossHasApt && cand.total > best.total) ||
          (cand.total === best.total && cand.crossHasApt === best.crossHasApt && (cand.mode === "own") > (best.mode === "own")) ||
          (cand.total === best.total && cand.crossHasApt === best.crossHasApt && cand.mode === best.mode && cand.avgScore > best.avgScore)
        ) {
          best = cand;
        }
      }
    }
  };

  // 严格遵守每局最多借 1 本好友笔记的规则
  tryPairs(ownA, ownB, "own");
  tryPairs(ownA, borB, "own_bor");
  tryPairs(borA, ownB, "bor_own");
  return best;
}

function _pickBestSecondParentForPos(carrierId, primaryTargetId, targetPos, chars) {
  const cid = Number(carrierId);
  const pid = Number(primaryTargetId);
  const pos = String(targetPos || "").trim().toUpperCase();
  const cands = (chars || [])
    .filter((c) => Number(c.id) !== cid && Number(c.id) !== pid && (!pos || String(c.pos || "").toUpperCase() === pos))
    .map((c) => {
      const relCarrier = getRelScore(cid, c.id);
      const relPrimary = pid ? getRelScore(pid, c.id) : 0;
      const ownedBonus = c.owned ? 4 : 0;
      const score = relCarrier + relPrimary + ownedBonus;
      return { char: c, relCarrier, relPrimary, score };
    })
    .sort((a, b) => (
      (b.score - a.score) ||
      (b.relCarrier - a.relCarrier) ||
      (b.relPrimary - a.relPrimary) ||
      (Number(b.char.best_rank || 0) - Number(a.char.best_rank || 0)) ||
      (Number(a.char.id) - Number(b.char.id))
    ));
  return cands[0] ? cands[0].char : null;
}

function _pickDefaultBreedTargets(carrierId, targetPos, chars) {
  const cid = Number(carrierId);
  const pos = String(targetPos || "").trim().toUpperCase();
  const cands = (chars || [])
    .filter((c) => Number(c.id) !== cid && (!pos || String(c.pos || "").toUpperCase() === pos))
    .map((c) => {
      const rel = getRelScore(cid, c.id);
      const ownedBonus = c.owned ? 5 : 0;
      const highRankBonus = Number(c.best_rank || 0) >= 10000 ? 3 : 0;
      return { char: c, rel, weight: rel + ownedBonus + highRankBonus };
    })
    .sort((a, b) => (
      (b.weight - a.weight) ||
      (b.rel - a.rel) ||
      (Number(b.char.best_rank || 0) - Number(a.char.best_rank || 0)) ||
      (Number(a.char.id) - Number(b.char.id))
    ));
  if (!cands.length) return [];
  const t1 = cands[0].char;
  const t2 = _pickBestSecondParentForPos(cid, t1.id, pos, chars);
  return t2 ? [Number(t1.id), Number(t2.id)] : [Number(t1.id)];
}

function _renderCompactPoolBadge(notesInfo, charObj) {
  if (notesInfo && notesInfo.ownBest) {
    return `<span class="badge badge-green">自备 ${esc(noteTierName(notesInfo.ownBest.rank))}${notesInfo.ownBest.score}</span>`;
  }
  if (notesInfo && notesInfo.borBest) {
    const ch = getCompatBorrowChannelLabel(notesInfo.borBest);
    return `<span class="badge badge-blue">${esc(ch || "好友")} ${esc(noteTierName(notesInfo.borBest.rank))}${notesInfo.borBest.score}</span>`;
  }
  if (charObj && charObj.owned) {
    return '<span class="badge">已拥有</span>';
  }
  return '<span class="badge badge-muted">未拥有</span>';
}

function _tierChipClass(score) {
  if (score >= 40) return "badge-green";
  if (score >= 30) return "badge-blue";
  if (score >= 20) return "badge-gold";
  return "";
}

const COMPAT_FOCUS_STORAGE_KEY = "lqsn_compat_focus_ids_v1";
const COMPAT_FOCUS_MAX = 5;
let _compatFocusHydrated = false;
let _activeHelperPopoverState = null;
let _planPopoverGlobalBound = false;

function _getCompatFocusIds(chars) {
  const pool = chars || state.compat?.characters || [];
  const validIds = new Set(pool.map((c) => Number(c.id)));
  if (!_compatFocusHydrated) {
    _compatFocusHydrated = true;
    if (!Array.isArray(state.compatPlanFocusIds) || !state.compatPlanFocusIds.length) {
      try {
        const raw = localStorage.getItem(COMPAT_FOCUS_STORAGE_KEY);
        if (raw) {
          const parsed = JSON.parse(raw);
          if (Array.isArray(parsed)) state.compatPlanFocusIds = parsed;
        }
      } catch (_) {}
    }
  }
  const seen = new Set();
  const clean = [];
  for (const rawId of (Array.isArray(state.compatPlanFocusIds) ? state.compatPlanFocusIds : [])) {
    const id = Number(rawId);
    if (!Number.isInteger(id) || id <= 0 || seen.has(id)) continue;
    if (validIds.size && !validIds.has(id)) continue;
    seen.add(id);
    clean.push(id);
    if (clean.length >= COMPAT_FOCUS_MAX) break;
  }
  state.compatPlanFocusIds = clean;
  return clean;
}

function _saveCompatFocusIds(ids) {
  const seen = new Set();
  const clean = [];
  for (const rawId of (Array.isArray(ids) ? ids : [])) {
    const id = Number(rawId);
    if (!Number.isInteger(id) || id <= 0 || seen.has(id)) continue;
    seen.add(id);
    clean.push(id);
    if (clean.length >= COMPAT_FOCUS_MAX) break;
  }
  _compatFocusHydrated = true;
  state.compatPlanFocusIds = clean;
  try {
    localStorage.setItem(COMPAT_FOCUS_STORAGE_KEY, JSON.stringify(clean));
  } catch (_) {}
  return clean;
}

function _calcSamePosTop2Sum(coreId, corePos, chars) {
  const cid = Number(coreId);
  const pos = String(corePos || "").trim().toUpperCase();
  if (!pos) return { sum: 0, count: 0, top2: [] };
  const sameList = (chars || [])
    .filter((c) => Number(c.id) !== cid && String(c.pos || "").trim().toUpperCase() === pos)
    .map((c) => ({ char: c, rel: getRelScore(cid, c.id) }))
    .sort((a, b) => (b.rel - a.rel) || (Number(a.char.id) - Number(b.char.id)));
  const top2 = sameList.slice(0, 2);
  const sum = top2.reduce((acc, x) => acc + x.rel, 0);
  return { sum, count: sameList.length, top2 };
}

function _getPartnerSharedFeeds(partnerId, coreId, focusIdSet) {
  const pid = Number(partnerId);
  const cid = Number(coreId);
  const feeds = [];
  if (!focusIdSet || !focusIdSet.size) return feeds;
  for (const fid of focusIdSet) {
    if (fid === cid || fid === pid) continue;
    const ch = getCompatChar(fid);
    if (!ch) continue;
    const rel = getRelScore(pid, fid);
    if (rel >= 14) feeds.push({ char: ch, rel });
  }
  feeds.sort((a, b) => (b.rel - a.rel) || (Number(a.char.id) - Number(b.char.id)));
  return feeds.slice(0, 3);
}

function _rankBreedHelpers(carrierId, coreId, opts) {
  const cid = Number(carrierId);
  const pid = Number(coreId);
  const mode = opts?.mode === "apt" ? "apt" : "score";
  const corePos = String(opts?.corePos || "").trim().toUpperCase();
  const chars = opts?.chars || state.compat?.characters || [];
  const focusIdSet = opts?.focusIdSet || new Set();
  const ownActors = opts?.ownActors || new Set((state.compat?.own_notes || []).map((n) => Number(n.actor_id)));
  const borActors = opts?.borActors || new Set((state.compat?.borrowed_notes || []).map((n) => Number(n.actor_id)));
  const relCoreToCarrier = getRelScore(cid, pid);

  const list = chars
    .filter((c) => Number(c.id) !== cid && Number(c.id) !== pid)
    .map((h) => {
      const hid = Number(h.id);
      const hPos = String(h.pos || "").trim().toUpperCase();
      const relToCarrier = getRelScore(cid, hid);
      const runSum = relCoreToCarrier + relToCarrier;
      const tier = runSum >= 40 ? 3 : (runSum >= 30 ? 2 : (runSum >= 20 ? 1 : 0));
      const isCorePos = Boolean(corePos && hPos === corePos);
      const isFocus = focusIdSet.has(hid);
      const isFocusHighFit = isFocus && relToCarrier >= 14;
      const relToCore = getRelScore(pid, hid);
      const hasNoteRank = ownActors.has(hid) ? 2 : (borActors.has(hid) ? 1 : 0);
      const primaryBucket = mode === "apt"
        ? (isCorePos ? (runSum >= 30 ? 3 : 2) : (runSum >= 30 ? 1 : 0))
        : 0;
      const ge30 = runSum >= 30 ? 1 : 0;
      const is40 = runSum >= 40 ? 1 : 0;

      let reasonTag = "高相性";
      if (mode === "apt") {
        if (isCorePos && isFocusHighFit) reasonTag = `双${corePos}·双主力`;
        else if (isCorePos) reasonTag = `双${corePos}洗位`;
        else if (isFocusHighFit) reasonTag = `双主力·单${corePos}`;
        else if (runSum >= 40) reasonTag = `40满档·单${corePos}`;
        else if (runSum >= 30) reasonTag = `保30优·单${corePos}`;
      } else {
        if (isFocusHighFit && runSum >= 40) reasonTag = "双主力·40档";
        else if (isFocusHighFit) reasonTag = "双主力";
        else if (runSum >= 40) reasonTag = "40满档";
        else if (hasNoteRank === 2 && relToCore >= 14) reasonTag = "有卡·可互养";
        else if (hasNoteRank === 2) reasonTag = "手头有卡";
        else if (relToCore >= 14) reasonTag = "可互养";
      }

      return {
        char: h,
        pos: hPos,
        relToCarrier,
        relCoreToCarrier,
        runSum,
        tier,
        isCorePos,
        isFocus,
        isFocusHighFit,
        relToCore,
        hasNoteRank,
        primaryBucket,
        ge30,
        is40,
        reasonTag,
      };
    });

  if (mode === "apt") {
    list.sort((a, b) => (
      (b.primaryBucket - a.primaryBucket) ||
      (Number(b.isFocusHighFit) - Number(a.isFocusHighFit)) ||
      (b.tier - a.tier) ||
      (b.hasNoteRank - a.hasNoteRank) ||
      (Number(Boolean(b.char.owned)) - Number(Boolean(a.char.owned))) ||
      (b.relToCarrier - a.relToCarrier) ||
      (b.relToCore - a.relToCore) ||
      (Number(b.char.best_rank || 0) - Number(a.char.best_rank || 0)) ||
      (Number(a.char.id) - Number(b.char.id))
    ));
  } else {
    list.sort((a, b) => (
      (b.ge30 - a.ge30) ||
      (Number(b.isFocusHighFit) - Number(a.isFocusHighFit)) ||
      (b.is40 - a.is40) ||
      (a.isFocusHighFit && b.isFocusHighFit ? (b.relToCarrier - a.relToCarrier) : 0) ||
      (b.hasNoteRank - a.hasNoteRank) ||
      (Number(b.relToCore >= 14) - Number(a.relToCore >= 14)) ||
      (b.relToCarrier - a.relToCarrier) ||
      (Number(Boolean(b.char.owned)) - Number(Boolean(a.char.owned))) ||
      (b.relToCore - a.relToCore) ||
      (Number(b.char.best_rank || 0) - Number(a.char.best_rank || 0)) ||
      (Number(a.char.id) - Number(b.char.id))
    ));
  }
  return list;
}

function _buildHelperPopoverChoices(ranked, mode, corePos, activeHelperId, isCrossPartner) {
  if (!Array.isArray(ranked) || !ranked.length) return [];
  const chosen = [];
  const seen = new Set();
  const addItem = (item) => {
    if (!item || seen.has(Number(item.char.id)) || chosen.length >= 4) return;
    seen.add(Number(item.char.id));
    chosen.push(item);
  };

  // 1. 当前默认推荐
  addItem(ranked[0]);

  // 若用户当前手动切换了其他角色，确保其显示在候选列表中
  if (activeHelperId && Number(activeHelperId) !== Number(ranked[0].char.id)) {
    const cur = ranked.find((x) => Number(x.char.id) === Number(activeHelperId));
    if (cur) addItem(cur);
  }

  // 2. 兼顾主力一鱼两吃备选
  const focusAlt = ranked.find((x) => x.isFocusHighFit && !seen.has(Number(x.char.id)));
  if (focusAlt) addItem(focusAlt);

  // 3. 模式互补备选
  if (mode === "apt") {
    const crossHigh = ranked
      .filter((x) => !x.isCorePos && x.runSum >= 30 && !seen.has(Number(x.char.id)))
      .sort((a, b) => (b.runSum - a.runSum) || (b.relToCarrier - a.relToCarrier))[0];
    if (crossHigh) addItem(crossHigh);
  } else if (isCrossPartner && corePos) {
    const samePosAlt = ranked
      .filter((x) => x.isCorePos && x.runSum >= 30 && !seen.has(Number(x.char.id)))
      .sort((a, b) => (b.runSum - a.runSum) || (b.hasNoteRank - a.hasNoteRank))[0]
      || ranked.find((x) => x.isCorePos && !seen.has(Number(x.char.id)));
    if (samePosAlt) addItem(samePosAlt);
  }

  // 4. 全池最高分冲档备选
  const maxSumAlt = ranked
    .filter((x) => !seen.has(Number(x.char.id)))
    .sort((a, b) => (b.runSum - a.runSum) || (b.relToCarrier - a.relToCarrier))[0];
  if (maxSumAlt) addItem(maxSumAlt);

  // 5. 不足 4 条按原序补齐
  for (const item of ranked) {
    if (chosen.length >= 4) break;
    addItem(item);
  }
  return chosen;
}

function _renderPlanCardPoolBadge(item, p, isAptMode, corePos) {
  if (isAptMode) {
    if (item.ownWithPos && item.ownWithPos.note) {
      const n = item.ownWithPos.note;
      const star = Number(item.ownWithPos.apt?.star || 0);
      return `<span class="badge badge-green">自备 ${esc(noteTierName(n.rank))}${n.score} · 含${esc(corePos)}${star ? `${star}★` : ""}</span>`;
    }
    if (item.borWithPos && item.borWithPos.note) {
      const n = item.borWithPos.note;
      const star = Number(item.borWithPos.apt?.star || 0);
      const ch = getCompatBorrowChannelLabel(n) || "好友";
      return `<span class="badge badge-blue">${esc(ch)} ${esc(noteTierName(n.rank))}${n.score} · 含${esc(corePos)}${star ? `${star}★` : ""}</span>`;
    }
  }
  return _renderCompactPoolBadge(item, p);
}

function _hidePlanHelperPopover(popoverEl) {
  const pop = popoverEl || $("plan-helper-popover");
  if (!pop) return;
  try {
    if (typeof pop.hidePopover === "function") {
      if (pop.matches(":popover-open")) pop.hidePopover();
    } else {
      pop.classList.remove(":popover-open", "is-fallback-open");
    }
  } catch (_) {
    pop.classList.remove(":popover-open", "is-fallback-open");
  }
  _activeHelperPopoverState = null;
}

function _positionPlanHelperPopover(pop, triggerEl) {
  if (!pop || !triggerEl) return;
  const rect = triggerEl.getBoundingClientRect();
  const vw = window.innerWidth || document.documentElement.clientWidth || 1280;
  const vh = window.innerHeight || document.documentElement.clientHeight || 800;
  const margin = 10;
  const gap = 6;
  const popRect = pop.getBoundingClientRect();
  const popW = popRect.width || Math.min(340, vw - margin * 2);
  const popH = popRect.height || 230;

  let top = rect.bottom + gap;
  if (top + popH > vh - margin && rect.top - gap - popH >= margin) {
    top = rect.top - gap - popH;
  } else if (top + popH > vh - margin) {
    top = Math.max(margin, vh - margin - popH);
  }

  let left = rect.left;
  if (left + popW > vw - margin) {
    left = vw - margin - popW;
  }
  if (left < margin) left = margin;

  pop.style.top = `${Math.round(top)}px`;
  pop.style.left = `${Math.round(left)}px`;
}

export function renderNoteFarmingPlan(focusRestoreKey = "") {
  const host = $("compat-plan-body");
  if (!host || !state.compat) return;

  // 重绘前先安全关闭旧 popover，防止 top-layer 残留
  _hidePlanHelperPopover();

  const chars = state.compat.characters || [];
  const core = getCompatChar(state.compatCoreId) || chars[0];
  if (!core) {
    host.innerHTML = '<div class="empty-state">暂无角色数据，请稍后刷新重试</div>';
    return;
  }

  const corePos = String(core.pos || "").trim().toUpperCase();
  const liveInfo = getLiveMainCharInfo(state.liveLast);
  const canSnapLive = Boolean(liveInfo && state.compatCoreManual && Number(liveInfo.id) !== Number(core.id));

  // 快捷主力切换条（优先展示已拥有高分主力）
  const ownedChars = chars.filter((c) => c.owned);
  const quickPool = (ownedChars.length ? ownedChars : chars)
    .slice()
    .sort((a, b) => (Number(b.best_rank || 0) - Number(a.best_rank || 0)) || (Number(b.run_count || 0) - Number(a.run_count || 0)) || (Number(a.id) - Number(b.id)))
    .slice(0, 8);
  if (!quickPool.some((c) => Number(c.id) === Number(core.id))) {
    quickPool.unshift(core);
  }

  const focusIds = _getCompatFocusIds(chars);
  const focusIdSet = new Set(focusIds);
  const focusChars = focusIds.map((id) => getCompatChar(id)).filter(Boolean);
  const quickFocusCandidates = focusIds.length < COMPAT_FOCUS_MAX
    ? quickPool.filter((c) => Number(c.id) !== Number(core.id) && !focusIdSet.has(Number(c.id))).slice(0, 3)
    : [];

  const crossMode = state.compatPlanCrossMode === "apt" ? "apt" : "score";
  const onlyOwned = Boolean(state.compatPlanOnlyOwned);
  const showAllSame = Boolean(state.compatPlanShowAllSame);
  const showAllCross = Boolean(state.compatPlanShowAllCross);
  const overrides = (state.compatPlanHelperOverrides && typeof state.compatPlanHelperOverrides === "object")
    ? state.compatPlanHelperOverrides
    : (state.compatPlanHelperOverrides = {});

  const ownActors = new Set((state.compat.own_notes || []).map((n) => Number(n.actor_id)));
  const borActors = new Set((state.compat.borrowed_notes || []).map((n) => Number(n.actor_id)));
  const sameTop2 = _calcSamePosTop2Sum(core.id, corePos, chars);

  const cardContextMap = new Map();

  const buildPartnerItem = (c, group) => {
    const pos = String(c.pos || "").trim().toUpperCase();
    const rel = getRelScore(core.id, c.id);
    const isSamePos = Boolean(corePos && pos === corePos);
    const effectiveMode = group === "cross" ? crossMode : "score";
    const notes = _findActorNotesForTargetPos(c.id, corePos);
    const sharedFeeds = _getPartnerSharedFeeds(c.id, core.id, focusIdSet);
    const isFocusPartner = focusIdSet.has(Number(c.id));
    const rankedHelpers = _rankBreedHelpers(c.id, core.id, {
      mode: effectiveMode,
      corePos,
      chars,
      focusIdSet,
      ownActors,
      borActors,
    });
    const overrideKey = `${core.id}:${group}:${effectiveMode}:${c.id}`;
    const overrideId = Number(overrides[overrideKey] || 0);
    const activeHelperItem = (overrideId && rankedHelpers.find((x) => Number(x.char.id) === overrideId))
      || rankedHelpers[0]
      || null;
    const helper = activeHelperItem ? activeHelperItem.char : null;
    const relCoreToPartner = getRelScore(c.id, core.id);
    const relHelperToPartner = activeHelperItem ? activeHelperItem.relToCarrier : 0;
    const breedRunSum = relCoreToPartner + relHelperToPartner;
    const breedEv = evaluateCompatNumbers(breedRunSum);
    const hasPosReady = Boolean(group === "cross" && crossMode === "apt" && (notes.ownWithPos || notes.borWithPos));
    const jumpTargetPos = (group === "cross" && crossMode === "apt") ? corePos : pos;

    const item = {
      char: c,
      pos,
      rel,
      isSamePos,
      group,
      effectiveMode,
      overrideKey,
      rankedHelpers,
      activeHelperItem,
      helper,
      relCoreToPartner,
      relHelperToPartner,
      breedRunSum,
      breedEv,
      sharedFeeds,
      isFocusPartner,
      hasPosReady,
      jumpTargetPos,
      ...notes,
    };
    cardContextMap.set(overrideKey, item);
    return item;
  };

  const baseCandidates = chars.filter((c) => Number(c.id) !== Number(core.id) && (!onlyOwned || Boolean(c.owned)));

  const samePartners = baseCandidates
    .filter((c) => Boolean(corePos && String(c.pos || "").trim().toUpperCase() === corePos))
    .map((c) => buildPartnerItem(c, "same"))
    .sort((a, b) => (
      (b.rel - a.rel) ||
      (b.sharedFeeds.length - a.sharedFeeds.length) ||
      (Number(b.isFocusPartner) - Number(a.isFocusPartner)) ||
      (Number(Boolean(b.char.owned)) - Number(Boolean(a.char.owned))) ||
      (Number(b.ownBest?.score || 0) - Number(a.ownBest?.score || 0)) ||
      (Number(a.char.id) - Number(b.char.id))
    ));

  const crossPartners = baseCandidates
    .filter((c) => !corePos || String(c.pos || "").trim().toUpperCase() !== corePos)
    .map((c) => buildPartnerItem(c, "cross"))
    .sort((a, b) => (
      (b.rel - a.rel) ||
      (Number(b.isFocusPartner || b.sharedFeeds.length > 0) - Number(a.isFocusPartner || a.sharedFeeds.length > 0)) ||
      (b.sharedFeeds.length - a.sharedFeeds.length) ||
      (Number(b.isFocusPartner) - Number(a.isFocusPartner)) ||
      (Number(Boolean(b.char.owned)) - Number(Boolean(a.char.owned))) ||
      (Number(b.ownBest?.score || 0) - Number(a.ownBest?.score || 0)) ||
      (Number(a.char.id) - Number(b.char.id))
    ));

  const sameLimit = 4;
  const crossLimit = 6;
  const shownSame = showAllSame ? samePartners : samePartners.slice(0, sameLimit);
  const hiddenSame = Math.max(0, samePartners.length - shownSame.length);
  const shownCross = showAllCross ? crossPartners : crossPartners.slice(0, crossLimit);
  const hiddenCross = Math.max(0, crossPartners.length - shownCross.length);

  const sameGapBadge = sameTop2.sum >= 30
    ? `<span class="badge badge-green">双同位最高 ${sameTop2.sum} · 纯同位已过优</span>`
    : (sameTop2.sum > 0
      ? `<span class="badge badge-gold">双同位最高 ${sameTop2.sum} · 配 1 跨位过 30 优</span>`
      : "");

  const heroHtml = `
    <section class="panel plan-hero-panel">
      <div class="plan-hero-top">
        <button type="button" class="plan-core-pick" id="btn-plan-pick-core" title="切换目标主力">
          ${avatarHtml(core.head, core.short_name, "avatar")}
          <span class="plan-core-name-row">
            <strong class="plan-core-name">${esc(core.short_name)}</strong>
            <span class="badge badge-blue">${esc(corePos)}</span>
            <span class="plan-core-caret" aria-hidden="true">▾</span>
          </span>
        </button>

        <div class="plan-quick-chars" role="group" aria-label="快捷切换主力">
          ${quickPool.map((c) => `
            <button type="button" class="plan-quick-chip ${Number(c.id) === Number(core.id) ? "active" : ""}" data-plan-core="${c.id}" aria-pressed="${Number(c.id) === Number(core.id) ? "true" : "false"}">
              ${avatarHtml(c.head, c.short_name, "avatar-xs")}
              <span>${esc(c.short_name)}</span>
            </button>
          `).join("")}
        </div>

        <div class="plan-hero-actions">
          ${canSnapLive ? `<button type="button" class="action-btn" id="btn-plan-snap-live">↩ ${esc(liveInfo.name)}</button>` : ""}
          <button type="button" class="action-btn" id="btn-plan-pick-btn">换主力</button>
        </div>
      </div>

      <div class="plan-focus-row" aria-label="同时在养兼顾主力">
        <span class="plan-focus-label">同时在养</span>
        <div class="plan-focus-chips">
          ${focusChars.map((fc) => `
            <span class="plan-focus-chip is-focus${Number(fc.id) === Number(core.id) ? " is-current-core" : ""}">
              ${avatarHtml(fc.head, fc.short_name, "avatar-xxs")}
              <span>${esc(fc.short_name)}</span>
              <button type="button" class="plan-focus-remove" data-focus-remove="${fc.id}" aria-label="移除 ${esc(fc.short_name)}" title="移除 ${esc(fc.short_name)}">×</button>
            </span>
          `).join("")}
          ${!focusChars.length ? '<span class="plan-focus-hint">点选后自动标出双主力共用搭档</span>' : ""}
          ${quickFocusCandidates.map((qc) => `
            <button type="button" class="plan-focus-quick" data-focus-add="${qc.id}" title="加入同时在养">
              <span class="plan-focus-plus" aria-hidden="true">+</span>
              ${avatarHtml(qc.head, qc.short_name, "avatar-xxs")}
              <span>${esc(qc.short_name)}</span>
            </button>
          `).join("")}
          ${focusIds.length < COMPAT_FOCUS_MAX
            ? '<button type="button" class="plan-focus-add-btn" id="btn-plan-add-focus">+ 添加</button>'
            : `<span class="plan-focus-cap num">已选 ${focusIds.length}/${COMPAT_FOCUS_MAX}</span>`}
        </div>
      </div>
    </section>
  `;

  const renderPartnerCard = (item) => {
    const p = item.char;
    const h = item.helper;
    const hi = item.activeHelperItem;
    const bIds = h ? [core.id, h.id] : [core.id];
    const isAptCard = item.group === "cross" && crossMode === "apt";
    const cardClasses = [
      "plan-tree-card",
      item.ownBest ? "has-own" : "",
      item.isFocusPartner ? "is-focus-partner" : "",
      item.hasPosReady ? "has-pos-ready" : "",
      item.sharedFeeds.length ? "has-shared" : "",
    ].filter(Boolean).join(" ");

    const helperPillClasses = [
      "plan-parent-pill",
      "plan-helper-trigger",
      hi && hi.isFocus ? "is-core" : "",
      isAptCard && hi && hi.isCorePos ? "is-pos-match" : "",
    ].filter(Boolean).join(" ");

    const helperTitle = hi
      ? `${h.short_name}（对${p.short_name} +${hi.relToCarrier} · ${hi.reasonTag} · 点击切换备选）`
      : "";

    return `
      <article class="${cardClasses}">
        <header class="plan-partner-row">
          <div class="plan-partner-main">
            ${avatarHtml(p.head, p.short_name, `avatar plan-partner-avatar${item.isFocusPartner ? " is-focus-ring" : ""}`)}
            <div class="plan-partner-id">
              <strong class="plan-partner-name">${esc(p.short_name)}</strong>
              <span class="badge ${item.isSamePos ? "badge-green" : ""}">${esc(item.pos)}</span>
              <span class="partner-rel-badge ${relBadgeClass(item.rel)}">+${item.rel}</span>
              ${item.isFocusPartner ? '<span class="badge badge-blue">在养</span>' : ""}
            </div>
          </div>
          <div class="plan-partner-status">
            ${_renderPlanCardPoolBadge(item, p, isAptCard, corePos)}
          </div>
        </header>

        ${item.sharedFeeds.length ? `
          <div class="plan-shared-row">
            <span class="plan-shared-label">兼喂</span>
            <div class="plan-shared-list">
              ${item.sharedFeeds.map((sf) => `
                <span class="plan-shared-chip" title="${esc(p.short_name)} 对 ${esc(sf.char.short_name)} 相性 +${sf.rel}">
                  ${avatarHtml(sf.char.head, sf.char.short_name, "avatar-xxs")}
                  <span>${esc(sf.char.short_name)}</span>
                  <small class="num">+${sf.rel}</small>
                </span>
              `).join("")}
            </div>
          </div>
        ` : ""}

        <div class="plan-parents-row">
          <span class="plan-branch-label">带</span>
          <div class="plan-parents-pair">
            <span class="plan-parent-pill is-core" title="${esc(core.short_name)}（与${esc(p.short_name)}相性 +${item.relCoreToPartner}）">
              ${avatarHtml(core.head, core.short_name, "avatar-xs")}
              <span>${esc(core.short_name)}</span>
            </span>
            ${h ? `
              <span class="plan-parent-plus" aria-hidden="true">+</span>
              <button type="button" class="${helperPillClasses}" data-helper-key="${esc(item.overrideKey)}" title="${esc(helperTitle)}">
                ${avatarHtml(h.head, h.short_name, "avatar-xs")}
                <span>${esc(h.short_name)}</span>
                ${isAptCard && hi && hi.isCorePos ? `<small class="plan-helper-pos">${esc(h.pos)}</small>` : ""}
                <span class="plan-helper-caret" aria-hidden="true">▾</span>
              </button>
            ` : ""}
          </div>
          <div class="plan-parents-tail">
            <span class="badge ${_tierChipClass(item.breedRunSum)} num" title="刷${esc(p.short_name)}笔记时本局基础相性 ${item.breedRunSum}（${esc(item.breedEv.rankName)}）">${item.breedRunSum}${esc(item.breedEv.rankName)}</span>
            <button type="button" class="mini-btn btn-plan-goto-breed-item"
              title="去「刷笔记带谁」微调刷${esc(p.short_name)}笔记的携带角色"
              data-carrier-id="${p.id}"
              data-target-pos="${esc(item.jumpTargetPos)}"
              data-target-ids="${esc(bIds.join(","))}">调整</button>
          </div>
        </div>
      </article>
    `;
  };

  const totalCount = samePartners.length + crossPartners.length;

  const treeHtml = `
    <div class="plan-tree-shell">
      <div class="plan-trunk-bar">
        <div class="plan-trunk-title">
          <span class="plan-trunk-node" aria-hidden="true"></span>
          <h2 class="panel-title">刷笔记搭档</h2>
          <span class="pill num">${totalCount}</span>
        </div>

        <div class="plan-filter-controls" role="group" aria-label="筛选搭档">
          <button type="button" class="plan-toggle-pill ${onlyOwned ? "active" : ""}" id="btn-plan-only-owned" aria-pressed="${onlyOwned ? "true" : "false"}">仅已拥有</button>
        </div>
      </div>

      <section class="plan-group is-same" aria-label="同位稳刷">
        <header class="plan-group-head">
          <div class="plan-group-title-wrap">
            <h3 class="plan-group-title">同位稳刷</h3>
            <span class="pill num">${samePartners.length}</span>
            <span class="badge badge-green">原生 ${esc(corePos)} · 可托管</span>
            ${sameGapBadge}
          </div>
        </header>
        ${shownSame.length ? `
          <div class="plan-tree-grid">
            ${shownSame.map(renderPartnerCard).join("")}
          </div>
          ${(hiddenSame > 0 || (showAllSame && samePartners.length > sameLimit)) ? `
            <div class="plan-more-bar">
              <button type="button" class="action-btn plan-more-btn" id="btn-plan-more-same">
                ${hiddenSame > 0 ? `展开其余 ${hiddenSame} 位` : "收起"}
              </button>
            </div>
          ` : ""}
        ` : '<div class="panel empty-state plan-group-empty">当前筛选下暂无同位搭档</div>'}
      </section>

      <section class="plan-group is-cross" aria-label="跨位高相性">
        <header class="plan-group-head">
          <div class="plan-group-title-wrap">
            <h3 class="plan-group-title">跨位高相性</h3>
            <span class="pill num">${crossPartners.length}</span>
          </div>
          <div class="seg seg-soft plan-cross-seg" role="group" aria-label="跨位刷法模式">
            <button type="button" class="seg-btn ${crossMode === "score" ? "active" : ""}" data-plan-cross="score" aria-pressed="${crossMode === "score" ? "true" : "false"}">吃高相性 · 可托管</button>
            <button type="button" class="seg-btn ${crossMode === "apt" ? "active" : ""}" data-plan-cross="apt" aria-pressed="${crossMode === "apt" ? "true" : "false"}">洗 ${esc(corePos)} 适性 · 须手操</button>
          </div>
        </header>
        ${shownCross.length ? `
          <div class="plan-tree-grid">
            ${shownCross.map(renderPartnerCard).join("")}
          </div>
          ${(hiddenCross > 0 || (showAllCross && crossPartners.length > crossLimit)) ? `
            <div class="plan-more-bar">
              <button type="button" class="action-btn plan-more-btn" id="btn-plan-more-cross">
                ${hiddenCross > 0 ? `展开其余 ${hiddenCross} 位` : "收起"}
              </button>
            </div>
          ` : ""}
        ` : '<div class="panel empty-state plan-group-empty">当前筛选下暂无跨位搭档</div>'}
      </section>

      <div id="plan-helper-popover" class="plan-helper-popover" popover="auto" aria-label="切换第2个携带角色"></div>
    </div>
  `;

  host.innerHTML = heroHtml + treeHtml;

  const crossSeg = host.querySelector(".plan-cross-seg");
  if (crossSeg) syncSlidingPill(crossSeg, ".seg-btn.active", { immediate: true });

  const openCorePicker = () => {
    openQuickPicker({
      target: "core",
      title: "选择目标主力",
      allowNotes: false,
      currentId: core.id,
      onPick: (picked) => {
        if (picked && picked.char) {
          state.compatCoreId = Number(picked.char.id);
          state.compatCoreManual = true;
          state.compatTargetPos = "";
          state.compatPlanShowAllSame = false;
          state.compatPlanShowAllCross = false;
          const [sA, sB] = findBestAutoPairForCore(state.compatCoreId);
          state.compatSlotA = sA;
          state.compatSlotB = sB;
          renderNoteFarmingPlan();
        }
      },
    });
  };

  const pickCard = $("btn-plan-pick-core");
  if (pickCard) pickCard.addEventListener("click", openCorePicker);
  const pickBtn = $("btn-plan-pick-btn");
  if (pickBtn) pickBtn.addEventListener("click", openCorePicker);

  const snapLive = $("btn-plan-snap-live");
  if (snapLive && liveInfo) {
    snapLive.addEventListener("click", () => {
      state.compatCoreId = Number(liveInfo.id);
      state.compatCoreManual = false;
      state.compatTargetPos = "";
      state.compatPlanShowAllSame = false;
      state.compatPlanShowAllCross = false;
      const [sA, sB] = findBestAutoPairForCore(state.compatCoreId);
      state.compatSlotA = sA;
      state.compatSlotB = sB;
      renderNoteFarmingPlan();
    });
  }

  host.querySelectorAll("[data-plan-core]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const cid = Number(btn.dataset.planCore);
      if (!cid || cid === Number(state.compatCoreId)) return;
      state.compatCoreId = cid;
      state.compatCoreManual = true;
      state.compatTargetPos = "";
      state.compatPlanShowAllSame = false;
      state.compatPlanShowAllCross = false;
      const [sA, sB] = findBestAutoPairForCore(cid);
      state.compatSlotA = sA;
      state.compatSlotB = sB;
      renderNoteFarmingPlan();
    });
  });

  // 同时在养兼顾主力增删
  host.querySelectorAll("[data-focus-remove]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const rmId = Number(btn.dataset.focusRemove);
      if (!rmId) return;
      _saveCompatFocusIds(focusIds.filter((id) => id !== rmId));
      renderNoteFarmingPlan();
    });
  });

  host.querySelectorAll("[data-focus-add]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const addId = Number(btn.dataset.focusAdd);
      if (!addId || focusIdSet.has(addId) || focusIds.length >= COMPAT_FOCUS_MAX) return;
      _saveCompatFocusIds([...focusIds, addId]);
      renderNoteFarmingPlan();
    });
  });

  const addFocusBtn = $("btn-plan-add-focus");
  if (addFocusBtn) {
    addFocusBtn.addEventListener("click", () => {
      openQuickPicker({
        target: "focus",
        title: "添加同时在养的主力",
        allowNotes: false,
        onPick: (picked) => {
          if (picked && picked.char) {
            const addId = Number(picked.char.id);
            if (!focusIdSet.has(addId) && focusIds.length < COMPAT_FOCUS_MAX) {
              _saveCompatFocusIds([...focusIds, addId]);
              renderNoteFarmingPlan();
            }
          }
        },
      });
    });
  }

  host.querySelectorAll("[data-plan-cross]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const nextMode = btn.dataset.planCross === "apt" ? "apt" : "score";
      if (nextMode === state.compatPlanCrossMode) return;
      state.compatPlanCrossMode = nextMode;
      state.compatPlanShowAllCross = false;
      renderNoteFarmingPlan();
    });
  });

  const onlyOwnedBtn = $("btn-plan-only-owned");
  if (onlyOwnedBtn) {
    onlyOwnedBtn.addEventListener("click", () => {
      state.compatPlanOnlyOwned = !state.compatPlanOnlyOwned;
      state.compatPlanShowAllSame = false;
      state.compatPlanShowAllCross = false;
      renderNoteFarmingPlan();
    });
  }

  const moreSameBtn = $("btn-plan-more-same");
  if (moreSameBtn) {
    moreSameBtn.addEventListener("click", () => {
      state.compatPlanShowAllSame = !state.compatPlanShowAllSame;
      renderNoteFarmingPlan();
    });
  }

  const moreCrossBtn = $("btn-plan-more-cross");
  if (moreCrossBtn) {
    moreCrossBtn.addEventListener("click", () => {
      state.compatPlanShowAllCross = !state.compatPlanShowAllCross;
      renderNoteFarmingPlan();
    });
  }

  host.querySelectorAll(".btn-plan-goto-breed-item").forEach((btn) => {
    btn.addEventListener("click", () => {
      const carrierId = Number(btn.dataset.carrierId || 0);
      const tPos = btn.dataset.targetPos || "";
      const tIds = (btn.dataset.targetIds || "").split(",").map((x) => Number(x)).filter(Boolean);
      openCompatBreedFor(carrierId, tPos, tIds);
    });
  });

  // 第 2 人原地轻切候选气泡（原生 Popover API + 视口边缘自适应）
  const popoverEl = $("plan-helper-popover");
  if (popoverEl) {
    popoverEl.addEventListener("toggle", (e) => {
      if (e.newState === "closed") {
        _activeHelperPopoverState = null;
      }
    });

    if (!_planPopoverGlobalBound) {
      _planPopoverGlobalBound = true;
      const syncOpenPopover = () => {
        if (!_activeHelperPopoverState) return;
        const pop = $("plan-helper-popover");
        const trig = _activeHelperPopoverState.triggerBtn;
        if (!pop || !trig || !trig.isConnected) {
          _hidePlanHelperPopover(pop);
          return;
        }
        const isOpen = typeof pop.showPopover === "function"
          ? pop.matches(":popover-open")
          : pop.classList.contains("is-fallback-open");
        if (isOpen) _positionPlanHelperPopover(pop, trig);
      };
      window.addEventListener("resize", syncOpenPopover, { passive: true });
      window.addEventListener("scroll", syncOpenPopover, { passive: true });
    }

    const openHelperPopover = (triggerBtn, key) => {
      const ctx = cardContextMap.get(key);
      if (!ctx) return;

      // 再次点击同一个触发按钮时直接切换关闭
      if (_activeHelperPopoverState && _activeHelperPopoverState.key === key) {
        const isOpen = typeof popoverEl.showPopover === "function"
          ? popoverEl.matches(":popover-open")
          : popoverEl.classList.contains("is-fallback-open");
        if (isOpen) {
          _hidePlanHelperPopover(popoverEl);
          return;
        }
      }

      const activeId = ctx.helper ? Number(ctx.helper.id) : 0;
      const choices = _buildHelperPopoverChoices(
        ctx.rankedHelpers,
        ctx.effectiveMode,
        corePos,
        activeId,
        ctx.group === "cross",
      );
      if (!choices.length) return;

      const bIds = ctx.helper ? [core.id, ctx.helper.id] : [core.id];
      popoverEl.innerHTML = `
        <div class="plan-pop-head">
          <span>刷 <strong>${esc(ctx.char.short_name)}</strong> · 第 2 位携带</span>
          <span class="plan-pop-sub">${ctx.effectiveMode === "apt" ? `优先双${esc(corePos)}洗位` : "30 优同档优选"}</span>
        </div>
        <div class="plan-pop-list">
          ${choices.map((ch) => {
            const isActive = Number(ch.char.id) === activeId;
            const ev = evaluateCompatNumbers(ch.runSum);
            return `
              <button type="button" class="plan-pop-opt${isActive ? " is-selected" : ""}" data-pop-pick="${ch.char.id}" aria-pressed="${isActive ? "true" : "false"}">
                ${avatarHtml(ch.char.head, ch.char.short_name, "avatar-xs")}
                <span class="plan-pop-name">${esc(ch.char.short_name)}</span>
                <span class="badge ${ch.isCorePos ? "badge-green" : ""}">${esc(ch.pos)}</span>
                <span class="plan-pop-reason${ch.isFocusHighFit ? " is-focus" : ""}">${esc(ch.reasonTag)}</span>
                <span class="plan-pop-score badge ${_tierChipClass(ch.runSum)} num">${ch.runSum}${esc(ev.rankName)}</span>
                <span class="plan-pop-check" aria-hidden="true">${isActive ? "✓" : ""}</span>
              </button>
            `;
          }).join("")}
        </div>
        <div class="plan-pop-foot">
          <button type="button" class="plan-pop-custom" data-pop-custom="1">去「刷笔记带谁」自定义其他角色 →</button>
        </div>
      `;

      popoverEl.querySelectorAll("[data-pop-pick]").forEach((optBtn) => {
        optBtn.addEventListener("click", () => {
          const pickedId = Number(optBtn.dataset.popPick);
          if (!pickedId) return;
          const defaultId = ctx.rankedHelpers[0] ? Number(ctx.rankedHelpers[0].char.id) : 0;
          if (pickedId === defaultId) {
            delete state.compatPlanHelperOverrides[key];
          } else {
            state.compatPlanHelperOverrides[key] = pickedId;
          }
          _hidePlanHelperPopover(popoverEl);
          renderNoteFarmingPlan(key);
        });
      });

      const customBtn = popoverEl.querySelector("[data-pop-custom]");
      if (customBtn) {
        customBtn.addEventListener("click", () => {
          _hidePlanHelperPopover(popoverEl);
          openCompatBreedFor(ctx.char.id, ctx.jumpTargetPos, bIds);
        });
      }

      _activeHelperPopoverState = { key, triggerBtn };
      try {
        if (typeof popoverEl.showPopover === "function") {
          if (popoverEl.matches(":popover-open")) popoverEl.hidePopover();
          popoverEl.showPopover();
        } else {
          popoverEl.classList.add(":popover-open", "is-fallback-open");
        }
      } catch (_) {
        popoverEl.classList.add(":popover-open", "is-fallback-open");
      }
      _positionPlanHelperPopover(popoverEl, triggerBtn);
    };

    host.querySelectorAll(".plan-helper-trigger").forEach((btn) => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        const key = btn.dataset.helperKey || "";
        if (key) openHelperPopover(btn, key);
      });
    });
  }

  if (focusRestoreKey) {
    const restoreBtn = host.querySelector(`.plan-helper-trigger[data-helper-key="${CSS.escape ? CSS.escape(focusRestoreKey) : focusRestoreKey}"]`);
    if (restoreBtn && typeof restoreBtn.focus === "function") {
      restoreBtn.focus({ preventScroll: true });
    }
  }
}

export function renderNoteBreedingAdvisor() {
  const host = $("compat-breed-body");
  if (!host || !state.compat) return;

  const chars = state.compat.characters || [];
  if (!chars.length) {
    host.innerHTML = '<div class="empty-state">暂无角色数据，请稍后刷新重试</div>';
    return;
  }

  // 默认载体：优先保留上次选中，否则跟当前主力对齐
  let carrier = getCompatChar(state.compatBreedCarrierId) || getCompatChar(state.compatCoreId) || chars[0];
  state.compatBreedCarrierId = Number(carrier.id);
  const carrierPos = String(carrier.pos || "").trim().toUpperCase();

  // 目标产出位置：默认锁定载体原生位置（100% 不歪位）
  let targetPos = String(state.compatBreedTargetPos || "").trim().toUpperCase();
  if (!POS_ORDER.includes(targetPos)) {
    targetPos = carrierPos;
    state.compatBreedTargetPos = targetPos;
  }
  const isLockedNative = targetPos === carrierPos;

  // 快捷载体筛选（常用 / 商店流 / 扭蛋流 / 训练流 / 5 位置）
  const activeFilter = state.compatBreedFilter || "ALL";
  const filterDefs = [
    { key: "ALL", label: "常用" },
    { key: "STREAM:商店流", label: "🏪 商店流" },
    { key: "STREAM:扭蛋流", label: "🎲 扭蛋流" },
    { key: "STREAM:训练流", label: "🏋️ 训练流" },
    ...POS_ORDER.map((p) => ({ key: `POS:${p}`, label: p })),
  ];

  const matchFilter = (c) => {
    if (activeFilter === "ALL") return true;
    if (activeFilter.startsWith("STREAM:")) return String(c.edu_stream || "") === activeFilter.slice(7);
    if (activeFilter.startsWith("POS:")) return String(c.pos || "").toUpperCase() === activeFilter.slice(4);
    return true;
  };

  let quickCarriers = chars
    .filter(matchFilter)
    .slice()
    .sort((a, b) => (
      (Number(Boolean(b.owned)) - Number(Boolean(a.owned))) ||
      (Number(b.best_rank || 0) - Number(a.best_rank || 0)) ||
      (Number(b.run_count || 0) - Number(a.run_count || 0)) ||
      (Number(a.id) - Number(b.id))
    ));
  if (activeFilter === "ALL") quickCarriers = quickCarriers.slice(0, 10);
  if (!quickCarriers.some((c) => Number(c.id) === Number(carrier.id)) && activeFilter === "ALL") {
    quickCarriers.unshift(carrier);
  }

  // 目标位置的可选下家池（按与载体关系分 + 已拥有排序）
  const posRecipients = chars
    .filter((c) => Number(c.id) !== Number(carrier.id) && String(c.pos || "").toUpperCase() === targetPos)
    .slice()
    .sort((a, b) => (
      (getRelScore(carrier.id, b.id) - getRelScore(carrier.id, a.id)) ||
      (Number(Boolean(b.owned)) - Number(Boolean(a.owned))) ||
      (Number(b.best_rank || 0) - Number(a.best_rank || 0)) ||
      (Number(a.id) - Number(b.id))
    ));

  // 校正已选下家（1～2人，不能包含载体自身；若为空自动推最优 2 人）
  let selectedIds = (Array.isArray(state.compatBreedTargetIds) ? state.compatBreedTargetIds : [])
    .map((x) => Number(x))
    .filter((id, idx, arr) => id > 0 && id !== Number(carrier.id) && getCompatChar(id) && arr.indexOf(id) === idx)
    .slice(0, 2);
  if (!selectedIds.length) {
    selectedIds = _pickDefaultBreedTargets(carrier.id, targetPos, chars);
    state.compatBreedTargetIds = selectedIds;
  }
  const selectedTargets = selectedIds.map((id) => getCompatChar(id)).filter(Boolean);
  const t1 = selectedTargets[0] || null;
  const t2 = selectedTargets[1] || null;

  // 若用户只选了 1 位下家，自动补算一位同 targetPos 辅助父母仅作展示提示
  const pA = t1;
  const pB = t2 || (t1 ? _pickBestSecondParentForPos(carrier.id, t1.id, targetPos, chars) : null);
  const relA = pA ? getRelScore(carrier.id, pA.id) : 0;
  const relB = pB ? getRelScore(carrier.id, pB.id) : 0;
  const runSum = relA + relB;
  const runEv = evaluateCompatNumbers(runSum);
  const notesA = pA ? _findActorNotesForTargetPos(pA.id, targetPos) : null;
  const notesB = pB ? _findActorNotesForTargetPos(pB.id, targetPos) : null;
  const allParentsMatchTargetPos = Boolean(
    (!pA || String(pA.pos || "").toUpperCase() === targetPos) &&
    (!pB || String(pB.pos || "").toUpperCase() === targetPos),
  );

  // 计算每位已选下家的收益账本
  const gainCards = selectedTargets.map((rcp, idx) => {
    const rcpPos = String(rcp.pos || "").toUpperCase();
    const other = selectedTargets[1 - idx] || pB;
    const baseSingle = getRelScore(rcp.id, carrier.id);
    // 优先用本次一起带出的另一位同位父母作下家的第 2 张同位卡，否则找下家同位最高搭档
    let samePartner = (other && Number(other.id) !== Number(rcp.id) && String(other.pos || "").toUpperCase() === rcpPos)
      ? other
      : null;
    if (!samePartner) {
      samePartner = chars
        .filter((c) => Number(c.id) !== Number(rcp.id) && Number(c.id) !== Number(carrier.id) && String(c.pos || "").toUpperCase() === rcpPos)
        .sort((a, b) => (getRelScore(rcp.id, b.id) - getRelScore(rcp.id, a.id)) || (Number(Boolean(b.owned)) - Number(Boolean(a.owned))))[0] || null;
    }
    const partnerRel = samePartner ? getRelScore(rcp.id, samePartner.id) : 0;
    const pairBase = baseSingle + partnerRel;
    const pair1 = pairBase + 2;
    const pair2 = pairBase + 5;
    const pair3 = pairBase + 10;

    let breakthrough = "";
    if (rcpPos === targetPos) {
      if (pairBase < 30 && pair1 >= 30) breakthrough = "出 1★ 契合即达 30 优 · 纯同位可成型";
      else if (pairBase < 30 && pair2 >= 30) breakthrough = "出 2★ 契合即达 30 优 · 纯同位可成型";
      else if (pairBase < 30 && pair3 >= 30) breakthrough = "出 3★ 契合可达 30 优";
      else if (pairBase >= 30 && pair3 >= 40) breakthrough = "无契合已过 30 优 · 出 3★ 冲 40 满档";
      else if (pairBase >= 30) breakthrough = "无契合已稳过 30 优";
    }
    return {
      char: rcp,
      pos: rcpPos,
      baseSingle,
      samePartner,
      partnerRel,
      pairBase,
      pair1,
      pair2,
      pair3,
      breakthrough,
      matchesPos: rcpPos === targetPos,
    };
  });

  // 随手带高分异位的反例对照（动态算当前载体裸分最高但不在 targetPos 的 2 人）
  const naiveCrossTop2 = chars
    .filter((c) => Number(c.id) !== Number(carrier.id) && String(c.pos || "").toUpperCase() !== targetPos && !selectedIds.includes(Number(c.id)))
    .map((c) => ({ char: c, rel: getRelScore(carrier.id, c.id) }))
    .sort((a, b) => (b.rel - a.rel) || (Number(a.char.id) - Number(b.char.id)))
    .slice(0, 2);
  const naiveSum = naiveCrossTop2.reduce((acc, x) => acc + x.rel, 0);
  const showContrast = naiveCrossTop2.length === 2 && naiveSum > runSum && selectedTargets.length > 0;

  // 2~3 套速切预设方案（同位双保 + 最强跨位互养）
  const presets = [];
  const defaultNative = _pickDefaultBreedTargets(carrier.id, carrierPos, chars);
  if (defaultNative.length) {
    const nChars = defaultNative.map((id) => getCompatChar(id)).filter(Boolean);
    const nSum = nChars.reduce((acc, c) => acc + getRelScore(carrier.id, c.id), 0);
    presets.push({
      tag: `原生 ${carrierPos}`,
      targetPos: carrierPos,
      ids: defaultNative,
      label: nChars.map((c) => c.short_name).join(" + "),
      sum: nSum,
      isCurrent: isLockedNative && defaultNative.every((id) => selectedIds.includes(id)) && defaultNative.length === selectedIds.length,
    });
  }
  // 找该角色跨位关系分最高的 2 个不同位置，各生成 1 条跨位刷卡方案
  const bestCrossByPos = [];
  for (const pos of POS_ORDER) {
    if (pos === carrierPos) continue;
    const tIds = _pickDefaultBreedTargets(carrier.id, pos, chars);
    if (!tIds.length) continue;
    const tChars = tIds.map((id) => getCompatChar(id)).filter(Boolean);
    const sum = tChars.reduce((acc, c) => acc + getRelScore(carrier.id, c.id), 0);
    bestCrossByPos.push({ pos, ids: tIds, tChars, sum });
  }
  bestCrossByPos.sort((a, b) => b.sum - a.sum);
  bestCrossByPos.slice(0, 2).forEach((item) => {
    presets.push({
      tag: `转 ${item.pos}`,
      targetPos: item.pos,
      ids: item.ids,
      label: item.tChars.map((c) => c.short_name).join(" + "),
      sum: item.sum,
      isCurrent: targetPos === item.pos && item.ids.every((id) => selectedIds.includes(id)) && item.ids.length === selectedIds.length,
    });
  });

  const setupHtml = `
    <section class="panel breed-setup-panel">
      <div class="breed-top-row">
        <div class="plan-core-pick" id="btn-breed-pick-carrier" role="button" tabindex="0" title="点击切换本局要练的角色">
          ${avatarHtml(carrier.head, carrier.short_name, "avatar")}
          <div class="plan-core-meta">
            <div class="plan-core-name-row">
              <span class="plan-core-kicker">本局练谁</span>
              <strong class="plan-core-name">${esc(carrier.short_name)}</strong>
              <span class="badge badge-blue">${esc(carrierPos)}</span>
              ${carrier.edu_stream ? `<span class="badge">${esc(carrier.edu_stream)}</span>` : ""}
            </div>
          </div>
        </div>

        <div class="breed-filter-pills" role="group" aria-label="角色流派与位置筛选">
          ${filterDefs.map((f) => `
            <button type="button" class="breed-filter-pill ${activeFilter === f.key ? "active" : ""}" data-breed-filter="${esc(f.key)}">${esc(f.label)}</button>
          `).join("")}
        </div>

        <button type="button" class="action-btn" id="btn-breed-pick-btn">换角色</button>
      </div>

      <div class="plan-quick-chars" aria-label="快捷切换本局角色">
        <span class="plan-quick-label">快选角色</span>
        ${quickCarriers.map((c) => `
          <button type="button" class="plan-quick-chip ${Number(c.id) === Number(carrier.id) ? "active" : ""}" data-breed-carrier="${c.id}">
            ${avatarHtml(c.head, c.short_name, "avatar-xs")}
            <span>${esc(c.short_name)}</span>
            <small>${esc(c.pos)}</small>
          </button>
        `).join("")}
      </div>

      <div class="breed-target-controls">
        <div class="breed-ctrl-group">
          <span class="breed-ctrl-label">想刷位置</span>
          <div class="breed-pos-pills">
            <button type="button" class="breed-pos-pill ${isLockedNative ? "active is-lock" : ""}" data-breed-pos="${esc(carrierPos)}">🔒 原生 ${esc(carrierPos)}（可托管）</button>
            ${POS_ORDER.filter((p) => p !== carrierPos).map((p) => `
              <button type="button" class="breed-pos-pill ${targetPos === p ? "active is-cross" : ""}" data-breed-pos="${esc(p)}">↗ 转 ${esc(p)}</button>
            `).join("")}
          </div>
        </div>

        <div class="breed-ctrl-group">
          <span class="breed-ctrl-label">刷给谁用 <small>（选 1～2 位主力）</small></span>
          <div class="breed-rcp-pills">
            ${[
              ...selectedTargets.filter((c) => !posRecipients.some((r) => Number(r.id) === Number(c.id))),
              ...posRecipients,
            ].map((c) => {
              const isSel = selectedIds.includes(Number(c.id));
              const r = getRelScore(carrier.id, c.id);
              const cPos = String(c.pos || "").trim().toUpperCase();
              const isCrossRcp = Boolean(targetPos && cPos && cPos !== targetPos);
              return `
                <button type="button" class="breed-rcp-chip ${isSel ? "active" : ""}${isCrossRcp ? " is-cross-rcp" : ""}" data-breed-rcp="${c.id}">
                  ${avatarHtml(c.head, c.short_name, "avatar-xs")}
                  <span>${esc(c.short_name)}</span>
                  <small>${isCrossRcp ? `${esc(cPos)} ` : ""}+${r}</small>
                </button>
              `;
            }).join("")}
            <button type="button" class="breed-rcp-chip is-add" id="btn-breed-add-custom">+ 其他角色</button>
          </div>
        </div>
      </div>
    </section>
  `;

  const renderParentSlot = (label, charObj, rel, notesObj, isAutoFill) => {
    if (!charObj) {
      return `
        <div class="breed-slot is-empty">
          <span class="breed-slot-label">${esc(label)}</span>
          <span class="plan-row-dim">未选</span>
        </div>
      `;
    }
    return `
      <div class="breed-slot">
        <span class="breed-slot-label">${esc(label)}${isAutoFill ? " · 推荐补位" : ""}</span>
        <div class="breed-slot-body">
          ${avatarHtml(charObj.head, charObj.short_name, "avatar-sm")}
          <div class="breed-slot-info">
            <div class="breed-slot-name">
              <strong>${esc(charObj.short_name)}</strong>
              <span class="badge">${esc(charObj.pos)}</span>
              <span class="partner-rel-badge ${relBadgeClass(rel)}">+${rel}</span>
            </div>
            <div class="breed-slot-pool">${_renderCompactPoolBadge(notesObj, charObj)}</div>
          </div>
        </div>
      </div>
    `;
  };

  const recipeHtml = `
    <section class="panel breed-recipe-panel">
      <div class="plan-sec-head">
        <h2 class="panel-title">本局带卡配方</h2>
        <div class="breed-recipe-tags">
          <span class="badge ${_tierChipClass(runSum)}">本局基础相性 ${runSum} · ${esc(runEv.rankName)}</span>
          ${isLockedNative && allParentsMatchTargetPos
            ? `<span class="badge badge-green">🔒 稳出原生 ${esc(carrierPos)} 适性 · 托管 / 手操皆可</span>`
            : (isLockedNative
              ? `<span class="badge badge-green">🔒 托管稳出原生 ${esc(carrierPos)} 适性（手操可能带出副位）</span>`
              : `<span class="badge badge-orange">↗ 跨位刷 ${esc(targetPos)} 适性 · 须手操（托管不出第二位置）</span>`)}
        </div>
      </div>

      <div class="breed-equation">
        <div class="breed-slot is-carrier">
          <span class="breed-slot-label">本局育成</span>
          <div class="breed-slot-body">
            ${avatarHtml(carrier.head, carrier.short_name, "avatar-sm")}
            <div class="breed-slot-info">
              <div class="breed-slot-name">
                <strong>${esc(carrier.short_name)}</strong>
                <span class="badge badge-blue">${esc(carrierPos)}</span>
              </div>
              <div class="breed-slot-pool">产出 ${esc(targetPos)} 适性 + 定向洗契合</div>
            </div>
          </div>
        </div>
        <span class="breed-eq-op" aria-hidden="true">⟵</span>
        ${renderParentSlot("携带笔记 1", pA, relA, notesA, false)}
        <span class="breed-eq-op" aria-hidden="true">+</span>
        ${renderParentSlot("携带笔记 2", pB, relB, notesB, !t2 && Boolean(pB))}
        <div class="breed-eq-cta">
          <button type="button" class="action-btn action-btn-primary" id="btn-breed-load-sandbox">载入试算 →</button>
        </div>
      </div>

      ${gainCards.length ? `
        <div class="breed-gain-grid">
          ${gainCards.map((g) => `
            <article class="breed-gain-card">
              <header class="breed-gain-head">
                <div class="breed-gain-who">
                  ${avatarHtml(g.char.head, g.char.short_name, "avatar-sm")}
                  <strong>刷成后喂 ${esc(g.char.short_name)}</strong>
                  <span class="badge">${esc(g.pos)}</span>
                  ${g.matchesPos ? `<span class="badge badge-green">同位 ${esc(targetPos)} 助升彩</span>` : `<span class="badge">跨位副卡</span>`}
                </div>
                ${g.breakthrough ? `<span class="badge badge-purple">${esc(g.breakthrough)}</span>` : ""}
              </header>
              <div class="breed-gain-rows">
                <div class="breed-gain-row">
                  <span class="breed-gain-k">单张提供相性</span>
                  <div class="breed-gain-steps num">
                    <span class="breed-step is-base">无契合 +${g.baseSingle}</span>
                    <span class="breed-step">1★ <strong>+${g.baseSingle + 2}</strong></span>
                    <span class="breed-step">2★ <strong>+${g.baseSingle + 5}</strong></span>
                    <span class="breed-step is-hi">3★ <strong>+${g.baseSingle + 10}</strong></span>
                  </div>
                </div>
                ${g.samePartner ? `
                  <div class="breed-gain-row">
                    <span class="breed-gain-k">配 ${esc(g.samePartner.short_name)}(+${g.partnerRel}) 双卡总分</span>
                    <div class="breed-gain-steps num">
                      <span class="breed-step ${g.pairBase >= 30 ? "is-ok" : "is-base"}">无契合 ${g.pairBase}${esc(evaluateCompatNumbers(g.pairBase).rankName)}</span>
                      <span class="breed-step ${g.pair1 >= 30 ? "is-ok" : ""}">1★ <strong>${g.pair1}${esc(evaluateCompatNumbers(g.pair1).rankName)}</strong></span>
                      <span class="breed-step ${g.pair2 >= 30 ? "is-ok" : ""}">2★ <strong>${g.pair2}${esc(evaluateCompatNumbers(g.pair2).rankName)}</strong></span>
                      <span class="breed-step ${g.pair3 >= 40 ? "is-max" : (g.pair3 >= 30 ? "is-ok" : "is-hi")}">3★ <strong>${g.pair3}${esc(evaluateCompatNumbers(g.pair3).rankName)}</strong></span>
                    </div>
                  </div>
                ` : ""}
              </div>
            </article>
          `).join("")}
        </div>
      ` : ""}

      ${showContrast ? `
        <div class="breed-contrast-bar">
          <span class="badge badge-gold">避坑对照</span>
          <span>若只贪本局高相性改带 <strong>${esc(naiveCrossTop2[0].char.short_name)}(${esc(naiveCrossTop2[0].char.pos)}) + ${esc(naiveCrossTop2[1].char.short_name)}(${esc(naiveCrossTop2[1].char.pos)})</strong>（基础相性 ${naiveSum}，仅多 +${naiveSum - runSum}）：结算更容易歪出她俩的专属契合，拿去喂 <strong>${esc(selectedTargets.map((x) => x.short_name).join(" / "))}</strong> 时享受不到契合加分。</span>
        </div>
      ` : ""}

      ${presets.length ? `
        <div class="breed-presets-bar">
          <span class="breed-ctrl-label">${esc(carrier.short_name)} 常用刷卡方案</span>
          <div class="breed-presets-list">
            ${presets.map((pr, i) => `
              <button type="button" class="breed-preset-btn ${pr.isCurrent ? "active" : ""}" data-preset-idx="${i}">
                <span class="badge ${pr.targetPos === carrierPos ? "badge-green" : "badge-orange"}">${esc(pr.tag)}</span>
                <strong>${esc(pr.label)}</strong>
                <small>局内 ${pr.sum}分</small>
              </button>
            `).join("")}
          </div>
        </div>
      ` : ""}
    </section>
  `;

  host.innerHTML = setupHtml + recipeHtml;

  const openCarrierPicker = () => {
    openQuickPicker({
      target: "core",
      title: "选择本局要练的角色",
      allowNotes: false,
      currentId: carrier.id,
      onPick: (picked) => {
        if (picked && picked.char) {
          state.compatBreedCarrierId = Number(picked.char.id);
          state.compatBreedTargetPos = String(picked.char.pos || "").trim().toUpperCase();
          state.compatBreedTargetIds = [];
          renderNoteBreedingAdvisor();
        }
      },
    });
  };

  const pickCard = $("btn-breed-pick-carrier");
  if (pickCard) {
    pickCard.addEventListener("click", openCarrierPicker);
    pickCard.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        openCarrierPicker();
      }
    });
  }
  const pickBtn = $("btn-breed-pick-btn");
  if (pickBtn) pickBtn.addEventListener("click", openCarrierPicker);

  host.querySelectorAll("[data-breed-filter]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const key = btn.dataset.breedFilter || "ALL";
      if (state.compatBreedFilter === key) return;
      state.compatBreedFilter = key;
      // 切到商店流/扭蛋流/训练流/位置时，若当前载体不在该筛选里，自动切到该组第 1 位
      const filtered = chars.filter((c) => {
        if (key === "ALL") return true;
        if (key.startsWith("STREAM:")) return String(c.edu_stream || "") === key.slice(7);
        if (key.startsWith("POS:")) return String(c.pos || "").toUpperCase() === key.slice(4);
        return true;
      });
      if (filtered.length && !filtered.some((c) => Number(c.id) === Number(carrier.id))) {
        const first = filtered.slice().sort((a, b) => (Number(Boolean(b.owned)) - Number(Boolean(a.owned))) || (Number(b.best_rank || 0) - Number(a.best_rank || 0)))[0];
        if (first) {
          state.compatBreedCarrierId = Number(first.id);
          state.compatBreedTargetPos = String(first.pos || "").trim().toUpperCase();
          state.compatBreedTargetIds = [];
        }
      }
      renderNoteBreedingAdvisor();
    });
  });

  host.querySelectorAll("[data-breed-carrier]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const cid = Number(btn.dataset.breedCarrier);
      if (!cid || cid === Number(carrier.id)) return;
      const nextChar = getCompatChar(cid);
      state.compatBreedCarrierId = cid;
      state.compatBreedTargetPos = nextChar ? String(nextChar.pos || "").trim().toUpperCase() : "";
      state.compatBreedTargetIds = [];
      renderNoteBreedingAdvisor();
    });
  });

  host.querySelectorAll("[data-breed-pos]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const pos = String(btn.dataset.breedPos || "").trim().toUpperCase();
      if (!pos || pos === targetPos) return;
      state.compatBreedTargetPos = pos;
      state.compatBreedTargetIds = [];
      renderNoteBreedingAdvisor();
    });
  });

  host.querySelectorAll("[data-breed-rcp]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const rid = Number(btn.dataset.breedRcp);
      if (!rid || rid === Number(carrier.id)) return;
      let next = selectedIds.slice();
      if (next.includes(rid)) {
        if (next.length > 1) next = next.filter((x) => x !== rid);
      } else if (next.length >= 2) {
        next = [next[1], rid];
      } else {
        next.push(rid);
      }
      state.compatBreedTargetIds = next;
      renderNoteBreedingAdvisor();
    });
  });

  const addCustomBtn = $("btn-breed-add-custom");
  if (addCustomBtn) {
    addCustomBtn.addEventListener("click", () => {
      openQuickPicker({
        target: "slotA",
        title: "选择这张笔记想喂的主力角色",
        allowNotes: false,
        coreForRel: carrier.id,
        onPick: (picked) => {
          if (picked && picked.char && Number(picked.char.id) !== Number(carrier.id)) {
            const rid = Number(picked.char.id);
            let next = selectedIds.filter((x) => x !== rid);
            if (next.length >= 2) next = [next[1], rid];
            else next.push(rid);
            state.compatBreedTargetIds = next;
            renderNoteBreedingAdvisor();
          }
        },
      });
    });
  }

  host.querySelectorAll("[data-preset-idx]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const pr = presets[Number(btn.dataset.presetIdx)];
      if (!pr) return;
      state.compatBreedTargetPos = pr.targetPos;
      state.compatBreedTargetIds = pr.ids.slice();
      renderNoteBreedingAdvisor();
    });
  });

  const loadSandboxBtn = $("btn-breed-load-sandbox");
  if (loadSandboxBtn) {
    loadSandboxBtn.addEventListener("click", () => {
      const noteA = pA ? (notesA?.ownBest || notesA?.borBest || getBestNoteForActor(pA.id, true)) : null;
      const noteB = pB ? (notesB?.ownBest || notesB?.borBest || getBestNoteForActor(pB.id, true)) : null;
      state.compatCoreId = Number(carrier.id);
      state.compatCoreManual = true;
      state.compatTargetPos = isLockedNative ? "" : targetPos;
      state.compatSlotA = noteA ? makeNoteSlot(noteA) : (pA ? makeSimSlot(pA.id, 0) : null);
      state.compatSlotB = noteB ? makeNoteSlot(noteB) : (pB ? makeSimSlot(pB.id, 0) : null);
      state.compatSubMode = "forward";
      renderCompatView();
      window.scrollTo({ top: 0, behavior: "smooth" });
    });
  }
}

export function openQuickPicker(opts) {
  const hasChars = Boolean((state.compat && state.compat.characters && state.compat.characters.length) || (state.box && state.box.characters && state.box.characters.length));
  if (!hasChars) return;
  const pk = state.picker;
  pk.open = true;
  pk.target = opts.target || "core";
  pk.allowNotes = Boolean(opts.allowNotes && state.compat);
  pk.source = pk.allowNotes && opts.defaultSource ? opts.defaultSource : "chars";
  pk.search = "";
  pk.pos = "ALL";
  pk.onlyOwned = false;
  pk.coreForRel = opts.coreForRel ? Number(opts.coreForRel) : null;
  pk.currentId = opts.currentId ? Number(opts.currentId) : 0;
  pk.sortByRel = Boolean(pk.coreForRel);
  pk.onPick = opts.onPick || null;

  $("picker-modal-title").textContent = opts.title || "极速选人";
  const srcSeg = $("picker-source-seg");
  srcSeg.classList.toggle("hidden", !pk.allowNotes);
  if (pk.allowNotes) {
    const ownCnt = (state.compat.own_notes || []).length;
    const borCnt = (state.compat.borrowed_notes || []).length;
    const btns = srcSeg.querySelectorAll(".seg-btn");
    if (btns[0]) btns[0].textContent = `全部角色 (${(state.compat.characters || []).length})`;
    if (btns[1]) btns[1].textContent = `我的自备 (${ownCnt})`;
    if (btns[2]) btns[2].textContent = `好友可借 (${borCnt})`;
    btns.forEach((b) => b.classList.toggle("active", b.dataset.psrc === pk.source));
  }

  const inp = $("picker-search-input");
  inp.value = "";
  const modal = $("compat-picker-modal");
  const triggerEl = (opts && opts.triggerEl) || (document.activeElement instanceof HTMLElement ? document.activeElement : null);
  _pickerTriggerEl = triggerEl;
  clearTimeout(_pickerCloseTimer);
  _pickerCloseTimer = null;
  modal.classList.remove("hidden");
  renderQuickPicker();
  openOverlayA11y(modal, { focusTarget: inp, triggerEl });
  requestAnimationFrame(() => {
    modal.classList.add("is-open");
    if (pk.allowNotes) syncSlidingPill(srcSeg, ".seg-btn.active", { immediate: true });
  });
}

export function closeQuickPicker() {
  const prevTarget = state.picker.target;
  const prevTrigger = _pickerTriggerEl;
  _pickerTriggerEl = null;
  state.picker.open = false;
  const modal = $("compat-picker-modal");
  if (!modal) return;
  closeOverlayA11y(modal);
  if ((!prevTrigger || !prevTrigger.isConnected || document.activeElement === document.body) && prevTarget) {
    const safeKey = String(prevTarget).replace(/[^a-zA-Z0-9_-]/g, "");
    const fallback = safeKey
      ? document.querySelector(`button[data-slot-open="${safeKey}"], [data-slot-open="${safeKey}"]`)
      : null;
    if (fallback && typeof fallback.focus === "function") {
      fallback.focus({ preventScroll: true });
    }
  }
  modal.classList.remove("is-open");
  clearTimeout(_pickerCloseTimer);
  const reduceMotion = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  if (reduceMotion) {
    modal.classList.add("hidden");
    return;
  }
  _pickerCloseTimer = setTimeout(() => {
    if (!state.picker.open) modal.classList.add("hidden");
  }, 190);
}

export function getPickerFilteredItems() {
  const pk = state.picker;
  const rawChars = (state.compat && state.compat.characters) || (state.box && state.box.characters) || [];
  if (!rawChars.length) return [];
  const kw = pk.search.trim().toLowerCase();
  const coreId = pk.coreForRel;

  if (pk.source === "chars") {
    let list = rawChars.map((c) => ({
      type: "char",
      char: c,
      rel: coreId ? getRelScore(coreId, c.id) : 0,
      isSameAsCore: Boolean(coreId && Number(coreId) === Number(c.id)),
      isCurrent: Boolean(pk.currentId && Number(pk.currentId) === Number(c.id)),
    }));
    list = list.filter((it) => {
      if (pk.pos !== "ALL" && it.char.pos !== pk.pos) return false;
      if (pk.onlyOwned && !it.char.owned) return false;
      if (kw && !charMatchesQuery(it.char, kw)) return false;
      return true;
    });
    if (coreId && pk.sortByRel) {
      list.sort((a, b) => Number(a.isSameAsCore) - Number(b.isSameAsCore) || b.rel - a.rel || Number(b.char.owned) - Number(a.char.owned) || a.char.id - b.char.id);
    } else {
      list.sort((a, b) => Number(b.char.owned) - Number(a.char.owned) || POS_ORDER.indexOf(a.char.pos) - POS_ORDER.indexOf(b.char.pos) || b.char.best_rank - a.char.best_rank || a.char.id - b.char.id);
    }
    return list;
  }

  const srcNotes = pk.source === "own" ? (state.compat.own_notes || []) : (state.compat.borrowed_notes || []);
  let list = srcNotes.map((n) => {
    const ch = getCompatChar(n.actor_id);
    const rel = coreId ? getRelScore(coreId, n.actor_id) : 0;
    const hStars = coreId ? getNoteHarmonyStars(n, coreId) : [];
    const hStar = hStars.length ? Math.max(...hStars) : 0;
    const hBonus = getHarmonyBonus(hStars);
    return {
      type: "note",
      note: n,
      char: ch,
      rel,
      hStar,
      hStars,
      hStarsText: hStars.length ? formatHarmonyStars(hStars) : "",
      hBonus,
      totalContrib: rel + hBonus,
    };
  });
  list = list.filter((it) => {
    if (pk.pos !== "ALL" && it.note.pos !== pk.pos) return false;
    if (pk.onlySnow && !isSnowNote(it.note)) return false;
    if (kw) {
      const spLbl = it.note.sp_kind === "snow_exp" ? "雪原 踏雪游龙" : (it.note.sp_kind === "superpower" ? "超能力 旧赛季" : "");
      const hay = `${charSearchHaystack(it.char)} ${it.note.actor_name} ${it.note.friend || ""} ${it.note.highlights || ""} ${spLbl} ${it.note.score} ${noteTierName(it.note.rank)} ${it.note.rank}阶`.toLowerCase();
      if (!kw.split(/\s+/).every((tok) => hay.includes(tok))) return false;
    }
    return true;
  });
  if (coreId) {
    list.sort((a, b) => (isSnowNote(b.note) ? 1 : 0) - (isSnowNote(a.note) ? 1 : 0) || b.totalContrib - a.totalContrib || b.note.score - a.note.score);
  } else {
    list.sort((a, b) => (isSnowNote(b.note) ? 1 : 0) - (isSnowNote(a.note) ? 1 : 0) || b.note.rank - a.note.rank || b.note.score - a.note.score);
  }
  return list;
}

export function renderQuickPicker() {
  const pk = state.picker;
  const filterRow = $("picker-filter-row");
  const posPills = ["ALL", ...POS_ORDER].map((p) =>
    `<button type="button" class="filter-pill ${pk.pos === p ? "active" : ""}" data-pk-pos="${esc(p)}">${esc(p === "ALL" ? "全部位置" : p)}</button>`
  ).join("");
  const rightCtrls = `
    <div class="head-controls">
      ${pk.source === "chars" ? `<label class="chk-pill"><input type="checkbox" id="pk-only-owned" ${pk.onlyOwned ? "checked" : ""} /><span>仅已拥有</span></label>` : ""}
      ${pk.source === "chars" && pk.coreForRel ? `<label class="chk-pill"><input type="checkbox" id="pk-sort-rel" ${pk.sortByRel ? "checked" : ""} /><span>按相性优先排序</span></label>` : ""}
      ${pk.source !== "chars" ? `<label class="chk-pill" title="仅显示携带『雪原的历练』的笔记"><input type="checkbox" id="pk-only-snow" ${pk.onlySnow ? "checked" : ""} /><span>❄️ 仅看雪原</span></label>` : ""}
    </div>
  `;
  filterRow.innerHTML = `<div class="pill-group">${posPills}</div>${rightCtrls}`;

  filterRow.querySelectorAll("[data-pk-pos]").forEach((btn) => {
    btn.addEventListener("click", () => {
      pk.pos = btn.dataset.pkPos;
      renderQuickPicker();
    });
  });
  const ownChk = $("pk-only-owned");
  if (ownChk) {
    ownChk.addEventListener("change", (e) => {
      pk.onlyOwned = e.target.checked;
      renderQuickPicker();
    });
  }
  const sortChk = $("pk-sort-rel");
  if (sortChk) {
    sortChk.addEventListener("change", (e) => {
      pk.sortByRel = e.target.checked;
      renderQuickPicker();
    });
  }
  const snowChk = $("pk-only-snow");
  if (snowChk) {
    snowChk.addEventListener("change", (e) => {
      pk.onlySnow = e.target.checked;
      renderQuickPicker();
    });
  }

  const items = getPickerFilteredItems();
  const body = $("picker-body");
  if (!items.length) {
    body.innerHTML = `<div class="empty-state">${pk.source === "chars" ? "没有匹配的角色，试试输入拼音首字母或切换位置筛选" : "当前分类暂无笔记，可切到「全部角色」进行自由模拟"}</div>`;
    return;
  }

  if (pk.source === "chars") {
    body.innerHTML = `
      <div class="picker-char-grid">
        ${items.map((it, idx) => {
          const c = it.char;
          return `
            <div class="picker-char-card ${idx === 0 ? "is-first" : ""} ${it.isCurrent ? "is-current" : ""} ${it.isSameAsCore ? "is-disabled" : ""}" data-pk-idx="${idx}">
              ${avatarHtml(c.head, c.short_name, "avatar-sm")}
              <div style="min-width:0;flex:1">
                <div style="font-weight:700;font-size:13px;display:flex;align-items:center;gap:4px">
                  <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(c.short_name)}</span>
                  ${c.owned ? '<span style="color:var(--green);font-size:10px">★</span>' : ""}
                  ${it.isCurrent ? '<span class="badge badge-blue" style="font-size:10px;padding:1px 5px">当前</span>' : ""}
                </div>
                <div style="font-size:11px;color:var(--text-muted)">${esc(c.pos)}${c.school ? ` · ${esc(c.school.slice(0, 4))}` : (c.best_rank ? ` · ${c.best_rank}` : "")}</div>
              </div>
              ${pk.coreForRel ? `<span class="partner-rel-badge ${relBadgeClass(it.rel)}" style="font-size:12px;padding:2px 6px">+${it.rel}</span>` : ""}
            </div>
          `;
        }).join("")}
      </div>
    `;
  } else {
    body.innerHTML = `
      <div class="picker-note-list">
        ${items.map((it, idx) => {
          const n = it.note;
          return `
            <div class="picker-note-card ${idx === 0 ? "is-first" : ""}" data-pk-idx="${idx}">
              <div style="display:flex;align-items:center;gap:10px;min-width:0;flex:1">
                ${avatarHtml(n.head, n.actor_name, "avatar")}
                <div style="min-width:0;flex:1">
                  <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;font-size:13.5px;font-weight:700">
                    <span>${esc(n.actor_name)}</span>
                    <span class="badge">${esc(n.pos)}</span>
                    ${noteTierBadgeHtml(n.rank, n.score, "分")}
                    ${renderScenarioFactorBadge(n.sp_kind, n.sp_star, { compact: true })}
                    ${n.friend ? renderCompatBorrowBadge(n) : ""}
                    ${it.hBonus > 0 ? `<span class="badge badge-green">★契合${esc(it.hStarsText || `${it.hStar}★`)}(+${it.hBonus})</span>` : ""}
                  </div>
                  <div class="panel-sub" style="margin-top:2px">${esc(stripLeadingFactorFromHighlights(n.highlights, n.sp_kind) || (n.sp_kind ? "" : "—"))}${n.harmony_str ? ` · ${esc(n.harmony_str)}` : ""}</div>
                </div>
              </div>
              ${pk.coreForRel ? `<span class="partner-rel-badge ${relBadgeClass(it.totalContrib)}">+${it.totalContrib}</span>` : `<span class="badge">反查 →</span>`}
            </div>
          `;
        }).join("")}
      </div>
    `;
  }

  body.querySelectorAll("[data-pk-idx]").forEach((el) => {
    el.addEventListener("click", () => {
      const picked = items[Number(el.dataset.pkIdx)];
      if (!picked) return;
      const cb = pk.onPick;
      closeQuickPicker();
      if (cb) cb(picked);
    });
  });
}
