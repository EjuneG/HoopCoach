import { STAT_LIST, state } from "./state.js";
import { $, esc, avatarHtml, equipIcoHtml, computeRunRecords, noteTierName, triggerTempClass, hasSubstantialContent, setSoftLoading, swapContentSmoothly } from "./utils.js";
import { apiGet } from "./api.js";
import {
  getPendingCelebrationsForRun,
  consumePendingKeys,
  computeHistoricalHandoff,
  formatHandoffSummary,
  renderCelebrationStampHtml,
  burstCelebration,
  triggerStampPop,
  bindStampReplayButtons,
} from "./celebrations.js";

const RUN_FOLD_PREF_KEY = "lqsn_dash_run_folds_v1";

function loadRunFoldPrefs() {
  try {
    const raw = localStorage.getItem(RUN_FOLD_PREF_KEY);
    const parsed = raw ? JSON.parse(raw) : null;
    return parsed && typeof parsed === "object" ? parsed : {};
  } catch (_) {
    return {};
  }
}

function saveRunFoldPref(key, isOpen) {
  try {
    const prefs = loadRunFoldPrefs();
    prefs[key] = Boolean(isOpen);
    localStorage.setItem(RUN_FOLD_PREF_KEY, JSON.stringify(prefs));
  } catch (_) {}
}

function renderCollapsibleRunPanel({ foldKey, title, summaryText, bodyHtml, isOpen }) {
  if (!bodyHtml) {
    return `
      <section class="panel run-fold-panel run-fold-panel-static">
        <div class="run-fold-summary run-fold-summary-static">
          <div class="run-fold-left">
            <h3 class="panel-title">${esc(title)}</h3>
            <span class="run-fold-meta">${esc(summaryText)}</span>
          </div>
        </div>
      </section>
    `;
  }
  return `
    <details class="panel run-fold-panel" data-fold-key="${esc(foldKey)}"${isOpen ? " open" : ""}>
      <summary class="run-fold-summary">
        <div class="run-fold-left">
          <h3 class="panel-title">${esc(title)}</h3>
          <span class="run-fold-meta">${esc(summaryText)}</span>
        </div>
        <span class="run-fold-toggle" aria-hidden="true">
          <span class="run-fold-toggle-txt"></span>
          <svg class="run-fold-chevron" viewBox="0 0 16 16" width="14" height="14">
            <path fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" d="M4 6l4 4 4-4"/>
          </svg>
        </span>
      </summary>
      <div class="run-fold-body">
        ${bodyHtml}
      </div>
    </details>
  `;
}

export function noteEggIconSvg(kind) {
  if (kind === "picked") {
    // 实心笔记 + 右上角闪耀星芒
    return (
      '<svg class="note-egg-svg" viewBox="0 0 18 18" width="14" height="14" aria-hidden="true">' +
      '<path fill="currentColor" d="M3.2 2.8A1.6 1.6 0 0 1 4.8 1.2h6.1c.9 0 1.6.7 1.6 1.6v11.6a1.4 1.4 0 0 1-1.4 1.4H4.8a1.6 1.6 0 0 1-1.6-1.6V2.8Z"/>' +
      '<path fill="none" stroke="var(--surface, #fff)" stroke-width="1.3" stroke-linecap="round" d="M5.6 5.4h4.2M5.6 8.2h4.2M5.6 11h2.6"/>' +
      '<path fill="currentColor" d="M14.3 1.2l.55 1.65 1.65.55-1.65.55-.55 1.65-.55-1.65-1.65-.55 1.65-.55.55-1.65Z"/>' +
      '</svg>'
    );
  }
  if (kind === "missed") {
    // 实心笔记 + 右上角感叹号
    return (
      '<svg class="note-egg-svg" viewBox="0 0 18 18" width="14" height="14" aria-hidden="true">' +
      '<path fill="currentColor" d="M3.2 2.8A1.6 1.6 0 0 1 4.8 1.2h6.1c.9 0 1.6.7 1.6 1.6v11.6a1.4 1.4 0 0 1-1.4 1.4H4.8a1.6 1.6 0 0 1-1.6-1.6V2.8Z"/>' +
      '<path fill="none" stroke="var(--surface, #fff)" stroke-width="1.3" stroke-linecap="round" d="M5.6 5.4h4.2M5.6 8.2h4.2M5.6 11h2.6"/>' +
      '<path fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" d="M14.8 2.2v3.3"/>' +
      '<circle cx="14.8" cy="7.6" r="1.05" fill="currentColor"/>' +
      '</svg>'
    );
  }
  if (kind === "none") {
    // 空心浅灰笔记 + 斜杠
    return (
      '<svg class="note-egg-svg" viewBox="0 0 18 18" width="14" height="14" aria-hidden="true">' +
      '<rect x="3.4" y="2.2" width="10.2" height="13.4" rx="1.6" fill="none" stroke="currentColor" stroke-width="1.4"/>' +
      '<path fill="none" stroke="currentColor" stroke-width="1.2" stroke-linecap="round" d="M6 5.8h4.8M6 8.6h4.2M6 11.4h3"/>' +
      '<path fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" d="M2.2 15.2L15.4 2.4"/>' +
      '</svg>'
    );
  }
  // 旧归档未统计：虚线笔记 + 问号
  return (
    '<svg class="note-egg-svg" viewBox="0 0 18 18" width="14" height="14" aria-hidden="true">' +
    '<rect x="3.4" y="2.2" width="10.2" height="13.4" rx="1.6" fill="none" stroke="currentColor" stroke-width="1.3" stroke-dasharray="2.2 1.8"/>' +
    '<text x="8.5" y="11.6" text-anchor="middle" font-size="8.5" font-weight="700" fill="currentColor">?</text>' +
    '</svg>'
  );
}

