/* ==========================================================================
   HoopCoach 作战室 — 圣诞节日氛围控制器（25% 较为克制版）
   - 自动时间窗：每年 12/17 ～ 12/26（支持 ?festival=christmas|off 调试覆盖）
   - 唯一开关本体：顶栏右下沿可拉动的「圣诞红金小彩球 / 休眠素色小雪花拉环」
   - 动效串联：拉绳弹跳 + 迸星 + 顶栏 16 盏彩灯与冬青逐盏接力收放 + Logo 圣诞帽扣回 + 多层次六角雪晶飘雪
   ========================================================================== */

export const XMAS_DISMISSED_KEY = "lqsn_dash_xmas_dismissed_year_v1";

const _SVG_NS = "http://www.w3.org/2000/svg";

const _HAT_SVG = `
<svg viewBox="0 0 32 26" fill="none" xmlns="http://www.w3.org/2000/svg" aria-hidden="true">
  <path d="M5.2 19.6C7.6 9.8 14.8 4.4 23.6 6.2C26.2 6.8 27.6 9.0 27.4 11.4C24.2 10.6 22.0 12.2 21.8 15.6C21.6 17.8 20.6 19.4 19.2 20.0L5.2 19.6Z" fill="#D93240" stroke="#101B33" stroke-width="2" stroke-linejoin="round"/>
  <path d="M9.6 15.4C11.4 10.6 15.4 7.8 19.6 8.0" stroke="#FF8B94" stroke-width="1.6" stroke-linecap="round"/>
  <rect x="3.2" y="17.8" width="19.6" height="5.4" rx="2.7" fill="#FFFDF8" stroke="#101B33" stroke-width="1.9"/>
  <circle cx="27.2" cy="11.6" r="3.4" fill="#FFFDF8" stroke="#101B33" stroke-width="1.8"/>
</svg>`;

const _CORD_ON_SVG = `
<svg class="xmas-cord-svg" viewBox="0 0 28 34" fill="none" xmlns="http://www.w3.org/2000/svg" aria-hidden="true">
  <line x1="14" y1="0" x2="14" y2="8.8" stroke="#C98A1C" stroke-width="1.9" stroke-linecap="round"/>
  <rect x="10.8" y="7.6" width="6.4" height="3.3" rx="1.2" fill="#F2B82E" stroke="#101B33" stroke-width="1.4"/>
  <circle cx="14" cy="19.8" r="9.0" fill="#DC3545" stroke="#101B33" stroke-width="1.85"/>
  <path d="M6.2 18.2C10.0 20.0 18.0 20.0 21.8 18.2" stroke="#FFD166" stroke-width="1.65" stroke-linecap="round"/>
  <path d="M7.4 22.8C10.8 24.3 17.2 24.3 20.6 22.8" stroke="#189B71" stroke-width="1.45" stroke-linecap="round"/>
  <circle cx="10.6" cy="15.6" r="2.0" fill="#FFF8E8" opacity="0.86"/>
</svg>`;

const _CORD_OFF_SVG = `
<svg class="xmas-cord-svg" viewBox="0 0 26 24" fill="none" xmlns="http://www.w3.org/2000/svg" aria-hidden="true">
  <line x1="13" y1="0" x2="13" y2="6.2" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" opacity="0.72"/>
  <g transform="translate(13 13.8)" stroke="currentColor" stroke-width="1.6" stroke-linecap="round">
    <line x1="0" y1="-5.2" x2="0" y2="5.2"/>
    <line x1="-4.5" y1="-2.6" x2="4.5" y2="2.6"/>
    <line x1="-4.5" y1="2.6" x2="4.5" y2="-2.6"/>
    <circle cx="0" cy="0" r="1.5" fill="currentColor" stroke="none"/>
  </g>
</svg>`;

let _inited = false;
let _active = false;
let _inWindow = false;
let _cordBtn = null;
let _cordInner = null;
let _hatEl = null;
let _garlandEl = null;
let _bulbGroups = [];
let _toggleTimers = [];

// 多层次飘雪 + 拉绳星芒与光环合并到单个轻量 Canvas
let _canvas = null;
let _ctx = null;
let _rafId = 0;
let _lastTs = 0;
let _flakes = [];
let _sparks = [];
let _rings = [];
let _snowMode = "off"; // "off" | "on" | "melting"
let _meltAlpha = 1;

