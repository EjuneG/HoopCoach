// 视图：球星杂志换卡助手（作战室内置版 · 100% 本地视觉识别 + 同稀有度撮合 + 免安装链接联动）
import { state } from "./state.js";
import { $, esc, syncSlidingPill } from "./utils.js";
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

const _ui = {
  loaded: false,
  serverLoaded: false,
  loading: false,
  saving: false,
  recognizing: false,
  saveTimer: null,
  bookId: DEFAULT_BOOK_ID,
  me: {
    name: "",
    states: createEmptyStates(),
    coveredSets: new Array(8).fill(false),
  },
  friends: [],
  activeFriendId: "",
  pasteTarget: "me", // "me" | "friend"
  showMyEditor: true,
  showFriendEditor: false,
  msgMode: "selected", // "selected" | "fair" | "all"
  includeMyCode: true,
  selectionByFriend: new Map(), // friendId -> { fp, want: Set, give: Set }
  settleOpen: false,
  settleKeepExtra: new Set(),
  lastUndo: null, // { label, restore: () => void }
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
  if (!text) return;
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
    }, 2200)
  );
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
  const mySum = summarizeStates(_ui.me.states, _ui.me.coveredSets, book);
  // 已有完整 8 套且有朋友时，默认收起“我的卡集”编辑矩阵，让撮合台直冲首屏
  if (mySum.coveredCount >= book.sets.length && _ui.friends.length > 0) {
    _ui.showMyEditor = false;
    _ui.pasteTarget = "friend";
  } else {
    _ui.showMyEditor = true;
    _ui.pasteTarget = mySum.coveredCount >= book.sets.length ? "friend" : "me";
  }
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

    // 取更新时间戳较新的一份，避免本地刚改完被旧文件覆盖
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
  const idx = _ui.friends.length + 1;
  active = {
    id: _genId(),
    name: String(nameHint || "").trim().slice(0, 24) || `朋友 ${idx}`,
    states: createEmptyStates(getBook(_ui.bookId)),
    coveredSets: new Array(getBook(_ui.bookId).sets.length).fill(false),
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
  // 默认按「同稀有度 1:1 凑套优先」自动预选
  const next = {
    fp,
    want: new Set(plan.suggestedWantIds),
    give: new Set(plan.suggestedGiveIds),
  };
  _ui.selectionByFriend.set(friendId, next);
  return next;
}

// ---------- 截图识别 & 短码导入 ----------

async function _handleImportImages(target, files, friendIdOverride = null) {
  if (_ui.recognizing) {
    _setBanner("正在识别上一批截图，请稍候片刻…", "info");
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
    if (friendIdOverride) {
      targetProfile = _ui.friends.find((f) => f.id === friendIdOverride) || _ensureFriend();
    } else {
      targetProfile = _ensureFriend();
    }
    _ui.activeFriendId = targetProfile.id;
    targetLabel = `朋友「${targetProfile.name}」`;
  }

  _ui.recognizing = true;
  _setBanner(`正在本地识别 ${list.length} 张截图并导入「${targetLabel}」…`, "info");

  let res = null;
  try {
    res = await recognizeStarCardImages(list, {
      bookId: _ui.bookId,
      baseStates: targetProfile.states,
      baseCoveredSets: targetProfile.coveredSets,
    });
  } catch (err) {
    _setBanner(`截图识别异常：${err?.message || err}`, "warn");
    return;
  } finally {
    _ui.recognizing = false;
  }

  if (!res.ok) {
    _setBanner(res.error || "未能识别截图，请确认截取的是游戏内「分享我的卡集」窗口", "warn");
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
    if (res.summary.coveredCount >= book.sets.length) {
      _ui.pasteTarget = "friend";
    }
  }

  const overlapTip = res.overlapCount > 0 ? `（自动合并去重 ${res.overlapCount} 套重叠）` : "";
  const remainTip =
    res.summary.coveredCount < book.sets.length
      ? ` · 当前已录 ${res.summary.coveredCount}/${book.sets.length} 套，继续贴另一半截图可自动拼全`
      : ` · 已完整拼齐 ${book.sets.length}/${book.sets.length} 套（${res.summary.owned}/${res.summary.total}，多余可送 ${res.summary.extra} 张）`;

  _saveStoreSoon();
  renderCardSwapView();
  _setBanner(`✓ 已为${targetLabel}识别 ${res.recognizedSetIndices.length} 套特刊${overlapTip}${remainTip}`, "ok");
}

