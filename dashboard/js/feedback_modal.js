// 本地作战室无摩擦直投反馈弹窗（递战术纸条 · 支持 Ctrl+V 贴图/拖拽/选图、页内感谢卡与离线优雅降级）
import { state, hooks } from "./state.js";
import { $, esc, showNoteUndoToast, triggerTempClass, openOverlayA11y, closeOverlayA11y } from "./utils.js";
import { fetchFeedbackMeta, submitFeedback } from "./api.js";

const ICON_PAPER_PLANE_SVG =
  '<svg class="btn-svg-ico" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M22 2L11 13" /><polygon points="22 2 15 22 11 13 2 9 22 2" /></svg>';

const DEFAULT_GITHUB_REPO = "EjuneG/HoopCoach";
const DEFAULT_DISCORD_URL = "https://discord.gg/h7N4PQKfF8";
const MAX_SHOT_WIDTH = 1024;
const MAX_SHOT_BYTES = 160 * 1024;
const MAX_GITHUB_URL_LEN = 6800;

const VIEW_LABELS = {
  overview: "总览",
  runs: "育成复盘",
  battles: "战斗复盘",
  box: "笔记与配装",
  compat: "笔记规划",
  plans: "计划与攻略",
};

const LIVE_STATUS_LABELS = {
  running_edu: "育成对局中",
  lobby: "游戏大厅 / 备战",
  settlement: "育成结算页",
  offline: "暂未连接游戏日志",
};

const FALLBACK_CATEGORIES = [
  {
    key: "new_season",
    label: "❄️ 新剧本适配",
    prefix: "[新剧本]",
    gh_labels: ["bug", "new-season", "from-app"],
    placeholder: "比如：雪原第几周、哪个建筑/事件选项没认出来，或提示不太对…写一两句就能发",
    mascot_quip: "雪原前线情报？快记下来，顺手贴张图更好定位～",
  },
  {
    key: "badge_offset",
    label: "📐 角标没出/偏了",
    prefix: "[角标偏移]",
    gh_labels: ["bug", "ui", "from-app"],
    placeholder: "比如：在哪个界面角标没出现或位置偏了，按 Ctrl+V 贴张图一眼就能对齐",
    mascot_quip: "角标躲猫猫或跑偏了？甩张游戏画面我来帮你对准～",
  },
  {
    key: "advice",
    label: "🧮 建议算得怪",
    prefix: "[策略建议]",
    gh_labels: ["enhancement", "from-app"],
    placeholder: "比如：第几训什么局面，觉得哪个选项比推荐的更顺手，随便聊聊",
    mascot_quip: "哪回合军师犯迷糊了？告诉我大概情况，我们来调教它～",
  },
  {
    key: "recognition",
    label: "🃏 识别/战绩异常",
    prefix: "[识别异常]",
    gh_labels: ["bug", "from-app"],
    placeholder: "比如：哪局战绩分数不对，或哪张笔记/器材漏认、认岔了",
    mascot_quip: "战绩、笔记或器材认岔了？写两句或贴张图就能快速排查～",
  },
  {
    key: "feature",
    label: "💡 点子/许愿",
    prefix: "[建议]",
    gh_labels: ["enhancement", "from-app"],
    placeholder: "想要什么顺手的新功能或界面小改进？怎么方便怎么写～",
    mascot_quip: "有什么顺手的好点子或小愿望？欢迎丢进战术许愿池～",
  },
];

const fbState = {
  initialized: false,
  open: false,
  mode: "form", // "form" | "success"
  submitting: false,
  closeTimer: null,
  serverReachable: null, // null | true | false
  category: "new_season",
  categories: FALLBACK_CATEGORIES.slice(),
  titleExpanded: false,
  diagExpanded: false,
  noteTouched: false,
  meta: {
    version: "",
    worker_enabled: true,
    github_repo: DEFAULT_GITHUB_REPO,
    discord_url: DEFAULT_DISCORD_URL,
    saved_reporter_note: "",
    submit_count: 0,
    live_summary: null,
  },
  screenshot: null, // { b64, mime, dataUrl, bytes, width, height, sourceLabel }
  lastSuccess: null, // { issue_number, issue_url, deduplicated, submit_count, image_url, image_skipped_reason, via }
};

function _isHttpOrigin() {
  return Boolean(window.location && /^https?:$/i.test(window.location.protocol));
}

function _isOnlineEffective() {
  if (!_isHttpOrigin()) return false;
  if (fbState.serverReachable === true) return true;
  if (fbState.serverReachable === false) return Boolean(state.online);
  return true;
}

export function isFeedbackModalOpen() {
  return Boolean(fbState.open);
}

export function syncFeedbackOnlineState(online) {
  if (online) {
    fbState.serverReachable = true;
    if (fbState.open && !fbState.meta.version) {
      _refreshMetaFromServer();
    }
  } else if (fbState.serverReachable === null) {
    fbState.serverReachable = false;
  }
  if (fbState.open) {
    _syncOnlineAndSubmitUI();
    _syncScreenshotUI();
  }
}

