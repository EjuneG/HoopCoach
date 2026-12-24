#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
P1-B 笔记全三池无感跟拍 + 通用本地 OCR + 三层真值视觉融合专项单测
（零私有截图依赖、100% 纯 Pillow 合成官方头像验证，公开仓 / Linux / Windows 均可独立全绿）
"""

from __future__ import annotations

import glob
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(ROOT_DIR, "src")
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

import equip_visual_scanner as evs
import local_ocr
import note_advisor as na
import note_visual_scanner as nvs


def _find_head_path(actor_id: int) -> str:
    matches = glob.glob(os.path.join(nvs.HEADS_DIR, f"portrait_head_{actor_id}_*.png"))
    assert matches, f"缺少官方角色头像 {actor_id}"
    return matches[0]


def _draw_baked_digits(
    img: Image.Image,
    text: str,
    x0: int,
    y0: int,
    dw: int = 18,
    dh: int = 28,
    gap: int = 4,
    color: tuple[int, int, int] = (28, 36, 52),
) -> None:
    px = img.load()
    w_img, h_img = img.size
    cur_x = x0
    for ch in str(text):
        rows = evs._DIGIT_BITMAPS_12X16[ch]
        bmp = Image.new("L", (12, 16), 0)
        for ry, row in enumerate(rows):
            for rx, bit in enumerate(row):
                if bit == "#":
                    bmp.putpixel((rx, ry), 255)
        resized = bmp.resize((dw, dh), Image.Resampling.NEAREST)
        for dy in range(dh):
            for dx in range(dw):
                if resized.getpixel((dx, dy)) > 128:
                    tx, ty = cur_x + dx, y0 + dy
                    if 0 <= tx < w_img and 0 <= ty < h_img:
                        px[tx, ty] = color
        cur_x += dw + gap


def _draw_pos_sticker(
    img: Image.Image,
    pos_code: str,
    x0: int,
    y0: int,
    w: int,
    h: int,
    *,
    bg: tuple[int, int, int] = (36, 58, 96),
    fg: tuple[int, int, int] = (248, 250, 255),
) -> None:
    dr = ImageDraw.Draw(img)
    dr.rectangle((x0, y0, x0 + w, y0 + h), fill=bg)
    letters = list(pos_code)
    if not letters:
        return
    lw = max(8, min(int((w - 10) / max(1, len(letters))) - 3, int(h * 0.55)))
    lh = max(10, int(h * 0.72))
    total_w = len(letters) * lw + (len(letters) - 1) * 4
    cur_x = x0 + max(2, (w - total_w) // 2)
    cur_y = y0 + max(2, (h - lh) // 2)
    px = img.load()
    for ch in letters:
        rows = nvs._POS_LETTER_BITMAPS_8X10[ch]
        bmp = Image.new("L", (8, 10), 0)
        for ry, row in enumerate(rows):
            for rx, bit in enumerate(row):
                if bit == "#":
                    bmp.putpixel((rx, ry), 255)
        resized = bmp.resize((lw, lh), Image.Resampling.NEAREST)
        for dy in range(lh):
            for dx in range(lw):
                if resized.getpixel((dx, dy)) > 128:
                    px[cur_x + dx, cur_y + dy] = fg
        cur_x += lw + 4


def _draw_card_border(img: Image.Image, x0: int, y0: int, cw: int, ch: int, rank: int) -> None:
    dr = ImageDraw.Draw(img)
    if rank == 7:
        # 7 阶彩：四段高饱和虹彩边框（红 / 金 / 青蓝 / 紫）
        cols = [(240, 62, 85), (250, 198, 42), (48, 192, 245), (178, 76, 240)]
        seg = max(1, cw // 4)
        for i, col in enumerate(cols):
            sx0 = x0 + i * seg
            sx1 = x0 + cw if i == 3 else (sx0 + seg)
            dr.rectangle((sx0, y0, sx1, y0 + 7), fill=col)
            dr.rectangle((sx0, y0 + ch - 7, sx1, y0 + ch), fill=cols[(i + 2) % 4])
        dr.rectangle((x0, y0, x0 + 6, y0 + ch), fill=cols[2])
        dr.rectangle((x0 + cw - 6, y0, x0 + cw, y0 + ch), fill=cols[3])
        return
    col_map = {
        6: (232, 56, 62),    # 红
        5: (245, 194, 42),   # 金
        4: (168, 80, 224),   # 紫
        3: (54, 146, 238),   # 蓝
        2: (56, 198, 96),    # 绿
        1: (224, 228, 234),  # 银白
    }
    col = col_map.get(rank, (210, 214, 222))
    dr.rectangle((x0, y0, x0 + cw, y0 + 6), fill=col)
    dr.rectangle((x0, y0 + ch - 6, x0 + cw, y0 + ch), fill=col)
    dr.rectangle((x0, y0, x0 + 6, y0 + ch), fill=col)
    dr.rectangle((x0 + cw - 6, y0, x0 + cw, y0 + ch), fill=col)


def _draw_compact_card(
    img: Image.Image,
    x0: int,
    y0: int,
    cw: int,
    ch: int,
    card: dict,
) -> None:
    dr = ImageDraw.Draw(img)
    card_img = Image.new("RGB", (cw, ch), (246, 248, 252))
    cdr = ImageDraw.Draw(card_img)
    rank = int(card.get("rank") or nvs.calibrate_rank_from_score(int(card["score"])))
    _draw_card_border(card_img, 0, 0, cw, ch, rank)

    # 头像（左上）
    av_x0, av_y0, av_x1, av_y1 = int(cw * 0.06), int(ch * 0.08), int(cw * 0.56), int(ch * 0.64)
    with Image.open(_find_head_path(int(card["actor_id"]))) as hd:
        hd_r = hd.convert("RGBA").resize((av_x1 - av_x0, av_y1 - av_y0), Image.Resampling.BILINEAR)
        card_img.paste(hd_r, (av_x0, av_y0), hd_r)

    # 评分（右上）
    sc_str = str(int(card["score"]))
    sc_x0 = int(cw * 0.57)
    sc_y0 = int(ch * 0.14)
    dw = max(10, min(22, int((cw * 0.36) / max(3, len(sc_str))) - 3))
    dh = max(16, int(ch * 0.20))
    _draw_baked_digits(card_img, sc_str, sc_x0, sc_y0, dw=dw, dh=dh, gap=3)

    # 位置贴纸（右中）
    pos_code = str(card.get("position_sticker") or "")
    if pos_code in ("PG", "SG", "SF", "PF", "C"):
        _draw_pos_sticker(card_img, pos_code, int(cw * 0.58), int(ch * 0.46), int(cw * 0.35), int(ch * 0.18))

    # 属性色徽章条（底部）
    stat_ids = list(card.get("stat_ids") or [])
    cap_ids = list(card.get("cap_ids") or [])
    all_badges = [(sid, False) for sid in stat_ids] + [(cid, True) for cid in cap_ids]
    bx = int(cw * 0.10)
    by0 = int(ch * 0.72)
    by1 = int(ch * 0.90)
    bw_each = max(16, int(cw * 0.22))
    for sid, is_cap in all_badges[:3]:
        col = nvs.STAT_COLOR_PROTOTYPES[int(sid)]
        cdr.rectangle((bx, by0, bx + bw_each, by1), fill=col)
        if is_cap:
            cdr.rectangle((bx, by0, bx + bw_each, by0 + max(3, (by1 - by0) // 5)), fill=(252, 206, 42))
            cdr.rectangle((bx, by1 - max(3, (by1 - by0) // 5), bx + bw_each, by1), fill=(252, 206, 42))
        bx += bw_each + max(8, int(cw * 0.06))

    if card.get("borrowed_today"):
        # 模拟当日已借灰暗去饱和态
        gray = card_img.convert("L")
        card_img = Image.merge("RGB", (
            gray.point(lambda v: int(v * 0.58)),
            gray.point(lambda v: int(v * 0.58)),
            gray.point(lambda v: int(v * 0.60)),
        ))

    img.paste(card_img, (x0, y0))


def _build_synthetic_bag_frame(cards: list[dict], *, size: tuple[int, int] = (1920, 1080)) -> Image.Image:
    """合成 train_note_main_view_v2（6 列笔记背包网格）画面。"""
    img = Image.new("RGB", (1920, 1080), (26, 36, 56))
    cw = int(round(nvs.BAG_CARD_W_RX * 1920))
    ch = int(round(nvs.BAG_CARD_H_RY * 1080))
    for idx, card in enumerate(cards[:12]):
        r = idx // 6
        c = idx % 6
        x0 = int(round(nvs.BAG_COL_RX[c] * 1920))
        y0 = int(round(nvs.BAG_DEFAULT_ROW_RYS[r] * 1080))
        _draw_compact_card(img, x0, y0, cw, ch, card)
    if size != (1920, 1080):
        img = img.resize(size, Image.Resampling.BILINEAR)
    return img


def _draw_borrow_row(img: Image.Image, x0: int, y0: int, rw: int, rh: int, card: dict) -> None:
    row_img = Image.new("RGB", (rw, rh), (244, 247, 252))
    rdr = ImageDraw.Draw(row_img)
    rank = int(card.get("rank") or nvs.calibrate_rank_from_score(int(card["score"])))
    _draw_card_border(row_img, 0, 0, rw, rh, rank)

    # 左侧头像
    av_x0, av_y0, av_x1, av_y1 = int(rw * 0.03), int(rh * 0.10), int(rw * 0.25), int(rh * 0.90)
    with Image.open(_find_head_path(int(card["actor_id"]))) as hd:
        hd_r = hd.convert("RGBA").resize((av_x1 - av_x0, av_y1 - av_y0), Image.Resampling.BILINEAR)
        row_img.paste(hd_r, (av_x0, av_y0), hd_r)

    # 顶中昵称条（画可控图案以产生区分指纹，OCR 后端测试可通过坐标/像素键映射）
    nx0, ny0, nx1, ny1 = int(rw * 0.26), int(rh * 0.06), int(rw * 0.70), int(rh * 0.36)
    rdr.rectangle((nx0, ny0, nx1, ny1), fill=(235, 240, 248))
    seed = abs(hash(str(card.get("friend") or card["actor_id"])))
    for i in range(6):
        if (seed >> i) & 1:
            bx = nx0 + 10 + i * 32
            rdr.rectangle((bx, ny0 + 8, bx + 18, ny1 - 8), fill=(30, 42, 65))

    # 右上评分
    _draw_baked_digits(row_img, str(int(card["score"])), int(rw * 0.73), int(rh * 0.12), dw=22, dh=34, gap=4)

    # 右下位置贴纸
    pos_code = str(card.get("position_sticker") or "")
    if pos_code in ("PG", "SG", "SF", "PF", "C"):
        _draw_pos_sticker(row_img, pos_code, int(rw * 0.74), int(rh * 0.54), int(rw * 0.20), int(rh * 0.30))

    if card.get("borrowed_today"):
        gray = row_img.convert("L")
        row_img = Image.merge("RGB", (
            gray.point(lambda v: int(v * 0.55)),
            gray.point(lambda v: int(v * 0.55)),
            gray.point(lambda v: int(v * 0.57)),
        ))

    img.paste(row_img, (x0, y0))


def _build_synthetic_formation_frame(
    tab: str,
    cards: list[dict],
    *,
    left_slot_decoy: dict | None = None,
) -> Image.Image:
    """合成 formation_train_note_select_view（含三枚胶囊亮蓝激活态与可选左侧已选诱饵卡）。"""
    img = Image.new("RGB", (1920, 1080), (24, 34, 52))
    dr = ImageDraw.Draw(img)

    # 绘制右上三枚胶囊（选中的为亮蓝，未选中的为浅灰白）
    for tname, rx, ry in nvs.FORMATION_TAB_PILLS:
        cx = int(round(rx * 1920))
        cy = int(round(ry * 1080))
        col = (42, 138, 248) if tname == tab else (218, 224, 234)
        dr.rectangle((cx - 42, cy - 20, cx + 92, cy + 20), fill=col)

    # 左侧已选槽位诱饵卡（x < 0.60，扫描器必须 100% 屏蔽绝不误入右侧列表！）
    if left_slot_decoy is not None:
        _draw_compact_card(img, 180, 260, 260, 240, left_slot_decoy)

    if tab == "own":
        cw = int(round(nvs.FORMATION_OWN_CARD_W_RX * 1920))
        ch = int(round(nvs.FORMATION_OWN_CARD_H_RY * 1080))
        for idx, card in enumerate(cards[:6]):
            r = idx // 2
            c = idx % 2
            x0 = int(round(nvs.FORMATION_OWN_COL_RX[c] * 1920))
            y0 = int(round(nvs.FORMATION_OWN_DEFAULT_ROW_RYS[r] * 1080))
            _draw_compact_card(img, x0, y0, cw, ch, card)
    else:
        x0 = int(round(nvs.FORMATION_BORROW_X0_RX * 1920))
        rw = int(round(nvs.FORMATION_BORROW_W_RX * 1920))
        rh = int(round(nvs.FORMATION_BORROW_H_RY * 1080))
        for idx, card in enumerate(cards[:4]):
            y0 = int(round(nvs.FORMATION_BORROW_DEFAULT_ROW_RYS[idx] * 1080))
            _draw_borrow_row(img, x0, y0, rw, rh, card)

    return img


def _build_synthetic_detail_frame(actor_id: int, score: int) -> Image.Image:
    """合成 train_note_detail_view（笔记详情弹窗）画面。"""
    img = Image.new("RGB", (1920, 1080), (20, 26, 40))
    dr = ImageDraw.Draw(img)
    dr.rectangle((320, 150, 1650, 920), fill=(248, 250, 255))
    ax0, ay0, ax1, ay1 = [int(round(v * d)) for v, d in zip(nvs.DETAIL_AVATAR_BOX_R, (1920, 1080, 1920, 1080))]
    with Image.open(_find_head_path(actor_id)) as hd:
        hd_r = hd.convert("RGBA").resize((ax1 - ax0, ay1 - ay0), Image.Resampling.BILINEAR)
        img.paste(hd_r, (ax0, ay0), hd_r)
    sx0, sy0 = int(round(nvs.DETAIL_SCORE_BOX_R[0] * 1920)) + 16, int(round(nvs.DETAIL_SCORE_BOX_R[1] * 1080)) + 20
    _draw_baked_digits(img, str(score), sx0, sy0, dw=28, dh=42, gap=6)
    return img


def _build_synthetic_friend_list_frame(entries: list[dict]) -> Image.Image:
    """合成 friend_main_view_v2（好友列表，含左侧干扰好友头像 + 昵称条 + 右侧挂卡）。"""
    img = Image.new("RGB", (1920, 1080), (28, 38, 58))
    rx0 = int(round(nvs.FRIEND_ROW_X0_RX * 1920))
    rw = int(round(nvs.FRIEND_ROW_W_RX * 1920))
    rh = int(round(nvs.FRIEND_ROW_H_RY * 1080))

    for idx, ent in enumerate(entries[:4]):
        y0 = int(round(nvs.FRIEND_DEFAULT_ROW_RYS[idx] * 1080))
        row_img = Image.new("RGB", (rw, rh), (242, 246, 252))
        rdr = ImageDraw.Draw(row_img)

        # 左侧放入另一名球员作为好友个人圆形头像诱饵（严禁误识别为笔记角色！）
        decoy_id = int(ent.get("decoy_personal_avatar_id") or 1001)
        with Image.open(_find_head_path(decoy_id)) as dhd:
            dhd_r = dhd.convert("RGBA").resize((int(rw * 0.09), int(rh * 0.72)), Image.Resampling.BILINEAR)
            row_img.paste(dhd_r, (int(rw * 0.015), int(rh * 0.14)), dhd_r)

        # 中间昵称条（加独特图案区分）
        nx0, ny0, nx1, ny1 = int(rw * 0.13), int(rh * 0.14), int(rw * 0.44), int(rh * 0.52)
        rdr.rectangle((nx0, ny0, nx1, ny1), fill=(232, 238, 246))
        seed = abs(hash(str(ent.get("friend") or idx)))
        for b in range(7):
            if (seed >> b) & 1:
                rdr.rectangle((nx0 + 12 + b * 40, ny0 + 10, nx0 + 34 + b * 40, ny1 - 10), fill=(36, 48, 72))

        # 右侧真实出借笔记卡
        cx0, cy0 = int(rw * 0.62), int(rh * 0.06)
        cw, ch = int(rw * 0.36), int(rh * 0.88)
        card_img = Image.new("RGB", (cw, ch), (250, 250, 255))
        _draw_card_border(card_img, 0, 0, cw, ch, int(ent.get("rank") or 7))
        with Image.open(_find_head_path(int(ent["actor_id"]))) as hd:
            hd_r = hd.convert("RGBA").resize((int(cw * 0.40), int(ch * 0.82)), Image.Resampling.BILINEAR)
            card_img.paste(hd_r, (int(cw * 0.04), int(ch * 0.08)), hd_r)
        _draw_baked_digits(card_img, str(int(ent["score"])), int(cw * 0.50), int(ch * 0.14), dw=22, dh=34, gap=4)
        row_img.paste(card_img, (cx0, cy0))
        img.paste(row_img, (rx0, y0))

    return img


class TestLocalOcr(unittest.TestCase):
    def test_edit_distance_and_known_nickname_correction(self):
        self.assertEqual(local_ocr.levenshtein_distance("九曜", "九曜"), 0)
        self.assertEqual(local_ocr.levenshtein_distance("haruto", "harut0"), 1)
        known = ["天堂山", "九曜", "小羊爱吃鱼", "落翼之秋", "haruto", "小明", "小王"]

        # 精确匹配（忽略标点与大小写）
        m_exact = local_ocr.match_known_nickname("  HARUTO!! ", known)
        self.assertTrue(m_exact["matched"])
        self.assertEqual(m_exact["name"], "haruto")
        self.assertEqual(m_exact["method"], "exact")

        # 模糊 1 字 OCR 误识纠偏
        m_fuzzy = local_ocr.match_known_nickname("小羊受吃鱼", known)
        self.assertTrue(m_fuzzy["matched"])
        self.assertEqual(m_fuzzy["name"], "小羊爱吃鱼")
        self.assertEqual(m_fuzzy["method"], "fuzzy")

        m_en = local_ocr.match_known_nickname("harut0", known)
        self.assertTrue(m_en["matched"])
        self.assertEqual(m_en["name"], "haruto")

        # 2 字短名防误伤闸门："小张" 不得误匹配为 "小明" 或 "小王"
        m_short = local_ocr.match_known_nickname("小张", known)
        self.assertFalse(m_short["matched"])

    def test_nickname_strip_fingerprint_stability_and_separation(self):
        # 生成两张不同文字样式的昵称条
        im_a = Image.new("RGB", (220, 48), (242, 244, 248))
        dr_a = ImageDraw.Draw(im_a)
        for x in (18, 42, 76, 130):
            dr_a.rectangle((x, 10, x + 16, 38), fill=(25, 32, 46))
        dr_a.rectangle((18, 22, 146, 28), fill=(25, 32, 46))

        # 同一条缩放到 720p 比例 + 轻微变暗
        im_a_scaled = im_a.resize((146, 32), Image.Resampling.BILINEAR).point(lambda v: int(v * 0.88))

        # 另一条完全不同布局
        im_b = Image.new("RGB", (220, 48), (242, 244, 248))
        dr_b = ImageDraw.Draw(im_b)
        dr_b.ellipse((150, 8, 206, 42), fill=(25, 32, 46))
        dr_b.rectangle((100, 6, 128, 20), fill=(25, 32, 46))

        fp_a1 = local_ocr.compute_nickname_strip_fingerprint(im_a)
        fp_a2 = local_ocr.compute_nickname_strip_fingerprint(im_a_scaled)
        fp_b = local_ocr.compute_nickname_strip_fingerprint(im_b)

        self.assertTrue(local_ocr.is_nickname_fingerprint(fp_a1))
        self.assertTrue(fp_a1.startswith("v_nick_"))
        self.assertLessEqual(local_ocr.nickname_fingerprint_distance(fp_a1, fp_a2), 6)
        self.assertGreater(local_ocr.nickname_fingerprint_distance(fp_a1, fp_b), 10)
        self.assertEqual(local_ocr.compute_nickname_strip_fingerprint(None), "")

    def test_engine_custom_backend_and_fallback_on_failure_or_placeholder(self):
        strip = Image.new("RGB", (180, 40), (240, 240, 244))
        ImageDraw.Draw(strip).rectangle((20, 10, 120, 30), fill=(20, 30, 50))

        # 1. 可注入后端 + 已知好友名纠偏
        eng_ok = local_ocr.LocalOcrEngine(backend=lambda _im, _lang: "天唐山")
        r1 = eng_ok.recognize_nickname(strip, known_names=["天堂山", "九曜"])
        self.assertTrue(r1["ok"])
        self.assertEqual(r1["name"], "天堂山")
        self.assertEqual(r1["source"], "ocr_matched")
        self.assertFalse(r1["is_fingerprint_fallback"])

        # 2. 占位词黑名单自动退化为 v_nick_<hash>
        eng_ph = local_ocr.LocalOcrEngine(backend=lambda _im: "好友助战")
        r2 = eng_ph.recognize_nickname(strip, known_names=["天堂山"])
        self.assertTrue(r2["is_fingerprint_fallback"])
        self.assertTrue(local_ocr.is_nickname_fingerprint(r2["name"]))

        # 3. 后端抛异常优雅降级为指纹槽位，绝不崩溃
        def _boom(_im, _lang):
            raise RuntimeError("ocr_crashed")

        eng_err = local_ocr.LocalOcrEngine(backend=_boom)
        r3 = eng_err.recognize_nickname(strip)
        self.assertTrue(r3["ok"])
        self.assertTrue(r3["is_fingerprint_fallback"])
        self.assertTrue(local_ocr.is_nickname_fingerprint(r3["name"]))

        # 4. 非 Windows 默认引擎优雅退化为指纹
        with patch.object(local_ocr, "IS_WINDOWS", False):
            eng_linux = local_ocr.LocalOcrEngine()
            r4 = eng_linux.recognize_nickname(strip)
            self.assertTrue(r4["is_fingerprint_fallback"])
            self.assertTrue(r4["name"].startswith("v_nick_"))

    def test_winrt_powershell_wrapper_env_isolation_and_timeout_handling(self):
        strip = Image.new("RGB", (120, 30), (240, 240, 240))
        fake_ok = subprocess.CompletedProcess(
            args=["powershell.exe"],
            returncode=0,
            stdout='{"ok": true, "text": "九曜", "lines": ["九曜"], "error": ""}\n',
            stderr="",
        )
        captured_calls = []

        def _fake_run(cmd, **kwargs):
            captured_calls.append((cmd, kwargs))
            return fake_ok

        with (
            patch.object(local_ocr, "IS_WINDOWS", True),
            patch.object(local_ocr.subprocess, "run", side_effect=_fake_run),
        ):
            res = local_ocr._winrt_ocr_image(strip, lang="zh-Hans", timeout=2.0)
            self.assertTrue(res["ok"])
            self.assertEqual(res["text"], "九曜")
            self.assertEqual(res["backend"], "winrt")
            # 校验进程安全：使用 -EncodedCommand，路径通过环境变量传参且临时文件执行后已清理
            cmd, kw = captured_calls[0]
            self.assertIn("-EncodedCommand", cmd)
            self.assertIn("LQSN_OCR_IMG", kw["env"])
            self.assertFalse(os.path.exists(kw["env"]["LQSN_OCR_IMG"]))

        # 校验 WinRT 中文逐字插空格自动折叠，同时保留英文词间空格
        fake_spaced = subprocess.CompletedProcess(
            args=["powershell.exe"],
            returncode=0,
            stdout='{"ok": true, "text": "投 射 增 加 + +", "lines": ["投 射 增 加 + +", "Hoop Coach", "100 90"], "error": ""}\n',
            stderr="",
        )
        with (
            patch.object(local_ocr, "IS_WINDOWS", True),
            patch.object(local_ocr.subprocess, "run", return_value=fake_spaced),
        ):
            res_sp = local_ocr._winrt_ocr_image(strip, lang="zh-Hans", timeout=2.0)
            self.assertTrue(res_sp["ok"])
            self.assertEqual(res_sp["text"], "投射增加++")
            self.assertEqual(res_sp["lines"], ["投射增加++", "Hoop Coach", "100 90"])

        # 超时优雅降级
        with (
            patch.object(local_ocr, "IS_WINDOWS", True),
            patch.object(local_ocr.subprocess, "run", side_effect=subprocess.TimeoutExpired("powershell.exe", 1.0)),
        ):
            res_to = local_ocr._winrt_ocr_image(strip, timeout=1.0)
            self.assertFalse(res_to["ok"])
            self.assertEqual(res_to["error"], "timeout")


class TestNoteVisualScannerFourViews(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.matcher = nvs.get_default_avatar_matcher()
        cls.matcher.ensure_loaded()

    def test_avatar_matcher_color_and_gray_and_closed_vocab_primitives(self):
        # 1. 全量球员头像模板已加载（>= 38 位）
        self.assertGreaterEqual(len(self.matcher.templates), 38)

        # 2. 彩色与灰卡（当日已借去饱和）均精准命中正确球员
        for aid in (1002, 1007, 1010, 1021, 1030):
            with Image.open(_find_head_path(aid)) as hd:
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

        # 3. 边框品质分类（彩7 / 红6 / 金5 / 银白1）
        for rank in (7, 6, 5, 4, 3, 2, 1):
            c = Image.new("RGB", (160, 200), (120, 125, 130))
            _draw_card_border(c, 0, 0, 160, 200, rank)
            self.assertEqual(nvs.classify_note_border_rank(c), rank)
        # 偏橙金框带少量红边（如立绘暖色渗边）仍应按主导色相判为 5 阶金而非 6 阶红
        c_gold_warm = Image.new("RGB", (160, 200), (120, 125, 130))
        _draw_card_border(c_gold_warm, 0, 0, 160, 200, 5)
        dr_gw = ImageDraw.Draw(c_gold_warm)
        dr_gw.rectangle((0, 0, 159, 6), fill=(235, 68, 52))
        self.assertEqual(nvs.classify_note_border_rank(c_gold_warm), 5)
        # 6 阶红框带少量青蓝底栏+金色角标渗色，不应被误判为 7 阶彩框
        c_red_bleed = Image.new("RGB", (160, 200), (120, 125, 130))
        _draw_card_border(c_red_bleed, 0, 0, 160, 200, 6)
        dr_rb = ImageDraw.Draw(c_red_bleed)
        dr_rb.rectangle((0, 193, 95, 199), fill=(48, 192, 245))
        dr_rb.rectangle((96, 193, 159, 199), fill=(250, 198, 42))
        self.assertEqual(nvs.classify_note_border_rank(c_red_bleed), 6)
        # 510~599 分的明确 6 阶红框不应被强判为 7 阶彩；实机 506 分彩框应保留 7 阶彩；<400 分极端误触彩框不抬 7 阶
        self.assertEqual(nvs.resolve_real_note_rank(534, 6), 6)
        self.assertEqual(nvs.resolve_real_note_rank(506, 7), 7)
        self.assertEqual(nvs.resolve_real_note_rank(350, 7), 6)
        self.assertEqual(nvs.resolve_real_note_rank(380, 5), 5)
        self.assertEqual(nvs.resolve_real_note_rank(617, 7), 7)

        # 4. 6 属性色块与金框上限区分
        strip = Image.new("RGB", (240, 44), (242, 245, 250))
        dr = ImageDraw.Draw(strip)
        dr.rectangle((12, 8, 66, 36), fill=nvs.STAT_COLOR_PROTOTYPES[101])   # 投射
        dr.rectangle((86, 8, 140, 36), fill=nvs.STAT_COLOR_PROTOTYPES[103])  # 防守上限(带金顶)
        dr.rectangle((86, 2, 140, 10), fill=(252, 206, 42))
        dr.rectangle((160, 8, 214, 36), fill=nvs.STAT_COLOR_PROTOTYPES[106]) # 意识
        badges = nvs.detect_card_stat_badges(strip)
        self.assertEqual(badges["stat_ids"], [101, 106])
        self.assertEqual(badges["cap_ids"], [103])

        # 5. 9 位置/区域贴纸识别（5 位置点阵 + 4 区域色/词表）
        for pos in ("PG", "SG", "SF", "PF", "C"):
            st = Image.new("RGB", (90, 36), (36, 58, 96))
            _draw_pos_sticker(st, pos, 0, 0, 90, 36)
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
        frame_1080 = _build_synthetic_bag_frame(cards, size=(1920, 1080))
        res = nvs.scan_note_frame(frame_1080, view_type="train_note_main_view_v2", avatar_matcher=self.matcher)
        self.assertTrue(res["valid"])
        self.assertEqual(len(res["cards"]), 6)
        self.assertTrue(res["reached_low_score_cutoff"])
        by_aid = {c["actor_id"]: c for c in res["cards"]}
        self.assertEqual(by_aid[1002]["score"], 607)
        self.assertEqual(by_aid[1002]["border_rank"], 7)
        self.assertEqual(by_aid[1002]["position_sticker"], "SF")
        self.assertEqual(by_aid[1012]["score"], 308)

        # 筛选开启 (filter_off=False) 或升序 (sort_desc=False) 时绝不触发截断线核销
        res_filt = nvs.scan_note_bag_frame(frame_1080, avatar_matcher=self.matcher, filter_off=False)
        self.assertFalse(res_filt["reached_low_score_cutoff"])

        # 720p 缩放自适应
        frame_720 = _build_synthetic_bag_frame(cards, size=(1280, 720))
        res_720 = nvs.scan_note_bag_frame(frame_720, avatar_matcher=self.matcher)
        self.assertTrue(res_720["valid"])
        self.assertEqual(len(res_720["cards"]), 6)
        self.assertTrue(res_720["reached_low_score_cutoff"])

    def test_view2_formation_three_tabs_and_left_slot_masking(self):
        # 1. 「我的」Tab：左侧槽位放置诱饵卡 1046(699分)，必须 100% 屏蔽！
        decoy = {"actor_id": 1046, "score": 699, "rank": 7}
        f_own = _build_synthetic_formation_frame(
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

        # 2. 「好友」Tab：含正常卡 + 当日已借灰卡 + OCR 模糊纠偏
        ocr_seq = iter(["天唐山", "九曜"])
        mock_ocr = local_ocr.LocalOcrEngine(backend=lambda _im, _lang: next(ocr_seq, ""))
        f_friend = _build_synthetic_formation_frame(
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

        # 3. 「协会」Tab：无 OCR 语言包时自动退化为 v_nick_<hash>，且归入 guild 桶
        no_ocr = local_ocr.LocalOcrEngine(backend=lambda _im: None)
        f_guild = _build_synthetic_formation_frame(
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
        frame = _build_synthetic_detail_frame(1012, 545)
        fake_lines = [
            "早瀬契合 ★★★",       # 故意写错字“瀬”，验证角色词典模糊纠偏 -> 早濑(1010) 3★
            "闪堂契合 2★",
            "意识上限 +165",
            "弹跳 +72",
            "三分阻击 2★",        # 故意写错字“阻”，验证白因子词典纠偏 -> 三分狙击
            "外线幻影突破 3★",    # 开放技能词条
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
        frame = _build_synthetic_friend_list_frame([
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
        # 必须识出右侧出借卡片角色 (1021 / 1030)，绝不误识左侧好友个人头像 (1001 / 1004)
        self.assertEqual([c["actor_id"] for c in res["cards"]], [1021, 1030])
        self.assertEqual([c["friend"] for c in res["cards"]], ["九曜", "小羊爱吃鱼"])
        self.assertEqual(res["cards"][0]["borrow_sources"], ["friend"])


class TestFourIronLawsAndThreeLayerMerge(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.matcher = nvs.get_default_avatar_matcher()
        cls.matcher.ensure_loaded()
        cls.chars, cls.rules, cls.rel_scores, cls.entries_cat = na.load_static_db()

    def test_iron_law_1_overlap_continuity_guard_blocks_sweep_on_scroll_gap(self):
        with tempfile.TemporaryDirectory() as tmp:
            pool_file = os.path.join(tmp, "note_pool.json")
            # 预先写入一张被跳过的旧卡 1015(480分) 与一张幽灵卡 1016(490分)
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

            # 场景 A：滑太快断层！帧 1 (1002, 1007) -> 帧 2 (1021, 1012<320)，两帧零重叠
            f1 = _build_synthetic_bag_frame([
                {"actor_id": 1002, "score": 600, "rank": 7},
                {"actor_id": 1007, "score": 560, "rank": 7},
            ])
            f2_gap = _build_synthetic_bag_frame([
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
            # 断层时绝不误删跳过的 700001 / 700002！
            self.assertIn("700001", d_gap["own_notes"])
            self.assertIn("700002", d_gap["own_notes"])

            # 场景 B：连续重叠滚动！帧 1 (1002, 1007, 1015) -> 帧 2 (1015, 1021, 1012<320) 有重叠卡 1015
            f1_ok = _build_synthetic_bag_frame([
                {"actor_id": 1002, "score": 600, "rank": 7},
                {"actor_id": 1007, "score": 560, "rank": 7},
                {"actor_id": 1015, "score": 480, "rank": 6},
            ])
            f2_ok = _build_synthetic_bag_frame([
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

            # 主练角色为 1007(闪堂)，游戏在开局选笔记页会自动隐藏闪堂自己的笔记！
            f_own = _build_synthetic_formation_frame(
                "own",
                [
                    {"actor_id": 1002, "score": 560, "rank": 7},
                    {"actor_id": 1010, "score": 310, "rank": 5},
                ],
            )
            sess = nvs.NoteVisualScanSession(avatar_matcher=self.matcher, cur_main_actor_id=1007)
            sess.feed_image(f_own, view_type="formation_train_note_select_view", at_list_bottom=True)
            self.assertTrue(sess.is_bucket_authoritative("own"))
            res = sess.commit_to_pool(pool_file=pool_file)

            own_res = res["buckets"]["own"]
            self.assertIn("710001", own_res["exempted"])
            self.assertIn("710002", own_res["removed"])
            with open(pool_file, encoding="utf-8") as f:
                after = json.load(f)
            # 1007(闪堂) 被铁律豁免，幽灵卡 1016 被精准核销
            self.assertIn("710001", after["own_notes"])
            self.assertNotIn("710002", after["own_notes"])

    def test_iron_law_3_and_4_dual_bucket_gray_card_swap_and_2day_soft_archive(self):
        with tempfile.TemporaryDirectory() as tmp:
            pool_file = os.path.join(tmp, "note_pool.json")
            init_pool = {
                "own_notes": {},
                "borrowed_notes": {
                    "b_friend_only": {
                        "note_id": "b_friend_only", "actor_id": 1003, "actor_name": "近江", "rank": 7, "score": 550,
                        "friend": "失踪好友", "borrow_sources": ["friend"], "source": "visual_front",
                    },
                    "b_guild_only": {
                        "note_id": "b_guild_only", "actor_id": 1004, "actor_name": "和泉", "rank": 7, "score": 560,
                        "friend": "协会纯佬", "borrow_sources": ["guild"], "source": "visual_front",
                    },
                    "b_dual": {
                        "note_id": "b_dual", "actor_id": 1007, "actor_name": "闪堂", "rank": 7, "score": 610,
                        "friend": "双栖大佬", "borrow_sources": ["friend", "guild"], "source": "visual_front",
                    },
                    "b_swap": {
                        "note_id": "b_swap", "actor_id": 1010, "actor_name": "早濑", "rank": 6, "score": 490,
                        "friend": "换卡好友", "borrow_sources": ["friend"], "source": "visual_front",
                    },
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

            # 单次无断层 friend 桶完整核销立即生效：
            # - 换卡好友 换成 1030(630分) -> 立即更新
            # - 灰卡好友 以当日已借灰卡出现 -> 保留并清零 missed_sweep_days
            # - 失踪好友（仅 friend 桶）未见 -> 立即移入 soft_archived_borrowed，不再保留过时项！
            # - 双栖大佬 未见 -> 立即剥离 "friend"，仍保留 ["guild"] 留在 borrowed_notes 中！
            # - 协会纯佬 -> 纯 guild 桶，完全不受 friend 核销影响！
            r_day1_a = na.merge_visual_note_scan(
                [
                    {"actor_id": 1030, "score": 630, "friend": "换卡好友", "borrow_sources": ["friend"]},
                    {"actor_id": 1021, "score": 605, "friend": "灰卡好友", "borrow_sources": ["friend"], "borrowed_today": True},
                ],
                bucket="friend",
                authoritative_sweep=True,
                sweep_date="2026-11-29",
                pool_file=pool_file,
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
            self.assertEqual(summary["friend_count"], 2)
            self.assertEqual(summary["guild_count"], 2)
            # 失踪好友 b_friend_only 与被换下的旧日志真值卡 b_swap 均备份至 soft_archived_borrowed
            self.assertEqual(summary["soft_archived_count"], 2)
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

            # 1. 写入一条 Layer 1 日志真值笔记 (900001)，检验视觉正面 & 详情弹窗都绝不降级覆盖其背面词条
            init_pool = {
                "own_notes": {
                    "900001": {
                        "note_id": 900001,
                        "actor_id": 1002,
                        "actor_name": "龙宫寺",
                        "rank": 7,
                        "score": 607,
                        "entry_num": 12,
                        "last_seen": "11_29___02_00_00___log.txt",
                        "harmony_targets": {"1007": 3},
                        "harmony_star": 3,
                        "harmony_bonus": 10,
                        "stat_bonuses": {"101": 75},
                        "cap_bonuses": {"104": 165},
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
                    "actor_id": 1002,
                    "score": 607,
                    "harmony_targets": {"1007": 1},
                    "stat_bonuses": {"101": 30},
                    "special_entries": [],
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

            # 2. 视觉正面扫入一条新自有卡 (1012, 510分, 弹跳+35) 与一条临时昵称指纹借用卡 (1030, 620分, 投射上限+40)
            na.merge_visual_note_scan(
                [{"actor_id": 1012, "score": 510, "stat_bonuses": {"102": 35}}],
                bucket="own",
                detail_updates=[{
                    "actor_id": 1012,
                    "score": 510,
                    "stat_bonuses": {"102": 35},
                    "harmony_targets": {"1002": 1},
                }],
                pool_file=pool_file,
            )
            # 再次用 Layer 2 正面扫描命中该视觉卡，绝不清空 detail 刚刚补齐的 harmony_targets！
            na.merge_visual_note_scan(
                [{"actor_id": 1012, "score": 510, "harmony_targets": {}}],
                bucket="own",
                pool_file=pool_file,
            )
            p_mid = na.load_note_pool(pool_file)
            v_own_keys = [k for k in p_mid["own_notes"] if k.startswith("v_own_")]
            self.assertEqual(len(v_own_keys), 1)
            self.assertEqual(p_mid["own_notes"][v_own_keys[0]]["harmony_targets"], {"1002": 1})
            self.assertEqual(p_mid["own_notes"][v_own_keys[0]]["precision_layer"], "visual_detail")

            nick_fp = "v_nick_abcdef0123456789"
            na.merge_visual_note_scan(
                [{
                    "actor_id": 1030,
                    "score": 620,
                    "cap_bonuses": {"101": 40},
                    "friend": nick_fp,
                    "nickname_fingerprint": nick_fp,
                    "borrow_sources": ["friend"],
                }],
                bucket="friend",
                pool_file=pool_file,
            )

            # 3. 随后一局育成日志捕获真实 note_id (777000222 与 888000111)，触发 sync_note_pool() 原地升格！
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

            # 原地升格检验：真实 note_id 入库且临时 v_own_* / v_borrow_* 全部无损销毁，零分身！
            self.assertIn("777000222", synced["own_notes"])
            self.assertEqual([k for k in synced["own_notes"] if k.startswith("v_")], [])
            self.assertIn("888000111", synced["borrowed_notes"])
            self.assertEqual([k for k in synced["borrowed_notes"] if k.startswith("v_")], [])
            self.assertEqual(synced["borrowed_notes"]["888000111"]["borrow_sources"], ["friend"])
            self.assertEqual(synced["borrowed_notes"]["888000111"]["friend"], "TestFriend")
            self.assertEqual(synced["nickname_bindings"].get(nick_fp), "TestFriend")

            # 后续再次扫描到相同昵称条指纹 v_nick_* 时，自动绑定还原真实好友名 TestFriend！
            na.merge_visual_note_scan(
                [{
                    "actor_id": 1030,
                    "score": 620,
                    "friend": nick_fp,
                    "nickname_fingerprint": nick_fp,
                    "borrow_sources": ["guild"],
                }],
                bucket="guild",
                pool_file=pool_file,
            )
            p_final = na.load_note_pool(pool_file)
            self.assertEqual(list(p_final["borrowed_notes"].keys()), ["888000111"])
            self.assertEqual(p_final["borrowed_notes"]["888000111"]["borrow_sources"], ["friend", "guild"])

    def test_card_avatars_compat_guild_sweep_symmetry_and_single_image_commit(self):
        # 1. card_avatars/ 兼容匹配实测（1021_千圣.png；无素材目录时优雅跳过）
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
            # 2. Ctrl+V 单帧快捷入口 scan_single_note_image_and_commit
            frame = _build_synthetic_bag_frame([
                {"actor_id": 1002, "score": 588, "rank": 7},
                {"actor_id": 1012, "score": 305, "rank": 5},
            ])
            out = nvs.scan_single_note_image_and_commit(
                frame,
                view_type="train_note_main_view_v2",
                commit=True,
                pool_file=pool_file,
                avatar_matcher=self.matcher,
            )
            self.assertTrue(out["ok"])
            self.assertTrue(out["merge"]["buckets"]["own"]["authoritative_sweep"])
            p0 = na.load_note_pool(pool_file)
            self.assertEqual(len(p0["own_notes"]), 2)

            # 3. guild 桶独立核销对称校验：核销 guild 绝不误伤纯 friend 桶
            na.merge_visual_note_scan(
                [{"actor_id": 1007, "score": 610, "friend": "仅好友A", "borrow_sources": ["friend"]}],
                bucket="friend",
                pool_file=pool_file,
            )
            na.merge_visual_note_scan(
                [{"actor_id": 1021, "score": 600, "friend": "仅协会B", "borrow_sources": ["guild"]}],
                bucket="guild",
                pool_file=pool_file,
            )
            # 详情弹窗查看仅好友A的卡时，应就地丰富借用卡而非误写入 own_notes
            na.merge_visual_note_scan(
                [],
                bucket="own",
                detail_updates=[{"actor_id": 1007, "score": 610, "harmony_targets": {"1002": 3}}],
                pool_file=pool_file,
            )
            p_det = na.load_note_pool(pool_file)
            self.assertEqual(len(p_det["own_notes"]), 2)
            fr_a = [n for n in p_det["borrowed_notes"].values() if n.get("friend") == "仅好友A"][0]
            self.assertEqual(fr_a["harmony_targets"], {"1002": 3})

            # 连续两跨日核销 guild（仅见到新成员 仅协会C），软归档 仅协会B，但 仅好友A 纹丝不动！
            for d in ("2026-11-29", "2026-11-30"):
                na.merge_visual_note_scan(
                    [{"actor_id": 1030, "score": 640, "friend": "仅协会C", "borrow_sources": ["guild"]}],
                    bucket="guild",
                    authoritative_sweep=True,
                    sweep_date=d,
                    pool_file=pool_file,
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
                        "note_id": 888000999,
                        "actor_id": 1021,
                        "actor_name": "千圣",
                        "rank": 7,
                        "score": 615,
                        "entry_num": 11,
                        "friend": "大佬甲",
                        "borrow_sources": ["friend"],
                        "last_seen": "11_27___12_00_00___log.txt",
                        "harmony_targets": {"1002": 3, "1010": 2},
                        "harmony_star": 3,
                        "harmony_bonus": 10,
                        "stat_bonuses": {"101": 70},
                        "cap_bonuses": {"106": 160},
                        "special_entries": [{"entry_id": 301, "name": "三分狙击", "star": 3, "type": 4}],
                    }
                },
            }
            with open(pool_file, "w", encoding="utf-8") as f:
                json.dump(init_pool, f, ensure_ascii=False)

            # 1. 多帧连续滚动（有重叠）但全程未见 <320 也未触底 -> 严禁因首帧 len(cards)<cap 误核销！
            f1_high = _build_synthetic_bag_frame([
                {"actor_id": 1002, "score": 605, "rank": 7},
                {"actor_id": 1010, "score": 540, "rank": 7},
                {"actor_id": 1015, "score": 480, "rank": 6},
            ])
            f2_high = _build_synthetic_bag_frame([
                {"actor_id": 1015, "score": 480, "rank": 6},
                {"actor_id": 1030, "score": 410, "rank": 6},
                {"actor_id": 1012, "score": 350, "rank": 6},
            ])
            sess_partial = nvs.NoteVisualScanSession(avatar_matcher=self.matcher)
            sess_partial.feed_image(f1_high, view_type="train_note_main_view_v2")
            # 单帧高分不满屏也不得绕过 <320 截断线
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

            # 同样验证 friend 桶首帧 <4 卡后发生第 2 帧滚屏半途退出时，清除 single_screen_complete 不误核销
            fr_nicks = iter(["大佬甲", "好友B", "好友B", "好友C"])
            fr_ocr = local_ocr.LocalOcrEngine(backend=lambda _im: next(fr_nicks, ""))
            f_fr1 = _build_synthetic_formation_frame("friend", [
                {"actor_id": 1021, "score": 615, "rank": 7, "friend": "大佬甲"},
                {"actor_id": 1003, "score": 520, "rank": 7, "friend": "好友B"},
            ])
            f_fr2 = _build_synthetic_formation_frame("friend", [
                {"actor_id": 1003, "score": 520, "rank": 7, "friend": "好友B"},
                {"actor_id": 1004, "score": 510, "rank": 7, "friend": "好友C"},
            ])
            sess_fr = nvs.NoteVisualScanSession(avatar_matcher=self.matcher, ocr_engine=fr_ocr)
            sess_fr.feed_image(f_fr1, view_type="formation_train_note_select_view")
            self.assertTrue(sess_fr.is_bucket_authoritative("friend"))
            sess_fr.feed_image(f_fr2, view_type="formation_train_note_select_view")
            self.assertFalse(sess_fr.is_bucket_authoritative("friend"))

            # 2. formation_train_note_select_view「我的」栏缺失 cur_main_actor_id 时，铁律禁核销防误删未知主练角色笔记！
            f_form_own = _build_synthetic_formation_frame("own", [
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

            # 3. 软归档的 Layer 1 log_gt 借用卡 (888000999) 重现时，无损恢复原 note_id 与背面词条，绝不降级成 v_borrow_*！
            for d in ("2026-11-29", "2026-11-30"):
                na.merge_visual_note_scan(
                    [{"actor_id": 1030, "score": 640, "friend": "活跃好友", "borrow_sources": ["friend"]}],
                    bucket="friend",
                    authoritative_sweep=True,
                    sweep_date=d,
                    pool_file=pool_file,
                )
            p_arch = na.load_note_pool(pool_file)
            self.assertNotIn("888000999", p_arch["borrowed_notes"])
            self.assertIn("888000999", p_arch["soft_archived_borrowed"])

            # Day 3 在好友列表再次扫到 大佬甲 的同一张卡 1021(615分)（视觉正面，无背面词条）
            na.merge_visual_note_scan(
                [{"actor_id": 1021, "score": 615, "friend": "大佬甲", "borrow_sources": ["friend"]}],
                bucket="friend",
                sweep_date="2026-12-01",
                pool_file=pool_file,
            )
            p_restored = na.load_note_pool(pool_file)
            self.assertNotIn("888000999", p_restored["soft_archived_borrowed"])
            self.assertIn("888000999", p_restored["borrowed_notes"])
            # 绝不产生 v_borrow_* 降级分身
            self.assertEqual([k for k, v in p_restored["borrowed_notes"].items() if v.get("friend") == "大佬甲"], ["888000999"])
            restored = p_restored["borrowed_notes"]["888000999"]
            self.assertEqual(restored["precision_layer"], "log_gt")
            self.assertEqual(restored["harmony_targets"], {"1002": 3, "1010": 2})
            self.assertEqual(restored["cap_bonuses"], {"106": 160})
            self.assertEqual(restored["special_entries"][0]["name"], "三分狙击")
            self.assertEqual(restored["missed_sweep_days"], [])

    def test_real_4line_widescreen_and_1080p_and_empty_guild_guard(self):
        """回归验证：实机 4 线卡片布局在 2560×1372 无黑边宽屏与 1920×1080 下的自适应定位、品阶优先与空协会保护。"""

        def _draw_real_4line_card(img: Image.Image, bx0: int, bw: int, y1: int, hbox: int, card: dict) -> None:
            cw = int(round(1.070 * bw))
            ch = int(round(1.186 * bw))
            lx = int(round(bx0 - 0.032 * bw))
            ty = int(round(y1 - 0.587 * bw))
            card_img = Image.new("RGB", (cw, ch), (252, 253, 255))
            dr = ImageDraw.Draw(card_img)
            rank = int(card["rank"])
            _draw_card_border(card_img, 0, 0, cw, ch, rank)
            # 头像（左上正脸立绘区，复用官方 portrait_head 测试分区直方图）
            av_x0, av_y0, av_x1, av_y1 = int(cw * 0.09), int(ch * 0.08), int(cw * 0.40), int(ch * 0.48)
            with Image.open(_find_head_path(int(card["actor_id"]))) as hd:
                hd_r = hd.convert("RGBA").resize((av_x1 - av_x0, av_y1 - av_y0), Image.Resampling.BILINEAR)
                card_img.paste(hd_r, (av_x0, av_y0), hd_r)
            # 7 阶彩底栏为青蓝渐变，其余品阶为纯白底
            y4_rel = (y1 - ty) + hbox
            if rank == 7:
                dr.rectangle((6, y4_rel + 2, cw - 6, ch - 6), fill=(86, 236, 240))
            # 绘制 4 条标准水平细黑框线（两行属性表格框）
            bx0_rel = bx0 - lx
            bx1_rel = bx0_rel + bw - 1
            d1 = int(round(hbox * 0.47))
            gap = max(3, int(round(hbox * 0.06)))
            for ly in (y1 - ty, y1 - ty + d1, y1 - ty + d1 + gap, y4_rel):
                dr.line((bx0_rel, ly, bx1_rel, ly), fill=(36, 48, 66), width=2)
            # 绘制底栏评分数字（灰蓝字）
            sc_str = str(int(card["score"]))
            dw = max(8, int(round(bw * 0.062)))
            dh = max(14, int(round(hbox * 0.28)))
            _draw_baked_digits(
                card_img,
                sc_str,
                bx0_rel + int(bw * 0.56),
                y4_rel + max(4, int(hbox * 0.14)),
                dw=dw,
                dh=dh,
                gap=3,
                color=(96, 124, 158),
            )
            img.paste(card_img, (lx, ty))

        def _build_real_formation(w: int, h: int, tab: str, cards: list[dict], decoy: dict) -> Image.Image:
            img = Image.new("RGB", (w, h), (156, 224, 248))
            dr = ImageDraw.Draw(img)
            sx, sy, extra = nvs._note_ui_scale(w, h)
            # 右侧面板浅白底
            px0 = int(round(1210.0 * sx + extra))
            dr.rectangle((px0, int(round(36 * sy)), int(round(1905 * sx + extra)), int(round(810 * sy))), fill=(235, 244, 250))
            # 三枚右锚定胶囊（选中亮蓝 + 其余浅灰）
            for tname, x1920, y1080 in nvs.FORMATION_TAB_PILLS_1080_RIGHT:
                cx = int(round(x1920 * sx + extra))
                cy = int(round(y1080 * sy))
                col = (13, 144, 230) if tname == tab else (196, 206, 214)
                dr.rectangle((cx - int(96 * sx), cy - int(26 * sy), cx + int(96 * sx), cy + int(26 * sy)), fill=col)
            # 左侧已选槽位诱饵卡（绝不可被误扫！）
            _draw_real_4line_card(img, int(round(200 * sx)), int(round(190 * sx)), int(round(460 * sy)), int(round(67 * sy)), decoy)
            if tab == "own":
                bw = int(round(nvs.REAL_FORM_OWN_BOX_W_1080 * sx))
                hbox = int(round(64.5 * sy))
                for idx, c in enumerate(cards[:6]):
                    r, col = idx // 3, idx % 3
                    bx0 = int(round((1259.6 + col * 210.9) * sx + extra))
                    y1 = int(round((332.0 + r * 230.6) * sy))
                    _draw_real_4line_card(img, bx0, bw, y1, hbox, c)
            elif tab in ("friend", "guild") and cards:
                bw = int(round(nvs.REAL_FORM_BORROW_BOX_W_1080 * sx))
                hbox = int(round(50.4 * sy))
                for idx, c in enumerate(cards[:4]):
                    r, col = idx // 2, idx % 2
                    bx0 = int(round((1256.4 + col * 326.7) * sx + extra))
                    y1 = int(round((310.0 + r * 211.0) * sy))
                    _draw_real_4line_card(img, bx0, bw, y1, hbox, c)
            return img

        decoy_card = {"actor_id": 1018, "score": 606, "rank": 7}
        own_cards = [
            {"actor_id": 1030, "score": 650, "rank": 7},
            {"actor_id": 1007, "score": 376, "rank": 5},  # 5阶金高分，验证边框优先
            {"actor_id": 1011, "score": 302, "rank": 6},  # 6阶红低分，验证边框优先
        ]
        # 1. 同时验证 2560×1372 无黑边宽屏与 1920×1080 标准 16:9
        for (w, h) in ((2560, 1372), (1920, 1080)):
            f_own = _build_real_formation(w, h, "own", own_cards, decoy_card)
            r_own = nvs.scan_note_frame(f_own, view_type="auto", avatar_matcher=self.matcher)
            self.assertTrue(r_own["valid"], f"own failed at {w}x{h}")
            self.assertEqual(r_own["view_type"], "formation_train_note_select_view")
            self.assertEqual(r_own["tab"], "own")
            by_sc = {c["score"]: c for c in r_own["cards"]}
            self.assertNotIn(606, by_sc)  # 左侧已选诱饵卡 100% 屏蔽
            self.assertEqual(by_sc[650]["actor_id"], 1030)
            self.assertEqual(by_sc[376]["rank"], 5)
            self.assertEqual(by_sc[302]["rank"], 6)

            # 空「协会」页：绝不向下回退误扫左侧 606 诱饵卡为笔记背包！
            f_empty_guild = _build_real_formation(w, h, "guild", [], decoy_card)
            r_guild = nvs.scan_note_frame(f_empty_guild, view_type="auto", avatar_matcher=self.matcher)
            self.assertFalse(r_guild["valid"])
            self.assertEqual(r_guild["view_type"], "formation_train_note_select_view")
            self.assertEqual(r_guild["tab"], "guild")
            self.assertEqual(r_guild["cards"], [])

    def test_ongoing_log_dirty_timestamp_no_drift(self):
        """回归验证：运行中日志持续追加刷新文件 mtime 后，早于核销的旧脏标不再翻脏，晚于核销的新事件仍精准标脏。"""
        import time
        import equipment_advisor as ea

        with tempfile.TemporaryDirectory() as tmp:
            log_dir = os.path.join(tmp, "Logs")
            os.makedirs(log_dir, exist_ok=True)
            lp = os.path.join(log_dir, "11_29___20_00_00___log.txt")
            # 1. 20:05 发生一次抽卡脏标
            with open(lp, "w", encoding="utf-8") as f:
                f.write("[11-29 20:05:10]:[INFO] card.sc_add_supactor {card_id = 1001}\n")
                f.write("[11-29 20:05:12]:[INFO] note.sc_note_decompose_info {}\n")

            # 设定文件 mtime 为 22:40（模拟 22:20 核销之后游戏继续运行并追加普通日志行）
            ref_year = time.localtime().tm_year
            ts_2005 = time.mktime((ref_year, 11, 29, 20, 5, 10, 0, 0, -1))
            ts_2220_sweep = time.mktime((ref_year, 11, 29, 22, 20, 0, 0, 0, -1))
            ts_2240_file = time.mktime((ref_year, 11, 29, 22, 40, 0, 0, 0, -1))

            with open(lp, "a", encoding="utf-8") as f:
                f.write("[11-29 22:40:00]:[INFO] heartbeat ping\n")
            os.utime(lp, (ts_2240_file, ts_2240_file))

            parsed = ea._scan_single_equip_log(lp, os.path.basename(lp), ts_2240_file, {})
            self.assertEqual(len(parsed["dirty_events"]), 1)
            ev_ts = parsed["dirty_events"][0]["mtime"]
            self.assertAlmostEqual(ev_ts, ts_2005, delta=2.0)
            # 22:20 核销之后，虽然文件 mtime 飘到了 22:40，但 20:05 的旧事件绝不能把新鲜度翻回 dirty！
            fresh = ea.compute_equip_freshness(parsed["dirty_events"], ts_2220_sweep)
            self.assertEqual(fresh["state"], "verified")

            # 2. 若 22:35 真的又抽了新卡，必须精准捕获最新行时间戳并翻脏！
            ts_2235 = time.mktime((ref_year, 11, 29, 22, 35, 30, 0, 0, -1))
            with open(lp, "a", encoding="utf-8") as f:
                f.write("[11-29 22:35:30]:[INFO] card.sc_add_supactor {card_id = 1002}\n")
            os.utime(lp, (ts_2240_file, ts_2240_file))
            parsed2 = ea._scan_single_equip_log(lp, os.path.basename(lp), ts_2240_file, {})
            self.assertAlmostEqual(parsed2["dirty_events"][0]["mtime"], ts_2235, delta=2.0)
            fresh2 = ea.compute_equip_freshness(parsed2["dirty_events"], ts_2220_sweep)
            self.assertEqual(fresh2["state"], "dirty")

    def test_high_tier_only_gold_boundary_and_legacy_gold_exemption(self):
        """验证彩+红只录、露5阶金框(含376高分金)立刻停、核销绝不误删历史5阶金卡、且好友栏同步支持露金框亮绿。"""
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

            # 第 1 帧全彩+红（老玩家态）；第 2 帧露出 5阶金高分(376)，应立刻触发金框边界且不把 376 金卡入池
            f1 = _build_synthetic_bag_frame([
                {"actor_id": 1002, "score": 610, "rank": 7},
                {"actor_id": 1007, "score": 480, "rank": 6},
            ])
            f2 = _build_synthetic_bag_frame([
                {"actor_id": 1007, "score": 480, "rank": 6},
                {"actor_id": 1010, "score": 376, "rank": 5},
            ])
            sess = nvs.NoteVisualScanSession(avatar_matcher=self.matcher)
            sess.feed_image(f1, view_type="train_note_main_view_v2")
            r2 = sess.feed_image(f2, view_type="train_note_main_view_v2")
            self.assertTrue(r2["frame_result"]["reached_gold_boundary"])
            self.assertTrue(sess.is_bucket_authoritative("own"))
            tc = sess.total_tier_counts()
            self.assertEqual(tc["rainbow"], 1)
            self.assertEqual(tc["red"], 1)
            self.assertEqual(tc["gold"], 0)

            res = sess.commit_to_pool(pool_file=pool_file)
            self.assertTrue(res["buckets"]["own"]["authoritative_sweep"])
            # 完整扫完彩+红后，未在本次扫描中出现的旧 6 阶红卡 800001 与旧 5 阶金卡残留 800002 一并立即清出活跃池（并备份日志卡进 soft_archived_own）
            self.assertIn("800001", res["buckets"]["own"]["removed"])
            self.assertIn("800002", res["buckets"]["own"]["removed"])
            p_after = na.load_note_pool(pool_file)
            self.assertNotIn("800002", p_after["own_notes"])
            self.assertNotIn("800001", p_after["own_notes"])
            self.assertIn("800001", p_after.get("soft_archived_own") or {})
            self.assertIn("800002", p_after.get("soft_archived_own") or {})

            # 好友栏也支持品质降序露金卡即亮绿，且只收彩+红
            f_fr1 = _build_synthetic_formation_frame("friend", [
                {"actor_id": 1030, "score": 640, "rank": 7, "friend": "岚山雨"},
                {"actor_id": 1021, "score": 590, "rank": 7, "friend": "顾倾予"},
                {"actor_id": 1007, "score": 550, "rank": 7, "friend": "九曜"},
                {"actor_id": 1002, "score": 480, "rank": 6, "friend": "天堂山"},
            ])
            f_fr2 = _build_synthetic_formation_frame("friend", [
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

    def test_continuity_self_healing_and_mixed_order_guard(self):
        """验证滑太快断层后往回微滚半行自动桥接自愈，以及非品质降序混排自动防呆拦停核销。"""
        # 1. 断层 -> 往回滚半行桥接 -> 自愈恢复可核销
        f1 = _build_synthetic_bag_frame([
            {"actor_id": 1002, "score": 605, "rank": 7},
            {"actor_id": 1007, "score": 560, "rank": 7},
        ])
        f2_gap = _build_synthetic_bag_frame([
            {"actor_id": 1021, "score": 410, "rank": 6},
            {"actor_id": 1012, "score": 310, "rank": 5},
        ])
        f3_bridge = _build_synthetic_bag_frame([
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

        # 2. 品质排序混排防呆：同一帧出现「5阶金卡在6阶红卡之前」-> 报警且禁止核销
        f_mixed = _build_synthetic_bag_frame([
            {"actor_id": 1002, "score": 600, "rank": 7},
            {"actor_id": 1010, "score": 376, "rank": 5},
            {"actor_id": 1015, "score": 345, "rank": 6},
        ])
        sess_mix = nvs.NoteVisualScanSession(avatar_matcher=self.matcher)
        rm = sess_mix.feed_image(f_mixed, view_type="train_note_main_view_v2")
        self.assertTrue(rm["mixed_order_detected"])
        self.assertIn("品质排序", rm["order_warning"])
        self.assertFalse(sess_mix.is_bucket_authoritative("own"))

    def test_live_scan_hud_state_roundtrip_and_center_badge_specs(self):
        """验证跨端游戏内跟拍 HUD 状态共享文件读写、过期自动隐身与顶部居中胶囊规格。"""
        import time
        import hud_badges

        with tempfile.TemporaryDirectory() as tmp:
            st_path = os.path.join(tmp, "live_scan_hud_state.json")
            hud_badges.publish_live_scan_hud_state(
                {
                    "kind": "note",
                    "active": True,
                    "phase_state": "scanning",
                    "rainbow_count": 12,
                    "red_count": 18,
                    "gold_count": 0,
                    "continuity_broken": False,
                },
                ttl_sec=5.0,
                path=st_path,
            )
            loaded = hud_badges.read_active_live_scan_hud_state(path=st_path)
            self.assertIsNotNone(loaded)
            specs = hud_badges.build_live_scan_badge_specs(loaded)
            self.assertEqual(len(specs), 1)
            self.assertEqual(specs[0]["anchor"], "center")
            self.assertEqual(specs[0]["style"], "second")
            self.assertIn("彩12", specs[0]["right"])
            self.assertIn("红18", specs[0]["right"])

            # 顶部居中定位验算
            tx, ty, pw, ph = hud_badges.compute_badge_position(
                (0, 0, 1920, 1080),
                pw=420,
                ph=36,
                rx=specs[0]["rx"],
                ry=specs[0]["ry"],
                anchor=specs[0]["anchor"],
            )
            self.assertEqual(tx, (1920 - 420) // 2)
            self.assertGreaterEqual(ty, 4)

            # 断层警告态 -> warn 警示样式
            specs_warn = hud_badges.build_live_scan_badge_specs({
                "kind": "note",
                "active": True,
                "phase_state": "warn",
                "rainbow_count": 5,
                "red_count": 6,
                "continuity_broken": True,
            })
            self.assertEqual(specs_warn[0]["style"], "warn")
            self.assertIn("往回微滚", specs_warn[0]["right"])

            # 过期后自动返回 None 隐身
            expired = hud_badges.read_active_live_scan_hud_state(now=time.time() + 30.0, path=st_path)
            self.assertIsNone(expired)

    def test_live_debounce_boundary_mixed_self_heal_and_ghost_card_filter(self):
        """高频跟拍防抖：单帧边界误闪不提前停、停稳静止帧可确认完成、混排单帧不锁死且可自愈、低置信幽灵卡不污染池。"""
        from unittest import mock

        sess = nvs.NoteVisualScanSession(
            avatar_matcher=self.matcher,
            boundary_confirm_frames=2,
            mixed_order_confirm_frames=2,
            debounce_ghost_cards=True,
        )
        img1 = Image.new("RGB", (1920, 1080), (20, 30, 40))
        img2 = Image.new("RGB", (1920, 1080), (40, 50, 60))
        img3 = Image.new("RGB", (1920, 1080), (60, 70, 80))
        img4 = Image.new("RGB", (1920, 1080), (80, 90, 100))

        card_r1 = {"actor_id": 1007, "actor_name": "闪堂", "score": 605, "rank": 7, "border_rank": 7, "confidence": 0.92, "row": 0, "col": 0, "bucket": "own"}
        card_r2 = {"actor_id": 1030, "actor_name": "真崎", "score": 520, "rank": 6, "border_rank": 6, "confidence": 0.90, "row": 0, "col": 1, "bucket": "own"}
        card_ghost = {"actor_id": 1011, "actor_name": "羽田", "score": 455, "rank": 6, "border_rank": 0, "confidence": 0.65, "row": 0, "col": 2, "bucket": "own"}
        card_gold_glitch = {"actor_id": 1009, "actor_name": "克拉丽丝", "score": 310, "rank": 5, "border_rank": 5, "confidence": 0.72, "row": 0, "col": 2, "bucket": "own"}
        card_gold_real = {"actor_id": 1020, "actor_name": "佐久间", "score": 320, "rank": 5, "border_rank": 5, "confidence": 0.88, "row": 1, "col": 0, "bucket": "own"}

        # 帧1：正常高阶彩+红 + 单帧误闪假金卡（放在中间制造单帧边界+单帧混排）+ 低置信单帧幽灵卡
        f1_res = {
            "valid": True, "view_type": "train_note_main_view_v2", "bucket": "own",
            "cards": [card_r1, card_gold_glitch, card_r2, card_ghost],
            "reached_gold_boundary": True, "reached_low_score_cutoff": True,
            "full_screen_capacity": 12,
        }
        # 帧2：滚屏下一帧恢复清晰红/彩卡（无假金卡、无幽灵卡）-> boundary_streak 应清零、混排不锁死、幽灵卡被淘汰
        f2_res = {
            "valid": True, "view_type": "train_note_main_view_v2", "bucket": "own",
            "cards": [card_r1, card_r2],
            "reached_gold_boundary": False, "reached_low_score_cutoff": False,
            "full_screen_capacity": 12,
        }
        # 帧3：真正滑到金卡边界第 1 帧（尚未停稳，暂不提前终止）
        f3_res = {
            "valid": True, "view_type": "train_note_main_view_v2", "bucket": "own",
            "cards": [card_r2, card_gold_real],
            "reached_gold_boundary": True, "reached_low_score_cutoff": True,
            "full_screen_capacity": 12,
        }

        with mock.patch.object(nvs, "scan_note_frame", side_effect=[f1_res, f2_res, f3_res]):
            sess.feed_image(img1, view_type="train_note_main_view_v2")
            self.assertFalse(sess.is_bucket_authoritative("own"), "单帧边界误闪绝不应提前终止")
            self.assertFalse(sess.buckets["own"].mixed_order_detected, "单帧混排误闪不应锁死核销")
            self.assertEqual(len(sess.buckets["own"].cards), 2, "单帧低置信幽灵卡应暂存 pending 不污染正式池")

            sess.feed_image(img2, view_type="train_note_main_view_v2")
            self.assertEqual(sess.buckets["own"].boundary_streak, 0, "下帧无金卡后边界连击必须清零")
            self.assertEqual(len(sess.buckets["own"].pending_cards), 0, "消失的单帧幽灵卡应直接淘汰")
            self.assertFalse(sess.is_bucket_authoritative("own"))

            sess.feed_image(img3, view_type="train_note_main_view_v2")
            self.assertFalse(sess.is_bucket_authoritative("own"), "真实金卡边界第 1 帧先待确认")
            self.assertEqual(sess.buckets["own"].boundary_streak, 1)

            # 帧4：玩家在金卡边界停手静止（喂完全相同的 img3）-> 静止确认帧推进 boundary_streak=2 并立即绿灯完成！
            r4 = sess.feed_image(img3, view_type="train_note_main_view_v2")
            self.assertTrue(r4.get("settled_confirm"))
            self.assertTrue(sess.buckets["own"].gold_boundary_seen)
            self.assertTrue(sess.is_bucket_authoritative("own"))
            self.assertNotIn("own:1011:455", sess.buckets["own"].cards)

        # 验证混排多帧确认 + 切回品质排序后自动自愈
        sess2 = nvs.NoteVisualScanSession(
            avatar_matcher=self.matcher,
            boundary_confirm_frames=2,
            mixed_order_confirm_frames=2,
        )
        mixed_res = {
            "valid": True, "view_type": "train_note_main_view_v2", "bucket": "own",
            "cards": [
                {"actor_id": 1009, "actor_name": "克拉丽丝", "score": 310, "rank": 5, "border_rank": 5, "confidence": 0.9, "row": 0, "col": 0, "bucket": "own"},
                {"actor_id": 1007, "actor_name": "闪堂", "score": 605, "rank": 7, "border_rank": 7, "confidence": 0.95, "row": 0, "col": 1, "bucket": "own"},
            ],
            "reached_gold_boundary": False, "reached_low_score_cutoff": False,
            "full_screen_capacity": 12,
        }
        clean_res = {
            "valid": True, "view_type": "train_note_main_view_v2", "bucket": "own",
            "cards": [card_r1, card_r2],
            "reached_gold_boundary": False, "reached_low_score_cutoff": False,
            "full_screen_capacity": 12,
        }
        with mock.patch.object(nvs, "scan_note_frame", side_effect=[mixed_res, mixed_res, clean_res, clean_res]):
            sess2.feed_image(img1)
            self.assertFalse(sess2.buckets["own"].mixed_order_detected)
            sess2.feed_image(img2)
            self.assertTrue(sess2.buckets["own"].mixed_order_detected)
            sess2.feed_image(img3)
            self.assertTrue(sess2.buckets["own"].mixed_order_detected)
            sess2.feed_image(img4)
            self.assertFalse(sess2.buckets["own"].mixed_order_detected, "连续 2 帧恢复品质降序后混排警告应自动自愈")

    def test_clear_visual_notes_preserves_log_ground_truth(self):
        """清空视觉重扫必须严格保留 Layer 1 日志真值，并支持按桶清空与单条删除 v_* 错卡。"""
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

            # 1. 严禁单条删除日志真值
            r_reject = na.clear_visual_notes(note_id="900001", pool_file=pool_path, visual_cache_file=vcache_path)
            self.assertFalse(r_reject["ok"])

            # 2. 单条删除指定错卡 v_own_bad1
            r_one = na.clear_visual_notes(note_id="v_own_bad1", pool_file=pool_path, visual_cache_file=vcache_path)
            self.assertTrue(r_one["ok"])
            self.assertEqual(r_one["removed_own"], ["v_own_bad1"])
            self.assertEqual(r_one["own_count"], 2)

            # 3. 仅清空 friend 桶：双桶好友应保留 guild 来源，纯 friend 视觉卡移除，日志真值 900099 完好保留
            r_fr = na.clear_visual_notes(bucket="friend", pool_file=pool_path, visual_cache_file=vcache_path)
            self.assertTrue(r_fr["ok"])
            self.assertEqual(r_fr["removed_borrowed"], ["v_borrow_f1"])
            with open(pool_path, "r", encoding="utf-8") as f:
                saved = json.load(f)
            self.assertIn("900099", saved["borrowed_notes"])
            self.assertEqual(saved["borrowed_notes"]["v_borrow_fg"]["borrow_sources"], ["guild"])

            # 4. 清空 own 桶：剩余 v_own_bad2 清除，日志真值 900001 完整保留
            r_own = na.clear_visual_notes(bucket="own", pool_file=pool_path, visual_cache_file=vcache_path)
            self.assertTrue(r_own["ok"])
            self.assertEqual(r_own["removed_own"], ["v_own_bad2"])
            with open(pool_path, "r", encoding="utf-8") as f:
                saved2 = json.load(f)
            self.assertEqual(list(saved2["own_notes"].keys()), ["900001"])
            self.assertIn("900002", saved2["archived_ids"])

    def test_borrow_v_nick_fuzzy_dedup_continuity_and_real_name_binding(self):
        """实机回归：好友 v_nick_* 滚屏漂移 1~10 bit 不分裂分身、不误报断层，且同屏双人同分不误合并、入库自动关联真名好友。"""
        from unittest import mock

        sess = nvs.NoteVisualScanSession(
            avatar_matcher=self.matcher,
            boundary_confirm_frames=2,
            mixed_order_confirm_frames=2,
            debounce_ghost_cards=True,
        )
        img1 = Image.new("RGB", (1920, 1080), (15, 25, 35))
        img2 = Image.new("RGB", (1920, 1080), (35, 45, 55))
        img3 = Image.new("RGB", (1920, 1080), (55, 65, 75))

        # 帧1：羽濑川 705 + 稻叶 603（均退化为 v_nick_*）
        f1 = {
            "valid": True, "view_type": "formation_train_note_select_view", "bucket": "friend",
            "cards": [
                {"actor_id": 1029, "actor_name": "羽濑川", "score": 705, "rank": 7, "border_rank": 7, "confidence": 0.92,
                 "friend": "v_nick_8989c1e5fefe8000", "nickname_fingerprint": "v_nick_8989c1e5fefe8000", "nickname_is_fallback": True, "row": 0, "col": 0},
                {"actor_id": 1022, "actor_name": "稻叶", "score": 603, "rank": 7, "border_rank": 7, "confidence": 0.91,
                 "friend": "v_nick_e1aca4a5fefe1800", "nickname_fingerprint": "v_nick_e1aca4a5fefe1800", "nickname_is_fallback": True, "row": 0, "col": 1},
            ],
            "reached_gold_boundary": False, "reached_low_score_cutoff": False, "full_screen_capacity": 4,
        }
        # 帧2：滚屏后同一张羽濑川 705 指纹漂移 3 bit，同时出现新卡百目鬼 717
        f2 = {
            "valid": True, "view_type": "formation_train_note_select_view", "bucket": "friend",
            "cards": [
                {"actor_id": 1029, "actor_name": "羽濑川", "score": 705, "rank": 7, "border_rank": 7, "confidence": 0.93,
                 "friend": "v_nick_8989c1c5fefe8100", "nickname_fingerprint": "v_nick_8989c1c5fefe8100", "nickname_is_fallback": True, "row": 0, "col": 0},
                {"actor_id": 1013, "actor_name": "百目鬼", "score": 717, "rank": 7, "border_rank": 7, "confidence": 0.90,
                 "friend": "v_nick_415252a7ffff4000", "nickname_fingerprint": "v_nick_415252a7ffff4000", "nickname_is_fallback": True, "row": 1, "col": 0},
            ],
            "reached_gold_boundary": False, "reached_low_score_cutoff": False, "full_screen_capacity": 4,
        }
        # 帧3：百目鬼 717 漂移 1 bit，同屏出现两位不同好友都挂 闪堂 476（不能误合并）
        f3 = {
            "valid": True, "view_type": "formation_train_note_select_view", "bucket": "friend",
            "cards": [
                {"actor_id": 1013, "actor_name": "百目鬼", "score": 717, "rank": 7, "border_rank": 7, "confidence": 0.91,
                 "friend": "v_nick_415252a3ffff4000", "nickname_fingerprint": "v_nick_415252a3ffff4000", "nickname_is_fallback": True, "row": 0, "col": 0},
                {"actor_id": 1007, "actor_name": "闪堂", "score": 476, "rank": 6, "border_rank": 6, "confidence": 0.90,
                 "friend": "足球教练", "nickname_fingerprint": "v_nick_1111222233334444", "nickname_is_fallback": False, "row": 1, "col": 0},
                {"actor_id": 1007, "actor_name": "闪堂", "score": 476, "rank": 6, "border_rank": 6, "confidence": 0.90,
                 "friend": "忘情猪脚饭", "nickname_fingerprint": "v_nick_aaaabbbbccccdddd", "nickname_is_fallback": False, "row": 1, "col": 1},
            ],
            "reached_gold_boundary": False, "reached_low_score_cutoff": False, "full_screen_capacity": 4,
        }

        with mock.patch.object(nvs, "scan_note_frame", side_effect=[f1, f2, f3]):
            sess.feed_image(img1)
            sess.feed_image(img2)
            sess.feed_image(img3)
            # 1) 绝不误报断层，且 3 帧累计只应有 5 张独立卡（羽濑川705/稻叶603/百目鬼717/双闪堂476）
            self.assertFalse(sess.buckets["friend"].continuity_broken, "v_nick_* 漂移归并后不应误报断层")
            self.assertEqual(len(sess.buckets["friend"].cards), 5)

        # 2) 入库时：池内已有唯一真名卡「落翼之秋 · 稻叶 603」，v_nick_* 稻叶 603 应自动合并进该真名卡并写入 nickname_bindings
        with tempfile.TemporaryDirectory() as td:
            pool_path = os.path.join(td, "note_pool.json")
            with open(pool_path, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "owned_actors": [],
                        "own_notes": {},
                        "borrowed_notes": {
                            "777001": {
                                "note_id": "777001", "actor_id": 1022, "actor_name": "稻叶",
                                "rank": 7, "score": 603, "friend": "落翼之秋", "precision_layer": "log_gt",
                            },
                        },
                        "archived_ids": [],
                    },
                    f,
                    ensure_ascii=False,
                )
            res = sess.commit_to_pool(pool_file=pool_path)
            self.assertTrue(res["ok"])
            with open(pool_path, "r", encoding="utf-8") as f:
                saved = json.load(f)
            # 稻叶 603 应合并到 777001 而非克隆新 v_borrow_*
            ina_keys = [k for k, v in saved["borrowed_notes"].items() if int(v.get("actor_id", 0)) == 1022 and int(v.get("score", 0)) == 603]
            self.assertEqual(ina_keys, ["777001"])
            self.assertEqual(saved["nickname_bindings"].get("v_nick_e1aca4a5fefe1800"), "落翼之秋")
            self.assertEqual(len(saved["borrowed_notes"]), 5)

    def test_unreleased_actor_isolation_no_steal_or_gap_crush(self):
        """实机回归：released=False 未实装角色绝不压低已实装角色 gap，也不得以微弱分差抢认（如 1043 林抢认 1021 千圣）。"""
        am = nvs.CharacterAvatarMatcher()
        am.ensure_loaded()
        self.assertIn(1043, am.unreleased_actor_ids)
        self.assertNotIn(1021, am.unreleased_actor_ids)
        # 构造伪造直方图场景：未实装 1043=0.73、已实装 1021=0.71、次优已实装 1007=0.62 -> 必须稳稳认出 1021 且 gap=0.09
        custom_am = nvs.CharacterAvatarMatcher(heads_dir="", card_avatars_dir="", chars_file=nvs.CHAR_DB_FILE)
        custom_am.ensure_loaded()
        # 手工注入 3 个直方图模板（200-bin）：测试图接近 h_q，1043 略高 0.02 但未实装，1021 已实装且大幅领先 1007
        def _make_hist(idx_a: int, wa: float, idx_b: int, wb: float) -> list[float]:
            v = [0.0] * 200
            v[idx_a] = wa
            v[idx_b] = wb
            s = sum(v) or 1.0
            return [x / s for x in v]

        q_img = Image.new("RGB", (40, 40), (40, 80, 180))
        q_hist = nvs._extract_hsv_color_hist(q_img, use_alpha=False, skip_card_bg=True, mask_tl_badge=False)
        # 1043(未实装) 与 q 相似 ~0.76；1021(已实装) 与 q 相似 ~0.72；1007(已实装) 相似 ~0.35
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
        self.assertEqual(res["actor_id"], 1021, "未实装角色 1043 绝不可微弱反超抢认已实装角色 1021")
        self.assertGreater(res["gap"], 0.10, "未实装角色绝不可压低已实装角色 gap")

    def test_async_ocr_pipeline_and_motion_gated_debounce_no_drop(self):
        """快慢双轨：主循环零 OCR 阻塞 + 清晰静态卡 conf=0.73 直接入库不蒸发 + commit 前自动排空异步 OCR 升格真名。"""
        from unittest import mock

        ocr_calls: list[str] = []

        def _fake_ocr(_im, _lang=None):
            ocr_calls.append("hit")
            return "风波糖藕鱼"

        ocr_eng = local_ocr.LocalOcrEngine(backend=_fake_ocr)
        sess = nvs.NoteVisualScanSession(
            avatar_matcher=self.matcher,
            ocr_engine=ocr_eng,
            boundary_confirm_frames=2,
            mixed_order_confirm_frames=2,
            debounce_ghost_cards=True,
            async_ocr=True,
        )
        try:
            img1 = Image.new("RGB", (1920, 1080), (12, 24, 36))
            img2 = Image.new("RGB", (1920, 1080), (24, 36, 48))
            nick_crop = Image.new("RGB", (160, 40), (250, 250, 250))
            fp1 = "v_nick_1122334455667788"
            f1 = {
                "valid": True, "view_type": "formation_train_note_select_view", "bucket": "friend",
                "cards": [
                    {
                        "actor_id": 1013, "actor_name": "百目鬼", "score": 717, "rank": 7, "border_rank": 7,
                        "confidence": 0.7324, "friend": fp1, "nickname_fingerprint": fp1,
                        "nickname_is_fallback": True, "_nick_crop": nick_crop, "row": 0, "col": 0,
                    },
                ],
                "reached_gold_boundary": False, "reached_low_score_cutoff": False, "full_screen_capacity": 4,
            }
            # 下一屏已经滑走，不含百目鬼 717
            f2 = {
                "valid": True, "view_type": "formation_train_note_select_view", "bucket": "friend",
                "cards": [
                    {
                        "actor_id": 1013, "actor_name": "百目鬼", "score": 717, "rank": 7, "border_rank": 7,
                        "confidence": 0.7324, "friend": "风波糖藕鱼", "nickname_fingerprint": fp1,
                        "nickname_is_fallback": False, "row": 0, "col": 0,
                    },
                ],
                "reached_gold_boundary": False, "reached_low_score_cutoff": False, "full_screen_capacity": 4,
            }
            with mock.patch.object(nvs, "scan_note_frame", side_effect=[f1, f2]):
                sess.feed_image(img1)
                # 清晰静态帧 conf=0.7324 必须当帧直接进 cards，不再被 conf<0.78 扣押蒸发！
                self.assertEqual(len(sess.buckets["friend"].cards), 1)
                # 内部 _nick_crop 绝不残留于桶内卡片字典
                for stored in sess.buckets["friend"].cards.values():
                    self.assertNotIn("_nick_crop", stored)
                sess.flush_async_ocr(timeout=3.0)
                self.assertGreaterEqual(len(ocr_calls), 1)
                friends_now = [c["friend"] for c in sess.buckets["friend"].cards.values()]
                self.assertEqual(friends_now, ["风波糖藕鱼"], "后台异步 OCR 必须自动把 v_nick_* 原地升格为真名")
        finally:
            sess.close()

    def test_visual_odometry_bridges_4card_page_flip_and_catches_real_skip(self):
        """像素级垂直滚动追踪：好友页 4 卡翻页靠底边第 3 行头带像素重叠自动桥接 0 断层；真跳过多屏必报断层。"""
        from unittest import mock

        # 构造一条非周期性、富含彩色区分纹理的“长卷画布”(宽 64, 高 700, 对应 1080p 高 1400px)
        # 视口高 230 (=460px@1080p)；2 行步距 = 211 rows (=422px@1080p)，留 19 rows (=38px@1080p) 第 3 行头带重叠！
        import random

        rng = random.Random(20261130)
        canvas = Image.new("RGB", (64, 700), (240, 245, 250))
        dr = ImageDraw.Draw(canvas)
        for band in range(70):
            y0 = band * 10
            c1 = (rng.randint(25, 240), rng.randint(25, 240), rng.randint(25, 240))
            c2 = (rng.randint(25, 240), rng.randint(25, 240), rng.randint(25, 240))
            x_a = rng.randint(2, 16)
            x_b = rng.randint(32, 46)
            dr.rectangle((x_a, y0 + 1, x_a + rng.randint(10, 18), y0 + 9), fill=c1)
            dr.rectangle((x_b, y0 + 1, min(62, x_b + rng.randint(10, 18)), y0 + 9), fill=c2)

        strip_p1 = canvas.crop((0, 0, 64, 230))
        strip_p2_4card_flip = canvas.crop((0, 211, 64, 441))  # 刚好向下滑 422px（4 卡整屏翻页，保留 38px 第 3 行头带重叠）
        strip_p3_big_skip = canvas.crop((0, 470, 64, 700))    # 跳过 >1 屏完全无重叠（真断层！）

        # 1. 验证原语数值分离度
        dy_ok, ncc_ok, mad_ok = nvs._estimate_viewport_scroll_dy_ncc(strip_p1, strip_p2_4card_flip, px_per_row_1080=2.0)
        self.assertAlmostEqual(dy_ok, 422.0, delta=6.0)
        self.assertGreaterEqual(ncc_ok, 0.90)
        self.assertLessEqual(mad_ok, 5.0)

        dy_bad, ncc_bad, mad_bad = nvs._estimate_viewport_scroll_dy_ncc(strip_p2_4card_flip, strip_p3_big_skip, px_per_row_1080=2.0)
        self.assertTrue(ncc_bad < 0.84 or mad_bad > 14.0, f"真跨屏断层不应被误判为像素连续: dy={dy_bad}, ncc={ncc_bad}, mad={mad_bad}")

        # 2. 验证状态机集成：4 卡翻页完整卡片 0 重叠但像素连续 -> continuity_broken=False；真跳屏 -> continuity_broken=True
        sess = nvs.NoteVisualScanSession(avatar_matcher=self.matcher)
        img1 = Image.new("RGB", (1920, 1080), (10, 20, 30))
        img2 = Image.new("RGB", (1920, 1080), (30, 40, 50))
        img3 = Image.new("RGB", (1920, 1080), (50, 60, 70))
        f1 = {
            "valid": True, "view_type": "formation_train_note_select_view", "bucket": "friend", "layout_mode": "real_4line",
            "cards": [
                {"actor_id": 1013, "actor_name": "百目鬼", "score": 717, "rank": 7, "border_rank": 7, "confidence": 0.8, "friend": "A", "row": 0, "col": 0},
                {"actor_id": 1030, "actor_name": "真崎", "score": 707, "rank": 7, "border_rank": 7, "confidence": 0.8, "friend": "B", "row": 0, "col": 1},
            ],
            "reached_gold_boundary": False, "reached_low_score_cutoff": False, "full_screen_capacity": 4,
        }
        f2 = {
            "valid": True, "view_type": "formation_train_note_select_view", "bucket": "friend", "layout_mode": "real_4line",
            "cards": [
                {"actor_id": 1046, "actor_name": "希雅", "score": 702, "rank": 7, "border_rank": 7, "confidence": 0.8, "friend": "C", "row": 0, "col": 0},
                {"actor_id": 1010, "actor_name": "早濑", "score": 700, "rank": 7, "border_rank": 7, "confidence": 0.8, "friend": "D", "row": 0, "col": 1},
            ],
            "reached_gold_boundary": False, "reached_low_score_cutoff": False, "full_screen_capacity": 4,
        }
        f3 = {
            "valid": True, "view_type": "formation_train_note_select_view", "bucket": "friend", "layout_mode": "real_4line",
            "cards": [
                {"actor_id": 1007, "actor_name": "闪堂", "score": 522, "rank": 7, "border_rank": 7, "confidence": 0.8, "friend": "Z", "row": 0, "col": 0},
            ],
            "reached_gold_boundary": False, "reached_low_score_cutoff": False, "full_screen_capacity": 4,
        }
        vp_seq = [(strip_p1, 2.0, 434.0), (strip_p2_4card_flip, 2.0, 434.0), (strip_p3_big_skip, 2.0, 434.0)]
        with (
            mock.patch.object(nvs, "scan_note_frame", side_effect=[f1, f2, f3]),
            mock.patch.object(nvs, "_extract_viewport_strip", side_effect=vp_seq),
        ):
            r1 = sess.feed_image(img1)
            self.assertFalse(r1["continuity_broken"])
            r2 = sess.feed_image(img2)
            self.assertTrue(r2["pixel_continuous"], "4 卡翻页底边露头应触发像素连续桥接")
            self.assertFalse(r2["continuity_broken"], "4 卡翻页绝不应误报断层")
            r3 = sess.feed_image(img3)
            self.assertFalse(r3["pixel_continuous"])
            self.assertTrue(r3["continuity_broken"], "真跳过多屏必须精准报断层拦截核销")

    def test_friend_stranger_filter_and_low_tier_ghost_cluster_and_distinct_real_name_merge(self):
        """实机回归：过滤好友栏无蓝标路人助战、底端纯紫/金卡不制造幽灵断层死锁、不同真名±1分绝不误合。"""
        from unittest import mock

        # 1. 右上角浅蓝『好友』徽章像素检测：真好友 True，纯白路人 False
        im_badge = Image.new("RGB", (600, 400), (255, 255, 255))
        dr = ImageDraw.Draw(im_badge)
        # 在 [bx1 + bw*0.38 .. bx1 + bw*1.12] × [ty - bw*0.05 .. ty + bw*0.14] 绘制浅蓝标签（bx1=200, bw=140, ty=100）
        dr.rectangle((250, 92, 360, 122), fill=(185, 215, 232))
        self.assertTrue(nvs._has_real_friend_badge(im_badge, bx1=200, bw=140, ty=100))
        im_stranger = Image.new("RGB", (600, 400), (255, 255, 255))
        self.assertFalse(nvs._has_real_friend_badge(im_stranger, bx1=200, bw=140, ty=100))

        # 2. 状态机：临时路人不入好友池且不触发混排误报；滑到纯紫卡底屏不劈出幽灵孤立连通块锁死核销
        sess = nvs.NoteVisualScanSession(
            avatar_matcher=self.matcher,
            boundary_confirm_frames=1,
            mixed_order_confirm_frames=1,
            include_gold_for_newbie=False,
        )
        img1 = Image.new("RGB", (1920, 1080), (15, 20, 25))
        img2 = Image.new("RGB", (1920, 1080), (25, 30, 35))
        f1 = {
            "valid": True, "view_type": "formation_train_note_select_view", "bucket": "friend",
            "cards": [
                {"actor_id": 1037, "actor_name": "野上", "score": 325, "rank": 6, "border_rank": 6, "confidence": 0.95, "friend": "YAMI", "is_stranger_assist": False, "row": 0, "col": 0},
                {"actor_id": 1019, "actor_name": "名雪", "score": 300, "rank": 5, "border_rank": 5, "confidence": 0.85, "friend": "金卡好友", "is_stranger_assist": False, "row": 0, "col": 1},
                # 路人 6 阶红卡排在 5 阶金卡后：绝不可入池、绝不可误触发混排！
                {"actor_id": 1013, "actor_name": "百目鬼", "score": 505, "rank": 6, "border_rank": 6, "confidence": 0.80, "friend": "v_nick_stranger", "is_stranger_assist": True, "row": 1, "col": 0},
            ],
            "reached_gold_boundary": True, "reached_low_score_cutoff": True, "full_screen_capacity": 4,
        }
        # 帧2：滑到纯 4 阶紫卡底屏（零彩+红卡）
        f2 = {
            "valid": True, "view_type": "formation_train_note_select_view", "bucket": "friend",
            "cards": [
                {"actor_id": 1020, "actor_name": "佐久间", "score": 221, "rank": 4, "border_rank": 4, "confidence": 0.80, "friend": "抽象艺术", "row": 0, "col": 0},
            ],
            "reached_gold_boundary": True, "reached_low_score_cutoff": True, "full_screen_capacity": 4,
        }
        with mock.patch.object(nvs, "scan_note_frame", side_effect=[f1, f2]):
            r1 = sess.feed_image(img1)
            self.assertFalse(r1["mixed_order_detected"], "临时路人排位靠后绝不应触发混排误报")
            self.assertEqual([c["friend"] for c in sess.buckets["friend"].cards.values()], ["YAMI"])
            self.assertEqual(len(sess.buckets["friend"].stranger_keys_skipped), 1)
            r2 = sess.feed_image(img2)
            self.assertFalse(r2["continuity_broken"], "已露边界后滑入纯低阶卡区绝不应劈出幽灵断层死锁")
            self.assertTrue(sess.is_bucket_authoritative("friend"))

        # 3. 入库融合：两个不同中文真名协会成员（同角色闪堂 476 vs 475）即使指纹相近也绝不跨人合并
        with tempfile.TemporaryDirectory() as td:
            pool_path = os.path.join(td, "note_pool.json")
            res = na.merge_visual_note_scan(
                [
                    {"actor_id": 1007, "actor_name": "闪堂", "score": 476, "rank": 6, "friend": "忘情猪脚饭", "nickname_fingerprint": "v_nick_1111222233334444", "borrow_sources": ["guild"]},
                    {"actor_id": 1007, "actor_name": "闪堂", "score": 475, "rank": 6, "friend": "小小的假假寒", "nickname_fingerprint": "v_nick_1111222233334445", "borrow_sources": ["guild"]},
                ],
                bucket="guild",
                pool_file=pool_path,
            )
            self.assertTrue(res["ok"])
            with open(pool_path, "r", encoding="utf-8") as f:
                saved = json.load(f)
            names = sorted(v["friend"] for v in saved["borrowed_notes"].values())
            self.assertEqual(names, ["小小的假假寒", "忘情猪脚饭"])

        # 4. 借用桶一人一卡多帧投票：同协会成员跨帧 2 次认出闪堂 476、1 次抖动认成克拉丽丝 476 -> 桶内恒为 1 张且稳选闪堂 476
        sess_v = nvs.NoteVisualScanSession(avatar_matcher=self.matcher)
        im_a = Image.new("RGB", (1920, 1080), (11, 12, 13))
        im_b = Image.new("RGB", (1920, 1080), (21, 22, 23))
        im_c = Image.new("RGB", (1920, 1080), (31, 32, 33))
        vf1 = {
            "valid": True, "view_type": "formation_train_note_select_view", "bucket": "guild",
            "cards": [{"actor_id": 1007, "actor_name": "闪堂", "score": 476, "rank": 6, "border_rank": 6, "confidence": 0.85, "friend": "忘情猪脚饭", "row": 0, "col": 0}],
            "reached_gold_boundary": False, "reached_low_score_cutoff": False, "full_screen_capacity": 4,
        }
        vf2 = {
            "valid": True, "view_type": "formation_train_note_select_view", "bucket": "guild",
            "cards": [{"actor_id": 1007, "actor_name": "闪堂", "score": 476, "rank": 6, "border_rank": 6, "confidence": 0.86, "friend": "忘情猪脚饭", "row": 0, "col": 0}],
            "reached_gold_boundary": False, "reached_low_score_cutoff": False, "full_screen_capacity": 4,
        }
        vf3 = {
            "valid": True, "view_type": "formation_train_note_select_view", "bucket": "guild",
            "cards": [{"actor_id": 1009, "actor_name": "克拉丽丝", "score": 476, "rank": 6, "border_rank": 6, "confidence": 0.68, "friend": "忘情猪脚饭", "row": 0, "col": 0}],
            "reached_gold_boundary": False, "reached_low_score_cutoff": False, "full_screen_capacity": 4,
        }
        with mock.patch.object(nvs, "scan_note_frame", side_effect=[vf1, vf2, vf3]):
            sess_v.feed_image(im_a)
            sess_v.feed_image(im_b)
            sess_v.feed_image(im_c)
            cards_g = sess_v.snapshot_bucket_cards("guild")
            self.assertEqual(len(cards_g), 1, "同好友多帧抖动绝不可分裂成 2 个槽位造成跟拍计数与入库不一致")
            self.assertEqual(cards_g[0]["actor_id"], 1007, "多帧真值投票必须压过单帧运动误认")
            self.assertNotIn("_votes", cards_g[0])

    def test_4line_cross_column_dark_avatar_no_eat_and_rank_floor_guard(self):
        """回归验证：右侧深色头像假暗线绝不跨列吃掉真实 stat_box 顶边（含灰卡兼容），且物理分值下界拦截彩卡偶发 br=3。"""
        # 1. 构造含真实 stat_box（左侧 x=40..212, y=160/190/194/224）+ 右侧头像区 3 条暗线（x=270..358, y=97/126/130）的画布
        for bg_rgb, line_rgb, tag in [
            ((250, 252, 255), (42, 54, 72), "normal_white"),
            ((144, 146, 150), (42, 46, 52), "borrowed_gray"),
        ]:
            im = Image.new("RGB", (440, 300), (235, 244, 250))
            dr = ImageDraw.Draw(im)
            # 右侧黑色 Q 版头像制造 3 条短横暗线（y=97, 126, 130），与真实 y1=160 恰好满足四元组间距
            for fy in (97, 126, 130):
                dr.rectangle((270, fy, 360, fy + 1), fill=(32, 34, 40))
            dr.rectangle((270, 98, 360, 125), fill=(48, 50, 56))
            # 左侧真实白底/灰底 stat_box
            dr.rectangle((40, 160, 212, 224), fill=bg_rgb)
            for ty in (160, 190, 194, 224):
                dr.line((40, ty, 212, ty), fill=line_rgb, width=2)

            # numpy 快轨
            rows_np = nvs._detect_real_stat_box_rows(
                im, 10, 430, 60, 260, min_box_h=48.0, max_box_h=78.0, min_run_px=80.0
            )
            self.assertEqual(len(rows_np), 1, f"{tag} numpy 应精准检出 1 行真实 stat_box: {rows_np}")
            self.assertAlmostEqual(rows_np[0][0], 160, delta=2)
            self.assertAlmostEqual(rows_np[0][3], 224, delta=2)

            # 无 numpy 纯 Pillow 慢轨
            orig_np = sys.modules.get("numpy")
            sys.modules["numpy"] = None
            try:
                rows_pil = nvs._detect_real_stat_box_rows(
                    im, 10, 430, 60, 260, min_box_h=48.0, max_box_h=78.0, min_run_px=80.0
                )
            finally:
                if orig_np is not None:
                    sys.modules["numpy"] = orig_np
                else:
                    sys.modules.pop("numpy", None)
            self.assertEqual(len(rows_pil), 1, f"{tag} pillow 应精准检出 1 行真实 stat_box: {rows_pil}")
            self.assertAlmostEqual(rows_pil[0][0], 160, delta=2)
            self.assertAlmostEqual(rows_pil[0][3], 224, delta=2)

        # 2. 物理分值下界防呆：拦截 564/574 彩卡闪青蓝偶发 br=3，同时保留金/红/紫真实边界
        self.assertEqual(nvs.resolve_real_note_rank(574, 3), 7)
        self.assertEqual(nvs.resolve_real_note_rank(564, 3), 7)
        self.assertEqual(nvs.resolve_real_note_rank(475, 3), 6)
        self.assertEqual(nvs.resolve_real_note_rank(340, 3), 6)
        self.assertEqual(nvs.resolve_real_note_rank(380, 5), 5)
        self.assertEqual(nvs.resolve_real_note_rank(534, 6), 6)
        self.assertEqual(nvs.resolve_real_note_rank(221, 4), 4)

    def test_front_stat_box_parser_pos_sticker_and_async_tri_bucket_enrichment(self):
        """验证正面两行白框属性/上限解析、白底位置贴纸黄星计数、以及全三桶异步精读回填与原地补齐。"""
        from unittest import mock

        # 1. parse_real_stat_box_line 封闭 6 属性 + 上限 + 形近字容错 + 合理数值域过滤
        self.assertEqual(nvs.parse_real_stat_box_line("体能 +83", line_index=0), ("stat", 104, 83))
        self.assertEqual(nvs.parse_real_stat_box_line("投射上限+157", line_index=1), ("cap", 101, 157))
        self.assertEqual(nvs.parse_real_stat_box_line("远控上限+150", line_index=1), ("cap", 105, 150))
        self.assertEqual(nvs.parse_real_stat_box_line("意只+74", line_index=0), ("stat", 106, 74))
        self.assertEqual(nvs.parse_real_stat_box_line("防守+142", line_index=1), ("cap", 103, 142))
        self.assertIsNone(nvs.parse_real_stat_box_line("体能+999", line_index=0))
        self.assertIsNone(nvs.parse_real_stat_box_line("乱码+50", line_index=0))

        # 2. read_real_card_pos_sticker 白底药丸门禁 + 黄星跨度 1★/2★ 计数
        ocr_calls = {"n": 0}
        def _fake_sticker_ocr(_im, _lang=None):
            ocr_calls["n"] += 1
            return {"ok": True, "text": "大前", "lines": ["大前"], "confidence": 0.99}
        fake_ocr = local_ocr.LocalOcrEngine(backend=_fake_sticker_ocr)

        # 红卡纯橙背景无贴纸：白底门禁秒跳过，0 OCR 调用
        im_orange = Image.new("RGB", (100, 28), (242, 128, 62))
        self.assertEqual(nvs.read_real_card_pos_sticker(im_orange, ocr_engine=fake_ocr), ("", 0))
        self.assertEqual(ocr_calls["n"], 0)

        # 白底贴纸 + 2 颗黄星跨度 (~30px on h=28) -> ("PF", 2)
        im_pill = Image.new("RGB", (100, 28), (248, 250, 252))
        dr = ImageDraw.Draw(im_pill)
        dr.rectangle((56, 6, 86, 22), fill=(255, 200, 28))
        self.assertEqual(nvs.read_real_card_pos_sticker(im_pill, ocr_engine=fake_ocr), ("PF", 2))
        self.assertEqual(ocr_calls["n"], 1)
        # read_real_card_front_stats 写入标准 entry_id（7阶彩 204 / 6阶红 209）
        front_7 = nvs.read_real_card_front_stats(None, None, sticker_crop=im_pill, rank=7, ocr_engine=fake_ocr)
        self.assertEqual(front_7["special_entries"], [{"name": "大前适性", "star": 2, "type": 3, "entry_id": 204}])
        front_6 = nvs.read_real_card_front_stats(None, None, sticker_crop=im_pill, rank=6, ocr_engine=fake_ocr)
        self.assertEqual(front_6["special_entries"], [{"name": "大前适性", "star": 2, "type": 3, "entry_id": 209}])

        # 3. NoteVisualScanSession(async_ocr=True) 全三桶（own + guild）后台异步精读回填，含昵称升格改名回溯与旧池原地补齐
        row1_img = Image.new("RGB", (160, 28), (252, 252, 252))
        ImageDraw.Draw(row1_img).rectangle((10, 8, 42, 20), fill=(35, 45, 60))
        row2_img = Image.new("RGB", (160, 28), (252, 252, 252))
        ImageDraw.Draw(row2_img).rectangle((10, 8, 56, 20), fill=(35, 45, 60))
        nick_img = Image.new("RGB", (120, 28), (255, 255, 255))
        ImageDraw.Draw(nick_img).rectangle((20, 8, 90, 20), fill=(30, 35, 45))

        def _seq_backend(im, _lang=None):
            w, _h = im.size
            if w == 120:
                return {"ok": True, "text": "酷酷的风格", "lines": ["酷酷的风格"], "confidence": 0.98}
            if w == 160:
                # 区分 row1 (黑块宽 32) vs row2 (黑块宽 46)
                px = im.getpixel((50, 14))
                if px[0] < 100:
                    return {"ok": True, "text": "投射上限+157", "lines": ["投射上限+157"], "confidence": 0.99}
                return {"ok": True, "text": "体能+83", "lines": ["体能+83"], "confidence": 0.99}
            return {"ok": True, "text": "小前", "lines": ["小前"], "confidence": 0.99}

        eng = local_ocr.LocalOcrEngine(backend=_seq_backend)
        sess = nvs.NoteVisualScanSession(avatar_matcher=self.matcher, ocr_engine=eng, async_ocr=True)
        try:
            fp = local_ocr.compute_nickname_strip_fingerprint(nick_img)
            f_guild = {
                "valid": True, "view_type": "formation_train_note_select_view", "bucket": "guild",
                "cards": [{
                    "actor_id": 1012, "actor_name": "望月", "score": 654, "rank": 7, "border_rank": 7,
                    "confidence": 0.85, "friend": fp, "nickname_fingerprint": fp, "nickname_is_fallback": True,
                    "borrow_sources": ["guild"], "row": 0, "col": 0,
                    "_nick_crop": nick_img, "_stat_crops": (row1_img, row2_img, im_pill),
                }],
                "reached_gold_boundary": False, "reached_low_score_cutoff": False, "full_screen_capacity": 4,
            }
            f_own = {
                "valid": True, "view_type": "train_note_main_view_v2", "bucket": "own",
                "cards": [{
                    "actor_id": 1007, "actor_name": "闪堂", "score": 612, "rank": 7, "border_rank": 7,
                    "confidence": 0.88, "row": 0, "col": 0,
                    "_stat_crops": (row1_img, row2_img, None),
                }],
                "reached_gold_boundary": False, "reached_low_score_cutoff": False, "full_screen_capacity": 12,
            }
            with mock.patch.object(nvs, "scan_note_frame", side_effect=[f_guild, f_own]):
                sess.feed_image(Image.new("RGB", (1920, 1080), (10, 20, 30)))
                sess.feed_image(Image.new("RGB", (1920, 1080), (40, 50, 60)))

            with tempfile.TemporaryDirectory() as td:
                pool_file = os.path.join(td, "note_pool.json")
                # 预置一条旧空属性视觉卡 + 一条 Layer 1 日志真值卡，验证原地补齐且绝不覆盖 log_gt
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

                res_c = sess.commit_to_pool(pool_file=pool_file)
                self.assertTrue(res_c["ok"])
                with open(pool_file, "r", encoding="utf-8") as f:
                    after = json.load(f)

                # 1) 旧空属性借用视觉卡原地补齐属性+上限+适性，零分身
                self.assertEqual(list(after["borrowed_notes"].keys()), ["v_borrow_old_empty"])
                bor_c = after["borrowed_notes"]["v_borrow_old_empty"]
                self.assertEqual(bor_c["stat_bonuses"], {"104": 83})
                self.assertEqual(bor_c["cap_bonuses"], {"101": 157})
                self.assertEqual(bor_c["position_sticker"], "SF")
                self.assertIn("投射上限+157", na.format_note_highlights(bor_c))
                self.assertIn("体能+83", na.format_note_highlights(bor_c))
                self.assertIn("小前适性2★", na.format_note_highlights(bor_c))

                # 2) Layer 1 log_gt 自有卡严格受保护，绝不被视觉属性覆写
                self.assertEqual(list(after["own_notes"].keys()), ["900888"])
                gt_own = after["own_notes"]["900888"]
                self.assertEqual(gt_own["stat_bonuses"], {"101": 99})
                self.assertEqual(gt_own["cap_bonuses"], {"102": 180})
        finally:
            sess.close()

    def test_front_gold_3star_and_eastern_superpower_sticker(self):
        """回归验证：正面 3★ 金底橙红星贴纸（位置适性 + 东部经理超能力）与 1~2★ 白底黄星贴纸全链路识别。"""
        from unittest import mock
        import local_ocr
        import note_advisor as na

        ocr_calls = {"n": 0}
        def _east_ocr(_im, _lang=None):
            ocr_calls["n"] += 1
            return {"ok": True, "text": "东部", "lines": ["东部"], "confidence": 0.99}
        def _sf_ocr(_im, _lang=None):
            ocr_calls["n"] += 1
            return {"ok": True, "text": "小前", "lines": ["小前"], "confidence": 0.99}
        east_eng = local_ocr.LocalOcrEngine(backend=_east_ocr)
        sf_eng = local_ocr.LocalOcrEngine(backend=_sf_ocr)

        # 1. 红卡纯橙红背景无贴纸 -> 0 OCR 调用
        im_orange = Image.new("RGB", (100, 28), (242, 128, 62))
        self.assertIsNone(nvs.read_real_card_scenario_sticker(im_orange, rank=6, ocr_engine=east_eng))
        self.assertEqual(ocr_calls["n"], 0)

        # 2. 3★ 金箔底 + 3 颗橙红星 -> 位置适性 3★ & 东部超能力 3★（彩=314 / 红=317）
        im_gold3 = Image.new("RGB", (100, 28), (255, 224, 96))
        dr_g = ImageDraw.Draw(im_gold3)
        dr_g.rectangle((54, 6, 94, 22), fill=(255, 118, 36))
        self.assertEqual(nvs.read_real_card_pos_sticker(im_gold3, ocr_engine=sf_eng), ("SF", 3))
        self.assertEqual(
            nvs.read_real_card_scenario_sticker(im_gold3, rank=7, ocr_engine=east_eng),
            {"entry_id": 314, "name": "经理的超能力", "star": 3, "type": 103},
        )
        self.assertEqual(
            nvs.read_real_card_scenario_sticker(im_gold3, rank=6, ocr_engine=east_eng),
            {"entry_id": 317, "name": "经理的超能力", "star": 3, "type": 103},
        )

        # 3. 1★ / 2★ 白底 + 亮黄星 -> 东部 1★ / 2★
        im_w1 = Image.new("RGB", (100, 28), (248, 250, 252))
        ImageDraw.Draw(im_w1).rectangle((60, 6, 76, 22), fill=(255, 200, 28))
        self.assertEqual(
            nvs.read_real_card_scenario_sticker(im_w1, rank=7, ocr_engine=east_eng),
            {"entry_id": 314, "name": "经理的超能力", "star": 1, "type": 103},
        )
        im_w2 = Image.new("RGB", (100, 28), (248, 250, 252))
        ImageDraw.Draw(im_w2).rectangle((56, 6, 86, 22), fill=(255, 200, 28))
        self.assertEqual(
            nvs.read_real_card_scenario_sticker(im_w2, rank=7, ocr_engine=east_eng),
            {"entry_id": 314, "name": "经理的超能力", "star": 2, "type": 103},
        )

        # 4. 4 元组 _stat_crops 经 async_ocr 异步精读后，经理的超能力与 3★ 适性正确入池并亮出 ✨超能力3★
        row1_img = Image.new("RGB", (160, 28), (252, 252, 252))
        ImageDraw.Draw(row1_img).rectangle((10, 8, 42, 20), fill=(35, 45, 60))
        row2_img = Image.new("RGB", (160, 28), (252, 252, 252))
        ImageDraw.Draw(row2_img).rectangle((10, 8, 56, 20), fill=(35, 45, 60))

        # 用高度区分上槽(27px -> 小前) 与下槽(26px -> 东部)
        up_gold = im_gold3.resize((100, 27))
        lo_gold = im_gold3.resize((100, 26))

        def _multi_ocr(im, _lang=None):
            w, h = im.size
            if w == 160:
                px = im.getpixel((50, 14))
                if px[0] < 100:
                    return {"ok": True, "text": "意识上限+156", "lines": ["意识上限+156"], "confidence": 0.99}
                return {"ok": True, "text": "弹跳+78", "lines": ["弹跳+78"], "confidence": 0.99}
            if h == 26:
                return {"ok": True, "text": "东部", "lines": ["东部"], "confidence": 0.99}
            return {"ok": True, "text": "小前", "lines": ["小前"], "confidence": 0.99}

        eng = local_ocr.LocalOcrEngine(backend=_multi_ocr)
        sess = nvs.NoteVisualScanSession(avatar_matcher=self.matcher, ocr_engine=eng, async_ocr=True)
        try:
            f_friend = {
                "valid": True, "view_type": "formation_train_note_select_view", "bucket": "friend",
                "cards": [{
                    "actor_id": 1029, "actor_name": "羽濑川", "score": 766, "rank": 7, "border_rank": 7,
                    "confidence": 0.90, "friend": "haruto", "borrow_sources": ["friend"], "row": 0, "col": 1,
                    "_stat_crops": (row1_img, row2_img, up_gold, lo_gold),
                }],
                "reached_gold_boundary": False, "reached_low_score_cutoff": False, "full_screen_capacity": 4,
            }
            with mock.patch.object(nvs, "scan_note_frame", return_value=f_friend):
                sess.feed_image(Image.new("RGB", (1920, 1080), (10, 20, 30)))

            with tempfile.TemporaryDirectory() as td:
                pool_file = os.path.join(td, "note_pool.json")
                with open(pool_file, "w", encoding="utf-8") as f:
                    json.dump({"own_notes": {}, "borrowed_notes": {}, "archived_ids": []}, f)
                res_c = sess.commit_to_pool(pool_file=pool_file)
                self.assertTrue(res_c["ok"])
                with open(pool_file, "r", encoding="utf-8") as f:
                    after = json.load(f)
                notes = list(after["borrowed_notes"].values())
                self.assertEqual(len(notes), 1)
                n0 = notes[0]
                sp_info = na.get_note_superpower_info(n0)
                self.assertTrue(sp_info["known"])
                self.assertEqual(sp_info["entry_id"], 314)
                self.assertEqual(sp_info["star"], 3)
                hl = na.format_note_highlights(n0)
                self.assertIn("✨超能力3★", hl)
                self.assertIn("小前适性3★", hl)
        finally:
            sess.close()

    def test_tab_switch_resets_unfinished_bucket_and_locks_green_bucket(self):
        """回归验证：先停协会半途 -> 切好友扫完亮绿 -> 切回协会顶部零假断层干净起跑；误切回已亮绿桶自动锁绿不打黄。"""
        from unittest import mock

        sess = nvs.NoteVisualScanSession(avatar_matcher=self.matcher, boundary_confirm_frames=1)
        im_seq = [Image.new("RGB", (1920, 1080), (10 + i * 10, 20 + i * 5, 30)) for i in range(6)]
        # 1. 开扫瞬间停在协会中部半行（仅 2 张完整卡 + 上下 2 张被裁残卡 -> 绝不可误触发 single_screen_complete 假亮绿！）
        f1_guild_mid = {
            "valid": True, "view_type": "formation_train_note_select_view", "bucket": "guild",
            "cards": [
                {"actor_id": 1020, "actor_name": "佐久间", "score": 609, "rank": 7, "border_rank": 7, "confidence": 0.9, "friend": "蔡某", "row": 0, "col": 0},
                {"actor_id": 1002, "actor_name": "龙宫寺", "score": 577, "rank": 7, "border_rank": 7, "confidence": 0.9, "friend": "邻座阿杜", "row": 0, "col": 1},
            ],
            "reached_gold_boundary": False, "reached_low_score_cutoff": False, "full_screen_capacity": 4,
            "clipped_slots": 2,
        }
        # 2-3. 切去好友栏并滑到金卡亮绿（顶屏满 4 卡语义，这里用 clipped_slots=2 标示未到底）
        f2_friend_top = {
            "valid": True, "view_type": "formation_train_note_select_view", "bucket": "friend",
            "cards": [
                {"actor_id": 1013, "actor_name": "百目鬼", "score": 717, "rank": 7, "border_rank": 7, "confidence": 0.9, "friend": "风波糖藕鱼", "row": 0, "col": 0},
                {"actor_id": 1030, "actor_name": "真崎", "score": 707, "rank": 7, "border_rank": 7, "confidence": 0.9, "friend": "不解语", "row": 0, "col": 1},
            ],
            "reached_gold_boundary": False, "reached_low_score_cutoff": False, "full_screen_capacity": 4,
            "clipped_slots": 2,
        }
        f3_friend_bot = {
            "valid": True, "view_type": "formation_train_note_select_view", "bucket": "friend",
            "cards": [
                {"actor_id": 1030, "actor_name": "真崎", "score": 707, "rank": 7, "border_rank": 7, "confidence": 0.9, "friend": "不解语", "row": 0, "col": 0},
                {"actor_id": 1007, "actor_name": "闪堂", "score": 320, "rank": 5, "border_rank": 5, "confidence": 0.9, "friend": "金卡好友", "row": 0, "col": 1},
            ],
            "reached_gold_boundary": True, "reached_low_score_cutoff": True, "full_screen_capacity": 4,
        }
        # 4-5. 切回协会栏（游戏重置回顶部，与 f1_guild_mid 零重叠！）-> 自动重置干净起跑，再滑到金卡亮绿
        f4_guild_top = {
            "valid": True, "view_type": "formation_train_note_select_view", "bucket": "guild",
            "cards": [
                {"actor_id": 1046, "actor_name": "希雅", "score": 768, "rank": 7, "border_rank": 7, "confidence": 0.9, "friend": "一墨末末", "row": 0, "col": 0},
                {"actor_id": 1002, "actor_name": "龙宫寺", "score": 756, "rank": 7, "border_rank": 7, "confidence": 0.9, "friend": "长亭晚雨初歇", "row": 0, "col": 1},
            ],
            "reached_gold_boundary": False, "reached_low_score_cutoff": False, "full_screen_capacity": 4,
            "clipped_slots": 2,
        }
        f5_guild_bot = {
            "valid": True, "view_type": "formation_train_note_select_view", "bucket": "guild",
            "cards": [
                {"actor_id": 1002, "actor_name": "龙宫寺", "score": 756, "rank": 7, "border_rank": 7, "confidence": 0.9, "friend": "长亭晚雨初歇", "row": 0, "col": 0},
                {"actor_id": 1020, "actor_name": "佐久间", "score": 221, "rank": 4, "border_rank": 4, "confidence": 0.9, "friend": "抽象艺术", "row": 0, "col": 1},
            ],
            "reached_gold_boundary": True, "reached_low_score_cutoff": True, "full_screen_capacity": 4,
        }
        # 6. 误点切回已亮绿的好友栏（游戏重置回顶部，与好友底部新卡零重叠模拟）
        f6_friend_reenter = {
            "valid": True, "view_type": "formation_train_note_select_view", "bucket": "friend",
            "cards": [
                {"actor_id": 1013, "actor_name": "百目鬼", "score": 717, "rank": 7, "border_rank": 7, "confidence": 0.9, "friend": "风波糖藕鱼", "row": 0, "col": 0},
            ],
            "reached_gold_boundary": False, "reached_low_score_cutoff": False, "full_screen_capacity": 4,
        }

        with mock.patch.object(
            nvs,
            "scan_note_frame",
            side_effect=[f1_guild_mid, f2_friend_top, f3_friend_bot, f4_guild_top, f5_guild_bot, f6_friend_reenter],
        ):
            sess.feed_image(im_seq[0])
            sess.feed_image(im_seq[1])
            sess.feed_image(im_seq[2])
            self.assertTrue(sess.is_bucket_authoritative("friend"))

            r4 = sess.feed_image(im_seq[3])
            self.assertFalse(r4["continuity_broken"], "切回未完成协会栏顶部应自动清旧残帧起跑，绝不报死锁假断层")
            self.assertEqual(sorted(c["friend"] for c in sess.buckets["guild"].cards.values()), ["一墨末末", "长亭晚雨初歇"])

            r5 = sess.feed_image(im_seq[4])
            self.assertFalse(r5["continuity_broken"])
            self.assertTrue(sess.is_bucket_authoritative("guild"))

            r6 = sess.feed_image(im_seq[5])
            self.assertTrue(r6.get("bucket_locked_green"))
            self.assertFalse(r6["continuity_broken"])
            self.assertTrue(sess.is_bucket_authoritative("friend"))
            self.assertEqual(len(sess.buckets["friend"].cards), 2)


class TestSingleTruthWatermarkAndPruning(unittest.TestCase):
    """验证单一真值时间水印防复活、新视觉胜旧日志、失效手动覆盖自动断根、器材防假50锁死与云同步水印淘汰。"""

    def test_log_rescan_never_resurrects_visual_pruned_notes_or_manual_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            pool_file = os.path.join(tmp, "note_pool.json")
            ov_file = os.path.join(tmp, "note_overrides.json")
            docs_dir = os.path.join(tmp, "Documents")
            log_dir = os.path.join(docs_dir, "Logs")
            os.makedirs(log_dir, exist_ok=True)

            # 准备一份旧日志（1小时前），包含 2 张自备卡（700001 保留、700002 已分解）和 2 张借卡（800001 好友已删、800002 好友换卡）
            old_ts = time.time() - 3600.0
            tm_old = time.localtime(old_ts)
            ts_prefix = time.strftime("[%m-%d %H:%M:%S]", tm_old)
            log_name = time.strftime("%m_%d___%H_%M_%S___log.txt", tm_old)
            log_path = os.path.join(log_dir, log_name)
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

            # 写入一条历史手动借用条（复现本机 Sinlem 幽灵复活场景）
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

                # 1. 初次日志同步：旧日志 4 张卡 + 手动 Sinlem 全部入池
                p0 = na.sync_note_and_actor_pool(chars, entries_cat, docs_dir=docs_dir, log_dir=log_dir, force_rescan=True)
                self.assertIn("700001", p0["own_notes"])
                self.assertIn("700002", p0["own_notes"])
                self.assertIn("800001", p0["borrowed_notes"])
                self.assertIn("800002", p0["borrowed_notes"])
                self.assertIn("900000000001033", p0["borrowed_notes"])

                # 2. 视觉完整核销 own（仅见 700001）与 friend（仅见换卡大佬的新卡 1046/710；已删好友与 Sinlem 均未见）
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

                # 验证失效的 manual_borrow_overrides 已被自动从 config/note_overrides.json 断根并写入 _lww_meta 删除墓碑
                with open(ov_file, "r", encoding="utf-8") as f:
                    ov_after = json.load(f)
                self.assertNotIn("900000000001033", ov_after.get("manual_borrow_overrides") or {})
                self.assertTrue(ov_after["_lww_meta"]["manual_borrow"]["900000000001033"]["_deleted"])

                # 3. 再次执行全量强制日志重扫（模拟总览刷新/进行中日志追加重扫）：
                #    被视觉证伪的 700002 / 800001 / 800002 / Sinlem 均绝不复活，换卡大佬的新视觉卡绝不被旧日志反杀！
                p_after = na.sync_note_and_actor_pool(chars, entries_cat, docs_dir=docs_dir, log_dir=log_dir, force_rescan=True)
                self.assertEqual(set(p_after["own_notes"].keys()), {"700001"})
                self.assertNotIn("700002", p_after["own_notes"])
                self.assertNotIn("800001", p_after["borrowed_notes"])
                self.assertNotIn("800002", p_after["borrowed_notes"])
                self.assertNotIn("900000000001033", p_after["borrowed_notes"])
                self.assertTrue(
                    any(n["friend"] == "换卡大佬" and n["actor_id"] == 1046 and n["score"] == 710 for n in p_after["borrowed_notes"].values())
                )

                # 4. 完整核销之后新打一局日志（晚于水印 60 秒）产出新卡 700003，应正常合入活跃池！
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

    def test_equip_watermark_and_unverified_level_does_not_lock_true_level(self):
        import equipment_advisor as ea

        with tempfile.TemporaryDirectory() as tmp:
            pool_file = os.path.join(tmp, "equip_pool.json")
            ov_file = os.path.join(tmp, "equip_overrides.json")
            docs_dir = os.path.join(tmp, "Documents")
            log_dir = os.path.join(docs_dir, "Logs")
            os.makedirs(log_dir, exist_ok=True)

            old_ts = time.time() - 3600.0
            ts_prefix = time.strftime("[%m-%d %H:%M:%S]", time.localtime(old_ts))
            log_path = os.path.join(log_dir, time.strftime("%m_%d___%H_%M_%S___log.txt", time.localtime(old_ts)))
            with open(log_path, "w", encoding="utf-8") as f:
                f.write(
                    f"{ts_prefix} supactor_card_ids = {{ [1] = 10001, [2] = 10002 }}\n"
                    f"{ts_prefix} supactor_borrow_info = {{ abbr_info = {{ avatar = {{}} }}, supactor_data = {{}} }}\n"
                    f"{ts_prefix} supactor_dict = {{\n"
                    f"  [10001] = {{ awake_level = 0, break_level = 1, card_id = 10001, cfg_id = 11002, level = 30, used_status = 0 }},\n"
                    f"  [10002] = {{ awake_level = 0, break_level = 0, card_id = 10002, cfg_id = 15002, level = 20, used_status = 0 }}\n"
                    f"}}\n"
                )
            os.utime(log_path, (old_ts, old_ts))

            orig_pool, orig_ov = ea.EQUIP_POOL_FILE, ea.EQUIP_OVERRIDES_FILE
            try:
                ea.EQUIP_POOL_FILE = pool_file
                ea.EQUIP_OVERRIDES_FILE = ov_file
                ea._CACHED_DATA = None
                ea._CACHED_MTIMES = None

                # 1. 视觉完整核销只看到 11002（且未读出等级 level_detected=False），没看到 15002
                r_vis = ea.merge_visual_equip_scan(
                    [{"cfg_id": 11002, "level": 50, "level_detected": False, "awake_level": 0, "break_level": 0}],
                    authoritative_sweep=True,
                    pool_file=pool_file,
                )
                self.assertTrue(r_vis["ok"])
                self.assertTrue(r_vis["authoritative_sweep"])

                # 2. 日志重扫：15002 早于水印绝不复活；11002 因 level_verified=False，日志真实 Lv.30 正确覆盖假 Lv.50！
                ep = ea.sync_equip_pool(docs_dir=docs_dir, log_dir=log_dir, force_rescan=True)
                self.assertIn("11002", ep["owned_cards"])
                self.assertNotIn("15002", ep["owned_cards"])
                self.assertEqual(ep["owned_cards"]["11002"]["level"], 30)
                self.assertEqual(ep["owned_cards"]["11002"]["card_id"], 10001)
            finally:
                ea.EQUIP_POOL_FILE = orig_pool
                ea.EQUIP_OVERRIDES_FILE = orig_ov
                ea._CACHED_DATA = None
                ea._CACHED_MTIMES = None

    def test_cloud_sync_note_pool_authoritative_sweep_prunes_stale_remote(self):
        import cloud_sync as cs

        local_bundle = {
            "schema_version": 1,
            "updated_at": 2000.0,
            "note_pool": {
                "owned_actors": [1030],
                "own_notes": {
                    "700001": {"note_id": 700001, "actor_id": 1030, "score": 640, "rank": 7, "visual_seen_at": 2000.0},
                },
                "borrowed_notes": {
                    "800001": {"note_id": 800001, "actor_id": 1007, "score": 660, "rank": 7, "friend": "留存好友", "borrow_sources": ["friend"], "visual_seen_at": 2000.0},
                },
                "bucket_sweeps": {
                    "own": {"mtime": 2000.0, "date": "2026-12-01", "count": 1},
                    "friend": {"mtime": 2000.0, "date": "2026-12-01", "count": 1},
                },
                "last_authoritative_sweep_mtime": 2000.0,
            },
        }
        remote_bundle = {
            "schema_version": 1,
            "updated_at": 1500.0,
            "note_pool": {
                "owned_actors": [1030, 1015, 1046],
                "own_notes": {
                    "700001": {"note_id": 700001, "actor_id": 1030, "score": 640, "rank": 7, "log_seen_at": 1200.0},
                    # 远端残留旧卡（早于 local 2000.0 水印）-> 必须淘汰！
                    "700002": {"note_id": 700002, "actor_id": 1015, "score": 310, "rank": 5, "log_seen_at": 1200.0},
                    # 远端晚于水印的新卡（2100.0 > 2000.0）-> 必须保留！
                    "700003": {"note_id": 700003, "actor_id": 1046, "score": 720, "rank": 7, "log_seen_at": 2100.0},
                },
                "borrowed_notes": {
                    "800002": {"note_id": 800002, "actor_id": 1002, "score": 610, "rank": 7, "friend": "已删好友", "borrow_sources": ["friend"], "log_seen_at": 1200.0},
                },
                "bucket_sweeps": {
                    "own": {"mtime": 1000.0, "date": "2026-11-30", "count": 2},
                    "friend": {"mtime": 1000.0, "date": "2026-11-30", "count": 2},
                },
                "last_authoritative_sweep_mtime": 1000.0,
            },
        }
        merged = cs.merge_sync_bundle(local_bundle, remote_bundle)
        m_np = merged["note_pool"]
        self.assertIn("700001", m_np["own_notes"])
        self.assertNotIn("700002", m_np["own_notes"])
        self.assertIn("700003", m_np["own_notes"])
        self.assertIn("700002", m_np.get("soft_archived_own") or {})
        self.assertIn("800001", m_np["borrowed_notes"])
        self.assertNotIn("800002", m_np["borrowed_notes"])
        self.assertIn("800002", m_np.get("soft_archived_borrowed") or {})


class TestBottomGapGuardAndMinRankModes(unittest.TestCase):
    """回归验证：笔记背包底边半截第3行绝不误判触底，以及仅彩/彩红/彩红金三档跟拍边界与HUD联动。"""

    def test_bottom_gap_rejects_partial_third_row_and_accepts_true_empty_bottom(self):
        import note_card_parser as ncp

        def _draw_bag_card(img: Image.Image, bx0: int, bw: int, y1: int, hbox: int, actor_id: int, score: int, rank: int) -> None:
            cw = int(round(1.070 * bw))
            ch = int(round(1.186 * bw))
            lx = int(round(bx0 - 0.032 * bw))
            ty = int(round(y1 - 0.587 * bw))
            card_img = Image.new("RGB", (cw, ch), (252, 253, 255))
            dr = ImageDraw.Draw(card_img)
            _draw_card_border(card_img, 0, 0, cw, ch, rank)
            av_x0, av_y0, av_x1, av_y1 = int(cw * 0.09), int(ch * 0.08), int(cw * 0.40), int(ch * 0.48)
            with Image.open(_find_head_path(actor_id)) as hd:
                hd_r = hd.convert("RGBA").resize((av_x1 - av_x0, av_y1 - av_y0), Image.Resampling.BILINEAR)
                card_img.paste(hd_r, (av_x0, av_y0), hd_r)
            y4_rel = (y1 - ty) + hbox
            if rank == 7:
                dr.rectangle((6, y4_rel + 2, cw - 6, ch - 6), fill=(86, 236, 240))
            bx0_rel = bx0 - lx
            bx1_rel = bx0_rel + bw - 1
            d1 = int(round(hbox * 0.47))
            gap = max(3, int(round(hbox * 0.06)))
            for ly in (y1 - ty, y1 - ty + d1, y1 - ty + d1 + gap, y4_rel):
                dr.line((bx0_rel, ly, bx1_rel, ly), fill=(36, 48, 66), width=2)
            _draw_baked_digits(
                card_img,
                str(score),
                bx0_rel + int(bw * 0.56),
                y4_rel + max(4, int(hbox * 0.14)),
                dw=max(8, int(round(bw * 0.062))),
                dh=max(14, int(round(hbox * 0.28))),
                gap=3,
                color=(96, 124, 158),
            )
            img.paste(card_img, (lx, ty))

        matcher = nvs.get_default_avatar_matcher()
        w, h = 1920, 1080
        bw = int(round(ncp.REAL_BAG_BOX_W_1080))
        hbox = 67
        actors = [1030, 1011, 1010, 1007, 1018, 1020, 1016, 1009, 1001, 1012, 1033, 1046]

        # 构造首屏满 2 行（12 张彩卡），第 2 行底边在 y≈725（距离 clip_y1=990 有 265px > 0.48*226）
        base_img = Image.new("RGB", (w, h), (236, 243, 250))
        for idx, aid in enumerate(actors):
            r, col = idx // 6, idx % 6
            bx0 = 435 + col * 232
            y1 = 305 + r * 285
            _draw_bag_card(base_img, bx0, bw, y1, hbox, aid, 650 - idx * 10, 7)

        # Case 1：第 2 行下方彻底空白 -> 正确识别为触底 frame_at_bottom=True
        res_empty = ncp.scan_note_bag_frame(base_img, avatar_matcher=matcher)
        self.assertTrue(res_empty["valid"])
        self.assertEqual(len(res_empty["cards"]), 12)
        self.assertTrue(res_empty["frame_at_bottom"], "真实纯空底板应识别为触底")

        # Case 2：第 3 行仅露出上半截红卡（头像+红边框在 y=795..985，属性框掉在 0.90*h 下方未被 bag_rows 检出）
        # -> 绝不可误判 frame_at_bottom=True！
        img_partial_row3 = base_img.copy()
        for col in range(6):
            bx0 = 435 + col * 232
            # 让第 3 行卡片顶部位于 y≈795，y1≈907, y4≈974（超出 bag_rows 的 y_max=972）
            _draw_bag_card(img_partial_row3, bx0, bw, 920, hbox, actors[col], 440 - col * 5, 6)
        res_partial = ncp.scan_note_bag_frame(img_partial_row3, avatar_matcher=matcher)
        self.assertTrue(res_partial["valid"])
        self.assertEqual(len(res_partial["cards"]), 12)
        self.assertFalse(res_partial["frame_at_bottom"], "下方露半截第3行红卡时绝不可误判触底提前停拍")

    def test_min_rank_toggle_modes_only_rainbow_default_and_with_gold(self):
        from unittest import mock
        import hud_badges

        def _fake_img(tag: int):
            im = Image.new("RGB", (64, 36), (tag * 30 % 250, 120, 200))
            return im

        # 1. 仅彩模式（min_rank=7）：露出 6 阶红卡即停，只保留 7 阶彩、不收红也不触发新手收金
        sess_rb = nvs.NoteVisualScanSession(
            min_rank=7,
            include_gold_for_newbie=False,
            boundary_confirm_frames=1,
            mixed_order_confirm_frames=1,
            debounce_ghost_cards=False,
            async_ocr=False,
        )
        frame_rb_and_red = {
            "valid": True,
            "view_type": "train_note_main_view_v2",
            "bucket": "own",
            "layout_mode": "classic",
            "reached_gold_boundary": False,
            "reached_low_score_cutoff": False,
            "cards": [
                {"actor_id": 1030, "actor_name": "真崎", "score": 650, "rank": 7, "border_rank": 7, "confidence": 0.95, "row": 0, "col": 0},
                {"actor_id": 1011, "actor_name": "羽田", "score": 430, "rank": 6, "border_rank": 6, "confidence": 0.95, "row": 0, "col": 1},
            ],
        }
        with mock.patch.object(nvs, "scan_note_frame", return_value=frame_rb_and_red):
            out_rb = sess_rb.feed_image(_fake_img(1), force=True)
        self.assertTrue(out_rb["valid"])
        self.assertTrue(sess_rb.is_bucket_authoritative("own"))
        self.assertEqual(len(sess_rb.buckets["own"].cards), 1)
        self.assertEqual(sess_rb.total_tier_counts()["rainbow"], 1)
        self.assertEqual(sess_rb.total_tier_counts()["red"], 0)
        self.assertIn("仅彩", sess_rb.get_three_lights_status()["own"]["state_text"])

        # 2. 彩+红+金模式（min_rank=5）：露 5 阶金卡不停且收金卡；露 4 阶紫卡才触发边界停
        sess_gold = nvs.NoteVisualScanSession(
            min_rank=5,
            include_gold_for_newbie=False,
            boundary_confirm_frames=1,
            mixed_order_confirm_frames=1,
            debounce_ghost_cards=False,
            async_ocr=False,
        )
        frame_with_gold = {
            "valid": True,
            "view_type": "train_note_main_view_v2",
            "bucket": "own",
            "layout_mode": "classic",
            "reached_gold_boundary": True,  # 模拟老扫描器把金卡当边界，min_rank=5 必须免疫！
            "reached_low_score_cutoff": True,
            "cards": [
                {"actor_id": 1030, "actor_name": "真崎", "score": 650, "rank": 7, "border_rank": 7, "confidence": 0.95, "row": 0, "col": 0},
                {"actor_id": 1011, "actor_name": "羽田", "score": 430, "rank": 6, "border_rank": 6, "confidence": 0.95, "row": 0, "col": 1},
                {"actor_id": 1007, "actor_name": "闪堂", "score": 320, "rank": 5, "border_rank": 5, "confidence": 0.95, "row": 0, "col": 2},
            ],
        }
        frame_with_purple = {
            "valid": True,
            "view_type": "train_note_main_view_v2",
            "bucket": "own",
            "layout_mode": "classic",
            "reached_gold_boundary": True,
            "reached_low_score_cutoff": True,
            "cards": [
                {"actor_id": 1007, "actor_name": "闪堂", "score": 320, "rank": 5, "border_rank": 5, "confidence": 0.95, "row": 0, "col": 0},
                {"actor_id": 1001, "actor_name": "澪奈", "score": 210, "rank": 4, "border_rank": 4, "confidence": 0.95, "row": 0, "col": 1},
            ],
        }
        with mock.patch.object(nvs, "scan_note_frame", return_value=frame_with_gold):
            sess_gold.feed_image(_fake_img(2), force=True)
        self.assertFalse(sess_gold.is_bucket_authoritative("own"), "彩+红+金模式露金卡绝不可提前停")
        self.assertEqual(sess_gold.total_tier_counts()["gold"], 1)

        with mock.patch.object(nvs, "scan_note_frame", return_value=frame_with_purple):
            sess_gold.feed_image(_fake_img(3), force=True)
        self.assertTrue(sess_gold.is_bucket_authoritative("own"), "彩+红+金模式露紫卡应触发边界完成")
        self.assertEqual(len(sess_gold.buckets["own"].cards), 3)
        self.assertIn("彩+红+金", sess_gold.get_three_lights_status()["own"]["state_text"])

        # 3. 游戏内 HUD 浮条随 min_rank 动态文案校验
        b7 = hud_badges.build_live_scan_badge_specs({"kind": "note", "active": True, "phase_state": "scanning", "min_rank": 7, "rainbow_count": 3, "red_count": 0, "gold_count": 0, "total_cards": 3})[0]
        self.assertEqual(b7["left"], "跟拍仅彩")
        self.assertIn("露红卡", b7["right"])
        b5 = hud_badges.build_live_scan_badge_specs({"kind": "note", "active": True, "phase_state": "scanning", "min_rank": 5, "rainbow_count": 3, "red_count": 2, "gold_count": 1, "total_cards": 6})[0]
        self.assertEqual(b5["left"], "彩红金")
        self.assertIn("露紫卡", b5["right"])


class TestRainbowNoteAutoCapture(unittest.TestCase):
    """完赛结算分解 & 笔记页分解/合成「出 7 阶彩自动入库」全链路与 4 道防呆红线回归。"""

    def test_real_screenshots_trans_result_and_settlement_breakdown(self):
        """实机归档图回归：私有仓存在 `ai/inbox/assets/*.jpg` 时验证宽屏与 1080p 双解析器全字段准确。"""
        base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        p_trans = os.path.join(base, "ai", "inbox", "assets", "2026-12-01-train_note_trans_result_view.jpg")
        p_end = os.path.join(base, "ai", "inbox", "assets", "2026-12-01-edu_end_note_breakdown_result.jpg")
        if not (os.path.exists(p_trans) and os.path.exists(p_end)):
            self.skipTest("public repo omits private inbox reference screenshots")

        im1 = Image.open(p_trans).crop((0, 53, 2000, 1125))
        r1 = nvs.scan_note_trans_result_frame(im1)
        self.assertTrue(r1["valid"])
        self.assertEqual(r1["view_type"], "train_note_trans_result_view")
        c1 = r1["cards"][0]
        self.assertEqual(c1["actor_id"], 1042)
        self.assertEqual(c1["actor_name"], "远野")
        self.assertEqual(c1["rank"], 6)
        self.assertEqual(c1["score"], 358)
        self.assertEqual(c1["stat_bonuses"].get("102"), 61)
        self.assertEqual(c1["cap_bonuses"].get("105"), 149)
        self.assertEqual(c1.get("position_sticker"), "C★")
        self.assertEqual(c1.get("harmony_targets"), {"1021": 1, "1046": 1})

        im2 = Image.open(p_end).crop((0, 53, 2000, 1125))
        r2 = nvs.scan_edu_end_note_breakdown_frame(im2)
        self.assertTrue(r2["valid"])
        self.assertEqual(r2["view_type"], "edu_end_note_breakdown_result")
        c2 = r2["cards"][0]
        self.assertEqual(c2["actor_id"], 1042)
        self.assertEqual(c2["actor_name"], "远野")
        self.assertEqual(c2["rank"], 4)
        self.assertEqual(c2["score"], 193)
        self.assertEqual(c2["stat_bonuses"].get("101"), 39)
        self.assertEqual(c2["cap_bonuses"].get("104"), 80)

    def test_upsert_visual_own_notes_four_guardrails(self):
        """校验 4 道红线：仅收 7 阶彩、不动 own 水印、绝不覆写 log_gt、详情仅补全已有自有彩、诚实处理脏标。"""
        import note_advisor as na

        with tempfile.TemporaryDirectory() as td:
            pool_file = os.path.join(td, "note_pool.json")
            orig_sweep_ts = 1700000100.0
            seed_pool = {
                "owned_actors": [1001, 1007],
                "own_notes": {
                    "88001": {
                        "note_id": "88001",
                        "actor_id": 1007,
                        "actor_name": "闪堂",
                        "rank": 7,
                        "score": 583,
                        "source": "log_gt",
                        "precision_layer": "log_gt",
                        "stat_bonuses": {"101": 88},
                        "cap_bonuses": {"102": 160},
                        "harmony_targets": {"1046": 2},
                        "harmony_star": 2,
                        "harmony_bonus": 5,
                    },
                    "v_own_keep_red": {
                        "note_id": "v_own_keep_red",
                        "actor_id": 1042,
                        "actor_name": "远野",
                        "rank": 6,
                        "score": 358,
                        "source": "visual_front",
                        "precision_layer": "visual_front",
                    },
                },
                "borrowed_notes": {
                    "v_bor_1": {
                        "note_id": "v_bor_1",
                        "actor_id": 1030,
                        "actor_name": "真崎",
                        "rank": 7,
                        "score": 647,
                        "friend": "岚山雨",
                        "borrow_sources": ["friend"],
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

            # 1) 混入 6 阶红、低分假彩(rank=7 score=310)、真 7 阶彩(1001 545) 与同卡 log_gt(1007 583)
            res = na.upsert_visual_own_notes(
                [
                    {"actor_id": 1042, "actor_name": "远野", "rank": 6, "score": 388, "stat_bonuses": {"102": 60}},
                    {"actor_id": 1042, "actor_name": "远野", "rank": 7, "score": 310},
                    {"actor_id": 1001, "actor_name": "澪奈", "rank": 7, "score": 545, "stat_bonuses": {"101": 72}, "cap_bonuses": {"105": 150}},
                    {"actor_id": 1007, "actor_name": "闪堂", "rank": 7, "score": 583, "stat_bonuses": {"101": 11}},
                ],
                detail_updates=[
                    # 借用卡的详情绝不能误新建进 own_notes
                    {"actor_id": 1030, "actor_name": "真崎", "rank": 7, "score": 647, "harmony_targets": {"1046": 3}},
                    # 本批刚收的 1001 545 允许原地补全契合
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

            # 红线 1：不动 own 水印、绝不删旧红卡
            self.assertEqual(after["bucket_sweeps"]["own"]["mtime"], orig_sweep_ts)
            self.assertEqual(after["last_authoritative_sweep_mtime"], orig_sweep_ts)
            self.assertIn("v_own_keep_red", after["own_notes"])
            self.assertEqual(len(after["own_notes"]), 3)
            # 借用卡 1030 绝不串进 own_notes
            self.assertFalse(any(int(v.get("actor_id") or 0) == 1030 for v in after["own_notes"].values()))
            # Layer 1 log_gt 严格受保护
            self.assertEqual(after["own_notes"]["88001"]["stat_bonuses"], {"101": 88})
            self.assertEqual(after["own_notes"]["88001"]["harmony_targets"], {"1046": 2})
            # 新收 1001 545 原地补全了专属契合
            new_card = next(v for v in after["own_notes"].values() if int(v.get("actor_id") or 0) == 1001)
            self.assertEqual(new_card["harmony_targets"], {"1002": 2})
            self.assertEqual(new_card["stat_bonuses"], {"101": 72})
            # 红线 4a：完赛结算自动抓帧完成后，该次完赛及 15s 内伴生 decompose 不翻黄
            self.assertEqual(after["freshness"]["state"], "verified")

            # 红线 4b：随后在笔记页主动合成消耗旧卡 -> 必须诚实保持 dirty 黄点
            after["dirty_events"].append(
                {"event": "note.cs_compound_note", "label": "合成新笔记", "mtime": 1700000260.0, "log": "a.txt"}
            )
            fresh_after_compound = na.compute_note_freshness(after)
            self.assertEqual(fresh_after_compound["state"], "dirty")
            self.assertIn("合成新笔记", fresh_after_compound["dirty_reasons"])

    def test_auto_capture_controller_state_machine_debounce_occlusion_and_hud_toast(self):
        """校验自动抓帧控制器：日志精准触发、遮挡暂挂、连续 2 帧防抖、详情补全与借卡页防串库隔离、HUD 轻播报。"""
        from unittest import mock
        import hud_badges
        import log_mirror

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

            # 1) 喂入完赛结算分解日志序列，验证 LiveLogMirror 派发事件并启动 settlement 窗口
            with open(log_file, "a", encoding="utf-8") as f:
                f.write("[12-01 19:11:40]:[INFO] [UIManager] <color=cyan>OpenUIView</color> 1 true ui.view.education.edu_end.education_auto_end_reward_view\n")
                f.write("[12-01 19:11:41]:[INFO] [UIManager] <color=cyan>OpenUIView</color> 2 true ui.view.education.edu_end.edu_end_note_breakdown_view\n")
                f.write("[12-01 19:11:44]:[INFO] [NETWORK] dispatch:    note.cs_batch_note_trans_finalactors    {\n")
                f.write("[12-01 19:11:44]:[INFO] [UIManager] <color=cyan>CloseUIView</color> 3 ui.view.education.edu_end.edu_end_note_breakdown_view\n")
            evs = mirror.poll()
            acts = ctrl.handle_events(evs, mirror_state=mirror.state)
            self.assertIn("arm_settlement", acts)
            self.assertIn("start:settlement", acts)
            self.assertTrue(ctrl.is_running())

            # 2) 活动积分弹窗遮挡 -> 暂挂抓帧；关闭后立即恢复
            ctrl.handle_events([{"kind": "view_open", "name": "activity_edu_extra_pt_reward_view"}])
            self.assertTrue(ctrl.is_occluded())
            dummy_frame = Image.new("RGB", (64, 64), (20, 20, 20))
            occluded_out = ctrl.process_frame_once(dummy_frame, mode="settlement")
            self.assertTrue(occluded_out.get("occluded"))
            ctrl.handle_events([{"kind": "view_close", "name": "activity_edu_extra_pt_reward_view"}])
            self.assertFalse(ctrl.is_occluded())

            # 3) 连帧防抖：第 1 帧 7 阶彩不落盘，第 2 帧一致命中才落盘 + 轻播报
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

            # 被动出彩自动入库属于后台静默同步，游戏内 HUD 不渲染悬浮胶囊
            specs = hud_badges.build_live_scan_badge_specs(toasts[0]["payload"])
            self.assertEqual(specs, [])

            # 4) 紧随点开详情原地补全专属契合
            det_acts = ctrl.handle_events([{"kind": "view_open", "name": "train_note_detail_view"}])
            self.assertIn("start:detail_enrich", det_acts)
            fake_det = {
                "valid": True,
                "view_type": "train_note_detail_view",
                "detail_note": {
                    "actor_id": 1001, "actor_name": "澪奈", "rank": 7, "score": 545,
                    "harmony_targets": {"1007": 2}, "harmony_star": 2, "harmony_bonus": 5,
                },
            }
            with mock.patch.object(nvs, "scan_note_frame", return_value=fake_det):
                r_det = ctrl.process_frame_once(dummy_frame, mode="detail_enrich")
                self.assertTrue(r_det["detail_applied"])
            self.assertEqual(len(toasts), 2)
            det_specs = hud_badges.build_live_scan_badge_specs(toasts[1]["payload"])
            self.assertEqual(det_specs, [])

            # 未传自定义 publish_hud_fn 时，默认完全静默，不向游戏内 HUD 状态文件发布提示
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

            # 5) 一旦进入选卡页或好友页，立即废除详情补全资格，绝不误触发防借卡串库
            ctrl.handle_events([
                {"kind": "view_close", "name": "train_note_detail_view"},
                {"kind": "view_open", "name": "formation_train_note_select_view"},
            ])
            blocked_acts = ctrl.handle_events([{"kind": "view_open", "name": "train_note_detail_view"}])
            self.assertNotIn("start:detail_enrich", blocked_acts)
            mirror.close()

    def test_auto_capture_settlement_quick_click_detail_direct_upsert_and_resume(self):
        """
        回归验证（完赛分解后抢先秒点详情弹窗）：
        1. 分解关闭确认弹窗后，若玩家在 settlement 尚未凑满 2 帧前就立刻点开 `train_note_detail_view`，
           必须立即转入 `detail_enrich` 并经 2 帧防抖直接收录 7 阶彩 + 完整背面词条 + 置位完赛免翻黄；
        2. 若玩家在结算页先点开的是低阶卡详情，不误收录且关闭详情后自动 `resume:settlement` 继续抓底页；
        3. `train_note_detail_view` 对 settlement 视为遮挡（防烧超时）但对 detail_enrich 不遮挡；
        4. 进入非白名单/借卡页时严禁触发直录，彻底杜绝借卡串库。
        """
        from unittest import mock
        import note_advisor as na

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

            # 1) 完整复现 22:06 日志时序：结算分解刚结束，玩家 2~3s 内抢先点开详情
            ctrl.feed_log_line("[12-13 22:06:20]:[INFO] [UIManager] <color=cyan>OpenUIView</color> 1 true ui.view.education.edu_end.education_end_reward_view")
            ctrl.feed_log_line("[12-13 22:06:23]:[INFO] [UIManager] <color=cyan>OpenUIView</color> 2 true ui.view.education.edu_end.edu_end_note_breakdown_view")
            ctrl.feed_log_line("[12-13 22:06:25]:[INFO] [NETWORK] dispatch:    note.cs_batch_note_trans_finalactors    {")
            ctrl.feed_log_line("[12-13 22:06:25]:[INFO] [UIManager] <color=cyan>CloseUIView</color> 3 ui.view.education.edu_end.edu_end_note_breakdown_view")
            self.assertEqual(ctrl._mode, "settlement")

            # 先模拟点开低阶金卡详情 -> 忽略低阶，关掉后自动 resume:settlement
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
                r_gold = ctrl.process_frame_once(dummy_frame, mode="detail_enrich")
                self.assertTrue(r_gold.get("ignored_low_rank"))
                self.assertEqual(len(toasts), 0)

            acts_close_gold = ctrl.handle_events([{"kind": "view_close", "name": "train_note_detail_view"}])
            self.assertIn("stop:detail_enrich", acts_close_gold)
            self.assertIn("resume:settlement", acts_close_gold)
            self.assertEqual(ctrl._mode, "settlement")

            # 再点开 7 阶彩希雅详情 -> 第 1 帧暂存防抖，第 2 帧直接收录 + 完整词条 + 免翻黄
            acts_rb = ctrl.handle_events([{"kind": "view_open", "name": "train_note_detail_view"}])
            self.assertIn("start:detail_enrich", acts_rb)
            fake_rb_det = {
                "valid": True,
                "view_type": "train_note_detail_view",
                "detail_note": {
                    "actor_id": 1046,
                    "actor_name": "希雅",
                    "rank": 7,
                    "score": 568,
                    "border_rank": 7,
                    "stat_bonuses": {"102": 75},
                    "cap_bonuses": {"103": 152},
                    "harmony_targets": {"1001": 2},
                    "harmony_star": 2,
                    "harmony_bonus": 5,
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

            # 2) 已完成直录后关闭详情，不再无谓重启 settlement
            acts_close_rb = ctrl.handle_events([{"kind": "view_close", "name": "train_note_detail_view"}])
            self.assertIn("stop:detail_enrich", acts_close_rb)
            self.assertNotIn("resume:settlement", acts_close_rb)

            # 3) 离开结算页进入好友页 -> 彻底阻断详情直录
            ctrl.handle_events([
                {"kind": "view_close", "name": "education_end_reward_view"},
                {"kind": "view_open", "name": "friend_main_view_v2"},
            ])
            self.assertNotIn("start:detail_enrich", ctrl.handle_events([{"kind": "view_open", "name": "train_note_detail_view"}]))

    def test_header_top_clip_guard_and_own_cross_frame_clone_dedupe(self):
        """
        回归验证（545 澪奈误认近江分身根治）：
        1. 顶部滑入白栏被截断的彩卡会被 `_is_card_top_clipped_by_header` 与 `bag_clip_y0=190@1080p` 双重拦截；
        2. 仓库 `card_avatars/` 不含早期带框脏模板，且即使模拟旧热更残留脏文件也会被 SHA-256 守卫跳过；
        3. `own` 桶中同一实体卡跨帧分裂成不同角色（同 rank/score/stat/cap 且从未同帧共现）时按票数+贴纸+置信度择优去重；
        4. 若两张同分同属性不同角色真卡曾在同一帧共现（`co_seen_pairs`），绝不误删；
        5. `merge_visual_note_scan` 兜底：同批已命中 `log_gt` 真卡时，跳过顺序在前的跨角色同指纹 `v_own_*` 分身。
        """
        from unittest import mock
        import note_card_parser as ncp

        # 1. 仓库已清理 4 张早期带框脏图，且 SHA-256 守卫表完整
        for legacy_name in ("1003_近江.png", "1004_和泉.png", "1007_闪堂.png", "1046_希雅.png"):
            self.assertFalse(
                os.path.exists(os.path.join(ncp.CARD_AVATARS_DIR, legacy_name)),
                f"早期带框脏图 {legacy_name} 应已从仓库移除",
            )
        self.assertEqual(len(ncp.LEGACY_DIRTY_CARD_AVATAR_SHA256_PREFIXES), 4)

        # 2. `_is_card_top_clipped_by_header`：完整彩卡返回 False，顶部 22% 被白栏截断返回 True
        full_card = Image.new("RGB", (260, 290), (252, 253, 255))
        _draw_card_border(full_card, 0, 0, 260, 290, 7)
        self.assertFalse(ncp._is_card_top_clipped_by_header(full_card))
        clipped_card = full_card.copy()
        clipped_card.paste(Image.new("RGB", (260, 64), (248, 251, 254)), (0, 0))
        self.assertTrue(ncp._is_card_top_clipped_by_header(clipped_card))

        # 3. `own` 桶跨帧角色抖动去重（1001 澪奈 545 vs 单帧误认分身 1003 近江 545）
        with tempfile.TemporaryDirectory() as tmp:
            pool_file = os.path.join(tmp, "note_pool.json")
            sess = nvs.NoteVisualScanSession(
                min_rank=7,
                boundary_confirm_frames=1,
                mixed_order_confirm_frames=1,
                debounce_ghost_cards=False,
                async_ocr=False,
            )
            f1_res = {
                "valid": True,
                "view_type": "train_note_main_view_v2",
                "bucket": "own",
                "layout_mode": "classic",
                "reached_gold_boundary": False,
                "reached_low_score_cutoff": False,
                "cards": [
                    {
                        "actor_id": 1001, "actor_name": "澪奈", "score": 545, "rank": 7, "border_rank": 7,
                        "stat_bonuses": {"104": 81}, "cap_bonuses": {"106": 148}, "position_sticker": "SF",
                        "confidence": 0.75, "row": 0, "col": 0,
                    },
                    {
                        "actor_id": 1030, "actor_name": "真崎", "score": 650, "rank": 7, "border_rank": 7,
                        "stat_bonuses": {"106": 87}, "cap_bonuses": {"101": 157}, "position_sticker": "PG",
                        "confidence": 0.87, "row": 0, "col": 1,
                    },
                ],
            }
            f2_res = {
                "valid": True,
                "view_type": "train_note_main_view_v2",
                "bucket": "own",
                "layout_mode": "classic",
                "reached_gold_boundary": True,
                "reached_low_score_cutoff": True,
                "cards": [
                    # 模拟滚屏某帧把 545 澪奈误认成了 1003 近江（同分同双属性、无贴纸、低置信度）
                    {
                        "actor_id": 1003, "actor_name": "近江", "score": 545, "rank": 7, "border_rank": 7,
                        "stat_bonuses": {"104": 81}, "cap_bonuses": {"106": 148}, "position_sticker": "",
                        "confidence": 0.62, "row": 0, "col": 0,
                    },
                    {
                        "actor_id": 1030, "actor_name": "真崎", "score": 650, "rank": 7, "border_rank": 7,
                        "stat_bonuses": {"106": 87}, "cap_bonuses": {"101": 157}, "position_sticker": "PG",
                        "confidence": 0.87, "row": 0, "col": 1,
                    },
                    {
                        "actor_id": 1011, "actor_name": "羽田", "score": 420, "rank": 6, "border_rank": 6,
                        "confidence": 0.82, "row": 1, "col": 0,
                    },
                ],
            }
            img1 = Image.new("RGB", (64, 36), (10, 20, 30))
            img2 = Image.new("RGB", (64, 36), (80, 90, 100))
            with mock.patch.object(nvs, "scan_note_frame", side_effect=[f1_res, f2_res]):
                sess.feed_image(img1, view_type="train_note_main_view_v2")
                sess.feed_image(img2, view_type="train_note_main_view_v2")
            own_cards = sess.snapshot_bucket_cards("own")
            aids = sorted(int(c["actor_id"]) for c in own_cards)
            self.assertEqual(aids, [1001, 1030], "单帧误认分身 1003 近江应被跨帧同指纹去重自动淘汰")
            sess.commit_to_pool(pool_file=pool_file)
            p_after = na.load_note_pool(pool_file)
            self.assertEqual(len(p_after["own_notes"]), 2)

            # 4. 同帧共现白名单保护：两张同分同属性不同角色真卡在同一帧一起出现时绝不误删
            sess_co = nvs.NoteVisualScanSession(
                min_rank=7,
                boundary_confirm_frames=1,
                mixed_order_confirm_frames=1,
                debounce_ghost_cards=False,
                async_ocr=False,
            )
            f_co = {
                "valid": True,
                "view_type": "train_note_main_view_v2",
                "bucket": "own",
                "layout_mode": "classic",
                "reached_gold_boundary": True,
                "reached_low_score_cutoff": True,
                "cards": [
                    {
                        "actor_id": 1001, "actor_name": "澪奈", "score": 545, "rank": 7, "border_rank": 7,
                        "stat_bonuses": {"104": 81}, "cap_bonuses": {"106": 148}, "position_sticker": "SF",
                        "confidence": 0.78, "row": 0, "col": 0,
                    },
                    {
                        "actor_id": 1003, "actor_name": "近江", "score": 545, "rank": 7, "border_rank": 7,
                        "stat_bonuses": {"104": 81}, "cap_bonuses": {"106": 148}, "position_sticker": "PG",
                        "confidence": 0.76, "row": 0, "col": 1,
                    },
                ],
            }
            with mock.patch.object(nvs, "scan_note_frame", return_value=f_co):
                sess_co.feed_image(img1, view_type="train_note_main_view_v2")
            self.assertEqual(sorted(int(c["actor_id"]) for c in sess_co.snapshot_bucket_cards("own")), [1001, 1003])

            # 5. `merge_visual_note_scan` 入库兜底：已有 log_gt 真卡 1001 澪奈 545，顺序在前的 1003 近江分身绝不建 v_own_*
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
                bucket="own",
                authoritative_sweep=True,
                continuity_broken=False,
                pool_file=pool_file2,
            )
            p_gt = na.load_note_pool(pool_file2)
            self.assertEqual(list(p_gt["own_notes"].keys()), ["1001655111715509"])

    def test_trans_single_popup_ocr_name_overrides_hist_neighbor_issue20(self):
        """回归 Issue #20：单卡传承结果弹窗右上白字角色名精确命中时必须压过 HSV 直方图近邻（毒岛 vs 野上）。"""
        from unittest import mock
        import note_card_parser as ncp

        chars = {
            1018: {
                "id": 1018,
                "short_name": "毒岛",
                "show_name": "毒岛 黛也",
                "aliases": ["毒岛", "毒岛 黛也", "毒岛黛也", "毒岛·黛也"],
                "released": True,
            },
            1037: {
                "id": 1037,
                "short_name": "野上",
                "show_name": "野上 泷",
                "aliases": ["野上", "野上 泷"],
                "released": True,
            },
            1039: {
                "id": 1039,
                "short_name": "林原",
                "show_name": "林原 树里",
                "aliases": ["林原", "林原 树里"],
                "released": True,
            },
            1043: {
                "id": 1043,
                "short_name": "林",
                "show_name": "林珠铃",
                "aliases": ["林", "林珠铃"],
                "released": False,
            },
        }

        # 1. `_match_actor_by_name_text` 覆盖 show_name / aliases / 单字防误撞
        m_short = ncp._match_actor_by_name_text("毒岛", chars)
        self.assertEqual((m_short["actor_id"], m_short["match_kind"]), (1018, "exact"))
        m_show = ncp._match_actor_by_name_text("毒岛 黛也", chars)
        self.assertEqual((m_show["actor_id"], m_show["match_kind"]), (1018, "exact"))
        m_alias = ncp._match_actor_by_name_text("毒岛·黛也", chars)
        self.assertEqual((m_alias["actor_id"], m_alias["match_kind"]), (1018, "exact"))
        m_linyuan = ncp._match_actor_by_name_text("林原", chars)
        self.assertEqual((m_linyuan["actor_id"], m_linyuan["match_kind"]), (1039, "exact"))
        m_lin = ncp._match_actor_by_name_text("林", chars)
        self.assertEqual((m_lin["actor_id"], m_lin["match_kind"]), (1043, "exact"))

        # 构造最小合规 1920x1080 单卡传承弹窗画布（外围暗遮罩 + 中部 4 条暗横线）
        def _make_trans_popup_canvas():
            im = Image.new("RGB", (1920, 1080), (60, 65, 72))
            draw = ImageDraw.Draw(im)
            # 卡片亮底区
            draw.rectangle((715, 300, 1205, 960), fill=(246, 240, 245))
            # 基础属性 4 条暗水平线（h1=40, gap=12, h2=40）
            for ly in (557, 597, 609, 649):
                draw.line((745, ly, 1175, ly), fill=(35, 38, 45), width=2)
            return im

        class _FakeMatcher:
            def __init__(self, hist_ret):
                self.chars_by_id = chars
                self._hist_ret = hist_ret

            def ensure_loaded(self):
                pass

            def match_color_hist(self, *args, **kwargs):
                return dict(self._hist_ret) if self._hist_ret is not None else None

        class _SeqOcr:
            def __init__(self, name_responses):
                self._name_responses = list(name_responses)
                self.name_calls = 0

            def recognize_text(self, crop):
                cw, ch = crop.size
                # name_crop 约 190x95（重试 2x 后约 380x190），与词条整块区（~420x250+）明显区分
                if cw <= 400 and ch <= 210 and self._name_responses:
                    self.name_calls += 1
                    return self._name_responses.pop(0)
                return {"ok": True, "text": "", "lines": [], "confidence": 0.0}

        canvas = _make_trans_popup_canvas()

        # 2. 复现毒岛 630 分被野上高分近邻 (0.82 >= 0.72) 误抢：OCR 精确命中「毒岛」应压倒直方图
        hist_nogami = {"actor_id": 1037, "actor_name": "野上", "confidence": 0.82, "gap": 0.05, "template_source": "color_hist"}
        ocr_exact = _SeqOcr([{"ok": True, "text": "毒岛", "lines": ["毒岛"], "confidence": 0.99}])
        with mock.patch.object(ncp, "_extract_score_from_crop", return_value=630), \
             mock.patch.object(ncp, "classify_note_border_rank", return_value=7):
            res = ncp._scan_real_note_trans_single_popup(
                canvas,
                avatar_matcher=_FakeMatcher(hist_nogami),
                ocr_engine=ocr_exact,
                read_stats=False,
            )
        self.assertIsNotNone(res)
        self.assertEqual(res["cards"][0]["actor_id"], 1018)
        self.assertEqual(res["cards"][0]["actor_name"], "毒岛")
        self.assertEqual(ocr_exact.name_calls, 1)

        # 3. 首次彩卡亮底未读出 → 触发 2x 放大增强重试并用 lines 兜底读出「毒岛 黛也」
        ocr_retry = _SeqOcr([
            {"ok": True, "text": "", "lines": [], "confidence": 0.0},
            {"ok": True, "text": "", "lines": ["毒岛 黛也"], "confidence": 0.96},
        ])
        with mock.patch.object(ncp, "_extract_score_from_crop", return_value=630), \
             mock.patch.object(ncp, "classify_note_border_rank", return_value=7):
            res_retry = ncp._scan_real_note_trans_single_popup(
                canvas,
                avatar_matcher=_FakeMatcher(hist_nogami),
                ocr_engine=ocr_retry,
                read_stats=False,
            )
        self.assertIsNotNone(res_retry)
        self.assertEqual(res_retry["cards"][0]["actor_id"], 1018)
        self.assertEqual(ocr_retry.name_calls, 2)

        # 4. 极低置信模糊子串 + 压倒性直方图守卫：保留直方图
        hist_overwhelm = {"actor_id": 1037, "actor_name": "野上", "confidence": 0.91, "gap": 0.12, "template_source": "color_hist"}
        ocr_noisy_sub = _SeqOcr([{"ok": True, "text": "噪点毒岛杂字", "lines": ["噪点毒岛杂字"], "confidence": 0.45}])
        with mock.patch.object(ncp, "_extract_score_from_crop", return_value=630), \
             mock.patch.object(ncp, "classify_note_border_rank", return_value=7):
            res_guard = ncp._scan_real_note_trans_single_popup(
                canvas,
                avatar_matcher=_FakeMatcher(hist_overwhelm),
                ocr_engine=ocr_noisy_sub,
                read_stats=False,
            )
        self.assertIsNotNone(res_guard)
        self.assertEqual(res_guard["cards"][0]["actor_id"], 1037)

        # 5. 无 OCR 引擎时照旧回退直方图保持兼容
        with mock.patch.object(ncp, "_extract_score_from_crop", return_value=630), \
             mock.patch.object(ncp, "classify_note_border_rank", return_value=7):
            res_no_ocr = ncp._scan_real_note_trans_single_popup(
                canvas,
                avatar_matcher=_FakeMatcher(hist_nogami),
                ocr_engine=None,
                read_stats=False,
            )
        self.assertIsNotNone(res_no_ocr)
        self.assertEqual(res_no_ocr["cards"][0]["actor_id"], 1037)

        # 6. 同理覆盖笔记详情弹窗 `_scan_real_note_detail_popup`（如 1023 清水被 1037 野上 0.79 抢认，右上「清水」精确拉回）
        chars_with_shimizu = {
            **chars,
            1023: {
                "id": 1023,
                "short_name": "清水",
                "show_name": "清水 万里",
                "aliases": ["清水", "清水 万里"],
                "released": True,
            },
        }
        detail_canvas = Image.new("RGB", (1920, 1080), (60, 65, 72))
        ddraw = ImageDraw.Draw(detail_canvas)
        ddraw.rectangle((678, 142, 1242, 922), fill=(246, 240, 245))
        for ly in (430, 480, 500, 550):
            ddraw.line((730, ly, 1190, ly), fill=(35, 38, 45), width=2)

        class _DetailMatcher(_FakeMatcher):
            def __init__(self, hist_ret):
                super().__init__(hist_ret)
                self.chars_by_id = chars_with_shimizu

        class _DetailOcr:
            def recognize_text(self, crop):
                cw, ch = crop.size
                if cw <= 260 and ch <= 90:
                    return {"ok": True, "text": "清水", "lines": ["清水"], "confidence": 0.999}
                return {"ok": True, "text": "雨森契合 ★", "lines": ["雨森契合 ★"], "confidence": 0.95}

        with mock.patch.object(ncp, "read_score_number", return_value=647), \
             mock.patch.object(ncp, "classify_note_border_rank", return_value=7):
            det_res = ncp._scan_real_note_detail_popup(
                detail_canvas,
                avatar_matcher=_DetailMatcher(hist_nogami),
                ocr_engine=_DetailOcr(),
            )
        self.assertIsNotNone(det_res)
        self.assertEqual(det_res["detail_note"]["actor_id"], 1023)
        self.assertEqual(det_res["detail_note"]["actor_name"], "清水")
        self.assertEqual(det_res["detail_note"]["score"], 647)

    def test_busujima_template_selected_dark_overlay_and_unmatched_reasons(self):
        """
        回归验证（协会漏扫毒岛 642 与已选中暗罩+绿勾吞行根治）：
        1. `data/hoopgirls/card_avatars/1018_毒岛.png` 正常加载进多模板匹配器（>=2 套模板），且能从实机站姿构图精准识别 1018 毒岛（不误认 1019 名雪 / 1037 野上）；
        2. 同一行左卡亮态 + 右卡 0.45× 选中暗罩 + 鲜绿勾选 ✔ 压住 `y1` 顶边时：
           - `detect_real_stat_box_rows` 不再把暗罩内部亮底（lu≈101）当框线吞噬整行；
           - `_detect_stat_box_cols_on_row` 豁免绿勾压线且不吞暗罩外影，左右双卡全检出；
           - `_restore_selected_dark_card` 还原暗罩亮度使彩框 `br=7` 恢复，且不误标为当日已借灰卡 (`borrowed_today=False`)；
        3. `_scan_real_note_card(..., fail_reason_out=...)` 与 `NoteVisualScanSession` 准确累计 `unmatched_reasons`。
        """
        from unittest import mock
        import note_card_parser as ncp

        # 1. 1018_毒岛.png 实机立绘模板就位并加载
        busujima_tpl = os.path.join(ncp.CARD_AVATARS_DIR, "1018_毒岛.png")
        self.assertTrue(os.path.exists(busujima_tpl), "缺少 1018_毒岛.png 实机立绘模板")
        am = ncp.CharacterAvatarMatcher()
        am.ensure_loaded()
        self.assertGreaterEqual(len(am.color_hist_templates.get(1018, [])), 2)

        # 用 1018 实机立绘构图贴进合成卡片左上，验证识别为 1018 毒岛且高置信度领先近邻
        tpl_im = Image.open(busujima_tpl).convert("RGB")
        synth_card = Image.new("RGB", (150, 166), (250, 251, 253))
        _draw_card_border(synth_card, 0, 0, 150, 166, 7)
        synth_card.paste(tpl_im.resize((52, 68)), (13, 12))
        m_bright = am.match_real_card(synth_card, is_gray=False)
        self.assertIsNotNone(m_bright)
        self.assertEqual(m_bright["actor_id"], 1018)
        self.assertGreaterEqual(m_bright["gap"], 0.10)

        # 2. 构造同行左亮卡 + 右 0.45x 选中暗罩 + 鲜绿大勾 ✔ 压在 y1 上
        canvas = Image.new("RGB", (700, 320), (240, 246, 252))
        draw = ImageDraw.Draw(canvas)
        y1, y2, y3, y4 = 120, 143, 147, 170
        # 左卡白卡底 + 4 条深墨蓝框线 (bx=40..176, bw=137)
        draw.rectangle((34, 38, 182, 202), fill=(248, 250, 253))
        _draw_card_border(canvas, 34, 38, 148, 164, 7)
        for yy in (y1, y2, y3, y4):
            draw.line((40, yy, 176, yy), fill=(38, 42, 50), width=2)
        # 右卡先画正常彩卡与 4 线，再叠加 0.45x 半透明暗罩 + 鲜绿大勾 ✔ 压过 y1
        right_card = synth_card.resize((148, 164))
        rc_draw = ImageDraw.Draw(right_card)
        for yy in (y1 - 38, y2 - 38, y3 - 38, y4 - 38):
            rc_draw.line((6, yy, 142, yy), fill=(38, 42, 50), width=2)
        dark_right = right_card.point(lambda v: int(round(v * 0.45)))
        dr_draw = ImageDraw.Draw(dark_right)
        # 在卡片中部画压住 y1 顶边的鲜绿色勾选 ✔
        dr_draw.line((55, y1 - 38 - 10, 68, y1 - 38 + 4), fill=(52, 212, 78), width=6)
        dr_draw.line((68, y1 - 38 + 4, 92, y1 - 38 - 22), fill=(52, 212, 78), width=6)
        canvas.paste(dark_right, (360, 38))

        rows = ncp.detect_real_stat_box_rows(
            canvas, 0, 700, 20, 260, min_box_h=38, max_box_h=64, min_run_px=68.0
        )
        self.assertEqual(len(rows), 1, f"选中暗罩卡不应吞噬整行 4 线检测，rows={rows}")
        ry1, ry2, ry3, ry4 = rows[0]
        cols = ncp._detect_stat_box_cols_on_row(canvas, ry1, ry4, 0, 700, expected_w=136.0)
        self.assertEqual(len(cols), 2, f"鲜绿勾不应劈断右卡 stat_box 列检测，cols={cols}")

        # 暗罩卡提亮还原验证：不被误判为灰卡、恢复彩框 br=7 且精准认出 1018 毒岛
        self.assertFalse(ncp.detect_card_borrowed_gray(dark_right))
        eval_card, gain = ncp._restore_selected_dark_card(dark_right, is_gray=False)
        self.assertGreater(gain, 1.5)
        self.assertEqual(ncp.classify_note_border_rank(eval_card), 7)
        m_dark = am.match_real_card(eval_card, is_gray=False)
        self.assertIsNotNone(m_dark)
        self.assertEqual(m_dark["actor_id"], 1018)

        # 3. _scan_real_note_card 失败归因 + NoteVisualScanSession unmatched_reasons 透传
        fail_out: list[str] = []
        blank_img = Image.new("RGB", (400, 300), (245, 245, 245))
        res_fail = ncp._scan_real_note_card(blank_img, 40, 136, 120, 170, am, fail_reason_out=fail_out)
        self.assertIsNone(res_fail)
        self.assertEqual(fail_out, ["score_none"])

        sess = nvs.NoteVisualScanSession(async_ocr=False, min_rank=7)
        fake_frame = {
            "valid": True,
            "view_type": "formation_train_note_select_view",
            "tab": "guild",
            "bucket": "guild",
            "cards": [
                {"actor_id": 1018, "actor_name": "毒岛", "score": 642, "rank": 7, "border_rank": 7, "friend": "羽络", "row": 0, "col": 0},
            ],
            "unmatched_slots": 2,
            "unmatched_reasons": {"avatar_none": 1, "score_none": 1},
            "layout_mode": "synthetic",
        }
        with mock.patch("note_scan_session.scan_note_frame", return_value=fake_frame):
            sess.feed_image(blank_img, force=True)
        g_light = sess.get_three_lights_status()["guild"]
        self.assertEqual(g_light["unmatched_slots"], 2)
        self.assertEqual(g_light["unmatched_reasons"], {"avatar_none": 1, "score_none": 1})

    def test_snow_note_border_blue_sticker_and_detail_parsing(self) -> None:
        """雪原新版笔记适配：白内衬雪花 7 阶彩框抗降阶 + 蓝色『雪原』图标 1~3★ 视觉/OCR双轨 + 详情不误归技能。"""
        import note_card_parser as ncp
        from PIL import Image, ImageDraw

        # 1) 雪原白内衬 + 7 阶虹彩外框（高饱和仅占 ~32%、白内衬占 ~55%），应稳判 7 阶彩
        snow_rb = Image.new("RGB", (160, 180), (248, 250, 252))
        dr = ImageDraw.Draw(snow_rb)
        # 仅画外圈 3px 虹彩（保留内侧 4px 纯白雪框进入采样带）
        dr.rectangle([0, 0, 159, 2], fill=(235, 70, 65))      # 红
        dr.rectangle([0, 177, 159, 179], fill=(242, 185, 45)) # 金
        dr.rectangle([0, 3, 2, 176], fill=(55, 165, 235))     # 青蓝
        dr.rectangle([157, 3, 159, 176], fill=(175, 95, 230)) # 紫
        self.assertEqual(ncp.classify_note_border_rank(snow_rb), 7)

        # 2) 雪原白内衬 + 单色红框（仅红+少量金，绝不误判为 7 阶彩）
        snow_red = Image.new("RGB", (160, 180), (248, 250, 252))
        dr_r = ImageDraw.Draw(snow_red)
        dr_r.rectangle([0, 0, 159, 3], fill=(235, 72, 55))
        dr_r.rectangle([0, 176, 159, 179], fill=(235, 150, 50))
        dr_r.rectangle([0, 4, 3, 175], fill=(235, 72, 55))
        dr_r.rectangle([156, 4, 159, 175], fill=(235, 72, 55))
        self.assertEqual(ncp.classify_note_border_rank(snow_red), 6)

        # 3) 老白银卡（四边纯白）仍判 1 阶
        silver = Image.new("RGB", (160, 180), (242, 245, 248))
        self.assertEqual(ncp.classify_note_border_rank(silver), 1)

        # 4) 小卡下槽：2★ 白底 + 左半冰蓝雪原小屋图标（纯 Pillow / OCR 返回空串也能稳准检出）
        pill_2 = Image.new("RGB", (84, 22), (242, 244, 247))
        dp2 = ImageDraw.Draw(pill_2)
        dp2.rectangle([6, 4, 34, 18], fill=(38, 121, 189))    # 蓝色雪原图标
        dp2.rectangle([46, 4, 58, 17], fill=(247, 173, 0))    # 黄星 1
        dp2.rectangle([61, 4, 73, 17], fill=(247, 173, 0))    # 黄星 2

        class _EmptyOcr:
            def recognize_text(self, *_a, **_kw):
                return {"ok": False, "text": "", "lines": []}

        sc_no_ocr = ncp.read_real_card_scenario_sticker(pill_2, rank=6, ocr_engine=None)
        sc_empty_ocr = ncp.read_real_card_scenario_sticker(pill_2, rank=6, ocr_engine=_EmptyOcr())
        self.assertIsNotNone(sc_no_ocr)
        self.assertEqual(sc_no_ocr["name"], "雪原的历练")
        self.assertEqual(sc_no_ocr["star"], 2)
        self.assertEqual(sc_no_ocr["type"], 104)
        self.assertEqual(sc_empty_ocr, sc_no_ocr)

        # 5) 3★ 金箔底 + 蓝色雪原图标 + 橙红三星
        pill_3 = Image.new("RGB", (84, 22), (245, 212, 84))
        dp3 = ImageDraw.Draw(pill_3)
        dp3.rectangle([6, 4, 32, 18], fill=(38, 121, 189))
        dp3.rectangle([42, 4, 78, 17], fill=(238, 92, 32))
        sc_3 = ncp.read_real_card_scenario_sticker(pill_3, rank=7, ocr_engine=_EmptyOcr())
        self.assertIsNotNone(sc_3)
        self.assertEqual(sc_3["name"], "雪原的历练")
        self.assertEqual(sc_3["star"], 3)

        # 6) 负对照：橙字位置贴纸（无蓝色雪原图标 + 空 OCR）不得误认雪原
        pill_pos = Image.new("RGB", (84, 22), (242, 244, 247))
        dpp = ImageDraw.Draw(pill_pos)
        dpp.rectangle([8, 4, 34, 18], fill=(240, 104, 60))
        dpp.rectangle([46, 4, 73, 17], fill=(247, 173, 0))
        self.assertIsNone(ncp.read_real_card_scenario_sticker(pill_pos, rank=6, ocr_engine=_EmptyOcr()))

        # 7) 详情弹窗文本解析：『雪原的历练』归入 special_entries，绝不污染 skill_entries
        parsed = ncp.parse_detail_entry_lines(
            ["运控 +66", "防守上限 +149", "大前适性 ★★", "掌落无声 ★", "雪原的历练 ★★", "钢铁壁垒 ★★"],
            {},
        )
        sp_names = {x["name"]: x["star"] for x in parsed["special_entries"]}
        sk_names = {x["name"]: x["star"] for x in parsed["skill_entries"]}
        self.assertEqual(sp_names.get("雪原的历练"), 2)
        self.assertNotIn("雪原的历练", sk_names)
        self.assertEqual(sk_names.get("掌落无声"), 1)


if __name__ == "__main__":
    unittest.main()
