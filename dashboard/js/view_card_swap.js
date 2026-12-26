// 视图：球星杂志换卡助手（作战室内置版 · 悬浮 Toast + 单次即时比对 + 贴码即出结果）
import { state } from "./state.js";
import { $, esc } from "./utils.js";
import { isFeedbackModalOpen } from "./feedback_modal.js";
import {
  CARD_STATE,
  DEFAULT_BOOK_ID,
  PUBLIC_CARD_SWAP_URL,
  RARITY_META,
  RARITY_ORDER,
  applyCompletedTrade,
  buildShareLink,
  computeSwapPlan,
  createEmptyStates,
  cycleCardState,
  encodeCardCode,
  extractSharePayloadFromText,
  formatSwapMessage,
  getBook,
  getBookWaves,
  getSlotRarity,
  normalizeCoveredSets,
  normalizeStates,
  summarizeStates,
} from "./card_swap_core.js";
import {
  recognizeStarCardImages,
  renderCompactCardSheetBlob,
} from "./card_swap_vision.js";

const STORAGE_KEY = "lqsn_card_swap_state_v1";
const SUPPORTS_POPOVER = typeof HTMLElement !== "undefined" && Object.hasOwn(HTMLElement.prototype, "popover");
const CODE_QUICK_RE = /\bHC\d+-[A-Za-z0-9_-]{8,96}\b/;

function _createInitialProfile(book = getBook()) {
  return {
    name: "",
    states: createEmptyStates(book),
    coveredSets: new Array(book.sets.length).fill(false),
  };
}

const _ui = {
  loaded: false,
  serverLoaded: false,
  loading: false,
  recognizing: false,
  saveTimer: null,
  bookId: DEFAULT_BOOK_ID,
  me: _createInitialProfile(),
  // 临时对换对象（仅会话内存，不持久化，换完自动收尾）
  partner: null, // { name, hasCustomName, states, coveredSets, code }
  partnerInputOpen: false,
  showMyEditor: false,
  showPartnerEditor: false,
  importMyCodeOpen: false,
  confirmClearMe: false,
  myFilter: "all", // "all" | "incomplete" | "extra"
  myWave: 0, // 0 = 全部波次
  partnerFilter: "all",
  partnerWave: 0,
  includeMyCode: true,
  selection: null, // { fp, want: Set, give: Set }
  settleOpen: false,
  settleKeepExtra: new Set(),
  settleClosePartner: true,
  pasteFocus: null, // "me" | "partner" | null
  lastAnnounceMsg: "",
  copyTimers: new WeakMap(),
  toast: {
    timer: null,
    remainingMs: 0,
    startedAt: 0,
    paused: false,
    sticky: false,
    onAction: null,
    prevFocus: null,
    lastMsg: "",
  },
  bound: false,
};

function _headUrl(setObj) {
  const encoded = encodeURIComponent(setObj.head);
  if (window.location && window.location.protocol === "file:") {
    return `../data/hoopgirls/heads/${encoded}`;
  }
  return `/assets/heads/${encoded}`;
}

function _avatarHtml(setObj, cls = "cs-mini-avatar") {
  const url = _headUrl(setObj);
  return `<img class="${cls}" src="${url}" alt="" aria-hidden="true" loading="lazy" onerror="this.style.display='none'" />`;
}

// ---------- 顶层悬浮 Toast（遵循 Modern Web Guidance persistent-toast-notifications） ----------

function _ensureToastNodes() {
  let region = document.getElementById("cs-toast-region");
  if (!region) {
    region = document.createElement("div");
    region.id = "cs-toast-region";
    region.className = "cs-toast-region";
    region.setAttribute("role", "region");
    region.setAttribute("aria-label", "换卡提示");
    region.innerHTML = `
      <div id="cs-toast-live" class="cs-sr-only" aria-live="polite" aria-atomic="true"></div>
      <div id="cs-toast" class="cs-toast" popover="manual">
        <span class="cs-toast-text" id="cs-toast-text"></span>
        <div class="cs-toast-controls">
          <button type="button" class="cs-toast-action hidden" id="btn-cs-toast-action"></button>
          <button type="button" class="cs-toast-close" id="btn-cs-toast-close" popovertarget="cs-toast" popovertargetaction="hide" aria-label="关闭提示">✕</button>
        </div>
      </div>
    `;
    document.body.append(region);

    const toastEl = region.querySelector("#cs-toast");
    const actionBtn = region.querySelector("#btn-cs-toast-action");
    const closeBtn = region.querySelector("#btn-cs-toast-close");

    toastEl.addEventListener("pointerenter", _pauseToastTimer);
    toastEl.addEventListener("pointerleave", _resumeToastTimer);
    toastEl.addEventListener("focusin", _pauseToastTimer);
    toastEl.addEventListener("focusout", (e) => {
      if (!toastEl.contains(e.relatedTarget)) _resumeToastTimer();
    });

    actionBtn.addEventListener("click", () => {
      const fn = _ui.toast.onAction;
      _hideToast({ restoreFocus: true });
      if (typeof fn === "function") fn();
    });

    closeBtn.addEventListener("click", () => {
      _hideToast({ restoreFocus: true });
    });

    if (SUPPORTS_POPOVER) {
      toastEl.addEventListener("toggle", (e) => {
        if (e.newState === "closed") {
          _clearToastTimer();
          _ui.toast.onAction = null;
        }
      });
    }
  }
  return {
    region,
    liveEl: region.querySelector("#cs-toast-live"),
    toastEl: region.querySelector("#cs-toast"),
    textEl: region.querySelector("#cs-toast-text"),
    actionBtn: region.querySelector("#btn-cs-toast-action"),
  };
}

function _clearToastTimer() {
  if (_ui.toast.timer) {
    clearTimeout(_ui.toast.timer);
    _ui.toast.timer = null;
  }
}

function _pauseToastTimer() {
  if (_ui.toast.sticky || _ui.toast.paused || !_ui.toast.timer) return;
  _ui.toast.paused = true;
  const elapsed = Date.now() - _ui.toast.startedAt;
  _ui.toast.remainingMs = Math.max(1200, _ui.toast.remainingMs - elapsed);
  _clearToastTimer();
}

function _resumeToastTimer() {
  if (_ui.toast.sticky || !_ui.toast.paused) return;
  const toastEl = document.getElementById("cs-toast");
  if (!toastEl) return;
  if (toastEl.matches(":hover") || toastEl.contains(document.activeElement)) return;
  _ui.toast.paused = false;
  _ui.toast.startedAt = Date.now();
  _ui.toast.timer = setTimeout(() => _hideToast(), Math.max(1200, _ui.toast.remainingMs));
}

function _hideToast(opts = {}) {
  _clearToastTimer();
  _ui.toast.paused = false;
  _ui.toast.sticky = false;
  _ui.toast.onAction = null;
  const toastEl = document.getElementById("cs-toast");
  if (!toastEl) return;
  const hadFocus = toastEl.contains(document.activeElement);
  if (SUPPORTS_POPOVER && typeof toastEl.hidePopover === "function") {
    try {
      if (toastEl.matches(":popover-open")) toastEl.hidePopover();
    } catch (_) {}
  }
  toastEl.classList.remove("is-open");
  if ((hadFocus || opts.restoreFocus) && _ui.toast.prevFocus && _ui.toast.prevFocus.isConnected) {
    try {
      _ui.toast.prevFocus.focus({ preventScroll: true });
    } catch (_) {}
  }
  _ui.toast.prevFocus = null;
}

function _announceToast(msg, hasAction = false) {
  const clean = String(msg || "").trim();
  if (!clean) return;
  const text = hasAction ? `${clean}，可撤销` : clean;
  if (typeof document.ariaNotify === "function") {
    try {
      document.ariaNotify(text);
      return;
    } catch (_) {}
  }
  const { liveEl } = _ensureToastNodes();
  let spoken = text;
  if (spoken === _ui.toast.lastMsg) spoken += "\u00A0";
  _ui.toast.lastMsg = spoken;
  liveEl.textContent = "";
  requestAnimationFrame(() => {
    liveEl.textContent = spoken;
  });
}

function _showToast(msg, opts = {}) {
  const text = String(msg || "").trim();
  if (!text) {
    _hideToast();
    return;
  }
  const tone = opts.tone || "info"; // "info" | "ok" | "warn"
  const actionLabel = opts.actionLabel || "";
  const onAction = typeof opts.onAction === "function" ? opts.onAction : null;
  const sticky = Boolean(opts.sticky);
  const duration = Number(opts.duration) > 0
    ? Number(opts.duration)
    : (onAction ? 6500 : (tone === "warn" ? 4200 : 2800));

  const { toastEl, textEl, actionBtn } = _ensureToastNodes();
  _clearToastTimer();

  const active = document.activeElement;
  if (active && !toastEl.contains(active) && active !== document.body) {
    _ui.toast.prevFocus = active;
  }

  toastEl.className = `cs-toast is-${tone}`;
  textEl.textContent = text;
  if (actionLabel && onAction) {
    actionBtn.textContent = actionLabel;
    actionBtn.classList.remove("hidden");
    _ui.toast.onAction = onAction;
  } else {
    actionBtn.textContent = "";
    actionBtn.classList.add("hidden");
    _ui.toast.onAction = null;
  }

  if (SUPPORTS_POPOVER && typeof toastEl.showPopover === "function") {
    try {
      if (!toastEl.matches(":popover-open")) toastEl.showPopover();
    } catch (_) {}
  }
  toastEl.classList.add("is-open");

  _ui.toast.sticky = sticky;
  _ui.toast.paused = false;
  if (!sticky) {
    _ui.toast.remainingMs = duration;
    _ui.toast.startedAt = Date.now();
    _ui.toast.timer = setTimeout(() => {
      if (toastEl.matches(":hover") || toastEl.contains(document.activeElement)) {
        _ui.toast.paused = true;
        _ui.toast.remainingMs = 1500;
        return;
      }
      _hideToast();
    }, duration);
  }

  _announceToast(text, Boolean(actionLabel && onAction));
}

