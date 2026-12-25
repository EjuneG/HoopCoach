// 球星杂志换卡核心引擎（零 DOM 依赖，作战室 & 官网免安装页 100% 复用）
// 规则真值：
// - 状态：0 = 缺，1 = 有（仅1张，不可送），2 = 多（可送）
// - 稀有度：1~4 = 银卡（silver），5~8 = 金卡（gold），9~10 = 彩卡（prism）
// - 报号习惯：角色简称 + 1~10 编号（例：远野5、远野10）

export const CARD_STATE = Object.freeze({
  MISSING: 0,
  OWNED: 1,
  EXTRA: 2,
});

export const RARITY_META = Object.freeze({
  prism: { key: "prism", label: "彩卡", short: "彩", icon: "🌈", slots: [9, 10], rank: 3 },
  gold: { key: "gold", label: "金卡", short: "金", icon: "🥇", slots: [5, 6, 7, 8], rank: 2 },
  silver: { key: "silver", label: "银卡", short: "银", icon: "🥈", slots: [1, 2, 3, 4], rank: 1 },
});

export const RARITY_ORDER = Object.freeze(["prism", "gold", "silver"]);

export const DEFAULT_BOOK_ID = "s2";

export const CARD_BOOKS = Object.freeze({
  s2: Object.freeze({
    id: "s2",
    codePrefix: "HC2-",
    versionByte: 2,
    title: "S2 雪原球星杂志",
    slotsPerSet: 10,
    sets: Object.freeze([
      Object.freeze({ idx: 0, wave: 1, charId: 1041, name: "岚山", fullName: "岚山 吟子", head: "portrait_head_1041_岚山.png", siteHead: "head_1041.png", color: "#58b4e8" }),
      Object.freeze({ idx: 1, wave: 1, charId: 1014, name: "藤松", fullName: "藤松 玖怜", head: "portrait_head_1014_藤松.png", siteHead: "head_1014.png", color: "#c95b3e" }),
      Object.freeze({ idx: 2, wave: 1, charId: 1038, name: "降旗", fullName: "降旗 千红纱", head: "portrait_head_1038_降旗.png", siteHead: "head_1038.png", color: "#d64e6c" }),
      Object.freeze({ idx: 3, wave: 1, charId: 1042, name: "远野", fullName: "远野 桐", head: "portrait_head_1042_远野.png", siteHead: "head_1042.png", color: "#e8a845" }),
      Object.freeze({ idx: 4, wave: 1, charId: 1040, name: "美星", fullName: "美星 栗栖", head: "portrait_head_1040_美星.png", siteHead: "head_1040.png", color: "#5f5d9c" }),
      Object.freeze({ idx: 5, wave: 1, charId: 1039, name: "林原", fullName: "林原 树里", head: "portrait_head_1039_林原.png", siteHead: "head_1039.png", color: "#7f7a68" }),
      Object.freeze({ idx: 6, wave: 1, charId: 1001, name: "澪奈", fullName: "澪奈·贾妮丝", head: "portrait_head_1001_澪奈.png", siteHead: "head_1001.png", color: "#e04a4a" }),
      Object.freeze({ idx: 7, wave: 1, charId: 1002, name: "龙宫寺", fullName: "龙宫寺 心叶", head: "portrait_head_1002_龙宫寺.png", siteHead: "head_1002.png", color: "#534887" }),
    ]),
  }),
});

export function getBook(bookId = DEFAULT_BOOK_ID) {
  return CARD_BOOKS[bookId] || CARD_BOOKS[DEFAULT_BOOK_ID];
}

export function getBookCardCount(book = getBook()) {
  return book.sets.length * book.slotsPerSet;
}

export function getBookSubtitle(book = getBook()) {
  return `${book.sets.length} 套 · ${getBookCardCount(book)} 张`;
}

export function getBookWaves(book = getBook()) {
  const waves = [];
  const seen = new Set();
  for (const s of book.sets) {
    const w = Number(s.wave) || 1;
    if (!seen.has(w)) {
      seen.add(w);
      waves.push(w);
    }
  }
  return waves.toSorted((a, b) => a - b);
}

export function getSlotRarity(slot) {
  const n = Number(slot);
  if (n >= 9) return "prism";
  if (n >= 5) return "gold";
  return "silver";
}

export function createEmptyStates(book = getBook()) {
  return new Array(getBookCardCount(book)).fill(CARD_STATE.MISSING);
}

