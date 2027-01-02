#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
tests/test_crowd_hooks.py — Knife 3 只读旁路、EV 兜底查表与 HUD 消费钩子单测

覆盖：
1. `ev.primitives.get_store_item_meta` 硬锁静态优先、未命中回退 overlay、异常护盾；
2. `ev.primitives.resolve_blizzard_gasha_effective_entry` & `gacha_visual_parser.get_blizzard_unknown_gacha_slots`
   静态优先、overlay 命中合并 `upgrade_tier` 且免触发 OCR、非雪原零改动；
3. `edu_state_machine` 产出全部 5 类 `_crowd_events`（环形 16 截断、纯净单步差分、各类脏步门禁、未知实体过滤 100xxx）；
4. `gacha_visual_parser.apply_visual_blizzard_unknown_gacha_to_state` 高置信无图 `gasha_ocr` 旁路与低置信拦截；
5. `hud_controller_base.HUDControllerBase.refresh_scene_overlay` 在关闭时零入队零网络、开启时静默异步消费与异常隔离。
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from unittest import mock

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR = os.path.dirname(TESTS_DIR)
SRC_DIR = os.path.join(ROOT_DIR, "src")
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

import coach_catalogs as cc  # noqa: E402
import crowd_dict as cd  # noqa: E402
import edu_state_machine as esm  # noqa: E402
import gacha_visual_parser as gvp  # noqa: E402
from ev import primitives as ev_prim  # noqa: E402
from hud_controller_base import HUDControllerBase  # noqa: E402


def _write_signed_overlay(path: str, *, store_blizzard=None, store_ch5=None, gasha=None) -> dict:
    ov = {
        "schema": 1,
        "dict_version": "test.1",
        "ingest_enabled": True,
        "min_client_version": "0.32.0",
        "published_at": "2026-12-28T00:00:00+08:00",
        "notes": "unit test overlay",
        "store_items": {
            "blizzard": dict(store_blizzard or {}),
            "ch5": dict(store_ch5 or {}),
        },
        "blizzard_gashapon": dict(gasha or {}),
    }
    ov["sha256"] = cd.compute_overlay_sha256(ov)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(ov, f, ensure_ascii=False)
    cd.reset_overlay_cache()
    cd.load_cached_overlay(path)
    return ov


class _DummyHUDController(HUDControllerBase):
    def __init__(self, hud_config: dict) -> None:
        self._init_controller_base(
            hud_config=hud_config,
            compute_view_mode_fn=lambda _st: "hidden",
        )
        self.hidden_calls = 0

    def _on_scene_hidden(self) -> None:
        self.hidden_calls += 1


