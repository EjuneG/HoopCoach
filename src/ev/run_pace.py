#!/usr/bin/env python3
"""
ev/run_pace.py — 账号离线经验贝叶斯先验 + 局内发育流速后验 + 统一属性上限/撞顶 EV 预测内核（DAG L3）。

设计原则（严格纯函数、零磁盘 I/O）：
1. 离线先验聚合（`build_account_pace_prior` / `build_account_pace_prior_table`）仅接收内存中的完赛记录列表，
   绝不在 `src/ev/` 内读磁盘；由外层实时 HUD（`live_coach` / `log_mirror` / `linux_diegetic_hud`）加载并经
   `state["player_pace_profile"]` 或 `state["player_pace_profiles"]` 显式注入。
2. 零污染兜底：离线回放（`run_replayer` / `ev_golden_gate`）、单测及公开版新号（`sample_n == 0` 或未注入）
   100% 退回纯理论 + 当局面板后验；老剧本 `ch5` 在未显式注入先验时严格保持 `estimate_cap_raw_flow` 0.000 零漂移。
3. 一源多用：统一服务于暴风雪大成功增量上限（`blizzard.py`）、建筑双上限与末期上限（`calc_blizzard_cap_ev_single`）、
   剧情事件 `+上限`（`events.py`）以及后续前瞻防撞墙撞顶概率查询（`predict_dim_cap_hit_prob`）。
"""

from __future__ import annotations

import math
from typing import Any, Optional

from coach_catalogs import STAT_NAMES, get_active_focus, get_char_rec_stats
from edu_state_machine import infer_exp_round, is_blizzard_chapter

from .primitives import (
    blizzard_has_building_lv,
    blizzard_sat_rounds_for_state,
    calc_raw_cap_headroom,
    estimate_cap_raw_flow,
    get_blizzard_store_eff_ppa,
    softplus,
)
from .strategy import fast_strategy_archetype

# 理论基准终局「折半前等效原始总属性」（对应各剧本/流派常规中配完赛基线，作为经验贝叶斯冷启动锚点）
THEORY_FINAL_RAW_TOTAL_BY_BUCKET: dict[tuple[int, str], float] = {
    (6, "store"): 14000.0,
    (6, "gacha"): 12800.0,
    (6, "training"): 11200.0,
    (6, "minigame"): 11500.0,
    (7, "store"): 11200.0,
    (7, "gacha"): 10500.0,
    (7, "training"): 9800.0,
    (7, "minigame"): 10000.0,
    (5, "store"): 11600.0,
    (5, "gacha"): 11400.0,
    (5, "training"): 11200.0,
    (5, "minigame"): 11000.0,
}

_DEFAULT_THEORY_FINAL_RAW_TOTAL = 11200.0
_STAT_NAME_TO_ID: dict[str, int] = {str(v): int(k) for k, v in STAT_NAMES.items()}
_KNOWN_ARCHETYPES = ("store", "gacha", "training", "minigame")


def _safe_int(val: Any, default: int = 0) -> int:
    if isinstance(val, bool) or val is None:
        return default
    try:
        return int(val)
    except (TypeError, ValueError):
        return default


def _safe_float(val: Any, default: float = 0.0) -> float:
    if isinstance(val, bool) or val is None:
        return default
    try:
        f = float(val)
        return f if math.isfinite(f) else default
    except (TypeError, ValueError):
        return default


def _safe_count(val: Any) -> int:
    if isinstance(val, (list, tuple, set, dict)):
        return len(val)
    return max(0, _safe_int(val, 0))


def _clamp(x: float, lo: float, hi: float) -> float:
    return lo if x < lo else (hi if x > hi else x)


