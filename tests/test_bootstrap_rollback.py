#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
test_bootstrap_rollback.py — 热更新防变砖（Boot-Health Rollback）、受保护路径对齐与崩溃自救单测
"""

from __future__ import annotations

import contextlib
import http.server
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for p in (ROOT_DIR, os.path.join(ROOT_DIR, "src"), os.path.join(ROOT_DIR, "scripts")):
    if p not in sys.path:
        sys.path.insert(0, p)

import bootstrap
import build_update_bundle
import updater


class TestBootstrapRollbackAndGuards(unittest.TestCase):
    def _prepare_client_and_patch(self, root: str, new_win_launcher_src: str, extra_new_file: bool = False) -> None:
        os.makedirs(os.path.join(root, "src", "__pycache__"), exist_ok=True)
        os.makedirs(os.path.join(root, "config"), exist_ok=True)
        with open(os.path.join(root, "src", "win_launcher.py"), "w", encoding="utf-8") as f:
            f.write(
                "VERSION = 'v0.14.0'\n"
                "def main(skip_startup_guards=False):\n"
                "    return None\n"
            )
        with open(os.path.join(root, "src", "__pycache__", "stale.pyc"), "wb") as f:
            f.write(b"OLD_PYC")
        with open(os.path.join(root, "config", "app_meta.json"), "w", encoding="utf-8") as f:
            json.dump({"version": "v0.14.0", "runtime_version": "rt1", "github_repo": "EjuneG/HoopCoach"}, f)

        payload_src = os.path.join(root, "_update_staging", "payload", "src")
        payload_cfg = os.path.join(root, "_update_staging", "payload", "config")
        os.makedirs(payload_src, exist_ok=True)
        os.makedirs(payload_cfg, exist_ok=True)
        with open(os.path.join(payload_src, "win_launcher.py"), "w", encoding="utf-8") as f:
            f.write(new_win_launcher_src)
        if extra_new_file:
            with open(os.path.join(payload_src, "brand_new_mod.py"), "w", encoding="utf-8") as f:
                f.write("NEW_MOD = True\n")
        with open(os.path.join(payload_cfg, "app_meta.json"), "w", encoding="utf-8") as f:
            json.dump({"version": "v0.14.2", "runtime_version": "rt1", "github_repo": "EjuneG/HoopCoach"}, f)
        with open(os.path.join(root, "_update_staging", "ready.json"), "w", encoding="utf-8") as f:
            json.dump({"mode": "patch", "target_version": "v0.14.2"}, f)

    def test_apply_staged_patch_keeps_pending_verify_backup(self):
        with tempfile.TemporaryDirectory() as td:
            self._prepare_client_and_patch(
                td,
                "VERSION = 'v0.14.2'\ndef main(skip_startup_guards=False):\n    return None\n",
                extra_new_file=True,
            )
            ok, msg = bootstrap.apply_staged_patch_update(td)
            self.assertTrue(ok, msg)
            self.assertIn("v0.14.2", msg)

            # 暂存目录与旧 pycache 已清理，但 _update_backup 与 .pending_verify 必须保留
            self.assertFalse(os.path.exists(os.path.join(td, "_update_staging")))
            self.assertFalse(os.path.exists(os.path.join(td, "src", "__pycache__")))
            self.assertTrue(bootstrap.has_pending_update_backup(td))

            pending_path = os.path.join(td, "_update_backup", ".pending_verify")
            self.assertTrue(os.path.isfile(pending_path))
            with open(pending_path, "r", encoding="utf-8") as f:
                meta = json.load(f)
            self.assertEqual(meta["target_version"], "v0.14.2")
            self.assertIn("src/brand_new_mod.py", meta["created_new"])
            self.assertIn("src/win_launcher.py", meta["backed_up"])
            self.assertTrue(os.path.isfile(os.path.join(td, "_update_backup", "src", "win_launcher.py")))

            # 启动前 _cleanup_stale_backup 不得误删带 .pending_verify 的备份
            bootstrap._cleanup_stale_backup(td)
            self.assertTrue(bootstrap.has_pending_update_backup(td))

    def test_boot_success_cleans_pending_backup(self):
        with tempfile.TemporaryDirectory() as td:
            self._prepare_client_and_patch(
                td,
                "VERSION = 'v0.14.2'\n"
                "class LQSNCoachDesktopApp:\n"
                "    def __init__(self):\n"
                "        self.ready = True\n"
                "    def run(self):\n"
                "        return 'running'\n"
                "def main(skip_startup_guards=False):\n"
                "    app = LQSNCoachDesktopApp()\n"
                "    return app.run()\n",
            )
            ok, msg = bootstrap.apply_staged_patch_update(td)
            self.assertTrue(ok, msg)
            self.assertTrue(bootstrap.has_pending_update_backup(td))

            orig_sys_path = list(sys.path)
            orig_mod = sys.modules.pop("win_launcher", None)
            try:
                sys.path.insert(0, os.path.join(td, "src"))
                rc = bootstrap.launch_with_boot_guard(td)
                self.assertEqual(rc, 0)
            finally:
                sys.modules.pop("win_launcher", None)
                if orig_mod is not None:
                    sys.modules["win_launcher"] = orig_mod
                sys.path[:] = orig_sys_path

            self.assertFalse(os.path.exists(os.path.join(td, "_update_backup")))
            self.assertFalse(bootstrap.has_pending_update_backup(td))

    def test_import_failure_triggers_rollback_and_prevents_infinite_loop(self):
        with tempfile.TemporaryDirectory() as td:
            self._prepare_client_and_patch(
                td,
                "raise RuntimeError('simulated broken hot-update import')\n",
                extra_new_file=True,
            )
            ok, msg = bootstrap.apply_staged_patch_update(td)
            self.assertTrue(ok, msg)
            self.assertTrue(os.path.isfile(os.path.join(td, "src", "brand_new_mod.py")))

            orig_sys_path = list(sys.path)
            orig_mod = sys.modules.pop("win_launcher", None)
            relaunch_calls = []
            fatal_calls = []
            try:
                sys.path.insert(0, os.path.join(td, "src"))
                with (
                    mock.patch.object(bootstrap, "IS_FROZEN", True),
                    mock.patch.object(bootstrap, "tk", None),
                    mock.patch.object(bootstrap, "messagebox", None),
                    mock.patch.object(
                        bootstrap.subprocess,
                        "Popen",
                        side_effect=lambda cmd, **kw: relaunch_calls.append((cmd, kw)),
                    ),
                    mock.patch.object(
                        bootstrap,
                        "_show_fatal_error",
                        side_effect=lambda b, t, d: fatal_calls.append((b, t, d)),
                    ),
                ):
                    rc = bootstrap.launch_with_boot_guard(td, rollback_restarted=False)
                self.assertEqual(rc, 0)
            finally:
                sys.modules.pop("win_launcher", None)
                if orig_mod is not None:
                    sys.modules["win_launcher"] = orig_mod
                sys.path[:] = orig_sys_path

            # 旧版文件已恢复，新增文件、待验证备份均已清理，已记录回滚状态
            with open(os.path.join(td, "src", "win_launcher.py"), "r", encoding="utf-8") as f:
                self.assertIn("v0.14.0", f.read())
            with open(os.path.join(td, "config", "app_meta.json"), "r", encoding="utf-8") as f:
                self.assertEqual(json.load(f)["version"], "v0.14.0")
            self.assertFalse(os.path.exists(os.path.join(td, "src", "brand_new_mod.py")))
            self.assertFalse(os.path.exists(os.path.join(td, "_update_backup")))
            self.assertTrue(os.path.isfile(os.path.join(td, bootstrap.ROLLBACK_STATE_FILE)))
            with open(os.path.join(td, bootstrap.ROLLBACK_STATE_FILE), "r", encoding="utf-8") as f:
                rb_state = json.load(f)
            self.assertTrue(rb_state["rolled_back"])
            self.assertEqual(rb_state["failed_version"], "v0.14.2")

            # 仅重拉一次且携带 --rollback-restarted，未进入崩溃弹窗
            self.assertEqual(len(relaunch_calls), 1)
            self.assertIn("--rollback-restarted", relaunch_calls[0][0])
            self.assertEqual(fatal_calls, [])

            # 防无限循环：若带有 rollback_restarted=True 且再次启动失败，即使存在备份也不再重拉，直接走崩溃弹窗
            os.makedirs(os.path.join(td, "_update_backup"), exist_ok=True)
            with open(os.path.join(td, "_update_backup", ".pending_verify"), "w", encoding="utf-8") as f:
                f.write("{}")
            relaunch_calls.clear()
            with (
                mock.patch.object(bootstrap, "IS_FROZEN", True),
                mock.patch.object(
                    bootstrap.subprocess,
                    "Popen",
                    side_effect=lambda cmd, **kw: relaunch_calls.append((cmd, kw)),
                ),
                mock.patch.object(
                    bootstrap,
                    "_show_fatal_error",
                    side_effect=lambda b, t, d: fatal_calls.append((b, t, d)),
                ),
            ):
                rc2 = bootstrap.launch_with_boot_guard(
                    td,
                    rollback_restarted=True,
                    launcher_fn=lambda: (_ for _ in ()).throw(RuntimeError("still broken")),
                )
            self.assertEqual(rc2, 1)
            self.assertEqual(relaunch_calls, [])
            self.assertEqual(len(fatal_calls), 1)

    def test_app_init_failure_before_run_triggers_rollback(self):
        with tempfile.TemporaryDirectory() as td:
            self._prepare_client_and_patch(
                td,
                "class LQSNCoachDesktopApp:\n"
                "    def __init__(self):\n"
                "        raise ValueError('init failed before mainloop')\n"
                "    def run(self):\n"
                "        pass\n"
                "def main(skip_startup_guards=False):\n"
                "    app = LQSNCoachDesktopApp()\n"
                "    app.run()\n",
            )
            ok, msg = bootstrap.apply_staged_patch_update(td)
            self.assertTrue(ok, msg)

            orig_sys_path = list(sys.path)
            orig_mod = sys.modules.pop("win_launcher", None)
            try:
                sys.path.insert(0, os.path.join(td, "src"))
                stderr_buf = io.StringIO()
                with (
                    mock.patch.object(bootstrap, "IS_FROZEN", False),
                    contextlib.redirect_stderr(stderr_buf),
                ):
                    rc = bootstrap.launch_with_boot_guard(td, rollback_restarted=False)
                self.assertEqual(rc, 0)
                self.assertIn("init failed before mainloop", stderr_buf.getvalue())
            finally:
                sys.modules.pop("win_launcher", None)
                if orig_mod is not None:
                    sys.modules["win_launcher"] = orig_mod
                sys.path[:] = orig_sys_path

            with open(os.path.join(td, "src", "win_launcher.py"), "r", encoding="utf-8") as f:
                self.assertIn("v0.14.0", f.read())
            self.assertFalse(bootstrap.has_pending_update_backup(td))

    def test_full_update_script_has_backup_and_pycache_cleanup(self):
        with tempfile.TemporaryDirectory() as td:
            ps_path = updater._build_windows_full_update_script(
                td, os.path.join(td, "_update_staging", "payload"), os.path.join(td, "HoopCoach.exe"), 99999
            )
            try:
                with open(ps_path, "r", encoding="utf-8-sig") as f:
                    ps = f.read()
            finally:
                if os.path.exists(ps_path):
                    os.remove(ps_path)
            self.assertIn("_update_backup", ps)
            self.assertIn("__pycache__", ps)
            self.assertIn("config/cloud_sync.json", ps)
            self.assertIn("data/live_scan_hud_state.json", ps)
            self.assertIn("data/profiles", ps)
            self.assertTrue(updater.is_protected_relpath("data/profiles"))
            self.assertTrue(updater.is_protected_relpath("data/profiles/20002/note_pool.json"))
            self.assertTrue(bootstrap.is_protected_relpath("data/profiles"))
            self.assertTrue(bootstrap.is_protected_relpath("data/profiles/20002/note_pool.json"))
            self.assertIn("-ErrorAction Stop", ps)
            self.assertIn("catch {", ps)

    def test_crash_self_rescue_url_and_notice_degradation(self):
        with tempfile.TemporaryDirectory() as td:
            os.makedirs(os.path.join(td, "config"), exist_ok=True)
            # 未配置 app_meta 时回退默认仓库
            self.assertEqual(
                bootstrap.build_latest_release_url(td),
                "https://github.com/EjuneG/HoopCoach/releases/latest",
            )

            class _NoticeHandler(http.server.BaseHTTPRequestHandler):
                def log_message(self, format, *args):  # noqa: A002
                    return

                def do_GET(self):  # noqa: N802
                    if self.path == "/ok":
                        body = json.dumps({"version": "v0.14.2", "notice": "请升级到 v0.14.2 修复闪退"}).encode("utf-8")
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                    elif self.path == "/slow":
                        time.sleep(1.5)
                        body = json.dumps({"notice": "too late"}).encode("utf-8")
                        self.send_response(200)
                        self.end_headers()
                        self.wfile.write(body)
                    else:
                        self.send_response(500)
                        self.end_headers()

            srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _NoticeHandler)
            port = srv.server_address[1]
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                with open(os.path.join(td, "config", "app_meta.json"), "w", encoding="utf-8") as f:
                    json.dump(
                        {
                            "version": "v0.14.1",
                            "github_repo": "CustomOwner/HoopCoachFork",
                            "manifest_proxy_url": f"http://127.0.0.1:{port}/ok",
                        },
                        f,
                    )
                self.assertEqual(
                    bootstrap.build_latest_release_url(td),
                    "https://github.com/CustomOwner/HoopCoachFork/releases/latest",
                )
                report = bootstrap.build_fatal_error_report(td, "启动异常", "Traceback...")
                self.assertEqual(
                    report["latest_release_url"],
                    "https://github.com/CustomOwner/HoopCoachFork/releases/latest",
                )
                self.assertEqual(bootstrap.fetch_manifest_notice(td, timeout=1.5), "请升级到 v0.14.2 修复闪退")

                # 500 与超时均静默降级返回空串，绝不抛错
                with open(os.path.join(td, "config", "app_meta.json"), "w", encoding="utf-8") as f:
                    json.dump(
                        {
                            "github_repo": "127.0.0.1/invalid",
                            "manifest_proxy_url": f"http://127.0.0.1:{port}/bad",
                        },
                        f,
                    )
                with mock.patch.object(bootstrap, "DEFAULT_GITHUB_REPO", ""):
                    with mock.patch.object(
                        bootstrap.urllib.request,
                        "urlopen",
                        side_effect=OSError("network down"),
                    ):
                        self.assertEqual(bootstrap.fetch_manifest_notice(td, timeout=0.5), "")

                with open(os.path.join(td, "config", "app_meta.json"), "w", encoding="utf-8") as f:
                    json.dump({"manifest_proxy_url": f"http://127.0.0.1:{port}/slow"}, f)
                t0 = time.monotonic()
                notice_slow = bootstrap.fetch_manifest_notice(td, timeout=0.4)
                elapsed = time.monotonic() - t0
                self.assertEqual(notice_slow, "")
                self.assertLess(elapsed, 2.2)

                # 非 GUI 环境下 _show_fatal_error 静默降级到 stderr 且不二次抛错
                with mock.patch.object(bootstrap, "tk", None), mock.patch.object(bootstrap, "messagebox", None):
                    bootstrap._show_fatal_error(td, "测试标题", "测试堆栈")
                self.assertTrue(os.path.isfile(os.path.join(td, "bootstrap_error.log")))
            finally:
                srv.shutdown()
                srv.server_close()

    def test_fatal_error_title_distinguishes_startup_vs_runtime_crash(self):
        """启动校验通过后在 mainloop/退出阶段抛异常应显示『运行异常』而非误报『启动失败』。"""
        with tempfile.TemporaryDirectory() as td:
            src_dir = os.path.join(td, "src")
            os.makedirs(src_dir, exist_ok=True)
            win_path = os.path.join(src_dir, "win_launcher.py")

            orig_sys_path = list(sys.path)
            orig_mod = sys.modules.pop("win_launcher", None)
            try:
                sys.path.insert(0, src_dir)

                # 1) 启动后在 run() 内崩溃 -> 标题为『HoopCoach 运行异常』
                with open(win_path, "w", encoding="utf-8") as f:
                    f.write(
                        "class LQSNCoachDesktopApp:\n"
                        "    def run(self):\n"
                        "        raise RuntimeError('boom during runtime or shutdown')\n"
                        "def main(skip_startup_guards=False):\n"
                        "    LQSNCoachDesktopApp().run()\n"
                    )
                fatal_runtime: list[tuple[str, str, str]] = []
                with mock.patch.object(
                    bootstrap,
                    "_show_fatal_error",
                    side_effect=lambda b, t, d: fatal_runtime.append((b, t, d)),
                ):
                    rc = bootstrap.launch_with_boot_guard(td, rollback_restarted=False)
                self.assertEqual(rc, 1)
                self.assertEqual(len(fatal_runtime), 1)
                self.assertEqual(fatal_runtime[0][1], "HoopCoach 运行异常")

                # 2) 启动初始化阶段（未进入 run）崩溃且无热更备份 -> 标题保持『HoopCoach 启动失败』
                sys.modules.pop("win_launcher", None)
                with open(win_path, "w", encoding="utf-8") as f:
                    f.write(
                        "class LQSNCoachDesktopApp:\n"
                        "    def __init__(self):\n"
                        "        raise RuntimeError('boom before run')\n"
                        "    def run(self):\n"
                        "        pass\n"
                        "def main(skip_startup_guards=False):\n"
                        "    LQSNCoachDesktopApp().run()\n"
                    )
                fatal_boot: list[tuple[str, str, str]] = []
                with mock.patch.object(
                    bootstrap,
                    "_show_fatal_error",
                    side_effect=lambda b, t, d: fatal_boot.append((b, t, d)),
                ):
                    rc2 = bootstrap.launch_with_boot_guard(td, rollback_restarted=False)
                self.assertEqual(rc2, 1)
                self.assertEqual(len(fatal_boot), 1)
                self.assertEqual(fatal_boot[0][1], "HoopCoach 启动失败")
            finally:
                sys.modules.pop("win_launcher", None)
                if orig_mod is not None:
                    sys.modules["win_launcher"] = orig_mod
                sys.path[:] = orig_sys_path


if __name__ == "__main__":
    unittest.main()
