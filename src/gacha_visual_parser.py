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

import local_ocr as locr
import screen_capture as sc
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
_RE_PCT_NUM = re.compile(r"(\d+)\s*%")
_RE_PURE_INT = re.compile(r"^\s*(\d{1,3})\s*$")
_RE_PRICE_HINT = re.compile(r"(?:^|[^\+\-\d])(\d{1,3})(?:\s*金)?\s*$")
_RE_TITLE_PLUS = re.compile(r"(\+{1,3})\s*$")
_RE_CLEAN_SPACE = re.compile(r"[\s·・•\-_.,，。!！?？:：\[\]()（）【】「」]+")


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
    return txt


def _compute_three_card_boxes(w: int, h: int) -> list[tuple[int, int, int, int]]:
    """
    基于 Unity Match-Height 居中对称几何计算左/中/右 3 张扭蛋卡裁切框：
    - 实机多图校验 (1700x949 / 1920x1080 / 2560x1440 / 21:9 宽屏)：
      卡片中心间距 = 0.445 * h，卡体半宽 = 0.185 * h，取 0.205 * h 完整兜住右上角「增强款↗ / 超增强款」浮标；
    - 垂直区间 [0.22*h, 0.78*h] 同时兼容无标题栏游戏客户区与带 ~32px 窗口标题栏的离线截图。
    """
    cx = w * 0.50
    step_x = h * 0.445
    half_w = h * 0.205
    y1 = max(0, int(round(h * 0.220)))
    y2 = min(h, int(round(h * 0.780)))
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


def _classify_card_tier_color(crop) -> str:
    """
    检测单张扭蛋卡顶部/标题条色阶：'rainbow' / 'gold' / 'purple' / 'blue' / 'unknown'。
    采样标题条附近非白饱和像素（兼顾彩虹渐变条横跨多色相的特征）。
    """
    cw, ch = crop.size
    if cw < 40 or ch < 40:
        return "unknown"
    # 标题横条位于整卡裁切框的 y_rel ∈ [0.30, 0.39] 左右
    sub = crop.crop((int(cw * 0.16), int(ch * 0.29), int(cw * 0.84), int(ch * 0.40)))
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
    if tot < 12:
        return "unknown"
    # 彩蛋标题条横跨青蓝+紫+洋红（部分无粉彩蛋如 #117 实测 blue=52%、purple=16.6%、pink=0，普通蓝蛋 purple=0）
    if (blue_cnt >= tot * 0.18 and (purple_cnt + pink_cnt) >= tot * 0.12) or (
        pink_cnt >= tot * 0.12 and blue_cnt >= tot * 0.12
    ):
        return "rainbow"
    if gold_cnt >= tot * 0.48:
        return "gold"
    if purple_cnt >= tot * 0.42:
        return "purple"
    if blue_cnt >= tot * 0.45:
        return "blue"
    return "unknown"


def _extract_upgrade_tier_and_clean_lines(raw_lines: list[str]) -> tuple[int, list[str], str]:
    """
    从单卡 OCR 行列表中提取：
    - upgrade_tier: 0=普通, 1=增强款, 2=超增强款
    - clean_lines: 剥离「增强款/超增强款」浮标与「[增强]/[超增强] 额外获得...」强化行后的有效行
      （避免额外数值如 `+10`/`+27` 污染正文主效果数值匹配！）
    - enh_line: 剥离出的强化说明文本（供诊断）
    """
    lines = [_normalize_card_text_line(x) for x in raw_lines if _normalize_card_text_line(x)]
    upgrade_tier = 0
    clean_lines: list[str] = []
    enh_parts: list[str] = []

    skip_next_if_extra = False
    for ln in lines:
        compact = _RE_CLEAN_SPACE.sub("", ln)
        if not compact:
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
            "额外获得" in compact
            or any(k in compact for k in ("不需消耗", "无需消耗", "不再消耗", "不消耗所有精力", "不消耗全部精力"))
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


