#!/usr/bin/env python3
"""
ev_engine.py — 平日训练 EV 评分、剧情事件决策、周末双步 DP 与商店寻优引擎（向后兼容薄门面）。
单向分层 L3c：全部实现按严格无环 DAG 拆入 `src/ev/*.py`，本文件保留全量公开符号与历史 `_xxx` 兼容别名。
"""

from __future__ import annotations

from coach_catalogs import (
    BLIZZARD_BUILDING_CAP_DIMS,
    BLIZZARD_BUILDING_ID_META,
    BLIZZARD_BUILDING_LV3_PASSIVES,
    BLIZZARD_BUILDING_UPGRADE_COSTS,
    BLIZZARD_BUILDING_UPGRADE_REWARDS,
    BLIZZARD_BUILTIN_CROSS_BUILDING_LINKS,
    BLIZZARD_CAMP_GACHA_PPA_DELTA_BY_LV,
    BLIZZARD_CHAPTER_IDS,
    BLIZZARD_COURT_TRAIN_BONUS_BY_LV,
    BLIZZARD_CROSS_BUILDING_LINKS,
    BLIZZARD_DINER_STORE_PPA_DELTA_BY_LV,
    BLIZZARD_LAMP_3STAR_GIFTS,
    BLIZZARD_LAMP_EQUIP_ID,
    BLIZZARD_LAMP_META,
    BLIZZARD_MATERIAL_TO_BUILDING,
    BLIZZARD_MODES,
    BLIZZARD_NOTE_EGG_CFG_IDS,
    BLIZZARD_ROUNDS,
    BLIZZARD_STORE_FREE_GIFT_ID,
    BLIZZARD_STORE_FREE_GIFT_THRESHOLD,
    BLIZZARD_STORE_ITEM_CATALOG,
    BLIZZARD_STORE_REFRESH_ROUNDS,
    BLIZZARD_TARGET_THRESHOLDS,
    BLIZZARD_TEMP_TIERS,
    BLIZZARD_WEEKEND_BUILDINGS,
    BLIZZARD_WEEKEND_OPTIONS,
    CHARACTER_DB,
    CLARICE_PS_THRESH_BY_LV,
    DEFAULT_P5_FACILITY_WEIGHTS,
    FACILITY_MAIN_DELTA_IDX6,
    FACILITY_MAIN_DELTA_NORMAL,
    FACILITY_PS_COST_DELTA_NORMAL,
    FACILITY_PS_HEAL_DELTA_IDX6,
    FACILITY_STAT_TOPOLOGY,
    FACILITY_SUB_DELTA_IDX6,
    FACILITY_SUB_DELTA_NORMAL,
    FACILITY_UPGRADE_STEPS,
    FIXED_STAT_BASE_W,
    GASHAPON_CFG_NOTES,
    KNOWN_EVENT_NOTES,
    MINIGAME_CFG_CATALOG,
    MOCHIZUKI_PS_THRESH_BY_LV,
    NON_CRIT_EQUIPMENT_IDS,
    SHOP_BUFF_STATE_META,
    SHORT_STAT_NAMES,
    STAT_NAMES,
    STAT_NAME_TO_ID,
    STORE_ITEM_CATALOG,
    TRAIN_NAMES,
    apply_blizzard_ppa,
    get_active_focus,
    get_blizzard_building_cost,
    get_blizzard_camp_eff_ppa_delta,
    get_blizzard_diner_eff_ppa_delta,
    get_blizzard_material_building,
    get_blizzard_mode,
    get_blizzard_target_threshold,
    get_blizzard_temp_tier,
    get_char_rec_stats,
    get_char_short_name,
    get_equip_pref_stat,
    get_equip_pref_stat_by_name,
    get_strategy_meta,
    get_whistle_awake_level,
    load_strategy,
    resolve_blizzard_gashapon_base_and_tier,
    resolve_blizzard_gashapon_base_id,
)
from edu_log_parser import apply_facility_book_purchase
from edu_state_machine import (
    clone_state_snapshot,
    get_ps_max,
    get_temperature_tier,
    infer_exp_round,
    is_blizzard_chapter,
    is_special_event_gasha_pool,
)

