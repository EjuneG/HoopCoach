#!/usr/bin/env python3
"""
HoopCoach / LQSNCoach — 实时育成军师悬浮 HUD 薄门面与 CLI 入口 (Read-Only Live Training Advisor)

架构分层（严格单向 DAG，0 循环依赖，导入期零弹窗副作用）：
  coach_catalogs -> edu_state_machine -> ev_engine -> run_replayer / linux_diegetic_hud -> live_coach（薄门面）

用法：
  1. 实时军师模式（默认弹出贴身角标 HUD + 终端同步输出）：
     python3 src/live_coach.py
  2. 复盘最近一局日志中的训练选择：
     python3 src/live_coach.py --replay-latest
"""

from __future__ import annotations

import argparse
import json
import os
import sys

_SRC_DIR = os.path.dirname(os.path.abspath(__file__))
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

import storage_io  # noqa: E402
import profile_store  # noqa: E402
import crowd_dict  # noqa: E402
import re  # noqa: E402
import coach_catalogs  # noqa: E402
from coach_catalogs import (  # noqa: E402
    ACTIVE_FOCUS_CFG,
    ACTIVE_FOCUS_SOURCE_SIG,
    ACTIVE_STRATEGY_RISK_KEYS,
    ACTIVE_STRATEGY_WEIGHT_KEYS,
    ALL_ALLOWED_STRATEGY_WEIGHT_KEYS,
    BASE_DIR,
    CHARACTER_DB,
    CHAR_DB_FILE,
    CLARICE_PS_THRESH_BY_LV,
    CONFIG_DIR,
    COORDS_FILE,
    CUSTOM_STRATEGY_DIR,
    CUSTOM_STRATEGY_PREFIX,
    CUSTOM_STRATEGY_SCHEMA_VERSION,
    CUSTOM_STRATEGY_SUPPORTED_KINDS,
    DEFAULT_DIEGETIC_ANCHORS,
    DEFAULT_FOCUS_BONUS,
    DEFAULT_FOCUS_STAT,
    DEFAULT_P5_FACILITY_WEIGHTS,
    EQUIP_POOL_CACHE,
    EQUIP_PREF_STAT_CACHE,
    EVENTS_FILE,
    LOCAL_EVENTS_FILE,
    FACILITY_MAIN_DELTA_IDX6,
    FACILITY_MAIN_DELTA_NORMAL,
    FACILITY_PS_COST_DELTA_NORMAL,
    FACILITY_PS_HEAL_DELTA_IDX6,
    FACILITY_STAT_TOPOLOGY,
    FACILITY_SUB_DELTA_IDX6,
    FACILITY_SUB_DELTA_NORMAL,
    FACILITY_UPGRADE_STEPS,
    FIXED_STAT_BASE_W,
    FOCUS_STAT_ALIASES,
    GASHAPON_CFG_NOTES,
    HUD_CONFIG_EXAMPLE_FILE,
    HUD_CONFIG_FILE,
    HUD_CONFIG_MIGRATIONS,
    HUD_CONFIG_SCHEMA_VERSION,
    HUD_FALLBACK_LOG,
    HUD_PID_FILE,
    HUD_RECOMMENDATION_SPECS,
    HUD_REC_ALIAS_MAP,
    IS_WINDOWS,
    KNOWN_EVENT_NOTES,
    LEGACY_DEAD_STRATEGY_RISK_KEYS,
    LEGACY_DEAD_STRATEGY_WEIGHT_KEYS,
    LOG_DIR,
    MINIGAME_CFG_CATALOG,
    MOCHIZUKI_PS_THRESH_BY_LV,
    NON_CRIT_EQUIPMENT_IDS,
    OPTIONAL_STRATEGY_WEIGHT_OVERRIDE_KEYS,
    SHARED_TEMPLATE_NO_PERSIST_TYPES,
    SHOP_BUFF_STATE_META,
    SHORT_STAT_NAMES,
    STAT_NAMES,
    STAT_NAME_TO_ID,
    STORE_ITEM_CATALOG,
    STRATEGY_CATALOG,
    STRATEGY_CLI_ALIASES,
    STRATEGY_DIR,
    STRATEGY_OPTIONS,
    SafeOutputStream,
    TRAIN_NAMES,
    apply_hud_config_cli_action,
    apply_hud_focus_cli_action,
    apply_hud_skill_mode_cli_action,
    apply_hud_strategy_cli_action,
    apply_hud_style_cli_action,
    deep_merge_coords,
    discover_custom_strategies,
    ensure_hud_config_synced,
    format_lineup_summary,
    get_active_focus,
    get_char_rec_stats,
    get_char_short_name,
    get_custom_strategy_diagnostics,
    get_default_hud_config,
    get_default_hud_config_from_template,
    get_effective_custom_strategy_dir,
    get_effective_events_file,
    get_effective_hud_config_file,
    get_effective_local_events_file,
    get_effective_log_dir,
    get_effective_strategy_dir,
    get_equip_pref_stat,
    get_strategy_meta,
    get_whistle_awake_level,
    is_experimental_strategy,
    is_hud_rec_enabled,
    is_valid_custom_strategy_in_dir,
    list_strategy_options,
    load_character_db,
    load_event_db,
    load_hud_config,
    load_strategy,
    load_ui_anchor_coords,
    migrate_hud_config_dict,
    normalize_focus_dict,
    normalize_hud_config_dict,
    normalize_skill_mode,
    normalize_strategy_name,
    print_hud_config_summary,
    refresh_active_focus_if_stale,
    resolve_hud_rec_keys,
    resolve_strategy_name,
    run_hud_config_interactive_menu,
    save_event_db,
    save_hud_config,
    sync_active_focus_from_cfg,
)
from edu_log_parser import (  # noqa: E402
    apply_facility_book_purchase,
    parse_train_cmd_block,
)
try:
    from edu_log_parser import RoleIdentityTracker  # noqa: E402
