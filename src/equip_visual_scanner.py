#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
equip_visual_scanner.py — P1-A 纯 Pillow 器材库 2 秒无感跟拍识别引擎

特点：
- 零新第三方依赖（仅标准库 + Pillow，完全兼容现有 Windows rt1 冻结壳）；
- 100% 纯只读画面分析（不读内存、不 Hook DLL、零模拟键鼠输入）；
- 实机标定核心算法：
  1. 1D `-LV-` 暗条垂直投影定位 3 列货架完整行（免疫任意滚动偏移，自动跳过半截残卡）；
  2. 全量 73 张官方原画布 (356×357) Alpha 掩码零均值 NCC 匹配（实机 6/6 全中、详情大图标 0.981）；
  3. 内置纯 Python 12×16 斜体无衬线 `0-9` 点阵字模（含实机真字模，零字体依赖）读取 `LV.XX`；
  4. 卡片底边暖金列高度峰值精确识别觉醒星数 (`0~3` 觉)；
  5. 右侧选中项详情面板识别大图标 + 4 行突破金勾 (`0~4` 破) + 3 颗详情星位；
  6. 品质降序扫到 SR/R 边界或全库 ≤ 6 张一眼收齐时，标记完整核销 (`authoritative_sweep=True`)，
     按三层真值融合规则写入 `data/equip_pool.json` 并亮 🟢「已核验最新」。
