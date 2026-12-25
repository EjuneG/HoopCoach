// 球星杂志「分享我的卡集 / 生成分享图」纯前端 Canvas 视觉识别 & 单张全景图导出模块（零依赖、100% 本地离线）
// 支持：
// 1. 任意分辨率/裁切比例的「分享我的卡集」选卡弹窗与「快来看看我的卡集！」分享预览图（2×5 色块矩阵 +「多」字 + 多形态立绘指纹）
// 2. 自动合并多张重叠或分页截图（如 6 套 + 2 套 / 上半 6 套 + 下半 6 套 → 精准去重拼出完整 8/8）
// 3. 一键渲染 1 张紧凑高清全景卡集 PNG（带角色头像、稀有度色标与 27 字换卡码）

import {
  CARD_STATE,
  DEFAULT_BOOK_ID,
  RARITY_META,
  encodeCardCode,
  getBook,
  getSlotRarity,
  normalizeCoveredSets,
  normalizeStates,
  summarizeStates,
} from "./card_swap_core.js";

// S2 雪原球星杂志 8 套特刊 12×8 RGB 视觉指纹（Base64 编码，单套 288 字节，总计约 3 KB）
const S2_PORTRAIT_FINGERPRINTS_B64 = Object.freeze({
  "岚山": "sOr5n+f9k+P8uef12enx5+/08ff619/mz9/qzuDtzOXysej6r+r6nej+keT9web01+Xu1eHq3+723eTo1uDmwNTmyuPysOj5sOn4nef8keP8weHw0t/o1d3iyNvqyc/X1djZsMbcw93umt/3uOTvpeP0leD3wNzsztvk1NXUwM3ctq2wqJ2eqLnPvtbopdrwvN7kt+Dqq97uudXoxc3Tp5+l09LSxL/Jpp+4xLrAus7ex9zpydnZxt7gsePyq87ku77FuK/B8erg+Ozf6trVyb3BqsHW0dvm4NvS0uHdpeP1qdPpwMTN8NzR+/Hh/PHf7+PYo63AlK/N0Njk8eDS2OHbuNnhpcjgp7bK6NfO89nL9dzP4N/Zf5u/jabI6Ozx",
  "藤松": "ruv9meX7o7rBwWJMu1dBqU06vWlXwGZSuFtHl2piq+Dvruz9rez+mOT7qKOixF5Iv1xFslRAw3JhvFdCulpFoGZaqd3trOz+rez+muH2rpGKv1tEv2JMyoZ3y5CDvFhBsks1pWZam9jqjeP9rez+nN3vr4N4ul5JwW5bvpqTyZ6Vynlkt19NnWFXkMvejeH6rez+pNnotn5wyn5swHJer4h43MG6ypSIvH1woHl0n9/yuOf2rez+rdHbwHdlyYBuxnxp5sS2+ebhyq2kq4B3m3x4ruTz3e7zrez+rsjPxnJdvm9cxol57c/I++jj48i6nnBniG9tsuLx7PP1rez+rsrRynZhtGJPwpeN9ubi9+bj79bQkm5oipCWuOTx9fj5",
  "降旗": "ssrWvH+CrlpaoFRUl09OwWRlznV20IyK1oyL0HZ2vI6TsOb2sszaxHp8wGRkrVZWrlhYyGZm04eF6MTA3KKgx2ZowoSIrOHyttbjwHR2uF1dsltbuGBgyoKC7tbS8drW68rHyHR0wH2ClNTrsOX1q5ScpFBQlEhInlpYr4iI07686dHN59LOxn18unB0ksjer+r6ptzunnZ8olJRqm5spHiL0bu/4c/Ms5WYunt6umpsuMfRsuHwrev8rKq0wGpqzpGP5MrQ9ejn8uXjtYyfsnBww3Jy2MzOwMLIqOn8otTkrHByyYOB993Y/vLs+/Ht58zMxIB+xoSF5uDiyMbKn+b6lOH4pJiit4CA+Obg7trY+Ozn7M/KvHp6vKSq8vP0",
  "远野": "sej4zce64riW68OY8sqY9Myi8tS99M6l8Mia6b+YztnOsOr6rur7vNTU3sCg8s6i88yc9cye+ePQ9NOv8sue7sKY3Myzr+j3rur7qt7swtHI8M6j7cSe78ym+ObX7c627MWg8Mid0sewltzuruv8mub8s9TU8cyi6Miu6tTF9OTY5NLI0baf8tCkzMu2kNnuruv8oun+w9rU9NKpzrOguqKd+O7oz7izpoZ668qh38mrwtjcruv8ruz+0trO8sylx6iVw6Cc+u7o7tzV4si88Mym5NW64Ojoruv8rOj429jG7sii7cyy9NrP/vDq/urk+NjK7MWg7tW28vDuruj4tOHr6drA7Mai6r+g9tfK/vDq/fDq79LC5baU8NO2+fb0",
  "美星": "sOn5nuP4ZIKiYl+CfHiYd3KUZF+CZ2GCaGKEYl1/fZewrun6rur8muP5XXiaXFZ4Zl6CamCEamCBZFt8Ylp9Xld6cICep+T2rur8mN72XnOVjICUfG6MeWyKc2aEb2SCYlp8Uk5wXmiIh9Hsrur8ltfuXGeKpJqnkIKWemuGdGZ8bFxwcmaBZV14WGKEgszorur8nNvwXmqLlIiQpZSUrpqivK2qoJKYemqEgHGGUlt8p9Dgrur8qOb4anyagHJ+vbKn6t3U9ujbwrG0aV97eGyKdH6b1ebsrur8pur9dqC6fnaM7t3S/vTn/fHitaSqalx4bGKEfHyY4+brrur8nOb8cqrHaWWC3dHM/vPm+/Di0sC8bGF6ZFx+hH2Z7Oru",
  "林原": "sOr6nuT4jqaqnpCEo5SIo5SIlIh+hHh0hHZyjpOWqNjlruj4ruv8muL4i5ydj4F4k4R6mIh+mId/fG5ugHBufXR0kqyyqeT0ruv8nOL2jpucjoB4joB4moqDuKiijH54g3RwdGZjgIGBj9Tpruv8nN/yjJSTiHp0jH13qpiT2tDKn5CMdmZmc2ttfnh4jMDOruv8ot/xjJKSlYJ8sJ6a2tDIyL67loiGrpyWjIqMhImOsMTKruv8qub2k6KlmoiEsqel9PDm3djWtq2svaegjoyOnrK61traruv8pun8lL3HmIqGw7y89PHo+/Lo0sC4momFfHl8yNLU8Ozsruv8nOb8j8zenZCM6tnS/PXs/fbs1MjAfm5unpCO7Orl+fj4",
  "澪奈": "sOr6nuf9ktTko2ddoT9FoCkyn0dC58mf4caZ066IxZt+1MGmr+r7nef9isrckUJFmzA4nikymDc41K6QzKWHsn5jv5R5yrGWr+r7nef9hcnfg0ZNpF1e0qag0qmhy6WRyJeBjUA7sIVvwKWNr+r7nef9i9Xto4qK69fN+uvh4tDFzLasy6qThGBQp39quaGJr+r7pen+n+P1y8W30MC58ePaxbm6kIiV1rSkoHdmqIBqwrGjr+r7rez+sej1vruwlo6b3NHS7eLe3M3R6sq7sYl2poBt1MfAr+r7p+r+pOX2t8C7y7288+Tf/evg+eDX3LyrraSbqpSG4dvXr+r7nuj9lOP6qM/WzcfA/Ojf++rf+eXauK2kocHHr6Sa8O3r",
  "龙宫寺": "oNTnXmB6OjZMPjRNV0ljUENdT0JdUUhkUkplST5ZTkxml8XZmsvgWVhyNjJIPTJLWkxlV0hhYE9kVUhhVUhiUkReUUxnjLTKlcHWU1BqMS5FQjdOXU9mZVVqiXSAaVhubVxwZlVpUk5qdKS+kbjOT0plMjBHV0daZlZrhXN9ppKVh3OCloKIiXN7VVFreaa/ja/GSkZfNDRKYk9dblxxhmuBq5Sg3cjFr5WbhGVuU0xkpL3Mh6W7RUFZNTVMSUNXbmB0wq216tbY+uTd2L/KlICKTkVeys3Vf5quQT1UNzdNXGR5cmR6zra1997W++ff8trTiYeRWU9m2NfbepKmREFYOjlQZW+Dcmd7ybKx+ebd/Onh8eDbe4mXa2J17ezu",
});

