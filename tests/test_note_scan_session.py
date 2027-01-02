#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
笔记跟拍会话状态机（`note_scan_session`）与单一真值时间水印防复活专项单测。
覆盖：脏标时间戳防漂移、金框边界/防抖/混排自愈参数化矩阵、HUD 状态往返、清空视觉保护日志真值、
v_nick 指纹漂移去重、异步 OCR 流水线、像素级垂直滚动追踪、路人助战过滤、Tab 切换锁绿、三档 min_rank 模式。
"""

from __future__ import annotations

import json
import os
import random
import sys
import tempfile
import time
import unittest
from unittest import mock

from PIL import Image, ImageDraw

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(ROOT_DIR, "src")
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

import equipment_advisor as ea  # noqa: E402
import hud_badges  # noqa: E402
import local_ocr  # noqa: E402
import note_advisor as na  # noqa: E402
import note_visual_scanner as nvs  # noqa: E402
from _visual_test_helpers import (  # noqa: E402
    build_synthetic_bag_frame,
    build_synthetic_formation_frame,
    make_mock_frame,
    make_solid_img,
)


class TestNoteScanSessionFlow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.matcher = nvs.get_default_avatar_matcher()
        cls.matcher.ensure_loaded()

    def test_ongoing_log_dirty_timestamp_no_drift(self):
        """运行中日志持续追加刷新 file mtime 后，早于核销的旧脏标不再翻脏，新事件精准标脏。"""
        with tempfile.TemporaryDirectory() as tmp:
            log_dir = os.path.join(tmp, "Logs")
            os.makedirs(log_dir, exist_ok=True)
            lp = os.path.join(log_dir, "11_29___20_00_00___log.txt")
            with open(lp, "w", encoding="utf-8") as f:
                f.write("[11-29 20:05:10]:[INFO] card.sc_add_supactor {card_id = 1001}\n")
                f.write("[11-29 20:05:12]:[INFO] note.sc_note_decompose_info {}\n")

            ref_year = time.localtime().tm_year
            ts_2005 = time.mktime((ref_year, 11, 29, 20, 5, 10, 0, 0, -1))
            ts_2220_sweep = time.mktime((ref_year, 11, 29, 22, 20, 0, 0, 0, -1))
            ts_2240_file = time.mktime((ref_year, 11, 29, 22, 40, 0, 0, 0, -1))

            with open(lp, "a", encoding="utf-8") as f:
                f.write("[11-29 22:40:00]:[INFO] heartbeat ping\n")
            os.utime(lp, (ts_2240_file, ts_2240_file))

            parsed = ea._scan_single_equip_log(lp, os.path.basename(lp), ts_2240_file, {})
            self.assertEqual(len(parsed["dirty_events"]), 1)
            self.assertAlmostEqual(parsed["dirty_events"][0]["mtime"], ts_2005, delta=2.0)
            self.assertEqual(ea.compute_equip_freshness(parsed["dirty_events"], ts_2220_sweep)["state"], "verified")

            ts_2235 = time.mktime((ref_year, 11, 29, 22, 35, 30, 0, 0, -1))
            with open(lp, "a", encoding="utf-8") as f:
                f.write("[11-29 22:35:30]:[INFO] card.sc_add_supactor {card_id = 1002}\n")
            os.utime(lp, (ts_2240_file, ts_2240_file))
            parsed2 = ea._scan_single_equip_log(lp, os.path.basename(lp), ts_2240_file, {})
            self.assertAlmostEqual(parsed2["dirty_events"][0]["mtime"], ts_2235, delta=2.0)
            self.assertEqual(ea.compute_equip_freshness(parsed2["dirty_events"], ts_2220_sweep)["state"], "dirty")

    def test_high_tier_gold_boundary_continuity_and_debounce_matrix(self):
        """合并验证：彩+红只录/露金即停、断层往回滚自愈、混排防呆/多帧自愈、边界防抖静止确认与幽灵卡淘汰。"""
        with self.subTest(case="gold_boundary_and_legacy_gold_sweep"):
            with tempfile.TemporaryDirectory() as tmp:
                pool_file = os.path.join(tmp, "note_pool.json")
                init_pool = {
                    "owned_actors": [1002, 1007, 1015, 1046],
                    "own_notes": {
                        "800001": {"note_id": 800001, "actor_id": 1015, "actor_name": "绿川", "rank": 6, "score": 450, "last_seen": "11_29___01_00_00___log.txt"},
                        "800002": {"note_id": 800002, "actor_id": 1046, "actor_name": "希雅", "rank": 5, "score": 331, "last_seen": "11_29___01_00_00___log.txt"},
                    },
                    "borrowed_notes": {},
                    "archived_ids": [],
                }
                with open(pool_file, "w", encoding="utf-8") as f:
                    json.dump(init_pool, f, ensure_ascii=False)

                f1 = build_synthetic_bag_frame([
                    {"actor_id": 1002, "score": 610, "rank": 7},
                    {"actor_id": 1007, "score": 480, "rank": 6},
                ])
                f2 = build_synthetic_bag_frame([
                    {"actor_id": 1007, "score": 480, "rank": 6},
                    {"actor_id": 1010, "score": 376, "rank": 5},
                ])
                sess = nvs.NoteVisualScanSession(avatar_matcher=self.matcher)
                sess.feed_image(f1, view_type="train_note_main_view_v2")
                r2 = sess.feed_image(f2, view_type="train_note_main_view_v2")
                self.assertTrue(r2["frame_result"]["reached_gold_boundary"])
                self.assertTrue(sess.is_bucket_authoritative("own"))
                tc = sess.total_tier_counts()
                self.assertEqual((tc["rainbow"], tc["red"], tc["gold"]), (1, 1, 0))

                res = sess.commit_to_pool(pool_file=pool_file)
                self.assertTrue(res["buckets"]["own"]["authoritative_sweep"])
                for nid in ("800001", "800002"):
                    self.assertIn(nid, res["buckets"]["own"]["removed"])
                p_after = na.load_note_pool(pool_file)
                for nid in ("800001", "800002"):
                    self.assertNotIn(nid, p_after["own_notes"])
                    self.assertIn(nid, p_after.get("soft_archived_own") or {})

                f_fr1 = build_synthetic_formation_frame("friend", [
                    {"actor_id": 1030, "score": 640, "rank": 7, "friend": "岚山雨"},
                    {"actor_id": 1021, "score": 590, "rank": 7, "friend": "顾倾予"},
                    {"actor_id": 1007, "score": 550, "rank": 7, "friend": "九曜"},
                    {"actor_id": 1002, "score": 480, "rank": 6, "friend": "天堂山"},
                ])
                f_fr2 = build_synthetic_formation_frame("friend", [
                    {"actor_id": 1002, "score": 480, "rank": 6, "friend": "天堂山"},
                    {"actor_id": 1012, "score": 330, "rank": 5, "friend": "新手好友"},
                ])
                no_ocr = local_ocr.LocalOcrEngine(backend=lambda _im, _lang: {"ok": False})
                sess_fr = nvs.NoteVisualScanSession(avatar_matcher=self.matcher, ocr_engine=no_ocr)
                sess_fr.feed_image(f_fr1, view_type="formation_train_note_select_view")
                self.assertFalse(sess_fr.is_bucket_authoritative("friend"))
                sess_fr.feed_image(f_fr2, view_type="formation_train_note_select_view")
                self.assertTrue(sess_fr.is_bucket_authoritative("friend"))
                self.assertEqual(sess_fr.buckets["friend"].tier_counts()["gold"], 0)
                self.assertEqual(len(sess_fr.buckets["friend"].cards), 4)

        with self.subTest(case="continuity_bridge_and_mixed_order_guard"):
            f1 = build_synthetic_bag_frame([
                {"actor_id": 1002, "score": 605, "rank": 7},
                {"actor_id": 1007, "score": 560, "rank": 7},
            ])
            f2_gap = build_synthetic_bag_frame([
                {"actor_id": 1021, "score": 410, "rank": 6},
                {"actor_id": 1012, "score": 310, "rank": 5},
            ])
            f3_bridge = build_synthetic_bag_frame([
                {"actor_id": 1007, "score": 560, "rank": 7},
                {"actor_id": 1015, "score": 490, "rank": 6},
                {"actor_id": 1021, "score": 410, "rank": 6},
            ])
            sess = nvs.NoteVisualScanSession(avatar_matcher=self.matcher)
            sess.feed_image(f1, view_type="train_note_main_view_v2")
            r2 = sess.feed_image(f2_gap, view_type="train_note_main_view_v2")
            self.assertTrue(r2["continuity_broken"])
            self.assertFalse(sess.is_bucket_authoritative("own"))

            r3 = sess.feed_image(f3_bridge, view_type="train_note_main_view_v2")
            self.assertFalse(r3["continuity_broken"])
            self.assertTrue(r3["continuity_recovered"])
            self.assertTrue(sess.is_bucket_authoritative("own"))
            self.assertEqual(len(sess.buckets["own"].cards), 4)

            f_mixed = build_synthetic_bag_frame([
                {"actor_id": 1002, "score": 600, "rank": 7},
                {"actor_id": 1010, "score": 376, "rank": 5},
                {"actor_id": 1015, "score": 345, "rank": 6},
            ])
            sess_mix = nvs.NoteVisualScanSession(avatar_matcher=self.matcher)
            rm = sess_mix.feed_image(f_mixed, view_type="train_note_main_view_v2")
            self.assertTrue(rm["mixed_order_detected"])
            self.assertIn("品质排序", rm["order_warning"])
            self.assertFalse(sess_mix.is_bucket_authoritative("own"))

        with self.subTest(case="debounce_static_confirm_mixed_heal_and_ghost_filter"):
            imgs = [make_solid_img(i, (1920, 1080)) for i in range(4)]
            c_r1 = {"actor_id": 1007, "actor_name": "闪堂", "score": 605, "rank": 7, "border_rank": 7, "confidence": 0.92, "row": 0, "col": 0, "bucket": "own"}
            c_r2 = {"actor_id": 1030, "actor_name": "真崎", "score": 520, "rank": 6, "border_rank": 6, "confidence": 0.90, "row": 0, "col": 1, "bucket": "own"}
            c_ghost = {"actor_id": 1011, "actor_name": "羽田", "score": 455, "rank": 6, "border_rank": 0, "confidence": 0.65, "row": 0, "col": 2, "bucket": "own"}
            c_g_glitch = {"actor_id": 1009, "actor_name": "克拉丽丝", "score": 310, "rank": 5, "border_rank": 5, "confidence": 0.72, "row": 0, "col": 2, "bucket": "own"}
            c_g_real = {"actor_id": 1020, "actor_name": "佐久间", "score": 320, "rank": 5, "border_rank": 5, "confidence": 0.88, "row": 1, "col": 0, "bucket": "own"}

            frames = [
                make_mock_frame([c_r1, c_g_glitch, c_r2, c_ghost], reached_gold_boundary=True, reached_low_score_cutoff=True, full_screen_capacity=12),
                make_mock_frame([c_r1, c_r2], full_screen_capacity=12),
                make_mock_frame([c_r2, c_g_real], reached_gold_boundary=True, reached_low_score_cutoff=True, full_screen_capacity=12),
            ]
            sess = nvs.NoteVisualScanSession(
                avatar_matcher=self.matcher, boundary_confirm_frames=2,
                mixed_order_confirm_frames=2, debounce_ghost_cards=True,
            )
            with mock.patch.object(nvs, "scan_note_frame", side_effect=frames):
                sess.feed_image(imgs[0], view_type="train_note_main_view_v2")
                self.assertFalse(sess.is_bucket_authoritative("own"))
                self.assertFalse(sess.buckets["own"].mixed_order_detected)
                self.assertEqual(len(sess.buckets["own"].cards), 2)

                sess.feed_image(imgs[1], view_type="train_note_main_view_v2")
                self.assertEqual(sess.buckets["own"].boundary_streak, 0)
                self.assertEqual(len(sess.buckets["own"].pending_cards), 0)
                self.assertFalse(sess.is_bucket_authoritative("own"))

                sess.feed_image(imgs[2], view_type="train_note_main_view_v2")
                self.assertFalse(sess.is_bucket_authoritative("own"))
                self.assertEqual(sess.buckets["own"].boundary_streak, 1)

                r4 = sess.feed_image(imgs[2], view_type="train_note_main_view_v2")
                self.assertTrue(r4.get("settled_confirm"))
                self.assertTrue(sess.buckets["own"].gold_boundary_seen)
                self.assertTrue(sess.is_bucket_authoritative("own"))
                self.assertNotIn("own:1011:455", sess.buckets["own"].cards)

            sess2 = nvs.NoteVisualScanSession(avatar_matcher=self.matcher, boundary_confirm_frames=2, mixed_order_confirm_frames=2)
            mixed = make_mock_frame([
                {"actor_id": 1009, "actor_name": "克拉丽丝", "score": 310, "rank": 5, "border_rank": 5, "confidence": 0.9, "row": 0, "col": 0, "bucket": "own"},
                {"actor_id": 1007, "actor_name": "闪堂", "score": 605, "rank": 7, "border_rank": 7, "confidence": 0.95, "row": 0, "col": 1, "bucket": "own"},
            ], full_screen_capacity=12)
            clean = make_mock_frame([c_r1, c_r2], full_screen_capacity=12)
            with mock.patch.object(nvs, "scan_note_frame", side_effect=[mixed, mixed, clean, clean]):
                sess2.feed_image(imgs[0])
                self.assertFalse(sess2.buckets["own"].mixed_order_detected)
                sess2.feed_image(imgs[1])
                self.assertTrue(sess2.buckets["own"].mixed_order_detected)
                sess2.feed_image(imgs[2])
                self.assertTrue(sess2.buckets["own"].mixed_order_detected)
                sess2.feed_image(imgs[3])
                self.assertFalse(sess2.buckets["own"].mixed_order_detected)

    def test_live_scan_hud_state_roundtrip_and_center_badge_specs(self):
        """跨端游戏内跟拍 HUD 状态共享文件读写、过期自动隐身与顶部居中胶囊规格。"""
        with tempfile.TemporaryDirectory() as tmp:
            st_path = os.path.join(tmp, "live_scan_hud_state.json")
            hud_badges.publish_live_scan_hud_state(
                {
                    "kind": "note", "active": True, "phase_state": "scanning",
                    "rainbow_count": 12, "red_count": 18, "gold_count": 0, "continuity_broken": False,
                },
                ttl_sec=5.0, path=st_path,
            )
            loaded = hud_badges.read_active_live_scan_hud_state(path=st_path)
            self.assertIsNotNone(loaded)
            specs = hud_badges.build_live_scan_badge_specs(loaded)
            self.assertEqual(len(specs), 1)
            self.assertEqual((specs[0]["anchor"], specs[0]["style"]), ("center", "second"))
            self.assertIn("彩12", specs[0]["right"])
            self.assertIn("红18", specs[0]["right"])

            tx, ty, _pw, _ph = hud_badges.compute_badge_position(
                (0, 0, 1920, 1080), pw=420, ph=36,
                rx=specs[0]["rx"], ry=specs[0]["ry"], anchor=specs[0]["anchor"],
            )
            self.assertEqual(tx, (1920 - 420) // 2)
            self.assertGreaterEqual(ty, 4)

            specs_warn = hud_badges.build_live_scan_badge_specs({
                "kind": "note", "active": True, "phase_state": "warn",
                "rainbow_count": 5, "red_count": 6, "continuity_broken": True,
            })
            self.assertEqual(specs_warn[0]["style"], "warn")
            self.assertIn("往回微滚", specs_warn[0]["right"])
            self.assertIsNone(hud_badges.read_active_live_scan_hud_state(now=time.time() + 30.0, path=st_path))

    def test_clear_visual_notes_preserves_log_ground_truth(self):
        """清空视觉重扫严格保留 Layer 1 日志真值，并支持按桶清空与单条删除 v_* 错卡。"""
        with tempfile.TemporaryDirectory() as td:
            pool_path = os.path.join(td, "note_pool.json")
            vcache_path = os.path.join(td, "note_visual_cache.json")
            pool = {
                "owned_actors": [1007, 1030],
                "own_notes": {
                    "900001": {"note_id": "900001", "actor_id": 1007, "actor_name": "闪堂", "rank": 7, "score": 617, "precision_layer": "log_gt"},
                    "v_own_bad1": {"note_id": "v_own_bad1", "actor_id": 1030, "actor_name": "真崎", "rank": 6, "score": 455, "precision_layer": "visual_front"},
                    "v_own_bad2": {"note_id": "v_own_bad2", "actor_id": 1011, "actor_name": "羽田", "rank": 6, "score": 412, "precision_layer": "visual_front"},
                },
                "borrowed_notes": {
                    "900099": {"note_id": "900099", "actor_id": 1030, "friend": "岚山雨", "rank": 7, "score": 647, "precision_layer": "log_gt"},
                    "v_borrow_f1": {"note_id": "v_borrow_f1", "actor_id": 1007, "friend": "测试好友", "rank": 7, "score": 580, "borrow_sources": ["friend"], "precision_layer": "visual_front"},
                    "v_borrow_fg": {"note_id": "v_borrow_fg", "actor_id": 1009, "friend": "双桶好友", "rank": 6, "score": 490, "borrow_sources": ["friend", "guild"], "precision_layer": "visual_front"},
                },
                "archived_ids": ["v_own_old", "900002"],
                "bucket_sweeps": {"own": {"date": "2026-11-30"}, "friend": {"date": "2026-11-30"}},
                "soft_archived_borrowed": {},
            }
            with open(pool_path, "w", encoding="utf-8") as f:
                json.dump(pool, f, ensure_ascii=False)
            with open(vcache_path, "w", encoding="utf-8") as f:
                json.dump({"own_notes": {"v_own_bad1": {}}, "borrowed_notes": {"v_borrow_f1": {}}}, f, ensure_ascii=False)

            self.assertFalse(na.clear_visual_notes(note_id="900001", pool_file=pool_path, visual_cache_file=vcache_path)["ok"])
            r_one = na.clear_visual_notes(note_id="v_own_bad1", pool_file=pool_path, visual_cache_file=vcache_path)
            self.assertTrue(r_one["ok"])
            self.assertEqual((r_one["removed_own"], r_one["own_count"]), (["v_own_bad1"], 2))

            r_fr = na.clear_visual_notes(bucket="friend", pool_file=pool_path, visual_cache_file=vcache_path)
            self.assertTrue(r_fr["ok"])
            self.assertEqual(r_fr["removed_borrowed"], ["v_borrow_f1"])
            with open(pool_path, "r", encoding="utf-8") as f:
                saved = json.load(f)
            self.assertIn("900099", saved["borrowed_notes"])
            self.assertEqual(saved["borrowed_notes"]["v_borrow_fg"]["borrow_sources"], ["guild"])

            r_own = na.clear_visual_notes(bucket="own", pool_file=pool_path, visual_cache_file=vcache_path)
            self.assertTrue(r_own["ok"])
            self.assertEqual(r_own["removed_own"], ["v_own_bad2"])
            with open(pool_path, "r", encoding="utf-8") as f:
                saved2 = json.load(f)
            self.assertEqual(list(saved2["own_notes"].keys()), ["900001"])
            self.assertIn("900002", saved2["archived_ids"])

    def test_borrow_v_nick_fuzzy_dedup_continuity_and_real_name_binding(self):
        """好友 v_nick_* 滚屏漂移 1~10 bit 不分裂分身、不误报断层，同屏双人同分不误合并，入库绑定真名。"""
        sess = nvs.NoteVisualScanSession(
            avatar_matcher=self.matcher, boundary_confirm_frames=2,
            mixed_order_confirm_frames=2, debounce_ghost_cards=True,
        )
        imgs = [make_solid_img(i, (1920, 1080)) for i in range(3)]
        f1 = make_mock_frame([
            {"actor_id": 1029, "actor_name": "羽濑川", "score": 705, "rank": 7, "border_rank": 7, "confidence": 0.92,
             "friend": "v_nick_8989c1e5fefe8000", "nickname_fingerprint": "v_nick_8989c1e5fefe8000", "nickname_is_fallback": True, "row": 0, "col": 0},
            {"actor_id": 1022, "actor_name": "稻叶", "score": 603, "rank": 7, "border_rank": 7, "confidence": 0.91,
             "friend": "v_nick_e1aca4a5fefe1800", "nickname_fingerprint": "v_nick_e1aca4a5fefe1800", "nickname_is_fallback": True, "row": 0, "col": 1},
        ], view_type="formation_train_note_select_view", bucket="friend", full_screen_capacity=4)
        f2 = make_mock_frame([
            {"actor_id": 1029, "actor_name": "羽濑川", "score": 705, "rank": 7, "border_rank": 7, "confidence": 0.93,
             "friend": "v_nick_8989c1c5fefe8100", "nickname_fingerprint": "v_nick_8989c1c5fefe8100", "nickname_is_fallback": True, "row": 0, "col": 0},
            {"actor_id": 1013, "actor_name": "百目鬼", "score": 717, "rank": 7, "border_rank": 7, "confidence": 0.90,
             "friend": "v_nick_415252a7ffff4000", "nickname_fingerprint": "v_nick_415252a7ffff4000", "nickname_is_fallback": True, "row": 1, "col": 0},
        ], view_type="formation_train_note_select_view", bucket="friend", full_screen_capacity=4)
        f3 = make_mock_frame([
            {"actor_id": 1013, "actor_name": "百目鬼", "score": 717, "rank": 7, "border_rank": 7, "confidence": 0.91,
             "friend": "v_nick_415252a3ffff4000", "nickname_fingerprint": "v_nick_415252a3ffff4000", "nickname_is_fallback": True, "row": 0, "col": 0},
            {"actor_id": 1007, "actor_name": "闪堂", "score": 476, "rank": 6, "border_rank": 6, "confidence": 0.90,
             "friend": "足球教练", "nickname_fingerprint": "v_nick_1111222233334444", "nickname_is_fallback": False, "row": 1, "col": 0},
            {"actor_id": 1007, "actor_name": "闪堂", "score": 476, "rank": 6, "border_rank": 6, "confidence": 0.90,
             "friend": "忘情猪脚饭", "nickname_fingerprint": "v_nick_aaaabbbbccccdddd", "nickname_is_fallback": False, "row": 1, "col": 1},
        ], view_type="formation_train_note_select_view", bucket="friend", full_screen_capacity=4)

        with mock.patch.object(nvs, "scan_note_frame", side_effect=[f1, f2, f3]):
            for im in imgs:
                sess.feed_image(im)
            self.assertFalse(sess.buckets["friend"].continuity_broken)
            self.assertEqual(len(sess.buckets["friend"].cards), 5)

        with tempfile.TemporaryDirectory() as td:
            pool_path = os.path.join(td, "note_pool.json")
            with open(pool_path, "w", encoding="utf-8") as f:
                json.dump({
                    "owned_actors": [], "own_notes": {},
                    "borrowed_notes": {
                        "777001": {
                            "note_id": "777001", "actor_id": 1022, "actor_name": "稻叶",
                            "rank": 7, "score": 603, "friend": "落翼之秋", "precision_layer": "log_gt",
                        },
                    },
                    "archived_ids": [],
                }, f, ensure_ascii=False)
            self.assertTrue(sess.commit_to_pool(pool_file=pool_path)["ok"])
            with open(pool_path, "r", encoding="utf-8") as f:
                saved = json.load(f)
            ina_keys = [k for k, v in saved["borrowed_notes"].items() if int(v.get("actor_id", 0)) == 1022 and int(v.get("score", 0)) == 603]
            self.assertEqual(ina_keys, ["777001"])
            self.assertEqual(saved["nickname_bindings"].get("v_nick_e1aca4a5fefe1800"), "落翼之秋")
            self.assertEqual(len(saved["borrowed_notes"]), 5)

    def test_async_ocr_pipeline_and_motion_gated_debounce_no_drop(self):
        """快慢双轨：主循环零 OCR 阻塞 + conf=0.73 直接入库 + 异步 OCR 升格真名。"""
        ocr_calls: list[str] = []

        def _fake_ocr(_im, _lang=None):
            ocr_calls.append("hit")
            return "风波糖藕鱼"

        sess = nvs.NoteVisualScanSession(
            avatar_matcher=self.matcher, ocr_engine=local_ocr.LocalOcrEngine(backend=_fake_ocr),
            boundary_confirm_frames=2, mixed_order_confirm_frames=2, debounce_ghost_cards=True, async_ocr=True,
        )
        try:
            nick_crop = Image.new("RGB", (160, 40), (250, 250, 250))
            fp1 = "v_nick_1122334455667788"
            f1 = make_mock_frame([{
                "actor_id": 1013, "actor_name": "百目鬼", "score": 717, "rank": 7, "border_rank": 7,
                "confidence": 0.7324, "friend": fp1, "nickname_fingerprint": fp1,
                "nickname_is_fallback": True, "_nick_crop": nick_crop, "row": 0, "col": 0,
            }], view_type="formation_train_note_select_view", bucket="friend", full_screen_capacity=4)
            f2 = make_mock_frame([{
                "actor_id": 1013, "actor_name": "百目鬼", "score": 717, "rank": 7, "border_rank": 7,
                "confidence": 0.7324, "friend": "风波糖藕鱼", "nickname_fingerprint": fp1,
                "nickname_is_fallback": False, "row": 0, "col": 0,
            }], view_type="formation_train_note_select_view", bucket="friend", full_screen_capacity=4)
            with mock.patch.object(nvs, "scan_note_frame", side_effect=[f1, f2]):
                sess.feed_image(make_solid_img(1, (1920, 1080)))
                self.assertEqual(len(sess.buckets["friend"].cards), 1)
                for stored in sess.buckets["friend"].cards.values():
                    self.assertNotIn("_nick_crop", stored)
                sess.flush_async_ocr(timeout=3.0)
                self.assertGreaterEqual(len(ocr_calls), 1)
                self.assertEqual([c["friend"] for c in sess.buckets["friend"].cards.values()], ["风波糖藕鱼"])
        finally:
            sess.close()

    def test_visual_odometry_bridges_4card_page_flip_and_catches_real_skip(self):
        """像素级垂直滚动追踪：4 卡翻页底边重叠自动桥接 0 断层；真跳多屏必报断层。"""
        rng = random.Random(20261130)
        canvas = Image.new("RGB", (64, 700), (240, 245, 250))
        dr = ImageDraw.Draw(canvas)
        for band in range(70):
            y0 = band * 10
            c1 = (rng.randint(25, 240), rng.randint(25, 240), rng.randint(25, 240))
            c2 = (rng.randint(25, 240), rng.randint(25, 240), rng.randint(25, 240))
            xa, xb = rng.randint(2, 16), rng.randint(32, 46)
            dr.rectangle((xa, y0 + 1, xa + rng.randint(10, 18), y0 + 9), fill=c1)
            dr.rectangle((xb, y0 + 1, min(62, xb + rng.randint(10, 18)), y0 + 9), fill=c2)

        strip_p1 = canvas.crop((0, 0, 64, 230))
        strip_p2 = canvas.crop((0, 211, 64, 441))
        strip_p3 = canvas.crop((0, 470, 64, 700))

        dy_ok, ncc_ok, mad_ok = nvs._estimate_viewport_scroll_dy_ncc(strip_p1, strip_p2, px_per_row_1080=2.0)
        self.assertAlmostEqual(dy_ok, 422.0, delta=6.0)
        self.assertGreaterEqual(ncc_ok, 0.90)
        self.assertLessEqual(mad_ok, 5.0)
        _dy_bad, ncc_bad, mad_bad = nvs._estimate_viewport_scroll_dy_ncc(strip_p2, strip_p3, px_per_row_1080=2.0)
        self.assertTrue(ncc_bad < 0.84 or mad_bad > 14.0)

        sess = nvs.NoteVisualScanSession(avatar_matcher=self.matcher)
        frames = [
            make_mock_frame([
                {"actor_id": 1013, "actor_name": "百目鬼", "score": 717, "rank": 7, "border_rank": 7, "confidence": 0.8, "friend": "A", "row": 0, "col": 0},
                {"actor_id": 1030, "actor_name": "真崎", "score": 707, "rank": 7, "border_rank": 7, "confidence": 0.8, "friend": "B", "row": 0, "col": 1},
            ], view_type="formation_train_note_select_view", bucket="friend", layout_mode="real_4line", full_screen_capacity=4),
            make_mock_frame([
                {"actor_id": 1046, "actor_name": "希雅", "score": 702, "rank": 7, "border_rank": 7, "confidence": 0.8, "friend": "C", "row": 0, "col": 0},
                {"actor_id": 1010, "actor_name": "早濑", "score": 700, "rank": 7, "border_rank": 7, "confidence": 0.8, "friend": "D", "row": 0, "col": 1},
            ], view_type="formation_train_note_select_view", bucket="friend", layout_mode="real_4line", full_screen_capacity=4),
            make_mock_frame([
                {"actor_id": 1007, "actor_name": "闪堂", "score": 522, "rank": 7, "border_rank": 7, "confidence": 0.8, "friend": "Z", "row": 0, "col": 0},
            ], view_type="formation_train_note_select_view", bucket="friend", layout_mode="real_4line", full_screen_capacity=4),
        ]
        with (
            mock.patch.object(nvs, "scan_note_frame", side_effect=frames),
            mock.patch.object(nvs, "_extract_viewport_strip", side_effect=[(strip_p1, 2.0, 434.0), (strip_p2, 2.0, 434.0), (strip_p3, 2.0, 434.0)]),
        ):
            self.assertFalse(sess.feed_image(make_solid_img(1, (1920, 1080)))["continuity_broken"])
            r2 = sess.feed_image(make_solid_img(2, (1920, 1080)))
            self.assertTrue(r2["pixel_continuous"])
            self.assertFalse(r2["continuity_broken"])
            r3 = sess.feed_image(make_solid_img(3, (1920, 1080)))
            self.assertFalse(r3["pixel_continuous"])
            self.assertTrue(r3["continuity_broken"])

    def test_friend_stranger_filter_and_low_tier_ghost_cluster_and_distinct_real_name_merge(self):
        """过滤无蓝标路人助战、底端纯紫/金卡不制造幽灵断层死锁、不同真名 ±1 分不误合、一人一卡多帧投票。"""
        im_badge = Image.new("RGB", (600, 400), (255, 255, 255))
        ImageDraw.Draw(im_badge).rectangle((250, 92, 360, 122), fill=(185, 215, 232))
        self.assertTrue(nvs._has_real_friend_badge(im_badge, bx1=200, bw=140, ty=100))
        self.assertFalse(nvs._has_real_friend_badge(Image.new("RGB", (600, 400), (255, 255, 255)), bx1=200, bw=140, ty=100))

        sess = nvs.NoteVisualScanSession(
            avatar_matcher=self.matcher, boundary_confirm_frames=1,
            mixed_order_confirm_frames=1, include_gold_for_newbie=False,
        )
        f1 = make_mock_frame([
            {"actor_id": 1037, "actor_name": "野上", "score": 325, "rank": 6, "border_rank": 6, "confidence": 0.95, "friend": "YAMI", "is_stranger_assist": False, "row": 0, "col": 0},
            {"actor_id": 1019, "actor_name": "名雪", "score": 300, "rank": 5, "border_rank": 5, "confidence": 0.85, "friend": "金卡好友", "is_stranger_assist": False, "row": 0, "col": 1},
            {"actor_id": 1013, "actor_name": "百目鬼", "score": 505, "rank": 6, "border_rank": 6, "confidence": 0.80, "friend": "v_nick_stranger", "is_stranger_assist": True, "row": 1, "col": 0},
        ], view_type="formation_train_note_select_view", bucket="friend", reached_gold_boundary=True, reached_low_score_cutoff=True, full_screen_capacity=4)
        f2 = make_mock_frame([
            {"actor_id": 1020, "actor_name": "佐久间", "score": 221, "rank": 4, "border_rank": 4, "confidence": 0.80, "friend": "抽象艺术", "row": 0, "col": 0},
        ], view_type="formation_train_note_select_view", bucket="friend", reached_gold_boundary=True, reached_low_score_cutoff=True, full_screen_capacity=4)
        with mock.patch.object(nvs, "scan_note_frame", side_effect=[f1, f2]):
            r1 = sess.feed_image(make_solid_img(1, (1920, 1080)))
            self.assertFalse(r1["mixed_order_detected"])
            self.assertEqual([c["friend"] for c in sess.buckets["friend"].cards.values()], ["YAMI"])
            self.assertEqual(len(sess.buckets["friend"].stranger_keys_skipped), 1)
            self.assertFalse(sess.feed_image(make_solid_img(2, (1920, 1080)))["continuity_broken"])
            self.assertTrue(sess.is_bucket_authoritative("friend"))

        with tempfile.TemporaryDirectory() as td:
            pool_path = os.path.join(td, "note_pool.json")
            res = na.merge_visual_note_scan(
                [
                    {"actor_id": 1007, "actor_name": "闪堂", "score": 476, "rank": 6, "friend": "忘情猪脚饭", "nickname_fingerprint": "v_nick_1111222233334444", "borrow_sources": ["guild"]},
                    {"actor_id": 1007, "actor_name": "闪堂", "score": 475, "rank": 6, "friend": "小小的假假寒", "nickname_fingerprint": "v_nick_1111222233334445", "borrow_sources": ["guild"]},
                ],
                bucket="guild", pool_file=pool_path,
            )
            self.assertTrue(res["ok"])
            with open(pool_path, "r", encoding="utf-8") as f:
                self.assertEqual(sorted(v["friend"] for v in json.load(f)["borrowed_notes"].values()), ["小小的假假寒", "忘情猪脚饭"])

        sess_v = nvs.NoteVisualScanSession(avatar_matcher=self.matcher)
        votes = [
            make_mock_frame([{"actor_id": 1007, "actor_name": "闪堂", "score": 476, "rank": 6, "border_rank": 6, "confidence": 0.85, "friend": "忘情猪脚饭", "row": 0, "col": 0}], view_type="formation_train_note_select_view", bucket="guild", full_screen_capacity=4),
            make_mock_frame([{"actor_id": 1007, "actor_name": "闪堂", "score": 476, "rank": 6, "border_rank": 6, "confidence": 0.86, "friend": "忘情猪脚饭", "row": 0, "col": 0}], view_type="formation_train_note_select_view", bucket="guild", full_screen_capacity=4),
            make_mock_frame([{"actor_id": 1009, "actor_name": "克拉丽丝", "score": 476, "rank": 6, "border_rank": 6, "confidence": 0.68, "friend": "忘情猪脚饭", "row": 0, "col": 0}], view_type="formation_train_note_select_view", bucket="guild", full_screen_capacity=4),
        ]
        with mock.patch.object(nvs, "scan_note_frame", side_effect=votes):
            for i in range(3):
                sess_v.feed_image(make_solid_img(i + 10, (1920, 1080)))
            cards_g = sess_v.snapshot_bucket_cards("guild")
            self.assertEqual(len(cards_g), 1)
            self.assertEqual(cards_g[0]["actor_id"], 1007)
            self.assertNotIn("_votes", cards_g[0])

    def test_tab_switch_resets_unfinished_bucket_and_locks_green_bucket(self):
        """先停协会半途 -> 切好友扫完亮绿 -> 切回协会顶部零假断层干净起跑；误切回已亮绿桶自动锁绿不打黄。"""
        sess = nvs.NoteVisualScanSession(avatar_matcher=self.matcher, boundary_confirm_frames=1)
        im_seq = [make_solid_img(i, (1920, 1080)) for i in range(6)]
        frames = [
            make_mock_frame([
                {"actor_id": 1020, "actor_name": "佐久间", "score": 609, "rank": 7, "border_rank": 7, "confidence": 0.9, "friend": "蔡某", "row": 0, "col": 0},
                {"actor_id": 1002, "actor_name": "龙宫寺", "score": 577, "rank": 7, "border_rank": 7, "confidence": 0.9, "friend": "邻座阿杜", "row": 0, "col": 1},
            ], view_type="formation_train_note_select_view", bucket="guild", full_screen_capacity=4, clipped_slots=2),
            make_mock_frame([
                {"actor_id": 1013, "actor_name": "百目鬼", "score": 717, "rank": 7, "border_rank": 7, "confidence": 0.9, "friend": "风波糖藕鱼", "row": 0, "col": 0},
                {"actor_id": 1030, "actor_name": "真崎", "score": 707, "rank": 7, "border_rank": 7, "confidence": 0.9, "friend": "不解语", "row": 0, "col": 1},
            ], view_type="formation_train_note_select_view", bucket="friend", full_screen_capacity=4, clipped_slots=2),
            make_mock_frame([
                {"actor_id": 1030, "actor_name": "真崎", "score": 707, "rank": 7, "border_rank": 7, "confidence": 0.9, "friend": "不解语", "row": 0, "col": 0},
                {"actor_id": 1007, "actor_name": "闪堂", "score": 320, "rank": 5, "border_rank": 5, "confidence": 0.9, "friend": "金卡好友", "row": 0, "col": 1},
            ], view_type="formation_train_note_select_view", bucket="friend", reached_gold_boundary=True, reached_low_score_cutoff=True, full_screen_capacity=4),
            make_mock_frame([
                {"actor_id": 1046, "actor_name": "希雅", "score": 768, "rank": 7, "border_rank": 7, "confidence": 0.9, "friend": "一墨末末", "row": 0, "col": 0},
                {"actor_id": 1002, "actor_name": "龙宫寺", "score": 756, "rank": 7, "border_rank": 7, "confidence": 0.9, "friend": "长亭晚雨初歇", "row": 0, "col": 1},
            ], view_type="formation_train_note_select_view", bucket="guild", full_screen_capacity=4, clipped_slots=2),
            make_mock_frame([
                {"actor_id": 1002, "actor_name": "龙宫寺", "score": 756, "rank": 7, "border_rank": 7, "confidence": 0.9, "friend": "长亭晚雨初歇", "row": 0, "col": 0},
                {"actor_id": 1020, "actor_name": "佐久间", "score": 221, "rank": 4, "border_rank": 4, "confidence": 0.9, "friend": "抽象艺术", "row": 0, "col": 1},
            ], view_type="formation_train_note_select_view", bucket="guild", reached_gold_boundary=True, reached_low_score_cutoff=True, full_screen_capacity=4),
            make_mock_frame([
                {"actor_id": 1013, "actor_name": "百目鬼", "score": 717, "rank": 7, "border_rank": 7, "confidence": 0.9, "friend": "风波糖藕鱼", "row": 0, "col": 0},
            ], view_type="formation_train_note_select_view", bucket="friend", full_screen_capacity=4),
        ]
        with mock.patch.object(nvs, "scan_note_frame", side_effect=frames):
            for i in range(3):
                sess.feed_image(im_seq[i])
            self.assertTrue(sess.is_bucket_authoritative("friend"))

            r4 = sess.feed_image(im_seq[3])
            self.assertFalse(r4["continuity_broken"])
            self.assertEqual(sorted(c["friend"] for c in sess.buckets["guild"].cards.values()), ["一墨末末", "长亭晚雨初歇"])

            self.assertFalse(sess.feed_image(im_seq[4])["continuity_broken"])
            self.assertTrue(sess.is_bucket_authoritative("guild"))

            r6 = sess.feed_image(im_seq[5])
            self.assertTrue(r6.get("bucket_locked_green"))
            self.assertFalse(r6["continuity_broken"])
            self.assertTrue(sess.is_bucket_authoritative("friend"))
            self.assertEqual(len(sess.buckets["friend"].cards), 2)

    def test_min_rank_toggle_modes_only_rainbow_default_and_with_gold(self):
        """仅彩 / 彩红 / 彩红金三档跟拍边界与 HUD 浮条联动校验。"""
        sess_rb = nvs.NoteVisualScanSession(
            min_rank=7, include_gold_for_newbie=False, boundary_confirm_frames=1,
            mixed_order_confirm_frames=1, debounce_ghost_cards=False, async_ocr=False,
        )
        f_rb = make_mock_frame([
            {"actor_id": 1030, "actor_name": "真崎", "score": 650, "rank": 7, "border_rank": 7, "confidence": 0.95, "row": 0, "col": 0},
            {"actor_id": 1011, "actor_name": "羽田", "score": 430, "rank": 6, "border_rank": 6, "confidence": 0.95, "row": 0, "col": 1},
        ], layout_mode="classic")
        with mock.patch.object(nvs, "scan_note_frame", return_value=f_rb):
            self.assertTrue(sess_rb.feed_image(make_solid_img(1), force=True)["valid"])
        self.assertTrue(sess_rb.is_bucket_authoritative("own"))
        self.assertEqual((len(sess_rb.buckets["own"].cards), sess_rb.total_tier_counts()["rainbow"], sess_rb.total_tier_counts()["red"]), (1, 1, 0))
        self.assertIn("仅彩", sess_rb.get_three_lights_status()["own"]["state_text"])

        sess_gold = nvs.NoteVisualScanSession(
            min_rank=5, include_gold_for_newbie=False, boundary_confirm_frames=1,
            mixed_order_confirm_frames=1, debounce_ghost_cards=False, async_ocr=False,
        )
        f_gold = make_mock_frame([
            {"actor_id": 1030, "actor_name": "真崎", "score": 650, "rank": 7, "border_rank": 7, "confidence": 0.95, "row": 0, "col": 0},
            {"actor_id": 1011, "actor_name": "羽田", "score": 430, "rank": 6, "border_rank": 6, "confidence": 0.95, "row": 0, "col": 1},
            {"actor_id": 1007, "actor_name": "闪堂", "score": 320, "rank": 5, "border_rank": 5, "confidence": 0.95, "row": 0, "col": 2},
        ], layout_mode="classic", reached_gold_boundary=True, reached_low_score_cutoff=True)
        f_purple = make_mock_frame([
            {"actor_id": 1007, "actor_name": "闪堂", "score": 320, "rank": 5, "border_rank": 5, "confidence": 0.95, "row": 0, "col": 0},
            {"actor_id": 1001, "actor_name": "澪奈", "score": 210, "rank": 4, "border_rank": 4, "confidence": 0.95, "row": 0, "col": 1},
        ], layout_mode="classic", reached_gold_boundary=True, reached_low_score_cutoff=True)
        with mock.patch.object(nvs, "scan_note_frame", return_value=f_gold):
            sess_gold.feed_image(make_solid_img(2), force=True)
        self.assertFalse(sess_gold.is_bucket_authoritative("own"))
        self.assertEqual(sess_gold.total_tier_counts()["gold"], 1)
        with mock.patch.object(nvs, "scan_note_frame", return_value=f_purple):
            sess_gold.feed_image(make_solid_img(3), force=True)
        self.assertTrue(sess_gold.is_bucket_authoritative("own"))
        self.assertEqual(len(sess_gold.buckets["own"].cards), 3)
        self.assertIn("彩+红+金", sess_gold.get_three_lights_status()["own"]["state_text"])

        b7 = hud_badges.build_live_scan_badge_specs({"kind": "note", "active": True, "phase_state": "scanning", "min_rank": 7, "rainbow_count": 3, "red_count": 0, "gold_count": 0, "total_cards": 3})[0]
        self.assertEqual(b7["left"], "跟拍仅彩")
        self.assertIn("露红卡", b7["right"])
        b5 = hud_badges.build_live_scan_badge_specs({"kind": "note", "active": True, "phase_state": "scanning", "min_rank": 5, "rainbow_count": 3, "red_count": 2, "gold_count": 1, "total_cards": 6})[0]
        self.assertEqual(b5["left"], "彩红金")
        self.assertIn("露紫卡", b5["right"])


class TestSingleTruthWatermarkAndPruning(unittest.TestCase):
    """验证单一真值时间水印防复活、新视觉胜旧日志、失效手动覆盖自动断根。"""

    def test_log_rescan_never_resurrects_visual_pruned_notes_or_manual_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            pool_file = os.path.join(tmp, "note_pool.json")
            ov_file = os.path.join(tmp, "note_overrides.json")
            docs_dir = os.path.join(tmp, "Documents")
            log_dir = os.path.join(docs_dir, "Logs")
            os.makedirs(log_dir, exist_ok=True)

            old_ts = time.time() - 3600.0
            tm_old = time.localtime(old_ts)
            ts_prefix = time.strftime("[%m-%d %H:%M:%S]", tm_old)
            log_path = os.path.join(log_dir, time.strftime("%m_%d___%H_%M_%S___log.txt", tm_old))
            log_text = (
                f"{ts_prefix} [EDU_MODEL] borrow_note_info = {{\n"
                f'  abbr_info = {{ eid = 111, nick_name = "已删好友" }},\n'
                f"  eid = 111, is_friend = true,\n"
                f"  note_data = {{ entry = {{ [1] = {{ entry_id = 1, entry_star_id = 1, entry_type = 1, entry_value = {{ property_id = 101, property_value = 60 }} }} }}, entry_num = 10, initactor_id = 1007, is_locked = false, mark_type = 0, note_id = 800001, note_rank = 7, note_score = 620 }}\n"
                f"}}\nedu_note_list = {{}}\n"
                f"{ts_prefix} [EDU_MODEL] borrow_note_info = {{\n"
                f'  abbr_info = {{ eid = 222, nick_name = "换卡大佬" }},\n'
                f"  eid = 222, is_friend = true,\n"
                f"  note_data = {{ entry = {{ [1] = {{ entry_id = 1, entry_star_id = 1, entry_type = 1, entry_value = {{ property_id = 101, property_value = 70 }} }} }}, entry_num = 12, initactor_id = 1002, is_locked = false, mark_type = 0, note_id = 800002, note_rank = 7, note_score = 650 }}\n"
                f"}}\nedu_note_list = {{}}\n"
                f"{ts_prefix} [EDU_MODEL] own_bag = {{\n"
                f"  note_data = {{ entry = {{ [1] = {{ entry_id = 1, entry_star_id = 2, entry_type = 1, entry_value = {{ property_id = 101, property_value = 66 }} }} }}, entry_num = 12, initactor_id = 1030, is_locked = true, mark_type = 0, note_id = 700001, note_rank = 7, note_score = 640 }},\n"
                f"  note_data = {{ entry = {{ [1] = {{ entry_id = 1, entry_star_id = 1, entry_type = 1, entry_value = {{ property_id = 102, property_value = 40 }} }} }}, entry_num = 8, initactor_id = 1015, is_locked = false, mark_type = 0, note_id = 700002, note_rank = 5, note_score = 310 }}\n"
                f"}}\n"
            )
            with open(log_path, "w", encoding="utf-8") as f:
                f.write(log_text)
            os.utime(log_path, (old_ts, old_ts))

            with open(ov_file, "w", encoding="utf-8") as f:
                json.dump({
                    "archived_own_note_ids": [],
                    "archived_borrow_note_ids": [],
                    "manual_borrow_overrides": {
                        "900000000001033": {
                            "note_id": 900000000001033, "actor_id": 1033, "actor_name": "卧云",
                            "rank": 6, "score": 479, "friend": "Sinlem", "last_seen": "manual_confirmed",
                            "borrow_sources": ["friend"],
                        }
                    },
                }, f, ensure_ascii=False)

            orig_pool, orig_ov = na.NOTE_POOL_CACHE_FILE, na.NOTE_OVERRIDES_FILE
            try:
                na.NOTE_POOL_CACHE_FILE = pool_file
                na.NOTE_OVERRIDES_FILE = ov_file
                chars, _, _, entries_cat = na.load_static_db()

                p0 = na.sync_note_and_actor_pool(chars, entries_cat, docs_dir=docs_dir, log_dir=log_dir, force_rescan=True)
                for nid in ("700001", "700002"):
                    self.assertIn(nid, p0["own_notes"])
                for nid in ("800001", "800002", "900000000001033"):
                    self.assertIn(nid, p0["borrowed_notes"])

                r_own = na.merge_visual_note_scan(
                    [{"actor_id": 1030, "score": 640, "rank": 7}],
                    bucket="own", authoritative_sweep=True, pool_file=pool_file,
                )
                r_fr = na.merge_visual_note_scan(
                    [{"actor_id": 1046, "score": 710, "rank": 7, "friend": "换卡大佬", "borrow_sources": ["friend"]}],
                    bucket="friend", authoritative_sweep=True, pool_file=pool_file,
                )
                self.assertIn("700002", r_own["removed"])
                self.assertIn("800001", r_fr["soft_archived"])
                self.assertIn("900000000001033", r_fr["soft_archived"])

                with open(ov_file, "r", encoding="utf-8") as f:
                    ov_after = json.load(f)
                self.assertNotIn("900000000001033", ov_after.get("manual_borrow_overrides") or {})
                self.assertTrue(ov_after["_lww_meta"]["manual_borrow"]["900000000001033"]["_deleted"])

                p_after = na.sync_note_and_actor_pool(chars, entries_cat, docs_dir=docs_dir, log_dir=log_dir, force_rescan=True)
                self.assertEqual(set(p_after["own_notes"].keys()), {"700001"})
                for nid in ("800001", "800002", "900000000001033"):
                    self.assertNotIn(nid, p_after["borrowed_notes"])
                self.assertTrue(
                    any(n["friend"] == "换卡大佬" and n["actor_id"] == 1046 and n["score"] == 710 for n in p_after["borrowed_notes"].values())
                )

                new_ts = time.time() + 60.0
                tm_new = time.localtime(new_ts)
                ts_new_prefix = time.strftime("[%m-%d %H:%M:%S]", tm_new)
                new_log_path = os.path.join(log_dir, time.strftime("%m_%d___%H_%M_%S___log.txt", tm_new))
                with open(new_log_path, "w", encoding="utf-8") as f:
                    f.write(
                        f"{ts_new_prefix} [EDU_MODEL] own_bag = {{\n"
                        f"  note_data = {{ entry = {{ [1] = {{ entry_id = 1, entry_star_id = 3, entry_type = 1, entry_value = {{ property_id = 101, property_value = 80 }} }} }}, entry_num = 14, initactor_id = 1046, is_locked = true, mark_type = 0, note_id = 700003, note_rank = 7, note_score = 720 }}\n"
                        f"}}\n"
                    )
                os.utime(new_log_path, (new_ts, new_ts))
                p_new = na.sync_note_and_actor_pool(chars, entries_cat, docs_dir=docs_dir, log_dir=log_dir, force_rescan=False)
                self.assertIn("700001", p_new["own_notes"])
                self.assertIn("700003", p_new["own_notes"])
                self.assertNotIn("700002", p_new["own_notes"])
            finally:
                na.NOTE_POOL_CACHE_FILE = orig_pool
                na.NOTE_OVERRIDES_FILE = orig_ov


class TestIssue38RegressionGuards(unittest.TestCase):
    """Issue #38 专项回归防线：队列优先级、模糊帧重试、静止防误停、指纹强绑隔离、HUD 掩码与诊断。"""

    @classmethod
    def setUpClass(cls):
        cls.matcher = nvs.get_default_avatar_matcher()
        cls.matcher.ensure_loaded()

    def test_async_ocr_priority_nick_before_stats_and_blurry_retry(self):
        """PriorityQueue 下 nick 优先于排队的 stats；首帧模糊失败后清晰帧可限次重试转正（最多 3 次）。"""
        import threading

        # 1) 验证 nick 优先级高于 stats
        gate = threading.Event()
        order: list[str] = []

        def _ordered_ocr(im, _lang=None):
            w, _h = im.size
            if w == 121:
                order.append("nick")
                return {"ok": True, "text": "九曜", "lines": ["九曜"]}
            return {"ok": True, "text": "体能+70", "lines": ["体能+70"]}

        def _fake_front_stats(*_a, **_kw):
            gate.wait(timeout=2.0)
            order.append("stats")
            return {"stat_bonuses": {"104": 70}, "cap_bonuses": {}, "stat_ids": [104], "cap_ids": [], "position_sticker": "", "special_entries": []}

        sess_p = nvs.NoteVisualScanSession(
            avatar_matcher=self.matcher,
            ocr_engine=local_ocr.LocalOcrEngine(backend=_ordered_ocr),
            async_ocr=True,
        )
        try:
            row1 = Image.new("RGB", (160, 28), (255, 255, 255))
            nick_img = Image.new("RGB", (121, 28), (255, 255, 255))
            with mock.patch.object(nvs, "read_real_card_front_stats", side_effect=_fake_front_stats):
                # 先投递 3 个 stats（第 1 个被 worker 立即取出并阻塞在 gate，第 2/3 个留在队列），再投递 1 个 nick
                for idx in range(3):
                    c_st = {"actor_id": 1001 + idx, "score": 600 + idx, "rank": 7, "_stat_crops": (row1, None, None, None)}
                    sess_p.buckets["own"].cards[f"own:{1001 + idx}:{600 + idx}"] = {"actor_id": 1001 + idx, "score": 600 + idx, "rank": 7}
                    sess_p._enqueue_async_ocr("own", f"own:{1001 + idx}:{600 + idx}", c_st)
                time.sleep(0.05)
                fp = "v_nick_1122334455667788"
                c_nk = {"actor_id": 1029, "score": 475, "rank": 7, "friend": fp, "nickname_fingerprint": fp, "_nick_crop": nick_img}
                sess_p.buckets["friend"].cards[f"friend:{fp}:1029:475"] = {
                    "actor_id": 1029, "score": 475, "rank": 7, "friend": fp, "nickname_fingerprint": fp, "nickname_is_fallback": True
                }
                sess_p._enqueue_async_ocr("friend", f"friend:{fp}:1029:475", c_nk)
                gate.set()
                sess_p.flush_async_ocr(timeout=3.0)

            self.assertIn("nick", order)
            # 第 1 个 stats 已在 worker 跑，排队的第 2、3 个 stats 必须排在 nick 之后
            self.assertLess(order.index("nick"), len(order) - 1)
            self.assertEqual([c["friend"] for c in sess_p.buckets["friend"].cards.values()], ["九曜"])
        finally:
            gate.set()
            sess_p.close()
            # 验证重复调用 close() 幂等且绝不触发 PriorityQueue 同序 NoneType 比较异常
            sess_p.close()

        # 2) 首帧模糊 OCR 返回空 -> 第 2 帧清晰重投成功转正；连续失败 3 次后停止重试
        attempts_ok = {"n": 0}

        def _flaky_ocr(_im, _lang=None):
            attempts_ok["n"] += 1
            if attempts_ok["n"] == 1:
                return {"ok": False, "text": "", "lines": [], "error": "blurry_empty"}
            return {"ok": True, "text": "风波糖藕鱼", "lines": ["风波糖藕鱼"]}

        sess_r = nvs.NoteVisualScanSession(
            avatar_matcher=self.matcher,
            ocr_engine=local_ocr.LocalOcrEngine(backend=_flaky_ocr),
            async_ocr=True,
        )
        try:
            fp_r = "v_nick_737373237c40c000"
            nc1 = Image.new("RGB", (140, 30), (240, 240, 240))
            nc2 = Image.new("RGB", (140, 30), (255, 255, 255))
            f1 = make_mock_frame([{
                "actor_id": 1029, "actor_name": "羽濑川", "score": 475, "rank": 7, "border_rank": 7,
                "confidence": 0.9, "friend": fp_r, "nickname_fingerprint": fp_r,
                "nickname_is_fallback": True, "_nick_crop": nc1, "row": 0, "col": 0,
            }], view_type="formation_train_note_select_view", bucket="friend", full_screen_capacity=4)
            f2 = make_mock_frame([{
                "actor_id": 1029, "actor_name": "羽濑川", "score": 475, "rank": 7, "border_rank": 7,
                "confidence": 0.92, "friend": fp_r, "nickname_fingerprint": fp_r,
                "nickname_is_fallback": True, "_nick_crop": nc2, "row": 0, "col": 0,
            }], view_type="formation_train_note_select_view", bucket="friend", full_screen_capacity=4)
            with mock.patch.object(nvs, "scan_note_frame", side_effect=[f1, f2]):
                sess_r.feed_image(make_solid_img(10, (1920, 1080)))
                sess_r.flush_async_ocr(timeout=2.0)
                self.assertEqual([c["friend"] for c in sess_r.buckets["friend"].cards.values()], [fp_r])
                sess_r.feed_image(make_solid_img(20, (1920, 1080)))
                sess_r.flush_async_ocr(timeout=2.0)
                self.assertEqual([c["friend"] for c in sess_r.buckets["friend"].cards.values()], ["风波糖藕鱼"])
        finally:
            sess_r.close()

        # 3) 连续失败 3 次达上限后不再无限重投
        fail_cnt = {"n": 0}

        def _always_fail(_im, _lang=None):
            fail_cnt["n"] += 1
            return {"ok": False, "text": "", "lines": [], "error": "empty"}

        sess_cap = nvs.NoteVisualScanSession(
            avatar_matcher=self.matcher,
            ocr_engine=local_ocr.LocalOcrEngine(backend=_always_fail),
            async_ocr=True,
        )
        try:
            fp_c = "v_nick_abcdef0123456789"
            nc = Image.new("RGB", (140, 30), (245, 245, 245))
            frames = [
                make_mock_frame([{
                    "actor_id": 1029, "actor_name": "羽濑川", "score": 475, "rank": 7, "border_rank": 7,
                    "confidence": 0.9, "friend": fp_c, "nickname_fingerprint": fp_c,
                    "nickname_is_fallback": True, "_nick_crop": nc, "row": 0, "col": 0,
                }], view_type="formation_train_note_select_view", bucket="friend", full_screen_capacity=4)
                for _ in range(5)
            ]
            with mock.patch.object(nvs, "scan_note_frame", side_effect=frames):
                for idx in range(5):
                    sess_cap.feed_image(make_solid_img(30 + idx * 10, (1920, 1080)))
                    sess_cap.flush_async_ocr(timeout=2.0)
            self.assertEqual(fail_cnt["n"], 3)
        finally:
            sess_cap.close()

    def test_static_frame_rescan_rejects_dirty_bottom_flag_and_confirms_true_bottom(self):
        """静止帧绝不复读上一帧脏 frame_at_bottom 锁死自动停；实机 single_screen_complete 需触底确认。"""
        c1 = {"actor_id": 1007, "actor_name": "闪堂", "score": 605, "rank": 7, "border_rank": 7, "confidence": 0.92, "row": 0, "col": 0, "bucket": "own"}
        c2 = {"actor_id": 1030, "actor_name": "真崎", "score": 520, "rank": 6, "border_rank": 6, "confidence": 0.90, "row": 0, "col": 1, "bucket": "own"}
        im = make_solid_img(5, (1920, 1080))

        # 1) 第 1 帧滚屏误报 frame_at_bottom=True -> 第 2 帧静止触发原地重扫返回 False -> streak 清零不锁死
        f_dirty_bottom = make_mock_frame([c1, c2], layout_mode="real_4line", full_screen_capacity=12)
        f_dirty_bottom["frame_at_bottom"] = True
        f_clean_not_bottom = make_mock_frame([c1, c2], layout_mode="real_4line", full_screen_capacity=12)
        f_clean_not_bottom["frame_at_bottom"] = False

        sess = nvs.NoteVisualScanSession(avatar_matcher=self.matcher, boundary_confirm_frames=2, async_ocr=False)
        with mock.patch.object(nvs, "scan_note_frame", side_effect=[f_dirty_bottom, f_clean_not_bottom]):
            sess.feed_image(im, view_type="train_note_main_view_v2")
            self.assertEqual(sess.buckets["own"].bottom_streak, 1)
            self.assertFalse(sess.buckets["own"].at_list_bottom)
            # 同一张静止图喂入 -> 穿透静态跳过重扫，澄清不是触底！
            sess.feed_image(im, view_type="train_note_main_view_v2")
            self.assertEqual(sess.buckets["own"].bottom_streak, 0)
            self.assertFalse(sess.buckets["own"].at_list_bottom)
            self.assertFalse(sess.is_bucket_authoritative("own"))

        # 2) 真触底停手：原地重扫再次返回 frame_at_bottom=True -> 正常确认触底亮绿
        f_true_bottom = make_mock_frame([c1, c2], layout_mode="real_4line", full_screen_capacity=12)
        f_true_bottom["frame_at_bottom"] = True
        sess_ok = nvs.NoteVisualScanSession(avatar_matcher=self.matcher, boundary_confirm_frames=2, async_ocr=False)
        with mock.patch.object(nvs, "scan_note_frame", side_effect=[f_true_bottom, f_true_bottom]):
            sess_ok.feed_image(im, view_type="train_note_main_view_v2")
            self.assertFalse(sess_ok.buckets["own"].at_list_bottom)
            sess_ok.feed_image(im, view_type="train_note_main_view_v2")
            self.assertTrue(sess_ok.buckets["own"].at_list_bottom)
            self.assertTrue(sess_ok.is_bucket_authoritative("own"))

        # 3) 实机 real_4line 借用栏首帧少检出卡但 frame_at_bottom=False，严禁一帧锁绿 single_screen_complete
        f_partial_fr = make_mock_frame([
            {"actor_id": 1029, "actor_name": "羽濑川", "score": 475, "rank": 7, "border_rank": 7,
             "confidence": 0.9, "friend": "九曜", "row": 0, "col": 0},
        ], view_type="formation_train_note_select_view", bucket="friend", layout_mode="real_4line", full_screen_capacity=4)
        f_partial_fr["frame_at_bottom"] = False
        sess_fr = nvs.NoteVisualScanSession(avatar_matcher=self.matcher, async_ocr=False)
        with mock.patch.object(nvs, "scan_note_frame", return_value=f_partial_fr):
            sess_fr.feed_image(im, view_type="formation_train_note_select_view")
            self.assertFalse(sess_fr.buckets["friend"].single_screen_complete)
            self.assertFalse(sess_fr.is_bucket_authoritative("friend"))

    def test_borrow_same_actor_score_distant_fingerprints_never_cross_bind(self):
        """同 (actor_id, score) 若双方均有指纹且距离 >20 bit，会话规范化与入库均严禁强绑串人。"""
        fp_a = "v_nick_0000000000000000"
        fp_b = "v_nick_ffffffffffffffff"
        sess = nvs.NoteVisualScanSession(avatar_matcher=self.matcher, async_ocr=False)
        f1 = make_mock_frame([{
            "actor_id": 1029, "actor_name": "羽濑川", "score": 475, "rank": 7, "border_rank": 7,
            "confidence": 0.9, "friend": "张三", "nickname_fingerprint": fp_a, "nickname_is_fallback": False, "row": 0, "col": 0,
        }], view_type="formation_train_note_select_view", bucket="friend", full_screen_capacity=4)
        f2 = make_mock_frame([{
            "actor_id": 1029, "actor_name": "羽濑川", "score": 475, "rank": 7, "border_rank": 7,
            "confidence": 0.9, "friend": fp_b, "nickname_fingerprint": fp_b, "nickname_is_fallback": True, "row": 0, "col": 0,
        }], view_type="formation_train_note_select_view", bucket="friend", full_screen_capacity=4)
        with mock.patch.object(nvs, "scan_note_frame", side_effect=[f1, f2]):
            sess.feed_image(make_solid_img(1, (1920, 1080)))
            sess.feed_image(make_solid_img(2, (1920, 1080)))
        friends = {c["friend"] for c in sess.buckets["friend"].cards.values()}
        self.assertEqual(friends, {"张三", fp_b})

        with tempfile.TemporaryDirectory() as td:
            pool_file = os.path.join(td, "note_pool.json")
            with open(pool_file, "w", encoding="utf-8") as f:
                json.dump({
                    "owned_actors": [], "own_notes": {},
                    "borrowed_notes": {
                        "v_borrow_a": {
                            "note_id": "v_borrow_a", "actor_id": 1029, "actor_name": "羽濑川",
                            "rank": 7, "score": 475, "friend": "张三", "nickname_fingerprint": fp_a,
                            "precision_layer": "visual_front", "borrow_sources": ["friend"],
                        }
                    },
                    "nickname_bindings": {}, "archived_ids": [],
                }, f, ensure_ascii=False)
            na.merge_visual_note_scan(
                [{
                    "actor_id": 1029, "actor_name": "羽濑川", "score": 475, "rank": 7,
                    "friend": fp_b, "nickname_fingerprint": fp_b, "borrow_sources": ["friend"],
                }],
                bucket="friend", authoritative_sweep=False, pool_file=pool_file,
            )
            with open(pool_file, "r", encoding="utf-8") as f:
                saved = json.load(f)
            self.assertNotIn(fp_b, saved.get("nickname_bindings") or {})
            self.assertEqual(len(saved["borrowed_notes"]), 2)

    def test_hud_and_terminal_mask_v_nick_and_issue_reporter_ocr_diag(self):
        """HUD/终端绝不裸露 v_nick_*，且 issue_reporter 状态快照附带脱敏 ocr_diag 与跟拍停机原因。"""
        import dashboard_server
        import issue_reporter

        adv = {
            "character": {"id": 1012, "short_name": "望月", "show_name": "望月", "best_pos": "SG 分卫"},
            "rec_stats": [101, 106],
            "rec_stats_str": "投射/意识",
            "borrow_combos": [{
                "total_compat": 42, "rank_name": "彩", "level": 6, "learn_times": 3,
                "trig_min": 5, "trig_max": 10, "expected_triggers": 7.5, "compat_tier_note": "",
                "r1": 20, "r2": 22, "b1": 0, "b2": 0,
                "note1": {"actor_name": "真崎", "score": 520, "rank": 7, "stat_bonuses": {}, "cap_bonuses": {}, "special_entries": []},
                "note2": {
                    "actor_name": "羽濑川", "score": 475, "rank": 7,
                    "friend": "v_nick_737373237c40c000",
                    "stat_bonuses": {}, "cap_bonuses": {}, "special_entries": [],
                },
            }],
            "pure_own_combos": [],
            "scout_targets": [],
            "auto_breeders": {},
        }
        mk = na.format_character_note_advice_hud_markup(adv)
        self.assertNotIn("v_nick_", mk)
        self.assertIn("待识名", mk)
        self.assertEqual(adv["pregame_card"]["rows"][0]["friend"], "待识名")

        term = na.format_character_note_advice_terminal(adv)
        self.assertNotIn("v_nick_", term)
        self.assertIn("待识名", term)

        snap = issue_reporter.build_state_snapshot({"round": 10})
        self.assertIn("ocr_diag", snap)
        self.assertIsInstance(snap["ocr_diag"], dict)
        self.assertIn("backend", snap["ocr_diag"])
        self.assertIn("disabled_reason", snap["ocr_diag"])

        # 验证 DashboardEngine._build_note_live_snapshot 区分 auto_stop_reason 与缺语言包温和提示
        ds = dashboard_server.DashboardEngine.__new__(dashboard_server.DashboardEngine)
        ds.chars = {}
        fake_state = {
            "active": False, "finalizing": False, "min_rank": 6,
            "started_at": 100.0, "finished_at": 460.0, "valid_frames": 20,
            "auto_stopped": True, "auto_stop_reason": "timeout",
            "last_error": "", "commit_result": {"ok": True},
            "session": None,
            "status": {
                "counts": {"own": 12, "friend": 5, "guild": 0},
                "tier_counts": {"rainbow": 10, "red": 7, "gold": 0},
                "three_lights": {},
                "detail_updates_count": 0,
            },
        }
        with mock.patch.object(local_ocr, "get_ocr_diagnostics", return_value={"language_unavailable": True}):
            out = ds._build_note_live_snapshot(fake_state)
        self.assertEqual(out["auto_stop_reason"], "timeout")
        self.assertTrue(out["ocr_language_unavailable"])
        self.assertIn("时长上限", out["phase_hint"])
        self.assertIn("语言包", out["phase_hint"])

    def test_guild_switch_empty_qualifying_sweep_and_no_stale_tag_resurrection(self):
        """Issue #70 回归：换协会后 0 达标卡权威核销清旧协会，且重扫旧日志不复活 guild 标签。"""
        with tempfile.TemporaryDirectory() as td:
            pool_path = os.path.join(td, "note_pool.json")
            log_dir = os.path.join(td, "Logs")
            os.makedirs(log_dir, exist_ok=True)
            now_ts = time.time()
            old_ts = now_ts - 7200.0
            init_pool = {
                "owned_actors": [1007],
                "own_notes": {},
                "borrowed_notes": {
                    "v_borrow_old_g1": {
                        "note_id": "v_borrow_old_g1", "actor_id": 1007, "actor_name": "闪堂",
                        "rank": 7, "score": 650, "friend": "旧协会佬A",
                        "borrow_sources": ["guild"], "precision_layer": "visual_front",
                        "visual_seen_at": old_ts,
                    },
                    "888001": {
                        "note_id": 888001, "actor_id": 1010, "actor_name": "樱井",
                        "rank": 7, "score": 635, "friend": "旧协会日志佬B",
                        "borrow_sources": ["guild"], "precision_layer": "log_gt",
                        "log_seen_at": old_ts, "visual_seen_at": old_ts,
                    },
                    "888002": {
                        "note_id": 888002, "actor_id": 1002, "actor_name": "希雅",
                        "rank": 7, "score": 660, "friend": "双栖好友C",
                        "borrow_sources": ["friend", "guild"], "precision_layer": "log_gt",
                        "log_seen_at": old_ts, "visual_seen_at": old_ts,
                    },
                    "v_borrow_fr_only": {
                        "note_id": "v_borrow_fr_only", "actor_id": 1021, "actor_name": "千圣",
                        "rank": 7, "score": 610, "friend": "纯好友D",
                        "borrow_sources": ["friend"], "precision_layer": "visual_front",
                        "visual_seen_at": old_ts,
                    },
                },
                "bucket_sweeps": {
                    "guild": {"mtime": old_ts, "date": "2026-12-30", "count": 3},
                    "friend": {"mtime": old_ts, "date": "2026-12-30", "count": 2},
                },
                "soft_archived_borrowed": {},
            }
            with open(pool_path, "w", encoding="utf-8") as f:
                json.dump(init_pool, f, ensure_ascii=False)

            # 1) 换入新协会，用户开启「仅彩 (min_rank=7)」，新协会实有 2 张 6 阶红卡（0 张彩卡）
            sess = nvs.NoteVisualScanSession(
                avatar_matcher=self.matcher,
                min_rank=7,
                boundary_confirm_frames=2,
                mixed_order_confirm_frames=2,
                async_ocr=False,
            )
            f_new_guild_red = make_mock_frame(
                [
                    {
                        "actor_id": 1004, "actor_name": "和泉", "score": 460, "rank": 6, "border_rank": 6,
                        "confidence": 0.92, "friend": "新协会成员1", "borrow_sources": ["guild"], "row": 0, "col": 0,
                    },
                    {
                        "actor_id": 1011, "actor_name": "羽田", "score": 420, "rank": 6, "border_rank": 6,
                        "confidence": 0.91, "friend": "新协会成员2", "borrow_sources": ["guild"], "row": 0, "col": 1,
                    },
                ],
                view_type="formation_train_note_select_view",
                bucket="guild",
                full_screen_capacity=4,
            )
            f_new_guild_red["reached_gold_boundary"] = True
            f_new_guild_red["frame_at_bottom"] = True
            imgs = [make_solid_img(10, (1920, 1080)), make_solid_img(11, (1920, 1080))]
            with mock.patch.object(nvs, "scan_note_frame", return_value=f_new_guild_red):
                sess.feed_image(imgs[0], force=True)
                self.assertFalse(sess.is_bucket_authoritative("guild"))
                sess.feed_image(imgs[1], force=True)
                self.assertTrue(sess.is_bucket_authoritative("guild"))
                self.assertEqual(sess.get_three_lights_status()["guild"]["light"], "green")

            commit_res = sess.commit_to_pool(pool_file=pool_path, sweep_date="2027-01-01")
            self.assertTrue(commit_res["ok"])
            self.assertTrue(commit_res["buckets"]["guild"]["authoritative_sweep"])
            after_empty = na.load_note_pool(pool_path)
            self.assertNotIn("v_borrow_old_g1", after_empty["borrowed_notes"])
            self.assertNotIn("888001", after_empty["borrowed_notes"])
            self.assertIn("888002", after_empty["borrowed_notes"])
            self.assertEqual(after_empty["borrowed_notes"]["888002"]["borrow_sources"], ["friend"])
            self.assertIn("v_borrow_fr_only", after_empty["borrowed_notes"])
            self.assertEqual(after_empty["bucket_sweeps"]["guild"]["count"], 0)
            self.assertEqual(after_empty["bucket_sweeps"]["guild"]["date"], "2027-01-01")

            # 2) 重扫早于新水印的历史旧协会日志（含 888001 纯旧协会 & 888002 双栖旧协会借用记录），
            #    888001 不可复活，且 888002 绝不可把已剥离的 guild 标签重新并回！
            old_tm = time.localtime(old_ts)
            ts_str = time.strftime("%m-%d %H:%M:%S", old_tm)
            log_path = os.path.join(log_dir, time.strftime("%m_%d___%H_%M_%S___log.txt", old_tm))
            with open(log_path, "w", encoding="utf-8") as f:
                f.write(
                    f'[{ts_str}]:[INFO] [EDU_MODEL] borrow_note_info = {{ eid = 1001, is_friend = false, name = "旧协会日志佬B", source_type = 2, '
                    f'note_data = {{ entry = {{ }}, entry_num = 8, initactor_id = 1010, is_locked = false, mark_type = 0, note_id = 888001, note_rank = 7, note_score = 635 }} }} burn_state = 0\n'
                )
                f.write(
                    f'[{ts_str}]:[INFO] [EDU_MODEL] borrow_note_info = {{ eid = 1002, is_friend = true, name = "双栖好友C", source_type = 2, '
                    f'note_data = {{ entry = {{ }}, entry_num = 9, initactor_id = 1002, is_locked = false, mark_type = 0, note_id = 888002, note_rank = 7, note_score = 660 }} }} burn_state = 0\n'
                )
            os.utime(log_path, (old_ts, old_ts))
            chars, _, _, entries_cat = na.load_static_db()
            with mock.patch.object(na, "_get_note_pool_file", return_value=pool_path), \
                 mock.patch.object(na, "_get_note_overrides_file", return_value=os.path.join(td, "ov.json")):
                synced = na.sync_note_and_actor_pool(chars, entries_cat, force_rescan=True, docs_dir=td, log_dir=log_dir)
            self.assertNotIn("888001", synced["borrowed_notes"])
            self.assertIn("888002", synced["borrowed_notes"])
            self.assertEqual(synced["borrowed_notes"]["888002"]["borrow_sources"], ["friend"])

    def test_high_speed_pipeline_keyframe_sampling_and_odometry_chain_bridge(self):
        """22 FPS 高速异步关键帧流水线：平滑快滚光流接力不断层、停手/停止排空尾帧、真跳屏严格报断层并给短分界卡。"""
        import random

        rng = random.Random(20270101)
        # 构造一张高 1800px 的高纹理模拟滚动列表长图（纯 RGB 纹理，杜绝纯色 std<6）
        canvas_w, canvas_h = 1920, 1800
        full_canvas = Image.new("RGB", (canvas_w, canvas_h), (242, 245, 250))
        # 在右侧选笔记视口区绘制丰富色彩块，保证每 100px 位移的 RGB_NCC > 0.95
        from PIL import ImageDraw
        draw = ImageDraw.Draw(full_canvas)
        for y in range(180, canvas_h - 40, 36):
            for x in range(1220, 1890, 56):
                col = (rng.randint(35, 235), rng.randint(35, 235), rng.randint(35, 235))
                draw.rectangle((x, y, x + 48, y + 28), fill=col)

        def _crop_view(scroll_y: int):
            im = Image.new("RGB", (1920, 1080), (240, 244, 249))
            # 选笔记右栏高亮 Tab 胶囊（好友栏亮蓝）
            sub = full_canvas.crop((1180, scroll_y, 1920, scroll_y + 760))
            im.paste(sub, (1180, 180))
            return im

        # 模拟玩家快速顺滑往下滚：每 45ms 滚 90px（2000px/s！），共滚 6 步 = 540px（超过单帧 490px 上限！）再停手 2 帧
        scroll_ys = [0, 90, 180, 270, 360, 450, 540, 540, 540]
        frames = [_crop_view(sy) for sy in scroll_ys]
        frame_idx = {"i": 0}

        def _capture_seq():
            idx = min(frame_idx["i"], len(frames) - 1)
            frame_idx["i"] += 1
            return frames[idx]

        # 按滚动位置返回不同行的 4 张好友卡（0~270px 与 540px 之间完全没有卡片重叠，全靠光流/关键帧衔接）
        call_cards_seq = [
            make_mock_frame([
                {"actor_id": 1001, "actor_name": "白神", "score": 655, "rank": 7, "border_rank": 7, "confidence": 0.94, "friend": "大佬A", "borrow_sources": ["friend"], "row": 0, "col": 0},
                {"actor_id": 1002, "actor_name": "希雅", "score": 640, "rank": 7, "border_rank": 7, "confidence": 0.93, "friend": "大佬B", "borrow_sources": ["friend"], "row": 1, "col": 0},
            ], view_type="formation_train_note_select_view", bucket="friend", full_screen_capacity=4, layout_mode="real_4line"),
            make_mock_frame([
                {"actor_id": 1002, "actor_name": "希雅", "score": 640, "rank": 7, "border_rank": 7, "confidence": 0.93, "friend": "大佬B", "borrow_sources": ["friend"], "row": 0, "col": 0},
                {"actor_id": 1003, "actor_name": "玲央", "score": 632, "rank": 7, "border_rank": 7, "confidence": 0.92, "friend": "大佬C", "borrow_sources": ["friend"], "row": 1, "col": 0},
            ], view_type="formation_train_note_select_view", bucket="friend", full_screen_capacity=4, layout_mode="real_4line"),
            make_mock_frame([
                {"actor_id": 1004, "actor_name": "和泉", "score": 620, "rank": 7, "border_rank": 7, "confidence": 0.92, "friend": "大佬D", "borrow_sources": ["friend"], "row": 0, "col": 0},
                {"actor_id": 1005, "actor_name": "真崎", "score": 610, "rank": 7, "border_rank": 7, "confidence": 0.91, "friend": "大佬E", "borrow_sources": ["friend"], "row": 1, "col": 0},
            ], view_type="formation_train_note_select_view", bucket="friend", full_screen_capacity=4, layout_mode="real_4line"),
        ]
        scan_call = {"k": 0}

        def _fake_scan(norm, **_kw):
            idx = min(scan_call["k"], len(call_cards_seq) - 1)
            scan_call["k"] += 1
            return call_cards_seq[idx]

        sess = nvs.NoteVisualScanSession(avatar_matcher=self.matcher, async_ocr=False)
        with mock.patch.object(nvs, "scan_note_frame", side_effect=_fake_scan), \
             mock.patch("note_scan_session.detect_formation_tab", return_value="friend"):
            pipe = nvs.HighSpeedNoteScanPipeline(
                sess,
                _capture_seq,
                capture_interval_sec=0.015,
                max_duration_sec=10.0,
            )
            pipe.start()
            # 等所有 9 帧被抓完且消费完
            t_wait = time.monotonic() + 2.5
            while time.monotonic() < t_wait and frame_idx["i"] < len(frames) + 2:
                time.sleep(0.02)
            pipe.stop_and_drain(drain=True, timeout=2.0)

        snap = sess.status_snapshot()
        self.assertFalse(snap["continuity_broken"], f"平滑高速滚屏不应报断层: {snap}")
        self.assertGreaterEqual(snap["counts"]["friend"], 4)

        # 验证真实大幅跳屏（无光流接力、无卡片重叠）仍严格触发断层并给出短分界卡白神655↔和泉620
        sess_jump = nvs.NoteVisualScanSession(avatar_matcher=self.matcher, async_ocr=False)
        f_top = call_cards_seq[0]
        f_far = call_cards_seq[2]
        img_a = _crop_view(0)
        img_z = _crop_view(980)  # 瞬移近 1000px，零像素重叠
        with mock.patch.object(nvs, "scan_note_frame", side_effect=[f_top, f_far]):
            sess_jump.feed_image(img_a, force=True)
            r_jump = sess_jump.feed_image(img_z, force=True)
        self.assertTrue(r_jump["continuity_broken"])
        self.assertFalse(sess_jump.is_bucket_authoritative("friend"))
        gap_short = sess_jump.status_snapshot().get("continuity_gap_short") or ""
        self.assertIn("↔", gap_short)
        self.assertIn("希雅640", gap_short)
        self.assertIn("和泉620", gap_short)

    def test_blurry_zero_card_frame_preserves_viewport_anchor(self):
        """滚动途中偶发 1 帧运动模糊 0 卡过渡帧时，保留上一清晰锚点不被覆盖，下一清晰帧仍可无缝衔接。"""
        import random
        from PIL import ImageDraw

        rng = random.Random(20270102)
        canvas = Image.new("RGB", (1920, 1500), (242, 245, 250))
        draw = ImageDraw.Draw(canvas)
        for y in range(180, 1460, 32):
            for x in range(1220, 1890, 52):
                draw.rectangle((x, y, x + 44, y + 24), fill=(rng.randint(30, 230), rng.randint(30, 230), rng.randint(30, 230)))

        def _crop_v(sy: int):
            im = Image.new("RGB", (1920, 1080), (240, 244, 249))
            im.paste(canvas.crop((1180, sy, 1920, sy + 760)), (1180, 180))
            return im

        im1 = _crop_v(0)
        im_blur = make_solid_img(180, (1920, 1080))  # 模拟运动糊/白屏过渡帧（0 卡）
        im2 = _crop_v(260)  # 仅距 im1 260px，与 im1 像素强连续

        f1 = make_mock_frame([
            {"actor_id": 1001, "actor_name": "白神", "score": 655, "rank": 7, "border_rank": 7, "confidence": 0.94, "friend": "A", "borrow_sources": ["friend"], "row": 0, "col": 0},
        ], view_type="formation_train_note_select_view", bucket="friend", full_screen_capacity=4, layout_mode="real_4line")
        f_blur = make_mock_frame([], view_type="formation_train_note_select_view", bucket="friend", full_screen_capacity=4, layout_mode="real_4line")
        f2 = make_mock_frame([
            {"actor_id": 1002, "actor_name": "希雅", "score": 629, "rank": 7, "border_rank": 7, "confidence": 0.93, "friend": "B", "borrow_sources": ["friend"], "row": 0, "col": 0},
        ], view_type="formation_train_note_select_view", bucket="friend", full_screen_capacity=4, layout_mode="real_4line")

        sess = nvs.NoteVisualScanSession(avatar_matcher=self.matcher, async_ocr=False)
        with mock.patch.object(nvs, "scan_note_frame", side_effect=[f1, f_blur, f2]):
            sess.feed_image(im1, force=True)
            sess.feed_image(im_blur, force=True)
            r2 = sess.feed_image(im2, force=True)
        self.assertTrue(r2["pixel_continuous"], "清晰锚点应跨过 0 卡糊帧成功桥接")
        self.assertFalse(r2["continuity_broken"])

    def test_hud_badge_gap_short_speed_warn_and_committing_states(self):
        """验证悬浮胶囊支持断层直报分界卡名、超速黄灯预警、收尾整理态，且被动出彩仍静默。"""
        import hud_badges

        # 1) 真断层带短分界卡名
        b_gap = hud_badges.build_live_scan_badge_specs({
            "kind": "note", "active": True, "phase_state": "warn",
            "rainbow_count": 3, "red_count": 2, "total_cards": 5,
            "continuity_broken": True, "continuity_gap_short": "白神655↔希雅629",
        })
        self.assertEqual(len(b_gap), 1)
        self.assertEqual(b_gap[0]["left"], "滑太快!")
        self.assertIn("白神655↔希雅629", b_gap[0]["right"])

        # 2) 超速黄灯温和预警
        b_fast = hud_badges.build_live_scan_badge_specs({
            "kind": "note", "active": True, "phase_state": "scanning",
            "rainbow_count": 4, "red_count": 1, "total_cards": 5,
            "continuity_broken": False, "scroll_speed_warn": True,
        })
        self.assertEqual(b_fast[0]["left"], "略快微缓")
        self.assertIn("稍放缓", b_fast[0]["right"])

        # 3) 收尾整理态
        b_commit = hud_badges.build_live_scan_badge_specs({
            "kind": "note", "active": True, "phase_state": "committing",
            "rainbow_count": 6, "red_count": 4, "total_cards": 10,
        })
        self.assertEqual(b_commit[0]["left"], "整理入库")
        self.assertIn("正在整理最后几张", b_commit[0]["right"])

        # 4) 被动出彩依然严格零弹窗静默
        self.assertEqual(hud_badges.build_live_scan_badge_specs({"kind": "rainbow_capture", "active": True}), [])

    def test_numpy_hsv_hist_and_matrix_matcher_equivalence(self):
        """验证 numpy 向量化直方图与矩阵匹配和纯 Python 回退实现严格等价。"""
        import random
        import note_card_parser as ncp

        rng = random.Random(42)
        im_rgb = Image.new("RGB", (80, 80))
        im_rgb.putdata([(rng.randint(0, 255), rng.randint(0, 255), rng.randint(0, 255)) for _ in range(6400)])
        im_rgba = Image.new("RGBA", (80, 80))
        im_rgba.putdata([(rng.randint(0, 255), rng.randint(0, 255), rng.randint(0, 255), rng.choice([0, 255])) for _ in range(6400)])

        for kw, im in [
            ({"use_alpha": False, "skip_card_bg": True, "mask_tl_badge": True, "bg_border_mode": "full", "card_bg_style": "auto"}, im_rgb),
            ({"use_alpha": False, "skip_card_bg": True, "mask_tl_badge": True, "bg_border_mode": "full", "card_bg_style": "rainbow"}, im_rgb),
            ({"use_alpha": False, "skip_card_bg": True, "mask_tl_badge": True, "bg_border_mode": "full", "card_bg_style": "red"}, im_rgb),
            ({"use_alpha": False, "skip_card_bg": True, "mask_tl_badge": False, "bg_border_mode": "upper_sides", "card_bg_style": "red"}, im_rgb),
            ({"use_alpha": True, "skip_card_bg": False, "mask_tl_badge": False}, im_rgba),
        ]:
            h_np = ncp.extract_hsv_color_hist(im, **kw)
            real_import = __import__

            def _block_numpy(name, *args, **kwargs):
                if name == "numpy":
                    raise ImportError("blocked for test")
                return real_import(name, *args, **kwargs)

            with mock.patch("builtins.__import__", side_effect=_block_numpy):
                h_py = ncp.extract_hsv_color_hist(im, **kw)
            max_diff = max(abs(a - b) for a, b in zip(h_np, h_py))
            self.assertLess(max_diff, 1e-4, f"numpy vs py hist diff={max_diff} kw={kw}")


if __name__ == "__main__":
    unittest.main()
