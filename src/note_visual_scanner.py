#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
note_visual_scanner.py — P1-B 纯 Pillow 笔记全三池无感跟拍识别引擎（薄门面 + CLI 入口）

重构第 4 刀分层（严格有向无环 `note_card_parser` → `note_scan_session` → `note_visual_scanner`）：
- `note_card_parser.py`：头像匹配器 `CharacterAvatarMatcher`、单卡正面属性/贴纸解析与 4 类页面解析；
- `note_scan_session.py`：像素光流滚屏追踪、异步 OCR 队列与 `NoteVisualScanSession` 状态机；
- `note_visual_scanner.py`：向后兼容薄门面 re-export（无跨模块私有导入）与 `--live` / `--image` / `--capture` CLI 入口。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from typing import Optional

try:
    from PIL import Image
except Exception:  # pragma: no cover
    Image = None  # type: ignore

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

import profile_store
from local_ocr import LocalOcrEngine, get_default_ocr_engine
from note_card_parser import (
    AVATAR_MATCH_MIN_GAP,
    AVATAR_MATCH_MIN_SCORE,
    BAG_CARD_H_RY,
    BAG_CARD_W_RX,
    BAG_COL_RX,
    BAG_DEFAULT_ROW_RYS,
    BAG_FULL_ROW_RY_MAX,
    BAG_FULL_ROW_RY_MIN,
    CARD_AVATARS_DIR,
    CHAR_DB_FILE,
    CLOSED_POSITION_ZONE_VOCAB,
    CharacterAvatarMatcher,
    DETAIL_AVATAR_BOX_R,
    DETAIL_PANEL_BOX_R,
    DETAIL_SCORE_BOX_R,
    FORMATION_BORROW_DEFAULT_ROW_RYS,
    FORMATION_BORROW_H_RY,
    FORMATION_BORROW_W_RX,
    FORMATION_BORROW_X0_RX,
    FORMATION_OWN_CARD_H_RY,
    FORMATION_OWN_CARD_W_RX,
    FORMATION_OWN_COL_RX,
    FORMATION_OWN_DEFAULT_ROW_RYS,
    FORMATION_RIGHT_LIST_RX,
    FORMATION_RIGHT_LIST_RY,
    FORMATION_RIGHT_MIN_X1920,
    FORMATION_TAB_PILLS,
    FORMATION_TAB_PILLS_1080_RIGHT,
    FRIEND_DEFAULT_ROW_RYS,
    FRIEND_ROW_H_RY,
    FRIEND_ROW_W_RX,
    FRIEND_ROW_X0_RX,
    HEADS_DIR,
    INHERIT_RULES_FILE,
    LOW_SCORE_CUTOFF,
    MIN_KEEP_RANK,
    POS_LETTER_BITMAPS_8X10,
    POSITION_ZONE_ALIASES,
    REAL_BAG_BOX_W_1080,
    REAL_FORM_BORROW_BOX_W_1080,
    REAL_FORM_OWN_BOX_W_1080,
    REAL_HIST_MATCH_MIN_GAP,
    REAL_HIST_MATCH_MIN_SCORE,
    STAT_COLOR_PROTOTYPES,
    STAT_NAME_TO_ID,
    STAT_NAMES,
    ZONE_COLOR_PROTOTYPES,
    calibrate_rank_from_score,
    classify_note_border_rank,
    classify_position_zone_sticker,
    classify_stat_badge_color,
    detect_card_borrowed_gray,
    detect_card_stat_badges,
    detect_formation_tab,
    detect_real_stat_box_rows,
    detect_three_line_stat_boxes,
    extract_hsv_color_hist,
    get_default_avatar_matcher,
    has_real_friend_badge,
    normalize_position_zone_sticker,
    note_ui_scale,
    parse_detail_entry_lines,
    parse_real_stat_box_line,
    read_real_card_front_stats,
    read_real_card_pos_sticker,
    read_real_card_scenario_sticker,
    read_score_number,
    resolve_real_note_rank,
    scan_edu_end_note_breakdown_frame,
    scan_formation_select_frame,
    scan_friend_list_frame,
    scan_note_bag_frame,
    scan_note_detail_frame,
    scan_note_frame,
    scan_note_trans_result_frame,
)
from note_scan_session import (
    BucketState,
    HighSpeedNoteScanPipeline,
    NoteVisualScanSession as _BaseNoteVisualScanSession,
    RainbowNoteAutoCaptureController,
    card_session_key,
    clean_card_for_store,
    estimate_viewport_scroll_dy_ncc,
    extract_viewport_strip,
    format_rainbow_capture_toast,
    scan_single_note_image_and_commit as _base_scan_single_note_image_and_commit,
)
from screen_capture import WindowCaptureSession, capture_game_frame, normalize_game_frame

_REPO_ROOT_DEFAULT_NOTE_POOL = os.path.normcase(
    os.path.abspath(os.path.join(os.path.dirname(SCRIPT_DIR), "data", "note_pool.json"))
)