// 「生成分享图（快来看看我的卡集！）」分页预览里部分角色使用另一套立绘裁切（如澪奈、龙宫寺），作为多形态补充指纹
const S2_PORTRAIT_ALT_FINGERPRINTS_B64 = Object.freeze({
  "澪奈": [
    "tOf3pNzr48yi5Mmd7tvR6te07tmy8t6489+23L6Vw5+CvJN7sen6uOHn4Mee6dGw++zh6dfC79iv69Ot6tOp3sCUr4NntotzsOn6x+Pk3cWf5M+z/Ovj8+PW3Miq69St5smf1rSHrX1gsop1sen6w97e38Sh08Cq/Ozj/Ovh0byu0sCr1cGezqyEs4RjtZB8sOn6vt7i27yc08G05NPJ+ejgvq2pWFVntp+K0LSUp3peyrKnsOn6teLs1sKls6aijIOQ/Ovi08nJkZa21MGz0KOMqXth3dDMsen6qOT2zcy5qpeRgoyt/Ozi++rg6tfT7dPJ1bObrYFn4dbQsen6neT4sr66samn59rX+urh+urh+ePZ4cm8upB4tKug+fj5",
  ],
  "龙宫寺": [
    "s+f2m8reSUZgT0ZfU05nZF56VExoVElkU0hhYFJrUEZdOTRKsej4ibfQQzdVUENdST5YTkJeT0JcWEpjUEJcXU1nQzdQLyo/sOj4ganCSDtXVUZhWEteXlBqWkxhdmRyVkdgXE1lTUBYKiQ7sOj4gaO6STxYZ1dqhHZ+allxe2t4nJGWXE5iXU9mU0dcPDZLsOf3iKe/SDpWiXN4rqCci3iAoJCYn4uMe2ZtY1Rrc2Fvf3uHquDwh6S8RTlUfWRqdl5y6djS4NHNiHWThW2CaFhvd19qvrrArePyhae+Oi9Khnd/xrDC8NzW+eXe69raxLK2aFhvUEhbwcHHsej4jrLITENbd3uI59HN9ePe+OXe9NnPy7W0aFduh5Gh+fn5",
  ],
});

const BOOK_FINGERPRINTS = Object.freeze({
  s2: S2_PORTRAIT_FINGERPRINTS_B64,
});

const BOOK_ALT_FINGERPRINTS = Object.freeze({
  s2: S2_PORTRAIT_ALT_FINGERPRINTS_B64,
});

function _decodeBase64Bytes(b64) {
  const alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
  const clean = String(b64 || "").replace(/[^A-Za-z0-9+/]/g, "");
  const out = new Uint8Array(Math.floor((clean.length * 3) / 4));
  let oi = 0;
  for (let i = 0; i < clean.length; i += 4) {
    const a = alphabet.indexOf(clean[i]);
    const b = alphabet.indexOf(clean[i + 1]);
    const c = i + 2 < clean.length ? alphabet.indexOf(clean[i + 2]) : 0;
    const d = i + 3 < clean.length ? alphabet.indexOf(clean[i + 3]) : 0;
    const n = (a << 18) | (b << 12) | (c << 6) | d;
    if (oi < out.length) out[oi++] = (n >>> 16) & 255;
    if (i + 2 < clean.length && oi < out.length) out[oi++] = (n >>> 8) & 255;
    if (i + 3 < clean.length && oi < out.length) out[oi++] = n & 255;
  }
  return out;
}

