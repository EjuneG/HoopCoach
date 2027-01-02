# -*- coding: utf-8 -*-
"""
store_visual_parser.py — 商店详情面板按需视觉 OCR 解析器与异步轮询控制器。

严格边界：
1. 100% 外部只读截图 + 本地 OCR，零进程内存读取、零模拟点击；
2. 零常驻性能开销：仅当游戏处于商店视图（STORE_VIEW_SUFFIXES）且当前货架存在
   未收录的可买 `item_id`（排除已实锤白神特供）时按需触发，所有商品已知时 0 截图 0 OCR；
3. 防错位铁律：日志 `items_data` 数组序与游戏 UI 左侧 2×3 货架排序并不一致，因此绝不按
   槽位下标盲映射；必须过「左侧四黄角选中格定位 + 右侧标题不撞已知商品名 + 实付单价一致
   + 剩余库存/原价筛选 + 未知候选项唯一性」多重护栏，多未知撞车时宁漏勿错、拒绝绑定与上报；
4. 负代价/未完全解析的复杂副作用仅允许本地近似参考（`approx=True`），严禁以 `gold` 上报众包词典。
"""
from __future__ import annotations

import copy
import json
import os
import re
import threading
import time
from typing import Any, Callable, Optional

import coach_catalogs as cc
import crowd_dict
import local_ocr as locr
import platform_compat as pc
import screen_capture as sc
import storage_io
from ev.primitives import (
    clean_store_item_display_name,
    get_store_item_meta,
    is_blizzard_chapter,
    is_store_item_buyable,
)
from hud_badges import compute_game_content_box
from visual_primitives import img_pixels

# =====================================================================
# 归一化 16:9 游戏画面 ROI（经实机普通态 + 火焰大幅提升态双图精确标定）
# =====================================================================

# 左侧 2×3 货架卡片格边界（互不重叠，专用于四黄角选框定位与选中格底栏读数）
STORE_GRID_COLS: tuple[tuple[float, float], ...] = (
    (0.155, 0.291),
    (0.293, 0.429),
    (0.431, 0.567),
)
STORE_GRID_ROWS: tuple[tuple[float, float], ...] = (
    (0.242, 0.530),
    (0.545, 0.835),
)
# 货架 >6 件滚动时左侧可视纵向扫描范围与单卡标准高度比例（以 16:9 内容盒高计）
STORE_GRID_SCAN_Y_RANGE: tuple[float, float] = (0.195, 0.885)
STORE_GRID_STD_SLOT_H: float = 0.289

# 右侧详情面板 ROI（16:9 客户区比例）
STORE_DETAIL_PANEL_ROI: tuple[float, float, float, float] = (0.650, 0.220, 0.950, 0.880)
STORE_DETAIL_TITLE_ROI: tuple[float, float, float, float] = (0.660, 0.230, 0.940, 0.345)
STORE_DETAIL_DESC_ROI: tuple[float, float, float, float] = (0.655, 0.540, 0.945, 0.695)
STORE_DETAIL_QTY_ROI: tuple[float, float, float, float] = (0.760, 0.700, 0.860, 0.770)
STORE_DETAIL_PRICE_ROI: tuple[float, float, float, float] = (0.720, 0.780, 0.900, 0.880)

# 六维属性名 -> (偏移 0..5, stat_id 101..106)
_STAT_NAME_MAP: dict[str, tuple[int, int]] = {
    "投射": (0, 101),
    "弹跳": (1, 102),
    "防守": (2, 103),
    "体能": (3, 104),
    "运控": (4, 105),
    "意识": (5, 106),
}

# =====================================================================
# 文本规整与效果正文正则族
# =====================================================================

_RE_PLUS_SPACED_DIGITS = re.compile(r"\+(\d)(?:\s+(\d))(?:\s+(\d))?(?=\s*(?:[^\d]|$))")
_RE_PURE_PPA_BUBBLE = re.compile(r"^\+\s*(\d{1,3})$")
_RE_TRAILING_PPA_BUBBLE = re.compile(r"(?:\s+\+\s*(\d{1,3}))\s*$")
_RE_PURE_INT = re.compile(r"(\d{1,4})")
_RE_FREE_TEXT = re.compile(r"(?:免费|FREE)", re.IGNORECASE)
_RE_BUY_ACTION_TEXT = re.compile(r"(?:购\s*买|领\s*取|兑\s*换|BUY)", re.IGNORECASE)
_RE_STOCK_NUM = re.compile(r"剩\s*余\s*[:：]?\s*(\d{1,2})")
_RE_CLEAN_TITLE_CMP = re.compile(r"[\s·・•\-_.,，。!！?？:：\[\]()（）【】「」]+")

# 随机属性区间 / 固定
_RE_RAND_STAT = re.compile(
    r"随机\s*(?:(一|1|两|二|2|三|3)\s*个?)?\s*属性\s*\+\s*(\d{1,3})(?:\s*[~～\-—]\s*(\d{1,3}))?"
)
# 全属性区间 / 固定
_RE_ALL_STAT = re.compile(
    r"(?:全(?:部)?|所有)属性\s*\+\s*(\d{1,3})(?:\s*[~～\-—]\s*(\d{1,3}))?"
)
# 固定单属性（可能多次出现）
_RE_SINGLE_STAT = re.compile(
    r"(投射|弹跳|防守|体能|运控|意识)\s*\+\s*(\d{1,3})(?:\s*[~～\-—]\s*(\d{1,3}))?"
)
# 精力上限（支持「本局精力上限-10」与「精力上限+10」正负通吃）
_RE_MAX_PS = re.compile(
    r"(?:本局)?精力上限\s*([+\-])\s*(\d{1,3})(?:\s*[~～\-—]\s*(\d{1,3}))?"
)
# 精力回复（排除“精力上限”）
_RE_STAMINA = re.compile(
    r"(?:回复|恢复|当前)?精力(?!上限)\s*\+\s*(\d{1,3})(?:\s*[~～\-—]\s*(\d{1,3}))?"
)
# 零用钱 / 金币
_RE_GOLD = re.compile(
    r"(?:零用钱|金币)\s*\+\s*(\d{1,4})(?:\s*[~～\-—]\s*(\d{1,4}))?"
)
# 器材熟练度
_RE_EQUIP_PROF = re.compile(r"(?:全部)?器材熟练度\s*\+\s*(\d{1,3})")

# 负代价或未精确支持的复杂副作用关键词（命中则降级 approx，严禁 gold 上报）
_RE_NEGATIVE_OR_COMPLEX_SIDE_EFFECT = re.compile(
    r"(?:消耗|减少|扣除|降低|损失|上限\s*-|精力\s*-|零用钱\s*-|金币\s*-|"
    r"负面|状态|概率|额外|下回合|本局|折扣|补给次数|训练效果|失败率|技能|灵感|商店|随机获得|全部恢复|恢复全部)"
)
_RE_NOISE_TAG_LINE = re.compile(r"^(?:补给|特供|限定|热门|折扣|推荐|新品|已售罄|数量)$")

# 脏标题兜底正则（优先委托 crowd_dict.is_polluted_store_ocr_title）
_FALLBACK_HUD_CAPSULE_RE = re.compile(
    r"(?:先买|暂无必买|必买|建议买|不建议|商品属性大幅提升|本期商店已补给|上新时间|能力详情|剩余\s*[:：]|已售罄)"
)
_FALLBACK_HUD_STATUS_RE = re.compile(r"(?:识卡中|识别中|解析中|加载中)")
_FALLBACK_HASH_PLACEHOLDER_RE = re.compile(r"#\s*[3彐][0oO]|[3彐][0oO][0-9彐oO]{3}")
_FALLBACK_CODE_ONLY_RE = re.compile(r"^[#\s0-9彐oO+\-._]+$")


def _normalize_store_line(s: str) -> str:
    txt = str(s or "").strip()
    txt = (
        txt.replace("＋", "+")
        .replace("－", "-")
        .replace("～", "~")
        .replace("—", "-")
        .replace("％", "%")
        .replace("：", ":")
    )
    txt = locr.collapse_cjk_ocr_spaces(txt)
    txt = _RE_PLUS_SPACED_DIGITS.sub(lambda m: "+" + "".join(g for g in m.groups() if g), txt)
    return txt.strip()


def _is_polluted_title(title: Any, item_id: Optional[int] = None) -> bool:
    fn = getattr(crowd_dict, "is_polluted_store_ocr_title", None)
    if callable(fn):
        try:
            return bool(fn(title, item_id=item_id))
        except Exception:
            pass
    s = str(title or "").strip()
    if not s or len(s) < 2 or len(s) > 40:
        return True
    compact = re.sub(r"\s+", "", s)
    if not compact:
        return True
    if _FALLBACK_HUD_CAPSULE_RE.search(s):
        return True
    if _FALLBACK_HUD_STATUS_RE.search(compact):
        return True
    if _FALLBACK_HASH_PLACEHOLDER_RE.search(compact):
        return True
    if item_id is not None and int(item_id) >= 10000 and str(int(item_id)) in compact:
        return True
    if _FALLBACK_CODE_ONLY_RE.fullmatch(s):
        return True
    return False


