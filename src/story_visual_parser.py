#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
story_visual_parser.py — 剧情事件选项白底胶囊按需 OCR 解析与双端自学习模块（100% 纯只读零常驻开销）

定位与安全红线：
- 严格纯只读视觉解析：零进程注入、零内存读取、零 Hook DLL、零模拟点击；
- 零常驻后台轮询：仅当状态机进入剧情选择节点 (`in_story_choice=True`) 且事件未知/缺分支/属于可随球星卡升级变动的
  `100xxx` 球星卡训练事件时，按需触发单次抓帧 + 按钮底部白底效果胶囊闭集文法解析；
- 优雅降级：若 OCR 不可用、画面尚在淡入动画/被遮挡、或任一选项包含未建模特殊效果，静默返回 `ok=False`，
  HUD 自动回退既有查库/文字提示，绝不向按钮乱贴假角标。

架构约束：
- 严守公开仓 DAG 与 `rt1` 壳零新增依赖（仅用标准库 + PIL + 既有 `local_ocr` / `screen_capture` / `visual_primitives` / `coach_catalogs` / `game_constants`）。
"""

from __future__ import annotations

import os
import re
import sys
import threading
import time
from typing import Any, Callable, Optional

try:
    from PIL import Image
except Exception:  # pragma: no cover
    Image = None  # type: ignore

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

import coach_catalogs
import game_constants
import local_ocr as locr
import screen_capture
import visual_primitives

# 100% 走固定专属模板/无标准胶囊数值的剧情事件（无需触发按需胶囊 OCR）
_STORY_OCR_SKIP_SHARED_KINDS = frozenset({
    "camp_r10",
    "wish_r36",
    "skill_event",
    "blizzard_skill_event",
    "char_wish",
    "train_fail",
})

_STORY_OCR_SKIP_EVENT_IDS = frozenset({
    70,
    71,
    400105,
    5100005,
    5200094,
    6101001,
    6101002,
    6101003,
    6101004,
    6101005,
    6101006,
})

# 六维属性标准名与 OCR 常见形近错字容错映射（复用 note_card_parser 实测表）
_STAT_OCR_ALIASES: dict[int, tuple[str, ...]] = {
    101: ("投射", "投时", "投财", "投付", "役射", "设射"),
    102: ("弹跳", "强跳", "单跳", "弹挑", "弹桃"),
    103: ("防守", "防寸", "防宇", "防手", "仿守"),
    104: ("体能", "休能", "体熊", "体态", "件能"),
    105: ("运控", "远控", "运空", "运拉", "这控"),
    106: ("意识", "意只", "意设", "音识", "意词"),
}

_CN_NUM_MAP: dict[str, int] = {
    "一": 1,
    "二": 2,
    "两": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
}

# 含概率/技能/状态/特殊机制的未建模关键词：一旦出现在胶囊里，拒绝硬套纯数值文法防误算
_UNMODELED_KEYWORDS: tuple[str, ...] = (
    "概率",
    "几率",
    "可能",
    "随机获得",
    "随机事件",
    "随机技能",
    "技能",
    "技巧",
    "心情",
    "干劲",
    "状态",
    "器材",
    "粉丝",
    "人气",
    "熟练度",
    "特质",
    "词条",
    "天赋",
    "额外",
    "倍率",
    "翻倍",
    "折扣",
    "扭蛋",
    "商店",
    "比赛",
    "训练",
    "回合",
    "恢复全部",
    "全部恢复",
)

# 按钮布局检测与白底胶囊归一化坐标（基于 normalize_game_frame 后的 16:9 游戏画面）
_HORIZ_TWO_PILL_ROIS: dict[str, tuple[float, float, float, float]] = {
    "1": (0.220, 0.858, 0.485, 0.928),
    "2": (0.515, 0.858, 0.780, 0.928),
}

_HORIZ_THREE_PILL_ROIS: dict[str, tuple[float, float, float, float]] = {
    "1": (0.095, 0.858, 0.345, 0.928),
    "2": (0.375, 0.858, 0.625, 0.928),
    "3": (0.655, 0.858, 0.905, 0.928),
}

_VERT_TWO_CENTERS: dict[str, float] = {
    "1": 0.400,
    "2": 0.531,
}

_VERT_THREE_CENTERS: dict[str, float] = {
    "1": 0.338,
    "2": 0.466,
    "3": 0.594,
}

# 胶囊文法正则（按从长/从严到短依次匹配并剔除已匹配跨度）
_STAT_NAME_GROUP = "|".join(game_constants.STAT_NAMES[k] for k in (101, 102, 103, 104, 105, 106))
_STAT_NAME_TO_ID_STR: dict[str, str] = {
    game_constants.STAT_NAMES[k]: str(k) for k in (101, 102, 103, 104, 105, 106)
}

_RE_MAX_PS = re.compile(r"(?:精力上限|最大精力)\s*([+-]\s*\d+)")
_RE_PS_SIGNED = re.compile(r"精力(?!上限)\s*([+-]\s*\d+)")
_RE_PS_VERB = re.compile(r"(恢复|增加|提升|提高|消耗|扣除|减少)\s*精力(?!上限)\s*(\d+)")
_RE_RAND_MAX_PROP = re.compile(
    r"随机(?:([1-6一二两三四五六])项)?(?:属性)?上限\s*([+-]\s*\d+)"
)
_RE_ALL_MAX_PROP = re.compile(r"全(?:部)?(?:属性)?上限\s*([+-]\s*\d+)")
_RE_SINGLE_MAX_PROP = re.compile(
    rf"({_STAT_NAME_GROUP})(?:属性)?上限\s*([+-]\s*\d+)"
)
_RE_RAND_PROP = re.compile(
    r"随机(?:([1-6一二两三四五六])项)?属性(?!上限)\s*([+-]\s*\d+)"
)
_RE_ALL_PROP = re.compile(r"全(?:部)?属性(?!上限)\s*([+-]\s*\d+)")
_RE_SINGLE_PROP = re.compile(
    rf"({_STAT_NAME_GROUP})(?:属性)?(?!上限)\s*([+-]\s*\d+)"
)
_RE_COINS = re.compile(r"(?:金币|资金|零花钱)\s*([+-]\s*\d+)")
_RE_CJK_CHARS = re.compile(r"[\u4e00-\u9fff]")


def _parse_signed_int(raw: str) -> int:
    return int(re.sub(r"\s+", "", str(raw or "0")))


def _parse_cn_or_digit_count(raw: Optional[str]) -> int:
    if not raw:
        return 1
    s = str(raw).strip()
    if s.isdigit():
        return max(1, min(6, int(s)))
    return _CN_NUM_MAP.get(s, 1)


def normalize_story_pill_text(raw_text: str) -> str:
    """规范化按钮白底胶囊 OCR 文本：折叠中文伪空格、统一全角符号、纠偏已知 OCR 形近错字。"""
    s = locr.collapse_cjk_ocr_spaces(str(raw_text or ""))
    # 全角数字与正负号转半角
    trans = str.maketrans("＋－﹣—０１２３４５６７８９：", "+---0123456789:")
    s = s.translate(trans)
    s = re.sub(r"[\r\n\t]+", " ", s)
    # 常见 OCR 形近字纠偏
    for sid, aliases in _STAT_OCR_ALIASES.items():
        canonical = game_constants.STAT_NAMES[sid]
        for alias in aliases[1:]:
            if alias in s:
                s = s.replace(alias, canonical)
    for bad, good in (
        ("精刀", "精力"),
        ("精カ", "精力"),
        ("情力", "精力"),
        ("上跟", "上限"),
        ("上眼", "上限"),
        ("上阴", "上限"),
        ("随札", "随机"),
        ("随肌", "随机"),
        ("属牲", "属性"),
        ("金市", "金币"),
    ):
        if bad in s:
            s = s.replace(bad, good)
    # 折叠运算符附近的多余空格（保留独立效果间空格）
    s = re.sub(r"\s*([+-])\s*(\d+)", r"\1\2", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def parse_story_pill_text(raw_text: str) -> dict[str, Any]:
    """
    将单个选项按钮底部的白底效果胶囊文本解析为 `evaluate_story_event` 原生可读的 branch 字典。
    - 严格闭集守门：出现概率/技能/未建模关键词或残留 >=3 个未识别汉字时返回 `ok=False`，绝不强算假 EV。
    """
    clean = normalize_story_pill_text(raw_text)
    if not clean:
        return {"ok": False, "reason": "empty", "raw_text": str(raw_text or ""), "clean_text": "", "branch": None}

    for kw in _UNMODELED_KEYWORDS:
        if kw in clean:
            return {
                "ok": False,
                "reason": f"unmodeled_keyword:{kw}",
                "raw_text": str(raw_text or ""),
                "clean_text": clean,
                "branch": None,
            }

    work = clean
    ps = 0
    max_ps = 0
    coins = 0
    props: dict[str, int] = {}
    max_props: dict[str, int] = {}
    random_prop = 0
    random_prop_count = 1
    random_max_prop = 0
    matched_any = False

    def _consume(pattern: re.Pattern, handler: Callable[[re.Match], None]) -> None:
        nonlocal work, matched_any
        spans: list[tuple[int, int]] = []
        for m in pattern.finditer(work):
            handler(m)
            spans.append(m.span())
            matched_any = True
        if spans:
            pieces = []
            last = 0
            for a, b in spans:
                pieces.append(work[last:a])
                pieces.append(" ")
                last = b
            pieces.append(work[last:])
            work = "".join(pieces)

    def _on_max_ps(m: re.Match) -> None:
        nonlocal max_ps
        max_ps += _parse_signed_int(m.group(1))

    def _on_ps_signed(m: re.Match) -> None:
        nonlocal ps
        ps += _parse_signed_int(m.group(1))

    def _on_ps_verb(m: re.Match) -> None:
        nonlocal ps
        verb = m.group(1)
        val = int(m.group(2))
        if verb in ("消耗", "扣除", "减少"):
            ps -= val
        else:
            ps += val

    def _on_rand_max_prop(m: re.Match) -> None:
        nonlocal random_max_prop
        cnt = _parse_cn_or_digit_count(m.group(1))
        val = _parse_signed_int(m.group(2))
        # 当前引擎 random_max_prop 为单项期望，若胶囊写随机 N 项上限+V 按线性期望折算
        random_max_prop += val * cnt

    def _on_all_max_prop(m: re.Match) -> None:
        val = _parse_signed_int(m.group(1))
        for k in ("101", "102", "103", "104", "105", "106"):
            max_props[k] = max_props.get(k, 0) + val

    def _on_single_max_prop(m: re.Match) -> None:
        sid = _STAT_NAME_TO_ID_STR[m.group(1)]
        val = _parse_signed_int(m.group(2))
        max_props[sid] = max_props.get(sid, 0) + val

    def _on_rand_prop(m: re.Match) -> None:
        nonlocal random_prop, random_prop_count
        cnt = _parse_cn_or_digit_count(m.group(1))
        val = _parse_signed_int(m.group(2))
        if random_prop == 0:
            random_prop = val
            random_prop_count = cnt
        elif cnt == random_prop_count:
            random_prop += val
        else:
            # 多次出现不同项数时折算为等效单次随机
            random_prop = random_prop * random_prop_count + val * cnt
            random_prop_count = 1

    def _on_all_prop(m: re.Match) -> None:
        val = _parse_signed_int(m.group(1))
        for k in ("101", "102", "103", "104", "105", "106"):
            props[k] = props.get(k, 0) + val

    def _on_single_prop(m: re.Match) -> None:
        sid = _STAT_NAME_TO_ID_STR[m.group(1)]
        val = _parse_signed_int(m.group(2))
        props[sid] = props.get(sid, 0) + val

    def _on_coins(m: re.Match) -> None:
        nonlocal coins
        coins += _parse_signed_int(m.group(1))

    # 匹配顺序：先上限/复合，再普通单项
    _consume(_RE_MAX_PS, _on_max_ps)
    _consume(_RE_PS_SIGNED, _on_ps_signed)
    _consume(_RE_PS_VERB, _on_ps_verb)
    _consume(_RE_RAND_MAX_PROP, _on_rand_max_prop)
    _consume(_RE_ALL_MAX_PROP, _on_all_max_prop)
    _consume(_RE_SINGLE_MAX_PROP, _on_single_max_prop)
    _consume(_RE_RAND_PROP, _on_rand_prop)
    _consume(_RE_ALL_PROP, _on_all_prop)
    _consume(_RE_SINGLE_PROP, _on_single_prop)
    _consume(_RE_COINS, _on_coins)

    if not matched_any:
        return {
            "ok": False,
            "reason": "no_effect_matched",
            "raw_text": str(raw_text or ""),
            "clean_text": clean,
            "branch": None,
        }

    # 去除零值键
    props = {k: v for k, v in props.items() if v != 0}
    max_props = {k: v for k, v in max_props.items() if v != 0}

    # 合理数值边界校验（防把年份/编号误当属性数值）
    if (
        abs(ps) > 150
        or abs(max_ps) > 60
        or abs(coins) > 600
        or abs(random_prop) > 200
        or abs(random_max_prop) > 200
        or any(abs(v) > 200 for v in props.values())
        or any(abs(v) > 200 for v in max_props.values())
    ):
        return {
            "ok": False,
            "reason": "out_of_range",
            "raw_text": str(raw_text or ""),
            "clean_text": clean,
            "branch": None,
        }

    # 未识别汉字残余检查：若剩余 >= 3 个汉字（排除常见连接词“并/且/与/和/或/各/点/项”），视为含未建模附加效果
    leftover_cjk = [ch for ch in _RE_CJK_CHARS.findall(work) if ch not in "并且与和或各点项的"]
    if len(leftover_cjk) >= 3:
        return {
            "ok": False,
            "reason": f"unmodeled_leftover:{''.join(leftover_cjk[:6])}",
            "raw_text": str(raw_text or ""),
            "clean_text": clean,
            "branch": None,
        }

    if not (ps or max_ps or coins or props or max_props or random_prop or random_max_prop):
        return {
            "ok": False,
            "reason": "zero_effect",
            "raw_text": str(raw_text or ""),
            "clean_text": clean,
            "branch": None,
        }

    branch: dict[str, Any] = {
        "count": 0,
        "effect_id": None,
        "ps": ps,
        "coins": coins,
        "props": props,
        "max_props": max_props,
        "label": clean,
        "source": "ocr",
    }
    if max_ps:
        branch["max_ps"] = max_ps
    if random_prop:
        branch["random_prop"] = random_prop
        if random_prop_count > 1:
            branch["random_prop_count"] = random_prop_count
    if random_max_prop:
        branch["random_max_prop"] = random_max_prop

    return {
        "ok": True,
        "reason": "ok",
        "raw_text": str(raw_text or ""),
        "clean_text": clean,
        "branch": branch,
    }


def _box_color_ratios(rgb_img: Any, rel_box: tuple[float, float, float, float]) -> tuple[float, float]:
    """统计归一化矩形框内的『黄按钮像素占比』与『白底胶囊像素占比』（快速降采样）。"""
    w, h = rgb_img.size
    x0 = max(0, min(w - 1, int(round(w * rel_box[0]))))
    y0 = max(0, min(h - 1, int(round(h * rel_box[1]))))
    x1 = max(x0 + 1, min(w, int(round(w * rel_box[2]))))
    y1 = max(y0 + 1, min(h, int(round(h * rel_box[3]))))
    crop = rgb_img.crop((x0, y0, x1, y1))
    cw, ch = crop.size
    if cw > 96 or ch > 48:
        crop = crop.resize((min(96, max(8, cw)), min(48, max(8, ch))))
    pix = visual_primitives.img_pixels(crop)
    n = len(pix)
    if n <= 0:
        return 0.0, 0.0
    y_cnt = 0
    w_cnt = 0
    for px in pix:
        r, g, b = int(px[0]), int(px[1]), int(px[2])
        if r >= 185 and g >= 140 and b <= 125 and (r - b) >= 75:
            y_cnt += 1
        elif r >= 220 and g >= 220 and b >= 215 and (max(r, g, b) - min(r, g, b)) <= 32:
            w_cnt += 1
    return y_cnt / n, w_cnt / n


def detect_story_layout_and_rois(
    norm_img: Any,
) -> tuple[str, dict[str, tuple[float, float, float, float]], dict[str, Any]]:
    """
    基于黄按钮 + 白底胶囊视觉特征自动识别剧情选项排布：
    - 优先判定底部横排 3 选 / 2 选（以中央 rx=0.50 间隙是否有黄按钮精准区分 2 vs 3）；
    - 未命中横排时，自动探测中部竖排 3 选 / 2 选长条按钮。
    """
    rgb = norm_img.convert("RGB")
    diag: dict[str, Any] = {}

    # 1. 底部横排按钮探测（实机 16:9：2 选按钮宽约 0.28，中缝位于 0.492..0.508，且 0.10..0.18 / 0.82..0.90 全暗；
    #    3 选按钮居中于 0.220/0.500/0.780，0.48..0.52 与 0.10..0.18 / 0.82..0.90 均亮黄）
    gap_y, gap_w = _box_color_ratios(rgb, (0.492, 0.81, 0.508, 0.92))
    fl_y, fl_w = _box_color_ratios(rgb, (0.10, 0.81, 0.18, 0.92))
    fr_y, fr_w = _box_color_ratios(rgb, (0.82, 0.81, 0.90, 0.92))
    l2_y, l2_w = _box_color_ratios(rgb, (0.22, 0.81, 0.47, 0.92))
    r2_y, r2_w = _box_color_ratios(rgb, (0.53, 0.81, 0.78, 0.92))
    diag["horiz"] = {
        "gap": (round(gap_y, 3), round(gap_w, 3)),
        "fl": (round(fl_y, 3), round(fl_w, 3)),
        "fr": (round(fr_y, 3), round(fr_w, 3)),
        "l2": (round(l2_y, 3), round(l2_w, 3)),
        "r2": (round(r2_y, 3), round(r2_w, 3)),
    }

    if gap_y >= 0.20 and fl_y >= 0.20 and fr_y >= 0.20:
        # 校验三颗白底胶囊都存在
        pill_ws = [
            _box_color_ratios(rgb, roi)[1] for roi in _HORIZ_THREE_PILL_ROIS.values()
        ]
        diag["pill_white"] = [round(x, 3) for x in pill_ws]
        if all(pw >= 0.16 for pw in pill_ws):
            return "three_options", dict(_HORIZ_THREE_PILL_ROIS), diag

    if gap_y < 0.12 and fl_y < 0.12 and fr_y < 0.12 and l2_y >= 0.25 and r2_y >= 0.25:
        pill_ws = [
            _box_color_ratios(rgb, roi)[1] for roi in _HORIZ_TWO_PILL_ROIS.values()
        ]
        diag["pill_white"] = [round(x, 3) for x in pill_ws]
        if all(pw >= 0.16 for pw in pill_ws):
            return "two_options", dict(_HORIZ_TWO_PILL_ROIS), diag

    # 2. 中部竖排按钮探测（3 选优先于 2 选，避免把 3 选误判成 2 选）
    v3_scores = [
        _box_color_ratios(rgb, (0.31, cy - 0.036, 0.69, cy + 0.036))
        for cy in _VERT_THREE_CENTERS.values()
    ]
    diag["v3"] = [(round(a, 3), round(b, 3)) for a, b in v3_scores]
    if all((y >= 0.18 or w >= 0.28) for y, w in v3_scores):
        rois = {
            k: (0.29, cy - 0.004, 0.71, cy + 0.044) for k, cy in _VERT_THREE_CENTERS.items()
        }
        return "vertical_three_options", rois, diag

    v2_scores = [
        _box_color_ratios(rgb, (0.31, cy - 0.036, 0.69, cy + 0.036))
        for cy in _VERT_TWO_CENTERS.values()
    ]
    diag["v2"] = [(round(a, 3), round(b, 3)) for a, b in v2_scores]
    if all((y >= 0.18 or w >= 0.28) for y, w in v2_scores):
        rois = {
            k: (0.29, cy - 0.004, 0.71, cy + 0.044) for k, cy in _VERT_TWO_CENTERS.items()
        }
        return "vertical_two_options", rois, diag

    return "", {}, diag


def _prepare_story_pill_crop_for_ocr(crop: Any) -> Any:
    """白底效果胶囊 OCR 预处理：紧裁纯白内盒、涂白高饱和图标/边框杂色并留白边，降低 WinRT 误识（如 +10 -> +70）。"""
    if crop is None or Image is None:
        return crop
    try:
        rgb = crop.convert("RGB")
        cw, ch = rgb.size
        if cw < 24 or ch < 10:
            return crop
        px = rgb.load()
        # 1) 定位纯白胶囊内盒纵向范围（剥离上方按钮大标题下沿与底部黄边框）
        white_rows: list[int] = []
        for y in range(ch):
            w_cnt = 0
            for x in range(cw):
                r, g, b = px[x, y]
                if r >= 225 and g >= 225 and b >= 225:
                    w_cnt += 1
            if w_cnt >= cw * 0.40:
                white_rows.append(y)
        if len(white_rows) < 8:
            return crop
        y0 = min(white_rows)
        y1 = max(white_rows)
        # 若检测到明显上下非白边框，各内缩 1px 避开半透明抗锯齿边缘
        if y0 > 0 and (y1 - y0) >= 12:
            y0 += 1
        if y1 < ch - 1 and (y1 - y0) >= 12:
            y1 -= 1

        # 2) 定位纯白胶囊内盒横向范围
        row_h = max(1, y1 - y0 + 1)
        white_cols: list[int] = []
        for x in range(cw):
            w_cnt = 0
            for y in range(y0, y1 + 1):
                r, g, b = px[x, y]
                if r >= 225 and g >= 225 and b >= 225:
                    w_cnt += 1
            if w_cnt >= row_h * 0.45:
                white_cols.append(x)
        if len(white_cols) < 20:
            return crop
        x0 = min(white_cols)
        x1 = max(white_cols)
        if x0 > 0 and (x1 - x0) >= 30:
            x0 += 1
        if x1 < cw - 1 and (x1 - x0) >= 30:
            x1 -= 1

        inner = rgb.crop((x0, y0, x1 + 1, y1 + 1))
        iw, ih = inner.size
        ipx = inner.load()
        # 3) 涂白高饱和彩色像素（黄闪电⚡、金币图标、边缘黄框），保留低饱和深灰/黑色正文
        for y in range(ih):
            for x in range(iw):
                r, g, b = ipx[x, y]
                sat = max(r, g, b) - min(r, g, b)
                if sat >= 45:
                    ipx[x, y] = (255, 255, 255)

        pad = 8
        out = Image.new("RGB", (iw + pad * 2, ih + pad * 2), (255, 255, 255))
        out.paste(inner, (pad, pad))
        return out
    except Exception:
        return crop


def _build_story_pill_binary_upscale(crop: Any) -> Any:
    """生成 2x 放大高对比灰度二值图，用于无置信度 OCR 后端（如 WinRT）的可疑大数值二次复核。"""
    if crop is None or Image is None:
        return crop
    try:
        gray = crop.convert("L")
        gw, gh = gray.size
        if gw < 16 or gh < 8:
            return crop
        resample = getattr(getattr(Image, "Resampling", Image), "BICUBIC", getattr(Image, "BICUBIC", 3))
        big = gray.resize((gw * 2, gh * 2), resample=resample)
        bw = big.point(lambda v: 0 if v < 175 else 255)
        return bw.convert("RGB")
    except Exception:
        return crop


def _call_ocr_single_line(eng: Any, crop: Any) -> Any:
    """优先以 single_line=True 调用 OCR，并兼容仅接收单参数的测试 stub。"""
    try:
        return eng.recognize_text(crop, single_line=True)
    except TypeError:
        return eng.recognize_text(crop)


_KNOWN_HIGH_PS_STORY_IDS: frozenset[str] = frozenset({"70", "71", "5100005"})


def _is_known_high_ps_story_id(ev_id: Any) -> bool:
    eid_s = str(ev_id or "").strip()
    if not eid_s:
        return False
    if eid_s in _KNOWN_HIGH_PS_STORY_IDS:
        return True
    # 雪原薪火之灯熟练度里程碑事件（6101002/04/06 等，可达 +40/+70 精力）
    if eid_s.isdigit() and 6101000 <= int(eid_s) <= 6101099:
        return True
    return False


def is_plausible_story_ocr_branch(
    ev_id: Any,
    branch: Any,
    *,
    state: Optional[dict] = None,
) -> tuple[bool, str]:
    """校验单条剧情 OCR 分支的数值合理性，拦截常见数字错识（如球星卡 100xxx 的 精力+10 -> +70）。"""
    if not isinstance(branch, dict):
        return False, "invalid_branch"
    ps = int(branch.get("ps", 0) or 0)
    if abs(ps) > 150:
        return False, f"ps_out_of_range:{ps}"
    if is_scalable_player_card_story(ev_id, state=state):
        # 全库 77 条 100xxx 球星卡事件（126 分支）实证 ps 严格在 {0, 10}；
        # 安全留足上界 30，坚决拦下 +70 这类 WinRT 1->7 误识。
        if abs(ps) > 30:
            return False, f"implausible_player_card_ps:{ps}"
    return True, "ok"


def parse_story_choice_frame(
    frame_img: Any,
    *,
    ocr_engine: Optional[locr.LocalOcrEngine] = None,
    min_confidence: float = 0.65,
    ev_id: str = "",
    state: Optional[dict] = None,
) -> dict[str, Any]:
    """
    从单帧剧情选项截图中自动检测按钮排布、裁切每颗按钮的白底效果胶囊并解析为结构化分支字典。
    - 仅当所有已检测选项全部高置信解析成功时返回 `ok=True`，确保零误贴假角标。
    """
    t0 = time.monotonic()
    if frame_img is None or Image is None:
        return {
            "ok": False,
            "reason": "no_frame",
            "layout_key": "",
            "branches": {},
            "options_debug": [],
            "elapsed_ms": 0.0,
        }

    norm = screen_capture.normalize_game_frame(frame_img)
    w, h = norm.size
    if w < 320 or h < 180:
        return {
            "ok": False,
            "reason": "frame_too_small",
            "layout_key": "",
            "branches": {},
            "options_debug": [],
            "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 1),
        }

    layout_key, pill_rois, layout_diag = detect_story_layout_and_rois(norm)
    if not layout_key or not pill_rois:
        return {
            "ok": False,
            "reason": "no_story_buttons_detected",
            "layout_key": "",
            "branches": {},
            "options_debug": [],
            "layout_diag": layout_diag,
            "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 1),
        }

    eng = ocr_engine or locr.get_default_ocr_engine()
    branches: dict[str, dict[str, Any]] = {}
    options_debug: list[dict[str, Any]] = []
    all_ok = True
    first_fail_reason = ""

    for b_idx in sorted(pill_rois.keys(), key=lambda x: int(x)):
        rx0, ry0, rx1, ry1 = pill_rois[b_idx]
        box = (
            max(0, int(round(w * rx0))),
            max(0, int(round(h * ry0))),
            min(w, int(round(w * rx1))),
            min(h, int(round(h * ry1))),
        )
        crop = norm.crop(box)
        prep_crop = _prepare_story_pill_crop_for_ocr(crop)
        ocr_res = _call_ocr_single_line(eng, prep_crop)
        raw_txt = str((ocr_res or {}).get("text") or "").strip()
        conf = float((ocr_res or {}).get("confidence") or 0.0)
        ocr_ok = bool((ocr_res or {}).get("ok"))

        parsed = parse_story_pill_text(raw_txt) if ocr_ok else {
            "ok": False,
            "reason": f"ocr_failed:{(ocr_res or {}).get('error', '')}",
            "raw_text": raw_txt,
            "clean_text": "",
            "branch": None,
        }

        # 若预处理后未命中，兼容退一层试扫原始裁切框（防极少数特殊底色胶囊）
        if not parsed.get("ok") and prep_crop is not crop:
            ocr_res_raw = _call_ocr_single_line(eng, crop)
            raw_txt_r = str((ocr_res_raw or {}).get("text") or "").strip()
            conf_r = float((ocr_res_raw or {}).get("confidence") or 0.0)
            if bool((ocr_res_raw or {}).get("ok")) and raw_txt_r:
                parsed_r = parse_story_pill_text(raw_txt_r)
                if parsed_r.get("ok"):
                    raw_txt, conf, ocr_ok, parsed = raw_txt_r, conf_r, True, parsed_r

        # 竖排按钮若下半胶囊区域未命中（部分竖排长条无白底胶囊而是整行文字），退一层试扫整颗按钮
        if not parsed.get("ok") and layout_key.startswith("vertical_"):
            cy = _VERT_THREE_CENTERS.get(b_idx) if layout_key == "vertical_three_options" else _VERT_TWO_CENTERS.get(b_idx)
            if cy is not None:
                full_box = (
                    max(0, int(round(w * 0.28))),
                    max(0, int(round(h * (cy - 0.036)))),
                    min(w, int(round(w * 0.72))),
                    min(h, int(round(h * (cy + 0.044)))),
                )
                ocr_res2 = _call_ocr_single_line(eng, norm.crop(full_box))
                raw_txt2 = str((ocr_res2 or {}).get("text") or "").strip()
                conf2 = float((ocr_res2 or {}).get("confidence") or 0.0)
                if bool((ocr_res2 or {}).get("ok")) and raw_txt2:
                    parsed2 = parse_story_pill_text(raw_txt2)
                    if parsed2.get("ok"):
                        raw_txt, conf, ocr_ok, parsed = raw_txt2, conf2, True, parsed2

        # 数值合理性域守卫 + 无置信度后端（如 WinRT）可疑大回体二次交叉复核
        if parsed.get("ok") and isinstance(parsed.get("branch"), dict):
            plausible_ok, plausible_reason = is_plausible_story_ocr_branch(
                ev_id, parsed["branch"], state=state
            )
            if not plausible_ok:
                # 若是可疑高回体（如球星卡 10->70），尝试高对比二值图重认一次；仅当重认落入合理域时才采纳
                verify_crop = _build_story_pill_binary_upscale(prep_crop)
                ocr_v = _call_ocr_single_line(eng, verify_crop)
                raw_v = str((ocr_v or {}).get("text") or "").strip()
                conf_v = float((ocr_v or {}).get("confidence") or 0.0)
                parsed_v = parse_story_pill_text(raw_v) if (bool((ocr_v or {}).get("ok")) and raw_v) else None
                if (
                    isinstance(parsed_v, dict)
                    and parsed_v.get("ok")
                    and isinstance(parsed_v.get("branch"), dict)
                    and is_plausible_story_ocr_branch(ev_id, parsed_v["branch"], state=state)[0]
                ):
                    raw_txt, conf, parsed = raw_v, conf_v, parsed_v
                else:
                    parsed = {
                        "ok": False,
                        "reason": plausible_reason,
                        "raw_text": raw_txt,
                        "clean_text": str(parsed.get("clean_text") or ""),
                        "branch": None,
                    }
            elif (
                abs(int(parsed["branch"].get("ps", 0) or 0)) >= 50
                and not _is_known_high_ps_story_id(ev_id)
            ):
                # 非已知里程碑大回体事件（注意 WinRT 经包装层会默认报 0.9 置信度），要求高对比二值放大复核一致才放行
                verify_crop = _build_story_pill_binary_upscale(prep_crop)
                ocr_v = _call_ocr_single_line(eng, verify_crop)
                raw_v = str((ocr_v or {}).get("text") or "").strip()
                parsed_v = parse_story_pill_text(raw_v) if (bool((ocr_v or {}).get("ok")) and raw_v) else None
                v_ps = int((parsed_v.get("branch") or {}).get("ps", 0) or 0) if (isinstance(parsed_v, dict) and parsed_v.get("ok")) else None
                cur_ps = int(parsed["branch"].get("ps", 0) or 0)
                if v_ps != cur_ps:
                    parsed = {
                        "ok": False,
                        "reason": f"ocr_ps_mismatch:{cur_ps}_vs_{v_ps}",
                        "raw_text": raw_txt,
                        "clean_text": str(parsed.get("clean_text") or ""),
                        "branch": None,
                    }

        opt_ok = bool(parsed.get("ok")) and (conf >= float(min_confidence) or conf == 0.0)
        # 注意：某些后端/单测 stub 不返回置信度（0.0 且 ok=True），仅当显式返回 >0 且低于阈值时拒绝
        if bool(parsed.get("ok")) and 0.0 < conf < float(min_confidence):
            opt_ok = False
            fail_r = f"low_conf:{conf:.2f}"
        elif not bool(parsed.get("ok")):
            fail_r = str(parsed.get("reason") or "parse_failed")
        else:
            fail_r = "ok"

        options_debug.append({
            "b_idx": b_idx,
            "ok": opt_ok,
            "reason": fail_r,
            "raw_text": raw_txt,
            "clean_text": str(parsed.get("clean_text") or ""),
            "confidence": round(conf, 4),
        })

        if opt_ok and isinstance(parsed.get("branch"), dict):
            branches[b_idx] = dict(parsed["branch"])
        else:
            all_ok = False
            if not first_fail_reason:
                first_fail_reason = f"opt{b_idx}:{fail_r}"

    elapsed_ms = round((time.monotonic() - t0) * 1000.0, 1)
    if not all_ok or len(branches) < 2:
        return {
            "ok": False,
            "reason": first_fail_reason or "incomplete_branches",
            "layout_key": layout_key,
            "branches": {},
            "options_debug": options_debug,
            "layout_diag": layout_diag,
            "elapsed_ms": elapsed_ms,
        }

    return {
        "ok": True,
        "reason": "ok",
        "layout_key": layout_key,
        "branches": branches,
        "options_debug": options_debug,
        "layout_diag": layout_diag,
        "elapsed_ms": elapsed_ms,
    }


def is_scalable_player_card_story(ev_id: Any, ev_name: str = "", state: Optional[dict] = None) -> bool:
    """判定是否为会随玩家球星卡培养度/星级变化数值的球星卡训练事件（100xxx / source_type=13）。"""
    eid_s = str(ev_id or "").strip()
    eid_num = int(eid_s) if eid_s.isdigit() else 0
    if 100001 <= eid_num <= 199999:
        return True
    if isinstance(state, dict) and int(state.get("cur_story_source_type") or 0) == 13:
        return True
    return False


def _has_concrete_branch_effect(b_info: Any) -> bool:
    if not isinstance(b_info, dict):
        return False
    if b_info.get("est_stat_ev") and not (
        b_info.get("props")
        or b_info.get("max_props")
        or b_info.get("random_prop")
        or b_info.get("random_max_prop")
        or b_info.get("random_rec_prop")
    ):
        return False
    return bool(
        int(b_info.get("ps", 0) or 0) != 0
        or int(b_info.get("max_ps", 0) or 0) != 0
        or int(b_info.get("coins", 0) or 0) != 0
        or bool(b_info.get("props"))
        or bool(b_info.get("max_props"))
        or int(b_info.get("random_prop", 0) or 0) != 0
        or int(b_info.get("random_max_prop", 0) or 0) != 0
        or int(b_info.get("random_rec_prop", 0) or 0) != 0
        or bool(b_info.get("must_pick_skill"))
    )


def should_trigger_story_visual_ocr(
    ev_id: Any,
    ev_name: str,
    state: Optional[dict],
    event_db: Optional[dict],
    *,
    shared_kind: Optional[str] = None,
) -> bool:
    """
    判定当前剧情选择节点是否应触发一次按需白底胶囊 OCR：
    1. 跳过已知固定特殊机制事件（R10 集训 / R36 许愿 / 技能 / 心愿链 / 口哨 / 薪火之灯等）；
    2. 球星卡训练事件（100xxx / source_type=13）因数值随玩家卡等级而异，一律实时读屏获取本号真值；
    3. 其余未知事件或 event_db 缺分支/仅占位估值的事件，自动按需读屏补全。
    """
    if not isinstance(state, dict) or not state.get("in_story_choice"):
        return False
    eid_s = str(ev_id or "").strip()
    if not eid_s:
        return False
    eid_num = int(eid_s) if eid_s.isdigit() else 0

    if shared_kind in _STORY_OCR_SKIP_SHARED_KINDS or eid_num in _STORY_OCR_SKIP_EVENT_IDS:
        return False

    # 已成功完成当前序列的 OCR 解析则不再重复触发
    cur_seq = int(state.get("story_choice_seq", 0) or 0)
    existing_ocr = state.get("story_visual_ocr")
    if (
        isinstance(existing_ocr, dict)
        and existing_ocr.get("ok")
        and str(existing_ocr.get("ev_id") or "") == eid_s
        and int(existing_ocr.get("seq", -1) or -1) == cur_seq
    ):
        return False

    # 球星卡训练事件：每名玩家升级等级不同，实时读胶囊最准
    if is_scalable_player_card_story(eid_s, ev_name, state=state):
        return True

    # 其余事件：若 event_db 已完整收录 >=2 条具体分支（不含纯估值占位），走 0ms 查库快路径
    rec = (event_db or {}).get(eid_s) if isinstance(event_db, dict) else None
    branches = (rec.get("branches") if isinstance(rec, dict) else None) or {}
    concrete_cnt = sum(1 for b in branches.values() if _has_concrete_branch_effect(b))
    if concrete_cnt >= 2:
        return False
    return True


def apply_visual_story_choice_to_state(
    state: dict,
    ev_id: str,
    expected_seq: int,
    parsed: dict[str, Any],
) -> bool:
    """带严格防过期序列守卫地将 OCR 解析结果回写进 `state['story_visual_ocr']`。"""
    if not isinstance(state, dict) or not isinstance(parsed, dict) or not parsed.get("ok"):
        return False
    if not state.get("in_story_choice"):
        return False
    cur_story = state.get("cur_story")
    if not cur_story or str(cur_story[0]) != str(ev_id):
        return False
    cur_seq = int(state.get("story_choice_seq", 0) or 0)
    if cur_seq != int(expected_seq):
        return False
    branches = parsed.get("branches")
    if not isinstance(branches, dict) or len(branches) < 2:
        return False
    for b_val in branches.values():
        ok_b, _ = is_plausible_story_ocr_branch(ev_id, b_val, state=state)
        if not ok_b:
            return False

    opts_dbg = []
    for item in (parsed.get("options_debug") or []):
        if isinstance(item, dict):
            opts_dbg.append({
                "b_idx": str(item.get("b_idx") or ""),
                "raw_text": str(item.get("raw_text") or "")[:64],
                "clean_text": str(item.get("clean_text") or "")[:64],
                "reason": str(item.get("reason") or ""),
                "confidence": float(item.get("confidence") or 0.0),
            })

    state["story_visual_ocr"] = {
        "ok": True,
        "ev_id": str(ev_id),
        "seq": int(expected_seq),
        "layout_key": str(parsed.get("layout_key") or ""),
        "branches": {str(k): dict(v) for k, v in branches.items() if isinstance(v, dict)},
        "elapsed_ms": float(parsed.get("elapsed_ms") or 0.0),
        "options_debug": opts_dbg,
    }
    return True


class StoryChoiceAutoCaptureController:
    """
    零常驻开销的剧情选择白底胶囊按需抓屏控制器：
    - 仅由状态机进入剧情选择且命中 `should_trigger_story_visual_ocr` 时触发；
    - 通过 `(ev_id, seq)` 去重与 `_gen` 代际号防并发串台，离开剧情节点立即取消；
    - 任一异常静默降级，绝不阻塞 UI / 日志主线程。
    """

    def __init__(
        self,
        *,
        on_resolved: Optional[Callable[[str, int, dict[str, Any]], None]] = None,
        on_diag: Optional[Callable[[dict[str, Any]], None]] = None,
        is_event_still_pending: Optional[Callable[[str, int], bool]] = None,
        capture_fn: Optional[Callable[[], Any]] = None,
        ocr_engine: Optional[locr.LocalOcrEngine] = None,
        initial_delay_sec: float = 0.20,
        retry_delay_sec: float = 0.35,
        max_attempts: int = 4,
    ) -> None:
        self.on_resolved = on_resolved
        self.on_diag = on_diag
        self.is_event_still_pending = is_event_still_pending
        self.capture_fn = capture_fn
        self.ocr_engine = ocr_engine
        self.initial_delay_sec = max(0.0, float(initial_delay_sec))
        self.retry_delay_sec = max(0.0, float(retry_delay_sec))
        self.max_attempts = max(1, int(max_attempts))
        self._lock = threading.Lock()
        self._gen = 0
        self._last_triggered_key: Optional[tuple[str, int]] = None
        self._last_diag: Optional[dict[str, Any]] = None
        self._closed = False

    def get_last_diagnostic(self) -> Optional[dict[str, Any]]:
        with self._lock:
            return dict(self._last_diag) if isinstance(self._last_diag, dict) else None

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._gen += 1
            self._last_triggered_key = None

    def cancel_pending(self) -> None:
        with self._lock:
            self._gen += 1
            self._last_triggered_key = None

    def trigger_for_story(self, ev_id: str, seq: int) -> bool:
        key = (str(ev_id or "").strip(), int(seq or 0))
        if not key[0]:
            return False
        with self._lock:
            if self._closed or self._last_triggered_key == key:
                return False
            self._last_triggered_key = key
            self._gen += 1
            my_gen = self._gen

        t = threading.Thread(
            target=self._worker,
            args=(key[0], key[1], my_gen),
            name=f"story-pill-ocr-{key[0]}-{key[1]}",
            daemon=True,
        )
        t.start()
        return True

    def _is_still_valid(self, ev_id: str, seq: int, my_gen: int) -> bool:
        with self._lock:
            if self._closed or self._gen != my_gen:
                return False
        if callable(self.is_event_still_pending):
            try:
                return bool(self.is_event_still_pending(ev_id, seq))
            except Exception:
                return False
        return True

    def _sleep_interruptible(self, sec: float, ev_id: str, seq: int, my_gen: int) -> bool:
        deadline = time.monotonic() + max(0.0, float(sec))
        while True:
            if not self._is_still_valid(ev_id, seq, my_gen):
                return False
            rem = deadline - time.monotonic()
            if rem <= 0.0:
                return True
            time.sleep(min(0.05, rem))

    def _record_diag(self, ev_id: str, seq: int, attempt: int, parsed: dict[str, Any]) -> None:
        diag = {
            "ev_id": str(ev_id),
            "seq": int(seq),
            "attempt": int(attempt) + 1,
            "ok": bool(parsed.get("ok")),
            "reason": str(parsed.get("reason") or ""),
            "layout_key": str(parsed.get("layout_key") or ""),
            "elapsed_ms": float(parsed.get("elapsed_ms") or 0.0),
            "options_debug": list(parsed.get("options_debug") or []),
        }
        with self._lock:
            self._last_diag = diag
        if callable(self.on_diag):
            try:
                self.on_diag(dict(diag))
            except Exception:
                pass

    def _worker(self, ev_id: str, seq: int, my_gen: int) -> None:
        if self.initial_delay_sec > 0.0:
            if not self._sleep_interruptible(self.initial_delay_sec, ev_id, seq, my_gen):
                return

        cap_fn = self.capture_fn or screen_capture.capture_game_frame
        for attempt in range(self.max_attempts):
            if not self._is_still_valid(ev_id, seq, my_gen):
                return
            try:
                frame = cap_fn()
            except Exception as exc:
                parsed = {"ok": False, "reason": f"capture_error:{type(exc).__name__}", "elapsed_ms": 0.0}
                self._record_diag(ev_id, seq, attempt, parsed)
                frame = None

            if frame is not None:
                try:
                    parsed = parse_story_choice_frame(frame, ocr_engine=self.ocr_engine, ev_id=ev_id)
                except Exception as exc:
                    parsed = {"ok": False, "reason": f"parse_error:{type(exc).__name__}", "elapsed_ms": 0.0}
                self._record_diag(ev_id, seq, attempt, parsed)
                if parsed.get("ok"):
                    if self._is_still_valid(ev_id, seq, my_gen) and callable(self.on_resolved):
                        try:
                            self.on_resolved(ev_id, seq, parsed)
                        except Exception:
                            pass
                    return
            else:
                self._record_diag(ev_id, seq, attempt, {"ok": False, "reason": "capture_none", "elapsed_ms": 0.0})

            if attempt + 1 < self.max_attempts and self.retry_delay_sec > 0.0:
                if not self._sleep_interruptible(self.retry_delay_sec, ev_id, seq, my_gen):
                    return


class StoryEventLearner:
    """
    Windows / Linux 双端共享的剧情事件事后日志差分自学习器：
    - 在玩家点击 `education.cs_event_branch` 时快照精力/金币/六维属性/六维上限及当次 OCR 解析；
    - 离开剧情状态 2（或下一段剧情加载）时结算实际增量并回写本地叠加层 `data/event_choices.local.json`，不修改静态基线 `data/event_choices.json`；
    - 若当次实时 OCR 已清晰读出「另一侧未选分支」，且库里该分支尚未录入，则顺手以 `source='ocr'` 补全另一侧，
      让下次无屏/无 OCR 场景也拥有完整双分支（而球星卡实机仍会自动按需实时读屏覆盖旧档位）。
    """

    def __init__(self) -> None:
        self._pending: Optional[dict[str, Any]] = None

    @property
    def has_pending(self) -> bool:
        return self._pending is not None

    def reset(self) -> None:
        self._pending = None

    def on_branch_selected(self, ev_id: Any, ev_name: str, br_idx: Any, state: dict) -> None:
        eid = str(ev_id or "").strip()
        b_s = str(br_idx or "").strip()
        if not eid or not b_s:
            return
        ocr_snapshot = None
        sv_ocr = state.get("story_visual_ocr")
        if (
            isinstance(sv_ocr, dict)
            and sv_ocr.get("ok")
            and str(sv_ocr.get("ev_id") or "") == eid
            and isinstance(sv_ocr.get("branches"), dict)
        ):
            ocr_snapshot = {str(k): dict(v) for k, v in sv_ocr["branches"].items() if isinstance(v, dict)}

        self._pending = {
            "ev_id": eid,
            "ev_name": str(ev_name or ""),
            "br_idx": b_s,
            "snap_ps": int(state.get("ps", 0) or 0),
            "snap_gold": int(state.get("gold", 0) or 0),
            "snap_props": dict(state.get("props") or {}),
            "snap_max": dict(state.get("prop_max") or {}),
            "eff_id": None,
            "ocr_branches": ocr_snapshot,
        }

    def on_effect_id(self, eff_id: int) -> None:
        if self._pending is not None:
            self._pending["eff_id"] = int(eff_id)

    def finalize(
        self,
        state: dict,
        event_db: dict,
        *,
        classify_fn: Optional[Callable[[str, str, Optional[dict]], Optional[str]]] = None,
        save_fn: Optional[Callable[[dict], None]] = None,
    ) -> bool:
        if not self._pending:
            return False
        info = self._pending
        self._pending = None

        ev_id = str(info["ev_id"])
        ev_name = str(info["ev_name"])
        if callable(classify_fn):
            try:
                if classify_fn(ev_id, ev_name, state) in coach_catalogs.SHARED_TEMPLATE_NO_PERSIST_TYPES:
                    return False
            except Exception:
                pass

        br_idx = str(info["br_idx"])
        cur_ps = int(state.get("ps", 0) or 0)
        cur_gold = int(state.get("gold", 0) or 0)
        cur_props = state.get("props") or {}
        cur_max = state.get("prop_max") or {}

        d_ps = cur_ps - int(info["snap_ps"])
        d_gold = cur_gold - int(info["snap_gold"])
        d_props = {
            str(k): int(cur_props[k]) - int(info["snap_props"].get(k, 0))
            for k in cur_props
            if 0 < abs(int(cur_props[k]) - int(info["snap_props"].get(k, 0))) < 250
        }
        d_max = {
            str(k): int(cur_max[k]) - int(info["snap_max"].get(k, 0))
            for k in cur_max
            if 0 < abs(int(cur_max[k]) - int(info["snap_max"].get(k, 0))) < 250
        }

        rec = event_db.setdefault(ev_id, {"name": ev_name, "branches": {}})
        rec["name"] = ev_name
        br_entry = rec["branches"].setdefault(
            br_idx,
            {"count": 0, "effect_id": info.get("eff_id"), "ps": 0, "coins": 0, "props": {}, "max_props": {}},
        )
        br_entry["count"] = int(br_entry.get("count", 0)) + 1
        if info.get("eff_id") is not None:
            br_entry["effect_id"] = info["eff_id"]
        # 玩家已实测过该分支，若有旧 ocr 来源标记则升级为日志实证
        if br_entry.get("source") == "ocr":
            br_entry.pop("source", None)

        has_any_gain = bool(
            br_entry.get("props")
            or br_entry.get("random_prop")
            or br_entry.get("max_props")
            or br_entry.get("random_max_prop")
        )
        if d_ps < 0 and not d_props and not d_max and has_any_gain:
            br_entry["fail_ps"] = min(int(br_entry.get("fail_ps", 0) or 0), d_ps)
            br_entry["ps"] = 0
            br_entry.setdefault("win_rate", 0.50)
        elif (
            d_ps == 0
            and (d_props or d_max)
            and int(br_entry.get("ps", 0) or 0) < 0
            and not br_entry.get("props")
            and not br_entry.get("random_prop")
        ):
            br_entry["fail_ps"] = int(br_entry["ps"])
            br_entry["ps"] = 0
            br_entry.setdefault("win_rate", 0.50)
        elif d_ps != 0 and abs(d_ps) > abs(int(br_entry.get("ps", 0) or 0)) and not br_entry.get("fail_ps"):
            br_entry["ps"] = d_ps

        if d_gold != 0 and abs(d_gold) > abs(int(br_entry.get("coins", 0) or 0)):
            br_entry["coins"] = d_gold

        # 若当次 OCR 明确读出该分支就是 random_prop / random_max_prop，直接吸收随机语义避免误记成单一固定属性
        ocr_branches = info.get("ocr_branches") or {}
        ocr_cur = ocr_branches.get(br_idx) if isinstance(ocr_branches, dict) else None

        if len(d_props) == 1 and "许愿" not in ev_name:
            pk, pv = next(iter(d_props.items()))
            if pv > 0 and (
                (isinstance(ocr_cur, dict) and int(ocr_cur.get("random_prop", 0) or 0) > 0)
                or br_entry.get("random_prop")
                or (br_entry.get("props") and pk not in br_entry["props"])
            ):
                prev_p = max((abs(int(v)) for v in br_entry.get("props", {}).values()), default=0)
                br_entry["random_prop"] = max(int(br_entry.get("random_prop", 0) or 0), prev_p, pv)
                br_entry["props"] = {}
                br_entry.pop("est_stat_ev", None)
            elif abs(pv) > abs(int(br_entry.setdefault("props", {}).get(pk, 0) or 0)):
                br_entry["props"][pk] = pv
                br_entry.pop("est_stat_ev", None)
        else:
            for pk, pv in d_props.items():
                if abs(pv) > abs(int(br_entry.setdefault("props", {}).get(pk, 0) or 0)):
                    br_entry["props"][pk] = pv
                    br_entry.pop("est_stat_ev", None)

        if len(d_max) == 1:
            mk, mv = next(iter(d_max.items()))
            eid_int = int(ev_id) if ev_id.isdigit() else 0
            if mv > 0 and (
                eid_int in (70, 71)
                or (isinstance(ocr_cur, dict) and int(ocr_cur.get("random_max_prop", 0) or 0) > 0)
                or br_entry.get("random_max_prop")
                or (br_entry.get("max_props") and mk not in br_entry["max_props"])
            ):
                prev_m = max((abs(int(v)) for v in br_entry.get("max_props", {}).values()), default=0)
                br_entry["random_max_prop"] = max(int(br_entry.get("random_max_prop", 0) or 0), prev_m, mv)
                br_entry["max_props"] = {}
                br_entry.pop("est_stat_ev", None)
            elif abs(mv) > abs(int(br_entry.setdefault("max_props", {}).get(mk, 0) or 0)):
                br_entry["max_props"][mk] = mv
                br_entry.pop("est_stat_ev", None)
        else:
            for mk, mv in d_max.items():
                if abs(mv) > abs(int(br_entry.setdefault("max_props", {}).get(mk, 0) or 0)):
                    br_entry["max_props"][mk] = mv
                    br_entry.pop("est_stat_ev", None)

        # 用同帧高置信 OCR 补全尚未录入的「另一侧未选分支」（标记 source='ocr'，不覆盖已有实证分支）
        if isinstance(ocr_branches, dict):
            for ob_idx, ob_data in ocr_branches.items():
                ob_s = str(ob_idx)
                if ob_s == br_idx or not isinstance(ob_data, dict):
                    continue
                if not is_plausible_story_ocr_branch(ev_id, ob_data, state=state)[0]:
                    continue
                existing_other = rec["branches"].get(ob_s)
                if existing_other and int(existing_other.get("count", 0) or 0) > 0:
                    continue
                if existing_other and _has_concrete_branch_effect(existing_other) and existing_other.get("source") != "ocr":
                    continue
                seeded = {
                    "count": 0,
                    "effect_id": None,
                    "ps": int(ob_data.get("ps", 0) or 0),
                    "coins": int(ob_data.get("coins", 0) or 0),
                    "props": dict(ob_data.get("props") or {}),
                    "max_props": dict(ob_data.get("max_props") or {}),
                    "label": str(ob_data.get("label") or f"选项 {ob_s}"),
                    "source": "ocr",
                }
                if int(ob_data.get("max_ps", 0) or 0):
                    seeded["max_ps"] = int(ob_data["max_ps"])
                if int(ob_data.get("random_prop", 0) or 0):
                    seeded["random_prop"] = int(ob_data["random_prop"])
                    if int(ob_data.get("random_prop_count", 1) or 1) > 1:
                        seeded["random_prop_count"] = int(ob_data["random_prop_count"])
                if int(ob_data.get("random_max_prop", 0) or 0):
                    seeded["random_max_prop"] = int(ob_data["random_max_prop"])
                rec["branches"][ob_s] = seeded

        persist_fn = save_fn or coach_catalogs.save_event_db
        try:
            persist_fn(event_db)
        except Exception:
            pass
        return True