// 信息区安全避让矩形缓存（靠近边缘柔化衰减，进入卡片内部柔和淡出不遮挡数据）
const _SAFE_ZONE_SELECTOR = [
  ".panel",
  ".kpi-card",
  ".daily-strip",
  ".overview-live-banner",
  ".char-banner",
  ".live-drawer.open",
  ".modal-dialog",
  ".topbar",
].join(",");
const _SNOW_FADE_OUTER = 24;
const _SNOW_FADE_INNER = -4;
let _safeRects = [];
let _rectsDirty = true;
let _rectsUpdatedAt = 0;
let _containerBounds = null;

function _prefersReducedMotion() {
  return Boolean(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);
}

function _getUrlOverride() {
  try {
    const params = new URLSearchParams(window.location.search || "");
    const val = (params.get("festival") || "").trim().toLowerCase();
    if (val === "christmas" || val === "xmas" || val === "on") return "force_on";
    if (val === "off" || val === "none") return "force_off";
  } catch (_) {}
  return "";
}

// 圣诞季节氛围默认窗口期开关（每年 12/17 ～ 12/26 自动亮起；支持 ?festival=christmas|off 调试覆盖）
const _XMAS_AUTO_ENABLED = true;

export function isChristmasWindow(now = new Date()) {
  const ov = _getUrlOverride();
  if (ov === "force_on") return true;
  if (ov === "force_off") return false;
  if (!_XMAS_AUTO_ENABLED) return false;
  const m = now.getMonth() + 1;
  const d = now.getDate();
  return m === 12 && d >= 17 && d <= 26;
}

function _currentYearStr(now = new Date()) {
  return String(now.getFullYear());
}

function _isDismissedThisYear(now = new Date()) {
  if (_getUrlOverride() === "force_on") return false;
  try {
    return localStorage.getItem(XMAS_DISMISSED_KEY) === _currentYearStr(now);
  } catch (_) {
    return false;
  }
}

function _setDismissedThisYear(dismissed, now = new Date()) {
  try {
    if (dismissed) {
      localStorage.setItem(XMAS_DISMISSED_KEY, _currentYearStr(now));
    } else {
      localStorage.removeItem(XMAS_DISMISSED_KEY);
    }
  } catch (_) {}
}

export function isChristmasActive() {
  return document.documentElement.getAttribute("data-festival") === "christmas";
}

function _clearToggleTimers() {
  for (const tid of _toggleTimers) clearTimeout(tid);
  _toggleTimers = [];
}