def _resolve_note_pool_path(pool_file: Optional[str] = None, *, ensure_parent: bool = False) -> str:
    """动态解析笔记池路径：显式参数 > 单测 monkeypatch 常量 > profile_store 当前账号路径。"""
    if pool_file:
        return str(pool_file)
    na_mod = sys.modules.get("note_advisor")
    if na_mod is not None:
        patched = getattr(na_mod, "NOTE_POOL_CACHE_FILE", None)
        if patched and os.path.normcase(os.path.abspath(str(patched))) != _REPO_ROOT_DEFAULT_NOTE_POOL:
            return str(patched)
    return profile_store.get_note_pool_path(ensure_parent=ensure_parent)


class NoteVisualScanSession(_BaseNoteVisualScanSession):
    """薄门面包装：未显式传入 pool_file 时，提交瞬间按当前激活账号动态解析 note_pool.json。"""

    def commit_to_pool(
        self,
        *,
        pool_file: Optional[str] = None,
        sweep_date: Optional[str] = None,
        buckets=None,
    ) -> dict:
        eff_pool_file = _resolve_note_pool_path(pool_file, ensure_parent=True)
        return super().commit_to_pool(
            pool_file=eff_pool_file,
            sweep_date=sweep_date,
            buckets=buckets,
        )


def scan_single_note_image_and_commit(
    img,
    *,
    view_type: str = "auto",
    cur_main_actor_id: Optional[int] = None,
    known_friends=None,
    authoritative_sweep: Optional[bool] = None,
    commit: bool = True,
    pool_file: Optional[str] = None,
    sweep_date: Optional[str] = None,
    ocr_engine: Optional[LocalOcrEngine] = None,
    avatar_matcher: Optional[CharacterAvatarMatcher] = None,
) -> dict:
    """单帧快捷识别与入库入口（动态按当前激活账号解析 note_pool.json）。"""
    eff_pool_file = _resolve_note_pool_path(pool_file, ensure_parent=bool(commit)) if commit else pool_file
    return _base_scan_single_note_image_and_commit(
        img,
        view_type=view_type,
        cur_main_actor_id=cur_main_actor_id,
        known_friends=known_friends,
        authoritative_sweep=authoritative_sweep,
        commit=commit,
        pool_file=eff_pool_file,
        sweep_date=sweep_date,
        ocr_engine=ocr_engine,
        avatar_matcher=avatar_matcher,
    )

# ── 向后兼容本地私有别名（零跨模块私有导入，供既有单测通过 note_visual_scanner._xxx 访问） ──
_note_ui_scale = note_ui_scale
_POS_LETTER_BITMAPS_8X10 = POS_LETTER_BITMAPS_8X10
_extract_hsv_color_hist = extract_hsv_color_hist
_detect_real_stat_box_rows = detect_real_stat_box_rows
_has_real_friend_badge = has_real_friend_badge
_card_session_key = card_session_key
_clean_card_for_store = clean_card_for_store
_extract_viewport_strip = extract_viewport_strip
_estimate_viewport_scroll_dy_ncc = estimate_viewport_scroll_dy_ncc
_BucketState = BucketState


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
    pipeline_metrics: Optional[dict] = None,
) -> dict:
    snap = sess.status_snapshot()
    tc = snap.get("tier_counts") or {}
    pm = pipeline_metrics or {}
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
        "continuity_gap_short": str(snap.get("continuity_gap_short") or ""),
        "mixed_order_detected": bool(snap.get("mixed_order_detected")),
        "scroll_speed_warn": bool(pm.get("scroll_speed_warn")),
        "draining_queue": bool(pm.get("draining_queue")),
        "pending_frames": int(pm.get("pending_frames") or 0),
        "three_lights": snap.get("three_lights") or {},
    }