except ImportError:  # pragma: no cover - fallback until edu_log_parser.RoleIdentityTracker lands
    class RoleIdentityTracker:
        """Compact compatible fallback for log-based role identity tracking.

        Tracks `cs_choose_role`, `sc_enter_game`, and same-eid `[SDK_JF] CommitEvent`
        `roleName` updates while strictly ignoring `friend.cs_batch_get_role_info`.
        """

        _EID_RE = re.compile(r"[\"']?\b(?:eid|uid|role_id|roleId)\b[\"']?\s*[=:]\s*[\"']?([A-Za-z0-9_-]{1,64})[\"']?")
        _SDK_ROLE_ID_RE = re.compile(r"[\"']?\broleId\b[\"']?\s*[=:]\s*[\"']?([A-Za-z0-9_-]{1,64})[\"']?")
        _SDK_ROLE_NAME_RE = re.compile(r"[\"']?\broleName\b[\"']?\s*[=:]\s*[\"']([^\"'\r\n]+)[\"']")

        def __init__(self) -> None:
            self._block_kind: str = ""
            self._block_depth: int = 0
            self._block_eid: str = ""
            self._block_uid: str = ""
            self._current_eid: str = ""
            self._current_name: str = ""

        def reset(self) -> None:
            self._block_kind = ""
            self._block_depth = 0
            self._block_eid = ""
            self._block_uid = ""
            self._current_eid = ""
            self._current_name = ""

        def _extract_eid_or_uid(self, line: str) -> tuple[str, str]:
            eid = ""
            uid = ""
            for m in re.finditer(r"[\"']?\b(eid|uid|role_id|roleId)\b[\"']?\s*[=:]\s*[\"']?([A-Za-z0-9_-]{1,64})[\"']?", line):
                k = m.group(1)
                val = profile_store.normalize_role_id(m.group(2))
                if not val:
                    continue
                if k in ("eid", "role_id", "roleId") and not eid:
                    eid = val
                elif k == "uid" and not uid:
                    uid = val
            return eid, uid

        def _extract_sdk_role(self, line: str) -> tuple[str, str]:
            m_id = self._SDK_ROLE_ID_RE.search(line)
            m_nm = self._SDK_ROLE_NAME_RE.search(line)
            rid = profile_store.normalize_role_id(m_id.group(1)) if m_id else ""
            rnm = m_nm.group(1).strip() if m_nm else ""
            return rid, rnm

        def feed_line(self, line: str):
            if not line:
                return None

            # Never let friend lookup payloads hijack the active account.
            if "friend.cs_batch_get_role_info" in line or "cs_batch_get_role_info" in line:
                if "{" in line and line.count("{") > line.count("}"):
                    self._block_kind = "ignore"
                    self._block_depth = max(1, line.count("{") - line.count("}"))
                return None

            if self._block_kind == "ignore":
                self._block_depth += line.count("{") - line.count("}")
                if self._block_depth <= 0 or line.strip() == "}":
                    self._block_kind = ""
                    self._block_depth = 0
                return None

            if "[SDK_JF]" in line and "CommitEvent" in line:
                rid, rname = self._extract_sdk_role(line)
                if rid and rname and self._current_eid and rid == self._current_eid:
                    self._current_name = rname
                    return {
                        "role_id": self._current_eid,
                        "role_name": rname,
                        "source": "sdk_commit",
                    }
                return None

            source = ""
            if "cs_choose_role" in line:
                source = "cs_choose_role"
            elif "sc_enter_game" in line:
                source = "sc_enter_game"

            if source:
                eid, uid = self._extract_eid_or_uid(line)
                if "{" in line and line.count("{") > line.count("}"):
                    self._block_kind = source
                    self._block_depth = line.count("{") - line.count("}")
                    self._block_eid = eid
                    self._block_uid = uid
                    return None
                chosen = eid or uid
                if chosen:
                    if chosen != self._current_eid:
                        self._current_eid = chosen
                        self._current_name = ""
                    return {
                        "role_id": chosen,
                        "role_name": "",
                        "source": source,
                    }
                return None

            if self._block_kind:
                eid, uid = self._extract_eid_or_uid(line)
                if eid and not self._block_eid:
                    self._block_eid = eid
                if uid and not self._block_uid:
                    self._block_uid = uid
                self._block_depth += line.count("{") - line.count("}")
                if self._block_depth <= 0 or line.strip() == "}":
                    src = self._block_kind
                    chosen = self._block_eid or self._block_uid
                    self._block_kind = ""
                    self._block_depth = 0
                    self._block_eid = ""
                    self._block_uid = ""
                    if chosen:
                        if chosen != self._current_eid:
                            self._current_eid = chosen
                            self._current_name = ""
                        return {
                            "role_id": chosen,
                            "role_name": "",
                            "source": src,
                        }
            return None