def _extract_price_from_lines(clean_lines: list[str]) -> tuple[Optional[int], list[str]]:
    """
    从已清洗行列表尾部提取价格（0..250 或「免费」->0），并返回剩余的标题+正文行。
    严格拒绝正文中的 `+72` / `+30` 等属性增量数字。
    """
    if not clean_lines:
        return None, []
    rem = list(clean_lines)
    # 仅检查末尾 1~2 行（卡片价格永远位于底部按钮）
    for idx in range(len(rem) - 1, max(-1, len(rem) - 3), -1):
        ln = rem[idx].strip()
        if not ln:
            continue
        if "免费" in ln:
            rem.pop(idx)
            return 0, rem
        # 排除明显带 + / - / % 的属性/效果行
        if "+" in ln or "-" in ln or "%" in ln:
            continue
        m_int = _RE_PURE_INT.match(ln)
        if m_int:
            val = int(m_int.group(1))
            if 0 <= val <= 250:
                rem.pop(idx)
                return val, rem
        # 兼容金币图标偶发被识成前缀单字符（如 "¥100" / "￥80" / "V 60" / "O 120"）
        if len(ln) <= 7:
            m_tail = _RE_PRICE_HINT.search(ln)
            if m_tail:
                prefix = ln[: m_tail.start()].strip()
                if not any("\u4e00" <= ch <= "\u9fff" for ch in prefix):
                    val = int(m_tail.group(1))
                    if 0 <= val <= 250:
                        rem.pop(idx)
                        return val, rem
    return None, rem


def _extract_stat_dim(text: str) -> Optional[tuple[int, int]]:
    for name, pair in _STAT_NAME_MAP.items():
        if name in text:
            return pair
    return None


def _count_title_pluses(title: str) -> int:
    m = _RE_TITLE_PLUS.search(title.strip())
    return len(m.group(1)) if m else 0


def _compose_upgraded_cfg_id(base_id: int, upgrade_tier: int) -> int:
    """按游戏实机规律与 ev_engine.normalize_gashapon_cfg_id() 还原增强/超增强 cfg_id。"""
    if upgrade_tier <= 0:
        return int(base_id)
    if base_id >= 1000:
        # 实机日志实锤（12_10）：4/5 位基础 ID（如 1119..1127 / 10143 / 10151）增强款为末尾补 0（1123 -> 11230），
        # 超增强款统一末尾补 00（1127 -> 112700），与 ev_engine.normalize_gashapon_cfg_id() 100% 双向可逆！
        if upgrade_tier >= 2:
            return int(base_id) * 100
        return int(base_id) * 10
    if upgrade_tier >= 2:
        return 11000 + int(base_id)
    return 1000 + int(base_id)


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
    "必定成功",
    "全属性增加",
    "升级包",
    "专注",
    "暴涨",
    "猛增",
    "增加",
)


