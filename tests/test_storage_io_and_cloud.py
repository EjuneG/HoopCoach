#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
第 1 刀（P0 加固）专项单测：
- `src/storage_io.py`：路径解析、路径级 RLock / 多路径有序锁、多线程并发原子写与无 `.tmp` 残留、
  POSIX 权限 `0o600`、`hud_config` mtime 缓存失效与防损坏静默覆写、rt1 标准库白名单守卫；
- `src/live_coach.py`：`_ACTIVE_FOCUS_CFG` 跨模块 mtime 自动失效与 `save_hud_config` 原子写；
- `src/hud_badges.py`：冻结态路径统一与多线程并发发布无 `.tmp` 碰撞；
- `src/cloud_sync.py`：高熵口令（≥40 bits）、老 4 位口令 100% 向后兼容、
  `_update_config_after_sync` 不覆盖并发配置修改、POSIX `0o600` 权限、多路径锁并发安全。
"""

from __future__ import annotations

import ast
import json
import math
import os
import stat
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(ROOT_DIR, "src")
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

import cloud_sync as cs  # noqa: E402
import hud_badges  # noqa: E402
import live_coach as lc  # noqa: E402
import note_advisor as na  # noqa: E402
import storage_io  # noqa: E402


FAST_ITERS = 10_000


class TestStorageIoPrimitives(unittest.TestCase):
    def test_rt1_stdlib_only_imports(self):
        """storage_io.py 必须严格仅依赖 rt1 壳确定内置的基础标准库，禁止引入 uuid 或第三方库。"""
        src_path = os.path.join(SRC_DIR, "storage_io.py")
        with open(src_path, "r", encoding="utf-8") as f:
            tree = ast.parse(f.read(), filename=src_path)
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imported.add(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])
        self.assertNotIn("uuid", imported)
        allowed = {"__future__", "json", "os", "sys", "threading", "time", "typing"}
        self.assertTrue(
            imported.issubset(allowed),
            f"storage_io.py 引入了预期外模块: {imported - allowed}",
        )

    def test_get_base_dir_source_and_frozen_mode(self):
        self.assertEqual(os.path.abspath(storage_io.get_base_dir()), os.path.abspath(ROOT_DIR))
        fake_exe = os.path.join(tempfile.gettempdir(), "HoopCoachDist", "HoopCoach.exe")
        with mock.patch.object(sys, "frozen", True, create=True), mock.patch.object(
            sys, "executable", fake_exe
        ):
            self.assertEqual(
                storage_io.get_base_dir(),
                os.path.dirname(os.path.abspath(fake_exe)),
            )
            self.assertEqual(
                hud_badges.get_live_scan_hud_state_path(),
                os.path.join(os.path.dirname(os.path.abspath(fake_exe)), "data", "live_scan_hud_state.json"),
            )

    def test_path_lock_normalization_and_multi_path_lock_no_deadlock(self):
        with tempfile.TemporaryDirectory() as tmp:
            p_a = os.path.join(tmp, "a.json")
            p_b = os.path.join(tmp, "sub", "..", "a.json")
            self.assertIs(storage_io.path_lock(p_a), storage_io.path_lock(p_b))

            paths = [os.path.join(tmp, f"f{i}.json") for i in range(4)]
            errors: list[Exception] = []

            def _worker(reverse: bool) -> None:
                seq = list(reversed(paths)) if reverse else list(paths)
                try:
                    for _ in range(40):
                        with storage_io.multi_path_lock(seq):
                            # 可重入验证
                            with storage_io.path_lock(seq[0]):
                                pass
                except Exception as exc:  # pragma: no cover
                    errors.append(exc)

            threads = [
                threading.Thread(target=_worker, args=(i % 2 == 0,))
                for i in range(6)
            ]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=10.0)
                self.assertFalse(t.is_alive(), "multi_path_lock 发生死锁")
            self.assertEqual(errors, [])

    def test_concurrent_atomic_write_json_no_tmp_left_and_no_torn_reads(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = os.path.join(tmp, "nested", "concurrent.json")
            storage_io.atomic_write_json(target, {"writer": -1, "seq": 0, "blob": "x" * 256})

            errors: list[Exception] = []
            stop_readers = threading.Event()
            safe_read_ok_count = 0
            raw_read_ok_count = 0

            def _writer(wid: int) -> None:
                try:
                    for seq in range(30):
                        storage_io.atomic_write_json(
                            target,
                            {"writer": wid, "seq": seq, "blob": f"payload-{wid}-{seq}-" + ("A" * 128)},
                        )
                except Exception as exc:  # pragma: no cover
                    errors.append(exc)

            def _safe_reader() -> None:
                nonlocal safe_read_ok_count
                try:
                    while not stop_readers.is_set():
                        obj, status = storage_io.read_json_safe(target, default=None, locked=False)
                        if status != "ok":
                            raise AssertionError(f"read_json_safe 返回异常状态: {status!r}")
                        if not isinstance(obj, dict) or "writer" not in obj or "seq" not in obj:
                            raise AssertionError(f"读到异常结构: {obj!r}")
                        safe_read_ok_count += 1
                except Exception as exc:  # pragma: no cover
                    errors.append(exc)

            def _raw_reader() -> None:
                nonlocal raw_read_ok_count
                try:
                    while not stop_readers.is_set():
                        try:
                            with open(target, "r", encoding="utf-8") as f:
                                raw_text = f.read()
                        except PermissionError:
                            # Windows 并发 os.replace 瞬态打开冲突：短退避后重试，绝不吞 JSON 撕裂错误
                            time.sleep(0.001)
                            continue
                        obj = json.loads(raw_text)
                        if not isinstance(obj, dict) or "writer" not in obj or "seq" not in obj:
                            raise AssertionError(f"读到异常结构: {obj!r}")
                        raw_read_ok_count += 1
                        time.sleep(0.0005)
                except Exception as exc:  # pragma: no cover
                    errors.append(exc)

            readers = [
                threading.Thread(target=_safe_reader),
                threading.Thread(target=_raw_reader),
            ]
            writers = [threading.Thread(target=_writer, args=(i,)) for i in range(6)]
            for r in readers:
                r.start()
            for w in writers:
                w.start()
            for w in writers:
                w.join(timeout=20.0)
                self.assertFalse(w.is_alive())
            stop_readers.set()
            for r in readers:
                r.join(timeout=5.0)

            self.assertEqual(errors, [])
            self.assertGreater(safe_read_ok_count, 0)
            self.assertGreater(raw_read_ok_count, 0)
            with open(target, "r", encoding="utf-8") as f:
                final_obj = json.load(f)
            self.assertIn("writer", final_obj)

            # 严禁残留任何 .tmp 临时文件
            leftovers = [name for name in os.listdir(os.path.dirname(target)) if name.endswith(".tmp")]
            self.assertEqual(leftovers, [])

    def test_atomic_write_retries_transient_permission_error_on_replace(self):
        """模拟 Windows 并发读锁导致 os.replace 瞬态 PermissionError，退避重试后应成功落盘且无 .tmp 残留。"""
        with tempfile.TemporaryDirectory() as tmp:
            target = os.path.join(tmp, "retry_ok.json")
            real_replace = os.replace
            calls = {"n": 0}

            def _flaky_replace(src: str, dst: str) -> None:
                calls["n"] += 1
                if calls["n"] <= 2:
                    raise PermissionError(13, "Access is denied")
                real_replace(src, dst)

            with mock.patch("os.replace", side_effect=_flaky_replace), mock.patch.object(
                storage_io.time, "sleep"
            ) as mock_sleep:
                storage_io.atomic_write_json(target, {"ok": True, "tries": 3})

            self.assertEqual(calls["n"], 3)
            self.assertEqual(mock_sleep.call_count, 2)
            with open(target, "r", encoding="utf-8") as f:
                self.assertEqual(json.load(f), {"ok": True, "tries": 3})
            self.assertEqual([n for n in os.listdir(tmp) if n.endswith(".tmp")], [])

    def test_atomic_write_raises_after_exhausting_permission_error_retries_and_cleans_tmp(self):
        """持续 PermissionError 耗尽重试后必须如实抛错，并在 finally 中清理 .tmp 文件。"""
        with tempfile.TemporaryDirectory() as tmp:
            target = os.path.join(tmp, "retry_exhausted.json")
            with mock.patch(
                "os.replace", side_effect=PermissionError(13, "Access is denied")
            ) as mock_replace, mock.patch.object(storage_io.time, "sleep"):
                with self.assertRaises(PermissionError):
                    storage_io.atomic_write_json(target, {"k": "v"})
            self.assertEqual(mock_replace.call_count, storage_io._WIN_LOCK_RETRY_ATTEMPTS)
            self.assertFalse(os.path.exists(target))
            self.assertEqual(os.listdir(tmp), [])

    def test_read_json_safe_retries_transient_permission_error_without_masking_corrupt(self):
        """read_json_safe 遇瞬态 PermissionError 应短重试并成功读出；遇真损坏 JSON 必须立即返回 corrupt 不重试。"""
        with tempfile.TemporaryDirectory() as tmp:
            ok_path = os.path.join(tmp, "ok.json")
            storage_io.atomic_write_json(ok_path, {"v": 42})

            real_open = open
            calls = {"n": 0}

            def _flaky_open(file, mode="r", *args, **kwargs):
                if os.path.abspath(str(file)) == os.path.abspath(ok_path) and "r" in mode:
                    calls["n"] += 1
                    if calls["n"] <= 2:
                        raise PermissionError(13, "Permission denied")
                return real_open(file, mode, *args, **kwargs)

            with mock.patch("builtins.open", side_effect=_flaky_open), mock.patch.object(
                storage_io.time, "sleep"
            ) as mock_sleep:
                data, status = storage_io.read_json_safe(ok_path, default={}, locked=False)

            self.assertEqual(status, "ok")
            self.assertEqual(data, {"v": 42})
            self.assertEqual(calls["n"], 3)
            self.assertEqual(mock_sleep.call_count, 2)

            # 真损坏 JSON 绝不重试也绝不误判为 ok
            bad_path = os.path.join(tmp, "corrupt.json")
            with open(bad_path, "w", encoding="utf-8") as f:
                f.write('{"broken": ')
            with mock.patch.object(storage_io.time, "sleep") as mock_sleep_bad:
                bad_data, bad_status = storage_io.read_json_safe(bad_path, default={"fb": 1}, locked=False)
            self.assertEqual(bad_status, "corrupt")
            self.assertEqual(bad_data, {"fb": 1})
            self.assertEqual(mock_sleep_bad.call_count, 0)

    def test_atomic_write_cleans_tmp_on_replace_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = os.path.join(tmp, "fail.json")
            with mock.patch("os.replace", side_effect=OSError("simulated replace failure")):
                with self.assertRaises(OSError):
                    storage_io.atomic_write_json(target, {"k": "v"})
            self.assertFalse(os.path.exists(target))
            self.assertEqual(os.listdir(tmp), [])

    @unittest.skipIf(os.name != "posix", "POSIX 文件权限测试仅适用于 POSIX 平台")
    def test_atomic_write_posix_mode_0600(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = os.path.join(tmp, "secret.json")
            storage_io.atomic_write_json(target, {"secret": "ok"}, mode=0o600)
            actual_mode = stat.S_IMODE(os.stat(target).st_mode)
            self.assertEqual(actual_mode, 0o600)

    def test_live_scan_hud_state_concurrent_publish_no_tmp_collision(self):
        with tempfile.TemporaryDirectory() as tmp:
            st_path = os.path.join(tmp, "live_scan_hud_state.json")
            errors: list[Exception] = []

            def _pub(tid: int) -> None:
                try:
                    for i in range(25):
                        hud_badges.publish_live_scan_hud_state(
                            {"active": True, "phase_state": "scanning", "tid": tid, "i": i},
                            path=st_path,
                        )
                except Exception as exc:  # pragma: no cover
                    errors.append(exc)

            threads = [threading.Thread(target=_pub, args=(i,)) for i in range(5)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=10.0)
            self.assertEqual(errors, [])
            leftovers = [n for n in os.listdir(tmp) if n.endswith(".tmp")]
            self.assertEqual(leftovers, [])
            active = hud_badges.read_active_live_scan_hud_state(path=st_path)
            self.assertIsNotNone(active)
            self.assertTrue(active["active"])


class TestHudConfigMtimeAndCorruptProtection(unittest.TestCase):
    def test_hud_config_mtime_invalidation_and_corrupt_protection(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = os.path.join(tmp, "hud_config.json")
            storage_io.invalidate_hud_config_cache(cfg_path)

            # 1) 写入有效配置并读取入缓存
            storage_io.save_hud_config_atomic(
                {"strategy_name": "store_flow", "focus": {"stat": 101, "bonus": 1.4, "last_stat": 101}},
                cfg_path,
            )
            loaded1 = storage_io.load_hud_config_safe(cfg_path)
            self.assertEqual(loaded1["strategy_name"], "store_flow")
            self.assertEqual(loaded1["focus"]["stat"], 101)

            # 2) 外部直接改写磁盘文件（同时推进 mtime），缓存必须自动失效
            with open(cfg_path, "w", encoding="utf-8") as f:
                json.dump(
                    {"strategy_name": "gashapon_flow", "focus": {"stat": 103, "bonus": 1.25, "last_stat": 103}},
                    f,
                    ensure_ascii=False,
                )
            future_ts = time.time() + 5.0
            os.utime(cfg_path, (future_ts, future_ts))

            loaded2 = storage_io.load_hud_config_safe(cfg_path)
            self.assertEqual(loaded2["strategy_name"], "gashapon_flow")
            self.assertEqual(loaded2["focus"]["stat"], 103)

            # 3) 模拟半截/损坏 JSON：绝不静默覆写损坏原文件，并优先回退到最近一次有效缓存
            corrupt_raw = '{"strategy_name": "broken_half_json", "focus": {'
            with open(cfg_path, "w", encoding="utf-8") as f:
                f.write(corrupt_raw)
            os.utime(cfg_path, (future_ts + 5.0, future_ts + 5.0))

            loaded_corrupt = storage_io.load_hud_config_safe(
                cfg_path,
                default_factory=lambda: {"strategy_name": "training_flow", "focus": {"stat": None}},
            )
            # 回退到最近一次有效缓存，而非重置为空
            self.assertEqual(loaded_corrupt["strategy_name"], "gashapon_flow")
            self.assertEqual(loaded_corrupt["focus"]["stat"], 103)
            # 磁盘损坏内容必须保持原样未被静默覆写
            with open(cfg_path, "r", encoding="utf-8") as f:
                self.assertEqual(f.read(), corrupt_raw)

            # 4) refuse_overwrite_corrupt=True 时拒绝覆盖损坏文件
            with self.assertRaises(ValueError):
                storage_io.save_hud_config_atomic(
                    {"strategy_name": "training_flow"},
                    cfg_path,
                    refuse_overwrite_corrupt=True,
                )
            with open(cfg_path, "r", encoding="utf-8") as f:
                self.assertEqual(f.read(), corrupt_raw)

            # 5) 无历史缓存时遇损坏文件：回退默认值且同样不覆写磁盘损坏原文件
            storage_io.invalidate_hud_config_cache(cfg_path)
            loaded_default = storage_io.load_hud_config_safe(
                cfg_path,
                default_factory=lambda: {"strategy_name": "training_flow", "focus": {"stat": None}},
            )
            self.assertEqual(loaded_default["strategy_name"], "training_flow")
            with open(cfg_path, "r", encoding="utf-8") as f:
                self.assertEqual(f.read(), corrupt_raw)

    def test_live_coach_active_focus_invalidates_on_external_disk_change(self):
        orig_cfg_file = lc.HUD_CONFIG_FILE
        orig_cfg_dir = lc.CONFIG_DIR
        try:
            with tempfile.TemporaryDirectory() as tmp:
                lc.CONFIG_DIR = tmp
                lc.HUD_CONFIG_FILE = os.path.join(tmp, "hud_config.json")
                storage_io.invalidate_hud_config_cache(lc.HUD_CONFIG_FILE)

                lc.save_hud_config({"focus": {"stat": 101, "bonus": 1.35}})
                self.assertEqual(lc.get_active_focus(), (101, 1.35))

                # 模拟其他模块（如 dashboard_server 或 cloud_sync）直接更新磁盘上的 hud_config.json
                storage_io.atomic_write_json(
                    lc.HUD_CONFIG_FILE,
                    {"focus": {"stat": 104, "bonus": 1.45, "last_stat": 104}},
                    trailing_newline=True,
                )
                # 无需手动调用 load_hud_config()，get_active_focus() 自动失效旧缓存并读取最新值
                self.assertEqual(lc.get_active_focus(), (104, 1.45))

                # _focus_override 仍优先覆盖磁盘设置
                self.assertEqual(lc.get_active_focus({"_focus_override": (None, 1.0)}), (None, 1.0))

                # 磁盘损坏时不崩、不静默覆写原文件，并保持最近有效配置
                corrupt_bytes = "{truncated_json"
                with open(lc.HUD_CONFIG_FILE, "w", encoding="utf-8") as f:
                    f.write(corrupt_bytes)
                future_ts = time.time() + 10.0
                os.utime(lc.HUD_CONFIG_FILE, (future_ts, future_ts))

                self.assertEqual(lc.get_active_focus(), (104, 1.45))
                with open(lc.HUD_CONFIG_FILE, "r", encoding="utf-8") as f:
                    self.assertEqual(f.read(), corrupt_bytes)
        finally:
            lc.HUD_CONFIG_FILE = orig_cfg_file
            lc.CONFIG_DIR = orig_cfg_dir
            lc._ACTIVE_FOCUS_SOURCE_SIG = None
            lc.load_hud_config()


class TestCloudSyncHardening(unittest.TestCase):
    def test_passphrase_wordlists_and_entropy_at_least_40_bits(self):
        self.assertGreaterEqual(len(cs.PASSPHRASE_PREFIX_WORDS), 64)
        self.assertGreaterEqual(len(cs.PASSPHRASE_ACTION_WORDS), 64)
        self.assertEqual(len(set(cs.PASSPHRASE_PREFIX_WORDS)), len(cs.PASSPHRASE_PREFIX_WORDS))
        self.assertEqual(len(set(cs.PASSPHRASE_ACTION_WORDS)), len(cs.PASSPHRASE_ACTION_WORDS))

        # 确认原有 16 词仍保留
        for w in ("北空", "伊澄", "苍骑", "凌霄"):
            self.assertIn(w, cs.PASSPHRASE_PREFIX_WORDS)
        for w in ("三分", "绝杀", "扣篮", "全能"):
            self.assertIn(w, cs.PASSPHRASE_ACTION_WORDS)

        entropy = cs.estimate_passphrase_entropy_bits()
        self.assertGreaterEqual(entropy, 40.0)
        manual_entropy = math.log2(
            len(cs.PASSPHRASE_PREFIX_WORDS)
            * len(cs.PASSPHRASE_ACTION_WORDS)
            * (len(cs.PASSPHRASE_SUFFIX_ALPHABET) ** cs.PASSPHRASE_SUFFIX_LEN)
        )
        self.assertAlmostEqual(entropy, manual_entropy, places=6)

        samples = {cs.generate_passphrase() for _ in range(30)}
        self.assertEqual(len(samples), 30)
        for p in samples:
            parts = p.split("-")
            self.assertEqual(len(parts), 3)
            self.assertIn(parts[0], cs.PASSPHRASE_PREFIX_WORDS)
            self.assertIn(parts[1], cs.PASSPHRASE_ACTION_WORDS)
            self.assertEqual(len(parts[2]), 6)
            for ch in parts[2]:
                self.assertIn(ch, cs.PASSPHRASE_SUFFIX_ALPHABET)
                self.assertNotIn(ch, "01ILO")

    def test_legacy_passphrase_100_percent_backward_compatible(self):
        # 老 4 位口令（含全角横杠/全角数字/空格）与自定义混合大小写口令必须保持 100% 兼容
        self.assertEqual(cs.normalize_passphrase(" 北空 － 三分 — ８４２１ "), "北空-三分-8421")
        self.assertEqual(cs.normalize_passphrase("my-Custom-Pass99"), "my-Custom-Pass99")

        k_old_a = cs.derive_sync_keys("1008611", "北空-三分-8421", iterations=FAST_ITERS)
        k_old_b = cs.derive_sync_keys("ob_1008611", "  北空 － 三分 — ８４２１  ", iterations=FAST_ITERS)
        self.assertEqual(k_old_a, k_old_b)

        # 老口令与新格式口令均支持加解密往返
        blob_old = cs.encrypt_sync_payload({"legacy": True, "v": 1}, k_old_a.enc_key, k_old_a.mac_key)
        self.assertEqual(
            cs.decrypt_sync_payload(blob_old, k_old_b.enc_key, k_old_b.mac_key),
            {"legacy": True, "v": 1},
        )

        new_pass = cs.generate_passphrase()
        k_new = cs.derive_sync_keys("1008611", new_pass, iterations=FAST_ITERS)
        blob = cs.encrypt_sync_payload({"hello": "world", "v": 1}, k_new.enc_key, k_new.mac_key)
        self.assertEqual(
            cs.decrypt_sync_payload(blob, k_new.enc_key, k_new.mac_key),
            {"hello": "world", "v": 1},
        )

    @unittest.skipIf(os.name != "posix", "POSIX 文件权限测试仅适用于 POSIX 平台")
    def test_cloud_sync_config_file_permissions_0600(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = os.path.join(tmp, "config", "cloud_sync.json")
            cs.configure_cloud_sync(
                enabled=True,
                passphrase=cs.generate_passphrase(),
                config_path=cfg_path,
                base_dir=tmp,
            )
            mode = stat.S_IMODE(os.stat(cfg_path).st_mode)
            self.assertEqual(mode, 0o600)

    def test_update_config_after_sync_preserves_concurrent_user_edits(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = os.path.join(tmp, "config", "cloud_sync.json")
            p1 = cs.generate_passphrase()
            stale_cfg = cs.configure_cloud_sync(
                enabled=True,
                passphrase=p1,
                endpoint="https://old.workers.dev",
                auto_push_on_change=True,
                config_path=cfg_path,
                base_dir=tmp,
            )

            # 模拟网络同步在途期间，用户修改了 enabled / auto_push_on_change / endpoint
            cs.configure_cloud_sync(
                enabled=False,
                endpoint="https://new.workers.dev",
                auto_push_on_change=False,
                config_path=cfg_path,
                base_dir=tmp,
            )

            # 旧同步协程结束并用同步开始前的 stale_cfg 回写状态
            cs._update_config_after_sync(
                stale_cfg,
                ok=True,
                version=7,
                updated_at="2026-12-01T10:00:00Z",
                uid="99887766",
                config_path=cfg_path,
                base_dir=tmp,
            )

            after = cs.load_cloud_sync_config(config_path=cfg_path, base_dir=tmp)
            # 用户并发修改的字段绝不能被旧快照覆盖
            self.assertFalse(after["enabled"])
            self.assertFalse(after["auto_push_on_change"])
            self.assertEqual(after["endpoint"], "https://new.workers.dev/api/sync")
            self.assertEqual(after["passphrase"], p1)
            # 同步状态字段正常增量更新
            self.assertEqual(after["last_sync_version"], 7)
            self.assertEqual(after["last_sync_status"], "synced")
            self.assertEqual(after["last_sync_at"], "2026-12-01T10:00:00Z")
            self.assertEqual(after["account_uid_hint"], "ob_***7766")

    def test_update_config_after_sync_skips_when_passphrase_switched_mid_flight(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = os.path.join(tmp, "config", "cloud_sync.json")
            p1 = cs.generate_passphrase()
            p2 = cs.generate_passphrase()
            while p2 == p1:
                p2 = cs.generate_passphrase()

            stale_cfg = cs.configure_cloud_sync(
                enabled=True,
                passphrase=p1,
                config_path=cfg_path,
                base_dir=tmp,
            )
            # 同步在途期间用户切换了口令（新槽位版本已重置为 0）
            cs.configure_cloud_sync(
                passphrase=p2,
                config_path=cfg_path,
                base_dir=tmp,
            )

            cs._update_config_after_sync(
                stale_cfg,
                ok=True,
                version=42,
                uid="12345678",
                config_path=cfg_path,
                base_dir=tmp,
            )

            after = cs.load_cloud_sync_config(config_path=cfg_path, base_dir=tmp)
            self.assertEqual(after["passphrase"], p2)
            self.assertEqual(after["last_sync_version"], 0)
            self.assertEqual(after["last_sync_status"], "idle")

    def test_apply_sync_bundle_concurrent_with_note_advisor_no_deadlock_or_corrupt(self):
        with tempfile.TemporaryDirectory() as tmp:
            orig_pool = na.NOTE_POOL_CACHE_FILE
            orig_ov = na.NOTE_OVERRIDES_FILE
            orig_vc = na.NOTE_VISUAL_CACHE_FILE
            try:
                na.NOTE_POOL_CACHE_FILE = os.path.join(tmp, "data", "note_pool.json")
                na.NOTE_OVERRIDES_FILE = os.path.join(tmp, "config", "note_overrides.json")
                na.NOTE_VISUAL_CACHE_FILE = os.path.join(tmp, "data", "note_visual_cache.json")

                bundle = {
                    "note_pool": {"own_notes": {"1001": {"note_id": "1001", "score": 900}}, "borrowed_notes": {}},
                    "equip_pool": {"owned_cards": {"11004": {"cfg_id": 11004, "level": 50}}},
                    "note_overrides": {"archived_own_note_ids": [], "archived_borrow_note_ids": [], "manual_borrow_overrides": {}},
                    "equip_overrides": {"owned_overrides": {}, "excluded_cfg_ids": []},
                    "preferences": {"hud_config": {"strategy_name": "store_flow"}},
                }

                errors: list[Exception] = []

                def _sync_worker() -> None:
                    try:
                        for _ in range(15):
                            cs.apply_sync_bundle_to_local(bundle, base_dir=tmp)
                    except Exception as exc:  # pragma: no cover
                        errors.append(exc)

                def _note_worker() -> None:
                    try:
                        for i in range(15):
                            na._save_visual_cache({"own_notes": {str(i): {"score": i}}, "borrowed_notes": {}})
                            na.archive_note("1001", bucket="own")
                    except Exception as exc:  # pragma: no cover
                        errors.append(exc)

                t1 = threading.Thread(target=_sync_worker)
                t2 = threading.Thread(target=_note_worker)
                t1.start()
                t2.start()
                t1.join(timeout=15.0)
                t2.join(timeout=15.0)
                self.assertFalse(t1.is_alive())
                self.assertFalse(t2.is_alive())
                self.assertEqual(errors, [])

                # 检查所有落盘文件均为合法 JSON 且无 .tmp 残留
                for rel in ("data/note_pool.json", "data/equip_pool.json", "config/note_overrides.json", "config/hud_config.json"):
                    fp = os.path.join(tmp, rel)
                    with open(fp, "r", encoding="utf-8") as f:
                        self.assertIsInstance(json.load(f), dict)
                for sub in ("data", "config"):
                    d = os.path.join(tmp, sub)
                    self.assertEqual([n for n in os.listdir(d) if n.endswith(".tmp")], [])
            finally:
                na.NOTE_POOL_CACHE_FILE = orig_pool
                na.NOTE_OVERRIDES_FILE = orig_ov
                na.NOTE_VISUAL_CACHE_FILE = orig_vc


class TestThrottledErrorLogging(unittest.TestCase):
    def test_log_throttled_error_writes_and_throttles_duplicates(self):
        storage_io.reset_error_log_throttle()
        with tempfile.TemporaryDirectory() as tmp:
            log_file = os.path.join(tmp, "runtime_error.log")
            wrote1 = storage_io.log_throttled_error(
                "unit.test",
                ValueError("boom 1"),
                cooldown_sec=60.0,
                context="ctx-a",
                log_path=log_file,
            )
            wrote2 = storage_io.log_throttled_error(
                "unit.test",
                ValueError("boom 1"),
                cooldown_sec=60.0,
                context="ctx-a",
                log_path=log_file,
            )
            wrote3 = storage_io.log_throttled_error(
                "unit.test",
                RuntimeError("different error"),
                cooldown_sec=60.0,
                log_path=log_file,
            )
            self.assertTrue(wrote1)
            self.assertFalse(wrote2)
            self.assertTrue(wrote3)

            with open(log_file, "r", encoding="utf-8") as f:
                lines = [ln for ln in f.read().splitlines() if ln.strip()]
            self.assertEqual(len(lines), 2)
            self.assertIn("[unit.test]", lines[0])
            self.assertIn("ValueError: boom 1", lines[0])
            self.assertIn("ctx-a", lines[0])
            self.assertIn("RuntimeError: different error", lines[1])

            storage_io.reset_error_log_throttle()
            wrote4 = storage_io.log_throttled_error(
                "unit.test",
                ValueError("boom 1"),
                cooldown_sec=60.0,
                log_path=log_file,
            )
            self.assertTrue(wrote4)

            # 超过 max_bytes 时自动截尾保留最新记录且不抛错
            storage_io.reset_error_log_throttle()
            for idx in range(12):
                storage_io.log_throttled_error(
                    f"unit.trim.{idx}",
                    RuntimeError("x" * 60),
                    cooldown_sec=0.0,
                    log_path=log_file,
                    max_bytes=220,
                )
            self.assertLessEqual(os.path.getsize(log_file), 400)
        storage_io.reset_error_log_throttle()


if __name__ == "__main__":
    unittest.main()
