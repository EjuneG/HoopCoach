import { POS_ORDER, POS_LABEL, state, hooks } from "./state.js";
import { $, esc, avatarHtml, equipIcoHtml, formatEquipTier, isSnowNote, renderScenarioFactorBadge, stripLeadingFactorFromHighlights, noteTierName, noteTierBadgeHtml, noteTierTextColor, showNoteUndoToast, swapContentSmoothly, bindImeSafeInput, showInlineConfirm } from "./utils.js";
import { loadCoreData } from "./api.js";
import {
  consumeFreshRainbowNotes,
  flashHoloElement,
} from "./celebrations.js";

let _equipLivePollSeq = 0;
let _equipLivePollInFlight = false;
let _noteLivePollSeq = 0;
let _noteLivePollInFlight = false;

export function renderEquipLiveScanBarHtml(d) {
  if (!d || state.equipLiveScan.dismissed) return "";
  if (!d.active && !d.phase_hint) return "";
  const st = d.phase_state || (d.active ? "scanning" : "idle");
  const title = d.active
    ? (d.reached_sr_boundary ? "已到 SR 边界，正在核销入库…" : "正在跟拍游戏器材库…")
    : (st === "done" ? (d.authoritative_sweep ? "器材库完整盘点完成" : "器材库增量保存完成") : "器材库跟拍已停止");
  const cards = Array.isArray(d.cards) ? d.cards : [];
  const sortedCards = [...cards].sort((a, b) => (b.is_new ? 1 : 0) - (a.is_new ? 1 : 0));
  const chipsHtml = sortedCards.length
    ? `<div class="live-scan-chips">${sortedCards.slice(0, 24).map((c) => {
        const awTxt = Number(c.awake_level || 0) > 0 ? ` ${c.awake_level}觉` : "";
        const newTag = c.is_new ? "+新 " : "";
        return `<span class="live-scan-card-chip ${c.is_new ? "is-new" : ""}">${esc(newTag + c.name)} Lv.${Number(c.level || 50)}${esc(awTxt)}</span>`;
      }).join("")}${sortedCards.length > 24 ? `<span class="live-scan-card-chip">…共 ${sortedCards.length} 张</span>` : ""}</div>`
    : "";
  return `
    <div class="live-scan-bar state-${esc(st)}">
      <div class="live-scan-top">
        <div class="live-scan-title">
          <span class="live-scan-dot" aria-hidden="true"></span>
          <span>${esc(title)}</span>
          <span class="live-scan-metrics">
            <span class="live-scan-metric-chip">已扫 ${Number(d.frames_processed || 0)} 帧</span>
            <span class="live-scan-metric-chip">识别 SSR ${Number(d.ssr_count || 0)} 张</span>
            ${Number(d.new_count || 0) > 0 ? `<span class="live-scan-metric-chip is-new">+${Number(d.new_count)} 新卡</span>` : ""}
            ${d.reached_sr_boundary ? '<span class="live-scan-metric-chip is-new">已过 SR 边界</span>' : ""}
            <span class="live-scan-metric-chip">${Number(d.elapsed_sec || 0).toFixed(0)}s</span>
          </span>
        </div>
        ${!d.active ? '<button type="button" class="live-scan-close" id="btn-equip-live-bar-close" title="关闭提示" aria-label="关闭提示">×</button>' : ""}
      </div>
      <div class="live-scan-hint">${esc(d.phase_hint || "")}</div>
      ${chipsHtml}
    </div>
  `;
}

export function syncEquipLiveScanDom() {
  const slot = $("equip-live-scan-bar-slot");
  if (slot) {
    slot.innerHTML = renderEquipLiveScanBarHtml(state.equipLiveScan.data);
    const closeBtn = $("btn-equip-live-bar-close");
    if (closeBtn) {
      closeBtn.addEventListener("click", () => {
        state.equipLiveScan.dismissed = true;
        syncEquipLiveScanDom();
      });
    }
  }
  const btn = $("btn-equip-visual-capture");
  if (btn) {
    const committing = Boolean(
      state.equipLiveScan.active
      && state.equipLiveScan.data
      && (state.equipLiveScan.data.finalizing || state.equipLiveScan.data.phase_state === "committing")
    );
    if (committing) {
      btn.textContent = "⏳ 保存中...";
      btn.disabled = true;
      btn.classList.add("is-live-recording");
      btn.classList.remove("action-btn-primary");
    } else if (state.equipLiveScan.active) {
      btn.textContent = "⏹ 停止并保存";
      btn.disabled = false;
      btn.classList.add("is-live-recording");
      btn.classList.remove("action-btn-primary");
    } else {
      btn.textContent = "📷 跟拍对齐";
      btn.disabled = false;
      btn.classList.remove("is-live-recording");
      btn.classList.add("action-btn-primary");
    }
  }
}

export function _clearEquipLiveTimer() {
  if (state.equipLiveScan.timer) {
    clearInterval(state.equipLiveScan.timer);
    state.equipLiveScan.timer = null;
  }
}

export async function _pollEquipLiveScan() {
  if (_equipLivePollInFlight) return;
  const seq = _equipLivePollSeq;
  _equipLivePollInFlight = true;
  try {
    const resp = await fetch("/api/equips/live-scan/status", { cache: "no-store" });
    const data = await resp.json().catch(() => null);
    if (seq !== _equipLivePollSeq) return;
    if (!data || !data.ok) return;
    const wasActive = state.equipLiveScan.active;
    const isStillRunning = Boolean(data.active || data.finalizing);
    state.equipLiveScan.data = data;
    state.equipLiveScan.active = isStillRunning;
    syncEquipLiveScanDom();
    if (wasActive && !isStillRunning) {
      _clearEquipLiveTimer();
      await loadCoreData({ refreshPlanner: true, syncMeta: data.sync_meta });
      showNoteUndoToast(data.phase_hint || `器材库跟拍完成，共识别 ${data.ssr_count || 0} 张 SSR`);
    }
  } catch (_) {
  } finally {
    _equipLivePollInFlight = false;
  }
}

export async function toggleEquipLiveScan() {
  if (state.equipLiveScan.active) {
    _equipLivePollSeq += 1;
    _clearEquipLiveTimer();
    state.equipLiveScan.data = {
      ...(state.equipLiveScan.data || {}),
      active: true,
      finalizing: true,
      phase_state: "committing",
      phase_hint: "正在核销并保存器材库，请稍候…",
    };
    syncEquipLiveScanDom();
    try {
      const resp = await fetch("/api/equips/live-scan/stop", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ commit: true }),
      });
      const data = await resp.json().catch(() => ({}));
      const isStillRunning = Boolean(data && data.ok && (data.active || data.finalizing));
      state.equipLiveScan.data = data && data.ok ? data : state.equipLiveScan.data;
      state.equipLiveScan.active = isStillRunning;
      state.equipLiveScan.dismissed = false;
      syncEquipLiveScanDom();
      if (isStillRunning) {
        if (!state.equipLiveScan.timer) {
          state.equipLiveScan.timer = setInterval(_pollEquipLiveScan, 550);
        }
        return;
      }
      await loadCoreData({ refreshPlanner: true, syncMeta: data && data.sync_meta });
      showNoteUndoToast((data && data.phase_hint) || "已停止器材库跟拍并保存");
    } catch (err) {
      state.equipLiveScan.active = false;
      syncEquipLiveScanDom();
      showNoteUndoToast("停止跟拍失败：" + (err && err.message ? err.message : err));
    }
    return;
  }
  try {
    _equipLivePollSeq += 1;
    state.equipLiveScan.dismissed = false;
    const resp = await fetch("/api/equips/live-scan/start", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ interval_sec: 0.2 }),
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok || !data || !data.ok) {
      showNoteUndoToast((data && data.error) || "无法启动器材库跟拍");
      return;
    }
    state.equipLiveScan.active = Boolean(data.active || data.finalizing);
    state.equipLiveScan.data = data;
    syncEquipLiveScanDom();
    _clearEquipLiveTimer();
    if (state.equipLiveScan.active) {
      state.equipLiveScan.timer = setInterval(_pollEquipLiveScan, 550);
    }
  } catch (err) {
    showNoteUndoToast("启动器材库跟拍失败：" + (err && err.message ? err.message : err));
  }
}