from edu_state_machine import (  # noqa: E402
    OCCLUDING_UI_VIEW_SUFFIXES,
    STALE_MODAL_CLEANUP_SUFFIXES,
    apply_unlock_edu_currency_line,
    clone_state_snapshot,
    compute_active_hud_view_mode,
    get_ps_max,
    has_weekday_outing,
    infer_exp_round,
    is_in_weekday_special_gasha,
    is_nogami_extra_outing_day,
    is_special_event_gasha_pool,
    make_initial_state,
    parse_skill_state_block,
    replay_ui_state_from_text,
    ui_views_discard_suffix,
    ui_views_has,
    update_state_from_token,
    update_ui_state_from_line,
)
from equipment_advisor import check_lineup_and_equip_synergy  # noqa: E402
from ev_engine import (  # noqa: E402
    build_account_pace_prior,
    build_account_pace_prior_table,
    build_future_train_harvest_mask,
    calc_1200_marginal_weight,
    calc_blizzard_cap_ev_single,
    calc_blizzard_great_cap_ev,
    calc_cap_gain_ev_single,
    calc_early_flat_stat_scale,
    calc_equip_trammel_option_ev,
    calc_facility_compound_option_ev,
    calc_facility_level_step_net_ev,
    calc_gashapon_dynamic_ev,
    calc_keep_gold_ev,
    calc_lineup_ps_passive_turn_ev,
    calc_lineup_teammate_ev,
    calc_minigame_dynamic_ev,
    calc_raw_cap_headroom,
    calc_real_stat_gain,
    calc_shop_bond_item_ev,
    calc_shop_facility_book_p5_ev,
    calc_shop_facility_item_ev,
    calc_stat_gain_ev,
    calc_sunday_blind_gasha_ev,
    calc_weekday_shop_potion_reserve,
    estimate_sunday_blind_train_dist,
    estimate_under_1200_final_prob,
    classify_shared_story_event,
    count_maxed_crit_cards,
    count_training_days_in_window,
    detect_lineup_archetype,
    estimate_blind_sunday_minigame_ev,
    estimate_facility_click_rate,
    estimate_potion_stat_ev,
    estimate_run_pace_multiplier,
    eval_equip_boost_shop_advice,
    eval_shop_bond_buy_advice,
    eval_shop_facility_buy_advice,
    eval_single_card_trammel_gain_ev,
    eval_weekday_stamina_potion_advice,
    eval_weekday_store_refresh_potion_buy,
    eval_weekday_zero_fail_advice,
    resolve_weekday_rescue_advice,
    evaluate_blizzard_activity_material_choices,
    evaluate_story_event,
    evaluate_waka_divination_refresh,
    evaluate_weekend_and_shop,
    expected_harvest_turns_with_mask,
    extract_weekday_shop_badge,
    extract_weekday_shop_items,
    facility_stat_cap_room_factor,
    find_best_stamina_potion,
    format_gasha_weights_summary,
    format_hud_props_bar,
    format_hud_turn_header,
    format_weekday_hud_tips,
    format_weekday_shop_tip,
    get_crit_ready_equipment_count,
    get_lineup_ps_threshold,
    get_remaining_trains,
    get_stamina_unit_ev,
    get_store_potion_effective_ps,
    get_teammate_stat_weight,
    get_upcoming_schedule_context,
    get_weekday_gold_reserve,
    get_whistle_step,
    has_doumeki_in_lineup,
    has_doumeki_star2,
    is_blizzard_chapter,
    is_blizzard_deferred_free_gift,
    pick_blizzard_cash_unlock_gifts,
    predict_dim_cap_hit_prob,
    predict_dim_remaining_raw_flow,
    resolve_player_pace_profile,
    is_note_egg_cfg_id,
    is_note_egg_exhausted,
    is_recommended_free_store_item,
    is_shirakami_special_store_item,
    is_store_item_buyable,
    infer_event_branches,
    infer_lineup_archetype,
    is_auto_strategy,
    is_match_day_round,
    normalize_gashapon_cfg_id,
    plan_final_match_shop_clearance,
    resolve_effective_focus_levels,
    resolve_turn_strategy,
    score_training_turn,
)
from hud_badges import (  # noqa: E402
    ACCENT_PALETTES as SHARED_ACCENT_PALETTES,
    DEFAULT_HUD_ANCHORS,
    HUD_CHAMPION_GOLD_RGB,
    HUD_INK_STROKE_RGBA,
    HUD_PAPER_RGB,
    HUD_SHADOW_RGBA,
    HUD_SKY_BLUE_RGB,
    HUD_TEXT_INK,
    PREDICT_YCJM02_TIMEOUT_SEC,
    PredictiveViewState,
    build_badges_for_mode as shared_build_badges_for_mode,
    build_live_scan_badge_specs,
    build_predictive_state_token,
    compute_badge_position,
    compute_game_content_box,
    extract_active_char_id,
    format_six_stats_strip,
    hit_test_train_back_click,
    hit_test_train_entry_click,
    hit_test_weekend_back_click,
    hit_test_weekend_outing_entry_click,
    read_active_live_scan_hud_state,
    register_hud_badge_callbacks,
    resolve_badge_markups,
    resolve_q_avatar_path,
    split_legacy_markup,
)
from hud_controller_base import HUDControllerBase  # noqa: E402
from linux_diegetic_hud import (  # noqa: E402
    BadgePillWindow,
    FloatingHUD,
    register_run_settled_callback,
    watch_live,
)
from note_advisor import (  # noqa: E402
    capture_game_screenshot,
    format_character_note_advice_hud_markup,
    format_character_note_advice_terminal,
    get_cached_account_supply_demand_hints,
    load_live_note_borrow_quota,
    load_static_db as load_note_static_db,
    recommend_notes_for_character,
    scan_notes_from_screen,
    screenshot_diff_score,
    sync_note_and_actor_pool,
)
from platform_compat import resolve_game_dirs  # noqa: E402
from run_replayer import (  # noqa: E402
    EDU_RESULT_BLOCK_RE,
    NON_EDU_NEW_RANK_CTX_RE,
    collect_current_run_segments,
    extract_education_result_ranks,
    extract_stitched_run_segments,
    has_education_result,
    parse_run_all_from_text,
    parse_state_and_turns_from_text,
    parse_story_turns_from_text,
    parse_weekend_turns_from_text,
    print_weekend_advice,
    replay_last_run,
)
from screen_capture import (  # noqa: E402
    query_game_window_display_and_xid,
    query_game_window_xid,
)
from skill_advisor import (  # noqa: E402
    evaluate_skill_choices,
    get_char_role_tags,
    has_unknown_skills,
    learn_unknown_skills_from_window_async,
)
from win_floating_hud import WindowsFloatingHUD  # noqa: E402