def run_live_note_scan_cli(
    *,
    view_type: str = "auto",
    interval_sec: float = 0.045,
    max_duration_sec: float = 150.0,
    commit: bool = True,
    use_overlay: bool = True,
    pool_file: Optional[str] = None,
    cur_main_actor_id: Optional[int] = None,
) -> dict:
    """
    Linux/跨平台 CLI 高频连续跟拍入口（20+ FPS 异步关键帧采集 + 光流接力，默认只录 7阶彩 + 6阶红，露金卡自动完工）：
    - 实时发布状态至 hud_badges，常驻 HUD 在跑时自动于游戏顶部浮出穿透进度条；
    - Linux 未开常驻 HUD 且有 GTK3 桌面环境时，自动拉起 1 枚轻量独立穿透胶囊跟窗提示，完工 2.4 秒后零残影退出。
    """
    import signal
    import threading
    import hud_badges
    import note_advisor

    known_friends: list[str] = []
    try:
        eff_read_pool = _resolve_note_pool_path(pool_file, ensure_parent=False)
        pool = note_advisor.load_note_pool(eff_read_pool)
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
    cap_interval = max(0.025, min(0.50, float(interval_sec or 0.045)))
    stop_evt = threading.Event()
    result_box: dict = {"ok": False, "auto_stopped": False, "merge": None}

    print("📷 已开启笔记高速跟拍（20+ FPS 异步关键帧，只录彩+红，新手首屏顺手收金卡）")
    print("👉 请切回游戏打开「笔记背包」或「选笔记三栏」，先点【品质排序(降序)】，顺滑往下滚到露出 5 阶金卡即自动完工（随时 Ctrl+C 停止并保存）")

    hud_badges.publish_live_scan_hud_state(
        _build_cli_hud_payload(
            sess,
            active=True,
            phase_state="scanning",
            phase_hint="请切回游戏点【品质排序(降序)】顺滑下滑至露金卡自动停",
        )
    )

    def _format_cli_line(pm: Optional[dict] = None) -> str:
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
        pm = pm or {}
        if snap.get("mixed_order_detected"):
            st_txt = "⚠️ 请先点【品质排序(降序)】再滑"
        elif snap.get("continuity_broken"):
            gs = str(snap.get("continuity_gap_short") or "")
            st_txt = f"⚠️ 滑太快！回滚到 {gs} 接上" if gs else "⚠️ 滑太快漏行！请往回微滚半行接上"
        elif pm.get("scroll_speed_warn"):
            st_txt = "⚡ 滑得略快，稍放缓一点～"
        elif rb + rd + gd == 0:
            st_txt = "等待切回游戏笔记页…"
        else:
            st_txt = "✓衔接正常（露金卡自动停）"
        fps_s = f" {pm.get('capture_fps', 0):.0f}fps" if pm.get("capture_fps") else ""
        return f"\r[跟拍] {tier_s} | {' '.join(lparts)} | 帧:{snap['frames_processed']}{fps_s} | {st_txt}   "

    def _should_auto_stop(s: NoteVisualScanSession) -> tuple[bool, str]:
        if (
            s.active_view == "train_note_main_view_v2"
            and s.is_bucket_authoritative("own")
            and len(s.buckets["own"].cards) >= 1
        ):
            own_bs = s.buckets["own"]
            return True, ("cutoff" if getattr(own_bs, "gold_boundary_seen", False) else "bottom")
        if (
            s.active_view == "formation_train_note_select_view"
            and all(s.is_bucket_authoritative(b) for b in ("own", "friend", "guild"))
        ):
            all_cut = all(getattr(s.buckets[b], "gold_boundary_seen", False) for b in ("own", "friend", "guild"))
            return True, ("cutoff" if all_cut else "bottom")
        return False, ""

    def _scan_loop() -> None:
        last_pub = time.monotonic()
        last_line = ""

        with WindowCaptureSession() as cap_sess:
            def _capture_one():
                return cap_sess.capture()

            pipeline = HighSpeedNoteScanPipeline(
                sess,
                _capture_one,
                view_type=view_type,
                capture_interval_sec=cap_interval,
                max_duration_sec=max_duration_sec,
                should_auto_stop=_should_auto_stop,
            )

            def _on_frame(feed: dict) -> None:
                nonlocal last_pub
                now_t = time.monotonic()
                pm = pipeline.get_metrics()
                now_warn = bool(sess.continuity_broken or sess.mixed_order_detected)
                need_pub = (now_t - last_pub) >= 0.8 or bool(pm.get("scroll_speed_warn"))
                if feed.get("changed") or now_warn or need_pub:
                    ph = "warn" if now_warn else "scanning"
                    hud_badges.publish_live_scan_hud_state(
                        _build_cli_hud_payload(sess, active=True, phase_state=ph, phase_hint="", pipeline_metrics=pm)
                    )
                    last_pub = now_t

            def _on_err(msg: str) -> None:
                nonlocal last_pub
                now_t = time.monotonic()
                if (now_t - last_pub) >= 1.2:
                    hud_badges.publish_live_scan_hud_state(
                        _build_cli_hud_payload(sess, active=True, phase_state="waiting", phase_hint=msg)
                    )
                    last_pub = now_t

            pipeline.on_frame_result = _on_frame
            pipeline.on_capture_error = _on_err
            pipeline.start()

            while not stop_evt.is_set() and not pipeline._done_evt.is_set():
                pm = pipeline.get_metrics()
                ln = _format_cli_line(pm)
                if ln != last_line:
                    sys.stdout.write(ln)
                    sys.stdout.flush()
                    last_line = ln
                stop_evt.wait(0.12)

            auto_stopped, _stop_reason = pipeline.stop_and_drain(drain=True, timeout=3.0)

        sys.stdout.write("\n")
        sys.stdout.flush()
        has_data = any(len(b.cards) > 0 for b in sess.buckets.values()) or bool(sess.detail_updates)
        if has_data:
            hud_badges.publish_live_scan_hud_state(
                _build_cli_hud_payload(sess, active=True, phase_state="committing", phase_hint="正在整理并保存入库…")
            )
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
