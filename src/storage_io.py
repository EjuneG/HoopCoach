#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
storage_io.py — 跨模块底层路径与原子 I/O 公共基建（零业务依赖 · 100% 兼容 rt1 冻结壳）

核心职责：
1. `get_base_dir()`：统一解析项目根目录（PyInstaller 冻结态返回可执行文件所在目录，源码态返回仓库根目录）；
2. `path_lock(path)` / `multi_path_lock(paths)`：按规范化绝对路径分桶的进程内跨模块 `RLock` 池，
   多路径统一按字典序加锁，消除 `cloud_sync` / `note_advisor` / `equipment_advisor` / `live_coach`
   并发读写同一 JSON 文件时的 Lost Update 与死锁风险；
3. `atomic_write_bytes` / `atomic_write_text` / `atomic_write_json`：在锁内同目录创建唯一临时文件
   (`.{name}.{pid}.{tid}.{rand8}.tmp`)，`flush()` + 可选 `fsync` + `os.replace()` + `try/finally` 异常清理，
   并支持 POSIX 可选文件权限 `mode`（如 `0o600`，Windows 下安全忽略）；
4. `load_hud_config_safe` / `save_hud_config_atomic`：带 `(st_mtime_ns, st_size)` + 进程内版本号校验与路径锁，
   读到损坏/半截 JSON 时绝不静默覆写磁盘文件，并消除 `_ACTIVE_FOCUS_CFG` 等跨模块陈旧缓存。

注意：为严守 `rt1` 壳兼容红线，本模块仅导入 `rt1` 稳定外壳确定预装的极简标准库
（`json` / `os` / `sys` / `threading` / `typing`），不引入 `uuid` 或任何第三方依赖。
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from typing import Any, Callable, Iterable, Optional


def get_base_dir() -> str:
    """统一返回项目根目录（冻结态为 exe 同级目录，源码态为 src/ 的父目录）。"""
    if bool(getattr(sys, "frozen", False)):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


BASE_DIR = get_base_dir()

_LOCK_POOL_GUARD = threading.Lock()
_PATH_LOCKS: dict[str, threading.RLock] = {}

_HUD_CACHE_GUARD = threading.Lock()
# key -> (stat_sig: tuple[int, int] | None, version: int, raw_dict: dict)
_HUD_CONFIG_CACHE: dict[str, tuple[Optional[tuple[int, int]], int, dict]] = {}
_HUD_CONFIG_VERSIONS: dict[str, int] = {}

_WIN_LOCK_RETRY_ATTEMPTS = 25
_WIN_LOCK_RETRY_BASE_DELAY = 0.003
_WIN_LOCK_RETRY_MAX_DELAY = 0.05
_WIN_TRANSIENT_WINERRORS = (5, 32, 33)


def _is_transient_lock_error(exc: BaseException) -> bool:
    """识别 Windows 并发读写/替换瞬态锁冲突（PermissionError 或 WinError 5/32/33）。"""
    if isinstance(exc, PermissionError):
        return True
    if isinstance(exc, OSError):
        if getattr(exc, "winerror", None) in _WIN_TRANSIENT_WINERRORS:
            return True
    return False


def _replace_with_retry(
    src: str,
    dst: str,
    *,
    max_attempts: int = _WIN_LOCK_RETRY_ATTEMPTS,
    base_delay: float = _WIN_LOCK_RETRY_BASE_DELAY,
    max_delay: float = _WIN_LOCK_RETRY_MAX_DELAY,
) -> None:
    """跨平台安全 `os.replace`：遇 Windows 瞬态 PermissionError/共享锁冲突时短退避重试。"""
    attempts = max(1, int(max_attempts))
    for attempt in range(attempts):
        try:
            os.replace(src, dst)
            return
        except OSError as exc:
            if attempt + 1 >= attempts or not _is_transient_lock_error(exc):
                raise
            delay = min(max_delay, base_delay * (attempt + 1))
            if delay > 0:
                time.sleep(delay)


