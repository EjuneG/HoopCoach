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
  const slotsEl = $("compat-sandbox-slots");
  const fwdEl = $("compat-forward-body");
  const revEl = $("compat-reverse-body");
  const brEl = $("compat-breeding-body");
  if (slotsEl) slotsEl.innerHTML = msgHtml;
  if (fwdEl) fwdEl.innerHTML = "";
  if (revEl) revEl.innerHTML = msgHtml;
  if (brEl) brEl.innerHTML = msgHtml;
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
  const mode = state.compatSubMode || "forward";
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
    forward: $("compat-pane-forward"),
    reverse: $("compat-pane-reverse"),
    breeding: $("compat-pane-breeding"),
  };
  Object.entries(panes).forEach(([key, el]) => {
    if (el) el.classList.toggle("active", key === mode);
  });
}

export function renderCompatView() {
  syncCompatModeSeg();
  if (!state.compat) return;
  if (state.compatSubMode === "forward") {
    renderCompatSandbox();
    renderCompatForward();
  } else if (state.compatSubMode === "reverse") {
    renderCompatReverse();
  } else {
    renderCompatBreeding();
  }
}

function getNotePosAptForPos(noteObj, targetPos) {
  if (!noteObj || !targetPos) return null;
  const map = noteObj.pos_aptitudes || {};
  if (map[targetPos]) return map[targetPos];
  const st = String(noteObj.position_sticker || "").replace(/[★☆*]/g, "").trim().toUpperCase();
  if (st === targetPos) {
    const pCfg = (state.compat && state.compat.rules && state.compat.rules.pos_apt) || {};
    return { star: null, known: false, trig_prob: Number(pCfg.unknown_prior_prob || 0.15) };
  }
  return null;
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
            ${contrib.bonus > 0 ? `★ 命中主力契合 ${esc(contrib.starsText)} (+${contrib.bonus})` : "对当前主力无专属契合词条"}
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
                : '<span class="harmony-chip-empty">0★（可多次点左侧叠加）</span>'}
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
          <span class="slot-label">育成主力 C</span>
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
          title: "选择育成主力 C",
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
    { v: 40, lbl: "40 满词条" },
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
    hintText = "▲ 携带与育成主力同名的笔记时，该笔记的基础关系分按规则记为 0 分（仍可生效专属契合词条）。";
  } else if (!slotA || !slotB) {
    hintText = "◆ 还可以再从下方正查列表点击一名搭档补齐双笔记槽位，实时查看完整总相性与触发词条期望。";
  } else if (totalCompat >= 60) {
    hintCls = "is-max";
    hintText = `★ 已突破 60 分隐藏满档！每次学习触发 5~11 条词条（全场 5 次期望 ${ev.expected} 条），顶配起跑！`;
  } else if (totalCompat >= 40) {
    hintCls = "is-great";
    hintText = `◆ 已达 40+ 满词条档（40~59 分同为 5 次学习 × 单次 5~10 条词条；${totalCompat < 45 ? "与 45 分『极』实机词条收益完全一致，" : ""}不必为凑虚分牺牲主属性上限词条；距 60 隐藏档差 ${60 - totalCompat} 分）。`;
  } else if (totalCompat >= 30) {
    hintText = `◆ 已达 30 分【优】并拉满 5 次学习！再补 ${40 - totalCompat} 分即可进 40 分满词条档（单次 4~8 → 5~10 条，多出 1 张 2★/3★ 专属契合即可跨档）。`;
  } else {
    hintText = `▸ 距 30 分【优】（满 5 次学习）还差 ${30 - totalCompat} 分；建议在下方正查墙按关系分降序挑选高相性搭档。`;
  }

  $("compat-result-bar").innerHTML = `
    <div class="compat-result-top">
      <div class="compat-score-block">
        <span class="compat-score-num num">${totalCompat}</span>
        <span style="font-size:13px;color:var(--text-muted)">总相性分</span>
        <span class="compat-tier-badge ${ev.tierCls}">${esc(ev.rankName)} · Lv.${ev.level}</span>
        <span class="badge badge-blue">学习 ${ev.learnTimes} 次</span>
        <span class="badge">单次 ${ev.trigMin}~${ev.trigMax} 词条</span>
        <span class="badge badge-green">全场期望 ${ev.expected} 条</span>
        ${posOutBadgeHtml}
      </div>
      <div class="compat-formula-row num">
        <span>关系分 <strong>${cA.rel} + ${cB.rel} = ${relTotal}</strong></span>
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
                <div class="partner-card-sub">${esc(p.school || "—")} · 反向 +${p.revRel}</div>
              </div>
              <span class="partner-rel-badge ${relBadgeClass(p.rel)}" title="对${esc(core.short_name)}基础关系分">+${p.rel}</span>
            </div>
            <div class="partner-card-foot">
              <div class="partner-badges">
                ${p.samePos ? '<span class="badge badge-blue">同位刷彩</span>' : ""}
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
  if (subEl) subEl.textContent = `按对【${core.short_name}】的基础关系分降序，点击卡片智能填入上方槽位 A/B；自动训练刷彩优先选【同位刷彩】`;

  const posFilters = [
    { key: "ALL", label: "全部" },
    { key: "SAME", label: `★同位刷彩 (${core.pos})` },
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
  const hStar = revStars.length ? Math.max(...revStars) : 0;
  const targetNote = realNote || {
    note_id: `virtual_${aid}_${revStars.join("_") || "0"}`,
    actor_id: aid,
    actor_name: ch.short_name,
    pos: ch.pos,
    head: ch.head,
    rank: 0,
    score: 0,
    friend: "",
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
          best = {
            char_id: c.id,
            char_name: c.short_name,
            pos: c.pos,
            head: c.head,
            owned: c.owned,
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
      return {
        char_id: c.id,
        char_name: c.short_name,
        pos: c.pos,
        head: c.head,
        same_pos: Boolean(ch.pos && c.pos === ch.pos),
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
      <span style="font-size:12px;color:var(--text-muted)">快选本地笔记：</span>
      ${quickNotes.map((n) => {
        const isAct = state.compatRevType === "note" && String(state.compatRevNoteId) === String(n.note_id);
        return `
          <button type="button" class="quick-note-chip ${isAct ? "active" : ""}" data-qnote="${esc(n.note_id)}" data-qaid="${n.actor_id}">
            <span>${esc(n.actor_name)}</span>
            <span style="opacity:0.85">${esc(noteTierName(n.rank))}${n.score}</span>
            ${n.friend ? `<span style="color:var(--gold-text)">借</span>` : ""}
          </button>
        `;
      }).join("")}
    </div>
  ` : "";

  const d = state.compatRevData;
  const tn = d && d.target_note ? d.target_note : null;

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
            : '<span class="harmony-chip-empty">0★基础（点左侧叠加）</span>'}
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
            ${tn && tn.sp_kind ? renderScenarioFactorBadge(tn.sp_kind, tn.sp_star, { compact: true }) : ""}
          </div>
          <div class="panel-sub" style="margin-top:3px">
            ${tn ? `专属契合：${esc(tn.harmony_str || "无")}${(() => { const cl = stripLeadingFactorFromHighlights(tn.highlights, tn.sp_kind); return cl ? ` · ${esc(cl)}` : ""; })()}` : "点击头像或右侧按钮打开极速选人 / 选笔记浮层"}
          </div>
        </div>
      </div>
      <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
        ${starBarHtml}
        ${tn ? `<button id="btn-rev-as-core" class="action-btn" type="button" title="切换到配对试算，以 ${esc(tn.actor_name)} 为主力 C 查看最优搭配">以 TA 为主力试算 →</button>` : ""}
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

  const renderActTable = (title, items) => {
    if (!items.length) return "";
    return `
      <div>
        <h3 class="sub-title" style="margin-bottom:8px">${esc(title)}</h3>
        <div class="table-wrap">
          <table class="data-table">
            <thead><tr><th>目标主力</th><th>总相性</th><th>配方拆解</th><th>试算</th></tr></thead>
            <tbody>
              ${items.slice(0, 12).map((it) => `
                <tr>
                  <td style="display:flex;align-items:center;gap:7px">
                    ${avatarHtml(it.head, it.char_name, "avatar-sm")}
                    <div>
                      <strong>${esc(it.char_name)}</strong> <span style="color:var(--text-dim);font-size:11px">${esc(it.pos)}</span>
                      ${it.owned ? '<span style="color:var(--green);font-size:11px">★</span>' : ""}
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
              `).join("")}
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
      ${quickChipsHtml}
      <div class="compat-filter-bar">
        <div class="pill-group">
          ${["ALL", ...POS_ORDER].map((p) => `<button type="button" class="filter-pill ${state.compatRevPos === p ? "active" : ""}" data-rev-pos="${esc(p)}">${esc(p === "ALL" ? "全部位置" : p)}</button>`).join("")}
        </div>
        <label class="chk-pill"><input type="checkbox" id="compat-rev-owned" ${state.compatRevOnlyOwned ? "checked" : ""} /><span>仅看已拥有角色</span></label>
      </div>
      ${actsHtml}
      <h3 class="sub-title" style="margin-bottom:10px">◆ 全图鉴单卡相性贡献排行（点任意卡片作为主力 C 进入配对试算）</h3>
      <div class="compat-partner-grid">
        ${statics.map((s) => `
          <div class="partner-card" data-rev-setcore="${s.char_id}">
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
                ${s.same_pos ? '<span class="badge badge-blue">同位刷彩</span>' : ""}
                ${s.harmony_bonus ? `<span class="badge badge-gold">${esc(s.harmony_stars_text || `${s.harmony_star}★`)}契合</span>` : ""}
              </div>
              <span style="font-size:11px;color:var(--accent)">进试算 →</span>
            </div>
          </div>
        `).join("")}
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

export function renderCompatBreeding() {
  const host = $("compat-breeding-body");
  if (!host) return;
  const br = state.compat && state.compat.breeding;
  if (!br) {
    host.innerHTML = '<div class="empty-state">暂无养成循环规划数据</div>';
    return;
  }

  const triHtml = (br.triangles || []).length ? `
    <h3 class="sub-title" style="margin-bottom:10px">★ 黄金三角互哺圈（3 人天生相性保底 ≥32 分，凑齐后可无限互刷高分彩笔记）</h3>
    <div class="triangle-grid">
      ${br.triangles.map((t, idx) => {
        const missingCnt = (t.members || []).filter((m) => !m.has_own).length;
        const stBadge = t.status === "complete"
          ? '<span class="badge badge-green">已闭环</span>'
          : t.status === "near"
          ? `<span class="badge badge-gold">${missingCnt > 0 ? `仅差${missingCnt}人` : "接近闭环"}</span>`
          : t.status === "reference"
          ? '<span class="badge badge-blue">全图鉴参考</span>'
          : '<span class="badge">待开拓</span>';
        return `
          <div class="triangle-card ${t.status === "complete" ? "is-complete" : ""}">
            <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap">
              <div style="font-weight:700;font-size:13.5px">黄金圈 #${idx + 1} · 保底 <span style="color:var(--green)">${t.min_compat}</span> / 均 ${t.avg_compat}</div>
              ${stBadge}
            </div>
            <div class="triangle-members">
              ${t.members.map((m, mi) => {
                const others = t.members.filter((_, oi) => oi !== mi).map((o) => o.actor_id);
                return `
                  <div class="triangle-member" data-tri-load="${m.actor_id}:${others[0]}:${others[1]}" title="点击以${esc(m.name)}为主力载入沙盒">
                    ${avatarHtml(m.head, m.name, "avatar-sm")}
                    <div style="font-weight:700;font-size:12.5px">${esc(m.name)}</div>
                    <div style="font-size:11px;color:var(--accent)">练她 +${m.compat_from_others}</div>
                    <div style="font-size:10.5px;color:${m.has_own ? noteTierTextColor(m.own_rank) : "var(--text-dim)"};font-weight:${m.has_own ? "600" : "400"}">${m.has_own ? `${esc(noteTierName(m.own_rank))} ${m.own_score}` : "缺自备"}</div>
                  </div>
                `;
              }).join("")}
            </div>
            <div class="panel-sub" style="margin:0">${esc(t.tip)}</div>
          </div>
        `;
      }).join("")}
    </div>
  ` : "";

  const samePosAll = Array.isArray(br.same_pos_loops) ? br.same_pos_loops : [];
  const loopPosList = ["PG", "SG", "SF", "PF", "C"];
  const activeLoopPos = state.compatLoopPos || "ALL";
  const loopPosCounts = {};
  for (const p of loopPosList) loopPosCounts[p] = 0;
  for (const lp of samePosAll) {
    if (lp && lp.pos && loopPosCounts[lp.pos] != null) loopPosCounts[lp.pos] += 1;
  }
  const filteredLoops = activeLoopPos === "ALL"
    ? samePosAll
    : samePosAll.filter((lp) => lp.pos === activeLoopPos);

  const samePosHtml = samePosAll.length ? `
    <div style="margin-bottom:18px">
      <div style="display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;margin-bottom:8px">
        <h3 class="sub-title" style="margin:0">♻️ 同位闭环刷彩规划（原生同位 ≥30 优档互喂，自动 3 把刷彩天然免转位）</h3>
        <div class="pill-group" role="group" aria-label="同位闭环位置筛选">
          <button type="button" class="filter-pill ${activeLoopPos === "ALL" ? "active" : ""}" data-loop-pos="ALL">全部 (${samePosAll.length})</button>
          ${loopPosList.map((p) => `<button type="button" class="filter-pill ${activeLoopPos === p ? "active" : ""}" data-loop-pos="${p}">${p}${loopPosCounts[p] ? ` (${loopPosCounts[p]})` : ""}</button>`).join("")}
        </div>
      </div>
      ${filteredLoops.length ? `
        <div class="triangle-grid" style="margin-bottom:0">
          ${filteredLoops.map((lp) => {
            const missingCnt = (lp.members || []).filter((m) => !m.has_own).length;
            const stBadge = lp.status === "complete"
              ? '<span class="badge badge-green">已闭环</span>'
              : lp.status === "near"
              ? `<span class="badge badge-gold">${missingCnt > 0 ? `仅差${missingCnt}人` : "接近闭环"}</span>`
              : lp.status === "reference"
              ? '<span class="badge badge-blue">全图鉴参考</span>'
              : '<span class="badge">待开拓</span>';
            const typeBadge = lp.loop_type === "mutual_same_pos"
              ? `<span class="badge badge-purple">${esc(lp.loop_label || "同位互喂闭环")}</span>`
              : `<span class="badge">${esc(lp.loop_label || "同位优档配对")}</span>`;
            const members = lp.members || [];
            return `
              <div class="triangle-card ${lp.status === "complete" ? "is-complete" : ""}">
                <div style="display:flex;align-items:center;justify-content:space-between;gap:6px;flex-wrap:wrap">
                  <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;font-weight:700;font-size:13px">
                    <span class="badge badge-blue">${esc(lp.pos)}</span>
                    ${typeBadge}
                    <span>保底 <span style="color:${lp.min_compat >= 30 ? "var(--green)" : "var(--gold-text)"}">${lp.min_compat}</span> / 均 ${lp.avg_compat}</span>
                  </div>
                  ${stBadge}
                </div>
                <div class="triangle-members">
                  ${members.map((m, mi) => {
                    const others = members.filter((_, oi) => oi !== mi).map((o) => o.actor_id);
                    const tierHtml = m.has_own
                      ? (noteTierBadgeHtml(m.own_rank, m.own_score) || `<span style="font-size:10.5px;font-weight:600;color:${noteTierTextColor(m.own_rank)}">${esc(noteTierName(m.own_rank))} ${m.own_score}</span>`)
                      : '<span style="font-size:10.5px;color:var(--text-dim)">缺自备</span>';
                    const posPillStyle = m.is_same_pos
                      ? "font-size:10px;padding:0 4px;border-radius:4px;background:color-mix(in srgb, var(--accent) 16%, transparent);color:var(--accent);font-weight:600"
                      : "font-size:10px;padding:0 4px;border-radius:4px;background:var(--surface-2);color:var(--text-dim)";
                    return `
                      <div class="triangle-member" data-tri-load="${m.actor_id}:${others[0]}:${others[1]}" title="点击以${esc(m.name)}为主力载入配对试算沙盒">
                        ${avatarHtml(m.head, m.name, "avatar-sm")}
                        <div style="font-weight:700;font-size:12.5px;display:flex;align-items:center;justify-content:center;gap:3px;flex-wrap:wrap;max-width:100%">
                          <span>${esc(m.name)}</span>
                          <span style="${posPillStyle}">${esc(m.pos)}</span>
                        </div>
                        <div style="font-size:11px;color:${m.compat_from_others >= 30 ? "var(--accent)" : "var(--text-muted)"}">练她 +${m.compat_from_others}</div>
                        <div style="display:flex;align-items:center;justify-content:center;max-width:100%">${tierHtml}</div>
                      </div>
                    `;
                  }).join("")}
                </div>
                ${lp.support_tip ? `<div style="font-size:11.5px;line-height:1.45;padding:6px 9px;border-radius:7px;background:var(--surface-2);border:1px solid var(--border);color:var(--text-muted)">💡 ${esc(lp.support_tip)}</div>` : ""}
                <div class="panel-sub" style="margin:0">${esc(lp.tip || "")}</div>
              </div>
            `;
          }).join("")}
        </div>
      ` : `<div class="empty-state" style="padding:18px 12px">当前角色池在 ${esc(activeLoopPos)} 位置暂无满足 ≥30 优档的同位刷彩组合，可切回「全部」查看其他位置</div>`}
    </div>
  ` : "";

  const hubs = br.hub_ranking || [];
  const hubHtml = hubs.length ? `
    <h3 class="sub-title" style="margin-bottom:10px">★ 刷笔记枢纽角色 Top 10（综合 下游辐射广度 × 当前可喂饱度 × 笔记缺口）</h3>
    <div class="table-wrap" style="margin-bottom:18px">
      <table class="data-table">
        <thead><tr><th>#</th><th>枢纽角色</th><th>状态</th><th>下游辐射 (Top8均 / ≥15人数)</th><th>主要喂养对象</th><th>操作</th></tr></thead>
        <tbody>
          ${hubs.slice(0, 10).map((h, i) => `
            <tr>
              <td><span class="badge ${i < 3 ? "badge-green" : ""}">#${i + 1}</span></td>
              <td style="display:flex;align-items:center;gap:8px">${avatarHtml(h.head, h.name, "avatar-sm")}<strong>${esc(h.name)}</strong> <span style="color:var(--text-dim);font-size:11px">${esc(h.pos)}</span></td>
              <td><span class="badge ${h.own_status === "missing" ? "badge-red" : h.own_status === "good" ? "badge-green" : "badge-gold"}">${esc(h.own_tag)}</span></td>
              <td class="num"><strong>${h.top8_avg}</strong> / ${h.high_15_cnt}人</td>
              <td style="font-size:12px;color:var(--text-muted)">${(h.top_targets || []).slice(0, 4).map((x) => `${esc(x.actor_name)}(+${x.rel})`).join("、")}</td>
              <td><button type="button" class="mini-btn btn-hub-sandbox" data-cid="${h.actor_id}">进试算</button></td>
            </tr>
          `).join("")}
        </tbody>
      </table>
    </div>
  ` : "";

  const steps = br.stepping_stones || [];
  const stepHtml = steps.length ? `
    <h3 class="sub-title" style="margin-bottom:6px">▸ 卡手角色「两步铺路反推链」（当前纯自备 &lt;35 分的主力，先练哪位种马最赚）</h3>
    <div class="stepping-list">
      ${steps.map((s) => `
        <div class="stepping-card">
          <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap">
            ${avatarHtml(s.target_head, s.target_name, "avatar-sm")}
            <div style="font-size:13px">
              想练 <strong>${esc(s.target_name)}</strong>（现自备 ${s.cur_compat}分）
              ➔ 先练 <strong>${esc(s.bridge_name)}</strong>（现可 ${s.bridge_now_compat}分 靠 ${esc(s.bridge_now_n1)}+${esc(s.bridge_now_n2)}）
              ➔ 搭现有 ${esc(s.partner_name)} 可直拉 <strong style="color:var(--green)">${s.proj_0star}~${s.proj_2star}分</strong>
            </div>
          </div>
          <button type="button" class="mini-btn btn-hub-sandbox" data-cid="${s.bridge_id}">先练 ${esc(s.bridge_name)} →</button>
        </div>
      `).join("")}
    </div>
  ` : "";

  const warnHtml = state.compat.revision_warning
    ? `<div class="compat-hint-banner" style="margin-top:16px">${esc(state.compat.revision_warning)}</div>`
    : "";

  host.innerHTML = triHtml + samePosHtml + hubHtml + stepHtml + warnHtml;

  host.querySelectorAll("[data-loop-pos]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.compatLoopPos = btn.dataset.loopPos || "ALL";
      renderCompatBreeding();
    });
  });

  host.querySelectorAll("[data-tri-load]").forEach((el) => {
    el.addEventListener("click", () => {
      const [cId, aId, bId] = el.dataset.triLoad.split(":").map(Number);
      state.compatCoreId = cId;
      state.compatCoreManual = true;
      const nA = getBestNoteForActor(aId, true);
      const nB = getBestNoteForActor(bId, true);
      state.compatSlotA = nA ? makeNoteSlot(nA) : makeSimSlot(aId, 0);
      state.compatSlotB = nB ? makeNoteSlot(nB) : makeSimSlot(bId, 0);
      state.compatSubMode = "forward";
      renderCompatView();
      window.scrollTo({ top: 0, behavior: "smooth" });
    });
  });

  host.querySelectorAll(".btn-hub-sandbox").forEach((btn) => {
    btn.addEventListener("click", () => {
      openCompatForCore(Number(btn.dataset.cid), true);
    });
  });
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