function _buildGarlandElement() {
  const wrap = document.createElement("div");
  wrap.className = "xmas-garland-wrap";
  wrap.setAttribute("aria-hidden", "true");

  const svg = document.createElementNS(_SVG_NS, "svg");
  svg.setAttribute("class", "xmas-garland-svg");
  svg.setAttribute("viewBox", "0 0 1200 22");
  svg.setAttribute("preserveAspectRatio", "none");

  // 4 段舒缓垂弧灯线
  const wire = document.createElementNS(_SVG_NS, "path");
  wire.setAttribute("class", "xmas-garland-wire");
  wire.setAttribute(
    "d",
    "M0,1.5 Q150,14 300,2.2 Q450,14 600,2.2 Q750,14 900,2.2 Q1050,14 1200,1.5"
  );
  svg.appendChild(wire);

  // 3 处弧顶小冬青叶 + 双红浆果结（300 / 600 / 900）
  for (const hx of [300, 600, 900]) {
    const hg = document.createElementNS(_SVG_NS, "g");
    hg.setAttribute("transform", `translate(${hx}, 2.4)`);

    const leafL = document.createElementNS(_SVG_NS, "path");
    leafL.setAttribute("class", "xmas-garland-pine-leaf");
    leafL.setAttribute("d", "M0,1 C-5,-2 -10,-0.5 -12.5,4.2 C-8.2,4.8 -4.5,6.4 -1.5,5.5 Z");
    hg.appendChild(leafL);

    const leafR = document.createElementNS(_SVG_NS, "path");
    leafR.setAttribute("class", "xmas-garland-pine-leaf");
    leafR.setAttribute("d", "M0,1 C5,-2 10,-0.5 12.5,4.2 C8.2,4.8 4.5,6.4 1.5,5.5 Z");
    hg.appendChild(leafR);

    for (const [bx, by, br] of [[-2.2, 3.8, 2.0], [2.2, 3.8, 2.0], [0, 1.8, 2.3]]) {
      const berry = document.createElementNS(_SVG_NS, "circle");
      berry.setAttribute("class", "xmas-garland-berry");
      berry.setAttribute("cx", String(bx));
      berry.setAttribute("cy", String(by));
      berry.setAttribute("r", String(br));
      hg.appendChild(berry);
    }
    svg.appendChild(hg);
  }

  // 16 颗立体错落小灯珠（每段垂弧 4 颗，带白色微高光点）
  const bulbs = [
    { x: 52,   y: 5.0, cls: "xmas-bulb-r" },
    { x: 118,  y: 8.2, cls: "xmas-bulb-g" },
    { x: 184,  y: 8.2, cls: "xmas-bulb-e" },
    { x: 248,  y: 5.0, cls: "xmas-bulb-b" },
    { x: 352,  y: 5.2, cls: "xmas-bulb-r" },
    { x: 418,  y: 8.4, cls: "xmas-bulb-g" },
    { x: 484,  y: 8.4, cls: "xmas-bulb-e" },
    { x: 548,  y: 5.2, cls: "xmas-bulb-r" },
    { x: 652,  y: 5.2, cls: "xmas-bulb-b" },
    { x: 718,  y: 8.4, cls: "xmas-bulb-g" },
    { x: 784,  y: 8.4, cls: "xmas-bulb-r" },
    { x: 848,  y: 5.2, cls: "xmas-bulb-e" },
    { x: 952,  y: 5.0, cls: "xmas-bulb-g" },
    { x: 1018, y: 8.2, cls: "xmas-bulb-r" },
    { x: 1084, y: 8.2, cls: "xmas-bulb-b" },
    { x: 1148, y: 5.0, cls: "xmas-bulb-e" },
  ];

  const groups = [];
  for (const b of bulbs) {
    const g = document.createElementNS(_SVG_NS, "g");
    g.setAttribute("class", "xmas-bulb-group");
    g.setAttribute("transform", `translate(${b.x}, ${b.y})`);

    const cap = document.createElementNS(_SVG_NS, "rect");
    cap.setAttribute("class", "xmas-bulb-cap");
    cap.setAttribute("x", "-2.0");
    cap.setAttribute("y", "-0.6");
    cap.setAttribute("width", "4.0");
    cap.setAttribute("height", "2.4");
    cap.setAttribute("rx", "0.9");
    g.appendChild(cap);

    const orb = document.createElementNS(_SVG_NS, "ellipse");
    orb.setAttribute("class", `xmas-bulb ${b.cls}`);
    orb.setAttribute("cx", "0");
    orb.setAttribute("cy", "5.0");
    orb.setAttribute("rx", "3.6");
    orb.setAttribute("ry", "4.4");
    g.appendChild(orb);

    const glint = document.createElementNS(_SVG_NS, "circle");
    glint.setAttribute("class", "xmas-bulb-glint");
    glint.setAttribute("cx", "-1.1");
    glint.setAttribute("cy", "3.4");
    glint.setAttribute("r", "1.0");
    g.appendChild(glint);

    svg.appendChild(g);
    groups.push(g);
  }

  wrap.appendChild(svg);
  return { wrap, groups };
}

function _mountDecorations() {
  const logo = document.querySelector(".brand-logo");
  if (logo && !logo.querySelector(".xmas-logo-hat")) {
    const hat = document.createElement("span");
    hat.className = "xmas-logo-hat";
    hat.setAttribute("aria-hidden", "true");
    hat.innerHTML = _HAT_SVG;
    logo.appendChild(hat);
    _hatEl = hat;
  }

  const topbar = document.querySelector(".topbar");
  if (topbar && !topbar.querySelector(".xmas-garland-wrap")) {
    const built = _buildGarlandElement();
    topbar.appendChild(built.wrap);
    _garlandEl = built.wrap;
    _bulbGroups = built.groups;
  }

  const topbarInner = document.querySelector(".topbar-inner");
  if (topbarInner && !document.getElementById("xmas-pull-cord")) {
    const btn = document.createElement("button");
    btn.id = "xmas-pull-cord";
    btn.type = "button";
    btn.className = "xmas-pull-cord";

    const inner = document.createElement("span");
    inner.className = "xmas-pull-cord-inner";
    btn.appendChild(inner);

    btn.addEventListener("click", () => toggleChristmas());
    topbarInner.appendChild(btn);
    _cordBtn = btn;
    _cordInner = inner;
  }
}