export function renderNoteEggBadge(r, compact) {
  const seen = r && r.note_egg_seen;
  const seenCnt = Number((r && r.note_egg_seen_count) || 0);
  const pickedCnt = Number((r && r.note_egg_picked_count) || 0);
  const rounds = Array.isArray(r && r.note_egg_rounds) ? r.note_egg_rounds : [];
  const rTxt = rounds.length ? `（出现在 ${rounds.map((x) => "R" + x).join("、")}）` : "";
  if (seen === true) {
    if (pickedCnt > 0) {
      const cntS = seenCnt > 1 ? `×${seenCnt}` : "";
      const tip = `本局扭蛋刷出笔记继承彩蛋 ${seenCnt || 1} 次，已抽取 ${pickedCnt} 次${rTxt}`;
      if (compact) {
        const sup = seenCnt > 1 ? `<span class="note-egg-cnt">${seenCnt}</span>` : "";
        return `<span class="note-egg-icon-badge is-picked" title="${esc(tip)}" aria-label="${esc(tip)}">${noteEggIconSvg("picked")}${sup}</span>`;
      }
      return `<span class="badge badge-purple badge-with-icon" title="${esc(tip)}">${noteEggIconSvg("picked")}<span>出笔记继承彩蛋${cntS ? " " + cntS : ""}</span></span>`;
    }
    const tip = `本局扭蛋刷出笔记继承彩蛋 ${seenCnt || 1} 次，但未抽取${rTxt}`;
    if (compact) {
      return `<span class="note-egg-icon-badge is-missed" title="${esc(tip)}" aria-label="${esc(tip)}">${noteEggIconSvg("missed")}</span>`;
    }
    return `<span class="badge badge-orange badge-with-icon" title="${esc(tip)}">${noteEggIconSvg("missed")}<span>出笔记继承彩蛋(未抽)</span></span>`;
  }
  if (seen === false) {
    const tip = "本局扭蛋未刷出笔记继承彩蛋";
    if (compact) {
      return `<span class="note-egg-icon-badge is-none" title="${esc(tip)}" aria-label="${esc(tip)}">${noteEggIconSvg("none")}</span>`;
    }
    return `<span class="badge badge-muted badge-with-icon" title="${esc(tip)}">${noteEggIconSvg("none")}<span>未出笔记继承彩蛋</span></span>`;
  }
  const tip = "旧归档未统计笔记继承彩蛋，点击「同步日志」可补齐";
  if (compact) {
    return `<span class="note-egg-icon-badge is-unknown" title="${esc(tip)}" aria-label="${esc(tip)}">${noteEggIconSvg("unknown")}</span>`;
  }
  return `<span class="badge badge-muted badge-with-icon" title="${esc(tip)}">${noteEggIconSvg("unknown")}<span>笔记继承未统计</span></span>`;
}

function formatRunTimeRange(d) {
  const s = String((d && d.started_at) || "").trim();
  const e = String((d && d.ended_at) || "").trim();
  const sHm = s.length >= 11 ? s.slice(0, 11) : "";
  const eHm = e.length >= 11 ? e.slice(0, 11) : "";
  if (sHm && eHm) {
    if (sHm === eHm) return eHm;
    if (sHm.slice(0, 5) === eHm.slice(0, 5)) {
      return `${sHm} → ${eHm.slice(6)}`;
    }
    return `${sHm} → ${eHm}`;
  }
  return (d && d.date_label) || "";
}

export function renderRunsList() {
  const ov = state.overview;
  if (!ov) return;
  const rec = computeRunRecords(ov);
  const kw = state.runSearch.trim().toLowerCase();
  const list = ov.runs
    .slice()
    .filter((r) => {
      if (state.runChar && r.main_name !== state.runChar) return false;
      if (kw) {
        const hay = `${r.main_name} ${r.lineup} ${r.date_label} ${r.started_at || ""} ${r.ended_at || ""} #${r.seq_no} ${r.final_rank}`.toLowerCase();
        if (!hay.includes(kw)) return false;
      }
      return true;
    });
  if (state.runSortByRank) {
    list.sort((a, b) => (b.final_rank - a.final_rank) || (b.seq_no - a.seq_no));
  } else {
    list.sort((a, b) => b.seq_no - a.seq_no);
  }

  // 更新对比状态栏
  const cLen = state.compareIds.length;
  $("compare-hint").textContent =
    cLen === 0 ? "勾选 2 局可开启左右对比" :
    cLen === 1 ? "已勾选 1 局，再勾 1 局即可对比" :
    "正在对比已选 2 局";
  $("btn-clear-compare").classList.toggle("hidden", cLen === 0);

  $("runs-list").innerHTML = list.length ? list.map((r) => {
    const isActive = state.compareIds.length < 2 && state.selectedRunId === r.run_id;
    const isChecked = state.compareIds.includes(r.run_id);
    const isRecord = rec.posBestIds.has(r.run_id) || rec.charBestIds.has(r.run_id);
    const timeLabel = r.time_estimated && Number(r.run_index || 0) > 1
      ? `${r.date_label} #${r.run_index}`
      : r.date_label;
    const timeTip = r.ended_at || r.started_at
      ? `第 ${r.seq_no} 局 · ${formatRunTimeRange(r)}`
      : `第 ${r.seq_no} 局 · 旧归档按日志时间排序`;
    return `
      <div class="run-item ${isActive ? "active" : ""}" data-rid="${esc(r.run_id)}">
        <input type="checkbox" class="cmp-chk" data-rid="${esc(r.run_id)}" ${isChecked ? "checked" : ""} title="勾选加入双局对比" />
        ${avatarHtml(r.main_head, r.main_name, "avatar-sm")}
        <div class="run-item-info">
          <div class="run-item-top">
            <span class="run-item-name">${esc(r.main_name)} <span style="font-weight:400;color:var(--text-dim)">${esc(r.main_pos)}</span></span>
            <span class="run-item-right">
              ${renderNoteEggBadge(r, true)}
              <span class="run-item-score num ${isRecord ? "is-record" : ""}">${r.final_rank.toLocaleString()}</span>
            </span>
          </div>
          <div class="run-item-sub">
            <span title="${esc(timeTip)}">${esc(timeLabel)}</span>
            <span>吻合 ${r.coach_match_pct.toFixed(0)}% · T15 ${r.crit_maxed_by_t15}/${r.crit_equip_total}</span>
          </div>
        </div>
      </div>
    `;
  }).join("") : '<div class="empty-state">无匹配对局</div>';

  $("runs-list").querySelectorAll(".run-item").forEach((el) => {
    el.addEventListener("click", (e) => {
      if (e.target.classList.contains("cmp-chk")) return;
      const rid = el.dataset.rid;
      if (state.compareIds.length >= 2) {
        state.compareIds = [];
      }
      selectRun(rid);
    });
  });

  $("runs-list").querySelectorAll(".cmp-chk").forEach((chk) => {
    chk.addEventListener("change", (e) => {
      e.stopPropagation();
      const rid = chk.dataset.rid;
      if (chk.checked) {
        if (state.compareIds.length >= 2) {
          state.compareIds.shift();
        }
        if (!state.compareIds.includes(rid)) state.compareIds.push(rid);
      } else {
        state.compareIds = state.compareIds.filter((x) => x !== rid);
      }
      renderRunsList();
      if (state.compareIds.length === 2) {
        renderRunCompare(state.compareIds[0], state.compareIds[1]);
      } else if (state.selectedRunId) {
        selectRun(state.selectedRunId);
      }
    });
  });
}

