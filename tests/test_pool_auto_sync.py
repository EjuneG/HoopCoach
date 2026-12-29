#!/usr/bin/env python3
"""
Windows / 跨平台新用户开箱自动同步角色 (★)、笔记池与自有器材池回归测试。
"""

import http.client
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(ROOT_DIR, "src")
TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
for _p in (TESTS_DIR, SRC_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import analyzer
import dashboard_server
import equipment_advisor
from helpers import isolated_dashboard_env, isolated_dashboard_server
import log_mirror
import note_advisor


SAMPLE_LOG_CONTENT = """
[12:00:01] education.cs_edu_initactor_record {initactor_cfg_id = 1007}
[12:00:05] [EDU_MODEL] {
  borrow_note_info = {
    name = "TestFriend",
    note_data = {
      entry = {
        {entry_id = 501, entry_star_id = 2, entry_type = 5, entry_value = {harmony_initactor = 1002}},
        {entry_id = 101, entry_star_id = 3, entry_type = 2, entry_value = {property_id = 101, property_value = 40}}
      },
      entry_num = 2,
      initactor_id = 1030,
      is_locked = true,
      mark_type = 0,
      note_id = 888000111,
      note_rank = 7,
      note_score = 620
    }
  },
  edu_note_list = {
    {
      note_data = {
        entry = {
          {entry_id = 501, entry_star_id = 1, entry_type = 5, entry_value = {harmony_initactor = 1002}},
          {entry_id = 102, entry_star_id = 2, entry_type = 1, entry_value = {property_id = 102, property_value = 35}}
        },
        entry_num = 2,
        initactor_id = 1012,
        is_locked = false,
        mark_type = 0,
        note_id = 777000222,
        note_rank = 6,
        note_score = 510
      }
    }
  },
  supactor_dict = {
    [1] = {awake_level = 3, break_level = 4, card_id = 50001, cfg_id = 11002, level = 50},
    [2] = {awake_level = 3, break_level = 4, card_id = 90009, cfg_id = 11004, level = 50}
  },
  trammel_dict = {}
}
"""


class TestPoolAutoSync(unittest.TestCase):
    def setUp(self):
        self.chars, self.rules, self.rel_scores, self.entries_cat = note_advisor.load_static_db()

    def _create_mock_game_docs(self, base_dir: str) -> tuple[str, str]:
        docs_dir = os.path.join(base_dir, "Documents")
        log_dir = os.path.join(docs_dir, "Logs")
        ob_dir = os.path.join(docs_dir, "ob_123456")
        os.makedirs(log_dir, exist_ok=True)
        os.makedirs(ob_dir, exist_ok=True)

        with open(os.path.join(ob_dir, "new_initactor.json"), "w", encoding="utf-8") as f:
            json.dump({"1002": True, "1046": True}, f)

        with open(os.path.join(ob_dir, "edu_recycle_note_quality_pref.json"), "w", encoding="utf-8") as f:
            json.dump([True, True, True, True, False, False, False], f)

        with open(os.path.join(ob_dir, "new_supactor.json"), "w", encoding="utf-8") as f:
            json.dump({"50001": True}, f)

        with open(os.path.join(ob_dir, "last_edu_supactor_1.json"), "w", encoding="utf-8") as f:
            json.dump(
                [
                    {"id": 50001, "source_type": 1},
                    {"id": 90009, "source_type": 2},
                ],
                f,
            )

        with open(os.path.join(log_dir, "11_27___13_00_00___log.txt"), "w", encoding="utf-8") as f:
            f.write(SAMPLE_LOG_CONTENT)

        return docs_dir, log_dir

    def test_empty_dirs_cold_start_creates_no_stale_files_and_no_private_leak(self):
        with tempfile.TemporaryDirectory() as tmp:
            note_cache = os.path.join(tmp, "note_pool.json")
            equip_cache = os.path.join(tmp, "equip_pool.json")
            no_overrides = os.path.join(tmp, "missing_overrides.json")

            with (
                patch.object(note_advisor, "NOTE_POOL_CACHE_FILE", note_cache),
                patch.object(note_advisor, "NOTE_VISUAL_CACHE_FILE", os.path.join(tmp, "missing_vis.json")),
                patch.object(note_advisor, "NOTE_OVERRIDES_FILE", no_overrides),
                patch.object(note_advisor, "resolve_game_dirs", return_value=("", "")),
                patch.object(equipment_advisor, "EQUIP_POOL_FILE", equip_cache),
                patch.object(equipment_advisor, "EQUIP_OVERRIDES_FILE", os.path.join(tmp, "missing_eq_ov.json")),
                patch.object(equipment_advisor, "resolve_game_dirs", return_value=("", "")),
            ):
                np = note_advisor.sync_note_and_actor_pool(self.chars, self.entries_cat, docs_dir="", log_dir="")
                ep = equipment_advisor.sync_equip_pool(docs_dir="", log_dir="")

            self.assertEqual(np["owned_actors"], [])
            self.assertEqual(np["own_notes"], {})
            self.assertEqual(np["borrowed_notes"], {})
            self.assertEqual(ep["owned_cards"], {})
            self.assertFalse(os.path.exists(note_cache))
            self.assertFalse(os.path.exists(equip_cache))

    def test_windows_new_user_auto_sync_actors_notes_and_equips(self):
        with tempfile.TemporaryDirectory() as tmp:
            docs_dir, log_dir = self._create_mock_game_docs(tmp)
            note_cache = os.path.join(tmp, "note_pool.json")
            equip_cache = os.path.join(tmp, "equip_pool.json")
            no_overrides = os.path.join(tmp, "missing_overrides.json")

            with (
                patch.object(note_advisor, "BASE_DIR", tmp),
                patch.object(note_advisor, "NOTE_POOL_CACHE_FILE", note_cache),
                patch.object(note_advisor, "NOTE_VISUAL_CACHE_FILE", os.path.join(tmp, "missing_vis.json")),
                patch.object(note_advisor, "NOTE_OVERRIDES_FILE", no_overrides),
                patch.object(equipment_advisor, "BASE_DIR", tmp),
                patch.object(equipment_advisor, "EQUIP_POOL_FILE", equip_cache),
                patch.object(equipment_advisor, "EQUIP_OVERRIDES_FILE", os.path.join(tmp, "missing_eq_ov.json")),
            ):
                np = note_advisor.sync_note_and_actor_pool(
                    self.chars,
                    self.entries_cat,
                    docs_dir=docs_dir,
                    log_dir=log_dir,
                )
                ep = equipment_advisor.sync_equip_pool(docs_dir=docs_dir, log_dir=log_dir)

            # 1002 & 1046 来自 new_initactor.json，1007 来自选人记录，1012 来自自备笔记
            # 1030 仅在好友借用笔记里出现，不能误判为已拥有
            self.assertEqual(set(np["owned_actors"]), {1002, 1007, 1012, 1046})
            self.assertNotIn(1030, np["owned_actors"])
            self.assertIn("777000222", np["own_notes"])
            self.assertIn("888000111", np["borrowed_notes"])
            self.assertNotIn("900000000001033", np["borrowed_notes"])
            self.assertEqual(np["min_kept_rank"], 5)
            self.assertTrue(os.path.isfile(note_cache))

            # 50001 为自有高级智能篮球 (11002)，90009 为好友借用支援口哨 (11004)
            self.assertIn("11002", ep["owned_cards"])
            self.assertNotIn("11004", ep["owned_cards"])
            self.assertIn("11004", ep["borrowed_cards"])
            self.assertTrue(os.path.isfile(equip_cache))

    def test_dynamic_resolve_after_initial_empty_dirs(self):
        with tempfile.TemporaryDirectory() as tmp:
            docs_dir, log_dir = self._create_mock_game_docs(tmp)
            note_cache = os.path.join(tmp, "note_pool.json")
            no_overrides = os.path.join(tmp, "missing_overrides.json")

            with (
                patch.object(note_advisor, "BASE_DIR", tmp),
                patch.object(note_advisor, "DOCS_DIR", ""),
                patch.object(note_advisor, "LOG_DIR", ""),
                patch.object(note_advisor, "_INITIAL_DOCS_DIR", ""),
                patch.object(note_advisor, "_INITIAL_LOG_DIR", ""),
                patch.object(note_advisor, "NOTE_POOL_CACHE_FILE", note_cache),
                patch.object(note_advisor, "NOTE_VISUAL_CACHE_FILE", os.path.join(tmp, "missing_vis.json")),
                patch.object(note_advisor, "NOTE_OVERRIDES_FILE", no_overrides),
                patch.object(note_advisor, "resolve_game_dirs", return_value=(docs_dir, log_dir)),
            ):
                np = note_advisor.sync_note_and_actor_pool(self.chars, self.entries_cat)

            self.assertIn(1002, np["owned_actors"])
            self.assertIn(1046, np["owned_actors"])

    def test_dashboard_engine_sync_local_pools_populates_box_stars(self):
        with tempfile.TemporaryDirectory() as tmp:
            docs_dir, log_dir = self._create_mock_game_docs(tmp)
            with isolated_dashboard_env(prefix="lqsncoach_pool_sync_", docs_dir=docs_dir, logs_dir=log_dir):
                eng = dashboard_server.DashboardEngine()
                # 同步前为干净空池
                box_before = eng.get_box()
                self.assertFalse(any(c["owned"] for c in box_before["characters"]))

                # 执行自动同步后，立即可见 ★ 已拥有角色、笔记与器材
                info = eng.sync_local_pools(docs_dir=docs_dir, log_dir=log_dir)
                self.assertTrue(info["ok"])
                self.assertEqual(info["owned_actors"], 4)
                self.assertEqual(info["owned_equips"], 1)

                box_after = eng.get_box()
                owned_ids = {c["id"] for c in box_after["characters"] if c["owned"]}
                self.assertEqual(owned_ids, {1002, 1007, 1012, 1046})
                self.assertEqual(len(box_after["own_notes"]), 1)
                self.assertEqual(len(box_after["borrowed_notes"]), 1)
                self.assertEqual(len(box_after["owned_equips"]), 1)

    def test_optional_local_note_overrides_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            docs_dir, log_dir = self._create_mock_game_docs(tmp)
            note_cache = os.path.join(tmp, "note_pool.json")
            overrides_file = os.path.join(tmp, "note_overrides.json")
            with open(overrides_file, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "archived_own_note_ids": ["777000222"],
                        "manual_borrow_overrides": {
                            "9990001": {
                                "note_id": 9990001,
                                "actor_id": 1033,
                                "actor_name": "卧云",
                                "rank": 6,
                                "score": 480,
                                "entry_num": 10,
                                "friend": "CustomFriend",
                                "last_seen": "manual",
                            }
                        },
                    },
                    f,
                )

            with (
                patch.object(note_advisor, "NOTE_POOL_CACHE_FILE", note_cache),
                patch.object(note_advisor, "NOTE_VISUAL_CACHE_FILE", os.path.join(tmp, "missing_vis.json")),
                patch.object(note_advisor, "NOTE_OVERRIDES_FILE", overrides_file),
            ):
                np = note_advisor.sync_note_and_actor_pool(
                    self.chars,
                    self.entries_cat,
                    docs_dir=docs_dir,
                    log_dir=log_dir,
                )

            self.assertNotIn("777000222", np["own_notes"])
            self.assertIn("9990001", np["borrowed_notes"])

    def test_analyzer_rejects_invalid_log_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing_dir = os.path.join(tmp, "nonexistent_logs")
            with (
                patch.object(analyzer, "LOG_DIR", ""),
                patch.object(analyzer, "_INITIAL_LOG_DIR", ""),
                patch.object(analyzer, "resolve_game_dirs", return_value=("", "")),
            ):
                with self.assertRaises(FileNotFoundError):
                    analyzer.extract_all_runs(log_dir=missing_dir)
                with self.assertRaises(FileNotFoundError):
                    analyzer.extract_all_runs()

    def test_analyzer_prevents_wiping_archive_on_empty_rebuild(self):
        with tempfile.TemporaryDirectory() as tmp:
            empty_log_dir = os.path.join(tmp, "Logs")
            runs_dir = os.path.join(tmp, "runs")
            arch_dir = os.path.join(runs_dir, "archive")
            manifest_path = os.path.join(runs_dir, "archive_manifest.json")
            out_path = os.path.join(runs_dir, "detailed_runs.json")
            os.makedirs(empty_log_dir, exist_ok=True)
            os.makedirs(arch_dir, exist_ok=True)

            existing_runs = [{"run_id": "old_run_1", "final_rank": 9888, "seq_no": 1}]
            with open(out_path, "w", encoding="utf-8") as f:
                json.dump(existing_runs, f)
            with open(manifest_path, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "schema_version": 3,
                        "log_meta": {},
                        "runs_order": ["old_run_1"],
                        "runs_meta": [{"run_id": "old_run_1", "log": "old.txt", "end_log": "old.txt"}],
                    },
                    f,
                )

            with (
                patch.object(analyzer, "RUNS_DIR", runs_dir),
                patch.object(analyzer, "ARCHIVE_DIR", arch_dir),
                patch.object(analyzer, "MANIFEST_PATH", manifest_path),
                patch.object(analyzer, "OUT_PATH", out_path),
            ):
                with self.assertRaises(RuntimeError):
                    analyzer.extract_all_runs(force_rebuild=False, log_dir=empty_log_dir)

            with open(out_path, "r", encoding="utf-8") as f:
                preserved = json.load(f)
            self.assertEqual(preserved, existing_runs)

    def test_analyzer_explicit_log_dir_overrides_empty_module_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_dir = os.path.join(tmp, "Logs")
            runs_dir = os.path.join(tmp, "runs")
            arch_dir = os.path.join(runs_dir, "archive")
            manifest_path = os.path.join(runs_dir, "archive_manifest.json")
            out_path = os.path.join(runs_dir, "detailed_runs.json")
            os.makedirs(log_dir, exist_ok=True)

            with (
                patch.object(analyzer, "LOG_DIR", ""),
                patch.object(analyzer, "_INITIAL_LOG_DIR", ""),
                patch.object(analyzer, "RUNS_DIR", runs_dir),
                patch.object(analyzer, "ARCHIVE_DIR", arch_dir),
                patch.object(analyzer, "MANIFEST_PATH", manifest_path),
                patch.object(analyzer, "OUT_PATH", out_path),
            ):
                runs = analyzer.extract_all_runs(force_rebuild=False, log_dir=log_dir)
            self.assertEqual(runs, [])
            with open(manifest_path, "r", encoding="utf-8") as f:
                manifest = json.load(f)
            self.assertEqual(manifest["schema_version"], analyzer.MANIFEST_SCHEMA_VERSION)

    def test_log_ground_truth_evicts_stale_visual_friend_note(self):
        """同一好友已有日志实锤的新助战时，必须压制并淘汰其旧视觉缓存助战，绝不新旧并存。"""
        with tempfile.TemporaryDirectory() as tmp:
            docs_dir, log_dir = self._create_mock_game_docs(tmp)
            note_cache = os.path.join(tmp, "note_pool.json")
            vis_cache = os.path.join(tmp, "note_visual_cache.json")
            overrides_file = os.path.join(tmp, "note_overrides.json")

            # TestFriend 在 SAMPLE_LOG_CONTENT 中已于 11_27 日志借出真崎(1030, 620分)；
            # 视觉缓存仍留着 11_07 的旧清水(1023, 511分) 与另一好友 OtherFriend 的旧卡
            with open(vis_cache, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "updated_at": "visual_11_07_19_24",
                        "own_notes": {
                            "own_1023_267": {
                                "actor_id": 1023,
                                "actor_name": "清水",
                                "rank": 5,
                                "score": 267,
                                "last_seen": "visual_11_07_19_24",
                            }
                        },
                        "borrowed_notes": {
                            "TestFriend_1023_511": {
                                "actor_id": 1023,
                                "actor_name": "清水",
                                "rank": 7,
                                "score": 511,
                                "friend": "TestFriend",
                                "last_seen": "visual_11_07_19_24",
                            },
                            "OtherFriend_1023_471": {
                                "actor_id": 1023,
                                "actor_name": "清水",
                                "rank": 6,
                                "score": 471,
                                "friend": "OtherFriend",
                                "last_seen": "visual_11_06_00_10",
                            },
                        },
                    },
                    f,
                    ensure_ascii=False,
                )

            with (
                patch.object(note_advisor, "NOTE_POOL_CACHE_FILE", note_cache),
                patch.object(note_advisor, "NOTE_VISUAL_CACHE_FILE", vis_cache),
                patch.object(note_advisor, "NOTE_OVERRIDES_FILE", overrides_file),
            ):
                np = note_advisor.sync_note_and_actor_pool(
                    self.chars,
                    self.entries_cat,
                    force_rescan=True,
                    docs_dir=docs_dir,
                    log_dir=log_dir,
                )

            bor = np["borrowed_notes"]
            self.assertIn("888000111", bor)
            self.assertNotIn("v_borrow_TestFriend_1023_511", bor)
            self.assertIn("v_borrow_OtherFriend_1023_471", bor)
            tf_notes = [v for v in bor.values() if v.get("friend") == "TestFriend"]
            self.assertEqual(len(tf_notes), 1)
            self.assertEqual(tf_notes[0]["actor_id"], 1030)

    def test_archive_and_unarchive_note_persists_across_rescan(self):
        """归档日志/视觉笔记后强制重扫不复活；撤销归档后立即可恢复。"""
        with tempfile.TemporaryDirectory() as tmp:
            docs_dir, log_dir = self._create_mock_game_docs(tmp)
            note_cache = os.path.join(tmp, "note_pool.json")
            vis_cache = os.path.join(tmp, "note_visual_cache.json")
            overrides_file = os.path.join(tmp, "note_overrides.json")

            with open(vis_cache, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "updated_at": "visual_11_07_19_24",
                        "own_notes": {},
                        "borrowed_notes": {
                            "OtherFriend_1023_471": {
                                "actor_id": 1023,
                                "actor_name": "清水",
                                "rank": 6,
                                "score": 471,
                                "friend": "OtherFriend",
                                "last_seen": "visual_11_06_00_10",
                            }
                        },
                    },
                    f,
                    ensure_ascii=False,
                )

            with (
                patch.object(note_advisor, "NOTE_POOL_CACHE_FILE", note_cache),
                patch.object(note_advisor, "NOTE_VISUAL_CACHE_FILE", vis_cache),
                patch.object(note_advisor, "NOTE_OVERRIDES_FILE", overrides_file),
            ):
                note_advisor.sync_note_and_actor_pool(
                    self.chars,
                    self.entries_cat,
                    force_rescan=True,
                    docs_dir=docs_dir,
                    log_dir=log_dir,
                )
                r1 = note_advisor.archive_note("v_borrow_OtherFriend_1023_471", bucket="borrow")
                self.assertTrue(r1["ok"])
                r2 = note_advisor.archive_note("777000222", bucket="own")
                self.assertTrue(r2["ok"])

                # 强制重扫后两者均不得借尸还魂
                np_after = note_advisor.sync_note_and_actor_pool(
                    self.chars,
                    self.entries_cat,
                    force_rescan=True,
                    docs_dir=docs_dir,
                    log_dir=log_dir,
                )
                self.assertNotIn("v_borrow_OtherFriend_1023_471", np_after["borrowed_notes"])
                self.assertNotIn("777000222", np_after["own_notes"])

                # 撤销归档后恢复可见
                u1 = note_advisor.unarchive_note(
                    "v_borrow_OtherFriend_1023_471",
                    chars=self.chars,
                    entries_catalog=self.entries_cat,
                    docs_dir=docs_dir,
                    log_dir=log_dir,
                )
                self.assertTrue(u1["ok"])
                with open(note_cache, "r", encoding="utf-8") as f:
                    restored = json.load(f)
                self.assertIn("v_borrow_OtherFriend_1023_471", restored["borrowed_notes"])

    def test_classify_note_origin_and_dashboard_box_serialization(self):
        self.assertEqual(note_advisor.classify_note_origin("888000111", "11_29___03_03_42___log.txt"), ("log", "11-29"))
        self.assertEqual(note_advisor.classify_note_origin("v_borrow_Epi_1023_511", "visual_11_07_19_24"), ("visual", "11-07"))
        self.assertEqual(note_advisor.classify_note_origin("900000000001033", "manual_confirmed"), ("manual", ""))

    def test_p0_cross_pc_missing_new_supactor_exact_borrow_and_own_classification(self):
        """还原反馈用户原场景：跨电脑缺失 new_supactor.json + 自有满破口哨 + 自有伊澄11号 + 借用起跳之星。"""
        log_text = """
[03:03:40] [EDU_MODEL] supactor_borrow_info = {...}
[03:03:41] [EDU_MODEL] supactor_dict = {...}
[03:03:42] [EDU_MODEL] 更新育成数据 {
  supactor_card_ids = {
    [1] = 100001,
    [2] = 100002,
    [3] = 100003,
    [4] = 100004 },
  supactor_borrow_info = {
    abbr_info = { avatar = {}, nick_name = "天堂山" },
    eid = 930014,
    is_friend = false,
    source_type = 2,
    supactor_data = {awake_level = 3,break_level = 4,card_id = 724028416671220,cfg_id = 32003,level = 50,used_status = 0}
  },
  supactor_dict = {
    [100001] = {awake_level = 3,break_level = 4,card_id = 100001,cfg_id = 11010,level = 50,used_status = 1},
    [100002] = {awake_level = 2,break_level = 4,card_id = 100002,cfg_id = 35002,level = 50,used_status = 1},
    [100003] = {awake_level = 1,break_level = 4,card_id = 100003,cfg_id = 11002,level = 50,used_status = 1},
    [100004] = {awake_level = 1,break_level = 4,card_id = 100004,cfg_id = 15004,level = 50,used_status = 1},
    [724028416671220] = {awake_level = 3,break_level = 4,card_id = 724028416671220,cfg_id = 32003,level = 50,used_status = 0}
  },
  trammel_dict = {}
}
"""
        with tempfile.TemporaryDirectory() as tmp:
            docs_dir = os.path.join(tmp, "Documents")
            log_dir = os.path.join(docs_dir, "Logs")
            os.makedirs(log_dir, exist_ok=True)
            # 刻意不建 ob_*/new_supactor.json，模拟换电脑/重装
            with open(os.path.join(log_dir, "11_29___03_03_42___log.txt"), "w", encoding="utf-8") as f:
                f.write(log_text)
            equip_cache = os.path.join(tmp, "equip_pool.json")
            equip_ov = os.path.join(tmp, "equip_overrides.json")

            with (
                patch.object(equipment_advisor, "EQUIP_POOL_FILE", equip_cache),
                patch.object(equipment_advisor, "EQUIP_OVERRIDES_FILE", equip_ov),
            ):
                ep = equipment_advisor.sync_equip_pool(docs_dir=docs_dir, log_dir=log_dir)
                self.assertEqual(ep["schema_version"], equipment_advisor.EQUIP_POOL_SCHEMA_VERSION)
                self.assertIn("11010", ep["owned_cards"])
                self.assertIn("35002", ep["owned_cards"])
                self.assertIn("11002", ep["owned_cards"])
                self.assertIn("15004", ep["owned_cards"])
                # 起跳之星(32003) 必须被准确识别为借卡，严禁误入自有池
                self.assertNotIn("32003", ep["owned_cards"])
                self.assertIn("32003", ep["borrowed_cards"])
                self.assertEqual(ep["borrowed_cards"]["32003"].get("borrow_friend"), "天堂山")

                # 进一步验证配装推荐：自有满破3★薪火之灯标自有，不把伊澄 11 号标借卡，也不把起跳之星标自有
                rec = equipment_advisor.recommend_equipments_for_character(1002, force_reload=True)
                loadout = rec["owned_loadout"]
                by_id = {int(x["equip"]["id"]): x for x in loadout}
                self.assertIn(11010, by_id)
                self.assertFalse(by_id[11010].get("is_borrow", True))
                if 35002 in by_id:
                    self.assertFalse(by_id[35002].get("is_borrow", True))
                if 32003 in by_id:
                    self.assertTrue(by_id[32003].get("is_borrow", False))

    def test_p0_all_five_owned_run_with_empty_borrow_data(self):
        """5 张全自有未借卡局（supactor_borrow_info.supactor_data = {}）全部归入 owned_cards。"""
        log_text = """
[02:07:31] [EDU_MODEL] 更新育成数据 {
  supactor_borrow_info = {
    abbr_info = {
      avatar = {}
    },
    supactor_data = {}
  },
  supactor_dict = {
    [20001] = {awake_level = 3,break_level = 4,card_id = 20001,cfg_id = 11004,level = 50},
    [20002] = {awake_level = 1,break_level = 4,card_id = 20002,cfg_id = 11002,level = 50},
    [20003] = {awake_level = 0,break_level = 4,card_id = 20003,cfg_id = 32003,level = 50},
    [20004] = {awake_level = 0,break_level = 4,card_id = 20004,cfg_id = 35002,level = 50},
    [20005] = {awake_level = 0,break_level = 4,card_id = 20005,cfg_id = 15004,level = 50}
  },
  trammel_dict = {}
}
"""
        with tempfile.TemporaryDirectory() as tmp:
            docs_dir = os.path.join(tmp, "Documents")
            log_dir = os.path.join(docs_dir, "Logs")
            os.makedirs(log_dir, exist_ok=True)
            with open(os.path.join(log_dir, "11_28___02_07_31___log.txt"), "w", encoding="utf-8") as f:
                f.write(log_text)
            equip_cache = os.path.join(tmp, "equip_pool.json")
            equip_ov = os.path.join(tmp, "equip_overrides.json")

            with (
                patch.object(equipment_advisor, "EQUIP_POOL_FILE", equip_cache),
                patch.object(equipment_advisor, "EQUIP_OVERRIDES_FILE", equip_ov),
            ):
                ep = equipment_advisor.sync_equip_pool(docs_dir=docs_dir, log_dir=log_dir)

            self.assertEqual(set(ep["owned_cards"].keys()), {"11004", "11002", "32003", "35002", "15004"})
            self.assertEqual(ep["borrowed_cards"], {})

    def test_p0_stale_polluted_cache_auto_heals_on_schema_upgrade(self):
        """无 schema_version 的旧毒缓存（把借卡误写入 owned_cards）启动同步后自动洗白。"""
        log_text = """
[03:03:42] [EDU_MODEL] 更新育成数据 {
  supactor_borrow_info = {
    abbr_info = { nick_name = "助战大佬" },
    source_type = 2,
    supactor_data = {awake_level = 3,break_level = 4,card_id = 888001,cfg_id = 32003,level = 50}
  },
  supactor_dict = {
    [777001] = {awake_level = 1,break_level = 4,card_id = 777001,cfg_id = 11002,level = 50},
    [888001] = {awake_level = 3,break_level = 4,card_id = 888001,cfg_id = 32003,level = 50}
  },
  trammel_dict = {}
}
"""
        with tempfile.TemporaryDirectory() as tmp:
            docs_dir = os.path.join(tmp, "Documents")
            log_dir = os.path.join(docs_dir, "Logs")
            os.makedirs(log_dir, exist_ok=True)
            lp = os.path.join(log_dir, "11_29___03_03_42___log.txt")
            with open(lp, "w", encoding="utf-8") as f:
                f.write(log_text)
            st = os.stat(lp)

            equip_cache = os.path.join(tmp, "equip_pool.json")
            equip_ov = os.path.join(tmp, "equip_overrides.json")
            # 模拟旧版无 schema_version 的污染缓存：32003 被错误地放进了 owned_cards，且日志已被标为 scanned
            with open(equip_cache, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "owned_cards": {
                            "32003": {"card_id": 888001, "cfg_id": 32003, "name": "起跳之星", "level": 50, "break_level": 4, "awake_level": 3},
                            "11002": {"card_id": 777001, "cfg_id": 11002, "name": "高级智能篮球", "level": 50, "break_level": 4, "awake_level": 1},
                        },
                        "borrowed_cards": {},
                        "scanned_logs": {
                            "11_29___03_03_42___log.txt": {"mtime": round(st.st_mtime, 6), "size": int(st.st_size)}
                        },
                    },
                    f,
                    ensure_ascii=False,
                )

            with (
                patch.object(equipment_advisor, "EQUIP_POOL_FILE", equip_cache),
                patch.object(equipment_advisor, "EQUIP_OVERRIDES_FILE", equip_ov),
            ):
                # 不传 force_rescan，依然必须自动触发洗白重建
                ep = equipment_advisor.sync_equip_pool(docs_dir=docs_dir, log_dir=log_dir, force_rescan=False)

            self.assertEqual(ep["schema_version"], equipment_advisor.EQUIP_POOL_SCHEMA_VERSION)
            self.assertIn("11002", ep["owned_cards"])
            self.assertNotIn("32003", ep["owned_cards"])
            self.assertIn("32003", ep["borrowed_cards"])

    def test_p0_upgrade_break_rpc_and_empty_log_budget(self):
        """升级/突破 RPC 实时认自有并抬升等级/突破；大量空大厅日志不挤占有效日志预算。"""
        edu_log = """
[13:50:00] [EDU_MODEL] 更新育成数据 {
  supactor_dict = {
    [353492988859679] = {awake_level = 0,break_level = 0,card_id = 353492988859679,cfg_id = 15004,level = 10}
  },
  trammel_dict = {}
}
[13:54:33] request_call:    card.cs_supactor_upgrade    {card_id = 353492988859679,target_level = 20}
[13:54:33] dispatch:    card.cs_supactor_upgrade    { code = 0, level = 20, result = true }
[13:54:40] request_call:    card.cs_supactor_break_upgrade    { card_id = 353492988859679, consume_list = {...} }
[13:54:40] dispatch:    card.cs_supactor_break_upgrade    { break_level = 2, code = 0, result = true }
[13:55:00] dispatch:    card.sc_add_supactor    { card_id = 999888 }
"""
        with tempfile.TemporaryDirectory() as tmp:
            docs_dir = os.path.join(tmp, "Documents")
            log_dir = os.path.join(docs_dir, "Logs")
            os.makedirs(log_dir, exist_ok=True)
            edu_path = os.path.join(log_dir, "11_28___13_54_33___log.txt")
            with open(edu_path, "w", encoding="utf-8") as f:
                f.write(edu_log)
            base_ts = time.time() - 500
            os.utime(edu_path, (base_ts, base_ts))

            # 写入 5 份更新的纯大厅空日志，测试 max_logs=1 时仍能穿透空日志找到有效育成日志
            for idx in range(5):
                ep_empty = os.path.join(log_dir, f"11_29___10_0{idx}_00___log.txt")
                with open(ep_empty, "w", encoding="utf-8") as f:
                    f.write("[10:00:00] heartbeat ok\n")
                ts = base_ts + (idx + 1) * 10
                os.utime(ep_empty, (ts, ts))

            equip_cache = os.path.join(tmp, "equip_pool.json")
            equip_ov = os.path.join(tmp, "equip_overrides.json")
            with (
                patch.object(equipment_advisor, "EQUIP_POOL_FILE", equip_cache),
                patch.object(equipment_advisor, "EQUIP_OVERRIDES_FILE", equip_ov),
            ):
                ep = equipment_advisor.sync_equip_pool(docs_dir=docs_dir, log_dir=log_dir, max_logs=1)

            self.assertIn("15004", ep["owned_cards"])
            self.assertEqual(ep["owned_cards"]["15004"]["level"], 20)
            self.assertEqual(ep["owned_cards"]["15004"]["break_level"], 2)
            self.assertEqual(ep["freshness"]["state"], "dirty")
            self.assertTrue(any(ev["event"] == "card.sc_add_supactor" for ev in ep["dirty_events"]))

    def test_p0_equip_overrides_freshness_mirror_and_http_api(self):
        """手动补录/排除/恢复 + 三态新鲜度 + log_mirror 实时脏标 + /api/equips/override 接口回归。"""
        with tempfile.TemporaryDirectory() as tmp:
            docs_dir, log_dir = self._create_mock_game_docs(tmp)
            # 追加一条笔记合成脏标日志，检验 note_advisor 脏标与 log_mirror 实时监听
            dirty_log = os.path.join(log_dir, "11_29___18_00_00___log.txt")
            with open(dirty_log, "w", encoding="utf-8") as f:
                f.write("[18:00:01] request_call:    note.cs_compound_note    {}\n")
                f.write("[18:00:02] dispatch:    card.sc_add_supactor    {}\n")
            newer_ts = time.time() + 10.0
            os.utime(dirty_log, (newer_ts, newer_ts))

            # 验证 LiveLogMirror 实时捕获库存脏标，并通过上下文管理器确保任何异常前均释放文件句柄
            with log_mirror.LiveLogMirror(log_dir) as mirror:
                self.assertTrue(mirror.attach_latest())
                self.assertEqual(os.path.basename(mirror.log_path or ""), "11_29___18_00_00___log.txt")
                self.assertIn("note.cs_compound_note", mirror.inventory_dirty_flags)
                self.assertIn("card.sc_add_supactor", mirror.inventory_dirty_flags)

            with isolated_dashboard_server(
                prefix="lqsncoach_pool_http_",
                docs_dir=docs_dir,
                log_dir=log_dir,
                server_class=dashboard_server.ThreadingHTTPServer,
            ) as srv:
                eng = srv.engine
                note_cache = srv.env.note_pool_path
                equip_cache = srv.env.equip_pool_path
                port = srv.port
                eng.set_game_dirs(docs_dir, log_dir)
                eng.sync_local_pools(docs_dir=docs_dir, log_dir=log_dir)

                # 1. 脏标三态：刚捕获 note.cs_compound_note & card.sc_add_supactor -> dirty
                st_dirty = eng._compute_sync_status(log_dir=log_dir)
                self.assertEqual(st_dirty["freshness"]["state"], "dirty")
                self.assertTrue(len(st_dirty["freshness"]["dirty_reasons"]) >= 1)

                # 2. 模拟已完成完整盘点且晚于全部脏标 -> verified
                future_ts = time.time() + 3600
                for fp in (note_cache, equip_cache):
                    with open(fp, "r", encoding="utf-8") as f:
                        d = json.load(f)
                    d["last_authoritative_sweep_mtime"] = future_ts
                    with open(fp, "w", encoding="utf-8") as f:
                        json.dump(d, f, ensure_ascii=False)
                st_verified = eng._compute_sync_status(log_dir=log_dir)
                self.assertEqual(st_verified["freshness"]["state"], "verified")

                # 3. 模拟无盘点且无脏标 -> log_only
                for fp in (note_cache, equip_cache):
                    with open(fp, "r", encoding="utf-8") as f:
                        d = json.load(f)
                    d["last_authoritative_sweep_mtime"] = 0.0
                    d["dirty_events"] = []
                    with open(fp, "w", encoding="utf-8") as f:
                        json.dump(d, f, ensure_ascii=False)
                st_log_only = eng._compute_sync_status(log_dir=log_dir)
                self.assertEqual(st_log_only["freshness"]["state"], "log_only")

                # 4. 启动本地 HTTP 句柄验证 POST /api/equips/override & /api/equips/reset-override
                def _post(path: str, payload: dict):
                    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                    body = json.dumps(payload).encode("utf-8")
                    conn.request("POST", path, body=body, headers={"Content-Type": "application/json"})
                    resp = conn.getresponse()
                    data = json.loads(resp.read().decode("utf-8"))
                    conn.close()
                    return resp.status, data

                # 手动补录未上场 SSR 35002 (伊澄11号球衣)
                code, r1 = _post("/api/equips/override", {"cfg_id": 35002, "owned": True, "level": 50, "break_level": 4, "awake_level": 2})
                self.assertEqual(code, 200)
                self.assertTrue(r1["ok"])
                box1 = eng.get_box()
                owned_map1 = {e["cfg_id"]: e for e in box1["owned_equips"]}
                self.assertIn(35002, owned_map1)
                self.assertTrue(owned_map1[35002]["manual_override"])
                self.assertEqual(owned_map1[35002]["awake_level"], 2)
                self.assertTrue(len(box1["all_ssr_equips"]) > 10)

                # 手动把日志识别出的 11002 标为未拥有
                code, r2 = _post("/api/equips/override", {"cfg_id": 11002, "owned": False})
                self.assertEqual(code, 200)
                self.assertTrue(r2["ok"])
                box2 = eng.get_box()
                self.assertNotIn(11002, {e["cfg_id"] for e in box2["owned_equips"]})
                self.assertIn(11002, {e["cfg_id"] for e in box2["excluded_equips"]})

                # 恢复自动识别：11002 立刻恢复自有，35002 清除补录
                code, r3 = _post("/api/equips/reset-override", {"cfg_id": 11002})
                self.assertEqual(code, 200)
                self.assertTrue(r3["ok"])
                code, r4 = _post("/api/equips/reset-override", {"cfg_id": 35002})
                self.assertEqual(code, 200)
                box3 = eng.get_box()
                self.assertIn(11002, {e["cfg_id"] for e in box3["owned_equips"]})
                self.assertNotIn(35002, {e["cfg_id"] for e in box3["owned_equips"]})

    def test_log_mirror_equal_mtime_tiebreak_and_context_manager_cleanup(self):
        """同 mtime 时按日志文件名确定性选最新，且异常退出 with 时必定释放底层句柄（防 Windows WinError 32）。"""
        with tempfile.TemporaryDirectory() as tmp:
            old_log = os.path.join(tmp, "11_27___13_00_00___log.txt")
            new_log = os.path.join(tmp, "11_29___18_00_00___log.txt")
            with open(old_log, "w", encoding="utf-8") as f:
                f.write("[13:00:00] heartbeat\n")
            with open(new_log, "w", encoding="utf-8") as f:
                f.write("[18:00:01] request_call:    note.cs_compound_note    {}\n")
            # 显式将两份日志设为完全一致的 mtime，模拟 Windows 粗粒度时钟同刻写入
            same_ts = time.time() - 60.0
            os.utime(old_log, (same_ts, same_ts))
            os.utime(new_log, (same_ts, same_ts))

            holder = None
            with self.assertRaises(RuntimeError):
                with log_mirror.LiveLogMirror(tmp) as mirror:
                    holder = mirror
                    self.assertTrue(mirror.attach_latest())
                    self.assertEqual(os.path.basename(mirror.log_path or ""), "11_29___18_00_00___log.txt")
                    self.assertIn("note.cs_compound_note", mirror.inventory_dirty_flags)
                    self.assertIsNotNone(mirror.fp)
                    raise RuntimeError("simulated test assertion failure")
            self.assertIsNotNone(holder)
            self.assertIsNone(holder.fp)

    def test_sync_pools_skip_disk_write_when_unchanged(self):
        """内容无变化时 sync_note_and_actor_pool / sync_equip_pool 不应无意义重写磁盘刷新 mtime。"""
        with tempfile.TemporaryDirectory() as tmp:
            docs_dir, log_dir = self._create_mock_game_docs(tmp)
            note_cache = os.path.join(tmp, "note_pool.json")
            vis_cache = os.path.join(tmp, "note_visual_cache.json")
            note_overrides = os.path.join(tmp, "note_overrides.json")
            equip_cache = os.path.join(tmp, "equip_pool.json")
            equip_overrides = os.path.join(tmp, "equip_overrides.json")

            with (
                patch.object(note_advisor, "NOTE_POOL_CACHE_FILE", note_cache),
                patch.object(note_advisor, "NOTE_VISUAL_CACHE_FILE", vis_cache),
                patch.object(note_advisor, "NOTE_OVERRIDES_FILE", note_overrides),
                patch.object(equipment_advisor, "EQUIP_POOL_FILE", equip_cache),
                patch.object(equipment_advisor, "EQUIP_OVERRIDES_FILE", equip_overrides),
            ):
                note_advisor.sync_note_and_actor_pool(
                    self.chars, self.entries_cat, force_rescan=False, docs_dir=docs_dir, log_dir=log_dir
                )
                equipment_advisor.sync_equip_pool(docs_dir=docs_dir, log_dir=log_dir, force_rescan=False)
                self.assertTrue(os.path.isfile(note_cache))
                self.assertTrue(os.path.isfile(equip_cache))

                past_ts = time.time() - 30.0
                os.utime(note_cache, (past_ts, past_ts))
                os.utime(equip_cache, (past_ts, past_ts))
                mt_note_before = os.path.getmtime(note_cache)
                mt_equip_before = os.path.getmtime(equip_cache)

                # 无任何源数据变动时二次同步，不得刷高 mtime
                note_advisor.sync_note_and_actor_pool(
                    self.chars, self.entries_cat, force_rescan=False, docs_dir=docs_dir, log_dir=log_dir
                )
                equipment_advisor.sync_equip_pool(docs_dir=docs_dir, log_dir=log_dir, force_rescan=False)
                self.assertEqual(os.path.getmtime(note_cache), mt_note_before)
                self.assertEqual(os.path.getmtime(equip_cache), mt_equip_before)

                # 显式 force_rescan=True 时照常落盘更新
                note_advisor.sync_note_and_actor_pool(
                    self.chars, self.entries_cat, force_rescan=True, docs_dir=docs_dir, log_dir=log_dir
                )
                equipment_advisor.sync_equip_pool(docs_dir=docs_dir, log_dir=log_dir, force_rescan=True)
                self.assertGreater(os.path.getmtime(note_cache), mt_note_before)
                self.assertGreater(os.path.getmtime(equip_cache), mt_equip_before)

    def test_linux_hud_pool_mtime_updated_after_sync_no_self_trigger(self):
        """防自激写盘回归守卫：备战选人监控 note_pool.json 必须在 sync 之后更新 note_pool_mtime。"""
        hud_path = os.path.join(ROOT_DIR, "src", "linux_diegetic_hud.py")
        with open(hud_path, "r", encoding="utf-8") as f:
            src = f.read()
        marker = "if cur_mtime > note_pool_mtime + 0.05:"
        idx = src.find(marker)
        self.assertNotEqual(idx, -1)
        block = src[idx : idx + 360]
        sync_pos = block.find("sync_note_and_actor_pool(")
        assign_pos = block.find("note_pool_mtime =")
        self.assertNotEqual(sync_pos, -1)
        self.assertNotEqual(assign_pos, -1)
        self.assertGreater(assign_pos, sync_pos, "note_pool_mtime 必须在 sync_note_and_actor_pool 之后更新")

    def test_frontend_auto_sync_guards_stale_battle_event_and_box_collapse(self):
        """前端自动同步不得在 box 视图清空 plannerData 导致横幅塌缩，也不得拿陈旧战报事件冒充池变动。"""
        main_js = os.path.join(ROOT_DIR, "dashboard", "js", "main.js")
        with open(main_js, "r", encoding="utf-8") as f:
            src = f.read()
        fn_start = src.find("async function handleAutoSyncMeta")
        fn_end = src.find("Object.assign(hooks,", fn_start)
        self.assertNotEqual(fn_start, -1)
        self.assertNotEqual(fn_end, -1)
        fn_body = src[fn_start:fn_end]
        self.assertIn('if (state.view !== "box") {\n        state.plannerData = null;\n      }', fn_body)
        self.assertNotIn('if (state.view === "box") {\n        ensurePlannerReady(true);', fn_body)
        self.assertIn("_resolveAutoSyncTip(", fn_body)
        self.assertIn("computeBoxPoolFingerprint(", fn_body)

        # 提取 _sameSyncEvent 与 _resolveAutoSyncTip 直接在 Node 环境下验证陈旧战报事件过滤
        import shutil
        import subprocess

        if shutil.which("node"):
            helper_start = src.find("function _sameSyncEvent")
            helper_end = src.find("async function handleAutoSyncMeta")
            helper_src = src[helper_start:helper_end]
            probe = helper_src + """
const staleBattleEv = { kind: "battle", label: "已自动同步最新战报", ts: "22:37:19", new_runs: 0, new_battles: 0 };
const prev = { runs_rev: 1, battles_rev: 1, pools_rev: 1, last_event: staleBattleEv };
const next = { runs_rev: 1, battles_rev: 1, pools_rev: 1, last_event: staleBattleEv };
const tip1 = _resolveAutoSyncTip(prev, next, {
  runsRevChanged: false, battlesRevChanged: false, poolsRevChanged: false,
  runsChanged: false, battlesChanged: false, poolsChanged: true, boxPoolChanged: true
});
if (tip1 !== "✓ 已自动同步最新笔记/仓库") throw new Error("stale battle leaked: " + tip1);

const tip2 = _resolveAutoSyncTip(prev, next, {
  runsRevChanged: false, battlesRevChanged: false, poolsRevChanged: false,
  runsChanged: false, battlesChanged: false, poolsChanged: true, boxPoolChanged: false
});
if (tip2 !== "✓ 已自动同步最新球员库") throw new Error("unexpected roster tip: " + tip2);

const freshBattleEv = { kind: "battle", label: "自动同步 +1 场战报", ts: "22:55:00", new_runs: 0, new_battles: 1 };
const tip3 = _resolveAutoSyncTip(prev, { ...next, battles_rev: 2, last_event: freshBattleEv }, {
  runsRevChanged: false, battlesRevChanged: true, poolsRevChanged: false,
  runsChanged: false, battlesChanged: true, poolsChanged: false, boxPoolChanged: false
});
if (tip3 !== "✓ 自动同步 +1 场战报") throw new Error("fresh battle event ignored: " + tip3);
console.log("NODE_SYNC_TIP_OK");
"""
            proc = subprocess.run(["node", "-e", probe], capture_output=True, text=True, check=False)
            self.assertEqual(proc.returncode, 0, msg=proc.stderr or proc.stdout)
            self.assertIn("NODE_SYNC_TIP_OK", proc.stdout)

    def test_note_advisor_incremental_mtime_cache_and_visual_merge_preserves_gt(self):
        """验证 sync_note_and_actor_pool() 按 mtime/size 增量跳过未变日志，且视觉合并绝不删除日志真值。"""
        import builtins
        from unittest.mock import patch
        import note_advisor as na

        chars, _, _, entries_catalog = na.load_static_db()
        log1_txt = (
            "education.cs_edu_initactor_record {initactor_cfg_id = 1002}\n"
            "borrow_note_info = {\n"
            '  name = "TestFriendX",\n'
            "  note_data = {entry = {}, entry_num = 10, initactor_id = 1033, is_locked = true, mark_type = 1, note_id = 777001, note_rank = 6, note_score = 479}\n"
            "}\n"
            "edu_note_list = {\n"
            "  note_data = {entry = {}, entry_num = 10, initactor_id = 1002, is_locked = false, mark_type = 1, note_id = 888001, note_rank = 6, note_score = 450}\n"
            "}\n"
        )
        log2_txt = (
            "edu_note_list = {\n"
            "  note_data = {entry = {}, entry_num = 10, initactor_id = 1007, is_locked = false, mark_type = 1, note_id = 888002, note_rank = 6, note_score = 460}\n"
            "}\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            log_dir = os.path.join(tmp, "Logs")
            docs_dir = os.path.join(tmp, "Docs")
            os.makedirs(log_dir, exist_ok=True)
            os.makedirs(docs_dir, exist_ok=True)
            pool_file = os.path.join(tmp, "note_pool.json")
            vcache_file = os.path.join(tmp, "note_visual_cache.json")
            lp1 = os.path.join(log_dir, "log_1.txt")
            lp2 = os.path.join(log_dir, "log_2.txt")
            with open(lp1, "w", encoding="utf-8") as f:
                f.write(log1_txt)
            with open(lp2, "w", encoding="utf-8") as f:
                f.write(log2_txt)
            os.utime(lp1, (1000.0, 1000.0))
            os.utime(lp2, (1010.0, 1010.0))

            # 视觉缓存有同好友 TestFriendX 但不同分数的 OCR 条目，绝不能把日志真值 777001 pop 删掉
            with open(vcache_file, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "own_notes": {},
                        "borrowed_notes": {
                            "TestFriendX_1007_516": {
                                "note_id": "v_borrow_TestFriendX_1007_516",
                                "actor_id": 1007,
                                "actor_name": "闪堂",
                                "score": 516,
                                "friend": "TestFriendX",
                                "source": "ocr",
                            }
                        },
                    },
                    f,
                    ensure_ascii=False,
                )

            with (
                patch.object(na, "BASE_DIR", tmp),
                patch.object(na, "LOG_DIR", log_dir),
                patch.object(na, "DOCS_DIR", docs_dir),
                patch.object(na, "NOTE_POOL_CACHE_FILE", pool_file),
                patch.object(na, "NOTE_VISUAL_CACHE_FILE", vcache_file),
            ):
                opened_logs_first = []
                real_open = builtins.open

                def spy_open(file, *args, **kwargs):
                    if isinstance(file, str) and file.startswith(log_dir) and file.endswith(".txt"):
                        opened_logs_first.append(os.path.basename(file))
                    return real_open(file, *args, **kwargs)

                with patch("builtins.open", side_effect=spy_open):
                    res1 = na.sync_note_and_actor_pool(chars, entries_catalog)
                self.assertEqual(set(opened_logs_first), {"log_1.txt", "log_2.txt"})
                self.assertIn("777001", res1["borrowed_notes"])
                self.assertIn("888001", res1["own_notes"])
                self.assertIn("888002", res1["own_notes"])

                # 第二次同步：日志未变，0 次读取任何 .txt 日志
                opened_logs_second = []

                def spy_open_2(file, *args, **kwargs):
                    if isinstance(file, str) and file.startswith(log_dir) and file.endswith(".txt"):
                        opened_logs_second.append(os.path.basename(file))
                    return real_open(file, *args, **kwargs)

                with patch("builtins.open", side_effect=spy_open_2):
                    res2 = na.sync_note_and_actor_pool(chars, entries_catalog)
                self.assertEqual(opened_logs_second, [])
                self.assertIn("777001", res2["borrowed_notes"])

                # 仅修改 log_2.txt：只重新读取 log_2.txt，不重读 log_1.txt
                with open(lp2, "a", encoding="utf-8") as f:
                    f.write(
                        "\nedu_note_list = {note_data = {entry = {}, entry_num = 10, initactor_id = 1003, is_locked = false, mark_type = 1, note_id = 888003, note_rank = 6, note_score = 480}}\n"
                    )
                os.utime(lp2, (2000.0, 2000.0))
                opened_logs_third = []

                def spy_open_3(file, *args, **kwargs):
                    if isinstance(file, str) and file.startswith(log_dir) and file.endswith(".txt"):
                        opened_logs_third.append(os.path.basename(file))
                    return real_open(file, *args, **kwargs)

                with patch("builtins.open", side_effect=spy_open_3):
                    res3 = na.sync_note_and_actor_pool(chars, entries_catalog)
                self.assertEqual(opened_logs_third, ["log_2.txt"])
                self.assertIn("888003", res3["own_notes"])

                # 验证只有 source == "ocr" 且 confirm_override=True 时才更新移除同好友旧 OCR 记录
                borrowed_mix = {
                    "777001": {"note_id": 777001, "actor_id": 1033, "score": 479, "friend": "TestFriendX"},
                    "v_ocr_old": {"note_id": "v_ocr_old", "actor_id": 1007, "score": 490, "friend": "TestFriendX", "source": "ocr"},
                }
                with open(vcache_file, "w", encoding="utf-8") as f:
                    json.dump(
                        {
                            "own_notes": {},
                            "borrowed_notes": {
                                "new_ocr": {
                                    "note_id": "v_borrow_TestFriendX_1012_530",
                                    "actor_id": 1012,
                                    "score": 530,
                                    "friend": "TestFriendX",
                                    "source": "ocr",
                                    "confirm_override": True,
                                }
                            },
                        },
                        f,
                        ensure_ascii=False,
                    )
                na._apply_visual_cache_to_pool({}, borrowed_mix, chars)
                self.assertIn("777001", borrowed_mix)
                self.assertNotIn("v_ocr_old", borrowed_mix)
                self.assertIn("v_borrow_TestFriendX_1012_530", borrowed_mix)

    def test_legacy_601_backfill_persists_checked_logs_no_repeat_rescan(self):
        """存在无法在现有日志回填的旧版 #601 笔记时，后续同步不得重复扫描已检查过的历史日志。"""
        import builtins
        import note_advisor as na

        with tempfile.TemporaryDirectory() as tmp:
            docs_dir = os.path.join(tmp, "Documents")
            log_dir = os.path.join(docs_dir, "Logs")
            os.makedirs(log_dir, exist_ok=True)
            cache_file = os.path.join(tmp, "note_pool.json")
            vcache_file = os.path.join(tmp, "note_visual_cache.json")
            ov_file = os.path.join(tmp, "note_overrides.json")

            for i in range(3):
                with open(os.path.join(log_dir, f"hist_{i}.txt"), "w", encoding="utf-8") as f:
                    f.write("[12-24 10:00:00] normal log line without skill_group\n" * 50)

            seed_pool = {
                "owned_actors": [1013],
                "own_notes": {
                    "999001": {
                        "note_id": 999001,
                        "actor_id": 1013,
                        "actor_name": "百目鬼",
                        "rank": 7,
                        "score": 587,
                        "last_seen": "11_27___01_00_00___log.txt",
                        "precision_layer": "log_gt",
                        "special_entries": [{"entry_id": 601, "name": "技能", "star": 3, "type": 6}],
                    }
                },
                "borrowed_notes": {},
                "min_kept_rank": 5,
                "archived_ids": [],
                "scanned_logs": {},
                "dirty_events": [],
            }
            with open(cache_file, "w", encoding="utf-8") as f:
                json.dump(seed_pool, f, ensure_ascii=False)

            with (
                patch.object(na, "NOTE_POOL_CACHE_FILE", cache_file),
                patch.object(na, "NOTE_VISUAL_CACHE_FILE", vcache_file),
                patch.object(na, "NOTE_OVERRIDES_FILE", ov_file),
            ):
                # 首次同步建立 scanned_logs 与 legacy_601_checked_logs
                res1 = na.sync_note_and_actor_pool(self.chars, self.entries_cat, docs_dir=docs_dir, log_dir=log_dir)
                self.assertIn("legacy_601_checked_logs", res1)
                self.assertEqual(len(res1["legacy_601_checked_logs"]), 3)

                # 二次同步：不得再打开任何历史日志
                opened_second: list[str] = []
                real_open = builtins.open

                def spy_open(file, *args, **kwargs):
                    if isinstance(file, str) and file.startswith(log_dir) and file.endswith(".txt"):
                        opened_second.append(os.path.basename(file))
                    return real_open(file, *args, **kwargs)

                with patch("builtins.open", side_effect=spy_open):
                    na.sync_note_and_actor_pool(self.chars, self.entries_cat, docs_dir=docs_dir, log_dir=log_dir)
                self.assertEqual(opened_second, [], f"已检历史日志不应被旧版 #601 反复重扫: {opened_second}")

    def test_active_log_tail_append_without_note_data_skips_full_rescan(self):
        """活跃大日志仅末尾追加非笔记行与选人请求时，单次打开尾部快检即同步角色并跳过前缀全扫。"""
        import note_advisor as na

        with tempfile.TemporaryDirectory() as tmp:
            docs_dir = os.path.join(tmp, "Documents")
            log_dir = os.path.join(docs_dir, "Logs")
            os.makedirs(log_dir, exist_ok=True)
            cache_file = os.path.join(tmp, "note_pool.json")
            vcache_file = os.path.join(tmp, "note_visual_cache.json")
            ov_file = os.path.join(tmp, "note_overrides.json")

            active_lp = os.path.join(log_dir, "12_25___15_35_14___log.txt")
            with open(active_lp, "w", encoding="utf-8") as f:
                f.write("[12-25 15:35:14] request_call: education.cs_edu_initactor_record {initactor_cfg_id = 1013}\n")
                f.write(("[12-25 15:36:00] heartbeat padding line 0123456789abcdef\n") * 2000)

            with (
                patch.object(na, "NOTE_POOL_CACHE_FILE", cache_file),
                patch.object(na, "NOTE_VISUAL_CACHE_FILE", vcache_file),
                patch.object(na, "NOTE_OVERRIDES_FILE", ov_file),
            ):
                p1 = na.sync_note_and_actor_pool(self.chars, self.entries_cat, docs_dir=docs_dir, log_dir=log_dir)
                self.assertIn(1013, p1["owned_actors"])

                # 追加一次新的选人记录（无 note_data / borrow_note_info / 脏标）
                with open(active_lp, "a", encoding="utf-8") as f:
                    f.write("[12-25 16:44:38] request_call: education.cs_edu_initactor_record {initactor_cfg_id = 1046}\n")
                p2 = na.sync_note_and_actor_pool(self.chars, self.entries_cat, docs_dir=docs_dir, log_dir=log_dir)
                self.assertIn(1013, p2["owned_actors"])
                self.assertIn(1046, p2["owned_actors"])


if __name__ == "__main__":
    unittest.main()