function _getCurrentCategory() {
  return (
    fbState.categories.find((c) => c.key === fbState.category)
    || fbState.categories[0]
    || FALLBACK_CATEGORIES[0]
  );
}

function _mergeCategories(serverCats) {
  if (!Array.isArray(serverCats) || !serverCats.length) {
    return FALLBACK_CATEGORIES.slice();
  }
  const fallbackMap = new Map(FALLBACK_CATEGORIES.map((c) => [c.key, c]));
  return serverCats
    .filter((c) => c && typeof c === "object" && c.key)
    .map((c) => {
      const fb = fallbackMap.get(c.key) || {};
      return {
        key: String(c.key),
        label: String(c.label || fb.label || c.key),
        prefix: String(c.prefix || fb.prefix || "[反馈]"),
        gh_labels: Array.isArray(c.gh_labels)
          ? c.gh_labels.map(String)
          : Array.isArray(fb.gh_labels)
            ? fb.gh_labels.slice()
            : ["from-app"],
        placeholder: String(c.placeholder || fb.placeholder || "写一两句就能发～"),
        mascot_quip: String(c.mascot_quip || fb.mascot_quip || "写下你的想法，我这就记到战术板上～"),
      };
    });
}

function _deriveTitle(desc, cat) {
  const lines = String(desc || "").split(/\r?\n/);
  for (const raw of lines) {
    const line = raw.trim().replace(/^[\s\-*#>•·【\[「『（(，,。.!！?？:：;；]+/, "").replace(/[\s，,。.!！?？:：;；]+$/, "");
    if (line) {
      return line.length > 36 ? `${line.slice(0, 35).trim()}…` : line;
    }
  }
  const label = String((cat && cat.label) || "使用反馈").replace(/^[^\u4e00-\u9fa5A-Za-z0-9]+/, "").trim();
  return label || "作战室反馈";
}

function _formatBytes(bytes) {
  const n = Number(bytes || 0);
  if (n < 1024) return `${n} B`;
  return `约 ${Math.max(1, Math.round(n / 1024))} KB`;
}

function _formatSubmitCountBadge(count) {
  const n = Number(count || 0);
  if (n <= 0) return "";
  let title = "初次传球";
  if (n >= 10) title = "首席特约助教";
  else if (n >= 5) title = "战术板常客";
  else if (n >= 2) title = "场边侦察员";
  return `✦ ${title} · 已递出第 ${n} 张纸条`;
}

function _buildDiagSummaryText() {
  const viewName = VIEW_LABELS[state.view] || state.view || "总览";
  const ver = fbState.meta.version ? `版本 ${fbState.meta.version}` : "作战室网页端";
  const live = fbState.meta.live_summary;
  const online = _isOnlineEffective();
  let liveTxt = online ? "本地服务在线" : "离线静态快照";
  if (online && live && typeof live === "object") {
    const stTxt = LIVE_STATUS_LABELS[live.status] || "在线";
    const rnd = Number(live.round || 0);
    const exp = Number(live.exp_round || 0);
    if (live.status === "running_edu" && (rnd > 0 || exp > 0)) {
      liveTxt = `${stTxt}（第 ${rnd || "?"} 训 / R${exp || "?"}）`;
    } else {
      liveTxt = stTxt;
    }
  }
  const runCount = Array.isArray(state.overview && state.overview.runs) ? state.overview.runs.length : 0;
  return `当前页：${viewName} · ${ver} · ${liveTxt}${runCount ? ` · 战绩 ${runCount} 局` : ""}`;
}

function _buildGithubPrefillUrl() {
  const repo = (fbState.meta.github_repo || DEFAULT_GITHUB_REPO).trim().replace(/^\/+|\/+$/g, "");
  if (!/^[A-Za-z0-9_.\-]+\/[A-Za-z0-9_.\-]+$/.test(repo)) return "";

  const cat = _getCurrentCategory();
  const titleInput = ($("fb-title-input")?.value || "").trim();
  const descInput = ($("fb-desc-input")?.value || "").trim();
  const noteInput = ($("fb-note-input")?.value || "").trim();
  const rawTitle = titleInput || _deriveTitle(descInput, cat);
  const fullTitle = rawTitle.startsWith("[") ? rawTitle : `${cat.prefix || "[反馈]"} ${rawTitle}`;

  const sections = [
    `### 反馈类型\n${cat.label}`,
    `### 问题描述 / 建议内容\n${descInput || "（请补充遇到的问题或建议）"}`,
  ];
  if (noteInput) {
    sections.push(`### 联系方式 / 昵称\n${noteInput}`);
  }
  sections.push(`### 来源环境\n- 作战室网页端（${_buildDiagSummaryText()}）`);
  if (fbState.screenshot) {
    sections.push("### 附带截图\n（浏览器跳转模式暂不自动带图，打开页面后可直接在此按 Ctrl+V 粘贴截图）");
  }

  let bodyMd = sections.join("\n\n") + "\n";
  const labels = (cat.gh_labels || []).join(",");
  const baseUrl = `https://github.com/${repo}/issues/new`;
  const encode = (b) => {
    const params = new URLSearchParams();
    params.set("title", fullTitle);
    params.set("body", b);
    if (labels) params.set("labels", labels);
    return `${baseUrl}?${params.toString()}`;
  };

  let url = encode(bodyMd);
  if (url.length > MAX_GITHUB_URL_LEN) {
    const trimmed = bodyMd.slice(0, 2200) + "\n\n（内容较长已自动截断，可在页面内继续补充）\n";
    url = encode(trimmed);
  }
  return url;
}

function _getDiscordUrl() {
  return (fbState.meta.discord_url || DEFAULT_DISCORD_URL).trim() || DEFAULT_DISCORD_URL;
}

function _setStatusBar(type, htmlContent) {
  const bar = $("fb-status-bar");
  if (!bar) return;
  if (!htmlContent) {
    bar.classList.add("hidden");
    bar.className = "fb-status-bar hidden";
    bar.innerHTML = "";
    return;
  }
  bar.className = `fb-status-bar is-${type || "info"}`;
  bar.innerHTML = htmlContent;
}

function _clearStatusBar() {
  _setStatusBar("", "");
}

function _syncCharCount() {
  const ta = $("fb-desc-input");
  const counter = $("fb-char-count");
  if (!ta || !counter) return;
  const len = ta.value.length;
  if (len >= 200) {
    counter.textContent = `${len} / 4000`;
    counter.classList.remove("hidden");
  } else {
    counter.classList.add("hidden");
  }
}

function _renderChips() {
  const wrap = $("fb-chips");
  if (!wrap) return;
  wrap.innerHTML = fbState.categories
    .map((cat, idx) => {
      const active = cat.key === fbState.category;
      const featured = idx === 0 && cat.key === "new_season";
      return `
        <button
          type="button"
          class="fb-chip ${active ? "active" : ""} ${featured ? "is-featured" : ""}"
          data-fb-cat="${esc(cat.key)}"
          role="radio"
          aria-checked="${active ? "true" : "false"}"
        >${esc(cat.label)}</button>
      `;
    })
    .join("");

  wrap.querySelectorAll("[data-fb-cat]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const nextKey = btn.dataset.fbCat;
      if (!nextKey || nextKey === fbState.category) return;
      fbState.category = nextKey;
      _renderChips();
      _syncCategoryCopy();
    });
  });
}

