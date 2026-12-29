#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
roster_detail_parser.py — LQSNCoach 注册球员详情页/结算页日志触发自动补全引擎（100% 外部只读）

核心能力：
  1. 精准解析 `finalactor_base_info_view_v2`（注册球员详情页）与
     `edu_end_sign_actor_detail_view`（育成/托管结算注册页）：
     - 角色中文全名 → 100% 锁定 `actor_id`（并反哺 `RosterAvatarMatcher` 皮肤特征）；
     - 评价分与 `detail_min_score` 门槛门禁过滤（不达标静默跳过，0 打扰）；
     - 固定 1920×1080 逻辑坐标解析精准裸卡六维（`101..106`）；
     - 居中多胶囊检测 + HSV 色块判定位置适性（`gray` / `purple` / `rainbow` 彩位）；
     - 技能栏 6 列×2 行单格 2x 放大 OCR + `skill_catalog.json` 闭集词典纠偏 +
       圆章底色判品阶（彩大招 / 绿天赋 / 金技 / 蓝白技）锁定唯一 `skill_id`；
  2. 被动日志监听控制器 `RosterDetailAutoCaptureController`：
     - 监听 `OpenUIView` / `CloseUIView` 触发只读抓帧，与主动列表跟拍共享
       `storage_io.acquire_live_scan_slot` 并发锁；
     - 支持玩家在详情页滚屏查看更多技能时自动增量合并并去重；
     - 补全完成后后台静默原地更新 `data/roster_pool.json` 并通过回调刷新缓存，不在游戏内弹 HUD 提示。
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import threading
import time
from typing import Any, Callable, Optional

try:
    from PIL import Image
except ImportError:
    Image = None  # type: ignore

import local_ocr as locr
import profile_store
import roster_pool as rp
import roster_visual_scanner as rvs
import screen_capture as sc
import storage_io as sio
import visual_primitives as vp

_SRC_DIR = os.path.dirname(os.path.abspath(__file__))
_BASE_DIR = os.path.dirname(_SRC_DIR)
_REPO_ROOT_DEFAULT_ROSTER_POOL = os.path.normcase(
    os.path.abspath(os.path.join(_BASE_DIR, "data", "roster_pool.json"))
)


def _resolve_roster_pool_path(pool_path: Optional[str] = None, *, ensure_parent: bool = False) -> str:
    """动态解析注册球员库路径：显式参数 > 单测 monkeypatch 常量 > profile_store 当前账号路径。"""
    if pool_path:
        return str(pool_path)
    patched = getattr(rp, "ROSTER_POOL_PATH", None)
    if patched and os.path.normcase(os.path.abspath(str(patched))) != _REPO_ROOT_DEFAULT_ROSTER_POOL:
        return str(patched)
    return profile_store.get_roster_pool_path(ensure_parent=ensure_parent)

# 支持被动日志触发抓帧的两个详情视图
ROSTER_DETAIL_VIEWS: frozenset[str] = frozenset({
    "finalactor_base_info_view_v2",
    "edu_end_sign_actor_detail_view",
})
# 结算注册页被盖住或退出时的关联视图（用于停抓屏、追踪当场分解与退出确认入库）
SIGN_STOP_CAPTURE_VIEWS: frozenset[str] = frozenset({
    "education_end_reward_view",
    "education_auto_end_reward_view",
    "edu_end_note_breakdown_view",
    "lobby_main_view",
})
# 分解成笔记主界面（用于识别结算退出后秒分解撤回与分解页内现查现拆防幽灵卡）
NOTE_DECOMPOSE_CONTEXT_VIEWS: frozenset[str] = frozenset({
    "train_note_main_view_v2",
})
ROSTER_WATCHED_VIEWS: frozenset[str] = (
    ROSTER_DETAIL_VIEWS | SIGN_STOP_CAPTURE_VIEWS | NOTE_DECOMPOSE_CONTEXT_VIEWS
)
# 结算注册页关闭后，紧接着进入笔记分解页触发分解的自动撤回时间窗（秒）
POST_SIGN_DECOMPOSE_WINDOW_SEC: float = 60.0

# `finalactor_base_info_view_v2` 六维数值 1920×1080 逻辑坐标 ROI
DETAIL_STAT_ROIS_1080: dict[str, tuple[float, float, float, float]] = {
    "101": (1182, 224, 1348, 284),  # 投射
    "102": (1182, 290, 1348, 352),  # 弹跳
    "105": (1182, 358, 1348, 420),  # 运控
    "104": (1668, 228, 1834, 290),  # 体能
    "103": (1668, 298, 1834, 360),  # 防守
    "106": (1668, 364, 1834, 426),  # 意识
}
DETAIL_SKILL_COL_CX_1080: tuple[float, ...] = (899.0, 1063.0, 1227.0, 1391.0, 1555.0, 1719.0)
DETAIL_SKILL_ROWS_1080: tuple[tuple[float, float, float], ...] = (
    # (circle_cy, label_y0, label_y1)
    (801.0, 862.0, 916.0),
    (963.0, 1024.0, 1076.0),
)

# `edu_end_sign_actor_detail_view`（结算注册页）六维与技能 1920×1080 逻辑坐标 ROI
SIGN_STAT_ROIS_1080: dict[str, tuple[float, float, float, float]] = {
    "101": (1162, 380, 1332, 440),  # 投射
    "102": (1162, 448, 1332, 510),  # 弹跳
    "105": (1162, 518, 1332, 580),  # 运控
    "104": (1658, 390, 1834, 450),  # 体能
    "103": (1658, 458, 1834, 520),  # 防守
    "106": (1658, 528, 1834, 590),  # 意识
}
SIGN_SKILL_COL_CX_1080: tuple[float, ...] = (918.0, 1086.0, 1254.0, 1422.0, 1590.0, 1758.0)
SIGN_SKILL_ROWS_1080: tuple[tuple[float, float, float], ...] = (
    (718.0, 780.0, 834.0),
    (898.0, 958.0, 1012.0),
)

# 闭集技能词典索引缓存
_SKILL_DICT_INDEX: Optional[dict[str, Any]] = None


# ---------------------------------------------------------------------------
# 颜色与闭集技能词典匹配工具
# ---------------------------------------------------------------------------

def _rgb_to_hsv(r: float, g: float, b: float) -> tuple[float, float, float]:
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


def _levenshtein_distance(a: str, b: str) -> int:
    if a == b:
        return 0
    la, lb = len(a), len(b)
    if la == 0:
        return lb
    if lb == 0:
        return la
    prev = list(range(lb + 1))
    for i, ca in enumerate(a, 1):
        curr = [i]
        for j, cb in enumerate(b, 1):
            cost = 0 if ca == cb else 1
            curr.append(min(curr[j - 1] + 1, prev[j] + 1, prev[j - 1] + cost))
        prev = curr
    return prev[-1]


