#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
roster_visual_scanner.py — LQSNCoach 注册球员列表无感滚屏跟拍引擎（100% 外部只读）

核心能力：
  1. 跨分辨率 1920×1080 逻辑坐标系归一（支持 16:9 与宽屏 `match_height_ui_scale`），
     并自动兼容含顶部系统桌面栏的整屏截图；
  2. 白色货架板一维特征动态锁定当前可见卡片行，自动跳过顶部/底部半截残卡；
  3. 单卡全要素识别：
     - 左上评价分（局部 OCR 优先 + 12×16 点阵数字零 OCR 兜底）+ 段位主裁/徽章复核；
     - 右上单/双位置胶囊与复合位置（摇摆人等）；
     - 右下流派圆标（全能/技巧/速度/力量/球商 HSV 精确分类）；
     - 底部红胶囊 `in_team`（❗编队中）纯色极速判定 + 右侧红心锁定检测；
     - 头像融合匹配 `RosterAvatarMatcher`（内切圆掩码 NCC + 上半脸发色 HSV +
       流派强约束 + 原生位置加权 + 层 2 战报/日志 `(score, style)` 精确消歧）；
  4. 多档停扫状态机 `RosterVisualScanSession`：
     - 置顶区（`in_team=True`）正常收录且一律豁免停扫与逆序判定；
     - 非编队区按 `cutoff_tier` / `min_score` 降序核销，连续 2 帧露出低于门槛卡
       或几何触底即自动亮绿完工并执行 `authoritative_sweep=True` 核销；
     - 检测 `筛选 ON` / `升序` / 非编队区明显逆序（`mixed_order`）或跳滚漏屏，
       自动保护历史库绝不误删老卡。