# 本地向后兼容别名（满足既有单测/脚本访问 live_coach._xxx，同时 0 跨模块私导）
_SafeOutputStream = SafeOutputStream
_load_character_db = load_character_db
_ACTIVE_FOCUS_CFG = ACTIVE_FOCUS_CFG
_ACTIVE_FOCUS_SOURCE_SIG = ACTIVE_FOCUS_SOURCE_SIG
_EQUIP_PREF_STAT_CACHE = EQUIP_PREF_STAT_CACHE
_normalize_focus_dict = normalize_focus_dict
_sync_active_focus_from_cfg = sync_active_focus_from_cfg
_refresh_active_focus_if_stale = refresh_active_focus_if_stale
_get_equip_pref_stat = get_equip_pref_stat
_EQUIP_POOL_CACHE = EQUIP_POOL_CACHE
_get_whistle_awake_level = get_whistle_awake_level
_MOCHIZUKI_PS_THRESH_BY_LV = MOCHIZUKI_PS_THRESH_BY_LV
_CLARICE_PS_THRESH_BY_LV = CLARICE_PS_THRESH_BY_LV
_deep_merge_coords = deep_merge_coords
_HUD_REC_ALIAS_MAP = HUD_REC_ALIAS_MAP
_normalize_skill_mode = normalize_skill_mode
_normalize_hud_config_dict = normalize_hud_config_dict
_OCCLUDING_UI_VIEW_SUFFIXES = OCCLUDING_UI_VIEW_SUFFIXES
_STALE_MODAL_CLEANUP_SUFFIXES = STALE_MODAL_CLEANUP_SUFFIXES
_ui_views_has = ui_views_has
_ui_views_discard_suffix = ui_views_discard_suffix
_infer_event_branches = infer_event_branches
_resolve_effective_focus_levels = resolve_effective_focus_levels
_facility_stat_cap_room_factor = facility_stat_cap_room_factor
_count_maxed_crit_cards = count_maxed_crit_cards
_eval_single_card_trammel_gain_ev = eval_single_card_trammel_gain_ev
_calc_early_flat_stat_scale = calc_early_flat_stat_scale
_apply_facility_book_purchase = apply_facility_book_purchase
_EDU_RESULT_BLOCK_RE = EDU_RESULT_BLOCK_RE
_NON_EDU_NEW_RANK_CTX_RE = NON_EDU_NEW_RANK_CTX_RE
_collect_current_run_segments = collect_current_run_segments