def _quantile_sorted(sorted_vals: list[float], q: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return float(sorted_vals[0])
    pos = _clamp(q, 0.0, 1.0) * (len(sorted_vals) - 1)
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return float(sorted_vals[lo])
    frac = pos - lo
    return float(sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac)


def panel_value_to_raw(val: Any) -> float:
    """将单维面板属性还原为 1200 折半前的等效原始属性点。"""
    v = max(0, _safe_int(val, 0))
    return float(v if v <= 1200 else 1200 + (v - 1200) * 2)


def raw_stat_total_from_panel(stats: Optional[dict]) -> float:
    """计算六维面板 `101..106` 对应的折半前总原始属性。"""
    if not isinstance(stats, dict):
        return 0.0
    total = 0.0
    for sk in range(101, 107):
        raw_v = stats.get(sk)
        if raw_v is None:
            raw_v = stats.get(str(sk), 0)
        total += panel_value_to_raw(raw_v)
    return total


def infer_run_record_archetype(run: dict) -> str:
    """从 `detailed_runs.json` 单局归档记录推断所属流派（`store` / `gacha` / `training` / `minigame`）。"""
    if not isinstance(run, dict):
        return "training"
    explicit = str(run.get("archetype") or run.get("strategy") or "").strip().lower()
    if explicit:
        if "store" in explicit or "shop" in explicit or "商店" in explicit:
            return "store"
        if "gacha" in explicit or "slot" in explicit or "扭蛋" in explicit:
            return "gacha"
        if "mini" in explicit or "小游戏" in explicit:
            return "minigame"
        if "train" in explicit or "训练" in explicit:
            return "training"

    store_cnt = _safe_count(run.get("normal_store_buy_cnt"))
    if store_cnt <= 0:
        store_cnt = _safe_count(run.get("store_buys"))
    slot_cnt = _safe_count(run.get("slot_machine_cnt"))
    if slot_cnt <= 0:
        slot_cnt = _safe_count(run.get("slot_machines"))

    if store_cnt >= 40:
        return "store"
    if slot_cnt >= 10:
        return "gacha"
    return "training"


def estimate_run_censored_raw_total(run: dict) -> tuple[float, int]:
    """
    计算单局完赛记录的等效原始总属性，并对命中上限的维度执行温和右删失（Censored Data）补偿：
    - 防止高频撞顶的高练度账号因毕业面板被 `prop_max` 截断而反被低估真实产出流速；
    - 返回 `(compensated_raw_total, capped_dim_count)`。
    """
    if not isinstance(run, dict):
        return 0.0, 0
    fs = run.get("final_stats") or {}
    pm = run.get("prop_max") or {}
    if not isinstance(fs, dict):
        return 0.0, 0

    capped_names = set()
    raw_capped_list = run.get("capped_stats") or []
    if isinstance(raw_capped_list, (list, tuple, set)):
        for item in raw_capped_list:
            s = str(item or "").strip()
            if s:
                capped_names.add(s)

    raw_total = 0.0
    comp_total = 0.0
    capped_cnt = 0
    for sk in range(101, 107):
        v = _safe_int(fs.get(sk, fs.get(str(sk), 0)), 0)
        m = _safe_int(pm.get(sk, pm.get(str(sk), 0)), 0) if isinstance(pm, dict) else 0
        raw_v = panel_value_to_raw(v)
        raw_total += raw_v
        st_name = STAT_NAMES.get(sk, "")
        is_capped = (m >= 1200 and v >= m) or (bool(st_name) and st_name in capped_names)
        if is_capped and raw_v > 0.0:
            capped_cnt += 1
            # 右删失温和补偿：折半前 90~260 原始点（约 45~130 面板溢顶余量）
            comp_total += _clamp(0.08 * raw_v, 90.0, 260.0)
    return raw_total + comp_total, capped_cnt


def get_theory_final_raw_total(chapter_cfg_id: int, archetype: str) -> float:
    """返回指定剧本与流派的理论基准终局折半前总原始属性。"""
    arch = str(archetype or "training").strip().lower()
    if arch not in _KNOWN_ARCHETYPES:
        arch = "training"
    return float(THEORY_FINAL_RAW_TOTAL_BY_BUCKET.get((int(chapter_cfg_id), arch), _DEFAULT_THEORY_FINAL_RAW_TOTAL))


def _run_recency_key(run: dict, idx: int) -> tuple[str, str, int]:
    ended = str(run.get("ended_at") or "").strip()
    started = str(run.get("started_at") or "").strip()
    rid = str(run.get("run_id") or "").strip()
    return (ended or started or rid, rid, idx)


def build_account_pace_prior(
    runs: Optional[list[dict]],
    *,
    chapter_cfg_id: int,
    archetype: str,
    my_eid: str = "",
    max_recent: int = 12,
    prior_k: float = 3.0,
    min_stat_sum: int = 6500,
) -> dict:
    """
    基于作战室历史完赛归档（纯内存列表）构建 `(chapter_cfg_id, archetype)` 维度的经验贝叶斯账号先验：
    - 过滤同剧本、同流派、完赛有效（`stat_sum >= min_stat_sum`）的最近 `max_recent` 局；
    - 对撞顶维度施加温和右删失补偿；
    - 样本数 `n == 0` 时平滑退回纯理论先验（`prior_pace_scale = 1.0`, `source = "theory_only"`）；
    - `n > 0` 时按 `w = n / (n + prior_k)` 融合个人目标分位（`0.65 * median + 0.35 * p75`）与理论基线。
    """
    cid = int(chapter_cfg_id)
    arch = str(archetype or "training").strip().lower()
    if arch not in _KNOWN_ARCHETYPES:
        arch = "training"
    theory_raw = get_theory_final_raw_total(cid, arch)
    eid_norm = str(my_eid or "").strip()

    matched: list[tuple[tuple[str, str, int], float, int]] = []
    if isinstance(runs, list):
        for idx, r in enumerate(runs):
            if not isinstance(r, dict):
                continue
            r_cid = _safe_int(r.get("chapter_cfg_id"), -1)
            if r_cid != cid:
                continue
            if eid_norm:
                r_eid = str(r.get("my_eid") or "").strip()
                if r_eid and r_eid != eid_norm:
                    continue
            stat_sum = _safe_int(r.get("stat_sum"), 0)
            if stat_sum <= 0 and isinstance(r.get("final_stats"), dict):
                fs = r["final_stats"]
                stat_sum = sum(_safe_int(fs.get(k, fs.get(str(k), 0)), 0) for k in range(101, 107))
            if stat_sum < int(min_stat_sum):
                continue
            if infer_run_record_archetype(r) != arch:
                continue
            adj_raw, cap_cnt = estimate_run_censored_raw_total(r)
            if adj_raw <= 0.0:
                continue
            matched.append((_run_recency_key(r, idx), adj_raw, cap_cnt))

    matched.sort(key=lambda item: item[0])
    if max_recent > 0 and len(matched) > max_recent:
        matched = matched[-max_recent:]

    n = len(matched)
    if n <= 0:
        return {
            "schema": 1,
            "chapter_cfg_id": cid,
            "archetype": arch,
            "sample_n": 0,
            "prior_pace_scale": 1.0,
            "median_raw_total": round(theory_raw, 1),
            "p75_raw_total": round(theory_raw, 1),
            "theory_raw_total": round(theory_raw, 1),
            "historical_cap_hit_rate": 0.0,
            "raw_flow_per_rem": 58.0,
            "source": "theory_only",
        }

    raw_vals = sorted(item[1] for item in matched)
    med_raw = _quantile_sorted(raw_vals, 0.50)
    p75_raw = _quantile_sorted(raw_vals, 0.75)
    target_raw = 0.65 * med_raw + 0.35 * p75_raw
    k_eff = max(0.5, float(prior_k))
    w = float(n) / (float(n) + k_eff)
    blended_raw = w * target_raw + (1.0 - w) * theory_raw
    scale = _clamp(blended_raw / max(1.0, theory_raw), 0.78, 1.48)
    cap_hit_rate = sum(1 for item in matched if item[2] > 0) / float(n)

    return {
        "schema": 1,
        "chapter_cfg_id": cid,
        "archetype": arch,
        "sample_n": n,
        "prior_pace_scale": round(scale, 4),
        "median_raw_total": round(med_raw, 1),
        "p75_raw_total": round(p75_raw, 1),
        "theory_raw_total": round(theory_raw, 1),
        "historical_cap_hit_rate": round(cap_hit_rate, 4),
        "raw_flow_per_rem": round(58.0 * scale, 2),
        "source": "warroom_bayes",
    }


def build_account_pace_prior_table(
    runs: Optional[list[dict]],
    *,
    my_eid: str = "",
    max_recent: int = 12,
    prior_k: float = 3.0,
    chapters: tuple[int, ...] = (6, 7, 5),
) -> dict[str, dict]:
    """一次聚合各 `(chapter_cfg_id, archetype)` 有效桶，返回可直接注入 `state["player_pace_profiles"]` 的纯字典表。"""
    table: dict[str, dict] = {}
    if not isinstance(runs, list) or not runs:
        return table
    for cid in chapters:
        for arch in _KNOWN_ARCHETYPES:
            prof = build_account_pace_prior(
                runs,
                chapter_cfg_id=cid,
                archetype=arch,
                my_eid=my_eid,
                max_recent=max_recent,
                prior_k=prior_k,
            )
            if int(prof.get("sample_n") or 0) > 0:
                table[f"ch{int(cid)}:{arch}"] = prof
    return table


def _normalize_profile_dict(raw_prof: Any, *, cid: int, arch_key: str) -> Optional[dict]:
    if not isinstance(raw_prof, dict):
        return None
    sample_n = _safe_int(raw_prof.get("sample_n"), 0)
    if sample_n <= 0:
        return None
    prof_cid = raw_prof.get("chapter_cfg_id")
    if prof_cid is not None and _safe_int(prof_cid, cid) != cid:
        return None
    prof_arch = str(raw_prof.get("archetype") or "").strip().lower()
    if prof_arch and prof_arch != arch_key:
        return None

    scale = _safe_float(raw_prof.get("prior_pace_scale"), 0.0)
    if scale <= 0.0:
        raw_flow = _safe_float(raw_prof.get("raw_flow_per_rem"), 0.0)
        if raw_flow > 0.0:
            scale = raw_flow / 58.0
        else:
            return None
    scale = _clamp(scale, 0.78, 1.48)
    return {
        "sample_n": sample_n,
        "chapter_cfg_id": cid,
        "archetype": arch_key,
        "prior_pace_scale": round(scale, 4),
        "historical_cap_hit_rate": _clamp(_safe_float(raw_prof.get("historical_cap_hit_rate"), 0.0), 0.0, 1.0),
        "source": str(raw_prof.get("source") or "injected_prior"),
    }


def resolve_player_pace_profile(state: Optional[dict], strategy: Optional[dict]) -> Optional[dict]:
    """
    从 `state` 解析当前剧本与流派匹配的账号先验画像（支持单桶 `player_pace_profile` 与多桶 `player_pace_profiles`）。
    未显式注入或无匹配样本时返回 `None`。
    """
    if not isinstance(state, dict):
        return None
    cid = _safe_int(state.get("chapter_cfg_id"), 5)
    arch_key, _, _ = fast_strategy_archetype(strategy)

    direct = state.get("player_pace_profile")
    if isinstance(direct, dict):
        norm = _normalize_profile_dict(direct, cid=cid, arch_key=arch_key)
        if norm is not None:
            return norm

    table = state.get("player_pace_profiles")
    if isinstance(table, dict):
        bucket_key = f"ch{cid}:{arch_key}"
        cand = table.get(bucket_key)
        if isinstance(cand, dict):
            norm = _normalize_profile_dict(cand, cid=cid, arch_key=arch_key)
            if norm is not None:
                return norm
    return None


def _extract_lineup_char_ids(state: Optional[dict]) -> set[int]:
    lineup_s: set[int] = set()
    if not isinstance(state, dict):
        return lineup_s
    for cid_raw in (state.get("teammate_char_ids") or ()):
        c_i = _safe_int(cid_raw, 0)
        if c_i > 0:
            lineup_s.add(c_i)
    main_i = _safe_int(state.get("main_char_id"), 0)
    if main_i > 0:
        lineup_s.add(main_i)
    return lineup_s


def _calc_blizzard_store_raw_per_gold(
    state: dict,
    lineup_s: set[int],
    *,
    extra_sppa: float = 0.0,
    base_rate: float = 0.44,
    disc_mult: float = 1.35,
    post_mult: float = 1.20,
    arashi_mult: float = 1.15,
) -> tuple[float, float]:
    """计算雪原商店每 1 金币的折半前原始属性产出率及有效商店 PPA。"""
    sppa_b2 = get_blizzard_store_eff_ppa(state, 2)
    eff_sppa = float(sppa_b2) + float(extra_sppa)
    disc_m = disc_mult if 1019 in lineup_s else 1.0
    post_m = post_mult if (1011 in lineup_s or 1038 in lineup_s) else 1.0
    arashi_m = arashi_mult if (arashi_mult > 1.0 and 1041 in lineup_s) else 1.0
    raw_per_g = base_rate * (1.0 + eff_sppa / 100.0) * disc_m * post_m * arashi_m
    return raw_per_g, eff_sppa


def future_blizzard_base_cap_bonus(cid: int, exp_round: int) -> int:
    """
    返回当前回合之后尚未结算的暴风雪常规成功保底上限增长总和（不计大成功）：
    - ch6：R8(+50) / R21(+50) / R36(+50)（R36 及之后返回 0）
    - ch7：R8(+50) / R21(+50) / R36(+50)（R36 及之后返回 0）
    用于中前期评估单维 `+上限` 事件/建筑时扣除未来必然到手的保底上限，避免把不撞顶维度高估为必撞顶。
    """
    if cid not in (6, 7):
        return 0
    er = int(exp_round)
    if er >= 36:
        return 0
    if er >= 21:
        return 50
    if er >= 8:
        return 100
    return 150


def estimate_run_pace_multiplier(state: dict, strategy: Optional[dict]) -> tuple[float, dict]:
    """
    融合「离线经验贝叶斯先验」与「当局实测面板斜率」估算当前局的成长速度倍率 `pace_mult`：
    - 老剧本 `ch5`（非雪原）未显式注入个人先验时严格返回 `1.0`（0.000 零漂移）；
    - 雪原剧本无先验时，在 `exp_r >= 16` 严格回退至 23 局 `ch6` 实盘面板中位斜率（与已验通护栏 100% 一致）；
    - 注入个人先验后：W1~W2 先验主导（温和阻尼），W3~W4 线性融合（解决“前慢后快”顶配号中期低估），
      W5~W6 残局以实测面板为主（自动区分同一账号的天胡局与歪局）。
    """
    is_bliz = is_blizzard_chapter(state)
    exp_r = infer_exp_round(state)
    profile = resolve_player_pace_profile(state, strategy)
    has_prior = profile is not None

    if not is_bliz:
        if not has_prior:
            return 1.0, {
                "pace_mult": 1.0,
                "obs_pace": 1.0,
                "prior_scale": 1.0,
                "has_prior": False,
                "source": "ch5_fixed",
            }
        p_scale = _clamp(float(profile["prior_pace_scale"]), 0.78, 1.45)
        return p_scale, {
            "pace_mult": p_scale,
            "obs_pace": 1.0,
            "prior_scale": p_scale,
            "has_prior": True,
            "source": str(profile.get("source") or "warroom_bayes"),
        }

    # 基于 23 局实盘 ch6 折半前原始总属性中位曲线（R16~5150 / R19~5550 / R25~6920 / R30~8040 / R33~8500）
    raw_total_now = raw_stat_total_from_panel(state.get("props") or {})
    ref_raw = 2000.0 + (max(10, min(33, exp_r)) / 33.0) * 6500.0
    obs_pace = 1.0
    if exp_r >= 16:
        obs_pace = _clamp(
            max(100.0, raw_total_now - 2000.0) / max(100.0, ref_raw - 2000.0),
            0.75,
            1.55,
        )

    if not has_prior:
        return obs_pace, {
            "pace_mult": obs_pace,
            "obs_pace": obs_pace,
            "prior_scale": 1.0,
            "has_prior": False,
            "source": "online_panel" if exp_r >= 16 else "theory_neutral",
        }

    prior_scale = _clamp(float(profile["prior_pace_scale"]), 0.78, 1.48)
    if exp_r < 16:
        # W1~W2 面板未拉开：个人先验温和阻尼主导，避免新局极端偏置
        pace = 0.65 * prior_scale + 0.35 * 1.0
        w_obs = 0.0
    elif exp_r <= 33:
        w_obs = 0.45 + 0.35 * ((float(exp_r) - 16.0) / 17.0)
        pace = (1.0 - w_obs) * prior_scale + w_obs * obs_pace
    else:
        w_obs = 0.85
        pace = (1.0 - w_obs) * prior_scale + w_obs * obs_pace

    pace = _clamp(pace, 0.75, 1.55)
    return pace, {
        "pace_mult": pace,
        "obs_pace": obs_pace,
        "prior_scale": prior_scale,
        "w_obs": round(w_obs, 3),
        "has_prior": True,
        "sample_n": int(profile.get("sample_n") or 0),
        "source": str(profile.get("source") or "warroom_bayes"),
    }


def predict_dim_remaining_raw_flow(
    st_id: int,
    state: dict,
    strategy: Optional[dict],
    rem_trains: int,
    *,
    include_midgame_blizzard_burst: bool = True,
) -> tuple[float, float, dict]:
    """
    预测维度 `st_id` 从当前时刻到毕业还将流入的折半前原始属性 `(mu_in, sigma_in, meta)`：
    - 非雪原（`ch5`）：无先验时严格等价于 `estimate_cap_raw_flow(rem_trains)`；注入先验后按 `pace_mult` 缩放；
    - 雪原末期（`rem_trains <= 5`）：训练流 + 实盘金池清仓商店/大赛精准入流；
    - 雪原中前期（`rem_trains > 5`）：训练流（经 `pace_mult` 与推荐维度份额修正）+ 雪原大师 `ch6`
      雪灯祭/决赛底座与预期后程商店/扭蛋倾仓流（可由 `include_midgame_blizzard_burst` 开关控制）。
    """
    is_bliz = is_blizzard_chapter(state)
    rem_i = max(0, int(rem_trains))
    if rem_i <= 0 and not is_bliz:
        return 0.0, 0.0, {"pace_mult": 1.0, "source": "done"}

    pace_mult, pace_meta = estimate_run_pace_multiplier(state, strategy)

    if not is_bliz:
        base_mu, base_sig = estimate_cap_raw_flow(rem_i)
        if not pace_meta.get("has_prior"):
            return base_mu, base_sig, pace_meta
        return base_mu * pace_mult, base_sig * math.sqrt(pace_mult), pace_meta

    exp_r = infer_exp_round(state)
    cid = _safe_int(state.get("chapter_cfg_id"), 7)
    arch_key, _, _ = fast_strategy_archetype(strategy)
    rec_stats = get_char_rec_stats(state)
    is_rec = int(st_id) in rec_stats[:2]

    if rem_i > 0:
        base_mu, base_sig = estimate_cap_raw_flow(rem_i)
        if rem_i <= 5:
            # 末期保持与经典清仓模型平滑一致，仅温和叠乘 pace_mult
            train_mu = base_mu * (0.5 + 0.5 * pace_mult)
            train_sig = base_sig * math.sqrt(0.5 + 0.5 * pace_mult)
        else:
            train_mu = base_mu * pace_mult * (1.12 if is_rec else 0.94)
            train_sig = base_sig * math.sqrt(pace_mult)
    else:
        train_mu, train_sig = 0.0, 0.0

    end_mu = 0.0
    end_sig = 0.0
    lineup_s = _extract_lineup_char_ids(state)

    if rem_i <= 5:
        max_shop_r = 48 if cid == 6 else 43
        if exp_r <= max_shop_r:
            w_end = _clamp((6.0 - float(rem_i)) / 6.0, 0.0, 1.0)
            gold_now = max(0.0, _safe_float(state.get("gold"), 0.0))
            rem_m_gold = 70.0 * sum(1 for mr in ((43, 45, 47) if cid == 6 else ()) if mr > exp_r)
            rem_sats = sum(1 for sr in blizzard_sat_rounds_for_state(state) if sr > exp_r)
            rem_diner_sat = 30.0 * rem_sats if blizzard_has_building_lv(state, 22, 3) else 0.0
            is_store_arch = (arch_key == "store")
            work_est = (110.0 if is_store_arch else 45.0) * float(min(rem_sats, 1)) if exp_r < max_shop_r else 0.0
            gold_pool = gold_now + rem_m_gold + rem_diner_sat + work_est

            raw_per_g, eff_sppa = _calc_blizzard_store_raw_per_gold(
                state,
                lineup_s,
                extra_sppa=0.0,
                base_rate=0.46,
                disc_mult=1.40,
                post_mult=1.25,
                arashi_mult=1.0,
            )
            free_raw = (55.0 * (1.0 + eff_sppa / 100.0)) if (1045 in lineup_s and exp_r <= max_shop_r) else 0.0
            f_stat = 0.85 if is_store_arch else 0.55
            dim_share = 0.28 if is_rec else 0.14
            shop_mu = (gold_pool * f_stat * raw_per_g + free_raw) * dim_share

            if cid == 6:
                n_fin_m = sum(1 for mr in (47, 49) if mr > exp_r)
                match_mu = 20.0 * float(n_fin_m)
            else:
                match_mu = 20.0 if exp_r < 43 else 0.0
            raw_end_mu = shop_mu + match_mu
            if raw_end_mu > 0.0:
                end_mu = w_end * raw_end_mu
                end_sig = w_end * max(25.0, 0.35 * raw_end_mu)
    elif include_midgame_blizzard_burst and cid == 6:
        # W1~W5 雪原大师残局爆发（与 23 局实盘标定同源，随回合与 pace_mult 平滑缩放，消除 rem>5 盲区）
        is_w45 = exp_r >= 22
        ch6_base_floor = (240.0 if is_w45 else 200.0) * pace_mult
        raw_per_g, eff_sppa = _calc_blizzard_store_raw_per_gold(
            state,
            lineup_s,
            extra_sppa=28.0 if is_w45 else 22.0,
            base_rate=0.44,
            disc_mult=1.35,
            post_mult=1.20,
            arashi_mult=1.15,
        )
        gold_now = max(0.0, _safe_float(state.get("gold"), 0.0))
        if is_w45:
            rem_gold_net = gold_now + (580.0 if arch_key == "store" else (340.0 if arch_key == "gacha" else 260.0))
            f_stat = 0.80 if arch_key == "store" else (0.55 if arch_key == "gacha" else 0.45)
            free_raw = (110.0 * (1.0 + eff_sppa / 100.0)) if 1045 in lineup_s else 0.0
            extra_total_raw = rem_gold_net * f_stat * raw_per_g + free_raw
            if arch_key == "gacha":
                extra_total_raw += 600.0 * pace_mult
            w_late = _clamp((float(exp_r) - 18.0) / 15.0, 0.50, 1.0)
            shop_burst_mu = max(0.0, (extra_total_raw / 6.0) * w_late - 120.0)
        else:
            rem_gold_net = 650.0 if arch_key == "store" else (480.0 if arch_key == "gacha" else 320.0)
            f_stat = 0.75 if arch_key == "store" else (0.55 if arch_key == "gacha" else 0.40)
            extra_total_raw = rem_gold_net * f_stat * raw_per_g + (500.0 * pace_mult if arch_key == "gacha" else 0.0)
            w_early = _clamp(0.30 + 0.25 * (float(max(0, exp_r - 1)) / 20.0), 0.30, 0.55)
            shop_burst_mu = max(0.0, (extra_total_raw / 6.0) * w_early - 90.0)

        dim_end_mult = 1.15 if is_rec else 0.925
        end_mu = (ch6_base_floor + shop_burst_mu) * dim_end_mult
        end_sig = max(55.0, 0.28 * end_mu)

    mu_in = train_mu + end_mu
    sig_in = max(1.0, math.hypot(train_sig, end_sig)) if mu_in > 0.0 else 0.0
    out_meta = dict(pace_meta)
    out_meta["train_mu"] = round(train_mu, 1)
    out_meta["end_mu"] = round(end_mu, 1)
    return mu_in, sig_in, out_meta


def calc_cap_gain_ev_single(
    st_id: int,
    cap_gain: int,
    state: dict,
    strategy: Optional[dict],
    rem_trains: int,
    *,
    apply_stat_weight: bool = True,
    future_base_cap_bonus: Optional[int] = None,
    include_midgame_blizzard_burst: bool = True,
) -> tuple[float, float]:
    """
    统一闭式解析单维 `+cap_gain` 上限扩容 EV（1 EV = 0.5 终局 Rank）及当前上限撞顶概率 `p_hit_cur`：
    - 返回 `(cap_ev, p_hit_cur)`；
    - 闭式积分 `E[min(X, H+Δ) - min(X, H)] = σ * (softplus((μ-H)/σ) - softplus((μ-H-Δ)/σ))`，
      对 `cap_gain` 严格单调递增且满足可加性；
    - `future_base_cap_bonus` 为 `None` 时：雪原中前期自动计入未来暴风雪保底成功上限，避免误判不撞顶维度。
    """
    if cap_gain <= 0:
        return 0.0, 0.0
    is_bliz = is_blizzard_chapter(state)
    if rem_trains <= 0 and not is_bliz:
        return 0.0, 0.0

    props = state.get("props") or {}
    prop_max = state.get("prop_max") or {}
    cur_v = _safe_int(props.get(st_id, props.get(str(st_id), 200)), 200)
    max_v = _safe_int(prop_max.get(st_id, prop_max.get(str(st_id), 1600)), 1600)

    if future_base_cap_bonus is None:
        cid = _safe_int(state.get("chapter_cfg_id"), 5)
        exp_r = infer_exp_round(state)
        base_cap_bonus = future_blizzard_base_cap_bonus(cid, exp_r) if is_bliz else 0
    else:
        base_cap_bonus = max(0, int(future_base_cap_bonus))

    eff_base_max = max_v + base_cap_bonus
    raw_headroom = float(calc_raw_cap_headroom(cur_v, eff_base_max))
    raw_cap_gain = float(calc_raw_cap_headroom(cur_v, eff_base_max + int(cap_gain)) - raw_headroom)
    if raw_cap_gain <= 0.0:
        return 0.0, 0.0

    mu_in, sig_in, _ = predict_dim_remaining_raw_flow(
        st_id,
        state,
        strategy,
        rem_trains,
        include_midgame_blizzard_burst=include_midgame_blizzard_burst,
    )
    if mu_in <= 0.0:
        return 0.0, 0.0

    sigma_safe = max(1.0, sig_in)
    z_hi = (mu_in - raw_headroom) / sigma_safe
    z_lo = (mu_in - (raw_headroom + raw_cap_gain)) / sigma_safe
    exp_fill = max(0.0, sigma_safe * (softplus(z_hi) - softplus(z_lo)))
    p_hit_cur = 1.0 / (1.0 + math.exp(-_clamp(z_hi, -12.0, 12.0)))

    bw = 1.0
    if apply_stat_weight:
        w_map = ((strategy or {}).get("weights") or {}).get("stat_base_value") or {}
        bw = _safe_float(w_map.get(str(st_id), w_map.get(st_id, 1.0)), 1.0)
        focus_st, focus_bonus = get_active_focus(strategy)
        if focus_st and int(st_id) == int(focus_st):
            bw *= float(focus_bonus)
    return exp_fill * bw, p_hit_cur


def calc_blizzard_cap_ev_single(
    st_id: int,
    cap_gain: int,
    state: dict,
    strategy: dict,
    rem_trains: int,
) -> float:
    """计算单个维度上限 `+cap_gain`（不折半）的闭式期望填充 EV（统一委托 `calc_cap_gain_ev_single`）。"""
    cap_ev, _ = calc_cap_gain_ev_single(
        st_id,
        cap_gain,
        state,
        strategy,
        rem_trains,
        apply_stat_weight=True,
        include_midgame_blizzard_burst=True,
    )
    return cap_ev


def predict_dim_cap_hit_prob(
    st_id: int,
    state: dict,
    strategy: Optional[dict],
    rem_trains: int,
    *,
    future_base_cap_bonus: Optional[int] = None,
) -> float:
    """
    预留的前瞻防撞墙查询接口：返回维度 `st_id` 在毕业结算前撞穿当前有效上限的预测概率 `[0.0, 1.0]`。
    供事件可解释性提示与后续阶段（商店前瞻防撞墙 / 训练近顶软衰减）统一复用。
    """
    is_bliz = is_blizzard_chapter(state)
    if rem_trains <= 0 and not is_bliz:
        return 0.0
    props = state.get("props") or {}
    prop_max = state.get("prop_max") or {}
    cur_v = _safe_int(props.get(st_id, props.get(str(st_id), 200)), 200)
    max_v = _safe_int(prop_max.get(st_id, prop_max.get(str(st_id), 1600)), 1600)
    if cur_v >= max_v:
        return 1.0

    if future_base_cap_bonus is None:
        cid = _safe_int(state.get("chapter_cfg_id"), 5)
        exp_r = infer_exp_round(state)
        base_cap_bonus = future_blizzard_base_cap_bonus(cid, exp_r) if is_bliz else 0
    else:
        base_cap_bonus = max(0, int(future_base_cap_bonus))

    raw_headroom = float(calc_raw_cap_headroom(cur_v, max_v + base_cap_bonus))
    mu_in, sig_in, _ = predict_dim_remaining_raw_flow(st_id, state, strategy, rem_trains)
    if mu_in <= 0.0:
        return 0.0
    z_hi = (mu_in - raw_headroom) / max(1.0, sig_in)
    return 1.0 / (1.0 + math.exp(-_clamp(z_hi, -12.0, 12.0)))


def calc_blizzard_great_cap_ev(
    state: dict,
    strategy: dict,
    *,
    next_bliz: int,
    delta_cap_g: int,
    success_cap_g: int,
    rem_tr_g: int,
    cid: int,
) -> float:
    """
    评估暴风雪大成功相对常规成功多出的全上限 (`+delta_cap_g × 6`) 真实期望填充 EV（1 EV = 0.5 终局 Rank）：
    - W1 (R8)：开局面板未分化且未来仍有大量未知上限成长，无先验时沿用保守低档静态估值防低上限萌新误判；
      注入高练度个人先验时仅作温和有界微调（`[0.85, 1.25]`），严守 W1 不误追大成功护栏；
    - W2~W5 (R21 / R36)：扣除本轮及后续暴风雪保底成功上限（R36 +50 / R21 +100）后，统一调用
      `estimate_run_pace_multiplier`（融合离线经验贝叶斯先验 + 当局实盘面板斜率）与 `ch6` 雪灯祭/终局商店
      正交净入流，用闭式 softplus 精确区分中配不撞顶局与 15k 重撞顶局。
    """
    if delta_cap_g <= 0:
        return 0.0
    props = state.get("props") or {}
    prop_max = state.get("prop_max") or {}
    cap_scale = delta_cap_g / 50.0

    pace_mult, pace_meta = estimate_run_pace_multiplier(state, strategy)

    if next_bliz == 8:
        ev_w1 = 0.0
        for sk in range(101, 107):
            cur_v_g = _safe_int(props.get(sk, 600), 600)
            max_v_g = _safe_int(prop_max.get(sk, 1600), 1600)
            headroom = max(0, max_v_g - cur_v_g)
            ev_w1 += (14.0 if headroom <= 450 else (9.5 if headroom <= 800 else 5.0)) * cap_scale
        if pace_meta.get("has_prior"):
            w1_prior_mult = _clamp(0.50 + 0.50 * float(pace_meta.get("prior_scale", 1.0)), 0.85, 1.25)
            ev_w1 *= w1_prior_mult
        return round(ev_w1, 1)

    arch_key, _, _ = fast_strategy_archetype(strategy)
    exp_r = infer_exp_round(state)
    base_future_cap = int(success_cap_g) if next_bliz == 36 else (int(success_cap_g) + 50)

    base_mu, base_sig = estimate_cap_raw_flow(rem_tr_g)
    mu_core = base_mu * pace_mult
    sig_core = base_sig * math.sqrt(pace_mult)

    bliz_end_mu = 0.0
    bliz_end_sig = 0.0
    if cid == 6:
        # 23 局 ch6 实盘回归：W6 雪灯祭+决赛固定底座 + 高金/高PPA商店·扭蛋超额倾仓两段正交累加，误差 <3%
        ch6_base_floor = (260.0 if next_bliz == 36 else 220.0) * pace_mult
        lineup_s = _extract_lineup_char_ids(state)
        raw_per_g, eff_sppa = _calc_blizzard_store_raw_per_gold(
            state,
            lineup_s,
            extra_sppa=30.0 if next_bliz == 36 else 25.0,
            base_rate=0.44,
            disc_mult=1.35,
            post_mult=1.20,
            arashi_mult=1.15,
        )
        gold_now = max(0.0, _safe_float(state.get("gold"), 0.0))
        if next_bliz == 36:
            rem_gold_net = gold_now + (580.0 if arch_key == "store" else (340.0 if arch_key == "gacha" else 260.0))
            f_stat = 0.80 if arch_key == "store" else (0.55 if arch_key == "gacha" else 0.45)
            free_raw = (110.0 * (1.0 + eff_sppa / 100.0)) if 1045 in lineup_s else 0.0
            extra_total_raw = rem_gold_net * f_stat * raw_per_g + free_raw
            if arch_key == "gacha":
                extra_total_raw += 600.0 * pace_mult
            w_late = _clamp((float(exp_r) - 18.0) / 15.0, 0.55, 1.0)
            shop_burst_mu = max(0.0, (extra_total_raw / 6.0) * w_late - 120.0)
            bliz_end_mu = ch6_base_floor + shop_burst_mu
            bliz_end_sig = max(55.0, 0.25 * bliz_end_mu)
        else:
            rem_gold_net = 650.0 if arch_key == "store" else (480.0 if arch_key == "gacha" else 320.0)
            f_stat = 0.75 if arch_key == "store" else (0.55 if arch_key == "gacha" else 0.40)
            extra_total_raw = rem_gold_net * f_stat * raw_per_g + (500.0 * pace_mult if arch_key == "gacha" else 0.0)
            shop_burst_mu = max(0.0, (extra_total_raw / 6.0) * 0.55 - 80.0)
            bliz_end_mu = ch6_base_floor + shop_burst_mu
            bliz_end_sig = max(70.0, 0.28 * bliz_end_mu)

    rec_stats = get_char_rec_stats(state)
    total_ev = 0.0
    for sk in range(101, 107):
        cur_v = _safe_int(props.get(sk, 600), 600)
        max_v = _safe_int(prop_max.get(sk, 1600), 1600)
        eff_base_max = max_v + base_future_cap
        raw_hd = float(calc_raw_cap_headroom(cur_v, eff_base_max))
        raw_cap_g = float(calc_raw_cap_headroom(cur_v, eff_base_max + delta_cap_g) - raw_hd)
        if raw_cap_g <= 0.0:
            continue
        is_rec = sk in rec_stats[:2]
        mu_in = mu_core * (1.12 if is_rec else 0.94) + bliz_end_mu * (1.15 if is_rec else 0.925)
        sig_in = max(40.0, math.hypot(sig_core, bliz_end_sig))
        z_hi = (mu_in - raw_hd) / sig_in
        z_lo = (mu_in - (raw_hd + raw_cap_g)) / sig_in
        exp_fill = max(0.0, sig_in * (softplus(z_hi) - softplus(z_lo)))
        total_ev += exp_fill
    horizon_disc = 0.85 if next_bliz == 36 else 0.70
    return round(total_ev * horizon_disc, 1)