function _syncCordAppearance(isOn) {
  if (!_cordBtn || !_cordInner) return;
  _cordBtn.classList.toggle("is-on", isOn);
  _cordBtn.classList.toggle("is-off", !isOn);
  _cordBtn.setAttribute("aria-pressed", isOn ? "true" : "false");
  _cordBtn.removeAttribute("title");
  _cordBtn.setAttribute("aria-label", isOn ? "收起圣诞氛围" : "点亮圣诞氛围");
  _cordInner.innerHTML = isOn ? _CORD_ON_SVG : _CORD_OFF_SVG;
}

function _triggerCordPullAnim() {
  if (!_cordBtn || _prefersReducedMotion()) return;
  _cordBtn.classList.remove("is-pulling");
  void _cordBtn.offsetWidth;
  _cordBtn.classList.add("is-pulling");
  const tid = setTimeout(() => {
    if (_cordBtn) _cordBtn.classList.remove("is-pulling");
  }, 500);
  _toggleTimers.push(tid);
}

/* ==================== 多层次飘雪 + 拉绳星芒 Canvas ==================== */

function _markSafeRectsDirty() {
  _rectsDirty = true;
}

function _refreshSafeRects(nowTs = 0) {
  const w = window.innerWidth || 1280;
  const h = window.innerHeight || 800;
  const rects = [];
  try {
    const els = document.querySelectorAll(_SAFE_ZONE_SELECTOR);
    for (const el of els) {
      if (el.classList && el.classList.contains("hidden")) continue;
      const r = el.getBoundingClientRect();
      if (r.width < 24 || r.height < 24) continue;
      if (r.bottom <= -_SNOW_FADE_OUTER || r.top >= h + _SNOW_FADE_OUTER) continue;
      if (r.right <= -_SNOW_FADE_OUTER || r.left >= w + _SNOW_FADE_OUTER) continue;
      rects.push({ left: r.left, top: r.top, right: r.right, bottom: r.bottom });
    }
    const container = document.querySelector("main.container");
    if (container) {
      const cr = container.getBoundingClientRect();
      _containerBounds = cr.width > 0 ? { left: cr.left, right: cr.right } : null;
    }
  } catch (_) {}
  _safeRects = rects;
  _rectsDirty = false;
  _rectsUpdatedAt = nowTs || performance.now();
}

function _calcZoneVisibility(x, y) {
  if (_safeRects.length === 0) return 1;
  let minDist = Infinity;
  for (let i = 0; i < _safeRects.length; i++) {
    const r = _safeRects[i];
    const dx = x < r.left ? r.left - x : (x > r.right ? x - r.right : 0);
    const dy = y < r.top ? r.top - y : (y > r.bottom ? y - r.bottom : 0);
    let dist;
    if (dx > 0 || dy > 0) {
      dist = Math.hypot(dx, dy);
    } else {
      dist = -Math.min(x - r.left, r.right - x, y - r.top, r.bottom - y);
    }
    if (dist < minDist) {
      minDist = dist;
      if (minDist <= _SNOW_FADE_INNER) return 0;
    }
  }
  if (minDist >= _SNOW_FADE_OUTER) return 1;
  const t = (minDist - _SNOW_FADE_INNER) / (_SNOW_FADE_OUTER - _SNOW_FADE_INNER);
  return t * t * (3 - 2 * t);
}

function _pickFlakeX(w) {
  // 宽屏时让约 36% 的雪花偏向主内容区左右外侧留白带，保证侧翼冬夜感同时减少正中干扰
  if (_containerBounds) {
    const leftGap = _containerBounds.left;
    const rightGap = w - _containerBounds.right;
    if (leftGap >= 40 && rightGap >= 40 && Math.random() < 0.36) {
      return Math.random() < 0.5
        ? Math.random() * leftGap
        : _containerBounds.right + Math.random() * rightGap;
    }
  }
  return Math.random() * w;
}

function _ensureCanvas() {
  if (_canvas && document.body.contains(_canvas)) return _canvas;
  const c = document.createElement("canvas");
  c.id = "xmas-snow-canvas";
  c.className = "xmas-snow-canvas";
  c.setAttribute("aria-hidden", "true");
  document.body.appendChild(c);
  _canvas = c;
  _ctx = c.getContext("2d");
  _resizeCanvas();
  window.addEventListener("resize", _resizeCanvas, { passive: true });
  window.addEventListener("scroll", _markSafeRectsDirty, { passive: true, capture: true });
  return _canvas;
}