function _legacyCopyText(text) {
  const previousFocus = document.activeElement;
  const field = Object.assign(document.createElement("textarea"), { value: text });
  field.setAttribute("readonly", "");
  field.style.cssText = "position:fixed;inset-block-start:0;opacity:0;pointer-events:none;";
  document.body.append(field);
  field.select();
  try {
    return document.execCommand("copy");
  } catch (_) {
    return false;
  } finally {
    field.remove();
    previousFocus?.focus?.({ preventScroll: true });
  }
}

async function _copyTextWithFeedback(button, text, okLabel = "已复制") {
  if (!text) return false;
  let ok = false;
  try {
    if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
      await navigator.clipboard.writeText(text);
      ok = true;
    } else {
      ok = _legacyCopyText(text);
    }
  } catch (_) {
    ok = _legacyCopyText(text);
  }
  _reportCopyButton(button, ok, ok ? okLabel : "复制失败");
  return ok;
}

function _reportCopyButton(button, ok, label) {
  if (!button) return;
  const tip = button.parentElement?.querySelector(".cs-copy-tip");
  clearTimeout(_ui.copyTimers.get(button));
  button.removeAttribute("data-copied");
  button.removeAttribute("data-failed");
  let message = label || (ok ? "已复制" : "复制失败");
  if (message === _ui.lastAnnounceMsg) {
    message += "\u00A0";
  }
  _ui.lastAnnounceMsg = message;
  if (tip) tip.textContent = "";
  void button.offsetWidth;
  button.setAttribute(ok ? "data-copied" : "data-failed", "");
  if (tip) {
    requestAnimationFrame(() => {
      tip.textContent = message;
    });
  }
  _ui.copyTimers.set(
    button,
    setTimeout(() => {
      button.removeAttribute("data-copied");
      button.removeAttribute("data-failed");
      if (tip) tip.textContent = "";
    }, 2000)
  );
}

function _closePopoverById(id) {
  const el = $(id);
  if (!el) return;
  if (SUPPORTS_POPOVER && typeof el.hidePopover === "function") {
    try {
      if (el.matches(":popover-open")) el.hidePopover();
    } catch (_) {}
  } else {
    el.classList.remove("is-open");
  }
}

// ---------- 本地与服务端持久化（仅持久化我的卡集，不保留过期朋友卡册） ----------

function _serializeStore() {
  const book = getBook(_ui.bookId);
  return {
    schema: 1,
    book_id: book.id,
    updated_at: new Date().toISOString(),
    me: {
      name: String(_ui.me.name || "").trim().slice(0, 24),
      states: normalizeStates(_ui.me.states, book),
      coveredSets: normalizeCoveredSets(_ui.me.coveredSets, _ui.me.states, book),
    },
    friends: [],
    active_friend_id: "",
  };
}

function _hydrateStore(raw) {
  if (!raw || typeof raw !== "object") return;
  const book = getBook(raw.book_id || DEFAULT_BOOK_ID);
  _ui.bookId = book.id;
  if (raw.me && typeof raw.me === "object") {
    _ui.me = {
      name: String(raw.me.name || "").trim().slice(0, 24),
      states: normalizeStates(raw.me.states, book),
      coveredSets: normalizeCoveredSets(raw.me.coveredSets, raw.me.states, book),
    };
  }
  const mySum = summarizeStates(_ui.me.states, _ui.me.coveredSets, book);
  _ui.showMyEditor = mySum.hasAnyData && !_ui.partner;
}

function _saveStoreSoon() {
  const payload = _serializeStore();
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(payload));
  } catch (_) {}
  if (!state.online) return;
  if (_ui.saveTimer) clearTimeout(_ui.saveTimer);
  _ui.saveTimer = setTimeout(async () => {
    _ui.saveTimer = null;
    try {
      await fetch("/api/card-swap", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
    } catch (_) {}
  }, 360);
}

async function _loadStoreOnce(forceServer = false) {
  if (_ui.loading) return false;
  if (_ui.loaded && (!forceServer || !state.online)) return false;
  if (_ui.loaded && _ui.serverLoaded && !forceServer) return false;
  _ui.loading = true;
  let hydrated = false;
  try {
    let localData = null;
    try {
      const txt = localStorage.getItem(STORAGE_KEY);
      if (txt) localData = JSON.parse(txt);
    } catch (_) {}

    let serverData = null;
    if (state.online) {
      try {
        const resp = await fetch("/api/card-swap", { cache: "no-store" });
        if (resp.ok) {
          const js = await resp.json();
          if (js && js.ok && js.state && typeof js.state === "object") {
            serverData = js.state;
          }
          _ui.serverLoaded = true;
        }
      } catch (_) {}
    }

    const sTime = Date.parse(serverData?.updated_at || "") || 0;
    const lTime = Date.parse(localData?.updated_at || "") || 0;
    if (!_ui.loaded) {
      const chosen = serverData && sTime >= lTime ? serverData : (localData || serverData);
      if (chosen) {
        _hydrateStore(chosen);
        hydrated = true;
      }
      if (state.online && localData && lTime > sTime) {
        _saveStoreSoon();
      }
    } else if (serverData && sTime > lTime) {
      _hydrateStore(serverData);
      hydrated = true;
    } else if (state.online && localData && lTime > sTime) {
      _saveStoreSoon();
    }
    _ui.loaded = true;
  } finally {
    _ui.loading = false;
  }
  return hydrated;
}

// ---------- 临时对方 & 撮合勾选管理 ----------

function _partnerDisplayName(partner = _ui.partner) {
  if (!partner) return "对方";
  return partner.hasCustomName && partner.name ? partner.name : "对方";
}

function _ensurePartner() {
  if (_ui.partner) return _ui.partner;
  const book = getBook(_ui.bookId);
  _ui.partner = {
    name: "",
    hasCustomName: false,
    states: createEmptyStates(book),
    coveredSets: new Array(book.sets.length).fill(false),
    code: "",
  };
  return _ui.partner;
}

function _clearPartner(opts = {}) {
  const prevPartner = _ui.partner ? structuredClone(_ui.partner) : null;
  const book = getBook(_ui.bookId);
  const mySum = summarizeStates(_ui.me.states, _ui.me.coveredSets, book);
  _ui.partner = null;
  _ui.partnerInputOpen = false;
  _ui.showPartnerEditor = false;
  _ui.pasteFocus = null;
  if (mySum.hasAnyData) _ui.showMyEditor = true;
  _ui.selection = null;
  _ui.settleOpen = false;
  _ui.settleKeepExtra = new Set();
  renderCardSwapView();
  if (opts.toast && prevPartner) {
    _showToast("已结束本次比对", {
      tone: "info",
      actionLabel: "撤销",
      onAction: () => {
        _ui.partner = prevPartner;
        _ui.pasteFocus = "partner";
        _ui.showMyEditor = false;
        _ui.selection = null;
        renderCardSwapView();
        _showToast("已恢复刚才的比对对象", { tone: "info" });
      },
    });
  }
}

function _planFingerprint(plan) {
  return plan.want.map((c) => c.id).join(",") + "|" + plan.give.map((c) => c.id).join(",");
}

function _getSelectionForPlan(plan) {
  const fp = _planFingerprint(plan);
  if (_ui.selection && _ui.selection.fp === fp) return _ui.selection;
  _ui.selection = {
    fp,
    want: new Set(plan.totalPaired > 0 ? plan.suggestedWantIds : plan.want.map((c) => c.id)),
    give: new Set(plan.totalPaired > 0 ? plan.suggestedGiveIds : plan.give.map((c) => c.id)),
  };
  return _ui.selection;
}

// 智能决定 Ctrl+V 贴图落点（与是否展开解耦：待命优先落自己，比对中优先落对方，点哪块面板角标即跟随到哪块）
function _resolvePasteTarget() {
  const book = getBook(_ui.bookId);
  const mySum = summarizeStates(_ui.me.states, _ui.me.coveredSets, book);
  if (!mySum.hasAnyData) return "me";
  if (mySum.coveredCount < book.sets.length) {
    return _ui.pasteFocus === "partner" ? "partner" : "me";
  }
  if (_ui.pasteFocus === "me" || _ui.pasteFocus === "partner") {
    return _ui.pasteFocus;
  }
  return _ui.partner ? "partner" : "me";
}

function _syncPasteTargetIndicators(root) {
  if (!root) return;
  const activeTarget = _resolvePasteTarget();
  root.querySelectorAll("[data-cs-paste-btn]").forEach((btn) => {
    const active = btn.dataset.csPasteBtn === activeTarget;
    btn.classList.toggle("is-paste-active", active);
    const kbd = btn.querySelector(".cs-kbd");
    if (kbd) kbd.hidden = !active;
  });
  root.querySelectorAll(".cs-import-dock[data-cs-focus-scope]").forEach((dock) => {
    dock.classList.toggle("is-paste-active", dock.dataset.csFocusScope === activeTarget);
  });
}

function _getMissingSetNames(summary, book) {
  return book.sets
    .filter((s) => !summary.perSet[s.idx]?.covered)
    .map((s) => s.name);
}

// 显式「粘贴剪贴板截图」按钮：直接读取剪贴板图片并明确落入指定对象
async function _handleClipboardReadClick(target) {
  _ui.pasteFocus = target;
  const targetLabel = target === "me" ? "我的卡集" : "对方卡集";

  if (!navigator.clipboard || typeof navigator.clipboard.read !== "function") {
    renderCardSwapView();
    _showToast(`当前浏览器不支持一键读取剪贴板，请直接按 Ctrl+V 粘贴（将录入${targetLabel}）`, { tone: "info" });
    return;
  }

  try {
    const clipItems = await navigator.clipboard.read();
    const imgFiles = [];
    let textFallback = "";
    for (const item of clipItems) {
      const imgType = (item.types || []).find((t) => t.startsWith("image/"));
      if (imgType) {
        const blob = await item.getType(imgType);
        if (blob) imgFiles.push(blob);
      } else if (!textFallback && (item.types || []).includes("text/plain")) {
        const tb = await item.getType("text/plain");
        if (tb) textFallback = await tb.text();
      }
    }
    if (imgFiles.length) {
      await _handleImportImages(target, imgFiles);
      return;
    }
    if (textFallback && CODE_QUICK_RE.test(textFallback)) {
      _handleImportCodeOrLink(textFallback, target === "me" ? "me" : "partner");
      return;
    }
    renderCardSwapView();
    _showToast("剪贴板里暂无截图，请先截图或复制图片后再点（或直接按 Ctrl+V）", { tone: "warn" });
  } catch (_) {
    renderCardSwapView();
    _showToast(`未能直接读取剪贴板权限，请直接按 Ctrl+V 粘贴（将录入${targetLabel}）`, { tone: "info" });
  }
}

