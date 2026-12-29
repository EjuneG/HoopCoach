#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
test_roster_visual_scanner.py — 第 2 刀单测：注册球员列表无感滚屏跟拍引擎与 HUD 胶囊
"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest

SRC_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")
ROOT_DIR = os.path.dirname(SRC_DIR)
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

import hud_badges as hb
import roster_pool as rp
import roster_visual_scanner as rvs

REF_DIR = os.path.join(ROOT_DIR, "screenshots", "roster_calibration_refs")
REF_TOP = os.path.join(REF_DIR, "03_finalactor_list_top_ss_plus.jpg")
REF_CUT = os.path.join(REF_DIR, "04_finalactor_list_cutoff_ss_to_s.jpg")


class TestRosterVisualScannerLogic(unittest.TestCase):
    def test_hud_badge_specs_for_roster_and_detail(self) -> None:
        s_wait = hb.build_live_scan_badge_specs({
            "kind": "roster",
            "active": True,
            "phase_state": "waiting",
            "cutoff_tier": "SS",
            "min_score": 9000,
        })
        self.assertEqual(len(s_wait), 1)
        self.assertEqual(s_wait[0]["left"], "跟拍球员")

        s_done = hb.build_live_scan_badge_specs({
            "kind": "roster",
            "active": False,
            "phase_state": "done",
            "card_count": 14,
            "in_team_count": 11,
        })
        self.assertEqual(s_done[0]["left"], "球员完工")
        self.assertIn("14 张", s_done[0]["right"])

        # 被动详情补全属于后台静默同步，不在游戏内弹出 HUD 胶囊
        s_det = hb.build_live_scan_badge_specs({
            "kind": "roster_detail",
            "active": False,
            "message": "百目鬼 10383 · 补齐六维与 9 技能",
        })
        self.assertEqual(s_det, [])

    def test_in_team_exempt_and_two_frame_cutoff_confirmation(self) -> None:
        """
        核心规律单测：
          1. 置顶编队卡低于门槛（如 7200 编队中）绝不触发停扫、绝不触发 mixed_order；
          2. 非编队区高分卡（10247）紧跟低分编队卡（9310）绝不误报逆序；
          3. 非编队区连续 2 帧露出低于门槛卡即亮绿完工并允许 authoritative_sweep=True。
        """
        with tempfile.TemporaryDirectory() as tmp:
            pool_path = os.path.join(tmp, "roster_pool.json")
            # 预先埋入一张已分解的 9500 旧卡验证权威核销归档
            rp.merge_roster_sweep(
                [{"actor_id": 1003, "score": 9500, "positions": ["PG"], "in_team": False}],
                authoritative_sweep=False,
                pool_path=pool_path,
                auto_backfill=False,
            )
            sess = rvs.RosterVisualScanSession(
                cutoff_tier="SS",
                min_score=9000,
                pool_path=pool_path,
                use_layer2_hints=False,
            )

            # 绕开图像直接测试状态机判定：通过 monkeypatch scan_roster_list_frame & extract_roster_viewport_strip
            orig_load = rvs.load_and_prepare_frame
            orig_scan = rvs.scan_roster_list_frame
            orig_strip = rvs.extract_roster_viewport_strip
            orig_est = rvs.nss.estimate_viewport_scroll_dy_ncc
            orig_thumb = rvs.vp.compute_raw_thumb_signature
            orig_sim = rvs.vp.raw_thumbs_similar

            frames_data = [
                # Frame 1：置顶编队卡（含一张 7200 低分编队卡！）+ 非编队 10247/9928 -> 不应触发停扫或逆序！
                {
                    "ok": True,
                    "is_roster_list_page": True,
                    "footer": {"is_roster_list_page": True, "filter_off": True, "sort_desc": True},
                    "cards": [
                        {"actor_id": 1018, "actor_name": "毒岛", "score": 7200, "positions": ["SG"], "in_team": True, "style": "力量"},
                        {"actor_id": 1046, "actor_name": "希雅", "score": 10247, "positions": ["C"], "in_team": False, "style": "全能"},
                        {"actor_id": 1011, "actor_name": "羽田", "score": 9928, "positions": ["SG"], "in_team": False, "style": "技巧"},
                    ],
                },
                # Frame 2：第 1 次露出非编队低分 7070（连续 1 帧，尚不完工）
                {
                    "ok": True,
                    "is_roster_list_page": True,
                    "footer": {"is_roster_list_page": True, "filter_off": True, "sort_desc": True},
                    "cards": [
                        {"actor_id": 1011, "actor_name": "羽田", "score": 9928, "positions": ["SG"], "in_team": False, "style": "技巧"},
                        {"actor_id": 1012, "actor_name": "望月", "score": 7070, "positions": ["SF"], "in_team": False, "style": "速度"},
                    ],
                },
                # Frame 3：第 2 次确认露出非编队低分 7042（连续 2 帧 -> 完工核销！）
                {
                    "ok": True,
                    "is_roster_list_page": True,
                    "footer": {"is_roster_list_page": True, "filter_off": True, "sort_desc": True},
                    "cards": [
                        {"actor_id": 1012, "actor_name": "望月", "score": 7070, "positions": ["SF"], "in_team": False, "style": "速度"},
                        {"actor_id": 1012, "actor_name": "望月", "score": 7042, "positions": ["SF"], "in_team": False, "style": "速度"},
                    ],
                },
            ]
            idx_box = [0]

            try:
                rvs.load_and_prepare_frame = lambda f: (f, rvs.FrameGeometry(1920, 1080))
                rvs.extract_roster_viewport_strip = lambda img, geo: img
                rvs.nss.estimate_viewport_scroll_dy_ncc = lambda a, b, **kw: (120.0, 0.92, 4.0)
                rvs.vp.compute_raw_thumb_signature = lambda img: img
                rvs.vp.raw_thumbs_similar = lambda a, b: False
                rvs.scan_roster_list_frame = lambda img, **kw: frames_data[idx_box[0]]

                idx_box[0] = 0
                st1 = sess.feed_image("f1")
                self.assertFalse(st1["cutoff_reached"])
                self.assertFalse(st1["mixed_order_detected"])
                self.assertEqual(st1["card_count"], 3)

                idx_box[0] = 1
                st2 = sess.feed_image("f2")
                self.assertFalse(st2["cutoff_reached"])
                self.assertFalse(st2["completed"])

                idx_box[0] = 2
                st3 = sess.feed_image("f3")
                self.assertTrue(st3["cutoff_reached"])
                self.assertTrue(st3["completed"])
                self.assertTrue(st3["can_authoritative_sweep"])
                # 7070/7042 不进高分库，只作为停扫证人；7200 编队卡被豁免收录
                self.assertEqual(st3["card_count"], 3)

                saved = sess.finalize_and_save()
                self.assertTrue(saved["authoritative_sweep"])
                self.assertEqual(saved["archived"], 1)  # 9500 旧卡成功归档
            finally:
                rvs.load_and_prepare_frame = orig_load
                rvs.scan_roster_list_frame = orig_scan
                rvs.extract_roster_viewport_strip = orig_strip
                rvs.nss.estimate_viewport_scroll_dy_ncc = orig_est
                rvs.vp.compute_raw_thumb_signature = orig_thumb
                rvs.vp.raw_thumbs_similar = orig_sim

    def test_filter_on_and_mixed_order_block_authoritative_sweep(self) -> None:
        sess = rvs.RosterVisualScanSession(cutoff_tier="SS", min_score=9000, use_layer2_hints=False)
        orig_load = rvs.load_and_prepare_frame
        orig_scan = rvs.scan_roster_list_frame
        orig_strip = rvs.extract_roster_viewport_strip
        orig_est = rvs.nss.estimate_viewport_scroll_dy_ncc
        orig_thumb = rvs.vp.compute_raw_thumb_signature
        orig_sim = rvs.vp.raw_thumbs_similar
        try:
            rvs.load_and_prepare_frame = lambda f: (f, rvs.FrameGeometry(1920, 1080))
            rvs.extract_roster_viewport_strip = lambda img, geo: img
            rvs.nss.estimate_viewport_scroll_dy_ncc = lambda a, b, **kw: (120.0, 0.92, 4.0)
            rvs.vp.compute_raw_thumb_signature = lambda img: img
            rvs.vp.raw_thumbs_similar = lambda a, b: False
            rvs.scan_roster_list_frame = lambda img, **kw: {
                "ok": True,
                "is_roster_list_page": True,
                "footer": {"is_roster_list_page": True, "filter_off": False, "sort_desc": False},
                "cards": [
                    {"actor_id": 1012, "actor_name": "望月", "score": 7042, "positions": ["SF"], "in_team": False, "style": "速度"},
                    {"actor_id": 1046, "actor_name": "希雅", "score": 10247, "positions": ["C"], "in_team": False, "style": "全能"},
                ],
            }
            sess.feed_image("f1")
            st = sess.feed_image("f2")
            self.assertTrue(st["filter_active"])
            self.assertTrue(st["mixed_order_detected"])
            self.assertFalse(st["can_authoritative_sweep"])
        finally:
            rvs.load_and_prepare_frame = orig_load
            rvs.scan_roster_list_frame = orig_scan
            rvs.extract_roster_viewport_strip = orig_strip
            rvs.nss.estimate_viewport_scroll_dy_ncc = orig_est
            rvs.vp.compute_raw_thumb_signature = orig_thumb
            rvs.vp.raw_thumbs_similar = orig_sim

    def test_static_frame_cutoff_confirmation_and_waiting_debounce(self) -> None:
        """
        防呆与丝滑度回归：
          1. 启动瞬间 phase_state 保持 scanning，连续 2 帧非列表页才切 waiting（避免已在界面时误报「请打开」）；
          2. 滑到低于门槛的非编队卡后立刻停手，下一张静态重复帧即可确认停扫完工（不卡在 streak=1）。
        """
        sess = rvs.RosterVisualScanSession(cutoff_tier="SS", min_score=9000, use_layer2_hints=False)
        self.assertEqual(sess.get_status_snapshot()["phase_state"], "scanning")

        orig_load = rvs.load_and_prepare_frame
        orig_scan = rvs.scan_roster_list_frame
        orig_strip = rvs.extract_roster_viewport_strip
        orig_est = rvs.nss.estimate_viewport_scroll_dy_ncc
        orig_thumb = rvs.vp.compute_raw_thumb_signature
        orig_sim = rvs.vp.raw_thumbs_similar
        step = [0]
        try:
            rvs.load_and_prepare_frame = lambda f: (f, rvs.FrameGeometry(1920, 1080))
            rvs.extract_roster_viewport_strip = lambda img, geo: img
            rvs.nss.estimate_viewport_scroll_dy_ncc = lambda a, b, **kw: (120.0, 0.92, 4.0)
            rvs.vp.compute_raw_thumb_signature = lambda img: img
            rvs.vp.raw_thumbs_similar = lambda a, b: a == b

            def _mock_scan(_img, **_kw):
                if step[0] < 2:
                    return {"ok": False, "is_roster_list_page": False, "cards": []}
                return {
                    "ok": True,
                    "is_roster_list_page": True,
                    "footer": {"is_roster_list_page": True, "filter_off": True, "sort_desc": True},
                    "cards": [
                        {"actor_id": 1046, "actor_name": "希雅", "score": 10247, "positions": ["C"], "in_team": False, "style": "全能"},
                        {"actor_id": 1012, "actor_name": "望月", "score": 7070, "positions": ["SF"], "in_team": False, "style": "速度"},
                    ],
                }

            rvs.scan_roster_list_frame = _mock_scan

            step[0] = 0
            st_non1 = sess.feed_image("lobby_1")
            self.assertEqual(st_non1["phase_state"], "scanning")
            step[0] = 1
            st_non2 = sess.feed_image("lobby_2")
            self.assertEqual(st_non2["phase_state"], "waiting")
            self.assertTrue(st_non2["changed"])

            # 切入列表页看到停扫线（streak=1）
            step[0] = 2
            st_cut1 = sess.feed_image("list_cut")
            self.assertEqual(st_cut1["phase_state"], "scanning")
            self.assertFalse(st_cut1["completed"])
            self.assertEqual(st_cut1["card_count"], 1)

            # 玩家停手静止：完全相同的一帧即确认停扫完工！
            st_cut2 = sess.feed_image("list_cut")
            self.assertTrue(st_cut2["cutoff_reached"])
            self.assertTrue(st_cut2["completed"])
            self.assertTrue(st_cut2["changed"])
            self.assertEqual(st_cut2["phase_state"], "done")
        finally:
            rvs.load_and_prepare_frame = orig_load
            rvs.scan_roster_list_frame = orig_scan
            rvs.extract_roster_viewport_strip = orig_strip
            rvs.nss.estimate_viewport_scroll_dy_ncc = orig_est
            rvs.vp.compute_raw_thumb_signature = orig_thumb
            rvs.vp.raw_thumbs_similar = orig_sim

    @unittest.skipIf(
        os.environ.get("LQSN_SKIP_REAL_OCR") == "1",
        "fast mode skips real-image OCR; run with --ocr or --all",
    )
    @unittest.skipUnless(os.path.exists(REF_TOP) and os.path.exists(REF_CUT), "实机标定截图仅在主仓本地存在")
    def test_real_calibration_list_screenshots_16_of_16(self) -> None:
        eng = rvs.locr.get_default_ocr_engine()
        res_top = rvs.scan_roster_list_frame(REF_TOP, ocr_engine=eng)
        self.assertTrue(res_top["ok"])
        self.assertTrue(res_top["footer"]["filter_off"])
        self.assertTrue(res_top["footer"]["sort_desc"])
        top_map = {c["score"]: c for c in res_top["cards"]}
        self.assertEqual(len(top_map), 8)
        expected_top = {
            10514: (1046, "SS+", "全能", ["C"], True),
            10383: (1013, "SS+", "技巧", ["PG", "SF"], True),
            10199: (1007, "SS+", "速度", ["PG", "SG", "SF"], True),
            10131: (1012, "SS+", "速度", ["SF"], True),
            10098: (1030, "SS+", "速度", ["PG"], True),
            10014: (1001, "SS+", "力量", ["SF"], True),
            10006: (1011, "SS+", "技巧", ["SG"], True),
            9939: (1002, "SS", "技巧", ["PF"], True),
        }
        for sc_val, (aid, tier, style, pos, in_team) in expected_top.items():
            self.assertIn(sc_val, top_map)
            c = top_map[sc_val]
            self.assertEqual(c["actor_id"], aid, f"score {sc_val} actor mismatch: {c}")
            self.assertEqual(c["tier"], tier)
            self.assertEqual(c["style"], style)
            self.assertEqual(c["positions"], pos)
            self.assertEqual(c["in_team"], in_team)
        self.assertTrue(top_map[10131]["locked"])

        res_cut = rvs.scan_roster_list_frame(REF_CUT, ocr_engine=eng)
        self.assertTrue(res_cut["ok"])
        cut_map = {c["score"]: c for c in res_cut["cards"]}
        self.assertEqual(len(cut_map), 8)
        expected_cut = {
            9696: (1017, "SS", "技巧", ["SF"], True),
            9379: (1018, "SS", "力量", ["SG"], True),
            9310: (1016, "SS", "技巧", ["PF"], True),
            10247: (1046, "SS+", "全能", ["PF", "C"], False),
            10035: (1009, "SS+", "技巧", ["PG"], False),
            9928: (1011, "SS", "技巧", ["SG"], False),
            7070: (1012, "S", "速度", ["SF"], False),
            7042: (1012, "S", "速度", ["SF"], False),
        }
        for sc_val, (aid, tier, style, pos, in_team) in expected_cut.items():
            self.assertIn(sc_val, cut_map)
            c = cut_map[sc_val]
            self.assertEqual(c["actor_id"], aid, f"score {sc_val} actor mismatch: {c}")
            self.assertEqual(c["tier"], tier)
            self.assertEqual(c["style"], style)
            self.assertEqual(c["positions"], pos)
            self.assertEqual(c["in_team"], in_team)


if __name__ == "__main__":
    unittest.main()