# 桥接门面路径变量至 coach_catalogs（保持测试对 live_coach.HUD_CONFIG_FILE 等 monkeypatch 完全兼容）
coach_catalogs.register_facade_config_bridge(sys.modules[__name__])

_DEFAULT_ROLE_TRACKER = RoleIdentityTracker()
_ACCOUNT_PACE_PRIOR_CACHE: dict[str, object] = {
    "key": None,
    "profiles": {},
}


def load_account_pace_profiles(
    base_dir: str | None = None,
    *,
    my_eid: str = "",
) -> dict[str, dict]:
    """
    从当前激活账号的 `detailed_runs.json` 加载并缓存经验贝叶斯先验表，供实时 HUD 外层纯函数注入
    `state["player_pace_profiles"]`。文件不存在或解析异常时静默返回 `{}`（公开版新号零报错）。
    """
    try:
        runs_dir = profile_store.get_runs_dir(base_dir=base_dir)
        runs_path = os.path.join(runs_dir, "detailed_runs.json")
        if not os.path.isfile(runs_path):
            return {}
        st = os.stat(runs_path)
        eff_eid = str(my_eid or "").strip()
        if not eff_eid:
            eff_eid = str(profile_store.get_active_role_id(base_dir=base_dir) or "").strip()
        cache_key = (os.path.abspath(runs_path), int(st.st_mtime_ns), int(st.st_size), eff_eid)
        if _ACCOUNT_PACE_PRIOR_CACHE.get("key") == cache_key and isinstance(
            _ACCOUNT_PACE_PRIOR_CACHE.get("profiles"), dict
        ):
            return dict(_ACCOUNT_PACE_PRIOR_CACHE["profiles"])
        with open(runs_path, "r", encoding="utf-8") as f:
            raw_runs = json.load(f)
        if not isinstance(raw_runs, list):
            return {}
        table = build_account_pace_prior_table(raw_runs, my_eid=eff_eid)
        _ACCOUNT_PACE_PRIOR_CACHE["key"] = cache_key
        _ACCOUNT_PACE_PRIOR_CACHE["profiles"] = dict(table)
        return dict(table)
    except Exception:
        return {}