def _split_title_and_body(content_lines: list[str]) -> tuple[str, str]:
    """
    从清洗后的文本行中稳健分离标题行与正文：
    - 抵御卡片顶部残影/角标/纯数字噪点把真实标题顶到第 2 行的问题（如低清压测实锤 `['话8:10', '弹跳专注', ...]`）。
    """
    if not content_lines:
        return "", ""
    if len(content_lines) == 1:
        return content_lines[0], ""
    ln0 = content_lines[0].strip()
    ln1 = content_lines[1].strip()
    c0 = _RE_CLEAN_SPACE.sub("", ln0)
    c1 = _RE_CLEAN_SPACE.sub("", ln1)
    ln0_has_zh = any("\u4e00" <= ch <= "\u9fff" for ch in c0)
    ln0_looks_garbage = (
        (not ln0_has_zh)
        or (":" in ln0 or "：" in ln0)
        or (len(c0) <= 2 and not any(k in c0 for k in ("专注", "暴涨", "猛增")))
    )
    ln1_is_strong_title = len(c1) <= 10 and any(tok in c1 for tok in _STRONG_TITLE_TOKENS)
    ln0_is_strong_title = len(c0) <= 10 and any(tok in c0 for tok in _STRONG_TITLE_TOKENS)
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
    price, content_lines = _extract_price_from_lines(clean_lines)
    if price_override is not None:
        price = int(price_override)

    title, body = _split_title_and_body(content_lines)
    full_txt = f"{title} {body}".strip()
    compact_title = _RE_CLEAN_SPACE.sub("", title)
    compact_full = _RE_CLEAN_SPACE.sub("", full_txt)
    plus_cnt = _count_title_pluses(title)
    nums_plus = [int(x) for x in _RE_PLUS_NUM.findall(body)]
    pcts = [int(x) for x in _RE_PCT_NUM.findall(body)]

    base_id = 0
    reason = ""
    visual_override: Optional[dict[str, Any]] = None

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
    ) and ("恢复" not in compact_title):
        dim = _extract_stat_dim(title) or _extract_stat_dim(body)
        if dim is not None:
            d_off, st_id = dim
            stat_cn = _STAT_CN_BY_OFFSET[d_off]
            enh_and_body_compact = _RE_CLEAN_SPACE.sub("", f"{enh_line} {body}")
            enh_no_drain = (upgrade_tier >= 1) and any(
                k in enh_and_body_compact
                for k in ("不需消耗", "无需消耗", "不再消耗", "不消耗所有精力", "不消耗全部精力", "免消耗")
            )
            if ("精力转换" in compact_title) or ("训练等级" in compact_full) or ("等级+" in compact_full):
                base_id = 1119 + d_off
                m_lv = re.search(r"等级\s*\+\s*([123])", body)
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
                    reason = f"drain_ps_convert_lv{lv_up}"
                    visual_override = {
                        "drain_all_ps": True,
                        "stat": 0,
                        "gain": 0,
                        "foc_idx": d_off + 1,
                        "foc_up": lv_up,
                        "short": f"⚠️耗光体·{d_off + 1}号{stat_cn}Lv+{lv_up}",
                    }
            else:
                # X专注：108 投射 / 109 弹跳 / 110 防守 / 111 体能 / 112 运控（增强款 1108..1112）；意识专注保底 1124+override
                base_id = (108 + d_off) if d_off < 5 else 1124
                gain_v = next((n for n in nums_plus if n >= 20), 48)
                if enh_no_drain:
                    reason = f"no_drain_enh_focus_stat{gain_v}"
                    visual_override = {
                        "drain_all_ps": False,
                        "no_drain_ps": True,
                        "stat": st_id,
                        "gain": gain_v,
                        "foc_idx": 0,
                        "foc_up": 0,
                        "short": f"🔵免耗体·{stat_cn}+{gain_v}",
                    }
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

    # ── 3. 六维训练升级包系列 (#40..57，不耗体常规升级包) ──
    elif ("升级包" in compact_title) or ("训练等级" in compact_full and ("+1" in body or "+2" in body or "+3" in body)):
        dim = _extract_stat_dim(title) or _extract_stat_dim(body)
        if dim is not None:
            d_off, _ = dim
            # 优先用正文「训练等级+N」或属性直加 +20/+30/+40 交叉锁定档位（不怕标题漏读 +）
            lv_up = 0
            m_lv = re.search(r"训练等级\s*\+\s*([123])", body)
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
            if st_id == 106:
                base_id = 10143 if is_one_week else 104
                reason = "lock_train_106"
            elif st_id == 103:
                base_id = 10144 if is_one_week else 105
                reason = "lock_train_103"

    # ── 5. 破限满体蛋 (#107) 与持续回体系列 (#22/#23/#24) ──
    elif ("精力上限" in compact_full or "体力上限" in compact_full) and any(k in compact_full for k in ("回满", "恢复满", "补满", "上限+10")):
        base_id = 107
        reason = "ps_cap_full_107"
    elif ("精力恢复" in compact_title) or (
        any(k in compact_full for k in ("恢复精力", "精力恢复", "精力+", "体力恢复", "立刻恢复"))
        and any(k in compact_full for k in ("每天", "每日", "持续", "4天", "5天", "回合"))
    ):
        if (90 in nums_plus) or ("90" in body) or (30 in nums_plus) or plus_cnt >= 2 or tier_color == "gold":
            base_id = 24
        elif (60 in nums_plus) or ("60" in body) or (20 in nums_plus) or plus_cnt == 1 or tier_color == "purple":
            base_id = 23
        else:
            base_id = 22
        reason = "ps_regen_egg"
        if upgrade_tier >= 1 and enh_line:
            # 实机铁证（1024 增强款·精力恢复++）：[增强] 额外获取20~50精力上限；
            # Issue #27 实测补充：蓝蛋增强可能为「额外恢复全部精力/回满精力」
            enh_plus_body = f"{enh_line} {body}"
            m_cap = re.search(
                r"(?:额外(?:获取|获得|提升|增加)?\s*\+?\s*(\d{1,2})\s*(?:点)?(?:精力|体力)上|(?:精力|体力)上限\s*(?:\+|提升|增加)\s*(\d{1,2}))",
                enh_plus_body,
            )
            enh_ovr: dict[str, Any] = {}
            if m_cap:
                cap_v = int(m_cap.group(1) or m_cap.group(2))
                if 5 <= cap_v <= 55:
                    enh_ovr["extra_ps_cap"] = cap_v
            enh_compact = _RE_CLEAN_SPACE.sub("", enh_line)
            if any(k in enh_compact for k in ("回满", "恢复满", "全部精力", "所有精力", "补满")):
                enh_ovr["full_ps_heal"] = True
            if enh_ovr:
                visual_override = enh_ovr

    # ── 6. 必定成功扭蛋（挂载 state_id=205，闭集兜底防同帧连抽 OCR 连坐失败）──
    elif ("必定成功" in compact_full) and ("属性" not in compact_title):
        base_id = 205
        m_days = re.search(r"([1-5])\s*(?:天|回合)", body)
        ss_days = int(m_days.group(1)) if m_days else (4 if plus_cnt >= 2 else (3 if plus_cnt == 1 else 2))
        reason = "sure_success_205"
        visual_override = {
            "sure_success_days": ss_days,
            "short": f"🔰必定成功({ss_days}天)",
        }

    # ── 7. 预支 300 金（打工-60）(#10151) 与 额外零用钱/周六补助 (#58/#59/#60) ──
    elif ("300" in compact_full) and any(k in compact_full for k in ("打工", "超前", "预支", "透支", "零用钱", "零花钱")):
        base_id = 10151
        reason = "advance_300_gold_10151"
        if upgrade_tier >= 1 and enh_line:
            m_eg = re.search(r"(?:额外|再)(?:获得|获取|增加)\s*\+?\s*(\d{2,3})\s*(?:零用钱|零花钱|金)?", enh_line)
            if m_eg:
                eg_v = int(m_eg.group(1))
                if 20 <= eg_v <= 600:
                    visual_override = {"extra_gold": eg_v}
    elif ("额外零用钱" in compact_title) or any(
        k in compact_full for k in ("每周六", "每个周六", "周六补助", "零用钱补助", "周六获得", "周六开始", "额外零用钱")
    ):
        if (110 in nums_plus) or ("110" in body) or ("120" in body) or plus_cnt >= 2 or tier_color == "gold":
            base_id = 60
        elif (80 in nums_plus) or ("80" in body) or plus_cnt == 1 or tier_color == "purple":
            base_id = 59
        else:
            base_id = 58
        reason = "sat_gold_subsidy"
        if upgrade_tier >= 1 and enh_line:
            m_sg = re.search(r"(?:额外|再)(?:获得|获取|增加)\s*\+?\s*(\d{2,3})\s*(?:零用钱|零花钱|金)?", enh_line)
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
        if (3 in nums_plus) or ("3点" in body) or plus_cnt >= 2 or tier_color == "gold":
            base_id = 33
        elif (2 in nums_plus) or ("2点" in body) or plus_cnt == 1 or tier_color == "purple":
            base_id = 32
        else:
            base_id = 31
        reason = "train_enhance_perm"

    # ── 11. 延迟满足 / 蓄势待发 (#97/#98) ──
    elif (
        ("延迟满足" in compact_title)
        or ("延迟满足" in compact_full)
        or ("蓄势待发" in compact_title)
        or (("5天" in compact_full or "五天" in compact_full) and ("全属性" in compact_full or "所有属性" in compact_full or "全队" in compact_full))
    ):
        if (20 in nums_plus) or ("20" in body) or plus_cnt >= 1 or tier_color == "gold":
            base_id = 98
        else:
            base_id = 97
        reason = "delayed_all_stat_97_98"

    # ── 12. 小游戏强化 (#95/#96) ──
    elif "小游戏" in compact_full:
        if (30 in nums_plus) or ("30" in body) or plus_cnt >= 1 or tier_color == "gold":
            base_id = 96
        else:
            base_id = 95
        reason = "minigame_boost_95_96"

    # ── 13. 推荐属性 / 两项推荐属性系列 (#1125蓝+15 / #1126紫+24 / #1127金+36，官方图鉴实锤) ──
    elif ("推荐属性" in compact_full) or ("两项" in compact_full and "属性" in compact_full):
        per_v = next((n for n in nums_plus if 8 <= n <= 90), 0)
        if (per_v >= 30) or plus_cnt >= 2 or tier_color == "gold":
            base_id = 1127
        elif (per_v >= 20) or plus_cnt == 1 or tier_color == "purple":
            base_id = 1126
        else:
            base_id = 1125
        reason = "recommended_two_stats"
        if per_v > 0:
            tot_g = per_v * 2
            tier_ico = "✨" if base_id == 1127 else ("🟣" if base_id == 1126 else "🔵")
            visual_override = {
                "stat": 0,
                "gain": tot_g,
                "short": f"{tier_ico}双维各+{per_v}",
            }

    # ── 14. 随机单属性 +80 (#106) ──
    elif ("随机" in compact_full) and ((80 in nums_plus) or ("80" in body) or tier_color == "gold"):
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
        reason = "all_stat_1_2_3"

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

    if base_id <= 0:
        return {
            "matched": False,
            "base_cfg_id": 0,
            "cfg_id": 0,
            "upgrade_tier": upgrade_tier,
            "price": price,
            "title": title,
            "body": body,
            "enh_line": enh_line,
            "tier_color": tier_color,
            "reason": "unmatched_card_text",
        }

    cfg_id = _compose_upgraded_cfg_id(base_id, upgrade_tier)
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
        "title": title,
        "body": body,
        "enh_line": enh_line,
        "tier_color": tier_color,
        "reason": reason,
    }
    if visual_override is not None:
        out["visual_override"] = visual_override
    return out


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
    if not all_ok or len(g_list) != 3:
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
        "reason": "ok",
        "mode": parse_mode,
        "ocr_slots": sorted(ocr_slots_set),
        "gashapon_list": g_list,
        "cards": cards_diag,
        "elapsed_ms": elapsed_ms,
    }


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
        if int(g.get("cfg_id", 0) or 0) in (82, 1082, 11082):
            state["note_egg_seen"] = True
    return True


