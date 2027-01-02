#!/usr/bin/env python3
"""
ev/primitives.py — 1200 折半曲线、属性估值、雪原状态/数学原语、扭蛋/笔记蛋基础查询与 HUD 顶栏格式化（DAG L1）。
"""

from __future__ import annotations

import math
import re
from typing import Any, Optional

import crowd_dict
from coach_catalogs import (
    BLIZZARD_BUILDING_LV3_PASSIVES,
    BLIZZARD_DINER_STORE_PPA_DELTA_BY_LV,
    BLIZZARD_LAMP_EQUIP_ID,
    BLIZZARD_MATERIAL_TO_BUILDING,
    BLIZZARD_NOTE_EGG_CFG_IDS,
    BLIZZARD_STORE_ITEM_CATALOG,
    FIXED_STAT_BASE_W,
    GASHAPON_CFG_NOTES,
    MINIGAME_CFG_CATALOG,
    NON_CRIT_EQUIPMENT_IDS,
    SHORT_STAT_NAMES,
    STORE_ITEM_CATALOG,
    get_active_focus,
    get_blizzard_building_cost,
    get_blizzard_mode,
    get_char_rec_stats,
    resolve_blizzard_gashapon_base_and_tier,
)
from edu_state_machine import (
    get_temperature_tier,
    infer_exp_round,
    is_blizzard_chapter,
    is_char_wish_event_id,
    lookup_wish_task_spec,
)

from .constants import (
    BLIZZARD_GASHA_TIER_BY_BASE_ID,
    BLIZZARD_GASHA_TIER_META,
    BLIZZARD_SAT_ROUNDS_CH6,
    BLIZZARD_SAT_ROUNDS_CH7,
    BLIZZARD_WEEKDAY_TRAIN_ROUNDS_CH6,
    BLIZZARD_WEEKDAY_TRAIN_ROUNDS_CH7,
    FIXED_SHOP_REFRESH_WEEKDAY_ROUNDS,
    NIGHTLY_PS_REGEN_STATE_MAP,
    REGULAR_FRI_ROUNDS_CH6_WORK,
    REGULAR_FRI_ROUNDS_W1_W5,
    SHIRAKAMI_GOLD_GIFT_GOLD,
    WEEK_LAST_WEEKDAY_ROUNDS_CH7,
    WEEK_LAST_WEEKDAY_ROUNDS_FULL,
)


def is_non_crit_equip(cfg_id: int, state: Optional[dict] = None) -> bool:
    """判断器材是否属于不可暴击友人/辅助卡（雪原下同步排除 11010 薪火之灯；ch5 零变更）。"""
    cid = int(cfg_id or 0)
    if cid in NON_CRIT_EQUIPMENT_IDS:
        return True
    if state is not None and is_blizzard_chapter(state) and cid == BLIZZARD_LAMP_EQUIP_ID:
        return True
    return False


def is_store_item_buyable(item: Optional[dict]) -> bool:
    """判定商店货架项当前是否可购买（库存 > 0 且未被雪原低温冰封 frozen=True；老剧本 ch5 恒为 False）。"""
    if not isinstance(item, dict):
        return False
    return int(item.get("num", 0) or 0) > 0 and not bool(item.get("frozen", False))


def _adapt_dynamic_store_meta(entry: Optional[dict]) -> Optional[dict]:
    """将 overlay / 本机视觉学习表中的规范化商店条目适配为 EV 引擎兼容副本（不改原对象）。"""
    if not isinstance(entry, dict):
        return None
    out = dict(entry)
    mode_s = str(out.get("mode") or "").strip().lower()
    if mode_s in ("random_1", "random"):
        out["mode"] = "rand_1"
    return out


def _lookup_local_learned_store_item(iid: int, state: Optional[dict], chapter_family: str) -> Optional[dict]:
    if not isinstance(state, dict):
        return None
    learned = state.get("blizzard_store_learned_map")
    if not isinstance(learned, dict) or not learned:
        return None
    entry = learned.get(iid)
    if entry is None:
        entry = learned.get(str(iid))
    if not isinstance(entry, dict):
        return None
    ent_fam = str(entry.get("chapter_family") or "").strip().lower()
    if ent_fam and chapter_family and ent_fam != chapter_family:
        return None
    return _adapt_dynamic_store_meta(entry)


def _resolve_non_blizzard_chapter_family(state: Optional[dict]) -> str:
    """将非雪原章节归一化为 crowd_dict 剧本族（'ch5' / 'other'）。"""
    if not isinstance(state, dict):
        return "ch5"
    try:
        fam = str(crowd_dict.chapter_family_from_state(state) or "").strip().lower()
        if fam:
            return fam
    except Exception:
        pass
    try:
        ch_id = int(state.get("chapter_cfg_id", 5) or 5)
    except (TypeError, ValueError):
        return "ch5"
    return "ch5" if ch_id == 5 else "other"


def _lookup_overlay_store_item_safe(iid_i: int, chapter_family: str) -> Optional[dict]:
    """查询公共词典商店 overlay（支持 blizzard / ch5 / other 桶），异常静默返回 None。"""
    try:
        ov = crowd_dict.lookup_overlay_store_item(iid_i, chapter_family)
        if ov is not None:
            return _adapt_dynamic_store_meta(ov)
    except Exception:
        return None
    return None


def is_pure_ps_cap_store_item(meta: Optional[dict]) -> bool:
    """判定是否为「纯精力上限 ±N」商店道具（无即时回体 ps 且无属性增量 gain/per_stat）。"""
    if not isinstance(meta, dict):
        return False
    cap_d = int(meta.get("ps_cap_delta", 0) or 0)
    if cap_d == 0:
        return False
    if int(meta.get("ps", 0) or 0) != 0 or bool(meta.get("is_gamble")):
        return False
    if meta.get("gain") is not None or meta.get("per_stat") is not None:
        return False
    return str(meta.get("cat") or "") in ("stamina", "stat", "special")


def _normalize_dynamic_store_meta(meta: Optional[dict]) -> Optional[dict]:
    """
    将云端 overlay 或本机 OCR 学习到的「纯精力上限 ±N」条目归一化为 `cat="stat"` 永久增益，
    并剥离旧兼容字段 `max_ps`（避免与赌药最大回体量混淆或被即时回体分支当 0 回体药忽略）。
    """
    if not isinstance(meta, dict):
        return meta
    cat = str(meta.get("cat") or "")
    has_ps = int(meta.get("ps", 0) or 0) != 0 or bool(meta.get("is_gamble"))
    has_stat = meta.get("gain") is not None or meta.get("per_stat") is not None
    raw_cap = meta.get("ps_cap_delta")
    if raw_cap is None and cat == "stamina" and not has_ps and not has_stat and meta.get("max_ps") is not None:
        raw_cap = meta.get("max_ps")
    try:
        cap_i = int(raw_cap or 0)
    except (TypeError, ValueError):
        cap_i = 0
    if cap_i != 0 and not has_ps and not has_stat and cat in ("stamina", "stat", "special"):
        if cat == "stat" and meta.get("ps_cap_delta") == cap_i and "max_ps" not in meta:
            return meta
        out = dict(meta)
        out["cat"] = "stat"
        out["ps_cap_delta"] = cap_i
        out.pop("max_ps", None)
        if "uses_store_ppa" not in out:
            out["uses_store_ppa"] = False
        return out
    return meta


def get_store_item_meta(iid: int, state: Optional[dict] = None) -> Optional[dict]:
    """
    按剧本隔离读取商店道具目录（硬锁只补未知、绝不覆写静态表）：
    查表优先级：静态表 → crowd_dict overlay → 本机内存视觉学习表 `blizzard_store_learned_map`。
    """
    iid_i = int(iid or 0)
    if state is not None and is_blizzard_chapter(state):
        meta = BLIZZARD_STORE_ITEM_CATALOG.get(iid_i)
        if meta is not None:
            return meta
        ov = _lookup_overlay_store_item_safe(iid_i, "blizzard")
        if ov is not None:
            return _normalize_dynamic_store_meta(ov)
        return _normalize_dynamic_store_meta(_lookup_local_learned_store_item(iid_i, state, "blizzard"))
    # 热路径快速分支：常规 ch5（或未传 state）直接 O(1) 命中静态表，避免周末 DP 热循环频繁归一化剧本族
    raw_ch = state.get("chapter_cfg_id") if isinstance(state, dict) else None
    is_future_other = raw_ch is not None and raw_ch != 5
    if is_future_other and (30000 <= iid_i <= 39999):
        fam_o = _resolve_non_blizzard_chapter_family(state)
        if fam_o == "other":
            ov = _lookup_overlay_store_item_safe(iid_i, "other")
            if ov is not None:
                return _normalize_dynamic_store_meta(ov)
            return _normalize_dynamic_store_meta(_lookup_local_learned_store_item(iid_i, state, "other"))
    meta = STORE_ITEM_CATALOG.get(iid_i)
    if meta is not None:
        return meta
    fam = _resolve_non_blizzard_chapter_family(state) if is_future_other else "ch5"
    ov = _lookup_overlay_store_item_safe(iid_i, fam)
    if ov is not None:
        return _normalize_dynamic_store_meta(ov)
    return _normalize_dynamic_store_meta(_lookup_local_learned_store_item(iid_i, state, fam))


def clean_store_item_display_name(name: str) -> str:
    """剥离目录名中自带的说明性括号后缀（如 '(50金)' / '(随机+20)'），保留游戏内完整原名与 '+'/'++' 后缀。"""
    s = str(name or "").strip()
    if not s:
        return ""
    return re.sub(r"\((?:随机[+-]?\d+|\d+金)\)$", "", s).strip()


def get_blizzard_store_ppa_parts(state: Optional[dict], bucket: int) -> tuple[int, int]:
    """
    拆解雪原商店属性加成的两个独立取整乘区 `(store_ppa_bucket_pct, eff66_pct)`（老剧本 ch5 恒返 `(0, 0)`）：
    实机 36/36 + 线上 11/11 零误差证实：
    `raw = base + (base * store_ppa[bucket]) // 100 + (base * eff66_pct) // 100`，再按 1200 分段折半。
    若精简状态字典仅含部分桶键（未显式给出该 `bucket`），向下回退至最近已填桶（实机日志全键齐全，永不触发回退）。
    """
    if not isinstance(state, dict) or not is_blizzard_chapter(state):
        return 0, 0
    sppa = state.get("store_ppa") or {}
    b_i = int(bucket)
    raw_ppa = sppa.get(b_i)
    if raw_ppa is None and sppa:
        for fb in range(b_i - 1, 1, -1):
            if fb in sppa:
                raw_ppa = sppa[fb]
                break
    base_ppa = max(0, int(raw_ppa or 0))
    extra_pct = max(0, int(state.get("store_extra_effect_pct", 0) or 0))
    return base_ppa, extra_pct


def get_blizzard_store_eff_ppa(state: Optional[dict], bucket: int) -> int:
    """
    雪原商店有效属性加成合计百分比（老剧本 ch5 恒返 0），用于线性比例估算与阈值判断；
    精确单件属性增量请用 `get_blizzard_store_ppa_parts()` 搭配 `calc_blizzard_store_boosted()` / `apply_blizzard_ppa(..., eff66_pct=...)` 分别取整。
    """
    base_ppa, extra_pct = get_blizzard_store_ppa_parts(state, bucket)
    return max(0, base_ppa + extra_pct)


def get_store_potion_effective_ps(meta: Optional[dict], state: Optional[dict] = None) -> tuple[int, int]:
    """
    计算商店回体药的实际回体量 (ps, max_ps)：
    - 老剧本 ch5 恒返目录基础值（0 漂移）；
    - 雪原实机 8/8 样本 0 误差实锤：store_ppa（餐车/雪灯祭）仅加属性、不加回体，
      而商店事件通用效果 effect_type=66（物超所值！store_extra_effect_pct，如 +12%）同步按
      floor(base * (100 + extra_pct) // 100) 放大商店回体药（20->22 / 30->33 / 60->67 / 80->89）。
    """
    if not isinstance(meta, dict):
        return 0, 0
    base_ps = int(meta.get("ps", 0) or 0)
    if base_ps <= 0 and not meta.get("is_gamble"):
        return 0, 0
    base_max = int(meta.get("max_ps", base_ps) or base_ps)
    if not isinstance(state, dict) or not is_blizzard_chapter(state):
        return base_ps, base_max
    extra_pct = max(0, int(state.get("store_extra_effect_pct", 0) or 0))
    if extra_pct <= 0:
        return base_ps, base_max
    if meta.get("is_gamble"):
        eff_max = (base_max * (100 + extra_pct)) // 100
        eff_ps = eff_max // 2 if base_max > 0 else (base_ps * (100 + extra_pct)) // 100
        return eff_ps, eff_max
    eff_ps = (base_ps * (100 + extra_pct)) // 100
    return eff_ps, eff_ps


def get_effective_season_enhance_total_lv(state: Optional[dict]) -> Optional[int]:
    """读取雪原强化总等级：优先使用强化面板实测下发的真实值，未点面板时保守回退至 source_type=4 反推下界。"""
    if not isinstance(state, dict):
        return None
    raw = state.get("season_enhance_total_lv")
    if raw is not None:
        try:
            return int(raw)
        except (TypeError, ValueError):
            pass
    inf = state.get("season_enhance_total_lv_inferred")
    if inf is not None:
        try:
            return int(inf)
        except (TypeError, ValueError):
            pass
    return None


def get_blizzard_enhance_mat_bonus(state: Optional[dict]) -> float:
    """
    读取雪原强化树带来的周中训练/出行单回合建材额外产出加成（57 节点实机总表实锤）：
    - 未观测或 <60 级：0.0
    - >=60 级：+1.0
    - >=80 级：+3.0
    - >=180 级：+5.0
    - >=250 级：+6.0
    """
    enh_lv = get_effective_season_enhance_total_lv(state)
    if enh_lv is None:
        return 0.0
    if enh_lv >= 250:
        return 6.0
    if enh_lv >= 180:
        return 5.0
    if enh_lv >= 80:
        return 3.0
    if enh_lv >= 60:
        return 1.0
    return 0.0


def get_blizzard_enhance_mat_delta(
    state: Optional[dict],
    *,
    baseline_bonus: float = 3.0,
) -> float:
    """
    返回高强化（>=180 / >=250 级）相对已标定基线（默认 80~179 级 +3.0）的额外单回合建材增量：
    - 未观测或 <180 级时返回 0.0（严格保住 <=179 级历史实盘、Blood Phase 4 对拍与黄金回放零漂移）；
    - 180~249 级返回 +2.0，>=250 级返回 +3.0。
    """
    if get_effective_season_enhance_total_lv(state) is None:
        return 0.0
    return max(0.0, get_blizzard_enhance_mat_bonus(state) - float(baseline_bonus))


WISH_ACCUMULATE_KINDS: frozenset[str] = frozenset((
    "stat_gain",
    "train_count",
    "shop_buy",
    "gasha_buy",
    "teammate_count",
))


def get_active_gold_hold_task(state: Optional[dict]) -> Optional[dict]:
    """
    统一读取当前活跃的攒钱类心愿任务（kind == 'gold_hold'）：
    1. 优先向下兼容 state['active_gold_task']（含旧单测桩与龙宫寺 113..116）；
    2. 其次扫描 state['active_wish_tasks'] 中由 wish_tasks（静态表 / overlay / verified_overrides）
       声明为 kind == 'gold_hold' 且有合法 target 的活跃任务；
    3. 对未收录的未知 task_cfg_id 绝不臆测为 gold_hold，严守不乱锁金币。
    """
    if not isinstance(state, dict):
        return None
    gt = state.get("active_gold_task")
    if isinstance(gt, dict) and int(gt.get("status", 0) or 0) == 1:
        tid = int(gt.get("id", 0) or 0)
        spec = lookup_wish_task_spec(tid) if tid > 0 else None
        if isinstance(spec, dict) and (not gt.get("reward_mode") or not gt.get("reward_ev")):
            merged = dict(gt)
            merged.setdefault("kind", str(spec.get("kind") or "gold_hold"))
            if not merged.get("reward_ev") and spec.get("reward_ev") is not None:
                merged["reward_ev"] = int(spec["reward_ev"])
            if not merged.get("reward_mode") and spec.get("reward_mode"):
                merged["reward_mode"] = str(spec["reward_mode"])
            if not merged.get("name") and spec.get("name"):
                merged["name"] = str(spec["name"])
            return merged
        return gt

    for t in (state.get("active_wish_tasks") or ()):
        if not isinstance(t, dict) or int(t.get("status", 0) or 0) != 1:
            continue
        tid = int(t.get("id", 0) or 0)
        kind = str(t.get("kind") or "").strip().lower()
        target = int(t.get("target", t.get("target_gold", 0)) or 0)
        reward_ev = int(t.get("reward_ev", 0) or 0)
        reward_mode = str(t.get("reward_mode") or "")
        name = str(t.get("name") or "")
        if tid > 0 and (not kind or target <= 0):
            spec = lookup_wish_task_spec(tid)
            if isinstance(spec, dict):
                kind = kind or str(spec.get("kind") or "").strip().lower()
                if target <= 0 and spec.get("target") is not None:
                    target = int(spec["target"])
                if reward_ev <= 0 and spec.get("reward_ev") is not None:
                    reward_ev = int(spec["reward_ev"])
                if not reward_mode and spec.get("reward_mode"):
                    reward_mode = str(spec["reward_mode"])
                if not name and spec.get("name"):
                    name = str(spec["name"])
        if kind == "gold_hold" and target > 0:
            lr = int(t.get("left_round", 0) or 0)
            dl = t.get("deadline_round")
            if dl is None:
                dl = (infer_exp_round(state) + lr) if (0 < lr < 900) else 49
            return {
                "id": tid,
                "target": target,
                "progress": int(t.get("progress", 0) or 0),
                "left_round": lr,
                "deadline_round": int(dl),
                "status": 1,
                "kind": "gold_hold",
                "reward_ev": reward_ev,
                "reward_mode": reward_mode,
                "name": name,
            }
    return None


