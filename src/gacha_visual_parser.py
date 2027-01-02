#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
gacha_visual_parser.py — 扭蛋连抽 3 卡事件触发按需 OCR 解析器（100% 纯只读零常驻开销）

定位与安全红线：
- 严格纯只读视觉解析：零进程注入、零内存读取、零 Hook DLL、零模拟点击；
- 零常驻后台轮询：仅当状态机收到 `sc_team_building_effect { is_finish = false }` 进入连抽过期池态
  (`gasha_is_continue=True, gasha_pool_stale=True`) 时按需触发单次抓帧 + 3 卡闭集解析；
- 优雅降级：若 RapidOCR 不可用、画面尚在动画/被遮挡、或任一卡未达成高置信闭集匹配，
  静默返回 `ok=False`，HUD 自动维持顶栏色阶指南，绝不向卡面乱贴假角标。

架构约束：
- 严守公开仓 DAG 与 `rt1` 壳零新增依赖（仅用标准库 + PIL + 既有 `local_ocr` / `screen_capture` / `visual_primitives`）。
"""

from __future__ import annotations

import math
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

import crowd_dict
import local_ocr as locr
import screen_capture as sc
from coach_catalogs import (
    BLIZZARD_NOTE_EGG_CFG_IDS,
    is_blizzard_chapter,
    resolve_blizzard_gashapon_base_and_tier,
    resolve_blizzard_gashapon_base_id,
)
from visual_primitives import img_pixels

# 六维属性名 -> (偏移 0..5, stat_id 101..106)
_STAT_NAME_MAP: dict[str, tuple[int, int]] = {
    "投射": (0, 101),
    "弹跳": (1, 102),
    "防守": (2, 103),
    "体能": (3, 104),
    "运控": (4, 105),
    "意识": (5, 106),
}
_STAT_CN_BY_OFFSET: tuple[str, ...] = ("投射", "弹跳", "防守", "体能", "运控", "意识")

_RE_PLUS_NUM = re.compile(r"\+\s*(\d+)")
# 随机区间属性增益（如 `+36 ~ 128` / `+15~60` / `+36至128`），避免把区间下限误当固定值
_RE_RANGE_PLUS = re.compile(r"\+\s*(\d{1,3})\s*[~～\-－—至到]\s*\+?\s*(\d{1,3})")
# 雪原扭蛋建筑 PPA 紫色/火焰泡泡（兼顾方括号/圆括号/无括号，以及发光紫泡偶发漏认 `+` 或误认 `十`）
# 例：`+60 [+48]` / `+60 [48]` / `+60 [十48]` / `+60(+48)` / `+60 +48` / `+60 十48` / `+60 48，`
# 区间例：`+36~128 [+43]` / `+36~128 [十43]` / `+36~128 (43)` / `+36~128+43` / `+36~128 43`
_PPA_TAIL_UNIT_GUARD = r"(?!\s*(?:%|回合|天|周|金|个|项|次|级|点|名|位|种|张|星|层))"
_RE_BLIZZARD_RANGE_PPA_BUBBLE = re.compile(
    r"(\+\s*\d{1,3}\s*[~～\-－—至到]\s*\+?\s*\d{1,3})"
    r"(?:"
    r"\s*[\(\[]\s*[+＋十]?\s*(\d{1,3})\s*[\)\]]"
    r"|\s*[+＋十]\s*(\d{1,3})" + _PPA_TAIL_UNIT_GUARD +
    r"|\s+(\d{1,3})" + _PPA_TAIL_UNIT_GUARD +
    r")(?!\s*%)"
)
_RE_BLIZZARD_PPA_BUBBLE = re.compile(
    r"(\+\s*\d{1,3})"
    r"(?:"
    r"\s*[\(\[]\s*[+＋十]?\s*(\d{1,3})\s*[\)\]]"
    r"|\s*[+＋十]\s*(\d{1,3})" + _PPA_TAIL_UNIT_GUARD +
    r"|\s+(\d{1,3})" + _PPA_TAIL_UNIT_GUARD +
    r")(?!\s*%)"
)


def strip_blizzard_ppa_bubbles(text: str) -> tuple[str, list[int]]:
    """
    合并空白并剥离雪原扭蛋/商店卡面上的动态 PPA 紫色/火焰泡泡数值。
    兼容：
    - 全角/半角标点与跨行断句（先合并为单空格再剥离，防止 `+60\\n48` 粘成 `+6048`）；
    - `[+48]` / `(+48)` / `+48` / `[48]` / `(48)` / `[十48]` / `(十48)` / `十48` / 紧跟空白的裸紫泡数字 `48`；
    - 负向前瞻保护 `4回合`、`+10%` 等正常游戏句式不被误删。
    返回 `(stripped_text, extracted_bubble_values)`。
    """
    s = str(text or "").strip()
    if not s:
        return "", []
    s = (
        s.replace("＋", "+")
        .replace("－", "-")
        .replace("％", "%")
        .replace("［", "[")
        .replace("］", "]")
        .replace("【", "[")
        .replace("】", "]")
        .replace("（", "(")
        .replace("）", ")")
        .replace("～", "~")
    )
    # 先合并跨行/连续空白为单空格，保留数字边界以便准确剥离无符号紫泡
    s = re.sub(r"\s+", " ", s).strip()
    bubbles: list[int] = []

    def _on_bubble(m: re.Match) -> str:
        bub = m.group(2) or m.group(3) or m.group(4)
        if bub:
            try:
                bubbles.append(int(bub))
            except ValueError:
                pass
        return m.group(1)

    for _ in range(3):
        prev = s
        s = _RE_BLIZZARD_RANGE_PPA_BUBBLE.sub(_on_bubble, s)
        s = _RE_BLIZZARD_PPA_BUBBLE.sub(_on_bubble, s)
        if s == prev:
            break
    # 清理剥离后可能残留的空括号与多余空白（两侧均为数字时保留单空格防粘连）
    s = re.sub(r"\[\s*\]|\(\s*\)", "", s)
    s = re.sub(r"(?<!\d)\s+|\s+(?!\d)", "", s).strip()
    return s, bubbles


def normalize_gacha_card_desc(body: str) -> str:
    """规范化用于 gasha_card 上报的扭蛋卡面效果说明：合并空白并彻底剥离雪原动态 PPA 紫泡/火焰泡。"""
    cleaned, _ = strip_blizzard_ppa_bubbles(body)
    return cleaned


def _normalize_gacha_card_title(title: str) -> str:
    """规范化用于 gasha_card 上报的扭蛋卡面标题：全角转半角并合并多余空白。"""
    s = _normalize_card_text_line(title)
    s = re.sub(r"\s+", "", s).strip()
    return s[:24]


def _infer_gasha_card_spec_from_text(
    *,
    title: str,
    card_desc: str,
    tier_color: str,
    price: Optional[int],
    nums_plus: list[int],
    plus_ranges: list[tuple[int, int]],
    visual_override: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """
    从已剥离紫泡的规范化卡面文本与解析线索中提取保守结构化 spec 线索（严格使用无歧义 `per_stat_gain`）。
    仅用于 `gasha_card` 辅助审核台融合，不编造不确定字段。
    """
    spec: dict[str, Any] = {}
    if isinstance(visual_override, dict):
        st_single = visual_override.get("stat")
        st_multi = visual_override.get("stats")
        rec1 = bool(visual_override.get("rec_one_stat"))
        rec2 = bool(visual_override.get("rec_two_stats"))
        raw_gain = visual_override.get("gain")
        if isinstance(st_multi, (list, tuple)) and 2 <= len(st_multi) <= 6:
            dims = [int(x) for x in st_multi if isinstance(x, int) and 101 <= x <= 106]
            if len(dims) == len(st_multi) and len(set(dims)) == len(dims):
                spec["stats"] = dims
                if isinstance(raw_gain, int) and raw_gain > 0:
                    spec["per_stat_gain"] = max(1, raw_gain // len(dims))
        elif isinstance(st_single, int) and 101 <= st_single <= 106:
            spec["stat"] = st_single
            if isinstance(raw_gain, int) and raw_gain > 0:
                spec["per_stat_gain"] = raw_gain
        elif rec2:
            spec["rec_two_stats"] = True
            if isinstance(raw_gain, int) and raw_gain > 0:
                spec["per_stat_gain"] = max(1, raw_gain // 2)
        elif rec1:
            spec["rec_one_stat"] = True
            if isinstance(raw_gain, int) and raw_gain > 0:
                spec["per_stat_gain"] = raw_gain

        for k in (
            "gain_min",
            "gain_max",
            "ps_gain",
            "ps_cap_delta",
            "drain_all_ps",
            "no_drain_ps",
            "extra_gold",
            "instant_gold",
            "train_ps_cost_pct",
            "train_ps_cost_turns",
            "sure_success_days",
            "gasha_high_tier_prob_pct",
            "gasha_price_add",
        ):
            val = visual_override.get(k)
            if val is not None and val is not False and val != 0:
                spec[k] = val
        return spec

    # 未命中闭集模板时的纯声明保守提取（仅读显式属性+数值/区间/精力上限变化）
    body_ns = card_desc
    if not body_ns:
        return spec
    mentioned_dims: list[int] = []
    for kw, (_off, sid) in _STAT_NAME_MAP.items():
        if kw in body_ns and sid not in mentioned_dims:
            mentioned_dims.append(sid)
    if "全属性" in body_ns or "所有属性" in body_ns:
        spec["stats"] = [101, 102, 103, 104, 105, 106]
    elif "两项推荐" in body_ns or "2项推荐" in body_ns or "两个推荐" in body_ns:
        spec["rec_two_stats"] = True
    elif "推荐属性" in body_ns:
        spec["rec_one_stat"] = True
    elif len(mentioned_dims) == 1:
        spec["stat"] = mentioned_dims[0]
    elif 2 <= len(mentioned_dims) <= 6:
        spec["stats"] = mentioned_dims

    if plus_ranges:
        lo_r, hi_r = plus_ranges[0]
        if 1 <= lo_r <= hi_r <= 300:
            spec["gain_min"] = lo_r
            spec["gain_max"] = hi_r
    elif nums_plus:
        cand = next((n for n in nums_plus if 5 <= n <= 300), None)
        if cand is not None and any(k in spec for k in ("stat", "stats", "rec_one_stat", "rec_two_stats")):
            spec["per_stat_gain"] = cand

    m_cap_drop = re.search(r"(?:精力|体力)上限\s*-\s*(\d{1,2})", body_ns)
    if m_cap_drop:
        cap_v = int(m_cap_drop.group(1))
        if 1 <= cap_v <= 50:
            spec["ps_cap_delta"] = -cap_v
    else:
        m_cap_add = re.search(r"(?:精力|体力)上限\s*\+\s*(\d{1,2})", body_ns)
        if m_cap_add:
            cap_v = int(m_cap_add.group(1))
            if 1 <= cap_v <= 50:
                spec["ps_cap_delta"] = cap_v
    return spec
# 通用副作用/负代价关键词：命中时禁止将老数值规则标为高置信精确模板上报众包 gold
_GENERIC_SIDE_EFFECT_KW: tuple[str, ...] = (
    "精力", "消耗", "负面", "状态", "锁定", "回合", "献祭", "苦行",
    "扣除", "减少", "失去", "无法", "不再", "淬骨", "冻结", "冰封", "上限-", "上限－",
)
_RE_PCT_NUM = re.compile(r"(\d+)\s*%")
_RE_PURE_INT = re.compile(r"^\s*(\d{1,3})\s*$")
_RE_PRICE_HINT = re.compile(r"(?:^|[^\+\-\d])(\d{1,3})(?:\s*金)?\s*$")
_RE_TITLE_PLUS = re.compile(r"(\+{1,3})\s*$")
_RE_CLEAN_SPACE = re.compile(r"[\s·・•\-_.,，。!！?？:：\[\]()（）【】「」]+")
_RE_PLUS_SPACED_DIGITS = re.compile(r"\+(\d)(?:\s+(\d))(?:\s+(\d))?(?=\s*(?:[^\d]|$))")


def _rgb_to_hsv_deg(r: float, g: float, b: float) -> tuple[float, float, float]:
    """轻量纯 Python RGB(0..255) -> HSV(hue_deg 0..360, sat 0..1, val 0..1)，零额外 stdlib 依赖。"""
    rn, gn, bn = r / 255.0, g / 255.0, b / 255.0
    mx = max(rn, gn, bn)
    mn = min(rn, gn, bn)
    df = mx - mn
    if df <= 1e-6:
        h = 0.0
    elif mx == rn:
        h = (60.0 * ((gn - bn) / df) + 360.0) % 360.0
    elif mx == gn:
        h = (60.0 * ((bn - rn) / df) + 120.0) % 360.0
    else:
        h = (60.0 * ((rn - gn) / df) + 240.0) % 360.0
    s = 0.0 if mx <= 1e-6 else (df / mx)
    return h, s, mx


def _normalize_card_text_line(s: str) -> str:
    txt = str(s or "").strip()
    txt = txt.replace("＋", "+").replace("－", "-").replace("％", "%")
    txt = txt.replace("［", "[").replace("］", "]").replace("【", "[").replace("】", "]")
    txt = locr.collapse_cjk_ocr_spaces(txt)
    txt = _RE_PLUS_SPACED_DIGITS.sub(lambda m: "+" + "".join(g for g in m.groups() if g), txt)
    return txt


def _compute_three_card_boxes(w: int, h: int) -> list[tuple[int, int, int, int]]:
    """
    基于 Unity Match-Height / 16:9 居中内容盒几何计算左/中/右 3 张扭蛋卡裁切框：
    - 16:9 及宽屏（如 1920x1080 / 2560x1440 / 21:9 宽屏）：保持完整画高与原坐标 100% 一致，
      卡片中心间距 = 0.445 * h_box，卡体半宽 = 0.205 * h_box，垂直区间 [0.220*h_box, 0.780*h_box]；
    - 窄屏（4:3 / 16:10）：先取居中 16:9 内容盒 (ox, oy, w_box, h_box)，确保不裁切左右外侧卡且纵坐标对齐。
    """
    if w <= 0 or h <= 0:
        return []
    target_ratio = 16.0 / 9.0
    if (w / float(h)) < (target_ratio - 1e-4):
        w_box = float(w)
        h_box = w / target_ratio
        ox = 0.0
        oy = (h - h_box) * 0.5
    else:
        h_box = float(h)
        w_box = h * target_ratio
        ox = (w - w_box) * 0.5
        oy = 0.0
    cx = ox + w_box * 0.50
    step_x = h_box * 0.445
    half_w = h_box * 0.205
    y1 = max(0, int(round(oy + h_box * 0.220)))
    y2 = min(h, int(round(oy + h_box * 0.780)))
    boxes: list[tuple[int, int, int, int]] = []
    for cxi in (cx - step_x, cx, cx + step_x):
        x1 = max(0, int(round(cxi - half_w)))
        x2 = min(w, int(round(cxi + half_w)))
        boxes.append((x1, y1, x2, y2))
    return boxes


def _check_card_white_panel_ratio(crop) -> float:
    """
    检测卡片中下部主体白底板像素占比（用于极速过滤结算遮罩/动画未稳帧，耗时 <1ms）。
    - 覆盖正文区、左右留白与底部价格白框 [0.10..0.90, 0.44..0.93]；
    - 同步兼容增强款/超增强款卡片顶部的淡黄高亮底板 (r>=205, g>=200, b>=145)，
      防止像 `1024 增强款·精力恢复++` 这类「淡黄增强框 + 4~5 行密集长文案」被纯白门禁误杀回退。
    """
    cw, ch = crop.size
    if cw < 40 or ch < 40:
        return 0.0
    sub = crop.crop((int(cw * 0.10), int(ch * 0.44), int(cw * 0.90), int(ch * 0.93)))
    small = sub.resize((32, 24))
    pxs = img_pixels(small)
    if not pxs:
        return 0.0
    white_cnt = sum(1 for (r, g, b) in pxs if r >= 205 and g >= 200 and b >= 145)
    return white_cnt / float(len(pxs))


def _detect_card_teammate_capsule(crop) -> int:
    """
    检测单张扭蛋卡顶部左上方是否存在队友驻留深紫蓝胶囊：
    - 实机多图 21 张卡校验：无队友 <=0.045，未选中带队友 ~0.29，选中带黄角标带队友 ~0.12；
    - 命中返回 1（至少 1 名驻留队友），未命中返回 0。
    """
    cw, ch = crop.size
    if cw < 60 or ch < 60:
        return 0
    sub = crop.crop((int(cw * 0.10), int(ch * 0.045), int(cw * 0.46), int(ch * 0.145)))
    pxs = img_pixels(sub)
    if not pxs:
        return 0
    cap_cnt = sum(
        1
        for (r, g, b) in pxs
        if 68 <= r <= 118 and 70 <= g <= 122 and 112 <= b <= 165 and abs(r - g) <= 16 and (b - r) >= 24
    )
    return 1 if (cap_cnt / float(len(pxs))) >= 0.09 else 0


def _sample_tier_color_from_region(sub) -> tuple[str, dict[str, int]]:
    """对给定区域采色，返回 `(tier_color, counts)`。"""
    small = sub.resize((36, 12))
    pxs = img_pixels(small)
    hues: list[float] = []
    blue_cnt = 0
    purple_cnt = 0
    gold_cnt = 0
    pink_cnt = 0
    for r, g, b in pxs:
        # 跳过纯白字体像素和暗灰像素
        if min(r, g, b) >= 212:
            continue
        h_deg, s, v = _rgb_to_hsv_deg(r, g, b)
        if s < 0.22 or v < 0.35:
            continue
        hues.append(h_deg)
        if 185.0 <= h_deg <= 238.0:
            blue_cnt += 1
        elif 242.0 <= h_deg <= 310.0:
            purple_cnt += 1
        elif 18.0 <= h_deg <= 62.0:
            gold_cnt += 1
        elif h_deg >= 312.0 or h_deg <= 15.0:
            pink_cnt += 1
    tot = len(hues)
    counts = {"tot": tot, "blue": blue_cnt, "purple": purple_cnt, "gold": gold_cnt, "pink": pink_cnt}
    if tot < 12:
        return "unknown", counts
    # 彩蛋标题条横跨青蓝+紫+洋红（部分无粉彩蛋如 #117 实测 blue=52%、purple=16.6%、pink=0，普通蓝蛋 purple=0）
    if (blue_cnt >= tot * 0.18 and (purple_cnt + pink_cnt) >= tot * 0.12) or (
        pink_cnt >= tot * 0.12 and blue_cnt >= tot * 0.12
    ):
        return "rainbow", counts
    if gold_cnt >= tot * 0.48:
        return "gold", counts
    if purple_cnt >= tot * 0.42:
        return "purple", counts
    if blue_cnt >= tot * 0.45:
        return "blue", counts
    return "unknown", counts


def _classify_card_tier_color(crop) -> str:
    """
    检测单张扭蛋卡顶部/标题条色阶：'rainbow' / 'gold' / 'purple' / 'blue' / 'unknown'。
    - 采样标题条附近非白饱和像素（兼顾彩虹渐变条横跨多色相的特征）；
    - 和歌「占星」超增强卡会用黄-青-紫-粉彩虹框覆盖原名称横幅，若标题条区落入占星彩虹框（同时含高金黄或判为 rainbow/unknown），
      自动复核卡片上部主背景色阶（y_rel ∈ [0.14, 0.28]），还原金/紫/蓝卡真实品质，同时 100% 保留真彩蛋的 rainbow 判别。
    """
    cw, ch = crop.size
    if cw < 40 or ch < 40:
        return "unknown"
    # 标题横条位于整卡裁切框的 y_rel ∈ [0.29, 0.40] 左右
    title_sub = crop.crop((int(cw * 0.16), int(ch * 0.29), int(cw * 0.84), int(ch * 0.40)))
    title_tier, title_cnts = _sample_tier_color_from_region(title_sub)

    # 若标题区判为 rainbow（可能为占星彩虹框伪装）或 unknown，复核卡片上部图标区背景色
    if title_tier in ("rainbow", "unknown"):
        top_sub = crop.crop((int(cw * 0.12), int(ch * 0.14), int(cw * 0.88), int(ch * 0.28)))
        top_tier, top_cnts = _sample_tier_color_from_region(top_sub)
        tot_t = max(1, title_cnts["tot"])
        title_has_gold = title_cnts["gold"] >= tot_t * 0.15
        if title_tier == "unknown" and top_tier != "unknown":
            return top_tier
        if title_tier == "rainbow":
            # 占星彩虹框典型特征：标题区含明显金黄渐变，或顶部主背景是纯金/纯紫（真彩蛋顶部不含大片纯金）
            if top_tier == "gold":
                return "gold"
            if top_tier == "purple" and top_cnts["blue"] < max(1, top_cnts["tot"]) * 0.12:
                return "purple"
            if top_tier == "blue" and title_has_gold and top_cnts["purple"] < max(1, top_cnts["tot"]) * 0.08:
                return "blue"
    return title_tier


_ASTRO_ORIG_BODY_PREFIXES: tuple[str, ...] = (
    "主力",
    "立刻获取",
    "立即获取",
    "立刻得",
    "立即得",
    "立刻回",
    "立即回",
    "立刻恢复",
    "立即恢复",
    "每周六开始",
    "每个周六",
    "消耗所有精力",
    "消耗全部精力",
    "随机1",
    "随机2",
    "随机一",
    "随机两",
    "随机得",
    "随机获得",
    "全部器材熟练度+30",
    "全部器材熟练度+3",
    "所有器材熟练度",
    "训练器材暴击",
    "训练额外",
    "每次训练",
    "本局每次小游戏",
    "本局小游戏",
    "5天后",
    "五天后",
    "精力上限+10",
    "体力上限+10",
    "接下来",
    "立即触发",
    "立刻触发",
    "直接计算",
    "计算一次笔记",
    "所有打工",
    "队友属性",
)


def _looks_like_orig_card_body_start(ln: str, compact: str) -> bool:
    """判定该行是否已离开「占星」词条框、进入扭蛋原版正文或尾部价签/贴纸。"""
    if not compact:
        return False
    if compact in ("打折", "特价", "免费"):
        return True
    if _parse_price_token(ln) is not None:
        return True
    # 占星词条自身常用开头：立即再回 / 立即生效 / 立即获得 / 每周六提高至 / 无需耗尽 / 训练仍可 / 全部器材熟练度+10/+20
    if any(
        compact.startswith(p)
        for p in ("立即再回", "立刻再回", "立即生效", "立刻生效", "立即获得", "立刻获得", "每周六提高", "无需耗尽", "不需消耗", "取消打工", "打工不减益", "训练仍可")
    ):
        return False
    if any(compact.startswith(p) for p in _ASTRO_ORIG_BODY_PREFIXES):
        return True
    if any(k in compact for k in ("此后主力", "无法从训练", "不再能从训练", "不能从训练", "所有打工的基础", "训练等级+")):
        return True
    return False


def _extract_upgrade_tier_and_clean_lines(raw_lines: list[str]) -> tuple[int, list[str], str]:
    """
    从单卡 OCR 行列表中提取：
    - upgrade_tier: 0=普通, 1=增强款, 2=超增强款（含和歌「占星」超增强卡）
    - clean_lines: 剥离「增强款/超增强款」浮标、「[增强]/[超增强]/[占星]」强化框（含跨行折行词条）及「打折」贴纸噪点后的有效行
      （避免额外数值如 `+10`/`+27`/`100零用钱` 污染正文主效果数值匹配！）
    - enh_line: 剥离出的强化说明文本（供精确抽取占星/增强词条与诊断）
    """
    lines = [_normalize_card_text_line(x) for x in raw_lines if _normalize_card_text_line(x)]
    upgrade_tier = 0
    clean_lines: list[str] = []
    enh_parts: list[str] = []

    skip_next_if_extra = False
    in_astro_box = False
    astro_body_lines = 0
    prev_astro_continued = False

    for ln in lines:
        compact = _RE_CLEAN_SPACE.sub("", ln)
        if not compact:
            continue
        # 0) 独立「打折」红贴纸噪点直接剥离，防遮断末尾价格提取
        if compact in ("打折", "特价", "折"):
            continue
        # 1) 右上角浮标：超增强款 / 增强款（避开「训练增强」标题）
        if "超增强款" in compact or compact in ("超增强", "超强款"):
            upgrade_tier = max(upgrade_tier, 2)
            enh_parts.append(ln)
            continue
        if "增强款" in compact or compact in ("增强", "强款"):
            upgrade_tier = max(upgrade_tier, 1)
            enh_parts.append(ln)
            if compact == "增强":
                skip_next_if_extra = True
            continue
        # 1.5) 和歌「占星」超增强特效框（会覆盖原扭蛋名称横幅，并可能折成 1~2 行词条）
        if compact == "占星" or ln.startswith("[占星]") or compact.startswith("占星"):
            upgrade_tier = max(upgrade_tier, 2)
            enh_parts.append(ln)
            in_astro_box = True
            tail_after_astro = compact[2:] if compact.startswith("占星") else ""
            astro_body_lines = 1 if tail_after_astro else 0
            prev_astro_continued = ln.rstrip().endswith((",", "，", "、", "额外", "并", "且"))
            continue
        if in_astro_box:
            max_astro_lines = 3 if prev_astro_continued else 2
            if astro_body_lines < max_astro_lines and not _looks_like_orig_card_body_start(ln, compact):
                enh_parts.append(ln)
                astro_body_lines += 1
                prev_astro_continued = ln.rstrip().endswith((",", "，", "、", "额外", "并", "且"))
                continue
            in_astro_box = False
            prev_astro_continued = False
        # 2) 正文首行强化词条：[超增强]... / [增强]... / 额外获得...
        if ln.startswith("[超增强]") or compact.startswith("超增强"):
            upgrade_tier = max(upgrade_tier, 2)
            enh_parts.append(ln)
            continue
        if (
            ln.startswith("[增强]")
            or (compact.startswith("增强") and "训练增强" not in compact)
        ):
            upgrade_tier = max(upgrade_tier, 1)
            enh_parts.append(ln)
            continue
        if (
            (
                "额外获得" in compact
                and "训练可以额外获得" not in compact
                and "点主属性" not in compact
                and "小游戏" not in compact
            )
            or any(k in compact for k in ("不需消耗", "无需消耗", "无需耗尽", "不再消耗", "不消耗所有精力", "不消耗全部精力"))
            or (skip_next_if_extra and ("额外" in compact or "不需" in compact or "无需" in compact))
        ):
            if upgrade_tier == 0:
                upgrade_tier = 1
            enh_parts.append(ln)
            skip_next_if_extra = False
            continue
        skip_next_if_extra = False
        clean_lines.append(ln)

    return upgrade_tier, clean_lines, " ".join(enh_parts)


_KNOWN_ORIG_PRICES_STR: tuple[str, ...] = ("120", "100", "80", "60")


def _parse_price_token(ln: str) -> Optional[int]:
    """
    解析单行扭蛋价格文本（0..250 或「免费」->0）：
    - 严格拒绝正文中的 `+72` / `-60` / `20%` 等属性与状态行；
    - 兼容金币图标偶发被识成前缀单字符（如 `¥100` / `V 60` / `0100`）；
    - 兼容 Windows.Media.Ocr 汉字/数字插空格（如 `免 费` / `1 0 0` / `8 0` / `1 0 0 9 0`）；
    - 兼容「打折」划价双数字（如 `100 90` / `80 72`）与划价粘连（如实机实测 `'10090'` -> 90, `'120108'` -> 108, `'8072'` -> 72）。
    """
    s = str(ln or "").strip()
    if not s:
        return None
    s_no_sp = re.sub(r"\s+", "", s)
    if "免费" in s_no_sp:
        return 0
    if "+" in s or "-" in s or "%" in s:
        return None
    m_int = _RE_PURE_INT.match(s)
    if m_int:
        val = int(m_int.group(1))
        if 0 <= val <= 250:
            return val
    # 拒绝含中文说明的正文句（允许尾部带「金」字）
    s_no_gold = s[:-1].strip() if s.endswith("金") else s
    if any("\u4e00" <= ch <= "\u9fff" for ch in s_no_gold):
        return None
    # 1) 空格/符号分隔的双数字打折价（原价 + 现价，取后者）
    nums = re.findall(r"\d+", s_no_gold)
    if len(nums) == 2:
        try:
            p0, p1 = int(nums[0]), int(nums[1])
            if p0 in (60, 80, 100, 120) and 0 <= p1 < p0:
                return p1
        except Exception:
            pass
    # 1.5) WinRT OCR 偶发把单个价格拆成单数字（如 '1 0 0' / '8 0' / '1 0 0 9 0'）
    if len(nums) >= 2 and all(len(d) == 1 for d in nums):
        joined = "".join(nums)
        if 2 <= len(joined) <= 3:
            val_j = int(joined)
            if 0 <= val_j <= 250:
                return val_j
        if 4 <= len(joined) <= 6:
            nums = [joined]
    # 2) 单个粘连数字串（如红删除线未切开导致 '10090' / '12096' / '8072' / '6048'，或金币图标粘连成前导 '0100'）
    if len(nums) == 1 and 4 <= len(nums[0]) <= 6:
        raw_d = nums[0]
        if raw_d.startswith("0") and len(raw_d) == 4:
            val_z = int(raw_d[1:])
            if 0 <= val_z <= 250:
                return val_z
        for orig_s in _KNOWN_ORIG_PRICES_STR:
            if raw_d.startswith(orig_s):
                tail_s = raw_d[len(orig_s):]
                if tail_s and (tail_s == "0" or not tail_s.startswith("0")):
                    disc_v = int(tail_s)
                    if 0 <= disc_v < int(orig_s):
                        return disc_v
    # 3) 前缀短噪点 + 单价格（如 "¥100" / "V 60"）
    if len(s) <= 10:
        m_tail = _RE_PRICE_HINT.search(s)
        if m_tail:
            prefix = s[: m_tail.start()].strip()
            if not any("\u4e00" <= ch <= "\u9fff" for ch in prefix):
                val = int(m_tail.group(1))
                if 0 <= val <= 250:
                    return val
    return None


def _extract_price_from_lines(clean_lines: list[str]) -> tuple[Optional[int], list[str]]:
    """
    从已清洗行列表尾部提取价格（0..250 或「免费」->0），并返回剩余的标题+正文行。
    严格拒绝正文中的 `+72` / `+30` 等属性增量数字；兼容打折划价双数字与粘连串（如 `'10090'` -> 90）。
    """
    if not clean_lines:
        return None, []
    rem = list(clean_lines)
    # 仅检查末尾 1~2 行（卡片价格永远位于底部按钮）
    for idx in range(len(rem) - 1, max(-1, len(rem) - 3), -1):
        val = _parse_price_token(rem[idx])
        if val is not None:
            rem.pop(idx)
            return val, rem
    return None, rem


def _extract_stat_dim(text: str) -> Optional[tuple[int, int]]:
    compact = _RE_CLEAN_SPACE.sub("", str(text or ""))
    for name, pair in _STAT_NAME_MAP.items():
        if name in compact:
            return pair
    return None


def _count_title_pluses(title: str) -> int:
    m = _RE_TITLE_PLUS.search(re.sub(r"\s+", "", str(title or "")))
    return len(m.group(1)) if m else 0


def _compose_upgraded_cfg_id(base_id: int, upgrade_tier: int) -> int:
    """按游戏实机规律与 ev_engine.normalize_gashapon_cfg_id() 还原增强/超增强 cfg_id。"""
    if upgrade_tier <= 0:
        return int(base_id)
    bid = int(base_id)
    # 雪原专属新蛋族（30301..30312）：增强 +12 (30313..30324)、超增强 +24 (30325..30336)
    if 30301 <= bid <= 30312:
        tier = 2 if upgrade_tier >= 2 else 1
        return bid + 12 * tier
    if bid >= 1000:
        # 实机日志实锤（12_10）：4/5 位基础 ID（如 1119..1127 / 10143 / 10151）增强款为末尾补 0（1123 -> 11230），
        # 超增强款统一末尾补 00（1127 -> 112700），与 ev_engine.normalize_gashapon_cfg_id() 100% 双向可逆！
        if upgrade_tier >= 2:
            return bid * 100
        return bid * 10
    if upgrade_tier >= 2:
        return 11000 + bid
    return 1000 + bid


_STRONG_TITLE_TOKENS: tuple[str, ...] = (
    "额外零用钱",
    "笔记继承",
    "延迟满足",
    "蓄势待发",
    "球员位置",
    "熟练度暴涨",
    "器材熟练度",
    "器材暴击",
    "训练增强",
    "训练加成",
    "精力恢复",
    "推荐属性",
    "小游戏强化",
    "精力转换",
    "极光献祭",
    "以寒淬骨",
    "高端购物",
    "必定成功",
    "全属性增加",
    "升级包",
    "专注",
    "暴涨",
    "猛增",
    "增加",
)


# 常规增强款（upgrade_tier == 1）属性增量正则：严格锚定在游戏原生「额外获得/获取/增加/提升」词条后，
# 避免误吞残影或角标数字；同时严格排除零用钱/精力/熟练度/百分比等非属性词条。
_TIER1_SINGLE_STAT_BASE_IDS: frozenset[int] = frozenset(
    list(range(4, 22))
    + list(range(40, 58))
    + [104, 105, 106, 30057, 10143, 10144]
    + list(range(113, 119))
)
_TIER1_PER_DIM_STAT_BASE_IDS: frozenset[int] = frozenset((1, 2, 3, 97, 98, 1125, 1126, 1127))
_RE_ENH_EXTRA_PER_DIM = re.compile(
    r"(?:额外|再)(?:获得|获取|增加|提升)\s*(?:主力|全队)?(?:两项)?(?:全属性|所有属性|多维属性|推荐属性)\s*(?:\+|属性\+)?\s*(\d{1,2})(?!\s*%)"
)
_RE_ENH_EXTRA_STAT_AFTER = re.compile(
    r"(?:额外|再)(?:获得|获取|增加|提升)\s*(?:主力)?(?:投射|弹跳|防守|体能|运控|意识|该属性|对应属性|随机(?:一|1)?(?:项)?属性)\s*(?:属性)?\s*\+?\s*(\d{1,3})(?!\s*%)"
)
_RE_ENH_EXTRA_STAT_BEFORE = re.compile(
    r"(?:额外|再)(?:获得|获取|增加|提升)\s*\+?\s*(\d{1,3})\s*(?:点)?(?:投射|弹跳|防守|体能|运控|意识|随机(?:一|1)?(?:项)?属性)(?!\s*%)"
)


def _extract_tier1_enh_extra_from_text(enh_line: str, base_id: int) -> dict[str, int]:
    """
    从常规增强款（upgrade_tier == 1）的 `[增强]` 词条中提取卡面明确标出的属性额外增量：
    - 单维/升级包/暴涨/猛增/随机单维 -> `{"enh_extra_gain": int}`（如 `额外获得30意识` -> 30、`额外获得防守+6` -> 6）；
    - 全属性 / 延迟满足 / 推荐双维 -> `{"enh_extra_per_dim": int}`（如 `额外获得全属性+5` -> 5）；
    - 非属性增强（回体/零用钱/熟练度/暴击等）或未命中则返回空字典，下游自动回落至实锤静态表。
    """
    if not enh_line or base_id <= 0:
        return {}
    s = re.sub(r"\s+", "", str(enh_line))
    if base_id in _TIER1_PER_DIM_STAT_BASE_IDS:
        m = _RE_ENH_EXTRA_PER_DIM.search(s)
        if m:
            v = int(m.group(1))
            if 1 <= v <= 60:
                return {"enh_extra_per_dim": v}
        return {}
    if base_id in _TIER1_SINGLE_STAT_BASE_IDS:
        m = _RE_ENH_EXTRA_STAT_AFTER.search(s) or _RE_ENH_EXTRA_STAT_BEFORE.search(s)
        if m:
            v = int(m.group(1))
            if 1 <= v <= 150:
                return {"enh_extra_gain": v}
    return {}


def _split_title_and_body(content_lines: list[str], *, title_covered: bool = False) -> tuple[str, str]:
    """
    从清洗后的文本行中稳健分离标题行与正文：
    - 和歌「占星」超增强卡会用占星词条框完全盖掉原名称横幅（`title_covered=True`），
      此时绝不可把正文第 1 行错拆成 `title`（否则首行里的 `+72`/`+30`/`+10%`/`110零用钱` 会从 `body` 丢失！）；
    - 抵御卡片顶部残影/角标/纯数字噪点把真实标题顶到第 2 行的问题（如低清压测实锤 `['话8:10', '弹跳专注', ...]`）。
    """
    if not content_lines:
        return "", ""
    if title_covered:
        return "", " ".join(content_lines)
    ln0 = content_lines[0].strip()
    c0 = _RE_CLEAN_SPACE.sub("", ln0)
    ln0_is_strong_title = len(c0) <= 10 and any(tok in c0 for tok in _STRONG_TITLE_TOKENS)
    # 若首行本身就是完整正文句（如标题横幅未识出或被遮挡），直接整体归为正文防吞首行数值
    if (not ln0_is_strong_title) and (
        _looks_like_orig_card_body_start(ln0, c0)
        or ("。" in ln0)
        or ("," in ln0 or "，" in ln0)
        or (len(c0) >= 11)
        or bool(_RE_PLUS_NUM.search(ln0))
    ):
        return "", " ".join(content_lines)
    if len(content_lines) == 1:
        return content_lines[0], ""
    ln1 = content_lines[1].strip()
    c1 = _RE_CLEAN_SPACE.sub("", ln1)
    ln0_has_zh = any("\u4e00" <= ch <= "\u9fff" for ch in c0)
    ln0_looks_garbage = (
        (not ln0_has_zh)
        or (":" in ln0 or "：" in ln0)
        or (len(c0) <= 2 and not any(k in c0 for k in ("专注", "暴涨", "猛增")))
    )
    ln1_is_strong_title = len(c1) <= 10 and any(tok in c1 for tok in _STRONG_TITLE_TOKENS)
    if ln0_looks_garbage and ln1_is_strong_title and not ln0_is_strong_title:
        return ln1, " ".join(content_lines[2:])
    return ln0, " ".join(content_lines[1:])


def match_gacha_card_from_text(
    raw_lines: list[str],
    *,
    tier_color: str = "unknown",
    price_override: Optional[int] = None,
) -> dict[str, Any]:
    """
    纯文本闭集匹配单张扭蛋卡（标题 + 正文双路交叉核验），便于离线单测与复用。
    返回字典：
      {
        "matched": bool,
        "base_cfg_id": int,
        "cfg_id": int,
        "upgrade_tier": int,
        "price": Optional[int],
        "title": str,
        "body": str,
        "tier_color": str,
        "reason": str,
      }
    """
    upgrade_tier, clean_lines, enh_line = _extract_upgrade_tier_and_clean_lines(raw_lines)
    ocr_price, content_lines = _extract_price_from_lines(clean_lines)
    price = int(price_override) if price_override is not None else ocr_price

    compact_enh = _RE_CLEAN_SPACE.sub("", enh_line)
    has_astro_box = "占星" in compact_enh
    title, body = _split_title_and_body(content_lines, title_covered=has_astro_box)
    card_title = _normalize_gacha_card_title(title)
    full_txt = f"{title} {body}".strip()
    compact_title = _RE_CLEAN_SPACE.sub("", title)
    compact_full = _RE_CLEAN_SPACE.sub("", full_txt)
    # 合并空白并剥离雪原建筑 PPA 紫色/火焰泡泡（兼顾漏认 `+` 与误认 `十`），同时作为干净的 card_desc
    card_desc, ppa_bubbles = strip_blizzard_ppa_bubbles(body)
    body_ns = re.sub(r"\s+", "", card_desc)
    enh_ns = re.sub(r"\s+", "", enh_line)
    plus_cnt = _count_title_pluses(title)
    nums_plus = [int(x) for x in _RE_PLUS_NUM.findall(body_ns)]
    plus_ranges = [
        (int(a), int(b))
        for a, b in _RE_RANGE_PLUS.findall(body_ns)
        if 1 <= int(a) < int(b) <= 300
    ]
    pcts = [int(x) for x in _RE_PCT_NUM.findall(body_ns)]

    base_id = 0
    reason = ""
    unmatched_reason = "unmatched_card_text"
    visual_override: Optional[dict[str, Any]] = None
    explicit_inferred_spec: Optional[dict[str, Any]] = None

    # ── 1. 笔记继承 T0 真神彩蛋 (#82) ──
    if ("笔记" in compact_full) and any(k in compact_full for k in ("计算", "继承", "触发", "直接")):
        base_id = 82
        reason = "note_egg_82"

    # ── 2. 随机换位置彩蛋 (#76) ──
    elif ("位置" in compact_full) and any(k in compact_full for k in ("球员位置", "新位置", "随机", "适应")):
        base_id = 76
        reason = "position_egg_76"

    # ── 2.5 最高优先级拦截：消耗所有精力系列（精力转换-X #1119~1124 / X专注 #108~112），绝不可被下方普通升级包抢走！ ──
    # 2026-12-11 实机铁证（trans_id_list={112, 1112}）：增强款词条为「[增强] 不需消耗所有精力」，直接豁免耗光精力副作用！
    elif (
        any(k in compact_full for k in ("消耗所有精力", "消耗全部精力", "所有精力", "全部精力"))
        or ("精力转换" in compact_title)
        or ("专注" in compact_title)
    ) and ("恢复" not in compact_title) and ("精力补充" not in compact_title) and ("恢复所有精力" not in compact_full) and ("恢复全部精力" not in compact_full):
        dim = _extract_stat_dim(title) or _extract_stat_dim(body)
        if dim is not None:
            d_off, st_id = dim
            stat_cn = _STAT_CN_BY_OFFSET[d_off]
            enh_and_body_compact = _RE_CLEAN_SPACE.sub("", f"{enh_line} {body}")
            enh_no_drain = (upgrade_tier >= 1) and any(
                k in enh_and_body_compact
                for k in ("不需消耗", "无需消耗", "无需耗尽", "不耗尽", "不再消耗", "不消耗所有精力", "不消耗全部精力", "免消耗")
            )
            if ("精力转换" in compact_title) or ("训练等级" in compact_full) or ("等级+" in compact_full):
                base_id = 1119 + d_off
                m_lv = re.search(r"等级\s*\+\s*([123])", body_ns)
                lv_up = int(m_lv.group(1)) if m_lv else 2
                if enh_no_drain:
                    reason = f"no_drain_enh_convert_lv{lv_up}"
                    visual_override = {
                        "drain_all_ps": False,
                        "no_drain_ps": True,
                        "stat": 0,
                        "gain": 0,
                        "foc_idx": d_off + 1,
                        "foc_up": lv_up,
                        "short": f"🔵免耗体·{d_off + 1}号{stat_cn}Lv+{lv_up}",
                    }
                else:
                    extra_conv_g = 40 if upgrade_tier >= 2 else 0
                    m_conv_g = re.search(r"\+\s*(\d{2,3})", enh_ns) if upgrade_tier >= 2 else None
                    if m_conv_g:
                        gv_c = int(m_conv_g.group(1))
                        if 15 <= gv_c <= 80:
                            extra_conv_g = gv_c
                    reason = f"drain_ps_convert_lv{lv_up}"
                    visual_override = {
                        "drain_all_ps": True,
                        "stat": st_id if extra_conv_g > 0 else 0,
                        "gain": extra_conv_g,
                        "foc_idx": d_off + 1,
                        "foc_up": lv_up,
                        "short": (
                            f"⚠️耗光体·{d_off + 1}号{stat_cn}Lv+{lv_up}&+{extra_conv_g}"
                            if extra_conv_g > 0
                            else f"⚠️耗光体·{d_off + 1}号{stat_cn}Lv+{lv_up}"
                        ),
                    }
            else:
                # X专注：108 投射 / 109 弹跳 / 110 防守 / 111 体能 / 112 运控（增强款 1108..1112，超增强款免耗体且精力+30）
                base_id = (108 + d_off) if d_off < 5 else 1124
                gain_v = next((n for n in nums_plus if n >= 20), 48)
                if enh_no_drain:
                    extra_ps_heal = 0
                    if upgrade_tier >= 2:
                        m_ph = re.search(r"(?:精力|体力)\s*\+\s*(\d{1,2})", enh_ns)
                        extra_ps_heal = int(m_ph.group(1)) if m_ph else 30
                    reason = f"no_drain_enh_focus_stat{gain_v}"
                    visual_override = {
                        "drain_all_ps": False,
                        "no_drain_ps": True,
                        "stat": st_id,
                        "gain": gain_v,
                        "foc_idx": 0,
                        "foc_up": 0,
                        "short": (
                            f"🔵免耗体·{stat_cn}+{gain_v}&+{extra_ps_heal}体"
                            if extra_ps_heal > 0
                            else f"🔵免耗体·{stat_cn}+{gain_v}"
                        ),
                    }
                    if extra_ps_heal > 0:
                        visual_override["extra_ps_heal"] = extra_ps_heal
                else:
                    reason = f"drain_ps_focus_stat{gain_v}"
                    visual_override = {
                        "drain_all_ps": True,
                        "stat": st_id,
                        "gain": gain_v,
                        "foc_idx": 0,
                        "foc_up": 0,
                        "short": f"⚠️耗光体·{stat_cn}+{gain_v}",
                    }

    # ── 2.6 雪原负代价彩蛋「极光献祭」（#30901：两项推荐属性各+78，立刻扣40精力且4回合训练精力消耗+10%）──
    # 必须在下方第 13 条常规「推荐属性」前拦截，避免漏算 -40 精力与 4 回合耗体 +10% 代价
    elif (
        ("极光献祭" in compact_title)
        or (
            ("推荐属性" in compact_full or ("两项" in compact_full and "属性" in compact_full))
            and ("扣除" in compact_full or "扣" in compact_full)
            and ("精力" in compact_full or "体力" in compact_full)
            and ("消耗" in compact_full or "回合" in compact_full)
        )
    ):
        base_id = 30901
        per_v = next((n for n in nums_plus if 30 <= n <= 160), 78)
        m_ps_drop = re.search(r"扣除\s*(\d{1,3})\s*(?:点)?(?:精力|体力)", body_ns)
        ps_drop = int(m_ps_drop.group(1)) if m_ps_drop else 40
        m_turns = re.search(r"(\d{1,2})\s*(?:回合|天)", body_ns)
        cost_turns = int(m_turns.group(1)) if m_turns else 4
        cost_pct = next((p for p in pcts if 5 <= p <= 50), 10)
        reason = "blizzard_aurora_sacrifice_30901"
        visual_override = {
            "stat": 0,
            "gain": per_v * 2,
            "rec_two_stats": True,
            "ps_gain": -ps_drop,
            "train_ps_cost_pct": cost_pct,
            "train_ps_cost_turns": cost_turns,
            "short": f"🌈极光献祭·双推+{per_v}(-{ps_drop}体)",
        }

    # ── 2.7 雪原负代价双维蛋「以寒淬骨」（#30307 紫蛋：体能、意识各+60，本局精力上限-15）──
    # 必须在下方第 16 条单属性直加前拦截，避免被误认作单维体能蛋 #13/#19 而漏算意识与精力上限；
    # 严禁将金蛋「以寒淬骨+」（#30308：体能意识各+105、上限-20、原价100）硬凑成 #30307：
    # 命中金蛋特征时保持 base_id=0，由 gasha_card 带着剥离紫泡后的 card_desc 与 inferred_spec 干净上报。
    elif (
        ("以寒淬骨" in compact_title)
        or (
            "体能" in compact_full
            and "意识" in compact_full
            and bool(re.search(r"(?:精力|体力)上限\s*[-－—]\s*\d{1,2}", body_ns))
        )
    ):
        per_v = next((n for n in nums_plus if 20 <= n <= 180), 60)
        m_cap_drop = re.search(r"(?:精力|体力)上限\s*[-－—]\s*(\d{1,2})", body_ns)
        cap_drop = int(m_cap_drop.group(1)) if m_cap_drop else 15
        is_gold_cold_temper_plus = (
            plus_cnt >= 1
            or tier_color == "gold"
            or per_v >= 85
            or cap_drop >= 18
            or (price is not None and price >= 95)
        )
        if is_gold_cold_temper_plus:
            base_id = 0
            unmatched_reason = "blizzard_new_card_cold_temper_plus"
            explicit_inferred_spec = {
                "stats": [104, 106],
                "per_stat_gain": per_v,
                "ps_cap_delta": -cap_drop,
            }
        else:
            base_id = 30307
            reason = "blizzard_cold_temper_30307"
            visual_override = {
                "stat": 0,
                "stats": (104, 106),
                "gain": per_v * 2,
                "ps_cap_delta": -cap_drop,
                "short": f"🟣体能意识各+{per_v}(上限-{cap_drop})",
            }

    # ── 2.8 雪原紫卡「高端购物」（#30311：步行街金色和彩色扭蛋出现概率+5%，扭蛋价格+15）──
    elif (
        ("高端购物" in compact_title)
        or (
            ("扭蛋" in compact_full)
            and ("概率" in compact_full)
            and ("扭蛋价格" in compact_full or "价格+" in compact_full or "价格＋" in compact_full)
        )
    ):
        base_id = 30311
        prob_v = next((p for p in pcts if 1 <= p <= 50), 5)
        m_padd = re.search(r"价格\s*[+＋]\s*(\d{1,3})", body_ns)
        price_add_v = int(m_padd.group(1)) if m_padd else 15
        reason = "blizzard_luxury_shopping_30311"
        visual_override = {
            "stat": 0,
            "gain": 0,
            "gasha_high_tier_prob_pct": prob_v,
            "gasha_price_add": price_add_v,
            "short": f"🟣金彩率+{prob_v}%(蛋价+{price_add_v})",
        }

    # ── 3. 六维训练升级包系列 (#40..57，不耗体常规升级包) ──
    elif ("升级包" in compact_title) or ("训练等级" in compact_full and ("+1" in compact_full or "+2" in compact_full or "+3" in compact_full)):
        dim = _extract_stat_dim(title) or _extract_stat_dim(body)
        if dim is not None:
            d_off, _ = dim
            # 优先用正文「训练等级+N」或属性直加 +20/+30/+40 交叉锁定档位（不怕标题漏读 +）
            lv_up = 0
            m_lv = re.search(r"训练等级\s*\+\s*([123])", body_ns)
            if m_lv:
                lv_up = int(m_lv.group(1))
            elif 40 in nums_plus or plus_cnt >= 2 or tier_color == "gold":
                lv_up = 3
            elif 30 in nums_plus or plus_cnt == 1 or tier_color == "purple":
                lv_up = 2
            elif 20 in nums_plus or tier_color == "blue":
                lv_up = 1
            else:
                lv_up = min(3, max(1, plus_cnt + 1))
            base_id = (40 if lv_up == 1 else (46 if lv_up == 2 else 52)) + d_off
            reason = f"upgrade_pack_lv{lv_up}"

    # ── 4. 锁训暴涨 / 猛增系列 (#104/#105/#10143/#10144) ──
    elif (
        any(
            k in compact_full
            for k in (
                "不再能从训练获得",
                "不再能从训练中获得",
                "无法从训练获得",
                "不能从训练获得",
                "无法再从训练中获得",
                "无法再获得",
                "不能从训练中获得",
                "意识禁止",
                "防守禁止",
            )
        )
        or (("暴涨" in compact_title or "猛增" in compact_title) and _extract_stat_dim(title) is not None)
    ):
        dim = _extract_stat_dim(title) or _extract_stat_dim(body)
        if dim is not None:
            _, st_id = dim
            is_one_week = ("1周" in compact_full) or ("一周" in compact_full) or ("7天" in compact_full) or (100 in nums_plus) or ("猛增" in compact_title)
            # 容错识别正文 200 vs 250（防御 WinRT OCR 把「获得」二字读偏成「茯得/荻得」而漏掉「获得200」导致误退回旧版 +250）
            has_body_200 = bool(re.search(r"(?<!\d)200(?!\d)", body_ns))
            has_body_250 = bool(re.search(r"(?<!\d)250(?!\d)", body_ns))
            if st_id == 106:
                base_id = 10143 if is_one_week else 104
                if (not is_one_week) and has_body_200 and not has_body_250:
                    visual_override = {"exact_base_gain": 200}
                reason = "lock_train_106"
            elif st_id == 103:
                if is_one_week:
                    base_id = 10144
                elif ("获得200" in compact_full) or (200 in nums_plus and 250 not in nums_plus) or (has_body_200 and not has_body_250):
                    base_id = 30057
                else:
                    base_id = 105
                reason = "lock_train_103"
            if base_id in (104, 105, 30057) and (
                upgrade_tier >= 2
                or any(k in compact_enh for k in ("仍可获得", "仍可从训练", "不禁止", "取消锁", "解除"))
            ):
                visual_override = dict(visual_override or {})
                visual_override["no_lock_train"] = True

    # ── 5. 破限满体蛋 (#107 / 雪原 #30059「精力补充」) 与持续回体系列 (#22/#23/#24) ──
    elif ("精力补充" in compact_title) or (
        ("精力上限" in compact_full or "体力上限" in compact_full)
        and any(k in compact_full for k in ("回满", "恢复满", "补满", "上限+10", "恢复所有精力", "恢复全部精力", "所有精力", "全部精力"))
    ):
        base_id = 107
        reason = "ps_cap_full_107"
    elif ("精力恢复" in compact_title) or (
        any(k in compact_full for k in ("恢复精力", "精力恢复", "精力+", "体力恢复", "立刻恢复", "立即恢复", "立即回", "立刻回"))
        and any(k in compact_full for k in ("每天", "每日", "持续", "4天", "5天", "回合"))
    ):
        if (90 in nums_plus) or ("90" in body_ns) or (30 in nums_plus) or plus_cnt >= 2 or tier_color == "gold":
            base_id = 24
        elif (60 in nums_plus) or ("60" in body_ns) or (20 in nums_plus) or plus_cnt == 1 or tier_color == "purple":
            base_id = 23
        else:
            base_id = 22
        reason = "ps_regen_egg"
        if upgrade_tier >= 1 and enh_line:
            # 实机铁证（1024 增强款·精力恢复++）：[增强] 额外获取20精力上限；和歌超增强（11024）：精力上限+40
            # Issue #27 实测补充：蓝蛋增强可能为「额外恢复全部精力/回满精力」
            enh_plus_body = f"{enh_ns}{body_ns}"
            m_cap = re.search(
                r"(?:额外(?:获取|获得|提升|增加)?\s*\+?\s*(\d{1,2})\s*(?:点)?(?:精力|体力)上|(?:精力|体力)上限\s*(?:\+|提升|增加|再加)\s*(\d{1,2}))",
                enh_plus_body,
            )
            enh_ovr: dict[str, Any] = {}
            if m_cap:
                cap_v = int(m_cap.group(1) or m_cap.group(2))
                if 5 <= cap_v <= 55:
                    enh_ovr["extra_ps_cap"] = cap_v
            if any(k in compact_enh for k in ("回满", "恢复满", "全部精力", "所有精力", "补满")):
                enh_ovr["full_ps_heal"] = True
            if enh_ovr:
                visual_override = enh_ovr

    # ── 6. 必定成功扭蛋（挂载 state_id=205，原版 4 天训练必定成功，闭集兜底防同帧连抽 OCR 连坐失败）──
    elif ("必定成功" in compact_full) and ("属性" not in compact_title):
        base_id = 205
        m_days = re.search(r"([1-5])\s*(?:天|回合)", body_ns)
        ss_days = int(m_days.group(1)) if m_days else 4
        reason = "sure_success_205"
        visual_override = {
            "sure_success_days": ss_days,
            "short": f"🔰必定成功({ss_days}天)",
        }

    # ── 7. 预支 300 金（打工-60）(#10151) 与 额外零用钱/周六补助 (#58/#59/#60) ──
    elif ("300" in compact_full) and any(k in compact_full for k in ("打工", "超前", "预支", "透支", "零用钱", "零花钱")):
        base_id = 10151
        reason = "advance_300_gold_10151"
        if upgrade_tier >= 1 and compact_enh:
            ovr_151: dict[str, Any] = {}
            m_eg = re.search(r"(?:额外|再)(?:获得|获取|增加|得)\+?(\d{2,3})(?:零用钱|零花钱|金)?", compact_enh)
            if m_eg:
                eg_v = int(m_eg.group(1))
                if 20 <= eg_v <= 600:
                    ovr_151["extra_gold"] = eg_v
            if upgrade_tier >= 2 or any(k in compact_enh for k in ("打工不减益", "取消打工减益", "无打工减益", "打工无减益", "不减益")):
                ovr_151["no_work_penalty"] = True
            if ovr_151:
                visual_override = ovr_151
    elif ("额外零用钱" in compact_title) or any(
        k in compact_full for k in ("每周六", "每个周六", "周六补助", "零用钱补助", "周六获得", "周六开始", "额外零用钱")
    ):
        if (110 in nums_plus) or ("110" in body_ns) or ("120" in body_ns) or plus_cnt >= 2 or tier_color == "gold":
            base_id = 60
        elif (80 in nums_plus) or ("80" in body_ns) or plus_cnt == 1 or tier_color == "purple":
            base_id = 59
        else:
            base_id = 58
        reason = "sat_gold_subsidy"
        if upgrade_tier == 1 and compact_enh:
            m_sg = re.search(r"(?:额外|再)(?:获得|获取|增加|得)\+?(\d{2,3})(?:零用钱|零花钱|金)?", compact_enh)
            if m_sg:
                sg_v = int(m_sg.group(1))
                if 10 <= sg_v <= 120:
                    visual_override = {"extra_sat_gold": sg_v}

    # ── 8. 器材熟练度暴涨拉满 (#99/#100) 与 +30 系列 (#25/#26/#27) ──
    elif "熟练度" in compact_full:
        if any(k in compact_full for k in ("满级", "拉满", "达到100", "提升至100", "最大", "暴涨", "100")):
            if ("2件" in compact_full) or ("两件" in compact_full) or ("2个" in compact_full) or plus_cnt >= 1 or tier_color == "gold":
                base_id = 100
            else:
                base_id = 99
            reason = "trammel_max_99_100"
        else:
            if any(k in compact_full for k in ("全部", "所有", "全器材")) or plus_cnt >= 2 or tier_color == "gold":
                base_id = 27
            elif ("2件" in compact_full) or ("两件" in compact_full) or ("2个" in compact_full) or plus_cnt == 1 or tier_color == "purple":
                base_id = 26
            else:
                base_id = 25
            reason = "trammel_plus30"

    # ── 9. 器材暴击永久提升 (#28/#29/#30) ──
    elif "暴击" in compact_full and ("器材" in compact_full or "暴击" in compact_title):
        if (20 in pcts) or plus_cnt >= 2 or tier_color == "gold":
            base_id = 30
        elif (10 in pcts) or plus_cnt == 1 or tier_color == "purple":
            base_id = 29
        else:
            base_id = 28
        reason = "equip_crit_perm"

    # ── 10. 训练增强 / 训练加成永久主属性 (#31/#32/#33) ──
    elif ("训练增强" in compact_title) or ("训练加成" in compact_title) or ("主属性" in compact_full and "训练" in compact_full):
        if (3 in nums_plus) or ("3点" in compact_full) or plus_cnt >= 2 or tier_color == "gold":
            base_id = 33
        elif (2 in nums_plus) or ("2点" in compact_full) or plus_cnt == 1 or tier_color == "purple":
            base_id = 32
        else:
            base_id = 31
        _classic_te_title = (not compact_title) or ("训练增强" in compact_title) or ("训练加成" in compact_title)
        _te_side = bool(plus_ranges) or any(k in compact_full for k in _GENERIC_SIDE_EFFECT_KW)
        reason = "train_enhance_perm" if (_classic_te_title and not _te_side) else "train_enhance_perm_approx"

    # ── 11. 延迟满足 / 蓄势待发 (#97/#98) ──
    elif (
        ("延迟满足" in compact_title)
        or ("延迟满足" in compact_full)
        or ("蓄势待发" in compact_title)
        or (("5天" in compact_full or "五天" in compact_full) and ("全属性" in compact_full or "所有属性" in compact_full or "全队" in compact_full))
    ):
        if (20 in nums_plus) or ("20" in body_ns) or plus_cnt >= 1 or tier_color == "gold":
            base_id = 98
        else:
            base_id = 97
        reason = "delayed_all_stat_97_98"
        if upgrade_tier >= 2 or any(k in compact_enh for k in ("立即生效", "立刻生效")):
            visual_override = {"immediate": True}

    # ── 12. 小游戏强化 (#95/#96) ──
    elif "小游戏" in compact_full:
        if (30 in nums_plus) or ("30" in body_ns) or plus_cnt >= 1 or tier_color == "gold":
            base_id = 96
        else:
            base_id = 95
        reason = "minigame_boost_95_96"

    # ── 12.5 雪原单推随机区间蛋「冰湖冬钓 / 冰湖冬钓+ / 冰湖冬钓++」（#30303 金卡实锤：随机1项推荐属性 +36~128）──
    # 必须在第 13 条经典双推前拦截，防止 `+A ~ B` 下限撞车老双推 15/24/36 导致误映 1125/1126/1127 与众包伪共识污染
    elif (
        ("冰湖冬钓" in compact_title)
        or (
            "推荐属性" in compact_full
            and (
                "1项" in compact_full
                or "一项" in compact_full
                or (bool(plus_ranges) and "两项" not in compact_full and "2项" not in compact_full)
            )
        )
    ):
        base_id = 30303
        rng_lo, rng_hi = plus_ranges[0] if plus_ranges else (0, 0)
        if rng_lo > 0 and rng_hi > rng_lo:
            rng_avg = int(round((rng_lo + rng_hi) / 2.0))
            is_gold_ice = (rng_lo == 36 and rng_hi == 128) or (plus_cnt >= 2) or (tier_color == "gold")
            is_purp_ice = (not is_gold_ice) and (rng_lo >= 20 or plus_cnt == 1 or tier_color == "purple")
            tier_ico_ice = "✨" if is_gold_ice else ("🟣" if is_purp_ice else "🔵")
            est_orig_p = 100 if is_gold_ice else (80 if is_purp_ice else 60)
            # 仅已双证实锤的金卡 30303 (+36~128) 给精确 reason；蓝/紫版及未知区间严格标 *_approx，
            # 保证本地 HUD 按实读区间精准算 EV，同时严禁以 gold 上报众包词典。
            if "冰湖冬钓" in compact_title and rng_lo == 36 and rng_hi == 128:
                reason = "blizzard_ice_fishing_30303"
            else:
                reason = "blizzard_rec1_range_approx"
            visual_override = {
                "stat": 0,
                "gain": rng_avg,
                "gain_min": rng_lo,
                "gain_max": rng_hi,
                "rec_one_stat": True,
                "orig_price": est_orig_p,
                "short": f"{tier_ico_ice}随机1推+{rng_lo}~{rng_hi}",
            }
        else:
            # OCR 漏读区间上限时仍绝不归类为双推，按单推近似保守估值并禁报 gold
            per_v_ice = next((n for n in nums_plus if 8 <= n <= 160), 36)
            is_gold_ice = (per_v_ice >= 30) or (plus_cnt >= 2) or (tier_color == "gold")
            is_purp_ice = (not is_gold_ice) and (per_v_ice >= 20 or plus_cnt == 1 or tier_color == "purple")
            tier_ico_ice = "✨" if is_gold_ice else ("🟣" if is_purp_ice else "🔵")
            est_orig_p = 100 if is_gold_ice else (80 if is_purp_ice else 60)
            reason = "blizzard_rec1_range_approx"
            visual_override = {
                "stat": 0,
                "gain": per_v_ice,
                "gain_min": 0,
                "gain_max": 0,
                "rec_one_stat": True,
                "orig_price": est_orig_p,
                "short": f"{tier_ico_ice}随机1推+{per_v_ice}起",
            }

    # ── 13. 推荐属性 / 两项推荐属性系列 (#1125蓝+15 / #1126紫+24 / #1127金+36，官方图鉴实锤) ──
    elif (
        ("推荐属性" in compact_full) or ("两项" in compact_full and "属性" in compact_full)
    ) and not plus_ranges:
        per_v = next((n for n in nums_plus if 8 <= n <= 90), 0)
        if (per_v >= 30) or plus_cnt >= 2 or tier_color == "gold":
            base_id = 1127
        elif (per_v >= 20) or plus_cnt == 1 or tier_color == "purple":
            base_id = 1126
        else:
            base_id = 1125
        # 精确经典双推模板 vs 近似兜底分层：
        # 仅当标题属于经典双推名（不含雪原单推区间蛋「冰湖冬钓」）且全文不含代价/状态/特殊机制关键词时，
        # 才标精确模板可参与众包 gold 投票；否则仅留作本地 HUD 近似估值，严禁以 gold 上报。
        _title_ns = re.sub(r"\s+", "", title)
        _classic_rec2_title = (not compact_title) or any(k in _title_ns for k in ("推荐属性", "专属"))
        _side_effect_kw = _GENERIC_SIDE_EFFECT_KW + ("永久",)
        _has_side_effect = any(k in compact_full for k in _side_effect_kw)
        reason = (
            "recommended_two_stats"
            if (_classic_rec2_title and not _has_side_effect)
            else "recommended_two_stats_approx"
        )
        if per_v > 0 and upgrade_tier < 2:
            tot_g = per_v * 2
            tier_ico = "✨" if base_id == 1127 else ("🟣" if base_id == 1126 else "🔵")
            visual_override = {
                "stat": 0,
                "gain": tot_g,
                "short": f"{tier_ico}双维各+{per_v}",
            }

    # ── 14. 随机单属性 +80 (#106) ──
    elif ("随机" in compact_full) and ((80 in nums_plus) or ("80" in body_ns) or tier_color == "gold") and not plus_ranges:
        base_id = 106
        reason = "rand_stat_80_106"

    # ── 15. 全属性 / 多维属性直加 (#1:+4 / #2:+6 / #3:+10，官方图鉴实锤) ──
    elif any(k in compact_full for k in ("全属性", "所有属性", "多维属性")):
        if (10 in nums_plus) or plus_cnt >= 2 or tier_color == "gold":
            base_id = 3
        elif (6 in nums_plus) or plus_cnt == 1 or tier_color == "purple":
            base_id = 2
        else:
            base_id = 1
        _classic_all_title = (not compact_title) or any(k in compact_title for k in ("全属性", "多维属性"))
        _all_side = bool(plus_ranges) or any(k in compact_full for k in _GENERIC_SIDE_EFFECT_KW)
        reason = "all_stat_1_2_3" if (_classic_all_title and not _all_side) else "all_stat_1_2_3_approx"

    # ── 16. 六维单属性直加系列 (#4..9蓝+30 / #10..15紫+48 / #16..21金+72 / #113..118彩+100) ──
    else:
        dim = _extract_stat_dim(title) or _extract_stat_dim(body)
        if dim is not None and any(k in compact_full for k in ("增加", "提升", "主力", "属性")):
            d_off, _ = dim
            # 优先以正文精确属性数值 / 巨幅提升交叉锁定（彻底免疫 OCR 漏读/多读 `+`）
            if (100 in nums_plus) or ("巨幅" in compact_full) or plus_cnt >= 3 or tier_color == "rainbow":
                base_id = 113 + d_off
                reason = "stat_direct_rainbow_100"
            elif (72 in nums_plus) or plus_cnt == 2 or tier_color == "gold":
                base_id = 16 + d_off
                reason = "stat_direct_gold_72"
            elif (48 in nums_plus) or plus_cnt == 1 or tier_color == "purple":
                base_id = 10 + d_off
                reason = "stat_direct_purple_48"
            elif (30 in nums_plus) or tier_color == "blue":
                base_id = 4 + d_off
                reason = "stat_direct_blue_30"
            if base_id > 0:
                _title_has_dim = (not compact_title) or (_extract_stat_dim(title) is not None)
                _body_dim_cnt = sum(1 for kw in _STAT_CN_BY_OFFSET if kw in body_ns)
                _direct_side = bool(plus_ranges) or (_body_dim_cnt >= 2) or any(k in compact_full for k in _GENERIC_SIDE_EFFECT_KW)
                if (not _title_has_dim) or _direct_side:
                    reason = f"{reason}_approx"
        elif (
            "随机" in compact_full
            and "属性" in compact_full
            and nums_plus
            and not any(bad in compact_full for bad in ("消耗", "不再", "无法", "减少", "降低", "扣"))
        ):
            # 通用正向随机属性蛋兜底（严拒任何含负面词的未知卡）
            g_val = max(nums_plus)
            if 15 <= g_val <= 150:
                base_id = 106
                reason = "generic_rand_stat_fallback"
                visual_override = {
                    "stat": 0,
                    "gain": g_val,
                    "short": f"✨随机属性+{g_val}",
                }

    inferred_spec = (
        dict(explicit_inferred_spec)
        if isinstance(explicit_inferred_spec, dict)
        else _infer_gasha_card_spec_from_text(
            title=card_title,
            card_desc=card_desc,
            tier_color=tier_color,
            price=price,
            nums_plus=nums_plus,
            plus_ranges=plus_ranges,
            visual_override=visual_override,
        )
    )

    if base_id <= 0:
        out_unmatched: dict[str, Any] = {
            "matched": False,
            "base_cfg_id": 0,
            "cfg_id": 0,
            "upgrade_tier": upgrade_tier,
            "price": price,
            "ocr_price": ocr_price,
            "title": title,
            "card_title": card_title,
            "body": body,
            "card_desc": card_desc,
            "enh_line": enh_line,
            "tier_color": tier_color,
            "reason": unmatched_reason,
            "confidence": 0.0,
        }
        if inferred_spec:
            out_unmatched["inferred_spec"] = inferred_spec
        return out_unmatched

    cfg_id = _compose_upgraded_cfg_id(base_id, upgrade_tier)
    # 常规增强款（tier=1）：若 OCR 已清晰读出 `[增强] 额外获得...` 的精确属性增量，直传给下游估值器避免依赖近似倍率
    if upgrade_tier == 1 and enh_line:
        tier1_enh_extra = _extract_tier1_enh_extra_from_text(enh_line, base_id)
        if tier1_enh_extra:
            visual_override = dict(visual_override or {})
            visual_override.update(tier1_enh_extra)
    # 4/5 位基础 ID 在增强/超增强时同步把 upgrade_tier 写入 visual_override，确保下游估值器零丢失
    if upgrade_tier >= 1 and base_id >= 1000:
        if visual_override is None:
            visual_override = {"upgrade_tier": upgrade_tier}
        else:
            visual_override = dict(visual_override)
            visual_override["upgrade_tier"] = upgrade_tier
    out = {
        "matched": True,
        "base_cfg_id": base_id,
        "cfg_id": cfg_id,
        "upgrade_tier": upgrade_tier,
        "price": price,
        "ocr_price": ocr_price,
        "title": title,
        "card_title": card_title,
        "body": body,
        "card_desc": card_desc,
        "enh_line": enh_line,
        "tier_color": tier_color,
        "reason": reason,
        "confidence": _estimate_gasha_ocr_confidence(reason, title=title, body=body),
    }
    if visual_override is not None:
        out["visual_override"] = visual_override
    if inferred_spec:
        out["inferred_spec"] = inferred_spec
    return out


def _estimate_gasha_ocr_confidence(reason: str, *, title: str = "", body: str = "") -> float:
    """根据闭集匹配规则给出保守可信度分数（模糊/近似兜底严禁 >= 0.85，防污染公共词典）。"""
    r = str(reason or "").strip()
    if not r or r == "unmatched_card_text":
        return 0.0
    if r in ("generic_rand_stat_fallback", "recommended_two_stats_approx") or r.endswith(("_approx", "_fallback")):
        return 0.65
    if title.strip() or body.strip():
        return 0.94
    return 0.90


def _ocr_price_button_fallback(crop, eng: locr.LocalOcrEngine) -> Optional[int]:
    """当整卡 OCR 未读出底部价格时，对卡片底部价格框做一次 ~10ms 单行快扫补救。"""
    cw, ch = crop.size
    if cw < 40 or ch < 40:
        return None
    btn = crop.crop((int(cw * 0.14), int(ch * 0.78), int(cw * 0.86), int(ch * 0.96)))
    res = eng.recognize_text(btn, single_line=True)
    lns = list(res.get("lines") or [])
    if not lns and res.get("text"):
        lns = [str(res.get("text"))]
    p, _ = _extract_price_from_lines([_normalize_card_text_line(x) for x in lns])
    return p


def parse_gacha_chain_frame(
    frame: Any,
    *,
    ocr_engine: Optional[locr.LocalOcrEngine] = None,
    base_pool: Optional[list[dict]] = None,
    target_slots: Optional[set[int] | list[int] | tuple[int, ...]] = None,
    allow_partial_unknown_fallback: bool = False,
) -> dict[str, Any]:
    """
    解析单帧扭蛋三选一画面，返回标准化 `gashapon_list`（3 张卡全高置信通过才 `ok=True`）。

    增量单槽位模式（2026-12-11 实机 6/6 铁证：连抽只替换被买走的那 1 个槽位，另外 2 张旧卡原地保留）：
    - 当传入有效 3 卡基线 `base_pool`（idx 1..3 齐全）与非空真子集 `target_slots`（如 `{2}`）时，
      未变更槽位直接深拷贝继承 `base_pool` 日志真值（精确 cfg_id/price/mates，零误识且免受长文案旧卡白底门禁连坐），
      仅对 `target_slots` 中的 1（或 2）张新卡调用 RapidOCR（耗时从 ~600ms 降至 ~200ms）；
    - 当无有效基线或 `target_slots` 覆盖全部 3 槽时，自动执行全 3 卡 OCR。

    返回：
      {
        "ok": bool,
        "reason": str,
        "mode": "incremental" | "full",
        "ocr_slots": list[int],
        "gashapon_list": list[dict],   # idx 1..3，与 edu_state_machine.state["gashapon_list"] 同构
        "cards": list[dict],           # 逐卡诊断详情
        "elapsed_ms": float,
      }
    """
    t0 = time.perf_counter()
    if Image is None or frame is None:
        return {"ok": False, "reason": "no_frame", "mode": "full", "ocr_slots": [], "gashapon_list": [], "cards": [], "elapsed_ms": 0.0}

    try:
        norm = sc.normalize_game_frame(frame)
        if norm is None:
            return {"ok": False, "reason": "normalize_failed", "mode": "full", "ocr_slots": [], "gashapon_list": [], "cards": [], "elapsed_ms": 0.0}
        rgb = norm.convert("RGB")
    except Exception as exc:
        return {
            "ok": False,
            "reason": f"frame_error:{type(exc).__name__}",
            "mode": "full",
            "ocr_slots": [],
            "gashapon_list": [],
            "cards": [],
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
        }

    w, h = rgb.size
    if w < 640 or h < 360:
        return {
            "ok": False,
            "reason": "frame_too_small",
            "mode": "full",
            "ocr_slots": [],
            "gashapon_list": [],
            "cards": [],
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
        }

    # 检查是否满足单/双脏槽位增量解析条件
    base_by_idx: dict[int, dict] = {}
    if isinstance(base_pool, (list, tuple)) and len(base_pool) == 3:
        for pos, item in enumerate(base_pool, 1):
            if isinstance(item, dict) and int(item.get("cfg_id", 0) or 0) > 0:
                slot_i = int(item.get("idx", pos) or pos)
                if 1 <= slot_i <= 3:
                    base_by_idx[slot_i] = dict(item)
    clean_targets = {int(s) for s in (target_slots or ()) if isinstance(s, int) and 1 <= int(s) <= 3}
    use_incremental = (len(base_by_idx) == 3) and bool(clean_targets) and (len(clean_targets) < 3)
    ocr_slots_set = clean_targets if use_incremental else {1, 2, 3}
    parse_mode = "incremental" if use_incremental else "full"

    boxes = _compute_three_card_boxes(w, h)
    crops = [rgb.crop(bx) for bx in boxes]

    # 1. 极速白底卡板门禁（<2ms）：确保扭蛋卡已经翻出且未被结算弹窗遮挡
    #    增量模式下要求全部目标新卡 >= 0.42 且全帧至少 2 张卡 >= 0.42（免疫未变更长文案增强旧卡误杀）
    white_ratios = [_check_card_white_panel_ratio(c) for c in crops]
    if use_incremental:
        targets_ok = all(white_ratios[s - 1] >= 0.42 for s in ocr_slots_set)
        scene_ok = targets_ok and (sum(1 for r in white_ratios if r >= 0.42) >= 2)
    else:
        scene_ok = sum(1 for r in white_ratios if r >= 0.42) >= 3
    if not scene_ok:
        return {
            "ok": False,
            "reason": "not_gacha_card_scene",
            "mode": parse_mode,
            "ocr_slots": sorted(ocr_slots_set),
            "gashapon_list": [],
            "cards": [{"idx": i + 1, "white_ratio": round(r, 3)} for i, r in enumerate(white_ratios)],
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
        }

    eng = ocr_engine if ocr_engine is not None else locr.get_default_ocr_engine()
    if eng is None:
        return {
            "ok": False,
            "reason": "ocr_unavailable",
            "mode": parse_mode,
            "ocr_slots": sorted(ocr_slots_set),
            "gashapon_list": [],
            "cards": [],
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
        }

    cards_diag: list[dict[str, Any]] = []
    g_list: list[dict[str, Any]] = []
    all_ok = True

    for idx, crop in enumerate(crops, 1):
        if use_incremental and idx not in ocr_slots_set:
            kept = dict(base_by_idx[idx])
            kept["idx"] = idx
            kept["bought"] = 0
            g_list.append(kept)
            cards_diag.append({
                "idx": idx,
                "matched": True,
                "reused": True,
                "cfg_id": int(kept.get("cfg_id", 0) or 0),
                "price": int(kept.get("price", 0) or 0),
                "mates": int(kept.get("mates", 0) or 0),
                "white_ratio": round(white_ratios[idx - 1], 3),
                "reason": "reused_from_base_pool",
            })
            continue

        tier_color = _classify_card_tier_color(crop)
        mates_cnt = _detect_card_teammate_capsule(crop)
        ocr_res = eng.recognize_text(crop)
        if not ocr_res.get("ok") and not (ocr_res.get("lines") or []):
            all_ok = False
            cards_diag.append({
                "idx": idx,
                "matched": False,
                "reason": f"ocr_failed:{ocr_res.get('error', '')}",
                "tier_color": tier_color,
                "mates": mates_cnt,
            })
            continue
        raw_lines = list(ocr_res.get("lines") or [])
        if not raw_lines and ocr_res.get("text"):
            raw_lines = [str(ocr_res.get("text"))]

        parsed = match_gacha_card_from_text(raw_lines, tier_color=tier_color)
        if parsed["price"] is None:
            fb_p = _ocr_price_button_fallback(crop, eng)
            if fb_p is not None:
                parsed = match_gacha_card_from_text(raw_lines, tier_color=tier_color, price_override=fb_p)

        parsed["idx"] = idx
        parsed["mates"] = mates_cnt
        parsed["white_ratio"] = round(white_ratios[idx - 1], 3)
        parsed["raw_lines"] = raw_lines
        cards_diag.append(parsed)

        if not parsed["matched"] or parsed["price"] is None:
            if (
                allow_partial_unknown_fallback
                and use_incremental
                and parsed.get("reason") == "unmatched_card_text"
                and bool(raw_lines)
            ):
                fallback_price = parsed["price"]
                if fallback_price is None:
                    fallback_price = {"blue": 60, "purple": 80, "gold": 100, "rainbow": 120}.get(tier_color, 80)
                tier_ico_u = {"blue": "🔵", "purple": "🟣", "gold": "🟡", "rainbow": "🌈"}.get(tier_color, "❓")
                title_u = str(parsed.get("title") or "").strip()[:6]
                short_u = f"{tier_ico_u}未收录·{title_u}" if title_u else f"{tier_ico_u}未收录新卡"
                parsed["partial_unknown_fallback"] = True
                g_list.append({
                    "idx": idx,
                    "cfg_id": 39999,
                    "price": int(fallback_price),
                    "bought": 0,
                    "mates": mates_cnt,
                    "is_manager": False,
                    "visual_ocr": True,
                    "visual_override": {
                        "visual_unknown": True,
                        "short": short_u,
                    },
                })
            else:
                all_ok = False
        else:
            item_g: dict[str, Any] = {
                "idx": idx,
                "cfg_id": int(parsed["cfg_id"]),
                "price": int(parsed["price"]),
                "bought": 0,
                "mates": mates_cnt,
                "is_manager": False,
                "visual_ocr": True,
            }
            if parsed.get("visual_override"):
                item_g["visual_override"] = dict(parsed["visual_override"])
            g_list.append(item_g)

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
    used_partial_fallback = any(bool(c.get("partial_unknown_fallback")) for c in cards_diag)
    known_ok_cnt = sum(1 for c in cards_diag if c.get("matched"))
    if not all_ok or len(g_list) != 3 or (used_partial_fallback and known_ok_cnt == 0):
        return {
            "ok": False,
            "reason": "partial_or_unmatched_cards",
            "mode": parse_mode,
            "ocr_slots": sorted(ocr_slots_set),
            "gashapon_list": [],
            "cards": cards_diag,
            "elapsed_ms": elapsed_ms,
        }

    return {
        "ok": True,
        "reason": "partial_unknown_fallback" if used_partial_fallback else "ok",
        "mode": parse_mode,
        "ocr_slots": sorted(ocr_slots_set),
        "gashapon_list": g_list,
        "cards": cards_diag,
        "elapsed_ms": elapsed_ms,
    }


def _is_blizzard_state(state: Optional[dict]) -> bool:
    """兼容判断状态机 dict 是否处于雪原剧本（coach_catalogs.is_blizzard_chapter 接收整数 chapter_cfg_id）。"""
    return isinstance(state, dict) and is_blizzard_chapter(state.get("chapter_cfg_id", 5))


def get_blizzard_unknown_gacha_slots(state: Optional[dict]) -> list[dict[str, Any]]:
    """
    返回当前雪原扭蛋池中「尚未被静态实锤表或同会话内存学习缓存覆盖」的 30xxx 槽位列表。
    - 非雪原剧本（ch5）恒返回 []，确保老剧本 0 触发、0 开销；
    - 已命中静态表 BLIZZARD_GASHAPON_ID_MAP、state["blizzard_gasha_learned_map"] 或自带有效 visual_override 的槽位自动跳过。
    """
    if not _is_blizzard_state(state):
        return []
    g_list = state.get("gashapon_list") or []
    if not g_list:
        return []
    learned_map = state.get("blizzard_gasha_learned_map") if isinstance(state.get("blizzard_gasha_learned_map"), dict) else {}
    unknowns: list[dict[str, Any]] = []
    for pos, g in enumerate(g_list, 1):
        if not isinstance(g, dict):
            continue
        try:
            cid = int(g.get("cfg_id", 0) or 0)
            idx = int(g.get("idx", pos) or pos)
        except (TypeError, ValueError):
            continue
        if not (1 <= idx <= 3) or not (30000 <= cid < 40000):
            continue
        trans_ids = g.get("trans_id_list")
        if resolve_blizzard_gashapon_base_id(cid) is not None:
            continue
        if resolve_blizzard_gashapon_base_and_tier(cid, trans_id_list=trans_ids)[0] is not None:
            continue
        try:
            if crowd_dict.lookup_overlay_blizzard_gasha(cid, trans_id_list=trans_ids) is not None:
                continue
            ov_spec = crowd_dict.lookup_overlay_gasha_spec(cid, chapter_family="blizzard", trans_id_list=trans_ids)
            if isinstance(ov_spec, dict) and not ov_spec.get("provisional"):
                continue
        except Exception:
            pass
        vis_ovr = g.get("visual_override") if isinstance(g.get("visual_override"), dict) else None
        if vis_ovr and (
            int(vis_ovr.get("resolved_base_id", 0) or 0) > 0
            or int(vis_ovr.get("gain", 0) or 0) > 0
            or int(vis_ovr.get("sure_success_days", 0) or 0) > 0
        ):
            continue
        learned_entry = learned_map.get(cid)
        if learned_entry is None:
            learned_entry = learned_map.get(str(cid))
        if isinstance(learned_entry, int) and learned_entry > 0:
            continue
        if isinstance(learned_entry, dict) and int(
            learned_entry.get("base_cfg_id") or learned_entry.get("resolved_base_id") or 0
        ) > 0:
            continue
        unknowns.append({
            "idx": idx,
            "cfg_id": cid,
            "price": int(g.get("price", 0) or 0),
            "mates": int(g.get("mates", 0) or 0),
        })
    return unknowns


def build_blizzard_gacha_pool_sig(state: Optional[dict]) -> tuple:
    """构造雪原当前扭蛋池指纹，用于按需 OCR 回调前严格校验仍在同一轮池内、防切轮误写。"""
    if not isinstance(state, dict):
        return ()
    g_list = state.get("gashapon_list") or []
    return (
        int(state.get("chapter_cfg_id", 5) or 5),
        int(state.get("exp_round", 0) or 0),
        int(state.get("round", 0) or 0),
        int(state.get("gasha_refresh_cnt", 0) or 0),
        int(state.get("gasha_select_cnt", 0) or 0),
        tuple(
            (
                int(g.get("idx", pos) or pos),
                int(g.get("cfg_id", 0) or 0),
                int(g.get("price", 0) or 0),
            )
            for pos, g in enumerate(g_list, 1)
            if isinstance(g, dict)
        ),
    )


def parse_blizzard_unknown_gacha_frame(
    frame: Any,
    *,
    base_pool: list[dict],
    target_slots: set[int] | list[int] | tuple[int, ...],
    ocr_engine: Optional[locr.LocalOcrEngine] = None,
    foreground_verified: bool = False,
) -> dict[str, Any]:
    """
    雪原未知 30xxx 单/双槽按需增量 OCR：
    - 仅对 `target_slots`（未收录 30xxx 槽位）跑 OCR；
    - 日志已给出该槽的精确 `cfg_id`/`price`/`mates`，因此不要求底部价格 OCR 必过，且严禁覆写日志原字段；
    - 多槽未知时允许部分槽位先命中先回填（不连坐），剩余未命中槽由控制器在重试窗内继续补救。
    """
    t0 = time.perf_counter()
    if Image is None or frame is None:
        return {
            "ok": False,
            "all_resolved": False,
            "reason": "no_frame",
            "mode": "blizzard_unknown_incremental",
            "ocr_slots": [],
            "resolved_by_idx": {},
            "cards": [],
            "elapsed_ms": 0.0,
        }

    try:
        norm = sc.normalize_game_frame(frame)
        if norm is None:
            return {
                "ok": False,
                "all_resolved": False,
                "reason": "normalize_failed",
                "mode": "blizzard_unknown_incremental",
                "ocr_slots": [],
                "resolved_by_idx": {},
                "cards": [],
                "elapsed_ms": 0.0,
            }
        rgb = norm.convert("RGB")
    except Exception as exc:
        return {
            "ok": False,
            "all_resolved": False,
            "reason": f"frame_error:{type(exc).__name__}",
            "mode": "blizzard_unknown_incremental",
            "ocr_slots": [],
            "resolved_by_idx": {},
            "cards": [],
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
        }

    w, h = rgb.size
    if w < 640 or h < 360:
        return {
            "ok": False,
            "all_resolved": False,
            "reason": "frame_too_small",
            "mode": "blizzard_unknown_incremental",
            "ocr_slots": [],
            "resolved_by_idx": {},
            "cards": [],
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
        }

    base_by_idx: dict[int, dict] = {}
    if isinstance(base_pool, (list, tuple)):
        for pos, item in enumerate(base_pool, 1):
            if isinstance(item, dict) and int(item.get("cfg_id", 0) or 0) > 0:
                slot_i = int(item.get("idx", pos) or pos)
                if 1 <= slot_i <= 3:
                    base_by_idx[slot_i] = dict(item)
    ocr_slots_set = {
        int(s)
        for s in (target_slots or ())
        if isinstance(s, int) and 1 <= int(s) <= 3 and int(s) in base_by_idx
    }
    if not ocr_slots_set:
        return {
            "ok": False,
            "all_resolved": True,
            "reason": "no_target_slots",
            "mode": "blizzard_unknown_incremental",
            "ocr_slots": [],
            "resolved_by_idx": {},
            "cards": [],
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
        }

    boxes = _compute_three_card_boxes(w, h)
    crops = [rgb.crop(bx) for bx in boxes]
    white_ratios = [_check_card_white_panel_ratio(c) for c in crops]
    # 至少 2 张卡板已就绪且至少 1 个目标未知槽已翻出才放行；单目标槽未就绪不连坐其它目标槽
    ready_targets = [s for s in sorted(ocr_slots_set) if white_ratios[s - 1] >= 0.42]
    if not ready_targets or sum(1 for r in white_ratios if r >= 0.42) < 2:
        return {
            "ok": False,
            "all_resolved": False,
            "reason": "not_gacha_card_scene",
            "mode": "blizzard_unknown_incremental",
            "ocr_slots": sorted(ocr_slots_set),
            "resolved_by_idx": {},
            "cards": [{"idx": i + 1, "white_ratio": round(r, 3)} for i, r in enumerate(white_ratios)],
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
        }

    eng = ocr_engine if ocr_engine is not None else locr.get_default_ocr_engine()
    if eng is None:
        return {
            "ok": False,
            "all_resolved": False,
            "reason": "ocr_unavailable",
            "mode": "blizzard_unknown_incremental",
            "ocr_slots": sorted(ocr_slots_set),
            "resolved_by_idx": {},
            "cards": [],
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
        }

    resolved_by_idx: dict[int, dict[str, Any]] = {}
    card_observations_by_idx: dict[int, dict[str, Any]] = {}
    cards_diag: list[dict[str, Any]] = []

    for idx in sorted(ocr_slots_set):
        orig_item = base_by_idx[idx]
        orig_cid = int(orig_item.get("cfg_id", 0) or 0)
        orig_price = int(orig_item.get("price", 0) or 0)
        orig_mates = int(orig_item.get("mates", 0) or 0)
        if white_ratios[idx - 1] < 0.42:
            cards_diag.append({
                "idx": idx,
                "orig_cfg_id": orig_cid,
                "matched": False,
                "reason": "slot_white_ratio_low",
                "white_ratio": round(white_ratios[idx - 1], 3),
            })
            continue

        crop = crops[idx - 1]
        tier_color = _classify_card_tier_color(crop)
        ocr_res = eng.recognize_text(crop)
        if not ocr_res.get("ok") and not (ocr_res.get("lines") or []):
            cards_diag.append({
                "idx": idx,
                "orig_cfg_id": orig_cid,
                "matched": False,
                "reason": f"ocr_failed:{ocr_res.get('error', '')}",
                "tier_color": tier_color,
                "white_ratio": round(white_ratios[idx - 1], 3),
            })
            continue
        raw_lines = list(ocr_res.get("lines") or [])
        if not raw_lines and ocr_res.get("text"):
            raw_lines = [str(ocr_res.get("text"))]

        # 日志已给出精确价格，直接 price_override 透传，不要求底部价格 OCR 必过且绝不篡改原价/原mates/原cfg_id
        parsed = match_gacha_card_from_text(raw_lines, tier_color=tier_color, price_override=orig_price)
        ocr_price = parsed.get("ocr_price")
        if ocr_price is None and foreground_verified:
            try:
                ocr_price = _ocr_price_button_fallback(crop, eng)
            except Exception:
                ocr_price = None
        price_aligned = (ocr_price is not None) and (int(ocr_price) == orig_price)
        price_mismatch = (orig_price >= 0) and (ocr_price is not None) and (int(ocr_price) != orig_price)
        parsed["idx"] = idx
        parsed["orig_cfg_id"] = orig_cid
        parsed["mates"] = orig_mates
        parsed["ocr_price"] = ocr_price
        parsed["price_aligned"] = price_aligned
        parsed["price_mismatch"] = price_mismatch
        parsed["white_ratio"] = round(white_ratios[idx - 1], 3)
        parsed["raw_lines"] = raw_lines
        if price_mismatch:
            # 日志有有效 orig_price 且 OCR 读出冲突价格：严禁填入 resolved_by_idx、写学习表或上报 gasha_ocr（宁漏勿错）
            parsed["matched"] = False
            parsed["reason"] = "price_mismatch"
            cards_diag.append(parsed)
            continue
        cards_diag.append(parsed)

        if parsed.get("matched") and int(parsed.get("base_cfg_id", 0) or 0) > 0:
            base_id = int(parsed["base_cfg_id"])
            upg_tier = int(parsed.get("upgrade_tier", 0) or 0)
            ovr = dict(parsed.get("visual_override") or {})
            ovr["resolved_base_id"] = base_id
            if upg_tier >= 1:
                ovr["upgrade_tier"] = upg_tier
            resolved_by_idx[idx] = {
                "idx": idx,
                "orig_cfg_id": orig_cid,
                "base_cfg_id": base_id,
                "upgrade_tier": upg_tier,
                "price": orig_price,
                "ocr_price": ocr_price,
                # 语义：True=OCR 价格与日志对齐；None=OCR 未读出价格（允许局部遮挡下本地参考）；False=显式冲突（硬拦）
                "price_aligned": True if price_aligned else None,
                "mates": orig_mates,
                "visual_override": ovr,
                "reason": str(parsed.get("reason") or ""),
                "title": str(parsed.get("title") or ""),
                "tier_color": str(tier_color),
                "confidence": float(parsed.get("confidence", 0.0) or 0.0),
                "foreground_verified": bool(foreground_verified),
            }

        # gasha_card 解耦采集候选（同时覆盖未命中老母本的全新雪原蛋如 30308 以寒淬骨+）：
        # 严格执行四重防误截之 UI 结构 + 价格一致 + 剥离紫泡文本层门禁，前景焦点在 emit 处再次硬闸核验。
        c_title = str(parsed.get("card_title") or _normalize_gacha_card_title(str(parsed.get("title") or "")))
        c_desc = str(parsed.get("card_desc") or normalize_gacha_card_desc(str(parsed.get("body") or "")))
        if (
            price_aligned
            and c_title
            and c_desc
            and not crowd_dict.is_polluted_gasha_ocr_title(c_title, cfg_id=orig_cid)
            and crowd_dict.is_safe_card_title(c_title)
            and crowd_dict.is_safe_card_desc(c_desc)
        ):
            raw_rsn = str(parsed.get("reason") or "")
            raw_base = int(parsed.get("base_cfg_id", 0) or 0)
            # 仅确定性老模板且不违反雪原专属新蛋隔离时才附带 base_cfg_id；新雪原蛋绝不强凑近亲母本
            safe_base_id = (
                raw_base
                if (
                    parsed.get("matched")
                    and raw_base > 0
                    and not crowd_dict.is_approx_gasha_ocr_reason(raw_rsn)
                    and not (crowd_dict.is_blizzard_exclusive_gasha_id(orig_cid) and raw_base < 30000)
                )
                else 0
            )
            card_conf = float(parsed.get("confidence", 0.0) or 0.0)
            if card_conf <= 0.0:
                card_conf = 0.90 if price_aligned else 0.70
            card_obs: dict[str, Any] = {
                "idx": idx,
                "orig_cfg_id": orig_cid,
                "price": orig_price,
                "ocr_price": int(ocr_price),
                "price_aligned": True,
                "ui_anchor_verified": True,
                "foreground_verified": bool(foreground_verified),
                "upgrade_tier": int(parsed.get("upgrade_tier", 0) or 0),
                "tier_color": str(tier_color),
                "card_title": c_title,
                "card_desc": c_desc,
                "reason": raw_rsn,
                "confidence": round(min(1.0, card_conf), 4),
            }
            if safe_base_id > 0:
                card_obs["base_cfg_id"] = safe_base_id
            if isinstance(parsed.get("inferred_spec"), dict) and parsed["inferred_spec"]:
                card_obs["inferred_spec"] = dict(parsed["inferred_spec"])
            card_observations_by_idx[idx] = card_obs

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
    any_resolved = bool(resolved_by_idx)
    all_resolved = len(resolved_by_idx) == len(ocr_slots_set)
    return {
        "ok": any_resolved,
        "all_resolved": all_resolved,
        "reason": "ok" if all_resolved else ("partial_resolved" if any_resolved else "unmatched_unknown_slots"),
        "mode": "blizzard_unknown_incremental",
        "ocr_slots": sorted(ocr_slots_set),
        "resolved_by_idx": resolved_by_idx,
        "card_observations_by_idx": card_observations_by_idx,
        "foreground_verified": bool(foreground_verified),
        "cards": cards_diag,
        "elapsed_ms": elapsed_ms,
    }


def emit_visual_blizzard_gasha_card_observations(
    state: dict,
    card_observations_by_idx: dict[int, dict[str, Any]],
    *,
    expected_pool_sig: Optional[tuple] = None,
    foreground_verified: Optional[bool] = None,
) -> int:
    """
    将通过四重防误截硬闸与雪原 PPA 紫泡剥离的未知扭蛋卡面观测写入状态机 `_crowd_events`（`type='gasha_card'`）：
    1. 前景焦点硬闸：抓帧瞬间游戏主窗口必须位于系统前台焦点；
    2. 日志状态 + UI 结构锚点硬闸：仍在雪原扭蛋非过期池视图、池指纹一致、白底模板与日志 price 一致；
    3. 仅未知 ID 触发：静态表与 overlay（blizzard_gashapon / 非 provisional gasha_specs）均未命中；
    4. 文本清洗与隐私闸门：合并空白并剥离 PPA 紫泡后的 `card_desc` 与 `card_title` 通过安全与反聊天过滤。
    返回成功写入的 `gasha_card` 事件条数。
    """
    if not _is_blizzard_state(state):
        return 0
    if state.get("gasha_pool_stale") or not isinstance(card_observations_by_idx, dict) or not card_observations_by_idx:
        return 0
    if expected_pool_sig is not None and build_blizzard_gacha_pool_sig(state) != expected_pool_sig:
        return 0

    g_list = state.get("gashapon_list")
    if not isinstance(g_list, list) or not g_list:
        return 0

    emitted_cids = state.setdefault("_gasha_card_emitted_cids", set())
    if not isinstance(emitted_cids, set):
        emitted_cids = set()
        state["_gasha_card_emitted_cids"] = emitted_cids

    emitted = 0
    for pos, g in enumerate(g_list, 1):
        if not isinstance(g, dict):
            continue
        slot_i = int(g.get("idx", pos) or pos)
        entry = card_observations_by_idx.get(slot_i)
        if not isinstance(entry, dict):
            continue
        orig_cid = int(g.get("cfg_id", 0) or 0)
        entry_orig = int(entry.get("orig_cfg_id", 0) or 0)
        if orig_cid <= 0 or (entry_orig > 0 and entry_orig != orig_cid):
            continue
        if orig_cid in emitted_cids:
            continue

        # 硬闸 1：前景焦点
        eff_fg = bool(entry.get("foreground_verified", False)) if foreground_verified is None else bool(foreground_verified)
        if not eff_fg:
            continue

        # 硬闸 2：UI 结构锚点 + 日志 price 一致
        if not bool(entry.get("ui_anchor_verified", False)) or not bool(entry.get("price_aligned", False)):
            continue
        log_price = int(g.get("price", 0) or 0)
        ocr_price = entry.get("ocr_price")
        if ocr_price is None or int(ocr_price) != log_price:
            continue

        # 硬闸 3：仅静态表与 overlay 均未命中时触发
        trans_ids = [int(x) for x in (g.get("trans_id_list") or []) if isinstance(x, int) and x > 0]
        if 30000 <= orig_cid < 40000:
            st_base, _ = resolve_blizzard_gashapon_base_and_tier(orig_cid, trans_id_list=trans_ids)
            if st_base is not None:
                continue
            if crowd_dict.lookup_overlay_blizzard_gasha(orig_cid, trans_id_list=trans_ids) is not None:
                continue
            ov_spec = crowd_dict.lookup_overlay_gasha_spec(orig_cid, "blizzard", trans_id_list=trans_ids)
            if isinstance(ov_spec, dict) and not ov_spec.get("provisional"):
                continue
        else:
            continue

        # 硬闸 4 + 第 5 条真机排雷：再次规范化并剥离雪原 PPA 紫泡/火焰泡，拦截聊天文本与隐私串
        card_title = _normalize_gacha_card_title(str(entry.get("card_title") or ""))
        card_desc = normalize_gacha_card_desc(str(entry.get("card_desc") or ""))
        if (
            not card_title
            or not card_desc
            or crowd_dict.is_polluted_gasha_ocr_title(card_title, cfg_id=orig_cid)
            or not crowd_dict.is_safe_card_title(card_title)
            or not crowd_dict.is_safe_card_desc(card_desc)
        ):
            continue

        upg_t = int(entry.get("upgrade_tier", 0) or 0)
        if trans_ids and trans_ids[-1] == orig_cid and 1 <= len(trans_ids) <= 3:
            upg_t = len(trans_ids) - 1

        ev: dict[str, Any] = {
            "type": "gasha_card",
            "chapter_cfg_id": int(state.get("chapter_cfg_id", 6) or 6),
            "chapter_family": "blizzard",
            "round": int(state.get("exp_round") or state.get("round") or 0),
            "cfg_id": orig_cid,
            "price": log_price,
            "upgrade_tier": upg_t,
            "trans_id_list": trans_ids,
            "tier_color": str(entry.get("tier_color") or ""),
            "card_title": card_title,
            "card_desc": card_desc,
            "reason": str(entry.get("reason") or ""),
            "confidence": round(min(1.0, float(entry.get("confidence", 0.0) or 0.0)), 4),
            "foreground_verified": True,
            "ui_anchor_verified": True,
            "price_aligned": True,
        }
        base_id = int(entry.get("base_cfg_id", 0) or 0)
        if base_id > 0 and not (crowd_dict.is_blizzard_exclusive_gasha_id(orig_cid) and base_id < 30000):
            ev["base_cfg_id"] = base_id
        if isinstance(entry.get("inferred_spec"), dict) and entry["inferred_spec"]:
            ev["inferred_spec"] = dict(entry["inferred_spec"])

        crowd_dict.append_crowd_event(state, ev)
        emitted_cids.add(orig_cid)
        emitted += 1
    return emitted


def apply_visual_blizzard_unknown_gacha_to_state(
    state: dict,
    resolved_by_idx: dict[int, dict[str, Any]],
    *,
    expected_pool_sig: Optional[tuple] = None,
    foreground_verified: Optional[bool] = None,
) -> bool:
    """
    将雪原未知 30xxx 单槽 OCR 命中结果安全写入进程/状态机内存缓存并绑定回当前扭蛋槽：
    - 严格校验仍在雪原剧本、未处于连抽过期池且池指纹 `expected_pool_sig` 一致；
    - 严禁覆写日志原有的 `cfg_id`/`price`/`mates`，仅挂接 `visual_override` 并写入 `blizzard_gasha_learned_map`；
    - 同步记录脱敏诊断 `_gasha_blizzard_learned_diag`（供反馈定位后补充静态表，绝不写脏源码文件）；
    - 若命中 `base_cfg_id == 82`（笔记继承彩蛋），同步置 `note_egg_seen = True`。
    """
    if not _is_blizzard_state(state):
        return False
    if state.get("gasha_pool_stale") or not isinstance(resolved_by_idx, dict) or not resolved_by_idx:
        return False
    if expected_pool_sig is not None and build_blizzard_gacha_pool_sig(state) != expected_pool_sig:
        return False

    g_list = state.get("gashapon_list")
    if not isinstance(g_list, list) or not g_list:
        return False

    learned_map = state.setdefault("blizzard_gasha_learned_map", {})
    diag_map = state.setdefault("_gasha_blizzard_learned_diag", {})
    updated = False

    for pos, g in enumerate(g_list, 1):
        if not isinstance(g, dict):
            continue
        slot_i = int(g.get("idx", pos) or pos)
        entry = resolved_by_idx.get(slot_i)
        if not isinstance(entry, dict):
            continue
        orig_cid = int(g.get("cfg_id", 0) or 0)
        entry_orig = int(entry.get("orig_cfg_id", 0) or 0)
        base_id = int(entry.get("base_cfg_id", 0) or 0)
        if base_id <= 0 or not (30000 <= orig_cid < 40000):
            continue
        if entry_orig > 0 and entry_orig != orig_cid:
            continue
        # 显式价格冲突（price_aligned=False 或 price_mismatch=True）严禁本地绑定、写学习表或上报 gasha_ocr
        if entry.get("price_aligned") is False or bool(entry.get("price_mismatch", False)):
            continue
        raw_title = str(entry.get("title") or "")
        # 源头纵深防御：雪原专属新蛋族 (30301..30336) 严禁错映老扭蛋 ID (<30000)；污标题严禁落盘学习表与上报
        if crowd_dict.is_blizzard_exclusive_gasha_id(orig_cid) and base_id < 30000:
            continue
        if crowd_dict.is_polluted_gasha_ocr_title(raw_title, cfg_id=orig_cid):
            continue
        ovr = dict(entry.get("visual_override") or {})
        ovr["resolved_base_id"] = base_id
        upg_t = int(entry.get("upgrade_tier", 0) or 0)
        if upg_t >= 1:
            ovr["upgrade_tier"] = upg_t

        # 仅挂载 visual_override 与 visual_ocr 标记，严守原日志 cfg_id / price / mates 不变
        g["visual_override"] = ovr
        g["visual_ocr"] = True
        learned_map[orig_cid] = {
            "base_cfg_id": base_id,
            "visual_override": dict(ovr),
            "reason": str(entry.get("reason") or ""),
            "title": str(entry.get("title") or ""),
        }
        diag_map[orig_cid] = {
            "orig_cfg_id": orig_cid,
            "base_cfg_id": base_id,
            "price": int(g.get("price", 0) or 0),
            "tier_color": str(entry.get("tier_color") or ""),
            "reason": str(entry.get("reason") or ""),
            "title": str(entry.get("title") or ""),
        }
        if base_id == 82:
            state["note_egg_seen"] = True
        try:
            raw_title = str(entry.get("title") or "")
            raw_reason = str(entry.get("reason") or "")
            raw_conf = entry.get("confidence")
            if isinstance(raw_conf, (int, float)) and not isinstance(raw_conf, bool) and math.isfinite(float(raw_conf)):
                conf_val = float(raw_conf)
            else:
                conf_val = _estimate_gasha_ocr_confidence(
                    raw_reason,
                    title=raw_title,
                )
            eff_fg_ocr = (
                bool(foreground_verified)
                if foreground_verified is not None
                else bool(entry.get("foreground_verified", False))
            )
            if (
                eff_fg_ocr
                and conf_val >= crowd_dict.MIN_GASHA_OCR_CONFIDENCE
                and not crowd_dict.is_approx_gasha_ocr_reason(raw_reason)
                and not crowd_dict.is_polluted_gasha_ocr_title(raw_title, cfg_id=orig_cid)
            ):
                trans_ids = [int(x) for x in (g.get("trans_id_list") or []) if isinstance(x, int) and x > 0]
                eff_upg_t = upg_t
                if trans_ids and trans_ids[-1] == orig_cid and 1 <= len(trans_ids) <= 3:
                    eff_upg_t = len(trans_ids) - 1
                crowd_dict.append_crowd_event(state, {
                    "type": "gasha_ocr",
                    "chapter_cfg_id": int(state.get("chapter_cfg_id", 6) or 6),
                    "chapter_family": "blizzard",
                    "round": int(state.get("exp_round") or state.get("round") or 0),
                    "cfg_id": orig_cid,
                    "base_cfg_id": base_id,
                    "upgrade_tier": eff_upg_t,
                    "confidence": round(min(1.0, conf_val), 4),
                    "price": int(g.get("price", 0) or 0),
                    "trans_id_list": trans_ids,
                    "tier_color": str(entry.get("tier_color") or ""),
                    "title": raw_title,
                    "reason": raw_reason,
                })
        except Exception:
            pass
        updated = True

    if updated and not get_blizzard_unknown_gacha_slots(state):
        state["_blizzard_gasha_ocr_pending"] = False
    return updated


def apply_visual_gacha_pool_to_state(
    state: dict,
    gashapon_list: list[dict],
    *,
    expected_event_seq: Optional[int] = None,
) -> bool:
    """
    安全回填按需 OCR 识别出的连抽 3 卡到状态机 `state`：
    - 仅当仍处于同一个连抽过期池事件 (`gasha_is_continue=True`, `gasha_pool_stale=True`, 且 seq 一致) 时才写入；
    - 自动同步 `note_egg_seen`（若识别到 #82/#1082/#11082），清 `gasha_pool_stale = False` 与 `gasha_dirty_slots` 立即解锁精准角标。
    """
    if not isinstance(state, dict) or not gashapon_list or len(gashapon_list) != 3:
        return False
    if not state.get("gasha_is_continue") or not state.get("gasha_pool_stale"):
        return False
    cur_seq = int(state.get("gasha_chain_event_seq", 0) or 0)
    if expected_event_seq is not None and cur_seq != int(expected_event_seq):
        return False
    state["gashapon_list"] = [dict(x) for x in gashapon_list]
    state["gasha_pool_stale"] = False
    state["gasha_dirty_slots"] = set()
    state["gasha_last_bought_idx"] = 0
    for g in gashapon_list:
        gid_v = int(g.get("cfg_id", 0) or 0)
        if gid_v in (82, 1082, 11082) or (int(state.get("chapter_cfg_id", 5) or 5) in (6, 7) and gid_v in BLIZZARD_NOTE_EGG_CFG_IDS):
            state["note_egg_seen"] = True
    return True


class GachaChainAutoCaptureController:
    """
    零常驻开销的扭蛋视觉按需抓屏控制器（支持两类事件触发模式）：
    1. 连抽过期池 (`trigger_for_event`)：仅当状态机收到连抽过期池事件 (`gasha_is_continue=True, gasha_pool_stale=True`)
       时按需抓帧，支持单槽位增量 OCR (~200ms)；
    2. 雪原未知 30xxx 单槽学习 (`trigger_for_blizzard_unknown`)：仅当雪原剧本进入 `weekend_gashapon` 且存在未收录
       `30xxx` 槽位时按需抓帧，仅对未知槽跑 OCR，支持多未知槽部分命中先回填、离开视图立即取消；
    - 无常驻轮询线程；任一失败静默降级，绝不抛异常也不阻塞 UI/日志主线程。
    """

    def __init__(
        self,
        *,
        on_resolved: Optional[Callable[[int, list[dict], dict[str, Any]], None]] = None,
        on_diag: Optional[Callable[[dict[str, Any]], None]] = None,
        is_event_still_pending: Optional[Callable[[int], bool]] = None,
        get_parse_context: Optional[Callable[[int], tuple[Optional[list[dict]], Optional[set[int]]]]] = None,
        on_blizzard_unknown_resolved: Optional[Callable[[tuple, dict[int, dict[str, Any]], dict[str, Any]], None]] = None,
        on_blizzard_unknown_finished: Optional[Callable[[tuple, dict[str, Any]], None]] = None,
        is_blizzard_pool_still_pending: Optional[Callable[[tuple], bool]] = None,
        get_blizzard_parse_context: Optional[Callable[[tuple], tuple[Optional[list[dict]], Optional[set[int]]]]] = None,
        capture_fn: Optional[Callable[[], Any]] = None,
        is_foreground_fn: Optional[Callable[[], bool]] = None,
        ocr_engine: Optional[locr.LocalOcrEngine] = None,
        initial_delay_sec: float = 0.75,
        blizzard_initial_delay_sec: float = 0.35,
        retry_delay_sec: float = 0.50,
        max_attempts: int = 5,
        stale_probe_attempts: int = 8,
        stale_probe_interval_sec: float = 1.50,
    ) -> None:
        self.on_resolved = on_resolved
        self.on_diag = on_diag
        self.is_event_still_pending = is_event_still_pending
        self.get_parse_context = get_parse_context
        self.on_blizzard_unknown_resolved = on_blizzard_unknown_resolved
        self.on_blizzard_unknown_finished = on_blizzard_unknown_finished
        self.is_blizzard_pool_still_pending = is_blizzard_pool_still_pending
        self.get_blizzard_parse_context = get_blizzard_parse_context
        self.capture_fn = capture_fn
        self.is_foreground_fn = is_foreground_fn
        self.ocr_engine = ocr_engine
        self.initial_delay_sec = max(0.0, float(initial_delay_sec))
        self.blizzard_initial_delay_sec = max(0.0, float(blizzard_initial_delay_sec))
        self.retry_delay_sec = max(0.0, float(retry_delay_sec))
        self.max_attempts = max(1, int(max_attempts))
        self.stale_probe_attempts = max(0, int(stale_probe_attempts))
        self.stale_probe_interval_sec = max(0.0, float(stale_probe_interval_sec))
        self._lock = threading.Lock()
        self._wake_ev = threading.Event()
        self._gen = 0
        self._last_triggered_seq = 0
        self._last_blizzard_pool_sig: Optional[tuple] = None
        self._in_flight_blizzard_sig: Optional[tuple] = None
        self._last_diag: Optional[dict[str, Any]] = None
        self._closed = False

    def is_blizzard_pool_in_flight(self, pool_sig: Optional[tuple] = None) -> bool:
        with self._lock:
            if self._in_flight_blizzard_sig is None:
                return False
            if pool_sig is None:
                return True
            return self._in_flight_blizzard_sig == pool_sig

    def get_last_diagnostic(self) -> Optional[dict[str, Any]]:
        with self._lock:
            return dict(self._last_diag) if isinstance(self._last_diag, dict) else None

    def _record_diag(self, seq_i: int, attempt_i: int, parsed: dict[str, Any]) -> None:
        cards = parsed.get("cards") or []
        card_reasons: list[str] = []
        for idx, c in enumerate(cards, 1):
            if not isinstance(c, dict):
                continue
            c_idx = c.get("idx", idx)
            c_rsn = str(c.get("reason") or "")
            wr = c.get("white_ratio")
            if not c_rsn and wr is not None:
                c_rsn = f"wr={float(wr):.2f}"
            elif c_rsn and wr is not None and not c.get("matched") and c_rsn != "reused_from_base_pool":
                c_rsn = f"{c_rsn}(wr={float(wr):.2f})"
            card_reasons.append(f"#{c_idx}:{c_rsn}")
        diag = {
            "seq": int(seq_i),
            "attempt": int(attempt_i) + 1,
            "ok": bool(parsed.get("ok")),
            "reason": str(parsed.get("reason") or ""),
            "mode": str(parsed.get("mode") or ""),
            "ocr_slots": list(parsed.get("ocr_slots") or []),
            "elapsed_ms": float(parsed.get("elapsed_ms") or 0.0),
            "card_reasons": card_reasons[:3],
            "ts": round(time.time(), 2),
        }
        with self._lock:
            self._last_diag = diag
        if callable(self.on_diag):
            try:
                self.on_diag(dict(diag))
            except Exception:
                pass

    def _sleep_interruptible(self, sec: float, seq_i: int, gen_i: int) -> bool:
        """可被 cancel_pending/close 立即打断的等待；返回 False 表示期间已被取消或失效。"""
        rem = max(0.0, float(sec))
        if rem <= 0.0:
            return self._is_still_active(seq_i, gen_i)
        deadline = time.monotonic() + rem
        while True:
            if not self._is_still_active(seq_i, gen_i):
                return False
            left = deadline - time.monotonic()
            if left <= 0.0:
                return True
            self._wake_ev.wait(timeout=min(left, 0.25))
            if self._wake_ev.is_set():
                if not self._is_still_active(seq_i, gen_i):
                    return False

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._gen += 1
            self._last_triggered_seq = 0
            self._last_blizzard_pool_sig = None
            self._in_flight_blizzard_sig = None
        self._wake_ev.set()

    def cancel_pending(self) -> None:
        """退出扭蛋界面或日志已自行吐出新明牌时取消待执行的按需抓帧，并清零去重号防跨局冲突。"""
        with self._lock:
            self._gen += 1
            self._last_triggered_seq = 0
            self._last_blizzard_pool_sig = None
            self._in_flight_blizzard_sig = None
        self._wake_ev.set()

    def trigger_for_event(self, event_seq: int, *, delay_sec: Optional[float] = None) -> bool:
        """对新的连抽序列号发起一次异步按需抓帧；同一事件未取消前重复触发自动去重。"""
        seq_i = int(event_seq or 0)
        if seq_i <= 0:
            return False
        eff_delay = self.initial_delay_sec if delay_sec is None else max(0.0, float(delay_sec))
        with self._lock:
            if self._closed or seq_i == self._last_triggered_seq:
                return False
            self._last_triggered_seq = seq_i
            self._last_blizzard_pool_sig = None
            self._in_flight_blizzard_sig = None
            self._gen += 1
            gen_i = self._gen
            self._wake_ev.clear()
        th = threading.Thread(
            target=self._run_once,
            args=(seq_i, gen_i, eff_delay),
            name=f"GachaChainOCR-{seq_i}",
            daemon=True,
        )
        th.start()
        return True

    def trigger_for_blizzard_unknown(
        self,
        pool_sig: tuple,
        *,
        delay_sec: Optional[float] = None,
    ) -> bool:
        """对含未收录 30xxx 的雪原扭蛋池发起一次异步单槽按需抓帧；同池去重、离开视图自动取消。"""
        if not pool_sig:
            return False
        eff_delay = self.blizzard_initial_delay_sec if delay_sec is None else max(0.0, float(delay_sec))
        with self._lock:
            if self._closed or pool_sig == self._last_blizzard_pool_sig:
                return False
            self._last_blizzard_pool_sig = pool_sig
            self._in_flight_blizzard_sig = pool_sig
            self._last_triggered_seq = 0
            self._gen += 1
            gen_i = self._gen
        th = threading.Thread(
            target=self._run_blizzard_unknown_once,
            args=(pool_sig, gen_i, eff_delay),
            name="BlizzardGachaOCR",
            daemon=True,
        )
        th.start()
        return True

    def _is_still_active(self, seq_i: int, gen_i: int) -> bool:
        with self._lock:
            if self._closed or self._gen != gen_i:
                return False
        if callable(self.is_event_still_pending):
            try:
                return bool(self.is_event_still_pending(seq_i))
            except Exception:
                return False
        return True

    def _is_blizzard_still_active(self, pool_sig: tuple, gen_i: int) -> bool:
        with self._lock:
            if self._closed or self._gen != gen_i:
                return False
        if callable(self.is_blizzard_pool_still_pending):
            try:
                return bool(self.is_blizzard_pool_still_pending(pool_sig))
            except Exception:
                return False
        return True

    def _capture_frame(self) -> Any:
        if callable(self.capture_fn):
            return self.capture_fn()
        res = sc.capture_game_frame()
        if isinstance(res, dict):
            return res.get("image") if res.get("ok") else None
        return res

    def _check_game_foreground(self) -> bool:
        if callable(self.is_foreground_fn):
            try:
                return bool(self.is_foreground_fn())
            except Exception:
                return False
        if callable(self.capture_fn):
            # 注入了自定义 capture_fn（如离线单测）但未注入前台探针时，保守视为未确认前台
            return False
        try:
            return bool(sc.is_game_window_foreground())
        except Exception:
            return False

    def _run_blizzard_unknown_once(self, pool_sig: tuple, gen_i: int, delay_sec: float) -> None:
        last_parsed: dict[str, Any] = {"ok": False, "all_resolved": False, "reason": "cancelled"}
        collected_card_obs: dict[int, dict[str, Any]] = {}
        try:
            if delay_sec > 0:
                time.sleep(delay_sec)
            resolved_slots_done: set[int] = set()
            for attempt in range(self.max_attempts):
                if not self._is_blizzard_still_active(pool_sig, gen_i):
                    return
                base_pool_ctx = None
                target_slots_ctx = None
                if callable(self.get_blizzard_parse_context):
                    try:
                        ctx_pair = self.get_blizzard_parse_context(pool_sig)
                        if isinstance(ctx_pair, tuple) and len(ctx_pair) == 2:
                            base_pool_ctx, target_slots_ctx = ctx_pair
                    except Exception:
                        base_pool_ctx, target_slots_ctx = None, None
                rem_targets = {
                    int(s)
                    for s in (target_slots_ctx or ())
                    if isinstance(s, int) and 1 <= int(s) <= 3 and int(s) not in resolved_slots_done
                }
                if not base_pool_ctx or not rem_targets:
                    last_parsed = {"ok": bool(resolved_slots_done), "all_resolved": True, "reason": "no_target_slots"}
                    return
                fg_before = self._check_game_foreground()
                try:
                    frame = self._capture_frame()
                except Exception:
                    return
                if frame is None:
                    if attempt + 1 < self.max_attempts and self.retry_delay_sec > 0:
                        time.sleep(self.retry_delay_sec)
                        continue
                    return
                fg_verified = fg_before and self._check_game_foreground()
                parsed = parse_blizzard_unknown_gacha_frame(
                    frame,
                    base_pool=base_pool_ctx,
                    target_slots=rem_targets,
                    ocr_engine=self.ocr_engine,
                    foreground_verified=fg_verified,
                )
                if isinstance(parsed.get("card_observations_by_idx"), dict):
                    for k_obs, v_obs in parsed["card_observations_by_idx"].items():
                        if isinstance(v_obs, dict) and v_obs.get("foreground_verified"):
                            collected_card_obs[int(k_obs)] = dict(v_obs)
                if collected_card_obs:
                    parsed["card_observations_by_idx"] = dict(collected_card_obs)
                last_parsed = parsed
                self._record_diag(0, attempt, parsed)
                if parsed.get("ok") and parsed.get("resolved_by_idx"):
                    if not self._is_blizzard_still_active(pool_sig, gen_i):
                        return
                    newly_resolved = dict(parsed["resolved_by_idx"])
                    resolved_slots_done.update(int(k) for k in newly_resolved.keys())
                    if callable(self.on_blizzard_unknown_resolved):
                        try:
                            self.on_blizzard_unknown_resolved(pool_sig, newly_resolved, parsed)
                        except Exception:
                            pass
                    if parsed.get("all_resolved"):
                        return
                if (
                    parsed.get("reason") in ("not_gacha_card_scene", "unmatched_unknown_slots", "partial_resolved")
                    and attempt + 1 < self.max_attempts
                ):
                    if self.retry_delay_sec > 0:
                        time.sleep(self.retry_delay_sec)
                    continue
                return
        finally:
            should_notify_finish = False
            with self._lock:
                if self._in_flight_blizzard_sig == pool_sig and self._gen == gen_i:
                    self._in_flight_blizzard_sig = None
                    should_notify_finish = (not self._closed)
            if should_notify_finish and callable(self.on_blizzard_unknown_finished):
                final_payload = dict(last_parsed)
                if collected_card_obs and "card_observations_by_idx" not in final_payload:
                    final_payload["card_observations_by_idx"] = dict(collected_card_obs)
                try:
                    self.on_blizzard_unknown_finished(pool_sig, final_payload)
                except Exception:
                    pass

    def _run_once(self, seq_i: int, gen_i: int, delay_sec: float) -> None:
        if delay_sec > 0 and not self._sleep_interruptible(delay_sec, seq_i, gen_i):
            return
        total_budget = self.max_attempts + self.stale_probe_attempts
        ocr_fail_cnt = 0
        # 配置了 is_foreground_fn 或走实机抓帧时启用抓帧前后双前台校验（兼容仅注入 capture_fn 的离线单测）
        has_fg_guard = callable(self.is_foreground_fn) or not callable(self.capture_fn)
        for attempt in range(total_budget):
            if not self._is_still_active(seq_i, gen_i):
                return
            in_stale_probe = attempt >= self.max_attempts
            if has_fg_guard and not self._check_game_foreground():
                self._record_diag(seq_i, attempt, {"ok": False, "reason": "not_foreground", "elapsed_ms": 0.0})
                if attempt + 1 < total_budget:
                    wait_s = self.stale_probe_interval_sec if in_stale_probe else self.retry_delay_sec
                    if wait_s > 0 and not self._sleep_interruptible(wait_s, seq_i, gen_i):
                        return
                    continue
                break
            try:
                frame = self._capture_frame()
            except Exception:
                return
            if frame is None:
                if attempt + 1 < total_budget:
                    wait_s = self.stale_probe_interval_sec if in_stale_probe else self.retry_delay_sec
                    if wait_s > 0 and not self._sleep_interruptible(wait_s, seq_i, gen_i):
                        return
                    continue
                break
            if has_fg_guard and not self._check_game_foreground():
                self._record_diag(seq_i, attempt, {"ok": False, "reason": "not_foreground", "elapsed_ms": 0.0})
                if attempt + 1 < total_budget:
                    wait_s = self.stale_probe_interval_sec if in_stale_probe else self.retry_delay_sec
                    if wait_s > 0 and not self._sleep_interruptible(wait_s, seq_i, gen_i):
                        return
                    continue
                break
            base_pool_ctx = None
            dirty_slots_ctx = None
            if callable(self.get_parse_context):
                try:
                    ctx_pair = self.get_parse_context(seq_i)
                    if isinstance(ctx_pair, tuple) and len(ctx_pair) == 2:
                        base_pool_ctx, dirty_slots_ctx = ctx_pair
                except Exception:
                    base_pool_ctx, dirty_slots_ctx = None, None
            # 若前几轮快速尝试（或低频复探后首次进 OCR）遇单槽未收录新卡，在最后一次容忍窗启用增量未收录占位降级，
            # 防止单张未收录雪原新卡连坐导致另外 2 张已知卡的角标一起消失。
            allow_partial_fb = (ocr_fail_cnt >= max(1, self.max_attempts - 1)) or (attempt + 1 >= total_budget)
            parsed = parse_gacha_chain_frame(
                frame,
                ocr_engine=self.ocr_engine,
                base_pool=base_pool_ctx,
                target_slots=dirty_slots_ctx,
                allow_partial_unknown_fallback=allow_partial_fb,
            )
            self._record_diag(seq_i, attempt, parsed)
            if parsed.get("ok"):
                if not self._is_still_active(seq_i, gen_i):
                    return
                if callable(self.on_resolved):
                    try:
                        self.on_resolved(seq_i, parsed["gashapon_list"], parsed)
                    except Exception:
                        pass
                return
            rsn = str(parsed.get("reason") or "")
            if rsn == "not_gacha_card_scene":
                # 动画/特效/瞬态遮挡未过 <2ms 白底门禁：快速窗用 retry_delay_sec，超窗后降频至 stale_probe_interval_sec
                # 持续轻量探测直至画面稳定，彻底消除 Issue #72 2.75s 超时后永久锁死无角标问题。
                if attempt + 1 < total_budget:
                    wait_s = self.stale_probe_interval_sec if (attempt + 1 >= self.max_attempts) else self.retry_delay_sec
                    if wait_s > 0 and not self._sleep_interruptible(wait_s, seq_i, gen_i):
                        return
                    continue
                break
            if rsn == "partial_or_unmatched_cards":
                ocr_fail_cnt += 1
                # 进入 OCR 后若因翻牌半帧残影失败，最多再补试 max_attempts 次快速重读；仍失败则已在末尾走降级或退出
                if ocr_fail_cnt < self.max_attempts and attempt + 1 < total_budget:
                    if self.retry_delay_sec > 0 and not self._sleep_interruptible(self.retry_delay_sec, seq_i, gen_i):
                        return
                    continue
                break
            return
        # 全部快速重试 + 低频复探仍未解出时，不永久锁死 _last_triggered_seq（仅当仍为同一代次时清空），
        # 允许后续界面微动/状态刷新重新拉起恢复。
        with self._lock:
            if self._gen == gen_i and self._last_triggered_seq == seq_i:
                self._last_triggered_seq = 0