class GachaChainAutoCaptureController:
    """
    零常驻开销的连抽 3 卡事件触发按需抓屏控制器：
    - 无常驻轮询线程；仅当 `trigger_for_event(event_seq)` 被状态机连抽事件触发时启动一次短命工作线程；
    - 支持通过 `get_parse_context(event_seq)` 传入 `(base_pool, dirty_slots)`，启用单槽位极速增量 OCR (~200ms)；
    - 延迟 `initial_delay_sec` 待翻卡稳定后单次抓帧解析；若首帧尚在翻卡动画 (`not_gacha_card_scene`) 允许重试；
    - 任一失败静默降级顶栏色阶指南，绝不抛异常也不阻塞 UI/日志主线程。
    """

    def __init__(
        self,
        *,
        on_resolved: Optional[Callable[[int, list[dict], dict[str, Any]], None]] = None,
        is_event_still_pending: Optional[Callable[[int], bool]] = None,
        get_parse_context: Optional[Callable[[int], tuple[Optional[list[dict]], Optional[set[int]]]]] = None,
        capture_fn: Optional[Callable[[], Any]] = None,
        ocr_engine: Optional[locr.LocalOcrEngine] = None,
        initial_delay_sec: float = 0.75,
        retry_delay_sec: float = 0.45,
        max_attempts: int = 3,
    ) -> None:
        self.on_resolved = on_resolved
        self.is_event_still_pending = is_event_still_pending
        self.get_parse_context = get_parse_context
        self.capture_fn = capture_fn
        self.ocr_engine = ocr_engine
        self.initial_delay_sec = max(0.0, float(initial_delay_sec))
        self.retry_delay_sec = max(0.0, float(retry_delay_sec))
        self.max_attempts = max(1, int(max_attempts))
        self._lock = threading.Lock()
        self._gen = 0
        self._last_triggered_seq = 0
        self._closed = False

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._gen += 1
            self._last_triggered_seq = 0

    def cancel_pending(self) -> None:
        """退出扭蛋界面或日志已自行吐出新明牌时取消待执行的按需抓帧，并清零去重号防跨局冲突。"""
        with self._lock:
            self._gen += 1
            self._last_triggered_seq = 0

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
            self._gen += 1
            gen_i = self._gen
        th = threading.Thread(
            target=self._run_once,
            args=(seq_i, gen_i, eff_delay),
            name=f"GachaChainOCR-{seq_i}",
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

    def _capture_frame(self) -> Any:
        if callable(self.capture_fn):
            return self.capture_fn()
        res = sc.capture_game_frame()
        if isinstance(res, dict):
            return res.get("image") if res.get("ok") else None
        return res

    def _run_once(self, seq_i: int, gen_i: int, delay_sec: float) -> None:
        if delay_sec > 0:
            time.sleep(delay_sec)
        for attempt in range(self.max_attempts):
            if not self._is_still_active(seq_i, gen_i):
                return
            try:
                frame = self._capture_frame()
            except Exception:
                return
            if frame is None:
                if attempt + 1 < self.max_attempts and self.retry_delay_sec > 0:
                    time.sleep(self.retry_delay_sec)
                    continue
                return
            base_pool_ctx = None
            dirty_slots_ctx = None
            if callable(self.get_parse_context):
                try:
                    ctx_pair = self.get_parse_context(seq_i)
                    if isinstance(ctx_pair, tuple) and len(ctx_pair) == 2:
                        base_pool_ctx, dirty_slots_ctx = ctx_pair
                except Exception:
                    base_pool_ctx, dirty_slots_ctx = None, None
            parsed = parse_gacha_chain_frame(
                frame,
                ocr_engine=self.ocr_engine,
                base_pool=base_pool_ctx,
                target_slots=dirty_slots_ctx,
            )
            if parsed.get("ok"):
                if not self._is_still_active(seq_i, gen_i):
                    return
                if callable(self.on_resolved):
                    try:
                        self.on_resolved(seq_i, parsed["gashapon_list"], parsed)
                    except Exception:
                        pass
                return
            # 仅当首帧处于翻卡过渡动画/短暂遮挡时重试 1 次；OCR 缺失或识别不匹配直接静默降级
            if parsed.get("reason") == "not_gacha_card_scene" and attempt + 1 < self.max_attempts:
                if self.retry_delay_sec > 0:
                    time.sleep(self.retry_delay_sec)
                continue
            return
