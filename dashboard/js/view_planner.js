import { state, hooks } from "./state.js";
import { $, esc, avatarHtml, equipIcoHtml, formatEquipTier, noteTierBadgeHtml } from "./utils.js";
import { apiGet } from "./api.js";

export function initBoxControls() {
  const box = state.box;
  if (!box) return;
  const sel = $("planner-char-select");
  const chars = box.characters.slice().sort((a, b) => Number(b.owned) - Number(a.owned) || b.best_rank - a.best_rank);
  sel.innerHTML = chars.map((c) =>
    `<option value="${c.id}">${c.owned ? "★ " : ""}${esc(c.short_name)} · ${esc(c.pos)}${c.best_rank ? " (" + c.best_rank + ")" : ""}</option>`
  ).join("");
  if (chars.some((c) => c.id === state.plannerCharId)) {
    sel.value = String(state.plannerCharId);
  } else if (chars.length) {
    state.plannerCharId = chars[0].id;
    sel.value = String(chars[0].id);
  }
  hooks.renderBoxSubTab?.();
}

export async function loadPlanner() {
  if (!state.online) {
    $("planner-notes-body").innerHTML = '<div class="empty-state">离线快照模式下不支持实时配对运算，请先启动本地作战室服务</div>';
    $("planner-equips-body").innerHTML = "";
    return;
  }
  $("planner-notes-body").innerHTML = '<div class="empty-state">正在计算最优笔记配对方案…</div>';
  $("planner-equips-body").innerHTML = '<div class="empty-state">正在计算最优器材配装方案…</div>';
  try {
    const qs = new URLSearchParams({
      char_id: String(state.plannerCharId),
      mode: state.plannerMode,
      focus: state.plannerFocus,
    });
    state.plannerData = await apiGet("/api/planner?" + qs.toString());
    renderPlanner();
  } catch (err) {
    $("planner-notes-body").innerHTML = `<div class="empty-state">加载失败：${esc(err.message)}</div>`;
  }
}

export function renderPlanner() {
  const p = state.plannerData;
  if (!p) return;
  const c = p.character;
  const op = p.offense_profile || null;
  const curSkillMode = p.skill_mode === "combat" ? "combat" : "score";
  const stanceTip = "中投好手 / 近框擅长 / 远投擅长看的是起手选卡站位，与最终扣篮或投篮动作无关；冲筐扣篮/上篮手多在中距起手";

  let offenseStripHtml = "";
  if (op && op.archetype_label) {
    const prefers = Array.isArray(op.prefer_hints) ? op.prefer_hints.filter(Boolean) : [];
    const avoids = Array.isArray(op.avoid_hints) ? op.avoid_hints.filter(Boolean) : [];
    const hintBits = [];
    if (prefers.length) {
      hintBits.push(`<span class="offense-hint offense-hint-good">高优：${esc(prefers.join(" · "))}</span>`);
    }
    if (avoids.length) {
      hintBits.push(`<span class="offense-hint offense-hint-avoid">慎选：${esc(avoids.join(" · "))}</span>`);
    }
    offenseStripHtml = `
      <div class="offense-profile-strip">
        <span class="badge badge-orange" title="角色终结主攻类型">🔥 ${esc(op.archetype_label)}</span>
        <span class="badge badge-blue" title="${esc(stanceTip)}">📍 ${esc(op.stance_label || "均衡站位")}</span>
        ${hintBits.join('<span class="offense-hint-sep">·</span>')}
      </div>
    `;
  }

  const pvpNote = p.equipments.owned_pvp_note || p.equipments.wish_headline || "";
  $("planner-char-banner").innerHTML = `
    <div class="char-banner-main">
      <div class="char-banner-left">
        ${avatarHtml(c.head, c.short_name, "avatar-lg")}
        <div class="char-banner-meta">
          <div style="font-size:16px;font-weight:700">${esc(c.show_name || c.short_name)} <span class="badge badge-blue">${esc(c.best_pos)}</span></div>
          <div class="panel-sub">定位：${esc(c.roles_str || "—")} · 主练：${esc((c.recommend_train || []).join(" / "))}</div>
          ${offenseStripHtml}
        </div>
      </div>
      <div class="char-banner-top-right">
        <div class="skill-mode-bar" title="切换选技模式后实时写入配置，同步游戏内 HUD 与控制台">
          <span class="skill-mode-label">选技</span>
          <div class="seg" id="planner-skill-mode-seg">
            <button type="button" class="seg-btn ${curSkillMode === "score" ? "active" : ""}" data-smode="score" title="品质优先保总评，同品质内按双维契合排序">🏆 评分</button>
            <button type="button" class="seg-btn ${curSkillMode === "combat" ? "active" : ""}" data-smode="combat" title="实战优先：契合核心白技可反超空转错配金卡">⚔️ 实战</button>
          </div>
          <span id="planner-skill-mode-msg" class="skill-mode-msg"></span>
        </div>
        <button id="btn-jump-compat-core" class="action-btn action-btn-sm" type="button">▸ 查相性沙盒</button>
      </div>
    </div>
    ${pvpNote ? `<div class="char-banner-note panel-sub">${esc(pvpNote)}</div>` : ""}
  `;

  const seg = $("planner-skill-mode-seg");
  if (seg) {
    seg.querySelectorAll("button[data-smode]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const nextMode = btn.dataset.smode === "combat" ? "combat" : "score";
        const msgEl = $("planner-skill-mode-msg");
        if (!state.online) {
          if (msgEl) msgEl.textContent = "离线快照不支持同步";
          return;
        }
        if (state.plannerData && state.plannerData.skill_mode === nextMode) return;
        try {
          const resp = await fetch("/api/hud-config", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ skill_mode: nextMode }),
          });
          const data = await resp.json();
          if (!resp.ok || !data.ok) {
            throw new Error(data.error || `HTTP ${resp.status}`);
          }
          const applied = data.skill_mode === "combat" ? "combat" : "score";
          if (state.plannerData) state.plannerData.skill_mode = applied;
          seg.querySelectorAll("button[data-smode]").forEach((b) => {
            b.classList.toggle("active", b.dataset.smode === applied);
          });
          if (msgEl) {
            msgEl.textContent = applied === "combat" ? "已切实战 · HUD同步" : "已切评分 · HUD同步";
            clearTimeout(seg._msgTimer);
            seg._msgTimer = setTimeout(() => {
              if (msgEl) msgEl.textContent = "";
            }, 2000);
          }
        } catch (err) {
          if (msgEl) msgEl.textContent = `切换失败: ${err.message}`;
        }
      });
    });
  }

  const jumpBtn = $("btn-jump-compat-core");
  if (jumpBtn) {
    jumpBtn.addEventListener("click", () => {
      hooks.openCompatForCore?.(c.id, true);
    });
  }
  renderPlannerNotes();
  renderPlannerEquips();
}