// ---------- 截图识别 & 短码导入 ----------

async function _handleImportImages(target, files, opts = {}) {
  if (_ui.recognizing) {
    _showToast("正在识别上一批截图，请稍候…", { tone: "info" });
    return;
  }
  const list = [...(files || [])].filter((f) => f && (!f.type || f.type.startsWith("image/")));
  if (!list.length) return;

  const book = getBook(_ui.bookId);
  const isMe = target === "me";
  const freshPartner = !isMe && (Boolean(opts.replacePartner) || !_ui.partner || _ui.partnerInputOpen);
  const baseStates = isMe
    ? _ui.me.states
    : (freshPartner ? createEmptyStates(book) : _ui.partner.states);
  const baseCoveredSets = isMe
    ? _ui.me.coveredSets
    : (freshPartner ? new Array(book.sets.length).fill(false) : _ui.partner.coveredSets);

  _ui.recognizing = true;
  _showToast(`正在识别 ${list.length} 张截图…`, { tone: "info", sticky: true });

  let res = null;
  try {
    res = await recognizeStarCardImages(list, {
      bookId: _ui.bookId,
      baseStates,
      baseCoveredSets,
    });
  } catch (err) {
    _showToast(`识别失败：${err?.message || err}`, { tone: "warn" });
    return;
  } finally {
    _ui.recognizing = false;
  }

  if (!res.ok) {
    _showToast(res.error || "未识别到卡集格子，请截取游戏内「分享我的卡集」窗口", { tone: "warn" });
    return;
  }

  let targetLabel = "我的卡集";
  let prevMyStates = null;
  let prevMyCovered = null;
  let hadPrevMy = false;
  if (isMe) {
    prevMyStates = structuredClone(_ui.me.states);
    prevMyCovered = structuredClone(_ui.me.coveredSets);
    hadPrevMy = summarizeStates(prevMyStates, prevMyCovered, book).hasAnyData;
    _ui.me.states = res.states;
    _ui.me.coveredSets = res.coveredSets;
    _ui.selection = null;
    _ui.settleOpen = false;
    _ui.confirmClearMe = false;
    if (!_ui.partner) {
      _ui.showMyEditor = true;
    }
    _ui.pasteFocus = "me";
    _saveStoreSoon();
  } else {
    const wasIdle = !_ui.partner;
    const prevName = !freshPartner && _ui.partner?.hasCustomName ? _ui.partner.name : "";
    _ui.partner = {
      name: prevName,
      hasCustomName: Boolean(prevName),
      states: res.states,
      coveredSets: res.coveredSets,
      code: encodeCardCode(res.states, _ui.bookId),
    };
    _ui.partnerInputOpen = false;
    if (wasIdle) _ui.showMyEditor = false;
    _ui.selection = null;
    _ui.settleOpen = false;
    _ui.pasteFocus = "partner";
    targetLabel = _partnerDisplayName(_ui.partner) + "卡集";
  }

  const targetNames = (res.recognizedSetNames || []).join("、");
  const missingNames = _getMissingSetNames(res.summary, book);
  const unmatchedHint = res.unmatchedCount > 0
    ? ` · 另有 ${res.unmatchedCount} 张未认出`
    : "";

  let msg = "";
  if (missingNames.length > 0) {
    msg = `已录入${targetLabel}：${targetNames}（${res.summary.coveredCount}/${book.sets.length} 套，还差 ${missingNames.join("、")}）${unmatchedHint}`;
  } else {
    msg = `已补齐${targetLabel}（${book.sets.length}/${book.sets.length} 套 · 已集 ${res.summary.owned}/${res.summary.total} · 可送 ${res.summary.extra}）${unmatchedHint}`;
  }

  renderCardSwapView();
  _showToast(msg, {
    tone: res.unmatchedCount > 0 ? "warn" : "ok",
    actionLabel: isMe && hadPrevMy ? "撤销" : "",
    onAction: isMe && hadPrevMy
      ? () => {
          _ui.me.states = prevMyStates;
          _ui.me.coveredSets = prevMyCovered;
          _ui.selection = null;
          _saveStoreSoon();
          renderCardSwapView();
          _showToast("已恢复贴图前的我的卡集", { tone: "info" });
        }
      : null,
  });
}

function _handleImportCodeOrLink(rawText, mode = "partner") {
  const parsed = extractSharePayloadFromText(rawText);
  if (!parsed) {
    _showToast("未识别到有效的换卡码或换卡链接", { tone: "warn" });
    return false;
  }
  if (!parsed.ok) {
    _showToast(parsed.error || "换卡码校验失败", { tone: "warn" });
    return false;
  }

  const book = getBook(parsed.bookId);
  if (mode === "me") {
    const prevStates = structuredClone(_ui.me.states);
    const prevCovered = structuredClone(_ui.me.coveredSets);
    const prevName = _ui.me.name;
    const hadPrev = summarizeStates(prevStates, prevCovered, book).hasAnyData;

    _ui.bookId = parsed.bookId;
    _ui.me.states = parsed.states;
    _ui.me.coveredSets = parsed.coveredSets;
    if (parsed.name && !_ui.me.name) _ui.me.name = parsed.name;
    _ui.importMyCodeOpen = false;
    _ui.confirmClearMe = false;
    if (!_ui.partner) _ui.showMyEditor = true;
    _ui.pasteFocus = "me";
    _ui.selection = null;
    _ui.settleOpen = false;
    _saveStoreSoon();
    renderCardSwapView();

    const s = summarizeStates(_ui.me.states, _ui.me.coveredSets, book);
    _showToast(`已导入我的卡集（${s.owned}/${s.total} · 可送 ${s.extra}）`, {
      tone: "ok",
      actionLabel: hadPrev ? "撤销" : "",
      onAction: hadPrev
        ? () => {
            _ui.me.states = prevStates;
            _ui.me.coveredSets = prevCovered;
            _ui.me.name = prevName;
            _ui.selection = null;
            _saveStoreSoon();
            renderCardSwapView();
            _showToast("已恢复之前的我的卡集", { tone: "info" });
          }
        : null,
    });
    return true;
  }

  const wasIdle = !_ui.partner;
  const cleanName = String(parsed.name || "").trim().slice(0, 24);
  _ui.partner = {
    name: cleanName,
    hasCustomName: Boolean(cleanName),
    states: parsed.states,
    coveredSets: parsed.coveredSets,
    code: parsed.code || encodeCardCode(parsed.states, parsed.bookId),
  };
  _ui.partnerInputOpen = false;
  _ui.showPartnerEditor = false;
  if (wasIdle) _ui.showMyEditor = false;
  _ui.selection = null;
  _ui.settleOpen = false;
  _ui.pasteFocus = "partner";
  renderCardSwapView();

  const plan = computeSwapPlan(_ui.me.states, _ui.partner.states, _ui.bookId);
  const mySum = summarizeStates(_ui.me.states, _ui.me.coveredSets, book);
  const who = _ui.partner.hasCustomName ? `「${_ui.partner.name}」` : "对方卡集";
  let tip = "";
  if (!mySum.hasAnyData) {
    tip = "请先导入你的卡集即可算出清单";
  } else if (plan.totalPaired > 0) {
    tip = `可互换 ${plan.totalPaired} 对`;
  } else if (plan.hasAnyMatch) {
    tip = `想要 ${plan.totalWant} / 可给 ${plan.totalGive}`;
  } else {
    tip = "暂无互补";
  }
  _showToast(`已载入${who} · ${tip}`, { tone: "ok" });
  return true;
}

// ---------- 渲染工具 ----------

function _renderRarityDotsHtml(byRarity, kind) {
  return RARITY_ORDER.map((rk) => {
    const m = RARITY_META[rk];
    const n = byRarity[rk][kind] || 0;
    return `<span class="cs-rar-mini is-${rk}">${m.short}${n}</span>`;
  }).join("");
}

function _renderCoveragePillsHtml(summary, book) {
  return `
    <div class="cs-cov-strip" aria-label="${book.sets.length} 套特刊录入进度">
      ${book.sets.map((s) => {
        const ps = summary.perSet[s.idx];
        const done = Boolean(ps?.covered);
        return `
          <span class="cs-cov-item ${done ? "is-done" : "is-pending"}" title="${esc(s.name)}：${done ? `已录 ${ps.owned}/10` : "待补截图"}">
            ${_avatarHtml(s, "cs-cov-avatar")}
            <span class="cs-cov-name">${esc(s.name)}</span>
            <span class="cs-cov-state" aria-hidden="true">${done ? "✓" : ""}</span>
          </span>
        `;
      }).join("")}
    </div>
  `;
}

