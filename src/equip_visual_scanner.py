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
import profile_store
from screen_capture import capture_game_frame, normalize_game_frame

_REPO_ROOT_DEFAULT_EQUIP_POOL = os.path.normcase(
    os.path.abspath(os.path.join(BASE_DIR, "data", "equip_pool.json"))
)


def _resolve_equip_pool_path(pool_file: Optional[str] = None, *, ensure_parent: bool = False) -> str:
    """动态解析器材池路径：显式参数 > 单测 monkeypatch 常量 > profile_store 当前账号路径。"""
    if pool_file:
        return str(pool_file)
    ea_mod = sys.modules.get("equipment_advisor")
    if ea_mod is not None:
        patched = getattr(ea_mod, "EQUIP_POOL_FILE", None)
        if patched and os.path.normcase(os.path.abspath(str(patched))) != _REPO_ROOT_DEFAULT_EQUIP_POOL:
            return str(patched)
    return profile_store.get_equip_pool_path(ensure_parent=ensure_parent)
from visual_primitives import (
    DIGIT_BITMAPS_12X16,
    compute_frame_signature,
    compute_raw_thumb_signature,
    count_gold_column_blobs,
    detect_border_dark_background,
    frames_similar,
    img_pixels,
    match_height_ui_scale,
    raw_thumbs_similar,
    segment_and_read_digits_12x16,
)

ICONS_DIR = os.path.join(BASE_DIR, "data", "hoopgirls", "equipment_icons")
GUIDE_DB_FILE = os.path.join(BASE_DIR, "data", "equipment_guide_db.json")

# ── 实机 1920×1080 归一化几何常量（基于真机器材库截图精确标定） ──
# 3 列卡盒左边界 rx（宽度 213/1920 = 0.1109，列间距 276/1920 = 0.14375）
GRID_COL_RX = (385.0 / 1920.0, 661.0 / 1920.0, 937.0 / 1920.0)
GRID_ROW_PITCH_RY = 346.0 / 1080.0
# 完整可见行的 LV 暗条 ry 范围（顶部不裁头，底部留足空档不撞 y≈0.86 的排序按钮；
# 实机 1920×1009 满屏滑到底时最底完整行位于 ry≈0.564，图标底边 0.775，故上限放宽至 0.625）
GRID_FULL_ROW_RY_MIN = 0.105
GRID_FULL_ROW_RY_MAX = 0.625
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

# ── 复用 visual_primitives 公共 12×16 点阵字模（保留模块级别名兼容既有测试） ──
_DIGIT_BITMAPS_12X16 = DIGIT_BITMAPS_12X16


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
                pxs = img_pixels(t)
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
        cpx = img_pixels(c)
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
    """委托 visual_primitives.match_height_ui_scale 计算器材库缩放比例与宽屏右锚定偏移。"""
    return match_height_ui_scale(w, h)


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
            if (r > 215 and g > 165 and b < 95) or (r > 210 and g > 160 and b < 135 and (r - b) > 75):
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
    y1 = min(h, int(round(min(y_lv + 312 * sy, 0.858 * h))))
    return count_gold_column_blobs(
        img,
        x0,
        y0,
        x1,
        y1,
        pixel_pred=lambda r, g, b: r > 200 and g > 140 and b < 130 and (r - b) > 90,
        min_col_height=max(5, int(round(11 * sy))),
        max_gap=max(3, int(round(6 * sx))),
        min_blob_width=max(2, int(round(5 * sx))),
        max_count=3,
    )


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
    digits, _ = segment_and_read_digits_12x16(
        mask,
        col_counts,
        min_col=max(2, int(round(4.5 * sy))),
        max_gap=max(1, int(round(1.5 * sx))),
        min_dw=max(3, int(round(5 * sx))),
        min_dh=max(8, int(round(14 * sy))),
        min_score=0.45,
        include_variants=False,
        binarize_input=True,
    )
    if not digits or len(digits) > 2:
        return None
    val = int(digits)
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
    return compute_frame_signature(img)


def _compute_raw_thumb_sig(img) -> Optional[tuple[int, int, bytes]]:
    """对原始未归一化帧做超低成本 48×27 最近邻灰度采样签名（<0.15ms）。"""
    return compute_raw_thumb_signature(img)


def _raw_thumbs_similar(
    sig_a: Optional[tuple[int, int, bytes]],
    sig_b: Optional[tuple[int, int, bytes]],
    threshold: float = 0.8,
    max_cell_diff: int = 5,
) -> bool:
    return raw_thumbs_similar(sig_a, sig_b, threshold=threshold, max_cell_diff=max_cell_diff)


def _frames_similar(sig_a: Optional[bytes], sig_b: bytes, threshold: float = 2.2) -> bool:
    return frames_similar(sig_a, sig_b, threshold=threshold)