def reset_role_identity_tracker() -> None:
    """重置默认角色身份追踪器（切换日志文件或测试隔离时调用）。"""
    if hasattr(_DEFAULT_ROLE_TRACKER, "reset"):
        _DEFAULT_ROLE_TRACKER.reset()


def clear_profile_caches() -> None:
    """账号切换后清空门面与底层顾问模块的个人池内存缓存。"""
    _ACCOUNT_PACE_PRIOR_CACHE["key"] = None
    _ACCOUNT_PACE_PRIOR_CACHE["profiles"] = {}
    cc_mod = sys.modules.get("coach_catalogs")
    cc_inv = getattr(cc_mod, "invalidate_profile_caches", None) if cc_mod is not None else None
    cc_eq = getattr(cc_mod, "EQUIP_POOL_CACHE", None) if cc_mod is not None else None

    for mod_name in ("note_advisor", "equipment_advisor", "roster_pool", "skill_advisor", "coach_catalogs"):
        mod = sys.modules.get(mod_name)
        if mod is None:
            continue
        inv_fn = getattr(mod, "invalidate_profile_caches", None)
        if callable(inv_fn):
            try:
                inv_fn()
            except Exception:
                pass

    # Fallback: reset EQUIP_POOL_CACHE values in-place without deleting required keys
    # (path / mtime / whistle_awake) when coach_catalogs.invalidate_profile_caches is absent
    # or when facade EQUIP_POOL_CACHE is patched to a separate dict in tests.
    if isinstance(EQUIP_POOL_CACHE, dict) and (not callable(cc_inv) or EQUIP_POOL_CACHE is not cc_eq):
        try:
            EQUIP_POOL_CACHE["path"] = ""
            EQUIP_POOL_CACHE["mtime"] = 0.0
            EQUIP_POOL_CACHE["whistle_awake"] = 1
        except Exception:
            pass
    if not callable(cc_inv) and isinstance(cc_eq, dict) and cc_eq is not EQUIP_POOL_CACHE:
        try:
            cc_eq["path"] = ""
            cc_eq["mtime"] = 0.0
            cc_eq["whistle_awake"] = 1
        except Exception:
            pass


