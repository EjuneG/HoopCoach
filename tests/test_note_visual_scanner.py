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

            # Day 1 第一次 friend 桶完整核销：
            # - 换卡好友 换成 1030(630分) -> 立即更新
            # - 灰卡好友 以当日已借灰卡出现 -> 保留并清零 missed_sweep_days
            # - 失踪好友 / 双栖大佬 未见 -> 仅记 Day 1 (grace_marked)，绝不单次误删！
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
            self.assertEqual(r_day1_a["soft_archived"], [])
            self.assertIn("b_friend_only", r_day1_a["grace_marked"])
            self.assertIn("b_dual", r_day1_a["grace_marked"])

            p1 = na.load_note_pool(pool_file)
            self.assertNotIn("b_swap", p1["borrowed_notes"])
            self.assertTrue(any(n["friend"] == "换卡好友" and n["actor_id"] == 1030 for n in p1["borrowed_notes"].values()))
            self.assertEqual(p1["borrowed_notes"]["b_gray"]["missed_sweep_days"], [])
            self.assertTrue(p1["borrowed_notes"]["b_gray"]["borrowed_today"])
            self.assertEqual(p1["borrowed_notes"]["b_friend_only"]["missed_sweep_days"], ["2026-11-29"])
            self.assertIn("b_guild_only", p1["borrowed_notes"])
            self.assertEqual(p1["borrowed_notes"]["b_guild_only"].get("missed_sweep_days", []), [])

            # Day 1 同一天第二次完整核销：仍只有 1 个日期，绝不误删！
            r_day1_b = na.merge_visual_note_scan(
                [
                    {"actor_id": 1030, "score": 630, "friend": "换卡好友", "borrow_sources": ["friend"]},
                    {"actor_id": 1021, "score": 605, "friend": "灰卡好友", "borrow_sources": ["friend"], "borrowed_today": True},
                ],
                bucket="friend",
                authoritative_sweep=True,
                sweep_date="2026-11-29",
                pool_file=pool_file,
            )
            self.assertEqual(r_day1_b["soft_archived"], [])

            # Day 2 (跨日 2026-11-30) 完整核销仍未见：
            # - 失踪好友（仅 friend 桶）累计 2 跨日未见 -> 软归档入 soft_archived_borrowed
            # - 双栖大佬 剥离 "friend"，仍保留 ["guild"] 留在 borrowed_notes 中！
            # - 协会纯佬 纹丝不动！
            r_day2 = na.merge_visual_note_scan(
                [
                    {"actor_id": 1030, "score": 630, "friend": "换卡好友", "borrow_sources": ["friend"]},
                    {"actor_id": 1021, "score": 605, "friend": "灰卡好友", "borrow_sources": ["friend"]},
                ],
                bucket="friend",
                authoritative_sweep=True,
                sweep_date="2026-11-30",
                pool_file=pool_file,
            )
            self.assertIn("b_friend_only", r_day2["soft_archived"])
            p2 = na.load_note_pool(pool_file)
            self.assertNotIn("b_friend_only", p2["borrowed_notes"])
            self.assertIn("b_friend_only", p2["soft_archived_borrowed"])
            self.assertIn("b_dual", p2["borrowed_notes"])
            self.assertEqual(p2["borrowed_notes"]["b_dual"]["borrow_sources"], ["guild"])
            self.assertIn("b_guild_only", p2["borrowed_notes"])

            summary = na.get_note_pool_bucket_summary(p2)
            self.assertEqual(summary["friend_count"], 2)
            self.assertEqual(summary["guild_count"], 2)
            self.assertEqual(summary["soft_archived_count"], 1)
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
            # 被分解的旧 6阶红卡 800001 被核销；历史 5阶金卡 800002 (希雅331) 严格豁免保留！
            self.assertIn("800001", res["buckets"]["own"]["removed"])
            self.assertNotIn("800002", res["buckets"]["own"]["removed"])
            p_after = na.load_note_pool(pool_file)
            self.assertIn("800002", p_after["own_notes"])
            self.assertNotIn("800001", p_after["own_notes"])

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


if __name__ == "__main__":
    unittest.main()