function _resizeCanvas() {
  if (!_canvas) return;
  const dpr = Math.min(window.devicePixelRatio || 1, 2);
  const w = window.innerWidth;
  const h = window.innerHeight;
  _canvas.width = Math.max(1, Math.floor(w * dpr));
  _canvas.height = Math.max(1, Math.floor(h * dpr));
  _canvas.style.width = `${w}px`;
  _canvas.style.height = `${h}px`;
  if (_ctx) _ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  _markSafeRectsDirty();
}

function _makeFlake(fromTop = false, introBoost = false, tier = -1) {
  const w = window.innerWidth || 1280;
  const h = window.innerHeight || 800;
  // 三层景深：0=远景小雪点，1=中景柔雪粒，2=近景六角枝杈雪晶
  const layer = tier >= 0 ? tier : (Math.random() < 0.28 ? 2 : (Math.random() < 0.56 ? 1 : 0));
  const r = layer === 2
    ? (introBoost ? 5.2 + Math.random() * 2.0 : 4.2 + Math.random() * 2.2)
    : (layer === 1 ? (2.3 + Math.random() * 1.4) : (1.3 + Math.random() * 1.0));
  const baseVy = layer === 2 ? 26 : (layer === 1 ? 20 : 13);
  const x = _pickFlakeX(w);
  const y = fromTop ? (58 + Math.random() * 64) : (62 + Math.random() * Math.max(220, h - 62));
  return {
    x,
    y,
    r,
    layer,
    vy: (introBoost ? baseVy * 1.35 : baseVy) + Math.random() * 16,
    vx: (Math.random() - 0.5) * 11,
    phase: Math.random() * Math.PI * 2,
    rot: Math.random() * Math.PI,
    rotSpd: (Math.random() - 0.5) * 0.55,
    swayAmp: (layer === 2 ? 16 : 10) + Math.random() * 12,
    swayFreq: 0.55 + Math.random() * 0.65,
    alpha: layer === 2 ? (0.64 + Math.random() * 0.28) : (0.45 + Math.random() * 0.38),
    warmTint: layer === 2 && Math.random() < 0.22,
    zoneVis: _calcZoneVisibility(x, y),
  };
}

function _seedFlakes(withIntroBurst = false) {
  _refreshSafeRects();
  const target = Math.min(52, Math.max(34, Math.round((window.innerWidth || 1280) / 30)));
  _flakes = [];
  for (let i = 0; i < target; i++) {
    const intro = withIntroBurst && i < 10;
    const forcedTier = i < Math.floor(target * 0.3) ? 2 : -1;
    _flakes.push(_makeFlake(intro, intro, forcedTier));
  }
}

function _spawnCordSparks(isTurningOn) {
  if (_prefersReducedMotion() || !_cordBtn) return;
  const rect = _cordBtn.getBoundingClientRect();
  const ox = rect.left + rect.width * 0.5;
  const oy = rect.top + rect.height * (isTurningOn ? 0.62 : 0.56);
  const colors = isTurningOn
    ? ["#ffd166", "#ff5c6c", "#2fd199", "#fff4cf", "#69c2ff"]
    : ["#dceaff", "#ffd878", "#9ec0f2", "#ffffff"];

  _ensureCanvas();
  _canvas.style.display = "block";

  // 扩散光环涟漪（一圈清脆的手感冲击波）
  _rings.push({
    x: ox,
    y: oy,
    r0: isTurningOn ? 5 : 9,
    r1: isTurningOn ? 42 : 30,
    color: isTurningOn ? "#ffd166" : "#a9c7f5",
    age: 0,
    life: isTurningOn ? 0.44 : 0.34,
  });

  // 16 颗星芒 + 雪花 + 彩色光点微粒
  const count = isTurningOn ? 18 : 13;
  for (let i = 0; i < count; i++) {
    const ang = (Math.PI * 2 * i) / count + (Math.random() - 0.5) * 0.32;
    const spd = (isTurningOn ? 76 : 54) + Math.random() * (isTurningOn ? 94 : 68);
    const kind = i % 3 === 0 ? "star" : (i % 3 === 1 ? "flake" : "dot");
    _sparks.push({
      x: ox,
      y: oy,
      vx: Math.cos(ang) * spd,
      vy: Math.sin(ang) * spd + (isTurningOn ? -24 : 6),
      r: (kind === "star" ? 4.0 : 2.8) + Math.random() * 1.8,
      kind,
      color: colors[i % colors.length],
      age: 0,
      life: 0.48 + Math.random() * 0.2,
    });
  }
  _startCanvasLoop();
}