def get_active_accumulate_wish_tasks(state: Optional[dict]) -> list[dict]:
    """
    返回当前活跃且已收录为 accumulate 类（stat_gain/train_count/shop_buy/gasha_buy/teammate_count）的未达标心愿任务列表。
    未知 task_cfg_id 一律过滤（不装懂、不乱加分）。
    """
    if not isinstance(state, dict):
        return []
    raw_tasks = state.get("active_wish_tasks")
    if not raw_tasks:
        return []
    out: list[dict] = []
    for t in raw_tasks:
        if not isinstance(t, dict) or int(t.get("status", 0) or 0) != 1:
            continue
        tid = int(t.get("id", 0) or 0)
        kind = str(t.get("kind") or "").strip().lower()
        target = int(t.get("target", 0) or 0)
        stat_id = int(t.get("stat_id", 0) or 0)
        reward_ev = int(t.get("reward_ev", 0) or 0)
        name = str(t.get("name") or "")
        if tid > 0 and (not kind or target <= 0 or reward_ev <= 0):
            spec = lookup_wish_task_spec(tid)
            if isinstance(spec, dict):
                kind = kind or str(spec.get("kind") or "").strip().lower()
                if target <= 0 and spec.get("target") is not None:
                    target = int(spec["target"])
                if stat_id == 0 and spec.get("stat_id") is not None:
                    stat_id = int(spec["stat_id"])
                if reward_ev <= 0 and spec.get("reward_ev") is not None:
                    reward_ev = int(spec["reward_ev"])
                if not name and spec.get("name"):
                    name = str(spec["name"])
        if kind not in WISH_ACCUMULATE_KINDS or target <= 0 or reward_ev <= 0:
            continue
        prog = max(0, int(t.get("progress", 0) or 0))
        if prog >= target:
            continue
        raw_lr = t.get("left_round")
        out.append({
            "id": tid,
            "kind": kind,
            "target": target,
            "progress": prog,
            "stat_id": stat_id,
            "reward_ev": min(800, reward_ev),
            "left_round": 999 if raw_lr is None else int(raw_lr),
            "name": name,
        })
    return out


def calc_wish_accumulate_action_bonus(
    state: Optional[dict],
    action_kind: str,
    *,
    stat_gains: Optional[dict] = None,
    teammate_cnt: int = 0,
    action_count: int = 1,
) -> tuple[float, list[str]]:
    """
    轻量通用 accumulate 心愿进度推力调度器：
    - 覆盖 stat_gain / train_count / shop_buy / gasha_buy / teammate_count 五类单调累积任务；
    - 根据剩余缺口 (target - progress)、left_round 与 reward_ev 叠加有上限护栏的温和边际加分（cap <= reward_ev），
      推进任务但绝不绑架整局；无活跃已知 accumulate 任务时 O(1) 短路返回 (0.0, [])，保证老对局 0 漂移。
    """
    tasks = get_active_accumulate_wish_tasks(state)
    if not tasks:
        return 0.0, []

    act = str(action_kind or "").strip().lower()
    total_bonus = 0.0
    tags: list[str] = []

    for t in tasks:
        kind = t["kind"]
        target = float(t["target"])
        prog = float(t["progress"])
        gap = max(0.0, target - prog)
        if gap <= 0.0 or target <= 0.0:
            continue
        reward_ev = float(t["reward_ev"])
        left_r = int(t["left_round"])
        stat_id = int(t["stat_id"])

        raw_step = 0.0
        if kind == "stat_gain":
            if isinstance(stat_gains, dict) and stat_gains:
                if stat_id in (101, 102, 103, 104, 105, 106):
                    raw_step = max(0.0, float(stat_gains.get(stat_id, 0) or 0))
                else:
                    raw_step = sum(
                        max(0.0, float(v or 0))
                        for k, v in stat_gains.items()
                        if str(k).isdigit() and int(k) in (101, 102, 103, 104, 105, 106)
                    )
        elif kind == "train_count" and act == "train":
            raw_step = float(max(0, int(action_count or 1)))
        elif kind == "shop_buy" and act == "shop_buy":
            raw_step = float(max(0, int(action_count or 1)))
        elif kind == "gasha_buy" and act == "gasha_buy":
            raw_step = float(max(0, int(action_count or 1)))
        elif kind == "teammate_count" and act == "train":
            raw_step = float(max(0, int(teammate_cnt or 0)))

        eff_step = min(gap, raw_step)
        if eff_step <= 0.0:
            continue

        if left_r >= 900:
            urgency = 0.75
        elif left_r <= 2:
            urgency = 1.20
        elif left_r <= 5:
            urgency = 1.05
        else:
            urgency = 0.85

        raw_val = reward_ev * (eff_step / target) * urgency
        if eff_step >= gap:
            # 本步直接达标兑现：确保兑现推力有感知，但严格封顶 <= reward_ev
            step_bonus = min(reward_ev, max(raw_val, min(reward_ev, reward_ev * (gap / target) * 1.15)))
        else:
            # 中间推进步：温和推力且单步严守不超过 reward_ev * 0.65，防止单步绑架整局
            step_bonus = min(reward_ev * 0.65, raw_val)

        step_bonus = round(min(reward_ev, max(0.0, step_bonus)), 1)
        if step_bonus >= 0.5:
            total_bonus += step_bonus
            lbl = t.get("name") or "心愿"
            tags.append(f"🎯{lbl}+{step_bonus:.0f}")

    return round(total_bonus, 1), tags


def is_blizzard_wish_gated(state: Optional[dict]) -> bool:
    """
    雪原低强化期心愿/专属事件门禁：
    - 老剧本 ch5 恒返 False（零漂移）；
    - 雪原下只要观测到任意活跃心愿任务（active_wish_tasks / active_gold_task status==1）、
      任意已触发 910xxxx/91xxxx 角色心愿剧情事件（seen_char_wish_events 或 cur_story）、
      或 state_id=396，即自动判定本局已过 210 级心愿解锁门禁（返回 False）；
    - 否则按雪原强化等级 season_enhance_total_lv（或反推下界）< 210（或未观测）返回 True。
    """
    if not is_blizzard_chapter(state):
        return False
    if get_active_gold_hold_task(state) is not None:
        return False
    if any(
        isinstance(t, dict) and int(t.get("status", 0) or 0) == 1
        for t in (state.get("active_wish_tasks") or ())
    ):
        return False
    if 396 in (state.get("active_states") or set()):
        return False
    if any(is_char_wish_event_id(ev_i) for ev_i in (state.get("seen_char_wish_events") or ())):
        return False
    cur_st = state.get("cur_story")
    if isinstance(cur_st, (tuple, list)) and cur_st and is_char_wish_event_id(cur_st[0]):
        return False
    enh_lv = get_effective_season_enhance_total_lv(state)
    if enh_lv is None:
        return True
    return enh_lv < 210


def has_blizzard_onsen_r25_full_team(state: Optional[dict]) -> bool:
    """
    雪原 200 级口哨强化节点：温泉合宿最后一个可训练回合（exp_round=25 周四）全体 4 名队友必出现在所有训练选项上。
    严格隔离老剧本 ch5、未观测强化等级（None）与 <200 级对局（恒返 False，零漂移）。
    """
    if not is_blizzard_chapter(state):
        return False
    enh_lv = get_effective_season_enhance_total_lv(state)
    return enh_lv is not None and enh_lv >= 200


def get_blizzard_onsen_r25_ps_req(state: Optional[dict]) -> tuple[int, int]:
    """
    返回雪原 200 级温泉周四（R25 全员上阵）1~5 号训练的硬性耗体与安全进场体力线 (r25_cost, r25_safe_ps)：
    - 实机耗体公式：Lv5 温泉基础 -30 + 4 名队友 -15 = -45（协助卡减耗 -2 为 -43）；
    - 若已挂载覆盖至 R25 的省体牛奶（303/304），耗体按 ×0.55 折至 ~25；
    - 2★~3★ 薪火之灯（-15% 失败率减免）安全后余体缓冲 +15（无牛奶安全线 60 体），
      无灯或 0★~1★ 低星灯缓冲 +25（无牛奶安全线 70 体）；下限不低于常规 55 体。
    """
    if not isinstance(state, dict):
        return 45, 60
    exp_r = infer_exp_round(state)
    act_st = state.get("active_states") or ()
    st_rounds = state.get("state_rounds") or {}
    need_days = max(1, 25 - exp_r + 1) if exp_r <= 25 else 1
    milk_covers_r25 = False
    for sid in (303, 304):
        if sid in act_st:
            rem_r = st_rounds.get(sid)
            if rem_r is None or int(rem_r or 0) >= need_days:
                milk_covers_r25 = True
                break
    r25_cost = int(round(45 * (0.55 if milk_covers_r25 else 1.0)))
    lamp_info = get_blizzard_lamp_info(state)
    raw_lamp_lv = state.get("lamp_awake_level")
    is_low_or_no_lamp = (not lamp_info.get("has_lamp")) or (
        raw_lamp_lv is not None and int(raw_lamp_lv) <= 1
    )
    end_buf = 25 if is_low_or_no_lamp else 15
    r25_safe_ps = r25_cost + end_buf
    return r25_cost, r25_safe_ps


def get_blizzard_lamp_info(state: dict) -> dict:
    """统一读取雪原 11010 薪火之灯状态（星级/突破/熟度/已触发事件/下一个排队事件）。"""
    sup_tram = state.get("supactor_trammel") or {}
    c2cfg = state.get("supactor_card_to_cfg") or {}
    c_tram = state.get("supactor_card_trammel") or {}
    has_lamp = bool(state.get("has_lamp")) or (BLIZZARD_LAMP_EQUIP_ID in sup_tram) or (
        BLIZZARD_LAMP_EQUIP_ID in c2cfg.values()
    )
    tram = int(state.get("lamp_trammel", 0) or 0)
    tram = max(tram, int(sup_tram.get(BLIZZARD_LAMP_EQUIP_ID, 0) or 0))
    for cid_k, cfg_k in c2cfg.items():
        if int(cfg_k or 0) == BLIZZARD_LAMP_EQUIP_ID:
            tram = max(tram, int(c_tram.get(cid_k, 0) or 0))
    tram = min(100, max(0, tram))
    fired = {int(x) for x in (state.get("lamp_fired_events") or set()) if str(x).isdigit()}
    raw_awake = state.get("lamp_awake_level")
    awake_lv = int(raw_awake or 0)
    break_lv = int(state.get("lamp_break_level", 0) or 0)
    next_ev: Optional[int] = None
    if has_lamp:
        # 0★ 未觉醒触发奇数版 (6101001/03/05)，1★+ 觉醒触发偶数版 (6101002/04/06)；
        # 同熟练度档位任一版本已触发即视为该里程碑已消耗（未显式传入 lamp_awake_level 时兼容旧桩默认偶数版）
        use_base_variant = (
            (raw_awake is not None and awake_lv <= 0 and not (fired & {6101002, 6101004, 6101006}))
            or bool(fired & {6101001, 6101003, 6101005})
        )
        for thresh_t, base_ev, awake_ev in ((50, 6101001, 6101002), (70, 6101003, 6101004), (100, 6101005, 6101006)):
            if tram >= thresh_t and not (fired & {base_ev, awake_ev}):
                next_ev = base_ev if use_base_variant else awake_ev
                break
    return {
        "has_lamp": has_lamp,
        "trammel": tram,
        "awake_level": awake_lv,
        "break_level": break_lv,
        "fired_events": fired,
        "next_event": next_ev,
    }


def get_blizzard_temperature(state: dict) -> int:
    """读取当前雪原摄氏温度（缺失时按常驻温度状态或模式初温安全回落）。"""
    raw_t = state.get("temperature")
    if raw_t is not None:
        try:
            return int(raw_t)
        except (TypeError, ValueError):
            pass
    tier = get_temperature_tier(state)
    if tier == "extreme_cold":
        return -33
    if tier == "severe_cold":
        return -25
    if tier == "cold":
        return -15
    mode = get_blizzard_mode(state.get("chapter_cfg_id"))
    return int(mode["init_temp"]) if mode else -33


def get_chapter_cfg_id(state: Optional[dict]) -> int:
    """统一读取剧本章节 ID（缺省回落老剧本 5；雪原下为 6 大师 / 7 普通）。"""
    if not isinstance(state, dict):
        return 5
    return int(state.get("chapter_cfg_id", 5) or 5)


def blizzard_weekday_rounds_for_state(state: dict) -> tuple[int, ...]:
    cid = int(state.get("chapter_cfg_id", 7) or 7)
    return BLIZZARD_WEEKDAY_TRAIN_ROUNDS_CH6 if cid == 6 else BLIZZARD_WEEKDAY_TRAIN_ROUNDS_CH7


def blizzard_sat_rounds_for_state(state: dict) -> tuple[int, ...]:
    cid = int(state.get("chapter_cfg_id", 7) or 7)
    return BLIZZARD_SAT_ROUNDS_CH6 if cid == 6 else BLIZZARD_SAT_ROUNDS_CH7


def blizzard_work_friday_rounds_for_state(state: Optional[dict]) -> tuple[int, ...]:
    """返回后接周末双打工的常规周五集合（雪原大师 ch6 含 W6 雪灯祭周五 R40，其余为 W1~W5）。"""
    if is_blizzard_chapter(state) and get_chapter_cfg_id(state) == 6:
        return REGULAR_FRI_ROUNDS_CH6_WORK
    return REGULAR_FRI_ROUNDS_W1_W5


def week_last_weekday_rounds_for_state(state: Optional[dict]) -> tuple[int, ...]:
    """返回本周最后常规平日训集合（雪原普通 ch7 43R 制截到 R40，ch5/ch6 49R 制含决赛周五 R46）。"""
    if is_blizzard_chapter(state) and get_chapter_cfg_id(state) == 7:
        return WEEK_LAST_WEEKDAY_ROUNDS_CH7
    return WEEK_LAST_WEEKDAY_ROUNDS_FULL


def is_regular_w1_w5_friday(exp_r: int) -> bool:
    """判定是否为 W1~W5 常规周五（跨剧本通用，不含 W6 R40 与决赛 R46）。"""
    return int(exp_r) in REGULAR_FRI_ROUNDS_W1_W5


def is_fixed_shop_refresh_weekday(exp_r: int) -> bool:
    """判定是否为固定平日刷店前夜（R09 / R44）。"""
    return int(exp_r) in FIXED_SHOP_REFRESH_WEEKDAY_ROUNDS


def is_final_clearance_round(state: Optional[dict], exp_r: Optional[int] = None) -> bool:
    """判定当前是否已进入无后续训练的终局清仓阶段（雪原 ch7 >=43 / ch6 >=48，老剧本 ch5 >=48）。
    注意：ch6 R48 虽属终局阶段（不再为下周留金），但其 Store 38 跨日延续至 R49 决赛前终店；
    商店是否跨日延续须结合 `is_ch6_r48_store_persists_r49()` 判断，严禁把 R48 误当立即刷店清仓窗。
    """
    st = state if isinstance(state, dict) else {}
    er = infer_exp_round(st) if exp_r is None else int(exp_r)
    if is_blizzard_chapter(st):
        cid = get_chapter_cfg_id(st)
        return (cid == 7 and er >= 43) or (cid == 6 and er >= 48)
    return er >= 48


def is_ch6_r48_store_persists_r49(state: Optional[dict], exp_r: Optional[int] = None) -> bool:
    """判定当前是否为雪原大师 ch6 R48 末周周六且商店跨日延续至 R49 决赛前终店（当天行动后不刷新/不关闭）。"""
    st = state if isinstance(state, dict) else {}
    if not is_blizzard_chapter(st) or get_chapter_cfg_id(st) != 6:
        return False
    er = infer_exp_round(st) if exp_r is None else int(exp_r)
    if er != 48:
        return False
    if st.get("store_feature_open") is False and not st.get("store_items"):
        return False
    return True


def is_ryuguji_650_gold_task(gold_task: Optional[dict]) -> bool:
    """判定是否为龙宫寺 650 金最高档攒钱心愿任务（task_cfg_id=116 / reward_mode='ryuguji_free_shop_refresh'；实机仅此档验收后刷新商店）。"""
    if not isinstance(gold_task, dict):
        return False
    if int(gold_task.get("status", 0) or 0) != 1:
        return False
    tid = int(gold_task.get("id", 0) or 0)
    reward_mode = str(gold_task.get("reward_mode") or "").strip().lower()
    if tid == 116 or reward_mode == "ryuguji_free_shop_refresh":
        return True
    # 兼容未填 id 的旧龙宫寺单测桩；非龙宫寺的新 gold_hold 任务（如林原树里）绝不误触发 R30 刷店清仓
    if tid not in (0, 113, 114, 115, 116):
        return False
    target = int(gold_task.get("target", gold_task.get("target_gold", 0)) or 0)
    return target >= 650