export function normalizeStates(raw, book = getBook()) {
  const total = getBookCardCount(book);
  const out = new Array(total).fill(CARD_STATE.MISSING);
  if (!Array.isArray(raw)) return out;
  for (let i = 0; i < total && i < raw.length; i++) {
    const v = Number(raw[i]);
    out[i] = v === 2 ? 2 : v === 1 ? 1 : 0;
  }
  return out;
}

export function normalizeCoveredSets(raw, states = null, book = getBook()) {
  const n = book.sets.length;
  const out = new Array(n).fill(false);
  if (Array.isArray(raw)) {
    for (let i = 0; i < n && i < raw.length; i++) {
      out[i] = Boolean(raw[i]);
    }
  }
  if (Array.isArray(states)) {
    for (let s = 0; s < n; s++) {
      const base = s * book.slotsPerSet;
      for (let k = 0; k < book.slotsPerSet; k++) {
        if (Number(states[base + k]) > 0) {
          out[s] = true;
          break;
        }
      }
    }
  }
  return out;
}

export function cycleCardState(current) {
  const v = Number(current);
  if (v === CARD_STATE.MISSING) return CARD_STATE.OWNED;
  if (v === CARD_STATE.OWNED) return CARD_STATE.EXTRA;
  return CARD_STATE.MISSING;
}

export function summarizeStates(states, coveredSets = null, book = getBook()) {
  const st = normalizeStates(states, book);
  const cov = normalizeCoveredSets(coveredSets, st, book);
  const total = st.length;
  let owned = 0;
  let missing = 0;
  let extra = 0;
  let completeSets = 0;
  const byRarity = {
    prism: { owned: 0, missing: 0, extra: 0, total: 0 },
    gold: { owned: 0, missing: 0, extra: 0, total: 0 },
    silver: { owned: 0, missing: 0, extra: 0, total: 0 },
  };
  const perSet = book.sets.map((s) => {
    const base = s.idx * book.slotsPerSet;
    let sOwned = 0;
    let sExtra = 0;
    let sMissing = 0;
    for (let k = 0; k < book.slotsPerSet; k++) {
      const v = st[base + k];
      const rar = getSlotRarity(k + 1);
      byRarity[rar].total += 1;
      if (v === CARD_STATE.MISSING) {
        missing += 1;
        sMissing += 1;
        byRarity[rar].missing += 1;
      } else {
        owned += 1;
        sOwned += 1;
        byRarity[rar].owned += 1;
        if (v === CARD_STATE.EXTRA) {
          extra += 1;
          sExtra += 1;
          byRarity[rar].extra += 1;
        }
      }
    }
    if (sOwned === book.slotsPerSet) completeSets += 1;
    return {
      idx: s.idx,
      name: s.name,
      owned: sOwned,
      missing: sMissing,
      extra: sExtra,
      complete: sOwned === book.slotsPerSet,
      covered: Boolean(cov[s.idx]),
    };
  });
  const coveredCount = cov.filter(Boolean).length;
  return {
    total,
    owned,
    missing,
    extra,
    completeSets,
    totalSets: book.sets.length,
    coveredCount,
    hasAnyData: owned > 0 || coveredCount > 0,
    byRarity,
    perSet,
  };
}

// ---------- Base64URL + CRC-8 紧凑短码（80 张卡 = 16 字节载荷 + 1 字节校验 = 27 字符） ----------

const B64URL_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_";
const B64URL_LUT = (() => {
  const lut = new Int16Array(128).fill(-1);
  for (let i = 0; i < B64URL_ALPHABET.length; i++) {
    lut[B64URL_ALPHABET.charCodeAt(i)] = i;
  }
  return lut;
})();

function bytesToBase64Url(bytes) {
  let out = "";
  const len = bytes.length;
  for (let i = 0; i < len; i += 3) {
    const b0 = bytes[i];
    const b1 = i + 1 < len ? bytes[i + 1] : 0;
    const b2 = i + 2 < len ? bytes[i + 2] : 0;
    const n = (b0 << 16) | (b1 << 8) | b2;
    out += B64URL_ALPHABET[(n >>> 18) & 63];
    out += B64URL_ALPHABET[(n >>> 12) & 63];
    if (i + 1 < len) out += B64URL_ALPHABET[(n >>> 6) & 63];
    if (i + 2 < len) out += B64URL_ALPHABET[n & 63];
  }
  return out;
}

