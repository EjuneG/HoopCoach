#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
公开视觉扫描单测共享合成夹具与轻量替身（零私有依赖、零本机路径）。
供 `test_note_visual_scanner.py`、`test_note_card_parser.py`、`test_note_scan_session.py`、
`test_note_auto_capture.py` 与 `test_equip_visual_scanner.py` 复用。
"""

from __future__ import annotations

import glob
import os
import sys
from typing import Any

from PIL import Image, ImageDraw

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(ROOT_DIR, "src")
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

import equip_visual_scanner as evs  # noqa: E402
import note_visual_scanner as nvs  # noqa: E402


def find_head_path(actor_id: int) -> str:
    matches = glob.glob(os.path.join(nvs.HEADS_DIR, f"portrait_head_{actor_id}_*.png"))
    assert matches, f"缺少官方角色头像 {actor_id}"
    return matches[0]


def draw_baked_digits(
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


def draw_pos_sticker(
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


def draw_card_border(img: Image.Image, x0: int, y0: int, cw: int, ch: int, rank: int) -> None:
    dr = ImageDraw.Draw(img)
    if rank == 7:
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


def draw_compact_card(img: Image.Image, x0: int, y0: int, cw: int, ch: int, card: dict) -> None:
    card_img = Image.new("RGB", (cw, ch), (246, 248, 252))
    cdr = ImageDraw.Draw(card_img)
    rank = int(card.get("rank") or nvs.calibrate_rank_from_score(int(card["score"])))
    draw_card_border(card_img, 0, 0, cw, ch, rank)

    av_x0, av_y0, av_x1, av_y1 = int(cw * 0.06), int(ch * 0.08), int(cw * 0.56), int(ch * 0.64)
    with Image.open(find_head_path(int(card["actor_id"]))) as hd:
        hd_r = hd.convert("RGBA").resize((av_x1 - av_x0, av_y1 - av_y0), Image.Resampling.BILINEAR)
        card_img.paste(hd_r, (av_x0, av_y0), hd_r)

    sc_str = str(int(card["score"]))
    dw = max(10, min(22, int((cw * 0.36) / max(3, len(sc_str))) - 3))
    dh = max(16, int(ch * 0.20))
    draw_baked_digits(card_img, sc_str, int(cw * 0.57), int(ch * 0.14), dw=dw, dh=dh, gap=3)

    pos_code = str(card.get("position_sticker") or "")
    if pos_code in ("PG", "SG", "SF", "PF", "C"):
        draw_pos_sticker(card_img, pos_code, int(cw * 0.58), int(ch * 0.46), int(cw * 0.35), int(ch * 0.18))

    all_badges = [(sid, False) for sid in (card.get("stat_ids") or [])] + [
        (cid, True) for cid in (card.get("cap_ids") or [])
    ]
    bx = int(cw * 0.10)
    by0, by1 = int(ch * 0.72), int(ch * 0.90)
    bw_each = max(16, int(cw * 0.22))
    for sid, is_cap in all_badges[:3]:
        col = nvs.STAT_COLOR_PROTOTYPES[int(sid)]
        cdr.rectangle((bx, by0, bx + bw_each, by1), fill=col)
        if is_cap:
            bar_h = max(3, (by1 - by0) // 5)
            cdr.rectangle((bx, by0, bx + bw_each, by0 + bar_h), fill=(252, 206, 42))
            cdr.rectangle((bx, by1 - bar_h, bx + bw_each, by1), fill=(252, 206, 42))
        bx += bw_each + max(8, int(cw * 0.06))

    if card.get("borrowed_today"):
        gray = card_img.convert("L")
        card_img = Image.merge("RGB", (
            gray.point(lambda v: int(v * 0.58)),
            gray.point(lambda v: int(v * 0.58)),
            gray.point(lambda v: int(v * 0.60)),
        ))

    img.paste(card_img, (x0, y0))


def build_synthetic_bag_frame(cards: list[dict], *, size: tuple[int, int] = (1920, 1080)) -> Image.Image:
    """合成 train_note_main_view_v2（6 列笔记背包网格）画面。"""
    img = Image.new("RGB", (1920, 1080), (26, 36, 56))
    cw = int(round(nvs.BAG_CARD_W_RX * 1920))
    ch = int(round(nvs.BAG_CARD_H_RY * 1080))
    for idx, card in enumerate(cards[:12]):
        r, c = idx // 6, idx % 6
        x0 = int(round(nvs.BAG_COL_RX[c] * 1920))
        y0 = int(round(nvs.BAG_DEFAULT_ROW_RYS[r] * 1080))
        draw_compact_card(img, x0, y0, cw, ch, card)
    if size != (1920, 1080):
        img = img.resize(size, Image.Resampling.BILINEAR)
    return img


def draw_borrow_row(img: Image.Image, x0: int, y0: int, rw: int, rh: int, card: dict) -> None:
    row_img = Image.new("RGB", (rw, rh), (244, 247, 252))
    rdr = ImageDraw.Draw(row_img)
    rank = int(card.get("rank") or nvs.calibrate_rank_from_score(int(card["score"])))
    draw_card_border(row_img, 0, 0, rw, rh, rank)

    av_x0, av_y0, av_x1, av_y1 = int(rw * 0.03), int(rh * 0.10), int(rw * 0.25), int(rh * 0.90)
    with Image.open(find_head_path(int(card["actor_id"]))) as hd:
        hd_r = hd.convert("RGBA").resize((av_x1 - av_x0, av_y1 - av_y0), Image.Resampling.BILINEAR)
        row_img.paste(hd_r, (av_x0, av_y0), hd_r)

    nx0, ny0, nx1, ny1 = int(rw * 0.26), int(rh * 0.06), int(rw * 0.70), int(rh * 0.36)
    rdr.rectangle((nx0, ny0, nx1, ny1), fill=(235, 240, 248))
    seed = abs(hash(str(card.get("friend") or card["actor_id"])))
    for i in range(6):
        if (seed >> i) & 1:
            bx = nx0 + 10 + i * 32
            rdr.rectangle((bx, ny0 + 8, bx + 18, ny1 - 8), fill=(30, 42, 65))

    draw_baked_digits(row_img, str(int(card["score"])), int(rw * 0.73), int(rh * 0.12), dw=22, dh=34, gap=4)

    pos_code = str(card.get("position_sticker") or "")
    if pos_code in ("PG", "SG", "SF", "PF", "C"):
        draw_pos_sticker(row_img, pos_code, int(rw * 0.74), int(rh * 0.54), int(rw * 0.20), int(rh * 0.30))

    if card.get("borrowed_today"):
        gray = row_img.convert("L")
        row_img = Image.merge("RGB", (
            gray.point(lambda v: int(v * 0.55)),
            gray.point(lambda v: int(v * 0.55)),
            gray.point(lambda v: int(v * 0.57)),
        ))

    img.paste(row_img, (x0, y0))


def build_synthetic_formation_frame(
    tab: str,
    cards: list[dict],
    *,
    left_slot_decoy: dict | None = None,
) -> Image.Image:
    """合成 formation_train_note_select_view（含三枚胶囊亮蓝激活态与可选左侧已选诱饵卡）。"""
    img = Image.new("RGB", (1920, 1080), (24, 34, 52))
    dr = ImageDraw.Draw(img)

    for tname, rx, ry in nvs.FORMATION_TAB_PILLS:
        cx, cy = int(round(rx * 1920)), int(round(ry * 1080))
        col = (42, 138, 248) if tname == tab else (218, 224, 234)
        dr.rectangle((cx - 42, cy - 20, cx + 92, cy + 20), fill=col)

    if left_slot_decoy is not None:
        draw_compact_card(img, 180, 260, 260, 240, left_slot_decoy)

    if tab == "own":
        cw = int(round(nvs.FORMATION_OWN_CARD_W_RX * 1920))
        ch = int(round(nvs.FORMATION_OWN_CARD_H_RY * 1080))
        for idx, card in enumerate(cards[:6]):
            r, c = idx // 2, idx % 2
            x0 = int(round(nvs.FORMATION_OWN_COL_RX[c] * 1920))
            y0 = int(round(nvs.FORMATION_OWN_DEFAULT_ROW_RYS[r] * 1080))
            draw_compact_card(img, x0, y0, cw, ch, card)
    else:
        x0 = int(round(nvs.FORMATION_BORROW_X0_RX * 1920))
        rw = int(round(nvs.FORMATION_BORROW_W_RX * 1920))
        rh = int(round(nvs.FORMATION_BORROW_H_RY * 1080))
        for idx, card in enumerate(cards[:4]):
            y0 = int(round(nvs.FORMATION_BORROW_DEFAULT_ROW_RYS[idx] * 1080))
            draw_borrow_row(img, x0, y0, rw, rh, card)

    return img


def build_synthetic_detail_frame(actor_id: int, score: int) -> Image.Image:
    """合成 train_note_detail_view（笔记详情弹窗）画面。"""
    img = Image.new("RGB", (1920, 1080), (20, 26, 40))
    dr = ImageDraw.Draw(img)
    dr.rectangle((320, 150, 1650, 920), fill=(248, 250, 255))
    ax0, ay0, ax1, ay1 = [int(round(v * d)) for v, d in zip(nvs.DETAIL_AVATAR_BOX_R, (1920, 1080, 1920, 1080))]
    with Image.open(find_head_path(actor_id)) as hd:
        hd_r = hd.convert("RGBA").resize((ax1 - ax0, ay1 - ay0), Image.Resampling.BILINEAR)
        img.paste(hd_r, (ax0, ay0), hd_r)
    sx0 = int(round(nvs.DETAIL_SCORE_BOX_R[0] * 1920)) + 16
    sy0 = int(round(nvs.DETAIL_SCORE_BOX_R[1] * 1080)) + 20
    draw_baked_digits(img, str(score), sx0, sy0, dw=28, dh=42, gap=6)
    return img


def build_synthetic_friend_list_frame(entries: list[dict]) -> Image.Image:
    """合成 friend_main_view_v2（好友列表，含左侧干扰好友头像 + 昵称条 + 右侧挂卡）。"""
    img = Image.new("RGB", (1920, 1080), (28, 38, 58))
    rx0 = int(round(nvs.FRIEND_ROW_X0_RX * 1920))
    rw = int(round(nvs.FRIEND_ROW_W_RX * 1920))
    rh = int(round(nvs.FRIEND_ROW_H_RY * 1080))

    for idx, ent in enumerate(entries[:4]):
        y0 = int(round(nvs.FRIEND_DEFAULT_ROW_RYS[idx] * 1080))
        row_img = Image.new("RGB", (rw, rh), (242, 246, 252))
        rdr = ImageDraw.Draw(row_img)

        decoy_id = int(ent.get("decoy_personal_avatar_id") or 1001)
        with Image.open(find_head_path(decoy_id)) as dhd:
            dhd_r = dhd.convert("RGBA").resize((int(rw * 0.09), int(rh * 0.72)), Image.Resampling.BILINEAR)
            row_img.paste(dhd_r, (int(rw * 0.015), int(rh * 0.14)), dhd_r)

        nx0, ny0, nx1, ny1 = int(rw * 0.13), int(rh * 0.14), int(rw * 0.44), int(rh * 0.52)
        rdr.rectangle((nx0, ny0, nx1, ny1), fill=(232, 238, 246))
        seed = abs(hash(str(ent.get("friend") or idx)))
        for b in range(7):
            if (seed >> b) & 1:
                rdr.rectangle((nx0 + 12 + b * 40, ny0 + 10, nx0 + 34 + b * 40, ny1 - 10), fill=(36, 48, 72))

        cx0, cy0 = int(rw * 0.62), int(rh * 0.06)
        cw, ch = int(rw * 0.36), int(rh * 0.88)
        card_img = Image.new("RGB", (cw, ch), (250, 250, 255))
        draw_card_border(card_img, 0, 0, cw, ch, int(ent.get("rank") or 7))
        with Image.open(find_head_path(int(ent["actor_id"]))) as hd:
            hd_r = hd.convert("RGBA").resize((int(cw * 0.40), int(ch * 0.82)), Image.Resampling.BILINEAR)
            card_img.paste(hd_r, (int(cw * 0.04), int(ch * 0.08)), hd_r)
        draw_baked_digits(card_img, str(int(ent["score"])), int(cw * 0.50), int(ch * 0.14), dw=22, dh=34, gap=4)
        row_img.paste(card_img, (cx0, cy0))
        img.paste(row_img, (rx0, y0))

    return img


def draw_real_4line_card(img: Image.Image, bx0: int, bw: int, y1: int, hbox: int, card: dict) -> None:
    """绘制实机 4 线卡片布局（共用供宽屏编队页与背包底边触底测试复用）。"""
    cw = int(round(1.070 * bw))
    ch = int(round(1.186 * bw))
    lx = int(round(bx0 - 0.032 * bw))
    ty = int(round(y1 - 0.587 * bw))
    card_img = Image.new("RGB", (cw, ch), (252, 253, 255))
    dr = ImageDraw.Draw(card_img)
    rank = int(card["rank"])
    draw_card_border(card_img, 0, 0, cw, ch, rank)
    av_x0, av_y0, av_x1, av_y1 = int(cw * 0.09), int(ch * 0.08), int(cw * 0.40), int(ch * 0.48)
    with Image.open(find_head_path(int(card["actor_id"]))) as hd:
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
    draw_baked_digits(
        card_img,
        str(int(card["score"])),
        bx0_rel + int(bw * 0.56),
        y4_rel + max(4, int(hbox * 0.14)),
        dw=max(8, int(round(bw * 0.062))),
        dh=max(14, int(round(hbox * 0.28))),
        gap=3,
        color=(96, 124, 158),
    )
    img.paste(card_img, (lx, ty))


def build_real_formation_frame(w: int, h: int, tab: str, cards: list[dict], decoy: dict) -> Image.Image:
    """合成实机 4 线编队选卡页（支持 2560x1372 宽屏与 1920x1080 标准屏）。"""
    img = Image.new("RGB", (w, h), (156, 224, 248))
    dr = ImageDraw.Draw(img)
    sx, sy, extra = nvs._note_ui_scale(w, h)
    px0 = int(round(1210.0 * sx + extra))
    dr.rectangle((px0, int(round(36 * sy)), int(round(1905 * sx + extra)), int(round(810 * sy))), fill=(235, 244, 250))
    for tname, x1920, y1080 in nvs.FORMATION_TAB_PILLS_1080_RIGHT:
        cx, cy = int(round(x1920 * sx + extra)), int(round(y1080 * sy))
        col = (13, 144, 230) if tname == tab else (196, 206, 214)
        dr.rectangle((cx - int(96 * sx), cy - int(26 * sy), cx + int(96 * sx), cy + int(26 * sy)), fill=col)
    draw_real_4line_card(img, int(round(200 * sx)), int(round(190 * sx)), int(round(460 * sy)), int(round(67 * sy)), decoy)
    if tab == "own":
        bw, hbox = int(round(nvs.REAL_FORM_OWN_BOX_W_1080 * sx)), int(round(64.5 * sy))
        for idx, c in enumerate(cards[:6]):
            r, col = idx // 3, idx % 3
            draw_real_4line_card(
                img,
                int(round((1259.6 + col * 210.9) * sx + extra)),
                bw,
                int(round((332.0 + r * 230.6) * sy)),
                hbox,
                c,
            )
    elif tab in ("friend", "guild") and cards:
        bw, hbox = int(round(nvs.REAL_FORM_BORROW_BOX_W_1080 * sx)), int(round(50.4 * sy))
        for idx, c in enumerate(cards[:4]):
            r, col = idx // 2, idx % 2
            draw_real_4line_card(
                img,
                int(round((1256.4 + col * 326.7) * sx + extra)),
                bw,
                int(round((310.0 + r * 211.0) * sy)),
                hbox,
                c,
            )
    return img


def make_sticker_pill(
    bg_rgb: tuple[int, int, int],
    star_rgb: tuple[int, int, int] | None = None,
    *,
    star_box: tuple[int, int, int, int] | list[tuple[int, int, int, int]] | None = None,
    icon_rgb: tuple[int, int, int] | None = None,
    icon_box: tuple[int, int, int, int] = (6, 4, 34, 18),
    size: tuple[int, int] = (100, 28),
) -> Image.Image:
    """合成位置/剧本贴纸小图（供 1~3★ 黄星/橙红星与雪原蓝标夹具复用）。"""
    im = Image.new("RGB", size, bg_rgb)
    dr = ImageDraw.Draw(im)
    if icon_rgb is not None:
        dr.rectangle(icon_box, fill=icon_rgb)
    if star_rgb is not None and star_box is not None:
        boxes = [star_box] if isinstance(star_box, tuple) else star_box
        for box in boxes:
            dr.rectangle(box, fill=star_rgb)
    return im


def make_stat_crop_pair(row1_w: int = 32, row2_w: int = 46, size: tuple[int, int] = (160, 28)) -> tuple[Image.Image, Image.Image]:
    r1 = Image.new("RGB", size, (252, 252, 252))
    ImageDraw.Draw(r1).rectangle((10, 8, 10 + row1_w, 20), fill=(35, 45, 60))
    r2 = Image.new("RGB", size, (252, 252, 252))
    ImageDraw.Draw(r2).rectangle((10, 8, 10 + row2_w, 20), fill=(35, 45, 60))
    return r1, r2


def make_popup_canvas(
    *,
    card_rect: tuple[int, int, int, int],
    line_ys: tuple[int, ...],
    line_xs: tuple[int, int],
    size: tuple[int, int] = (1920, 1080),
    bg: tuple[int, int, int] = (60, 65, 72),
    card_fill: tuple[int, int, int] = (246, 240, 245),
) -> Image.Image:
    """合成最小合规弹窗画布（暗遮罩 + 亮卡片底 + 4 条水平属性框线）。"""
    im = Image.new("RGB", size, bg)
    dr = ImageDraw.Draw(im)
    dr.rectangle(card_rect, fill=card_fill)
    for ly in line_ys:
        dr.line((line_xs[0], ly, line_xs[1], ly), fill=(35, 38, 45), width=2)
    return im


class FakeAvatarMatcher:
    """可控直方图返回的最小头像匹配器替身。"""

    def __init__(self, chars_by_id: dict[int, dict], hist_ret: dict[str, Any] | None) -> None:
        self.chars_by_id = chars_by_id
        self._hist_ret = hist_ret

    def ensure_loaded(self) -> None:
        pass

    def match_color_hist(self, *args: Any, **kwargs: Any) -> dict[str, Any] | None:
        return dict(self._hist_ret) if self._hist_ret is not None else None


class FakeSeqOcr:
    """按裁剪框尺寸分流返回预设 OCR 响应的轻量替身。"""

    def __init__(
        self,
        name_responses: list[dict[str, Any]],
        *,
        max_name_size: tuple[int, int] = (400, 210),
        default_response: dict[str, Any] | None = None,
    ) -> None:
        self._name_responses = list(name_responses)
        self._max_w, self._max_h = max_name_size
        self._default_response = default_response or {"ok": True, "text": "", "lines": [], "confidence": 0.0}
        self.name_calls = 0

    def recognize_text(self, crop: Image.Image) -> dict[str, Any]:
        cw, ch = crop.size
        if cw <= self._max_w and ch <= self._max_h and self._name_responses:
            self.name_calls += 1
            return self._name_responses.pop(0)
        return dict(self._default_response)


def make_solid_img(seed: int = 0, size: tuple[int, int] = (64, 36)) -> Image.Image:
    return Image.new("RGB", size, ((10 + seed * 37) % 250, (20 + seed * 23) % 250, (30 + seed * 17) % 250))


def make_mock_frame(
    cards: list[dict],
    *,
    view_type: str = "train_note_main_view_v2",
    bucket: str = "own",
    reached_gold_boundary: bool = False,
    reached_low_score_cutoff: bool = False,
    full_screen_capacity: int | None = None,
    layout_mode: str | None = None,
    clipped_slots: int = 0,
    tab: str | None = None,
    unmatched_slots: int | None = None,
    unmatched_reasons: dict[str, int] | None = None,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "valid": True,
        "view_type": view_type,
        "bucket": bucket,
        "cards": cards,
        "reached_gold_boundary": reached_gold_boundary,
        "reached_low_score_cutoff": reached_low_score_cutoff,
    }
    if full_screen_capacity is not None:
        out["full_screen_capacity"] = full_screen_capacity
    if layout_mode is not None:
        out["layout_mode"] = layout_mode
    if clipped_slots:
        out["clipped_slots"] = clipped_slots
    if tab is not None:
        out["tab"] = tab
    if unmatched_slots is not None:
        out["unmatched_slots"] = unmatched_slots
    if unmatched_reasons is not None:
        out["unmatched_reasons"] = unmatched_reasons
    return out
