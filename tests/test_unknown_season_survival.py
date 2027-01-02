#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
tests/test_unknown_season_survival.py — 「无人值守过新剧本」生存烟测

模拟未来未知剧本 chapter_cfg_id=8, season_id=3 的完整 48 回合 + 决赛（R49）合成协议日志：
1. 逐回合/逐事件喂入 edu_state_machine 并即时 drain 众包事件队列（防 16 条环形截断），全程 0 异常；
2. 平日/周末/扭蛋/剧情/决赛清仓全部 EV 核心入口 0 异常且仅产出有限数值，未知扭蛋显式标「未收录#39801」；
3. 全 15 个 HUD 模式（MODE_BADGE_BUILDERS）在未知章节状态下标定 0 崩溃且返回合规 (list, str)；
4. run_replayer.parse_run_all_from_text 成功解析整份 48 回合合成日志并产出预期回合数与终局 final_state；
5. 验证观测事件完整覆盖 chapter_family == "other" 下的 unknown_entity(event/state/equip)、store_shelf、
   store_buy_diff、gasha_pool、gasha_buy_diff、event_branch_diff、wish_task_obs；
6. 云端 Data Pack 热更闭环：临时注入 "other" 桶 overlay（39901 商店项 + 39801 扭蛋项），
   验证 get_store_item_meta 与 calc_gashapon_dynamic_ev 立即可读取云端热更配置（finally 严格还原）。