function _syncCategoryCopy() {
  const cat = _getCurrentCategory();
  const quip = $("fb-quip-line");
  if (quip && fbState.mode === "form" && cat.mascot_quip) {
    quip.textContent = cat.mascot_quip;
  }
  const ta = $("fb-desc-input");
  if (ta && cat.placeholder) {
    ta.placeholder = cat.placeholder;
  }
}

function _syncTitleToggle() {
  const wrap = $("fb-title-wrap");
  const btn = $("btn-fb-toggle-title");
  if (wrap) wrap.classList.toggle("hidden", !fbState.titleExpanded);
  if (btn) {
    btn.setAttribute("aria-expanded", fbState.titleExpanded ? "true" : "false");
    btn.textContent = fbState.titleExpanded ? "收起短标题" : "+ 补充短标题（可选）";
  }
}

function _syncDiagPreview() {
  const preview = $("fb-diag-preview");
  const btn = $("btn-fb-toggle-diag");
  if (preview) {
    preview.textContent = _buildDiagSummaryText();
    preview.classList.toggle("hidden", !fbState.diagExpanded);
  }
  if (btn) {
    btn.setAttribute("aria-expanded", fbState.diagExpanded ? "true" : "false");
    btn.textContent = fbState.diagExpanded ? "收起概要 ▴" : "查看概要 ▾";
  }
}

function _syncScreenshotUI() {
  const emptyEl = $("fb-shot-empty");
  const prevEl = $("fb-shot-preview");
  const zoneEl = $("fb-shot-zone");
  const shot = fbState.screenshot;
  if (!emptyEl || !prevEl) return;

  if (!shot) {
    emptyEl.classList.remove("hidden");
    prevEl.classList.add("hidden");
    zoneEl?.classList.remove("has-shot");
    const thumb = $("fb-shot-thumb");
    if (thumb) thumb.removeAttribute("src");
    return;
  }

  emptyEl.classList.add("hidden");
  prevEl.classList.remove("hidden");
  zoneEl?.classList.add("has-shot");
  const thumb = $("fb-shot-thumb");
  const nameEl = $("fb-shot-name");
  const sizeEl = $("fb-shot-size");
  if (thumb) thumb.src = shot.dataUrl;
  if (nameEl) nameEl.textContent = shot.sourceLabel || "已附带画面 · JPEG";
  if (sizeEl) {
    const dim = shot.width && shot.height ? `${shot.width}×${shot.height} · ` : "";
    const tail = _isOnlineEffective() && fbState.meta.worker_enabled ? "随纸条发送" : "预览就绪";
    sizeEl.textContent = `${dim}${_formatBytes(shot.bytes)} · ${tail}`;
  }
}

