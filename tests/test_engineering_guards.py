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
import subprocess
import sys
import unittest

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for p in (ROOT_DIR, os.path.join(ROOT_DIR, "src"), os.path.join(ROOT_DIR, "scripts")):
    if p not in sys.path:
        sys.path.insert(0, p)

import bootstrap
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


def _collect_ast_imports(tree: ast.AST, local_mods: set[str]) -> tuple[set[str], set[str], set[str]]:
    """
    收集 AST 中的全部模块导入（含顶层与函数/分支内）：
    返回 (top_external_mods, strict_dotted_mods, all_imported_roots)。
    """
    top_external: set[str] = set()
    dotted_strict: set[str] = set()
    all_roots: set[str] = set()

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                name = alias.name
                m0 = name.split(".")[0]
                all_roots.add(m0)
                if m0 in local_mods or m0 in _OPTIONAL_OR_PLATFORM_MODS or m0 == "__future__":
                    continue
                top_external.add(m0)
                if "." in name and m0 in _STRICT_DOTTED_TOP_MODS:
                    dotted_strict.add(name)
        elif isinstance(node, ast.ImportFrom):
            if node.level != 0 or not node.module:
                continue
            mod = node.module
            m0 = mod.split(".")[0]
            # 兼容 `from src import storage_io` / `from src.skill_advisor import ...`
            if m0 == "src":
                parts = mod.split(".")
                if len(parts) >= 2:
                    all_roots.add(parts[1])
                else:
                    for alias in node.names:
                        all_roots.add(alias.name.split(".")[0])
                continue

            all_roots.add(m0)
            if m0 in local_mods or m0 in _OPTIONAL_OR_PLATFORM_MODS or m0 == "__future__":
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
                    all_roots.add(arg0.value.split(".")[0])

    return top_external, dotted_strict, all_roots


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
        local_mods = {os.path.splitext(os.path.basename(p))[0] for p in public_src}

        boot_tree = self.public_src_trees["src/bootstrap.py"]
        boot_top, boot_dotted, _ = _collect_ast_imports(boot_tree, local_mods)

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
            top_ext, dotted_strict, _ = _collect_ast_imports(tree, local_mods)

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
            self.assertIn("release_manifest.json", f.read())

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
        for rel in self.manifest["public_src_files"]:
            mod = os.path.splitext(os.path.basename(rel))[0]
            if rel != "src/bootstrap.py":
                self.assertIn(mod, spec_ns["excludes"])
        for rel in self.manifest["private_forbidden_paths"]:
            if rel.startswith("src/") and rel.endswith(".py"):
                self.assertIn(os.path.splitext(os.path.basename(rel))[0], spec_ns["excludes"])

        # 校验真值表中列出的公开静态文件与测试文件真实存在
        for rel in self.manifest["public_static_files"] + self.manifest["public_tests"]:
            self.assertTrue(os.path.isfile(os.path.join(ROOT_DIR, rel)), f"release_manifest 声明的文件缺失: {rel}")

    def test_no_forbidden_private_imports_in_public_src(self):
        public_src = self.public_src_files
        local_mods = {os.path.splitext(os.path.basename(p))[0] for p in public_src}
        forbidden_mods = {
            os.path.splitext(os.path.basename(p))[0]
            for p in self.manifest["private_forbidden_paths"]
            if p.startswith("src/") and p.endswith(".py")
        }

        violations: dict[str, list[str]] = {}
        for rel in public_src:
            tree = self.public_src_trees[rel]
            _, _, all_roots = _collect_ast_imports(tree, local_mods)
            hit = sorted(m for m in all_roots if m in forbidden_mods)
            if hit:
                violations[rel] = hit

        self.assertEqual(violations, {}, f"公开源码中存在私有/冻结模块导入残留: {violations}")

    def test_public_tests_guard_private_imports_and_win_tempfiles(self):
        """公开单测防 CI 红灯守卫：私有模块导入必须包在 try/except ImportError 内，且禁用 NamedTemporaryFile 避免 Windows 句柄锁。"""
        forbidden_mods = {
            os.path.splitext(os.path.basename(p))[0]
            for p in self.manifest["private_forbidden_paths"]
            if p.startswith("src/") and p.endswith(".py")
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
                    m0 = alias.name.split(".")[0]
                    if m0 in forbidden_mods:
                        unguarded_priv.append(f"{rel}:{node.lineno} import {alias.name}")
            elif isinstance(node, ast.ImportFrom) and not in_import_try and node.level == 0 and node.module:
                parts = node.module.split(".")
                target = parts[1] if (parts[0] == "src" and len(parts) >= 2) else parts[0]
                if target in forbidden_mods:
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
        收集单个公开 `src/*.py` 对其他公开 `src/*.py` 的全部依赖边 `(target_mod, lineno)`。
        仅豁免 `src/platform_compat.py` 中模块级 `def __getattr__` 弃用兼容 shim。
        """
        me = os.path.splitext(os.path.basename(rel))[0]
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
                    m0 = alias.name.split(".")[0]
                    if m0 in public_mods and m0 != me and m0 not in edges:
                        edges[m0] = node.lineno
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                mod = node.module
                m0 = mod.split(".")[0]
                if m0 == "src":
                    parts = mod.split(".")
                    if len(parts) >= 2 and parts[1] in public_mods and parts[1] != me:
                        edges.setdefault(parts[1], node.lineno)
                    else:
                        for alias in node.names:
                            if alias.name in public_mods and alias.name != me:
                                edges.setdefault(alias.name, node.lineno)
                elif m0 in public_mods and m0 != me:
                    edges.setdefault(m0, node.lineno)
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

    def test_public_src_dependency_graph_is_strict_dag(self):
        """第 3 刀 DAG 守卫：断言公开 src/ 顶层与运行期依赖构成严格有向无环图（0 循环依赖）。"""
        public_src = self.public_src_files
        public_mods = {os.path.splitext(os.path.basename(p))[0] for p in public_src}
        graph: dict[str, dict[str, int]] = {}
        for rel in public_src:
            me = os.path.splitext(os.path.basename(rel))[0]
            tree = self.public_src_trees[rel]
            graph[me] = dict(self._collect_public_src_deps(rel, tree, public_mods))

        cycles = self._find_cycle_paths(graph)
        self.assertEqual(cycles, [], f"检测到公开 src/ 存在循环依赖环路: {cycles}")

    def test_no_cross_module_private_symbol_imports(self):
        """第 3 刀封装守卫：禁止任何公开 src/ 模块跨模块导入或访问其他公开模块的私有符号 `_xxx`。"""
        public_src = list(self.manifest["public_src_files"])
        public_mods = {os.path.splitext(os.path.basename(p))[0] for p in public_src}
        violations: dict[str, list[str]] = {}

        def _is_private_name(name: str) -> bool:
            return name.startswith("_") and not (name.startswith("__") and name.endswith("__"))

        for rel in public_src:
            me = os.path.splitext(os.path.basename(rel))[0]
            tree = self.public_src_trees[rel]
            mod_aliases: dict[str, str] = {}
            bad_hits: list[str] = []

            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        parts = alias.name.split(".")
                        m0 = parts[0]
                        if m0 in public_mods and m0 != me and len(parts) == 1:
                            mod_aliases[alias.asname or m0] = m0
                        elif m0 == "src" and len(parts) == 2 and parts[1] in public_mods and parts[1] != me and alias.asname:
                            mod_aliases[alias.asname] = parts[1]
                elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                    mod = node.module
                    m0 = mod.split(".")[0]
                    target_mod = ""
                    if m0 == "src":
                        parts = mod.split(".")
                        if len(parts) >= 2 and parts[1] in public_mods and parts[1] != me:
                            target_mod = parts[1]
                        elif len(parts) == 1:
                            for alias in node.names:
                                if alias.name in public_mods and alias.name != me:
                                    mod_aliases[alias.asname or alias.name] = alias.name
                            continue
                    elif m0 in public_mods and m0 != me:
                        target_mod = m0

                    if target_mod:
                        for alias in node.names:
                            if _is_private_name(alias.name):
                                bad_hits.append(f"L{node.lineno}: from {mod} import {alias.name}")

            for node in ast.walk(tree):
                if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
                    target_mod = mod_aliases.get(node.value.id)
                    if target_mod and _is_private_name(node.attr):
                        bad_hits.append(f"L{node.lineno}: {node.value.id}({target_mod}).{node.attr}")

            if bad_hits:
                violations[rel] = sorted(set(bad_hits))

        self.assertEqual(violations, {}, f"检测到公开源码存在跨模块私有符号导入/访问: {violations}")

    def test_js_syntax_with_node(self):
        node_bin = shutil.which("node")
        if not node_bin:
            self.skipTest("当前环境未安装 node，跳过 JS 语法检查")

        js_dir = os.path.join(ROOT_DIR, "dashboard", "js")
        self.assertTrue(os.path.isdir(js_dir), f"缺少前端目录: {js_dir}")
        dashboard_js = sorted(
            os.path.join(js_dir, fn)
            for fn in os.listdir(js_dir)
            if fn.endswith(".js")
        )
        self.assertTrue(dashboard_js, "dashboard/js/ 下未发现任何 .js 文件")

        for js_path in dashboard_js:
            with open(js_path, "r", encoding="utf-8") as f:
                js_src = f.read()
            proc = subprocess.run(
                [node_bin, "--check", js_path],
                cwd=ROOT_DIR,
                capture_output=True,
                text=True,
                timeout=15,
            )
            if proc.returncode != 0 and (
                "Cannot use import statement outside a module" in proc.stderr
                or "Unexpected token 'export'" in proc.stderr
            ):
                proc = subprocess.run(
                    [node_bin, "--input-type=module", "--check"],
                    input=js_src,
                    cwd=ROOT_DIR,
                    capture_output=True,
                    text=True,
                    timeout=15,
                )
            self.assertEqual(proc.returncode, 0, f"JS 语法校验失败 ({js_path}):\n{proc.stderr}\n{proc.stdout}")

        for worker_rel in ("packaging/worker/index.js", "worker/index.js"):
            wp = os.path.join(ROOT_DIR, worker_rel)
            if os.path.isfile(wp):
                proc = subprocess.run(
                    [node_bin, "--check", wp],
                    cwd=ROOT_DIR,
                    capture_output=True,
                    text=True,
                    timeout=15,
                )
                self.assertEqual(proc.returncode, 0, f"JS 语法校验失败 ({wp}):\n{proc.stderr}\n{proc.stdout}")
                break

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


if __name__ == "__main__":
    unittest.main()