function _renderImportDockHtml(scope, summary, book, opts = {}) {
  const isMe = scope === "me";
  const isPartial = summary.hasAnyData && summary.coveredCount < book.sets.length;
  const missingNames = _getMissingSetNames(summary, book);
  const activePaste = _resolvePasteTarget() === scope;
  const kbdHtml = `<kbd class="cs-kbd" aria-hidden="true" ${activePaste ? "" : "hidden"}>Ctrl+V</kbd>`;
  const uploadBtnId = opts.uploadBtnId || (isMe ? "btn-cs-my-upload" : "btn-cs-partner-upload-inline");
  const pasteBtnId = opts.pasteBtnId || (isMe ? "btn-cs-my-paste" : "btn-cs-partner-paste");
  const manualBtnId = opts.manualBtnId || "";
  const importCodeBtnId = opts.importCodeBtnId || "";
  const labelName = opts.labelName || (isMe ? "我的卡集" : "对方卡集");

  if (isPartial) {
    return `
      <div class="cs-import-dock is-partial ${activePaste ? "is-paste-active" : ""}" data-cs-drop="${scope}" data-cs-focus-scope="${scope}">
        <div class="cs-import-partial-top">
          <div class="cs-import-partial-info">
            <div class="cs-import-partial-title">
              <strong>已录 ${summary.coveredCount}/${book.sets.length} 套</strong>
              <span class="cs-import-missing-text">还差 ${esc(missingNames.join("、"))} — 翻页截第 2 张传进来即可补齐</span>
            </div>
            <progress class="cs-cov-progress" value="${summary.coveredCount}" max="${book.sets.length}" aria-label="${esc(labelName)}录入进度 ${summary.coveredCount}/${book.sets.length}"></progress>
          </div>
          <div class="cs-import-actions">
            <button type="button" class="action-btn action-btn-primary action-btn-sm" id="${uploadBtnId}">补传第 2 张</button>
            <button type="button" class="action-btn action-btn-sm cs-paste-btn ${activePaste ? "is-paste-active" : ""}" id="${pasteBtnId}" data-cs-paste-btn="${scope}">粘贴剪贴板图${kbdHtml}</button>
          </div>
        </div>
        ${_renderCoveragePillsHtml(summary, book)}
      </div>
    `;
  }

  const titleText = isMe
    ? "第一步：导入你的卡集截图（支持一次选 2 张）"
    : `导入${esc(labelName)}截图（支持一次选 2 张）`;
  const subText = "兼容游戏内「分享我的卡集」和「生成分享图」两种截图；拖入此框、点选文件，或直接粘贴刚截好的图";

  return `
    <div class="cs-import-dock is-empty ${activePaste ? "is-paste-active" : ""}" data-cs-drop="${scope}" data-cs-focus-scope="${scope}">
      <div class="cs-import-empty-head">
        <div class="cs-import-empty-copy">
          <div class="cs-import-empty-title">${titleText}</div>
          <div class="cs-import-empty-sub">${subText}</div>
        </div>
        <div class="cs-import-actions">
          <button type="button" class="action-btn action-btn-primary" id="${uploadBtnId}">选择截图（可多选）</button>
          <button type="button" class="action-btn cs-paste-btn ${activePaste ? "is-paste-active" : ""}" id="${pasteBtnId}" data-cs-paste-btn="${scope}">粘贴剪贴板截图${kbdHtml}</button>
          ${importCodeBtnId ? `<button type="button" class="action-btn" id="${importCodeBtnId}">导入换卡码</button>` : ""}
          ${manualBtnId ? `<button type="button" class="action-btn" id="${manualBtnId}">手动点格</button>` : ""}
        </div>
      </div>
      ${_renderCoveragePillsHtml(summary, book)}
    </div>
  `;
}

function _renderMyCodeImportBarHtml() {
  if (!_ui.importMyCodeOpen) return "";
  return `
    <div class="cs-inline-import-bar">
      <span class="cs-inline-import-label">同步我的卡集</span>
      <input
        type="text"
        id="cs-my-code-input"
        class="ctrl-input grow"
        autocomplete="off"
        spellcheck="false"
        placeholder="粘贴你的换卡码或链接（贴入即自动同步）…"
        aria-label="粘贴我的换卡码或链接"
      />
      <button type="button" class="action-btn action-btn-primary action-btn-sm" id="btn-cs-confirm-my-code">导入</button>
      <button type="button" class="action-btn action-btn-sm" id="btn-cs-cancel-my-code">取消</button>
    </div>
  `;
}

function _renderSetMatrixHtml(states, coveredSets, scope, book) {
  const summary = summarizeStates(states, coveredSets, book);
  const waves = getBookWaves(book);
  const filterKey = scope === "me" ? _ui.myFilter : _ui.partnerFilter;
  const waveKey = scope === "me" ? _ui.myWave : _ui.partnerWave;

  const filteredSets = book.sets.filter((s) => {
    if (waveKey > 0 && (Number(s.wave) || 1) !== waveKey) return false;
    const ps = summary.perSet[s.idx];
    if (filterKey === "incomplete") return !ps.complete;
    if (filterKey === "extra") return ps.extra > 0;
    return true;
  });

  const waveButtons = waves.length > 1
    ? `
      <div class="cs-filter-group" role="group" aria-label="按波次筛选">
        <button type="button" class="cs-filter-pill ${waveKey === 0 ? "active" : ""}" data-cs-wave-scope="${scope}" data-cs-wave="0">全部波次</button>
        ${waves.map((w) => `<button type="button" class="cs-filter-pill ${waveKey === w ? "active" : ""}" data-cs-wave-scope="${scope}" data-cs-wave="${w}">第 ${w} 波</button>`).join("")}
      </div>
    `
    : "";

  const isScrollable = book.sets.length > 8;

  const cardsHtml = filteredSets.length
    ? filteredSets
        .map((s) => {
          const ps = summary.perSet[s.idx];
          const base = s.idx * book.slotsPerSet;
          const tilesHtml = [];
          for (let k = 0; k < book.slotsPerSet; k++) {
            const slot = k + 1;
            const st = states[base + k];
            const rar = getSlotRarity(slot);
            const stateCls = st === CARD_STATE.EXTRA ? "is-extra" : (st === CARD_STATE.OWNED ? "is-owned" : "is-missing");
            const stateText = st === CARD_STATE.EXTRA ? "多" : (st === CARD_STATE.OWNED ? "有" : "缺");
            tilesHtml.push(`
              <button
                type="button"
                class="cs-tile ${stateCls} is-rar-${rar}"
                data-cs-tile-scope="${scope}"
                data-cs-idx="${base + k}"
                aria-label="${esc(s.name)}${slot} ${RARITY_META[rar].label} ${stateText}"
                title="${esc(s.name)}${slot}（${RARITY_META[rar].label}）· 点击切换"
              >
                <span class="cs-tile-num">${slot}</span>
                <span class="cs-tile-mark">${st === CARD_STATE.EXTRA ? "多" : ""}</span>
              </button>
            `);
          }
          const badge = ps.complete
            ? `<span class="cs-set-badge is-done">10/10</span>`
            : ps.covered
              ? `<span class="cs-set-badge">${ps.owned}/10 · 多${ps.extra}</span>`
              : `<span class="cs-set-badge is-uncovered">未录</span>`;
          return `
            <div class="cs-set-card ${ps.complete ? "is-complete" : ""}">
              <div class="cs-set-head">
                <div class="cs-set-char">
                  ${_avatarHtml(s, "cs-set-avatar")}
                  <span class="cs-set-name">${esc(s.name)}</span>
                </div>
                ${badge}
              </div>
              <div class="cs-tile-grid">${tilesHtml.join("")}</div>
            </div>
          `;
        })
        .join("")
    : `<div class="cs-sets-empty">当前筛选下没有特刊</div>`;

  const clearControlsHtml = scope === "me" && summary.hasAnyData
    ? (_ui.confirmClearMe
        ? `
          <span class="cs-clear-confirm">
            <span>清空全部卡？</span>
            <button type="button" class="mini-btn cs-danger-confirm-btn" id="btn-cs-clear-me-confirm">确认</button>
            <button type="button" class="mini-btn" id="btn-cs-clear-me-cancel">取消</button>
          </span>
        `
        : `<button type="button" class="mini-btn cs-danger-btn" id="btn-cs-clear-me">清空</button>`)
    : "";

  return `
    <div class="cs-matrix-toolbar">
      <div class="cs-matrix-toolbar-left">
        <div class="cs-filter-group" role="group" aria-label="筛选特刊">
          <button type="button" class="cs-filter-pill ${filterKey === "all" ? "active" : ""}" data-cs-filter-scope="${scope}" data-cs-filter="all">全部 ${book.sets.length}</button>
          <button type="button" class="cs-filter-pill ${filterKey === "incomplete" ? "active" : ""}" data-cs-filter-scope="${scope}" data-cs-filter="incomplete">未齐</button>
          <button type="button" class="cs-filter-pill ${filterKey === "extra" ? "active" : ""}" data-cs-filter-scope="${scope}" data-cs-filter="extra">可送</button>
        </div>
        ${waveButtons}
      </div>
      <div class="cs-matrix-toolbar-right">
        <span class="cs-legend-inline" aria-hidden="true">
          <span class="cs-lg-dot is-missing"></span>缺
          <span class="cs-lg-dot is-owned"></span>有
          <span class="cs-lg-dot is-extra">多</span>可送
        </span>
        ${clearControlsHtml}
      </div>
    </div>
    <div class="cs-sets-grid ${isScrollable ? "is-scrollable" : ""}">
      ${cardsHtml}
    </div>
  `;
}

function _renderTradeChipHtml(card, side, selected, setObj) {
  const badge = card.completesSet
    ? `<span class="cs-chip-tag is-finish">${side === "want" ? "齐套" : "帮齐套"}</span>`
    : (card.missingInSet === 2 ? `<span class="cs-chip-tag">差2</span>` : "");
  return `
    <button
      type="button"
      class="cs-trade-chip is-${card.rarity} ${selected ? "is-selected" : ""}"
      data-cs-toggle-side="${side}"
      data-cs-card-id="${esc(card.id)}"
      aria-pressed="${selected ? "true" : "false"}"
    >
      ${_avatarHtml(setObj, "cs-chip-avatar")}
      <span class="cs-chip-label">${esc(card.label)}</span>
      ${badge}
      <span class="cs-chip-check" aria-hidden="true">${selected ? "✓" : "+"}</span>
    </button>
  `;
}