def _read_text_with_retry(
    path: str,
    *,
    encoding: str = "utf-8",
    max_attempts: int = _WIN_LOCK_RETRY_ATTEMPTS,
    base_delay: float = _WIN_LOCK_RETRY_BASE_DELAY,
    max_delay: float = _WIN_LOCK_RETRY_MAX_DELAY,
) -> str:
    """读取文本并在遇 Windows 瞬态 PermissionError/共享锁冲突时短退避重试（绝不掩盖损坏内容）。"""
    attempts = max(1, int(max_attempts))
    for attempt in range(attempts):
        try:
            with open(path, "r", encoding=encoding) as f:
                return f.read()
        except OSError as exc:
            if attempt + 1 >= attempts or not _is_transient_lock_error(exc):
                raise
            delay = min(max_delay, base_delay * (attempt + 1))
            if delay > 0:
                time.sleep(delay)
    raise PermissionError(f"Failed to read {path} after {attempts} attempts")


def normalize_lock_path(path: str | os.PathLike[str]) -> str:
    """将任意路径规范化为跨模块一致的锁分桶键。"""
    return os.path.normcase(os.path.abspath(os.fspath(path)))


def get_path_lock(path: str | os.PathLike[str]) -> threading.RLock:
    """获取指定路径对应的进程内跨模块可重入锁 (`threading.RLock`)。"""
    key = normalize_lock_path(path)
    with _LOCK_POOL_GUARD:
        lock = _PATH_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _PATH_LOCKS[key] = lock
        return lock


def path_lock(path: str | os.PathLike[str]) -> threading.RLock:
    """返回可直接用于 `with path_lock(path):` 的路径级 `RLock` 上下文管理器。"""
    return get_path_lock(path)


class _MultiPathLock:
    """按规范化路径字典序依次加锁、逆序释放的上下文管理器，防止多文件并发死锁。"""

    def __init__(self, paths: Iterable[str | os.PathLike[str]]):
        keys = sorted({normalize_lock_path(p) for p in paths if p})
        self._keys = keys
        self._locks = [get_path_lock(k) for k in keys]

    def __enter__(self) -> "_MultiPathLock":
        acquired: list[threading.RLock] = []
        try:
            for lock in self._locks:
                lock.acquire()
                acquired.append(lock)
        except Exception:
            for lock in reversed(acquired):
                try:
                    lock.release()
                except RuntimeError:
                    pass
            raise
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        for lock in reversed(self._locks):
            lock.release()


def multi_path_lock(paths: Iterable[str | os.PathLike[str]]) -> _MultiPathLock:
    """同时锁定多个文件路径（内部自动去重并按固定字典序加锁，避免 AB-BA 死锁）。"""
    return _MultiPathLock(paths)


def _clone_json_obj(obj: Any) -> Any:
    """轻量深拷贝纯 JSON 数据结构（dict/list/基础类型）。"""
    if isinstance(obj, dict):
        return {k: _clone_json_obj(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_clone_json_obj(v) for v in obj]
    return obj


def _stat_sig(path: str) -> Optional[tuple[int, int]]:
    try:
        st = os.stat(path)
        return (int(st.st_mtime_ns), int(st.st_size))
    except OSError:
        return None


def _bump_path_version_on_write(norm_key: str) -> int:
    """写入完成后推进对应路径的进程内版本号并使旧缓存失效（防止同毫秒等长写漏失效）。"""
    with _HUD_CACHE_GUARD:
        ver = _HUD_CONFIG_VERSIONS.get(norm_key, 0) + 1
        _HUD_CONFIG_VERSIONS[norm_key] = ver
        _HUD_CONFIG_CACHE.pop(norm_key, None)
        return ver


def atomic_write_bytes(
    path: str | os.PathLike[str],
    data: bytes,
    *,
    mode: Optional[int] = None,
    fsync: bool = False,
) -> None:
    """
    在路径级 `RLock` 内以同目录唯一临时文件 + `os.replace()` 原子写入字节流。
    - 临时文件命名：`f".{name}.{pid}.{tid}.{os.urandom(4).hex()}.tmp"`
    - 任何异常均在 `finally` 中尽力清理残留 `.tmp` 文件；
    - `mode` 仅在 POSIX 平台生效（如 `0o600`），Windows 下安全忽略。
    """
    target = os.fspath(path)
    abs_target = os.path.abspath(target)
    norm_key = os.path.normcase(abs_target)
    parent = os.path.dirname(abs_target)
    base_name = os.path.basename(abs_target) or "file"
    raw_bytes = bytes(data)

    with path_lock(abs_target):
        if parent:
            os.makedirs(parent, exist_ok=True)
        tmp_name = f".{base_name}.{os.getpid()}.{threading.get_ident()}.{os.urandom(4).hex()}.tmp"
        tmp_path = os.path.join(parent, tmp_name) if parent else tmp_name
        try:
            if mode is not None and os.name == "posix":
                fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, int(mode))
                with os.fdopen(fd, "wb") as f:
                    f.write(raw_bytes)
                    f.flush()
                    if fsync:
                        try:
                            os.fsync(f.fileno())
                        except OSError:
                            pass
                try:
                    os.chmod(tmp_path, int(mode))
                except OSError:
                    pass
            else:
                with open(tmp_path, "wb") as f:
                    f.write(raw_bytes)
                    f.flush()
                    if fsync:
                        try:
                            os.fsync(f.fileno())
                        except OSError:
                            pass
            _replace_with_retry(tmp_path, abs_target)
            _bump_path_version_on_write(norm_key)
        finally:
            if os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass


def atomic_write_text(
    path: str | os.PathLike[str],
    text: str,
    *,
    encoding: str = "utf-8",
    mode: Optional[int] = None,
    fsync: bool = False,
) -> None:
    """原子写入文本文件。"""
    atomic_write_bytes(path, str(text).encode(encoding), mode=mode, fsync=fsync)


def atomic_write_json(
    path: str | os.PathLike[str],
    data: Any,
    *,
    indent: Optional[int] = 2,
    ensure_ascii: bool = False,
    trailing_newline: bool = False,
    mode: Optional[int] = None,
    fsync: bool = False,
    sort_keys: bool = False,
) -> None:
    """先在内存中完成 JSON 序列化，再通过同目录唯一临时文件原子落盘。"""
    rendered = json.dumps(
        data,
        ensure_ascii=ensure_ascii,
        indent=indent,
        sort_keys=sort_keys,
    )
    if trailing_newline:
        rendered += "\n"
    atomic_write_text(path, rendered, encoding="utf-8", mode=mode, fsync=fsync)


def read_json_safe(
    path: str | os.PathLike[str],
    *,
    default: Any = None,
    locked: bool = True,
) -> tuple[Any, str]:
    """
    安全读取 JSON 文件，返回 `(data, status)`：
    - `"ok"`：文件存在且成功解析；
    - `"missing"`：文件不存在；
    - `"corrupt"`：文件存在但无法读取或 JSON 解析失败（绝不修改磁盘文件）。
    """
    target = os.fspath(path)

    def _do_read() -> tuple[Any, str]:
        if not target or not os.path.exists(target):
            return (_clone_json_obj(default), "missing")
        try:
            raw = _read_text_with_retry(target, encoding="utf-8")
            return (json.loads(raw), "ok")
        except FileNotFoundError:
            return (_clone_json_obj(default), "missing")
        except Exception:
            return (_clone_json_obj(default), "corrupt")

    if locked and target:
        with path_lock(target):
            return _do_read()
    return _do_read()


def get_hud_config_path(base_dir: Optional[str] = None) -> str:
    """返回 `config/hud_config.json` 绝对路径。"""
    root = base_dir or get_base_dir()
    return os.path.join(root, "config", "hud_config.json")


def get_hud_config_stat_sig(
    path: Optional[str | os.PathLike[str]] = None,
) -> tuple[str, Optional[tuple[int, int]], int]:
    """
    返回 `(norm_key, (st_mtime_ns, st_size) | None, inproc_version)` 轻量签名，
    供 `live_coach._ACTIVE_FOCUS_CFG` 等跨模块缓存快速判断磁盘配置是否已变化。
    """
    target = os.fspath(path) if path else get_hud_config_path()
    norm_key = normalize_lock_path(target)
    sig = _stat_sig(target)
    with _HUD_CACHE_GUARD:
        ver = _HUD_CONFIG_VERSIONS.get(norm_key, 0)
    return (norm_key, sig, ver)


def invalidate_hud_config_cache(path: Optional[str | os.PathLike[str]] = None) -> None:
    """显式清空指定路径（或全部路径）的 HUD 配置缓存。"""
    with _HUD_CACHE_GUARD:
        if path is None:
            _HUD_CONFIG_CACHE.clear()
        else:
            _HUD_CONFIG_CACHE.pop(normalize_lock_path(path), None)