def _is_symmetric_vertical_bars(img: Any, band_h: int) -> bool:
    """判定上下各 `band_h` 像素带是否为色彩均匀且均值相近的对称留边（如 16:10 居中画面），防止误作标题栏裁切。"""
    w, h = img.size
    mh = min(max(4, int(band_h)), h // 4)
    if w < 16 or h < 4 * mh:
        return False
    px = img.load()
    step_x = max(1, w // 24)
    step_y = max(1, mh // 6)

    def _band_stats(y_start: int, y_end: int) -> tuple[float, float, float, float]:
        rs: list[int] = []
        gs: list[int] = []
        bs: list[int] = []
        for y in range(y_start, y_end, step_y):
            for x in range(0, w, step_x):
                r, g, b = px[x, y]
                rs.append(r)
                gs.append(g)
                bs.append(b)
        n = float(len(rs)) or 1.0
        mr, mg, mb = sum(rs) / n, sum(gs) / n, sum(bs) / n
        spread = (
            (max(rs) - min(rs)) + (max(gs) - min(gs)) + (max(bs) - min(bs))
            if rs
            else 999.0
        )
        return mr, mg, mb, float(spread)

    tr, tg, tb, tsp = _band_stats(0, mh)
    br, bg, bb, bsp = _band_stats(h - mh, h)
    if tsp > 35.0 or bsp > 35.0:
        return False
    return (abs(tr - br) + abs(tg - bg) + abs(tb - bb)) <= 24.0


def normalize_store_frame(frame: Any) -> Any:
    """
    将原始窗口/截图规整为 16:9 RGB `PIL.Image`：
    - 兼容直接抓取的游戏客户区（16:9，零裁剪）；
    - 兼容带操作系统顶部标题栏（12~96px，含 HiDPI 72px 标题栏）的整窗截图，自动去除顶部窗口标题栏后直接返回，
      避免再走 `screen_capture.normalize_game_frame()` 二次误裁顶部暗带；
    - 16:10 / 4:3 等对称上下留边不误作标题栏裁切，交由 `normalize_game_frame()` 与 `_content_box_16_9()` 处理。
    """
    if frame is None:
        return None
    im = frame.convert("RGB") if hasattr(frame, "convert") else frame
    w, h = im.size
    if w < 640 or h < 360:
        return im
    expected_16_9_h = int(round(w * 9.0 / 16.0))
    excess_h = h - expected_16_9_h
    if 12 <= excess_h <= 96 and (w / float(h)) < 1.755:
        if not _is_symmetric_vertical_bars(im, excess_h // 2):
            return im.crop((0, excess_h, w, h))
    try:
        return sc.normalize_game_frame(im).convert("RGB")
    except Exception:
        return im


def _content_box_16_9(img: Any) -> tuple[int, int, int, int]:
    """返回居中 16:9 游戏内容盒 (cx, cy, cw, ch)；兼容 16:9 全幅与无黑边宽屏（如 2560×1372）。"""
    w, h = img.size
    if w <= 0 or h <= 0:
        return (0, 0, max(0, w), max(0, h))
    try:
        box = compute_game_content_box((0, 0, w, h))
        if box and len(box) == 4 and int(box[2]) > 0 and int(box[3]) > 0:
            return (int(box[0]), int(box[1]), int(box[2]), int(box[3]))
    except Exception:
        pass
    return (0, 0, w, h)


def _crop_rel(img: Any, roi: tuple[float, float, float, float]) -> Any:
    w, h = img.size
    cx, cy, cw, ch = _content_box_16_9(img)
    x0, y0, x1, y1 = roi
    return img.crop((
        max(0, cx + int(round(cw * x0))),
        max(0, cy + int(round(ch * y0))),
        min(w, cx + int(round(cw * x1))),
        min(h, cy + int(round(ch * y1))),
    ))


# =====================================================================
# 快速视觉门禁 & 左侧 2×3 货架四黄角选框定位（纯像素，<5ms）
# =====================================================================

def detect_detail_panel_open(norm_img: Any) -> tuple[bool, float, float]:
    """
    极速检测右侧商品详情面板是否打开（<2ms）：
    - 右侧白/浅蓝白底板占比 >= 0.30；
    - 底部黄色购买按钮亮黄像素占比 >= 0.22。
    返回 `(is_open, white_ratio, buy_btn_yellow_ratio)`。
    """
    panel = _crop_rel(norm_img, STORE_DETAIL_PANEL_ROI).resize((40, 48))
    pxs = img_pixels(panel)
    if not pxs:
        return False, 0.0, 0.0
    white_cnt = sum(1 for (r, g, b) in pxs if r >= 220 and g >= 225 and b >= 225)
    white_ratio = white_cnt / float(len(pxs))

    btn = _crop_rel(norm_img, STORE_DETAIL_PRICE_ROI).resize((32, 16))
    bpxs = img_pixels(btn)
    if not bpxs:
        return False, white_ratio, 0.0
    btn_yellow_cnt = sum(1 for (r, g, b) in bpxs if r >= 225 and g >= 195 and b <= 125)
    btn_ratio = btn_yellow_cnt / float(len(bpxs))
    return (white_ratio >= 0.30 and btn_ratio >= 0.22), round(white_ratio, 4), round(btn_ratio, 4)


def _classify_slot_card_rarity(slot_crop: Any) -> str:
    """
    采样选中货架卡片的顶部横条/底边背景色，粗判卡片品质框色（用于雪原默认 `ppa_bucket` 推断）：
    - 金框（橙黄暖色）-> "gold"（桶 4）
    - 紫框（薰衣草紫）-> "purple"（桶 3）
    - 蓝/白框（天蓝浅灰）-> "blue"（桶 2）
    """
    cw, ch = slot_crop.size
    if cw < 24 or ch < 24:
        return "unknown"
    # 采样卡面“剩余:N”所在的品质横幅带（金卡浓黄、紫卡薰衣草紫、蓝卡天蓝，区分度极高）
    band = slot_crop.crop((int(cw * 0.12), int(ch * 0.64), int(cw * 0.88), int(ch * 0.74))).resize((24, 8))
    pxs = img_pixels(band)
    if not pxs:
        return "unknown"
    gold_n = 0
    purple_n = 0
    blue_n = 0
    for r, g, b in pxs:
        if r >= 205 and g >= 155 and b <= 110 and (r - b) >= 95:
            gold_n += 1
        elif r >= 165 and b >= 205 and g <= 195 and (b - g) >= 20:
            purple_n += 1
        elif b >= 205 and g >= 195 and r <= 195 and (b - r) >= 20:
            blue_n += 1
    mx = max(gold_n, purple_n, blue_n)
    if mx < max(10, int(len(pxs) * 0.12)):
        return "unknown"
    if gold_n == mx:
        return "gold"
    if purple_n == mx:
        return "purple"
    return "blue"


def _is_selected_yellow_pixel(r: int, g: int, b: int) -> bool:
    return r >= 225 and g >= 185 and b <= 65 and (r - b) >= 165


def _detect_store_selected_slot_scrolled(norm_img: Any) -> dict[str, Any]:
    """
    货架 >6 件向下滚动后的动态黄框定位：
    在左侧 3 列可视纵向窗口 `STORE_GRID_SCAN_Y_RANGE` 内按标准槽高滑窗扫描四个高饱和金黄 L 型拐角。
    """
    y_scan_0, y_scan_1 = STORE_GRID_SCAN_Y_RANGE
    scan_span = y_scan_1 - y_scan_0
    col_candidates: list[dict[str, Any]] = []

    for c_i, (cx0, cx1) in enumerate(STORE_GRID_COLS):
        col_w_rel = cx1 - cx0
        sw = 64
        # 维持 16:9 内容盒比例，避免拉伸影响四角比例
        sh = max(96, int(round(sw * (scan_span * 9.0) / (col_w_rel * 16.0))))
        win_h = max(40, min(sh, int(round(sh * STORE_GRID_STD_SLOT_H / scan_span))))
        bw = max(8, int(round(sw * 0.17)))
        bh = max(8, int(round(win_h * 0.17)))
        step_y = max(2, win_h // 28)

        col_img = _crop_rel(norm_img, (cx0, y_scan_0, cx1, y_scan_1)).resize((sw, sh))
        pxs = img_pixels(col_img)
        if len(pxs) < sw * sh:
            continue

        # 逐行统计左/右角带亮黄像素数并构建前缀和，O(sh) 评估所有滑窗位置
        pref_l = [0] * (sh + 1)
        pref_r = [0] * (sh + 1)
        r_start = sw - bw
        for y in range(sh):
            row_off = y * sw
            lc = 0
            for x in range(bw):
                rr, gg, bb = pxs[row_off + x]
                if _is_selected_yellow_pixel(rr, gg, bb):
                    lc += 1
            rc = 0
            for x in range(r_start, sw):
                rr, gg, bb = pxs[row_off + x]
                if _is_selected_yellow_pixel(rr, gg, bb):
                    rc += 1
            pref_l[y + 1] = pref_l[y] + lc
            pref_r[y + 1] = pref_r[y] + rc

        denom = float(bw * bh)
        max_y0 = sh - win_h
        for y0 in range(0, max_y0 + 1, step_y):
            tl = (pref_l[y0 + bh] - pref_l[y0]) / denom
            tr = (pref_r[y0 + bh] - pref_r[y0]) / denom
            bl = (pref_l[y0 + win_h] - pref_l[y0 + win_h - bh]) / denom
            br = (pref_r[y0 + win_h] - pref_r[y0 + win_h - bh]) / denom
            c_tup = (tl, tr, bl, br)
            min_c = min(c_tup)
            avg_c = (tl + tr + bl + br) / 4.0
            score = avg_c if min_c >= 0.020 else avg_c * 0.15
            col_candidates.append({
                "col_idx": c_i,
                "y0": y0,
                "sh": sh,
                "win_h": win_h,
                "score": score,
                "corners": c_tup,
            })

    if not col_candidates:
        return {"ok": False, "slot_idx": None, "slot_box_rel": None, "rarity": "unknown", "scores": [], "corners": (0.0, 0.0, 0.0, 0.0)}

    col_candidates.sort(key=lambda d: d["score"], reverse=True)
    best = col_candidates[0]
    best_s = float(best["score"])
    best_corners = best["corners"]

    # 寻找非重叠次优峰（另一列，或同列纵向相距 >= 0.45 个槽高）
    second_s = 0.0
    for cand in col_candidates[1:]:
        if cand["col_idx"] != best["col_idx"] or abs(cand["y0"] - best["y0"]) >= best["win_h"] * 0.45:
            second_s = float(cand["score"])
            break

    ok = (
        min(best_corners) >= 0.020
        and best_s >= 0.045
        and (second_s <= 0.015 or best_s >= second_s * 1.8)
    )
    if not ok:
        return {
            "ok": False,
            "slot_idx": None,
            "slot_box_rel": None,
            "slot_mode": "dynamic_scroll",
            "rarity": "unknown",
            "scores": [round(best_s, 4), round(second_s, 4)],
            "corners": tuple(round(x, 4) for x in best_corners),
        }

    c_i = int(best["col_idx"])
    cx0, cx1 = STORE_GRID_COLS[c_i]
    ry0 = y_scan_0 + (best["y0"] / float(best["sh"])) * scan_span
    ry1 = y_scan_0 + ((best["y0"] + best["win_h"]) / float(best["sh"])) * scan_span
    box_rel = (cx0, round(ry0, 4), cx1, round(ry1, 4))
    mid_y = (ry0 + ry1) * 0.5
    slot_idx = c_i if mid_y < 0.54 else (3 + c_i)
    rarity = _classify_slot_card_rarity(_crop_rel(norm_img, box_rel))
    return {
        "ok": True,
        "slot_idx": slot_idx,
        "slot_box_rel": box_rel,
        "slot_mode": "dynamic_scroll",
        "rarity": rarity,
        "scores": [round(best_s, 4), round(second_s, 4)],
        "corners": tuple(round(x, 4) for x in best_corners),
    }


def detect_store_selected_slot(norm_img: Any) -> dict[str, Any]:
    """
    检测左侧货架的选中黄框（四个高饱和金黄 L 型拐角）：
    - 先按固定 2×3 六格快检；
    - 货架 >6 件向下滚动导致固定网格失配时，自动回退到纵向滑动窗口动态定位选中框。
    返回 `{"ok": bool, "slot_idx": int|None, "slot_box_rel": tuple|None, "slot_mode": str, "rarity": str, ...}`。
    """
    scores: list[float] = []
    corners_list: list[tuple[float, float, float, float]] = []
    for ry0, ry1 in STORE_GRID_ROWS:
        for cx0, cx1 in STORE_GRID_COLS:
            cell = _crop_rel(norm_img, (cx0, ry0, cx1, ry1)).resize((64, 72))
            cw, ch = cell.size
            bh, bw = max(8, int(round(ch * 0.17))), max(8, int(round(cw * 0.17)))
            corner_boxes = (
                (0, 0, bw, bh),
                (cw - bw, 0, cw, bh),
                (0, ch - bh, bw, ch),
                (cw - bw, ch - bh, cw, ch),
            )
            c_ratios: list[float] = []
            for box in corner_boxes:
                pxs = img_pixels(cell.crop(box))
                if not pxs:
                    c_ratios.append(0.0)
                    continue
                cnt = sum(1 for (r, g, b) in pxs if _is_selected_yellow_pixel(r, g, b))
                c_ratios.append(cnt / float(len(pxs)))
            c_tup = (c_ratios[0], c_ratios[1], c_ratios[2], c_ratios[3])
            corners_list.append(c_tup)
            # 若四脚不全亮则大幅惩罚，防相邻格漏边或黄图标干扰
            min_c = min(c_tup)
            avg_c = sum(c_tup) / 4.0
            scores.append(avg_c if min_c >= 0.020 else avg_c * 0.15)

    order = sorted(range(len(scores)), key=lambda idx: scores[idx], reverse=True)
    best_i = order[0]
    best_s = scores[best_i]
    second_s = scores[order[1]] if len(order) > 1 else 0.0
    best_corners = corners_list[best_i]

    ok = (
        min(best_corners) >= 0.020
        and best_s >= 0.045
        and (second_s <= 0.015 or best_s >= second_s * 1.8)
    )
    if ok:
        r_i, c_i = divmod(best_i, 3)
        box_rel = (
            STORE_GRID_COLS[c_i][0],
            STORE_GRID_ROWS[r_i][0],
            STORE_GRID_COLS[c_i][1],
            STORE_GRID_ROWS[r_i][1],
        )
        rarity = _classify_slot_card_rarity(_crop_rel(norm_img, box_rel))
        return {
            "ok": True,
            "slot_idx": best_i,
            "slot_box_rel": box_rel,
            "slot_mode": "fixed_grid",
            "rarity": rarity,
            "scores": [round(x, 4) for x in scores],
            "corners": tuple(round(x, 4) for x in best_corners),
        }

    # 固定 2×3 失配时，尝试滚动货架动态滑窗定位
    scrolled = _detect_store_selected_slot_scrolled(norm_img)
    if scrolled.get("ok"):
        return scrolled

    return {
        "ok": False,
        "slot_idx": None,
        "slot_box_rel": None,
        "slot_mode": "fixed_grid",
        "rarity": "unknown",
        "scores": [round(x, 4) for x in scores],
        "corners": tuple(round(x, 4) for x in best_corners),
    }


def detect_ppa_flame_bubble_color(norm_img: Any) -> tuple[bool, float]:
    """检测右侧详情正文内是否存在橙红火焰 `+N` 加成泡泡色块（<1ms；兼容同行右侧与正文下方两种排版）。"""
    desc_crop = _crop_rel(norm_img, STORE_DETAIL_DESC_ROI)
    cw, ch = desc_crop.size
    if cw < 30 or ch < 20:
        return False, 0.0
    # 泡泡既可能与正文同行位于右侧偏上（如 `随机一个属性+60 (+25)`），也可能位于两行正文下方居中
    sub = desc_crop.crop((
        int(cw * 0.10),
        int(ch * 0.08),
        int(cw * 0.92),
        int(ch * 0.95),
    )).resize((72, 36))
    pxs = img_pixels(sub)
    if not pxs:
        return False, 0.0
    flame_cnt = sum(
        1 for (r, g, b) in pxs
        if r >= 205 and 50 <= g <= 175 and b <= 110 and (r - b) >= 115 and (r - g) >= 65
    )
    ratio = flame_cnt / float(len(pxs))
    return (ratio >= 0.004), round(ratio, 4)


# =====================================================================
# 文本与价格解析辅助
# =====================================================================

def _parse_int_from_ocr(lines: list[str], *, allow_free: bool = False) -> Optional[int]:
    joined = " ".join(str(x or "") for x in lines).strip()
    if allow_free and _RE_FREE_TEXT.search(joined):
        return 0
    m = _RE_PURE_INT.search(joined)
    if not m:
        return None
    try:
        return int(m.group(1))
    except Exception:
        return None


def parse_slot_bottom_ocr(
    lines: list[str],
    *,
    expected_unit_price: Optional[int] = None,
    candidate_unit_prices: Optional[list[int]] = None,
) -> dict[str, Optional[int]]:
    """
    解析左侧选中格底部文本（如 `['剩余:1', '50', '20']`、`['剩余:1', '5020']`、`['剩余:5', '免费']` 或 `['剩余:1', '0']`）：
    返回 `{"stock": int|None, "orig_price": int|None, "slot_price": int|None}`。
    当右侧按钮仅写「购买」无价格数字（`expected_unit_price is None`）时，可传入当前未知商品候选实付价集合
    `candidate_unit_prices`，仅在粘连价唯一可拆解时反拆 `(orig_price, slot_price)`（宁漏勿错）。
    """
    stock: Optional[int] = None
    price_nums: list[int] = []
    for raw in lines or []:
        ln = _normalize_store_line(raw)
        if not ln:
            continue
        ms = _RE_STOCK_NUM.search(ln)
        if ms:
            stock = int(ms.group(1))
            # 移除“剩余:N”后若同行还有价格，继续解析
            ln = _RE_STOCK_NUM.sub("", ln).strip()
            if not ln:
                continue
        if "已售罄" in ln:
            stock = 0
            continue
        if _RE_FREE_TEXT.search(ln):
            before_free = _RE_FREE_TEXT.split(ln, maxsplit=1)[0]
            price_nums.extend(int(x) for x in re.findall(r"\d+", before_free))
            price_nums.append(0)
            continue
        nums = [int(x) for x in re.findall(r"\d+", ln)]
        price_nums.extend(nums)

    # 防尾随极小噪点数字（如 `[50, 2]`）误判为折后价；保留合法 `0` 金折免及与实付价/候选价精确匹配的数值
    if len(price_nums) >= 2:
        a_chk, b_chk = price_nums[-2], price_nums[-1]
        cand_chk = {int(p) for p in (candidate_unit_prices or []) if p is not None and int(p) >= 0}
        exp_i = int(expected_unit_price) if (expected_unit_price is not None and expected_unit_price >= 0) else None
        if 1 <= b_chk <= 4 and a_chk >= 10 and b_chk != exp_i and b_chk not in cand_chk:
            price_nums = price_nums[:-1]

    orig_price: Optional[int] = None
    slot_price: Optional[int] = None

    if len(price_nums) >= 2:
        # 常规两数：前为划线原价，后为实付价
        a, b = price_nums[-2], price_nums[-1]
        if a >= b:
            orig_price, slot_price = a, b
        else:
            slot_price = b
    elif len(price_nums) == 1:
        v = price_nums[0]
        if expected_unit_price is not None and expected_unit_price >= 0:
            s_v = str(v)
            s_p = str(int(expected_unit_price))
            if v == expected_unit_price:
                orig_price = v
                slot_price = v
            elif len(s_v) > len(s_p) and s_v.endswith(s_p):
                # 处理 OCR 粘连（如实机图 `50 20` -> `5020`、`110 80` -> `11080`）
                prefix_s = s_v[:-len(s_p)]
                try:
                    pref_i = int(prefix_s)
                    if pref_i >= expected_unit_price and pref_i <= 600:
                        orig_price = pref_i
                        slot_price = int(expected_unit_price)
                except Exception:
                    pass
        else:
            cand_set = sorted({int(p) for p in (candidate_unit_prices or []) if p is not None and int(p) >= 0})
            if cand_set and v not in cand_set:
                s_v = str(v)
                splits: list[tuple[int, int]] = []
                for p in cand_set:
                    s_p = str(p)
                    if len(s_v) > len(s_p) and s_v.endswith(s_p):
                        prefix_s = s_v[:-len(s_p)]
                        try:
                            pref_i = int(prefix_s)
                            if p <= pref_i <= 600:
                                splits.append((pref_i, p))
                        except Exception:
                            pass
                if len(splits) == 1:
                    orig_price, slot_price = splits[0]
                else:
                    slot_price = v
            else:
                slot_price = v

    return {
        "stock": stock,
        "orig_price": orig_price,
        "slot_price": slot_price,
    }


def _infer_blizzard_ppa_bucket(
    base_ref: int,
    ppa_bonus: Optional[int],
    store_ppa: Optional[dict[int, int]],
    rarity: str = "unknown",
) -> int:
    """
    结合火焰泡实测 `+B` 与当前 `store_ppa` 反推雪原商店 PPA 桶号（2/3/4/5）：
    - 火焰泡计算公式经实机核实：`floor(base_ref * pct / 100)`（区间道具 `base_ref = gain_min`）；
    - 多桶同值或无 `store_ppa` 时按卡片框品质色默认回退（gold->4, purple->3, blue->2, unknown->4）。
    """
    rarity_default = {"gold": 4, "purple": 3, "blue": 2}.get(str(rarity or "").lower(), 4)
    if ppa_bonus is not None and ppa_bonus > 0 and base_ref > 0 and isinstance(store_ppa, dict) and store_ppa:
        matched_buckets: list[int] = []
        for b in (2, 3, 4, 5):
            pct = store_ppa.get(b)
            if pct is None:
                pct = store_ppa.get(str(b))
            if pct is None:
                continue
            try:
                pct_i = int(pct)
            except Exception:
                continue
            if pct_i <= 0:
                continue
            est = (base_ref * pct_i) // 100
            # 允许 ±1 的四舍五入/截断误差容差
            if abs(est - ppa_bonus) <= 1:
                matched_buckets.append(b)
        if len(matched_buckets) == 1:
            return matched_buckets[0]
        if rarity_default in matched_buckets:
            return rarity_default
        if matched_buckets:
            return matched_buckets[0]
    return rarity_default


def parse_store_detail_text(
    title: str,
    desc_lines: list[str],
    *,
    store_ppa: Optional[dict[int, int]] = None,
    has_ppa_bubble_color: Optional[bool] = None,
    card_rarity: str = "unknown",
    item_id: Optional[int] = None,
) -> dict[str, Any]:
    """
    纯文本解析商店右侧详情标题与效果行（无图形依赖，可直接单元测试）。
    返回结构包含：
      `ok`, `name`, `cat`, `mode`, `stat`, `per_stat`, `gain`, `gain_min`, `gain_max`,
      `ps`, `max_ps`, `gold_gain`, `uses_store_ppa`, `ppa_bucket`, `ppa_bubble_val`,
      `is_probabilistic`, `approx`, `reason`, `desc`。
    """
    clean_title = _normalize_store_line(title)
    if _is_polluted_title(clean_title, item_id=item_id):
        return {
            "ok": False,
            "reason": "polluted_title",
            "name": clean_title,
            "approx": True,
        }

    norm_lines: list[str] = []
    for raw in desc_lines or []:
        ln = _normalize_store_line(raw)
        if not ln or _RE_NOISE_TAG_LINE.fullmatch(ln):
            continue
        norm_lines.append(ln)

    if not norm_lines:
        return {
            "ok": False,
            "reason": "empty_desc",
            "name": clean_title,
            "approx": True,
        }

    # 分离独立的火焰 PPA 泡泡行（如 `['随机一个属性+30~80', '+25']`）
    ppa_bubble_val: Optional[int] = None
    body_lines: list[str] = []
    for idx, ln in enumerate(norm_lines):
        mp = _RE_PURE_PPA_BUBBLE.fullmatch(ln)
        if mp and idx > 0 and ppa_bubble_val is None and has_ppa_bubble_color is not False:
            ppa_bubble_val = int(mp.group(1))
            continue
        body_lines.append(ln)

    if not body_lines:
        return {
            "ok": False,
            "reason": "empty_effect_body",
            "name": clean_title,
            "approx": True,
        }

    body_text = " ".join(body_lines).strip()
    # 兼容泡泡与正文被合并到同一行末尾（如 `随机一个属性+30~80 +25`）
    if ppa_bubble_val is None:
        mt = _RE_TRAILING_PPA_BUBBLE.search(body_text)
        if mt and has_ppa_bubble_color is not False:
            # 确认前面本身已经有效果主项（避免误吞主数值或「精力上限 +10」）
            prefix = body_text[: mt.start()].strip()
            if "+" in prefix and not re.search(r"上限$", prefix):
                ppa_bubble_val = int(mt.group(1))
                body_text = prefix

    # 匹配各类主效果
    m_rand = _RE_RAND_STAT.search(body_text)
    m_all = _RE_ALL_STAT.search(body_text)
    m_singles = list(_RE_SINGLE_STAT.finditer(body_text))
    m_max_ps = _RE_MAX_PS.search(body_text)
    m_stamina = _RE_STAMINA.search(body_text)
    m_gold = _RE_GOLD.search(body_text)
    m_equip = _RE_EQUIP_PROF.search(body_text)

    matched_families: list[str] = []
    if m_rand or m_all or m_singles:
        matched_families.append("stat")
    if m_stamina:
        matched_families.append("stamina")
    if m_gold:
        matched_families.append("gold")
    if m_equip:
        matched_families.append("equip_prof")
    # 仅精力上限（如「精力上限+10」或「本局精力上限-10」）且无其他主效果时归入 stamina；
    # 若与属性/回体等主效果并存（如苦荞茶「本局精力上限-10，随机一个属性+100」），
    # 作为独立修饰字段 ps_cap_delta 挂接，避免被误判为 compound_effect_approx。
    if m_max_ps and not matched_families:
        matched_families.append("stamina")

    if not matched_families:
        return {
            "ok": False,
            "reason": "unrecognized_effect_text",
            "name": clean_title,
            "desc": body_text,
            "approx": True,
        }

    entry: dict[str, Any] = {
        "ok": True,
        "name": clean_title,
        "cat": "other",
        "mode": "",
        "stat": None,
        "per_stat": None,
        "gain": None,
        "gain_min": None,
        "gain_max": None,
        "ps": None,
        "max_ps": None,
        "ps_cap_delta": None,
        "gold_gain": None,
        "uses_store_ppa": None,
        "ppa_bucket": None,
        "ppa_bubble_val": ppa_bubble_val,
        "is_probabilistic": False,
        "approx": False,
        "reason": "",
        "desc": body_text,
    }

    consumed_spans: list[tuple[int, int]] = []

    if "stat" in matched_families:
        entry["cat"] = "stat"
        if m_rand:
            consumed_spans.append(m_rand.span())
            cnt_tok = m_rand.group(1) or "一"
            mode_str = {
                "一": "random_1",
                "1": "random_1",
                "两": "random_2",
                "二": "random_2",
                "2": "random_2",
                "三": "random_3",
                "3": "random_3",
            }.get(cnt_tok, "random_1")
            lo = int(m_rand.group(2))
            hi = int(m_rand.group(3)) if m_rand.group(3) else None
            entry["mode"] = mode_str
            entry["stat"] = 0
            if hi is not None:
                if not (0 < lo < hi <= 500):
                    return {"ok": False, "reason": "invalid_gain_range", "name": clean_title, "approx": True}
                entry["gain_min"] = lo
                entry["gain_max"] = hi
                entry["gain"] = int(round((lo + hi) / 2.0))
                entry["is_probabilistic"] = True
                entry["reason"] = f"{mode_str}_range"
            else:
                if not (0 < lo <= 500):
                    return {"ok": False, "reason": "invalid_gain_value", "name": clean_title, "approx": True}
                entry["gain"] = lo
                entry["reason"] = f"{mode_str}_fixed"
        elif m_all:
            consumed_spans.append(m_all.span())
            lo = int(m_all.group(1))
            hi = int(m_all.group(2)) if m_all.group(2) else None
            entry["mode"] = "all_6"
            if hi is not None:
                if not (0 < lo < hi <= 300):
                    return {"ok": False, "reason": "invalid_gain_range", "name": clean_title, "approx": True}
                mid = int(round((lo + hi) / 2.0))
                entry["per_stat"] = mid
                entry["gain"] = mid * 6
                entry["gain_min"] = lo * 6
                entry["gain_max"] = hi * 6
                entry["is_probabilistic"] = True
                entry["reason"] = "all_6_range"
            else:
                if not (0 < lo <= 300):
                    return {"ok": False, "reason": "invalid_gain_value", "name": clean_title, "approx": True}
                entry["per_stat"] = lo
                entry["gain"] = lo * 6
                entry["reason"] = "all_6_fixed"
        elif len(m_singles) == 1:
            ms = m_singles[0]
            consumed_spans.append(ms.span())
            st_name = ms.group(1)
            _, st_id = _STAT_NAME_MAP[st_name]
            lo = int(ms.group(2))
            hi = int(ms.group(3)) if ms.group(3) else None
            entry["mode"] = "single"
            entry["stat"] = st_id
            if hi is not None:
                if not (0 < lo < hi <= 500):
                    return {"ok": False, "reason": "invalid_gain_range", "name": clean_title, "approx": True}
                entry["gain_min"] = lo
                entry["gain_max"] = hi
                entry["gain"] = int(round((lo + hi) / 2.0))
                entry["is_probabilistic"] = True
                entry["reason"] = "single_stat_range"
            else:
                if not (0 < lo <= 500):
                    return {"ok": False, "reason": "invalid_gain_value", "name": clean_title, "approx": True}
                entry["gain"] = lo
                entry["reason"] = "single_stat_fixed"
        else:
            # 多个指定单属性（如 `投射+20、体能+20`）
            tot_lo = 0
            tot_hi = 0
            has_rng = False
            per_vals: list[int] = []
            for ms in m_singles:
                consumed_spans.append(ms.span())
                lo = int(ms.group(2))
                hi = int(ms.group(3)) if ms.group(3) else lo
                if hi != lo:
                    has_rng = True
                tot_lo += lo
                tot_hi += hi
                per_vals.append(int(round((lo + hi) / 2.0)))
            entry["mode"] = "multi"
            entry["gain"] = int(round((tot_lo + tot_hi) / 2.0))
            if len(set(per_vals)) == 1:
                entry["per_stat"] = per_vals[0]
            if has_rng:
                entry["gain_min"] = tot_lo
                entry["gain_max"] = tot_hi
                entry["is_probabilistic"] = True
            entry["reason"] = "multi_stat_fixed" if not has_rng else "multi_stat_range"

        # 推断是否吃商店 PPA 与桶号
        base_ref = int(
            entry["gain_min"]
            if entry["gain_min"] is not None
            else (entry["per_stat"] if entry["mode"] == "all_6" and entry["per_stat"] else (entry["gain"] or 0))
        )
        if ppa_bubble_val is not None and ppa_bubble_val > 0:
            entry["uses_store_ppa"] = True
            entry["ppa_bucket"] = _infer_blizzard_ppa_bucket(base_ref, ppa_bubble_val, store_ppa, card_rarity)
        elif has_ppa_bubble_color is True:
            entry["uses_store_ppa"] = True
            entry["ppa_bucket"] = _infer_blizzard_ppa_bucket(base_ref, None, store_ppa, card_rarity)
        else:
            # 若当前有非零商店 PPA 且足以产生 >=1 加成但完全没出现火焰泡，判定不吃 PPA
            max_ppa = 0
            if isinstance(store_ppa, dict):
                for k, v in store_ppa.items():
                    try:
                        if int(k) in (2, 3, 4, 5):
                            max_ppa = max(max_ppa, int(v or 0))
                    except Exception:
                        pass
            if max_ppa > 0 and base_ref > 0 and (base_ref * max_ppa) // 100 >= 1:
                entry["uses_store_ppa"] = False
            else:
                entry["uses_store_ppa"] = None

    # 补充解析精力 / 上限 / 零用钱 / 熟练度
    if m_max_ps:
        consumed_spans.append(m_max_ps.span())
        sign = -1 if m_max_ps.group(1) == "-" else 1
        lo = int(m_max_ps.group(2))
        hi = int(m_max_ps.group(3)) if m_max_ps.group(3) else None
        if hi is not None:
            if not (0 < lo < hi <= 200):
                return {"ok": False, "reason": "invalid_ps_cap_delta", "name": clean_title, "approx": True}
            cap_val = int(round((lo + hi) / 2.0))
            entry["is_probabilistic"] = True
        else:
            if not (0 < lo <= 200):
                return {"ok": False, "reason": "invalid_ps_cap_delta", "name": clean_title, "approx": True}
            cap_val = lo
        entry["ps_cap_delta"] = sign * cap_val
        # 仅正向保留 max_ps 兼容旧调用方与 store_ocr 契约；负向严禁写入 max_ps 防混淆「回体最大值」
        if sign > 0:
            entry["max_ps"] = cap_val
    if m_stamina:
        consumed_spans.append(m_stamina.span())
        lo = int(m_stamina.group(1))
        hi = int(m_stamina.group(2)) if m_stamina.group(2) else None
        if hi and hi > lo:
            entry["ps"] = int(round((lo + hi) / 2.0))
            if entry["gain_min"] is None:
                entry["gain_min"] = lo
                entry["gain_max"] = hi
            entry["is_probabilistic"] = True
        else:
            entry["ps"] = lo
    if m_gold:
        consumed_spans.append(m_gold.span())
        lo = int(m_gold.group(1))
        hi = int(m_gold.group(2)) if m_gold.group(2) else None
        if hi and hi > lo:
            entry["gold_gain"] = int(round((lo + hi) / 2.0))
            if entry["gain_min"] is None:
                entry["gain_min"] = lo
                entry["gain_max"] = hi
            entry["is_probabilistic"] = True
        else:
            entry["gold_gain"] = lo

    if len(matched_families) == 1:
        fam = matched_families[0]
        if fam == "stamina":
            entry["cat"] = "stamina"
            entry["uses_store_ppa"] = False
            if entry["ps"] is not None and entry["ps_cap_delta"] is not None:
                entry["reason"] = "stamina_and_max_ps"
            elif entry["ps_cap_delta"] is not None:
                entry["reason"] = "max_ps_only"
            else:
                entry["reason"] = "stamina_range" if entry["is_probabilistic"] else "stamina_fixed"
        elif fam == "gold":
            entry["cat"] = "gold"
            entry["uses_store_ppa"] = False
            entry["reason"] = "gold_range" if entry["is_probabilistic"] else "gold_fixed"
        elif fam == "equip_prof":
            consumed_spans.append(m_equip.span())
            entry["cat"] = "special"
            entry["gain"] = int(m_equip.group(1))
            entry["uses_store_ppa"] = False
            entry["reason"] = "equip_proficiency_fixed"
    else:
        # 复合多家族道具（如 精力+120 且 随机1属性+30，或 属性+20 且 零用钱+20）
        if "stamina" in matched_families and entry["cat"] == "other":
            entry["cat"] = "stamina"
        elif "gold" in matched_families and entry["cat"] == "other":
            entry["cat"] = "gold"
        entry["approx"] = True
        entry["reason"] = "compound_effect_approx"

    # 残留文本检查：消费已解析片段（含「本局精力上限±N」）后再查负代价/未建模副作用词，
    # 避免已原生建模的「本局精力上限-10」误触发降级，同时严防漏放其他负代价。
    residual = _strip_spans(body_text, consumed_spans)
    residual_cjk = re.findall(r"[\u4e00-\u9fff]", residual)
    has_side_effect_kw = bool(_RE_NEGATIVE_OR_COMPLEX_SIDE_EFFECT.search(residual))
    if has_side_effect_kw:
        entry["approx"] = True
        entry["reason"] = "unparsed_side_effect_approx"
    elif len(residual_cjk) >= 3:
        entry["approx"] = True
        entry["reason"] = "partial_parse_approx"

    return entry


def _strip_spans(text: str, spans: list[tuple[int, int]]) -> str:
    if not spans:
        return text
    merged = sorted(spans)
    out: list[str] = []
    cur = 0
    for s, e in merged:
        if s > cur:
            out.append(text[cur:s])
        cur = max(cur, e)
    if cur < len(text):
        out.append(text[cur:])
    return " ".join(out)


# =====================================================================
# 未知货架项收集与防错位唯一绑定
# =====================================================================

# 已知白神(1045) 实锤原名映射（与 crowd_dict.KNOWN_SHIRAKAMI_STORE_IDS 对齐，零跨模块私有导入）
_SHIRAKAMI_ITEM_NAME_RANGES: tuple[tuple[int, int, str], ...] = (
    (30001, 30007, "白神的训练手册"),
    (30015, 30021, "白神的馈赠"),
    (30029, 30035, "白神的笔记"),
    (30043, 30049, "白神特制饮料"),
    (30063, 30063, "超·白神特制饮料"),
)
_ALL_KNOWN_SHIRAKAMI_ITEM_NAMES: tuple[str, ...] = tuple(
    nm for _, _, nm in _SHIRAKAMI_ITEM_NAME_RANGES
)


def _norm_name_for_compare(name: str) -> str:
    s = clean_store_item_display_name(str(name or ""))
    s = _normalize_store_line(s)
    return _RE_CLEAN_TITLE_CMP.sub("", s).lower()


def _title_tier_signature(norm_title: str) -> tuple[bool, int]:
    """提取规范化标题的阶梯签名：(是否以「超」开头, 末尾「+」数量)。"""
    if not norm_title:
        return (False, 0)
    is_super = norm_title.startswith("超")
    stripped = norm_title.rstrip("+")
    return (is_super, len(norm_title) - len(stripped))


def _is_known_shirakami_id(iid: int) -> bool:
    return int(iid) in getattr(crowd_dict, "KNOWN_SHIRAKAMI_STORE_IDS", frozenset())


def _is_unknown_shirakami_2star_id(iid: int) -> bool:
    """判定是否为 2★ 白神超强力未知项（30001..30099 且不在已实锤白神池内，游戏原价固定 30 金 > 0）。"""
    iid_i = int(iid)
    return (30001 <= iid_i <= 30099) and not _is_known_shirakami_id(iid_i)


def _resolve_known_shirakami_name(iid: int) -> str:
    iid_i = int(iid)
    for lo, hi, nm in _SHIRAKAMI_ITEM_NAME_RANGES:
        if lo <= iid_i <= hi:
            return nm
    return ""


def _state_has_shirakami(state: Optional[dict[str, Any]]) -> bool:
    if not isinstance(state, dict):
        return False
    for key in ("main_char_id", "char_id"):
        try:
            if int(state.get(key) or 0) == 1045:
                return True
        except Exception:
            pass
    for cid in (state.get("teammate_char_ids") or ()):
        try:
            if int(cid or 0) == 1045:
                return True
        except Exception:
            pass
    return False


def collect_unknown_buyable_store_items(
    store_items: list[dict[str, Any]],
    state: Optional[dict[str, Any]] = None,
    *,
    known_meta_fn: Optional[Callable[[int, Optional[dict]], Optional[dict]]] = None,
) -> tuple[list[dict[str, Any]], set[str]]:
    """
    拆分当前货架的「待学未知可买项」与「已知商品规范化名集合」：
    - 已知项包含：静态表 / overlay / 本机已学 `blizzard_store_learned_map` / 白神已知特供原名；
    - 阵容含 1045 白神或货架含任意 `30001..30099` 商品时，一并注入全部 5 个已知白神原名，
      防止刚买空离架的右侧详情残影误绑给同价 2★ 未知品；
    - 未知项严格排除已收录项、白神特供 `KNOWN_SHIRAKAMI_STORE_IDS` 及已售罄/冰封项。
    """
    meta_fn = known_meta_fn or get_store_item_meta
    unknowns: list[dict[str, Any]] = []
    known_names: set[str] = set()
    has_shirakami_item = False

    for it in store_items or []:
        if not isinstance(it, dict):
            continue
        try:
            iid = int(it.get("id", 0) or 0)
        except Exception:
            continue
        if iid <= 0:
            continue
        if 30001 <= iid <= 30099:
            has_shirakami_item = True
        meta = None
        try:
            meta = meta_fn(iid, state)
        except Exception:
            meta = None
        if isinstance(meta, dict):
            nm = _norm_name_for_compare(meta.get("name", ""))
            if nm:
                known_names.add(nm)
            continue
        if _is_known_shirakami_id(iid):
            snm = _norm_name_for_compare(_resolve_known_shirakami_name(iid))
            if snm:
                known_names.add(snm)
            continue
        if not is_store_item_buyable(it):
            continue
        unknowns.append(it)

    if has_shirakami_item or _state_has_shirakami(state):
        for snm_raw in _ALL_KNOWN_SHIRAKAMI_ITEM_NAMES:
            snm = _norm_name_for_compare(snm_raw)
            if snm:
                known_names.add(snm)

    return unknowns, known_names


def collect_off_shelf_known_store_names(
    state: Optional[dict[str, Any]],
    unknown_ids: Optional[set[int]] = None,
) -> set[str]:
    """收集同章节离架静态唯一已知商品名与本机已学表原名（仅用于精确相等残影拦截，严禁参与模糊防撞）。

    说明：
    - 排除静态词典内多 ID 共用同名（如「神秘补给箱」「豪华补给箱」「买5赠礼」），防误杀同系列未收录新 ID；
    - 仅走精确相等比对，避免离架商品间（如「苦味饮料」vs「酸味饮料」、8 字六维系列、罗马数字 I/II）因 0.75 模糊相似度互相误杀。
    """
    exact_names: set[str] = set()
    if not isinstance(state, dict):
        return exact_names
    unk_set = set(unknown_ids or ())
    static_cat = cc.BLIZZARD_STORE_ITEM_CATALOG if is_blizzard_chapter(state) else cc.STORE_ITEM_CATALOG
    static_name_counts: dict[str, int] = {}
    for s_meta in static_cat.values():
        if isinstance(s_meta, dict):
            snm = _norm_name_for_compare(s_meta.get("name", ""))
            if snm:
                static_name_counts[snm] = static_name_counts.get(snm, 0) + 1
    for snm, cnt in static_name_counts.items():
        if cnt == 1:
            exact_names.add(snm)
    learned_map = state.get("blizzard_store_learned_map")
    if isinstance(learned_map, dict):
        for lk, lv in learned_map.items():
            if not isinstance(lv, dict):
                continue
            try:
                liid = int(lv.get("item_id", lk) or 0)
            except (TypeError, ValueError):
                continue
            if liid > 0 and liid in unk_set:
                continue
            lnm = _norm_name_for_compare(lv.get("name", ""))
            if lnm:
                exact_names.add(lnm)
    return exact_names


def _title_collides_with_known(
    title: str,
    known_names: set[str],
    *,
    exact_known_names: Optional[set[str]] = None,
) -> bool:
    t_norm = _norm_name_for_compare(title)
    if not t_norm:
        return True
    if exact_known_names:
        for ekn_raw in exact_known_names:
            ekn = _norm_name_for_compare(ekn_raw)
            if ekn and t_norm == ekn:
                return True
    t_tier = _title_tier_signature(t_norm)
    for kn_raw in known_names:
        kn = _norm_name_for_compare(kn_raw)
        if not kn:
            continue
        # 仅当阶梯签名（「超」前缀与末尾「+」个数）完全一致时才允许判定碰撞，防误杀高阶变体
        if _title_tier_signature(kn) != t_tier:
            continue
        if t_norm == kn:
            return True
        if abs(len(t_norm) - len(kn)) <= 1:
            min_sim = 0.75 if min(len(t_norm), len(kn)) >= 4 else 0.85
            try:
                if locr.normalized_edit_similarity(t_norm, kn) >= min_sim:
                    return True
            except Exception:
                pass
    return False


def match_store_detail_to_unknown_item(
    *,
    title: str,
    unit_price: Optional[int],
    unknown_items: list[dict[str, Any]],
    known_names: set[str],
    exact_known_names: Optional[set[str]] = None,
    slot_price: Optional[int] = None,
    slot_stock: Optional[int] = None,
    slot_orig_price: Optional[int] = None,
) -> dict[str, Any]:
    """
    将右侧详情面板严格唯一绑定到某个未知 `item_id`（宁漏勿错）：
    1. 标题撞在架已知品（支持 1 字模糊容错）或离架已知残影（仅精确相等） -> `selected_known_item`；
    2. 实付单价必须有效且与左侧选中格实付价一致；
    3. 按 `(price, num, orig_price)` 联合筛选未知候选项（含 2★ 白神原价固定 > 0 防 0★ 免费品误绑双保险）；
    4. 仅当候选项严格等于 1 个时允许绑定，多候选同价同库存坚决返回 `ambiguous_unknown_match`。
    """
    if _title_collides_with_known(title, known_names, exact_known_names=exact_known_names):
        return {"ok": False, "reason": "selected_known_item", "item": None, "candidate_ids": []}

    if unit_price is None or unit_price < 0:
        return {"ok": False, "reason": "missing_detail_price", "item": None, "candidate_ids": []}

    if slot_price is not None and slot_price != unit_price:
        return {"ok": False, "reason": "price_mismatch_between_slot_and_detail", "item": None, "candidate_ids": []}

    # 按实付价筛选
    matched = [it for it in unknown_items if int(it.get("price", -1)) == unit_price]
    if not matched:
        return {"ok": False, "reason": "no_matching_unknown_item", "item": None, "candidate_ids": []}

    # 若左侧选中格成功读出剩余库存，进一步按库存精确消歧
    if slot_stock is not None and slot_stock > 0:
        by_stock = [it for it in matched if int(it.get("num", 0) or 0) == slot_stock]
        if not by_stock:
            return {"ok": False, "reason": "stock_mismatch", "item": None, "candidate_ids": []}
        matched = by_stock

    # 若左侧选中格读出划线原价，核验日志原价一致性与 2★ 白神原价 > 0 双保险
    if slot_orig_price is not None and slot_orig_price >= 0:
        with_orig = []
        for it in matched:
            iid_i = int(it.get("id", 0) or 0)
            it_orig = it.get("orig_price")
            if it_orig is None and _is_unknown_shirakami_2star_id(iid_i):
                if slot_orig_price == 0:
                    continue
            elif it_orig is not None and int(it_orig) != slot_orig_price:
                continue
            with_orig.append(it)
        if not with_orig:
            return {"ok": False, "reason": "orig_price_mismatch", "item": None, "candidate_ids": []}
        matched = with_orig

    # 同一 item_id 去重（防御极端重复货架）
    unique_by_id: dict[int, dict[str, Any]] = {}
    for it in matched:
        unique_by_id[int(it["id"])] = it

    if len(unique_by_id) > 1:
        return {
            "ok": False,
            "reason": "ambiguous_unknown_match",
            "item": None,
            "candidate_ids": sorted(unique_by_id.keys()),
        }

    target = next(iter(unique_by_id.values()))
    return {
        "ok": True,
        "reason": "matched",
        "item": target,
        "candidate_ids": [int(target["id"])],
    }


# =====================================================================
# 完整单帧商店详情解析入口
# =====================================================================

def compute_store_shelf_signature(state: Optional[dict[str, Any]]) -> tuple:
    """生成当前货架指纹（用于异步回写前防切周/换店串写）。"""
    if not isinstance(state, dict):
        return ()
    chap = int(state.get("chapter_cfg_id", 0) or 0)
    rnd = int(state.get("round", 0) or 0)
    items = state.get("store_items") or []
    sig_items = tuple(
        (int(it.get("id", 0) or 0), int(it.get("price", -1)), int(it.get("num", 0) or 0))
        for it in items
        if isinstance(it, dict) and int(it.get("id", 0) or 0) > 0
    )
    return (chap, rnd, sig_items)


def parse_store_detail_frame(
    frame: Any,
    *,
    store_items: list[dict[str, Any]],
    state: Optional[dict[str, Any]] = None,
    ocr_engine: Any = None,
    known_meta_fn: Optional[Callable[[int, Optional[dict]], Optional[dict]]] = None,
) -> dict[str, Any]:
    """
    对单帧商店画面执行按需详情 OCR 与防错位绑定：
    - 若当前货架无未收录可买项，立即返回 `no_unknown_items`（0 OCR）；
    - 右侧面板未打开或未检测到左侧四黄角选框，立即快速返回（0 OCR）；
    - 命中未知项时返回完整 `learned_entry`（含 `item_id`、解析效果、置信度与原价）。
    """
    t0 = time.perf_counter()
    unknowns, known_names = collect_unknown_buyable_store_items(
        store_items, state, known_meta_fn=known_meta_fn
    )
    if not unknowns:
        return {
            "ok": False,
            "reason": "no_unknown_items",
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }
    exact_known_names = collect_off_shelf_known_store_names(
        state,
        unknown_ids={int(it.get("id", 0) or 0) for it in unknowns},
    )

    norm = normalize_store_frame(frame)
    if norm is None:
        return {
            "ok": False,
            "reason": "empty_frame",
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }
    w, h = norm.size
    if w < 640 or h < 360:
        return {
            "ok": False,
            "reason": "frame_too_small",
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    panel_open, white_r, btn_r = detect_detail_panel_open(norm)
    if not panel_open:
        return {
            "ok": False,
            "reason": "panel_not_open",
            "white_ratio": white_r,
            "btn_ratio": btn_r,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    slot_det = detect_store_selected_slot(norm)
    if not slot_det.get("ok") or slot_det.get("slot_idx") is None:
        return {
            "ok": False,
            "reason": "no_selected_slot",
            "slot_det": slot_det,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    eng = ocr_engine if ocr_engine is not None else locr.get_default_ocr_engine()
    if eng is None:
        return {
            "ok": False,
            "reason": "ocr_engine_unavailable",
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    # 1) 右侧标题 OCR（先判是否选中了已知商品，早退省 OCR）
    title_res = eng.recognize_text(_crop_rel(norm, STORE_DETAIL_TITLE_ROI)) or {}
    title_lines = title_res.get("lines") or ([title_res.get("text")] if title_res.get("text") else [])
    raw_title = _normalize_store_line(" ".join(str(x) for x in title_lines if str(x).strip()))
    if not title_res.get("ok") or not raw_title:
        return {
            "ok": False,
            "reason": "title_ocr_failed",
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }
    if _is_polluted_title(raw_title):
        return {
            "ok": False,
            "reason": "polluted_title",
            "title": raw_title,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }
    if _title_collides_with_known(raw_title, known_names):
        return {
            "ok": False,
            "reason": "selected_known_item",
            "title": raw_title,
            "slot_idx": slot_det["slot_idx"],
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    # 2) 右侧实付价按钮 + 数量框 OCR（兼容数字价、「免费」以及纯「购买/领取」按钮文案）
    price_res = eng.recognize_text(_crop_rel(norm, STORE_DETAIL_PRICE_ROI)) or {}
    price_lines = price_res.get("lines") or ([price_res.get("text", "")] if price_res.get("text") else [])
    price_btn_val = _parse_int_from_ocr(price_lines, allow_free=True)
    price_btn_is_action_only = (
        price_btn_val is None
        and bool(_RE_BUY_ACTION_TEXT.search(" ".join(str(x or "") for x in price_lines)))
    )
    qty_res = eng.recognize_text(_crop_rel(norm, STORE_DETAIL_QTY_ROI)) or {}
    qty_val = _parse_int_from_ocr(qty_res.get("lines") or [qty_res.get("text", "")]) or 1
    if qty_val <= 0 or qty_val > 99:
        qty_val = 1

    unit_price: Optional[int] = None
    price_source = "detail_button"
    if price_btn_val is not None:
        if qty_val > 1:
            if price_btn_val % qty_val == 0:
                unit_price = price_btn_val // qty_val
        else:
            unit_price = price_btn_val

    # 3) 左侧选中格底栏 OCR（同时读出剩余库存、划线原价、实付价；兼容滚动动态选框）
    slot_idx = int(slot_det["slot_idx"])
    slot_box_rel = slot_det.get("slot_box_rel")
    if isinstance(slot_box_rel, (tuple, list)) and len(slot_box_rel) == 4:
        cx0, ry0, cx1, ry1 = (
            float(slot_box_rel[0]),
            float(slot_box_rel[1]),
            float(slot_box_rel[2]),
            float(slot_box_rel[3]),
        )
    else:
        r_i, c_i = divmod(slot_idx, 3)
        cx0, cx1 = STORE_GRID_COLS[c_i]
        ry0, ry1 = STORE_GRID_ROWS[r_i]
    bot_y0 = ry0 + (ry1 - ry0) * 0.64
    bot_y1 = min(1.0, ry1 + 0.008)
    slot_bot_res = eng.recognize_text(_crop_rel(norm, (cx0, bot_y0, cx1, bot_y1))) or {}
    cand_unit_prices = (
        sorted({int(it["price"]) for it in unknowns if it.get("price") is not None and int(it["price"]) >= 0})
        if (unit_price is None and price_btn_is_action_only)
        else None
    )
    slot_bot = parse_slot_bottom_ocr(
        slot_bot_res.get("lines") or ([slot_bot_res.get("text")] if slot_bot_res.get("text") else []),
        expected_unit_price=unit_price,
        candidate_unit_prices=cand_unit_prices,
    )
    # 实机右侧黄色按钮仅显示「购买」时，安全回退采用左侧选中格实付单价（仍过库存/原价/撞名/唯一候选校验）
    if unit_price is None and price_btn_is_action_only and slot_bot.get("slot_price") is not None:
        unit_price = int(slot_bot["slot_price"])
        price_source = "slot_bottom"

    # 4) 多重校验唯一绑定 item_id
    bind = match_store_detail_to_unknown_item(
        title=raw_title,
        unit_price=unit_price,
        unknown_items=unknowns,
        known_names=known_names,
        exact_known_names=exact_known_names,
        slot_price=slot_bot.get("slot_price"),
        slot_stock=slot_bot.get("stock"),
        slot_orig_price=slot_bot.get("orig_price"),
    )
    if not bind.get("ok") or not isinstance(bind.get("item"), dict):
        return {
            "ok": False,
            "reason": str(bind.get("reason") or "bind_failed"),
            "title": raw_title,
            "slot_idx": slot_idx,
            "unit_price": unit_price,
            "price_source": price_source,
            "slot_bot": slot_bot,
            "candidate_ids": bind.get("candidate_ids") or [],
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    target_item = bind["item"]
    target_iid = int(target_item["id"])

    # 5) 右侧效果正文 + 火焰 PPA 泡 OCR 与解析
    desc_res = eng.recognize_text(_crop_rel(norm, STORE_DETAIL_DESC_ROI)) or {}
    desc_lines = desc_res.get("lines") or ([desc_res.get("text")] if desc_res.get("text") else [])
    has_flame_color, flame_ratio = detect_ppa_flame_bubble_color(norm)
    store_ppa = state.get("store_ppa") if isinstance(state, dict) else None

    detail = parse_store_detail_text(
        raw_title,
        [str(x) for x in desc_lines if str(x).strip()],
        store_ppa=store_ppa,
        has_ppa_bubble_color=has_flame_color,
        card_rarity=str(slot_det.get("rarity") or "unknown"),
        item_id=target_iid,
    )
    if not detail.get("ok"):
        return {
            "ok": False,
            "reason": str(detail.get("reason") or "detail_parse_failed"),
            "item_id": target_iid,
            "title": raw_title,
            "desc_lines": desc_lines,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    # 综合置信度（取标题/正文/价格三者的保守最小值；按钮仅写「购买」时同步纳入左卡底栏置信度）。
    # 严禁剔除 0.0 / 负值：标题或任一参与解析子项置信度 <= 0 时不得算出高综合置信度（宁漏勿错）。
    confs: list[float] = []
    for sub_res in (title_res, desc_res, price_res):
        try:
            c_val = float(sub_res.get("confidence", 0.0) or 0.0)
        except (TypeError, ValueError):
            c_val = 0.0
        confs.append(max(0.0, c_val))
    if price_source == "slot_bottom":
        try:
            c_bot = float(slot_bot_res.get("confidence", 0.0) or 0.0)
        except (TypeError, ValueError):
            c_bot = 0.0
        confs.append(max(0.0, c_bot))
    overall_conf = round(min(confs), 4) if confs else 0.0

    # 推断原价：优先日志 orig_price -> 左侧选中格划线原价 -> 若无折扣则实付价
    orig_price = target_item.get("orig_price")
    if orig_price is None:
        orig_price = slot_bot.get("orig_price")
    if orig_price is not None:
        orig_price = int(orig_price)

    chap_fam = "blizzard" if (isinstance(state, dict) and is_blizzard_chapter(state)) else "ch5"
    learned_entry: dict[str, Any] = {
        "item_id": target_iid,
        "chapter_family": chap_fam,
        "name": detail["name"],
        "cat": detail["cat"],
        "mode": detail["mode"],
        "orig_price": orig_price if orig_price is not None else int(unit_price or 0),
        "desc": detail["desc"],
        "confidence": overall_conf,
        "reason": detail["reason"],
        "approx": bool(detail.get("approx", False)),
        "is_probabilistic": bool(detail.get("is_probabilistic", False)),
        "_from_visual_ocr": True,
    }
    for opt_k in ("stat", "per_stat", "gain", "gain_min", "gain_max", "ps", "max_ps", "ps_cap_delta", "gold_gain", "uses_store_ppa", "ppa_bucket"):
        if detail.get(opt_k) is not None:
            learned_entry[opt_k] = detail[opt_k]
    if detail.get("ppa_bubble_val") is not None:
        learned_entry["ppa_bubble_val"] = int(detail["ppa_bubble_val"])

    return {
        "ok": True,
        "reason": detail["reason"],
        "item_id": target_iid,
        "slot_idx": slot_idx,
        "slot_mode": slot_det.get("slot_mode", "fixed_grid"),
        "rarity": slot_det.get("rarity", "unknown"),
        "flame_ratio": flame_ratio,
        "unit_price": unit_price,
        "price_source": price_source,
        "slot_bot": slot_bot,
        "learned_entry": learned_entry,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }


# =====================================================================
# 状态回写 & 众包 `store_ocr` 事件发射
# =====================================================================

LOCAL_STORE_OCR_CACHE_SCHEMA: int = 1
LOCAL_STORE_OCR_CACHE_TTL_SEC: int = 14 * 86400  # 14 天自动过期自愈，避免脏值永久滞留
_LOCAL_STORE_OCR_CACHE_FIELDS: tuple[str, ...] = (
    "item_id",
    "chapter_family",
    "name",
    "cat",
    "mode",
    "stat",
    "per_stat",
    "gain",
    "gain_min",
    "gain_max",
    "ps",
    "max_ps",
    "ps_cap_delta",
    "gold_gain",
    "orig_price",
    "uses_store_ppa",
    "ppa_bucket",
    "is_probabilistic",
    "is_free_gift",
    "confidence",
    "reason",
)
_LOCAL_CACHE_LOCK = threading.Lock()


def get_local_store_ocr_cache_path(base_dir: Optional[str] = None) -> str:
    """本机实验商店 OCR 轻量缓存路径（完全隔离于公共词典 `community_dict_overlay.json`）。"""
    root = base_dir if base_dir else pc.BASE_DIR
    return os.path.join(root, "data", "cache", "store_ocr_local_cache.json")


def _is_entry_in_static_or_overlay(iid: int, fam: str) -> bool:
    if fam == "blizzard" and iid in cc.BLIZZARD_STORE_ITEM_CATALOG:
        return True
    if fam == "ch5" and iid in cc.STORE_ITEM_CATALOG:
        return True
    if fam in ("blizzard", "ch5"):
        try:
            if crowd_dict.lookup_overlay_store_item(iid, fam) is not None:
                return True
        except Exception:
            pass
    return False


def _is_persistable_local_store_entry(entry: dict[str, Any], *, iid: int, fam: str) -> bool:
    """
    本机缓存严格准入门禁（与 `store_ocr` 上报同级别，杜绝近似/低置信/脏标题落盘）：
    1. 未被静态表或公共词典 overlay 收录，且非白神特供 ID；
    2. 非近似（`approx=False` 且 reason 非近似类）；
    3. 置信度 >= `MIN_STORE_OCR_CONFIDENCE`（默认 0.85）；
    4. 标题干净非污染且类别在白名单内。
    """
    if iid <= 0 or _is_known_shirakami_id(iid) or fam not in ("blizzard", "ch5"):
        return False
    if _is_entry_in_static_or_overlay(iid, fam):
        return False
    min_conf = float(getattr(crowd_dict, "MIN_STORE_OCR_CONFIDENCE", 0.85))
    try:
        conf = float(entry.get("confidence", 0.0) or 0.0)
    except (TypeError, ValueError):
        return False
    if conf < min_conf:
        return False
    if bool(entry.get("approx", False)):
        return False
    reason_s = str(entry.get("reason") or "")
    is_approx_fn = getattr(crowd_dict, "is_approx_store_ocr_reason", None)
    if callable(is_approx_fn) and is_approx_fn(reason_s):
        return False
    if _is_polluted_title(entry.get("name", ""), item_id=iid):
        return False
    if entry.get("cat") not in ("stat", "stamina", "gold", "special"):
        return False
    return True


def load_local_store_ocr_cache(
    cache_path: Optional[str] = None,
    *,
    now_ts: Optional[float] = None,
    chapter_family: Optional[str] = None,
) -> dict[int, dict[str, Any]]:
    """
    读取本机高置信商店 OCR 缓存（Fail-Closed，只补未知、绝不覆写静态表或公共 overlay）：
    - 自动剔除超过 14 天 TTL、已被静态表/overlay 收录、或未通过严格门禁的条目；
    - 仅用于本机状态预热（带 `_from_local_cache=True` 标记），绝不触发 `store_ocr` 众包上报。
    """
    path = cache_path or get_local_store_ocr_cache_path()
    now_f = float(time.time() if now_ts is None else now_ts)
    want_fam = str(chapter_family or "").strip().lower()
    out: dict[int, dict[str, Any]] = {}
    try:
        if not os.path.isfile(path):
            return out
        with _LOCAL_CACHE_LOCK:
            with open(path, "r", encoding="utf-8") as f:
                raw = json.load(f)
        if not isinstance(raw, dict):
            return out
        items = raw.get("items")
        if not isinstance(items, dict):
            return out
        for k_s, v_raw in items.items():
            if not isinstance(v_raw, dict):
                continue
            try:
                iid = int(v_raw.get("item_id", k_s) or 0)
                saved_at = float(v_raw.get("saved_at", 0.0) or 0.0)
            except (TypeError, ValueError):
                continue
            if iid <= 0 or saved_at <= 0.0:
                continue
            if (now_f - saved_at) > LOCAL_STORE_OCR_CACHE_TTL_SEC or (saved_at - now_f) > 86400.0:
                continue
            fam = str(v_raw.get("chapter_family") or "").strip().lower()
            if want_fam and fam != want_fam:
                continue
            if not _is_persistable_local_store_entry(v_raw, iid=iid, fam=fam):
                continue
            entry = {k: copy.deepcopy(v_raw[k]) for k in _LOCAL_STORE_OCR_CACHE_FIELDS if k in v_raw and v_raw[k] is not None}
            entry["item_id"] = iid
            entry["chapter_family"] = fam
            entry["saved_at"] = saved_at
            entry["_from_visual_ocr"] = True
            entry["_from_local_cache"] = True
            out[iid] = entry
    except Exception:
        return {}
    return out


def save_local_store_ocr_entry(
    entry: Optional[dict[str, Any]],
    *,
    cache_path: Optional[str] = None,
    now_ts: Optional[float] = None,
) -> bool:
    """
    将单条通过严格门禁的高置信 OCR 商店条目原子写入本机轻量缓存：
    - 顺手清理过期条目及已被静态表/公共 overlay 收录的冗余条目；
    - 仅保留白名单字段；任何异常安全吞掉并返回 False。
    """
    if not isinstance(entry, dict):
        return False
    try:
        iid = int(entry.get("item_id", 0) or 0)
    except (TypeError, ValueError):
        return False
    fam = str(entry.get("chapter_family") or "").strip().lower()
    if not _is_persistable_local_store_entry(entry, iid=iid, fam=fam):
        return False

    path = cache_path or get_local_store_ocr_cache_path()
    now_f = float(time.time() if now_ts is None else now_ts)
    try:
        with _LOCAL_CACHE_LOCK:
            kept: dict[str, dict[str, Any]] = {}
            if os.path.isfile(path):
                try:
                    with open(path, "r", encoding="utf-8") as f:
                        prev = json.load(f)
                    prev_items = prev.get("items") if isinstance(prev, dict) else None
                    if isinstance(prev_items, dict):
                        for k_old, v_old in prev_items.items():
                            if not isinstance(v_old, dict):
                                continue
                            try:
                                old_iid = int(v_old.get("item_id", k_old) or 0)
                                old_ts = float(v_old.get("saved_at", 0.0) or 0.0)
                            except (TypeError, ValueError):
                                continue
                            old_fam = str(v_old.get("chapter_family") or "").strip().lower()
                            if (
                                old_iid > 0
                                and old_ts > 0.0
                                and (now_f - old_ts) <= LOCAL_STORE_OCR_CACHE_TTL_SEC
                                and _is_persistable_local_store_entry(v_old, iid=old_iid, fam=old_fam)
                            ):
                                kept[str(old_iid)] = v_old
                except Exception:
                    kept = {}

            sanitized: dict[str, Any] = {
                k: copy.deepcopy(entry[k])
                for k in _LOCAL_STORE_OCR_CACHE_FIELDS
                if k in entry and entry[k] is not None
            }
            sanitized["item_id"] = iid
            sanitized["chapter_family"] = fam
            sanitized["saved_at"] = round(now_f, 3)
            kept[str(iid)] = sanitized

            os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
            storage_io.atomic_write_json(
                path,
                {
                    "schema": LOCAL_STORE_OCR_CACHE_SCHEMA,
                    "ttl_sec": LOCAL_STORE_OCR_CACHE_TTL_SEC,
                    "updated_at": round(now_f, 3),
                    "items": kept,
                },
                indent=2,
                ensure_ascii=False,
                sort_keys=True,
            )
            return True
    except Exception:
        return False


def apply_visual_store_detail_to_state(
    state: Optional[dict[str, Any]],
    learned_entry: Optional[dict[str, Any]],
    *,
    expected_shelf_sig: Optional[tuple] = None,
    persist_local_cache: bool = False,
    local_cache_path: Optional[str] = None,
    foreground_verified: Optional[bool] = None,
) -> dict[str, Any]:
    """
    将 OCR 解析命中的未知商店商品安全回写到 `state["blizzard_store_learned_map"]` 并按门禁发射 `store_ocr` 事件：
    - 校验货架指纹未漂移（防止切周/换店脏写）；
    - 硬锁「只补未知、绝不覆写静态表或 overlay」；
    - 仅当非近似、非脏标题且置信度达标时向 `state["_crowd_events"]` 追加 `store_ocr` 事件。
    """
    if not isinstance(state, dict) or not isinstance(learned_entry, dict):
        return {"applied": False, "reason": "invalid_args", "emitted_crowd": False}

    if expected_shelf_sig is not None and compute_store_shelf_signature(state) != expected_shelf_sig:
        return {"applied": False, "reason": "shelf_sig_changed", "emitted_crowd": False}

    try:
        iid = int(learned_entry.get("item_id", 0) or 0)
    except Exception:
        return {"applied": False, "reason": "invalid_item_id", "emitted_crowd": False}
    if iid <= 0 or _is_known_shirakami_id(iid):
        return {"applied": False, "reason": "ignored_item_id", "emitted_crowd": False}

    # 硬锁：绝不覆写静态表或公共词典 overlay，且拦截异常小 ID/非商品 ID 串场
    is_blz = is_blizzard_chapter(state)
    fam = "blizzard" if is_blz else ("ch5" if int(state.get("chapter_cfg_id", 5) or 5) == 5 else "other")
    if hasattr(crowd_dict, "is_valid_store_item_id_for_crowd") and not crowd_dict.is_valid_store_item_id_for_crowd(iid, fam):
        return {"applied": False, "reason": "invalid_store_item_id", "emitted_crowd": False}
    if is_blz and iid in cc.BLIZZARD_STORE_ITEM_CATALOG:
        return {"applied": False, "reason": "already_in_static", "emitted_crowd": False}
    if (not is_blz) and iid in cc.STORE_ITEM_CATALOG:
        return {"applied": False, "reason": "already_in_static", "emitted_crowd": False}
    if fam in ("blizzard", "ch5"):
        try:
            if crowd_dict.lookup_overlay_store_item(iid, fam) is not None:
                return {"applied": False, "reason": "already_in_overlay", "emitted_crowd": False}
        except Exception:
            pass

    learned_map = state.setdefault("blizzard_store_learned_map", {})
    if not isinstance(learned_map, dict):
        learned_map = {}
        state["blizzard_store_learned_map"] = learned_map

    clean_entry = copy.deepcopy(learned_entry)
    clean_entry["item_id"] = iid
    clean_entry["chapter_family"] = fam
    clean_entry["_from_visual_ocr"] = True
    learned_map[iid] = clean_entry

    # 诊断留痕（仅内存，不落盘不上传）
    diag = state.setdefault("_store_ocr_diag", {})
    if isinstance(diag, dict):
        diag[iid] = {
            "name": clean_entry.get("name", ""),
            "cat": clean_entry.get("cat", ""),
            "mode": clean_entry.get("mode", ""),
            "confidence": clean_entry.get("confidence", 0.0),
            "approx": bool(clean_entry.get("approx", False)),
            "reason": clean_entry.get("reason", ""),
        }

    emitted = False
    min_conf = float(getattr(crowd_dict, "MIN_STORE_OCR_CONFIDENCE", 0.85))
    conf = float(clean_entry.get("confidence", 0.0) or 0.0)
    is_approx = bool(clean_entry.get("approx", False))
    reason_s = str(clean_entry.get("reason") or "")
    is_approx_fn = getattr(crowd_dict, "is_approx_store_ocr_reason", None)
    if callable(is_approx_fn) and is_approx_fn(reason_s):
        is_approx = True

    # 负向 ps_cap_delta（如苦荞茶「本局精力上限-10」）目前尚未进入 crowd_dict / Worker store_ocr 白名单；
    # 严禁丢掉负代价字段上报（防公共词典误当无代价神药），先仅在本机学习表与轻量缓存完整生效。
    raw_cap_delta = clean_entry.get("ps_cap_delta")
    has_neg_cap_delta = False
    if raw_cap_delta is not None:
        try:
            has_neg_cap_delta = int(raw_cap_delta) < 0
        except (TypeError, ValueError):
            has_neg_cap_delta = True

    eff_fg_verified = (
        foreground_verified
        if foreground_verified is not None
        else clean_entry.get("foreground_verified")
    )
    fg_blocked = eff_fg_verified is False

    if (
        not is_approx
        and not has_neg_cap_delta
        and not fg_blocked
        and conf >= min_conf
        and not _is_polluted_title(clean_entry.get("name", ""), item_id=iid)
        and clean_entry.get("cat") in ("stat", "stamina", "gold", "special")
    ):
        ev: dict[str, Any] = {
            "type": "store_ocr",
            "item_id": iid,
            "chapter_family": fam,
            "name": clean_entry["name"],
            "cat": clean_entry["cat"],
            "mode": clean_entry.get("mode", ""),
            "confidence": conf,
            "reason": reason_s,
            "round": int(state.get("round", 0) or 0),
            "is_probabilistic": bool(clean_entry.get("is_probabilistic", False)),
        }
        for k in (
            "stat",
            "per_stat",
            "gain",
            "gain_min",
            "gain_max",
            "ps",
            "max_ps",
            "gold_gain",
            "orig_price",
            "uses_store_ppa",
            "ppa_bucket",
        ):
            if clean_entry.get(k) is not None:
                ev[k] = clean_entry[k]
        crowd_dict.append_crowd_event(state, ev)
        emitted = True

    persisted_local = False
    if persist_local_cache or local_cache_path is not None:
        persisted_local = save_local_store_ocr_entry(
            clean_entry,
            cache_path=local_cache_path,
        )

    return {
        "applied": True,
        "item_id": iid,
        "reason": "applied",
        "emitted_crowd": emitted,
        "persisted_local": persisted_local,
    }


# =====================================================================
# 零常驻线程的轻量按需商店详情轮询控制器（~1.2s 间隔）
# =====================================================================

class StoreDetailAutoCaptureController:
    """
    仅在游戏打开商店且货架存在未收录可买 `item_id` 时运行的轻量异步轮询器：
    - 全部商品已知、关店、或达到最大轮询次数时立即自动退出，零后台常驻开销；
    - 通过代数计数器 `_gen` 实现即时取消，切店/切周绝不向旧上下文回写。
    """

    def __init__(
        self,
        *,
        is_still_pending: Optional[Callable[[tuple], bool]] = None,
        get_parse_context: Optional[Callable[[tuple], Optional[tuple[list[dict[str, Any]], Optional[dict[str, Any]]]]]] = None,
        on_resolved: Optional[Callable[[tuple, int, dict[str, Any], dict[str, Any]], None]] = None,
        on_finished: Optional[Callable[[tuple, dict[str, Any]], None]] = None,
        capture_fn: Optional[Callable[[], Any]] = None,
        is_enabled_fn: Optional[Callable[[], bool]] = None,
        is_foreground_fn: Optional[Callable[[], bool]] = None,
        ocr_engine: Any = None,
        initial_delay_sec: float = 0.45,
        poll_interval_sec: float = 1.2,
        max_polls: int = 25,
        max_consecutive_ocr_errors: int = 5,
        circuit_breaker_cooldown_sec: float = 300.0,
    ) -> None:
        self.is_still_pending = is_still_pending
        self.get_parse_context = get_parse_context
        self.on_resolved = on_resolved
        self.on_finished = on_finished
        self.capture_fn = capture_fn
        self.is_enabled_fn = is_enabled_fn
        self.is_foreground_fn = is_foreground_fn
        self.ocr_engine = ocr_engine
        self.initial_delay_sec = max(0.0, float(initial_delay_sec))
        self.poll_interval_sec = max(0.05, float(poll_interval_sec))
        self.max_polls = max(1, int(max_polls))
        self.max_consecutive_ocr_errors = max(1, int(max_consecutive_ocr_errors))
        self.circuit_breaker_cooldown_sec = max(1.0, float(circuit_breaker_cooldown_sec))

        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._gen = 0
        self._closed = False
        self._in_flight_sig: Optional[tuple] = None
        self._completed_sigs: set[tuple] = set()
        self._diag_last: dict[str, Any] = {}
        self._consecutive_ocr_errors = 0
        self._circuit_broken_until = 0.0
        self._circuit_trip_count = 0

    def is_enabled(self) -> bool:
        if callable(self.is_enabled_fn):
            try:
                return bool(self.is_enabled_fn())
            except Exception:
                return False
        return True

    def is_circuit_broken(self, now_mono: Optional[float] = None) -> bool:
        now_t = time.monotonic() if now_mono is None else float(now_mono)
        with self._lock:
            if self._circuit_broken_until <= 0.0:
                return False
            if now_t >= self._circuit_broken_until:
                # 冷却期满后自动半开复位，允许下次商店视图重新探测
                self._circuit_broken_until = 0.0
                self._consecutive_ocr_errors = 0
                return False
            return True

    def reset_circuit_breaker(self) -> None:
        with self._lock:
            self._consecutive_ocr_errors = 0
            self._circuit_broken_until = 0.0

    def get_circuit_breaker_status(self) -> dict[str, Any]:
        now_t = time.monotonic()
        with self._lock:
            broken = self._circuit_broken_until > now_t
            return {
                "broken": broken,
                "consecutive_errors": int(self._consecutive_ocr_errors),
                "max_consecutive_errors": int(self.max_consecutive_ocr_errors),
                "cooldown_remaining_sec": round(max(0.0, self._circuit_broken_until - now_t), 1) if broken else 0.0,
                "trip_count": int(self._circuit_trip_count),
            }

    def _record_ocr_runtime_error(self) -> bool:
        """记录一次实质 OCR/抓屏异常；达到阈值时触发熔断并返回 True。"""
        with self._lock:
            self._consecutive_ocr_errors += 1
            if self._consecutive_ocr_errors >= self.max_consecutive_ocr_errors:
                self._circuit_broken_until = time.monotonic() + self.circuit_breaker_cooldown_sec
                self._circuit_trip_count += 1
                return True
            return False

    def _record_ocr_runtime_healthy(self) -> None:
        with self._lock:
            self._consecutive_ocr_errors = 0

    def _check_foreground_guard(self) -> bool:
        """前台焦点保护：防微信/浏览器弹窗遮挡误截；单测自定义 capture_fn 未注入探针时默认放行。"""
        if callable(self.is_foreground_fn):
            try:
                return bool(self.is_foreground_fn())
            except Exception:
                return False
        if callable(self.capture_fn):
            return True
        try:
            return bool(sc.is_game_window_foreground())
        except Exception:
            return False

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._gen += 1
            self._in_flight_sig = None
            self._stop_event.set()

    def cancel_pending(self) -> None:
        with self._lock:
            self._gen += 1
            self._in_flight_sig = None
            self._stop_event.set()

    def schedule_if_needed(self, shelf_sig: tuple) -> bool:
        """若当前货架含未知项、开关开启且未触发 OCR 熔断，则启动一轮轻量异步轮询。"""
        if not shelf_sig:
            return False
        if not self.is_enabled():
            return False
        if self.is_circuit_broken():
            return False
        with self._lock:
            if self._closed:
                return False
            if self._in_flight_sig == shelf_sig:
                return False
            if shelf_sig in self._completed_sigs:
                return False
            self._gen += 1
            gen_i = self._gen
            self._in_flight_sig = shelf_sig
            self._stop_event = threading.Event()
            stop_ev = self._stop_event

        th = threading.Thread(
            target=self._run_poll_loop,
            args=(shelf_sig, gen_i, stop_ev),
            name="lqsn-store-detail-ocr",
            daemon=True,
        )
        th.start()
        return True

    def _is_active(self, shelf_sig: tuple, gen_i: int) -> bool:
        if not self.is_enabled():
            return False
        with self._lock:
            if self._closed or self._gen != gen_i or self._in_flight_sig != shelf_sig:
                return False
        if callable(self.is_still_pending):
            try:
                return bool(self.is_still_pending(shelf_sig))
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

    def _run_poll_loop(self, shelf_sig: tuple, gen_i: int, stop_ev: threading.Event) -> None:
        last_parsed: dict[str, Any] = {"ok": False, "reason": "cancelled"}
        all_done = False
        polls_run = 0
        fail_counts: dict[str, int] = {}
        fail_samples: dict[str, dict[str, Any]] = {}
        fail_last_seq: dict[str, int] = {}
        transient_reasons = frozenset((
            "capture_failed",
            "empty_frame",
            "not_foreground",
            "panel_not_open",
            "no_selected_slot",
            "selected_known_item",
        ))
        ocr_error_reasons = frozenset((
            "ocr_unavailable",
            "ocr_failed",
            "ocr_exception",
            "capture_exception",
        ))
        try:
            if self.initial_delay_sec > 0 and stop_ev.wait(self.initial_delay_sec):
                return

            for _ in range(self.max_polls):
                if not self._is_active(shelf_sig, gen_i) or self.is_circuit_broken():
                    return

                ctx = None
                if callable(self.get_parse_context):
                    try:
                        ctx = self.get_parse_context(shelf_sig)
                    except Exception:
                        ctx = None
                if not isinstance(ctx, tuple) or len(ctx) != 2:
                    return
                store_items, state_snap = ctx
                unknowns, _ = collect_unknown_buyable_store_items(store_items or [], state_snap)
                if not unknowns:
                    all_done = True
                    last_parsed = {"ok": True, "reason": "all_unknowns_resolved"}
                    return

                fg_before = self._check_foreground_guard()
                if not fg_before:
                    polls_run += 1
                    last_parsed = {
                        "ok": False,
                        "reason": "not_foreground",
                        "foreground_verified": False,
                        "elapsed_ms": 0.0,
                    }
                    fail_counts["not_foreground"] = fail_counts.get("not_foreground", 0) + 1
                    fail_samples["not_foreground"] = dict(last_parsed)
                    fail_last_seq["not_foreground"] = polls_run
                    if stop_ev.wait(self.poll_interval_sec):
                        return
                    continue

                capture_exc = False
                try:
                    frame = self._capture_frame()
                except Exception as exc:
                    frame = None
                    capture_exc = True
                    storage_io.log_throttled_error("store_visual_parser.capture_frame", exc)

                polls_run += 1
                fg_after = self._check_foreground_guard() if (not capture_exc and frame is not None) else False
                fg_verified = bool(fg_before and fg_after)
                if capture_exc:
                    last_parsed = {"ok": False, "reason": "capture_exception", "elapsed_ms": 0.0}
                    fail_counts["capture_exception"] = fail_counts.get("capture_exception", 0) + 1
                    fail_samples["capture_exception"] = dict(last_parsed)
                    fail_last_seq["capture_exception"] = polls_run
                    if self._record_ocr_runtime_error():
                        last_parsed = {"ok": False, "reason": "ocr_circuit_broken", "elapsed_ms": 0.0}
                        return
                elif frame is not None and not fg_verified:
                    last_parsed = {
                        "ok": False,
                        "reason": "not_foreground",
                        "foreground_verified": False,
                        "elapsed_ms": 0.0,
                    }
                    fail_counts["not_foreground"] = fail_counts.get("not_foreground", 0) + 1
                    fail_samples["not_foreground"] = dict(last_parsed)
                    fail_last_seq["not_foreground"] = polls_run
                elif frame is not None:
                    try:
                        parsed = parse_store_detail_frame(
                            frame,
                            store_items=store_items or [],
                            state=state_snap,
                            ocr_engine=self.ocr_engine,
                        )
                    except Exception as exc:
                        storage_io.log_throttled_error("store_visual_parser.parse_frame", exc)
                        parsed = {"ok": False, "reason": "ocr_exception", "elapsed_ms": 0.0}
                    parsed["foreground_verified"] = fg_verified
                    if isinstance(parsed.get("learned_entry"), dict):
                        parsed["learned_entry"]["foreground_verified"] = fg_verified
                    last_parsed = parsed
                    rsn_now = str(parsed.get("reason") or "")
                    with self._lock:
                        self._diag_last = {
                            "reason": rsn_now,
                            "item_id": parsed.get("item_id"),
                            "elapsed_ms": parsed.get("elapsed_ms", 0.0),
                        }
                    if rsn_now in ocr_error_reasons or rsn_now.startswith("ocr_failed"):
                        fail_counts[rsn_now] = fail_counts.get(rsn_now, 0) + 1
                        fail_samples[rsn_now] = dict(parsed)
                        fail_last_seq[rsn_now] = polls_run
                        if self._record_ocr_runtime_error():
                            last_parsed = {"ok": False, "reason": "ocr_circuit_broken", "elapsed_ms": parsed.get("elapsed_ms", 0.0)}
                            return
                    else:
                        self._record_ocr_runtime_healthy()
                        if parsed.get("ok") and isinstance(parsed.get("learned_entry"), dict):
                            if not self._is_active(shelf_sig, gen_i):
                                return
                            iid = int(parsed["item_id"])
                            if callable(self.on_resolved):
                                try:
                                    self.on_resolved(shelf_sig, iid, dict(parsed["learned_entry"]), dict(parsed))
                                except Exception:
                                    pass
                            # 若仅剩这最后一个未知项，立刻提前结束
                            if len(unknowns) <= 1:
                                all_done = True
                                return
                        elif rsn_now == "no_unknown_items":
                            all_done = True
                            return
                        else:
                            rsn_fail = rsn_now or "unknown"
                            fail_counts[rsn_fail] = fail_counts.get(rsn_fail, 0) + 1
                            fail_samples[rsn_fail] = dict(parsed)
                            fail_last_seq[rsn_fail] = polls_run
                else:
                    fail_counts["capture_failed"] = fail_counts.get("capture_failed", 0) + 1
                    fail_samples.setdefault(
                        "capture_failed",
                        {"ok": False, "reason": "capture_failed", "elapsed_ms": 0.0},
                    )
                    fail_last_seq["capture_failed"] = polls_run

                if stop_ev.wait(self.poll_interval_sec):
                    return
        finally:
            should_notify = False
            with self._lock:
                if self._in_flight_sig == shelf_sig and self._gen == gen_i:
                    self._in_flight_sig = None
                    if all_done:
                        self._completed_sigs.add(shelf_sig)
                        if len(self._completed_sigs) > 32:
                            self._completed_sigs.clear()
                    should_notify = not self._closed
            if should_notify and callable(self.on_finished):
                final_meta = dict(last_parsed)
                if (not all_done) and fail_counts:
                    # 优先上报非瞬态实质失败原因（如 missing_detail_price/bind 失败），避免最后一拍过渡帧盖掉主因
                    non_transient = [k for k in fail_counts if k not in transient_reasons]
                    pool = non_transient or list(fail_counts.keys())
                    dominant = max(pool, key=lambda k: (fail_counts[k], fail_last_seq.get(k, 0)))
                    final_meta = dict(fail_samples.get(dominant) or last_parsed)
                    final_meta["polls"] = polls_run
                    final_meta["fail_counts"] = dict(fail_counts)
                    final_meta["fail_summary"] = ",".join(
                        f"{k}:{v}"
                        for k, v in sorted(fail_counts.items(), key=lambda kv: (-kv[1], kv[0]))
                    )
                    final_meta["last_reason"] = str(last_parsed.get("reason") or "")
                try:
                    self.on_finished(shelf_sig, final_meta)
                except Exception:
                    pass
