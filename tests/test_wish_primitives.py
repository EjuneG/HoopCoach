#!/usr/bin/env python3
"""
test_wish_primitives.py — #75 协议原语驱动通用心愿引擎回归测试套件

覆盖范围：
1. edu_state_machine.py 通用解析 edu_target_task.task_list -> active_wish_tasks（支持多任务并发、动态 deadline_round、
   未知任务归因差分、status 1->2 达标临界捕获、wish_task_obs / event_branch_diff 上报与 gasha_buy_diff.max_ps_delta）；
2. ev/primitives.py is_blizzard_wish_gated() 对任意 active_wish_tasks 与 910xxxx/91xxxx 剧情事件的自动解锁（且防 9104720 误解锁）；
3. wish_tasks(kind=='gold_hold') 驱动留金护栏泛化（林原树里等新角色零代码复用、不误触发龙宫寺刷店清仓、未知任务绝不锁金币）
   以及通用 accumulate 进度推力调度器（stat_gain/train_count/shop_buy/gasha_buy/teammate_count，有界护栏 <= reward_ev）；
4. ev/events.py、hud_badges.py（及私有仓 char_wishes.py）只读消费 crowd_dict 缓存中的 event_choices / wish_tasks / wish_guides，
   并对未收录 910xxxx 分支与未知 task_cfg_id 做客观优雅降级提示。
"""

from __future__ import annotations

import copy
import json
import os
import sys
import tempfile
import unittest

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(ROOT_DIR, "src")
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

import crowd_dict as cd
import edu_state_machine as esm
import hud_badges as hb
from ev import events as ev_events
from ev import gacha as ev_gacha
from ev import keep_gold as ev_keep_gold
from ev import primitives as ev_prim
from ev import shop_core as ev_shop_core
from ev import strategy as ev_strategy
from ev import training as ev_training


def _sign_overlay(obj: dict) -> dict:
    out = copy.deepcopy(obj)
    out.setdefault("schema", cd.OVERLAY_SCHEMA_VERSION)
    out.setdefault("dict_version", "wish.test.1")
    out.setdefault("generated_at", "2027-01-02T00:00:00Z")
    out.setdefault("ingest_enabled", True)
    out.setdefault("min_client_version", "0.35.0")
    out.setdefault("store_items", {"blizzard": {}, "ch5": {}})
    out.setdefault("blizzard_gashapon", {})
    out.setdefault("gasha_specs", {"blizzard": {}, "ch5": {}})
    out.setdefault("event_choices", {})
    out.setdefault("wish_tasks", {})
    out.setdefault("wish_guides", {})
    out.setdefault("verified_overrides", {})
    out.setdefault("sig", "")
    out.pop("sha256", None)
    out["sha256"] = cd.compute_overlay_sha256(out)
    return out


class _OverlaySandboxMixin:
    """在临时目录中安全注入并恢复 crowd_dict overlay 缓存，避免任何跨用例污染。"""

    def _setup_overlay_sandbox(self) -> None:
        self._orig_overlay_path = cd.OVERLAY_CACHE_PATH
        self._tmp_dir = tempfile.TemporaryDirectory()
        cd.OVERLAY_CACHE_PATH = os.path.join(self._tmp_dir.name, "overlay.json")
        cd.reset_overlay_cache()
        hb.register_hud_badge_callbacks(
            lookup_verified_override_fn=cd.lookup_verified_override,
            lookup_overlay_wish_task_fn=cd.lookup_overlay_wish_task,
            lookup_overlay_wish_guide_fn=cd.lookup_overlay_wish_guide,
        )

    def _teardown_overlay_sandbox(self) -> None:
        cd.OVERLAY_CACHE_PATH = self._orig_overlay_path
        cd.reset_overlay_cache()
        self._tmp_dir.cleanup()

    def _install_overlay(self, payload: dict) -> None:
        signed = _sign_overlay(payload)
        with open(cd.OVERLAY_CACHE_PATH, "w", encoding="utf-8") as f:
            json.dump(signed, f, ensure_ascii=False)
        cd.reset_overlay_cache()
        loaded = cd.load_cached_overlay()
        self.assertIsNotNone(loaded)