def get_active_profile_snapshot(base_dir: str | None = None) -> dict:
    """返回当前激活账号摘要字典，供 HUD 与状态快照读取。"""
    return profile_store.get_active_profile_info(base_dir=base_dir)


def process_role_identity_line(
    line: str,
    *,
    tracker: RoleIdentityTracker | None = None,
    state: dict | None = None,
    base_dir: str | None = None,
    auto_switch: bool | None = None,
) -> dict | None:
    """消费单行日志识别账号登录并联动 profile_store 自动切换与提示生成。"""
    eff_tracker = tracker if tracker is not None else _DEFAULT_ROLE_TRACKER
    ev = eff_tracker.feed_line(line)
    if not ev:
        return None
    rid = profile_store.normalize_role_id(ev.get("role_id"))
    if not rid:
        return None
    rname = str(ev.get("role_name") or "").strip()
    res = profile_store.record_seen_profile(
        rid,
        rname,
        source="log",
        base_dir=base_dir,
        auto_switch=auto_switch,
    )
    info = profile_store.get_active_profile_info(base_dir=base_dir)
    if isinstance(state, dict):
        state["active_profile_info"] = dict(info)

    notice = None
    if res.get("switched"):
        clear_profile_caches()
        dname = str(info.get("display_name") or rname or rid).strip()
        msg = f"已自动切换账号：{dname}"
        notice = {
            "key": f"profile:{res.get('revision')}:{info.get('profile_id')}",
            "kind": "notice",
            "tag": "账号切换",
            "hud_text": msg,
            "text": msg,
            "level": "info",
            "profile_id": info.get("profile_id"),
            "role_id": rid,
            "display_name": dname,
        }
        if isinstance(state, dict):
            state["profile_notice"] = dict(notice)

    out = dict(res)
    out["active_profile_info"] = dict(info)
    out["profile_notice"] = dict(notice) if notice is not None else None
    out["event"] = dict(ev)
    return out


