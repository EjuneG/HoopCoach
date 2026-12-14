#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
第 2 刀（P1 工程加固）专项单测（100% 纯公开单测，零私有依赖）：
1. 双轨跟拍互斥协调（`storage_io.LIVE_SCAN_COORDINATOR`、`win_launcher` vs `dashboard_server`）；
2. `dashboard_server` 并发 `start_*_live_scan` 防双开竞态 & `_finalize_*` 持租约保护 `commit_to_pool`；
3. `win_launcher._on_close()` 有序收口（关闭 session / monitor tailer / 短超时 join 后台线程）；
4. `local_ocr` 单例线程安全、`_PersistentWinRtOcrWorker.close()` `atexit.unregister` 与防阻塞、`_nick_ocr_cache` OrderedDict LRU 淘汰；
5. `screen_capture` Windows HWND 缓存命中、失效回退与 TTL 过期重枚举；
6. `note_visual_scanner` / `equip_visual_scanner` `feed_image()` 原始帧缩略签名去重短路跳过 `normalize_game_frame()` 且不误吞真实变化帧；
7. 活跃热路径彻底解耦冻结模块（`decision_bridge`/`note_auto_scanner`）与缺失运行态配置冷启动兜底。
"""

from __future__ import annotations

import ast
import collections
import ctypes
import os
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(ROOT_DIR, "src")
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

import dashboard_server as ds  # noqa: E402
import equip_visual_scanner as evs  # noqa: E402
import live_coach as lc  # noqa: E402
import local_ocr  # noqa: E402
import note_advisor as na  # noqa: E402
import note_visual_scanner as nvs  # noqa: E402
import screen_capture  # noqa: E402
import storage_io  # noqa: E402
import win_launcher  # noqa: E402

try:
    from PIL import Image, ImageDraw
except Exception:  # pragma: no cover
    Image = None  # type: ignore
    ImageDraw = None  # type: ignore


class _FakeVar:
    def __init__(self) -> None:
        self.value = ""

    def set(self, v) -> None:
        self.value = str(v)

    def get(self) -> str:
        return self.value


class TestLiveScanCoordinatorAndConcurrency(unittest.TestCase):
    def setUp(self) -> None:
        storage_io.LIVE_SCAN_COORDINATOR.reset()

    def tearDown(self) -> None:
        storage_io.LIVE_SCAN_COORDINATOR.reset()

    def test_coordinator_mutual_exclusion_and_token_guarded_release(self):
        ok1, tok1, holder1 = storage_io.acquire_live_scan_slot("win_launcher", "equip", label="桌面端器材跟拍")
        self.assertTrue(ok1)
        self.assertIsNotNone(tok1)
        self.assertIsNone(holder1)

        ok2, tok2, holder2 = storage_io.acquire_live_scan_slot("dashboard", "note", label="作战室笔记跟拍")
        self.assertFalse(ok2)
        self.assertIsNone(tok2)
        self.assertIsNotNone(holder2)
        self.assertEqual(holder2["owner"], "win_launcher")

        # 错误 token 不得释放他人持有的槽位
        self.assertFalse(storage_io.release_live_scan_slot("wrong-token"))
        self.assertIsNotNone(storage_io.get_active_live_scan_slot())

        # 正确 token 正常释放
        self.assertTrue(storage_io.release_live_scan_slot(tok1))
        self.assertIsNone(storage_io.get_active_live_scan_slot())

    def test_dual_track_exclusion_dashboard_vs_win_launcher(self):
        # 1) 桌面端先持有槽位 -> 作战室启动器材/笔记跟拍均返回友好冲突提示且不拉起线程
        ok_slot, win_tok, _ = storage_io.acquire_live_scan_slot("win_launcher", "equip", label="桌面端器材库自动跟拍")
        self.assertTrue(ok_slot)
        eng = ds.DashboardEngine()
        try:
            res_eq = eng.start_equip_live_scan()
            self.assertFalse(res_eq.get("ok"))
            self.assertTrue(res_eq.get("conflict"))
            self.assertIn("桌面端器材库自动跟拍", res_eq.get("error", ""))
            self.assertFalse(eng._equip_live_scan.get("active"))

            res_nt = eng.start_note_live_scan()
            self.assertFalse(res_nt.get("ok"))
            self.assertTrue(res_nt.get("conflict"))
            self.assertFalse(eng._note_live_scan.get("active"))
        finally:
            storage_io.release_live_scan_slot(win_tok)

        # 2) 作战室持有槽位 -> win_launcher 自动跟拍被拦截，绝不并发拉起第二套线程
        ok_d, dash_tok, _ = storage_io.acquire_live_scan_slot("dashboard", "note", label="作战室笔记跟拍")
        self.assertTrue(ok_d)
        try:
            app = object.__new__(win_launcher.LQSNCoachDesktopApp)
            app._closing = False
            app._equip_scan_active = False
            app._equip_scan_stop = threading.Event()
            app._equip_scan_thread = None
            app._note_scan_active = False
            app._note_scan_stop = threading.Event()
            app._note_scan_thread = None
            app._support_scan_active = False
            app._support_scan_stop = threading.Event()
            app._support_scan_thread = None
            app.var_scan_status = _FakeVar()

            app._start_equip_visual_follow()
            app._start_note_visual_follow("train_note_main_view_v2")
            app._start_support_select_follow()

            self.assertFalse(app._equip_scan_active)
            self.assertIsNone(app._equip_scan_thread)
            self.assertFalse(app._note_scan_active)
            self.assertIsNone(app._note_scan_thread)
            self.assertFalse(app._support_scan_active)
            self.assertIsNone(app._support_scan_thread)
            self.assertIn("避免重复抓屏", app.var_scan_status.get())
        finally:
            storage_io.release_live_scan_slot(dash_tok)

    def test_concurrent_start_equip_live_scan_spawns_only_one_session(self):
        eng = ds.DashboardEngine()
        created_sessions: list[object] = []
        created_lock = threading.Lock()

        class _FakeEquipSession:
            def __init__(self, *_args, **_kwargs) -> None:
                with created_lock:
                    created_sessions.append(self)
                self.ssr_cards = {}
                self.detail_updates = {}
                self.reached_sr_boundary = False
                self.single_screen_complete = False
                self.frames_processed = 0
                self.frames_skipped = 0

            def feed_image(self, _img):
                return {"processed": True, "changed": False, "valid": False}

            def status_snapshot(self):
                return {
                    "frames_processed": 0,
                    "frames_skipped": 0,
                    "ssr_count": 0,
                    "detail_count": 0,
                    "reached_sr_boundary": False,
                    "single_screen_complete": False,
                    "authoritative_sweep": False,
                    "ssr_ids": [],
                }

            def commit_to_pool(self):
                return {"ok": True}

        barrier = threading.Barrier(6)
        results: list[dict] = []
        res_lock = threading.Lock()

        def _caller() -> None:
            barrier.wait()
            r = eng.start_equip_live_scan(interval_sec=0.1)
            with res_lock:
                results.append(r)

        with mock.patch.object(evs, "EquipVisualScanSession", _FakeEquipSession), mock.patch.object(
            screen_capture, "capture_game_frame", return_value=None
        ), mock.patch.object(eng, "_publish_hud_live_scan", return_value=None):
            threads = [threading.Thread(target=_caller) for _ in range(6)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=10.0)

            try:
                self.assertEqual(len(results), 6)
                self.assertTrue(all(r.get("ok") and r.get("active") for r in results))
                self.assertEqual(len(created_sessions), 1, "并发 start_equip_live_scan 不得双开会话")
            finally:
                eng.stop_equip_live_scan(commit=False)

        self.assertIsNone(storage_io.get_active_live_scan_slot())

    def test_finalize_holds_lease_during_commit_preventing_overlapping_scan(self):
        eng = ds.DashboardEngine()
        commit_entered = threading.Event()
        release_commit = threading.Event()
        commit_calls = 0

        class _SlowCommitEquipSession:
            def __init__(self, *_args, **_kwargs) -> None:
                self.ssr_cards = {11004: {"cfg_id": 11004, "name": "支援口哨", "level": 50}}
                self.detail_updates = {}
                self.reached_sr_boundary = False
                self.single_screen_complete = False
                self.frames_processed = 1
                self.frames_skipped = 0

            def feed_image(self, _img):
                return {"processed": True, "changed": False, "valid": True}

            def status_snapshot(self):
                return {
                    "frames_processed": 1,
                    "frames_skipped": 0,
                    "ssr_count": 1,
                    "detail_count": 0,
                    "reached_sr_boundary": False,
                    "single_screen_complete": False,
                    "authoritative_sweep": False,
                    "ssr_ids": [11004],
                }

            def commit_to_pool(self):
                nonlocal commit_calls
                commit_calls += 1
                commit_entered.set()
                release_commit.wait(timeout=5.0)
                return {"ok": True, "added": 1}

        with mock.patch.object(evs, "EquipVisualScanSession", _SlowCommitEquipSession), mock.patch.object(
            screen_capture, "capture_game_frame", return_value=None
        ), mock.patch.object(eng, "_publish_hud_live_scan", return_value=None), mock.patch.object(
            ds, "export_static_snapshot", return_value=None
        ), mock.patch.object(eng, "_trigger_cloud_push_background", return_value=None):
            r_start = eng.start_equip_live_scan(interval_sec=0.1)
            self.assertTrue(r_start.get("ok"))

            stop_done = threading.Event()
            stop_result: dict = {}

            def _stopper() -> None:
                res = eng.stop_equip_live_scan(commit=True)
                stop_result.update(res)
                stop_done.set()

            st_thread = threading.Thread(target=_stopper)
            st_thread.start()
            self.assertTrue(commit_entered.wait(timeout=5.0))

            # commit_to_pool 仍在执行期间，跨模块协调器槽位仍被持有，禁止另一端抢跑！
            ok_other, _, holder = storage_io.acquire_live_scan_slot("win_launcher", "equip")
            self.assertFalse(ok_other)
            self.assertEqual(holder["owner"], "dashboard")

            # commit_to_pool 仍在执行期间，状态查询必须保持 active=True & finalizing=True 防止前端抢跑拉旧池
            mid_status = eng.get_equip_live_scan_status()
            self.assertTrue(mid_status.get("active"))
            self.assertTrue(mid_status.get("finalizing"))
            self.assertEqual(mid_status.get("phase_state"), "committing")

            prev_pools_rev = eng.get_sync_meta()["pools_rev"]
            release_commit.set()
            st_thread.join(timeout=5.0)
            self.assertTrue(stop_done.is_set())
            self.assertEqual(commit_calls, 1)
            self.assertTrue(stop_result.get("committed"))
            self.assertFalse(stop_result.get("active"))
            self.assertFalse(stop_result.get("finalizing"))
            self.assertGreater(stop_result.get("sync_meta", {}).get("pools_rev", 0), prev_pools_rev)
            self.assertIsNone(storage_io.get_active_live_scan_slot())

    def test_note_live_scan_finalize_bumps_pools_rev_and_guards_finalizing_state(self):
        eng = ds.DashboardEngine()
        commit_entered = threading.Event()
        release_commit = threading.Event()
        commit_calls = 0

        class _FakeBucket:
            def __init__(self, cards: dict) -> None:
                self.cards = cards
                self.committed = False

        class _SlowCommitNoteSession:
            def __init__(self, *_args, **_kwargs) -> None:
                self.active_view = "formation_train_note_select_view"
                self.min_rank = 7
                self.detail_updates = []
                self.buckets = {
                    "own": _FakeBucket({}),
                    "friend": _FakeBucket({"k1": {"actor_id": 1010, "actor_name": "早濑", "rank": 7, "score": 699, "friend": "测试好友"}}),
                    "guild": _FakeBucket({}),
                }

            def feed_image(self, _img, **_kwargs):
                return {"valid": True, "changed": False}

            def is_bucket_authoritative(self, _bucket: str) -> bool:
                return False

            def status_snapshot(self):
                return {
                    "active_view": self.active_view,
                    "active_tab": "friend",
                    "frames_processed": 3,
                    "counts": {"own": 0, "friend": 1, "guild": 0},
                    "tier_counts": {"rainbow": 1, "red": 0, "gold": 0, "other": 0},
                    "rainbow_count": 1,
                    "red_count": 0,
                    "gold_count": 0,
                    "detail_updates_count": 0,
                    "three_lights": {},
                }

            def snapshot_bucket_cards(self, bname: str):
                return list(self.buckets[bname].cards.values())

            def commit_to_pool(self, **_kwargs):
                nonlocal commit_calls
                commit_calls += 1
                commit_entered.set()
                release_commit.wait(timeout=5.0)
                return {"ok": True, "buckets": {"friend": {"ok": True, "added": 1}}}

            def close(self) -> None:
                pass

        with mock.patch.object(nvs, "NoteVisualScanSession", _SlowCommitNoteSession), mock.patch.object(
            screen_capture, "capture_game_frame", return_value=None
        ), mock.patch.object(eng, "_publish_hud_live_scan", return_value=None), mock.patch.object(
            ds, "export_static_snapshot", return_value=None
        ), mock.patch.object(eng, "_trigger_cloud_push_background", return_value=None):
            prev_pools_rev = eng.get_sync_meta()["pools_rev"]
            r_start = eng.start_note_live_scan(interval_sec=0.1, min_rank=7)
            self.assertTrue(r_start.get("ok"))

            stop_done = threading.Event()
            stop_result: dict = {}

            def _stopper() -> None:
                res = eng.stop_note_live_scan(commit=True)
                stop_result.update(res)
                stop_done.set()

            st_thread = threading.Thread(target=_stopper)
            st_thread.start()
            self.assertTrue(commit_entered.wait(timeout=5.0))

            # 异步 OCR/落盘收尾期间状态必须保持 active=True & finalizing=True
            mid_status = eng.get_note_live_scan_status()
            self.assertTrue(mid_status.get("active"))
            self.assertTrue(mid_status.get("finalizing"))
            self.assertEqual(mid_status.get("phase_state"), "committing")

            release_commit.set()
            st_thread.join(timeout=5.0)
            self.assertTrue(stop_done.is_set())
            self.assertEqual(commit_calls, 1)
            self.assertTrue(stop_result.get("committed"))
            self.assertFalse(stop_result.get("active"))
            self.assertFalse(stop_result.get("finalizing"))
            self.assertGreater(stop_result.get("sync_meta", {}).get("pools_rev", 0), prev_pools_rev)
            self.assertIsNone(storage_io.get_active_live_scan_slot())

    def test_dashboard_frontend_note_scan_refreshes_planner_contract(self):
        with open(os.path.join(ROOT_DIR, "dashboard", "js", "api.js"), "r", encoding="utf-8") as f:
            api_src = f.read()
        with open(os.path.join(ROOT_DIR, "dashboard", "js", "view_planner.js"), "r", encoding="utf-8") as f:
            planner_src = f.read()
        with open(os.path.join(ROOT_DIR, "dashboard", "js", "view_box.js"), "r", encoding="utf-8") as f:
            box_src = f.read()

        # loadCoreData 需自动感知 box 池变化并支持显式 refreshPlanner 强刷配对器
        self.assertIn("_computeBoxPoolFingerprint", api_src)
        self.assertIn("forceReloadPlanner: shouldRefreshPlanner", api_src)
        self.assertIn("ensurePlannerReady(forceReloadPlanner)", planner_src)

        # 跟拍收尾须检查 finalizing 避免抢跑读旧缓存，并具备请求序号防晚到轮询覆盖
        self.assertIn("_noteLivePollSeq", box_src)
        self.assertIn("Boolean(data && data.ok && (data.active || data.finalizing))", box_src)
        self.assertIn("Boolean(data.active || data.finalizing)", box_src)
        # 所有笔记/器材变更入口统一通过 loadCoreData({ refreshPlanner: true }) 刷新上方开局配对器
        self.assertGreaterEqual(box_src.count("loadCoreData({ refreshPlanner: true"), 10)

    def test_win_launcher_on_close_cleans_sessions_tailer_and_threads(self):
        app = object.__new__(win_launcher.LQSNCoachDesktopApp)
        app._closing = False
        app._live_scan_poll_job = None
        app._equip_scan_stop = threading.Event()
        app._note_scan_stop = threading.Event()
        app._support_scan_stop = threading.Event()

        worker_exited = threading.Event()

        def _bg() -> None:
            app._note_scan_stop.wait(timeout=5.0)
            worker_exited.set()

        bg_t = threading.Thread(target=_bg, daemon=True)
        bg_t.start()
        app._equip_scan_thread = None
        app._note_scan_thread = bg_t
        app._support_scan_thread = None

        closed_flags: list[str] = []

        class _Closable:
            def __init__(self, tag: str) -> None:
                self.tag = tag

            def close(self) -> None:
                closed_flags.append(self.tag)

            def close_cleanly(self, quit_main_loop: bool = False) -> None:
                closed_flags.append(self.tag)

            def close_live_scans(self, commit: bool = False) -> None:
                closed_flags.append(self.tag)

            def shutdown(self) -> None:
                closed_flags.append(f"{self.tag}:shutdown")

            def server_close(self) -> None:
                closed_flags.append(f"{self.tag}:server_close")

            def destroy(self) -> None:
                closed_flags.append(self.tag)

        app._note_scan_session = _Closable("note_session")
        app._equip_scan_session = _Closable("equip_session")
        app._support_scan_session = None
        app._dashboard_engine = _Closable("dash_engine")
        app._dashboard_monitor = _Closable("dash_monitor")
        app.hud = _Closable("hud")
        app.mirror = _Closable("mirror")
        app._dashboard_srv = _Closable("dash_srv")
        app.root = _Closable("root")

        app._on_close()
        self.assertTrue(worker_exited.is_set())
        self.assertFalse(bg_t.is_alive())
        self.assertIsNone(app._note_scan_session)
        for tag in ("dash_engine", "note_session", "equip_session", "dash_monitor", "hud", "mirror", "dash_srv:shutdown", "dash_srv:server_close", "root"):
            self.assertIn(tag, closed_flags)


class TestLocalOcrHardening(unittest.TestCase):
    def test_get_default_ocr_engine_thread_safe_singleton(self):
        orig = local_ocr._DEFAULT_OCR_ENGINE
        try:
            local_ocr._DEFAULT_OCR_ENGINE = None
            barrier = threading.Barrier(10)
            instances: list[int] = []
            inst_lock = threading.Lock()

            def _get() -> None:
                barrier.wait()
                eng = local_ocr.get_default_ocr_engine()
                with inst_lock:
                    instances.append(id(eng))

            threads = [threading.Thread(target=_get) for _ in range(10)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=5.0)
            self.assertEqual(len(set(instances)), 1)
        finally:
            local_ocr._DEFAULT_OCR_ENGINE = orig

    def test_persistent_winrt_worker_close_unregisters_atexit_and_never_blocks(self):
        w = local_ocr._PersistentWinRtOcrWorker()
        killed = threading.Event()

        class _FakeProc:
            stdin = None
            stdout = None
            stderr = None

            def kill(self) -> None:
                killed.set()

            def wait(self, timeout=None) -> int:
                return 0

        w._proc = _FakeProc()
        # 模拟另一线程正持有 worker._lock 阻塞在 readline()，close() 不应永久卡死且应强杀子进程
        w._lock.acquire()
        try:
            with mock.patch.object(local_ocr.atexit, "unregister") as mock_unreg:
                t0 = time.monotonic()
                w.close()
                dt = time.monotonic() - t0
                mock_unreg.assert_called_once_with(w.close)
            self.assertTrue(killed.is_set())
            self.assertLess(dt, 1.5)
        finally:
            w._lock.release()

    def test_nick_ocr_cache_is_ordered_dict_lru_eviction(self):
        eng = local_ocr.LocalOcrEngine(use_persistent_winrt=False)
        self.assertIsInstance(eng._nick_ocr_cache, collections.OrderedDict)
        eng._nick_cache_max_size = 3

        call_count = 0

        def _fake_rec(_img, **_kw):
            nonlocal call_count
            call_count += 1
            return {"ok": True, "text": f"玩家{call_count}", "lines": [], "confidence": 0.9, "backend": "rapidocr", "error": ""}

        with mock.patch.object(eng, "recognize_text", side_effect=_fake_rec):
            # 依次写入 fp1, fp2, fp3
            for fp in ("v_nick_1", "v_nick_2", "v_nick_3"):
                with mock.patch.object(local_ocr, "compute_nickname_strip_fingerprint", return_value=fp):
                    eng.recognize_nickname(object())
            self.assertEqual(list(eng._nick_ocr_cache.keys()), ["v_nick_1", "v_nick_2", "v_nick_3"])

            # 再次命中 fp1 -> LRU 顺序更新为 [fp2, fp3, fp1]，不触发 recognize_text
            before = call_count
            with mock.patch.object(local_ocr, "compute_nickname_strip_fingerprint", return_value="v_nick_1"):
                eng.recognize_nickname(object())
            self.assertEqual(call_count, before)
            self.assertEqual(list(eng._nick_ocr_cache.keys()), ["v_nick_2", "v_nick_3", "v_nick_1"])

            # 写入第 4 个 fp4 -> 仅淘汰最久未用的 fp2（绝不清仓整表）
            with mock.patch.object(local_ocr, "compute_nickname_strip_fingerprint", return_value="v_nick_4"):
                eng.recognize_nickname(object())
            self.assertEqual(list(eng._nick_ocr_cache.keys()), ["v_nick_3", "v_nick_1", "v_nick_4"])


class TestScreenCaptureHwndCache(unittest.TestCase):
    def tearDown(self) -> None:
        screen_capture.invalidate_windows_hwnd_cache()

    def test_windows_hwnd_cache_hit_and_invalidation_fallback(self):
        screen_capture.invalidate_windows_hwnd_cache()

        class _FakeRect(ctypes.Structure):
            _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long), ("right", ctypes.c_long), ("bottom", ctypes.c_long)]

        class _FakeUser32:
            def __init__(self) -> None:
                self.enum_calls = 0
                self.valid_hwnds = {1001}
                self.current_hwnd = 1001

            def IsWindow(self, hwnd: int) -> int:
                return 1 if hwnd in self.valid_hwnds else 0

            def IsWindowVisible(self, hwnd: int) -> int:
                return 1 if hwnd in self.valid_hwnds else 0

            def IsIconic(self, _hwnd: int) -> int:
                return 0

            def GetWindowThreadProcessId(self, _hwnd: int, pid_ref) -> int:
                pid_ref._obj.value = os.getpid() + 1234
                return 1

            def GetWindowTextLengthW(self, _hwnd: int) -> int:
                return len("篮球少女")

            def GetWindowTextW(self, _hwnd: int, buf, _n: int) -> int:
                buf.value = "篮球少女"
                return len("篮球少女")

            def GetClientRect(self, _hwnd: int, rect_ref) -> int:
                rect_ref._obj.left = 0
                rect_ref._obj.top = 0
                rect_ref._obj.right = 1920
                rect_ref._obj.bottom = 1080
                return 1

            def EnumWindows(self, cb, _lparam: int) -> int:
                self.enum_calls += 1
                cb(self.current_hwnd, 0)
                return 1

        fake_u32 = _FakeUser32()
        fake_windll = types.SimpleNamespace(user32=fake_u32)
        fake_wintypes = types.SimpleNamespace(RECT=_FakeRect)

        def _fake_winfunctype(*_args):
            def _dec(fn):
                return fn
            return _dec

        with mock.patch.object(screen_capture, "IS_WINDOWS", True), mock.patch.object(
            ctypes, "windll", fake_windll, create=True
        ), mock.patch.object(ctypes, "wintypes", fake_wintypes, create=True), mock.patch.object(
            ctypes, "WINFUNCTYPE", _fake_winfunctype, create=True
        ):
            # 1) 首次查找触发 EnumWindows 并写入缓存
            h1 = screen_capture._find_windows_game_hwnd(use_cache=True, cache_ttl_sec=5.0)
            self.assertEqual(h1, 1001)
            self.assertEqual(fake_u32.enum_calls, 1)

            # 2) TTL 内且窗口仍有效 -> 直接命中缓存，不再触发 EnumWindows
            h2 = screen_capture._find_windows_game_hwnd(use_cache=True, cache_ttl_sec=5.0)
            self.assertEqual(h2, 1001)
            self.assertEqual(fake_u32.enum_calls, 1)

            # 3) 窗口关闭失效 -> 自动失效缓存并回退 EnumWindows 找到新句柄
            fake_u32.valid_hwnds = {2002}
            fake_u32.current_hwnd = 2002
            h3 = screen_capture._find_windows_game_hwnd(use_cache=True, cache_ttl_sec=5.0)
            self.assertEqual(h3, 2002)
            self.assertEqual(fake_u32.enum_calls, 2)


@unittest.skipIf(Image is None, "Pillow unavailable")
class TestFeedImageRawThumbPrefilter(unittest.TestCase):
    def _make_img(self, color=(80, 90, 100), patch=None):
        im = Image.new("RGB", (640, 360), color)
        if patch is not None:
            draw = ImageDraw.Draw(im)
            draw.rectangle(patch[0], fill=patch[1])
        return im

    def test_note_session_feed_image_skips_normalize_on_identical_frame(self):
        sess = nvs.NoteVisualScanSession(async_ocr=False)
        img1 = self._make_img((80, 90, 100))
        img1_same = self._make_img((80, 90, 100))
        img2_changed = self._make_img((80, 90, 100), patch=([200, 100, 340, 220], (240, 220, 40)))

        norm_calls = 0

        def _counting_norm(im):
            nonlocal norm_calls
            norm_calls += 1
            return im

        with mock.patch.object(nvs, "normalize_game_frame", side_effect=_counting_norm), mock.patch.object(
            nvs, "scan_note_frame", return_value={"valid": False}
        ):
            r1 = sess.feed_image(img1)
            self.assertTrue(r1.get("processed"))
            self.assertEqual(norm_calls, 1)

            # 同帧重复喂入 -> 原始缩略签名直接短路跳过 normalize_game_frame
            r2 = sess.feed_image(img1_same)
            self.assertTrue(r2.get("skipped"))
            self.assertEqual(norm_calls, 1)
            self.assertEqual(sess.frames_skipped, 1)

            # 真实局部变化帧绝不误吞 -> 正常进入 normalize_game_frame
            r3 = sess.feed_image(img2_changed)
            self.assertTrue(r3.get("processed"))
            self.assertEqual(norm_calls, 2)

            # force=True 强制穿透去重
            r4 = sess.feed_image(img2_changed, force=True)
            self.assertTrue(r4.get("processed"))
            self.assertEqual(norm_calls, 3)
        sess.close()

    def test_equip_session_feed_image_skips_normalize_on_identical_frame(self):
        sess = evs.EquipVisualScanSession()
        img1 = self._make_img((50, 60, 70))
        img1_same = self._make_img((50, 60, 70))
        img2_changed = self._make_img((50, 60, 70), patch=([100, 80, 260, 200], (230, 190, 30)))

        norm_calls = 0

        def _counting_norm(im):
            nonlocal norm_calls
            norm_calls += 1
            return im

        with mock.patch.object(evs, "normalize_game_frame", side_effect=_counting_norm), mock.patch.object(
            evs, "scan_equipment_frame", return_value={"valid": False, "grid_cards": []}
        ):
            sess.feed_image(img1)
            self.assertEqual(norm_calls, 1)

            r_skip = sess.feed_image(img1_same)
            self.assertTrue(r_skip.get("skipped"))
            self.assertEqual(norm_calls, 1)

            r_chg = sess.feed_image(img2_changed)
            self.assertTrue(r_chg.get("processed"))
            self.assertEqual(norm_calls, 2)


class TestFrozenModuleDecouplingAndColdStart(unittest.TestCase):
    def test_public_hot_paths_have_zero_frozen_module_imports(self):
        forbidden = {"decision_bridge", "note_auto_scanner", "auto_driver", "lobby_driver"}
        for fname in ("dashboard_server.py", "live_coach.py", "note_advisor.py"):
            fp = os.path.join(SRC_DIR, fname)
            with open(fp, "r", encoding="utf-8") as f:
                src = f.read()
            tree = ast.parse(src, filename=fp)
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertNotIn(alias.name.split(".")[0], forbidden, f"{fname} 禁止导入冻结模块 {alias.name}")
                elif isinstance(node, ast.ImportFrom) and node.module:
                    self.assertNotIn(node.module.split(".")[0], forbidden, f"{fname} 禁止导入冻结模块 {node.module}")
                elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "__import__":
                    if node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                        self.assertNotIn(node.args[0].value.split(".")[0], forbidden, f"{fname} 禁止动态导入 {node.args[0].value}")

        self.assertIsNone(ds.decision_bridge)
        res = na.scan_notes_scrolling()
        self.assertFalse(res.get("ok"))

    def test_cold_start_missing_runtime_configs_graceful(self):
        orig_hud = lc.HUD_CONFIG_FILE
        orig_ov = na.NOTE_OVERRIDES_FILE
        try:
            with tempfile.TemporaryDirectory() as tmp:
                lc.HUD_CONFIG_FILE = os.path.join(tmp, "missing_hud_config.json")
                na.NOTE_OVERRIDES_FILE = os.path.join(tmp, "missing_note_overrides.json")

                cfg = lc.load_hud_config()
                self.assertIsInstance(cfg, dict)
                self.assertEqual(cfg["strategy_name"], "training_flow")

                archived, manual = na._load_note_overrides()
                self.assertIsInstance(archived, set)
                self.assertIsInstance(manual, dict)
        finally:
            lc.HUD_CONFIG_FILE = orig_hud
            na.NOTE_OVERRIDES_FILE = orig_ov
            lc._ACTIVE_FOCUS_SOURCE_SIG = None
            lc.load_hud_config()


if __name__ == "__main__":
    unittest.main()