function _renderPartnerInputRowHtml(isSwitch = false) {
  const activePaste = _resolvePasteTarget() === "partner";
  const kbdHtml = `<kbd class="cs-kbd" aria-hidden="true" ${activePaste ? "" : "hidden"}>Ctrl+V</kbd>`;
  return `
    <div class="cs-partner-input-row ${isSwitch ? "is-switch" : ""}">
      <input
        type="text"
        id="cs-quick-code-input"
        class="ctrl-input grow"
        autocomplete="off"
        spellcheck="false"
        placeholder="${isSwitch ? "粘贴下一位的换卡码或链接（贴入即自动切换）…" : "粘贴对方换卡码或链接（贴入即自动比对）…"}"
        aria-label="粘贴对方换卡码或链接"
      />
      <button type="button" class="action-btn action-btn-sm" id="btn-cs-import-code">比对</button>
      <button type="button" class="action-btn action-btn-sm" id="btn-cs-partner-upload">选对方截图</button>
      <button type="button" class="action-btn action-btn-sm cs-paste-btn ${activePaste ? "is-paste-active" : ""}" id="btn-cs-partner-paste-bar" data-cs-paste-btn="partner">粘贴对方图${kbdHtml}</button>
      ${isSwitch ? `<button type="button" class="action-btn action-btn-sm" id="btn-cs-cancel-switch">取消</button>` : ""}
    </div>
  `;
}

function _renderSwapStageHtml(book) {
  const mySum = summarizeStates(_ui.me.states, _ui.me.coveredSets, book);
  const partner = _ui.partner;

  // 待命态：清爽单行入口条，贴码/贴图/拖图即刻比对，不留存朋友卡册
  if (!partner) {
    return `
      <section class="panel cs-stage-panel cs-partner-idle" data-cs-drop="partner" data-cs-focus-scope="partner">
        <div class="cs-partner-idle-head">
          <div class="cs-hero-title-row">
            <h3 class="cs-panel-sub-title">${mySum.hasAnyData ? "即时比对换卡" : "第二步：即时比对换卡"}</h3>
            <span class="cs-meta-pill">贴码即出结果 · 换完即清不留存</span>
          </div>
        </div>
        ${_renderPartnerInputRowHtml(false)}
      </section>
    `;
  }

  const frSum = summarizeStates(partner.states, partner.coveredSets, book);
  const plan = computeSwapPlan(_ui.me.states, partner.states, _ui.bookId);
  const sel = _getSelectionForPlan(plan);
  const myCode = encodeCardCode(_ui.me.states, _ui.bookId);
  const hasSel = sel.want.size > 0 || sel.give.size > 0;
  const previewText = formatSwapMessage(plan, {
    mode: hasSel ? "selected" : "all",
    // 仅当链接真的带了对方昵称时才拼接名字，纯短码/截图不带「朋友 1 / 好友」假名
    friendName: partner.hasCustomName ? partner.name : "",
    selectedWantIds: sel.want,
    selectedGiveIds: sel.give,
    shareCode: _ui.includeMyCode && mySum.hasAnyData ? myCode : "",
  });

  const activeTiers = RARITY_ORDER.filter((rKey) => {
    const t = plan.tiers[rKey];
    return t.want.length > 0 || t.give.length > 0;
  });

  const tiersHtml = activeTiers.length
    ? activeTiers
        .map((rKey) => {
          const tier = plan.tiers[rKey];
          const m = tier.meta;
          const rangeTxt = rKey === "prism" ? "9～10" : (rKey === "gold" ? "5～8" : "1～4");
          const pairPill = tier.pairedCount > 0
            ? `<span class="cs-pair-pill is-${rKey}">可换 ${tier.pairedCount} 对</span>`
            : `<span class="cs-pair-pill is-neutral">单边互补</span>`;

          return `
            <div class="cs-tier-card is-${rKey}">
              <div class="cs-tier-head">
                <span class="cs-tier-title">
                  <span class="cs-tier-dot is-${rKey}" aria-hidden="true"></span>
                  ${m.label}
                  <span class="cs-tier-range">${rangeTxt}</span>
                </span>
                ${pairPill}
              </div>
              <div class="cs-tier-cols">
                <div class="cs-tier-col">
                  <div class="cs-tier-col-head">
                    <span>我想要</span>
                    <span class="cs-tier-col-cnt">${tier.want.length}</span>
                  </div>
                  <div class="cs-chip-list">
                    ${tier.want.length
                      ? tier.want.map((c) => _renderTradeChipHtml(c, "want", sel.want.has(c.id), book.sets[c.setIdx])).join("")
                      : `<span class="cs-col-empty">无</span>`}
                  </div>
                </div>
                <div class="cs-tier-col">
                  <div class="cs-tier-col-head">
                    <span>我能给</span>
                    <span class="cs-tier-col-cnt">${tier.give.length}</span>
                  </div>
                  <div class="cs-chip-list">
                    ${tier.give.length
                      ? tier.give.map((c) => _renderTradeChipHtml(c, "give", sel.give.has(c.id), book.sets[c.setIdx])).join("")
                      : `<span class="cs-col-empty">无</span>`}
                  </div>
                </div>
              </div>
            </div>
          `;
        })
        .join("")
    : `<div class="cs-no-match-box">目前暂无互补卡片</div>`;

  // 换完销账内联确认条
  let settleHtml = "";
  if (_ui.settleOpen && hasSel) {
    const recCards = plan.want.filter((c) => sel.want.has(c.id));
    const sentCards = plan.give.filter((c) => sel.give.has(c.id));
    settleHtml = `
      <div class="cs-settle-box">
        <div class="cs-settle-head">
          <strong>确认销账</strong>
          <button type="button" class="link-btn" id="btn-cs-settle-cancel">取消</button>
        </div>
        <div class="cs-settle-body">
          ${recCards.length ? `<div class="cs-settle-row"><span class="cs-settle-tag is-in">收到</span><span>${recCards.map((c) => esc(c.label)).join("、")}</span></div>` : ""}
          ${sentCards.length ? `
            <div class="cs-settle-row is-out-wrap">
              <span class="cs-settle-tag is-out">送出</span>
              <div class="cs-settle-sent-list">
                ${sentCards.map((c) => {
                  const keep = _ui.settleKeepExtra.has(c.id);
                  return `
                    <label class="cs-keep-extra-pill ${keep ? "is-keep" : ""}" title="送出 1 张后若仍有多余请勾选">
                      <input type="checkbox" data-cs-keep-extra="${esc(c.id)}" ${keep ? "checked" : ""} />
                      <span>${esc(c.label)}${keep ? " · 留多" : ""}</span>
                    </label>
                  `;
                }).join("")}
              </div>
            </div>
          ` : ""}
        </div>
        <div class="cs-settle-foot">
          <label class="cs-chk-inline">
            <input type="checkbox" id="cs-chk-settle-close" ${_ui.settleClosePartner ? "checked" : ""} />
            <span>销账后结束本次比对</span>
          </label>
          <button type="button" class="action-btn action-btn-primary action-btn-sm" id="btn-cs-settle-confirm">确认更新库存</button>
        </div>
      </div>
    `;
  }

  const headlineHtml = partner.hasCustomName
    ? `正在与 <strong>${esc(partner.name)}</strong> 比对`
    : "正在与对方比对";

  return `
    <section class="panel cs-stage-panel" data-cs-drop="partner" data-cs-focus-scope="partner">
      <div class="cs-partner-bar">
        <div class="cs-partner-bar-left">
          <span class="cs-partner-badge" aria-hidden="true">⇄</span>
          <span class="cs-partner-headline">${headlineHtml}</span>
          <span class="cs-meta-pill">${frSum.hasAnyData ? `${frSum.owned}/${frSum.total} · 可送 ${frSum.extra}` : "待录入"}</span>
          ${frSum.hasAnyData && frSum.coveredCount < book.sets.length ? `<span class="cs-meta-pill is-warn">已录 ${frSum.coveredCount}/${book.sets.length} 套</span>` : ""}
        </div>
        <div class="cs-partner-bar-actions">
          <button type="button" class="action-btn action-btn-sm" id="btn-cs-toggle-partner-editor" aria-expanded="${_ui.showPartnerEditor ? "true" : "false"}">${_ui.showPartnerEditor ? "收起对方卡集" : "看对方卡集"}</button>
          <button type="button" class="action-btn action-btn-sm" id="btn-cs-switch-partner" aria-expanded="${_ui.partnerInputOpen ? "true" : "false"}">换一位</button>
          <button type="button" class="action-btn action-btn-sm cs-danger-btn" id="btn-cs-clear-partner" title="结束本次比对">结束</button>
        </div>
      </div>

      ${_ui.partnerInputOpen ? _renderPartnerInputRowHtml(true) : ""}

      ${_ui.showPartnerEditor ? `
        <div class="cs-sub-editor">
          ${_renderSetMatrixHtml(partner.states, partner.coveredSets, "partner", book)}
        </div>
      ` : ""}

      ${frSum.hasAnyData && frSum.coveredCount < book.sets.length ? _renderImportDockHtml("partner", frSum, book, {
        uploadBtnId: "btn-cs-partner-upload-inline",
        pasteBtnId: "btn-cs-partner-paste",
        labelName: _partnerDisplayName(partner) + "卡集",
      }) : ""}

      ${!mySum.hasAnyData ? `
        <div class="cs-drop-callout">
          <div>
            <strong>还差录入你的卡集</strong>
            <p class="panel-sub">在上方导入你的 1～2 张截图后，立即自动算出可换清单</p>
          </div>
          <button type="button" class="action-btn action-btn-primary" id="btn-cs-open-my-upload">选择我的截图</button>
        </div>
      ` : `
        <div class="cs-fair-strip">
          <div class="cs-fair-kpis">
            <span class="cs-fair-headline">${plan.totalPaired > 0 ? `可互换 <strong>${plan.totalPaired}</strong> 对` : (plan.hasAnyMatch ? `单边可补 ${plan.totalWant + plan.totalGive} 张` : "暂无互补")}</span>
            ${RARITY_ORDER.map((rk) => {
              const t = plan.tiers[rk];
              if (!t.want.length && !t.give.length) return "";
              const m = t.meta;
              return `<span class="cs-fair-kpi is-${rk}">${m.short} ${t.pairedCount > 0 ? `${t.pairedCount}对` : `要${t.want.length}/给${t.give.length}`}</span>`;
            }).join("")}
          </div>
          ${plan.hasAnyMatch ? `
            <div class="cs-fair-tools">
              <button type="button" class="mini-btn" id="btn-cs-pick-fair">推荐 1:1</button>
              <button type="button" class="mini-btn" id="btn-cs-pick-all">全选</button>
              <button type="button" class="mini-btn" id="btn-cs-pick-clear">清空</button>
            </div>
          ` : ""}
        </div>

        <div class="cs-tiers-wrap">${tiersHtml}</div>

        ${plan.hasAnyMatch ? `
          <div class="cs-output-dock">
            <div class="cs-output-head">
              <span class="cs-sel-badge">已选 要 ${sel.want.size} · 给 ${sel.give.size}</span>
              <label class="cs-chk-inline">
                <input type="checkbox" id="cs-chk-include-code" ${_ui.includeMyCode ? "checked" : ""} />
                <span>附我的换卡码</span>
              </label>
            </div>

            <pre class="cs-msg-preview" id="cs-msg-preview">${esc(previewText)}</pre>

            <div class="cs-output-actions">
              <span class="cs-copy-wrap">
                <button type="button" class="action-btn action-btn-primary" id="btn-cs-copy-msg">复制换卡清单</button>
                <span class="cs-copy-tip" role="status"></span>
              </span>
              <button
                type="button"
                class="action-btn"
                id="btn-cs-open-settle"
                aria-expanded="${_ui.settleOpen ? "true" : "false"}"
                ${hasSel ? "" : "disabled"}
              >已换完 · 销账</button>
            </div>

            ${settleHtml}
          </div>
        ` : ""}
      `}
    </section>
  `;
}