function _drawSparkStar(ctx, x, y, r) {
  ctx.beginPath();
  for (let i = 0; i < 8; i++) {
    const rad = i % 2 === 0 ? r : r * 0.34;
    const a = (i * Math.PI) / 4;
    const px = x + Math.cos(a) * rad;
    const py = y + Math.sin(a) * rad;
    if (i === 0) ctx.moveTo(px, py);
    else ctx.lineTo(px, py);
  }
  ctx.closePath();
  ctx.fill();
}

function _drawCrystalFlake(ctx, x, y, r, rot = 0, detailed = false) {
  ctx.save();
  ctx.translate(x, y);
  if (rot) ctx.rotate(rot);
  ctx.beginPath();
  for (let i = 0; i < 3; i++) {
    const a = (i * Math.PI) / 3;
    const ca = Math.cos(a);
    const sa = Math.sin(a);
    const dx = ca * r;
    const dy = sa * r;
    ctx.moveTo(-dx, -dy);
    ctx.lineTo(dx, dy);

    if (detailed && r >= 3.6) {
      // 在 6 条主枝 62% 处画对称小冰晶分叉
      const bx = ca * r * 0.62;
      const by = sa * r * 0.62;
      const branchLen = r * 0.32;
      for (const side of [-1, 1]) {
        const ba = a + side * 0.58;
        ctx.moveTo(bx, by);
        ctx.lineTo(bx + Math.cos(ba) * branchLen, by + Math.sin(ba) * branchLen);
        ctx.moveTo(-bx, -by);
        ctx.lineTo(-bx - Math.cos(ba) * branchLen, -by - Math.sin(ba) * branchLen);
      }
    }
  }
  ctx.stroke();
  ctx.restore();
}

