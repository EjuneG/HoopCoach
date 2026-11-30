#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
note_visual_scanner.py — P1-B 纯 Pillow 笔记全三池无感跟拍识别引擎

安全与依赖红线：
- 100% 纯只读画面分析（零内存读取、零 Hook DLL、零模拟键鼠输入）；
- 零新第三方 pip 依赖（仅 Python 标准库 + Pillow），完全兼容 Windows rt1 冻结壳；
- 归一化 16:9 画面适配全分辨率 / 带鱼屏 / Windows 标题栏。

覆盖 4 大入口：
1. `train_note_main_view_v2`：6 列笔记背包网格（降序 + 筛选 OFF 滑过 <320 分截断线触发完整核销）；
2. `formation_train_note_select_view`：开局选笔记右上「我的 / 好友 / 协会」三栏（0ms 亮蓝胶囊锁 Tab，严屏蔽左侧已选槽位）；
3. `train_note_detail_view`：笔记详情弹窗（提取背面「XX契合 ★」、属性/上限与技能词条，结合 local_ocr + 静态词典纠偏）；
4. `friend_main_view_v2`：好友列表（严格避开好友圆形个人头像，增量刷新 `friend` 桶）。

4 道防误杀铁律：
① 重叠连续性锁（Overlap Continuity Guard）：相邻有效帧无重叠卡片即判滚屏断层，置 continuity_broken=True 绝不核销；
② 主练角色豁免锁：开局选笔记完整核销时，铁律豁免 `cur_main_actor_id` 的自备笔记不被删除；
③ `friend` / `guild` 双桶独立核销：每条借用笔记维护 `borrow_sources`，独立追踪 `[我的 / 好友 / 协会]` 三颗灯互不误伤；
④ 当日已借灰卡宽限锁：灰卡照常计入在库可见；同好友换卡立即更新；缺失好友连续 2 次跨日完整核销未见才软归档。
"""

from __future__ import annotations

import argparse
import glob
import json
import math
import os
import queue
import re
import sys
import threading
import time
from typing import Iterable, Optional

try:
    from PIL import Image
except Exception:  # pragma: no cover
    Image = None  # type: ignore

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

from equip_visual_scanner import _DIGIT_BITMAPS_12X16, _match_digit_12x16
from local_ocr import (
    LocalOcrEngine,
    clean_ocr_text,
    compute_nickname_strip_fingerprint,
    get_default_ocr_engine,
    is_nickname_fingerprint,
    match_known_nickname,
    nickname_fingerprint_distance,
    normalized_edit_similarity,
)
from platform_compat import BASE_DIR
from screen_capture import _img_pixels, capture_game_frame, normalize_game_frame

HEADS_DIR = os.path.join(BASE_DIR, "data", "hoopgirls", "heads")
CARD_AVATARS_DIR = os.path.join(BASE_DIR, "data", "hoopgirls", "card_avatars")
CHAR_DB_FILE = os.path.join(BASE_DIR, "data", "hoopgirls", "characters.json")
INHERIT_RULES_FILE = os.path.join(BASE_DIR, "data", "hoopgirls", "inheritance_rules.json")

# ── 核销与匹配阈值常量 ──
MIN_KEEP_RANK = 6  # 默认只记录 7阶彩 + 6阶红；露出 5阶金框即触发截止边界
LOW_SCORE_CUTOFF = 320
AVATAR_MATCH_MIN_SCORE = 0.50
AVATAR_MATCH_MIN_GAP = 0.032
REAL_HIST_MATCH_MIN_SCORE = 0.54
REAL_HIST_MATCH_MIN_GAP = 0.008


def _note_ui_scale(w: int, h: int) -> tuple[float, float, float]:
    """
    计算笔记相关界面的 Unity Match-Height 缩放与宽屏水平偏移：
    - 标准 16:9（w ≈ h*16/9）下：sx == sy == h/1080，extra == 0；
    - 无黑边宽屏（w > h*16/9，如 2560×1372 / 3440×1440）下：
      sx == sy == h/1080，extra == w - h*16/9：
      - 右锚定面板（选笔记右侧三栏）：x = x1920 * sx + extra
      - 居中锚定面板（笔记详情弹窗）：x = w / 2 + dx1080 * sx
    """
    sy = h / 1080.0
    w_ref = h * (16.0 / 9.0)
    if w > w_ref * 1.015:
        return sy, sy, float(w - w_ref)
    return w / 1920.0, sy, 0.0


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
_POS_LETTER_BITMAPS_8X10: dict[str, list[str]] = {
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
    for ch, rows in _POS_LETTER_BITMAPS_8X10.items():
        bits = [1.0 if c == "#" else 0.0 for row in rows for c in row]
        mean = sum(bits) / len(bits)
        z = [b - mean for b in bits]
        norm = math.sqrt(sum(v * v for v in z)) or 1.0
        out[ch] = [v / norm for v in z]
    return out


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
    pxs = _img_pixels(small)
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


def _extract_hsv_color_hist(
    img,
    *,
    use_alpha: bool = False,
    skip_card_bg: bool = False,
    mask_tl_badge: bool = False,
) -> list[float]:
    """
    提取 200-bin HSV/Gray 颜色分布直方图（12 Hue × 4 Sat × 4 Val + 8 Gray），
    用于免疫实机正脸半身立绘与官方 portrait_head 侧脸大头照之间的姿势/视角差异。
    """
    bins = [0.0] * 200
    if Image is None or img is None:
        return bins
    resample = getattr(getattr(Image, "Resampling", Image), "BILINEAR", 2)
    src = img.convert("RGBA") if use_alpha else img.convert("RGB")
    small = src.resize((40, 40), resample)
    pxs = _img_pixels(small)
    for idx, p in enumerate(pxs):
        if mask_tl_badge:
            x, y = idx % 40, idx // 40
            if x < 10 and y < 10:
                continue
        if use_alpha:
            r, g, b, a = p
            if a < 180:
                continue
        else:
            r, g, b = p[:3]
        h_deg, s, v = _rgb_to_hsv_simple(r, g, b)
        if skip_card_bg:
            # 过滤纯白纸底（保留奶白/浅金发色）与彩框黄绿青/红卡高饱和及浅橙放射背景
            if v > 0.96 and s < 0.06:
                continue
            if v > 0.85 and s > 0.35 and (42.0 <= h_deg <= 215.0):
                continue
            if v > 0.80 and s > 0.48 and (h_deg <= 38.0 or h_deg >= 345.0):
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
        # actor_id -> list of (head_top_hist, jersey_bot_hist) from portrait_head_*.png & card_avatars/*.png
        self.color_hist_templates: dict[int, list[tuple[list[float], list[float]]]] = {}
        self._loaded = False

    def _add_template(self, actor_id: int, source_tag: str, pil_rgba, *, use_alpha_mask: bool) -> None:
        resample = getattr(getattr(Image, "Resampling", Image), "BILINEAR", 2)
        t = pil_rgba.convert("RGBA").resize((self.size, self.size), resample)
        pxs = _img_pixels(t)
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
                            h_top = _extract_hsv_color_hist(
                                rgba.crop((0, 0, hw, int(hh * 0.72))),
                                use_alpha=True,
                            )
                            h_bot = _extract_hsv_color_hist(
                                rgba.crop((0, int(hh * 0.72), hw, hh)),
                                use_alpha=True,
                            )
                            self.color_hist_templates.setdefault(aid, []).append((h_top, h_bot))
                except Exception:
                    continue

        # 2. 兼容加载 card_avatars/<id>_*.png（实机站姿半身像补充模板：同步纳入像素模板与颜色直方图多模板）
        if os.path.isdir(self.card_avatars_dir):
            for p in sorted(glob.glob(os.path.join(self.card_avatars_dir, "*.png"))):
                m = re.match(r"(\d+)(?:_(.+))?\.png$", os.path.basename(p))
                if not m:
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
                        if w >= 24 and h >= 24:
                            ch_top = _extract_hsv_color_hist(
                                rgb_im.crop((0, 0, w, int(h * 0.68))),
                                use_alpha=False,
                                skip_card_bg=True,
                                mask_tl_badge=False,
                            )
                            ch_bot = _extract_hsv_color_hist(
                                rgb_im.crop((0, int(h * 0.68), w, h)),
                                use_alpha=False,
                                skip_card_bg=True,
                                mask_tl_badge=False,
                            )
                            self.color_hist_templates.setdefault(aid, []).append((ch_top, ch_bot))
                except Exception:
                    continue

    def match_color_hist(
        self,
        top_crop,
        bot_crop=None,
        *,
        min_score: float = REAL_HIST_MATCH_MIN_SCORE,
        min_gap: float = REAL_HIST_MATCH_MIN_GAP,
        mask_tl_badge: bool = True,
    ) -> Optional[dict]:
        """
        使用「头部发色 + 球衣领口色」分区 HSV 直方图匹配实机正脸半身立绘（全服全员通用，支持多模板聚合最高分）。
        隔离未实装角色内鬼：released=False 的角色绝不压低已实装角色 gap，也不得以微弱优势抢认；
        仅当未实装角色以极高绝对分 (>=0.85) 且大幅领先已实装第一名 (>=0.08) 压倒性胜出时才放行，向前兼容未来新实装角色。
        """
        self.ensure_loaded()
        if Image is None or top_crop is None or not self.color_hist_templates:
            return None
        c_top = _extract_hsv_color_hist(top_crop, use_alpha=False, skip_card_bg=True, mask_tl_badge=mask_tl_badge)
        c_bot = (
            _extract_hsv_color_hist(bot_crop, use_alpha=False, skip_card_bg=True, mask_tl_badge=False)
            if bot_crop is not None
            else None
        )
        best_rel_sc, best_rel_aid = -1.0, 0
        second_rel_sc = -1.0
        best_unrel_sc, best_unrel_aid = -1.0, 0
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
                if actor_best > best_rel_sc:
                    second_rel_sc = best_rel_sc
                    best_rel_sc, best_rel_aid = actor_best, aid
                elif actor_best > second_rel_sc:
                    second_rel_sc = actor_best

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

    def match_real_card(
        self,
        card_img,
        *,
        is_gray: Optional[bool] = None,
        min_score: float = REAL_HIST_MATCH_MIN_SCORE,
        min_gap: float = REAL_HIST_MATCH_MIN_GAP,
    ) -> Optional[dict]:
        """匹配实机紧凑笔记卡（左上正脸半身立绘，自动避开左上紫熊角标与灰卡降级）。"""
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
                pxs = _img_pixels(rgb_top.resize((20, 20)))
                has_tint = any((max(r, g, b) - min(r, g, b)) >= 14 for (r, g, b) in pxs)
                if has_tint:
                    def _boost_sat(im_c):
                        out_im = im_c.convert("RGB")
                        o_px = []
                        for r, g, b in _img_pixels(out_im):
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
                    )
                    if boosted:
                        boosted["matched_in_gray"] = True
                        return boosted
            except Exception:
                pass
            av_crop = card_img.crop((int(bw * 0.06), int(bh * 0.06), int(bw * 0.44), int(bh * 0.46)))
            return self.match(av_crop, is_gray=True, min_score=0.42, min_gap=0.015)
        return self.match_color_hist(
            top_crop,
            bot_crop,
            min_score=min_score,
            min_gap=min_gap,
            mask_tl_badge=True,
        )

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
        cpx = _img_pixels(c)
        if not cpx:
            return None

        use_luma = detect_card_borrowed_gray(crop_img) if is_gray is None else bool(is_gray)

        # 按 actor_id 聚合最高分，避免同一角色 head 与 card_avatar 模板互相压低 gap
        best_score, best_aid, best_src = -1.0, 0, ""
        second_score = -1.0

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
            if actor_best > best_score:
                second_score = best_score
                best_score, best_aid, best_src = actor_best, aid, actor_src
            elif actor_best > second_score:
                second_score = actor_best

        gap = best_score - max(second_score, 0.0)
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


# 实机笔记字体变体字模（无衬线 '1' 与斜杠 '7'，与装备库字模互补，零启发式高鲁棒）
_REAL_DIGIT_VARIANTS_12X16: list[tuple[str, list[str]]] = [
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


def _build_real_digit_variant_vecs() -> list[tuple[str, list[float]]]:
    out: list[tuple[str, list[float]]] = []
    for ch, rows in _REAL_DIGIT_VARIANTS_12X16:
        bits = [1.0 if c == "#" else 0.0 for row in rows for c in row]
        mean = sum(bits) / len(bits)
        z = [b - mean for b in bits]
        norm = math.sqrt(sum(v * v for v in z)) or 1.0
        out.append((ch, [v / norm for v in z]))
    return out


_REAL_DIGIT_VARIANT_VECS = _build_real_digit_variant_vecs()


def _match_note_digit_12x16(vals: list[float]) -> tuple[str, float, float]:
    """同时比对标准 12×16 点阵字模与实机无衬线 '1'/'7' 变体字模，返回最佳 (digit, score, gap)。"""
    d, sc, gap = _match_digit_12x16(vals)
    mean = sum(vals) / len(vals)
    z = [v - mean for v in vals]
    norm = math.sqrt(sum(v * v for v in z)) or 1.0
    for ch, vec in _REAL_DIGIT_VARIANT_VECS:
        sc_v = sum((zv / norm) * tv for zv, tv in zip(z, vec))
        if sc_v > sc:
            gap = sc_v - sc
            d, sc = ch, sc_v
    return d, sc, gap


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
    spans: list[tuple[int, int]] = []
    for x, c in enumerate(col_counts):
        if c >= min_col:
            # 仅桥接 1px 抗锯齿断笔，避免把相邻 3~4px 间距的数字误合并
            if not spans or x - spans[-1][1] > 1:
                spans.append((x, x))
            else:
                spans[-1] = (spans[-1][0], x)

    min_dw = max(2, int(round(min(eff_h, est_glyph_h) * 0.09)))
    min_dh = max(6, int(round(min(eff_h, est_glyph_h) * 0.40)))
    resample = getattr(getattr(Image, "Resampling", Image), "BILINEAR", 2)
    digits: list[str] = []
    scores: list[float] = []
    for s, e in spans:
        dw = e - s + 1
        if dw < min_dw:
            continue
        # 过滤紧贴最左/最右边缘的细边框噪点竖线
        if (s <= 1 or e >= sw - 2) and dw <= max(3, int(round(eff_h * 0.14))):
            continue
        sub_m = mask.crop((s, 0, e + 1, eff_h))
        bb = sub_m.getbbox()
        if not bb:
            continue
        dh = bb[3] - bb[1]
        if dh < min_dh:
            continue
        glyph = sub_m.crop(bb)
        dc = glyph.resize((12, 16), resample)
        gray = [float(v) for v in _img_pixels(dc)]
        d, sc, _gap = _match_note_digit_12x16(gray)
        # 针对游戏字体 '8' 与 '6' 顶部闭合度区分：'8' 右上象限填充 >= 0.55，'6' <= 0.32
        if d in ("6", "8") and sc >= 0.38:
            bits = [1.0 if v > 110 else 0.0 for v in gray]
            tr_fill = sum(bits[r * 12 + c] for r in range(2, 7) for c in range(8, 12)) / 20.0
            if d == "6" and tr_fill >= 0.55:
                d = "8"
            elif d == "8" and tr_fill <= 0.32:
                d = "6"
        # 针对游戏字体 '3' 与 '5' 左上竖笔区分：'5' 左上象限填充 >= 0.50，'3' <= 0.18
        if d in ("3", "5") and sc >= 0.38:
            bits = [1.0 if v > 110 else 0.0 for v in gray]
            tl_fill = sum(bits[r * 12 + c] for r in range(2, 7) for c in range(0, 4)) / 20.0
            tr_fill = sum(bits[r * 12 + c] for r in range(2, 7) for c in range(8, 12)) / 20.0
            if d == "3" and tl_fill >= 0.50 and tr_fill <= 0.25:
                d = "5"
            elif d == "5" and tl_fill <= 0.18 and tr_fill >= 0.45:
                d = "3"
        if sc >= 0.40 and d.isdigit():
            digits.append(d)
            scores.append(sc)
    if not digits:
        return "", 0.0
    return "".join(digits), sum(scores) / float(len(scores))


def read_score_number(crop_img, *, min_val: int = 50, max_val: int = 1200) -> Optional[int]:
    """
    复用 P1-A 12×16 点阵字模识别训练笔记评分数字（支持浅底深字与深底亮字双极性自适应）。
    """
    if Image is None or crop_img is None:
        return None
    sub = crop_img.convert("RGB")
    best_val: Optional[int] = None
    best_sc = 0.0
    for dark_fg in (True, False):
        text, avg_sc = _read_digits_with_polarity(sub, dark_fg=dark_fg)
        if text and 2 <= len(text) <= 4 and text.isdigit():
            val = int(text)
            if min_val <= val <= max_val and avg_sc > best_sc:
                best_val = val
                best_sc = avg_sc
    return best_val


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
    # 且整体高饱和占比 >= 40%、单一主导色相不超过饱和像素的 58%（防止单色红/金卡叠加底栏青蓝或立绘渗边误判为彩框）
    sat_total = sum(hue_buckets.values())
    active_hues = [k for k, cnt in hue_buckets.items() if (cnt / total) >= 0.09]
    if (
        len(active_hues) >= 3
        and sat_total > 0
        and (sat_total / total) >= 0.40
        and (max(hue_buckets.values()) / float(sat_total)) <= 0.58
    ):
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
            bits = [1.0 if v > 110 else 0.0 for v in _img_pixels(lc)]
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
        for (r, g, b) in _img_pixels(rgb.resize((16, 10)))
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
        gray_pxs = _img_pixels(rgb.convert("L"))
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
    sx, sy, extra = _note_ui_scale(w, h)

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

def _detect_real_stat_box_rows(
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
            edge_ok = (np.maximum(lu[:-4], lu[4:]) - mid_lu) >= 5632
            hits = mid_c & ((mid_lu < 33792) | ((mid_lu < luma_t_i) & edge_ok))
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
        lt_int = min(255, int(luma_thresh) + 6)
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
                if (max(r, g, b) - min(r, g, b)) < 85:
                    lu = 0.299 * r + 0.587 * g + 0.114 * b
                    if lu < 132.0:
                        hit = True
                    elif lu < luma_thresh:
                        r_u, g_u, b_u = px[x, y - 2]
                        r_d, g_d, b_d = px[x, y + 2]
                        lu_u = 0.299 * r_u + 0.587 * g_u + 0.114 * b_u
                        lu_d = 0.299 * r_d + 0.587 * g_d + 0.114 * b_d
                        if max(lu_u, lu_d) - lu >= 22.0:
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
    px = img.load()
    min_w = max(30, int(round(expected_w * 0.78)))
    max_w = max(min_w + 10, int(round(expected_w * 1.24)))
    bridge_gap = max(3, int(round(expected_w * 0.035)))

    hits: list[int] = []
    for x in range(x0, x1):
        hit_top = False
        for dy in (-1, 0, 1):
            yy = y1 + dy
            if 0 <= yy < h:
                r, g, b = px[x, yy]
                if (0.299 * r + 0.587 * g + 0.114 * b) < luma_thresh and (max(r, g, b) - min(r, g, b)) < 85:
                    hit_top = True
                    break
        if not hit_top:
            continue
        hit_bot = False
        for dy in (-1, 0, 1):
            yy = y4 + dy
            if 0 <= yy < h:
                r, g, b = px[x, yy]
                if (0.299 * r + 0.587 * g + 0.114 * b) < luma_thresh and (max(r, g, b) - min(r, g, b)) < 85:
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


def _has_real_friend_badge(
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
    pxs = _img_pixels(crop)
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
    pxs = _img_pixels(g)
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


def read_real_card_pos_sticker(
    sticker_crop,
    *,
    ocr_engine: Optional[LocalOcrEngine] = None,
) -> tuple[str, int]:
    """
    识别实机笔记卡正面右中「位置适性」白底药丸贴纸（如『小前 ★』『大前 ★★』）：
    1. 0.05ms 白底占比门禁（>=36%）+ 右半边亮黄五角星检测：无贴纸的卡片秒跳过零 OCR 开销；
    2. 按黄星跨度宽度估算星级（1~3 ★）；
    3. 仅对左侧文字区跑 ~7.5ms 单行 OCR 匹配 5 位置封闭词表，返回 (pos_code, stars)。
    """
    if Image is None or sticker_crop is None:
        return "", 0
    rgb = sticker_crop.convert("RGB")
    w, h = rgb.size
    if w < 24 or h < 10:
        return "", 0
    pxs = _img_pixels(rgb)
    if not pxs:
        return "", 0

    white_cnt = 0
    yellow_cols = [0] * w
    for idx, (r, g, b) in enumerate(pxs):
        hh, s, v = _rgb_to_hsv_simple(r, g, b)
        if v >= 0.84 and s <= 0.14:
            white_cnt += 1
        elif 24.0 <= hh <= 58.0 and s >= 0.45 and v >= 0.72:
            yellow_cols[idx % w] += 1

    if (white_cnt / float(len(pxs))) < 0.36:
        return "", 0

    min_ch = max(2, int(round(h * 0.16)))
    star_xs = [x for x in range(int(w * 0.36), w) if yellow_cols[x] >= min_ch]
    if len(star_xs) < max(3, int(round(h * 0.22))):
        return "", 0
    star_x0, star_x1 = star_xs[0], star_xs[-1]
    star_span = star_x1 - star_x0 + 1
    stars = max(1, min(3, int(round(star_span / max(6.0, float(h) * 0.62)))))

    ocr = ocr_engine
    if ocr is None:
        return "", 0
    tx1 = max(int(w * 0.42), min(w, star_x0 - 2))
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


def read_real_card_front_stats(
    row1_crop,
    row2_crop,
    *,
    sticker_crop=None,
    ocr_engine: Optional[LocalOcrEngine] = None,
) -> dict:
    """
    精读实机笔记卡正面两行白框（主属性 + 属性上限）与可选位置适性贴纸。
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
                special_entries.append({"name": ename, "star": int(pos_stars), "type": 3})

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
) -> Optional[dict]:
    """
    使用实机卡片自带的 `stat_box` 宽度 bw 与高度 (y4-y1) 统一反算外卡、头像与底栏评分区：
    一套几何通杀 6 列笔记库、开局选笔记「我的」3 列、以及「好友/协会」2 列大卡左半边！
    支持 clip_y_min / clip_y_max 视口裁剪线保护，严格拦截滑出列表顶/底边界的残卡（彻底消灭顶部伪 br=3 残影与底部截断残分）；
    并可提取正面两行白框（主属性 + 属性上限）及位置适性贴纸（快轨 defer_ocr=True 零阻塞移交后台异步精读）。
    """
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
        return None

    card_img = img.crop((lx, ty, rx, by))
    is_gray = detect_card_borrowed_gray(card_img)

    # 1. 底部评分区（青蓝渐变底或纯白底，右下角灰蓝数字；右边界严守在卡片内侧绝不踩彩色外框）
    sy0 = max(0, int(round(y4 + hbox * 0.04)))
    sy1 = min(h, int(round(y4 + hbox * 0.54)))
    sx0 = max(0, int(round(bx0 + bw * 0.44)))
    sx1 = min(w, int(round(bx0 + bw * 1.005)))
    if sx1 - sx0 < 12 or sy1 - sy0 < 10:
        return None
    score = read_score_number(img.crop((sx0, sy0, sx1, sy1)))
    if score is None:
        return None

    # 2. 角色立绘识别（全服 48 角色分区 HSV 颜色直方图 + 灰卡 NCC 降级）
    av_match = avatar_matcher.match_real_card(card_img, is_gray=is_gray)
    if not av_match:
        return None

    # 3. 实机边框品阶优先判定（先品阶、后评分）
    border_rank = classify_note_border_rank(card_img)
    # 6阶红/7阶彩卡实机评分不可能 < 200；若出现（如滚屏残影导致 OCR 漏读首位，455->55），直接丢弃该异常读数，待邻帧稳定补齐
    if border_rank >= 6 and int(score) < 200:
        return None
    rank = resolve_real_note_rank(score, border_rank)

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
    st_x1 = min(w, int(round(bx1 - bw * 0.01)))
    st_y0 = max(min_y, int(round(y1 - bw * 0.34)))
    st_y1 = min(h, int(round(y1 - bw * 0.18)))
    sticker_crop = (
        img.crop((st_x0, st_y0, st_x1, st_y1))
        if (st_x1 - st_x0 >= 24 and st_y1 - st_y0 >= 10)
        else None
    )

    stat_bonuses: dict[str, int] = {}
    cap_bonuses: dict[str, int] = {}
    stat_ids: list[int] = []
    cap_ids: list[int] = []
    position_sticker = ""
    special_entries: list[dict] = []
    stat_crops = (row1_crop, row2_crop, sticker_crop) if (row1_crop is not None or row2_crop is not None) else None
    if (not defer_ocr) and ocr_engine is not None and stat_crops is not None:
        st_res = read_real_card_front_stats(
            row1_crop,
            row2_crop,
            sticker_crop=sticker_crop,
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


def scan_note_bag_frame(
    img,
    *,
    avatar_matcher: Optional[CharacterAvatarMatcher] = None,
    ocr_engine: Optional[LocalOcrEngine] = None,
    sort_desc: bool = True,
    filter_off: bool = True,
    low_score_cutoff: int = LOW_SCORE_CUTOFF,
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

    # ── 优先路径：实机 4 线自适应 6 列扫描 ──
    sx, sy, _extra = _note_ui_scale(w, h)
    bag_x0 = int(round(w * 0.21))
    bag_x1 = int(round(w * 0.96))
    bag_rows = _detect_real_stat_box_rows(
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
        clipped_bottom_slots = 0
        row_valid_counts: dict[int, int] = {}
        max_card_by = 0
        last_card_h = 0
        expected_w = REAL_BAG_BOX_W_1080 * sx
        bag_clip_y0 = int(round(112.0 * sy))
        bag_clip_y1 = int(round(990.0 * sy))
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
                est_ty = int(round(y1 - 0.587 * bw))
                est_by = est_ty + int(round(1.186 * bw))
                if est_ty < bag_clip_y0 or est_by > bag_clip_y1:
                    if est_by > bag_clip_y1:
                        clipped_bottom_slots += 1
                    continue
                c = _scan_real_note_card(
                    norm, bx0, bw, y1, y4, am,
                    y2=y2,
                    y3=y3,
                    ocr_engine=ocr,
                    defer_ocr=defer_ocr,
                    clip_y_min=bag_clip_y0,
                    clip_y_max=bag_clip_y1,
                )
                if c:
                    c["row"] = r_idx
                    c["col"] = c_idx
                    c["bucket"] = "own"
                    cards.append(c)
                    row_valid_counts[r_idx] = row_valid_counts.get(r_idx, 0) + 1
                    if est_by > max_card_by:
                        max_card_by = est_by
                        last_card_h = est_by - est_ty
                    sc = int(c["score"])
                    rk = int(c["rank"])
                    min_score = sc if min_score == 0 else min(min_score, sc)
                    # 品质降序（彩 -> 红 -> 金 -> 紫）下，一露出 5 阶金框及以下即到达彩+红截止边界；
                    # 仅当边框未判出红/彩（border_rank == 0）时才用低分兜底，避免单张红卡 OCR 漏位误触发提前停止
                    br = int(c.get("border_rank") or 0)
                    if sort_desc and filter_off and (
                        (1 <= rk <= 5)
                        or (br == 0 and sc < min(280, int(low_score_cutoff)))
                    ):
                        reached_cutoff = True
                else:
                    unmatched_slots += 1
        if cards:
            last_row_cnt = row_valid_counts.get(max(row_valid_counts.keys()), 6) if row_valid_counts else 6
            bottom_gap_empty = bool(max_card_by > 0 and last_card_h > 0 and (bag_clip_y1 - max_card_by) >= int(round(0.48 * last_card_h)))
            frame_at_bottom = bool(
                sort_desc
                and filter_off
                and unmatched_slots == 0
                and clipped_bottom_slots == 0
                and (last_row_cnt < 6 or bottom_gap_empty)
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
                if 1 <= rk <= 5:
                    reached_gold = True

    reached_cutoff = bool(
        sort_desc
        and filter_off
        and (reached_gold or (min_score > 0 and min_score < int(low_score_cutoff)))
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
    sx, sy, extra = _note_ui_scale(w, h)

    # ── 优先路径：实机右锚定 4 线扫描（绝对屏蔽左侧已选槽位！） ──
    right_x0 = max(int(round(w * 0.61)), int(round(FORMATION_RIGHT_MIN_X1920 * sx + extra)))
    right_x1 = min(w, int(round(1905.0 * sx + extra)))
    if right_x1 - right_x0 > int(240 * sx):
        if active_tab == "own":
            own_rows = _detect_real_stat_box_rows(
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
                clipped_bottom_slots = 0
                row_valid_counts: dict[int, int] = {}
                max_card_by = 0
                last_card_h = 0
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
                        est_ty = int(round(y1 - 0.587 * bw))
                        est_by = est_ty + int(round(1.186 * bw))
                        if est_ty < own_clip_y0 or est_by > own_clip_y1:
                            if est_by > own_clip_y1:
                                clipped_bottom_slots += 1
                            continue
                        c = _scan_real_note_card(
                            norm, bx0, bw, y1, y4, am,
                            y2=y2,
                            y3=y3,
                            ocr_engine=ocr,
                            defer_ocr=defer_ocr,
                            clip_y_min=own_clip_y0,
                            clip_y_max=own_clip_y1,
                        )
                        if c:
                            c["row"] = r_idx
                            c["col"] = c_idx
                            c["bucket"] = "own"
                            cards_real.append(c)
                            row_valid_counts[r_idx] = row_valid_counts.get(r_idx, 0) + 1
                            if est_by > max_card_by:
                                max_card_by = est_by
                                last_card_h = est_by - est_ty
                            sc = int(c["score"])
                            rk = int(c["rank"])
                            min_score_real = sc if min_score_real == 0 else min(min_score_real, sc)
                            br = int(c.get("border_rank") or 0)
                            if sort_desc and filter_off and (
                                (1 <= rk <= 5)
                                or (br == 0 and sc < min(280, int(low_score_cutoff)))
                            ):
                                reached_cutoff_real = True
                        else:
                            unmatched_slots += 1
                if cards_real:
                    last_row_cnt = row_valid_counts.get(max(row_valid_counts.keys()), 3) if row_valid_counts else 3
                    bottom_gap_empty = bool(max_card_by > 0 and last_card_h > 0 and (own_clip_y1 - max_card_by) >= int(round(0.48 * last_card_h)))
                    frame_at_bottom = bool(
                        sort_desc
                        and filter_off
                        and unmatched_slots == 0
                        and clipped_bottom_slots == 0
                        and (last_row_cnt < 3 or bottom_gap_empty)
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
                        "clipped_bottom_slots": clipped_bottom_slots,
                    }
        else:
            fr_rows = _detect_real_stat_box_rows(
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
                clipped_slots = 0
                clipped_bottom_slots = 0
                row_valid_counts_fr: dict[int, int] = {}
                max_card_by_fr = 0
                last_card_h_fr = 0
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
                        est_ty = int(round(y1 - 0.587 * bw))
                        est_by = est_ty + int(round(1.186 * bw))
                        if est_ty < fr_clip_y0 or est_by > fr_clip_y1:
                            clipped_slots += 1
                            if est_by > fr_clip_y1:
                                clipped_bottom_slots += 1
                            continue
                        c = _scan_real_note_card(
                            norm, bx0, bw, y1, y4, am,
                            y2=y2,
                            y3=y3,
                            ocr_engine=ocr,
                            defer_ocr=True,
                            clip_y_min=fr_clip_y0,
                            clip_y_max=fr_clip_y1,
                        )
                        if not c:
                            unmatched_slots += 1
                            continue
                        # 好友栏区分持久好友（右上角浅蓝『好友』徽章）与系统混塞临时路人助战（无标签，不入持久好友池）
                        is_stranger = (
                            active_tab == "friend"
                            and not _has_real_friend_badge(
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
                                    sticker_crop=st_crops[2],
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
                        row_valid_counts_fr[r_idx] = row_valid_counts_fr.get(r_idx, 0) + 1
                        if est_by > max_card_by_fr:
                            max_card_by_fr = est_by
                            last_card_h_fr = est_by - est_ty
                        sc = int(c["score"])
                        rk = int(c["rank"])
                        min_score_real = sc if min_score_real == 0 else min(min_score_real, sc)
                        br = int(c.get("border_rank") or 0)
                        if sort_desc and filter_off and (
                            (1 <= rk <= 5)
                            or (br == 0 and sc < min(280, int(low_score_cutoff)))
                        ):
                            reached_cutoff_real = True
                if cards_real:
                    last_row_cnt_fr = row_valid_counts_fr.get(max(row_valid_counts_fr.keys()), 2) if row_valid_counts_fr else 2
                    bottom_gap_empty_fr = bool(max_card_by_fr > 0 and last_card_h_fr > 0 and (fr_clip_y1 - max_card_by_fr) >= int(round(0.48 * last_card_h_fr)))
                    frame_at_bottom_fr = bool(
                        sort_desc
                        and filter_off
                        and unmatched_slots == 0
                        and clipped_bottom_slots == 0
                        and (last_row_cnt_fr < 2 or bottom_gap_empty_fr)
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
                    if 1 <= rk <= 5:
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
                if 1 <= rk <= 5:
                    reached_gold = True
        capacity = len(FORMATION_BORROW_DEFAULT_ROW_RYS)

    reached_cutoff = bool(
        sort_desc
        and filter_off
        and (
            reached_gold
            or (active_tab == "own" and min_score > 0 and min_score < int(low_score_cutoff))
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
                    harmony_targets[str(tid)] = max(harmony_targets.get(str(tid), 0), star)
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

        # 4. 已知词条/适性/白因子纠偏，或开放技能词条
        matched_name = core
        entry_id = 0
        entry_type = 6
        if core in cat:
            meta = cat[core]
            matched_name = meta["name"]
            entry_id = meta["entry_id"]
            entry_type = meta["type"]
        elif known_entry_names:
            m_ent = match_known_nickname(core, known_entry_names, min_similarity=0.62)
            if m_ent.get("matched"):
                meta = cat[m_ent["name"]]
                matched_name = meta["name"]
                entry_id = meta["entry_id"]
                entry_type = meta["type"]

        item = {"entry_id": entry_id, "name": matched_name, "star": star, "type": entry_type}
        if entry_id > 0:
            special_entries.append(item)
        else:
            skill_entries.append({"id": 0, "name": matched_name, "star": star, "type": 6})

    max_h_star = max(harmony_targets.values()) if harmony_targets else 0
    return {
        "harmony_targets": harmony_targets,
        "harmony_star": max_h_star,
        "harmony_bonus": {0: 0, 1: 2, 2: 5, 3: 10}.get(max_h_star, 0),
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
    sx, sy, _extra = _note_ui_scale(w, h)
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

    # 3. 顶部左侧角色半身立绘（头顶发色 + 球衣领口色）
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

    # 若无 OCR（如 Linux）或 OCR 漏掉专属契合行，用纯 Pillow 统计「其他效果」行内的圆头图标与黄星颗数
    if not parsed_entries["harmony_targets"]:
        # 从 bands 中找出「其他效果」区（y > 570*sy）成对白框行 (ry0, ry1)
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
        # 若最后一行底边略低于扫描区，按相同行高补齐
        if eff_bands and (not row_pairs or eff_bands[-1] > row_pairs[-1][1]):
            last_top = eff_bands[-1]
            est_h = (row_pairs[-1][1] - row_pairs[-1][0]) if row_pairs else int(round(60.0 * sy))
            if last_top + est_h < int(round(910.0 * sy)):
                row_pairs.append((last_top, last_top + est_h))

        # 精确找白框左黑边
        ref_y = (row_pairs[0][0] + row_pairs[0][1]) // 2 if row_pairs else int(round(700.0 * sy))
        left_border_x = bx0
        for x in range(max(0, int(round(cx - 280.0 * sx))), int(round(cx - 200.0 * sx))):
            r, g, b = px[x, ref_y]
            if (0.299 * r + 0.587 * g + 0.114 * b) < 110.0:
                left_border_x = x
                break

        for ry0, ry1 in row_pairs:
            # 统计右侧亮黄星个数 (1..3)
            star_x0 = max(left_border_x + 40, int(round(bx1 - 140.0 * sx)))
            star_x1 = min(w, int(round(bx1 - 6.0 * sx)))
            star_spans: list[tuple[int, int]] = []
            for x in range(star_x0, star_x1):
                g_cnt = 0
                for y in range(ry0 + 6, max(ry0 + 7, ry1 - 6)):
                    r, g, b = px[x, y]
                    if r > 225 and 155 < g < 228 and b < 95:
                        g_cnt += 1
                if g_cnt >= max(4, int(round(5 * sy))):
                    if not star_spans or x - star_spans[-1][1] > max(3, int(round(3 * sx))):
                        star_spans.append((x, x))
                    else:
                        star_spans[-1] = (star_spans[-1][0], x)
            stars = len([sp for sp in star_spans if (sp[1] - sp[0] + 1) >= max(5, int(round(6 * sx)))])
            if stars <= 0:
                continue

            # 检查左侧是否有豆豆眼 Q 头圆图标（含肤色 + 发色，区别于纯文字「控卫适性 / 速度优势」）
            ic_x0 = left_border_x + int(round(12.0 * sx))
            ic_x1 = min(w, left_border_x + int(round(72.0 * sx)))
            ic_y0 = ry0 + max(3, int(round(4.0 * sy)))
            ic_y1 = ry1 - max(3, int(round(4.0 * sy)))
            if ic_x1 - ic_x0 < 20 or ic_y1 - ic_y0 < 20:
                continue
            skin_cnt = 0
            hair_cnt = 0
            for y in range(ic_y0, ic_y1, 2):
                for x in range(ic_x0, ic_x1, 2):
                    r, g, b = px[x, y]
                    if r > 238 and g > 238 and b > 238:
                        continue
                    h_deg, sat, val = _rgb_to_hsv_simple(r, g, b)
                    if 5.0 <= h_deg <= 38.0 and 0.05 <= sat <= 0.36 and val > 0.78:
                        skin_cnt += 1
                    elif val < 0.85:
                        hair_cnt += 1
            if skin_cnt >= 12 and hair_cnt >= 18:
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
                    parsed_entries["harmony_targets"][tid] = max(
                        parsed_entries["harmony_targets"].get(tid, 0),
                        min(3, stars),
                    )
        if parsed_entries["harmony_targets"]:
            max_h_star = max(parsed_entries["harmony_targets"].values())
            parsed_entries["harmony_star"] = max_h_star
            parsed_entries["harmony_bonus"] = {0: 0, 1: 2, 2: 5, 3: 10}.get(max_h_star, 0)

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
                defer_ocr=defer_ocr,
            )
        if vt == "train_note_main_view_v2":
            return scan_note_bag_frame(
                target_img,
                avatar_matcher=am,
                ocr_engine=ocr,
                sort_desc=sort_desc,
                filter_off=filter_off,
                defer_ocr=defer_ocr,
            )
        if vt == "train_note_detail_view":
            return scan_note_detail_frame(target_img, avatar_matcher=am, ocr_engine=ocr)
        if vt == "friend_main_view_v2":
            return scan_friend_list_frame(target_img, avatar_matcher=am, ocr_engine=ocr, known_friends=known_friends)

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


# ── 多帧无感跟拍会话状态机（严格落地 4 道防误杀铁律） ──

def _compute_frame_sig(img) -> bytes:
    return bytes(_img_pixels(img.convert("L").resize((24, 14))))


def _frames_similar(sig_a: Optional[bytes], sig_b: bytes, threshold: float = 1.6, max_cell_diff: int = 12) -> bool:
    if sig_a is None or len(sig_a) != len(sig_b):
        return False
    diffs = [abs(a - b) for a, b in zip(sig_a, sig_b)]
    if not diffs:
        return True
    return (sum(diffs) / float(len(diffs))) < threshold and max(diffs) < max_cell_diff


def _card_session_key(bucket: str, card: dict) -> str:
    aid = int(card.get("actor_id") or 0)
    sc = int(card.get("score") or 0)
    if bucket == "own":
        return f"own:{aid}:{sc}"
    fr = str(card.get("friend") or card.get("nickname_fingerprint") or "").strip()
    return f"{bucket}:{fr}:{aid}:{sc}"


def _clean_card_for_store(card: dict) -> dict:
    """剥离内部图像引用与投票辅助字段，防止 PIL Image 或私有结构泄漏到入库/JSON 快照。"""
    return {k: v for k, v in card.items() if k not in ("_nick_crop", "_votes")}


def _extract_viewport_strip(norm, view_type: str, bucket: str):
    """
    提取列表滚动视口的轻量 RGB 彩色条带，用于毫秒级像素位移追踪（Visual Odometry）：
    - 好友/协会（formation_train_note_select_view）：右锚定列表 y=[204..664]@1080p（高 460px，恰好 > 2 行步距 422px）；
    - 我的（formation_train_note_select_view）：右锚定列表 y=[204..664]@1080p；
    - 笔记背包（train_note_main_view_v2）：6 列列表区 x=[0.21..0.96]W, y=[140..940]@1080p（高 800px）。
    返回 (rgb_pil_strip, px_per_strip_row_1080, max_continuous_dy_1080) 或 None。
    """
    if Image is None or norm is None:
        return None
    w, h = norm.size
    if w < 320 or h < 180:
        return None
    sx, sy, extra = _note_ui_scale(w, h)
    resample = getattr(getattr(Image, "Resampling", Image), "BILINEAR", 2)

    if view_type == "formation_train_note_select_view":
        right_x0 = max(int(round(w * 0.61)), int(round(FORMATION_RIGHT_MIN_X1920 * sx + extra)))
        right_x1 = min(w, int(round(1905.0 * sx + extra)))
        y0 = max(0, int(round(204.0 * sy)))
        y1 = min(h, int(round(724.0 * sy)))
        if right_x1 - right_x0 < 80 or y1 - y0 < 80:
            return None
        strip = norm.crop((right_x0, y0, right_x1, y1)).convert("RGB").resize((64, 260), resample)
        # 实机可视区 y=[204..724]@1080p 高 520px (=2.46 行) -> 260 rows => 2.0 px/row；
        # 2 行整屏翻页步距 422px，天然留 98px (~半行) 重叠带，上限放宽至 490px
        return strip, 2.0, (490.0 if bucket in ("friend", "guild") else 490.0)

    if view_type == "train_note_main_view_v2":
        x0 = max(0, int(round(w * 0.21)))
        x1 = min(w, int(round(w * 0.96)))
        y0 = max(0, int(round(140.0 * sy)))
        y1 = min(h, int(round(940.0 * sy)))
        if x1 - x0 < 120 or y1 - y0 < 120:
            return None
        strip = norm.crop((x0, y0, x1, y1)).convert("RGB").resize((64, 200), resample)
        # 800px @1080p -> 200 rows => 4.0 px/row
        return strip, 4.0, 700.0

    return None


def _estimate_viewport_scroll_dy_ncc(
    prev_strip,
    cur_strip,
    *,
    px_per_row_1080: float = 2.0,
) -> tuple[float, float, float]:
    """
    计算两帧滚动视口 RGB 彩色条带之间的精确垂直位移 dy_1080（>0 表示向下滚）、归一化互相关 RGB_NCC 与像素平均绝对差 RGB_MAD：
    - 使用 RGB 三通道同时校验 NCC 与 MAD，彻底免疫周期性空白卡片骨架伪相关（Spatial Aliasing）；
    - 优先走可选 numpy 2D 粗精互相关（~3ms）；无 numpy 环境回退纯 Pillow 轻量化 RGB 互相关（~6ms）；
    - 纯色/低纹理模拟图（std < 6.0）直接返回 (0.0, 0.0, 255.0)，杜绝伪连续桥接。
    """
    if prev_strip is None or cur_strip is None:
        return 0.0, 0.0, 255.0
    if prev_strip.size != cur_strip.size:
        return 0.0, 0.0, 255.0

    try:
        import numpy as np  # type: ignore

        a = np.asarray(prev_strip.convert("RGB"), dtype=np.float32)
        b = np.asarray(cur_strip.convert("RGB"), dtype=np.float32)
        if float(a.std()) < 6.0 or float(b.std()) < 6.0:
            return 0.0, 0.0, 255.0
        H = int(a.shape[0])
        min_ov = max(14, int(round(H * 0.06)))
        max_shift = H - min_ov
        if max_shift < 4:
            return 0.0, 0.0, 255.0

        def _ncc_mad_at(dy: int) -> tuple[float, float]:
            pa = a[dy:] if dy >= 0 else a[: H + dy]
            pb = b[: H - dy] if dy >= 0 else b[-dy:]
            if float(pa.std()) < 6.0 or float(pb.std()) < 6.0:
                return -1.0, 255.0
            va = pa - pa.mean(axis=(0, 1), keepdims=True)
            vb = pb - pb.mean(axis=(0, 1), keepdims=True)
            denom = float(np.sqrt((va * va).sum() * (vb * vb).sum()))
            if denom < 1e-3:
                return -1.0, 255.0
            ncc = float((va * vb).sum() / denom)
            mad = float(np.abs(pa - pb).mean())
            return ncc, mad

        best_ncc = -1.0
        best_mad = 255.0
        best_dy = 0
        for dy in range(-max_shift, max_shift + 1, 2):
            sc, md = _ncc_mad_at(dy)
            if sc > best_ncc:
                best_ncc, best_mad, best_dy = sc, md, dy
        for dy in range(max(-max_shift, best_dy - 2), min(max_shift, best_dy + 2) + 1):
            sc, md = _ncc_mad_at(dy)
            if sc > best_ncc:
                best_ncc, best_mad, best_dy = sc, md, dy
        return round(best_dy * float(px_per_row_1080), 1), round(max(0.0, best_ncc), 4), round(best_mad, 2)
    except Exception:
        pass

    # 纯 Pillow 零第三方依赖兜底路径（缩到 16×115 RGB，耗时 ~6ms）
    resample = getattr(getattr(Image, "Resampling", Image), "BILINEAR", 2)
    tw = 16
    th = max(40, prev_strip.size[1] // 2)
    scale_y = prev_strip.size[1] / float(th)
    pa_im = prev_strip.convert("RGB").resize((tw, th), resample)
    pb_im = cur_strip.convert("RGB").resize((tw, th), resample)
    a_flat = [v for rgb in _img_pixels(pa_im) for v in rgb]
    b_flat = [v for rgb in _img_pixels(pb_im) for v in rgb]
    if not a_flat or not b_flat:
        return 0.0, 0.0, 255.0
    a_m = sum(a_flat) / float(len(a_flat))
    b_m = sum(b_flat) / float(len(b_flat))
    if math.sqrt(sum((v - a_m) ** 2 for v in a_flat) / len(a_flat)) < 6.0:
        return 0.0, 0.0, 255.0
    if math.sqrt(sum((v - b_m) ** 2 for v in b_flat) / len(b_flat)) < 6.0:
        return 0.0, 0.0, 255.0

    row_stride = tw * 3
    min_ov = max(8, int(round(th * 0.06)))
    max_shift = th - min_ov

    def _py_ncc_mad(dy: int) -> tuple[float, float]:
        ov_h = th - abs(dy)
        n_v = ov_h * row_stride
        if n_v < 192:
            return -1.0, 255.0
        off_a = dy * row_stride if dy >= 0 else 0
        off_b = 0 if dy >= 0 else (-dy) * row_stride
        sa = a_flat[off_a : off_a + n_v]
        sb = b_flat[off_b : off_b + n_v]
        ma = sum(sa) / float(n_v)
        mb = sum(sb) / float(n_v)
        num = 0.0
        da = 0.0
        db = 0.0
        abs_sum = 0.0
        for x, y in zip(sa, sb):
            dx = x - ma
            dy_v = y - mb
            num += dx * dy_v
            da += dx * dx
            db += dy_v * dy_v
            abs_sum += abs(x - y)
        if (da / n_v) < 36.0 or (db / n_v) < 36.0:
            return -1.0, 255.0
        denom = math.sqrt(da * db)
        return ((num / denom) if denom > 1e-3 else -1.0), (abs_sum / float(n_v))

    best_ncc = -1.0
    best_mad = 255.0
    best_dy = 0
    for dy in range(-max_shift, max_shift + 1, 2):
        sc, md = _py_ncc_mad(dy)
        if sc > best_ncc:
            best_ncc, best_mad, best_dy = sc, md, dy
    for dy in range(max(-max_shift, best_dy - 2), min(max_shift, best_dy + 2) + 1):
        sc, md = _py_ncc_mad(dy)
        if sc > best_ncc:
            best_ncc, best_mad, best_dy = sc, md, dy
    return round(best_dy * scale_y * float(px_per_row_1080), 1), round(max(0.0, best_ncc), 4), round(best_mad, 2)


class _BucketState:
    def __init__(self, name: str):
        self.name = name
        self.cards: dict[str, dict] = {}
        self.frames_seen: int = 0
        self.last_frame_keys: set[str] = set()
        self.card_clusters: list[set[str]] = []
        self.continuity_broken: bool = False
        self.continuity_warning: str = ""
        self.continuity_recovered: bool = False
        self.reached_cutoff: bool = False
        self.gold_boundary_seen: bool = False
        self.boundary_streak: int = 0
        self.last_frame_had_boundary: bool = False
        self.bottom_streak: int = 0
        self.last_frame_had_bottom: bool = False
        self.newbie_gold_mode: bool = False
        self.mixed_order_detected: bool = False
        self.mixed_order_streak: int = 0
        self.clean_order_streak: int = 0
        self.last_frame_had_mixed: bool = False
        self.order_warning: str = ""
        self.pending_cards: dict[str, dict] = {}
        self.last_frame_cards: list[dict] = []
        self.next_seq: int = 0
        self.at_list_bottom: bool = False
        self.single_screen_complete: bool = False
        self.saw_from_formation: bool = False
        self.incremental_only_sources: bool = False
        self.committed: bool = False
        self.locked_green: bool = False
        self.last_viewport_strip = None
        self.last_viewport_view: str = ""
        self.last_scroll_dy: float = 0.0
        self.last_scroll_ncc: float = 0.0
        self.unmatched_slots_total: int = 0
        self.stranger_keys_skipped: set[str] = set()

    def reset(self) -> None:
        self.cards.clear()
        self.frames_seen = 0
        self.last_frame_keys.clear()
        self.card_clusters.clear()
        self.continuity_broken = False
        self.continuity_warning = ""
        self.continuity_recovered = False
        self.reached_cutoff = False
        self.gold_boundary_seen = False
        self.boundary_streak = 0
        self.last_frame_had_boundary = False
        self.bottom_streak = 0
        self.last_frame_had_bottom = False
        self.newbie_gold_mode = False
        self.mixed_order_detected = False
        self.mixed_order_streak = 0
        self.clean_order_streak = 0
        self.last_frame_had_mixed = False
        self.order_warning = ""
        self.pending_cards.clear()
        self.last_frame_cards.clear()
        self.next_seq = 0
        self.at_list_bottom = False
        self.single_screen_complete = False
        self.saw_from_formation = False
        self.incremental_only_sources = False
        self.committed = False
        self.locked_green = False
        self.last_viewport_strip = None
        self.last_viewport_view = ""
        self.last_scroll_dy = 0.0
        self.last_scroll_ncc = 0.0
        self.unmatched_slots_total = 0
        self.stranger_keys_skipped.clear()

    def tier_counts(self) -> dict[str, int]:
        rainbow = 0
        red = 0
        gold = 0
        other = 0
        for c in self.cards.values():
            rk = int(c.get("rank") or 0)
            if rk >= 7:
                rainbow += 1
            elif rk == 6:
                red += 1
            elif rk == 5:
                gold += 1
            else:
                other += 1
        return {"rainbow": rainbow, "red": red, "gold": gold, "other": other}


class NoteVisualScanSession:
    """
    P1-B 笔记全三池无感跟拍多帧状态机：
    独立维护 `own` / `friend` / `guild` 三个桶与详情弹窗更新队列，默认只记录 7 阶彩 + 6 阶红
    （首屏已露金卡的纯新手号自动顺手收金卡），并严格执行 4 道防误杀铁律 + 连通分量断层自愈：
    ① 重叠连续性锁（Overlap Continuity Guard + 往回微滚自动桥接自愈）
    ② 主练角色豁免锁（Main Actor Exemption Guard）
    ③ friend / guild 双桶独立核销（Dual-Bucket Independent Sweep）
    ④ 当日已借灰卡宽限锁（Borrowed-Today Gray Card & 2-Day Grace Lock）
    """

    def __init__(
        self,
        *,
        avatar_matcher: Optional[CharacterAvatarMatcher] = None,
        ocr_engine: Optional[LocalOcrEngine] = None,
        cur_main_actor_id: Optional[int] = None,
        known_friends: Optional[Iterable[str]] = None,
        sweep_date: Optional[str] = None,
        min_rank: int = MIN_KEEP_RANK,
        include_gold_for_newbie: bool = True,
        boundary_confirm_frames: int = 1,
        mixed_order_confirm_frames: int = 1,
        debounce_ghost_cards: bool = False,
        async_ocr: bool = False,
    ):
        self.avatar_matcher = avatar_matcher or get_default_avatar_matcher()
        self.ocr_engine = ocr_engine or get_default_ocr_engine()
        self.cur_main_actor_id: Optional[int] = int(cur_main_actor_id) if cur_main_actor_id else None
        self.known_friends: list[str] = [str(x).strip() for x in (known_friends or ()) if str(x).strip()]
        self.sweep_date: Optional[str] = sweep_date
        self.min_rank: int = max(1, int(min_rank or MIN_KEEP_RANK))
        self.include_gold_for_newbie: bool = bool(include_gold_for_newbie)
        self.boundary_confirm_frames: int = max(1, int(boundary_confirm_frames or 1))
        self.mixed_order_confirm_frames: int = max(1, int(mixed_order_confirm_frames or 1))
        self.debounce_ghost_cards: bool = bool(debounce_ghost_cards)
        self.async_ocr: bool = bool(async_ocr)

        self._lock = threading.RLock()
        self.started_at = time.time()
        self.frames_processed = 0
        self.frames_skipped = 0
        self.last_sig: Optional[bytes] = None
        self.active_view: str = ""
        self.active_tab: Optional[str] = None

        self.buckets: dict[str, _BucketState] = {
            "own": _BucketState("own"),
            "friend": _BucketState("friend"),
            "guild": _BucketState("guild"),
        }
        self.detail_updates: list[dict] = []

        # 慢轨后台异步 OCR 队列与单线程 Worker（主循环零阻塞；同时承担借用昵称与全三桶正面属性/上限/贴纸精读）
        self._ocr_queue: queue.Queue = queue.Queue(maxsize=512)
        self._ocr_submitted_fps: set[str] = set()
        self._stat_ocr_submitted_keys: set[str] = set()
        self._ocr_stop_evt = threading.Event()
        self._ocr_thread: Optional[threading.Thread] = None
        if self.async_ocr:
            self._start_async_ocr_worker()

    def _start_async_ocr_worker(self) -> None:
        if self._ocr_thread is not None and self._ocr_thread.is_alive():
            return
        self._ocr_stop_evt.clear()
        self._ocr_thread = threading.Thread(
            target=self._async_ocr_worker_loop,
            name="note-scan-async-ocr",
            daemon=True,
        )
        self._ocr_thread.start()

    @staticmethod
    def _merge_front_stats_fields(target: dict, src: dict) -> bool:
        """将正面精读到的主属性、上限数值、位置贴纸与适性词条无损合并到目标卡片字典中。"""
        changed = False
        for dkey in ("stat_bonuses", "cap_bonuses"):
            in_map = src.get(dkey)
            if isinstance(in_map, dict) and in_map:
                cur_map = dict(target.get(dkey) or {})
                for sk, sv in in_map.items():
                    try:
                        iv = int(sv)
                    except Exception:
                        continue
                    if iv > int(cur_map.get(str(sk), 0)):
                        cur_map[str(sk)] = iv
                        changed = True
                if cur_map:
                    target[dkey] = cur_map
        for lkey in ("stat_ids", "cap_ids"):
            merged_ids = list(dict.fromkeys([*(target.get(lkey) or []), *(src.get(lkey) or [])]))
            if merged_ids != (target.get(lkey) or []):
                target[lkey] = merged_ids
                changed = True
        if src.get("position_sticker") and not target.get("position_sticker"):
            target["position_sticker"] = str(src["position_sticker"])
            changed = True
        in_sp = src.get("special_entries")
        if isinstance(in_sp, list) and in_sp:
            by_name: dict[str, dict] = {
                str(x.get("name")): dict(x)
                for x in (target.get("special_entries") or [])
                if isinstance(x, dict) and x.get("name")
            }
            sp_changed = False
            for sp in in_sp:
                if not isinstance(sp, dict) or not sp.get("name"):
                    continue
                nm = str(sp["name"])
                prev_sp = by_name.get(nm)
                if prev_sp is None or int(sp.get("star") or 0) > int(prev_sp.get("star") or 0):
                    by_name[nm] = dict(sp)
                    sp_changed = True
            if sp_changed:
                target["special_entries"] = list(by_name.values())
                changed = True
        return changed

    def _async_ocr_worker_loop(self) -> None:
        while True:
            try:
                item = self._ocr_queue.get(timeout=0.15)
            except queue.Empty:
                if self._ocr_stop_evt.is_set():
                    break
                continue
            try:
                if item is None:
                    break
                kind = item[0]
                if kind == "nick":
                    _, bucket, old_key, fp, nick_crop = item
                    nick_res = self.ocr_engine.recognize_nickname(nick_crop, known_names=self.known_friends)
                    if nick_res.get("ok") and not nick_res.get("is_fingerprint_fallback"):
                        real_name = str(nick_res.get("name") or "").strip()
                        if real_name and not is_nickname_fingerprint(real_name):
                            self._apply_async_ocr_result(bucket, old_key, fp, real_name, str(nick_res.get("raw_text") or ""))
                elif kind == "stats":
                    _, bucket, old_key, fp, aid, score, stat_crops = item
                    row1_c, row2_c, sticker_c = stat_crops
                    st_res = read_real_card_front_stats(
                        row1_c,
                        row2_c,
                        sticker_crop=sticker_c,
                        ocr_engine=self.ocr_engine,
                    )
                    if (
                        st_res.get("stat_bonuses")
                        or st_res.get("cap_bonuses")
                        or st_res.get("position_sticker")
                        or st_res.get("special_entries")
                    ):
                        self._apply_async_stats_result(bucket, old_key, fp, aid, score, st_res)
            except Exception:
                pass
            finally:
                self._ocr_queue.task_done()

    def _enqueue_async_ocr(self, bucket: str, card_key: str, card: dict) -> None:
        if not self.async_ocr:
            return
        fr = str(card.get("friend") or "").strip()
        fp = str(card.get("nickname_fingerprint") or (fr if is_nickname_fingerprint(fr) else "")).strip()
        aid = int(card.get("actor_id") or 0)
        sc = int(card.get("score") or 0)

        # 1. 借用桶好友/协会昵称异步识别
        nick_crop = card.get("_nick_crop")
        if bucket in ("friend", "guild") and nick_crop is not None and (not fr or is_nickname_fingerprint(fr)):
            dedup_tok = f"{bucket}:{card_key}:{fp}"
            should_put_nick = False
            with self._lock:
                if dedup_tok not in self._ocr_submitted_fps:
                    self._ocr_submitted_fps.add(dedup_tok)
                    should_put_nick = True
            if should_put_nick:
                try:
                    self._ocr_queue.put_nowait(("nick", bucket, card_key, fp, nick_crop))
                except queue.Full:
                    pass

        # 2. 全三桶（own / friend / guild）正面两行白框属性+上限与位置贴纸异步精读（每张独立卡片全会话只跑 1 次）
        stat_crops = card.get("_stat_crops")
        if stat_crops is not None and not card.get("is_stranger_assist"):
            id_tok = fp or fr if bucket in ("friend", "guild") else ""
            stat_tok = f"{bucket}:{id_tok}:{aid}:{sc}"
            should_put_stats = False
            with self._lock:
                bstate = self.buckets.get(bucket)
                existing = (bstate.cards.get(card_key) or bstate.pending_cards.get(card_key)) if bstate else None
                already_done = bool(
                    existing
                    and existing.get("stat_bonuses")
                    and existing.get("cap_bonuses")
                )
                if (not already_done) and (stat_tok not in self._stat_ocr_submitted_keys):
                    self._stat_ocr_submitted_keys.add(stat_tok)
                    should_put_stats = True
            if should_put_stats:
                try:
                    self._ocr_queue.put_nowait(("stats", bucket, card_key, fp, aid, sc, stat_crops))
                except queue.Full:
                    pass

    def _apply_async_stats_result(
        self,
        bucket: str,
        old_key: str,
        fp: str,
        aid: int,
        score: int,
        stats_res: dict,
    ) -> None:
        """后台单线程精读出正面属性/上限/贴纸后，线程安全地回填到对应卡片（自动兼容已被昵称升格改名的主卡）。"""
        with self._lock:
            bstate = self.buckets.get(bucket)
            if bstate is None:
                return
            ref_card = bstate.cards.get(old_key) or bstate.pending_cards.get(old_key)
            if ref_card is None:
                pool_items = list(bstate.cards.values()) + list(bstate.pending_cards.values())
                if fp and bucket in ("friend", "guild"):
                    for c in pool_items:
                        if str(c.get("nickname_fingerprint") or "") == fp:
                            ref_card = c
                            break
                if ref_card is None and aid > 0 and score > 0:
                    cands = [
                        c for c in pool_items
                        if int(c.get("actor_id") or 0) == aid and int(c.get("score") or 0) == score
                    ]
                    if len(cands) == 1:
                        ref_card = cands[0]
            if ref_card is not None:
                self._merge_front_stats_fields(ref_card, stats_res)

    def _apply_async_ocr_result(
        self,
        bucket: str,
        old_key: str,
        fp: str,
        real_name: str,
        raw_text: str,
    ) -> None:
        """后台单线程 OCR 识别出真名后，线程安全地原地升格或无损归并桶内借用卡。"""
        with self._lock:
            bstate = self.buckets.get(bucket)
            if bstate is None:
                return
            target_key: Optional[str] = None
            if old_key in bstate.cards or old_key in bstate.pending_cards:
                target_key = old_key
            elif fp:
                # 若旧 key 已被跨帧规范化过，按指纹回溯定位
                for k, c in list(bstate.cards.items()) + list(bstate.pending_cards.items()):
                    if str(c.get("nickname_fingerprint") or "") == fp and is_nickname_fingerprint(str(c.get("friend") or "")):
                        target_key = k
                        break
            if not target_key:
                return
            ref_card = bstate.cards.get(target_key) or bstate.pending_cards.get(target_key)
            if not ref_card:
                return
            aid = int(ref_card.get("actor_id") or 0)
            sc = int(ref_card.get("score") or 0)
            new_key = f"{bucket}:{real_name}:{aid}:{sc}"
            if new_key == target_key:
                ref_card["friend"] = real_name
                ref_card["friend_raw_ocr"] = raw_text
                ref_card["nickname_is_fallback"] = False
                return
            # 若桶内已存在同一真实好友名的主卡（含同 key 或因单帧抖动产生的不同 actor_id/score 分身），
            # 统一走 _merge_card_into_bucket 多帧投票择优合并，绝不让同一好友分裂为两条！
            same_fr_existing_key: Optional[str] = None
            if new_key in bstate.cards and new_key != target_key:
                same_fr_existing_key = new_key
            else:
                for ek, ec in bstate.cards.items():
                    if ek != target_key and str(ec.get("friend") or "").strip() == real_name:
                        same_fr_existing_key = ek
                        break
            if same_fr_existing_key is not None and target_key in bstate.cards:
                old_obj = bstate.cards.pop(target_key)
                old_obj["friend"] = real_name
                old_obj["friend_raw_ocr"] = raw_text
                old_obj["nickname_is_fallback"] = False
                self._merge_card_into_bucket(bstate, old_obj)
                final_key = next(
                    (ek for ek, ec in bstate.cards.items() if str(ec.get("friend") or "").strip() == real_name),
                    same_fr_existing_key,
                )
                if target_key in bstate.last_frame_keys:
                    bstate.last_frame_keys.discard(target_key)
                    bstate.last_frame_keys.add(final_key)
                for cl in bstate.card_clusters:
                    if target_key in cl:
                        cl.discard(target_key)
                        cl.add(final_key)
                self._update_clusters(bstate, {final_key})
            else:
                self._rename_borrow_key_in_bucket(bstate, target_key, new_key, real_name)
                if new_key in bstate.cards:
                    bstate.cards[new_key]["friend_raw_ocr"] = raw_text
                if new_key in bstate.pending_cards:
                    bstate.pending_cards[new_key]["friend_raw_ocr"] = raw_text

    def flush_async_ocr(self, timeout: float = 5.0) -> None:
        """等待后台 OCR 队列处理完成（提交入库前调用，保证落盘 v_nick_left=0）。"""
        if not self.async_ocr or self._ocr_thread is None or not self._ocr_thread.is_alive():
            return
        deadline = time.monotonic() + max(0.2, float(timeout))
        while time.monotonic() < deadline:
            if self._ocr_queue.unfinished_tasks <= 0:
                break
            time.sleep(0.02)

    def close(self) -> None:
        """优雅关闭后台 OCR 线程并清理资源。"""
        if self._ocr_thread is not None:
            self._ocr_stop_evt.set()
            try:
                self._ocr_queue.put_nowait(None)
            except queue.Full:
                pass
            if self._ocr_thread.is_alive() and self._ocr_thread is not threading.current_thread():
                self._ocr_thread.join(timeout=1.5)
            self._ocr_thread = None

    def set_main_actor(self, actor_id: Optional[int]) -> None:
        with self._lock:
            self.cur_main_actor_id = int(actor_id) if actor_id else None

    def reset_bucket(self, bucket: str) -> None:
        with self._lock:
            if bucket in self.buckets:
                self.buckets[bucket].reset()

    def _merge_card_into_bucket(self, bstate: _BucketState, card: dict) -> bool:
        clean_card = _clean_card_for_store(card)
        key = _card_session_key(bstate.name, clean_card)

        # 借用桶（friend / guild）一人一卡多帧投票择优：
        # 同一真实文字好友在一轮跟拍中只维护 1 个唯一主槽位；跨帧出现角色/分数抖动时按 (命中帧数, 最高置信度) 投票胜出，
        # 彻底消灭「内存 28 vs 入库 27」的分身计数偏差，并防止单帧运动误认覆写多帧真值！
        if bstate.name in ("friend", "guild"):
            fr = str(clean_card.get("friend") or "").strip()
            if fr and not is_nickname_fingerprint(fr):
                existing_same_fr_key: Optional[str] = None
                if key in bstate.cards:
                    existing_same_fr_key = key
                else:
                    for ek, ec in bstate.cards.items():
                        if str(ec.get("friend") or "").strip() == fr:
                            existing_same_fr_key = ek
                            break
                if existing_same_fr_key is not None:
                    prev = bstate.cards[existing_same_fr_key]
                    cand_sig = (int(clean_card.get("actor_id") or 0), int(clean_card.get("score") or 0))
                    cand_conf = float(clean_card.get("confidence") or 0.0)
                    votes: dict = prev.setdefault("_votes", {})
                    if not votes:
                        prev_sig = (int(prev.get("actor_id") or 0), int(prev.get("score") or 0))
                        votes[prev_sig] = [1, float(prev.get("confidence") or 0.0), str(prev.get("actor_name") or ""), int(prev.get("rank") or 0), int(prev.get("border_rank") or 0)]
                    if cand_sig in votes:
                        v = votes[cand_sig]
                        v[0] += 1
                        if cand_conf > v[1]:
                            v[1] = cand_conf
                            if clean_card.get("actor_name"):
                                v[2] = str(clean_card["actor_name"])
                            if int(clean_card.get("border_rank") or 0) > 0:
                                v[3] = int(clean_card.get("rank") or v[3])
                                v[4] = int(clean_card.get("border_rank") or v[4])
                    else:
                        votes[cand_sig] = [1, cand_conf, str(clean_card.get("actor_name") or ""), int(clean_card.get("rank") or 0), int(clean_card.get("border_rank") or 0)]
                    best_sig, best_meta = max(votes.items(), key=lambda kv: (kv[1][0], kv[1][1]))
                    changed = False
                    if (int(prev.get("actor_id") or 0), int(prev.get("score") or 0)) != best_sig:
                        prev["actor_id"] = best_sig[0]
                        prev["score"] = best_sig[1]
                        if best_meta[2]:
                            prev["actor_name"] = best_meta[2]
                        if best_meta[3] > 0:
                            prev["rank"] = best_meta[3]
                        if best_meta[4] > 0:
                            prev["border_rank"] = best_meta[4]
                        prev["confidence"] = round(best_meta[1], 4)
                        new_best_key = _card_session_key(bstate.name, prev)
                        if new_best_key != existing_same_fr_key:
                            bstate.cards.pop(existing_same_fr_key, None)
                            bstate.cards[new_best_key] = prev
                            for cl in bstate.card_clusters:
                                if existing_same_fr_key in cl:
                                    cl.discard(existing_same_fr_key)
                                    cl.add(new_best_key)
                        changed = True
                    elif best_meta[1] > float(prev.get("confidence") or 0.0):
                        prev["confidence"] = round(best_meta[1], 4)
                    if clean_card.get("borrowed_today") and not prev.get("borrowed_today"):
                        prev["borrowed_today"] = True
                        changed = True
                    if clean_card.get("nickname_fingerprint") and not prev.get("nickname_fingerprint"):
                        prev["nickname_fingerprint"] = clean_card["nickname_fingerprint"]
                    if self._merge_front_stats_fields(prev, clean_card):
                        changed = True
                    return changed

        prev = bstate.cards.get(key)
        if prev is None:
            bstate.next_seq += 1
            item = dict(clean_card)
            item["_seq"] = bstate.next_seq
            if bstate.name in ("friend", "guild"):
                item["_votes"] = {
                    (int(item.get("actor_id") or 0), int(item.get("score") or 0)): [
                        1,
                        float(item.get("confidence") or 0.0),
                        str(item.get("actor_name") or ""),
                        int(item.get("rank") or 0),
                        int(item.get("border_rank") or 0),
                    ]
                }
            bstate.cards[key] = item
            return True
        changed = False
        prev_conf = float(prev.get("confidence") or 0.0)
        new_conf = float(clean_card.get("confidence") or 0.0)
        if new_conf > prev_conf:
            prev["confidence"] = clean_card["confidence"]
        prev_br = int(prev.get("border_rank") or 0)
        new_br = int(clean_card.get("border_rank") or 0)
        new_rk = int(clean_card.get("rank") or 0)
        if new_rk > 0 and ((prev_br <= 0 and new_br > 0) or (new_br > 0 and new_conf >= prev_conf and new_rk != int(prev.get("rank") or 0))):
            prev["border_rank"] = new_br
            prev["rank"] = new_rk
            changed = True
        if clean_card.get("borrowed_today") and not prev.get("borrowed_today"):
            prev["borrowed_today"] = True
            changed = True
        if self._merge_front_stats_fields(prev, clean_card):
            changed = True
        return changed

    @staticmethod
    def _update_clusters(bstate: _BucketState, cur_keys: set[str]) -> bool:
        """
        使用无向连通分量维护滚动连续性：
        - 相邻帧存在重叠卡片时自动并入同一连通块；
        - 滑太快跨页断层时会劈出 >=2 个连通块（continuity_broken=True）；
        - 玩家往回微滚半行桥接上之后，连通块合并回 1 个，自动自愈恢复连续！
        """
        if not cur_keys:
            return bstate.continuity_broken
        merged = set(cur_keys)
        rest: list[set[str]] = []
        for cl in bstate.card_clusters:
            if cl & merged:
                merged |= cl
            else:
                rest.append(cl)
        rest.append(merged)
        bstate.card_clusters = rest
        return len(bstate.card_clusters) > 1

    @staticmethod
    def _detect_frame_mixed_order(cards: list[dict], min_rank: int) -> bool:
        """
        品质降序（彩 -> 红 -> 金 -> 紫）下，同一画面按 (row, col) 从上到下、从左到右排列时，
        绝不会出现「前面已是金/紫（<=5阶），后面又冒出红/彩（>=6阶）」。
        若出现则说明用户未切「品质排序」（例如按评分或获取时间排序）。
        为避免高分 5 阶金卡（340~390 分）因边框略淡回退到评分估算误判为 6 阶红而触发误报，
        要求倒挂的高阶卡必须边框确认为 >= min_rank（或评分 >= 420）。
        """
        if len(cards) < 2:
            return False
        ordered = sorted(cards, key=lambda c: (int(c.get("row") or 0), int(c.get("col") or 0)))
        saw_lower = False
        for c in ordered:
            if c.get("is_stranger_assist"):
                continue
            rk = int(c.get("rank") or 0)
            if rk <= 0:
                continue
            if rk < min_rank:
                saw_lower = True
            elif saw_lower and rk >= min_rank:
                br = int(c.get("border_rank") or 0)
                sc = int(c.get("score") or 0)
                if br >= min_rank or sc >= 420:
                    return True
        return False

    def _is_suspicious_single_frame_card(self, card: dict, *, motion_px: float = 0.0) -> bool:
        """
        实时高频跟拍下，拦截真正高风险单帧残影（边框缺失 / 极低头像置信度 / 异常低分）。
        已有视口顶底裁剪保护与借用桶多帧投票兜底，不再用高运动阈值误扣 4 卡翻页时的清晰真卡（如 0.65~0.77）。
        """
        br = int(card.get("border_rank") or 0)
        conf = float(card.get("confidence") or 0.0)
        sc = int(card.get("score") or 0)
        return (br < self.min_rank) or (conf < 0.56) or (sc < 200)

    def _rename_borrow_key_in_bucket(self, bstate: _BucketState, old_key: str, new_key: str, new_friend: str) -> None:
        """当旧 v_nick_* 借用卡在新帧读出真实昵称时，原地升格 key 并同步维护连续性连通块。"""
        if old_key == new_key:
            return
        if old_key in bstate.cards:
            card_obj = bstate.cards.pop(old_key)
            card_obj["friend"] = new_friend
            card_obj["nickname_is_fallback"] = False
            bstate.cards[new_key] = card_obj
        if old_key in bstate.pending_cards:
            p_obj = bstate.pending_cards.pop(old_key)
            p_obj["friend"] = new_friend
            p_obj["nickname_is_fallback"] = False
            bstate.pending_cards[new_key] = p_obj
        if old_key in bstate.last_frame_keys:
            bstate.last_frame_keys.discard(old_key)
            bstate.last_frame_keys.add(new_key)
        for cl in bstate.card_clusters:
            if old_key in cl:
                cl.discard(old_key)
                cl.add(new_key)

    def _canonicalize_borrow_cards(self, bstate: _BucketState, cards: list[dict]) -> list[dict]:
        """
        借用桶（friend / guild）跨帧身份规范化归并：
        解决滚屏亚像素偏移 1px 导致 v_nick_* 感知指纹抖动 1~15 bit 或 OCR 单字抖动时，
        同一张好友卡被拆成多个分身、并触发 _update_clusters 交集为空误报断层的问题。
        同时按本帧已占用槽位集合 claimed_keys 保护「同屏真有两个不同好友挂同角色同分」不被误合并。
        """
        if bstate.name not in ("friend", "guild") or not cards:
            return cards

        bucket = bstate.name
        existing_pool: dict[str, dict] = {}
        existing_pool.update(bstate.pending_cards)
        existing_pool.update(bstate.cards)

        claimed_keys: set[str] = set()
        out_cards: list[dict] = []

        for raw_c in cards:
            c = dict(raw_c)
            aid = int(c.get("actor_id") or 0)
            sc = int(c.get("score") or 0)
            fr = str(c.get("friend") or c.get("nickname_fingerprint") or "").strip()
            fp = str(c.get("nickname_fingerprint") or (fr if is_nickname_fingerprint(fr) else "")).strip()
            exact_key = _card_session_key(bucket, c)

            # 1. 精确命中且未被本帧其他卡占用 -> 直接复用
            if exact_key in existing_pool and exact_key not in claimed_keys:
                claimed_keys.add(exact_key)
                out_cards.append(c)
                continue

            # 2. 在未占用的已有借用卡中按 (actor_id, score) 模糊归并（含极近指纹/同真名的 ±1 分 OCR 微抖）
            best_key: Optional[str] = None
            best_rank_score: tuple[int, int] = (99, 999)  # (层级越小越优, 距离越小越优)
            same_as_cands: list[tuple[str, dict]] = []
            near_score_cands: list[tuple[str, dict]] = []
            for ek, ec in existing_pool.items():
                if ek in claimed_keys:
                    continue
                if int(ec.get("actor_id") or 0) == aid:
                    esc = int(ec.get("score") or 0)
                    if esc == sc:
                        same_as_cands.append((ek, ec))
                    elif abs(esc - sc) == 1 and sc >= 250:
                        near_score_cands.append((ek, ec))

            fr_is_fp = is_nickname_fingerprint(fr) or not fr
            for ek, ec in same_as_cands:
                efr = str(ec.get("friend") or ec.get("nickname_fingerprint") or "").strip()
                efp = str(ec.get("nickname_fingerprint") or (efr if is_nickname_fingerprint(efr) else "")).strip()
                efr_is_fp = is_nickname_fingerprint(efr) or not efr

                if fr_is_fp and efr_is_fp:
                    dist = nickname_fingerprint_distance(fp, efp) if (fp and efp) else 64
                    if dist <= 16:
                        cand_score = (0, dist)
                        if cand_score < best_rank_score:
                            best_rank_score = cand_score
                            best_key = ek
                elif (not fr_is_fp) and efr_is_fp:
                    # 新帧读出真名、旧帧是指纹 -> 若指纹接近或仅有这 1 个同 (aid, sc) 候选则升格合并
                    dist = nickname_fingerprint_distance(fp, efp) if (fp and efp) else 0
                    if dist <= 20 or len(same_as_cands) == 1:
                        cand_score = (1, dist)
                        if cand_score < best_rank_score:
                            best_rank_score = cand_score
                            best_key = ek
                elif fr_is_fp and (not efr_is_fp):
                    # 旧帧已有真名、新帧退化成指纹 -> 归并到旧真名
                    dist = nickname_fingerprint_distance(fp, efp) if (fp and efp) else 0
                    if dist <= 20 or len(same_as_cands) == 1:
                        cand_score = (1, dist)
                        if cand_score < best_rank_score:
                            best_rank_score = cand_score
                            best_key = ek
                else:
                    # 双方均为文字昵称：容忍滚屏 OCR 单字抖动
                    sim = normalized_edit_similarity(fr, efr)
                    if sim >= 0.60:
                        cand_score = (2, int(round((1.0 - sim) * 100)))
                        if cand_score < best_rank_score:
                            best_rank_score = cand_score
                            best_key = ek

            # 若同 (aid, sc) 在全桶仅存在唯一未占用 v_nick_* 候选，且本帧也只有 1 张该 (aid, sc) 卡，直接归并防极端亚像素偏移分裂
            if best_key is None and fr_is_fp and len(same_as_cands) == 1:
                same_in_cur = sum(
                    1 for x in cards if int(x.get("actor_id") or 0) == aid and int(x.get("score") or 0) == sc
                )
                if same_in_cur == 1 and is_nickname_fingerprint(str(same_as_cands[0][1].get("friend") or "")):
                    best_key = same_as_cands[0][0]

            # 2b. 同角色 ±1 分 OCR 微抖兜底：严格仅对「双方均为真实文字昵称且完全同名」放行，
            # 严禁对尚未跑完 OCR 的 v_nick_* 跨分合并（避免程煜 673 野上吞掉 Motto 672 野上）
            if best_key is None and near_score_cands and not fr_is_fp:
                same_near_cur = sum(
                    1 for x in cards
                    if int(x.get("actor_id") or 0) == aid and abs(int(x.get("score") or 0) - sc) <= 1
                )
                if same_near_cur == 1:
                    for ek, ec in near_score_cands:
                        efr = str(ec.get("friend") or "").strip()
                        efr_is_fp = is_nickname_fingerprint(efr) or not efr
                        if (not efr_is_fp) and fr == efr:
                            best_key = ek
                            c["score"] = int(ec.get("score") or sc)
                            break

            if best_key is not None:
                ec = existing_pool[best_key]
                efr = str(ec.get("friend") or ec.get("nickname_fingerprint") or "").strip()
                efp = str(ec.get("nickname_fingerprint") or (efr if is_nickname_fingerprint(efr) else "")).strip()
                efr_is_fp = is_nickname_fingerprint(efr) or not efr

                if (not fr_is_fp) and efr_is_fp:
                    # 新帧读出真名 -> 把桶内旧指纹卡升格为真名，统一规范 key
                    new_key = _card_session_key(bucket, c)
                    self._rename_borrow_key_in_bucket(bstate, best_key, new_key, fr)
                    existing_pool.pop(best_key, None)
                    existing_pool[new_key] = bstate.cards.get(new_key) or bstate.pending_cards.get(new_key) or ec
                    claimed_keys.add(new_key)
                    if efp and not c.get("nickname_fingerprint"):
                        c["nickname_fingerprint"] = efp
                else:
                    # 复用已有规范昵称与指纹
                    c["friend"] = efr
                    if efp:
                        c["nickname_fingerprint"] = efp
                    c["nickname_is_fallback"] = efr_is_fp
                    claimed_keys.add(best_key)
                out_cards.append(c)
                continue

            # 3. 兜底跨头像单帧抖动：同分数(>=250) + 精确真名相同或极近指纹(<=3 bit)且本帧无第二张同分卡
            if sc >= 250:
                same_sc_cur = sum(1 for x in cards if int(x.get("score") or 0) == sc)
                if same_sc_cur == 1:
                    alt_key: Optional[str] = None
                    for ek, ec in existing_pool.items():
                        if ek in claimed_keys or int(ec.get("score") or 0) != sc:
                            continue
                        efr = str(ec.get("friend") or "").strip()
                        efp = str(ec.get("nickname_fingerprint") or (efr if is_nickname_fingerprint(efr) else "")).strip()
                        same_person = (
                            (not fr_is_fp and not is_nickname_fingerprint(efr) and fr == efr)
                            or (fp and efp and nickname_fingerprint_distance(fp, efp) <= 3)
                        )
                        if same_person:
                            alt_key = ek
                            break
                    if alt_key is not None:
                        ec = existing_pool[alt_key]
                        if float(c.get("confidence") or 0.0) <= float(ec.get("confidence") or 0.0):
                            c["actor_id"] = int(ec.get("actor_id") or aid)
                            c["actor_name"] = str(ec.get("actor_name") or c.get("actor_name") or "")
                            c["friend"] = str(ec.get("friend") or fr)
                            if ec.get("nickname_fingerprint"):
                                c["nickname_fingerprint"] = ec["nickname_fingerprint"]
                            claimed_keys.add(alt_key)
                            out_cards.append(c)
                            continue

            claimed_keys.add(exact_key)
            out_cards.append(c)

        return out_cards

    def _confirm_settled_frame(self, bstate: _BucketState) -> bool:
        """
        当前帧与上一有效扫描帧高度相似（玩家已停手静止），证明上一帧不是滚屏运动模糊残影：
        1. 将上一帧暂存的待确认卡晋升为正式卡；
        2. 推进金卡边界 / 混排的连续确认计数，避免停在边界时因 skip 帧而卡死不自动停。
        """
        changed = False
        if bstate.pending_cards:
            promoted_keys: set[str] = set()
            for pk, pc in list(bstate.pending_cards.items()):
                if self._merge_card_into_bucket(bstate, pc):
                    changed = True
                promoted_keys.add(pk)
            bstate.pending_cards.clear()
            if promoted_keys:
                self._update_clusters(bstate, promoted_keys | set(bstate.last_frame_keys))

        if bstate.last_frame_had_boundary and not bstate.gold_boundary_seen:
            bstate.boundary_streak += 1
            if bstate.boundary_streak >= self.boundary_confirm_frames:
                bstate.reached_cutoff = True
                bstate.gold_boundary_seen = True
                if (
                    bstate.frames_seen <= 2
                    and self.include_gold_for_newbie
                    and not bstate.newbie_gold_mode
                    and any(1 <= int(c.get("rank") or 0) < self.min_rank for c in bstate.last_frame_cards)
                ):
                    bstate.newbie_gold_mode = True
                    for c in bstate.last_frame_cards:
                        if int(c.get("rank") or 0) == 5 and self._merge_card_into_bucket(bstate, c):
                            changed = True
                changed = True

        if bstate.last_frame_had_bottom and not bstate.at_list_bottom:
            bstate.bottom_streak += 1
            if bstate.bottom_streak >= self.boundary_confirm_frames:
                bstate.at_list_bottom = True
                changed = True

        if bstate.last_frame_had_mixed and not bstate.mixed_order_detected:
            bstate.mixed_order_streak += 1
            if bstate.mixed_order_streak >= self.mixed_order_confirm_frames:
                bstate.mixed_order_detected = True
                bstate.order_warning = (
                    f"检测到【{self._bucket_label(bstate.name)}】金卡与红/彩混排，请先点【品质排序(降序)】再滑（当前仅增量不核销）。"
                )
                changed = True
        return changed

    def feed_image(
        self,
        img,
        *,
        view_type: str = "auto",
        force: bool = False,
        tab_override: Optional[str] = None,
        sort_desc: bool = True,
        filter_off: bool = True,
        at_list_bottom: bool = False,
    ) -> dict:
        if img is None:
            return {"processed": False, "changed": False, "valid": False}
        norm = normalize_game_frame(img)
        sig = _compute_frame_sig(norm)
        if not force and not at_list_bottom and _frames_similar(self.last_sig, sig):
            with self._lock:
                bstate_cur = self.buckets.get(self.active_tab or "") if self.active_tab else None
                if bstate_cur is not None and (
                    bstate_cur.pending_cards
                    or (bstate_cur.last_frame_had_boundary and not bstate_cur.gold_boundary_seen)
                    or (bstate_cur.last_frame_had_bottom and not bstate_cur.at_list_bottom)
                    or (bstate_cur.last_frame_had_mixed and not bstate_cur.mixed_order_detected)
                ):
                    settled_changed = self._confirm_settled_frame(bstate_cur)
                    if settled_changed:
                        return {
                            "processed": True,
                            "changed": True,
                            "valid": True,
                            "settled_confirm": True,
                            "view_type": self.active_view,
                            "bucket": bstate_cur.name,
                            "continuity_broken": bstate_cur.continuity_broken,
                            "continuity_warning": bstate_cur.continuity_warning,
                            "continuity_recovered": bstate_cur.continuity_recovered,
                            "mixed_order_detected": bstate_cur.mixed_order_detected,
                            "order_warning": bstate_cur.order_warning,
                            "status": self.status_snapshot(),
                        }
                self.frames_skipped += 1
            return {"processed": False, "changed": False, "skipped": True}
        self.last_sig = sig
        self.frames_processed += 1

        # 兼容单测中 mock 替换 scan_note_frame（旧 mock 可能不接受 defer_ocr 关键字）
        scan_kw: dict = {
            "view_type": view_type,
            "avatar_matcher": self.avatar_matcher,
            "ocr_engine": self.ocr_engine,
            "known_friends": self.known_friends,
            "tab_override": tab_override,
            "sort_desc": sort_desc,
            "filter_off": filter_off,
        }
        if self.async_ocr:
            scan_kw["defer_ocr"] = True
        try:
            res = scan_note_frame(norm, **scan_kw)
        except TypeError:
            scan_kw.pop("defer_ocr", None)
            res = scan_note_frame(norm, **scan_kw)

        if not res.get("valid"):
            return {"processed": True, "changed": False, "valid": False, "frame_result": res}

        vt = str(res.get("view_type") or "")
        changed = False

        # 详情弹窗单独入 detail_updates，不影响任何列表连续性锁
        if vt == "train_note_detail_view":
            with self._lock:
                self.active_view = vt
                det = res.get("detail_note")
                if isinstance(det, dict):
                    self.detail_updates.append(det)
                    changed = True
                snap = self.status_snapshot()
            return {
                "processed": True,
                "changed": changed,
                "valid": True,
                "view_type": vt,
                "frame_result": res,
                "status": snap,
            }

        bucket = str(res.get("bucket") or "own")
        if bucket not in self.buckets:
            bucket = "own"

        # ── 毫秒级像素滚动位移追踪（Visual Odometry）：仅对实机 4 线布局启用，彻底杜绝骨架伪相关 ──
        is_real_layout = str(res.get("layout_mode") or "") == "real_4line"
        vp_info = _extract_viewport_strip(norm, vt, bucket) if is_real_layout else None
        scroll_dy = 0.0
        scroll_ncc = 0.0
        scroll_mad = 255.0
        pixel_continuous = False

        with self._lock:
            prev_active_tab = self.active_tab
            tab_switched = bool(prev_active_tab is not None and prev_active_tab != bucket)
            if tab_switched and prev_active_tab in self.buckets:
                # 离开已扫完亮绿的旧桶时自动锁绿，防止后续误点切回被游戏重置回顶部的新帧反手打黄
                if self.is_bucket_authoritative(prev_active_tab):
                    self.buckets[prev_active_tab].locked_green = True

            self.active_view = vt
            self.active_tab = bucket
            bstate = self.buckets[bucket]

            # 跨 Tab 重进保护（实机切走再切回同一 Tab 时，游戏会自动把列表重置回最顶部）：
            # 1) 若目标桶已扫完亮绿（locked_green 或 authoritative），锁住既有绿灯成果不再破坏连通性；
            # 2) 若目标桶此前只拍到半拉子未完成（frames_seen > 0 且未亮绿），自动清空旧残帧从顶部干净起跑，彻底杜绝「已在顶部却报断层死锁」！
            if bstate.locked_green or (tab_switched and self.is_bucket_authoritative(bucket)):
                bstate.locked_green = True
                snap_locked = self.status_snapshot()
                return {
                    "processed": True,
                    "changed": bool(tab_switched),
                    "valid": True,
                    "view_type": vt,
                    "bucket": bucket,
                    "bucket_locked_green": True,
                    "continuity_broken": False,
                    "continuity_warning": "",
                    "continuity_recovered": False,
                    "mixed_order_detected": False,
                    "order_warning": "",
                    "scroll_dy": 0.0,
                    "scroll_ncc": 0.0,
                    "pixel_continuous": False,
                    "frame_result": res,
                    "status": snap_locked,
                }
            if tab_switched and bstate.frames_seen > 0 and not self.is_bucket_authoritative(bucket):
                bstate.reset()
                prefix = f"{bucket}:"
                self._ocr_submitted_fps = {t for t in self._ocr_submitted_fps if not t.startswith(prefix)}
                self._stat_ocr_submitted_keys = {t for t in self._stat_ocr_submitted_keys if not t.startswith(prefix)}
                changed = True

            bstate.unmatched_slots_total += int(res.get("unmatched_slots") or 0)

            cards = self._canonicalize_borrow_cards(bstate, res.get("cards") or [])
            # 区分「目标高阶卡（彩+红，或新手首屏金）」与「纯边界低阶卡（<=5阶）」：
            # 仅让有效目标卡参与连通分量维护，彻底杜绝滑到最底纯紫/金卡区或未入库低阶卡漂移时
            # 劈出永无法桥接的幽灵孤立块把高阶池死锁在断层！
            # （特例：若还没见过金卡边界、画面又毫无重叠地突然全变成低阶卡，仍记断层防止跳漏整段红卡）
            cur_all_keys = {_card_session_key(bucket, c) for c in cards}
            cur_keep_keys = {
                _card_session_key(bucket, c)
                for c in cards
                if not c.get("is_stranger_assist")
                and (
                    int(c.get("rank") or 0) >= self.min_rank
                    or int(c.get("rank") or 0) <= 0
                    or (bstate.newbie_gold_mode and int(c.get("rank") or 0) == 5)
                )
            }
            prev_keys = set(bstate.last_frame_keys)
            has_card_overlap = bool(prev_keys and cur_all_keys and (prev_keys & cur_all_keys))

            if vp_info is not None:
                cur_strip, px_per_row, max_cont_dy = vp_info
                if (
                    bstate.last_viewport_strip is not None
                    and bstate.last_viewport_view == vt
                    and bstate.frames_seen > 0
                ):
                    scroll_dy, scroll_ncc, scroll_mad = _estimate_viewport_scroll_dy_ncc(
                        bstate.last_viewport_strip,
                        cur_strip,
                        px_per_row_1080=px_per_row,
                    )
                    # 四重防伪铁锁：
                    # ① RGB_NCC >= 0.82 且 RGB_MAD <= 15.0（实机同块像素滚屏 ~0.88~0.99 / MAD<10；跨屏骨架撞车 ~0.65 / MAD>25）；
                    # ② 位移在视口真实重叠范围内 (|dy| <= max_cont_dy)；
                    # ③ 若完整卡片零重叠，必须存在真实滚动位移 (|dy| >= 60px)，杜绝 dy≈0 原地换页伪桥接！
                    if (
                        scroll_ncc >= 0.82
                        and scroll_mad <= 15.0
                        and abs(scroll_dy) <= max_cont_dy
                        and (has_card_overlap or abs(scroll_dy) >= 60.0)
                    ):
                        pixel_continuous = True
                bstate.last_viewport_strip = cur_strip
                bstate.last_viewport_view = vt
                bstate.last_scroll_dy = scroll_dy
                bstate.last_scroll_ncc = scroll_ncc

            # 决定本帧用于维护连通分量的 key 集合：
            # - 有高阶目标卡时，仅用高阶目标卡（若本帧全为已进入纯低阶边界区的卡，像素连续或已过边界则不再劈新块）
            if cur_keep_keys:
                cur_keys = cur_keep_keys
            elif bstate.gold_boundary_seen or pixel_continuous or has_card_overlap:
                cur_keys = set()
            else:
                cur_keys = cur_all_keys

            # ── 防误杀铁律 ①：物理像素位移追踪 + 卡片重叠连通分量（彻底消除好友/协会 4 个 4 个滑假断层） ──
            was_broken = bstate.continuity_broken
            if bstate.frames_seen > 0 and prev_keys and cur_all_keys and cur_all_keys != prev_keys:
                # 已发生有效滚屏（显然不止一屏），必须立刻清除首帧 single_screen_complete，防止半途退出误核销！
                bstate.single_screen_complete = False
            if cur_keys:
                cluster_keys = (cur_keys | prev_keys) if (pixel_continuous and prev_keys) else cur_keys
                is_broken = self._update_clusters(bstate, cluster_keys)
            else:
                is_broken = bstate.continuity_broken
            if is_broken:
                bstate.continuity_broken = True
                bstate.continuity_recovered = False
                gap_hint = self._describe_continuity_gap(bstate, cards)
                if gap_hint:
                    bstate.continuity_warning = (
                        f"检测到【{self._bucket_label(bucket)}】在 {gap_hint} 之间滑太快出现断层，"
                        "请滚回这两张卡之间微滚桥接；接上前暂不触发核销误删。"
                    )
                else:
                    bstate.continuity_warning = (
                        f"检测到【{self._bucket_label(bucket)}】滑太快出现断层，请往回微滚半行接上；"
                        "接上前暂不触发核销误删。"
                    )
                if not was_broken:
                    changed = True
            else:
                if was_broken:
                    bstate.continuity_broken = False
                    bstate.continuity_warning = ""
                    bstate.continuity_recovered = True
                    changed = True

            # ── 品质降序防呆检测（支持多帧确认 + 切回品质排序后自动自愈） ──
            frame_mixed = bool(sort_desc and filter_off and self._detect_frame_mixed_order(cards, self.min_rank))
            bstate.last_frame_had_mixed = frame_mixed
            if frame_mixed:
                bstate.mixed_order_streak += 1
                bstate.clean_order_streak = 0
                if bstate.mixed_order_streak >= self.mixed_order_confirm_frames:
                    if not bstate.mixed_order_detected:
                        changed = True
                    bstate.mixed_order_detected = True
                    bstate.order_warning = (
                        f"检测到【{self._bucket_label(bucket)}】金卡与红/彩混排，请先点【品质排序(降序)】再滑（当前仅增量不核销）。"
                    )
            else:
                bstate.mixed_order_streak = 0
                if cards:
                    bstate.clean_order_streak += 1
                    if (
                        bstate.mixed_order_detected
                        and self.mixed_order_confirm_frames >= 2
                        and bstate.clean_order_streak >= self.mixed_order_confirm_frames
                    ):
                        bstate.mixed_order_detected = False
                        bstate.order_warning = ""
                        changed = True

            bstate.frames_seen += 1
            if cur_keys:
                bstate.last_frame_keys = cur_keys
            bstate.last_frame_cards = [_clean_card_for_store(c) for c in cards]

            if vt == "formation_train_note_select_view":
                bstate.saw_from_formation = True
            if vt == "friend_main_view_v2":
                bstate.incremental_only_sources = True

            # ── 边界检测多帧防抖：单帧滚屏残影闪现不提前终止，需连续确认或停稳帧确认 ──
            frame_boundary = bool(res.get("reached_gold_boundary") or res.get("reached_low_score_cutoff"))
            bstate.last_frame_had_boundary = frame_boundary
            if frame_boundary:
                bstate.boundary_streak += 1
                if bstate.boundary_streak >= self.boundary_confirm_frames:
                    if not bstate.gold_boundary_seen:
                        changed = True
                    bstate.reached_cutoff = True
                    bstate.gold_boundary_seen = True
            else:
                if not bstate.gold_boundary_seen:
                    bstate.boundary_streak = 0

            # ── 纯新手首屏兜底：若第 1 帧就稳定露出金/低阶卡，说明彩+红不足一屏，顺手收下首屏 5 阶金卡 ──
            has_gold_or_lower = any(1 <= int(c.get("rank") or 0) < self.min_rank for c in cards)
            if (
                self.include_gold_for_newbie
                and has_gold_or_lower
                and (
                    (self.boundary_confirm_frames <= 1 and bstate.frames_seen == 1)
                    or (self.boundary_confirm_frames > 1 and bstate.frames_seen <= 2 and bstate.gold_boundary_seen)
                )
            ):
                bstate.newbie_gold_mode = True

            # ── 彩+红过滤（新手首屏模式额外收 5 阶金卡；运动门禁过滤真残影，绝不误杀静态清晰真卡） ──
            motion_px = abs(scroll_dy) if (pixel_continuous and scroll_ncc >= 0.78) else 0.0
            next_pending: dict[str, dict] = {}
            async_ocr_jobs: list[tuple[str, dict]] = []
            for c in cards:
                if c.get("is_stranger_assist"):
                    bstate.stranger_keys_skipped.add(_card_session_key(bucket, c))
                    continue
                rk = int(c.get("rank") or 0)
                keep = (
                    rk >= self.min_rank
                    or rk <= 0
                    or (bstate.newbie_gold_mode and rk == 5)
                )
                if not keep:
                    continue
                ckey = _card_session_key(bucket, c)
                if (
                    self.debounce_ghost_cards
                    and ckey not in bstate.cards
                    and ckey not in bstate.pending_cards
                    and self._is_suspicious_single_frame_card(c, motion_px=motion_px)
                ):
                    next_pending[ckey] = _clean_card_for_store(c)
                    if c.get("_nick_crop") is not None or c.get("_stat_crops") is not None:
                        async_ocr_jobs.append((ckey, c))
                    continue
                if self._merge_card_into_bucket(bstate, c):
                    changed = True
                if c.get("_nick_crop") is not None or c.get("_stat_crops") is not None:
                    async_ocr_jobs.append((ckey, c))
            bstate.pending_cards = next_pending

            if at_list_bottom:
                bstate.at_list_bottom = True
                changed = True
            else:
                frame_bottom = bool(res.get("frame_at_bottom"))
                bstate.last_frame_had_bottom = frame_bottom
                if frame_bottom and not bstate.continuity_broken and not bstate.mixed_order_detected:
                    bstate.bottom_streak += 1
                    if bstate.bottom_streak >= self.boundary_confirm_frames:
                        if not bstate.at_list_bottom:
                            changed = True
                        bstate.at_list_bottom = True
                elif not bstate.at_list_bottom:
                    bstate.bottom_streak = 0

            cap = int(res.get("full_screen_capacity") or 0)
            clipped_cnt = int(res.get("clipped_slots") or 0)
            unmatched_cnt = int(res.get("unmatched_slots") or 0)
            # 仅借用桶在首帧一屏不满、未滚动且上下无残卡/无漏槽时允许记录 single_screen_complete；
            # own 桶严格要求滑到金卡边界或明确触底，严禁仅因单帧缺卡或半行裁剪绕过核销门禁！
            if (
                bucket in ("friend", "guild")
                and bstate.frames_seen == 1
                and cap > 0
                and 0 < len(cards) < cap
                and clipped_cnt == 0
                and unmatched_cnt == 0
                and vt == "formation_train_note_select_view"
            ):
                bstate.single_screen_complete = True

            cont_broken = bstate.continuity_broken
            cont_warn = bstate.continuity_warning
            cont_rec = bstate.continuity_recovered
            mix_det = bstate.mixed_order_detected
            ord_warn = bstate.order_warning
            snap = self.status_snapshot()

        # 投递慢轨异步 OCR（锁外入队，零阻塞主循环）
        for ckey, c_raw in async_ocr_jobs:
            self._enqueue_async_ocr(bucket, ckey, c_raw)

        return {
            "processed": True,
            "changed": changed,
            "valid": True,
            "view_type": vt,
            "bucket": bucket,
            "continuity_broken": cont_broken,
            "continuity_warning": cont_warn,
            "continuity_recovered": cont_rec,
            "mixed_order_detected": mix_det,
            "order_warning": ord_warn,
            "scroll_dy": scroll_dy,
            "scroll_ncc": scroll_ncc,
            "pixel_continuous": pixel_continuous,
            "frame_result": res,
            "status": snap,
        }

    @staticmethod
    def _bucket_label(bucket: str) -> str:
        return {"own": "我的", "friend": "好友", "guild": "协会"}.get(bucket, bucket)

    @staticmethod
    def _describe_continuity_gap(bstate: _BucketState, cur_cards: list[dict]) -> str:
        """定位连续性断层的具体两张分界卡（如「白神 655」↔「希雅 629」），方便玩家一眼知道滚回哪儿桥接。"""
        if len(bstate.card_clusters) < 2:
            return ""
        lookup: dict[str, dict] = {}
        lookup.update(bstate.pending_cards)
        lookup.update(bstate.cards)
        for c in cur_cards or []:
            lookup[_card_session_key(bstate.name, c)] = c

        spans: list[tuple[tuple[int, int], str, tuple[int, int], str]] = []
        for cl in bstate.card_clusters:
            cl_cards = [lookup[k] for k in cl if k in lookup]
            if not cl_cards:
                continue
            cl_cards.sort(key=lambda x: (int(x.get("rank") or 0), int(x.get("score") or 0)), reverse=True)
            hi = cl_cards[0]
            lo = cl_cards[-1]
            hi_lbl = f"「{hi.get('actor_name') or hi.get('actor_id')} {int(hi.get('score') or 0)}」"
            lo_lbl = f"「{lo.get('actor_name') or lo.get('actor_id')} {int(lo.get('score') or 0)}」"
            spans.append((
                (int(hi.get("rank") or 0), int(hi.get("score") or 0)),
                hi_lbl,
                (int(lo.get("rank") or 0), int(lo.get("score") or 0)),
                lo_lbl,
            ))
        if len(spans) < 2:
            return ""
        spans.sort(key=lambda x: x[0], reverse=True)
        return f"{spans[0][3]} ↔ {spans[1][1]}"

    def is_bucket_authoritative(self, bucket: str) -> bool:
        """
        判断指定桶是否满足完整核销条件：
        - 铁律 ①：任意滚屏断层 (`continuity_broken`) 或顺序混排 (`mixed_order_detected`) 严禁核销；
        - 铁律 ②：开局选笔记页 (`saw_from_formation`) 的 `own` 桶若缺失 `cur_main_actor_id`，
          无法豁免被游戏隐藏的主练角色自身笔记，必须安全降级为增量合入（返回 False）；
        - `own` 桶要求滑到金卡边界（露出 <=5 阶）或明确触底；
        - `friend` / `guild` 桶要求滑到金卡边界、明确触底或首帧一屏收齐（纯好友列表仅增量刷新）。
        """
        bstate = self.buckets.get(bucket)
        if bstate is None or not bstate.cards:
            return False
        if bstate.continuity_broken or bstate.mixed_order_detected:
            return False
        if bucket == "own":
            if bstate.saw_from_formation and not self.cur_main_actor_id:
                return False
            return bool(bstate.reached_cutoff or bstate.gold_boundary_seen or bstate.at_list_bottom)
        if bstate.incremental_only_sources and not bstate.saw_from_formation:
            return False
        return bool(
            bstate.reached_cutoff
            or bstate.gold_boundary_seen
            or bstate.at_list_bottom
            or bstate.single_screen_complete
        )

    @property
    def continuity_broken(self) -> bool:
        return any(b.continuity_broken for b in self.buckets.values())

    @property
    def mixed_order_detected(self) -> bool:
        return any(b.mixed_order_detected for b in self.buckets.values())

    def get_three_lights_status(self) -> dict:
        """返回 `[我的 / 好友 / 协会]` 三颗独立状态灯（绿/黄/灰）摘要。"""
        with self._lock:
            lights: dict[str, dict] = {}
            for bname in ("own", "friend", "guild"):
                bs = self.buckets[bname]
                auth = self.is_bucket_authoritative(bname)
                tc = bs.tier_counts()
                if auth:
                    light = "green"
                    state_text = "已扫完(彩+红)" if not bs.newbie_gold_mode else "已扫完(含首屏金)"
                elif bs.mixed_order_detected:
                    light = "yellow"
                    state_text = "请切品质排序"
                elif bs.continuity_broken:
                    light = "yellow"
                    state_text = "断层·往回微滚"
                elif bname == "own" and bs.saw_from_formation and not self.cur_main_actor_id and bs.cards:
                    light = "yellow"
                    state_text = "缺主练角色ID(仅增量)"
                elif bs.cards:
                    light = "yellow"
                    state_text = "跟拍中"
                else:
                    light = "gray"
                    state_text = "未扫描"
                lights[bname] = {
                    "bucket": bname,
                    "label": self._bucket_label(bname),
                    "light": light,
                    "state_text": state_text,
                    "count": len(bs.cards),
                    "rainbow_count": tc["rainbow"],
                    "red_count": tc["red"],
                    "gold_count": tc["gold"],
                    "frames_seen": bs.frames_seen,
                    "authoritative_sweep": auth,
                    "gold_boundary_seen": bs.gold_boundary_seen,
                    "newbie_gold_mode": bs.newbie_gold_mode,
                    "continuity_broken": bs.continuity_broken,
                    "continuity_warning": bs.continuity_warning,
                    "continuity_recovered": bs.continuity_recovered,
                    "mixed_order_detected": bs.mixed_order_detected,
                    "order_warning": bs.order_warning,
                    "unmatched_slots": bs.unmatched_slots_total,
                    "stranger_skipped_count": len(bs.stranger_keys_skipped),
                    "committed": bs.committed,
                }
            return lights

    def total_tier_counts(self) -> dict[str, int]:
        with self._lock:
            out = {"rainbow": 0, "red": 0, "gold": 0, "other": 0}
            for bs in self.buckets.values():
                tc = bs.tier_counts()
                for k in out:
                    out[k] += tc[k]
            return out

    def snapshot_bucket_cards(self, bucket: str) -> list[dict]:
        """线程安全地返回指定桶内所有卡片浅拷贝列表（剥离私有字段，供 Dashboard 状态轮询并发读取）。"""
        with self._lock:
            bs = self.buckets.get(bucket)
            if bs is None:
                return []
            return [_clean_card_for_store(c) for c in bs.cards.values()]

    def status_snapshot(self) -> dict:
        with self._lock:
            tc = self.total_tier_counts()
            order_warn = ""
            for bs in self.buckets.values():
                if bs.order_warning:
                    order_warn = bs.order_warning
                    break
            return {
                "active_view": self.active_view,
                "active_tab": self.active_tab,
                "cur_main_actor_id": self.cur_main_actor_id,
                "min_rank": self.min_rank,
                "frames_processed": self.frames_processed,
                "frames_skipped": self.frames_skipped,
                "continuity_broken": self.continuity_broken,
                "mixed_order_detected": self.mixed_order_detected,
                "order_warning": order_warn,
                "detail_updates_count": len(self.detail_updates),
                "three_lights": self.get_three_lights_status(),
                "counts": {k: len(v.cards) for k, v in self.buckets.items()},
                "tier_counts": tc,
                "rainbow_count": tc["rainbow"],
                "red_count": tc["red"],
                "gold_count": tc["gold"],
                "pending_ocr_count": int(self._ocr_queue.unfinished_tasks) if self.async_ocr else 0,
                "unmatched_slots_total": sum(int(v.unmatched_slots_total) for v in self.buckets.values()),
            }

    def commit_to_pool(
        self,
        *,
        pool_file: Optional[str] = None,
        sweep_date: Optional[str] = None,
        buckets: Optional[Iterable[str]] = None,
    ) -> dict:
        """
        将各桶跟拍结果与详情弹窗词条按三层真值融合规则独立提交至 `note_advisor.merge_visual_note_scan()`：
        - 提交前自动排空后台异步 OCR 队列，保障好友/协会真名完整落盘；
        - 严格独立提交 own / friend / guild 桶（铁律 ③）；
        - 在开局选笔记页扫到的 own 桶自动传入 `exempt_actor_ids=[cur_main_actor_id]`（铁律 ②）；
        - 任意断层或混排桶强制 `authoritative_sweep=False`（铁律 ①）；
        - 核销仅作用于 `rank >= min_rank`（默认彩+红），严格豁免已有过渡金卡；
        - 传入 `sweep_date` 保障跨日 2 次宽限软归档（铁律 ④）。
        """
        import note_advisor

        # 排空后台慢轨异步 OCR，确保写入前好友/协会真名与全三桶正面属性/上限完整回填落盘
        self.flush_async_ocr(timeout=10.0)

        target_buckets = list(buckets) if buckets is not None else ["own", "friend", "guild"]
        use_date = sweep_date or self.sweep_date
        per_bucket_res: dict[str, dict] = {}
        any_committed = False

        with self._lock:
            for bname in target_buckets:
                bstate = self.buckets.get(bname)
                if bstate is None:
                    continue
                cards = [_clean_card_for_store(c) for c in bstate.cards.values()]
                dets = list(self.detail_updates) if bname == "own" else []
                if not cards and not dets:
                    continue

                auth = self.is_bucket_authoritative(bname)
                exempt_ids: list[int] = []
                # 防误杀铁律 ②：开局选笔记会自动隐藏主练角色自己的笔记，核销时铁律豁免！
                if bname == "own" and bstate.saw_from_formation and self.cur_main_actor_id:
                    exempt_ids = [int(self.cur_main_actor_id)]

                res = note_advisor.merge_visual_note_scan(
                    cards,
                    bucket=bname,
                    detail_updates=dets,
                    authoritative_sweep=auth,
                    continuity_broken=bool(bstate.continuity_broken or bstate.mixed_order_detected),
                    exempt_actor_ids=exempt_ids,
                    low_score_cutoff=LOW_SCORE_CUTOFF,
                    min_sweep_rank=self.min_rank,
                    sweep_date=use_date,
                    pool_file=pool_file,
                )
                per_bucket_res[bname] = res
                if res.get("ok"):
                    any_committed = True
                    if auth:
                        bstate.committed = True

            # 若仅有详情弹窗更新且 own 未在目标桶中，仍融合详情
            if self.detail_updates and "own" not in per_bucket_res:
                res_det = note_advisor.merge_visual_note_scan(
                    [],
                    bucket="own",
                    detail_updates=list(self.detail_updates),
                    authoritative_sweep=False,
                    continuity_broken=False,
                    min_sweep_rank=self.min_rank,
                    sweep_date=use_date,
                    pool_file=pool_file,
                )
                per_bucket_res["detail"] = res_det
                if res_det.get("ok"):
                    any_committed = True

            return {
                "ok": any_committed,
                "buckets": per_bucket_res,
                "three_lights": self.get_three_lights_status(),
                "tier_counts": self.total_tier_counts(),
            }


def scan_single_note_image_and_commit(
    img,
    *,
    view_type: str = "auto",
    cur_main_actor_id: Optional[int] = None,
    known_friends: Optional[Iterable[str]] = None,
    authoritative_sweep: Optional[bool] = None,
    commit: bool = True,
    pool_file: Optional[str] = None,
    sweep_date: Optional[str] = None,
    ocr_engine: Optional[LocalOcrEngine] = None,
    avatar_matcher: Optional[CharacterAvatarMatcher] = None,
) -> dict:
    """单帧快捷识别与入库入口（供作战室 Ctrl+V 贴图与 CLI 复用）。"""
    sess = NoteVisualScanSession(
        avatar_matcher=avatar_matcher,
        ocr_engine=ocr_engine,
        cur_main_actor_id=cur_main_actor_id,
        known_friends=known_friends,
        sweep_date=sweep_date,
    )
    feed = sess.feed_image(img, view_type=view_type, force=True)
    if not feed.get("valid"):
        return {
            "ok": False,
            "error": "未在画面中识别到《篮球少女》笔记卡片或详情内容，请确认截图为游戏笔记界面。",
            "status": sess.status_snapshot(),
        }

    bucket = feed.get("bucket")
    if bucket in sess.buckets:
        if authoritative_sweep is True:
            sess.buckets[bucket].at_list_bottom = True
        elif authoritative_sweep is False:
            sess.buckets[bucket].reached_cutoff = False
            sess.buckets[bucket].at_list_bottom = False
            sess.buckets[bucket].single_screen_complete = False

    merge_res = (
        sess.commit_to_pool(pool_file=pool_file, sweep_date=sweep_date)
        if commit
        else {"ok": True, "dry_run": True}
    )
    return {
        "ok": True,
        "view_type": feed.get("view_type"),
        "bucket": bucket,
        "frame": feed.get("frame_result"),
        "status": sess.status_snapshot(),
        "merge": merge_res,
    }


def _is_linux_live_coach_hud_running() -> bool:
    """检测本机是否已有常驻 live_coach.py HUD 在运行（若有则直接由常驻 HUD 渲染跟拍胶囊，避免重影）。"""
    if sys.platform == "win32":
        return False
    try:
        import subprocess

        out = subprocess.run(
            ["pgrep", "-f", "src/live_coach.py"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=0.5,
        )
        return out.returncode == 0 and bool(out.stdout.strip())
    except Exception:
        return False


def _query_linux_game_rect_cli() -> Optional[tuple[int, int, int, int]]:
    try:
        import subprocess

        out = subprocess.check_output(
            ["xwininfo", "-name", "篮球少女：飞跃巅峰"],
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=0.35,
        )
        if "IsViewable" not in out:
            return None
        mx = re.search(r"Absolute upper-left X:\s+(-?\d+)", out)
        my = re.search(r"Absolute upper-left Y:\s+(-?\d+)", out)
        mw = re.search(r"Width:\s+(\d+)", out)
        mh = re.search(r"Height:\s+(\d+)", out)
        if mx and my and mw and mh:
            return (int(mx.group(1)), int(my.group(1)), int(mw.group(1)), int(mh.group(1)))
    except Exception:
        pass
    return None


def _build_cli_hud_payload(
    sess: NoteVisualScanSession,
    *,
    active: bool,
    phase_state: str,
    phase_hint: str,
) -> dict:
    snap = sess.status_snapshot()
    tc = snap.get("tier_counts") or {}
    return {
        "kind": "note",
        "active": bool(active),
        "phase_state": phase_state,
        "phase_hint": phase_hint,
        "active_view": str(snap.get("active_view") or ""),
        "active_tab": str(snap.get("active_tab") or ""),
        "total_cards": sum(int(v or 0) for v in (snap.get("counts") or {}).values()),
        "rainbow_count": int(tc.get("rainbow") or 0),
        "red_count": int(tc.get("red") or 0),
        "gold_count": int(tc.get("gold") or 0),
        "continuity_broken": bool(snap.get("continuity_broken")),
        "mixed_order_detected": bool(snap.get("mixed_order_detected")),
        "three_lights": snap.get("three_lights") or {},
    }


def run_live_note_scan_cli(
    *,
    view_type: str = "auto",
    interval_sec: float = 0.15,
    max_duration_sec: float = 150.0,
    commit: bool = True,
    use_overlay: bool = True,
    pool_file: Optional[str] = None,
    cur_main_actor_id: Optional[int] = None,
) -> dict:
    """
    Linux/跨平台 CLI 高频连续跟拍入口（默认只录 7阶彩 + 6阶红，露金卡自动完工；新手首屏顺手收金卡）：
    - 实时发布状态至 hud_badges，常驻 HUD 在跑时自动于游戏顶部浮出穿透进度条；
    - Linux 未开常驻 HUD 且有 GTK3 桌面环境时，自动拉起 1 枚轻量独立穿透胶囊跟窗提示，完工 2.4 秒后零残影退出。
    """
    import signal
    import threading
    import hud_badges
    import note_advisor

    known_friends: list[str] = []
    try:
        pool = note_advisor.load_note_pool(pool_file)
        fset: set[str] = set()
        for nb in (pool.get("borrowed_notes") or {}).values():
            fr = str((nb or {}).get("friend") or "").strip()
            if fr and not fr.startswith("v_nick_"):
                fset.add(fr)
        known_friends = sorted(fset)
    except Exception:
        pass

    sess = NoteVisualScanSession(
        cur_main_actor_id=cur_main_actor_id,
        known_friends=known_friends,
        boundary_confirm_frames=2,
        mixed_order_confirm_frames=2,
        debounce_ghost_cards=True,
        async_ocr=True,
    )
    poll = max(0.10, min(2.0, float(interval_sec or 0.15)))
    deadline = time.time() + max(15.0, float(max_duration_sec or 150.0))
    stop_evt = threading.Event()
    result_box: dict = {"ok": False, "auto_stopped": False, "merge": None}

    print("📷 已开启笔记高频跟拍（只录彩+红，新手首屏顺手收金卡）")
    print("👉 请切回游戏打开「笔记背包」或「选笔记三栏」，先点【品质排序(降序)】，往下滑到露出 5 阶金卡即自动完工（随时 Ctrl+C 停止并保存）")

    hud_badges.publish_live_scan_hud_state(
        _build_cli_hud_payload(
            sess,
            active=True,
            phase_state="scanning",
            phase_hint="请切回游戏点【品质排序(降序)】下滑至露金卡自动停",
        )
    )

    def _format_cli_line() -> str:
        snap = sess.status_snapshot()
        tc = snap.get("tier_counts") or {}
        rb, rd, gd = int(tc.get("rainbow") or 0), int(tc.get("red") or 0), int(tc.get("gold") or 0)
        tier_s = f"彩{rb} 红{rd}" + (f" 金{gd}" if gd > 0 else "")
        lights = snap.get("three_lights") or {}
        lparts = []
        for bk, lb in (("own", "我"), ("friend", "友"), ("guild", "协")):
            info = lights.get(bk) or {}
            dot = "🟢" if info.get("light") == "green" else ("🟡" if info.get("light") == "yellow" else "⚪")
            lparts.append(f"{lb}{dot}{int(info.get('count') or 0)}")
        if snap.get("mixed_order_detected"):
            st_txt = "⚠️ 请先点【品质排序(降序)】再滑"
        elif snap.get("continuity_broken"):
            st_txt = "⚠️ 滑太快漏行！请往回微滚半行接上"
        elif rb + rd + gd == 0:
            st_txt = "等待切回游戏笔记页…"
        else:
            st_txt = "✓衔接正常（露金卡自动停）"
        return f"\r[跟拍] {tier_s} | {' '.join(lparts)} | 帧:{snap['frames_processed']} | {st_txt}   "

    def _scan_loop() -> None:
        last_pub = time.monotonic()
        last_line = ""
        auto_stopped = False
        while not stop_evt.is_set():
            t_loop = time.monotonic()
            if time.time() >= deadline:
                auto_stopped = True
                break
            try:
                img = capture_game_frame()
                need_pub = (time.monotonic() - last_pub) >= 1.2
                if img is not None:
                    feed = sess.feed_image(img, view_type=view_type)
                    if feed.get("changed") or feed.get("continuity_broken") or feed.get("mixed_order_detected") or need_pub:
                        ph = "warn" if (sess.continuity_broken or sess.mixed_order_detected) else "scanning"
                        hud_badges.publish_live_scan_hud_state(
                            _build_cli_hud_payload(sess, active=True, phase_state=ph, phase_hint="")
                        )
                        last_pub = time.monotonic()
                    if (
                        sess.active_view == "train_note_main_view_v2"
                        and sess.is_bucket_authoritative("own")
                        and len(sess.buckets["own"].cards) >= 1
                    ):
                        auto_stopped = True
                        break
                    if (
                        sess.active_view == "formation_train_note_select_view"
                        and all(sess.is_bucket_authoritative(b) for b in ("own", "friend", "guild"))
                    ):
                        auto_stopped = True
                        break
                elif need_pub:
                    hud_badges.publish_live_scan_hud_state(
                        _build_cli_hud_payload(sess, active=True, phase_state="waiting", phase_hint="未检测到游戏窗口")
                    )
                    last_pub = time.monotonic()
            except Exception:
                pass
            ln = _format_cli_line()
            if ln != last_line:
                sys.stdout.write(ln)
                sys.stdout.flush()
                last_line = ln
            sleep_left = max(0.03, poll - (time.monotonic() - t_loop))
            stop_evt.wait(sleep_left)

        sys.stdout.write("\n")
        sys.stdout.flush()
        has_data = any(len(b.cards) > 0 for b in sess.buckets.values()) or bool(sess.detail_updates)
        merge_res = None
        if commit and has_data:
            merge_res = sess.commit_to_pool(pool_file=pool_file)
        elif has_data:
            sess.flush_async_ocr(timeout=5.0)
            merge_res = {"ok": True, "dry_run": True}
        sess.close()

        done_phase = "done" if has_data else "idle"
        hud_badges.publish_live_scan_hud_state(
            _build_cli_hud_payload(sess, active=False, phase_state=done_phase, phase_hint="跟拍完成"),
            ttl_sec=2.6 if has_data else 0.2,
        )
        result_box["ok"] = bool(has_data)
        result_box["auto_stopped"] = auto_stopped
        result_box["merge"] = merge_res
        result_box["status"] = sess.status_snapshot()
        stop_evt.set()

    need_standalone_gtk = (
        use_overlay
        and sys.platform != "win32"
        and bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))
        and not _is_linux_live_coach_hud_running()
    )

    if need_standalone_gtk:
        try:
            import gi

            gi.require_version("Gtk", "3.0")
            gi.require_version("Pango", "1.0")
            from gi.repository import Gdk, GLib, Gtk, Pango
            import cairo
            import live_coach

            gdk_disp = Gdk.Display.get_default()
            pill = live_coach.BadgePillWindow(Gtk, Gdk, cairo, Pango, gdk_disp)
            last_rect: list = [None]
            last_sig: list = [None]
            last_rect_ts: list = [0.0]
            done_at: list = [0.0]

            def _on_sigint(_sig, _frame):
                stop_evt.set()

            old_sig = signal.signal(signal.SIGINT, _on_sigint)
            worker = threading.Thread(target=_scan_loop, name="cli-note-live-scan", daemon=True)
            worker.start()

            def _tick_overlay() -> bool:
                now = time.time()
                if stop_evt.is_set() and not worker.is_alive():
                    if done_at[0] <= 0.0:
                        done_at[0] = now
                    # 完工亮绿停留 2.2s 让玩家在游戏内看清结果后再零残影退出
                    if (now - done_at[0]) >= (2.2 if result_box.get("ok") else 0.1):
                        pill.destroy_cleanly()
                        Gtk.main_quit()
                        return False
                scan_state = hud_badges.read_active_live_scan_hud_state(now=now)
                if not scan_state:
                    pill.hide_pill()
                    return True
                if last_rect[0] is None or (now - last_rect_ts[0]) >= 1.2:
                    last_rect_ts[0] = now
                    r = _query_linux_game_rect_cli()
                    if r:
                        last_rect[0] = r
                rect = last_rect[0]
                if not rect:
                    return True
                specs = hud_badges.build_live_scan_badge_specs(scan_state)
                if specs:
                    sp = specs[0]
                    sig = (rect, sp.get("style"), sp.get("left"), sp.get("right"), scan_state.get("phase_state"))
                    if sig != last_sig[0] or not pill._visible:
                        pill.show_at(
                            markup=sp.get("markup", ""),
                            rect=rect,
                            rx=sp.get("rx", 0.5),
                            ry=sp.get("ry", 0.056),
                            anchor=sp.get("anchor", "center"),
                            style_key=sp.get("style", "second"),
                            left_markup=sp.get("left", ""),
                            right_markup=sp.get("right", ""),
                            with_tail=False,
                            font_scale=1.0,
                        )
                        last_sig[0] = sig
                return True

            GLib.timeout_add(140, _tick_overlay)
            try:
                Gtk.main()
            finally:
                signal.signal(signal.SIGINT, old_sig)
                worker.join(timeout=2.0)
        except Exception:
            need_standalone_gtk = False

    if not need_standalone_gtk:
        try:
            _scan_loop()
        except KeyboardInterrupt:
            stop_evt.set()
            sys.stdout.write("\n")
            has_data = any(len(b.cards) > 0 for b in sess.buckets.values()) or bool(sess.detail_updates)
            merge_res = sess.commit_to_pool(pool_file=pool_file) if (commit and has_data) else None
            hud_badges.publish_live_scan_hud_state(
                _build_cli_hud_payload(sess, active=False, phase_state="done" if has_data else "idle", phase_hint="已停止"),
                ttl_sec=2.0 if has_data else 0.1,
            )
            result_box.update({"ok": bool(has_data), "merge": merge_res, "status": sess.status_snapshot()})

    snap = result_box.get("status") or sess.status_snapshot()
    tc = snap.get("tier_counts") or {}
    print(
        f"✅ 跟拍结束 | 彩 {tc.get('rainbow', 0)} · 红 {tc.get('red', 0)}"
        + (f" · 金 {tc.get('gold', 0)}" if tc.get("gold", 0) else "")
        + f" | 我的 {snap['counts'].get('own', 0)} / 好友 {snap['counts'].get('friend', 0)} / 协会 {snap['counts'].get('guild', 0)}"
    )
    if result_box.get("merge"):
        print("💾 入库结果:", json.dumps(result_box["merge"], ensure_ascii=False))
    return result_box


def main():
    parser = argparse.ArgumentParser(description="LQSNCoach P1-B 纯 Pillow 笔记全三池识别工具（100% 纯只读）")
    parser.add_argument("--image", help="从本地游戏笔记截图识别")
    parser.add_argument("--capture", action="store_true", help="抓取当前《篮球少女》游戏窗口一帧识别")
    parser.add_argument("--live", action="store_true", help="开启高频实时连续跟拍（只录彩+红，露金卡自动完工，并在游戏顶部弹出实时进度 HUD）")
    parser.add_argument("--interval", type=float, default=0.15, help="--live 抓帧周期秒数（默认 0.15s）")
    parser.add_argument("--max-sec", type=float, default=150.0, help="--live 最长跟拍秒数（默认 150s）")
    parser.add_argument("--dry-run", action="store_true", help="--live 仅识别展示，不写入 note_pool.json")
    parser.add_argument("--no-overlay", action="store_true", help="--live 不在游戏顶部弹出独立 GTK 进度条")
    parser.add_argument("--view", default="auto", help="指定画面类型（auto / train_note_main_view_v2 / formation_train_note_select_view / train_note_detail_view / friend_main_view_v2）")
    parser.add_argument("--commit", action="store_true", help="单帧模式下将识别结果按三层真值规则融合写入 data/note_pool.json")
    args = parser.parse_args()

    if args.live:
        res = run_live_note_scan_cli(
            view_type=args.view,
            interval_sec=args.interval,
            max_duration_sec=args.max_sec,
            commit=not args.dry_run,
            use_overlay=not args.no_overlay,
        )
        sys.exit(0 if res.get("ok") else 1)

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
    out = scan_single_note_image_and_commit(im, view_type=args.view, commit=args.commit)
    dt_ms = (time.perf_counter() - t0) * 1000.0
    print(f"⏱️ 识别耗时: {dt_ms:.1f} ms | ok={out.get('ok')} | view={out.get('view_type')}")
    if not out.get("ok"):
        print("❌", out.get("error"))
        sys.exit(1)
    cards = (out.get("frame") or {}).get("cards") or []
    print(f"📘 识别笔记: {len(cards)} 张 | 三灯状态: {json.dumps(out['status']['three_lights'], ensure_ascii=False)}")
    for c in cards:
        fr = f" [借:{c['friend']}]" if c.get("friend") else ""
        print(f"   • {c['actor_name']}({c['actor_id']}){fr} {c['score']}分 ({c['rank']}阶) [conf={c.get('confidence', 0):.3f}]")
    if args.commit:
        print("💾 融合结果:", json.dumps(out.get("merge"), ensure_ascii=False))


if __name__ == "__main__":
    main()