def is_ryuguji_650_pre_refresh_eve(state: Optional[dict], exp_r: Optional[int] = None) -> bool:
    """
    判定当前是否为「龙宫寺 650 档攒钱心愿验收前夜（R30 第 5 周周二）且可确定达标」：
    - 实机日志双局对照实锤：仅 650 档 (task_cfg_id=116) 在 R31(W5·周三) 达标验收时（不扣金币），
      除挂上 4 天全免费 state_id=377 外，还会强制刷新商店整批货架并清零重置岚山吟子 6 次补货表；
    - 仅当当前现金 + 货架 0 金确定纯送钱礼盒（不含随机剧情与大乐透）>= target(650) 时返回 True，
      未达标时明天不会刷新商店，严防误解封延迟赠礼或误花任务底金。
    """
    st = state if isinstance(state, dict) else {}
    if int(st.get("round_type", 1) or 1) != 1:
        return False
    gold_task = get_active_gold_hold_task(st)
    if not is_ryuguji_650_gold_task(gold_task):
        return False
    er = infer_exp_round(st) if exp_r is None else int(exp_r)
    deadline_r = int(gold_task.get("deadline_round", 31) or 31)
    if er != (deadline_r - 1):
        return False
    target = int(gold_task.get("target", gold_task.get("target_gold", 650)) or 650)
    gold_now = max(0, int(st.get("gold", 0) or 0))
    if gold_now >= target:
        return True
    # 计入货架上 0 金且确定纯送钱礼盒的保守基数（1151/31056:+50, 1152/31057:+100, 白神零用钱组），不透支随机事件
    free_cash = 0
    for it in (st.get("store_items") or []):
        if not is_store_item_buyable(it):
            continue
        if int(it.get("price", 0) or 0) != 0:
            continue
        iid = int(it.get("id", 0) or 0)
        qty = max(1, int(it.get("num", 1) or 1))
        if iid in (1151, 31056):
            free_cash += 50 * qty
        elif iid in (1152, 31057):
            free_cash += 100 * qty
        elif iid in SHIRAKAMI_GOLD_GIFT_GOLD:
            free_cash += int(SHIRAKAMI_GOLD_GIFT_GOLD[iid]) * qty
    return (gold_now + free_cash) >= target


def is_bliz_weekday_pre_refresh_eve(state: Optional[dict], exp_r: Optional[int] = None) -> bool:
    """判定雪原平日商店刷店/关店前夜（R09 / R44 / 龙宫寺 650 档达标 R30 或 ch7 终店 R43+；不含常规周日与 ch6 R48）。"""
    if not is_blizzard_chapter(state):
        return False
    st = state if isinstance(state, dict) else {}
    er = infer_exp_round(st) if exp_r is None else int(exp_r)
    return (
        (er in FIXED_SHOP_REFRESH_WEEKDAY_ROUNDS)
        or (get_chapter_cfg_id(st) == 7 and er >= 43)
        or is_ryuguji_650_pre_refresh_eve(st, er)
    )


def is_bliz_shop_cycle_terminal_weekday(state: Optional[dict], exp_r: Optional[int] = None) -> bool:
    """判定雪原商店周期是否已无剩余延后平日训练窗（R09 / R44 / 龙宫寺 650 档达标 R30 或 R45+ 终盘）。"""
    if not is_blizzard_chapter(state):
        return False
    st = state if isinstance(state, dict) else {}
    er = infer_exp_round(st) if exp_r is None else int(exp_r)
    return (
        (er in FIXED_SHOP_REFRESH_WEEKDAY_ROUNDS)
        or (er >= 45)
        or is_ryuguji_650_pre_refresh_eve(st, er)
    )


def blizzard_is_final_train(state: dict, exp_r: int, round_num: int) -> bool:
    """判定当前是否处于雪原最后一次训练（区分 ch7 43R 与 ch6 49R）。"""
    cid = int(state.get("chapter_cfg_id", 7) or 7)
    has_dm = has_doumeki_in_lineup(state)
    if cid == 7:
        return (exp_r >= 41) if has_dm else (exp_r >= 40)
    return (exp_r >= 48) if has_dm else (exp_r >= 46 if exp_r > 0 else round_num >= 30)


def get_blizzard_building_lv(state: Optional[dict], mat_key: int) -> int:
    """读取雪原功能建筑（21 营舍 / 22 餐车 / 23 球场）当前等级（双路兼容 building_levels_by_mat 与 active_states 99102~4xx）。"""
    if not isinstance(state, dict) or not is_blizzard_chapter(state):
        return 0
    mk_i = int(mat_key)
    best_lv = 0
    b_lvs = state.get("building_levels_by_mat") or {}
    raw_lv = b_lvs.get(mk_i, b_lvs.get(str(mk_i), 0))
    try:
        best_lv = max(best_lv, int(raw_lv or 0))
    except (TypeError, ValueError):
        pass
    meta = BLIZZARD_MATERIAL_TO_BUILDING.get(mk_i)
    if meta and meta.get("state_prefix"):
        prefix = int(meta["state_prefix"])
        lo_sid = prefix * 100 + 1
        hi_sid = prefix * 100 + 25
        for sid in (state.get("active_states") or ()):
            try:
                sid_i = int(sid)
            except (TypeError, ValueError):
                continue
            if lo_sid <= sid_i <= hi_sid:
                best_lv = max(best_lv, sid_i - prefix * 100)
    return best_lv


def blizzard_has_building_lv(state: Optional[dict], mat_key: int, min_lv: int) -> bool:
    """判定雪原功能建筑（21 营舍 / 22 餐车 / 23 球场）当前是否已达到 min_lv 级（双路兼容 building_levels_by_mat 与 active_states 99102~4xx）。"""
    return get_blizzard_building_lv(state, mat_key) >= int(min_lv)


def blizzard_camp_lv3_fri_heal(
    state: Optional[dict],
    *,
    exp_r: Optional[int] = None,
    immediate_ups: Optional[list] = None,
) -> int:
    """
    雪原营舍 Lv.3 常驻被动（9910403→9406524→6001807）：
    每周五训后进周六前（ER ∈ {5,12,19,26,33,40}）自动固定回 +20 精力（Lv.4~10 不加码）。
    - 已解锁营舍 Lv.3 或传入的 immediate_ups 显示本回合直接把营舍升至 >=Lv.3 时返回 20，否则返回 0。
    - 老剧本 ch5 恒返 0。
    """
    if not isinstance(state, dict) or not is_blizzard_chapter(state):
        return 0
    er = infer_exp_round(state) if exp_r is None else int(exp_r)
    fri_rounds = BLIZZARD_BUILDING_LV3_PASSIVES[21]["trigger_rounds"]
    if er not in fri_rounds:
        return 0
    if blizzard_has_building_lv(state, 21, 3):
        return int(BLIZZARD_BUILDING_LV3_PASSIVES[21]["fri_night_ps_heal"])
    if immediate_ups:
        for mk_u, lv_u in immediate_ups:
            try:
                if int(mk_u) == 21 and int(lv_u) >= 3:
                    return int(BLIZZARD_BUILDING_LV3_PASSIVES[21]["fri_night_ps_heal"])
            except (TypeError, ValueError):
                continue
    return 0


def blizzard_next_building_cost(
    chapter_cfg_id: int,
    cur_lv: int,
    *,
    mat_key: Optional[int] = None,
    state: Optional[dict] = None,
) -> Optional[int]:
    """
    读取雪原建筑下一级消耗：
    - 优先读取实时 `state["building_max_levels"]` 对应 `build_id` 上限（支持未来 320 级强化把大师上限 12→15 平滑生效），
      缺失时回落默认上限（ch7=7 / ch6=12）；
    - 优先读取实时日志下发的 `state["building_consume_tbl"]`（高强化解锁减耗后按 `build_id -> {目标等级: 消耗}` 下发，
      如 Lv.6 38→30 / Lv.7 48→38 / Lv.8 58→46；兼容扁平 `{目标等级: 消耗}`）；未覆写等级或空表回落静态默认消耗表；
    - ch6 超过 9 级（含 12→15）按平滑递增外推防止越界返回 None。
    """
    cid = int(chapter_cfg_id or 7)
    mode = get_blizzard_mode(cid)
    if not mode:
        return None
    max_func_lv = 7 if cid == 7 else 12
    if isinstance(state, dict):
        mbl = state.get("building_max_levels") or {}
        if isinstance(mbl, dict) and mbl:
            raw_cap = None
            if mat_key is not None and int(mat_key) in BLIZZARD_MATERIAL_TO_BUILDING:
                bid_key = "ch6_build_id" if cid == 6 else "ch7_build_id"
                bid = int(BLIZZARD_MATERIAL_TO_BUILDING[int(mat_key)][bid_key])
                raw_cap = mbl.get(bid)
                if raw_cap is None:
                    raw_cap = mbl.get(int(mat_key))
            else:
                func_bids = (2, 3, 4) if cid == 6 else (5, 6, 7)
                caps = [int(mbl[b]) for b in func_bids if b in mbl and int(mbl[b] or 0) > 0]
                if caps:
                    raw_cap = max(caps)
            if raw_cap is not None:
                try:
                    cap_i = int(raw_cap)
                    if cap_i > 0:
                        max_func_lv = cap_i
                except (TypeError, ValueError):
                    pass
    if cur_lv >= max_func_lv:
        return None
    target_lv = int(cur_lv) + 1
    if isinstance(state, dict):
        ct = state.get("building_consume_tbl")
        if isinstance(ct, dict) and ct:
            live_cost: Optional[int] = None
            if any(isinstance(v, dict) for v in ct.values()):
                sub_tbl = None
                if mat_key is not None and int(mat_key) in BLIZZARD_MATERIAL_TO_BUILDING:
                    bid_key = "ch6_build_id" if cid == 6 else "ch7_build_id"
                    bid = int(BLIZZARD_MATERIAL_TO_BUILDING[int(mat_key)][bid_key])
                    sub_tbl = ct.get(bid)
                    if sub_tbl is None:
                        sub_tbl = ct.get(str(bid))
                else:
                    func_bids = (2, 3, 4) if cid == 6 else (5, 6, 7)
                    cand_costs: list[int] = []
                    for fb in func_bids:
                        st_b = ct.get(fb) if fb in ct else ct.get(str(fb))
                        if isinstance(st_b, dict):
                            cv = st_b.get(target_lv) if target_lv in st_b else st_b.get(str(target_lv))
                            if cv is not None and int(cv or 0) > 0:
                                cand_costs.append(int(cv))
                    if cand_costs:
                        live_cost = min(cand_costs)
                if isinstance(sub_tbl, dict):
                    cv = sub_tbl.get(target_lv) if target_lv in sub_tbl else sub_tbl.get(str(target_lv))
                    if cv is not None and int(cv or 0) > 0:
                        live_cost = int(cv)
            else:
                cv = ct.get(target_lv) if target_lv in ct else ct.get(str(target_lv))
                if cv is not None and int(cv or 0) > 0:
                    live_cost = int(cv)
            if live_cost is not None and live_cost > 0:
                return live_cost
    cost = get_blizzard_building_cost(cid, cur_lv)
    if cost is not None:
        return int(cost)
    if cid == 6 and cur_lv >= 9:
        # 源自 01_01___19_37_00___log.txt:L8596 140 级降耗Ⅰ实表反推无降耗曲线：85/95/105/115/125/135
        return 85 + (cur_lv - 9) * 10
    if cid == 7 and cur_lv >= 7:
        return 40 + (cur_lv - 6) * 8
    return None


def blizzard_upgrade_heat_deg(target_lv: int) -> int:
    """雪原单栋建筑升至 target_lv 时的逐级升温（°C）唯一真源：
    - Lv.3 / 6 / 9 / 12（3 的倍数）：+5°C；
    - Lv.8 / 10 / 11 / 13 / 14...（>=8 且非 3 的倍数）：+3°C；
    - 其余（Lv.1 / 2 / 4 / 5 / 7）：+4°C。
    """
    lv = int(target_lv or 0)
    if lv <= 0:
        return 0
    if lv % 3 == 0:
        return 5
    if lv >= 8:
        return 3
    return 4


def cmd_has_companion_npc(cmd: Optional[dict], state: Optional[dict]) -> bool:
    """判定训练按钮上是否存在可触发队友合训/拉人/表情 Bingo 的同伴 NPC（老剧本为经理，雪原为小灯）。"""
    if not isinstance(cmd, dict):
        return False
    if is_blizzard_chapter(state):
        return bool(cmd.get("has_xiaodeng", False))
    return bool(cmd.get("is_manager", False))


def blizzard_binom_at_least(n: int, k_req: int, p: float) -> float:
    """精确计算 n 次独立尝试（单次命中率 p）中至少命中 k_req 次的尾概率。"""
    if k_req <= 0:
        return 1.0
    if n <= 0 or k_req > n:
        return 0.0
    if p <= 0.0:
        return 0.0
    if p >= 1.0:
        return 1.0
    q = 1.0 - p
    total = 0.0
    for k in range(k_req, n + 1):
        total += math.comb(n, k) * (p ** k) * (q ** (n - k))
    return 0.0 if total < 1e-6 else min(1.0, max(0.0, total))


def blizzard_material_reach_prob(
    k_turns: int,
    gap_mat: int,
    *,
    avg_gain: float = 18.0,
    base_p: float = 0.45,
) -> float:
    """
    估计在剩余 k_turns 个平日训练回合内，自然凑齐 gap_mat 建筑材料的连续光滑概率（Compound Binomial-Normal）：
    - 6 项训练固定 2 项产该建材，适度倾向下单回合命中概率约 base_p=0.45、单刀均值 avg_gain（波动 sigma≈0.20*avg_gain）；
    - 小缺口 (gap_mat <= avg_gain) 容易被单次顺手训练或休息补平，给予温和的有效命中率抬升；
    - 全定义域 gap_mat > 0 严格连续单调递减，根治 ceil(gap/avg_gain) 在 2×/3×avg_gain 整数边界触发 30% 垂直跳变导致 2 材溢出被吹成 90+ EV 的断崖失真。
    """
    if gap_mat <= 0:
        return 1.0
    if k_turns <= 0:
        return 0.0
    avg_f = max(1.0, float(avg_gain))
    gap_f = float(gap_mat)
    p_hit = min(0.65, base_p + 0.10 * max(0.0, 1.0 - gap_f / avg_f))
    sigma_hit = max(1.5, 0.10 * avg_f)
    q_hit = 1.0 - p_hit
    total = 0.0
    for m in range(1, k_turns + 1):
        pm = math.comb(k_turns, m) * (p_hit ** m) * (q_hit ** (k_turns - m))
        if pm <= 1e-12:
            continue
        z = (gap_f - float(m) * avg_f) / (math.sqrt(2.0 * float(m)) * sigma_hit)
        total += pm * (0.5 * math.erfc(z))
    return 0.0 if total < 1e-6 else min(1.0, max(0.0, total))


def get_active_nightly_ps_regen(state: Optional[dict]) -> tuple[int, int]:
    """返回当前生效的每晚持续自动回体 `(daily_ps, max_rem_rounds)`；无持续回体状态时返回 `(0, 0)`。"""
    if not isinstance(state, dict):
        return 0, 0
    active_states = state.get("active_states") or ()
    if not active_states:
        return 0, 0
    state_rounds = state.get("state_rounds") or {}
    total_daily = 0
    max_rem = 0
    for sid, daily in NIGHTLY_PS_REGEN_STATE_MAP.items():
        if sid in active_states:
            rem_r = int(state_rounds.get(sid, 1) if sid in state_rounds else 1)
            if rem_r > 0:
                total_daily += daily
                if rem_r > max_rem:
                    max_rem = rem_r
    return total_daily, max_rem


