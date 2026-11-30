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

from equip_visual_scanner import _DIGIT_BITMAPS_12X16, _match_digit_12x16
from local_ocr import (
    LocalOcrEngine,
    clean_ocr_text,
    compute_nickname_strip_fingerprint,
    get_default_ocr_engine,
    is_nickname_fingerprint,
    match_known_nickname,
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
REAL_HIST_MATCH_MIN_GAP = 0.012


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
            # 过滤纯白纸底与彩框高饱和黄绿青放射背景
            if v > 0.92 and s < 0.14:
                continue
            if v > 0.85 and s > 0.35 and (42.0 <= h_deg <= 215.0):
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
        # actor_id -> list of (source_tag, active_indices, rgb_unit_vec, luma_unit_vec)
        self.templates: dict[int, list[tuple[str, list[int], list[float], list[float]]]] = {}
        # actor_id -> (head_top_hist, jersey_bot_hist) from official portrait_head_*.png
        self.color_hist_templates: dict[int, tuple[list[float], list[float]]] = {}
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
                        self.chars_by_id[int(c["id"])] = c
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
                            self.color_hist_templates[aid] = (h_top, h_bot)
                except Exception:
                    continue

        # 2. 兼容加载 card_avatars/<id>_*.png（实机半身像补充模板）
        if os.path.isdir(self.card_avatars_dir):
            for p in sorted(glob.glob(os.path.join(self.card_avatars_dir, "*.png"))):
                m = re.match(r"(\d+)(?:_(.+))?\.png$", os.path.basename(p))
                if not m:
                    continue
                aid = int(m.group(1))
                if aid not in self.chars_by_id and m.group(2):
                    self.chars_by_id[aid] = {"id": aid, "short_name": m.group(2)}
                try:
                    with Image.open(p) as im:
                        w, h = im.size
                        crop = im.crop((int(w * 0.08), int(h * 0.06), int(w * 0.88), int(h * 0.78)))
                        self._add_template(aid, "card_avatar", crop, use_alpha_mask=False)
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
        使用「头部发色 + 球衣领口色」分区 HSV 直方图匹配实机正脸半身立绘（全服全员通用）。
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
        best_score, best_aid = -1.0, 0
        second_score = -1.0
        for aid, (t_top, t_bot) in self.color_hist_templates.items():
            if c_bot is not None:
                sc = 0.65 * _bhattacharyya_sim(c_top, t_top) + 0.35 * _bhattacharyya_sim(c_bot, t_bot)
            else:
                sc = _bhattacharyya_sim(c_top, t_top)
            if sc > best_score:
                second_score = best_score
                best_score, best_aid = sc, aid
            elif sc > second_score:
                second_score = sc

        gap = best_score - max(second_score, 0.0)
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
        if gray_flag:
            av_crop = card_img.crop((int(bw * 0.06), int(bh * 0.06), int(bw * 0.44), int(bh * 0.46)))
            return self.match(av_crop, is_gray=True, min_score=0.42, min_gap=0.015)
        top_crop = card_img.crop((int(bw * 0.09), int(bh * 0.08), int(bw * 0.39), int(bh * 0.34)))
        bot_crop = card_img.crop((int(bw * 0.09), int(bh * 0.35), int(bw * 0.41), int(bh * 0.48)))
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
    - 游戏内 5 阶金框可达 376+ 分、6 阶红框可达 510~590+ 分也可低至 302 分，7 阶彩实机可低至 500 左右（甚至 450+）；
    - 检测到明确单色外框 (2~6) 时优先信任 border_rank（仅当 >=600 分才兜底判 7 阶彩，绝不把 510~599 分的 6 阶红强行改写为 7 阶彩）；
    - 检测到 7 阶彩框（已要求 3 色相+高饱和+无单一主色垄断）时信任 7 阶彩（仅拦截 <400 分的极端误触）。
    """
    sc = int(score or 0)
    br = int(border_rank or 0)
    if sc >= 600:
        return 7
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
    """
    w, h = img.size
    x0 = max(0, min(w - 1, int(x0)))
    x1 = max(x0 + 1, min(w, int(x1)))
    y_min = max(2, min(h - 3, int(y_min)))
    y_max = max(y_min + 1, min(h - 2, int(y_max)))
    px = img.load()
    span_w = x1 - x0
    step_x = 2 if span_w >= 400 else 1
    xs = list(range(x0, x1, step_x))
    if not xs:
        return []
    req_run_samples = max(14, int(round((min_run_px if min_run_px > 0 else span_w * min_dark_ratio * 0.5) / float(step_x))))

    line_ys: list[int] = []
    for y in range(y_min, y_max):
        cur_run = 0
        best_run = 0
        gap_allow = 0
        for x in xs:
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
            line_ys.append(y)

    if len(line_ys) < 4:
        return []

    # 聚类紧邻像素行（仅合并 1px 相邻粗线，绝不跨过 2px 中间线隙）
    bands: list[int] = []
    prev = -999
    for y in line_ys:
        if y - prev > 1:
            bands.append(y)
        prev = y

    rows: list[tuple[int, int, int, int]] = []
    n = len(bands)
    i = 0
    while i <= n - 4:
        y1 = bands[i]
        matched: Optional[tuple[int, int, int, int]] = None
        # 允许少量干扰细线插在中间，在后续最多 6 条线内匹配精确四元组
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
                    if min_box_h <= hbox <= max_box_h and abs(d1 - d2) <= max(4, int(round(hbox * 0.09))):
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


def _scan_real_note_card(
    img,
    bx0: int,
    bw: int,
    y1: int,
    y4: int,
    avatar_matcher: CharacterAvatarMatcher,
) -> Optional[dict]:
    """
    使用实机卡片自带的 `stat_box` 宽度 bw 与高度 (y4-y1) 统一反算外卡、头像与底栏评分区：
    一套几何通杀 6 列笔记库、开局选笔记「我的」3 列、以及「好友/协会」2 列大卡左半边！
    """
    w, h = img.size
    hbox = max(16, int(y4 - y1))
    cw = int(round(1.070 * bw))
    ch = int(round(1.186 * bw))
    lx = int(round(bx0 - 0.032 * bw))
    ty = int(round(y1 - 0.587 * bw))
    rx = lx + cw
    by = ty + ch
    if lx < 0 or ty < 0 or rx > w or by > h or cw < 48 or ch < 56:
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

    return {
        "actor_id": av_match["actor_id"],
        "actor_name": av_match["actor_name"],
        "score": int(score),
        "rank": int(rank),
        "border_rank": int(border_rank),
        "stat_ids": [],
        "cap_ids": [],
        "position_sticker": "",
        "borrowed_today": is_gray,
        "confidence": av_match["confidence"],
        "gap": av_match["gap"],
        "precision_layer": "visual_front",
        "source": "visual_front",
    }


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
    is_gray = detect_card_borrowed_gray(card_img)

    # 头像区（左上）
    av_box = (int(bw * 0.06), int(bh * 0.08), int(bw * 0.56), int(bh * 0.64))
    av_match = avatar_matcher.match(card_img.crop(av_box), is_gray=is_gray)
    if not av_match:
        return None

    # 评分区（右上）
    sc_box = (int(bw * 0.55), int(bh * 0.10), int(bw * 0.96), int(bh * 0.44))
    score = read_score_number(card_img.crop(sc_box))
    if score is None:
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
        expected_w = REAL_BAG_BOX_W_1080 * sx
        for r_idx, (y1, _y2, _y3, y4) in enumerate(bag_rows):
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
                c = _scan_real_note_card(norm, bx0, bw, y1, y4, am)
                if c:
                    c["row"] = r_idx
                    c["col"] = c_idx
                    c["bucket"] = "own"
                    cards.append(c)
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
        if cards:
            return {
                "valid": True,
                "view_type": "train_note_main_view_v2",
                "bucket": "own",
                "cards": cards,
                "min_score": min_score,
                "reached_gold_boundary": reached_cutoff,
                "reached_low_score_cutoff": reached_cutoff,
                "sort_desc": bool(sort_desc),
                "filter_off": bool(filter_off),
                "full_screen_capacity": 12,
                "layout_mode": "real_4line",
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
) -> dict:
    """
    入口 2：`formation_train_note_select_view`（开局选笔记右上「我的 / 好友 / 协会」三栏）。
    - 0ms 检测 3 枚胶囊亮蓝激活态锁定当前 Tab（原生支持 Unity Match-Height 右锚定宽屏与标准 16:9）；
    - 严格只扫右侧列表区（实机 x1920 >= 1220），100% 屏蔽左侧已选槽位！
    - 实机优先走 4 线自适应扫描（我的=3 列网格；好友/协会=2 列租借大白卡，左半标准卡 + 右下纯白黑字昵称条）。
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
                int(round(160.0 * sy)),
                int(round(750.0 * sy)),
                min_box_h=48.0 * sy,
                max_box_h=78.0 * sy,
                min_run_px=REAL_FORM_OWN_BOX_W_1080 * sx * 0.50,
            )
            if own_rows:
                cards_real: list[dict] = []
                min_score_real = 0
                reached_cutoff_real = False
                expected_w = REAL_FORM_OWN_BOX_W_1080 * sx
                for r_idx, (y1, _y2, _y3, y4) in enumerate(own_rows):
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
                        c = _scan_real_note_card(norm, bx0, bw, y1, y4, am)
                        if c:
                            c["row"] = r_idx
                            c["col"] = c_idx
                            c["bucket"] = "own"
                            cards_real.append(c)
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
                    return {
                        "valid": True,
                        "view_type": "formation_train_note_select_view",
                        "tab": active_tab,
                        "bucket": active_tab,
                        "cards": cards_real,
                        "min_score": min_score_real,
                        "reached_gold_boundary": reached_cutoff_real,
                        "reached_low_score_cutoff": reached_cutoff_real,
                        "sort_desc": bool(sort_desc),
                        "filter_off": bool(filter_off),
                        "full_screen_capacity": 6,
                        "left_slots_masked": True,
                        "layout_mode": "real_4line",
                    }
        else:
            fr_rows = _detect_real_stat_box_rows(
                norm,
                right_x0,
                right_x1,
                int(round(160.0 * sy)),
                int(round(760.0 * sy)),
                min_box_h=38.0 * sy,
                max_box_h=64.0 * sy,
                min_run_px=REAL_FORM_BORROW_BOX_W_1080 * sx * 0.50,
            )
            if fr_rows:
                cards_real = []
                min_score_real = 0
                reached_cutoff_real = False
                expected_w = REAL_FORM_BORROW_BOX_W_1080 * sx
                for r_idx, (y1, _y2, _y3, y4) in enumerate(fr_rows):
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
                        c = _scan_real_note_card(norm, bx0, bw, y1, y4, am)
                        if not c:
                            continue
                        # 实机租借大白卡右半边下方为纯白底黑字好友昵称条（严格避开上方圆形好友个人头像）
                        nx0 = min(w - 4, int(round(bx1 + bw * 0.08)))
                        nx1 = min(w, int(round(bx1 + bw * 1.12)))
                        ny0 = max(0, int(round(y1 + (y4 - y1) * 0.62)))
                        ny1 = min(h, int(round(y4 + (y4 - y1) * 0.56)))
                        nick_crop = norm.crop((nx0, ny0, nx1, ny1)) if (nx1 - nx0 >= 20 and ny1 - ny0 >= 12) else None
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
                        })
                        cards_real.append(c)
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
                    return {
                        "valid": True,
                        "view_type": "formation_train_note_select_view",
                        "tab": active_tab,
                        "bucket": active_tab,
                        "cards": cards_real,
                        "min_score": min_score_real,
                        "reached_gold_boundary": reached_cutoff_real,
                        "reached_low_score_cutoff": reached_cutoff_real,
                        "sort_desc": bool(sort_desc),
                        "filter_off": bool(filter_off),
                        "full_screen_capacity": 4,
                        "left_slots_masked": True,
                        "layout_mode": "real_4line",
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

        score = read_score_number(card_crop.crop((int(cw * 0.46), int(ch * 0.08), int(cw * 0.96), int(ch * 0.50))))
        if score is None:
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
            )
        if vt == "train_note_main_view_v2":
            return scan_note_bag_frame(
                target_img,
                avatar_matcher=am,
                ocr_engine=ocr,
                sort_desc=sort_desc,
                filter_off=filter_off,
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

        res_bag = scan_note_bag_frame(target_img, avatar_matcher=am, ocr_engine=ocr, sort_desc=sort_desc, filter_off=filter_off)
        if res_bag.get("valid"):
            return res_bag

        res_fr = scan_friend_list_frame(target_img, avatar_matcher=am, ocr_engine=ocr, known_friends=known_friends)
        if res_fr.get("valid"):
            return res_fr

        return {"valid": False, "view_type": "unknown", "cards": []}

    res_main = _scan_one_img(norm)
    if res_main.get("valid"):
        return res_main

    # 兼容无黑边宽屏自适应（如 2560×1372 / 3440×1440）：依次尝试右锚定与居中 16:9 视口
    w, h = norm.size
    w16 = int(round(h * 16.0 / 9.0))
    if w > int(w16 * 1.015) and w16 >= 320:
        cx = (w - w16) // 2
        for x0 in (w - w16, cx):
            if 0 <= x0 and x0 + w16 <= w:
                alt = _scan_one_img(norm.crop((x0, 0, x0 + w16, h)))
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
        self.newbie_gold_mode: bool = False
        self.mixed_order_detected: bool = False
        self.order_warning: str = ""
        self.at_list_bottom: bool = False
        self.single_screen_complete: bool = False
        self.saw_from_formation: bool = False
        self.incremental_only_sources: bool = False
        self.committed: bool = False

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
        self.newbie_gold_mode = False
        self.mixed_order_detected = False
        self.order_warning = ""
        self.at_list_bottom = False
        self.single_screen_complete = False
        self.saw_from_formation = False
        self.incremental_only_sources = False
        self.committed = False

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
    ):
        self.avatar_matcher = avatar_matcher or get_default_avatar_matcher()
        self.ocr_engine = ocr_engine or get_default_ocr_engine()
        self.cur_main_actor_id: Optional[int] = int(cur_main_actor_id) if cur_main_actor_id else None
        self.known_friends: list[str] = [str(x).strip() for x in (known_friends or ()) if str(x).strip()]
        self.sweep_date: Optional[str] = sweep_date
        self.min_rank: int = max(1, int(min_rank or MIN_KEEP_RANK))
        self.include_gold_for_newbie: bool = bool(include_gold_for_newbie)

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

    def set_main_actor(self, actor_id: Optional[int]) -> None:
        self.cur_main_actor_id = int(actor_id) if actor_id else None

    def reset_bucket(self, bucket: str) -> None:
        if bucket in self.buckets:
            self.buckets[bucket].reset()

    def _merge_card_into_bucket(self, bstate: _BucketState, card: dict) -> bool:
        key = _card_session_key(bstate.name, card)
        prev = bstate.cards.get(key)
        if prev is None:
            bstate.cards[key] = dict(card)
            return True
        changed = False
        if float(card.get("confidence") or 0.0) > float(prev.get("confidence") or 0.0):
            prev["confidence"] = card["confidence"]
        if card.get("borrowed_today") and not prev.get("borrowed_today"):
            prev["borrowed_today"] = True
            changed = True
        if card.get("position_sticker") and not prev.get("position_sticker"):
            prev["position_sticker"] = card["position_sticker"]
            changed = True
        for k_list in ("stat_ids", "cap_ids"):
            merged_ids = list(dict.fromkeys([*(prev.get(k_list) or []), *(card.get(k_list) or [])]))
            if merged_ids != (prev.get(k_list) or []):
                prev[k_list] = merged_ids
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
            self.frames_skipped += 1
            return {"processed": False, "changed": False, "skipped": True}
        self.last_sig = sig
        self.frames_processed += 1

        res = scan_note_frame(
            norm,
            view_type=view_type,
            avatar_matcher=self.avatar_matcher,
            ocr_engine=self.ocr_engine,
            known_friends=self.known_friends,
            tab_override=tab_override,
            sort_desc=sort_desc,
            filter_off=filter_off,
        )
        if not res.get("valid"):
            return {"processed": True, "changed": False, "valid": False, "frame_result": res}

        vt = str(res.get("view_type") or "")
        self.active_view = vt
        changed = False

        # 详情弹窗单独入 detail_updates，不影响任何列表连续性锁
        if vt == "train_note_detail_view":
            det = res.get("detail_note")
            if isinstance(det, dict):
                self.detail_updates.append(det)
                changed = True
            return {
                "processed": True,
                "changed": changed,
                "valid": True,
                "view_type": vt,
                "frame_result": res,
                "status": self.status_snapshot(),
            }

        bucket = str(res.get("bucket") or "own")
        if bucket not in self.buckets:
            bucket = "own"
        self.active_tab = bucket
        bstate = self.buckets[bucket]
        cards = res.get("cards") or []
        cur_keys = {_card_session_key(bucket, c) for c in cards}

        # ── 防误杀铁律 ①：重叠连续性锁 + 连通分量自愈（Overlap Continuity Guard） ──
        prev_keys = set(bstate.last_frame_keys)
        was_broken = bstate.continuity_broken
        if bstate.frames_seen > 0 and prev_keys and cur_keys and cur_keys != prev_keys:
            # 已发生有效滚屏（显然不止一屏），必须立刻清除首帧 single_screen_complete，防止半途退出误核销！
            bstate.single_screen_complete = False
        is_broken = self._update_clusters(bstate, cur_keys)
        if is_broken:
            bstate.continuity_broken = True
            bstate.continuity_recovered = False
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

        # ── 品质降序防呆检测 ──
        if sort_desc and filter_off and self._detect_frame_mixed_order(cards, self.min_rank):
            bstate.mixed_order_detected = True
            bstate.order_warning = (
                f"检测到【{self._bucket_label(bucket)}】金卡与红/彩混排，请先点【品质排序(降序)】再滑（当前仅增量不核销）。"
            )
            changed = True

        bstate.frames_seen += 1
        if cur_keys:
            bstate.last_frame_keys = cur_keys

        if vt == "formation_train_note_select_view":
            bstate.saw_from_formation = True
        if vt == "friend_main_view_v2":
            bstate.incremental_only_sources = True

        # ── 纯新手首屏兜底：若第 1 帧就已经露出金/低阶卡，说明彩+红不足一屏，顺手收下首屏 5 阶金卡 ──
        has_gold_or_lower = any(1 <= int(c.get("rank") or 0) < self.min_rank for c in cards)
        if bstate.frames_seen == 1 and self.include_gold_for_newbie and has_gold_or_lower:
            bstate.newbie_gold_mode = True

        # ── 彩+红过滤（新手首屏模式额外收 5 阶金卡） ──
        for c in cards:
            rk = int(c.get("rank") or 0)
            keep = (
                rk >= self.min_rank
                or rk <= 0
                or (bstate.newbie_gold_mode and rk == 5)
            )
            if keep and self._merge_card_into_bucket(bstate, c):
                changed = True

        if res.get("reached_gold_boundary") or res.get("reached_low_score_cutoff"):
            bstate.reached_cutoff = True
            bstate.gold_boundary_seen = True
            changed = True
        if at_list_bottom:
            bstate.at_list_bottom = True
            changed = True

        cap = int(res.get("full_screen_capacity") or 0)
        # 仅借用桶在首帧一屏不满且未滚动时允许记录 single_screen_complete；
        # own 桶严格要求滑到金卡边界或明确触底，严禁仅因单帧缺卡绕过核销门禁！
        if (
            bucket in ("friend", "guild")
            and bstate.frames_seen == 1
            and cap > 0
            and 0 < len(cards) < cap
            and vt == "formation_train_note_select_view"
        ):
            bstate.single_screen_complete = True

        return {
            "processed": True,
            "changed": changed,
            "valid": True,
            "view_type": vt,
            "bucket": bucket,
            "continuity_broken": bstate.continuity_broken,
            "continuity_warning": bstate.continuity_warning,
            "continuity_recovered": bstate.continuity_recovered,
            "mixed_order_detected": bstate.mixed_order_detected,
            "order_warning": bstate.order_warning,
            "frame_result": res,
            "status": self.status_snapshot(),
        }

    @staticmethod
    def _bucket_label(bucket: str) -> str:
        return {"own": "我的", "friend": "好友", "guild": "协会"}.get(bucket, bucket)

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
                "committed": bs.committed,
            }
        return lights

    def total_tier_counts(self) -> dict[str, int]:
        out = {"rainbow": 0, "red": 0, "gold": 0, "other": 0}
        for bs in self.buckets.values():
            tc = bs.tier_counts()
            for k in out:
                out[k] += tc[k]
        return out

    def status_snapshot(self) -> dict:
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
        - 严格独立提交 own / friend / guild 桶（铁律 ③）；
        - 在开局选笔记页扫到的 own 桶自动传入 `exempt_actor_ids=[cur_main_actor_id]`（铁律 ②）；
        - 任意断层或混排桶强制 `authoritative_sweep=False`（铁律 ①）；
        - 核销仅作用于 `rank >= min_rank`（默认彩+红），严格豁免已有过渡金卡；
        - 传入 `sweep_date` 保障跨日 2 次宽限软归档（铁律 ④）。
        """
        import note_advisor

        target_buckets = list(buckets) if buckets is not None else ["own", "friend", "guild"]
        use_date = sweep_date or self.sweep_date
        per_bucket_res: dict[str, dict] = {}
        any_committed = False

        for bname in target_buckets:
            bstate = self.buckets.get(bname)
            if bstate is None:
                continue
            cards = list(bstate.cards.values())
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
            merge_res = {"ok": True, "dry_run": True}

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