"""

from __future__ import annotations

import argparse
import glob
import json
import math
import os
import re
import time
from typing import Any, Callable, Optional

try:
    from PIL import Image
except ImportError:
    Image = None  # type: ignore

try:
    import numpy as np
except ImportError:
    np = None  # type: ignore

import hud_badges as hb
import local_ocr as locr
import note_card_parser as ncp
import note_scan_session as nss
import profile_store
import roster_pool as rp
import screen_capture as sc
import visual_primitives as vp

SRC_DIR = os.path.dirname(os.path.abspath(__file__))
BASE_DIR = os.path.dirname(SRC_DIR)
HEADS_DIR = os.path.join(BASE_DIR, "data", "hoopgirls", "heads")
_REPO_ROOT_DEFAULT_ROSTER_POOL = os.path.normcase(
    os.path.abspath(os.path.join(BASE_DIR, "data", "roster_pool.json"))
)


def _resolve_roster_pool_path(pool_path: Optional[str] = None, *, ensure_parent: bool = False) -> str:
    """动态解析注册球员库路径：显式参数 > 单测 monkeypatch 常量 > profile_store 当前账号路径。"""
    if pool_path:
        return str(pool_path)
    patched = getattr(rp, "ROSTER_POOL_PATH", None)
    if patched and os.path.normcase(os.path.abspath(str(patched))) != _REPO_ROOT_DEFAULT_ROSTER_POOL:
        return str(patched)
    return profile_store.get_roster_pool_path(ensure_parent=ensure_parent)

# 标准 1920×1080 逻辑坐标常量（2026-12-08 实机标定）
LIST_COL_CX_1080: tuple[float, float, float, float] = (514.3, 845.5, 1176.7, 1507.9)
LIST_ROW_STEP_1080: float = 337.5
LIST_CARD_RADIUS_1080: float = 114.0
LIST_SHELF_OFFSET_Y_1080: float = 167.2  # shelf_bot_y - card_cy
LIST_VIEWPORT_Y0_1080: float = 86.0
LIST_VIEWPORT_Y1_1080: float = 885.0
LIST_COMPLETE_CY_MIN_1080: float = 148.0
LIST_COMPLETE_CY_MAX_1080: float = 705.0

# 位置中文词表（用于 OCR 结果闭集抽取）
_POS_WORDS: tuple[str, ...] = (
    "摇摆人", "双能卫", "全能锋", "控球后卫", "得分后卫", "小前锋", "大前锋",
    "控卫", "分卫", "小前", "大前", "中锋", "后场", "锋卫", "锋线", "内线",
)

# ---------------------------------------------------------------------------
# 通用颜色与图像坐标工具
# ---------------------------------------------------------------------------

def _rgb_to_hsv_scalar(r: float, g: float, b: float) -> tuple[float, float, float]:
    rf, gf, bf = r / 255.0, g / 255.0, b / 255.0
    mx = max(rf, gf, bf)
    mn = min(rf, gf, bf)
    df = mx - mn
    if df <= 1e-6:
        h = 0.0
    elif mx == rf:
        h = (60.0 * ((gf - bf) / df) + 360.0) % 360.0
    elif mx == gf:
        h = (60.0 * ((bf - rf) / df) + 120.0) % 360.0
    else:
        h = (60.0 * ((rf - gf) / df) + 240.0) % 360.0
    s = (df / mx) if mx > 1e-6 else 0.0
    return h, s, mx


def strip_desktop_top_chrome(img: Any) -> Any:
    """
    剥离 Linux/桌面整屏截图顶部的系统状态栏 + 窗口标题栏（通常 24~72px 灰白/深灰条）。
    若是正常游戏 PrintWindow 客户区抓图（顶部已是高饱和游戏青蓝背景或暗蓝遮罩），原样返回。
    """
    if Image is None or img is None:
        return img
    rgb = img.convert("RGB")
    w, h = rgb.size
    if w < 640 or h < 360:
        return rgb

    # 先让 screen_capture 处理 Windows 标题栏/纯黑边
    norm = sc.normalize_game_frame(rgb)
    w, h = norm.size

    # 检查顶部 0..80px 是否存在水平低饱和系统栏 -> 游戏界面跳变
    max_scan_y = min(84, int(h * 0.08))
    if max_scan_y < 16:
        return norm

    sample_xs = [int(w * f) for f in (0.20, 0.40, 0.60, 0.80)]

    def row_stats(y: int) -> tuple[float, float, float, float]:
        sats, vals, bs, rs = [], [], [], []
        for x in sample_xs:
            r, g, b = norm.getpixel((x, y))
            _, sv, vv = _rgb_to_hsv_scalar(r, g, b)
            sats.append(sv)
            vals.append(vv)
            bs.append(b)
            rs.append(r)
        n = len(sample_xs)
        return sum(sats) / n, sum(vals) / n, sum(bs) / n, sum(rs) / n

    top_sat, top_val, top_b, top_r = row_stats(10)
    is_light_chrome = (top_sat <= 0.16 and abs(top_b - top_r) <= 28)
    is_dark_chrome = (top_val <= 0.32 and abs(top_b - top_r) <= 14)
    # 桌面顶栏特征：浅色低饱和灰/米栏 或 暗黑模式深灰窗口标题栏（如 COSMIC/Win11 深色栏）
    if not (is_light_chrome or is_dark_chrome):
        return norm

    # 寻找从顶栏进入游戏画布的边界行
    cut_y = 0
    for y in range(18, max_scan_y):
        sat, val, avg_b, avg_r = row_stats(y)
        if is_light_chrome:
            entered = (sat >= 0.20 and (avg_b - avg_r >= 18))
        else:
            entered = ((val >= top_val + 0.14) and (avg_b - avg_r >= 12))
        if entered:
            # 确认连续 4 行均为游戏画面
            ok_cont = True
            for dy in range(1, 5):
                if y + dy >= h:
                    ok_cont = False
                    break
                s2, v2, b2, r2 = row_stats(y + dy)
                if is_light_chrome:
                    if s2 < 0.18 or (b2 - r2 < 14):
                        ok_cont = False
                        break
                else:
                    if v2 < top_val + 0.12 or (b2 - r2 < 10):
                        ok_cont = False
                        break
            if ok_cont:
                cut_y = y
                break
    if 20 <= cut_y <= max_scan_y:
        return norm.crop((0, cut_y, w, h))
    return norm


class FrameGeometry:
    """将任意分辨率游戏客户区与标准 1920×1080 逻辑画布双向映射。"""

    def __init__(self, width: int, height: int):
        self.w = max(1, int(width))
        self.h = max(1, int(height))
        sx, sy, extra = vp.match_height_ui_scale(self.w, self.h)
        self.scale = sy if sy > 0 else (self.h / 1080.0)
        # match_height_ui_scale 返回双侧合计额外宽度，左右居中偏移为 extra / 2
        self.extra_x = float(extra) * 0.5

    def x_px(self, x_1080: float) -> int:
        return int(round(self.extra_x + float(x_1080) * self.scale))

    def y_px(self, y_1080: float) -> int:
        return int(round(float(y_1080) * self.scale))

    def d_px(self, dist_1080: float) -> int:
        return max(1, int(round(float(dist_1080) * self.scale)))

    def crop_1080(self, img: Any, x0: float, y0: float, x1: float, y1: float) -> Any:
        px0 = max(0, min(self.w - 1, self.x_px(x0)))
        py0 = max(0, min(self.h - 1, self.y_px(y0)))
        px1 = max(px0 + 1, min(self.w, self.x_px(x1)))
        py1 = max(py0 + 1, min(self.h, self.y_px(y1)))
        return img.crop((px0, py0, px1, py1))


def load_and_prepare_frame(frame_or_path: Any) -> tuple[Any, FrameGeometry]:
    """统一加载图像/路径并剥离系统栏，返回 `(rgb_img, FrameGeometry)`。"""
    if Image is None:
        raise RuntimeError("Pillow is required for roster visual scanning")
    if isinstance(frame_or_path, str):
        with Image.open(frame_or_path) as im:
            raw = im.convert("RGB")
    else:
        raw = frame_or_path.convert("RGB")
    clean = strip_desktop_top_chrome(raw)
    return clean, FrameGeometry(clean.size[0], clean.size[1])


# ---------------------------------------------------------------------------
# 列表页特征检测：页签判定、货架行定位、流派/编队中/锁定/数字/头像识别
# ---------------------------------------------------------------------------

def detect_roster_list_shelf_rows(img: Any, geo: FrameGeometry) -> list[float]:
    """
    检测当前帧中所有白色货架板下沿 `shelf_bot_y`（1080 逻辑坐标），
    再换算为对应卡片圆心 `cy_1080 = shelf_bot_y - LIST_SHELF_OFFSET_Y_1080`。
    仅返回完整露出的卡片行（自动排除顶部/底部半截残卡）。
    """
    x0 = max(0, min(geo.w - 2, geo.x_px(360)))
    x1 = max(x0 + 2, min(geo.w, geo.x_px(1620)))
    y_start = max(0, geo.y_px(70))
    y_end = min(geo.h, geo.y_px(880))
    if y_end <= y_start + 10:
        return []

    band = img.crop((x0, y_start, x1, y_end))
    bw, bh = band.size
    ratios: list[float] = []

    if np is not None:
        arr = np.array(band, dtype=np.uint8)
        white_mask = (arr[:, :, 0] > 230) & (arr[:, :, 1] > 238) & (arr[:, :, 2] > 244)
        ratios = [float(v) for v in white_mask.mean(axis=1)]
    else:
        px = vp.img_pixels(band)
        step = max(1, bw // 160)
        for row_i in range(bh):
            base = row_i * bw
            hits = 0
            cnt = 0
            for col_i in range(0, bw, step):
                r, g, b = px[base + col_i]
                cnt += 1
                if r > 230 and g > 238 and b > 244:
                    hits += 1
            ratios.append(hits / max(1, cnt))

    min_run_px = max(3, geo.d_px(4.0))
    shelf_bots_1080: list[float] = []
    in_run = False
    run_start = 0
    for idx, r_val in enumerate(ratios):
        if r_val >= 0.52 and not in_run:
            in_run = True
            run_start = idx
        elif r_val < 0.52 and in_run:
            in_run = False
            if idx - run_start >= min_run_px:
                bot_y_1080 = (y_start + idx) / geo.scale
                shelf_bots_1080.append(bot_y_1080)
    if in_run and (len(ratios) - run_start) >= min_run_px:
        shelf_bots_1080.append((y_start + len(ratios)) / geo.scale)

    # 合并过近的碎片白带（间距 < 180px 取靠下者，因货架上表面可能分成两条高光带）
    merged_bots: list[float] = []
    for yb in shelf_bots_1080:
        if merged_bots and abs(yb - merged_bots[-1]) < 180.0:
            merged_bots[-1] = yb
        else:
            merged_bots.append(yb)

    # 换算圆心并仅保留完整露出行
    row_cys: list[float] = []
    for yb in merged_bots:
        cy = yb - LIST_SHELF_OFFSET_Y_1080
        if LIST_COMPLETE_CY_MIN_1080 <= cy <= LIST_COMPLETE_CY_MAX_1080:
            row_cys.append(round(cy, 2))
    return row_cys


def is_card_slot_occupied(img: Any, geo: FrameGeometry, cx_1080: float, cy_1080: float) -> bool:
    """快速判断 `(cx_1080, cy_1080)` 槽位是否存在球员卡片（而非纯天蓝背景）。"""
    patch = geo.crop_1080(img, cx_1080 - 65, cy_1080 - 65, cx_1080 + 65, cy_1080 + 65)
    small = patch.resize((24, 24))
    px = vp.img_pixels(small)
    if not px:
        return False
    # 纯背景是柔和青蓝渐变（R in 140..225, G in 220..250, B in 242..255，几乎无暗部）
    non_sky = 0
    for r, g, b in px:
        if not (130 <= r <= 230 and 212 <= g <= 255 and b >= 238 and b >= r + 15):
            non_sky += 1
    return (non_sky / len(px)) >= 0.25


def classify_card_style_icon(img: Any, geo: FrameGeometry, cx_1080: float, cy_1080: float) -> str:
    """读取列表卡片右下角流派圆标的 HSV 中位色相，返回 `全能/技巧/速度/力量/球商` 或空串。"""
    # 2026-12-08 实测偏移：相对圆心 (+75.0, +82.0) 半径 17px
    sx = cx_1080 + 75.0
    sy = cy_1080 + 82.0
    patch = geo.crop_1080(img, sx - 17, sy - 17, sx + 17, sy + 17)
    small = patch.resize((20, 20))
    hues: list[float] = []
    for r, g, b in vp.img_pixels(small):
        h_val, s_val, v_val = _rgb_to_hsv_scalar(r, g, b)
        if s_val > 0.35 and v_val > 0.35:
            hues.append(h_val)
    if len(hues) < 12:
        return ""
    # 红色跨越 0/360 度，用单位圆平均角或分桶计数避免中位数错乱
    red_cnt = sum(1 for hv in hues if hv >= 330.0 or hv <= 20.0)
    if red_cnt >= len(hues) * 0.45:
        return "力量"
    hues.sort()
    mh = hues[len(hues) // 2]
    if 22.0 <= mh <= 62.0:
        return "全能"
    if 95.0 <= mh <= 165.0:
        return "技巧"
    if 170.0 <= mh <= 232.0:
        return "速度"
    if 245.0 <= mh <= 318.0:
        return "球商"
    return ""


def detect_card_in_team(img: Any, geo: FrameGeometry, cx_1080: float, cy_1080: float) -> bool:
    """检测列表卡片底部的红底白字「❗编队中」胶囊（纯像素极速判定，零 OCR 依赖）。"""
    # 红胶囊位于圆心下方 y in [cy + 124, cy + 162], x in [cx - 70, cx + 70]
    patch = geo.crop_1080(img, cx_1080 - 70, cy_1080 + 124, cx_1080 + 70, cy_1080 + 162)
    small = patch.resize((28, 10))
    px = vp.img_pixels(small)
    if not px:
        return False
    red_px = sum(1 for r, g, b in px if r >= 195 and g <= 115 and b <= 115 and (r - g) >= 85)
    return (red_px / len(px)) >= 0.22


def detect_card_locked_heart(img: Any, geo: FrameGeometry, cx_1080: float, cy_1080: float) -> bool:
    """检测卡片右侧的粉红爱心收藏/锁定标记。"""
    patch = geo.crop_1080(img, cx_1080 + 92, cy_1080 + 6, cx_1080 + 128, cy_1080 + 44)
    small = patch.resize((16, 16))
    px = vp.img_pixels(small)
    if not px:
        return False
    pink_px = sum(1 for r, g, b in px if r >= 210 and 65 <= g <= 145 and 85 <= b <= 165 and (r - g) >= 75)
    return (pink_px / len(px)) >= 0.14


def detect_badge_tier_hint(img: Any, geo: FrameGeometry, cx_1080: float, cy_1080: float) -> str:
    """
    辅助复核左上角段位徽章颜色/高亮（仅调试参考，段位主裁一律以 `infer_tier_from_score` 为准）：
      - 紫红/彩紫徽章 -> `SSS` / `SSS+`
      - 橙红深饱和徽章 -> `SS` / `SS+`（红星金盾 `★A+` 以上亦含高饱和红星像素）
      - 金黄偏黄徽章 -> `S` / `S+`
    """
    patch = geo.crop_1080(img, cx_1080 - 152, cy_1080 - 122, cx_1080 - 74, cy_1080 - 52)
    small = patch.resize((20, 18))
    purples = 0
    oranges = 0
    yellows = 0
    total_sat = 0
    for r, g, b in vp.img_pixels(small):
        hv, sv, vv = _rgb_to_hsv_scalar(r, g, b)
        if sv > 0.35 and vv > 0.35:
            total_sat += 1
            if 255.0 <= hv <= 335.0:
                purples += 1
            elif hv <= 26.0 or hv >= 345.0:
                oranges += 1
            elif 34.0 <= hv <= 62.0:
                yellows += 1
    if total_sat < 10:
        return ""
    if purples >= total_sat * 0.25:
        return "SSS"
    if oranges >= total_sat * 0.25:
        return "SS"
    if yellows >= total_sat * 0.35:
        return "S"
    return ""


def _read_score_via_bitmap_fallback(crop_img: Any) -> int:
    """零 OCR 兜底：提取橙描边白字评价分的亮白前景掩码并用 12×16 点阵识别。"""
    if Image is None or crop_img is None:
        return 0
    rgb = crop_img.convert("RGB")
    w, h = rgb.size
    if w < 12 or h < 8:
        return 0
    # 放大到高度 32px 便于笔划分段
    scale = 32.0 / float(h)
    nw = max(16, int(round(w * scale)))
    nh = 32
    resized = rgb.resize((nw, nh), getattr(getattr(Image, "Resampling", Image), "BILINEAR", 2))
    mask = Image.new("L", (nw, nh), 0)
    mpx = mask.load()
    rpx = resized.load()
    col_counts = [0] * nw
    for y in range(nh):
        for x in range(nw):
            r, g, b = rpx[x, y]
            # 评价分数字本体为纯白/极淡暖白，周围紧贴深橙描边
            if r >= 225 and g >= 218 and b >= 205:
                mpx[x, y] = 255
                col_counts[x] += 1
    digits_s, avg_sc = vp.segment_and_read_digits_12x16(
        mask,
        col_counts,
        min_col=2,
        max_gap=1,
        min_dw=3,
        min_dh=10,
        min_score=0.45,
        include_variants=True,
    )
    if digits_s and digits_s.isdigit() and avg_sc >= 0.48:
        val = int(digits_s)
        if 1500 <= val <= 35000:
            return val
    return 0


def read_card_score(
    img: Any,
    geo: FrameGeometry,
    cx_1080: float,
    cy_1080: float,
    *,
    ocr_engine: Optional[locr.LocalOcrEngine] = None,
) -> int:
    """读取列表卡片左上角的评价分（4～5 位整数）。优先单行直跑 OCR（~10ms），失败再回退放大多行与点阵。"""
    # 2026-12-08 实测评价分区域：相对圆心 x in [-168, -28], y in [-52, +8]
    crop = geo.crop_1080(img, cx_1080 - 188, cy_1080 - 66, cx_1080 - 18, cy_1080 + 16)
    eng = ocr_engine
    if eng is not None:
        # 1) 快路径：单行直跑识别器（use_det=False，约 9ms，较 2x 多行检测快 25×）
        res_fast = eng.recognize_text(crop, single_line=True)
        if res_fast.get("ok"):
            txt_fast = " ".join(res_fast.get("lines") or [str(res_fast.get("text") or "")])
            for n_str in re.findall(r"\d{4,5}", re.sub(r"[,]+", "", txt_fast)):
                val = int(n_str)
                if 1500 <= val <= 35000:
                    return val
        # 2) 兜底：2× 放大完整检测+识别
        cw, ch = crop.size
        up = crop.resize((cw * 2, ch * 2), getattr(getattr(Image, "Resampling", Image), "BICUBIC", 3))
        res = eng.recognize_text(up, single_line=False)
        if res.get("ok"):
            txt = " ".join(res.get("lines") or [str(res.get("text") or "")])
            nums = re.findall(r"\d{4,5}", re.sub(r"[,]+", "", txt))
            for n_str in nums:
                val = int(n_str)
                if 1500 <= val <= 35000:
                    return val
    return _read_score_via_bitmap_fallback(crop)


def _has_second_position_pill(img: Any, geo: FrameGeometry, cx_1080: float, cy_1080: float) -> bool:
    """纯像素快筛（<0.1ms）：判定卡片右上第二行是否存在双位置胶囊，避免空背景触发 240ms OCR 检测回退。"""
    outer = geo.crop_1080(img, cx_1080 + 88, cy_1080 - 58, cx_1080 + 132, cy_1080 - 16)
    if np is not None:
        arr = np.asarray(outer, dtype=np.uint8)
        if arr.size == 0:
            return False
        r = arr[:, :, 0].astype(np.int16)
        g = arr[:, :, 1].astype(np.int16)
        b = arr[:, :, 2].astype(np.int16)
        v_max = np.maximum(np.maximum(r, g), b)
        dark_ratio = float((v_max < 175).mean())
        sky_ratio = float(((r >= 135) & (g >= 205) & (b >= 230) & (b >= r + 10)).mean())
        return dark_ratio >= 0.05 and sky_ratio < 0.40
    px = vp.img_pixels(outer.resize((16, 16)))
    if not px:
        return False
    dark_cnt = 0
    sky_cnt = 0
    for r_v, g_v, b_v in px:
        if max(r_v, g_v, b_v) < 175:
            dark_cnt += 1
        if r_v >= 135 and g_v >= 205 and b_v >= 230 and b_v >= r_v + 10:
            sky_cnt += 1
    n = len(px)
    return (dark_cnt / n) >= 0.05 and (sky_cnt / n) < 0.40


def read_card_positions(
    img: Any,
    geo: FrameGeometry,
    cx_1080: float,
    cy_1080: float,
    *,
    ocr_engine: Optional[locr.LocalOcrEngine] = None,
) -> list[str]:
    """读取列表卡片右上角单/双位置胶囊或复合位置（如 `中锋`、`控卫+小前`、`摇摆人`）。"""
    if ocr_engine is None:
        return []
    # 快路径：拆出第一行主位置胶囊（单行直跑 ~8ms），仅像素确认存在第二胶囊时再扫第二行
    p_top = geo.crop_1080(img, cx_1080 + 20, cy_1080 - 116, cx_1080 + 134, cy_1080 - 62)
    r_top = ocr_engine.recognize_text(p_top, single_line=True)
    parts: list[str] = []
    if r_top.get("ok"):
        parts.append(" ".join(r_top.get("lines") or [str(r_top.get("text") or "")]))
    if _has_second_position_pill(img, geo, cx_1080, cy_1080):
        p_bot = geo.crop_1080(img, cx_1080 + 20, cy_1080 - 64, cx_1080 + 134, cy_1080 - 8)
        r_bot = ocr_engine.recognize_text(p_bot, single_line=True)
        if r_bot.get("ok"):
            parts.append(" ".join(r_bot.get("lines") or [str(r_bot.get("text") or "")]))

    text_blob = " ".join(parts)
    found_words: list[str] = [w for w in _POS_WORDS if w in text_blob]
    if found_words:
        return rp.normalize_positions(found_words)

    # 兜底：若快路径未命中有效位置词，回退整块 2× 多行 OCR
    crop = geo.crop_1080(img, cx_1080 + 20, cy_1080 - 116, cx_1080 + 134, cy_1080 - 6)
    cw, ch = crop.size
    up = crop.resize((cw * 2, ch * 2), getattr(getattr(Image, "Resampling", Image), "BICUBIC", 3))
    res = ocr_engine.recognize_text(up, single_line=False)
    if not res.get("ok"):
        return []
    text_blob = " ".join(res.get("lines") or [str(res.get("text") or "")])
    found_words = [w for w in _POS_WORDS if w in text_blob]
    return rp.normalize_positions(found_words)


def inspect_list_footer_controls(
    img: Any,
    geo: FrameGeometry,
    *,
    ocr_engine: Optional[locr.LocalOcrEngine] = None,
) -> dict[str, Any]:
    """
    检测列表页右下角「筛选 OFF/ON」与「降序/升序」状态以及左上角「注册球员」标题，
    防止用户在开筛选或切升序状态下误触发权威全扫核销。
    """
    info: dict[str, Any] = {
        "is_roster_list_page": False,
        "filter_off": True,
        "sort_desc": True,
        "title_text": "",
        "footer_text": "",
    }
    if ocr_engine is None:
        # 零 OCR 兜底：检测白色货架行与左下角浅蓝按钮布局
        info["is_roster_list_page"] = len(detect_roster_list_shelf_rows(img, geo)) >= 1
        return info

    title_crop = geo.crop_1080(img, 100, 42, 360, 108)
    t_res = ocr_engine.recognize_text(title_crop, single_line=True)
    t_txt = str(t_res.get("text") or "").strip()
    info["title_text"] = t_txt

    footer_crop = geo.crop_1080(img, 1340, 922, 1870, 996)
    # 单行直跑识别器约 11ms（完整检测需 1260ms），仅未读出关键字时回退多行检测
    f_res = ocr_engine.recognize_text(footer_crop, single_line=True)
    f_txt = " ".join(f_res.get("lines") or [str(f_res.get("text") or "")])
    has_title = ("注册" in t_txt and "球" in t_txt) or ("注册球员" in t_txt)
    has_footer = ("筛选" in f_txt) or ("降序" in f_txt) or ("升序" in f_txt)
    if not has_footer:
        f_res2 = ocr_engine.recognize_text(footer_crop, single_line=False)
        f_txt2 = " ".join(f_res2.get("lines") or [str(f_res2.get("text") or "")])
        if f_txt2:
            f_txt = f_txt2
            has_footer = ("筛选" in f_txt) or ("降序" in f_txt) or ("升序" in f_txt)

    info["footer_text"] = f_txt
    info["is_roster_list_page"] = bool(has_title or has_footer)
    if "ON" in f_txt.upper() and "OFF" not in f_txt.upper():
        info["filter_off"] = False
    if "升序" in f_txt:
        info["sort_desc"] = False
    return info


# ---------------------------------------------------------------------------
# 融合圆形头像匹配器（内切掩码 NCC + 上半部发色 HSV + 流派/位置约束 + 层 2 提示）
# ---------------------------------------------------------------------------

def _bhattacharyya_coeff(h1: list[float], h2: list[float]) -> float:
    if not h1 or not h2 or len(h1) != len(h2):
        return 0.0
    s = 0.0
    for a, b in zip(h1, h2):
        if a > 0.0 and b > 0.0:
            s += math.sqrt(a * b)
    return s


class RosterAvatarMatcher:
    """
    专为注册球员列表圆框设计的轻量化角色匹配器（零三方强依赖）：
      - 加载 `portrait_head_*.png` 生成内切圆去遮挡掩码 NCC 模板 + 上半部发色 HSV 直方图；
      - 结合右下角流派 (`style`) 强约束、角色原生位置 (`best_pos`) 一致性加权，
        即使角色切换了常服/皮肤也能稳定命中；
      - 可选接收层 2 `(score, style)` 真值提示，进一步零误差消歧同色系皮肤。
    """

    def __init__(self, heads_dir: str = HEADS_DIR, size: int = 48):
        self.heads_dir = heads_dir
        self.size = int(size)
        self._loaded = False
        self.char_map: dict[int, dict[str, Any]] = {}
        self.ncc_templates: dict[int, tuple[list[int], list[float]]] = {}
        self._ncc_np: dict[int, tuple[Any, Any]] = {}
        self.hsv_templates: dict[int, list[float]] = {}
        self.skin_hsv_cache: dict[int, list[list[float]]] = {}

    def ensure_loaded(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        if Image is None:
            return

        cat = rp.load_char_catalog()
        self.char_map = dict(cat["by_id"])

        sz = self.size
        cx_f = (sz - 1) / 2.0
        cy_f = (sz - 1) / 2.0
        half = sz / 2.0
        resample = getattr(getattr(Image, "Resampling", Image), "BILINEAR", 2)

        if not os.path.isdir(self.heads_dir):
            return
        for fp in sorted(glob.glob(os.path.join(self.heads_dir, "portrait_head_*.png"))):
            m = re.match(r"portrait_head_(\d+)", os.path.basename(fp))
            if not m:
                continue
            aid = int(m.group(1))
            try:
                with Image.open(fp) as im:
                    rgba = im.convert("RGBA")
                    im_s = rgba.resize((sz, sz), resample)
                    px = vp.img_pixels(im_s)
                    idxs: list[int] = []
                    vals: list[float] = []
                    for i, (r, g, b, a) in enumerate(px):
                        if a <= 128:
                            continue
                        x = i % sz
                        y = i // sz
                        dist = math.hypot(x - cx_f, y - cy_f) / half
                        if dist >= 0.88:
                            continue
                        # 剔除列表圆卡上的固定 UI 遮挡区（左上分/徽章、右上位置、右下流派）
                        if x < 0.34 * sz and y < 0.48 * sz:
                            continue
                        if x > 0.64 * sz and y < 0.40 * sz:
                            continue
                        if x > 0.62 * sz and y > 0.62 * sz:
                            continue
                        idxs.append(i)
                        vals.extend((float(r), float(g), float(b)))
                    if len(idxs) >= 40:
                        mean = sum(vals) / len(vals)
                        z = [v - mean for v in vals]
                        norm = math.sqrt(sum(v * v for v in z)) or 1.0
                        unit = [v / norm for v in z]
                        self.ncc_templates[aid] = (idxs, unit)
                        if np is not None:
                            self._ncc_np[aid] = (
                                np.asarray(idxs, dtype=np.intp),
                                np.asarray(unit, dtype=np.float32),
                            )

                    hw, hh = rgba.size
                    top_crop = rgba.crop((int(hw * 0.18), int(hh * 0.04), int(hw * 0.82), int(hh * 0.66)))
                    self.hsv_templates[aid] = ncp.extract_hsv_color_hist(top_crop, use_alpha=True)
            except Exception:
                continue

    def register_skin_sample(self, actor_id: int, avatar_crop: Any) -> None:
        """在详情页 100% 识出角色名后，动态记住该皮肤的上半脸 HSV 特征以加速后续列表识别。"""
        if Image is None or avatar_crop is None or int(actor_id or 0) <= 0:
            return
        cw, ch = avatar_crop.size
        if cw < 24 or ch < 24:
            return
        h_crop = ncp.extract_hsv_color_hist(
            avatar_crop.crop((int(cw * 0.24), int(ch * 0.08), int(cw * 0.76), int(ch * 0.64))),
            use_alpha=False,
        )
        bucket = self.skin_hsv_cache.setdefault(int(actor_id), [])
        if len(bucket) < 3:
            bucket.append(h_crop)

    def match(
        self,
        circle_crop: Any,
        *,
        style_hint: str = "",
        positions_hint: Optional[list[str]] = None,
        score_hint: int = 0,
        known_score_hints: Optional[dict[tuple[int, str], set[int]]] = None,
    ) -> Optional[dict[str, Any]]:
        self.ensure_loaded()
        if Image is None or circle_crop is None or not self.ncc_templates:
            return None

        sz = self.size
        resample = getattr(getattr(Image, "Resampling", Image), "BILINEAR", 2)
        rgb = circle_crop.convert("RGB")
        resized_rgb = rgb.resize((sz, sz), resample)
        px_np = np.asarray(resized_rgb, dtype=np.float32).reshape(-1, 3) if np is not None else None
        px = None if px_np is not None else vp.img_pixels(resized_rgb)
        cw, ch = rgb.size
        h_crop = ncp.extract_hsv_color_hist(
            rgb.crop((int(cw * 0.28), int(ch * 0.10), int(cw * 0.76), int(ch * 0.62))),
            use_alpha=False,
        )

        pos_set = set(rp.normalize_positions(positions_hint))
        hint_aids: set[int] = set()
        if known_score_hints and score_hint > 0:
            if style_hint and (score_hint, style_hint) in known_score_hints:
                hint_aids.update(known_score_hints[(score_hint, style_hint)])
            elif (score_hint, "") in known_score_hints:
                hint_aids.update(known_score_hints[(score_hint, "")])

        cands: list[tuple[float, float, float, int]] = []
        for aid, (idxs, t_unit) in self.ncc_templates.items():
            cm = self.char_map.get(aid, {})
            if cm.get("released") is False:
                continue
            if style_hint and cm.get("style") and cm.get("style") != style_hint:
                continue

            # 1) 内切掩码 NCC（有 numpy 时向量化计算，快 ~15×）
            if px_np is not None and aid in self._ncc_np:
                np_idxs, np_unit = self._ncc_np[aid]
                v_arr = px_np[np_idxs].ravel()
                z_arr = v_arr - float(v_arr.mean())
                norm_v = float(np.linalg.norm(z_arr)) or 1.0
                ncc_sc = float(np.dot(z_arr, np_unit) / norm_v)
            else:
                vals: list[float] = []
                for i in idxs:
                    r, g, b = px[i]
                    vals.extend((float(r), float(g), float(b)))
                mean = sum(vals) / len(vals)
                z = [v - mean for v in vals]
                norm = math.sqrt(sum(v * v for v in z)) or 1.0
                ncc_sc = sum((zv / norm) * tv for zv, tv in zip(z, t_unit))

            # 2) 上半脸发色 HSV Bhattacharyya（同时比对官方头与运行期学到的皮肤缓存）
            hsv_sc = _bhattacharyya_coeff(h_crop, self.hsv_templates.get(aid, []))
            for sh in self.skin_hsv_cache.get(aid, []):
                hsv_sc = max(hsv_sc, _bhattacharyya_coeff(h_crop, sh))

            # 融合分：原皮高 NCC (>=0.72) 直接主导；换皮肤时靠发色 HSV + 位置一致性稳定锁人
            base_sc = ncc_sc if ncc_sc >= 0.72 else (0.50 * max(0.0, ncc_sc) + 0.50 * hsv_sc)

            # 3) 角色原生位置一致性加权（原生 best_pos 落在卡片位置集内 +0.18）
            best_pos_raw = str(cm.get("best_pos") or "").split()[0] if cm.get("best_pos") else ""
            best_pos_codes = set(rp.normalize_positions([best_pos_raw])) if best_pos_raw else set()
            pos_bonus = 0.0
            if pos_set and best_pos_codes:
                if best_pos_codes.intersection(pos_set):
                    pos_bonus = 0.18
                else:
                    pos_bonus = -0.10

            # 4) 层 2 战报/日志精确 (score, style) 命中加权（仅在有真值交集时大幅消歧皮肤）
            hint_bonus = 0.22 if (aid in hint_aids and (hsv_sc >= 0.45 or ncc_sc >= 0.20)) else 0.0

            total_sc = base_sc + pos_bonus + hint_bonus
            cands.append((total_sc, ncc_sc, hsv_sc, aid))

        if not cands:
            return None
        cands.sort(reverse=True)
        best_total, best_ncc, best_hsv, best_aid = cands[0]
        second_total = cands[1][0] if len(cands) > 1 else 0.0
        if best_total < 0.34:
            return None

        meta = self.char_map.get(best_aid, {})
        return {
            "actor_id": best_aid,
            "actor_name": str(meta.get("short_name") or best_aid),
            "confidence": round(best_total, 4),
            "ncc": round(best_ncc, 4),
            "hsv": round(best_hsv, 4),
            "gap": round(best_total - second_total, 4),
        }


_DEFAULT_ROSTER_AVATAR_MATCHER: Optional[RosterAvatarMatcher] = None


def get_default_roster_avatar_matcher() -> RosterAvatarMatcher:
    global _DEFAULT_ROSTER_AVATAR_MATCHER
    if _DEFAULT_ROSTER_AVATAR_MATCHER is None:
        _DEFAULT_ROSTER_AVATAR_MATCHER = RosterAvatarMatcher()
    return _DEFAULT_ROSTER_AVATAR_MATCHER


def build_known_score_hints(
    *,
    docs_dir: Optional[str] = None,
    runs_path: Optional[str] = None,
    replay_truth: Optional[dict[tuple[int, int], list[dict[str, Any]]]] = None,
    run_truth: Optional[dict[tuple[int, int], dict[str, Any]]] = None,
) -> dict[tuple[int, str], set[int]]:
    """
    预构建 `(score, style) -> {actor_id, ...}` 映射，供列表扫卡在换皮肤场景下零误差消歧。
    """
    hints: dict[tuple[int, str], set[int]] = {}
    char_map = rp.load_char_catalog()["by_id"]

    r_truth = replay_truth if replay_truth is not None else rp.collect_replay_card_truth(docs_dir=docs_dir)
    m_truth = run_truth if run_truth is not None else rp.collect_manual_run_truth(runs_path=runs_path)

    for aid, score in list(r_truth.keys()) + list(m_truth.keys()):
        st = str(char_map.get(aid, {}).get("style") or "")
        hints.setdefault((int(score), st), set()).add(int(aid))
        hints.setdefault((int(score), ""), set()).add(int(aid))
    return hints


# ---------------------------------------------------------------------------
# 单帧注册球员列表扫描
# ---------------------------------------------------------------------------

def scan_roster_list_frame(
    frame_or_path: Any,
    *,
    ocr_engine: Optional[locr.LocalOcrEngine] = None,
    avatar_matcher: Optional[RosterAvatarMatcher] = None,
    known_score_hints: Optional[dict[tuple[int, str], set[int]]] = None,
    require_list_view: bool = True,
) -> dict[str, Any]:
    """解析单帧注册球员列表页（`finalactor_select_list_view_v2`），返回所有完整可见卡。"""
    img, geo = load_and_prepare_frame(frame_or_path)
    eng = ocr_engine if ocr_engine is not None else locr.get_default_ocr_engine()
    matcher = avatar_matcher if avatar_matcher is not None else get_default_roster_avatar_matcher()

    footer = inspect_list_footer_controls(img, geo, ocr_engine=eng)
    row_cys = detect_roster_list_shelf_rows(img, geo)
    is_list = bool(footer["is_roster_list_page"] and len(row_cys) >= 1)

    if require_list_view and not is_list:
        return {
            "ok": False,
            "is_roster_list_page": False,
            "reason": "not_roster_list_view",
            "footer": footer,
            "row_cys": row_cys,
            "cards": [],
        }

    cards: list[dict[str, Any]] = []
    rad = LIST_CARD_RADIUS_1080
    last_row_occupied = 0
    for r_idx, cy in enumerate(row_cys):
        row_occ = 0
        for c_idx, cx in enumerate(LIST_COL_CX_1080):
            if not is_card_slot_occupied(img, geo, cx, cy):
                continue
            row_occ += 1
            score = read_card_score(img, geo, cx, cy, ocr_engine=eng)
            if score <= 0:
                continue
            in_team = detect_card_in_team(img, geo, cx, cy)
            locked = detect_card_locked_heart(img, geo, cx, cy)
            style = classify_card_style_icon(img, geo, cx, cy)
            positions = read_card_positions(img, geo, cx, cy, ocr_engine=eng)
            badge_hint = detect_badge_tier_hint(img, geo, cx, cy)
            tier = rp.infer_tier_from_score(score)

            circle_crop = geo.crop_1080(img, cx - rad, cy - rad, cx + rad, cy + rad)
            av = matcher.match(
                circle_crop,
                style_hint=style,
                positions_hint=positions,
                score_hint=score,
                known_score_hints=known_score_hints,
            )
            aid = int(av["actor_id"]) if av else 0
            aname = str(av["actor_name"]) if av else ""
            if not positions and aid > 0:
                bp = str(rp.get_actor_meta(aid).get("best_pos") or "").split()[0]
                positions = rp.normalize_positions([bp]) if bp else []

            cards.append({
                "row": r_idx,
                "col": c_idx,
                "cy_1080": cy,
                "actor_id": aid,
                "actor_name": aname,
                "avatar_confidence": float(av["confidence"]) if av else 0.0,
                "score": score,
                "tier": tier,
                "badge_tier_hint": badge_hint,
                "style": style,
                "positions": positions,
                "in_team": in_team,
                "locked": locked,
                "data_source": "list_only",
            })
        if r_idx == len(row_cys) - 1:
            last_row_occupied = row_occ

    return {
        "ok": True,
        "is_roster_list_page": True,
        "footer": footer,
        "row_cys": row_cys,
        "tail_has_empty_slot": bool(len(row_cys) >= 1 and 0 < last_row_occupied < len(LIST_COL_CX_1080)),
        "cards": cards,
    }


def extract_roster_viewport_strip(img: Any, geo: FrameGeometry) -> Any:
    """提取列表滚屏视口中心竖条供相邻帧光流连续性校验（复用 `note_scan_session`，与笔记背包同尺寸 ~25ms）。"""
    strip = geo.crop_1080(img, 380, LIST_VIEWPORT_Y0_1080, 1580, LIST_VIEWPORT_Y1_1080)
    # 缩放到固定宽 64 × 高 206（每行对应 4.0 px_1080，与笔记背包 64×200 同档，避免 120×412 420ms 开销）
    resample = getattr(getattr(Image, "Resampling", Image), "BILINEAR", 2)
    return strip.resize((64, 206), resample)


# ---------------------------------------------------------------------------
# 连续无感滚屏跟拍会话（多档停扫 + 编队中置顶豁免 + 触底核销）
# ---------------------------------------------------------------------------

class RosterVisualScanSession:
    """
    注册球员列表无感滚屏跟拍状态机：
      - 置顶区 `in_team=True` 正常收录，绝不触发停扫边界或逆序告警；
      - 非编队区按 `cutoff_tier` / `min_score` 停扫：连续 2 帧露出低于门槛非编队卡即完工；
      - 支持全高分盒连续静止触底核销；
      - 自动防 `筛选 ON` / `升序` / `mixed_order` / 跳滚漏屏误删历史卡。
    """

    def __init__(
        self,
        *,
        cutoff_tier: str = "SS",
        min_score: int = 9000,
        pool_path: Optional[str] = None,
        docs_dir: Optional[str] = None,
        runs_path: Optional[str] = None,
        ocr_engine: Optional[locr.LocalOcrEngine] = None,
        avatar_matcher: Optional[RosterAvatarMatcher] = None,
        use_layer2_hints: bool = True,
        defer_layer2_hints: bool = False,
    ):
        self.cutoff_tier = str(cutoff_tier or "SS").strip().upper()
        self.min_score = rp.resolve_cutoff_min_score(self.cutoff_tier, min_score)
        self._explicit_pool_path = pool_path
        self.docs_dir = docs_dir
        self.runs_path = runs_path
        self.ocr_engine = ocr_engine if ocr_engine is not None else locr.get_default_ocr_engine()
        self.avatar_matcher = avatar_matcher if avatar_matcher is not None else get_default_roster_avatar_matcher()
        self._use_layer2_hints = bool(use_layer2_hints)
        self._layer2_loaded = False
        self.replay_truth: dict[tuple[int, int], list[dict[str, Any]]] = {}
        self.run_truth: dict[tuple[int, int], dict[str, Any]] = {}
        self.known_score_hints: dict[tuple[int, str], set[int]] = {}
        if self._use_layer2_hints and not defer_layer2_hints:
            self._ensure_layer2_hints()

        self.started_ts = time.time()
        self.frame_count = 0
        self.valid_frame_count = 0
        self.skipped_dup_frames = 0
        self.non_list_streak = 0
        self._last_thumb_sig: Optional[Any] = None
        self._last_strip: Optional[Any] = None
        self._prev_frame_keys: set[str] = set()
        self._last_state_sig: Optional[tuple[Any, ...]] = None
        self.last_changed = False

        # 已收集的卡片（按 card_key 去重保序）
        self.cards_by_key: dict[str, dict[str, Any]] = {}
        self.seen_in_team_count = 0
        self.seen_non_team_count = 0
        self.min_non_team_score: Optional[int] = None
        self.lowest_non_team_seen_frame_streak = 0
        self.tail_empty_streak = 0
        self.static_bottom_streak = 0
        self.scrolled_down_ever = False

        # 安全守卫与停扫标志
        self.filter_active_detected = False
        self.ascending_order_detected = False
        self.mixed_order_detected = False
        self.continuity_broken = False
        self.cutoff_reached = False
        self.bottom_reached = False
        self.completed = False
        self.last_message = f"已开启跟拍，慢滑至低于 {self.cutoff_tier}({self.min_score}) 自动停"

    def _ensure_layer2_hints(self) -> None:
        if not self._use_layer2_hints or self._layer2_loaded:
            return
        self._layer2_loaded = True
        self.replay_truth = rp.collect_replay_card_truth(docs_dir=self.docs_dir)
        self.run_truth = rp.collect_manual_run_truth(runs_path=self.runs_path)
        self.known_score_hints = build_known_score_hints(
            replay_truth=self.replay_truth,
            run_truth=self.run_truth,
        )

    def _compute_state_sig(self) -> tuple[Any, ...]:
        phase = "done" if self.completed else (
            "waiting" if (self.valid_frame_count == 0 and self.non_list_streak >= 2) else "scanning"
        )
        return (
            phase,
            len(self.cards_by_key),
            self.seen_in_team_count,
            self.cutoff_reached,
            self.bottom_reached,
            self.completed,
            self.filter_active_detected,
            self.ascending_order_detected or self.mixed_order_detected,
            self.continuity_broken,
            self.last_message,
        )

    def _finalize_frame_snapshot(self, prev_sig: tuple[Any, ...]) -> dict[str, Any]:
        cur_sig = self._compute_state_sig()
        self.last_changed = (cur_sig != prev_sig)
        self._last_state_sig = cur_sig
        snap = self.get_status_snapshot()
        snap["changed"] = self.last_changed
        return snap

    def _assign_frame_card_keys(self, raw_cards: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """同一帧内若出现同角色同分同位卡，自动分配 slot_hint，避免互相覆盖。"""
        counts: dict[str, int] = {}
        out: list[dict[str, Any]] = []
        for c in raw_cards:
            aid = int(c.get("actor_id") or 0)
            sc = int(c.get("score") or 0)
            if aid <= 0 or sc <= 0:
                continue
            base = rp.make_roster_card_key(aid, sc, c.get("positions"), slot_hint=0)
            idx = counts.get(base, 0)
            counts[base] = idx + 1
            key = rp.make_roster_card_key(aid, sc, c.get("positions"), slot_hint=idx)
            item = dict(c)
            item["card_key"] = key
            item["slot_hint"] = idx
            out.append(item)
        return out

    def feed_image(self, frame_or_path: Any, *, force_parse: bool = False) -> dict[str, Any]:
        """喂入一帧截图，更新会话采集状态并返回实时快照。"""
        self._ensure_layer2_hints()
        prev_sig = self._compute_state_sig() if self._last_state_sig is None else self._last_state_sig
        self.frame_count += 1
        img, geo = load_and_prepare_frame(frame_or_path)

        # 快速去重（与上一帧几乎完全静止）
        thumb = vp.compute_raw_thumb_signature(img)
        if not force_parse and self._last_thumb_sig is not None and vp.raw_thumbs_similar(thumb, self._last_thumb_sig):
            self.skipped_dup_frames += 1
            # 停手稳态确认（对齐笔记跟拍 _confirm_settled_frame）：避免滑到停扫线/底行停手后计数永远卡在 1
            if self.lowest_non_team_seen_frame_streak >= 1 and not self.cutoff_reached:
                self.lowest_non_team_seen_frame_streak += 1
                if self.lowest_non_team_seen_frame_streak >= 2:
                    self.cutoff_reached = True
                    self.completed = True
                    self._refresh_message()
            elif self.tail_empty_streak >= 1 and not self.bottom_reached:
                self.tail_empty_streak += 1
                if self.tail_empty_streak >= 2:
                    self.bottom_reached = True
                    self.completed = True
                    self._refresh_message()
            elif self.valid_frame_count == 0 and self.non_list_streak >= 1:
                self.non_list_streak += 1
                if self.non_list_streak >= 2:
                    self.last_message = f"请切回游戏打开「注册球员」，慢滑至低于 {self.cutoff_tier}({self.min_score}) 自动停"
            if self.scrolled_down_ever and self.valid_frame_count >= 2:
                self.static_bottom_streak += 1
            return self._finalize_frame_snapshot(prev_sig)
        self._last_thumb_sig = thumb
        self.static_bottom_streak = 0

        res = scan_roster_list_frame(
            img,
            ocr_engine=self.ocr_engine,
            avatar_matcher=self.avatar_matcher,
            known_score_hints=self.known_score_hints,
            require_list_view=True,
        )
        if not res.get("ok"):
            self.non_list_streak += 1
            if self.valid_frame_count == 0 and self.non_list_streak >= 2:
                self.last_message = f"请切回游戏打开「注册球员」，慢滑至低于 {self.cutoff_tier}({self.min_score}) 自动停"
            return self._finalize_frame_snapshot(prev_sig)

        self.non_list_streak = 0
        footer = res.get("footer") or {}
        if not footer.get("filter_off", True):
            self.filter_active_detected = True
        if not footer.get("sort_desc", True):
            self.ascending_order_detected = True

        # 光流连续滚屏校验
        cur_strip = extract_roster_viewport_strip(img, geo)
        frame_cards = self._assign_frame_card_keys(res.get("cards") or [])
        cur_keys = {c["card_key"] for c in frame_cards}

        if self._last_strip is not None:
            dy_1080, ncc, mad = nss.estimate_viewport_scroll_dy_ncc(
                self._last_strip,
                cur_strip,
                px_per_row_1080=4.0,
            )
            if dy_1080 > 24.0:
                self.scrolled_down_ever = True
            has_card_overlap = bool(cur_keys.intersection(self._prev_frame_keys))
            if not has_card_overlap and (ncc < 0.76 or abs(dy_1080) > 680.0):
                self.continuity_broken = True
        self._last_strip = cur_strip
        self._prev_frame_keys = cur_keys
        self.valid_frame_count += 1

        # 检查非编队区降序一致性 & 停扫门槛（置顶区 in_team=True 绝对豁免！）
        non_team_scores_this_frame: list[int] = []
        below_cutoff_this_frame = False
        for c in frame_cards:
            sc_val = int(c["score"])
            in_team = bool(c.get("in_team"))
            if not in_team:
                non_team_scores_this_frame.append(sc_val)
                if sc_val < self.min_score:
                    below_cutoff_this_frame = True

            # 仅收录：编队中全收，或高于等于门槛的非编队卡（低过门槛的卡只作为停扫边界证人，不污染高分库）
            if in_team or sc_val >= self.min_score:
                ck = c["card_key"]
                prev = self.cards_by_key.get(ck)
                if prev is None or float(c.get("avatar_confidence") or 0.0) >= float(prev.get("avatar_confidence") or 0.0):
                    self.cards_by_key[ck] = c

        # 校验非编队区同帧内与跨帧降序（允许 ±30 误差，超过 +150 逆序报 mixed_order）
        if len(non_team_scores_this_frame) >= 2:
            for i in range(1, len(non_team_scores_this_frame)):
                if non_team_scores_this_frame[i] > non_team_scores_this_frame[i - 1] + 150:
                    self.mixed_order_detected = True
                    break
        if non_team_scores_this_frame:
            frame_max_nt = max(non_team_scores_this_frame)
            frame_min_nt = min(non_team_scores_this_frame)
            if self.min_non_team_score is not None and self.scrolled_down_ever:
                # 仅在确实向下滚且没有露出重叠卡片时，检测异常大跳升序
                if frame_min_nt > self.min_non_team_score + 300:
                    self.mixed_order_detected = True
            if self.min_non_team_score is None or frame_min_nt < self.min_non_team_score:
                self.min_non_team_score = frame_min_nt

        if below_cutoff_this_frame:
            self.lowest_non_team_seen_frame_streak += 1
        else:
            self.lowest_non_team_seen_frame_streak = 0

        if self.lowest_non_team_seen_frame_streak >= 2:
            self.cutoff_reached = True
            self.completed = True

        # 末行含空槽（全高分盒直接滑到底部）连续 2 帧确认自动触底完工
        if bool(res.get("tail_has_empty_slot")) and len(self.cards_by_key) > 0:
            self.tail_empty_streak += 1
            if self.tail_empty_streak >= 2 and not self.completed:
                self.bottom_reached = True
                self.completed = True
        else:
            self.tail_empty_streak = 0

        self.seen_in_team_count = sum(1 for c in self.cards_by_key.values() if c.get("in_team"))
        self.seen_non_team_count = len(self.cards_by_key) - self.seen_in_team_count
        self._refresh_message()
        return self._finalize_frame_snapshot(prev_sig)

    def mark_bottom_reached(self) -> None:
        """当外部确认用户已滚至列表底端时调用，允许安全核销。"""
        self.bottom_reached = True
        self.completed = True
        self._refresh_message()

    def can_authoritative_sweep(self) -> bool:
        """是否满足「单一真值权威全扫核销」全部安全前提。"""
        if self.filter_active_detected or self.ascending_order_detected:
            return False
        if self.mixed_order_detected or self.continuity_broken:
            return False
        if not self.cards_by_key:
            return False
        return bool(self.cutoff_reached or self.bottom_reached)

    def _refresh_message(self) -> None:
        if self.filter_active_detected:
            self.last_message = "检测到已开启「筛选 ON」，请关闭筛选后再全扫以防漏卡"
        elif self.ascending_order_detected or self.mixed_order_detected:
            self.last_message = "检测到列表非降序排列，已切安全增量模式（不删旧卡）"
        elif self.continuity_broken:
            self.last_message = "滚屏偏快有跳帧，已切安全增量模式（慢滑即可完整核销）"
        elif self.cutoff_reached:
            self.last_message = f"已到达 {self.cutoff_tier}({self.min_score}) 停扫线，共收录 {len(self.cards_by_key)} 张！"
        elif self.bottom_reached:
            self.last_message = f"已触达列表底部，共收录 {len(self.cards_by_key)} 张！"
        else:
            self.last_message = (
                f"已收录 {len(self.cards_by_key)} 张（编队 {self.seen_in_team_count}），"
                f"继续慢滑至低于 {self.cutoff_tier}({self.min_score}) 自动停"
            )

    def get_status_snapshot(self) -> dict[str, Any]:
        phase_state = "done" if self.completed else (
            "waiting" if (self.valid_frame_count == 0 and self.non_list_streak >= 2) else "scanning"
        )
        return {
            "kind": "roster",
            "active": not self.completed,
            "phase_state": phase_state,
            "cutoff_tier": self.cutoff_tier,
            "min_score": self.min_score,
            "card_count": len(self.cards_by_key),
            "in_team_count": self.seen_in_team_count,
            "non_team_count": self.seen_non_team_count,
            "frame_count": self.frame_count,
            "valid_frame_count": self.valid_frame_count,
            "cutoff_reached": self.cutoff_reached,
            "bottom_reached": self.bottom_reached,
            "can_authoritative_sweep": self.can_authoritative_sweep(),
            "filter_active": self.filter_active_detected,
            "mixed_order_detected": self.mixed_order_detected or self.ascending_order_detected,
            "continuity_broken": self.continuity_broken,
            "completed": self.completed,
            "changed": self.last_changed,
            "message": self.last_message,
        }

    def publish_hud_status(self, *, active: Optional[bool] = None, ttl_sec: float = 12.0) -> None:
        snap = self.get_status_snapshot()
        if active is not None:
            snap["active"] = bool(active)
            if not active and self.completed:
                snap["phase_state"] = "done"
        hb.publish_live_scan_hud_state(snap, ttl_sec=ttl_sec)

    @property
    def pool_path(self) -> str:
        return _resolve_roster_pool_path(self._explicit_pool_path, ensure_parent=False)

    @pool_path.setter
    def pool_path(self, value: Optional[str]) -> None:
        self._explicit_pool_path = value

    def finalize_and_save(self, *, force_authoritative: Optional[bool] = None) -> dict[str, Any]:
        """合并保存至当前账号 `roster_pool.json` 并自动触发层 2 零 OCR 回填。"""
        self._ensure_layer2_hints()
        auth = self.can_authoritative_sweep() if force_authoritative is None else bool(force_authoritative)
        cards = list(self.cards_by_key.values())
        eff_pool_path = _resolve_roster_pool_path(self._explicit_pool_path, ensure_parent=True)
        res = rp.merge_roster_sweep(
            cards,
            authoritative_sweep=auth,
            cutoff_tier=self.cutoff_tier,
            min_score=self.min_score,
            pool_path=eff_pool_path,
            docs_dir=self.docs_dir,
            runs_path=self.runs_path,
            auto_backfill=True,
            replay_truth=self.replay_truth if self.replay_truth else None,
            run_truth=self.run_truth if self.run_truth else None,
        )
        res["session"] = self.get_status_snapshot()
        return res


# ---------------------------------------------------------------------------
# CLI 入口（支持离线多图回归测试与单帧实测）
# ---------------------------------------------------------------------------

def _cli_main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="LQSNCoach 注册球员列表只读视觉扫描工具")
    parser.add_argument("--image", action="append", default=[], help="输入列表页截图路径（可多次传入模拟滚屏）")
    parser.add_argument("--cutoff-tier", default="SS", choices=list(rp.CUTOFF_TIER_CHOICES), help="停扫段位门槛")
    parser.add_argument("--min-score", type=int, default=9000, help="自定义最低分门槛")
    parser.add_argument("--save", action="store_true", help="将扫描结果合并写入 data/roster_pool.json")
    parser.add_argument("--no-layer2", action="store_true", help="禁用层 2 战报/日志辅助提示")
    args = parser.parse_args(argv)

    if not args.image:
        parser.print_help()
        return 1

    sess = RosterVisualScanSession(
        cutoff_tier=args.cutoff_tier,
        min_score=args.min_score,
        use_layer2_hints=not args.no_layer2,
    )
    for img_path in args.image:
        snap = sess.feed_image(img_path, force_parse=True)
        print(f"[FRAME] {os.path.basename(img_path)} -> {snap['message']}")

    print(json.dumps({
        "status": sess.get_status_snapshot(),
        "cards": list(sess.cards_by_key.values()),
    }, ensure_ascii=False, indent=2))

    if args.save:
        saved = sess.finalize_and_save()
        print(f"[SAVED] active={saved['active_total']} added={saved['added']} updated={saved['updated']} archived={saved['archived']} auth={saved['authoritative_sweep']}")
    return 0


__all__ = [
    "LIST_COL_CX_1080",
    "LIST_ROW_STEP_1080",
    "LIST_CARD_RADIUS_1080",
    "LIST_SHELF_OFFSET_Y_1080",
    "FrameGeometry",
    "strip_desktop_top_chrome",
    "load_and_prepare_frame",
    "detect_roster_list_shelf_rows",
    "is_card_slot_occupied",
    "classify_card_style_icon",
    "detect_card_in_team",
    "detect_card_locked_heart",
    "detect_badge_tier_hint",
    "read_card_score",
    "read_card_positions",
    "inspect_list_footer_controls",
    "RosterAvatarMatcher",
    "get_default_roster_avatar_matcher",
    "build_known_score_hints",
    "scan_roster_list_frame",
    "extract_roster_viewport_strip",
    "RosterVisualScanSession",
]

if __name__ == "__main__":
    raise SystemExit(_cli_main())