function _syncOnlineAndSubmitUI() {
  const online = _isOnlineEffective();
  const directReady = online && Boolean(fbState.meta.worker_enabled);

  const offlineBanner = $("fb-offline-banner");
  if (offlineBanner) {
    offlineBanner.classList.toggle("hidden", online);
  }

  const privacyRow = $("fb-privacy-row");
  if (privacyRow) {
    privacyRow.classList.toggle("hidden", !online);
  }
  if (!online) {
    fbState.diagExpanded = false;
  }
  _syncDiagPreview();

  const verPill = $("fb-ver-pill");
  if (verPill) {
    const v = (fbState.meta.version || "").trim();
    verPill.textContent = v;
    verPill.classList.toggle("hidden", !v);
  }

  const submitBtn = $("btn-fb-submit");
  if (submitBtn) {
    submitBtn.disabled = fbState.submitting;
    if (fbState.submitting) {
      submitBtn.textContent = "传球中…";
    } else if (directReady) {
      submitBtn.innerHTML = `${ICON_PAPER_PLANE_SVG}<span>递出纸条 · 免登直投</span>`;
    } else {
      submitBtn.innerHTML = `${ICON_PAPER_PLANE_SVG}<span>前往 GitHub 预填提交</span>`;
    }
  }

  const ghLink = $("btn-fb-github-link");
  if (ghLink) {
    ghLink.classList.toggle("hidden", !directReady);
  }
}

function _switchModalView(mode) {
  fbState.mode = mode === "success" ? "success" : "form";
  const formEl = $("fb-form-view");
  const succEl = $("fb-success-view");
  if (formEl) formEl.classList.toggle("hidden", fbState.mode !== "form");
  if (succEl) {
    succEl.classList.toggle("hidden", fbState.mode !== "success");
    if (fbState.mode === "success") {
      triggerTempClass(succEl, "hc-swap-in", 220);
    }
  }
  if (fbState.mode === "form") {
    _syncCategoryCopy();
  }
}

function _renderSuccessView(info) {
  fbState.lastSuccess = info || {};
  const num = info && info.issue_number ? `#${info.issue_number}` : "";
  const isDedup = Boolean(info && info.deduplicated);
  const isGithubJump = info && info.via === "github";

  const quipEl = $("fb-quip-line");
  if (quipEl) {
    if (isGithubJump) {
      quipEl.textContent = "已帮你填好内容，在打开的页面点一下提交就好啦～";
    } else if (isDedup) {
      quipEl.textContent = "已为你合并到原战术记录啦～";
    } else {
      quipEl.textContent = "纸条已经稳稳贴到战术板上啦～";
    }
  }

  const titleEl = $("fb-success-title");
  const subEl = $("fb-success-sub");
  const countPill = $("fb-success-count-pill");
  const imgPill = $("fb-success-img-pill");
  const noteEl = $("fb-success-note");

  if (titleEl) {
    if (isGithubJump) {
      titleEl.textContent = "已为你打开 GitHub 预填页面";
    } else if (isDedup && num) {
      titleEl.textContent = `刚收到过同款纸条，已合并至 ${num}`;
    } else if (num) {
      titleEl.textContent = `传球到位！已记入战术板 ${num}`;
    } else {
      titleEl.textContent = "传球到位！小纸条已送达";
    }
  }

  if (subEl) {
    if (isGithubJump) {
      subEl.textContent = "在打开的新标签页点一下「Submit new issue」就能发出，也可以顺手去 Discord 甩图聊两句～";
    } else if (isDedup) {
      subEl.textContent = "短时间内相同内容会自动防重合并，不用担心刷出重复记录，已经稳稳记下啦。";
    } else {
      subEl.textContent = "感谢一起把 HoopCoach 越调越顺手！后续进展随时可以点下方查看。";
    }
  }

  if (countPill) {
    const badgeTxt = _formatSubmitCountBadge(info && info.submit_count);
    countPill.textContent = badgeTxt;
    countPill.classList.toggle("hidden", !badgeTxt);
  }

  if (imgPill) {
    imgPill.classList.toggle("hidden", !Boolean(info && info.image_url));
  }

  if (noteEl) {
    const skipReason = String((info && info.image_skipped_reason) || "").trim();
    if (skipReason) {
      noteEl.textContent = "文字纸条已顺利送达（附图因暂存限制未一并上传，需要时可去 Discord 补图）。";
      noteEl.classList.remove("hidden");
    } else {
      noteEl.textContent = "";
      noteEl.classList.add("hidden");
    }
  }

  const copyBtn = $("btn-fb-copy-num");
  const openBtn = $("btn-fb-open-issue");
  if (copyBtn) {
    copyBtn.classList.toggle("hidden", !num);
    copyBtn.textContent = num ? `📋 复制 ${num}` : "📋 复制编号";
  }
  if (openBtn) {
    openBtn.classList.toggle("hidden", !Boolean(info && info.issue_url));
  }

  _switchModalView("success");
}