def _make_width_matched_16_9_canvas(img):
    """
    将“按宽度缩放并垂直居中裁切”的无黑边微宽屏窗口画面（如 2560×1372 = 2560×1440 上下各裁 34px，
    或 1920×1012 等 16:9 屏幕去系统顶栏/任务栏窗口）还原为标准 16:9 画布。
    上下留白以首尾行边缘延拓，避免在接缝处制造伪深色横线干扰 `-LV-` 投影。
    """
    if Image is None or img is None:
        return None
    w, h = img.size
    if w <= 0 or h <= 0:
        return None
    h169 = int(round(w * 9.0 / 16.0))
    pad_total = h169 - h
    if pad_total < 4:
        return None
    pad_top = pad_total // 2
    pad_bottom = pad_total - pad_top
    canvas = Image.new("RGB", (w, h169))
    rgb = img.convert("RGB")
    canvas.paste(rgb, (0, pad_top))
    if pad_top > 0:
        top_strip = rgb.crop((0, 0, w, 1)).resize((w, pad_top))
        canvas.paste(top_strip, (0, 0))
    if pad_bottom > 0:
        bot_strip = rgb.crop((0, h - 1, w, h)).resize((w, pad_bottom))
        canvas.paste(bot_strip, (0, pad_top + h))
    return canvas


def _equip_frame_quality(res: dict) -> float:
    """对单次器材库帧识别结果打分，用于宽屏下在“居中裁切 16:9”与“Match-Height 展开”模型间择优。"""
    if not res or not res.get("valid"):
        return 0.0
    cards = res.get("grid_cards") or []
    score = 0.0
    for c in cards:
        score += float(c.get("confidence") or 0.0) * 1.2
        if c.get("level") is not None:
            score += 0.6
        if c.get("banner_rarity") in ("SSR", "SR", "R") and c.get("banner_rarity") == c.get("rarity"):
            score += 0.4
    det = res.get("detail_card")
    if isinstance(det, dict):
        score += float(det.get("confidence") or 0.0) * 1.5
    return score


def _scan_equipment_frame_once(norm_img, m: EquipIconMatcher) -> dict:
    """在已确定坐标系的画布上执行单次器材库识别与强视觉界面门禁校验。"""
    w, h = norm_img.size
    sx, sy, _ = _ui_scale(w, h)

    col0_x, all_row_ys = _detect_grid_layout(norm_img)
    full_row_ys = [y for y in all_row_ys if GRID_FULL_ROW_RY_MIN <= (y / float(h)) <= GRID_FULL_ROW_RY_MAX]
    has_partial_bottom = any((y / float(h)) > GRID_FULL_ROW_RY_MAX for y in all_row_ys)

    grid_cards: list[dict] = []
    reached_sr_boundary = False
    sr_cards_in_frame = 0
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
            lv = _read_grid_lv_number(norm_img, cx, y_lv)
            if not matched:
                # 仅当同时识别出合法等级与 SR/R 品质色带时才认定为真 SR/R 边界，防止大厅/扭蛋背景误触
                if banner_rarity in ("SR", "R") and lv is not None:
                    reached_sr_boundary = True
                    sr_cards_in_frame += 1
                continue

            matched_rarity = str(matched.get("rarity") or "").upper()
            # 顶栏色带与模板品质强冲突（例如蓝底 R 误匹配成 SSR/SR）视为非器材库伪匹配直接丢弃
            if banner_rarity in ("SSR", "SR", "R") and matched_rarity in ("SSR", "SR", "R") and banner_rarity != matched_rarity:
                continue
            # 既无明确品质色带又读不出任何等级数字的噪点框直接丢弃（拦截大厅地板/扭蛋背景假阳性）
            if banner_rarity == "UNKNOWN" and lv is None:
                continue

            rarity = matched_rarity or banner_rarity
            if rarity in ("SR", "R") or banner_rarity in ("SR", "R"):
                reached_sr_boundary = True
                sr_cards_in_frame += 1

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

    # 强视觉界面门禁：真实器材库必然至少存在 1 张可确认的网格卡片（含有效等级，或色带自洽且右侧详情同屏）
    strong_grid_cards = [
        c for c in grid_cards
        if c.get("level") is not None
        or (
            detail_card is not None
            and c.get("banner_rarity") in ("SSR", "SR", "R")
            and c.get("banner_rarity") == c.get("rarity")
        )
    ]
    valid = bool(strong_grid_cards)
    if not valid:
        return {
            "valid": False,
            "grid_cards": [],
            "detail_card": None,
            "reached_sr_boundary": False,
            "sr_cards_in_frame": 0,
            "has_partial_bottom_row": False,
            "row_count": 0,
        }

    return {
        "valid": True,
        "grid_cards": grid_cards,
        "detail_card": detail_card,
        "reached_sr_boundary": reached_sr_boundary,
        "sr_cards_in_frame": sr_cards_in_frame,
        "has_partial_bottom_row": has_partial_bottom,
        "row_count": len(full_row_ys),
    }