class TestStateMachineWishParsingAndCrowdObs(unittest.TestCase, _OverlaySandboxMixin):
    def setUp(self) -> None:
        self._setup_overlay_sandbox()

    def tearDown(self) -> None:
        self._teardown_overlay_sandbox()

    def test_generic_task_list_multi_tasks_and_dynamic_deadline(self) -> None:
        st = esm.make_initial_state()
        st["chapter_cfg_id"] = 6
        st["main_char_id"] = 1046
        tok = """
  experience_round = 10
  gold = 180
  edu_target_task = {
    task_list = {
      [1] = {left_round = 12, task_cfg_id = 189, task_progress = 30, task_status = 1},
      [2] = {task_cfg_id = 190, task_status = 1, task_progress = 2, left_round = 999},
    }
  }
"""
        esm.update_state_from_token(st, tok)

        active = st.get("active_wish_tasks") or []
        self.assertEqual(len(active), 2)
        self.assertEqual(active[0]["id"], 189)
        self.assertEqual(active[0]["progress"], 30)
        self.assertEqual(active[0]["left_round"], 12)
        self.assertEqual(active[0]["deadline_round"], 22)  # 10 + 12 动态推导
        self.assertFalse(active[0]["known"])

        self.assertEqual(active[1]["id"], 190)
        self.assertIsNone(active[1]["deadline_round"])  # >=900 表示无短限时

        # 验证双语义 left_round：189 若后续回合恒报 left_round=12（不递减）锁定 deadline=22 且有效剩余回合递减为 11；
        # 若后续改为递减（如 255 从 R10 lr=8 -> R11 lr=7），同步维持 deadline=18。
        tok_next = """
  experience_round = 11
  gold = 180
  edu_target_task = {
    task_list = {
      [1] = {left_round = 12, task_cfg_id = 189, task_progress = 30, task_status = 1},
      [2] = {task_cfg_id = 190, task_status = 1, task_progress = 2, left_round = 998},
    }
  }
"""
        esm.update_state_from_token(st, tok_next)
        act_next = st.get("active_wish_tasks") or []
        self.assertEqual(act_next[0]["deadline_round"], 22)
        self.assertEqual(act_next[0]["left_round"], 11)
        self.assertEqual(act_next[0]["raw_left_round"], 12)

        # 未知任务绝不投影进 active_gold_task（不装懂、不乱锁金币）
        self.assertIsNone(st.get("active_gold_task"))

        # clone_state_snapshot 必须深拷贝 active_wish_tasks 与 seen_char_wish_events
        esm.apply_load_story_event(st, "9104601", "古典乐心愿")
        snap = esm.clone_state_snapshot(st)
        self.assertEqual(len(snap["active_wish_tasks"]), 2)
        self.assertIn(9104601, snap["seen_char_wish_events"])
        snap["active_wish_tasks"][0]["progress"] = 999
        snap["seen_char_wish_events"].add(9109999)
        self.assertEqual(st["active_wish_tasks"][0]["progress"], 30)
        self.assertNotIn(9109999, st["seen_char_wish_events"])

    def test_unknown_task_attribution_and_completion_obs(self) -> None:
        st = esm.make_initial_state()
        st["chapter_cfg_id"] = 6
        st["main_char_id"] = 1030
        st["gold"] = 200
        st["props"][102] = 300
        st["ps"] = 80

        # 1) 首次观测：两个未知任务（251 同步金币，252 追踪 102 弹跳属性）
        tok1 = """
  experience_round = 12
  gold = 200
  property_tbl = {[1] = {key = 102, value = 300}}
  edu_target_task = {
    task_list = {
      [1] = {left_round = 10, task_cfg_id = 251, task_progress = 200, task_status = 1},
      [2] = {left_round = 10, task_cfg_id = 252, task_progress = 0, task_status = 1},
    }
  }
"""
        esm.update_state_from_token(st, tok1)
        evs1 = [e for e in st["_crowd_events"] if e.get("type") == "wish_task_obs"]
        self.assertEqual(len(evs1), 2)
        e251 = next(e for e in evs1 if e["task_cfg_id"] == 251)
        self.assertEqual(e251["obs_phase"], "progress")
        self.assertEqual(e251["inferred_kind"], "gold_hold")

        # 2) 进度变化归因：消费 50 金（251 进度同步回落 200->150），102 弹跳 +35（252 进度 0->35）
        st["_crowd_events"].clear()
        tok2 = """
  experience_round = 13
  gold = 150
  property_tbl = {[1] = {key = 102, value = 335}}
  edu_target_task = {
    task_list = {
      [1] = {left_round = 9, task_cfg_id = 251, task_progress = 150, task_status = 1},
      [2] = {left_round = 9, task_cfg_id = 252, task_progress = 35, task_status = 1},
    }
  }
"""
        esm.update_state_from_token(st, tok2)
        evs2 = [e for e in st["_crowd_events"] if e.get("type") == "wish_task_obs"]
        self.assertEqual(len(evs2), 2)
        e251_p = next(e for e in evs2 if e["task_cfg_id"] == 251)
        e252_p = next(e for e in evs2 if e["task_cfg_id"] == 252)
        self.assertEqual(e251_p["inferred_kind"], "gold_hold")
        self.assertEqual(e252_p["inferred_kind"], "stat_gain")
        self.assertEqual(e252_p["inferred_stat_id"], 102)

        # 3) status 1 -> 2 达标临界记录 + 奖励差分捕获（精力 +25，状态 +777）
        st["_crowd_events"].clear()
        tok3 = """
  experience_round = 14
  gold = 150
  ps = 105
  property_tbl = {[1] = {key = 102, value = 400}}
  states = {[1] = {round_num = 3, state_id = 777}}
  edu_target_task = {
    task_list = {
      [1] = {left_round = 8, task_cfg_id = 252, task_progress = 100, task_status = 2},
    }
  }
"""
        esm.update_state_from_token(st, tok3)
        evs3 = [e for e in st["_crowd_events"] if e.get("type") == "wish_task_obs"]
        self.assertEqual(len(evs3), 1)
        comp = evs3[0]
        self.assertEqual(comp["task_cfg_id"], 252)
        self.assertEqual(comp["obs_phase"], "completed")
        self.assertEqual(comp["progress_before"], 35)
        self.assertEqual(comp["progress_after"], 100)
        self.assertEqual(comp["reward_ps_delta"], 25)
        self.assertEqual(comp["reward_states_added"], [777])

        # 验证 crowd_dict observer 能直接无损消费 wish_task_obs
        obs = cd.CrowdDictObserver()
        out_items = obs._build_observations_from_event(comp, st)
        self.assertEqual(len(out_items), 1)
        self.assertEqual(out_items[0]["obs_kind"], "wish_task_obs")
        self.assertEqual(out_items[0]["clean_grade"], "gold")

    def test_event_branch_diff_and_gasha_max_ps_delta(self) -> None:
        st = esm.make_initial_state()
        st["chapter_cfg_id"] = 6
        st["main_char_id"] = 1030
        st["exp_round"] = 16
        st["ps"] = 70
        st["gold"] = 120
        st["props"][103] = 240

        esm.apply_load_story_event(st, "9103001", "林原树里心愿")
        esm.update_ui_state_from_line(
            st,
            "[NETWORK] request_call:    education.cs_event_branch {branch_idx = 2,branch_node_id = 1001}\n",
        )
        # 模拟事件效果结算
        st["ps"] = 90
        st["gold"] = 170
        st["props"][103] = 260
        esm.update_ui_state_from_line(st, "[EDU_MODEL]_SwitchState 离开状态:    2\n")

        eb_evs = [e for e in st["_crowd_events"] if e.get("type") == "event_branch_diff"]
        self.assertEqual(len(eb_evs), 1)
        eb = eb_evs[0]
        self.assertEqual(eb["event_id"], 9103001)
        self.assertEqual(eb["branch_idx"], 2)
        self.assertEqual(eb["ps_delta"], 20)
        self.assertEqual(eb["gold_delta"], 50)
        self.assertEqual(eb["prop_deltas"], {103: 20})
        self.assertTrue(eb["atomic_clean"])

        obs = cd.CrowdDictObserver()
        eb_obs = obs._build_observations_from_event(eb, st)
        self.assertEqual(len(eb_obs), 1)
        self.assertEqual(eb_obs[0]["obs_kind"], "event_branch_diff")
        self.assertEqual(eb_obs[0]["clean_grade"], "gold")
        self.assertEqual(eb_obs[0]["payload"].get("event_name"), "林原树里心愿")
        san_ok, san_reason = cd._sanitize_and_validate_observe_item(eb_obs[0])
        self.assertIsNotNone(san_ok, f"合法带 event_name 的观测被误拒: {san_reason}")
        self.assertEqual(san_ok["payload"].get("event_name"), "林原树里心愿")

        # 含空格的静态 _LoadStory 标题在 LiveLogMirror / run_replayer 中不截断
        import log_mirror as lm  # noqa: PLC0415
        import run_replayer as rr  # noqa: PLC0415

        sample_story_line = (
            "[01-03 01:00:00]:[INFO][EDU_MODEL]_LoadStory:    9103002    冬日 训练室的约定？    new_disable_speed_up=    false\n"
        )
        mirror = lm.LiveLogMirror("")
        mirror._feed_line(sample_story_line, record_events=False)
        self.assertEqual(mirror.state.get("cur_story"), ("9103002", "冬日 训练室的约定？"))
        rm = rr._RE_LOAD_STORY.search(sample_story_line)
        self.assertIsNotNone(rm)
        self.assertEqual((rm.group(1), rm.group(2).strip()), ("9103002", "冬日 训练室的约定？"))

        # 非法/超长/含冒号/含隐私 event_name 仅静默丢弃 event_name 字段，绝不丢掉纯数字 event_branch_diff
        for bad_title in (
            "一二三四五六七八九十一二三四五六七八九十一二三四五",  # >24 字
            "玩家甲：今天运气不错",  # 聊天冒号
            "ob_99887766",  # 隐私前缀（小写）
            "OB_123456",  # 隐私前缀（大写，与 Worker /i 对齐）
            "sk-12345678",  # API Key 前缀（与 Worker 对齐）
            "test@example.com",  # 邮箱/提及
            "13812345678",  # 手机号
            "哈哈哈哈!!!",  # 连续标点
        ):
            self.assertFalse(cd.is_safe_event_name(bad_title), f"脏标题应被拦截: {bad_title!r}")
            bad_ev = dict(eb, event_name=bad_title)
            bad_obs = obs._build_observations_from_event(bad_ev, st)
            self.assertEqual(len(bad_obs), 1)
            self.assertNotIn("event_name", bad_obs[0]["payload"])
            self.assertEqual(bad_obs[0]["payload"]["ps_delta"], 20)
            # 若直接塞进观测项 payload，白名单校验器必须拒收
            forced_item = copy.deepcopy(bad_obs[0])
            forced_item["payload"]["event_name"] = bad_title
            san_bad, bad_reason = cd._sanitize_and_validate_observe_item(forced_item)
            self.assertIsNone(san_bad)
            self.assertEqual(bad_reason, "payload_unsafe_event_name")

        # 球星卡动态事件 (100000..199999) 跳过不上报
        st["_crowd_events"].clear()
        esm.apply_load_story_event(st, "100255", "球星卡")
        esm.update_ui_state_from_line(
            st,
            "[NETWORK] request_call:    education.cs_event_branch {branch_idx = 1,branch_node_id = 1}\n",
        )
        esm.update_ui_state_from_line(st, "[EDU_MODEL]_SwitchState 离开状态:    2\n")
        self.assertEqual([e for e in st["_crowd_events"] if e.get("type") == "event_branch_diff"], [])

        # gasha_buy_diff 必须包含 max_ps_delta
        st["_crowd_events"].clear()
        st["gashapon_list"] = [{"idx": 1, "cfg_id": 30307, "price": 80, "mates": 0, "trans_id_list": [30307]}]
        st["ps_max"] = 130
        st["_ps_max_confirmed"] = True
        esm._crowd_start_gasha_buy(st, 1)
        st["ps_max"] = 115
        st["_crowd_pending_gasha_buy"]["unlocked"] = True
        esm._crowd_finalize_gasha_buy(st)
        gb_evs = [e for e in st["_crowd_events"] if e.get("type") == "gasha_buy_diff"]
        self.assertEqual(len(gb_evs), 1)
        self.assertEqual(gb_evs[0]["max_ps_delta"], -15)