function _dataUrlByteSize(dataUrl) {
  const comma = dataUrl.indexOf(",");
  if (comma === -1) return 0;
  const b64 = dataUrl.slice(comma + 1);
  const pad = b64.endsWith("==") ? 2 : b64.endsWith("=") ? 1 : 0;
  return Math.max(0, Math.floor((b64.length * 3) / 4) - pad);
}

function _loadImageFromBlob(blob) {
  return new Promise((resolve, reject) => {
    const url = URL.createObjectURL(blob);
    const img = new Image();
    img.onload = () => {
      URL.revokeObjectURL(url);
      resolve(img);
    };
    img.onerror = () => {
      URL.revokeObjectURL(url);
      reject(new Error("无法读取图片内容"));
    };
    img.src = url;
  });
}

async function _compressImageToJpeg(file, sourceLabel = "已附带截图") {
  const img = await _loadImageFromBlob(file);
  const natW = img.naturalWidth || img.width || 0;
  const natH = img.naturalHeight || img.height || 0;
  if (natW <= 0 || natH <= 0) {
    throw new Error("图片尺寸异常");
  }

  const baseW = Math.min(natW, MAX_SHOT_WIDTH);
  const baseH = Math.max(1, Math.round(natH * (baseW / natW)));
  const canvas = document.createElement("canvas");
  const ctx = canvas.getContext("2d");
  if (!ctx) {
    throw new Error("浏览器不支持画布压缩");
  }

  const renderAt = (w, h, quality) => {
    canvas.width = w;
    canvas.height = h;
    ctx.fillStyle = "#ffffff";
    ctx.fillRect(0, 0, w, h);
    ctx.imageSmoothingEnabled = true;
    ctx.imageSmoothingQuality = "high";
    ctx.drawImage(img, 0, 0, w, h);
    const dataUrl = canvas.toDataURL("image/jpeg", quality);
    return { dataUrl, bytes: _dataUrlByteSize(dataUrl), width: w, height: h };
  };

  let best = null;
  for (const q of [0.84, 0.72, 0.60, 0.48, 0.38]) {
    const attempt = renderAt(baseW, baseH, q);
    best = attempt;
    if (attempt.bytes <= MAX_SHOT_BYTES) break;
  }

  if (best && best.bytes > MAX_SHOT_BYTES) {
    for (const scale of [0.82, 0.68, 0.54]) {
      const w = Math.max(320, Math.round(baseW * scale));
      const h = Math.max(1, Math.round(baseH * (w / baseW)));
      for (const q of [0.68, 0.54, 0.42]) {
        const attempt = renderAt(w, h, q);
        best = attempt;
        if (attempt.bytes <= MAX_SHOT_BYTES) break;
      }
      if (best.bytes <= MAX_SHOT_BYTES) break;
    }
  }

  if (!best || !best.dataUrl || !best.dataUrl.includes(",")) {
    throw new Error("图片压缩失败");
  }

  const b64 = best.dataUrl.split(",", 2)[1];
  return {
    b64,
    mime: "image/jpeg",
    dataUrl: best.dataUrl,
    bytes: best.bytes,
    width: best.width,
    height: best.height,
    sourceLabel,
  };
}

async function _attachImageFile(file, sourceLabel) {
  if (!file) return;
  const isImage =
    (file.type && file.type.startsWith("image/"))
    || /\.(png|jpe?g|webp|bmp|gif)$/i.test(file.name || "");
  if (!isImage) {
    _setStatusBar("warn", "<span>仅支持附带图片文件（PNG / JPG / WebP）。</span>");
    return;
  }
  _clearStatusBar();
  try {
    const shot = await _compressImageToJpeg(file, sourceLabel || (file.name ? `附图 · ${file.name}` : "已附带截图"));
    fbState.screenshot = shot;
    _syncScreenshotUI();
    showNoteUndoToast(`已附带截图（${_formatBytes(shot.bytes)}），提交时将一并发送`);
  } catch (err) {
    _setStatusBar("warn", `<span>图片处理未成功：${esc(err && err.message ? err.message : "请换一张截图重试")}</span>`);
  }
}

function _removeScreenshot() {
  fbState.screenshot = null;
  const fileInp = $("fb-shot-file");
  if (fileInp) fileInp.value = "";
  _syncScreenshotUI();
}

function _openExternalUrl(url) {
  if (!url) return;
  window.open(url, "_blank", "noopener,noreferrer");
}