const _decodedFpCache = new Map();

function _getBookFingerprints(bookId) {
  if (_decodedFpCache.has(bookId)) return _decodedFpCache.get(bookId);
  const rawMap = BOOK_FINGERPRINTS[bookId] || {};
  const altMap = BOOK_ALT_FINGERPRINTS[bookId] || {};
  const decoded = new Map();
  for (const [name, b64] of Object.entries(rawMap)) {
    const list = Array.isArray(b64) ? b64.map(_decodeBase64Bytes) : [_decodeBase64Bytes(b64)];
    const alts = altMap[name];
    if (Array.isArray(alts)) {
      for (const a of alts) list.push(_decodeBase64Bytes(a));
    } else if (typeof alts === "string" && alts) {
      list.push(_decodeBase64Bytes(alts));
    }
    decoded.set(name, list);
  }
  _decodedFpCache.set(bookId, decoded);
  return decoded;
}

// ---------- 纯像素色块与 2×5 卡块检测（无 DOM 依赖，Node 单测与浏览器共用） ----------

function _isOrangeTile(r, g, b) {
  return r >= 178 && g >= 118 && b <= 170 && (r - b) >= 46 && (g - b) >= 15;
}

function _isGrayTile(r, g, b) {
  const luma = 0.299 * r + 0.587 * g + 0.114 * b;
  const mx = Math.max(r, g, b);
  const mn = Math.min(r, g, b);
  // 兼容标准冷灰与系统夜间护眼偏暖屏，同时与纯白卡片背景(luma > 225)拉开充分安全边距
  return luma >= 122 && luma <= 215 && (mx - mn) <= 46 && (b - r) >= -14 && (r - b) <= 18 && Math.abs(g - r) <= 24;
}

function _bilinearSampleRgb(rgba, w, h, fx, fy) {
  const x0 = Math.max(0, Math.min(w - 1, Math.floor(fx)));
  const y0 = Math.max(0, Math.min(h - 1, Math.floor(fy)));
  const x1 = Math.min(w - 1, x0 + 1);
  const y1 = Math.min(h - 1, y0 + 1);
  const wx = fx - x0;
  const wy = fy - y0;
  const i00 = (y0 * w + x0) * 4;
  const i10 = (y0 * w + x1) * 4;
  const i01 = (y1 * w + x0) * 4;
  const i11 = (y1 * w + x1) * 4;
  const w00 = (1 - wx) * (1 - wy);
  const w10 = wx * (1 - wy);
  const w01 = (1 - wx) * wy;
  const w11 = wx * wy;
  return [
    Math.round(rgba[i00] * w00 + rgba[i10] * w10 + rgba[i01] * w01 + rgba[i11] * w11),
    Math.round(rgba[i00 + 1] * w00 + rgba[i10 + 1] * w10 + rgba[i01 + 1] * w01 + rgba[i11 + 1] * w11),
    Math.round(rgba[i00 + 2] * w00 + rgba[i10 + 2] * w10 + rgba[i01 + 2] * w01 + rgba[i11 + 2] * w11),
  ];
}

function _extractPortraitVec(rgba, w, h, px0, py0, px1, py1, cols = 12, rows = 8) {
  const out = new Uint8Array(cols * rows * 3);
  const cropW = Math.max(1, px1 - px0);
  const cropH = Math.max(1, py1 - py0);
  let oi = 0;
  for (let ry = 0; ry < rows; ry++) {
    const sy0 = Math.max(0, Math.floor(py0 + (ry / rows) * cropH));
    const sy1 = Math.min(h, Math.max(sy0 + 1, Math.floor(py0 + ((ry + 1) / rows) * cropH)));
    const stepY = Math.max(1, Math.floor((sy1 - sy0) / 6));
    for (let rx = 0; rx < cols; rx++) {
      const sx0 = Math.max(0, Math.floor(px0 + (rx / cols) * cropW));
      const sx1 = Math.min(w, Math.max(sx0 + 1, Math.floor(px0 + ((rx + 1) / cols) * cropW)));
      const stepX = Math.max(1, Math.floor((sx1 - sx0) / 6));
      let sr = 0;
      let sg = 0;
      let sb = 0;
      let cnt = 0;
      for (let yy = sy0; yy < sy1; yy += stepY) {
        const rowBase = yy * w;
        for (let xx = sx0; xx < sx1; xx += stepX) {
          const pi = (rowBase + xx) * 4;
          sr += rgba[pi];
          sg += rgba[pi + 1];
          sb += rgba[pi + 2];
          cnt++;
        }
      }
      if (cnt > 0) {
        out[oi++] = Math.round(sr / cnt);
        out[oi++] = Math.round(sg / cnt);
        out[oi++] = Math.round(sb / cnt);
      } else {
        const [r, g, b] = _bilinearSampleRgb(rgba, w, h, sx0, sy0);
        out[oi++] = r;
        out[oi++] = g;
        out[oi++] = b;
      }
    }
  }
  return out;
}

function _ncc(a, b) {
  const len = a.length;
  let ma = 0;
  let mb = 0;
  for (let i = 0; i < len; i++) {
    ma += a[i];
    mb += b[i];
  }
  ma /= len;
  mb /= len;
  let num = 0;
  let da = 0;
  let db = 0;
  for (let i = 0; i < len; i++) {
    const xa = a[i] - ma;
    const xb = b[i] - mb;
    num += xa * xb;
    da += xa * xa;
    db += xb * xb;
  }
  return num / (Math.sqrt(da * db) + 1e-9);
}

function _chromaFeature(vec) {
  const out = new Float32Array((vec.length / 3) * 2);
  let oi = 0;
  for (let i = 0; i < vec.length; i += 3) {
    out[oi++] = vec[i] - vec[i + 1];
    out[oi++] = vec[i + 1] - vec[i + 2];
  }
  return out;
}

