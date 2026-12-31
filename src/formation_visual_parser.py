#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
formation_visual_parser.py — 开局编队「选择队友」页主练角色按需 OCR 校正模块（100% 纯只读零常驻开销）

背景（Issue #65）：
- 在「选择主力 (`ui_education_formation_main_player_panel_v2`)」中，游戏仅在首次点选某角色时发
  `education.cs_edu_initactor_record {initactor_cfg_id = X}`；若玩家切回本会话已点过的缓存角色，
  客户端直接命中本地缓存不再重发 RPC，导致 `pre_edu_char_id` 停留在上一个点过的角色。
- 进入「选择队友 (`ui_education_formation_teammate_panel_v2`)」后，画面前景中央固定展示主练角色
  蓝色「★ 指导」角标与紧邻名牌「SSR/SR/R <角色简称> / <位置>」，且左上角标题为「选择队友」。

定位与安全红线：
- 严格纯只读视觉解析：零进程注入、零内存读取、零 Hook DLL、零模拟点击；
- 零常驻后台轮询：仅当 `ui_education_formation_teammate_panel_v2` 打开且为当前顶层编队页时，
  按 `pre_edu_teammate_seq` 单次触发最多 3 帧短窗校验，离开该页立刻取消；
- 四重零误报闸门：顶层视图栈校验 + 左上「选择队友」标题校验 + 前景「指导」锚点校验 +
  封闭 47 名 playable 角色名牌词典校验（单字名「林」必须精确带稀有度前缀，绝不盲猜）；
