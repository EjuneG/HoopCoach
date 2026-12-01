#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
visual_primitives.py — 视觉扫描公用底层基元（L2 纯公开工具层）

职责：
1. `img_pixels()`：兼容 Pillow 12~14+ 的扁平像素读取，消灭跨模块私有导入；
2. `match_height_ui_scale()`：Unity Match-Height 宽屏等比缩放与右锚定偏移；
3. `compute_frame_signature()` / `compute_raw_thumb_signature()` / `raw_thumbs_similar()` / `frames_similar()`：
   统一多帧跟拍去重与原始缩略签名短路；
4. `DIGIT_BITMAPS_12X16` / `REAL_DIGIT_VARIANTS_12X16` / `match_digit_12x16()` / `segment_and_read_digits_12x16()`：
   统一 12×16 点阵数字模板与极性二值化切分识别；
5. `group_active_columns()` / `count_gold_column_blobs()`：亮金星与突破点列投影统计工具。

严格零反向业务依赖，仅使用 `rt1` 壳确定内置的标准库与 Pillow。
"""

from __future__ import annotations

import math
from typing import Callable, Optional

try:
    from PIL import Image
except Exception:  # pragma: no cover
    Image = None  # type: ignore


def img_pixels(img):
    """兼容 Pillow 12~14+ 的扁平像素读取，避免 getdata() 废弃警告。"""
    fn = getattr(img, "get_flattened_data", None)
    if callable(fn):
        return list(fn())
    return list(img.getdata())


def match_height_ui_scale(w: int, h: int) -> tuple[float, float, float]:
    """
    计算 Unity Match-Height 缩放比例与宽屏右锚定水平偏移：
    - 标准 16:9（w ≈ h*16/9）下：sx == sy == h/1080，extra == 0；
    - 无黑边宽屏（w > h*16/9，如 2560×1372 / 3440×1440）下：
      sx == sy == h/1080，extra == w - h*16/9。
    """
    sy = h / 1080.0
    w_ref = h * (16.0 / 9.0)
    if w > w_ref * 1.015:
        return sy, sy, float(w - w_ref)
    return w / 1920.0, sy, 0.0


def compute_frame_signature(img, size: tuple[int, int] = (24, 14)) -> bytes:
    """生成轻量灰度签名（默认 24×14），用于检测画面是否静止。"""
    return bytes(img_pixels(img.convert("L").resize(size)))


def compute_raw_thumb_signature(img, size: tuple[int, int] = (48, 27)) -> Optional[tuple[int, int, bytes]]:
    """对原始未归一化帧做超低成本最近邻灰度采样签名，静止重复帧可直接短路跳过 normalize_game_frame()。"""
    if img is None or not hasattr(img, "size") or not hasattr(img, "resize"):
        return None
    try:
        w, h = int(img.size[0]), int(img.size[1])
        if w <= 0 or h <= 0:
            return None
        nearest = getattr(getattr(Image, "Resampling", Image), "NEAREST", 0) if Image is not None else 0
        thumb = img.resize(size, resample=nearest).convert("L")
        return (w, h, bytes(img_pixels(thumb)))
    except Exception:
        return None


def raw_thumbs_similar(
    sig_a: Optional[tuple[int, int, bytes]],
    sig_b: Optional[tuple[int, int, bytes]],
    threshold: float = 0.8,
    max_cell_diff: int = 5,
) -> bool:
    """判断两帧原始缩略签名是否基本静止。"""
    if sig_a is None or sig_b is None:
        return False
    if sig_a[0] != sig_b[0] or sig_a[1] != sig_b[1]:
        return False
    ba, bb = sig_a[2], sig_b[2]
    if len(ba) != len(bb) or not ba:
        return False
    if ba == bb:
        return True
    total = 0
    for a, b in zip(ba, bb):
        d = abs(a - b)
        if d >= max_cell_diff:
            return False
        total += d
    return (total / float(len(ba))) < threshold


def frames_similar(
    sig_a: Optional[bytes],
    sig_b: bytes,
    threshold: float = 1.6,
    max_cell_diff: Optional[int] = None,
) -> bool:
    """比较两帧 24×14 灰度签名是否相似（可选 max_cell_diff 峰值门限）。"""
    if sig_a is None or len(sig_a) != len(sig_b):
        return False
    if not sig_a:
        return True
    total = 0
    for a, b in zip(sig_a, sig_b):
        d = abs(a - b)
        if max_cell_diff is not None and d >= max_cell_diff:
            return False
        total += d
    return (total / float(len(sig_a))) < threshold


# ── 内置 12×16 粗斜体 `0-9` 点阵字模（含实机真字模，零外部字体依赖） ──
DIGIT_BITMAPS_12X16: dict[str, list[str]] = {
    "0": [
        ".....####...",
        "...########.",
        "..##########",
        "..####..####",
        ".####....###",
        ".###.....###",
        "####.....###",
        "####.....###",
        "####....####",
        "####....####",
        "###.....###.",
        "####....###.",
        "####...####.",
        "##########..",
        ".########...",
        "..######....",
    ],
    "1": [
        "......#####.",
        ".....#####..",
        "...#######..",
        "...#######..",
        "...#..####..",
        "......####..",
        "......###...",
        "......###...",
        "......###...",
        ".....####...",
        ".....####...",
        ".....###....",
        ".....###....",
        ".##########.",
        "############",
        "###########.",
    ],
    "2": [
        ".....#####..",
        "...########.",
        "...#########",
        "..###...####",
        "....#....###",
        "........####",
        "........###.",
        ".......###..",
        ".....####...",
        "....####....",
        "...####.....",
        "..####......",
        ".####.......",
        ".#########..",
        "##########..",
        "##########..",
    ],
    "3": [
        "....######..",
        "...########.",
        "..##########",
        "..###...####",
        ".........###",
        "........###.",
        ".......####.",
        ".....####...",
        "....######..",
        "......####..",
        ".......####.",
        "........###.",
        "####...####.",
        "##########..",
        ".########...",
        "..######....",
    ],
    "4": [
        "........####",
        ".......#####",
        "......######",
        ".....#######",
        "....#######.",
        "...###..###.",
        "...###..###.",
        "..###...###.",
        ".###...####.",
        "####...####.",
        "############",
        "############",
        "###########.",
        ".......###..",
        ".......###..",
        ".......###..",
    ],
    "5": [
        "...#########",
        "...#########",
        "...#########",
        "...###......",
        "..###.......",
        "..####......",
        "..########..",
        ".##########.",
        "..##########",
        "........####",
        "........####",
        "........###.",
        ".......####.",
        "##########..",
        "#########...",
        "#######.....",
    ],
    "6": [
        ".....#####..",
        "...########.",
        "..##########",
        "..###....###",
        ".####.......",
        ".###........",
        "####.#####..",
        "###########.",
        "#####..####.",
        "####....###.",
        "###.....###.",
        "###.....###.",
        "####...####.",
        ".#########..",
        ".########...",
        "..######....",
    ],
    "7": [
        "############",
        "############",
        "###########.",
        ".......####.",
        ".......###..",
        "......###...",
        ".....###....",
        "....####....",
        "....###.....",
        "...###......",
        "..####......",
        "..###.......",
        ".####.......",
        ".###........",
        ".###........",
        "####........",
    ],
    "8": [
        "....######..",
        "...########.",
        "..####..####",
        "..###....###",
        "..###....###",
        "..###...####",
        "...########.",
        "...######...",
        "..########..",
        ".###...####.",
        "####....###.",
        "###.....###.",
        "####...####.",
        "#####.####..",
        ".#########..",
        "..######....",
    ],
    "9": [
        "....#####...",
        "...########.",
        "..#########.",
        "..###...####",
        ".###.....###",
        ".###.....###",
        ".###....####",
        ".####..#####",
        "..##########",
        "...########.",
        "........###.",
        ".......####.",
        "###....###..",
        "#########...",
        ".########...",
        "..#####.....",
    ],
}

# 实机笔记字体变体字模（无衬线 '1' 与斜杠 '7'）
REAL_DIGIT_VARIANTS_12X16: list[tuple[str, list[str]]] = [
    ("1", [
        "....########",
        "############",
        "############",
        "###...######",
        "......######",
        "......######",
        "......######",
        "......######",
        "......######",
        "......######",
        "......######",
        "......######",
        "......######",
        "......######",
        "......######",
        "......######",
    ]),
    ("7", [
        "############",
        "############",
        "############",
        ".......#####",
        ".......####.",
        "......####..",
        "......####..",
        ".....####...",
        ".....####...",
        "....####....",
        "....####....",
        "...####.....",
        "...####.....",
        "..#####.....",
        "..####......",
        "..####......",
    ]),
]


def _normalize_vector(vals: list[float]) -> list[float]:
    mean = sum(vals) / float(len(vals) or 1)
    z = [v - mean for v in vals]
    norm = math.sqrt(sum(v * v for v in z)) or 1.0
    return [v / norm for v in z]


def _build_digit_vectors() -> dict[str, list[float]]:
    out: dict[str, list[float]] = {}
    for d, rows in DIGIT_BITMAPS_12X16.items():
        bits = [1.0 if ch == "#" else 0.0 for row in rows for ch in row]
        out[d] = _normalize_vector(bits)
    return out


def _build_real_digit_variant_vecs() -> list[tuple[str, list[float]]]:
    out: list[tuple[str, list[float]]] = []
    for ch, rows in REAL_DIGIT_VARIANTS_12X16:
        bits = [1.0 if c == "#" else 0.0 for row in rows for c in row]
        out.append((ch, _normalize_vector(bits)))
    return out


_DIGIT_VECS = _build_digit_vectors()
_REAL_DIGIT_VARIANT_VECS = _build_real_digit_variant_vecs()


def match_digit_12x16(vals: list[float], *, include_variants: bool = False) -> tuple[str, float, float]:
    """用零均值归一化互相关比对 12×16 点阵字模，返回 (digit, score, gap)。"""
    nvec = _normalize_vector(vals)
    best_sc, best_d = -1.0, "?"
    second_sc = -1.0
    for d, tvec in _DIGIT_VECS.items():
        sc = sum(zv * tv for zv, tv in zip(nvec, tvec))
        if sc > best_sc:
            second_sc = best_sc
            best_sc, best_d = sc, d
        elif sc > second_sc:
            second_sc = sc
    gap = best_sc - second_sc
    if include_variants:
        for ch, vec in _REAL_DIGIT_VARIANT_VECS:
            sc_v = sum(zv * tv for zv, tv in zip(nvec, vec))
            if sc_v > best_sc:
                gap = sc_v - best_sc
                best_d, best_sc = ch, sc_v
    return best_d, best_sc, gap


def group_active_columns(counts: list[int], min_count: int, max_gap: int = 1) -> list[tuple[int, int]]:
    """沿水平方向将满足 `count >= min_count` 的列聚合成连续 (start_x, end_x) 区间。"""
    spans: list[tuple[int, int]] = []
    for x, c in enumerate(counts):
        if c >= min_count:
            if not spans or x - spans[-1][1] > max_gap:
                spans.append((x, x))
            else:
                spans[-1] = (spans[-1][0], x)
    return spans


def detect_border_dark_background(rgb_img) -> bool:
    """根据图像顶/底边界采样亮度判断是否为深底亮字极性。"""
    sw, sh = rgb_img.size
    if sw <= 0 or sh <= 0:
        return False
    spx = rgb_img.load()
    border_lum: list[float] = []
    for x in range(0, sw, max(1, sw // 12)):
        for y in (0, sh - 1):
            r, g, b = spx[x, y]
            border_lum.append(0.299 * r + 0.587 * g + 0.114 * b)
    return (sum(border_lum) / float(len(border_lum) or 1)) < 128.0


def segment_and_read_digits_12x16(
    mask_img,
    col_counts: list[int],
    *,
    min_col: int,
    max_gap: int = 1,
    min_dw: int = 2,
    min_dh: int = 6,
    min_score: float = 0.45,
    include_variants: bool = False,
    binarize_input: bool = True,
    edge_noise_margin: int = 0,
    edge_noise_max_dw: int = 0,
    disambiguate_68_35: bool = False,
) -> tuple[str, float]:
    """
    基于二值掩码与列投影切分连通数字块并执行 12×16 点阵模板匹配，返回 (digits_str, avg_score)。
    """
    if Image is None or mask_img is None:
        return "", 0.0
    sw, sh = mask_img.size
    spans = group_active_columns(col_counts, min_count=min_col, max_gap=max_gap)
    resample = getattr(getattr(Image, "Resampling", Image), "BILINEAR", 2)
    digits: list[str] = []
    scores: list[float] = []

    for s, e in spans:
        dw = e - s + 1
        if dw < min_dw:
            continue
        if edge_noise_margin > 0 and edge_noise_max_dw > 0:
            if (s <= edge_noise_margin or e >= sw - 1 - edge_noise_margin) and dw <= edge_noise_max_dw:
                continue
        sub_m = mask_img.crop((s, 0, e + 1, sh))
        bb = sub_m.getbbox()
        if not bb or (bb[3] - bb[1]) < min_dh:
            continue
        dc = sub_m.crop(bb).resize((12, 16), resample)
        gray = [float(v) for v in img_pixels(dc)]
        vals = [1.0 if v > 110.0 else 0.0 for v in gray] if binarize_input else gray
        d, sc, _gap = match_digit_12x16(vals, include_variants=include_variants)

        if disambiguate_68_35 and sc >= 0.38:
            bits = [1.0 if v > 110.0 else 0.0 for v in gray]
            if d in ("6", "8"):
                tr_fill = sum(bits[r * 12 + c] for r in range(2, 7) for c in range(8, 12)) / 20.0
                if d == "6" and tr_fill >= 0.55:
                    d = "8"
                elif d == "8" and tr_fill <= 0.32:
                    d = "6"
            if d in ("3", "5"):
                tl_fill = sum(bits[r * 12 + c] for r in range(2, 7) for c in range(0, 4)) / 20.0
                tr_fill = sum(bits[r * 12 + c] for r in range(2, 7) for c in range(8, 12)) / 20.0
                if d == "3" and tl_fill >= 0.50 and tr_fill <= 0.25:
                    d = "5"
                elif d == "5" and tl_fill <= 0.18 and tr_fill >= 0.45:
                    d = "3"

        if sc >= min_score and d.isdigit():
            digits.append(d)
            scores.append(sc)

    if not digits:
        return "", 0.0
    return "".join(digits), sum(scores) / float(len(scores))


def count_gold_column_blobs(
    img,
    x0: int,
    y0: int,
    x1: int,
    y1: int,
    *,
    pixel_pred: Callable[[int, int, int], bool],
    min_col_height: int,
    max_gap: int = 2,
    min_blob_width: int = 2,
    max_count: Optional[int] = None,
) -> int:
    """
    在矩形区域 [x0..x1, y0..y1) 内按列投影统计满足 `pixel_pred(r, g, b)` 的亮金星/突破点团数量。
    """
    if img is None or x1 <= x0 or y1 <= y0:
        return 0
    px = img.load()
    col_counts: list[int] = []
    for x in range(x0, x1):
        cnt = 0
        for y in range(y0, y1):
            r, g, b = px[x, y]
            if pixel_pred(r, g, b):
                cnt += 1
        col_counts.append(cnt)
    spans = group_active_columns(col_counts, min_count=min_col_height, max_gap=max_gap)
    valid = [sp for sp in spans if (sp[1] - sp[0] + 1) >= min_blob_width]
    cnt_out = len(valid)
    return min(max_count, cnt_out) if max_count is not None else cnt_out