function _portraitSimilarity(v1, v2) {
  return 0.55 * _ncc(v1, v2) + 0.45 * _ncc(_chromaFeature(v1), _chromaFeature(v2));
}

function _bestPortraitSimilarity(vec, refList) {
  if (!refList || !refList.length) return -1;
  let best = -Infinity;
  for (let i = 0; i < refList.length; i++) {
    const sc = _portraitSimilarity(vec, refList[i]);
    if (sc > best) best = sc;
  }
  return best;
}

// 原始立绘相似度接受门槛：宁可显式报「未认出」也绝不把陌生裁切/皮肤误判去覆盖另一位角色
const MIN_PORTRAIT_CONFIDENCE = 0.78;

function _median(nums) {
  const s = nums.toSorted((a, b) => a - b);
  return s[Math.floor(s.length / 2)];
}

function _assignSetsOptimally(cards, book, fpMap) {
  const setCount = book.sets.length;
  const n = cards.length;
  if (!n || !fpMap.size) {
    return cards.map(() => ({ setIdx: -1, setName: "", score: 0 }));
  }

  // 构建 n × setCount 相似度矩阵，并在检测到标准双列布局时附加极轻的列奇偶先验（+0.025）
  const hasTwoCols = n >= 2 && (() => {
    const xs = cards.map((c) => c.gx0);
    return (Math.max(...xs) - Math.min(...xs)) > (cards[0].gx1 - cards[0].gx0) * 1.3;
  })();
  const midX = hasTwoCols
    ? (Math.min(...cards.map((c) => c.gx0)) + Math.max(...cards.map((c) => c.gx0))) * 0.5
    : 0;

  const rawScores = cards.map((c) =>
    book.sets.map((s) => _bestPortraitSimilarity(c.vec, fpMap.get(s.name)))
  );

  const scores = cards.map((c, ci) => {
    const colParity = hasTwoCols ? (c.gx0 < midX ? 0 : 1) : -1;
    return book.sets.map((s, si) => {
      let sc = rawScores[ci][si];
      if (sc < 0) return -1;
      if (colParity !== -1 && (s.idx % 2) === colParity) {
        sc += 0.035;
      }
      return sc;
    });
  });

  // 单张截图内通常 2~8 张卡片：<= 10 张走无重分配精确全局最优（< 0.2 ms），超大拼接图走贪心匹配兜底
  const used = new Array(setCount).fill(false);
  let bestAssign = new Array(n).fill(-1);

  if (n > 10) {
    const pairs = [];
    for (let ci = 0; ci < n; ci++) {
      for (let si = 0; si < setCount; si++) {
        pairs.push({ ci, si, sc: scores[ci][si] });
      }
    }
    pairs.sort((a, b) => b.sc - a.sc);
    const assignedCard = new Array(n).fill(false);
    for (const p of pairs) {
      if (assignedCard[p.ci] || used[p.si]) continue;
      assignedCard[p.ci] = true;
      used[p.si] = true;
      bestAssign[p.ci] = p.si;
    }
  } else {
    let bestSum = -Infinity;
    const curAssign = new Array(n).fill(-1);
    const topCands = scores.map((row) =>
      row
        .map((sc, idx) => ({ idx, sc }))
        .toSorted((a, b) => b.sc - a.sc)
        .slice(0, Math.min(4, setCount))
    );

    function dfs(ci, acc) {
      if (ci === n) {
        if (acc > bestSum) {
          bestSum = acc;
          bestAssign = curAssign.slice();
        }
        return;
      }
      let optimistic = acc;
      for (let k = ci; k < n; k++) {
        optimistic += topCands[k][0].sc;
      }
      if (optimistic <= bestSum) return;

      let triedAny = false;
      for (const cand of topCands[ci]) {
        if (used[cand.idx]) continue;
        triedAny = true;
        used[cand.idx] = true;
        curAssign[ci] = cand.idx;
        dfs(ci + 1, acc + cand.sc);
        used[cand.idx] = false;
      }
      if (!triedAny) {
        curAssign[ci] = -1;
        dfs(ci + 1, acc - 1);
      }
    }

    dfs(0, 0);
  }

  return bestAssign.map((sIdx, ci) => {
    if (sIdx < 0) return { setIdx: -1, setName: "", score: 0 };
    const rawScore = rawScores[ci][sIdx];
    if (rawScore < MIN_PORTRAIT_CONFIDENCE) {
      return { setIdx: -1, setName: "", score: rawScore };
    }
    return { setIdx: sIdx, setName: book.sets[sIdx].name, score: rawScore };
  });
}