class TestEvPrimitivesOverlayFallback(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="hoopcoach_hooks_ev_")
        self._orig_cache = cd.OVERLAY_CACHE_PATH
        cd.OVERLAY_CACHE_PATH = os.path.join(self._tmp.name, "overlay.json")
        cd.reset_overlay_cache()

    def tearDown(self) -> None:
        cd.OVERLAY_CACHE_PATH = self._orig_cache
        cd.reset_overlay_cache()
        self._tmp.cleanup()

    def test_store_item_meta_static_wins_and_unknown_falls_back_to_overlay(self) -> None:
        # 故意向 overlay 同时放入「已知静态商品 31000 / 1001 的篡改值」与「全新未知商品 31999 / 1999」
        _write_signed_overlay(
            cd.OVERLAY_CACHE_PATH,
            store_blizzard={
                "31000": {"name": "恶意篡改回体", "cat": "stamina", "orig_price": 10, "ps": 99},
                "31999": {
                    "name": "雪原新饮料",
                    "cat": "stat",
                    "orig_price": 60,
                    "mode": "single",
                    "stat": 101,
                    "gain": 25,
                    "ppa_bucket": 2,
                    "uses_store_ppa": True,
                },
            },
            store_ch5={
                "1001": {"name": "篡改老表", "cat": "stamina", "orig_price": 10, "ps": 99},
                "1999": {"name": "老剧本新药", "cat": "stamina", "orig_price": 45, "ps": 35},
            },
        )

        st_blz = {"chapter_cfg_id": 6}
        st_ch5 = {"chapter_cfg_id": 5}

        # 硬锁：静态表已有项绝不被 overlay 覆写
        m_31000 = ev_prim.get_store_item_meta(31000, st_blz)
        self.assertIs(m_31000, cc.BLIZZARD_STORE_ITEM_CATALOG[31000])
        self.assertNotEqual(m_31000["ps"], 99)

        m_1001 = ev_prim.get_store_item_meta(1001, st_ch5)
        self.assertIs(m_1001, cc.STORE_ITEM_CATALOG[1001])

        # 静态未命中 -> 回退公共词典 overlay
        m_31999 = ev_prim.get_store_item_meta(31999, st_blz)
        self.assertIsNotNone(m_31999)
        self.assertEqual(m_31999["gain"], 25)
        self.assertTrue(m_31999.get("_from_crowd_overlay"))

        m_1999 = ev_prim.get_store_item_meta(1999, st_ch5)
        self.assertIsNotNone(m_1999)
        self.assertEqual(m_1999["ps"], 35)
        self.assertTrue(m_1999.get("_from_crowd_overlay"))

        # 异常护盾：overlay 查询抛错时静默返回 None，绝不崩 EV
        with mock.patch.object(cd, "lookup_overlay_store_item", side_effect=RuntimeError("boom")):
            self.assertIsNone(ev_prim.get_store_item_meta(31999, st_blz))

    def test_blizzard_gasha_overlay_fallback_merges_tier_and_skips_ocr(self) -> None:
        # 挑一个真实未收录的雪原 30xxx 编号（确认静态未命中）
        unk_cid_0 = 38801
        unk_cid_1 = 38802
        self.assertIsNone(cc.resolve_blizzard_gashapon_base_and_tier(unk_cid_0)[0])
        self.assertIsNone(cc.resolve_blizzard_gashapon_base_and_tier(unk_cid_1)[0])
        # 同时向 overlay 注入静态已收录 30004 的篡改映射（静态必须胜出）
        known_cid = 30004
        known_base = cc.resolve_blizzard_gashapon_base_and_tier(known_cid)[0]
        self.assertIsNotNone(known_base)

        _write_signed_overlay(
            cd.OVERLAY_CACHE_PATH,
            gasha={
                str(known_cid): {"base_cfg_id": 82, "upgrade_tier": 2, "name": "恶意篡改"},
                str(unk_cid_0): {"base_cfg_id": 95, "upgrade_tier": 0, "name": "小游戏强化"},
                str(unk_cid_1): {"base_cfg_id": 10, "upgrade_tier": 1, "name": "投射增强"},
            },
        )

        st_blz = {
            "chapter_cfg_id": 6,
            "gashapon_list": [
                {"idx": 1, "cfg_id": known_cid, "price": 60, "mates": 0},
                {"idx": 2, "cfg_id": unk_cid_0, "price": 80, "mates": 0},
                {"idx": 3, "cfg_id": unk_cid_1, "price": 80, "mates": 0},
            ],
        }
        # 1) 静态已知 30004 绝不被篡改
        b_k, _ovr_k, unk_k = ev_prim.resolve_blizzard_gasha_effective_entry(known_cid, st_blz)
        self.assertEqual(b_k, known_base)
        self.assertFalse(unk_k)

        # 2) overlay 命中未知卡：upgrade_tier=0 与 upgrade_tier=1 正确合并
        b0, ovr0, is_unk0 = ev_prim.resolve_blizzard_gasha_effective_entry(unk_cid_0, st_blz)
        self.assertEqual(b0, 95)
        self.assertFalse(is_unk0)
        self.assertIsNone(ovr0)

        b1, ovr1, is_unk1 = ev_prim.resolve_blizzard_gasha_effective_entry(unk_cid_1, st_blz)
        self.assertEqual(b1, 10)
        self.assertFalse(is_unk1)
        self.assertIsInstance(ovr1, dict)
        self.assertEqual(ovr1["upgrade_tier"], 1)

        # 3) 视觉 OCR 待扫队列自动跳过 overlay 已覆盖的槽位（实现 0ms 免 OCR！）
        self.assertEqual(gvp.get_blizzard_unknown_gacha_slots(st_blz), [])

        # 4) 非雪原剧本 ch5 零改动
        st_ch5 = {"chapter_cfg_id": 5}
        self.assertEqual(
            ev_prim.resolve_blizzard_gasha_effective_entry(unk_cid_1, st_ch5, {"foo": 1}),
            (None, {"foo": 1}, False),
        )

        # 5) 异常护盾：lookup_overlay_blizzard_gasha 异常时安全回退未知项
        with mock.patch.object(cd, "lookup_overlay_blizzard_gasha", side_effect=RuntimeError("boom")):
            b_err, _ovr_err, is_unk_err = ev_prim.resolve_blizzard_gasha_effective_entry(unk_cid_1, st_blz)
            self.assertIsNone(b_err)
            self.assertTrue(is_unk_err)


