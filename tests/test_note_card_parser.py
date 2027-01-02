#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
笔记卡面解析器（`note_card_parser` / 四视图原语 / 属性框 / 贴纸 / 雪原边框）专项单测。
（零私有截图依赖、100% 纯 Pillow 合成官方头像验证）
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

import local_ocr  # noqa: E402
import note_advisor as na  # noqa: E402
import note_card_parser as ncp  # noqa: E402
import note_visual_scanner as nvs  # noqa: E402
from _visual_test_helpers import (  # noqa: E402
    build_real_formation_frame,
    build_synthetic_bag_frame,
    build_synthetic_detail_frame,
    build_synthetic_formation_frame,
    build_synthetic_friend_list_frame,
    draw_card_border,
    draw_pos_sticker,
    draw_real_4line_card,
    find_head_path,
    make_mock_frame,
    make_solid_img,
    make_stat_crop_pair,
    make_sticker_pill,
)


class TestNoteVisualScannerFourViews(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.matcher = nvs.get_default_avatar_matcher()
        cls.matcher.ensure_loaded()

    def test_avatar_matcher_color_and_gray_and_closed_vocab_primitives(self):
        self.assertGreaterEqual(len(self.matcher.templates), 38)

        for aid in (1002, 1007, 1010, 1021, 1030):
            with Image.open(find_head_path(aid)) as hd:
                bg = Image.new("RGB", (140, 140), (242, 245, 250))
                hd_r = hd.convert("RGBA").resize((140, 140), Image.Resampling.BILINEAR)
                bg.paste(hd_r, (0, 0), hd_r)
                m_color = self.matcher.match(bg)
                self.assertIsNotNone(m_color)
                self.assertEqual(m_color["actor_id"], aid)

                gray = bg.convert("L")
                bg_gray = Image.merge("RGB", (
                    gray.point(lambda v: int(v * 0.56)),
                    gray.point(lambda v: int(v * 0.56)),
                    gray.point(lambda v: int(v * 0.58)),
                ))
                self.assertTrue(nvs.detect_card_borrowed_gray(bg_gray))
                m_gray = self.matcher.match(bg_gray)
                self.assertIsNotNone(m_gray)
                self.assertEqual(m_gray["actor_id"], aid)

        for rank in (7, 6, 5, 4, 3, 2, 1):
            c = Image.new("RGB", (160, 200), (120, 125, 130))
            draw_card_border(c, 0, 0, 160, 200, rank)
            self.assertEqual(nvs.classify_note_border_rank(c), rank)

        # 偏橙金框带少量红边仍按主导色相判为 5 阶金
        c_gold_warm = Image.new("RGB", (160, 200), (120, 125, 130))
        draw_card_border(c_gold_warm, 0, 0, 160, 200, 5)
        ImageDraw.Draw(c_gold_warm).rectangle((0, 0, 159, 6), fill=(235, 68, 52))
        self.assertEqual(nvs.classify_note_border_rank(c_gold_warm), 5)

        # 6 阶红框带少量青蓝底栏+金色角标渗色，不应被误判为 7 阶彩框
        c_red_bleed = Image.new("RGB", (160, 200), (120, 125, 130))
        draw_card_border(c_red_bleed, 0, 0, 160, 200, 6)
        dr_rb = ImageDraw.Draw(c_red_bleed)
        dr_rb.rectangle((0, 193, 95, 199), fill=(48, 192, 245))
        dr_rb.rectangle((96, 193, 159, 199), fill=(250, 198, 42))
        self.assertEqual(nvs.classify_note_border_rank(c_red_bleed), 6)

        for score, border_r, expected in (
            (534, 6, 6), (506, 7, 7), (350, 7, 6), (380, 5, 5), (617, 7, 7),
        ):
            self.assertEqual(nvs.resolve_real_note_rank(score, border_r), expected)

        strip = Image.new("RGB", (240, 44), (242, 245, 250))
        dr = ImageDraw.Draw(strip)
        dr.rectangle((12, 8, 66, 36), fill=nvs.STAT_COLOR_PROTOTYPES[101])
        dr.rectangle((86, 8, 140, 36), fill=nvs.STAT_COLOR_PROTOTYPES[103])
        dr.rectangle((86, 2, 140, 10), fill=(252, 206, 42))
        dr.rectangle((160, 8, 214, 36), fill=nvs.STAT_COLOR_PROTOTYPES[106])
        badges = nvs.detect_card_stat_badges(strip)
        self.assertEqual(badges["stat_ids"], [101, 106])
        self.assertEqual(badges["cap_ids"], [103])

        for pos in ("PG", "SG", "SF", "PF", "C"):
            st = Image.new("RGB", (90, 36), (36, 58, 96))
            draw_pos_sticker(st, pos, 0, 0, 90, 36)
            self.assertEqual(nvs.classify_position_zone_sticker(st), pos)
        for zname, zcol in nvs.ZONE_COLOR_PROTOTYPES.items():
            zt = Image.new("RGB", (90, 36), zcol)
            self.assertEqual(nvs.classify_position_zone_sticker(zt), zname)
        self.assertEqual(nvs.normalize_position_zone_sticker("控球后卫"), "PG")
        self.assertEqual(nvs.normalize_position_zone_sticker("外线"), "三分")

    def test_view1_note_bag_6col_cutoff_and_720p_scaling(self):
        cards = [
            {"actor_id": 1002, "score": 607, "rank": 7, "stat_ids": [101], "cap_ids": [104], "position_sticker": "SF"},
            {"actor_id": 1007, "score": 528, "rank": 7, "stat_ids": [103], "position_sticker": "PG"},
            {"actor_id": 1010, "score": 465, "rank": 6, "stat_ids": [102], "position_sticker": "SG"},
            {"actor_id": 1021, "score": 389, "rank": 6, "stat_ids": [106], "position_sticker": "PF"},
            {"actor_id": 1030, "score": 342, "rank": 6, "stat_ids": [104], "position_sticker": "C"},
            {"actor_id": 1012, "score": 308, "rank": 5, "stat_ids": [105]},
        ]
        frame_1080 = build_synthetic_bag_frame(cards, size=(1920, 1080))
        res = nvs.scan_note_frame(frame_1080, view_type="train_note_main_view_v2", avatar_matcher=self.matcher)
        self.assertTrue(res["valid"])
        self.assertEqual(len(res["cards"]), 6)
        self.assertTrue(res["reached_low_score_cutoff"])
        by_aid = {c["actor_id"]: c for c in res["cards"]}
        self.assertEqual(by_aid[1002]["score"], 607)
        self.assertEqual(by_aid[1002]["border_rank"], 7)
        self.assertEqual(by_aid[1002]["position_sticker"], "SF")
        self.assertEqual(by_aid[1012]["score"], 308)

        res_filt = nvs.scan_note_bag_frame(frame_1080, avatar_matcher=self.matcher, filter_off=False)
        self.assertFalse(res_filt["reached_low_score_cutoff"])

        frame_720 = build_synthetic_bag_frame(cards, size=(1280, 720))
        res_720 = nvs.scan_note_bag_frame(frame_720, avatar_matcher=self.matcher)
        self.assertTrue(res_720["valid"])
        self.assertEqual(len(res_720["cards"]), 6)
        self.assertTrue(res_720["reached_low_score_cutoff"])

    def test_view2_formation_three_tabs_and_left_slot_masking(self):
        decoy = {"actor_id": 1046, "score": 699, "rank": 7}
        f_own = build_synthetic_formation_frame(
            "own",
            [
                {"actor_id": 1002, "score": 580, "rank": 7},
                {"actor_id": 1010, "score": 455, "rank": 6},
            ],
            left_slot_decoy=decoy,
        )
        self.assertEqual(nvs.detect_formation_tab(f_own), "own")
        r_own = nvs.scan_note_frame(f_own, view_type="auto", avatar_matcher=self.matcher)
        self.assertEqual(r_own["view_type"], "formation_train_note_select_view")
        self.assertEqual(r_own["tab"], "own")
        self.assertTrue(r_own["left_slots_masked"])
        self.assertEqual({c["actor_id"] for c in r_own["cards"]}, {1002, 1010})
        self.assertNotIn(1046, {c["actor_id"] for c in r_own["cards"]})

        ocr_seq = iter(["天唐山", "九曜"])
        mock_ocr = local_ocr.LocalOcrEngine(backend=lambda _im, _lang: next(ocr_seq, ""))
        f_friend = build_synthetic_formation_frame(
            "friend",
            [
                {"actor_id": 1030, "score": 620, "rank": 7, "friend": "天堂山", "borrowed_today": False},
                {"actor_id": 1021, "score": 590, "rank": 7, "friend": "九曜", "borrowed_today": True},
            ],
            left_slot_decoy=decoy,
        )
        self.assertEqual(nvs.detect_formation_tab(f_friend), "friend")
        r_fr = nvs.scan_formation_select_frame(
            f_friend,
            avatar_matcher=self.matcher,
            ocr_engine=mock_ocr,
            known_friends=["天堂山", "九曜"],
        )
        self.assertEqual(r_fr["tab"], "friend")
        self.assertEqual(len(r_fr["cards"]), 2)
        self.assertEqual(r_fr["cards"][0]["friend"], "天堂山")
        self.assertFalse(r_fr["cards"][0]["borrowed_today"])
        self.assertEqual(r_fr["cards"][0]["borrow_sources"], ["friend"])
        self.assertEqual(r_fr["cards"][1]["friend"], "九曜")
        self.assertTrue(r_fr["cards"][1]["borrowed_today"])
        self.assertEqual(r_fr["cards"][1]["actor_id"], 1021)

        no_ocr = local_ocr.LocalOcrEngine(backend=lambda _im: None)
        f_guild = build_synthetic_formation_frame(
            "guild",
            [{"actor_id": 1007, "score": 640, "rank": 7, "friend": "协会大佬A"}],
            left_slot_decoy=decoy,
        )
        self.assertEqual(nvs.detect_formation_tab(f_guild), "guild")
        r_g = nvs.scan_formation_select_frame(f_guild, avatar_matcher=self.matcher, ocr_engine=no_ocr)
        self.assertEqual(r_g["tab"], "guild")
        self.assertEqual(len(r_g["cards"]), 1)
        self.assertEqual(r_g["cards"][0]["borrow_sources"], ["guild"])
        self.assertTrue(r_g["cards"][0]["nickname_is_fallback"])
        self.assertTrue(local_ocr.is_nickname_fingerprint(r_g["cards"][0]["friend"]))

    def test_view3_detail_popup_backside_entries_with_fuzzy_correction(self):
        frame = build_synthetic_detail_frame(1012, 545)
        fake_lines = [
            "早瀬契合 ★★★",
            "闪堂契合 2★",
            "意识上限 +165",
            "弹跳 +72",
            "三分阻击 2★",
            "外线幻影突破 3★",
        ]
        mock_ocr = local_ocr.LocalOcrEngine(backend=lambda _im, _lang: {"ok": True, "lines": fake_lines})
        res = nvs.scan_note_detail_frame(frame, avatar_matcher=self.matcher, ocr_engine=mock_ocr)
        self.assertTrue(res["valid"])
        det = res["detail_note"]
        self.assertEqual(det["actor_id"], 1012)
        self.assertEqual(det["score"], 545)
        self.assertEqual(det["precision_layer"], "visual_detail")
        self.assertEqual(det["harmony_targets"].get("1010"), 3)
        self.assertEqual(det["harmony_targets"].get("1007"), 2)
        self.assertEqual(det["cap_bonuses"].get("106"), 165)
        self.assertEqual(det["stat_bonuses"].get("102"), 72)
        self.assertTrue(any(e["name"] == "三分狙击" for e in det["special_entries"]))
        self.assertTrue(any(s["name"] == "外线幻影突破" for s in det["skill_entries"]))

    def test_view4_friend_list_ignores_personal_avatar_and_refreshes_friend_bucket(self):
        frame = build_synthetic_friend_list_frame([
            {"friend": "九曜", "actor_id": 1021, "score": 607, "rank": 7, "decoy_personal_avatar_id": 1001},
            {"friend": "小羊爱吃鱼", "actor_id": 1030, "score": 555, "rank": 7, "decoy_personal_avatar_id": 1004},
        ])
        nicks = iter(["九曜", "小羊受吃鱼"])
        mock_ocr = local_ocr.LocalOcrEngine(backend=lambda _im: next(nicks, ""))
        res = nvs.scan_friend_list_frame(
            frame,
            avatar_matcher=self.matcher,
            ocr_engine=mock_ocr,
            known_friends=["九曜", "小羊爱吃鱼"],
        )
        self.assertTrue(res["valid"])
        self.assertTrue(res["incremental_only"])
        self.assertEqual(len(res["cards"]), 2)
        self.assertEqual([c["actor_id"] for c in res["cards"]], [1021, 1030])
        self.assertEqual([c["friend"] for c in res["cards"]], ["九曜", "小羊爱吃鱼"])
        self.assertEqual(res["cards"][0]["borrow_sources"], ["friend"])

    def test_real_4line_widescreen_and_1080p_and_empty_guild_guard(self):
        """实机 4 线卡片布局在 2560×1372 无黑边宽屏与 1920×1080 下的自适应定位、品阶优先与空协会保护。"""
        decoy_card = {"actor_id": 1018, "score": 606, "rank": 7}
        own_cards = [
            {"actor_id": 1030, "score": 650, "rank": 7},
            {"actor_id": 1007, "score": 376, "rank": 5},
            {"actor_id": 1011, "score": 302, "rank": 6},
        ]
        for w, h in ((2560, 1372), (1920, 1080)):
            with self.subTest(size=(w, h)):
                f_own = build_real_formation_frame(w, h, "own", own_cards, decoy_card)
                r_own = nvs.scan_note_frame(f_own, view_type="auto", avatar_matcher=self.matcher)
                self.assertTrue(r_own["valid"], f"own failed at {w}x{h}")
                self.assertEqual(r_own["view_type"], "formation_train_note_select_view")
                self.assertEqual(r_own["tab"], "own")
                by_sc = {c["score"]: c for c in r_own["cards"]}
                self.assertNotIn(606, by_sc)
                self.assertEqual(by_sc[650]["actor_id"], 1030)
                self.assertEqual(by_sc[376]["rank"], 5)
                self.assertEqual(by_sc[302]["rank"], 6)

                f_empty_guild = build_real_formation_frame(w, h, "guild", [], decoy_card)
                r_guild = nvs.scan_note_frame(f_empty_guild, view_type="auto", avatar_matcher=self.matcher)
                self.assertFalse(r_guild["valid"])
                self.assertEqual(r_guild["view_type"], "formation_train_note_select_view")
                self.assertEqual(r_guild["tab"], "guild")
                self.assertEqual(r_guild["cards"], [])

    def test_unreleased_actor_isolation_no_steal_or_gap_crush(self):
        """released=False 未实装角色绝不压低已实装角色 gap，也不得以微弱分差抢认。"""
        am = nvs.CharacterAvatarMatcher()
        am.ensure_loaded()
        self.assertIn(1043, am.unreleased_actor_ids)
        self.assertNotIn(1021, am.unreleased_actor_ids)

        custom_am = nvs.CharacterAvatarMatcher(heads_dir="", card_avatars_dir="", chars_file=nvs.CHAR_DB_FILE)
        custom_am.ensure_loaded()

        def _make_hist(idx_a: int, wa: float, idx_b: int, wb: float) -> list[float]:
            v = [0.0] * 200
            v[idx_a], v[idx_b] = wa, wb
            s = sum(v) or 1.0
            return [x / s for x in v]

        q_img = Image.new("RGB", (40, 40), (40, 80, 180))
        q_hist = nvs._extract_hsv_color_hist(q_img, use_alpha=False, skip_card_bg=True, mask_tl_badge=False)
        alt_hist = _make_hist(0, 0.9, 1, 0.1)
        h_1043 = [0.58 * a + 0.42 * b for a, b in zip(q_hist, alt_hist)]
        h_1021 = [0.52 * a + 0.48 * b for a, b in zip(q_hist, alt_hist)]
        h_1007 = [0.12 * a + 0.88 * b for a, b in zip(q_hist, alt_hist)]
        custom_am.color_hist_templates = {
            1043: [(h_1043, h_1043)],
            1021: [(h_1021, h_1021)],
            1007: [(h_1007, h_1007)],
        }
        res = custom_am.match_color_hist(q_img, q_img, mask_tl_badge=False)
        self.assertIsNotNone(res)
        self.assertEqual(res["actor_id"], 1021)
        self.assertGreater(res["gap"], 0.10)

    def test_4line_cross_column_dark_avatar_no_eat_and_rank_floor_guard(self):
        """右侧深色头像假暗线绝不跨列吃掉真实 stat_box 顶边（含灰卡/numpy/pillow），且物理分值下界拦截 br=3。"""
        for bg_rgb, line_rgb, tag in (
            ((250, 252, 255), (42, 54, 72), "normal_white"),
            ((144, 146, 150), (42, 46, 52), "borrowed_gray"),
        ):
            im = Image.new("RGB", (440, 300), (235, 244, 250))
            dr = ImageDraw.Draw(im)
            for fy in (97, 126, 130):
                dr.rectangle((270, fy, 360, fy + 1), fill=(32, 34, 40))
            dr.rectangle((270, 98, 360, 125), fill=(48, 50, 56))
            dr.rectangle((40, 160, 212, 224), fill=bg_rgb)
            for ty in (160, 190, 194, 224):
                dr.line((40, ty, 212, ty), fill=line_rgb, width=2)

            rows_np = nvs._detect_real_stat_box_rows(im, 10, 430, 60, 260, min_box_h=48.0, max_box_h=78.0, min_run_px=80.0)
            self.assertEqual(len(rows_np), 1, f"{tag} numpy 应精准检出 1 行真实 stat_box: {rows_np}")
            self.assertAlmostEqual(rows_np[0][0], 160, delta=2)
            self.assertAlmostEqual(rows_np[0][3], 224, delta=2)

            orig_np = sys.modules.get("numpy")
            sys.modules["numpy"] = None
            try:
                rows_pil = nvs._detect_real_stat_box_rows(im, 10, 430, 60, 260, min_box_h=48.0, max_box_h=78.0, min_run_px=80.0)
            finally:
                if orig_np is not None:
                    sys.modules["numpy"] = orig_np
                else:
                    sys.modules.pop("numpy", None)
            self.assertEqual(len(rows_pil), 1, f"{tag} pillow 应精准检出 1 行真实 stat_box: {rows_pil}")
            self.assertAlmostEqual(rows_pil[0][0], 160, delta=2)
            self.assertAlmostEqual(rows_pil[0][3], 224, delta=2)

        for score, border_r, expected in (
            (574, 3, 7), (564, 3, 7), (475, 3, 6), (340, 3, 6), (380, 5, 5), (534, 6, 6), (221, 4, 4),
        ):
            self.assertEqual(nvs.resolve_real_note_rank(score, border_r), expected)

    def test_bottom_gap_rejects_partial_third_row_and_accepts_true_empty_bottom(self):
        """笔记背包底边半截第 3 行绝不误判触底，纯空底板正确识别触底。"""
        bw = int(round(ncp.REAL_BAG_BOX_W_1080))
        hbox = 67
        actors = [1030, 1011, 1010, 1007, 1018, 1020, 1016, 1009, 1001, 1012, 1033, 1046]

        base_img = Image.new("RGB", (1920, 1080), (236, 243, 250))
        for idx, aid in enumerate(actors):
            r, col = idx // 6, idx % 6
            draw_real_4line_card(base_img, 435 + col * 232, bw, 305 + r * 285, hbox, {"actor_id": aid, "score": 650 - idx * 10, "rank": 7})

        res_empty = ncp.scan_note_bag_frame(base_img, avatar_matcher=self.matcher)
        self.assertTrue(res_empty["valid"])
        self.assertEqual(len(res_empty["cards"]), 12)
        self.assertTrue(res_empty["frame_at_bottom"])

        img_partial_row3 = base_img.copy()
        for col in range(6):
            draw_real_4line_card(img_partial_row3, 435 + col * 232, bw, 920, hbox, {"actor_id": actors[col], "score": 440 - col * 5, "rank": 6})
        res_partial = ncp.scan_note_bag_frame(img_partial_row3, avatar_matcher=self.matcher)
        self.assertTrue(res_partial["valid"])
        self.assertEqual(len(res_partial["cards"]), 12)
        self.assertFalse(res_partial["frame_at_bottom"])


class TestNoteFrontStickersAndBorders(unittest.TestCase):
    """正面属性框、1~3★ 位置/东部/雪原贴纸、雪原白内衬边框与异步回填（公共夹具 + subTest 参数化）。"""

    @classmethod
    def setUpClass(cls):
        cls.matcher = nvs.get_default_avatar_matcher()
        cls.matcher.ensure_loaded()
        cls.im_orange = make_sticker_pill((242, 128, 62))
        cls.im_w1_yellow = make_sticker_pill((248, 250, 252), (255, 200, 28), star_box=(60, 6, 76, 22))
        cls.im_w2_yellow = make_sticker_pill((248, 250, 252), (255, 200, 28), star_box=(56, 6, 86, 22))
        cls.im_gold3 = make_sticker_pill((255, 224, 96), (255, 118, 36), star_box=(54, 6, 94, 22))

    def test_front_stat_box_line_parser(self):
        cases = (
            ("体能 +83", 0, ("stat", 104, 83)),
            ("投射上限+157", 1, ("cap", 101, 157)),
            ("远控上限+150", 1, ("cap", 105, 150)),
            ("意只+74", 0, ("stat", 106, 74)),
            ("防守+142", 1, ("cap", 103, 142)),
            ("体能+999", 0, None),
            ("乱码+50", 0, None),
        )
        for text, line_idx, expected in cases:
            with self.subTest(text=text):
                self.assertEqual(nvs.parse_real_stat_box_line(text, line_index=line_idx), expected)

    def test_front_pos_and_scenario_stickers_matrix(self):
        def _counting_ocr(label: str):
            calls = {"n": 0}

            def _fn(_im, _lang=None):
                calls["n"] += 1
                return {"ok": True, "text": label, "lines": [label], "confidence": 0.99}

            return local_ocr.LocalOcrEngine(backend=_fn), calls

        # 位置贴纸（含红卡纯橙背景 0 OCR 跳过与 2★/3★ 黄/金底星计数）
        pf_eng, pf_calls = _counting_ocr("大前")
        self.assertEqual(nvs.read_real_card_pos_sticker(self.im_orange, ocr_engine=pf_eng), ("", 0))
        self.assertEqual(pf_calls["n"], 0)
        self.assertEqual(nvs.read_real_card_pos_sticker(self.im_w2_yellow, ocr_engine=pf_eng), ("PF", 2))
        self.assertEqual(pf_calls["n"], 1)
        for rank, eid in ((7, 204), (6, 209)):
            front = nvs.read_real_card_front_stats(None, None, sticker_crop=self.im_w2_yellow, rank=rank, ocr_engine=pf_eng)
            self.assertEqual(front["special_entries"], [{"name": "大前适性", "star": 2, "type": 3, "entry_id": eid}])

        sf_eng, _ = _counting_ocr("小前")
        self.assertEqual(nvs.read_real_card_pos_sticker(self.im_gold3, ocr_engine=sf_eng), ("SF", 3))

        # 东部经理超能力贴纸矩阵
        east_eng, east_calls = _counting_ocr("东部")
        self.assertIsNone(nvs.read_real_card_scenario_sticker(self.im_orange, rank=6, ocr_engine=east_eng))
        self.assertEqual(east_calls["n"], 0)
        for tag, pill, rank, exp_eid, exp_star in (
            ("gold3_r7", self.im_gold3, 7, 314, 3),
            ("gold3_r6", self.im_gold3, 6, 317, 3),
            ("white1_r7", self.im_w1_yellow, 7, 314, 1),
            ("white2_r7", self.im_w2_yellow, 7, 314, 2),
        ):
            with self.subTest(eastern=tag):
                self.assertEqual(
                    nvs.read_real_card_scenario_sticker(pill, rank=rank, ocr_engine=east_eng),
                    {"entry_id": exp_eid, "name": "经理的超能力", "star": exp_star, "type": 103},
                )

        # 雪原蓝标双轨贴纸矩阵（纯 Pillow / 空 OCR / 负对照橙字位置贴纸）
        pill_snow_2 = make_sticker_pill(
            (242, 244, 247), (247, 173, 0),
            star_box=[(46, 4, 58, 17), (61, 4, 73, 17)],
            icon_rgb=(38, 121, 189), icon_box=(6, 4, 34, 18), size=(84, 22),
        )
        pill_snow_3 = make_sticker_pill(
            (245, 212, 84), (238, 92, 32),
            star_box=(42, 4, 78, 17),
            icon_rgb=(38, 121, 189), icon_box=(6, 4, 32, 18), size=(84, 22),
        )
        pill_pos_neg = make_sticker_pill(
            (242, 244, 247), (247, 173, 0),
            star_box=(46, 4, 73, 17),
            icon_rgb=(240, 104, 60), icon_box=(8, 4, 34, 18), size=(84, 22),
        )

        class _EmptyOcr:
            def recognize_text(self, *_a, **_kw):
                return {"ok": False, "text": "", "lines": []}

        empty_ocr = _EmptyOcr()
        sc_no_ocr = ncp.read_real_card_scenario_sticker(pill_snow_2, rank=6, ocr_engine=None)
        sc_empty_ocr = ncp.read_real_card_scenario_sticker(pill_snow_2, rank=6, ocr_engine=empty_ocr)
        self.assertIsNotNone(sc_no_ocr)
        self.assertEqual((sc_no_ocr["name"], sc_no_ocr["star"], sc_no_ocr["type"]), ("雪原的历练", 2, 104))
        self.assertEqual(sc_empty_ocr, sc_no_ocr)

        sc_3 = ncp.read_real_card_scenario_sticker(pill_snow_3, rank=7, ocr_engine=empty_ocr)
        self.assertIsNotNone(sc_3)
        self.assertEqual((sc_3["name"], sc_3["star"]), ("雪原的历练", 3))
        self.assertIsNone(ncp.read_real_card_scenario_sticker(pill_pos_neg, rank=6, ocr_engine=empty_ocr))

    def test_snow_border_classification_and_detail_parsing(self):
        """雪原白内衬 7 阶彩框抗降阶、单色红框不误彩、白银 1 阶，以及详情『雪原的历练』不污染技能列表。"""
        snow_rb = Image.new("RGB", (160, 180), (248, 250, 252))
        dr = ImageDraw.Draw(snow_rb)
        dr.rectangle([0, 0, 159, 2], fill=(235, 70, 65))
        dr.rectangle([0, 177, 159, 179], fill=(242, 185, 45))
        dr.rectangle([0, 3, 2, 176], fill=(55, 165, 235))
        dr.rectangle([157, 3, 159, 176], fill=(175, 95, 230))

        snow_red = Image.new("RGB", (160, 180), (248, 250, 252))
        dr_r = ImageDraw.Draw(snow_red)
        dr_r.rectangle([0, 0, 159, 3], fill=(235, 72, 55))
        dr_r.rectangle([0, 176, 159, 179], fill=(235, 150, 50))
        dr_r.rectangle([0, 4, 3, 175], fill=(235, 72, 55))
        dr_r.rectangle([156, 4, 159, 175], fill=(235, 72, 55))

        silver = Image.new("RGB", (160, 180), (242, 245, 248))
        for tag, img, exp_rank in (("snow_rainbow", snow_rb, 7), ("snow_red", snow_red, 6), ("silver", silver, 1)):
            with self.subTest(border=tag):
                self.assertEqual(ncp.classify_note_border_rank(img), exp_rank)

        parsed = ncp.parse_detail_entry_lines(
            ["运控 +66", "防守上限 +149", "大前适性 ★★", "掌落无声 ★", "雪原的历练 ★★", "钢铁壁垒 ★★"],
            {},
        )
        sp_names = {x["name"]: x["star"] for x in parsed["special_entries"]}
        sk_names = {x["name"]: x["star"] for x in parsed["skill_entries"]}
        self.assertEqual(sp_names.get("雪原的历练"), 2)
        self.assertNotIn("雪原的历练", sk_names)
        self.assertEqual(sk_names.get("掌落无声"), 1)

    def test_async_tri_bucket_stat_and_superpower_enrichment(self):
        """公共夹具验证 3 元组全三桶属性补齐（保护 log_gt）与 4 元组 3★ 东部超能力入池。"""
        row1_img, row2_img = make_stat_crop_pair()
        nick_img = Image.new("RGB", (120, 28), (255, 255, 255))
        ImageDraw.Draw(nick_img).rectangle((20, 8, 90, 20), fill=(30, 35, 45))
        up_gold = self.im_gold3.resize((100, 27))
        lo_gold = self.im_gold3.resize((100, 26))

        def _seq_backend(im, _lang=None):
            w, h = im.size
            if w == 120:
                return {"ok": True, "text": "酷酷的风格", "lines": ["酷酷的风格"], "confidence": 0.98}
            if w == 160:
                if im.getpixel((50, 14))[0] < 100:
                    return {"ok": True, "text": "投射上限+157", "lines": ["投射上限+157"], "confidence": 0.99}
                return {"ok": True, "text": "体能+83", "lines": ["体能+83"], "confidence": 0.99}
            if h == 26:
                return {"ok": True, "text": "东部", "lines": ["东部"], "confidence": 0.99}
            return {"ok": True, "text": "小前", "lines": ["小前"], "confidence": 0.99}

        eng = local_ocr.LocalOcrEngine(backend=_seq_backend)

        with self.subTest(mode="tri_bucket_3tuple_and_log_gt_guard"):
            sess = nvs.NoteVisualScanSession(avatar_matcher=self.matcher, ocr_engine=eng, async_ocr=True)
            try:
                fp = local_ocr.compute_nickname_strip_fingerprint(nick_img)
                f_guild = make_mock_frame([{
                    "actor_id": 1012, "actor_name": "望月", "score": 654, "rank": 7, "border_rank": 7,
                    "confidence": 0.85, "friend": fp, "nickname_fingerprint": fp, "nickname_is_fallback": True,
                    "borrow_sources": ["guild"], "row": 0, "col": 0,
                    "_nick_crop": nick_img, "_stat_crops": (row1_img, row2_img, self.im_w2_yellow),
                }], view_type="formation_train_note_select_view", bucket="guild", full_screen_capacity=4)
                f_own = make_mock_frame([{
                    "actor_id": 1007, "actor_name": "闪堂", "score": 612, "rank": 7, "border_rank": 7,
                    "confidence": 0.88, "row": 0, "col": 0, "_stat_crops": (row1_img, row2_img, None),
                }], view_type="train_note_main_view_v2", bucket="own", full_screen_capacity=12)
                with mock.patch.object(nvs, "scan_note_frame", side_effect=[f_guild, f_own]):
                    sess.feed_image(make_solid_img(1, (1920, 1080)))
                    sess.feed_image(make_solid_img(2, (1920, 1080)))
                with tempfile.TemporaryDirectory() as td:
                    pool_file = os.path.join(td, "note_pool.json")
                    seed_pool = {
                        "own_notes": {
                            "900888": {
                                "note_id": 900888, "actor_id": 1007, "actor_name": "闪堂", "rank": 7, "score": 612,
                                "stat_bonuses": {"101": 99}, "cap_bonuses": {"102": 180}, "special_entries": [],
                                "last_seen": "12_01___00_00_00___log.txt",
                            }
                        },
                        "borrowed_notes": {
                            "v_borrow_old_empty": {
                                "note_id": "v_borrow_old_empty", "actor_id": 1012, "actor_name": "望月", "rank": 7, "score": 654,
                                "friend": "酷酷的风格", "borrow_sources": ["guild"], "source": "visual_front",
                                "precision_layer": "visual_front", "stat_bonuses": {}, "cap_bonuses": {}, "special_entries": [],
                            }
                        },
                        "archived_ids": [],
                    }
                    with open(pool_file, "w", encoding="utf-8") as f:
                        json.dump(seed_pool, f, ensure_ascii=False)
                    self.assertTrue(sess.commit_to_pool(pool_file=pool_file)["ok"])
                    with open(pool_file, "r", encoding="utf-8") as f:
                        after = json.load(f)
                    self.assertEqual(list(after["borrowed_notes"].keys()), ["v_borrow_old_empty"])
                    bor_c = after["borrowed_notes"]["v_borrow_old_empty"]
                    self.assertEqual(bor_c["stat_bonuses"], {"104": 83})
                    self.assertEqual(bor_c["cap_bonuses"], {"101": 157})
                    self.assertEqual(bor_c["position_sticker"], "SF")
                    hl = na.format_note_highlights(bor_c)
                    for token in ("投射上限+157", "体能+83", "小前适性2★"):
                        self.assertIn(token, hl)
                    self.assertEqual(list(after["own_notes"].keys()), ["900888"])
                    self.assertEqual(after["own_notes"]["900888"]["stat_bonuses"], {"101": 99})
                    self.assertEqual(after["own_notes"]["900888"]["cap_bonuses"], {"102": 180})
            finally:
                sess.close()

        with self.subTest(mode="superpower_4tuple_3star"):
            def _sp_ocr(im, _lang=None):
                w, h = im.size
                if w == 160:
                    if im.getpixel((50, 14))[0] < 100:
                        return {"ok": True, "text": "意识上限+156", "lines": ["意识上限+156"], "confidence": 0.99}
                    return {"ok": True, "text": "弹跳+78", "lines": ["弹跳+78"], "confidence": 0.99}
                if h == 26:
                    return {"ok": True, "text": "东部", "lines": ["东部"], "confidence": 0.99}
                return {"ok": True, "text": "小前", "lines": ["小前"], "confidence": 0.99}

            sess_sp = nvs.NoteVisualScanSession(
                avatar_matcher=self.matcher,
                ocr_engine=local_ocr.LocalOcrEngine(backend=_sp_ocr),
                async_ocr=True,
            )
            try:
                f_friend = make_mock_frame([{
                    "actor_id": 1029, "actor_name": "羽濑川", "score": 766, "rank": 7, "border_rank": 7,
                    "confidence": 0.90, "friend": "haruto", "borrow_sources": ["friend"], "row": 0, "col": 1,
                    "_stat_crops": (row1_img, row2_img, up_gold, lo_gold),
                }], view_type="formation_train_note_select_view", bucket="friend", full_screen_capacity=4)
                with mock.patch.object(nvs, "scan_note_frame", return_value=f_friend):
                    sess_sp.feed_image(make_solid_img(3, (1920, 1080)))
                with tempfile.TemporaryDirectory() as td:
                    pool_file = os.path.join(td, "note_pool.json")
                    with open(pool_file, "w", encoding="utf-8") as f:
                        json.dump({"own_notes": {}, "borrowed_notes": {}, "archived_ids": []}, f)
                    self.assertTrue(sess_sp.commit_to_pool(pool_file=pool_file)["ok"])
                    with open(pool_file, "r", encoding="utf-8") as f:
                        notes = list(json.load(f)["borrowed_notes"].values())
                    self.assertEqual(len(notes), 1)
                    sp_info = na.get_note_superpower_info(notes[0])
                    self.assertTrue(sp_info["known"])
                    self.assertEqual((sp_info["entry_id"], sp_info["star"]), (314, 3))
                    hl = na.format_note_highlights(notes[0])
                    self.assertIn("✨超能力3★", hl)
                    self.assertIn("小前适性3★", hl)
            finally:
                sess_sp.close()

    def test_pill_stars_small_list_scales_and_bright_card_edge_resistance(self):
        """
        回归 Issue #38：
        1. 按实机卡片比例在 bw=118..214、dy=-2..+2 全档位压测雪原 3★ 与东部 3★，必须 100% 稳判 3★；
        2. 1★/2★ 白底贴纸右缘紧贴彩金/黄橙卡片外框杂黄时，绝不被拉爆星级。
        """
        # 1) 构造 1080p 基准大尺寸实机比例贴纸（含上下 14% 卡片深色/白雪背景带 + 圆角描边 + 3 颗橙红星）
        def _make_realistic_3star(with_snow_blue: bool) -> Image.Image:
            # 以高分辨率 220x64 画完再缩放到各个列表 bw 对应药丸尺寸，还原真实抗锯齿与金底占比衰减
            im = Image.new("RGB", (220, 64), (228, 234, 244))
            dr = ImageDraw.Draw(im)
            # 顶部/底部卡片外背景条带（约占上下各 14%）
            dr.rectangle((0, 0, 219, 8), fill=(196, 206, 224))
            dr.rectangle((0, 55, 219, 63), fill=(196, 206, 224))
            # 药丸本体金箔底 + 细暗描边（右侧刻意留 8px 卡片背景模拟边缘贴靠）
            dr.rounded_rectangle((4, 9, 210, 54), radius=20, fill=(246, 214, 98), outline=(72, 68, 60), width=2)
            if with_snow_blue:
                # 左侧蓝色『雪原』艺术字小屋块
                dr.rectangle((14, 15, 92, 48), fill=(36, 126, 198))
            else:
                # 东部深褐汉字笔画
                for bx in (24, 52, 74):
                    dr.rectangle((bx, 18, bx + 12, 46), fill=(68, 46, 26))
            # 右半边 3 颗实机橙红五角星 RGB(236, 123, 68)
            for sx0 in (106, 138, 170):
                dr.polygon(
                    [(sx0 + 12, 16), (sx0 + 24, 30), (sx0 + 19, 46), (sx0 + 5, 46), (sx0, 30)],
                    fill=(236, 123, 68),
                )
            return im

        base_snow3 = _make_realistic_3star(with_snow_blue=True)
        base_east3 = _make_realistic_3star(with_snow_blue=False)
        for kind, src_im in (("snow3", base_snow3), ("east3", base_east3)):
            for bw in (118, 135, 145, 174, 190, 214):
                pw = max(24, int(round(bw * 0.515)))
                ph = max(12, int(round(bw * 0.15)))
                # 先放到稍大画布以便执行 dy=-2..+2 垂直裁剪偏移
                pad_h = ph + 6
                canvas = Image.new("RGB", (pw, pad_h), (210, 218, 230))
                scaled = src_im.resize((pw, ph), Image.Resampling.BILINEAR)
                canvas.paste(scaled, (0, 3))
                for dy in (-2, -1, 0, 1, 2):
                    crop = canvas.crop((0, 3 + dy, pw, 3 + dy + ph))
                    stars, _sx0 = ncp._detect_front_pill_stars(crop)
                    self.assertEqual(stars, 3, f"{kind} failed at bw={bw}, dy={dy}: got {stars}")

        # 2) 1★ / 2★ 白底贴纸右缘紧贴彩金发光卡片背景（旧代码 st_x1 多裁踩入导致 1★->2★ / 2★->3★）
        for exp_stars, star_boxes in (
            (1, [(52, 5, 65, 19)]),
            (2, [(46, 5, 58, 19), (61, 5, 73, 19)]),
        ):
            im = Image.new("RGB", (96, 24), (246, 248, 252))
            dr = ImageDraw.Draw(im)
            # 左侧文字笔画
            dr.rectangle((10, 6, 36, 18), fill=(50, 56, 68))
            # 真实星区
            for sb in star_boxes:
                dr.rectangle(sb, fill=(250, 190, 18))
            # 药丸右描边 + 外侧卡片发光彩金背景（右缘 7px 杂黄/橙）
            dr.rectangle((86, 2, 87, 22), fill=(62, 66, 74))
            dr.rectangle((88, 0, 95, 23), fill=(252, 188, 36))
            got_stars, _ = ncp._detect_front_pill_stars(im)
            self.assertEqual(got_stars, exp_stars, f"white pill {exp_stars}* polluted by card edge -> {got_stars}")

    def test_detail_popup_orange_3star_and_unverified_merge_no_downgrade(self):
        """
        回归 Issue #38：
        1. 详情弹窗像素数星必须同时认出 3★ 橙红星 RGB(236, 123, 68) 并校准无星号 OCR 词条；
        2. OCR 读不出图形星号的词条带 star_verified=False，三层合并绝不得降级覆盖 visual_front 高星。
        """
        # 1) parse_detail_entry_lines 标记未验真星级 & _merge_note_three_layer 不降级覆写
        parsed_unverified = ncp.parse_detail_entry_lines(["雪原的历练", "小前适性", "经理的超能力 3★"], {})
        sp_map = {x["name"]: x for x in parsed_unverified["special_entries"]}
        self.assertIs(sp_map["雪原的历练"].get("star_verified"), False)
        self.assertIs(sp_map["小前适性"].get("star_verified"), False)
        self.assertNotIn("star_verified", sp_map["经理的超能力"])
        self.assertEqual(sp_map["经理的超能力"]["star"], 3)

        front_note = {
            "actor_id": 1029, "actor_name": "羽濑川", "score": 475, "rank": 7,
            "precision_layer": "visual_front",
            "special_entries": [
                {"entry_id": 0, "name": "雪原的历练", "star": 3, "type": 104},
                {"entry_id": 203, "name": "小前适性", "star": 2, "type": 3},
            ],
        }
        detail_inc = {
            "actor_id": 1029, "actor_name": "羽濑川", "score": 475, "rank": 7,
            "precision_layer": "visual_detail",
            "special_entries": parsed_unverified["special_entries"],
        }
        merged = na._merge_note_three_layer("v_borrow_x", front_note, detail_inc, incoming_layer="visual_detail")
        merged_sp = {x["name"]: x["star"] for x in merged["special_entries"]}
        self.assertEqual(merged_sp["雪原的历练"], 3)
        self.assertEqual(merged_sp["小前适性"], 2)
        self.assertEqual(merged_sp["经理的超能力"], 3)

        # 2) 实机居中详情弹窗像素数星直接识别 3★ 橙红星 RGB(236, 123, 68)
        w, h = 1920, 1080
        cx = w // 2
        popup = Image.new("RGB", (w, h), (78, 84, 96))  # 外围暗化背景
        dr = ImageDraw.Draw(popup)
        dr.rectangle((cx - 282, 142, cx + 282, 922), fill=(244, 246, 250), outline=(40, 48, 62), width=4)
        # 顶部评分 475 与角色名区（用 mock OCR 返回 羽濑川 + 词条无星文本）
        score_canvas = Image.new("RGB", (108, 60), (244, 246, 250))
        from _visual_test_helpers import draw_baked_digits
        draw_baked_digits(score_canvas, "475", 10, 14, dw=18, dh=28, gap=4, color=(22, 34, 54))
        popup.paste(score_canvas, (cx + 150, 230))
        # 中部基础属性 2 条黑线 + 下部「其他效果」1 行白框（y=640..700）
        for ly in (420, 480, 640, 700):
            dr.rectangle((cx - 252, ly, cx + 252, ly + 2), fill=(42, 46, 56))
        # 左侧雪原蓝小屋图标 + 右侧 3 颗 3★ 橙红星 RGB(236, 123, 68)
        dr.rectangle((cx - 236, 650, cx - 186, 692), fill=(36, 126, 198))
        for sx0 in (cx + 128, cx + 164, cx + 200):
            dr.rectangle((sx0, 656, sx0 + 22, 684), fill=(236, 123, 68))

        def _detail_ocr(im, _lang=None):
            iw, ih = im.size
            if ih < 90:
                return {"ok": True, "text": "羽濑川", "lines": ["羽濑川"]}
            return {"ok": True, "lines": ["雪原的历练"]}

        det_res = ncp._scan_real_note_detail_popup(
            popup,
            avatar_matcher=self.matcher,
            ocr_engine=local_ocr.LocalOcrEngine(backend=_detail_ocr),
        )
        self.assertIsNotNone(det_res)
        snow_sp = next(
            (x for x in det_res["detail_note"]["special_entries"] if x.get("name") == "雪原的历练"),
            None,
        )
        self.assertIsNotNone(snow_sp)
        self.assertEqual(snow_sp["star"], 3)
        self.assertNotIn("star_verified", snow_sp)

    def test_bottom_no_short_circuit_when_last_row_missing_card_and_widescreen_bag(self):
        """
        回归 Issue #38：
        1. 最末行漏检 1 张卡（last_row_cnt < col_cap, unmatched_slots=0）但右侧空槽或下方非空时，严禁短路判触底；
        2. 真正不满行触底（右侧空槽与下方全空）正常判触底；
        3. 1920×1009 (1.903) 无黑边宽屏笔记背包 6 列全部完整扫出不切边列。
        """
        bw = int(round(ncp.REAL_BAG_BOX_W_1080))
        hbox = 67
        actors = [1030, 1011, 1010, 1007, 1018, 1020, 1016, 1009, 1001, 1012, 1033, 1046]

        # 1) 满 2 行 12 张，把第 2 行第 6 张卡的 4 线横框擦掉（保留上方彩卡立绘像素），模拟滚屏丢线少检 1 卡
        img_miss_col6 = Image.new("RGB", (1920, 1080), (236, 243, 250))
        for idx, aid in enumerate(actors):
            r, col = idx // 6, idx % 6
            draw_real_4line_card(img_miss_col6, 435 + col * 232, bw, 305 + r * 285, hbox, {"actor_id": aid, "score": 650 - idx * 10, "rank": 7})
        # 仅擦除第 2 行第 6 列 stat_box 4 条横线（不删头像与卡体），使 col_spans 仅检出 5 列且 unmatched_slots==0
        bx0_c6 = 435 + 5 * 232
        ImageDraw.Draw(img_miss_col6).rectangle((bx0_c6 - 4, 305 + 285 - 4, bx0_c6 + bw + 4, 305 + 285 + hbox + 4), fill=(236, 243, 250))
        res_miss = ncp.scan_note_bag_frame(img_miss_col6, avatar_matcher=self.matcher)
        self.assertTrue(res_miss["valid"])
        self.assertEqual(len(res_miss["cards"]), 11)
        self.assertEqual(res_miss["unmatched_slots"], 0)
        self.assertFalse(res_miss["frame_at_bottom"], "漏检 1 卡绝不可短路误判触底")

        # 2) 真触底不满行（第 2 行仅 4 张卡，右侧 2 列与下方纯空白底板）
        img_true_short = Image.new("RGB", (1920, 1080), (236, 243, 250))
        for idx, aid in enumerate(actors[:10]):
            r, col = idx // 6, idx % 6
            draw_real_4line_card(img_true_short, 435 + col * 232, bw, 305 + r * 285, hbox, {"actor_id": aid, "score": 650 - idx * 10, "rank": 7})
        res_true_short = ncp.scan_note_bag_frame(img_true_short, avatar_matcher=self.matcher)
        self.assertTrue(res_true_short["valid"])
        self.assertEqual(len(res_true_short["cards"]), 10)
        self.assertTrue(res_true_short["frame_at_bottom"])

        # 3) Sebastian 实机宽屏分辨率 1920×1009 (extra ≈ 126px) 6 列笔记背包完整扫出
        w_ws, h_ws = 1920, 1009
        sx, sy, extra = ncp.note_ui_scale(w_ws, h_ws)
        bw_ws = int(round(ncp.REAL_BAG_BOX_W_1080 * sx))
        hbox_ws = int(round(67 * sy))
        pitch_ws = int(round(232 * sx))
        for anchor_name, x_start in (
            ("left_anchored", int(round(405 * sx))),
            ("centered", int(round(435 * sx + extra * 0.5))),
        ):
            with self.subTest(widescreen_bag=anchor_name):
                img_ws = Image.new("RGB", (w_ws, h_ws), (236, 243, 250))
                for col, aid in enumerate(actors[:6]):
                    draw_real_4line_card(
                        img_ws,
                        x_start + col * pitch_ws,
                        bw_ws,
                        int(round(305 * sy)),
                        hbox_ws,
                        {"actor_id": aid, "score": 660 - col * 10, "rank": 7},
                    )
                res_ws = ncp.scan_note_bag_frame(img_ws, avatar_matcher=self.matcher)
                self.assertTrue(res_ws["valid"])
                self.assertEqual(len(res_ws["cards"]), 6, f"{anchor_name} cut off column at 1920x1009")

    def test_small_window_618p_and_cyan_aa_stat_box_detection_and_score_upscale(self):
        """
        回归 Issue #63：
        1. 720p/618p 缩放下，顶边灰化细线 (luma~167) 与底边紧贴青蓝评分条的抗锯齿色偏 (chroma~95) 不得漏行或截短列宽；
        2. 1098×618 小窗下 <22px 高的极小评分条通过 2× 上采样保持 3 位数评分稳定读出。
        """
        # 1) 构造 1098×618 小窗比例的 4 线属性盒：顶边灰化 RGB(159,168,179) (lu=166.6)，底边青蓝抗锯齿 RGB(65,157,157) (ch=92, lu=129.5)
        img = Image.new("RGB", (400, 200), (242, 245, 250))
        dr = ImageDraw.Draw(img)
        bx0, bx1 = 80, 162  # bw = 83px（对应 1098×618 借用卡属性盒宽度）
        y1, y2, y3, y4 = 60, 74, 76, 90
        dr.rectangle((bx0, y1, bx1, y4), fill=(252, 253, 255))
        dr.line((bx0, y1, bx1, y1), fill=(159, 168, 179))
        dr.line((bx0, y2, bx1, y2), fill=(118, 128, 142))
        dr.line((bx0, y3, bx1, y3), fill=(118, 128, 142))
        dr.line((bx0, y4, bx1, y4), fill=(65, 157, 157))
        # 底边下方铺彩卡青蓝底，模拟真实评分条紧贴 y4
        dr.rectangle((bx0, y4 + 1, bx1, y4 + 18), fill=(132, 232, 224))

        rows = ncp.detect_real_stat_box_rows(
            img, 40, 360, 20, 160, min_box_h=21.0, max_box_h=38.0, min_run_px=38.0
        )
        self.assertEqual(rows, [(y1, y2, y3, y4)])
        cols = ncp._detect_stat_box_cols_on_row(img, y1, y4, 40, 360, expected_w=83.0)
        self.assertEqual(len(cols), 1)
        self.assertLessEqual(abs(cols[0][0] - bx0), 1)
        self.assertLessEqual(abs(cols[0][1] - bx1), 1)

        # 2) 将 1080p 渲染的清晰卡片缩小至 618p 比例（约 0.572×），验证整卡扫描与评分数字准确无误
        full = Image.new("RGB", (1920, 1080), (236, 243, 250))
        bw_1080 = int(round(ncp.REAL_BAG_BOX_W_1080))
        draw_real_4line_card(full, 435, bw_1080, 305, 67, {"actor_id": 1001, "score": 611, "rank": 7})
        draw_real_4line_card(full, 435 + 232, bw_1080, 305, 67, {"actor_id": 1002, "score": 606, "rank": 7})
        small = full.resize((1098, 618), Image.Resampling.LANCZOS)
        res_small = ncp.scan_note_bag_frame(small, avatar_matcher=self.matcher)
        self.assertTrue(res_small["valid"])
        scores = sorted(int(c["score"]) for c in res_small["cards"])
        self.assertEqual(scores, [606, 611])

    def test_red_card_border_bg_flood_suppresses_1011_bleed_and_match_unreleased_guard(self):
        """
        回归 Issue #68：
        1. 6 阶红卡外围橙红渐变底色经边界连通剔除后，灰/白发及暖色系角色（1007 闪堂、1036 和歌、1042 远野）
           稳定命中原角色，不被橙发带/白红球衣角色（1011 羽田）抢认；
        2. 彩卡上红球衣角色（1001 澪奈、1012 望月）受 upper_sides 播种保护，不误吃球衣；
        3. 像素 NCC 路径 CharacterAvatarMatcher.match() 与直方图路径对齐，隔离未实装角色（如 1044 伊吹）。
        """
        def _make_card_with_bg(aid: int, style: str) -> Image.Image:
            cw, ch = 180, 200
            card = Image.new("RGB", (cw, ch), (255, 255, 255))
            px = card.load()
            for y in range(int(ch * 0.50)):
                for x in range(cw):
                    if style == "red":
                        t = (x / cw) * 0.4 + (y / (ch * 0.5)) * 0.6
                        px[x, y] = (
                            min(255, int(215 * (0.90 + 0.16 * t))),
                            min(255, int(104 * (0.85 + 0.28 * t))),
                            min(255, int(70 * (0.82 + 0.32 * t))),
                        )
                    else:
                        t = x / cw
                        px[x, y] = (245, 232, 130) if t < 0.35 else ((145, 235, 210) if t < 0.70 else (230, 175, 240))
            with Image.open(find_head_path(aid)) as hd:
                rgba = hd.convert("RGBA").resize((int(cw * 0.33), int(ch * 0.41)), Image.Resampling.BILINEAR)
                card.paste(rgba, (int(cw * 0.085), int(ch * 0.075)), rgba)
            return card

        for aid in (1007, 1036, 1042):
            m_red = self.matcher.match_real_card(_make_card_with_bg(aid, "red"))
            self.assertIsNotNone(m_red, f"red card for {aid} should match")
            self.assertEqual(m_red["actor_id"], aid)

        for aid in (1001, 1012):
            m_rb = self.matcher.match_real_card(_make_card_with_bg(aid, "rainbow"))
            self.assertIsNotNone(m_rb, f"rainbow card for {aid} should match")
            self.assertEqual(m_rb["actor_id"], aid)
            self.assertGreater(m_rb["gap"], 0.10)

        # 像素 NCC 路径未实装角色隔离：1044（released=False）仅略高于 1007 时不得抢认或压死 gap
        custom_am = nvs.CharacterAvatarMatcher(heads_dir="", card_avatars_dir="", chars_file=nvs.CHAR_DB_FILE)
        custom_am.ensure_loaded()
        self.assertIn(1044, custom_am.unreleased_actor_ids)
        q_img = Image.new("RGB", (32, 32), (80, 90, 100))
        q_px = q_img.load()
        for y in range(32):
            for x in range(32):
                q_px[x, y] = (40 + x * 5, 50 + y * 5, 110)
        idxs = list(range(32 * 32))
        cpx = ncp.img_pixels(q_img)
        luma = [0.299 * r + 0.587 * g + 0.114 * b for (r, g, b) in cpx]
        lm = sum(luma) / len(luma)
        lz = [v - lm for v in luma]
        ln = (sum(v * v for v in lz) ** 0.5) or 1.0
        unit_q = [v / ln for v in lz]
        # 构造与 unit_q 正交的扰动向量
        orth = [1.0 if i % 2 == 0 else -1.0 for i in range(len(unit_q))]
        proj = sum(a * b for a, b in zip(orth, unit_q))
        orth = [a - proj * b for a, b in zip(orth, unit_q)]
        on = (sum(v * v for v in orth) ** 0.5) or 1.0
        unit_o = [v / on for v in orth]

        def _mix(c_q: float) -> list[float]:
            c_o = (max(0.0, 1.0 - c_q * c_q)) ** 0.5
            return [c_q * a + c_o * b for a, b in zip(unit_q, unit_o)]

        v_unrel = _mix(0.62)  # 1044 未实装略高于 1007，但远低于压倒性阈值 0.85
        v_rel1 = _mix(0.60)   # 1007 已实装第一名
        v_rel2 = _mix(0.45)   # 1011 已实装第二名
        dummy_rgb = [0.0] * (3 * len(idxs))
        custom_am.templates = {
            1044: [("head", idxs, dummy_rgb, v_unrel)],
            1007: [("head", idxs, dummy_rgb, v_rel1)],
            1011: [("head", idxs, dummy_rgb, v_rel2)],
        }
        m_ncc = custom_am.match(q_img, is_gray=True, min_score=0.42, min_gap=0.015)
        self.assertIsNotNone(m_ncc)
        self.assertEqual(m_ncc["actor_id"], 1007)
        self.assertGreater(m_ncc["gap"], 0.10)

    def test_issue73_hinata_1047_released_and_matched(self) -> None:
        """Issue #73-A 回归：1047 日向 巡已实装(released=True)，不得落入未实装角色隔离门控被压成毒岛。"""
        self.matcher.ensure_loaded()
        self.assertNotIn(1047, self.matcher.unreleased_actor_ids)
        head_path = os.path.join(nvs.HEADS_DIR, "portrait_head_1047_日向.png")
        self.assertTrue(os.path.isfile(head_path))
        head = Image.open(head_path).convert("RGBA")
        for bg in ((245, 245, 245), (210, 80, 80), (235, 215, 245)):
            canvas = Image.new("RGB", head.size, bg)
            canvas.paste(head, (0, 0), head)
            shifted = canvas.crop((10, 0, 240, 230))
            m = self.matcher.match(shifted)
            self.assertIsNotNone(m)
            self.assertEqual(m["actor_id"], 1047)
            self.assertGreater(m["gap"], 0.08)

    def test_released_characters_portrait_head_not_q_placeholder(self) -> None:
        """L1 防呆门禁：所有 released=True 的已实装球员，其 portrait_head 严禁拿 Q 版 q_head_s 占位充数（相关系数须 < 0.75）。"""
        import glob
        import json

        with open(nvs.CHAR_DB_FILE, encoding="utf-8") as f:
            chars = json.load(f)
        bad_heads: list[str] = []
        for c in chars:
            if c.get("kind") != "player" or c.get("released") is not True:
                continue
            cid = int(c["id"])
            matches = sorted(glob.glob(os.path.join(nvs.HEADS_DIR, f"portrait_head_{cid}_*.png")))
            self.assertTrue(matches, f"released 球员 {cid} 缺少 portrait_head 文件")
            hp = matches[0]
            qh = hp.replace("portrait_head_", "q_head_s_")
            if not os.path.isfile(qh):
                continue
            im1 = Image.open(hp).convert("RGB").resize((32, 32))
            im2 = Image.open(qh).convert("RGB").resize((32, 32))
            p1 = [v for px in ncp.img_pixels(im1) for v in px]
            p2 = [v for px in ncp.img_pixels(im2) for v in px]
            m1, m2 = sum(p1) / len(p1), sum(p2) / len(p2)
            num = sum((a - m1) * (b - m2) for a, b in zip(p1, p2))
            den = ((sum((a - m1) ** 2 for a in p1) ** 0.5) * (sum((b - m2) ** 2 for b in p2) ** 0.5)) + 1e-9
            corr = num / den
            if corr >= 0.75:
                bad_heads.append(f"{os.path.basename(hp)}(corr={corr:.3f})")
        self.assertEqual(bad_heads, [], f"检测到已实装角色仍在使用 Q 版假占位图: {bad_heads}")

    def test_issue79_fujimatsu_and_warm_hair_rainbow_red_no_busujima_hijack(self) -> None:
        """
        Issue #79 回归：
        1. 暖红/橘发角色（1014 藤松、1009 克拉丽丝、1038 降旗、1001 澪奈）在 7 阶彩卡（含左侧大面积彩虹渐变与右侧粉紫斜角）
           与 6 阶红卡下均精准命中本尊，绝不被 1018 毒岛 / 1047 日向等带背景 card_avatar 劫持；
        2. 7 阶彩卡背景去背绝不误吞橘红头发。
        """
        def _make_card(aid: int, style: str, *, expose_bg_shift: bool = False) -> Image.Image:
            cw, ch = 120, 140
            card = Image.new("RGB", (cw, ch), (248, 250, 253))
            px = card.load()
            for y in range(int(ch * 0.50)):
                for x in range(cw):
                    if style == "rainbow":
                        fx, fy = x / max(1, cw - 1), y / max(1, int(ch * 0.50) - 1)
                        px[x, y] = (
                            int(max(0, min(255, 250 * (1.0 - 0.65 * fy) + 25 * fx))),
                            int(max(0, min(255, 235 * (1.0 - 0.20 * fx) - 20 * fy))),
                            int(max(0, min(255, 65 + 185 * fy + 45 * fx))),
                        )
                    else:
                        t = (x / cw) * 0.4 + (y / (ch * 0.5)) * 0.6
                        px[x, y] = (
                            min(255, int(218 * (0.90 + 0.14 * t))),
                            min(255, int(106 * (0.85 + 0.26 * t))),
                            min(255, int(72 * (0.82 + 0.30 * t))),
                        )
            draw = ImageDraw.Draw(card)
            draw.polygon(
                [(int(cw * 0.36), int(ch * 0.48)), (int(cw * 0.44), int(ch * 0.22)), (int(cw * 0.44), int(ch * 0.48))],
                fill=(225, 130, 230),
            )
            with Image.open(find_head_path(aid)) as hd:
                if expose_bg_shift:
                    rgba = hd.convert("RGBA").resize((int(cw * 0.29), int(ch * 0.36)), Image.Resampling.BILINEAR)
                    card.paste(rgba, (int(cw * 0.16), int(ch * 0.10)), rgba)
                else:
                    rgba = hd.convert("RGBA").resize((int(cw * 0.33), int(ch * 0.41)), Image.Resampling.BILINEAR)
                    card.paste(rgba, (int(cw * 0.085), int(ch * 0.075)), rgba)
            return card

        for aid in (1014, 1009, 1038, 1001):
            for style, br in (("rainbow", 7), ("red", 6)):
                for shift in (False, True):
                    card = _make_card(aid, style, expose_bg_shift=shift)
                    m = self.matcher.match_real_card(card, is_gray=False, border_rank=br)
                    self.assertIsNotNone(m, f"aid={aid} style={style} shift={shift} should match")
                    self.assertEqual(
                        m["actor_id"],
                        aid,
                        f"aid={aid} style={style} shift={shift} 被误识为 {m['actor_id']}({m['actor_name']}) conf={m['confidence']}",
                    )

    def test_color_hist_pure_head_domain_and_card_avatars_self_match_guard(self) -> None:
        """
        防毒岛/日向「域偏移黑洞」门禁：
        1. 任何拥有官方透明底 portrait_head 的角色，其 color_hist_templates 严禁混入不透明带背景 card_avatar 模板（必须恰好 1 份）；
        2. 现存全部 data/hoopgirls/card_avatars/*.png 实机裁片，在全服公平透明底主轨下必须 100% 精准命中本尊。
        """
        import glob

        self.matcher.ensure_loaded()
        for p in sorted(glob.glob(os.path.join(nvs.HEADS_DIR, "portrait_head_*.png"))):
            aid = int(os.path.basename(p).split("_")[2])
            self.assertEqual(
                len(self.matcher.color_hist_templates.get(aid, [])),
                1,
                f"角色 {aid} 已有透明底 portrait_head，禁止混入不透明 card_avatar 污染 color_hist_templates",
            )

        for p in sorted(glob.glob(os.path.join(nvs.CARD_AVATARS_DIR, "*.png"))):
            bn = os.path.basename(p)
            true_aid = int(bn.split("_")[0])
            style = "red" if "_red" in bn.lower() else "rainbow"
            with Image.open(p) as im:
                rgb = im.convert("RGB")
                w, h = rgb.size
                m = self.matcher.match_color_hist(
                    rgb.crop((0, 0, w, int(h * 0.68))),
                    rgb.crop((0, int(h * 0.68), w, h)),
                    mask_tl_badge=False,
                    card_bg_style=style,
                )
            self.assertIsNotNone(m, f"实机样本 {bn} 在纯透明底主轨下未命中")
            self.assertEqual(
                m["actor_id"],
                true_aid,
                f"实机样本 {bn} 应命中 {true_aid}，实得 {m['actor_id']}({m['actor_name']}) conf={m['confidence']}",
            )

    def test_all_released_actors_rainbow_and_red_confusion_guard(self) -> None:
        """
        全服已实装角色防串扰混淆矩阵门禁（未来新转正角色自动受检）：
        遍历 characters.json 全部 released=True 球员，在 7 阶彩卡与 6 阶红卡标准卡片合成下必须 100% 精准命中本尊，
        杜绝「修一个角色或调一次去背阈值导致其他角色批量漂移成毒岛/某黑洞角色」的回归。
        """
        import json

        with open(nvs.CHAR_DB_FILE, encoding="utf-8") as f:
            chars = json.load(f)
        released_ids = sorted(
            int(c["id"]) for c in chars if c.get("kind") == "player" and c.get("released") is True
        )
        self.assertGreaterEqual(len(released_ids), 40)

        def _synth(aid: int, style: str) -> Image.Image:
            cw, ch = 120, 140
            card = Image.new("RGB", (cw, ch), (248, 250, 253))
            px = card.load()
            for y in range(int(ch * 0.50)):
                for x in range(cw):
                    if style == "rainbow":
                        fx, fy = x / max(1, cw - 1), y / max(1, int(ch * 0.50) - 1)
                        px[x, y] = (
                            int(max(0, min(255, 250 * (1.0 - 0.65 * fy) + 25 * fx))),
                            int(max(0, min(255, 235 * (1.0 - 0.20 * fx) - 20 * fy))),
                            int(max(0, min(255, 65 + 185 * fy + 45 * fx))),
                        )
                    else:
                        t = (x / cw) * 0.4 + (y / (ch * 0.5)) * 0.6
                        px[x, y] = (
                            min(255, int(218 * (0.90 + 0.14 * t))),
                            min(255, int(106 * (0.85 + 0.26 * t))),
                            min(255, int(72 * (0.82 + 0.30 * t))),
                        )
            with Image.open(find_head_path(aid)) as hd:
                rgba = hd.convert("RGBA").resize((int(cw * 0.33), int(ch * 0.41)), Image.Resampling.BILINEAR)
                card.paste(rgba, (int(cw * 0.085), int(ch * 0.075)), rgba)
            return card

        failures: list[str] = []
        for aid in released_ids:
            for style, br in (("rainbow", 7), ("red", 6)):
                m = self.matcher.match_real_card(_synth(aid, style), is_gray=False, border_rank=br)
                if not m:
                    failures.append(f"{aid}({style})->None")
                elif m["actor_id"] != aid:
                    failures.append(f"{aid}({style})->{m['actor_id']}({m['actor_name']},conf={m['confidence']})")
        self.assertEqual(failures, [], f"全服已实装角色防串扰体检失败: {failures}")


if __name__ == "__main__":
    unittest.main()
