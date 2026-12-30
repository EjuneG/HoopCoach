#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
tests/helpers.py — 公共测试辅助工具集（无任何私有模块依赖，可随公开仓一同导出）

收敛此前分散在多个测试文件中的重复 Mock/Stub：
- DummyVar / DummyRoot / FakeTk / DummyHUD
- FakeUrlopenResponse / http_json_request
- DashboardTestEnv / DashboardTestServer / isolated_dashboard_env / isolated_dashboard_server
"""

from __future__ import annotations

import atexit
import contextlib
from dataclasses import dataclass
import json
import os
import re
import select
import shutil
import subprocess
import sys
import tempfile
import threading
import urllib.error
import urllib.request
from typing import Any, Iterator, Sequence
from unittest import mock

_OFFSCREEN_XVFB_LOCK = threading.Lock()
_OFFSCREEN_XVFB_PROC: subprocess.Popen | None = None
_OFFSCREEN_XVFB_DISPLAY: str | None = None


def _stop_offscreen_xvfb() -> None:
    global _OFFSCREEN_XVFB_PROC, _OFFSCREEN_XVFB_DISPLAY
    proc = _OFFSCREEN_XVFB_PROC
    _OFFSCREEN_XVFB_PROC = None
    _OFFSCREEN_XVFB_DISPLAY = None
    if proc is None:
        return
    try:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=2.0)
            except Exception:
                proc.kill()
                proc.wait(timeout=1.0)
    except Exception:
        pass


def ensure_offscreen_tk_display() -> bool:
    """Linux 下兜底将直跑的真实 Tk 单测隔离至本进程专属后台 Xvfb，避免测试窗闪屏抢焦点。

    - 若已在 `xvfb-run` / `offscreen-ui` 隔离下（`HOOPCOACH_XVFB_ACTIVE=1` 或 `OFFSCREEN_UI_ACTIVE=1`），
      或显式允许宿主屏幕（`HOOPCOACH_ALLOW_HOST_DISPLAY=1`），或非 Linux 平台，直接零开销返回 True。
    - 若未安装 `Xvfb` 或启动失败，安全返回 False，交由原有 Tk 探测逻辑决定是否跳过。
    """
    global _OFFSCREEN_XVFB_PROC, _OFFSCREEN_XVFB_DISPLAY
    if not sys.platform.startswith("linux"):
        return True
    if (
        os.environ.get("HOOPCOACH_ALLOW_HOST_DISPLAY") == "1"
        or os.environ.get("HOOPCOACH_XVFB_ACTIVE") == "1"
        or os.environ.get("OFFSCREEN_UI_ACTIVE") == "1"
    ):
        return True

    def _activate_env(disp: str) -> None:
        os.environ["DISPLAY"] = disp
        os.environ.pop("WAYLAND_DISPLAY", None)
        os.environ.pop("XAUTHORITY", None)
        os.environ["GDK_BACKEND"] = "x11"
        os.environ["QT_QPA_PLATFORM"] = "xcb"
        os.environ["HOOPCOACH_XVFB_ACTIVE"] = "1"

    with _OFFSCREEN_XVFB_LOCK:
        if _OFFSCREEN_XVFB_PROC is not None and _OFFSCREEN_XVFB_PROC.poll() is None and _OFFSCREEN_XVFB_DISPLAY:
            _activate_env(_OFFSCREEN_XVFB_DISPLAY)
            return True

        xvfb_bin = shutil.which("Xvfb")
        if not xvfb_bin:
            return False

        r_fd, w_fd = os.pipe()
        proc: subprocess.Popen | None = None
        try:
            proc = subprocess.Popen(
                [xvfb_bin, "-displayfd", str(w_fd), "-screen", "0", "1920x1080x24", "-nolisten", "tcp"],
                pass_fds=(w_fd,),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            os.close(w_fd)
            w_fd = -1
            ready, _, _ = select.select([r_fd], [], [], 5.0)
            raw_num = os.read(r_fd, 64).decode("ascii", errors="ignore").strip() if ready else ""
            if not raw_num.isdigit() or proc.poll() is not None:
                raise RuntimeError(f"Xvfb failed to report display number: {raw_num!r}")
            disp = f":{raw_num}"
            _OFFSCREEN_XVFB_PROC = proc
            _OFFSCREEN_XVFB_DISPLAY = disp
            atexit.register(_stop_offscreen_xvfb)
            _activate_env(disp)
            return True
        except Exception:
            if proc is not None and proc.poll() is None:
                try:
                    proc.terminate()
                    proc.wait(timeout=1.0)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass
            return False
        finally:
            if w_fd >= 0:
                try:
                    os.close(w_fd)
                except OSError:
                    pass
            try:
                os.close(r_fd)
            except OSError:
                pass


class DummyVar:
    """轻量替代 tkinter.StringVar / BooleanVar 等变量对象。"""

    def __init__(self, value: Any = "") -> None:
        self._val = value

    def get(self) -> Any:
        return self._val

    def set(self, val: Any) -> None:
        self._val = val


class DummyRoot:
    """轻量替代 tkinter.Tk 根窗口，记录 after() 调度。"""

    def __init__(self) -> None:
        self.after_calls: list[tuple[int, object]] = []

    def after(self, ms: int, cb: object) -> str:
        self.after_calls.append((ms, cb))
        return f"after_{len(self.after_calls)}"


class FakeTk:
    """轻量替代 tkinter 模块（含 PhotoImage Base64 捕获），用于无 GUI 环境测试。"""

    def __init__(self) -> None:
        self.captured: dict[str, Any] = {}

    def PhotoImage(self, data: Any = None) -> tuple[str, int]:  # noqa: N802
        self.captured["data"] = data
        return ("fake-photo", len(data or ""))


class DummyHUD:
    """轻量替代 WindowsFloatingHUD / FloatingHUD，兼容调用序列与回合渲染断言。"""

    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[Any, ...]]] = []
        self._last_turn_scored: Any = None
        self._last_wk_adv: Any = None
        self._last_story_adv: Any = None
        self._last_skill_evals: Any = None
        self.turn_renders: list[tuple[int, int]] = []

    def render_note_selection(self, adv: Any, scan_badge: str = "", scan_status_line: str = "") -> None:
        self.calls.append(("render_note_selection", (adv, scan_badge, scan_status_line)))

    def render_skill_choice(self, state: Any, evals: Any) -> None:
        self._last_skill_evals = evals
        self.calls.append(("render_skill_choice", (state, evals)))

    def render_story_choice(self, state: Any, adv: Any) -> None:
        self._last_story_adv = adv
        self.calls.append(("render_story_choice", (state, adv)))

    def render_weekend_advice(self, state: Any, wk: Any) -> None:
        self._last_wk_adv = wk
        self.calls.append(("render_weekend_advice", (state, wk)))

    def render_turn(self, state: Any, scored: Any, shop_tip: str = "") -> None:
        self._last_turn_scored = scored
        if scored and isinstance(scored, list) and isinstance(scored[0], dict) and "idx" in scored[0]:
            exp_round = int(state.get("exp_round") or 0) if isinstance(state, dict) else 0
            self.turn_renders.append((exp_round, int(scored[0]["idx"])))
        self.calls.append(("render_turn", (state, scored, shop_tip)))

    def refresh_scene_overlay(self, state: Any) -> None:
        self.calls.append(("refresh_scene_overlay", (state,)))


class FakeUrlopenResponse:
    """轻量上下文管理器，模拟 urllib.request.urlopen 返回体。"""

    def __init__(self, payload: Any, status: int = 200) -> None:
        self.status = status
        if isinstance(payload, bytes):
            self._raw = payload
        elif isinstance(payload, str):
            self._raw = payload.encode("utf-8")
        else:
            self._raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")

    def __enter__(self) -> "FakeUrlopenResponse":
        return self

    def __exit__(self, *_args: Any) -> bool:
        return False

    def read(self) -> bytes:
        return self._raw


def http_json_request(
    url: str,
    method: str = "GET",
    payload: dict | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 10.0,
) -> tuple[int, dict]:
    """向本地或 Mock HTTP 服务发起 JSON 请求并返回 (status_code, json_dict)。"""
    data = None
    req_headers = {"Accept": "application/json"}
    if headers:
        req_headers.update(headers)
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req_headers.setdefault("Content-Type", "application/json; charset=utf-8")
    req = urllib.request.Request(url, data=data, headers=req_headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            return int(resp.status), json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as err:
        raw = err.read().decode("utf-8", errors="replace")
        return int(err.code), json.loads(raw) if raw.strip() else {}


@dataclass
class DashboardTestEnv:
    """isolated_dashboard_env() 暴露的隔离目录与文件路径集合。"""

    base_dir: str
    cfg_dir: str
    data_dir: str
    runs_dir: str
    archive_dir: str
    battles_dir: str
    plans_dir: str
    docs_dir: str
    heads_dir: str
    equips_dir: str
    dashboard_data_dir: str
    logs_dir: str
    hud_cfg_path: str
    note_ov_path: str
    note_pool_path: str
    note_cache_path: str
    equip_pool_path: str
    equip_ov_path: str
    roster_pool_path: str
    daily_queue_file: str
    daily_status_file: str
    account_snapshot_file: str
    account_state_md: str
    detailed_runs_path: str
    manifest_path: str
    hud_scan_state_path: str
    cloud_sync_cfg_path: str


@dataclass
class DashboardTestServer:
    """isolated_dashboard_server() 返回的隔离 HTTP 服务句柄。"""

    env: DashboardTestEnv
    engine: Any
    monitor: Any
    server: Any
    port: int
    url: str
    thread: threading.Thread


@contextlib.contextmanager
def isolated_dashboard_env(
    *,
    prefix: str = "lqsncoach_dash_",
    mock_snapshot: bool = True,
    mock_cloud_push: bool = True,
    mock_game_dirs: bool = True,
    isolate_advisors: bool = True,
    reset_scan_coordinator: bool = True,
    create_dirs: bool = True,
    docs_dir: str | None = None,
    logs_dir: str | None = None,
    cloud_sync_iterations: int | None = None,
) -> Iterator[DashboardTestEnv]:
    """统一隔离 DashboardEngine 与相关模块的所有可写路径常量到临时目录。

    - 默认自动 mock ``dashboard_server.export_static_snapshot``；如需验证真实快照导出，
      传 ``mock_snapshot=False``，快照仍会被重定向至临时 ``env.dashboard_data_dir``，
      绝不污染仓库 ``dashboard/data/snapshot.js`` 或 ``data/*.json``。
    - 传 ``isolate_advisors=True``（默认）同时隔离 ``note_advisor``、``equipment_advisor``、
      ``roster_pool`` 与 ``analyzer`` 的读写路径并自动刷新缓存。
    """
    import dashboard_server as ds
    import live_coach as lc
    import storage_io

    with tempfile.TemporaryDirectory(prefix=prefix) as base_dir:
        cfg_dir = os.path.join(base_dir, "config")
        data_dir = os.path.join(base_dir, "data")
        runs_dir = os.path.join(data_dir, "runs")
        archive_dir = os.path.join(runs_dir, "archive")
        battles_dir = os.path.join(data_dir, "battles")
        plans_dir = os.path.join(data_dir, "plans")
        eff_docs_dir = docs_dir if docs_dir is not None else os.path.join(base_dir, "docs")
        heads_dir = os.path.join(data_dir, "hoopgirls", "heads")
        equips_dir = os.path.join(data_dir, "hoopgirls", "equipment_icons")
        dashboard_data_dir = os.path.join(base_dir, "dashboard_data")
        eff_logs_dir = logs_dir if logs_dir is not None else os.path.join(base_dir, "Logs")

        env = DashboardTestEnv(
            base_dir=base_dir,
            cfg_dir=cfg_dir,
            data_dir=data_dir,
            runs_dir=runs_dir,
            archive_dir=archive_dir,
            battles_dir=battles_dir,
            plans_dir=plans_dir,
            docs_dir=eff_docs_dir,
            heads_dir=heads_dir,
            equips_dir=equips_dir,
            dashboard_data_dir=dashboard_data_dir,
            logs_dir=eff_logs_dir,
            hud_cfg_path=os.path.join(cfg_dir, "hud_config.json"),
            note_ov_path=os.path.join(cfg_dir, "note_overrides.json"),
            note_pool_path=os.path.join(data_dir, "note_pool.json"),
            note_cache_path=os.path.join(data_dir, "note_visual_cache.json"),
            equip_pool_path=os.path.join(data_dir, "equip_pool.json"),
            equip_ov_path=os.path.join(cfg_dir, "equip_overrides.json"),
            roster_pool_path=os.path.join(data_dir, "roster_pool.json"),
            daily_queue_file=os.path.join(data_dir, "daily_queue.json"),
            daily_status_file=os.path.join(data_dir, "daily_status.json"),
            account_snapshot_file=os.path.join(data_dir, "account_snapshot.json"),
            account_state_md=os.path.join(base_dir, "account_state.md"),
            detailed_runs_path=os.path.join(runs_dir, "detailed_runs.json"),
            manifest_path=os.path.join(runs_dir, "archive_manifest.json"),
            hud_scan_state_path=os.path.join(data_dir, "live_scan_hud_state.json"),
            cloud_sync_cfg_path=os.path.join(cfg_dir, "cloud_sync.json"),
        )

        if create_dirs:
            for d in (
                cfg_dir,
                runs_dir,
                archive_dir,
                battles_dir,
                plans_dir,
                eff_docs_dir,
                heads_dir,
                equips_dir,
                dashboard_data_dir,
                eff_logs_dir,
            ):
                os.makedirs(d, exist_ok=True)

        stack = contextlib.ExitStack()
        with stack:
            # 0. 隔离宿主环境变量中的 LQSN_PROFILE，避免外部多账号设置污染隔离测试
            if "LQSN_PROFILE" in os.environ:
                stack.enter_context(mock.patch.dict(os.environ, {}, clear=False))
                os.environ.pop("LQSN_PROFILE", None)
            # 1. dashboard_server 全部可写/隔离路径常量
            for attr, value in (
                ("DATA_DIR", env.data_dir),
                ("RUNS_DIR", env.runs_dir),
                ("ARCHIVE_DIR", env.archive_dir),
                ("BATTLES_DIR", env.battles_dir),
                ("HEADS_DIR", env.heads_dir),
                ("EQUIP_ICONS_DIR", env.equips_dir),
                ("DASHBOARD_DATA_DIR", env.dashboard_data_dir),
                ("PLANS_DIR", env.plans_dir),
                ("DOCS_DIR", env.docs_dir),
                ("DETAILED_RUNS_FILE", env.detailed_runs_path),
                ("NOTE_POOL_FILE", env.note_pool_path),
                ("EQUIP_POOL_FILE", env.equip_pool_path),
                ("DAILY_QUEUE_FILE", env.daily_queue_file),
                ("DAILY_STATUS_FILE", env.daily_status_file),
                ("ACCOUNT_SNAPSHOT_FILE", env.account_snapshot_file),
                ("ACCOUNT_STATE_MD", env.account_state_md),
                ("HUD_CONFIG_FILE", env.hud_cfg_path),
            ):
                if hasattr(ds, attr):
                    stack.enter_context(mock.patch.object(ds, attr, value))

            if mock_snapshot:
                stack.enter_context(mock.patch.object(ds, "export_static_snapshot", return_value=None))
            if mock_cloud_push and hasattr(ds.DashboardEngine, "_trigger_cloud_push_background"):
                stack.enter_context(
                    mock.patch.object(ds.DashboardEngine, "_trigger_cloud_push_background", return_value=None)
                )

            if mock_game_dirs:
                try:
                    import platform_compat as pc
                except ImportError:
                    pc = None
                if pc is not None and hasattr(pc, "resolve_game_dirs"):
                    resolve_docs = docs_dir if docs_dir is not None else env.base_dir
                    stack.enter_context(
                        mock.patch.object(pc, "resolve_game_dirs", return_value=(resolve_docs, env.logs_dir))
                    )

            # 2. live_coach / storage_io / hud_badges / cloud_sync
            if hasattr(lc, "CONFIG_DIR"):
                stack.enter_context(mock.patch.object(lc, "CONFIG_DIR", env.cfg_dir))
            if hasattr(lc, "HUD_CONFIG_FILE"):
                stack.enter_context(mock.patch.object(lc, "HUD_CONFIG_FILE", env.hud_cfg_path))
            if hasattr(storage_io, "get_base_dir"):
                stack.enter_context(mock.patch.object(storage_io, "get_base_dir", return_value=env.base_dir))

            try:
                import hud_badges
            except ImportError:
                hud_badges = None
            if hud_badges is not None and hasattr(hud_badges, "get_live_scan_hud_state_path"):
                stack.enter_context(
                    mock.patch.object(
                        hud_badges,
                        "get_live_scan_hud_state_path",
                        return_value=env.hud_scan_state_path,
                    )
                )

            try:
                import cloud_sync
            except ImportError:
                cloud_sync = None
            if cloud_sync is not None:
                if hasattr(cloud_sync, "BASE_DIR"):
                    stack.enter_context(mock.patch.object(cloud_sync, "BASE_DIR", env.base_dir))
                if hasattr(cloud_sync, "CLOUD_SYNC_CONFIG_FILE"):
                    stack.enter_context(
                        mock.patch.object(cloud_sync, "CLOUD_SYNC_CONFIG_FILE", env.cloud_sync_cfg_path)
                    )
                if cloud_sync_iterations is not None and hasattr(cloud_sync, "PBKDF2_ITERATIONS"):
                    stack.enter_context(
                        mock.patch.object(cloud_sync, "PBKDF2_ITERATIONS", cloud_sync_iterations)
                    )

            # 3. advisor / roster_pool / analyzer 可写路径隔离
            ea = None
            if isolate_advisors:
                try:
                    import note_advisor as na
                except ImportError:
                    na = None
                if na is not None:
                    for attr, value in (
                        ("BASE_DIR", env.base_dir),
                        ("NOTE_POOL_CACHE_FILE", env.note_pool_path),
                        ("NOTE_VISUAL_CACHE_FILE", env.note_cache_path),
                        ("NOTE_OVERRIDES_FILE", env.note_ov_path),
                    ):
                        if hasattr(na, attr):
                            stack.enter_context(mock.patch.object(na, attr, value))

                try:
                    import equipment_advisor as ea
                except ImportError:
                    ea = None
                if ea is not None:
                    for attr, value in (
                        ("BASE_DIR", env.base_dir),
                        ("EQUIP_POOL_FILE", env.equip_pool_path),
                        ("EQUIP_OVERRIDES_FILE", env.equip_ov_path),
                        ("HUD_CONFIG_FILE", env.hud_cfg_path),
                    ):
                        if hasattr(ea, attr):
                            stack.enter_context(mock.patch.object(ea, attr, value))
                    ea._CACHED_DATA = None
                    ea._CACHED_MTIMES = None
                    if hasattr(ea, "_CACHED_PATHS"):
                        ea._CACHED_PATHS = None

                try:
                    import roster_pool as rp
                except ImportError:
                    rp = None
                if rp is not None:
                    for attr, value in (
                        ("DATA_DIR", env.data_dir),
                        ("ROSTER_POOL_PATH", env.roster_pool_path),
                        ("DETAILED_RUNS_PATH", env.detailed_runs_path),
                        ("HEADS_DIR", env.heads_dir),
                    ):
                        if hasattr(rp, attr):
                            stack.enter_context(mock.patch.object(rp, attr, value))

                try:
                    import analyzer as az
                except ImportError:
                    az = None
                if az is not None:
                    for attr, value in (
                        ("LOG_DIR", env.logs_dir),
                        ("RUNS_DIR", env.runs_dir),
                        ("ARCHIVE_DIR", env.archive_dir),
                        ("MANIFEST_PATH", env.manifest_path),
                        ("OUT_PATH", env.detailed_runs_path),
                    ):
                        if hasattr(az, attr):
                            stack.enter_context(mock.patch.object(az, attr, value))

            if reset_scan_coordinator and hasattr(storage_io, "LIVE_SCAN_COORDINATOR"):
                storage_io.LIVE_SCAN_COORDINATOR.reset()

            try:
                yield env
            finally:
                if reset_scan_coordinator and hasattr(storage_io, "LIVE_SCAN_COORDINATOR"):
                    storage_io.LIVE_SCAN_COORDINATOR.reset()
                if ea is not None:
                    ea._CACHED_DATA = None
                    ea._CACHED_MTIMES = None
                    if hasattr(ea, "_CACHED_PATHS"):
                        ea._CACHED_PATHS = None


@contextlib.contextmanager
def isolated_dashboard_server(
    *,
    monitor: Any = None,
    monitor_factory: Any = None,
    auto_sync_enabled: bool = False,
    docs_dir: str | None = None,
    log_dir: str | None = None,
    server_class: Any = None,
    **env_kwargs: Any,
) -> Iterator[DashboardTestServer]:
    """在完全隔离的临时环境中启动本地随机端口 Dashboard HTTP 服务并负责安全停服。"""
    import dashboard_server as ds

    with isolated_dashboard_env(docs_dir=docs_dir, logs_dir=log_dir, **env_kwargs) as env:
        eff_docs = docs_dir if docs_dir is not None else env.base_dir
        eff_logs = log_dir if log_dir is not None else env.logs_dir
        engine = ds.DashboardEngine()
        engine.set_game_dirs(docs_dir=eff_docs, log_dir=eff_logs)
        owns_monitor = monitor is None and monitor_factory is None
        if monitor_factory is not None:
            eff_monitor = monitor_factory(engine, env)
        elif monitor is not None:
            eff_monitor = monitor
        else:
            eff_monitor = ds.LiveMonitor(engine, auto_sync_enabled=auto_sync_enabled)
            eff_monitor.log_dir = eff_logs
        handler = ds.make_handler(engine, eff_monitor)
        srv_cls = server_class if server_class is not None else ds.DashboardHTTPServer
        srv = srv_cls(("127.0.0.1", 0), handler)
        port = int(srv.server_address[1])
        thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        thread.start()
        try:
            yield DashboardTestServer(
                env=env,
                engine=engine,
                monitor=eff_monitor,
                server=srv,
                port=port,
                url=f"http://127.0.0.1:{port}",
                thread=thread,
            )
        finally:
            try:
                engine.close_live_scans(commit=False)
            except Exception:
                pass
            if owns_monitor and hasattr(eff_monitor, "close"):
                try:
                    eff_monitor.close()
                except Exception:
                    pass
            srv.shutdown()
            srv.server_close()
            thread.join(timeout=3.0)


_NODE_BATCH_SYNTAX_SCRIPT = r"""
import fs from "node:fs";
import vm from "node:vm";

const payload = JSON.parse(fs.readFileSync(0, "utf8"));
const files = Array.isArray(payload.files) ? payload.files : [];
const moduleOnly = Boolean(payload.moduleOnly);
if (typeof vm.SourceTextModule !== "function") {
  process.exit(2);
}
const errors = [];
for (const fp of files) {
  let src = "";
  try {
    src = fs.readFileSync(fp, "utf8");
  } catch (err) {
    errors.push(`${fp}: ${err && err.message ? err.message : String(err)}`);
    continue;
  }
  try {
    new vm.SourceTextModule(src, { identifier: fp });
  } catch (esmErr) {
    if (!moduleOnly) {
      try {
        new vm.Script(src, { filename: fp });
        continue;
      } catch (_scriptErr) {
        // 两者均失败时保留主语法报错
      }
    }
    errors.push(`${fp}: ${esmErr && esmErr.stack ? esmErr.stack : String(esmErr)}`);
  }
}
if (errors.length > 0) {
  process.stderr.write(errors.join("\n\n") + "\n");
  process.exit(1);
}
"""

_ESM_HINT_RE = re.compile(r"(?:^|\n)\s*(?:import|export)\b")


def check_js_files_syntax_with_node(
    file_paths: Sequence[str],
    *,
    node_bin: str | None = None,
    cwd: str | None = None,
    timeout: float = 45.0,
    module_only: bool = False,
) -> tuple[bool, str]:
    """用单次 Node.js 进程批量校验多份 JS 文件语法，避免 Windows CI 连续冷启 node.exe 触发超时。

    优先使用 `vm.SourceTextModule`（+ 非 moduleOnly 时的 `vm.Script` 兜底）在单个进程内完成解析；
    若当前 Node 版本不支持 `vm.SourceTextModule`（退出码 2），安全降级为逐文件 `node --check`。
    """
    paths = [str(p) for p in file_paths]
    if not paths:
        return True, ""
    exe = node_bin or shutil.which("node")
    if not exe:
        return False, "node 可执行文件不存在"

    payload = json.dumps({"files": paths, "moduleOnly": bool(module_only)}, ensure_ascii=False)
    try:
        proc = subprocess.run(
            [exe, "--no-warnings", "--experimental-vm-modules", "--input-type=module", "-e", _NODE_BATCH_SYNTAX_SCRIPT],
            input=payload,
            cwd=cwd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return False, f"单进程批量 JS 语法校验超时（>{timeout:g}s，文件数={len(paths)}）"

    if proc.returncode == 0:
        return True, ""
    if proc.returncode != 2:
        detail = ((proc.stderr or "") + "\n" + (proc.stdout or "")).strip()
        return False, detail or f"node 退出码异常: {proc.returncode}"

    # 极旧/精简 Node 不支持 SourceTextModule 时降级逐文件校验（先判 ESM，避免失败后再冷启第二次）
    per_timeout = max(float(timeout), 30.0)
    for fp in paths:
        with open(fp, "r", encoding="utf-8") as f:
            src = f.read()
        use_esm = bool(module_only or _ESM_HINT_RE.search(src))
        try:
            if use_esm:
                chk = subprocess.run(
                    [exe, "--input-type=module", "--check"],
                    input=src,
                    cwd=cwd,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    timeout=per_timeout,
                    check=False,
                )
            else:
                chk = subprocess.run(
                    [exe, "--check", fp],
                    cwd=cwd,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    timeout=per_timeout,
                    check=False,
                )
        except subprocess.TimeoutExpired:
            return False, f"JS 语法校验超时 ({fp}, >{per_timeout:g}s)"
        if chk.returncode != 0:
            detail = ((chk.stderr or "") + "\n" + (chk.stdout or "")).strip()
            return False, f"{fp}:\n{detail}"
    return True, ""
