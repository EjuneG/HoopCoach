#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
note_scan_session.py — 笔记像素光流滚屏追踪、异步 OCR 队列与多帧跟拍状态机

职责边界（严格有向无环）：
- 仅向上层公开依赖 `note_card_parser`（无任何 `_xxx` 跨模块私有导入）、`local_ocr`、`screen_capture`、`visual_primitives` 及落盘时的 `note_advisor`；
- 绝不导入 `note_visual_scanner`。
"""

from __future__ import annotations

import math
import os
import queue
import re
import sys
import threading
import time
from typing import Callable, Iterable, Optional

try:
    from PIL import Image
except Exception:  # pragma: no cover
    Image = None  # type: ignore

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

from local_ocr import (
    LocalOcrEngine,
    get_default_ocr_engine,
    is_nickname_fingerprint,
    nickname_fingerprint_distance,
    normalized_edit_similarity,
)
from note_card_parser import (
    CharacterAvatarMatcher,
    FORMATION_RIGHT_MIN_X1920,
    LOW_SCORE_CUTOFF,
    MIN_KEEP_RANK,
    detect_formation_tab,
    get_default_avatar_matcher,
    is_rank_cutoff_card,
    note_ui_scale,
    read_real_card_front_stats,
    scan_note_frame,
)
from screen_capture import normalize_game_frame
from visual_primitives import (
    compute_frame_signature,
    compute_raw_thumb_signature,
    frames_similar,
    img_pixels,
    raw_thumbs_similar,
)


def _resolve_hook(name: str, local_obj, legacy_private_name: str = ""):
    """支持通过 `note_scan_session` 或薄门面 `note_visual_scanner` 进行单测 monkeypatch（零导入环）。"""
    base_obj = _BASE_HOOKS.get(name)
    if base_obj is not None and local_obj is not base_obj:
        return local_obj
    for mod_name in ("note_visual_scanner", "src.note_visual_scanner"):
        facade = sys.modules.get(mod_name)
        if facade is None:
            continue
        fdict = getattr(facade, "__dict__", {})
        if legacy_private_name and legacy_private_name in fdict:
            cand = fdict[legacy_private_name]
            if base_obj is None or cand is not base_obj:
                return cand
        if name in fdict:
            cand = fdict[name]
            if base_obj is None or cand is not base_obj:
                return cand
    return local_obj


def _compute_frame_sig(img) -> bytes:
    return compute_frame_signature(img)


def _compute_raw_thumb_sig(img) -> Optional[tuple[int, int, bytes]]:
    """对原始未归一化帧做超低成本 48×27 最近邻灰度采样签名（<0.15ms）。"""
    return compute_raw_thumb_signature(img)


def _raw_thumbs_similar(
    sig_a: Optional[tuple[int, int, bytes]],
    sig_b: Optional[tuple[int, int, bytes]],
    threshold: float = 0.8,
    max_cell_diff: int = 5,
) -> bool:
    return raw_thumbs_similar(sig_a, sig_b, threshold=threshold, max_cell_diff=max_cell_diff)


def _frames_similar(sig_a: Optional[bytes], sig_b: bytes, threshold: float = 1.6, max_cell_diff: int = 12) -> bool:
    return frames_similar(sig_a, sig_b, threshold=threshold, max_cell_diff=max_cell_diff)


def card_session_key(bucket: str, card: dict) -> str:
    aid = int(card.get("actor_id") or 0)
    sc = int(card.get("score") or 0)
    if bucket == "own":
        return f"own:{aid}:{sc}"
    fr = str(card.get("friend") or card.get("nickname_fingerprint") or "").strip()
    return f"{bucket}:{fr}:{aid}:{sc}"


def clean_card_for_store(card: dict) -> dict:
    """剥离全部 `_` 前缀的内部图像引用与辅助字段，防止 PIL Image 或私有结构泄漏到入库/JSON 快照。"""
    return {k: v for k, v in card.items() if not str(k).startswith("_")}


def extract_viewport_strip(norm, view_type: str, bucket: str):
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
    sx, sy, extra = note_ui_scale(w, h)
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
        x0 = max(0, int(round(385.0 * sx)))
        x1 = min(w, int(round(1870.0 * sx + extra)))
        y0 = max(0, int(round(140.0 * sy)))
        y1 = min(h, int(round(940.0 * sy)))
        if x1 - x0 < 120 or y1 - y0 < 120:
            return None
        strip = norm.crop((x0, y0, x1, y1)).convert("RGB").resize((64, 200), resample)
        # 800px @1080p -> 200 rows => 4.0 px/row
        return strip, 4.0, 700.0

    return None


def estimate_viewport_scroll_dy_ncc(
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
    a_flat = [v for rgb in img_pixels(pa_im) for v in rgb]
    b_flat = [v for rgb in img_pixels(pb_im) for v in rgb]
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


class BucketState:
    def __init__(self, name: str):
        self.name = name
        self.cards: dict[str, dict] = {}
        self.frames_seen: int = 0
        self.last_frame_keys: set[str] = set()
        self.card_clusters: list[set[str]] = []
        self.continuity_broken: bool = False
        self.continuity_warning: str = ""
        self.continuity_gap_short: str = ""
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
        self.recent_viewport_strips: list = []
        self.last_scroll_dy: float = 0.0
        self.last_scroll_ncc: float = 0.0
        self.unmatched_slots_total: int = 0
        self.unmatched_reasons: dict[str, int] = {}
        self.stranger_keys_skipped: set[str] = set()
        self.co_seen_pairs: set[frozenset[str]] = set()
        self.last_layout_mode: str = ""
        self.static_rescan_attempts: int = 0
        self.raw_cards_seen: int = 0

    def reset(self) -> None:
        self.cards.clear()
        self.frames_seen = 0
        self.last_frame_keys.clear()
        self.card_clusters.clear()
        self.continuity_broken = False
        self.continuity_warning = ""
        self.continuity_gap_short = ""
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
        self.recent_viewport_strips.clear()
        self.last_scroll_dy = 0.0
        self.last_scroll_ncc = 0.0
        self.unmatched_slots_total = 0
        self.unmatched_reasons.clear()
        self.stranger_keys_skipped.clear()
        self.co_seen_pairs.clear()
        self.last_layout_mode = ""
        self.static_rescan_attempts = 0
        self.raw_cards_seen = 0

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
        self.avatar_matcher = avatar_matcher or _resolve_hook("get_default_avatar_matcher", get_default_avatar_matcher)()
        self.ocr_engine = ocr_engine or _resolve_hook("get_default_ocr_engine", get_default_ocr_engine)()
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
        self._last_raw_sig: Optional[tuple[int, int, bytes]] = None
        self.active_view: str = ""
        self.active_tab: Optional[str] = None

        self.buckets: dict[str, BucketState] = {
            "own": BucketState("own"),
            "friend": BucketState("friend"),
            "guild": BucketState("guild"),
        }
        self.detail_updates: list[dict] = []

        # 慢轨后台异步 OCR 优先级队列与单线程 Worker：
        # priority=0 轻量借用昵称（nick）绝对优先于 priority=1 正面属性/贴纸精读（stats），
        # 杜绝重型 stats 排队把 nick 饿死截断；同时允许首帧模糊仍为 v_nick_* 的卡在后续清晰帧限次重试（最多 3 次）。
        self._ocr_queue: queue.PriorityQueue = queue.PriorityQueue(maxsize=512)
        self._ocr_seq: int = 0
        self._pending_nick_ocr: int = 0
        self._max_nick_ocr_attempts: int = 3
        self._ocr_submitted_fps: set[str] = set()
        self._ocr_nick_attempts: dict[str, int] = {}
        self._ocr_nick_inflight: set[str] = set()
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
                prev_star = int(prev_sp.get("star") or 0) if prev_sp is not None else -1
                new_star = int(sp.get("star") or 0)
                prev_eid = int(prev_sp.get("entry_id") or 0) if prev_sp is not None else 0
                new_eid = int(sp.get("entry_id") or 0)
                if prev_sp is None or new_star > prev_star or (new_star == prev_star and new_eid > 0 and prev_eid <= 0):
                    by_name[nm] = dict(sp)
                    sp_changed = True
            if sp_changed:
                target["special_entries"] = list(by_name.values())
                changed = True
        return changed

    def _async_ocr_worker_loop(self) -> None:
        while True:
            try:
                queued = self._ocr_queue.get(timeout=0.15)
            except queue.Empty:
                if self._ocr_stop_evt.is_set():
                    break
                continue
            item = queued[2] if isinstance(queued, tuple) and len(queued) == 3 and isinstance(queued[0], int) else queued
            nick_retry_key: Optional[str] = None
            is_nick_job = False
            try:
                if item is None:
                    break
                kind = item[0]
                if kind == "nick":
                    is_nick_job = True
                    _, bucket, old_key, fp, nick_crop = item[:5]
                    nick_retry_key = str(item[5]) if len(item) >= 6 else f"{bucket}:{fp or old_key}"
                    nick_res = self.ocr_engine.recognize_nickname(nick_crop, known_names=self.known_friends)
                    if nick_res.get("ok") and not nick_res.get("is_fingerprint_fallback"):
                        real_name = str(nick_res.get("name") or "").strip()
                        if real_name and not is_nickname_fingerprint(real_name):
                            self._apply_async_ocr_result(bucket, old_key, fp, real_name, str(nick_res.get("raw_text") or ""))
                            with self._lock:
                                self._ocr_nick_attempts[nick_retry_key] = self._max_nick_ocr_attempts
                elif kind == "stats":
                    _, bucket, old_key, fp, aid, score, stat_crops = item[:7]
                    card_rank = int(item[7]) if len(item) >= 8 else 7
                    row1_c = stat_crops[0] if len(stat_crops) > 0 else None
                    row2_c = stat_crops[1] if len(stat_crops) > 1 else None
                    sticker_c = stat_crops[2] if len(stat_crops) > 2 else None
                    scenario_c = stat_crops[3] if len(stat_crops) > 3 else None
                    st_res = _resolve_hook("read_real_card_front_stats", read_real_card_front_stats)(
                        row1_c,
                        row2_c,
                        sticker_crop=sticker_c,
                        scenario_crop=scenario_c,
                        rank=card_rank,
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
                if is_nick_job:
                    with self._lock:
                        if nick_retry_key:
                            self._ocr_nick_inflight.discard(nick_retry_key)
                        self._pending_nick_ocr = max(0, self._pending_nick_ocr - 1)
                self._ocr_queue.task_done()

    def _enqueue_async_ocr(self, bucket: str, card_key: str, card: dict) -> None:
        if not self.async_ocr:
            return
        fr = str(card.get("friend") or "").strip()
        fp = str(card.get("nickname_fingerprint") or (fr if is_nickname_fingerprint(fr) else "")).strip()
        aid = int(card.get("actor_id") or 0)
        sc = int(card.get("score") or 0)

        # 1. 借用桶好友/协会昵称异步识别（最高优先级 priority=0；允许首帧模糊失败后在后续清晰帧限次重试最多 3 次）
        nick_crop = card.get("_nick_crop")
        if bucket in ("friend", "guild") and nick_crop is not None and (not fr or is_nickname_fingerprint(fr)):
            ocr_permanently_disabled = bool(getattr(self.ocr_engine, "_winrt_disabled_reason", ""))
            retry_key = f"{bucket}:{fp or card_key}"
            dedup_tok = f"{bucket}:{card_key}:{fp}"
            should_put_nick = False
            nick_seq = 0
            with self._lock:
                bstate = self.buckets.get(bucket)
                existing_card = (bstate.cards.get(card_key) or bstate.pending_cards.get(card_key)) if bstate else None
                cur_fr = str((existing_card or {}).get("friend") or "").strip()
                already_resolved = bool(cur_fr and not is_nickname_fingerprint(cur_fr))
                attempts = int(self._ocr_nick_attempts.get(retry_key, 0))
                if (
                    (not already_resolved)
                    and (not ocr_permanently_disabled)
                    and (retry_key not in self._ocr_nick_inflight)
                    and attempts < self._max_nick_ocr_attempts
                ):
                    self._ocr_submitted_fps.add(dedup_tok)
                    self._ocr_nick_inflight.add(retry_key)
                    self._ocr_nick_attempts[retry_key] = attempts + 1
                    self._ocr_seq += 1
                    nick_seq = self._ocr_seq
                    self._pending_nick_ocr += 1
                    should_put_nick = True
            if should_put_nick:
                try:
                    self._ocr_queue.put_nowait((0, nick_seq, ("nick", bucket, card_key, fp, nick_crop, retry_key)))
                except queue.Full:
                    with self._lock:
                        self._ocr_nick_inflight.discard(retry_key)
                        self._pending_nick_ocr = max(0, self._pending_nick_ocr - 1)
                        cur_att = int(self._ocr_nick_attempts.get(retry_key, 0))
                        if cur_att > 0:
                            self._ocr_nick_attempts[retry_key] = cur_att - 1

        # 2. 全三桶（own / friend / guild）正面两行白框属性+上限与位置贴纸异步精读（priority=1，每张独立卡片全会话只跑 1 次）
        stat_crops = card.get("_stat_crops")
        if stat_crops is not None and not card.get("is_stranger_assist"):
            id_tok = fp or fr if bucket in ("friend", "guild") else ""
            stat_tok = f"{bucket}:{id_tok}:{aid}:{sc}"
            should_put_stats = False
            stat_seq = 0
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
                    self._ocr_seq += 1
                    stat_seq = self._ocr_seq
                    should_put_stats = True
            if should_put_stats:
                try:
                    self._ocr_queue.put_nowait(
                        (1, stat_seq, ("stats", bucket, card_key, fp, aid, sc, stat_crops, int(card.get("rank") or 7)))
                    )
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
                if bucket == "own":
                    self._dedupe_own_cross_frame_clones(bstate)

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
        """等待后台 OCR 队列处理完成（优先确保高优先级 nick 全部清空，再留合理时间排空 stats）。"""
        if not self.async_ocr or self._ocr_thread is None or not self._ocr_thread.is_alive():
            return
        base_wait = max(0.2, float(timeout))
        deadline = time.monotonic() + base_wait
        nick_grace_deadline = deadline + min(6.0, base_wait * 0.5)
        while True:
            now = time.monotonic()
            if self._ocr_queue.unfinished_tasks <= 0:
                break
            with self._lock:
                pending_nicks = int(self._pending_nick_ocr)
            if now >= deadline:
                if pending_nicks <= 0 or now >= nick_grace_deadline:
                    break
            time.sleep(0.02)

    def close(self) -> None:
        """优雅关闭后台 OCR 线程并清理资源（幂等，重复调用绝不向 PriorityQueue 重复压入同序哨兵）。"""
        thread_ref = self._ocr_thread
        if thread_ref is not None:
            already_stopping = self._ocr_stop_evt.is_set()
            self._ocr_stop_evt.set()
            if not already_stopping:
                with self._lock:
                    self._ocr_seq += 1
                    stop_seq = -self._ocr_seq
                try:
                    self._ocr_queue.put_nowait((-1, stop_seq, None))
                except queue.Full:
                    pass
            if thread_ref.is_alive() and thread_ref is not threading.current_thread():
                thread_ref.join(timeout=1.5)
            self._ocr_thread = None

    def set_main_actor(self, actor_id: Optional[int]) -> None:
        with self._lock:
            self.cur_main_actor_id = int(actor_id) if actor_id else None

    def reset_bucket(self, bucket: str) -> None:
        with self._lock:
            if bucket in self.buckets:
                self.buckets[bucket].reset()

    def _merge_card_into_bucket(self, bstate: BucketState, card: dict) -> bool:
        clean_card = clean_card_for_store(card)
        key = card_session_key(bstate.name, clean_card)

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
                        new_best_key = card_session_key(bstate.name, prev)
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
            item["_hits"] = 1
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
        prev["_hits"] = int(prev.get("_hits") or 1) + 1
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

    @classmethod
    def _dedupe_own_cross_frame_clones(cls, bstate: BucketState) -> int:
        """
        自有笔记桶（own）跨帧角色抖动防分身：
        当两张不同 actor_id 的视觉卡拥有完全一致的 `(rank, score, stat_bonuses, cap_bonuses)`（双属性均非空）
        且在整轮跟拍中从未在同一帧同时出现（`frozenset((k1, k2)) not in bstate.co_seen_pairs`）时，
        必然是同一张实体卡在某帧发生头像误认分裂出的幽灵分身；按「命中帧数 > 带位置贴纸 > 置信度」择优保留真卡，
        并同步归并连通块防止破坏滚动连续性。
        """
        if bstate.name != "own" or len(bstate.cards) < 2:
            return 0
        groups: dict[tuple, list[tuple[str, dict]]] = {}
        for k, card in bstate.cards.items():
            sc = int(card.get("score") or 0)
            rk = int(card.get("rank") or 0)
            sb = card.get("stat_bonuses") or {}
            cb = card.get("cap_bonuses") or {}
            if sc <= 0 or not sb or not cb:
                continue
            sb_sig = tuple(sorted((str(sk), int(sv)) for sk, sv in sb.items() if int(sv or 0) > 0))
            cb_sig = tuple(sorted((str(ck), int(cv)) for ck, cv in cb.items() if int(cv or 0) > 0))
            if not sb_sig or not cb_sig:
                continue
            sig = (rk, sc, sb_sig, cb_sig)
            groups.setdefault(sig, []).append((k, card))

        removed_cnt = 0
        for entries in groups.values():
            if len(entries) < 2:
                continue
            ordered = sorted(
                entries,
                key=lambda kv: (
                    int(kv[1].get("_hits") or 1),
                    1 if str(kv[1].get("position_sticker") or "").strip() else 0,
                    float(kv[1].get("confidence") or 0.0),
                    -int(kv[1].get("_seq") or 0),
                ),
                reverse=True,
            )
            kept: list[tuple[str, dict]] = []
            for cand_k, cand_card in ordered:
                cand_aid = int(cand_card.get("actor_id") or 0)
                dup_winner_k: Optional[str] = None
                for win_k, win_card in kept:
                    if int(win_card.get("actor_id") or 0) == cand_aid:
                        continue
                    if frozenset((cand_k, win_k)) not in bstate.co_seen_pairs:
                        dup_winner_k = win_k
                        break
                if dup_winner_k is not None:
                    win_card = bstate.cards.get(dup_winner_k)
                    if win_card is not None:
                        cls._merge_front_stats_fields(win_card, cand_card)
                    bstate.cards.pop(cand_k, None)
                    for cl in bstate.card_clusters:
                        if cand_k in cl:
                            cl.discard(cand_k)
                            cl.add(dup_winner_k)
                    if cand_k in bstate.last_frame_keys:
                        bstate.last_frame_keys.discard(cand_k)
                        bstate.last_frame_keys.add(dup_winner_k)
                    removed_cnt += 1
                else:
                    kept.append((cand_k, cand_card))
        return removed_cnt

    @staticmethod
    def _update_clusters(bstate: BucketState, cur_keys: set[str]) -> bool:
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

    def _rename_borrow_key_in_bucket(self, bstate: BucketState, old_key: str, new_key: str, new_friend: str) -> None:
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

    def _canonicalize_borrow_cards(self, bstate: BucketState, cards: list[dict]) -> list[dict]:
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
            exact_key = card_session_key(bucket, c)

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
                    # 新帧读出真名、旧帧是指纹：若双方均有指纹，严格要求指纹距离 <=20（禁止同分不同人强并）；
                    # 仅在至少一方缺失指纹时，才允许唯一同 (aid, sc) 候选升格合并
                    has_both_fp = bool(fp and efp)
                    dist = nickname_fingerprint_distance(fp, efp) if has_both_fp else 0
                    if (has_both_fp and dist <= 20) or ((not has_both_fp) and len(same_as_cands) == 1):
                        cand_score = (1, dist)
                        if cand_score < best_rank_score:
                            best_rank_score = cand_score
                            best_key = ek
                elif fr_is_fp and (not efr_is_fp):
                    # 旧帧已有真名、新帧退化成指纹：同样严格校验双方指纹距离 <=20，防同分不同好友张冠李戴
                    has_both_fp = bool(fp and efp)
                    dist = nickname_fingerprint_distance(fp, efp) if has_both_fp else 0
                    if (has_both_fp and dist <= 20) or ((not has_both_fp) and len(same_as_cands) == 1):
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

            # 若同 (aid, sc) 在全桶仅存在唯一未占用 v_nick_* 候选，且本帧也只有 1 张该 (aid, sc) 卡，
            # 仅在指纹相近（<=22 bit）或任一方缺失指纹时归并，严禁把明显不同昵称条的两人强并！
            if best_key is None and fr_is_fp and len(same_as_cands) == 1:
                same_in_cur = sum(
                    1 for x in cards if int(x.get("actor_id") or 0) == aid and int(x.get("score") or 0) == sc
                )
                cand_k, cand_c = same_as_cands[0]
                cand_fr = str(cand_c.get("friend") or "")
                cand_fp = str(cand_c.get("nickname_fingerprint") or (cand_fr if is_nickname_fingerprint(cand_fr) else "")).strip()
                fp_ok = (not fp or not cand_fp) or (nickname_fingerprint_distance(fp, cand_fp) <= 22)
                if same_in_cur == 1 and is_nickname_fingerprint(cand_fr) and fp_ok:
                    best_key = cand_k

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
                    new_key = card_session_key(bucket, c)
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

    def _needs_static_rescan_verification(self) -> bool:
        """
        判断当前静止帧是否需要穿透静态跳过做一次原地重扫复核：
        - 杜绝慢滑停顿 0.15s 时复读上一滚屏模糊帧的脏 last_frame_had_bottom / real_4line 边界标志永久锁死；
        - 限每轮静止最多原地重扫 boundary_confirm_frames 次，避免无意义的重复扫描。
        """
        with self._lock:
            bstate_cur = self.buckets.get(self.active_tab or "") if self.active_tab else None
            if bstate_cur is None or bstate_cur.locked_green:
                return False
            need_bottom = bool(bstate_cur.last_frame_had_bottom and not bstate_cur.at_list_bottom)
            need_real_boundary = bool(
                bstate_cur.last_layout_mode == "real_4line"
                and bstate_cur.last_frame_had_boundary
                and not bstate_cur.gold_boundary_seen
            )
            if not (need_bottom or need_real_boundary):
                return False
            if bstate_cur.static_rescan_attempts >= max(1, int(self.boundary_confirm_frames)):
                return False
            bstate_cur.static_rescan_attempts += 1
            return True

    def _confirm_settled_frame(self, bstate: BucketState) -> bool:
        """
        当前帧与上一有效扫描帧高度相似（玩家已停手静止），证明上一帧不是滚屏运动模糊残影：
        1. 将上一帧暂存的待确认卡晋升为正式卡；
        2. 严禁盲目复读上一帧脏 last_frame_had_bottom 推高 bottom_streak 锁死自动停（触底必须由清晰帧独立重扫验证）；
           实机 real_4line 的金卡边界同样由清晰帧原地重扫验证，仅经典模式/混排沿用静止确认。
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

        if (
            bstate.last_layout_mode != "real_4line"
            and bstate.last_frame_had_boundary
            and not bstate.gold_boundary_seen
        ):
            bstate.boundary_streak += 1
            if bstate.boundary_streak >= self.boundary_confirm_frames:
                bstate.reached_cutoff = True
                bstate.gold_boundary_seen = True
                if (
                    bstate.frames_seen <= 2
                    and self.min_rank == 6
                    and self.include_gold_for_newbie
                    and not bstate.newbie_gold_mode
                    and any(1 <= int(c.get("rank") or 0) < self.min_rank for c in bstate.last_frame_cards)
                ):
                    bstate.newbie_gold_mode = True
                    for c in bstate.last_frame_cards:
                        if int(c.get("rank") or 0) == 5 and self._merge_card_into_bucket(bstate, c):
                            changed = True
                changed = True

        if bstate.last_frame_had_mixed and not bstate.mixed_order_detected:
            bstate.mixed_order_streak += 1
            if bstate.mixed_order_streak >= self.mixed_order_confirm_frames:
                bstate.mixed_order_detected = True
                bstate.order_warning = (
                    f"检测到【{self._bucket_label(bstate.name)}】低品质与{self._min_rank_mode_label(self.min_rank)}笔记混排，"
                    "请先点【品质排序(降序)】再滑（当前仅增量不核销）。"
                )
                changed = True
        return changed

    def _handle_static_frame_skip(self) -> dict:
        with self._lock:
            bstate_cur = self.buckets.get(self.active_tab or "") if self.active_tab else None
            if bstate_cur is not None and (
                bstate_cur.pending_cards
                or (
                    bstate_cur.last_layout_mode != "real_4line"
                    and bstate_cur.last_frame_had_boundary
                    and not bstate_cur.gold_boundary_seen
                )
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
        odometry_chain: Optional[dict] = None,
    ) -> dict:
        if img is None:
            return {"processed": False, "changed": False, "valid": False}
        is_static_rescan = False
        raw_sig = _compute_raw_thumb_sig(img)
        if not force and not at_list_bottom and _raw_thumbs_similar(self._last_raw_sig, raw_sig):
            if self._needs_static_rescan_verification():
                is_static_rescan = True
            else:
                return self._handle_static_frame_skip()
        norm = _resolve_hook("normalize_game_frame", normalize_game_frame)(img)
        sig = _compute_frame_sig(norm)
        if not is_static_rescan and not force and not at_list_bottom and _frames_similar(self.last_sig, sig):
            self._last_raw_sig = raw_sig
            if self._needs_static_rescan_verification():
                is_static_rescan = True
            else:
                return self._handle_static_frame_skip()
        self._last_raw_sig = raw_sig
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
        if self.min_rank != MIN_KEEP_RANK:
            scan_kw["min_keep_rank"] = self.min_rank
        scan_fn = _resolve_hook("scan_note_frame", scan_note_frame)
        try:
            res = scan_fn(norm, **scan_kw)
        except TypeError:
            scan_kw.pop("defer_ocr", None)
            scan_kw.pop("min_keep_rank", None)
            res = scan_fn(norm, **scan_kw)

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
        vp_fn = _resolve_hook("extract_viewport_strip", extract_viewport_strip, "_extract_viewport_strip")
        vp_info = vp_fn(norm, vt, bucket) if is_real_layout else None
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
                self._ocr_nick_attempts = {k: v for k, v in self._ocr_nick_attempts.items() if not k.startswith(prefix)}
                self._ocr_nick_inflight = {t for t in self._ocr_nick_inflight if not t.startswith(prefix)}
                self._stat_ocr_submitted_keys = {t for t in self._stat_ocr_submitted_keys if not t.startswith(prefix)}
                changed = True

            bstate.last_layout_mode = str(res.get("layout_mode") or "")
            if not is_static_rescan:
                bstate.static_rescan_attempts = 0
            bstate.unmatched_slots_total += int(res.get("unmatched_slots") or 0)
            frame_unmatched_reasons = res.get("unmatched_reasons")
            if isinstance(frame_unmatched_reasons, dict):
                for rk, rv in frame_unmatched_reasons.items():
                    if int(rv or 0) > 0:
                        bstate.unmatched_reasons[str(rk)] = bstate.unmatched_reasons.get(str(rk), 0) + int(rv)

            cards = self._canonicalize_borrow_cards(bstate, res.get("cards") or [])
            bstate.raw_cards_seen += sum(1 for c in cards if not c.get("is_stranger_assist"))
            # 区分「目标高阶卡（彩+红，或新手首屏金）」与「纯边界低阶卡（<=5阶）」：
            # 仅让有效目标卡参与连通分量维护，彻底杜绝滑到最底纯紫/金卡区或未入库低阶卡漂移时
            # 劈出永无法桥接的幽灵孤立块把高阶池死锁在断层！
            # （特例：若还没见过金卡边界、画面又毫无重叠地突然全变成低阶卡，仍记断层防止跳漏整段红卡）
            cur_all_keys = {card_session_key(bucket, c) for c in cards}
            cur_keep_keys = {
                card_session_key(bucket, c)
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
                est_fn = _resolve_hook(
                    "estimate_viewport_scroll_dy_ncc",
                    estimate_viewport_scroll_dy_ncc,
                    "_estimate_viewport_scroll_dy_ncc",
                )
                if (
                    bstate.last_viewport_strip is not None
                    and bstate.last_viewport_view == vt
                    and bstate.frames_seen > 0
                ):
                    # 优先对比上一锚点；若上一帧偶发运动微糊导致失配，再回退尝试前前清晰锚点，彻底避免单帧糊影误报断层
                    candidate_anchors = [bstate.last_viewport_strip]
                    for anc in reversed(bstate.recent_viewport_strips):
                        if anc is not None and anc is not bstate.last_viewport_strip:
                            candidate_anchors.append(anc)
                            break
                    for idx_anc, prev_anc in enumerate(candidate_anchors):
                        dy_try, ncc_try, mad_try = est_fn(
                            prev_anc,
                            cur_strip,
                            px_per_row_1080=px_per_row,
                        )
                        if idx_anc == 0:
                            scroll_dy, scroll_ncc, scroll_mad = dy_try, ncc_try, mad_try
                        # 四重防伪铁锁：
                        # ① RGB_NCC >= 0.82 且 RGB_MAD <= 15.0（实机同块像素滚屏 ~0.88~0.99 / MAD<10；跨屏骨架撞车 ~0.65 / MAD>25）；
                        # ② 位移在视口真实重叠范围内 (|dy| <= max_cont_dy)；
                        # ③ 若完整卡片零重叠，必须存在真实滚动位移 (|dy| >= 60px)，杜绝 dy≈0 原地换页伪桥接！
                        if (
                            ncc_try >= 0.82
                            and mad_try <= 15.0
                            and abs(dy_try) <= max_cont_dy
                            and (has_card_overlap or abs(dy_try) >= 60.0)
                        ):
                            scroll_dy, scroll_ncc, scroll_mad = dy_try, ncc_try, mad_try
                            pixel_continuous = True
                            break

                    # 高频 20+ FPS 采集线程光流接力认证：
                    # 相邻关键帧之间已由逐帧 45ms RGB 光流证明未跳过任何一行（且每 ~1.1 行均已抽帧送入解析）
                    if (
                        not pixel_continuous
                        and not tab_switched
                        and isinstance(odometry_chain, dict)
                        and odometry_chain.get("continuous") is True
                    ):
                        ch_steps = int(odometry_chain.get("steps") or 0)
                        ch_min_ncc = float(odometry_chain.get("min_ncc") or 0.0)
                        ch_total_dy = float(odometry_chain.get("total_dy") or 0.0)
                        ch_vt = str(odometry_chain.get("view_type") or "")
                        ch_bk = str(odometry_chain.get("bucket") or "")
                        if (
                            ch_steps >= 2
                            and ch_min_ncc >= 0.80
                            and (not ch_vt or ch_vt == vt)
                            and (not ch_bk or ch_bk == bucket)
                            and abs(ch_total_dy) <= (max_cont_dy * 1.45)
                            and (has_card_overlap or abs(ch_total_dy) >= 60.0)
                        ):
                            pixel_continuous = True
                            scroll_dy = round(ch_total_dy, 1)
                            scroll_ncc = round(max(scroll_ncc, ch_min_ncc), 4)

                # 锚点防糊保护：滚屏途中偶发 0 卡糊帧绝不覆盖上一个清晰视口锚点
                if len(cards) > 0 or bstate.last_viewport_strip is None or bstate.last_viewport_view != vt:
                    if bstate.last_viewport_view != vt:
                        bstate.recent_viewport_strips.clear()
                    bstate.last_viewport_strip = cur_strip
                    bstate.last_viewport_view = vt
                    if len(cards) > 0:
                        bstate.recent_viewport_strips.append(cur_strip)
                        if len(bstate.recent_viewport_strips) > 2:
                            del bstate.recent_viewport_strips[:-2]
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
                bstate.continuity_gap_short = self._format_continuity_gap_short(gap_hint)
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
                    bstate.continuity_gap_short = ""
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
                        f"检测到【{self._bucket_label(bucket)}】低品质与{self._min_rank_mode_label(self.min_rank)}笔记混排，"
                        "请先点【品质排序(降序)】再滑（当前仅增量不核销）。"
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
            bstate.last_frame_cards = [clean_card_for_store(c) for c in cards]

            if vt == "formation_train_note_select_view":
                bstate.saw_from_formation = True
            if vt == "friend_main_view_v2":
                bstate.incremental_only_sources = True

            # ── 边界检测多帧防抖：单帧滚屏残影闪现不提前终止，需连续确认或停稳帧确认 ──
            cards_have_cutoff = bool(
                sort_desc
                and filter_off
                and any(
                    not c.get("is_stranger_assist")
                    and is_rank_cutoff_card(
                        int(c.get("rank") or 0),
                        int(c.get("border_rank") or 0),
                        int(c.get("score") or 0),
                        min_keep_rank=self.min_rank,
                        low_score_cutoff=LOW_SCORE_CUTOFF,
                    )
                    for c in cards
                )
            )
            if self.min_rank < MIN_KEEP_RANK and cards:
                # 当玩家主动开启「含金卡 (min_rank=5)」时，绝不被老框架/5阶金卡误判已到边界
                frame_boundary = cards_have_cutoff
            else:
                frame_boundary = bool(
                    res.get("reached_gold_boundary")
                    or res.get("reached_low_score_cutoff")
                    or cards_have_cutoff
                )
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

            # ── 纯新手首屏兜底（仅默认彩+红模式生效）：若第 1 帧就稳定露出金/低阶卡，说明彩+红不足一屏，顺手收下首屏金卡 ──
            has_gold_or_lower = any(1 <= int(c.get("rank") or 0) < self.min_rank for c in cards)
            if (
                self.min_rank == 6
                and self.include_gold_for_newbie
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
            frame_merged_own_keys: list[str] = []
            for c in cards:
                if c.get("is_stranger_assist"):
                    bstate.stranger_keys_skipped.add(card_session_key(bucket, c))
                    continue
                rk = int(c.get("rank") or 0)
                keep = (
                    rk >= self.min_rank
                    or rk <= 0
                    or (bstate.newbie_gold_mode and rk == 5)
                )
                if not keep:
                    continue
                ckey = card_session_key(bucket, c)
                if (
                    self.debounce_ghost_cards
                    and ckey not in bstate.cards
                    and ckey not in bstate.pending_cards
                    and self._is_suspicious_single_frame_card(c, motion_px=motion_px)
                ):
                    next_pending[ckey] = clean_card_for_store(c)
                    if c.get("_nick_crop") is not None or c.get("_stat_crops") is not None:
                        async_ocr_jobs.append((ckey, c))
                    continue
                if self._merge_card_into_bucket(bstate, c):
                    changed = True
                if bucket == "own":
                    frame_merged_own_keys.append(ckey)
                if c.get("_nick_crop") is not None or c.get("_stat_crops") is not None:
                    async_ocr_jobs.append((ckey, c))
            if bucket == "own":
                if len(frame_merged_own_keys) >= 2:
                    uniq_fkeys = list(dict.fromkeys(frame_merged_own_keys))
                    for i in range(len(uniq_fkeys)):
                        for j in range(i + 1, len(uniq_fkeys)):
                            bstate.co_seen_pairs.add(frozenset((uniq_fkeys[i], uniq_fkeys[j])))
                if self._dedupe_own_cross_frame_clones(bstate) > 0:
                    changed = True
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
            # 实机 real_4line 下还必须经 frame_at_bottom 实像素验证右侧空槽与底部空板，杜绝首帧少检 1 卡就一帧锁绿！
            if (
                bucket in ("friend", "guild")
                and bstate.frames_seen == 1
                and cap > 0
                and 0 < len(cards) < cap
                and clipped_cnt == 0
                and unmatched_cnt == 0
                and vt == "formation_train_note_select_view"
                and (not is_real_layout or bool(res.get("frame_at_bottom")))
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
    def _min_rank_mode_label(min_rank: int) -> str:
        mr = int(min_rank or MIN_KEEP_RANK)
        if mr >= 7:
            return "仅彩"
        if mr <= 5:
            return "彩+红+金"
        return "彩+红"

    @staticmethod
    def _describe_continuity_gap(bstate: BucketState, cur_cards: list[dict]) -> str:
        """定位连续性断层的具体两张分界卡（如「白神 655」↔「希雅 629」），方便玩家一眼知道滚回哪儿桥接。"""
        if len(bstate.card_clusters) < 2:
            return ""
        lookup: dict[str, dict] = {}
        lookup.update(bstate.pending_cards)
        lookup.update(bstate.cards)
        for c in cur_cards or []:
            lookup[card_session_key(bstate.name, c)] = c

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

    @staticmethod
    def _format_continuity_gap_short(gap_hint: str) -> str:
        """将「白神 655」 ↔ 「希雅 629」压缩为适合悬浮胶囊直显的紧凑形式：白神655↔希雅629。"""
        if not gap_hint:
            return ""
        s = str(gap_hint).replace("「", "").replace("」", "")
        parts = [re.sub(r"\s+", "", p) for p in s.split("↔") if p.strip()]
        if len(parts) >= 2:
            return f"{parts[0]}↔{parts[1]}"
        return re.sub(r"\s+", "", s)

    def is_bucket_authoritative(self, bucket: str) -> bool:
        """
        判断指定桶是否满足完整核销条件：
        - 铁律 ①：任意滚屏断层 (`continuity_broken`) 或顺序混排 (`mixed_order_detected`) 严禁核销；
        - 铁律 ②：开局选笔记页 (`saw_from_formation`) 的 `own` 桶若缺失 `cur_main_actor_id`，
          无法豁免被游戏隐藏的主练角色自身笔记，必须安全降级为增量合入（返回 False）；
        - `own` 桶要求滑到金卡边界（露出 <=5 阶）或明确触底；
        - `friend` / `guild` 桶要求滑到金卡边界、明确触底或首帧一屏收齐（纯好友列表仅增量刷新）；
        - 若已加载出真实低阶卡片 (`raw_cards_seen > 0`) 且经连续边界/触底确认当前门槛下达标卡为 0 本
          （例如换入新协会且勾了「仅彩」但新协会仅有红/金卡），同样允许权威核销以清空旧协会残留。
        """
        bstate = self.buckets.get(bucket)
        if bstate is None:
            return False
        if not bstate.cards and bstate.raw_cards_seen <= 0:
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
            or (bool(bstate.cards) and bstate.single_screen_complete)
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
                    mode_lbl = self._min_rank_mode_label(self.min_rank)
                    if not bs.cards:
                        state_text = f"已扫完({mode_lbl} 0本)"
                    else:
                        state_text = f"已扫完({mode_lbl})" if not bs.newbie_gold_mode else "已扫完(含首屏金)"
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
                    "continuity_gap_short": bs.continuity_gap_short,
                    "continuity_recovered": bs.continuity_recovered,
                    "mixed_order_detected": bs.mixed_order_detected,
                    "order_warning": bs.order_warning,
                    "unmatched_slots": bs.unmatched_slots_total,
                    "unmatched_reasons": dict(bs.unmatched_reasons),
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
            return [clean_card_for_store(c) for c in bs.cards.values()]

    def status_snapshot(self) -> dict:
        with self._lock:
            tc = self.total_tier_counts()
            order_warn = ""
            gap_short = ""
            for bs in self.buckets.values():
                if bs.order_warning and not order_warn:
                    order_warn = bs.order_warning
                if bs.continuity_broken and bs.continuity_gap_short and not gap_short:
                    gap_short = bs.continuity_gap_short
            return {
                "active_view": self.active_view,
                "active_tab": self.active_tab,
                "cur_main_actor_id": self.cur_main_actor_id,
                "min_rank": self.min_rank,
                "frames_processed": self.frames_processed,
                "frames_skipped": self.frames_skipped,
                "continuity_broken": self.continuity_broken,
                "continuity_gap_short": gap_short,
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

        # 排空后台慢轨异步 OCR（高优先级 nick 先清空，并放宽总超时至 18s 兼容慢速 Windows 环境）
        self.flush_async_ocr(timeout=18.0)

        target_buckets = list(buckets) if buckets is not None else ["own", "friend", "guild"]
        use_date = sweep_date or self.sweep_date
        per_bucket_res: dict[str, dict] = {}
        any_committed = False

        with self._lock:
            for bname in target_buckets:
                bstate = self.buckets.get(bname)
                if bstate is None:
                    continue
                if bname == "own":
                    self._dedupe_own_cross_frame_clones(bstate)
                cards = [clean_card_for_store(c) for c in bstate.cards.values()]
                dets = list(self.detail_updates) if bname == "own" else []
                auth = self.is_bucket_authoritative(bname)
                allow_empty = bool(auth and not cards and bstate.raw_cards_seen > 0)
                if not cards and not dets and not allow_empty:
                    continue

                exempt_ids: list[int] = []
                # 防误杀铁律 ②：开局选笔记会自动隐藏主练角色自己的笔记，核销时铁律豁免！
                if bname == "own" and bstate.saw_from_formation and self.cur_main_actor_id:
                    exempt_ids = [int(self.cur_main_actor_id)]

                res = note_advisor.merge_visual_note_scan(
                    cards,
                    bucket=bname,
                    detail_updates=dets,
                    authoritative_sweep=auth,
                    allow_empty_sweep=allow_empty,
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


class HighSpeedNoteScanPipeline:
    """
    20+ FPS 生产者-消费者高速异步关键帧扫描流水线（纯外部只读截屏，零侵入红线）：
    - Producer 线程高频抓帧（默认 45ms ≈ 22 FPS），只做 <3ms 轻量条带光流追踪与速度监测，
      按位移步进（约 1.1 行）+ 停手稳态自动抽取清晰关键帧推入有界队列，绝不被卡片解析阻塞；
    - Consumer 线程按序调用 `session.feed_image(..., odometry_chain=...)`，
      并在手动停止或滑到底松手时将队列里已拍下的最后几帧完整消化后再入库。
    """

    def __init__(
        self,
        session: NoteVisualScanSession,
        capture_fn: Callable[[], object],
        *,
        view_type: str = "auto",
        capture_interval_sec: float = 0.045,
        max_queue_size: int = 40,
        max_duration_sec: float = 360.0,
        on_frame_result: Optional[Callable[[dict], None]] = None,
        on_capture_error: Optional[Callable[[str], None]] = None,
        should_auto_stop: Optional[Callable[[NoteVisualScanSession], tuple[bool, str]]] = None,
        on_done: Optional[Callable[[bool, str], None]] = None,
    ) -> None:
        self.session = session
        self.capture_fn = capture_fn
        self.view_type = str(view_type or "auto").strip() or "auto"
        self.capture_interval_sec = max(0.015, min(0.50, float(capture_interval_sec or 0.045)))
        self.max_queue_size = max(6, int(max_queue_size or 40))
        self.max_duration_sec = max(5.0, float(max_duration_sec or 360.0))
        self.on_frame_result = on_frame_result
        self.on_capture_error = on_capture_error
        self.should_auto_stop = should_auto_stop
        self.on_done = on_done

        self._queue: queue.Queue = queue.Queue(maxsize=self.max_queue_size)
        self._stop_capture_evt = threading.Event()
        self._abort_evt = threading.Event()
        self._producer_done_evt = threading.Event()
        self._done_evt = threading.Event()
        self._metrics_lock = threading.Lock()
        self._started_at: float = 0.0
        self._frames_captured: int = 0
        self._keyframes_enqueued: int = 0
        self._keyframes_consumed: int = 0
        self._speed_warn_until: float = 0.0
        self._last_scroll_speed_px_s: float = 0.0
        self._capture_fps: float = 0.0
        self._auto_stopped: bool = False
        self._auto_stop_reason: str = ""
        self._producer_thread: Optional[threading.Thread] = None
        self._consumer_thread: Optional[threading.Thread] = None
        self._started: bool = False

    def start(self) -> None:
        if self._started:
            return
        self._started = True
        self._started_at = time.monotonic()
        self._producer_thread = threading.Thread(
            target=self._producer_loop,
            name="note-scan-capture-producer",
            daemon=True,
        )
        self._consumer_thread = threading.Thread(
            target=self._consumer_loop,
            name="note-scan-parse-consumer",
            daemon=True,
        )
        self._producer_thread.start()
        self._consumer_thread.start()

    def request_stop(self, *, drain: bool = True) -> None:
        """停止抓帧；drain=True 时保留消费线程把队列中已拍下的关键帧消化完。"""
        self._stop_capture_evt.set()
        if not drain:
            self._abort_evt.set()
            try:
                while True:
                    self._queue.get_nowait()
                    self._queue.task_done()
            except queue.Empty:
                pass

    def join(self, timeout: float = 4.0) -> None:
        deadline = time.monotonic() + max(0.2, float(timeout))
        if self._producer_thread is not None and self._producer_thread.is_alive():
            rem = max(0.05, deadline - time.monotonic())
            self._producer_thread.join(timeout=rem)
        if self._consumer_thread is not None and self._consumer_thread.is_alive():
            rem = max(0.05, deadline - time.monotonic())
            self._consumer_thread.join(timeout=rem)

    def stop_and_drain(self, *, drain: bool = True, timeout: float = 3.5) -> tuple[bool, str]:
        self.request_stop(drain=drain)
        self.join(timeout=timeout)
        if not self._done_evt.is_set():
            self._abort_evt.set()
            self.join(timeout=0.5)
        with self._metrics_lock:
            return self._auto_stopped, self._auto_stop_reason

    def get_metrics(self) -> dict:
        now = time.monotonic()
        with self._metrics_lock:
            pending = int(self._queue.qsize())
            return {
                "pending_frames": pending,
                "draining_queue": bool(pending >= 2 or (self._stop_capture_evt.is_set() and pending > 0)),
                "scroll_speed_warn": bool(now < self._speed_warn_until),
                "scroll_speed_px_s": round(self._last_scroll_speed_px_s, 1),
                "capture_fps": round(self._capture_fps, 1),
                "frames_captured": self._frames_captured,
                "keyframes_enqueued": self._keyframes_enqueued,
                "keyframes_consumed": self._keyframes_consumed,
            }

    def _enqueue_keyframe(self, img, odometry_chain: Optional[dict], *, priority_replace: bool = False) -> bool:
        item = (img, odometry_chain)
        try:
            self._queue.put_nowait(item)
            with self._metrics_lock:
                self._keyframes_enqueued += 1
            return True
        except queue.Full:
            if priority_replace:
                try:
                    self._queue.get_nowait()
                    self._queue.task_done()
                    self._queue.put_nowait(item)
                    with self._metrics_lock:
                        self._keyframes_enqueued += 1
                    return True
                except Exception:
                    return False
            return False

    def _producer_loop(self) -> None:
        deadline = time.monotonic() + self.max_duration_sec
        prev_raw_sig = None
        prev_strip = None
        prev_strip_view = ""
        prev_strip_bucket = ""
        prev_capture_ts = 0.0
        accum_dy = 0.0
        chain_steps = 0
        chain_min_ncc = 1.0
        chain_ok = True
        moving = False
        last_enqueued_ts = 0.0
        last_err_ts = 0.0
        fps_win_start = time.monotonic()
        fps_win_cnt = 0

        est_fn = _resolve_hook(
            "estimate_viewport_scroll_dy_ncc",
            estimate_viewport_scroll_dy_ncc,
            "_estimate_viewport_scroll_dy_ncc",
        )
        vp_fn = _resolve_hook(
            "extract_viewport_strip",
            extract_viewport_strip,
            "_extract_viewport_strip",
        )

        def _reset_chain() -> None:
            nonlocal accum_dy, chain_steps, chain_min_ncc, chain_ok
            accum_dy = 0.0
            chain_steps = 0
            chain_min_ncc = 1.0
            chain_ok = True

        try:
            while not self._stop_capture_evt.is_set() and not self._abort_evt.is_set():
                t0 = time.monotonic()
                if t0 >= deadline:
                    with self._metrics_lock:
                        self._auto_stopped = True
                        self._auto_stop_reason = "timeout"
                    self._stop_capture_evt.set()
                    break

                try:
                    img = self.capture_fn()
                except Exception as exc:
                    img = None
                    if self.on_capture_error and (t0 - last_err_ts) >= 1.0:
                        last_err_ts = t0
                        try:
                            self.on_capture_error(f"跟拍抓屏异常：{exc}")
                        except Exception:
                            pass

                now = time.monotonic()
                if img is None:
                    prev_strip = None
                    prev_raw_sig = None
                    moving = False
                    _reset_chain()
                    if self.on_capture_error and (now - last_err_ts) >= 1.2:
                        last_err_ts = now
                        try:
                            self.on_capture_error("未检测到可见的《篮球少女》游戏窗口，请切到游戏笔记页。")
                        except Exception:
                            pass
                    sleep_left = max(0.02, self.capture_interval_sec - (now - t0))
                    self._stop_capture_evt.wait(sleep_left)
                    continue

                with self._metrics_lock:
                    self._frames_captured += 1
                fps_win_cnt += 1
                if (now - fps_win_start) >= 0.8:
                    with self._metrics_lock:
                        self._capture_fps = fps_win_cnt / max(0.1, now - fps_win_start)
                    fps_win_start = now
                    fps_win_cnt = 0

                raw_sig = _compute_raw_thumb_sig(img)
                is_same_raw = bool(prev_raw_sig is not None and _raw_thumbs_similar(prev_raw_sig, raw_sig))
                prev_raw_sig = raw_sig

                if is_same_raw:
                    # 刚从滚动停稳的瞬间：立刻推送最清晰的停手帧，确保最后半屏与边界/触底无模糊
                    if moving:
                        moving = False
                        chain_payload = (
                            {
                                "continuous": bool(chain_ok and chain_steps >= 2),
                                "total_dy": round(accum_dy, 1),
                                "steps": chain_steps,
                                "min_ncc": round(chain_min_ncc, 4),
                                "view_type": prev_strip_view,
                                "bucket": prev_strip_bucket,
                            }
                            if chain_steps > 0
                            else None
                        )
                        self._enqueue_keyframe(img, chain_payload, priority_replace=True)
                        last_enqueued_ts = now
                        _reset_chain()
                    elif (now - last_enqueued_ts) >= 0.16 and self._queue.empty():
                        # 静止空载心跳：用于首帧进入识别与静态重扫稳态复核
                        self._enqueue_keyframe(img, None)
                        last_enqueued_ts = now
                    prev_capture_ts = now
                    sleep_left = max(0.008, self.capture_interval_sec - (time.monotonic() - t0))
                    self._stop_capture_evt.wait(sleep_left)
                    continue

                # 画面已变化（滚动 / 切页 / 切 Tab）
                moving = True
                cur_vt = str(getattr(self.session, "active_view", None) or "")
                cur_bk = str(getattr(self.session, "active_tab", None) or "own")
                if cur_vt not in ("formation_train_note_select_view", "train_note_main_view_v2"):
                    prev_strip = None
                    prev_strip_view = ""
                    prev_strip_bucket = ""
                    _reset_chain()
                    if (now - last_enqueued_ts) >= 0.08 or last_enqueued_ts == 0.0:
                        self._enqueue_keyframe(img, None)
                        last_enqueued_ts = now
                    prev_capture_ts = now
                    sleep_left = max(0.008, self.capture_interval_sec - (time.monotonic() - t0))
                    self._stop_capture_evt.wait(sleep_left)
                    continue

                # 0ms 快速识别选笔记三栏 Tab 切换，避免把切 Tab 的首帧误算成同栏光流断层
                if cur_vt == "formation_train_note_select_view":
                    try:
                        det_tab = detect_formation_tab(img)
                        if det_tab in ("own", "friend", "guild"):
                            cur_bk = det_tab
                    except Exception:
                        pass

                vp_info = vp_fn(img, cur_vt, cur_bk)
                if vp_info is None:
                    prev_strip = None
                    _reset_chain()
                    if (now - last_enqueued_ts) >= 0.10:
                        self._enqueue_keyframe(img, None)
                        last_enqueued_ts = now
                    prev_capture_ts = now
                    sleep_left = max(0.008, self.capture_interval_sec - (time.monotonic() - t0))
                    self._stop_capture_evt.wait(sleep_left)
                    continue

                cur_strip, px_per_row, max_cont_dy = vp_info
                # Tab 或视图刚切换：立刻重置光流链并马上入队首帧
                if prev_strip is None or prev_strip_view != cur_vt or prev_strip_bucket != cur_bk:
                    prev_strip = cur_strip
                    prev_strip_view = cur_vt
                    prev_strip_bucket = cur_bk
                    _reset_chain()
                    self._enqueue_keyframe(img, None, priority_replace=True)
                    last_enqueued_ts = now
                    prev_capture_ts = now
                    sleep_left = max(0.008, self.capture_interval_sec - (time.monotonic() - t0))
                    self._stop_capture_evt.wait(sleep_left)
                    continue

                dy_step, ncc_step, mad_step = est_fn(prev_strip, cur_strip, px_per_row_1080=px_per_row)
                dt_step = max(0.02, now - prev_capture_ts) if prev_capture_ts > 0 else self.capture_interval_sec
                prev_strip = cur_strip
                prev_capture_ts = now

                step_ok = bool(ncc_step >= 0.80 and mad_step <= 16.0 and abs(dy_step) <= max_cont_dy)
                if step_ok:
                    speed_px_s = abs(dy_step) / dt_step
                    with self._metrics_lock:
                        self._last_scroll_speed_px_s = speed_px_s
                        # 接近单步安全位移上限 62% 或高速狂滚（>1600 px/s）提前给温和黄灯提示
                        if abs(dy_step) >= (max_cont_dy * 0.62) or speed_px_s >= 1600.0:
                            self._speed_warn_until = now + 1.2
                    accum_dy += dy_step
                    chain_steps += 1
                    chain_min_ncc = min(chain_min_ncc, ncc_step)

                    # 关键帧步长：选笔记每滚 ~230px（约 1.1 行，保持 >55% 重叠），背包每滚 ~340px（约 1.2 行）
                    keyframe_stride = 230.0 if cur_vt == "formation_train_note_select_view" else 340.0
                    if abs(accum_dy) >= keyframe_stride or (now - last_enqueued_ts) >= 0.18:
                        chain_payload = {
                            "continuous": bool(chain_ok and chain_steps >= 2),
                            "total_dy": round(accum_dy, 1),
                            "steps": chain_steps,
                            "min_ncc": round(chain_min_ncc, 4),
                            "view_type": cur_vt,
                            "bucket": cur_bk,
                        }
                        self._enqueue_keyframe(img, chain_payload)
                        last_enqueued_ts = now
                        _reset_chain()
                else:
                    # 单步光流断裂（如拖滚动条大甩屏或弹窗遮挡）：立刻入队让状态机实时裁决
                    chain_ok = False
                    self._enqueue_keyframe(img, None, priority_replace=True)
                    last_enqueued_ts = now
                    _reset_chain()

                sleep_left = max(0.008, self.capture_interval_sec - (time.monotonic() - t0))
                self._stop_capture_evt.wait(sleep_left)
        finally:
            self._producer_done_evt.set()

    def _consumer_loop(self) -> None:
        try:
            while not self._abort_evt.is_set():
                try:
                    img, odometry_chain = self._queue.get(timeout=0.05)
                except queue.Empty:
                    if self._producer_done_evt.is_set():
                        break
                    continue

                try:
                    feed = self.session.feed_image(
                        img,
                        view_type=self.view_type,
                        odometry_chain=odometry_chain,
                    )
                    with self._metrics_lock:
                        self._keyframes_consumed += 1
                    if self.on_frame_result is not None:
                        try:
                            self.on_frame_result(feed)
                        except Exception:
                            pass
                    if self.should_auto_stop is not None:
                        try:
                            hit_stop, reason = self.should_auto_stop(self.session)
                        except Exception:
                            hit_stop, reason = False, ""
                        if hit_stop:
                            with self._metrics_lock:
                                self._auto_stopped = True
                                self._auto_stop_reason = str(reason or "cutoff")
                            self._stop_capture_evt.set()
                            self._abort_evt.set()
                            break
                except Exception as exc:
                    if self.on_capture_error is not None:
                        try:
                            self.on_capture_error(f"跟拍帧异常：{exc}")
                        except Exception:
                            pass
                finally:
                    try:
                        self._queue.task_done()
                    except Exception:
                        pass
        finally:
            self._done_evt.set()
            if self.on_done is not None:
                with self._metrics_lock:
                    a_stop, a_reason = self._auto_stopped, self._auto_stop_reason
                try:
                    self.on_done(a_stop, a_reason)
                except Exception:
                    pass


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


_AUTO_CAPTURE_OCCLUDING_VIEWS: frozenset[str] = frozenset({
    "activity_edu_extra_pt_reward_view",
    "favor_level_up_view",
    "message_box_view",
})
_AUTO_CAPTURE_SETTLEMENT_VIEWS: frozenset[str] = frozenset({
    "education_end_reward_view",
    "education_auto_end_reward_view",
})
_AUTO_CAPTURE_FORBIDDEN_DETAIL_VIEWS: frozenset[str] = frozenset({
    "formation_train_note_select_view",
    "friend_main_view_v2",
})


def format_rainbow_capture_toast(
    cards: list[dict],
    *,
    is_detail_enrich: bool = False,
) -> str:
    """构造游戏内顶栏轻播报与控制台状态文案（如 `✨ 已自动收录 7阶彩 泠奈 545`）。"""
    if not cards:
        return ""
    if is_detail_enrich:
        c = cards[0]
        return f"✨ 已补全 7阶彩 {c.get('actor_name') or c.get('actor_id')} {int(c.get('score') or 0)} 词条"
    if len(cards) == 1:
        c = cards[0]
        return f"✨ 已自动收录 7阶彩 {c.get('actor_name') or c.get('actor_id')} {int(c.get('score') or 0)}"
    brief = "、".join(
        f"{c.get('actor_name') or c.get('actor_id')} {int(c.get('score') or 0)}"
        for c in cards[:3]
    )
    more = f" 等{len(cards)}张" if len(cards) > 3 else ""
    return f"✨ 已自动收录 {len(cards)} 张 7阶彩（{brief}{more}）"


class RainbowNoteAutoCaptureController:
    """
    完赛/托管结算分解 & 笔记页分解/合成「出 7 阶彩自动入库」统一协调器（Windows / Linux 双端共用）：
    - 触发点 1（结算分解）：`dispatch note.cs_batch_note_trans_finalactors` + `CloseUIView edu_end_note_breakdown_view`；
      在 `education_end_reward_view` / `education_auto_end_reward_view` 窗口内短时抓帧（遇活动积分等顶层弹窗自动暂挂）；
    - 触发点 2（笔记页分解/合成）：`OpenUIView train_note_trans_result_view`；
    - 触发点 3（顺手点开详情原地补全）：仅在刚产出/收录新彩卡且绝对不在选卡/好友页时，点开 `train_note_detail_view` 原地补齐专属契合与技能词条；
    - 4 道防呆红线：
      1. 纯增量 `upsert_visual_own_notes(..., only_rank_min=7)`，严禁动 `bucket_sweeps["own"]` 水印，并与手动跟拍通过 `storage_io.acquire_live_scan_slot` 互斥；
      2. 连续 >=2 帧识别到同一张 7 阶彩（`actor_id` + `score` 一致且过分值下界护栏）才落盘；
      3. 同卡去重向上兼容（不覆盖 Layer 1 `log_gt`）；
      4. 完赛结算无遮挡稳态确认后标记 `mark_settlement_clean=True` 免翻黄；笔记页消耗旧卡绝不清脏标。
    """

    def __init__(
        self,
        *,
        owner: str = "auto_capture",
        min_confirm_frames: int = 2,
        window_timeout_sec: float = 12.0,
        poll_interval_sec: float = 0.18,
        detail_window_sec: float = 60.0,
        pool_file: Optional[str] = None,
        avatar_matcher: Optional[CharacterAvatarMatcher] = None,
        ocr_engine: Optional[LocalOcrEngine] = None,
        capture_fn: Optional[Callable] = None,
        on_captured: Optional[Callable[[dict], None]] = None,
        publish_hud_fn: Optional[Callable[[dict, float], None]] = None,
        acquire_slot_fn: Optional[Callable] = None,
        release_slot_fn: Optional[Callable] = None,
        enable_threads: bool = True,
    ):
        self.owner = str(owner or "auto_capture")
        self.min_confirm_frames = max(1, int(min_confirm_frames))
        self.window_timeout_sec = max(1.0, float(window_timeout_sec))
        self.poll_interval_sec = max(0.05, float(poll_interval_sec))
        self.detail_window_sec = max(5.0, float(detail_window_sec))
        self.pool_file = pool_file
        self._avatar_matcher = avatar_matcher
        self._ocr_engine = ocr_engine
        self._capture_fn = capture_fn
        self._on_captured = on_captured
        self._publish_hud_fn = publish_hud_fn
        self._acquire_slot_fn = acquire_slot_fn
        self._release_slot_fn = release_slot_fn
        self._enable_threads = bool(enable_threads)

        self._lock = threading.RLock()
        self._closing = False
        self._active_views: set[str] = set()
        self._pending_settlement_breakdown = False
        self._settlement_pending_resume = False
        self._recent_rainbow_ts: float = 0.0
        self._recent_rainbow_pairs: set[tuple[int, int]] = set()
        self._recent_own_produce_ts: float = 0.0

        # 当前抓帧窗口运行态
        self._mode: str = ""  # "" | "settlement" | "trans_result" | "detail_enrich"
        self._stop_ev = threading.Event()
        self._worker_thread: Optional[threading.Thread] = None
        self._session_seq: int = 0

        # 当前窗口内的连帧确认状态（供同步测试与后台线程共用）
        self._reset_frame_tracker()

    def _reset_frame_tracker(self) -> None:
        self._streaks: dict[tuple[int, int, int], int] = {}
        self._best_cards: dict[tuple[int, int, int], dict] = {}
        self._detail_streaks: dict[tuple[int, int, int], int] = {}
        self._committed_pairs: set[tuple[int, int]] = set()
        self._valid_frame_streak: int = 0
        self._settlement_clean_done: bool = False
        self._detail_committed: bool = False

    def is_occluded(self, mode: Optional[str] = None) -> bool:
        with self._lock:
            if any(v in _AUTO_CAPTURE_OCCLUDING_VIEWS for v in self._active_views):
                return True
            eff_mode = str(mode or self._mode or "").strip()
            if eff_mode in ("settlement", "trans_result") and "train_note_detail_view" in self._active_views:
                return True
            return False

    def is_running(self) -> bool:
        with self._lock:
            return bool(self._mode)

    def close(self) -> None:
        with self._lock:
            self._closing = True
            self._stop_ev.set()
            th = self._worker_thread
        if th is not None and th.is_alive() and th is not threading.current_thread():
            try:
                th.join(timeout=1.5)
            except Exception:
                pass

    def _sync_views_from_mirror_state(self, mirror_state: Optional[dict]) -> None:
        if not isinstance(mirror_state, dict):
            return
        vis = mirror_state.get("active_visual_views")
        if isinstance(vis, (set, list, tuple)):
            for vn in vis:
                if vn:
                    self._active_views.add(str(vn))

    def feed_log_line(self, line: str) -> list[dict]:
        """
        轻量单行日志入口（供 Linux `live_coach.py` 等非 `LiveLogMirror` 主循环直接复用）：
        仅抽取视图开关与笔记分解/合成回包事件并转发给 `handle_events()`。
        """
        if not line:
            return []
        evs: list[dict] = []
        if "dispatch:" in line and "note." in line:
            nm = re.search(
                r"(note\.(?:cs_batch_note_trans_finalactors|cs_compound_note|cs_batch_compound_note))",
                line,
            )
            if nm:
                evs.append({"kind": "note_rpc", "name": nm.group(1)})
        if "[UIManager]" in line:
            if "CloseAll" in line:
                with self._lock:
                    prev = list(self._active_views)
                for vn in prev:
                    evs.append({"kind": "view_close", "name": vn})
            elif "OpenUIView" in line or "CloseUIView" in line or "HideUIView" in line:
                um = re.search(
                    r"(OpenUIView|CloseUIView|HideUIView)(?:</color>|:)?\s+(?:\d+\s+(?:(?:true|false)\s+)?)?((?:ui\.view\.|mini_game\.)[^\s,;\]]+)",
                    line,
                )
                if not um:
                    um = re.search(r"(OpenUIView|CloseUIView|HideUIView)(?:</color>|:)?\s+([a-zA-Z0-9_.]+)", line)
                if um:
                    op, vn = um.group(1), um.group(2).rsplit(".", 1)[-1]
                    evs.append({"kind": "view_open" if op == "OpenUIView" else "view_close", "name": vn})
        if evs:
            self.handle_events(evs)
        return evs

    def handle_events(self, events: list[dict], mirror_state: Optional[dict] = None) -> list[str]:
        """消费日志事件并驱动抓帧窗口启停；返回触发的动作列表（便于测试与诊断）。"""
        actions: list[str] = []
        with self._lock:
            if self._closing:
                return actions
            self._sync_views_from_mirror_state(mirror_state)
            for ev in events or []:
                if not isinstance(ev, dict):
                    continue
                ek = str(ev.get("kind") or "")
                en = str(ev.get("name") or "")

                if ek == "note_rpc" and en in (
                    "note.cs_batch_note_trans_finalactors",
                    "note.cs_compound_note",
                    "note.cs_batch_compound_note",
                ):
                    self._recent_own_produce_ts = time.time()
                    if en == "note.cs_batch_note_trans_finalactors":
                        # 仅当处于结算底页或结算分解弹窗打开时记为结算分解待抓
                        if (
                            "edu_end_note_breakdown_view" in self._active_views
                            or any(v in self._active_views for v in _AUTO_CAPTURE_SETTLEMENT_VIEWS)
                        ):
                            self._pending_settlement_breakdown = True
                            actions.append("arm_settlement")

                elif ek == "view_open":
                    self._active_views.add(en)
                    if en == "train_note_trans_result_view":
                        self._recent_own_produce_ts = time.time()
                        self._start_window_locked("trans_result")
                        actions.append("start:trans_result")
                    elif en == "train_note_detail_view":
                        if self._can_trigger_detail_enrich_locked():
                            if self._mode == "settlement" and not self._settlement_clean_done:
                                self._settlement_pending_resume = True
                            self._start_window_locked("detail_enrich")
                            actions.append("start:detail_enrich")
                    elif en in _AUTO_CAPTURE_FORBIDDEN_DETAIL_VIEWS:
                        # 一旦切入开局选卡页或好友页，立即清空刚出彩/刚产出的详情补全资格防借卡串库
                        self._recent_rainbow_pairs.clear()
                        self._recent_rainbow_ts = 0.0
                        self._recent_own_produce_ts = 0.0
                        self._settlement_pending_resume = False
                        if self._mode == "detail_enrich":
                            self._stop_window_locked()
                            actions.append("stop:detail_enrich")

                elif ek == "view_close":
                    self._active_views.discard(en)
                    if en == "edu_end_note_breakdown_view":
                        if self._pending_settlement_breakdown or any(
                            v in self._active_views for v in _AUTO_CAPTURE_SETTLEMENT_VIEWS
                        ):
                            self._pending_settlement_breakdown = False
                            self._settlement_pending_resume = False
                            self._recent_own_produce_ts = time.time()
                            self._start_window_locked("settlement")
                            actions.append("start:settlement")
                    elif en == "train_note_trans_result_view":
                        if self._mode == "trans_result":
                            self._stop_window_locked()
                            actions.append("stop:trans_result")
                    elif en in _AUTO_CAPTURE_SETTLEMENT_VIEWS:
                        self._pending_settlement_breakdown = False
                        self._settlement_pending_resume = False
                        if self._mode == "settlement":
                            self._stop_window_locked()
                            actions.append("stop:settlement")
                    elif en == "train_note_detail_view":
                        if self._mode == "detail_enrich":
                            self._stop_window_locked()
                            actions.append("stop:detail_enrich")
                        if (
                            self._settlement_pending_resume
                            and not self._settlement_clean_done
                            and any(v in self._active_views for v in _AUTO_CAPTURE_SETTLEMENT_VIEWS)
                        ):
                            self._settlement_pending_resume = False
                            self._start_window_locked("settlement")
                            actions.append("resume:settlement")
        return actions

    def _can_direct_upsert_detail_locked(self, now_ts: Optional[float] = None) -> bool:
        """
        仅在刚发生自有分解/合成、绝对未进入开局选卡/好友页、且位于自有产出/自有笔记库白名单视图内时，
        允许玩家秒点 `train_note_detail_view` 直接收录并补全 7 阶彩笔记（含完整背面词条）。
        """
        if any(v in self._active_views for v in _AUTO_CAPTURE_FORBIDDEN_DETAIL_VIEWS):
            return False
        if self._recent_own_produce_ts <= 0.0:
            return False
        if any(v in self._active_views for v in _AUTO_CAPTURE_SETTLEMENT_VIEWS):
            return True
        if "train_note_trans_result_view" in self._active_views:
            return True
        t_now = time.time() if now_ts is None else float(now_ts)
        if "train_note_main_view_v2" in self._active_views and (t_now - self._recent_own_produce_ts) <= self.detail_window_sec:
            return True
        return False

    def _can_trigger_detail_enrich_locked(self) -> bool:
        if any(v in self._active_views for v in _AUTO_CAPTURE_FORBIDDEN_DETAIL_VIEWS):
            return False
        now_ts = time.time()
        if self._recent_rainbow_pairs:
            if any(v in self._active_views for v in _AUTO_CAPTURE_SETTLEMENT_VIEWS):
                return True
            if "train_note_trans_result_view" in self._active_views:
                return True
            if (now_ts - self._recent_rainbow_ts) <= self.detail_window_sec:
                return True
        return self._can_direct_upsert_detail_locked(now_ts)

    def _stop_window_locked(self) -> None:
        self._stop_ev.set()
        self._mode = ""

    def _start_window_locked(self, mode: str) -> None:
        if self._closing:
            return
        # 若已有同模式窗口在运行则不重复拉起；不同模式则先发停信号再起新序号
        if self._mode == mode and self._worker_thread is not None and self._worker_thread.is_alive():
            return
        self._stop_ev.set()
        self._session_seq += 1
        seq = self._session_seq
        self._mode = mode
        self._reset_frame_tracker()
        stop_ev = threading.Event()
        self._stop_ev = stop_ev
        if not self._enable_threads:
            return
        t = threading.Thread(
            target=self._run_capture_window,
            args=(seq, mode, stop_ev),
            name=f"rainbow-auto-capture-{mode}-{seq}",
            daemon=True,
        )
        self._worker_thread = t
        t.start()

    def _acquire_slot(self, mode: str) -> tuple[bool, Optional[str]]:
        if callable(self._acquire_slot_fn):
            res = self._acquire_slot_fn(self.owner, "rainbow_capture", f"出彩自动入库({mode})")
            if isinstance(res, tuple):
                return bool(res[0]), (res[1] if len(res) > 1 else None)
            return bool(res), None
        import storage_io

        ok, token, _holder = storage_io.acquire_live_scan_slot(
            self.owner,
            "rainbow_capture",
            label="出彩自动入库",
        )
        return bool(ok), token

    def _release_slot(self, token: Optional[str]) -> None:
        if not token:
            return
        if callable(self._release_slot_fn):
            try:
                self._release_slot_fn(token)
            except Exception:
                pass
            return
        try:
            import storage_io

            storage_io.release_live_scan_slot(token)
        except Exception:
            pass

    def _publish_toast(self, cards: list[dict], *, is_detail_enrich: bool = False) -> str:
        """格式化后台自动收录摘要供内部日志与作战室刷新使用；被动出彩/词条补全完全静默，不在游戏内弹 HUD 提示。"""
        msg = format_rainbow_capture_toast(cards, is_detail_enrich=is_detail_enrich)
        if not msg:
            return ""
        if callable(self._publish_hud_fn):
            payload = {
                "kind": "rainbow_capture",
                "active": False,
                "phase_state": "done",
                "message": msg,
                "is_detail_enrich": bool(is_detail_enrich),
                "cards": [
                    {
                        "actor_id": int(c.get("actor_id") or 0),
                        "actor_name": str(c.get("actor_name") or ""),
                        "score": int(c.get("score") or 0),
                        "rank": int(c.get("rank") or 0),
                    }
                    for c in cards[:4]
                ],
            }
            try:
                self._publish_hud_fn(payload, 4.2)
            except Exception:
                pass
        return msg

    def process_frame_once(self, frame, *, mode: Optional[str] = None) -> dict:
        """
        对单帧画面执行一次识别与防抖状态推进（纯同步，可由后台线程与单元测试直接调用）：
        - 遮挡态直接跳过并返回 `occluded=True`；
        - 结果页需连续 >= `min_confirm_frames` 帧一致命中才调用 `upsert_visual_own_notes`；
        - 详情补全模式仅原地补全已存在的同 `(actor_id, score)` 7 阶彩自有卡。
        """
        eff_mode = str(mode or self._mode or "").strip()
        if not eff_mode or frame is None:
            return {"ok": False, "skipped": True, "done": False}
        if self.is_occluded(eff_mode):
            return {"ok": False, "occluded": True, "done": False}

        am = self._avatar_matcher or _resolve_hook("get_default_avatar_matcher", get_default_avatar_matcher)()
        ocr = self._ocr_engine or _resolve_hook("get_default_ocr_engine", get_default_ocr_engine)()
        scan_fn = _resolve_hook("scan_note_frame", scan_note_frame)

        if eff_mode == "settlement":
            res = scan_fn(frame, view_type="edu_end_note_breakdown_result", avatar_matcher=am, ocr_engine=ocr)
        elif eff_mode == "trans_result":
            res = scan_fn(frame, view_type="train_note_trans_result_view", avatar_matcher=am, ocr_engine=ocr)
        elif eff_mode == "detail_enrich":
            res = scan_fn(frame, view_type="train_note_detail_view", avatar_matcher=am, ocr_engine=ocr)
        else:
            return {"ok": False, "skipped": True, "done": False}

        if not res.get("valid"):
            self._streaks.clear()
            self._detail_streaks.clear()
            self._valid_frame_streak = 0
            return {"ok": True, "valid": False, "done": False}

        import note_advisor

        if eff_mode == "detail_enrich":
            det = res.get("detail_note")
            if not isinstance(det, dict):
                self._detail_streaks.clear()
                return {"ok": True, "valid": False, "done": False}
            aid = int(det.get("actor_id") or 0)
            sc = int(det.get("score") or 0)
            rk = int(det.get("rank") or 0)
            pair = (aid, sc)
            if aid <= 0 or rk < 7 or sc < 420:
                self._detail_streaks.clear()
                return {"ok": True, "valid": True, "ignored_low_rank": True, "done": True}
            with self._lock:
                allowed_pairs = set(self._recent_rainbow_pairs)
                can_direct_upsert = self._can_direct_upsert_detail_locked()
                in_settlement = any(v in self._active_views for v in _AUTO_CAPTURE_SETTLEMENT_VIEWS)
            if pair in allowed_pairs:
                # 刚由结果页确认过同 (actor_id, score) 彩卡：首帧即原地补全词条
                clean_det = clean_card_for_store(det)
                up_res = note_advisor.upsert_visual_own_notes(
                    [],
                    detail_updates=[clean_det],
                    only_rank_min=7,
                    pool_file=self.pool_file,
                )
                applied = int(up_res.get("detail_applied") or 0) > 0
                toast_msg = ""
                if applied:
                    self._detail_committed = True
                    toast_msg = self._publish_toast([det], is_detail_enrich=True)
                    if callable(self._on_captured):
                        try:
                            self._on_captured({
                                "mode": eff_mode,
                                "cards": [det],
                                "upsert": up_res,
                                "message": toast_msg,
                                "is_detail_enrich": True,
                            })
                        except Exception:
                            pass
                return {
                    "ok": True,
                    "valid": True,
                    "detail_applied": applied,
                    "upsert": up_res,
                    "message": toast_msg,
                    "done": applied,
                }

            if not can_direct_upsert:
                return {"ok": True, "valid": True, "pair_not_recent": True, "done": False}

            # 玩家在分解/合成出彩后抢先点开了详情弹窗（结果页尚未完成 2 帧确认）：
            # 同样执行连续 >= min_confirm_frames 帧防抖确认后直接收录 + 写入完整背面词条
            dk = (aid, sc, rk)
            self._detail_streaks = {dk: self._detail_streaks.get(dk, 0) + 1}
            if self._detail_streaks[dk] < self.min_confirm_frames:
                return {
                    "ok": True,
                    "valid": True,
                    "detail_applied": False,
                    "direct_upsert_pending": True,
                    "done": False,
                }

            clean_det = clean_card_for_store(det)
            up_res = note_advisor.upsert_visual_own_notes(
                [clean_det],
                detail_updates=[clean_det],
                only_rank_min=7,
                mark_settlement_clean=in_settlement,
                pool_file=self.pool_file,
            )
            added_ids = list(up_res.get("added") or [])
            updated_ids = list(up_res.get("updated") or [])
            applied = bool(up_res.get("ok")) and (
                bool(added_ids) or bool(updated_ids) or int(up_res.get("detail_applied") or 0) > 0
            )
            toast_msg = ""
            if applied:
                now_ts = time.time()
                self._detail_committed = True
                self._committed_pairs.add(pair)
                with self._lock:
                    self._recent_rainbow_pairs.add(pair)
                    self._recent_rainbow_ts = now_ts
                    if in_settlement:
                        self._settlement_clean_done = True
                        self._settlement_pending_resume = False
                is_enrich_only = not bool(added_ids)
                toast_msg = self._publish_toast([det], is_detail_enrich=is_enrich_only)
                if callable(self._on_captured):
                    try:
                        self._on_captured({
                            "mode": eff_mode,
                            "cards": [det],
                            "upsert": up_res,
                            "message": toast_msg,
                            "is_detail_enrich": is_enrich_only,
                        })
                    except Exception:
                        pass
            return {
                "ok": True,
                "valid": True,
                "detail_applied": applied,
                "direct_upserted": bool(added_ids),
                "upsert": up_res,
                "message": toast_msg,
                "done": applied,
            }

        cards = [clean_card_for_store(c) for c in (res.get("cards") or []) if isinstance(c, dict)]
        if not cards:
            self._streaks.clear()
            self._valid_frame_streak = 0
            return {"ok": True, "valid": False, "done": False}

        self._valid_frame_streak += 1
        frame_keys: set[tuple[int, int, int]] = set()
        for c in cards:
            aid = int(c.get("actor_id") or 0)
            sc = int(c.get("score") or 0)
            rk = int(c.get("rank") or 0)
            if aid <= 0 or sc <= 0:
                continue
            k = (aid, sc, rk)
            frame_keys.add(k)
            self._streaks[k] = self._streaks.get(k, 0) + 1
            prev = self._best_cards.get(k)
            # 保留属性/词条更丰富的版本
            prev_rich = (
                len((prev or {}).get("stat_bonuses") or {})
                + len((prev or {}).get("cap_bonuses") or {})
                + len((prev or {}).get("harmony_targets") or {})
                + len((prev or {}).get("special_entries") or [])
                + (1 if (prev or {}).get("position_sticker") else 0)
            )
            cur_rich = (
                len(c.get("stat_bonuses") or {})
                + len(c.get("cap_bonuses") or {})
                + len(c.get("harmony_targets") or {})
                + len(c.get("special_entries") or [])
                + (1 if c.get("position_sticker") else 0)
            )
            if prev is None or cur_rich >= prev_rich:
                self._best_cards[k] = c

        # 未在本帧出现的抖动候选清零连帧计数，严格防翻牌动画残影
        for old_k in list(self._streaks.keys()):
            if old_k not in frame_keys:
                self._streaks.pop(old_k, None)

        confirmed_rainbows: list[dict] = []
        for k, streak in self._streaks.items():
            aid, sc, rk = k
            if streak >= self.min_confirm_frames and rk >= 7 and sc >= 420 and (aid, sc) not in self._committed_pairs:
                cand = self._best_cards.get(k)
                if cand is not None:
                    confirmed_rainbows.append(cand)

        all_cards_stable = bool(frame_keys) and all(
            self._streaks.get(k, 0) >= self.min_confirm_frames for k in frame_keys
        )
        need_settlement_clean = (
            eff_mode == "settlement"
            and all_cards_stable
            and not self._settlement_clean_done
        )

        upsert_res = None
        toast_msg = ""
        if confirmed_rainbows or need_settlement_clean:
            upsert_res = note_advisor.upsert_visual_own_notes(
                confirmed_rainbows,
                only_rank_min=7,
                mark_settlement_clean=need_settlement_clean,
                pool_file=self.pool_file,
            )
            if need_settlement_clean:
                self._settlement_clean_done = True
            if confirmed_rainbows and upsert_res.get("ok"):
                now_ts = time.time()
                for c in confirmed_rainbows:
                    pair = (int(c["actor_id"]), int(c["score"]))
                    self._committed_pairs.add(pair)
                    with self._lock:
                        self._recent_rainbow_pairs.add(pair)
                        self._recent_rainbow_ts = now_ts
                added_ids = list(upsert_res.get("added") or [])
                updated_ids = list(upsert_res.get("updated") or [])
                if added_ids or updated_ids:
                    toast_msg = self._publish_toast(confirmed_rainbows, is_detail_enrich=False)
                    if callable(self._on_captured):
                        try:
                            self._on_captured({
                                "mode": eff_mode,
                                "cards": confirmed_rainbows,
                                "upsert": upsert_res,
                                "message": toast_msg,
                                "is_detail_enrich": False,
                            })
                        except Exception:
                            pass

        # 全部可见卡均已连续 >=2 帧稳态确认后即可提前收工，避免 8s 空转
        return {
            "ok": True,
            "valid": True,
            "cards": cards,
            "confirmed_rainbows": confirmed_rainbows,
            "upsert": upsert_res,
            "message": toast_msg,
            "done": all_cards_stable,
        }

    def _run_capture_window(self, seq: int, mode: str, stop_ev: threading.Event) -> None:
        # 切换窗口（如 settlement → detail_enrich）时上一线程可能正处于收尾释放槽位，短重试 <=2.0s 防误丢
        ok_slot, token = False, None
        slot_deadline = time.monotonic() + 2.0
        while not self._closing and not stop_ev.is_set():
            ok_slot, token = self._acquire_slot(mode)
            if ok_slot:
                break
            if time.monotonic() >= slot_deadline:
                break
            if stop_ev.wait(0.12):
                break
        if not ok_slot:
            with self._lock:
                if self._session_seq == seq:
                    self._mode = ""
            return
        try:
            capture_fn = self._capture_fn
            if capture_fn is None:
                import screen_capture

                capture_fn = screen_capture.capture_game_frame

            # 等待弹窗动画落稳 0.15s 再首拍，兼顾 2s 短停留弹窗与避开缩放动画残影
            if stop_ev.wait(0.15):
                return

            active_elapsed = 0.0
            occluded_elapsed = 0.0
            last_t = time.monotonic()
            while not self._closing and not stop_ev.is_set():
                now_t = time.monotonic()
                dt = max(0.0, now_t - last_t)
                last_t = now_t

                if self.is_occluded(mode):
                    # 顶层活动积分/详情弹窗遮挡期间暂挂抓帧且不消耗有效超时预算（硬上限 45s 防死等）
                    occluded_elapsed += dt
                    if occluded_elapsed >= 45.0:
                        break
                    stop_ev.wait(self.poll_interval_sec)
                    continue

                active_elapsed += dt
                if active_elapsed > self.window_timeout_sec:
                    break

                frame_t0 = time.monotonic()
                try:
                    frame = capture_fn()
                    if frame is not None:
                        out = self.process_frame_once(frame, mode=mode)
                        if out.get("done"):
                            break
                except Exception as exc:
                    try:
                        import storage_io

                        storage_io.log_throttled_error("rainbow_auto_capture.frame", exc)
                    except Exception:
                        pass

                frame_dt = max(0.0, time.monotonic() - frame_t0)
                stop_ev.wait(max(0.05, self.poll_interval_sec - frame_dt))
        finally:
            self._release_slot(token)
            with self._lock:
                if self._session_seq == seq:
                    self._mode = ""


_card_session_key = card_session_key
_clean_card_for_store = clean_card_for_store
_extract_viewport_strip = extract_viewport_strip
_estimate_viewport_scroll_dy_ncc = estimate_viewport_scroll_dy_ncc
_BucketState = BucketState

_BASE_HOOKS = {
    "normalize_game_frame": normalize_game_frame,
    "scan_note_frame": scan_note_frame,
    "extract_viewport_strip": extract_viewport_strip,
    "estimate_viewport_scroll_dy_ncc": estimate_viewport_scroll_dy_ncc,
    "read_real_card_front_stats": read_real_card_front_stats,
    "get_default_avatar_matcher": get_default_avatar_matcher,
    "get_default_ocr_engine": get_default_ocr_engine,
}