def calc_real_stat_gain(cur_v: int, max_v: int, raw_gain: float, apply_1200_discount: bool = True) -> int:
    """
    计算游戏内当场面板真实的单次属性增加量：
    1. 属性上限硬截断 (property_max_tbl)：已达或超过 max_v 的部分直接归零（+0）；
    2. 全局 1200 属性折半线 (2026-12-02 64/64 实机日志实锤)：
       平时训练（含彩圈乘区）与所有 sub_type=20 固定属性获取（商店道具/街机/扭蛋/事件/老虎机/驻留队友）
       统一在当前属性 <1200 区间享受 100% 面板入账，跨过或处于 >=1200 区间向下取整折半 (// 2)。
    """
    if not isinstance(raw_gain, (int, float)) or not math.isfinite(raw_gain) or raw_gain <= 0 or cur_v >= max_v:
        return 0
    raw_i = int(round(raw_gain))
    if apply_1200_discount:
        below_1200 = max(0, min(raw_i, 1200 - cur_v))
        above_1200 = max(0, raw_i - below_1200)
        eff = below_1200 + (above_1200 // 2)
    else:
        eff = raw_i
    return min(eff, max(0, max_v - cur_v))


def calc_raw_cap_headroom(cur_v: int, max_v: int) -> int:
    """
    计算从当前面板值 cur_v 填满上限 max_v 最多可吸收的「折半前原始属性点」容量：
    - max_v <= 1200：全程不折半，容量 = max_v - cur_v；
    - cur_v >= 1200：每 2 点原始属性才占 1 点上限空间，容量 = (max_v - cur_v) * 2；
    - 跨 1200 区间：1200 以下按 1:1，1200 以上按 2:1。
    """
    if cur_v >= max_v:
        return 0
    if max_v <= 1200:
        return max_v - cur_v
    if cur_v >= 1200:
        return (max_v - cur_v) * 2
    return (1200 - cur_v) + (max_v - 1200) * 2


def softplus(x: float) -> float:
    """数值稳定的 softplus(x) = log(1 + exp(x))。"""
    if x > 30.0:
        return x
    if x < -30.0:
        return math.exp(x)
    return math.log1p(math.exp(x))


def estimate_stat_raw_flow(rem_trains: int) -> tuple[float, float]:
    """
    估算 <1200 条件维度在剩余 rem_trains 训内的折半前原始流入均值 mu 与离散度 sigma：
    2026-12-03 基于 51 局 >=9500 (N=6707) + 79 局 >=9000 + 全 116 局交叉拟合：
    - mu = 52.0 * rem - 15.0, sigma = 7.0 * rem + 25.0
    - >=9500 ECE: 0.0555 -> 0.0043 (降 13 倍)，典型补短区预测 0.183 vs 实测 0.180。
    """
    rem = max(0.0, float(rem_trains))
    mu = 52.0 * rem - 15.0
    sigma = 7.0 * rem + 25.0
    return mu, sigma


def estimate_cap_raw_flow(rem_trains: int) -> tuple[float, float]:
    """估算属性上限触顶评估用的全 6 维无条件原始流入均值与离散度（51 局高分归档 52~65/rem 中点 58/rem）。"""
    rem = max(0.0, float(rem_trains))
    return 58.0 * rem, 8.0 * rem + 30.0


def estimate_under_1200_final_prob(
    cur_v: int,
    max_v: int,
    rem_trains: int,
    raw_gain: float = 0.0,
) -> float:
    """
    基于全局 1200 折半与「终局路径无关定理」（51 局 >=9500 归档实测拟合）：
    估算本次 raw_gain 原始属性加点中，在毕业结算时仍停留在 <1200（真实保留 1.0x 终局 Rank = 2.0 EV/原始点
    而非 0.5x 终局 Rank = 1.0 EV/原始点）的等效概率 p_under：
    - cur_v >= 1200：已过线，终局必 >=1200 → 0.0；
    - max_v <= 1200：上限不超 1200，绝不会折半 → 1.0；
    - raw_gain > 0 时采用闭式解析积分按 1200 线严格分段：
      eff_g = min(raw_gain, 1200 - cur_v)
      p = sigma * (softplus((gap - mu)/sigma) - softplus((gap - eff_g - mu)/sigma)) / raw_gain
      与 rem_trains <= 0 连续收敛且满足严格可加性；
    - rem_trains <= 0（R48 毕业前最后清仓）：严格返回 eff_g / raw_gain（raw_gain<=0 时返回 1.0）。
    """
    if cur_v >= 1200:
        return 0.0
    if max_v <= 1200:
        return 1.0
    gap = float(1200 - cur_v)
    gain_f = max(0.0, float(raw_gain))
    if rem_trains <= 0:
        if gain_f <= 0.0:
            return 1.0
        eff_g = min(gain_f, gap)
        return max(0.0, min(1.0, eff_g / gain_f))
    mu, sigma = estimate_stat_raw_flow(rem_trains)
    if gain_f > 1e-6:
        eff_g = min(gain_f, gap)
        if eff_g <= 0.0:
            return 0.0
        z_hi = (gap - mu) / sigma
        z_lo = (gap - eff_g - mu) / sigma
        p_avg = sigma * (softplus(z_hi) - softplus(z_lo)) / gain_f
        return max(0.0, min(1.0, p_avg))
    z = max(-12.0, min(12.0, (gap - mu) / sigma))
    return 1.0 / (1.0 + math.exp(-z))


def calc_1200_marginal_weight(
    st_id: int,
    props: dict,
    prop_max: dict,
    rem_trains: int,
    raw_gain: float = 0.0,
) -> float:
    """
    返回绝对标尺下的终局 1200 边际权重 w_1200 = 1.0 + P(终局<1200)（锚定 1 EV = 0.5 终局 Rank）：
    - 取消旧版 / mean_m 归一化，防止有维度终局不过 1200 时把已过线维压成 0.75x、相对买药/留金/经理打折；
    - 已过 1200 维（及高概率必破 1200 维）恒锚定 1.000；
    - 真过不了 1200 的收官短板维与 R48 清仓 <1200 段自动升至最高 2.000；
    - 对 rem_trains > 0 的大额跨 1200 增益，通过 estimate_under_1200_final_prob 按 <1200 / >=1200 严格分段计价。
    """
    cur_v = int(props.get(st_id, 200))
    max_v = int(prop_max.get(st_id, 1600))
    return 1.0 + estimate_under_1200_final_prob(cur_v, max_v, rem_trains, raw_gain=raw_gain)


def calc_train_cap_proximity_mult(
    cur_v: int,
    max_v: int,
    cap_decay_start: float,
    rem_trains: int,
) -> float:
    """
    训练端与固定属性端共享的近顶衰减系数：
    - 在 [cap_decay_start, 1.0] 区间内从 1.00 C0 连续线性平滑衰减至 0.55，消除 0.92 处的 -30% 垂直断崖；
    - 严格仅按训前 cur_v / max_v 单调非增，保证对任意固定状态 raw_gain 单调性严格成立；
    - 已触顶归 0；末训 (rem_trains <= 0) 无未来溢出风险，不衰减 (1.0)。
    """
    if cur_v >= max_v:
        return 0.0
    if rem_trains <= 0:
        return 1.0
    ratio = cur_v / max(1, max_v)
    if ratio <= cap_decay_start:
        return 1.0
    span = max(0.01, 1.0 - cap_decay_start)
    t = min(1.0, max(0.0, (ratio - cap_decay_start) / span))
    return round(1.0 - 0.45 * t, 4)


def calc_stat_gain_ev(
    st_id: int,
    raw_gain: float,
    props: dict,
    prop_max: dict,
    strategy: dict = None,
    round_num: int = 20,
    apply_1200_discount: bool = True,
    rem_trains: int = 10,
) -> tuple[float, int]:
    """
    统一将原始固定属性加点 raw_gain（扭蛋/街机小游戏/商店属性道具/剧情固定加点）转化为
    (绝对标尺终局等效属性当量 EV, 当场面板真实入账属性点 real_gain)：
    - 1 EV 锚定 0.5 终局 Rank（>=1200 的 1 点原始属性）；
    - real_gain 严格反映点下去这一瞬间面板实际增加的点数（含 >=1200 折半与上限截断，供界面提示与属性递推）；
    - apply_1200_discount=True：先按 calc_raw_cap_headroom() 截断超出上限 max_v 的溢出原始点，
      再乘绝对标尺权重 calc_1200_marginal_weight()（已过线 1.0x，真过不了 1200 最高 2.0x，跨线精确分段）；
    - apply_1200_discount=False（如 1152 老板的赠礼+ 真正免折半）：<1200 面板段与普通加点同尺，
      >=1200 面板段免折半直接享 2.0 EV/面板点（绝对标尺，无 /mean_m 扭曲）；
    - 清理旧时代 ratio<0.45 补短 1.08 叠乘，仅保留 rem_trains > 0 的近顶防溢出衰减。
    """
    cur_v = int(props.get(st_id, 200))
    max_v = int(prop_max.get(st_id, 1600))
    real_gain = calc_real_stat_gain(cur_v, max_v, raw_gain, apply_1200_discount=apply_1200_discount)
    if real_gain <= 0:
        return 0.0, 0
    if rem_trains <= 0:
        # R48 毕业清仓（无后续缓冲可凑整）：无论是否跨 1200 或免折半，每 1 点真实面板入账
        # 严格等于 1.0 终局 Rank = 2.0 EV，消除 >=1200 奇数 raw_gain 被 //2 吞掉 1 点仍虚增 +1.0 EV 的失真
        raw_scaled_ev = 2.0 * float(real_gain)
    elif apply_1200_discount:
        eff_raw = min(float(raw_gain), float(calc_raw_cap_headroom(cur_v, max_v)))
        if eff_raw <= 0.0:
            return 0.0, 0
        w_1200 = calc_1200_marginal_weight(st_id, props, prop_max, rem_trains, raw_gain=eff_raw)
        raw_scaled_ev = eff_raw * w_1200
    else:
        below_panel = max(0, min(real_gain, max(0, 1200 - cur_v)))
        above_panel = max(0, real_gain - below_panel)
        below_ev = 0.0
        if below_panel > 0:
            p_u_below = estimate_under_1200_final_prob(cur_v, max_v, rem_trains, raw_gain=float(below_panel))
            below_ev = float(below_panel) * (1.0 + p_u_below)
        raw_scaled_ev = below_ev + float(above_panel) * 2.0

    focus_st, focus_bonus = get_active_focus(strategy)
    is_focus_stat = bool(focus_st and int(st_id) == focus_st)
    strat_stat_w = ((strategy or {}).get("weights") or {}).get("stat_base_value") or {}
    bw = float(strat_stat_w.get(str(int(st_id)), FIXED_STAT_BASE_W.get(int(st_id), 1.0)))
    if is_focus_stat:
        bw = bw * focus_bonus
    if rem_trains <= 0:
        return round(raw_scaled_ev * bw, 1), real_gain

    # 统一复用训前 cur_v 驱动的 C0 连续近顶衰减，保证对固定状态 raw_gain 严格单调非减且无 0.92 断崖
    decay_thresh = 0.94 if is_focus_stat else 0.92
    prox_mult = calc_train_cap_proximity_mult(cur_v, max_v, decay_thresh, rem_trains)
    return round(raw_scaled_ev * bw * prox_mult, 1), real_gain


def has_doumeki_in_lineup(state: dict) -> bool:
    """判定 5 人阵容中是否包含百目鬼 剑 (1013，解锁每周六『周末加训』weekend_train=true)。"""
    if state.get("weekend_train"):
        return True
    if state.get("main_char_id") == 1013:
        return True
    return 1013 in (state.get("teammate_char_ids") or [])


def has_doumeki_star2(state: dict) -> bool:
    """判定 5 人阵容中是否包含 2 星及以上百目鬼 剑 (1013，心结 10132 解锁周六/周日任选一天加训)。"""
    if not has_doumeki_in_lineup(state):
        return False
    char_talents = state.get("char_talents") or {}
    tmap = char_talents.get(1013) or char_talents.get("1013") or {}
    return tmap.get(10132, 0) > 0 or tmap.get("10132", 0) > 0


def has_nogami_in_lineup(state: Optional[dict]) -> bool:
    """判定当前 5 人育成阵容是否包含 1037 野上 泷（主控或陪练）。"""
    if not isinstance(state, dict):
        return False
    try:
        if int(state.get("main_char_id") or 0) == 1037:
            return True
    except (TypeError, ValueError):
        pass
    for cid in (state.get("teammate_char_ids") or ()):
        try:
            if int(cid) == 1037:
                return True
        except (TypeError, ValueError):
            continue
    return False


def get_weekday_supply_vps_scale(strategy: Optional[dict]) -> Optional[float]:
    """
    平日补给/买药/剧情事件回体势能标定：
    - 非训练流（或社区自定义权重）压低 stamina_potential_scale_weekday（vps_wd < vps_wk）
      以抑制低合训期盲目休息时，买药与剧情事件回体回退到更稳健的 vps_wk 标尺，避免连坐误杀补给；
    - training_flow（1.0/1.0）及未压低平日势能的策略恒返 None（零漂移）。
    """
    w = (strategy or {}).get("weights") or {}
    vps_wd = float(w.get("stamina_potential_scale_weekday", 1.0))
    vps_wk = float(w.get("stamina_potential_scale_weekend", 1.0))
    return max(0.0, vps_wk) if vps_wd < vps_wk else None


def calc_train_fail_penalty(score: float, fail_rate: int, *, high_risk_quad: float = 450.0) -> float:
    """
    内域 (score > 0, 0 < fail_rate < 100) C1 连续平滑失败率惩罚：
    pen = p_fail * ((1 - eps) * max(0.0, score) + C_fail(fail_rate))，eps = 1e-3。
    - 彻底消除 15%→16%、26%→27% 与 34%→35% 垂直断崖（p=0.25 拐点 C1 连续）；
    - 对 score >= 0 在含 fail_rate=100% 的全闭区间 [0, 100] 上均保持严格线性单调递增（导数 >= 1e-3 > 0），
      确保极端 100% 失败下更高毛收益选项在 0.1 EV 展示精度上仍可区分排序；
    - 高危 (>=35%~100%) 通过二次风险厌恶项平滑拉低至远逊安全选项/垫底（默认 450.0 保 ch5 零漂移，雪原可传入更高权重）。
    """
    sc_val = float(score or 0.0)
    if not math.isfinite(sc_val):
        sc_val = 0.0
    fr_raw = float(fail_rate or 0.0)
    if not math.isfinite(fr_raw):
        fr_raw = 0.0
    fr = max(0.0, min(100.0, fr_raw))
    if fr <= 0.0:
        return 0.0
    p_fail = fr / 100.0
    excess = max(0.0, p_fail - 0.25)
    c_fail = 55.0 + 180.0 * p_fail + float(high_risk_quad) * (excess ** 2)
    return p_fail * (0.999 * max(0.0, sc_val) + c_fail)


def get_days_until_shop_refresh(state: dict) -> int:
    """
    返回含当前回合在内、距离下次商店刷新前的剩余行动回合数（最小为 1，即今天就是刷店前夜）：
    - W1 store_id=8 贯穿 R01~R09 → R10 首刷；
    - W2~W6 在周一 R15/R22/R29/R36/R43 刷新；
    - 雪原普通 ch7 (43R)：R43 终店即最后 1 回合；
    - ch5/ch6 (49R)：R43~44 → R45 刷新终店，R45~48 持续至毕业。
    """
    exp_r = infer_exp_round(state)
    if exp_r <= 0:
        if int(state.get("round_type", 1) or 1) == 2 and int(state.get("weekend_day", 1) or 1) == 2:
            return 1
        return 3
    if exp_r <= 9:
        return max(1, 10 - exp_r)
    if exp_r <= 42:
        next_rf = ((exp_r - 1) // 7 + 1) * 7 + 1
        return max(1, next_rf - exp_r)
    is_bliz = is_blizzard_chapter(state)
    cid = int(state.get("chapter_cfg_id", 5) or 5) if is_bliz else 5
    if is_bliz and cid == 7:
        return max(1, 44 - exp_r)
    if exp_r in (43, 44):
        return max(1, 45 - exp_r)
    return max(1, 49 - exp_r)


def estimate_shop_window_stamina_room(state: dict, rem_rounds: int) -> int:
    """
    估算从明天至下次刷店前夜（共 rem_rounds - 1 个后续行动日）自然耗体腾出的防溢顶槽位：
    - rem_rounds <= 1（今天即刷店前夜/买单末日）：返回 0（免费药必须今天消化，直接与事件争夺同一体槽）；
    - 其余跨天窗口：按平日 ~20 体/天（海滩/温泉高耗期 25 体/天）、周末 ~18 体/天累计腾槽，跳过无耗体比赛日。
    """
    rem_r = int(rem_rounds or 1)
    if rem_r <= 1:
        return 0
    exp_r = infer_exp_round(state)
    if exp_r <= 0:
        return (rem_r - 1) * 18
    is_bliz = is_blizzard_chapter(state)
    cid = int(state.get("chapter_cfg_id", 5) or 5) if is_bliz else 5
    has_dm = has_doumeki_in_lineup(state)
    room = 0
    for r in range(exp_r + 1, exp_r + rem_r):
        if is_bliz and cid == 7:
            if r >= 43:
                continue
            if r == 41 and not has_dm:
                continue
            if r == 42:
                continue
        else:
            if r >= 49 or r in (45, 47):
                continue
            if r == 48 and not has_dm:
                continue
        if r % 7 in (6, 0):
            room += 18
        elif (22 <= r <= 25) if is_bliz else (22 <= r <= 26):
            room += 25
        else:
            room += 20
    return room


def eval_bank_extended_stamina_potential(x_val: int, curve: dict, gap_room: int) -> float:
    """
    在同源凹势曲线上按跨日腾槽空间 `gap_room` 延展虚拟容量 `cap_eff = cap + gap_room`：
    - 保持 [0, b_last] 原分段斜率严格不变；
    - [b_last, cap_eff - tail_w] 以跨日活期蓄水斜率 s_bank 衔接（s_near_cap <= s_bank <= s_healthy，
      若原尾段 s_near_cap == 0 [决赛周封顶] 则 s_bank 严格为 0）；
    - [cap_eff - tail_w, cap_eff] 保持原防溢尾段斜率 s_near_cap，超出 cap_eff 严格归 0；
    全定义域严格单调非减且满足离散凹性 Δ²V <= 0。
    """
    cap = int(curve["cap"])
    use_five = bool(curve["use_five_seg"])
    b1, b2, b3, b4 = int(curve["b1"]), int(curve["b2"]), int(curve["b3"]), int(curve["b4"])
    s1, s2, s3, s4, s5 = (
        float(curve["s1"]),
        float(curve["s2"]),
        float(curve["s3"]),
        float(curve["s4"]),
        float(curve["s5"]),
    )
    cap_eff = cap + max(0, int(gap_room))
    x = max(0, min(cap_eff, int(x_val)))
    if gap_room <= 0:
        v = min(x, b1) * s1
        if x > b1:
            v += (min(x, b2) - b1) * s2
        if x > b2:
            v += (min(x, b3) - b2) * s3
        if use_five:
            if x > b3:
                v += (min(x, b4) - b3) * s4
            if x > b4:
                v += (x - b4) * s5
        elif x > b3:
            v += (x - b3) * s4
        return round(v, 2)

    b_last = b4 if use_five else b3
    s_healthy = s4 if use_five else s3
    s_near_cap = s5 if use_five else s4
    tail_w = max(0, cap - b_last)
    b_tail_start = max(b_last, cap_eff - tail_w)
    s_bank = 0.0 if s_near_cap <= 0.0 else round(min(s_healthy, max(s_near_cap, s_healthy * 0.65)), 2)

    v = min(x, b1) * s1
    if x > b1:
        v += (min(x, b2) - b1) * s2
    if x > b2:
        v += (min(x, b3) - b2) * s3
    if use_five and x > b3:
        v += (min(x, b4) - b3) * s4
    if x > b_last:
        v += (min(x, b_tail_start) - b_last) * s_bank
    if x > b_tail_start:
        v += (x - b_tail_start) * s_near_cap
    return round(v, 2)


def get_whistle_step(state: dict) -> tuple[int, str]:
    """
    根据本局携带的器材卡 (11004 支援口哨) 的星级 (awake_level)、突破等级 (break_level) 与实时熟练度 (trammel)，
    返回【哨子与经理同框时】的充能档位标识 (1=无哨+1, 2=固定+2, 3=满熟4破50%概率+3/50%概率+2，期望+2.5) 及 HUD 状态标签。
    雪原剧本 (chapter_cfg_id in (6, 7)) 停用旧支援口哨经理充能，改为返回 (0, 薪火之灯状态或空串)。
    """
    if is_blizzard_chapter(state):
        lamp = get_blizzard_lamp_info(state)
        if not lamp["has_lamp"]:
            return 0, ""
        l_star = int(lamp["awake_level"])
        l_tram = int(lamp["trammel"])
        star_s = f"{l_star}★" if l_star > 0 else ""
        if l_tram >= 100:
            return 0, f"🏮{star_s}满熟薪火之灯(100/100)"
        return 0, f"🏮{star_s}薪火之灯 熟{l_tram}/100"

    sup_trammel = state.get("supactor_trammel", {})
    card_to_cfg = state.get("supactor_card_to_cfg", {})
    card_trammel = state.get("supactor_card_trammel", {})
    w_effects = state.get("whistle_effects", set())

    has_whistle = (11004 in sup_trammel) or (11004 in card_to_cfg.values()) or bool(w_effects)
    if not has_whistle:
        return 1, "无哨子(经理+1/次)"

    w_tram = int(sup_trammel.get(11004, 0))
    for cid, cfg_id in card_to_cfg.items():
        if cfg_id == 11004:
            w_tram = max(w_tram, int(card_trammel.get(cid, 0)))
    if state.get("fired_71", False):
        w_tram = 100
    elif state.get("fired_70", False):
        w_tram = max(w_tram, 70)

    w_star = int(state.get("whistle_awake_level", 3))
    w_break = int(state.get("whistle_break_level", 4))
    has_triple_effect = (11004154 in w_effects) or (w_break >= 4)

    if w_tram >= 100 and has_triple_effect:
        return 3, f"🎺{w_star}星满熟哨(同框+2~3/次)"
    if w_tram >= 100:
        return 2, f"🎺{w_star}星满熟哨(同框+2/次)"
    return 2, f"🎺{w_star}星哨·熟{w_tram}/100(同框+2/次)"


def format_hud_props_bar(state: dict) -> str:
    """
    生成 HUD 紧凑染色六维仪表盘：
    - ≥上限: 红色⚠️满顶 | ≥92%上限: 橙色!近顶 | ≥1200折半区: 青色½ | 中后期短板: 黄色📉 | 主属性甜区: 翠绿粗体
    - 尾部同步展示当前六维总和 ∑ 与实时面板评价分 ⭐
    """
    props = state.get("props", {})
    prop_max = state.get("prop_max", {})
    rec_set = set(get_char_rec_stats(state))
    r_num = int(state.get("round", 1) or 1)
    min_val = min((int(props.get(k, 200)) for k in range(101, 107)), default=200)
    parts = []
    total_sum = 0
    for k in range(101, 107):
        v = int(props.get(k, 200))
        cap = int(prop_max.get(k, 1600))
        total_sum += v
        sn = SHORT_STAT_NAMES.get(k, str(k))
        ratio = v / max(1, cap)
        if v >= cap:
            parts.append(f"<span foreground='#f87171' weight='bold'>{sn}{v}/{cap}⚠️</span>")
        elif ratio >= 0.92:
            parts.append(f"<span foreground='#fb923c'>{sn}<b>{v}</b>/{cap}!</span>")
        elif v >= 1200:
            parts.append(f"<span foreground='#38bdf8'>{sn}<b>{v}</b>/{cap}½</span>")
        elif r_num >= 12 and v == min_val and v < 850:
            parts.append(f"<span foreground='#facc15'>{sn}<b>{v}</b>/{cap}📉</span>")
        elif k in rec_set:
            parts.append(f"<span foreground='#a7f3d0'><b>{sn}{v}</b>/{cap}</span>")
        else:
            parts.append(f"<b>{sn}</b>{v}/{cap}")
    rank_v = int(state.get("rank", 0) or 0)
    tail = f" <span foreground='#fbbf24'>∑<b>{total_sum}</b></span>"
    if rank_v > 0:
        if rank_v >= 12250:
            r_col = "#f43f5e"  # ★A 及以上
        elif rank_v >= 10750:
            r_col = "#c084fc"  # SSS / SSS+
        elif rank_v >= 9000:
            r_col = "#34d399"  # SS / SS+
        else:
            r_col = "#fde047"
        tail += f" <span foreground='{r_col}'>⭐<b>{rank_v}</b></span>"
    return " ".join(parts) + tail


def get_remaining_trains(state: dict) -> int:
    """根据当前真实日程回合 experience_round 精确返回本局剩余的期望训练总次数（区分 ch5 / 雪原 ch7 43R / 雪原 ch6 49R）。"""
    exp_r = infer_exp_round(state)
    if is_blizzard_chapter(state):
        wd_rounds = blizzard_weekday_rounds_for_state(state)
        sat_rounds = blizzard_sat_rounds_for_state(state)
        is_wk = int(state.get("round_type", 1) or 1) == 2
        if is_wk:
            base_rem = sum(1 for r in wd_rounds if r > exp_r)
        else:
            base_rem = sum(1 for r in wd_rounds if r >= exp_r)
        if has_doumeki_in_lineup(state):
            cur_is_wk_train = (
                (exp_r in sat_rounds)
                and (
                    bool(state.get("weekend_train"))
                    or (is_wk and int(state.get("weekend_day", 1) or 1) == 1)
                )
            ) or (
                (exp_r in tuple(s + 1 for s in sat_rounds))
                and bool(state.get("weekend_train"))
            )
            future_sats = sum(1 for sr in sat_rounds if sr > exp_r)
            final_wd = wd_rounds[-1]
            sat_equiv = (1 if cur_is_wk_train else 0) + (
                1 if (exp_r >= final_wd and future_sats >= 1) else int(future_sats * 0.75 + 0.5)
            )
            return base_rem + sat_equiv
        return base_rem

    if exp_r <= 5:
        base_rem = 28 - (exp_r - 1)
    elif exp_r <= 7:
        base_rem = 23
    elif exp_r <= 12:
        base_rem = 23 - max(0, exp_r - 9)
    elif exp_r <= 14:
        base_rem = 19
    elif exp_r <= 19:
        base_rem = 19 - max(0, exp_r - 16)
    elif exp_r <= 21:
        base_rem = 15
    elif exp_r <= 26:
        base_rem = 15 - max(0, exp_r - 22)
    elif exp_r <= 28:
        base_rem = 10
    elif exp_r <= 33:
        base_rem = 10 - max(0, exp_r - 30)
    elif exp_r <= 35:
        base_rem = 6
    elif exp_r <= 40:
        base_rem = 6 - max(0, exp_r - 37)
    elif exp_r <= 42:
        base_rem = 2
    elif exp_r <= 44:
        base_rem = 2
    elif exp_r <= 46:
        base_rem = 1
    else:
        base_rem = 0

    if has_doumeki_in_lineup(state):
        cur_is_wk_train = (
            (exp_r in (6, 13, 20, 27, 34, 41, 48))
            and (
                bool(state.get("weekend_train"))
                or (state.get("round_type") == 2 and state.get("weekend_day", 1) == 1)
            )
        ) or (
            (exp_r in (7, 14, 21, 28, 35, 42))
            and bool(state.get("weekend_train"))
        )
        future_sats = sum(1 for sr in (6, 13, 20, 27, 34, 41, 48) if sr > exp_r)
        sat_equiv = (1 if cur_is_wk_train else 0) + (
            1 if (exp_r >= 46 and future_sats >= 1) else int(future_sats * 0.75 + 0.5)
        )
        return base_rem + sat_equiv
    return base_rem


def format_hud_turn_header(state: dict) -> str:
    """生成极简平日训练顶栏：只保留训练进度与真实星期/赛程阶段，剔除游戏画面已有的体力/金币/经理/哨子星级。"""
    t_no = max(1, int(state.get("round", 1)))
    exp_r = infer_exp_round(state)
    has_dm = has_doumeki_in_lineup(state)
    if is_blizzard_chapter(state):
        cid = int(state.get("chapter_cfg_id", 7) or 7)
        witch_on = bool(state.get("witch_burst")) or (9903300 in (state.get("active_states") or set()))
        cur_temp = get_blizzard_temperature(state)
        temp_s = f" · {cur_temp}°C"
        if cid == 7:
            if exp_r >= 43:
                phase_str = "普通终战日(R43)"
                phase_col = "#B45309"
            elif exp_r >= 40:
                phase_str = "第6周·末训(R43终战)"
                phase_col = "#B45309"
            else:
                week_no = (max(1, exp_r) - 1) // 7 + 1
                day_idx = min(4, max(0, (max(1, exp_r) - 1) % 7))
                wk_lbl = "温泉" if week_no == 4 else f"第{week_no}周"
                day_lbl = ("周一", "周二", "周三", "周四", "周五")[day_idx]
                phase_str = f"{wk_lbl}·{day_lbl}{temp_s}"
                phase_col = "#B45309" if day_idx == 4 else "#435370"
            turn_badge = f"第{t_no:02d}训" if has_dm else f"第{t_no:02d}/28训"
        else:
            if exp_r >= 48:
                phase_str = "大师最终周末"
                phase_col = "#B45309"
            elif exp_r >= 46:
                phase_str = "大师决赛周五"
                phase_col = "#B45309"
            elif exp_r >= 43:
                phase_str = f"大师决赛周{temp_s}"
                phase_col = "#B45309"
            else:
                week_no = (max(1, exp_r) - 1) // 7 + 1
                day_idx = min(4, max(0, (max(1, exp_r) - 1) % 7))
                if week_no == 4:
                    wk_lbl = "温泉"
                elif week_no == 6 and witch_on:
                    wk_lbl = "雪灯祭"
                else:
                    wk_lbl = f"第{week_no}周"
                day_lbl = ("周一", "周二", "周三", "周四", "周五")[day_idx]
                phase_str = f"{wk_lbl}·{day_lbl}{temp_s}"
                phase_col = "#B45309" if (witch_on or day_idx == 4) else "#435370"
            turn_badge = f"第{t_no:02d}训" if has_dm else f"第{t_no:02d}/30训"
        return (
            f"<span weight='bold' foreground='#E03A12'>★ {turn_badge}</span>  "
            f"<span size='small' foreground='{phase_col}'>{phase_str}</span>"
        )
    if has_dm:
        if exp_r >= 48:
            phase_str = "最终周末·加训"
            phase_col = "#B45309"
        elif exp_r >= 46:
            phase_str = "决赛周五(周六可加训)"
            phase_col = "#B45309"
        elif exp_r >= 43:
            phase_str = "决赛周·倒数2平训"
            phase_col = "#B45309"
        else:
            week_no = (exp_r - 1) // 7 + 1
            day_idx = min(4, max(0, (exp_r - 1) % 7))
            wk_lbl = "海滩" if week_no == 4 else f"第{week_no}周"
            day_lbl = ("周一", "周二", "周三", "周四", "周五")[day_idx]
            if day_idx == 4:
                phase_str = f"{wk_lbl}·{day_lbl}(明日可加训)"
                phase_col = "#B45309"
            else:
                phase_str = f"{wk_lbl}·{day_lbl}"
                phase_col = "#435370"
        turn_badge = f"第{t_no:02d}训"
    else:
        if exp_r >= 46 or t_no >= 28:
            phase_str = "最终训"
            phase_col = "#B45309"
        elif exp_r >= 43 or t_no == 27:
            phase_str = "决赛周·倒数2训"
            phase_col = "#B45309"
        else:
            week_no = (exp_r - 1) // 7 + 1
            day_idx = min(4, max(0, (exp_r - 1) % 7))
            wk_lbl = "海滩" if week_no == 4 else f"第{week_no}周"
            day_lbl = ("周一", "周二", "周三", "周四", "周五")[day_idx]
            if day_idx == 4:
                phase_str = f"{wk_lbl}·{day_lbl}(末训)"
                phase_col = "#B45309"
            else:
                phase_str = f"{wk_lbl}·{day_lbl}"
                phase_col = "#435370"
        turn_badge = f"第{t_no:02d}/28训"
    return (
        f"<span weight='bold' foreground='#E03A12'>★ {turn_badge}</span>  "
        f"<span size='small' foreground='{phase_col}'>{phase_str}</span>"
    )


def classify_store_stat_tier(meta: Optional[dict]) -> str:
    """区分商店属性道具品质档位：high(金/++ /大补给)、mid(紫/+ /中补给)、low(蓝/基础/小补给)。"""
    name = str((meta or {}).get("name") or "")
    if name.endswith("++") or "大补给" in name or "三明治" in name or "苦荞茶" in name:
        return "high"
    if name.endswith("+") or "中补给" in name or "补给箱" in name:
        return "mid"
    return "low"


def normalize_gashapon_cfg_id(cid: int) -> tuple[int, int]:
    """
    将增强版 / 超增强版扭蛋 cfg_id 归一化为基础 ID 与升级档位 `(base_cid, upgrade_tier)`：
    - 实机铁证（2026-12-10 Issue #26 + 2026-12-11 12_10 日志）：
      * 原始蛋：直接存在于 GASHAPON_CFG_NOTES（如 12/17/18/82/1119..1127/10143/10144/10151/20001..20022）-> tier=0
      * 增强版：`1000 + base_id`（如 1018 = 增强防守+72、1082 = 增强笔记继承+30金）或 4/5 位基础 ID 末尾补 0（如 11230 -> 1123, 101510 -> 10151）-> tier=1
      * 超增强版：`11000 + base_id` 或 `10000 + base_id`（如 11017 = 超增强弹跳+72、11012 = 超增强防守+48），或 4/5 位基础 ID 末尾补 1/00（如 112300 / 101511）-> tier=2
    """
    cid_i = int(cid or 0)
    if cid_i in GASHAPON_CFG_NOTES:
        return cid_i, 0
    if 11000 < cid_i < 12000 and (cid_i - 11000) in GASHAPON_CFG_NOTES:
        return cid_i - 11000, 2
    if 10000 < cid_i < 11000 and (cid_i - 10000) in GASHAPON_CFG_NOTES:
        return cid_i - 10000, 2
    if 1000 < cid_i < 2000 and (cid_i - 1000) in GASHAPON_CFG_NOTES:
        return cid_i - 1000, 1
    if cid_i >= 100000 and cid_i % 100 == 0 and (cid_i // 100) in GASHAPON_CFG_NOTES:
        return cid_i // 100, 2
    if cid_i >= 100000 and cid_i % 10 == 1 and (cid_i // 10) in GASHAPON_CFG_NOTES:
        return cid_i // 10, 2
    if cid_i >= 10000 and cid_i % 10 == 0 and (cid_i // 10) in GASHAPON_CFG_NOTES:
        return cid_i // 10, 1
    return cid_i, 0


def translate_gasha_spec_to_override(spec: dict, cid: int = 0) -> dict:
    """
    将统一 Data Pack `gasha_specs` 中的无歧义规格转译为 `ev/gacha.py` 可消费的 `visual_override`：
    - 核心契约：`per_stat_gain` 一律表示**每维基础增量**；
      * 固定多维（`stats` 长度 2..6，含全六维 `[101..106]`）：`gain = per_stat_gain * len(stats)`，精准抵消 `gacha.py` 内部 `per_dim = gain // len(fixed_dims)`；
      * 随机双推荐（`rec_two_stats=True`）：`gain = per_stat_gain * 2`，精准抵消 `gain // len(target_dims)`；
      * 单维（`stat in 101..106`）或随机单推荐（`rec_one_stat=True`）：`gain = per_stat_gain` 原样传入（区间蛋 `gain_min/gain_max` 缺 `per_stat_gain` 时补中值确保进入 `gain > 0` 估值分支）；
    - 精确 `cfg_id` 命中标记 `_gasha_spec_exact=True`，防止 `gacha.py` 对精确 1/2 阶条目二次叠加 `1.25/1.55` 缩放；
    - 回退 0 阶母条目标记 `_gasha_spec_fallback_tier=True`，允许走保守 `upgrade_tier` 默认缩放并标注近似。
    """
    ovr: dict[str, Any] = {
        "_from_gasha_spec": True,
        "_from_crowd_overlay": True,
    }
    exact_match = bool(spec.get("_spec_exact_match", True))
    fallback_tier = bool(spec.get("_spec_fallback_tier", False))
    ovr["_gasha_spec_exact"] = exact_match and not fallback_tier
    ovr["_gasha_spec_fallback_tier"] = fallback_tier

    raw_short = str(spec.get("short") or spec.get("name") or "").strip()
    if raw_short:
        ovr["short"] = f"{raw_short}≈" if (fallback_tier and not raw_short.endswith("≈")) else raw_short

    if "upgrade_tier" in spec and spec["upgrade_tier"] is not None:
        upg_t = int(spec["upgrade_tier"])
        if upg_t in (0, 1, 2):
            ovr["upgrade_tier"] = upg_t

    per_stat_gain = int(spec.get("per_stat_gain") or 0)
    gain_min = int(spec.get("gain_min") or 0)
    gain_max = int(spec.get("gain_max") or 0)
    raw_stats = spec.get("stats")
    stat_id = int(spec.get("stat") or 0)
    rec_one = bool(spec.get("rec_one_stat"))
    rec_two = bool(spec.get("rec_two_stats"))

    if isinstance(raw_stats, (list, tuple)) and len(raw_stats) >= 2:
        dims = tuple(int(x) for x in raw_stats if 101 <= int(x) <= 106)
        if len(dims) >= 2:
            ovr["stat"] = 0
            ovr["stats"] = dims
            if per_stat_gain > 0:
                ovr["gain"] = per_stat_gain * len(dims)
    elif rec_two:
        ovr["stat"] = 0
        ovr["rec_two_stats"] = True
        if per_stat_gain > 0:
            ovr["gain"] = per_stat_gain * 2
    elif rec_one:
        ovr["stat"] = 0
        ovr["rec_one_stat"] = True
        if gain_min > 0 and gain_max >= gain_min:
            ovr["gain_min"] = gain_min
            ovr["gain_max"] = gain_max
            ovr["gain"] = per_stat_gain if per_stat_gain > 0 else max(1, int(round((gain_min + gain_max) / 2.0)))
        elif per_stat_gain > 0:
            ovr["gain"] = per_stat_gain
    elif 101 <= stat_id <= 106:
        ovr["stat"] = stat_id
        if per_stat_gain > 0:
            ovr["gain"] = per_stat_gain
    else:
        ovr["stat"] = 0
        if per_stat_gain > 0:
            ovr["gain"] = per_stat_gain

    if "gain_min" not in ovr and gain_min > 0 and gain_max >= gain_min:
        ovr["gain_min"] = gain_min
        ovr["gain_max"] = gain_max
        if not ovr.get("gain"):
            ovr["gain"] = max(1, int(round((gain_min + gain_max) / 2.0)))

    for int_k in (
        "orig_price",
        "ppa_bucket",
        "ps_gain",
        "ps_cap_delta",
        "extra_gold",
        "instant_gold",
        "train_ps_cost_pct",
        "train_ps_cost_turns",
        "sure_success_days",
        "gasha_high_tier_prob_pct",
        "gasha_price_add",
    ):
        if int_k in spec and spec[int_k] is not None:
            ovr[int_k] = int(spec[int_k])

    for bool_k in ("drain_all_ps", "no_drain_ps", "provisional"):
        if bool_k in spec and spec[bool_k] is not None:
            ovr[bool_k] = bool(spec[bool_k])

    if spec.get("tier_color"):
        ovr["tier_color"] = str(spec["tier_color"])

    return ovr


def resolve_blizzard_gasha_effective_entry(
    cid: int,
    state: Optional[dict] = None,
    visual_override: Optional[dict] = None,
    trans_id_list=None,
) -> tuple[Optional[int], Optional[dict], bool]:
    """
    统一解析雪原扭蛋基础 ID 与视觉覆写，返回 `(resolved_base_id, eff_visual_override, is_unknown_blizzard_cfg)`：
    - 非雪原剧本：直接透传 `(None, visual_override, False)`，严保 ch5 0.000 零漂移；
    - 雪原 `30000..39999`：依次查管理员版本受限勘误 `verified_overrides.gasha_specs`
      → 实锤静态表与升阶反解 `resolve_blizzard_gashapon_base_and_tier`
      → `visual_override["resolved_base_id"]`
      → Layer 2a 公共词典 `blizzard_gashapon`（老蛋马甲）
      → Layer 2b 公共词典 `gasha_specs`（自描述规格，精确 `cfg_id` 优先，次查 `trans_id_list[0]`）
      → 进程/状态机内存学习表 `state["blizzard_gasha_learned_map"]`；均未命中时若 `visual_override` 也不含明确
      `gain > 0` / `sure_success_days` 等语义字段，则标记 `is_unknown_blizzard_cfg = True` 走保守中性安全网；
    - 雪原 `< 20000`（如连抽 OCR 回填老 ID）：视作已识别基础 ID（`is_unknown_blizzard_cfg = False`），交由统一估值器并正常吃雪原 PPA。
    """
    if isinstance(visual_override, dict) and visual_override.get("visual_unknown"):
        return None, dict(visual_override), True
    if state is None or not is_blizzard_chapter(state):
        return None, visual_override, False
    try:
        cid_i = int(cid or 0)
    except (TypeError, ValueError):
        cid_i = 0
    if not (30000 <= cid_i < 40000):
        return None, visual_override, False

    eff_ovr: Optional[dict] = dict(visual_override) if isinstance(visual_override, dict) and visual_override else None
    eff_trans = trans_id_list if trans_id_list else (eff_ovr.get("trans_id_list") if isinstance(eff_ovr, dict) else None)

    # 0. 管理员版本受限勘误热修通道（仅当 current_version <= max_client_version 时生效）
    try:
        vo_spec = crowd_dict.lookup_verified_override("gasha_specs", cid_i, "blizzard")
    except Exception:
        vo_spec = None
    if isinstance(vo_spec, dict) and not vo_spec.get("provisional"):
        vo_spec["_spec_exact_match"] = True
        vo_spec["_spec_fallback_tier"] = False
        spec_ovr = translate_gasha_spec_to_override(vo_spec, cid_i)
        if eff_ovr:
            merged_vo = dict(spec_ovr)
            merged_vo.update(eff_ovr)
            spec_ovr = merged_vo
        return None, spec_ovr, False

    # 1. 静态实锤表 + trans_id_list / 双段偏移升阶解码最高优先级
    static_base, static_upg_tier = resolve_blizzard_gashapon_base_and_tier(cid_i, trans_id_list=eff_trans)
    if static_base is not None:
        if static_upg_tier > 0:
            eff_ovr = dict(eff_ovr or {})
            if not eff_ovr.get("upgrade_tier"):
                eff_ovr["upgrade_tier"] = int(static_upg_tier)
        return int(static_base), eff_ovr, False

    # 2. 槽位 visual_override 显式透传的 resolved_base_id
    if isinstance(eff_ovr, dict) and eff_ovr.get("resolved_base_id"):
        try:
            rb_v = int(eff_ovr["resolved_base_id"])
            if rb_v > 0:
                return rb_v, eff_ovr, False
        except (TypeError, ValueError):
            pass

    # 2.5 Layer 2a：公共词典 overlay 老蛋马甲映射（硬锁仅静态表未命中时查询，命中免触发 OCR）
    try:
        ov_hit = crowd_dict.lookup_overlay_blizzard_gasha(cid_i, trans_id_list=eff_trans)
    except Exception:
        ov_hit = None
    if ov_hit is not None:
        ov_base, ov_tier, _ov_meta = ov_hit
        if ov_tier and int(ov_tier) > 0:
            eff_ovr = dict(eff_ovr or {})
            if not eff_ovr.get("upgrade_tier"):
                eff_ovr["upgrade_tier"] = int(ov_tier)
        return int(ov_base), eff_ovr, False

    # 2.6 Layer 2b：公共词典 Data Pack `gasha_specs` 自描述规格（精确 cfg_id 优先，次查 trans_id_list[0]）
    try:
        spec_hit = crowd_dict.lookup_overlay_gasha_spec(
            cid_i, chapter_family="blizzard", trans_id_list=eff_trans
        )
    except Exception:
        spec_hit = None
    if isinstance(spec_hit, dict):
        if spec_hit.get("provisional"):
            # 过渡展示卡：仅显示准确名称/短标，继续走保守中性估值安全网，不编造数值
            prov_ovr = dict(eff_ovr or {})
            prov_lbl = str(spec_hit.get("short") or spec_hit.get("name") or "").strip()
            if prov_lbl and not prov_ovr.get("short"):
                prov_ovr["short"] = prov_lbl
            prov_ovr["_provisional_gasha_spec"] = True
            return None, prov_ovr, True
        spec_ovr = translate_gasha_spec_to_override(spec_hit, cid_i)
        if eff_ovr:
            merged_spec = dict(spec_ovr)
            merged_spec.update(eff_ovr)
            spec_ovr = merged_spec
        return None, spec_ovr, False

    # 3. 同会话/进程内存学习缓存 blizzard_gasha_learned_map
    learned_map = state.get("blizzard_gasha_learned_map") if isinstance(state, dict) else None
    if isinstance(learned_map, dict) and learned_map:
        entry = learned_map.get(cid_i)
        if entry is None:
            entry = learned_map.get(str(cid_i))
        if isinstance(entry, int) and entry > 0:
            return int(entry), eff_ovr, False
        if isinstance(entry, dict):
            try:
                lb_v = int(entry.get("base_cfg_id") or entry.get("resolved_base_id") or 0)
            except (TypeError, ValueError):
                lb_v = 0
            learned_ovr = entry.get("visual_override") if isinstance(entry.get("visual_override"), dict) else None
            if learned_ovr:
                merged_ovr = dict(learned_ovr)
                if eff_ovr:
                    merged_ovr.update(eff_ovr)
                eff_ovr = merged_ovr
            if lb_v > 0:
                return lb_v, eff_ovr, False

    # 4. 虽无 base_id 但 visual_override 提供了显式语义（如通用随机属性 gain>0 或必定成功）
    if isinstance(eff_ovr, dict) and (
        int(eff_ovr.get("gain", 0) or 0) > 0
        or int(eff_ovr.get("sure_success_days", 0) or 0) > 0
        or int(eff_ovr.get("ps_gain", 0) or 0) != 0
        or int(eff_ovr.get("ps_cap_delta", 0) or 0) != 0
        or int(eff_ovr.get("instant_gold", 0) or 0) > 0
        or int(eff_ovr.get("extra_gold", 0) or 0) > 0
        or int(eff_ovr.get("gasha_high_tier_prob_pct", 0) or 0) > 0
    ):
        return None, eff_ovr, False

    # 5. 未收录雪原未知卡
    return None, eff_ovr, True


def infer_blizzard_gasha_tier_bucket(
    price: int,
    state: Optional[dict] = None,
    *,
    base_cid: Optional[int] = None,
    g_meta: Optional[dict] = None,
) -> tuple[int, str, str]:
    """推断雪原扭蛋 PPA 分档 `(bucket 1..4, tier_ico, tier_nm)`，优先查显式 ppa_bucket 与已知 base_cid 避免 5 折误降档。"""
    if isinstance(g_meta, dict) and g_meta.get("ppa_bucket") is not None:
        try:
            pb = int(g_meta["ppa_bucket"])
            if 1 <= pb <= 4:
                ico, nm = BLIZZARD_GASHA_TIER_META[pb]
                return pb, ico, nm
            if pb == 0:
                return 0, "⚪", "不吃PPA"
        except (TypeError, ValueError):
            pass
    if base_cid is not None and int(base_cid) in BLIZZARD_GASHA_TIER_BY_BASE_ID:
        b = BLIZZARD_GASHA_TIER_BY_BASE_ID[int(base_cid)]
        ico, nm = BLIZZARD_GASHA_TIER_META[b]
        return b, ico, nm
    sels_g = (state or {}).get("weekend_selections") or {}
    gasha_disc_b = (sels_g.get(17, {}).get("status", 1) == 2)
    orig_p_meta = int((g_meta or {}).get("orig_price", 0) or 0)
    eff_p = orig_p_meta if orig_p_meta > 0 else ((price * 2) if (gasha_disc_b and price <= 60) else price)
    if eff_p >= 115:
        b = 4
    elif eff_p >= 95:
        b = 3
    elif eff_p >= 75:
        b = 2
    else:
        b = 1
    ico, nm = BLIZZARD_GASHA_TIER_META[b]
    return b, ico, nm


def resolve_gasha_upgrade_tier(cid: int, visual_override: Optional[dict] = None) -> tuple[int, int]:
    """统一归一化 (base_cid, upgrade_tier)，并兼容视觉 OCR 对 4/5 位 ID 显式透传的 `upgrade_tier`。"""
    base_cid, upg_tier = normalize_gashapon_cfg_id(cid)
    if isinstance(visual_override, dict) and visual_override.get("upgrade_tier"):
        try:
            ov_t = int(visual_override["upgrade_tier"])
            if ov_t > upg_tier:
                upg_tier = min(2, ov_t)
        except Exception:
            pass
    return base_cid, upg_tier


def resolve_gasha_extra_ps_cap(
    base_cid: int,
    upg_tier: int,
    visual_override: Optional[dict] = None,
) -> int:
    """
    解析扭蛋附带的永久精力上限增量：
    - #107 破限满体蛋：+10 精力上限；
    - #1024 增强款·精力恢复++（2026-12-11 实机日志 + 截图实锤）：[增强] 额外获取 +20 精力上限（立回90/日回30不变）；
      若视觉 OCR 读到精确 `extra_ps_cap` 则优先采信；同系未见实机的 1022/1023 与超增强档按保守档位先验映射。
    """
    if isinstance(visual_override, dict) and visual_override.get("extra_ps_cap"):
        try:
            v = int(visual_override["extra_ps_cap"])
            if 1 <= v <= 60:
                return v
        except Exception:
            pass
    if isinstance(visual_override, dict) and visual_override.get("ps_cap_delta"):
        try:
            v_delta = int(visual_override["ps_cap_delta"])
            if -60 <= v_delta <= 60 and v_delta != 0:
                return v_delta
        except Exception:
            pass
    meta_cap_delta = int((GASHAPON_CFG_NOTES.get(base_cid) or {}).get("ps_cap_delta", 0) or 0)
    if meta_cap_delta != 0:
        if meta_cap_delta < 0 and base_cid == 30307 and upg_tier >= 2:
            return 0
        return meta_cap_delta
    if base_cid == 107:
        # 原版 +10 精力上限；和歌占星超增强图鉴实锤「精力上限再加 20」（共 +30）
        return 30 if upg_tier >= 2 else 10
    if base_cid in (22, 23, 24) and upg_tier >= 1:
        if upg_tier >= 2:
            # 和歌占星超增强图鉴实锤：仅 #24 金精力恢复++ 提升精力上限 (+40)；#22/#23 改为提升立回/日回精力，不加精力上限
            return 40 if base_cid == 24 else 0
        return 20 if base_cid == 24 else (15 if base_cid == 23 else 10)
    return 0


def calc_gasha_ps_cap_bonus(
    extra_cap: int,
    state: dict,
    week_no: int,
    rem_turns: int,
) -> float:
    """
    复用 #107 经 114 局实盘 + 精确 Bellman DP & 6000 局 MC 校准的精力上限复利模型：
    - extra_cap == 10 时严格等于原 #107 基准（零漂移）；
    - extra_cap > 10 时按凹性指数 0.85 缩放（如 +20 上限 ≈ 1.80× +10 上限）。
    """
    if extra_cap <= 0 or rem_turns <= 0 or week_no >= 7:
        return 0.0
    _cap10_base_by_wk = {1: 27.0, 2: 23.0, 3: 17.0, 4: 9.0, 5: 4.0, 6: 0.0}
    _cap10_base = _cap10_base_by_wk.get(week_no, 0.0)
    if _cap10_base <= 0.0:
        return 0.0
    _lineup_cap = set(state.get("teammate_char_ids", []))
    if state.get("main_char_id"):
        _lineup_cap.add(state.get("main_char_id"))
    _mo_mult = 1.18 if (1012 in _lineup_cap or 1009 in _lineup_cap) else 1.0
    _dm_mult = 1.15 if has_doumeki_in_lineup(state) else 1.0
    scale = 1.0 if extra_cap == 10 else ((float(extra_cap) / 10.0) ** 0.85)
    return round(_cap10_base * _mo_mult * _dm_mult * scale, 1)


def is_note_egg_cfg_id(cid: int, state: Optional[dict] = None) -> bool:
    """判定是否为笔记继承彩蛋（老剧本 82/1082/11082；雪原剧本同步识别实锤 30052 与同会话 OCR 学到的 82）。"""
    cid_i = int(cid or 0)
    if state is not None and is_blizzard_chapter(state):
        if cid_i in BLIZZARD_NOTE_EGG_CFG_IDS:
            return True
        if 30000 <= cid_i < 40000:
            blz_bid, _, _ = resolve_blizzard_gasha_effective_entry(cid_i, state)
            if blz_bid is not None:
                base_b, _ = normalize_gashapon_cfg_id(blz_bid)
                return base_b == 82
            return False
    base_id, _ = normalize_gashapon_cfg_id(cid_i)
    return base_id == 82


def is_note_egg_exhausted(state: dict) -> bool:
    """
    判定本局后续是否已不可能再刷出 #82『笔记继承』彩蛋（含老剧本 1082/11082 与雪原 30052/30120）。
    实机日志分剧本交叉实锤：
    1. 单局限 1 次（一旦本局已刷出或已购入，后续不再返场）；
    2. 东部老剧本 (ch5，2026-12-14 156 局全量归档实锤)：
       - 常规无野上阵容仅在前 4 周周末（W1~W4，R06~R28）刷新 #82，第 5 周起周末（R34+）彻底移出奖池（0/203）；
       - 含 1037 野上 泷 阵容的前 6 周周五额外出行（含 W5 R33 / W6 R40）仍可能刷出 #82，过完 R40（exp_r >= 41）彻底结束；
    3. 雪原新剧本 (ch6/ch7，2026-12-25 实机日志双证：无野上 ch6 W5D7 ER=35 与 W6D6 ER=41 均实刷 30052)：
       - 无论是否带野上，W1~W6 全部周末（至 R42 周日）均会正常刷新笔记继承彩蛋 30052，至进入第 7 周（exp_r >= 43）退出窗口。
    注意：当回合眼前池正展示笔记彩蛋时，对这颗彩蛋本体的购买估值不受此函数影响。
    """
    if not isinstance(state, dict):
        return False
    if bool(state.get("note_egg_bought", False)) or bool(state.get("note_egg_seen", False)):
        return True
    g_list = state.get("gashapon_list") or []
    if any(is_note_egg_cfg_id(int(item.get("cfg_id", 0) or 0), state) for item in g_list):
        return True
    exp_r = infer_exp_round(state)
    if is_blizzard_chapter(state):
        return exp_r >= 43
    if has_nogami_in_lineup(state):
        return exp_r >= 41
    return exp_r >= 29


def has_next_week_note_egg_window(
    state: dict,
    week_no: int,
    *,
    is_weekday_outing: bool = False,
) -> bool:
    """
    判定当前决策结束、带入「下一窗口」（常规周末结束进下周；或野上平日额外出行结束进后续窗口）后，
    本局是否仍存在尚未结束的笔记继承彩蛋刷新窗口：
    - 东部老剧本 (ch5)：
      * 无野上阵容：仅 W1~W4 周末会出 #82 -> 仅 W1~W3 周末结束进下周（W2~W4）需为下周留 120 金，W4 周末结束进 W5 起解除；
      * 含野上阵容：额外拥有 W5 周五(R33) / W6 周五(R40) 窗口 -> W1~W5 周末结束进下周均保留底仓，W6 周五 R40 结束后解除；
    - 雪原新剧本 (ch6/ch7)：
      * 无论是否带野上，W1~W6 全部周末（至 W6 周日 R42）均可能刷出 30052 -> W1~W5 周末结束进下周（W2~W6）均保留底仓，
        平日额外出行在 W1~W6（week_no <= 6）结束后仍接本周末窗口，W6 周末结束后解除。
    """
    if is_note_egg_exhausted(state):
        return False
    if is_blizzard_chapter(state):
        return (week_no <= 6) if is_weekday_outing else (week_no <= 5)
    has_nogami = has_nogami_in_lineup(state)
    if is_weekday_outing:
        exp_r = infer_exp_round(state)
        return (exp_r < 40) if has_nogami else (week_no <= 4)
    return (week_no <= 5) if has_nogami else (week_no <= 3)


def estimate_gasha_whistle_gain(cfg_id: int, state: dict) -> int:
    """
    估算抽到熟练度类扭蛋 (25/26/27/99/100 及其增强/超增强款) 对哨子(11004)熟练度的期望推进量：
    - #27 全队所有器材 +30（增强 +45 / 超增强 +60）：100% 确定推进 min(t_gain, 100 - cur_w)；
    - #99/#100 随机 1/2 件未满器材拉满 100（增强 +1 件 / 超增强 +2 件）：按未满卡池无放回命中概率折算；
    - #25/#26 随机 1/2 件未满器材 +30（增强 +1 件 / 超增强 +2 件）：同源按命中概率折算。
    """
    blz_bid, eff_vo, is_blz_unk = resolve_blizzard_gasha_effective_entry(cfg_id, state)
    if is_blz_unk:
        return 0
    eff_cfg_w = blz_bid if blz_bid is not None else cfg_id
    base_id, upg_tier = resolve_gasha_upgrade_tier(eff_cfg_w, eff_vo)
    if base_id not in (25, 26, 27, 99, 100) and not (upg_tier >= 2 and base_id in (29, 30)):
        return 0
    raw_map = state.get("supactor_trammel") or state.get("supactor_card_trammel") or {}
    card_to_cfg = state.get("supactor_card_to_cfg") or {}
    if raw_map:
        cur_w = None
        unmaxed_cnt = 0
        for k_id, v in raw_map.items():
            c_id = int(card_to_cfg.get(k_id, k_id))
            tv = min(100, max(0, int(v or 0)))
            if c_id == 11004:
                cur_w = tv
            if tv < 100:
                unmaxed_cnt += 1
        if cur_w is None or cur_w >= 100 or unmaxed_cnt <= 0:
            return 0
    else:
        cur_w = 50
        unmaxed_cnt = 5

    gap = max(0, 100 - cur_w)
    extra_picks = 2 if upg_tier >= 2 else (1 if upg_tier == 1 else 0)
    if upg_tier >= 2 and base_id in (29, 30):
        # 和歌占星超增强图鉴实锤：#29 器材暴击+ 附带全器材熟+10，#30 器材暴击++ 附带全器材熟+20
        return min(20 if base_id == 30 else 10, gap)
    if base_id == 27:
        t_gain = 30 + (20 if upg_tier >= 2 else (15 if upg_tier == 1 else 0))
        return min(t_gain, gap)
    if base_id in (99, 100):
        k_pick = (2 if base_id == 100 else 1) + extra_picks
        p_hit = min(1.0, k_pick / max(1, unmaxed_cnt))
        return int(round(gap * p_hit))
    k_pick = (2 if base_id == 26 else 1) + extra_picks
    p_hit = min(1.0, k_pick / max(1, unmaxed_cnt))
    return int(round(min(30, gap) * p_hit))


def is_shop_refresh_eve(st: dict, exp_r: Optional[int] = None) -> bool:
    """判断当前是否为次日商店刷新的最后窗口（W1 周末 R06/R07 跨周不刷新，R09 首刷；龙宫寺 650 档达标 R30；W2~W6 周日刷新；R44 与终局单日）。"""
    er = (infer_exp_round(st) if st else 0) if exp_r is None else int(exp_r)
    if is_fixed_shop_refresh_weekday(er) or is_final_clearance_round(st, er) or is_ryuguji_650_pre_refresh_eve(st, er):
        return True
    if er in (6, 7):
        return False
    if int((st or {}).get("round_type", 1) or 1) == 2 and int((st or {}).get("weekend_day", 1) or 1) == 2 and (er == 0 or er >= 14):
        return True
    return 14 <= er <= 42 and (er - 1) % 7 == 6


def get_blizzard_building_cap(state: dict, mat_key: int) -> int:
    """读取雪原单栋建筑当前模式等级上限（优先读 state['building_max_levels']，缺失回落 ch7=7 / ch6=12）。"""
    cid = int(state.get("chapter_cfg_id", 7) or 7)
    default_cap = 7 if cid == 7 else 12
    mbl = state.get("building_max_levels") or {}
    if isinstance(mbl, dict) and mbl:
        raw_cap = None
        if int(mat_key) in BLIZZARD_MATERIAL_TO_BUILDING:
            bid_key = "ch6_build_id" if cid == 6 else "ch7_build_id"
            bid = int(BLIZZARD_MATERIAL_TO_BUILDING[int(mat_key)][bid_key])
            raw_cap = mbl.get(bid)
            if raw_cap is None:
                raw_cap = mbl.get(int(mat_key))
        if raw_cap is not None:
            try:
                cap_i = int(raw_cap)
                if cap_i > 0:
                    return cap_i
            except (TypeError, ValueError):
                pass
    return default_cap


def has_pending_blizzard_shop_ppa_growth(state: Optional[dict]) -> bool:
    """
    判定雪原三建筑是否仍有未满级的商店属性 PPA 增长档位（统一替代旧 diner_lv < 9 硬编码）：
    - 餐车 (mat=22)：当前模式上限内（ch7=Lv7 / ch6=Lv12 或 building_max_levels 如 320 级强化 Lv15）
      Lv10 全桶 +8%、Lv11+ 外推 +5%，diner_lv < diner_cap 即未满；
    - 营舍 (mat=21)：Lv.6 自带 9958615 商店全桶 +5% PPA（100 级强化再叠 +18% 共 +23%），
      camp_cap >= 6 且 camp_lv < 6 即未满；
    - 球场 (mat=23)：Lv.9 自带 9958615 商店全桶 +5% PPA（390 级强化再叠），
      court_cap >= 9 且 court_lv < 9（大师 ch6）即未满。
    """
    st = state if isinstance(state, dict) else {}
    if not is_blizzard_chapter(st):
        return False
    levels = st.get("building_levels_by_mat") or {}
    camp_lv = int(levels.get(21, 0) or 0)
    diner_lv = int(levels.get(22, 0) or 0)
    court_lv = int(levels.get(23, 0) or 0)
    camp_cap = get_blizzard_building_cap(st, 21)
    diner_cap = get_blizzard_building_cap(st, 22)
    court_cap = get_blizzard_building_cap(st, 23)
    if diner_lv < diner_cap:
        return True
    if camp_cap >= 6 and camp_lv < 6:
        return True
    if court_cap >= 9 and court_lv < 9:
        return True
    return False


def get_blizzard_shop_cycle_refresh_round(state: Optional[dict]) -> int:
    """
    返回当前商店周期的最后有效回合（刷店前夜/周日，次日刷新商店）：
    - W1：R09；W2~W6：周日 R14 / R21 / R28 / R35 / R42（龙宫寺 650 档达标 R30 次日刷新商店，返回 R30）；
    - 终局：ch7 为 R43，ch6 R43~44 为 R44、R45~48 为 R48。
    """
    st = state if isinstance(state, dict) else {}
    exp_r = infer_exp_round(st)
    if is_ryuguji_650_pre_refresh_eve(st, exp_r):
        return exp_r
    cid = int(st.get("chapter_cfg_id", 7) or 7)
    if exp_r <= 9:
        return 9
    if exp_r <= 42:
        week_idx = (exp_r - 1) // 7
        return (week_idx + 1) * 7
    if cid == 7:
        return 43
    return 44 if exp_r <= 44 else 48


def calc_blizzard_cycle_expected_dppa(state: Optional[dict]) -> dict:
    """
    估算雪原剧本在「当前时刻 ~ 本轮商店刷新前」可获得的各品质桶位预期 store_ppa 增量（百分点）：
    - 非雪原剧本、或已达刷店最后日（R09/R44/周日/终店前夜）恒返全 0；
    - 按剩余平日产材回合数 k_mat_turns（含今日，若 exp_r<=7 跨 R8 暴风雪各建筑预估 +15 材），
      分别用 blizzard_material_reach_prob 精确评估三建筑增量：
      1) 营舍 (21)：仅 Lv.6（100 级强化全桶 +23%，否则 +5%），camp_lv >= 6 恒 0；
      2) 餐车 (22)：精确按 BLIZZARD_DINER_STORE_PPA_DELTA_BY_LV 分桶（Lv.8 = 0%，50 级强化 Lv.6 全桶 +5%，
         420 级强化 Lv.9 全桶 +5%，Lv.11+ 外推全桶 +5%），覆盖 cur_lv+1 与可达的 cur_lv+2；
      3) 球场 (23)：仅 Lv.9（390 级强化全桶 +15%，否则 +5%），court_lv >= 9 恒 0。
    返回 {2: float, 3: float, 4: float, 5: float, "avg": float, "k_mat_turns": int}。
    """
    zero_res = {2: 0.0, 3: 0.0, 4: 0.0, 5: 0.0, "avg": 0.0, "k_mat_turns": 0}
    st = state if isinstance(state, dict) else {}
    if not is_blizzard_chapter(st):
        return zero_res
    exp_r = infer_exp_round(st)
    refresh_r = get_blizzard_shop_cycle_refresh_round(st)
    if is_fixed_shop_refresh_weekday(exp_r) or exp_r >= refresh_r:
        return zero_res

    wd_rounds = blizzard_weekday_rounds_for_state(st)
    k_mat_turns = sum(1 for r in wd_rounds if exp_r <= r < refresh_r)
    storm_bonus_mat = 15 if (exp_r <= 7 and refresh_r == 9) else 0
    if k_mat_turns <= 0 and storm_bonus_mat <= 0:
        return zero_res

    cid = int(st.get("chapter_cfg_id", 7) or 7)
    levels = st.get("building_levels_by_mat") or {}
    mats = st.get("building_materials") or {}
    enh = int(get_effective_season_enhance_total_lv(st) or 0)
    enh_mat_delta = get_blizzard_enhance_mat_delta(st)
    avg_gain_21 = max(10.0, 16.0 + enh_mat_delta)
    avg_gain_22 = max(12.0, 20.0 + enh_mat_delta)
    avg_gain_23 = max(10.0, 16.0 + enh_mat_delta)

    d_buckets = {2: 0.0, 3: 0.0, 4: 0.0, 5: 0.0}

    # 1) 营舍 (mat=21): 仅 target_lv == 6 带来商店全桶 PPA 跃升
    camp_lv = int(levels.get(21, 0) or 0)
    camp_cap = get_blizzard_building_cap(st, 21)
    if camp_cap >= 6 and camp_lv < 6:
        tot_cost_c = 0
        ok_c = True
        for lv_step in range(camp_lv, 6):
            c_step = blizzard_next_building_cost(cid, lv_step, mat_key=21, state=st)
            if c_step is None:
                ok_c = False
                break
            tot_cost_c += int(c_step)
        if ok_c:
            mat_21 = int(mats.get(21, 0) or 0) + storm_bonus_mat
            gap_21 = max(0, tot_cost_c - mat_21)
            p_21 = blizzard_material_reach_prob(k_mat_turns, gap_21, avg_gain=avg_gain_21, base_p=0.45)
            if p_21 > 0.0:
                camp_d = 23.0 if enh >= 100 else 5.0
                for b in (2, 3, 4, 5):
                    d_buckets[b] += p_21 * camp_d

    # 2) 餐车 (mat=22): 精确分桶（评估 cur_lv+1 及可达时的 cur_lv+2）
    diner_lv = int(levels.get(22, 0) or 0)
    diner_cap = get_blizzard_building_cap(st, 22)
    if diner_lv < diner_cap:
        mat_22 = int(mats.get(22, 0) or 0) + storm_bonus_mat
        cum_cost_22 = 0
        for step_off in (1, 2):
            t_lv = diner_lv + step_off
            if t_lv > diner_cap:
                break
            c_step = blizzard_next_building_cost(cid, t_lv - 1, mat_key=22, state=st)
            if c_step is None:
                break
            cum_cost_22 += int(c_step)
            gap_22 = max(0, cum_cost_22 - mat_22)
            p_22 = blizzard_material_reach_prob(k_mat_turns, gap_22, avg_gain=avg_gain_22, base_p=0.55)
            if p_22 <= 0.0:
                continue
            if t_lv in BLIZZARD_DINER_STORE_PPA_DELTA_BY_LV:
                lv_deltas = BLIZZARD_DINER_STORE_PPA_DELTA_BY_LV[t_lv]
                for b in (2, 3, 4, 5):
                    db = float(lv_deltas.get(b, 0))
                    if db > 0.0:
                        d_buckets[b] += p_22 * db
                if t_lv == 6 and enh >= 50:
                    for b in (2, 3, 4, 5):
                        d_buckets[b] += p_22 * 5.0
                elif t_lv == 9 and enh >= 420:
                    for b in (2, 3, 4, 5):
                        d_buckets[b] += p_22 * 5.0
            else:
                for b in (2, 3, 4, 5):
                    d_buckets[b] += p_22 * 5.0

    # 3) 球场 (mat=23): 仅 target_lv == 9 带来商店全桶 PPA 跃升
    court_lv = int(levels.get(23, 0) or 0)
    court_cap = get_blizzard_building_cap(st, 23)
    if court_cap >= 9 and court_lv < 9:
        tot_cost_ct = 0
        ok_ct = True
        for lv_step in range(court_lv, 9):
            c_step = blizzard_next_building_cost(cid, lv_step, mat_key=23, state=st)
            if c_step is None:
                ok_ct = False
                break
            tot_cost_ct += int(c_step)
        if ok_ct:
            mat_23 = int(mats.get(23, 0) or 0) + storm_bonus_mat
            gap_23 = max(0, tot_cost_ct - mat_23)
            p_23 = blizzard_material_reach_prob(k_mat_turns, gap_23, avg_gain=avg_gain_23, base_p=0.35)
            if p_23 > 0.0:
                court_d = 15.0 if enh >= 390 else 5.0
                for b in (2, 3, 4, 5):
                    d_buckets[b] += p_23 * court_d

    out_d = {b: round(d_buckets[b], 3) for b in (2, 3, 4, 5)}
    out_d["avg"] = round(
        0.35 * out_d[2] + 0.35 * out_d[3] + 0.30 * 0.5 * (out_d[4] + out_d[5]),
        3,
    )
    out_d["k_mat_turns"] = int(k_mat_turns)
    return out_d


def calc_allowance_missing_ratio(state: dict) -> float:
    """
    计算当前仍可叠加的『额外零用钱』(#58~60 / 30046~48) 未持有档位加权占比 [0.0, 1.0]。
    实机与 181 局全库统计铁证：4 档 state_id (322:+40, 323:+80, 492:+110, 502:+140) 不同 ID 可完全叠加，
    且严格仅在 W1~W2 刷新（W3~W7 严格 0/191）。
    """
    act_s = state.get("active_states") or set()
    slot_w = ((322, 0.12), (323, 0.24), (492, 0.30), (502, 0.34))
    held_cnt = sum(1 for sid, _ in slot_w if sid in act_s)
    if held_cnt >= 3:
        return 0.0
    miss_w = sum(w for sid, w in slot_w if sid not in act_s)
    if held_cnt >= 2 and (492 in act_s or 502 in act_s):
        miss_w *= 0.45
    return round(max(0.0, min(1.0, miss_w)), 3)


def count_maxed_crit_cards(raw_map: dict, card_to_cfg: dict, state: Optional[dict] = None) -> int:
    """统计已满 100 熟的可暴击器材数量（老剧本排除 NON_CRIT_EQUIPMENT_IDS，雪原同步排除 11010 薪火之灯）。"""
    cnt = 0
    for k_id, cur_t in (raw_map or {}).items():
        cfg_k = card_to_cfg.get(k_id, k_id)
        if not is_non_crit_equip(int(cfg_k), state) and int(cur_t or 0) >= 100:
            cnt += 1
    return cnt


def trammel_comp_increment(cfg_id: int, cur_v: int, eff_g: int, state: Optional[dict] = None) -> float:
    """单张可暴击器材在多卡并发提速（#27/#26/#100/商店手册）中对后续卡竞争计数的有效增量。"""
    if is_non_crit_equip(int(cfg_id), state) or eff_g <= 0:
        return 0.0
    return 0.85 if (cur_v + eff_g >= 100) else min(0.55, eff_g / 50.0)


def get_teammate_stat_weight(state: dict, strategy: Optional[dict] = None) -> float:
    """
    自动区分「开荒未通关新手 (1.0)」与「稳过剧本的毕业冲分玩家 (0.0)」对『队友属性提升』的边际权重：
    - 毕业冲分玩家比赛稳胜，最终评分 final_rank 仅由主角六维 + 主角技能分决定，队友属性贡献为 0；
    - 开荒新手练度低、比赛存在翻车风险，全队属性提升有助于保通关，保留原队友微调分。
    完全基于 EDU_MODEL 实时硬件与当局进度自动判定，无需手动切开关：
      1) 当局六维总和已达当前周次稳过安全线 -> 0.0；
      2) 否则综合六维上限总和 sum(prop_max)（<=7800 为 1.0，>=9200 为 0.0）与阵容天赋等级平滑过渡。
    """
    w_strat = (strategy or {}).get("weights") or {}
    if "teammate_stat_weight" in w_strat:
        return max(0.0, min(1.0, float(w_strat["teammate_stat_weight"])))

    props = state.get("props") or {}
    prop_max = state.get("prop_max") or {}
    exp_r = infer_exp_round(state)
    week_no = min(7, (exp_r - 1) // 7 + 1)

    prop_sum = sum(int(props.get(k, 200)) for k in range(101, 107))
    safe_prop_by_week = {1: 1800, 2: 2800, 3: 4000, 4: 5400, 5: 6600, 6: 7400, 7: 7800}
    if prop_sum >= safe_prop_by_week.get(week_no, 7800):
        return 0.0

    cap_sum = sum(int(prop_max.get(k, 1600)) for k in range(101, 107))
    if cap_sum >= 9200:
        cap_w = 0.0
    elif cap_sum <= 7800:
        cap_w = 1.0
    else:
        cap_w = (9200.0 - cap_sum) / (9200.0 - 7800.0)

    talents = state.get("char_talents") or {}
    if talents and cap_sum < 9200:
        lv_vals = [
            int(lv)
            for tmap in talents.values()
            if isinstance(tmap, dict)
            for lv in tmap.values()
            if isinstance(lv, (int, float))
        ]
        if lv_vals:
            avg_lv = sum(lv_vals) / len(lv_vals)
            if avg_lv <= 2.5:
                cap_w = max(cap_w, 0.85)
            elif avg_lv <= 3.5:
                cap_w = max(cap_w, 0.45)

    return round(max(0.0, min(1.0, cap_w)), 3)


def calc_blizzard_master_teammate_insurance_ev(
    state: dict,
    *,
    source: str,
    tier_bucket: int = 1,
    strategy: Optional[dict] = None,
) -> float:
    """
    雪原大师模式（ch6）比赛队友战力保险加权（平滑克制，绝不破坏冲分上限）：
    - 老剧本 ch5 与普通 ch7 恒返回 0.0（严格零漂移）；
    - 实机验证：大师 ch6 商业街属性扭蛋 4/4 次 100% 令 4 名队友同步大涨全六维（单次合计 +468~+738 战力），
      而林中小屋普通台队友 +0、困难/特级台大幅波动；且 R45 赛 1101 全队总战力 33,731 仍存在翻车风险；
    - 依据当前回合 exp_r 对应的阶段通关安全线（R15:~16k / R29:~26k / R43:~34k / R45:~37k）
      与实测 state["team_total_rank"] 平滑衰减：一旦显著高于安全线或已过 R45 赛，权重自动归 0.0。
    """
    if not is_blizzard_chapter(state) or int(state.get("chapter_cfg_id", 7) or 7) != 6:
        return 0.0
    exp_r = infer_exp_round(state)
    if exp_r >= 46:
        return 0.0

    # 分段线性插值估算当前回合的阶段通关安全全队总战力
    if exp_r <= 15:
        safe_rank = 16000.0
    elif exp_r <= 29:
        safe_rank = 16000.0 + (26000.0 - 16000.0) * (exp_r - 15.0) / 14.0
    elif exp_r <= 43:
        safe_rank = 26000.0 + (34000.0 - 26000.0) * (exp_r - 29.0) / 14.0
    else:
        safe_rank = 34000.0 + (37000.0 - 34000.0) * min(1.0, (exp_r - 43.0) / 2.0)

    raw_team_rank = state.get("team_total_rank")
    enh_lv = get_effective_season_enhance_total_lv(state)
    if isinstance(raw_team_rank, (int, float)) and raw_team_rank > 0:
        tr = float(raw_team_rank)
        hi_line = safe_rank + 3000.0
        lo_line = safe_rank - 1500.0
        if tr >= hi_line:
            ins_factor = 0.0
        elif tr <= lo_line:
            ins_factor = 1.0
        else:
            ins_factor = (hi_line - tr) / (hi_line - lo_line)
    else:
        # 尚未观测到 edu_team_info.rank 时的保守默认系数（满高强化树平滑衰减）
        if enh_lv is not None and enh_lv >= 400:
            ins_factor = 0.25
        elif enh_lv is not None and enh_lv >= 260:
            ins_factor = 0.55
        else:
            ins_factor = 0.85

    if ins_factor <= 0.0:
        return 0.0

    tb = max(1, min(4, int(tier_bucket or 1)))
    if source == "gasha_stat":
        base_ev = {1: 8.0, 2: 12.0, 3: 16.0, 4: 20.0}[tb]
        return round(base_ev * ins_factor, 1)
    if source == "minigame":
        if tb <= 2:
            return 0.0
        base_ev = 5.0 if tb >= 4 else 3.5
        return round(base_ev * ins_factor, 1)
    return 0.0


def calc_early_flat_stat_scale(
    state: dict,
    strategy: Optional[dict],
    price: int,
    orig_price: int,
    st_id: int = 0,
) -> float:
    """
    保留兼容签名（live_coach / 外部门面导出）：
    按全局 1200 路径无关定理清零旧时代 W1~W3 纯单维属性 22% 折杀与双计折扣，恒返回 1.0。
    """
    return 1.0


def iter_combinations(items: list, k: int) -> list[tuple]:
    """零外部标准库依赖的轻量组合生成器（严守 rt1 热更壳不新增 itertools 依赖，n<=6 耗时 <0.02ms）。"""
    n = len(items)
    if k <= 0 or k > n:
        return []
    out: list[tuple] = []

    def _dfs(start: int, path: list) -> None:
        if len(path) == k:
            out.append(tuple(path))
            return
        need = k - len(path)
        for idx in range(start, n - need + 1):
            path.append(items[idx])
            _dfs(idx + 1, path)
            path.pop()

    _dfs(0, [])
    return out


def calc_blizzard_heavy_work_upgrade_ev(
    work_cnt: int,
    rem_wk_slots: int,
    unit_ev: float,
    *,
    arch_key: str,
) -> float:
    """
    计算雪原渔港食堂重打工 (10, 105) 推进升级阶梯的递延复利 EV（精确二项裂项期望）：
    - 实机 3 局全量零反例实锤阶梯：
      * cnt∈{0,1} Lv1 (底薪 110/130 + 30 保底小费 + 10.5 暴击 ≈ 170.5 金)
      * cnt∈{2,3,4} Lv2 (底薪 155 + 40 保底小费 + 20.0 暴击 ≈ 215.0 金，单次净增 +44.5 金，保守计 +42.0 金)
      * cnt≥5 Lv3 (底薪 180 + 50 保底小费 + 25.0 暴击 ≈ 255.0 金，单次再增 +40.0 金，保守计 +38.0 金)
    - 裂项相消恒等式：若未来还会再打 K ~ Binomial(rem_wk_slots, p) 次重打工，今天多打 1 次对总收入的净递增严格等于
      P(c + K) - P(c) = Δ12·1[c < 2 <= c+K] + Δ23·1[c < 5 <= c+K]；
    - 仅对雪原商店流（全剧实测 8~10 次重打工，保守 p=0.65，折现 0.80）生效；
      老剧本 ch5 与训练/扭蛋/小游戏流恒返 0.0 严保零漂移，且完全独立于 state["gold"] 严守 PROP-02。
    """
    if arch_key != "store" or rem_wk_slots <= 0 or unit_ev <= 0.0:
        return 0.0
    c = max(0, int(work_cnt))
    if c >= 5:
        return 0.0
    n = int(rem_wk_slots)
    p = 0.65
    q = 1.0 - p

    def _binom_tail(need_k: int) -> float:
        if need_k <= 0:
            return 1.0
        if need_k > n:
            return 0.0
        return sum(math.comb(n, k) * (p ** k) * (q ** (n - k)) for k in range(need_k, n + 1))

    exp_gold = 0.0
    if c < 2:
        exp_gold += 42.0 * _binom_tail(2 - c)
    exp_gold += 38.0 * _binom_tail(5 - c)
    return round(exp_gold * 0.80 * float(unit_ev), 1)


def get_blizzard_blind_gasha_stat_mults(state: dict) -> dict[int, float]:
    """
    计算雪原周日盲盒 1~4 档扭蛋的纯属性缩放因子（老剧本 ch5 或 gasha_ppa 为空时恒返 1.0，零漂移）：
    - 保守按盲盒池中受 gasha_ppa 加成的纯属性蛋占比 0.80 折算，仅乘纯属性期望基数；
    - 严禁放大 high_roll 长期 Buff 溢价、#82/30052 笔记彩蛋与队友保险分。
    """
    if not isinstance(state, dict) or not is_blizzard_chapter(state):
        return {1: 1.0, 2: 1.0, 3: 1.0, 4: 1.0}
    g_ppa_map = state.get("gasha_ppa") or {}
    if not g_ppa_map:
        return {1: 1.0, 2: 1.0, 3: 1.0, 4: 1.0}
    out: dict[int, float] = {}
    for tier_k in (1, 2, 3, 4):
        raw_v = g_ppa_map.get(tier_k)
        if raw_v is None:
            raw_v = g_ppa_map.get(str(tier_k), 0)
        ppa_pct = max(0, int(raw_v or 0))
        out[tier_k] = 1.0 + 0.80 * (ppa_pct / 100.0)
    return out


def lua_table_sort(items: list, key) -> list:
    """
    严格复现 Lua 5.1~5.4 / LuaJIT (`ltablib.c:auxsort`) 的原生不稳定快排行为（`n < 100` 确定性分支）。
    背景（2026-11-16 ~ 2026-12-03 共 5 组实机截图 + 日志交叉验证）：
      客户端 `mini_game_choose_view.lua` 直接调用 `table.sort(list, function(a, b) return a.diff < b.diff end)`，
      不带二级平手键；三元数组在 `[H1, H2, L]` 或 `[H, L1, L2]`（即 `a[3] < a[1]`）时首步会直接交换 `a[1]` 与 `a[3]`，
      从而把两个同档平手项的相对顺序翻转，而 `[L, H1, H2]` 等其余排列则保持原序。
    """
    arr = list(items)
    n = len(arr)
    if n <= 1:
        return arr

    def _auxsort(lo: int, up: int) -> None:
        while lo < up:
            # 1) 比较首尾：a[up] < a[lo] 则交换
            if key(arr[up]) < key(arr[lo]):
                arr[lo], arr[up] = arr[up], arr[lo]
            if up - lo == 1:
                return
            # 2) 中点三数取中：p = (lo + up) // 2（与 1-based 下标严格等价）
            p = (lo + up) // 2
            if key(arr[p]) < key(arr[lo]):
                arr[p], arr[lo] = arr[lo], arr[p]
            elif key(arr[up]) < key(arr[p]):
                arr[p], arr[up] = arr[up], arr[p]
            if up - lo == 2:
                return
            # 3) n >= 4 时的标准 Hoare 划分（pivot 暂存至 up - 1）
            pivot_key = key(arr[p])
            arr[p], arr[up - 1] = arr[up - 1], arr[p]
            i = lo
            j = up - 1
            while True:
                i += 1
                while i < up - 1 and key(arr[i]) < pivot_key:
                    i += 1
                j -= 1
                while j > lo and pivot_key < key(arr[j]):
                    j -= 1
                if j < i:
                    arr[i], arr[up - 1] = arr[up - 1], arr[i]
                    p = i
                    break
                arr[i], arr[j] = arr[j], arr[i]
            if p - lo < up - p:
                _auxsort(lo, p - 1)
                lo = p + 1
            else:
                _auxsort(p + 1, up)
                up = p - 1

    _auxsort(0, n - 1)
    return arr


def sort_minigames_for_ui(minigames: list[dict]) -> list[dict]:
    """
    按游戏客户端 `mini_game_choose_view.lua` 的真实屏幕排布（左 → 右）重排 `games_list`。
    5 组实机铁证（含 {3, 12, 36} 不可传递环 `3 ≺ 12 ≺ 36 ≺ 3`，数学证明绝非静态二级键排序）：
      - 2026-11-16: [36(100), 12(100), 32(80)]  → [32, 12, 36]（[H1, H2, L] 首尾交换翻转）
      - 2026-11-17: [35(40),  21(50),  34(30)]  → [34, 35, 21]
      - 2026-12-01: [11(65),  19(45),  3(85)]   → [19, 11, 3]
      - 2026-12-02: [12(100), 3(100),  31(60)]  → [31, 3, 12]（[H1, H2, L] 首尾交换翻转）
      - 2026-12-03: [10(60),  36(100), 3(100)]  → [10, 36, 3]（[L, H1, H2] 不交换保原序）
    """
    raw_order = sorted(minigames or (), key=lambda m: int(m.get("idx", 0)))
    return lua_table_sort(
        raw_order,
        key=lambda m: (
            int(m.get("price", 0)),
            int(MINIGAME_CFG_CATALOG.get(int(m["game_id"]), {}).get("base_gain", 0)),
        ),
    )


def format_gasha_weights_summary(state: Optional[dict]) -> str:
    """将实时扭蛋池档位权重（蓝/紫/金/彩）格式化为紧凑单行摘要，供 HUD 卡片与顶栏实时展示。"""
    w = (state or {}).get("gasha_weights") or {}
    if not isinstance(w, dict) or not w:
        return ""
    vals = [int(w.get(k, w.get(str(k), 0)) or 0) for k in (1, 2, 3, 4)]
    tot = sum(vals)
    if tot <= 0:
        return ""
    if 95 <= tot <= 105:
        return f"蓝{vals[0]}/紫{vals[1]}/金{vals[2]}/彩{vals[3]}"
    pcts = [int(round(v * 100.0 / tot)) for v in vals]
    return f"蓝{pcts[0]}%/紫{pcts[1]}%/金{pcts[2]}%/彩{pcts[3]}%"


def is_match_day_round(state: Optional[dict] = None, exp_round: Optional[int] = None) -> bool:
    """
    判定当前是否处于比赛日（当天无常规训练，按回合倒计时的商店持续 Buff 赛前买入会空转 1 天）：
    - state['round_type'] == 3 直接认定为比赛日；
    - 老剧本 ch5：第 2/3/5/6 周周一 (R08/R15/R29/R36) 及第 7 周 R43/R45/R47/R49+；
    - 雪原剧本：R8/R36 为暴风雪+训练日（非比赛日！），比赛日为 R15/R29 + ch7 终战 R43 / ch6 决赛 R43/R45/R47/R49+。
    """
    st = state if isinstance(state, dict) else {}
    if int(st.get("round_type", 0) or 0) == 3:
        return True
    er = int(exp_round if exp_round is not None else (st.get("exp_round", 0) or 0))
    if er <= 0:
        return False
    if is_blizzard_chapter(st):
        cid = int(st.get("chapter_cfg_id", 7) or 7)
        if cid == 7:
            return er >= 43 or er in (15, 29)
        return er >= 49 or er in (15, 29, 43, 45, 47)
    return er >= 49 or er in (8, 15, 29, 36, 43, 45, 47)


def count_training_days_in_window(
    exp_round: int,
    duration_days: int,
    has_sat_train: bool = False,
    *,
    state: Optional[dict] = None,
) -> int:
    """
    计算在当前阶段回合 exp_round 买入持续 duration_days 天的商店 Buff 道具，
    实际能覆盖多少个真正的训练回合（区分 ch5 与雪原 ch7/ch6 的 R8/R36 训练日与 ch7 R43 终局）。
    """
    if exp_round <= 0:
        return min(3, duration_days)
    if state is not None and is_blizzard_chapter(state):
        cid = int(state.get("chapter_cfg_id", 7) or 7)
        wd_set = set(BLIZZARD_WEEKDAY_TRAIN_ROUNDS_CH6 if cid == 6 else BLIZZARD_WEEKDAY_TRAIN_ROUNDS_CH7)
        sat_set = set(BLIZZARD_SAT_ROUNDS_CH6 if cid == 6 else BLIZZARD_SAT_ROUNDS_CH7)
        end_r = 43 if cid == 7 else 50
        cnt = 0
        for r in range(exp_round, min(end_r, exp_round + duration_days)):
            if r in wd_set:
                cnt += 1
            elif has_sat_train and r in sat_set:
                cnt += 1
        return cnt
    cnt = 0
    for r in range(exp_round, min(50, exp_round + duration_days)):
        if r <= 42:
            day_idx = (r - 1) % 7  # 0=周一, 1=周二, 2=周三, 3=周四, 4=周五, 5=周六, 6=周日
            if day_idx in (1, 2, 3, 4) or r in (1, 22):
                cnt += 1
            elif has_sat_train and day_idx == 5:
                cnt += 1
        else:
            if r in (44, 46) or (has_sat_train and r == 48):
                cnt += 1
    return cnt


def get_crit_ready_equipment_count(state: dict) -> tuple[int, int]:
    """
    统计当前携带的「可暴击器材」中已达暴击门槛（熟练度 >= 70）的张数，以及已识别到的可暴击器材总数。
    返回 (crit_ready_cnt, tracked_cnt)。
    """
    sup_trammel = state.get("supactor_trammel") or {}
    if sup_trammel:
        tracked = [
            int(v)
            for cfg_id, v in sup_trammel.items()
            if not is_non_crit_equip(int(cfg_id), state)
        ]
        return sum(1 for v in tracked if v >= 70), len(tracked)

    card_trammel = state.get("supactor_card_trammel") or {}
    card_to_cfg = state.get("supactor_card_to_cfg") or {}
    tracked = []
    for cid, v in card_trammel.items():
        cfg_id = int(card_to_cfg.get(cid, cid))
        if not is_non_crit_equip(cfg_id, state):
            tracked.append(int(v))
    return sum(1 for v in tracked if v >= 70), len(tracked)


def compact_potion_pair_short_name(name_a: str, name_b: str) -> str:
    """将两瓶不同回体药拼接为清晰原名组合（用 `/` 分隔，保留游戏内完整原名与 `+`/`++` 后缀，杜绝 `+` 号粘连）。"""
    a = clean_store_item_display_name(name_a)
    b = clean_store_item_display_name(name_b)
    return f"{a} / {b}" if (a and b) else (a or b)