export async function fetchRunDetail(runId) {
  if (state.runDetailCache[runId]) return state.runDetailCache[runId];
  if (state.online) {
    const data = await apiGet("/api/run/" + encodeURIComponent(runId));
    state.runDetailCache[runId] = data;
    return data;
  }
  const fallback = (state.overview.runs || []).find((r) => r.run_id === runId);
  return fallback ? Object.assign({ has_archive: false }, fallback) : null;
}

let _selectRunReqSeq = 0;

export async function selectRun(runId) {
  const reqSeq = ++_selectRunReqSeq;
  state.selectedRunId = runId;
  renderRunsList();
  const area = $("runs-detail-area");
  const cached = state.runDetailCache[runId];
  if (cached) {
    renderSingleRunDetail(cached);
    return;
  }
  if (hasSubstantialContent(area)) {
    setSoftLoading(area, true);
  } else {
    area.innerHTML = '<div class="panel empty-state">正在读取单局复盘数据…</div>';
  }
  try {
    const d = await fetchRunDetail(runId);
    if (reqSeq !== _selectRunReqSeq) return;
    setSoftLoading(area, false);
    if (!d) {
      area.innerHTML = '<div class="panel empty-state">未找到该局记录</div>';
      return;
    }
    renderSingleRunDetail(d);
  } catch (err) {
    if (reqSeq !== _selectRunReqSeq) return;
    setSoftLoading(area, false);
    area.innerHTML = `<div class="panel empty-state">读取失败：${esc(err.message)}</div>`;
  }
}

