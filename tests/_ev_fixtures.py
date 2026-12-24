#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
tests/_ev_fixtures.py — 公开 EV 测试套件共享确定性夹具工厂。

仅依赖公开模块（live_coach / ev_engine），不含任何私有模块引用或本机路径。
各函数均提供显式关键字参数与默认配置，供 EV 单测复用以消除重复样板并避免语义漂移。
"""

from __future__ import annotations

import os
import sys
from typing import Any

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(TESTS_DIR)
SRC_DIR = os.path.join(PROJECT_ROOT, "src")
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

import ev_engine as ev  # noqa: E402
import live_coach as lc  # noqa: E402


def base_blizzard_strategy() -> dict:
    """返回雪原 EV 单测默认策略副本。"""
    return ev._get_default_strategy()


def default_weekend_selections(*, include_work_high: bool = True, work_low_base: int = 60, work_low_tips: int = 20) -> dict:
    """返回标准周末选项字典副本（含 17 扭蛋 / 13 公园 / 14 野餐 / 19 轻打工 / 可选 20 重打工）。"""
    sels: dict[int, dict[str, Any]] = {
        17: {"sel_id": 17, "status": 1, "ps_cost": 0, "base_gold": 0, "tips_gold": 0, "total_gold": 0},
        13: {"sel_id": 13, "status": 1, "ps_cost": 0, "base_gold": 0, "tips_gold": 0, "total_gold": 0},
        14: {"sel_id": 14, "status": 1, "ps_cost": 0, "base_gold": 0, "tips_gold": 0, "total_gold": 0},
        19: {
            "sel_id": 19,
            "status": 1,
            "ps_cost": 0,
            "base_gold": work_low_base,
            "tips_gold": work_low_tips,
            "total_gold": work_low_base + work_low_tips,
        },
    }
    if include_work_high:
        sels[20] = {"sel_id": 20, "status": 1, "ps_cost": -25, "base_gold": 120, "tips_gold": 0, "total_gold": 120}
    return sels


def make_state(
    exp_round: int = 10,
    round_no: int = 7,
    ps: int = 100,
    gold: int = 180,
    *,
    ps_max: int = 130,
    props: dict[int, int] | None = None,
    prop_val: int = 600,
    prop_max: dict[int, int] | None = None,
    prop_max_val: int = 1700,
    focus_level: int = 1,
    train_count: int = 0,
    train_up_need: int = 3,
    growth_rates: dict[int, int] | None = None,
    **overrides: Any,
) -> dict:
    """构造标准 ch5 育成状态字典。"""
    st = lc.make_initial_state()
    st["exp_round"] = exp_round
    st["round"] = round_no
    st["ps"] = ps
    st["ps_max"] = ps_max
    st["gold"] = gold
    st["props"] = dict(props) if props is not None else {k: prop_val for k in range(101, 107)}
    st["prop_max"] = dict(prop_max) if prop_max is not None else {k: prop_max_val for k in range(101, 107)}
    if growth_rates is not None:
        st["growth_rates"] = dict(growth_rates)
    st["focus_levels"] = {k: focus_level for k in range(1, 7)}
    st["base_focus_levels"] = {k: focus_level for k in range(1, 7)}
    st["train_counts"] = {k: train_count for k in range(1, 7)}
    st["train_up_need"] = {k: train_up_need for k in range(1, 7)}
    st.update(overrides)
    return st


def make_wk_state(
    exp_round: int = 13,
    round_no: int = 9,
    ps: int = 80,
    gold: int = 180,
    weekend_day: int = 1,
    store_items: list[dict] | None = None,
    gashapon_list: list[dict] | None = None,
    selections: dict | None = None,
    *,
    prop_val: int = 1300,
    prop_max_val: int = 1800,
    focus_level: int = 2,
    train_count: int = 1,
    train_up_need: int = 4,
    growth_rates: dict[int, int] | None = None,
    **overrides: Any,
) -> dict:
    """构造标准 ch5 周末状态字典。"""
    st = make_state(
        exp_round=exp_round,
        round_no=round_no,
        ps=ps,
        gold=gold,
        prop_val=prop_val,
        prop_max_val=prop_max_val,
        focus_level=focus_level,
        train_count=train_count,
        train_up_need=train_up_need,
        growth_rates=growth_rates if growth_rates is not None else {k: 0 for k in range(101, 107)},
    )
    st["round_type"] = 2
    st["weekend_day"] = weekend_day
    st["store_items"] = list(store_items or [])
    st["gashapon_list"] = list(gashapon_list or [])
    st["weekend_selections"] = dict(selections) if selections is not None else default_weekend_selections()
    st.update(overrides)
    return st


def make_blizzard_state(**overrides: Any) -> dict:
    """构造雪原越冬合训（ch6/ch7）标准状态字典。"""
    st = {
        "chapter_cfg_id": 6,
        "season_id": 5,
        "round": 1,
        "exp_round": 1,
        "round_type": 1,
        "weekend_day": 0,
        "ps": 110,
        "ps_max": 130,
        "gold": 120,
        "props": {101: 420, 102: 400, 103: 380, 104: 360, 105: 350, 106: 340},
        "prop_max": {101: 1600, 102: 1600, 103: 1600, 104: 1600, 105: 1600, 106: 1600},
        "main_char_id": 1004,
        "teammate_char_ids": [1004, 1011, 1021, 1031],
        "active_states": set(),
        "train_levels": {1: 1, 2: 1, 3: 1, 4: 1, 5: 1, 6: 1},
        "supactor_trammel": {11010: 25, 11001: 40, 11002: 40},
        "supactor_card_to_cfg": {1: 11010, 2: 11001, 3: 11002},
        "supactor_card_trammel": {1: 25, 2: 40, 3: 40},
        "has_lamp": True,
        "lamp_trammel": 25,
        "lamp_awake_level": 3,
        "lamp_break_level": 0,
        "lamp_fired_events": set(),
        "temperature": -33,
        "building_levels_by_mat": {21: 0, 22: 0, 23: 0},
        "building_materials": {21: 0, 22: 0, 23: 0},
        "store_ppa": {1: 0, 2: 0, 3: 0},
        "gasha_ppa": {1: 0, 2: 0, 3: 0},
        "minigame_ppa": {1: 0, 2: 0, 3: 0},
        "normal_store_buy_cnt": 0,
        "store_items": [],
        "gashapon_list": [],
        "minigame_list": [],
        "weekend_selections": {},
        "weekend_teammates": {},
        "work_base_salaries": {
            104: {"base_gold": 80, "tips_gold": 20, "ps_cost": 0},
            105: {"base_gold": 130, "tips_gold": 30, "ps_cost": -25},
        },
        "season_enhance_total_lv": 60,
        "witch_burst": False,
    }
    st.update(overrides)
    return st


def make_cmd(idx: int, gains: dict[int, int], *, include_meta: bool = True, **overrides: Any) -> dict:
    """构造标准训练命令字典。"""
    cmd: dict[str, Any] = {
        "idx": idx,
        "gains": dict(gains),
        "total_stat_gain": sum(gains.values()),
        "sup_cards": [],
        "sup_count": 0,
        "gold_count": 0,
        "rainbow_count": 0,
        "mate_ids": [],
        "mate_count": 0,
        "is_manager": False,
        "fail_rate": 0,
        "ps": 4 if idx == 6 else -20,
    }
    if include_meta:
        cmd["mate_extra_gains"] = 0
        cmd["pt"] = 10
    cmd.update(overrides)
    return cmd


def make_blizzard_cmd(idx: int = 1, **overrides: Any) -> dict:
    """构造雪原越冬合训（ch6/ch7）标准训练命令字典。"""
    gains = overrides.get("gains", {100 + idx: 24})
    cmd: dict[str, Any] = {
        "idx": idx,
        "train_type": idx,
        "ps": -20 if idx != 6 else 10,
        "pt": 10,
        "fail_rate": 0,
        "gains": gains,
        "before_bonus_gains": dict(gains),
        "before_burst_gains": {},
        "total_stat_gain": sum(gains.values()),
        "mate_extra_gains": 0,
        "sup_cards": [],
        "clone_sup_cards": [],
        "sup_count": 0,
        "gold_count": 0,
        "rainbow_count": 0,
        "mate_ids": [],
        "mate_count": 0,
        "is_manager": False,
        "preview_temperature": 0,
        "currency_tbl": {},
        "npc_currency_tbl": {},
        "extra_train_player_type": 2 if overrides.get("has_xiaodeng") else 0,
        "has_xiaodeng": False,
    }
    cmd.update(overrides)
    cmd["total_stat_gain"] = sum(cmd["gains"].values())
    return cmd


def make_dummy_train_cmds(gain_val: int = 18) -> list[dict]:
    """构造 6 项训练槽位的简化列表（含 cmd_idx / white_count 字段）。"""
    cmds = []
    for idx in range(1, 7):
        stat_id = 100 + idx
        cmds.append(
            make_cmd(
                idx,
                {stat_id: gain_val},
                cmd_idx=idx,
                ps=12 if idx == 6 else -20,
                pt=15,
                white_count=0,
                include_meta=False,
            )
        )
    return cmds


def build_shop_opt(st: dict, strategy: dict) -> dict:
    """按 ev_engine 周末上下文协议构造商店优化器句柄。"""
    sched_ctx = ev.get_upcoming_schedule_context(st)
    arch = ev.detect_lineup_archetype(st, strategy)
    week_no = sched_ctx["week_no"]
    next_week_trains = sched_ctx["next_week_trains"]
    is_final = next_week_trains == 0
    ctx = {
        "ps": st["ps"],
        "ps_cap": ev.get_ps_max(st),
        "gold": st["gold"],
        "props": st["props"],
        "prop_max": st["prop_max"],
        "round_num": st["round"],
        "wk_day": st.get("weekend_day", 1) or 1,
        "sched_ctx": sched_ctx,
        "arch": arch,
        "arch_work_bonus": float(arch.get("work_ev_bonus", 0.0)),
        "arch_gasha_mult": float(arch.get("gasha_ev_mult", 1.0)),
        "arch_mg_mult": float(arch.get("minigame_ev_mult", 1.0)),
        "arch_shop_stat_buy": bool(arch.get("shop_stat_weekend_buy", False)),
        "week_no": week_no,
        "next_week_trains": next_week_trains,
        "lookahead_notes": sched_ctx["lookahead_notes"],
        "is_final_single_weekend": is_final,
        "has_weekend_train": False,
        "day_tag": "",
        "cur_label": "周六",
        "gold_keep_unit_ev": 0.0 if is_final else (0.36 if week_no <= 4 else 0.30),
        "scored_sat_trains": [],
    }
    return ev._build_weekend_shop_optimizer(st, strategy, ctx)