"""

from __future__ import annotations

import copy
import math
import os
import re
import sys
import tempfile
import unittest

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR = os.path.dirname(TESTS_DIR)
SRC_DIR = os.path.join(ROOT_DIR, "src")
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

import coach_catalogs as cc  # noqa: E402
import crowd_dict as cd  # noqa: E402
import edu_state_machine as esm  # noqa: E402
import equipment_advisor as ea  # noqa: E402
import hud_badges as hb  # noqa: E402
import run_replayer as rr  # noqa: E402
import skill_advisor as sa  # noqa: E402
import store_visual_parser as svp  # noqa: E402
from ev import gacha as ev_gacha  # noqa: E402
from ev import primitives as ev_prim  # noqa: E402
from ev import shop_advice as ev_shop  # noqa: E402
from ev import training as ev_train  # noqa: E402
from ev import weekday_shop as ev_wshop  # noqa: E402
from ev import weekend as ev_wk  # noqa: E402
from ev import events as ev_events  # noqa: E402


_CH8_ID = 8
_SEASON_ID = 3
_UNKNOWN_MAIN_CHAR = 1999
_UNKNOWN_SUP_CFG = 19999
_UNKNOWN_STATE_ID = 9999901
_UNKNOWN_STORY_ID = "9199001"
_UNKNOWN_WISH_TASK_ID = 999901
_UNKNOWN_STORE_WEEKDAY = (39901, 39902, 39903)
_UNKNOWN_STORE_WEEKEND = (39904, 39905, 39906)
_UNKNOWN_GASHA_IDS = (39801, 39802, 39803, 39804)
_DEFAULT_STRATEGY = cc.load_strategy("training_flow") or {
    "name": "训练流",
    "archetype": "training",
    "weights": {"stat_base_value": {str(k): 1.0 for k in range(101, 107)}},
}


def _assert_finite_numbers(obj, test_case: unittest.TestCase, path: str = "root") -> None:
    """递归检查数值结果不含 NaN / Inf。"""
    if isinstance(obj, bool):
        return
    if isinstance(obj, float):
        test_case.assertTrue(math.isfinite(obj), f"非有限浮点数 {obj!r} at {path}")
        return
    if isinstance(obj, dict):
        for k, v in obj.items():
            _assert_finite_numbers(v, test_case, f"{path}.{k}")
        return
    if isinstance(obj, (list, tuple)):
        for idx, v in enumerate(obj):
            _assert_finite_numbers(v, test_case, f"{path}[{idx}]")


def _fmt_props(props: dict[int, int]) -> str:
    parts = [f"[{i}] = {{key = {k}, value = {v}}}" for i, (k, v) in enumerate(sorted(props.items()), 1)]
    return "{ " + ", ".join(parts) + " }"


def _fmt_train_cmds(round_num: int) -> str:
    entries = []
    for idx in range(1, 7):
        stat_k = 100 + idx
        gain = 14 + (round_num % 7) + (idx % 3) * 2
        sec_k = 101 + (idx % 6)
        sec_g = 4 + (round_num % 3)
        ps_cost = -16 if idx != 5 else -12
        fail_rate = 0 if round_num % 5 != 0 else 8
        entries.append(
            f"    [{idx}] = {{\n"
            f"      idx = {idx},\n"
            f"      train_type = {idx},\n"
            f"      ps = {ps_cost},\n"
            f"      pt = 20,\n"
            f"      fail_rate = {fail_rate},\n"
            f"      is_edu_manager = {'true' if idx == 1 else 'false'},\n"
            f"      before_bonus_property_tbl = {{ [1] = {{key = {stat_k}, value = {gain}}}, [2] = {{key = {sec_k}, value = {sec_g}}} }},\n"
            f"      company_supactor_tbl = {{ [1] = {{card_id = 99001, value = {1 if idx == (round_num % 6) + 1 else 0}}} }},\n"
            f"      company_teammate_tbl = {{ [1] = {{teammate_id = 1999}} }},\n"
            f"    }}"
        )
    return "{\n" + ",\n".join(entries) + "\n  }"


def _fmt_store_items(ids: tuple[int, ...], prices: tuple[int, ...]) -> str:
    entries = []
    for i, (iid, pr) in enumerate(zip(ids, prices), 1):
        entries.append(
            f"      [{i}] = {{edu_item_id = {iid}, edu_item_num = 2, "
            f"edu_item_price = {{ {{key = 1, value = {pr}}} }}, frozen = false, restock_item_effect_percent = 0}}"
        )
    return "{\n" + ",\n".join(entries) + "\n    }"


def _fmt_gasha_list() -> str:
    prices = (60, 80, 100, 120)
    entries = []
    for i, (cid, pr) in enumerate(zip(_UNKNOWN_GASHA_IDS, prices), 1):
        entries.append(
            f"      [{i}] = {{team_building_cfg_id = {cid}, price = {{ {{key = 1, value = {pr}}} }}, "
            f"teammate_data_list = {{ {{teammate_id = 1999}} }}}}"
        )
    return "{\n" + ",\n".join(entries) + "\n    }"


def _fmt_wish_block(progress: int, left_round: int, status: int) -> str:
    return (
        f"  edu_target_task = {{\n"
        f"    task_list = {{\n"
        f"      [1] = {{left_round = {left_round}, task_cfg_id = {_UNKNOWN_WISH_TASK_ID}, "
        f"task_progress = {progress}, task_status = {status}}},\n"
        f"    }},\n"
        f"  }},"
    )


def _build_full_ch8_log_lines() -> list[str]:
    """构造贴近真实协议的 chapter_cfg_id=8, season_id=3 全 48 回合 + 决赛(R49)合成日志行。"""
    lines: list[str] = []
    props = {k: 320 for k in range(101, 107)}
    prop_max = {k: 1600 for k in range(101, 107)}
    gold = 360
    ps = 95
    ps_max = 130

    def emit_block(body_lines: list[str]) -> None:
        lines.append("[EDU_MODEL] 更新育成数据 {\n")
        for bl in body_lines:
            lines.append(bl if bl.endswith("\n") else (bl + "\n"))
        lines.append("}\n")

    for r in range(1, 50):
        day_in_wk = ((r - 1) % 7) + 1
        if r == 49:
            round_type = 3
        elif day_in_wk in (6, 7):
            round_type = 2
        elif r in (7, 21, 35, 42):
            round_type = 3
        else:
            round_type = 1

        # 构造未知心愿任务生命周期：R2~R6 进行中 -> R7 达标 completed -> R10~R12 再次出现 -> R13 failed
        wish_extra = ""
        if r == 2:
            wish_extra = _fmt_wish_block(progress=1, left_round=5, status=1)
        elif r == 4:
            wish_extra = _fmt_wish_block(progress=3, left_round=3, status=1)
        elif r == 7:
            wish_extra = _fmt_wish_block(progress=5, left_round=0, status=2)
        elif r == 10:
            wish_extra = _fmt_wish_block(progress=1, left_round=3, status=1)
        elif r == 13:
            wish_extra = _fmt_wish_block(progress=1, left_round=0, status=3)

        body = [
            f"  chapter_cfg_id = {_CH8_ID},",
            f"  season_id = {_SEASON_ID},",
            f"  experience_round = {r},",
            f"  round_type = {round_type},",
            f"  ps = {ps},",
            f"  ps_max = {ps_max},",
            f"  currency_list = {{ {{key = 1, value = {gold}}} }},",
        ]
        if r == 1:
            body.extend([
                "  supactor_dict = {",
                f"    [1] = {{awake_level = 2, break_level = 1, card_id = 99001, cfg_id = {_UNKNOWN_SUP_CFG}}},",
                "  },",
                "  states = {",
                f"    [1] = {{operating_status = 1, round_num = 10, state_id = {_UNKNOWN_STATE_ID}}},",
                "  },",
                "  edu_team_info = {",
                "    initactor = {",
                f"      cfg_id = {_UNKNOWN_MAIN_CHAR},",
                f"      property_tbl = {_fmt_props(props)},",
                f"      property_max_tbl = {_fmt_props(prop_max)},",
                "    },",
                "  },",
            ])
        else:
            body.extend([
                "  initactor = {",
                f"    cfg_id = {_UNKNOWN_MAIN_CHAR},",
                f"    property_tbl = {_fmt_props(props)},",
                f"    property_max_tbl = {_fmt_props(prop_max)},",
                "  },",
            ])

        if wish_extra:
            body.append(wish_extra)

        if round_type == 1:
            # 平日完整 6 个 train_cmds + 平日商店货架（含 39901..39903）
            body.append(f"  train_cmds = {_fmt_train_cmds(r)},")
            if r in (3, 15, 29, 44):
                body.append("  edu_store_info = {")
                body.append("    edu_store_open_status = true,")
                body.append(f"    items_data = {_fmt_store_items(_UNKNOWN_STORE_WEEKDAY, (50, 70, 90))},")
                body.append("  },")
            emit_block(body)

            # R3 平日：执行一次真实商店购买差分（39901）
            if r == 3:
                lines.append(
                    f"[NETWORK]    request_call:    education.cs_buy_edu_item    {{buy_num = 1,store_item_id = {_UNKNOWN_STORE_WEEKDAY[0]}}}\n"
                )
                gold -= 50
                props[101] += 22
                emit_block([f"  currency_list = {{ {{key = 1, value = {gold}}} }},"])
                lines.append("[EDU_MODEL]UnlockData 解锁育成数据\n")
                emit_block([
                    "  initactor = {",
                    f"    property_tbl = {_fmt_props(props)},",
                    "  },",
                ])

            # R5 平日：执行一次完整未知剧情与分支差分（ev_id=9199001）
            if r == 5:
                lines.append(f"[EDU_MODEL]_LoadStory: {_UNKNOWN_STORY_ID} 未知新剧本事件\n")
                lines.append("[SCENARIO]进入选择节点\n")
                lines.append("[NETWORK]    request_call:    education.cs_event_branch    {branch_idx = 2}\n")
                props[102] += 18
                gold += 30
                emit_block([
                    f"  currency_list = {{ {{key = 1, value = {gold}}} }},",
                    "  initactor = {",
                    f"    property_tbl = {_fmt_props(props)},",
                    "  },",
                ])
                lines.append("[EDU_MODEL]_SwitchState 离开状态: 2\n")

            chosen_idx = (r % 6) + 1
            props[100 + chosen_idx] += 15
            ps = max(25, ps - 10)
            gold += 20
            lines.append(f"[NETWORK]    request_call:    education.cs_train    {{cmd_idx = {chosen_idx}}}\n")
            lines.append(
                f"[NETWORK]    dispatch:    education.sc_train_result_end    {{cmd_idx = {chosen_idx}, code = 0, total_bonus = 120, multi = 100}}\n"
            )
        elif round_type == 2:
            # 周末货架（含 39904..39906）+ 未知扭蛋池（39801..39804）
            body.append("  edu_store_info = {")
            body.append("    edu_store_open_status = true,")
            body.append(f"    items_data = {_fmt_store_items(_UNKNOWN_STORE_WEEKEND, (60, 80, 110))},")
            body.append("  },")
            body.append("  edu_team_building_data = {")
            body.append(f"    team_building_list = {_fmt_gasha_list()},")
            body.append("  },")
            emit_block(body)

            if r == 6:
                # 真实扭蛋购买差分：选择槽位 1（39801，price=60）
                lines.append("[NETWORK]    request_call:    education.cs_select_edu_activity    {building_cfg_id = 6,selection_cfg_id = 1}\n")
                lines.append("[NETWORK]    request_call:    education.cs_select_team_building    {index = 1, is_choose = true}\n")
                emit_block([f"  pending_team_building_list = {{ {{cfg_id = {_UNKNOWN_GASHA_IDS[0]}}} }},"])
                lines.append("[NETWORK]    dispatch:    education.sc_team_building_effect    {is_finish = true}\n")
                gold -= 60
                props[103] += 36
                lines.append(f"[EDU_MODEL]解锁育成货币    1    {gold}\n")
                lines.append("[EDU_MODEL]UnlockState 解锁育成状态    11\n")
                emit_block([
                    f"  experience_round = {r + 1},",
                    "  initactor = {",
                    f"    property_tbl = {_fmt_props(props)},",
                    "  },",
                ])
            else:
                lines.append("[NETWORK]    request_call:    education.cs_select_edu_activity    {building_cfg_id = 8,selection_cfg_id = 1}\n")
                gold += 80
                ps = min(ps_max, ps + 30)
        else:
            # 关键赛 / 决赛（R49）清仓货架
            body.append("  edu_store_info = {")
            body.append("    edu_store_open_status = true,")
            body.append(f"    items_data = {_fmt_store_items(_UNKNOWN_STORE_WEEKEND, (40, 60, 100))},")
            body.append("  },")
            emit_block(body)
            gold += 70
            ps = min(ps_max, ps + 20)

    # 终局结算包
    lines.append("[NETWORK]    dispatch:    education.sc_education_result    {\n")
    lines.append("  new_rank = 18500,\n")
    lines.append("}\n")
    return lines


def _feed_lines_into_state_machine(
    lines: list[str],
    obs: cd.CrowdDictObserver,
    hud_cfg: dict,
) -> tuple[dict, list[dict], list[dict], dict]:
    """逐行/逐块驱动状态机并即时 drain 众包队列，收集关键阶段状态快照与原始众包事件。"""
    st = esm.make_initial_state()
    raw_crowd_events: list[dict] = []
    drained_obs: list[dict] = []
    snaps: dict[str, dict] = {}

    i = 0
    n = len(lines)
    while i < n:
        ln = lines[i]
        if ln.startswith("[EDU_MODEL] 更新育成数据 {"):
            buf = [ln]
            i += 1
            while i < n:
                buf.append(lines[i])
                if lines[i].rstrip() == "}":
                    i += 1
                    break
                i += 1
            esm.update_state_from_token(st, "".join(buf))
        elif ln.startswith("[EDU_MODEL]_LoadStory:"):
            m = re.match(r"\[EDU_MODEL\]_LoadStory:\s*(\d+)\s+(.+)", ln.strip())
            if m:
                esm.apply_load_story_event(st, m.group(1), m.group(2))
            i += 1
        else:
            esm.update_ui_state_from_line(st, ln)
            i += 1

        # 每步先留档原始 _crowd_events 再即时 drain（防 16 条环形缓冲截断）
        if st.get("_crowd_events"):
            raw_crowd_events.extend(copy.deepcopy(st["_crowd_events"]))
            obs.drain_state_events(st, hud_config=hud_cfg)

        er = esm.infer_exp_round(st)
        if er == 3 and "weekday_r3" not in snaps and st.get("store_items"):
            snaps["weekday_r3"] = esm.clone_state_snapshot(st)
        if er == 5 and "story_r5" not in snaps and st.get("cur_story") and st["cur_story"][0] == _UNKNOWN_STORY_ID:
            snaps["story_r5"] = esm.clone_state_snapshot(st)
        if er == 6 and "weekend_r6" not in snaps and st.get("gashapon_list"):
            snaps["weekend_r6"] = esm.clone_state_snapshot(st)
        if er == 49 and "final_r49" not in snaps and st.get("store_items"):
            snaps["final_r49"] = esm.clone_state_snapshot(st)

    drained_obs.extend(obs.peek_queue())
    return st, raw_crowd_events, drained_obs, snaps


def _extract_train_cmds_from_log_for_round(lines: list[str], target_round: int) -> list[dict]:
    """从合成日志中提取指定回合的完整 train_cmds。"""
    import edu_log_parser as elp

    i = 0
    n = len(lines)
    while i < n:
        if lines[i].startswith("[EDU_MODEL] 更新育成数据 {"):
            buf = [lines[i]]
            i += 1
            while i < n:
                buf.append(lines[i])
                if lines[i].rstrip() == "}":
                    i += 1
                    break
                i += 1
            blk = "".join(buf)
            if f"experience_round = {target_round}," in blk and "train_cmds" in blk:
                return elp.parse_train_cmd_block(blk)
        else:
            i += 1
    return []


class TestUnknownSeasonSurvival(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="hoopcoach_unknown_s3_")
        self._orig_cache = cd.OVERLAY_CACHE_PATH
        cd.OVERLAY_CACHE_PATH = os.path.join(self._tmp.name, "overlay.json")
        cd.reset_overlay_cache()
        self.hud_cfg = {
            "crowd_dict_enabled": True,
            "crowd_dict_pull_enabled": False,
            "crowd_dict_install_salt": "abcdef0123456789",
        }
        self.lines = _build_full_ch8_log_lines()
        self.full_text = "".join(self.lines)

    def tearDown(self) -> None:
        cd.OVERLAY_CACHE_PATH = self._orig_cache
        cd.reset_overlay_cache()
        self._tmp.cleanup()

    def test_full_48_round_survival_ev_hud_replay_and_crowd_capture(self) -> None:
        obs = cd.CrowdDictObserver()
        final_st, raw_evs, _drained, snaps = _feed_lines_into_state_machine(self.lines, obs, self.hud_cfg)

        # 1) 状态机全程 0 异常并到达终局 R49
        self.assertEqual(int(final_st.get("chapter_cfg_id", 0)), _CH8_ID)
        self.assertEqual(int(final_st.get("season_id", 0)), _SEASON_ID)
        self.assertGreaterEqual(esm.infer_exp_round(final_st), 49)

        # 2) 全部核心 EV 入口：0 异常、有限数值、未知扭蛋明确标 未收录#39801
        r3_st = snaps["weekday_r3"]
        r3_cmds = _extract_train_cmds_from_log_for_round(self.lines, 3)
        self.assertEqual(len(r3_cmds), 6)
        train_scored = ev_train.score_training_turn(r3_st, r3_cmds, _DEFAULT_STRATEGY)
        self.assertGreaterEqual(len(train_scored), 6)
        _assert_finite_numbers(train_scored, self, "score_training_turn")

        wshop_items = ev_wshop.extract_weekday_shop_items(r3_st, train_scored, _DEFAULT_STRATEGY)
        wshop_badge = ev_wshop.extract_weekday_shop_badge(r3_st, train_scored, _DEFAULT_STRATEGY)
        _assert_finite_numbers(wshop_items, self, "extract_weekday_shop_items")
        self.assertIsInstance(wshop_badge, (str, tuple, dict))

        r6_st = snaps["weekend_r6"]
        wk_adv = ev_wk.evaluate_weekend_and_shop(r6_st, _DEFAULT_STRATEGY)
        self.assertIsInstance(wk_adv, dict)
        _assert_finite_numbers(wk_adv, self, "evaluate_weekend_and_shop")

        g_ev, g_lbl, g_extra = ev_gacha.calc_gashapon_dynamic_ev(
            _UNKNOWN_GASHA_IDS[0], 60, 1, r6_st, _DEFAULT_STRATEGY
        )
        self.assertTrue(math.isfinite(float(g_ev)))
        self.assertIn(f"未收录#{_UNKNOWN_GASHA_IDS[0]}", g_lbl)
        self.assertNotIn("蓝蛋", g_lbl)
        self.assertIsInstance(g_extra, int)

        r5_st = snaps["story_r5"]
        story_adv = ev_events.evaluate_story_event(
            _UNKNOWN_STORY_ID, "未知新剧本事件", r5_st, _DEFAULT_STRATEGY, {}
        )
        _assert_finite_numbers(story_adv, self, "evaluate_story_event")

        r49_st = snaps["final_r49"]
        final_plan = ev_shop.plan_final_match_shop_clearance(r49_st, _DEFAULT_STRATEGY)
        _assert_finite_numbers(final_plan, self, "plan_final_match_shop_clearance")

        # 3) 全 15 个 HUD 模式 0 崩溃且返回合规 (list, str)
        self.assertEqual(len(hb.MODE_BADGE_BUILDERS), 15)
        for mode in hb.MODE_BADGE_BUILDERS:
            state_for_mode = r6_st if mode.startswith("weekend") else (r49_st if mode in ("store", "match_ready") else r3_st)
            res = hb.build_badges_for_mode(
                mode,
                state_for_mode,
                hud_config=self.hud_cfg,
                strategy=_DEFAULT_STRATEGY,
                last_turn_scored=train_scored,
                last_wk_adv=wk_adv,
                last_story_adv=story_adv,
                last_skill_evals=[],
                stat_names=cc.STAT_NAMES,
                store_item_catalog=cc.STORE_ITEM_CATALOG,
                extract_weekday_shop_badge_fn=ev_wshop.extract_weekday_shop_badge,
                extract_weekday_shop_items_fn=ev_wshop.extract_weekday_shop_items,
                plan_final_match_shop_clearance_fn=ev_shop.plan_final_match_shop_clearance,
                format_weekday_hud_tips_fn=ev_wshop.format_weekday_hud_tips,
                format_weekday_shop_tip_fn=ev_wshop.format_weekday_shop_tip,
                get_whistle_step_fn=ev_prim.get_whistle_step,
                check_lineup_and_equip_synergy_fn=ea.check_lineup_and_equip_synergy,
                get_char_role_tags_fn=sa.get_char_role_tags,
            )
            self.assertIsInstance(res, tuple, f"mode={mode} 未返回 tuple")
            self.assertEqual(len(res), 2, f"mode={mode} 返回长度 != 2")
            self.assertIsInstance(res[0], list, f"mode={mode} badges 非 list")
            self.assertIsInstance(res[1], str, f"mode={mode} trough 非 str")

        # 4) run_replayer 单趟解析整份 48 回合合成日志
        turns, rep_final_state, wk_turns, story_turns = rr.parse_run_all_from_text(self.full_text)
        self.assertGreaterEqual(len(turns), 25)
        self.assertGreaterEqual(len(wk_turns), 1)
        self.assertEqual(len(story_turns), 1)
        self.assertEqual(story_turns[0]["ev_id"], _UNKNOWN_STORY_ID)
        self.assertEqual(int(rep_final_state.get("chapter_cfg_id", 0)), _CH8_ID)
        self.assertGreaterEqual(esm.infer_exp_round(rep_final_state), 49)

        # 5) 众包采集完整性（全部 chapter_family == "other"）
        other_evs = [e for e in raw_evs if e.get("chapter_family") == "other"]
        ev_types = {e.get("type") for e in other_evs}
        for req_type in (
            "unknown_entity",
            "store_shelf",
            "store_buy_diff",
            "gasha_pool",
            "gasha_buy_diff",
            "event_branch_diff",
            "wish_task_obs",
        ):
            self.assertIn(req_type, ev_types, f"缺失 chapter_family=='other' 的事件类型 {req_type}")

        unk_kinds = {
            (e.get("entity_kind"), int(e.get("entity_id", 0) or 0))
            for e in other_evs
            if e.get("type") == "unknown_entity"
        }
        self.assertIn(("event", int(_UNKNOWN_STORY_ID)), unk_kinds)
        self.assertIn(("state", _UNKNOWN_STATE_ID), unk_kinds)
        self.assertIn(("equip", _UNKNOWN_SUP_CFG), unk_kinds)

        wish_phases = {
            e.get("obs_phase")
            for e in other_evs
            if e.get("type") == "wish_task_obs" and int(e.get("task_cfg_id", 0) or 0) == _UNKNOWN_WISH_TASK_ID
        }
        self.assertTrue({"progress", "completed", "failed"}.issubset(wish_phases), f"wish_phases={wish_phases}")

        # 6) 校验未知商店 39901..39906 未命中 overlay 时返回 None（且 ch1-ch4 基础通用道具向后兼容）
        ch8_st = {"chapter_cfg_id": _CH8_ID, "season_id": _SEASON_ID}
        for iid in _UNKNOWN_STORE_WEEKDAY + _UNKNOWN_STORE_WEEKEND:
            self.assertIsNone(ev_prim.get_store_item_meta(iid, ch8_st))
        ch4_st = {"chapter_cfg_id": 4}
        self.assertIs(ev_prim.get_store_item_meta(1001, ch4_st), cc.STORE_ITEM_CATALOG[1001])

    def test_cloud_overlay_other_bucket_hot_reload_closed_loop(self) -> None:
        ch8_st = {
            "chapter_cfg_id": _CH8_ID,
            "season_id": _SEASON_ID,
            "round": 6,
            "exp_round": 6,
            "ps": 90,
            "ps_max": 130,
            "gold": 300,
            "props": {k: 400 for k in range(101, 107)},
            "prop_max": {k: 1600 for k in range(101, 107)},
        }
        with cd._OVERLAY_LOCK:
            orig_mem = copy.deepcopy(cd._OVERLAY_MEM)
            orig_mem_path = cd._OVERLAY_MEM_PATH
        try:
            mock_ov = cd.build_empty_overlay(dict_version="ch8.hotfix.1")
            mock_ov.setdefault("store_items", {})["other"] = {
                "39901": {
                    "name": "新赛季星辉饮",
                    "cat": "stat",
                    "orig_price": 50,
                    "mode": "single",
                    "stat": 101,
                    "gain": 28,
                }
            }
            mock_ov.setdefault("gasha_specs", {})["other"] = {
                "39801": {
                    "name": "新赛季投射蛋",
                    "short": "热更·投射+45",
                    "stat": 101,
                    "per_stat_gain": 45,
                    "orig_price": 60,
                }
            }
            mock_ov["sha256"] = cd.compute_overlay_sha256(mock_ov)
            # 经过官方白名单校验（含 SHA-256 字段），验证 "other" 桶可原生通过 validate_and_sanitize_overlay
            sanitized_ov, vstats = cd.validate_and_sanitize_overlay(mock_ov)
            self.assertIsNotNone(sanitized_ov, f"validate failed: {vstats}")
            self.assertIn("39901", (sanitized_ov.get("store_items") or {}).get("other") or {})
            self.assertIn("39801", (sanitized_ov.get("gasha_specs") or {}).get("other") or {})
            with cd._OVERLAY_LOCK:
                cd._OVERLAY_MEM = sanitized_ov
                cd._OVERLAY_MEM_PATH = cd._resolve_overlay_cache_path()

            self.assertIsNotNone(cd.lookup_overlay_store_item(39901, "other"))
            self.assertIsNotNone(cd.lookup_overlay_gasha_spec(39801, "other"))
            ov_map_other = cd.get_overlay_store_items_map("other")
            self.assertIn(39901, ov_map_other)
            self.assertEqual(ov_map_other[39901]["name"], "新赛季星辉饮")

            # HUD 商店目录合并在 "other" 章节正确读取云端 overlay，且严格隔离 ch5/blizzard 本机学习项串场
            orig_cb = hb.get_registered_hud_callback("get_overlay_store_items_fn")
            hb.register_hud_badge_callbacks(get_overlay_store_items_fn=cd.get_overlay_store_items_map)
            try:
                st_with_learned = dict(
                    ch8_st,
                    blizzard_store_learned_map={
                        39911: {"name": "雪原串场项", "cat": "stat", "chapter_family": "blizzard"},
                        39912: {"name": "老章串场项", "cat": "stat", "chapter_family": "ch5"},
                        39913: {"name": "本季学习项", "cat": "stat", "chapter_family": "other"},
                    },
                )
                eff_cat = hb._get_effective_store_catalog({}, st_with_learned)
                self.assertIn(39901, eff_cat)
                self.assertEqual(eff_cat[39901]["name"], "新赛季星辉饮")
                self.assertIn(39913, eff_cat)
                self.assertNotIn(39911, eff_cat)
                self.assertNotIn(39912, eff_cat)
            finally:
                hb.register_hud_badge_callbacks(get_overlay_store_items_fn=orig_cb)

            # "other" 章节无 1045 白神时不误判 30001..30099 为白神特供，且不误套雪原 31xxx 静态原价/品质
            self.assertFalse(hb._is_legacy_shira_item_id(30007, ch8_st))
            self.assertTrue(hb._is_legacy_shira_item_id(30007, dict(ch8_st, teammate_char_ids=[1045])))
            self.assertIsNone(hb.resolve_store_item_orig_price({"id": 31001, "price": 50}, {}, ch8_st))
            self.assertEqual(hb.resolve_store_item_rarity(31001, catalog={}, state=ch8_st), "")

            # store_visual_parser 对 "other" 桶同样遵守 overlay 查重、本机缓存准入与离架残影跨章节隔离
            self.assertTrue(svp._is_entry_in_static_or_overlay(39901, "other"))
            self.assertFalse(svp._is_entry_in_static_or_overlay(39902, "other"))
            st_off_shelf = dict(
                ch8_st,
                blizzard_store_learned_map={
                    39911: {"name": "雪原串场项", "cat": "stat", "chapter_family": "blizzard"},
                    39913: {"name": "本季已学项", "cat": "stat", "chapter_family": "other"},
                },
            )
            off_names = svp.collect_off_shelf_known_store_names(st_off_shelf)
            self.assertIn("本季已学项", off_names)
            self.assertNotIn("雪原串场项", off_names)
            self.assertNotIn("精力饮料", off_names)
            self.assertTrue(
                svp._is_persistable_local_store_entry(
                    {
                        "item_id": 39902,
                        "name": "新赛季未知果冻",
                        "cat": "stamina",
                        "mode": "single",
                        "confidence": 0.95,
                        "approx": False,
                        "reason": "exact_match",
                    },
                    iid=39902,
                    fam="other",
                )
            )

            meta_39901 = ev_prim.get_store_item_meta(39901, ch8_st)
            self.assertIsNotNone(meta_39901)
            self.assertEqual(meta_39901["name"], "新赛季星辉饮")
            self.assertEqual(meta_39901["gain"], 28)
            self.assertTrue(meta_39901.get("_from_crowd_overlay"))

            # 未热更的 39902 仍诚实返回 None
            self.assertIsNone(ev_prim.get_store_item_meta(39902, ch8_st))

            # 39801 扭蛋立即读取云端热更配置
            g_ev, g_lbl, _g_extra = ev_gacha.calc_gashapon_dynamic_ev(39801, 60, 0, ch8_st, _DEFAULT_STRATEGY)
            self.assertTrue(math.isfinite(float(g_ev)))
            self.assertEqual(g_lbl, "热更·投射+45")
            self.assertGreater(g_ev, 40.0)

            # 未热更的 39802 仍保持中性降级标记
            u_ev, u_lbl, _u_extra = ev_gacha.calc_gashapon_dynamic_ev(39802, 80, 0, ch8_st, _DEFAULT_STRATEGY)
            self.assertTrue(math.isfinite(float(u_ev)))
            self.assertIn("未收录#39802", u_lbl)
        finally:
            with cd._OVERLAY_LOCK:
                cd._OVERLAY_MEM = orig_mem
                cd._OVERLAY_MEM_PATH = orig_mem_path


if __name__ == "__main__":
    unittest.main()
