#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
通用本地 OCR（`local_ocr`）专项单测：
1. 编辑距离、已知昵称纠偏、昵称条指纹稳定性、自定义后端降级与 WinRT 包装器安全/超时隔离；
2. 线程安全单例、持久 WinRT worker 非阻塞关闭与 `atexit` 注销、OrderedDict LRU 缓存淘汰。
"""

from __future__ import annotations

import collections
import os
import subprocess
import sys
import threading
import time
import unittest
from unittest import mock
from unittest.mock import patch

from PIL import Image, ImageDraw

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(ROOT_DIR, "src")
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

import local_ocr  # noqa: E402


class TestLocalOcr(unittest.TestCase):
    def test_edit_distance_and_known_nickname_correction(self):
        self.assertEqual(local_ocr.levenshtein_distance("九曜", "九曜"), 0)
        self.assertEqual(local_ocr.levenshtein_distance("haruto", "harut0"), 1)
        known = ["天堂山", "九曜", "小羊爱吃鱼", "落翼之秋", "haruto", "小明", "小王"]

        m_exact = local_ocr.match_known_nickname("  HARUTO!! ", known)
        self.assertTrue(m_exact["matched"])
        self.assertEqual(m_exact["name"], "haruto")
        self.assertEqual(m_exact["method"], "exact")

        m_fuzzy = local_ocr.match_known_nickname("小羊受吃鱼", known)
        self.assertTrue(m_fuzzy["matched"])
        self.assertEqual(m_fuzzy["name"], "小羊爱吃鱼")
        self.assertEqual(m_fuzzy["method"], "fuzzy")

        m_en = local_ocr.match_known_nickname("harut0", known)
        self.assertTrue(m_en["matched"])
        self.assertEqual(m_en["name"], "haruto")

        # 2 字短名防误伤闸门："小张" 不得误匹配为 "小明" 或 "小王"
        m_short = local_ocr.match_known_nickname("小张", known)
        self.assertFalse(m_short["matched"])

    def test_nickname_strip_fingerprint_stability_and_separation(self):
        im_a = Image.new("RGB", (220, 48), (242, 244, 248))
        dr_a = ImageDraw.Draw(im_a)
        for x in (18, 42, 76, 130):
            dr_a.rectangle((x, 10, x + 16, 38), fill=(25, 32, 46))
        dr_a.rectangle((18, 22, 146, 28), fill=(25, 32, 46))

        im_a_scaled = im_a.resize((146, 32), Image.Resampling.BILINEAR).point(lambda v: int(v * 0.88))

        im_b = Image.new("RGB", (220, 48), (242, 244, 248))
        dr_b = ImageDraw.Draw(im_b)
        dr_b.ellipse((150, 8, 206, 42), fill=(25, 32, 46))
        dr_b.rectangle((100, 6, 128, 20), fill=(25, 32, 46))

        fp_a1 = local_ocr.compute_nickname_strip_fingerprint(im_a)
        fp_a2 = local_ocr.compute_nickname_strip_fingerprint(im_a_scaled)
        fp_b = local_ocr.compute_nickname_strip_fingerprint(im_b)

        self.assertTrue(local_ocr.is_nickname_fingerprint(fp_a1))
        self.assertTrue(fp_a1.startswith("v_nick_"))
        self.assertLessEqual(local_ocr.nickname_fingerprint_distance(fp_a1, fp_a2), 6)
        self.assertGreater(local_ocr.nickname_fingerprint_distance(fp_a1, fp_b), 10)
        self.assertEqual(local_ocr.compute_nickname_strip_fingerprint(None), "")

    def test_engine_custom_backend_and_fallback_on_failure_or_placeholder(self):
        strip = Image.new("RGB", (180, 40), (240, 240, 244))
        ImageDraw.Draw(strip).rectangle((20, 10, 120, 30), fill=(20, 30, 50))

        eng_ok = local_ocr.LocalOcrEngine(backend=lambda _im, _lang: "天唐山")
        r1 = eng_ok.recognize_nickname(strip, known_names=["天堂山", "九曜"])
        self.assertTrue(r1["ok"])
        self.assertEqual(r1["name"], "天堂山")
        self.assertEqual(r1["source"], "ocr_matched")
        self.assertFalse(r1["is_fingerprint_fallback"])

        eng_ph = local_ocr.LocalOcrEngine(backend=lambda _im: "好友助战")
        r2 = eng_ph.recognize_nickname(strip, known_names=["天堂山"])
        self.assertTrue(r2["is_fingerprint_fallback"])
        self.assertTrue(local_ocr.is_nickname_fingerprint(r2["name"]))

        def _boom(_im, _lang):
            raise RuntimeError("ocr_crashed")

        eng_err = local_ocr.LocalOcrEngine(backend=_boom)
        r3 = eng_err.recognize_nickname(strip)
        self.assertTrue(r3["ok"])
        self.assertTrue(r3["is_fingerprint_fallback"])
        self.assertTrue(local_ocr.is_nickname_fingerprint(r3["name"]))

        with patch.object(local_ocr, "IS_WINDOWS", False):
            eng_linux = local_ocr.LocalOcrEngine()
            r4 = eng_linux.recognize_nickname(strip)
            self.assertTrue(r4["is_fingerprint_fallback"])
            self.assertTrue(r4["name"].startswith("v_nick_"))

    def test_winrt_powershell_wrapper_env_isolation_and_timeout_handling(self):
        strip = Image.new("RGB", (120, 30), (240, 240, 240))
        fake_ok = subprocess.CompletedProcess(
            args=["powershell.exe"],
            returncode=0,
            stdout='{"ok": true, "text": "九曜", "lines": ["九曜"], "error": ""}\n',
            stderr="",
        )
        captured_calls = []

        def _fake_run(cmd, **kwargs):
            captured_calls.append((cmd, kwargs))
            return fake_ok

        with (
            patch.object(local_ocr, "IS_WINDOWS", True),
            patch.object(local_ocr.subprocess, "run", side_effect=_fake_run),
        ):
            res = local_ocr._winrt_ocr_image(strip, lang="zh-Hans", timeout=2.0)
            self.assertTrue(res["ok"])
            self.assertEqual(res["text"], "九曜")
            self.assertEqual(res["backend"], "winrt")
            cmd, kw = captured_calls[0]
            self.assertIn("-EncodedCommand", cmd)
            self.assertIn("LQSN_OCR_IMG", kw["env"])
            self.assertFalse(os.path.exists(kw["env"]["LQSN_OCR_IMG"]))

        fake_spaced = subprocess.CompletedProcess(
            args=["powershell.exe"],
            returncode=0,
            stdout='{"ok": true, "text": "投 射 增 加 + +", "lines": ["投 射 增 加 + +", "Hoop Coach", "100 90"], "error": ""}\n',
            stderr="",
        )
        with (
            patch.object(local_ocr, "IS_WINDOWS", True),
            patch.object(local_ocr.subprocess, "run", return_value=fake_spaced),
        ):
            res_sp = local_ocr._winrt_ocr_image(strip, lang="zh-Hans", timeout=2.0)
            self.assertTrue(res_sp["ok"])
            self.assertEqual(res_sp["text"], "投射增加++")
            self.assertEqual(res_sp["lines"], ["投射增加++", "Hoop Coach", "100 90"])

        with (
            patch.object(local_ocr, "IS_WINDOWS", True),
            patch.object(local_ocr.subprocess, "run", side_effect=subprocess.TimeoutExpired("powershell.exe", 1.0)),
        ):
            res_to = local_ocr._winrt_ocr_image(strip, timeout=1.0)
            self.assertFalse(res_to["ok"])
            self.assertEqual(res_to["error"], "timeout")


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
            for fp in ("v_nick_1", "v_nick_2", "v_nick_3"):
                with mock.patch.object(local_ocr, "compute_nickname_strip_fingerprint", return_value=fp):
                    eng.recognize_nickname(object())
            self.assertEqual(list(eng._nick_ocr_cache.keys()), ["v_nick_1", "v_nick_2", "v_nick_3"])

            before = call_count
            with mock.patch.object(local_ocr, "compute_nickname_strip_fingerprint", return_value="v_nick_1"):
                eng.recognize_nickname(object())
            self.assertEqual(call_count, before)
            self.assertEqual(list(eng._nick_ocr_cache.keys()), ["v_nick_2", "v_nick_3", "v_nick_1"])

            with mock.patch.object(local_ocr, "compute_nickname_strip_fingerprint", return_value="v_nick_4"):
                eng.recognize_nickname(object())
            self.assertEqual(list(eng._nick_ocr_cache.keys()), ["v_nick_3", "v_nick_1", "v_nick_4"])

    def test_winrt_ps_scripts_avoid_bare_console_encoding_for_gui_exe(self):
        """守卫 PyInstaller console=False + CREATE_NO_WINDOW 下不触碰裸 [Console]::*Encoding 句柄。"""
        import base64

        for name, script, encoded in (
            ("oneshot", local_ocr._WINRT_OCR_PS_SCRIPT, local_ocr._WINRT_OCR_ENCODED_CMD),
            ("persistent", local_ocr._WINRT_OCR_PERSISTENT_PS_SCRIPT, local_ocr._WINRT_OCR_PERSISTENT_ENCODED_CMD),
        ):
            with self.subTest(script=name):
                self.assertNotIn("[Console]::InputEncoding", script)
                self.assertNotIn("[Console]::OutputEncoding", script)
                self.assertIn("OpenStandardOutput", script)
                self.assertIn("UTF8Encoding", script)
                decoded = base64.b64decode(encoded).decode("utf-16-le")
                self.assertEqual(decoded, script)
        self.assertIn("OpenStandardInput", local_ocr._WINRT_OCR_PERSISTENT_PS_SCRIPT)

    def test_winrt_single_line_quiet_zone_and_diagnostics(self):
        """单行模式紧裁+纯白 Quiet Zone 留白，且诊断准确记录成功/失败/缺语言包状态。"""
        strip = Image.new("RGB", (90, 22), (245, 246, 248))
        ImageDraw.Draw(strip).rectangle((4, 3, 70, 18), fill=(25, 30, 42))
        prepped = local_ocr._prepare_winrt_ocr_image(strip, single_line=True)
        self.assertGreater(prepped.size[0], strip.size[0])
        self.assertGreater(prepped.size[1], strip.size[1])
        # 四角留白均为纯白 Quiet Zone
        pw, ph = prepped.size
        for pt in ((0, 0), (pw - 1, 0), (0, ph - 1), (pw - 1, ph - 1)):
            self.assertEqual(prepped.getpixel(pt), (255, 255, 255))

        eng = local_ocr.LocalOcrEngine(use_persistent_winrt=False)
        captured_single_line: list[bool] = []

        def _fake_winrt(im, *, lang="zh-Hans", timeout=4.0, single_line=False):
            captured_single_line.append(bool(single_line))
            return {"ok": False, "text": "", "lines": [], "confidence": 0.0, "backend": "winrt", "error": "ocr_language_unavailable"}

        with (
            patch.object(local_ocr, "IS_WINDOWS", True),
            patch.object(local_ocr, "_winrt_ocr_image", side_effect=_fake_winrt),
        ):
            res = eng.recognize_text(strip, single_line=True)
            self.assertFalse(res["ok"])
            self.assertEqual(captured_single_line, [True])
            diag = eng.get_diagnostics()
            self.assertTrue(diag["language_unavailable"])
            self.assertEqual(diag["disabled_reason"], "ocr_language_unavailable")
            self.assertEqual(diag["fail_calls"], 1)

    def test_nick_ocr_cache_never_caches_failures_or_empty_or_placeholders(self):
        """OCR 失败、空文本或占位词严禁写入 _nick_ocr_cache，后续清晰帧必须可重试转正。"""
        eng = local_ocr.LocalOcrEngine(use_persistent_winrt=False)
        seq = iter([
            {"ok": False, "text": "", "lines": [], "confidence": 0.0, "backend": "winrt_persistent", "error": "timeout"},
            {"ok": True, "text": "", "lines": [], "confidence": 0.0, "backend": "winrt_persistent", "error": ""},
            {"ok": True, "text": "好友助战", "lines": ["好友助战"], "confidence": 0.85, "backend": "winrt_persistent", "error": ""},
            {"ok": True, "text": "九曜", "lines": ["九曜"], "confidence": 0.90, "backend": "winrt_persistent", "error": ""},
        ])
        calls = {"n": 0}

        def _rec(_img, **_kw):
            calls["n"] += 1
            return next(seq)

        with (
            mock.patch.object(eng, "recognize_text", side_effect=_rec),
            mock.patch.object(local_ocr, "compute_nickname_strip_fingerprint", return_value="v_nick_737373237c40c000"),
        ):
            r1 = eng.recognize_nickname(object())
            self.assertTrue(r1["is_fingerprint_fallback"])
            self.assertNotIn("v_nick_737373237c40c000", eng._nick_ocr_cache)

            r2 = eng.recognize_nickname(object())
            self.assertTrue(r2["is_fingerprint_fallback"])
            self.assertNotIn("v_nick_737373237c40c000", eng._nick_ocr_cache)

            r3 = eng.recognize_nickname(object())
            self.assertTrue(r3["is_fingerprint_fallback"])
            self.assertNotIn("v_nick_737373237c40c000", eng._nick_ocr_cache)

            r4 = eng.recognize_nickname(object())
            self.assertFalse(r4["is_fingerprint_fallback"])
            self.assertEqual(r4["name"], "九曜")
            self.assertIn("v_nick_737373237c40c000", eng._nick_ocr_cache)

            # 成功后第 5 次命中缓存，不再重复调用 OCR
            r5 = eng.recognize_nickname(object())
            self.assertEqual(r5["name"], "九曜")
            self.assertEqual(calls["n"], 4)

    def test_persistent_winrt_worker_circuit_breaker_on_repeated_start_failures(self):
        """常驻 WinRT 进程连续启动失败 3 次后自动熔断，避免后续每张卡空等启动超时。"""
        w = local_ocr._PersistentWinRtOcrWorker()
        strip = Image.new("RGB", (80, 20), (255, 255, 255))
        with (
            patch.object(local_ocr, "IS_WINDOWS", True),
            patch.object(local_ocr.subprocess, "Popen", side_effect=OSError("blocked_by_av")) as mock_popen,
        ):
            for _ in range(5):
                self.assertIsNone(w.recognize(strip, timeout=1.0))
            self.assertTrue(w._dead)
            self.assertEqual(mock_popen.call_count, 3)

    def test_winrt_ps_scripts_use_memory_stream_and_unwrap_exceptions(self):
        """回归 Issue #63：彻底绕开 StorageFile.GetFileFromPathAsync，改用内存流 + Bgra8 解码与真异常展开。"""
        for name, script in (
            ("oneshot", local_ocr._WINRT_OCR_PS_SCRIPT),
            ("persistent", local_ocr._WINRT_OCR_PERSISTENT_PS_SCRIPT),
        ):
            with self.subTest(script=name):
                self.assertNotIn("GetFileFromPathAsync", script)
                self.assertIn("AsRandomAccessStream", script)
                self.assertIn("MemoryStream", script)
                self.assertIn("BitmapPixelFormat]::Bgra8", script)
                self.assertIn("BitmapAlphaMode]::Premultiplied", script)
                self.assertIn("GetAwaiter().GetResult()", script)
                self.assertIn("Format-WinRtError", script)
        self.assertIn("FromBase64String", local_ocr._WINRT_OCR_PERSISTENT_PS_SCRIPT)

    def test_winrt_consecutive_errors_trip_circuit_breaker_and_report_backend_failed(self):
        """回归 Issue #63：WinRT 从未成功且连续抛错 >=6 次后自动熔断并标记 backend_failed。"""
        strip = Image.new("RGB", (90, 22), (245, 246, 248))
        eng = local_ocr.LocalOcrEngine(use_persistent_winrt=False)
        calls = {"n": 0}

        def _always_err(_im, **_kw):
            calls["n"] += 1
            return {
                "ok": False,
                "text": "",
                "lines": [],
                "confidence": 0.0,
                "backend": "winrt",
                "error": "[recognize] COMException(0x80004005): failed",
            }

        with (
            patch.object(local_ocr, "IS_WINDOWS", True),
            patch.object(local_ocr, "_winrt_ocr_image", side_effect=_always_err),
        ):
            for _ in range(9):
                res = eng.recognize_text(strip)
                self.assertFalse(res["ok"])
            self.assertEqual(calls["n"], 6)
            diag = eng.get_diagnostics()
            self.assertTrue(diag["backend_failed"])
            self.assertFalse(diag["language_unavailable"])
            self.assertTrue(diag["disabled_reason"].startswith("winrt_error:"))


if __name__ == "__main__":
    unittest.main()