def load_hud_config_safe(
    path: Optional[str | os.PathLike[str]] = None,
    *,
    default_factory: Optional[Callable[[], dict]] = None,
    normalizer: Optional[Callable[[dict], dict]] = None,
    auto_migrate: bool = False,
    create_if_missing: bool = False,
) -> dict:
    """
    带路径锁与 `(st_mtime_ns, st_size)` 校验的安全 HUD 配置读取器：
    - 磁盘文件未变化时直接命中进程内缓存，避免重复读盘；
    - 磁盘文件被外部进程/线程修改时自动按 `mtime/size` 失效并重读；
    - `auto_migrate=True` 时，若已存在的合法 JSON 与 `normalizer` 规范化/迁移结果存在结构差异
      （新增字段、版本号升级、废弃键清理等），在路径锁内自动原子写回磁盘，保留用户已有设置；
    - `create_if_missing=True` 时，若磁盘文件尚不存在，按默认结构自动原子创建初始配置；
    - 读到损坏/半截 JSON 或非字典时**绝不静默覆写磁盘损坏文件**，
      优先回退到该路径最近一次有效缓存，若无历史缓存则回退默认值。
    """
    target = os.fspath(path) if path else get_hud_config_path()
    norm_key = normalize_lock_path(target)

    def _build_default() -> dict:
        base = default_factory() if callable(default_factory) else {}
        if not isinstance(base, dict):
            base = {}
        return normalizer(base) if callable(normalizer) else _clone_json_obj(base)

    def _persist_migrated(payload: dict, fallback_raw: Optional[dict], base_ver: int) -> None:
        try:
            atomic_write_json(
                target,
                payload,
                indent=2,
                ensure_ascii=False,
                trailing_newline=True,
                fsync=False,
            )
            new_sig = _stat_sig(target)
            with _HUD_CACHE_GUARD:
                latest_ver = _HUD_CONFIG_VERSIONS.get(norm_key, base_ver)
                _HUD_CONFIG_CACHE[norm_key] = (new_sig, latest_ver, _clone_json_obj(payload))
        except Exception:
            if fallback_raw is not None:
                cur_sig = _stat_sig(target)
                with _HUD_CACHE_GUARD:
                    latest_ver = _HUD_CONFIG_VERSIONS.get(norm_key, base_ver)
                    _HUD_CONFIG_CACHE[norm_key] = (cur_sig, latest_ver, _clone_json_obj(fallback_raw))

    with path_lock(target):
        sig = _stat_sig(target)
        with _HUD_CACHE_GUARD:
            cur_ver = _HUD_CONFIG_VERSIONS.get(norm_key, 0)
            cached = _HUD_CONFIG_CACHE.get(norm_key)

        if sig is None:
            with _HUD_CACHE_GUARD:
                _HUD_CONFIG_CACHE.pop(norm_key, None)
            default_cfg = _build_default()
            if create_if_missing:
                _persist_migrated(default_cfg, None, cur_ver)
            return default_cfg

        if cached is not None and cached[0] == sig and cached[1] == cur_ver:
            raw_copy = _clone_json_obj(cached[2])
            out = normalizer(raw_copy) if callable(normalizer) else raw_copy
            if auto_migrate and callable(normalizer) and out != cached[2]:
                _persist_migrated(out, cached[2], cur_ver)
            return out

        try:
            raw = _read_text_with_retry(target, encoding="utf-8")
            loaded = json.loads(raw)
            if not isinstance(loaded, dict):
                raise ValueError("hud_config root must be a JSON object")
            fresh_raw = _clone_json_obj(loaded)
            out_raw = _clone_json_obj(fresh_raw)
            normalized = normalizer(out_raw) if callable(normalizer) else out_raw
            if auto_migrate and callable(normalizer) and normalized != fresh_raw:
                _persist_migrated(normalized, fresh_raw, cur_ver)
                return _clone_json_obj(normalized)
            with _HUD_CACHE_GUARD:
                latest_ver = _HUD_CONFIG_VERSIONS.get(norm_key, cur_ver)
                _HUD_CONFIG_CACHE[norm_key] = (sig, latest_ver, fresh_raw)
            return normalized
        except Exception:
            # 损坏/半截 JSON：绝不覆写磁盘原文件；若存在最近一次有效缓存则沿用，否则返回默认值
            if cached is not None:
                fallback = _clone_json_obj(cached[2])
                return normalizer(fallback) if callable(normalizer) else fallback
            return _build_default()