export function renderSingleRunDetail(d) {
  const area = $("runs-detail-area");
  const statsHtml = STAT_LIST.map((st) => {
    const val = Number((d.final_stats || {})[st.id] || 0);
    const cap = Number((d.prop_max || {})[st.id] || 1500);
    const pct = cap > 0 ? Math.min(100, Math.round((val / cap) * 100)) : 0;
    const isCap = val >= cap - 15;
    const isShort = val < 1050;
    const fillCls = isCap ? "capped" : isShort ? "short" : val >= 1600 ? "high" : "";
    return `
      <div class="stat-row">
        <div class="stat-row-top">
          <span class="stat-label">${esc(st.name)}</span>
          <span class="stat-num"><strong>${val}</strong> <span style="color:var(--text-dim)">/ ${cap}</span></span>
        </div>
        <div class="stat-track"><div class="stat-fill ${fillCls}" style="width:${pct}%"></div></div>
      </div>
    `;
  }).join("");

  // 器材满级节奏芯片
  const eqNamed = Object.values(d.equip_max_named || {}).sort((a, b) => (a.turn || 99) - (b.turn || 99));
  const eqHtml = eqNamed.length ? `
    <div class="equip-chip-row">
      ${eqNamed.map((eq) => `
        <div class="equip-chip">
          ${equipIcoHtml(eq.icon, eq.name)}
          <span>${esc(eq.name)}</span>
          <span class="badge ${eq.turn <= 15 ? "badge-green" : "badge-gold"}">T${eq.turn} 满</span>
        </div>
      `).join("")}
    </div>
  ` : "";

  // 主要分歧回合（与军师首选 EV 差值较大的回合）
  const subTurns = d.top_suboptimal_turns || [];
  const subHtml = !d.has_archive
    ? '<p class="panel-sub">离线快照仅包含摘要；启动本地服务后可查看完整逐回合复盘。</p>'
    : subTurns.length === 0
    ? '<p class="panel-sub">本局无显著 EV 分歧回合</p>'
    : `
      <div class="table-wrap">
        <table class="data-table">
          <thead>
            <tr><th>回合</th><th>体力 / 金币</th><th>实际选择</th><th>军师首选</th><th>EV 差值</th></tr>
          </thead>
          <tbody>
            ${subTurns.slice(0, 10).map((t) => `
              <tr>
                <td>R${t.exp_round || t.turn_no || "?"}</td>
                <td>${t.ps ?? "—"} 体 · ${t.gold ?? "—"} 金</td>
                <td>${esc(t.chosen_name || t.chosen || "—")}</td>
                <td style="color:var(--green)">${esc(t.best_name || t.best || "—")}</td>
                <td class="diff-neg">-${Number(t.ev_loss || t.loss || 0).toFixed(1)}</td>
              </tr>
            `).join("")}
          </tbody>
        </table>
      </div>
    `;

  // 折叠逐回合时间线
  const wkList = d.weekend_timeline || [];
  const wdList = d.weekday_timeline || [];
  const hasLuckCol = wdList.some((t) => t.actual_stat_gain_est != null);
  const timelineHtml = d.has_archive ? `
    <details class="fold-block">
      <summary>展开 7 周周末决策记录（${wkList.length} 条）</summary>
      <div class="table-wrap" style="margin-top:10px">
        <table class="data-table">
          <thead><tr><th>周次</th><th>体力 / 金币</th><th>实际行动</th><th>吻合</th><th>军师首选</th></tr></thead>
          <tbody>
            ${wkList.map((w) => `
              <tr>
                <td>${esc(w.day_tag || ("W" + w.wk_no))}</td>
                <td>${w.ps ?? "—"} / ${w.gold ?? "—"}</td>
                <td>${esc(w.chosen_bldg_name || "—")}</td>
                <td>${w.is_match ? '<span class="badge badge-green">一致</span>' : '<span class="badge badge-gold">分歧</span>'}</td>
                <td style="color:var(--text-muted);font-size:12px">${esc(w.best_headline || "—")}</td>
              </tr>
            `).join("")}
          </tbody>
        </table>
      </div>
    </details>
    <details class="fold-block">
      <summary>展开平日逐回合训练流（${wdList.length} 回合）</summary>
      <div class="table-wrap" style="margin-top:10px">
        <table class="data-table">
          <thead><tr><th>回合</th><th>体 / 金</th><th>选择训练</th><th>EV</th>${hasLuckCol ? '<th title="基于日志 total_bonus 推算的估算实得六维 vs 期望六维">属性 估/期</th>' : ""}<th>军师首选</th><th>EV 差</th></tr></thead>
          <tbody>
            ${wdList.map((t) => {
              const loss = Number(t.ev_loss || 0);
              let luckCell = "";
              if (hasLuckCol) {
                if (t.actual_stat_gain_est != null && t.expected_stat_gain != null) {
                  const diffVal = Number(t.stat_luck_diff ?? (t.actual_stat_gain_est - t.expected_stat_gain));
                  const diffCls = diffVal >= 10 ? "diff-pos" : diffVal <= -10 ? "diff-neg" : "";
                  const diffTxt = (diffVal >= 0 ? "+" : "") + Math.round(diffVal);
                  const actTxt = t.train_failed ? '<span class="diff-neg">失败</span>' : String(Math.round(Number(t.actual_stat_gain_est)));
                  const bingoTip = t.is_bingo === true
                    ? ` · 表情一致${t.actual_bingo_multi ? " " + (Number(t.actual_bingo_multi) / 100).toFixed(2) + "×" : ""}`
                    : (t.is_bingo === false ? " · 表情未一致" : "");
                  const tip = `实出倍率 ${t.actual_bonus_pct ?? "?"}% vs 期望倍率 ${t.expected_bonus_pct ?? "?"}%${bingoTip}`;
                  luckCell = `<td title="${esc(tip)}">${actTxt} / ${Math.round(Number(t.expected_stat_gain))} <span class="${diffCls}">(${diffTxt})</span></td>`;
                } else {
                  luckCell = '<td style="color:var(--text-dim)">—</td>';
                }
              }
              return `
                <tr>
                  <td>T${t.turn_no} (R${t.exp_round})</td>
                  <td>${t.ps} / ${t.gold}</td>
                  <td>${esc(t.chosen_name || "—")}</td>
                  <td>${t.chosen_ev != null ? Number(t.chosen_ev).toFixed(1) : "—"}</td>
                  ${luckCell}
                  <td style="color:var(--text-muted)">${esc(t.best_name || "—")}</td>
                  <td class="${loss >= 15 ? "diff-neg" : ""}">${loss > 0.5 ? "-" + loss.toFixed(1) : "0"}</td>
                </tr>
              `;
            }).join("")}
          </tbody>
        </table>
      </div>
    </details>
  ` : "";

  // 计算全局历史有效合训对局的表情一致率均值与标准差，用于划分五档（超高/偏高/平均/偏低/超低）
  const bingoStats = (() => {
    const allRuns = (state.overview && Array.isArray(state.overview.runs)) ? state.overview.runs : [];
    const pcts = allRuns
      .filter((r) => Number(r.train_coop_turns || 0) > 0)
      .map((r) => Number(r.train_bingo_pct ?? (Number(r.train_bingo_count || 0) / Number(r.train_coop_turns) * 100)));
    if (pcts.length < 3) {
      return { avg: 55.0, std: 10.0, count: pcts.length };
    }
    const avg = pcts.reduce((a, b) => a + b, 0) / pcts.length;
    const variance = pcts.reduce((a, b) => a + Math.pow(b - avg, 2), 0) / pcts.length;
    return { avg, std: Math.sqrt(variance), count: pcts.length };
  })();

  const renderBingoMeter = (pct) => {
    const delta = pct - bingoStats.avg;
    const step = Math.max(4.0, Math.min(10.0, bingoStats.std * 0.55));
    let tier = 3;
    let label = "平均";
    if (delta >= step * 1.5) {
      tier = 5; label = "超高";
    } else if (delta >= step * 0.5) {
      tier = 4; label = "偏高";
    } else if (delta <= -step * 1.5) {
      tier = 1; label = "超低";
    } else if (delta <= -step * 0.5) {
      tier = 2; label = "偏低";
    }
    const bars = [1, 2, 3, 4, 5].map((i) => `<i class="${i <= tier ? "on" : ""}"></i>`).join("");
    const diffStr = `${delta >= 0 ? "+" : ""}${delta.toFixed(1)}pp`;
    return {
      tier,
      label,
      diffStr,
      html: `<span class="bingo-meter tier-${tier}" aria-label="${label}">${bars}</span>`,
    };
  };

  // 携带笔记渲染：修复历史旧归档 3 项重复分数；星星数量表示经理的超能力星级（0 星不展示），星星颜色表示笔记品阶
  const renderNotesHtml = () => {
    let scores = Array.isArray(d.note_scores) ? d.note_scores.map((x) => Number(x)).filter((x) => x > 0) : [];
    const ranks = Array.isArray(d.note_ranks) ? d.note_ranks.map((x) => Number(x || 0)) : [];
    const spStars = Array.isArray(d.note_superpower_stars) ? d.note_superpower_stars.map((x) => Number(x || 0)) : [];
    // 兼容未重建的旧归档：若无 note_ranks 且长度为 3 且存在借用重复项，去重为两本
    if (scores.length === 3 && ranks.length === 0) {
      if (scores[0] === scores[2]) scores = [scores[1], scores[0]];
      else if (scores[0] === scores[1]) scores = [scores[0], scores[2]];
      else if (scores[1] === scores[2]) scores = [scores[0], scores[1]];
    }
    if (!scores.length) return "—";
    const items = scores.slice(0, 2).map((sc, idx) => {
      const spCnt = Math.max(0, Math.min(6, Number(spStars[idx] || 0)));
      const rk = Number(ranks[idx] || 0);
      const colorRank = rk >= 1 ? Math.min(7, rk) : 5;
      const rkName = noteTierName(rk);
      const starTip = `${rkName ? `${rkName}阶笔记 · ` : ""}经理的超能力 ${spCnt}★`;
      const starsHtml = spCnt > 0
        ? `<span class="note-stars rank-${colorRank}" title="${esc(starTip)}" aria-label="${esc(starTip)}">${"★".repeat(spCnt)}</span>`
        : "";
      return `<span class="note-score-item"><span>${sc}</span>${starsHtml}</span>`;
    });
    return `<span class="note-scores-row">${items.join('<span class="note-score-sep">+</span>')}</span>`;
  };
  const notesHtml = renderNotesHtml();
  const hasLuckBox = Number(d.train_luck_turns || 0) > 0;
  const hasBingoBox = Number(d.train_coop_turns || 0) > 0;
  const totalMetricBoxes = 5 + (hasLuckBox ? 1 : 0) + (hasBingoBox ? 1 : 0);
  const notesWideCls = (totalMetricBoxes % 4 === 3) ? " metric-box-wide" : "";
  const rec = computeRunRecords(state.overview);
  const runsVisible = state.view === "runs" && document.visibilityState !== "hidden" && area.offsetParent !== null;
  const pendingRunCels = runsVisible ? getPendingCelebrationsForRun(d) : [];
  const hasFreshBreakthrough = pendingRunCels.length > 0;
  const handoffInfo = computeHistoricalHandoff(state.overview, d);
  const handoffText = formatHandoffSummary(handoffInfo);

  let recordBadge = "";
  let celPalette = "gold";
  if (d.run_id && d.run_id === rec.globalBestId) {
    const sub = handoffInfo && handoffInfo.delta > 0 ? `+${handoffInfo.delta}` : "";
    recordBadge = renderCelebrationStampHtml({
      label: "全号最高",
      sub,
      theme: "gold",
      palette: "gold",
      isFresh: hasFreshBreakthrough,
    });
  } else if (d.run_id && rec.posBestIds.has(d.run_id)) {
    const sub = handoffInfo && handoffInfo.delta > 0 ? `+${handoffInfo.delta}` : "";
    const posLbl = handoffInfo && handoffInfo.throne_change && hasFreshBreakthrough
      ? `${d.main_pos || "同位"} 新王`
      : `${d.main_pos || "同位"} 最高`;
    recordBadge = renderCelebrationStampHtml({
      label: posLbl,
      sub,
      theme: "gold",
      palette: "gold",
      isFresh: hasFreshBreakthrough,
    });
  } else if (d.run_id && rec.charBestIds.has(d.run_id)) {
    const sub = handoffInfo && handoffInfo.delta > 0 ? `+${handoffInfo.delta}` : "";
    recordBadge = renderCelebrationStampHtml({
      label: "角色最高",
      sub,
      theme: "emerald",
      palette: "emerald",
      isFresh: hasFreshBreakthrough,
    });
    celPalette = "emerald";
  } else if (hasFreshBreakthrough) {
    const firstItem = pendingRunCels[0].item;
    recordBadge = renderCelebrationStampHtml({
      label: firstItem.kind === "pos_record" ? `${firstItem.pos || "同位"} 新纪录` : "突破新高",
      sub: firstItem.delta > 0 ? `+${firstItem.delta}` : "",
      theme: "gold",
      palette: "gold",
      isFresh: true,
    });
  }
  const isRecordRun = Boolean(recordBadge);
  const handoffBannerHtml = (isRecordRun && handoffText)
    ? `<div class="celebration-handoff-bar${hasFreshBreakthrough ? " is-fresh" : ""}"><span class="celebration-handoff-dot" aria-hidden="true">✦</span><span>${esc(handoffText)}</span></div>`
    : "";

  const foldPrefs = loadRunFoldPrefs();

  const slotPanelHtml = (() => {
    const slotList = Array.isArray(d.slot_machine_results) ? d.slot_machine_results : [];
    const totalSlots = slotList.length || Number(d.slot_machines || 0);
    if (totalSlots <= 0) return "";
    if (!slotList.length) {
      return renderCollapsibleRunPanel({
        foldKey: "slot_results",
        title: "经理转盘记录",
        summaryText: `共 ${totalSlots} 次 · 旧归档未记录明细，点击顶部「同步日志」可补齐`,
        bodyHtml: "",
        isOpen: false,
      });
    }
    const succCnt = slotList.filter((x) => x.reward_result === true).length;
    const failCnt = slotList.filter((x) => x.reward_result === false).length;
    const statGainSum = slotList.reduce((acc, x) => acc + (x.reward_type === "stat" && Number(x.delta || 0) > 0 ? Number(x.delta) : 0), 0);
    const goldGainSum = slotList.reduce((acc, x) => acc + (Number(x.gold_delta || 0) > 0 ? Number(x.gold_delta) : 0), 0);
    const sumParts = [`共 ${slotList.length} 次`, `成功 ${succCnt} / 失败 ${failCnt}`];
    if (statGainSum > 0) sumParts.push(`累计属性 +${statGainSum}`);
    if (goldGainSum > 0) sumParts.push(`累计金币 +${goldGainSum}`);
    const bodyHtml = `
      <div class="slot-results-grid">
        ${slotList.map((s) => {
          const isOk = s.reward_result === true;
          const isFail = s.reward_result === false;
          const cls = isOk ? "is-ok" : (isFail ? "is-fail" : "");
          const stBadge = isOk
            ? '<span class="badge badge-green">成功</span>'
            : (isFail ? '<span class="badge badge-red">失败</span>' : '<span class="badge badge-muted">未知</span>');
          const rndTag = Number(s.exp_round || 0) > 0 ? `R${s.exp_round}` : "";
          const tip = s.before != null && s.after != null
            ? `第 ${s.index} 次转盘${rndTag ? " (" + rndTag + ")" : ""}：${s.stat_name || ""} ${s.before} → ${s.after}`
            : `第 ${s.index} 次转盘${rndTag ? " (" + rndTag + ")" : ""}：${s.summary || ""}`;
          return `
            <div class="slot-result-chip ${cls}" title="${esc(tip)}">
              <div class="slot-result-head">
                <span class="slot-result-idx num">#${s.index}${rndTag ? " · " + rndTag : ""}</span>
                ${stBadge}
              </div>
              <div class="slot-result-body">${esc(s.summary || "—")}</div>
            </div>
          `;
        }).join("")}
      </div>
    `;
    return renderCollapsibleRunPanel({
      foldKey: "slot_results",
      title: "经理转盘记录",
      summaryText: sumParts.join(" · "),
      bodyHtml,
      isOpen: Boolean(foldPrefs.slot_results),
    });
  })();

  const superpowerPanelHtml = (() => {
    const hasSpField = d.note_superpower_trigger_stars != null || Array.isArray(d.note_superpower_events);
    const spEvents = Array.isArray(d.note_superpower_events) ? d.note_superpower_events : [];
    const trigStars = Number(d.note_superpower_trigger_stars || 0);
    const trigCnt = Number(d.note_superpower_trigger_count || 0);
    const carryStars = Number(d.note_superpower_carry_stars || 0);
    const carryCnt = Number(d.note_superpower_carry_count || 0);
    const statGain = Number(d.note_superpower_stat_gain || 0);
    const settleCnt = spEvents.length || Number(d.note_superpower_settle_count || 0);
    if (!hasSpField) {
      return renderCollapsibleRunPanel({
        foldKey: "note_superpower",
        title: "笔记 · 经理的超能力",
        summaryText: "早期历史归档（原始游戏日志已被清理，无法回溯；现存日志与后续新局均已自动统计）",
        bodyHtml: "",
        isOpen: false,
      });
    }
    if (carryStars <= 0 && trigStars <= 0 && settleCnt <= 0) return "";
    const sumParts = [
      `触发总星数 ${trigStars}★`,
      `触发 ${trigCnt} 次`,
    ];
    if (statGain > 0) sumParts.push(`累计全六维 +${statGain}`);
    if (carryStars > 0) sumParts.push(`开局携带 ${carryStars}★ (${carryCnt}条)`);
    if (settleCnt > 0) sumParts.push(`共 ${settleCnt} 次笔记结算`);
    const bodyHtml = spEvents.length ? `
      <div class="slot-results-grid">
        ${spEvents.map((ev) => {
          const hit = Number(ev.stars || 0) > 0;
          const cls = hit ? "is-ok" : "";
          const badge = hit
            ? `<span class="badge badge-green">+${ev.stars}★</span>`
            : '<span class="badge badge-muted">0★ 未触发</span>';
          const rndTag = Number(ev.exp_round || 0) > 0 ? `R${ev.exp_round}` : "";
          const items = Array.isArray(ev.items) ? ev.items : [];
          const bodyTxt = hit
            ? `${items.map((x) => `${x.star}★(全+${x.per_stat})`).join(" + ")} · 共+${ev.stat_gain}`
            : "本次笔记传承未触发经理的超能力";
          return `
            <div class="slot-result-chip ${cls}">
              <div class="slot-result-head">
                <span class="slot-result-idx num">第${ev.index}次传承${rndTag ? " · " + rndTag : ""}</span>
                ${badge}
              </div>
              <div class="slot-result-body">${esc(bodyTxt)}</div>
            </div>
          `;
        }).join("")}
      </div>
    ` : "";
    return renderCollapsibleRunPanel({
      foldKey: "note_superpower",
      title: "笔记 · 经理的超能力",
      summaryText: sumParts.join(" · "),
      bodyHtml,
      isOpen: Boolean(foldPrefs.note_superpower),
    });
  })();

  area.innerHTML = `
    <section class="panel">
      <div class="run-hero">
        <div class="run-hero-left">
          ${avatarHtml(d.main_head, d.main_name, "avatar-lg")}
          <div>
            <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
              <h2 class="panel-title" style="font-size:18px">${esc(d.main_name)}</h2>
              <span class="badge">${esc(d.main_pos || "?")}</span>
              <span class="panel-sub" style="margin:0">${esc(formatRunTimeRange(d))} · #${d.seq_no}</span>
            </div>
            <div class="panel-sub" style="margin-top:4px">${esc(d.lineup)}</div>
          </div>
        </div>
        <div style="text-align:right">
          <div style="display:flex;align-items:center;justify-content:flex-end;gap:8px;flex-wrap:wrap">
            ${recordBadge}
            ${renderNoteEggBadge(d, false)}
            <div class="run-hero-score num ${isRecordRun ? "is-record" : ""}">${d.final_rank.toLocaleString()}</div>
          </div>
          <div class="panel-sub">六维总和 ${d.stat_sum.toLocaleString()}</div>
        </div>
      </div>
      ${handoffBannerHtml}

      <div class="metric-strip">
        <div class="metric-box">
          <div class="metric-box-label">军师吻合率</div>
          <div class="metric-box-val num">${d.coach_match_pct.toFixed(1)}%</div>
        </div>
        <div class="metric-box">
          <div class="metric-box-label">回合平均 EV 差</div>
          <div class="metric-box-val num">${d.avg_turn_ev_loss.toFixed(1)}</div>
        </div>
        ${Number(d.train_luck_turns || 0) > 0 ? (() => {
          const ld = Number(d.train_luck_diff || 0);
          const lCls = ld >= 30 ? "diff-pos" : ld <= -30 ? "diff-neg" : "";
          const lTxt = (ld >= 0 ? "+" : "") + Math.round(ld);
          const failSub = Number(d.train_fail_count || 0) > 0 ? ` <span class="diff-neg" style="font-size:12px">(败${d.train_fail_count})</span>` : "";
          const lTip = `基于日志 total_bonus 近似推算（共 ${d.train_luck_turns} 训）：估算实得六维 ${Math.round(Number(d.train_actual_stat_est_sum || 0))} vs 期望 ${Math.round(Number(d.train_expected_stat_sum || 0))}，正值偏欧、负值偏黑`;
          return `
            <div class="metric-box" title="${esc(lTip)}">
              <div class="metric-box-label">训练运气 (估)</div>
              <div class="metric-box-val num ${lCls}">${lTxt}${failSub}</div>
            </div>
          `;
        })() : ""}
        ${hasBingoBox ? (() => {
          const bCnt = Number(d.train_bingo_count || 0);
          const cTurns = Number(d.train_coop_turns || 0);
          const bPct = Number(d.train_bingo_pct ?? (cTurns > 0 ? (bCnt / cTurns * 100) : 0));
          const totalTrains = Number(d.train_count || cTurns);
          const soloCnt = Math.max(0, totalTrains - cTurns - Number(d.train_fail_count || 0));
          const soloTxt = soloCnt > 0 ? `，另有 ${soloCnt} 训单人无同伴` : "";
          const meter = renderBingoMeter(bPct);
          const avgSrc = bingoStats.count >= 3 ? `历史 ${bingoStats.count} 局均值 ${bingoStats.avg.toFixed(1)}%` : `基准均值 ${bingoStats.avg.toFixed(1)}%`;
          const bTip = `全员表情一致 ${bCnt} 次 / 有效合训 ${cTurns} 训（总训练 ${totalTrains} 训${soloTxt}），一致率 ${bPct.toFixed(1)}% · 档位：${meter.label}（较${avgSrc} ${meter.diffStr}）`;
          return `
            <div class="metric-box" title="${esc(bTip)}">
              <div class="metric-box-label">表情一致</div>
              <div class="metric-box-val num">${bCnt}/${cTurns} <span style="font-size:12px;color:var(--text-dim)">(${bPct.toFixed(1)}%)</span>${meter.html}</div>
            </div>
          `;
        })() : ""}
        <div class="metric-box">
          <div class="metric-box-label">器材 T12 / T15 满</div>
          <div class="metric-box-val num">${d.crit_maxed_by_t12} / ${d.crit_maxed_by_t15} <span style="font-size:12px;color:var(--text-dim)">(共${d.crit_equip_total})</span></div>
        </div>
        <div class="metric-box">
          <div class="metric-box-label">商店买 / 经理转盘</div>
          <div class="metric-box-val num">${d.store_buys} / ${d.slot_machines}${(Number(d.slot_success_count || 0) + Number(d.slot_fail_count || 0)) > 0 ? ` <span style="font-size:12px;color:var(--text-dim)">(${d.slot_success_count}中${d.slot_fail_count}黑)</span>` : ""}</div>
        </div>
        <div class="metric-box${notesWideCls}">
          <div class="metric-box-label">携带笔记总分</div>
          <div class="metric-box-val num">${notesHtml}</div>
        </div>
      </div>
    </section>

    <section class="panel">
      <div class="panel-head">
        <h3 class="panel-title">六维实得 vs 属性上限</h3>
        <span class="panel-sub">爆发次数 ${d.mgr_explosive} · 最低属性 ${d.min_stat} · 最高 ${d.max_stat}</span>
      </div>
      <div class="stats-grid">${statsHtml}</div>
      ${eqHtml}
    </section>

    <section class="panel">
      <div class="panel-head">
        <h3 class="panel-title">主要分歧回合</h3>
      </div>
      ${subHtml}
      ${timelineHtml}
    </section>

    ${slotPanelHtml}

    ${superpowerPanelHtml}
  `;

  area.querySelectorAll("details.run-fold-panel[data-fold-key]").forEach((el) => {
    el.addEventListener("toggle", () => {
      saveRunFoldPref(el.dataset.foldKey, el.open);
    });
  });
  bindStampReplayButtons(area);
  if (hasFreshBreakthrough) {
    consumePendingKeys(pendingRunCels.map((x) => x.key));
    requestAnimationFrame(() => {
      const stampEl = area.querySelector(".celebration-stamp");
      if (stampEl) triggerStampPop(stampEl);
      burstCelebration(stampEl || area.querySelector(".run-hero-score") || area, {
        palette: celPalette,
        count: 34,
      });
    });
  }
  setSoftLoading(area, false);
  triggerTempClass(area, "hc-swap-in", 210);
}

