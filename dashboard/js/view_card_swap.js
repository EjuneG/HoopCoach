// 视图：球星杂志换卡助手（作战室内置版 · 极简主路径 + 分层更多菜单 + 多波次多套自适应）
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
  rankFriendsForMyNeeds,
  summarizeStates,
} from "./card_swap_core.js";
import {
  recognizeStarCardImages,
  renderCompactCardSheetBlob,
} from "./card_swap_vision.js";

const STORAGE_KEY = "lqsn_card_swap_state_v1";
const SUPPORTS_POPOVER = typeof HTMLElement !== "undefined" && Object.hasOwn(HTMLElement.prototype, "popover");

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
  friends: [],
  activeFriendId: "",
  showMyEditor: false,
  showFriendEditor: false,
  myFilter: "all", // "all" | "incomplete" | "extra"
  myWave: 0, // 0 = 全部波次
  friendFilter: "all",
  friendWave: 0,
  includeMyCode: true,
  selectionByFriend: new Map(), // friendId -> { fp, want: Set, give: Set }
  settleOpen: false,
  settleKeepExtra: new Set(),
  lastUndo: null, // { label, restore: () => void }
  pasteFocus: null, // "me" | "friend" | null（用户最近交互的导入区，用于明确 Ctrl+V 落点）
  bannerMsg: "",
  bannerTone: "info", // "info" | "ok" | "warn"
  lastAnnounceMsg: "",
  copyTimers: new WeakMap(),
  bound: false,
};

function _genId() {
  return "f_" + Date.now().toString(36) + "_" + Math.random().toString(36).slice(2, 6);
}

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

function _setBanner(msg, tone = "info") {
  _ui.bannerMsg = msg || "";
  _ui.bannerTone = tone;
  const el = $("cs-status-banner");
  if (!el) return;
  if (!msg) {
    el.className = "cs-status-banner hidden";
    el.textContent = "";
    return;
  }
  el.className = `cs-status-banner is-${tone}`;
  el.textContent = msg;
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

// ---------- 本地与服务端持久化 ----------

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
    friends: _ui.friends.slice(0, 60).map((f) => ({
      id: String(f.id),
      name: String(f.name || "好友").trim().slice(0, 24) || "好友",
      states: normalizeStates(f.states, book),
      coveredSets: normalizeCoveredSets(f.coveredSets, f.states, book),
      updated_at: f.updated_at || new Date().toISOString(),
    })),
    active_friend_id: _ui.activeFriendId || "",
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
  if (Array.isArray(raw.friends)) {
    _ui.friends = raw.friends
      .filter((f) => f && typeof f === "object")
      .slice(0, 60)
      .map((f, idx) => ({
        id: String(f.id || _genId()),
        name: String(f.name || `朋友 ${idx + 1}`).trim().slice(0, 24) || `朋友 ${idx + 1}`,
        states: normalizeStates(f.states, book),
        coveredSets: normalizeCoveredSets(f.coveredSets, f.states, book),
        updated_at: f.updated_at || "",
      }));
  }
  if (raw.active_friend_id && _ui.friends.some((f) => f.id === raw.active_friend_id)) {
    _ui.activeFriendId = raw.active_friend_id;
  } else if (_ui.friends.length) {
    _ui.activeFriendId = _ui.friends[0].id;
  } else {
    _ui.activeFriendId = "";
  }
  // 默认保持紧凑收起，聚焦主路径；用户需要微调时再展开
  _ui.showMyEditor = false;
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

// ---------- 朋友与选择状态管理 ----------

function _getActiveFriend() {
  if (!_ui.activeFriendId) return null;
  return _ui.friends.find((f) => f.id === _ui.activeFriendId) || null;
}

function _ensureFriend(nameHint = "") {
  let active = _getActiveFriend();
  if (active) return active;
  const book = getBook(_ui.bookId);
  const idx = _ui.friends.length + 1;
  active = {
    id: _genId(),
    name: String(nameHint || "").trim().slice(0, 24) || `朋友 ${idx}`,
    states: createEmptyStates(book),
    coveredSets: new Array(book.sets.length).fill(false),
    updated_at: new Date().toISOString(),
  };
  _ui.friends.push(active);
  _ui.activeFriendId = active.id;
  return active;
}

function _planFingerprint(plan) {
  return plan.want.map((c) => c.id).join(",") + "|" + plan.give.map((c) => c.id).join(",");
}

function _getSelectionForFriend(friendId, plan) {
  const fp = _planFingerprint(plan);
  const prev = _ui.selectionByFriend.get(friendId);
  if (prev && prev.fp === fp) return prev;
  const next = {
    fp,
    want: new Set(plan.totalPaired > 0 ? plan.suggestedWantIds : plan.want.map((c) => c.id)),
    give: new Set(plan.totalPaired > 0 ? plan.suggestedGiveIds : plan.give.map((c) => c.id)),
  };
  _ui.selectionByFriend.set(friendId, next);
  return next;
}

// 智能决定 Ctrl+V 贴图落点（未录满 8 套时优先继续补录我的卡集，不再误塞给朋友）
function _resolvePasteTarget() {
  const book = getBook(_ui.bookId);
  const mySum = summarizeStates(_ui.me.states, _ui.me.coveredSets, book);
  if (!mySum.hasAnyData || _ui.showMyEditor) return "me";
  if (mySum.coveredCount < book.sets.length) {
    if (_ui.pasteFocus === "friend" && _getActiveFriend()) return "friend";
    return "me";
  }
  if (_ui.pasteFocus === "me") return "me";
  return "friend";
}

function _getMissingSetNames(summary, book) {
  return book.sets
    .filter((s) => !summary.perSet[s.idx]?.covered)
    .map((s) => s.name);
}

// 显式「粘贴剪贴板截图」主按钮：直接读取剪贴板图片并明确落入指定对象（零猜测）
async function _handleClipboardReadClick(target, friendIdOverride = null) {
  _ui.pasteFocus = target;
  const targetLabel = target === "me"
    ? "我的卡集"
    : ((friendIdOverride && _ui.friends.find((f) => f.id === friendIdOverride)?.name) || _getActiveFriend()?.name || "朋友卡集");

  if (!navigator.clipboard || typeof navigator.clipboard.read !== "function") {
    renderCardSwapView();
    _setBanner(`当前浏览器不支持一键读取剪贴板，请直接按 Ctrl+V 粘贴（将录入「${targetLabel}」）`, "info");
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
      await _handleImportImages(target, imgFiles, friendIdOverride);
      return;
    }
    if (textFallback && /\bHC\d+-[A-Za-z0-9_-]{4,96}\b/.test(textFallback)) {
      _handleImportCodeOrLink(textFallback, target === "me" ? "me" : "auto");
      return;
    }
    renderCardSwapView();
    _setBanner(`剪贴板里暂无截图，请先在游戏或聊天中截图/复制图片后再点（或直接按 Ctrl+V）`, "warn");
  } catch (_) {
    renderCardSwapView();
    _setBanner(`未能直接读取剪贴板权限，请直接按 Ctrl+V 粘贴（将录入「${targetLabel}」）`, "info");
  }
}