export function renderNoteLiveScanBarHtml(d) {
  if (!d || state.noteLiveScan.dismissed) return "";
  if (!d.active && !d.phase_hint) return "";
  const st = d.phase_state || (d.active ? "scanning" : "idle");
  const viewTag = d.active_view_label ? `（${d.active_view_label}）` : "";
  const title = d.active
    ? `正在跟拍游戏笔记${viewTag}…`
    : (st === "done" ? "笔记跟拍已保存入库" : "笔记跟拍已停止");
  const lights = d.three_lights || {};
  const lightHtml = ["own", "friend", "guild"].map((bk) => {
    const info = lights[bk] || {};
    const dot = info.light === "green" ? "🟢" : (info.light === "yellow" ? "🟡" : "⚪");
    const lb = info.label || ({ own: "我的", friend: "好友", guild: "协会" }[bk]);
    const cnt = Number(info.count || (d.counts && d.counts[bk]) || 0);
    return `<span class="live-scan-metric-chip ${info.light === "green" ? "is-new" : ""}">${dot} ${esc(lb)} ${cnt}</span>`;
  }).join("");
  const rainbowCnt = Number(d.rainbow_count || (d.tier_counts && d.tier_counts.rainbow) || 0);
  const redCnt = Number(d.red_count || (d.tier_counts && d.tier_counts.red) || 0);
  const goldCnt = Number(d.gold_count || (d.tier_counts && d.tier_counts.gold) || 0);
  const scanMinRank = [5, 6, 7].includes(Number(d.min_rank)) ? Number(d.min_rank) : Number(state.noteScanMinRank || 6);
  const tierSummaryParts = [`彩 ${rainbowCnt}`];
  if (scanMinRank <= 6 || redCnt > 0) tierSummaryParts.push(`红 ${redCnt}`);
  if (scanMinRank <= 5 || goldCnt > 0) tierSummaryParts.push(`金 ${goldCnt}`);
  const tierChipHtml = `<span class="live-scan-metric-chip is-new">${esc(tierSummaryParts.join(" · "))}</span>`;
  const recents = Array.isArray(d.recent_cards) ? d.recent_cards : [];
  const shownRecents = recents.slice(0, 14);
  const hiddenCnt = Math.max(0, Number(d.total_cards || recents.length) - shownRecents.length);
  const chipsHtml = shownRecents.length
    ? `<div class="live-scan-chips">${shownRecents.map((c) => {
        const tierLbl = noteTierName(c.rank);
        const rk = tierLbl ? `${tierLbl} ` : "";
        const rawFr = String(c.friend || "");
        const shortFr = rawFr.startsWith("v_nick_") ? `指纹#${rawFr.slice(7, 11)}` : rawFr;
        const fr = shortFr ? ` [${shortFr}]` : (c.bucket !== "own" ? ` [${c.bucket_label}]` : "");
        const tip = rawFr ? ` title="${esc(`${c.actor_name} ${rk}${Number(c.score || 0)} · ${rawFr}`)}"` : "";
        return `<span class="live-scan-card-chip"${tip}>${esc(c.actor_name)} ${esc(rk)}${Number(c.score || 0)}${esc(fr)}</span>`;
      }).join("")}${hiddenCnt > 0 ? `<span class="live-scan-card-chip" style="opacity:0.72">… 另有 ${hiddenCnt} 张已入列</span>` : ""}</div>`
    : "";
  return `
    <div class="live-scan-bar state-${esc(st)}">
      <div class="live-scan-top">
        <div class="live-scan-title">
          <span class="live-scan-dot" aria-hidden="true"></span>
          <span>${esc(title)}</span>
          <span class="live-scan-metrics">
            ${tierChipHtml}
            <span class="live-scan-metric-chip">已扫 ${Number(d.frames_processed || 0)} 帧</span>
            ${lightHtml}
            <span class="live-scan-metric-chip">${Number(d.elapsed_sec || 0).toFixed(0)}s</span>
          </span>
        </div>
        ${!d.active ? '<button type="button" class="live-scan-close" id="btn-note-live-bar-close" title="关闭提示" aria-label="关闭提示">×</button>' : ""}
      </div>
      <div class="live-scan-hint">${esc(d.phase_hint || "")}</div>
      ${chipsHtml}
    </div>
  `;
}

export function syncNoteLiveScanDom() {
  const slot = $("note-live-scan-bar-slot");
  if (slot) {
    slot.innerHTML = renderNoteLiveScanBarHtml(state.noteLiveScan.data);
    const closeBtn = $("btn-note-live-bar-close");
    if (closeBtn) {
      closeBtn.addEventListener("click", () => {
        state.noteLiveScan.dismissed = true;
        syncNoteLiveScanDom();
      });
    }
  }
  const btn = $("btn-note-visual-capture");
  if (btn) {
    const committing = Boolean(
      state.noteLiveScan.active
      && state.noteLiveScan.data
      && (state.noteLiveScan.data.finalizing || state.noteLiveScan.data.phase_state === "committing")
    );
    if (committing) {
      btn.textContent = "⏳ 保存中...";
      btn.disabled = true;
      btn.classList.add("is-live-recording");
      btn.classList.remove("action-btn-primary");
    } else if (state.noteLiveScan.active) {
      btn.textContent = "⏹ 停止并保存";
      btn.disabled = false;
      btn.classList.add("is-live-recording");
      btn.classList.remove("action-btn-primary");
    } else {
      btn.textContent = "📷 跟拍对齐";
      btn.disabled = false;
      btn.classList.remove("is-live-recording");
      btn.classList.add("action-btn-primary");
    }
  }
  const tierGroup = $("note-scan-tier-group");
  if (tierGroup) {
    const mr = [5, 6, 7].includes(Number(state.noteScanMinRank)) ? Number(state.noteScanMinRank) : 6;
    tierGroup.querySelectorAll(".note-tier-toggle[data-tier]").forEach((el) => {
      const t = el.dataset.tier;
      if (t === "red") {
        el.classList.toggle("is-on", mr <= 6);
        el.setAttribute("aria-pressed", mr <= 6 ? "true" : "false");
        el.disabled = !!state.noteLiveScan.active;
      } else if (t === "gold") {
        el.classList.toggle("is-on", mr <= 5);
        el.setAttribute("aria-pressed", mr <= 5 ? "true" : "false");
        el.disabled = !!state.noteLiveScan.active;
      }
    });
  }
}

export function playFreshRainbowNoteCelebrationIfVisible() {
  if (state.view !== "box" || state.boxSubTab !== "own_notes" || document.visibilityState === "hidden") return;
  const host = $("box-sub-content");
  if (!host || host.offsetParent === null) return;
  const rows = Array.from(host.querySelectorAll("tr.note-row-rainbow[data-note-id]"));
  if (!rows.length) return;
  const ids = rows.map((tr) => tr.dataset.noteId || "").filter(Boolean);
  const freshItems = consumeFreshRainbowNotes(ids);
  if (!freshItems.length) return;
  freshItems.forEach((item, idx) => {
    const tr = rows.find((r) => r.dataset.noteId === String(item.note_id || ""));
    if (!tr) return;
    const fire = () => {
      if (!document.body.contains(tr) || tr.offsetParent === null) return;
      flashHoloElement(tr, true);
    };
    if (idx === 0) {
      requestAnimationFrame(fire);
    } else {
      setTimeout(fire, idx * 160);
    }
  });
}

export function _clearNoteLiveTimer() {
  if (state.noteLiveScan.timer) {
    clearInterval(state.noteLiveScan.timer);
    state.noteLiveScan.timer = null;
  }
}

export async function _pollNoteLiveScan() {
  if (_noteLivePollInFlight) return;
  const seq = _noteLivePollSeq;
  _noteLivePollInFlight = true;
  try {
    const resp = await fetch("/api/notes/live-scan/status", { cache: "no-store" });
    const data = await resp.json().catch(() => null);
    if (seq !== _noteLivePollSeq) return;
    if (!data || !data.ok) return;
    const wasActive = state.noteLiveScan.active;
    const isStillRunning = Boolean(data.active || data.finalizing);
    state.noteLiveScan.data = data;
    state.noteLiveScan.active = isStillRunning;
    syncNoteLiveScanDom();
    if (wasActive && !isStillRunning) {
      _clearNoteLiveTimer();
      await loadCoreData({ refreshPlanner: true, syncMeta: data.sync_meta });
      showNoteUndoToast(data.phase_hint || `笔记跟拍完成，共识别 ${data.total_cards || 0} 本`);
    }
  } catch (_) {
  } finally {
    _noteLivePollInFlight = false;
  }
}

export async function toggleNoteLiveScan() {
  if (state.noteLiveScan.active) {
    _noteLivePollSeq += 1;
    _clearNoteLiveTimer();
    state.noteLiveScan.data = {
      ...(state.noteLiveScan.data || {}),
      active: true,
      finalizing: true,
      phase_state: "committing",
      phase_hint: "正在精读词条并保存入库，请稍候…",
    };
    syncNoteLiveScanDom();
    try {
      const resp = await fetch("/api/notes/live-scan/stop", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ commit: true }),
      });
      const data = await resp.json().catch(() => ({}));
      const isStillRunning = Boolean(data && data.ok && (data.active || data.finalizing));
      state.noteLiveScan.data = data && data.ok ? data : state.noteLiveScan.data;
      state.noteLiveScan.active = isStillRunning;
      state.noteLiveScan.dismissed = false;
      syncNoteLiveScanDom();
      if (isStillRunning) {
        if (!state.noteLiveScan.timer) {
          state.noteLiveScan.timer = setInterval(_pollNoteLiveScan, 450);
        }
        return;
      }
      await loadCoreData({ refreshPlanner: true, syncMeta: data && data.sync_meta });
      showNoteUndoToast((data && data.phase_hint) || "已停止笔记跟拍并保存");
    } catch (err) {
      state.noteLiveScan.active = false;
      syncNoteLiveScanDom();
      showNoteUndoToast("停止笔记跟拍失败：" + (err && err.message ? err.message : err));
    }
    return;
  }
  try {
    _noteLivePollSeq += 1;
    state.noteLiveScan.dismissed = false;
    const minRank = [5, 6, 7].includes(Number(state.noteScanMinRank)) ? Number(state.noteScanMinRank) : 6;
    const resp = await fetch("/api/notes/live-scan/start", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ view_type: "auto", interval_sec: 0.15, min_rank: minRank }),
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok || !data || !data.ok) {
      showNoteUndoToast((data && data.error) || "无法启动笔记跟拍");
      return;
    }
    state.noteLiveScan.active = Boolean(data.active || data.finalizing);
    state.noteLiveScan.data = data;
    syncNoteLiveScanDom();
    _clearNoteLiveTimer();
    if (state.noteLiveScan.active) {
      state.noteLiveScan.timer = setInterval(_pollNoteLiveScan, 450);
    }
  } catch (err) {
    showNoteUndoToast("启动笔记跟拍失败：" + (err && err.message ? err.message : err));
  }
}

export function renderBoxSubTab(opts = {}) {
  const host = $("box-sub-body");
  if (!state.box || !host) return;
  if (opts && opts.animate) {
    swapContentSmoothly(host, () => _renderBoxSubTabContent(), { animateHeight: true, fade: true });
  } else {
    _renderBoxSubTabContent();
  }
}

function _renderBoxSubTabContent() {
  const box = state.box;
  if (!box) return;
  const host = $("box-sub-body");
  const tab = state.boxSubTab;
  const kw = state.boxSearch.trim().toLowerCase();
  const snowBtn = $("btn-box-only-snow");
  if (snowBtn) {
    const isNoteListTab = tab === "own_notes" || tab === "bor_notes";
    snowBtn.classList.toggle("hidden", !isNoteListTab);
    snowBtn.classList.toggle("active", Boolean(state.boxOnlySnow));
    snowBtn.setAttribute("aria-pressed", state.boxOnlySnow ? "true" : "false");
  }

  if (tab === "gap") {
    const hasOwnedAny = box.characters.some((c) => c.owned);
    const visibleChars = box.characters.filter((c) => {
      if (hasOwnedAny && !c.owned) return false;
      if (!kw) return true;
      const compatChar = hooks.getCompatChar?.(c.id);
      if (compatChar && hooks.charMatchesQuery?.(compatChar, kw)) return true;
      return `${c.short_name} ${c.show_name} ${c.pos}`.toLowerCase().includes(kw);
    });
    if (!visibleChars.length) {
      host.innerHTML = '<div class="empty-state">未找到匹配的角色</div>';
      return;
    }
    const headHint = !hasOwnedAny
      ? '<div class="panel-sub" style="margin-bottom:10px">◆ 暂未同步个人角色与笔记池，以下展示全图鉴角色；点击任意角色即可在上方查看通用笔记与毕业器材配装</div>'
      : "";
    host.innerHTML = headHint + POS_ORDER.map((pos) => {
      const items = visibleChars.filter((c) => c.pos === pos).sort((a, b) => b.best_rank - a.best_rank);
      if (!items.length) return "";
      return `
        <div class="gap-pos-group">
          <div class="gap-pos-label">${POS_LABEL[pos]}（${hasOwnedAny ? `${items.filter((x) => x.has_rainbow_note).length}/${items.length} 有彩笔记` : `共 ${items.length} 人`}）</div>
          <div class="gap-grid">
            ${items.map((c) => `
              <div class="gap-card ${c.has_rainbow_note ? "has-rainbow" : c.own_note_count ? "" : "no-note"} ${Number(c.id) === Number(state.plannerCharId) ? "is-active" : ""}" data-cid="${c.id}">
                ${avatarHtml(c.head, c.short_name)}
                <div style="min-width:0;flex:1">
                  <div style="font-weight:600;font-size:13px;display:flex;align-items:center;gap:5px;flex-wrap:wrap">
                    <span>${esc(c.short_name)}</span>
                  </div>
                  <div style="font-size:11px;color:var(--text-muted)">
                    ${c.has_rainbow_note ? `<span style="color:${noteTierTextColor(7)};font-weight:700">彩 ${c.best_own_note_score}</span>` :
                      c.best_own_note_rank ? `<span style="color:${noteTierTextColor(c.best_own_note_rank)};font-weight:600">${esc(noteTierName(c.best_own_note_rank))} ${c.best_own_note_score}</span>` : "点击查通用配装"}
                  </div>
                  <div style="font-size:11px;color:var(--text-dim)">最高分 ${c.best_rank || "—"}</div>
                </div>
              </div>
            `).join("")}
          </div>
        </div>
      `;
    }).join("");

    host.querySelectorAll(".gap-card[data-cid]").forEach((el) => {
      el.addEventListener("click", () => {
        const cid = Number(el.dataset.cid);
        if (el.classList.contains("has-rainbow")) {
          flashHoloElement(el, false);
        }
        if (cid) hooks.openPlannerForChar?.(cid, { manual: true, scrollTop: true });
      });
    });
    return;
  }

  if (tab === "own_notes" || tab === "bor_notes") {
    const src = tab === "own_notes" ? box.own_notes : box.borrowed_notes;
    const filtered = src
      .filter((n) => {
        if (state.boxOnlySnow && !isSnowNote(n)) return false;
        if (!kw) return true;
        const tierLbl = noteTierName(n.rank);
        const spLbl = n.sp_kind === "snow_exp" ? "雪原 踏雪游龙" : (n.sp_kind === "superpower" ? "超能力 旧赛季" : "");
        return `${n.actor_name} ${n.friend} ${n.highlights} ${spLbl} ${tierLbl} ${n.rank}阶 ${n.score}`.toLowerCase().includes(kw);
      })
      .sort((a, b) => (isSnowNote(b) ? 1 : 0) - (isSnowNote(a) ? 1 : 0));

    const buckets = box.note_buckets || {};
    const formatShortDate = (dateStr) => {
      const s = String(dateStr || "").trim();
      return /^\d{4}-\d{2}-\d{2}/.test(s) ? s.slice(5, 10) : s;
    };
    const renderBucketLight = (key, fallbackLabel) => {
      const b = buckets[key] || {};
      const cnt = Number(b.count || 0);
      const sweepDate = String(b.last_sweep_date || "").trim();
      const shortDate = formatShortDate(sweepDate);
      const subText = shortDate ? `· ${shortDate}` : "· 日志同步";
      const tip = sweepDate
        ? `${fallbackLabel}笔记：共 ${cnt} 本 · 上次跟拍 ${sweepDate}（需要更新时点右侧「跟拍对齐」）`
        : `${fallbackLabel}笔记：共 ${cnt} 本 · 当前由游戏日志自动同步（需要全量盘点时点右侧「跟拍对齐」）`;
      return `<span class="note-bucket-pill" title="${esc(tip)}">${esc(b.label || fallbackLabel)} <strong>${cnt}</strong><span class="asset-pill-sub">${esc(subText)}</span></span>`;
    };

    const runVisualNoteScan = async (payload, pendingLabel) => {
      showNoteUndoToast(pendingLabel || "正在本地识别笔记截图…");
      try {
        const resp = await fetch("/api/notes/visual-scan", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
        const data = await resp.json().catch(() => ({}));
        if (!resp.ok || !data || !data.ok) {
          showNoteUndoToast((data && data.error) ? `识图未命中：${data.error}` : "笔记截图识别失败");
          return false;
        }
        const cards = (data.frame && data.frame.cards) || [];
        const bucketName = ({ own: "我的", friend: "好友", guild: "协会" }[data.bucket]) || "笔记";
        await loadCoreData({ refreshPlanner: true, syncMeta: data.sync_meta });
        showNoteUndoToast(`已识别 ${cards.length} 本【${bucketName}】笔记并写入本地池`);
        return true;
      } catch (err) {
        showNoteUndoToast("识图失败：" + (err && err.message ? err.message : err));
        return false;
      }
    };
    state._runVisualNoteScan = runVisualNoteScan;

    const curScanMinRank = [5, 6, 7].includes(Number(state.noteScanMinRank)) ? Number(state.noteScanMinRank) : 6;
    const redOn = curScanMinRank <= 6;
    const goldOn = curScanMinRank <= 5;
    const captureTip = curScanMinRank >= 7
      ? "切回游戏按【品质排序(降序)】滑至露出红卡自动完成（仅录彩笔记）"
      : (curScanMinRank <= 5
        ? "切回游戏按【品质排序(降序)】滑至露出紫卡自动完成（录彩+红+金）"
        : "切回游戏按【品质排序(降序)】滑至露出金卡自动完成（默认录彩+红）");

    const noteToolbarHtml = `
      <div class="asset-sync-toolbar">
        <div class="asset-status-group">
          ${renderBucketLight("own", "我的")}
          ${renderBucketLight("friend", "好友")}
          ${renderBucketLight("guild", "协会")}
        </div>
        ${state.online ? `
          <div class="asset-action-group">
            <div class="note-scan-tier-group" id="note-scan-tier-group" role="group" aria-label="跟拍收录品质">
              <span class="note-scan-tier-prefix">录</span>
              <button type="button" class="note-tier-toggle tier-rainbow is-on" data-tier="rainbow" aria-pressed="true" title="彩笔记始终收录">彩</button>
              <button type="button" class="note-tier-toggle tier-red ${redOn ? "is-on" : ""}" data-tier="red" aria-pressed="${redOn ? "true" : "false"}" ${state.noteLiveScan.active ? "disabled" : ""} title="点击切换是否收录红笔记（去掉红即仅录彩）">红</button>
              <button type="button" class="note-tier-toggle tier-gold ${goldOn ? "is-on" : ""}" data-tier="gold" aria-pressed="${goldOn ? "true" : "false"}" ${state.noteLiveScan.active ? "disabled" : ""} title="点击切换是否收录金笔记（新手/过渡期推荐开启）">金</button>
            </div>
            <button type="button" id="btn-note-visual-capture" class="action-btn action-btn-sm ${state.noteLiveScan.active ? "is-live-recording" : "action-btn-primary"}" title="${esc(captureTip)}">${state.noteLiveScan.active ? "⏹ 停止并保存" : "📷 跟拍对齐"}</button>
            <button type="button" id="btn-note-visual-upload" class="action-btn action-btn-sm" title="选择笔记截图，或在此页直接按 Ctrl+V 贴图识别">📸 传图</button>
            <button type="button" id="btn-note-visual-clear" class="action-btn action-btn-sm action-btn-ghost" title="清空当前分类视觉临时记录（v_*）以便干净重扫；游戏日志真值 100% 保留">🧹 重置</button>
            <input type="file" id="inp-note-visual-file" accept="image/*" style="display:none" />
          </div>
        ` : ""}
      </div>
      <div id="note-live-scan-bar-slot"></div>
    `;

    const bindNoteToolbar = () => {
      const tierGroup = $("note-scan-tier-group");
      if (tierGroup) {
        const applyScanMinRank = async (nextRank) => {
          const clamped = [5, 6, 7].includes(Number(nextRank)) ? Number(nextRank) : 6;
          if (clamped === state.noteScanMinRank) return;
          const prevRank = state.noteScanMinRank;
          state.noteScanMinRank = clamped;
          if (state.box) state.box.note_scan_min_rank = clamped;
          syncNoteLiveScanDom();
          const capBtnNow = $("btn-note-visual-capture");
          if (capBtnNow) {
            capBtnNow.title = clamped >= 7
              ? "切回游戏按【品质排序(降序)】滑至露出红卡自动完成（仅录彩笔记）"
              : (clamped <= 5
                ? "切回游戏按【品质排序(降序)】滑至露出紫卡自动完成（录彩+红+金）"
                : "切回游戏按【品质排序(降序)】滑至露出金卡自动完成（默认录彩+红）");
          }
          try {
            const resp = await fetch("/api/hud-config", {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ note_scan_min_rank: clamped }),
            });
            const data = await resp.json().catch(() => ({}));
            if (!resp.ok || !data || !data.ok) {
              throw new Error((data && data.error) || `HTTP ${resp.status}`);
            }
            const lbl = clamped >= 7 ? "仅彩（露红卡自动停）" : (clamped <= 5 ? "彩+红+金（露紫卡自动停）" : "彩+红（露金卡自动停）");
            showNoteUndoToast(`跟拍已切换为【${lbl}】`);
          } catch (err) {
            state.noteScanMinRank = prevRank;
            if (state.box) state.box.note_scan_min_rank = prevRank;
            syncNoteLiveScanDom();
            showNoteUndoToast("保存跟拍品质偏好失败：" + (err && err.message ? err.message : err));
          }
        };
        tierGroup.querySelectorAll(".note-tier-toggle[data-tier]").forEach((btn) => {
          btn.addEventListener("click", () => {
            if (state.noteLiveScan.active) return;
            const tier = btn.dataset.tier;
            const cur = [5, 6, 7].includes(Number(state.noteScanMinRank)) ? Number(state.noteScanMinRank) : 6;
            if (tier === "red") {
              applyScanMinRank(cur <= 6 ? 7 : 6);
            } else if (tier === "gold") {
              applyScanMinRank(cur <= 5 ? 6 : 5);
            }
          });
        });
      }
      const capBtn = $("btn-note-visual-capture");
      if (capBtn) {
        capBtn.addEventListener("click", async () => {
          capBtn.disabled = true;
          try {
            await toggleNoteLiveScan();
          } finally {
            capBtn.disabled = false;
          }
        });
      }
      syncNoteLiveScanDom();
      const upBtn = $("btn-note-visual-upload");
      const upInp = $("inp-note-visual-file");
      if (upBtn && upInp) {
        upBtn.addEventListener("click", () => upInp.click());
        upInp.addEventListener("change", () => {
          const file = upInp.files && upInp.files[0];
          if (!file) return;
          const reader = new FileReader();
          reader.onload = () => {
            if (typeof reader.result === "string") {
              runVisualNoteScan({ image_b64: reader.result }, "正在识别上传的笔记截图…");
            }
          };
          reader.readAsDataURL(file);
          upInp.value = "";
        });
      }
      const clrBtn = $("btn-note-visual-clear");
      if (clrBtn) {
        clrBtn.addEventListener("click", async () => {
          const targetBucket = tab === "bor_notes" ? "borrow" : "own";
          const bucketLabel = tab === "bor_notes" ? "好友/协会借用" : "自有";
          const confirmed = await showInlineConfirm({
            title: `清空【${bucketLabel}】视觉扫描记录`,
            message: "仅清除视觉跟拍入库的临时笔记（v_*），所有游戏日志真值笔记 100% 完整保留。清空后可直接重新跟拍重建。",
            confirmLabel: "确认清空",
            cancelLabel: "取消",
            danger: true,
            triggerEl: clrBtn,
          });
          if (!confirmed) {
            return;
          }
          clrBtn.disabled = true;
          try {
            const resp = await fetch("/api/notes/clear-visual", {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ bucket: targetBucket }),
            });
            const data = await resp.json().catch(() => ({}));
            if (!resp.ok || !data || !data.ok) {
              showNoteUndoToast((data && data.error) ? `清空失败：${data.error}` : "清空视觉记录失败");
              return;
            }
            await loadCoreData({ refreshPlanner: true, syncMeta: data.sync_meta });
            const nDel = Number(data.total_removed || 0);
            showNoteUndoToast(nDel > 0 ? `已清空 ${nDel} 条${bucketLabel}视觉笔记（日志真值完好保留），可直接重扫` : `当前没有可清理的${bucketLabel}视觉笔记`);
          } catch (err) {
            showNoteUndoToast("清空视觉记录失败：" + (err && err.message ? err.message : err));
          } finally {
            clrBtn.disabled = false;
          }
        });
      }
    };

    if (!filtered.length) {
      host.innerHTML = noteToolbarHtml + `<div class="empty-state">${src.length ? "当前搜索无匹配笔记" : "暂未同步个人笔记数据；可点击上方按钮识图入库，或在配对器查看通用搭档参考"}</div>`;
      bindNoteToolbar();
      return;
    }
    const formatOriginCell = (n) => {
      const origin = n.origin || ((String(n.note_id || "").startsWith("v_") || String(n.last_seen || "").startsWith("visual")) ? "visual" : (n.last_seen === "manual_confirmed" ? "manual" : "log"));
      const rawSeen = String(n.last_seen || "");
      let dt = n.synced_date || "";
      if (!dt) {
        const m = rawSeen.match(/(\d{2})[_-](\d{2})/);
        if (m) dt = `${m[1]}-${m[2]}`;
      }
      const label = origin === "visual"
        ? (dt ? `视觉 ${dt}` : "视觉")
        : (origin === "manual" ? "手动" : (dt ? `日志 ${dt}` : "日志"));
      const tip = origin === "visual"
        ? `来源：视觉扫描缓存 (${rawSeen || "—"})`
        : (origin === "manual" ? "来源：手动配置" : `来源：游戏日志 (${rawSeen || "—"})`);
      return `<span class="note-origin-tag origin-${esc(origin)}" title="${esc(tip)}"><span class="note-origin-dot" aria-hidden="true"></span>${esc(label)}</span>`;
    };
    const formatBorrowFriendCell = (n) => {
      const srcs = Array.isArray(n.borrow_sources) ? n.borrow_sources : [];
      const hasF = srcs.includes("friend");
      const hasG = srcs.includes("guild");
      const srcTag = hasF && hasG ? "好友/协会" : (hasG ? "协会" : (hasF ? "好友" : ""));
      const srcCls = hasG && !hasF ? "badge badge-borrow-guild" : "badge";
      const rawFr = String(n.friend || "").trim();
      const isFp = rawFr.startsWith("v_nick_");
      const dispFr = isFp ? `待识名#${rawFr.slice(7, 11)}` : (rawFr || "好友");
      const tipAttr = isFp
        ? ` title="${esc(`视觉指纹槽位 (${rawFr})：当前环境未识出昵称文本，重扫或借卡上场一次后自动替换为真名`)}"`
        : "";
      return `<span class="badge ${isFp ? "badge-muted" : "badge-gold"}"${tipAttr}>${esc(dispFr)}</span>${srcTag ? ` <span class="${srcCls}">${esc(srcTag)}</span>` : ""}`;
    };
    const archiveTip = tab === "bor_notes" ? "标记好友已换下并归档" : "标记已分解/不再使用并归档";
    host.innerHTML = noteToolbarHtml + `
      <div class="table-wrap">
        <table class="data-table">
          <thead>
            <tr><th>球员</th><th>品质</th><th>总分</th>${tab === "bor_notes" ? "<th>好友</th>" : ""}<th>词条亮点</th><th>来源</th><th>操作</th></tr>
          </thead>
          <tbody>
            ${filtered.slice(0, 60).map((n) => {
              const isRainbow = Number(n.rank || 0) >= 7;
              const factorBadge = renderScenarioFactorBadge(n.sp_kind, n.sp_star, { compact: true });
              const cleanHl = stripLeadingFactorFromHighlights(n.highlights, n.sp_kind);
              const hlCellHtml = factorBadge
                ? `<span style="display:inline-flex;align-items:center;gap:5px;flex-wrap:wrap">${factorBadge}${cleanHl ? `<span>${esc(cleanHl)}</span>` : ""}</span>`
                : esc(n.highlights || "—");
              return `
              <tr class="${isRainbow ? "note-row-rainbow" : ""}" data-note-id="${esc(n.note_id)}" data-aid="${Number(n.actor_id || 0)}">
                <td style="display:flex;align-items:center;gap:8px">${avatarHtml(n.head, n.actor_name, "avatar-sm")}<strong>${esc(n.actor_name)}</strong> <span style="color:var(--text-dim)">${esc(n.pos)}</span></td>
                <td class="${isRainbow ? "note-tier-holo-cell" : ""}">${noteTierBadgeHtml(n.rank) || '<span class="badge badge-muted">—</span>'}</td>
                <td style="font-weight:700">${n.score}</td>
                ${tab === "bor_notes" ? `<td>${formatBorrowFriendCell(n)}</td>` : ""}
                <td style="color:var(--text-muted);font-size:12px">${hlCellHtml}</td>
                <td>${formatOriginCell(n)}</td>
                <td>
                  <span class="note-row-ops">
                    <button class="action-btn action-btn-sm btn-note-rev" type="button" data-nid="${esc(n.note_id)}" data-aid="${n.actor_id}">▸ 反查</button>
                    ${state.online ? `<button class="note-archive-btn btn-note-archive" type="button" data-nid="${esc(n.note_id)}" data-src="${tab === "bor_notes" ? "borrow" : "own"}" data-label="${esc(`${n.actor_name} ${noteTierName(n.rank) || ""}${n.score}${n.friend ? `（${n.friend}）` : ""}`)}" title="${esc(archiveTip)}" aria-label="${esc(archiveTip)}">×</button>` : ""}
                  </span>
                </td>
              </tr>
            `;
            }).join("")}
          </tbody>
        </table>
      </div>
    `;
    bindNoteToolbar();
    // 7 阶彩笔记实体闪卡虹光：平时点彩徽章可轻闪回味；刚首次出彩的新笔记顺路自动闪一次并就地消费
    host.querySelectorAll("tr.note-row-rainbow").forEach((tr) => {
      const badge = tr.querySelector(".note-tier-holo-cell .badge-note-rainbow");
      if (badge) {
        badge.style.cursor = "pointer";
        badge.title = "7 阶彩笔记（点击闪卡回味）";
        badge.addEventListener("click", (e) => {
          e.stopPropagation();
          flashHoloElement(tr, true);
        });
      }
    });
    if (tab === "own_notes") {
      playFreshRainbowNoteCelebrationIfVisible();
    }
    host.querySelectorAll(".btn-note-rev").forEach((btn) => {
      btn.addEventListener("click", () => {
        hooks.openCompatReverseForNote?.(btn.dataset.nid, Number(btn.dataset.aid));
      });
    });
    host.querySelectorAll(".btn-note-archive").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const nid = btn.dataset.nid;
        const bucket = btn.dataset.src || "auto";
        const label = btn.dataset.label || nid;
        btn.disabled = true;
        try {
          const resp = await fetch("/api/notes/archive", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ note_id: nid, source: bucket }),
          });
          const data = await resp.json();
          if (!resp.ok || !data || !data.ok) {
            btn.disabled = false;
            showNoteUndoToast((data && data.error) ? `归档失败：${data.error}` : "归档失败");
            return;
          }
          await loadCoreData({ refreshPlanner: true, syncMeta: data.sync_meta });
          showNoteUndoToast(`已归档 ${label}`, async () => {
            const r2 = await fetch("/api/notes/unarchive", {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ note_id: nid }),
            });
            const d2 = await r2.json().catch(() => ({}));
            if (r2.ok && d2 && d2.ok) {
              await loadCoreData({ refreshPlanner: true, syncMeta: d2.sync_meta });
              showNoteUndoToast(`已恢复 ${label}`);
            }
          });
        } catch (err) {
          btn.disabled = false;
          showNoteUndoToast("归档失败：" + (err && err.message ? err.message : err));
        }
      });
    });
    return;
  }

  if (tab === "equips") {
    const allEq = [...(box.owned_equips || []), ...(box.borrowed_equips || [])].filter(
      (e) => !kw || `${e.name} ${e.preferred_training} ${e.skill_name} ${e.community_tier} ${e.borrow_friend || ""}`.toLowerCase().includes(kw)
    );
    const excludedEq = (box.excluded_equips || []).filter(
      (e) => !kw || `${e.name} ${e.preferred_training} ${e.skill_name}`.toLowerCase().includes(kw)
    );
    const ssrCatalog = (box.all_ssr_equips || []).slice().sort((a, b) => Number(a.owned) - Number(b.owned) || a.cfg_id - b.cfg_id);

    const postEquipOverride = async (payload, toastMsg) => {
      try {
        const resp = await fetch("/api/equips/override", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
        const data = await resp.json().catch(() => ({}));
        if (!resp.ok || !data || !data.ok) {
          showNoteUndoToast((data && data.error) ? `保存失败：${data.error}` : "保存器材纠偏失败");
          return false;
        }
        await loadCoreData({ refreshPlanner: true, syncMeta: data.sync_meta });
        showNoteUndoToast(toastMsg);
        return true;
      } catch (err) {
        showNoteUndoToast("保存失败：" + (err && err.message ? err.message : err));
        return false;
      }
    };

    const postEquipReset = async (cfgId, name) => {
      try {
        const resp = await fetch("/api/equips/reset-override", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ cfg_id: cfgId }),
        });
        const data = await resp.json().catch(() => ({}));
        if (!resp.ok || !data || !data.ok) {
          showNoteUndoToast((data && data.error) ? `恢复失败：${data.error}` : "恢复自动识别失败");
          return false;
        }
        await loadCoreData({ refreshPlanner: true, syncMeta: data.sync_meta });
        showNoteUndoToast(`已恢复 ${name} 为日志自动识别`);
        return true;
      } catch (err) {
        showNoteUndoToast("恢复失败：" + (err && err.message ? err.message : err));
        return false;
      }
    };

    const epState = state.equipPicker;
    const EQUIP_ATTR_TABS = ["全部", "投射", "弹跳", "防守", "体能", "运控", "意识", "协助"];
    const ssrById = {};
    ssrCatalog.forEach((s) => { ssrById[s.cfg_id] = s; });
    if (!epState.selectedId || !ssrById[epState.selectedId]) {
      const firstUnowned = ssrCatalog.find((s) => !s.owned) || ssrCatalog[0];
      epState.selectedId = firstUnowned ? firstUnowned.cfg_id : 0;
    }
    const selItem = ssrById[epState.selectedId] || null;
    const filterCatalog = () => {
      const pkw = String(epState.kw || "").trim().toLowerCase();
      return ssrCatalog.filter((s) => {
        if (epState.onlyMissing && s.owned) return false;
        if (epState.attr && epState.attr !== "全部" && s.preferred_training !== epState.attr) return false;
        if (pkw && !`${s.name} ${s.preferred_training} ${s.skill_name || ""} ${formatEquipTier(s.community_tier, s.stat_tier)}`.toLowerCase().includes(pkw)) {
          return false;
        }
        return true;
      });
    };
    const renderPickerGridHtml = (items) => {
      if (!items.length) {
        return '<div class="empty-state" style="grid-column:1/-1;padding:16px">当前筛选下没有匹配的 SSR 器材</div>';
      }
      return items.map((s) => {
        const tierTxt = formatEquipTier(s.community_tier, s.stat_tier, "SSR");
        const selectedCls = s.cfg_id === epState.selectedId ? "selected" : "";
        const ownedCls = s.owned ? "is-owned" : "";
        return `
          <button type="button" class="equip-picker-tile ${selectedCls} ${ownedCls}" data-cid="${s.cfg_id}" title="${esc(s.name)}（${esc(s.preferred_training || "通用")} · ${esc(tierTxt)}${s.skill_name ? " · " + esc(s.skill_name) : ""}）&#10;单击选中，双击直接补录为自有">
            ${s.owned ? '<span class="equip-picker-owned-tag">已有</span>' : ""}
            ${equipIcoHtml(s.icon, s.name, "equip-ico-sm")}
            <span class="equip-picker-tile-name">${esc(s.name)}</span>
            <span class="equip-picker-tile-meta"><span>${esc(s.preferred_training || "通用")}</span>·<span>${esc(tierTxt)}</span></span>
          </button>
        `;
      }).join("");
    };

    const runVisualEquipScan = async (payload, pendingLabel) => {
      showNoteUndoToast(pendingLabel || "正在纯本地识别器材库截图…");
      try {
        const resp = await fetch("/api/equips/visual-scan", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
        const data = await resp.json().catch(() => ({}));
        if (!resp.ok || !data || !data.ok) {
          showNoteUndoToast((data && data.error) ? `识图未命中：${data.error}` : "器材库截图识别失败");
          return false;
        }
        const st = data.status || {};
        const mg = data.merge || {};
        const addN = (mg.added || []).length;
        const updN = (mg.updated || []).length;
        const remN = (mg.removed || []).length;
        const authBadge = mg.authoritative_sweep ? "🟢 已核验最新 · " : "";
        await loadCoreData({ refreshPlanner: true, syncMeta: data.sync_meta });
        showNoteUndoToast(
          `${authBadge}识别到 ${st.ssr_count || 0} 张 SSR（新增 ${addN} / 更新 ${updN}${remN ? ` / 核销 ${remN}` : ""}）`
        );
        return true;
      } catch (err) {
        showNoteUndoToast("识图失败：" + (err && err.message ? err.message : err));
        return false;
      }
    };

    const eqFr = box.equip_freshness || {};
    const eqSsrCount = Number(eqFr.ssr_count ?? box.owned_equips.filter((x) => (x.rarity || "SSR") === "SSR").length);
    const eqSweepDate = String(eqFr.last_sweep_date || "").trim();
    const eqShortDate = /^\d{4}-\d{2}-\d{2}/.test(eqSweepDate) ? eqSweepDate.slice(5, 10) : eqSweepDate;
    const eqSubText = eqShortDate ? `· ${eqShortDate} 盘点` : "· 日志同步";
    const eqTip = eqSweepDate
      ? `自有 SSR 器材：${eqSsrCount} 张 · 上次跟拍 ${eqSweepDate}（需要更新时点右侧「跟拍对齐」或手动补录）`
      : `自有 SSR 器材：${eqSsrCount} 张 · 当前由游戏日志自动同步（需要全量盘点时点右侧「跟拍对齐」或手动补录）`;

    const addBarHtml = `
      <div class="asset-sync-toolbar">
        <div class="asset-status-group">
          <span class="note-bucket-pill" title="${esc(eqTip)}">
            SSR 器材 <strong>${eqSsrCount}</strong><span class="asset-pill-sub">${esc(eqSubText)}</span>
          </span>
        </div>
        ${state.online ? `
          <div class="asset-action-group">
            <button type="button" id="btn-equip-visual-capture" class="action-btn action-btn-sm ${state.equipLiveScan.active ? "is-live-recording" : "action-btn-primary"}" title="切回游戏滑动器材库至 SR 边界，自动核销最新自有 SSR 与等级/觉醒">${state.equipLiveScan.active ? "⏹ 停止并保存" : "📷 跟拍对齐"}</button>
            ${ssrCatalog.length ? `
              <button type="button" id="btn-equip-picker-toggle" class="action-btn action-btn-sm ${epState.open ? "is-active-toggle" : ""}" title="手动补录未上场自有 SSR 或纠偏练度">
                ${epState.open ? "▾ 收起补录" : "＋ 补录/纠偏"}
              </button>
            ` : ""}
            <button type="button" id="btn-equip-visual-upload" class="action-btn action-btn-sm" title="选择器材库截图，或在此页直接按 Ctrl+V 贴图识别">📸 传图</button>
            <input type="file" id="inp-equip-visual-file" accept="image/*" style="display:none" />
          </div>
        ` : ""}
      </div>
      ${(state.online && ssrCatalog.length && epState.open) ? `
        <div class="equip-picker-drawer" id="equip-picker-panel">
          <div class="equip-picker-submit-row">
            <span class="equip-picker-selected-pill" id="equip-picker-selected-pill">
              ${selItem ? `
                ${selItem.icon ? `<img src="${esc(selItem.icon)}" alt="${esc(selItem.name)}" />` : ""}
                <span>${esc(selItem.name)}</span>
                <span style="font-weight:500;color:var(--text-muted)">${esc(selItem.preferred_training || "通用")} · ${esc(formatEquipTier(selItem.community_tier, selItem.stat_tier, "SSR"))}${selItem.needs_verify ? " · 待核验" : ""}</span>
              ` : `<span style="color:var(--text-muted)">请从下方图鉴点选 SSR 器材（双击直接补录）</span>`}
            </span>
            <div class="equip-manual-add-controls">
              <select id="equip-add-break" class="equip-mini-select" title="突破等级">
                ${[4, 3, 2, 1, 0].map((b) => `<option value="${b}" ${Number(epState.breakLevel) === b ? "selected" : ""}>${b}破</option>`).join("")}
              </select>
              <select id="equip-add-awake" class="equip-mini-select" title="觉醒等级">
                ${[0, 1, 2, 3].map((a) => `<option value="${a}" ${Number(epState.awakeLevel) === a ? "selected" : ""}>${a}觉</option>`).join("")}
              </select>
              <input id="equip-add-level" class="equip-mini-input" type="number" min="1" max="50" value="${Number(epState.level) || 50}" title="器材等级 (1-50)" />
              <button type="button" id="btn-equip-add-own" class="action-btn action-btn-sm action-btn-primary" ${selItem ? "" : "disabled"}>补录为自有</button>
            </div>
          </div>
          <div class="equip-picker-toolbar">
            <div class="equip-picker-tabs">
              ${EQUIP_ATTR_TABS.map((at) => `<button type="button" class="equip-picker-tab ${epState.attr === at ? "active" : ""}" data-attr="${esc(at)}">${esc(at)}</button>`).join("")}
            </div>
            <div class="equip-picker-filters">
              <input id="equip-picker-search" class="equip-picker-search" type="search" placeholder="搜索器材名 / 技能…" value="${esc(epState.kw || "")}" />
              <label class="equip-picker-only-missing">
                <input type="checkbox" id="equip-picker-only-missing" ${epState.onlyMissing ? "checked" : ""} />
                <span>仅看未拥有</span>
              </label>
            </div>
          </div>
          <div class="equip-picker-grid" id="equip-picker-grid">
            ${renderPickerGridHtml(filterCatalog())}
          </div>
        </div>
      ` : ""}
      <div id="equip-live-scan-bar-slot"></div>
    `;

    const listHtml = !allEq.length
      ? '<div class="empty-state">暂未同步个人器材池；可点上方「跟拍对齐」或「＋ 补录/纠偏」快速入库</div>'
      : `
      <div class="equip-loadout-list">
        ${allEq.map((e) => {
          const statusText = e.is_borrow
            ? (e.borrow_friend ? `常用借卡 · ${e.borrow_friend}` : "常用借卡")
            : (e.rarity && e.rarity !== "SSR" ? `自有 ${e.rarity}` : "自有");
          const tierLabel = formatEquipTier(e.community_tier, e.stat_tier);
          const opsHtml = state.online ? (
            e.is_borrow
              ? `
                <div class="equip-row-ops">
                  <button type="button" class="action-btn action-btn-sm btn-eq-mark-own" data-cid="${e.cfg_id}" data-name="${esc(e.name)}" data-lv="${e.level || 50}" data-br="${e.break_level ?? 4}" data-aw="${e.awake_level ?? 0}" title="我其实有这张器材，归入自有池">我有</button>
                  ${e.manual_override ? `<button type="button" class="action-btn action-btn-sm btn-eq-reset" data-cid="${e.cfg_id}" data-name="${esc(e.name)}" title="撤销手动纠偏，恢复日志自动识别">恢复自动</button>` : ""}
                </div>
              `
              : `
                <div class="equip-row-ops">
                  <select class="equip-mini-select sel-eq-break" data-cid="${e.cfg_id}" data-name="${esc(e.name)}" data-lv="${e.level || 50}" data-aw="${e.awake_level ?? 0}" title="快速调整突破等级">
                    ${[4, 3, 2, 1, 0].map((b) => `<option value="${b}" ${Number(e.break_level) === b ? "selected" : ""}>${b}破</option>`).join("")}
                  </select>
                  <select class="equip-mini-select sel-eq-awake" data-cid="${e.cfg_id}" data-name="${esc(e.name)}" data-lv="${e.level || 50}" data-br="${e.break_level ?? 4}" title="快速调整觉醒等级">
                    ${[0, 1, 2, 3].map((a) => `<option value="${a}" ${Number(e.awake_level) === a ? "selected" : ""}>${a}觉</option>`).join("")}
                  </select>
                  <button type="button" class="action-btn action-btn-sm btn-eq-mark-missing" data-cid="${e.cfg_id}" data-name="${esc(e.name)}" title="标记为未拥有（不计入自有推荐）">标为未拥有</button>
                  ${e.manual_override ? `<button type="button" class="action-btn action-btn-sm btn-eq-reset" data-cid="${e.cfg_id}" data-name="${esc(e.name)}" title="撤销手动纠偏，恢复日志自动识别">恢复自动</button>` : ""}
                </div>
              `
          ) : "";
          const isLamp = Number(e.cfg_id) === 11010;
          const isLegacy = Number(e.cfg_id) === 11004;
          const seasonBadge = isLamp
            ? '<span class="badge badge-ice" title="雪原剧本T0核心协助卡：3★解锁3/6/9建筑九宫格馈赠">❄️ 雪原核心</span>'
            : (isLegacy ? '<span class="badge badge-legacy-sp" title="东部老剧本专属协助卡，雪原育成请改带薪火之灯">旧赛季</span>' : "");
          return `
            <div class="equip-row-card ${e.is_borrow ? "borrow" : ""} ${e.manual_override ? "is-manual" : ""} ${isLamp ? "is-lamp-core" : ""} ${isLegacy ? "is-legacy-equip" : ""}">
              ${equipIcoHtml(e.icon, e.name, "", e.cfg_id)}
              <div class="equip-row-info">
                <div class="equip-row-title">
                  <span>${esc(e.name)}</span>
                  ${e.preferred_training ? `<span class="badge">${esc(e.preferred_training)}</span>` : ""}
                  ${seasonBadge}
                  <span class="badge ${e.is_borrow ? "badge-gold" : "badge-blue"}">${esc(statusText)} · Lv.${e.level} · ${e.break_level}破 · ${e.awake_level}觉</span>
                  ${tierLabel && !isLegacy ? `<span class="badge">${esc(tierLabel)}</span>` : ""}
                  ${e.needs_verify ? `<span class="badge" style="opacity:.82" title="${esc(e.verify_hint || "部分字段待实机详情截图核验")}">待核验</span>` : ""}
                  ${e.manual_override ? '<span class="badge badge-purple">手动纠偏</span>' : ""}
                </div>
                ${e.skill_name ? `<div class="equip-row-sub">${esc(e.skill_name)}：${esc(e.skill_summary)}</div>` : ""}
              </div>
              ${opsHtml}
            </div>
          `;
        }).join("")}
      </div>
    `;

    const excludedHtml = excludedEq.length ? `
      <div class="equip-excluded-section">
        <div class="equip-excluded-title">已手动标为未拥有（不参与自有推荐 · 共 ${excludedEq.length} 张）</div>
        <div class="equip-loadout-list">
          ${excludedEq.map((e) => `
            <div class="equip-row-card is-excluded">
              ${equipIcoHtml(e.icon, e.name)}
              <div class="equip-row-info">
                <div class="equip-row-title">
                  <span>${esc(e.name)}</span>
                  ${e.preferred_training ? `<span class="badge">${esc(e.preferred_training)}</span>` : ""}
                  <span class="badge">未拥有（手动排除）</span>
                </div>
              </div>
              ${state.online ? `
                <div class="equip-row-ops">
                  <button type="button" class="action-btn action-btn-sm btn-eq-mark-own" data-cid="${e.cfg_id}" data-name="${esc(e.name)}" data-lv="50" data-br="4" data-aw="0">改回我有</button>
                  <button type="button" class="action-btn action-btn-sm btn-eq-reset" data-cid="${e.cfg_id}" data-name="${esc(e.name)}">恢复自动</button>
                </div>
              ` : ""}
            </div>
          `).join("")}
        </div>
      </div>
    ` : "";

    host.innerHTML = addBarHtml + listHtml + excludedHtml;

    const submitSelectedEquip = async (cfgId) => {
      const item = ssrById[cfgId];
      if (!item) return;
      const br = Number($("equip-add-break")?.value ?? epState.breakLevel ?? 4);
      const aw = Number($("equip-add-awake")?.value ?? epState.awakeLevel ?? 0);
      const lv = Math.max(1, Math.min(50, Number($("equip-add-level")?.value ?? epState.level ?? 50) || 50));
      epState.breakLevel = br;
      epState.awakeLevel = aw;
      epState.level = lv;
      const addBtnEl = $("btn-equip-add-own");
      if (addBtnEl) addBtnEl.disabled = true;
      await postEquipOverride(
        { cfg_id: cfgId, owned: true, level: lv, break_level: br, awake_level: aw },
        `已补录自有 SSR：${item.name}（Lv.${lv} · ${br}破 · ${aw}觉）`
      );
    };

    const bindPickerTiles = () => {
      const grid = $("equip-picker-grid");
      if (!grid) return;
      grid.querySelectorAll(".equip-picker-tile").forEach((tile) => {
        tile.addEventListener("click", () => {
          const cid = Number(tile.dataset.cid);
          if (!cid || !ssrById[cid]) return;
          epState.selectedId = cid;
          const item = ssrById[cid];
          grid.querySelectorAll(".equip-picker-tile").forEach((t) => t.classList.toggle("selected", Number(t.dataset.cid) === cid));
          const pill = $("equip-picker-selected-pill");
          if (pill) {
            pill.innerHTML = `${item.icon ? `<img src="${esc(item.icon)}" alt="${esc(item.name)}" />` : ""}<span>${esc(item.name)}</span><span style="font-weight:500;color:var(--text-muted)">${esc(item.preferred_training || "通用")} · ${esc(formatEquipTier(item.community_tier, item.stat_tier, "SSR"))}${item.needs_verify ? " · 待核验" : ""}</span>`;
          }
          const addBtnEl = $("btn-equip-add-own");
          if (addBtnEl) addBtnEl.disabled = false;
        });
        tile.addEventListener("dblclick", async () => {
          const cid = Number(tile.dataset.cid);
          if (!cid) return;
          epState.selectedId = cid;
          await submitSelectedEquip(cid);
        });
      });
    };

    const toggleBtn = $("btn-equip-picker-toggle");
    if (toggleBtn) {
      toggleBtn.addEventListener("click", () => {
        epState.open = !epState.open;
        renderBoxSubTab();
      });
    }
    const brSel = $("equip-add-break");
    if (brSel) brSel.addEventListener("change", () => { epState.breakLevel = Number(brSel.value); });
    const awSel = $("equip-add-awake");
    if (awSel) awSel.addEventListener("change", () => { epState.awakeLevel = Number(awSel.value); });
    const lvInp = $("equip-add-level");
    if (lvInp) lvInp.addEventListener("change", () => { epState.level = Math.max(1, Math.min(50, Number(lvInp.value) || 50)); });

    host.querySelectorAll(".equip-picker-tab").forEach((tabBtn) => {
      tabBtn.addEventListener("click", () => {
        epState.attr = tabBtn.dataset.attr || "全部";
        host.querySelectorAll(".equip-picker-tab").forEach((b) => b.classList.toggle("active", b === tabBtn));
        const grid = $("equip-picker-grid");
        if (grid) {
          grid.innerHTML = renderPickerGridHtml(filterCatalog());
          bindPickerTiles();
        }
      });
    });

    const pickerSearch = $("equip-picker-search");
    if (pickerSearch) {
      bindImeSafeInput(pickerSearch, (val) => {
        epState.kw = val;
        const grid = $("equip-picker-grid");
        if (grid) {
          grid.innerHTML = renderPickerGridHtml(filterCatalog());
          bindPickerTiles();
        }
      });
    }

    const pickerOnlyMissing = $("equip-picker-only-missing");
    if (pickerOnlyMissing) {
      pickerOnlyMissing.addEventListener("change", () => {
        epState.onlyMissing = !!pickerOnlyMissing.checked;
        const grid = $("equip-picker-grid");
        if (grid) {
          grid.innerHTML = renderPickerGridHtml(filterCatalog());
          bindPickerTiles();
        }
      });
    }

    bindPickerTiles();

    const addBtn = $("btn-equip-add-own");
    if (addBtn) {
      addBtn.addEventListener("click", async () => {
        if (!epState.selectedId) return;
        await submitSelectedEquip(epState.selectedId);
      });
    }

    const capBtn = $("btn-equip-visual-capture");
    if (capBtn) {
      capBtn.addEventListener("click", async () => {
        capBtn.disabled = true;
        try {
          await toggleEquipLiveScan();
        } finally {
          capBtn.disabled = false;
        }
      });
    }
    syncEquipLiveScanDom();

    const upBtn = $("btn-equip-visual-upload");
    const upInp = $("inp-equip-visual-file");
    if (upBtn && upInp) {
      upBtn.addEventListener("click", () => upInp.click());
      upInp.addEventListener("change", () => {
        const file = upInp.files && upInp.files[0];
        if (!file) return;
        const reader = new FileReader();
        reader.onload = async () => {
          if (typeof reader.result === "string") {
            await runVisualEquipScan({ image_base64: reader.result }, "正在纯 Pillow 识别器材库截图…");
          }
          upInp.value = "";
        };
        reader.readAsDataURL(file);
      });
    }

    // 将视觉识别回调挂到 state 供全局 Ctrl+V 粘贴复用
    state._runVisualEquipScan = runVisualEquipScan;

    host.querySelectorAll(".btn-eq-mark-own").forEach((btn) => {
      btn.addEventListener("click", async () => {
        btn.disabled = true;
        const cid = Number(btn.dataset.cid);
        const name = btn.dataset.name || String(cid);
        await postEquipOverride(
          {
            cfg_id: cid,
            owned: true,
            level: Number(btn.dataset.lv) || 50,
            break_level: Number(btn.dataset.br ?? 4),
            awake_level: Number(btn.dataset.aw ?? 0),
          },
          `已将 ${name} 标记为自有器材`
        );
      });
    });

    host.querySelectorAll(".btn-eq-mark-missing").forEach((btn) => {
      btn.addEventListener("click", async () => {
        btn.disabled = true;
        const cid = Number(btn.dataset.cid);
        const name = btn.dataset.name || String(cid);
        await postEquipOverride(
          { cfg_id: cid, owned: false },
          `已将 ${name} 标记为未拥有（不再计入自有推荐）`
        );
      });
    });

    host.querySelectorAll(".btn-eq-reset").forEach((btn) => {
      btn.addEventListener("click", async () => {
        btn.disabled = true;
        await postEquipReset(Number(btn.dataset.cid), btn.dataset.name || btn.dataset.cid);
      });
    });

    host.querySelectorAll(".sel-eq-break").forEach((sel) => {
      sel.addEventListener("change", async () => {
        const cid = Number(sel.dataset.cid);
        const name = sel.dataset.name || String(cid);
        const br = Number(sel.value);
        const lv = Number(sel.dataset.lv) || 50;
        const aw = Number(sel.dataset.aw ?? 0);
        sel.disabled = true;
        await postEquipOverride(
          { cfg_id: cid, owned: true, level: lv, break_level: br, awake_level: aw },
          `已更新 ${name} 为 ${br}破 · ${aw}觉`
        );
      });
    });

    host.querySelectorAll(".sel-eq-awake").forEach((sel) => {
      sel.addEventListener("change", async () => {
        const cid = Number(sel.dataset.cid);
        const name = sel.dataset.name || String(cid);
        const aw = Number(sel.value);
        const lv = Number(sel.dataset.lv) || 50;
        const br = Number(sel.dataset.br ?? 4);
        sel.disabled = true;
        await postEquipOverride(
          { cfg_id: cid, owned: true, level: lv, break_level: br, awake_level: aw },
          `已更新 ${name} 为 ${br}破 · ${aw}觉`
        );
      });
    });
  }
}