export async function renderRunCompare(idA, idB) {
  const area = $("runs-detail-area");
  const bothCached = Boolean(state.runDetailCache[idA] && state.runDetailCache[idB]);
  if (!bothCached) {
    if (hasSubstantialContent(area)) {
      setSoftLoading(area, true);
    } else {
      area.innerHTML = '<div class="panel empty-state">正在加载双局对比…</div>';
    }
  }
  const [a, b] = await Promise.all([fetchRunDetail(idA), fetchRunDetail(idB)]);
  setSoftLoading(area, false);
  if (!a || !b) {
    area.innerHTML = '<div class="panel empty-state">无法加载对比数据</div>';
    return;
  }

  const diffSpan = (v, invert) => {
    const n = Number(v);
    if (Math.abs(n) < 0.05) return '<span style="color:var(--text-dim)">0</span>';
    const good = invert ? n < 0 : n > 0;
    const sign = n > 0 ? "+" : "";
    const txt = Number.isInteger(n) ? `${sign}${n}` : `${sign}${n.toFixed(1)}`;
    return `<span class="${good ? "diff-pos" : "diff-neg"}">${txt}</span>`;
  };

  const rows = [
    ["最终评分", a.final_rank, b.final_rank, b.final_rank - a.final_rank, false],
    ["六维总和", a.stat_sum, b.stat_sum, b.stat_sum - a.stat_sum, false],
    ...STAT_LIST.map((st) => {
      const va = Number((a.final_stats || {})[st.id] || 0);
      const vb = Number((b.final_stats || {})[st.id] || 0);
      return [`属性 · ${st.name}`, `${va} / ${(a.prop_max || {})[st.id] || "-"}`, `${vb} / ${(b.prop_max || {})[st.id] || "-"}`, vb - va, false];
    }),
    ["军师吻合率", a.coach_match_pct.toFixed(1) + "%", b.coach_match_pct.toFixed(1) + "%", b.coach_match_pct - a.coach_match_pct, false],
    ["回合平均 EV 差", a.avg_turn_ev_loss.toFixed(1), b.avg_turn_ev_loss.toFixed(1), b.avg_turn_ev_loss - a.avg_turn_ev_loss, true],
    ...(Number(a.train_luck_turns || 0) > 0 && Number(b.train_luck_turns || 0) > 0 ? [[
      "训练运气 (估)",
      (Number(a.train_luck_diff || 0) >= 0 ? "+" : "") + Math.round(Number(a.train_luck_diff || 0)),
      (Number(b.train_luck_diff || 0) >= 0 ? "+" : "") + Math.round(Number(b.train_luck_diff || 0)),
      Math.round(Number(b.train_luck_diff || 0) - Number(a.train_luck_diff || 0)),
      false,
    ]] : []),
    ...(Number(a.train_coop_turns || 0) > 0 && Number(b.train_coop_turns || 0) > 0 ? [[
      "表情一致",
      `${Number(a.train_bingo_count || 0)} / ${Number(a.train_coop_turns || 0)} (${Number(a.train_bingo_pct || 0).toFixed(1)}%)`,
      `${Number(b.train_bingo_count || 0)} / ${Number(b.train_coop_turns || 0)} (${Number(b.train_bingo_pct || 0).toFixed(1)}%)`,
      Number(b.train_bingo_pct || 0) - Number(a.train_bingo_pct || 0),
      false,
    ]] : []),
    ["器材 T15 满级数", a.crit_maxed_by_t15, b.crit_maxed_by_t15, b.crit_maxed_by_t15 - a.crit_maxed_by_t15, false],
    ["商店购买数", a.store_buys, b.store_buys, b.store_buys - a.store_buys, false],
    ["经理转盘", `${a.slot_machines}${Number(a.slot_success_count || 0) + Number(a.slot_fail_count || 0) > 0 ? ` (${a.slot_success_count}中${a.slot_fail_count}黑)` : ""}`, `${b.slot_machines}${Number(b.slot_success_count || 0) + Number(b.slot_fail_count || 0) > 0 ? ` (${b.slot_success_count}中${b.slot_fail_count}黑)` : ""}`, b.slot_machines - a.slot_machines, false],
    ["笔记继承彩蛋", a.note_egg_seen === true ? `有 (${a.note_egg_seen_count || 1}次)` : (a.note_egg_seen === false ? "无" : "未统计"), b.note_egg_seen === true ? `有 (${b.note_egg_seen_count || 1}次)` : (b.note_egg_seen === false ? "无" : "未统计"), Number(b.note_egg_seen_count || 0) - Number(a.note_egg_seen_count || 0), false],
    ["经理的超能力", a.note_superpower_trigger_stars != null ? `${a.note_superpower_trigger_stars}★ (${a.note_superpower_trigger_count || 0}次/+${a.note_superpower_stat_gain || 0})` : "未统计", b.note_superpower_trigger_stars != null ? `${b.note_superpower_trigger_stars}★ (${b.note_superpower_trigger_count || 0}次/+${b.note_superpower_stat_gain || 0})` : "未统计", Number(b.note_superpower_trigger_stars || 0) - Number(a.note_superpower_trigger_stars || 0), false],
  ];

  swapContentSmoothly(area, () => {
    area.innerHTML = `
      <section class="panel">
        <div class="panel-head">
          <div>
            <h2 class="panel-title">双局对比（B 相对 A 差值）</h2>
            <p class="panel-sub">A：${esc(a.main_name)} ${a.final_rank} (${esc(a.date_label)}) &nbsp;vs&nbsp; B：${esc(b.main_name)} ${b.final_rank} (${esc(b.date_label)})</p>
          </div>
          <button type="button" class="action-btn" id="btn-exit-cmp">退出对比</button>
        </div>
        <div class="table-wrap">
          <table class="data-table">
            <thead>
              <tr><th>指标</th><th>A · ${esc(a.main_name)} (${a.final_rank})</th><th>B · ${esc(b.main_name)} (${b.final_rank})</th><th>B - A</th></tr>
            </thead>
            <tbody>
              ${rows.map(([label, va, vb, diff, inv]) => `
                <tr>
                  <td style="font-weight:600">${esc(label)}</td>
                  <td>${esc(va)}</td>
                  <td>${esc(vb)}</td>
                  <td>${diffSpan(diff, inv)}</td>
                </tr>
              `).join("")}
            </tbody>
          </table>
        </div>
      </section>
    `;

    $("btn-exit-cmp").addEventListener("click", () => {
      state.compareIds = [];
      renderRunsList();
      selectRun(b.run_id);
    });
  }, { animateHeight: false, fade: true });
}