function _captureFocusKey(root) {
  const el = document.activeElement;
  if (!el || !root.contains(el)) return null;
  if (el.id) return { type: "id", value: el.id };
  if (el.dataset.csTileScope && el.dataset.csIdx !== undefined) {
    return { type: "tile", scope: el.dataset.csTileScope, idx: el.dataset.csIdx };
  }
  if (el.dataset.csToggleSide && el.dataset.csCardId) {
    return { type: "chip", side: el.dataset.csToggleSide, id: el.dataset.csCardId };
  }
  if (el.dataset.csKeepExtra) {
    return { type: "keep", id: el.dataset.csKeepExtra };
  }
  return null;
}

function _restoreFocusKey(root, key) {
  if (!key) return;
  let target = null;
  if (key.type === "id") {
    target = $(key.value);
  } else if (key.type === "tile") {
    target = root.querySelector(`[data-cs-tile-scope="${CSS.escape(key.scope)}"][data-cs-idx="${CSS.escape(key.idx)}"]`);
  } else if (key.type === "chip") {
    target = root.querySelector(`[data-cs-toggle-side="${CSS.escape(key.side)}"][data-cs-card-id="${CSS.escape(key.id)}"]`);
  } else if (key.type === "keep") {
    target = root.querySelector(`[data-cs-keep-extra="${CSS.escape(key.id)}"]`);
  }
  if (target && typeof target.focus === "function" && !target.disabled) {
    target.focus({ preventScroll: true });
  }
}

export function renderCardSwapView() {
  const root = $("card-swap-root");
  if (!root) return;

  const focusKey = _captureFocusKey(root);
  const book = getBook(_ui.bookId);
  const mySum = summarizeStates(_ui.me.states, _ui.me.coveredSets, book);
  const copyCodeBtnCls = _ui.partner ? "action-btn action-btn-sm" : "action-btn action-btn-primary action-btn-sm";
  const myPasteActive = _resolvePasteTarget() === "me";
  const myHeroKbdHtml = `<kbd class="cs-kbd" aria-hidden="true" ${myPasteActive ? "" : "hidden"}>Ctrl+V</kbd>`;

  const myBarHtml = mySum.hasAnyData
    ? `
      <div class="cs-hero-top">
        <div class="cs-hero-info">
          <div class="cs-hero-title-row">
            <h2 class="panel-title">我的卡集</h2>
            <span class="pill">${esc(book.title)}</span>
            ${mySum.coveredCount < book.sets.length ? `<span class="cs-cov-pill is-warn">已录 ${mySum.coveredCount}/${book.sets.length} 套</span>` : `<span class="cs-cov-pill is-done">${book.sets.length}/${book.sets.length} 套已全</span>`}
          </div>
          <div class="cs-hero-stats">
            <span class="cs-stat-chip">已集 <strong>${mySum.owned}</strong>/${mySum.total}</span>
            <span class="cs-stat-chip">缺 <strong>${mySum.missing}</strong> ${_renderRarityDotsHtml(mySum.byRarity, "missing")}</span>
            <span class="cs-stat-chip is-extra">可送 <strong>${mySum.extra}</strong> ${_renderRarityDotsHtml(mySum.byRarity, "extra")}</span>
          </div>
        </div>

        <div class="cs-hero-actions">
          ${mySum.coveredCount >= book.sets.length ? `
            <button type="button" class="action-btn action-btn-sm cs-paste-btn ${myPasteActive ? "is-paste-active" : ""}" id="btn-cs-my-paste-hero" data-cs-paste-btn="me" title="直接读取剪贴板更新我的卡集（也可按 Ctrl+V）">粘贴截图${myHeroKbdHtml}</button>
            <button type="button" class="action-btn action-btn-sm" id="btn-cs-my-upload" title="从本地文件选择截图更新我的卡集">选截图</button>
          ` : ""}
          <span class="cs-copy-wrap">
            <button type="button" class="${copyCodeBtnCls}" id="btn-cs-copy-code">复制换卡码</button>
            <span class="cs-copy-tip" role="status"></span>
          </span>
          <button
            type="button"
            class="action-btn action-btn-sm"
            id="btn-cs-share-menu"
            popovertarget="cs-share-popover"
          >分享 ▾</button>
          <div id="cs-share-popover" popover="auto" class="cs-popover cs-share-popover">
            <div class="cs-popover-group">
              <button type="button" class="cs-popover-item" id="btn-cs-copy-link">复制换卡链接</button>
              <button type="button" class="cs-popover-item" id="btn-cs-export-png">导出全景图</button>
              <button type="button" class="cs-popover-item" id="btn-cs-open-my-code-import">从换卡码导入我的卡集</button>
            </div>
            <div class="cs-popover-divider"></div>
            <label class="cs-popover-field">
              <span>我的昵称</span>
              <input
                type="text"
                id="cs-my-name-input"
                class="ctrl-input cs-my-name-input"
                value="${esc(_ui.me.name)}"
                maxlength="20"
                autocomplete="off"
                placeholder="选填，发链接显示"
              />
            </label>
          </div>
          <button type="button" class="action-btn action-btn-sm" id="btn-cs-toggle-my-editor" aria-controls="cs-my-editor-panel" aria-expanded="${_ui.showMyEditor ? "true" : "false"}">${_ui.showMyEditor ? "收起卡集" : "展开卡集"}</button>
        </div>
      </div>
      ${_renderMyCodeImportBarHtml()}
      ${mySum.coveredCount < book.sets.length ? _renderImportDockHtml("me", mySum, book, {
        uploadBtnId: "btn-cs-my-upload-partial",
        pasteBtnId: "btn-cs-my-paste",
        labelName: "我的卡集",
      }) : ""}
    `
    : `
      <div class="cs-hero-title-row">
        <h2 class="panel-title">球星杂志换卡助手</h2>
        <span class="pill">${esc(book.title)}</span>
      </div>
      ${_renderImportDockHtml("me", mySum, book, {
        uploadBtnId: "btn-cs-my-upload",
        pasteBtnId: "btn-cs-my-paste",
        importCodeBtnId: "btn-cs-open-my-code-import-empty",
        manualBtnId: "btn-cs-toggle-my-editor",
        labelName: "我的卡集",
      })}
      ${_renderMyCodeImportBarHtml()}
    `;

  root.innerHTML = `
    <input type="file" id="cs-file-me" accept="image/*" multiple class="hidden" />
    <input type="file" id="cs-file-partner" accept="image/*" multiple class="hidden" />

    <section class="panel cs-hero-panel" data-cs-drop="me" data-cs-focus-scope="me">
      ${myBarHtml}
      ${_ui.showMyEditor ? `
        <div class="cs-my-editor" id="cs-my-editor-panel">
          ${_renderSetMatrixHtml(_ui.me.states, _ui.me.coveredSets, "me", book)}
        </div>
      ` : ""}
    </section>

    ${_renderSwapStageHtml(book)}
  `;

  _bindRenderedEvents(root);
  _restoreFocusKey(root, focusKey);
}

function _bindAutoCodeInput(inputEl, mode, opts = {}) {
  if (!inputEl) return;
  const trigger = (raw) => {
    const val = String(raw !== undefined ? raw : inputEl.value || "").trim();
    if (!val) return false;
    const ok = _handleImportCodeOrLink(val, mode);
    if (ok && inputEl.isConnected) inputEl.value = "";
    return ok;
  };

  inputEl.addEventListener("paste", (e) => {
    const txt = e.clipboardData?.getData("text/plain") || "";
    if (!txt || !CODE_QUICK_RE.test(txt)) return;
    const parsed = extractSharePayloadFromText(txt);
    if (parsed && parsed.ok) {
      e.preventDefault();
      trigger(txt);
    }
  });

  inputEl.addEventListener("input", () => {
    const val = String(inputEl.value || "").trim();
    if (!CODE_QUICK_RE.test(val)) return;
    const parsed = extractSharePayloadFromText(val);
    if (parsed && parsed.ok) {
      trigger(val);
    }
  });

  inputEl.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      trigger();
    } else if (e.key === "Escape" && typeof opts.onEscape === "function") {
      e.preventDefault();
      opts.onEscape();
    }
  });

  return trigger;
}