from ev.constants import (
    ARASHIYAMA_RESTOCK_MAX_PER_SHOP,
    BLIZZARD_BOSS_GOLD_GIFT_IDS,
    BLIZZARD_CANON_TO_NATIVE_ACT,
    BLIZZARD_GASHA_TIER_BY_BASE_ID,
    BLIZZARD_GASHA_TIER_META,
    BLIZZARD_SAT_ROUNDS_CH6,
    BLIZZARD_SAT_ROUNDS_CH7,
    BLIZZARD_UNKNOWN_GASHA_PRIOR_BY_BUCKET,
    BLIZZARD_WEEKDAY_TRAIN_ROUNDS_CH6,
    BLIZZARD_WEEKDAY_TRAIN_ROUNDS_CH7,
    FAST_ARCH_PARAMS,
    NIGHTLY_PS_REGEN_STATE_MAP,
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
from ev.primitives import (
    blizzard_binom_at_least,
    blizzard_camp_lv3_fri_heal,
    blizzard_has_building_lv,
    blizzard_is_final_train,
    blizzard_material_reach_prob,
    blizzard_next_building_cost,
    blizzard_sat_rounds_for_state,
    blizzard_upgrade_heat_deg,
    blizzard_weekday_rounds_for_state,
    calc_1200_marginal_weight,
    calc_allowance_missing_ratio,
    calc_blizzard_cycle_expected_dppa,
    calc_blizzard_heavy_work_upgrade_ev,
    calc_blizzard_master_teammate_insurance_ev,
    calc_early_flat_stat_scale,
    calc_gasha_ps_cap_bonus,
    calc_raw_cap_headroom,
    calc_real_stat_gain,
    calc_stat_gain_ev,
    calc_train_cap_proximity_mult,
    calc_train_fail_penalty,
    classify_store_stat_tier,
    clean_store_item_display_name,
    cmd_has_companion_npc,
    compact_potion_pair_short_name,
    count_maxed_crit_cards,
    count_training_days_in_window,
    estimate_cap_raw_flow,
    estimate_gasha_whistle_gain,
    estimate_shop_window_stamina_room,
    estimate_stat_raw_flow,
    estimate_under_1200_final_prob,
    eval_bank_extended_stamina_potential,
    format_gasha_weights_summary,
    format_hud_props_bar,
    format_hud_turn_header,
    get_active_nightly_ps_regen,
    get_blizzard_blind_gasha_stat_mults,
    get_blizzard_building_cap,
    get_blizzard_enhance_mat_bonus,
    get_blizzard_enhance_mat_delta,
    get_blizzard_lamp_info,
    get_blizzard_store_eff_ppa,
    get_blizzard_temperature,
    get_crit_ready_equipment_count,
    get_days_until_shop_refresh,
    get_effective_season_enhance_total_lv,
    get_remaining_trains,
    get_store_item_meta,
    get_store_potion_effective_ps,
    get_teammate_stat_weight,
    get_weekday_supply_vps_scale,
    get_whistle_step,
    has_doumeki_in_lineup,
    has_doumeki_star2,
    has_next_week_note_egg_window,
    has_nogami_in_lineup,
    has_pending_blizzard_shop_ppa_growth,
    infer_blizzard_gasha_tier_bucket,
    is_blizzard_wish_gated,
    is_match_day_round,
    is_non_crit_equip,
    is_note_egg_cfg_id,
    is_note_egg_exhausted,
    is_ryuguji_650_gold_task,
    is_ryuguji_650_pre_refresh_eve,
    is_shop_refresh_eve,
    is_store_item_buyable,
    iter_combinations,
    lua_table_sort,
    normalize_gashapon_cfg_id,
    resolve_blizzard_gasha_effective_entry,
    resolve_gasha_extra_ps_cap,
    resolve_gasha_upgrade_tier,
    softplus,
    sort_minigames_for_ui,
    trammel_comp_increment,
)
from ev.strategy import (
    build_lineup_talent_readers,
    calc_gacha_lineup_profile,
    calc_lineup_ps_passive_turn_ev,
    calc_lineup_teammate_ev,
    calc_minigame_lineup_profile,
    calc_nogami_weekday_gasha_mult,
    calc_store_lineup_mult,
    fast_strategy_archetype,
    get_default_strategy,
    get_lineup_ps_bonus_thresholds,
    get_lineup_ps_threshold,
    get_passive_sat_allowance,
    get_weekday_gold_reserve,
    infer_lineup_archetype,
    is_auto_strategy,
    resolve_turn_strategy,
)
from ev.facility import (
    build_future_train_harvest_mask,
    calc_equip_trammel_option_ev,
    calc_facility_compound_option_ev,
    calc_facility_level_step_net_ev,
    calc_shop_facility_book_p5_ev,
    calc_shop_facility_item_ev,
    equip_harvest_phase_weight,
    estimate_facility_click_rate,
    eval_single_card_trammel_gain_ev,
    exp_harvest_turns_int_cached,
    expected_harvest_turns_with_mask,
    facility_stat_cap_room_factor,
    interp_equip_comp_mult,
    resolve_effective_focus_levels,
)
from ev.run_pace import (
    THEORY_FINAL_RAW_TOTAL_BY_BUCKET,
    build_account_pace_prior,
    build_account_pace_prior_table,
    calc_blizzard_cap_ev_single,
    calc_blizzard_great_cap_ev,
    calc_cap_gain_ev_single,
    estimate_run_censored_raw_total,
    estimate_run_pace_multiplier,
    future_blizzard_base_cap_bonus,
    get_theory_final_raw_total,
    infer_run_record_archetype,
    panel_value_to_raw,
    predict_dim_cap_hit_prob,
    predict_dim_remaining_raw_flow,
    raw_stat_total_from_panel,
    resolve_player_pace_profile,
)
from ev.stamina import (
    calc_stamina_potential,
    calc_stamina_potential_delta,
    calc_stamina_potential_delta_with_shelf_buffer,
    calc_stamina_potential_with_shelf_buffer,
    calc_weekday_shop_potion_reserve,
    estimate_blizzard_max_future_heat,
    get_blizzard_schedule_context,
    get_stamina_unit_ev,
    get_upcoming_schedule_context,
    is_ch6_snow_lantern_reachable,
    resolve_stamina_potential_curve,
)
from ev.keep_gold import (
    build_keep_gold_precomp,
    calc_ch6_snow_lantern_keep_gold_ev,
    calc_keep_gold_ev,
    detect_lineup_archetype,
    eval_keep_gold_pw4,
    extract_ch6_store_keep_gold_meta,
)
from ev.shop_core import (
    arashiyama_restock_bonus_pct,
    build_blizzard_shop_meta,
    calc_arashiyama_bundle_restock_bonus,
    calc_arashiyama_item_chain_metrics,
    calc_free_pure_stamina_qty,
    calc_hinata_buy3_rebate,
    calc_recommended_free_store_qty,
    calc_shop_bond_effect_pct,
    calc_shop_bond_item_ev,
    calc_shop_stat_item_ev,
    calc_shop_stat_tie_score,
    can_item_consume_arashiyama_slot,
    cap_upgradeable_stamina_buys_for_step,
    clean_single_buy_reason,
    collect_blizzard_deferred_cash_gifts,
    estimate_arashiyama_full_clear_cost,
    estimate_potion_stat_ev,
    eval_final_clearance_stamina_stat_item,
    find_best_stamina_potion,
    get_arashiyama_restock_profile,
    get_blizzard_deferred_cash_gift_pool,
    get_hinata_rebate_cap,
    get_shelf_item_restock_effect_pct,
    get_shop_bond_gain_branches,
    get_stamina_potion_meta,
    gold_after_store_buy_with_hinata,
    has_shop_item_upgrade_chance,
    is_blizzard_deferred_free_gift,
    is_blizzard_item_restockable,
    is_recommended_free_store_item,
    is_shirakami_special_store_item,
    is_store_item_arashiyama_restockable,
    is_upgradeable_stamina_store_item,
    pick_blizzard_cash_unlock_gifts,
    resolve_blizzard_item_orig_price,
    resolve_shirakami_store_item_name,
    stamina_item_upgrade_sort_key,
)
from ev.blizzard import (
    calc_blizzard_building_material_ev,
    calc_blizzard_buy5_marginal_ev,
    calc_blizzard_store_ppa_delta_ev,
    calc_blizzard_temperature_ev,
    calc_blizzard_weekday_rest_material_ev,
    evaluate_blizzard_activity_material_choices,
)
from ev.events import (
    calc_story_gold_ev_with_store_shelf,
    calc_story_stamina_ev_with_store_bank,
    classify_shared_story_event,
    estimate_future_cash_before_shop_refresh,
    evaluate_story_event,
    get_store_free_cash_pool,
    get_store_free_stamina_bank,
    infer_event_branches,
)
from ev.gacha import (
    calc_gasha_instant_gold,
    calc_gashapon_dynamic_ev,
    calc_minigame_dynamic_ev,
    calc_sunday_blind_gasha_ev,
    estimate_blind_sunday_minigame_ev,
    eval_gacha_chain_addon,
    evaluate_waka_divination_refresh,
)
from ev.shop_advice import (
    calc_arashiyama_bond_net_option_ev,
    calc_arashiyama_non_stat_slot_opp_ev,
    calc_arashiyama_slot_opp_cost,
    calc_blizzard_heavy_work_weekend_step_profile,
    calc_blizzard_weekday_work_ps_potential_delta,
    calc_finals_weekday_buff_gold_opp,
    calc_safe_potion_reach_min_opp,
    calc_shop_bond_early_buy_metrics,
    eval_arashiyama_midweek_early_drain,
    eval_equip_boost_shop_advice,
    eval_shop_bond_buy_advice,
    eval_shop_facility_buy_advice,
    eval_store_gold_lottery_buy,
    eval_teammate_emoji_shop_advice,
    eval_weekday_store_refresh_potion_buy,
    eval_weekday_store_stat_buy_advice,
    order_items_for_arashiyama_restock,
    plan_final_match_shop_clearance,
)
from ev.training import (
    annotate_focus_dual_track,
    estimate_sunday_blind_train_dist,
    score_single_training_cmd,
    score_training_turn,
    score_weekday_rest_candidate,
)
from ev.weekend_candidates import build_weekend_action_candidates
from ev.weekday_shop import (
    eval_weekday_stamina_potion_advice,
    eval_weekday_zero_fail_advice,
    extract_weekday_shop_badge,
    extract_weekday_shop_items,
    format_weekday_hud_tips,
    format_weekday_shop_tip,
    plan_weekday_paid_shop_items,
    resolve_weekday_cash_unlock_plan,
    resolve_weekday_rescue_advice,
)
from ev.weekend_shop import build_weekend_shop_optimizer
from ev.weekend_dp import solve_weekend_dp_routes
from ev.weekend import evaluate_weekend_and_shop, format_weekend_summary_and_badges

# 历史私有符号向后兼容别名（避免跨子模块导入 `_xxx`，供单测与既有调用方 0 破坏访问）
_BLIZZARD_CANON_TO_NATIVE_ACT = BLIZZARD_CANON_TO_NATIVE_ACT
_BLIZZARD_GASHA_TIER_BY_BASE_ID = BLIZZARD_GASHA_TIER_BY_BASE_ID
_BLIZZARD_GASHA_TIER_META = BLIZZARD_GASHA_TIER_META
_BLIZZARD_SAT_ROUNDS_CH6 = BLIZZARD_SAT_ROUNDS_CH6
_BLIZZARD_SAT_ROUNDS_CH7 = BLIZZARD_SAT_ROUNDS_CH7
_BLIZZARD_UNKNOWN_GASHA_PRIOR_BY_BUCKET = BLIZZARD_UNKNOWN_GASHA_PRIOR_BY_BUCKET
_BLIZZARD_WEEKDAY_TRAIN_ROUNDS_CH6 = BLIZZARD_WEEKDAY_TRAIN_ROUNDS_CH6
_BLIZZARD_WEEKDAY_TRAIN_ROUNDS_CH7 = BLIZZARD_WEEKDAY_TRAIN_ROUNDS_CH7
_CLARICE_PS_THRESH_BY_LV = CLARICE_PS_THRESH_BY_LV
_FAST_ARCH_PARAMS = FAST_ARCH_PARAMS
_MOCHIZUKI_PS_THRESH_BY_LV = MOCHIZUKI_PS_THRESH_BY_LV
_NIGHTLY_PS_REGEN_STATE_MAP = NIGHTLY_PS_REGEN_STATE_MAP
_STAMINA_BUY_KINDS = STAMINA_BUY_KINDS
_UPGRADEABLE_STAMINA_ITEM_IDS = UPGRADEABLE_STAMINA_ITEM_IDS
_annotate_focus_dual_track = annotate_focus_dual_track
_apply_facility_book_purchase = apply_facility_book_purchase
_arashiyama_restock_bonus_pct = arashiyama_restock_bonus_pct
_blizzard_binom_at_least = blizzard_binom_at_least
_blizzard_camp_lv3_fri_heal = blizzard_camp_lv3_fri_heal
_blizzard_has_building_lv = blizzard_has_building_lv
_blizzard_is_final_train = blizzard_is_final_train
_blizzard_material_reach_prob = blizzard_material_reach_prob
_blizzard_next_building_cost = blizzard_next_building_cost
_blizzard_sat_rounds_for_state = blizzard_sat_rounds_for_state
_blizzard_upgrade_heat_deg = blizzard_upgrade_heat_deg
_blizzard_weekday_rounds_for_state = blizzard_weekday_rounds_for_state
_build_keep_gold_precomp = build_keep_gold_precomp
_build_lineup_talent_readers = build_lineup_talent_readers
_build_weekend_action_candidates = build_weekend_action_candidates
_build_weekend_shop_optimizer = build_weekend_shop_optimizer
_calc_allowance_missing_ratio = calc_allowance_missing_ratio
_calc_blizzard_cap_ev_single = calc_blizzard_cap_ev_single
_calc_blizzard_heavy_work_upgrade_ev = calc_blizzard_heavy_work_upgrade_ev
_calc_blizzard_store_ppa_delta_ev = calc_blizzard_store_ppa_delta_ev
_calc_ch6_snow_lantern_keep_gold_ev = calc_ch6_snow_lantern_keep_gold_ev
_calc_early_flat_stat_scale = calc_early_flat_stat_scale
_calc_finals_weekday_buff_gold_opp = calc_finals_weekday_buff_gold_opp
_calc_free_pure_stamina_qty = calc_free_pure_stamina_qty
_calc_gasha_ps_cap_bonus = calc_gasha_ps_cap_bonus
_calc_nogami_weekday_gasha_mult = calc_nogami_weekday_gasha_mult
_calc_story_gold_ev_with_store_shelf = calc_story_gold_ev_with_store_shelf
_calc_story_stamina_ev_with_store_bank = calc_story_stamina_ev_with_store_bank
_calc_train_cap_proximity_mult = calc_train_cap_proximity_mult
_classify_store_stat_tier = classify_store_stat_tier
_clean_single_buy_reason = clean_single_buy_reason
_cmd_has_companion_npc = cmd_has_companion_npc
_collect_blizzard_deferred_cash_gifts = collect_blizzard_deferred_cash_gifts
_compact_potion_pair_short_name = compact_potion_pair_short_name
_count_maxed_crit_cards = count_maxed_crit_cards
_equip_harvest_phase_weight = equip_harvest_phase_weight
_estimate_arashiyama_full_clear_cost = estimate_arashiyama_full_clear_cost
_estimate_blizzard_max_future_heat = estimate_blizzard_max_future_heat
_estimate_cap_raw_flow = estimate_cap_raw_flow
_estimate_future_cash_before_shop_refresh = estimate_future_cash_before_shop_refresh
_estimate_gasha_whistle_gain = estimate_gasha_whistle_gain
_estimate_shop_window_stamina_room = estimate_shop_window_stamina_room
_estimate_stat_raw_flow = estimate_stat_raw_flow
_eval_bank_extended_stamina_potential = eval_bank_extended_stamina_potential
_eval_final_clearance_stamina_stat_item = eval_final_clearance_stamina_stat_item
_eval_gacha_chain_addon = eval_gacha_chain_addon
_eval_keep_gold_pw4 = eval_keep_gold_pw4
_eval_single_card_trammel_gain_ev = eval_single_card_trammel_gain_ev
_eval_teammate_emoji_shop_advice = eval_teammate_emoji_shop_advice
_eval_weekday_stamina_potion_advice = eval_weekday_stamina_potion_advice
_eval_weekday_zero_fail_advice = eval_weekday_zero_fail_advice
_exp_harvest_turns_int_cached = exp_harvest_turns_int_cached
_extract_ch6_store_keep_gold_meta = extract_ch6_store_keep_gold_meta
_facility_stat_cap_room_factor = facility_stat_cap_room_factor
_fast_strategy_archetype = fast_strategy_archetype
_format_weekend_summary_and_badges = format_weekend_summary_and_badges
_get_active_nightly_ps_regen = get_active_nightly_ps_regen
_get_blizzard_blind_gasha_stat_mults = get_blizzard_blind_gasha_stat_mults
_get_blizzard_building_cap = get_blizzard_building_cap
_get_blizzard_lamp_info = get_blizzard_lamp_info
_get_blizzard_schedule_context = get_blizzard_schedule_context
_get_blizzard_store_eff_ppa = get_blizzard_store_eff_ppa
_get_blizzard_temperature = get_blizzard_temperature
_get_days_until_shop_refresh = get_days_until_shop_refresh
_get_default_strategy = get_default_strategy
_get_effective_season_enhance_total_lv = get_effective_season_enhance_total_lv
_get_equip_pref_stat = get_equip_pref_stat
_get_equip_pref_stat_by_name = get_equip_pref_stat_by_name
_get_lineup_ps_bonus_thresholds = get_lineup_ps_bonus_thresholds
_get_passive_sat_allowance = get_passive_sat_allowance
_get_shelf_item_restock_effect_pct = get_shelf_item_restock_effect_pct
_get_stamina_potion_meta = get_stamina_potion_meta
_get_store_free_cash_pool = get_store_free_cash_pool
_get_store_free_stamina_bank = get_store_free_stamina_bank
_get_store_item_meta = get_store_item_meta
_get_weekday_supply_vps_scale = get_weekday_supply_vps_scale
_get_whistle_awake_level = get_whistle_awake_level
_gold_after_store_buy_with_hinata = gold_after_store_buy_with_hinata
_has_next_week_note_egg_window = has_next_week_note_egg_window
_has_nogami_in_lineup = has_nogami_in_lineup
_infer_blizzard_gasha_tier_bucket = infer_blizzard_gasha_tier_bucket
_infer_event_branches = infer_event_branches
_interp_equip_comp_mult = interp_equip_comp_mult
_is_ch6_snow_lantern_reachable = is_ch6_snow_lantern_reachable
_is_non_crit_equip = is_non_crit_equip
_is_shop_refresh_eve = is_shop_refresh_eve
_iter_combinations = iter_combinations
_plan_weekday_paid_shop_items = plan_weekday_paid_shop_items
_resolve_blizzard_gasha_effective_entry = resolve_blizzard_gasha_effective_entry
_resolve_effective_focus_levels = resolve_effective_focus_levels
_resolve_gasha_extra_ps_cap = resolve_gasha_extra_ps_cap
_resolve_gasha_upgrade_tier = resolve_gasha_upgrade_tier
_resolve_stamina_potential_curve = resolve_stamina_potential_curve
_resolve_weekday_cash_unlock_plan = resolve_weekday_cash_unlock_plan
_resolve_weekday_rescue_advice = resolve_weekday_rescue_advice
_score_single_training_cmd = score_single_training_cmd
_score_weekday_rest_candidate = score_weekday_rest_candidate
_softplus = softplus
_solve_weekend_dp_routes = solve_weekend_dp_routes
_stamina_item_upgrade_sort_key = stamina_item_upgrade_sort_key
_trammel_comp_increment = trammel_comp_increment