function _renderFallbackErrorBar(errMsg, fallbackGithubUrl) {
  const ghUrl = fallbackGithubUrl || _buildGithubPrefillUrl();
  const discordUrl = _getDiscordUrl();
  const btns = [];
  if (ghUrl) {
    btns.push(`<button type="button" class="action-btn action-btn-sm" data-fb-act="fallback-gh">🌐 改用 GitHub 网页提交</button>`);
  }
  btns.push(`<button type="button" class="action-btn action-btn-sm" data-fb-act="fallback-discord">💬 去 Discord 发图聊</button>`);
  btns.push(`<button type="button" class="action-btn action-btn-sm" data-fb-act="retry">重试</button>`);

  _setStatusBar(
    "error",
    `<div class="fb-status-msg">暂未直投成功：${esc(errMsg || "网络波动或服务暂不可用")}</div><div class="fb-status-actions">${btns.join("")}</div>`
  );

  const bar = $("fb-status-bar");
  if (!bar) return;
  bar.querySelector('[data-fb-act="fallback-gh"]')?.addEventListener("click", () => {
    _openExternalUrl(ghUrl);
  });
  bar.querySelector('[data-fb-act="fallback-discord"]')?.addEventListener("click", () => {
    _openExternalUrl(discordUrl);
  });
  bar.querySelector('[data-fb-act="retry"]')?.addEventListener("click", () => {
    _handleSubmit();
  });
}

async function _handleSubmit() {
  if (fbState.submitting) return;
  _clearStatusBar();

  const titleVal = ($("fb-title-input")?.value || "").trim();
  const descVal = ($("fb-desc-input")?.value || "").trim();
  const noteVal = ($("fb-note-input")?.value || "").trim();
  const includeDiag = Boolean($("fb-include-diag")?.checked);

  if (!titleVal && !descVal) {
    _setStatusBar("warn", "<span>先随便写一两句再递纸条吧～</span>");
    $("fb-desc-input")?.focus();
    return;
  }

  // 离线静态快照模式或未启用直投通道：优雅跳转 GitHub 预填，绝不弹 alert
  if (!_isOnlineEffective() || !fbState.meta.worker_enabled) {
    const ghUrl = _buildGithubPrefillUrl();
    if (ghUrl) {
      _openExternalUrl(ghUrl);
      _renderSuccessView({
        via: "github",
        issue_url: ghUrl,
        submit_count: 0,
      });
    } else {
      _openExternalUrl(_getDiscordUrl());
      _renderSuccessView({
        via: "github",
        issue_url: "",
        submit_count: 0,
      });
    }
    return;
  }

  fbState.submitting = true;
  _syncOnlineAndSubmitUI();

  try {
    const payload = {
      category: fbState.category,
      title: titleVal,
      description: descVal,
      reporter_note: noteVal,
      include_diag: includeDiag,
      dashboard_view: state.view || "overview",
    };
    if (fbState.screenshot && fbState.screenshot.b64) {
      payload.screenshot_b64 = fbState.screenshot.b64;
      payload.screenshot_mime = fbState.screenshot.mime || "image/jpeg";
    }

    const res = await submitFeedback(payload);
    if (res.ok) {
      const data = res.data || {};
      if (noteVal) {
        fbState.meta.saved_reporter_note = noteVal;
      }
      if (typeof data.submit_count === "number" && data.submit_count > 0) {
        fbState.meta.submit_count = data.submit_count;
      }
      _renderSuccessView({
        via: "worker",
        issue_number: data.issue_number,
        issue_url: data.issue_url || "",
        deduplicated: Boolean(data.deduplicated),
        submit_count: Number(data.submit_count || fbState.meta.submit_count || 0),
        image_url: data.image_url || "",
        image_skipped_reason: data.image_skipped_reason || "",
      });
    } else {
      const data = res.data || {};
      _renderFallbackErrorBar(data.error || `HTTP ${res.status}`, data.fallback_github_url || "");
    }
  } catch (err) {
    _renderFallbackErrorBar(err && err.message ? err.message : "网络连接失败", "");
  } finally {
    fbState.submitting = false;
    _syncOnlineAndSubmitUI();
  }
}

function _resetFormForAnother() {
  const titleEl = $("fb-title-input");
  const descEl = $("fb-desc-input");
  if (titleEl) titleEl.value = "";
  if (descEl) descEl.value = "";
  fbState.titleExpanded = false;
  _syncTitleToggle();
  _syncCharCount();
  _removeScreenshot();
  _clearStatusBar();
  _switchModalView("form");
  requestAnimationFrame(() => $("fb-desc-input")?.focus());
}