def save_hud_config_atomic(
    cfg: dict,
    path: Optional[str | os.PathLike[str]] = None,
    *,
    normalizer: Optional[Callable[[dict], dict]] = None,
    trailing_newline: bool = True,
    fsync: bool = False,
    refuse_overwrite_corrupt: bool = False,
) -> dict:
    """
    在路径锁内规范化并原子持久化 HUD 配置，同时刷新进程内缓存与版本号。
    - `refuse_overwrite_corrupt=True` 时，若磁盘现有文件已损坏（无法解析为 JSON dict），
      拒绝静默覆盖并抛出 `ValueError`，保护现场文件不被默认配置冲掉。
    """
    target = os.fspath(path) if path else get_hud_config_path()
    norm_key = normalize_lock_path(target)
    src = cfg if isinstance(cfg, dict) else {}
    payload = normalizer(src) if callable(normalizer) else _clone_json_obj(src)
    if not isinstance(payload, dict):
        raise TypeError("HUD config payload must be a dict")

    with path_lock(target):
        if refuse_overwrite_corrupt and os.path.exists(target):
            existing, status = read_json_safe(target, default=None, locked=False)
            if status == "corrupt" or (status == "ok" and not isinstance(existing, dict)):
                raise ValueError(f"Refusing to overwrite corrupt HUD config: {target}")
        atomic_write_json(
            target,
            payload,
            indent=2,
            ensure_ascii=False,
            trailing_newline=trailing_newline,
            fsync=fsync,
        )
        sig = _stat_sig(target)
        with _HUD_CACHE_GUARD:
            ver = _HUD_CONFIG_VERSIONS.get(norm_key, 0)
            _HUD_CONFIG_CACHE[norm_key] = (sig, ver, _clone_json_obj(payload))
    return _clone_json_obj(payload)


