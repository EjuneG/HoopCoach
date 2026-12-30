#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
笔记与器材推荐共享供需上限截断核（纯计算、零磁盘 I/O）

统一将笔记上限、笔记基础属性、超能力/雪原历练与器材上限贡献折算到
「终局评价分（Rank）」物理尺子上（1 面板点 = 1 Rank，过 1200 后 1 原始点 = 0.5 Rank）。
"""

from __future__ import annotations

import math
from typing import Any, Optional

# 纯数学/纯规则叶子模块（零项目内跨模块依赖，确保公开 src/ DAG 严格无环）：
# 以下理论总流速表与 ev/run_pace.py 保持完全一致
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


def softplus(x: float) -> float:
    """数值稳定 softplus(x) = ln(1 + exp(x))，与 ev.primitives.softplus 严格一致。"""
    if x > 30.0:
        return float(x)
    if x < -30.0:
        return math.exp(float(x))
    return math.log1p(math.exp(float(x)))


def _get_effective_enhance_lv_from_state(state: Optional[dict]) -> Optional[int]:
    """与 ev.primitives.get_effective_season_enhance_total_lv 同口径提取实时强化总等级。"""
    if not isinstance(state, dict):
        return None
    for key in ("season_enhance_total_lv", "season_enhance_total_lv_inferred"):
        raw = state.get(key)
        if raw is None:
            continue
        try:
            lv = int(raw)
            if lv >= 0:
                return lv
        except (TypeError, ValueError):
            continue
    return None


def _infer_run_record_archetype(run: dict) -> str:
    """与 ev.run_pace.infer_run_record_archetype 同口径判定单局归档流派。"""
    if not isinstance(run, dict):
        return "training"
    try:
        store_cnt = int(run.get("store_buy_count") or run.get("normal_store_buy_cnt") or 0)
    except (TypeError, ValueError):
        store_cnt = 0
    if store_cnt >= 40:
        return "store"
    try:
        slot_cnt = int(run.get("slot_play_count") or run.get("gacha_count") or 0)
    except (TypeError, ValueError):
        slot_cnt = 0
    if slot_cnt >= 10:
        return "gacha"
    es_name = str(run.get("eval_strategy_name") or "").strip().lower()
    if "store" in es_name or "商店" in es_name:
        return "store"
    if "gacha" in es_name or "扭蛋" in es_name:
        return "gacha"
    if "mini" in es_name or "小游戏" in es_name:
        return "minigame"
    return "training"


def build_pace_prior_table_lite(
    runs: Optional[list[dict]],
    *,
    max_recent: int = 12,
    prior_k: float = 3.0,
    chapters: tuple[int, ...] = (6, 7, 5),
) -> dict[str, dict]:
    """
    纯叶子等价实现（零外部依赖，与 ev/run_pace.py 同口径）：
    从 detailed_runs 列表聚合各 `(ch{cid}:{arch})` 桶的经验贝叶斯流速先验。
    """
    if not isinstance(runs, list) or not runs:
        return {}
    table: dict[str, dict] = {}
    for cid in chapters:
        for arch in ("store", "gacha", "training", "minigame"):
            theory_raw = float(THEORY_FINAL_RAW_TOTAL_BY_BUCKET.get((cid, arch), _DEFAULT_THEORY_RAW_TOTAL))
            matched: list[tuple[str, float]] = []
            for idx, r in enumerate(runs):
                if not isinstance(r, dict):
                    continue
                r_ch = r.get("chapter_cfg_id")
                if r_ch is None:
                    continue
                try:
                    if int(r_ch) != cid:
                        continue
                except (TypeError, ValueError):
                    continue
                fs = r.get("final_stats")
                pm = r.get("prop_max")
                stat_sum = 0
                raw_est = 0.0
                if isinstance(fs, dict) and fs:
                    for pid in STAT_IDS:
                        v = fs.get(pid, fs.get(str(pid), 0))
                        try:
                            iv = int(v or 0)
                        except (TypeError, ValueError):
                            iv = 0
                        stat_sum += iv
                        raw_v = float(iv) if iv <= 1200 else 1200.0 + (float(iv) - 1200.0) * 2.0
                        if isinstance(pm, dict):
                            pv = pm.get(pid, pm.get(str(pid), 0))
                            try:
                                ipv = int(pv or 0)
                            except (TypeError, ValueError):
                                ipv = 0
                            if ipv > 0 and iv >= ipv - 5:
                                raw_v += 260.0
                        raw_est += raw_v
                else:
                    try:
                        stat_sum = int(r.get("stat_sum") or 0)
                    except (TypeError, ValueError):
                        stat_sum = 0
                    raw_est = float(stat_sum) if stat_sum <= 7200 else 7200.0 + (float(stat_sum) - 7200.0) * 2.0
                if stat_sum < 6500 or raw_est <= 0.0:
                    continue
                if _infer_run_record_archetype(r) != arch:
                    continue
                ts_key = str(r.get("date") or r.get("run_id") or f"{idx:06d}")
                matched.append((ts_key, raw_est))
            if not matched:
                continue
            matched.sort(key=lambda x: x[0])
            if max_recent > 0 and len(matched) > max_recent:
                matched = matched[-max_recent:]
            vals = sorted(x[1] for x in matched)
            n = len(vals)
            med = vals[n // 2] if n % 2 == 1 else (vals[n // 2 - 1] + vals[n // 2]) * 0.5
            p75 = vals[min(n - 1, int(math.floor(0.75 * (n - 1))))]
            target_raw = 0.65 * med + 0.35 * p75
            w = float(n) / (float(n) + max(0.5, float(prior_k)))
            blended = w * target_raw + (1.0 - w) * theory_raw
            scale = max(0.78, min(1.48, blended / max(1.0, theory_raw)))
            table[f"ch{cid}:{arch}"] = {
                "schema": 1,
                "chapter_cfg_id": cid,
                "archetype": arch,
                "sample_n": n,
                "prior_pace_scale": round(scale, 4),
                "median_raw_total": round(med, 1),
                "p75_raw_total": round(p75, 1),
                "theory_raw_total": round(theory_raw, 1),
                "source": "warroom_bayes",
            }
    return table

STAT_IDS: tuple[int, ...] = (101, 102, 103, 104, 105, 106)
STAT_NAMES: dict[int, str] = {
    101: "投射",
    102: "弹跳",
    103: "防守",
    104: "体能",
    105: "运控",
    106: "意识",
}
STAT_NAME_TO_ID: dict[str, int] = {v: k for k, v in STAT_NAMES.items()}

# 实机 0 误差核销：笔记 type=2 上限与 type=1 属性词条在 R1 开局必满额生效 1 次，
# 局内平均 2.44 轮 SwitchState 15 按星级触发率再次满额叠加（上限不经 1200 折半）
NOTE_CAP_STAR_TRIG_PROB: dict[int, float] = {1: 0.625, 2: 0.688, 3: 0.781}
NOTE_SETTLE_ROUNDS_AVG: float = 2.44

# 正态单侧截断期望近似缩放：s = sigma * 0.576（误差 < 2%）
TRUNC_SOFTPLUS_SCALE: float = 0.576

_DEFAULT_THEORY_RAW_TOTAL: float = 11200.0

_EDU_STREAM_TO_ARCHETYPE: dict[str, str] = {
    "商店流": "store",
    "训练流": "training",
    "扭蛋流": "gacha",
    "小游戏流": "minigame",
    "store": "store",
    "training": "training",
    "gacha": "gacha",
    "minigame": "minigame",
}

# 实机验证 + equipments.json (edu_effect_type=70) 器材上限元表：
# - bt4_cap: 4 破固定初始上限加成（+100）
# - awake1_event_cap: 1★ 及以上觉醒实锤冒头事件上限期望（+100~+140，取 120）
# - all_dims=True: 协助卡（11010 薪火之灯 / 11004 支援口哨），按觉醒均摊六维
DEFAULT_EQUIP_CAP_META: dict[int, dict[str, Any]] = {
    31003: {"id": 31003, "name": "一砖入魂", "stat_id": 101, "bt4_cap": 100.0, "awake1_event_cap": 120.0, "all_dims": False},
    32003: {"id": 32003, "name": "起跳之星", "stat_id": 102, "bt4_cap": 100.0, "awake1_event_cap": 120.0, "all_dims": False},
    33002: {"id": 33002, "name": "神谕之牌", "stat_id": 103, "bt4_cap": 100.0, "awake1_event_cap": 120.0, "all_dims": False},
    34003: {"id": 34003, "name": "充能汉堡", "stat_id": 104, "bt4_cap": 100.0, "awake1_event_cap": 120.0, "all_dims": False},
    36001: {"id": 36001, "name": "千金一掷", "stat_id": 106, "bt4_cap": 100.0, "awake1_event_cap": 120.0, "all_dims": False},
    36004: {"id": 36004, "name": "瓶中青芽", "stat_id": 102, "bt4_cap": 100.0, "awake1_event_cap": 120.0, "all_dims": False},
    11010: {"id": 11010, "name": "薪火之灯", "stat_id": 0, "bt4_cap": 0.0, "awake_all_per_dim": {1: 20.0, 2: 30.0, 3: 40.0}, "all_dims": True},
    11004: {"id": 11004, "name": "支援口哨", "stat_id": 0, "bt4_cap": 0.0, "awake_all_per_dim": {1: 20.0, 2: 25.0, 3: 30.0}, "all_dims": True},
}
EQUIP_CAP_META: dict[int, dict[str, Any]] = {k: dict(v) for k, v in DEFAULT_EQUIP_CAP_META.items()}


def extract_equip_cap_meta(raw_equips: Any = None) -> dict[int, dict[str, Any]]:
    """纯函数扫描拆包 equipments 数据中的 edu_effect_type==70 词条，合并实锤补录表。"""
    meta: dict[int, dict[str, Any]] = {k: dict(v) for k, v in DEFAULT_EQUIP_CAP_META.items()}
    if not raw_equips:
        return meta
    items = raw_equips.get("equipments", raw_equips) if isinstance(raw_equips, dict) else raw_equips
    seq = items.values() if isinstance(items, dict) else (items if isinstance(items, list) else ())
    for eq in seq:
        if not isinstance(eq, dict):
            continue
        try:
            eid = int(eq.get("id") or 0)
        except (TypeError, ValueError):
            continue
        if eid <= 0:
            continue
        bt_entries = eq.get("breakthrough_entries") or []
        found_pid = 0
        found_cap = 0.0
        for bt in bt_entries:
            if not isinstance(bt, dict):
                continue
            if int(bt.get("edu_effect_type") or 0) != 70:
                continue
            params = bt.get("params") or {}
            if isinstance(params, dict):
                for pk, pv in params.items():
                    pid = normalize_stat_id(pk)
                    if pid:
                        try:
                            found_pid = pid
                            found_cap = max(found_cap, float(pv or 0.0))
                        except (TypeError, ValueError):
                            pass
        if found_pid and found_cap > 0.0:
            has_awake_cap = False
            for aw in (eq.get("awake_levels") or []):
                desc = str(aw.get("desc") or "") if isinstance(aw, dict) else str(aw or "")
                if "上限" in desc:
                    has_awake_cap = True
                    break
            existing = meta.get(eid) or {}
            meta[eid] = {
                "id": eid,
                "name": str(eq.get("name") or existing.get("name") or f"器材{eid}"),
                "stat_id": found_pid,
                "bt4_cap": found_cap,
                "awake1_event_cap": float(existing.get("awake1_event_cap", 120.0 if has_awake_cap else 0.0)),
                "all_dims": False,
            }
    return meta


def normalize_stat_id(val: Any) -> Optional[int]:
    """将属性 ID / 中文属性名统一归一化为 101..106，无法识别返回 None。"""
    if val is None or val == "":
        return None
    if isinstance(val, int):
        return val if val in STAT_NAMES else None
    s = str(val).strip()
    if not s:
        return None
    if s in STAT_NAME_TO_ID:
        return STAT_NAME_TO_ID[s]
    try:
        iv = int(s)
        if iv in STAT_NAMES:
            return iv
    except (TypeError, ValueError):
        pass
    for nm, pid in STAT_NAME_TO_ID.items():
        if nm in s:
            return pid
    return None


def normalize_archetype(val: Any) -> str:
    """将策略/流派名称归一化为 store / training / gacha / minigame（不认识返回空串）。"""
    if not val:
        return ""
    s = str(val).strip().lower()
    if not s:
        return ""
    if s in _EDU_STREAM_TO_ARCHETYPE:
        return _EDU_STREAM_TO_ARCHETYPE[s]
    if "store" in s or "商店" in s or "打工" in s:
        return "store"
    if "train" in s or "训练" in s or "pvp" in s:
        return "training"
    if "gacha" in s or "扭蛋" in s or "老虎机" in s or "slot" in s:
        return "gacha"
    if "mini" in s or "小游戏" in s or "街机" in s:
        return "minigame"
    return ""


def _extract_char_rec_set(char_obj: Optional[dict], rec_stats: Optional[list] = None) -> set[int]:
    out: set[int] = set()
    if rec_stats:
        for x in rec_stats:
            pid = normalize_stat_id(x)
            if pid:
                out.add(pid)
    if not out and isinstance(char_obj, dict):
        for key in ("recommend_base_attr", "recommend_train"):
            raw = char_obj.get(key)
            if isinstance(raw, (list, tuple, set)):
                for x in raw:
                    pid = normalize_stat_id(x)
                    if pid:
                        out.add(pid)
    return out


def infer_char_archetype(
    char_obj: Optional[dict],
    runs: Optional[list[dict]] = None,
    hud_cfg: Optional[dict] = None,
    *,
    chapter: int = 6,
) -> str:
    """
    无感自动推断流派：
    1) 近期同剧本 detailed_runs.json 主流打法（有效局 >= 3 且占优）；
    2) hud_config 策略配置；
    3) 角色自带 edu_stream；
    4) 安全兜底 "store"（ch6）或 "training"。
    """
    cid = int(chapter or 6)
    if isinstance(runs, list) and runs:
        counts: dict[str, int] = {}
        matched_runs: list[tuple[str, str]] = []
        for idx, r in enumerate(runs):
            if not isinstance(r, dict):
                continue
            r_ch = r.get("chapter_cfg_id")
            if r_ch is None:
                continue
            try:
                if int(r_ch) != cid:
                    continue
            except (TypeError, ValueError):
                continue
            try:
                stat_sum = int(r.get("stat_sum") or 0)
            except (TypeError, ValueError):
                stat_sum = 0
            if stat_sum < 6500:
                continue
            arch = _infer_run_record_archetype(r)
            if arch:
                ts_key = str(r.get("date") or r.get("run_id") or f"{idx:06d}")
                matched_runs.append((ts_key, arch))
        if len(matched_runs) >= 3:
            matched_runs.sort(key=lambda x: x[0])
            recent = matched_runs[-12:]
            for _, arch in recent:
                counts[arch] = counts.get(arch, 0) + 1
            top_arch, top_cnt = max(counts.items(), key=lambda x: (x[1], x[0] == "store"))
            if top_cnt * 2 >= len(recent):
                return top_arch

    if isinstance(hud_cfg, dict):
        for k in ("archetype", "strategy_archetype", "strategy_name", "strategy", "blizzard_strategy", "playstyle"):
            arch = normalize_archetype(hud_cfg.get(k))
            if arch:
                return arch

    if isinstance(char_obj, dict):
        arch = normalize_archetype(char_obj.get("edu_stream"))
        if arch:
            return arch

    return "store" if cid == 6 else "training"


def infer_account_enhance_lv(
    runs: Optional[list[dict]] = None,
    state: Optional[dict] = None,
    *,
    chapter: int = 6,
) -> Optional[int]:
    """
    提取账号已观测到的雪原强化总等级（单调不减，取有效观测最大值）：
    优先合并实时 state 与历史 detailed_runs 归档；未观测到返回 None。
    """
    best: Optional[int] = None
    if isinstance(state, dict):
        st_lv = _get_effective_enhance_lv_from_state(state)
        if st_lv is not None and st_lv >= 0:
            best = int(st_lv)

    cid = int(chapter or 6)
    if isinstance(runs, list) and runs:
        for r in runs:
            if not isinstance(r, dict):
                continue
            r_ch = r.get("chapter_cfg_id")
            if r_ch is not None:
                try:
                    if int(r_ch) != cid:
                        continue
                except (TypeError, ValueError):
                    continue
            lv_raw = r.get("season_enhance_total_lv")
            if lv_raw is None:
                lv_raw = r.get("season_enhance_total_lv_inferred")
            if lv_raw is None:
                continue
            try:
                lv_int = int(lv_raw)
            except (TypeError, ValueError):
                continue
            if lv_int >= 0 and (best is None or lv_int > best):
                best = lv_int
    return best


def get_snow_policy(enhance_lv: Optional[int] = None, *, chapter: int = 6) -> dict[str, Any]:
    """
    踏雪游龙强化等级三档自适应策略：
      - 非雪原剧本(chapter != 6)：不设雪原保底；
      - < 230 级（含 None 未观测）：保底 1 雪，第 2 本雪原 +35 Rank；
      - 230 ~ 409 级（解锁 Lv.4）：保底 1 雪，第 2 本雪原 +120 Rank；
      - >= 410 级（解锁 Lv.5）：进阶保底 2 雪，第 2 本雪原 +120 Rank。
    """
    if int(chapter or 6) != 6:
        return {
            "tier": "non_snow",
            "min_snow_floor": 0,
            "second_snow_bonus": 0.0,
            "label": "",
            "enhance_lv": enhance_lv,
        }
    if enhance_lv is None:
        return {
            "tier": "lv3",
            "min_snow_floor": 1,
            "second_snow_bonus": 35.0,
            "label": "雪原Lv3·保1雪",
            "enhance_lv": None,
        }
    lv = int(enhance_lv)
    if lv >= 410:
        return {
            "tier": "lv5",
            "min_snow_floor": 2,
            "second_snow_bonus": 120.0,
            "label": "雪原Lv5·保2雪",
            "enhance_lv": lv,
        }
    if lv >= 230:
        return {
            "tier": "lv4",
            "min_snow_floor": 1,
            "second_snow_bonus": 120.0,
            "label": "雪原Lv4·抬次雪",
            "enhance_lv": lv,
        }
    return {
        "tier": "lv3",
        "min_snow_floor": 1,
        "second_snow_bonus": 35.0,
        "label": "雪原Lv3·保1雪",
        "enhance_lv": lv,
    }


def get_equip_card_stat_and_cap(
    card: Any,
    *,
    equip_cap_meta: Optional[dict[int, dict[str, Any]]] = None,
) -> tuple[Optional[int], dict[int, float]]:
    """
    从单张器材卡（兼容 loadout 项 / equip_pool 项 / 简写 dict）提取：
    - 所属训练属性 ID（101..106，协助卡返回 None）
    - 对六维的预期上限贡献 dict[int, float]
    """
    if not isinstance(card, dict):
        return None, {}
    meta_tbl = equip_cap_meta if equip_cap_meta is not None else EQUIP_CAP_META
    eq_obj = card.get("equip") if isinstance(card.get("equip"), dict) else card
    owned_info = card.get("owned_info") if isinstance(card.get("owned_info"), dict) else {}

    eid = 0
    for raw_id in (card.get("id"), card.get("equip_id"), card.get("cfg_id"), eq_obj.get("id")):
        if raw_id is not None:
            try:
                eid = int(raw_id)
                if eid > 0:
                    break
            except (TypeError, ValueError):
                pass

    is_borrow = bool(card.get("is_borrow", False))
    bt_raw = card.get("break_level")
    if bt_raw is None:
        bt_raw = owned_info.get("break_level")
    if bt_raw is None:
        bt_raw = 4 if is_borrow else 0
    try:
        break_lv = int(bt_raw)
    except (TypeError, ValueError):
        break_lv = 4 if is_borrow else 0

    aw_raw = card.get("awake_level")
    if aw_raw is None:
        aw_raw = owned_info.get("awake_level")
    if aw_raw is None:
        aw_raw = 3 if is_borrow else 0
    try:
        awake_lv = int(aw_raw)
    except (TypeError, ValueError):
        awake_lv = 3 if is_borrow else 0

    meta = meta_tbl.get(eid)
    stat_id: Optional[int] = None
    if meta and meta.get("all_dims"):
        stat_id = None
    else:
        for cand in (
            card.get("stat_id"),
            eq_obj.get("stat_id"),
            card.get("preferred_training"),
            eq_obj.get("preferred_training"),
            meta.get("stat_id") if meta else None,
        ):
            pid = normalize_stat_id(cand)
            if pid:
                stat_id = pid
                break

    cap_by_dim: dict[int, float] = {}
    if meta:
        if meta.get("all_dims"):
            per_dim_map = meta.get("awake_all_per_dim") or {}
            if awake_lv > 0:
                per_dim = float(per_dim_map.get(min(3, awake_lv), per_dim_map.get(1, 0.0)))
                if per_dim > 0.0:
                    for pid in STAT_IDS:
                        cap_by_dim[pid] = per_dim
        else:
            cap_pid = normalize_stat_id(meta.get("stat_id")) or stat_id
            if cap_pid:
                add_val = 0.0
                if break_lv >= 4:
                    add_val += float(meta.get("bt4_cap") or 0.0)
                if awake_lv >= 1:
                    add_val += float(meta.get("awake1_event_cap") or 0.0)
                if add_val > 0.0:
                    cap_by_dim[cap_pid] = add_val
    return stat_id, cap_by_dim


def calc_overflow(mu: float, h: float, s: float) -> float:
    """闭式截断期望溢出 Rank：s * softplus((mu - h) / s)。"""
    s_eff = max(1.0, float(s))
    return s_eff * float(softplus((float(mu) - float(h)) / s_eff))


def calc_hit_prob(mu: float, h: float, s: float) -> float:
    """平滑撞顶概率 sigmoid((mu - h) / s)，与 calc_overflow 导数严格一致。"""
    s_eff = max(1.0, float(s))
    z = (float(mu) - float(h)) / s_eff
    if z >= 35.0:
        return 1.0
    if z <= -35.0:
        return 0.0
    return 1.0 / (1.0 + math.exp(-z))


def _calc_enhance_tree_cap_deficit(enhance_lv: Optional[int], chapter: int) -> float:
    """雪原强化树上限节点（10级+90 / 70级+100 / 130级+50，合计240）未解锁扣减。"""
    if int(chapter or 6) != 6 or enhance_lv is None:
        return 0.0
    lv = int(enhance_lv)
    if lv >= 130:
        return 0.0
    deficit = 50.0  # 130 级未达
    if lv < 70:
        deficit += 100.0
    if lv < 10:
        deficit += 90.0
    return deficit


def build_supply_demand_context(
    char_obj: Optional[dict],
    *,
    rec_stats: Optional[list] = None,
    archetype: Optional[str] = None,
    equip_cards: Optional[list] = None,
    pace_prior_tbl: Optional[dict] = None,
    focus_stat_id: Any = None,
    chapter: int = 6,
    enhance_lv: Optional[int] = None,
    runs: Optional[list[dict]] = None,
    hud_cfg: Optional[dict] = None,
    raw_total_override: Optional[float] = None,
    equip_cap_meta: Optional[dict[int, dict[str, Any]]] = None,
) -> dict[str, Any]:
    """构建单角色六维供需分布、基础天花板 H_base 与踏雪自适应策略上下文。"""
    cid = int(chapter or 6)
    eff_arch = normalize_archetype(archetype) or infer_char_archetype(
        char_obj, runs=runs, hud_cfg=hud_cfg, chapter=cid
    )
    eff_enhance_lv = enhance_lv if enhance_lv is not None else infer_account_enhance_lv(runs=runs, chapter=cid)
    eff_focus = normalize_stat_id(focus_stat_id)
    rec_set = _extract_char_rec_set(char_obj, rec_stats=rec_stats)

    # 1. 账号总流速 Raw_total（复用 run_pace 先验表，冷启动安全回落理论桶）
    theory_raw = float(
        THEORY_FINAL_RAW_TOTAL_BY_BUCKET.get((cid, eff_arch), _DEFAULT_THEORY_RAW_TOTAL)
    )
    pace_source = "theory_only"
    if raw_total_override is not None and float(raw_total_override) > 0.0:
        raw_total = float(raw_total_override)
        pace_source = "override"
    else:
        raw_total = theory_raw
        if isinstance(pace_prior_tbl, dict):
            bucket_key = f"ch{cid}:{eff_arch}"
            b = pace_prior_tbl.get(bucket_key)
            if isinstance(b, dict):
                scale = b.get("prior_pace_scale")
                b_theory = b.get("theory_raw_total")
                if scale is not None and float(scale) > 0.0:
                    base_t = float(b_theory) if (b_theory is not None and float(b_theory) > 0.0) else theory_raw
                    raw_total = base_t * float(scale)
                    pace_source = str(b.get("source") or "warroom_bayes")
                elif b.get("median_raw_total") is not None and float(b["median_raw_total"]) > 0.0:
                    raw_total = float(b["median_raw_total"])
                    pace_source = str(b.get("source") or "warroom_bayes")

    # 2. 统计所选器材各维张数与上限加成
    eq_cnt: dict[int, int] = {pid: 0 for pid in STAT_IDS}
    eq_cap_add: dict[int, float] = {pid: 0.0 for pid in STAT_IDS}
    if equip_cards:
        for card in equip_cards:
            s_pid, cap_map = get_equip_card_stat_and_cap(card, equip_cap_meta=equip_cap_meta)
            if s_pid in eq_cnt:
                eq_cnt[s_pid] += 1
            for c_pid, c_val in cap_map.items():
                if c_pid in eq_cap_add:
                    eq_cap_add[c_pid] += float(c_val)

    # 3. 需求侧：流派 × 推荐属性 × 器材张数分配权重
    weights: dict[int, float] = {}
    if eff_arch == "store":
        cv = 0.115
        for pid in STAT_IDS:
            weights[pid] = (1.64 if pid in rec_set else 1.00) + 0.14 * eq_cnt[pid]
    elif eff_arch == "training":
        cv = 0.145
        for pid in STAT_IDS:
            c = eq_cnt[pid]
            stack_extra = 0.14 if c >= 3 else (0.05 if c == 2 else 0.0)
            weights[pid] = (1.28 if pid in rec_set else 0.90) + 0.30 * c + stack_extra
    elif eff_arch == "gacha":
        cv = 0.125
        for pid in STAT_IDS:
            weights[pid] = (1.46 if pid in rec_set else 1.00) + 0.18 * eq_cnt[pid]
    else:
        cv = 0.125
        for pid in STAT_IDS:
            weights[pid] = (1.40 if pid in rec_set else 1.00) + 0.25 * eq_cnt[pid]

    if eff_focus in weights:
        weights[eff_focus] *= 1.22

    w_sum = sum(weights.values()) or 6.0

    # 4. 供给侧：六维预期天花板 H_base[d]
    base_floor = 2180.0 if cid == 6 else 1960.0
    enhance_deficit = _calc_enhance_tree_cap_deficit(eff_enhance_lv, cid)
    preview_6d = (char_obj.get("preview_max_6d") or {}) if isinstance(char_obj, dict) else {}

    h_base: dict[int, float] = {}
    dim_dist: dict[int, dict[str, float]] = {}
    total_ov_before = 0.0

    for pid in STAT_IDS:
        raw_mu = raw_total * (weights[pid] / w_sum)
        mu_d = raw_mu if raw_mu <= 1200.0 else 1200.0 + (raw_mu - 1200.0) * 0.5
        sigma_d = max(170.0, mu_d * cv)
        s_d = max(1.0, sigma_d * TRUNC_SOFTPLUS_SCALE)

        pname = STAT_NAMES[pid]
        p_val_raw = preview_6d.get(pname, preview_6d.get(str(pid), 200.0))
        try:
            p_val = float(p_val_raw) if p_val_raw is not None else 200.0
        except (TypeError, ValueError):
            p_val = 200.0

        h_d = (
            base_floor
            - enhance_deficit
            + (180.0 if pid in rec_set else 0.0)
            + (p_val - 200.0) * 0.6
            + eq_cap_add[pid]
        )
        ov_before = calc_overflow(mu_d, h_d, s_d)
        p_hit_before = calc_hit_prob(mu_d, h_d, s_d)
        h_base[pid] = round(h_d, 1)
        total_ov_before += ov_before
        dim_dist[pid] = {
            "raw_mu": raw_mu,
            "mu": mu_d,
            "sigma": sigma_d,
            "s": s_d,
            "h_base": h_d,
            "ov_before": ov_before,
            "p_hit_before": p_hit_before,
        }

    snow_policy = get_snow_policy(eff_enhance_lv, chapter=cid)
    return {
        "chapter": cid,
        "archetype": eff_arch,
        "raw_total": round(raw_total, 1),
        "pace_source": pace_source,
        "enhance_lv": eff_enhance_lv,
        "rec_set": rec_set,
        "focus_stat_id": eff_focus,
        "focus_stat_name": STAT_NAMES.get(eff_focus, "") if eff_focus else "",
        "eq_cnt": eq_cnt,
        "eq_cap_add": eq_cap_add,
        "h_base": h_base,
        "dim_dist": dim_dist,
        "total_ov_before": round(total_ov_before, 2),
        "snow_policy": snow_policy,
    }


def infer_note_cap_star(note: dict, pid: int, cap_val: int) -> int:
    """提取或按数值区间反推笔记 type=2 属性上限词条星级（1~3★）。"""
    cap_stars = note.get("cap_stars")
    if isinstance(cap_stars, dict):
        raw = cap_stars.get(str(pid), cap_stars.get(pid))
        if raw is not None:
            try:
                st = int(raw)
                if 1 <= st <= 3:
                    return st
            except (TypeError, ValueError):
                pass
    val = int(cap_val or 0)
    if val >= 148:
        return 3
    if val >= 135:
        return 2
    return 1


def infer_note_stat_star(note: dict, pid: int, stat_val: int) -> int:
    """提取或按数值区间反推笔记 type=1 基础属性词条星级（1~3★）。"""
    stat_stars = note.get("stat_stars")
    if isinstance(stat_stars, dict):
        raw = stat_stars.get(str(pid), stat_stars.get(pid))
        if raw is not None:
            try:
                st = int(raw)
                if 1 <= st <= 3:
                    return st
            except (TypeError, ValueError):
                pass
    val = int(stat_val or 0)
    if val >= 78:
        return 3
    if val >= 60:
        return 2
    return 1


def extract_note_cap_stat_tuples(
    note: dict,
) -> tuple[tuple[tuple[int, int, int], ...], tuple[tuple[int, int, int], ...]]:
    """预提取单本笔记的 (pid, cap_val, star) 与 (pid, stat_val, star) 不可变元组，供快慢路径共享。"""
    cap_list: list[tuple[int, int, int]] = []
    for k_str, v in (note.get("cap_bonuses") or {}).items():
        pid = normalize_stat_id(k_str)
        if not pid:
            continue
        try:
            val = int(v)
        except (TypeError, ValueError):
            continue
        if val > 0:
            cap_list.append((pid, val, infer_note_cap_star(note, pid, val)))

    stat_list: list[tuple[int, int, int]] = []
    for k_str, v in (note.get("stat_bonuses") or {}).items():
        pid = normalize_stat_id(k_str)
        if not pid:
            continue
        try:
            val = int(v)
        except (TypeError, ValueError):
            continue
        if val > 0:
            stat_list.append((pid, val, infer_note_stat_star(note, pid, val)))
    return tuple(cap_list), tuple(stat_list)


def calc_compat_note_mult(total_compat: int, expected_triggers: float) -> float:
    """契合度对笔记属性/上限局内结算触发率的乘区 m_compat。"""
    if total_compat >= 60:
        return 1.05
    if total_compat >= 40:
        return 1.00
    if total_compat >= 30:
        return 0.88
    return max(0.35, float(expected_triggers) / 37.5)


def calc_single_note_cap_marginal_ev(
    sd_ctx: dict[str, Any],
    cap_items: tuple[tuple[int, int, int], ...],
    *,
    m_compat: float = 1.0,
) -> tuple[float, int]:
    """估算单本笔记在当前供需上下文下的上限边际救回 Rank 与贡献最大维度，用于剪枝防误杀。"""
    if not cap_items:
        return 0.0, 0
    dim_dist = sd_ctx["dim_dist"]
    delta_by_dim: dict[int, float] = {}
    for pid, val, star in cap_items:
        p_star = NOTE_CAP_STAR_TRIG_PROB.get(star, 0.688)
        dh = float(val) * (1.0 + NOTE_SETTLE_ROUNDS_AVG * p_star * m_compat)
        delta_by_dim[pid] = delta_by_dim.get(pid, 0.0) + dh

    total_saved = 0.0
    best_pid = 0
    best_saved = 0.0
    for pid, dh in delta_by_dim.items():
        dd = dim_dist.get(pid)
        if not dd:
            continue
        ov_after = calc_overflow(dd["mu"], dd["h_base"] + dh, dd["s"])
        saved = max(0.0, dd["ov_before"] - ov_after)
        total_saved += saved
        if saved > best_saved:
            best_saved = saved
            best_pid = pid
    return total_saved, best_pid


def calc_note_cap_and_stat_ev(
    sd_ctx: dict[str, Any],
    cap_items_1: tuple[tuple[int, int, int], ...],
    stat_items_1: tuple[tuple[int, int, int], ...],
    cap_items_2: tuple[tuple[int, int, int], ...],
    stat_items_2: tuple[tuple[int, int, int], ...],
    *,
    total_compat: int,
    expected_triggers: float,
    sp_ev_per_round: float,
) -> dict[str, Any]:
    """
    统一终局 Rank 供需截断账本（两本笔记联合闭式计算）：
    - 上限 ΔH = cap_val * (1 + 2.44 * p_star * m_compat)
    - cap_saved[d] = overflow(H_base[d]) - overflow(H_base[d] + ΔH[d])
    - stat_rank[d] = stat_val * (1 + 2.44 * p_star * m_compat) * 0.5 * (1 - p_hit_after[d])
    - sp_rank = sp_ev_per_round * 2.44 * 0.5 * avg(1 - p_hit_after[d])
    """
    m_compat = calc_compat_note_mult(total_compat, expected_triggers)
    dim_dist = sd_ctx["dim_dist"]

    delta_h: dict[int, float] = {pid: 0.0 for pid in STAT_IDS}
    for items in (cap_items_1, cap_items_2):
        for pid, val, star in items:
            if pid in delta_h:
                p_star = NOTE_CAP_STAR_TRIG_PROB.get(star, 0.688)
                delta_h[pid] += float(val) * (1.0 + NOTE_SETTLE_ROUNDS_AVG * p_star * m_compat)

    raw_stat_gain: dict[int, float] = {pid: 0.0 for pid in STAT_IDS}
    for items in (stat_items_1, stat_items_2):
        for pid, val, star in items:
            if pid in raw_stat_gain:
                p_star = NOTE_CAP_STAR_TRIG_PROB.get(star, 0.688)
                raw_stat_gain[pid] += float(val) * (1.0 + NOTE_SETTLE_ROUNDS_AVG * p_star * m_compat)

    cap_saved_by_dim: dict[int, float] = {}
    residual_ov_by_dim: dict[int, float] = {}
    p_hit_after_by_dim: dict[int, float] = {}
    stat_rank_by_dim: dict[int, float] = {}
    sp_rank_by_dim: dict[int, float] = {}

    cap_saved_total = 0.0
    residual_ov_total = 0.0
    stat_rank_total = 0.0
    sp_per_dim_raw = float(sp_ev_per_round or 0.0) * NOTE_SETTLE_ROUNDS_AVG * 0.5 / 6.0
    sp_rank_total = 0.0

    for pid in STAT_IDS:
        dd = dim_dist[pid]
        dh = delta_h[pid]
        h_after = dd["h_base"] + dh
        ov_after = calc_overflow(dd["mu"], h_after, dd["s"])
        saved = max(0.0, dd["ov_before"] - ov_after)
        p_after = calc_hit_prob(dd["mu"], h_after, dd["s"])
        not_hit = 1.0 - p_after

        cap_saved_by_dim[pid] = saved
        residual_ov_by_dim[pid] = ov_after
        p_hit_after_by_dim[pid] = p_after
        cap_saved_total += saved
        residual_ov_total += ov_after

        st_r = raw_stat_gain[pid] * 0.5 * not_hit
        stat_rank_by_dim[pid] = st_r
        stat_rank_total += st_r

        sp_r = sp_per_dim_raw * not_hit
        sp_rank_by_dim[pid] = sp_r
        sp_rank_total += sp_r

    dim_saved_detail = [
        {
            "stat_id": pid,
            "stat_name": STAT_NAMES[pid],
            "saved": round(cap_saved_by_dim[pid], 1),
            "delta_h": round(delta_h[pid], 1),
            "residual_overflow": round(residual_ov_by_dim[pid], 1),
        }
        for pid in STAT_IDS
        if cap_saved_by_dim[pid] >= 5.0
    ]
    dim_saved_detail.sort(key=lambda x: (-x["saved"], x["stat_id"]))

    return {
        "m_compat": m_compat,
        "delta_h_by_dim": delta_h,
        "cap_saved_rank": cap_saved_total,
        "cap_saved_by_dim": cap_saved_by_dim,
        "residual_overflow": residual_ov_total,
        "residual_ov_by_dim": residual_ov_by_dim,
        "p_hit_after_by_dim": p_hit_after_by_dim,
        "stat_rank": stat_rank_total,
        "stat_rank_by_dim": stat_rank_by_dim,
        "sp_rank": sp_rank_total,
        "sp_rank_by_dim": sp_rank_by_dim,
        "dim_saved_detail": dim_saved_detail,
    }


def calc_equip_cap_overflow_summary(
    sd_ctx: dict[str, Any],
    *,
    note_delta_h: Optional[dict[int, float]] = None,
    warn_dim_threshold: float = 120.0,
) -> dict[str, Any]:
    """
    评估当前器材配卡在（可选）真实笔记上限加持后的六维残余撞顶态势：
    - overflow_dims: 裸撞顶 > 30 Rank 的高压维（按严重度降序）
    - short_cap_dims: 加上笔记上限后残余撞顶仍 >= warn_dim_threshold 的缺顶维度（用于极简短标如「缺意识顶」）
    - cap_saved_by_equips: 本套器材自身上限属性救回的终局 Rank
    """
    dim_dist = sd_ctx["dim_dist"]
    eq_cap_add = sd_ctx["eq_cap_add"]
    ndh = note_delta_h or {}

    total_ov_no_equip_cap = 0.0
    total_ov_with_equip = 0.0
    total_ov_after_notes = 0.0
    overflow_dims: list[dict[str, Any]] = []
    short_cap_dims: list[str] = []
    short_cap_dim_ids: list[int] = []

    for pid in STAT_IDS:
        dd = dim_dist[pid]
        h_no_eq = dd["h_base"] - float(eq_cap_add.get(pid, 0.0))
        ov_no_eq = calc_overflow(dd["mu"], h_no_eq, dd["s"])
        ov_eq = dd["ov_before"]
        dh_n = float(ndh.get(pid, 0.0))
        ov_after = calc_overflow(dd["mu"], dd["h_base"] + dh_n, dd["s"])

        total_ov_no_equip_cap += ov_no_eq
        total_ov_with_equip += ov_eq
        total_ov_after_notes += ov_after

        if ov_eq >= 30.0:
            overflow_dims.append({
                "stat_id": pid,
                "stat_name": STAT_NAMES[pid],
                "ov_before_notes": round(ov_eq, 1),
                "ov_after_notes": round(ov_after, 1),
                "equip_cap_add": round(float(eq_cap_add.get(pid, 0.0)), 1),
                "note_delta_h": round(dh_n, 1),
            })
        if ov_after >= warn_dim_threshold:
            short_cap_dims.append(STAT_NAMES[pid])
            short_cap_dim_ids.append(pid)

    overflow_dims.sort(key=lambda x: (-x["ov_after_notes"], -x["ov_before_notes"], x["stat_id"]))
    short_cap_sorted = [
        d["stat_name"] for d in overflow_dims if d["stat_name"] in short_cap_dims
    ] or short_cap_dims
    recommended_note_cap_dims = [d["stat_name"] for d in overflow_dims[:2]]
    cap_saved_by_equips = max(0.0, total_ov_no_equip_cap - total_ov_with_equip)

    return {
        "total_overflow_before_notes": round(total_ov_with_equip, 1),
        "total_residual_overflow": round(total_ov_after_notes, 1),
        "cap_saved_by_equips": round(cap_saved_by_equips, 1),
        "overflow_dims": overflow_dims,
        "short_cap_dims": short_cap_sorted,
        "short_cap_dim_ids": short_cap_dim_ids,
        "recommended_note_cap_dims": recommended_note_cap_dims,
        "cap_warning_short": (f"缺{short_cap_sorted[0]}顶" if short_cap_sorted else ""),
    }


def calc_joint_net_rank(
    equip_base_power: float,
    note_non_cap_rank: float,
    sd_ctx: dict[str, Any],
    note_delta_h: Optional[dict[int, float]] = None,
) -> float:
    """
    跨器材联合寻优守恒铁律：
      Joint_Net = equip_base_power + note_non_cap_rank - residual_overflow(H_equip + ΔH_notes)
    严禁同时加 cap_saved_rank 又减 residual_overflow（防止重复计入 ov_before）。
    """
    dim_dist = sd_ctx["dim_dist"]
    ndh = note_delta_h or {}
    residual_ov = 0.0
    for pid in STAT_IDS:
        dd = dim_dist[pid]
        residual_ov += calc_overflow(dd["mu"], dd["h_base"] + float(ndh.get(pid, 0.0)), dd["s"])
    return float(equip_base_power) + float(note_non_cap_rank) - residual_ov
