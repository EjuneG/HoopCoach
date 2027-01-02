#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
scripts/run_tests.py — 分层测试运行器（--fast / --all / --ocr / --changed）

设计目标：
1. `--fast`（默认）：读取 `packaging/release_manifest.json -> public_tests`（或公开测试回退集），
   默认跳过 4 份实图 OCR/视觉集成用例（注入 `LQSN_SKIP_REAL_OCR=1`，可传 `--with-ocr` 开启），
   若本机已装 `ruff` 则前置执行秒级静态检查（可传 `--no-ruff` 跳过），并按校准权重多进程均衡分片；
2. `--all`：执行全仓 `tests/test_*.py`（始终运行实图 OCR），默认多进程均衡分片；
3. `--ocr`：仅运行 4 份实图 OCR/视觉集成测试文件（强制 `LQSN_SKIP_REAL_OCR=0`）；
4. `--changed [BASE_REF]`：基于 `git diff --name-only`（含暂存与未暂存，传 ref 时加 `BASE_REF..HEAD`）
   仅运行受影响的测试子集；涉及核心基础设施或无法判定时安全回退至全量 `--fast`；
5. `--list`：仅打印当前模式将运行的测试文件清单，不实际执行。
"""

from __future__ import annotations

import argparse
import ast
from concurrent.futures import ThreadPoolExecutor
import fnmatch
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(ROOT_DIR, "src")
TESTS_DIR = os.path.join(ROOT_DIR, "tests")
MANIFEST_PATH = os.path.join(ROOT_DIR, "packaging", "release_manifest.json")
_WEIGHT_CACHE_PATH = os.path.join(tempfile.gettempdir(), "lqsncoach_test_weights.json")

# 仅在 release_manifest.json 尚未落盘或导出仓无 manifest 时作为回退
PRIVATE_ONLY_TESTS = {
    "test_anti_spam_guard.py",
    "test_auto_fuse_crowd_dict.py",
    "test_card_swap.py",
    "test_check_upstream_diff.py",
    "test_crowd_ui_cli.py",
    "test_ev_golden_gate.py",
    "test_hud_bookmark.py",
    "test_issue_triage.py",
    "test_log_index.py",
    "test_notify_discord_release.py",
    "test_profile_advisors_and_dashboard.py",
    "test_public_packaging.py",
    "test_skill_ocr_learner.py",
    "test_sync_manifest_and_release.py",
    "test_triage_release_ops.py",
    "test_turn_debug_and_ev_diff.py",
    "test_weekly_ops.py",
    "test_worker_deploy_guard.py",
    "test_worker_github_app.py",
}

REAL_OCR_TEST_FILES = (
    "tests/test_roster_detail_parser.py",
    "tests/test_gacha_visual_parser.py",
    "tests/test_note_auto_capture.py",
    "tests/test_roster_visual_scanner.py",
)

_THREAD_LIMIT_ENV_VARS = (
    "OMP_NUM_THREADS",
    "OPENBLAS_NUM_THREADS",
    "MKL_NUM_THREADS",
    "NUMEXPR_NUM_THREADS",
)

# 估算单文件/单测试类耗时权重（秒），基于实测校准用于均衡分片；运行时会叠合临时目录中的实测缓存
ESTIMATED_WEIGHT_SEC = {
    "test_blizzard_ev.py": 13.0,
    "test_blizzard_ev.TestSnowfieldTrainingShopEvThreeKnives": 4.0,
    "test_blizzard_ev.TestSnowfieldTrainingShopEvThreeKnives.test_ch6_training_keep_gold_cross_week_monotone_concave_and_diner_deduct": 3.7,
    "test_blizzard_ev.TestBlizzardSnowLanternEconomyAndBlindGasha": 6.9,
    "test_blizzard_ev.TestBlizzardStoreW6R48AndWorkTips": 2.5,
    "test_win_launcher_readiness.py": 14.0,
    "test_win_launcher_readiness.TestWinLauncherReadiness.test_hidpi_pill_height_focus_header_and_card3_status_no_overlap": 4.3,
    "test_win_launcher_readiness.TestWinLauncherReadiness.test_dark_theme_tri_state_palette_persistence_and_live_switch": 2.0,
    "test_win_launcher_readiness.TestWinLauncherReadiness.test_update_banner_no_auto_popup_and_hud_sync": 1.7,
    "test_win_launcher_readiness.TestWinLauncherReadiness.test_v2_console_ux_chips_toggle_and_missing_dir_prompt": 1.3,
    "test_win_launcher_readiness.TestWinLauncherReadiness.test_feedback_v2_context_theme_mascot_and_capture": 1.3,
    "test_win_launcher_readiness.TestWinLauncherReadiness.test_preview_ui_real_tk_boot_smoke": 1.2,
    "test_win_launcher_readiness.TestWinLauncherReadiness.test_initial_window_height_tracks_home_tab_only": 1.1,
    "test_dashboard_api.py": 2.1,
    "test_engineering_guards.py": 8.3,
    "test_profile_cloud_sync.py": 0.3,
    "test_note_card_parser.py": 5.5,
    "test_note_auto_capture.py": 5.1,
    "test_non_training_archetypes.py": 4.2,
    "test_roster_detail_parser.py": 4.2,
    "test_note_scan_session.py": 3.8,
    "test_public_packaging.py": 3.8,
    "test_note_visual_scanner.py": 3.0,
    "test_updater.py": 2.8,
    "test_http_scorer_client.py": 0.6,
    "test_dashboard_compat.py": 2.4,
    "test_p0_web_and_scanner.py": 2.6,
    "test_analyzer_regression.py": 2.2,
    "test_integration_p1bc_p2.py": 2.1,
    "test_cloud_sync.py": 2.0,
    "test_win_hud_interactions.py": 1.9,
    "test_roster_visual_scanner.py": 1.8,
    "test_equip_visual_scanner.py": 1.7,
    "test_blizzard_archive_replayer.py": 1.5,
    "test_local_ocr.py": 1.5,
    "test_pool_auto_sync.py": 1.2,
    "test_notify_discord_release.py": 1.2,
    "test_feedback_v2.py": 1.0,
    "test_gacha_visual_parser.py": 0.9,
    "test_store_visual_parser.py": 0.9,
    "test_unknown_season_survival.py": 1.2,
    "test_cache_invalidation_invariants.py": 1.1,
    "test_bootstrap_rollback.py": 0.8,
    "test_hud_render.py": 0.8,
    "test_skill_advisor_v2.py": 0.8,
    "test_v0120_stranger_friendly.py": 0.8,
    "test_daily_tracker.py": 0.7,
    "test_ev_audit_fixes.py": 0.7,
}

# 实图 OCR 启用时叠加的额外耗时权重，避免 --all / --with-ocr 失衡
_REAL_OCR_EXTRA_WEIGHT_SEC = {
    "test_roster_detail_parser.py": 8.8,
    "test_gacha_visual_parser.py": 6.6,
    "test_note_auto_capture.py": 1.5,
    "test_roster_visual_scanner.py": 1.0,
}

# 超大单文件在并发分片时自动按 TestCase 类展开，消除 21s 关键路径长尾
_CLASS_SPLIT_CANDIDATES = {"tests/test_blizzard_ev.py"}

# 极重单测试类（无 setUpClass/tearDownClass）在并发分片时按 test_* 方法展开
_METHOD_SPLIT_CANDIDATES = {
    "tests/test_win_launcher_readiness.py",
    "test_blizzard_ev.TestSnowfieldTrainingShopEvThreeKnives",
}

_DOC_ONLY_EXTENSIONS = (".md", ".txt", ".rst", ".png", ".jpg", ".jpeg", ".gif", ".svg", ".ico", ".webp")
_DOC_ONLY_PREFIXES = ("ai/", "docs/", ".github/", "screenshots/")

# 触及这些路径时安全回退至全量 --fast
_CORE_INFRA_EXACT = {
    "pyproject.toml",
    "requirements.txt",
    "src/platform_compat.py",
    "src/live_coach.py",
    "src/coach_catalogs.py",
    "tests/helpers.py",
    "tests/conftest.py",
}


def _ensure_sys_path() -> None:
    for p in (TESTS_DIR, SRC_DIR, ROOT_DIR):
        if p not in sys.path:
            sys.path.insert(0, p)


def _default_jobs(mode: str, file_count: int) -> int:
    cpu = os.cpu_count() or 4
    if file_count <= 1:
        return 1
    if mode == "all":
        return min(file_count, min(6, max(2, cpu // 2)))
    if mode == "ocr":
        return min(file_count, min(4, max(1, cpu // 2)))
    # fast / changed
    if file_count < 6:
        return min(file_count, max(1, min(3, file_count)))
    return min(file_count, min(10, max(3, cpu // 2)))


def _build_child_env(skip_real_ocr: bool, base_env: dict[str, str] | None = None) -> dict[str, str]:
    env = dict(os.environ if base_env is None else base_env)
    existing_pp = env.get("PYTHONPATH", "")
    extra_pp = os.pathsep.join([TESTS_DIR, SRC_DIR, ROOT_DIR])
    env["PYTHONPATH"] = f"{extra_pp}{os.pathsep}{existing_pp}" if existing_pp else extra_pp
    for key in _THREAD_LIMIT_ENV_VARS:
        env.setdefault(key, "1")
    env["LQSN_SKIP_REAL_OCR"] = "1" if skip_real_ocr else "0"
    return env


def _weight_key(target: str) -> str:
    return target if not target.endswith(".py") and "." in target else os.path.basename(target)


def _default_weight(target: str) -> float:
    return 0.1 if (not target.endswith(".py") and target.count(".") >= 2) else 0.6


def _cache_bucket_key(skip_real_ocr: bool) -> str:
    return "fast" if skip_real_ocr else "ocr"


def _sanitize_weight_map(raw: object) -> dict[str, float]:
    out: dict[str, float] = {}
    if not isinstance(raw, dict):
        return out
    for k, v in raw.items():
        if isinstance(k, str) and isinstance(v, (int, float)) and 0.05 <= float(v) <= 300.0:
            out[k] = float(v)
    return out


def _read_weight_cache_buckets() -> dict[str, dict[str, float]]:
    buckets: dict[str, dict[str, float]] = {"fast": {}, "ocr": {}}
    try:
        with open(_WEIGHT_CACHE_PATH, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except Exception:
        return buckets
    if not isinstance(raw, dict):
        return buckets
    if "fast" in raw or "ocr" in raw:
        buckets["fast"] = _sanitize_weight_map(raw.get("fast"))
        buckets["ocr"] = _sanitize_weight_map(raw.get("ocr"))
    else:
        # 兼容旧版扁平缓存：仅回填 fast 桶，避免历史 --fast 耗时覆盖 --ocr 默认加权
        buckets["fast"] = _sanitize_weight_map(raw)
    return buckets


def _load_cached_weights(skip_real_ocr: bool = True) -> dict[str, float]:
    weights = dict(ESTIMATED_WEIGHT_SEC)
    if not skip_real_ocr:
        for k, extra in _REAL_OCR_EXTRA_WEIGHT_SEC.items():
            weights[k] = weights.get(k, 0.6) + extra
    buckets = _read_weight_cache_buckets()
    weights.update(buckets[_cache_bucket_key(skip_real_ocr)])
    return weights


def _split_class_methods_if_safe(rel_file: str, mod: str, cls_node: ast.ClassDef) -> list[str]:
    """仅在类未定义 setUpClass/tearDownClass 时按 test_* 方法展开。"""
    method_names: list[str] = []
    for item in cls_node.body:
        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if item.name in ("setUpClass", "tearDownClass"):
                return []
            if item.name.startswith("test_"):
                method_names.append(item.name)
    if len(method_names) < 2:
        return []
    return [f"{mod}.{cls_node.name}.{m}" for m in method_names]


def _expand_heavy_test_targets(files: list[str], jobs: int) -> list[str]:
    """并发分片数 >=4 时，对超大文件按类展开、对极重单测试类按 test_* 方法展开以压缩关键路径。"""
    if jobs < 4:
        return list(files)

    # 先对 _CLASS_SPLIT_CANDIDATES 做类级展开
    stage1: list[str] = []
    for rel in files:
        norm = rel.replace("\\", "/")
        if norm not in _CLASS_SPLIT_CANDIDATES:
            stage1.append(rel)
            continue
        full = os.path.join(ROOT_DIR, norm)
        mod = os.path.splitext(os.path.basename(norm))[0]
        try:
            with open(full, "r", encoding="utf-8") as f:
                tree = ast.parse(f.read(), filename=full)
            classes = [
                n.name
                for n in tree.body
                if isinstance(n, ast.ClassDef)
                and any(isinstance(m, ast.FunctionDef) and m.name.startswith("test_") for m in n.body)
            ]
        except Exception:
            classes = []
        if len(classes) >= 2:
            stage1.extend(f"{mod}.{cls}" for cls in classes)
        else:
            stage1.append(rel)

    # 再对 _METHOD_SPLIT_CANDIDATES 做安全的方法级展开（跳过含 setUpClass/tearDownClass 的类）
    ast_cache: dict[str, ast.Module | None] = {}

    def _parse_module(mod_name: str) -> ast.Module | None:
        if mod_name not in ast_cache:
            full = os.path.join(TESTS_DIR, f"{mod_name}.py")
            try:
                with open(full, "r", encoding="utf-8") as f:
                    ast_cache[mod_name] = ast.parse(f.read(), filename=full)
            except Exception:
                ast_cache[mod_name] = None
        return ast_cache[mod_name]

    expanded: list[str] = []
    for target in stage1:
        norm = target.replace("\\", "/")
        if norm not in _METHOD_SPLIT_CANDIDATES:
            expanded.append(target)
            continue
        if norm.endswith(".py"):
            mod = os.path.splitext(os.path.basename(norm))[0]
            tree = _parse_module(mod)
            test_classes = (
                [
                    n
                    for n in tree.body
                    if isinstance(n, ast.ClassDef)
                    and any(isinstance(m, ast.FunctionDef) and m.name.startswith("test_") for m in n.body)
                ]
                if tree is not None
                else []
            )
            if len(test_classes) == 1:
                methods = _split_class_methods_if_safe(norm, mod, test_classes[0])
                if methods:
                    expanded.extend(methods)
                    continue
        elif "." in norm:
            parts = norm.split(".")
            if len(parts) == 2:
                mod, cls_name = parts
                tree = _parse_module(mod)
                cls_node = (
                    next((n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == cls_name), None)
                    if tree is not None
                    else None
                )
                if cls_node is not None:
                    methods = _split_class_methods_if_safe(norm, mod, cls_node)
                    if methods:
                        expanded.extend(methods)
                        continue
        expanded.append(target)
    return expanded


def _update_cached_weights(
    shard_timings: list[tuple[list[str], float]],
    base_weights: dict[str, float],
    skip_real_ocr: bool = True,
) -> None:
    """将本轮分片耗时按 fast/ocr 桶轻量回写系统临时目录（绝不写入仓库）。"""
    buckets = _read_weight_cache_buckets()
    bucket_key = _cache_bucket_key(skip_real_ocr)
    updated = dict(buckets[bucket_key])

    for shard_files, elapsed in shard_timings:
        if not shard_files or elapsed <= 0.0:
            continue
        if len(shard_files) == 1:
            name = _weight_key(shard_files[0])
            prev = updated.get(name, base_weights.get(name, elapsed))
            updated[name] = round(max(0.05, min(300.0, 0.5 * prev + 0.5 * elapsed)), 3)
        else:
            est_total = sum(max(0.05, base_weights.get(_weight_key(r), _default_weight(r))) for r in shard_files)
            if est_total <= 0.0:
                continue
            ratio = elapsed / est_total
            for rel in shard_files:
                name = _weight_key(rel)
                prev = updated.get(name, base_weights.get(name, _default_weight(rel)))
                scaled = max(0.05, min(300.0, prev * ratio))
                updated[name] = round(0.75 * prev + 0.25 * scaled, 3)

    if not updated:
        return
    buckets[bucket_key] = updated
    tmp_path = ""
    try:
        tmp_path = f"{_WEIGHT_CACHE_PATH}.{os.getpid()}.tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(buckets, f, indent=2, sort_keys=True)
        os.replace(tmp_path, _WEIGHT_CACHE_PATH)
    except Exception:
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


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


def resolve_all_test_files() -> list[str]:
    return sorted(
        f"tests/{name}"
        for name in os.listdir(TESTS_DIR)
        if name.startswith("test_") and name.endswith(".py")
    )


def resolve_ocr_test_files() -> list[str]:
    out: list[str] = []
    for rel in REAL_OCR_TEST_FILES:
        if os.path.isfile(os.path.join(ROOT_DIR, rel)):
            out.append(rel)
    return out


def _collect_git_changed_files(base_ref: str = "") -> list[str]:
    """收集工作区未暂存、已暂存及可选 BASE_REF..HEAD 的变更路径。"""
    cmds = [
        ["git", "diff", "--name-only"],
        ["git", "diff", "--cached", "--name-only"],
    ]
    if base_ref:
        cmds.append(["git", "diff", "--name-only", f"{base_ref}..HEAD"])

    changed: set[str] = set()
    for cmd in cmds:
        proc = subprocess.run(cmd, cwd=ROOT_DIR, capture_output=True, text=True)
        if proc.returncode != 0:
            raise RuntimeError(f"git command failed ({' '.join(cmd)}): {(proc.stderr or proc.stdout).strip()}")
        for line in proc.stdout.splitlines():
            p = line.strip().replace("\\", "/")
            if p:
                changed.add(p)

    # 仅纳入未跟踪的 Python 测试/源码文件，避免临时笔记触发全量回归
    proc_ut = subprocess.run(
        ["git", "ls-files", "--others", "--exclude-standard"],
        cwd=ROOT_DIR,
        capture_output=True,
        text=True,
    )
    if proc_ut.returncode == 0:
        for line in proc_ut.stdout.splitlines():
            p = line.strip().replace("\\", "/")
            if p.endswith(".py") and (p.startswith("src/") or p.startswith("tests/") or p.startswith("scripts/")):
                changed.add(p)
    return sorted(changed)


def _match_tests(all_existing: list[str], patterns: tuple[str, ...]) -> set[str]:
    matched: set[str] = set()
    for rel in all_existing:
        base = os.path.basename(rel)
        if any(fnmatch.fnmatch(base, pat) for pat in patterns):
            matched.add(rel)
    return matched


def map_changed_files_to_tests(changed_files: list[str], available_tests: list[str] | None = None) -> tuple[list[str], bool]:
    """
    将变更文件路径映射到受影响的测试文件列表。

    返回 `(selected_files, fell_back_to_fast)`：
    - 若全为文档/资源变更，返回 `([], False)`；
    - 若触及核心基础设施或无法安全收敛，返回 `(resolve_fast_test_files(), True)`。
    """
    if not changed_files:
        return [], False

    pool = sorted(available_tests) if available_tests is not None else resolve_all_test_files()
    pool_set = set(pool)
    selected: set[str] = set()
    saw_code_change = False

    def _fallback() -> tuple[list[str], bool]:
        fast = [f for f in resolve_fast_test_files() if f in pool_set] if available_tests is not None else resolve_fast_test_files()
        return fast, True

    for raw in changed_files:
        rel = raw.replace("\\", "/").lstrip("./")
        if not rel:
            continue
        lower = rel.lower()
        if any(lower.startswith(pref) for pref in _DOC_ONLY_PREFIXES) or lower.endswith(_DOC_ONLY_EXTENSIONS):
            continue

        saw_code_change = True

        if rel in _CORE_INFRA_EXACT or rel.startswith("packaging/"):
            return _fallback()

        if rel.startswith("tests/test_") and rel.endswith(".py"):
            if rel in pool_set:
                selected.add(rel)
            continue

        if rel.startswith("src/ev/") or rel == "src/ev_engine.py":
            selected |= _match_tests(
                pool,
                ("test_*ev*.py", "test_blizzard_*.py", "test_nogami_*.py", "test_non_training_*.py"),
            )
            continue

        if rel == "src/win_launcher.py" or rel.startswith("src/launcher/"):
            selected |= _match_tests(
                pool,
                (
                    "test_win_launcher_readiness.py",
                    "test_win_hud_interactions.py",
                    "test_v0120_stranger_friendly.py",
                    "test_engineering_guards.py",
                ),
            )
            continue

        if rel == "src/profile_store.py":
            selected |= _match_tests(pool, ("test_profile_*.py",))
            continue

        if rel == "src/edu_state_machine.py":
            selected |= _match_tests(
                pool,
                (
                    "test_blizzard_parser_sm.py",
                    "test_ev_zero_drift.py",
                    "test_nogami_and_gacha_chain.py",
                    "test_blizzard_site_iteration.py",
                    "test_crowd_hooks.py",
                ),
            )
            continue

        if rel == "src/dashboard_server.py" or rel.startswith("dashboard/"):
            selected |= _match_tests(pool, ("test_dashboard_api.py", "test_dashboard_compat.py"))
            continue

        if rel in ("src/linux_diegetic_hud.py", "src/hud_badges.py") or rel.startswith("src/hud_controller"):
            selected |= _match_tests(
                pool,
                (
                    "test_hud_controller_unification.py",
                    "test_hud_render.py",
                    "test_blizzard_hud_badges.py",
                    "test_win_hud_interactions.py",
                    "test_store_visual_parser.py",
                    "test_unknown_season_survival.py",
                ),
            )
            continue

        if rel == "src/gacha_visual_parser.py":
            selected |= _match_tests(pool, ("test_gacha_visual_parser.py",))
            continue

        if rel == "src/store_visual_parser.py":
            selected |= _match_tests(pool, ("test_store_visual_parser.py",))
            continue

        if rel.startswith("src/note_"):
            selected |= _match_tests(pool, ("test_note_*.py",))
            continue

        if rel.startswith("src/roster_"):
            selected |= _match_tests(pool, ("test_roster_*.py",))
            continue

        if rel.startswith("src/equip_"):
            selected |= _match_tests(pool, ("test_equip_*.py",))
            continue

        if rel in ("src/updater.py", "src/bootstrap.py"):
            selected |= _match_tests(pool, ("test_updater.py", "test_bootstrap_rollback.py"))
            continue

        if rel in ("src/cloud_sync.py", "src/storage_io.py"):
            selected |= _match_tests(pool, ("test_cloud_sync.py", "test_storage_io_and_cloud.py"))
            continue

        if rel == "src/crowd_dict.py":
            selected |= _match_tests(
                pool,
                (
                    "test_crowd_*.py",
                    "test_store_visual_parser.py",
                    "test_gacha_visual_parser.py",
                    "test_unknown_season_survival.py",
                ),
            )
            continue

        if rel in ("src/profile_store.py", "src/daily_tracker.py", "src/log_mirror.py", "src/box_scanner.py", "src/match_replay_analyzer.py"):
            selected |= _match_tests(
                pool,
                (
                    "test_profile_*.py",
                    "test_cache_invalidation_invariants.py",
                    "test_daily_tracker.py",
                    "test_borrow_quota_recommend.py",
                ),
            )
            continue

        if rel == "scripts/run_tests.py":
            selected |= _match_tests(pool, ("test_run_tests_runner.py", "test_public_packaging.py"))
            continue

        if rel.startswith("src/") and rel.endswith(".py"):
            stem = os.path.splitext(os.path.basename(rel))[0]
            direct = _match_tests(pool, (f"test_{stem}*.py", f"test_*{stem}*.py"))
            if direct:
                selected |= direct
                continue
            return _fallback()

        if rel.startswith("scripts/") and rel.endswith(".py"):
            stem = os.path.splitext(os.path.basename(rel))[0]
            direct = _match_tests(pool, (f"test_{stem}*.py", f"test_*{stem}*.py"))
            if direct:
                selected |= direct
                continue
            return _fallback()

        return _fallback()

    if not saw_code_change:
        return [], False
    if not selected:
        return _fallback()
    return sorted(selected), False


def build_suite(mode: str, files: list[str] | None = None) -> tuple[unittest.TestSuite, list[str]]:
    _ensure_sys_path()
    loader = unittest.TestLoader()
    if files is None:
        if mode == "all":
            all_files = resolve_all_test_files()
            suite = loader.discover(start_dir=TESTS_DIR, pattern="test_*.py", top_level_dir=TESTS_DIR)
            return suite, all_files
        if mode == "ocr":
            files = resolve_ocr_test_files()
        else:
            files = resolve_fast_test_files()

    suite = unittest.TestSuite()
    for rel in files:
        mod_name = os.path.splitext(os.path.basename(rel))[0]
        suite.addTests(loader.loadTestsFromName(mod_name))
    return suite, list(files)


def _partition_files(files: list[str], jobs: int, weights: dict[str, float] | None = None) -> list[list[str]]:
    """按估算/缓存耗时贪心均衡切分测试文件（全部 Dashboard 测试已隔离，无需串行锁组）。"""
    n = max(1, min(jobs, len(files)))
    if n == 1:
        return [list(files)]

    wmap = _load_cached_weights() if weights is None else weights
    shards: list[list[str]] = [[] for _ in range(n)]
    loads = [0.0 for _ in range(n)]

    ordered = sorted(files, key=lambda r: wmap.get(_weight_key(r), _default_weight(r)), reverse=True)
    for rel in ordered:
        idx = min(range(n), key=lambda i: loads[i])
        shards[idx].append(rel)
        loads[idx] += wmap.get(_weight_key(rel), _default_weight(rel))

    return [s for s in shards if s]


def _run_ruff_pre_gate() -> int:
    ruff_bin = shutil.which("ruff")
    if not ruff_bin:
        return 0
    targets = [d for d in ("src", "scripts", "tests") if os.path.isdir(os.path.join(ROOT_DIR, d))]
    if not targets:
        return 0
    t0 = time.monotonic()
    proc = subprocess.run([ruff_bin, "check", *targets], cwd=ROOT_DIR, capture_output=True, text=True)
    elapsed = time.monotonic() - t0
    if proc.returncode != 0:
        out = ((proc.stdout or "") + (proc.stderr or "")).rstrip()
        print(f"=== Ruff 静态门禁未通过 (elapsed={elapsed:.2f}s) ===", flush=True)
        if out:
            print(out, flush=True)
        return proc.returncode
    print(f"=== Ruff 静态门禁通过 (elapsed={elapsed:.2f}s) ===", flush=True)
    return 0


def _needs_linux_xvfb_isolation(env: dict[str, str] | None = None) -> bool:
    """判断当前 Linux 进程是否仍直连宿主桌面、需要隔离到后台 Xvfb。"""
    if not sys.platform.startswith("linux"):
        return False
    cur_env = os.environ if env is None else env
    if cur_env.get("HOOPCOACH_ALLOW_HOST_DISPLAY") == "1":
        return False
    if cur_env.get("HOOPCOACH_XVFB_ACTIVE") == "1" or cur_env.get("OFFSCREEN_UI_ACTIVE") == "1":
        return False
    return True


def _apply_xvfb_isolation_env(env: dict[str, str]) -> dict[str, str]:
    """清理 Wayland 入口并标记 Xvfb 隔离态，防止 GUI 组件回连宿主桌面。"""
    env.pop("WAYLAND_DISPLAY", None)
    env["GDK_BACKEND"] = "x11"
    env["QT_QPA_PLATFORM"] = "xcb"
    env["HOOPCOACH_XVFB_ACTIVE"] = "1"
    return env


def _run_shard_subprocess(
    shard_files: list[str],
    verbose: bool,
    skip_real_ocr: bool = False,
) -> tuple[int, int, int, str]:
    cmd = [sys.executable, "-m", "unittest", *shard_files]
    if verbose:
        cmd.append("-v")
    env = _build_child_env(skip_real_ocr=skip_real_ocr)
    # 兜底：即使外部脚本绕过 main() 直接调用 _run_shard_subprocess，也自动隔离到后台 Xvfb
    if _needs_linux_xvfb_isolation(env):
        xvfb = shutil.which("xvfb-run")
        if xvfb:
            _apply_xvfb_isolation_env(env)
            cmd = [xvfb, "-a", "-s", "-screen 0 1920x1080x24", *cmd]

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


_LOW_PRIORITY_NICE = 15


def _should_apply_background_priority(
    argv: list[str] | None = None,
    env: dict[str, str] | None = None,
) -> bool:
    """判断 Linux 下是否应为测试进程树启用后台低优先级（避免边玩游戏边跑测试时抢帧）。"""
    if not sys.platform.startswith("linux"):
        return False
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if "--list" in raw_argv or "-h" in raw_argv or "--help" in raw_argv:
        return False
    cur_env = os.environ if env is None else env
    flag = cur_env.get("LQSN_TEST_LOW_PRIORITY", "1").strip().lower()
    if flag in ("0", "false", "no", "off"):
        return False
    if cur_env.get("HOOPCOACH_LOW_PRIORITY_ACTIVE") == "1":
        return False
    return True


def _apply_background_priority(
    argv: list[str] | None = None,
    env: dict[str, str] | None = None,
) -> bool:
    """在 Linux 下将当前进程及后续所有子进程（Xvfb/ruff/unittest 分片）设为后台低优先级。

    空载时仍可吃满 CPU/IO，速度零损失；前台运行游戏等高交互任务时自动让出 CPU 时间片、
    唤醒抢占权与磁盘带宽。支持设置 `LQSN_TEST_LOW_PRIORITY=0` 显式关闭。
    """
    if not _should_apply_background_priority(argv=argv, env=env):
        return False

    applied = False
    getprio = getattr(os, "getpriority", None)
    setprio = getattr(os, "setpriority", None)
    prio_proc = getattr(os, "PRIO_PROCESS", None)
    if callable(getprio) and callable(setprio) and prio_proc is not None:
        try:
            cur_nice = int(getprio(prio_proc, 0))
            if cur_nice < _LOW_PRIORITY_NICE:
                setprio(prio_proc, 0, _LOW_PRIORITY_NICE)
            applied = True
        except OSError:
            pass

    sched_set = getattr(os, "sched_setscheduler", None)
    sched_batch = getattr(os, "SCHED_BATCH", None)
    sched_param = getattr(os, "sched_param", None)
    if callable(sched_set) and sched_batch is not None and callable(sched_param):
        try:
            sched_set(0, sched_batch, sched_param(0))
            applied = True
        except OSError:
            pass

    ionice_bin = shutil.which("ionice")
    if ionice_bin:
        pid_str = str(os.getpid())
        for io_args in (("-c", "3"), ("-c", "2", "-n", "7")):
            try:
                proc = subprocess.run(
                    [ionice_bin, *io_args, "-p", pid_str],
                    capture_output=True,
                    text=True,
                )
            except OSError:
                break
            if proc.returncode == 0:
                applied = True
                break

    if applied:
        target_env = os.environ if env is None else env
        target_env["HOOPCOACH_LOW_PRIORITY_ACTIVE"] = "1"
    return applied


def _reexec_under_xvfb_if_needed(argv: list[str] | None) -> int | None:
    """Linux 桌面下自动将 GUI/Tk 测试隔离至后台 Xvfb，彻底避免测试弹窗抢占宿主屏幕。"""
    if not _needs_linux_xvfb_isolation():
        return None
    xvfb = shutil.which("xvfb-run")
    if not xvfb:
        return None
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if "--list" in raw_argv or "-h" in raw_argv or "--help" in raw_argv:
        return None
    env = _apply_xvfb_isolation_env(os.environ.copy())
    cmd = [xvfb, "-a", "-s", "-screen 0 1920x1080x24", sys.executable, os.path.abspath(__file__), *raw_argv]
    return subprocess.run(cmd, cwd=ROOT_DIR, env=env).returncode


def main(argv: list[str] | None = None) -> int:
    _apply_background_priority(argv)
    reexec_rc = _reexec_under_xvfb_if_needed(argv)
    if reexec_rc is not None:
        return reexec_rc
    parser = argparse.ArgumentParser(description="LQSNCoach 分层单元测试运行器")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--fast", action="store_true", help="仅运行公开核心快速测试集（默认，跳过实图 OCR）")
    group.add_argument("--all", action="store_true", help="运行全仓全部 tests/test_*.py（含实图 OCR）")
    group.add_argument("--ocr", action="store_true", help="仅运行 4 份实图 OCR/视觉集成测试")
    group.add_argument(
        "--changed",
        nargs="?",
        const="",
        default=None,
        metavar="BASE_REF",
        help="仅运行受 git diff 影响的测试子集（可选 BASE_REF 对比 BASE_REF..HEAD）",
    )
    parser.add_argument("--with-ocr", action="store_true", help="在 --fast / --changed 模式下同时执行实图 OCR 用例")
    parser.add_argument("--no-ruff", action="store_true", help="跳过 --fast 模式下的 ruff 前置静态检查")
    parser.add_argument("--jobs", type=int, default=None, help="并发进程分片数（默认按 CPU 核数自适应）")
    parser.add_argument("--list", action="store_true", help="仅列出选中的测试文件，不执行")
    parser.add_argument("-v", "--verbose", action="store_true", help="详细输出每个测试用例")
    args = parser.parse_args(argv)

    if args.all:
        mode = "all"
    elif args.ocr:
        mode = "ocr"
    elif args.changed is not None:
        mode = "changed"
    else:
        mode = "fast"

    fell_back = False
    if mode == "all":
        files = resolve_all_test_files()
        skip_real_ocr = False
    elif mode == "ocr":
        files = resolve_ocr_test_files()
        skip_real_ocr = False
    elif mode == "changed":
        try:
            changed_paths = _collect_git_changed_files(args.changed)
        except RuntimeError as exc:
            print(f"[changed] {exc}，回退至全量 --fast", flush=True)
            files, fell_back = resolve_fast_test_files(), True
        else:
            files, fell_back = map_changed_files_to_tests(changed_paths)
            if fell_back:
                print(f"[changed] 变更范围较广或涉及基础设施（{len(changed_paths)} 文件），回退至全量 --fast", flush=True)
            elif not changed_paths:
                print("[changed] 未检测到 git 变更文件，无需执行测试。", flush=True)
                return 0
            elif not files:
                print(f"[changed] 仅检测到文档/资源变更（{len(changed_paths)} 文件），无需执行单测。", flush=True)
                return 0
        skip_real_ocr = not args.with_ocr
    else:
        files = resolve_fast_test_files()
        skip_real_ocr = not args.with_ocr

    if args.list:
        label = f"{mode}->fast" if fell_back else mode
        print(f"[{label}] {len(files)} test files (skip_real_ocr={skip_real_ocr}):")
        for rel in files:
            print(f"  - {rel}")
        return 0

    if mode == "fast" and not args.no_ruff:
        ruff_rc = _run_ruff_pre_gate()
        if ruff_rc != 0:
            return ruff_rc

    jobs = max(1, args.jobs) if args.jobs is not None else _default_jobs(mode, len(files))

    if jobs > 1 and len(files) > 1:
        weights = _load_cached_weights(skip_real_ocr=skip_real_ocr)
        targets = _expand_heavy_test_targets(files, jobs)
        shards = _partition_files(targets, jobs, weights=weights)
        print(
            f"=== LQSNCoach 测试运行 ({mode}, {len(files)} files, {len(shards)} shards, skip_real_ocr={skip_real_ocr}) ===",
            flush=True,
        )
        t0 = time.monotonic()

        def _timed_run(sh: list[str]) -> tuple[list[str], float, tuple[int, int, int, str]]:
            st0 = time.monotonic()
            res = _run_shard_subprocess(sh, args.verbose, skip_real_ocr=skip_real_ocr)
            return sh, time.monotonic() - st0, res

        with ThreadPoolExecutor(max_workers=len(shards)) as pool:
            timed_results = list(pool.map(_timed_run, shards))
        elapsed = time.monotonic() - t0

        results = [tr[2] for tr in timed_results]
        if not any(r[0] != 0 for r in results) and mode in ("fast", "all"):
            _update_cached_weights(
                [(tr[0], tr[1]) for tr in timed_results],
                weights,
                skip_real_ocr=skip_real_ocr,
            )

        total_ran = sum(r[1] for r in results)
        total_skipped = sum(r[2] for r in results)
        any_fail = any(r[0] != 0 for r in results)
        for idx, (_sh, sh_elapsed, (rc, _ran, _skip, out)) in enumerate(timed_results):
            if rc != 0 or args.verbose:
                print(f"--- Shard {idx + 1}/{len(shards)} (rc={rc}, elapsed={sh_elapsed:.2f}s) ---", flush=True)
                print(out.rstrip(), flush=True)
        status_word = "FAILED" if any_fail else "OK"
        print(
            f"=== 完成 ({mode}): {status_word} | ran={total_ran}, skipped={total_skipped}, elapsed={elapsed:.2f}s ===",
            flush=True,
        )
        return 1 if any_fail else 0

    for key in _THREAD_LIMIT_ENV_VARS:
        os.environ.setdefault(key, "1")
    os.environ["LQSN_SKIP_REAL_OCR"] = "1" if skip_real_ocr else "0"

    print(f"=== LQSNCoach 测试加载 ({mode}, {len(files)} files, skip_real_ocr={skip_real_ocr}) ===", flush=True)
    suite, files = build_suite(mode, files=files)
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
