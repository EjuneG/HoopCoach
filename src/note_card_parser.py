#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
note_card_parser.py — 笔记头像匹配、单卡正面属性/位置贴纸识别与 4 类页面解析

职责边界（严格有向无环 L3）：
- 仅依赖 `local_ocr`、`platform_compat`、`screen_capture`、`visual_primitives` 与标准库 / Pillow；
- 绝不导入 `note_scan_session` 或 `note_visual_scanner`；
- 对跨模块共享常量与函数统一提供无前导 `_` 的公开命名。
"""

from __future__ import annotations

from collections import deque
import glob
import hashlib
import json
import math
import os
import re
import sys
from typing import Iterable, Optional

try:
    from PIL import Image
except Exception:  # pragma: no cover
    Image = None  # type: ignore

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

from local_ocr import (
    LocalOcrEngine,
    clean_ocr_text,
    compute_nickname_strip_fingerprint,
    get_default_ocr_engine,
    match_known_nickname,
    normalized_edit_similarity,
)
from platform_compat import BASE_DIR
from screen_capture import normalize_game_frame
from visual_primitives import (
    group_active_columns,
    img_pixels,
    match_digit_12x16,
    match_height_ui_scale,
    segment_and_read_digits_12x16,
)


HEADS_DIR = os.path.join(BASE_DIR, "data", "hoopgirls", "heads")
CARD_AVATARS_DIR = os.path.join(BASE_DIR, "data", "hoopgirls", "card_avatars")
CHAR_DB_FILE = os.path.join(BASE_DIR, "data", "hoopgirls", "characters.json")
INHERIT_RULES_FILE = os.path.join(BASE_DIR, "data", "hoopgirls", "inheritance_rules.json")

# 早期 v0.9.1 遗留的 4 张带粗彩框/文字/蓝罩脏截图 SHA-256 前缀：
# 即使老用户通过增量热更新升级后磁盘仍残存旧 PNG，也绝不加载污染多模板匹配。
LEGACY_DIRTY_CARD_AVATAR_SHA256_PREFIXES = frozenset({
    "8269e4f0eed463e6",  # legacy dirty 1003_近江.png
    "8dc8808264efd46b",  # legacy dirty 1004_和泉.png
    "6228539234e9396a",  # legacy dirty 1007_闪堂.png
    "b010a14325546d4a",  # legacy dirty 1046_希雅.png
})

# ── 核销与匹配阈值常量 ──
MIN_KEEP_RANK = 6  # 默认只记录 7阶彩 + 6阶红；露出 5阶金框即触发截止边界
LOW_SCORE_CUTOFF = 320
AVATAR_MATCH_MIN_SCORE = 0.50
AVATAR_MATCH_MIN_GAP = 0.032
REAL_HIST_MATCH_MIN_SCORE = 0.54
REAL_HIST_MATCH_MIN_GAP = 0.008


def note_ui_scale(w: int, h: int) -> tuple[float, float, float]:
    """委托 visual_primitives.match_height_ui_scale 计算笔记界面缩放比例与宽屏偏移。"""
    return match_height_ui_scale(w, h)


_note_ui_scale = note_ui_scale


# ── 实机 1920×1080 标定常量（由 2560×1372 全套实机原图测绘反算） ──
# 选笔记右上三枚胶囊中心（右锚定：x = x1920 * sx + extra, y = y1080 * sy）
FORMATION_TAB_PILLS_1080_RIGHT: tuple[tuple[str, float, float], ...] = (
    ("own", 1344.0, 88.0),
    ("friend", 1550.0, 88.0),
    ("guild", 1757.0, 88.0),
)
# 选笔记右侧列表严格左边界（右锚定 1080p 坐标，100% 屏蔽左侧已选槽位）
FORMATION_RIGHT_MIN_X1920 = 1220.0
# 实机选笔记「我的」3 列 & 「好友/协会」2 列 stat_box 基准宽度（@1080p）
REAL_BAG_BOX_W_1080 = 190.5
REAL_FORM_OWN_BOX_W_1080 = 174.0
REAL_FORM_BORROW_BOX_W_1080 = 135.4

# ── 16:9 归一化几何常量（经典/合成兼容基准） ──
# 1) formation_train_note_select_view 右上「我的 / 好友 / 协会」三枚激活态检测点
FORMATION_TAB_PILLS: tuple[tuple[str, float, float], ...] = (
    ("own", 0.680, 0.080),
    ("friend", 0.785, 0.080),
    ("guild", 0.885, 0.080),
)
# 右侧列表严格边界（x < 0.610 的左侧已选槽位 100% 屏蔽）
FORMATION_RIGHT_LIST_RX: tuple[float, float] = (0.610, 0.965)
FORMATION_RIGHT_LIST_RY: tuple[float, float] = (0.135, 0.905)

# 开局选笔记 - 「我的」Tab 右侧 2 列网格
FORMATION_OWN_COL_RX: tuple[float, float] = (0.625, 0.798)
FORMATION_OWN_CARD_W_RX = 0.158
FORMATION_OWN_CARD_H_RY = 0.215
FORMATION_OWN_DEFAULT_ROW_RYS: tuple[float, ...] = (0.155, 0.390, 0.625)

# 开局选笔记 - 「好友 / 协会」Tab 右侧单列横卡列表
FORMATION_BORROW_X0_RX = 0.620
FORMATION_BORROW_W_RX = 0.335
FORMATION_BORROW_H_RY = 0.160
FORMATION_BORROW_DEFAULT_ROW_RYS: tuple[float, ...] = (0.150, 0.330, 0.510, 0.690)

# 2) train_note_main_view_v2 笔记背包 6 列网格
BAG_COL_RX: tuple[float, ...] = (0.068, 0.212, 0.356, 0.500, 0.644, 0.788)
BAG_CARD_W_RX = 0.132
BAG_CARD_H_RY = 0.268
BAG_DEFAULT_ROW_RYS: tuple[float, ...] = (0.155, 0.445)
BAG_FULL_ROW_RY_MIN = 0.115
BAG_FULL_ROW_RY_MAX = 0.645

# 3) train_note_detail_view 笔记详情弹窗区域
DETAIL_AVATAR_BOX_R: tuple[float, float, float, float] = (0.185, 0.175, 0.315, 0.410)
DETAIL_SCORE_BOX_R: tuple[float, float, float, float] = (0.320, 0.185, 0.455, 0.285)
DETAIL_PANEL_BOX_R: tuple[float, float, float, float] = (0.460, 0.165, 0.840, 0.835)

# 4) friend_main_view_v2 好友列表（避开左侧圆形好友头像，仅读取昵称条与右侧挂卡）
FRIEND_ROW_X0_RX = 0.160
FRIEND_ROW_W_RX = 0.720
FRIEND_ROW_H_RY = 0.155
FRIEND_DEFAULT_ROW_RYS: tuple[float, ...] = (0.175, 0.348, 0.521, 0.694)

# ── 6 维属性颜色特征原型（101~106） ──
STAT_NAMES: dict[int, str] = {
    101: "投射",
    102: "弹跳",
    103: "防守",
    104: "体能",
    105: "运控",
    106: "意识",
}
STAT_NAME_TO_ID: dict[str, int] = {v: k for k, v in STAT_NAMES.items()}

STAT_COLOR_PROTOTYPES: dict[int, tuple[int, int, int]] = {
    101: (235, 78, 72),    # 投射：亮红
    102: (242, 152, 48),   # 弹跳：活力橙
    103: (56, 152, 236),   # 防守：天蓝
    104: (64, 196, 108),   # 体能：翠绿
    105: (236, 206, 52),   # 运控：亮黄
    106: (172, 92, 232),   # 意识：紫罗兰
}

# ── 9 位置/区域贴纸封闭词表 ──
CLOSED_POSITION_ZONE_VOCAB: tuple[str, ...] = (
    "PG",
    "SG",
    "SF",
    "PF",
    "C",
    "内线",
    "中距离",
    "三分",
    "快攻",
)
POSITION_ZONE_ALIASES: dict[str, str] = {
    "pg": "PG",
    "控卫": "PG",
    "控球后卫": "PG",
    "sg": "SG",
    "分卫": "SG",
    "得分后卫": "SG",
    "sf": "SF",
    "小前": "SF",
    "小前锋": "SF",
    "pf": "PF",
    "大前": "PF",
    "大前锋": "PF",
    "c": "C",
    "中锋": "C",
    "内线": "内线",
    "篮下": "内线",
    "禁区": "内线",
    "中距离": "中距离",
    "中投": "中距离",
    "三分": "三分",
    "外线": "三分",
    "快攻": "快攻",
    "转换": "快攻",
}
ZONE_COLOR_PROTOTYPES: dict[str, tuple[int, int, int]] = {
    "内线": (218, 86, 58),     # 赭红/火橙
    "中距离": (52, 168, 178),  # 青碧
    "三分": (82, 114, 236),    # 靛蓝
    "快攻": (188, 112, 230),   # 紫红
}

# ── 8×10 位置字母点阵字模（P / G / S / F / C，零字体依赖） ──
POS_LETTER_BITMAPS_8X10: dict[str, list[str]] = {
    "P": [
        "######..",
        "#######.",
        "##...##.",
        "##...##.",
        "#######.",
        "######..",
        "##......",
        "##......",
        "##......",
        "##......",
    ],
    "G": [
        "..#####.",
        ".#######",
        "##....##",
        "##......",
        "##..####",
        "##..####",
        "##....##",
        "##....##",
        ".#######",
        "..#####.",
    ],
    "S": [
        ".######.",
        "########",
        "##....##",
        "###.....",
        ".######.",
        "..######",
        ".....###",
        "##....##",
        "########",
        ".######.",
    ],
    "F": [
        "########",
        "########",
        "##......",
        "##......",
        "######..",
        "######..",
        "##......",
        "##......",
        "##......",
        "##......",
    ],
    "C": [
        "..#####.",
        ".#######",
        "##....##",
        "##......",
        "##......",
        "##......",
        "##......",
        "##....##",
        ".#######",
        "..#####.",
    ],
}


def _build_letter_vectors() -> dict[str, list[float]]:
    out: dict[str, list[float]] = {}
    for ch, rows in POS_LETTER_BITMAPS_8X10.items():
        bits = [1.0 if c == "#" else 0.0 for row in rows for c in row]
        mean = sum(bits) / len(bits)
        z = [b - mean for b in bits]
        norm = math.sqrt(sum(v * v for v in z)) or 1.0
        out[ch] = [v / norm for v in z]
    return out


_POS_LETTER_BITMAPS_8X10 = POS_LETTER_BITMAPS_8X10
_POS_LETTER_VECS = _build_letter_vectors()


def _match_pos_letter_8x10(bits: list[float]) -> tuple[str, float, float]:
    mean = sum(bits) / len(bits)
    z = [b - mean for b in bits]
    norm = math.sqrt(sum(v * v for v in z)) or 1.0
    best_sc, best_ch = -1.0, "?"
    second_sc = -1.0
    for ch, tvec in _POS_LETTER_VECS.items():
        sc = sum((zv / norm) * tv for zv, tv in zip(z, tvec))
        if sc > best_sc:
            second_sc = best_sc
            best_sc, best_ch = sc, ch
        elif sc > second_sc:
            second_sc = sc
    return best_ch, best_sc, best_sc - second_sc


def _rgb_to_hsv_simple(r: int, g: int, b: int) -> tuple[float, float, float]:
    rf, gf, bf = r / 255.0, g / 255.0, b / 255.0
    mx = max(rf, gf, bf)
    mn = min(rf, gf, bf)
    d = mx - mn
    if d <= 1e-6:
        h = 0.0
    elif mx == rf:
        h = (60.0 * ((gf - bf) / d)) % 360.0
    elif mx == gf:
        h = 60.0 * ((bf - rf) / d + 2.0)
    else:
        h = 60.0 * ((rf - gf) / d + 4.0)
    s = 0.0 if mx <= 1e-6 else (d / mx)
    return h, s, mx


def detect_card_borrowed_gray(card_img) -> bool:
    """
    检测笔记卡片是否处于「当日已借」灰暗/去饱和状态（防误杀铁律 ④）。
    采样卡片主体内部区域，当平均饱和度极低且整体亮度偏暗时判定为灰卡。
    """
    if Image is None or card_img is None:
        return False
    w, h = card_img.size
    if w < 12 or h < 12:
        return False
    inner = card_img.crop((int(w * 0.08), int(h * 0.08), int(w * 0.92), int(h * 0.92))).convert("RGB")
    small = inner.resize((20, 20))
    pxs = img_pixels(small)
    if not pxs:
        return False
    sat_sum = 0.0
    val_sum = 0.0
    vivid_cnt = 0
    for r, g, b in pxs:
        _, s, v = _rgb_to_hsv_simple(r, g, b)
        sat_sum += s
        val_sum += v
        if s >= 0.30 and v >= 0.35:
            vivid_cnt += 1
    n = float(len(pxs))
    avg_s = sat_sum / n
    avg_v = val_sum / n
    vivid_ratio = vivid_cnt / n
    return avg_s < 0.14 and vivid_ratio < 0.05 and 0.12 <= avg_v <= 0.72


def _is_selected_green_check_rgb(r: int, g: int, b: int) -> bool:
    """判断像素是否属于开局选笔记「已选中」卡片中部覆盖的鲜绿色勾选图标 ✔。"""
    return g >= 110 and (g - r) >= 28 and (g - b) >= 28


def _scale_img_brightness(img, gain: float):
    """按线性倍率提亮 RGB 图像（用于还原已选中卡片的半透明黑色遮罩）。"""
    if Image is None or img is None or gain <= 1.02:
        return img
    rgb = img.convert("RGB")
    lut = [min(255, int(round(i * gain))) for i in range(256)]
    return rgb.point(lut * 3)


def _restore_selected_dark_card(card_img, *, is_gray: bool) -> tuple[object, float]:
    """
    检测并还原「开局选笔记已选中」卡片的半透明暗罩（约 0.45× 亮度压暗 + 鲜绿勾选 ✔，仍保留彩色饱和度）：
    - 绝不触发于正常亮卡（p85 亮度通常 >= 200）或当日已借去饱和灰卡（is_gray=True）；
    - 返回 (eval_card_img, gain)，未命中时返回 (card_img, 1.0)。
    """
    if Image is None or card_img is None or is_gray:
        return card_img, 1.0
    w, h = card_img.size
    if w < 16 or h < 16:
        return card_img, 1.0
    inner = card_img.crop((int(w * 0.08), int(h * 0.08), int(w * 0.92), int(h * 0.92))).convert("RGB")
    small = inner.resize((20, 20))
    pxs = img_pixels(small)
    if not pxs:
        return card_img, 1.0
    lumas: list[float] = []
    sat_sum = 0.0
    green_cnt = 0
    for r, g, b in pxs:
        if _is_selected_green_check_rgb(r, g, b):
            green_cnt += 1
            continue
        lumas.append(0.299 * r + 0.587 * g + 0.114 * b)
        _, s, _ = _rgb_to_hsv_simple(r, g, b)
        sat_sum += s
    if not lumas:
        return card_img, 1.0
    lumas.sort()
    p85 = lumas[min(len(lumas) - 1, int(len(lumas) * 0.85))]
    avg_s = sat_sum / float(len(lumas))
    green_ratio = green_cnt / float(len(pxs))
    if 45.0 <= p85 <= 155.0 and (green_ratio >= 0.005 or avg_s >= 0.16):
        gain = min(2.5, 232.0 / max(60.0, p85))
        if gain > 1.15:
            return _scale_img_brightness(card_img, gain), gain
    return card_img, 1.0


def extract_hsv_color_hist(
    img,
    *,
    use_alpha: bool = False,
    skip_card_bg: bool = False,
    mask_tl_badge: bool = False,
    bg_border_mode: str = "full",
    card_bg_style: str = "auto",
) -> list[float]:
    """
    提取 200-bin HSV/Gray 颜色分布直方图（12 Hue × 4 Sat × 4 Val + 8 Gray），
    用于免疫实机正脸半身立绘与官方 portrait_head 侧脸大头照之间的姿势/视角差异。
    当 `skip_card_bg=True` 且为不透明卡图时，按卡面品阶风格 `card_bg_style` 执行 40×40 边界连通卡片背景剔除：
    - `"rainbow"`: 7 阶彩卡——只剔除纯白、黄绿青蓝彩底与外缘粉紫装饰，绝不把红/橘发色（如 1014 藤松）当红卡背景啃光；
    - `"red"`: 6 阶红卡——剔除纯白与橙红放射底色（防灰白发漂移到 1011 羽田），且淹没超过 60% 时降级为仅清外圈 4px 背景带，保护红卡上的暖红发角色；
    - `"auto"`: 采样上/左外缘 3px 像素自动判别 `"rainbow"` 或 `"red"`（未明确命中纯红底时默认 `"rainbow"` 防误伤暖发）。
    `bg_border_mode`:
    - `"full"`: 从上缘 + 左右外缘播种（适用于头部 `top_crop`）；
    - `"upper_sides"`: 仅从上半左右外缘播种（适用于领口/球衣 `bot_crop`，避免误吃红球衣）。
    """
    bins = [0.0] * 200
    if Image is None or img is None:
        return bins
    resample = getattr(getattr(Image, "Resampling", Image), "BILINEAR", 2)
    src = img.convert("RGBA") if use_alpha else img.convert("RGB")
    small = src.resize((40, 40), resample)

    # ── numpy 向量化快轨（与下方纯 Python 路径 100% 数值等价，单次 ~0.2ms，比纯 Python 快 ~15 倍）──
    try:
        import numpy as np  # type: ignore

        arr = np.asarray(small, dtype=np.float64)  # (40, 40, 3|4)
        rf = arr[:, :, 0] / 255.0
        gf = arr[:, :, 1] / 255.0
        bf = arr[:, :, 2] / 255.0
        mx = np.maximum(np.maximum(rf, gf), bf)
        mn = np.minimum(np.minimum(rf, gf), bf)
        d = mx - mn
        v = mx
        s = np.where(mx > 1e-6, d / np.where(mx > 1e-6, mx, 1.0), 0.0)
        safe_d = np.where(d > 1e-6, d, 1.0)
        h_deg = np.where(
            d <= 1e-6,
            0.0,
            np.where(
                mx == rf,
                (60.0 * ((gf - bf) / safe_d)) % 360.0,
                np.where(
                    mx == gf,
                    60.0 * ((bf - rf) / safe_d + 2.0),
                    60.0 * ((rf - gf) / safe_d + 4.0),
                ),
            ),
        )

        keep = np.ones((40, 40), dtype=np.bool_)
        if mask_tl_badge:
            keep[:10, :10] = False

        eff_style = str(card_bg_style or "auto").lower()
        if skip_card_bg and not use_alpha and eff_style not in ("rainbow", "red"):
            border_mask = np.zeros((40, 40), dtype=np.bool_)
            border_mask[:3, :] = True
            border_mask[:, :3] = True
            if mask_tl_badge:
                border_mask[:10, :10] = False
            b_h = h_deg[border_mask]
            b_s = s[border_mask]
            b_v = v[border_mask]
            rb_cnt = int(((b_v > 0.75) & (b_s > 0.28) & (b_h >= 42.0) & (b_h <= 220.0)).sum())
            red_cnt = int(((b_v > 0.68) & (b_s > 0.35) & ((b_h <= 34.0) | (b_h >= 348.0))).sum())
            if rb_cnt >= 12 and rb_cnt >= red_cnt:
                eff_style = "rainbow"
            elif red_cnt >= 15 and rb_cnt < 6:
                eff_style = "red"
            else:
                eff_style = "rainbow"

        if use_alpha:
            keep &= arr[:, :, 3] >= 180.0
        elif skip_card_bg:
            cand_white = (v > 0.96) & (s < 0.06)
            cand_rainbow = (v > 0.78) & (s > 0.32) & (h_deg >= 46.0) & (h_deg <= 220.0)
            cand_pink_border = (v > 0.74) & (s > 0.24) & (h_deg >= 265.0) & (h_deg <= 338.0)
            cand_red = (v > 0.72) & (s > 0.36) & ((h_deg <= 35.0) | (h_deg >= 352.0))
            cand_bg = (cand_white | cand_red) if eff_style == "red" else (cand_white | cand_rainbow | cand_pink_border)
            cand_flat = cand_bg.reshape(-1).tolist()
            bg_mask_l = [False] * 1600
            q_np: deque[int] = deque()
            if bg_border_mode == "upper_sides":
                for y in range(0, 26):
                    for x in (0, 39):
                        idx = y * 40 + x
                        if not bg_mask_l[idx] and cand_flat[idx]:
                            bg_mask_l[idx] = True
                            q_np.append(idx)
            else:
                for x in range(40):
                    for y in (0, 1):
                        idx = y * 40 + x
                        if not bg_mask_l[idx] and cand_flat[idx]:
                            bg_mask_l[idx] = True
                            q_np.append(idx)
                for y in range(2, 40):
                    for x in (0, 39):
                        idx = y * 40 + x
                        if not bg_mask_l[idx] and cand_flat[idx]:
                            bg_mask_l[idx] = True
                            q_np.append(idx)
            masked_cnt = len(q_np)
            while q_np:
                idx = q_np.popleft()
                cx = idx % 40
                if cx > 0:
                    n = idx - 1
                    if not bg_mask_l[n] and cand_flat[n]:
                        bg_mask_l[n] = True
                        masked_cnt += 1
                        q_np.append(n)
                if cx < 39:
                    n = idx + 1
                    if not bg_mask_l[n] and cand_flat[n]:
                        bg_mask_l[n] = True
                        masked_cnt += 1
                        q_np.append(n)
                if idx >= 40:
                    n = idx - 40
                    if not bg_mask_l[n] and cand_flat[n]:
                        bg_mask_l[n] = True
                        masked_cnt += 1
                        q_np.append(n)
                if idx < 1560:
                    n = idx + 40
                    if not bg_mask_l[n] and cand_flat[n]:
                        bg_mask_l[n] = True
                        masked_cnt += 1
                        q_np.append(n)
            if eff_style == "red" and masked_cnt > 960:
                ring = np.zeros((40, 40), dtype=np.bool_)
                ring[:4, :] = True
                ring[:, :4] = True
                ring[:, -4:] = True
                keep &= ~(cand_bg & ring)
            elif masked_cnt <= 1120:
                keep &= ~np.asarray(bg_mask_l, dtype=np.bool_).reshape(40, 40)

        if skip_card_bg:
            if eff_style == "red":
                keep &= ~(
                    ((v > 0.96) & (s < 0.06))
                    | ((v > 0.85) & (s > 0.35) & (h_deg >= 46.0) & (h_deg <= 215.0))
                    | ((v > 0.84) & (s > 0.52) & ((h_deg <= 34.0) | (h_deg >= 348.0)))
                )
            else:
                keep &= ~(
                    ((v > 0.96) & (s < 0.06))
                    | ((v > 0.85) & (s > 0.35) & (h_deg >= 46.0) & (h_deg <= 215.0))
                )

        kf = keep.reshape(-1)
        if not bool(kf.any()):
            return bins
        hf = h_deg.reshape(-1)[kf]
        sf = s.reshape(-1)[kf]
        vf = v.reshape(-1)[kf]
        wf = np.where((hf >= 5.0) & (hf <= 35.0) & (sf >= 0.04) & (sf <= 0.38) & (vf > 0.72), 0.15, 1.0)
        is_gray = sf < 0.14
        gray_bi = 192 + np.minimum(7, (vf * 8.0).astype(np.int32))
        hb = np.minimum(11, (hf / 30.0).astype(np.int32))
        sb = np.minimum(3, (sf * 4.0).astype(np.int32))
        vb = np.minimum(3, (vf * 4.0).astype(np.int32))
        col_bi = hb * 16 + sb * 4 + vb
        bi = np.where(is_gray, gray_bi, col_bi)
        hist = np.bincount(bi, weights=wf, minlength=200)
        tot = float(hist.sum()) or 1.0
        return (hist / tot).tolist()
    except Exception:
        pass

    pxs = img_pixels(small)
    hsv_list: Optional[list[tuple[float, float, float]]] = None
    bg_mask: Optional[list[bool]] = None
    eff_style = str(card_bg_style or "auto").lower()
    if skip_card_bg and not use_alpha:
        hsv_list = [_rgb_to_hsv_simple(p[0], p[1], p[2]) for p in pxs]
        if eff_style not in ("rainbow", "red"):
            rb_cnt = 0
            red_cnt = 0
            for idx, (bh, bs, bv) in enumerate(hsv_list):
                x, y = idx % 40, idx // 40
                if not (y < 3 or x < 3):
                    continue
                if mask_tl_badge and x < 10 and y < 10:
                    continue
                if bv > 0.75 and bs > 0.28 and (42.0 <= bh <= 220.0):
                    rb_cnt += 1
                if bv > 0.68 and bs > 0.35 and (bh <= 34.0 or bh >= 348.0):
                    red_cnt += 1
            if rb_cnt >= 12 and rb_cnt >= red_cnt:
                eff_style = "rainbow"
            elif red_cnt >= 15 and rb_cnt < 6:
                eff_style = "red"
            else:
                eff_style = "rainbow"

        bg_mask = [False] * 1600
        q: deque[int] = deque()

        def _is_border_card_bg(h_deg: float, s: float, v: float) -> bool:
            if v > 0.96 and s < 0.06:
                return True
            if eff_style == "red":
                return v > 0.72 and s > 0.36 and (h_deg <= 35.0 or h_deg >= 352.0)
            if v > 0.78 and s > 0.32 and (46.0 <= h_deg <= 220.0):
                return True
            if v > 0.74 and s > 0.24 and (265.0 <= h_deg <= 338.0):
                return True
            return False

        if bg_border_mode == "upper_sides":
            for y in range(0, 26):
                for x in (0, 39):
                    idx = y * 40 + x
                    if not bg_mask[idx] and _is_border_card_bg(*hsv_list[idx]):
                        bg_mask[idx] = True
                        q.append(idx)
        else:
            for x in range(40):
                for y in (0, 1):
                    idx = y * 40 + x
                    if not bg_mask[idx] and _is_border_card_bg(*hsv_list[idx]):
                        bg_mask[idx] = True
                        q.append(idx)
            for y in range(2, 40):
                for x in (0, 39):
                    idx = y * 40 + x
                    if not bg_mask[idx] and _is_border_card_bg(*hsv_list[idx]):
                        bg_mask[idx] = True
                        q.append(idx)

        masked_cnt = len(q)
        while q:
            idx = q.popleft()
            cx = idx % 40
            if cx > 0:
                n = idx - 1
                if not bg_mask[n] and _is_border_card_bg(*hsv_list[n]):
                    bg_mask[n] = True
                    masked_cnt += 1
                    q.append(n)
            if cx < 39:
                n = idx + 1
                if not bg_mask[n] and _is_border_card_bg(*hsv_list[n]):
                    bg_mask[n] = True
                    masked_cnt += 1
                    q.append(n)
            if idx >= 40:
                n = idx - 40
                if not bg_mask[n] and _is_border_card_bg(*hsv_list[n]):
                    bg_mask[n] = True
                    masked_cnt += 1
                    q.append(n)
            if idx < 1560:
                n = idx + 40
                if not bg_mask[n] and _is_border_card_bg(*hsv_list[n]):
                    bg_mask[n] = True
                    masked_cnt += 1
                    q.append(n)
        if eff_style == "red" and masked_cnt > 960:
            bg_mask = [
                ((idx // 40) < 4 or (idx % 40) < 4 or (idx % 40) >= 36) and _is_border_card_bg(*hsv_list[idx])
                for idx in range(1600)
            ]
        elif masked_cnt > 1120:
            bg_mask = None

    for idx, p in enumerate(pxs):
        if mask_tl_badge:
            x, y = idx % 40, idx // 40
            if x < 10 and y < 10:
                continue
        if bg_mask is not None and bg_mask[idx]:
            continue
        if use_alpha:
            r, g, b, a = p
            if a < 180:
                continue
            h_deg, s, v = _rgb_to_hsv_simple(r, g, b)
        else:
            if hsv_list is not None:
                h_deg, s, v = hsv_list[idx]
            else:
                r, g, b = p[:3]
                h_deg, s, v = _rgb_to_hsv_simple(r, g, b)
        if skip_card_bg:
            if v > 0.96 and s < 0.06:
                continue
            if v > 0.85 and s > 0.35 and (46.0 <= h_deg <= 215.0):
                continue
            if eff_style == "red" and v > 0.84 and s > 0.52 and (h_deg <= 34.0 or h_deg >= 348.0):
                continue
        # 降权二次元通用肤色，放大发色/发饰/瞳色/球衣领口色区分度
        w = 0.15 if (5.0 <= h_deg <= 35.0 and 0.04 <= s <= 0.38 and v > 0.72) else 1.0
        if s < 0.14:
            bi = 192 + min(7, int(v * 8.0))
        else:
            hb = min(11, int(h_deg / 30.0))
            sb = min(3, int(s * 4.0))
            vb = min(3, int(v * 4.0))
            bi = hb * 16 + sb * 4 + vb
        bins[bi] += w
    tot = sum(bins) or 1.0
    return [x / tot for x in bins]


_extract_hsv_color_hist = extract_hsv_color_hist


def _bhattacharyya_sim(h1: list[float], h2: list[float]) -> float:
    return sum(math.sqrt(a * b) for a, b in zip(h1, h2))


class CharacterAvatarMatcher:
    """
    全量已实装球员头像纯 Pillow 模板匹配器（零第三方依赖、轻量内存缓存）：
    - 主模板：data/hoopgirls/heads/portrait_head_<id>_*.png（RGBA Alpha 掩码 NCC + 分区 HSV 颜色直方图）；
    - 补充模板：data/hoopgirls/card_avatars/<id>_*.png（中心裁切 RGB NCC）；
    - 同时构建 RGB、灰度亮度双归一化向量与「头部发色 + 球衣领口色」分区颜色直方图，
      实现实机正脸半身立绘、合成圆头照与「当日已借灰卡」全场景高精度识别！
    """

    def __init__(
        self,
        heads_dir: str = HEADS_DIR,
        card_avatars_dir: str = CARD_AVATARS_DIR,
        chars_file: str = CHAR_DB_FILE,
        size: int = 32,
    ):
        self.heads_dir = heads_dir
        self.card_avatars_dir = card_avatars_dir
        self.chars_file = chars_file
        self.size = int(size)
        self.chars_by_id: dict[int, dict] = {}
        self.unreleased_actor_ids: set[int] = set()
        # actor_id -> list of (source_tag, active_indices, rgb_unit_vec, luma_unit_vec)
        self.templates: dict[int, list[tuple[str, list[int], list[float], list[float]]]] = {}
        # actor_id -> list of (head_top_hist, jersey_bot_hist) —— 全服公平主轨只用透明底 portrait_head
        self.color_hist_templates: dict[int, list[tuple[list[float], list[float]]]] = {}
        # actor_id -> list of 24x24 RGB 零均值单位向量，仅作 color_hist 平局时的强像素结构 Tie-Breaker
        self._card_avatar_ncc_vecs: dict[int, list[list[float]]] = {}
        self._hist_np_cache_sig: Optional[tuple] = None
        self._hist_np_cache = None
        self._loaded = False

    def _add_template(self, actor_id: int, source_tag: str, pil_rgba, *, use_alpha_mask: bool) -> None:
        resample = getattr(getattr(Image, "Resampling", Image), "BILINEAR", 2)
        t = pil_rgba.convert("RGBA").resize((self.size, self.size), resample)
        pxs = img_pixels(t)
        idxs: list[int] = []
        rgb_vals: list[float] = []
        luma_vals: list[float] = []
        for idx, (r, g, b, a) in enumerate(pxs):
            if (not use_alpha_mask) or a > 140:
                idxs.append(idx)
                rgb_vals.extend((float(r), float(g), float(b)))
                luma_vals.append(0.299 * r + 0.587 * g + 0.114 * b)
        if len(idxs) < 20:
            return
        rm = sum(rgb_vals) / len(rgb_vals)
        rz = [v - rm for v in rgb_vals]
        rn = math.sqrt(sum(v * v for v in rz)) or 1.0
        rgb_unit = [v / rn for v in rz]

        lm = sum(luma_vals) / len(luma_vals)
        lz = [v - lm for v in luma_vals]
        ln = math.sqrt(sum(v * v for v in lz)) or 1.0
        luma_unit = [v / ln for v in lz]

        self.templates.setdefault(actor_id, []).append((source_tag, idxs, rgb_unit, luma_unit))

    def ensure_loaded(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        if Image is None:
            return

        if os.path.exists(self.chars_file):
            try:
                with open(self.chars_file, "r", encoding="utf-8") as f:
                    raw = json.load(f)
                items = raw.values() if isinstance(raw, dict) else raw
                for c in items:
                    if isinstance(c, dict) and c.get("kind") == "player" and "id" in c:
                        cid = int(c["id"])
                        self.chars_by_id[cid] = c
                        if c.get("released") is False:
                            self.unreleased_actor_ids.add(cid)
            except Exception:
                pass

        # 1. 加载全量官方 portrait_head_<id>_*.png（256x256 RGBA 透明底）
        if os.path.isdir(self.heads_dir):
            for p in sorted(glob.glob(os.path.join(self.heads_dir, "portrait_head_*.png"))):
                m = re.match(r"portrait_head_(\d+)(?:_(.+))?\.png$", os.path.basename(p))
                if not m:
                    continue
                aid = int(m.group(1))
                if aid not in self.chars_by_id and m.group(2):
                    self.chars_by_id[aid] = {"id": aid, "short_name": m.group(2)}
                try:
                    with Image.open(p) as im:
                        rgba = im.convert("RGBA")
                        self._add_template(aid, "head", rgba, use_alpha_mask=True)
                        hw, hh = rgba.size
                        if hw >= 32 and hh >= 32:
                            h_top = extract_hsv_color_hist(
                                rgba.crop((0, 0, hw, int(hh * 0.72))),
                                use_alpha=True,
                            )
                            h_bot = extract_hsv_color_hist(
                                rgba.crop((0, int(hh * 0.72), hw, hh)),
                                use_alpha=True,
                            )
                            self.color_hist_templates.setdefault(aid, []).append((h_top, h_bot))
                except Exception:
                    continue

        # 2. 兼容加载 card_avatars/<id>_*.png：
        #    严禁把带彩卡/红卡背景底噪的不透明实机裁片混入透明底 portrait_head 的 color_hist 主轨
        #    （否则该少数角色享有 +0.12~0.15 同域底噪红利，形成把其他角色吸成「毒岛/日向」的黑洞效应）。
        #    仅纳入：a) 像素 NCC 模板库（兼容灰卡与紧凑裁片）；b) 主轨平局时的强结构 Tie-Breaker 向量；
        #    c) 若某角色完全缺失 portrait_head，才回退补入 color_hist_templates。
        if os.path.isdir(self.card_avatars_dir):
            for p in sorted(glob.glob(os.path.join(self.card_avatars_dir, "*.png"))):
                bn = os.path.basename(p)
                m = re.match(r"(\d+)(?:_(.+))?\.png$", bn)
                if not m:
                    continue
                try:
                    with open(p, "rb") as _f:
                        _sha16 = hashlib.sha256(_f.read()).hexdigest()[:16]
                    if _sha16 in LEGACY_DIRTY_CARD_AVATAR_SHA256_PREFIXES:
                        continue
                except Exception:
                    continue
                aid = int(m.group(1))
                if aid not in self.chars_by_id and m.group(2):
                    self.chars_by_id[aid] = {"id": aid, "short_name": m.group(2).split("_")[0]}
                try:
                    with Image.open(p) as im:
                        rgb_im = im.convert("RGB")
                        w, h = rgb_im.size
                        crop = rgb_im.crop((int(w * 0.08), int(h * 0.06), int(w * 0.88), int(h * 0.78)))
                        self._add_template(aid, "card_avatar", crop, use_alpha_mask=False)
                        # 构建 24x24 像素结构平局校验向量（仅在公平直方图主轨 gap 不足时作高阈值决胜）
                        resample = getattr(getattr(Image, "Resampling", Image), "BILINEAR", 2)
                        s24 = rgb_im.resize((24, 24), resample)
                        v_raw = [float(ch_v) for px in img_pixels(s24) for ch_v in px]
                        if v_raw:
                            vm = sum(v_raw) / len(v_raw)
                            vz = [x - vm for x in v_raw]
                            vn = math.sqrt(sum(x * x for x in vz)) or 1.0
                            self._card_avatar_ncc_vecs.setdefault(aid, []).append([x / vn for x in vz])
                        # 仅当该角色完全没有官方透明底 portrait_head 时，才回退写入 color_hist_templates
                        if aid not in self.color_hist_templates and w >= 24 and h >= 24:
                            bg_style = "red" if "_red" in bn.lower() else "rainbow"
                            ch_top = extract_hsv_color_hist(
                                rgb_im.crop((0, 0, w, int(h * 0.68))),
                                use_alpha=False,
                                skip_card_bg=True,
                                mask_tl_badge=False,
                                bg_border_mode="full",
                                card_bg_style=bg_style,
                            )
                            ch_bot = extract_hsv_color_hist(
                                rgb_im.crop((0, int(h * 0.68), w, h)),
                                use_alpha=False,
                                skip_card_bg=True,
                                mask_tl_badge=False,
                                bg_border_mode="upper_sides",
                                card_bg_style=bg_style,
                            )
                            self.color_hist_templates.setdefault(aid, []).append((ch_top, ch_bot))
                except Exception:
                    continue

    def _get_color_hist_np_cache(self):
        """惰性构建 numpy sqrt 模板矩阵缓存（检测模板表变化自动重建，一次矩阵乘替代千次 Python 累加）。"""
        sig = (
            len(self.color_hist_templates),
            sum(len(v) for v in self.color_hist_templates.values()),
            tuple(sorted(self.unreleased_actor_ids)),
        )
        if self._hist_np_cache is not None and self._hist_np_cache_sig == sig:
            return self._hist_np_cache
        try:
            import numpy as np  # type: ignore

            aids: list[int] = []
            tops: list[list[float]] = []
            bots: list[list[float]] = []
            for aid, tlist in self.color_hist_templates.items():
                for t_top, t_bot in tlist:
                    aids.append(int(aid))
                    tops.append(t_top)
                    bots.append(t_bot)
            if not aids:
                return None
            top_mat = np.sqrt(np.maximum(np.asarray(tops, dtype=np.float32), 0.0))
            bot_mat = np.sqrt(np.maximum(np.asarray(bots, dtype=np.float32), 0.0))
            self._hist_np_cache = (aids, top_mat, bot_mat)
            self._hist_np_cache_sig = sig
            return self._hist_np_cache
        except Exception:
            return None

    def match_color_hist(
        self,
        top_crop,
        bot_crop=None,
        *,
        min_score: float = REAL_HIST_MATCH_MIN_SCORE,
        min_gap: float = REAL_HIST_MATCH_MIN_GAP,
        mask_tl_badge: bool = True,
        card_bg_style: str = "auto",
        top_candidates_out: Optional[list[tuple[float, int]]] = None,
    ) -> Optional[dict]:
        """
        使用「头部发色 + 球衣领口色」分区 HSV 直方图匹配实机正脸半身立绘（全服全员透明底公平主轨）。
        隔离未实装角色内鬼：released=False 的角色绝不压低已实装角色 gap，也不得以微弱优势抢认；
        仅当未实装角色以极高绝对分 (>=0.85) 且大幅领先已实装第一名 (>=0.08) 压倒性胜出时才放行，向前兼容未来新实装角色。
        """
        self.ensure_loaded()
        if Image is None or top_crop is None or not self.color_hist_templates:
            return None
        c_top = extract_hsv_color_hist(
            top_crop,
            use_alpha=False,
            skip_card_bg=True,
            mask_tl_badge=mask_tl_badge,
            bg_border_mode="full",
            card_bg_style=card_bg_style,
        )
        c_bot = (
            extract_hsv_color_hist(
                bot_crop,
                use_alpha=False,
                skip_card_bg=True,
                mask_tl_badge=False,
                bg_border_mode="upper_sides",
                card_bg_style=card_bg_style,
            )
            if bot_crop is not None
            else None
        )
        best_rel_sc, best_rel_aid = -1.0, 0
        second_rel_sc = -1.0
        best_unrel_sc, best_unrel_aid = -1.0, 0
        rel_scores: list[tuple[float, int]] = []

        np_cache = self._get_color_hist_np_cache()
        if np_cache is not None:
            import numpy as np  # type: ignore

            aids, top_mat, bot_mat = np_cache
            sq_top = np.sqrt(np.maximum(np.asarray(c_top, dtype=np.float32), 0.0))
            if c_bot is not None:
                sq_bot = np.sqrt(np.maximum(np.asarray(c_bot, dtype=np.float32), 0.0))
                sims = (0.65 * (top_mat @ sq_top) + 0.35 * (bot_mat @ sq_bot)).tolist()
            else:
                sims = (top_mat @ sq_top).tolist()
            actor_best_map: dict[int, float] = {}
            for aid, sc in zip(aids, sims):
                prev = actor_best_map.get(aid)
                if prev is None or sc > prev:
                    actor_best_map[aid] = sc
            for aid, actor_best in actor_best_map.items():
                if aid in self.unreleased_actor_ids:
                    if actor_best > best_unrel_sc:
                        best_unrel_sc, best_unrel_aid = actor_best, aid
                else:
                    if top_candidates_out is not None:
                        rel_scores.append((float(actor_best), int(aid)))
                    if actor_best > best_rel_sc:
                        second_rel_sc = best_rel_sc
                        best_rel_sc, best_rel_aid = actor_best, aid
                    elif actor_best > second_rel_sc:
                        second_rel_sc = actor_best
        else:
            for aid, tlist in self.color_hist_templates.items():
                actor_best = -1.0
                for t_top, t_bot in tlist:
                    if c_bot is not None:
                        sc = 0.65 * _bhattacharyya_sim(c_top, t_top) + 0.35 * _bhattacharyya_sim(c_bot, t_bot)
                    else:
                        sc = _bhattacharyya_sim(c_top, t_top)
                    if sc > actor_best:
                        actor_best = sc
                if aid in self.unreleased_actor_ids:
                    if actor_best > best_unrel_sc:
                        best_unrel_sc, best_unrel_aid = actor_best, aid
                else:
                    if top_candidates_out is not None:
                        rel_scores.append((float(actor_best), int(aid)))
                    if actor_best > best_rel_sc:
                        second_rel_sc = best_rel_sc
                        best_rel_sc, best_rel_aid = actor_best, aid
                    elif actor_best > second_rel_sc:
                        second_rel_sc = actor_best

        if top_candidates_out is not None and rel_scores:
            rel_scores.sort(reverse=True)
            top_candidates_out.extend(rel_scores[:3])

        # 仅在未实装角色压倒性胜出时作为新卡放行；否则严格在已实装角色中决胜，杜绝内鬼抢认与压死 gap
        if best_unrel_aid > 0 and best_unrel_sc >= 0.85 and (best_unrel_sc - max(best_rel_sc, 0.0)) >= 0.08:
            best_aid = best_unrel_aid
            best_score = best_unrel_sc
            gap = best_unrel_sc - max(best_rel_sc, 0.0)
        elif best_rel_aid > 0:
            best_aid = best_rel_aid
            best_score = best_rel_sc
            gap = best_rel_sc - max(second_rel_sc, 0.0)
        else:
            best_aid = best_unrel_aid
            best_score = best_unrel_sc
            gap = best_unrel_sc

        if best_aid <= 0 or best_score < min_score or gap < min_gap:
            return None
        meta = self.chars_by_id.get(best_aid, {})
        return {
            "actor_id": best_aid,
            "actor_name": str(meta.get("short_name") or best_aid),
            "confidence": round(best_score, 4),
            "gap": round(gap, 4),
            "template_source": "color_hist",
            "matched_in_gray": False,
        }

    def _tiebreak_with_card_avatar_ncc(
        self,
        av_crop,
        top_candidates: list[tuple[float, int]],
        *,
        min_hist_score: float,
        min_ncc: float = 0.72,
    ) -> Optional[dict]:
        """
        平局/胶着强结构复核器：仅当全服公平透明底主轨未决胜或 gap 胶着 (<0.04) 时调用，
        且只允许在紧咬主轨第一名 (分差 <= 0.03) 的 Top-3 候选内，用实机 card_avatar 的 24x24 RGB NCC 做高阈值决胜
        (min_ncc >= 0.72 且领先其他 card_avatar >= 0.10)，绝不让 card_avatar 跨界反杀其他角色。
        """
        if Image is None or av_crop is None or not top_candidates or not self._card_avatar_ncc_vecs:
            return None
        top1_sc = top_candidates[0][0]
        if top1_sc < min_hist_score:
            return None
        # 候选必须紧咬主轨第一名（分差 <= 0.03）
        cand_aids = [aid for sc, aid in top_candidates[:3] if (top1_sc - sc) <= 0.03 and aid in self._card_avatar_ncc_vecs]
        if not cand_aids:
            return None
        resample = getattr(getattr(Image, "Resampling", Image), "BILINEAR", 2)
        s24 = av_crop.convert("RGB").resize((24, 24), resample)
        v_raw = [float(ch_v) for px in img_pixels(s24) for ch_v in px]
        if not v_raw:
            return None
        vm = sum(v_raw) / len(v_raw)
        vz = [x - vm for x in v_raw]
        vn = math.sqrt(sum(x * x for x in vz)) or 1.0
        q_unit = [x / vn for x in vz]

        # 同时与全部 card_avatar 模板核对，确保获胜者在像素结构上不仅达到 min_ncc，且显著领先任何其他 card_avatar
        best_cand_ncc, best_cand_aid = -1.0, 0
        best_other_ncc = -1.0
        cand_set = set(cand_aids)
        for aid, vecs in self._card_avatar_ncc_vecs.items():
            if aid in self.unreleased_actor_ids:
                continue
            sc_a = max(sum(a * b for a, b in zip(q_unit, tv)) for tv in vecs)
            if aid in cand_set:
                if sc_a > best_cand_ncc:
                    if best_cand_aid > 0:
                        best_other_ncc = max(best_other_ncc, best_cand_ncc)
                    best_cand_ncc, best_cand_aid = sc_a, aid
                else:
                    best_other_ncc = max(best_other_ncc, sc_a)
            else:
                best_other_ncc = max(best_other_ncc, sc_a)

        if best_cand_aid <= 0 or best_cand_ncc < min_ncc or (best_cand_ncc - max(best_other_ncc, 0.0)) < 0.10:
            return None
        hist_sc = next((sc for sc, aid in top_candidates if aid == best_cand_aid), top1_sc)
        meta = self.chars_by_id.get(best_cand_aid, {})
        return {
            "actor_id": best_cand_aid,
            "actor_name": str(meta.get("short_name") or best_cand_aid),
            "confidence": round(hist_sc, 4),
            "gap": round(best_cand_ncc - max(best_other_ncc, 0.0), 4),
            "template_source": "color_hist+ncc_tiebreak",
            "matched_in_gray": False,
        }

    def match_real_card(
        self,
        card_img,
        *,
        is_gray: Optional[bool] = None,
        min_score: float = REAL_HIST_MATCH_MIN_SCORE,
        min_gap: float = REAL_HIST_MATCH_MIN_GAP,
        border_rank: Optional[int] = None,
    ) -> Optional[dict]:
        """匹配实机紧凑笔记卡（左上正脸半身立绘，按品阶分流去背、自动避开左上紫熊角标与灰卡降级）。"""
        self.ensure_loaded()
        if Image is None or card_img is None:
            return None
        bw, bh = card_img.size
        if bw < 40 or bh < 48:
            return None
        gray_flag = detect_card_borrowed_gray(card_img) if is_gray is None else bool(is_gray)
        top_crop = card_img.crop((int(bw * 0.09), int(bh * 0.08), int(bw * 0.39), int(bh * 0.34)))
        bot_crop = card_img.crop((int(bw * 0.09), int(bh * 0.35), int(bw * 0.41), int(bh * 0.48)))
        if gray_flag:
            # 实机灰卡常为半透明降饱和暗罩：优先尝试拉升饱和度与对比度后再跑颜色直方图，失败再退回灰度像素 NCC
            try:
                rgb_top = top_crop.convert("RGB")
                pxs = img_pixels(rgb_top.resize((20, 20)))
                has_tint = any((max(r, g, b) - min(r, g, b)) >= 14 for (r, g, b) in pxs)
                if has_tint:
                    def _boost_sat(im_c):
                        out_im = im_c.convert("RGB")
                        o_px = []
                        for r, g, b in img_pixels(out_im):
                            avg = (r + g + b) / 3.0
                            r2 = max(0, min(255, int(round(avg * 1.35 + (r - avg) * 3.0))))
                            g2 = max(0, min(255, int(round(avg * 1.35 + (g - avg) * 3.0))))
                            b2 = max(0, min(255, int(round(avg * 1.35 + (b - avg) * 3.0))))
                            o_px.append((r2, g2, b2))
                        res_im = Image.new("RGB", out_im.size)
                        res_im.putdata(o_px)
                        return res_im

                    boosted = self.match_color_hist(
                        _boost_sat(top_crop),
                        _boost_sat(bot_crop),
                        min_score=max(0.50, min_score - 0.04),
                        min_gap=min_gap,
                        mask_tl_badge=True,
                        card_bg_style="auto",
                    )
                    if boosted:
                        boosted["matched_in_gray"] = True
                        return boosted
            except Exception:
                pass
            av_crop = card_img.crop((int(bw * 0.06), int(bh * 0.06), int(bw * 0.44), int(bh * 0.46)))
            return self.match(av_crop, is_gray=True, min_score=0.42, min_gap=0.015)

        eff_br = int(border_rank) if border_rank is not None else classify_note_border_rank(card_img)
        if eff_br == 7:
            bg_style = "rainbow"
        elif eff_br == 6:
            bg_style = "red"
        else:
            bg_style = "auto"

        top_cands: list[tuple[float, int]] = []
        res = self.match_color_hist(
            top_crop,
            bot_crop,
            min_score=min_score,
            min_gap=min_gap,
            mask_tl_badge=True,
            card_bg_style=bg_style,
            top_candidates_out=top_cands,
        )
        if res is not None and float(res.get("gap", 0.0)) >= 0.04:
            return res
        # 仅当公平主轨未决胜或 gap 胶着 (<0.04) 时，启用高阈值像素结构复核器（min_ncc>=0.72, ncc_gap>=0.10）
        av_crop = card_img.crop((int(bw * 0.09), int(bh * 0.08), int(bw * 0.41), int(bh * 0.48)))
        tb = self._tiebreak_with_card_avatar_ncc(av_crop, top_cands, min_hist_score=min_score)
        return tb if tb is not None else res

    def match(
        self,
        crop_img,
        *,
        min_score: float = AVATAR_MATCH_MIN_SCORE,
        min_gap: float = AVATAR_MATCH_MIN_GAP,
        is_gray: Optional[bool] = None,
    ) -> Optional[dict]:
        self.ensure_loaded()
        if Image is None or crop_img is None or not self.templates:
            return None
        resample = getattr(getattr(Image, "Resampling", Image), "BILINEAR", 2)
        c = crop_img.convert("RGB").resize((self.size, self.size), resample)
        cpx = img_pixels(c)
        if not cpx:
            return None

        use_luma = detect_card_borrowed_gray(crop_img) if is_gray is None else bool(is_gray)

        # 按 actor_id 聚合最高分，避免同一角色 head 与 card_avatar 模板互相压低 gap；
        # 与 match_color_hist 对齐：隔离 released=False 未实装角色，防止灰卡退化像素 NCC 误认未实装内鬼（如 1044 伊吹）
        best_rel_sc, best_rel_aid, best_rel_src = -1.0, 0, ""
        second_rel_sc = -1.0
        best_unrel_sc, best_unrel_aid, best_unrel_src = -1.0, 0, ""

        for aid, tlist in self.templates.items():
            actor_best = -1.0
            actor_src = ""
            for src_tag, idxs, rgb_unit, luma_unit in tlist:
                if use_luma:
                    vals = [0.299 * cpx[i][0] + 0.587 * cpx[i][1] + 0.114 * cpx[i][2] for i in idxs]
                    mean = sum(vals) / len(vals)
                    z = [v - mean for v in vals]
                    norm = math.sqrt(sum(v * v for v in z)) or 1.0
                    sc = sum((zv / norm) * tv for zv, tv in zip(z, luma_unit))
                else:
                    vals: list[float] = []
                    for i in idxs:
                        r, g, b = cpx[i]
                        vals.extend((float(r), float(g), float(b)))
                    mean = sum(vals) / len(vals)
                    z = [v - mean for v in vals]
                    norm = math.sqrt(sum(v * v for v in z)) or 1.0
                    sc = sum((zv / norm) * tv for zv, tv in zip(z, rgb_unit))
                if sc > actor_best:
                    actor_best = sc
                    actor_src = src_tag
            if aid in self.unreleased_actor_ids:
                if actor_best > best_unrel_sc:
                    best_unrel_sc, best_unrel_aid, best_unrel_src = actor_best, aid, actor_src
            else:
                if actor_best > best_rel_sc:
                    second_rel_sc = best_rel_sc
                    best_rel_sc, best_rel_aid, best_rel_src = actor_best, aid, actor_src
                elif actor_best > second_rel_sc:
                    second_rel_sc = actor_best

        if best_unrel_aid > 0 and best_unrel_sc >= 0.85 and (best_unrel_sc - max(best_rel_sc, 0.0)) >= 0.08:
            best_aid, best_score, best_src = best_unrel_aid, best_unrel_sc, best_unrel_src
            gap = best_unrel_sc - max(best_rel_sc, 0.0)
        elif best_rel_aid > 0:
            best_aid, best_score, best_src = best_rel_aid, best_rel_sc, best_rel_src
            gap = best_rel_sc - max(second_rel_sc, 0.0)
        else:
            best_aid, best_score, best_src = best_unrel_aid, best_unrel_sc, best_unrel_src
            gap = best_unrel_sc

        if best_aid <= 0 or best_score < min_score or gap < min_gap:
            return None

        meta = self.chars_by_id.get(best_aid, {})
        return {
            "actor_id": best_aid,
            "actor_name": str(meta.get("short_name") or best_aid),
            "confidence": round(best_score, 4),
            "gap": round(gap, 4),
            "template_source": best_src,
            "matched_in_gray": use_luma,
        }


_DEFAULT_AVATAR_MATCHER: Optional[CharacterAvatarMatcher] = None


def get_default_avatar_matcher() -> CharacterAvatarMatcher:
    global _DEFAULT_AVATAR_MATCHER
    if _DEFAULT_AVATAR_MATCHER is None:
        _DEFAULT_AVATAR_MATCHER = CharacterAvatarMatcher()
    return _DEFAULT_AVATAR_MATCHER


def _match_note_digit_12x16(vals: list[float]) -> tuple[str, float, float]:
    """同时比对标准 12×16 点阵字模与实机无衬线 '1'/'7' 变体字模，返回最佳 (digit, score, gap)。"""
    return match_digit_12x16(vals, include_variants=True)


# ── 封闭词表特征识别（评分数字 / 品质边框 / 6 属性色 / 9 位置区域贴纸） ──

def _read_digits_with_polarity(sub_rgb, *, dark_fg: bool) -> tuple[str, float]:
    sw, sh = sub_rgb.size
    if sw < 10 or sh < 10:
        return "", 0.0
    spx = sub_rgb.load()
    # 估算背景亮度：同时采样左留白区与上下边沿，兼顾青蓝底、纯白底与合成测试浅灰底
    border_lumas: list[float] = []
    for x in range(1, max(2, sw - 1), max(1, sw // 12)):
        for y in (1, max(1, sh - 2)):
            r, g, b = spx[x, y]
            border_lumas.append(0.299 * r + 0.587 * g + 0.114 * b)
    for x in range(1, max(2, int(sw * 0.28)), max(1, sw // 18)):
        for y in (max(1, sh // 2),):
            r, g, b = spx[x, y]
            border_lumas.append(0.299 * r + 0.587 * g + 0.114 * b)
    border_lumas.sort()
    bg_luma = border_lumas[int(len(border_lumas) * 0.70)] if (border_lumas and dark_fg) else (
        border_lumas[int(len(border_lumas) * 0.30)] if border_lumas else (220.0 if dark_fg else 40.0)
    )

    # 裁剪上下 1~2px 避开外边框/折角粘连
    y0_in = 1 if sh >= 18 else 0
    y1_in = (sh - 2) if sh >= 22 else sh
    eff_h = max(8, y1_in - y0_in)

    # 自适应前景色阈值：兼容实机青蓝底灰蓝字 (luma~125~135)、白底灰蓝字、白描边黑字与合成纯黑字
    if dark_fg:
        fg_lumas: list[float] = []
        for x in range(max(0, int(sw * 0.10)), max(1, sw - 1)):
            for y in range(y0_in, y1_in):
                r, g, b = spx[x, y]
                lu = 0.299 * r + 0.587 * g + 0.114 * b
                if lu < bg_luma - 24.0:
                    fg_lumas.append(lu)
        if not fg_lumas:
            return "", 0.0
        fg_lumas.sort()
        fg_core = fg_lumas[max(0, int(len(fg_lumas) * 0.20))]
        thresh_dark = min(bg_luma - 22.0, (bg_luma + fg_core) * 0.52)
    else:
        # 仅当背景本身确实偏暗时才允许「深底亮字」分支，避免浅灰/纯白底把背景反色误当亮字覆盖真值
        if bg_luma >= 155.0:
            return "", 0.0
        thresh_dark = 0.0

    mask = Image.new("L", (sw, eff_h), 0)
    mpx = mask.load()
    col_counts = [0] * sw
    for x in range(sw):
        for y in range(eff_h):
            r, g, b = spx[x, y0_in + y]
            luma = 0.299 * r + 0.587 * g + 0.114 * b
            hit = (luma < thresh_dark) if dark_fg else (luma > max(175.0, bg_luma + 35.0))
            if hit:
                mpx[x, y] = 255
                col_counts[x] += 1

    # 先粗估字符实际高度（避免大留白框把 min_col 拉高削掉 '3' 的左横杠），再剥离左右 1px 抗锯齿毛刺
    row_counts = [0] * eff_h
    for y in range(eff_h):
        rc = 0
        for x in range(sw):
            if mpx[x, y]:
                rc += 1
        row_counts[y] = rc
    active_ys = [y for y, rc in enumerate(row_counts) if rc >= 2]
    est_glyph_h = (active_ys[-1] - active_ys[0] + 1) if active_ys else eff_h
    min_col = max(2, int(round(min(eff_h, est_glyph_h) * 0.14)))
    min_dw = max(2, int(round(min(eff_h, est_glyph_h) * 0.09)))
    min_dh = max(6, int(round(min(eff_h, est_glyph_h) * 0.40)))
    return segment_and_read_digits_12x16(
        mask,
        col_counts,
        min_col=min_col,
        max_gap=1,
        min_dw=min_dw,
        min_dh=min_dh,
        min_score=0.40,
        include_variants=True,
        binarize_input=False,
        edge_noise_margin=1,
        edge_noise_max_dw=max(3, int(round(eff_h * 0.14))),
        disambiguate_68_35=True,
    )


def read_score_number(crop_img, *, min_val: int = 50, max_val: int = 1200) -> Optional[int]:
    """
    复用 P1-A 12×16 点阵字模识别训练笔记评分数字（支持浅底深字与深底亮字双极性自适应）。
    小窗口（如 1098×618 下评分区高度 < 22px）仅在原图读空或疑似截断（<3 位数，如 606→60）时
    启用 2× BICUBIC 上采样兜底，既救回 15px 极小字号又避免覆盖原图已清晰读出的 3 位数。
    """
    if Image is None or crop_img is None:
        return None
    sub = crop_img.convert("RGB")

    def _scan_one(im_rgb) -> tuple[Optional[int], int, float]:
        bv: Optional[int] = None
        bl = 0
        bs = 0.0
        for dark_fg in (True, False):
            text, avg_sc = _read_digits_with_polarity(im_rgb, dark_fg=dark_fg)
            if text and 2 <= len(text) <= 4 and text.isdigit():
                val = int(text)
                if min_val <= val <= max_val and avg_sc > bs:
                    bv = val
                    bl = len(text)
                    bs = avg_sc
        return bv, bl, bs

    best_val, best_len, best_sc = _scan_one(sub)
    if (best_val is None or best_len < 3) and 0 < sub.size[0] and 0 < sub.size[1] < 22:
        resample = getattr(getattr(Image, "Resampling", Image), "BICUBIC", 3)
        up = sub.resize((sub.size[0] * 2, sub.size[1] * 2), resample)
        up_val, up_len, up_sc = _scan_one(up)
        if up_val is not None and (best_val is None or up_len > best_len or (up_len == best_len and up_sc > best_sc)):
            best_val = up_val
    return best_val


def _is_card_top_clipped_by_header(card_img) -> bool:
    """
    物理残卡防线：检测彩色边框卡片的顶边是否已滑入列表上方白色标题栏被截断。
    当顶边几乎全是低饱和纯白/浅灰（>=88%），而卡片底边仍存在明显彩色边框（>=25%）时，
    说明卡片顶部（含头像与右上位置贴纸）已被视口上缘裁切，必须拦截避免误认与幽灵分身。
    """
    if Image is None or card_img is None:
        return False
    rgb = card_img.convert("RGB")
    w, h = rgb.size
    if w < 24 or h < 24:
        return False
    px = rgb.load()
    bh = max(2, min(8, int(round(h * 0.035))))
    x0 = max(1, int(round(w * 0.08)))
    x1 = min(w - 1, int(round(w * 0.92)))
    if x1 <= x0:
        return False
    step_x = max(1, (x1 - x0) // 28)

    top_total = 0
    top_white = 0
    for y in range(0, bh):
        for x in range(x0, x1, step_x):
            r, g, b = px[x, y]
            _, s, v = _rgb_to_hsv_simple(r, g, b)
            top_total += 1
            if s <= 0.08 and v >= 0.90:
                top_white += 1
    if top_total == 0 or (top_white / float(top_total)) < 0.88:
        return False

    bot_total = 0
    bot_vivid = 0
    for y in range(max(0, h - bh), h):
        for x in range(x0, x1, step_x):
            r, g, b = px[x, y]
            _, s, v = _rgb_to_hsv_simple(r, g, b)
            bot_total += 1
            if s >= 0.30 and v >= 0.40:
                bot_vivid += 1
    return bot_total > 0 and (bot_vivid / float(bot_total)) >= 0.25


def classify_note_border_rank(card_img) -> int:
    """
    通过卡片外框边框色识别笔记品阶：
    7=彩（多色相虹彩）, 6=红, 5=金, 4=紫, 3=蓝, 2=绿, 1=银/白, 0=未知。
    """
    if Image is None or card_img is None:
        return 0
    rgb = card_img.convert("RGB")
    w, h = rgb.size
    if w < 16 or h < 16:
        return 0
    px = rgb.load()
    bw = max(2, min(8, int(round(w * 0.045))))
    bh = max(2, min(8, int(round(h * 0.045))))

    samples: list[tuple[int, int, int]] = []
    step_x = max(1, w // 36)
    step_y = max(1, h // 36)
    for y in range(0, bh):
        for x in range(0, w, step_x):
            samples.append(px[x, y])
    for y in range(h - bh, h):
        for x in range(0, w, step_x):
            samples.append(px[x, y])
    for y in range(bh, h - bh, step_y):
        for x in range(0, bw):
            samples.append(px[x, y])
        for x in range(w - bw, w):
            samples.append(px[x, y])

    if not samples:
        return 0

    hue_buckets = {"red": 0, "gold": 0, "green": 0, "cyan_blue": 0, "purple": 0}
    silver_white = 0
    total = float(len(samples))
    for r, g, b in samples:
        h_deg, s, v = _rgb_to_hsv_simple(r, g, b)
        if s >= 0.30 and v >= 0.40:
            if h_deg < 22 or h_deg >= 332:
                hue_buckets["red"] += 1
            elif 22 <= h_deg < 68:
                hue_buckets["gold"] += 1
            elif 68 <= h_deg < 165:
                hue_buckets["green"] += 1
            elif 165 <= h_deg < 252:
                hue_buckets["cyan_blue"] += 1
            else:
                hue_buckets["purple"] += 1
        elif s < 0.16 and v >= 0.65:
            silver_white += 1

    # 7 阶彩框：边框同时包含 >= 3 种高饱和色相（红/金/青蓝/紫等虹彩渐变），
    # 且整体高饱和占比 >= 40%、单一主导色相不超过饱和像素的 58%（防止单色红/金卡叠加底栏青蓝或立绘渗边误判为彩框）；
    # 兼容雪原新剧本「白内衬 + 顶边雪花」装帧：白边占比 >= 25% 且总高饱和 >= 24% 时，
    # 按饱和像素归一化校验 >= 3 种色相各占 >= 16% 且单一主色 <= 58%（单色雪原红/金卡仅 1~2 色相绝不误判，老白银卡饱和 < 5% 零误伤）。
    sat_total = sum(hue_buckets.values())
    active_hues = [k for k, cnt in hue_buckets.items() if (cnt / total) >= 0.09]
    if (
        len(active_hues) >= 3
        and sat_total > 0
        and (sat_total / total) >= 0.40
        and (max(hue_buckets.values()) / float(sat_total)) <= 0.58
    ):
        return 7
    if (
        sat_total > 0
        and (silver_white / total) >= 0.25
        and (sat_total / total) >= 0.24
        and (max(hue_buckets.values()) / float(sat_total)) <= 0.58
    ):
        norm_hues = [k for k, cnt in hue_buckets.items() if (cnt / float(sat_total)) >= 0.16]
        if len(norm_hues) >= 3:
            return 7
    # 单色边框按主导色相（占比最高且 >= 14%）判别，避免偏橙金框被红通道误抢占为 6 阶红
    best_rank = 0
    best_ratio = 0.0
    for h_key, h_rank in (
        ("red", 6),
        ("gold", 5),
        ("purple", 4),
        ("cyan_blue", 3),
        ("green", 2),
    ):
        ratio = hue_buckets[h_key] / total
        if ratio >= 0.14 and ratio > best_ratio:
            best_ratio = ratio
            best_rank = h_rank
    if best_rank:
        return best_rank
    if silver_white / total >= 0.35:
        return 1
    return 0


def calibrate_rank_from_score(score: int, border_rank: int = 0) -> int:
    """结合游戏实证评分阶梯与边框色输出校准品阶（1~7）。"""
    sc = int(score or 0)
    if sc >= 510:
        return 7
    if sc >= 340:
        return 6
    if sc >= 250:
        return 5
    if sc >= 180:
        return 4
    return int(border_rank) if 1 <= int(border_rank or 0) <= 7 else 3


def resolve_real_note_rank(score: int, border_rank: int) -> int:
    """
    实机品阶优先判定：
    - 游戏内 5 阶金框可达 376+ 分、6 阶红框可达 510~590+ 分也可低至 302 分，7 阶彩实机可低至 450~500 左右；
    - 物理分值下界防呆：460+ 分实机绝不可能是金/紫/蓝/绿卡，320+ 分实机绝不可能是紫/蓝/绿卡；
      拦截 7 阶彩卡虹彩流光闪青蓝偶发误判 br=3 引发的提前停或混排误报；
    - 检测到明确单色外框 (2~6) 且满足物理分值下界时优先信任 border_rank（仅 >=600 兜底判 7 阶彩）；
    - 检测到 7 阶彩框（已要求 3 色相+高饱和+无单一主色垄断）时信任 7 阶彩（仅拦截 <400 分极端误触）。
    """
    sc = int(score or 0)
    br = int(border_rank or 0)
    if sc >= 600:
        return 7
    if sc >= 460 and 0 < br <= 5:
        return calibrate_rank_from_score(sc, border_rank=0)
    if sc >= 320 and 0 < br <= 4:
        return calibrate_rank_from_score(sc, border_rank=0)
    if 2 <= br <= 6:
        return br
    if br == 7:
        return 7 if sc >= 400 else calibrate_rank_from_score(sc, border_rank=0)
    return calibrate_rank_from_score(sc, border_rank=br)


def classify_stat_badge_color(r: int, g: int, b: int) -> Optional[int]:
    """根据 RGB 颜色原型判别 6 维属性徽章 ID（101~106），低饱和灰/白返回 None。"""
    _, s, v = _rgb_to_hsv_simple(r, g, b)
    if s < 0.28 or v < 0.30:
        return None
    best_id: Optional[int] = None
    best_dist = 9999.0
    for sid, (pr, pg, pb) in STAT_COLOR_PROTOTYPES.items():
        dist = math.sqrt((r - pr) ** 2 + (g - pg) ** 2 + (b - pb) ** 2)
        if dist < best_dist:
            best_dist = dist
            best_id = sid
    return best_id if best_dist <= 96.0 else None


def detect_card_stat_badges(strip_img) -> dict:
    """
    扫描卡片底部/中部属性徽章条，提取 6 维属性列表（stat_ids）及金框上限徽章（cap_ids）。
    """
    if Image is None or strip_img is None:
        return {"stat_ids": [], "cap_ids": []}
    rgb = strip_img.convert("RGB")
    w, h = rgb.size
    if w < 16 or h < 8:
        return {"stat_ids": [], "cap_ids": []}
    px = rgb.load()

    # 沿 x 轴寻找高饱和属性色块团
    col_hits: list[Optional[int]] = []
    col_gold_top: list[bool] = []
    y_mid0 = max(0, int(h * 0.25))
    y_mid1 = min(h, int(h * 0.78))
    y_top1 = max(1, int(h * 0.22))
    for x in range(w):
        votes: dict[int, int] = {}
        for y in range(y_mid0, y_mid1):
            r, g, b = px[x, y]
            sid = classify_stat_badge_color(r, g, b)
            if sid is not None:
                votes[sid] = votes.get(sid, 0) + 1
        top_gold = False
        for y in range(0, y_top1):
            r, g, b = px[x, y]
            if r > 220 and g > 175 and b < 85:
                top_gold = True
                break
        col_gold_top.append(top_gold)
        if votes:
            best_sid, cnt = max(votes.items(), key=lambda kv: kv[1])
            col_hits.append(best_sid if cnt >= max(2, (y_mid1 - y_mid0) // 3) else None)
        else:
            col_hits.append(None)

    # 聚合同类连续色块
    blobs: list[tuple[int, int, int, bool]] = []
    min_bw = max(4, int(w * 0.05))
    i = 0
    while i < w:
        sid = col_hits[i]
        if sid is None:
            i += 1
            continue
        j = i
        gold_cols = 0
        while j < w and col_hits[j] == sid:
            if col_gold_top[j]:
                gold_cols += 1
            j += 1
        bw = j - i
        if bw >= min_bw:
            is_cap = gold_cols >= max(2, bw // 2) and sid != 105
            # 对运控(黄色)通过上下亮金边框额外亮度/双边确认区分
            if sid == 105 and gold_cols >= max(2, int(bw * 0.7)):
                bot_gold = sum(
                    1
                    for xx in range(i, j)
                    for yy in range(max(0, h - y_top1), h)
                    if px[xx, yy][0] > 220 and px[xx, yy][1] > 175 and px[xx, yy][2] < 85
                )
                is_cap = bot_gold >= max(2, bw // 2)
            blobs.append((i, j, sid, is_cap))
        i = j

    stat_ids: list[int] = []
    cap_ids: list[int] = []
    for _, _, sid, is_cap in blobs[:4]:
        if is_cap:
            if sid not in cap_ids:
                cap_ids.append(sid)
        else:
            if sid not in stat_ids:
                stat_ids.append(sid)
    return {"stat_ids": stat_ids, "cap_ids": cap_ids}


def normalize_position_zone_sticker(raw_text: str) -> str:
    """将文本严格归一化到 9 位置/区域贴纸封闭词表，不在词表内返回空串。"""
    cleaned = clean_ocr_text(raw_text)
    if not cleaned:
        return ""
    low = cleaned.lower().replace(" ", "")
    if low in POSITION_ZONE_ALIASES:
        return POSITION_ZONE_ALIASES[low]
    for k, v in POSITION_ZONE_ALIASES.items():
        if k in low and len(k) >= 2:
            return v
    matched = match_known_nickname(cleaned, list(POSITION_ZONE_ALIASES.keys()), min_similarity=0.65)
    if matched.get("matched"):
        return POSITION_ZONE_ALIASES.get(matched["name"].lower(), "")
    return ""


def classify_position_zone_sticker(sticker_img, *, ocr_engine: Optional[LocalOcrEngine] = None) -> str:
    """
    识别卡片上的 9 位置/区域贴纸（封闭词表：PG / SG / SF / PF / C / 内线 / 中距离 / 三分 / 快攻）：
    1. 优先裁出贴纸本体色块再用纯 Pillow 8×10 大写字母点阵识别 PG/SG/SF/PF/C（零 OCR 耗时 <0.5ms）；
    2. 仅在存在清晰贴纸前景对比度且提供 local_ocr 时用封闭词表纠偏中文区域贴纸（避免空白区域浪费 WinRT OCR）；
    3. 兜底通过区域贴纸主色块原型识别 4 大区域标签。
    """
    if Image is None or sticker_img is None:
        return ""
    rgb = sticker_img.convert("RGB")
    sw, sh = rgb.size
    if sw < 10 or sh < 8:
        return ""

    # 尝试裁出深色/彩色贴纸本体区域，剥离外围浅灰白卡底边，防止亮底误并入亮字
    spx_raw = rgb.load()
    xs_in: list[int] = []
    ys_in: list[int] = []
    for y in range(sh):
        for x in range(sw):
            r, g, b = spx_raw[x, y]
            luma = 0.299 * r + 0.587 * g + 0.114 * b
            _, sat, _ = _rgb_to_hsv_simple(r, g, b)
            if luma < 200.0 or sat >= 0.22:
                xs_in.append(x)
                ys_in.append(y)
    if len(xs_in) >= max(24, int(sw * sh * 0.12)):
        bx0, bx1 = min(xs_in), max(xs_in) + 1
        by0, by1 = min(ys_in), max(ys_in) + 1
        if (bx1 - bx0) >= 10 and (by1 - by0) >= 8:
            rgb = rgb.crop((bx0, by0, bx1, by1))
            sw, sh = rgb.size
    else:
        # 区域基本为纯白卡底、无贴纸，直接短路返回（绝不浪费 OCR）
        return ""

    # 1. 尝试字母点阵（亮字或深字）
    spx = rgb.load()
    resample = getattr(getattr(Image, "Resampling", Image), "BILINEAR", 2)
    best_pos = ""
    best_pos_sc = 0.0
    for dark_fg in (False, True):
        mask = Image.new("L", (sw, sh), 0)
        mpx = mask.load()
        col_cnt = [0] * sw
        for x in range(sw):
            for y in range(sh):
                r, g, b = spx[x, y]
                luma = 0.299 * r + 0.587 * g + 0.114 * b
                hit = (luma < 95.0) if dark_fg else (luma > 205.0)
                if hit:
                    mpx[x, y] = 255
                    col_cnt[x] += 1
        min_col = max(2, int(sh * 0.20))
        spans: list[tuple[int, int]] = []
        for x, c in enumerate(col_cnt):
            if c >= min_col:
                if not spans or x - spans[-1][1] > 1:
                    spans.append((x, x))
                else:
                    spans[-1] = (spans[-1][0], x)
        letters: list[str] = []
        scs: list[float] = []
        for s, e in spans:
            if (e - s + 1) < max(3, int(sh * 0.18)):
                continue
            sub_m = mask.crop((s, 0, e + 1, sh))
            bb = sub_m.getbbox()
            if not bb or (bb[3] - bb[1]) < max(5, int(sh * 0.35)):
                continue
            lc = sub_m.crop(bb).resize((8, 10), resample)
            bits = [1.0 if v > 110 else 0.0 for v in img_pixels(lc)]
            ch, sc, _ = _match_pos_letter_8x10(bits)
            if sc >= 0.58 and ch in _POS_LETTER_VECS:
                letters.append(ch)
                scs.append(sc)
        cand = "".join(letters)
        if cand in ("PG", "SG", "SF", "PF", "C"):
            avg_sc = sum(scs) / len(scs)
            if avg_sc > best_pos_sc:
                best_pos = cand
                best_pos_sc = avg_sc

    if best_pos:
        return best_pos

    # 2. 区域贴纸颜色特征识别（先于外部 OCR，避免纯色贴纸浪费 OCR 调用）
    sat_pxs = [
        (r, g, b)
        for (r, g, b) in img_pixels(rgb.resize((16, 10)))
        if _rgb_to_hsv_simple(r, g, b)[1] >= 0.35 and _rgb_to_hsv_simple(r, g, b)[2] >= 0.35
    ]
    if len(sat_pxs) >= 24:
        ar = sum(p[0] for p in sat_pxs) / len(sat_pxs)
        ag = sum(p[1] for p in sat_pxs) / len(sat_pxs)
        ab = sum(p[2] for p in sat_pxs) / len(sat_pxs)
        best_zone = ""
        best_dist = 9999.0
        for zname, (zr, zg, zb) in ZONE_COLOR_PROTOTYPES.items():
            d = math.sqrt((ar - zr) ** 2 + (ag - zg) ** 2 + (ab - zb) ** 2)
            if d < best_dist:
                best_dist = d
                best_zone = zname
        if best_dist <= 65.0:
            return best_zone

    # 3. 若贴纸内确实含高对比文字笔画且注入了/系统可用 local_ocr，用封闭词表归一化
    if ocr_engine is not None:
        gray_pxs = img_pixels(rgb.convert("L"))
        if gray_pxs and (max(gray_pxs) - min(gray_pxs)) >= 55:
            ores = ocr_engine.recognize_text(rgb)
            if ores.get("ok") and ores.get("text"):
                norm_tok = normalize_position_zone_sticker(ores["text"])
                if norm_tok:
                    return norm_tok

    return ""


# ── 4 大入口纯只读画面扫描器 ──

def _sample_pill_blue_score(px, w: int, h: int, cx: int, cy: int) -> tuple[float, float, float, float]:
    """采样 5×5 均值返回 (blue_score, r_avg, g_avg, b_avg)。"""
    cx = max(2, min(w - 3, int(cx)))
    cy = max(2, min(h - 3, int(cy)))
    r_sum = g_sum = b_sum = 0
    cnt = 0
    for dy in (-2, -1, 0, 1, 2):
        for dx in (-2, -1, 0, 1, 2):
            r, g, b = px[cx + dx, cy + dy]
            r_sum += r
            g_sum += g
            b_sum += b
            cnt += 1
    r_avg = r_sum / float(cnt)
    g_avg = g_sum / float(cnt)
    b_avg = b_sum / float(cnt)
    blue_sc = ((b_avg - r_avg) + 0.35 * (b_avg - g_avg)) if ((b_avg - r_avg) > 85.0 and b_avg > 165.0) else 0.0
    return blue_sc, r_avg, g_avg, b_avg


def detect_formation_tab(img) -> Optional[str]:
    """
    0ms 锁定 `formation_train_note_select_view` 右上「我的 / 好友 / 协会」三栏激活态 Tab。
    优先按 Unity Match-Height 右锚定坐标多点采样（自动避开白色汉字，原生兼容 16:9 / 21:9 / 无黑边宽屏），
    未命中时回退至经典 16:9 相对坐标（兼容合成单测）。
    返回 "own" | "friend" | "guild" | None。
    """
    if Image is None or img is None:
        return None
    norm = normalize_game_frame(img)
    w, h = norm.size
    if w < 320 or h < 180:
        return None
    px = norm.load()
    sx, sy, extra = note_ui_scale(w, h)

    # 1. 实机右锚定三枚胶囊检测（在每枚胶囊中心左右 ±48*sx 多点取最蓝像素，避开白色文字）
    best_real_tab: Optional[str] = None
    best_real_sc = 0.0
    inactive_gray_cnt = 0
    for tab_name, x1920, y1080 in FORMATION_TAB_PILLS_1080_RIGHT:
        cx_base = x1920 * sx + extra
        cy = int(round(y1080 * sy))
        tab_best_blue = 0.0
        tab_gray_hit = False
        for dx1080 in (-48.0, 0.0, 48.0):
            sc, r_a, g_a, b_a = _sample_pill_blue_score(px, w, h, int(round(cx_base + dx1080 * sx)), cy)
            if sc > tab_best_blue:
                tab_best_blue = sc
            if abs(b_a - r_a) < 28.0 and 155.0 <= g_a <= 235.0 and 155.0 <= b_a <= 240.0:
                tab_gray_hit = True
        if tab_best_blue > best_real_sc:
            best_real_sc = tab_best_blue
            best_real_tab = tab_name
        elif tab_best_blue == 0.0 and tab_gray_hit:
            inactive_gray_cnt += 1

    # 实机选笔记三栏必为 1 枚亮蓝 + 2 枚浅灰胶囊（极高特异性，零误触发）
    if best_real_tab is not None and best_real_sc >= 120.0 and inactive_gray_cnt >= 2:
        return best_real_tab

    # 2. 经典 16:9 相对坐标回退（兼容旧合成单测；要求另 2 枚非选中胶囊为浅灰/近白，杜绝笔记库右上角蓝天背景误触发）
    best_tab: Optional[str] = None
    best_blue_score = 0.0
    classic_gray_cnt = 0
    for tab_name, rx, ry in FORMATION_TAB_PILLS:
        cx = max(2, min(w - 3, int(round(rx * w))))
        cy = max(2, min(h - 3, int(round(ry * h))))
        blue_sc, r_a, g_a, b_a = _sample_pill_blue_score(px, w, h, cx, cy)
        if blue_sc > best_blue_score:
            best_blue_score = blue_sc
            best_tab = tab_name
        elif blue_sc == 0.0 and abs(b_a - r_a) < 35.0 and g_a > 140.0 and b_a > 140.0:
            classic_gray_cnt += 1
    if best_tab is not None and classic_gray_cnt >= 2:
        return best_tab
    return None


# ── 实机万能「4 线水平黑框」跨分辨率自适应锚定引擎 ──

def detect_real_stat_box_rows(
    img,
    x0: int,
    x1: int,
    y_min: int,
    y_max: int,
    *,
    min_box_h: float,
    max_box_h: float,
    min_run_px: float = 0.0,
    min_dark_ratio: float = 0.28,
    luma_thresh: float = 165.0,
) -> list[tuple[int, int, int, int]]:
    """
    扫描 [x0, x1] × [y_min, y_max] 内卡片中部两行属性表格的 4 条水平深墨蓝细框线 (y1, y2, y3, y4)：
    - 使用「连续水平暗线段长度（run-length）」精准分离连续卡片框线与零散文字笔画，
      彻底免疫 720p/1080p/2K/宽屏缩放抗锯齿灰化与文字行干扰！
    - 不依赖卡片外框颜色（通杀彩/红/金/紫/蓝/绿/白全部品阶）与滚动偏移，自动过滤残卡！
    - 自动使用可选 numpy 向量化加速（~15ms，快 12×）；无 numpy 环境走纯 Pillow 灰度粗筛加速路径。
    """
    w, h = img.size
    x0 = max(0, min(w - 1, int(x0)))
    x1 = max(x0 + 1, min(w, int(x1)))
    y_min = max(2, min(h - 3, int(y_min)))
    y_max = max(y_min + 1, min(h - 2, int(y_max)))
    span_w = x1 - x0
    step_x = 2 if span_w >= 400 else 1
    req_run_samples = max(14, int(round((min_run_px if min_run_px > 0 else span_w * min_dark_ratio * 0.5) / float(step_x))))

    line_ys: list[int] = []
    row_masks: dict[int, bytearray] = {}
    used_numpy = False
    try:
        import numpy as np  # type: ignore

        strip = img.crop((x0, y_min - 2, x1, y_max + 2)).convert("RGB")
        arr = np.asarray(strip)[:, ::step_x, :]
        if arr.shape[0] > 4 and arr.shape[1] >= req_run_samples:
            r = arr[:, :, 0].astype(np.int32)
            g = arr[:, :, 1].astype(np.int32)
            b = arr[:, :, 2].astype(np.int32)
            chroma = np.maximum(np.maximum(r, g), b) - np.minimum(np.minimum(r, g), b)
            lu = 77 * r + 150 * g + 29 * b
            mid_c = chroma[2:-2] < 85
            mid_lu = lu[2:-2]
            luma_t_i = int(round(luma_thresh * 256.0))
            vert_diff = np.maximum(lu[:-4], lu[4:]) - mid_lu
            edge_ok = vert_diff >= 5632
            deep_edge_ok = (mid_lu < 19200) & (vert_diff >= 3584)
            # 兼容 720p/618p 小窗抗锯齿：① 彩卡底边紧贴青蓝评分条导致的 chroma 90~120 强边缘；② 细灰线轻微灰化至 luma 166~182（要求相邻 ±1px 不存在显著更暗的真黑线，严禁吸入中间白隙）
            colored_edge_ok = (chroma[2:-2] < 125) & (mid_lu < min(luma_t_i, 39680)) & (vert_diff >= 9216)
            no_darker_neighbor = (mid_lu - np.minimum(lu[1:-3], lu[3:-1])) <= 6144
            aa_thin_edge_ok = (chroma[2:-2] < 45) & (mid_lu < max(luma_t_i, 46592)) & (vert_diff >= 12288) & no_darker_neighbor
            hits = (mid_c & (((mid_lu < luma_t_i) & edge_ok) | deep_edge_ok)) | colored_edge_ok | aa_thin_edge_ok
            bridged = hits.copy()
            if bridged.shape[1] >= 3:
                bridged[:, 1:-1] |= (hits[:, :-2] & hits[:, 2:])
            cand_rows = np.where(bridged.sum(axis=1) >= req_run_samples)[0]
            for ri in cand_rows:
                rb = bridged[ri]
                d = np.diff(np.concatenate(([0], rb.view(np.int8), [0])))
                starts = np.where(d == 1)[0]
                ends = np.where(d == -1)[0]
                if len(starts) and int((ends - starts).max()) >= req_run_samples:
                    yy = y_min + int(ri)
                    line_ys.append(yy)
                    row_masks[yy] = bytearray(rb.astype(np.uint8).tobytes())
            used_numpy = True
    except Exception:
        used_numpy = False

    if not used_numpy:
        px = img.load()
        xs = list(range(x0, x1, step_x))
        if not xs:
            return []
        n_xs = len(xs)
        # 纯 Pillow C 层灰度粗筛：先用 LUT 统计每行暗像素数，直接跳过 80%+ 不可能含框线的行
        gray_strip = img.crop((x0, y_min, x1, y_max)).convert("L")
        if step_x > 1:
            gray_strip = gray_strip.resize((max(1, n_xs), y_max - y_min), getattr(getattr(Image, "Resampling", Image), "NEAREST", 0))
        g_w, g_h = gray_strip.size
        lt_int = min(255, int(max(luma_thresh, 182.0)) + 6)
        bin_bytes = gray_strip.point(lambda v: 1 if v < lt_int else 0).tobytes()
        min_dark_prefilter = max(8, req_run_samples - 3)

        for yi in range(g_h):
            row_slice = bin_bytes[yi * g_w : (yi + 1) * g_w]
            if row_slice.count(1) < min_dark_prefilter:
                continue
            y = y_min + yi
            cur_run = 0
            best_run = 0
            gap_allow = 0
            raw_hits = bytearray(n_xs)
            for ci, x in enumerate(xs):
                r, g, b = px[x, y]
                hit = False
                ch_px = max(r, g, b) - min(r, g, b)
                if ch_px < 125:
                    lu = 0.299 * r + 0.587 * g + 0.114 * b
                    if lu < max(luma_thresh, 182.0):
                        r_u, g_u, b_u = px[x, y - 2]
                        r_d, g_d, b_d = px[x, y + 2]
                        lu_u = 0.299 * r_u + 0.587 * g_u + 0.114 * b_u
                        lu_d = 0.299 * r_d + 0.587 * g_d + 0.114 * b_d
                        vdiff = max(lu_u, lu_d) - lu
                        if ch_px < 85 and lu < luma_thresh and (vdiff >= 22.0 or (lu < 75.0 and vdiff >= 14.0)):
                            hit = True
                        elif lu < min(luma_thresh, 155.0) and vdiff >= 36.0:
                            hit = True
                        elif ch_px < 45 and vdiff >= 48.0:
                            ru1, gu1, bu1 = px[x, y - 1]
                            rd1, gd1, bd1 = px[x, y + 1]
                            min_adj = min(0.299 * ru1 + 0.587 * gu1 + 0.114 * bu1, 0.299 * rd1 + 0.587 * gd1 + 0.114 * bd1)
                            if (lu - min_adj) <= 24.0:
                                hit = True
                if hit:
                    raw_hits[ci] = 1
                    cur_run += 1 + gap_allow
                    gap_allow = 0
                    if cur_run > best_run:
                        best_run = cur_run
                else:
                    if cur_run > 0 and gap_allow < 1:
                        gap_allow += 1
                    else:
                        cur_run = 0
                        gap_allow = 0
            if best_run >= req_run_samples:
                # 与 numpy 路径一致：桥接单点 1-sample 抗锯齿缺口
                for ci in range(1, n_xs - 1):
                    if not raw_hits[ci] and raw_hits[ci - 1] and raw_hits[ci + 1]:
                        raw_hits[ci] = 1
                line_ys.append(y)
                row_masks[y] = raw_hits

    if len(line_ys) < 4:
        return []

    # 聚类紧邻像素行（仅合并 1px 相邻粗线，绝不跨过 2px 中间线隙），并合并每条窄带的水平掩码
    bands: list[int] = []
    band_masks: list[bytearray] = []
    prev = -999
    for y in line_ys:
        rm = row_masks[y]
        if y - prev > 1:
            bands.append(y)
            band_masks.append(bytearray(rm))
        else:
            bm = band_masks[-1]
            for ci, v in enumerate(rm):
                if v:
                    bm[ci] = 1
        prev = y

    px_check = img.load()

    def _quad_aligned_and_bright(bi: int, bj: int, bk: int, bm: int) -> bool:
        """
        四线同列 X 对齐 + 盒内亮底双重校验：
        1. 要求 y1 与 y4 在同一水平区间内存在 >= req_run_samples 的连续重叠段，且 y2/y3 在该段命中率 >= 70%
           （彻底杜绝右侧深色 Q 版头像产生的 3 条短暗线跨列勾结左侧 stat_box 顶边 y1 并吞掉整行真卡）；
        2. 要求两行属性盒内部中线亮度显著高于黑框线（兼容当日已借灰卡，同时拦截纯黑方块/黑发伪造 4 线）。
        """
        m1, m2, m3, m4 = band_masks[bi], band_masks[bj], band_masks[bk], band_masks[bm]
        n_cols = len(m1)
        if n_cols < req_run_samples:
            return False
        y1_c, y2_c, y3_c, y4_c = bands[bi], bands[bj], bands[bk], bands[bm]
        mid1 = (y1_c + y2_c) // 2
        mid2 = (y3_c + y4_c) // 2

        spans_14: list[tuple[int, int]] = []
        s_idx = -1
        gap_cnt = 0
        for ci in range(n_cols):
            if m1[ci] and m4[ci]:
                if s_idx < 0:
                    s_idx = ci
                gap_cnt = 0
            else:
                if s_idx >= 0:
                    if gap_cnt < 1:
                        gap_cnt += 1
                    else:
                        e_idx = ci - gap_cnt - 1
                        if (e_idx - s_idx + 1) >= req_run_samples:
                            spans_14.append((s_idx, e_idx))
                        s_idx = -1
                        gap_cnt = 0
        if s_idx >= 0:
            e_idx = n_cols - 1 - gap_cnt
            if (e_idx - s_idx + 1) >= req_run_samples:
                spans_14.append((s_idx, e_idx))

        for s_c, e_c in spans_14:
            span_len = e_c - s_c + 1
            if sum(m2[s_c : e_c + 1]) < span_len * 0.70:
                continue
            if sum(m3[s_c : e_c + 1]) < span_len * 0.70:
                continue
            # 抽检 16 个内部采样点，验证两栏盒内亮底明显亮于框线（70 分位自动避开属性文字笔画）
            in_s = s_c + 1
            in_e = e_c - 1
            if in_e <= in_s:
                continue
            sample_step = max(1, (in_e - in_s) // 16)
            line_lus: list[float] = []
            mid1_lus: list[float] = []
            mid2_lus: list[float] = []
            for ci in range(in_s, in_e + 1, sample_step):
                xx = x0 + ci * step_x
                if xx >= w:
                    break
                r1, g1, b1 = px_check[xx, y1_c]
                r4, g4, b4 = px_check[xx, y4_c]
                line_lus.append(0.299 * r1 + 0.587 * g1 + 0.114 * b1)
                line_lus.append(0.299 * r4 + 0.587 * g4 + 0.114 * b4)
                rm1, gm1, bm1 = px_check[xx, mid1]
                rm2, gm2, bm2 = px_check[xx, mid2]
                mid1_lus.append(0.299 * rm1 + 0.587 * gm1 + 0.114 * bm1)
                mid2_lus.append(0.299 * rm2 + 0.587 * gm2 + 0.114 * bm2)
            if not line_lus or not mid1_lus or not mid2_lus:
                continue
            line_lus.sort()
            mid1_lus.sort()
            mid2_lus.sort()
            line_med = line_lus[len(line_lus) // 2]
            m1_p70 = mid1_lus[min(len(mid1_lus) - 1, int(len(mid1_lus) * 0.70))]
            m2_p70 = mid2_lus[min(len(mid2_lus) - 1, int(len(mid2_lus) * 0.70))]
            if (m1_p70 - line_med) >= 22.0 and (m2_p70 - line_med) >= 22.0:
                return True
        return False

    rows: list[tuple[int, int, int, int]] = []
    n = len(bands)
    i = 0
    while i <= n - 4:
        y1 = bands[i]
        matched: Optional[tuple[int, int, int, int]] = None
        # 允许少量干扰细线插在中间，在后续最多 6 条线内匹配精确四元组，并通过同列对齐 + 亮底校验
        for j in range(i + 1, min(n, i + 6)):
            d1 = bands[j] - y1
            if d1 < min_box_h * 0.34 or d1 > max_box_h * 0.58:
                continue
            for k in range(j + 1, min(n, j + 4)):
                gap = bands[k] - bands[j]
                if gap < 2 or gap > max(12, int(round(max_box_h * 0.20))):
                    continue
                for m in range(k + 1, min(n, k + 5)):
                    d2 = bands[m] - bands[k]
                    hbox = bands[m] - y1
                    if (
                        min_box_h <= hbox <= max_box_h
                        and abs(d1 - d2) <= max(4, int(round(hbox * 0.09)))
                        and _quad_aligned_and_bright(i, j, k, m)
                    ):
                        matched = (y1, bands[j], bands[k], bands[m])
                        i = m + 1
                        break
                if matched:
                    break
            if matched:
                break
        if matched:
            rows.append(matched)
        else:
            i += 1
    return rows


_detect_real_stat_box_rows = detect_real_stat_box_rows


def _detect_stat_box_cols_on_row(
    img,
    y1: int,
    y4: int,
    x0: int,
    x1: int,
    *,
    expected_w: float,
    luma_thresh: float = 175.0,
) -> list[tuple[int, int]]:
    """
    在已锁定的 4 线行 (y1, y4) 上沿水平线探测每一张卡片 `stat_box` 的精确左右边界 [(bx0, bx1), ...]。
    完全免疫宽屏左/中/右锚定差异与任意分辨率缩放！
    """
    w, h = img.size
    x0 = max(0, min(w - 1, int(x0)))
    x1 = max(x0 + 1, min(w, int(x1)))
    min_w = max(30, int(round(expected_w * 0.78)))
    max_w = max(min_w + 10, int(round(expected_w * 1.24)))
    bridge_gap = max(3, int(round(expected_w * 0.035)))

    # ── numpy 向量化快轨（一次裁取 y1/y4 附近 7 行窄条带，耗时 <1ms）──
    try:
        import numpy as np  # type: ignore

        def _row_line_mask(yc: int, *, include_green_check: bool = False):
            ya = max(0, yc - 3)
            yb = min(h, yc + 4)
            band = np.asarray(img.crop((x0, ya, x1, yb)), dtype=np.float32)  # (H_b, W_b, 3)
            r_b, g_b, b_b = band[:, :, 0], band[:, :, 1], band[:, :, 2]
            ch_b = np.maximum(np.maximum(r_b, g_b), b_b) - np.minimum(np.minimum(r_b, g_b), b_b)
            lu_b = 0.299 * r_b + 0.587 * g_b + 0.114 * b_b
            hit = np.zeros(x1 - x0, dtype=np.bool_)
            for dy in (-1, 0, 1):
                yy = yc + dy
                if not (0 <= yy < h):
                    continue
                li = yy - ya
                lu = lu_b[li]
                ch = ch_b[li]
                has_ud = (2 <= yy < h - 2) and (li - 2 >= 0) and (li + 2 < band.shape[0])
                if has_ud:
                    vdiff = np.maximum(lu_b[li - 2], lu_b[li + 2]) - lu
                    m1 = (lu < luma_thresh) & (ch < 85.0) & ((lu >= 85.0) | (vdiff >= 14.0))
                    m2 = ((ch < 125.0) & (lu < 155.0) & (vdiff >= 36.0)) | (
                        (ch < 45.0) & (lu < max(luma_thresh, 185.0)) & (vdiff >= 48.0)
                    )
                    hit |= m1 | m2
                else:
                    hit |= (lu < luma_thresh) & (ch < 85.0)
                if include_green_check:
                    rr, gg, bb = r_b[li], g_b[li], b_b[li]
                    hit |= (gg >= 155.0) & (gg - rr >= 35.0) & (gg - bb >= 35.0) & (rr <= 165.0)
            return hit

        both = _row_line_mask(y1, include_green_check=True) & _row_line_mask(y4, include_green_check=False)
        xs = np.flatnonzero(both)
        if xs.size == 0:
            return []
        hits_np = (xs + x0).tolist()
        spans_np: list[tuple[int, int]] = []
        for x in hits_np:
            if not spans_np or x - spans_np[-1][1] > bridge_gap:
                spans_np.append((x, x))
            else:
                spans_np[-1] = (spans_np[-1][0], x)
        return [(a, b) for (a, b) in spans_np if min_w <= (b - a + 1) <= max_w]
    except Exception:
        pass

    px = img.load()

    def _is_box_line_px(x_pos: int, yy: int) -> bool:
        r, g, b = px[x_pos, yy]
        ch_px = max(r, g, b) - min(r, g, b)
        lu = 0.299 * r + 0.587 * g + 0.114 * b
        if lu < luma_thresh and ch_px < 85:
            # 若为暗罩卡（lu<85），要求线上下 2px 至少一侧存在明显亮底，防止把卡片外侧暗色边框/投影误并入 stat_box 宽度
            if lu < 85.0 and 2 <= yy < h - 2:
                ru, gu, bu = px[x_pos, yy - 2]
                rd, gd, bd = px[x_pos, yy + 2]
                lu_u = 0.299 * ru + 0.587 * gu + 0.114 * bu
                lu_d = 0.299 * rd + 0.587 * gd + 0.114 * bd
                if max(lu_u, lu_d) - lu < 14.0:
                    return False
            return True
        # 兼容 900p/720p/618p 彩卡底边青蓝评分条抗锯齿与小窗细灰线微灰化
        if 2 <= yy < h - 2 and ((ch_px < 125 and lu < 155.0) or (ch_px < 45 and lu < max(luma_thresh, 185.0))):
            ru, gu, bu = px[x_pos, yy - 2]
            rd, gd, bd = px[x_pos, yy + 2]
            lu_u = 0.299 * ru + 0.587 * gu + 0.114 * bu
            lu_d = 0.299 * rd + 0.587 * gd + 0.114 * bd
            vdiff = max(lu_u, lu_d) - lu
            if (ch_px < 125 and lu < 155.0 and vdiff >= 36.0) or (ch_px < 45 and vdiff >= 48.0):
                return True
        return False

    hits: list[int] = []
    for x in range(x0, x1):
        hit_top = False
        top_green_check = False
        for dy in (-1, 0, 1):
            yy = y1 + dy
            if 0 <= yy < h:
                if _is_box_line_px(x, yy):
                    hit_top = True
                    break
                r, g, b = px[x, yy]
                if _is_selected_green_check_rgb(r, g, b):
                    top_green_check = True
        if not (hit_top or top_green_check):
            continue
        hit_bot = False
        for dy in (-1, 0, 1):
            yy = y4 + dy
            if 0 <= yy < h and _is_box_line_px(x, yy):
                hit_bot = True
                break
        if hit_bot:
            hits.append(x)

    spans: list[tuple[int, int]] = []
    for x in hits:
        if not spans or x - spans[-1][1] > bridge_gap:
            spans.append((x, x))
        else:
            spans[-1] = (spans[-1][0], x)

    return [(a, b) for (a, b) in spans if min_w <= (b - a + 1) <= max_w]


def has_real_friend_badge(
    norm,
    bx1: int,
    bw: int,
    ty: int,
    *,
    is_gray: bool = False,
) -> bool:
    """
    检测实机「好友」Tab 卡片右上角是否存在清透浅蓝色『好友』徽章条：
    - 实机好友栏末尾会由系统混塞若干随机路人助战（如南海吴彦祖、Summul，换局即刷新消失），
      其右上角为纯白底无『好友』标签；真正的好友右上角均有浅蓝『好友』徽章（实测蓝像素占比 ~82% vs 路人 ~7%）。
    - 返回 True 表示确认是持久好友；False 表示临时路人助战（仅参与连续性跟踪，不写入持久好友池）。
    """
    if Image is None or norm is None or bw < 40:
        return True
    w, h = norm.size
    tag_x0 = max(0, min(w - 2, int(round(bx1 + bw * 0.38))))
    tag_x1 = min(w, int(round(bx1 + bw * 1.12)))
    tag_y0 = max(0, int(round(ty - bw * 0.05)))
    tag_y1 = min(h, int(round(ty + bw * 0.14)))
    if (tag_x1 - tag_x0) < 12 or (tag_y1 - tag_y0) < 6:
        return True
    crop = norm.crop((tag_x0, tag_y0, tag_x1, tag_y1)).convert("RGB")
    pxs = img_pixels(crop)
    if not pxs:
        return True
    n = float(len(pxs))
    blue_cnt = sum(1 for (r, g, b) in pxs if (b - r) >= 18 and g >= 135 and b >= 160)
    if (blue_cnt / n) >= 0.35:
        return True
    if is_gray:
        # 当日已借灰化态：徽章条去饱和变中灰，但仍明显区别于路人纯白背景
        white_cnt = sum(1 for (r, g, b) in pxs if r >= 232 and g >= 232 and b >= 232)
        mid_gray_cnt = sum(1 for (r, g, b) in pxs if 95 <= ((r + g + b) / 3.0) <= 210)
        if (white_cnt / n) < 0.45 and (mid_gray_cnt / n) >= 0.35:
            return True
    return False


_has_real_friend_badge = has_real_friend_badge


_STAT_OCR_ALIASES: dict[int, tuple[str, ...]] = {
    101: ("投射", "投时", "投财", "投付", "役射", "设射"),
    102: ("弹跳", "强跳", "单跳", "弹挑", "弹桃"),
    103: ("防守", "防寸", "防宇", "防手", "仿守"),
    104: ("体能", "休能", "体熊", "体态", "件能"),
    105: ("运控", "远控", "运空", "运拉", "这控"),
    106: ("意识", "意只", "意设", "音识", "意词"),
}
_POS_CODE_TO_ENTRY_NAME: dict[str, str] = {
    "PG": "控卫适性",
    "SG": "分卫适性",
    "SF": "小前适性",
    "PF": "大前适性",
    "C": "中锋适性",
}
_POS_CODE_TO_EID_RAINBOW: dict[str, int] = {
    "PG": 201,
    "SG": 202,
    "SF": 203,
    "PF": 204,
    "C": 205,
}
_POS_CODE_TO_EID_RED: dict[str, int] = {
    "PG": 206,
    "SG": 207,
    "SF": 208,
    "PF": 209,
    "C": 210,
}
_POS_CN_TO_CODE: dict[str, str] = {
    "控卫": "PG",
    "控球": "PG",
    "分卫": "SG",
    "得分": "SG",
    "小前": "SF",
    "大前": "PF",
    "中锋": "C",
}


def _has_dark_text_ink(crop_img, *, min_dark_pixels: int = 10) -> bool:
    """0.05ms 快速暗字墨水门禁：空白白框（如合成测试画布）直接秒跳过，绝不白跑 OCR。"""
    if Image is None or crop_img is None:
        return False
    g = crop_img.convert("L")
    cw, ch = g.size
    if cw < 12 or ch < 8:
        return False
    pxs = img_pixels(g)
    if not pxs:
        return False
    # 以高分位像素估算框内亮底（自动兼容纯白底与灰卡暗底）
    sampled = sorted(pxs[:: max(1, len(pxs) // 64)])
    bg = sampled[min(len(sampled) - 1, int(len(sampled) * 0.85))]
    thresh = min(195, int(bg) - 34)
    if thresh <= 10:
        return False
    dark_cnt = 0
    for v in pxs:
        if v < thresh:
            dark_cnt += 1
            if dark_cnt >= min_dark_pixels:
                return True
    return False


def parse_real_stat_box_line(
    raw_text: str,
    *,
    line_index: int = 0,
    crop_img=None,
) -> Optional[tuple[str, int, int]]:
    """
    解析卡片正面 `stat_box` 单行白框（如『体能 +83』『投射上限 +157』）：
    返回 ("stat" | "cap", stat_id, value) 或 None。
    采用封闭 6 选 1 属性词表 + 形近字容错 + 合理数值域校验，并在 OCR 偶发漏数字时用纯 Pillow 点阵数字补读。
    """
    txt = clean_ocr_text(raw_text).replace(" ", "")
    if not txt:
        return None

    # 1. 识别 6 维属性 ID（精确优先 -> 别名表 -> 1 字编辑容错）
    stat_id: Optional[int] = None
    for sid, aliases in _STAT_OCR_ALIASES.items():
        if any(al in txt for al in aliases):
            stat_id = sid
            break
    if stat_id is None:
        cn_prefix = "".join(re.findall(r"[\u4e00-\u9fff]", txt))[:2]
        if len(cn_prefix) == 2:
            cands: list[int] = []
            for sid, name in STAT_NAMES.items():
                if sum(1 for a, b in zip(cn_prefix, name) if a == b) == 1:
                    cands.append(sid)
            if len(cands) == 1:
                stat_id = cands[0]
    if stat_id is None:
        return None

    # 2. 区分属性上限 vs 基础属性
    is_cap = ("上限" in txt) or ("上" in txt and "限" in txt) or ("限" in txt)

    # 3. 提取数值（优先正则 +数字，缺失时尝试纯 Pillow 补读右半边数字）
    val: Optional[int] = None
    m_num = re.search(r"[+＋]\s*(\d{1,3})", txt) or re.search(r"(\d{2,3})\s*$", txt)
    if m_num:
        try:
            val = int(m_num.group(1))
        except Exception:
            val = None
    if val is None and crop_img is not None and Image is not None:
        cw, ch = crop_img.size
        if cw >= 32 and ch >= 10:
            val = read_score_number(
                crop_img.crop((int(cw * 0.54), 0, cw, ch)),
                min_val=10,
                max_val=300,
            )
    if val is None:
        return None

    # 若第 2 行 OCR 偶发吞掉「上限」两字但数值 >= 95，按实机规律归入属性上限
    if not is_cap and line_index == 1 and val >= 95:
        is_cap = True

    if is_cap:
        if not (25 <= val <= 320):
            return None
        return ("cap", stat_id, int(val))
    if not (8 <= val <= 160):
        return None
    return ("stat", stat_id, int(val))


_SUPERPOWER_RANK_TO_EID = {7: 314, 6: 317, 5: 316, 4: 315}
SNOW_EXP_NAME = "雪原的历练"
SNOW_EXP_ENTRY_TYPE = 104
# 2026-12-24/25 实机日志已验真 5 阶金 entry_id=319、6 阶红 entry_id=320 (entry_type=104)；其余品阶待带入日志验真后补齐
_SNOW_EXP_RANK_TO_EID: dict[int, int] = {5: 319, 6: 320}

# 实机正面下槽剧本/超能力贴纸封闭词表（优先匹配『东部』-> 经理的超能力、『雪原』-> 雪原的历练，兼顾旧剧本）
_SCENARIO_STICKER_MAP: dict[str, tuple[int, str, int]] = {
    "星菱": (301, "星菱", 101),
    "山垣": (302, "山垣", 101),
    "御影": (303, "御影", 101),
    "花咲": (304, "花咲", 102),
    "育英": (305, "育英", 102),
    "白鸟": (306, "白鸟", 102),
    "崇德馆": (307, "崇德馆", 102),
}


def _detect_snow_scenario_icon_blue(rgb, star_x0: int) -> bool:
    """
    纯 Pillow 检测实机笔记正面下槽左侧的蓝色『雪原』小屋艺术字图标：
    - 实机测绘冰蓝像素集中在 H∈[185°, 235°], S>=0.38, V>=0.35（中位 H≈208°），
      左半区占比实测 ~18.8%，老东部/位置贴纸/旧校名均为 0%；
    - 同时兼容 1~2★ 白底与 3★ 金箔底药丸贴纸（蓝标与金底形成强烈互补色对比）。
    """
    if Image is None or rgb is None:
        return False
    w, h = rgb.size
    tx1 = max(int(w * 0.44), min(w, int(star_x0) - 1))
    if tx1 < 12 or h < 8:
        return False
    left_crop = rgb.crop((0, 0, tx1, h))
    pxs = img_pixels(left_crop)
    if not pxs:
        return False
    blue_cnt = 0
    blue_xs: list[int] = []
    for idx, (r, g, b) in enumerate(pxs):
        hh, s, v = _rgb_to_hsv_simple(r, g, b)
        if 185.0 <= hh <= 235.0 and s >= 0.38 and v >= 0.35:
            blue_cnt += 1
            blue_xs.append(idx % tx1)
    if blue_cnt < max(10, int(round(len(pxs) * 0.055))):
        return False
    span = (max(blue_xs) - min(blue_xs) + 1) if blue_xs else 0
    return span >= max(6, int(round(tx1 * 0.22)))


def _extract_star_col_runs(
    col_counts: list[int],
    x_start: int,
    x_end: int,
    min_ch: int,
    h: int,
    *,
    is_bg_col: Optional[list[bool]] = None,
) -> list[tuple[int, int]]:
    """
    将列命中直方图切分为有效星区水平区间，剔除贴右缘蹭入的卡片边框/彩金背景杂点：
    - 仅合并 <=1px 的星体内部微隙；
    - 剔除孤立单列噪点及贴近裁切最右缘且与主星区明显断开的薄边杂黄。
    """
    xs = [x for x in range(max(0, x_start), max(0, x_end)) if col_counts[x] >= min_ch]
    if not xs:
        return []
    raw_runs: list[tuple[int, int]] = []
    for x in xs:
        if not raw_runs or x - raw_runs[-1][1] > 2:
            raw_runs.append((x, x))
        else:
            raw_runs[-1] = (raw_runs[-1][0], x)

    min_run_w = max(2, int(round(h * 0.16)))
    runs = [r for r in raw_runs if (r[1] - r[0] + 1) >= min_run_w]
    if not runs:
        runs = raw_runs

    # 剔除贴近最右缘的卡片外框杂点（与左侧主星簇存在明显间隔，或夹在非药丸背景列外侧）
    max_gap = max(5, int(round(h * 0.42)))
    while len(runs) >= 2:
        last_a, last_b = runs[-1]
        prev_a, prev_b = runs[-2]
        gap = last_a - prev_b - 1
        last_w = last_b - last_a + 1
        near_right_edge = last_b >= (x_end - max(2, int(round(h * 0.12))))
        bg_broken = False
        if is_bg_col is not None and gap >= 1:
            non_bg_in_gap = sum(1 for gx in range(prev_b + 1, last_a) if not is_bg_col[gx])
            bg_broken = non_bg_in_gap >= max(1, (gap + 1) // 2)
        if near_right_edge and (
            gap > max_gap
            or bg_broken
            or (gap >= max(3, int(round(h * 0.16))) and last_w <= max(4, int(round(h * 0.28))))
        ):
            runs.pop()
            continue
        break

    # 仅保留紧邻主星簇（防右侧远端孤立杂块拉爆总跨度）
    if len(runs) >= 2:
        clusters: list[list[tuple[int, int]]] = [[runs[0]]]
        for r in runs[1:]:
            if r[0] - clusters[-1][-1][1] - 1 <= max_gap:
                clusters[-1].append(r)
            else:
                clusters.append([r])
        if len(clusters) > 1:
            # 选总有效星像素列最多的主簇（同票取偏左的药丸内侧簇）
            def _cluster_mass(cl: list[tuple[int, int]]) -> tuple[int, int]:
                mass = sum(sum(col_counts[x] for x in range(a, b + 1)) for a, b in cl)
                return (mass, -cl[0][0])

            runs = max(clusters, key=_cluster_mass)
    return runs


def _detect_front_pill_stars(rgb) -> tuple[int, int]:
    """
    检测实机笔记卡正面右中药丸贴纸（位置适性 / 剧本超能力）的星级与星区左边界：
    - 先定位药丸右缘截断卡片外框/彩金背景像素，防 1★/2★ 被右缘杂黄拉爆；
    - 3★：金箔底药丸（兼容实机缩放 bw=118..214 与 dy=-2..+2 抗锯齿偏移，左半区金底隔离白底）+ 右半边橙红五角星；
    - 1★ / 2★：白底药丸（white >= 36%，或含蓝色雪原图标时 white + snow_blue >= 38% 且 white >= 24%）+ 右半边亮黄五角星；
    - 无贴纸区域（含红卡橙红底画）0.05ms 秒跳过零 OCR 开销，返回 (0, 0)。
    """
    w, h = rgb.size
    if w < 24 or h < 10:
        return 0, 0
    pxs = img_pixels(rgb)
    if not pxs:
        return 0, 0

    white_cols = [0] * w
    gold_cols = [0] * w
    snow_blue_cols = [0] * w
    yellow_cols = [0] * w
    orange_cols = [0] * w
    dark_cols = [0] * w

    core_y0 = max(1, int(round(h * 0.14)))
    core_y1 = max(core_y0 + 1, min(h, int(round(h * 0.86))))
    core_gold_cols = [0] * w
    core_white_cols = [0] * w

    for idx, (r, g, b) in enumerate(pxs):
        hh, s, v = _rgb_to_hsv_simple(r, g, b)
        x = idx % w
        y = idx // w
        in_core = core_y0 <= y < core_y1
        if v >= 0.84 and s <= 0.14:
            white_cols[x] += 1
            if in_core:
                core_white_cols[x] += 1
        if 32.0 <= hh <= 60.0 and s >= 0.28 and v >= 0.72:
            gold_cols[x] += 1
            if in_core:
                core_gold_cols[x] += 1
        if x < int(w * 0.62) and 185.0 <= hh <= 235.0 and s >= 0.38 and v >= 0.35:
            snow_blue_cols[x] += 1
        if 24.0 <= hh <= 58.0 and s >= 0.45 and v >= 0.72:
            yellow_cols[x] += 1
        if 4.0 <= hh <= 29.0 and s >= 0.44 and v >= 0.65:
            orange_cols[x] += 1
        if v <= 0.42:
            dark_cols[x] += 1

    # 定位药丸本体右边界 eff_w：若尾部出现连续暗色描边/外背景列（白底+金底均极低），截断右缘外框避免杂黄混入
    eff_w = w
    pill_bg_col = [
        (white_cols[x] + gold_cols[x] + yellow_cols[x] + orange_cols[x]) >= max(2, int(round(h * 0.22)))
        for x in range(w)
    ]
    dark_border_thresh = max(3, int(round(h * 0.42)))
    tail_start = max(int(w * 0.72), int(w * 0.50) + 6)
    # 1) 剥离最右侧非药丸外背景列
    while eff_w > tail_start and not pill_bg_col[eff_w - 1]:
        eff_w -= 1
    # 2) 若尾部存在清晰垂直深色圆角描边线，且其左侧仍有充足药丸像素，截断在描边内侧
    for bx in range(eff_w - 1, tail_start - 1, -1):
        if dark_cols[bx] >= dark_border_thresh and bx >= int(w * 0.75):
            # 确认左侧紧邻列属于药丸内部（白/金/星），避免误切正常内容
            if bx > 0 and (white_cols[bx - 1] + gold_cols[bx - 1] + yellow_cols[bx - 1] + orange_cols[bx - 1]) >= max(2, int(round(h * 0.25))):
                eff_w = bx
                break
    eff_w = max(int(w * 0.72), eff_w)

    white_cnt = sum(white_cols[:eff_w])
    gold_bg_cnt = sum(gold_cols[:eff_w])
    snow_blue_cnt = sum(snow_blue_cols[: min(eff_w, int(w * 0.62))])
    core_gold_cnt = sum(core_gold_cols[:eff_w])
    core_white_cnt = sum(core_white_cols[:eff_w])

    left_end = max(1, int(eff_w * 0.48))
    gold_left_cnt = sum(gold_cols[:left_end])
    white_left_cnt = sum(white_cols[:left_end])
    left_tot = float(max(1, left_end * h))

    tot = float(max(1, eff_w * h))
    core_tot = float(max(1, eff_w * max(1, core_y1 - core_y0)))
    min_ch = max(2, int(round(h * 0.16)))
    x_start = int(eff_w * 0.44)

    # 3★ 金箔底 + 橙红星（优先于白底分支；用左半区金底物理隔离白底 1~2★ 贴纸与红卡橙底）
    gold_ratio = gold_bg_cnt / tot
    core_gold_ratio = core_gold_cnt / core_tot
    gold_left_ratio = gold_left_cnt / left_tot
    has_gold_pill_bg = (
        (gold_left_ratio >= 0.16 or gold_bg_cnt > white_cnt)
        and (
            gold_ratio >= 0.22
            or core_gold_ratio >= 0.26
            or (gold_ratio >= 0.18 and ((gold_bg_cnt + snow_blue_cnt) / tot) >= 0.26)
        )
    )
    if has_gold_pill_bg:
        gold_bg_mask = [(gold_cols[x] + orange_cols[x]) >= max(2, int(round(h * 0.20))) for x in range(w)]
        org_runs = _extract_star_col_runs(
            orange_cols, x_start, eff_w, min_ch, h, is_bg_col=gold_bg_mask
        )
        if org_runs:
            org_cols_cnt = sum(
                1 for a, b in org_runs for x in range(a, b + 1) if orange_cols[x] >= min_ch
            )
            org_span = org_runs[-1][1] - org_runs[0][0] + 1
            if org_cols_cnt >= max(4, int(round(h * 0.30))) and org_span >= max(4, int(round(h * 0.72))):
                return 3, org_runs[0][0]

    # 1★ / 2★ 白底 + 亮黄星（兼容左半区较大蓝色雪原图标挤占白底）
    white_ratio = white_cnt / tot
    core_white_ratio = core_white_cnt / core_tot
    if (
        white_ratio >= 0.34
        or core_white_ratio >= 0.38
        or (white_ratio >= 0.24 and ((white_cnt + snow_blue_cnt) / tot) >= 0.38)
    ):
        white_bg_mask = [(white_cols[x] + yellow_cols[x]) >= max(2, int(round(h * 0.20))) for x in range(w)]
        star_runs = _extract_star_col_runs(
            yellow_cols, max(x_start, int(eff_w * 0.46)), eff_w, min_ch, h, is_bg_col=white_bg_mask
        )
        if star_runs:
            star_cols_cnt = sum(
                1 for a, b in star_runs for x in range(a, b + 1) if yellow_cols[x] >= min_ch
            )
            if star_cols_cnt >= max(3, int(round(h * 0.22))):
                star_x0, star_x1 = star_runs[0][0], star_runs[-1][1]
                star_span = star_x1 - star_x0 + 1
                # 若各星区间清晰分离（每颗宽度在合理单星范围内），优先采信清晰星数防跨度漂移
                unit_w = max(6.0, float(h) * 0.62)
                if 1 <= len(star_runs) <= 3 and all(
                    max(3.0, float(h) * 0.28) <= float(b - a + 1) <= max(10.0, float(h) * 0.88)
                    for a, b in star_runs
                ):
                    stars = len(star_runs)
                else:
                    stars = max(1, min(3, int(round(star_span / unit_w))))
                return stars, star_x0

    return 0, 0


def read_real_card_pos_sticker(
    sticker_crop,
    *,
    ocr_engine: Optional[LocalOcrEngine] = None,
) -> tuple[str, int]:
    """
    识别实机笔记卡正面右中上槽「位置适性」药丸贴纸（如『小前 ★』『大前 ★★』『小前 ★★★』）：
    1. 0.05ms 白底/金底药丸门禁 + 右半边黄星/橙红星检测（兼容 1~2★ 白底与 3★ 金底），无贴纸秒跳过零 OCR 开销；
    2. 按星色与跨度精确判星（1~3 ★）；
    3. 仅对左侧文字区跑 ~7.5ms 单行 OCR 匹配 5 位置封闭词表，返回 (pos_code, stars)。
    """
    if Image is None or sticker_crop is None:
        return "", 0
    rgb = sticker_crop.convert("RGB")
    w, h = rgb.size
    stars, star_x0 = _detect_front_pill_stars(rgb)
    if stars <= 0:
        return "", 0

    ocr = ocr_engine
    if ocr is None:
        return "", 0
    tx1 = max(int(w * 0.44), min(w, star_x0 - 2))
    if tx1 < 12:
        return "", 0
    res = ocr.recognize_text(rgb.crop((0, 0, tx1, h)), single_line=True)
    txt = clean_ocr_text(res.get("text") or "").replace(" ", "")
    if not txt:
        return "", 0
    for cn_key, code in _POS_CN_TO_CODE.items():
        if cn_key in txt:
            return code, stars
    norm_code = normalize_position_zone_sticker(txt)
    if norm_code in _POS_CODE_TO_ENTRY_NAME:
        return norm_code, stars
    return "", 0


def read_real_card_scenario_sticker(
    scenario_crop,
    *,
    rank: int = 7,
    ocr_engine: Optional[LocalOcrEngine] = None,
) -> Optional[dict]:
    """
    识别实机笔记卡正面右中下槽「剧本/超能力」药丸贴纸（紧贴白框 y1 上方，如『东部 ★~★★★』或蓝色『雪原 ★~★★★』）：
    - 复用 `_detect_front_pill_stars` 0.05ms 门禁与 1~3★ 精确判星（兼容 1~2★ 白底黄星与 3★ 金底橙红星）；
    - 优先按 OCR 识别『东部』->『经理的超能力』(314/317/316/315)、『雪原』->『雪原的历练』及旧剧本校名；
    - 针对雪原蓝色小屋艺术字图标（纯 OCR 易吐空串或无 OCR 环境），采用左半区冰蓝图标色块指纹兜底识别。
    """
    if Image is None or scenario_crop is None:
        return None
    rgb = scenario_crop.convert("RGB")
    w, h = rgb.size
    stars, star_x0 = _detect_front_pill_stars(rgb)
    if stars <= 0:
        return None

    tx1 = max(int(w * 0.44), min(w, star_x0 - 2))
    txt = ""
    if ocr_engine is not None and tx1 >= 12:
        res = ocr_engine.recognize_text(rgb.crop((0, 0, tx1, h)), single_line=True)
        txt = clean_ocr_text(res.get("text") or "").replace(" ", "")

    if txt:
        # 东部赛区剧本贴纸 -> 经理的超能力（按品阶映射 entry_id: 7->314, 6->317, 5->316, 4->315）
        if any(k in txt for k in ("东部", "东都", "东邵", "东郊")) or (len(txt) <= 3 and ("东" in txt or "部" in txt)):
            eid = _SUPERPOWER_RANK_TO_EID.get(int(rank or 0), 314)
            return {"entry_id": eid, "name": "经理的超能力", "star": int(stars), "type": 103}

        # 雪原剧本贴纸 -> 雪原的历练
        if any(k in txt for k in ("雪原", "历练", "历炼")) or (len(txt) <= 3 and "雪" in txt):
            eid = _SNOW_EXP_RANK_TO_EID.get(int(rank or 0), 0)
            return {"entry_id": eid, "name": SNOW_EXP_NAME, "star": int(stars), "type": SNOW_EXP_ENTRY_TYPE}

        for cn_key, (eid, ename, etype) in _SCENARIO_STICKER_MAP.items():
            if cn_key in txt:
                return {"entry_id": eid, "name": ename, "star": int(stars), "type": etype}

    # 蓝色『雪原』小屋艺术字图标视觉指纹兜底（实机 RapidOCR / WinRT 常返回空串，纯 Pillow 毫秒级精准检出）
    if _detect_snow_scenario_icon_blue(rgb, star_x0):
        eid = _SNOW_EXP_RANK_TO_EID.get(int(rank or 0), 0)
        return {"entry_id": eid, "name": SNOW_EXP_NAME, "star": int(stars), "type": SNOW_EXP_ENTRY_TYPE}
    return None


def read_real_card_front_stats(
    row1_crop,
    row2_crop,
    *,
    sticker_crop=None,
    scenario_crop=None,
    rank: int = 7,
    ocr_engine: Optional[LocalOcrEngine] = None,
) -> dict:
    """
    精读实机笔记卡正面两行白框（主属性 + 属性上限）与可选位置适性 / 剧本超能力贴纸。
    在无 OCR 后端或空白画布上毫秒级安全返回空结果，零异常零阻塞。
    """
    stat_bonuses: dict[str, int] = {}
    cap_bonuses: dict[str, int] = {}
    stat_ids: list[int] = []
    cap_ids: list[int] = []
    position_sticker = ""
    special_entries: list[dict] = []

    if Image is None or ocr_engine is None:
        return {
            "stat_bonuses": stat_bonuses,
            "cap_bonuses": cap_bonuses,
            "stat_ids": stat_ids,
            "cap_ids": cap_ids,
            "position_sticker": position_sticker,
            "special_entries": special_entries,
        }

    for l_idx, l_crop in enumerate((row1_crop, row2_crop)):
        if l_crop is None or not _has_dark_text_ink(l_crop):
            continue
        ocr_res = ocr_engine.recognize_text(l_crop, single_line=True)
        raw_txt = str(ocr_res.get("text") or "")
        if not raw_txt:
            continue
        parsed = parse_real_stat_box_line(raw_txt, line_index=l_idx, crop_img=l_crop)
        if not parsed:
            continue
        kind, sid, val = parsed
        if kind == "cap":
            cap_bonuses[str(sid)] = max(int(cap_bonuses.get(str(sid), 0)), int(val))
            if sid not in cap_ids:
                cap_ids.append(sid)
        else:
            stat_bonuses[str(sid)] = max(int(stat_bonuses.get(str(sid), 0)), int(val))
            if sid not in stat_ids:
                stat_ids.append(sid)

    if sticker_crop is not None:
        pos_code, pos_stars = read_real_card_pos_sticker(sticker_crop, ocr_engine=ocr_engine)
        if pos_code:
            position_sticker = pos_code
            ename = _POS_CODE_TO_ENTRY_NAME.get(pos_code)
            if ename and pos_stars >= 1:
                eid_map = _POS_CODE_TO_EID_RAINBOW if int(rank or 0) >= 7 else _POS_CODE_TO_EID_RED
                pos_eid = eid_map.get(pos_code, 0)
                entry_obj = {"name": ename, "star": int(pos_stars), "type": 3}
                if pos_eid:
                    entry_obj["entry_id"] = pos_eid
                special_entries.append(entry_obj)

    if scenario_crop is not None:
        sc_entry = read_real_card_scenario_sticker(scenario_crop, rank=rank, ocr_engine=ocr_engine)
        if sc_entry is not None:
            special_entries.append(sc_entry)

    return {
        "stat_bonuses": stat_bonuses,
        "cap_bonuses": cap_bonuses,
        "stat_ids": stat_ids,
        "cap_ids": cap_ids,
        "position_sticker": position_sticker,
        "special_entries": special_entries,
    }


def _scan_real_note_card(
    img,
    bx0: int,
    bw: int,
    y1: int,
    y4: int,
    avatar_matcher: CharacterAvatarMatcher,
    *,
    y2: Optional[int] = None,
    y3: Optional[int] = None,
    ocr_engine: Optional[LocalOcrEngine] = None,
    defer_ocr: bool = True,
    clip_y_min: int = 0,
    clip_y_max: Optional[int] = None,
    fail_reason_out: Optional[list[str]] = None,
) -> Optional[dict]:
    """
    使用实机卡片自带的 `stat_box` 宽度 bw 与高度 (y4-y1) 统一反算外卡、头像与底栏评分区：
    一套几何通杀 6 列笔记库、开局选笔记「我的」3 列、以及「好友/协会」2 列大卡左半边！
    支持 clip_y_min / clip_y_max 视口裁剪线保护，严格拦截滑出列表顶/底边界的残卡（彻底消灭顶部伪 br=3 残影与底部截断残分）；
    并自动还原「已选中带绿勾」半透明暗罩卡片，同时提取正面两行白框（主属性 + 属性上限）及位置适性贴纸（快轨 defer_ocr=True 零阻塞移交后台异步精读）。
    """
    def _fail(reason: str) -> None:
        if fail_reason_out is not None:
            fail_reason_out.append(reason)
        return None

    w, h = img.size
    max_y = h if clip_y_max is None else min(h, int(clip_y_max))
    min_y = max(0, int(clip_y_min))
    hbox = max(16, int(y4 - y1))
    cw = int(round(1.070 * bw))
    ch = int(round(1.186 * bw))
    lx = int(round(bx0 - 0.032 * bw))
    ty = int(round(y1 - 0.587 * bw))
    rx = lx + cw
    by = ty + ch
    if lx < 0 or ty < min_y or rx > w or by > max_y or cw < 48 or ch < 56:
        return _fail("bounds")

    card_img = img.crop((lx, ty, rx, by))
    if _is_card_top_clipped_by_header(card_img):
        return _fail("top_clipped")
    is_gray = detect_card_borrowed_gray(card_img)
    eval_card_img, dark_gain = _restore_selected_dark_card(card_img, is_gray=is_gray)

    # 1. 底部评分区（青蓝渐变底或纯白底，右下角灰蓝数字；右边界严守在卡片内侧绝不踩彩色外框）
    sy0 = max(0, int(round(y4 + hbox * 0.04)))
    sy1 = min(h, int(round(y4 + hbox * 0.54)))
    sx0 = max(0, int(round(bx0 + bw * 0.44)))
    sx1 = min(w, int(round(bx0 + bw * 1.005)))
    if sx1 - sx0 < 12 or sy1 - sy0 < 10:
        return _fail("bounds")
    score_crop = img.crop((sx0, sy0, sx1, sy1))
    score = read_score_number(score_crop)
    if score is None and dark_gain > 1.02:
        score = read_score_number(_scale_img_brightness(score_crop, dark_gain))
    if score is None:
        return _fail("score_none")

    # 2. 实机边框品阶优先判定（同时供头像去背分流 7阶彩卡 vs 6阶红卡，避免红卡去背误伤彩卡橘红发色）
    border_rank = classify_note_border_rank(eval_card_img)
    # 6阶红/7阶彩卡实机评分不可能 < 200；若出现（如滚屏残影导致 OCR 漏读首位，455->55），直接丢弃该异常读数，待邻帧稳定补齐
    if border_rank >= 6 and int(score) < 200:
        return _fail("low_score_high_border")
    rank = resolve_real_note_rank(score, border_rank)

    # 3. 角色立绘识别（全服透明底公平分区 HSV 颜色直方图 + 平局结构校验 + 灰卡 NCC 降级）
    av_match = avatar_matcher.match_real_card(eval_card_img, is_gray=is_gray, border_rank=border_rank)
    if not av_match:
        return _fail("avatar_none")

    # 4. 裁切正面两行白框（主属性 + 属性上限）与位置适性贴纸（快轨挂 _stat_crops 异步精读，单帧同步直读）
    y2_eff = int(y2) if (y2 is not None and y1 < int(y2) < y4) else (y1 + int(round(hbox * 0.47)))
    y3_eff = int(y3) if (y3 is not None and y2_eff <= int(y3) < y4) else (y1 + int(round(hbox * 0.53)))
    pad_x = max(2, int(round(bw * 0.02)))
    pad_y1 = max(1, int(round((y2_eff - y1) * 0.08)))
    pad_y2 = max(1, int(round((y4 - y3_eff) * 0.08)))
    bx1 = min(w, bx0 + bw)
    row1_crop = (
        img.crop((bx0 + pad_x, y1 + pad_y1, bx1 - pad_x, y2_eff - pad_y1))
        if (bx1 - bx0 - 2 * pad_x >= 20 and y2_eff - y1 - 2 * pad_y1 >= 8)
        else None
    )
    row2_crop = (
        img.crop((bx0 + pad_x, y3_eff + pad_y2, bx1 - pad_x, y4 - pad_y2))
        if (bx1 - bx0 - 2 * pad_x >= 20 and y4 - y3_eff - 2 * pad_y2 >= 8)
        else None
    )
    st_x0 = max(0, int(round(bx0 + bw * 0.42)))
    # 收紧右边界避开卡片右缘外框与彩金发光背景，防止 1★/2★ 药丸被右缘背景杂黄拉爆
    st_x1 = min(w, int(round(bx1 - bw * 0.065)))
    st_y0 = max(min_y, int(round(y1 - bw * 0.34)))
    st_y1 = min(h, int(round(y1 - bw * 0.19)))
    sticker_crop = (
        img.crop((st_x0, st_y0, st_x1, st_y1))
        if (st_x1 - st_x0 >= 24 and st_y1 - st_y0 >= 10)
        else None
    )
    sc_y0 = max(min_y, int(round(y1 - bw * 0.17)))
    sc_y1 = min(h, int(round(y1 - bw * 0.02)))
    scenario_crop = (
        img.crop((st_x0, sc_y0, st_x1, sc_y1))
        if (st_x1 - st_x0 >= 24 and sc_y1 - sc_y0 >= 10)
        else None
    )
    if dark_gain > 1.02:
        if row1_crop is not None:
            row1_crop = _scale_img_brightness(row1_crop, dark_gain)
        if row2_crop is not None:
            row2_crop = _scale_img_brightness(row2_crop, dark_gain)
        if sticker_crop is not None:
            sticker_crop = _scale_img_brightness(sticker_crop, dark_gain)
        if scenario_crop is not None:
            scenario_crop = _scale_img_brightness(scenario_crop, dark_gain)

    stat_bonuses: dict[str, int] = {}
    cap_bonuses: dict[str, int] = {}
    stat_ids: list[int] = []
    cap_ids: list[int] = []
    position_sticker = ""
    special_entries: list[dict] = []
    stat_crops = (
        (row1_crop, row2_crop, sticker_crop, scenario_crop)
        if (row1_crop is not None or row2_crop is not None or scenario_crop is not None)
        else None
    )
    if (not defer_ocr) and ocr_engine is not None and stat_crops is not None:
        st_res = read_real_card_front_stats(
            row1_crop,
            row2_crop,
            sticker_crop=sticker_crop,
            scenario_crop=scenario_crop,
            rank=int(rank),
            ocr_engine=ocr_engine,
        )
        stat_bonuses = st_res["stat_bonuses"]
        cap_bonuses = st_res["cap_bonuses"]
        stat_ids = st_res["stat_ids"]
        cap_ids = st_res["cap_ids"]
        position_sticker = st_res["position_sticker"]
        special_entries = st_res["special_entries"]
        stat_crops = None

    card_out = {
        "actor_id": av_match["actor_id"],
        "actor_name": av_match["actor_name"],
        "score": int(score),
        "rank": int(rank),
        "border_rank": int(border_rank),
        "stat_bonuses": stat_bonuses,
        "cap_bonuses": cap_bonuses,
        "stat_ids": stat_ids,
        "cap_ids": cap_ids,
        "position_sticker": position_sticker,
        "special_entries": special_entries,
        "borrowed_today": is_gray,
        "confidence": av_match["confidence"],
        "gap": av_match["gap"],
        "precision_layer": "visual_front",
        "source": "visual_front",
    }
    if defer_ocr and stat_crops is not None:
        card_out["_stat_crops"] = stat_crops
    return card_out


def _detect_card_row_tops(
    img,
    x0_rx: float,
    x1_rx: float,
    ry_min: float,
    ry_max: float,
    card_h_ry: float,
    default_rys: tuple[float, ...],
    min_pitch_ry: float,
) -> list[float]:
    """
    通用 1D 水平卡片顶边上升沿投影定位器：
    通过深背景 -> 亮卡片的有向亮度上升沿精准分离「卡片顶边」与「卡片底边」，
    免疫任意滚动偏移，并自动定位外框最上沿。
    """
    w, h = img.size
    px = img.load()
    x0 = max(0, int(round(x0_rx * w)))
    x1 = min(w, int(round(x1_rx * w)))
    if x1 - x0 < 20:
        return list(default_rys)

    y_start = max(2, int(round(ry_min * h)))
    y_end = min(h - 3, int(round(ry_max * h)))
    step_x = max(1, (x1 - x0) // 48)

    # 检测有向上升沿（卡片顶边：上方深底 -> 下方亮框/卡面）
    rising_hits: list[tuple[int, float]] = []
    for y in range(y_start, y_end):
        rise_sum = 0.0
        n = 0
        for x in range(x0, x1, step_x):
            r1, g1, b1 = px[x, y - 2]
            r2, g2, b2 = px[x, y + 1]
            l1 = 0.299 * r1 + 0.587 * g1 + 0.114 * b1
            l2 = 0.299 * r2 + 0.587 * g2 + 0.114 * b2
            rise_sum += (l2 - l1)
            n += 1
        avg_rise = rise_sum / float(max(1, n))
        if avg_rise >= 18.0:
            rising_hits.append((y, avg_rise))

    if not rising_hits:
        return list(default_rys)

    # 聚类紧邻上升沿（半径 0.012*H 足够合并单条边框厚度，绝不跨越行间隙）
    cluster_gap = max(4, int(round(0.012 * h)))
    clusters: list[list[tuple[int, float]]] = []
    for y, sc in rising_hits:
        if not clusters or (y - clusters[-1][-1][0]) > cluster_gap:
            clusters.append([(y, sc)])
        else:
            clusters[-1].append((y, sc))

    # 取每个上升沿团块的起始外沿作为卡片顶边
    min_pitch_px = max(20, int(round(min_pitch_ry * h)))
    selected_ys: list[int] = []
    for cl in clusters:
        top_y = cl[0][0]
        if not selected_ys or (top_y - selected_ys[-1]) >= min_pitch_px:
            selected_ys.append(top_y)

    valid_rys = [y / float(h) for y in selected_ys if ry_min <= (y / float(h)) <= ry_max]
    if not valid_rys:
        return list(default_rys)
    return valid_rys


def _scan_compact_note_card(
    img,
    x0: int,
    y0: int,
    cw: int,
    ch: int,
    avatar_matcher: CharacterAvatarMatcher,
    ocr_engine: Optional[LocalOcrEngine] = None,
) -> Optional[dict]:
    """扫描单张标准紧凑卡片（用于笔记背包 6 列网格与开局选笔记『我的』2 列网格）。"""
    w, h = img.size
    x1 = min(w, x0 + cw)
    y1 = min(h, y0 + ch)
    if x0 < 0 or y0 < 0 or (x1 - x0) < 36 or (y1 - y0) < 40:
        return None
    card_img = img.crop((x0, y0, x1, y1))
    bw, bh = card_img.size

    # 先极速读评分（~1ms），无合法评分数字秒退，避免非卡片区域白跑 47 模板像素 NCC
    sc_box = (int(bw * 0.55), int(bh * 0.10), int(bw * 0.96), int(bh * 0.44))
    score = read_score_number(card_img.crop(sc_box))
    if score is None:
        return None

    is_gray = detect_card_borrowed_gray(card_img)

    # 头像区（左上）
    av_box = (int(bw * 0.06), int(bh * 0.08), int(bw * 0.56), int(bh * 0.64))
    av_match = avatar_matcher.match(card_img.crop(av_box), is_gray=is_gray)
    if not av_match:
        return None

    border_rank = classify_note_border_rank(card_img)
    rank = resolve_real_note_rank(score, border_rank)

    # 位置/区域贴纸（右中）
    pos_box = (int(bw * 0.56), int(bh * 0.44), int(bw * 0.95), int(bh * 0.66))
    pos_sticker = classify_position_zone_sticker(card_img.crop(pos_box), ocr_engine=ocr_engine)

    # 6 维属性徽章条（底部）
    stat_box = (int(bw * 0.06), int(bh * 0.70), int(bw * 0.94), int(bh * 0.93))
    badges = detect_card_stat_badges(card_img.crop(stat_box))

    return {
        "actor_id": av_match["actor_id"],
        "actor_name": av_match["actor_name"],
        "score": int(score),
        "rank": int(rank),
        "border_rank": int(border_rank),
        "stat_ids": badges["stat_ids"],
        "cap_ids": badges["cap_ids"],
        "position_sticker": pos_sticker,
        "borrowed_today": is_gray,
        "confidence": av_match["confidence"],
        "gap": av_match["gap"],
        "precision_layer": "visual_front",
        "source": "visual_front",
    }


def _scan_borrow_row_card(
    img,
    x0: int,
    y0: int,
    rw: int,
    rh: int,
    *,
    bucket: str,
    avatar_matcher: CharacterAvatarMatcher,
    ocr_engine: LocalOcrEngine,
    known_friends: Optional[Iterable[str]] = None,
) -> Optional[dict]:
    """扫描 `formation_train_note_select_view` 右侧单条借用笔记横卡（好友/协会）。"""
    w, h = img.size
    x1 = min(w, x0 + rw)
    y1 = min(h, y0 + rh)
    if x0 < 0 or y0 < 0 or (x1 - x0) < 80 or (y1 - y0) < 36:
        return None
    row_img = img.crop((x0, y0, x1, y1))
    bw, bh = row_img.size
    is_gray = detect_card_borrowed_gray(row_img)

    # 角色半身像（左侧）
    av_box = (int(bw * 0.03), int(bh * 0.10), int(bw * 0.25), int(bh * 0.90))
    av_match = avatar_matcher.match(row_img.crop(av_box), is_gray=is_gray)
    if not av_match:
        return None

    # 评分区（右上）
    sc_box = (int(bw * 0.71), int(bh * 0.08), int(bw * 0.97), int(bh * 0.48))
    score = read_score_number(row_img.crop(sc_box))
    if score is None:
        return None

    # 好友/协会成员昵称条（顶中）
    nick_box = (int(bw * 0.26), int(bh * 0.06), int(bw * 0.70), int(bh * 0.36))
    nick_res = ocr_engine.recognize_nickname(row_img.crop(nick_box), known_names=known_friends)

    border_rank = classify_note_border_rank(row_img)
    rank = resolve_real_note_rank(score, border_rank)

    # 位置/区域贴纸（右下）
    pos_box = (int(bw * 0.72), int(bh * 0.50), int(bw * 0.96), int(bh * 0.88))
    pos_sticker = classify_position_zone_sticker(row_img.crop(pos_box), ocr_engine=ocr_engine)

    # 属性徽章条（中下）
    stat_box = (int(bw * 0.26), int(bh * 0.54), int(bw * 0.70), int(bh * 0.90))
    badges = detect_card_stat_badges(row_img.crop(stat_box))

    return {
        "actor_id": av_match["actor_id"],
        "actor_name": av_match["actor_name"],
        "score": int(score),
        "rank": int(rank),
        "border_rank": int(border_rank),
        "stat_ids": badges["stat_ids"],
        "cap_ids": badges["cap_ids"],
        "position_sticker": pos_sticker,
        "friend": nick_res["name"],
        "friend_raw_ocr": nick_res["raw_text"],
        "nickname_fingerprint": nick_res["fingerprint"],
        "nickname_is_fallback": nick_res["is_fingerprint_fallback"],
        "borrow_sources": [bucket],
        "bucket": bucket,
        "borrowed_today": is_gray,
        "confidence": av_match["confidence"],
        "gap": av_match["gap"],
        "precision_layer": "visual_front",
        "source": "visual_front",
    }


def is_rank_cutoff_card(
    rank: int,
    border_rank: int,
    score: int,
    *,
    min_keep_rank: int = MIN_KEEP_RANK,
    low_score_cutoff: int = LOW_SCORE_CUTOFF,
) -> bool:
    """判断单张卡是否已落入当前跟拍品阶门槛以下（触发品质降序截止边界）。"""
    mr = max(1, int(min_keep_rank or MIN_KEEP_RANK))
    rk = int(rank or 0)
    br = int(border_rank or 0)
    sc = int(score or 0)
    if 1 <= rk < mr:
        # 仅彩模式（mr=7）下若未读到边框且高分>=460，防彩卡单帧丢边框误触红卡边界
        if mr >= 7 and rk == 6 and br <= 0 and sc >= 460:
            return False
        return True
    if br == 0 and sc > 0:
        low_floor = min(200, int(low_score_cutoff)) if mr <= 5 else min(280, int(low_score_cutoff))
        if sc < low_floor:
            return True
    return False


def _is_below_row_truly_empty(norm, x0: int, x1: int, y_top: int, y_bot: int) -> bool:
    """
    实像素校验最末完整行下方区域是否确为单调空底板（绝非露出半截头像/外框的下一行残卡）：
    - 笔记背包 / 选笔记列表的下一行若只露出上半截（stat_box 掉在扫描区外），坐标差仍会 > 0.48*卡高；
    - 真触底时下方为空白背景，水平相邻像素梯度、行内离散度与高饱和彩色占比都极低；
    - 只要露出一丝卡片外框/头像/白卡体，三项指标即显著抬升并立即返回 False，杜绝首屏误判触底！
    """
    if Image is None or norm is None:
        return False
    w, h = norm.size
    cx0 = max(0, min(w, int(x0)))
    cx1 = max(0, min(w, int(x1)))
    cy0 = max(0, min(h, int(y_top)))
    cy1 = max(0, min(h, int(y_bot)))
    if (cx1 - cx0) < 40 or (cy1 - cy0) < 16:
        return False
    tw = 64
    th = max(10, min(28, (cy1 - cy0) // 4))
    resample = getattr(getattr(Image, "Resampling", Image), "BILINEAR", 2)
    strip = norm.crop((cx0, cy0, cx1, cy1)).convert("RGB").resize((tw, th), resample)
    pix = img_pixels(strip)
    if not pix:
        return False
    sat_cnt = 0
    h_diff_sum = 0.0
    h_diff_cnt = 0
    row_dev_sum = 0.0
    total = tw * th
    for r in range(th):
        row = pix[r * tw : (r + 1) * tw]
        mr = sum(p[0] for p in row) / float(tw)
        mg = sum(p[1] for p in row) / float(tw)
        mb = sum(p[2] for p in row) / float(tw)
        prev = None
        for p in row:
            pr, pg, pb = p[0], p[1], p[2]
            mx = max(pr, pg, pb)
            mn = min(pr, pg, pb)
            if mx >= 90 and (mx - mn) / float(mx) >= 0.28:
                sat_cnt += 1
            row_dev_sum += (abs(pr - mr) + abs(pg - mg) + abs(pb - mb)) / 3.0
            if prev is not None:
                h_diff_sum += (abs(pr - prev[0]) + abs(pg - prev[1]) + abs(pb - prev[2])) / 3.0
                h_diff_cnt += 1
            prev = p
    sat_ratio = sat_cnt / float(total)
    h_grad = h_diff_sum / float(max(1, h_diff_cnt))
    row_mad = row_dev_sum / float(total)
    return sat_ratio < 0.04 and h_grad < 4.5 and row_mad < 8.0


def _verify_last_row_at_bottom(
    norm,
    *,
    area_x0: int,
    area_x1: int,
    clip_y1: int,
    row_boxes_by_row: dict[int, list[tuple[int, int, int, int]]],
    col_cap: int,
    sort_desc: bool,
    filter_off: bool,
    unmatched_slots: int,
    clipped_bottom_slots: int,
) -> bool:
    """
    严格实像素校验当前帧是否确已滑至列表末尾，杜绝漏检 1 卡时短路误判触底：
    - 满行（last_row_cnt >= col_cap）：必须最末行下方留有 >=0.48*卡高空间且整条底部确为单调空底板；
    - 不满行（0 < last_row_cnt < col_cap）：绝不短路！必须同时满足：
      1) 若下方留有 >=18% 卡高缝隙，下方区域必须全空（杜绝下面还有下一行卡片却因上行漏检判触底）；
      2) 最末行未检出的右侧空槽（以及左侧/中间任何跳列空槽）必须经实像素验证确为单调空底板；
      3) 至少实测验证到一处有效空槽或底部空白区域。
    """
    if not (sort_desc and filter_off and unmatched_slots == 0 and clipped_bottom_slots == 0):
        return False
    if not row_boxes_by_row or col_cap <= 0:
        return False

    last_r = max(row_boxes_by_row.keys())
    last_boxes = sorted(row_boxes_by_row.get(last_r) or [], key=lambda b: b[0])
    if not last_boxes:
        return False

    max_card_by = max(b[3] for b in last_boxes)
    last_card_h = max(1, max(b[3] - b[1] for b in last_boxes))
    last_row_cnt = len(last_boxes)

    # 在宽屏下若存在满行，用满行实测左右缘收紧网格有效范围，避免宽屏外侧装饰边干扰空槽测算
    grid_x0 = int(area_x0)
    grid_x1 = int(area_x1)
    full_rows = [bs for bs in row_boxes_by_row.values() if len(bs) >= col_cap]
    if full_rows:
        grid_x0 = max(area_x0, min(b[0] for bs in full_rows for b in bs) - 8)
        grid_x1 = min(area_x1, max(b[2] for bs in full_rows for b in bs) + 8)

    gap_y0 = max_card_by + max(10, int(round(0.08 * last_card_h)))
    gap_y1 = clip_y1 - max(6, int(round(0.04 * last_card_h)))
    bottom_space = clip_y1 - max_card_by
    bottom_gap_empty = bool(
        max_card_by > 0
        and bottom_space >= int(round(0.48 * last_card_h))
        and _is_below_row_truly_empty(norm, grid_x0, grid_x1, gap_y0, gap_y1)
    )

    if last_row_cnt >= col_cap:
        return bottom_gap_empty

    # ── 不满行严格复核：先查下方无卡，再查本行缺口槽位全空 ──
    if bottom_space >= max(24, int(round(0.18 * last_card_h))) and (gap_y1 - gap_y0) >= 16:
        if not _is_below_row_truly_empty(norm, grid_x0, grid_x1, gap_y0, gap_y1):
            return False

    slot_w = max(40.0, float(grid_x1 - grid_x0) / float(col_cap))
    row_y0 = min(b[1] for b in last_boxes) + max(8, int(round(0.12 * last_card_h)))
    row_y1 = max(b[3] for b in last_boxes) - max(8, int(round(0.12 * last_card_h)))
    if (row_y1 - row_y0) < 16:
        return bottom_gap_empty

    checked_empty_slot = False
    # 1) 左侧缺口检查：若第 1 张检出卡明显远离左缘（疑似第 1 列漏检），左侧槽位必须非空即否决
    first_lx = last_boxes[0][0]
    if (first_lx - grid_x0) >= max(40, int(round(slot_w * 0.72))):
        lx_end = first_lx - max(8, int(round(slot_w * 0.06)))
        lx_start = grid_x0 + max(6, int(round(slot_w * 0.04)))
        if (lx_end - lx_start) >= 40:
            if not _is_below_row_truly_empty(norm, lx_start, lx_end, row_y0, row_y1):
                return False
            checked_empty_slot = True

    # 2) 相邻卡之间跳列缺口检查：若两张检出卡间距超过大半个槽宽（疑似中间某列漏检），中间槽必须全空
    for idx in range(len(last_boxes) - 1):
        prev_rx = last_boxes[idx][2]
        next_lx = last_boxes[idx + 1][0]
        if (next_lx - prev_rx) >= max(40, int(round(slot_w * 0.65))):
            mx0 = prev_rx + max(8, int(round(slot_w * 0.05)))
            mx1 = next_lx - max(8, int(round(slot_w * 0.05)))
            if (mx1 - mx0) >= 40:
                if not _is_below_row_truly_empty(norm, mx0, mx1, row_y0, row_y1):
                    return False
                checked_empty_slot = True

    # 3) 最末张卡右侧剩余空槽检查：真触底不满行右侧必为单调空底板；
    # 无满行参考时适度内收右缘并限制最多检测右侧 1.65 个槽宽，避开宽屏列表最右端滚动条/装饰竖线
    last_rx = max(b[2] for b in last_boxes)
    rem_x0 = last_rx + max(10, int(round(slot_w * 0.08)))
    right_margin = max(6, int(round(slot_w * 0.04))) if full_rows else max(14, int(round(slot_w * 0.08)))
    rem_x1 = grid_x1 - right_margin
    if not full_rows:
        rem_x1 = min(rem_x1, last_rx + max(56, int(round(slot_w * 1.65))))
    if (rem_x1 - rem_x0) >= max(40, int(round(slot_w * 0.45))):
        if not _is_below_row_truly_empty(norm, rem_x0, rem_x1, row_y0, row_y1):
            return False
        checked_empty_slot = True

    return bool(checked_empty_slot or bottom_gap_empty)


def scan_note_bag_frame(
    img,
    *,
    avatar_matcher: Optional[CharacterAvatarMatcher] = None,
    ocr_engine: Optional[LocalOcrEngine] = None,
    sort_desc: bool = True,
    filter_off: bool = True,
    low_score_cutoff: int = LOW_SCORE_CUTOFF,
    min_keep_rank: int = MIN_KEEP_RANK,
    defer_ocr: bool = False,
) -> dict:
    """
    入口 1：`train_note_main_view_v2`（6 列笔记背包网格）。
    - 优先运行实机万能 4 线水平黑框自适应定位（通杀 16:9 / 21:9 / 无黑边宽屏、任意滚屏偏移与彩/红/金/紫全品阶）；
    - 实机排序为「先品阶、后评分」，滑入 5 阶及以下且 `<320 分`（或 `<280 分`）触发核销截断线；
    - 未命中实机 4 线时优雅回退至经典 16:9 紧凑网格扫描（兼容合成单测）。
    """
    if Image is None or img is None:
        return {"valid": False, "view_type": "train_note_main_view_v2", "bucket": "own", "cards": []}
    norm = normalize_game_frame(img)
    w, h = norm.size
    am = avatar_matcher or get_default_avatar_matcher()
    am.ensure_loaded()
    ocr = ocr_engine or get_default_ocr_engine()

    # ── 优先路径：实机 4 线自适应 6 列扫描（兼容 16:9 与无黑边宽屏 Match-Height extra 偏移） ──
    sx, sy, extra = note_ui_scale(w, h)
    bag_x0 = max(0, int(round(385.0 * sx)))
    bag_x1 = min(w, int(round(1870.0 * sx + extra)))
    bag_rows = detect_real_stat_box_rows(
        norm,
        bag_x0,
        bag_x1,
        int(round(h * 0.14)),
        int(round(h * 0.90)),
        min_box_h=52.0 * sy,
        max_box_h=82.0 * sy,
        min_run_px=REAL_BAG_BOX_W_1080 * sx * 0.50,
    )
    if bag_rows:
        cards: list[dict] = []
        min_score = 0
        reached_cutoff = False
        unmatched_slots = 0
        unmatched_reasons: dict[str, int] = {}
        clipped_bottom_slots = 0
        row_boxes_by_row: dict[int, list[tuple[int, int, int, int]]] = {}
        expected_w = REAL_BAG_BOX_W_1080 * sx
        bag_clip_y0 = int(round(190.0 * sy))
        bag_clip_y1 = int(round(946.0 * sy))
        for r_idx, (y1, y2, y3, y4) in enumerate(bag_rows):
            col_spans = _detect_stat_box_cols_on_row(
                norm,
                y1,
                y4,
                bag_x0,
                bag_x1,
                expected_w=expected_w,
            )
            for c_idx, (bx0, bx1) in enumerate(col_spans[:6]):
                bw = bx1 - bx0 + 1
                # 检查是否落在视口完整范围内（边缘残卡不计为漏识别）
                est_lx = int(round(bx0 - 0.032 * bw))
                est_cw = int(round(1.070 * bw))
                est_ty = int(round(y1 - 0.587 * bw))
                est_ch = int(round(1.186 * bw))
                est_by = est_ty + est_ch
                if est_ty < bag_clip_y0 or est_by > bag_clip_y1:
                    if est_by > bag_clip_y1:
                        clipped_bottom_slots += 1
                    continue
                if est_lx >= 0 and (est_lx + est_cw) <= w and _is_card_top_clipped_by_header(
                    norm.crop((est_lx, est_ty, est_lx + est_cw, est_by))
                ):
                    continue
                fail_reasons_one: list[str] = []
                c = _scan_real_note_card(
                    norm, bx0, bw, y1, y4, am,
                    y2=y2,
                    y3=y3,
                    ocr_engine=ocr,
                    defer_ocr=defer_ocr,
                    clip_y_min=bag_clip_y0,
                    clip_y_max=bag_clip_y1,
                    fail_reason_out=fail_reasons_one,
                )
                if c:
                    c["row"] = r_idx
                    c["col"] = c_idx
                    c["bucket"] = "own"
                    cards.append(c)
                    row_boxes_by_row.setdefault(r_idx, []).append((est_lx, est_ty, est_lx + est_cw, est_by))
                    sc = int(c["score"])
                    rk = int(c["rank"])
                    min_score = sc if min_score == 0 else min(min_score, sc)
                    # 品质降序（彩 -> 红 -> 金 -> 紫）下，露出低于 min_keep_rank 的品阶即到达截止边界
                    br = int(c.get("border_rank") or 0)
                    if sort_desc and filter_off and is_rank_cutoff_card(
                        rk, br, sc, min_keep_rank=min_keep_rank, low_score_cutoff=low_score_cutoff
                    ):
                        reached_cutoff = True
                else:
                    unmatched_slots += 1
                    rk_fail = fail_reasons_one[0] if fail_reasons_one else "unknown"
                    unmatched_reasons[rk_fail] = unmatched_reasons.get(rk_fail, 0) + 1
        if cards:
            frame_at_bottom = _verify_last_row_at_bottom(
                norm,
                area_x0=bag_x0,
                area_x1=bag_x1,
                clip_y1=bag_clip_y1,
                row_boxes_by_row=row_boxes_by_row,
                col_cap=6,
                sort_desc=sort_desc,
                filter_off=filter_off,
                unmatched_slots=unmatched_slots,
                clipped_bottom_slots=clipped_bottom_slots,
            )
            return {
                "valid": True,
                "view_type": "train_note_main_view_v2",
                "bucket": "own",
                "cards": cards,
                "min_score": min_score,
                "reached_gold_boundary": reached_cutoff,
                "reached_low_score_cutoff": reached_cutoff,
                "frame_at_bottom": frame_at_bottom,
                "sort_desc": bool(sort_desc),
                "filter_off": bool(filter_off),
                "full_screen_capacity": 12,
                "layout_mode": "real_4line",
                "unmatched_slots": unmatched_slots,
                "unmatched_reasons": unmatched_reasons,
                "clipped_bottom_slots": clipped_bottom_slots,
            }

    # ── 回退路径：经典 16:9 紧凑网格扫描（兼容合成单测） ──
    row_rys = _detect_card_row_tops(
        norm,
        x0_rx=BAG_COL_RX[0],
        x1_rx=BAG_COL_RX[-1] + BAG_CARD_W_RX,
        ry_min=BAG_FULL_ROW_RY_MIN,
        ry_max=BAG_FULL_ROW_RY_MAX,
        card_h_ry=BAG_CARD_H_RY,
        default_rys=BAG_DEFAULT_ROW_RYS,
        min_pitch_ry=BAG_CARD_H_RY + 0.010,
    )
    cw = int(round(BAG_CARD_W_RX * w))
    ch = int(round(BAG_CARD_H_RY * h))

    cards = []
    min_score = 0
    reached_gold = False
    for r_idx, ry in enumerate(row_rys):
        y0 = int(round(ry * h))
        if y0 < int(h * BAG_FULL_ROW_RY_MIN) or (y0 + ch) > int(h * 0.93):
            continue
        for c_idx, col_rx in enumerate(BAG_COL_RX):
            x0 = int(round(col_rx * w))
            c = _scan_compact_note_card(norm, x0, y0, cw, ch, am, ocr_engine=ocr_engine)
            if c:
                c["row"] = r_idx
                c["col"] = c_idx
                c["bucket"] = "own"
                cards.append(c)
                sc = int(c["score"])
                rk = int(c["rank"])
                min_score = sc if min_score == 0 else min(min_score, sc)
                if 1 <= rk < max(1, int(min_keep_rank or MIN_KEEP_RANK)):
                    reached_gold = True

    low_cut_fallback = min(200, int(low_score_cutoff)) if int(min_keep_rank or MIN_KEEP_RANK) <= 5 else int(low_score_cutoff)
    reached_cutoff = bool(
        sort_desc
        and filter_off
        and (reached_gold or (min_score > 0 and min_score < low_cut_fallback))
    )
    return {
        "valid": bool(cards),
        "view_type": "train_note_main_view_v2",
        "bucket": "own",
        "cards": cards,
        "min_score": min_score,
        "reached_gold_boundary": reached_cutoff,
        "reached_low_score_cutoff": reached_cutoff,
        "sort_desc": bool(sort_desc),
        "filter_off": bool(filter_off),
        "full_screen_capacity": len(BAG_COL_RX) * 2,
    }


def scan_formation_select_frame(
    img,
    *,
    avatar_matcher: Optional[CharacterAvatarMatcher] = None,
    ocr_engine: Optional[LocalOcrEngine] = None,
    known_friends: Optional[Iterable[str]] = None,
    tab_override: Optional[str] = None,
    sort_desc: bool = True,
    filter_off: bool = True,
    low_score_cutoff: int = LOW_SCORE_CUTOFF,
    min_keep_rank: int = MIN_KEEP_RANK,
    defer_ocr: bool = False,
) -> dict:
    """
    入口 2：`formation_train_note_select_view`（开局选笔记右上「我的 / 好友 / 协会」三栏）。
    - 0ms 检测 3 枚胶囊亮蓝激活态锁定当前 Tab（原生支持 Unity Match-Height 右锚定宽屏与标准 16:9）；
    - 严格只扫右侧列表区（实机 x1920 >= 1220），100% 屏蔽左侧已选槽位；
    - 实机优先走 4 线自适应扫描 + 视口顶/底裁剪线保护，拦截滑出可视区的边缘残卡；
    - defer_ocr=True 时（高频连续跟拍快轨），主循环零 OCR 阻塞，仅提取毫秒级 v_nick_fp 与 _nick_crop 交给后台线程异步回填真名。
    """
    if Image is None or img is None:
        return {"valid": False, "view_type": "formation_train_note_select_view", "tab": None, "cards": []}
    norm = normalize_game_frame(img)
    w, h = norm.size
    active_tab = tab_override if tab_override in ("own", "friend", "guild") else detect_formation_tab(norm)
    if not active_tab:
        return {
            "valid": False,
            "view_type": "formation_train_note_select_view",
            "tab": None,
            "bucket": None,
            "cards": [],
        }

    am = avatar_matcher or get_default_avatar_matcher()
    am.ensure_loaded()
    ocr = ocr_engine or get_default_ocr_engine()
    sx, sy, extra = note_ui_scale(w, h)

    # ── 优先路径：实机右锚定 4 线扫描（绝对屏蔽左侧已选槽位！） ──
    right_x0 = max(int(round(w * 0.61)), int(round(FORMATION_RIGHT_MIN_X1920 * sx + extra)))
    right_x1 = min(w, int(round(1905.0 * sx + extra)))
    if right_x1 - right_x0 > int(240 * sx):
        if active_tab == "own":
            own_rows = detect_real_stat_box_rows(
                norm,
                right_x0,
                right_x1,
                int(round(190.0 * sy)),
                int(round(730.0 * sy)),
                min_box_h=48.0 * sy,
                max_box_h=78.0 * sy,
                min_run_px=REAL_FORM_OWN_BOX_W_1080 * sx * 0.50,
            )
            if own_rows:
                cards_real: list[dict] = []
                min_score_real = 0
                reached_cutoff_real = False
                unmatched_slots = 0
                unmatched_reasons: dict[str, int] = {}
                clipped_bottom_slots = 0
                row_boxes_own: dict[int, list[tuple[int, int, int, int]]] = {}
                expected_w = REAL_FORM_OWN_BOX_W_1080 * sx
                own_clip_y0 = int(round(196.0 * sy))
                own_clip_y1 = int(round(728.0 * sy))
                for r_idx, (y1, y2, y3, y4) in enumerate(own_rows):
                    col_spans = _detect_stat_box_cols_on_row(
                        norm,
                        y1,
                        y4,
                        right_x0,
                        right_x1,
                        expected_w=expected_w,
                    )
                    for c_idx, (bx0, bx1) in enumerate(col_spans[:3]):
                        if bx0 < right_x0:
                            continue
                        bw = bx1 - bx0 + 1
                        est_lx = int(round(bx0 - 0.032 * bw))
                        est_cw = int(round(1.070 * bw))
                        est_ty = int(round(y1 - 0.587 * bw))
                        est_ch = int(round(1.186 * bw))
                        est_by = est_ty + est_ch
                        if est_ty < own_clip_y0 or est_by > own_clip_y1:
                            if est_by > own_clip_y1:
                                clipped_bottom_slots += 1
                            continue
                        if est_lx >= 0 and (est_lx + est_cw) <= w and _is_card_top_clipped_by_header(
                            norm.crop((est_lx, est_ty, est_lx + est_cw, est_by))
                        ):
                            continue
                        fail_reasons_one: list[str] = []
                        c = _scan_real_note_card(
                            norm, bx0, bw, y1, y4, am,
                            y2=y2,
                            y3=y3,
                            ocr_engine=ocr,
                            defer_ocr=defer_ocr,
                            clip_y_min=own_clip_y0,
                            clip_y_max=own_clip_y1,
                            fail_reason_out=fail_reasons_one,
                        )
                        if c:
                            c["row"] = r_idx
                            c["col"] = c_idx
                            c["bucket"] = "own"
                            cards_real.append(c)
                            row_boxes_own.setdefault(r_idx, []).append((est_lx, est_ty, est_lx + est_cw, est_by))
                            sc = int(c["score"])
                            rk = int(c["rank"])
                            min_score_real = sc if min_score_real == 0 else min(min_score_real, sc)
                            br = int(c.get("border_rank") or 0)
                            if sort_desc and filter_off and is_rank_cutoff_card(
                                rk, br, sc, min_keep_rank=min_keep_rank, low_score_cutoff=low_score_cutoff
                            ):
                                reached_cutoff_real = True
                        else:
                            unmatched_slots += 1
                            rk_fail = fail_reasons_one[0] if fail_reasons_one else "unknown"
                            unmatched_reasons[rk_fail] = unmatched_reasons.get(rk_fail, 0) + 1
                if cards_real:
                    frame_at_bottom = _verify_last_row_at_bottom(
                        norm,
                        area_x0=right_x0,
                        area_x1=right_x1,
                        clip_y1=own_clip_y1,
                        row_boxes_by_row=row_boxes_own,
                        col_cap=3,
                        sort_desc=sort_desc,
                        filter_off=filter_off,
                        unmatched_slots=unmatched_slots,
                        clipped_bottom_slots=clipped_bottom_slots,
                    )
                    return {
                        "valid": True,
                        "view_type": "formation_train_note_select_view",
                        "tab": active_tab,
                        "bucket": active_tab,
                        "cards": cards_real,
                        "min_score": min_score_real,
                        "reached_gold_boundary": reached_cutoff_real,
                        "reached_low_score_cutoff": reached_cutoff_real,
                        "frame_at_bottom": frame_at_bottom,
                        "sort_desc": bool(sort_desc),
                        "filter_off": bool(filter_off),
                        "full_screen_capacity": 6,
                        "left_slots_masked": True,
                        "layout_mode": "real_4line",
                        "unmatched_slots": unmatched_slots,
                        "unmatched_reasons": unmatched_reasons,
                        "clipped_bottom_slots": clipped_bottom_slots,
                    }
        else:
            fr_rows = detect_real_stat_box_rows(
                norm,
                right_x0,
                right_x1,
                int(round(200.0 * sy)),
                int(round(728.0 * sy)),
                min_box_h=38.0 * sy,
                max_box_h=64.0 * sy,
                min_run_px=REAL_FORM_BORROW_BOX_W_1080 * sx * 0.50,
            )
            if fr_rows:
                cards_real = []
                min_score_real = 0
                reached_cutoff_real = False
                unmatched_slots = 0
                unmatched_reasons_fr: dict[str, int] = {}
                clipped_slots = 0
                clipped_bottom_slots = 0
                row_boxes_fr: dict[int, list[tuple[int, int, int, int]]] = {}
                expected_w = REAL_FORM_BORROW_BOX_W_1080 * sx
                fr_clip_y0 = int(round(196.0 * sy))
                fr_clip_y1 = int(round(726.0 * sy))
                for r_idx, (y1, y2, y3, y4) in enumerate(fr_rows):
                    col_spans = _detect_stat_box_cols_on_row(
                        norm,
                        y1,
                        y4,
                        right_x0,
                        right_x1,
                        expected_w=expected_w,
                    )
                    for c_idx, (bx0, bx1) in enumerate(col_spans[:2]):
                        if bx0 < right_x0:
                            continue
                        bw = bx1 - bx0 + 1
                        est_lx = int(round(bx0 - 0.032 * bw))
                        est_cw = int(round(1.070 * bw))
                        est_ty = int(round(y1 - 0.587 * bw))
                        est_ch = int(round(1.186 * bw))
                        est_by = est_ty + est_ch
                        if est_ty < fr_clip_y0 or est_by > fr_clip_y1:
                            clipped_slots += 1
                            if est_by > fr_clip_y1:
                                clipped_bottom_slots += 1
                            continue
                        if est_lx >= 0 and (est_lx + est_cw) <= w and _is_card_top_clipped_by_header(
                            norm.crop((est_lx, est_ty, est_lx + est_cw, est_by))
                        ):
                            clipped_slots += 1
                            continue
                        fail_reasons_fr: list[str] = []
                        c = _scan_real_note_card(
                            norm, bx0, bw, y1, y4, am,
                            y2=y2,
                            y3=y3,
                            ocr_engine=ocr,
                            defer_ocr=True,
                            clip_y_min=fr_clip_y0,
                            clip_y_max=fr_clip_y1,
                            fail_reason_out=fail_reasons_fr,
                        )
                        if not c:
                            unmatched_slots += 1
                            rk_fail = fail_reasons_fr[0] if fail_reasons_fr else "unknown"
                            unmatched_reasons_fr[rk_fail] = unmatched_reasons_fr.get(rk_fail, 0) + 1
                            continue
                        # 好友栏区分持久好友（右上角浅蓝『好友』徽章）与系统混塞临时路人助战（无标签，不入持久好友池）
                        is_stranger = (
                            active_tab == "friend"
                            and not has_real_friend_badge(
                                norm,
                                bx1,
                                bw,
                                est_ty,
                                is_gray=bool(c.get("borrowed_today")),
                            )
                        )
                        if is_stranger:
                            c.pop("_stat_crops", None)
                        elif not defer_ocr:
                            st_crops = c.pop("_stat_crops", None)
                            if st_crops is not None:
                                st_res = read_real_card_front_stats(
                                    st_crops[0],
                                    st_crops[1],
                                    sticker_crop=st_crops[2] if len(st_crops) > 2 else None,
                                    scenario_crop=st_crops[3] if len(st_crops) > 3 else None,
                                    rank=int(c.get("rank") or 7),
                                    ocr_engine=ocr,
                                )
                                c["stat_bonuses"] = st_res["stat_bonuses"]
                                c["cap_bonuses"] = st_res["cap_bonuses"]
                                c["stat_ids"] = st_res["stat_ids"]
                                c["cap_ids"] = st_res["cap_ids"]
                                c["position_sticker"] = st_res["position_sticker"]
                                c["special_entries"] = st_res["special_entries"]
                        # 实机租借大白卡右半边下方为纯白底黑字好友昵称条（宽裕容纳 6 字长昵称且严格避开上方圆形头像框）
                        hbox = max(16, int(y4 - y1))
                        nx0 = min(w - 4, int(round(bx1 + bw * 0.04)))
                        nx1 = min(w, int(round(bx1 + bw * 1.18)))
                        ny0 = max(0, int(round(y1 + hbox * 0.85)))
                        ny1 = min(h, int(round(y4 + hbox * 0.58)))
                        nick_crop = norm.crop((nx0, ny0, nx1, ny1)) if (nx1 - nx0 >= 20 and ny1 - ny0 >= 12) else None
                        if defer_ocr or is_stranger:
                            fp = compute_nickname_strip_fingerprint(nick_crop) if nick_crop is not None else ""
                            c.update({
                                "row": r_idx,
                                "col": c_idx,
                                "bucket": active_tab,
                                "borrow_sources": [active_tab],
                                "friend": fp,
                                "friend_raw_ocr": "",
                                "nickname_fingerprint": fp,
                                "nickname_is_fallback": True,
                                "is_stranger_assist": is_stranger,
                                "_nick_crop": None if is_stranger else nick_crop,
                            })
                        else:
                            nick_res = ocr.recognize_nickname(nick_crop, known_names=known_friends)
                            c.update({
                                "row": r_idx,
                                "col": c_idx,
                                "bucket": active_tab,
                                "borrow_sources": [active_tab],
                                "friend": nick_res["name"],
                                "friend_raw_ocr": nick_res["raw_text"],
                                "nickname_fingerprint": nick_res["fingerprint"],
                                "nickname_is_fallback": nick_res["is_fingerprint_fallback"],
                                "is_stranger_assist": False,
                            })
                        cards_real.append(c)
                        # 租借大白横卡完整右边界包含右侧昵称白框
                        card_full_rx = min(w, int(round(bx1 + bw * 1.22)))
                        row_boxes_fr.setdefault(r_idx, []).append((est_lx, est_ty, card_full_rx, est_by))
                        sc = int(c["score"])
                        rk = int(c["rank"])
                        min_score_real = sc if min_score_real == 0 else min(min_score_real, sc)
                        br = int(c.get("border_rank") or 0)
                        if sort_desc and filter_off and is_rank_cutoff_card(
                            rk, br, sc, min_keep_rank=min_keep_rank, low_score_cutoff=low_score_cutoff
                        ):
                            reached_cutoff_real = True
                if cards_real:
                    frame_at_bottom_fr = _verify_last_row_at_bottom(
                        norm,
                        area_x0=right_x0,
                        area_x1=right_x1,
                        clip_y1=fr_clip_y1,
                        row_boxes_by_row=row_boxes_fr,
                        col_cap=2,
                        sort_desc=sort_desc,
                        filter_off=filter_off,
                        unmatched_slots=unmatched_slots,
                        clipped_bottom_slots=clipped_bottom_slots,
                    )
                    return {
                        "valid": True,
                        "view_type": "formation_train_note_select_view",
                        "tab": active_tab,
                        "bucket": active_tab,
                        "cards": cards_real,
                        "min_score": min_score_real,
                        "reached_gold_boundary": reached_cutoff_real,
                        "reached_low_score_cutoff": reached_cutoff_real,
                        "frame_at_bottom": frame_at_bottom_fr,
                        "sort_desc": bool(sort_desc),
                        "filter_off": bool(filter_off),
                        "full_screen_capacity": 4,
                        "left_slots_masked": True,
                        "layout_mode": "real_4line",
                        "unmatched_slots": unmatched_slots,
                        "unmatched_reasons": unmatched_reasons_fr,
                        "clipped_slots": clipped_slots,
                        "clipped_bottom_slots": clipped_bottom_slots,
                    }

    # ── 回退路径：经典 16:9 网格/横卡扫描（兼容合成单测） ──
    cards: list[dict] = []
    min_score = 0
    reached_gold = False
    if active_tab == "own":
        row_rys = _detect_card_row_tops(
            norm,
            x0_rx=FORMATION_OWN_COL_RX[0],
            x1_rx=FORMATION_OWN_COL_RX[-1] + FORMATION_OWN_CARD_W_RX,
            ry_min=FORMATION_RIGHT_LIST_RY[0],
            ry_max=FORMATION_RIGHT_LIST_RY[1] - FORMATION_OWN_CARD_H_RY,
            card_h_ry=FORMATION_OWN_CARD_H_RY,
            default_rys=FORMATION_OWN_DEFAULT_ROW_RYS,
            min_pitch_ry=FORMATION_OWN_CARD_H_RY + 0.010,
        )
        cw = int(round(FORMATION_OWN_CARD_W_RX * w))
        ch = int(round(FORMATION_OWN_CARD_H_RY * h))
        for r_idx, ry in enumerate(row_rys):
            y0 = int(round(ry * h))
            for c_idx, col_rx in enumerate(FORMATION_OWN_COL_RX):
                # 铁律：绝不扫描左侧已选槽位 (col_rx >= FORMATION_RIGHT_LIST_RX[0])
                if col_rx < FORMATION_RIGHT_LIST_RX[0]:
                    continue
                x0 = int(round(col_rx * w))
                c = _scan_compact_note_card(norm, x0, y0, cw, ch, am, ocr_engine=ocr)
                if c:
                    c["row"] = r_idx
                    c["col"] = c_idx
                    c["bucket"] = "own"
                    cards.append(c)
                    sc = int(c["score"])
                    rk = int(c["rank"])
                    min_score = sc if min_score == 0 else min(min_score, sc)
                    if 1 <= rk < max(1, int(min_keep_rank or MIN_KEEP_RANK)):
                        reached_gold = True
        capacity = len(FORMATION_OWN_COL_RX) * len(FORMATION_OWN_DEFAULT_ROW_RYS)
    else:
        row_rys = _detect_card_row_tops(
            norm,
            x0_rx=FORMATION_BORROW_X0_RX,
            x1_rx=FORMATION_BORROW_X0_RX + FORMATION_BORROW_W_RX,
            ry_min=FORMATION_RIGHT_LIST_RY[0],
            ry_max=FORMATION_RIGHT_LIST_RY[1] - FORMATION_BORROW_H_RY,
            card_h_ry=FORMATION_BORROW_H_RY,
            default_rys=FORMATION_BORROW_DEFAULT_ROW_RYS,
            min_pitch_ry=FORMATION_BORROW_H_RY + 0.010,
        )
        x0 = int(round(FORMATION_BORROW_X0_RX * w))
        rw = int(round(FORMATION_BORROW_W_RX * w))
        rh = int(round(FORMATION_BORROW_H_RY * h))
        for r_idx, ry in enumerate(row_rys):
            y0 = int(round(ry * h))
            c = _scan_borrow_row_card(
                norm,
                x0,
                y0,
                rw,
                rh,
                bucket=active_tab,
                avatar_matcher=am,
                ocr_engine=ocr,
                known_friends=known_friends,
            )
            if c:
                c["row"] = r_idx
                c["col"] = 0
                cards.append(c)
                sc = int(c["score"])
                rk = int(c["rank"])
                min_score = sc if min_score == 0 else min(min_score, sc)
                if 1 <= rk < max(1, int(min_keep_rank or MIN_KEEP_RANK)):
                    reached_gold = True
        capacity = len(FORMATION_BORROW_DEFAULT_ROW_RYS)

    low_cut_fallback = min(200, int(low_score_cutoff)) if int(min_keep_rank or MIN_KEEP_RANK) <= 5 else int(low_score_cutoff)
    reached_cutoff = bool(
        sort_desc
        and filter_off
        and (
            reached_gold
            or (active_tab == "own" and min_score > 0 and min_score < low_cut_fallback)
        )
    )
    return {
        "valid": bool(cards),
        "view_type": "formation_train_note_select_view",
        "tab": active_tab,
        "bucket": active_tab,
        "cards": cards,
        "min_score": min_score,
        "reached_gold_boundary": reached_cutoff,
        "reached_low_score_cutoff": reached_cutoff,
        "sort_desc": bool(sort_desc),
        "filter_off": bool(filter_off),
        "full_screen_capacity": capacity,
        "left_slots_masked": True,
    }


def _load_entries_name_catalog() -> dict[str, dict]:
    """加载 inheritance_rules.json 中所有已知白因子/适性/剧本词条名，用于 OCR 纠偏。"""
    catalog: dict[str, dict] = {}
    if not os.path.exists(INHERIT_RULES_FILE):
        return catalog
    try:
        with open(INHERIT_RULES_FILE, "r", encoding="utf-8") as f:
            raw = json.load(f)
        for e in raw.get("entries", []):
            name = str(e.get("name") or "").strip()
            if not name or "${" in name:
                continue
            catalog[name] = {
                "entry_id": int(e.get("entry_id") or 0),
                "name": name,
                "type": int(e.get("type_id") or 4),
            }
    except Exception:
        pass
    return catalog


_CACHED_ENTRY_NAMES: Optional[dict[str, dict]] = None


def _get_entry_name_catalog() -> dict[str, dict]:
    global _CACHED_ENTRY_NAMES
    if _CACHED_ENTRY_NAMES is None:
        _CACHED_ENTRY_NAMES = _load_entries_name_catalog()
    return _CACHED_ENTRY_NAMES


def parse_detail_entry_lines(
    lines: Iterable[str],
    chars_by_id: dict[int, dict],
    entry_catalog: Optional[dict[str, dict]] = None,
) -> dict:
    """
    解析笔记详情弹窗背面词条文本行，结合角色词典 + 已知词条库纠偏：
    - 提取 `XX契合 ★ / 2★ / ★★★` -> `harmony_targets`
    - 提取 `<属性>上限 +NNN` -> `cap_bonuses`
    - 提取 `<属性> +NN` -> `stat_bonuses`
    - 提取 适性 / 白因子 / 技能词条 -> `special_entries` & `skill_entries`
    """
    harmony_targets: dict[str, int] = {}
    harmony_entries: dict[str, list[int]] = {}
    stat_bonuses: dict[str, int] = {}
    cap_bonuses: dict[str, int] = {}
    special_entries: list[dict] = []
    skill_entries: list[dict] = []

    cat = entry_catalog if entry_catalog is not None else _get_entry_name_catalog()
    known_entry_names = list(cat.keys())

    # 构建角色名/别名 -> actor_id 索引
    alias_to_aid: dict[str, int] = {}
    for cid, c in (chars_by_id or {}).items():
        aid = int(cid)
        for nm in [c.get("short_name", ""), c.get("show_name", ""), *(c.get("aliases") or [])]:
            nm_s = str(nm or "").strip()
            if nm_s:
                alias_to_aid[nm_s] = aid
    known_char_names = list(alias_to_aid.keys())

    for raw_ln in lines or ():
        ln = clean_ocr_text(str(raw_ln or ""))
        if not ln:
            continue

        # 提取星级（优先匹配 "2★" / "3星" 数字+星格式，再回退统计连续 "★★★" 颗数）
        star = 0
        m_star_num = re.search(r"([1-3])\s*[★☆⭐星]", ln)
        if m_star_num:
            star = int(m_star_num.group(1))
        else:
            m_stars = re.search(r"([★☆⭐]{1,3})", ln)
            if m_stars:
                star = m_stars.group(1).count("★") + m_stars.group(1).count("⭐")
        star_explicit = star > 0
        star = max(1, min(3, star or 1))

        # 提取加成数值（如 +165 / +72）
        m_val = re.search(r"\+\s*(\d{1,3})\b", ln)
        val_num = int(m_val.group(1)) if m_val else 0

        # 去掉星级与数值后缀获取词条主体
        core = re.sub(r"([★☆⭐]{1,3}|[1-3]\s*[★星]|\+\s*\d+)", "", ln).strip()
        if not core:
            continue

        # 1. 专属契合词条：XX契合
        if "契合" in core:
            prefix = core.split("契合", 1)[0].strip()
            if prefix:
                tid = alias_to_aid.get(prefix)
                if tid is None and known_char_names:
                    m_ch = match_known_nickname(
                        prefix,
                        known_char_names,
                        min_similarity=0.50,
                        min_gap=0.10,
                        allow_short_fuzzy=True,
                    )
                    if m_ch.get("matched"):
                        tid = alias_to_aid.get(m_ch["name"])
                if tid:
                    tk = str(tid)
                    harmony_entries.setdefault(tk, []).append(star)
                    harmony_targets[tk] = max(harmony_targets.get(tk, 0), star)
            continue

        # 2. 属性上限
        if "上限" in core:
            matched_cap = False
            for sid, sname in STAT_NAMES.items():
                if sname in core:
                    est = val_num if val_num > 0 else {1: 45, 2: 95, 3: 155}.get(star, 60)
                    cap_bonuses[str(sid)] = max(cap_bonuses.get(str(sid), 0), est)
                    matched_cap = True
                    break
            if matched_cap:
                continue

        # 3. 基础属性
        matched_stat = False
        for sid, sname in STAT_NAMES.items():
            if core == sname or core.startswith(sname) and len(core) <= len(sname) + 1:
                est = val_num if val_num > 0 else {1: 20, 2: 45, 3: 70}.get(star, 35)
                stat_bonuses[str(sid)] = max(stat_bonuses.get(str(sid), 0), est)
                matched_stat = True
                break
        if matched_stat:
            continue

        # 4. 已知词条/适性/白因子/新剧本因子纠偏，或开放技能词条
        matched_name = core
        entry_id = 0
        entry_type = 6
        is_known_special = False
        compact_core = core.replace(" ", "")
        if (
            SNOW_EXP_NAME in compact_core
            or "雪原历练" in compact_core
            or "雪原的历炼" in compact_core
            or ("雪原" in compact_core and ("历练" in compact_core or "历炼" in compact_core))
        ):
            matched_name = SNOW_EXP_NAME
            entry_id = int(cat.get(SNOW_EXP_NAME, {}).get("entry_id") or 0)
            entry_type = int(cat.get(SNOW_EXP_NAME, {}).get("type") or SNOW_EXP_ENTRY_TYPE)
            is_known_special = True
        elif core in cat:
            meta = cat[core]
            matched_name = meta["name"]
            entry_id = meta["entry_id"]
            entry_type = meta["type"]
            is_known_special = True
        elif known_entry_names:
            m_ent = match_known_nickname(core, known_entry_names, min_similarity=0.62)
            if m_ent.get("matched"):
                meta = cat[m_ent["name"]]
                matched_name = meta["name"]
                entry_id = meta["entry_id"]
                entry_type = meta["type"]
                is_known_special = True

        item = {"entry_id": entry_id, "name": matched_name, "star": star, "type": entry_type}
        if not star_explicit:
            item["star_verified"] = False
        if entry_id > 0 or is_known_special:
            special_entries.append(item)
        else:
            sk_id = 0
            sk_rarity = ""
            try:
                from note_advisor import get_skill_catalog_maps as _get_sk_maps
                _, sk_by_name = _get_sk_maps()
                sk_rec = sk_by_name.get(matched_name)
                if isinstance(sk_rec, dict):
                    sk_id = int(sk_rec.get("skill_id") or 0)
                    sk_rarity = str(sk_rec.get("rarity") or "")
            except Exception:
                pass
            sk_obj = {"id": sk_id, "skill_id": sk_id, "name": matched_name, "star": star, "type": 6}
            if not star_explicit:
                sk_obj["star_verified"] = False
            if sk_rarity:
                sk_obj["rarity"] = sk_rarity
            skill_entries.append(sk_obj)

    bonus_map = {0: 0, 1: 2, 2: 5, 3: 10}
    clean_entries = {k: sorted(v, reverse=True)[:10] for k, v in harmony_entries.items() if v}
    max_h_star = max(harmony_targets.values()) if harmony_targets else 0
    max_h_bonus = max((sum(bonus_map.get(s, 0) for s in vs) for vs in clean_entries.values()), default=0)
    return {
        "harmony_targets": harmony_targets,
        "harmony_entries": clean_entries,
        "harmony_star": max_h_star,
        "harmony_bonus": max_h_bonus,
        "stat_bonuses": stat_bonuses,
        "cap_bonuses": cap_bonuses,
        "special_entries": special_entries,
        "skill_entries": skill_entries,
    }


def _scan_real_note_detail_popup(
    norm,
    *,
    avatar_matcher: CharacterAvatarMatcher,
    ocr_engine: LocalOcrEngine,
    entry_catalog: Optional[dict[str, dict]] = None,
) -> Optional[dict]:
    """
    实机 `train_note_detail_view`（绝对居中大卡片弹窗，外围背景暗化）：
    - 顶部左侧正脸半身立绘（分区 HSV 直方图）+ 右上白描边深墨蓝 `评分: XXX`；
    - 中部「基础属性」+ 下部「其他效果」（优先 WinRT/local_ocr 文本解析，无 OCR 时纯 Pillow 兜底提取左侧 Q 头圆图标 + 右侧黄星数）。
    """
    w, h = norm.size
    sx, sy, _extra = note_ui_scale(w, h)
    cx = w / 2.0
    px = norm.load()

    # 1. 检测中心弹窗特征：中轴 W/2 ± 210*sx 存在宽白底黑框行，且左右外围背景暗化
    probe_x0 = max(0, int(round(cx - 210.0 * sx)))
    probe_x1 = min(w, int(round(cx + 210.0 * sx)))
    if probe_x1 - probe_x0 < 120:
        return None
    step_x = max(1, (probe_x1 - probe_x0) // 160)
    xs = list(range(probe_x0, probe_x1, step_x))
    min_hits = max(20, int(round(len(xs) * 0.80)))
    line_ys: list[int] = []
    for y in range(int(round(380.0 * sy)), int(round(880.0 * sy))):
        dark = 0
        for x in xs:
            r, g, b = px[x, y]
            if (0.299 * r + 0.587 * g + 0.114 * b) < 118.0:
                dark += 1
        if dark >= min_hits:
            line_ys.append(y)
    bands: list[int] = []
    prev = -999
    for y in line_ys:
        if y - prev > 4:
            bands.append(y)
        prev = y
    if len(bands) < 4:
        return None

    # 校验弹窗外围暗化遮罩（实机弹出详情时背后笔记库被暗化到平均亮度 < 185）
    side_lumas: list[float] = []
    for rx in (0.10, 0.18, 0.82, 0.90):
        tx = max(0, min(w - 1, int(round(w * rx))))
        for ry in (0.35, 0.55, 0.72):
            ty = max(0, min(h - 1, int(round(h * ry))))
            r, g, b = px[tx, ty]
            side_lumas.append(0.299 * r + 0.587 * g + 0.114 * b)
    if side_lumas and (sum(side_lumas) / len(side_lumas)) > 205.0:
        return None

    # 2. 顶部右上评分（白描边深墨蓝大数字，避开左侧「评分:」汉字）
    sc_x0 = max(0, int(round(cx + 150.0 * sx)))
    sc_x1 = min(w, int(round(cx + 258.0 * sx)))
    sc_y0 = max(0, int(round(230.0 * sy)))
    sc_y1 = min(h, int(round(290.0 * sy)))
    if sc_x1 - sc_x0 < 20 or sc_y1 - sc_y0 < 16:
        return None
    score = read_score_number(norm.crop((sc_x0, sc_y0, sc_x1, sc_y1)))
    if score is None:
        return None

    # 3. 顶部左侧角色半身立绘（头顶发色 + 球衣领口色）+ 右上评分上方角色名 OCR 优先裁决
    pt_x0 = max(0, int(round(cx - 210.0 * sx)))
    pt_x1 = min(w, int(round(cx - 55.0 * sx)))
    pt_y0 = max(0, int(round(162.0 * sy)))
    pt_y1 = min(h, int(round(366.0 * sy)))
    if pt_x1 - pt_x0 < 30 or pt_y1 - pt_y0 < 40:
        return None
    pt_mid_y = pt_y0 + int(round((pt_y1 - pt_y0) * 0.72))
    av_match = avatar_matcher.match_color_hist(
        norm.crop((pt_x0, pt_y0, pt_x1, pt_mid_y)),
        norm.crop((pt_x0, pt_mid_y, pt_x1, pt_y1)),
        min_score=REAL_HIST_MATCH_MIN_SCORE,
        min_gap=REAL_HIST_MATCH_MIN_GAP,
        mask_tl_badge=False,
    )
    name_match = None
    if ocr_engine is not None:
        # 实机详情弹窗角色名位于「评分: XXX」(y=230..290) 正上方，左起 cx+20 兼容 4 字长名且避开右上锁图标
        name_crop = norm.crop((
            max(0, int(round(cx + 20.0 * sx))),
            max(0, int(round(175.0 * sy))),
            min(w, int(round(cx + 255.0 * sx))),
            min(h, int(round(245.0 * sy))),
        ))
        name_match = _recognize_trans_popup_actor_name(name_crop, ocr_engine, avatar_matcher.chars_by_id)
    av_match = _resolve_popup_actor_match(av_match, name_match)
    if not av_match:
        return None

    # 4. 详情卡整体边框品阶
    card_x0 = max(0, int(round(cx - 282.0 * sx)))
    card_x1 = min(w, int(round(cx + 282.0 * sx)))
    card_y0 = max(0, int(round(142.0 * sy)))
    card_y1 = min(h, int(round(922.0 * sy)))
    border_rank = classify_note_border_rank(norm.crop((card_x0, card_y0, card_x1, card_y1)))
    rank = resolve_real_note_rank(score, border_rank)

    # 5. 词条白框区 OCR + 纯 Pillow 左侧圆头/星级兜底
    bx0 = max(0, int(round(cx - 252.0 * sx)))
    bx1 = min(w, int(round(cx + 252.0 * sx)))
    panel_crop = norm.crop((bx0, int(round(405.0 * sy)), bx1, int(round(885.0 * sy))))
    ocr_res = ocr_engine.recognize_text(panel_crop)
    ocr_lines = list(ocr_res.get("lines") or [])
    if not ocr_lines and ocr_res.get("text"):
        ocr_lines = [ln for ln in re.split(r"[\n;；]+", str(ocr_res["text"])) if ln.strip()]
    parsed_entries = parse_detail_entry_lines(ocr_lines, avatar_matcher.chars_by_id, entry_catalog=entry_catalog)
    for sp in parsed_entries.get("special_entries") or []:
        if not isinstance(sp, dict):
            continue
        if sp.get("name") == "经理的超能力":
            sp["entry_id"] = _SUPERPOWER_RANK_TO_EID.get(int(rank or 0), 314)
        elif sp.get("name") == SNOW_EXP_NAME:
            if not int(sp.get("entry_id") or 0):
                sp["entry_id"] = _SNOW_EXP_RANK_TO_EID.get(int(rank or 0), 0)
            if not int(sp.get("type") or 0):
                sp["type"] = SNOW_EXP_ENTRY_TYPE

    # 无论 OCR 是否已读出任意契合词条，始终执行「其他效果」行像素数星（同时识别亮黄星与 3★ 橙红星）：
    # 1) 为 OCR 读不出图形星号而标记 star_verified=False 的词条精准补齐真实星级，杜绝降级覆盖 visual_front 高星；
    # 2) 为无 OCR / 漏识别场景补齐蓝色『雪原』小屋图标与豆豆眼 Q 头圆图标的专属契合词条。
    def _is_detail_star_rgb(rr: int, gg: int, bb: int) -> bool:
        return rr >= 205 and 72 <= gg <= 232 and bb <= 108 and (rr - bb) >= 110

    eff_bands = [y for y in bands if y >= int(round(560.0 * sy))]
    row_pairs: list[tuple[int, int]] = []
    idx = 0
    while idx + 1 < len(eff_bands):
        ry0, ry1 = eff_bands[idx], eff_bands[idx + 1]
        rh = ry1 - ry0
        if int(round(42.0 * sy)) <= rh <= int(round(82.0 * sy)):
            row_pairs.append((ry0, ry1))
            idx += 2
        else:
            idx += 1
    if eff_bands and (not row_pairs or eff_bands[-1] > row_pairs[-1][1]):
        last_top = eff_bands[-1]
        est_h = (row_pairs[-1][1] - row_pairs[-1][0]) if row_pairs else int(round(60.0 * sy))
        if last_top + est_h < int(round(910.0 * sy)):
            row_pairs.append((last_top, last_top + est_h))

    if row_pairs:
        ref_y = (row_pairs[0][0] + row_pairs[0][1]) // 2
        left_border_x = bx0
        for x in range(max(0, int(round(cx - 280.0 * sx))), int(round(cx - 200.0 * sx))):
            r, g, b = px[x, ref_y]
            if (0.299 * r + 0.587 * g + 0.114 * b) < 110.0:
                left_border_x = x
                break

        unverified_items: list[dict] = [
            it
            for grp_key in ("special_entries", "skill_entries")
            for it in (parsed_entries.get(grp_key) or [])
            if isinstance(it, dict) and it.get("star_verified") is False
        ]
        had_ocr_harmony = bool(parsed_entries.get("harmony_targets"))

        for ry0, ry1 in row_pairs:
            # 统计右侧亮黄星 / 3★ 橙红星个数 (1..3)
            star_x0 = max(left_border_x + 40, int(round(bx1 - 140.0 * sx)))
            star_x1 = min(w, int(round(bx1 - 6.0 * sx)))
            star_spans: list[tuple[int, int]] = []
            for x in range(star_x0, star_x1):
                g_cnt = 0
                for y in range(ry0 + 6, max(ry0 + 7, ry1 - 6)):
                    r, g, b = px[x, y]
                    if _is_detail_star_rgb(r, g, b):
                        g_cnt += 1
                if g_cnt >= max(4, int(round(5 * sy))):
                    if not star_spans or x - star_spans[-1][1] > max(3, int(round(3 * sx))):
                        star_spans.append((x, x))
                    else:
                        star_spans[-1] = (star_spans[-1][0], x)
            valid_star_spans = [sp for sp in star_spans if (sp[1] - sp[0] + 1) >= max(5, int(round(6 * sx)))]
            stars = len(valid_star_spans)
            if stars <= 0:
                continue
            clamped_s = max(1, min(3, stars))

            # 检查左侧是否有豆豆眼 Q 头圆图标（含肤色 + 发色）或蓝色『雪原』小屋图标
            ic_x0 = left_border_x + int(round(12.0 * sx))
            ic_x1 = min(w, left_border_x + int(round(72.0 * sx)))
            ic_y0 = ry0 + max(3, int(round(4.0 * sy)))
            ic_y1 = ry1 - max(3, int(round(4.0 * sy)))
            skin_cnt = 0
            hair_cnt = 0
            snow_blue_cnt = 0
            ic_samples = 0
            if ic_x1 - ic_x0 >= 20 and ic_y1 - ic_y0 >= 20:
                for y in range(ic_y0, ic_y1, 2):
                    for x in range(ic_x0, ic_x1, 2):
                        r, g, b = px[x, y]
                        ic_samples += 1
                        if r > 238 and g > 238 and b > 238:
                            continue
                        h_deg, sat, val = _rgb_to_hsv_simple(r, g, b)
                        if 185.0 <= h_deg <= 235.0 and sat >= 0.40 and val >= 0.35:
                            snow_blue_cnt += 1
                        if 5.0 <= h_deg <= 38.0 and 0.05 <= sat <= 0.36 and val > 0.78:
                            skin_cnt += 1
                        elif val < 0.85:
                            hair_cnt += 1

            # 1) 雪原蓝标行：校准已有雪原词条星级或补全缺失项
            if ic_samples > 0 and snow_blue_cnt >= max(16, int(round(ic_samples * 0.10))) and skin_cnt < 10:
                sp_list = parsed_entries.setdefault("special_entries", [])
                snow_item = next(
                    (it for it in sp_list if isinstance(it, dict) and it.get("name") == SNOW_EXP_NAME),
                    None,
                )
                if snow_item is not None:
                    if snow_item.get("star_verified") is False or clamped_s > int(snow_item.get("star") or 0):
                        snow_item["star"] = clamped_s
                    snow_item.pop("star_verified", None)
                    if snow_item in unverified_items:
                        unverified_items.remove(snow_item)
                else:
                    sp_list.append({
                        "entry_id": _SNOW_EXP_RANK_TO_EID.get(int(rank or 0), 0),
                        "name": SNOW_EXP_NAME,
                        "star": clamped_s,
                        "type": SNOW_EXP_ENTRY_TYPE,
                    })
                continue

            # 2) Q 头圆标行：无 OCR 契合时补齐，或当 OCR 读出契合但默认 1★ 时按像素高星修正
            if ic_samples > 0 and skin_cnt >= 12 and hair_cnt >= 18:
                q_crop = norm.crop((ic_x0, ic_y0, ic_x1, ic_y1))
                qm = avatar_matcher.match_color_hist(
                    q_crop,
                    None,
                    min_score=0.58,
                    min_gap=0.015,
                    mask_tl_badge=False,
                )
                if qm:
                    tid = str(qm["actor_id"])
                    if not had_ocr_harmony:
                        parsed_entries.setdefault("harmony_entries", {}).setdefault(tid, []).append(clamped_s)
                        parsed_entries["harmony_targets"][tid] = max(
                            parsed_entries["harmony_targets"].get(tid, 0),
                            clamped_s,
                        )
                    elif tid in parsed_entries["harmony_targets"] and clamped_s > int(parsed_entries["harmony_targets"][tid] or 0):
                        parsed_entries["harmony_targets"][tid] = clamped_s
                        cur_list = list(parsed_entries.get("harmony_entries", {}).get(tid) or [])
                        if cur_list and min(cur_list) == 1:
                            cur_list[cur_list.index(1)] = clamped_s
                            parsed_entries["harmony_entries"][tid] = cur_list
                continue

            # 3) 对未读出显式星号的 OCR 词条，按该行单行 OCR 文字精准对位像素星级
            if unverified_items and ocr_engine is not None and (star_x0 - ic_x0) >= 36:
                row_txt_crop = norm.crop((
                    ic_x0,
                    ry0 + max(2, int(round(3.0 * sy))),
                    max(ic_x0 + 24, star_x0 - 4),
                    ry1 - max(2, int(round(3.0 * sy))),
                ))
                row_ocr = ocr_engine.recognize_text(row_txt_crop, single_line=True)
                row_txt = clean_ocr_text(row_ocr.get("text") or "").replace(" ", "")
                if row_txt:
                    for it in list(unverified_items):
                        nm = str(it.get("name") or "").replace(" ", "")
                        if nm and (
                            nm in row_txt
                            or (len(row_txt) >= 2 and row_txt in nm)
                            or normalized_edit_similarity(row_txt, nm) >= 0.62
                        ):
                            it["star"] = clamped_s
                            it.pop("star_verified", None)
                            unverified_items.remove(it)
                            break

        if parsed_entries["harmony_targets"]:
            bonus_map = {0: 0, 1: 2, 2: 5, 3: 10}
            he_clean = {
                k: sorted(v, reverse=True)[:10]
                for k, v in (parsed_entries.get("harmony_entries") or {}).items()
                if v
            }
            parsed_entries["harmony_entries"] = he_clean
            max_h_star = max(parsed_entries["harmony_targets"].values())
            parsed_entries["harmony_star"] = max_h_star
            parsed_entries["harmony_bonus"] = max(
                (sum(bonus_map.get(s, 0) for s in vs) for vs in he_clean.values()),
                default=bonus_map.get(max_h_star, 0),
            )

    detail_note = {
        "actor_id": av_match["actor_id"],
        "actor_name": av_match["actor_name"],
        "score": int(score),
        "rank": int(rank),
        "border_rank": int(border_rank),
        "confidence": av_match["confidence"],
        "precision_layer": "visual_detail",
        "source": "visual_detail",
        "detail_level": "detail",
        "ocr_lines": ocr_lines,
        **parsed_entries,
    }
    return {
        "valid": True,
        "view_type": "train_note_detail_view",
        "detail_note": detail_note,
        "cards": [detail_note],
        "layout_mode": "real_centered_popup",
    }


def scan_note_detail_frame(
    img,
    *,
    avatar_matcher: Optional[CharacterAvatarMatcher] = None,
    ocr_engine: Optional[LocalOcrEngine] = None,
    entry_catalog: Optional[dict[str, dict]] = None,
) -> dict:
    """
    入口 3：`train_note_detail_view`（笔记详情弹窗）。
    优先检测实机绝对居中弹窗，未命中时回退经典合成弹窗区域。
    提取角色头像、总评分、品质，并借助 local_ocr + 角色/词条词典纠偏提取背面「XX契合 ★」与技能词条。
    """
    if Image is None or img is None:
        return {"valid": False, "view_type": "train_note_detail_view", "detail_note": None}
    norm = normalize_game_frame(img)
    w, h = norm.size
    am = avatar_matcher or get_default_avatar_matcher()
    am.ensure_loaded()
    ocr = ocr_engine or get_default_ocr_engine()

    # ── 优先路径：实机居中弹窗 ──
    real_det = _scan_real_note_detail_popup(
        norm,
        avatar_matcher=am,
        ocr_engine=ocr,
        entry_catalog=entry_catalog,
    )
    if real_det is not None:
        return real_det

    # ── 回退路径：经典 16:9 合成测试弹窗 ──
    av_crop = norm.crop((
        int(round(DETAIL_AVATAR_BOX_R[0] * w)),
        int(round(DETAIL_AVATAR_BOX_R[1] * h)),
        int(round(DETAIL_AVATAR_BOX_R[2] * w)),
        int(round(DETAIL_AVATAR_BOX_R[3] * h)),
    ))
    av_match = am.match(av_crop)
    if not av_match:
        return {"valid": False, "view_type": "train_note_detail_view", "detail_note": None}

    sc_crop = norm.crop((
        int(round(DETAIL_SCORE_BOX_R[0] * w)),
        int(round(DETAIL_SCORE_BOX_R[1] * h)),
        int(round(DETAIL_SCORE_BOX_R[2] * w)),
        int(round(DETAIL_SCORE_BOX_R[3] * h)),
    ))
    score = read_score_number(sc_crop)
    if score is None:
        return {"valid": False, "view_type": "train_note_detail_view", "detail_note": None}

    panel_crop = norm.crop((
        int(round(DETAIL_PANEL_BOX_R[0] * w)),
        int(round(DETAIL_PANEL_BOX_R[1] * h)),
        int(round(DETAIL_PANEL_BOX_R[2] * w)),
        int(round(DETAIL_PANEL_BOX_R[3] * h)),
    ))
    ocr_res = ocr.recognize_text(panel_crop)
    ocr_lines = list(ocr_res.get("lines") or [])
    if not ocr_lines and ocr_res.get("text"):
        ocr_lines = [ln for ln in re.split(r"[\n;；]+", str(ocr_res["text"])) if ln.strip()]

    parsed_entries = parse_detail_entry_lines(ocr_lines, am.chars_by_id, entry_catalog=entry_catalog)
    rank = calibrate_rank_from_score(score)
    detail_note = {
        "actor_id": av_match["actor_id"],
        "actor_name": av_match["actor_name"],
        "score": int(score),
        "rank": int(rank),
        "confidence": av_match["confidence"],
        "precision_layer": "visual_detail",
        "source": "visual_detail",
        "detail_level": "detail",
        "ocr_lines": ocr_lines,
        **parsed_entries,
    }
    return {
        "valid": True,
        "view_type": "train_note_detail_view",
        "detail_note": detail_note,
        "cards": [detail_note],
    }


def scan_friend_list_frame(
    img,
    *,
    avatar_matcher: Optional[CharacterAvatarMatcher] = None,
    ocr_engine: Optional[LocalOcrEngine] = None,
    known_friends: Optional[Iterable[str]] = None,
) -> dict:
    """
    入口 4：`friend_main_view_v2`（好友列表）。
    严格避开左侧好友圆形个人头像，仅扫描好友昵称条与右侧长方形出借笔记卡片，增量刷新 `friend` 桶。
    """
    if Image is None or img is None:
        return {"valid": False, "view_type": "friend_main_view_v2", "bucket": "friend", "cards": []}
    norm = normalize_game_frame(img)
    w, h = norm.size
    am = avatar_matcher or get_default_avatar_matcher()
    am.ensure_loaded()
    ocr = ocr_engine or get_default_ocr_engine()

    row_rys = _detect_card_row_tops(
        norm,
        x0_rx=FRIEND_ROW_X0_RX + FRIEND_ROW_W_RX * 0.62,
        x1_rx=FRIEND_ROW_X0_RX + FRIEND_ROW_W_RX * 0.98,
        ry_min=0.140,
        ry_max=0.760,
        card_h_ry=FRIEND_ROW_H_RY,
        default_rys=FRIEND_DEFAULT_ROW_RYS,
        min_pitch_ry=FRIEND_ROW_H_RY + 0.008,
    )
    rx0 = int(round(FRIEND_ROW_X0_RX * w))
    rw = int(round(FRIEND_ROW_W_RX * w))
    rh = int(round(FRIEND_ROW_H_RY * h))

    cards: list[dict] = []
    for r_idx, ry in enumerate(row_rys):
        y0 = int(round(ry * h))
        if y0 < 0 or (y0 + rh) > h:
            continue
        row_img = norm.crop((rx0, y0, min(w, rx0 + rw), min(h, y0 + rh)))
        bw, bh = row_img.size
        # 严格跳过左侧 [0.00..0.12] 好友个人圆形头像，仅取昵称条 [0.13..0.44] 与右侧笔记卡 [0.62..0.98]
        card_x0 = int(bw * 0.62)
        card_x1 = int(bw * 0.98)
        card_y0 = int(bh * 0.06)
        card_y1 = int(bh * 0.94)
        card_crop = row_img.crop((card_x0, card_y0, card_x1, card_y1))
        cw, ch = card_crop.size
        if cw < 40 or ch < 32:
            continue

        score = read_score_number(card_crop.crop((int(cw * 0.46), int(ch * 0.08), int(cw * 0.96), int(ch * 0.50))))
        if score is None:
            continue

        is_gray = detect_card_borrowed_gray(card_crop)
        av_match = avatar_matcher.match(
            card_crop.crop((int(cw * 0.04), int(ch * 0.08), int(cw * 0.44), int(ch * 0.90))),
            is_gray=is_gray,
        ) if avatar_matcher else am.match(
            card_crop.crop((int(cw * 0.04), int(ch * 0.08), int(cw * 0.44), int(ch * 0.90))),
            is_gray=is_gray,
        )
        if not av_match:
            continue

        nick_crop = row_img.crop((int(bw * 0.13), int(bh * 0.14), int(bw * 0.44), int(bh * 0.52)))
        nick_res = ocr.recognize_nickname(nick_crop, known_names=known_friends)
        border_rank = classify_note_border_rank(card_crop)
        rank = resolve_real_note_rank(score, border_rank)
        badges = detect_card_stat_badges(card_crop.crop((int(cw * 0.46), int(ch * 0.54), int(cw * 0.95), int(ch * 0.92))))

        cards.append({
            "actor_id": av_match["actor_id"],
            "actor_name": av_match["actor_name"],
            "score": int(score),
            "rank": int(rank),
            "border_rank": int(border_rank),
            "stat_ids": badges["stat_ids"],
            "cap_ids": badges["cap_ids"],
            "friend": nick_res["name"],
            "friend_raw_ocr": nick_res["raw_text"],
            "nickname_fingerprint": nick_res["fingerprint"],
            "nickname_is_fallback": nick_res["is_fingerprint_fallback"],
            "borrow_sources": ["friend"],
            "bucket": "friend",
            "borrowed_today": is_gray,
            "confidence": av_match["confidence"],
            "gap": av_match["gap"],
            "row": r_idx,
            "precision_layer": "visual_front",
            "source": "visual_front",
        })

    return {
        "valid": bool(cards),
        "view_type": "friend_main_view_v2",
        "bucket": "friend",
        "cards": cards,
        "incremental_only": True,
    }


def detect_three_line_stat_boxes(
    img,
    x0: int,
    x1: int,
    y_min: int,
    y_max: int,
    *,
    min_box_w: float,
    max_box_w: float,
    min_row_h: float,
    max_row_h: float,
    luma_thresh: float = 148.0,
) -> list[tuple[int, int, int, int, int]]:
    """
    检测「两行属性盒共享中线」形成的 3 条等距连续暗水平线 `(bx0, bx1, y_top, y_mid, y_bot)`。
    用于完赛/托管结算分解页（`education_end_reward_view` / `education_auto_end_reward_view`）
    以及批量分解/合成结果页中的近正方形小卡，天然支持单卡居中与 2~N 卡横排/多行网格。
    """
    if Image is None or img is None:
        return []
    w, h = img.size
    cx0 = max(0, min(w - 1, int(x0)))
    cx1 = max(cx0 + 1, min(w, int(x1)))
    cy0 = max(0, min(h - 1, int(y_min)))
    cy1 = max(cy0 + 1, min(h, int(y_max)))
    rw = cx1 - cx0
    rh = cy1 - cy0
    if rw < int(min_box_w) or rh < int(min_row_h * 2):
        return []

    gray = img.crop((cx0, cy0, cx1, cy1)).convert("L")
    min_w_px = max(40, int(round(min_box_w)))
    max_w_px = max(min_w_px + 10, int(round(max_box_w)))
    raw_segs: list[tuple[int, int, int]] = []  # (abs_x0, abs_x1, abs_y)

    # 1. 逐行抽取满足宽度区间的连续暗水平线段（容忍 2px 抗锯齿微断）
    try:
        import numpy as np  # type: ignore

        g_arr = np.asarray(gray, dtype=np.uint8)
        dark_mask = g_arr < int(round(luma_thresh))
        row_counts = dark_mask.sum(axis=1)
        cand_ys = np.where(row_counts >= min_w_px)[0]
        for ry in cand_ys:
            row_d = dark_mask[int(ry)]
            xs = np.where(row_d)[0]
            if len(xs) < min_w_px:
                continue
            gaps = np.where(np.diff(xs) > 3)[0]
            starts = np.concatenate(([0], gaps + 1))
            ends = np.concatenate((gaps, [len(xs) - 1]))
            for s_i, e_i in zip(starts, ends):
                sx0 = int(xs[s_i])
                sx1 = int(xs[e_i])
                seg_w = sx1 - sx0 + 1
                if min_w_px <= seg_w <= max_w_px:
                    raw_segs.append((cx0 + sx0, cx0 + sx1, cy0 + int(ry)))
        g_luma = g_arr
    except Exception:
        g_luma = None
        px_g = gray.load()
        for ry in range(rh):
            seg_start = -1
            last_dark = -10
            for rx in range(rw):
                if px_g[rx, ry] < luma_thresh:
                    if seg_start < 0:
                        seg_start = rx
                    elif rx - last_dark > 3:
                        seg_w = last_dark - seg_start + 1
                        if min_w_px <= seg_w <= max_w_px:
                            raw_segs.append((cx0 + seg_start, cx0 + last_dark, cy0 + ry))
                        seg_start = rx
                    last_dark = rx
            if seg_start >= 0:
                seg_w = last_dark - seg_start + 1
                if min_w_px <= seg_w <= max_w_px:
                    raw_segs.append((cx0 + seg_start, cx0 + last_dark, cy0 + ry))

    if len(raw_segs) < 3:
        return []

    # 2. 将相邻行（<= 3px）且左右端点对齐（<= 14px）的像素线合并为逻辑横线
    lines: list[dict] = []
    for sx0, sx1, sy in raw_segs:
        merged = False
        for ln in reversed(lines):
            if sy - ln["y_max"] > 4:
                break
            if abs(sx0 - ln["x0"]) <= 14 and abs(sx1 - ln["x1"]) <= 14:
                cnt = ln["cnt"] + 1
                ln["x0"] = (ln["x0"] * ln["cnt"] + sx0) / cnt
                ln["x1"] = (ln["x1"] * ln["cnt"] + sx1) / cnt
                ln["y_sum"] += sy
                ln["y_max"] = sy
                ln["cnt"] = cnt
                merged = True
                break
        if not merged:
            lines.append({"x0": float(sx0), "x1": float(sx1), "y_sum": float(sy), "y_max": sy, "cnt": 1})

    norm_lines: list[tuple[int, int, int]] = [
        (int(round(ln["x0"])), int(round(ln["x1"])), int(round(ln["y_sum"] / ln["cnt"])))
        for ln in lines
    ]

    def _box_interior_luma(bx0: int, bx1: int, ry0: int, ry1: int) -> float:
        iy0 = max(cy0, ry0 + 4)
        iy1 = min(cy1, ry1 - 4)
        ix0 = max(cx0, bx0 + 8)
        ix1 = min(cx1, bx1 - 8)
        if ix1 - ix0 < 20 or iy1 - iy0 < 6:
            return 0.0
        if g_luma is not None:
            sub = g_luma[iy0 - cy0 : iy1 - cy0, ix0 - cx0 : ix1 - cx0]
            return float(sub.mean()) if sub.size > 0 else 0.0
        crop = gray.crop((ix0 - cx0, iy0 - cy0, ix1 - cx0, iy1 - cy0))
        pix = list(crop.getdata())
        return (sum(pix) / float(len(pix))) if pix else 0.0

    # 3. 寻找同列对齐的 3 条等距线，并校验两行内部均为亮白底
    candidates: list[tuple[int, int, int, int, int]] = []
    n = len(norm_lines)
    for i in range(n):
        ax0, ax1, ay = norm_lines[i]
        for j in range(i + 1, n):
            bx0, bx1, by = norm_lines[j]
            dy1 = by - ay
            if dy1 < min_row_h:
                continue
            if dy1 > max_row_h:
                break
            if abs(bx0 - ax0) > 14 or abs(bx1 - ax1) > 14:
                continue
            tol = max(4, int(round(0.15 * dy1)))
            for k in range(j + 1, n):
                kx0, kx1, ky = norm_lines[k]
                dy2 = ky - by
                if dy2 < min_row_h:
                    continue
                if dy2 > max_row_h:
                    break
                if abs(kx0 - ax0) > 14 or abs(kx1 - ax1) > 14:
                    continue
                if abs(dy2 - dy1) > tol:
                    continue
                mx0 = int(round((ax0 + bx0 + kx0) / 3.0))
                mx1 = int(round((ax1 + bx1 + kx1) / 3.0))
                if _box_interior_luma(mx0, mx1, ay, by) < 185.0:
                    continue
                if _box_interior_luma(mx0, mx1, by, ky) < 185.0:
                    continue
                candidates.append((mx0, mx1, ay, by, ky))

    if not candidates:
        return []

    # 4. 去重同卡重叠候选（按 y_top 行、x0 列排序）
    candidates.sort(key=lambda b: (b[2] // max(20, int(min_row_h)), b[0]))
    deduped: list[tuple[int, int, int, int, int]] = []
    for box in candidates:
        dup = False
        for ex in deduped:
            if abs(box[0] - ex[0]) < min_w_px * 0.5 and abs(box[2] - ex[2]) < min_row_h * 1.5:
                dup = True
                break
        if not dup:
            deduped.append(box)
    return deduped


def _extract_score_from_crop(
    num_crop,
    full_crop,
    ocr_engine: Optional[LocalOcrEngine] = None,
    *,
    min_val: int = 40,
    max_val: int = 1200,
) -> Optional[int]:
    """优先纯 Pillow `read_score_number`，未命中时 2× 放大走 OCR 正则兜底。"""
    sc = read_score_number(num_crop, min_val=min_val, max_val=max_val)
    if sc is not None:
        return int(sc)
    if ocr_engine is None or full_crop is None or Image is None:
        return None
    try:
        resample = getattr(getattr(Image, "Resampling", Image), "BICUBIC", 3)
        fw, fh = full_crop.size
        scaled = full_crop.resize((max(1, fw * 2), max(1, fh * 2)), resample) if fh < 60 else full_crop
        res = ocr_engine.recognize_text(scaled)
        txt = str(res.get("text") or "")
        # 优先匹配「评分」后面的 2~4 位数字，其次匹配独立 2~4 位数字
        m = re.search(r"评分[:：]?\s*(\d{2,4})", txt)
        if not m:
            nums = [int(x) for x in re.findall(r"\b(\d{2,4})\b", txt) if min_val <= int(x) <= max_val]
            if nums:
                return nums[-1]
            return None
        val = int(m.group(1))
        if min_val <= val <= max_val:
            return val
    except Exception:
        return None
    return None


def _match_actor_by_name_text(text: str, chars_by_id: dict[int, dict]) -> Optional[dict]:
    """
    根据弹窗右上角色白字 OCR 精确匹配全服角色表（用于与立绘直方图交叉校验或作为主证）。
    同时覆盖 `short_name`、`show_name`、`aliases` 与兼容字段 `name`，并区分 `exact` 精确命中与 `sub` 子串命中：
    - 单字文本仅允许 `exact` 命中，禁止走 `sub` 防止未实装单字名（如 `1043 林`）与多字角色（如 `1039 林原`）误撞；
    - 当已实装角色与未实装角色同时命中时，优先保留已实装角色避免内鬼挤成多候选。
    """
    clean = re.sub(r"[\s·•・\.\-_]+", "", str(text or "")).strip()
    if not clean or not chars_by_id:
        return None
    exact_hits: list[tuple[int, str, bool]] = []
    sub_hits: list[tuple[int, str, bool]] = []
    for aid, info in chars_by_id.items():
        if not isinstance(info, dict):
            continue
        short_n = str(info.get("short_name") or "").strip()
        show_n = str(info.get("show_name") or "").strip()
        legacy_n = str(info.get("name") or "").strip()
        aliases = info.get("aliases")
        cand_names: list[str] = [short_n, show_n, legacy_n]
        if isinstance(aliases, (list, tuple)):
            cand_names.extend(str(a or "").strip() for a in aliases)
        display_name = short_n or show_n or legacy_n or str(aid)
        is_released = info.get("released") is not False

        matched_exact = False
        matched_sub = False
        seen_clean: set[str] = set()
        for nm in cand_names:
            if not nm:
                continue
            nm_clean = re.sub(r"[\s·•・\.\-_]+", "", nm)
            if not nm_clean or nm_clean in seen_clean:
                continue
            seen_clean.add(nm_clean)
            if clean == nm_clean:
                matched_exact = True
                break
            if len(clean) >= 2 and len(nm_clean) >= 2 and (nm_clean in clean or clean in nm_clean):
                matched_sub = True
        if matched_exact:
            exact_hits.append((int(aid), display_name, is_released))
        elif matched_sub:
            sub_hits.append((int(aid), display_name, is_released))

    def _narrow_unique(hits: list[tuple[int, str, bool]]) -> Optional[tuple[int, str]]:
        if len(hits) == 1:
            return hits[0][0], hits[0][1]
        if len(hits) > 1:
            rel_only = [h for h in hits if h[2]]
            if len(rel_only) == 1:
                return rel_only[0][0], rel_only[0][1]
        return None

    exact_pick = _narrow_unique(exact_hits)
    if exact_pick is not None:
        aid, aname = exact_pick
        return {
            "actor_id": aid,
            "actor_name": aname,
            "confidence": 0.95,
            "template_source": "ocr_name",
            "match_kind": "exact",
        }
    sub_pick = _narrow_unique(sub_hits)
    if sub_pick is not None:
        aid, aname = sub_pick
        return {
            "actor_id": aid,
            "actor_name": aname,
            "confidence": 0.92,
            "template_source": "ocr_name",
            "match_kind": "sub",
        }
    return None


def _recognize_trans_popup_actor_name(
    name_crop,
    ocr_engine: Optional[LocalOcrEngine],
    chars_by_id: dict[int, dict],
) -> Optional[dict]:
    """
    识别单卡传承结果弹窗右上白字角色名：
    - 兼容 `text` 为空时回退拼接 `lines`；
    - 若原裁片在彩卡高亮光束背景下首次未命中，自动追加 1 次 2× 放大对比度增强重试。
    """
    if ocr_engine is None or name_crop is None or not chars_by_id:
        return None

    def _run_once(crop_im) -> Optional[dict]:
        try:
            nres = ocr_engine.recognize_text(crop_im)
        except Exception:
            return None
        if not isinstance(nres, dict):
            return None
        txt = str(nres.get("text") or "").strip()
        if not txt and nres.get("lines"):
            txt = " ".join(str(x) for x in nres["lines"] if str(x or "").strip())
        matched = _match_actor_by_name_text(txt, chars_by_id)
        if matched is None:
            return None
        raw_conf = nres.get("confidence")
        if raw_conf is not None:
            try:
                f_conf = float(raw_conf)
                if f_conf > 0.0:
                    matched["ocr_confidence"] = f_conf
            except (TypeError, ValueError):
                pass
        return matched

    first = _run_once(name_crop)
    if first is not None:
        return first

    # 首次未命中时做一次轻量 2× 放大 + 纯 PIL.Image 线性对比度拉伸重试，提升彩卡亮底白字检出率（零新增子模块依赖）
    if Image is not None and hasattr(name_crop, "size") and hasattr(name_crop, "resize"):
        try:
            cw, ch = name_crop.size
            if cw >= 20 and ch >= 12:
                resample = getattr(getattr(Image, "Resampling", Image), "BICUBIC", 3)
                up = name_crop.resize((cw * 2, ch * 2), resample).convert("RGB")
                extrema = up.getextrema()
                if extrema and len(extrema) == 3:
                    luts: list[int] = []
                    for lo, hi in extrema:
                        span = max(1, int(hi) - int(lo))
                        if span < 245:
                            luts.extend(
                                max(0, min(255, int(round((v - lo) * 255.0 / span))))
                                for v in range(256)
                            )
                        else:
                            luts.extend(range(256))
                    up = up.point(luts)
                return _run_once(up)
        except Exception:
            return None
    return None


def _resolve_popup_actor_match(
    av_match: Optional[dict],
    name_match: Optional[dict],
) -> Optional[dict]:
    """
    合并居中大弹窗（单卡传承结果弹窗 / 笔记详情弹窗）的「立绘直方图」与「右上角色名 OCR」裁决：
    - 精确命中全服角色名（exact）时无条件优先采信角色名，杜绝 HSV 直方图近邻（毒岛/清水 vs 野上等）反压；
    - 仅当角色名为模糊子串命中且 OCR 显式给出极低置信度(<0.60)，同时立绘直方图压倒性胜出(>=0.88 且 gap>=0.08)时才保留直方图；
    - 无 OCR 或未命中时平滑回退立绘直方图。
    """
    if av_match is None:
        return name_match
    if name_match is None:
        return av_match
    if av_match.get("actor_id") == name_match.get("actor_id"):
        merged = dict(av_match)
        merged["confidence"] = max(
            float(av_match.get("confidence") or 0.0),
            float(name_match.get("confidence") or 0.95),
        )
        return merged
    n_kind = str(name_match.get("match_kind") or "exact")
    n_ocr_conf = name_match.get("ocr_confidence")
    av_conf = float(av_match.get("confidence") or 0.0)
    av_gap = float(av_match.get("gap") or 0.0)
    keep_hist = (
        n_kind != "exact"
        and n_ocr_conf is not None
        and float(n_ocr_conf) < 0.60
        and av_conf >= 0.88
        and av_gap >= 0.08
    )
    return av_match if keep_hist else name_match


def _read_two_stat_rows_ocr(
    row1_crop,
    row2_crop,
    ocr_engine: Optional[LocalOcrEngine],
) -> tuple[dict[str, int], dict[str, int]]:
    """对两行属性白盒做 2× 放大 OCR（压缩数字间空格 + 右侧纯 Pillow 数值交叉修正）走 `parse_real_stat_box_line` 解析。"""
    stat_bonuses: dict[str, int] = {}
    cap_bonuses: dict[str, int] = {}
    if ocr_engine is None or Image is None:
        return stat_bonuses, cap_bonuses
    resample = getattr(getattr(Image, "Resampling", Image), "BICUBIC", 3)
    for crop in (row1_crop, row2_crop):
        if crop is None or crop.size[0] < 24 or crop.size[1] < 12:
            continue
        cw, ch = crop.size
        scaled = crop.resize((cw * 2, ch * 2), resample) if ch < 56 else crop
        res = ocr_engine.recognize_text(scaled)
        txt = str(res.get("text") or "").strip()
        if not txt and res.get("lines"):
            txt = " ".join(str(x) for x in res["lines"])
        # 压缩数字间空格（如 "+ 3 9" -> "+39"）防止 parse_real_stat_box_line 只抓末位数字
        txt_compact = re.sub(r"(\+)\s*(\d(?:\s*\d){0,3})", lambda m: "+" + re.sub(r"\s+", "", m.group(2)), txt)
        parsed = parse_real_stat_box_line(txt_compact)
        if not parsed:
            continue
        kind, sid, val = parsed
        num_sub = crop.crop((int(round(cw * 0.52)), 0, cw, ch))
        pil_val = read_score_number(num_sub, min_val=10, max_val=300)
        if pil_val is not None and val < 10 and pil_val >= 10:
            val = int(pil_val)
        if kind == "stat" and val > 0:
            stat_bonuses[str(sid)] = max(stat_bonuses.get(str(sid), 0), int(val))
        elif kind == "cap" and val > 0:
            cap_bonuses[str(sid)] = max(cap_bonuses.get(str(sid), 0), int(val))
    return stat_bonuses, cap_bonuses


def _count_gold_stars_in_strip(norm, x0: int, x1: int, y0: int, y1: int, sx: float, sy: float) -> int:
    """纯 Pillow 统计词条白盒右侧亮黄星数量 (0..3)。"""
    w, h = norm.size
    cx0 = max(0, min(w - 1, int(x0)))
    cx1 = max(cx0 + 1, min(w, int(x1)))
    cy0 = max(0, min(h - 1, int(y0)))
    cy1 = max(cy0 + 1, min(h, int(y1)))
    if cx1 - cx0 < 12 or cy1 - cy0 < 10:
        return 0
    px = norm.load()
    star_spans: list[tuple[int, int]] = []
    min_col_hits = max(3, int(round(4.5 * sy)))
    min_gap = max(2, int(round(3.0 * sx)))
    min_span_w = max(4, int(round(5.5 * sx)))
    for x in range(cx0, cx1):
        g_cnt = 0
        for y in range(cy0, cy1):
            r, g, b = px[x, y]
            if r > 220 and 148 < g < 232 and b < 105:
                g_cnt += 1
        if g_cnt >= min_col_hits:
            if not star_spans or x - star_spans[-1][1] > min_gap:
                star_spans.append((x, x))
            else:
                star_spans[-1] = (star_spans[-1][0], x)
    stars = len([sp for sp in star_spans if (sp[1] - sp[0] + 1) >= min_span_w])
    return min(3, stars)


def _parse_three_line_card(
    norm,
    box: tuple[int, int, int, int, int],
    *,
    avatar_matcher: CharacterAvatarMatcher,
    ocr_engine: Optional[LocalOcrEngine] = None,
    read_stats: bool = True,
) -> Optional[dict]:
    """根据 3 线等距属性盒 `(bx0, bx1, y_top, y_mid, y_bot)` 解析单张结算/多卡小卡。"""
    w, h = norm.size
    bx0, bx1, y_top, y_mid, y_bot = box
    box_w = float(bx1 - bx0)
    row_h = float(y_bot - y_top) / 2.0
    if box_w < 60.0 or row_h < 14.0:
        return None

    # 反推整张卡片主体外框（紧贴卡片白框内缘，避免吃到外围浅色柔光背景）
    pad_x = max(2, int(round(box_w * 0.036)))
    card_x0 = max(0, bx0 - pad_x)
    card_x1 = min(w, bx1 + pad_x)
    card_y0 = max(0, int(round(y_top - 3.45 * row_h)))
    card_y1 = min(h, int(round(y_bot + 0.94 * row_h)))
    card_w = card_x1 - card_x0
    card_h = card_y1 - card_y0
    if card_w < 70 or card_h < 80:
        return None

    # 1. 底部评分（避开 y_bot 黑线与左侧「评分:」汉字）
    sc_y0 = min(card_y1 - 4, y_bot + max(2, int(round(row_h * 0.10))))
    sc_y1 = min(card_y1, y_bot + max(12, int(round(row_h * 0.88))))
    sc_num_x0 = max(card_x0, int(round(bx0 + box_w * 0.30)))
    sc_num_x1 = min(card_x1, int(round(bx1 - box_w * 0.08)))
    score = _extract_score_from_crop(
        norm.crop((sc_num_x0, sc_y0, sc_num_x1, sc_y1)),
        norm.crop((bx0, sc_y0, bx1, sc_y1)),
        ocr_engine=ocr_engine,
    )
    if score is None:
        return None

    # 2. 右半部半身立绘（严格避开左半部笔记本图标）
    pt_x0 = max(card_x0, int(round(card_x0 + card_w * 0.46)))
    pt_x1 = min(card_x1, int(round(card_x1 - card_w * 0.04)))
    pt_y0 = max(card_y0, int(round(card_y0 + card_h * 0.04)))
    pt_y1 = max(pt_y0 + 20, y_top - 2)
    if pt_x1 - pt_x0 < 24 or pt_y1 - pt_y0 < 28:
        return None
    pt_mid = pt_y0 + int(round((pt_y1 - pt_y0) * 0.72))
    av_match = avatar_matcher.match_color_hist(
        norm.crop((pt_x0, pt_y0, pt_x1, pt_mid)),
        norm.crop((pt_x0, pt_mid, pt_x1, pt_y1)),
        min_score=REAL_HIST_MATCH_MIN_SCORE,
        min_gap=REAL_HIST_MATCH_MIN_GAP,
        mask_tl_badge=False,
    )
    if not av_match:
        return None

    # 3. 边框与上半部放射横幅品阶判定 + 实机分值下界护栏
    br_card = classify_note_border_rank(norm.crop((card_x0, card_y0, card_x1, card_y1)))
    br_top = classify_note_border_rank(
        norm.crop((card_x0 + 3, card_y0 + 2, card_x1 - 3, max(card_y0 + 20, y_top - 3)))
    )
    border_rank = br_card if br_card >= 2 else br_top
    if br_top == 7 and br_card in (0, 1, 7):
        border_rank = 7
    if border_rank >= 6 and int(score) < 200:
        return None
    rank = resolve_real_note_rank(int(score), int(border_rank))

    # 4. 正面两行属性（2× 放大 OCR + 封闭词表容错）
    stat_bonuses: dict[str, int] = {}
    cap_bonuses: dict[str, int] = {}
    if read_stats and ocr_engine is not None:
        r1 = norm.crop((bx0 + 3, y_top + 2, bx1 - 3, max(y_top + 8, y_mid - 2)))
        r2 = norm.crop((bx0 + 3, y_mid + 2, bx1 - 3, max(y_mid + 8, y_bot - 2)))
        stat_bonuses, cap_bonuses = _read_two_stat_rows_ocr(r1, r2, ocr_engine)

    return {
        "actor_id": int(av_match["actor_id"]),
        "actor_name": str(av_match["actor_name"]),
        "score": int(score),
        "rank": int(rank),
        "border_rank": int(border_rank),
        "confidence": float(av_match["confidence"]),
        "precision_layer": "visual_front",
        "source": "visual_front",
        "stat_bonuses": stat_bonuses,
        "cap_bonuses": cap_bonuses,
        "harmony_targets": {},
        "harmony_star": 0,
        "harmony_bonus": 0,
        "special_entries": [],
        "skill_entries": [],
        "card_box": [int(card_x0), int(card_y0), int(card_x1), int(card_y1)],
    }


def scan_edu_end_note_breakdown_frame(
    img,
    *,
    avatar_matcher: Optional[CharacterAvatarMatcher] = None,
    ocr_engine: Optional[LocalOcrEngine] = None,
    read_stats: bool = True,
) -> dict:
    """
    入口 5：完赛/托管结算分解后画面（`education_end_reward_view` / `education_auto_end_reward_view`）。
    识别「恭喜获得 · 训练笔记」区域内的 1~N 张 3 线等距小卡。
    """
    if Image is None or img is None:
        return {"valid": False, "view_type": "edu_end_note_breakdown_result", "cards": []}
    norm = normalize_game_frame(img)
    w, h = norm.size
    _, sy, _ = note_ui_scale(w, h)
    am = avatar_matcher or get_default_avatar_matcher()
    am.ensure_loaded()
    ocr = ocr_engine or get_default_ocr_engine()

    boxes = detect_three_line_stat_boxes(
        norm,
        int(round(w * 0.06)),
        int(round(w * 0.94)),
        int(round(h * 0.50)),
        int(round(h * 0.85)),
        min_box_w=175.0 * sy,
        max_box_w=285.0 * sy,
        min_row_h=28.0 * sy,
        max_row_h=54.0 * sy,
    )
    if not boxes:
        return {"valid": False, "view_type": "edu_end_note_breakdown_result", "cards": []}

    cards: list[dict] = []
    for box in boxes:
        c = _parse_three_line_card(norm, box, avatar_matcher=am, ocr_engine=ocr, read_stats=read_stats)
        if c is not None:
            cards.append(c)

    return {
        "valid": bool(cards),
        "view_type": "edu_end_note_breakdown_result",
        "bucket": "own",
        "cards": cards,
        "layout_mode": "edu_end_three_line",
    }


def _scan_real_note_trans_single_popup(
    norm,
    *,
    avatar_matcher: CharacterAvatarMatcher,
    ocr_engine: LocalOcrEngine,
    entry_catalog: Optional[dict[str, dict]] = None,
    read_stats: bool = True,
) -> Optional[dict]:
    """
    实机 `train_note_trans_result_view`（单卡记录/分解/合成「记录成功」居中大弹窗）：
    - 顶部左侧立绘 + 右上白字角色名双重互证；
    - 中部「基础属性」两行白框（4 条暗水平线，@1080p y ≈ 557 / 597 / 609 / 649）；
    - 下部「其他效果」词条（OCR + 纯 Pillow 右侧黄星数补齐）；
    - 右下角 `评分: XXX`（纯 Pillow 数字读取 + OCR 兜底）。
    """
    w, h = norm.size
    sx, sy, _ = note_ui_scale(w, h)
    cx = w / 2.0
    px = norm.load()

    # 1. 校验弹窗外围暗化遮罩
    side_lumas: list[float] = []
    for rx in (0.10, 0.18, 0.82, 0.90):
        tx = max(0, min(w - 1, int(round(w * rx))))
        for ry in (0.35, 0.55, 0.72):
            ty = max(0, min(h - 1, int(round(h * ry))))
            r, g, b = px[tx, ty]
            side_lumas.append(0.299 * r + 0.587 * g + 0.114 * b)
    if side_lumas and (sum(side_lumas) / len(side_lumas)) > 205.0:
        return None

    # 2. 在中轴 cx ± 195*sx、y ∈ [500..700]*sy 找「基础属性」两行白框的 4 条暗水平线
    probe_x0 = max(0, int(round(cx - 195.0 * sx)))
    probe_x1 = min(w, int(round(cx + 195.0 * sx)))
    if probe_x1 - probe_x0 < 120:
        return None
    step_x = max(1, (probe_x1 - probe_x0) // 140)
    xs = list(range(probe_x0, probe_x1, step_x))
    min_hits = max(20, int(round(len(xs) * 0.78)))
    line_ys: list[int] = []
    for y in range(max(0, int(round(500.0 * sy))), min(h, int(round(700.0 * sy)))):
        dark = 0
        for x in xs:
            r, g, b = px[x, y]
            if (0.299 * r + 0.587 * g + 0.114 * b) < 125.0:
                dark += 1
        if dark >= min_hits:
            line_ys.append(y)
    bands: list[int] = []
    prev = -999
    for y in line_ys:
        if y - prev > 4:
            bands.append(y)
        prev = y
    if len(bands) < 4:
        return None

    # 匹配两行成对的 4 线组 (l0, l1, l2, l3)：行高 28~54*sy、两行缝 5~24*sy
    stat_quad: Optional[tuple[int, int, int, int]] = None
    for idx in range(len(bands) - 3):
        l0, l1, l2, l3 = bands[idx], bands[idx + 1], bands[idx + 2], bands[idx + 3]
        h1, gap, h2 = l1 - l0, l2 - l1, l3 - l2
        if (
            int(round(28.0 * sy)) <= h1 <= int(round(56.0 * sy))
            and int(round(28.0 * sy)) <= h2 <= int(round(56.0 * sy))
            and int(round(4.0 * sy)) <= gap <= int(round(26.0 * sy))
            and abs(h1 - h2) <= max(5, int(round(8.0 * sy)))
        ):
            stat_quad = (l0, l1, l2, l3)
            break
    if stat_quad is None:
        return None
    l0, l1, l2, l3 = stat_quad

    # 3. 右下评分（纯 Pillow 数字框优先 + OCR 兜底）
    sc_num_crop = norm.crop((
        max(0, int(round(cx + 125.0 * sx))),
        max(0, int(round(898.0 * sy))),
        min(w, int(round(cx + 215.0 * sx))),
        min(h, int(round(948.0 * sy))),
    ))
    sc_full_crop = norm.crop((
        max(0, int(round(cx + 15.0 * sx))),
        max(0, int(round(890.0 * sy))),
        min(w, int(round(cx + 225.0 * sx))),
        min(h, int(round(950.0 * sy))),
    ))
    score = _extract_score_from_crop(sc_num_crop, sc_full_crop, ocr_engine=ocr_engine)
    if score is None:
        return None

    # 4. 顶部左侧半身立绘 + 右上白字角色名双重校验
    pt_x0 = max(0, int(round(cx - 210.0 * sx)))
    pt_x1 = min(w, int(round(cx - 18.0 * sx)))
    pt_y0 = max(0, int(round(312.0 * sy)))
    pt_y1 = min(h, int(round(508.0 * sy)))
    pt_mid = pt_y0 + int(round((pt_y1 - pt_y0) * 0.72))
    av_match = avatar_matcher.match_color_hist(
        norm.crop((pt_x0, pt_y0, pt_x1, pt_mid)),
        norm.crop((pt_x0, pt_mid, pt_x1, pt_y1)),
        min_score=REAL_HIST_MATCH_MIN_SCORE,
        min_gap=REAL_HIST_MATCH_MIN_GAP,
        mask_tl_badge=False,
    )
    name_match = None
    if ocr_engine is not None:
        name_crop = norm.crop((
            max(0, int(round(cx + 35.0 * sx))),
            max(0, int(round(325.0 * sy))),
            min(w, int(round(cx + 225.0 * sx))),
            min(h, int(round(420.0 * sy))),
        ))
        name_match = _recognize_trans_popup_actor_name(name_crop, ocr_engine, avatar_matcher.chars_by_id)
    av_match = _resolve_popup_actor_match(av_match, name_match)
    if not av_match:
        return None

    # 5. 卡片外框品阶 + 实机分值下界护栏
    card_x0 = max(0, int(round(cx - 245.0 * sx)))
    card_x1 = min(w, int(round(cx + 245.0 * sx)))
    card_y0 = max(0, int(round(300.0 * sy)))
    card_y1 = min(h, int(round(960.0 * sy)))
    border_rank = classify_note_border_rank(norm.crop((card_x0, card_y0, card_x1, card_y1)))
    if border_rank >= 6 and int(score) < 200:
        return None
    rank = resolve_real_note_rank(int(score), int(border_rank))

    # 6. 基础属性两行白框 + 其他效果区（OCR + 行右侧纯 Pillow 黄星计数）
    bx0 = max(0, int(round(cx - 208.0 * sx)))
    bx1 = min(w, int(round(cx + 208.0 * sx)))
    stat_bonuses: dict[str, int] = {}
    cap_bonuses: dict[str, int] = {}
    parsed_entries: dict = {
        "harmony_targets": {},
        "harmony_star": 0,
        "harmony_bonus": 0,
        "special_entries": [],
        "skill_entries": [],
        "stat_bonuses": {},
        "cap_bonuses": {},
    }
    position_sticker = ""
    ocr_lines: list[str] = []

    if read_stats and ocr_engine is not None:
        r1 = norm.crop((bx0, l0 + 2, bx1, max(l0 + 10, l1 - 2)))
        r2 = norm.crop((bx0, l2 + 2, bx1, max(l2 + 10, l3 - 2)))
        stat_bonuses, cap_bonuses = _read_two_stat_rows_ocr(r1, r2, ocr_engine)

        # 检测「其他效果」区域内的逐行词条白盒（高度约 42~54*sy）
        eff_y0 = min(h - 10, l3 + int(round(34.0 * sy)))
        eff_y1 = min(h, int(round(892.0 * sy)))
        eff_line_ys: list[int] = []
        for y in range(eff_y0, eff_y1):
            dark = 0
            for x in xs:
                r, g, b = px[x, y]
                if (0.299 * r + 0.587 * g + 0.114 * b) < 125.0:
                    dark += 1
            if dark >= min_hits:
                eff_line_ys.append(y)
        eff_bands: list[int] = []
        prev_e = -999
        for y in eff_line_ys:
            if y - prev_e > 4:
                eff_bands.append(y)
            prev_e = y

        # 用分隔线切出逐行词条，并把纯 Pillow 黄星数拼回每行 OCR 文本供 parse_detail_entry_lines 解析
        eff_rows: list[tuple[int, int]] = []
        for bi in range(len(eff_bands) - 1):
            ry0, ry1 = eff_bands[bi], eff_bands[bi + 1]
            if int(round(32.0 * sy)) <= (ry1 - ry0) <= int(round(62.0 * sy)):
                eff_rows.append((ry0, ry1))
        if eff_bands and (eff_y1 - eff_bands[-1]) >= int(round(28.0 * sy)):
            est_h = (eff_rows[-1][1] - eff_rows[-1][0]) if eff_rows else int(round(48.0 * sy))
            eff_rows.append((eff_bands[-1], min(eff_y1, eff_bands[-1] + est_h)))

        if eff_rows:
            star_x0 = max(bx0 + 40, int(round(bx1 - 122.0 * sx)))
            star_x1 = min(w, bx1 - 4)
            row_stars = [
                _count_gold_stars_in_strip(norm, star_x0, star_x1, ry0 + 4, ry1 - 4, sx, sy)
                for ry0, ry1 in eff_rows
            ]
            # 整块一次 OCR 避免紧裁单行黑线打碎汉字，再按行序拼上纯 Pillow 精数的亮黄星
            eff_res = ocr_engine.recognize_text(norm.crop((bx0, eff_y0, bx1, eff_y1)))
            raw_lines = [
                re.sub(r"\s+", "", str(ln)).strip()
                for ln in (eff_res.get("lines") or [])
                if str(ln).strip()
            ]
            if not raw_lines and eff_res.get("text"):
                raw_lines = [
                    re.sub(r"\s+", "", ln).strip()
                    for ln in re.split(r"[\n;；]+", str(eff_res["text"]))
                    if ln.strip()
                ]
            for idx_ln, row_txt in enumerate(raw_lines):
                stars = row_stars[idx_ln] if idx_ln < len(row_stars) else 0
                line_with_stars = f"{row_txt} {'★' * stars}" if stars > 0 else row_txt
                ocr_lines.append(line_with_stars)
                if not position_sticker and "适性" in row_txt:
                    pos_norm = normalize_position_zone_sticker(row_txt)
                    if pos_norm:
                        position_sticker = f"{pos_norm}{'★' * stars}" if stars > 0 else pos_norm
        else:
            eff_res = ocr_engine.recognize_text(norm.crop((bx0, eff_y0, bx1, eff_y1)))
            ocr_lines = list(eff_res.get("lines") or [])
            if not ocr_lines and eff_res.get("text"):
                ocr_lines = [ln for ln in re.split(r"[\n;；]+", str(eff_res["text"])) if ln.strip()]

        if ocr_lines:
            parsed_entries = parse_detail_entry_lines(
                ocr_lines,
                avatar_matcher.chars_by_id,
                entry_catalog=entry_catalog,
            )
            for sp in parsed_entries.get("special_entries") or []:
                if not isinstance(sp, dict):
                    continue
                if sp.get("name") == "经理的超能力":
                    sp["entry_id"] = _SUPERPOWER_RANK_TO_EID.get(int(rank or 0), 314)
                elif sp.get("name") == SNOW_EXP_NAME:
                    if not int(sp.get("entry_id") or 0):
                        sp["entry_id"] = _SNOW_EXP_RANK_TO_EID.get(int(rank or 0), 0)
                    if not int(sp.get("type") or 0):
                        sp["type"] = SNOW_EXP_ENTRY_TYPE

    merged_sb = dict(parsed_entries.get("stat_bonuses") or {})
    merged_sb.update(stat_bonuses)
    merged_cb = dict(parsed_entries.get("cap_bonuses") or {})
    merged_cb.update(cap_bonuses)

    card_obj = {
        "actor_id": int(av_match["actor_id"]),
        "actor_name": str(av_match["actor_name"]),
        "score": int(score),
        "rank": int(rank),
        "border_rank": int(border_rank),
        "confidence": float(av_match["confidence"]),
        "precision_layer": "visual_detail",
        "source": "visual_detail",
        "detail_level": "detail",
        "ocr_lines": ocr_lines,
        "harmony_targets": dict(parsed_entries.get("harmony_targets") or {}),
        "harmony_entries": {k: list(v) for k, v in (parsed_entries.get("harmony_entries") or {}).items()},
        "harmony_star": int(parsed_entries.get("harmony_star") or 0),
        "harmony_bonus": int(parsed_entries.get("harmony_bonus") or 0),
        "special_entries": list(parsed_entries.get("special_entries") or []),
        "skill_entries": list(parsed_entries.get("skill_entries") or []),
        "stat_bonuses": merged_sb,
        "cap_bonuses": merged_cb,
    }
    if position_sticker:
        card_obj["position_sticker"] = position_sticker
    return {
        "valid": True,
        "view_type": "train_note_trans_result_view",
        "bucket": "own",
        "detail_note": card_obj,
        "cards": [card_obj],
        "layout_mode": "trans_result_single_popup",
    }


def scan_note_trans_result_frame(
    img,
    *,
    avatar_matcher: Optional[CharacterAvatarMatcher] = None,
    ocr_engine: Optional[LocalOcrEngine] = None,
    entry_catalog: Optional[dict[str, dict]] = None,
    read_stats: bool = True,
) -> dict:
    """
    入口 6：`train_note_trans_result_view`（笔记页记录/分解/合成结果弹窗）。
    优先识别实机单卡居中大弹窗（直接提取属性 + 适性 + 契合词条），未命中时回退 3 线多卡扫描以兼容批量产出。
    """
    if Image is None or img is None:
        return {"valid": False, "view_type": "train_note_trans_result_view", "cards": []}
    norm = normalize_game_frame(img)
    am = avatar_matcher or get_default_avatar_matcher()
    am.ensure_loaded()
    ocr = ocr_engine or get_default_ocr_engine()

    single = _scan_real_note_trans_single_popup(
        norm,
        avatar_matcher=am,
        ocr_engine=ocr,
        entry_catalog=entry_catalog,
        read_stats=read_stats,
    )
    if single is not None:
        return single

    # 批量记录/批量合成多卡弹窗兜底：在中部区域扫描 3 线等距小卡
    w, h = norm.size
    _, sy, _ = note_ui_scale(w, h)
    boxes = detect_three_line_stat_boxes(
        norm,
        int(round(w * 0.06)),
        int(round(w * 0.94)),
        int(round(h * 0.24)),
        int(round(h * 0.86)),
        min_box_w=155.0 * sy,
        max_box_w=285.0 * sy,
        min_row_h=24.0 * sy,
        max_row_h=54.0 * sy,
    )
    cards: list[dict] = []
    for box in boxes:
        c = _parse_three_line_card(norm, box, avatar_matcher=am, ocr_engine=ocr, read_stats=read_stats)
        if c is not None:
            cards.append(c)
    if cards:
        return {
            "valid": True,
            "view_type": "train_note_trans_result_view",
            "bucket": "own",
            "cards": cards,
            "layout_mode": "trans_result_multi_three_line",
        }
    return {"valid": False, "view_type": "train_note_trans_result_view", "cards": []}


def scan_note_frame(
    img,
    *,
    view_type: str = "auto",
    avatar_matcher: Optional[CharacterAvatarMatcher] = None,
    ocr_engine: Optional[LocalOcrEngine] = None,
    known_friends: Optional[Iterable[str]] = None,
    tab_override: Optional[str] = None,
    sort_desc: bool = True,
    filter_off: bool = True,
    min_keep_rank: int = MIN_KEEP_RANK,
    defer_ocr: bool = False,
) -> dict:
    """
    统一单帧扫描快捷入口（供作战室 Ctrl+V 贴图、CLI 工具与测试复用）。
    view_type 支持：
    - "auto"（自动探测界面类型）
    - "train_note_main_view_v2"
    - "formation_train_note_select_view"
    - "train_note_detail_view"
    - "friend_main_view_v2"
    - "train_note_trans_result_view"
    - "edu_end_note_breakdown_result" / "education_end_reward_view" / "education_auto_end_reward_view"
    """
    if Image is None or img is None:
        return {"valid": False, "view_type": view_type, "cards": []}
    norm = normalize_game_frame(img)
    am = avatar_matcher or get_default_avatar_matcher()
    ocr = ocr_engine or get_default_ocr_engine()

    def _scan_one_img(target_img):
        vt = str(view_type or "auto").strip()
        if vt == "formation_train_note_select_view":
            return scan_formation_select_frame(
                target_img,
                avatar_matcher=am,
                ocr_engine=ocr,
                known_friends=known_friends,
                tab_override=tab_override,
                sort_desc=sort_desc,
                filter_off=filter_off,
                min_keep_rank=min_keep_rank,
                defer_ocr=defer_ocr,
            )
        if vt == "train_note_main_view_v2":
            return scan_note_bag_frame(
                target_img,
                avatar_matcher=am,
                ocr_engine=ocr,
                sort_desc=sort_desc,
                filter_off=filter_off,
                min_keep_rank=min_keep_rank,
                defer_ocr=defer_ocr,
            )
        if vt == "train_note_detail_view":
            return scan_note_detail_frame(target_img, avatar_matcher=am, ocr_engine=ocr)
        if vt == "friend_main_view_v2":
            return scan_friend_list_frame(target_img, avatar_matcher=am, ocr_engine=ocr, known_friends=known_friends)
        if vt == "train_note_trans_result_view":
            return scan_note_trans_result_frame(target_img, avatar_matcher=am, ocr_engine=ocr, read_stats=not defer_ocr)
        if vt in ("edu_end_note_breakdown_result", "education_end_reward_view", "education_auto_end_reward_view"):
            return scan_edu_end_note_breakdown_frame(target_img, avatar_matcher=am, ocr_engine=ocr, read_stats=not defer_ocr)

        # auto 探测顺序：选笔记三栏（亮蓝胶囊极高特异性）-> 笔记详情弹窗 -> 笔记背包 -> 好友列表
        detected_tab = tab_override if tab_override in ("own", "friend", "guild") else detect_formation_tab(target_img)
        if detected_tab is not None:
            res_form = scan_formation_select_frame(
                target_img,
                avatar_matcher=am,
                ocr_engine=ocr,
                known_friends=known_friends,
                tab_override=detected_tab,
                sort_desc=sort_desc,
                filter_off=filter_off,
                min_keep_rank=min_keep_rank,
                defer_ocr=defer_ocr,
            )
            if res_form.get("valid"):
                return res_form
            # 若明确处于开局选笔记三栏（例如空的「协会」页显示「还没有笔记哦~」），
            # 绝不向下回退误扫左侧已选槽位为笔记背包！
            if tab_override in ("own", "friend", "guild") or detect_formation_tab(target_img) is not None:
                return res_form

        res_det = scan_note_detail_frame(target_img, avatar_matcher=am, ocr_engine=ocr)
        if res_det.get("valid"):
            return res_det

        res_bag = scan_note_bag_frame(
            target_img,
            avatar_matcher=am,
            ocr_engine=ocr,
            sort_desc=sort_desc,
            filter_off=filter_off,
            min_keep_rank=min_keep_rank,
            defer_ocr=defer_ocr,
        )
        if res_bag.get("valid"):
            return res_bag

        res_fr = scan_friend_list_frame(target_img, avatar_matcher=am, ocr_engine=ocr, known_friends=known_friends)
        if res_fr.get("valid"):
            return res_fr

        return {"valid": False, "view_type": "unknown", "cards": []}

    res_main = _scan_one_img(norm)
    if res_main.get("valid"):
        return res_main
    # 若已明确命中选笔记三栏但为空页（如空协会页），不走宽屏回退
    if res_main.get("view_type") == "formation_train_note_select_view":
        return res_main

    # 兼容无黑边宽屏自适应下的老合成 16:9 视口：仅在右锚定出现选笔记胶囊时重试，避免非笔记页把百万像素扫描白跑 3 遍
    w, h = norm.size
    w16 = int(round(h * 16.0 / 9.0))
    if w > int(w16 * 1.015) and w16 >= 320:
        right_sub = norm.crop((w - w16, 0, w, h))
        if tab_override in ("own", "friend", "guild") or detect_formation_tab(right_sub) is not None:
            alt = _scan_one_img(right_sub)
            if alt.get("valid"):
                return alt

    return res_main