def _get_skill_dict_index() -> dict[str, Any]:
    global _SKILL_DICT_INDEX
    if _SKILL_DICT_INDEX is not None:
        return _SKILL_DICT_INDEX
    cat = rp.load_skill_catalog_map()
    by_name: dict[str, list[dict[str, Any]]] = {}
    for sid, info in cat.items():
        name = str(info.get("name") or "").strip()
        if not name:
            continue
        by_name.setdefault(name, []).append({
            "skill_id": int(sid),
            "name": name,
            "quality": int(info.get("quality") or 1),
            "rarity": str(info.get("rarity") or ""),
            "level": int(info.get("level") or 1),
        })
    # 同名条目稳定排序（优先 210xxx 现役公测 ID 与 level=1 基础档）
    for name, items in by_name.items():
        items.sort(key=lambda x: (
            0 if 210000 <= x["skill_id"] < 220000 else (1 if x["skill_id"] >= 1000000 else 2),
            x["level"],
            x["skill_id"],
        ))
    _SKILL_DICT_INDEX = {
        "by_name": by_name,
        "all_names": sorted(by_name.keys()),
    }
    return _SKILL_DICT_INDEX


def classify_skill_circle_color(circle_img: Any) -> str:
    """
    判定详情页技能圆章底色档位（2026-12-08 实机标定）：
      - `"rainbow"`：角色大招（高饱和多色分布，std_H >= 28 且覆盖多色相）
      - `"green"`：角色自带天赋（130 <= med_H <= 182，std_H < 25）
      - `"gold"`：金色技能（quality=2，18 <= med_H <= 62，mean_S >= 0.30）
      - `"blue"`：蓝/白技能（quality=1，182 <= med_H <= 235）
      - `"unknown"`：无法确定
    """
    if Image is None or circle_img is None:
        return "unknown"
    small = circle_img.convert("RGB").resize((24, 24))
    px = vp.img_pixels(small)
    sat_hues: list[float] = []
    sats: list[float] = []
    buckets: set[int] = set()
    for r, g, b in px:
        hv, sv, vv = _rgb_to_hsv(r, g, b)
        sats.append(sv)
        if sv > 0.16 and vv > 0.25:
            sat_hues.append(hv)
            buckets.add(int(hv // 45))
    if len(sat_hues) < 40:
        return "unknown"
    mean_s = sum(sats) / max(1, len(sats))
    sat_hues.sort()
    med_h = sat_hues[len(sat_hues) // 2]
    mean_h = sum(sat_hues) / len(sat_hues)
    std_h = math.sqrt(sum((x - mean_h) ** 2 for x in sat_hues) / len(sat_hues))

    # 彩底大招：色相分散且覆盖 ≥3 个 45° 色桶
    if std_h >= 28.0 and len(buckets) >= 3:
        return "rainbow"
    if 130.0 <= med_h <= 182.0:
        return "green"
    if 18.0 <= med_h <= 62.0 and mean_s >= 0.28:
        return "gold"
    if 182.0 <= med_h <= 238.0:
        return "blue"
    # 兜底：若偏紫且分散仍归大招
    if 235.0 <= med_h <= 330.0 and std_h >= 20.0:
        return "rainbow"
    return "unknown"


def match_skill_from_catalog(
    raw_ocr_text: str,
    color_tier: str,
    *,
    actor_id: int = 0,
) -> dict[str, Any]:
    """
    闭集技能词典纠偏 + 圆章色档锁唯一 `skill_id`：
      - 精确命中优先，其次允许 ≤1 字（4字以上允许≤2字）编辑距离纠偏；
      - 同名多档时按 `color_tier`（`rainbow`→10xx大招、`green`→20xx天赋、
        `gold`→quality=2、`blue`→quality=1）精准唯一锁定！
    """
    clean = re.sub(r"[\s·・•\-_.,，。!！?？:：\[\]()（）]+", "", str(raw_ocr_text or "").strip())
    if len(clean) < 2:
        return {"matched": False, "raw_text": clean, "color_tier": color_tier}

    idx = _get_skill_dict_index()
    by_name = idx["by_name"]

    matched_name = ""
    match_dist = 0
    if clean in by_name:
        matched_name = clean
        match_dist = 0
    else:
        max_dist = 1 if len(clean) <= 4 else 2
        best_d = max_dist + 1
        best_n = ""
        for cand in idx["all_names"]:
            if abs(len(cand) - len(clean)) > max_dist:
                continue
            d = _levenshtein_distance(clean, cand)
            if d < best_d:
                best_d = d
                best_n = cand
                if d == 1 and len(clean) >= 4:
                    break
        if best_n and best_d <= max_dist:
            matched_name = best_n
            match_dist = best_d

    if not matched_name:
        return {"matched": False, "raw_text": clean, "color_tier": color_tier}

    entries = list(by_name[matched_name])
    chosen = entries[0]

    # 按角色大招/自带天赋/金技/蓝技精确过滤
    actor_suffix = (int(actor_id) % 100) if int(actor_id or 0) >= 1000 else 0
    if color_tier == "rainbow":
        ults = [e for e in entries if 1_000_000 <= e["skill_id"] < 2_000_000]
        if actor_suffix > 0:
            exact_ult = [e for e in ults if (e["skill_id"] // 1000) == (1000 + actor_suffix)]
            if exact_ult:
                ults = exact_ult
        if ults:
            chosen = ults[0]
    elif color_tier == "green":
        tals = [e for e in entries if 2_000_000 <= e["skill_id"] < 3_000_000]
        if actor_suffix > 0:
            exact_tal = [e for e in tals if (e["skill_id"] // 1000) == (2000 + actor_suffix)]
            if exact_tal:
                tals = exact_tal
        if tals:
            chosen = tals[0]
    elif color_tier == "gold":
        golds = [e for e in entries if e["quality"] >= 2 and e["skill_id"] < 1_000_000]
        if not golds:
            golds = [e for e in entries if e["quality"] >= 2]
        if golds:
            chosen = golds[0]
    elif color_tier == "blue":
        blues = [e for e in entries if e["quality"] == 1 and e["skill_id"] < 1_000_000]
        if not blues:
            blues = [e for e in entries if e["quality"] == 1]
        if blues:
            chosen = blues[0]

    return {
        "matched": True,
        "skill_id": int(chosen["skill_id"]),
        "name": str(chosen["name"]),
        "quality": int(chosen["quality"]),
        "color_tier": color_tier,
        "raw_text": clean,
        "edit_distance": match_dist,
    }


def classify_position_pill_suit(pill_img: Any) -> str:
    """
    判定详情页左侧位置胶囊适性色档（2026-12-09 四档实机标定）：
      - `"rainbow"`：彩位（横跨黄+绿青+蓝紫多色带，实测 frac_gc ~0.42、30°色桶 10 桶）
      - `"gold"`：金位（单一金黄暖色，实测 sat_ratio ~0.61、med_H ~45、std_H ~8、frac_y ~0.99）
      - `"purple"`：紫位（蓝紫底色，实测 sat_ratio ~0.52、med_H ~262、frac_bp ~0.74~0.80）
      - `"gray"`：灰位（低饱和灰底，实测 sat_ratio ~0.12~0.14）
    """
    if Image is None or pill_img is None:
        return "gray"
    small = pill_img.convert("RGB").resize((40, 18))
    px = vp.img_pixels(small)
    sat_hues: list[float] = []
    buckets30: set[int] = set()
    for r, g, b in px:
        hv, sv, vv = _rgb_to_hsv(r, g, b)
        if sv > 0.16 and vv > 0.25:
            sat_hues.append(hv)
            buckets30.add(int(hv // 30))
    sat_ratio = len(sat_hues) / max(1, len(px))
    if sat_ratio < 0.28 or not sat_hues:
        return "gray"

    sat_hues.sort()
    tot = len(sat_hues)
    med_h = sat_hues[tot // 2]
    frac_y = sum(1 for hv in sat_hues if 20.0 <= hv <= 68.0) / tot
    frac_gc = sum(1 for hv in sat_hues if 75.0 <= hv <= 195.0) / tot
    frac_bp = sum(1 for hv in sat_hues if 195.0 < hv <= 325.0) / tot

    # 彩位：独有大片绿/青色过渡带且横跨至少两个色域（绝不与纯金或紫位混黄字重叠）
    if (frac_gc >= 0.14 and (frac_y >= 0.10 or frac_bp >= 0.08)) or (len(buckets30) >= 6 and frac_gc >= 0.10):
        return "rainbow"
    # 金位：高饱和纯黄/金橙胶囊（几乎不含绿青与蓝紫）
    if 20.0 <= med_h <= 68.0 and frac_y >= 0.65 and frac_gc < 0.10 and frac_bp < 0.15:
        return "gold"
    # 紫位：蓝紫主导
    if frac_bp >= 0.45 or 215.0 <= med_h <= 325.0:
        return "purple"
    if frac_y >= 0.55 and frac_gc < 0.10:
        return "gold"
    return "purple"


def is_own_roster_detail_frame(
    img: Any,
    geo: rvs.FrameGeometry,
    eng: locr.LocalOcrEngine,
) -> bool:
    """
    判定 `finalactor_base_info_view_v2` 是否为「己方可编辑注册球员详情页」：
      - 己方注册球员左下角操作栏同时存在「标签」与「训练记录」按钮（且头像下有锁按钮）；
      - 查看他人展示球员（排行榜/竞技场/好友/协会等）及育成中查看未注册球员均无「标签」按钮。
    """
    if img is None or eng is None:
        return False
    btn_crop = geo.crop_1080(img, 220, 870, 620, 1020)
    up = btn_crop.resize(
        (btn_crop.size[0] * 2, btn_crop.size[1] * 2),
        getattr(getattr(Image, "Resampling", Image), "BICUBIC", 3),
    )
    res = eng.recognize_text(up, single_line=False)
    lines = res.get("lines") or [str(res.get("text") or "")]
    blob = "".join(str(x) for x in lines)
    return ("标签" in blob) or ("标" in blob) or ("签" in blob)


# ---------------------------------------------------------------------------
# 详情页与结算注册页固定 ROI 解析
# ---------------------------------------------------------------------------

def _ocr_single_int(crop: Any, eng: locr.LocalOcrEngine, *, min_val: int, max_val: int) -> int:
    if crop is None or eng is None:
        return 0
    cw, ch = crop.size
    up = crop.resize((cw * 2, ch * 2), getattr(getattr(Image, "Resampling", Image), "BICUBIC", 3))
    res = eng.recognize_text(up, single_line=True)
    if not res.get("ok"):
        return 0
    txt = re.sub(r"[\s,]+", "", str(res.get("text") or ""))
    nums = re.findall(r"\d{3,5}", txt)
    for n_str in nums:
        val = int(n_str)
        if min_val <= val <= max_val:
            return val
    return 0


def _detect_detail_position_pills(
    img: Any,
    geo: rvs.FrameGeometry,
    eng: locr.LocalOcrEngine,
) -> tuple[list[str], dict[str, str]]:
    """
    在详情页左侧下方 `x in [260..790], y in [748..824]` 读取居中排列的 1~3 个位置胶囊：
      - 整条一次 OCR 拿到从左到右有序位置列表（零分段阈值脆弱性）；
      - 按实机严格对称中心 `cx_mid = 524.0, step = 162.0, half_w = 68.0` 精切每个胶囊判灰/紫/彩。
    """
    strip = geo.crop_1080(img, 260, 748, 790, 824)
    up = strip.resize((strip.size[0] * 2, strip.size[1] * 2), getattr(getattr(Image, "Resampling", Image), "BICUBIC", 3))
    res = eng.recognize_text(up, single_line=False)
    lines = res.get("lines") or [str(res.get("text") or "")]
    raw_blob = " ".join(str(x) for x in lines)

    # 按文本出现顺序提取位置词（保持与屏幕上从左到右的胶囊顺序完全一致）
    ordered_codes: list[str] = []
    pos_pattern = re.compile(r"控球后卫|得分后卫|小前锋|大前锋|控卫|分卫|小前|大前|中锋")
    for m in pos_pattern.finditer(raw_blob):
        code = rp.POS_CN_TO_CODE.get(m.group(0))
        if code and code not in ordered_codes:
            ordered_codes.append(code)

    if not ordered_codes:
        return [], {}

    n = len(ordered_codes)
    cx_mid = 524.0
    step = 162.0
    half_w = 68.0
    pos_suit: dict[str, str] = {}
    for idx, code in enumerate(ordered_codes):
        cx = cx_mid + (idx - (n - 1) / 2.0) * step
        pill_crop = geo.crop_1080(img, cx - half_w, 750, cx + half_w, 822)
        pos_suit[code] = classify_position_pill_suit(pill_crop)

    return rp.normalize_positions(ordered_codes), pos_suit


def _has_dark_skill_label_bar(label_img: Any) -> bool:
    """检查技能名称条是否为实机深蓝圆角胶囊（排除空白槽位）。"""
    if Image is None or label_img is None:
        return False
    small = label_img.convert("RGB").resize((24, 10))
    px = vp.img_pixels(small)
    if not px:
        return False
    # 深蓝底色特征：R < 95, G < 125, B > 60 且 B >= R + 12（周围是纯白底 RGB > 240）
    dark_blue = sum(1 for r, g, b in px if r < 95 and g < 125 and 50 <= b <= 165 and b >= r + 10)
    return (dark_blue / len(px)) >= 0.22


def _parse_skill_grid(
    img: Any,
    geo: rvs.FrameGeometry,
    eng: locr.LocalOcrEngine,
    *,
    col_cxs: tuple[float, ...],
    rows_spec: tuple[tuple[float, float, float], ...],
    actor_id: int = 0,
) -> tuple[list[int], list[str], list[dict[str, Any]]]:
    """解析详情页/结算页 6×2 技能网格，返回 `(skill_ids, skill_names, unverified_skills)`。"""
    skill_ids: list[int] = []
    skill_names: list[str] = []
    unverified: list[dict[str, Any]] = []
    seen_ids: set[int] = set()

    for cy, ly0, ly1 in rows_spec:
        for cx in col_cxs:
            label_crop = geo.crop_1080(img, cx - 78, ly0, cx + 78, ly1)
            if not _has_dark_skill_label_bar(label_crop):
                continue
            circle_crop = geo.crop_1080(img, cx - 44, cy - 44, cx + 44, cy + 44)
            color_tier = classify_skill_circle_color(circle_crop)

            cw, ch = label_crop.size
            up = label_crop.resize((cw * 2, ch * 2), getattr(getattr(Image, "Resampling", Image), "BICUBIC", 3))
            ocr_res = eng.recognize_text(up, single_line=True)
            raw_txt = str(ocr_res.get("text") or "").strip()
            if not raw_txt:
                continue

            m = match_skill_from_catalog(raw_txt, color_tier, actor_id=actor_id)
            if m.get("matched"):
                sid = int(m["skill_id"])
                if sid not in seen_ids:
                    seen_ids.add(sid)
                    skill_ids.append(sid)
                    skill_names.append(str(m["name"]))
            else:
                unverified.append({
                    "raw_text": raw_txt,
                    "color_tier": color_tier,
                })
    return skill_ids, skill_names, unverified


def detect_detail_page_kind(
    img: Any,
    geo: rvs.FrameGeometry,
    eng: locr.LocalOcrEngine,
) -> str:
    """
    判定当前帧是注册球员详情页 (`finalactor_base_info_view_v2`)、
    结算注册页 (`edu_end_sign_actor_detail_view`) 还是其他页面 (`""`)。
    """
    title_crop = geo.crop_1080(img, 340, 145, 700, 248)
    t_res = eng.recognize_text(title_crop, single_line=True)
    t_txt = str(t_res.get("text") or "").strip()
    if not ("注册" in t_txt and "球" in t_txt):
        return ""

    # 区分详情页（有「属性成长率」且左下有「训练记录」）vs 结算注册页（右下有「下一步」）
    growth_crop = geo.crop_1080(img, 880, 425, 1085, 486)
    g_res = eng.recognize_text(growth_crop, single_line=True)
    if "成长" in str(g_res.get("text") or ""):
        return "finalactor_base_info_view_v2"

    next_crop = geo.crop_1080(img, 1520, 960, 1810, 1040)
    n_res = eng.recognize_text(next_crop, single_line=True)
    if "下一步" in str(n_res.get("text") or ""):
        return "edu_end_sign_actor_detail_view"

    # 兜底检测技能标题条位置
    sk_det = geo.crop_1080(img, 1200, 665, 1380, 728)
    if "技能" in str(eng.recognize_text(sk_det, single_line=True).get("text") or ""):
        return "finalactor_base_info_view_v2"
    sk_sign = geo.crop_1080(img, 840, 588, 1010, 650)
    if "技能" in str(eng.recognize_text(sk_sign, single_line=True).get("text") or ""):
        return "edu_end_sign_actor_detail_view"
    return ""


def scan_roster_detail_frame(
    frame_or_path: Any,
    *,
    view_hint: str = "",
    min_score_filter: int = 0,
    require_own_card: bool = True,
    ocr_engine: Optional[locr.LocalOcrEngine] = None,
    avatar_matcher: Optional[rvs.RosterAvatarMatcher] = None,
) -> dict[str, Any]:
    """
    解析单帧注册球员详情页或结算注册页。
    - `require_own_card=True`（默认）：对 `finalactor_base_info_view_v2` 强制校验左下角「标签」按钮，
      拦截查看他人展示球员与育成中未注册球员详情，返回 `skipped_other_player=True` 静默跳过；
    - 若设置 `min_score_filter > 0` 且卡片评价分低于门槛，返回 `skipped_below_threshold=True`
      以实现零打扰静默过滤。
    """
    img, geo = rvs.load_and_prepare_frame(frame_or_path)
    eng = ocr_engine if ocr_engine is not None else locr.get_default_ocr_engine()

    view_kind = str(view_hint or "").strip()
    if view_kind not in ROSTER_DETAIL_VIEWS:
        view_kind = detect_detail_page_kind(img, geo, eng)
    if view_kind not in ROSTER_DETAIL_VIEWS:
        return {"ok": False, "reason": "not_roster_detail_view"}

    is_sign = (view_kind == "edu_end_sign_actor_detail_view")
    is_own_card = True if is_sign else is_own_roster_detail_frame(img, geo, eng)
    if require_own_card and not is_own_card:
        return {
            "ok": True,
            "skipped_other_player": True,
            "is_own_card": False,
            "reason": "other_player_or_readonly_detail",
            "view_kind": view_kind,
        }

    # 1. 优先读取评价分，做门槛门禁（未达标直接秒退，省掉后面 18 次 OCR！）
    if is_sign:
        score = _ocr_single_int(geo.crop_1080(img, 1220, 218, 1480, 290), eng, min_val=1500, max_val=35000)
        if score <= 0:
            score = _ocr_single_int(geo.crop_1080(img, 295, 390, 480, 456), eng, min_val=1500, max_val=35000)
    else:
        score = _ocr_single_int(geo.crop_1080(img, 305, 376, 500, 446), eng, min_val=1500, max_val=35000)
        if score <= 0:
            score = _ocr_single_int(geo.crop_1080(img, 345, 390, 510, 456), eng, min_val=1500, max_val=35000)

    if score <= 0:
        return {"ok": False, "reason": "score_not_found", "view_kind": view_kind}

    if min_score_filter > 0 and score < int(min_score_filter):
        return {
            "ok": True,
            "skipped_below_threshold": True,
            "score": score,
            "min_score_filter": int(min_score_filter),
            "view_kind": view_kind,
        }

    # 2. 读取角色中文名并锁定 actor_id
    name_roi = (355, 724, 715, 792) if is_sign else (355, 672, 705, 742)
    name_crop = geo.crop_1080(img, *name_roi)
    up_name = name_crop.resize((name_crop.size[0] * 2, name_crop.size[1] * 2), getattr(getattr(Image, "Resampling", Image), "BICUBIC", 3))
    name_res = eng.recognize_text(up_name, single_line=True)
    raw_name = str(name_res.get("text") or "").strip()
    aid = rp.resolve_actor_id_by_name(raw_name)
    meta = rp.get_actor_meta(aid)
    actor_name = str(meta.get("short_name") or raw_name)
    style = str(meta.get("style") or "")

    # 顺手注册皮肤头像样本，反哺列表扫卡
    if aid > 0:
        matcher = avatar_matcher if avatar_matcher is not None else rvs.get_default_roster_avatar_matcher()
        av_crop = geo.crop_1080(img, 370, 330, 686, 646)
        matcher.register_skin_sample(aid, av_crop)

    # 3. 位置与适性（灰/紫/彩）
    if is_sign:
        top_pos_crop = geo.crop_1080(img, 540, 315, 735, 392)
        up_tp = top_pos_crop.resize((top_pos_crop.size[0] * 2, top_pos_crop.size[1] * 2))
        tp_txt = str(eng.recognize_text(up_tp, single_line=True).get("text") or "")
        positions = rp.normalize_positions(tp_txt)
        pos_suit = {}
    else:
        positions, pos_suit = _detect_detail_position_pills(img, geo, eng)
        if not positions:
            top_pos_crop = geo.crop_1080(img, 540, 308, 755, 386)
            up_tp = top_pos_crop.resize((top_pos_crop.size[0] * 2, top_pos_crop.size[1] * 2))
            tp_txt = str(eng.recognize_text(up_tp, single_line=True).get("text") or "")
            positions = rp.normalize_positions(tp_txt)

    # 4. 固定坐标解析精准裸卡六维
    stat_rois = SIGN_STAT_ROIS_1080 if is_sign else DETAIL_STAT_ROIS_1080
    stats_6d: dict[str, int] = {}
    for sk, roi in stat_rois.items():
        val = _ocr_single_int(geo.crop_1080(img, *roi), eng, min_val=100, max_val=9999)
        if val > 0:
            stats_6d[sk] = val

    # 5. 解析技能栏（6 列 × 2 行 + 圆章底色判品阶 + 闭集词典纠偏）
    col_cxs = SIGN_SKILL_COL_CX_1080 if is_sign else DETAIL_SKILL_COL_CX_1080
    rows_spec = SIGN_SKILL_ROWS_1080 if is_sign else DETAIL_SKILL_ROWS_1080
    skill_ids, skill_names, unverified = _parse_skill_grid(
        img,
        geo,
        eng,
        col_cxs=col_cxs,
        rows_spec=rows_spec,
        actor_id=aid,
    )

    card = rp.normalize_roster_card({
        "actor_id": aid,
        "actor_name": actor_name,
        "score": score,
        "tier": rp.infer_tier_from_score(score),
        "style": style,
        "positions": positions,
        "pos_suit": pos_suit,
        "stats_6d": stats_6d if len(stats_6d) == 6 else {},
        "stats_source": "visual_detail" if len(stats_6d) == 6 else "",
        "skill_ids": skill_ids,
        "skill_names": skill_names,
        "unverified_skills": unverified,
        "skills_source": "visual_detail" if (skill_ids or unverified) else "",
        "data_source": "visual_detail",
    })

    return {
        "ok": True,
        "skipped_below_threshold": False,
        "skipped_other_player": False,
        "is_own_card": is_own_card,
        "view_kind": view_kind,
        "raw_name": raw_name,
        "card": card,
    }


# ---------------------------------------------------------------------------
# 日志触发被动详情自动补全控制器（跨 Win / Linux / Dashboard 共用）
# ---------------------------------------------------------------------------

class RosterDetailAutoCaptureController:
    """
    监听 `finalactor_base_info_view_v2` / `edu_end_sign_actor_detail_view` 打开与关闭信号：
      - `finalactor_base_info_view_v2`（玩家在球员库点开现存卡详情）：抓到即刻落盘入库，
        停留期间若滚动技能栏自动增量合并；
      - `edu_end_sign_actor_detail_view`（育成/托管结算注册页）：先暂存到结算会话，
        切入奖励页时立刻停止多余抓屏；若结算期间玩家在 `edu_end_note_breakdown_view`
        触发 `note.cs_batch_note_trans_finalactors` 当场分解成笔记，则直接丢弃暂存卡
        （绝不污染现存球员库，且用会话序号免疫异步 OCR 竞态）；仅当退出结算且未分解时
        才正式落盘入库并播报；
      - 同时监听 `roster` 域脏标事件（新签约/事后批量分解/编队变动），自动落盘标脏；
      - 与主动列表跟拍通过 `storage_io.acquire_live_scan_slot` 互斥，绝不抢屏冲突。
    """

    def __init__(
        self,
        *,
        owner: str = "roster_detail_auto",
        pool_path: Optional[str] = None,
        on_captured: Optional[Callable[[dict[str, Any]], None]] = None,
        capture_fn: Optional[Callable[[], Any]] = None,
        ocr_engine: Optional[locr.LocalOcrEngine] = None,
    ):
        self.owner = str(owner or "roster_detail_auto")
        self._explicit_pool_path = pool_path
        self.on_captured = on_captured
        self.capture_fn = capture_fn
        self.ocr_engine = ocr_engine

        self._lock = threading.Lock()
        self._active_view: str = ""
        self._active_session_id: int = 0
        self._stop_evt = threading.Event()
        self._worker: Optional[threading.Thread] = None
        self._last_captured_sig: Optional[Any] = None
        self._last_other_detail_rpc_ts: float = 0.0
        self._sign_session_seq: int = 0
        self._sign_session: Optional[dict[str, Any]] = None
        self._in_note_bag_view: bool = False
        self._note_bag_staged_cards: list[dict[str, Any]] = []
        self._closed = False

    @property
    def pool_path(self) -> str:
        return _resolve_roster_pool_path(self._explicit_pool_path, ensure_parent=False)

    @pool_path.setter
    def pool_path(self, value: Optional[str]) -> None:
        self._explicit_pool_path = value

    def close(self) -> None:
        self._closed = True
        self._stop_evt.set()
        w = self._worker
        if w is not None and w.is_alive() and w is not threading.current_thread():
            try:
                w.join(timeout=1.5)
            except Exception:
                pass
        pending_card = None
        pending_note_bag_cards: list[dict[str, Any]] = []
        with self._lock:
            sess = self._sign_session
            if (
                sess is not None
                and not sess.get("decomposed")
                and not sess.get("committed")
                and sess.get("card") is not None
            ):
                sess["closed"] = True
                sess["committed"] = True
                pending_card = dict(sess["card"])
            self._sign_session = None
            if self._note_bag_staged_cards:
                pending_note_bag_cards = [dict(c) for c in self._note_bag_staged_cards]
                self._note_bag_staged_cards = []
            self._in_note_bag_view = False
        if pending_card is not None:
            try:
                self._commit_card_to_pool(pending_card)
            except Exception:
                pass
        for staged_c in pending_note_bag_cards:
            try:
                self._commit_card_to_pool(staged_c)
            except Exception:
                pass

    def feed_log_line(self, line: str) -> None:
        """供 Linux HUD 等逐行读日志场景直接喂入原始日志行。"""
        if self._closed or not line:
            return
        evs: list[dict[str, Any]] = []
        # 监听查看他人展示球员 RPC（紧接 OpenUIView finalactor_base_info_view_v2，用于日志前置拦截）
        if (
            "cs_get_showcase_finalactor_detail" in line
            or "personal_info_others_team_view" in line
        ):
            self._last_other_detail_rpc_ts = time.monotonic()
            return
        if "[UIManager]" in line and ("OpenUIView" in line or "CloseUIView" in line or "HideUIView" in line):
            m = re.search(
                r"(OpenUIView|CloseUIView|HideUIView)(?:</color>|:)?\s+(?:\d+\s+(?:(?:true|false)\s+)?)?([a-zA-Z0-9_.]+)",
                line,
            )
            if m:
                op, vn = m.group(1), m.group(2).rsplit(".", 1)[-1]
                if vn in ROSTER_WATCHED_VIEWS:
                    is_other = (
                        op == "OpenUIView"
                        and vn == "finalactor_base_info_view_v2"
                        and (time.monotonic() - self._last_other_detail_rpc_ts) <= 4.0
                    )
                    ev: dict[str, Any] = {"kind": "view_open" if op == "OpenUIView" else "view_close", "name": vn}
                    if is_other:
                        ev["other_player"] = True
                    evs.append(ev)
        if "dispatch:" in line and "card.sc_add_finalactor" in line:
            evs.append({
                "kind": "inventory_dirty",
                "domain": "roster",
                "event": "card.sc_add_finalactor",
                "label": "新签约/托管产出注册球员",
            })
        elif "dispatch:" in line and "note.cs_batch_note_trans_finalactors" in line:
            evs.append({"kind": "note_rpc", "name": "note.cs_batch_note_trans_finalactors"})
            evs.append({
                "kind": "inventory_dirty",
                "domain": "roster",
                "event": "note.cs_batch_note_trans_finalactors",
                "label": "分解注册球员成笔记",
            })
        elif "dispatch:" in line and "card.cs_multi_finalactor_group" in line:
            evs.append({
                "kind": "inventory_dirty",
                "domain": "roster",
                "event": "card.cs_multi_finalactor_group",
                "label": "更新出战编队",
            })
        if evs:
            self.handle_events(evs)

    def _is_in_active_sign_session_locked(self) -> bool:
        sess = self._sign_session
        return bool(sess is not None and not sess.get("closed"))

    def _handle_sign_breakdown_rpc(self) -> bool:
        """
        处理 `note.cs_batch_note_trans_finalactors` 分解回包：
          1. 结算会话尚未关闭（如结算页内 `edu_end_note_breakdown_view` 当场分解）：
             直接标记已分解、丢弃暂存卡（若已提前落盘则撤回归档），返回 `True`
             （表示已被结算会话完全吸收，净变化为 0，不误标球员库脏位）；
          2. 结算刚关闭不久且玩家紧接着在 `train_note_main_view_v2` 触发分解：
             若刚才结算提交的是一张全新入库卡且仍在 `POST_SIGN_DECOMPOSE_WINDOW_SEC`
             时间窗内，自动撤回归档该卡（或拦截晚到的异步 OCR），并返回 `False`
             以继续标脏（因笔记页批量分解可能同时分解了其他老卡）；
          3. 若在 `train_note_main_view_v2` 内查看过尚未入库的卡片详情后紧接着点分解，
             丢弃这批分解前暂存的新卡，防止现查现拆留下幽灵卡（绝不影响已有卡）。
        """
        discarded_card: Optional[dict[str, Any]] = None
        rollback_key = ""
        rollback_reason = "edu_end_decomposed"
        handled_in_session = False
        post_sign_rollback = False
        discarded_note_bag_count = 0
        now_mono = time.monotonic()

        with self._lock:
            sess = self._sign_session
            if sess is not None and not sess.get("closed"):
                handled_in_session = True
                already_decomposed = bool(sess.get("decomposed"))
                sess["decomposed"] = True
                if not already_decomposed:
                    if sess.get("committed") and sess.get("committed_card_key") and sess.get("committed_was_new", True):
                        rollback_key = str(sess.get("committed_card_key") or "")
                    if sess.get("card") is not None:
                        discarded_card = dict(sess["card"])
                sess["card"] = None
                if self._active_view == "edu_end_sign_actor_detail_view":
                    self._active_view = ""
                    self._stop_evt.set()
            elif (
                sess is not None
                and sess.get("closed")
                and not sess.get("decomposed")
                and self._in_note_bag_view
                and (now_mono - float(sess.get("closed_ts") or 0.0)) <= POST_SIGN_DECOMPOSE_WINDOW_SEC
            ):
                # 结算确认关闭后紧接着切进笔记分解页（train_note_main_view_v2）立刻分解
                sess["decomposed"] = True
                post_sign_rollback = True
                rollback_reason = "post_edu_decomposed"
                if sess.get("committed"):
                    if sess.get("committed_card_key") and sess.get("committed_was_new", False):
                        rollback_key = str(sess.get("committed_card_key") or "")
                        if sess.get("card") is not None:
                            discarded_card = dict(sess["card"])
                elif sess.get("card") is not None:
                    discarded_card = dict(sess["card"])
                sess["card"] = None

            if self._in_note_bag_view and self._note_bag_staged_cards:
                discarded_note_bag_count = len(self._note_bag_staged_cards)
                self._note_bag_staged_cards = []

        if rollback_key:
            try:
                rp.archive_roster_cards(
                    rollback_key,
                    reason=rollback_reason,
                    pool_path=_resolve_roster_pool_path(self._explicit_pool_path, ensure_parent=True),
                )
            except Exception:
                pass

        if discarded_card is not None and (handled_in_session or post_sign_rollback):
            # 分解丢弃/撤回完全静默完成，不在游戏内弹 HUD 提示打扰玩家
            if post_sign_rollback:
                msg = f"{discarded_card.get('actor_name', '?')} {discarded_card.get('score', 0)} 结算后已分解 · 已自动撤回"
            else:
                msg = f"{discarded_card.get('actor_name', '?')} {discarded_card.get('score', 0)} 已当场分解成笔记 · 未入球员库"
            if callable(self.on_captured):
                try:
                    self.on_captured({
                        "ok": True,
                        "action": "rolled_back_post_sign_decomposed" if post_sign_rollback else "discarded_decomposed",
                        "card": discarded_card,
                        "message": msg,
                    })
                except Exception:
                    pass
        elif discarded_note_bag_count > 0 and not handled_in_session:
            pass

        return handled_in_session

    def _flush_note_bag_staged_cards(self) -> None:
        """离开 `train_note_main_view_v2` 时，提交浏览过但未分解的新卡。"""
        with self._lock:
            staged = [dict(c) for c in self._note_bag_staged_cards]
            self._note_bag_staged_cards = []
        for c in staged:
            try:
                self._commit_card_to_pool(c)
            except Exception:
                pass

    def _finalize_sign_session(self) -> Optional[dict[str, Any]]:
        """退出结算会话时，若未分解且存在暂存卡，则正式落盘入库。"""
        card_to_commit: Optional[dict[str, Any]] = None
        target_sid = 0
        now_mono = time.monotonic()
        with self._lock:
            sess = self._sign_session
            if sess is None:
                return None
            if not sess.get("closed"):
                sess["closed"] = True
                sess["closed_ts"] = now_mono
            if (
                not sess.get("decomposed")
                and not sess.get("committed")
                and sess.get("card") is not None
            ):
                sess["committed"] = True
                target_sid = int(sess.get("id") or 0)
                card_to_commit = dict(sess["card"])
            if self._active_view == "edu_end_sign_actor_detail_view":
                self._active_view = ""
                self._stop_evt.set()

        if card_to_commit is not None:
            info = self._commit_card_to_pool(card_to_commit)
            late_rollback_key = ""
            if info.get("ok") and info.get("card"):
                ckey = str(info["card"].get("card_key") or "")
                was_new = (str(info.get("action") or "") == "added")
                with self._lock:
                    if self._sign_session is not None and int(self._sign_session.get("id") or 0) == target_sid:
                        self._sign_session["committed_card_key"] = ckey
                        self._sign_session["committed_was_new"] = was_new
                        if self._sign_session.get("decomposed") and was_new and ckey:
                            late_rollback_key = ckey
            if late_rollback_key:
                try:
                    rp.archive_roster_cards(
                        late_rollback_key,
                        reason="post_edu_decomposed",
                        pool_path=_resolve_roster_pool_path(self._explicit_pool_path, ensure_parent=True),
                    )
                except Exception:
                    pass
            return info
        return None

    def handle_events(self, events: list[dict[str, Any]], mirror_state: Optional[dict[str, Any]] = None) -> None:
        if self._closed or not events:
            return
        for ev in events:
            if not isinstance(ev, dict):
                continue
            kind = str(ev.get("kind") or "")
            name = str(ev.get("name") or "")

            if kind == "note_rpc" and name == "note.cs_batch_note_trans_finalactors":
                self._handle_sign_breakdown_rpc()
                continue

            if kind == "inventory_dirty" and ev.get("domain") == "roster":
                ev_marker = str(ev.get("event") or "")
                if ev_marker == "note.cs_batch_note_trans_finalactors" or "分解" in str(ev.get("label") or ""):
                    if self._handle_sign_breakdown_rpc():
                        # 刚练完即当场分解，净变化为 0，不误标球员库脏位
                        continue
                try:
                    rp.mark_roster_dirty(
                        str(ev.get("label") or "球员库变动"),
                        pool_path=_resolve_roster_pool_path(self._explicit_pool_path, ensure_parent=True),
                    )
                except Exception:
                    pass
                continue

            if kind == "view_open":
                if name == "finalactor_base_info_view_v2":
                    if ev.get("other_player"):
                        # 日志已实锤为查看他人展示球员，前置跳过，零抓屏零打扰
                        self._stop_watch(name)
                        continue
                    self._start_watch(name, session_id=0)
                elif name == "edu_end_sign_actor_detail_view":
                    # 若前一次结算会话尚未关闭（如连续结算漏了 CloseUIView），先提交上一张未分解卡
                    self._finalize_sign_session()
                    with self._lock:
                        self._sign_session_seq += 1
                        sid = self._sign_session_seq
                        self._sign_session = {
                            "id": sid,
                            "card": None,
                            "decomposed": False,
                            "closed": False,
                            "closed_ts": 0.0,
                            "committed": False,
                            "committed_card_key": "",
                            "committed_was_new": False,
                            "in_breakdown_view": False,
                            "opened_ts": time.monotonic(),
                        }
                    self._start_watch(name, session_id=sid)
                elif name == "train_note_main_view_v2":
                    with self._lock:
                        self._in_note_bag_view = True
                elif name in ("education_end_reward_view", "education_auto_end_reward_view"):
                    # 已切到奖励页，注册卡面已被遮挡，立刻停止多余抓屏，保持会话等待是否分解
                    self._stop_watch("edu_end_sign_actor_detail_view")
                elif name == "edu_end_note_breakdown_view":
                    self._stop_watch("edu_end_sign_actor_detail_view")
                    with self._lock:
                        if self._sign_session is not None and not self._sign_session.get("closed"):
                            self._sign_session["in_breakdown_view"] = True
                elif name == "lobby_main_view":
                    # 回到大厅作为结算退出的保险丝，未分解则正式落盘
                    self._finalize_sign_session()
            elif kind == "view_close":
                if name == "finalactor_base_info_view_v2":
                    self._stop_watch(name)
                elif name == "edu_end_sign_actor_detail_view":
                    self._finalize_sign_session()
                elif name == "edu_end_note_breakdown_view":
                    with self._lock:
                        if self._sign_session is not None:
                            self._sign_session["in_breakdown_view"] = False
                elif name == "train_note_main_view_v2":
                    with self._lock:
                        self._in_note_bag_view = False
                    self._flush_note_bag_staged_cards()

    def _start_watch(self, view_name: str, *, session_id: int = 0) -> None:
        with self._lock:
            if self._closed:
                return
            self._active_view = view_name
            self._active_session_id = int(session_id or 0)
            self._last_captured_sig = None
            self._stop_evt.clear()
            if self._worker is not None and self._worker.is_alive():
                return
            self._worker = threading.Thread(
                target=self._watch_loop,
                name="RosterDetailAutoCapture",
                daemon=True,
            )
            self._worker.start()

    def _stop_watch(self, view_name: str) -> None:
        with self._lock:
            if self._active_view == view_name or not view_name:
                self._active_view = ""
                self._stop_evt.set()

    def _commit_card_to_pool(self, card: dict[str, Any]) -> dict[str, Any]:
        eff_pool_path = _resolve_roster_pool_path(self._explicit_pool_path, ensure_parent=True)
        up = rp.upsert_roster_detail(card, pool_path=eff_pool_path, auto_backfill=True)
        if not up.get("ok"):
            return up

        saved_card = up["card"]
        changed = bool(up.get("changed", up.get("action") != "unchanged"))
        if not changed:
            return {
                "ok": True,
                "action": up.get("action") or "unchanged",
                "changed": False,
                "card": saved_card,
                "message": "",
            }

        sk_cnt = len(saved_card.get("skill_ids") or [])
        pos_s = "/".join(rp.POS_CODE_TO_CN.get(p, p) for p in (saved_card.get("positions") or []))
        suit_vals = set((saved_card.get("pos_suit") or {}).values())
        suit_tag = " · 彩位!" if "rainbow" in suit_vals else (" · 金位" if "gold" in suit_vals else "")
        # 后台静默入库并通知作战室刷新缓存，不在游戏内弹 HUD 提示
        msg = f"{saved_card.get('actor_name', '?')} {saved_card.get('score', 0)}（{pos_s}）· 六维+{sk_cnt}技能已入库{suit_tag}"
        info = {
            "ok": True,
            "action": up.get("action"),
            "changed": True,
            "card": saved_card,
            "message": msg,
        }
        if callable(self.on_captured):
            try:
                self.on_captured(info)
            except Exception:
                pass
        return info

    def process_frame_once(
        self,
        frame: Any,
        *,
        view_hint: str = "",
        session_id: int = 0,
    ) -> dict[str, Any]:
        """单帧处理入口（便于单测与离线验证）。"""
        pool = rp.load_roster_pool(self.pool_path)
        cfg = pool.get("config") or rp.DEFAULT_ROSTER_CONFIG
        if not cfg.get("auto_capture_detail", True):
            return {"ok": False, "reason": "auto_capture_disabled"}

        min_score = rp.resolve_cutoff_min_score(
            str(cfg.get("detail_filter_tier") or cfg.get("cutoff_tier") or "SS"),
            int(cfg.get("detail_min_score") or cfg.get("min_score") or rp.DEFAULT_ROSTER_CONFIG["min_score"]),
        )
        parsed = scan_roster_detail_frame(
            frame,
            view_hint=view_hint,
            min_score_filter=min_score,
            require_own_card=True,
            ocr_engine=self.ocr_engine,
        )
        if not parsed.get("ok") or parsed.get("skipped_below_threshold") or parsed.get("skipped_other_player"):
            return parsed

        card = parsed["card"]
        resolved_view = str(parsed.get("view_kind") or view_hint or "")

        # 结算注册页在活动会话内采用「暂存 → 退出未分解再提交」防污染策略
        if resolved_view == "edu_end_sign_actor_detail_view":
            commit_now_card: Optional[dict[str, Any]] = None
            target_sid = 0
            staged_card: Optional[dict[str, Any]] = None
            discarded = False
            use_staging = False

            with self._lock:
                sess = self._sign_session
                if session_id > 0 or sess is not None:
                    use_staging = True
                    eff_sid = int(session_id or (sess.get("id") if sess is not None else 0))
                    if sess is None or int(sess.get("id") or 0) != eff_sid:
                        discarded = True
                    elif sess.get("decomposed"):
                        discarded = True
                    else:
                        if sess.get("card") is not None:
                            merged_c = rp.merge_roster_cards(sess["card"], card, from_list=False)
                        else:
                            merged_c = card
                        sess["card"] = merged_c
                        staged_card = dict(merged_c)
                        if sess.get("closed") and not sess.get("committed"):
                            # 玩家手速极快，OCR 算完前已退出结算且未分解 → 立即补交入库
                            sess["committed"] = True
                            target_sid = eff_sid
                            commit_now_card = dict(merged_c)

            if use_staging:
                if discarded:
                    return {
                        "ok": True,
                        "action": "discarded_decomposed",
                        "staged": False,
                        "discarded_decomposed": True,
                        "card": card,
                    }
                if commit_now_card is not None:
                    info = self._commit_card_to_pool(commit_now_card)
                    late_rollback_key = ""
                    if info.get("ok") and info.get("card"):
                        ckey = str(info["card"].get("card_key") or "")
                        was_new = (str(info.get("action") or "") == "added")
                        with self._lock:
                            if self._sign_session is not None and int(self._sign_session.get("id") or 0) == target_sid:
                                self._sign_session["committed_card_key"] = ckey
                                self._sign_session["committed_was_new"] = was_new
                                if self._sign_session.get("decomposed") and was_new and ckey:
                                    late_rollback_key = ckey
                    if late_rollback_key:
                        try:
                            rp.archive_roster_cards(
                                late_rollback_key,
                                reason="post_edu_decomposed",
                                pool_path=_resolve_roster_pool_path(self._explicit_pool_path, ensure_parent=True),
                            )
                        except Exception:
                            pass
                    return info
                return {
                    "ok": True,
                    "action": "staged",
                    "staged": True,
                    "card": staged_card or card,
                }

        # 在笔记分解页（train_note_main_view_v2）内点开某张尚未入库卡的详情时先暂存：
        # 若离开前未触发分解则自动落盘；若随即点分解则丢弃，防止现查现拆留幽灵卡
        with self._lock:
            in_note_bag = bool(self._in_note_bag_view)
        if in_note_bag and resolved_view == "finalactor_base_info_view_v2":
            existing_active = [rp.normalize_roster_card(c) for c in (pool.get("active_roster") or [])]
            if rp.find_matching_card_index(existing_active, card) < 0:
                with self._lock:
                    if self._in_note_bag_view:
                        st_idx = rp.find_matching_card_index(self._note_bag_staged_cards, card)
                        if st_idx >= 0:
                            merged_st = rp.merge_roster_cards(self._note_bag_staged_cards[st_idx], card, from_list=False)
                            self._note_bag_staged_cards[st_idx] = merged_st
                            out_st = dict(merged_st)
                        else:
                            self._note_bag_staged_cards.append(dict(card))
                            out_st = dict(card)
                        return {
                            "ok": True,
                            "action": "staged_note_bag",
                            "staged": True,
                            "card": out_st,
                        }

        return self._commit_card_to_pool(card)

    @staticmethod
    def _compute_watch_thumb_signature(frame: Any) -> Optional[tuple[int, int, bytes]]:
        """
        对详情页主体区域（避开顶部 y < 15% 悬浮 HUD 胶囊区）计算轻量缩略签名，
        防止顶部「详情补全」提示角标自身弹出/消失导致整帧变化并触发自激循环重扫，
        同时保留左侧评分/姓名/适性与右侧六维/技能栏的切卡与滚屏灵敏度。
        """
        if frame is not None and hasattr(frame, "size") and hasattr(frame, "crop"):
            try:
                w, h = int(frame.size[0]), int(frame.size[1])
                if w >= 64 and h >= 64:
                    roi = frame.crop((
                        int(w * 0.15),
                        int(h * 0.15),
                        int(w * 0.96),
                        int(h * 0.99),
                    ))
                    return vp.compute_raw_thumb_signature(roi)
            except Exception:
                pass
        return vp.compute_raw_thumb_signature(frame)

    def _watch_loop(self) -> None:
        # 首次打开页面先等待 0.50s 动画淡入稳定
        if self._stop_evt.wait(0.50):
            return

        # 最长跟拍 35s，支持玩家在详情页滚屏补全 >12 格技能
        deadline = time.time() + 35.0
        while not self._stop_evt.is_set() and not self._closed and time.time() < deadline:
            with self._lock:
                cur_view = self._active_view
                cur_sid = self._active_session_id
            if not cur_view:
                break

            # 若主动列表/笔记/器材跟拍正在占用槽位，礼貌让行
            ok_slot, token, _ = sio.acquire_live_scan_slot(self.owner, "roster_detail", label="详情自动补全")
            if ok_slot and token:
                try:
                    frame = self.capture_fn() if callable(self.capture_fn) else sc.capture_game_frame()
                    if frame is not None:
                        thumb = self._compute_watch_thumb_signature(frame)
                        if self._last_captured_sig is None or not vp.raw_thumbs_similar(thumb, self._last_captured_sig):
                            self._last_captured_sig = thumb
                            res = self.process_frame_once(frame, view_hint=cur_view, session_id=cur_sid)
                            if (
                                res.get("skipped_below_threshold")
                                or res.get("skipped_other_player")
                                or res.get("discarded_decomposed")
                            ):
                                # 不达标卡、他人详情页或已分解结算卡直接退出本次监听，零打扰
                                break
                except Exception as exc:
                    sio.log_throttled_error("roster_detail_auto_capture", exc)
                finally:
                    sio.release_live_scan_slot(token)

            if self._stop_evt.wait(0.95):
                break


def _cli_main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="LQSNCoach 注册球员详情页/结算页只读解析工具")
    parser.add_argument("--image", required=True, help="详情页或结算注册页截图路径")
    parser.add_argument("--min-score", type=int, default=0, help="最低评分门禁（0 表示不过滤）")
    parser.add_argument("--allow-other", action="store_true", help="允许离线解析他人展示/只读详情页（配合调试，--save 时仍需谨慎）")
    parser.add_argument("--save", action="store_true", help="合并写入 data/roster_pool.json")
    args = parser.parse_args(argv)

    res = scan_roster_detail_frame(
        args.image,
        min_score_filter=args.min_score,
        require_own_card=not args.allow_other,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    if args.save and res.get("ok") and not res.get("skipped_below_threshold") and not res.get("skipped_other_player"):
        eff_pool_path = _resolve_roster_pool_path(None, ensure_parent=True)
        up = rp.upsert_roster_detail(res["card"], pool_path=eff_pool_path, auto_backfill=True)
        print(f"[SAVED] action={up.get('action')} active_total={up.get('active_total')}")
    return 0


__all__ = [
    "ROSTER_DETAIL_VIEWS",
    "SIGN_STOP_CAPTURE_VIEWS",
    "NOTE_DECOMPOSE_CONTEXT_VIEWS",
    "ROSTER_WATCHED_VIEWS",
    "POST_SIGN_DECOMPOSE_WINDOW_SEC",
    "DETAIL_STAT_ROIS_1080",
    "SIGN_STAT_ROIS_1080",
    "classify_skill_circle_color",
    "match_skill_from_catalog",
    "classify_position_pill_suit",
    "is_own_roster_detail_frame",
    "detect_detail_page_kind",
    "scan_roster_detail_frame",
    "RosterDetailAutoCaptureController",
]

if __name__ == "__main__":
    raise SystemExit(_cli_main())