function _stepCanvas(ts) {
  if (!_ctx || !_canvas) {
    _rafId = 0;
    return;
  }
  if (document.hidden) {
    _lastTs = ts;
    _rafId = requestAnimationFrame(_stepCanvas);
    return;
  }

  const dt = _lastTs ? Math.min(0.05, (ts - _lastTs) / 1000) : 0.016;
  _lastTs = ts;

  const w = window.innerWidth;
  const h = window.innerHeight;
  _ctx.clearRect(0, 0, w, h);

  const isDark = document.documentElement.getAttribute("data-theme") === "dark";

  // 1. 多层次飘雪更新与绘制
  if (_snowMode === "melting") {
    _meltAlpha = Math.max(0, _meltAlpha - dt * 2.05);
    if (_meltAlpha <= 0.01) {
      _flakes = [];
      _snowMode = "off";
    }
  }

  if (_flakes.length > 0 && _snowMode !== "off") {
    if (_rectsDirty || (ts - _rectsUpdatedAt > 550)) {
      _refreshSafeRects(ts);
    }

    const speedMul = _snowMode === "melting" ? 0.35 : 1.0;
    const scaleMul = _snowMode === "melting" ? (0.45 + 0.55 * _meltAlpha) : 1.0;
    const visBlend = Math.min(1, dt * 16);

    for (const f of _flakes) {
      f.phase += f.swayFreq * dt;
      f.rot += f.rotSpd * speedMul * dt;
      f.y += f.vy * speedMul * dt;
      f.x += (f.vx + Math.sin(f.phase) * f.swayAmp * 0.45) * speedMul * dt;

      if (f.y > h + 12) {
        if (_snowMode === "on") {
          f.y = 60;
          f.x = _pickFlakeX(w);
          f.zoneVis = _calcZoneVisibility(f.x, f.y);
        }
      }
      if (f.x < -12) f.x = w + 10;
      else if (f.x > w + 12) f.x = -10;

      const targetVis = _calcZoneVisibility(f.x, f.y);
      f.zoneVis += (targetVis - f.zoneVis) * visBlend;
      if (f.zoneVis < 0.015) continue;

      const alpha = f.alpha * _meltAlpha * f.zoneVis * (isDark ? 0.84 : 0.78);
      const rr = Math.max(0.7, f.r * scaleMul * (0.86 + 0.14 * f.zoneVis));

      _ctx.save();
      _ctx.globalAlpha = alpha;
      if (f.layer === 2) {
        _ctx.strokeStyle = isDark
          ? (f.warmTint ? "rgba(255, 224, 152, 0.92)" : "rgba(232, 244, 255, 0.94)")
          : (f.warmTint ? "rgba(182, 134, 48, 0.72)" : "rgba(92, 134, 198, 0.84)");
        _ctx.lineWidth = isDark ? 1.15 : 1.1;
        _ctx.lineCap = "round";
        _drawCrystalFlake(_ctx, f.x, f.y, rr, f.rot, true);
      } else {
        _ctx.beginPath();
        _ctx.arc(f.x, f.y, rr, 0, Math.PI * 2);
        _ctx.fillStyle = isDark ? "rgba(238, 247, 255, 0.92)" : "#ffffff";
        _ctx.fill();
        if (!isDark) {
          _ctx.lineWidth = 0.85;
          _ctx.strokeStyle = "rgba(98, 138, 196, 0.50)";
          _ctx.stroke();
        }
      }
      _ctx.restore();
    }
  }

  // 2. 拉绳扩散光环
  if (_rings.length > 0) {
    const nextRings = [];
    for (const rg of _rings) {
      rg.age += dt;
      if (rg.age >= rg.life) continue;
      const p = rg.age / rg.life;
      const ease = 1 - Math.pow(1 - p, 3);
      const rad = rg.r0 + (rg.r1 - rg.r0) * ease;
      _ctx.save();
      _ctx.globalAlpha = Math.max(0, (1 - p) * 0.8);
      _ctx.strokeStyle = rg.color;
      _ctx.lineWidth = Math.max(0.8, 2.3 * (1 - p));
      _ctx.beginPath();
      _ctx.arc(rg.x, rg.y, rad, 0, Math.PI * 2);
      _ctx.stroke();
      _ctx.restore();
      nextRings.push(rg);
    }
    _rings = nextRings;
  }

  // 3. 拉绳星芒/雪花粒子
  if (_sparks.length > 0) {
    const nextSparks = [];
    for (const s of _sparks) {
      s.age += dt;
      if (s.age >= s.life) continue;
      s.vx *= 0.93;
      s.vy = s.vy * 0.93 + 125 * dt;
      s.x += s.vx * dt;
      s.y += s.vy * dt;
      const p = s.age / s.life;
      const rr = Math.max(0.8, s.r * (1 - p * 0.4));
      _ctx.save();
      _ctx.globalAlpha = Math.max(0, 1 - p * p);
      if (s.kind === "flake") {
        _ctx.strokeStyle = s.color;
        _ctx.lineWidth = 1.3;
        _drawCrystalFlake(_ctx, s.x, s.y, rr * 1.1, 0, false);
      } else if (s.kind === "dot") {
        _ctx.fillStyle = s.color;
        _ctx.beginPath();
        _ctx.arc(s.x, s.y, rr * 0.78, 0, Math.PI * 2);
        _ctx.fill();
      } else {
        _ctx.fillStyle = s.color;
        _drawSparkStar(_ctx, s.x, s.y, rr);
      }
      _ctx.restore();
      nextSparks.push(s);
    }
    _sparks = nextSparks;
  }

  const stillWorking = (_snowMode !== "off" && _flakes.length > 0) || _sparks.length > 0 || _rings.length > 0;
  if (stillWorking) {
    _rafId = requestAnimationFrame(_stepCanvas);
  } else {
    _ctx.clearRect(0, 0, w, h);
    _canvas.style.display = "none";
    _rafId = 0;
    _lastTs = 0;
  }
}

function _startCanvasLoop() {
  if (_rafId) return;
  _lastTs = 0;
  _rafId = requestAnimationFrame(_stepCanvas);
}

function _startSnow(withIntroBurst = false) {
  if (_prefersReducedMotion()) return;
  _ensureCanvas();
  _canvas.style.display = "block";
  _snowMode = "on";
  _meltAlpha = 1;
  _seedFlakes(withIntroBurst);
  _startCanvasLoop();
}

function _meltSnow() {
  if (_snowMode === "off" || _flakes.length === 0) {
    _snowMode = "off";
    return;
  }
  _snowMode = "melting";
  _startCanvasLoop();
}

