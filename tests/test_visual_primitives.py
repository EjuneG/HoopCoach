#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
第 3 刀视觉公用基元与 X11 探窗迁移专项单测（无私有依赖，可安全随公开仓运行）：
1. visual_primitives.img_pixels / match_height_ui_scale 16:9 与宽屏偏移；
2. 帧签名、缩略图签名去重与峰值阈值；
3. 12×16 点阵数字字模（含实机 '1'/'7' 变体）、极性二值化与连通域切分识别；
4. group_active_columns 与 count_gold_column_blobs 列投影统计；
5. screen_capture.query_game_window_display_and_xid / query_game_window_xid 行为；
6. 视觉相关模块零跨模块私有导入与零反向业务依赖。
"""

from __future__ import annotations

import ast
import os
import sys
import unittest
from unittest import mock

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(ROOT_DIR, "src")
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

from PIL import Image  # noqa: E402

import screen_capture as sc  # noqa: E402
import visual_primitives as vp  # noqa: E402


def _render_digits_image(digits_str: str, *, dark_bg: bool = False) -> Image.Image:
    gap = 4
    w = len(digits_str) * (12 + gap) + 10
    h = 24
    bg = (24, 28, 36) if dark_bg else (242, 246, 252)
    fg = (245, 248, 255) if dark_bg else (30, 38, 52)
    im = Image.new("RGB", (w, h), bg)
    px = im.load()
    cur_x = 5
    for ch in digits_str:
        rows = vp.DIGIT_BITMAPS_12X16[ch]
        for ry, row in enumerate(rows):
            for rx, bit in enumerate(row):
                if bit == "#":
                    px[cur_x + rx, 4 + ry] = fg
        cur_x += 12 + gap
    return im


class TestVisualPrimitives(unittest.TestCase):
    def test_img_pixels_and_match_height_ui_scale(self) -> None:
        im = Image.new("RGB", (4, 3), (10, 20, 30))
        pxs = vp.img_pixels(im)
        self.assertEqual(len(pxs), 12)
        self.assertEqual(pxs[0], (10, 20, 30))

        # 标准 16:9
        sx, sy, extra = vp.match_height_ui_scale(1920, 1080)
        self.assertAlmostEqual(sx, 1.0)
        self.assertAlmostEqual(sy, 1.0)
        self.assertAlmostEqual(extra, 0.0)

        sx2, sy2, extra2 = vp.match_height_ui_scale(1280, 720)
        self.assertAlmostEqual(sx2, 720.0 / 1080.0)
        self.assertAlmostEqual(sy2, 720.0 / 1080.0)
        self.assertAlmostEqual(extra2, 0.0)

        # 无黑边宽屏 (2560x1372)
        sx3, sy3, extra3 = vp.match_height_ui_scale(2560, 1372)
        self.assertAlmostEqual(sx3, 1372.0 / 1080.0)
        self.assertAlmostEqual(sy3, 1372.0 / 1080.0)
        self.assertAlmostEqual(extra3, 2560.0 - 1372.0 * (16.0 / 9.0))

    def test_frame_and_thumb_similarity(self) -> None:
        im_a = Image.new("RGB", (160, 90), (40, 80, 120))
        im_b = Image.new("RGB", (160, 90), (40, 80, 120))
        im_c = Image.new("RGB", (160, 90), (200, 210, 220))

        sig_a = vp.compute_frame_signature(im_a)
        sig_b = vp.compute_frame_signature(im_b)
        sig_c = vp.compute_frame_signature(im_c)
        self.assertTrue(vp.frames_similar(sig_a, sig_b, threshold=1.6, max_cell_diff=12))
        self.assertFalse(vp.frames_similar(sig_a, sig_c, threshold=1.6, max_cell_diff=12))
        self.assertFalse(vp.frames_similar(None, sig_a))

        raw_a = vp.compute_raw_thumb_signature(im_a)
        raw_b = vp.compute_raw_thumb_signature(im_b)
        raw_c = vp.compute_raw_thumb_signature(im_c)
        self.assertTrue(vp.raw_thumbs_similar(raw_a, raw_b))
        self.assertFalse(vp.raw_thumbs_similar(raw_a, raw_c))

    def test_digit_matching_and_polarity_segmentation(self) -> None:
        # 1. 验证实机变体 '1' 与 '7' 字模识别
        for ch, rows in vp.REAL_DIGIT_VARIANTS_12X16:
            vals = [255.0 if c == "#" else 0.0 for row in rows for c in row]
            d, sc, _ = vp.match_digit_12x16(vals, include_variants=True)
            self.assertEqual(d, ch)
            self.assertGreater(sc, 0.95)

        # 2. 合成图双极性切分识别（浅底深字 & 深底亮字）
        for dark_bg in (False, True):
            rgb = _render_digits_image("548", dark_bg=dark_bg)
            self.assertEqual(vp.detect_border_dark_background(rgb), dark_bg)
            sw, sh = rgb.size
            spx = rgb.load()
            mask = Image.new("L", (sw, sh), 0)
            mpx = mask.load()
            col_counts = [0] * sw
            for x in range(sw):
                for y in range(sh):
                    r, g, b = spx[x, y]
                    lum = 0.299 * r + 0.587 * g + 0.114 * b
                    hit = (lum > 180.0) if dark_bg else (lum < 120.0)
                    if hit:
                        mpx[x, y] = 255
                        col_counts[x] += 1
            text, avg_sc = vp.segment_and_read_digits_12x16(
                mask,
                col_counts,
                min_col=2,
                max_gap=1,
                min_dw=3,
                min_dh=6,
                min_score=0.45,
                binarize_input=True,
            )
            self.assertEqual(text, "548")
            self.assertGreater(avg_sc, 0.7)

    def test_group_active_columns_and_count_gold_column_blobs(self) -> None:
        arr = [0, 3, 4, 0, 5, 0, 0, 2, 3]
        self.assertEqual(vp.group_active_columns(arr, min_count=2, max_gap=1), [(1, 2), (4, 4), (7, 8)])
        self.assertEqual(vp.group_active_columns(arr, min_count=2, max_gap=2), [(1, 4), (7, 8)])

        im = Image.new("RGB", (60, 20), (20, 25, 40))
        px = im.load()
        for bx in (6, 24, 42):
            for x in range(bx, bx + 5):
                for y in range(5, 14):
                    px[x, y] = (245, 195, 40)
        cnt = vp.count_gold_column_blobs(
            im,
            0,
            0,
            60,
            20,
            pixel_pred=lambda r, g, b: r > 220 and g > 165 and b < 95 and (r - b) > 120,
            min_col_height=4,
            max_gap=2,
            min_blob_width=3,
            max_count=3,
        )
        self.assertEqual(cnt, 3)

    def test_screen_capture_query_game_window_display_and_xid(self) -> None:
        with mock.patch.dict(os.environ, {"LQSN_DISPLAY": "20", "DISPLAY": ":1"}, clear=False), \
             mock.patch("os.listdir", return_value=["X0", "X1", "X20"]), \
             mock.patch(
                 "subprocess.check_output",
                 return_value='xwininfo: Window id: 0x2400007 "篮球少女：飞跃巅峰"\n  Map State: IsViewable\n',
             ):
            disp, wid = sc.query_game_window_display_and_xid()
            self.assertEqual(disp, ":20")
            self.assertEqual(wid, "0x2400007")
            self.assertEqual(sc.query_game_window_xid(), "0x2400007")

        with mock.patch("os.listdir", return_value=[]), \
             mock.patch("subprocess.check_output", side_effect=RuntimeError("no xwininfo")):
            self.assertEqual(sc.query_game_window_display_and_xid(), ("", ""))

    def test_visual_modules_zero_reverse_or_private_imports(self) -> None:
        # 1. visual_primitives 零反向业务模块 import（递归扫描 src/ 含子包）
        vp_path = os.path.join(SRC_DIR, "visual_primitives.py")
        with open(vp_path, "r", encoding="utf-8") as f:
            vp_tree = ast.parse(f.read(), filename=vp_path)
        local_mods: set[str] = set()
        for cur_root, dirs, files in os.walk(SRC_DIR):
            dirs[:] = [d for d in dirs if d not in ("__pycache__", "experimental")]
            for fn in files:
                if not fn.endswith(".py"):
                    continue
                rel = os.path.relpath(os.path.join(cur_root, fn), SRC_DIR).replace("\\", "/")
                if rel == "visual_primitives.py":
                    continue
                sub = rel[:-3]
                if sub.endswith("/__init__"):
                    sub = sub[:-9]
                if sub and sub != "__init__":
                    local_mods.add(sub.replace("/", "."))
        local_top_pkgs = {m.split(".")[0] for m in local_mods}

        for node in ast.walk(vp_tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    norm = alias.name[4:] if alias.name.startswith("src.") else alias.name
                    self.assertNotIn(norm.split(".")[0], local_top_pkgs)
            elif isinstance(node, ast.ImportFrom):
                if node.level > 0:
                    self.fail(f"visual_primitives.py 不应存在相对业务导入: L{node.lineno}")
                if node.module == "src":
                    for alias in node.names:
                        self.assertNotIn(alias.name, local_top_pkgs)
                elif node.module:
                    norm = node.module[4:] if node.module.startswith("src.") else node.module
                    self.assertNotIn(norm.split(".")[0], local_top_pkgs)

        # 2. 视觉层与相关模块无跨模块私有 import（兼容子包与相对导入）
        all_local_top = local_top_pkgs | {"visual_primitives"}
        for fname in (
            "screen_capture.py",
            "equip_visual_scanner.py",
            "note_visual_scanner.py",
            "local_ocr.py",
            "dashboard_server.py",
        ):
            fpath = os.path.join(SRC_DIR, fname)
            with open(fpath, "r", encoding="utf-8") as f:
                tree = ast.parse(f.read(), filename=fpath)
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom):
                    if node.level > 0:
                        for alias in node.names:
                            self.assertFalse(
                                alias.name.startswith("_"),
                                f"{fname} 存在跨模块相对私有导入: L{node.lineno} import {alias.name}",
                            )
                        continue
                    if not node.module:
                        continue
                    norm = node.module[4:] if node.module.startswith("src.") else node.module
                    mod_root = norm.split(".")[0]
                    if mod_root in all_local_top:
                        for alias in node.names:
                            self.assertFalse(
                                alias.name.startswith("_"),
                                f"{fname} 存在跨模块私有导入: from {node.module} import {alias.name}",
                            )


if __name__ == "__main__":
    unittest.main()