class LiveScanCoordinator:
    """
    跨模块视觉跟拍互斥协调器（供桌面端 `win_launcher` 与本地作战室 `dashboard_server` 共用）：
    - 进程内任意时刻仅允许一个跟拍会话（器材库 / 笔记 / 借卡顺路）持有抓屏与写池权；
    - 通过唯一 `token` 校验释放，杜绝旧线程收尾误释放新会话租约。
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._active: Optional[dict[str, Any]] = None
        self._seq: int = 0

    def acquire(
        self,
        owner: str,
        kind: str,
        *,
        label: str = "",
    ) -> tuple[bool, Optional[str], Optional[dict[str, Any]]]:
        """尝试申请全局跟拍槽位；成功返回 `(True, token, None)`，冲突返回 `(False, None, holder_info)`。"""
        owner_s = str(owner or "").strip() or "unknown"
        kind_s = str(kind or "").strip() or "scan"
        label_s = str(label or "").strip() or f"{owner_s}/{kind_s}"
        with self._lock:
            if self._active is not None:
                return False, None, dict(self._active)
            self._seq += 1
            token = f"{owner_s}:{kind_s}:{self._seq}:{os.urandom(4).hex()}"
            self._active = {
                "owner": owner_s,
                "kind": kind_s,
                "label": label_s,
                "token": token,
                "seq": self._seq,
            }
            return True, token, None

    def release(self, token: Optional[str]) -> bool:
        """仅当当前持有者与 `token` 匹配时释放槽位，防止旧会话误释放新租约。"""
        if not token:
            return False
        with self._lock:
            if self._active is not None and self._active.get("token") == token:
                self._active = None
                return True
            return False

    def get_active(self) -> Optional[dict[str, Any]]:
        """返回当前活跃跟拍持有者快照（无活跃会话时返回 None）。"""
        with self._lock:
            return dict(self._active) if self._active is not None else None

    def is_held(self, *, owner: Optional[str] = None, kind: Optional[str] = None) -> bool:
        with self._lock:
            if self._active is None:
                return False
            if owner is not None and self._active.get("owner") != owner:
                return False
            if kind is not None and self._active.get("kind") != kind:
                return False
            return True

    def reset(self) -> None:
        """强制清空状态（仅用于测试清理或进程收尾兜底）。"""
        with self._lock:
            self._active = None


LIVE_SCAN_COORDINATOR = LiveScanCoordinator()


def acquire_live_scan_slot(
    owner: str,
    kind: str,
    *,
    label: str = "",
) -> tuple[bool, Optional[str], Optional[dict[str, Any]]]:
    """申请进程内全局视觉跟拍互斥槽位。"""
    return LIVE_SCAN_COORDINATOR.acquire(owner, kind, label=label)


def release_live_scan_slot(token: Optional[str]) -> bool:
    """释放进程内全局视觉跟拍互斥槽位。"""
    return LIVE_SCAN_COORDINATOR.release(token)


def get_active_live_scan_slot() -> Optional[dict[str, Any]]:
    """查询当前持有全局跟拍槽位的会话信息。"""
    return LIVE_SCAN_COORDINATOR.get_active()


_ERROR_LOG_LOCK = threading.Lock()
_ERROR_LOG_THROTTLE: dict[tuple[str, str, str], float] = {}
_ERROR_LOG_MAX_KEYS = 256


def reset_error_log_throttle() -> None:
    """重置节流错误日志冷却表（主要用于单元测试隔离）。"""
    with _ERROR_LOG_LOCK:
        _ERROR_LOG_THROTTLE.clear()


def log_throttled_error(
    scope: str,
    exc: BaseException | str,
    *,
    cooldown_sec: float = 60.0,
    context: str = "",
    log_path: Optional[str | os.PathLike[str]] = None,
    max_bytes: int = 256 * 1024,
) -> bool:
    """
    统一节流错误日志记录器（写入 `runtime_error.log`，出错可见且高频异常不刷屏）：
    - 相同 `(scope, exc_type, msg_head)` 在 `cooldown_sec` 窗口内仅落盘一次；
    - 写入自身异常严格吞掉，绝不二次抛错影响主流程；
    - 超过 `max_bytes` 时保留尾部最新一半，避免日志无限膨胀。
    返回 True 表示本次已写入日志，False 表示命中节流跳过或写入失败。
    """
    try:
        scope_s = str(scope or "runtime").strip()[:64] or "runtime"
        if isinstance(exc, BaseException):
            exc_type = type(exc).__name__
            exc_msg = str(exc).replace("\r", " ").replace("\n", " ").strip()
        else:
            exc_type = "Error"
            exc_msg = str(exc or "").replace("\r", " ").replace("\n", " ").strip()
        msg_head = exc_msg[:120]
        dedup_key = (scope_s, exc_type, msg_head)
        now_mono = time.monotonic()

        with _ERROR_LOG_LOCK:
            last_ts = _ERROR_LOG_THROTTLE.get(dedup_key)
            if cooldown_sec > 0 and last_ts is not None and (now_mono - last_ts) < float(cooldown_sec):
                return False
            if len(_ERROR_LOG_THROTTLE) >= _ERROR_LOG_MAX_KEYS:
                cutoff = now_mono - max(60.0, float(cooldown_sec or 0.0))
                stale = [k for k, ts in _ERROR_LOG_THROTTLE.items() if ts < cutoff]
                for k in stale:
                    _ERROR_LOG_THROTTLE.pop(k, None)
                if len(_ERROR_LOG_THROTTLE) >= _ERROR_LOG_MAX_KEYS:
                    _ERROR_LOG_THROTTLE.clear()
            _ERROR_LOG_THROTTLE[dedup_key] = now_mono

        target = (
            os.fspath(log_path)
            if log_path is not None
            else os.path.join(get_base_dir(), "runtime_error.log")
        )
        parent = os.path.dirname(os.path.abspath(target))
        ts_str = time.strftime("%Y-%m-%d %H:%M:%S")
        ctx_s = str(context or "").replace("\r", " ").replace("\n", " ").strip()[:160]
        ctx_part = f" | {ctx_s}" if ctx_s else ""
        line = f"[{ts_str}] [{scope_s}] {exc_type}: {exc_msg[:360]}{ctx_part}\n"

        with path_lock(target):
            if parent:
                os.makedirs(parent, exist_ok=True)
            if max_bytes > 0 and os.path.isfile(target):
                try:
                    if os.path.getsize(target) > max_bytes:
                        with open(target, "rb") as rf:
                            raw = rf.read()
                        keep = raw[-(max_bytes // 2):]
                        nl = keep.find(b"\n")
                        if nl != -1:
                            keep = keep[nl + 1:]
                        with open(target, "wb") as wf:
                            wf.write(keep)
                except OSError:
                    pass
            with open(target, "a", encoding="utf-8", errors="replace") as f:
                f.write(line)
                f.flush()
        return True
    except Exception:
        return False