export function recognizeCardGridFromRgba(rgba, width, height, bookId = DEFAULT_BOOK_ID) {
  const book = getBook(bookId);
  if (!rgba || width < 80 || height < 40) {
    return { ok: false, cards: [], error: "图片尺寸过小，无法识别卡集格子" };
  }

  // 1) 缩放到宽 <= 640px 跑连通域检测
  const scale = Math.min(1, 640 / width);
  const sw = Math.max(1, Math.round(width * scale));
  const sh = Math.max(1, Math.round(height * scale));
  const mask = new Uint8Array(sw * sh);

  for (let y = 0; y < sh; y++) {
    const sy = Math.min(height - 1, Math.floor((y + 0.5) / scale));
    const rowOff = y * sw;
    for (let x = 0; x < sw; x++) {
      const sx = Math.min(width - 1, Math.floor((x + 0.5) / scale));
      const pi = (sy * width + sx) * 4;
      const r = rgba[pi];
      const g = rgba[pi + 1];
      const b = rgba[pi + 2];
      if (_isOrangeTile(r, g, b)) {
        mask[rowOff + x] = 1;
      } else if (_isGrayTile(r, g, b)) {
        mask[rowOff + x] = 2;
      }
    }
  }

  // 2) 4-连通域找圆角方块候选，自动过滤右上角黄色三角形勾选角标
  const vis = new Uint8Array(sw * sh);
  const queueX = new Int32Array(sw * sh);
  const queueY = new Int32Array(sw * sh);
  const rawTiles = [];

  for (let y = 0; y < sh; y++) {
    for (let x = 0; x < sw; x++) {
      const idx = y * sw + x;
      const t = mask[idx];
      if (!t || vis[idx]) continue;

      let head = 0;
      let tail = 0;
      queueX[tail] = x;
      queueY[tail] = y;
      tail++;
      vis[idx] = 1;

      let x0 = x;
      let x1 = x;
      let y0 = y;
      let y1 = y;
      while (head < tail) {
        const cx = queueX[head];
        const cy = queueY[head];
        head++;
        if (cx < x0) x0 = cx;
        if (cx > x1) x1 = cx;
        if (cy < y0) y0 = cy;
        if (cy > y1) y1 = cy;
        if (cx + 1 < sw) {
          const ni = cy * sw + (cx + 1);
          if (!vis[ni] && mask[ni] === t) { vis[ni] = 1; queueX[tail] = cx + 1; queueY[tail] = cy; tail++; }
        }
        if (cx - 1 >= 0) {
          const ni = cy * sw + (cx - 1);
          if (!vis[ni] && mask[ni] === t) { vis[ni] = 1; queueX[tail] = cx - 1; queueY[tail] = cy; tail++; }
        }
        if (cy + 1 < sh) {
          const ni = (cy + 1) * sw + cx;
          if (!vis[ni] && mask[ni] === t) { vis[ni] = 1; queueX[tail] = cx; queueY[tail] = cy + 1; tail++; }
        }
        if (cy - 1 >= 0) {
          const ni = (cy - 1) * sw + cx;
          if (!vis[ni] && mask[ni] === t) { vis[ni] = 1; queueX[tail] = cx; queueY[tail] = cy - 1; tail++; }
        }
      }

      const bw = x1 - x0 + 1;
      const bh = y1 - y0 + 1;
      if (bw < 7 || bh < 7 || bw > sw * 0.19) continue;
      const aspect = bw / bh;
      const fill = tail / (bw * bh);
      if (aspect < 0.58 || aspect > 1.42 || fill < 0.56) continue;

      // 剔除右上角三角形勾选标：左下象限几乎为空
      const mx = x0 + bw * 0.5;
      const my = y0 + bh * 0.5;
      let blCount = 0;
      for (let k = 0; k < tail; k++) {
        if (queueX[k] < mx && queueY[k] >= my) blCount++;
      }
      if (blCount / Math.max(1, bw * bh * 0.25) < 0.35) continue;

      rawTiles.push({
        t,
        x0: x0 / scale,
        y0: y0 / scale,
        x1: (x1 + 1) / scale,
        y1: (y1 + 1) / scale,
        cx: (x0 + x1 + 1) / (2 * scale),
        cy: (y0 + y1 + 1) / (2 * scale),
        w: bw / scale,
        h: bh / scale,
      });
    }
  }

  if (rawTiles.length < 10) {
    return { ok: false, cards: [], error: "未在图中检测到球星杂志 2×5 卡集格子，请截取「分享我的卡集」界面" };
  }

  const medW = _median(rawTiles.map((t) => t.w));
  const medH = _median(rawTiles.map((t) => t.h));
  const tiles = rawTiles
    .filter((t) => t.w >= 0.65 * medW && t.w <= 1.42 * medW && t.h >= 0.65 * medH && t.h <= 1.42 * medH)
    .toSorted((a, b) => a.cy - b.cy);

  // 3) 按水平行聚类，每行切出等间距 5 格窗口
  const yBands = [];
  for (const t of tiles) {
    let placed = false;
    for (const band of yBands) {
      if (Math.abs(t.cy - band.cy) < 0.45 * medH) {
        band.items.push(t);
        band.cy = band.items.reduce((acc, z) => acc + z.cy, 0) / band.items.length;
        placed = true;
        break;
      }
    }
    if (!placed) yBands.push({ cy: t.cy, items: [t] });
  }

  function pickBest5(run) {
    let best = run.slice(0, 5);
    let bestSpread = Infinity;
    for (let k = 0; k <= run.length - 5; k++) {
      const sub = run.slice(k, k + 5);
      let minDx = Infinity;
      let maxDx = -Infinity;
      for (let m = 0; m < 4; m++) {
        const dx = sub[m + 1].cx - sub[m].cx;
        if (dx < minDx) minDx = dx;
        if (dx > maxDx) maxDx = dx;
      }
      const spread = maxDx - minDx;
      if (spread < bestSpread) {
        bestSpread = spread;
        best = sub;
      }
    }
    return best;
  }

  const rows5 = [];
  for (const band of yBands) {
    const items = band.items.toSorted((a, b) => a.cx - b.cx);
    let run = [items[0]];
    for (let i = 1; i < items.length; i++) {
      if (items[i].cx - run[run.length - 1].cx <= 1.85 * medW) {
        run.push(items[i]);
      } else {
        if (run.length >= 5) rows5.push(pickBest5(run));
        run = [items[i]];
      }
    }
    if (run.length >= 5) rows5.push(pickBest5(run));
  }

  // 4) 相邻上下两行配对为完整 2×5 卡块
  rows5.sort((a, b) => {
    const ya = a.reduce((s, t) => s + t.cy, 0) / 5;
    const yb = b.reduce((s, t) => s + t.cy, 0) / 5;
    return ya - yb;
  });

  const candPairs = [];
  for (let i = 0; i < rows5.length; i++) {
    const cyI = rows5[i].reduce((s, t) => s + t.cy, 0) / 5;
    const cxI = rows5[i].reduce((s, t) => s + t.cx, 0) / 5;
    for (let j = i + 1; j < rows5.length; j++) {
      const cyJ = rows5[j].reduce((s, t) => s + t.cy, 0) / 5;
      const cxJ = rows5[j].reduce((s, t) => s + t.cx, 0) / 5;
      const dy = cyJ - cyI;
      const dx = Math.abs(cxJ - cxI);
      if (dx < 0.55 * medW && dy >= 0.90 * medH && dy <= 1.68 * medH) {
        candPairs.push({ dy, i, j });
      }
    }
  }
  candPairs.sort((a, b) => a.dy - b.dy);

  const usedRows = new Array(rows5.length).fill(false);
  const pairs = [];
  for (const p of candPairs) {
    if (!usedRows[p.i] && !usedRows[p.j]) {
      usedRows[p.i] = true;
      usedRows[p.j] = true;
      pairs.push([...rows5[p.i], ...rows5[p.j]]);
    }
  }

  if (!pairs.length) {
    return { ok: false, cards: [], error: "检测到零散色块，但未能拼出完整的 2×5 卡集行，请截完整卡片再试" };
  }

  // 5) 在原图分辨率上精准判定 10 格状态（缺/有/多），并裁出立绘特征向量
  const detected = pairs.map((ordered) => {
    let gx0 = Infinity;
    let gy0 = Infinity;
    let gx1 = -Infinity;
    let gy1 = -Infinity;
    for (const t of ordered) {
      if (t.x0 < gx0) gx0 = t.x0;
      if (t.y0 < gy0) gy0 = t.y0;
      if (t.x1 > gx1) gx1 = t.x1;
      if (t.y1 > gy1) gy1 = t.y1;
    }

    const states = ordered.map((t) => {
      const ix0 = Math.max(0, Math.floor(t.x0 + t.w * 0.15));
      const ix1 = Math.min(width, Math.ceil(t.x1 - t.w * 0.15));
      const iy0 = Math.max(0, Math.floor(t.y0 + t.h * 0.15));
      const iy1 = Math.min(height, Math.ceil(t.y1 - t.h * 0.15));
      let orangeC = 0;
      let grayC = 0;
      let darkC = 0;
      let totalC = 0;
      for (let yy = iy0; yy < iy1; yy++) {
        const rowBase = yy * width;
        for (let xx = ix0; xx < ix1; xx++) {
          const pi = (rowBase + xx) * 4;
          const r = rgba[pi];
          const g = rgba[pi + 1];
          const b = rgba[pi + 2];
          totalC++;
          const luma = 0.299 * r + 0.587 * g + 0.114 * b;
          if (luma < 130) {
            darkC++;
          } else if (_isOrangeTile(r, g, b)) {
            orangeC++;
          } else if (_isGrayTile(r, g, b)) {
            grayC++;
          }
        }
      }
      const dr = darkC / Math.max(1, totalC);
      if (grayC > orangeC + darkC) return CARD_STATE.MISSING;
      return dr >= 0.055 ? CARD_STATE.EXTRA : CARD_STATE.OWNED;
    });

    const gridW = gx1 - gx0;
    const gridH = gy1 - gy0;
    const px0 = Math.max(0, Math.floor(gx0 - 1.05 * gridW));
    const px1 = Math.max(px0 + 1, Math.floor(gx0 - 0.18 * gridW));
    const py0 = Math.max(0, Math.floor(gy0 - 0.08 * gridH));
    const py1 = Math.min(height, Math.ceil(gy1 + 0.08 * gridH));
    const pTopH = Math.max(1, Math.floor((py1 - py0) * 0.72));
    const vec = _extractPortraitVec(rgba, width, height, px0, py0, px1, py0 + pTopH, 12, 8);

    return { gx0, gy0, gx1, gy1, states, vec, pbox: [px0, py0, px1, py1] };
  });

  detected.sort((a, b) => {
    const rowDiff = Math.round((a.gy0 - b.gy0) / Math.max(30, medH * 1.2));
    return rowDiff !== 0 ? rowDiff : a.gx0 - b.gx0;
  });

  const fpMap = _getBookFingerprints(book.id);
  const assigned = _assignSetsOptimally(detected, book, fpMap);

  const cards = detected.map((d, i) => ({
    setIdx: assigned[i].setIdx,
    setName: assigned[i].setName,
    confidence: Number(assigned[i].score.toFixed(4)),
    states: d.states,
    pbox: d.pbox,
  }));

  return {
    ok: cards.some((c) => c.setIdx >= 0),
    cards,
    unmatchedCount: cards.filter((c) => c.setIdx < 0).length,
  };
}