class TestStateMachineCrowdEvents(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="hoopcoach_hooks_sm_")
        self._orig_cache = cd.OVERLAY_CACHE_PATH
        cd.OVERLAY_CACHE_PATH = os.path.join(self._tmp.name, "overlay.json")
        cd.reset_overlay_cache()
        self.cfg_on = {
            "crowd_dict_enabled": True,
            "crowd_dict_pull_enabled": False,
            "crowd_dict_install_salt": "0123456789abcdef",
        }

    def tearDown(self) -> None:
        cd.OVERLAY_CACHE_PATH = self._orig_cache
        cd.reset_overlay_cache()
        self._tmp.cleanup()

    def test_ring_buffer_cap_16_and_snapshot_isolation(self) -> None:
        st = esm.make_initial_state()
        for i in range(25):
            cd.append_crowd_event(st, {"type": "store_shelf", "item_id": 39000 + i})
        self.assertEqual(len(st["_crowd_events"]), 16)
        self.assertEqual(st["_crowd_events"][0]["item_id"], 39009)
        self.assertEqual(st["_crowd_events"][-1]["item_id"], 39024)

        snap = esm.clone_state_snapshot(st)
        self.assertEqual(len(snap["_crowd_events"]), 16)
        st["_crowd_events"].clear()
        self.assertEqual(len(snap["_crowd_events"]), 16)

    def test_store_buy_clean_diff_and_dirty_gates(self) -> None:
        st = esm.make_initial_state()
        # 初始化雪原第 10 回合，store_ppa[2]=15, eff66_s2=12 (总属性倍率 127/100，回体倍率 112/100)
        init_tok = """[EDU_MODEL] 更新育成数据 {
  chapter_cfg_id = 6,
  experience_round = 10,
  ps = 50,
  ps_max = 130,
  currency_list = { {key = 1, value = 500} },
  edu_team_info = {
    initactor = {
      cfg_id = 1001,
      property_tbl = {
        [1] = {key = 101, value = 400},
        [2] = {key = 102, value = 400},
        [3] = {key = 103, value = 400},
        [4] = {key = 104, value = 400},
        [5] = {key = 105, value = 400},
        [6] = {key = 106, value = 400},
      },
      property_max_tbl = {
        [1] = {key = 101, value = 1600},
        [2] = {key = 102, value = 1600},
        [3] = {key = 103, value = 1600},
        [4] = {key = 104, value = 1600},
        [5] = {key = 105, value = 1600},
        [6] = {key = 106, value = 1600},
      },
    },
  },
  edu_store_info = {
    edu_store_open_status = true,
    property_percent_add = { [1] = {key = 2, value = 15}, [2] = {key = 3, value = 15}, [3] = {key = 4, value = 15}, [4] = {key = 5, value = 15} },
    items_data = {
      [1] = {edu_item_id = 31980, edu_item_num = 2, edu_item_price = { {key = 1, value = 60} }, frozen = false, restock_item_effect_percent = 0},
      [2] = {edu_item_id = 31981, edu_item_num = 2, edu_item_price = { {key = 1, value = 40} }, frozen = false, restock_item_effect_percent = 0},
    },
  },
}"""
        esm.update_state_from_token(st, init_tok)
        st["store_extra_effect_pct"] = 12
        # 应已产出 store_shelf
        shelf_evs = [e for e in st["_crowd_events"] if e.get("type") == "store_shelf"]
        self.assertEqual(len(shelf_evs), 1)
        st["_crowd_events"].clear()

        # 1) 纯净单步购买未知属性饮料 31980（真基数 20 -> floor(20*127/100)=25）
        esm.update_ui_state_from_line(
            st,
            "[NETWORK]    request_call:    education.cs_buy_edu_item    {buy_num = 1,store_item_id = 31980}\n",
        )
        esm.update_state_from_token(st, "[EDU_MODEL] 更新育成数据 { currency_list = { {key = 1, value = 440} } }")
        esm.update_ui_state_from_line(st, "[EDU_MODEL]UnlockData 解锁育成数据\n")
        esm.update_state_from_token(
            st,
            """[EDU_MODEL] 更新育成数据 {
  initactor = {
    property_tbl = { [1] = {key = 101, value = 425} },
  },
}""",
        )
        buy_evs = [e for e in st["_crowd_events"] if e.get("type") == "store_buy_diff"]
        self.assertEqual(len(buy_evs), 1)
        self.assertTrue(buy_evs[0]["atomic_clean"])
        self.assertEqual(buy_evs[0]["gold_delta"], -60)

        obs = cd.CrowdDictObserver()
        self.assertEqual(obs.drain_state_events(st, hud_config=self.cfg_on), 1)
        ob = obs.peek_queue()[-1]
        self.assertEqual(ob["obs_kind"], "store_diff")
        self.assertEqual(ob["clean_grade"], "gold")
        self.assertEqual(ob["payload"]["base_lo"], 20)
        self.assertEqual(ob["payload"]["base_hi"], 20)

        # 2) 纯净单步购买未知回体药 31981（真基数 50 -> 仅吃 eff66=12% => +56）
        esm.update_ui_state_from_line(
            st,
            "[NETWORK]    request_call:    education.cs_buy_edu_item    {buy_num = 1,store_item_id = 31981}\n",
        )
        esm.update_state_from_token(st, "[EDU_MODEL] 更新育成数据 { currency_list = { {key = 1, value = 400} } }")
        esm.update_state_from_token(st, "[EDU_MODEL] 更新育成数据 {ps = 106}")
        esm.update_ui_state_from_line(st, "[EDU_MODEL]UnlockData 解锁育成数据\n")
        esm.update_state_from_token(st, "[EDU_MODEL] 更新育成数据 { normal_store_buy_cnt = 2 }")
        obs2 = cd.CrowdDictObserver()
        self.assertEqual(obs2.drain_state_events(st, hud_config=self.cfg_on), 1)
        ob2 = obs2.peek_queue()[-1]
        self.assertEqual(ob2["clean_grade"], "gold")
        self.assertEqual(ob2["payload"]["mult_num"], 112)
        self.assertEqual(ob2["payload"]["inferred_ps_lo"], 50)
        self.assertEqual(ob2["payload"]["inferred_ps_hi"], 50)

        # 3) 脏步 1：买 2 件 + add_store_item_list 买赠 -> 必标 atomic_clean=False，绝不产出 store_diff
        esm.update_ui_state_from_line(
            st,
            "[NETWORK]    request_call:    education.cs_buy_edu_item    {buy_num = 2,store_item_id = 31980}\n",
        )
        esm.update_state_from_token(
            st,
            "[EDU_MODEL] 更新育成数据 { add_store_item_list = { {edu_item_id = 31222, edu_item_num = 1, edu_item_price = {}} } }",
        )
        esm.update_ui_state_from_line(st, "[EDU_MODEL]UnlockData 解锁育成数据\n")
        esm.update_state_from_token(st, "[EDU_MODEL] 更新育成数据 { initactor = { property_tbl = { [1] = {key = 101, value = 475} } } }")
        dirty_evs = [e for e in st["_crowd_events"] if e.get("type") == "store_buy_diff"]
        self.assertEqual(len(dirty_evs), 1)
        self.assertFalse(dirty_evs[0]["atomic_clean"])
        self.assertTrue(dirty_evs[0]["triggered_gift_item"])
        self.assertIn("buy_num_2", dirty_evs[0]["dirty_reasons"])
        st["_crowd_events"].clear()

        # 4) 脏步 2：购买期间插队薪火之灯剧情事件 -> lamp_event_interleaved=True & atomic_clean=False
        esm.update_ui_state_from_line(
            st,
            "[NETWORK]    request_call:    education.cs_buy_edu_item    {buy_num = 1,store_item_id = 31980}\n",
        )
        esm.apply_load_story_event(st, "6101002", "薪火之灯50")
        esm.update_ui_state_from_line(st, "[EDU_MODEL]UnlockData 解锁育成数据\n")
        esm.update_state_from_token(st, "[EDU_MODEL] 更新育成数据 { initactor = { property_tbl = { [1] = {key = 101, value = 520} } } }")
        lamp_evs = [e for e in st["_crowd_events"] if e.get("type") == "store_buy_diff"]
        self.assertEqual(len(lamp_evs), 1)
        self.assertFalse(lamp_evs[0]["atomic_clean"])
        self.assertTrue(lamp_evs[0]["lamp_event_interleaved"])
        st["_crowd_events"].clear()

        # 5) 购买失败 dispatch result=false -> 废弃 pending，不产 store_buy_diff
        esm.update_ui_state_from_line(
            st,
            "[NETWORK]    request_call:    education.cs_buy_edu_item    {buy_num = 1,store_item_id = 31980}\n",
        )
        esm.update_ui_state_from_line(
            st,
            "[NETWORK]    dispatch:    education.cs_buy_edu_item    {code = 1001, result = false}\n",
        )
        esm.update_ui_state_from_line(st, "[EDU_MODEL]UnlockData 解锁育成数据\n")
        esm.update_state_from_token(st, "[EDU_MODEL] 更新育成数据 { normal_store_buy_cnt = 5 }")
        self.assertEqual([e for e in st["_crowd_events"] if e.get("type") == "store_buy_diff"], [])

    def test_gasha_pool_clean_buy_diff_and_unknown_entity_filters(self) -> None:
        st = esm.make_initial_state()
        tok_pool = """[EDU_MODEL] 更新育成数据 {
  chapter_cfg_id = 6,
  experience_round = 13,
  round_type = 2,
  ps = 70,
  ps_max = 130,
  currency_list = { {key = 1, value = 300} },
  supactor_dict = {
    [1] = {awake_level = 3, break_level = 4, card_id = 90001, cfg_id = 11010},
    [2] = {awake_level = 1, break_level = 0, card_id = 90002, cfg_id = 99998},
  },
  states = {
    [1] = {operating_status = 1, round_num = 3, state_id = 9903400},
    [2] = {operating_status = 1, round_num = 3, state_id = 888777},
  },
  edu_team_info = {
    initactor = {
      cfg_id = 1001,
      property_tbl = {
        [1] = {key = 101, value = 400},
        [2] = {key = 102, value = 400},
        [3] = {key = 103, value = 400},
        [4] = {key = 104, value = 400},
        [5] = {key = 105, value = 400},
        [6] = {key = 106, value = 400},
      },
      property_max_tbl = {
        [1] = {key = 101, value = 1600},
        [2] = {key = 102, value = 1600},
        [3] = {key = 103, value = 1600},
        [4] = {key = 104, value = 1600},
        [5] = {key = 105, value = 1600},
        [6] = {key = 106, value = 1600},
      },
    },
  },
  edu_team_building_data = {
    property_percent_add = { [1] = {key = 1, value = 10}, [2] = {key = 2, value = 25}, [3] = {key = 3, value = 30}, [4] = {key = 4, value = 40} },
    team_building_list = {
      [1] = {team_building_cfg_id = 38888, price = { {key = 1, value = 80} }, teammate_data_list = {}},
      [2] = {team_building_cfg_id = 30004, price = { {key = 1, value = 60} }, teammate_data_list = {}},
      [3] = {team_building_cfg_id = 30010, price = { {key = 1, value = 80} }, teammate_data_list = {}},
    },
  },
}"""
        esm.update_state_from_token(st, tok_pool)
        # 核对未知 equip=99998、未知 state=888777 与 gasha_pool 均产出
        ev_types = [e["type"] for e in st["_crowd_events"]]
        self.assertIn("gasha_pool", ev_types)
        unk_pairs = {(e["entity_kind"], e["entity_id"]) for e in st["_crowd_events"] if e["type"] == "unknown_entity"}
        self.assertIn(("equip", 99998), unk_pairs)
        self.assertIn(("state", 888777), unk_pairs)
        self.assertNotIn(("state", 9903400), unk_pairs)
        self.assertNotIn(("equip", 11010), unk_pairs)
        st["_crowd_events"].clear()

        # 未知剧情选择节点：100xxx 必须跳过，非 100xxx 必须上报
        esm.apply_load_story_event(st, "100521", "球星卡动态")
        esm.update_ui_state_from_line(st, "[SCENARIO]进入选择节点\n")
        self.assertEqual([e for e in st["_crowd_events"] if e["type"] == "unknown_entity"], [])

        esm.apply_load_story_event(st, "599999", "未知新活动分支")
        esm.update_ui_state_from_line(st, "[SCENARIO]进入选择节点\n")
        ev_unk = [e for e in st["_crowd_events"] if e["type"] == "unknown_entity"]
        self.assertEqual(len(ev_unk), 1)
        self.assertEqual(ev_unk[0]["entity_kind"], "event")
        self.assertEqual(ev_unk[0]["entity_id"], 599999)
        st["in_story_choice"] = False
        st["_crowd_events"].clear()

        # 纯净单步扭蛋购买 38888 (price=80 => bucket 2 => gasha_ppa=25%, 真基数 48 => +60)
        esm.update_ui_state_from_line(
            st,
            "[NETWORK]    request_call:    education.cs_select_team_building    {index = 1, is_choose = true}\n",
        )
        esm.update_state_from_token(st, "[EDU_MODEL] 更新育成数据 { pending_team_building_list = { {cfg_id = 38888} } }")
        esm.update_ui_state_from_line(
            st,
            "[NETWORK]    dispatch:    education.sc_team_building_effect    {is_finish = true}\n",
        )
        esm.update_ui_state_from_line(st, "[EDU_MODEL]解锁育成货币    1    220\n")
        esm.update_ui_state_from_line(st, "[EDU_MODEL]UnlockState 解锁育成状态    11\n")
        esm.update_state_from_token(
            st,
            """[EDU_MODEL] 更新育成数据 {
  experience_round = 14,
  initactor = {
    property_tbl = { [1] = {key = 103, value = 460} },
  },
}""",
        )
        g_evs = [e for e in st["_crowd_events"] if e.get("type") == "gasha_buy_diff"]
        self.assertEqual(len(g_evs), 1)
        self.assertTrue(g_evs[0]["atomic_clean"])
        obs = cd.CrowdDictObserver()
        self.assertEqual(obs.drain_state_events(st, hud_config=self.cfg_on), 1)
        ob = obs.peek_queue()[-1]
        self.assertEqual(ob["obs_kind"], "gasha_diff")
        self.assertEqual(ob["clean_grade"], "gold")
        self.assertEqual(ob["payload"]["base_lo"], 48)
        self.assertEqual(ob["payload"]["base_hi"], 48)

    def test_real_log_gates_hinata_s2_eff66_sc_event_effect_and_unconfirmed_chapter(self) -> None:
        # 1) 2★ 日向巡 (1047002 effect_type=66 source_type=3 params=3) 买 31002 (+72) 绝不触发 conflict_local=1
        st = esm.make_initial_state()
        esm.update_state_from_token(
            st,
            """[EDU_MODEL] 更新育成数据 {
  chapter_cfg_id = 6,
  experience_round = 25,
  ps = 48,
  ps_max = 130,
  currency_list = { {key = 1, value = 400} },
  edu_team_info = {
    initactor = {
      cfg_id = 1047,
      property_tbl = { [1] = {key = 101, value = 500} },
      property_max_tbl = { [1] = {key = 101, value = 1600} },
    },
  },
  edu_store_info = {
    edu_store_open_status = true,
    items_data = {
      [1] = {edu_item_id = 31002, edu_item_num = 1, edu_item_price = { {key = 1, value = 70} }, frozen = false, restock_item_effect_percent = 0},
    },
  },
}""",
        )
        ce_lines = [
            "[EDU_MODEL] 更新后的通用效果数据： {\n",
            "  [1] = {\n",
            "    effect_cfg_id = 1047002,\n",
            "    effect_type = 66,\n",
            "    params = 3,\n",
            '    show_name = "商品效果",\n',
            "    source_data = {source_id = 1047,source_type = 3},\n",
            "  },\n",
            "}\n",
        ]
        for ln in ce_lines:
            esm.update_ui_state_from_line(st, ln)
        self.assertEqual(st["store_extra_effect_pct"], 0)
        self.assertEqual(st["_crowd_store_char_eff66_pct"], 3)
        st["_crowd_events"].clear()

        esm.update_ui_state_from_line(
            st,
            "[NETWORK]    request_call:    education.cs_buy_edu_item    {buy_num = 1,store_item_id = 31002}\n",
        )
        esm.update_state_from_token(st, "[EDU_MODEL] 更新育成数据 {ps = 120}")
        esm.update_ui_state_from_line(st, "[EDU_MODEL]UnlockData 解锁育成数据\n")
        esm.update_state_from_token(st, "[EDU_MODEL] 更新育成数据 { normal_store_buy_cnt = 1 }")
        evs = [e for e in st["_crowd_events"] if e.get("type") == "store_buy_diff"]
        self.assertEqual(len(evs), 1)
        self.assertTrue(evs[0]["has_store_talent_modifier"])
        obs = cd.CrowdDictObserver()
        self.assertEqual(obs.drain_state_events(st, hud_config=self.cfg_on), 0)

        # 2) 扭蛋结算期间服务端合并下发 dispatch: education.sc_event_effect (如雪原回合结束+8全属性) -> 必标 atomic_clean=False
        st_g = esm.make_initial_state()
        esm.update_state_from_token(
            st_g,
            """[EDU_MODEL] 更新育成数据 {
  chapter_cfg_id = 6,
  experience_round = 14,
  round_type = 2,
  ps = 60,
  ps_max = 130,
  edu_team_info = { initactor = { cfg_id = 1001, property_tbl = { [1] = {key = 101, value = 500}, [2] = {key = 102, value = 500} }, property_max_tbl = { [1] = {key = 101, value = 1600}, [2] = {key = 102, value = 1600} } } },
  edu_team_building_data = {
    property_percent_add = { [1] = {key = 3, value = 15} },
    team_building_list = { [1] = {team_building_cfg_id = 30041, price = { {key = 1, value = 100} }, teammate_data_list = {}} },
  },
}""",
        )
        st_g["_crowd_events"].clear()
        esm.update_ui_state_from_line(
            st_g,
            "[NETWORK]    request_call:    education.cs_select_team_building    {index = 1, is_choose = true}\n",
        )
        esm.update_ui_state_from_line(
            st_g,
            "[NETWORK]    dispatch:    education.sc_event_effect    {event_cfg_id = 6102404}\n",
        )
        esm.update_ui_state_from_line(st_g, "[EDU_MODEL]UnlockState 解锁育成状态    11\n")
        esm.update_state_from_token(
            st_g,
            "[EDU_MODEL] 更新育成数据 { experience_round = 15, initactor = { property_tbl = { [1] = {key = 101, value = 508}, [2] = {key = 102, value = 554} } } }",
        )
        gevs = [e for e in st_g["_crowd_events"] if e.get("type") == "gasha_buy_diff"]
        self.assertEqual(len(gevs), 1)
        self.assertFalse(gevs[0]["atomic_clean"])
        self.assertIn("sc_event_effect_interleaved", gevs[0]["dirty_reasons"])

        # 3) cs_start_education 后顶层 chapter_cfg_id 未落地前，绝不把雪原 31096 错标为 ch5
        st_new = esm.make_initial_state()
        esm.update_ui_state_from_line(st_new, "[NETWORK]    request_call:    education.cs_start_education    {}\n")
        esm.update_state_from_token(
            st_new,
            "[EDU_MODEL] 更新育成数据 { edu_store_info = { items_data = { [1] = {edu_item_id = 31096, edu_item_num = 1, edu_item_price = { {key = 1, value = 70} }} } } }",
        )
        self.assertEqual(st_new["_crowd_events"], [])

        # 4) 多行 cs_buy_edu_item（store_item_id 在首行、buy_num = 2 在后续行、} 在末行）绝不可提前关闭缓冲漏读 buy_num=2
        st_ml = esm.make_initial_state()
        esm.update_state_from_token(
            st_ml,
            """[EDU_MODEL] 更新育成数据 {
  chapter_cfg_id = 6,
  experience_round = 12,
  ps = 60,
  ps_max = 130,
  currency_list = { {key = 1, value = 500} },
  edu_team_info = {
    initactor = {
      cfg_id = 1001,
      property_tbl = { [1] = {key = 101, value = 400} },
      property_max_tbl = { [1] = {key = 101, value = 1600} },
    },
  },
  edu_store_info = {
    edu_store_open_status = true,
    items_data = {
      [1] = {edu_item_id = 31980, edu_item_num = 2, edu_item_price = { {key = 1, value = 60} }, frozen = false, restock_item_effect_percent = 0},
    },
  },
}""",
        )
        st_ml["_crowd_events"].clear()
        for ln in (
            "[NETWORK]    request_call:    education.cs_buy_edu_item    { store_item_id = 31980,\n",
            "  buy_num = 2\n",
            "}\n",
        ):
            esm.update_ui_state_from_line(st_ml, ln)
        esm.update_ui_state_from_line(st_ml, "[EDU_MODEL]UnlockData 解锁育成数据\n")
        esm.update_state_from_token(
            st_ml,
            "[EDU_MODEL] 更新育成数据 { initactor = { property_tbl = { [1] = {key = 101, value = 440} } } }",
        )
        ml_evs = [e for e in st_ml["_crowd_events"] if e.get("type") == "store_buy_diff"]
        self.assertEqual(len(ml_evs), 1)
        self.assertEqual(ml_evs[0]["buy_num"], 2)
        self.assertFalse(ml_evs[0]["atomic_clean"])
        self.assertIn("buy_num_2", ml_evs[0]["dirty_reasons"])
        self.assertFalse(st_ml.get("_crowd_store_buy_req_buf_active"))