/* ==================== 魔法收放切换逻辑 ==================== */

function _applyImmediate(isOn) {
  _clearToggleTimers();
  _active = Boolean(isOn);
  if (_active) {
    document.documentElement.setAttribute("data-festival", "christmas");
  } else {
    document.documentElement.removeAttribute("data-festival");
  }
  if (_garlandEl) {
    _garlandEl.classList.remove("is-collapsing");
  }
  for (const g of _bulbGroups) {
    g.classList.remove("is-bulb-off", "is-bulb-pop");
  }
  if (_hatEl) {
    _hatEl.classList.remove("is-hat-drop", "is-hat-popoff");
  }
  _syncCordAppearance(_active);
  if (_active) {
    _startSnow(false);
  } else {
    _snowMode = "off";
    _flakes = [];
    if (_canvas) _canvas.style.display = "none";
  }
}

export function toggleChristmas() {
  if (!_inWindow) return;
  _clearToggleTimers();
  const nextOn = !_active;
  _active = nextOn;
  _setDismissedThisYear(!nextOn);

  _triggerCordPullAnim();
  _spawnCordSparks(nextOn);
  _syncCordAppearance(nextOn);

  const reduced = _prefersReducedMotion();
  if (reduced) {
    _applyImmediate(nextOn);
    return;
  }

  if (nextOn) {
    // 点亮流程：灯串展开并由拉绳端（右→左）逐盏闪亮接力 + 圣诞帽 Q 弹扣回 + 开场雪花
    if (_garlandEl) _garlandEl.classList.remove("is-collapsing");
    for (const g of _bulbGroups) {
      g.classList.add("is-bulb-off");
      g.classList.remove("is-bulb-pop");
    }
    document.documentElement.setAttribute("data-festival", "christmas");

    const n = _bulbGroups.length;
    for (let i = 0; i < n; i++) {
      const idx = n - 1 - i;
      const tid = setTimeout(() => {
        const g = _bulbGroups[idx];
        if (!g || !_active) return;
        g.classList.remove("is-bulb-off");
        g.classList.add("is-bulb-pop");
      }, 28 + i * 24);
      _toggleTimers.push(tid);
    }

    if (_hatEl) {
      _hatEl.classList.remove("is-hat-popoff", "is-hat-drop");
      void _hatEl.offsetWidth;
      _hatEl.classList.add("is-hat-drop");
      _toggleTimers.push(setTimeout(() => {
        if (_hatEl) _hatEl.classList.remove("is-hat-drop");
      }, 520));
    }

    _startSnow(true);
  } else {
    // 收起流程：16 盏灯泡从左→右逐盏收暗熄灭，熄完后再卷收整条灯串 + 圣诞帽飞起 + 飘雪融化
    const n = _bulbGroups.length;
    for (let i = 0; i < n; i++) {
      const tid = setTimeout(() => {
        const g = _bulbGroups[i];
        if (!g || _active) return;
        g.classList.remove("is-bulb-pop");
        g.classList.add("is-bulb-off");
      }, i * 18);
      _toggleTimers.push(tid);
    }
    const collapseDelay = Math.max(180, n * 18 - 40);
    _toggleTimers.push(setTimeout(() => {
      if (_active) return;
      if (_garlandEl) _garlandEl.classList.add("is-collapsing");
    }, collapseDelay));
    if (_hatEl) {
      _hatEl.classList.remove("is-hat-drop", "is-hat-popoff");
      void _hatEl.offsetWidth;
      _hatEl.classList.add("is-hat-popoff");
    }
    _meltSnow();

    const finishTid = setTimeout(() => {
      if (_active) return;
      document.documentElement.removeAttribute("data-festival");
      if (_garlandEl) _garlandEl.classList.remove("is-collapsing");
      if (_hatEl) _hatEl.classList.remove("is-hat-popoff");
      for (const g of _bulbGroups) g.classList.remove("is-bulb-off", "is-bulb-pop");
    }, collapseDelay + 290);
    _toggleTimers.push(finishTid);
  }
}

export function initChristmasFestival() {
  if (_inited) return;
  _inited = true;

  _inWindow = isChristmasWindow();
  if (!_inWindow) {
    document.documentElement.removeAttribute("data-festival");
    return;
  }

  _mountDecorations();
  const shouldOn = !_isDismissedThisYear();
  _applyImmediate(shouldOn);
}