export function renderPlannerNotes() {
  const p = state.plannerData;
  if (!p) return;
  const host = $("planner-notes-body");
  const tab = state.plannerNoteTab;

  if (tab === "breeder") {
    const ab = p.notes.auto_breeders || {};
    const owned = ab.same_pos_owned || [];
    const fallbackAll = ab.same_pos_all || [];
    const rows = owned.length ? owned : fallbackAll;
    const isAllFallback = !owned.length && fallbackAll.length > 0;
    host.innerHTML = rows.length ? `
      ${isAllFallback ? '<div class="panel-sub" style="margin-bottom:8px">◆ 暂未同步个人角色池，以下展示全图鉴原生同位置高相性种马推荐</div>' : ""}
      <div class="table-wrap">
        <table class="data-table">
          <thead><tr><th>${isAllFallback ? "同位置种马（全图鉴）" : "同位置种马（已拥有）"}</th><th>双边关系分</th><th>现有自备最高</th><th>主练</th></tr></thead>
          <tbody>
            ${rows.slice(0, 8).map((x) => `
              <tr>
                <td style="display:flex;align-items:center;gap:8px">${avatarHtml(x.head, x.actor_name, "avatar-sm")}<strong>${esc(x.actor_name)}</strong></td>
                <td class="badge-blue" style="font-weight:700">${x.rel_to_core} / ${x.rel_from_core}</td>
                <td>${x.best_own_rank ? noteTierBadgeHtml(x.best_own_rank, x.best_own_score) : '<span style="color:var(--text-dim)">暂无</span>'}</td>
                <td style="color:var(--text-muted)">${esc((x.rec_train || []).join("/"))}</td>
              </tr>
            `).join("")}
          </tbody>
        </table>
      </div>
    ` : '<div class="empty-state">暂无同位置种马数据</div>';
    return;
  }

  let combos = tab === "own" ? (p.notes.pure_own_combos || []) : (p.notes.borrow_combos || []);
  let isGenericFallback = false;
  if (!combos.length && (p.notes.generic_combos || []).length) {
    combos = p.notes.generic_combos;
    isGenericFallback = true;
  }
  if (!combos.length) {
    host.innerHTML = '<div class="empty-state">当前笔记池暂无可用配对</div>';
    return;
  }

  const renderMiniNote = (n, tag) => `
    <div class="note-mini">
      ${avatarHtml(n.head, n.actor_name, "avatar-sm")}
      <div class="note-mini-body">
        <div class="note-mini-title">
          <span>${esc(n.actor_name)}</span>
          ${n.rank ? noteTierBadgeHtml(n.rank, n.score) : '<span class="badge">通用搭档</span>'}
          ${n.friend ? `<span class="badge badge-gold">借:${esc(n.friend)}</span>` : `<span class="badge">${esc(tag)}</span>`}
        </div>
        <div class="note-mini-sub">相性 ${n.rel}${n.harmony_bonus ? `+${n.harmony_bonus}` : ""}${n.highlights ? ` · ${esc(n.highlights)}` : (isGenericFallback ? " · 基础关系分（带对应专属契合更高）" : " · 无高亮词条")}</div>
      </div>
    </div>
  `;

  const bannerHtml = isGenericFallback
    ? '<div class="panel-sub" style="margin-bottom:8px">◆ 暂未同步个人笔记池，以下基于全角色关系矩阵给出通用最高契合双搭档参考（优先挑选带对应主属性上限词条的高分笔记）</div>'
    : "";
  host.innerHTML = bannerHtml + `<div class="combo-list">${combos.slice(0, 5).map((cb, idx) => `
    <div class="combo-card">
      <div class="combo-head">
        <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">
          <span class="badge ${idx === 0 ? "badge-green" : "badge-blue"}">#${idx + 1} 契合 ${cb.total_compat} (${esc(cb.rank_name)})</span>
          <span class="badge">${cb.learn_times}次学 · 期望 ${cb.expected_triggers} 词条</span>
        </div>
        <span class="panel-sub" style="margin:0">${isGenericFallback ? "全图鉴 0★ 基准相性" : `均分 ${cb.avg_note_score} · 匹配上限 +${cb.matched_cap_gain}`}</span>
      </div>
      <div class="combo-pair">
        ${renderMiniNote(cb.note1, isGenericFallback ? "搭档1" : "自备")}
        ${renderMiniNote(cb.note2, isGenericFallback ? "搭档2" : (tab === "own" ? "自备" : "借用"))}
      </div>
    </div>
  `).join("")}</div>`;
}

