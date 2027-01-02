# -*- coding: utf-8 -*-
"""
test_store_visual_parser.py — 商店详情按需 OCR 解析器、防错位绑定与异步控制器单元测试。

全程离线使用 PIL 合成 16:9 商店画面与 Mock OCR 引擎，零抢屏、零外网、秒级完成。
"""
from __future__ import annotations

import json
import os
import sys
import threading
import unittest

from PIL import Image, ImageDraw

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "src")
SRC_EXP = os.path.join(SRC, "experimental")
for _p in (SRC, SRC_EXP):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import crowd_dict  # noqa: E402
import edu_state_machine as esm  # noqa: E402
import ev.primitives as ev_prim  # noqa: E402
import store_visual_parser as svp  # noqa: E402


def _make_synthetic_store_frame(
    *,
    width: int = 1600,
    height: int = 900,
    titlebar_px: int = 0,
    selected_slot: int | None = 2,
    rarity: str = "gold",
    panel_open: bool = True,
    with_flame_bubble: bool = True,
) -> Image.Image:
    """合成高保真 16:9（可选带窗口标题栏）商店界面用于像素门禁与黄框定位单测。"""
    total_h = height + titlebar_px
    im = Image.new("RGB", (width, total_h), (42, 54, 72))
    draw = ImageDraw.Draw(im)

    if titlebar_px > 0:
        draw.rectangle([0, 0, width, titlebar_px], fill=(24, 24, 28))

    def _rect(roi: tuple[float, float, float, float]) -> tuple[int, int, int, int]:
        x0, y0, x1, y1 = roi
        return (
            int(round(width * x0)),
            titlebar_px + int(round(height * y0)),
            int(round(width * x1)),
            titlebar_px + int(round(height * y1)),
        )

    # 左侧 2×3 货架底卡
    rarity_band_color = {
        "gold": (245, 200, 62),
        "purple": (188, 156, 232),
        "blue": (150, 208, 242),
    }.get(rarity, (220, 224, 230))

    for ri, (ry0, ry1) in enumerate(svp.STORE_GRID_ROWS):
        for ci, (cx0, cx1) in enumerate(svp.STORE_GRID_COLS):
            idx = ri * 3 + ci
            x0, y0, x1, y1 = _rect((cx0, ry0, cx1, ry1))
            draw.rectangle([x0, y0, x1, y1], fill=(245, 244, 240))
            # 品质横条（剩余:N 区域）
            by0 = y0 + int((y1 - y0) * 0.62)
            by1 = y0 + int((y1 - y0) * 0.76)
            band_col = rarity_band_color if idx == selected_slot else (190, 205, 220)
            draw.rectangle([x0 + 4, by0, x1 - 4, by1], fill=band_col)
            # 若为选中格，绘制四个醒目金黄 L 型拐角
            if selected_slot is not None and idx == selected_slot:
                cw = x1 - x0
                ch = y1 - y0
                arm_w = max(14, int(cw * 0.14))
                arm_h = max(14, int(ch * 0.14))
                thick = max(6, int(cw * 0.045))
                ycol = (252, 220, 20)
                # 左上
                draw.rectangle([x0, y0, x0 + arm_w, y0 + thick], fill=ycol)
                draw.rectangle([x0, y0, x0 + thick, y0 + arm_h], fill=ycol)
                # 右上
                draw.rectangle([x1 - arm_w, y0, x1, y0 + thick], fill=ycol)
                draw.rectangle([x1 - thick, y0, x1, y0 + arm_h], fill=ycol)
                # 左下
                draw.rectangle([x0, y1 - thick, x0 + arm_w, y1], fill=ycol)
                draw.rectangle([x0, y1 - arm_h, x0 + thick, y1], fill=ycol)
                # 右下
                draw.rectangle([x1 - arm_w, y1 - thick, x1, y1], fill=ycol)
                draw.rectangle([x1 - thick, y1 - arm_h, x1, y1], fill=ycol)

    if panel_open:
        px0, py0, px1, py1 = _rect(svp.STORE_DETAIL_PANEL_ROI)
        draw.rectangle([px0, py0, px1, py1], fill=(246, 250, 254))
        bx0, by0, bx1, by1 = _rect(svp.STORE_DETAIL_PRICE_ROI)
        draw.rectangle([bx0, by0, bx1, by1], fill=(252, 226, 78))
        if with_flame_bubble:
            dx0, dy0, dx1, dy1 = _rect(svp.STORE_DETAIL_DESC_ROI)
            fx0 = dx0 + int((dx1 - dx0) * 0.42)
            fx1 = dx0 + int((dx1 - dx0) * 0.58)
            fy0 = dy0 + int((dy1 - dy0) * 0.58)
            fy1 = dy0 + int((dy1 - dy0) * 0.85)
            draw.rectangle([fx0, fy0, fx1, fy1], fill=(248, 118, 28))

    return im


class _FakeStoreOcrEngine:
    """按裁剪宽高比/调用次序返回可控 OCR 文本的轻量替身。"""

    def __init__(self, responses: list[dict]) -> None:
        self._responses = list(responses)
        self.calls = 0

    def recognize_text(self, crop) -> dict:
        idx = self.calls
        self.calls += 1
        if idx < len(self._responses):
            return dict(self._responses[idx])
        return {"ok": False, "text": "", "lines": [], "confidence": 0.0}