// ---------- 截图识别 & 短码导入 ----------

async function _handleImportImages(target, files, friendIdOverride = null) {
  if (_ui.recognizing) {
    _setBanner("正在识别上一批截图，请稍候…", "info");
    return;
  }
  const list = [...(files || [])].filter((f) => f && (!f.type || f.type.startsWith("image/")));
  if (!list.length) return;

  const book = getBook(_ui.bookId);
  let targetProfile = null;
  let targetLabel = "我的卡集";

  if (target === "me") {
    targetProfile = _ui.me;
  } else {
    targetProfile = friendIdOverride
      ? (_ui.friends.find((f) => f.id === friendIdOverride) || _ensureFriend())
      : _ensureFriend();
    _ui.activeFriendId = targetProfile.id;
    targetLabel = targetProfile.name;
  }

  _ui.recognizing = true;
  _setBanner(`正在识别 ${list.length} 张截图…`, "info");

  let res = null;
  try {
    res = await recognizeStarCardImages(list, {
      bookId: _ui.bookId,
      baseStates: targetProfile.states,
      baseCoveredSets: targetProfile.coveredSets,
    });
  } catch (err) {
    _setBanner(`识别失败：${err?.message || err}`, "warn");
    return;
  } finally {
    _ui.recognizing = false;
  }

  if (!res.ok) {
    _setBanner(res.error || "未识别到卡集格子，请截取游戏内「分享我的卡集」窗口", "warn");
    return;
  }

  targetProfile.states = res.states;
  targetProfile.coveredSets = res.coveredSets;
  if (target !== "me") {
    targetProfile.updated_at = new Date().toISOString();
    _ui.selectionByFriend.delete(targetProfile.id);
    _ui.settleOpen = false;
  } else {
    _ui.selectionByFriend.clear();
    _ui.settleOpen = false;
    // 录满后自动收起，让下方撮合区直冲首屏
    if (res.summary.coveredCount >= book.sets.length) {
      _ui.showMyEditor = false;
    }
  }

  const targetNames = (res.recognizedSetNames || []).join("、");
  const missingNames = _getMissingSetNames(res.summary, book);
  const unmatchedHint = res.unmatchedCount > 0
    ? ` · 另有 ${res.unmatchedCount} 张卡片未认出，可核对截图`
    : "";

  if (target === "me" && res.summary.coveredCount >= book.sets.length) {
    // 8/8 录满后自然切换加速粘贴焦点到朋友，省去二次切换
    _ui.pasteFocus = "friend";
  } else {
    _ui.pasteFocus = target;
  }

  let msg = "";
  if (missingNames.length > 0) {
    msg = `已录入「${targetLabel}」：${targetNames}（${res.summary.coveredCount}/${book.sets.length} 套，还差 ${missingNames.join("、")}）${unmatchedHint}`;
  } else {
    msg = `已补齐「${targetLabel}」：${targetNames}（${book.sets.length}/${book.sets.length} 套已全 · 已集 ${res.summary.owned}/${res.summary.total} · 可送 ${res.summary.extra}）${unmatchedHint}`;
  }

  _saveStoreSoon();
  renderCardSwapView();
  _setBanner(msg, res.unmatchedCount > 0 ? "warn" : "ok");
}