function _handleImportCodeOrLink(rawText, mode = "auto") {
  const parsed = extractSharePayloadFromText(rawText);
  if (!parsed) {
    _setBanner("未找到有效的换卡短码（格式如 HC2-...）或换卡链接", "warn");
    return false;
  }
  if (!parsed.ok) {
    _setBanner(parsed.error || "换卡短码校验失败", "warn");
    return false;
  }

  if (mode === "me") {
    _ui.bookId = parsed.bookId;
    _ui.me.states = parsed.states;
    _ui.me.coveredSets = parsed.coveredSets;
    if (parsed.name && !_ui.me.name) _ui.me.name = parsed.name;
    _ui.selectionByFriend.clear();
    _saveStoreSoon();
    renderCardSwapView();
    const s = summarizeStates(_ui.me.states, _ui.me.coveredSets, getBook(_ui.bookId));
    _setBanner(`✓ 已通过短码导入我的卡集（${s.owned}/${s.total}，多余可送 ${s.extra} 张）`, "ok");
    return true;
  }

  // 导入为好友：若当前选中好友尚无数据则直接填入，否则新建或按同名覆盖
  const book = getBook(parsed.bookId);
  let target = null;
  if (parsed.name) {
    target = _ui.friends.find((f) => f.name === parsed.name) || null;
  }
  if (!target && mode === "current_friend") {
    target = _getActiveFriend();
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
  _ui.pasteTarget = "friend";
  _ui.selectionByFriend.delete(target.id);
  _ui.settleOpen = false;
  _saveStoreSoon();
  renderCardSwapView();

  const plan = computeSwapPlan(_ui.me.states, target.states, _ui.bookId);
  const tip = plan.totalPaired > 0
    ? `可同稀有度互换 ${plan.totalPaired} 对（🌈${plan.tiers.prism.pairedCount} 🥇${plan.tiers.gold.pairedCount} 🥈${plan.tiers.silver.pairedCount}）`
    : `TA 有 ${plan.totalWant} 张我缺 · 我有 ${plan.totalGive} 张 TA 缺`;
  _setBanner(`✓ 已载入「${target.name}」的卡集 · ${tip}`, "ok");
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

function _renderSetMatrixHtml(states, coveredSets, scope, book) {
  const summary = summarizeStates(states, coveredSets, book);
  return `
    <div class="cs-sets-grid">
      ${book.sets
        .map((s) => {
          const ps = summary.perSet[s.idx];
          const base = s.idx * book.slotsPerSet;
          const tilesHtml = [];
          for (let k = 0; k < book.slotsPerSet; k++) {
            const slot = k + 1;
            const st = states[base + k];
            const rar = getSlotRarity(slot);
            const stateCls = st === CARD_STATE.EXTRA ? "is-extra" : (st === CARD_STATE.OWNED ? "is-owned" : "is-missing");
            const stateText = st === CARD_STATE.EXTRA ? "多余可送" : (st === CARD_STATE.OWNED ? "已有1张(不送)" : "缺失");
            tilesHtml.push(`
              <button
                type="button"
                class="cs-tile ${stateCls} is-rar-${rar}"
                data-cs-tile-scope="${scope}"
                data-cs-idx="${base + k}"
                aria-label="${esc(s.name)}${slot} · ${RARITY_META[rar].label} · ${stateText} · 点击切换"
                title="${esc(s.name)}${slot}（${RARITY_META[rar].label}）· ${stateText}，点击循环切换"
              >
                <span class="cs-tile-num">${slot}</span>
                <span class="cs-tile-mark">${st === CARD_STATE.EXTRA ? "多" : ""}</span>
              </button>
            `);
          }
          const badge = ps.complete
            ? `<span class="cs-set-badge is-done">10/10 齐套</span>`
            : ps.covered
              ? `<span class="cs-set-badge">${ps.owned}/10 · 多${ps.extra}</span>`
              : `<span class="cs-set-badge is-uncovered">待录入</span>`;
          return `
            <div class="cs-set-card ${ps.complete ? "is-complete" : ""}">
              <div class="cs-set-head">
                <div class="cs-set-char">
                  ${_avatarHtml(s, "cs-set-avatar")}
                  <div>
                    <div class="cs-set-name">${esc(s.name)}</div>
                    <div class="cs-set-sub">${esc(s.fullName)}</div>
                  </div>
                </div>
                ${badge}
              </div>
              <div class="cs-tile-grid">${tilesHtml.join("")}</div>
            </div>
          `;
        })
        .join("")}
    </div>
  `;
}

function _renderTradeChipHtml(card, side, selected, setObj) {
  const rowNum = card.slot <= 5 ? 1 : 2;
  const colNum = card.slot <= 5 ? card.slot : card.slot - 5;
  const finishTip = card.completesSet
    ? (side === "want" ? "拿到后整套 10/10 齐套" : "送出可帮对方齐套")
    : (card.missingInSet === 2 ? "距齐套差2张" : `当前 ${card.setOwned}/10`);
  const badge = card.completesSet
    ? `<span class="cs-chip-tag is-finish">${side === "want" ? "🏆 齐套" : "帮齐套"}</span>`
    : card.missingInSet === 2
      ? `<span class="cs-chip-tag">差2齐</span>`
      : "";
  return `
    <button
      type="button"
      class="cs-trade-chip is-${card.rarity} ${selected ? "is-selected" : ""}"
      data-cs-toggle-side="${side}"
      data-cs-card-id="${esc(card.id)}"
      aria-pressed="${selected ? "true" : "false"}"
      title="${esc(card.label)} · 第${rowNum}行第${colNum}张 · ${RARITY_META[card.rarity].label} · ${finishTip}"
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
    return `
      <div class="panel cs-empty-stage" data-cs-drop="friend">
        <div class="cs-empty-stage-orb" aria-hidden="true">🃏</div>
        <h3 class="cs-empty-stage-title">拖入或粘贴朋友的卡集截图，秒出双向换卡清单</h3>
        <p class="cs-empty-stage-desc">
          朋友完全不用装软件——把 TA 发来的 2 张「分享我的卡集」截图直接拖进这里（或按 <kbd>Ctrl+V</kbd>），
          也可在左侧粘贴 TA 的 27 字换卡码，系统按 <strong>🌈彩(9～10) / 🥇金(5～8) / 🥈银(1～4)</strong> 自动撮合 1:1 对换。
        </p>
        <div class="cs-empty-stage-actions">
          <button type="button" class="action-btn action-btn-primary" id="btn-cs-first-friend-upload">📷 选图导入第一位朋友</button>
          <button type="button" class="action-btn" id="btn-cs-first-friend-manual">✏️ 先建空白朋友槽</button>
        </div>
      </div>
    `;
  }

  const frSum = summarizeStates(activeFriend.states, activeFriend.coveredSets, book);
  const plan = computeSwapPlan(_ui.me.states, activeFriend.states, _ui.bookId);
  const sel = _getSelectionForFriend(activeFriend.id, plan);
  const myCode = encodeCardCode(_ui.me.states, _ui.bookId);
  const previewText = formatSwapMessage(plan, {
    mode: _ui.msgMode,
    friendName: activeFriend.name,
    selectedWantIds: sel.want,
    selectedGiveIds: sel.give,
    shareCode: _ui.includeMyCode && mySum.hasAnyData ? myCode : "",
  });

  const selWantCount = sel.want.size;
  const selGiveCount = sel.give.size;

  const tiersHtml = RARITY_ORDER.map((rKey) => {
    const tier = plan.tiers[rKey];
    const m = tier.meta;
    const rangeTxt = rKey === "prism" ? "9～10 号位" : (rKey === "gold" ? "5～8 号位" : "1～4 号位");
    const emptyTier = tier.want.length === 0 && tier.give.length === 0;
    if (emptyTier) {
      return `
        <div class="cs-tier-card is-empty is-${rKey}">
          <div class="cs-tier-head">
            <span class="cs-tier-title">${m.icon} ${m.label}<span class="cs-tier-range">${rangeTxt}</span></span>
            <span class="cs-tier-summary-muted">暂无互补可换</span>
          </div>
        </div>
      `;
    }
    const pairPill = tier.pairedCount > 0
      ? `<span class="cs-pair-pill is-${rKey}">同稀有度可互换 ${tier.pairedCount} 对</span>`
      : `<span class="cs-pair-pill is-neutral">单边互补（可跨档商量或互赠）</span>`;

    return `
      <div class="cs-tier-card is-${rKey}">
        <div class="cs-tier-head">
          <span class="cs-tier-title">${m.icon} ${m.label}<span class="cs-tier-range">${rangeTxt}</span></span>
          ${pairPill}
        </div>
        <div class="cs-tier-cols">
          <div class="cs-tier-col">
            <div class="cs-tier-col-head">
              <span>✨ TA 多且我缺（我想要）</span>
              <span class="cs-tier-col-cnt">${tier.want.length} 张</span>
            </div>
            <div class="cs-chip-list">
              ${tier.want.length
                ? tier.want.map((c) => _renderTradeChipHtml(c, "want", sel.want.has(c.id), book.sets[c.setIdx])).join("")
                : `<span class="cs-col-empty">这一档 TA 暂无多余卡能补我</span>`}
            </div>
          </div>
          <div class="cs-tier-col">
            <div class="cs-tier-col-head">
              <span>🎁 我多且 TA 缺（我能给）</span>
              <span class="cs-tier-col-cnt">${tier.give.length} 张</span>
            </div>
            <div class="cs-chip-list">
              ${tier.give.length
                ? tier.give.map((c) => _renderTradeChipHtml(c, "give", sel.give.has(c.id), book.sets[c.setIdx])).join("")
                : `<span class="cs-col-empty">这一档我暂无多余卡可给 TA</span>`}
            </div>
          </div>
        </div>
      </div>
    `;
  }).join("");

  // 换完销账内联面板
  let settleHtml = "";
  if (_ui.settleOpen && (selWantCount > 0 || selGiveCount > 0)) {
    const recCards = plan.want.filter((c) => sel.want.has(c.id));
    const sentCards = plan.give.filter((c) => sel.give.has(c.id));
    settleHtml = `
      <div class="cs-settle-box">
        <div class="cs-settle-head">
          <strong>确认本次换卡销账（自动更新我的卡集与「${esc(activeFriend.name)}」记录）</strong>
          <button type="button" class="link-btn" id="btn-cs-settle-cancel">取消</button>
        </div>
        <div class="cs-settle-body">
          ${recCards.length ? `<div class="cs-settle-row"><span class="cs-settle-tag is-in">我收到（缺→有）</span><span>${recCards.map((c) => esc(c.label)).join("、")}</span></div>` : ""}
          ${sentCards.length ? `
            <div class="cs-settle-row is-out-wrap">
              <span class="cs-settle-tag is-out">我送出（多→有）</span>
              <div class="cs-settle-sent-list">
                ${sentCards.map((c) => {
                  const keep = _ui.settleKeepExtra.has(c.id);
                  return `
                    <label class="cs-keep-extra-pill ${keep ? "is-keep" : ""}" title="如果这张你原本有 3 张以上，送出 1 张后仍有多余可勾选">
                      <input type="checkbox" data-cs-keep-extra="${esc(c.id)}" ${keep ? "checked" : ""} />
                      <span>${esc(c.label)}${keep ? "（仍留多）" : ""}</span>
                    </label>
                  `;
                }).join("")}
              </div>
            </div>
          ` : ""}
        </div>
        <div class="cs-settle-foot">
          <span class="panel-sub">若送出的卡原本有 3+ 张，勾选「仍留多」就不会消掉它的多余标记；更新后随时可点撤销</span>
          <button type="button" class="action-btn action-btn-primary" id="btn-cs-settle-confirm">✓ 确认更新库存</button>
        </div>
      </div>
    `;
  }

  return `
    <section class="panel cs-stage-panel" data-cs-drop="friend">
      <div class="cs-friend-bar">
        <div class="cs-friend-bar-left">
          <input
            type="text"
            id="cs-friend-name-input"
            class="cs-inline-name-input"
            value="${esc(activeFriend.name)}"
            maxlength="24"
            autocomplete="off"
            aria-label="当前朋友备注名"
            title="点击修改朋友备注名"
          />
          <span class="cs-meta-pill">${frSum.hasAnyData ? `已集 ${frSum.owned}/${frSum.total} · 可送 ${frSum.extra}` : "待导入 TA 的截图"}</span>
          ${frSum.hasAnyData && frSum.coveredCount < book.sets.length ? `<span class="cs-meta-pill">已录 ${frSum.coveredCount}/${book.sets.length} 套</span>` : ""}
        </div>
        <div class="cs-friend-bar-actions">
          <button
            type="button"
            class="mini-btn ${_ui.pasteTarget === "friend" ? "is-paste-active" : ""}"
            id="btn-cs-set-paste-friend"
            aria-pressed="${_ui.pasteTarget === "friend" ? "true" : "false"}"
            title="点击后直接按 Ctrl+V 贴图会导入给当前朋友"
          >${_ui.pasteTarget === "friend" ? "📋 Ctrl+V → 贴给 TA" : "设为 Ctrl+V 贴图目标"}</button>
          <button type="button" class="action-btn action-btn-sm action-btn-primary" id="btn-cs-friend-upload">📷 传 TA 截图</button>
          <button type="button" class="action-btn action-btn-sm" id="btn-cs-toggle-friend-editor" aria-expanded="${_ui.showFriendEditor ? "true" : "false"}">${_ui.showFriendEditor ? "收起 TA 卡集" : "查看/微调 TA 卡集"}</button>
          <button type="button" class="action-btn action-btn-sm cs-danger-btn" id="btn-cs-delete-friend" title="移除该朋友记录">删除</button>
        </div>
      </div>

      ${_ui.showFriendEditor ? `
        <div class="cs-sub-editor">
          <div class="cs-sub-editor-tip">直接拖入或按 Ctrl+V 粘贴「${esc(activeFriend.name)}」的 2 张截图即可自动识别并合并重叠；点击任意小格可手工修正（缺 → 有 → 多）。</div>
          ${_renderSetMatrixHtml(activeFriend.states, activeFriend.coveredSets, "friend", book)}
        </div>
      ` : ""}

      ${!frSum.hasAnyData ? `
        <div class="cs-drop-callout" id="cs-friend-empty-drop">
          <div>
            <strong>还没录入「${esc(activeFriend.name)}」的卡集</strong>
            <p class="panel-sub">直接把 TA 发来的 2 张游戏截图拖进此框、点上方「传 TA 截图」，或直接按 <kbd>Ctrl+V</kbd> 贴图即可秒出结果</p>
          </div>
          <button type="button" class="action-btn action-btn-primary" id="btn-cs-friend-upload-inline">📷 选择 TA 的截图（支持多选）</button>
        </div>
      ` : !mySum.hasAnyData ? `
        <div class="cs-drop-callout">
          <div>
            <strong>已识别「${esc(activeFriend.name)}」的卡集（${frSum.owned}/${frSum.total}），还差录入你自己的卡集</strong>
            <p class="panel-sub">点上方「导入我的截图」或展开「我的卡集」贴入你的 2 张截图，马上自动交叉配对</p>
          </div>
          <button type="button" class="action-btn action-btn-primary" id="btn-cs-open-my-upload">📷 导入我的截图</button>
        </div>
      ` : `
        <div class="cs-fair-strip">
          <div class="cs-fair-kpis">
            <span class="cs-fair-kpi is-prism">🌈 彩换彩 <strong>${plan.tiers.prism.pairedCount}</strong> 对 <small>(要${plan.tiers.prism.want.length}/给${plan.tiers.prism.give.length})</small></span>
            <span class="cs-fair-kpi is-gold">🥇 金换金 <strong>${plan.tiers.gold.pairedCount}</strong> 对 <small>(要${plan.tiers.gold.want.length}/给${plan.tiers.gold.give.length})</small></span>
            <span class="cs-fair-kpi is-silver">🥈 银换银 <strong>${plan.tiers.silver.pairedCount}</strong> 对 <small>(要${plan.tiers.silver.want.length}/给${plan.tiers.silver.give.length})</small></span>
          </div>
          <div class="cs-fair-tools">
            <button type="button" class="mini-btn" id="btn-cs-pick-fair" title="每档自动预选等量凑套优先卡片">✨ 同稀有度 1:1</button>
            <button type="button" class="mini-btn" id="btn-cs-pick-all">全选互补</button>
            <button type="button" class="mini-btn" id="btn-cs-pick-clear">清空勾选</button>
          </div>
        </div>

        <div class="cs-tiers-wrap">${tiersHtml}</div>

        <div class="cs-output-dock">
          <div class="cs-output-head">
            <div class="cs-output-head-left">
              <span class="cs-output-title">发给「${esc(activeFriend.name)}」的换卡清单</span>
              <span class="cs-sel-badge">已选：要 ${selWantCount} 张 · 给 ${selGiveCount} 张</span>
            </div>
            <div class="cs-output-controls">
              <div class="seg seg-sm" id="cs-msg-mode-seg">
                <button type="button" class="seg-btn ${_ui.msgMode === "selected" ? "active" : ""}" data-cs-mmode="selected">按勾选</button>
                <button type="button" class="seg-btn ${_ui.msgMode === "fair" ? "active" : ""}" data-cs-mmode="fair">仅同稀有度</button>
                <button type="button" class="seg-btn ${_ui.msgMode === "all" ? "active" : ""}" data-cs-mmode="all">全部互补</button>
              </div>
              <label class="cs-chk-inline">
                <input type="checkbox" id="cs-chk-include-code" ${_ui.includeMyCode ? "checked" : ""} />
                <span>附我的换卡码</span>
              </label>
            </div>
          </div>

          <pre class="cs-msg-preview" id="cs-msg-preview">${esc(previewText)}</pre>

          <div class="cs-output-actions">
            <span class="cs-copy-wrap">
              <button type="button" class="action-btn action-btn-primary" id="btn-cs-copy-msg">📋 一键复制换卡清单</button>
              <span class="cs-copy-tip" role="status"></span>
            </span>
            <button
              type="button"
              class="action-btn"
              id="btn-cs-open-settle"
              aria-expanded="${_ui.settleOpen ? "true" : "false"}"
              ${(selWantCount === 0 && selGiveCount === 0) ? "disabled" : ""}
              title="换完卡后点此一键同步双方库存"
            >✅ 标记已换完（更新库存）</button>
          </div>

          ${settleHtml}
        </div>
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
  if (el.dataset.csMmode) {
    return { type: "mmode", mode: el.dataset.csMmode };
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
  } else if (key.type === "mmode") {
    target = root.querySelector(`[data-cs-mmode="${CSS.escape(key.mode)}"]`);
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

  const undoBarHtml = _ui.lastUndo
    ? `
      <div class="cs-undo-bar" role="status">
        <span>${esc(_ui.lastUndo.label)}</span>
        <button type="button" class="mini-btn" id="btn-cs-undo-trade">↩️ 撤销</button>
      </div>
    `
    : "";

  const friendsListHtml = rankedFriends.length
    ? rankedFriends
        .map(({ friend, plan, summary }) => {
          const isActive = activeFriend && friend.id === activeFriend.id;
          let badgeHtml = `<span class="cs-fr-badge is-muted">待导入截图</span>`;
          if (summary.hasAnyData) {
            if (plan.totalPaired > 0) {
              const parts = [];
              if (plan.tiers.prism.pairedCount) parts.push(`🌈${plan.tiers.prism.pairedCount}`);
              if (plan.tiers.gold.pairedCount) parts.push(`🥇${plan.tiers.gold.pairedCount}`);
              if (plan.tiers.silver.pairedCount) parts.push(`🥈${plan.tiers.silver.pairedCount}`);
              badgeHtml = `<span class="cs-fr-badge is-good">可互换 ${plan.totalPaired} 对 · ${parts.join(" ")}</span>`;
            } else if (plan.totalWant > 0) {
              badgeHtml = `<span class="cs-fr-badge is-want">TA 多 ${plan.totalWant} 张我缺</span>`;
            } else if (plan.totalGive > 0) {
              badgeHtml = `<span class="cs-fr-badge is-give">我可送 ${plan.totalGive} 张</span>`;
            } else {
              badgeHtml = `<span class="cs-fr-badge is-muted">暂无互补</span>`;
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
    : `<div class="cs-friends-empty">还没有朋友记录；点「+ 新增」或直接拖入 TA 的截图即可开始</div>`;

  root.innerHTML = `
    <input type="file" id="cs-file-me" accept="image/*" multiple class="hidden" />
    <input type="file" id="cs-file-friend" accept="image/*" multiple class="hidden" />

    <section class="panel cs-hero-panel" data-cs-drop="me">
      <div class="cs-hero-top">
        <div class="cs-hero-info">
          <div class="cs-hero-title-row">
            <h2 class="panel-title">球星杂志换卡助手</h2>
            <span class="pill">${esc(book.title)}</span>
            ${mySum.hasAnyData ? `<span class="cs-cov-pill">${mySum.coveredCount >= book.sets.length ? `已齐录 ${book.sets.length}/${book.sets.length} 套` : `已录 ${mySum.coveredCount}/${book.sets.length} 套 · 补贴余下截图可拼全`}</span>` : ""}
          </div>
          <div class="cs-hero-stats">
            <span class="cs-stat-chip">已集 <strong>${mySum.owned}</strong>/${mySum.total}</span>
            <span class="cs-stat-chip">缺 <strong>${mySum.missing}</strong> ${_renderRarityDotsHtml(mySum.byRarity, "missing")}</span>
            <span class="cs-stat-chip is-extra">多余可送 <strong>${mySum.extra}</strong> ${_renderRarityDotsHtml(mySum.byRarity, "extra")}</span>
            <span class="cs-stat-hint">1～4 银 · 5～8 金 · 9～10 彩 · 仅「多」可赠</span>
          </div>
        </div>

        <div class="cs-hero-actions">
          <button type="button" class="action-btn action-btn-primary" id="btn-cs-my-upload">📷 导入我的截图</button>
          <span class="cs-copy-wrap">
            <button type="button" class="action-btn" id="btn-cs-copy-link" ${mySum.hasAnyData ? "" : "disabled"} title="生成免安装网页链接发给朋友，手机/电脑点开即可直接贴图比对">🔗 复制换卡链接</button>
            <span class="cs-copy-tip" role="status"></span>
          </span>
          <span class="cs-copy-wrap">
            <button type="button" class="action-btn" id="btn-cs-copy-code" ${mySum.hasAnyData ? "" : "disabled"} title="复制 27 字紧凑换卡码">🏷️ 复制短码</button>
            <span class="cs-copy-tip" role="status"></span>
          </span>
          <span class="cs-copy-wrap">
            <button type="button" class="action-btn" id="btn-cs-export-png" ${mySum.hasAnyData ? "" : "disabled"} title="把 8 套卡压成 1 张高清全景图（支持直接贴到群里）">🖼️ 导出全景图</button>
            <span class="cs-copy-tip" role="status"></span>
          </span>
          <button type="button" class="action-btn" id="btn-cs-toggle-my-editor" aria-expanded="${_ui.showMyEditor ? "true" : "false"}">${_ui.showMyEditor ? "收起我的卡集 ▴" : "展开我的卡集 ▾"}</button>
        </div>
      </div>

      <div id="cs-status-banner" class="cs-status-banner ${_ui.bannerMsg ? "is-" + _ui.bannerTone : "hidden"}" role="status">${esc(_ui.bannerMsg)}</div>
      ${undoBarHtml}

      ${_ui.showMyEditor ? `
        <div class="cs-my-editor">
          <div class="cs-my-editor-bar">
            <div class="cs-my-editor-left">
              <span class="cs-drop-hint">直接拖入或 <kbd>Ctrl+V</kbd> 粘贴游戏「分享我的卡集」上下 2 张截图（重叠自动合并），也可点小格手动切 <strong>缺 → 有 → 多</strong></span>
            </div>
            <div class="cs-my-editor-right">
              <button
                type="button"
                class="mini-btn ${_ui.pasteTarget === "me" ? "is-paste-active" : ""}"
                id="btn-cs-set-paste-me"
                aria-pressed="${_ui.pasteTarget === "me" ? "true" : "false"}"
              >${_ui.pasteTarget === "me" ? "📋 Ctrl+V → 贴给自己" : "设为 Ctrl+V 贴图目标"}</button>
              <input
                type="text"
                id="cs-my-name-input"
                class="ctrl-input cs-my-name-input"
                value="${esc(_ui.me.name)}"
                maxlength="20"
                autocomplete="off"
                placeholder="我的昵称（分享用，可选）"
                aria-label="我的昵称"
              />
              <button type="button" class="mini-btn" id="btn-cs-clear-me" title="清空我的 80 张卡">清空</button>
            </div>
          </div>
          ${_renderSetMatrixHtml(_ui.me.states, _ui.me.coveredSets, "me", book)}
        </div>
      ` : ""}
    </section>

    <div class="cs-workbench">
      <aside class="panel cs-friends-panel">
        <div class="cs-friends-head">
          <div>
            <h3 class="cs-panel-sub-title">朋友 / 群友换卡池</h3>
            <span class="panel-sub">按同稀有度可换度自动排前</span>
          </div>
          <button type="button" class="action-btn action-btn-sm action-btn-primary" id="btn-cs-add-friend">+ 新增</button>
        </div>

        <div class="cs-code-import-row">
          <input
            type="text"
            id="cs-quick-code-input"
            class="ctrl-input grow"
            autocomplete="off"
            placeholder="粘贴朋友的 HC2- 短码或换卡链接…"
            aria-label="粘贴朋友的换卡短码或链接"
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

  _bindRenderedEvents(root);
  _restoreFocusKey(root, focusKey);
  requestAnimationFrame(() => {
    const seg = $("cs-msg-mode-seg");
    if (seg) syncSlidingPill(seg, ".seg-btn.active", { immediate: true });
  });
}

function _bindRenderedEvents(root) {
  const book = getBook(_ui.bookId);

  // 文件选择器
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

  $("btn-cs-my-upload")?.addEventListener("click", () => {
    _ui.pasteTarget = "me";
    fileMe?.click();
  });
  $("btn-cs-open-my-upload")?.addEventListener("click", () => {
    _ui.pasteTarget = "me";
    _ui.showMyEditor = true;
    fileMe?.click();
  });
  $("btn-cs-friend-upload")?.addEventListener("click", () => {
    _ui.pasteTarget = "friend";
    fileFriend?.click();
  });
  $("btn-cs-friend-upload-inline")?.addEventListener("click", () => {
    _ui.pasteTarget = "friend";
    fileFriend?.click();
  });
  $("btn-cs-first-friend-upload")?.addEventListener("click", () => {
    _ui.pasteTarget = "friend";
    fileFriend?.click();
  });
  $("btn-cs-first-friend-manual")?.addEventListener("click", () => {
    _ensureFriend();
    _ui.showFriendEditor = true;
    _ui.pasteTarget = "friend";
    _saveStoreSoon();
    renderCardSwapView();
  });

  $("btn-cs-toggle-my-editor")?.addEventListener("click", () => {
    _ui.showMyEditor = !_ui.showMyEditor;
    renderCardSwapView();
  });
  $("btn-cs-toggle-friend-editor")?.addEventListener("click", () => {
    _ui.showFriendEditor = !_ui.showFriendEditor;
    renderCardSwapView();
  });

  $("btn-cs-set-paste-me")?.addEventListener("click", () => {
    _ui.pasteTarget = "me";
    renderCardSwapView();
    _setBanner("已切换：接下来直接按 Ctrl+V 贴图会导入到「我的卡集」", "info");
  });
  $("btn-cs-set-paste-friend")?.addEventListener("click", () => {
    _ui.pasteTarget = "friend";
    renderCardSwapView();
    const fr = _getActiveFriend();
    _setBanner(`已切换：接下来直接按 Ctrl+V 贴图会导入给「${fr ? fr.name : "朋友"}」`, "info");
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
    _setBanner("已清空我的卡集，随时可重新贴图或点撤销恢复", "info");
  });

  // 复制换卡链接 / 27字短码 / 导出全景图
  $("btn-cs-copy-link")?.addEventListener("click", (e) => {
    const link = buildShareLink(_ui.me.states, {
      bookId: _ui.bookId,
      name: _ui.me.name,
      baseUrl: PUBLIC_CARD_SWAP_URL,
    });
    _copyTextWithFeedback(e.currentTarget, link, "已复制链接");
  });
  $("btn-cs-copy-code")?.addEventListener("click", (e) => {
    const code = encodeCardCode(_ui.me.states, _ui.bookId);
    _copyTextWithFeedback(e.currentTarget, code, "已复制短码");
  });
  $("btn-cs-export-png")?.addEventListener("click", async (e) => {
    const btn = e.currentTarget;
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
        _reportCopyButton(btn, true, "已复制图片");
        _setBanner("✓ 已生成 1 张全景卡集图并复制到剪贴板，去微信/QQ 直接 Ctrl+V 即可发送！", "ok");
      } else {
        const url = URL.createObjectURL(blob);
        const a = document.createElement("a");
        a.href = url;
        a.download = `hoopcoach_starcards_${_ui.bookId}.png`;
        a.click();
        setTimeout(() => URL.revokeObjectURL(url), 5000);
        _reportCopyButton(btn, true, "已下载 PNG");
        _setBanner("✓ 已下载 1 张全景卡集 PNG（含 27 字换卡码）", "ok");
      }
    } catch (err) {
      _reportCopyButton(btn, false, "导出失败");
      _setBanner("全景图导出失败：" + (err?.message || err), "warn");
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
    _ui.pasteTarget = "friend";
    _ui.showFriendEditor = false;
    _ui.settleOpen = false;
    _saveStoreSoon();
    renderCardSwapView();
  });

  const codeInput = $("cs-quick-code-input");
  const triggerCodeImport = () => {
    const val = String(codeInput?.value || "").trim();
    if (!val) return;
    if (_handleImportCodeOrLink(val, "auto")) {
      if (codeInput) codeInput.value = "";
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
      _ui.pasteTarget = "friend";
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
    const fr = _getActiveFriend();
    if (!fr) return;
    const removedIdx = _ui.friends.findIndex((x) => x.id === fr.id);
    const removedCopy = structuredClone(fr);
    _ui.friends = _ui.friends.filter((x) => x.id !== fr.id);
    _ui.selectionByFriend.delete(fr.id);
    _ui.activeFriendId = _ui.friends[0]?.id || "";
    _ui.settleOpen = false;
    _ui.lastUndo = {
      label: `已移除「${removedCopy.name}」的卡集记录`,
      restore: () => {
        const at = Math.max(0, Math.min(removedIdx, _ui.friends.length));
        _ui.friends.splice(at, 0, removedCopy);
        _ui.activeFriendId = removedCopy.id;
      },
    };
    _saveStoreSoon();
    renderCardSwapView();
    _setBanner(`已移除「${removedCopy.name}」的卡集记录`, "info");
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

  // 撮合卡片勾选 / 快捷预选 / 文案模式 / 复制清单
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
        _ui.msgMode = "selected";
        renderCardSwapView();
      });
    });

    $("btn-cs-pick-fair")?.addEventListener("click", () => {
      sel.want = new Set(plan.suggestedWantIds);
      sel.give = new Set(plan.suggestedGiveIds);
      _ui.msgMode = "selected";
      renderCardSwapView();
    });
    $("btn-cs-pick-all")?.addEventListener("click", () => {
      sel.want = new Set(plan.want.map((c) => c.id));
      sel.give = new Set(plan.give.map((c) => c.id));
      _ui.msgMode = "selected";
      renderCardSwapView();
    });
    $("btn-cs-pick-clear")?.addEventListener("click", () => {
      sel.want = new Set();
      sel.give = new Set();
      _ui.settleOpen = false;
      renderCardSwapView();
    });

    root.querySelectorAll("[data-cs-mmode]").forEach((btn) => {
      btn.addEventListener("click", () => {
        _ui.msgMode = btn.dataset.csMmode || "selected";
        renderCardSwapView();
      });
    });

    $("cs-chk-include-code")?.addEventListener("change", (e) => {
      _ui.includeMyCode = Boolean(e.target.checked);
      renderCardSwapView();
    });

    $("btn-cs-copy-msg")?.addEventListener("click", (e) => {
      const pre = $("cs-msg-preview");
      const text = pre ? pre.textContent.trim() : "";
      _copyTextWithFeedback(e.currentTarget, text, "已复制清单");
    });

    // 换完一键销账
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
        label: `✓ 已同步库存：收到 ${res.receivedApplied} 张、送出 ${res.sentApplied} 张（与「${fr.name}」）`,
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
    _setBanner("已撤销刚才的操作", "info");
  });

  // 拖放图片直传（支持分别拖到「我的卡集」或「朋友撮合台」）
  root.querySelectorAll("[data-cs-drop]").forEach((zone) => {
    const target = zone.dataset.csDrop;
    zone.addEventListener("dragover", (e) => {
      if (!e.dataTransfer || !Array.from(e.dataTransfer.types || []).includes("Files")) return;
      e.preventDefault();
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
      zone.classList.remove("is-dragover");
      const files = e.dataTransfer?.files;
      if (files && files.length) {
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

  // 1) 剪贴板有图片：支持多图/单图直接贴入当前目标（我的卡集 / 朋友）
  const imgFiles = [];
  for (const item of cd.items || []) {
    if (item.type && item.type.startsWith("image/")) {
      const f = item.getAsFile();
      if (f) imgFiles.push(f);
    }
  }
  if (imgFiles.length) {
    e.preventDefault();
    _handleImportImages(_ui.pasteTarget, imgFiles);
    return true;
  }

  // 2) 若不在输入框内且粘贴了 HC2- 短码/换卡链接，自动导入为好友
  const tag = (document.activeElement?.tagName || "").toUpperCase();
  if (tag === "INPUT" || tag === "TEXTAREA") return false;
  const txt = cd.getData("text/plain") || "";
  if (/\bHC\d+-[A-Za-z0-9_-]{18,40}\b/.test(txt)) {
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