"""

from __future__ import annotations

import argparse
import glob
import json
import math
import os
import re
import sys
import time
from typing import Iterable, Optional

try:
    from PIL import Image
except Exception:  # pragma: no cover
    Image = None  # type: ignore

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

from platform_compat import BASE_DIR
from screen_capture import _img_pixels, capture_game_frame, normalize_game_frame

ICONS_DIR = os.path.join(BASE_DIR, "data", "hoopgirls", "equipment_icons")
GUIDE_DB_FILE = os.path.join(BASE_DIR, "data", "equipment_guide_db.json")

# ── 实机 1920×1080 归一化几何常量（基于真机器材库截图精确标定） ──
# 3 列卡盒左边界 rx（宽度 213/1920 = 0.1109，列间距 276/1920 = 0.14375）
GRID_COL_RX = (385.0 / 1920.0, 661.0 / 1920.0, 937.0 / 1920.0)
GRID_ROW_PITCH_RY = 346.0 / 1080.0
# 完整可见行的 LV 暗条 ry 范围（顶部不裁头，底部不撞排序按钮）
GRID_FULL_ROW_RY_MIN = 0.105
GRID_FULL_ROW_RY_MAX = 0.560
# 卡内官方图标正方形相对 (col_rx, y_lv) 的偏移与边长（在 1920×1080 下为 dx=-3, dy=28, side=200）
ICON_DX_RX = -3.0 / 1920.0
ICON_DY_RY = 28.0 / 1080.0
ICON_W_RX = 200.0 / 1920.0
ICON_H_RY = 200.0 / 1080.0
# 右侧详情面板大图标框（1920×1080 下为 x=1590, y=22, side=248）
DETAIL_ICON_BOX_R = (1590.0 / 1920.0, 22.0 / 1080.0, (1590.0 + 248.0) / 1920.0, (22.0 + 248.0) / 1080.0)
# 右侧详情面板 4 行突破勾圆心（x≈1242, y=671/735/799/863）
DETAIL_CHECK_X_R = (1220.0 / 1920.0, 1265.0 / 1920.0)
DETAIL_CHECK_CY_R = (671.0 / 1080.0, 735.0 / 1080.0, 799.0 / 1080.0, 863.0 / 1080.0)
DETAIL_CHECK_HALF_H_R = 18.0 / 1080.0
# 右侧详情面板 3 颗觉醒星位置（x≈1235, 1280, 1325; y≈208）
DETAIL_STARS_CX_R = (1233.0 / 1920.0, 1278.0 / 1920.0, 1323.0 / 1920.0)
DETAIL_STARS_CY_R = 209.0 / 1080.0
DETAIL_STAR_HALF_RX = 16.0 / 1920.0
DETAIL_STAR_HALF_RY = 18.0 / 1080.0

# 图标匹配接受阈值（实机 6 卡命中分 0.715~0.915，gap 0.18~0.46）
GRID_MATCH_MIN_SCORE = 0.56
GRID_MATCH_MIN_GAP = 0.045
DETAIL_MATCH_MIN_SCORE = 0.65
DETAIL_MATCH_MIN_GAP = 0.06

# ── P1-C 开局选器材借卡大佬顺路识别 (`formation_support_select_view_v2`) 16:9 归一化布局 ──
SUPPORT_SELECT_COL_RX: tuple[float, ...] = (0.560, 0.770)
SUPPORT_SELECT_ROW_RYS: tuple[float, ...] = (0.170, 0.415, 0.660)
SUPPORT_SELECT_CARD_W_RX = 0.195
SUPPORT_SELECT_CARD_H_RY = 0.220
SUPPORT_MATCH_MIN_SCORE = 0.52
SUPPORT_MATCH_MIN_GAP = 0.040

# ── 内置 12×16 粗斜体 `0-9` 点阵字模（含实机真字模 0/4/5，零外部字体依赖） ──
_DIGIT_BITMAPS_12X16: dict[str, list[str]] = {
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


def _build_digit_vectors() -> dict[str, list[float]]:
    out: dict[str, list[float]] = {}
    for d, rows in _DIGIT_BITMAPS_12X16.items():
        bits = [1.0 if ch == "#" else 0.0 for row in rows for ch in row]
        mean = sum(bits) / len(bits)
        z = [b - mean for b in bits]
        norm = math.sqrt(sum(v * v for v in z)) or 1.0
        out[d] = [v / norm for v in z]
    return out


_DIGIT_VECS = _build_digit_vectors()


def _match_digit_12x16(bits: list[float]) -> tuple[str, float, float]:
    mean = sum(bits) / len(bits)
    z = [b - mean for b in bits]
    norm = math.sqrt(sum(v * v for v in z)) or 1.0
    best_sc, best_d = -1.0, "?"
    second_sc = -1.0
    for d, tvec in _DIGIT_VECS.items():
        sc = sum((zv / norm) * tv for zv, tv in zip(z, tvec))
        if sc > best_sc:
            second_sc = best_sc
            best_sc, best_d = sc, d
        elif sc > second_sc:
            second_sc = sc
    return best_d, best_sc, best_sc - second_sc


def _infer_min_break_from_level(level: int) -> int:
    """根据 SSR 等级上限推导最低必然达到的突破数（0破30 / 1破35 / 2破40 / 3破45 / 4破50）。"""
    lv = int(level or 0)
    if lv > 45:
        return 4
    if lv > 40:
        return 3
    if lv > 35:
        return 2
    if lv > 30:
        return 1
    return 0


class EquipIconMatcher:
    """基于官方全量透明底图标（356×357 原画布）的纯 Pillow Alpha 掩码 NCC 匹配器。"""

    def __init__(self, icons_dir: str = ICONS_DIR, guide_db_file: str = GUIDE_DB_FILE, size: int = 32):
        self.icons_dir = icons_dir
        self.guide_db_file = guide_db_file
        self.size = int(size)
        self.meta_by_cfg: dict[int, dict] = {}
        # cfg_id -> (name, rarity, active_indices, normalized_rgb_vec)
        self.templates: dict[int, tuple[str, str, list[int], list[float]]] = {}
        self._loaded = False

    def ensure_loaded(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        if Image is None:
            return
        if os.path.exists(self.guide_db_file):
            try:
                with open(self.guide_db_file, encoding="utf-8") as f:
                    raw = json.load(f)
                eqs = raw.get("equipments", raw) if isinstance(raw, dict) else {}
                for k, v in eqs.items():
                    if isinstance(v, dict) and str(k).isdigit():
                        self.meta_by_cfg[int(k)] = v
            except Exception:
                pass

        resample = getattr(getattr(Image, "Resampling", Image), "BILINEAR", 2)
        for p in sorted(glob.glob(os.path.join(self.icons_dir, "*.png"))):
            base = os.path.basename(p)
            parts = os.path.splitext(base)[0].split("_", 1)
            if not parts or not parts[0].isdigit():
                continue
            cid = int(parts[0])
            meta = self.meta_by_cfg.get(cid, {})
            name = str(meta.get("name") or (parts[1] if len(parts) > 1 else str(cid)))
            rarity = str(meta.get("rarity") or ("SSR" if 11000 <= cid < 40000 and cid % 1000 < 900 else "")).upper()
            try:
                with Image.open(p) as raw_im:
                    t = raw_im.convert("RGBA").resize((self.size, self.size), resample)
                pxs = _img_pixels(t)
                idxs: list[int] = []
                vals: list[float] = []
                for idx, (r, g, b, a) in enumerate(pxs):
                    if a > 160:
                        idxs.append(idx)
                        vals.extend((float(r), float(g), float(b)))
                if len(idxs) < 20:
                    continue
                mean = sum(vals) / len(vals)
                z = [v - mean for v in vals]
                norm = math.sqrt(sum(v * v for v in z)) or 1.0
                self.templates[cid] = (name, rarity, idxs, [v / norm for v in z])
            except Exception:
                continue

    def match(self, crop_img, *, min_score: float = GRID_MATCH_MIN_SCORE, min_gap: float = GRID_MATCH_MIN_GAP) -> Optional[dict]:
        self.ensure_loaded()
        if Image is None or crop_img is None or not self.templates:
            return None
        resample = getattr(getattr(Image, "Resampling", Image), "BILINEAR", 2)
        c = crop_img.convert("RGB").resize((self.size, self.size), resample)
        cpx = _img_pixels(c)
        best = (-1.0, 0, "", "")
        second = -1.0
        for cid, (name, rarity, idxs, tnorm) in self.templates.items():
            vals: list[float] = []
            for idx in idxs:
                r, g, b = cpx[idx]
                vals.extend((float(r), float(g), float(b)))
            mean = sum(vals) / len(vals)
            z = [v - mean for v in vals]
            norm = math.sqrt(sum(v * v for v in z)) or 1.0
            dot = sum((zv / norm) * tv for zv, tv in zip(z, tnorm))
            if dot > best[0]:
                second = best[0]
                best = (dot, cid, name, rarity)
            elif dot > second:
                second = dot
        score, cid, name, rarity = best
        gap = score - max(second, 0.0)
        if score < min_score or gap < min_gap or cid <= 0:
            return None
        meta = self.meta_by_cfg.get(cid, {})
        return {
            "cfg_id": cid,
            "name": name,
            "rarity": str(meta.get("rarity") or rarity or "").upper(),
            "preferred_training": str(meta.get("preferred_training") or ""),
            "confidence": round(score, 4),
            "gap": round(gap, 4),
        }


_DEFAULT_MATCHER: Optional[EquipIconMatcher] = None


def get_default_matcher() -> EquipIconMatcher:
    global _DEFAULT_MATCHER
    if _DEFAULT_MATCHER is None:
        _DEFAULT_MATCHER = EquipIconMatcher()
    return _DEFAULT_MATCHER


def _ui_scale(w: int, h: int) -> tuple[float, float, float]:
    """
    计算器材库 UI 的缩放比例与宽屏右锚定偏移：
    - 标准 16:9（w ≈ h*16/9）下：sx == sy == h/1080，right_shift == 0；
    - 无黑边宽屏（w > h*16/9，如 2560×1372 / 3440×1440）下：
      游戏按高度等比缩放（Unity Match Height），左侧货架贴左锚定，右侧详情面板贴右锚定（右移 right_shift）。
    """
    sy = h / 1080.0
    w_ref = h * (16.0 / 9.0)
    if w > w_ref * 1.015:
        return sy, sy, float(w - w_ref)
    return w / 1920.0, sy, 0.0


def _detect_grid_row_lv_ys_at_x(img, col0_x: int, sx: float, sy: float) -> list[int]:
    """在指定第 0 列左边界 col0_x 处通过 1D 垂直投影检测各行 `-LV-` 暗条 y 坐标。"""
    w, h = img.size
    px = img.load()
    x0 = max(0, int(round(col0_x - 5 * sx)))
    x1 = min(w, int(round(col0_x + 57 * sx)))
    width = max(1, x1 - x0)

    y_start = int(h * 0.09)
    y_end = int(h * 0.85)
    hits: list[int] = []
    min_dark = max(8, int(round(width * 0.44)))
    for y in range(y_start, y_end):
        dark = 0
        for x in range(x0, x1):
            r, g, b = px[x, y]
            if r < 75 and g < 90 and b < 118:
                dark += 1
        if dark >= min_dark:
            hits.append(y)

    blobs: list[tuple[int, int]] = []
    for y in hits:
        if not blobs or y - blobs[-1][1] > max(2, int(round(3 * sy))):
            blobs.append((y, y))
        else:
            blobs[-1] = (blobs[-1][0], y)

    min_bh = max(2, int(round(3 * sy)))
    max_bh = max(7, int(round(12 * sy)))
    cand_ys = [s for (s, e) in blobs if min_bh <= (e - s + 1) <= max_bh]

    min_pitch = int(round(240 * sy))
    row_ys: list[int] = []
    for y in cand_ys:
        if not row_ys or (y - row_ys[-1]) >= min_pitch:
            row_ys.append(y)
    return row_ys


def _detect_grid_row_lv_ys(img) -> list[int]:
    """
    通过 1D 垂直投影检测第 0 列卡片左上角 `-LV-` 深色横条的精确 y 像素。
    无论玩家滚动到何种偏移位置，都能精准锁定每一行卡片的顶部基准。
    """
    w, h = img.size
    sx, sy, _ = _ui_scale(w, h)
    base_col0 = int(round(385 * sx))
    rows = _detect_grid_row_lv_ys_at_x(img, base_col0, sx, sy)
    if rows:
        return rows
    # 兼容轻度水平安全区偏移或已裁边截图：在 ±60*sx 内微调搜索
    for dx_1080 in (-12, 12, -28, 28, -50, 50):
        alt = _detect_grid_row_lv_ys_at_x(img, int(round((385 + dx_1080) * sx)), sx, sy)
        if alt:
            return alt
    return []


def _detect_grid_layout(img) -> tuple[int, list[int]]:
    """返回 (第 0 列精确左边界 col0_x, 各行 -LV- y 列表)，自适应标准 16:9 与宽屏安全区微移。"""
    w, h = img.size
    sx, sy, _ = _ui_scale(w, h)
    base_col0 = int(round(385 * sx))
    rows = _detect_grid_row_lv_ys_at_x(img, base_col0, sx, sy)
    if rows:
        return base_col0, rows
    for dx_1080 in (-10, 10, -24, 24, -44, 44, -60, 60):
        cand_x = max(0, int(round((385 + dx_1080) * sx)))
        alt = _detect_grid_row_lv_ys_at_x(img, cand_x, sx, sy)
        if alt:
            return cand_x, alt
    return base_col0, []


def _classify_card_rarity_banner(img, cx: int, y_lv: int) -> str:
    """根据卡片顶栏 SSR/SR/R 色带粗判品质（返回 'SSR' | 'SR' | 'R' | 'UNKNOWN'）。"""
    w, h = img.size
    sx, sy, _ = _ui_scale(w, h)
    x0 = max(0, int(round(cx + 68 * sx)))
    x1 = min(w, int(round(cx + 165 * sx)))
    y0 = max(0, int(round(y_lv - 26 * sy)))
    y1 = min(h, int(round(y_lv + 8 * sy)))
    if x1 <= x0 or y1 <= y0:
        return "UNKNOWN"
    px = img.load()
    gold = red = purple = blue = total = 0
    step_x = max(1, (x1 - x0) // 32)
    step_y = max(1, (y1 - y0) // 16)
    for y in range(y0, y1, step_y):
        for x in range(x0, x1, step_x):
            r, g, b = px[x, y]
            total += 1
            if r > 215 and g > 165 and b < 95:
                gold += 1
            elif r > 210 and g < 115 and b < 100:
                red += 1
            elif r > 125 and b > 165 and g < 130:
                purple += 1
            elif b > 170 and r < 110 and g < 185:
                blue += 1
    if total <= 0:
        return "UNKNOWN"
    ssr_ratio = (gold + red) / float(total)
    sr_ratio = purple / float(total)
    r_ratio = blue / float(total)
    if ssr_ratio >= 0.16:
        return "SSR"
    if sr_ratio >= 0.12:
        return "SR"
    if r_ratio >= 0.15:
        return "R"
    return "UNKNOWN"


def _detect_grid_awake_stars(img, cx: int, y_lv: int) -> int:
    """检测卡片正下方暖金色菱形觉醒星数量（0~3）。"""
    w, h = img.size
    sx, sy, _ = _ui_scale(w, h)
    x0 = max(0, int(round(cx + 45 * sx)))
    x1 = min(w, int(round(cx + 175 * sx)))
    y0 = max(0, int(round(y_lv + 260 * sy)))
    y1 = min(h, int(round(y_lv + 312 * sy)))
    if x1 <= x0 or y1 <= y0:
        return 0
    px = img.load()
    min_col_h = max(5, int(round(11 * sy)))
    profile: list[int] = []
    for x in range(x0, x1):
        cnt = 0
        for y in range(y0, y1):
            r, g, b = px[x, y]
            if r > 200 and g > 140 and b < 130 and (r - b) > 90:
                cnt += 1
        profile.append(cnt)

    # 聚出连续达到 min_col_h 的金星峰团
    blobs: list[tuple[int, int, int]] = []
    for i, c in enumerate(profile):
        if c >= min_col_h:
            if not blobs or i - blobs[-1][1] > max(3, int(round(6 * sx))):
                blobs.append((i, i, c))
            else:
                blobs[-1] = (blobs[-1][0], i, max(blobs[-1][2], c))

    min_w = max(2, int(round(5 * sx)))
    valid = [b for b in blobs if (b[1] - b[0] + 1) >= min_w]
    return min(3, len(valid))


def _read_grid_lv_number(img, cx: int, y_lv: int) -> Optional[int]:
    """从卡片左上角 `-LV-` 下方识别 1~2 位等级数字（1..50）。"""
    w, h = img.size
    sx, sy, _ = _ui_scale(w, h)
    x0 = max(0, int(round(cx - 10 * sx)))
    x1 = min(w, int(round(cx + 56 * sx)))
    y0 = max(0, int(round(y_lv + 15 * sy)))
    y1 = min(h, int(round(y_lv + 53 * sy)))
    if x1 - x0 < 12 or y1 - y0 < 12:
        return None
    sub = img.crop((x0, y0, x1, y1))
    sw, sh = sub.size
    spx = sub.load()
    mask = Image.new("L", (sw, sh), 0)
    mpx = mask.load()
    col_counts = [0] * sw
    for x in range(sw):
        for y in range(sh):
            r, g, b = spx[x, y]
            if r < 95 and g < 105 and b < 130:
                mpx[x, y] = 255
                col_counts[x] += 1

    # 粗体数字主体每列至少 5px 深像素，可彻底排除卡框/角色立绘边缘 1~2px 杂点粘连
    min_col = max(2, int(round(4.5 * sy)))
    spans: list[tuple[int, int]] = []
    for x, c in enumerate(col_counts):
        if c >= min_col:
            if not spans or x - spans[-1][1] > max(1, int(round(1.5 * sx))):
                spans.append((x, x))
            else:
                spans[-1] = (spans[-1][0], x)

    min_dw = max(3, int(round(5 * sx)))
    min_dh = max(8, int(round(14 * sy)))
    resample = getattr(getattr(Image, "Resampling", Image), "BILINEAR", 2)
    digits: list[str] = []
    for s, e in spans:
        if (e - s + 1) < min_dw:
            continue
        sub_m = mask.crop((s, 0, e + 1, sh))
        bb = sub_m.getbbox()
        if not bb or (bb[3] - bb[1]) < min_dh:
            continue
        dc = sub_m.crop(bb).resize((12, 16), resample)
        bits = [1.0 if v > 110 else 0.0 for v in _img_pixels(dc)]
        d, sc, _gap = _match_digit_12x16(bits)
        if sc >= 0.45 and d.isdigit():
            digits.append(d)

    if not digits or len(digits) > 2:
        return None
    val = int("".join(digits))
    if 1 <= val <= 50:
        return val
    return None


def _scan_detail_panel(img, matcher: EquipIconMatcher) -> Optional[dict]:
    """扫描器材库右侧详情面板：大图标识别 + 4 行突破勾 + 3 颗详情觉醒星（宽屏自动右锚定）。"""
    w, h = img.size
    sx, sy, rshift = _ui_scale(w, h)
    w_ref = 1920.0 * sx
    x0 = int(round(DETAIL_ICON_BOX_R[0] * w_ref + rshift))
    y0 = int(round(DETAIL_ICON_BOX_R[1] * h))
    x1 = int(round(DETAIL_ICON_BOX_R[2] * w_ref + rshift))
    y1 = int(round(DETAIL_ICON_BOX_R[3] * h))
    if x1 <= x0 or y1 <= y0 or x1 > w or y1 > h:
        return None
    m = matcher.match(img.crop((x0, y0, x1, y1)), min_score=DETAIL_MATCH_MIN_SCORE, min_gap=DETAIL_MATCH_MIN_GAP)
    if not m:
        return None

    px = img.load()
    # 1. 检测 4 行突破勾（全亮金圆勾约占区域面积 35%+）
    cx0 = max(0, int(round(DETAIL_CHECK_X_R[0] * w_ref + rshift)))
    cx1 = min(w, int(round(DETAIL_CHECK_X_R[1] * w_ref + rshift)))
    half_h = max(4, int(round(DETAIL_CHECK_HALF_H_R * h)))
    break_level = 0
    for cy_r in DETAIL_CHECK_CY_R:
        cy = int(round(cy_r * h))
        ry0 = max(0, cy - half_h)
        ry1 = min(h, cy + half_h)
        gold = total = 0
        for y in range(ry0, ry1):
            for x in range(cx0, cx1):
                r, g, b = px[x, y]
                total += 1
                if r > 205 and g > 150 and b < 80:
                    gold += 1
        if total > 0 and (gold / float(total)) >= 0.20:
            break_level += 1

    # 2. 检测右侧详情 3 颗觉醒星（亮金 vs 灰蓝）
    # 注意详情顶栏本身是暖黄渐变，需用更高饱和度橙金星芯 (R>235, G>180, B<75) 对比灰蓝星芯 (B>115, |R-G|<20)
    awake_level = 0
    sx_half = max(3, int(round(DETAIL_STAR_HALF_RX * w_ref)))
    sy_half = max(3, int(round(DETAIL_STAR_HALF_RY * h)))
    cy_s = int(round(DETAIL_STARS_CY_R * h))
    for cx_r in DETAIL_STARS_CX_R:
        cx_s = int(round(cx_r * w_ref + rshift))
        gray_px = 0
        total_s = 0
        for y in range(max(0, cy_s - sy_half), min(h, cy_s + sy_half)):
            for x in range(max(0, cx_s - sx_half), min(w, cx_s + sx_half)):
                r, g, b = px[x, y]
                total_s += 1
                # 未点亮灰星核心为明显偏灰蓝的低饱和度像素
                if 90 <= r <= 180 and 95 <= g <= 185 and 105 <= b <= 200 and abs(r - b) <= 32:
                    gray_px += 1
        if total_s > 0 and (gray_px / float(total_s)) < 0.08:
            awake_level += 1

    return {
        "cfg_id": m["cfg_id"],
        "name": m["name"],
        "rarity": m["rarity"],
        "break_level": break_level,
        "awake_level": awake_level,
        "confidence": m["confidence"],
    }


def _compute_frame_signature(img) -> bytes:
    """生成 24×14 轻量灰度签名用于跳过静止重复帧（耗时 < 1ms）。"""
    return bytes(_img_pixels(img.convert("L").resize((24, 14))))


def _frames_similar(sig_a: Optional[bytes], sig_b: bytes, threshold: float = 2.2) -> bool:
    if sig_a is None or len(sig_a) != len(sig_b):
        return False
    diff = sum(abs(a - b) for a, b in zip(sig_a, sig_b)) / float(len(sig_a))
    return diff < threshold


def scan_equipment_frame(img, matcher: Optional[EquipIconMatcher] = None) -> dict:
    """
    识别单帧器材库（`equipment_main_view`）画面。
    输入可为任意比例 PIL.Image（内部自动归一化至 16:9 有效内容盒）。
    返回：
    {
        "valid": bool,
        "grid_cards": [ {cfg_id, name, rarity, banner_rarity, level, awake_level, confidence, row, col} ],
        "detail_card": {cfg_id, name, rarity, break_level, awake_level, confidence} | None,
        "reached_sr_boundary": bool,
        "has_partial_bottom_row": bool,
        "row_count": int,
    }
    """
    if Image is None or img is None:
        return {
            "valid": False,
            "grid_cards": [],
            "detail_card": None,
            "reached_sr_boundary": False,
            "has_partial_bottom_row": False,
            "row_count": 0,
        }
    norm_img = normalize_game_frame(img)
    w, h = norm_img.size
    sx, sy, _ = _ui_scale(w, h)
    m = matcher or get_default_matcher()
    m.ensure_loaded()

    col0_x, all_row_ys = _detect_grid_layout(norm_img)
    full_row_ys = [y for y in all_row_ys if GRID_FULL_ROW_RY_MIN <= (y / float(h)) <= GRID_FULL_ROW_RY_MAX]
    has_partial_bottom = any((y / float(h)) > GRID_FULL_ROW_RY_MAX for y in all_row_ys)

    grid_cards: list[dict] = []
    reached_sr_boundary = False
    col_pitch_px = 276.0 * sx
    icon_dx_px = -3.0 * sx
    icon_dy_px = 28.0 * sy
    icon_w_px = 200.0 * sx
    icon_h_px = 200.0 * sy

    for r_idx, y_lv in enumerate(full_row_ys):
        for c_idx in range(3):
            cx = int(round(col0_x + c_idx * col_pitch_px))
            ix0 = max(0, int(round(cx + icon_dx_px)))
            iy0 = max(0, int(round(y_lv + icon_dy_px)))
            ix1 = min(w, int(round(ix0 + icon_w_px)))
            iy1 = min(h, int(round(iy0 + icon_h_px)))
            if ix1 - ix0 < 24 or iy1 - iy0 < 24:
                continue

            banner_rarity = _classify_card_rarity_banner(norm_img, cx, y_lv)
            matched = m.match(norm_img.crop((ix0, iy0, ix1, iy1)))
            if not matched:
                if banner_rarity in ("SR", "R"):
                    reached_sr_boundary = True
                continue

            rarity = matched["rarity"] or banner_rarity
            if rarity in ("SR", "R") or banner_rarity in ("SR", "R"):
                reached_sr_boundary = True

            lv = _read_grid_lv_number(norm_img, cx, y_lv)
            awake = _detect_grid_awake_stars(norm_img, cx, y_lv)
            grid_cards.append({
                "cfg_id": matched["cfg_id"],
                "name": matched["name"],
                "rarity": rarity,
                "banner_rarity": banner_rarity,
                "preferred_training": matched["preferred_training"],
                "level": lv,
                "awake_level": awake,
                "confidence": matched["confidence"],
                "gap": matched["gap"],
                "row": r_idx,
                "col": c_idx,
            })

    detail_card = _scan_detail_panel(norm_img, m)
    valid = bool(grid_cards or detail_card)
    return {
        "valid": valid,
        "grid_cards": grid_cards,
        "detail_card": detail_card,
        "reached_sr_boundary": reached_sr_boundary,
        "has_partial_bottom_row": has_partial_bottom,
        "row_count": len(full_row_ys),
    }


class EquipVisualScanSession:
    """
    器材库无感跟拍多帧聚合会话：
    - 持续接收玩家翻看器材库时的只读帧；
    - 累积去重所有自有 SSR（以及右侧点开的精确 break_level 详情）；
    - 当遇到 SR/R 边界或全库 ≤ 6 张一屏收齐时自动判定 `authoritative_sweep = True`；
    - 调用 `commit_to_pool()` 将结果按三层真值融合规则落盘至 `data/equip_pool.json`。
    """

    def __init__(self, matcher: Optional[EquipIconMatcher] = None):
        self.matcher = matcher or get_default_matcher()
        self.started_at = time.time()
        self.frames_processed = 0
        self.frames_skipped = 0
        self.last_sig: Optional[bytes] = None
        # cfg_id -> best observed dict
        self.ssr_cards: dict[int, dict] = {}
        self.detail_updates: dict[int, dict] = {}
        self.reached_sr_boundary = False
        self.single_screen_complete = False
        self.committed_sweep = False

    def feed_image(self, img, *, force: bool = False) -> dict:
        if img is None:
            return {"processed": False, "changed": False}
        norm = normalize_game_frame(img)
        sig = _compute_frame_signature(norm)
        if not force and _frames_similar(self.last_sig, sig):
            self.frames_skipped += 1
            return {"processed": False, "changed": False, "skipped": True}
        self.last_sig = sig
        self.frames_processed += 1

        res = scan_equipment_frame(norm, self.matcher)
        if not res.get("valid"):
            return {"processed": True, "changed": False, "valid": False}

        changed = False
        ssr_in_frame = 0
        for card in res.get("grid_cards") or []:
            if card.get("rarity") != "SSR":
                continue
            ssr_in_frame += 1
            cid = int(card["cfg_id"])
            cur = self.ssr_cards.get(cid)
            lv = card.get("level")
            aw = int(card.get("awake_level") or 0)
            conf = float(card.get("confidence") or 0.0)
            if cur is None:
                self.ssr_cards[cid] = {
                    "cfg_id": cid,
                    "name": card["name"],
                    "level": int(lv) if lv else 50,
                    "level_detected": lv is not None,
                    "awake_level": aw,
                    "break_level": _infer_min_break_from_level(lv or 0) if lv else 0,
                    "break_verified": False,
                    "confidence": conf,
                    "hits": 1,
                }
                changed = True
            else:
                cur["hits"] = int(cur.get("hits") or 1) + 1
                if conf > float(cur.get("confidence") or 0.0):
                    cur["confidence"] = conf
                if lv is not None and (not cur.get("level_detected") or int(lv) >= int(cur.get("level") or 0)):
                    if int(lv) != int(cur.get("level") or 0) or not cur.get("level_detected"):
                        changed = True
                    cur["level"] = int(lv)
                    cur["level_detected"] = True
                    if not cur.get("break_verified"):
                        cur["break_level"] = max(int(cur.get("break_level") or 0), _infer_min_break_from_level(int(lv)))
                if aw > int(cur.get("awake_level") or 0):
                    cur["awake_level"] = aw
                    changed = True

        det = res.get("detail_card")
        if det and det.get("rarity") == "SSR":
            cid = int(det["cfg_id"])
            br = int(det.get("break_level") or 0)
            aw = int(det.get("awake_level") or 0)
            prev_det = self.detail_updates.get(cid)
            if prev_det is None or br != prev_det.get("break_level") or aw != prev_det.get("awake_level"):
                self.detail_updates[cid] = {
                    "cfg_id": cid,
                    "name": det["name"],
                    "break_level": br,
                    "awake_level": aw,
                    "confidence": det.get("confidence", 0.0),
                }
                changed = True
            if cid in self.ssr_cards:
                self.ssr_cards[cid]["break_level"] = br
                self.ssr_cards[cid]["break_verified"] = True
                self.ssr_cards[cid]["awake_level"] = max(int(self.ssr_cards[cid].get("awake_level") or 0), aw)

        if res.get("reached_sr_boundary"):
            if not self.reached_sr_boundary:
                changed = True
            self.reached_sr_boundary = True
        elif ssr_in_frame > 0 and ssr_in_frame < 6 and not res.get("has_partial_bottom_row"):
            # 全账号 SSR 不满一屏（<6 张）且底部无残卡，一屏即完整
            if not self.single_screen_complete:
                changed = True
            self.single_screen_complete = True

        return {
            "processed": True,
            "changed": changed,
            "valid": True,
            "frame_result": res,
            "status": self.status_snapshot(),
        }

    @property
    def is_authoritative_sweep(self) -> bool:
        """是否已构成完整 SSR 核销（扫到 ≥1 张 SSR 且触及 SR/R 边界或一屏收齐）。"""
        return bool(self.ssr_cards) and (self.reached_sr_boundary or self.single_screen_complete)

    def status_snapshot(self) -> dict:
        return {
            "ssr_count": len(self.ssr_cards),
            "detail_count": len(self.detail_updates),
            "frames_processed": self.frames_processed,
            "reached_sr_boundary": self.reached_sr_boundary,
            "authoritative_sweep": self.is_authoritative_sweep,
            "committed_sweep": self.committed_sweep,
            "cards": sorted(self.ssr_cards.values(), key=lambda x: (-int(x.get("level") or 0), -int(x.get("awake_level") or 0), x["cfg_id"])),
        }

    def commit_to_pool(self, *, pool_file: Optional[str] = None) -> dict:
        """将当前会话已识别的自有 SSR 与详情突破结果融合写入 data/equip_pool.json。"""
        if not self.ssr_cards and not self.detail_updates:
            return {"ok": False, "reason": "empty_scan", "ssr_count": 0, "authoritative_sweep": False}
        import equipment_advisor
        auth = self.is_authoritative_sweep
        result = equipment_advisor.merge_visual_equip_scan(
            scanned_cards=list(self.ssr_cards.values()),
            detail_updates=list(self.detail_updates.values()),
            authoritative_sweep=auth,
            pool_file=pool_file,
        )
        if auth and result.get("ok"):
            self.committed_sweep = True
        return result


def scan_single_image_and_commit(img, *, authoritative_sweep: Optional[bool] = None, commit: bool = True, pool_file: Optional[str] = None) -> dict:
    """便捷单帧入口（供作战室 Ctrl+V 贴图、CLI 测试与立即拍一帧按钮调用）。"""
    sess = EquipVisualScanSession()
    feed = sess.feed_image(img, force=True)
    snap = sess.status_snapshot()
    if not feed.get("valid"):
        return {
            "ok": False,
            "error": "未在画面中识别到《篮球少女》器材库卡片，请确认截图为游戏「器材库」界面。",
            "status": snap,
        }
    if authoritative_sweep is True:
        sess.reached_sr_boundary = True
    elif authoritative_sweep is False:
        sess.reached_sr_boundary = False
        sess.single_screen_complete = False

    merge_res = sess.commit_to_pool(pool_file=pool_file) if commit else {"ok": True, "dry_run": True}
    return {
        "ok": True,
        "status": sess.status_snapshot(),
        "frame": feed.get("frame_result"),
        "merge": merge_res,
    }


# ── P1-C 彩蛋：开局选器材借卡大佬顺路识别 (`formation_support_select_view_v2`) ──

def _read_support_level_crop(lv_crop) -> Optional[int]:
    """用内置 12×16 点阵字模从借卡卡片等级条读取 1~50 等级（支持暗字白底或亮字暗底）。"""
    if Image is None or lv_crop is None:
        return None
    rgb = lv_crop.convert("RGB")
    sw, sh = rgb.size
    if sw < 16 or sh < 10:
        return None
    spx = rgb.load()
    # 自动判断背景明暗以决定二值化前景极性
    border_lum = []
    for x in range(0, sw, max(1, sw // 12)):
        for y in (0, sh - 1):
            r, g, b = spx[x, y]
            border_lum.append(0.299 * r + 0.587 * g + 0.114 * b)
    dark_bg = (sum(border_lum) / float(len(border_lum) or 1)) < 128.0

    mask = Image.new("L", (sw, sh), 0)
    mpx = mask.load()
    col_counts = [0] * sw
    for x in range(sw):
        for y in range(sh):
            r, g, b = spx[x, y]
            lum = 0.299 * r + 0.587 * g + 0.114 * b
            is_fg = (lum > 180.0) if dark_bg else (r < 105 and g < 115 and b < 140)
            if is_fg:
                mpx[x, y] = 255
                col_counts[x] += 1

    min_col = max(2, int(round(sh * 0.18)))
    spans: list[tuple[int, int]] = []
    for x, c in enumerate(col_counts):
        if c >= min_col:
            if not spans or x - spans[-1][1] > max(1, int(round(sw * 0.015))):
                spans.append((x, x))
            else:
                spans[-1] = (spans[-1][0], x)

    resample = getattr(getattr(Image, "Resampling", Image), "BILINEAR", 2)
    digits: list[str] = []
    min_dw = max(3, int(round(sw * 0.03)))
    min_dh = max(6, int(round(sh * 0.30)))
    for s, e in spans:
        if (e - s + 1) < min_dw:
            continue
        sub_m = mask.crop((s, 0, e + 1, sh))
        bb = sub_m.getbbox()
        if not bb or (bb[3] - bb[1]) < min_dh:
            continue
        dc = sub_m.crop(bb).resize((12, 16), resample)
        bits = [1.0 if v > 110 else 0.0 for v in _img_pixels(dc)]
        d, sc, _gap = _match_digit_12x16(bits)
        if sc >= 0.45 and d.isdigit():
            digits.append(d)

    if not digits:
        return None
    # 兼容前导 "LV." 误入杂质时仅取末尾 1~2 位数字
    tail = "".join(digits[-2:])
    try:
        val = int(tail)
        if 1 <= val <= 50:
            return val
    except ValueError:
        pass
    return None


def _detect_support_awake_stars(star_crop) -> int:
    """统计借卡图标底部 0~3 颗亮金觉醒星。"""
    if star_crop is None:
        return 0
    rgb = star_crop.convert("RGB")
    sw, sh = rgb.size
    if sw < 12 or sh < 6:
        return 0
    px = rgb.load()
    gold_cols = []
    for x in range(sw):
        cnt = 0
        for y in range(sh):
            r, g, b = px[x, y]
            if r > 220 and g > 165 and b < 95 and (r - b) > 120:
                cnt += 1
        gold_cols.append(cnt)
    min_h = max(2, int(round(sh * 0.25)))
    spans: list[tuple[int, int]] = []
    for x, c in enumerate(gold_cols):
        if c >= min_h:
            if not spans or x - spans[-1][1] > max(2, int(round(sw * 0.04))):
                spans.append((x, x))
            else:
                spans[-1] = (spans[-1][0], x)
    valid = [sp for sp in spans if (sp[1] - sp[0] + 1) >= max(2, int(round(sw * 0.04)))]
    return min(3, len(valid))


def _detect_support_break_pips(pip_crop) -> int:
    """检测借卡卡片 4 枚突破金点/菱形数量 (0~4)。"""
    if pip_crop is None:
        return 0
    rgb = pip_crop.convert("RGB")
    sw, sh = rgb.size
    if sw < 16 or sh < 6:
        return 0
    px = rgb.load()
    gold_cols = []
    for x in range(sw):
        cnt = 0
        for y in range(sh):
            r, g, b = px[x, y]
            if r > 205 and g > 150 and b < 90 and (r - b) > 105:
                cnt += 1
        gold_cols.append(cnt)
    min_h = max(2, int(round(sh * 0.22)))
    spans: list[tuple[int, int]] = []
    for x, c in enumerate(gold_cols):
        if c >= min_h:
            if not spans or x - spans[-1][1] > max(2, int(round(sw * 0.03))):
                spans.append((x, x))
            else:
                spans[-1] = (spans[-1][0], x)
    valid = [sp for sp in spans if (sp[1] - sp[0] + 1) >= max(2, int(round(sw * 0.03)))]
    return min(4, len(valid))


def scan_support_select_frame(
    img,
    *,
    matcher: Optional[EquipIconMatcher] = None,
    ocr_engine=None,
    known_friends: Optional[Iterable[str]] = None,
) -> dict:
    """
    P1-C 彩蛋：纯只读识别 `formation_support_select_view_v2`（开局选器材助战借卡页）中的借卡大佬列表。
    复用已有 73 张官方器材图标模板匹配 + `src/local_ocr.py` 昵称识别（含已知好友名模糊纠偏与感知指纹退化），
    提取 `(cfg_id, lender_name, level, awake_level, break_level)`，严禁写入自有器材池。
    """
    if Image is None or img is None:
        return {
            "valid": False,
            "view_type": "formation_support_select_view_v2",
            "lenders": [],
        }

    from local_ocr import get_default_ocr_engine

    norm = normalize_game_frame(img)
    w, h = norm.size
    m = matcher or get_default_matcher()
    m.ensure_loaded()
    ocr = ocr_engine or get_default_ocr_engine()

    cw = int(round(SUPPORT_SELECT_CARD_W_RX * w))
    ch = int(round(SUPPORT_SELECT_CARD_H_RY * h))
    lenders: list[dict] = []

    for r_idx, row_ry in enumerate(SUPPORT_SELECT_ROW_RYS):
        y0 = int(round(row_ry * h))
        if y0 < 0 or (y0 + ch) > h:
            continue
        for c_idx, col_rx in enumerate(SUPPORT_SELECT_COL_RX):
            x0 = int(round(col_rx * w))
            if x0 < 0 or (x0 + cw) > w:
                continue
            card_crop = norm.crop((x0, y0, x0 + cw, y0 + ch))

            # 左侧正方形器材图标区域
            icon_box_w = int(round(cw * 0.42))
            icon_box_h = int(round(ch * 0.66))
            side = min(icon_box_w, icon_box_h)
            if side < 24:
                continue
            ix0 = int(round(cw * 0.04))
            iy0 = int(round(ch * 0.08))
            icon_crop = card_crop.crop((ix0, iy0, ix0 + side, iy0 + side))
            # 跳过纯色/低对比度空白槽位，防止不满一屏时误匹配空背景
            gray_small = icon_crop.convert("L").resize((16, 16))
            g_vals = _img_pixels(gray_small)
            if not g_vals or (max(g_vals) - min(g_vals)) < 24:
                continue
            matched = m.match(icon_crop, min_score=SUPPORT_MATCH_MIN_SCORE, min_gap=SUPPORT_MATCH_MIN_GAP)
            if not matched:
                continue

            # 昵称条区域（右上）
            nick_crop = card_crop.crop((
                int(round(cw * 0.48)),
                int(round(ch * 0.10)),
                int(round(cw * 0.96)),
                int(round(ch * 0.42)),
            ))
            nick_res = ocr.recognize_nickname(nick_crop, known_names=known_friends)
            lender_name = str(nick_res.get("name") or "").strip()
            if not lender_name:
                continue

            # 等级区域（右中：点阵数字优先，OCR 文本兜底）
            lv_crop = card_crop.crop((
                int(round(cw * 0.48)),
                int(round(ch * 0.44)),
                int(round(cw * 0.96)),
                int(round(ch * 0.72)),
            ))
            lv = _read_support_level_crop(lv_crop)
            if lv is None:
                try:
                    lv_ocr = ocr.recognize_text(lv_crop)
                    lv_txt = str(lv_ocr.get("text") or "")
                    mlv = re.search(r"(?:lv\.?\s*|等级\s*)?([1-4]\d|50|[1-9])\b", lv_txt, re.I)
                    if mlv:
                        lv = int(mlv.group(1))
                except Exception:
                    lv = None
            level_val = max(1, min(50, int(lv))) if lv else 50

            # 觉醒星（图标底部）与突破点（右下）
            star_crop = card_crop.crop((
                ix0,
                min(ch - 4, iy0 + side),
                min(cw, ix0 + side),
                min(ch, int(round(ch * 0.96))),
            ))
            awake_val = _detect_support_awake_stars(star_crop)

            pip_crop = card_crop.crop((
                int(round(cw * 0.48)),
                int(round(ch * 0.74)),
                int(round(cw * 0.96)),
                int(round(ch * 0.95)),
            ))
            break_pips = _detect_support_break_pips(pip_crop)
            break_val = max(break_pips, _infer_min_break_from_level(level_val))

            lenders.append({
                "cfg_id": int(matched["cfg_id"]),
                "name": str(matched["name"]),
                "rarity": str(matched.get("rarity") or "SSR"),
                "lender_name": lender_name,
                "lender_raw_ocr": str(nick_res.get("raw_text") or ""),
                "nickname_fingerprint": str(nick_res.get("fingerprint") or ""),
                "nickname_is_fallback": bool(nick_res.get("is_fingerprint_fallback", False)),
                "level": level_val,
                "awake_level": awake_val,
                "break_level": break_val,
                "confidence": float(matched.get("confidence") or 0.0),
                "row": r_idx,
                "col": c_idx,
            })

    return {
        "valid": bool(lenders),
        "view_type": "formation_support_select_view_v2",
        "lenders": lenders,
    }


class SupportSelectScanSession:
    """
    P1-C 开局选器材借卡大佬多帧聚合会话（100% 纯只读）：
    - 玩家在 `formation_support_select_view_v2` 挑选借用器材时后台静默顺路记录谁挂了满破口哨/起跳之星/赛场之星；
    - 仅提交至 `equipment_advisor.merge_visual_borrow_lenders()` 借用元数据，严禁污染 `owned_cards`。
    """

    def __init__(
        self,
        *,
        matcher: Optional[EquipIconMatcher] = None,
        ocr_engine=None,
        known_friends: Optional[Iterable[str]] = None,
    ):
        self.matcher = matcher or get_default_matcher()
        self.ocr_engine = ocr_engine
        self.known_friends: list[str] = [str(x).strip() for x in (known_friends or ()) if str(x).strip()]
        self.started_at = time.time()
        self.frames_processed = 0
        self.frames_skipped = 0
        self.last_sig: Optional[bytes] = None
        # (cfg_id, lender_name) -> best observed entry
        self.lender_items: dict[tuple[int, str], dict] = {}

    def feed_image(self, img, *, force: bool = False) -> dict:
        if img is None:
            return {"processed": False, "changed": False, "valid": False}
        norm = normalize_game_frame(img)
        sig = _compute_frame_signature(norm)
        if not force and _frames_similar(self.last_sig, sig):
            self.frames_skipped += 1
            return {"processed": False, "changed": False, "skipped": True}
        self.last_sig = sig
        self.frames_processed += 1

        res = scan_support_select_frame(
            norm,
            matcher=self.matcher,
            ocr_engine=self.ocr_engine,
            known_friends=self.known_friends,
        )
        if not res.get("valid"):
            return {"processed": True, "changed": False, "valid": False, "frame_result": res}

        changed = False
        for item in res.get("lenders") or []:
            cid = int(item.get("cfg_id") or 0)
            lname = str(item.get("lender_name") or "").strip()
            if cid <= 0 or not lname:
                continue
            key = (cid, lname)
            prev = self.lender_items.get(key)
            cand_rank = (
                int(item.get("break_level") or 0),
                int(item.get("awake_level") or 0),
                int(item.get("level") or 0),
                float(item.get("confidence") or 0.0),
            )
            if prev is None:
                self.lender_items[key] = dict(item)
                changed = True
            else:
                prev_rank = (
                    int(prev.get("break_level") or 0),
                    int(prev.get("awake_level") or 0),
                    int(prev.get("level") or 0),
                    float(prev.get("confidence") or 0.0),
                )
                if cand_rank > prev_rank:
                    self.lender_items[key] = dict(item)
                    changed = True

        return {
            "processed": True,
            "changed": changed,
            "valid": True,
            "frame_result": res,
            "status": self.status_snapshot(),
        }

    def status_snapshot(self) -> dict:
        items = sorted(
            self.lender_items.values(),
            key=lambda x: (-int(x.get("break_level") or 0), -int(x.get("awake_level") or 0), -int(x.get("level") or 0), int(x.get("cfg_id") or 0)),
        )
        return {
            "lender_count": len(items),
            "unique_equips": len({int(x["cfg_id"]) for x in items}),
            "frames_processed": self.frames_processed,
            "frames_skipped": self.frames_skipped,
            "items": items,
        }

    def commit_to_pool(self, *, pool_file: Optional[str] = None) -> dict:
        if not self.lender_items:
            return {"ok": False, "reason": "empty_scan", "recorded": 0}
        import equipment_advisor

        return equipment_advisor.merge_visual_borrow_lenders(
            list(self.lender_items.values()),
            pool_file=pool_file,
        )


def main():
    parser = argparse.ArgumentParser(description="LQSNCoach P1-A 纯 Pillow 器材库识别工具（100% 纯只读）")
    parser.add_argument("--image", help="从本地游戏器材库截图识别")
    parser.add_argument("--capture", action="store_true", help="抓取当前《篮球少女》游戏窗口一帧识别")
    parser.add_argument("--commit", action="store_true", help="将识别结果融合写入 data/equip_pool.json")
    parser.add_argument("--authoritative", action="store_true", help="强制按完整核销模式写入（仅测试用）")
    args = parser.parse_args()

    if args.image:
        im = Image.open(args.image)
    elif args.capture:
        im = capture_game_frame()
        if im is None:
            print("❌ 未检测到可见的《篮球少女》游戏窗口或抓屏失败。")
            sys.exit(1)
    else:
        parser.print_help()
        sys.exit(0)

    t0 = time.perf_counter()
    out = scan_single_image_and_commit(
        im,
        authoritative_sweep=(True if args.authoritative else None),
        commit=args.commit,
    )
    dt_ms = (time.perf_counter() - t0) * 1000.0
    print(f"⏱️ 识别耗时: {dt_ms:.1f} ms | ok={out.get('ok')}")
    if not out.get("ok"):
        print("❌", out.get("error"))
        sys.exit(1)
    st = out["status"]
    print(f"📦 识别 SSR: {st['ssr_count']} 张 | 详情卡: {st['detail_count']} 张 | 触及SR边界: {st['reached_sr_boundary']} | 完整核销: {st['authoritative_sweep']}")
    for c in st["cards"]:
        print(f"   • {c['name']} ({c['cfg_id']}) Lv.{c['level']} · {c['break_level']}破{'(详情实锤)' if c['break_verified'] else '(推算)'} · {c['awake_level']}觉 [conf={c['confidence']:.3f}]")
    det = (out.get("frame") or {}).get("detail_card")
    if det:
        print(f"🔍 右侧详情: {det['name']} ({det['cfg_id']}) · {det['break_level']}破 · {det['awake_level']}觉 [conf={det['confidence']:.3f}]")
    if args.commit:
        print("💾 融合结果:", json.dumps(out.get("merge"), ensure_ascii=False))


if __name__ == "__main__":
    main()