function _handleImportCodeOrLink(rawText, mode = "auto") {
  const parsed = extractSharePayloadFromText(rawText);
  if (!parsed) {
    _setBanner("未识别到换卡码或换卡链接", "warn");
    return false;
  }
  if (!parsed.ok) {
    _setBanner(parsed.error || "换卡码校验失败", "warn");
    return false;
  }

  const book = getBook(parsed.bookId);
  if (mode === "me") {
    _ui.bookId = parsed.bookId;
    _ui.me.states = parsed.states;
    _ui.me.coveredSets = parsed.coveredSets;
    if (parsed.name && !_ui.me.name) _ui.me.name = parsed.name;
    _ui.selectionByFriend.clear();
    _saveStoreSoon();
    renderCardSwapView();
    const s = summarizeStates(_ui.me.states, _ui.me.coveredSets, book);
    _setBanner(`已导入我的卡集（${s.owned}/${s.total}）`, "ok");
    return true;
  }

  let target = null;
  if (parsed.name) {
    target = _ui.friends.find((f) => f.name === parsed.name) || null;
  }
  if (!target) {
    const active = _getActiveFriend();
    if (active && !summarizeStates(active.states, active.coveredSets, book).hasAnyData) {
      target = active;
      if (parsed.name) target.name = parsed.name;
    } else {
      target = {
        id: _genId(),
        name: parsed.name || `朋友 ${_ui.friends.length + 1}`,
        states: createEmptyStates(book),
        coveredSets: new Array(book.sets.length).fill(false),
        updated_at: new Date().toISOString(),
      };
      _ui.friends.push(target);
    }
  }

  target.states = parsed.states;
  target.coveredSets = parsed.coveredSets;
  target.updated_at = new Date().toISOString();
  _ui.activeFriendId = target.id;
  _ui.selectionByFriend.delete(target.id);
  _ui.settleOpen = false;
  _saveStoreSoon();
  renderCardSwapView();

  const plan = computeSwapPlan(_ui.me.states, target.states, _ui.bookId);
  const tip = plan.totalPaired > 0
    ? `可互换 ${plan.totalPaired} 对`
    : (plan.hasAnyMatch ? `想要 ${plan.totalWant} / 可给 ${plan.totalGive}` : "暂无互补");
  _setBanner(`已载入「${target.name}」· ${tip}`, "ok");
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
  const kbdHtml = activePaste ? `<kbd class="cs-kbd" aria-hidden="true">Ctrl+V</kbd>` : "";
  const uploadBtnId = opts.uploadBtnId || (isMe ? "btn-cs-my-upload" : "btn-cs-friend-upload-inline");
  const pasteBtnId = opts.pasteBtnId || (isMe ? "btn-cs-my-paste" : "btn-cs-friend-paste");
  const manualBtnId = opts.manualBtnId || "";
  const labelName = opts.labelName || (isMe ? "我的卡集" : "朋友卡集");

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
            <button type="button" class="action-btn action-btn-sm cs-paste-btn" id="${pasteBtnId}">粘贴剪贴板图${kbdHtml}</button>
          </div>
        </div>
        ${_renderCoveragePillsHtml(summary, book)}
      </div>
    `;
  }

  const titleText = isMe
    ? "第一步：导入你的卡集截图（支持一次选 2 张）"
    : `导入「${esc(labelName)}」的卡集截图（支持一次选 2 张）`;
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
          <button type="button" class="action-btn cs-paste-btn" id="${pasteBtnId}">粘贴剪贴板截图${kbdHtml}</button>
          ${manualBtnId ? `<button type="button" class="action-btn" id="${manualBtnId}">手动点格</button>` : ""}
        </div>
      </div>
      ${_renderCoveragePillsHtml(summary, book)}
    </div>
  `;
}