class TestWishGateGoldHoldAndAccumulate(unittest.TestCase, _OverlaySandboxMixin):
    def setUp(self) -> None:
        self._setup_overlay_sandbox()

    def tearDown(self) -> None:
        self._teardown_overlay_sandbox()

    def test_blizzard_wish_gate_auto_unlock_and_festival_guard(self) -> None:
        st_low = esm.make_initial_state()
        st_low["chapter_cfg_id"] = 6
        st_low["season_enhance_total_lv"] = None
        self.assertTrue(ev_prim.is_blizzard_wish_gated(st_low))

        # 1) 观测到任意活跃 active_wish_tasks（即使未知 ID）立即解锁 210 门禁
        st_task = copy.deepcopy(st_low)
        st_task["active_wish_tasks"] = [{"id": 299, "progress": 1, "left_round": 8, "status": 1, "known": False}]
        self.assertFalse(ev_prim.is_blizzard_wish_gated(st_task))

        # 2) 触发任意 910xxxx/91xxxx 心愿剧情事件立即解锁 210 门禁
        st_ev = copy.deepcopy(st_low)
        esm.apply_load_story_event(st_ev, "9103001", "林原树里存钱大作战")
        self.assertFalse(ev_prim.is_blizzard_wish_gated(st_ev))

        # 3) 编入 910xxxx 的日向巡圣诞/新年固定日程事件（9104720 / 9104722）不误解锁
        st_fest = copy.deepcopy(st_low)
        esm.apply_load_story_event(st_fest, "9104720", "日向巡圣诞事件")
        self.assertTrue(ev_prim.is_blizzard_wish_gated(st_fest))

    def test_overlay_gold_hold_reuses_guard_without_ryuguji_refresh_collision(self) -> None:
        self._install_overlay({
            "wish_tasks": {
                "250": {
                    "char_id": 1030,
                    "name": "林原存钱大作战",
                    "kind": "gold_hold",
                    "target": 500,
                    "stat_id": 0,
                    "reward_ev": 320,
                    "reward_mode": "stat_bundle",
                    "short": "攒500金",
                }
            }
        })

        st = esm.make_initial_state()
        st["chapter_cfg_id"] = 6
        st["main_char_id"] = 1030
        st["gold"] = 300
        tok = """
  experience_round = 18
  gold = 300
  edu_target_task = {
    task_list = {
      [1] = {left_round = 10, task_cfg_id = 250, task_progress = 300, task_status = 1},
    }
  }
"""
        esm.update_state_from_token(st, tok)

        # 自动投影到 active_gold_task 且 deadline_round 动态推导为 18 + 10 = 28
        gt = st.get("active_gold_task")
        self.assertIsInstance(gt, dict)
        self.assertEqual(gt["id"], 250)
        self.assertEqual(gt["target"], 500)
        self.assertEqual(gt["deadline_round"], 28)

        # 留金底仓与留金估值自动抬升（对比无任务基准）
        st_no_task = copy.deepcopy(st)
        st_no_task["active_gold_task"] = None
        st_no_task["active_wish_tasks"] = []
        res_with, lbl_with = ev_strategy.get_weekday_gold_reserve(st)
        res_without, _ = ev_strategy.get_weekday_gold_reserve(st_no_task)
        self.assertGreater(res_with, res_without)
        self.assertIn("林原", lbl_with)

        kg_with = ev_keep_gold.calc_keep_gold_ev(400.0, st)
        kg_without = ev_keep_gold.calc_keep_gold_ev(400.0, st_no_task)
        self.assertGreater(kg_with, kg_without + 50.0)

        # 绝不误触发龙宫寺 650 档专属 R30 刷店清仓判定
        self.assertFalse(ev_prim.is_ryuguji_650_gold_task(gt))
        st_eve = copy.deepcopy(st)
        st_eve["exp_round"] = 27
        st_eve["gold"] = 700
        self.assertFalse(ev_prim.is_ryuguji_650_pre_refresh_eve(st_eve, exp_r=27))
        self.assertFalse(hb._is_weekday_shop_refresh_eve(st_eve))

    def test_accumulate_scheduler_and_action_hooks(self) -> None:
        self._install_overlay({
            "wish_tasks": {
                "260": {
                    "char_id": 1009,
                    "name": "冲弹跳",
                    "kind": "stat_gain",
                    "target": 100,
                    "stat_id": 102,
                    "reward_ev": 120,
                },
                "261": {
                    "char_id": 1009,
                    "name": "逛店3次",
                    "kind": "shop_buy",
                    "target": 3,
                    "stat_id": 0,
                    "reward_ev": 90,
                },
                "262": {
                    "char_id": 1009,
                    "name": "抽蛋2次",
                    "kind": "gasha_buy",
                    "target": 2,
                    "stat_id": 0,
                    "reward_ev": 80,
                },
            }
        })

        st = esm.make_initial_state()
        st["chapter_cfg_id"] = 6
        st["exp_round"] = 12
        # 无活跃任务严格返 0.0
        b0, t0 = ev_prim.calc_wish_accumulate_action_bonus(st, "train", stat_gains={102: 40})
        self.assertEqual(b0, 0.0)
        self.assertEqual(t0, [])

        # 注入活跃 accumulate 任务与 1 个未知任务（未知任务不加分）
        st["active_wish_tasks"] = [
            {"id": 260, "progress": 20, "left_round": 4, "status": 1},
            {"id": 261, "progress": 1, "left_round": 5, "status": 1},
            {"id": 262, "progress": 0, "left_round": 3, "status": 1},
            {"id": 9999, "progress": 1, "left_round": 5, "status": 1, "known": False},
        ]
        # 训练推进 102 属性 +40
        b_tr, tags_tr = ev_prim.calc_wish_accumulate_action_bonus(st, "train", stat_gains={102: 40})
        self.assertGreater(b_tr, 0.0)
        self.assertLessEqual(b_tr, 120.0)
        self.assertTrue(any("冲弹跳" in t for t in tags_tr))

        # 训练其他非目标属性 101 时不加分
        b_other, _ = ev_prim.calc_wish_accumulate_action_bonus(st, "train", stat_gains={101: 40})
        self.assertEqual(b_other, 0.0)

        # 验证接入 score_training_turn 生效且不超上限
        cmds = [
            {
                "idx": 1,
                "gains": {101: 30},
                "total_stat_gain": 30,
                "ps": -18,
                "fail_rate": 0,
                "sup_count": 0,
                "rainbow_count": 0,
                "mate_count": 0,
                "is_manager": False,
                "sup_cards": [],
                "mate_ids": [],
            },
            {
                "idx": 2,
                "gains": {102: 30},
                "total_stat_gain": 30,
                "ps": -18,
                "fail_rate": 0,
                "sup_count": 0,
                "rainbow_count": 0,
                "mate_count": 0,
                "is_manager": False,
                "sup_cards": [],
                "mate_ids": [],
            },
        ]
        st_plain = copy.deepcopy(st)
        st_plain["active_wish_tasks"] = []
        sc_plain = {x["idx"]: x["score"] for x in ev_training.score_training_turn(st_plain, cmds, None)}
        sc_wish = {x["idx"]: x["score"] for x in ev_training.score_training_turn(st, cmds, None)}
        self.assertEqual(sc_wish[1], sc_plain[1])
        self.assertGreater(sc_wish[2], sc_plain[2])

        # 验证接入商店与扭蛋估值生效
        shop_plain = ev_shop_core.calc_shop_stat_item_ev(31007, st_plain, None, cur_props=st_plain["props"], cnt=1)["ev"]
        shop_wish = ev_shop_core.calc_shop_stat_item_ev(31007, st, None, cur_props=st["props"], cnt=1)["ev"]
        self.assertGreater(shop_wish, shop_plain)

        gasha_plain, _, _ = ev_gacha.calc_gashapon_dynamic_ev(30001, 50, 0, st_plain, None)
        gasha_wish, _, _ = ev_gacha.calc_gashapon_dynamic_ev(30001, 50, 0, st, None)
        self.assertGreater(gasha_wish, gasha_plain)


