#!/usr/bin/env python3
"""
ev/shop_core.py — 商店规则原语：白神免费品、日向返现、岚山补货、升级药水限购、缓领礼与单品估值（DAG L4）。
"""

from __future__ import annotations

import re
from typing import Callable, Optional

from coach_catalogs import (
    BLIZZARD_STORE_FREE_GIFT_THRESHOLD,
    BLIZZARD_STORE_ITEM_CATALOG,
    STAT_NAMES,
    STORE_ITEM_CATALOG,
    apply_blizzard_ppa,
    calc_blizzard_store_boosted,
    get_char_rec_stats,
)
from edu_state_machine import get_ps_max, infer_exp_round, is_blizzard_chapter

from .constants import (
    ARASHIYAMA_RESTOCK_MAX_PER_SHOP,
    BLIZZARD_BOSS_GOLD_GIFT_IDS,
    SHIRAKAMI_FREE_ITEM_IDS,
    SHIRAKAMI_GOLD_GIFT_GOLD,
    SHIRAKAMI_GOLD_GIFT_IDS,
    SHIRAKAMI_NOTE_IDS,
    SHIRAKAMI_SPECIAL_DRINK_PS,
    SHIRAKAMI_SUPER_DRINK_PS,
    SHIRAKAMI_TRAINING_MANUAL_IDS,
    STAMINA_BUY_KINDS,
    UPGRADEABLE_STAMINA_ITEM_IDS,
)
from .primitives import (
    calc_gasha_ps_cap_bonus,
    calc_raw_cap_headroom,
    calc_stat_gain_ev,
    calc_wish_accumulate_action_bonus,
    classify_store_stat_tier,
    clean_store_item_display_name,
    count_maxed_crit_cards,
    count_training_days_in_window,
    get_blizzard_store_eff_ppa,
    get_blizzard_store_ppa_parts,
    get_crit_ready_equipment_count,
    get_remaining_trains,
    get_store_item_meta,
    get_store_potion_effective_ps,
    get_weekday_supply_vps_scale,
    has_doumeki_in_lineup,
    has_pending_blizzard_shop_ppa_growth,
    is_final_clearance_round,
    is_fixed_shop_refresh_weekday,
    is_match_day_round,
    is_non_crit_equip,
    is_ryuguji_650_pre_refresh_eve,
    is_shop_refresh_eve,
    is_store_item_buyable,
    trammel_comp_increment,
)
from .strategy import (
    build_lineup_talent_readers,
    calc_store_lineup_mult,
    fast_strategy_archetype,
    get_default_strategy,
)
from .facility import calc_equip_trammel_option_ev, eval_single_card_trammel_gain_ev
from .stamina import calc_stamina_potential, calc_stamina_potential_delta


def is_shirakami_special_store_item(
    iid: int,
    price: int,
    state: Optional[dict] = None,
    orig_price: Optional[int] = None,
) -> tuple[bool, bool]:
    """
    判定商店货架条目是否为 1045 白神时久 专属特殊商品，返回 `(is_shirakami_special, is_free)`：
    - 核心天赋 0★（characters.json 精确 28 ID：30001..30007 / 30015..30021 / 30029..30035 / 30043..30049）：
      原价 0 金免费强力商品（不占岚山补货槽） -> (True, True)
    - 2★ 心结「超·强力商品」（原价 30 金、占岚山补货槽）：
      * price in (0, 35] 恒为 (True, False)（兼容单测用 30001/30008 + price=30 作 2★ 桩）；
      * 被 2★ 名雪减价或买单减至 price == 0 但不在 0★ 28-ID 池内（如实机 30057）时，精准判为 (True, False)，
        彻底避免与 0★ 免费商品混淆导致 HUD 无限提示领取且漏算岚山补货槽！
    - 若显式传入 orig_price，则按原价 orig_price == 0 判 0★、orig_price > 0 判 2★。
    """
    iid_i = int(iid or 0)
    p_i = int(price or 0)

    def _classify_tier(in_free_pool: bool, max_paid: int) -> tuple[bool, bool]:
        if orig_price is not None:
            op = int(orig_price)
            return True, (op == 0)
        if p_i == 0:
            return True, in_free_pool
        if 0 < p_i <= max_paid:
            return True, False
        return False, False

    # 雪原剧本商店常规商品切为 31xxx，但阵容含 1045 白神时仍照常刷新 30001..30099 专属特供（不含白神则保守静默）
    if isinstance(state, dict) and is_blizzard_chapter(state):
        main_id_b = int(state.get("main_char_id") or 0)
        tm_ids_b = state.get("teammate_char_ids") or []
        has_1045_b = (main_id_b == 1045) or any(int(c or 0) == 1045 for c in tm_ids_b)
        if has_1045_b and 30001 <= iid_i <= 30099:
            return _classify_tier(iid_i in SHIRAKAMI_FREE_ITEM_IDS, 35)
        return False, False
    if 30001 <= iid_i <= 30099:
        return _classify_tier(iid_i in SHIRAKAMI_FREE_ITEM_IDS, 35)
    if isinstance(state, dict) and iid_i not in STORE_ITEM_CATALOG and 30000 <= iid_i <= 39999:
        main_id = int(state.get("main_char_id") or 0)
        tm_ids = state.get("teammate_char_ids") or []
        has_1045 = (main_id == 1045) or any(int(c or 0) == 1045 for c in tm_ids)
        if has_1045:
            return _classify_tier(iid_i in SHIRAKAMI_FREE_ITEM_IDS, 40)
    return False, False


def resolve_shirakami_store_item_name(
    iid: int,
    price: int = 0,
    state: Optional[dict] = None,
    *,
    fallback_free: str = "白神强力商品",
    fallback_paid: str = "白神超强力商品",
) -> str:
    """
    解析 1045 白神时久专属商店商品实锤原名（0★ 四大特供 4/4 全覆盖，2★ 付费组/折0金统一返回白神超强力商品）：
    - 30001..30007 (0 金)：白神的训练手册（双推荐属性，Lv7 +28，吃商店 PPA）
    - 30015..30021 (0 金)：白神的馈赠（零用钱，Lv7 基数 +84 金，吃物超所值 eff66，雪原留至刷店前最后窗口同买）
    - 30029..30035 (0 金)：白神的笔记（随机属性，Lv7 +55，吃商店 PPA）
    - 30043..30049 (0 金)：白神特制饮料（纯回体，Lv1 +50 ~ Lv7 +70 精力，不吃 PPA，受防溢体限购保护）
    - 30063 (2★ 原价 30 金，名雪可减至 0 金)：超·白神特制饮料（纯回体 +70 精力，不吃 PPA，占岚山补货槽）
    - 非 0★ 池内其余 ID（如 2★ 30057/30059 即使被名雪减至 0 金）或付费项统一返回 fallback_paid（白神超强力商品）。
    """
    iid_i = int(iid or 0)
    p_i = int(price or 0)
    if iid_i in SHIRAKAMI_SUPER_DRINK_PS:
        return "超·白神特制饮料"
    if p_i == 0 and iid_i in SHIRAKAMI_FREE_ITEM_IDS:
        if iid_i in SHIRAKAMI_TRAINING_MANUAL_IDS:
            return "白神的训练手册"
        if iid_i in SHIRAKAMI_GOLD_GIFT_IDS:
            return "白神的馈赠"
        if iid_i in SHIRAKAMI_NOTE_IDS:
            return "白神的笔记"
        if iid_i in SHIRAKAMI_SPECIAL_DRINK_PS:
            return "白神特制饮料"
        return fallback_free
    return fallback_paid


def get_stamina_potion_meta(iid: int, price: int, state: Optional[dict] = None) -> Optional[dict]:
    """统一解析常规补体药、白神 0★ 特制饮料 (30043..30049) 与 2★ 超·白神特制饮料 (30063) 的回体元数据，供平日急救与周末 DP 同源复用。"""
    iid_i = int(iid or 0)
    price_i = int(price or 0)
    st = state if isinstance(state, dict) else {}
    is_shira_sp, is_shira_free = is_shirakami_special_store_item(iid_i, price_i, st)
    if is_shira_free and iid_i in SHIRAKAMI_SPECIAL_DRINK_PS:
        ps_v = SHIRAKAMI_SPECIAL_DRINK_PS[iid_i]
        return {
            "name": "白神特制饮料",
            "cat": "stamina",
            "ps": ps_v,
            "max_ps": ps_v,
            "stat_delta": 0,
            "is_gamble": False,
            "desc": f"白神特制饮料(+{ps_v}精力)",
            "is_shirakami_free": True,
        }
    if is_shira_sp and (not is_shira_free) and iid_i in SHIRAKAMI_SUPER_DRINK_PS:
        ps_v = SHIRAKAMI_SUPER_DRINK_PS[iid_i]
        return {
            "name": "超·白神特制饮料",
            "cat": "stamina",
            "ps": ps_v,
            "max_ps": ps_v,
            "orig_price": 30,
            "stat_delta": 0,
            "is_gamble": False,
            "desc": f"超·白神特制饮料(+{ps_v}精力)",
            "is_shirakami_free": False,
        }
    meta = get_store_item_meta(iid_i, st)
    if meta and str(meta.get("cat") or "") == "stamina":
        return meta
    return None


