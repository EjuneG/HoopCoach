#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
test_updater.py — HoopCoach 壳肉分离 + 轻量热更新全链路回归测试

覆盖：
1. SemVer 版本号解析与比较；
2. 多线路优先级排序与回退记忆；
3. 受保护路径与 Zip Slip 安全防护；
4. 端到端本地 HTTP 模拟 Release：
   - build_update_bundle 生成真实 patch zip + assets_manifest + manifest；
   - check_for_updates 精准走 patch 模式并只识别本地缺失的新增 PNG；
   - stage_update 下载、SHA256 校验、解压与补拉缺图；
   - bootstrap.apply_staged_patch_update 原子覆盖并 100% 保留用户个人数据；
5. SHA256 篡改拒绝；
6. 写入异常自动回滚；
7. runtime_version 升级自动切换 full 整包模式；
8. 公开源码依赖静态审计（防止壳肉分离后在 Windows 冻结环境缺标准库）。
"""

from __future__ import annotations

import ast
import functools
import http.server
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
import zipfile
from unittest import mock

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
for p in (ROOT_DIR, os.path.join(ROOT_DIR, "src"), os.path.join(ROOT_DIR, "scripts"), TESTS_DIR):
    if p not in sys.path:
        sys.path.insert(0, p)

import bootstrap
import build_update_bundle
from helpers import ensure_offscreen_tk_display
import updater


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format, *args):  # noqa: A002
        return


def _start_local_http_server(directory: str):
    handler = functools.partial(_QuietHandler, directory=directory)
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, f"http://127.0.0.1:{port}"


class TestUpdaterUnit(unittest.TestCase):
    def test_version_comparison(self):
        self.assertTrue(updater.is_newer_version("v0.10.2", "v0.10.1"))
        self.assertTrue(updater.is_newer_version("v0.11.0", "v0.10.9"))
        self.assertTrue(updater.is_newer_version("v1.0.0", "v0.99.9"))
        self.assertTrue(updater.is_newer_version("v0.10.2", "v0.10.2-beta.1"))
        self.assertTrue(updater.is_newer_version("v0.10.2-beta.2", "v0.10.2-beta.1"))
        self.assertFalse(updater.is_newer_version("v0.10.1", "v0.10.1"))
        self.assertFalse(updater.is_newer_version("v0.10.0", "v0.10.1"))
        self.assertFalse(updater.is_newer_version("", "v0.10.1"))

    def test_candidate_urls_priority(self):
        updater._LAST_GOOD_PREFIX = None
        cands = updater.build_candidate_urls(
            "https://github.com/EjuneG/HoopCoach/releases/latest/download/manifest.json",
            custom_mirrors=["https://cf.example.com/"],
        )
        self.assertEqual(cands[0][0], "https://cf.example.com/")
        self.assertTrue(cands[0][1].startswith("https://cf.example.com/https://github.com/"))
        self.assertEqual(cands[1][0], "")
        self.assertEqual(cands[1][1], "https://github.com/EjuneG/HoopCoach/releases/latest/download/manifest.json")
        self.assertGreaterEqual(len(cands), 4)

    def test_protected_paths_and_zip_slip(self):
        self.assertTrue(updater.is_protected_relpath("config/hud_config.json"))
        self.assertTrue(updater.is_protected_relpath("config/local_paths.json"))
        self.assertTrue(updater.is_protected_relpath("config/note_overrides.json"))
        self.assertTrue(updater.is_protected_relpath("config/equip_overrides.json"))
        self.assertTrue(updater.is_protected_relpath("data/runs/detailed_runs.json"))
        self.assertTrue(updater.is_protected_relpath("data/plans/my_training_plan.md"))
        self.assertTrue(updater.is_protected_relpath("data/profiles"))
        self.assertTrue(updater.is_protected_relpath("data/profiles/20002/note_pool.json"))
        self.assertTrue(bootstrap.is_protected_relpath("config/note_overrides.json"))
        self.assertTrue(bootstrap.is_protected_relpath("config/equip_overrides.json"))
        self.assertTrue(bootstrap.is_protected_relpath("data/runs/archive/run1.json"))
        self.assertTrue(bootstrap.is_protected_relpath("data/plans/my_training_plan.md"))
        self.assertTrue(bootstrap.is_protected_relpath("data/profiles"))
        self.assertTrue(bootstrap.is_protected_relpath("data/profiles/20002/note_pool.json"))
        self.assertFalse(updater.is_protected_relpath("config/app_meta.json"))
        self.assertFalse(updater.is_protected_relpath("src/win_launcher.py"))

        with tempfile.TemporaryDirectory() as td:
            bad_zip = os.path.join(td, "bad.zip")
            with zipfile.ZipFile(bad_zip, "w") as zf:
                zf.writestr("../escape.txt", "boom")
            with self.assertRaises(ValueError):
                updater._safe_extract_zip(bad_zip, os.path.join(td, "out"))


class TestUpdaterEndToEnd(unittest.TestCase):
    def setUp(self):
        updater._LAST_GOOD_PREFIX = None

    def _make_fake_repo(self, root: str, version: str, extra_png: bool = False):
        os.makedirs(os.path.join(root, "src"), exist_ok=True)
        os.makedirs(os.path.join(root, "config"), exist_ok=True)
        os.makedirs(os.path.join(root, "dashboard"), exist_ok=True)
        os.makedirs(os.path.join(root, "strategies"), exist_ok=True)
        os.makedirs(os.path.join(root, "data", "hoopgirls", "heads"), exist_ok=True)

        with open(os.path.join(root, "src", "win_launcher.py"), "w", encoding="utf-8") as f:
            f.write(f'VERSION_TAG = "{version}"\n')
        with open(os.path.join(root, "dashboard", "index.html"), "w", encoding="utf-8") as f:
            f.write(f"<h1>HoopCoach {version}</h1>")
        with open(os.path.join(root, "strategies", "training_flow.json"), "w", encoding="utf-8") as f:
            f.write('{"name": "training_flow"}')
        with open(os.path.join(root, "data", "verified_mechanics.json"), "w", encoding="utf-8") as f:
            f.write('{"version": "' + version + '"}')
        with open(os.path.join(root, "data", "hoopgirls", "heads", "char_1001.png"), "wb") as f:
            f.write(b"\x89PNG\r\n\x1a\nOLD_CHAR_IMAGE_BYTES")
        if extra_png:
            with open(os.path.join(root, "data", "hoopgirls", "heads", "char_9999.png"), "wb") as f:
                f.write(b"\x89PNG\r\n\x1a\nNEW_CHAR_IMAGE_BYTES_9999")

    def test_full_patch_and_incremental_asset_flow(self):
        with tempfile.TemporaryDirectory() as td:
            repo_v2 = os.path.join(td, "repo_v2")
            srv_root = os.path.join(td, "http_root")
            client_dir = os.path.join(td, "client")

            # 1. 准备新版仓库（含 1 张旧图 + 1 张新增角色图）
            self._make_fake_repo(repo_v2, "v0.10.2", extra_png=True)

            # 2. 准备本地客户端旧版目录（含用户自定义配置、游戏路径记忆、历史战绩和旧图）
            self._make_fake_repo(client_dir, "v0.10.1", extra_png=False)
            with open(os.path.join(client_dir, "config", "app_meta.json"), "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "app_name": "HoopCoach",
                        "version": "v0.10.1",
                        "runtime_version": "rt1",
                        "github_repo": "EjuneG/HoopCoach",
                        "custom_mirrors": [],
                    },
                    f,
                )
            with open(os.path.join(client_dir, "config", "hud_config.json"), "w", encoding="utf-8") as f:
                json.dump({"diegetic_mode": False, "focus": {"stat": 103, "bonus": 1.3}}, f)
            with open(os.path.join(client_dir, "config", "local_paths.json"), "w", encoding="utf-8") as f:
                json.dump({"log_dir": "D:/Games/LQSN/_game_data_/Documents/Logs"}, f)
            os.makedirs(os.path.join(client_dir, "data", "runs"), exist_ok=True)
            with open(os.path.join(client_dir, "data", "runs", "detailed_runs.json"), "w", encoding="utf-8") as f:
                f.write('[{"run_id": "keep_me_forever"}]')

            # 3. 构造本地 HTTP Release 托管目录
            rel_latest_dir = os.path.join(srv_root, "EjuneG", "HoopCoach", "releases", "latest", "download")
            rel_v2_dir = os.path.join(srv_root, "EjuneG", "HoopCoach", "releases", "download", "v0.10.2")
            raw_v2_dir = os.path.join(srv_root, "raw", "EjuneG", "HoopCoach", "v0.10.2")
            os.makedirs(rel_latest_dir, exist_ok=True)
            os.makedirs(rel_v2_dir, exist_ok=True)
            shutil.copytree(os.path.join(repo_v2, "data"), os.path.join(raw_v2_dir, "data"))

            built = build_update_bundle.build_all(
                repo_root=repo_v2,
                dist_dir=rel_v2_dir,
                version="v0.10.2",
                repo="EjuneG/HoopCoach",
                runtime_version="rt1",
                notes="测试热更新：新增角色 9999 头像与新版代码",
            )
            self.assertTrue(os.path.isfile(built["release_body_path"]))
            with open(built["release_body_path"], "r", encoding="utf-8") as f:
                rel_body = f.read()
            self.assertIn(
                "https://github.com/EjuneG/HoopCoach/releases/download/v0.10.2/HoopCoach-Windows-v0.10.2.zip",
                rel_body,
            )
            self.assertIn("`manifest.json`", rel_body)
            self.assertIn("测试热更新：新增角色 9999 头像与新版代码", rel_body)

            srv, base_url = _start_local_http_server(srv_root)
            try:
                # 改写 manifest/assets_manifest 中的 URL 指向本地 HTTP 测试服务
                with open(built["assets_manifest_path"], "r", encoding="utf-8") as f:
                    am = json.load(f)
                am["raw_base_url"] = f"{base_url}/raw/EjuneG/HoopCoach/v0.10.2"
                with open(built["assets_manifest_path"], "w", encoding="utf-8") as f:
                    json.dump(am, f)
                am_sha = build_update_bundle.sha256_file(built["assets_manifest_path"])

                with open(built["manifest_path"], "r", encoding="utf-8") as f:
                    mf = json.load(f)
                mf["patch"]["url"] = f"{base_url}/EjuneG/HoopCoach/releases/download/v0.10.2/{mf['patch']['filename']}"
                mf["assets_manifest"]["url"] = f"{base_url}/EjuneG/HoopCoach/releases/download/v0.10.2/assets_manifest.json"
                mf["assets_manifest"]["sha256"] = am_sha
                with open(built["manifest_path"], "w", encoding="utf-8") as f:
                    json.dump(mf, f)
                shutil.copy2(built["manifest_path"], os.path.join(rel_latest_dir, "manifest.json"))

                # 将 manifest.json 请求路由到我们的本地测试服务器
                orig_build_cands = updater.build_candidate_urls

                def _local_cands(raw_url, custom_mirrors=None, include_public_mirrors=True):
                    if raw_url.startswith("https://github.com/"):
                        mapped = raw_url.replace("https://github.com/", base_url + "/")
                        return [("", mapped, "本地测试服")]
                    return orig_build_cands(raw_url, custom_mirrors=custom_mirrors, include_public_mirrors=False)

                with mock.patch.object(updater, "build_candidate_urls", side_effect=_local_cands):
                    # Step A: 检查更新
                    res = updater.check_for_updates(base_dir=client_dir)
                    self.assertTrue(res.ok, res.error)
                    self.assertTrue(res.has_update)
                    self.assertEqual(res.mode, "patch")
                    self.assertEqual(res.latest_version, "v0.10.2")
                    # 必须仅拉取缺失的那 1 张新图 char_9999.png，不重复下 char_1001.png
                    self.assertEqual([a.rel_path for a in res.missing_assets], ["data/hoopgirls/heads/char_9999.png"])
                    self.assertEqual(res.total_download_bytes, res.patch_bytes + res.missing_assets_bytes)

                    # Step B: 下载并暂存
                    progress_events = []
                    updater.stage_update(
                        res,
                        base_dir=client_dir,
                        progress_cb=lambda d, t, msg: progress_events.append((d, t, msg)),
                    )
                    self.assertTrue(progress_events)
                    self.assertTrue(os.path.isfile(os.path.join(client_dir, "_update_staging", "ready.json")))

                # Step C: bootstrap 原子应用热更
                ok, msg = bootstrap.apply_staged_patch_update(client_dir)
                self.assertTrue(ok, msg)

                # 验证新版代码、版本元数据、新图片与 assets_state 已落地
                with open(os.path.join(client_dir, "src", "win_launcher.py"), "r", encoding="utf-8") as f:
                    self.assertIn("v0.10.2", f.read())
                new_meta = updater.load_app_meta(client_dir)
                self.assertEqual(new_meta["version"], "v0.10.2")
                self.assertTrue(os.path.isfile(os.path.join(client_dir, "data", "hoopgirls", "heads", "char_9999.png")))
                self.assertTrue(os.path.isfile(os.path.join(client_dir, "config", "assets_state.json")))

                # 验证用户配置与历史战绩 100% 完好保留
                with open(os.path.join(client_dir, "config", "hud_config.json"), "r", encoding="utf-8") as f:
                    hud_cfg = json.load(f)
                self.assertEqual(hud_cfg["diegetic_mode"], False)
                self.assertEqual(hud_cfg["focus"]["stat"], 103)
                with open(os.path.join(client_dir, "config", "local_paths.json"), "r", encoding="utf-8") as f:
                    self.assertIn("D:/Games/LQSN", f.read())
                with open(os.path.join(client_dir, "data", "runs", "detailed_runs.json"), "r", encoding="utf-8") as f:
                    self.assertIn("keep_me_forever", f.read())

                # 再次检查更新应返回已是最新
                with mock.patch.object(updater, "build_candidate_urls", side_effect=_local_cands):
                    res2 = updater.check_for_updates(base_dir=client_dir)
                    self.assertTrue(res2.ok)
                    self.assertFalse(res2.has_update)
            finally:
                srv.shutdown()
                srv.server_close()

    def test_sha256_mismatch_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            with open(os.path.join(td, "file.zip"), "wb") as f:
                f.write(b"corrupted content")
            srv, base_url = _start_local_http_server(td)
            try:
                dst = os.path.join(td, "dl.zip")
                with self.assertRaises(RuntimeError):
                    updater._http_download_file(
                        f"{base_url}/file.zip",
                        dst,
                        expected_sha256="0" * 64,
                    )
                self.assertFalse(os.path.exists(dst))
            finally:
                srv.shutdown()
                srv.server_close()

    def test_rollback_on_apply_failure(self):
        with tempfile.TemporaryDirectory() as td:
            os.makedirs(os.path.join(td, "src"), exist_ok=True)
            with open(os.path.join(td, "src", "a.py"), "w", encoding="utf-8") as f:
                f.write("ORIGINAL_A")
            with open(os.path.join(td, "src", "b.py"), "w", encoding="utf-8") as f:
                f.write("ORIGINAL_B")

            payload = os.path.join(td, "_update_staging", "payload", "src")
            os.makedirs(payload, exist_ok=True)
            with open(os.path.join(payload, "a.py"), "w", encoding="utf-8") as f:
                f.write("NEW_A")
            with open(os.path.join(payload, "b.py"), "w", encoding="utf-8") as f:
                f.write("NEW_B")
            with open(os.path.join(td, "_update_staging", "ready.json"), "w", encoding="utf-8") as f:
                json.dump({"mode": "patch", "target_version": "v9.9.9"}, f)

            real_copy2 = shutil.copy2
            calls = {"n": 0}

            def _flaky_copy2(src, dst, *a, **kw):
                # 备份两次 + 覆盖 a.py 成功后，在覆盖 b.py 时模拟磁盘/权限异常
                if dst.endswith(os.path.join("src", "b.py")) and "_update_backup" not in dst:
                    raise PermissionError("simulated lock on b.py")
                calls["n"] += 1
                return real_copy2(src, dst, *a, **kw)

            with mock.patch.object(bootstrap.shutil, "copy2", side_effect=_flaky_copy2):
                ok, msg = bootstrap.apply_staged_patch_update(td)
            self.assertFalse(ok)
            self.assertIn("回滚", msg)
            with open(os.path.join(td, "src", "a.py"), "r", encoding="utf-8") as f:
                self.assertEqual(f.read(), "ORIGINAL_A")
            with open(os.path.join(td, "src", "b.py"), "r", encoding="utf-8") as f:
                self.assertEqual(f.read(), "ORIGINAL_B")

    def test_runtime_version_bump_switches_to_full_mode(self):
        with tempfile.TemporaryDirectory() as td:
            mf = {
                "schema": 1,
                "version": "v0.11.0",
                "runtime_version": "rt2",
                "notes": "升级底层 Python 运行库",
                "patch": {"filename": "p.zip", "size": 500000, "sha256": "a" * 64, "url": "https://example.com/p.zip"},
                "full": {"filename": "f.zip", "size": 32000000, "sha256": "b" * 64, "url": "https://example.com/f.zip"},
            }
            raw_bytes = json.dumps(mf).encode("utf-8")
            with mock.patch.object(updater, "_http_fetch_bytes", return_value=(raw_bytes, "mock")):
                res = updater.check_for_updates(
                    meta={
                        "version": "v0.10.2",
                        "runtime_version": "rt1",
                        "github_repo": "EjuneG/HoopCoach",
                        "custom_mirrors": [],
                    },
                    base_dir=td,
                )
            self.assertTrue(res.ok)
            self.assertTrue(res.has_update)
            self.assertEqual(res.mode, "full")
            self.assertEqual(res.total_download_bytes, 32000000)

    def test_manifest_proxy_preferred_and_user_agent_version(self):
        """校验 manifest_proxy_url 优先命中、发送带版本号的 User-Agent 且不污染 _LAST_GOOD_PREFIX。"""
        received_uas: list[str] = []
        manifest_payload = {
            "schema": 1,
            "version": "v0.12.1",
            "runtime_version": "rt1",
            "notes": "加速节点返回测试",
            "patch": {"filename": "p.zip", "size": 12345, "sha256": "a" * 64, "url": "https://example.com/p.zip"},
            "full": {},
        }

        class _ProxyHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format, *args):  # noqa: A002
                return

            def do_GET(self):  # noqa: N802
                received_uas.append(self.headers.get("User-Agent", ""))
                if self.path == "/manifest.json":
                    body = json.dumps(manifest_payload).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                elif self.path == "/bad-html":
                    body = b"<html>intercepted</html>"
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    self.send_response(502)
                    self.end_headers()

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _ProxyHandler)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            with tempfile.TemporaryDirectory() as td:
                updater._LAST_GOOD_PREFIX = None
                res = updater.check_for_updates(
                    meta={
                        "version": "v0.12.0",
                        "runtime_version": "rt1",
                        "github_repo": "EjuneG/HoopCoach",
                        "custom_mirrors": [],
                        "manifest_proxy_url": f"http://127.0.0.1:{port}/manifest.json",
                    },
                    base_dir=td,
                    timeout=3.0,
                )
                self.assertTrue(res.ok, res.error)
                self.assertTrue(res.has_update)
                self.assertEqual(res.latest_version, "v0.12.1")
                self.assertIn("加速节点", res.source_label)
                self.assertEqual(received_uas[-1], "HoopCoach-Updater/v0.12.0")
                # 加速节点成功不能覆盖 _LAST_GOOD_PREFIX，防止后续补丁下载误打 Worker
                self.assertIsNone(updater._LAST_GOOD_PREFIX)

                # 当加速节点返回 200 HTML 劫持页或 502 时，自动回退到候选线路
                with mock.patch.object(
                    updater,
                    "build_candidate_urls",
                    return_value=[("", f"http://127.0.0.1:{port}/manifest.json", "回退直连")],
                ):
                    res_fb = updater.check_for_updates(
                        meta={
                            "version": "v0.12.0",
                            "runtime_version": "rt1",
                            "github_repo": "EjuneG/HoopCoach",
                            "custom_mirrors": [],
                            "manifest_proxy_url": f"http://127.0.0.1:{port}/bad-html",
                        },
                        base_dir=td,
                        timeout=3.0,
                    )
                self.assertTrue(res_fb.ok, res_fb.error)
                self.assertEqual(res_fb.source_label, "回退直连")
                self.assertEqual(updater._LAST_GOOD_PREFIX, "")
        finally:
            srv.shutdown()
            srv.server_close()

    def test_build_bundle_preserves_worker_meta_fields(self):
        """确保 build_update_bundle 打包热更包时保留 manifest_proxy_url 与 feedback_worker_url。"""
        with tempfile.TemporaryDirectory() as td:
            repo_dir = os.path.join(td, "repo")
            dist_dir = os.path.join(td, "dist")
            self._make_fake_repo(repo_dir, "v0.12.1")
            with open(os.path.join(repo_dir, "config", "app_meta.json"), "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "app_name": "HoopCoach",
                        "version": "v0.12.0",
                        "runtime_version": "rt1",
                        "github_repo": "EjuneG/HoopCoach",
                        "custom_mirrors": [],
                        "manifest_proxy_url": "https://hoopcoach.ejuneg6.workers.dev/manifest.json",
                        "feedback_worker_url": "https://hoopcoach.ejuneg6.workers.dev",
                        "feedback_app_key": "",
                    },
                    f,
                )
            built = build_update_bundle.build_all(
                repo_root=repo_dir,
                dist_dir=dist_dir,
                version="v0.12.1",
                repo="EjuneG/HoopCoach",
                notes="云端代理测试",
            )
            with zipfile.ZipFile(built["patch_path"], "r") as zf:
                meta = json.loads(zf.read("config/app_meta.json").decode("utf-8"))
            self.assertEqual(meta["version"], "v0.12.1")
            self.assertEqual(meta["manifest_proxy_url"], "https://hoopcoach.ejuneg6.workers.dev/manifest.json")
            self.assertEqual(meta["feedback_worker_url"], "https://hoopcoach.ejuneg6.workers.dev")
            self.assertEqual(meta["release_notes"], "云端代理测试")
            self.assertTrue(bool(meta.get("published_at")))

    def test_post_update_changelog_trigger_and_persistence(self):
        """验证更新后更新日志弹窗的触发条件、文本清理以及 hud_config 开关持久化。"""
        import live_coach as lc

        cleaned = updater.clean_release_notes(
            "release: v0.12.1\n\nHoopCoach v0.12.1 更新\n\n- 修复三选一槽位排序\n- 新增更新公告弹窗\n",
            version="v0.12.1",
        )
        self.assertFalse(cleaned.startswith("release:"))
        self.assertIn("修复三选一槽位排序", cleaned)

        meta = {"version": "v0.12.1", "release_notes": cleaned}
        self.assertTrue(
            updater.should_show_post_update_changelog(
                meta, {"show_changelog_after_update": True, "last_seen_changelog_version": "v0.12.0"}
            )
        )
        self.assertTrue(
            updater.should_show_post_update_changelog(
                meta, {"show_changelog_after_update": True, "last_seen_changelog_version": ""}
            )
        )
        self.assertFalse(
            updater.should_show_post_update_changelog(
                meta, {"show_changelog_after_update": True, "last_seen_changelog_version": "v0.12.1"}
            )
        )
        self.assertFalse(
            updater.should_show_post_update_changelog(
                meta, {"show_changelog_after_update": False, "last_seen_changelog_version": "v0.12.0"}
            )
        )
        self.assertFalse(
            updater.should_show_post_update_changelog(
                {"version": "v0.12.1", "release_notes": ""},
                {"show_changelog_after_update": True, "last_seen_changelog_version": "v0.12.0"},
            )
        )

        # 验证 hud_config.json 持久化字段往返
        with tempfile.TemporaryDirectory() as td:
            cfg_path = os.path.join(td, "hud_config.json")
            with mock.patch.object(lc, "CONFIG_DIR", td), mock.patch.object(lc, "HUD_CONFIG_FILE", cfg_path):
                saved = lc.save_hud_config(
                    {
                        "show_changelog_after_update": False,
                        "last_seen_changelog_version": "v0.12.1",
                    }
                )
                self.assertFalse(saved["show_changelog_after_update"])
                self.assertEqual(saved["last_seen_changelog_version"], "v0.12.1")
                loaded = lc.load_hud_config()
                self.assertFalse(loaded["show_changelog_after_update"])
                self.assertEqual(loaded["last_seen_changelog_version"], "v0.12.1")


class TestResilientHttpsOpen(unittest.TestCase):
    def test_ipv4_first_ordering_rotation_and_last_attempt_ipv6_fallback(self):
        import socket
        import platform_compat as pc

        raw = [
            (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("2606:4700::1", 443, 0, 0)),
            (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("2606:4700::2", 443, 0, 0)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("104.21.6.205", 443)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("172.67.135.66", 443)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("104.21.6.205", 443)),  # 重复去重
        ]
        # 第 0 次尝试：仅 IPv4，跳过高丢包 IPv6
        a0 = pc._select_ordered_addrinfos(raw, attempt_index=0, prefer_ipv4=True, include_ipv6=False)
        self.assertEqual([x[4][0] for x in a0], ["104.21.6.205", "172.67.135.66"])

        # 第 1 次尝试（末次兜底）：IPv4 轮换优先次节点，尾部最多附 1 个 IPv6
        a1 = pc._select_ordered_addrinfos(raw, attempt_index=1, prefer_ipv4=True, include_ipv6=True)
        self.assertEqual([x[4][0] for x in a1], ["172.67.135.66", "104.21.6.205", "2606:4700::1"])

        # 纯 IPv6 环境下正常保留 IPv6
        only_v6 = [x for x in raw if x[0] == socket.AF_INET6]
        av6 = pc._select_ordered_addrinfos(only_v6, attempt_index=0, prefer_ipv4=True, include_ipv6=False)
        self.assertEqual([x[4][0] for x in av6], ["2606:4700::1", "2606:4700::2"])

    def test_retries_pre_send_error_but_never_retries_post_read_timeout(self):
        import urllib.error
        import urllib.request
        from unittest.mock import MagicMock, patch
        import platform_compat as pc

        req = urllib.request.Request("https://api.614614614.xyz/api/feedback", data=b"{}", method="POST")

        # 1) 发包前建连/TLS 握手失败：即便 retry_on_read_timeout=False 也必须自动重试成功
        calls = {"n": 0}
        fake_resp = MagicMock()

        def _opener_pre_send(*_args, **_kwargs):
            m = MagicMock()

            def _open(_req, timeout=None):
                calls["n"] += 1
                if calls["n"] == 1:
                    raise urllib.error.URLError(pc._PreSendConnectError("tls handshake timeout"))
                return fake_resp

            m.open.side_effect = _open
            return m

        with (
            patch.object(pc, "_has_active_proxy_for_url", return_value=False),
            patch.object(pc.urllib.request, "build_opener", side_effect=_opener_pre_send),
            patch.object(pc.time, "sleep", return_value=None),
        ):
            res = pc.open_url_resilient(req, timeout=15.0, max_attempts=2, retry_on_read_timeout=False)
            self.assertIs(res, fake_resp)
            self.assertEqual(calls["n"], 2)

        # 2) 发包后读取超时：非幂等 POST (retry_on_read_timeout=False) 严禁重发，防重复建 Issue
        calls_post = {"n": 0}

        def _opener_read_to(*_args, **_kwargs):
            m = MagicMock()

            def _open(_req, timeout=None):
                calls_post["n"] += 1
                raise TimeoutError("The read operation timed out")

            m.open.side_effect = _open
            return m

        with (
            patch.object(pc, "_has_active_proxy_for_url", return_value=False),
            patch.object(pc.urllib.request, "build_opener", side_effect=_opener_read_to),
            patch.object(pc.time, "sleep", return_value=None),
        ):
            with self.assertRaises(TimeoutError):
                pc.open_url_resilient(req, timeout=15.0, max_attempts=3, retry_on_read_timeout=False)
            self.assertEqual(calls_post["n"], 1)

        # 3) 幂等 GET (retry_on_read_timeout=True) 遇读超时正常自动重试至成功
        calls_get = {"n": 0}

        def _opener_get_retry(*_args, **_kwargs):
            m = MagicMock()

            def _open(_req, timeout=None):
                calls_get["n"] += 1
                if calls_get["n"] == 1:
                    raise TimeoutError("The read operation timed out")
                return fake_resp

            m.open.side_effect = _open
            return m

        get_req = urllib.request.Request("https://api.614614614.xyz/manifest.json", method="GET")
        with (
            patch.object(pc, "_has_active_proxy_for_url", return_value=False),
            patch.object(pc.urllib.request, "build_opener", side_effect=_opener_get_retry),
            patch.object(pc.time, "sleep", return_value=None),
        ):
            res = pc.open_url_resilient(get_req, timeout=10.0, max_attempts=2, retry_on_read_timeout=True)
            self.assertIs(res, fake_resp)
            self.assertEqual(calls_get["n"], 2)

        # 4) fetch_url_resilient：覆盖 read() 阶段超时自动重试 + 自动 gzip 解压
        import zlib

        gz_body = zlib.compress(b'{"ok":true}', level=6, wbits=16 + zlib.MAX_WBITS)
        calls_fetch = {"n": 0}

        def _opener_fetch(*_args, **_kwargs):
            m = MagicMock()

            def _open(_req, timeout=None):
                calls_fetch["n"] += 1
                cm = MagicMock()
                resp = MagicMock()
                resp.status = 200
                resp.headers = {"Content-Encoding": "gzip"}
                if calls_fetch["n"] == 1:
                    resp.read.side_effect = TimeoutError("body read timed out")
                else:
                    resp.read.return_value = gz_body
                cm.__enter__.return_value = resp
                cm.__exit__.return_value = False
                return cm

            m.open.side_effect = _open
            return m

        with (
            patch.object(pc, "_has_active_proxy_for_url", return_value=False),
            patch.object(pc.urllib.request, "build_opener", side_effect=_opener_fetch),
            patch.object(pc.time, "sleep", return_value=None),
        ):
            st, _hdrs, raw = pc.fetch_url_resilient(
                urllib.request.Request("https://api.614614614.xyz/manifest.json", method="GET"),
                timeout=10.0,
                max_attempts=3,
                retry_on_read_timeout=True,
            )
            self.assertEqual(st, 200)
            self.assertEqual(raw, b'{"ok":true}')
            self.assertEqual(calls_fetch["n"], 2)

    def test_remote_urgency_hud_hint_and_notice_roundtrip(self):
        """验证 manifest.json 可选 urgency / hud_hint / notice 的生成、解析与无更新态公告透传。"""
        # 1) parse_remote_notice 兼容纯串、字典与非法值
        n_str = updater.parse_remote_notice("  12/24 新剧本适配赶工中  ")
        self.assertEqual(n_str["text"], "12/24 新剧本适配赶工中")
        self.assertEqual(n_str["tag"], "赛季快报")
        self.assertEqual(n_str["level"], "info")

        n_obj = updater.parse_remote_notice({
            "text": "12/24 新剧本「雪原越冬合训」适配中",
            "hud_text": "新剧本适配中 · 发版自动提醒",
            "tag": "新赛季",
            "level": "warn",
        })
        self.assertEqual(n_obj["tag"], "新赛季")
        self.assertEqual(n_obj["hud_text"], "新剧本适配中 · 发版自动提醒")
        self.assertEqual(n_obj["level"], "warn")
        self.assertEqual(updater.parse_remote_notice(""), {})
        self.assertEqual(updater.parse_remote_notice(None), {})

        # 2) build_update_bundle 透传 update_urgency / update_hud_hint / remote_notice 并由 check_for_updates 正确解析
        with tempfile.TemporaryDirectory() as td:
            repo_dir = os.path.join(td, "repo")
            dist_dir = os.path.join(td, "dist")
            os.makedirs(os.path.join(repo_dir, "src"), exist_ok=True)
            os.makedirs(os.path.join(repo_dir, "config"), exist_ok=True)
            os.makedirs(os.path.join(repo_dir, "dashboard"), exist_ok=True)
            os.makedirs(os.path.join(repo_dir, "strategies"), exist_ok=True)
            os.makedirs(os.path.join(repo_dir, "data", "hoopgirls", "heads"), exist_ok=True)
            with open(os.path.join(repo_dir, "src", "win_launcher.py"), "w", encoding="utf-8") as f:
                f.write("X = 1\n")
            with open(os.path.join(repo_dir, "config", "app_meta.json"), "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "app_name": "HoopCoach",
                        "version": "v0.28.0",
                        "runtime_version": "rt1",
                        "github_repo": "EjuneG/HoopCoach",
                        "update_urgency": "high",
                        "update_hud_hint": "新剧本训练与小灯适配已上线",
                        "remote_notice": {
                            "text": "12/24 新剧本适配赶工中，保持开启将自动提示",
                            "hud_text": "新剧本适配赶工中 · 发版后自动提醒",
                            "tag": "赛季快报",
                        },
                    },
                    f,
                    ensure_ascii=False,
                )

            out = build_update_bundle.build_all(
                repo_root=repo_dir,
                dist_dir=dist_dir,
                version="v0.28.0",
                repo="EjuneG/HoopCoach",
                notes="- 新剧本首版适配",
            )
            with open(out["manifest_path"], "r", encoding="utf-8") as f:
                mf = json.load(f)
            self.assertEqual(mf.get("urgency"), "high")
            self.assertEqual(mf.get("hud_hint"), "新剧本训练与小灯适配已上线")
            self.assertIsInstance(mf.get("notice"), dict)

            srv, base_url = _start_local_http_server(dist_dir)
            try:
                # 场景 A：本地旧版 v0.27.4 -> 发现 high 级新版 + hud_hint
                res_up = updater.check_for_updates(
                    meta={
                        "version": "v0.27.4",
                        "runtime_version": "rt1",
                        "github_repo": "EjuneG/HoopCoach",
                        "manifest_proxy_url": f"{base_url}/manifest.json",
                    },
                    base_dir=repo_dir,
                )
                self.assertTrue(res_up.ok)
                self.assertTrue(res_up.has_update)
                self.assertEqual(res_up.urgency, "high")
                self.assertEqual(res_up.hud_hint, "新剧本训练与小灯适配已上线")

                # 场景 B：本地已是 v0.28.0 -> has_update=False 但仍透传远端 notice
                res_same = updater.check_for_updates(
                    meta={
                        "version": "v0.28.0",
                        "runtime_version": "rt1",
                        "github_repo": "EjuneG/HoopCoach",
                        "manifest_proxy_url": f"{base_url}/manifest.json",
                    },
                    base_dir=repo_dir,
                )
                self.assertTrue(res_same.ok)
                self.assertFalse(res_same.has_update)
                self.assertEqual(res_same.notice.get("tag"), "赛季快报")
                self.assertIn("新剧本适配赶工中", res_same.notice.get("text", ""))
            finally:
                srv.shutdown()
                srv.server_close()

    def test_urgency_scoped_to_version_prevents_sticky_high(self) -> None:
        """高优重要更新应绑定单版版本号，跨版本构建或发版时自动复位为 normal。"""
        # 1) build_update_bundle 解析规则：仅当 update_urgency_version 精确匹配或旧配置同版本时才为 high
        self.assertEqual(
            build_update_bundle._resolve_manifest_urgency(
                {"version": "v0.28.0", "update_urgency": "high", "update_urgency_version": "v0.28.0"},
                "v0.28.0",
            ),
            "high",
        )
        self.assertEqual(
            build_update_bundle._resolve_manifest_urgency(
                {"version": "v0.29.0", "update_urgency": "high", "update_urgency_version": "v0.28.0"},
                "v0.29.0",
            ),
            "normal",
        )
        self.assertEqual(
            build_update_bundle._resolve_manifest_urgency(
                {"version": "v0.28.0", "update_urgency": "high"},
                "v0.29.0",
            ),
            "normal",
        )
        self.assertEqual(
            build_update_bundle._resolve_manifest_urgency(
                {"version": "v0.30.0", "update_urgency": "normal"},
                "v0.30.0",
            ),
            "normal",
        )

        # 2) release_public._sync_local_app_meta（仅私有主仓存在时验证）
        release_script = os.path.join(ROOT_DIR, "scripts", "release_public.py")
        if os.path.isfile(release_script):
            import release_public

            with tempfile.TemporaryDirectory() as td:
                os.makedirs(os.path.join(td, "config"), exist_ok=True)
                orig_root = release_public.ROOT_DIR
                try:
                    release_public.ROOT_DIR = td
                    meta_file = os.path.join(td, "config", "app_meta.json")
                    # 显式开启 v0.40.0 高优重要更新
                    release_public._sync_local_app_meta("v0.40.0", "EjuneG/HoopCoach", "rt1", "跨赛季首版", urgency="high")
                    with open(meta_file, "r", encoding="utf-8") as f:
                        m1 = json.load(f)
                    self.assertEqual(m1.get("update_urgency"), "high")
                    self.assertEqual(m1.get("update_urgency_version"), "v0.40.0")

                    # 同版本二次同步（例如预检后补 --push）不传 urgency 时保留同版锁定的 high
                    release_public._sync_local_app_meta("v0.40.0", "EjuneG/HoopCoach", "rt1", "跨赛季首版", urgency="")
                    with open(meta_file, "r", encoding="utf-8") as f:
                        m2 = json.load(f)
                    self.assertEqual(m2.get("update_urgency"), "high")
                    self.assertEqual(m2.get("update_urgency_version"), "v0.40.0")

                    # 跨到下一版 v0.40.1 且未传 --urgency high -> 自动归位 normal 并清理绑定版本号
                    release_public._sync_local_app_meta("v0.40.1", "EjuneG/HoopCoach", "rt1", "常规优化", urgency="")
                    with open(meta_file, "r", encoding="utf-8") as f:
                        m3 = json.load(f)
                    self.assertEqual(m3.get("update_urgency"), "normal")
                    self.assertNotIn("update_urgency_version", m3)

                    # 手工遗留无版本号绑定的旧 high -> 同步新版本时自动归位 normal
                    m3["update_urgency"] = "high"
                    with open(meta_file, "w", encoding="utf-8") as f:
                        json.dump(m3, f)
                    release_public._sync_local_app_meta("v0.40.2", "EjuneG/HoopCoach", "rt1", "日常修复", urgency="")
                    with open(meta_file, "r", encoding="utf-8") as f:
                        m4 = json.load(f)
                    self.assertEqual(m4.get("update_urgency"), "normal")
                    self.assertNotIn("update_urgency_version", m4)
                finally:
                    release_public.ROOT_DIR = orig_root

    def test_silent_recheck_reuses_verified_missing_assets_without_rescan(self) -> None:
        """静默复查同一新版与同一 assets_hash 时应复用缺图清单，跳过重复拉取 assets_manifest 与重算本地 PNG 哈希。"""
        with tempfile.TemporaryDirectory() as td:
            repo_dir = os.path.join(td, "repo")
            dist_dir = os.path.join(td, "dist")
            client_dir = os.path.join(td, "client")
            os.makedirs(os.path.join(repo_dir, "src"), exist_ok=True)
            os.makedirs(os.path.join(repo_dir, "config"), exist_ok=True)
            os.makedirs(os.path.join(repo_dir, "dashboard"), exist_ok=True)
            os.makedirs(os.path.join(repo_dir, "strategies"), exist_ok=True)
            os.makedirs(os.path.join(repo_dir, "data", "hoopgirls", "heads"), exist_ok=True)
            os.makedirs(os.path.join(client_dir, "data", "hoopgirls", "heads"), exist_ok=True)

            with open(os.path.join(repo_dir, "src", "win_launcher.py"), "w", encoding="utf-8") as f:
                f.write("X = 2\n")
            with open(os.path.join(repo_dir, "data", "hoopgirls", "heads", "new_char.png"), "wb") as f:
                f.write(b"\x89PNG\r\n\x1a\nNEW_ICON_DATA")

            out = build_update_bundle.build_all(
                repo_root=repo_dir,
                dist_dir=dist_dir,
                version="v0.29.0",
                repo="EjuneG/HoopCoach",
                notes="- 新增图片",
            )
            srv, base_url = _start_local_http_server(dist_dir)
            try:
                # 改写 manifest.json 中 assets_manifest.url 指向本地测试服务器
                with open(out["manifest_path"], "r", encoding="utf-8") as f:
                    mf = json.load(f)
                mf["assets_manifest"]["url"] = f"{base_url}/assets_manifest.json"
                with open(out["manifest_path"], "w", encoding="utf-8") as f:
                    json.dump(mf, f, ensure_ascii=False)

                client_meta = {
                    "version": "v0.28.0",
                    "runtime_version": mf["runtime_version"],
                    "github_repo": "EjuneG/HoopCoach",
                    "manifest_proxy_url": f"{base_url}/manifest.json",
                }

                # 首次检查：拉取 assets_manifest 并扫描缺图，标记 assets_checked=True
                res1 = updater.check_for_updates(meta=client_meta, base_dir=client_dir)
                self.assertTrue(res1.ok)
                self.assertTrue(res1.has_update)
                self.assertTrue(res1.assets_checked)
                self.assertEqual(len(res1.missing_assets), 1)
                self.assertEqual(res1.missing_assets[0].rel_path, "data/hoopgirls/heads/new_char.png")

                # 再次静默复查（携带 previous_result=res1）：绝不调用 compute_missing_assets，且只发 1 次 manifest 请求
                with mock.patch.object(
                    updater, "compute_missing_assets", side_effect=AssertionError("不应重复扫描本地图片")
                ), mock.patch.object(
                    updater, "_http_fetch_bytes", wraps=updater._http_fetch_bytes
                ) as m_fetch:
                    res2 = updater.check_for_updates(
                        meta=client_meta,
                        base_dir=client_dir,
                        previous_result=res1,
                    )
                self.assertTrue(res2.ok)
                self.assertTrue(res2.has_update)
                self.assertTrue(res2.assets_checked)
                self.assertEqual(m_fetch.call_count, 1)
                self.assertEqual(res2.missing_assets, res1.missing_assets)
                self.assertEqual(res2.total_download_bytes, res1.total_download_bytes)

                # 若上次图片清单拉取曾失败（assets_checked=False），则下次复查仍会正常重拉并扫描
                res_unchecked = updater.UpdateCheckResult(
                    ok=True,
                    has_update=True,
                    mode="patch",
                    latest_version=res1.latest_version,
                    assets_hash=res1.assets_hash,
                    assets_checked=False,
                )
                with mock.patch.object(
                    updater, "_http_fetch_bytes", wraps=updater._http_fetch_bytes
                ) as m_fetch_retry:
                    res3 = updater.check_for_updates(
                        meta=client_meta,
                        base_dir=client_dir,
                        previous_result=res_unchecked,
                    )
                self.assertTrue(res3.assets_checked)
                self.assertEqual(m_fetch_retry.call_count, 2)
                self.assertEqual(len(res3.missing_assets), 1)
            finally:
                srv.shutdown()
                srv.server_close()

    def test_patch_zip_includes_sponsor_qr_and_dialogs_omit_sponsor_btn(self):
        # 1. 热更包自动纳入 wechat_reward.jpg，保障老用户热更即可离线显示赞赏码（由控制台底栏「支持作者」入口使用）
        with tempfile.TemporaryDirectory(prefix="lqsn_patch_qr_") as tmp:
            os.makedirs(os.path.join(tmp, "packaging", "assets", "site"), exist_ok=True)
            for name in ("wechat_reward.jpg", "alipay_qr.jpg"):
                with open(os.path.join(tmp, "packaging", "assets", "site", name), "wb") as f:
                    f.write(b"\xff\xd8\xff\xe0FAKE_QR_JPG")
            patch_zip = os.path.join(tmp, "patch.zip")
            build_update_bundle.build_patch_zip(tmp, patch_zip, {"version": "v0.33.1"})
            with zipfile.ZipFile(patch_zip, "r") as zf:
                names = set(zf.namelist())
                self.assertIn("packaging/assets/site/wechat_reward.jpg", names)
                self.assertIn("packaging/assets/site/alipay_qr.jpg", names)

        # 2. 更新对话框与更新日志弹窗不再显示「请喝咖啡」赞赏入口（统一仅保留控制台右下角「支持作者」）
        if updater.tk is None:
            return
        ensure_offscreen_tk_display()
        try:
            root = updater.tk.Tk()
            root.withdraw()
        except Exception:
            return

        def _collect_texts(widget) -> list[str]:
            out: list[str] = []
            try:
                txt = widget.cget("text")
                if txt:
                    out.append(str(txt))
            except Exception:
                pass
            for child in widget.winfo_children():
                out.extend(_collect_texts(child))
            return out

        try:
            win_cl = updater.open_changelog_dialog(
                root,
                {"version": "v0.33.1", "github_repo": "EjuneG/HoopCoach", "release_notes": "- 测试条目"},
                grab_modal=False,
            )
            self.assertIsNotNone(win_cl)
            self.assertFalse(hasattr(win_cl, "_btn_sponsor"))
            self.assertFalse(any("咖啡" in t or "支持作者" in t for t in _collect_texts(win_cl)))
            win_cl.destroy()
            win_cl = None

            res_upd = updater.UpdateCheckResult(
                ok=True,
                has_update=True,
                mode="patch",
                current_version="v0.33.0",
                latest_version="v0.33.1",
                notes="- 热更测试",
                release_page_url="https://github.com/EjuneG/HoopCoach/releases/tag/v0.33.1",
                total_download_bytes=600_000,
                patch_bytes=600_000,
            )
            win_up = updater.open_update_dialog(
                root,
                res_upd,
                grab_modal=False,
            )
            self.assertIsNotNone(win_up)
            self.assertFalse(hasattr(win_up, "_btn_sponsor"))
            self.assertFalse(any("咖啡" in t or "支持作者" in t for t in _collect_texts(win_up)))
            win_up.destroy()
            win_up = None
        finally:
            try:
                root.destroy()
            except Exception:
                pass
            del root
            import gc

            gc.collect()


if __name__ == "__main__":
    unittest.main()
