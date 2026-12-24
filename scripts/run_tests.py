#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
scripts/run_tests.py — 分层测试运行器（公开核心快速集 --fast / 全仓全量集 --all）

设计目标：
1. `--fast`（默认）：读取 `packaging/release_manifest.json -> public_tests`（或公开测试回退集），
   规避私有重型测试（如 test_phase15_driver），默认分片并行（确保 ≤25s 极速门禁，亦支持 `--jobs 1` 串行）；
2. `--all`：执行全仓 `tests/test_*.py` 发现测试；
3. `--list`：仅打印当前模式将运行的测试文件清单，不实际执行。
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
import re
import shutil
import subprocess
import sys
import time
import unittest

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(ROOT_DIR, "src")
TESTS_DIR = os.path.join(ROOT_DIR, "tests")
MANIFEST_PATH = os.path.join(ROOT_DIR, "packaging", "release_manifest.json")

# 仅在 release_manifest.json 尚未落盘或导出仓无 manifest 时作为回退
PRIVATE_ONLY_TESTS = {
    "test_anti_spam_guard.py",
    "test_notify_discord_release.py",
    "test_public_packaging.py",
    "test_skill_ocr_learner.py",
    "test_worker_github_app.py",
}

# 估算单文件耗时权重（秒），基于实测校准用于均衡分片
ESTIMATED_WEIGHT_SEC = {
    "test_roster_detail_parser.py": 12.9,
    "test_win_launcher_readiness.py": 11.6,
    "test_dashboard_api.py": 11.4,
    "test_dashboard_compat.py": 9.2,
    "test_gacha_visual_parser.py": 8.6,
    "test_engineering_guards.py": 5.1,
    "test_note_auto_capture.py": 5.1,
    "test_note_card_parser.py": 3.8,
    "test_public_packaging.py": 3.8,
    "test_non_training_archetypes.py": 3.3,
    "test_updater.py": 2.8,
    "test_p0_web_and_scanner.py": 2.6,
    "test_note_scan_session.py": 2.3,
    "test_note_visual_scanner.py": 2.2,
    "test_integration_p1bc_p2.py": 2.1,
    "test_roster_visual_scanner.py": 2.1,
    "test_cloud_sync.py": 2.0,
    "test_analyzer_regression.py": 1.8,
    "test_equip_visual_scanner.py": 1.7,
    "test_local_ocr.py": 1.5,
    "test_blizzard_ev.py": 1.5,
    "test_win_hud_interactions.py": 1.3,
    "test_notify_discord_release.py": 1.2,
    "test_blizzard_archive_replayer.py": 1.0,
    "test_pool_auto_sync.py": 1.0,
    "test_feedback_v2.py": 0.8,
    "test_skill_advisor_v2.py": 0.8,
    "test_v0120_stranger_friendly.py": 0.8,
    "test_daily_tracker.py": 0.7,
    "test_bootstrap_rollback.py": 0.7,
    "test_ev_audit_fixes.py": 0.6,
}


def _ensure_sys_path() -> None:
    for p in (TESTS_DIR, SRC_DIR, ROOT_DIR):
        if p not in sys.path:
            sys.path.insert(0, p)


def resolve_fast_test_files() -> list[str]:
    """解析公开核心快速测试文件列表（只返回磁盘实际存在的 test_*.py）。"""
    candidates: list[str] = []
    if os.path.isfile(MANIFEST_PATH):
        try:
            with open(MANIFEST_PATH, "r", encoding="utf-8") as f:
                manifest = json.load(f)
            raw_list = manifest.get("public_tests")
            if isinstance(raw_list, list) and raw_list:
                candidates = [str(x).replace("\\", "/") for x in raw_list]
        except Exception:
            candidates = []

    if not candidates:
        candidates = sorted(
            f"tests/{name}"
            for name in os.listdir(TESTS_DIR)
            if name.startswith("test_") and name.endswith(".py") and name not in PRIVATE_ONLY_TESTS
        )

    out: list[str] = []
    for rel in candidates:
        base = os.path.basename(rel)
        if not (base.startswith("test_") and base.endswith(".py")):
            continue
        full = os.path.join(ROOT_DIR, rel)
        if os.path.isfile(full):
            out.append(rel)
    return sorted(set(out))


def build_suite(mode: str) -> tuple[unittest.TestSuite, list[str]]:
    _ensure_sys_path()
    loader = unittest.TestLoader()
    if mode == "all":
        all_files = sorted(
            f"tests/{name}"
            for name in os.listdir(TESTS_DIR)
            if name.startswith("test_") and name.endswith(".py")
        )
        suite = loader.discover(start_dir=TESTS_DIR, pattern="test_*.py", top_level_dir=TESTS_DIR)
        return suite, all_files

    fast_files = resolve_fast_test_files()
    suite = unittest.TestSuite()
    for rel in fast_files:
        mod_name = os.path.splitext(os.path.basename(rel))[0]
        suite.addTests(loader.loadTestsFromName(mod_name))
    return suite, fast_files


def _partition_files(files: list[str], jobs: int) -> list[list[str]]:
    """按估算耗时贪心均衡切分测试文件（全部 Dashboard 测试已隔离，无需串行锁组）。"""
    n = max(1, min(jobs, len(files)))
    if n == 1:
        return [list(files)]

    shards: list[list[str]] = [[] for _ in range(n)]
    loads = [0.0 for _ in range(n)]

    ordered = sorted(files, key=lambda r: ESTIMATED_WEIGHT_SEC.get(os.path.basename(r), 0.6), reverse=True)
    for rel in ordered:
        idx = min(range(n), key=lambda i: loads[i])
        shards[idx].append(rel)
        loads[idx] += ESTIMATED_WEIGHT_SEC.get(os.path.basename(rel), 0.6)

    return [s for s in shards if s]