function _renderSetMatrixHtml(states, coveredSets, scope, book) {
  const summary = summarizeStates(states, coveredSets, book);
  const waves = getBookWaves(book);
  const filterKey = scope === "me" ? _ui.myFilter : _ui.friendFilter;
  const waveKey = scope === "me" ? _ui.myWave : _ui.friendWave;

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
        ${scope === "me" && summary.hasAnyData ? `<button type="button" class="mini-btn cs-danger-btn" id="btn-cs-clear-me">清空</button>` : ""}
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

function _renderSwapStageHtml(activeFriend, book) {
  const mySum = summarizeStates(_ui.me.states, _ui.me.coveredSets, book);

  if (!activeFriend) {
    const emptyFrSum = summarizeStates(createEmptyStates(book), null, book);
    return `
      <section class="panel cs-stage-panel" data-cs-drop="friend" data-cs-focus-scope="friend">
        <div class="cs-hero-title-row">
          <h3 class="cs-panel-sub-title">第二步：导入朋友卡集</h3>
          <span class="cs-meta-pill">支持多图截图 · 换卡码</span>
        </div>
        ${_renderImportDockHtml("friend", emptyFrSum, book, {
          uploadBtnId: "btn-cs-first-friend-upload",
          pasteBtnId: "btn-cs-first-friend-paste",
          manualBtnId: "btn-cs-first-friend-manual",
          labelName: "朋友",
        })}
      </section>
    `;
  }

  const frSum = summarizeStates(activeFriend.states, activeFriend.coveredSets, book);
  const plan = computeSwapPlan(_ui.me.states, activeFriend.states, _ui.bookId);
  const sel = _getSelectionForFriend(activeFriend.id, plan);
  const myCode = encodeCardCode(_ui.me.states, _ui.bookId);
  const hasSel = sel.want.size > 0 || sel.give.size > 0;
  const previewText = formatSwapMessage(plan, {
    mode: hasSel ? "selected" : "all",
    friendName: activeFriend.name,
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
          <span class="panel-sub">多于 2 张的卡可勾选保留「多」</span>
          <button type="button" class="action-btn action-btn-primary action-btn-sm" id="btn-cs-settle-confirm">确认更新库存</button>
        </div>
      </div>
    `;
  }

  return `
    <section class="panel cs-stage-panel" data-cs-drop="friend" data-cs-focus-scope="friend">
      <div class="cs-friend-bar">
        <div class="cs-friend-bar-left">
          <input
            type="text"
            id="cs-friend-name-input"
            class="cs-inline-name-input"
            value="${esc(activeFriend.name)}"
            maxlength="24"
            autocomplete="off"
            aria-label="朋友备注名"
            title="点击修改备注名"
          />
          <span class="cs-meta-pill">${frSum.hasAnyData ? `${frSum.owned}/${frSum.total} · 可送 ${frSum.extra}` : "待录入"}</span>
          ${frSum.hasAnyData && frSum.coveredCount < book.sets.length ? `<span class="cs-meta-pill is-warn">已录 ${frSum.coveredCount}/${book.sets.length} 套</span>` : ""}
        </div>
        <div class="cs-friend-bar-actions">
          ${frSum.coveredCount >= book.sets.length ? `<button type="button" class="action-btn action-btn-sm" id="btn-cs-friend-upload">传截图</button><button type="button" class="action-btn action-btn-sm cs-paste-btn" id="btn-cs-friend-paste-bar">粘贴截图${_resolvePasteTarget() === "friend" ? `<kbd class="cs-kbd" aria-hidden="true">Ctrl+V</kbd>` : ""}</button>` : ""}
          <button
            type="button"
            class="action-btn action-btn-sm cs-more-trigger"
            id="btn-cs-friend-more"
            popovertarget="cs-friend-more-popover"
            aria-label="更多朋友操作"
          >⋯</button>
          <div id="cs-friend-more-popover" popover="auto" class="cs-popover">
            <button type="button" class="cs-popover-item" id="btn-cs-toggle-friend-editor">${_ui.showFriendEditor ? "收起 TA 卡集" : "查看 / 微调 TA 卡集"}</button>
            <button type="button" class="cs-popover-item is-danger" id="btn-cs-delete-friend">删除此朋友</button>
          </div>
        </div>
      </div>

      ${_ui.showFriendEditor ? `
        <div class="cs-sub-editor">
          ${_renderSetMatrixHtml(activeFriend.states, activeFriend.coveredSets, "friend", book)}
        </div>
      ` : ""}

      ${frSum.hasAnyData && frSum.coveredCount < book.sets.length ? _renderImportDockHtml("friend", frSum, book, {
        uploadBtnId: "btn-cs-friend-upload-inline",
        pasteBtnId: "btn-cs-friend-paste",
        labelName: activeFriend.name,
      }) : ""}

      ${!frSum.hasAnyData ? _renderImportDockHtml("friend", frSum, book, {
        uploadBtnId: "btn-cs-friend-upload-inline",
        pasteBtnId: "btn-cs-friend-paste",
        manualBtnId: "btn-cs-friend-manual-inline",
        labelName: activeFriend.name,
      }) : !mySum.hasAnyData ? `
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
  if (el.dataset.csSelectFriend) {
    return { type: "friend", id: el.dataset.csSelectFriend };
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
  } else if (key.type === "friend") {
    target = root.querySelector(`[data-cs-select-friend="${CSS.escape(key.id)}"]`);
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
  const rankedFriends = rankFriendsForMyNeeds(_ui.me.states, _ui.friends, _ui.bookId);
  const activeFriend = _getActiveFriend();
  const isFreshStart = !mySum.hasAnyData && _ui.friends.length === 0;

  const undoBarHtml = _ui.lastUndo
    ? `
      <div class="cs-undo-bar" role="status">
        <span>${esc(_ui.lastUndo.label)}</span>
        <button type="button" class="mini-btn" id="btn-cs-undo-trade">撤销</button>
      </div>
    `
    : "";

  const friendsListHtml = rankedFriends.length
    ? rankedFriends
        .map(({ friend, plan, summary }) => {
          const isActive = activeFriend && friend.id === activeFriend.id;
          let badgeHtml = `<span class="cs-fr-badge is-muted">待导入</span>`;
          if (summary.hasAnyData) {
            if (plan.totalPaired > 0) {
              badgeHtml = `<span class="cs-fr-badge is-good">可换 ${plan.totalPaired} 对</span>`;
            } else if (plan.totalWant > 0) {
              badgeHtml = `<span class="cs-fr-badge is-want">我缺 ${plan.totalWant}</span>`;
            } else if (plan.totalGive > 0) {
              badgeHtml = `<span class="cs-fr-badge is-give">可送 ${plan.totalGive}</span>`;
            } else {
              badgeHtml = `<span class="cs-fr-badge is-muted">无互补</span>`;
            }
          }
          return `
            <button type="button" class="cs-friend-item ${isActive ? "active" : ""}" data-cs-select-friend="${esc(friend.id)}" ${isActive ? 'aria-current="true"' : ""}>
              <div class="cs-friend-item-top">
                <span class="cs-friend-item-name">${esc(friend.name)}</span>
                <span class="cs-friend-item-prog">${summary.hasAnyData ? `${summary.owned}/${summary.total}` : "—"}</span>
              </div>
              <div class="cs-friend-item-bottom">${badgeHtml}</div>
            </button>
          `;
        })
        .join("")
    : `<div class="cs-friends-empty">暂无朋友</div>`;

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
          ${mySum.coveredCount >= book.sets.length ? `<button type="button" class="action-btn action-btn-sm" id="btn-cs-my-upload">传截图</button><button type="button" class="action-btn action-btn-sm cs-paste-btn" id="btn-cs-my-paste-bar">粘贴截图${_resolvePasteTarget() === "me" ? `<kbd class="cs-kbd" aria-hidden="true">Ctrl+V</kbd>` : ""}</button>` : ""}
          <button
            type="button"
            class="action-btn action-btn-sm"
            id="btn-cs-share-menu"
            popovertarget="cs-share-popover"
          >分享 ▾</button>
          <div id="cs-share-popover" popover="auto" class="cs-popover cs-share-popover">
            <div class="cs-popover-group">
              <button type="button" class="cs-popover-item" id="btn-cs-copy-link">复制换卡链接</button>
              <button type="button" class="cs-popover-item" id="btn-cs-copy-code">复制换卡码</button>
              <button type="button" class="cs-popover-item" id="btn-cs-export-png">导出全景图</button>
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
                placeholder="选填"
              />
            </label>
          </div>
          <button type="button" class="action-btn action-btn-sm" id="btn-cs-toggle-my-editor" aria-expanded="${_ui.showMyEditor ? "true" : "false"}">${_ui.showMyEditor ? "收起卡集" : "编辑卡集"}</button>
        </div>
      </div>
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
        manualBtnId: "btn-cs-toggle-my-editor",
        labelName: "我的卡集",
      })}
    `;

  const lowerAreaHtml = isFreshStart
    ? `
      <section class="panel cs-step2-card" data-cs-drop="friend">
        <div class="cs-step2-left">
          <span class="cs-step-num">2</span>
          <div>
            <div class="cs-step2-title">已有朋友的换卡码或截图？</div>
            <div class="panel-sub">可先导入朋友卡集，再补录自己的</div>
          </div>
        </div>
        <div class="cs-step2-actions">
          <div class="cs-code-import-row">
            <input
              type="text"
              id="cs-quick-code-input"
              class="ctrl-input grow"
              autocomplete="off"
              placeholder="粘贴换卡码或链接…"
              aria-label="粘贴朋友的换卡码或链接"
            />
            <button type="button" class="action-btn action-btn-sm" id="btn-cs-import-code">导入</button>
          </div>
          <button type="button" class="action-btn action-btn-sm" id="btn-cs-first-friend-upload">传朋友截图</button>
        </div>
      </section>
    `
    : `
      <div class="cs-workbench">
        <aside class="panel cs-friends-panel">
          <div class="cs-friends-head">
            <h3 class="cs-panel-sub-title">朋友${_ui.friends.length ? ` (${_ui.friends.length})` : ""}</h3>
            <button type="button" class="action-btn action-btn-sm" id="btn-cs-add-friend">+ 新增</button>
          </div>

          <div class="cs-code-import-row">
            <input
              type="text"
              id="cs-quick-code-input"
              class="ctrl-input grow"
              autocomplete="off"
              placeholder="粘贴换卡码或链接…"
              aria-label="粘贴朋友的换卡码或链接"
            />
            <button type="button" class="action-btn action-btn-sm" id="btn-cs-import-code">导入</button>
          </div>

          <div class="cs-friends-list">${friendsListHtml}</div>
        </aside>

        <div class="cs-stage-wrap">
          ${_renderSwapStageHtml(activeFriend, book)}
        </div>
      </div>
    `;

  root.innerHTML = `
    <input type="file" id="cs-file-me" accept="image/*" multiple class="hidden" />
    <input type="file" id="cs-file-friend" accept="image/*" multiple class="hidden" />

    <section class="panel cs-hero-panel" data-cs-drop="me" data-cs-focus-scope="me">
      ${myBarHtml}
      <div id="cs-status-banner" class="cs-status-banner ${_ui.bannerMsg ? "is-" + _ui.bannerTone : "hidden"}" role="status">${esc(_ui.bannerMsg)}</div>
      ${undoBarHtml}
      ${_ui.showMyEditor ? `
        <div class="cs-my-editor">
          ${_renderSetMatrixHtml(_ui.me.states, _ui.me.coveredSets, "me", book)}
        </div>
      ` : ""}
    </section>

    ${lowerAreaHtml}
  `;

  _bindRenderedEvents(root);
  _restoreFocusKey(root, focusKey);
}

function _bindRenderedEvents(root) {
  const book = getBook(_ui.bookId);

  // 老浏览器 Popover 极简降级（现代 Chrome/Edge/Firefox/Safari 原生支持 popovertarget）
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
  const fileFriend = $("cs-file-friend");
  fileMe?.addEventListener("change", () => {
    if (fileMe.files?.length) _handleImportImages("me", fileMe.files);
    fileMe.value = "";
  });
  fileFriend?.addEventListener("change", () => {
    if (fileFriend.files?.length) _handleImportImages("friend", fileFriend.files);
    fileFriend.value = "";
  });

  $("btn-cs-my-upload")?.addEventListener("click", () => { _ui.pasteFocus = "me"; fileMe?.click(); });
  $("btn-cs-my-upload-partial")?.addEventListener("click", () => { _ui.pasteFocus = "me"; fileMe?.click(); });
  $("btn-cs-open-my-upload")?.addEventListener("click", () => { _ui.pasteFocus = "me"; fileMe?.click(); });
  $("btn-cs-friend-upload")?.addEventListener("click", () => { _ui.pasteFocus = "friend"; fileFriend?.click(); });
  $("btn-cs-friend-upload-inline")?.addEventListener("click", () => { _ui.pasteFocus = "friend"; fileFriend?.click(); });
  $("btn-cs-first-friend-upload")?.addEventListener("click", () => { _ui.pasteFocus = "friend"; fileFriend?.click(); });

  $("btn-cs-my-paste")?.addEventListener("click", () => _handleClipboardReadClick("me"));
  $("btn-cs-my-paste-bar")?.addEventListener("click", () => _handleClipboardReadClick("me"));
  $("btn-cs-friend-paste")?.addEventListener("click", () => _handleClipboardReadClick("friend"));
  $("btn-cs-friend-paste-bar")?.addEventListener("click", () => _handleClipboardReadClick("friend"));
  $("btn-cs-first-friend-paste")?.addEventListener("click", () => _handleClipboardReadClick("friend"));

  $("btn-cs-first-friend-manual")?.addEventListener("click", () => {
    _ensureFriend();
    _ui.pasteFocus = "friend";
    _ui.showFriendEditor = true;
    _saveStoreSoon();
    renderCardSwapView();
  });
  $("btn-cs-friend-manual-inline")?.addEventListener("click", () => {
    _ui.pasteFocus = "friend";
    _ui.showFriendEditor = true;
    renderCardSwapView();
  });

  // 点击任意卡片区域自动记录最近焦点（仅更新 Ctrl+V 落点，不打断交互）
  root.querySelectorAll("[data-cs-focus-scope]").forEach((el) => {
    el.addEventListener("pointerdown", () => {
      const sc = el.dataset.csFocusScope;
      if (sc === "me" || sc === "friend") _ui.pasteFocus = sc;
    });
  });

  $("btn-cs-toggle-my-editor")?.addEventListener("click", () => {
    _ui.showMyEditor = !_ui.showMyEditor;
    renderCardSwapView();
  });

  $("btn-cs-toggle-friend-editor")?.addEventListener("click", () => {
    _closePopoverById("cs-friend-more-popover");
    _ui.showFriendEditor = !_ui.showFriendEditor;
    renderCardSwapView();
  });

  // 筛选与波次切换
  root.querySelectorAll("[data-cs-filter-scope]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const scope = btn.dataset.csFilterScope;
      const val = btn.dataset.csFilter || "all";
      if (scope === "me") _ui.myFilter = val;
      else _ui.friendFilter = val;
      renderCardSwapView();
    });
  });

  root.querySelectorAll("[data-cs-wave-scope]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const scope = btn.dataset.csWaveScope;
      const val = Number(btn.dataset.csWave) || 0;
      if (scope === "me") _ui.myWave = val;
      else _ui.friendWave = val;
      renderCardSwapView();
    });
  });

  $("cs-my-name-input")?.addEventListener("change", (e) => {
    _ui.me.name = String(e.target.value || "").trim().slice(0, 20);
    _saveStoreSoon();
  });

  $("btn-cs-clear-me")?.addEventListener("click", () => {
    const mySum = summarizeStates(_ui.me.states, _ui.me.coveredSets, book);
    if (!mySum.hasAnyData) return;
    const prevStates = structuredClone(_ui.me.states);
    const prevCovered = structuredClone(_ui.me.coveredSets);
    _ui.me.states = createEmptyStates(book);
    _ui.me.coveredSets = new Array(book.sets.length).fill(false);
    _ui.selectionByFriend.clear();
    _ui.lastUndo = {
      label: "已清空我的卡集",
      restore: () => {
        _ui.me.states = prevStates;
        _ui.me.coveredSets = prevCovered;
      },
    };
    _saveStoreSoon();
    renderCardSwapView();
  });

  // 分享菜单内：复制换卡链接 / 复制短码 / 导出全景图
  $("btn-cs-copy-link")?.addEventListener("click", async () => {
    const link = buildShareLink(_ui.me.states, {
      bookId: _ui.bookId,
      name: _ui.me.name,
      baseUrl: PUBLIC_CARD_SWAP_URL,
    });
    const ok = await _copyTextWithFeedback($("btn-cs-share-menu"), link, "已复制链接");
    _closePopoverById("cs-share-popover");
    _setBanner(ok ? "已复制换卡链接" : "复制失败", ok ? "ok" : "warn");
  });

  $("btn-cs-copy-code")?.addEventListener("click", async () => {
    const code = encodeCardCode(_ui.me.states, _ui.bookId);
    const ok = await _copyTextWithFeedback($("btn-cs-share-menu"), code, "已复制短码");
    _closePopoverById("cs-share-popover");
    _setBanner(ok ? `已复制换卡码：${code}` : "复制失败", ok ? "ok" : "warn");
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
        _setBanner("已复制全景图到剪贴板，可直接粘贴发送", "ok");
      } else {
        const url = URL.createObjectURL(blob);
        const a = document.createElement("a");
        a.href = url;
        a.download = `hoopcoach_starcards_${_ui.bookId}.png`;
        a.click();
        setTimeout(() => URL.revokeObjectURL(url), 5000);
        _setBanner("已下载全景卡集图", "ok");
      }
    } catch (err) {
      _setBanner("导出失败：" + (err?.message || err), "warn");
    }
  });

  // 新增 / 切换 / 改名 / 删除朋友
  $("btn-cs-add-friend")?.addEventListener("click", () => {
    const f = {
      id: _genId(),
      name: `朋友 ${_ui.friends.length + 1}`,
      states: createEmptyStates(book),
      coveredSets: new Array(book.sets.length).fill(false),
      updated_at: new Date().toISOString(),
    };
    _ui.friends.push(f);
    _ui.activeFriendId = f.id;
    _ui.pasteFocus = "friend";
    _ui.showFriendEditor = false;
    _ui.settleOpen = false;
    _saveStoreSoon();
    renderCardSwapView();
  });

  const codeInput = $("cs-quick-code-input");
  const triggerCodeImport = () => {
    const val = String(codeInput?.value || "").trim();
    if (!val) return;
    if (_handleImportCodeOrLink(val, "auto") && codeInput) {
      codeInput.value = "";
    }
  };
  $("btn-cs-import-code")?.addEventListener("click", triggerCodeImport);
  codeInput?.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      triggerCodeImport();
    }
  });

  root.querySelectorAll("[data-cs-select-friend]").forEach((btn) => {
    btn.addEventListener("click", () => {
      _ui.activeFriendId = btn.dataset.csSelectFriend || "";
      _ui.settleOpen = false;
      _saveStoreSoon();
      renderCardSwapView();
    });
  });

  $("cs-friend-name-input")?.addEventListener("change", (e) => {
    const fr = _getActiveFriend();
    if (!fr) return;
    fr.name = String(e.target.value || "").trim().slice(0, 24) || fr.name;
    fr.updated_at = new Date().toISOString();
    _saveStoreSoon();
    renderCardSwapView();
  });

  $("btn-cs-delete-friend")?.addEventListener("click", () => {
    _closePopoverById("cs-friend-more-popover");
    const fr = _getActiveFriend();
    if (!fr) return;
    const removedIdx = _ui.friends.findIndex((x) => x.id === fr.id);
    const removedCopy = structuredClone(fr);
    _ui.friends = _ui.friends.filter((x) => x.id !== fr.id);
    _ui.selectionByFriend.delete(fr.id);
    _ui.activeFriendId = _ui.friends[0]?.id || "";
    _ui.settleOpen = false;
    _ui.lastUndo = {
      label: `已删除「${removedCopy.name}」`,
      restore: () => {
        const at = Math.max(0, Math.min(removedIdx, _ui.friends.length));
        _ui.friends.splice(at, 0, removedCopy);
        _ui.activeFriendId = removedCopy.id;
      },
    };
    _saveStoreSoon();
    renderCardSwapView();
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
        _ui.selectionByFriend.clear();
      } else {
        const fr = _getActiveFriend();
        if (!fr) return;
        fr.states[idx] = cycleCardState(fr.states[idx]);
        fr.coveredSets[setIdx] = true;
        fr.updated_at = new Date().toISOString();
        _ui.selectionByFriend.delete(fr.id);
      }
      _ui.settleOpen = false;
      _saveStoreSoon();
      renderCardSwapView();
    });
  });

  // 撮合芯片勾选 / 快捷预选 / 复制 / 销账
  const fr = _getActiveFriend();
  if (fr) {
    const plan = computeSwapPlan(_ui.me.states, fr.states, _ui.bookId);
    const sel = _getSelectionForFriend(fr.id, plan);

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

    $("btn-cs-copy-msg")?.addEventListener("click", (e) => {
      const pre = $("cs-msg-preview");
      const text = pre ? pre.textContent.trim() : "";
      _copyTextWithFeedback(e.currentTarget, text, "已复制");
    });

    $("btn-cs-open-settle")?.addEventListener("click", () => {
      _ui.settleOpen = !_ui.settleOpen;
      _ui.settleKeepExtra = new Set();
      renderCardSwapView();
    });
    $("btn-cs-settle-cancel")?.addEventListener("click", () => {
      _ui.settleOpen = false;
      renderCardSwapView();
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
      const snapFr = structuredClone(fr.states);
      const res = applyCompletedTrade(_ui.me.states, fr.states, {
        bookId: _ui.bookId,
        receivedIds: [...sel.want],
        sentIds: [...sel.give],
        keepExtraIds: [..._ui.settleKeepExtra],
      });
      _ui.me.states = res.myStates;
      fr.states = res.friendStates;
      fr.updated_at = new Date().toISOString();
      _ui.selectionByFriend.clear();
      _ui.settleOpen = false;
      _ui.settleKeepExtra = new Set();
      _ui.lastUndo = {
        label: `已更新库存：收 ${res.receivedApplied} · 送 ${res.sentApplied}`,
        restore: () => {
          _ui.me.states = snapMy;
          const target = _ui.friends.find((x) => x.id === fr.id);
          if (target) target.states = snapFr;
        },
      };
      _saveStoreSoon();
      renderCardSwapView();
    });
  }

  $("btn-cs-undo-trade")?.addEventListener("click", () => {
    if (!_ui.lastUndo) return;
    const fn = _ui.lastUndo.restore;
    _ui.lastUndo = null;
    if (typeof fn === "function") fn();
    _ui.selectionByFriend.clear();
    _saveStoreSoon();
    renderCardSwapView();
    _setBanner("已撤销", "info");
  });

  // 拖放图片直传（stopPropagation 防止内层导入框与外层面板重复触发）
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

  // 1) 剪贴板图片按当前上下文自动落位（空/展开我的卡集 → 我；其余 → 朋友）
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

  // 2) 非输入框内粘贴换卡短码/链接自动导入为好友
  const tag = (document.activeElement?.tagName || "").toUpperCase();
  if (tag === "INPUT" || tag === "TEXTAREA") return false;
  const txt = cd.getData("text/plain") || "";
  if (/\bHC\d+-[A-Za-z0-9_-]{4,96}\b/.test(txt)) {
    e.preventDefault();
    _handleImportCodeOrLink(txt, "auto");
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
        && _ui.settleOpen
        && !isFeedbackModalOpen()
        && !(state.picker && state.picker.open)
        && !state.settingsDrawerOpen
        && !state.liveDrawerOpen
      ) {
        _ui.settleOpen = false;
        renderCardSwapView();
      }
    });
  }
  await _loadStoreOnce(forceServer);
  renderCardSwapView();
}
