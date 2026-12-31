#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
P1-B 笔记全三池无感跟拍核心入口单测：四大铁律与三层真值融合（端到端）。
细分专项已拆至：
- `tests/_visual_test_helpers.py`（公共合成画图与轻量替身）
- `tests/test_local_ocr.py`（本地 OCR 与持久 WinRT/LRU 加固）
- `tests/test_note_card_parser.py`（四视图解析、4 线宽屏、贴纸与雪原框色）
- `tests/test_note_scan_session.py`（会话流、防抖、滚动追踪与单一真值水印）
- `tests/test_note_auto_capture.py`（7 阶彩自动入库、传承弹窗、详情秒点与去重）
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(ROOT_DIR, "src")
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

import local_ocr  # noqa: E402
import note_advisor as na  # noqa: E402
import note_visual_scanner as nvs  # noqa: E402
from _visual_test_helpers import (  # noqa: E402
    build_synthetic_bag_frame,
    build_synthetic_formation_frame,
)


class TestFourIronLawsAndThreeLayerMerge(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.matcher = nvs.get_default_avatar_matcher()
        cls.matcher.ensure_loaded()
        cls.chars, cls.rules, cls.rel_scores, cls.entries_cat = na.load_static_db()

    def test_iron_law_1_overlap_continuity_guard_blocks_sweep_on_scroll_gap(self):
        with tempfile.TemporaryDirectory() as tmp:
            pool_file = os.path.join(tmp, "note_pool.json")
            init_pool = {
                "own_notes": {
                    "700001": {"note_id": 700001, "actor_id": 1015, "actor_name": "绿川", "rank": 6, "score": 480, "last_seen": "11_28___01_00_00___log.txt"},
                    "700002": {"note_id": 700002, "actor_id": 1016, "actor_name": "雨森", "rank": 6, "score": 490, "last_seen": "11_28___01_00_00___log.txt"},
                },
                "borrowed_notes": {},
                "dirty_events": [{"event": "note.sc_note_decompose_info", "label": "分解笔记", "mtime": 1000.0, "log": "a.txt"}],
            }
            with open(pool_file, "w", encoding="utf-8") as f:
                json.dump(init_pool, f, ensure_ascii=False)

            f1 = build_synthetic_bag_frame([
                {"actor_id": 1002, "score": 600, "rank": 7},
                {"actor_id": 1007, "score": 560, "rank": 7},
            ])
            f2_gap = build_synthetic_bag_frame([
                {"actor_id": 1021, "score": 380, "rank": 6},
                {"actor_id": 1012, "score": 305, "rank": 5},
            ])
            sess_gap = nvs.NoteVisualScanSession(avatar_matcher=self.matcher)
            sess_gap.feed_image(f1, view_type="train_note_main_view_v2")
            r2 = sess_gap.feed_image(f2_gap, view_type="train_note_main_view_v2")
            self.assertTrue(r2["continuity_broken"])
            self.assertIn("断层", r2["continuity_warning"])
            self.assertFalse(sess_gap.is_bucket_authoritative("own"))

            m_gap = sess_gap.commit_to_pool(pool_file=pool_file)
            self.assertTrue(m_gap["ok"])
            self.assertFalse(m_gap["buckets"]["own"]["authoritative_sweep"])
            self.assertEqual(m_gap["buckets"]["own"]["removed"], [])
            with open(pool_file, encoding="utf-8") as f:
                d_gap = json.load(f)
            self.assertIn("700001", d_gap["own_notes"])
            self.assertIn("700002", d_gap["own_notes"])

            f1_ok = build_synthetic_bag_frame([
                {"actor_id": 1002, "score": 600, "rank": 7},
                {"actor_id": 1007, "score": 560, "rank": 7},
                {"actor_id": 1015, "score": 480, "rank": 6},
            ])
            f2_ok = build_synthetic_bag_frame([
                {"actor_id": 1015, "score": 480, "rank": 6},
                {"actor_id": 1021, "score": 380, "rank": 6},
                {"actor_id": 1012, "score": 305, "rank": 5},
            ])
            sess_ok = nvs.NoteVisualScanSession(avatar_matcher=self.matcher)
            sess_ok.feed_image(f1_ok, view_type="train_note_main_view_v2")
            r2_ok = sess_ok.feed_image(f2_ok, view_type="train_note_main_view_v2")
            self.assertFalse(r2_ok["continuity_broken"])
            self.assertTrue(sess_ok.is_bucket_authoritative("own"))

            m_ok = sess_ok.commit_to_pool(pool_file=pool_file)
            self.assertTrue(m_ok["buckets"]["own"]["authoritative_sweep"])
            self.assertIn("700002", m_ok["buckets"]["own"]["removed"])
            with open(pool_file, encoding="utf-8") as f:
                d_ok = json.load(f)
            self.assertIn("700001", d_ok["own_notes"])
            self.assertNotIn("700002", d_ok["own_notes"])
            self.assertEqual(d_ok["freshness"]["state"], "verified")

    def test_iron_law_2_main_actor_exemption_in_formation_select(self):
        with tempfile.TemporaryDirectory() as tmp:
            pool_file = os.path.join(tmp, "note_pool.json")
            init_pool = {
                "own_notes": {
                    "710001": {"note_id": 710001, "actor_id": 1007, "actor_name": "闪堂", "rank": 7, "score": 588, "last_seen": "11_28___01_00_00___log.txt"},
                    "710002": {"note_id": 710002, "actor_id": 1016, "actor_name": "雨森", "rank": 6, "score": 460, "last_seen": "11_28___01_00_00___log.txt"},
                },
                "borrowed_notes": {},
            }
            with open(pool_file, "w", encoding="utf-8") as f:
                json.dump(init_pool, f, ensure_ascii=False)

            f_own = build_synthetic_formation_frame("own", [
                {"actor_id": 1002, "score": 560, "rank": 7},
                {"actor_id": 1010, "score": 310, "rank": 5},
            ])
            sess = nvs.NoteVisualScanSession(avatar_matcher=self.matcher, cur_main_actor_id=1007)
            sess.feed_image(f_own, view_type="formation_train_note_select_view", at_list_bottom=True)
            self.assertTrue(sess.is_bucket_authoritative("own"))
            res = sess.commit_to_pool(pool_file=pool_file)

            own_res = res["buckets"]["own"]
            self.assertIn("710001", own_res["exempted"])
            self.assertIn("710002", own_res["removed"])
            with open(pool_file, encoding="utf-8") as f:
                after = json.load(f)
            self.assertIn("710001", after["own_notes"])
            self.assertNotIn("710002", after["own_notes"])

    def test_iron_law_3_and_4_dual_bucket_gray_card_swap_and_2day_soft_archive(self):
        with tempfile.TemporaryDirectory() as tmp:
            pool_file = os.path.join(tmp, "note_pool.json")
            init_pool = {
                "own_notes": {},
                "borrowed_notes": {
                    "b_friend_only": {"note_id": "b_friend_only", "actor_id": 1003, "actor_name": "近江", "rank": 7, "score": 550, "friend": "失踪好友", "borrow_sources": ["friend"], "source": "visual_front"},
                    "b_guild_only": {"note_id": "b_guild_only", "actor_id": 1004, "actor_name": "和泉", "rank": 7, "score": 560, "friend": "协会纯佬", "borrow_sources": ["guild"], "source": "visual_front"},
                    "b_dual": {"note_id": "b_dual", "actor_id": 1007, "actor_name": "闪堂", "rank": 7, "score": 610, "friend": "双栖大佬", "borrow_sources": ["friend", "guild"], "source": "visual_front"},
                    "b_swap": {"note_id": "b_swap", "actor_id": 1010, "actor_name": "早濑", "rank": 6, "score": 490, "friend": "换卡好友", "borrow_sources": ["friend"], "source": "visual_front"},
                    "b_gray": {
                        "note_id": "b_gray", "actor_id": 1021, "actor_name": "千圣", "rank": 7, "score": 605,
                        "friend": "灰卡好友", "borrow_sources": ["friend"], "source": "visual_front",
                        "missed_sweep_days": ["2026-11-28"],
                        "missed_sweep_days_by_bucket": {"friend": ["2026-11-28"]},
                    },
                },
            }
            with open(pool_file, "w", encoding="utf-8") as f:
                json.dump(init_pool, f, ensure_ascii=False)

            r_day1_a = na.merge_visual_note_scan(
                [
                    {"actor_id": 1030, "score": 630, "friend": "换卡好友", "borrow_sources": ["friend"]},
                    {"actor_id": 1021, "score": 605, "friend": "灰卡好友", "borrow_sources": ["friend"], "borrowed_today": True},
                ],
                bucket="friend", authoritative_sweep=True, sweep_date="2026-11-29", pool_file=pool_file,
            )
            self.assertTrue(r_day1_a["ok"])
            self.assertIn("b_swap", r_day1_a["removed"])
            self.assertIn("b_friend_only", r_day1_a["soft_archived"])
            self.assertEqual(r_day1_a["grace_marked"], [])

            p2 = na.load_note_pool(pool_file)
            self.assertNotIn("b_swap", p2["borrowed_notes"])
            self.assertTrue(any(n["friend"] == "换卡好友" and n["actor_id"] == 1030 for n in p2["borrowed_notes"].values()))
            self.assertEqual(p2["borrowed_notes"]["b_gray"]["missed_sweep_days"], [])
            self.assertTrue(p2["borrowed_notes"]["b_gray"]["borrowed_today"])
            self.assertNotIn("b_friend_only", p2["borrowed_notes"])
            self.assertIn("b_friend_only", p2["soft_archived_borrowed"])
            self.assertIn("b_dual", p2["borrowed_notes"])
            self.assertEqual(p2["borrowed_notes"]["b_dual"]["borrow_sources"], ["guild"])
            self.assertIn("b_guild_only", p2["borrowed_notes"])

            summary = na.get_note_pool_bucket_summary(p2)
            self.assertEqual((summary["friend_count"], summary["guild_count"], summary["soft_archived_count"]), (2, 2, 2))
            self.assertIn("b_swap", p2["soft_archived_borrowed"])
            self.assertEqual(summary["freshness"]["buckets"]["friend"]["state"], "verified")
            self.assertEqual(summary["freshness"]["buckets"]["guild"]["state"], "log_only")

    def test_three_layer_precision_protection_and_inplace_promotion_no_clones(self):
        with tempfile.TemporaryDirectory() as tmp:
            pool_file = os.path.join(tmp, "note_pool.json")
            vis_cache = os.path.join(tmp, "missing_vis.json")
            ov_file = os.path.join(tmp, "note_overrides.json")
            docs_dir = os.path.join(tmp, "Documents")
            log_dir = os.path.join(docs_dir, "Logs")
            os.makedirs(log_dir, exist_ok=True)

            init_pool = {
                "own_notes": {
                    "900001": {
                        "note_id": 900001, "actor_id": 1002, "actor_name": "龙宫寺", "rank": 7, "score": 607,
                        "entry_num": 12, "last_seen": "11_29___02_00_00___log.txt",
                        "harmony_targets": {"1007": 3}, "harmony_star": 3, "harmony_bonus": 10,
                        "stat_bonuses": {"101": 75}, "cap_bonuses": {"104": 165},
                        "special_entries": [{"entry_id": 301, "name": "三分狙击", "star": 3, "type": 4}],
                    }
                },
                "borrowed_notes": {},
            }
            with open(pool_file, "w", encoding="utf-8") as f:
                json.dump(init_pool, f, ensure_ascii=False)

            na.merge_visual_note_scan(
                [{"actor_id": 1002, "score": 607, "harmony_targets": {}, "stat_bonuses": {"101": 20}, "position_sticker": "SF"}],
                bucket="own",
                detail_updates=[{
                    "actor_id": 1002, "score": 607, "harmony_targets": {"1007": 1},
                    "stat_bonuses": {"101": 30}, "special_entries": [],
                }],
                pool_file=pool_file,
            )
            p_prot = na.load_note_pool(pool_file)
            gt_900001 = p_prot["own_notes"]["900001"]
            self.assertEqual(gt_900001["harmony_targets"], {"1007": 3})
            self.assertEqual(gt_900001["stat_bonuses"], {"101": 75})
            self.assertEqual(gt_900001["cap_bonuses"], {"104": 165})
            self.assertEqual(gt_900001["special_entries"][0]["name"], "三分狙击")
            self.assertEqual(gt_900001["position_sticker"], "SF")
            self.assertEqual(len(p_prot["own_notes"]), 1)

            na.merge_visual_note_scan(
                [{"actor_id": 1012, "score": 510, "stat_bonuses": {"102": 35}}],
                bucket="own",
                detail_updates=[{"actor_id": 1012, "score": 510, "stat_bonuses": {"102": 35}, "harmony_targets": {"1002": 1}}],
                pool_file=pool_file,
            )
            na.merge_visual_note_scan(
                [{"actor_id": 1012, "score": 510, "harmony_targets": {}}],
                bucket="own", pool_file=pool_file,
            )
            p_mid = na.load_note_pool(pool_file)
            v_own_keys = [k for k in p_mid["own_notes"] if k.startswith("v_own_")]
            self.assertEqual(len(v_own_keys), 1)
            self.assertEqual(p_mid["own_notes"][v_own_keys[0]]["harmony_targets"], {"1002": 1})
            self.assertEqual(p_mid["own_notes"][v_own_keys[0]]["precision_layer"], "visual_detail")

            nick_fp = "v_nick_abcdef0123456789"
            na.merge_visual_note_scan(
                [{
                    "actor_id": 1030, "score": 620, "cap_bonuses": {"101": 40},
                    "friend": nick_fp, "nickname_fingerprint": nick_fp, "borrow_sources": ["friend"],
                }],
                bucket="friend", pool_file=pool_file,
            )

            log_text = """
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
  }
}
"""
            with open(os.path.join(log_dir, "11_29___14_00_00___log.txt"), "w", encoding="utf-8") as f:
                f.write(log_text)

            with (
                patch.object(na, "NOTE_POOL_CACHE_FILE", pool_file),
                patch.object(na, "NOTE_VISUAL_CACHE_FILE", vis_cache),
                patch.object(na, "NOTE_OVERRIDES_FILE", ov_file),
            ):
                synced = na.sync_note_pool(self.chars, self.entries_cat, docs_dir=docs_dir, log_dir=log_dir)

            self.assertIn("777000222", synced["own_notes"])
            self.assertEqual([k for k in synced["own_notes"] if k.startswith("v_")], [])
            self.assertIn("888000111", synced["borrowed_notes"])
            self.assertEqual([k for k in synced["borrowed_notes"] if k.startswith("v_")], [])
            self.assertEqual(synced["borrowed_notes"]["888000111"]["borrow_sources"], ["friend"])
            self.assertEqual(synced["borrowed_notes"]["888000111"]["friend"], "TestFriend")
            self.assertEqual(synced["nickname_bindings"].get(nick_fp), "TestFriend")

            na.merge_visual_note_scan(
                [{
                    "actor_id": 1030, "score": 620, "friend": nick_fp,
                    "nickname_fingerprint": nick_fp, "borrow_sources": ["guild"],
                }],
                bucket="guild", pool_file=pool_file,
            )
            p_final = na.load_note_pool(pool_file)
            self.assertEqual(list(p_final["borrowed_notes"].keys()), ["888000111"])
            self.assertEqual(p_final["borrowed_notes"]["888000111"]["borrow_sources"], ["friend", "guild"])

    def test_card_avatars_compat_guild_sweep_symmetry_and_single_image_commit(self):
        av_path = os.path.join(nvs.CARD_AVATARS_DIR, "1021_千圣.png")
        if os.path.exists(av_path):
            with Image.open(av_path) as raw_av:
                w, h = raw_av.size
                crop = raw_av.crop((int(w * 0.08), int(h * 0.06), int(w * 0.88), int(h * 0.78)))
                m_av = self.matcher.match(crop)
                self.assertIsNotNone(m_av)
                self.assertEqual(m_av["actor_id"], 1021)

        with tempfile.TemporaryDirectory() as tmp:
            pool_file = os.path.join(tmp, "note_pool.json")
            frame = build_synthetic_bag_frame([
                {"actor_id": 1002, "score": 588, "rank": 7},
                {"actor_id": 1012, "score": 305, "rank": 5},
            ])
            out = nvs.scan_single_note_image_and_commit(
                frame, view_type="train_note_main_view_v2", commit=True,
                pool_file=pool_file, avatar_matcher=self.matcher,
            )
            self.assertTrue(out["ok"])
            self.assertTrue(out["merge"]["buckets"]["own"]["authoritative_sweep"])
            self.assertEqual(len(na.load_note_pool(pool_file)["own_notes"]), 2)

            na.merge_visual_note_scan(
                [{"actor_id": 1007, "score": 610, "friend": "仅好友A", "borrow_sources": ["friend"]}],
                bucket="friend", pool_file=pool_file,
            )
            na.merge_visual_note_scan(
                [{"actor_id": 1021, "score": 600, "friend": "仅协会B", "borrow_sources": ["guild"]}],
                bucket="guild", pool_file=pool_file,
            )
            na.merge_visual_note_scan(
                [], bucket="own",
                detail_updates=[{"actor_id": 1007, "score": 610, "harmony_targets": {"1002": 3}}],
                pool_file=pool_file,
            )
            p_det = na.load_note_pool(pool_file)
            self.assertEqual(len(p_det["own_notes"]), 2)
            fr_a = [n for n in p_det["borrowed_notes"].values() if n.get("friend") == "仅好友A"][0]
            self.assertEqual(fr_a["harmony_targets"], {"1002": 3})

            for d in ("2026-11-29", "2026-11-30"):
                na.merge_visual_note_scan(
                    [{"actor_id": 1030, "score": 640, "friend": "仅协会C", "borrow_sources": ["guild"]}],
                    bucket="guild", authoritative_sweep=True, sweep_date=d, pool_file=pool_file,
                )
            p_after = na.load_note_pool(pool_file)
            friends_alive = {n["friend"] for n in p_after["borrowed_notes"].values()}
            self.assertIn("仅好友A", friends_alive)
            self.assertIn("仅协会C", friends_alive)
            self.assertNotIn("仅协会B", friends_alive)
            self.assertEqual(len(p_after["soft_archived_borrowed"]), 1)

    def test_verifier_edge_cases_partial_scroll_missing_main_actor_and_soft_archive_gt_restore(self):
        with tempfile.TemporaryDirectory() as tmp:
            pool_file = os.path.join(tmp, "note_pool.json")
            init_pool = {
                "own_notes": {
                    "720001": {"note_id": 720001, "actor_id": 1007, "actor_name": "闪堂", "rank": 7, "score": 590, "last_seen": "11_28___01_00_00___log.txt"},
                    "720002": {"note_id": 720002, "actor_id": 1016, "actor_name": "雨森", "rank": 6, "score": 470, "last_seen": "11_28___01_00_00___log.txt"},
                },
                "borrowed_notes": {
                    "888000999": {
                        "note_id": 888000999, "actor_id": 1021, "actor_name": "千圣", "rank": 7, "score": 615,
                        "entry_num": 11, "friend": "大佬甲", "borrow_sources": ["friend"],
                        "last_seen": "11_27___12_00_00___log.txt",
                        "harmony_targets": {"1002": 3, "1010": 2}, "harmony_star": 3, "harmony_bonus": 10,
                        "stat_bonuses": {"101": 70}, "cap_bonuses": {"106": 160},
                        "special_entries": [{"entry_id": 301, "name": "三分狙击", "star": 3, "type": 4}],
                    }
                },
            }
            with open(pool_file, "w", encoding="utf-8") as f:
                json.dump(init_pool, f, ensure_ascii=False)

            f1_high = build_synthetic_bag_frame([
                {"actor_id": 1002, "score": 605, "rank": 7},
                {"actor_id": 1010, "score": 540, "rank": 7},
                {"actor_id": 1015, "score": 480, "rank": 6},
            ])
            f2_high = build_synthetic_bag_frame([
                {"actor_id": 1015, "score": 480, "rank": 6},
                {"actor_id": 1030, "score": 410, "rank": 6},
                {"actor_id": 1012, "score": 350, "rank": 6},
            ])
            sess_partial = nvs.NoteVisualScanSession(avatar_matcher=self.matcher)
            sess_partial.feed_image(f1_high, view_type="train_note_main_view_v2")
            self.assertFalse(sess_partial.is_bucket_authoritative("own"))
            sess_partial.feed_image(f2_high, view_type="train_note_main_view_v2")
            self.assertFalse(sess_partial.continuity_broken)
            self.assertFalse(sess_partial.is_bucket_authoritative("own"))
            m_part = sess_partial.commit_to_pool(pool_file=pool_file)
            self.assertFalse(m_part["buckets"]["own"]["authoritative_sweep"])
            self.assertEqual(m_part["buckets"]["own"]["removed"], [])
            p_part = na.load_note_pool(pool_file)
            self.assertIn("720001", p_part["own_notes"])
            self.assertIn("720002", p_part["own_notes"])

            fr_nicks = iter(["大佬甲", "好友B", "好友B", "好友C"])
            fr_ocr = local_ocr.LocalOcrEngine(backend=lambda _im: next(fr_nicks, ""))
            f_fr1 = build_synthetic_formation_frame("friend", [
                {"actor_id": 1021, "score": 615, "rank": 7, "friend": "大佬甲"},
                {"actor_id": 1003, "score": 520, "rank": 7, "friend": "好友B"},
            ])
            f_fr2 = build_synthetic_formation_frame("friend", [
                {"actor_id": 1003, "score": 520, "rank": 7, "friend": "好友B"},
                {"actor_id": 1004, "score": 510, "rank": 7, "friend": "好友C"},
            ])
            sess_fr = nvs.NoteVisualScanSession(avatar_matcher=self.matcher, ocr_engine=fr_ocr)
            sess_fr.feed_image(f_fr1, view_type="formation_train_note_select_view")
            self.assertTrue(sess_fr.is_bucket_authoritative("friend"))
            sess_fr.feed_image(f_fr2, view_type="formation_train_note_select_view")
            self.assertFalse(sess_fr.is_bucket_authoritative("friend"))

            f_form_own = build_synthetic_formation_frame("own", [
                {"actor_id": 1002, "score": 560, "rank": 7},
                {"actor_id": 1010, "score": 305, "rank": 5},
            ])
            sess_no_main = nvs.NoteVisualScanSession(avatar_matcher=self.matcher, cur_main_actor_id=None)
            sess_no_main.feed_image(f_form_own, view_type="formation_train_note_select_view", at_list_bottom=True)
            self.assertFalse(sess_no_main.is_bucket_authoritative("own"))
            self.assertEqual(sess_no_main.get_three_lights_status()["own"]["state_text"], "缺主练角色ID(仅增量)")
            m_no_main = sess_no_main.commit_to_pool(pool_file=pool_file)
            self.assertFalse(m_no_main["buckets"]["own"]["authoritative_sweep"])
            self.assertEqual(m_no_main["buckets"]["own"]["removed"], [])
            p_no_main = na.load_note_pool(pool_file)
            self.assertIn("720001", p_no_main["own_notes"])
            self.assertIn("720002", p_no_main["own_notes"])

            for d in ("2026-11-29", "2026-11-30"):
                na.merge_visual_note_scan(
                    [{"actor_id": 1030, "score": 640, "friend": "活跃好友", "borrow_sources": ["friend"]}],
                    bucket="friend", authoritative_sweep=True, sweep_date=d, pool_file=pool_file,
                )
            p_arch = na.load_note_pool(pool_file)
            self.assertNotIn("888000999", p_arch["borrowed_notes"])
            self.assertIn("888000999", p_arch["soft_archived_borrowed"])

            na.merge_visual_note_scan(
                [{"actor_id": 1021, "score": 615, "friend": "大佬甲", "borrow_sources": ["friend"]}],
                bucket="friend", sweep_date="2026-12-01", pool_file=pool_file,
            )
            p_restored = na.load_note_pool(pool_file)
            self.assertNotIn("888000999", p_restored["soft_archived_borrowed"])
            self.assertIn("888000999", p_restored["borrowed_notes"])
            self.assertEqual([k for k, v in p_restored["borrowed_notes"].items() if v.get("friend") == "大佬甲"], ["888000999"])
            restored = p_restored["borrowed_notes"]["888000999"]
            self.assertEqual(restored["precision_layer"], "log_gt")
            self.assertEqual(restored["harmony_targets"], {"1002": 3, "1010": 2})
            self.assertEqual(restored["cap_bonuses"], {"106": 160})
            self.assertEqual(restored["special_entries"][0]["name"], "三分狙击")
            self.assertEqual(restored["missed_sweep_days"], [])

    def test_borrow_avatar_misread_protected_by_exact_stats_and_promoted_by_log_gt(self):
        """
        回归 Issue #68：
        1. 借用池已有同好友 log_gt 真值卡（1007 闪堂 518，弹跳+75 / 运控上限+124）时，
           纯正面视觉扫卡误识头像为 1011 羽田 518 但正面双属性数值完全一致，绝不踢出 log_gt 改换错角；
        2. 同好友换了一张双属性不同的同分 518 卡时，仍正常按换卡更新；
        3. 若视觉误识临时卡 v_borrow_* (1011) 先入池，后续日志捕获同好友同分同双属性 log_gt (1007)，
           promote_visual_notes_in_pool 原地升格纠偏 actor_id 为 1007 并清理临时卡。
        """
        with tempfile.TemporaryDirectory() as tmp:
            pool_file = os.path.join(tmp, "note_pool.json")
            gt_518 = {
                "note_id": 777000518,
                "actor_id": 1007,
                "actor_name": "闪堂",
                "rank": 6,
                "score": 518,
                "friend": "老王隔壁家",
                "borrow_sources": ["friend"],
                "last_seen": "12_31___10_00_00___log.txt",
                "precision_layer": "log_gt",
                "stat_bonuses": {"104": 75},
                "cap_bonuses": {"105": 124},
                "harmony_targets": {"1006": 1},
            }
            seed = {
                "owned_actors": [1006],
                "own_notes": {},
                "borrowed_notes": {"777000518": gt_518},
                "archived_ids": [],
                "scanned_logs": {},
                "dirty_events": [],
                "bucket_sweeps": {},
                "nickname_bindings": {},
                "soft_archived_own": {},
                "soft_archived_borrowed": {},
            }
            with open(pool_file, "w", encoding="utf-8") as f:
                json.dump(seed, f, ensure_ascii=False)

            # 1) 纯正面扫卡误识头像为 1011，但同好友+同分+同双属性：必须命中原 log_gt，保留 actor_id=1007
            na.merge_visual_note_scan(
                [{
                    "actor_id": 1011,
                    "actor_name": "羽田",
                    "score": 518,
                    "rank": 6,
                    "friend": "老王隔壁家",
                    "borrow_sources": ["friend"],
                    "stat_bonuses": {"104": 75},
                    "cap_bonuses": {"105": 124},
                }],
                bucket="friend",
                authoritative_sweep=True,
                sweep_date="2026-12-31",
                pool_file=pool_file,
            )
            p1 = na.load_note_pool(pool_file)
            self.assertEqual(list(p1["borrowed_notes"].keys()), ["777000518"])
            self.assertEqual(p1["borrowed_notes"]["777000518"]["actor_id"], 1007)
            self.assertEqual(p1["borrowed_notes"]["777000518"]["precision_layer"], "log_gt")

            # 2) 同好友真的换了一张双属性不同的同分 518 卡：正常换卡更新
            na.merge_visual_note_scan(
                [{
                    "actor_id": 1011,
                    "actor_name": "羽田",
                    "score": 518,
                    "rank": 6,
                    "friend": "老王隔壁家",
                    "borrow_sources": ["friend"],
                    "stat_bonuses": {"101": 75},
                    "cap_bonuses": {"103": 124},
                }],
                bucket="friend",
                sweep_date="2026-12-31",
                pool_file=pool_file,
            )
            p2 = na.load_note_pool(pool_file)
            self.assertNotIn("777000518", p2["borrowed_notes"])
            self.assertEqual(len(p2["borrowed_notes"]), 1)
            new_only = next(iter(p2["borrowed_notes"].values()))
            self.assertEqual(new_only["actor_id"], 1011)

            # 3) 视觉误识临时卡先入池，后续日志真值捕获后原地升格纠偏为 1007 并保留来源元数据
            borrowed_mix = {
                "v_borrow_wrong_1011": {
                    "note_id": "v_borrow_wrong_1011",
                    "actor_id": 1011,
                    "actor_name": "羽田",
                    "rank": 6,
                    "score": 518,
                    "friend": "老王隔壁家",
                    "borrow_sources": ["guild"],
                    "precision_layer": "visual_front",
                    "visual_seen_at": 1735600000.0,
                    "stat_bonuses": {"104": 75},
                    "cap_bonuses": {"105": 124},
                },
                "777000518": dict(gt_518, borrow_sources=[]),
            }
            promo = na.promote_visual_notes_in_pool({}, borrowed_mix)
            self.assertEqual(promo["promoted_borrow"], [("v_borrow_wrong_1011", "777000518")])
            self.assertEqual(list(borrowed_mix.keys()), ["777000518"])
            self.assertEqual(borrowed_mix["777000518"]["actor_id"], 1007)
            self.assertIn("guild", borrowed_mix["777000518"]["borrow_sources"])
            self.assertEqual(borrowed_mix["777000518"]["visual_seen_at"], 1735600000.0)


if __name__ == "__main__":
    unittest.main()