function base64UrlToBytes(str) {
  const clean = String(str || "").trim().replace(/=+$/, "");
  if (!clean || clean.length % 4 === 1) return null;
  const outLen = Math.floor((clean.length * 3) / 4);
  const out = new Uint8Array(outLen);
  let oi = 0;
  for (let i = 0; i < clean.length; i += 4) {
    const c0 = clean.charCodeAt(i);
    const c1 = clean.charCodeAt(i + 1);
    const c2 = i + 2 < clean.length ? clean.charCodeAt(i + 2) : -1;
    const c3 = i + 3 < clean.length ? clean.charCodeAt(i + 3) : -1;
    const v0 = c0 < 128 ? B64URL_LUT[c0] : -1;
    const v1 = c1 < 128 ? B64URL_LUT[c1] : -1;
    const v2 = c2 === -1 ? 0 : (c2 < 128 ? B64URL_LUT[c2] : -1);
    const v3 = c3 === -1 ? 0 : (c3 < 128 ? B64URL_LUT[c3] : -1);
    if (v0 < 0 || v1 < 0 || v2 < 0 || v3 < 0) return null;
    const n = (v0 << 18) | (v1 << 12) | (v2 << 6) | v3;
    if (oi < outLen) out[oi++] = (n >>> 16) & 255;
    if (c2 !== -1 && oi < outLen) out[oi++] = (n >>> 8) & 255;
    if (c3 !== -1 && oi < outLen) out[oi++] = n & 255;
  }
  return out;
}

function crc8(bytes, seed = 0) {
  let crc = seed & 0xff;
  for (let i = 0; i < bytes.length; i++) {
    crc ^= bytes[i];
    for (let b = 0; b < 8; b++) {
      crc = (crc & 0x80) ? (((crc << 1) ^ 0x07) & 0xff) : ((crc << 1) & 0xff);
    }
  }
  return crc;
}

export function encodeCardCode(states, bookId = DEFAULT_BOOK_ID) {
  const book = getBook(bookId);
  const st = normalizeStates(states, book);
  const packLen = Math.ceil(st.length / 5);
  const raw = new Uint8Array(packLen + 1);
  for (let i = 0; i < packLen; i++) {
    let val = 0;
    let mul = 1;
    for (let k = 0; k < 5; k++) {
      const idx = i * 5 + k;
      const trit = idx < st.length ? st[idx] : 0;
      val += trit * mul;
      mul *= 3;
    }
    raw[i] = val;
  }
  raw[packLen] = crc8(raw.subarray(0, packLen), book.versionByte);
  return book.codePrefix + bytesToBase64Url(raw);
}

const CODE_EXTRACT_RE = /\bHC(\d+)-([A-Za-z0-9_-]{4,96})\b/;