export function renderPlannerEquips() {
  const p = state.plannerData;
  if (!p) return;
  const eq = p.equipments;
  const isOwned = state.plannerEquipTab === "owned";
  let list = eq.owned_loadout || [];
  let pat = eq.owned_pattern || {};
  let ownedEmptyFallback = false;
  if (isOwned && list.length <= 1 && (eq.bis_loadout || []).length) {
    list = eq.bis_loadout;
    pat = eq.bis_pattern || {};
    ownedEmptyFallback = true;
  } else if (!isOwned) {
    if (state.plannerMode === "pvp_22") {
      list = eq.pvp_22_loadout || eq.bis_loadout || [];
      pat = eq.pvp_22_pattern || {};
    } else if (state.plannerMode === "pvp_31") {
      list = eq.pvp_31_loadout || eq.bis_loadout || [];
      pat = eq.pvp_31_pattern || {};
    } else {
      list = eq.bis_loadout || [];
      pat = eq.bis_pattern || {};
    }
  }

  const host = $("planner-equips-body");
  const fallbackHint = ownedEmptyFallback
    ? '<div class="panel-sub" style="margin-bottom:8px">◆ 暂未同步个人自有器材池，以下自动展示全图鉴通用毕业 5 卡方案作为参考</div>'
    : "";
  const patHtml = pat && pat.tag ? `<div style="margin-bottom:10px"><span class="badge badge-blue">${esc(pat.tag)}</span></div>` : "";
  host.innerHTML = fallbackHint + patHtml + `<div class="equip-loadout-list">${list.map((it) => {
    const bFriends = Array.isArray(it.borrow_friends) ? it.borrow_friends.filter(Boolean) : [];
    const bLender = it.borrow_lender || (bFriends.length ? bFriends[0] : "");
    const borrowTitle = bFriends.length ? `可借好友：${bFriends.join("、")}` : "好友满破助战借用";
    const borrowBadge = it.is_borrow
      ? `<span class="badge badge-gold" title="${esc(borrowTitle)}">${bLender ? `借满破 · 找 ${esc(bLender)}` : "借满破"}</span>`
      : `<span class="badge badge-blue">${it.awake_level}觉</span>`;
    const extraLendersHint = (it.is_borrow && bFriends.length > 1)
      ? ` · 可借：${bFriends.slice(0, 3).join(" / ")}`
      : "";
    const verifyBadge = it.needs_verify
      ? `<span class="badge" style="opacity:.82" title="${esc(it.verify_hint || "部分字段待实机详情截图核验")}">待核验</span>`
      : "";
    return `
    <div class="equip-row-card ${it.is_borrow ? "borrow" : ""}">
      ${equipIcoHtml(it.icon, it.name)}
      <div class="equip-row-info">
        <div class="equip-row-title">
          <span>${esc(it.name)}</span>
          <span class="badge">${esc(it.preferred_training)}</span>
          ${borrowBadge}
          <span class="badge ${it.skill_ok ? "badge-green" : "badge-red"}">${it.skill_ok ? "金技生效" : "金技空转"}</span>
          ${verifyBadge}
        </div>
        <div class="equip-row-sub">${esc(it.skill_name || "")} · ${esc(it.train_match || "")} · ${esc(formatEquipTier(it.community_tier, it.stat_tier, "SSR"))}${esc(extraLendersHint)}</div>
      </div>
    </div>
  `;
  }).join("")}</div>`;
}