- 优雅降级：无图/无 Pillow/无 OCR/淡入未完/画面遮挡均静默返回 `ok=False`，绝不污染 `pre_edu_char_id`。
"""

from __future__ import annotations

import json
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
import screen_capture

_TEAMMATE_PANEL_VIEWS = frozenset((
    "ui_education_formation_teammate_panel_v2",
    "ui_education_formation_teammate_panel",
))

# 一旦这些后续编队页或全屏弹窗覆盖在 teammate_panel 之上，严禁抓屏或回写
_TEAMMATE_COVERING_VIEWS = frozenset((
    "formation_train_note_select_view",
    "formation_support_select_view_v2",
    "formation_support_select_view",
    "education_formation_confirm_view_v2",
    "education_formation_confirm_view",
    "edu_formation_train_start_blizzard_view",
    "formation_after_confirm_blizzard_view",
    "message_box_view",
    "edu_auto_main_view_v2",
    "edu_auto_main_view",
    "initactor_main_view_v4",
    "initactor_preview_view_v4",
    "train_note_main_view_v2",
    "train_note_detail_view",
    "finalactor_base_info_view_v2",
    "formation_tactical_board_view_v3",
    "equipment_main_view",
    "bag_view_v2",
    "story_view",
))

_POSITION_WORDS = ("控卫", "分卫", "小前", "大前", "中锋")
_RE_POSITION_STRIP = re.compile(r"(?:控卫|分卫|小前|大前|中锋|不擅长[!！]?)")
_RE_GUIDE_WORD = re.compile(r"[★☆⭐•·\s]*指[导寻]")
_RE_RARITY_PREFIX = re.compile(
    r"^(SSR|S5R|5SR|55R|SS[RK]|SR|5R|R)(?=[\u4e00-\u9fffA-Za-z])",
    re.IGNORECASE,
)
_RE_RARITY_INLINE = re.compile(
    r"(SSR|S5R|5SR|55R|SS[RK]|SR|5R|R)\s*([\u4e00-\u9fff]{1,6})",
    re.IGNORECASE,
)
_RE_NOISE_CHARS = re.compile(r"[^\u4e00-\u9fffA-Za-z0-9]+")

# 归一化坐标：
# - 顶部标题「选择队友」左锚定在窗口左侧（适配 16:9 与 21:9 宽屏自适应）；
# - 前景中央「★ 指导」与主练名牌「SSR野上 / 大前」锚定在居中 16:9 内容盒 (cx, cy, cw, ch) 内，
#   完全避开左上/左侧/右后 4 名队友名牌与底部六维栏。
_MAIN_COMBINED_ROI = (0.230, 0.565, 0.565, 0.735)
_GUIDE_ANCHOR_ROI = (0.230, 0.575, 0.375, 0.720)
_NAMEPLATE_TIGHT_ROI = (0.395, 0.575, 0.565, 0.725)

_CHAR_CATALOG_LOCK = threading.Lock()
_CHAR_CATALOG_CACHE: Optional[dict[str, Any]] = None


def _short_view_name(vname: Any) -> str:
    s = str(vname or "").strip()
    return s.rsplit(".", 1)[-1] if s else ""


def _normalize_rarity_tag(raw: str) -> str:
    up = str(raw or "").strip().upper()
    if not up:
        return ""
    if up.startswith("SSR") or up in ("S5R", "5SR", "55R", "SSK"):
        return "SSR"
    if up.startswith("SR") or up == "5R":
        return "SR"
    if up.startswith("R"):
        return "R"
    return ""


def _rarity_compatible(parsed_rarity: str, char_rarity: str) -> bool:
    """校验 OCR 稀有度前缀与角色真实稀有度是否兼容（允许 SSR<->SR 轻度误读，拦截 R 与 SSR 冲突）。"""
    pr = _normalize_rarity_tag(parsed_rarity)
    cr = _normalize_rarity_tag(char_rarity)
    if not pr or not cr:
        return True
    if pr == cr:
        return True
    # OCR 偶发将 SSR 少读一个 S 变成 SR，或 SR 多读成 SSR；但 SSR 与 R 差异极大
    return {pr, cr} == {"SSR", "SR"}


def _default_characters_json_path() -> str:
    root_dir = os.path.dirname(SCRIPT_DIR)
    return os.path.join(root_dir, "data", "hoopgirls", "characters.json")


def load_playable_char_catalog(characters_path: Optional[str] = None) -> dict[str, Any]:
    """加载 playable 球员名牌词典（short_name -> {id, short_name, rarity}），进程内缓存。"""
    global _CHAR_CATALOG_CACHE
    use_cache = characters_path is None
    if use_cache:
        with _CHAR_CATALOG_LOCK:
            if _CHAR_CATALOG_CACHE is not None:
                return _CHAR_CATALOG_CACHE

    path = characters_path or _default_characters_json_path()
    exact_by_norm: dict[str, dict[str, Any]] = {}
    fuzzy_names: list[str] = []
    by_id: dict[int, dict[str, Any]] = {}

    if os.path.isfile(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                raw_list = json.load(f)
            if isinstance(raw_list, list):
                for item in raw_list:
                    if not isinstance(item, dict):
                        continue
                    if item.get("kind") != "player":
                        continue
                    try:
                        cid = int(item.get("id") or 0)
                    except (TypeError, ValueError):
                        continue
                    if cid <= 0 or cid >= 1900:
                        continue
                    sn = str(item.get("short_name") or "").strip()
                    if not sn:
                        continue
                    rarity = _normalize_rarity_tag(str(item.get("quality_name") or ""))
                    rec = {"id": cid, "short_name": sn, "rarity": rarity}
                    by_id[cid] = rec
                    norm_sn = locr.normalize_for_match(sn)
                    if norm_sn:
                        exact_by_norm[norm_sn] = rec
                    if len(sn) >= 2:
                        fuzzy_names.append(sn)
        except Exception:
            pass

    cat = {
        "exact_by_norm": exact_by_norm,
        "fuzzy_names": fuzzy_names,
        "by_id": by_id,
    }
    if use_cache and by_id:
        with _CHAR_CATALOG_LOCK:
            _CHAR_CATALOG_CACHE = cat
    return cat


def is_teammate_panel_top_active(state: Any) -> bool:
    """判断状态机当前是否正停留在「选择队友」顶层页（未被选笔记/选器材/弹窗覆盖且未进入育成）。"""
    if not isinstance(state, dict):
        return False
    if state.get("ycjm_scene"):
        return False
    views = state.get("active_ui_views")
    if not views:
        return False
    short_views = {_short_view_name(v) for v in views if v}
    if short_views.isdisjoint(_TEAMMATE_PANEL_VIEWS):
        return False
    if not short_views.isdisjoint(_TEAMMATE_COVERING_VIEWS):
        return False
    return True


def is_teammate_header_text(header_text: str) -> bool:
    """校验左上角标题是否为「选择队友」（拒绝「选择笔记」「选择器材」「选择主力」及杂讯）。"""
    cleaned = _RE_NOISE_CHARS.sub("", str(header_text or ""))
    if not cleaned:
        return False
    if any(bad in cleaned for bad in ("笔记", "器材", "主力", "确认", "星期")):
        return False
    if "选择队友" in cleaned or "队友" in cleaned:
        return True
    return False


def _has_guide_anchor(lines: list[str]) -> bool:
    joined = "".join(_RE_NOISE_CHARS.sub("", str(ln or "")) for ln in lines)
    return ("指导" in joined) or ("指寻" in joined)


def _match_candidate_name(
    raw_body: str,
    *,
    has_rarity_prefix: bool,
    parsed_rarity: str,
    catalog: dict[str, Any],
) -> Optional[tuple[dict[str, Any], str, float]]:
    """将清洗后的角色名候选与封闭 47 人词典匹配，返回 `(rec, method, score)` 或 None。"""
    body = re.sub(r"[^\u4e00-\u9fff]+", "", str(raw_body or "")).strip()
    if not body:
        return None
    exact_by_norm = catalog.get("exact_by_norm") or {}
    fuzzy_names = catalog.get("fuzzy_names") or []

    norm_body = locr.normalize_for_match(body)
    rec = exact_by_norm.get(norm_body)
    if rec is not None:
        if len(body) == 1:
            # 单字名（如 1043 林）必须带稀有度前缀且稀有度兼容，彻底免疫单字噪点
            if not has_rarity_prefix or not _rarity_compatible(parsed_rarity, rec.get("rarity", "")):
                return None
        elif has_rarity_prefix and not _rarity_compatible(parsed_rarity, rec.get("rarity", "")):
            return None
        return rec, "exact", 1.0

    # 绝不对 1 字候选做模糊猜词
    if len(body) < 2 or not fuzzy_names:
        return None

    min_sim = 0.50 if has_rarity_prefix else 0.65
    min_gap = 0.20 if has_rarity_prefix else 0.15
    m = locr.match_known_nickname(
        body,
        fuzzy_names,
        min_similarity=min_sim,
        min_gap=min_gap,
        allow_short_fuzzy=True,
    )
    if not m.get("matched"):
        return None
    matched_norm = locr.normalize_for_match(str(m.get("name") or ""))
    rec_f = exact_by_norm.get(matched_norm)
    if rec_f is None:
        return None
    if has_rarity_prefix and not _rarity_compatible(parsed_rarity, rec_f.get("rarity", "")):
        return None
    return rec_f, "fuzzy", float(m.get("similarity") or 0.0)


def parse_teammate_main_char_lines(
    lines: list[str],
    *,
    catalog: Optional[dict[str, Any]] = None,
    header_text: Optional[str] = None,
    require_guide_anchor: bool = True,
) -> dict[str, Any]:
    """
    从「选择队友」前景中央 OCR 行列表中解析主练角色 ID。

    参数：
    - `lines`: 主练前景 ROI 识别出的文本行（例如 `['指导', 'SSR野上', '大前']`）
    - `header_text`: 若传入（非 None），强制校验左上标题为「选择队友」
    - `require_guide_anchor`: 是否强制要求识别到「指导」锚点（默认 True；拆帧二次重试时若左锚点已单独确认可传 False）
    """
    norm_lines = [str(ln or "").strip() for ln in (lines or ()) if str(ln or "").strip()]
    if header_text is not None and not is_teammate_header_text(header_text):
        return {
            "ok": False,
            "reason": "header_mismatch",
            "header_text": str(header_text or ""),
            "main_lines": norm_lines,
        }
    if not norm_lines:
        return {
            "ok": False,
            "reason": "empty_ocr",
            "header_text": str(header_text or ""),
            "main_lines": norm_lines,
        }
    if require_guide_anchor and not _has_guide_anchor(norm_lines):
        return {
            "ok": False,
            "reason": "missing_guide_anchor",
            "header_text": str(header_text or ""),
            "main_lines": norm_lines,
        }

    cat = catalog if isinstance(catalog, dict) else load_playable_char_catalog()
    candidates: list[tuple[str, bool, str]] = []

    for ln in norm_lines:
        s = _RE_GUIDE_WORD.sub("", ln).strip()
        if not s:
            continue
        # 优先提取行内显式带稀有度前缀的片段（兼容 '指导 SSR野上 大前' 粘连成一行）
        for m_in in _RE_RARITY_INLINE.finditer(s):
            p_rar = _normalize_rarity_tag(m_in.group(1))
            body = _RE_POSITION_STRIP.sub("", m_in.group(2)).strip()
            if body:
                candidates.append((body, True, p_rar))

        # 整行清洗：去位置词、去杂符，拆可选稀有度前缀
        s_clean = _RE_POSITION_STRIP.sub("", s)
        s_compact = _RE_NOISE_CHARS.sub("", s_clean).strip()
        if not s_compact:
            continue
        m_pre = _RE_RARITY_PREFIX.match(s_compact)
        if m_pre:
            p_rar = _normalize_rarity_tag(m_pre.group(1))
            body = s_compact[m_pre.end():].strip()
            if body:
                candidates.append((body, True, p_rar))
        else:
            candidates.append((s_compact, False, ""))

    # 优先尝试带稀有度前缀的精确/模糊匹配，再尝试无前缀候选
    candidates.sort(key=lambda it: (0 if it[1] else 1, -len(it[0])))
    best_hit: Optional[tuple[dict[str, Any], str, float]] = None
    for body, has_rar, p_rar in candidates:
        hit = _match_candidate_name(
            body,
            has_rarity_prefix=has_rar,
            parsed_rarity=p_rar,
            catalog=cat,
        )
        if hit is None:
            continue
        # 精确匹配且带稀有度前缀直接锁定
        if hit[1] == "exact" and has_rar:
            best_hit = hit
            break
        if best_hit is None or (hit[1] == "exact" and best_hit[1] != "exact") or hit[2] > best_hit[2]:
            best_hit = hit

    if best_hit is None:
        return {
            "ok": False,
            "reason": "char_unmatched",
            "header_text": str(header_text or ""),
            "main_lines": norm_lines,
        }

    rec, method, score = best_hit
    return {
        "ok": True,
        "char_id": int(rec["id"]),
        "char_name": str(rec["short_name"]),
        "char_rarity": str(rec.get("rarity") or ""),
        "match_method": method,
        "match_score": round(float(score), 4),
        "header_text": str(header_text or ""),
        "main_lines": norm_lines,
    }


def _ocr_crop_lines(eng: Any, crop: Any) -> tuple[bool, list[str], str, str]:
    res = eng.recognize_text(crop)
    if not isinstance(res, dict):
        return False, [], "", "invalid_ocr_result"
    ok = bool(res.get("ok"))
    lines = [str(x).strip() for x in (res.get("lines") or ()) if str(x).strip()]
    txt = str(res.get("text") or "").strip()
    if not lines and txt:
        lines = [ln.strip() for ln in txt.splitlines() if ln.strip()]
    err = str(res.get("error") or "")
    return ok, lines, txt, err


def parse_teammate_main_char_frame(
    frame_img: Any,
    *,
    ocr_engine: Optional[Any] = None,
    catalog: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """
    从一帧原始游戏画面解析「选择队友」前景主练角色。
    - 仅执行 2 次小 ROI 裁剪 OCR（必要时对倾斜名牌做 1 次 -8° 纠偏重试）；
    - 任一环节失败静默返回 `ok=False`。
    """
    t0 = time.monotonic()
    if frame_img is None or Image is None:
        return {"ok": False, "reason": "no_frame", "elapsed_ms": 0.0}

    norm = screen_capture.normalize_game_frame(frame_img)
    if norm is None:
        return {"ok": False, "reason": "normalize_failed", "elapsed_ms": 0.0}
    w, h = norm.size
    if w < 320 or h < 180:
        return {"ok": False, "reason": "frame_too_small", "elapsed_ms": 0.0}

    eng = ocr_engine or locr.get_default_ocr_engine()
    if eng is None:
        return {"ok": False, "reason": "no_ocr_engine", "elapsed_ms": 0.0}

    cx, cy, cw, ch = screen_capture.compute_game_content_box((0, 0, w, h))
    # 1. 左上标题 ROI（左锚定，兼容 16:9 与 21:9 无黑边宽屏）
    hx0 = max(0, int(0.04 * cw))
    hy0 = max(0, int(cy + 0.02 * ch))
    hx1 = min(w, int(0.28 * cw))
    hy1 = min(h, int(cy + 0.13 * ch))
    if hx1 <= hx0 + 8 or hy1 <= hy0 + 8:
        return {"ok": False, "reason": "invalid_header_roi", "elapsed_ms": 0.0}

    hdr_crop = norm.crop((hx0, hy0, hx1, hy1))
    _hdr_ok, hdr_lines, hdr_txt, hdr_err = _ocr_crop_lines(eng, hdr_crop)
    hdr_joined = hdr_txt or " ".join(hdr_lines)
    if not is_teammate_header_text(hdr_joined):
        return {
            "ok": False,
            "reason": f"not_teammate_panel:{hdr_err or 'header_mismatch'}",
            "header_text": hdr_joined,
            "elapsed_ms": round((time.monotonic() - t0) * 1000.0, 1),
        }

    # 2. 前景中央主练组合 ROI（「★ 指导」+「SSR野上 / 大前」）
    mx0 = max(0, int(cx + _MAIN_COMBINED_ROI[0] * cw))
    my0 = max(0, int(cy + _MAIN_COMBINED_ROI[1] * ch))
    mx1 = min(w, int(cx + _MAIN_COMBINED_ROI[2] * cw))
    my1 = min(h, int(cy + _MAIN_COMBINED_ROI[3] * ch))
    main_crop = norm.crop((mx0, my0, mx1, my1))
    _m_ok, main_lines, _m_txt, _m_err = _ocr_crop_lines(eng, main_crop)

    cat = catalog if isinstance(catalog, dict) else load_playable_char_catalog()
    parsed = parse_teammate_main_char_lines(
        main_lines,
        catalog=cat,
        header_text=hdr_joined,
        require_guide_anchor=True,
    )
    if parsed.get("ok"):
        parsed["elapsed_ms"] = round((time.monotonic() - t0) * 1000.0, 1)
        parsed["pass"] = "combined"
        return parsed

    # 3. 轻度倾斜名牌纠偏重试（针对 WinRT OCR 对 ~8° 倾斜名牌偶发漏字）
    has_guide = _has_guide_anchor(main_lines)
    if not has_guide:
        gx0 = max(0, int(cx + _GUIDE_ANCHOR_ROI[0] * cw))
        gy0 = max(0, int(cy + _GUIDE_ANCHOR_ROI[1] * ch))
        gx1 = min(w, int(cx + _GUIDE_ANCHOR_ROI[2] * cw))
        gy1 = min(h, int(cy + _GUIDE_ANCHOR_ROI[3] * ch))
        _g_ok, g_lines, _g_txt, _g_err = _ocr_crop_lines(eng, norm.crop((gx0, gy0, gx1, gy1)))
        has_guide = _has_guide_anchor(g_lines)

    if has_guide:
        nx0 = max(0, int(cx + _NAMEPLATE_TIGHT_ROI[0] * cw))
        ny0 = max(0, int(cy + _NAMEPLATE_TIGHT_ROI[1] * ch))
        nx1 = min(w, int(cx + _NAMEPLATE_TIGHT_ROI[2] * cw))
        ny1 = min(h, int(cy + _NAMEPLATE_TIGHT_ROI[3] * ch))
        if nx1 > nx0 + 8 and ny1 > ny0 + 8:
            name_crop = norm.crop((nx0, ny0, nx1, ny1))
            try:
                rot = name_crop.rotate(-8, resample=Image.BICUBIC, expand=True, fillcolor=(180, 225, 245))
                if rot.height < 140:
                    rot = rot.resize((rot.width * 2, rot.height * 2), Image.BICUBIC)
            except Exception:
                rot = name_crop
            _r_ok, rot_lines, _r_txt, _r_err = _ocr_crop_lines(eng, rot)
            parsed_rot = parse_teammate_main_char_lines(
                rot_lines,
                catalog=cat,
                header_text=hdr_joined,
                require_guide_anchor=False,
            )
            if parsed_rot.get("ok"):
                parsed_rot["elapsed_ms"] = round((time.monotonic() - t0) * 1000.0, 1)
                parsed_rot["pass"] = "deskew_retry"
                return parsed_rot

    parsed["elapsed_ms"] = round((time.monotonic() - t0) * 1000.0, 1)
    return parsed


def apply_visual_pre_edu_char_to_state(
    state: dict[str, Any],
    char_id: int,
    *,
    expected_teammate_seq: Optional[int] = None,
    parsed: Optional[dict[str, Any]] = None,
) -> bool:
    """
    将「选择队友」页视觉确认的主练角色回填至状态机：
    - 校验仍停留在同一 `pre_edu_teammate_seq` 且未离开「选择队友」顶层页；
    - 仅当 `pre_edu_char_id` 确实发生纠偏/补全时返回 True（通知上层重绘 HUD）。
    """
    if not isinstance(state, dict):
        return False
    try:
        cid = int(char_id or 0)
    except (TypeError, ValueError):
        return False
    if cid <= 0 or cid >= 1900:
        return False
    if not is_teammate_panel_top_active(state):
        return False
    cur_seq = int(state.get("pre_edu_teammate_seq", 0) or 0)
    if expected_teammate_seq is not None and int(expected_teammate_seq) != cur_seq:
        return False

    prev_cid = state.get("pre_edu_char_id")
    if isinstance(parsed, dict):
        state["_formation_main_char_ocr_diag"] = {
            "seq": cur_seq,
            "ok": True,
            "char_id": cid,
            "char_name": str(parsed.get("char_name") or ""),
            "prev_char_id": prev_cid,
            "match_method": str(parsed.get("match_method") or ""),
            "elapsed_ms": float(parsed.get("elapsed_ms") or 0.0),
        }
    if prev_cid is not None:
        try:
            if int(prev_cid) == cid:
                return False
        except (TypeError, ValueError):
            pass

    state["pre_edu_char_id"] = cid
    return True


class FormationMainCharAutoCaptureController:
    """
    零常驻开销的「选择队友」主练角色按需单次核验控制器：
    - 仅由 `pre_edu_teammate_seq` 推进时按需触发，按 `seq` 去重；
    - 代际号 `_gen` 与 `is_still_pending(seq)` 双重防串台，离开「选择队友」页立即取消；
    - 任一抓屏/OCR 异常静默降级，绝不阻塞 UI / 日志主线程。
    """

    def __init__(
        self,
        *,
        on_resolved: Optional[Callable[[int, int, dict[str, Any]], None]] = None,
        on_diag: Optional[Callable[[dict[str, Any]], None]] = None,
        is_still_pending: Optional[Callable[[int], bool]] = None,
        capture_fn: Optional[Callable[[], Any]] = None,
        ocr_engine: Optional[Any] = None,
        catalog: Optional[dict[str, Any]] = None,
        initial_delay_sec: float = 0.25,
        retry_delay_sec: float = 0.35,
        max_attempts: int = 3,
    ) -> None:
        self.on_resolved = on_resolved
        self.on_diag = on_diag
        self.is_still_pending = is_still_pending
        self.capture_fn = capture_fn
        self.ocr_engine = ocr_engine
        self.catalog = catalog
        self.initial_delay_sec = max(0.0, float(initial_delay_sec))
        self.retry_delay_sec = max(0.0, float(retry_delay_sec))
        self.max_attempts = max(1, int(max_attempts))
        self._lock = threading.Lock()
        self._gen = 0
        self._last_triggered_seq: Optional[int] = None
        self._last_diag: Optional[dict[str, Any]] = None
        self._closed = False

    def get_last_diagnostic(self) -> Optional[dict[str, Any]]:
        with self._lock:
            return dict(self._last_diag) if isinstance(self._last_diag, dict) else None

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._gen += 1
            self._last_triggered_seq = None

    def cancel_pending(self) -> None:
        with self._lock:
            self._gen += 1
            self._last_triggered_seq = None

    def trigger_for_teammate_panel(self, seq: int) -> bool:
        seq_i = int(seq or 0)
        if seq_i <= 0:
            return False
        with self._lock:
            if self._closed or self._last_triggered_seq == seq_i:
                return False
            self._last_triggered_seq = seq_i
            self._gen += 1
            my_gen = self._gen

        t = threading.Thread(
            target=self._worker,
            args=(seq_i, my_gen),
            name=f"formation-char-ocr-{seq_i}",
            daemon=True,
        )
        t.start()
        return True

    def _is_valid(self, seq: int, my_gen: int) -> bool:
        with self._lock:
            if self._closed or self._gen != my_gen:
                return False
        if callable(self.is_still_pending):
            try:
                return bool(self.is_still_pending(seq))
            except Exception:
                return False
        return True

    def _sleep_interruptible(self, sec: float, seq: int, my_gen: int) -> bool:
        deadline = time.monotonic() + max(0.0, float(sec))
        while True:
            if not self._is_valid(seq, my_gen):
                return False
            rem = deadline - time.monotonic()
            if rem <= 0.0:
                return True
            time.sleep(min(0.05, rem))

    def _record_diag(self, seq: int, attempt: int, parsed: dict[str, Any]) -> None:
        diag = {
            "seq": int(seq),
            "attempt": int(attempt) + 1,
            "ok": bool(parsed.get("ok")),
            "char_id": parsed.get("char_id"),
            "char_name": str(parsed.get("char_name") or ""),
            "reason": str(parsed.get("reason") or ""),
            "elapsed_ms": float(parsed.get("elapsed_ms") or 0.0),
        }
        with self._lock:
            self._last_diag = diag
        if callable(self.on_diag):
            try:
                self.on_diag(dict(diag))
            except Exception:
                pass

    def _worker(self, seq: int, my_gen: int) -> None:
        if self.initial_delay_sec > 0.0:
            if not self._sleep_interruptible(self.initial_delay_sec, seq, my_gen):
                return

        cap_fn = self.capture_fn or screen_capture.capture_game_frame
        for attempt in range(self.max_attempts):
            if not self._is_valid(seq, my_gen):
                return
            cap_failed = False
            try:
                frame = cap_fn()
            except Exception as exc:
                parsed = {"ok": False, "reason": f"capture_error:{type(exc).__name__}", "elapsed_ms": 0.0}
                self._record_diag(seq, attempt, parsed)
                frame = None
                cap_failed = True

            if frame is not None:
                try:
                    parsed = parse_teammate_main_char_frame(
                        frame,
                        ocr_engine=self.ocr_engine,
                        catalog=self.catalog,
                    )
                except Exception as exc:
                    parsed = {"ok": False, "reason": f"parse_error:{type(exc).__name__}", "elapsed_ms": 0.0}
                self._record_diag(seq, attempt, parsed)
                if parsed.get("ok") and parsed.get("char_id"):
                    if self._is_valid(seq, my_gen) and callable(self.on_resolved):
                        try:
                            self.on_resolved(seq, int(parsed["char_id"]), parsed)
                        except Exception:
                            pass
                    return
            elif not cap_failed:
                self._record_diag(seq, attempt, {"ok": False, "reason": "capture_none", "elapsed_ms": 0.0})

            if attempt + 1 < self.max_attempts and self.retry_delay_sec > 0.0:
                if not self._sleep_interruptible(self.retry_delay_sec, seq, my_gen):
                    return
