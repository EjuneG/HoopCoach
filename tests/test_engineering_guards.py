#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
test_engineering_guards.py — 工程发布单一真值清单、rt1 壳兼容与 AST 自动化守卫单测

覆盖（主仓与导出公开仓均可独立运行）：
1. 防缺包 & rt1 兼容守卫：AST 扫描全部 `public_src_files` 的顶层与函数内 import，
   断言所有用到的标准库/PIL/tkinter 模块均已在 `src/bootstrap.py` 显式引入、
   出现在 `packaging/release_manifest.json -> frozen_hidden_imports` 中，且在 `rt1` 阶段
   不超出 `rt1_allowed_stdlib` 白名单；
2. 防清单漂移守卫：校验 `bootstrap.PROTECTED_REL_PATHS == updater.PROTECTED_REL_PATHS == release_manifest.protected_rel_paths`，
   以及 `build_update_bundle` / `export_public_repo`（主仓存在时）与 `lqsncoach.spec` 均与唯一真值同步；
3. 防私有/冻结模块耦合守卫：AST 扫描公开源码，断言零 `import` / `__import__` / `importlib.import_module`
   引用 `auto_driver`、`lobby_driver`、`decision_bridge`、`note_auto_scanner` 等私有或冻结模块；
4. 前端与构建脚本语法守卫：本机存在 `node` 时自动校验 `dashboard/js/app.js` 与 Worker `index.js` 语法。
"""

from __future__ import annotations

import ast
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import unittest

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
for p in (ROOT_DIR, os.path.join(ROOT_DIR, "src"), os.path.join(ROOT_DIR, "scripts"), TESTS_DIR):
    if p not in sys.path:
        sys.path.insert(0, p)

import bootstrap
from helpers import check_js_files_syntax_with_node
import updater

MANIFEST_PATH = os.path.join(ROOT_DIR, "packaging", "release_manifest.json")

_OPTIONAL_OR_PLATFORM_MODS = {
    "gi",
    "cairo",
    "numpy",
    "rapidocr_onnxruntime",
}

_STRICT_DOTTED_TOP_MODS = {
    "PIL",
    "tkinter",
    "http",
    "urllib",
    "ctypes",
    "concurrent",
}


def _load_manifest() -> dict:
    with open(MANIFEST_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def _src_rel_to_mod(rel: str) -> str:
    """将 `src/...` 相对路径转为标准点分模块名（兼容子包与目录项）。"""
    norm = str(rel).replace("\\", "/").rstrip("/")
    if not norm.startswith("src/"):
        return ""
    sub = norm[4:]
    if sub.endswith(".py"):
        sub = sub[:-3]
    if sub.endswith("/__init__"):
        sub = sub[:-9]
    if not sub or sub == "__init__":
        return ""
    return sub.replace("/", ".")


def _src_rel_to_spec_excludes(rel: str) -> list[str]:
    """返回 `packaging/lqsncoach.spec` 应为该 `src/...` 路径生成的排除模块名列表。"""
    mod = _src_rel_to_mod(rel)
    if not mod:
        return []
    top = mod.split(".")[0]
    return [top] if top == mod else [top, mod]


def _resolve_relative_import(current_rel: str, level: int, module: str | None) -> str:
    """将 `from .xxx import ...` / `from .. import ...` 解析为相对 `src/` 的点分模块路径。"""
    cur_mod = _src_rel_to_mod(current_rel)
    if not cur_mod or level <= 0:
        return ""
    parts = cur_mod.split(".")
    is_pkg = str(current_rel).replace("\\", "/").endswith("/__init__.py")
    pkg_parts = parts if is_pkg else parts[:-1]
    up = level - 1
    if up > len(pkg_parts):
        return ""
    anchor = pkg_parts[: len(pkg_parts) - up]
    tail = module.split(".") if module else []
    return ".".join([p for p in (anchor + tail) if p])


def _match_known_mod(name: str, known_mods: set[str]) -> str:
    """返回 `name` 在 `known_mods` 中的最长前缀匹配（精确点分优先于顶层包）。"""
    if not name:
        return ""
    parts = name.split(".")
    for idx in range(len(parts), 0, -1):
        cand = ".".join(parts[:idx])
        if cand in known_mods:
            return cand
    return ""


def _attr_chain(node: ast.AST) -> list[str] | None:
    if isinstance(node, ast.Name):
        return [node.id]
    if isinstance(node, ast.Attribute):
        prefix = _attr_chain(node.value)
        if prefix is not None:
            return prefix + [node.attr]
    return None


def _collect_ast_imports(
    tree: ast.AST,
    local_mods: set[str],
    current_rel: str = "",
) -> tuple[set[str], set[str], set[str]]:
    """
    收集 AST 中的全部模块导入（含顶层、函数/分支内及子包相对导入）：
    返回 (top_external_mods, strict_dotted_mods, all_imported_mods)。
    """
    local_top = {m.split(".")[0] for m in local_mods if m}
    top_external: set[str] = set()
    dotted_strict: set[str] = set()
    all_imported: set[str] = set()

    def _record_imported(mod_name: str) -> None:
        if not mod_name:
            return
        all_imported.add(mod_name)
        all_imported.add(mod_name.split(".")[0])

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                name = alias.name
                m0 = name.split(".")[0]
                if m0 == "src":
                    inner = name[4:] if name.startswith("src.") else ""
                    _record_imported(inner)
                    continue
                _record_imported(name)
                if (
                    _match_known_mod(name, local_mods)
                    or m0 in local_top
                    or m0 in _OPTIONAL_OR_PLATFORM_MODS
                    or m0 == "__future__"
                ):
                    continue
                top_external.add(m0)
                if "." in name and m0 in _STRICT_DOTTED_TOP_MODS:
                    dotted_strict.add(name)
        elif isinstance(node, ast.ImportFrom):
            if node.level > 0:
                base = _resolve_relative_import(current_rel, node.level, node.module)
                _record_imported(base)
                for alias in node.names:
                    if alias.name == "*":
                        continue
                    cand = f"{base}.{alias.name}" if base else alias.name
                    _record_imported(cand)
                continue
            if not node.module:
                continue
            mod = node.module
            m0 = mod.split(".")[0]
            # 兼容 `from src import storage_io` / `from src.ev.constants import ...`
            if m0 == "src":
                inner = mod[4:] if mod.startswith("src.") else ""
                _record_imported(inner)
                for alias in node.names:
                    if alias.name == "*":
                        continue
                    cand = f"{inner}.{alias.name}" if inner else alias.name
                    _record_imported(cand)
                continue

            _record_imported(mod)
            if (
                _match_known_mod(mod, local_mods)
                or m0 in local_top
                or m0 in _OPTIONAL_OR_PLATFORM_MODS
                or m0 == "__future__"
            ):
                continue
            top_external.add(m0)
            if m0 in _STRICT_DOTTED_TOP_MODS:
                if "." in mod:
                    dotted_strict.add(mod)
                else:
                    for alias in node.names:
                        if alias.name == "*":
                            continue
                        cand = f"{m0}.{alias.name}"
                        if m0 in ("PIL", "tkinter"):
                            dotted_strict.add(cand)
                        else:
                            try:
                                if importlib.util.find_spec(cand) is not None:
                                    dotted_strict.add(cand)
                            except Exception:
                                pass
        elif isinstance(node, ast.Call):
            fn = node.func
            fn_name = ""
            if isinstance(fn, ast.Name):
                fn_name = fn.id
            elif isinstance(fn, ast.Attribute) and isinstance(fn.value, ast.Name):
                if fn.value.id == "importlib" and fn.attr == "import_module":
                    fn_name = "import_module"
            if fn_name in ("__import__", "import_module") and node.args:
                arg0 = node.args[0]
                if isinstance(arg0, ast.Constant) and isinstance(arg0.value, str):
                    raw_mod = arg0.value[4:] if arg0.value.startswith("src.") else arg0.value
                    _record_imported(raw_mod)

    return top_external, dotted_strict, all_imported


class TestEngineeringGuards(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.manifest = _load_manifest()
        cls.public_src_files = list(cls.manifest["public_src_files"])
        cls.public_src_trees: dict[str, ast.Module] = {}
        for rel in cls.public_src_files:
            full = os.path.join(ROOT_DIR, rel)
            if os.path.isfile(full):
                with open(full, "r", encoding="utf-8") as f:
                    cls.public_src_trees[rel] = ast.parse(f.read(), rel)

    def test_public_src_imports_covered_by_bootstrap_and_manifest(self):
        public_src = self.public_src_files
        local_mods = {m for m in (_src_rel_to_mod(p) for p in public_src) if m}

        boot_tree = self.public_src_trees["src/bootstrap.py"]
        boot_top, boot_dotted, _ = _collect_ast_imports(boot_tree, local_mods, current_rel="src/bootstrap.py")

        frozen_list = list(self.manifest["frozen_hidden_imports"])
        frozen_set = set(frozen_list)
        frozen_top = {x.split(".")[0] for x in frozen_list}

        rt_ver = "rt1"
        app_meta_path = os.path.join(ROOT_DIR, "config", "app_meta.json")
        if os.path.isfile(app_meta_path):
            with open(app_meta_path, "r", encoding="utf-8") as f:
                rt_ver = str(json.load(f).get("runtime_version") or "rt1").strip()
        rt1_allowed = set(self.manifest["rt1_allowed_stdlib"])

        missing_in_bootstrap: dict[str, list[str]] = {}
        missing_dotted_in_bootstrap: dict[str, list[str]] = {}
        missing_in_manifest: dict[str, list[str]] = {}
        missing_dotted_in_manifest: dict[str, list[str]] = {}
        disallowed_in_rt1: dict[str, list[str]] = {}

        for rel in public_src:
            self.assertIn(rel, self.public_src_trees, f"缺少公开源码文件: {rel}")
            tree = self.public_src_trees[rel]
            top_ext, dotted_strict, _ = _collect_ast_imports(tree, local_mods, current_rel=rel)

            if rel != "src/bootstrap.py":
                bad_boot = sorted(m for m in top_ext if m not in boot_top)
                if bad_boot:
                    missing_in_bootstrap[rel] = bad_boot
                bad_boot_dot = sorted(d for d in dotted_strict if d not in boot_dotted)
                if bad_boot_dot:
                    missing_dotted_in_bootstrap[rel] = bad_boot_dot

                if rt_ver == "rt1":
                    bad_rt1 = sorted(m for m in top_ext if m not in rt1_allowed and m not in ("PIL", "tkinter"))
                    if bad_rt1:
                        disallowed_in_rt1[rel] = bad_rt1

            bad_mf = sorted(m for m in top_ext if m not in frozen_top)
            if bad_mf:
                missing_in_manifest[rel] = bad_mf
            bad_mf_dot = sorted(d for d in dotted_strict if d not in frozen_set)
            if bad_mf_dot:
                missing_dotted_in_manifest[rel] = bad_mf_dot

        self.assertEqual(missing_in_bootstrap, {}, f"公开业务源码存在未在 bootstrap.py 显式引入的模块: {missing_in_bootstrap}")
        self.assertEqual(
            missing_dotted_in_bootstrap,
            {},
            f"公开业务源码存在未在 bootstrap.py 引入的子模块: {missing_dotted_in_bootstrap}",
        )
        self.assertEqual(
            missing_in_manifest,
            {},
            f"公开业务源码存在未列入 release_manifest.frozen_hidden_imports 的模块: {missing_in_manifest}",
        )
        self.assertEqual(
            missing_dotted_in_manifest,
            {},
            f"公开业务源码存在未列入 release_manifest.frozen_hidden_imports 的子模块: {missing_dotted_in_manifest}",
        )
        self.assertEqual(
            disallowed_in_rt1,
            {},
            f"当前 runtime_version={rt_ver}，以下业务模块引入了老 rt1 壳未确认包含的新标准库: {disallowed_in_rt1}",
        )

    def test_manifests_and_protected_paths_in_sync(self):
        expected_protected = tuple(self.manifest["protected_rel_paths"])
        self.assertEqual(tuple(bootstrap.PROTECTED_REL_PATHS), expected_protected)
        self.assertEqual(tuple(updater.PROTECTED_REL_PATHS), expected_protected)
        for required in (
            "config/hud_config.json",
            "config/launcher_ui.json",
            "config/cloud_sync.json",
            "data/live_scan_hud_state.json",
        ):
            self.assertTrue(updater.is_protected_relpath(required), f"updater 未保护 {required}")
            self.assertTrue(bootstrap.is_protected_relpath(required), f"bootstrap 未保护 {required}")

        app_meta_path = os.path.join(ROOT_DIR, "config", "app_meta.json")
        if os.path.isfile(app_meta_path):
            with open(app_meta_path, "r", encoding="utf-8") as f:
                self.assertEqual(json.load(f).get("runtime_version"), "rt1")

        yml_candidates = [
            os.path.join(ROOT_DIR, "packaging", "build-windows.yml"),
            os.path.join(ROOT_DIR, ".github", "workflows", "build-windows.yml"),
        ]
        yml_path = next((p for p in yml_candidates if os.path.isfile(p)), "")
        self.assertTrue(yml_path, "未找到 build-windows.yml")
        with open(yml_path, "r", encoding="utf-8") as f:
            yml_text = f.read()
        self.assertIn("release_manifest.json", yml_text)
        self.assertIn("packaging/assets/site/wechat_reward.jpg", yml_text)
        self.assertIn("packaging/assets/site/alipay_qr.jpg", yml_text)

        build_bundle_path = os.path.join(ROOT_DIR, "scripts", "build_update_bundle.py")
        if os.path.isfile(build_bundle_path):
            import build_update_bundle

            self.assertEqual(list(build_update_bundle.PATCH_SRC_FILES), list(self.manifest["public_src_files"]))
            self.assertEqual(list(build_update_bundle.PATCH_HOOPGIRLS_JSON), list(self.manifest["public_hoopgirls_json"]))

        export_script_path = os.path.join(ROOT_DIR, "scripts", "export_public_repo.py")
        if os.path.isfile(export_script_path):
            import export_public_repo

            self.assertEqual(list(export_public_repo.PUBLIC_SRC_FILES), list(self.manifest["public_src_files"]))
            self.assertEqual(list(export_public_repo.PUBLIC_STATIC_FILES), list(self.manifest["public_static_files"]))
            self.assertEqual(list(export_public_repo.PUBLIC_TESTS), list(self.manifest["public_tests"]))
            self.assertEqual(list(export_public_repo.PUBLIC_HOOPGIRLS_JSON), list(self.manifest["public_hoopgirls_json"]))
            self.assertEqual(list(export_public_repo.FORBIDDEN_PATHS), list(self.manifest["private_forbidden_paths"]))

        # 校验 spec 直接消费 release_manifest.json 且包含全量业务排除项
        spec_path = os.path.join(ROOT_DIR, "packaging", "lqsncoach.spec")
        self.assertTrue(os.path.isfile(spec_path))
        with open(spec_path, "r", encoding="utf-8") as f:
            spec_src = f.read()
        ast.parse(spec_src, "packaging/lqsncoach.spec")
        self.assertIn("release_manifest.json", spec_src)
        self.assertIn("frozen_hidden_imports", spec_src)
        self.assertIn("public_src_files", spec_src)

        # 使用 stub PyInstaller 执行 lqsncoach.spec，确认实际产出的 hiddenimports 与 excludes 完全对齐真值
        import types
        from unittest import mock

        class _FakeAnalysis:
            def __init__(self, *a, **kw):
                self.pure = []
                self.scripts = []
                self.binaries = []
                self.datas = []

        fake_build_main = types.ModuleType("PyInstaller.building.build_main")
        fake_build_main.Analysis = _FakeAnalysis
        fake_build_main.PYZ = lambda *a, **kw: object()
        fake_build_main.EXE = lambda *a, **kw: object()
        fake_build_main.COLLECT = lambda *a, **kw: object()
        fake_building = types.ModuleType("PyInstaller.building")
        fake_building.build_main = fake_build_main
        fake_pyi = types.ModuleType("PyInstaller")
        fake_pyi.building = fake_building
        spec_ns = {"SPEC": spec_path, "__file__": spec_path}
        with mock.patch.dict(
            sys.modules,
            {
                "PyInstaller": fake_pyi,
                "PyInstaller.building": fake_building,
                "PyInstaller.building.build_main": fake_build_main,
            },
        ):
            exec(compile(spec_src, spec_path, "exec"), spec_ns)
        self.assertEqual(spec_ns["hiddenimports"], list(self.manifest["frozen_hidden_imports"]))
        self.assertNotIn("__init__", spec_ns["excludes"])
        for rel in self.manifest["public_src_files"]:
            if rel != "src/bootstrap.py":
                for mod in _src_rel_to_spec_excludes(rel):
                    self.assertIn(mod, spec_ns["excludes"])
        for rel in self.manifest["private_forbidden_paths"]:
            if rel.startswith("src/"):
                for mod in _src_rel_to_spec_excludes(rel):
                    self.assertIn(mod, spec_ns["excludes"])

        # 校验真值表中列出的公开静态文件与测试文件真实存在
        for rel in self.manifest["public_static_files"] + self.manifest["public_tests"]:
            self.assertTrue(os.path.isfile(os.path.join(ROOT_DIR, rel)), f"release_manifest 声明的文件缺失: {rel}")

    def test_runtime_data_paths_are_protected_and_gitignored(self):
        """防回归：运行时 cache/profiles/本地事件叠加层不得进入热更覆盖或 Git 工作区。"""
        for required in (
            "data/cache",
            "data/profiles",
            "data/event_choices.local.json",
        ):
            self.assertIn(required, updater.PROTECTED_REL_PATHS, f"updater 未保护 {required}")
            self.assertIn(required, bootstrap.PROTECTED_REL_PATHS, f"bootstrap 未保护 {required}")
            self.assertTrue(updater.is_protected_relpath(required), f"updater 未保护 {required}")
            self.assertTrue(bootstrap.is_protected_relpath(required), f"bootstrap 未保护 {required}")
            self.assertIn(required, self.manifest["protected_rel_paths"], f"manifest 未保护 {required}")
            self.assertIn(required, self.manifest["private_forbidden_paths"], f"公开仓禁止名单缺少 {required}")

        gitignore_path = os.path.join(ROOT_DIR, ".gitignore")
        self.assertTrue(os.path.isfile(gitignore_path), "缺少 .gitignore")
        with open(gitignore_path, "r", encoding="utf-8") as f:
            gitignore_text = f.read()
        for pattern in (
            "data/cache/",
            "data/profiles/",
            "data/event_choices.local.json",
        ):
            self.assertIn(pattern, gitignore_text, f".gitignore 缺少 {pattern}")

        export_script_path = os.path.join(ROOT_DIR, "scripts", "export_public_repo.py")
        if os.path.isfile(export_script_path):
            import export_public_repo

            pub_gi = str(getattr(export_public_repo, "PUBLIC_GITIGNORE", ""))
            for pattern in (
                "data/cache/",
                "data/profiles/",
                "data/event_choices.local.json",
            ):
                self.assertIn(pattern, pub_gi, f"export_public_repo.PUBLIC_GITIGNORE 缺少 {pattern}")

    def test_no_forbidden_private_imports_in_public_src(self):
        public_src = self.public_src_files
        local_mods = {m for m in (_src_rel_to_mod(p) for p in public_src) if m}
        forbidden_mods = {
            m
            for p in self.manifest["private_forbidden_paths"]
            if p.startswith("src/")
            for m in (_src_rel_to_mod(p),)
            if m
        }

        violations: dict[str, list[str]] = {}
        for rel in public_src:
            tree = self.public_src_trees[rel]
            _, _, all_imported = _collect_ast_imports(tree, local_mods, current_rel=rel)
            hit = sorted({m for imp in all_imported for m in (_match_known_mod(imp, forbidden_mods),) if m})
            if hit:
                violations[rel] = hit

        self.assertEqual(violations, {}, f"公开源码中存在私有/冻结模块导入残留: {violations}")

    def test_public_tests_guard_private_imports_and_win_tempfiles(self):
        """公开单测防 CI 红灯守卫：私有模块导入必须包在 try/except ImportError 内，且禁用 NamedTemporaryFile 避免 Windows 句柄锁。"""
        forbidden_mods = {
            m
            for p in self.manifest["private_forbidden_paths"]
            if p.startswith("src/")
            for m in (_src_rel_to_mod(p),)
            if m
        }
        unguarded_priv: list[str] = []
        named_temp_hits: list[str] = []

        def _is_import_error_handler(handler: ast.ExceptHandler) -> bool:
            t = handler.type
            if t is None:
                return True
            if isinstance(t, ast.Name):
                return t.id in ("ImportError", "ModuleNotFoundError", "Exception")
            if isinstance(t, ast.Tuple):
                return any(
                    isinstance(elt, ast.Name) and elt.id in ("ImportError", "ModuleNotFoundError", "Exception")
                    for elt in t.elts
                )
            return False

        def _walk_check(rel: str, node: ast.AST, in_import_try: bool) -> None:
            if isinstance(node, ast.Try):
                protects = any(_is_import_error_handler(h) for h in node.handlers)
                for stmt in node.body:
                    _walk_check(rel, stmt, in_import_try or protects)
                for h in node.handlers:
                    _walk_check(rel, h, in_import_try)
                for stmt in node.orelse + node.finalbody:
                    _walk_check(rel, stmt, in_import_try)
                return
            if isinstance(node, ast.Import) and not in_import_try:
                for alias in node.names:
                    norm = alias.name[4:] if alias.name.startswith("src.") else alias.name
                    if _match_known_mod(norm, forbidden_mods):
                        unguarded_priv.append(f"{rel}:{node.lineno} import {alias.name}")
            elif isinstance(node, ast.ImportFrom) and not in_import_try and node.level == 0 and node.module:
                if node.module == "src":
                    for alias in node.names:
                        if _match_known_mod(alias.name, forbidden_mods):
                            unguarded_priv.append(f"{rel}:{node.lineno} from src import {alias.name}")
                else:
                    norm = node.module[4:] if node.module.startswith("src.") else node.module
                    if _match_known_mod(norm, forbidden_mods):
                        unguarded_priv.append(f"{rel}:{node.lineno} from {node.module}")
            elif isinstance(node, ast.Call):
                fn = node.func
                is_ntf = (isinstance(fn, ast.Attribute) and fn.attr == "NamedTemporaryFile") or (
                    isinstance(fn, ast.Name) and fn.id == "NamedTemporaryFile"
                )
                if is_ntf:
                    named_temp_hits.append(f"{rel}:{node.lineno}")
            for child in ast.iter_child_nodes(node):
                _walk_check(rel, child, in_import_try)

        for rel in self.manifest["public_tests"]:
            abs_p = os.path.join(ROOT_DIR, rel)
            if not os.path.isfile(abs_p):
                continue
            with open(abs_p, "r", encoding="utf-8") as f:
                tree = ast.parse(f.read(), filename=abs_p)
            _walk_check(rel, tree, False)

        self.assertEqual(unguarded_priv, [], f"公开单测存在未加 try/except ImportError 保护的私有模块导入: {unguarded_priv}")
        self.assertEqual(named_temp_hits, [], f"公开单测禁用 NamedTemporaryFile（Windows CI 会因句柄锁报 PermissionError），请改用 TemporaryDirectory: {named_temp_hits}")

    @staticmethod
    def _collect_public_src_deps(rel: str, tree: ast.Module, public_mods: set[str]) -> list[tuple[str, int]]:
        """
        收集单个公开 `src/` 模块（含 `src/<pkg>/*.py` 子包）对其他公开模块的依赖边 `(target_mod, lineno)`。
        仅豁免 `src/platform_compat.py` 中模块级 `def __getattr__` 弃用兼容 shim。
        """
        me = _src_rel_to_mod(rel)
        skip_nodes: set[int] = set()
        if rel == "src/platform_compat.py":
            for stmt in tree.body:
                if isinstance(stmt, ast.FunctionDef) and stmt.name == "__getattr__":
                    for sub in ast.walk(stmt):
                        skip_nodes.add(id(sub))

        edges: dict[str, int] = {}
        for node in ast.walk(tree):
            if id(node) in skip_nodes:
                continue
            if isinstance(node, ast.Import):
                for alias in node.names:
                    norm = alias.name[4:] if alias.name.startswith("src.") else alias.name
                    target = _match_known_mod(norm, public_mods)
                    if target and target != me:
                        edges.setdefault(target, node.lineno)
            elif isinstance(node, ast.ImportFrom):
                if node.level > 0:
                    base_mod = _resolve_relative_import(rel, node.level, node.module)
                elif node.module == "src":
                    base_mod = ""
                elif node.module and node.module.startswith("src."):
                    base_mod = node.module[4:]
                elif node.module:
                    base_mod = node.module
                else:
                    continue

                base_hit = _match_known_mod(base_mod, public_mods) if base_mod else ""
                for alias in node.names:
                    target = ""
                    if alias.name != "*":
                        cand = f"{base_mod}.{alias.name}" if base_mod else alias.name
                        target = _match_known_mod(cand, public_mods)
                    if not target:
                        target = base_hit
                    if target and target != me:
                        edges.setdefault(target, node.lineno)
        return sorted(edges.items())

    @staticmethod
    def _find_cycle_paths(graph: dict[str, dict[str, int]]) -> list[str]:
        """Tarjan SCC + 精确环路还原，返回形如 `A -> B -> A (L10 -> L20)` 的环路描述列表。"""
        index = 0
        indices: dict[str, int] = {}
        lowlink: dict[str, int] = {}
        stack: list[str] = []
        on_stack: set[str] = set()
        sccs: list[list[str]] = []

        def _strongconnect(v: str) -> None:
            nonlocal index
            indices[v] = lowlink[v] = index
            index += 1
            stack.append(v)
            on_stack.add(v)
            for w in sorted(graph.get(v, {})):
                if w not in indices:
                    _strongconnect(w)
                    lowlink[v] = min(lowlink[v], lowlink[w])
                elif w in on_stack:
                    lowlink[v] = min(lowlink[v], indices[w])
            if lowlink[v] == indices[v]:
                comp: list[str] = []
                while True:
                    w = stack.pop()
                    on_stack.remove(w)
                    comp.append(w)
                    if w == v:
                        break
                if len(comp) > 1:
                    sccs.append(sorted(comp))

        for node in sorted(graph):
            if node not in indices:
                _strongconnect(node)

        cycle_msgs: list[str] = []
        for comp in sccs:
            comp_set = set(comp)
            start = comp[0]
            # BFS 找一条从 start 出发再回到 start 的最短代表环
            queue: list[tuple[str, list[str]]] = [(start, [start])]
            visited_in_bfs: set[str] = set()
            found_path: list[str] | None = None
            while queue and found_path is None:
                cur, path = queue.pop(0)
                for nxt in sorted(graph.get(cur, {})):
                    if nxt not in comp_set:
                        continue
                    if nxt == start and len(path) > 1:
                        found_path = path + [start]
                        break
                    if nxt not in visited_in_bfs:
                        visited_in_bfs.add(nxt)
                        queue.append((nxt, path + [nxt]))
            if found_path:
                hops = [
                    f"{found_path[i]}(L{graph[found_path[i]][found_path[i + 1]]})"
                    for i in range(len(found_path) - 1)
                ] + [found_path[-1]]
                cycle_msgs.append(" -> ".join(hops))
            else:
                cycle_msgs.append(f"SCC({', '.join(comp)})")
        return cycle_msgs

    @staticmethod
    def _collect_cross_module_private_hits(
        rel: str,
        tree: ast.Module,
        public_mods: set[str],
    ) -> list[str]:
        """检测单个公开模块是否存在跨模块导入或访问其他公开模块私有符号 `_xxx`。"""
        me = _src_rel_to_mod(rel)
        mod_aliases: dict[str, str] = {}
        dotted_mod_refs: dict[str, str] = {}
        bad_hits: list[str] = []

        def _is_private_name(name: str) -> bool:
            return name.startswith("_") and not (name.startswith("__") and name.endswith("__"))

        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    norm = alias.name[4:] if alias.name.startswith("src.") else alias.name
                    target = _match_known_mod(norm, public_mods)
                    if not target or target == me:
                        continue
                    if alias.asname:
                        mod_aliases[alias.asname] = target
                    elif "." not in alias.name:
                        mod_aliases[alias.name] = target
                    else:
                        dotted_mod_refs[alias.name] = target
                        if not alias.name.startswith("src."):
                            top = alias.name.split(".")[0]
                            if top in public_mods and top != me:
                                mod_aliases.setdefault(top, top)
            elif isinstance(node, ast.ImportFrom):
                if node.level > 0:
                    base_mod = _resolve_relative_import(rel, node.level, node.module)
                elif node.module == "src":
                    base_mod = ""
                elif node.module and node.module.startswith("src."):
                    base_mod = node.module[4:]
                elif node.module:
                    base_mod = node.module
                else:
                    continue

                base_hit = _match_known_mod(base_mod, public_mods) if base_mod else ""
                for alias in node.names:
                    if alias.name == "*":
                        continue
                    cand = f"{base_mod}.{alias.name}" if base_mod else alias.name
                    if cand in public_mods:
                        if cand != me:
                            mod_aliases[alias.asname or alias.name] = cand
                        continue
                    if base_hit and base_hit != me and _is_private_name(alias.name):
                        bad_hits.append(f"L{node.lineno}: from {base_mod or '.'} import {alias.name}")

        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and _is_private_name(node.attr):
                chain = _attr_chain(node.value)
                if not chain:
                    continue
                if len(chain) == 1:
                    target_mod = mod_aliases.get(chain[0])
                    if target_mod and target_mod != me:
                        bad_hits.append(f"L{node.lineno}: {chain[0]}({target_mod}).{node.attr}")
                else:
                    dotted_key = ".".join(chain)
                    target_mod = dotted_mod_refs.get(dotted_key)
                    if not target_mod and chain[0] in mod_aliases:
                        cand_mod = f"{mod_aliases[chain[0]]}.{'.'.join(chain[1:])}"
                        target_mod = _match_known_mod(cand_mod, public_mods)
                    if target_mod and target_mod != me:
                        bad_hits.append(f"L{node.lineno}: {dotted_key}({target_mod}).{node.attr}")

        return sorted(set(bad_hits))

    def test_public_src_dependency_graph_is_strict_dag(self):
        """第 3 刀 DAG 守卫：断言公开 src/（含递归子包）顶层与运行期依赖构成严格有向无环图（0 循环依赖）。"""
        public_src = self.public_src_files
        public_mods = {m for m in (_src_rel_to_mod(p) for p in public_src) if m}
        graph: dict[str, dict[str, int]] = {}
        for rel in public_src:
            me = _src_rel_to_mod(rel)
            if not me:
                continue
            tree = self.public_src_trees[rel]
            graph[me] = dict(self._collect_public_src_deps(rel, tree, public_mods))

        cycles = self._find_cycle_paths(graph)
        self.assertEqual(cycles, [], f"检测到公开 src/ 存在循环依赖环路: {cycles}")

    def test_no_cross_module_private_symbol_imports(self):
        """第 3 刀封装守卫：禁止任何公开 src/ 模块（含子包）跨模块导入或访问其他公开模块的私有符号 `_xxx`。"""
        public_src = list(self.manifest["public_src_files"])
        public_mods = {m for m in (_src_rel_to_mod(p) for p in public_src) if m}
        violations: dict[str, list[str]] = {}

        for rel in public_src:
            tree = self.public_src_trees[rel]
            bad_hits = self._collect_cross_module_private_hits(rel, tree, public_mods)
            if bad_hits:
                violations[rel] = bad_hits

        self.assertEqual(violations, {}, f"检测到公开源码存在跨模块私有符号导入/访问: {violations}")

    def test_subpackage_guard_helpers_handle_nested_and_relative_imports(self):
        """Phase 0 子包守卫自检：验证递归 `src/<pkg>/*.py` 的白名单、DAG 环检、相对导入与跨模块私有符号拦截。"""
        fake_public_src = [
            "src/ev/__init__.py",
            "src/ev/constants.py",
            "src/ev/shop.py",
            "src/ev_engine.py",
        ]
        local_mods = {_src_rel_to_mod(p) for p in fake_public_src}
        self.assertEqual(local_mods, {"ev", "ev.constants", "ev.shop", "ev_engine"})
        self.assertEqual(_src_rel_to_spec_excludes("src/ev/__init__.py"), ["ev"])
        self.assertEqual(_src_rel_to_spec_excludes("src/ev/constants.py"), ["ev", "ev.constants"])
        self.assertEqual(_src_rel_to_spec_excludes("src/experimental"), ["experimental"])

        # 1. 子包内相对导入 / 点分导入识别为本地模块，不误报外部依赖或违反 rt1 白名单
        shop_tree = ast.parse(
            "import json\n"
            "import ev.constants\n"
            "from . import constants\n"
            "from .constants import FOO\n"
            "from src.ev.constants import BAR\n",
            "src/ev/shop.py",
        )
        top_ext, _, all_imp = _collect_ast_imports(shop_tree, local_mods, current_rel="src/ev/shop.py")
        self.assertEqual(top_ext, {"json"})
        self.assertIn("ev.constants", all_imp)

        # 2. 相对导入穿透私有模块也必须被捕获
        bad_rel_tree = ast.parse("from .. import auto_driver\n", "src/ev/shop.py")
        _, _, bad_imp = _collect_ast_imports(bad_rel_tree, local_mods, current_rel="src/ev/shop.py")
        self.assertIn("auto_driver", bad_imp)

        # 3. 合法分层 DAG（ev -> ev.shop -> ev.constants）应 0 环；引入相对环路必须检出
        init_tree = ast.parse("from .shop import calc\n", "src/ev/__init__.py")
        const_ok_tree = ast.parse("FOO = 1\n", "src/ev/constants.py")
        ok_graph = {
            "ev": dict(self._collect_public_src_deps("src/ev/__init__.py", init_tree, local_mods)),
            "ev.shop": dict(self._collect_public_src_deps("src/ev/shop.py", shop_tree, local_mods)),
            "ev.constants": dict(self._collect_public_src_deps("src/ev/constants.py", const_ok_tree, local_mods)),
        }
        self.assertEqual(ok_graph["ev"], {"ev.shop": 1})
        self.assertEqual(ok_graph["ev.shop"], {"ev.constants": 2})
        self.assertEqual(self._find_cycle_paths(ok_graph), [])

        const_cycle_tree = ast.parse("from .shop import calc\n", "src/ev/constants.py")
        bad_graph = dict(ok_graph)
        bad_graph["ev.constants"] = dict(
            self._collect_public_src_deps("src/ev/constants.py", const_cycle_tree, local_mods)
        )
        self.assertTrue(self._find_cycle_paths(bad_graph))

        # 4. 子包相对/点分私有符号访问必须被封装守卫拦截
        priv_tree = ast.parse(
            "import ev.constants\n"
            "from .constants import _secret\n"
            "x = ev.constants._hidden\n",
            "src/ev/shop.py",
        )
        hits = self._collect_cross_module_private_hits("src/ev/shop.py", priv_tree, local_mods)
        self.assertEqual(len(hits), 2, hits)

    def test_js_syntax_with_node(self):
        node_bin = shutil.which("node")
        if not node_bin:
            self.skipTest("当前环境未安装 node，跳过 JS 语法检查")

        js_dir = os.path.join(ROOT_DIR, "dashboard", "js")
        self.assertTrue(os.path.isdir(js_dir), f"缺少前端目录: {js_dir}")
        targets = sorted(
            os.path.join(js_dir, fn)
            for fn in os.listdir(js_dir)
            if fn.endswith(".js")
        )
        self.assertTrue(targets, "dashboard/js/ 下未发现任何 .js 文件")

        for worker_rel in ("packaging/worker/index.js", "worker/index.js"):
            wp = os.path.join(ROOT_DIR, worker_rel)
            if os.path.isfile(wp):
                targets.append(wp)
                break

        ok, detail = check_js_files_syntax_with_node(
            targets,
            node_bin=node_bin,
            cwd=ROOT_DIR,
            timeout=45.0,
        )
        self.assertTrue(ok, f"JS 语法校验失败:\n{detail}")

    def test_node_batch_syntax_helper_catches_invalid_js(self):
        node_bin = shutil.which("node")
        if not node_bin:
            self.skipTest("当前环境未安装 node，跳过 JS 语法检查器自测")

        with tempfile.TemporaryDirectory(prefix="lqsn_js_chk_") as td:
            good_esm = os.path.join(td, "good_esm.js")
            good_cjs = os.path.join(td, "good_cjs.js")
            bad_js = os.path.join(td, "bad.js")
            with open(good_esm, "w", encoding="utf-8") as f:
                f.write("export function ok(x) { return x + 1; }\n")
            with open(good_cjs, "w", encoding="utf-8") as f:
                f.write("function helper(a) { return a * 2; }\n")
            with open(bad_js, "w", encoding="utf-8") as f:
                f.write("export function broken( { return 1; }\n")

            ok_good, err_good = check_js_files_syntax_with_node(
                [good_esm, good_cjs],
                node_bin=node_bin,
                cwd=td,
                timeout=30.0,
            )
            self.assertTrue(ok_good, err_good)

            ok_bad, err_bad = check_js_files_syntax_with_node(
                [good_esm, bad_js],
                node_bin=node_bin,
                cwd=td,
                timeout=30.0,
            )
            self.assertFalse(ok_bad, "单进程批量 JS 语法检查必须拦住真实语法错误")
            self.assertIn("bad.js", err_bad)

    def test_equipment_catalog_zero_drift(self):
        """防新限定器材漏入库/缺图标/掉进「未上榜」的五重零漂移守卫。"""
        import coach_catalogs

        guide_path = os.path.join(ROOT_DIR, "data", "equipment_guide_db.json")
        icons_dir = os.path.join(ROOT_DIR, "data", "hoopgirls", "equipment_icons")
        with open(guide_path, "r", encoding="utf-8") as f:
            guide_db = json.load(f)
        equips = guide_db.get("equipments") or {}
        self.assertTrue(equips, "equipment_guide_db.json 不能为空")

        # 1. 禁止「仅写 coach_catalogs 兜底字典却未正式入表 equipment_guide_db.json」的旁路脱节
        for cid, stat_id in getattr(coach_catalogs, "_VERIFIED_EXTRA_EQUIP_PREF_BY_ID", {}).items():
            key = str(cid)
            self.assertIn(
                key,
                equips,
                f"coach_catalogs 兜底器材 {cid} 尚未正式录入 data/equipment_guide_db.json，请先同步 build_equipment_guide_db.py 并重建！",
            )
            self.assertTrue(equips[key].get("released"), f"器材 {cid} 在 equipment_guide_db.json 中未标记 released=True")
            self.assertEqual(
                int(equips[key].get("stat_id", -1)),
                int(stat_id),
                f"器材 {cid} 在 coach_catalogs 与 equipment_guide_db.json 的 stat_id 不一致",
            )

        # 2. 所有实装 SSR 器材必须字段完整、有物理图标，且动作卡动作色非空
        valid_stat_ids = {0, 101, 102, 103, 104, 105, 106}
        for cid, eq in equips.items():
            if not eq.get("released") or eq.get("rarity") != "SSR":
                continue
            self.assertIn(int(eq.get("stat_id", -1)), valid_stat_ids, f"SSR 器材 {cid}({eq.get('name')}) 缺少合法 stat_id")
            self.assertNotEqual(eq.get("official_tag"), "待确认", f"SSR 器材 {cid}({eq.get('name')}) 仍为待确认标签")
            icon_file = str(eq.get("icon_file") or "")
            self.assertTrue(icon_file, f"SSR 器材 {cid}({eq.get('name')}) 缺少 icon_file")
            self.assertTrue(
                os.path.isfile(os.path.join(icons_dir, icon_file)),
                f"SSR 器材 {cid}({eq.get('name')}) 图标缺失: {os.path.join(icons_dir, icon_file)}",
            )
            if "动作" in str(eq.get("official_tag") or "") or "行为卡" in str(eq.get("official_tag") or ""):
                self.assertIn(
                    eq.get("action_card_style"),
                    ("速", "技", "力", "待核验"),
                    f"动作卡 SSR {cid}({eq.get('name')}) 缺少 action_card_style",
                )

        # 3. 主仓存在构建脚本时，守卫 NEW_SEASON_EQUIP_STUBS / COMMUNITY_TIERS / pending_icons 零漂移
        build_script = os.path.join(ROOT_DIR, "scripts", "build_equipment_guide_db.py")
        if os.path.isfile(build_script):
            spec = importlib.util.spec_from_file_location("build_equipment_guide_db_guard", build_script)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            pending_dir = os.path.join(ROOT_DIR, "screenshots", "pending_icons")
            for stub_name, stub in getattr(mod, "NEW_SEASON_EQUIP_STUBS", {}).items():
                sid = stub.get("id")
                if sid is None:
                    continue
                key = str(sid)
                self.assertIn(
                    key,
                    equips,
                    f"NEW_SEASON_EQUIP_STUBS 已定 ID 的新器材 {stub_name}({sid}) 未生成进 equipment_guide_db.json，请运行 build_equipment_guide_db.py --guide-only",
                )
                self.assertIn(stub_name, mod.CALIBRATED_73_BY_NAME, f"新器材 {stub_name} 缺少 CALIBRATED_73_BY_NAME 面板配置")
                self.assertIn(
                    stub_name,
                    mod.COMMUNITY_TIERS,
                    f"新器材 {stub_name}({sid}) 缺少 COMMUNITY_TIERS 实战分档，会掉进「未上榜」低分而被旧卡反超！",
                )
                self.assertNotEqual(
                    equips[key].get("community_tier"),
                    "未上榜",
                    f"新器材 {stub_name}({sid}) 在 equipment_guide_db.json 仍为未上榜，请重跑 build_equipment_guide_db.py --guide-only",
                )
                pending_icon = os.path.join(pending_dir, f"{stub_name}.png")
                self.assertFalse(
                    os.path.isfile(pending_icon),
                    f"新器材 {stub_name}({sid}) 已定 ID，请将 {pending_icon} 迁入 data/hoopgirls/equipment_icons/{sid}_{stub_name}.png",
                )

    def test_no_unregistered_src_python_files(self):
        """防新增 src/**/*.py 漏登清单守卫：必须列入 public_src_files 或 private_forbidden_paths。"""
        public_src = {str(p).replace("\\", "/").strip("/") for p in self.manifest["public_src_files"]}
        forbidden_src = [
            str(p).replace("\\", "/").rstrip("/")
            for p in self.manifest["private_forbidden_paths"]
            if str(p).replace("\\", "/").startswith("src/")
        ]
        src_dir = os.path.join(ROOT_DIR, "src")
        self.assertTrue(os.path.isdir(src_dir), f"缺少源码目录: {src_dir}")

        unregistered: list[str] = []
        for cur_root, dirs, files in os.walk(src_dir):
            dirs[:] = sorted(d for d in dirs if d != "__pycache__")
            for fn in sorted(files):
                if not fn.endswith(".py"):
                    continue
                rel = os.path.relpath(os.path.join(cur_root, fn), ROOT_DIR).replace(os.sep, "/")
                if rel in public_src:
                    continue
                if any(rel == fp or rel.startswith(fp + "/") for fp in forbidden_src):
                    continue
                unregistered.append(rel)

        self.assertEqual(
            unregistered,
            [],
            f"发现未登记于 packaging/release_manifest.json (public_src_files 或 private_forbidden_paths) 的 src/ 文件: {unregistered}",
        )

    def test_cloud_datapack_and_worker_doc_zero_drift(self):
        """防云端 Data Pack / Worker 总账文档腐烂守卫：校验全部 overlay 业务桶、obs_kind 与 D1 表均已收录。"""
        doc_path = os.path.join(ROOT_DIR, "docs", "cloud-datapack-and-worker.md")
        if not os.path.isfile(doc_path):
            self.skipTest("当前环境不含主仓开发文档 docs/cloud-datapack-and-worker.md")

        import re
        import crowd_dict

        with open(doc_path, "r", encoding="utf-8") as f:
            doc_text = f.read()

        # 1. Data Pack overlay.json 全部顶层业务桶（剔除通用元字段）
        meta_keys = {
            "schema",
            "dict_version",
            "ingest_enabled",
            "min_client_version",
            "published_at",
            "notes",
            "sig",
            "sha256",
        }
        empty_overlay = crowd_dict.build_empty_overlay()
        business_buckets = sorted(k for k in empty_overlay.keys() if k not in meta_keys)
        missing_buckets = [b for b in business_buckets if f"`{b}`" not in doc_text]
        self.assertEqual(
            missing_buckets,
            [],
            f"docs/cloud-datapack-and-worker.md 漏记以下 overlay 业务桶: {missing_buckets}",
        )

        # 2. POST /api/dict/observe 全部 obs_kind 枚举
        missing_kinds = sorted(k for k in crowd_dict.OBSERVE_KINDS if f"`{k}`" not in doc_text)
        self.assertEqual(
            missing_kinds,
            [],
            f"docs/cloud-datapack-and-worker.md 漏记以下 obs_kind 枚举: {missing_kinds}",
        )

        # 3. Worker D1 schema.sql 全部数据表（存在 schema.sql 时同步防漂移）
        schema_path = os.path.join(ROOT_DIR, "packaging", "worker", "schema.sql")
        if os.path.isfile(schema_path):
            with open(schema_path, "r", encoding="utf-8") as f:
                schema_sql = f.read()
            tables = sorted(
                set(
                    re.findall(
                        r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?([a-zA-Z0-9_]+)",
                        schema_sql,
                        flags=re.IGNORECASE,
                    )
                )
            )
            missing_tables = [t for t in tables if f"`{t}`" not in doc_text]
            self.assertEqual(
                missing_tables,
                [],
                f"docs/cloud-datapack-and-worker.md 漏记以下 D1 表: {missing_tables}",
            )

    def test_crowd_dict_worker_whitelist_zero_drift(self):
        """防双端漂移守卫：校验 src/crowd_dict.py 与 Worker index.js 全部白名单集合字节级对齐。"""
        worker_path = next(
            (
                p
                for p in (
                    os.path.join(ROOT_DIR, "packaging", "worker", "index.js"),
                    os.path.join(ROOT_DIR, "worker", "index.js"),
                )
                if os.path.isfile(p)
            ),
            None,
        )
        if not worker_path:
            self.skipTest("当前环境不含 Worker 源码 (packaging/worker/index.js 或 worker/index.js)")

        import re
        import crowd_dict as cd

        with open(worker_path, "r", encoding="utf-8") as f:
            wk_text = f.read()

        def _extract_js_set(const_name: str) -> set[str]:
            m = re.search(rf"const\s+{re.escape(const_name)}\s*=\s*new\s+Set\(\[(.*?)\]\);", wk_text, re.S)
            self.assertIsNotNone(m, f"Worker 源码缺少集合常量 {const_name}")
            body = m.group(1)
            vals = set(re.findall(r'"([^"]*)"', body))
            for spread_name in re.findall(r"\.\.\.([A-Z0-9_]+)", body):
                vals |= _extract_js_set(spread_name)
            return vals

        parity_pairs = [
            ("OBSERVE_KINDS", set(cd.OBSERVE_KINDS), "OBSERVE_KINDS"),
            ("CHAPTER_FAMILIES", set(cd.CHAPTER_FAMILIES), "CHAPTER_FAMILIES"),
            ("OVERLAY_STORE_BUCKETS", set(cd.CHAPTER_FAMILIES), "OVERLAY_STORE_BUCKETS"),
            ("CLEAN_GRADES", set(cd.CLEAN_GRADES), "CLEAN_GRADES"),
            ("STORE_OVERLAY_ALLOWED_KEYS", set(cd.STORE_OVERLAY_ALLOWED_KEYS), "OVERLAY_STORE_ITEM_KEYS"),
            ("STORE_OVERLAY_ALLOWED_CATS", set(cd.STORE_OVERLAY_ALLOWED_CATS), "OVERLAY_STORE_CATS"),
            ("STORE_OVERLAY_ALLOWED_MODES", set(cd.STORE_OVERLAY_ALLOWED_MODES), "OVERLAY_STORE_MODES"),
            ("STORE_OVERLAY_ALLOWED_TIERS", set(cd.STORE_OVERLAY_ALLOWED_TIERS), "OVERLAY_STORE_TIERS"),
            ("GASHA_OVERLAY_ALLOWED_KEYS", set(cd.GASHA_OVERLAY_ALLOWED_KEYS), "OVERLAY_GASHA_ITEM_KEYS"),
            ("GASHA_SPEC_ALLOWED_KEYS", set(cd.GASHA_SPEC_ALLOWED_KEYS), "OVERLAY_GASHA_SPEC_KEYS"),
            ("GASHA_TIER_COLORS", set(cd.GASHA_TIER_COLORS), "OVERLAY_TIER_COLORS"),
            ("EVENT_CHOICE_ALLOWED_KEYS", set(cd.EVENT_CHOICE_ALLOWED_KEYS), "OVERLAY_EVENT_CHOICE_KEYS"),
            ("EVENT_BRANCH_ALLOWED_KEYS", set(cd.EVENT_BRANCH_ALLOWED_KEYS), "OVERLAY_EVENT_BRANCH_KEYS"),
            ("WISH_TASK_ALLOWED_KEYS", set(cd.WISH_TASK_ALLOWED_KEYS), "OVERLAY_WISH_TASK_KEYS"),
            ("WISH_TASK_KINDS", set(cd.WISH_TASK_KINDS), "WISH_TASK_KINDS"),
            ("WISH_GUIDE_ALLOWED_KEYS", set(cd.WISH_GUIDE_ALLOWED_KEYS), "OVERLAY_WISH_GUIDE_KEYS"),
            ("SKILL_OVERLAY_ALLOWED_KEYS", set(cd.SKILL_OVERLAY_ALLOWED_KEYS), "OVERLAY_SKILL_OVERRIDE_KEYS"),
            ("VERIFIED_OVERRIDE_BUCKETS", set(cd.VERIFIED_OVERRIDE_BUCKETS), "OVERLAY_VERIFIED_OVERRIDE_BUCKETS"),
            ("OBSERVE_PAYLOAD_ALLOWED_KEYS", set(cd.OBSERVE_PAYLOAD_ALLOWED_KEYS), "OBSERVE_PAYLOAD_ALLOWED_KEYS"),
            ("OVERLAY_PUT_KEYS", set(cd.build_empty_overlay().keys()), "OVERLAY_PUT_KEYS"),
            ("OVERLAY_VERIFIED_OVERRIDE_CHAPTERS", {"blizzard", "ch5"}, "OVERLAY_VERIFIED_OVERRIDE_CHAPTERS"),
        ]
        for label, py_set, js_name in parity_pairs:
            js_set = _extract_js_set(js_name)
            self.assertEqual(
                py_set,
                js_set,
                f"Python({label}) 与 Worker({js_name}) 白名单漂移: "
                f"py-js={sorted(py_set - js_set)}, js-py={sorted(js_set - py_set)}",
            )


if __name__ == "__main__":
    unittest.main()