export function extractSharePayloadFromText(input) {
  const rawText = String(input || "").trim();
  if (!rawText) return null;

  // 1) 若包含换卡链接，先解析 URL hash / query 中的 code 与 name
  let hintName = "";
  let codeStr = "";
  const urlMatch = rawText.match(/https?:\/\/[^\s"'<>]+/i);
  if (urlMatch) {
    try {
      const u = new URL(urlMatch[0]);
      const hashStr = u.hash.startsWith("#") ? u.hash.slice(1) : u.hash;
      const hp = new URLSearchParams(hashStr);
      const qp = u.searchParams;
      codeStr = (hp.get("c") || hp.get("code") || qp.get("c") || qp.get("code") || "").trim();
      hintName = (hp.get("n") || hp.get("name") || qp.get("n") || qp.get("name") || "").trim();
    } catch (_) {}
  }

  // 2) 直接或从文本中正则提取 HC2-...
  if (!codeStr) {
    const m = rawText.match(CODE_EXTRACT_RE);
    if (m) {
      codeStr = `HC${m[1]}-${m[2]}`;
    }
  }

  if (!codeStr) return null;
  const decoded = decodeCardCode(codeStr);
  if (!decoded.ok) return decoded;
  return {
    ...decoded,
    name: hintName.slice(0, 24),
  };
}

export function decodeCardCode(codeInput) {
  const str = String(codeInput || "").trim();
  const m = str.match(CODE_EXTRACT_RE);
  if (!m) {
    return { ok: false, error: "未识别到有效的换卡短码（格式应为 HC2-...）" };
  }
  const verNum = Number(m[1]);
  const book = Object.values(CARD_BOOKS).find((b) => b.versionByte === verNum);
  if (!book) {
    return { ok: false, error: `暂不支持的赛季短码版本：HC${verNum}` };
  }
  const payloadBytes = base64UrlToBytes(m[2]);
  const total = getBookCardCount(book);
  const fullPackLen = Math.ceil(total / 5);
  const bytesPerSet = Math.ceil(book.slotsPerSet / 5);
  if (!payloadBytes || payloadBytes.length < bytesPerSet + 1) {
    return { ok: false, error: "换卡短码长度不完整，请确认已复制整段短码" };
  }
  const packLen = payloadBytes.length - 1;
  // 兼容同赛季后续加新波次：允许旧波次短码（套数整数倍且 <= 当前总套数）无损解码，缺省新套自动补 0
  if (packLen > fullPackLen || packLen % bytesPerSet !== 0) {
    return { ok: false, error: "换卡短码长度不完整，请确认已复制整段短码" };
  }
  const expectedCrc = crc8(payloadBytes.subarray(0, packLen), book.versionByte);
  if (payloadBytes[packLen] !== expectedCrc) {
    return { ok: false, error: "换卡短码校验未通过，可能漏字或粘贴有误" };
  }
  const codedSets = Math.min(book.sets.length, Math.floor(packLen / bytesPerSet));
  const codedCards = codedSets * book.slotsPerSet;
  const states = new Array(total).fill(0);
  for (let i = 0; i < packLen; i++) {
    let val = payloadBytes[i];
    if (val >= 243) {
      return { ok: false, error: "换卡短码内容已损坏" };
    }
    for (let k = 0; k < 5; k++) {
      const idx = i * 5 + k;
      const trit = val % 3;
      val = Math.floor(val / 3);
      if (idx < codedCards) {
        states[idx] = trit;
      }
    }
  }
  const coveredSets = book.sets.map((_, idx) => idx < codedSets);
  return {
    ok: true,
    bookId: book.id,
    code: `${book.codePrefix}${m[2]}`,
    states,
    coveredSets,
  };
}

export const PUBLIC_CARD_SWAP_URL = "https://ejuneg.github.io/HoopCoach/card-swap.html";

export function buildShareLink(states, opts = {}) {
  const bookId = opts.bookId || DEFAULT_BOOK_ID;
  const baseUrl = opts.baseUrl || PUBLIC_CARD_SWAP_URL;
  const code = encodeCardCode(states, bookId);
  const params = new URLSearchParams();
  params.set("c", code);
  const name = String(opts.name || "").trim().slice(0, 20);
  if (name) params.set("n", name);
  return `${baseUrl}#${params.toString()}`;
}

export function parseShareHash(hashString) {
  const clean = String(hashString || "").replace(/^#/, "").trim();
  if (!clean) return null;
  const params = new URLSearchParams(clean);
  const code = (params.get("c") || params.get("code") || "").trim();
  if (!code) return null;
  const decoded = decodeCardCode(code);
  if (!decoded.ok) return decoded;
  return {
    ...decoded,
    name: (params.get("n") || params.get("name") || "").trim().slice(0, 24),
  };
}

// ---------- 同稀有度优先双向撮合引擎 ----------

function _countSetMissing(states, setIdx, slotsPerSet) {
  const base = setIdx * slotsPerSet;
  let miss = 0;
  for (let k = 0; k < slotsPerSet; k++) {
    if (states[base + k] === CARD_STATE.MISSING) miss += 1;
  }
  return miss;
}

function _buildCardItem(book, setObj, slot, receiverMissingInSet) {
  const rarity = getSlotRarity(slot);
  return {
    id: `${setObj.name}-${slot}`,
    index: setObj.idx * book.slotsPerSet + (slot - 1),
    setIdx: setObj.idx,
    setName: setObj.name,
    charId: setObj.charId,
    head: setObj.head,
    siteHead: setObj.siteHead,
    slot,
    label: `${setObj.name}${slot}`,
    rarity,
    rarityRank: RARITY_META[rarity].rank,
    missingInSet: receiverMissingInSet,
    setOwned: book.slotsPerSet - receiverMissingInSet,
    completesSet: receiverMissingInSet === 1,
  };
}

function _compareTradeCards(a, b) {
  // 1. 拿到就能凑齐一整套的最高优先
  if (a.completesSet !== b.completesSet) return a.completesSet ? -1 : 1;
  // 2. 越接近凑齐整套越靠前
  if (a.missingInSet !== b.missingInSet) return a.missingInSet - b.missingInSet;
  // 3. 高稀有度优先
  if (a.rarityRank !== b.rarityRank) return b.rarityRank - a.rarityRank;
  // 4. 高卡位号优先（如 10 排在 9 前）
  if (a.slot !== b.slot) return b.slot - a.slot;
  return a.setIdx - b.setIdx;
}

export function computeSwapPlan(myStatesRaw, friendStatesRaw, bookId = DEFAULT_BOOK_ID) {
  const book = getBook(bookId);
  const my = normalizeStates(myStatesRaw, book);
  const fr = normalizeStates(friendStatesRaw, book);

  const want = [];
  const give = [];

  for (const s of book.sets) {
    const myMiss = _countSetMissing(my, s.idx, book.slotsPerSet);
    const frMiss = _countSetMissing(fr, s.idx, book.slotsPerSet);
    const base = s.idx * book.slotsPerSet;
    for (let k = 0; k < book.slotsPerSet; k++) {
      const slot = k + 1;
      const mv = my[base + k];
      const fv = fr[base + k];
      // 只能送“多”(2)，不能送“有”(1)
      if (fv === CARD_STATE.EXTRA && mv === CARD_STATE.MISSING) {
        want.push(_buildCardItem(book, s, slot, myMiss));
      } else if (mv === CARD_STATE.EXTRA && fv === CARD_STATE.MISSING) {
        give.push(_buildCardItem(book, s, slot, frMiss));
      }
    }
  }

  const tiers = {};
  const suggestedWantIds = new Set();
  const suggestedGiveIds = new Set();
  let totalPaired = 0;

  for (const rKey of RARITY_ORDER) {
    const tWant = want.filter((c) => c.rarity === rKey).toSorted(_compareTradeCards);
    const tGive = give.filter((c) => c.rarity === rKey).toSorted(_compareTradeCards);
    const pairedCount = Math.min(tWant.length, tGive.length);
    totalPaired += pairedCount;
    for (let i = 0; i < pairedCount; i++) {
      suggestedWantIds.add(tWant[i].id);
      suggestedGiveIds.add(tGive[i].id);
    }
    tiers[rKey] = {
      key: rKey,
      meta: RARITY_META[rKey],
      want: tWant,
      give: tGive,
      pairedCount,
      surplusWantCount: Math.max(0, tWant.length - pairedCount),
      surplusGiveCount: Math.max(0, tGive.length - pairedCount),
    };
  }

  const wantSorted = want.toSorted(_compareTradeCards);
  const giveSorted = give.toSorted(_compareTradeCards);

  return {
    bookId: book.id,
    tiers,
    want: wantSorted,
    give: giveSorted,
    totalWant: wantSorted.length,
    totalGive: giveSorted.length,
    totalPaired,
    totalUnpairedWant: wantSorted.length - totalPaired,
    totalUnpairedGive: giveSorted.length - totalPaired,
    suggestedWantIds: [...suggestedWantIds],
    suggestedGiveIds: [...suggestedGiveIds],
    hasAnyMatch: wantSorted.length > 0 || giveSorted.length > 0,
  };
}

export function rankFriendsForMyNeeds(myStates, friends, bookId = DEFAULT_BOOK_ID) {
  const list = Array.isArray(friends) ? friends : [];
  return list
    .map((friend) => {
      const plan = computeSwapPlan(myStates, friend.states, bookId);
      const summary = summarizeStates(friend.states, friend.coveredSets, getBook(bookId));
      // 排序权重：同档彩换彩 > 同档金换金 > 同档银换银 > 对方手里有我缺的彩/金/银
      const score =
        plan.tiers.prism.pairedCount * 1000
        + plan.tiers.gold.pairedCount * 220
        + plan.tiers.silver.pairedCount * 60
        + plan.tiers.prism.want.length * 45
        + plan.tiers.gold.want.length * 14
        + plan.tiers.silver.want.length * 4
        + plan.totalGive * 2;
      return { friend, plan, summary, score };
    })
    .toSorted((a, b) => b.score - a.score);
}

// ---------- 换完一键销账 ----------

export function applyCompletedTrade(myStatesRaw, friendStatesRaw, opts = {}) {
  const book = getBook(opts.bookId || DEFAULT_BOOK_ID);
  const myNext = normalizeStates(myStatesRaw, book);
  const frNext = friendStatesRaw ? normalizeStates(friendStatesRaw, book) : null;
  const receivedIds = new Set(opts.receivedIds || []);
  const sentIds = new Set(opts.sentIds || []);
  const keepExtraIds = new Set(opts.keepExtraIds || []);

  const indexById = new Map();
  for (const s of book.sets) {
    for (let slot = 1; slot <= book.slotsPerSet; slot++) {
      indexById.set(`${s.name}-${slot}`, s.idx * book.slotsPerSet + (slot - 1));
    }
  }

  let receivedApplied = 0;
  for (const cid of receivedIds) {
    const idx = indexById.get(cid);
    if (idx === undefined) continue;
    if (myNext[idx] === CARD_STATE.MISSING) {
      myNext[idx] = CARD_STATE.OWNED;
      receivedApplied += 1;
    }
    if (frNext && frNext[idx] === CARD_STATE.EXTRA) {
      frNext[idx] = CARD_STATE.OWNED;
    }
  }

  let sentApplied = 0;
  for (const cid of sentIds) {
    const idx = indexById.get(cid);
    if (idx === undefined) continue;
    if (myNext[idx] === CARD_STATE.EXTRA && !keepExtraIds.has(cid)) {
      myNext[idx] = CARD_STATE.OWNED;
    }
    if (myStatesRaw && Number(myStatesRaw[idx]) === CARD_STATE.EXTRA) {
      sentApplied += 1;
    }
    if (frNext && frNext[idx] === CARD_STATE.MISSING) {
      frNext[idx] = CARD_STATE.OWNED;
    }
  }

  return {
    myStates: myNext,
    friendStates: frNext,
    receivedApplied,
    sentApplied,
  };
}

// ---------- 一键生成发朋友的干净换卡话术 ----------

function _formatTierLines(cards) {
  const lines = [];
  for (const rKey of RARITY_ORDER) {
    const list = cards.filter((c) => c.rarity === rKey);
    if (!list.length) continue;
    const meta = RARITY_META[rKey];
    const labels = list.map((c) => c.label).join("、");
    lines.push(`  ${meta.icon}${meta.short}：${labels}`);
  }
  return lines;
}

export function formatSwapMessage(plan, opts = {}) {
  if (!plan || !plan.hasAnyMatch) {
    return "刚核对完球星杂志卡集，目前咱们俩没有刚好互补的多余卡，等抽新包再碰～";
  }
  const mode = opts.mode || "selected"; // "selected" | "fair" | "all"
  const friendName = String(opts.friendName || "").trim();
  const selWant = opts.selectedWantIds ? new Set(opts.selectedWantIds) : null;
  const selGive = opts.selectedGiveIds ? new Set(opts.selectedGiveIds) : null;

  let wantList = [];
  let giveList = [];

  if (mode === "selected" && (selWant || selGive)) {
    wantList = plan.want.filter((c) => selWant && selWant.has(c.id));
    giveList = plan.give.filter((c) => selGive && selGive.has(c.id));
  } else if (mode === "fair") {
    const sw = new Set(plan.suggestedWantIds);
    const sg = new Set(plan.suggestedGiveIds);
    wantList = plan.want.filter((c) => sw.has(c.id));
    giveList = plan.give.filter((c) => sg.has(c.id));
  } else {
    wantList = plan.want;
    giveList = plan.give;
  }

  if (!wantList.length && !giveList.length) {
    wantList = plan.want;
    giveList = plan.give;
  }

  const tierSummaryParts = [];
  let allTiersBalanced = true;
  for (const rKey of RARITY_ORDER) {
    const wc = wantList.filter((c) => c.rarity === rKey).length;
    const gc = giveList.filter((c) => c.rarity === rKey).length;
    if (wc !== gc) {
      allTiersBalanced = false;
    } else if (wc > 0) {
      tierSummaryParts.push(`${RARITY_META[rKey].short}${wc}`);
    }
  }

  const headerTag = friendName ? `【球星杂志换卡 · ${friendName}】` : "【球星杂志换卡】";
  const sameBalance = wantList.length > 0 && allTiersBalanced && tierSummaryParts.length > 0;
  const headerSub = sameBalance
    ? `同稀有度互换 ${wantList.length} 对（${tierSummaryParts.join(" · ")}）`
    : `想要 ${wantList.length} 张 / 可给 ${giveList.length} 张`;

  const lines = [`${headerTag}${headerSub}`];

  if (wantList.length) {
    lines.push("▸ 想要你的：");
    lines.push(..._formatTierLines(wantList));
  } else {
    lines.push("▸ 想要你的：暂无需补（可以直接白送你下面这些～）");
  }

  if (giveList.length) {
    lines.push("▸ 我能给你：");
    lines.push(..._formatTierLines(giveList));
  } else {
    lines.push("▸ 我能给你：这批我这边暂无多余，下次出了优先补你！");
  }

  if (opts.shareCode) {
    lines.push(`（我的卡集码：${opts.shareCode}）`);
  }
  return lines.join("\n");
}