def scan_equipment_frame(img, matcher: Optional[EquipIconMatcher] = None) -> dict:
    """
    识别单帧器材库（`equipment_main_view`）画面。
    输入可为任意比例 PIL.Image（内部自动归一化至 16:9 有效内容盒，并自适应
    “窗口去顶栏宽屏居中裁切”与“21:9 Match-Height 展开”两种布局）。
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
            "sr_cards_in_frame": 0,
            "has_partial_bottom_row": False,
            "row_count": 0,
        }
    norm_img = normalize_game_frame(img)
    w, h = norm_img.size
    m = matcher or get_default_matcher()
    m.ensure_loaded()

    w_ref_16_9 = h * (16.0 / 9.0)
    aspect = w / float(h) if h > 0 else 16.0 / 9.0
    # 无黑边微宽屏窗口（如 2560×1372 / 1920×1012）：优先尝试按宽度缩放居中恢复的 16:9 坐标系
    if w > w_ref_16_9 * 1.012 and aspect <= 2.15:
        canvas_16_9 = _make_width_matched_16_9_canvas(norm_img)
        if canvas_16_9 is not None:
            res_w = _scan_equipment_frame_once(canvas_16_9, m)
            cards_w = res_w.get("grid_cards") or []
            det_w = res_w.get("detail_card")
            lv_ok_cnt = sum(1 for c in cards_w if c.get("level") is not None)
            avg_conf = (sum(float(c.get("confidence") or 0.0) for c in cards_w) / len(cards_w)) if cards_w else 0.0
            if res_w.get("valid") and (
                (lv_ok_cnt >= 2 and avg_conf >= 0.68)
                or (isinstance(det_w, dict) and float(det_w.get("confidence") or 0.0) >= 0.85 and bool(cards_w))
            ):
                return res_w
            res_h = _scan_equipment_frame_once(norm_img, m)
            return res_w if _equip_frame_quality(res_w) >= _equip_frame_quality(res_h) else res_h

    return _scan_equipment_frame_once(norm_img, m)


class EquipVisualScanSession:
    """
    器材库无感跟拍多帧聚合会话：
    - 持续接收玩家翻看器材库时的只读帧；
    - 累积去重所有自有 SSR（以及右侧点开的精确 break_level 详情）；
    - 当遇到 SR/R 边界或全库 ≤ 6 张一屏收齐时自动判定 `authoritative_sweep = True`；
    - 调用 `commit_to_pool()` 将结果按三层真值融合规则落盘至 `data/equip_pool.json`。
    """

    def __init__(self, matcher: Optional[EquipIconMatcher] = None, *, boundary_confirm_frames: int = 1):
        self.matcher = matcher or get_default_matcher()
        self.boundary_confirm_frames = max(1, int(boundary_confirm_frames or 1))
        self.started_at = time.time()
        self.frames_processed = 0
        self.frames_skipped = 0
        self.last_sig: Optional[bytes] = None
        self._last_raw_sig: Optional[tuple[int, int, bytes]] = None
        # cfg_id -> best observed dict
        self.ssr_cards: dict[int, dict] = {}
        self.detail_updates: dict[int, dict] = {}
        self.reached_sr_boundary = False
        self.single_screen_complete = False
        self.ever_saw_partial_bottom = False
        self._sr_boundary_hits = 0
        self._single_screen_hits = 0
        self.committed_sweep = False

    def feed_image(self, img, *, force: bool = False) -> dict:
        if img is None:
            return {"processed": False, "changed": False}
        pending_confirm = (
            (0 < self._sr_boundary_hits < self.boundary_confirm_frames and not self.reached_sr_boundary)
            or (0 < self._single_screen_hits < self.boundary_confirm_frames and not self.single_screen_complete)
        )
        raw_sig = _compute_raw_thumb_sig(img)
        if not force and not pending_confirm and _raw_thumbs_similar(self._last_raw_sig, raw_sig):
            self.frames_skipped += 1
            return {"processed": False, "changed": False, "skipped": True}
        norm = normalize_game_frame(img)
        sig = _compute_frame_signature(norm)
        if not force and not pending_confirm and _frames_similar(self.last_sig, sig):
            self._last_raw_sig = raw_sig
            self.frames_skipped += 1
            return {"processed": False, "changed": False, "skipped": True}
        self._last_raw_sig = raw_sig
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
            elif float(det.get("confidence") or 0.0) >= DETAIL_MATCH_MIN_SCORE:
                # 右侧详情面板已高置信命中自有 SSR（如网格位恰被选中框遮挡或滚出底边）时一并补录，避免漏计
                self.ssr_cards[cid] = {
                    "cfg_id": cid,
                    "name": det["name"],
                    "level": min(50, 30 + br * 5),
                    "level_detected": False,
                    "awake_level": aw,
                    "break_level": br,
                    "break_verified": True,
                    "confidence": float(det.get("confidence") or 0.0),
                    "hits": 1,
                }
                changed = True

        if res.get("has_partial_bottom_row"):
            self.ever_saw_partial_bottom = True
            self.single_screen_complete = False
            self._single_screen_hits = 0

        if len(self.ssr_cards) >= 6:
            self.single_screen_complete = False
            self._single_screen_hits = 0

        if res.get("reached_sr_boundary"):
            self._sr_boundary_hits += 1
            if self._sr_boundary_hits >= self.boundary_confirm_frames:
                if not self.reached_sr_boundary:
                    changed = True
                self.reached_sr_boundary = True
        else:
            self._sr_boundary_hits = 0
            if (
                ssr_in_frame > 0
                and len(self.ssr_cards) < 6
                and not self.ever_saw_partial_bottom
                and not res.get("has_partial_bottom_row")
            ):
                # 全账号 SSR 不满一屏（<6 张）且从未出现底部残卡，经确认后视为一屏完整
                self._single_screen_hits += 1
                if self._single_screen_hits >= self.boundary_confirm_frames:
                    if not self.single_screen_complete:
                        changed = True
                    self.single_screen_complete = True
            else:
                self._single_screen_hits = 0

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
        eff_pool_file = _resolve_equip_pool_path(pool_file, ensure_parent=True)
        result = equipment_advisor.merge_visual_equip_scan(
            scanned_cards=list(self.ssr_cards.values()),
            detail_updates=list(self.detail_updates.values()),
            authoritative_sweep=auth,
            pool_file=eff_pool_file,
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
    dark_bg = detect_border_dark_background(rgb)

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

    digits, _ = segment_and_read_digits_12x16(
        mask,
        col_counts,
        min_col=max(2, int(round(sh * 0.18))),
        max_gap=max(1, int(round(sw * 0.015))),
        min_dw=max(3, int(round(sw * 0.03))),
        min_dh=max(6, int(round(sh * 0.30))),
        min_score=0.45,
        include_variants=False,
        binarize_input=True,
    )
    if not digits:
        return None
    # 兼容前导 "LV." 误入杂质时仅取末尾 1~2 位数字
    tail = digits[-2:]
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
    return count_gold_column_blobs(
        rgb,
        0,
        0,
        sw,
        sh,
        pixel_pred=lambda r, g, b: r > 220 and g > 165 and b < 95 and (r - b) > 120,
        min_col_height=max(2, int(round(sh * 0.25))),
        max_gap=max(2, int(round(sw * 0.04))),
        min_blob_width=max(2, int(round(sw * 0.04))),
        max_count=3,
    )


def _detect_support_break_pips(pip_crop) -> int:
    """检测借卡卡片 4 枚突破金点/菱形数量 (0~4)。"""
    if pip_crop is None:
        return 0
    rgb = pip_crop.convert("RGB")
    sw, sh = rgb.size
    if sw < 16 or sh < 6:
        return 0
    return count_gold_column_blobs(
        rgb,
        0,
        0,
        sw,
        sh,
        pixel_pred=lambda r, g, b: r > 205 and g > 150 and b < 90 and (r - b) > 105,
        min_col_height=max(2, int(round(sh * 0.22))),
        max_gap=max(2, int(round(sw * 0.03))),
        min_blob_width=max(2, int(round(sw * 0.03))),
        max_count=4,
    )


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
            g_vals = img_pixels(gray_small)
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
        self._last_raw_sig: Optional[tuple[int, int, bytes]] = None
        # (cfg_id, lender_name) -> best observed entry
        self.lender_items: dict[tuple[int, str], dict] = {}

    def feed_image(self, img, *, force: bool = False) -> dict:
        if img is None:
            return {"processed": False, "changed": False, "valid": False}
        raw_sig = _compute_raw_thumb_sig(img)
        if not force and _raw_thumbs_similar(self._last_raw_sig, raw_sig):
            self.frames_skipped += 1
            return {"processed": False, "changed": False, "skipped": True}
        norm = normalize_game_frame(img)
        sig = _compute_frame_signature(norm)
        if not force and _frames_similar(self.last_sig, sig):
            self._last_raw_sig = raw_sig
            self.frames_skipped += 1
            return {"processed": False, "changed": False, "skipped": True}
        self._last_raw_sig = raw_sig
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

        eff_pool_file = _resolve_equip_pool_path(pool_file, ensure_parent=True)
        return equipment_advisor.merge_visual_borrow_lenders(
            list(self.lender_items.values()),
            pool_file=eff_pool_file,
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