def calc_free_pure_stamina_qty(it: dict, meta: dict, st: dict) -> int:
    """
    计算 0 金纯回体药（stat_delta == 0，涵盖名雪减至 0 金的常驻货架、龙宫寺买单期与白神特制饮料）
    作为「无条件 0 金免费领」时的推荐领取件数：
    - 非刷店前夜且非买单末日（含非决赛比赛日、常规平日、W1 周末、W2~W6 周六）：一律返回 0，
      把 0 金纯回体药留在货架上当「免费活期体力血库」——避免高体提前喝丢掉后续事件/回体训缓冲、
      撞羽田/清水概率升阶溢体、以及名雪 0 金药提前偷吃岚山 6 槽补货配额；
      真需要补体时（低体救训/翻盘免休息/望月保体线/周末加训防炸）统一由补体药裁决链路按需精准调度；
    - 刷店前夜（R09 / R44 / W2~W6 周日）或龙宫寺买单末日（明天即过期）：
      计入雪原 eff66 真实单瓶回体（赌药按 max_ps 控溢出上限），缺体 >= 8 放行，
      且最多 min(num, max(1, (deficit + 8) // eff_gain)) 不白扔整瓶。
    """
    num = max(0, int(it.get("num", 0) or 0))
    if num <= 0:
        return 0
    ps = int(st.get("ps", 130) or 0)
    ps_cap = get_ps_max(st)
    deficit = ps_cap - ps
    if deficit <= 0:
        return 0
    active_states = st.get("active_states") or set()
    state_rounds = st.get("state_rounds") or {}
    free_spree_last_day = (377 in active_states) and (int(state_rounds.get(377, 1) or 1) <= 1)
    urgent_window = is_shop_refresh_eve(st) or free_spree_last_day
    if not urgent_window:
        return 0
    if deficit < 8:
        return 0
    eff_ps, eff_max = get_store_potion_effective_ps(meta, st)
    eff_gain = max(1, int(eff_max if meta.get("is_gamble") else (eff_ps or eff_max or 20)))
    return min(num, max(1, (deficit + 8) // eff_gain))


def is_blizzard_deferred_free_gift(it: dict, state: Optional[dict] = None) -> bool:
    """
    判定雪原商店 0 金增值赠礼/属性货或未收录 0 金商品当前是否处于「留至刷店前最后窗口吃更高加成后再同买」的延后窗：
    - 覆盖对象（均需雪原剧本、货架可购、0 金）：
      1) 买满赠礼与特殊免费礼（31208 年货福袋 / 31222·31227 买5赠礼 / 31223·31224·31226·31228·31229·31231 补给箱：is_free_gift + uses_store_ppa）；
      2) 名雪减价至 0 金且 cat=='stat' 且 uses_store_ppa 的常规属性货（如 31015 偶然饮料等）；
      3) 白神 0★ 吃商店 PPA 属性组（30001..30007 白神的训练手册、30029..30035 白神的笔记）；
      4) 吃事件加成的 0 金送钱礼（白神 0★ 零用钱组 30015..30021 白神的馈赠 + 雪原 31056/31057 老板的赠礼/赠礼+：
         实机实锤吃「物超所值！」eff66 +12%（31056 实测 50→56，31057 R26 实收 +103）与降旗效果激增，
         不应在每周初刚刷店时提前领，留到刷店前最后窗口与其他道具同买，不受餐车 Lv9 提前解封；
         仅在当前缺钱买急件或会压穿留金底线时，由 pick_blizzard_cash_unlock_gifts 动态按最小量提前解封）；
      5) 目录未收录且非白神专属的任意 0 金新品（如新活动福袋/补给，避免误判为立即必领而错失餐车/事件加成）；
      * 豁免：老剧本 1151/1152 老板的赠礼、纯回体药（另有活期血库规则）、Buff、器材/设施书。
    - 延后窗（非龙宫寺买单末日）：
      * 常规周一～周五（非 R09/R44、非决赛日）、W1 周末 R06/R07（W1 商店跨周末不刷新，R08 暴风雪送建材后 R09 才刷店），
        以及 W2～W6 周六（商店跨周六➔周日不刷新，无论餐车是否满级均延至周日与常规货架一趟清完；若周六行动缺现金由周末 DP 动态按需解封送钱礼）返回 True；
      * W1 R09 / W2～W6 周日 / W7 R44 / 末周单日周末(R48/R43) / 决赛日 / 买单末日 返回 False，立刻恢复正常领取/速领提示；
      * 常规平日下仅吃餐车 PPA 的属性组在餐车满级时可提前解封，事件送钱礼（30015..30021 / 31056 / 31057）与未收录 0 金新品始终延至刷店前最后窗口。
    """
    st = state if isinstance(state, dict) else {}
    if not is_blizzard_chapter(st) or not is_store_item_buyable(it):
        return False
    price = int(it.get("price", 0) or 0)
    if price != 0:
        return False
    iid = int(it.get("id", 0) or 0)
    meta = get_store_item_meta(iid, st) or {}
    is_shira_sp, is_shira_free = is_shirakami_special_store_item(iid, price, st)
    is_shira_gold_gift = bool(is_shira_free and iid in SHIRAKAMI_GOLD_GIFT_IDS)
    is_boss_gold_gift = iid in BLIZZARD_BOSS_GOLD_GIFT_IDS
    is_event_gold_gift = bool(is_shira_gold_gift or is_boss_gold_gift)
    is_unknown_free = bool(
        not meta
        and not is_shira_sp
        and iid not in (1151, 1152, 31056, 31057)
    )
    is_ppa_free_target = (
        bool(meta.get("is_free_gift") and meta.get("uses_store_ppa"))
        or bool(meta.get("cat") == "stat" and meta.get("uses_store_ppa"))
        or bool(is_shira_free and (iid in SHIRAKAMI_TRAINING_MANUAL_IDS or iid in SHIRAKAMI_NOTE_IDS))
    )
    if not (is_ppa_free_target or is_event_gold_gift or is_unknown_free):
        return False
    active_states = st.get("active_states") or set()
    state_rounds = st.get("state_rounds") or {}
    if (377 in active_states) and (int(state_rounds.get(377, 1) or 1) <= 1):
        return False
    exp_r = infer_exp_round(st)
    round_type = int(st.get("round_type", 1) or 1)
    cid = int(st.get("chapter_cfg_id", 7) or 7)
    if is_fixed_shop_refresh_weekday(exp_r) or is_final_clearance_round(st, exp_r) or is_ryuguji_650_pre_refresh_eve(st, exp_r):
        return False
    # W2~W6 周日 (exp_r=14/21/28/35/42 或 weekend_day==2) 为刷店前最后窗口立刻放开；
    # W1 周末 (R06/R07) 跨周不刷新延至 R09；W2~W6 周六 (weekend_day==1) 跨日不刷店，统一延至周日一趟清完
    if 14 <= exp_r <= 42 and (exp_r - 1) % 7 == 6:
        return False
    if round_type == 2:
        if exp_r in (6, 7):
            return True
        return int(st.get("weekend_day", 1) or 1) != 2
    if is_event_gold_gift or is_unknown_free or (cid == 6 and exp_r in (43, 45, 46, 47)):
        return True
    return has_pending_blizzard_shop_ppa_growth(st)


def resolve_blizzard_item_orig_price(item: Optional[dict], state: Optional[dict] = None) -> Optional[int]:
    """解析雪原商店商品的原价：优先读协议下发的 orig_price，缺失时回落查目录与白神 2★ 30 金原价。"""
    if not isinstance(item, dict):
        return None
    raw_orig = item.get("orig_price")
    if raw_orig is None:
        raw_orig = item.get("origin_price")
    if raw_orig is not None:
        try:
            return int(raw_orig)
        except (TypeError, ValueError):
            pass
    iid = int(item.get("id", 0) or 0)
    meta = BLIZZARD_STORE_ITEM_CATALOG.get(iid)
    if meta is not None and meta.get("orig_price") is not None:
        return int(meta["orig_price"])
    if isinstance(state, dict) and 30001 <= iid <= 30099:
        price = int(item.get("price", 0) or 0)
        is_shira_sp, is_shira_free = is_shirakami_special_store_item(iid, price, state)
        if is_shira_sp:
            return 0 if is_shira_free else 30
    return None


def is_blizzard_item_restockable(item: Optional[dict], state: Optional[dict] = None) -> bool:
    """
    岚山吟子补货资格严格按原价 orig_price > 0 判定：
    - 兼容 2★ 白神原价 30 金被 2★ 名雪减至 0 金（如 30057 协议未下发 orig_price）仍合法触发补货；
    - 31056/31057/31222 与白神 0★ 免费 28 ID 原价 0 严格返回 False；
    - 未知 31xxx 未带 orig_price 时保守返回 False。
    """
    orig_p = resolve_blizzard_item_orig_price(item, state=state)
    return orig_p is not None and orig_p > 0


def is_store_item_arashiyama_restockable(item: Optional[dict], state: Optional[dict] = None) -> bool:
    """
    判定商品是否可触发 1041 岚山吟子商店补货（严格按原价 orig_price > 0）：
    - 雪原剧本完全委托 is_blizzard_item_restockable（严守未知 31xxx 缺原价保守 False）；
    - 老剧本 ch5 按原价 > 0 或非免费付费目录品（含白神 2★ 30 金特供）判定。
    """
    if not isinstance(item, dict):
        return False
    if is_blizzard_chapter(state):
        return is_blizzard_item_restockable(item, state)
    raw_orig = item.get("orig_price")
    if raw_orig is None:
        raw_orig = item.get("origin_price")
    if raw_orig is not None:
        try:
            return int(raw_orig) > 0
        except (TypeError, ValueError):
            pass
    iid = int(item.get("id", 0) or 0)
    price = int(item.get("price", 0) or 0)
    is_shira_sp, is_shira_free = is_shirakami_special_store_item(iid, price, state)
    if is_shira_sp:
        return not is_shira_free
    meta = STORE_ITEM_CATALOG.get(iid)
    if meta is not None:
        if meta.get("cat") == "free":
            return False
        if meta.get("orig_price") is not None:
            return int(meta["orig_price"]) > 0
        if meta.get("price") is not None:
            return int(meta["price"]) > 0
        return price > 0
    return price > 0


def get_shelf_item_restock_effect_pct(iid: int, state: Optional[dict]) -> int:
    """读取服务端实时下发的单品补货额外加成 restock_effect_pct（如 1★ +15%、2★ +25%/+50%/+75%）。"""
    if not isinstance(state, dict) or iid <= 0:
        return 0
    best_pct = 0
    for it in (state.get("store_items") or []):
        if not isinstance(it, dict):
            continue
        if int(it.get("id", 0) or 0) == iid and is_store_item_buyable(it):
            pct = max(0, int(it.get("restock_effect_pct", 0) or 0))
            if pct > best_pct:
                best_pct = pct
    return best_pct


def get_arashiyama_restock_profile(state: Optional[dict]) -> dict:
    """
    解析 1041 岚山吟子当前商店周期的补货配额与星级档案（未带 1041 时 active=False，零漂移）：
    - 实机 5/5 轮实锤：每次商店刷新全店最多补货 6 次，跨刷店清零；
    - 0★：单品最多补 2 次，75% 概率，+0% 额外加成；
    - 1★【新芽/生长】：每件原价>0商品首购必补，单品最多补 3 次，补货商品 +15%；
    - 2★【滋养】：首购必补，单品最多补 3 次，每次补货叠 +25%（1/2/3 层依次 +25%/+50%/+75%）。
    """
    if not isinstance(state, dict):
        return {
            "active": False,
            "has_hk1": False,
            "has_hk2": False,
            "max_total": ARASHIYAMA_RESTOCK_MAX_PER_SHOP,
            "used_total": 0,
            "rem_total": 0,
            "per_item_cap": 2,
            "first_guaranteed": False,
            "base_prob": 0.75,
            "restock_tbl": {},
        }
    _, lineup_set, _, _has_hk, _, _ = build_lineup_talent_readers(state)
    active = 1041 in lineup_set
    if not active:
        return {
            "active": False,
            "has_hk1": False,
            "has_hk2": False,
            "max_total": ARASHIYAMA_RESTOCK_MAX_PER_SHOP,
            "used_total": 0,
            "rem_total": 0,
            "per_item_cap": 2,
            "first_guaranteed": False,
            "base_prob": 0.75,
            "restock_tbl": {},
        }
    has_hk2 = _has_hk(1041, 2)
    has_hk1 = has_hk2 or _has_hk(1041, 1)
    # 兜底：若协议 team_mate_map 漏下发 5 位心结，结合本局已观测的跨刷店高水位与当前货架 restock_effect_pct 反推星级，
    # 防止跨期刷出新货架（如 R45 终店尚未购买时货架全为 0%）导致 1★/2★ 岚山瞬间失忆退化为 0★
    max_obs_pct = max(0, int(state.get("arashiyama_max_obs_restock_pct", 0) or 0))
    for it in (state.get("store_items") or []):
        if isinstance(it, dict):
            pct = max(0, int(it.get("restock_effect_pct", 0) or 0))
            if pct > max_obs_pct:
                max_obs_pct = pct
    if max_obs_pct >= 25:
        has_hk2 = True
        has_hk1 = True
    elif max_obs_pct >= 15:
        has_hk1 = True

    raw_tbl = state.get("item_restock_tbl") or {}
    restock_tbl: dict[int, int] = {}
    if isinstance(raw_tbl, dict):
        for k, v in raw_tbl.items():
            try:
                ik = int(k)
                iv = max(0, int(v or 0))
                if iv > 0:
                    restock_tbl[ik] = iv
            except (TypeError, ValueError):
                continue
    used_total = sum(restock_tbl.values())
    max_total = ARASHIYAMA_RESTOCK_MAX_PER_SHOP
    rem_total = max(0, max_total - used_total)
    per_item_cap = 3 if has_hk1 else 2
    return {
        "active": True,
        "has_hk1": has_hk1,
        "has_hk2": has_hk2,
        "max_total": max_total,
        "used_total": used_total,
        "rem_total": rem_total,
        "per_item_cap": per_item_cap,
        "first_guaranteed": has_hk1,
        "base_prob": 0.75,
        "restock_tbl": restock_tbl,
    }


def can_item_consume_arashiyama_slot(
    item: Optional[dict],
    state: Optional[dict],
    *,
    profile: Optional[dict] = None,
) -> bool:
    """
    判定在当前 1041 岚山周期内，购买该商品是否真会消耗补货槽：
    必须同时满足 active、全店 rem_total > 0、商品 orig_price > 0 可补货，且单品尚未达补货上限 (cur_r < per_item_cap)。
    """
    if not isinstance(item, dict) or not isinstance(state, dict):
        return False
    prof = profile if profile is not None else get_arashiyama_restock_profile(state)
    if not prof.get("active") or int(prof.get("rem_total", 0) or 0) <= 0:
        return False
    if not is_store_item_arashiyama_restockable(item, state):
        return False
    iid = int(item.get("id", 0) or 0)
    if iid <= 0:
        return False
    per_cap = int(prof.get("per_item_cap", 2) or 2)
    cur_r = int((prof.get("restock_tbl") or {}).get(iid, 0) or 0)
    return cur_r < per_cap


def arashiyama_restock_bonus_pct(restock_step: int, profile: dict) -> int:
    """返回某件商品触发第 restock_step 次补货（1..3）后，该补货份获得的额外属性加成百分比。"""
    step = max(1, min(3, int(restock_step)))
    if profile.get("has_hk2"):
        return min(75, 25 * step)
    if profile.get("has_hk1"):
        return 15
    return 0


def _resolve_shop_stat_dims(meta: Optional[dict], state: Optional[dict]) -> tuple[int, ...]:
    """解析商店属性道具（含带属性体力药）实际作用的属性维度 ID 元组 (101..106)，供破平分与连补触顶快检共用。"""
    if not isinstance(meta, dict):
        return ()
    cat = meta.get("cat")
    if cat == "stamina":
        if float(meta.get("stat_delta", 0) or 0) <= 0.0:
            return ()
        mode_s = str(meta.get("mode") or "rand_1")
        if mode_s == "rec_1":
            rec_stats = tuple(k for k in get_char_rec_stats(state or {}) if 101 <= int(k) <= 106)
            return rec_stats or (101, 102)
        return (101, 102, 103, 104, 105, 106)
    if cat != "stat":
        return ()
    mode = str(meta.get("mode") or "single")
    if mode == "single":
        st_id = int(meta.get("stat", 0) or 0)
        return (st_id,) if 101 <= st_id <= 106 else ()
    if mode in ("all_6", "rand_1"):
        return (101, 102, 103, 104, 105, 106)
    rec_stats = tuple(k for k in get_char_rec_stats(state or {}) if 101 <= int(k) <= 106)
    if mode == "dual_observed":
        obs = tuple(int(x) for x in (meta.get("observed_stats") or ()) if 101 <= int(x) <= 106)
        return obs or rec_stats[:2]
    if mode in ("rec_2", "rec_1"):
        return rec_stats
    return ()


def calc_shop_stat_tie_score(
    iid: int,
    state: Optional[dict],
    *,
    cur_props: Optional[dict] = None,
) -> float:
    """
    同价同 EV 商店属性书破平分（仅严格作为 EV/花费平手后的次级破平，绝不产生任何 EV 漂移）：
    1. 第一优先：距离属性上限的绝对可吸收原始容量 `calc_raw_cap_headroom(cur_v, max_v)` 更大
       （同等当前属性下即优先上限 `prop_max` 更高，最大限度防高练度局后续训练/连补撞墙）；
    2. 第二优先：角色推荐属性 `rec_stats`；
    3. 第三优先：属性上限 `max_v` 更高兜底。
    非属性道具返回 0.0；多维道具按涉及维度取均值，支持组合背包直接线性累加。
    """
    if not isinstance(state, dict):
        return 0.0
    meta = get_store_item_meta(int(iid), state)
    dims = _resolve_shop_stat_dims(meta, state)
    if not dims:
        return 0.0
    props = cur_props if cur_props is not None else (state.get("props") or {})
    prop_max = state.get("prop_max") or {}
    rec_set = set(get_char_rec_stats(state))
    tot = 0.0
    for k in dims:
        cur_v = int(props.get(k, 200))
        max_v = int(prop_max.get(k, 1600))
        headroom = float(calc_raw_cap_headroom(cur_v, max_v))
        rec_b = 100.0 if k in rec_set else 0.0
        tot += headroom * 1000.0 + rec_b + float(max_v) * 0.01
    return round(tot / float(len(dims)), 2)


def sim_arashiyama_restock_step_evs(
    iid: int,
    raw_base_ev: float,
    cur_r: int,
    max_steps: int,
    stock_bought: int,
    prof: dict,
    state: dict,
    *,
    strategy: Optional[dict] = None,
    cur_props: Optional[dict] = None,
    is_final: bool = False,
    obs_pct: int = 0,
    cur_unit_ev: Optional[float] = None,
) -> list[float]:
    """
    估算岚山连补未来 1..max_steps 份的单份期望 EV：
    - 雪原 `uses_store_ppa` 商品的岚山补货加成（1★ +15%、2★ +25%/+50%/+75%）与 `store_ppa + eff66`
      严格按整数加算（`calc_blizzard_store_boosted`），直接按真实加算倍率缩放，避免将已补货商品
      按乘算误除导致单槽 EV 虚低、刚补完就被未补同款反超踢飞；
    - 若全涉及维度在吃满货架库存 + 全部未来补货后仍远未进入近顶区 (<91% 上限)，
      走 O(1) 快速路径直接返回缩放结果；
    - 一旦可能逼近 92% 近顶衰减区或撞穿 prop_max，逐份推进 sim_p 并以
      `cap_keep_ratio = step_phys / uncapped_phys` 精确扣除撞顶溢出与近顶衰减，
      防止把 2★ 岚山补货槽浪费给买完 1~2 本就会顶穿上限的维度。
    """
    meta = get_store_item_meta(int(iid), state) if isinstance(state, dict) else None
    base_ppa_pct, eff66_pct = (0, 0)
    base_gain = 0
    uses_additive_blz = False
    is_stamina_stat = False
    if isinstance(meta, dict):
        raw_g_m = meta.get("gain")
        per_s_m = meta.get("per_stat")
        if raw_g_m is not None or per_s_m is not None:
            mode = str(meta.get("mode") or "single")
            base_gain = int(
                per_s_m
                if (mode in ("all_6", "rec_2", "dual_observed") and per_s_m is not None)
                else (raw_g_m if raw_g_m is not None else (per_s_m or 20))
            )
        elif meta.get("cat") == "stamina" and float(meta.get("stat_delta", 0) or 0) > 0.0:
            is_stamina_stat = True
            base_gain = int(round(float(meta.get("stat_delta", 0) or 0)))
        if isinstance(state, dict) and is_blizzard_chapter(state) and meta.get("uses_store_ppa"):
            default_bucket = 3 if is_stamina_stat else 2
            ppa_bucket = int(meta.get("ppa_bucket", default_bucket) or default_bucket)
            base_ppa_pct, eff66_pct = get_blizzard_store_ppa_parts(state, ppa_bucket)
            if base_gain > 0 and cur_unit_ev is not None and float(cur_unit_ev) > 0.0:
                uses_additive_blz = True

    if uses_additive_blz:
        cur_boosted = calc_blizzard_store_boosted(
            base_gain, base_ppa_pct, eff66_pct=eff66_pct, extra_pct=max(0, int(obs_pct or 0))
        )
        if cur_boosted > 0:
            linear_evs = [
                float(cur_unit_ev)
                * (
                    float(
                        calc_blizzard_store_boosted(
                            base_gain,
                            base_ppa_pct,
                            eff66_pct=eff66_pct,
                            extra_pct=arashiyama_restock_bonus_pct(cur_r + s, prof),
                        )
                    )
                    / float(cur_boosted)
                )
                for s in range(1, max_steps + 1)
            ]
        else:
            linear_evs = [
                raw_base_ev * (1.0 + arashiyama_restock_bonus_pct(cur_r + s, prof) / 100.0)
                for s in range(1, max_steps + 1)
            ]
    else:
        linear_evs = [
            raw_base_ev * (1.0 + arashiyama_restock_bonus_pct(cur_r + s, prof) / 100.0)
            for s in range(1, max_steps + 1)
        ]
    if max_steps <= 0 or raw_base_ev <= 0.0 or not isinstance(state, dict):
        return linear_evs
    dims = _resolve_shop_stat_dims(meta, state)
    if not dims:
        return linear_evs
    props_in = cur_props if cur_props is not None else (state.get("props") or {})
    prop_max = state.get("prop_max") or {}
    if not props_in or not prop_max:
        return linear_evs
    if base_gain <= 0:
        return linear_evs

    max_b_pct = arashiyama_restock_bonus_pct(cur_r + max_steps, prof)
    tot_max_pct = base_ppa_pct + eff66_pct + max_b_pct
    max_step_gain = (
        calc_blizzard_store_boosted(base_gain, base_ppa_pct, eff66_pct=eff66_pct, extra_pct=max_b_pct)
        if tot_max_pct > 0
        else base_gain
    )
    stk_cnt = max(1, int(stock_bought))
    worst_add = max_step_gain * (stk_cnt + max_steps)
    if all((int(props_in.get(k, 200)) + worst_add) < int(prop_max.get(k, 1600)) * 0.91 for k in dims):
        return linear_evs

    strat_eff = strategy if strategy is not None else get_default_strategy()
    rem_ov = 0 if is_final else None
    uncapped_max = {k: 99999 for k in range(101, 107)}

    # 先推进已买完的初始货架库存 stk_cnt 份，得到触发第 1 次补货前的真实属性起点
    if is_stamina_stat:
        init_res = eval_final_clearance_stamina_stat_item(
            iid, state, strat_eff, props_in, cnt=stk_cnt
        )
    else:
        init_res = calc_shop_stat_item_ev(
            iid, state, strat_eff, cur_props=props_in, cnt=stk_cnt, rem_trains_override=rem_ov
        )
    sim_p = dict(init_res.get("next_props") or props_in)

    out_evs: list[float] = []
    for s_idx in range(1, max_steps + 1):
        b_pct = arashiyama_restock_bonus_pct(cur_r + s_idx, prof)
        if is_stamina_stat:
            step_res = eval_final_clearance_stamina_stat_item(
                iid,
                state,
                strat_eff,
                sim_p,
                cnt=1,
                restock_pct_override=b_pct,
            )
        else:
            step_res = calc_shop_stat_item_ev(
                iid,
                state,
                strat_eff,
                cur_props=sim_p,
                cnt=1,
                rem_trains_override=rem_ov,
                restock_pct_override=b_pct,
            )
        step_phys = float(step_res.get("ev", 0.0) or 0.0)
        if step_phys <= 1e-6:
            out_evs.append(0.0)
            continue
        if is_stamina_stat:
            uncap_res = eval_final_clearance_stamina_stat_item(
                iid,
                state,
                strat_eff,
                sim_p,
                cnt=1,
                restock_pct_override=b_pct,
                prop_max_override=uncapped_max,
            )
        else:
            uncap_res = calc_shop_stat_item_ev(
                iid,
                state,
                strat_eff,
                cur_props=sim_p,
                cnt=1,
                rem_trains_override=rem_ov,
                restock_pct_override=b_pct,
                prop_max_override=uncapped_max,
            )
        uncap_phys = float(uncap_res.get("ev", 0.0) or 0.0)
        cap_keep_ratio = min(1.0, step_phys / uncap_phys) if uncap_phys > 1e-6 else 1.0
        out_evs.append(linear_evs[s_idx - 1] * cap_keep_ratio)
        sim_p = dict(step_res.get("next_props") or sim_p)
    return out_evs


def calc_shop_bond_effect_pct(
    iid: int,
    state: Optional[dict],
    *,
    include_shelf_restock: bool = True,
    _lineup_readers: Optional[tuple] = None,
) -> int:
    """
    计算商店器材手册（cat=='bond'）实际生效的商品效果百分比（effect_type=66，不含 store_ppa）：
    - 实机 3 份日志零误差铁锤：store_ppa（餐车/营舍/雪灯祭属性桶）严格不作用于 bond 手册；
    - 实机 R21 31044(+15) 羽田升阶(20) × 2★羽田心结 1011012(+5%) = floor(20*1.05) = +21 熟零误差验证
      effect_type=66 商店商品效果乘区（物超所值+12% / 羽田2★+5% / 白神1★+20%[消费>=300] / 洺瑶2★+8% / SR2★+3%）
      直接作用于升阶后的手册熟练度；
    - 货架已实时观测到的 restock_effect_pct 仅在 include_shelf_restock=True 时计入，未来未生成补货副本保守按 0 计。
    """
    if not isinstance(state, dict):
        return 0
    pct = 0
    if is_blizzard_chapter(state):
        pct += max(0, int(state.get("store_extra_effect_pct", 0) or 0))
    _, lineup_b, _, _has_hk_b, _, _ = (
        _lineup_readers if _lineup_readers is not None else build_lineup_talent_readers(state)
    )
    if 1011 in lineup_b and _has_hk_b(1011, 2):
        pct += 5
    if 1045 in lineup_b and _has_hk_b(1045, 1):
        if int(state.get("store_spent_gold", 0) or 0) >= 300:
            pct += 20
    if 1006 in lineup_b and _has_hk_b(1006, 2):
        pct += 8
    for sr_cid in (1010, 1023, 1026, 1040):
        if sr_cid in lineup_b and _has_hk_b(sr_cid, 2):
            pct += 3
    if include_shelf_restock and iid > 0:
        pct += get_shelf_item_restock_effect_pct(int(iid), state)
    return max(0, pct)


def get_shop_bond_gain_branches(
    iid: int,
    state: Optional[dict],
    *,
    include_shelf_restock: bool = True,
) -> tuple[int, int, float]:
    """
    返回单本器材手册的真实熟练度增益双分支 `(g_base_eff, g_up_eff, p_upgrade)`：
    - 1011 羽田（全品质，2★金品+10%）与 1023 清水（蓝/紫+5/+10）互斥取大；
    - 升阶后统一乘 effect_type=66 商品效果百分比并向下取整（floor(g * (100 + eff_pct) // 100)）。
    """
    meta = get_store_item_meta(int(iid), state) or {}
    base_gain = max(1, int(meta.get("trammel_gain", 5) or 5))
    p_bond_upgrade = 0.0
    readers = build_lineup_talent_readers(state) if isinstance(state, dict) else None
    if readers is not None and base_gain in (5, 10, 15):
        _, lineup_b, _lv5_b, _has_hk_b, _role_scale_b, _ = readers
        p_h_b = (0.55 + 0.025 * (_lv5_b(1011) - 1)) * _role_scale_b(1011) if 1011 in lineup_b else 0.0
        if p_h_b > 0.0 and base_gain >= 15 and _has_hk_b(1011, 2):
            p_h_b = min(1.0, p_h_b + 0.10)
        p_s_b = (
            (0.40 + 0.025 * (_lv5_b(1023) - 1)) * _role_scale_b(1023)
            if (1023 in lineup_b and base_gain <= 10)
            else 0.0
        )
        p_bond_upgrade = min(1.0, max(p_h_b, p_s_b))

    eff_pct = calc_shop_bond_effect_pct(
        int(iid), state, include_shelf_restock=include_shelf_restock, _lineup_readers=readers
    )
    g_base_eff = (base_gain * (100 + eff_pct)) // 100 if eff_pct > 0 else base_gain
    if p_bond_upgrade > 0.0:
        up_raw = base_gain + 5
        g_up_eff = (up_raw * (100 + eff_pct)) // 100 if eff_pct > 0 else up_raw
    else:
        g_up_eff = g_base_eff
    return g_base_eff, g_up_eff, p_bond_upgrade


def advance_bond_trammel_dist(
    dist: list[tuple[float, dict]],
    g_base: int,
    g_up: int,
    p_up: float,
) -> list[tuple[float, dict]]:
    """按 1 本手册的 `(g_base, g_up, p_up)` 精确推进熟度概率分布并自动合并同态。"""
    if not dist:
        return []
    merged: dict[tuple[tuple, ...], tuple[float, dict]] = {}
    branches = (
        [(1.0 - p_up, g_base), (p_up, g_up)]
        if (p_up > 1e-9 and g_up != g_base)
        else [(1.0, g_base)]
    )
    for pr_0, tm in dist:
        if pr_0 <= 1e-9:
            continue
        for pr_b, g_v in branches:
            if pr_b <= 1e-9:
                continue
            nxt_tm = {k: min(100, int(v or 0) + g_v) for k, v in tm.items()}
            ck = tuple(sorted(nxt_tm.items()))
            prev = merged.get(ck)
            if prev is None:
                merged[ck] = (pr_0 * pr_b, nxt_tm)
            else:
                merged[ck] = (prev[0] + pr_0 * pr_b, prev[1])
    return list(merged.values())


def sim_arashiyama_bond_restock_step_evs(
    iid: int,
    price: int,
    init_count: int,
    max_steps: int,
    state: dict,
    *,
    trammel_override: Optional[dict] = None,
    strategy: Optional[dict] = None,
    start_dist: Optional[list[tuple[float, dict]]] = None,
) -> list[float]:
    """
    精确 2-分支递推岚山补货出的第 1..max_steps 本器材手册（cat=='bond'）的期望单份 EV：
    - 起点先推进货架已购 init_count 本（或复用外部合并后的 start_dist），考虑羽田/清水升阶双分支与满 100 溢出截断；
    - 未来未生成的补货副本保守不猜测 1★/2★ 岚山 restock_effect_pct（include_shelf_restock=False），仅计实锤 eff66 与升阶；
    - 当全队熟练度已满时后续阶自然归零，绝不虚高连补收益。
    """
    if max_steps <= 0 or not isinstance(state, dict):
        return []
    if get_remaining_trains(state) <= 0:
        return [0.0] * max_steps

    g_base_now, g_up_now, p_up_now = get_shop_bond_gain_branches(iid, state, include_shelf_restock=True)
    g_base_fut, g_up_fut, p_up_fut = get_shop_bond_gain_branches(iid, state, include_shelf_restock=False)

    if start_dist is not None:
        dist = [(float(pr), dict(tm)) for pr, tm in start_dist if pr > 1e-9]
    else:
        raw_map = trammel_override if trammel_override is not None else (
            state.get("supactor_trammel") or state.get("supactor_card_trammel") or {}
        )
        if not raw_map:
            # 无详细卡熟表时退化为保守衰减估值
            base_once = float(
                calc_shop_bond_item_ev(
                    iid, price, state, strategy=strategy, include_shelf_restock=False
                ).get("ev", 0.0)
                or 0.0
            )
            return [round(base_once * (0.65 ** (init_count + s - 1)), 1) for s in range(1, max_steps + 1)]
        dist = [(1.0, {k: min(100, max(0, int(v or 0))) for k, v in raw_map.items()})]

    for c_idx in range(max(0, int(init_count or 0))):
        if c_idx == 0:
            dist = advance_bond_trammel_dist(dist, g_base_now, g_up_now, p_up_now)
        else:
            dist = advance_bond_trammel_dist(dist, g_base_fut, g_up_fut, p_up_fut)

    out_evs: list[float] = []
    ev_cache: dict[tuple[tuple, ...], float] = {}
    for _ in range(max_steps):
        exp_ev = 0.0
        any_unmaxed = False
        for pr, tm in dist:
            if pr <= 1e-9 or all(int(v) >= 100 for v in tm.values()):
                continue
            any_unmaxed = True
            ck = tuple(sorted(tm.items()))
            ev_v = ev_cache.get(ck)
            if ev_v is None:
                ev_v = float(
                    calc_shop_bond_item_ev(
                        iid,
                        price,
                        state,
                        trammel_override=tm,
                        strategy=strategy,
                        include_shelf_restock=False,
                    ).get("ev", 0.0)
                    or 0.0
                )
                ev_cache[ck] = ev_v
            exp_ev += pr * ev_v
        out_evs.append(round(exp_ev, 2))
        if not any_unmaxed or exp_ev <= 1e-6:
            while len(out_evs) < max_steps:
                out_evs.append(0.0)
            break
        dist = advance_bond_trammel_dist(dist, g_base_fut, g_up_fut, p_up_fut)
    return out_evs


def get_arashiyama_stat_chain_steps(
    iid: int,
    price: int,
    base_unit_ev: float,
    avail_budget: int,
    state: dict,
    *,
    profile: Optional[dict] = None,
    stock_num: int = 1,
    strategy: Optional[dict] = None,
    cur_props: Optional[dict] = None,
    is_final: bool = False,
    step_evs_cache: Optional[dict] = None,
) -> tuple[tuple[float, float], ...]:
    """返回属性类岚山连补的 (surv_prob, step_ev) 序列，供热路径零开销按不同金价重评。"""
    prof = profile if profile is not None else get_arashiyama_restock_profile(state)
    if not prof.get("active") or base_unit_ev <= 0.0:
        return ()
    rem_slots = int(prof["rem_total"])
    cur_r = int(prof["restock_tbl"].get(int(iid), 0))
    rem_item_slots = min(rem_slots, max(0, int(prof["per_item_cap"]) - cur_r))
    if rem_item_slots <= 0:
        return ()
    p_i = max(0, int(price))
    if avail_budget < p_i:
        return ()
    rem_after_first = max(0, int(avail_budget) - p_i)
    max_affordable_extra = rem_item_slots if p_i == 0 else min(rem_item_slots, rem_after_first // p_i)
    if max_affordable_extra <= 0:
        return ()
    if step_evs_cache is not None:
        obs_k = ("__obs_pct__", int(iid))
        obs_pct = step_evs_cache.get(obs_k)
        if obs_pct is None:
            obs_pct = get_shelf_item_restock_effect_pct(int(iid), state)
            step_evs_cache[obs_k] = obs_pct
    else:
        obs_pct = get_shelf_item_restock_effect_pct(int(iid), state)
    stk = max(1, int(stock_num))
    base_p = float(prof["base_prob"])
    first_guar = bool(prof["first_guaranteed"])
    cache_key = (
        "stat",
        int(iid),
        p_i,
        float(base_unit_ev),
        cur_r,
        max_affordable_extra,
        stk,
        obs_pct,
        bool(is_final),
    )
    if step_evs_cache is not None:
        steps_ck = ("__steps__", cache_key)
        cached_seq = step_evs_cache.get(steps_ck)
        if cached_seq is not None:
            return cached_seq
        step_evs = step_evs_cache.get(cache_key)
    else:
        step_evs = None
    if step_evs is None:
        raw_base_ev = base_unit_ev / (1.0 + obs_pct / 100.0) if obs_pct > 0 else base_unit_ev
        step_evs = sim_arashiyama_restock_step_evs(
            iid,
            raw_base_ev,
            cur_r,
            max_affordable_extra,
            stk,
            prof,
            state,
            strategy=strategy,
            cur_props=cur_props,
            is_final=is_final,
            obs_pct=obs_pct,
            cur_unit_ev=base_unit_ev,
        )
        if step_evs_cache is not None:
            step_evs_cache[cache_key] = step_evs
    surv_prob = 1.0
    tmp_seq: list[tuple[float, float]] = []
    for step_idx in range(1, max_affordable_extra + 1):
        target_r = cur_r + step_idx
        if target_r == 1 and first_guar:
            p_step = 1.0
        elif step_idx == 1 and stk > 1:
            p_step = 1.0 - ((1.0 - base_p) ** stk)
        else:
            p_step = base_p
        surv_prob *= p_step
        tmp_seq.append((surv_prob, step_evs[step_idx - 1]))
    steps_seq = tuple(tmp_seq)
    if step_evs_cache is not None:
        step_evs_cache[("__steps__", cache_key)] = steps_seq
    return steps_seq


def calc_arashiyama_item_chain_metrics(
    iid: int,
    price: int,
    base_unit_ev: float,
    avail_budget: int,
    gold_unit_opp: float,
    state: dict,
    *,
    profile: Optional[dict] = None,
    cur_restocked: Optional[int] = None,
    rem_total: Optional[int] = None,
    is_restockable: bool = True,
    stock_num: int = 1,
    is_stat_like: bool = True,
    strategy: Optional[dict] = None,
    cur_props: Optional[dict] = None,
    is_final: bool = False,
    item_cat: str = "",
    trammel_override: Optional[dict] = None,
    step_evs_cache: Optional[dict] = None,
) -> dict:
    """
    估算在当前余额 avail_budget 与剩余全店补货槽 rem_total 下，优先连买商品 iid 的岚山补货期望变现指标：
    - 仅当买完当前库存后仍有预算买下补货出来的额外份、且该额外份边际净赚 > 0 时，补货槽才计入正变现；
    - 2★ 岚山连续补货 1/2/3 次自动叠算 +25%/+50%/+75% 加成，天然鼓励集中把高单件 EV 大件连补叠满；
    - 同样支持 cat=='bond' 器材手册沿熟练度非线性递减连补（早中期低熟连补高收益自然入池竞争槽位，中后期满熟自动归零）；
    - 买不起连补的贵货（如只剩 160 金买 130 金大件）expected_extra_buys=0，避免无脑追贵造成空气库存。
    """
    prof = profile if profile is not None else get_arashiyama_restock_profile(state)
    empty = {
        "can_restock": False,
        "cur_restocked": 0,
        "expected_extra_buys": 0.0,
        "expected_extra_ev": 0.0,
        "expected_extra_net_ev": 0.0,
        "per_slot_net_ev": 0.0,
        "is_stacking": False,
    }
    if not prof.get("active") or not is_restockable:
        return empty

    rem_slots = int(prof["rem_total"] if rem_total is None else rem_total)
    cur_r = int(prof["restock_tbl"].get(int(iid), 0) if cur_restocked is None else cur_restocked)
    per_cap = int(prof["per_item_cap"])
    rem_item_slots = min(rem_slots, max(0, per_cap - cur_r))
    is_bond_chain = (str(item_cat or "") == "bond")
    if step_evs_cache is not None:
        obs_k = ("__obs_pct__", int(iid))
        obs_pct = step_evs_cache.get(obs_k)
        if obs_pct is None:
            obs_pct = get_shelf_item_restock_effect_pct(int(iid), state)
            step_evs_cache[obs_k] = obs_pct
    else:
        obs_pct = get_shelf_item_restock_effect_pct(int(iid), state)
    is_stacking = False if is_bond_chain else bool((prof.get("has_hk2") and (cur_r > 0 or obs_pct > 0)) or obs_pct >= 25)

    if rem_item_slots <= 0 or (not is_stat_like and not is_bond_chain) or base_unit_ev <= 0.0:
        return {
            "can_restock": rem_item_slots > 0,
            "cur_restocked": cur_r,
            "expected_extra_buys": 0.0,
            "expected_extra_ev": 0.0,
            "expected_extra_net_ev": 0.0,
            "per_slot_net_ev": 0.0,
            "is_stacking": is_stacking,
        }

    p_i = max(0, int(price))
    # 剥离当前货架已有 restock_effect_pct，还原 0 补货基准单件 EV 再按未来层数递推
    raw_base_ev = base_unit_ev / (1.0 + obs_pct / 100.0) if (not is_bond_chain and obs_pct > 0) else base_unit_ev
    # 需先买得起当前第 1 份，剩余预算决定最多还能买几份补货出来的副本
    if avail_budget < p_i:
        return {
            "can_restock": True,
            "cur_restocked": cur_r,
            "expected_extra_buys": 0.0,
            "expected_extra_ev": 0.0,
            "expected_extra_net_ev": 0.0,
            "per_slot_net_ev": 0.0,
            "is_stacking": is_stacking,
        }
    rem_after_first = max(0, int(avail_budget) - p_i)
    max_affordable_extra = rem_item_slots if p_i == 0 else min(rem_item_slots, rem_after_first // p_i)
    if max_affordable_extra <= 0:
        return {
            "can_restock": True,
            "cur_restocked": cur_r,
            "expected_extra_buys": 0.0,
            "expected_extra_ev": 0.0,
            "expected_extra_net_ev": 0.0,
            "per_slot_net_ev": 0.0,
            "is_stacking": is_stacking,
        }

    # 若当前货架原始库存 >= 2，买完现有库存期间有多次独立触发机会，首补成功概率趋近 1 - (1-p)^stock
    base_p = float(prof["base_prob"])
    first_guar = bool(prof["first_guaranteed"])
    stk = max(1, int(stock_num))

    cache_key = None
    if step_evs_cache is not None and trammel_override is None:
        if is_bond_chain:
            cache_key = ("bond", int(iid), p_i, stk, max_affordable_extra, cur_r, rem_slots)
        else:
            cache_key = (
                "stat",
                int(iid),
                p_i,
                float(base_unit_ev),
                cur_r,
                max_affordable_extra,
                stk,
                obs_pct,
                bool(is_final),
            )
    step_evs = step_evs_cache.get(cache_key) if (cache_key is not None and step_evs_cache is not None) else None
    if step_evs is None:
        if is_bond_chain:
            step_evs = sim_arashiyama_bond_restock_step_evs(
                iid,
                p_i,
                stk,
                max_affordable_extra,
                state,
                trammel_override=trammel_override,
                strategy=strategy,
            )
        else:
            step_evs = sim_arashiyama_restock_step_evs(
                iid,
                raw_base_ev,
                cur_r,
                max_affordable_extra,
                stk,
                prof,
                state,
                strategy=strategy,
                cur_props=cur_props,
                is_final=is_final,
                obs_pct=obs_pct,
                cur_unit_ev=base_unit_ev,
            )
        if cache_key is not None and step_evs_cache is not None:
            step_evs_cache[cache_key] = step_evs
    surv_prob = 1.0
    exp_buys = 0.0
    exp_ev = 0.0
    exp_net = 0.0
    if step_evs_cache is not None and trammel_override is None:
        steps_ck = ("__steps__", cache_key)
        steps_seq = step_evs_cache.get(steps_ck)
        if steps_seq is None:
            tmp_seq: list[tuple[float, float]] = []
            for step_idx in range(1, max_affordable_extra + 1):
                target_r = cur_r + step_idx
                if target_r == 1 and first_guar:
                    p_step = 1.0
                elif step_idx == 1 and stk > 1:
                    p_step = 1.0 - ((1.0 - base_p) ** stk)
                else:
                    p_step = base_p
                surv_prob *= p_step
                tmp_seq.append((surv_prob, step_evs[step_idx - 1]))
            steps_seq = tuple(tmp_seq)
            step_evs_cache[steps_ck] = steps_seq
    else:
        tmp_seq = []
        for step_idx in range(1, max_affordable_extra + 1):
            target_r = cur_r + step_idx
            if target_r == 1 and first_guar:
                p_step = 1.0
            elif step_idx == 1 and stk > 1:
                p_step = 1.0 - ((1.0 - base_p) ** stk)
            else:
                p_step = base_p
            surv_prob *= p_step
            tmp_seq.append((surv_prob, step_evs[step_idx - 1]))
        steps_seq = tuple(tmp_seq)
    for surv_prob_i, step_ev in steps_seq:
        step_net = step_ev - p_i * max(0.0, float(gold_unit_opp))
        if step_net <= 0.0:
            break
        exp_buys += surv_prob_i
        exp_ev += surv_prob_i * step_ev
        exp_net += surv_prob_i * step_net

    per_slot_net = (exp_net / exp_buys) if exp_buys > 1e-6 else 0.0
    return {
        "can_restock": True,
        "cur_restocked": cur_r,
        "expected_extra_buys": round(exp_buys, 3),
        "expected_extra_ev": round(exp_ev, 2),
        "expected_extra_net_ev": round(exp_net, 2),
        "per_slot_net_ev": round(per_slot_net, 2),
        "is_stacking": is_stacking,
    }


def calc_arashiyama_item_restock_step_probs(
    count: int,
    cur_r: int,
    max_steps: int,
    *,
    first_guaranteed: bool = False,
    base_prob: float = 0.75,
) -> list[float]:
    """
    精确马尔可夫递推：购入货架上 `count` 件初始库存（含补货出新件后的连续追买），
    返回该商品第 1..max_steps 次补货分别被触发的精确边际概率列表 [P(K>=1), ..., P(K>=max_steps)]。
    - count == 1 时与传统独立连乘 `surv *= ps` 逐比特等价；
    - count > 1 时精确刻画多件初始库存对全部后续补货阶（s_idx >= 1）的抬升（如 count=2, cap=2, p=0.75 -> [0.9375, 0.84375], E=1.78125）。
    """
    cnt = max(1, int(count or 1))
    steps_n = max(0, int(max_steps or 0))
    if steps_n <= 0:
        return []
    dist = [0.0] * (steps_n + 1)
    dist[0] = 1.0
    for _ in range(cnt):
        nxt = [0.0] * (steps_n + 1)
        carry = 0.0
        for k in range(steps_n):
            mass = dist[k] + carry
            if mass <= 0.0:
                carry = 0.0
                continue
            t_r = cur_r + k + 1
            p = 1.0 if (t_r == 1 and first_guaranteed) else base_prob
            nxt[k] += mass * (1.0 - p)
            carry = mass * p
        nxt[steps_n] += dist[steps_n] + carry
        dist = nxt
    tail = 0.0
    probs = [0.0] * steps_n
    for s_idx in range(steps_n, 0, -1):
        tail += dist[s_idx]
        probs[s_idx - 1] = tail
    return probs


def calc_arashiyama_bundle_restock_bonus(
    picked_entries: list[dict],
    rem_budget: int,
    state: dict,
    *,
    profile: Optional[dict] = None,
    keep_gold_fn: Optional[Callable[[float], float]] = None,
    end_gold_after_picked: float = 0.0,
    is_clearance: bool = False,
    strategy: Optional[dict] = None,
    cur_props: Optional[dict] = None,
    trammel_override: Optional[dict] = None,
    bond_step_cache: Optional[dict] = None,
    step_cache: Optional[dict] = None,
) -> float:
    """
    评估购买一组商品 picked_entries 后，利用剩余金币 rem_budget 与全店剩余岚山补货槽，
    继续连买补货出来的优质副本所能带来的额外期望收益（周末返回净 EV 增量，终局清仓返回总属性 EV 增量）：
    - 严格按单槽期望净变现从高到低分配剩余补货槽（<= rem_total），且受真实剩余预算 rem_budget 约束；
    - 统一纳入属性书/白神特供与可补货器材手册（bond，沿熟度非线性递减，买完初始本后若第 2/3 本仍正净 EV 则公平竞槽）；
    - 买不起连补时自然返回 0.0，高预算时自然引导组合优先纳入高单件 EV 大件并保留现金吃满连补。
    """
    prof = profile if profile is not None else get_arashiyama_restock_profile(state)
    if not prof.get("active") or int(prof.get("rem_total", 0)) <= 0 or not picked_entries:
        return 0.0
    rem_slots = int(prof["rem_total"])
    bud = max(0, int(rem_budget))
    per_cap = int(prof["per_item_cap"])
    first_guar = bool(prof["first_guaranteed"])
    base_p = float(prof["base_prob"])
    restock_tbl = prof["restock_tbl"]

    # 合并同 ID 条目，计算每件可补货高价值品（属性大件/白神特供/器材手册）可提供的未来补货层
    by_id: dict[int, dict] = {}
    all_picked_bonds: list[tuple[int, int]] = []
    for e in picked_entries:
        iid = int(e.get("id", 0) or 0)
        cat = str(e.get("cat") or e.get("kind") or "")
        cnt = max(1, int(e.get("count", 1) or 1))
        if iid > 0 and cat == "bond":
            all_picked_bonds.append((iid, cnt))
        if iid <= 0 or not e.get("is_restockable", False):
            continue
        if cat not in ("special", "stat", "stamina_stat", "bond"):
            continue
        if cat == "bond" and is_clearance:
            continue
        u_ev = float(e.get("unit_ev", 0.0) or 0.0)
        if u_ev <= 0.0:
            continue
        price = max(0, int(e.get("price", 0) or 0))
        prev = by_id.get(iid)
        if prev is None:
            by_id[iid] = {"id": iid, "price": price, "count": cnt, "unit_ev": u_ev, "cat": cat}
        else:
            prev["count"] += cnt

    if not by_id:
        return 0.0

    # 若组合包含可补货 bond，先将组合内所有已购初始 bond 的熟度增量推进完毕，确保补货副本估值绝对零双计
    bond_post_dist: Optional[list[tuple[float, dict]]] = None
    if any(info["cat"] == "bond" for info in by_id.values()):
        raw_tmap = trammel_override if trammel_override is not None else (
            state.get("supactor_trammel") or state.get("supactor_card_trammel") or {}
        )
        if raw_tmap:
            bond_post_dist = [(1.0, {k: min(100, max(0, int(v or 0))) for k, v in raw_tmap.items()})]
            for b_iid, b_cnt in all_picked_bonds:
                gb_now, gu_now, pu_now = get_shop_bond_gain_branches(b_iid, state, include_shelf_restock=True)
                gb_fut, gu_fut, pu_fut = get_shop_bond_gain_branches(b_iid, state, include_shelf_restock=False)
                for b_step in range(b_cnt):
                    if b_step == 0:
                        bond_post_dist = advance_bond_trammel_dist(bond_post_dist, gb_now, gu_now, pu_now)
                    else:
                        bond_post_dist = advance_bond_trammel_dist(bond_post_dist, gb_fut, gu_fut, pu_fut)

    # 计算真实边际金价 eff_opp（彻底消除硬编码 0.35 与真实留金斜率冲突导致的非单调误杀）
    if is_clearance or keep_gold_fn is None:
        eff_opp = 0.0
    else:
        end_g_ref = max(0.0, float(end_gold_after_picked))
        if end_g_ref > 1e-6:
            span_g = min(100.0, end_g_ref)
            eff_opp = max(0.0, (float(keep_gold_fn(end_g_ref)) - float(keep_gold_fn(end_g_ref - span_g))) / span_g)
        else:
            eff_opp = max(0.0, (float(keep_gold_fn(100.0)) - float(keep_gold_fn(0.0))) / 100.0)

    # 为每个商品构造未来补货层候选；仅保留真实净赚 > 0 的步骤，避免净亏/微利链靠假排序偷走优质链的模拟槽位
    raw_chains: list[tuple[int, int, float, float, list[tuple[float, int, float]]]] = []
    for iid, info in by_id.items():
        cur_r = int(restock_tbl.get(iid, 0))
        rem_item = min(rem_slots, max(0, per_cap - cur_r))
        if rem_item <= 0:
            continue
        p_i = info["price"]
        if p_i > bud:
            continue
        is_bond_i = (info["cat"] == "bond")
        if step_cache is not None:
            pct_k = ("obs_pct", iid)
            obs_pct = step_cache.get(pct_k)
            if obs_pct is None:
                obs_pct = get_shelf_item_restock_effect_pct(iid, state)
                step_cache[pct_k] = obs_pct
        else:
            obs_pct = get_shelf_item_restock_effect_pct(iid, state)
        raw_u_ev = info["unit_ev"] / (1.0 + obs_pct / 100.0) if (not is_bond_i and obs_pct > 0) else info["unit_ev"]
        max_steps = rem_item if p_i == 0 else min(rem_item, bud // p_i)
        if max_steps <= 0:
            continue
        steps: list[tuple[float, int, float]] = []
        if step_cache is not None:
            prob_k = ("step_probs", info["count"], cur_r, max_steps)
            step_probs = step_cache.get(prob_k)
            if step_probs is None:
                step_probs = calc_arashiyama_item_restock_step_probs(
                    info["count"],
                    cur_r,
                    max_steps,
                    first_guaranteed=first_guar,
                    base_prob=base_p,
                )
                step_cache[prob_k] = step_probs
        else:
            step_probs = calc_arashiyama_item_restock_step_probs(
                info["count"],
                cur_r,
                max_steps,
                first_guaranteed=first_guar,
                base_prob=base_p,
            )
        if is_bond_i:
            cache_k_b = None
            if bond_step_cache is not None and bond_post_dist is not None:
                dist_sig = tuple(sorted((round(pr, 5), tuple(sorted(tm.items()))) for pr, tm in bond_post_dist))
                cache_k_b = (iid, p_i, max_steps, dist_sig)
            cached_s_b = bond_step_cache.get(cache_k_b) if (cache_k_b is not None and bond_step_cache is not None) else None
            if cached_s_b is not None:
                step_evs = cached_s_b
            else:
                step_evs = sim_arashiyama_bond_restock_step_evs(
                    iid,
                    p_i,
                    0 if bond_post_dist is not None else info["count"],
                    max_steps,
                    state,
                    trammel_override=trammel_override,
                    strategy=strategy,
                    start_dist=bond_post_dist,
                )
                if cache_k_b is not None and bond_step_cache is not None:
                    bond_step_cache[cache_k_b] = step_evs
        else:
            if step_cache is not None:
                props_sig_c = tuple(sorted(cur_props.items())) if cur_props else None
                ev_k = ("stat_step_evs", iid, round(raw_u_ev, 6), cur_r, max_steps, info["count"], props_sig_c, is_clearance)
                step_evs = step_cache.get(ev_k)
                if step_evs is None:
                    step_evs = sim_arashiyama_restock_step_evs(
                        iid,
                        raw_u_ev,
                        cur_r,
                        max_steps,
                        info["count"],
                        prof,
                        state,
                        strategy=strategy,
                        cur_props=cur_props,
                        is_final=is_clearance,
                    )
                    step_cache[ev_k] = step_evs
            else:
                step_evs = sim_arashiyama_restock_step_evs(
                    iid,
                    raw_u_ev,
                    cur_r,
                    max_steps,
                    info["count"],
                    prof,
                    state,
                    strategy=strategy,
                    cur_props=cur_props,
                    is_final=is_clearance,
                )
        for s_idx, surv in enumerate(step_probs, start=1):
            s_ev = step_evs[s_idx - 1]
            if s_ev - eff_opp * float(p_i) <= 0.0:
                break
            steps.append((surv, p_i, s_ev))
        if not steps:
            continue
        avg_step_ev = sum(sv * ev for sv, _, ev in steps) / max(1e-6, sum(sv for sv, _, _ in steps))
        avg_step_net = avg_step_ev - eff_opp * float(p_i)
        raw_chains.append((iid, p_i, avg_step_ev, avg_step_net, steps))

    if not raw_chains:
        return 0.0

    # 0★/1★ 岚山按剩余预算能否包圆前 rem_slots 槽最高价分流：缺钱按每金净回报、缺槽（含 2★ 叠层）按均槽真实净赚
    rst_slot_prices: list[int] = []
    for _, p_i, _, _, steps in raw_chains:
        rst_slot_prices.extend([p_i] * len(steps))
    rst_slot_prices.sort(reverse=True)
    max_rst_cost = sum(rst_slot_prices[:rem_slots])
    is_gold_tight = (not prof.get("has_hk2")) and (bud < max_rst_cost)

    item_chains: list[tuple[tuple[float, ...], float, int, list[tuple[float, int, float]]]] = []
    for iid, p_i, avg_step_ev, avg_step_net, steps in raw_chains:
        if is_gold_tight:
            if p_i == 0:
                sort_key: tuple[float, ...] = (1.0, avg_step_net, avg_step_ev, 0.0)
            else:
                sort_key = (0.0, avg_step_net / float(p_i), avg_step_net, avg_step_ev)
        else:
            sort_key = (0.0, avg_step_net, avg_step_ev, float(p_i))
        if step_cache is not None:
            props_sig_t = tuple(sorted(cur_props.items())) if cur_props else None
            tie_k = ("tie_score", iid, props_sig_t)
            tie_i = step_cache.get(tie_k)
            if tie_i is None:
                tie_i = calc_shop_stat_tie_score(iid, state, cur_props=cur_props)
                step_cache[tie_k] = tie_i
        else:
            tie_i = calc_shop_stat_tie_score(iid, state, cur_props=cur_props)
        item_chains.append((sort_key, tie_i, iid, steps))

    item_chains.sort(key=lambda x: (x[0], x[1], -x[2]), reverse=True)
    slots_left = float(rem_slots)
    bud_left = float(bud)
    end_g_cur = float(end_gold_after_picked)
    total_bonus = 0.0
    for _, _, _, steps in item_chains:
        if slots_left <= 1e-6:
            break
        for prob_s, p_s, ev_s in steps:
            if slots_left <= 1e-6:
                break
            if p_s > 0 and bud_left < float(p_s):
                break
            eff_prob = min(prob_s, slots_left)
            exp_cost = eff_prob * float(p_s)
            if is_clearance or keep_gold_fn is None:
                step_gain = eff_prob * ev_s
            else:
                g_opp = keep_gold_fn(end_g_cur) - keep_gold_fn(max(0.0, end_g_cur - exp_cost))
                step_gain = eff_prob * ev_s - g_opp
            if step_gain <= 0.0:
                break
            total_bonus += step_gain
            slots_left -= eff_prob
            bud_left = max(0.0, bud_left - exp_cost)
            end_g_cur = max(0.0, end_g_cur - exp_cost)
    return round(total_bonus, 2)


def get_hinata_rebate_cap(state: Optional[dict]) -> int:
    """
    计算 1047 日向巡核心天赋『购物返钱』（effect_type=165）的本局返现上限（金币）：
    - 未携带 1047 时恒返 0（对非日向阵容 0.000 零漂移）；
    - 2026-12-26 实机日志 + 截图实锤：每购买 3 件商品固定返 +30 零用钱（含 0 元常客赠礼 31222/31223、买药、
      单次 buy_num>=2，严格与 normal_store_buy_cnt 1:1 同步），仅单局上限随主控/陪练折算：
      * 主控：Lv1..7 原生上限 300..360（290 + 10*lv）；
      * 陪练：按常见满级指导 90% 折算（Lv1×90%=270，吻合实机指导面板『本局最多获得270零用钱』；Lv7×90%=324）。
    """
    if not isinstance(state, dict):
        return 0
    main_id = int(state.get("main_char_id") or 0)
    tm_ids = state.get("teammate_char_ids") or []
    is_main = main_id == 1047
    is_tm = (not is_main) and any(int(c or 0) == 1047 for c in tm_ids)
    if not (is_main or is_tm):
        return 0
    char_talents = state.get("char_talents") or {}
    tmap = char_talents.get(1047) or char_talents.get("1047") or {}
    raw_lv = tmap.get(104701, tmap.get("104701", 1))
    lv = max(1, min(7, int(raw_lv or 1)))
    raw_cap = 290 + 10 * lv
    if is_main:
        return raw_cap
    return int(round(raw_cap * 0.90))


def calc_hinata_buy3_rebate(
    state: Optional[dict],
    *,
    cur_buy_cnt: Optional[int] = None,
    step_buys: int = 1,
    allow_progress_credit: Optional[bool] = None,
) -> tuple[int, float]:
    """
    计算 1047 日向巡『每买 3 件返 30 零用钱』在本次再购 `step_buys` 件时的返现收益 `(immediate_gold, effective_gold)`：
    - `immediate_gold`：本次跨过 3 的倍数后立即落袋的真实金币（受单局上限截顶）；
    - `effective_gold`：伸缩势函数差分 `prog(c + step) - prog(c)`，其中
      `prog(c) = min(cap, (c//3)*30) + disc * min(cap - earned, (c%3)*10)`（非终局 `disc=0.75`，终局 `disc=0.0`）：
      * 0→1 / 1→2 各折算 +7.5 金，2→3 凑满跃升 +15.0 金，连续 3 件总和严格等于 30.0 金（天然零双计）；
      * 终局窗口（无后续商店）`disc=0.0`，只认实打实凑满 3 落袋的 `immediate_gold`；
      * 未带 1047 或已吃满本局上限时恒返 `(0, 0.0)`，绝对零漂移。
    """
    if step_buys <= 0:
        return 0, 0.0
    cap = get_hinata_rebate_cap(state)
    if cap <= 0:
        return 0, 0.0
    st = state or {}
    prev_cnt = max(0, int(st.get("normal_store_buy_cnt", 0) or 0)) if cur_buy_cnt is None else max(0, int(cur_buy_cnt))
    new_cnt = prev_cnt + int(step_buys)

    prev_earned = min(cap, (prev_cnt // 3) * 30)
    new_earned = min(cap, (new_cnt // 3) * 30)
    imm_gold = max(0, new_earned - prev_earned)

    if allow_progress_credit is None:
        exp_r = infer_exp_round(st)
        left_r = st.get("left_round")
        cid = int(st.get("chapter_cfg_id", 5) or 5)
        is_endgame = (left_r == 0) or (exp_r >= (41 if cid == 7 else 45))
        disc = 0.0 if is_endgame else 0.75
    else:
        disc = 0.75 if allow_progress_credit else 0.0

    if disc <= 0.0:
        return imm_gold, float(imm_gold)

    prev_prog = float(prev_earned) + disc * float(min(cap - prev_earned, (prev_cnt % 3) * 10))
    new_prog = float(new_earned) + disc * float(min(cap - new_earned, (new_cnt % 3) * 10))
    eff_gold = max(0.0, round(new_prog - prev_prog, 2))
    return imm_gold, eff_gold


def gold_after_store_buy_with_hinata(
    gold: float,
    price: float,
    state: Optional[dict],
    *,
    cur_buy_cnt: Optional[int] = None,
    step_buys: int = 1,
    allow_progress_credit: Optional[bool] = None,
) -> float:
    """估算买单扣款并计入日向巡(1047)等效返现后的金币水位（未带 1047 时与 max(0, gold - price) 严格一致）。"""
    rem = max(0.0, float(gold) - float(price))
    _, eff_reb = calc_hinata_buy3_rebate(
        state,
        cur_buy_cnt=cur_buy_cnt,
        step_buys=step_buys,
        allow_progress_credit=allow_progress_credit,
    )
    return rem + eff_reb


def estimate_arashiyama_full_clear_cost(
    state: dict,
    prof: dict,
    stat_candidates: list[dict],
    *,
    non_stat_paid_cost: int = 0,
    non_stat_paid_qty: int = 0,
    gold_unit_opp: float = 0.0,
    cur_buy_cnt: int = 0,
) -> tuple[int, int]:
    """
    估算 0★/1★ 岚山吟子在当期商店「包圆所有正净 EV 属性货 + 吃满剩余补货槽最高价」的总成本与日向预期返现：
    返回 `(full_clear_cost, est_hinata_reb)`，供平日/周末与终局清仓统一判定「缺钱 vs 缺槽」瓶颈。
    """
    rem_total = max(0, int(prof.get("rem_total", 0) or 0))
    per_cap = int(prof.get("per_item_cap", 2) or 2)
    restock_tbl = prof.get("restock_tbl") or {}
    opp = max(0.0, float(gold_unit_opp))

    shelf_stat_cost = 0
    shelf_buy_qty = 0
    rst_prices: list[int] = []
    for c in stat_candidates:
        if c.get("is_discounted_zero"):
            continue
        p_c = max(0, int(c.get("price", 0) or 0))
        u_ev = float(c.get("unit_ev", 0.0) or 0.0)
        if u_ev <= float(p_c) * opp:
            continue
        stk = max(1, int(c.get("stock_num", 1) or 1))
        shelf_stat_cost += p_c * stk
        shelf_buy_qty += stk
        if c.get("is_restockable"):
            iid_c = int(c.get("id", 0) or 0)
            cur_r = int(restock_tbl.get(iid_c, 0) or 0)
            rem_item = max(0, per_cap - cur_r)
            if rem_item > 0:
                rst_prices.extend([p_c] * rem_item)

    rst_prices.sort(reverse=True)
    top_rst = rst_prices[:rem_total]
    max_restock_cost = sum(top_rst)
    full_clear_cost = max(0, int(non_stat_paid_cost)) + shelf_stat_cost + max_restock_cost

    total_buys = max(0, int(non_stat_paid_qty)) + shelf_buy_qty + len(top_rst)
    est_hinata_reb = (
        calc_hinata_buy3_rebate(
            state,
            cur_buy_cnt=max(0, int(cur_buy_cnt)),
            step_buys=total_buys,
            allow_progress_credit=False,
        )[0]
        if (total_buys > 0 and get_hinata_rebate_cap(state) > 0)
        else 0
    )
    return full_clear_cost, est_hinata_reb


def has_shop_item_upgrade_chance(state: Optional[dict]) -> bool:
    """判定当前阵容是否带商店道具概率升阶天赋（1011 羽田「道具升级」或 1023 清水「商品升级」）。"""
    if not isinstance(state, dict):
        return False
    lineup = {int(x) for x in (state.get("teammate_char_ids") or []) if x}
    main_id = int(state.get("main_char_id", 0) or 0)
    if main_id:
        lineup.add(main_id)
    return (1011 in lineup) or (1023 in lineup)


def is_upgradeable_stamina_store_item(item_id: int, state: Optional[dict] = None) -> bool:
    """判定该商店商品是否为概率升阶后会额外提高回体量的精力药。"""
    iid = int(item_id or 0)
    if iid not in UPGRADEABLE_STAMINA_ITEM_IDS:
        return False
    meta = get_store_item_meta(iid, state)
    return bool(meta and meta.get("cat") == "stamina")


def stamina_item_upgrade_sort_key(item_id: int, state: Optional[dict], orig_idx: int) -> tuple[int, int]:
    """多瓶可升阶精力药组合拆成单步时，优先先买单瓶回体更高者（升阶易一步到位并省小药），同值保持原序。"""
    iid = int(item_id or 0)
    meta = get_stamina_potion_meta(iid, 0, state) or get_store_item_meta(iid, state) or {}
    eff_ps, eff_max = get_store_potion_effective_ps(meta, state)
    gain = int(eff_max if meta.get("is_gamble") else (eff_ps or eff_max or 0))
    return (-gain, orig_idx)


def clean_single_buy_reason(reason: str) -> str:
    if not reason:
        return reason
    return re.sub(r"×\d+", "", reason)


def _is_free_stamina_expiring_window(state: Optional[dict]) -> bool:
    """判定当前是否为商店次日刷新或买单末日（0 金精力药明天即过期作废的最后窗口）。"""
    if not isinstance(state, dict):
        return False
    active_states = state.get("active_states") or set()
    state_rounds = state.get("state_rounds") or {}
    free_spree_last_day = (377 in active_states) and (int(state_rounds.get(377, 1) or 1) <= 1)
    return bool(is_shop_refresh_eve(state) or free_spree_last_day)


def has_zero_gold_buy_count_benefit(state: Optional[dict]) -> bool:
    """
    判定当前领 1 件 0 金无负属性商品是否具备真实商店计数收益：
    1) 1047 日向巡『每买 3 件返 30 零用钱』尚未达到本局返现上限；
    2) 雪原剧本累计购买件数尚未打满 5 / 15 / 30 / 60 件神秘补给箱上限。
    """
    if not isinstance(state, dict):
        return False
    cnt = max(0, int(state.get("normal_store_buy_cnt", 0) or 0))
    hinata_cap = get_hinata_rebate_cap(state)
    if hinata_cap > 0 and (cnt // 3) * 30 < hinata_cap:
        return True
    if is_blizzard_chapter(state) and cnt < 60:
        return True
    return False


def cap_upgradeable_stamina_buys_for_step(
    items: list[dict],
    state: Optional[dict],
    *,
    is_final: bool = False,
    entry_style: Optional[str] = None,
) -> list[dict]:
    """
    精力药单步下单收口（不污染 DP 估值与路线比价，仅作用于最终输出给玩家的当前下单清单）：
    1. 带商店道具概率升阶（1011 羽田 / 1023 清水）时：
       - 若刷店前最后窗口（W2~W6 周日 / W1 R09 / R44 / 买单末日）未满体且 DP 已决定买付费或扣属性精力药，
         但货架上仍有未入选的「0 金、无负属性、可升阶且不占岚山余槽」精力药，先领 1 瓶博升阶并暂缓付费/扣属性药；
       - 多瓶可升阶精力药拼单（含 0 金与付费混合）先推 1 瓶（0 金无负属性药绝对优先于付费/扣属性药），
         买完刷新体力后再按余缺续推；赌狗药与备选稳药各自收敛至先买 1 瓶；
    2. 刷店前最后窗口零成本凑计数（规则 B，严守不占岚山余槽 + 0 金无负属性 + 非比赛日 + 存在日向返现或雪原补给箱计数收益）：
       - 避免即将刷新作废的 0 金无负属性精力药被白白浪费；若当前正有未满体升阶单步挂起则暂缓追加，待该瓶刷新后再续推；
    3. 决赛日清仓（is_final=True）走专用终局背包求解，直接原样放行。
    """
    if is_final:
        return list(items)

    st = state if isinstance(state, dict) else {}
    has_upgrade_chance = has_shop_item_upgrade_chance(st)
    expiring_window = _is_free_stamina_expiring_window(st)

    if entry_style is None:
        if any("kind" in it for it in items):
            resolved_style = "weekday"
        elif any("cat" in it for it in items):
            resolved_style = "weekend"
        else:
            resolved_style = "weekend" if int(st.get("round_type", 1) or 1) == 2 else "weekday"
    else:
        resolved_style = entry_style

    store_items_raw = [
        s for s in (st.get("store_items") or [])
        if isinstance(s, dict) and is_store_item_buyable(s)
    ]
    store_price_map = {
        int(s.get("id", 0) or 0): int(s.get("price", 0) or 0)
        for s in store_items_raw
        if int(s.get("id", 0) or 0) > 0
    }
    store_item_map = {
        int(s.get("id", 0) or 0): s
        for s in store_items_raw
        if int(s.get("id", 0) or 0) > 0
    }

    arashi_prof_cap = get_arashiyama_restock_profile(st)
    arashi_active_cap = bool(arashi_prof_cap.get("active") and int(arashi_prof_cap.get("rem_total", 0)) > 0)

    def _store_item_occupies_arashi_slot(store_it: dict) -> bool:
        if not arashi_active_cap:
            return False
        return bool(can_item_consume_arashiyama_slot(store_it, st, profile=arashi_prof_cap))

    def _resolve_item_price(it: dict) -> Optional[int]:
        if it.get("price") is not None:
            try:
                return int(it.get("price"))
            except (TypeError, ValueError):
                pass
        iid_p = int(it.get("id", 0) or 0)
        if iid_p in store_price_map:
            return store_price_map[iid_p]
        kind_p = str(it.get("kind") or it.get("cat") or "")
        if kind_p in ("free", "free_urgent"):
            return 0
        return None

    def _is_gamble_entry(it: dict) -> bool:
        if bool(it.get("is_gamble")) or str(it.get("kind") or "") == "gamble_pot":
            return True
        meta_g = get_store_item_meta(int(it.get("id", 0) or 0), st) or {}
        return bool(meta_g.get("is_gamble"))

    def _get_stamina_meta(iid_s: int, eff_price: Optional[int]) -> Optional[dict]:
        p_lookup = 0 if eff_price is None else eff_price
        meta_s = get_stamina_potion_meta(iid_s, p_lookup, st) or get_store_item_meta(iid_s, st)
        if meta_s and meta_s.get("cat") == "stamina":
            return meta_s
        return None

    def _is_non_negative_stamina_entry(iid_s: int, eff_price: Optional[int]) -> bool:
        meta_s = _get_stamina_meta(iid_s, eff_price)
        if not meta_s:
            return False
        return float(meta_s.get("stat_delta", 0) or 0) >= 0.0

    def _make_step_free_stamina_entry(
        store_it: dict,
        meta_s: dict,
        cnt_n: int,
        *,
        as_free_count: bool,
        step_one_flag: bool,
    ) -> dict:
        iid_e = int(store_it.get("id", 0) or 0)
        nm_e = clean_store_item_display_name(str(meta_s.get("name") or "")) or f"道具#{iid_e}"
        cnt_s = f"×{cnt_n}" if cnt_n > 1 else ""
        is_disc_zero_e = _store_item_occupies_arashi_slot(store_it)
        if resolved_style == "weekday":
            entry = {
                "id": iid_e,
                "kind": ("free_urgent" if as_free_count else "potion"),
                "name": nm_e,
                "count": cnt_n,
                "price": 0,
                "note": ("0金凑计数" if as_free_count else "0金博升阶"),
                "is_gamble": False,
                "breaks_reserve": False,
                "is_discounted_zero": is_disc_zero_e if arashi_active_cap else False,
            }
        else:
            entry = {
                "id": iid_e,
                "count": cnt_n,
                "cat": ("free" if as_free_count else "stamina"),
                "price": 0,
                "is_gamble": False,
                "is_discounted_zero": is_disc_zero_e if arashi_active_cap else False,
                "reason": (
                    f"0金凑计数({nm_e}{cnt_s})"
                    if as_free_count
                    else f"先领0金博升阶({nm_e})"
                ),
            }
        if step_one_flag:
            entry["step_buy_one_for_upgrade"] = True
        return entry

    def _find_shelf_zero_gold_non_slot_stamina(*, upgradeable_only: bool = False) -> list[tuple[dict, dict]]:
        cands: list[tuple[dict, dict]] = []
        for s_it in store_items_raw:
            iid_s = int(s_it.get("id", 0) or 0)
            num_s = int(s_it.get("num", 0) or 0)
            price_s = int(s_it.get("price", 0) or 0)
            if iid_s <= 0 or num_s <= 0 or price_s != 0:
                continue
            if _store_item_occupies_arashi_slot(s_it):
                continue
            meta_s = _get_stamina_meta(iid_s, 0)
            if not meta_s:
                continue
            if bool(meta_s.get("is_gamble", False)):
                continue
            if float(meta_s.get("stat_delta", 0) or 0) < 0.0:
                continue
            if upgradeable_only and not is_upgradeable_stamina_store_item(iid_s, st):
                continue
            cands.append((s_it, meta_s))
        cands.sort(key=lambda pair: stamina_item_upgrade_sort_key(int(pair[0].get("id", 0) or 0), st, 0))
        return cands

    out: list[dict] = [dict(it) for it in items]

    ps_now = int(st.get("ps", 130) or 0)
    ps_cap = get_ps_max(st)
    is_below_cap = (ps_cap - ps_now) >= 8

    # ===== 阶段 1：带羽田/清水时的单步防升阶收口（含规则 A：刷店前夜 0 金不占槽可升阶精力药前置博升阶） =====
    if has_upgrade_chance and out:
        free_stamina_idxs: list[int] = []
        gamble_idxs: list[int] = []
        safe_stamina_idxs: list[int] = []
        paid_or_neg_stamina_idxs: list[int] = []

        for idx, it in enumerate(out):
            iid = int(it.get("id", 0) or 0)
            kind_or_cat = str(it.get("kind") or it.get("cat") or "")
            eff_price = _resolve_item_price(it)
            if kind_or_cat in ("free", "free_urgent"):
                if _is_non_negative_stamina_entry(iid, 0) or is_upgradeable_stamina_store_item(iid, st):
                    free_stamina_idxs.append(idx)
            elif kind_or_cat in STAMINA_BUY_KINDS:
                if _is_gamble_entry(it):
                    gamble_idxs.append(idx)
                    paid_or_neg_stamina_idxs.append(idx)
                elif eff_price == 0 and _is_non_negative_stamina_entry(iid, 0):
                    # 周末 DP（cat="stamina"）与平日救训中真实售价为 0 金的无负属性稳药（如名雪折 0 金精力饮料、白神特制饮料），
                    # 统一归入 free_stamina_idxs：有概率升阶时必先领 0 金药看升阶结果，严禁被同组高回体付费/扣属性药（如苦味饮料）误剪。
                    free_stamina_idxs.append(idx)
                else:
                    safe_stamina_idxs.append(idx)
                    meta_ck = _get_stamina_meta(iid, eff_price)
                    stat_d_ck = float((meta_ck or {}).get("stat_delta", 0) or 0)
                    if (eff_price is not None and eff_price > 0) or stat_d_ck < 0.0:
                        paid_or_neg_stamina_idxs.append(idx)

        # 规则 A：刷店前最后窗口 + 未满体 + 清单已决定买付费/扣属性精力药 + 货架仍有未选中的 0 金不占岚山余槽可升阶稳药
        # 先领 1 瓶 0 金药博羽田/清水升阶，暂缓付费/扣属性药（最坏没升阶终态与原方案完全一致，升阶则省钱且免吃负属性）
        injected_rule_a = False
        if (
            expiring_window
            and is_below_cap
            and (not free_stamina_idxs)
            and paid_or_neg_stamina_idxs
        ):
            opt_cands = _find_shelf_zero_gold_non_slot_stamina(upgradeable_only=True)
            if opt_cands:
                pick_store_it, pick_meta = opt_cands[0]
                first_paid_idx = min(paid_or_neg_stamina_idxs)
                drop_paid_set = set(gamble_idxs) | set(safe_stamina_idxs)
                new_out_a: list[dict] = []
                for idx, it in enumerate(out):
                    if idx == first_paid_idx:
                        new_out_a.append(
                            _make_step_free_stamina_entry(
                                pick_store_it,
                                pick_meta,
                                1,
                                as_free_count=False,
                                step_one_flag=True,
                            )
                        )
                    if idx in drop_paid_set:
                        continue
                    new_out_a.append(it)
                out = new_out_a
                injected_rule_a = True

        if not injected_rule_a:
            drop_idxs: set[int] = set()
            cap_one_idxs: set[int] = set()

            def _idx_occupies_arashi_slot(idx_i: int) -> bool:
                if not arashi_active_cap:
                    return False
                it_i = out[idx_i]
                iid_i = int(it_i.get("id", 0) or 0)
                shelf_i = store_item_map.get(iid_i) or it_i
                return bool(can_item_consume_arashiyama_slot(shelf_i, st, profile=arashi_prof_cap))

            def _cap_group_to_one(group_idxs: list[int]) -> bool:
                if not group_idxs:
                    return False
                tot_qty = sum(max(1, int(out[i].get("count", 1) or 1)) for i in group_idxs)
                upg_idxs = [i for i in group_idxs if is_upgradeable_stamina_store_item(int(out[i].get("id", 0) or 0), st)]
                if tot_qty <= 1 or not upg_idxs:
                    return False
                # 0 金白神特制饮料 (30043..30049) 不升阶、不占岚山补货槽且单瓶大回体：
                # 与可升阶精力饮料（如名雪 0 金 31000）拼单时，优先先喝白神特制饮料定格大部分缺口，刷新体力后再按余缺决定是否动用可升阶药。
                shira_free_idxs = [
                    i for i in group_idxs
                    if int(out[i].get("id", 0) or 0) in SHIRAKAMI_SPECIAL_DRINK_PS
                    and _resolve_item_price(out[i]) == 0
                ]
                if shira_free_idxs:
                    keep_idx = min(
                        shira_free_idxs,
                        key=lambda i: stamina_item_upgrade_sort_key(int(out[i].get("id", 0) or 0), st, i),
                    )
                else:
                    has_slot_in_group = arashi_active_cap and any(_idx_occupies_arashi_slot(i) for i in group_idxs)
                    non_slot_idxs = [i for i in group_idxs if not _idx_occupies_arashi_slot(i)] if has_slot_in_group else []
                    shira_super_zero_idxs = [
                        i for i in group_idxs
                        if int(out[i].get("id", 0) or 0) in SHIRAKAMI_SUPER_DRINK_PS
                        and _resolve_item_price(out[i]) == 0
                    ]
                    pool_pick = non_slot_idxs if non_slot_idxs else (shira_super_zero_idxs if shira_super_zero_idxs else upg_idxs)
                    keep_idx = min(
                        pool_pick,
                        key=lambda i: stamina_item_upgrade_sort_key(int(out[i].get("id", 0) or 0), st, i),
                    )
                cap_one_idxs.add(keep_idx)
                for i in group_idxs:
                    if i != keep_idx:
                        drop_idxs.add(i)
                return True

            # 1. 若含 0 金无负属性精力药且整组存在可升阶精力药，先领 1 瓶 0 金药看升阶结果，延后其余免费/付费精力药避免白溢体或花冤枉钱
            #    （同清单内优先级：0 金不占槽白神特制饮料 > 0 金不占岚山槽药 > 0 金超·白神特制饮料 > 其余 0 金无负属性精力药）
            if free_stamina_idxs:
                all_stamina_idxs = free_stamina_idxs + gamble_idxs + safe_stamina_idxs
                tot_all_stamina = sum(
                    max(1, int(out[i].get("count", 1) or 1))
                    for i in all_stamina_idxs
                )
                has_any_upgradeable = any(
                    is_upgradeable_stamina_store_item(int(out[i].get("id", 0) or 0), st)
                    for i in all_stamina_idxs
                )
                if tot_all_stamina > 1 and has_any_upgradeable:
                    shira_all_idxs = [
                        i for i in all_stamina_idxs
                        if int(out[i].get("id", 0) or 0) in SHIRAKAMI_SPECIAL_DRINK_PS
                        and _resolve_item_price(out[i]) == 0
                    ]
                    non_slot_free_idxs = (
                        [i for i in free_stamina_idxs if not _idx_occupies_arashi_slot(i)]
                        if (arashi_active_cap and any(_idx_occupies_arashi_slot(i) for i in free_stamina_idxs))
                        else []
                    )
                    shira_super_all_idxs = [
                        i for i in all_stamina_idxs
                        if int(out[i].get("id", 0) or 0) in SHIRAKAMI_SUPER_DRINK_PS
                        and _resolve_item_price(out[i]) == 0
                    ]
                    if shira_all_idxs:
                        keep_f = min(
                            shira_all_idxs,
                            key=lambda i: stamina_item_upgrade_sort_key(int(out[i].get("id", 0) or 0), st, i),
                        )
                    elif non_slot_free_idxs:
                        keep_f = min(
                            non_slot_free_idxs,
                            key=lambda i: stamina_item_upgrade_sort_key(int(out[i].get("id", 0) or 0), st, i),
                        )
                    elif shira_super_all_idxs:
                        keep_f = min(
                            shira_super_all_idxs,
                            key=lambda i: stamina_item_upgrade_sort_key(int(out[i].get("id", 0) or 0), st, i),
                        )
                    else:
                        keep_f = min(
                            free_stamina_idxs,
                            key=lambda i: stamina_item_upgrade_sort_key(int(out[i].get("id", 0) or 0), st, i),
                        )
                    cap_one_idxs.add(keep_f)
                    for i in all_stamina_idxs:
                        if i != keep_f:
                            drop_idxs.add(i)
            else:
                # 2. 付费精力药：赌狗药与稳药各自按组收敛至先买 1 瓶
                _cap_group_to_one(gamble_idxs)
                _cap_group_to_one(safe_stamina_idxs)

            if drop_idxs or cap_one_idxs:
                filtered_out: list[dict] = []
                for idx, it in enumerate(out):
                    if idx in drop_idxs:
                        continue
                    it_cp = dict(it)
                    if idx in cap_one_idxs:
                        it_cp["count"] = 1
                        it_cp["step_buy_one_for_upgrade"] = True
                        if isinstance(it_cp.get("reason"), str):
                            it_cp["reason"] = clean_single_buy_reason(it_cp["reason"])
                    filtered_out.append(it_cp)
                out = filtered_out

    # ===== 阶段 2（规则 B）：刷店前最后窗口零成本凑计数（严守不占岚山余槽 + 0 金无负属性 + 非比赛日） =====
    exp_r_b = infer_exp_round(st)
    has_pending_upgrade_step = any(bool(it.get("step_buy_one_for_upgrade")) for it in out)
    if (
        expiring_window
        and (not is_match_day_round(st, exp_r_b))
        and (not has_pending_upgrade_step)
        and has_zero_gold_buy_count_benefit(st)
        and store_items_raw
    ):
        free_cnt_cands = _find_shelf_zero_gold_non_slot_stamina(upgradeable_only=False)
        if free_cnt_cands:
            planned_qty_by_id: dict[int, int] = {}
            planned_idx_by_id: dict[int, int] = {}
            for idx, it in enumerate(out):
                iid_p = int(it.get("id", 0) or 0)
                if iid_p > 0:
                    planned_qty_by_id[iid_p] = planned_qty_by_id.get(iid_p, 0) + max(1, int(it.get("count", 1) or 1))
                    if iid_p not in planned_idx_by_id:
                        planned_idx_by_id[iid_p] = idx
            for s_it, meta_s in free_cnt_cands:
                iid_s = int(s_it.get("id", 0) or 0)
                num_s = max(0, int(s_it.get("num", 0) or 0))
                cur_q = planned_qty_by_id.get(iid_s, 0)
                rem_q = num_s - cur_q
                if rem_q <= 0:
                    continue
                is_upg_s = is_upgradeable_stamina_store_item(iid_s, st)
                # 未满体且带羽田/清水遇到可升阶 0 金药：仍遵循单步领 1 瓶防溢体（已有 1 瓶就不追加第 2 瓶，领完刷新再继续）
                if has_upgrade_chance and is_below_cap and is_upg_s:
                    if cur_q >= 1:
                        continue
                    out.append(
                        _make_step_free_stamina_entry(
                            s_it,
                            meta_s,
                            1,
                            as_free_count=True,
                            step_one_flag=True,
                        )
                    )
                    break
                if iid_s in planned_idx_by_id:
                    idx_ex = planned_idx_by_id[iid_s]
                    out[idx_ex]["count"] = num_s
                else:
                    out.append(
                        _make_step_free_stamina_entry(
                            s_it,
                            meta_s,
                            rem_q,
                            as_free_count=True,
                            step_one_flag=False,
                        )
                    )

    return out


def build_blizzard_shop_meta(state: dict) -> dict:
    """汇总雪原商店买 5 赠礼进度与岚山原价补货元数据（供 HUD/调用方消费）。"""
    buy_cnt = max(0, int(state.get("normal_store_buy_cnt", 0) or 0))
    thresh = int(BLIZZARD_STORE_FREE_GIFT_THRESHOLD)
    prof = get_arashiyama_restock_profile(state)
    store_items = [it for it in (state.get("store_items") or []) if is_store_item_buyable(it)]
    restockable_ids = [
        int(it["id"]) for it in store_items if is_blizzard_item_restockable(it, state)
    ]
    return {
        "buy_cnt": buy_cnt,
        "threshold": thresh,
        "remaining_for_gift": max(0, thresh - buy_cnt),
        "restock_counts": dict(prof["restock_tbl"]),
        "restock_used": int(prof["used_total"]),
        "restock_remaining": int(prof["rem_total"]),
        "restock_per_item_cap": int(prof["per_item_cap"]),
        "restockable_ids": restockable_ids,
        "has_arashiyama": bool(prof["active"]),
    }


def estimate_potion_stat_ev(
    meta: dict,
    state: Optional[dict] = None,
    *,
    strategy: Optional[dict] = None,
) -> float:
    """
    估算体力恢复药水附带的属性增减期望 EV：
    - 1201/1202/31073/31074 苦味饮料：实测倒扣随机属性 (-10/-15)，按全额负 EV 计入隐性成本；
    - 1141/1142/31053/31054 酸奶：随机六维加点，31200 牧场牛奶（mode="rec_1"）：随机 1 个推荐属性 +30（吃商店 PPA[3]）；
    - strategy=None：保持原始属性当量口径（兼容基础工具调用与单测精确断言）；
    - strategy!=None（EV 比价调用点）：按 target_sids 均值复用 calc_stat_gain_ev 统一 1200 分段绝对标尺（先算未折半 PPA 放大增量，不重复折半、不叠加未实证商店升阶乘区）。
    """
    raw_delta = float((meta or {}).get("stat_delta", 0) or 0)
    if raw_delta == 0.0:
        return 0.0
    if raw_delta < 0.0:
        return raw_delta
    props = (state or {}).get("props") or (state or {}).get("properties") or {}
    prop_max = (state or {}).get("prop_max") or {}
    stat_mode = str((meta or {}).get("mode") or "")
    if stat_mode == "rec_1" and state is not None:
        rec_sids = tuple(k for k in get_char_rec_stats(state) if k in (101, 102, 103, 104, 105, 106))
        target_sids = rec_sids or (101, 102, 103, 104, 105, 106)
    else:
        target_sids = (101, 102, 103, 104, 105, 106)
    if strategy is not None and state is not None:
        if is_blizzard_chapter(state) and (meta or {}).get("uses_store_ppa"):
            bucket = int((meta or {}).get("ppa_bucket", 3) or 3)
            base_ppa, eff66_pct = get_blizzard_store_ppa_parts(state, bucket)
            base_i = int(round(raw_delta))
            eff_raw = float(calc_blizzard_store_boosted(base_i, base_ppa, eff66_pct=eff66_pct)) if (base_ppa > 0 or eff66_pct > 0) else float(base_i)
        else:
            eff_raw = raw_delta
        round_num = int(state.get("round", 1) or 1)
        rem_trains = get_remaining_trains(state)
        tot_ev = 0.0
        for sid in target_sids:
            ev_k, _ = calc_stat_gain_ev(
                sid,
                eff_raw,
                props,
                prop_max,
                strategy=strategy,
                round_num=round_num,
                apply_1200_discount=True,
                rem_trains=rem_trains,
            )
            tot_ev += ev_k
        return round(tot_ev / float(len(target_sids)), 1)
    if state is not None and is_blizzard_chapter(state) and (meta or {}).get("uses_store_ppa"):
        bucket = int((meta or {}).get("ppa_bucket", 3) or 3)
        base_ppa, eff66_pct = get_blizzard_store_ppa_parts(state, bucket)
        base_i = int(round(raw_delta))
        if props and prop_max:
            tot_net = 0.0
            for sid in target_sids:
                cur_v = int(props.get(sid, 0) or 0)
                max_v = int(prop_max.get(sid, 1600) or 1600)
                if cur_v >= max_v:
                    continue
                net_k = apply_blizzard_ppa(base_i, base_ppa, cur_v, prop_cap=max_v, eff66_pct=eff66_pct)
                # 统一原始属性当量尺度：>=1200 折半后 1 面板点 ≈ 2.0 原始点，此处按原始等效计回
                tot_net += float(net_k * 2) if cur_v >= 1200 else float(net_k)
            return round(tot_net / float(len(target_sids)), 1)
        return round(calc_blizzard_store_boosted(base_i, base_ppa, eff66_pct=eff66_pct), 1)
    if props and prop_max:
        open_cnt = sum(
            1 for sid in target_sids
            if int(props.get(sid, 0) or 0) < int(prop_max.get(sid, 1600) or 1600)
        )
        eff_mult = open_cnt / float(len(target_sids))
    else:
        eff_mult = 1.0
    return round(raw_delta * eff_mult, 1)


def find_best_stamina_potion(
    store_items: list,
    gold: int,
    cur_ps: int,
    ps_cap: int,
    target_ps: int,
    allow_gamble: bool = False,
    state: Optional[dict] = None,
    strategy: Optional[dict] = None,
) -> Optional[dict]:
    """
    从商店可用货架中选出综合性价比最高且买得起的补体药：
    - 优先稳定必回体（精力饮料/酸奶/苦味饮料）> 50% 赌狗怪味饮料；
    - 若传入 state，直接使用全引擎统一势函数 calc_stamina_potential_delta（赌狗药用两点真期望）计算真实边际 EV，
      杜绝 W6/R44 尾部废体摊薄单价，并防止「单瓶达标但大额溢出/扣属性」的贪心死锁。
    """
    cands = []
    room_ps = max(0, ps_cap - cur_ps)
    gold_ev_rate = 0.45
    arashi_prof_fb = get_arashiyama_restock_profile(state) if isinstance(state, dict) else {}
    arashi_slot_active_fb = bool(arashi_prof_fb.get("active") and int(arashi_prof_fb.get("rem_total", 0)) > 0)
    for it in (store_items or []):
        if not is_store_item_buyable(it):
            continue
        iid = int(it.get("id", 0) or 0)
        price = int(it.get("price", 0) or 0)
        meta = get_stamina_potion_meta(iid, price, state)
        if not meta or meta.get("cat") != "stamina" or gold < price:
            continue
        is_gamble = bool(meta.get("is_gamble", False))
        if is_gamble and not allow_gamble:
            continue
        ps_gain, max_ps = get_store_potion_effective_ps(meta, state)
        eff_gain = min(ps_gain, room_ps)
        if eff_gain <= 0:
            continue
        stat_ev = estimate_potion_stat_ev(meta, state, strategy=strategy)
        if state is not None:
            supply_vps_scale = get_weekday_supply_vps_scale(strategy)
            if is_gamble:
                v0 = calc_stamina_potential(cur_ps, state, strategy=strategy, vps_scale_override=supply_vps_scale)
                v_win = calc_stamina_potential(min(ps_cap, cur_ps + max_ps), state, strategy=strategy, vps_scale_override=supply_vps_scale)
                ps_ev = 0.5 * (v_win - v0)
            else:
                ps_ev = calc_stamina_potential_delta(cur_ps, min(ps_cap, cur_ps + ps_gain), state, strategy=strategy, vps_scale_override=supply_vps_scale)
            marg_ev = ps_ev + stat_ev
            if marg_ev <= 0.0:
                continue
            unit_cost = price / max(0.5, marg_ev)
        else:
            eff_gold_cost = max(1.0, price - stat_ev / gold_ev_rate)
            marg_ev = float(eff_gain) + stat_ev
            unit_cost = eff_gold_cost / max(1, eff_gain)
        reaches_target = (cur_ps + (0 if is_gamble else ps_gain)) >= target_ps
        # 防止带负面扣属性的苦味饮料靠大体积 reaches_target 强行压过更干净的高性价比稳药
        clean_reach = reaches_target and (stat_ev >= 0.0)
        occ_slot_fb = bool(arashi_slot_active_fb and isinstance(state, dict) and is_store_item_arashiyama_restockable(it, state))
        cands.append({
            "id": iid,
            "name": meta["name"],
            "ps": ps_gain,
            "max_ps": max_ps,
            "eff_ps": eff_gain,
            "price": price,
            "stat_ev": stat_ev,
            "marg_ev": round(marg_ev, 2),
            "is_gamble": is_gamble,
            "reaches_target": reaches_target,
            "clean_reach": clean_reach,
            "occupies_arashiyama_slot": occ_slot_fb,
            "unit_cost": unit_cost,
        })
    if not cands:
        return None
    # 排序：稳定药优先 > 无负属性达标优先 > 达标且不过度扣分 > 真实每 EV 成本最优 > 不占岚山补货槽优先 > 边际净 EV 更高 > 标价更低
    cands.sort(
        key=lambda x: (
            x["is_gamble"],
            not x["clean_reach"],
            not x["reaches_target"],
            x["unit_cost"],
            1 if x.get("occupies_arashiyama_slot") else 0,
            -x["marg_ev"],
            x["price"],
        )
    )
    return cands[0]


def is_recommended_free_store_item(it: dict, state: Optional[dict] = None) -> bool:
    """
    判断商店货架上的 0 金商品（含白神 0★ 免费特供、1151/1152/31056/31057 老板的赠礼、31222 买5赠礼、龙宫寺集团买单 state_id=377 全场 0 金、名雪减至 0 金常驻货架）
    当前回合是否值得无条件作为「0金免费领」推荐：
    - 1151/1152/31056/31057/31222 与白神 0★ 非回体强力商品：纯正向福利，恒为 True（雪原吃 PPA 项另由 is_blizzard_deferred_free_gift 延后）；
    - 1201/1202/31073/31074 苦味饮料（stat_delta < 0）：即便 0 金仍会倒扣 -10/-15 随机属性，绝不作为无条件白嫖推荐，
      转由常规补体药链路（stamina_items / find_best_stamina_potion）按 ΔV_ps + stat_ev > 0 严格裁决；
    - 无负属性补体药（精力饮料/怪味饮料/白神特制饮料/酸奶）：
      * 决赛日/无剩余训练时，纯回体药无收益跳过，酸奶仅在属性未全满时推荐；
      * 纯回体药（stat_delta == 0）统一走 _calc_free_pure_stamina_qty：非刷店前夜且非买单末日（含比赛日/常规平日/W1周末/W2~W6周六）
        一律不催无条件领，留作免费活期体力血库由常规补体药链路在低体救训/保被动线时按需支取；刷店前夜/买单末日缺体 >= 8 放行；
      * 正属性酸奶（stat_delta > 0）多日买单且非次日刷店时防大额溢出，买单末日/刷店前夕即使满体也可领免费属性；
    - 持续 Buff：无剩余训练、已激活同类 state_id、窗口内覆盖 0 次训练、或带 +10% 耗体副作用的器材指导教程在无暴击器材时，均不推荐；
    - 器材熟练度/设施书：无剩余训练（ch5/ch6 R48 非百目鬼 / R49；ch7 R43）时不推荐；
    - 单项属性秘籍：目标单维已触及 prop_max 时（实得 +0）不推荐。
    """
    if not is_store_item_buyable(it):
        return False
    iid = int(it.get("id", 0) or 0)
    price = int(it.get("price", 0) or 0)
    st = state if isinstance(state, dict) else {}
    is_bliz = is_blizzard_chapter(st)
    meta = get_store_item_meta(iid, st)
    is_shira_sp, is_shira_free = is_shirakami_special_store_item(iid, price, st)
    if is_shira_sp and not is_shira_free:
        if price == 0 and iid in SHIRAKAMI_SUPER_DRINK_PS:
            # 2★ 超·白神特制饮料 (30063) 被名雪/买单减至 0 金：按纯回体稳药走统一防溢体/刷店前夜限购门控，绝不无条件催领
            ps_v = SHIRAKAMI_SUPER_DRINK_PS[iid]
            meta = {"name": "超·白神特制饮料", "cat": "stamina", "ps": ps_v, "max_ps": ps_v, "orig_price": 30, "stat_delta": 0}
        else:
            # 2★ 非回体白神超强力商品原价 30 金（被名雪/买单减至 0 金），会触发岚山补货占槽且应走 2★ 专卖/统筹通道，
            # 严禁混入 0★ 免费必领通道无限刷屏「白神0金强力商品必领」
            return False
    elif is_shira_free and iid in SHIRAKAMI_SPECIAL_DRINK_PS:
        ps_v = SHIRAKAMI_SPECIAL_DRINK_PS[iid]
        meta = {"name": "白神特制饮料", "cat": "stamina", "ps": ps_v, "max_ps": ps_v, "stat_delta": 0}
    elif is_shira_free or (meta and (meta.get("cat") == "free" or meta.get("is_free_gift"))) or (
        (not is_bliz) and iid in (1151, 1152)
    ):
        return True
    if price != 0:
        return False
    if not meta:
        if is_bliz and is_blizzard_deferred_free_gift(it, st):
            return False
        return True

    cat = str(meta.get("cat") or "")
    exp_r = int(st.get("exp_round", 0) or 0)
    has_sat_train = has_doumeki_in_lineup(st)
    if is_bliz and int(st.get("chapter_cfg_id", 7) or 7) == 7:
        no_more_trains = (exp_r >= 43) or (exp_r >= 41 and not has_sat_train)
    else:
        no_more_trains = (exp_r >= 49) or (exp_r == 48 and not has_sat_train)
    active_states = st.get("active_states") or set()
    state_rounds = st.get("state_rounds") or {}
    free_spree_active = 377 in active_states
    free_spree_days_left = int(state_rounds.get(377, 1) or 1)
    shop_refreshes_next = is_shop_refresh_eve(st)

    if cat == "stamina":
        stat_delta = float(meta.get("stat_delta", 0) or 0)
        if stat_delta < 0.0:
            return False
        ps = int(st.get("ps", 130) or 0)
        ps_cap = get_ps_max(st)
        eff_ps, eff_max = get_store_potion_effective_ps(meta, st)
        gain_p = int(eff_max or eff_ps or meta.get("max_ps") or meta.get("ps") or 30)
        if stat_delta > 0.0:
            stat_ev = estimate_potion_stat_ev(meta, st)
            if no_more_trains:
                return stat_ev > 0.0
            if free_spree_active and free_spree_days_left > 1 and not shop_refreshes_next and (ps + gain_p > ps_cap + 10):
                return False
            return stat_ev > 0.0 or ps < ps_cap
        if no_more_trains:
            return False
        return calc_free_pure_stamina_qty(it, meta, st) > 0

    if cat == "buff":
        if no_more_trains:
            return False
        if is_match_day_round(st, exp_r) and not shop_refreshes_next:
            # 比赛日当天无训练且商店次日不刷新，0 金持续 Buff 留到次日训练前免费领不空转（仅 0 金买单最后 1 天例外）
            if not free_spree_active or free_spree_days_left > 1:
                return False
        sid_b = meta.get("state_id")
        if sid_b and sid_b in active_states:
            return False
        days = int(meta.get("days", 3) or 3)
        if exp_r > 0 and count_training_days_in_window(exp_r, days, has_sat_train=has_sat_train, state=st) <= 0:
            return False
        if meta.get("subcat") == "equip_boost_ps":
            crit_ready_cnt, tracked_cnt = get_crit_ready_equipment_count(st)
            if tracked_cnt > 0 and crit_ready_cnt == 0:
                return False
        return True

    if cat in ("bond", "facility"):
        return not no_more_trains

    if cat == "stat":
        if meta.get("mode") == "single":
            st_id = int(meta.get("stat", 0) or 0)
            props = st.get("props") or {}
            prop_max = st.get("prop_max") or {}
            if st_id and st_id in props and st_id in prop_max:
                if int(props.get(st_id, 0) or 0) >= int(prop_max.get(st_id, 9999) or 9999):
                    return False
        return True

    return True


def calc_recommended_free_store_qty(it: dict, state: Optional[dict] = None) -> int:
    """
    返回商店 0 金商品当前推荐领取件数（0 表示当前不应领取）：
    - 纯回体药仅在刷店前夜/买单末日按体槽余量限购件数，其余回合留作活期体力血库由补体药链路按需调用；
    - 其余符合 is_recommended_free_store_item 的 0 金福利返回货架库存 num。
    """
    if not is_recommended_free_store_item(it, state):
        return 0
    num = max(0, int(it.get("num", 0) or 0))
    if num <= 0:
        return 0
    st = state if isinstance(state, dict) else {}
    iid = int(it.get("id", 0) or 0)
    price = int(it.get("price", 0) or 0)
    pot_meta = get_stamina_potion_meta(iid, price, st)
    if pot_meta and float(pot_meta.get("stat_delta", 0) or 0) == 0.0:
        return calc_free_pure_stamina_qty(it, pot_meta, st)
    return num


def collect_blizzard_deferred_cash_gifts(
    state: Optional[dict],
    *,
    allow_ppa_mixed: bool = True,
    exclude_ids: Optional[set[int]] = None,
) -> list[dict]:
    """
    收集雪原货架上当前处于延后窗且具备确定金币收益 (gold_gain > 0) 的 0 金真免费红包：
    - Tier 1: 纯送钱礼 31056 (+50) / 31057 (+80)
    - Tier 2: 白神的馈赠 30015..30021 (+60..+84)
    - Tier 3: 混合属性+送钱礼 31208 年货福袋 (+20，吃属性 PPA，仅 allow_ppa_mixed=True 时纳入)
    严禁纳入纯属性礼 (31222/31223/31224/31226/31227/31228/31229/31231/30001..30007/30029..30035)、2★ 白神折 0 金商品、名雪折 0 金付费货或未收录 0 金新品。
    """
    st = state if isinstance(state, dict) else {}
    if not is_blizzard_chapter(st):
        return []
    excl = exclude_ids or set()
    entries: list[dict] = []
    for it in (st.get("store_items") or []):
        if not isinstance(it, dict) or not is_store_item_buyable(it):
            continue
        iid = int(it.get("id", 0) or 0)
        price = int(it.get("price", 0) or 0)
        num = max(0, int(it.get("num", 0) or 0))
        if iid <= 0 or num <= 0 or price != 0 or iid in excl:
            continue
        if not is_blizzard_deferred_free_gift(it, st):
            continue
        is_shira_sp, is_shira_free = is_shirakami_special_store_item(iid, price, st)
        if is_shira_sp and not is_shira_free:
            continue
        if is_store_item_arashiyama_restockable(it, st):
            continue
        meta = get_store_item_meta(iid, st) or {}
        tier = 0
        unit_gold = 0
        is_ppa_mixed = False
        nm = ""
        if iid in BLIZZARD_BOSS_GOLD_GIFT_IDS:
            tier = 1
            unit_gold = int(meta.get("gold_gain", 0) or (80 if iid == 31057 else 50))
            nm = clean_store_item_display_name(str(meta.get("name") or ("老板的赠礼+" if iid == 31057 else "老板的赠礼")))
        elif is_shira_free and iid in SHIRAKAMI_GOLD_GIFT_IDS:
            tier = 2
            unit_gold = int(SHIRAKAMI_GOLD_GIFT_GOLD.get(iid, 60))
            nm = resolve_shirakami_store_item_name(iid, price, st, fallback_free="白神的馈赠")
        elif meta.get("is_free_gift") and int(meta.get("gold_gain", 0) or 0) > 0:
            if not allow_ppa_mixed:
                continue
            tier = 3
            unit_gold = int(meta.get("gold_gain", 0) or 0)
            is_ppa_mixed = bool(meta.get("uses_store_ppa", False))
            nm = clean_store_item_display_name(str(meta.get("name") or f"道具#{iid}"))
        else:
            continue
        if unit_gold <= 0:
            continue
        entries.append({
            "id": iid,
            "name": nm,
            "num": min(num, 5),
            "price": 0,
            "unit_gold": unit_gold,
            "tier": tier,
            "is_ppa_mixed": is_ppa_mixed,
        })
    entries.sort(key=lambda x: (x["tier"], x["unit_gold"], x["id"]))
    return entries


def get_blizzard_deferred_cash_gift_pool(
    state: Optional[dict],
    *,
    allow_ppa_mixed: bool = True,
    exclude_ids: Optional[set[int]] = None,
) -> tuple[int, list[dict]]:
    """返回雪原货架当前可提前解封的延后送钱礼总金币与明细列表。"""
    entries = collect_blizzard_deferred_cash_gifts(
        state, allow_ppa_mixed=allow_ppa_mixed, exclude_ids=exclude_ids
    )
    total_gold = sum(int(e["unit_gold"]) * int(e["num"]) for e in entries)
    return total_gold, entries


def pick_blizzard_cash_unlock_gifts(
    state: Optional[dict],
    deficit_gold: int,
    *,
    allow_ppa_mixed: bool = True,
    require_full_cover: bool = True,
    exclude_ids: Optional[set[int]] = None,
) -> list[dict]:
    """
    动态缺钱提前解封送钱礼（纯函数）：
    - 按拆包优先级分层：Tier 1 纯送钱礼(31056/31057) → Tier 2 白神的馈赠(30015..30021) → Tier 3 年货福袋(31208，仅 allow_ppa_mixed=True)；
    - 同档内按最小溢出凑够当前缺口立即停止；
    - 若 require_full_cover=True 且全部允许红包加完仍凑不够 deficit_gold，返回 []（绝不白拆红包）。
    """
    need = int(deficit_gold or 0)
    if need <= 0:
        return []
    entries = collect_blizzard_deferred_cash_gifts(
        state, allow_ppa_mixed=allow_ppa_mixed, exclude_ids=exclude_ids
    )
    if not entries:
        return []
    max_total = sum(int(e["unit_gold"]) * int(e["num"]) for e in entries)
    if require_full_cover and max_total < need:
        return []

    picked_counts: dict[int, int] = {}
    meta_by_id: dict[int, dict] = {e["id"]: e for e in entries}
    rem_need = need

    for tier_val in (1, 2, 3):
        if rem_need <= 0:
            break
        tier_entries = [e for e in entries if e["tier"] == tier_val]
        if not tier_entries:
            continue
        tier_units: list[tuple[int, int]] = []
        for e in tier_entries:
            for _ in range(int(e["num"])):
                tier_units.append((int(e["id"]), int(e["unit_gold"])))
        tier_sum = sum(g for _, g in tier_units)
        if tier_sum <= rem_need:
            for iid_u, g_u in tier_units:
                picked_counts[iid_u] = picked_counts.get(iid_u, 0) + 1
                rem_need -= g_u
        else:
            # 同档内找总金币 >= rem_need 且溢出最小、件数最少的子集（货架通常 <= 6 件，DFS 精确零误差）
            best_sub: Optional[tuple[int, int, tuple[int, ...]]] = None
            n_u = len(tier_units)

            def _dfs_sub(idx: int, cur_g: int, cur_ids: list[int]) -> None:
                nonlocal best_sub
                if cur_g >= rem_need:
                    cand = (cur_g, len(cur_ids), tuple(cur_ids))
                    if best_sub is None or cand < best_sub:
                        best_sub = cand
                    return
                if idx >= n_u:
                    return
                if best_sub is not None and cur_g >= best_sub[0]:
                    return
                iid_k, g_k = tier_units[idx]
                cur_ids.append(iid_k)
                _dfs_sub(idx + 1, cur_g + g_k, cur_ids)
                cur_ids.pop()
                _dfs_sub(idx + 1, cur_g, cur_ids)

            _dfs_sub(0, 0, [])
            if best_sub is not None:
                for iid_u in best_sub[2]:
                    picked_counts[iid_u] = picked_counts.get(iid_u, 0) + 1
                rem_need = 0

    if not picked_counts:
        return []
    out: list[dict] = []
    for e in entries:
        cnt = picked_counts.get(e["id"], 0)
        if cnt <= 0:
            continue
        out.append({
            "id": e["id"],
            "name": e["name"],
            "count": cnt,
            "price": 0,
            "unit_gold": e["unit_gold"],
            "gold_gain": e["unit_gold"] * cnt,
            "tier": e["tier"],
            "is_ppa_mixed": e["is_ppa_mixed"],
        })
    return out


def calc_shop_bond_item_ev(
    iid: int,
    price: int,
    state: dict,
    trammel_override: dict = None,
    strategy: Optional[dict] = None,
    *,
    include_shelf_restock: bool = True,
) -> dict:
    """
    基于 supactor_dict 实时器材熟练度 (0..100) 与本局剩余训练回合数，
    精确计算商店『全器材熟练+5/+10/+15』(1113/1111/1112 / 雪原 31045/31043/31044) 的动态有效属性当量 (EV)：
    - 区分 NON_CRIT_EQUIPMENT_IDS（哨子 11004 / 雪原薪火之灯 11010 独立里程碑；其余不可暴击器材计 0 EV）；
    - 可暴击器材按每训固定 +13 离散台阶为主值 + 15% 空转垫步残值计价，剩余回合来不及满彩自动归零；
    - 接入实机零误差实锤的羽田/清水升阶双分支与 effect_type=66 商品效果乘区（不含 store_ppa），并感知高概率升阶满熟里程碑。
    """
    rem_turns = get_remaining_trains(state)
    if rem_turns <= 0:
        return {
            "ev": 0.0,
            "eff_total": 0,
            "maxed_new": 0,
            "saved_clicks": 0,
            "w_gain": 0,
            "tag": "末周0训",
            "p_upgrade": 0.0,
            "gain_base": 0,
            "gain_up": 0,
            "exp_maxed_new": 0.0,
            "up_maxed_new": 0,
            "up_whistle_tag": "",
            "has_milestone": False,
        }

    w_strat = (strategy or {}).get("weights") or {}
    raw_map = trammel_override if trammel_override is not None else (
        state.get("supactor_trammel") or state.get("supactor_card_trammel") or {}
    )
    card_to_cfg = state.get("supactor_card_to_cfg", {})

    # 统一从单源分支器获取 (g_base_eff, g_up_eff, p_bond_upgrade)（含羽田/清水升阶与实锤 eff66 商店效果乘区）
    g_base_eff, g_up_eff, p_bond_upgrade = get_shop_bond_gain_branches(
        iid, state, include_shelf_restock=include_shelf_restock
    )

    if raw_map:
        ordered_items = sorted(
            raw_map.items(),
            key=lambda kv: (
                1 if is_non_crit_equip(int(card_to_cfg.get(kv[0], kv[0])), state) else 0,
                -min(100, max(0, int(kv[1]))),
            ),
        )
        step_click_shop = 20 if 421 in (state.get("active_states") or set()) else 13

        def _eval_bond_gain_once(g_val: int) -> dict:
            m_eff = float(count_maxed_crit_cards(raw_map, card_to_cfg, state=state))
            eff_total = 0
            maxed_new = 0
            saved_clicks = 0
            w_gain = 0
            ev_sum = 0.0
            whistle_tag = ""
            for k_id, cur_t in ordered_items:
                cfg_id = card_to_cfg.get(k_id, k_id)
                cur_v = min(100, max(0, int(cur_t)))
                if cur_v >= 100:
                    continue
                eff_g = min(g_val, 100 - cur_v)
                eff_total += eff_g
                new_v = cur_v + eff_g
                if not is_non_crit_equip(int(cfg_id), state):
                    if new_v >= 100:
                        maxed_new += 1
                    n_before = -(-max(0, 100 - cur_v) // step_click_shop)
                    n_after = -(-max(0, 100 - new_v) // step_click_shop)
                    saved_clicks += max(0, n_before - n_after)
                if int(cfg_id) == 11004 and not is_blizzard_chapter(state):
                    w_gain = eff_g
                ev_k, w_tag_k = eval_single_card_trammel_gain_ev(
                    cfg_id, cur_v, eff_g, rem_turns, state, w_strat,
                    already_maxed_crit_cnt=m_eff,
                    whistle_70_ev=8.0, whistle_100_ev=10.0,
                    strategy=strategy,
                )
                ev_sum += ev_k
                if w_tag_k:
                    whistle_tag = w_tag_k
                m_eff += trammel_comp_increment(cfg_id, cur_v, eff_g, state=state)
            return {
                "ev": round(ev_sum, 1),
                "eff_total": eff_total,
                "maxed_new": maxed_new,
                "saved_clicks": saved_clicks,
                "w_gain": w_gain,
                "whistle_tag": whistle_tag,
            }

        base_res = _eval_bond_gain_once(g_base_eff)
        ev = base_res["ev"]
        up_res: Optional[dict] = None
        if p_bond_upgrade > 0.0 and g_up_eff > g_base_eff and base_res["eff_total"] > 0:
            up_res = _eval_bond_gain_once(g_up_eff)
            exp_ev = round((1.0 - p_bond_upgrade) * base_res["ev"] + p_bond_upgrade * up_res["ev"], 1)
            if exp_ev > ev:
                ev = exp_ev

        eff_total = base_res["eff_total"]
        maxed_new = base_res["maxed_new"]
        saved_clicks = base_res["saved_clicks"]
        w_gain = base_res["w_gain"]
        whistle_tag = base_res["whistle_tag"]
        up_maxed_new = int(up_res["maxed_new"]) if up_res is not None else maxed_new
        up_whistle_tag = str(up_res["whistle_tag"]) if up_res is not None else whistle_tag
        exp_maxed_new = (
            round((1.0 - p_bond_upgrade) * maxed_new + p_bond_upgrade * up_maxed_new, 2)
            if up_res is not None
            else float(maxed_new)
        )
        base_has_ms = (maxed_new > 0) or bool(whistle_tag)
        up_has_ms = (up_res is not None) and ((up_maxed_new > 0) or bool(up_whistle_tag))
        has_milestone = bool(base_has_ms or (p_bond_upgrade >= 0.50 and up_has_ms))

        tag_parts = [f"+{eff_total}熟"]
        if saved_clicks > 0:
            tag_parts.append(f"省{saved_clicks}训")
        elif maxed_new == 0 and not whistle_tag and not (p_bond_upgrade >= 0.50 and up_has_ms):
            tag_parts.append("省0训")
        if whistle_tag:
            tag_parts.append(whistle_tag)
        elif maxed_new > 0:
            tag_parts.append(f"满{maxed_new}张")
        elif p_bond_upgrade >= 0.50 and up_has_ms:
            if up_whistle_tag:
                tag_parts.append(f"升阶{up_whistle_tag}")
            elif up_maxed_new > 0:
                tag_parts.append(f"升阶满{up_maxed_new}张")
        return {
            "ev": ev,
            "eff_total": eff_total,
            "maxed_new": maxed_new,
            "saved_clicks": saved_clicks,
            "w_gain": w_gain,
            "tag": "·".join(tag_parts),
            "p_upgrade": round(p_bond_upgrade, 3),
            "gain_base": g_base_eff,
            "gain_up": g_up_eff,
            "exp_maxed_new": exp_maxed_new,
            "up_maxed_new": up_maxed_new,
            "up_whistle_tag": up_whistle_tag,
            "has_milestone": has_milestone,
        }

    def _approx_bond_ev(g_val: int) -> float:
        approx_one = calc_equip_trammel_option_ev(45, g_val, rem_turns, w_strat, fractional_step=True)["ev"]
        small_disc = 0.75 if g_val < 10 else 1.0
        return round((4.0 * approx_one * small_disc) + g_val * 0.45 * min(1.0, rem_turns / 20.0), 1)

    eff_total = 5 * g_base_eff
    ev = _approx_bond_ev(g_base_eff)
    if p_bond_upgrade > 0.0 and g_up_eff > g_base_eff:
        ev = max(ev, round((1.0 - p_bond_upgrade) * ev + p_bond_upgrade * _approx_bond_ev(g_up_eff), 1))
    return {
        "ev": ev,
        "eff_total": eff_total,
        "maxed_new": 0,
        "saved_clicks": 0,
        "w_gain": g_base_eff,
        "tag": f"约+{eff_total}熟",
        "p_upgrade": round(p_bond_upgrade, 3),
        "gain_base": g_base_eff,
        "gain_up": g_up_eff,
        "exp_maxed_new": 0.0,
        "up_maxed_new": 0,
        "up_whistle_tag": "",
        "has_milestone": False,
    }


def calc_shop_ps_cap_delta_adjustment(
    ps_cap_delta: int,
    cnt: int,
    state: dict,
    strategy: Optional[dict],
    rem_trains_now: int,
) -> tuple[float, float]:
    """计算商店道具永久精力上限增减（如雪原 #31220 苦荞茶 ps_cap_delta=-10）的独立 EV 调整与扣分。

    严禁受商店流正面乘区放大，须在 calc_store_lineup_mult 之后独立结算：
    1) 复用已校准的 calc_gasha_ps_cap_bonus 周期复利模型；
    2) 当上限被压入低区 (<110) 时按每 10 点 +15%（封顶 2.0x）递增扣分，防早中期掏空蓄水池；
    3) 若当下体力 > 新上限且仍有后续训练，额外计入超顶瞬时削体损失（决赛清仓 rem_trains_now==0 自动免扣）。
    返回 (ev_delta, cap_penalty_ev)，其中扣分以正值记在 cap_penalty_ev、以负值记在 ev_delta。
    """
    delta = int(ps_cap_delta or 0)
    if delta == 0 or rem_trains_now <= 0:
        return 0.0, 0.0

    strat_eff = strategy if strategy is not None else get_default_strategy()
    exp_r_cap = max(1, infer_exp_round(state))
    week_no_cap = min(7, (exp_r_cap - 1) // 7 + 1)
    is_wk_cap = (exp_r_cap % 7) in (6, 0)
    cur_ps_cap = int(state.get("ps", 0) or 0)
    cur_cap_sim = get_ps_max(state)
    ev_delta = 0.0
    cap_penalty_ev = 0.0
    for _ in range(max(1, int(cnt or 1))):
        if delta < 0:
            cap_drop = abs(delta)
            new_cap = max(0, cur_cap_sim - cap_drop)
            base_pen = calc_gasha_ps_cap_bonus(cap_drop, state, week_no_cap, rem_trains_now)
            if base_pen > 0.0 and new_cap < 110:
                low_cap_mult = min(2.0, 1.0 + 0.15 * ((110.0 - float(new_cap)) / 10.0))
                base_pen = round(base_pen * low_cap_mult, 1)
            cap_penalty_ev += base_pen
            if cur_ps_cap > new_cap:
                spill_ev = calc_stamina_potential_delta(
                    cur_ps_cap, new_cap, state, is_weekend=is_wk_cap, strategy=strat_eff
                )
                cap_penalty_ev += max(0.0, -spill_ev)
                cur_ps_cap = new_cap
            cur_cap_sim = new_cap
        else:
            ev_delta += calc_gasha_ps_cap_bonus(delta, state, week_no_cap, rem_trains_now)
            cur_cap_sim += delta
    if cap_penalty_ev > 0.0:
        ev_delta -= cap_penalty_ev
    return ev_delta, cap_penalty_ev


def calc_shop_stat_item_ev(
    iid: int,
    state: dict,
    strategy: Optional[dict] = None,
    *,
    cur_props: Optional[dict] = None,
    cnt: int = 1,
    rem_trains_override: Optional[int] = None,
    restock_pct_override: Optional[int] = None,
    prop_max_override: Optional[dict] = None,
    round_num_override: Optional[int] = None,
    rec_stats_override: Optional[tuple] = None,
    store_mult_by_tier: Optional[dict] = None,
) -> dict:
    """
    计算平日/周末商店纯属性道具 (cat=='stat') 的动态有效属性 EV（复用 calc_stat_gain_ev、商店流物理乘区与雪原 store_ppa）。
    """
    is_bliz = is_blizzard_chapter(state)
    meta = get_store_item_meta(iid, state)
    if not meta or meta.get("cat") != "stat":
        return {"ev": 0.0, "real_gain": 0.0, "raw_gain": 0, "next_props": dict(cur_props or state.get("props", {})), "tag": ""}
    strat_eff = strategy if strategy is not None else get_default_strategy()
    props_in = dict(cur_props if cur_props is not None else (state.get("props") or {}))
    prop_max = prop_max_override if prop_max_override is not None else (state.get("prop_max") or {})
    round_num = int(state.get("round", 1) or 1) if round_num_override is None else int(round_num_override)
    rem_trains_now = get_remaining_trains(state) if rem_trains_override is None else int(rem_trains_override)
    rec_stats = get_char_rec_stats(state) if rec_stats_override is None else rec_stats_override

    mode = meta.get("mode", "single")
    st_id = int(meta.get("stat", 0) or 0)
    raw_gain_meta = meta.get("gain")
    raw_per_stat_meta = meta.get("per_stat")
    if raw_gain_meta is None and raw_per_stat_meta is None:
        return {"ev": 0.0, "real_gain": 0.0, "raw_gain": 0, "next_props": dict(props_in), "tag": "数值待核验"}
    raw_per = int(raw_gain_meta if raw_gain_meta is not None else (raw_per_stat_meta or 20))
    per_stat = int(raw_per_stat_meta if raw_per_stat_meta is not None else raw_per)
    base_ppa_pct, eff66_pct = (0, 0)
    if is_bliz and meta.get("uses_store_ppa"):
        ppa_bucket = int(meta.get("ppa_bucket", 2) or 2)
        base_ppa_pct, eff66_pct = get_blizzard_store_ppa_parts(state, ppa_bucket)
    ppa_pct = base_ppa_pct + eff66_pct
    restock_pct = (
        max(0, int(restock_pct_override))
        if restock_pct_override is not None
        else get_shelf_item_restock_effect_pct(int(iid), state)
    )
    eff_ppa_tot = base_ppa_pct + eff66_pct + restock_pct
    eff_raw_per = (
        calc_blizzard_store_boosted(raw_per, base_ppa_pct, eff66_pct=eff66_pct, extra_pct=restock_pct)
        if eff_ppa_tot > 0
        else raw_per
    )
    eff_per_stat = (
        calc_blizzard_store_boosted(per_stat, base_ppa_pct, eff66_pct=eff66_pct, extra_pct=restock_pct)
        if eff_ppa_tot > 0
        else per_stat
    )
    sim_p = dict(props_in)
    tot_ev = 0.0
    tot_real = 0.0

    for _ in range(max(1, cnt)):
        if mode == "all_6":
            for k in range(101, 107):
                ev_k, real_k = calc_stat_gain_ev(k, eff_per_stat, sim_p, prop_max, strat_eff, round_num, True, rem_trains_now)
                if is_bliz and eff_ppa_tot > 0:
                    real_k = apply_blizzard_ppa(
                        per_stat, base_ppa_pct, sim_p.get(k, 200), prop_cap=prop_max.get(k, 1600),
                        eff66_pct=eff66_pct, extra_pct=restock_pct,
                    )
                tot_ev += ev_k
                tot_real += real_k
                sim_p[k] = min(prop_max.get(k, 1600), sim_p.get(k, 200) + real_k)
        elif mode == "rec_2":
            for k in rec_stats:
                ev_k, real_k = calc_stat_gain_ev(k, eff_per_stat, sim_p, prop_max, strat_eff, round_num, True, rem_trains_now)
                if is_bliz and eff_ppa_tot > 0:
                    real_k = apply_blizzard_ppa(
                        per_stat, base_ppa_pct, sim_p.get(k, 200), prop_cap=prop_max.get(k, 1600),
                        eff66_pct=eff66_pct, extra_pct=restock_pct,
                    )
                tot_ev += ev_k
                tot_real += real_k
                sim_p[k] = min(prop_max.get(k, 1600), sim_p.get(k, 200) + real_k)
        elif mode == "dual_observed":
            obs_dims = tuple(int(x) for x in (meta.get("observed_stats") or rec_stats[:2]))
            for k in obs_dims:
                ev_k, real_k = calc_stat_gain_ev(k, eff_per_stat, sim_p, prop_max, strat_eff, round_num, True, rem_trains_now)
                if is_bliz and eff_ppa_tot > 0:
                    real_k = apply_blizzard_ppa(
                        per_stat, base_ppa_pct, sim_p.get(k, 200), prop_cap=prop_max.get(k, 1600),
                        eff66_pct=eff66_pct, extra_pct=restock_pct,
                    )
                tot_ev += ev_k
                tot_real += real_k
                sim_p[k] = min(prop_max.get(k, 1600), sim_p.get(k, 200) + real_k)
        elif mode == "rec_1":
            ev_sum = 0.0
            real_sum = 0.0
            step_reals = {}
            for k in rec_stats:
                ev_k, real_k = calc_stat_gain_ev(k, eff_raw_per, sim_p, prop_max, strat_eff, round_num, True, rem_trains_now)
                if is_bliz and eff_ppa_tot > 0:
                    real_k = apply_blizzard_ppa(
                        raw_per, base_ppa_pct, sim_p.get(k, 200), prop_cap=prop_max.get(k, 1600),
                        eff66_pct=eff66_pct, extra_pct=restock_pct,
                    )
                ev_sum += 0.5 * ev_k
                real_sum += 0.5 * real_k
                step_reals[k] = real_k
            tot_ev += ev_sum
            tot_real += real_sum
            for k, rk in step_reals.items():
                sim_p[k] = min(prop_max.get(k, 1600), int(round(sim_p.get(k, 200) + 0.5 * rk)))
        elif mode == "rand_1":
            ev_sum = 0.0
            real_sum = 0.0
            for k in range(101, 107):
                ev_k, real_k = calc_stat_gain_ev(k, eff_raw_per, sim_p, prop_max, strat_eff, round_num, True, rem_trains_now)
                if is_bliz and eff_ppa_tot > 0:
                    real_k = apply_blizzard_ppa(
                        raw_per, base_ppa_pct, sim_p.get(k, 200), prop_cap=prop_max.get(k, 1600),
                        eff66_pct=eff66_pct, extra_pct=restock_pct,
                    )
                ev_sum += ev_k / 6.0
                real_sum += real_k / 6.0
            tot_ev += ev_sum
            tot_real += real_sum
        else:
            ev_k, real_k = calc_stat_gain_ev(st_id, eff_raw_per, sim_p, prop_max, strat_eff, round_num, True, rem_trains_now)
            if is_bliz and eff_ppa_tot > 0:
                real_k = apply_blizzard_ppa(
                    raw_per, base_ppa_pct, sim_p.get(st_id, 200), prop_cap=prop_max.get(st_id, 1600),
                    eff66_pct=eff66_pct, extra_pct=restock_pct,
                )
            tot_ev += ev_k
            tot_real += real_k
            sim_p[st_id] = min(prop_max.get(st_id, 1600), sim_p.get(st_id, 200) + real_k)

    arch_key_st, _, _ = fast_strategy_archetype(strat_eff)
    if arch_key_st == "store":
        item_tier_st = classify_store_stat_tier(meta)
        # 实机铁证：全能饮料+(1022/31008, +6/项) 触发 1011 羽田/1023 清水升阶为全能饮料++(+10/项)，真实跳幅 +66.7%
        up_jump_ov = 0.67 if (item_tier_st == "mid" and mode == "all_6" and per_stat == 6) else None
        if store_mult_by_tier is not None and up_jump_ov is None and item_tier_st in store_mult_by_tier:
            tot_ev *= store_mult_by_tier[item_tier_st]
        elif store_mult_by_tier is not None and up_jump_ov is not None and "mid_all6_6" in store_mult_by_tier:
            tot_ev *= store_mult_by_tier["mid_all6_6"]
        else:
            tot_ev *= calc_store_lineup_mult(
                state,
                strat_eff,
                item_tier_st,
                is_state_item=False,
                upgrade_jump_override=up_jump_ov,
            )

    ps_cap_delta = int(meta.get("ps_cap_delta", 0) or 0)
    cap_ev_delta, cap_penalty_ev = calc_shop_ps_cap_delta_adjustment(
        ps_cap_delta, cnt, state, strat_eff, rem_trains_now
    )
    tot_ev += cap_ev_delta

    raw_tot = (eff_per_stat * 6 if mode == "all_6" else (eff_per_stat * 2 if mode in ("rec_2", "dual_observed") else eff_raw_per)) * max(1, cnt)
    real_disp = int(round(tot_real)) if abs(tot_real - round(tot_real)) < 0.05 else round(tot_real, 1)
    has_real_ppa_boost = (
        (eff_per_stat > per_stat)
        if mode in ("all_6", "rec_2", "dual_observed")
        else (eff_raw_per > raw_per)
    )
    ppa_sfx = f"·加成+{ppa_pct}%" if (ppa_pct > 0 and has_real_ppa_boost) else ""
    if mode == "all_6":
        p_tot = eff_per_stat * max(1, cnt)
        if real_disp <= 0:
            tag = f"全属性+{p_tot}·⚠️已满+0"
        elif real_disp < raw_tot:
            tag = f"全属性+{p_tot}·实+{real_disp}{ppa_sfx}"
        else:
            tag = f"全属性+{p_tot}·共+{raw_tot}{ppa_sfx}"
    elif mode == "rec_1":
        full_recs = [STAT_NAMES.get(k, str(k)) for k in rec_stats if props_in.get(k, 200) >= prop_max.get(k, 1600)]
        if real_disp <= 0:
            tag = f"随机推+{raw_tot}·⚠️双推已满+0"
        elif full_recs:
            tag = f"随机推+{raw_tot}·⚠️{full_recs[0]}满·实均+{real_disp}"
        elif real_disp < raw_tot:
            tag = f"随机推+{raw_tot}·实均+{real_disp}"
        else:
            rec_s = "/".join(STAT_NAMES.get(k, str(k)) for k in rec_stats)
            tag = f"随机推+{raw_tot}·{rec_s}"
    elif mode in ("rec_2", "dual_observed"):
        lbl_d = "双推" if mode == "rec_2" else "双维"
        if real_disp <= 0:
            tag = f"{lbl_d}+{raw_tot}·⚠️已满+0"
        elif real_disp < raw_tot:
            tag = f"{lbl_d}+{raw_tot}·实+{real_disp}{ppa_sfx}"
        else:
            tag = f"{lbl_d}+{raw_tot}{ppa_sfx}"
    elif mode == "rand_1":
        tag = f"随机+{raw_tot}·实均+{real_disp}{ppa_sfx}" if real_disp < raw_tot else f"随机+{raw_tot}{ppa_sfx}"
    else:
        st_nm = STAT_NAMES.get(st_id, "属性")
        if real_disp <= 0:
            tag = f"+{raw_tot}{st_nm}·⚠️已满+0"
        elif real_disp < raw_tot:
            tag = f"+{raw_tot}{st_nm}·实+{real_disp}{ppa_sfx}"
        else:
            tag = f"+{raw_tot}{st_nm}{ppa_sfx}"

    if ps_cap_delta != 0:
        cap_tot = ps_cap_delta * max(1, cnt)
        tag += f"·上限{cap_tot:+d}"

    # 通用 accumulate 心愿任务推力（shop_buy / stat_gain；无活跃已知任务时 O(1) 返回 0.0，严守 0 漂移）
    if state.get("active_wish_tasks"):
        item_stat_deltas = {
            k: max(0, int(sim_p.get(k, 0)) - int(props_in.get(k, 0)))
            for k in range(101, 107)
            if int(sim_p.get(k, 0)) > int(props_in.get(k, 0))
        }
        wish_shop_bonus, _ = calc_wish_accumulate_action_bonus(
            state,
            "shop_buy",
            stat_gains=item_stat_deltas,
            action_count=max(1, int(cnt)),
        )
        if wish_shop_bonus > 0.0:
            tot_ev += wish_shop_bonus

    return {
        "ev": round(tot_ev, 1),
        "real_gain": tot_real,
        "raw_gain": raw_tot,
        "next_props": sim_p,
        "tag": tag,
        "ps_cap_penalty": round(cap_penalty_ev, 1),
    }


def eval_final_clearance_stamina_stat_item(
    iid: int,
    state: dict,
    strategy: Optional[dict],
    cur_props: dict,
    cnt: int = 1,
    *,
    restock_pct_override: Optional[int] = None,
    prop_max_override: Optional[dict] = None,
) -> dict:
    """
    终局决赛清仓专用（无后续训练，体力=0价值）：
    计算带正向属性增量的体力药水（如 31200 牧场牛奶、1141/1142/31053/31054 酸奶）的精确属性 EV 与递推属性，
    口径与 calc_shop_stat_item_ev 对齐（含雪原 store_ppa + eff66 + 岚山 restock_item_effect_percent 与商店流物理乘区）。
    """
    meta = get_store_item_meta(iid, state)
    if not meta or meta.get("cat") != "stamina":
        return {"ev": 0.0, "real_gain": 0.0, "raw_gain": 0, "next_props": dict(cur_props), "tag": ""}
    raw_delta = float(meta.get("stat_delta", 0) or 0)
    if raw_delta <= 0.0:
        return {"ev": 0.0, "real_gain": 0.0, "raw_gain": 0, "next_props": dict(cur_props), "tag": ""}
    strat_eff = strategy if strategy is not None else get_default_strategy()
    is_bliz = is_blizzard_chapter(state)
    prop_max = prop_max_override if prop_max_override is not None else (state.get("prop_max") or {})
    round_num = int(state.get("round", 1) or 1)
    rec_stats = tuple(k for k in get_char_rec_stats(state) if k in (101, 102, 103, 104, 105, 106)) or (101, 102)
    mode = str(meta.get("mode") or "rand_1")
    base_i = int(round(raw_delta))
    base_ppa_pct, eff66_pct = (0, 0)
    if is_bliz and meta.get("uses_store_ppa"):
        bucket = int(meta.get("ppa_bucket", 3) or 3)
        base_ppa_pct, eff66_pct = get_blizzard_store_ppa_parts(state, bucket)
    restock_pct = (
        max(0, int(restock_pct_override))
        if restock_pct_override is not None
        else get_shelf_item_restock_effect_pct(int(iid), state)
    )
    eff_ppa_tot = base_ppa_pct + eff66_pct + restock_pct
    eff_raw = (
        calc_blizzard_store_boosted(base_i, base_ppa_pct, eff66_pct=eff66_pct, extra_pct=restock_pct)
        if eff_ppa_tot > 0
        else base_i
    )
    target_sids = rec_stats if mode == "rec_1" else (101, 102, 103, 104, 105, 106)
    sim_p = dict(cur_props)
    tot_ev = 0.0
    tot_real = 0.0
    inv_n = 1.0 / float(len(target_sids))
    for _ in range(max(1, int(cnt))):
        step_ev = 0.0
        step_real = 0.0
        step_reals = {}
        for k in target_sids:
            ev_k, real_k = calc_stat_gain_ev(
                k, eff_raw, sim_p, prop_max, strat_eff, round_num, True, 0
            )
            if is_bliz and eff_ppa_tot > 0:
                real_k = apply_blizzard_ppa(
                    base_i, base_ppa_pct, sim_p.get(k, 200), prop_cap=prop_max.get(k, 1600),
                    eff66_pct=eff66_pct, extra_pct=restock_pct,
                )
            step_ev += ev_k * inv_n
            step_real += real_k * inv_n
            step_reals[k] = real_k
        tot_ev += step_ev
        tot_real += step_real
        if mode == "rec_1":
            for k, rk in step_reals.items():
                sim_p[k] = min(prop_max.get(k, 1600), int(round(sim_p.get(k, 200) + rk * inv_n)))
    arch_key_st, _, _ = fast_strategy_archetype(strat_eff)
    if arch_key_st == "store" and mode == "rec_1":
        # 2027-01-02 双局实机日志 0 误差分流：
        # - 31200 牧场牛奶（mode=="rec_1"，雪原强化20级特殊商品）实测吃商店流升阶/效果倍率（+35 / 岚山+25%->+40），
        #   升阶跳幅 30->40 (+33%) 与 high 档一致，须同步乘 calc_store_lineup_mult("high") 避免同店排单被压低；
        # - 31053/31054 酸奶（mode=="rand_1"，普通回体药）在顶配商店流实测仅吃 store_ppa + restock_pct（+8 / +9），
        #   严禁套用属性书 2.3x 大倍率导致 R48 重打工买酸奶误压高优街机。
        tot_ev *= calc_store_lineup_mult(state, strat_eff, "high", is_state_item=False)
    raw_tot = eff_raw * max(1, int(cnt))
    real_disp = int(round(tot_real)) if abs(tot_real - round(tot_real)) < 0.05 else round(tot_real, 1)
    lbl = "随机推" if mode == "rec_1" else "随机"
    tag = f"{lbl}+{raw_tot}·实均+{real_disp}" if real_disp < raw_tot else f"{lbl}+{raw_tot}"
    return {
        "ev": round(tot_ev, 1),
        "real_gain": tot_real,
        "raw_gain": raw_tot,
        "next_props": sim_p,
        "tag": tag,
    }