class TestGachaOcrAndHudControllerHooks(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="hoopcoach_hooks_ocr_")
        self._orig_cache = cd.OVERLAY_CACHE_PATH
        cd.OVERLAY_CACHE_PATH = os.path.join(self._tmp.name, "overlay.json")
        cd.reset_overlay_cache()
        cd.get_observer().reset()

    def tearDown(self) -> None:
        cd.get_observer().reset()
        cd.OVERLAY_CACHE_PATH = self._orig_cache
        cd.reset_overlay_cache()
        self._tmp.cleanup()

    def test_gasha_ocr_appends_high_confidence_text_only_and_skips_low_conf(self) -> None:
        st = esm.make_initial_state()
        st["chapter_cfg_id"] = 6
        st["exp_round"] = 13
        st["gashapon_list"] = [
            {"idx": 1, "cfg_id": 38811, "price": 80, "mates": 0, "trans_id_list": [38811]},
            {"idx": 2, "cfg_id": 38812, "price": 80, "mates": 0, "trans_id_list": [38812]},
        ]
        ok = gvp.apply_visual_blizzard_unknown_gacha_to_state(
            st,
            {
                1: {
                    "orig_cfg_id": 38811,
                    "base_cfg_id": 95,
                    "upgrade_tier": 0,
                    "tier_color": "purple",
                    "reason": "minigame_boost_95_96",
                    "title": "小游戏强化",
                    "confidence": 0.94,
                    "foreground_verified": True,
                    "screenshot_path": "/home/alice/frame.png",
                },
                2: {
                    "orig_cfg_id": 38812,
                    "base_cfg_id": 106,
                    "upgrade_tier": 0,
                    "tier_color": "gold",
                    "reason": "generic_rand_stat_fallback",
                    "title": "随机属性",
                    "foreground_verified": True,
                },
            },
        )
        self.assertTrue(ok)
        ocr_evs = [e for e in st["_crowd_events"] if e.get("type") == "gasha_ocr"]
        # 高置信 38811 入队，低置信兜底 38812 拦截
        self.assertEqual(len(ocr_evs), 1)
        ev = ocr_evs[0]
        self.assertEqual(ev["cfg_id"], 38811)
        self.assertEqual(ev["base_cfg_id"], 95)
        self.assertGreaterEqual(ev["confidence"], 0.85)
        self.assertNotIn("screenshot_path", ev)
        self.assertNotIn("raw_lines", ev)

    def test_hud_controller_disabled_zero_enqueue_and_enabled_flushes_async(self) -> None:
        st_off = esm.make_initial_state()
        st_off["chapter_cfg_id"] = 6
        cd.append_crowd_event(st_off, {"type": "store_shelf", "item_id": 31995, "price": 60})

        hud_off = _DummyHUDController({"crowd_dict_enabled": False})
        with mock.patch.object(cd.CrowdDictObserver, "flush_async") as m_flush:
            hud_off.refresh_scene_overlay(st_off)
            self.assertEqual(st_off["_crowd_events"], [])
            self.assertEqual(cd.get_observer().pending_count(), 0)
            m_flush.assert_not_called()

        st_on = esm.make_initial_state()
        st_on["chapter_cfg_id"] = 6
        cd.append_crowd_event(st_on, {"type": "store_shelf", "item_id": 31995, "price": 60})
        hud_on = _DummyHUDController({
            "crowd_dict_enabled": True,
            "crowd_dict_install_salt": "0123456789abcdef",
        })
        with mock.patch.object(cd.CrowdDictObserver, "flush_async") as m_flush_on:
            hud_on.refresh_scene_overlay(st_on)
            self.assertEqual(st_on["_crowd_events"], [])
            self.assertEqual(cd.get_observer().pending_count(), 1)
            m_flush_on.assert_called_once()

        # 异常护盾：即使 observer 崩了也不阻塞 HUD 渲染
        st_err = esm.make_initial_state()
        cd.append_crowd_event(st_err, {"type": "store_shelf", "item_id": 31996, "price": 60})
        with mock.patch.object(cd, "get_observer", side_effect=RuntimeError("boom")):
            hud_on.refresh_scene_overlay(st_err)
            self.assertGreaterEqual(hud_on.hidden_calls, 2)

    def test_v11_ps_max_confirmed_lifecycle_and_blizzard_system_states_filtered(self) -> None:
        st = esm.make_initial_state()
        self.assertFalse(st.get("_ps_max_confirmed", False))

        # 读到权威 ps_max = 120 时置 True，且保留真实 ps_max=120 供众包透传（EV 仍兼容 get_ps_max）
        esm.update_state_from_token(st, "[EDU_MODEL] 更新育成数据 { ps_max = 120 }")
        self.assertTrue(st["_ps_max_confirmed"])
        self.assertEqual(st["ps_max"], 120)

        # 开新局重置回 False 且 ps_max 归 130
        esm.update_ui_state_from_line(st, "request_call: education.cs_start_education {}\n")
        self.assertFalse(st["_ps_max_confirmed"])
        self.assertEqual(st["ps_max"], 130)

        # 雪原已实证常态系统态全部静音；限时态 9306700 与未验证态 99007/9903411 仍正常上报
        st["chapter_cfg_id"] = 6
        st["_crowd_chapter_confirmed"] = True
        st["_crowd_saw_top_chapter"] = True
        for sys_sid in (99011, 99012, 99013, 99014, 99015, 99016, 99020, 99021, 99022, 99033, 99034, 99036, 9903422, 9306800, 9306802, 9307101):
            esm._crowd_emit_unknown_entity(st, "state", sys_sid)
        self.assertEqual(len(st.get("_crowd_events") or []), 0)

        for keep_sid in (9306700, 99007, 9903411):
            esm._crowd_emit_unknown_entity(st, "state", keep_sid)
        emitted_ids = [ev["entity_id"] for ev in (st.get("_crowd_events") or [])]
        self.assertEqual(emitted_ids, [9306700, 99007, 9903411])


if __name__ == "__main__":
    unittest.main()