async function _refreshMetaFromServer() {
  if (!_isHttpOrigin()) {
    fbState.serverReachable = false;
    _syncOnlineAndSubmitUI();
    return;
  }
  try {
    const meta = await fetchFeedbackMeta();
    if (!meta || !meta.ok) {
      fbState.serverReachable = false;
      _syncOnlineAndSubmitUI();
      return;
    }
    fbState.serverReachable = true;
    fbState.meta.version = String(meta.version || "");
    fbState.meta.worker_enabled = Boolean(meta.worker_enabled);
    if (meta.github_repo) fbState.meta.github_repo = String(meta.github_repo);
    if (meta.discord_url) fbState.meta.discord_url = String(meta.discord_url);
    fbState.meta.saved_reporter_note = String(meta.saved_reporter_note || "");
    fbState.meta.submit_count = Number(meta.submit_count || 0);
    fbState.meta.live_summary = meta.live_summary || null;

    const mergedCats = _mergeCategories(meta.categories);
    if (mergedCats.length) {
      fbState.categories = mergedCats;
      if (!fbState.categories.some((c) => c.key === fbState.category)) {
        fbState.category = fbState.categories[0].key;
      }
      _renderChips();
      _syncCategoryCopy();
    }

    const noteEl = $("fb-note-input");
    if (noteEl && !fbState.noteTouched && !noteEl.value.trim() && fbState.meta.saved_reporter_note) {
      noteEl.value = fbState.meta.saved_reporter_note;
    }

    _syncOnlineAndSubmitUI();
    _syncScreenshotUI();
  } catch (_) {
    fbState.serverReachable = false;
    _syncOnlineAndSubmitUI();
    _syncScreenshotUI();
  }
}

export function openFeedbackModal(opts = {}) {
  const modal = $("feedback-modal");
  if (!modal) return;
  if (!fbState.initialized) initFeedbackModal();

  const triggerEl = opts && opts.triggerEl instanceof HTMLElement
    ? opts.triggerEl
    : state.settingsDrawerOpen
      ? $("btn-settings")
      : state.liveDrawerOpen
        ? $("live-pulse-btn")
        : (document.activeElement instanceof HTMLElement ? document.activeElement : null);

  if (state.settingsDrawerOpen) hooks.closeSettingsDrawer?.();
  if (state.liveDrawerOpen) hooks.closeLiveDrawer?.();

  if (opts && opts.category && fbState.categories.some((c) => c.key === opts.category)) {
    fbState.category = opts.category;
  }

  clearTimeout(fbState.closeTimer);
  fbState.closeTimer = null;
  fbState.open = true;

  if (fbState.mode === "success") {
    _resetFormForAnother();
  } else {
    _clearStatusBar();
    _renderChips();
    _syncCategoryCopy();
    _syncTitleToggle();
    _syncScreenshotUI();
  }
  _syncOnlineAndSubmitUI();

  modal.classList.remove("hidden");
  openOverlayA11y(modal, {
    focusTarget: $("fb-desc-input"),
    triggerEl,
  });
  requestAnimationFrame(() => {
    modal.classList.add("is-open");
  });

  const noteEl = $("fb-note-input");
  if (noteEl && !fbState.noteTouched && !noteEl.value.trim() && fbState.meta.saved_reporter_note) {
    noteEl.value = fbState.meta.saved_reporter_note;
  }

  _refreshMetaFromServer();
}

export function closeFeedbackModal() {
  const modal = $("feedback-modal");
  fbState.open = false;
  if (!modal) return;
  closeOverlayA11y(modal);
  modal.classList.remove("is-open");
  $("fb-shot-zone")?.classList.remove("is-dragover");
  clearTimeout(fbState.closeTimer);
  fbState.closeTimer = setTimeout(() => {
    if (!fbState.open) modal.classList.add("hidden");
  }, 180);
}

async function _copyTextSafe(txt) {
  if (!txt) return false;
  try {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      await navigator.clipboard.writeText(txt);
      return true;
    }
  } catch (_) {}
  try {
    const ta = document.createElement("textarea");
    ta.value = txt;
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    document.execCommand("copy");
    document.body.removeChild(ta);
    return true;
  } catch (_) {
    return false;
  }
}