class TestStoreVisualParser(unittest.TestCase):
    def test_release_manifest_public_graduation(self) -> None:
        """刀 2 转正校验：store_visual_parser.py 与其单测已迁出 experimental 并正式登记进公开版白名单。"""
        mf_path = os.path.join(ROOT, "packaging", "release_manifest.json")
        with open(mf_path, "r", encoding="utf-8") as f:
            mf = json.load(f)
        self.assertIn("src/store_visual_parser.py", mf["public_src_files"])
        self.assertNotIn("src/experimental/store_visual_parser.py", mf["public_src_files"])
        self.assertIn("tests/test_store_visual_parser.py", mf["public_tests"])
        self.assertIn("src/experimental", mf["private_forbidden_paths"])
        self.assertFalse(os.path.exists(os.path.join(ROOT, "src", "experimental", "store_visual_parser.py")))

    def test_slot_yellow_corner_detection_all_6_slots_and_titlebar_strip(self) -> None:
        for slot_i in range(6):
            im = _make_synthetic_store_frame(
                selected_slot=slot_i,
                rarity="gold" if slot_i == 2 else ("purple" if slot_i == 4 else "blue"),
                titlebar_px=30 if slot_i % 2 == 0 else 0,
            )
            norm = svp.normalize_store_frame(im)
            self.assertEqual(norm.size, (1600, 900))
            open_ok, w_r, b_r = svp.detect_detail_panel_open(norm)
            self.assertTrue(open_ok, f"slot={slot_i} panel should open (w={w_r}, b={b_r})")
            det = svp.detect_store_selected_slot(norm)
            self.assertTrue(det["ok"], f"slot={slot_i} det={det}")
            self.assertEqual(det["slot_idx"], slot_i)
            if slot_i == 2:
                self.assertEqual(det["rarity"], "gold")
            elif slot_i == 4:
                self.assertEqual(det["rarity"], "purple")
            else:
                self.assertEqual(det["rarity"], "blue")

        # 无黄框应拒检
        im_none = _make_synthetic_store_frame(selected_slot=None)
        det_none = svp.detect_store_selected_slot(svp.normalize_store_frame(im_none))
        self.assertFalse(det_none["ok"])
        self.assertIsNone(det_none["slot_idx"])

        # 面板未开应极速拦截
        im_closed = _make_synthetic_store_frame(panel_open=False)
        open_ok, _, _ = svp.detect_detail_panel_open(svp.normalize_store_frame(im_closed))
        self.assertFalse(open_ok)

    def test_parse_slot_bottom_ocr_variants(self) -> None:
        r1 = svp.parse_slot_bottom_ocr(["剩余:1", "50", "20"], expected_unit_price=20)
        self.assertEqual(r1, {"stock": 1, "orig_price": 50, "slot_price": 20})

        # OCR 粘连实机形态 `5020` / `11080`
        r2 = svp.parse_slot_bottom_ocr(["剩余:1", "5020"], expected_unit_price=20)
        self.assertEqual(r2, {"stock": 1, "orig_price": 50, "slot_price": 20})

        r3 = svp.parse_slot_bottom_ocr(["剩余：2", "11080"], expected_unit_price=80)
        self.assertEqual(r3, {"stock": 2, "orig_price": 110, "slot_price": 80})

        # 无折扣 0 元
        r4 = svp.parse_slot_bottom_ocr(["剩余:1", "0"], expected_unit_price=0)
        self.assertEqual(r4, {"stock": 1, "orig_price": 0, "slot_price": 0})

        # 0 金赠礼「免费」文案（含原价划线 + 「免费」及噪点数字防御）
        r5 = svp.parse_slot_bottom_ocr(["剩余:5", "免费"], expected_unit_price=0)
        self.assertEqual(r5, {"stock": 5, "orig_price": 0, "slot_price": 0})

        r6 = svp.parse_slot_bottom_ocr(["剩余:5", "50", "免费"], expected_unit_price=0)
        self.assertEqual(r6, {"stock": 5, "orig_price": 50, "slot_price": 0})

        r7 = svp.parse_slot_bottom_ocr(["剩余:15", "60 免费"], expected_unit_price=0)
        self.assertEqual(r7, {"stock": 15, "orig_price": 60, "slot_price": 0})

        r8 = svp.parse_slot_bottom_ocr(["剩余:5", "免费 1"], expected_unit_price=0)
        self.assertEqual(r8, {"stock": 5, "orig_price": 0, "slot_price": 0})

        self.assertEqual(svp._parse_int_from_ocr(["免费"], allow_free=True), 0)
        self.assertIsNone(svp._parse_int_from_ocr(["免费"], allow_free=False))

    def test_borderless_ultrawide_2560x1372_and_scrolled_dynamic_slot(self) -> None:
        """无黑边 2560×1372 居中 16:9 映射与 >6 件滚动货架动态选中黄框定位。"""
        # 1) 构造内容居中于 16:9 盒 (60, 0, 2439, 1372) 的无黑边宽屏 2560×1372 画面
        inner = _make_synthetic_store_frame(width=2439, height=1372, selected_slot=0, rarity="purple")
        wide = Image.new("RGB", (2560, 1372), (65, 92, 128))  # 非黑背景，确保 normalize_game_frame 不裁黑边
        wide.paste(inner, (60, 0))
        norm = svp.normalize_store_frame(wide)
        self.assertEqual(norm.size, (2560, 1372))
        open_ok, _, _ = svp.detect_detail_panel_open(norm)
        self.assertTrue(open_ok)
        det = svp.detect_store_selected_slot(norm)
        self.assertTrue(det["ok"], det)
        self.assertEqual(det["slot_idx"], 0)
        self.assertEqual(det["slot_mode"], "fixed_grid")
        self.assertEqual(det["rarity"], "purple")

        # 2) 构造货架向下滚动约半个槽高（ry0=0.395, ry1=0.684）的 2560×1372 无黑边宽屏画面
        inner_scroll = Image.new("RGB", (2439, 1372), (42, 54, 72))
        draw = ImageDraw.Draw(inner_scroll)
        cx0, cx1 = svp.STORE_GRID_COLS[1]
        ry0, ry1 = 0.395, 0.395 + svp.STORE_GRID_STD_SLOT_H
        x0, y0 = int(round(2439 * cx0)), int(round(1372 * ry0))
        x1, y1 = int(round(2439 * cx1)), int(round(1372 * ry1))
        draw.rectangle([x0, y0, x1, y1], fill=(245, 244, 240))
        draw.rectangle([x0 + 4, y0 + int((y1 - y0) * 0.62), x1 - 4, y0 + int((y1 - y0) * 0.76)], fill=(245, 200, 62))
        cw, ch = x1 - x0, y1 - y0
        arm_w, arm_h, thick = max(14, int(cw * 0.14)), max(14, int(ch * 0.14)), max(6, int(cw * 0.045))
        ycol = (252, 220, 20)
        for rect in (
            [x0, y0, x0 + arm_w, y0 + thick],
            [x0, y0, x0 + thick, y0 + arm_h],
            [x1 - arm_w, y0, x1, y0 + thick],
            [x1 - thick, y0, x1, y0 + arm_h],
            [x0, y1 - thick, x0 + arm_w, y1],
            [x0, y1 - arm_h, x0 + thick, y1],
            [x1 - arm_w, y1 - thick, x1, y1],
            [x1 - thick, y1 - arm_h, x1, y1],
        ):
            draw.rectangle(rect, fill=ycol)
        px0, py0, px1, py1 = (
            int(round(2439 * svp.STORE_DETAIL_PANEL_ROI[0])),
            int(round(1372 * svp.STORE_DETAIL_PANEL_ROI[1])),
            int(round(2439 * svp.STORE_DETAIL_PANEL_ROI[2])),
            int(round(1372 * svp.STORE_DETAIL_PANEL_ROI[3])),
        )
        draw.rectangle([px0, py0, px1, py1], fill=(246, 250, 254))
        bx0, by0, bx1, by1 = (
            int(round(2439 * svp.STORE_DETAIL_PRICE_ROI[0])),
            int(round(1372 * svp.STORE_DETAIL_PRICE_ROI[1])),
            int(round(2439 * svp.STORE_DETAIL_PRICE_ROI[2])),
            int(round(1372 * svp.STORE_DETAIL_PRICE_ROI[3])),
        )
        draw.rectangle([bx0, by0, bx1, by1], fill=(252, 226, 78))

        wide_scroll = Image.new("RGB", (2560, 1372), (65, 92, 128))
        wide_scroll.paste(inner_scroll, (60, 0))
        norm_s = svp.normalize_store_frame(wide_scroll)
        det_s = svp.detect_store_selected_slot(norm_s)
        self.assertTrue(det_s["ok"], det_s)
        self.assertEqual(det_s["slot_mode"], "dynamic_scroll")
        self.assertEqual(det_s["rarity"], "gold")
        bx = det_s["slot_box_rel"]
        self.assertIsNotNone(bx)
        self.assertAlmostEqual(bx[0], cx0, delta=0.005)
        self.assertAlmostEqual(bx[2], cx1, delta=0.005)
        self.assertAlmostEqual(bx[1], ry0, delta=0.020)
        self.assertAlmostEqual(bx[3], ry1, delta=0.020)

        # 端到端：滚动态 + 0 金「免费」按钮赠礼 + 数量 5 -> 成功绑定未知项 39227
        st = esm.make_initial_state()
        st["chapter_cfg_id"] = 6
        st["round"] = 14
        st["store_ppa"] = {2: 25, 3: 25, 4: 25, 5: 25}
        st["store_items"] = [{"id": 39227, "num": 5, "price": 0, "orig_price": 0, "frozen": False}]
        fake_ocr_free = _FakeStoreOcrEngine([
            {"ok": True, "text": "雪原赠礼", "lines": ["雪原赠礼"], "confidence": 0.99},
            {"ok": True, "text": "免费", "lines": ["免费"], "confidence": 0.99},
            {"ok": True, "text": "5", "lines": ["5"], "confidence": 0.99},
            {"ok": True, "text": "剩余:5 免费", "lines": ["剩余:5", "免费"], "confidence": 0.99},
            {"ok": True, "text": "防守+46", "lines": ["防守+46"], "confidence": 0.98},
        ])
        parsed_free = svp.parse_store_detail_frame(
            wide_scroll,
            store_items=st["store_items"],
            state=st,
            ocr_engine=fake_ocr_free,
        )
        self.assertTrue(parsed_free["ok"], parsed_free)
        self.assertEqual(parsed_free["item_id"], 39227)
        self.assertEqual(parsed_free["unit_price"], 0)
        self.assertEqual(parsed_free["slot_mode"], "dynamic_scroll")
        self.assertEqual(parsed_free["learned_entry"]["stat"], 103)
        self.assertEqual(parsed_free["learned_entry"]["gain"], 46)

    def test_parse_store_detail_text_families_and_side_effect_guard(self) -> None:
        # 1) 随机单维区间 + 火焰泡（拉丝昆布汁原型）
        p1 = svp.parse_store_detail_text(
            "拉丝昆布汁",
            ["随机一个属性+30~80", "+25"],
            store_ppa={2: 86, 3: 86, 4: 86, 5: 86},
            has_ppa_bubble_color=True,
            card_rarity="gold",
        )
        self.assertTrue(p1["ok"])
        self.assertEqual(p1["cat"], "stat")
        self.assertEqual(p1["mode"], "random_1")
        self.assertEqual(p1["gain"], 55)
        self.assertEqual(p1["gain_min"], 30)
        self.assertEqual(p1["gain_max"], 80)
        self.assertTrue(p1["is_probabilistic"])
        self.assertTrue(p1["uses_store_ppa"])
        self.assertEqual(p1["ppa_bucket"], 4)
        self.assertFalse(p1["approx"])

        # 2) 固定单属性 + 无火焰泡在有 PPA 条件下 -> uses_store_ppa=False
        p2 = svp.parse_store_detail_text(
            "投射秘籍",
            ["投射+40"],
            store_ppa={2: 50, 3: 50, 4: 50},
            has_ppa_bubble_color=False,
        )
        self.assertTrue(p2["ok"])
        self.assertEqual(p2["mode"], "single")
        self.assertEqual(p2["stat"], 101)
        self.assertEqual(p2["gain"], 40)
        self.assertFalse(p2["uses_store_ppa"])
        self.assertFalse(p2["is_probabilistic"])

        # 3) 全属性固定
        p3 = svp.parse_store_detail_text("全能饮料", ["全属性+15", "+6"], store_ppa={2: 40}, card_rarity="blue")
        self.assertTrue(p3["ok"])
        self.assertEqual(p3["mode"], "all_6")
        self.assertEqual(p3["per_stat"], 15)
        self.assertEqual(p3["gain"], 90)
        self.assertTrue(p3["uses_store_ppa"])
        self.assertEqual(p3["ppa_bucket"], 2)

        # 4) 精力 + 精力上限
        p4 = svp.parse_store_detail_text("特大能量饮", ["精力+50，精力上限+10"])
        self.assertTrue(p4["ok"])
        self.assertEqual(p4["cat"], "stamina")
        self.assertEqual(p4["ps"], 50)
        self.assertEqual(p4["max_ps"], 10)
        self.assertEqual(p4["ps_cap_delta"], 10)
        self.assertFalse(p4["approx"])

        # 5) 负代价关键词必须强制降级 approx=True（禁止 gold 上报）
        p5 = svp.parse_store_detail_text("禁忌秘药", ["随机一个属性+60，消耗精力-20"])
        self.assertTrue(p5["ok"])
        self.assertTrue(p5["approx"])
        self.assertEqual(p5["reason"], "unparsed_side_effect_approx")

        # 6) 复合多家族道具降级 approx=True
        p6 = svp.parse_store_detail_text("巧克力夹心薄饼", ["精力+120，随机一个属性+30"])
        self.assertTrue(p6["ok"])
        self.assertTrue(p6["approx"])
        self.assertEqual(p6["reason"], "compound_effect_approx")

        # 7) 脏标题（HUD 胶囊 / 编号）拦截
        for bad_t in ("#31216", "31216", "先买①大乐透", "暂无必买", "  "):
            pb = svp.parse_store_detail_text(bad_t, ["投射+30"], item_id=31216)
            self.assertFalse(pb["ok"], f"bad title should fail: {bad_t!r}")
            self.assertEqual(pb["reason"], "polluted_title")

    def test_match_unknown_item_anti_mismatch_guards(self) -> None:
        unknowns = [
            {"id": 39216, "num": 1, "price": 20, "orig_price": None, "frozen": False},
            {"id": 39217, "num": 2, "price": 20, "orig_price": None, "frozen": False},
            {"id": 39218, "num": 1, "price": 70, "orig_price": None, "frozen": False},
        ]
        known_names = {"大乐透", "投射秘籍", "酸奶"}

        # 撞已知商品名（含 1 字 OCR 误差）直接拒绑
        m_known = svp.match_store_detail_to_unknown_item(
            title="投射秘笈",
            unit_price=20,
            unknown_items=unknowns,
            known_names=known_names,
        )
        self.assertFalse(m_known["ok"])
        self.assertEqual(m_known["reason"], "selected_known_item")

        # 同价 20 有两个未知商品，但未给库存时 -> 宁漏勿错拒绑
        m_ambig = svp.match_store_detail_to_unknown_item(
            title="拉丝昆布汁",
            unit_price=20,
            unknown_items=unknowns,
            known_names=known_names,
        )
        self.assertFalse(m_ambig["ok"])
        self.assertEqual(m_ambig["reason"], "ambiguous_unknown_match")
        self.assertEqual(m_ambig["candidate_ids"], [39216, 39217])

        # 补充 slot_stock=1 后唯一消歧锁定 39216
        m_ok = svp.match_store_detail_to_unknown_item(
            title="拉丝昆布汁",
            unit_price=20,
            unknown_items=unknowns,
            known_names=known_names,
            slot_price=20,
            slot_stock=1,
        )
        self.assertTrue(m_ok["ok"])
        self.assertEqual(m_ok["item"]["id"], 39216)

        # 选中格价格与右侧详情按钮价不同步（切帧撕裂）-> 拒绑
        m_tear = svp.match_store_detail_to_unknown_item(
            title="拉丝昆布汁",
            unit_price=20,
            unknown_items=unknowns,
            known_names=known_names,
            slot_price=70,
            slot_stock=1,
        )
        self.assertFalse(m_tear["ok"])
        self.assertEqual(m_tear["reason"], "price_mismatch_between_slot_and_detail")

    def test_end_to_end_frame_parse_apply_state_and_ev_lookup(self) -> None:
        st = esm.make_initial_state()
        st["chapter_cfg_id"] = 6  # 雪原剧本
        st["round"] = 6
        st["store_ppa"] = {2: 86, 3: 86, 4: 86, 5: 86}
        st["store_items"] = [
            {"id": 31047, "num": 1, "price": 30, "orig_price": None, "frozen": False},
            {"id": 39216, "num": 1, "price": 20, "orig_price": None, "frozen": False},
        ]

        im = _make_synthetic_store_frame(selected_slot=2, rarity="gold", with_flame_bubble=True)
        fake_ocr = _FakeStoreOcrEngine([
            {"ok": True, "text": "拉丝昆布汁", "lines": ["拉丝昆布汁"], "confidence": 0.99},
            {"ok": True, "text": "20", "lines": ["20"], "confidence": 0.999},
            {"ok": True, "text": "1", "lines": ["1"], "confidence": 0.995},
            {"ok": True, "text": "剩余:1 5020", "lines": ["剩余:1", "5020"], "confidence": 0.99},
            {"ok": True, "text": "随机一个属性+30~80 +25", "lines": ["随机一个属性+30~80", "+25"], "confidence": 0.985},
        ])

        parsed = svp.parse_store_detail_frame(
            im,
            store_items=st["store_items"],
            state=st,
            ocr_engine=fake_ocr,
        )
        self.assertTrue(parsed["ok"], parsed)
        self.assertEqual(parsed["item_id"], 39216)
        le = parsed["learned_entry"]
        self.assertEqual(le["chapter_family"], "blizzard")
        self.assertEqual(le["orig_price"], 50)
        self.assertEqual(le["gain"], 55)
        self.assertEqual(le["gain_min"], 30)
        self.assertEqual(le["gain_max"], 80)
        self.assertTrue(le["is_probabilistic"])

        # 应用到 state 并验证三级查询 + random_1->rand_1 适配 + store_ocr 事件发射
        sig = svp.compute_store_shelf_signature(st)
        app_res = svp.apply_visual_store_detail_to_state(st, le, expected_shelf_sig=sig)
        self.assertTrue(app_res["applied"])
        self.assertTrue(app_res["emitted_crowd"])

        # 查表立即可用且兼容 EV 引擎的 rand_1 模式
        meta = ev_prim.get_store_item_meta(39216, st)
        self.assertIsNotNone(meta)
        self.assertEqual(meta["name"], "拉丝昆布汁")
        self.assertEqual(meta["mode"], "rand_1")
        self.assertEqual(meta["gain"], 55)
        self.assertTrue(crowd_dict.is_known_probabilistic_store_item(39216, meta))

        # 静态已知商品硬锁：绝不被学习表覆写
        le_overwrite = dict(le, item_id=31047, name="被篡改的大乐透")
        app_block = svp.apply_visual_store_detail_to_state(st, le_overwrite, expected_shelf_sig=sig)
        self.assertFalse(app_block["applied"])
        self.assertEqual(app_block["reason"], "already_in_static")
        self.assertNotIn(31047, st["blizzard_store_learned_map"])

        # 验证 _crowd_events 已写入 store_ocr 事件
        evs = st.get("_crowd_events") or []
        store_ocr_evs = [e for e in evs if e.get("type") == "store_ocr"]
        self.assertEqual(len(store_ocr_evs), 1)
        self.assertEqual(store_ocr_evs[0]["item_id"], 39216)
        self.assertEqual(store_ocr_evs[0]["gain_min"], 30)
        self.assertEqual(store_ocr_evs[0]["gain_max"], 80)

        # 全已知后再调 parse_store_detail_frame 应 0 OCR 早退
        fake_ocr_zero = _FakeStoreOcrEngine([])
        res_zero = svp.parse_store_detail_frame(
            im,
            store_items=st["store_items"],
            state=st,
            ocr_engine=fake_ocr_zero,
        )
        self.assertFalse(res_zero["ok"])
        self.assertEqual(res_zero["reason"], "no_unknown_items")
        self.assertEqual(fake_ocr_zero.calls, 0)

    def test_auto_capture_controller_resolves_and_stops_cleanly(self) -> None:
        st = esm.make_initial_state()
        st["chapter_cfg_id"] = 6
        st["round"] = 6
        st["store_ppa"] = {4: 86}
        st["store_items"] = [{"id": 39216, "num": 1, "price": 20, "orig_price": None, "frozen": False}]
        shelf_sig = svp.compute_store_shelf_signature(st)

        im = _make_synthetic_store_frame(selected_slot=2, rarity="gold", with_flame_bubble=True)
        fake_ocr = _FakeStoreOcrEngine([
            {"ok": True, "text": "拉丝昆布汁", "lines": ["拉丝昆布汁"], "confidence": 0.99},
            {"ok": True, "text": "20", "lines": ["20"], "confidence": 0.999},
            {"ok": True, "text": "1", "lines": ["1"], "confidence": 0.995},
            {"ok": True, "text": "剩余:1 5020", "lines": ["剩余:1", "5020"], "confidence": 0.99},
            {"ok": True, "text": "随机一个属性+30~80 +25", "lines": ["随机一个属性+30~80", "+25"], "confidence": 0.985},
        ])

        done_ev = threading.Event()
        resolved_ids: list[int] = []

        def _on_res(ss, iid, entry, _meta):
            resolved_ids.append(iid)
            svp.apply_visual_store_detail_to_state(st, entry, expected_shelf_sig=ss)

        def _on_fin(_ss, _meta):
            done_ev.set()

        ctrl = svp.StoreDetailAutoCaptureController(
            is_still_pending=lambda ss: ss == shelf_sig,
            get_parse_context=lambda _ss: (list(st["store_items"]), st),
            on_resolved=_on_res,
            on_finished=_on_fin,
            capture_fn=lambda: im,
            ocr_engine=fake_ocr,
            initial_delay_sec=0.0,
            poll_interval_sec=0.05,
            max_polls=5,
        )
        try:
            self.assertTrue(ctrl.schedule_if_needed(shelf_sig))
            self.assertTrue(done_ev.wait(timeout=3.0), "controller did not finish cleanly")
            self.assertEqual(resolved_ids, [39216])
            self.assertIn(39216, st["blizzard_store_learned_map"])
            # 全部学完后同签名不应重复拉起
            self.assertFalse(ctrl.schedule_if_needed(shelf_sig))
        finally:
            ctrl.close()

    def test_action_only_buy_button_fallback_and_inline_coral_ppa_bubble(self) -> None:
        """实机右侧按钮仅写「购买」时回退左侧选格底栏价格，并验证同行偏上珊瑚橙 PPA 泡检测与坏按钮拒退。"""
        # 1) 构造与实机一致的同行偏上珊瑚橙泡泡 (230, 121, 78) 画面（不含旧的下方亮橙块）
        im = _make_synthetic_store_frame(selected_slot=0, rarity="gold", with_flame_bubble=False)
        draw = ImageDraw.Draw(im)
        w, h = im.size
        dx0 = int(round(w * svp.STORE_DETAIL_DESC_ROI[0]))
        dy0 = int(round(h * svp.STORE_DETAIL_DESC_ROI[1]))
        dx1 = int(round(w * svp.STORE_DETAIL_DESC_ROI[2]))
        dy1 = int(round(h * svp.STORE_DETAIL_DESC_ROI[3]))
        # 模拟亮绿正文 `+60` 与深灰文字（不应误触发橙泡），以及同行右侧珊瑚橙泡泡 `+25`
        draw.rectangle(
            [dx0 + int((dx1 - dx0) * 0.15), dy0 + int((dy1 - dy0) * 0.22),
             dx0 + int((dx1 - dx0) * 0.55), dy0 + int((dy1 - dy0) * 0.36)],
            fill=(72, 196, 98),
        )
        # 尚未画珊瑚橙泡前，纯白+绿字应严判 False
        flame_none, ratio_none = svp.detect_ppa_flame_bubble_color(svp.normalize_store_frame(im))
        self.assertFalse(flame_none)
        self.assertEqual(ratio_none, 0.0)

        # 画上同行偏上位置的实机珊瑚橙泡泡（x=[0.63..0.78], y=[0.18..0.38]）
        draw.rectangle(
            [dx0 + int((dx1 - dx0) * 0.63), dy0 + int((dy1 - dy0) * 0.18),
             dx0 + int((dx1 - dx0) * 0.78), dy0 + int((dy1 - dy0) * 0.38)],
            fill=(230, 121, 78),
        )
        flame_ok, ratio_ok = svp.detect_ppa_flame_bubble_color(svp.normalize_store_frame(im))
        self.assertTrue(flame_ok, f"inline coral bubble missed: ratio={ratio_ok}")
        self.assertGreaterEqual(ratio_ok, 0.004)

        st = esm.make_initial_state()
        st["chapter_cfg_id"] = 6
        st["round"] = 25
        st["store_ppa"] = {2: 48, 3: 43, 4: 43, 5: 43}
        st["store_items"] = [
            {"id": 39231, "num": 1, "price": 0, "orig_price": None, "frozen": False},
            {"id": 31023, "num": 2, "price": 30, "orig_price": None, "frozen": False},
        ]

        # 2) 右侧按钮为「购买」-> 回退左侧格底栏 0 金并纳入左卡底栏置信度
        fake_ocr_buy = _FakeStoreOcrEngine([
            {"ok": True, "text": "豪华补给箱", "lines": ["豪华补给箱"], "confidence": 0.996},
            {"ok": True, "text": "购买", "lines": ["购买"], "confidence": 0.999},
            {"ok": True, "text": "1", "lines": ["1"], "confidence": 0.995},
            {"ok": True, "text": "剩余:1 0", "lines": ["剩余:1", "0"], "confidence": 0.915},
            {"ok": True, "text": "随机一个属性+60 +25", "lines": ["随机一个属性+60 +25"], "confidence": 0.995},
        ])
        parsed = svp.parse_store_detail_frame(
            im,
            store_items=st["store_items"],
            state=st,
            ocr_engine=fake_ocr_buy,
        )
        self.assertTrue(parsed["ok"], parsed)
        self.assertEqual(parsed["item_id"], 39231)
        self.assertEqual(parsed["unit_price"], 0)
        self.assertEqual(parsed["price_source"], "slot_bottom")
        le = parsed["learned_entry"]
        self.assertEqual(le["name"], "豪华补给箱")
        self.assertEqual(le["gain"], 60)
        self.assertTrue(le["uses_store_ppa"])
        self.assertEqual(le["ppa_bucket"], 4)
        self.assertEqual(le["ppa_bubble_val"], 25)
        self.assertAlmostEqual(le["confidence"], 0.915, places=3)

        # 3) 右侧按钮 OCR 为空或无关乱码（非「购买/领取/兑换」）-> 严禁盲退左卡，仍报 missing_detail_price
        fake_ocr_bad_btn = _FakeStoreOcrEngine([
            {"ok": True, "text": "豪华补给箱", "lines": ["豪华补给箱"], "confidence": 0.996},
            {"ok": True, "text": "未知文本", "lines": ["未知文本"], "confidence": 0.50},
            {"ok": True, "text": "1", "lines": ["1"], "confidence": 0.995},
            {"ok": True, "text": "剩余:1 0", "lines": ["剩余:1", "0"], "confidence": 0.915},
        ])
        parsed_bad = svp.parse_store_detail_frame(
            im,
            store_items=st["store_items"],
            state=st,
            ocr_engine=fake_ocr_bad_btn,
        )
        self.assertFalse(parsed_bad["ok"])
        self.assertEqual(parsed_bad["reason"], "missing_detail_price")

    def test_slot_bottom_glued_price_split_with_candidate_prices_and_ambiguity_guard(self) -> None:
        """无按钮价时仅在候选价集合唯一可拆时反拆粘连价（如 5020 -> 50/20），多候选歧义坚决不拆。"""
        # 唯一匹配候选价 20（70 无法匹配末尾）-> 拆出 orig=50, slot=20
        r_unique = svp.parse_slot_bottom_ocr(["剩余:1", "5020"], candidate_unit_prices=[20, 70])
        self.assertEqual(r_unique, {"stock": 1, "orig_price": 50, "slot_price": 20})

        # 候选价同时含 20 和 0（5020 可拆为 50+20 或 502+0）-> 歧义不拆，保留原数 5020 触发上层拒绑
        r_ambig = svp.parse_slot_bottom_ocr(["剩余:1", "5020"], candidate_unit_prices=[0, 20])
        self.assertEqual(r_ambig, {"stock": 1, "orig_price": None, "slot_price": 5020})

        # 端到端：纯「购买」按钮 + 付费粘连左卡 `5020` -> 精准锁定 20 金未知商品
        st = esm.make_initial_state()
        st["chapter_cfg_id"] = 6
        st["round"] = 12
        st["store_ppa"] = {2: 30, 3: 30, 4: 30, 5: 30}
        st["store_items"] = [
            {"id": 39250, "num": 1, "price": 20, "orig_price": None, "frozen": False},
            {"id": 39251, "num": 1, "price": 70, "orig_price": None, "frozen": False},
        ]
        im = _make_synthetic_store_frame(selected_slot=1, rarity="purple", with_flame_bubble=True)
        fake_ocr_paid = _FakeStoreOcrEngine([
            {"ok": True, "text": "特制雪原汤", "lines": ["特制雪原汤"], "confidence": 0.99},
            {"ok": True, "text": "购买", "lines": ["购买"], "confidence": 0.999},
            {"ok": True, "text": "1", "lines": ["1"], "confidence": 0.99},
            {"ok": True, "text": "剩余:1 5020", "lines": ["剩余:1", "5020"], "confidence": 0.97},
            {"ok": True, "text": "投射+40", "lines": ["投射+40"], "confidence": 0.98},
        ])
        parsed = svp.parse_store_detail_frame(
            im,
            store_items=st["store_items"],
            state=st,
            ocr_engine=fake_ocr_paid,
        )
        self.assertTrue(parsed["ok"], parsed)
        self.assertEqual(parsed["item_id"], 39250)
        self.assertEqual(parsed["unit_price"], 20)
        self.assertEqual(parsed["price_source"], "slot_bottom")
        self.assertEqual(parsed["learned_entry"]["orig_price"], 50)

    def test_auto_capture_controller_aggregates_dominant_failure_reason(self) -> None:
        """多轮未命中退出时优先保留主导非瞬态失败原因与聚合计数，不被最后一拍瞬态帧覆盖。"""
        st = esm.make_initial_state()
        st["chapter_cfg_id"] = 6
        st["round"] = 25
        st["store_items"] = [{"id": 39231, "num": 1, "price": 0, "orig_price": None, "frozen": False}]
        shelf_sig = svp.compute_store_shelf_signature(st)

        im_open = _make_synthetic_store_frame(selected_slot=0, rarity="gold", with_flame_bubble=False)
        im_no_slot = _make_synthetic_store_frame(selected_slot=None, rarity="gold", with_flame_bubble=False)
        frames = [im_open, im_open, im_no_slot]
        f_idx = {"i": 0}

        def _cap():
            i = f_idx["i"]
            f_idx["i"] += 1
            return frames[min(i, len(frames) - 1)]

        # 前 2 拍模拟按钮 OCR 失败导致 missing_detail_price（带 title 和 slot_idx），第 3 拍为 no_selected_slot
        bad_turn = [
            {"ok": True, "text": "神秘补给箱", "lines": ["神秘补给箱"], "confidence": 0.99},
            {"ok": True, "text": "无效按钮", "lines": ["无效按钮"], "confidence": 0.50},
            {"ok": True, "text": "1", "lines": ["1"], "confidence": 0.99},
            {"ok": True, "text": "剩余:1 0", "lines": ["剩余:1", "0"], "confidence": 0.95},
        ]
        fake_ocr = _FakeStoreOcrEngine(bad_turn + bad_turn)

        done_ev = threading.Event()
        fin_meta: dict = {}

        def _on_fin(_ss, meta):
            fin_meta.update(meta)
            done_ev.set()

        ctrl = svp.StoreDetailAutoCaptureController(
            is_still_pending=lambda ss: ss == shelf_sig,
            get_parse_context=lambda _ss: (list(st["store_items"]), st),
            on_finished=_on_fin,
            capture_fn=_cap,
            ocr_engine=fake_ocr,
            initial_delay_sec=0.0,
            poll_interval_sec=0.01,
            max_polls=3,
        )
        try:
            self.assertTrue(ctrl.schedule_if_needed(shelf_sig))
            self.assertTrue(done_ev.wait(timeout=3.0))
            self.assertFalse(fin_meta.get("ok"))
            self.assertEqual(fin_meta.get("reason"), "missing_detail_price")
            self.assertEqual(fin_meta.get("last_reason"), "no_selected_slot")
            self.assertEqual(fin_meta.get("title"), "神秘补给箱")
            self.assertEqual(fin_meta.get("slot_idx"), 0)
            self.assertEqual(fin_meta.get("polls"), 3)
            self.assertEqual(
                fin_meta.get("fail_counts"),
                {"missing_detail_price": 2, "no_selected_slot": 1},
            )
            self.assertEqual(fin_meta.get("fail_summary"), "missing_detail_price:2,no_selected_slot:1")
        finally:
            ctrl.close()

    def test_hud_badges_resolve_learned_and_overlay_store_items(self) -> None:
        """HUD 显示层严格按「静态表 > 公共 overlay > 本机视觉学习表」解析未收录商店商品，绝不覆写静态表。"""
        import hud_badges as hb

        st = esm.make_initial_state()
        st["chapter_cfg_id"] = 6
        st["round"] = 21
        st["blizzard_store_learned_map"] = {
            39229: {
                "item_id": 39229,
                "chapter_family": "blizzard",
                "name": "豪华补给箱",
                "cat": "stat",
                "mode": "rand_1",
                "gain": 60,
                "orig_price": 0,
                "uses_store_ppa": True,
                "ppa_bucket": 4,
            },
            # 试图覆写静态已知项 31000（精力饮料）必须被硬锁忽略
            31000: {
                "item_id": 31000,
                "chapter_family": "blizzard",
                "name": "假饮料",
                "cat": "stamina",
                "orig_price": 999,
            },
        }

        prev_cb = hb.get_registered_hud_callback("get_overlay_store_items_fn")
        try:
            hb.register_hud_badge_callbacks(
                get_overlay_store_items_fn=lambda fam: (
                    {
                        39228: {
                            "name": "众包补给箱",
                            "cat": "stat",
                            "mode": "rand_1",
                            "gain": 45,
                            "orig_price": 0,
                        },
                        # overlay 优先于本机 learned_map
                        39229: {
                            "name": "众包豪华补给箱",
                            "cat": "stat",
                            "mode": "rand_1",
                            "gain": 60,
                            "orig_price": 0,
                        },
                    }
                    if fam == "blizzard"
                    else {}
                )
            )

            # 1) 静态项绝不被覆写
            self.assertEqual(hb._resolve_store_item_label(31000, 30, {}, st), "精力饮料")
            # 2) overlay 优先于 learned_map
            self.assertEqual(hb._resolve_store_item_label(39229, 0, {}, st), "众包豪华补给箱")
            self.assertEqual(hb._resolve_store_item_label(39228, 0, {}, st), "众包补给箱")

            # 3) 无 overlay 时直读本机 learned_map，不再回退为 道具#39229
            hb.register_hud_badge_callbacks(get_overlay_store_items_fn=lambda _fam: {})
            self.assertEqual(hb._resolve_store_item_label(39229, 0, {}, st), "豪华补给箱")
            self.assertEqual(
                hb.resolve_store_item_orig_price({"id": 39229, "price": 0, "orig_price": None}, {}, st),
                0,
            )
        finally:
            if prev_cb is not None:
                hb.register_hud_badge_callbacks(get_overlay_store_items_fn=prev_cb)
            else:
                hb._REGISTERED_CALLBACKS.pop("get_overlay_store_items_fn", None)

    def test_local_store_ocr_cache_roundtrip_gates_and_ttl(self) -> None:
        """本机 OCR 缓存严格守门：仅高置信非近似落盘、14 天 TTL 过期自清、绝不覆写静态表且默认不碰磁盘。"""
        import tempfile
        import time

        with tempfile.TemporaryDirectory() as tmpd:
            cache_file = os.path.join(tmpd, "store_ocr_local_cache.json")
            st = esm.make_initial_state()
            st["chapter_cfg_id"] = 6
            st["round"] = 21
            st["store_items"] = [
                {"id": 39229, "num": 1, "price": 0, "orig_price": None, "frozen": False},
                {"id": 39230, "num": 1, "price": 50, "orig_price": None, "frozen": False},
            ]
            shelf_sig = svp.compute_store_shelf_signature(st)

            good_entry = {
                "item_id": 39229,
                "name": "豪华补给箱",
                "cat": "stat",
                "mode": "rand_1",
                "gain": 60,
                "orig_price": 0,
                "uses_store_ppa": True,
                "ppa_bucket": 4,
                "confidence": 0.95,
                "approx": False,
                "reason": "ok",
            }
            # 1) 默认 persist_local_cache=False 且未传 local_cache_path 时不落盘
            res_mem = svp.apply_visual_store_detail_to_state(
                st, good_entry, expected_shelf_sig=shelf_sig
            )
            self.assertTrue(res_mem["applied"])
            self.assertFalse(res_mem["persisted_local"])
            self.assertFalse(os.path.exists(cache_file))

            # 2) 显式落盘高置信条目并可跨重启回载
            res_disk = svp.apply_visual_store_detail_to_state(
                st,
                good_entry,
                expected_shelf_sig=shelf_sig,
                persist_local_cache=True,
                local_cache_path=cache_file,
            )
            self.assertTrue(res_disk["applied"])
            self.assertTrue(res_disk["persisted_local"])
            self.assertTrue(os.path.isfile(cache_file))

            loaded = svp.load_local_store_ocr_cache(cache_path=cache_file)
            self.assertIn(39229, loaded)
            self.assertEqual(loaded[39229]["name"], "豪华补给箱")
            self.assertTrue(loaded[39229]["_from_local_cache"])
            self.assertEqual(loaded[39229]["gain"], 60)

            # 3) 近似 / 低置信 / 脏标题 / 静态已知项严禁落盘
            bad_entries = [
                {**good_entry, "item_id": 39230, "approx": True, "chapter_family": "blizzard"},
                {**good_entry, "item_id": 39230, "confidence": 0.60, "chapter_family": "blizzard"},
                {**good_entry, "item_id": 39230, "name": "道具#39230", "chapter_family": "blizzard"},
                {**good_entry, "item_id": 31000, "chapter_family": "blizzard"},
            ]
            for be in bad_entries:
                self.assertFalse(svp.save_local_store_ocr_entry(be, cache_path=cache_file))

            # 4) 超过 14 天 TTL 自动过期清除
            future_ts = time.time() + svp.LOCAL_STORE_OCR_CACHE_TTL_SEC + 60.0
            expired_loaded = svp.load_local_store_ocr_cache(cache_path=cache_file, now_ts=future_ts)
            self.assertEqual(expired_loaded, {})

    def test_parse_ps_cap_delta_positive_negative_and_side_effect_guards(self) -> None:
        """正负精力上限（含「本局精力上限-10」）原生解析为 ps_cap_delta，不误伤也不漏放其他负代价。"""
        # 1) 苦荞茶实机分行形态（带火焰 PPA 泡）
        p_tea = svp.parse_store_detail_text(
            "苦荞茶",
            ["本局精力上限-10，随机一个属性+100", "+86"],
            store_ppa={2: 86, 3: 86, 4: 86, 5: 86},
            has_ppa_bubble_color=True,
            card_rarity="gold",
        )
        self.assertTrue(p_tea["ok"])
        self.assertEqual(p_tea["cat"], "stat")
        self.assertEqual(p_tea["mode"], "random_1")
        self.assertEqual(p_tea["gain"], 100)
        self.assertEqual(p_tea["ps_cap_delta"], -10)
        self.assertIsNone(p_tea["max_ps"])
        self.assertTrue(p_tea["uses_store_ppa"])
        self.assertEqual(p_tea["ppa_bucket"], 4)
        self.assertFalse(p_tea["approx"])

        # 2) 单行合并形态 + 顺序反转形态 + 全角/空格变体
        p_inline = svp.parse_store_detail_text(
            "苦荞茶",
            ["本局精力上限－10，随机一个属性+100 +86"],
            store_ppa={2: 86, 3: 86, 4: 86, 5: 86},
            has_ppa_bubble_color=True,
            card_rarity="gold",
        )
        self.assertTrue(p_inline["ok"])
        self.assertEqual(p_inline["ps_cap_delta"], -10)
        self.assertIsNone(p_inline["max_ps"])
        self.assertEqual(p_inline["ppa_bubble_val"], 86)
        self.assertFalse(p_inline["approx"])

        p_rev = svp.parse_store_detail_text("浓茶", ["随机一个属性+100 本局精力上限 -10"])
        self.assertTrue(p_rev["ok"])
        self.assertEqual(p_rev["cat"], "stat")
        self.assertEqual(p_rev["gain"], 100)
        self.assertEqual(p_rev["ps_cap_delta"], -10)
        self.assertIsNone(p_rev["max_ps"])
        self.assertFalse(p_rev["approx"])

        # 3) 正向「精力上限 +10」不得被误吞为火焰 PPA 泡泡
        p_pos_spaced = svp.parse_store_detail_text(
            "甜茶",
            ["随机一个属性+50 精力上限 +10"],
            store_ppa={2: 50, 3: 50, 4: 50},
            has_ppa_bubble_color=None,
        )
        self.assertTrue(p_pos_spaced["ok"])
        self.assertEqual(p_pos_spaced["ps_cap_delta"], 10)
        self.assertEqual(p_pos_spaced["max_ps"], 10)
        self.assertIsNone(p_pos_spaced["ppa_bubble_val"])
        self.assertFalse(p_pos_spaced["uses_store_ppa"])
        self.assertFalse(p_pos_spaced["approx"])

        # 4) 纯精力上限（无其他主效果）与非法范围拦截
        p_only_neg = svp.parse_store_detail_text("缩水茶", ["本局精力上限-10"])
        self.assertTrue(p_only_neg["ok"])
        self.assertEqual(p_only_neg["cat"], "stamina")
        self.assertEqual(p_only_neg["ps_cap_delta"], -10)
        self.assertIsNone(p_only_neg["max_ps"])
        self.assertEqual(p_only_neg["reason"], "max_ps_only")
        self.assertFalse(p_only_neg["approx"])

        p_bad_cap = svp.parse_store_detail_text("坏茶", ["本局精力上限-999"])
        self.assertFalse(p_bad_cap["ok"])
        self.assertEqual(p_bad_cap["reason"], "invalid_ps_cap_delta")

        # 5) 消费「本局精力上限-10」后，残余未建模副作用仍必须强制降级 approx=True
        for desc_line in (
            "本局精力上限-10，消耗精力-20",
            "本局精力上限-10，随机一个属性+100，失败率+5%",
            "本局精力上限-10，随机一个属性+100，本局训练效果+10%",
            "随机一个属性+100，本局精力上限-10，下回合金币-30",
        ):
            p_bad = svp.parse_store_detail_text("可疑茶饮", [desc_line])
            self.assertTrue(p_bad["ok"], desc_line)
            self.assertTrue(p_bad["approx"], desc_line)
            self.assertEqual(p_bad["reason"], "unparsed_side_effect_approx", desc_line)

    def test_neg_ps_cap_delta_local_cache_no_crowd_and_ev_penalty(self) -> None:
        """未知商品带负向 ps_cap_delta 时：本机缓存完整透传、暂不发射缺字段 store_ocr、EV 正常扣减上限惩罚。"""
        import tempfile
        from ev.shop_core import calc_shop_stat_item_ev

        with tempfile.TemporaryDirectory() as tmpd:
            cache_file = os.path.join(tmpd, "store_ocr_local_cache.json")
            st = esm.make_initial_state()
            st["chapter_cfg_id"] = 6
            st["round"] = 21
            st["ps"] = 100
            st["ps_max"] = 130
            st["store_items"] = [
                {"id": 39220, "num": 1, "price": 100, "orig_price": 100, "frozen": False},
            ]
            shelf_sig = svp.compute_store_shelf_signature(st)

            parsed = svp.parse_store_detail_text(
                "未知苦荞茶",
                ["本局精力上限-10，随机一个属性+100"],
            )
            self.assertTrue(parsed["ok"])
            self.assertFalse(parsed["approx"])
            entry = {
                **parsed,
                "item_id": 39220,
                "orig_price": 100,
                "confidence": 0.96,
            }

            res = svp.apply_visual_store_detail_to_state(
                st,
                entry,
                expected_shelf_sig=shelf_sig,
                persist_local_cache=True,
                local_cache_path=cache_file,
            )
            self.assertTrue(res["applied"])
            self.assertTrue(res["persisted_local"])
            self.assertFalse(res["emitted_crowd"])
            self.assertFalse(st.get("_crowd_events"))

            # 跨重启回载完整保留 ps_cap_delta=-10 且不混入 max_ps
            loaded = svp.load_local_store_ocr_cache(cache_path=cache_file)
            self.assertIn(39220, loaded)
            self.assertEqual(loaded[39220]["ps_cap_delta"], -10)
            self.assertNotIn("max_ps", loaded[39220])

            # EV 引擎正确读取 blizzard_store_learned_map 中的 ps_cap_delta 并扣分
            ev_with_cap = calc_shop_stat_item_ev(39220, st)
            st_no_cap = {**st, "blizzard_store_learned_map": {39220: {k: v for k, v in st["blizzard_store_learned_map"][39220].items() if k != "ps_cap_delta"}}}
            ev_no_cap = calc_shop_stat_item_ev(39220, st_no_cap)
            self.assertIn("上限-10", ev_with_cap["tag"])
            self.assertLess(ev_with_cap["ev"], ev_no_cap["ev"])

    def test_controller_enable_switch_foreground_guard_and_circuit_breaker(self) -> None:
        """验证转正三道上线门禁：独立关停开关、前台焦点保护、OCR 连续异常熔断与恢复。"""
        st = esm.make_initial_state()
        st["chapter_cfg_id"] = 6
        st["round"] = 20
        st["store_items"] = [{"id": 39228, "num": 1, "price": 60, "orig_price": 60, "frozen": False}]
        shelf_sig = svp.compute_store_shelf_signature(st)

        # 1) 独立开关 store_visual_ocr_enabled=False 时拒绝调度
        ctrl_off = svp.StoreDetailAutoCaptureController(
            is_still_pending=lambda _s: True,
            get_parse_context=lambda _s: (st["store_items"], st),
            capture_fn=lambda: _make_synthetic_store_frame(selected_slot=0),
            is_enabled_fn=lambda: False,
            initial_delay_sec=0.0,
            poll_interval_sec=0.05,
            max_polls=2,
        )
        self.assertFalse(ctrl_off.schedule_if_needed(shelf_sig))
        ctrl_off.close()

        # 2) 前台焦点保护：游戏不在前台时跳过抓帧与 OCR，记录 not_foreground
        done_fg = threading.Event()
        fin_fg: dict = {}
        cap_calls = [0]

        def _cap_should_not_run():
            cap_calls[0] += 1
            return _make_synthetic_store_frame(selected_slot=0)

        ctrl_fg = svp.StoreDetailAutoCaptureController(
            is_still_pending=lambda _s: True,
            get_parse_context=lambda _s: (st["store_items"], st),
            capture_fn=_cap_should_not_run,
            is_foreground_fn=lambda: False,
            on_finished=lambda _s, m: (fin_fg.update(m), done_fg.set()),
            initial_delay_sec=0.0,
            poll_interval_sec=0.05,
            max_polls=2,
        )
        self.assertTrue(ctrl_fg.schedule_if_needed(shelf_sig))
        self.assertTrue(done_fg.wait(2.0))
        self.assertEqual(cap_calls[0], 0)
        self.assertEqual(fin_fg.get("reason"), "not_foreground")
        ctrl_fg.close()

        # 3) OCR 连续异常熔断器：连续 2 次异常后立即熔断并拒绝后续调度
        done_cb = threading.Event()
        fin_cb: dict = {}

        def _boom_cap():
            raise RuntimeError("ocr_driver_crash")

        ctrl_cb = svp.StoreDetailAutoCaptureController(
            is_still_pending=lambda _s: True,
            get_parse_context=lambda _s: (st["store_items"], st),
            capture_fn=_boom_cap,
            is_foreground_fn=lambda: True,
            on_finished=lambda _s, m: (fin_cb.update(m), done_cb.set()),
            initial_delay_sec=0.0,
            poll_interval_sec=0.05,
            max_polls=5,
            max_consecutive_ocr_errors=2,
            circuit_breaker_cooldown_sec=60.0,
        )
        self.assertTrue(ctrl_cb.schedule_if_needed(shelf_sig))
        self.assertTrue(done_cb.wait(2.0))
        self.assertTrue(ctrl_cb.is_circuit_broken())
        self.assertEqual(ctrl_cb.get_circuit_breaker_status()["trip_count"], 1)
        self.assertFalse(ctrl_cb.schedule_if_needed(("other_sig",)))
        ctrl_cb.reset_circuit_breaker()
        self.assertFalse(ctrl_cb.is_circuit_broken())
        ctrl_cb.close()

    def test_issue81_shirakami_known_names_tier_isolation_and_orig_price_guard(self) -> None:
        """#81 回归：白神 0★/30063 防撞、买空残影保护、超·/+ 阶梯隔离与 2★ 原价 0 拦截。"""
        # 1) 完整复现 #81 货架（30021 免费 + 30057 折 0 金）：所有白神已知原名均须进入 known_names
        st = esm.make_initial_state()
        st["chapter_cfg_id"] = 6
        st["round"] = 28
        st["teammate_char_ids"] = [1045]
        st["store_items"] = [
            {"id": 30021, "num": 1, "price": 0, "orig_price": None, "frozen": False},
            {"id": 30057, "num": 1, "price": 0, "orig_price": None, "frozen": False},
        ]
        unknowns, known_names = svp.collect_unknown_buyable_store_items(st["store_items"], st)
        self.assertEqual([it["id"] for it in unknowns], [30057])
        for exp_nm in (
            "白神的训练手册",
            "白神的馈赠",
            "白神的笔记",
            "白神特制饮料",
            "超白神特制饮料",
        ):
            self.assertIn(exp_nm, known_names)

        # 端到端：详情页 OCR 为 0★ 白神特制饮料 (+70体)，必须返回 selected_known_item 严禁误绑 30057
        im = _make_synthetic_store_frame(selected_slot=0, rarity="gold", with_flame_bubble=False)
        fake_ocr_drink = _FakeStoreOcrEngine([
            {"ok": True, "text": "白神特制饮料", "lines": ["白神特制饮料"], "confidence": 0.99},
        ])
        res_drink = svp.parse_store_detail_frame(
            im,
            store_items=st["store_items"],
            state=st,
            ocr_engine=fake_ocr_drink,
        )
        self.assertFalse(res_drink["ok"])
        self.assertEqual(res_drink["reason"], "selected_known_item")
        self.assertEqual(fake_ocr_drink.calls, 1)

        # 1b) 刚买空 30049 仅剩 30057（无 1045 字段时也凭 30001..30099 货架触发全名防残影）
        st_ghost = esm.make_initial_state()
        st_ghost["chapter_cfg_id"] = 6
        st_ghost["round"] = 28
        st_ghost["store_items"] = [
            {"id": 30057, "num": 1, "price": 0, "orig_price": None, "frozen": False},
        ]
        unk_g, kn_g = svp.collect_unknown_buyable_store_items(st_ghost["store_items"], st_ghost)
        self.assertEqual([it["id"] for it in unk_g], [30057])
        m_ghost = svp.match_store_detail_to_unknown_item(
            title="白神特制饮料",
            unit_price=0,
            unknown_items=unk_g,
            known_names=kn_g,
            slot_price=0,
            slot_stock=1,
            slot_orig_price=0,
        )
        self.assertFalse(m_ghost["ok"])
        self.assertEqual(m_ghost["reason"], "selected_known_item")

        # 2) 正向用例：同货架详情页为「超·白神的训练手册」（orig_price=30 或 None）不被「白神的训练手册」误杀，正确绑定 30057
        for orig_p in (30, None):
            m_super = svp.match_store_detail_to_unknown_item(
                title="超·白神的训练手册",
                unit_price=0,
                unknown_items=unknowns,
                known_names=known_names,
                slot_price=0,
                slot_stock=1,
                slot_orig_price=orig_p,
            )
            self.assertTrue(m_super["ok"], f"orig_p={orig_p} res={m_super}")
            self.assertEqual(m_super["item"]["id"], 30057)

        # 2b) 端到端：超·白神的训练手册（orig_price=30, price=0）绑定 30057
        fake_ocr_super = _FakeStoreOcrEngine([
            {"ok": True, "text": "超·白神的训练手册", "lines": ["超·白神的训练手册"], "confidence": 0.99},
            {"ok": True, "text": "免费", "lines": ["免费"], "confidence": 0.99},
            {"ok": True, "text": "1", "lines": ["1"], "confidence": 0.99},
            {"ok": True, "text": "剩余:1 30 免费", "lines": ["剩余:1", "30", "免费"], "confidence": 0.98},
            {"ok": True, "text": "随机一个属性+60", "lines": ["随机一个属性+60"], "confidence": 0.98},
        ])
        res_super = svp.parse_store_detail_frame(
            im,
            store_items=st["store_items"],
            state=st,
            ocr_engine=fake_ocr_super,
        )
        self.assertTrue(res_super["ok"], res_super)
        self.assertEqual(res_super["item_id"], 30057)
        self.assertEqual(res_super["learned_entry"]["orig_price"], 30)

        # 3) 双保险：2★ 白神未知项（orig_price 固定 30 > 0）遇到明确读出 slot_orig_price=0 必须拒绑 orig_price_mismatch
        m_orig0 = svp.match_store_detail_to_unknown_item(
            title="超·白神的训练手册",
            unit_price=0,
            unknown_items=unknowns,
            known_names=known_names,
            slot_price=0,
            slot_stock=1,
            slot_orig_price=0,
        )
        self.assertFalse(m_orig0["ok"])
        self.assertEqual(m_orig0["reason"], "orig_price_mismatch")

        # 4) 正向阶梯隔离用例：「精力饮料+」不被「精力饮料」误杀，「偶然饮料++」不被「偶然饮料+」误杀
        self.assertFalse(svp._title_collides_with_known("精力饮料+", {"精力饮料"}))
        self.assertFalse(svp._title_collides_with_known("偶然饮料++", {"偶然饮料+"}))
        self.assertFalse(svp._title_collides_with_known("超·白神的训练手册", {"白神的训练手册"}))
        # 同阶梯 1 字 OCR 误差仍正确防撞（含全角＋规整）
        self.assertTrue(svp._title_collides_with_known("精力饮料＋", {"精力饮料+"}))
        self.assertTrue(svp._title_collides_with_known("白神特制饮科", {"白神特制饮料"}))
        self.assertTrue(svp._title_collides_with_known("超·白神特制饮科", {"超·白神特制饮料"}))
        self.assertTrue(svp._title_collides_with_known("投射秘笈", {"投射秘籍"}))


if __name__ == "__main__":
    unittest.main()
