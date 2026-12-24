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


if __name__ == "__main__":
    unittest.main()