class TestCrowdDictConsumptionAndHudDegradation(unittest.TestCase, _OverlaySandboxMixin):
    def setUp(self) -> None:
        self._setup_overlay_sandbox()

    def tearDown(self) -> None:
        self._teardown_overlay_sandbox()

    def test_events_consume_overlay_event_choices_and_graceful_unknown_wish(self) -> None:
        self._install_overlay({
            "event_choices": {
                "9103001": {
                    "name": "林原存钱开篇",
                    "branches": {
                        "1": {"ps": 0, "coins": 80, "label": "接下存钱计划"},
                        "2": {"ps": 15, "coins": 0, "label": "先休息一下"},
                    },
                }
            },
            "wish_guides": {
                "1030": {
                    "wish_name": "存钱大作战",
                    "headline": "开篇选1接任务，前四周守住目标零用钱。",
                    "short": "开篇选1·守零用钱",
                    "trigger_views": ["task_choice_view"],
                }
            },
        })

        st = esm.make_initial_state()
        st["chapter_cfg_id"] = 6
        st["main_char_id"] = 1030
        st["ps"] = 80
        st["exp_round"] = 10

        # 1) 已收录在 overlay.event_choices 的 910xxxx 事件自动算出可比分支 EV
        adv_known = ev_events.evaluate_story_event("9103001", "林原存钱开篇", st, None, {})
        self.assertFalse(adv_known["is_unknown_char_wish"])
        self.assertEqual(len(adv_known["scored_options"]), 2)

        # 2) 未收录的 910xxxx 心愿分支：不胡编 EV，优雅降级并附带 wish_guides 口诀
        adv_unk = ev_events.evaluate_story_event("9103099", "林原未知心愿", st, None, {})
        self.assertTrue(adv_unk["is_unknown_char_wish"])
        self.assertEqual(adv_unk["scored_options"], [])
        self.assertIn("未收录心愿分支", adv_unk["recommendation"])

        # HUD 剧情选项页优雅降级提示
        specs_story, trough_story = hb.build_badges_for_mode(
            "story_choice",
            st,
            hud_config={"recommendations": {"story": True}},
            last_story_adv=adv_unk,
        )
        self.assertEqual(len(specs_story), 1)
        self.assertEqual(specs_story[0]["style"], "unknown")
        self.assertEqual(specs_story[0]["left"], "未收录心愿分支")
        self.assertIn("选后自动记住", specs_story[0]["right"])
        self.assertIn("开篇选1", specs_story[0]["right"])
        self.assertIn("未收录心愿分支", trough_story)

    def test_hud_unknown_wish_task_progress_and_guide_view_badge(self) -> None:
        self._install_overlay({
            "wish_guides": {
                "1012": {
                    "wish_name": "星愿标签配方",
                    "headline": "豪门->爽文->权谋 最高档组合",
                    "short": "豪门→爽文→权谋",
                    "trigger_views": ["wish_tag_recipe_view"],
                }
            }
        })

        st = esm.make_initial_state()
        st["chapter_cfg_id"] = 6
        st["main_char_id"] = 1012
        st["active_wish_tasks"] = [
            {"id": 777, "progress": 3, "left_round": 12, "status": 1, "known": False}
        ]
        scored = [
            {"idx": 1, "name": "1号·投射", "score": 120.0, "hud_tags": [], "cmd": {"ps": -18, "fail_rate": 0, "sup_actors": []}},
        ]

        # 平日主界面客观展示未知心愿进度条（不装懂、不锁金币）
        specs_01, _ = hb.build_badges_for_mode(
            "ycjm01",
            st,
            hud_config={"recommendations": {"train": True, "shop": False}},
            last_turn_scored=scored,
        )
        wish_badges = [sp for sp in specs_01 if sp.get("wish_status")]
        self.assertEqual(len(wish_badges), 1)
        self.assertEqual(wish_badges[0]["style"], "unknown")
        self.assertIn("#777", wish_badges[0]["right"])
        self.assertIn("进度 3", wish_badges[0]["right"])
        self.assertIn("剩12回", wish_badges[0]["right"])

        # 命中 wish_guides.trigger_views 时展示纯文本攻略口诀
        st["active_ui_views"] = {"ui/wish_tag_recipe_view"}
        specs_guide, _ = hb.build_badges_for_mode(
            "ycjm01",
            st,
            hud_config={"recommendations": {"train": True, "shop": False}},
            last_turn_scored=scored,
        )
        guide_badges = [sp for sp in specs_guide if sp.get("wish_status")]
        self.assertEqual(len(guide_badges), 1)
        self.assertIn("豪门→爽文→权谋", guide_badges[0]["right"])

    def test_private_char_wishes_consumes_overlay_when_available(self) -> None:
        try:
            import char_wishes
        except ImportError:
            self.skipTest("char_wishes is private-only and absent in public export")

        self._install_overlay({
            "wish_guides": {
                "1030": {
                    "wish_name": "存钱大作战",
                    "headline": "存满500金领大奖",
                    "short": "存500金",
                    "trigger_views": ["task_choice_view"],
                }
            },
            "event_choices": {
                "9103001": {
                    "name": "林原存钱",
                    "branches": {"1": {"coins": 60, "label": "答应存钱"}},
                }
            },
        })
        spec = char_wishes.get_char_wish_spec(1030)
        self.assertIsInstance(spec, dict)
        self.assertEqual(spec["wish_name"], "存钱大作战")
        self.assertIn("存满500金", spec["guide_hint"])
        self.assertTrue(spec.get("_from_crowd_overlay"))

        ev_ov = char_wishes.get_wish_event_choice_readonly("9103001")
        self.assertIsInstance(ev_ov, dict)
        self.assertEqual(ev_ov["branches"]["1"]["coins"], 60)

    def test_p1_review_hardening_guards(self) -> None:
        # 1) 四层优先级：verified_overrides > 静态 event_choices.json > overlay.event_choices > local.json
        self._install_overlay({
            "event_choices": {
                "40": {
                    "name": "怪味面包-云端尝试",
                    "branches": {"1": {"ps": 99, "coins": 0, "label": "不应覆盖静态"}},
                },
                "9103001": {
                    "name": "林原云端共识",
                    "branches": {"1": {"ps": 0, "coins": 90, "label": "云端覆盖本地脏样本"}},
                },
            },
            "verified_overrides": {
                "event_choices": {
                    "9103001": {
                        "max_client_version": "99.9.9",
                        "name": "林原作者热修",
                        "branches": {"1": {"ps": 20, "coins": 120, "label": "热修优先"}},
                    }
                }
            },
        })
        st = esm.make_initial_state()
        st["chapter_cfg_id"] = 6
        fake_event_db = {
            "40": {"name": "怪味面包", "branches": {"1": {"ps": 10, "coins": 0, "props": {}, "max_props": {}}}},
            "9103001": {"name": "林原本地脏样本", "branches": {"1": {"ps": -30, "coins": 5, "props": {}, "max_props": {}}}},
        }
        # 静态表 #40 分支 1 严禁被 overlay 覆写
        br40 = ev_events.infer_event_branches("40", "怪味面包", fake_event_db, st)
        self.assertEqual(br40["1"]["ps"], 10)
        # 9103001 非静态，verified_overrides 胜出（120 金 + 20 体）
        br910_vo = ev_events.infer_event_branches("9103001", "林原", fake_event_db, st)
        self.assertEqual(br910_vo["1"]["coins"], 120)
        self.assertEqual(br910_vo["1"]["ps"], 20)
        # 无 verified_overrides 时，overlay.event_choices 覆盖本地 local.json 脏样本（90 金而非 5 金）
        self._install_overlay({
            "event_choices": {
                "9103001": {
                    "name": "林原云端共识",
                    "branches": {"1": {"ps": 0, "coins": 90, "label": "云端覆盖本地脏样本"}},
                }
            }
        })
        br910_ov = ev_events.infer_event_branches("9103001", "林原", fake_event_db, st)
        self.assertEqual(br910_ov["1"]["coins"], 90)

        # 2) wish_task_obs 达标瞬间若 tok_changed == False（纯任务包），不得把多回合前的常规收益算作 reward_*
        st_wt = esm.make_initial_state()
        st_wt["chapter_cfg_id"] = 6
        st_wt["ps"] = 80
        st_wt["gold"] = 100
        esm.update_state_from_token(
            st_wt,
            """
  experience_round = 10
  ps = 80
  gold = 100
  edu_target_task = {
    task_list = {
      [1] = {left_round = 5, task_cfg_id = 299, task_progress = 10, task_status = 1},
    }
  }
""",
        )
        # 模拟中间回合常规变动（无 task_list 更新）
        st_wt["ps"] = 115
        st_wt["gold"] = 280
        st_wt["_crowd_events"].clear()
        # 随后收到纯任务完成回包（本包内无资源数值变动 -> tok_changed == False）
        esm.update_state_from_token(
            st_wt,
            """
  edu_target_task = {
    task_list = {
      [1] = {left_round = 2, task_cfg_id = 299, task_progress = 50, task_status = 2},
    }
  }
""",
        )
        comp_evs = [e for e in st_wt["_crowd_events"] if e.get("type") == "wish_task_obs"]
        self.assertEqual(len(comp_evs), 1)
        self.assertEqual(comp_evs[0]["obs_phase"], "completed")
        self.assertNotIn("reward_ps_delta", comp_evs[0])
        self.assertNotIn("reward_gold_delta", comp_evs[0])

        # 3) left_round == 0 死线当回合不得被 `0 or 999` 误转为 999
        st_lr0 = esm.make_initial_state()
        st_lr0["active_wish_tasks"] = [
            {
                "id": 9201,
                "kind": "train_count",
                "target": 5,
                "progress": 4,
                "reward_ev": 120,
                "left_round": 0,
                "status": 1,
                "known": True,
            }
        ]
        acc_list = ev_prim.get_active_accumulate_wish_tasks(st_lr0)
        self.assertEqual(len(acc_list), 1)
        self.assertEqual(acc_list[0]["left_round"], 0)


if __name__ == "__main__":
    unittest.main()