function _bindRenderedEvents(root) {
  const book = getBook(_ui.bookId);

  if (!SUPPORTS_POPOVER) {
    root.querySelectorAll("[popovertarget]").forEach((btn) => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        const target = $(btn.getAttribute("popovertarget"));
        if (!target) return;
        const willOpen = !target.classList.contains("is-open");
        root.querySelectorAll(".cs-popover.is-open").forEach((p) => p.classList.remove("is-open"));
        if (willOpen) target.classList.add("is-open");
      });
    });
  }

  const fileMe = $("cs-file-me");
  const filePartner = $("cs-file-partner");
  fileMe?.addEventListener("change", () => {
    if (fileMe.files?.length) _handleImportImages("me", fileMe.files);
    fileMe.value = "";
  });
  filePartner?.addEventListener("change", () => {
    if (filePartner.files?.length) {
      const replace = Boolean(filePartner.dataset.replacePartner === "1");
      filePartner.dataset.replacePartner = "";
      _handleImportImages("partner", filePartner.files, { replacePartner: replace });
    }
    filePartner.value = "";
  });

  $("btn-cs-my-upload")?.addEventListener("click", () => { _ui.pasteFocus = "me"; fileMe?.click(); });
  $("btn-cs-my-upload-partial")?.addEventListener("click", () => { _ui.pasteFocus = "me"; fileMe?.click(); });
  $("btn-cs-open-my-upload")?.addEventListener("click", () => { _ui.pasteFocus = "me"; fileMe?.click(); });

  $("btn-cs-partner-upload")?.addEventListener("click", () => {
    _ui.pasteFocus = "partner";
    if (filePartner) filePartner.dataset.replacePartner = "1";
    filePartner?.click();
  });
  $("btn-cs-partner-upload-inline")?.addEventListener("click", () => {
    _ui.pasteFocus = "partner";
    if (filePartner) filePartner.dataset.replacePartner = "";
    filePartner?.click();
  });

  $("btn-cs-my-paste")?.addEventListener("click", () => _handleClipboardReadClick("me"));
  $("btn-cs-my-paste-hero")?.addEventListener("click", () => _handleClipboardReadClick("me"));
  $("btn-cs-partner-paste")?.addEventListener("click", () => _handleClipboardReadClick("partner"));
  $("btn-cs-partner-paste-bar")?.addEventListener("click", () => _handleClipboardReadClick("partner"));

  root.querySelectorAll("[data-cs-focus-scope]").forEach((el) => {
    const activateScope = () => {
      const sc = el.dataset.csFocusScope;
      if ((sc === "me" || sc === "partner") && _ui.pasteFocus !== sc) {
        _ui.pasteFocus = sc;
        _syncPasteTargetIndicators(root);
      }
    };
    el.addEventListener("pointerdown", activateScope);
    el.addEventListener("focusin", activateScope);
  });

  $("btn-cs-toggle-my-editor")?.addEventListener("click", () => {
    _ui.showMyEditor = !_ui.showMyEditor;
    _ui.confirmClearMe = false;
    renderCardSwapView();
  });

  $("btn-cs-toggle-partner-editor")?.addEventListener("click", () => {
    _ui.showPartnerEditor = !_ui.showPartnerEditor;
    renderCardSwapView();
  });

  // 从换卡码导入我的卡集（跨设备 / 网页↔作战室同步）
  const openMyCodeImport = () => {
    _closePopoverById("cs-share-popover");
    _ui.importMyCodeOpen = !_ui.importMyCodeOpen;
    renderCardSwapView();
    if (_ui.importMyCodeOpen) {
      requestAnimationFrame(() => $("cs-my-code-input")?.focus());
    }
  };
  $("btn-cs-open-my-code-import")?.addEventListener("click", openMyCodeImport);
  $("btn-cs-open-my-code-import-empty")?.addEventListener("click", openMyCodeImport);
  $("btn-cs-cancel-my-code")?.addEventListener("click", () => {
    _ui.importMyCodeOpen = false;
    renderCardSwapView();
  });

  const triggerMyCode = _bindAutoCodeInput($("cs-my-code-input"), "me", {
    onEscape: () => {
      _ui.importMyCodeOpen = false;
      renderCardSwapView();
    },
  });
  $("btn-cs-confirm-my-code")?.addEventListener("click", () => triggerMyCode?.());

  // 筛选与波次切换
  root.querySelectorAll("[data-cs-filter-scope]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const scope = btn.dataset.csFilterScope;
      const val = btn.dataset.csFilter || "all";
      if (scope === "me") _ui.myFilter = val;
      else _ui.partnerFilter = val;
      renderCardSwapView();
    });
  });

  root.querySelectorAll("[data-cs-wave-scope]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const scope = btn.dataset.csWaveScope;
      const val = Number(btn.dataset.csWave) || 0;
      if (scope === "me") _ui.myWave = val;
      else _ui.partnerWave = val;
      renderCardSwapView();
    });
  });

  $("cs-my-name-input")?.addEventListener("change", (e) => {
    _ui.me.name = String(e.target.value || "").trim().slice(0, 20);
    _saveStoreSoon();
  });

  // 清空我的卡集（两步轻量确认 + 悬浮撤销 Toast）
  $("btn-cs-clear-me")?.addEventListener("click", () => {
    _ui.confirmClearMe = true;
    renderCardSwapView();
  });
  $("btn-cs-clear-me-cancel")?.addEventListener("click", () => {
    _ui.confirmClearMe = false;
    renderCardSwapView();
  });
  $("btn-cs-clear-me-confirm")?.addEventListener("click", () => {
    const mySum = summarizeStates(_ui.me.states, _ui.me.coveredSets, book);
    _ui.confirmClearMe = false;
    if (!mySum.hasAnyData) {
      renderCardSwapView();
      return;
    }
    const prevStates = structuredClone(_ui.me.states);
    const prevCovered = structuredClone(_ui.me.coveredSets);
    _ui.me.states = createEmptyStates(book);
    _ui.me.coveredSets = new Array(book.sets.length).fill(false);
    _ui.selection = null;
    _ui.settleOpen = false;
    _saveStoreSoon();
    renderCardSwapView();
    _showToast("已清空我的卡集", {
      tone: "ok",
      actionLabel: "撤销",
      onAction: () => {
        _ui.me.states = prevStates;
        _ui.me.coveredSets = prevCovered;
        _ui.selection = null;
        _saveStoreSoon();
        renderCardSwapView();
        _showToast("已恢复我的卡集", { tone: "info" });
      },
    });
  });

  // 一键复制换卡码（顶栏主动作）
  $("btn-cs-copy-code")?.addEventListener("click", async (e) => {
    const code = encodeCardCode(_ui.me.states, _ui.bookId);
    const ok = await _copyTextWithFeedback(e.currentTarget, code, "已复制短码");
    _showToast(ok ? `已复制换卡码：${code}` : "复制失败", { tone: ok ? "ok" : "warn" });
  });

  // 分享菜单内：复制换卡链接 / 导出全景图
  $("btn-cs-copy-link")?.addEventListener("click", async () => {
    const link = buildShareLink(_ui.me.states, {
      bookId: _ui.bookId,
      name: _ui.me.name,
      baseUrl: PUBLIC_CARD_SWAP_URL,
    });
    const ok = await _copyTextWithFeedback($("btn-cs-share-menu"), link, "已复制链接");
    _closePopoverById("cs-share-popover");
    _showToast(ok ? "已复制换卡链接" : "复制失败", { tone: ok ? "ok" : "warn" });
  });

  $("btn-cs-export-png")?.addEventListener("click", async () => {
    _closePopoverById("cs-share-popover");
    try {
      const blob = await renderCompactCardSheetBlob(_ui.me.states, {
        bookId: _ui.bookId,
        coveredSets: _ui.me.coveredSets,
        ownerName: _ui.me.name || "我的卡集",
        resolveAvatarUrl: _headUrl,
      });
      let copiedImg = false;
      if (navigator.clipboard && typeof navigator.clipboard.write === "function" && typeof ClipboardItem !== "undefined") {
        try {
          await navigator.clipboard.write([new ClipboardItem({ "image/png": blob })]);
          copiedImg = true;
        } catch (_) {}
      }
      if (copiedImg) {
        _showToast("已复制全景图到剪贴板，可直接粘贴发送", { tone: "ok" });
      } else {
        const url = URL.createObjectURL(blob);
        const a = document.createElement("a");
        a.href = url;
        a.download = `hoopcoach_starcards_${_ui.bookId}.png`;
        a.click();
        setTimeout(() => URL.revokeObjectURL(url), 5000);
        _showToast("已下载全景卡集图", { tone: "ok" });
      }
    } catch (err) {
      _showToast("导出失败：" + (err?.message || err), { tone: "warn" });
    }
  });

  // 即时比对输入框：粘贴即自动导入，回车/点击按钮作为兜底
  const triggerPartnerCode = _bindAutoCodeInput($("cs-quick-code-input"), "partner", {
    onEscape: () => {
      if (_ui.partnerInputOpen) {
        _ui.partnerInputOpen = false;
        renderCardSwapView();
      }
    },
  });
  $("btn-cs-import-code")?.addEventListener("click", () => triggerPartnerCode?.());

  $("btn-cs-switch-partner")?.addEventListener("click", () => {
    _ui.partnerInputOpen = !_ui.partnerInputOpen;
    renderCardSwapView();
    if (_ui.partnerInputOpen) {
      requestAnimationFrame(() => $("cs-quick-code-input")?.focus());
    }
  });
  $("btn-cs-cancel-switch")?.addEventListener("click", () => {
    _ui.partnerInputOpen = false;
    renderCardSwapView();
  });
  $("btn-cs-clear-partner")?.addEventListener("click", () => {
    _clearPartner({ toast: true });
  });

  // 2×5 卡格点击循环切换 缺 -> 有 -> 多
  root.querySelectorAll("[data-cs-tile-scope]").forEach((tile) => {
    tile.addEventListener("click", () => {
      const scope = tile.dataset.csTileScope;
      const idx = Number(tile.dataset.csIdx);
      if (!Number.isInteger(idx) || idx < 0 || idx >= book.sets.length * book.slotsPerSet) return;
      const setIdx = Math.floor(idx / book.slotsPerSet);
      if (scope === "me") {
        _ui.me.states[idx] = cycleCardState(_ui.me.states[idx]);
        _ui.me.coveredSets[setIdx] = true;
        _ui.selection = null;
        _saveStoreSoon();
      } else {
        const partner = _ensurePartner();
        partner.states[idx] = cycleCardState(partner.states[idx]);
        partner.coveredSets[setIdx] = true;
        partner.code = encodeCardCode(partner.states, _ui.bookId);
        _ui.selection = null;
      }
      _ui.settleOpen = false;
      renderCardSwapView();
    });
  });

  // 撮合芯片勾选 / 快捷预选 / 复制 / 销账
  if (_ui.partner) {
    const partner = _ui.partner;
    const plan = computeSwapPlan(_ui.me.states, partner.states, _ui.bookId);
    const sel = _getSelectionForPlan(plan);

    root.querySelectorAll("[data-cs-toggle-side]").forEach((chip) => {
      chip.addEventListener("click", () => {
        const side = chip.dataset.csToggleSide;
        const cid = chip.dataset.csCardId;
        const set = side === "want" ? sel.want : sel.give;
        if (set.has(cid)) set.delete(cid);
        else set.add(cid);
        renderCardSwapView();
      });
    });

    $("btn-cs-pick-fair")?.addEventListener("click", () => {
      sel.want = new Set(plan.suggestedWantIds);
      sel.give = new Set(plan.suggestedGiveIds);
      renderCardSwapView();
    });
    $("btn-cs-pick-all")?.addEventListener("click", () => {
      sel.want = new Set(plan.want.map((c) => c.id));
      sel.give = new Set(plan.give.map((c) => c.id));
      renderCardSwapView();
    });
    $("btn-cs-pick-clear")?.addEventListener("click", () => {
      sel.want = new Set();
      sel.give = new Set();
      _ui.settleOpen = false;
      renderCardSwapView();
    });

    $("cs-chk-include-code")?.addEventListener("change", (e) => {
      _ui.includeMyCode = Boolean(e.target.checked);
      renderCardSwapView();
    });

    $("btn-cs-copy-msg")?.addEventListener("click", async (e) => {
      const pre = $("cs-msg-preview");
      const text = pre ? pre.textContent.trim() : "";
      const ok = await _copyTextWithFeedback(e.currentTarget, text, "已复制");
      if (ok) _showToast("已复制换卡清单，可直接发给对方", { tone: "ok" });
    });

    $("btn-cs-open-settle")?.addEventListener("click", () => {
      _ui.settleOpen = !_ui.settleOpen;
      _ui.settleKeepExtra = new Set();
      if (_ui.settleOpen) {
        // 预演销账后是否还有可配对卡：没有剩余配对时默认勾选「销账后结束本次比对」
        const sim = applyCompletedTrade(_ui.me.states, partner.states, {
          bookId: _ui.bookId,
          receivedIds: [...sel.want],
          sentIds: [...sel.give],
          keepExtraIds: [],
        });
        const remPlan = computeSwapPlan(sim.myStates, sim.friendStates, _ui.bookId);
        _ui.settleClosePartner = remPlan.totalPaired === 0;
      }
      renderCardSwapView();
    });

    $("btn-cs-settle-cancel")?.addEventListener("click", () => {
      _ui.settleOpen = false;
      renderCardSwapView();
    });

    $("cs-chk-settle-close")?.addEventListener("change", (e) => {
      _ui.settleClosePartner = Boolean(e.target.checked);
    });

    root.querySelectorAll("[data-cs-keep-extra]").forEach((chk) => {
      chk.addEventListener("change", () => {
        const cid = chk.dataset.csKeepExtra;
        if (chk.checked) _ui.settleKeepExtra.add(cid);
        else _ui.settleKeepExtra.delete(cid);
        renderCardSwapView();
      });
    });

    $("btn-cs-settle-confirm")?.addEventListener("click", () => {
      const snapMy = structuredClone(_ui.me.states);
      const snapMyCov = structuredClone(_ui.me.coveredSets);
      const snapPartner = structuredClone(partner);
      const res = applyCompletedTrade(_ui.me.states, partner.states, {
        bookId: _ui.bookId,
        receivedIds: [...sel.want],
        sentIds: [...sel.give],
        keepExtraIds: [..._ui.settleKeepExtra],
      });
      _ui.me.states = res.myStates;
      _ui.me.coveredSets = normalizeCoveredSets(_ui.me.coveredSets, _ui.me.states, book);
      partner.states = res.friendStates;
      partner.code = encodeCardCode(partner.states, _ui.bookId);

      const remPlan = computeSwapPlan(_ui.me.states, partner.states, _ui.bookId);
      const shouldClose = _ui.settleClosePartner || !remPlan.hasAnyMatch;

      _ui.selection = null;
      _ui.settleOpen = false;
      _ui.settleKeepExtra = new Set();
      if (shouldClose) {
        _ui.partner = null;
        _ui.partnerInputOpen = false;
        _ui.showPartnerEditor = false;
        _ui.pasteFocus = null;
        if (summarizeStates(_ui.me.states, _ui.me.coveredSets, book).hasAnyData) {
          _ui.showMyEditor = true;
        }
      }
      _saveStoreSoon();
      renderCardSwapView();

      const msg = shouldClose
        ? `已销账（收 ${res.receivedApplied} · 送 ${res.sentApplied}），本次比对已结束`
        : `已更新库存：收 ${res.receivedApplied} · 送 ${res.sentApplied}`;
      _showToast(msg, {
        tone: "ok",
        actionLabel: "撤销",
        onAction: () => {
          _ui.me.states = snapMy;
          _ui.me.coveredSets = snapMyCov;
          _ui.partner = snapPartner;
          _ui.pasteFocus = "partner";
          _ui.showMyEditor = false;
          _ui.selection = null;
          _saveStoreSoon();
          renderCardSwapView();
          _showToast("已撤销刚才的换卡销账", { tone: "info" });
        },
      });
    });
  }

  // 拖放图片直传
  root.querySelectorAll("[data-cs-drop]").forEach((zone) => {
    const target = zone.dataset.csDrop;
    zone.addEventListener("dragover", (e) => {
      if (!e.dataTransfer || !Array.from(e.dataTransfer.types || []).includes("Files")) return;
      e.preventDefault();
      e.stopPropagation();
      e.dataTransfer.dropEffect = "copy";
      zone.classList.add("is-dragover");
    });
    zone.addEventListener("dragleave", (e) => {
      if (!zone.contains(e.relatedTarget)) {
        zone.classList.remove("is-dragover");
      }
    });
    zone.addEventListener("drop", (e) => {
      e.preventDefault();
      e.stopPropagation();
      root.querySelectorAll("[data-cs-drop].is-dragover").forEach((z) => z.classList.remove("is-dragover"));
      const files = e.dataTransfer?.files;
      if (files && files.length) {
        _ui.pasteFocus = target;
        _handleImportImages(target, files);
      }
    });
  });
}