export function initFeedbackModal() {
  if (fbState.initialized) return;
  fbState.initialized = true;

  const modal = $("feedback-modal");
  if (!modal) return;

  _renderChips();
  _syncCategoryCopy();
  _syncTitleToggle();
  _syncScreenshotUI();
  _syncOnlineAndSubmitUI();

  $("btn-open-feedback")?.addEventListener("click", () => openFeedbackModal());
  $("btn-settings-open-feedback")?.addEventListener("click", () => openFeedbackModal());

  $("btn-fb-close")?.addEventListener("click", closeFeedbackModal);
  $("btn-fb-cancel")?.addEventListener("click", closeFeedbackModal);
  $("btn-fb-done")?.addEventListener("click", closeFeedbackModal);

  modal.addEventListener("click", (e) => {
    if (e.target === modal) closeFeedbackModal();
  });

  $("btn-fb-toggle-title")?.addEventListener("click", () => {
    fbState.titleExpanded = !fbState.titleExpanded;
    _syncTitleToggle();
    if (fbState.titleExpanded) {
      $("fb-title-input")?.focus();
    }
  });

  $("btn-fb-toggle-diag")?.addEventListener("click", () => {
    fbState.diagExpanded = !fbState.diagExpanded;
    _syncDiagPreview();
  });

  const descEl = $("fb-desc-input");
  if (descEl) {
    descEl.addEventListener("input", () => {
      _syncCharCount();
      if ($("fb-status-bar")?.classList.contains("is-warn")) {
        _clearStatusBar();
      }
    });
    descEl.addEventListener("keydown", (e) => {
      if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
        e.preventDefault();
        _handleSubmit();
      }
    });
  }

  $("fb-title-input")?.addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
      e.preventDefault();
      _handleSubmit();
    }
  });

  $("fb-note-input")?.addEventListener("input", () => {
    fbState.noteTouched = true;
  });

  // 选图 / 拖拽 / 贴图
  const fileInp = $("fb-shot-file");
  const shotZone = $("fb-shot-zone");
  const dialogEl = modal.querySelector(".fb-dialog");

  $("btn-fb-pick-shot")?.addEventListener("click", (e) => {
    e.stopPropagation();
    fileInp?.click();
  });

  shotZone?.addEventListener("click", (e) => {
    if (fbState.screenshot) return;
    if (e.target && e.target.closest("button")) return;
    fileInp?.click();
  });

  shotZone?.addEventListener("keydown", (e) => {
    if (fbState.screenshot) return;
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      fileInp?.click();
    }
  });

  fileInp?.addEventListener("change", (e) => {
    const file = e.target && e.target.files && e.target.files[0];
    if (file) {
      _attachImageFile(file, file.name ? `附图 · ${file.name}` : "已附带截图");
    }
  });

  $("btn-fb-remove-shot")?.addEventListener("click", (e) => {
    e.stopPropagation();
    _removeScreenshot();
  });

  let dragDepth = 0;
  const setDragOver = (on) => {
    shotZone?.classList.toggle("is-dragover", Boolean(on));
  };

  if (dialogEl) {
    dialogEl.addEventListener("dragenter", (e) => {
      if (!fbState.open || fbState.mode !== "form") return;
      if (e.dataTransfer && Array.from(e.dataTransfer.types || []).includes("Files")) {
        e.preventDefault();
        dragDepth += 1;
        setDragOver(true);
      }
    });
    dialogEl.addEventListener("dragover", (e) => {
      if (!fbState.open || fbState.mode !== "form") return;
      if (e.dataTransfer && Array.from(e.dataTransfer.types || []).includes("Files")) {
        e.preventDefault();
        e.dataTransfer.dropEffect = "copy";
      }
    });
    dialogEl.addEventListener("dragleave", () => {
      dragDepth = Math.max(0, dragDepth - 1);
      if (dragDepth === 0) setDragOver(false);
    });
    dialogEl.addEventListener("drop", (e) => {
      dragDepth = 0;
      setDragOver(false);
      if (!fbState.open || fbState.mode !== "form") return;
      const file = e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0];
      if (!file) return;
      e.preventDefault();
      _attachImageFile(file, file.name ? `拖入附图 · ${file.name}` : "拖入附图");
    });
  }

  // 全局 Ctrl+V 监听：仅在反馈弹窗表单态且剪贴板含图像时接管，普通文本粘贴完全放行
  window.addEventListener("paste", (e) => {
    if (!fbState.open || fbState.mode !== "form") return;
    const items = (e.clipboardData && e.clipboardData.items) || [];
    for (const it of items) {
      if (it && it.type && it.type.startsWith("image/")) {
        const blob = it.getAsFile();
        if (!blob) continue;
        e.preventDefault();
        _attachImageFile(blob, "剪贴板贴图 · JPEG");
        break;
      }
    }
  });

  // 底部辅助外链与提交
  $("btn-fb-discord-link")?.addEventListener("click", () => _openExternalUrl(_getDiscordUrl()));
  $("btn-fb-github-link")?.addEventListener("click", () => {
    const url = _buildGithubPrefillUrl();
    if (url) _openExternalUrl(url);
  });
  $("btn-fb-submit")?.addEventListener("click", _handleSubmit);

  // 页内感谢卡按钮
  $("btn-fb-copy-num")?.addEventListener("click", async () => {
    const info = fbState.lastSuccess || {};
    if (!info.issue_number) return;
    const txt = info.issue_url ? `#${info.issue_number} ${info.issue_url}` : `#${info.issue_number}`;
    const ok = await _copyTextSafe(txt);
    const btn = $("btn-fb-copy-num");
    if (ok && btn) {
      const prev = btn.textContent;
      btn.textContent = "✓ 已复制编号";
      setTimeout(() => {
        if (btn) btn.textContent = prev;
      }, 1500);
    }
  });
  $("btn-fb-open-issue")?.addEventListener("click", () => {
    const url = fbState.lastSuccess && fbState.lastSuccess.issue_url;
    if (url) _openExternalUrl(url);
  });
  $("btn-fb-open-discord")?.addEventListener("click", () => _openExternalUrl(_getDiscordUrl()));
  $("btn-fb-write-another")?.addEventListener("click", _resetFormForAnother);
}
