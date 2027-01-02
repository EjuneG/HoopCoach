#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
7 阶彩笔记自动入库、传承单卡弹窗 OCR 纠偏、完赛详情秒点直录、跨帧分身去重与暗罩绿勾防吞行专项单测。
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from unittest import mock

from PIL import Image, ImageDraw

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(ROOT_DIR, "src")
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

import hud_badges  # noqa: E402
import log_mirror  # noqa: E402
import note_advisor as na  # noqa: E402
import note_card_parser as ncp  # noqa: E402
import note_visual_scanner as nvs  # noqa: E402
from _visual_test_helpers import (  # noqa: E402
    FakeAvatarMatcher,
    FakeSeqOcr,
    draw_card_border,
    find_head_path,
    make_popup_canvas,
)


class TestRainbowNoteAutoCapture(unittest.TestCase):
    """完赛结算分解 & 笔记页分解/合成「出 7 阶彩自动入库」全链路与 4 道防呆红线回归。"""

    @unittest.skipIf(
        os.environ.get("LQSN_SKIP_REAL_OCR") == "1",
        "fast mode skips real-image OCR; run with --ocr or --all",
    )
    def test_real_screenshots_trans_result_and_settlement_breakdown(self):
        """实机归档图回归：私有仓存在 `ai/inbox/assets/*.jpg` 时验证宽屏与 1080p 双解析器全字段准确。"""
        p_trans = os.path.join(ROOT_DIR, "ai", "inbox", "assets", "2026-12-01-train_note_trans_result_view.jpg")
        p_end = os.path.join(ROOT_DIR, "ai", "inbox", "assets", "2026-12-01-edu_end_note_breakdown_result.jpg")
        if not (os.path.exists(p_trans) and os.path.exists(p_end)):
            self.skipTest("public repo omits private inbox reference screenshots")

        im1 = Image.open(p_trans).crop((0, 53, 2000, 1125))
        r1 = nvs.scan_note_trans_result_frame(im1)
        self.assertTrue(r1["valid"])
        self.assertEqual(r1["view_type"], "train_note_trans_result_view")
        c1 = r1["cards"][0]
        self.assertEqual((c1["actor_id"], c1["actor_name"], c1["rank"], c1["score"]), (1042, "远野", 6, 358))
        self.assertEqual(c1["stat_bonuses"].get("102"), 61)
        self.assertEqual(c1["cap_bonuses"].get("105"), 149)
        self.assertEqual(c1.get("position_sticker"), "C★")
        self.assertEqual(c1.get("harmony_targets"), {"1021": 1, "1046": 1})

        im2 = Image.open(p_end).crop((0, 53, 2000, 1125))
        r2 = nvs.scan_edu_end_note_breakdown_frame(im2)
        self.assertTrue(r2["valid"])
        self.assertEqual(r2["view_type"], "edu_end_note_breakdown_result")
        c2 = r2["cards"][0]
        self.assertEqual((c2["actor_id"], c2["actor_name"], c2["rank"], c2["score"]), (1042, "远野", 4, 193))
        self.assertEqual(c2["stat_bonuses"].get("101"), 39)
        self.assertEqual(c2["cap_bonuses"].get("104"), 80)

    def test_upsert_visual_own_notes_four_guardrails(self):
        """校验 4 道红线：仅收 7 阶彩、不动 own 水印、绝不覆写 log_gt、详情仅补全已有自有彩、诚实处理脏标。"""
        with tempfile.TemporaryDirectory() as td:
            pool_file = os.path.join(td, "note_pool.json")
            orig_sweep_ts = 1700000100.0
            seed_pool = {
                "owned_actors": [1001, 1007],
                "own_notes": {
                    "88001": {
                        "note_id": "88001", "actor_id": 1007, "actor_name": "闪堂", "rank": 7, "score": 583,
                        "source": "log_gt", "precision_layer": "log_gt",
                        "stat_bonuses": {"101": 88}, "cap_bonuses": {"102": 160},
                        "harmony_targets": {"1046": 2}, "harmony_star": 2, "harmony_bonus": 5,
                    },
                    "v_own_keep_red": {
                        "note_id": "v_own_keep_red", "actor_id": 1042, "actor_name": "远野", "rank": 6, "score": 358,
                        "source": "visual_front", "precision_layer": "visual_front",
                    },
                },
                "borrowed_notes": {
                    "v_bor_1": {
                        "note_id": "v_bor_1", "actor_id": 1030, "actor_name": "真崎", "rank": 7, "score": 647,
                        "friend": "岚山雨", "borrow_sources": ["friend"],
                    }
                },
                "dirty_events": [
                    {"event": "edu_end_note_breakdown_view", "label": "完赛产出/分解笔记", "mtime": 1700000200.0, "log": "a.txt"},
                    {"event": "note.sc_note_decompose_info", "label": "分解笔记", "mtime": 1700000200.5, "log": "a.txt"},
                ],
                "last_authoritative_sweep_mtime": orig_sweep_ts,
                "bucket_sweeps": {"own": {"mtime": orig_sweep_ts, "date": "2026-12-01", "count": 2}},
                "archived_ids": [],
            }
            with open(pool_file, "w", encoding="utf-8") as f:
                json.dump(seed_pool, f, ensure_ascii=False)

            res = na.upsert_visual_own_notes(
                [
                    {"actor_id": 1042, "actor_name": "远野", "rank": 6, "score": 388, "stat_bonuses": {"102": 60}},
                    {"actor_id": 1042, "actor_name": "远野", "rank": 7, "score": 310},
                    {"actor_id": 1001, "actor_name": "澪奈", "rank": 7, "score": 545, "stat_bonuses": {"101": 72}, "cap_bonuses": {"105": 150}},
                    {"actor_id": 1007, "actor_name": "闪堂", "rank": 7, "score": 583, "stat_bonuses": {"101": 11}},
                ],
                detail_updates=[
                    {"actor_id": 1030, "actor_name": "真崎", "rank": 7, "score": 647, "harmony_targets": {"1046": 3}},
                    {"actor_id": 1001, "actor_name": "澪奈", "rank": 7, "score": 545, "harmony_targets": {"1002": 2}},
                ],
                only_rank_min=7,
                mark_settlement_clean=True,
                settlement_clean_ts=1700000202.0,
                pool_file=pool_file,
            )
            self.assertTrue(res["ok"])
            self.assertEqual(len(res["added"]), 1)
            self.assertEqual(res["detail_applied"], 1)

            with open(pool_file, "r", encoding="utf-8") as f:
                after = json.load(f)

            self.assertEqual(after["bucket_sweeps"]["own"]["mtime"], orig_sweep_ts)
            self.assertEqual(after["last_authoritative_sweep_mtime"], orig_sweep_ts)
            self.assertIn("v_own_keep_red", after["own_notes"])
            self.assertEqual(len(after["own_notes"]), 3)
            self.assertFalse(any(int(v.get("actor_id") or 0) == 1030 for v in after["own_notes"].values()))
            self.assertEqual(after["own_notes"]["88001"]["stat_bonuses"], {"101": 88})
            self.assertEqual(after["own_notes"]["88001"]["harmony_targets"], {"1046": 2})
            new_card = next(v for v in after["own_notes"].values() if int(v.get("actor_id") or 0) == 1001)
            self.assertEqual(new_card["harmony_targets"], {"1002": 2})
            self.assertEqual(new_card["stat_bonuses"], {"101": 72})
            self.assertEqual(after["freshness"]["state"], "verified")

            after["dirty_events"].append(
                {"event": "note.cs_compound_note", "label": "合成新笔记", "mtime": 1700000260.0, "log": "a.txt"}
            )
            fresh_after_compound = na.compute_note_freshness(after)
            self.assertEqual(fresh_after_compound["state"], "dirty")
            self.assertIn("合成新笔记", fresh_after_compound["dirty_reasons"])

    def test_auto_capture_controller_state_machine_debounce_occlusion_and_hud_toast(self):
        """校验自动抓帧控制器：日志精准触发、遮挡暂挂、连续 2 帧防抖、详情补全与借卡页防串库隔离、静默默认播报。"""
        with tempfile.TemporaryDirectory() as td:
            pool_file = os.path.join(td, "note_pool.json")
            log_file = os.path.join(td, "12_01___19_11_00___log.txt")
            with open(log_file, "w", encoding="utf-8") as f:
                f.write("[12-01 19:11:00]:[INFO] init\n")

            mirror = log_mirror.LiveLogMirror(td)
            mirror.attach_latest()
            toasts: list[dict] = []
            captured_cbs: list[dict] = []

            ctrl = nvs.RainbowNoteAutoCaptureController(
                owner="test",
                min_confirm_frames=2,
                pool_file=pool_file,
                publish_hud_fn=lambda payload, ttl: toasts.append({"payload": payload, "ttl": ttl}),
                on_captured=lambda info: captured_cbs.append(info),
                enable_threads=False,
            )

            with open(log_file, "a", encoding="utf-8") as f:
                f.write("[12-01 19:11:40]:[INFO] [UIManager] <color=cyan>OpenUIView</color> 1 true ui.view.education.edu_end.education_auto_end_reward_view\n")
                f.write("[12-01 19:11:41]:[INFO] [UIManager] <color=cyan>OpenUIView</color> 2 true ui.view.education.edu_end.edu_end_note_breakdown_view\n")
                f.write("[12-01 19:11:44]:[INFO] [NETWORK] dispatch:    note.cs_batch_note_trans_finalactors    {\n")
                f.write("[12-01 19:11:44]:[INFO] [UIManager] <color=cyan>CloseUIView</color> 3 ui.view.education.edu_end.edu_end_note_breakdown_view\n")
            acts = ctrl.handle_events(mirror.poll(), mirror_state=mirror.state)
            self.assertIn("arm_settlement", acts)
            self.assertIn("start:settlement", acts)
            self.assertTrue(ctrl.is_running())

            ctrl.handle_events([{"kind": "view_open", "name": "activity_edu_extra_pt_reward_view"}])
            self.assertTrue(ctrl.is_occluded())
            dummy_frame = Image.new("RGB", (64, 64), (20, 20, 20))
            self.assertTrue(ctrl.process_frame_once(dummy_frame, mode="settlement").get("occluded"))
            ctrl.handle_events([{"kind": "view_close", "name": "activity_edu_extra_pt_reward_view"}])
            self.assertFalse(ctrl.is_occluded())

            fake_rb = {
                "valid": True,
                "view_type": "edu_end_note_breakdown_result",
                "bucket": "own",
                "cards": [
                    {"actor_id": 1001, "actor_name": "澪奈", "rank": 7, "score": 545, "border_rank": 7, "stat_bonuses": {"101": 70}},
                ],
            }
            with mock.patch.object(nvs, "scan_note_frame", return_value=fake_rb):
                r_f1 = ctrl.process_frame_once(dummy_frame, mode="settlement")
                self.assertFalse(r_f1["done"])
                self.assertEqual(r_f1["confirmed_rainbows"], [])
                self.assertEqual(len(toasts), 0)

                r_f2 = ctrl.process_frame_once(dummy_frame, mode="settlement")
                self.assertTrue(r_f2["done"])
                self.assertEqual(len(r_f2["confirmed_rainbows"]), 1)
                self.assertEqual(len(toasts), 1)
                self.assertIn("澪奈 545", toasts[0]["payload"]["message"])

            self.assertEqual(hud_badges.build_live_scan_badge_specs(toasts[0]["payload"]), [])

            self.assertIn("start:detail_enrich", ctrl.handle_events([{"kind": "view_open", "name": "train_note_detail_view"}]))
            fake_det = {
                "valid": True,
                "view_type": "train_note_detail_view",
                "detail_note": {
                    "actor_id": 1001, "actor_name": "澪奈", "rank": 7, "score": 545,
                    "harmony_targets": {"1007": 2}, "harmony_star": 2, "harmony_bonus": 5,
                },
            }
            with mock.patch.object(nvs, "scan_note_frame", return_value=fake_det):
                self.assertTrue(ctrl.process_frame_once(dummy_frame, mode="detail_enrich")["detail_applied"])
            self.assertEqual(len(toasts), 2)
            self.assertEqual(hud_badges.build_live_scan_badge_specs(toasts[1]["payload"]), [])

            with mock.patch.object(hud_badges, "publish_live_scan_hud_state") as mock_pub:
                silent_ctrl = nvs.RainbowNoteAutoCaptureController(
                    owner="test_silent_default",
                    min_confirm_frames=2,
                    pool_file=pool_file,
                    enable_threads=False,
                )
                msg_silent = silent_ctrl._publish_toast(
                    [{"actor_id": 1001, "actor_name": "澪奈", "rank": 7, "score": 545}],
                    is_detail_enrich=False,
                )
                self.assertIn("澪奈 545", msg_silent)
                self.assertEqual(mock_pub.call_count, 0)

            ctrl.handle_events([
                {"kind": "view_close", "name": "train_note_detail_view"},
                {"kind": "view_open", "name": "formation_train_note_select_view"},
            ])
            self.assertNotIn("start:detail_enrich", ctrl.handle_events([{"kind": "view_open", "name": "train_note_detail_view"}]))
            mirror.close()

    def test_auto_capture_settlement_quick_click_detail_direct_upsert_and_resume(self):
        """完赛分解后抢先秒点详情弹窗：直录 7 阶彩+词条+免翻黄；低阶卡关后自动 resume:settlement；借卡页拦截。"""
        with tempfile.TemporaryDirectory() as td:
            pool_file = os.path.join(td, "note_pool.json")
            toasts: list[dict] = []
            captured_cbs: list[dict] = []
            ctrl = nvs.RainbowNoteAutoCaptureController(
                owner="test_quick_detail",
                min_confirm_frames=2,
                pool_file=pool_file,
                publish_hud_fn=lambda payload, ttl: toasts.append({"payload": payload, "ttl": ttl}),
                on_captured=lambda info: captured_cbs.append(info),
                enable_threads=False,
            )

            for line in (
                "[12-13 22:06:20]:[INFO] [UIManager] <color=cyan>OpenUIView</color> 1 true ui.view.education.edu_end.education_end_reward_view",
                "[12-13 22:06:23]:[INFO] [UIManager] <color=cyan>OpenUIView</color> 2 true ui.view.education.edu_end.edu_end_note_breakdown_view",
                "[12-13 22:06:25]:[INFO] [NETWORK] dispatch:    note.cs_batch_note_trans_finalactors    {",
                "[12-13 22:06:25]:[INFO] [UIManager] <color=cyan>CloseUIView</color> 3 ui.view.education.edu_end.edu_end_note_breakdown_view",
            ):
                ctrl.feed_log_line(line)
            self.assertEqual(ctrl._mode, "settlement")

            acts_gold = ctrl.handle_events([{"kind": "view_open", "name": "train_note_detail_view"}])
            self.assertIn("start:detail_enrich", acts_gold)
            self.assertTrue(ctrl.is_occluded("settlement"))
            self.assertFalse(ctrl.is_occluded("detail_enrich"))

            dummy_frame = Image.new("RGB", (64, 64), (20, 20, 20))
            fake_gold_det = {
                "valid": True,
                "view_type": "train_note_detail_view",
                "detail_note": {"actor_id": 1046, "actor_name": "希雅", "rank": 5, "score": 320},
            }
            with mock.patch.object(nvs, "scan_note_frame", return_value=fake_gold_det):
                self.assertTrue(ctrl.process_frame_once(dummy_frame, mode="detail_enrich").get("ignored_low_rank"))
                self.assertEqual(len(toasts), 0)

            acts_close_gold = ctrl.handle_events([{"kind": "view_close", "name": "train_note_detail_view"}])
            self.assertIn("stop:detail_enrich", acts_close_gold)
            self.assertIn("resume:settlement", acts_close_gold)
            self.assertEqual(ctrl._mode, "settlement")

            self.assertIn("start:detail_enrich", ctrl.handle_events([{"kind": "view_open", "name": "train_note_detail_view"}]))
            fake_rb_det = {
                "valid": True,
                "view_type": "train_note_detail_view",
                "detail_note": {
                    "actor_id": 1046, "actor_name": "希雅", "rank": 7, "score": 568, "border_rank": 7,
                    "stat_bonuses": {"102": 75}, "cap_bonuses": {"103": 152},
                    "harmony_targets": {"1001": 2}, "harmony_star": 2, "harmony_bonus": 5,
                    "position_sticker": "C★",
                },
            }
            with mock.patch.object(nvs, "scan_note_frame", return_value=fake_rb_det):
                r1 = ctrl.process_frame_once(dummy_frame, mode="detail_enrich")
                self.assertFalse(r1.get("done"))
                self.assertTrue(r1.get("direct_upsert_pending"))
                self.assertEqual(len(toasts), 0)

                r2 = ctrl.process_frame_once(dummy_frame, mode="detail_enrich")
                self.assertTrue(r2.get("done"))
                self.assertTrue(r2.get("direct_upserted"))
                self.assertTrue(r2.get("detail_applied"))
                self.assertEqual(len(toasts), 1)
                self.assertIn("希雅 568", toasts[0]["payload"]["message"])
                self.assertFalse(toasts[0]["payload"]["is_detail_enrich"])

            pool_after = na.load_note_pool(pool_file)
            self.assertGreater(float(pool_after.get("settlement_auto_captured_mtime") or 0.0), 0.0)
            saved = next(
                (v for v in (pool_after.get("own_notes") or {}).values() if int(v.get("actor_id") or 0) == 1046),
                None,
            )
            self.assertIsNotNone(saved)
            self.assertEqual(int(saved["score"]), 568)
            self.assertEqual(saved.get("harmony_targets"), {"1001": 2})
            self.assertEqual(saved.get("position_sticker"), "C★")

            acts_close_rb = ctrl.handle_events([{"kind": "view_close", "name": "train_note_detail_view"}])
            self.assertIn("stop:detail_enrich", acts_close_rb)
            self.assertNotIn("resume:settlement", acts_close_rb)

            ctrl.handle_events([
                {"kind": "view_close", "name": "education_end_reward_view"},
                {"kind": "view_open", "name": "friend_main_view_v2"},
            ])
            self.assertNotIn("start:detail_enrich", ctrl.handle_events([{"kind": "view_open", "name": "train_note_detail_view"}]))

    def test_header_top_clip_guard_and_own_cross_frame_clone_dedupe(self):
        """顶部白栏截断拦截、脏图 SHA-256 守卫、`own` 桶跨帧同指纹去重、共现保护与 `log_gt` 入库兜底。"""
        for legacy_name in ("1003_近江.png", "1004_和泉.png", "1007_闪堂.png", "1046_希雅.png"):
            self.assertFalse(
                os.path.exists(os.path.join(ncp.CARD_AVATARS_DIR, legacy_name)),
                f"早期带框脏图 {legacy_name} 应已从仓库移除",
            )
        self.assertEqual(len(ncp.LEGACY_DIRTY_CARD_AVATAR_SHA256_PREFIXES), 4)

        full_card = Image.new("RGB", (260, 290), (252, 253, 255))
        draw_card_border(full_card, 0, 0, 260, 290, 7)
        self.assertFalse(ncp._is_card_top_clipped_by_header(full_card))
        clipped_card = full_card.copy()
        clipped_card.paste(Image.new("RGB", (260, 64), (248, 251, 254)), (0, 0))
        self.assertTrue(ncp._is_card_top_clipped_by_header(clipped_card))

        with tempfile.TemporaryDirectory() as tmp:
            pool_file = os.path.join(tmp, "note_pool.json")
            sess = nvs.NoteVisualScanSession(
                min_rank=7, boundary_confirm_frames=1, mixed_order_confirm_frames=1,
                debounce_ghost_cards=False, async_ocr=False,
            )
            f1_res = {
                "valid": True, "view_type": "train_note_main_view_v2", "bucket": "own", "layout_mode": "classic",
                "reached_gold_boundary": False, "reached_low_score_cutoff": False,
                "cards": [
                    {"actor_id": 1001, "actor_name": "澪奈", "score": 545, "rank": 7, "border_rank": 7,
                     "stat_bonuses": {"104": 81}, "cap_bonuses": {"106": 148}, "position_sticker": "SF", "confidence": 0.75, "row": 0, "col": 0},
                    {"actor_id": 1030, "actor_name": "真崎", "score": 650, "rank": 7, "border_rank": 7,
                     "stat_bonuses": {"106": 87}, "cap_bonuses": {"101": 157}, "position_sticker": "PG", "confidence": 0.87, "row": 0, "col": 1},
                ],
            }
            f2_res = {
                "valid": True, "view_type": "train_note_main_view_v2", "bucket": "own", "layout_mode": "classic",
                "reached_gold_boundary": True, "reached_low_score_cutoff": True,
                "cards": [
                    {"actor_id": 1003, "actor_name": "近江", "score": 545, "rank": 7, "border_rank": 7,
                     "stat_bonuses": {"104": 81}, "cap_bonuses": {"106": 148}, "position_sticker": "", "confidence": 0.62, "row": 0, "col": 0},
                    {"actor_id": 1030, "actor_name": "真崎", "score": 650, "rank": 7, "border_rank": 7,
                     "stat_bonuses": {"106": 87}, "cap_bonuses": {"101": 157}, "position_sticker": "PG", "confidence": 0.87, "row": 0, "col": 1},
                    {"actor_id": 1011, "actor_name": "羽田", "score": 420, "rank": 6, "border_rank": 6, "confidence": 0.82, "row": 1, "col": 0},
                ],
            }
            img1 = Image.new("RGB", (64, 36), (10, 20, 30))
            img2 = Image.new("RGB", (64, 36), (80, 90, 100))
            with mock.patch.object(nvs, "scan_note_frame", side_effect=[f1_res, f2_res]):
                sess.feed_image(img1, view_type="train_note_main_view_v2")
                sess.feed_image(img2, view_type="train_note_main_view_v2")
            self.assertEqual(sorted(int(c["actor_id"]) for c in sess.snapshot_bucket_cards("own")), [1001, 1030])
            sess.commit_to_pool(pool_file=pool_file)
            self.assertEqual(len(na.load_note_pool(pool_file)["own_notes"]), 2)

            sess_co = nvs.NoteVisualScanSession(
                min_rank=7, boundary_confirm_frames=1, mixed_order_confirm_frames=1,
                debounce_ghost_cards=False, async_ocr=False,
            )
            f_co = {
                "valid": True, "view_type": "train_note_main_view_v2", "bucket": "own", "layout_mode": "classic",
                "reached_gold_boundary": True, "reached_low_score_cutoff": True,
                "cards": [
                    {"actor_id": 1001, "actor_name": "澪奈", "score": 545, "rank": 7, "border_rank": 7,
                     "stat_bonuses": {"104": 81}, "cap_bonuses": {"106": 148}, "position_sticker": "SF", "confidence": 0.78, "row": 0, "col": 0},
                    {"actor_id": 1003, "actor_name": "近江", "score": 545, "rank": 7, "border_rank": 7,
                     "stat_bonuses": {"104": 81}, "cap_bonuses": {"106": 148}, "position_sticker": "PG", "confidence": 0.76, "row": 0, "col": 1},
                ],
            }
            with mock.patch.object(nvs, "scan_note_frame", return_value=f_co):
                sess_co.feed_image(img1, view_type="train_note_main_view_v2")
            self.assertEqual(sorted(int(c["actor_id"]) for c in sess_co.snapshot_bucket_cards("own")), [1001, 1003])

            pool_file2 = os.path.join(tmp, "note_pool_gt.json")
            with open(pool_file2, "w", encoding="utf-8") as f:
                json.dump({
                    "owned_actors": [1001, 1003],
                    "own_notes": {
                        "1001655111715509": {
                            "note_id": 1001655111715509, "actor_id": 1001, "actor_name": "澪奈",
                            "rank": 7, "score": 545, "precision_layer": "log_gt",
                            "stat_bonuses": {"104": 81}, "cap_bonuses": {"106": 148},
                        }
                    },
                    "borrowed_notes": {},
                    "archived_ids": [],
                }, f, ensure_ascii=False)
            na.merge_visual_note_scan(
                [
                    {"actor_id": 1003, "actor_name": "近江", "rank": 7, "score": 545, "stat_bonuses": {"104": 81}, "cap_bonuses": {"106": 148}},
                    {"actor_id": 1001, "actor_name": "澪奈", "rank": 7, "score": 545, "stat_bonuses": {"104": 81}, "cap_bonuses": {"106": 148}, "position_sticker": "SF"},
                ],
                bucket="own", authoritative_sweep=True, continuity_broken=False, pool_file=pool_file2,
            )
            self.assertEqual(list(na.load_note_pool(pool_file2)["own_notes"].keys()), ["1001655111715509"])

    def test_trans_single_popup_ocr_name_overrides_hist_neighbor_issue20(self):
        """回归 Issue #20：单卡传承结果弹窗与详情弹窗右上角色名精确命中压过 HSV 直方图近邻。"""
        chars = {
            1018: {"id": 1018, "short_name": "毒岛", "show_name": "毒岛 黛也", "aliases": ["毒岛", "毒岛 黛也", "毒岛黛也", "毒岛·黛也"], "released": True},
            1037: {"id": 1037, "short_name": "野上", "show_name": "野上 泷", "aliases": ["野上", "野上 泷"], "released": True},
            1039: {"id": 1039, "short_name": "林原", "show_name": "林原 树里", "aliases": ["林原", "林原 树里"], "released": True},
            1043: {"id": 1043, "short_name": "林", "show_name": "林珠铃", "aliases": ["林", "林珠铃"], "released": False},
        }
        for query, expected in (
            ("毒岛", (1018, "exact")),
            ("毒岛 黛也", (1018, "exact")),
            ("毒岛·黛也", (1018, "exact")),
            ("林原", (1039, "exact")),
            ("林", (1043, "exact")),
        ):
            m = ncp._match_actor_by_name_text(query, chars)
            self.assertEqual((m["actor_id"], m["match_kind"]), expected)

        canvas = make_popup_canvas(card_rect=(715, 300, 1205, 960), line_ys=(557, 597, 609, 649), line_xs=(745, 1175))
        hist_nogami = {"actor_id": 1037, "actor_name": "野上", "confidence": 0.82, "gap": 0.05, "template_source": "color_hist"}
        hist_overwhelm = {"actor_id": 1037, "actor_name": "野上", "confidence": 0.91, "gap": 0.12, "template_source": "color_hist"}

        popup_cases = (
            ("exact_override", hist_nogami, [{"ok": True, "text": "毒岛", "lines": ["毒岛"], "confidence": 0.99}], 1018, "毒岛", 1),
            ("retry_2x_lines", hist_nogami, [{"ok": True, "text": "", "lines": [], "confidence": 0.0}, {"ok": True, "text": "", "lines": ["毒岛 黛也"], "confidence": 0.96}], 1018, "毒岛", 2),
            ("noisy_sub_guard", hist_overwhelm, [{"ok": True, "text": "噪点毒岛杂字", "lines": ["噪点毒岛杂字"], "confidence": 0.45}], 1037, "野上", 1),
            ("no_ocr_fallback", hist_nogami, None, 1037, "野上", 0),
        )
        with (
            mock.patch.object(ncp, "_extract_score_from_crop", return_value=630),
            mock.patch.object(ncp, "classify_note_border_rank", return_value=7),
        ):
            for tag, hist_ret, ocr_resps, exp_id, exp_name, exp_calls in popup_cases:
                with self.subTest(case=tag):
                    ocr_eng = FakeSeqOcr(ocr_resps) if ocr_resps is not None else None
                    res = ncp._scan_real_note_trans_single_popup(
                        canvas,
                        avatar_matcher=FakeAvatarMatcher(chars, hist_ret),
                        ocr_engine=ocr_eng,
                        read_stats=False,
                    )
                    self.assertIsNotNone(res)
                    self.assertEqual((res["cards"][0]["actor_id"], res["cards"][0]["actor_name"]), (exp_id, exp_name))
                    if ocr_eng is not None:
                        self.assertEqual(ocr_eng.name_calls, exp_calls)

        # 笔记详情弹窗 `_scan_real_note_detail_popup`（清水 1023 被野上 1037 抢认时拉回）
        chars_with_shimizu = {
            **chars,
            1023: {"id": 1023, "short_name": "清水", "show_name": "清水 万里", "aliases": ["清水", "清水 万里"], "released": True},
        }
        detail_canvas = make_popup_canvas(card_rect=(678, 142, 1242, 922), line_ys=(430, 480, 500, 550), line_xs=(730, 1190))
        det_ocr = FakeSeqOcr(
            [{"ok": True, "text": "清水", "lines": ["清水"], "confidence": 0.999}],
            max_name_size=(260, 90),
            default_response={"ok": True, "text": "雨森契合 ★", "lines": ["雨森契合 ★"], "confidence": 0.95},
        )
        with (
            mock.patch.object(ncp, "read_score_number", return_value=647),
            mock.patch.object(ncp, "classify_note_border_rank", return_value=7),
        ):
            det_res = ncp._scan_real_note_detail_popup(
                detail_canvas,
                avatar_matcher=FakeAvatarMatcher(chars_with_shimizu, hist_nogami),
                ocr_engine=det_ocr,
            )
        self.assertIsNotNone(det_res)
        self.assertEqual(
            (det_res["detail_note"]["actor_id"], det_res["detail_note"]["actor_name"], det_res["detail_note"]["score"]),
            (1023, "清水", 647),
        )

    def test_busujima_template_selected_dark_overlay_and_unmatched_reasons(self):
        """协会漏扫毒岛 642 与已选中暗罩+绿勾吞行根治（缺 `1018_毒岛.png` 时与 `1021_千圣.png` 一致跳过模板匹配断言）。"""
        am = ncp.CharacterAvatarMatcher()
        am.ensure_loaded()
        busujima_tpl = os.path.join(ncp.CARD_AVATARS_DIR, "1018_毒岛.png")
        has_tpl = os.path.exists(busujima_tpl)

        synth_card = Image.new("RGB", (150, 166), (250, 251, 253))
        draw_card_border(synth_card, 0, 0, 150, 166, 7)
        if has_tpl:
            # 全服公平主轨只放透明底 portrait_head，不混入不透明带背景 card_avatar 污染直方图；
            # 1018 毒岛亮卡靠纯透明底主轨直接命中，0.45x 暗罩绿勾还原卡靠平局结构决胜精准命中。
            self.assertEqual(len(am.color_hist_templates.get(1018, [])), 1)
            with Image.open(busujima_tpl) as tpl_im:
                synth_card.paste(tpl_im.convert("RGB").resize((52, 68)), (13, 12))
            m_bright = am.match_real_card(synth_card, is_gray=False)
            self.assertIsNotNone(m_bright)
            self.assertEqual(m_bright["actor_id"], 1018)
            self.assertGreaterEqual(m_bright["gap"], 0.025)
        else:
            with Image.open(find_head_path(1018)) as hd_im:
                synth_card.paste(hd_im.convert("RGB").resize((52, 68)), (13, 12))

        canvas = Image.new("RGB", (700, 320), (240, 246, 252))
        draw = ImageDraw.Draw(canvas)
        y1, y2, y3, y4 = 120, 143, 147, 170
        draw.rectangle((34, 38, 182, 202), fill=(248, 250, 253))
        draw_card_border(canvas, 34, 38, 148, 164, 7)
        for yy in (y1, y2, y3, y4):
            draw.line((40, yy, 176, yy), fill=(38, 42, 50), width=2)

        right_card = synth_card.resize((148, 164))
        rc_draw = ImageDraw.Draw(right_card)
        for yy in (y1 - 38, y2 - 38, y3 - 38, y4 - 38):
            rc_draw.line((6, yy, 142, yy), fill=(38, 42, 50), width=2)
        dark_right = right_card.point(lambda v: int(round(v * 0.45)))
        dr_draw = ImageDraw.Draw(dark_right)
        dr_draw.line((55, y1 - 38 - 10, 68, y1 - 38 + 4), fill=(52, 212, 78), width=6)
        dr_draw.line((68, y1 - 38 + 4, 92, y1 - 38 - 22), fill=(52, 212, 78), width=6)
        canvas.paste(dark_right, (360, 38))

        rows = ncp.detect_real_stat_box_rows(canvas, 0, 700, 20, 260, min_box_h=38, max_box_h=64, min_run_px=68.0)
        self.assertEqual(len(rows), 1, f"选中暗罩卡不应吞噬整行 4 线检测，rows={rows}")
        cols = ncp._detect_stat_box_cols_on_row(canvas, rows[0][0], rows[0][3], 0, 700, expected_w=136.0)
        self.assertEqual(len(cols), 2, f"鲜绿勾不应劈断右卡 stat_box 列检测，cols={cols}")

        self.assertFalse(ncp.detect_card_borrowed_gray(dark_right))
        eval_card, gain = ncp._restore_selected_dark_card(dark_right, is_gray=False)
        self.assertGreater(gain, 1.5)
        self.assertEqual(ncp.classify_note_border_rank(eval_card), 7)
        if has_tpl:
            m_dark = am.match_real_card(eval_card, is_gray=False)
            self.assertIsNotNone(m_dark)
            self.assertEqual(m_dark["actor_id"], 1018)

        fail_out: list[str] = []
        blank_img = Image.new("RGB", (400, 300), (245, 245, 245))
        self.assertIsNone(ncp._scan_real_note_card(blank_img, 40, 136, 120, 170, am, fail_reason_out=fail_out))
        self.assertEqual(fail_out, ["score_none"])

        sess = nvs.NoteVisualScanSession(async_ocr=False, min_rank=7)
        fake_frame = {
            "valid": True, "view_type": "formation_train_note_select_view", "tab": "guild", "bucket": "guild",
            "cards": [{"actor_id": 1018, "actor_name": "毒岛", "score": 642, "rank": 7, "border_rank": 7, "friend": "羽络", "row": 0, "col": 0}],
            "unmatched_slots": 2, "unmatched_reasons": {"avatar_none": 1, "score_none": 1}, "layout_mode": "synthetic",
        }
        with mock.patch("note_scan_session.scan_note_frame", return_value=fake_frame):
            sess.feed_image(blank_img, force=True)
        g_light = sess.get_three_lights_status()["guild"]
        self.assertEqual(g_light["unmatched_slots"], 2)
        self.assertEqual(g_light["unmatched_reasons"], {"avatar_none": 1, "score_none": 1})


if __name__ == "__main__":
    unittest.main()