def _run_shard_subprocess(shard_files: list[str], verbose: bool) -> tuple[int, int, int, str]:
    cmd = [sys.executable, "-m", "unittest", *shard_files]
    if verbose:
        cmd.append("-v")
    env = os.environ.copy()
    existing_pp = env.get("PYTHONPATH", "")
    extra_pp = os.pathsep.join([TESTS_DIR, SRC_DIR, ROOT_DIR])
    env["PYTHONPATH"] = f"{extra_pp}{os.pathsep}{existing_pp}" if existing_pp else extra_pp

    proc = subprocess.run(cmd, cwd=ROOT_DIR, env=env, capture_output=True, text=True)
    output = (proc.stdout or "") + (proc.stderr or "")
    ran = 0
    skipped = 0
    m_ran = re.search(r"Ran\s+(\d+)\s+test", output)
    if m_ran:
        ran = int(m_ran.group(1))
    m_skip = re.search(r"skipped=(\d+)", output)
    if m_skip:
        skipped = int(m_skip.group(1))
    return proc.returncode, ran, skipped, output


def _reexec_under_xvfb_if_needed(argv: list[str] | None) -> int | None:
    """Linux 桌面下自动将 GUI/Tk 测试隔离至后台 Xvfb，彻底避免测试弹窗抢占宿主屏幕。"""
    if not sys.platform.startswith("linux"):
        return None
    if os.environ.get("HOOPCOACH_ALLOW_HOST_DISPLAY") == "1":
        return None
    if os.environ.get("HOOPCOACH_XVFB_ACTIVE") == "1" or os.environ.get("OFFSCREEN_UI_ACTIVE") == "1":
        return None
    xvfb = shutil.which("xvfb-run")
    if not xvfb:
        return None
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if "--list" in raw_argv or "-h" in raw_argv or "--help" in raw_argv:
        return None
    env = os.environ.copy()
    env.pop("WAYLAND_DISPLAY", None)
    env["HOOPCOACH_XVFB_ACTIVE"] = "1"
    cmd = [xvfb, "-a", "-s", "-screen 0 1920x1080x24", sys.executable, os.path.abspath(__file__), *raw_argv]
    return subprocess.run(cmd, cwd=ROOT_DIR, env=env).returncode


def main(argv: list[str] | None = None) -> int:
    reexec_rc = _reexec_under_xvfb_if_needed(argv)
    if reexec_rc is not None:
        return reexec_rc
    parser = argparse.ArgumentParser(description="LQSNCoach 分层单元测试运行器")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--fast", action="store_true", help="仅运行公开核心快速测试集（默认）")
    group.add_argument("--all", action="store_true", help="运行全仓全部 tests/test_*.py")
    parser.add_argument("--jobs", type=int, default=None, help="并发进程分片数（fast 默认 3，all 默认 1）")
    parser.add_argument("--list", action="store_true", help="仅列出选中的测试文件，不执行")
    parser.add_argument("-v", "--verbose", action="store_true", help="详细输出每个测试用例")
    args = parser.parse_args(argv)

    mode = "all" if args.all else "fast"
    if args.list:
        _, files = build_suite(mode)
        print(f"[{mode}] {len(files)} test files:")
        for rel in files:
            print(f"  - {rel}")
        return 0

    if mode == "fast":
        files = resolve_fast_test_files()
        jobs = args.jobs if args.jobs is not None else (3 if len(files) >= 6 else 1)
    else:
        _, files = build_suite("all")
        jobs = args.jobs if args.jobs is not None else 1

    if jobs > 1 and len(files) > 1:
        shards = _partition_files(files, jobs)
        print(f"=== LQSNCoach 测试运行 ({mode}, {len(files)} files, {len(shards)} shards) ===", flush=True)
        t0 = time.monotonic()
        with ThreadPoolExecutor(max_workers=len(shards)) as pool:
            results = list(pool.map(lambda sh: _run_shard_subprocess(sh, args.verbose), shards))
        elapsed = time.monotonic() - t0

        total_ran = sum(r[1] for r in results)
        total_skipped = sum(r[2] for r in results)
        any_fail = any(r[0] != 0 for r in results)
        for idx, (rc, _ran, _skip, out) in enumerate(results):
            if rc != 0 or args.verbose:
                print(f"--- Shard {idx + 1}/{len(shards)} (rc={rc}) ---", flush=True)
                print(out.rstrip(), flush=True)
        status_word = "FAILED" if any_fail else "OK"
        print(
            f"=== 完成 ({mode}): {status_word} | ran={total_ran}, skipped={total_skipped}, elapsed={elapsed:.2f}s ===",
            flush=True,
        )
        return 1 if any_fail else 0

    print(f"=== LQSNCoach 测试加载 ({mode}, {len(files)} files) ===", flush=True)
    suite, files = build_suite(mode)
    print(f"=== LQSNCoach 测试运行 ({mode}, {len(files)} files) ===", flush=True)
    t0 = time.monotonic()
    runner = unittest.TextTestRunner(verbosity=2 if args.verbose else 1)
    result = runner.run(suite)
    elapsed = time.monotonic() - t0
    skipped = len(result.skipped)
    failed = len(result.failures) + len(result.errors)
    print(
        f"=== 完成 ({mode}): ran={result.testsRun}, failed={failed}, skipped={skipped}, elapsed={elapsed:.2f}s ===",
        flush=True,
    )
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