// ---------- 浏览器图片加载 + 多图自动去重合并 ----------

function _loadImageBitmapOrElement(source) {
  return new Promise((resolve, reject) => {
    if (typeof HTMLImageElement !== "undefined" && source instanceof HTMLImageElement) {
      if (source.complete && source.naturalWidth > 0) {
        resolve({ img: source, revoke: null });
        return;
      }
      source.onload = () => resolve({ img: source, revoke: null });
      source.onerror = () => reject(new Error("图片加载失败"));
      return;
    }
    const url = source instanceof Blob ? URL.createObjectURL(source) : String(source || "");
    const revoke = source instanceof Blob ? () => URL.revokeObjectURL(url) : null;
    const img = new Image();
    img.crossOrigin = "anonymous";
    img.onload = () => resolve({ img, revoke });
    img.onerror = () => {
      if (revoke) revoke();
      reject(new Error("图片解码失败，请确认粘贴或上传的是有效截图"));
    };
    img.src = url;
  });
}

export async function recognizeStarCardImages(sources, opts = {}) {
  const book = getBook(opts.bookId || DEFAULT_BOOK_ID);
  const baseStates = normalizeStates(opts.baseStates, book);
  const baseCovered = normalizeCoveredSets(opts.baseCoveredSets, baseStates, book);
  const list = Array.isArray(sources) ? sources : [sources];

  const bestBySet = new Map();
  let totalRawCards = 0;
  let unmatchedCount = 0;
  let overlapCount = 0;
  let failedImages = 0;
  const errors = [];

  for (const src of list) {
    if (!src) continue;
    let loaded = null;
    try {
      loaded = await _loadImageBitmapOrElement(src);
      const img = loaded.img;
      const w = img.naturalWidth || img.width;
      const h = img.naturalHeight || img.height;
      const canvas = document.createElement("canvas");
      canvas.width = w;
      canvas.height = h;
      const ctx = canvas.getContext("2d", { willReadFrequently: true });
      ctx.drawImage(img, 0, 0, w, h);
      const imageData = ctx.getImageData(0, 0, w, h);
      const res = recognizeCardGridFromRgba(imageData.data, w, h, book.id);
      if (!res.ok) {
        failedImages++;
        unmatchedCount += Number(res.unmatchedCount) || 0;
        if (res.error) errors.push(res.error);
        continue;
      }
      unmatchedCount += Number(res.unmatchedCount) || 0;
      for (const card of res.cards) {
        if (card.setIdx < 0) continue;
        totalRawCards++;
        const prev = bestBySet.get(card.setIdx);
        if (prev) {
          overlapCount++;
          if (card.confidence >= prev.confidence) {
            bestBySet.set(card.setIdx, card);
          }
        } else {
          bestBySet.set(card.setIdx, card);
        }
      }
    } catch (err) {
      failedImages++;
      errors.push(err && err.message ? err.message : "图片处理异常");
    } finally {
      if (loaded && loaded.revoke) loaded.revoke();
    }
  }

  if (!bestBySet.size) {
    return {
      ok: false,
      states: baseStates,
      coveredSets: baseCovered,
      recognizedSetIndices: [],
      recognizedSetNames: [],
      overlapCount: 0,
      unmatchedCount,
      failedImages,
      error: errors[0] || "未能从截图中识别出卡集 2×5 格子，请截取游戏内「分享我的卡集」或「生成分享图」界面",
    };
  }

  const nextStates = baseStates.slice();
  const nextCovered = baseCovered.slice();
  const recognizedSetIndices = [...bestBySet.keys()].toSorted((a, b) => a - b);

  for (const sIdx of recognizedSetIndices) {
    const card = bestBySet.get(sIdx);
    const base = sIdx * book.slotsPerSet;
    for (let k = 0; k < book.slotsPerSet; k++) {
      nextStates[base + k] = card.states[k];
    }
    nextCovered[sIdx] = true;
  }

  return {
    ok: true,
    states: nextStates,
    coveredSets: nextCovered,
    recognizedSetIndices,
    recognizedSetNames: recognizedSetIndices.map((idx) => book.sets[idx].name),
    overlapCount,
    unmatchedCount,
    totalRawCards,
    failedImages,
    summary: summarizeStates(nextStates, nextCovered, book),
  };
}

