#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
linux_focus_tracker.py — Linux 游戏窗口前台焦点只读追踪器（纯标准库，零外部依赖）

设计原则：
1. 100% 外部只读，仅订阅桌面合成器（Wayland）或 X11 根窗口属性，绝不接触游戏进程内存或向游戏发送事件；
2. 严守 rt1 轻量热更壳 stdlib 白名单（仅使用 os/re/socket/subprocess/threading/time/typing，不引入 struct/select）；
3. COSMIC Wayland（Pop!_OS 24.04）下直接通过 Unix socket 订阅：
   - ext_workspace_manager_v1（工作区激活状态，解决 Super+1/2/3 切工作区 XWayland 焦点不刷新问题）
   - ext_foreign_toplevel_list_v1（所有顶层窗口的标题与 app_id）
   - zcosmic_toplevel_info_v1（窗口 ACTIVATED / MINIMIZED 状态与所在工作区）
   毫秒级事件推送，空闲时 0% CPU；
4. 非 COSMIC 的纯 X11 环境下自动降级为 X11 `_NET_ACTIVE_WINDOW` 只读比对；
   未知 Wayland 合成器下优雅降级为 `supported=False`（默认返回 True，绝不误藏 HUD）。
"""

from __future__ import annotations

import os
import re
import socket
import subprocess
import threading
import time
from typing import Callable, Optional

# zcosmic_toplevel_handle_v1_state enum values
_COSMIC_STATE_MAXIMIZED = 0
_COSMIC_STATE_MINIMIZED = 1
_COSMIC_STATE_ACTIVATED = 2
_COSMIC_STATE_FULLSCREEN = 3

# ext_workspace_handle_v1_state bitmask
_EXT_WS_STATE_ACTIVE = 1

_DEFAULT_GAME_TITLE = "篮球少女：飞跃巅峰"


def _u32(val: int) -> bytes:
    return int(val & 0xFFFFFFFF).to_bytes(4, "little")


def _read_u32(buf: bytes, off: int) -> int:
    return int.from_bytes(buf[off : off + 4], "little")


def _pack_wl_string(text: str) -> bytes:
    raw = text.encode("utf-8") + b"\x00"
    pad = (4 - (len(raw) % 4)) % 4
    return _u32(len(raw)) + raw + (b"\x00" * pad)


def _read_wl_string(buf: bytes, off: int) -> tuple[str, int]:
    if off + 4 > len(buf):
        return "", len(buf)
    slen = _read_u32(buf, off)
    off += 4
    if slen == 0 or off + slen > len(buf):
        return "", min(len(buf), off + ((slen + 3) & ~3))
    raw = buf[off : off + slen]
    if raw.endswith(b"\x00"):
        raw = raw[:-1]
    text = raw.decode("utf-8", errors="replace")
    off += (slen + 3) & ~3
    return text, off


def _title_matches(title: str, target_title: str) -> bool:
    t = (title or "").strip()
    want = (target_title or "").strip()
    if not t or not want:
        return False
    return (t == want) or (want in t)


class _CosmicWaylandStateMachine:
    """纯协议状态机（便于离线单测与 Wayland socket 线程共用）。"""

    def __init__(self, target_title: str = _DEFAULT_GAME_TITLE):
        self.target_title = target_title
        self._next_id = 2
        self.obj_types: dict[int, str] = {1: "wl_display"}
        self.globals_found: dict[str, tuple[int, int]] = {}
        self.reg_id: Optional[int] = None
        self.ws_mgr_id: Optional[int] = None
        self.ci_id: Optional[int] = None
        self.fl_id: Optional[int] = None

        self.workspaces: dict[int, dict] = {}
        self.f_toplevels: dict[int, dict] = {}
        self.c_to_f: dict[int, int] = {}

        self.supported: Optional[bool] = None
        self.ready: bool = False
        self._got_ws_done: bool = False
        self._got_tl_done: bool = False
        self._dirty_batch: bool = False

    def alloc_id(self) -> int:
        oid = self._next_id
        self._next_id += 1
        return oid

    @staticmethod
    def encode_msg(obj_id: int, opcode: int, payload: bytes = b"") -> bytes:
        size = 8 + len(payload)
        return _u32(obj_id) + _u32((size << 16) | (opcode & 0xFFFF)) + payload

    def build_init_messages(self) -> list[bytes]:
        self.reg_id = self.alloc_id()
        self.obj_types[self.reg_id] = "wl_registry"
        cb1 = self.alloc_id()
        self.obj_types[cb1] = "wl_callback_1"
        return [
            self.encode_msg(1, 1, _u32(self.reg_id)),  # wl_display.get_registry
            self.encode_msg(1, 0, _u32(cb1)),          # wl_display.sync
        ]

    def _bind_global(self, global_name: int, iface: str, version: int, obj_type: str) -> tuple[int, bytes]:
        oid = self.alloc_id()
        self.obj_types[oid] = obj_type
        payload = _u32(global_name) + _pack_wl_string(iface) + _u32(version) + _u32(oid)
        return oid, self.encode_msg(self.reg_id or 2, 0, payload)

    def handle_message(self, oid: int, op: int, payload: bytes) -> tuple[list[bytes], bool]:
        """处理单条 Wayland 事件，返回 (需回复的字节包列表, 是否命中批次提交点)。"""
        out: list[bytes] = []
        commit = False
        otype = self.obj_types.get(oid)

        if otype == "wl_display":
            if op == 1 and len(payload) >= 4:
                del_id = _read_u32(payload, 0)
                self.obj_types.pop(del_id, None)
            return out, False

        if otype == "wl_registry":
            if op == 0 and len(payload) >= 8:
                name = _read_u32(payload, 0)
                iface, off = _read_wl_string(payload, 4)
                if off + 4 <= len(payload):
                    ver = _read_u32(payload, off)
                    self.globals_found[iface] = (name, ver)
            return out, False

        if otype == "wl_callback_1" and op == 0:
            has_ci = "zcosmic_toplevel_info_v1" in self.globals_found and self.globals_found["zcosmic_toplevel_info_v1"][1] >= 2
            has_fl = "ext_foreign_toplevel_list_v1" in self.globals_found
            if not (has_ci and has_fl):
                self.supported = False
                self.ready = True
                return out, True

            self.supported = True
            if "ext_workspace_manager_v1" in self.globals_found:
                wn, _wv = self.globals_found["ext_workspace_manager_v1"]
                self.ws_mgr_id, msg = self._bind_global(wn, "ext_workspace_manager_v1", 1, "ext_workspace_manager_v1")
                out.append(msg)
            else:
                self._got_ws_done = True

            cb2 = self.alloc_id()
            self.obj_types[cb2] = "wl_callback_2"
            out.append(self.encode_msg(1, 0, _u32(cb2)))
            return out, False

        if otype == "wl_callback_2" and op == 0:
            cn, cv = self.globals_found["zcosmic_toplevel_info_v1"]
            self.ci_id, msg1 = self._bind_global(cn, "zcosmic_toplevel_info_v1", min(cv, 3), "zcosmic_toplevel_info_v1")
            out.append(msg1)
            fn, _fv = self.globals_found["ext_foreign_toplevel_list_v1"]
            self.fl_id, msg2 = self._bind_global(fn, "ext_foreign_toplevel_list_v1", 1, "ext_foreign_toplevel_list_v1")
            out.append(msg2)
            cb3 = self.alloc_id()
            self.obj_types[cb3] = "wl_callback_3"
            out.append(self.encode_msg(1, 0, _u32(cb3)))
            return out, False

        if otype == "wl_callback_3" and op == 0:
            # 此时首批 foreign toplevel 已发 get_cosmic_toplevel，再做一次同步确保拿到初始 state/workspace
            cb4 = self.alloc_id()
            self.obj_types[cb4] = "wl_callback_4"
            out.append(self.encode_msg(1, 0, _u32(cb4)))
            return out, False

        if otype == "wl_callback_4" and op == 0:
            self.ready = True
            return out, True

        if otype == "ext_workspace_manager_v1":
            if op == 0 and len(payload) >= 4:
                gid = _read_u32(payload, 0)
                self.obj_types[gid] = "ext_workspace_group_handle_v1"
            elif op == 1 and len(payload) >= 4:
                wid = _read_u32(payload, 0)
                self.obj_types[wid] = "ext_workspace_handle_v1"
                self.workspaces[wid] = {"name": "", "state": 0}
            elif op == 2:  # done
                self._got_ws_done = True
                commit = True
            return out, commit

        if otype == "ext_workspace_handle_v1":
            ws = self.workspaces.get(oid)
            if ws is not None:
                if op == 1:  # name
                    ws["name"], _ = _read_wl_string(payload, 0)
                elif op == 3 and len(payload) >= 4:  # state
                    ws["state"] = _read_u32(payload, 0)
                    self._dirty_batch = True
                elif op == 5:  # removed
                    self.workspaces.pop(oid, None)
                    for tl in self.f_toplevels.values():
                        tl["ws"].discard(oid)
                    out.append(self.encode_msg(oid, 0))  # ext_workspace_handle_v1.destroy
                    self.obj_types.pop(oid, None)
                    commit = True
            return out, commit

        if otype == "ext_foreign_toplevel_list_v1":
            if op == 0 and len(payload) >= 4:
                fid = _read_u32(payload, 0)
                self.obj_types[fid] = "ext_foreign_toplevel_handle_v1"
                self.f_toplevels[fid] = {
                    "title": "",
                    "app_id": "",
                    "c_id": None,
                    "states": set(),
                    "ws": set(),
                }
            return out, False

        if otype == "ext_foreign_toplevel_handle_v1":
            tl = self.f_toplevels.get(oid)
            if tl is not None:
                if op == 0:  # closed
                    cid = tl.get("c_id")
                    self.f_toplevels.pop(oid, None)
                    if cid is not None:
                        self.c_to_f.pop(cid, None)
                        out.append(self.encode_msg(cid, 0))  # zcosmic_toplevel_handle_v1.destroy
                        self.obj_types.pop(cid, None)
                    out.append(self.encode_msg(oid, 0))      # ext_foreign_toplevel_handle_v1.destroy
                    self.obj_types.pop(oid, None)
                    commit = True
                elif op == 1:  # done
                    if tl["c_id"] is None and self.ci_id is not None:
                        cid = self.alloc_id()
                        self.obj_types[cid] = "zcosmic_toplevel_handle_v1"
                        tl["c_id"] = cid
                        self.c_to_f[cid] = oid
                        # zcosmic_toplevel_info_v1.get_cosmic_toplevel(new_id, foreign_handle) -> opcode 1
                        out.append(self.encode_msg(self.ci_id, 1, _u32(cid) + _u32(oid)))
                    else:
                        commit = True
                elif op == 2:  # title
                    tl["title"], _ = _read_wl_string(payload, 0)
                    self._dirty_batch = True
                elif op == 3:  # app_id
                    tl["app_id"], _ = _read_wl_string(payload, 0)
                    self._dirty_batch = True
            return out, commit

        if otype == "zcosmic_toplevel_info_v1":
            if op == 2:  # done
                self._got_tl_done = True
                self.ready = True
                commit = True
            return out, commit

        if otype == "zcosmic_toplevel_handle_v1":
            fid = self.c_to_f.get(oid)
            tl = self.f_toplevels.get(fid) if fid is not None else None
            if tl is not None:
                if op == 8 and len(payload) >= 4:  # state (wl_array of uint32)
                    alen = _read_u32(payload, 0)
                    n_elems = min(alen // 4, max(0, (len(payload) - 4) // 4))
                    tl["states"] = {_read_u32(payload, 4 + i * 4) for i in range(n_elems)}
                    self._dirty_batch = True
                elif op == 10 and len(payload) >= 4:  # ext_workspace_enter
                    wid = _read_u32(payload, 0)
                    tl["ws"].add(wid)
                    self._dirty_batch = True
                elif op == 11 and len(payload) >= 4:  # ext_workspace_leave
                    wid = _read_u32(payload, 0)
                    tl["ws"].discard(wid)
                    self._dirty_batch = True
                elif op == 1:  # done
                    commit = True
            return out, commit

        return out, False

    def is_game_active(self) -> bool:
        """判定目标游戏窗口是否处于当前激活工作区、未最小化且获焦。"""
        if self.supported is False:
            return True
        for tl in self.f_toplevels.values():
            if not _title_matches(tl.get("title", ""), self.target_title):
                continue
            states = tl.get("states") or set()
            if _COSMIC_STATE_ACTIVATED not in states:
                continue
            if _COSMIC_STATE_MINIMIZED in states:
                continue
            ws_ids = tl.get("ws") or set()
            if ws_ids:
                on_active_ws = any(
                    bool((self.workspaces.get(wid, {}).get("state", 0) & _EXT_WS_STATE_ACTIVE))
                    for wid in ws_ids
                )
                if not on_active_ws:
                    continue
            return True
        return False


def _query_x11_game_active(window_title: str = _DEFAULT_GAME_TITLE) -> Optional[bool]:
    """
    纯 X11 兜底只读检测：通过 `_NET_ACTIVE_WINDOW` 比对当前活跃窗口标题。
    仅在非 Wayland / 非 COSMIC 环境下调用；若无法查询返回 None（调用方按安全可见处理）。
    """
    try:
        root_out = subprocess.check_output(
            ["xprop", "-root", "_NET_ACTIVE_WINDOW"],
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=0.35,
        )
        m = re.search(r"0x([0-9a-fA-F]+)", root_out)
        if not m:
            return None
        xid_int = int(m.group(1), 16)
        if xid_int == 0:
            return False
        win_out = subprocess.check_output(
            ["xprop", "-id", hex(xid_int), "_NET_WM_NAME", "WM_NAME"],
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=0.35,
        )
        for line in win_out.splitlines():
            qm = re.search(r'"(.*)"', line)
            if qm and _title_matches(qm.group(1), window_title):
                return True
        return False
    except Exception:
        return None


class LinuxGameFocusTracker:
    """
    Linux 实时游戏前台追踪器。

    - 优先连接 COSMIC Wayland 协议事件流（0ms 推送、空闲 0% CPU）；
    - 若当前为纯 X11 会话，自动回退至 `_NET_ACTIVE_WINDOW` 低频轮询；
    - 线程安全：`is_game_active()` 随时可 O(1) 读取，状态翻转时调用 `on_change(active: bool)`。
    """

    def __init__(
        self,
        window_title: str = _DEFAULT_GAME_TITLE,
        on_change: Optional[Callable[[bool], None]] = None,
        x11_poll_interval: float = 0.45,
    ):
        self.window_title = window_title
        self._on_change = on_change
        self._x11_poll_interval = max(0.2, float(x11_poll_interval))

        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._ready_event = threading.Event()

        self._backend: str = "init"
        self._supported: bool = False
        self._active: bool = True  # 初始化完成前安全默认可见，防止未支援环境误藏
        self._last_notified: Optional[bool] = None
        self._sock: Optional[socket.socket] = None
        self._thread: Optional[threading.Thread] = None

    @property
    def backend(self) -> str:
        with self._lock:
            return self._backend

    @property
    def supported(self) -> bool:
        with self._lock:
            return self._supported

    def is_game_active(self) -> bool:
        with self._lock:
            if not self._supported:
                return True
            return self._active

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run_loop,
            name="lqsn-linux-focus-tracker",
            daemon=True,
        )
        self._thread.start()

    def wait_ready(self, timeout: float = 0.25) -> bool:
        return self._ready_event.wait(max(0.0, float(timeout)))

    def close(self) -> None:
        self._stop_event.set()
        sock = self._sock
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except Exception:
                pass
            try:
                sock.close()
            except Exception:
                pass
        t = self._thread
        if t is not None and t.is_alive() and t is not threading.current_thread():
            try:
                t.join(timeout=0.4)
            except Exception:
                pass

    def _resolve_wayland_socket_path(self) -> Optional[str]:
        wl_disp = (os.environ.get("WAYLAND_DISPLAY") or "").strip()
        if not wl_disp:
            return None
        if os.path.isabs(wl_disp):
            return wl_disp if os.path.exists(wl_disp) else None
        runtime_dir = (os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}").strip()
        cand = os.path.join(runtime_dir, wl_disp)
        return cand if os.path.exists(cand) else None

    def _update_active(self, active: bool, supported: bool = True, notify: bool = True) -> None:
        cb = None
        with self._lock:
            self._supported = supported
            self._active = bool(active) if supported else True
            eff = self._active
            if notify and self._last_notified != eff:
                self._last_notified = eff
                cb = self._on_change
        if cb is not None:
            try:
                cb(eff)
            except Exception:
                pass

    def _run_loop(self) -> None:
        sock_path = self._resolve_wayland_socket_path()
        if sock_path:
            ok = self._run_cosmic_wayland_loop(sock_path)
            if ok or self._stop_event.is_set():
                return

        # 若为纯 X11 会话（非 Wayland），退化至 _NET_ACTIVE_WINDOW 只读查询
        session_type = (os.environ.get("XDG_SESSION_TYPE") or "").strip().lower()
        if not sock_path and (session_type == "x11" or os.environ.get("DISPLAY")):
            self._run_x11_poll_loop()
            return

        # 未知 Wayland 合成器：安全保持常显（不误隐藏）
        with self._lock:
            self._backend = "unsupported"
            self._supported = False
            self._active = True
        self._ready_event.set()

    def _run_cosmic_wayland_loop(self, sock_path: str) -> bool:
        """运行 COSMIC Wayland 事件循环；若合成器不支持对应协议返回 False。"""
        sock: Optional[socket.socket] = None
        try:
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            sock.settimeout(0.5)
            sock.connect(sock_path)
            self._sock = sock

            sm = _CosmicWaylandStateMachine(target_title=self.window_title)
            for msg in sm.build_init_messages():
                sock.sendall(msg)

            buf = bytearray()
            while not self._stop_event.is_set():
                try:
                    chunk = sock.recv(65536)
                except socket.timeout:
                    continue
                except OSError:
                    break
                if not chunk:
                    break
                buf.extend(chunk)

                batch_committed = False
                pending_sends: list[bytes] = []
                while len(buf) >= 8:
                    oid = int.from_bytes(buf[0:4], "little")
                    sz_op = int.from_bytes(buf[4:8], "little")
                    sz = sz_op >> 16
                    op = sz_op & 0xFFFF
                    if sz < 8:
                        return False
                    if len(buf) < sz:
                        break
                    payload = bytes(buf[8:sz])
                    del buf[:sz]

                    replies, committed = sm.handle_message(oid, op, payload)
                    if replies:
                        pending_sends.extend(replies)
                    if committed:
                        batch_committed = True

                for msg in pending_sends:
                    sock.sendall(msg)

                if sm.supported is False:
                    return False

                if sm.ready and (batch_committed or sm._dirty_batch):
                    sm._dirty_batch = False
                    with self._lock:
                        self._backend = "cosmic_wayland"
                    first_ready = not self._ready_event.is_set()
                    self._update_active(sm.is_game_active(), supported=True, notify=(not first_ready))
                    if first_ready:
                        self._ready_event.set()
            return True
        except Exception:
            return False
        finally:
            self._sock = None
            if sock is not None:
                try:
                    sock.close()
                except Exception:
                    pass
            if not self._stop_event.is_set():
                # 连接异常中断时恢复可见，绝不把 HUD 锁死在隐藏状态
                with self._lock:
                    if self._backend == "cosmic_wayland":
                        self._supported = False
                        self._active = True
                self._ready_event.set()

    def _run_x11_poll_loop(self) -> None:
        first = _query_x11_game_active(self.window_title)
        if first is None:
            with self._lock:
                self._backend = "unsupported"
                self._supported = False
                self._active = True
            self._ready_event.set()
            return

        with self._lock:
            self._backend = "x11_net_active"
        self._update_active(first, supported=True, notify=False)
        self._ready_event.set()

        while not self._stop_event.wait(self._x11_poll_interval):
            cur = _query_x11_game_active(self.window_title)
            if cur is None:
                continue
            self._update_active(cur, supported=True, notify=True)