export function handleCardSwapPaste(e) {
  if (isFeedbackModalOpen()) return false;
  if (state.view !== "card_swap") return false;
  if (state.picker && state.picker.open) return false;
  if (state.settingsDrawerOpen || state.liveDrawerOpen) return false;

  const cd = e.clipboardData;
  if (!cd) return false;

  // 1) 剪贴板图片按当前上下文自动落位（空/未满/展开我的卡集 → 我；其余 → 对方）
  const imgFiles = [];
  for (const item of cd.items || []) {
    if (item.type && item.type.startsWith("image/")) {
      const f = item.getAsFile();
      if (f) imgFiles.push(f);
    }
  }
  if (imgFiles.length) {
    e.preventDefault();
    _handleImportImages(_resolvePasteTarget(), imgFiles);
    return true;
  }

  // 2) 非输入框内粘贴换卡短码/链接直接进入即时比对
  const tag = (document.activeElement?.tagName || "").toUpperCase();
  if (tag === "INPUT" || tag === "TEXTAREA") return false;
  const txt = cd.getData("text/plain") || "";
  if (CODE_QUICK_RE.test(txt)) {
    e.preventDefault();
    _handleImportCodeOrLink(txt, "partner");
    return true;
  }
  return false;
}

export async function ensureCardSwapReady(opts = {}) {
  const forceServer = Boolean(opts && opts.forceServer);
  if (!_ui.bound) {
    _ui.bound = true;
    window.addEventListener("paste", handleCardSwapPaste);
    if (!SUPPORTS_POPOVER) {
      document.addEventListener("click", (e) => {
        if (!e.target.closest(".cs-popover") && !e.target.closest("[popovertarget]")) {
          document.querySelectorAll(".cs-popover.is-open").forEach((p) => p.classList.remove("is-open"));
        }
      });
    }
    document.addEventListener("keydown", (e) => {
      if (
        e.key === "Escape"
        && state.view === "card_swap"
        && !isFeedbackModalOpen()
        && !(state.picker && state.picker.open)
        && !state.settingsDrawerOpen
        && !state.liveDrawerOpen
      ) {
        if (_ui.settleOpen) {
          _ui.settleOpen = false;
          renderCardSwapView();
        } else if (_ui.confirmClearMe) {
          _ui.confirmClearMe = false;
          renderCardSwapView();
        } else if (_ui.importMyCodeOpen) {
          _ui.importMyCodeOpen = false;
          renderCardSwapView();
        } else if (_ui.partnerInputOpen) {
          _ui.partnerInputOpen = false;
          renderCardSwapView();
        }
      }
    });
  }
  await _loadStoreOnce(forceServer);
  renderCardSwapView();
}