// ---------- 一键生成 1 张紧凑高清全景卡集 PNG（彻底替代截 2+ 张图！） ----------

function _roundRect(ctx, x, y, w, h, r) {
  const rr = Math.min(r, w / 2, h / 2);
  ctx.beginPath();
  ctx.moveTo(x + rr, y);
  ctx.arcTo(x + w, y, x + w, y + h, rr);
  ctx.arcTo(x + w, y + h, x, y + h, rr);
  ctx.arcTo(x, y + h, x, y, rr);
  ctx.arcTo(x, y, x + w, y, rr);
  ctx.closePath();
}

async function _tryLoadAvatar(url) {
  if (!url) return null;
  try {
    const loaded = await _loadImageBitmapOrElement(url);
    return loaded.img;
  } catch (_) {
    return null;
  }
}

export async function renderCompactCardSheetBlob(statesRaw, opts = {}) {
  const book = getBook(opts.bookId || DEFAULT_BOOK_ID);
  const states = normalizeStates(statesRaw, book);
  const covered = normalizeCoveredSets(opts.coveredSets, states, book);
  const summary = summarizeStates(states, covered, book);
  const ownerName = String(opts.ownerName || "我的卡集").trim();
  const code = encodeCardCode(states, book.id);
  const resolveAvatarUrl = typeof opts.resolveAvatarUrl === "function" ? opts.resolveAvatarUrl : () => "";

  const avatars = await Promise.all(book.sets.map((s) => _tryLoadAvatar(resolveAvatarUrl(s))));

  const setCount = book.sets.length;
  const cols = setCount > 12 ? 3 : 2;
  const rows = Math.max(1, Math.ceil(setCount / cols));
  const cardW = 486;
  const cardH = 122;
  const gapX = 20;
  const gapY = 14;
  const startX = 24;
  const startY = 106;
  const W = startX * 2 + cols * cardW + (cols - 1) * gapX;
  const H = startY + rows * cardH + (rows - 1) * gapY + 48;
  const canvas = document.createElement("canvas");
  canvas.width = W;
  canvas.height = H;
  const ctx = canvas.getContext("2d");

  // 清爽球馆冷灰蓝画布
  ctx.fillStyle = "#e9eef5";
  ctx.fillRect(0, 0, W, H);

  // 顶栏标题卡片
  _roundRect(ctx, 24, 20, W - 48, 70, 14);
  ctx.fillStyle = "#fafcff";
  ctx.fill();
  ctx.strokeStyle = "#cfd8e6";
  ctx.lineWidth = 1.5;
  ctx.stroke();

  ctx.fillStyle = "#142038";
  ctx.font = "800 22px system-ui, -apple-system, 'PingFang SC', 'Microsoft YaHei', sans-serif";
  ctx.fillText(`${ownerName} · ${book.title}`, 44, 52);

  ctx.fillStyle = "#52637d";
  ctx.font = "600 13.5px system-ui, -apple-system, 'PingFang SC', 'Microsoft YaHei', sans-serif";
  ctx.fillText(
    `已集 ${summary.owned}/${summary.total}  ·  缺 ${summary.missing}（彩${summary.byRarity.prism.missing} 金${summary.byRarity.gold.missing} 银${summary.byRarity.silver.missing}）  ·  多余可送 ${summary.extra}（彩${summary.byRarity.prism.extra} 金${summary.byRarity.gold.extra} 银${summary.byRarity.silver.extra}）`,
    44,
    76
  );

  // 图例
  const legendX = W - 266;
  const legendItems = [
    { label: "缺", fill: "#b2bccb", text: "" },
    { label: "有(不送)", fill: "#ffd07a", text: "" },
    { label: "多(可送)", fill: "#ffb84d", text: "多" },
  ];
  let lx = legendX;
  for (const lg of legendItems) {
    _roundRect(ctx, lx, 42, 20, 22, 4);
    ctx.fillStyle = lg.fill;
    ctx.fill();
    if (lg.text) {
      ctx.fillStyle = "#1b2436";
      ctx.font = "800 12px system-ui, sans-serif";
      ctx.textAlign = "center";
      ctx.fillText(lg.text, lx + 10, 57);
      ctx.textAlign = "left";
    }
    ctx.fillStyle = "#41526d";
    ctx.font = "700 12.5px system-ui, sans-serif";
    ctx.fillText(lg.label, lx + 25, 58);
    lx += lg.label.length > 2 ? 92 : 52;
  }

  // 动态多套特刊网格（随赛季新增波次自动扩行/扩列，不裁切）
  const rarityBarColor = {
    silver: "#8ea0b8",
    gold: "#e09d23",
    prism: "#c654d8",
  };

  for (let i = 0; i < book.sets.length; i++) {
    const s = book.sets[i];
    const col = i % cols;
    const row = Math.floor(i / cols);
    const cx = startX + col * (cardW + gapX);
    const cy = startY + row * (cardH + gapY);

    _roundRect(ctx, cx, cy, cardW, cardH, 12);
    ctx.fillStyle = "#fafcff";
    ctx.fill();
    ctx.strokeStyle = "#cfd8e6";
    ctx.lineWidth = 1.5;
    ctx.stroke();

    // 左侧角色区
    const av = avatars[s.idx];
    const avX = cx + 14;
    const avY = cy + 16;
    const avSize = 62;
    ctx.save();
    _roundRect(ctx, avX, avY, avSize, avSize, 12);
    ctx.clip();
    if (av) {
      ctx.drawImage(av, avX, avY, avSize, avSize);
    } else {
      ctx.fillStyle = s.color;
      ctx.fillRect(avX, avY, avSize, avSize);
      ctx.fillStyle = "#ffffff";
      ctx.font = "800 26px system-ui, sans-serif";
      ctx.textAlign = "center";
      ctx.fillText(s.name.slice(0, 1), avX + avSize / 2, avY + 41);
      ctx.textAlign = "left";
    }
    ctx.restore();
    _roundRect(ctx, avX, avY, avSize, avSize, 12);
    ctx.strokeStyle = "#d5deec";
    ctx.lineWidth = 1.5;
    ctx.stroke();

    ctx.fillStyle = "#16233a";
    ctx.font = "800 16px system-ui, -apple-system, 'PingFang SC', 'Microsoft YaHei', sans-serif";
    ctx.fillText(s.name, cx + 88, cy + 40);

    const ps = summary.perSet[s.idx];
    ctx.fillStyle = ps.complete ? "#178052" : "#5b6d88";
    ctx.font = "700 12.5px system-ui, sans-serif";
    ctx.fillText(ps.complete ? "10/10 已齐套" : `${ps.owned}/10 · 缺${ps.missing}`, cx + 88, cy + 62);

    ctx.fillStyle = "#7a8aa3";
    ctx.font = "600 11.5px system-ui, sans-serif";
    ctx.fillText(`可送 ${ps.extra} 张`, cx + 88, cy + 82);

    // 右侧 2×5 卡格
    const tileW = 46;
    const tileH = 44;
    const tGapX = 8;
    const tGapY = 8;
    const gx0 = cx + 214;
    const gy0 = cy + 13;
    const base = s.idx * book.slotsPerSet;

    for (let k = 0; k < 10; k++) {
      const tc = k % 5;
      const tr = Math.floor(k / 5);
      const tx = gx0 + tc * (tileW + tGapX);
      const ty = gy0 + tr * (tileH + tGapY);
      const st = states[base + k];
      const rar = getSlotRarity(k + 1);

      _roundRect(ctx, tx, ty, tileW, tileH, 7);
      ctx.fillStyle = st === CARD_STATE.MISSING ? "#bcc5d4" : (st === CARD_STATE.EXTRA ? "#ffb94d" : "#ffd384");
      ctx.fill();

      // 底部稀有度细色条（1-4 银 / 5-8 金 / 9-10 彩）
      ctx.fillStyle = rarityBarColor[rar];
      ctx.fillRect(tx + 5, ty + tileH - 4, tileW - 10, 3);

      // 左上角卡号 1~10
      ctx.fillStyle = st === CARD_STATE.MISSING ? "#516077" : "#7c4c0a";
      ctx.font = "700 10.5px ui-monospace, SFMono-Regular, monospace";
      ctx.fillText(String(k + 1), tx + 5, ty + 13);

      // 中心「多」字
      if (st === CARD_STATE.EXTRA) {
        ctx.fillStyle = "#182133";
        ctx.font = "900 19px system-ui, -apple-system, 'PingFang SC', 'Microsoft YaHei', sans-serif";
        ctx.textAlign = "center";
        ctx.fillText("多", tx + tileW / 2 + 2, ty + 32);
        ctx.textAlign = "left";
      }
    }
  }

  // 底栏：换卡短码与说明
  ctx.fillStyle = "#4d5f7a";
  ctx.font = "700 12.5px ui-monospace, SFMono-Regular, monospace";
  ctx.fillText(`HoopCoach 换卡短码：${code}`, 28, H - 16);
  ctx.textAlign = "right";
  ctx.font = "600 12px system-ui, sans-serif";
  ctx.fillText("1~4 银 · 5~8 金 · 9~10 彩 · 仅「多」可赠", W - 28, H - 16);
  ctx.textAlign = "left";

  return new Promise((resolve, reject) => {
    canvas.toBlob((blob) => {
      if (blob) resolve(blob);
      else reject(new Error("全景图导出失败"));
    }, "image/png");
  });
}

export { RARITY_META };