# 注册角标层单向回调（零反向导入）
register_hud_badge_callbacks(
    stat_names=STAT_NAMES,
    store_item_catalog=STORE_ITEM_CATALOG,
    get_overlay_store_items_fn=crowd_dict.get_overlay_store_items_map,
    lookup_verified_override_fn=crowd_dict.lookup_verified_override,
    lookup_overlay_wish_task_fn=crowd_dict.lookup_overlay_wish_task,
    lookup_overlay_wish_guide_fn=crowd_dict.lookup_overlay_wish_guide,
    compute_active_hud_view_mode_fn=compute_active_hud_view_mode,
    extract_weekday_shop_badge_fn=extract_weekday_shop_badge,
    extract_weekday_shop_items_fn=extract_weekday_shop_items,
    format_hud_turn_header_fn=format_hud_turn_header,
    format_weekday_hud_tips_fn=format_weekday_hud_tips,
    format_weekday_shop_tip_fn=format_weekday_shop_tip,
    is_blizzard_deferred_free_gift_fn=is_blizzard_deferred_free_gift,
    is_recommended_free_store_item_fn=is_recommended_free_store_item,
    plan_final_match_shop_clearance_fn=plan_final_match_shop_clearance,
    get_whistle_step_fn=get_whistle_step,
    check_lineup_and_equip_synergy_fn=check_lineup_and_equip_synergy,
    get_char_role_tags_fn=get_char_role_tags,
    format_character_note_advice_hud_markup_fn=format_character_note_advice_hud_markup,
    evaluate_blizzard_activity_material_choices_fn=evaluate_blizzard_activity_material_choices,
)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--strategy", default=None, help="流派策略文件名（不含.json，省略则读取 config/hud_config.json）")
    parser.add_argument("--flow", nargs="*", metavar="FLOW", help="切换或查看育成流派（训练/商店/扭蛋/小游戏，写入配置热生效）")
    parser.add_argument("--replay-latest", nargs="?", const=1, type=int, metavar="N", help="复盘倒数第 N 局育成决策（默认 1 为最近一局）")
    parser.add_argument("--no-gui", action="store_true", help="仅使用终端输出，不弹出屏幕置顶悬浮窗")
    parser.add_argument("--config", action="store_true", help="查看当前 HUD 样式与推荐开关状态")
    parser.add_argument("--set", action="store_true", help="打开交互式 HUD 实时设置面板")
    parser.add_argument("--style", nargs="*", metavar="MODE", help="切换或设置 HUD 样式（贴身/卡片，不带参直接切换）")
    parser.add_argument("--skill-mode", nargs="*", metavar="MODE", help="切换或设置选技模式（实战/评分，不带参直接切换）")
    parser.add_argument("--on", nargs="*", metavar="ITEM", help="开启指定 HUD 推荐项并保存（支持中英文名或 all）")
    parser.add_argument("--off", nargs="*", metavar="ITEM", help="关闭指定 HUD 推荐项并保存（支持中英文名或 all）")
    parser.add_argument("--toggle", nargs="*", metavar="ITEM", help="反转指定 HUD 推荐项开关并保存")
    parser.add_argument("--only", nargs="*", metavar="ITEM", help="仅开启指定 HUD 推荐项、其余全部关闭并保存")
    parser.add_argument("--focus", nargs="*", metavar="STAT", help="开启/关闭专项属性特化模式（如: --focus 投射 或 --focus off）")
    parser.add_argument("--reset-config", action="store_true", help="重置 HUD 推荐开关为全部开启")
    args = parser.parse_args()

    if args.reset_config:
        sys.exit(apply_hud_config_cli_action("reset"))
    elif args.set:
        sys.exit(run_hud_config_interactive_menu())
    elif args.flow is not None:
        sys.exit(apply_hud_strategy_cli_action(args.flow))
    elif args.style is not None:
        sys.exit(apply_hud_style_cli_action(args.style))
    elif args.skill_mode is not None:
        sys.exit(apply_hud_skill_mode_cli_action(args.skill_mode))
    elif args.focus is not None:
        sys.exit(apply_hud_focus_cli_action(args.focus))
    elif args.on is not None:
        sys.exit(apply_hud_config_cli_action("on", args.on))
    elif args.off is not None:
        sys.exit(apply_hud_config_cli_action("off", args.off))
    elif args.toggle is not None:
        sys.exit(apply_hud_config_cli_action("toggle", args.toggle))
    elif args.only is not None:
        sys.exit(apply_hud_config_cli_action("only", args.only))
    elif args.config:
        sys.exit(apply_hud_config_cli_action("show"))
    elif args.replay_latest is not None:
        replay_strat = resolve_strategy_name(args.strategy) if args.strategy else "training_flow"
        replay_last_run(replay_strat or args.strategy or "training_flow", run_offset=args.replay_latest)
    else:
        watch_live(args.strategy, auto_play=False, use_gui=not args.no_gui)


if __name__ == "__main__":
    main()
