#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
updater.py — HoopCoach 轻量热更新引擎（纯标准库 · 零偷跑流量 · 国内多线路自动回退）

核心机制：
1. 极省流量（两层清单 + 壳肉分离）：
   - 启动检查仅拉取 ~1.5 KB 的 `manifest.json`（走 `releases/latest/download/`，不消耗 GitHub API 限额）；
   - 日常 99% 版本更新只需下载 ~0.6 MB 的 `HoopCoach-Patch-<ver>.zip`（纯代码/前端/策略/静态 JSON），
     完全不重下 25 MB Python 运行时壳与 10 MB 历史头像/图标；
   - 游戏新增角色或器材图标时，仅比对 `assets_manifest.json` 并按需补拉本地缺失的那几张 PNG（每张 ~30 KB）；
   - 仅当 `runtime_version` 升级（底层 Python/依赖变更）时才引导下载整包。
2. 零偷跑流量：
   - 永不在后台静默下载更新包，发现新版后展示精确待下载字节数，由用户点击确认后才开始下载。
3. 国内直连 + 梯子双稳：
   - 自动继承 Windows 系统代理；按序尝试 `custom_mirrors` -> GitHub 直连/代理 -> 国内公开加速镜像，
     并记住本轮最快的可用线路。
4. 个人数据 100% 零丢失：
   - 双重校验受保护路径（`hud_config.json`、`local_paths.json`、`data/runs/` 等），更新前后绝不覆写。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from typing import Callable, Optional

try:
    import tkinter as tk
    from tkinter import messagebox, ttk
except ImportError:
    tk = None
    messagebox = None
    ttk = None

import platform_compat as pc

APP_META_FILE = os.path.join(pc.CONFIG_DIR, "app_meta.json")
ASSETS_STATE_FILE = os.path.join(pc.CONFIG_DIR, "assets_state.json")

STAGING_DIR_NAME = "_update_staging"
DEFAULT_RUNTIME_VERSION = "rt1"
USER_AGENT = "HoopCoach-Updater/1.0"

# 国内直连兜底公开 GitHub 加速镜像（仅在直连/系统代理超时或失败时按序回退）
DEFAULT_MIRROR_PREFIXES: tuple[str, ...] = (
    "https://gh.dpik.top/",
    "https://gh-proxy.org/",
    "https://cdn.gh-proxy.org/",
    "https://gh-proxy.com/",
    "https://ghproxy.net/",
)

# 绝对禁止热更新触碰的个人配置文件与运行数据目录
PROTECTED_REL_PATHS: tuple[str, ...] = (
    "config/hud_config.json",
    "config/launcher_ui.json",
    "config/local_paths.json",
    "config/cloud_sync.json",
    "config/button_coords.json",
    "config/lobby_coords.json",
    "config/training_goal.yaml",
    "config/note_overrides.json",
    "config/equip_overrides.json",
    "data/runs",
    "data/plans",
    "data/battles",
    "data/profiles",
    "data/cache",
    "data/event_choices.local.json",
    "data/note_pool.json",
    "data/note_visual_cache.json",
    "data/live_scan_hud_state.json",
    "data/equip_pool.json",
    "data/roster_pool.json",
    "data/card_swap_state.json",
    "data/account_snapshot.json",
    "data/daily_queue.json",
    "data/daily_status.json",
    "dashboard/data",
    "strategies/custom",
)

# 记住本次会话最近一次连通成功的镜像前缀（"" 表示直连/系统代理）
_LAST_GOOD_PREFIX: Optional[str] = None
_PREFIX_LOCK = threading.Lock()


@dataclass
class AssetDownloadItem:
    rel_path: str
    size: int
    sha256: str
    url: str


@dataclass
class UpdateCheckResult:
    ok: bool = False
    has_update: bool = False
    mode: str = "none"  # "none" | "patch" | "full"
    current_version: str = "v0.10.1"
    latest_version: str = ""
    current_runtime: str = DEFAULT_RUNTIME_VERSION
    latest_runtime: str = DEFAULT_RUNTIME_VERSION
    notes: str = ""
    published_at: str = ""
    release_page_url: str = ""
    source_label: str = ""
    urgency: str = "normal"  # "normal" | "high"
    hud_hint: str = ""
    notice: dict = field(default_factory=dict)  # {"text", "hud_text", "tag", "level"}
    patch_info: dict = field(default_factory=dict)
    full_info: dict = field(default_factory=dict)
    assets_hash: str = ""
    assets_checked: bool = False
    missing_assets: list[AssetDownloadItem] = field(default_factory=list)
    patch_bytes: int = 0
    missing_assets_bytes: int = 0
    total_download_bytes: int = 0
    error: str = ""


def parse_remote_notice(raw_notice: object) -> dict:
    """
    规范化 manifest.json 可选 `notice` 字段（支持纯字符串或对象）：
    - 返回 `{"text": str, "hud_text": str, "tag": str, "level": "info"|"warn"}`；
    - 空值或无效类型返回空字典 `{}`。
    """
    if isinstance(raw_notice, str):
        txt = re.sub(r"\s+", " ", raw_notice).strip()[:160]
        if not txt:
            return {}
        return {
            "text": txt,
            "hud_text": txt[:52],
            "tag": "赛季快报",
            "level": "info",
        }
    if not isinstance(raw_notice, dict):
        return {}
    txt = re.sub(r"\s+", " ", str(raw_notice.get("text") or "")).strip()[:160]
    hud_txt = re.sub(r"\s+", " ", str(raw_notice.get("hud_text") or "")).strip()[:72]
    if not txt and not hud_txt:
        return {}
    if not txt:
        txt = hud_txt
    if not hud_txt:
        hud_txt = txt[:52]
    tag = re.sub(r"\s+", " ", str(raw_notice.get("tag") or "赛季快报")).strip()[:10] or "赛季快报"
    lvl_raw = str(raw_notice.get("level") or "info").strip().lower()
    level = "warn" if lvl_raw in ("warn", "warning", "high") else "info"
    return {
        "text": txt,
        "hud_text": hud_txt,
        "tag": tag,
        "level": level,
    }


def build_user_agent(version: str = "") -> str:
    """构造标准 HTTP User-Agent（仅含当前版本号，不含任何设备或用户标识）。"""
    ver = re.sub(r"[^A-Za-z0-9._\-]", "", (version or "").strip())[:32]
    if ver:
        return f"HoopCoach-Updater/{ver}"
    return USER_AGENT


def load_app_meta(base_dir: Optional[str] = None) -> dict:
    """读取 config/app_meta.json（版本号、壳版本、公开仓库、加速节点、更新日志与自定义镜像）。"""
    meta = {
        "app_name": "HoopCoach",
        "version": "v0.10.1",
        "runtime_version": DEFAULT_RUNTIME_VERSION,
        "github_repo": "EjuneG/HoopCoach",
        "custom_mirrors": [],
        "manifest_proxy_url": "",
        "release_notes": "",
        "published_at": "",
    }
    meta_file = (
        os.path.join(base_dir, "config", "app_meta.json")
        if base_dir
        else APP_META_FILE
    )
    if os.path.isfile(meta_file):
        try:
            with open(meta_file, "r", encoding="utf-8") as f:
                disk = json.load(f)
            if isinstance(disk, dict):
                for k in (
                    "app_name",
                    "version",
                    "runtime_version",
                    "github_repo",
                    "manifest_proxy_url",
                    "release_notes",
                    "published_at",
                ):
                    if isinstance(disk.get(k), str) and disk[k].strip():
                        meta[k] = disk[k].strip()
                cm = disk.get("custom_mirrors")
                if isinstance(cm, list):
                    meta["custom_mirrors"] = [
                        str(x).strip() for x in cm if isinstance(x, str) and str(x).strip()
                    ]
        except Exception:
            pass
    return meta


def clean_release_notes(notes: str, version: str = "") -> str:
    """清理 tag/commit 注释中的冗余头（如 `release: v0.12.0`），返回适合弹窗展示的清爽正文。"""
    raw = str(notes or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not raw:
        return ""
    lines = raw.split("\n")
    ver_clean = (version or "").strip().lower()
    while lines:
        head = lines[0].strip()
        if not head:
            lines.pop(0)
            continue
        low = head.lower()
        if re.match(r"^release\s*:\s*v?\d+\.\d+\.\d+", low):
            lines.pop(0)
            continue
        if ver_clean and low == ver_clean:
            lines.pop(0)
            continue
        break
    cleaned = "\n".join(lines).strip()
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned


def should_show_post_update_changelog(app_meta: Optional[dict], hud_cfg: Optional[dict]) -> bool:
    """
    判断启动时是否应自动弹出「本版更新内容」窗口：
    - 用户未关闭 `show_changelog_after_update`（默认 True）；
    - 当前版本号有效且与 `last_seen_changelog_version` 不同；
    - `app_meta.release_notes` 存在有效中文说明。
    """
    if not isinstance(app_meta, dict):
        return False
    cfg = hud_cfg if isinstance(hud_cfg, dict) else {}
    if not bool(cfg.get("show_changelog_after_update", True)):
        return False
    cur_ver = str(app_meta.get("version") or "").strip()
    if not cur_ver:
        return False
    last_seen = str(cfg.get("last_seen_changelog_version") or "").strip()
    if last_seen == cur_ver:
        return False
    return bool(clean_release_notes(str(app_meta.get("release_notes") or ""), cur_ver))


def format_bytes(num_bytes: int) -> str:
    n = max(0, int(num_bytes or 0))
    if n < 1024:
        return f"{n} B"
    if n < 1024 * 1024:
        return f"{n / 1024:.0f} KB"
    return f"{n / (1024 * 1024):.2f} MB"


def parse_version(ver: str) -> tuple[tuple[int, ...], int, tuple]:
    """
    解析 SemVer 版本字符串为可排序元组：
    - `v0.10.2` > `v0.10.2-beta.1` > `v0.10.1`
    - 兼容非标准日期串兜底（至少提取数字序列）
    """
    s = (ver or "").strip()
    if s.lower().startswith("v"):
        s = s[1:]
    if not s:
        return ((0, 0, 0), 1, ())
    core, sep, pre = s.partition("-")
    nums = [int(x) for x in re.findall(r"\d+", core)]
    while len(nums) < 3:
        nums.append(0)
    is_stable = 1 if not sep else 0
    pre_parts: list = []
    if pre:
        for tok in re.split(r"[.\-_]+", pre):
            if tok.isdigit():
                pre_parts.append((0, int(tok)))
            elif tok:
                pre_parts.append((1, tok.lower()))
    return (tuple(nums), is_stable, tuple(pre_parts))


def is_newer_version(remote_ver: str, local_ver: str) -> bool:
    if not remote_ver or not remote_ver.strip():
        return False
    return parse_version(remote_ver) > parse_version(local_ver)


def is_protected_relpath(rel_path: str) -> bool:
    norm = rel_path.replace("\\", "/").strip("/")
    low = norm.lower()
    for p in PROTECTED_REL_PATHS:
        pl = p.lower()
        if low == pl or low.startswith(pl + "/"):
            return True
    return False


def _format_mirror_url(prefix: str, raw_url: str) -> str:
    if not prefix:
        return raw_url
    p = prefix.strip()
    if "{url}" in p:
        return p.replace("{url}", raw_url)
    if not p.endswith("/"):
        p += "/"
    return p + raw_url


def _label_for_prefix(prefix: str) -> str:
    if not prefix:
        return "GitHub 直连/系统代理"
    parsed = urllib.parse.urlparse(prefix.replace("{url}", ""))
    host = parsed.netloc or prefix
    return f"镜像({host})"


def build_candidate_urls(
    raw_url: str,
    custom_mirrors: Optional[list[str]] = None,
    include_public_mirrors: bool = True,
) -> list[tuple[str, str, str]]:
    """
    生成有序候选线路列表：`[(prefix, url, label), ...]`。
    优先级：上次已验证连通线路 -> 用户自定义镜像 -> GitHub 直连/代理 -> 公开国内加速镜像。
    """
    prefixes: list[str] = []
    with _PREFIX_LOCK:
        last_good = _LAST_GOOD_PREFIX

    if last_good is not None:
        prefixes.append(last_good)

    for m in custom_mirrors or []:
        if m and m not in prefixes:
            prefixes.append(m)

    if "" not in prefixes:
        prefixes.append("")

    if include_public_mirrors and raw_url.startswith(("https://github.com/", "https://raw.githubusercontent.com/")):
        for m in DEFAULT_MIRROR_PREFIXES:
            if m not in prefixes:
                prefixes.append(m)

    return [(p, _format_mirror_url(p, raw_url), _label_for_prefix(p)) for p in prefixes]


def _remember_good_prefix(prefix: str) -> None:
    global _LAST_GOOD_PREFIX
    with _PREFIX_LOCK:
        _LAST_GOOD_PREFIX = prefix


def _http_fetch_bytes(
    raw_url: str,
    custom_mirrors: Optional[list[str]] = None,
    timeout: float = 5.0,
    max_bytes: int = 2 * 1024 * 1024,
    user_agent: str = USER_AGENT,
    preferred_urls: Optional[list[tuple[str, str]]] = None,
    expect_json_object: bool = False,
) -> tuple[bytes, str]:
    """按多线路自动回退拉取小文件（manifest / assets_manifest）。"""
    errors: list[str] = []
    # 优先尝试独立加速节点（不写入 _LAST_GOOD_PREFIX，避免影响后续大包/补丁线路选择）
    attempts: list[tuple[Optional[str], str, str]] = [
        (None, u, lbl) for u, lbl in (preferred_urls or []) if u
    ]
    for prefix, url, label in build_candidate_urls(raw_url, custom_mirrors=custom_mirrors):
        attempts.append((prefix, url, label))

    for prefix, url, label in attempts:
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": user_agent or USER_AGENT,
                "Accept": "application/json, */*",
                "Cache-Control": "no-cache",
            },
        )
        try:
            status, headers, data = pc.fetch_url_resilient(
                req,
                timeout=timeout,
                max_attempts=3,
                connect_timeout=4.5,
                max_bytes=max_bytes,
                retry_on_read_timeout=True,
            )
            if status and int(status) >= 400:
                raise urllib.error.HTTPError(url, int(status), f"HTTP {status}", headers, None)
            if expect_json_object:
                parsed = json.loads(data.decode("utf-8"))
                if not isinstance(parsed, dict):
                    raise ValueError("响应不是合法 JSON 对象")
            if prefix is not None:
                _remember_good_prefix(prefix)
            return data, label
        except Exception as e:
            errors.append(f"{label}: {e}")
    raise RuntimeError("所有更新线路均连接失败：" + " | ".join(errors[:3]))


def _http_download_file(
    raw_url: str,
    dst_path: str,
    expected_sha256: str = "",
    custom_mirrors: Optional[list[str]] = None,
    timeout: float = 12.0,
    progress_cb: Optional[Callable[[int, int, str], None]] = None,
    cancel_event: Optional[threading.Event] = None,
) -> str:
    """按多线路下载文件至 dst_path，支持实时进度、取消与 SHA256 严格校验。"""
    os.makedirs(os.path.dirname(os.path.abspath(dst_path)), exist_ok=True)
    candidates = build_candidate_urls(raw_url, custom_mirrors=custom_mirrors)
    errors: list[str] = []

    for prefix, url, label in candidates:
        if cancel_event is not None and cancel_event.is_set():
            raise RuntimeError("已取消下载")
        tmp_path = dst_path + ".part"
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": USER_AGENT,
                "Cache-Control": "no-cache",
            },
        )
        try:
            hasher = hashlib.sha256()
            downloaded = 0
            with pc.open_url_resilient(
                req,
                timeout=timeout,
                max_attempts=2,
                connect_timeout=5.0,
                retry_on_read_timeout=True,
            ) as resp:
                status = getattr(resp, "status", 200)
                if status and int(status) >= 400:
                    raise urllib.error.HTTPError(url, int(status), f"HTTP {status}", resp.headers, None)
                total_hdr = resp.headers.get("Content-Length")
                total = int(total_hdr) if (total_hdr and total_hdr.isdigit()) else 0
                with open(tmp_path, "wb") as out_f:
                    while True:
                        if cancel_event is not None and cancel_event.is_set():
                            raise RuntimeError("已取消下载")
                        chunk = resp.read(64 * 1024)
                        if not chunk:
                            break
                        out_f.write(chunk)
                        hasher.update(chunk)
                        downloaded += len(chunk)
                        if progress_cb is not None:
                            progress_cb(downloaded, total, label)

            actual_sha = hasher.hexdigest().lower()
            if expected_sha256 and actual_sha != expected_sha256.strip().lower():
                raise ValueError(f"SHA256 校验失败（期望 {expected_sha256[:12]}，实际 {actual_sha[:12]}）")

            os.replace(tmp_path, dst_path)
            _remember_good_prefix(prefix)
            return label
        except Exception as e:
            if os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except Exception:
                    pass
            if cancel_event is not None and cancel_event.is_set():
                raise RuntimeError("已取消下载")
            errors.append(f"{label}: {e}")

    raise RuntimeError("下载失败：" + " | ".join(errors[:3]))


def compute_file_sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(64 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest().lower()


def _load_local_assets_hash(base_dir: str) -> str:
    p = os.path.join(base_dir, "config", "assets_state.json")
    if not os.path.isfile(p):
        return ""
    try:
        with open(p, "r", encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict):
            return str(d.get("assets_hash") or "").strip()
    except Exception:
        pass
    return ""


def compute_missing_assets(
    base_dir: str,
    assets_manifest: dict,
    repo: str,
    tag: str,
) -> list[AssetDownloadItem]:
    """
    比对本地 `data/hoopgirls/` 与远端 `assets_manifest.json`，
    仅挑出缺失或体积/哈希变化的图片文件，绝不重复下载老图。
    """
    files_map = assets_manifest.get("files") if isinstance(assets_manifest, dict) else None
    if not isinstance(files_map, dict):
        return []
    raw_base = (
        str(assets_manifest.get("raw_base_url") or "").strip().rstrip("/")
        or f"https://raw.githubusercontent.com/{repo}/{tag}"
    )
    missing: list[AssetDownloadItem] = []
    for rel_path, info in sorted(files_map.items()):
        if not isinstance(info, dict):
            continue
        norm = str(rel_path).replace("\\", "/").strip("/")
        if not norm.startswith("data/hoopgirls/") or ".." in norm.split("/"):
            continue
        exp_sha = str(info.get("sha256") or "").strip().lower()
        exp_size = int(info.get("size") or 0)
        local_abs = os.path.join(base_dir, norm)
        need = False
        if not os.path.isfile(local_abs):
            need = True
        elif exp_size > 0 and os.path.getsize(local_abs) != exp_size:
            need = True
        elif exp_sha:
            try:
                if compute_file_sha256(local_abs) != exp_sha:
                    need = True
            except Exception:
                need = True
        if need:
            url = str(info.get("url") or "").strip() or f"{raw_base}/{urllib.parse.quote(norm, safe='/')}"
            missing.append(AssetDownloadItem(rel_path=norm, size=exp_size, sha256=exp_sha, url=url))
    return missing


def check_for_updates(
    meta: Optional[dict] = None,
    base_dir: Optional[str] = None,
    timeout: float = 5.0,
    previous_result: Optional[UpdateCheckResult] = None,
) -> UpdateCheckResult:
    """
    拉取远端 `manifest.json`（~1.5 KB）并精确计算本次是否需要更新、更新模式与精确下载体积。
    永不下载任何更新压缩包。
    """
    bdir = base_dir or pc.BASE_DIR
    m = meta or load_app_meta(bdir)
    repo = str(m.get("github_repo") or "").strip().strip("/")
    cur_ver = str(m.get("version") or "v0.10.1").strip()
    cur_rt = str(m.get("runtime_version") or DEFAULT_RUNTIME_VERSION).strip()
    custom_mirrors = list(m.get("custom_mirrors") or [])

    res = UpdateCheckResult(
        current_version=cur_ver,
        current_runtime=cur_rt,
        release_page_url=f"https://github.com/{repo}/releases/latest" if repo else "",
    )
    if not repo or "/" not in repo:
        res.error = "未配置有效的公开仓库地址（config/app_meta.json -> github_repo）"
        return res

    manifest_url = f"https://github.com/{repo}/releases/latest/download/manifest.json"
    manifest_proxy_url = str(m.get("manifest_proxy_url") or "").strip()
    preferred_urls: list[tuple[str, str]] = []
    if manifest_proxy_url.startswith(("https://", "http://")):
        proxy_host = urllib.parse.urlparse(manifest_proxy_url).netloc or manifest_proxy_url
        preferred_urls.append((manifest_proxy_url, f"加速节点({proxy_host})"))
    ua = build_user_agent(cur_ver)

    try:
        raw_bytes, src_label = _http_fetch_bytes(
            manifest_url,
            custom_mirrors=custom_mirrors,
            timeout=timeout,
            max_bytes=512 * 1024,
            user_agent=ua,
            preferred_urls=preferred_urls,
            expect_json_object=True,
        )
        manifest = json.loads(raw_bytes.decode("utf-8"))
        if not isinstance(manifest, dict):
            raise ValueError("manifest.json 格式无效")
    except Exception as e:
        res.error = str(e)
        return res

    res.ok = True
    res.source_label = src_label
    remote_ver = str(manifest.get("version") or "").strip()
    remote_rt = str(manifest.get("runtime_version") or DEFAULT_RUNTIME_VERSION).strip()
    res.latest_version = remote_ver or cur_ver
    res.latest_runtime = remote_rt
    res.notes = str(manifest.get("notes") or "").strip()
    res.published_at = str(manifest.get("published_at") or "").strip()
    urg_raw = str(manifest.get("urgency") or "normal").strip().lower()
    res.urgency = "high" if urg_raw in ("high", "urgent", "critical") else "normal"
    res.hud_hint = re.sub(r"\s+", " ", str(manifest.get("hud_hint") or "")).strip()[:40]
    res.notice = parse_remote_notice(manifest.get("notice"))
    res.patch_info = manifest.get("patch") if isinstance(manifest.get("patch"), dict) else {}
    res.full_info = manifest.get("full") if isinstance(manifest.get("full"), dict) else {}
    res.assets_hash = str(manifest.get("assets_hash") or "").strip()
    if remote_ver:
        res.release_page_url = f"https://github.com/{repo}/releases/tag/{remote_ver}"

    if not is_newer_version(remote_ver, cur_ver):
        res.has_update = False
        res.mode = "none"
        return res

    res.has_update = True

    # 判断走轻量热更（~0.6 MB）还是整包升级（壳版本升级时）
    can_patch = (remote_rt == cur_rt) and bool(res.patch_info.get("url"))
    if can_patch:
        res.mode = "patch"
        res.patch_bytes = int(res.patch_info.get("size") or 0)

        # 仅当远端图片资源总哈希与本地不同时，才拉取 assets_manifest.json 检查增量缺图；
        # 后台静默复查若已校验过同一版本与同一 assets_hash，则直接复用结果避免重复拉取与全目录哈希
        assets_info = manifest.get("assets_manifest") if isinstance(manifest.get("assets_manifest"), dict) else {}
        local_assets_hash = _load_local_assets_hash(bdir)
        if res.assets_hash and res.assets_hash != local_assets_hash and assets_info.get("url"):
            can_reuse_prev_assets = (
                previous_result is not None
                and bool(getattr(previous_result, "ok", False))
                and bool(getattr(previous_result, "has_update", False))
                and getattr(previous_result, "mode", "") == "patch"
                and bool(getattr(previous_result, "assets_checked", False))
                and getattr(previous_result, "latest_version", "") == remote_ver
                and getattr(previous_result, "assets_hash", "") == res.assets_hash
            )
            if can_reuse_prev_assets:
                res.missing_assets = list(previous_result.missing_assets)
                res.missing_assets_bytes = int(previous_result.missing_assets_bytes)
                res.assets_checked = True
            else:
                try:
                    am_bytes, _ = _http_fetch_bytes(
                        str(assets_info["url"]),
                        custom_mirrors=custom_mirrors,
                        timeout=timeout,
                        max_bytes=2 * 1024 * 1024,
                    )
                    exp_am_sha = str(assets_info.get("sha256") or "").strip().lower()
                    if exp_am_sha and hashlib.sha256(am_bytes).hexdigest().lower() != exp_am_sha:
                        raise ValueError("assets_manifest.json 校验失败")
                    am_data = json.loads(am_bytes.decode("utf-8"))
                    res.missing_assets = compute_missing_assets(bdir, am_data, repo, remote_ver)
                    res.missing_assets_bytes = sum(a.size for a in res.missing_assets)
                    res.assets_checked = True
                except Exception:
                    # 图片清单偶发失败不阻塞主代码热更新（assets_checked 保持 False，下次轮询允许重试）
                    res.missing_assets = []
                    res.missing_assets_bytes = 0
                    res.assets_checked = False

        res.total_download_bytes = res.patch_bytes + res.missing_assets_bytes
    else:
        res.mode = "full"
        res.total_download_bytes = int(res.full_info.get("size") or 0)

    return res


def _safe_extract_zip(zip_path: str, dst_dir: str, strip_top_folder: str = "") -> int:
    """
    安全解压 zip（防 Zip Slip 路径穿越，并自动过滤任何受保护用户文件路径）。
    当 strip_top_folder 非空（例如整包内顶层目录为 `HoopCoach/`）时自动剥离该前缀。
    """
    os.makedirs(dst_dir, exist_ok=True)
    abs_dst = os.path.abspath(dst_dir)
    extracted = 0
    prefix = strip_top_folder.strip("/") + "/" if strip_top_folder else ""

    with zipfile.ZipFile(zip_path, "r") as zf:
        for member in zf.infolist():
            if member.is_dir():
                continue
            raw_name = member.filename.replace("\\", "/").lstrip("/")
            if prefix and raw_name.startswith(prefix):
                raw_name = raw_name[len(prefix):]
            if not raw_name or ".." in raw_name.split("/"):
                raise ValueError(f"检测到非法压缩包路径：{member.filename}")
            if is_protected_relpath(raw_name):
                continue
            target = os.path.abspath(os.path.join(abs_dst, raw_name))
            if not target.startswith(abs_dst + os.sep):
                raise ValueError(f"检测到越界路径：{member.filename}")
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with zf.open(member, "r") as src_f, open(target, "wb") as out_f:
                shutil.copyfileobj(src_f, out_f)
            extracted += 1
    return extracted


def stage_update(
    check_res: UpdateCheckResult,
    base_dir: Optional[str] = None,
    meta: Optional[dict] = None,
    progress_cb: Optional[Callable[[int, int, str], None]] = None,
    cancel_event: Optional[threading.Event] = None,
) -> str:
    """
    下载、校验并将更新内容安全解压至 `<base_dir>/_update_staging/payload/`，
    最后写入 `ready.json` 供重启原子应用。返回 staging 目录路径。
    """
    if not check_res.has_update or check_res.mode not in ("patch", "full"):
        raise ValueError("当前没有可下载的更新")

    bdir = base_dir or pc.BASE_DIR
    m = meta or load_app_meta(bdir)
    custom_mirrors = list(m.get("custom_mirrors") or [])

    staging_dir = os.path.join(bdir, STAGING_DIR_NAME)
    payload_dir = os.path.join(staging_dir, "payload")
    if os.path.exists(staging_dir):
        shutil.rmtree(staging_dir, ignore_errors=True)
    os.makedirs(payload_dir, exist_ok=True)

    total_est = max(1, int(check_res.total_download_bytes or 0))
    zip_path = os.path.join(staging_dir, "package.zip")

    if check_res.mode == "patch":
        pkg_info = check_res.patch_info
        url = str(pkg_info.get("url") or "").strip()
        sha = str(pkg_info.get("sha256") or "").strip()
        if not url:
            raise ValueError("manifest 缺少 patch 下载地址")

        def _patch_prog(done: int, _t: int, lbl: str) -> None:
            if progress_cb is not None:
                progress_cb(min(done, total_est), total_est, f"正在下载热更包 · {lbl}")

        _http_download_file(
            url,
            zip_path,
            expected_sha256=sha,
            custom_mirrors=custom_mirrors,
            progress_cb=_patch_prog,
            cancel_event=cancel_event,
        )
        _safe_extract_zip(zip_path, payload_dir)

        # 按需增量补拉缺失的新增角色/器材图片
        base_done = max(check_res.patch_bytes, os.path.getsize(zip_path))
        assets_done_acc = 0
        for idx, item in enumerate(check_res.missing_assets, 1):
            if cancel_event is not None and cancel_event.is_set():
                raise RuntimeError("已取消下载")
            dst_img = os.path.join(payload_dir, item.rel_path)

            def _img_prog(done: int, _t: int, lbl: str, _idx=idx, _acc=assets_done_acc) -> None:
                if progress_cb is not None:
                    progress_cb(
                        min(base_done + _acc + done, total_est),
                        total_est,
                        f"补拉新增图标 ({_idx}/{len(check_res.missing_assets)}) · {lbl}",
                    )

            _http_download_file(
                item.url,
                dst_img,
                expected_sha256=item.sha256,
                custom_mirrors=custom_mirrors,
                progress_cb=_img_prog,
                cancel_event=cancel_event,
            )
            assets_done_acc += max(item.size, os.path.getsize(dst_img))

        # 写入 assets_state.json，避免下次启动重复检查同一批图片
        if check_res.assets_hash:
            state_dst = os.path.join(payload_dir, "config", "assets_state.json")
            os.makedirs(os.path.dirname(state_dst), exist_ok=True)
            with open(state_dst, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "assets_hash": check_res.assets_hash,
                        "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    },
                    f,
                    indent=2,
                    ensure_ascii=False,
                )
                f.write("\n")
    else:
        pkg_info = check_res.full_info
        url = str(pkg_info.get("url") or "").strip()
        sha = str(pkg_info.get("sha256") or "").strip()
        if not url:
            raise ValueError("manifest 缺少整包下载地址")

        def _full_prog(done: int, t: int, lbl: str) -> None:
            if progress_cb is not None:
                progress_cb(done, max(t, total_est), f"正在下载完整更新包 · {lbl}")

        _http_download_file(
            url,
            zip_path,
            expected_sha256=sha,
            custom_mirrors=custom_mirrors,
            timeout=25.0,
            progress_cb=_full_prog,
            cancel_event=cancel_event,
        )
        # 整包压缩结构通常为 HoopCoach/...
        top_prefix = ""
        with zipfile.ZipFile(zip_path, "r") as zf:
            names = [n.replace("\\", "/") for n in zf.namelist() if n and not n.endswith("/")]
            if names and all(n.startswith("HoopCoach/") for n in names):
                top_prefix = "HoopCoach"
        _safe_extract_zip(zip_path, payload_dir, strip_top_folder=top_prefix)

    # 删掉中间压缩包省空间，仅保留校验通过的解压载荷
    try:
        os.remove(zip_path)
    except Exception:
        pass

    # 若远端载荷中的 config/app_meta.json 未内置 release_notes，顺手从 manifest 补齐，确保重启后离线秒显更新内容
    staged_meta_path = os.path.join(payload_dir, "config", "app_meta.json")
    if os.path.isfile(staged_meta_path) and (check_res.notes or check_res.published_at):
        try:
            with open(staged_meta_path, "r", encoding="utf-8") as f:
                staged_meta = json.load(f)
            if isinstance(staged_meta, dict):
                changed_meta = False
                if check_res.notes and not str(staged_meta.get("release_notes") or "").strip():
                    staged_meta["release_notes"] = check_res.notes.strip()
                    changed_meta = True
                if check_res.published_at and not str(staged_meta.get("published_at") or "").strip():
                    staged_meta["published_at"] = check_res.published_at.strip()
                    changed_meta = True
                if changed_meta:
                    with open(staged_meta_path, "w", encoding="utf-8") as f:
                        json.dump(staged_meta, f, indent=2, ensure_ascii=False)
                        f.write("\n")
        except Exception:
            pass

    ready_payload = {
        "mode": check_res.mode,
        "target_version": check_res.latest_version,
        "runtime_version": check_res.latest_runtime,
        "staged_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    with open(os.path.join(staging_dir, "ready.json"), "w", encoding="utf-8") as f:
        json.dump(ready_payload, f, indent=2, ensure_ascii=False)
        f.write("\n")

    if progress_cb is not None:
        progress_cb(total_est, total_est, "校验通过，准备重启应用更新...")

    return staging_dir


def _build_windows_full_update_script(base_dir: str, payload_dir: str, exe_path: str, pid: int) -> str:
    """仅在罕见的底层壳版本升级（mode == 'full'）时生成隐藏过渡脚本（含备份回滚与旧字节码清理）。"""
    ps_script = os.path.join(tempfile.gettempdir(), f"hoopcoach_full_update_{pid}.ps1")
    protected_ps = ", ".join(f"'{p.lower()}'" for p in PROTECTED_REL_PATHS)
    content = f"""
$ErrorActionPreference = 'Stop'
$targetPid = {int(pid)}
$baseDir = '{base_dir.replace("'", "''")}'
$payloadDir = '{payload_dir.replace("'", "''")}'
$exePath = '{exe_path.replace("'", "''")}'
$protected = @({protected_ps})
$backupDir = Join-Path $baseDir '_update_backup'
$stagingDir = Join-Path $baseDir '{STAGING_DIR_NAME}'

for ($i = 0; $i -lt 120; $i++) {{
    if (-not (Get-Process -Id $targetPid -ErrorAction SilentlyContinue)) {{ break }}
    Start-Sleep -Milliseconds 250
}}
Start-Sleep -Milliseconds 350

if (Test-Path $backupDir) {{
    Remove-Item -Path $backupDir -Recurse -Force -ErrorAction SilentlyContinue
}}
New-Item -ItemType Directory -Force -Path $backupDir | Out-Null

$backedUp = New-Object System.Collections.Generic.List[string]
$createdNew = New-Object System.Collections.Generic.List[string]

try {{
    $ErrorActionPreference = 'Stop'
    Get-ChildItem -Path $payloadDir -Recurse -File | ForEach-Object {{
        $rel = $_.FullName.Substring($payloadDir.Length).TrimStart('\\', '/').Replace('\\', '/')
        $low = $rel.ToLowerInvariant()
        $skip = $false
        foreach ($p in $protected) {{
            if ($low -eq $p -or $low.StartsWith($p + '/')) {{ $skip = $true; break }}
        }}
        if (-not $skip) {{
            $dst = Join-Path $baseDir $rel
            if (Test-Path $dst) {{
                $bak = Join-Path $backupDir $rel
                $bakDir = Split-Path -Parent $bak
                if (-not (Test-Path $bakDir)) {{ New-Item -ItemType Directory -Force -Path $bakDir -ErrorAction Stop | Out-Null }}
                Copy-Item -Path $dst -Destination $bak -Force -ErrorAction Stop
                $backedUp.Add($rel)
            }} else {{
                $createdNew.Add($rel)
            }}
            $dstDir = Split-Path -Parent $dst
            if (-not (Test-Path $dstDir)) {{ New-Item -ItemType Directory -Force -Path $dstDir -ErrorAction Stop | Out-Null }}
            Copy-Item -Path $_.FullName -Destination $dst -Force -ErrorAction Stop
        }}
    }}

    $srcDir = Join-Path $baseDir 'src'
    if (Test-Path $srcDir) {{
        Get-ChildItem -Path $srcDir -Directory -Recurse -Filter '__pycache__' -ErrorAction SilentlyContinue | Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
    }}
    Remove-Item -Path $backupDir -Recurse -Force -ErrorAction SilentlyContinue
}} catch {{
    $ErrorActionPreference = 'Continue'
    foreach ($rel in $createdNew) {{
        $dst = Join-Path $baseDir $rel
        if (Test-Path $dst) {{
            Remove-Item -Path $dst -Force -ErrorAction SilentlyContinue
        }}
    }}
    foreach ($rel in $backedUp) {{
        $bak = Join-Path $backupDir $rel
        $dst = Join-Path $baseDir $rel
        if (Test-Path $bak) {{
            $dstDir = Split-Path -Parent $dst
            if (-not (Test-Path $dstDir)) {{ New-Item -ItemType Directory -Force -Path $dstDir | Out-Null }}
            Copy-Item -Path $bak -Destination $dst -Force -ErrorAction SilentlyContinue
        }}
    }}
    Remove-Item -Path $stagingDir -Recurse -Force -ErrorAction SilentlyContinue
    if (Test-Path $exePath) {{
        Start-Process -FilePath $exePath -WorkingDirectory $baseDir
    }}
    Remove-Item -Path $MyInvocation.MyCommand.Path -Force -ErrorAction SilentlyContinue
    exit 1
}}

Remove-Item -Path $stagingDir -Recurse -Force -ErrorAction SilentlyContinue
if (Test-Path $exePath) {{
    Start-Process -FilePath $exePath -WorkingDirectory $baseDir
}}
Remove-Item -Path $MyInvocation.MyCommand.Path -Force -ErrorAction SilentlyContinue
"""
    with open(ps_script, "w", encoding="utf-8-sig") as f:
        f.write(content.strip() + "\n")
    return ps_script


def launch_apply_and_restart(mode: str = "patch", base_dir: Optional[str] = None) -> tuple[bool, str]:
    """
    触发暂存更新的原子应用与自动重启：
    - `patch` 模式：由 `HoopCoach.exe --apply-staged-update --wait-pid <pid>` 直接在自身进程完成，0 个外部脚本；
    - `full` 模式（罕见壳升级）：启动隐藏 PowerShell 完成 exe/_internal 覆盖后重启。
    """
    bdir = base_dir or pc.BASE_DIR
    if not pc.IS_FROZEN:
        return False, "当前为开发者源码运行模式，暂不自动覆盖本地代码仓，请使用 git pull 更新。"

    pid = os.getpid()
    if mode == "patch":
        cmd = [sys.executable, "--apply-staged-update", "--wait-pid", str(pid)]
        kwargs: dict = {"cwd": bdir, "close_fds": True}
        if pc.IS_WINDOWS:
            kwargs["creationflags"] = getattr(subprocess, "DETACHED_PROCESS", 0)
        subprocess.Popen(cmd, **kwargs)
        return True, "正在无缝热更新并重启..."

    if mode == "full" and pc.IS_WINDOWS:
        payload_dir = os.path.join(bdir, STAGING_DIR_NAME, "payload")
        ps_path = _build_windows_full_update_script(bdir, payload_dir, sys.executable, pid)
        cmd = [
            "powershell.exe",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-WindowStyle",
            "Hidden",
            "-File",
            ps_path,
        ]
        subprocess.Popen(
            cmd,
            cwd=tempfile.gettempdir(),
            close_fds=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return True, "正在应用完整版本更新并重启..."

    return False, "当前平台不支持自动覆盖完整运行库，请前往 Release 页面手动下载。"


# ----------------------------------------------------------------------
# Tkinter 更新对话框（亮色校园篮球漫画硬边风 · 与控制台/更新日志统一）
# ----------------------------------------------------------------------

SPONSOR_PAGE_URL_DEFAULT = "https://ejuneg.github.io/HoopCoach/#support"


def open_update_dialog(
    parent,
    check_res: UpdateCheckResult,
    on_restart_required: Optional[Callable[[], None]] = None,
    *,
    theme: Optional[dict] = None,
    grab_modal: bool = True,
    on_open_sponsor: Optional[Callable[[], None]] = None,
):
    """弹出亮色校园篮球风的更新详情与一键更新进度窗口。"""
    if tk is None or ttk is None or messagebox is None:
        return None

    pal = dict(_CHANGELOG_THEME_DEFAULT)
    if isinstance(theme, dict):
        pal.update(theme)
    font_family = "Microsoft YaHei UI" if pc.IS_WINDOWS else "Noto Sans CJK SC"

    win = tk.Toplevel(parent)
    win.title("HoopCoach · 版本更新")
    win.geometry("516x500")
    win.minsize(460, 430)
    win.configure(bg=pal["bg"])
    try:
        win.transient(parent)
    except Exception:
        pass

    # 居中到父窗口附近
    try:
        parent.update_idletasks()
        pw = parent.winfo_width() or 548
        ph = parent.winfo_height() or 640
        px = parent.winfo_rootx()
        py = parent.winfo_rooty()
        dw, dh = 516, 500
        x = max(24, px + (pw - dw) // 2)
        y = max(24, py + (ph - dh) // 2)
        win.geometry(f"{dw}x{dh}+{x}+{y}")
    except Exception:
        pass

    if grab_modal:
        try:
            win.grab_set()
        except Exception:
            pass

    cancel_event = threading.Event()
    downloading = {"active": False}

    # ── 顶部 3 色运动彩带（与主控制台 / 更新日志完全一致） ──
    ribbon = tk.Frame(win, bg=pal["blue"], height=4)
    ribbon.pack(fill="x")
    ribbon.pack_propagate(False)
    tk.Frame(ribbon, bg=pal["blue"]).place(relx=0.0, rely=0.0, relwidth=0.52, relheight=1.0)
    tk.Frame(ribbon, bg=pal["primary"]).place(relx=0.52, rely=0.0, relwidth=0.30, relheight=1.0)
    tk.Frame(ribbon, bg=pal["gold"]).place(relx=0.82, rely=0.0, relwidth=0.18, relheight=1.0)

    # ── 顶栏白底 + 2px 墨蓝分隔线 ──
    hdr_shell = tk.Frame(win, bg=pal["surface"])
    hdr_shell.pack(fill="x")
    hdr = tk.Frame(hdr_shell, bg=pal["surface"])
    hdr.pack(fill="x", padx=18, pady=(14, 12))
    tk.Frame(hdr_shell, bg=pal["ink"], height=2).pack(fill="x")

    hdr_top = tk.Frame(hdr, bg=pal["surface"])
    hdr_top.pack(fill="x")

    if check_res.has_update:
        badge_txt = "⚡ 轻量热更" if check_res.mode == "patch" else "📦 完整更新"
        badge_bg = pal["gold"] if check_res.mode == "patch" else "#FFE8DC"
        badge_fg = "#101B33"
    else:
        badge_txt = "已是最新"
        badge_bg = "#D1FAE5"
        badge_fg = "#065F46"

    tk.Label(
        hdr_top,
        text=badge_txt,
        bg=badge_bg,
        fg=badge_fg,
        font=(font_family, 8, "bold"),
        padx=8,
        pady=2,
        highlightbackground=pal["ink"],
        highlightthickness=1,
    ).pack(side="left", padx=(0, 9))

    title_text = (
        f"发现新版本 {check_res.latest_version}"
        if check_res.has_update
        else f"当前已是最新版本（{check_res.current_version}）"
    )
    tk.Label(
        hdr_top,
        text=title_text,
        bg=pal["surface"],
        fg=pal["ink"],
        font=(font_family, 12, "bold"),
        anchor="w",
    ).pack(side="left")

    ver_pill = (
        f"{check_res.current_version} → {check_res.latest_version}"
        if check_res.has_update
        else f"运行库 {check_res.current_runtime}"
    )
    tk.Label(
        hdr_top,
        text=ver_pill,
        bg=pal["well"],
        fg=pal["text_secondary"],
        font=(font_family, 8, "bold"),
        padx=7,
        pady=2,
    ).pack(side="right")

    sub_str = (
        "点击下方按钮即可一键升级，游戏目录、偏科配置与历史战绩 100% 原样保留"
        if check_res.has_update
        else f"连接线路：{check_res.source_label or '已校验'} · 无需更新，放心使用即可～"
    )
    tk.Label(
        hdr,
        text=sub_str,
        bg=pal["surface"],
        fg=pal["muted"],
        font=(font_family, 8),
        anchor="w",
    ).pack(fill="x", pady=(6, 0))

    # ── 先锚定底栏（side="bottom"），确保进度条与更新按钮在任何分辨率下永不被挤出 ──
    footer_shell = tk.Frame(win, bg=pal["surface"])
    footer_shell.pack(side="bottom", fill="x")
    tk.Frame(footer_shell, bg=pal["divider"], height=1).pack(fill="x")
    footer = tk.Frame(footer_shell, bg=pal["surface"])
    footer.pack(fill="x", padx=18, pady=(10, 14))

    var_prog_text = tk.StringVar(
        value="提示：点击下方按钮才开始下载，绝不后台偷跑流量。" if check_res.has_update else "本地程序与线上最新版本一致。"
    )
    tk.Label(
        footer,
        textvariable=var_prog_text,
        bg=pal["surface"],
        fg=pal["blue_deep"] if check_res.has_update else pal["muted"],
        font=(font_family, 8),
        anchor="w",
        wraplength=468,
    ).pack(fill="x", pady=(0, 5))

    pbar = ttk.Progressbar(footer, mode="determinate", maximum=100)
    pbar.pack(fill="x", pady=(0, 10))

    btn_row = tk.Frame(footer, bg=pal["surface"])
    btn_row.pack(fill="x")

    def _on_close_dialog() -> None:
        if downloading["active"]:
            cancel_event.set()
        try:
            win.destroy()
        except Exception:
            pass

    win.protocol("WM_DELETE_WINDOW", _on_close_dialog)

    if check_res.has_update:
        btn_update = tk.Button(
            btn_row,
            text=f"立即更新并重启（{format_bytes(check_res.total_download_bytes)}）",
            bg=pal["primary"],
            fg="#FFFFFF",
            activebackground="#E03A12",
            activeforeground="#FFFFFF",
            relief="flat",
            bd=0,
            font=(font_family, 9, "bold"),
            padx=14,
            pady=7,
            cursor="hand2",
        )
        btn_update.pack(side="left", fill="x", expand=True, padx=(0, 8))
        btn_update.bind("<Enter>", lambda _e: btn_update.configure(bg="#E03A12") if str(btn_update["state"]) == "normal" else None)
        btn_update.bind("<Leave>", lambda _e: btn_update.configure(bg=pal["primary"]) if str(btn_update["state"]) == "normal" else None)

        def _start_download() -> None:
            if downloading["active"]:
                return
            if not pc.IS_FROZEN:
                messagebox.showinfo(
                    "源码开发模式提示",
                    "当前是通过 Python 源码直接运行的，不自动覆盖本地代码目录。\n"
                    "请使用 git pull 更新，或点击右侧按钮在浏览器查看 Release 页面。",
                    parent=win,
                )
                return
            downloading["active"] = True
            cancel_event.clear()
            btn_update.configure(state="disabled", text="⏳ 下载校验中...")
            var_prog_text.set("⏳ 正在连接最快线路...")

            def _prog(done: int, total: int, msg: str) -> None:
                pct = min(100.0, (done / max(1, total)) * 100.0)
                txt = f"{msg}  ({format_bytes(done)} / {format_bytes(total)})"
                try:
                    win.after(0, lambda p=pct, t=txt: (pbar.configure(value=p), var_prog_text.set(t)))
                except Exception:
                    pass

            def _worker() -> None:
                try:
                    stage_update(
                        check_res,
                        progress_cb=_prog,
                        cancel_event=cancel_event,
                    )
                    ok, msg = launch_apply_and_restart(mode=check_res.mode)
                    if not ok:
                        raise RuntimeError(msg)

                    def _finish() -> None:
                        var_prog_text.set("✅ 校验通过，正在重启应用更新...")
                        try:
                            win.destroy()
                        except Exception:
                            pass
                        if on_restart_required is not None:
                            on_restart_required()

                    win.after(0, _finish)
                except Exception as e:
                    err_msg = str(e)

                    def _fail() -> None:
                        downloading["active"] = False
                        btn_update.configure(
                            state="normal",
                            text=f"🔁 重试更新（{format_bytes(check_res.total_download_bytes)}）",
                        )
                        pbar.configure(value=0)
                        var_prog_text.set(f"⚠️ {err_msg}")

                    try:
                        win.after(0, _fail)
                    except Exception:
                        pass

            threading.Thread(target=_worker, daemon=True).start()

        btn_update.configure(command=_start_download)

    if check_res.release_page_url:
        import webbrowser

        btn_web = tk.Button(
            btn_row,
            text="网页查看",
            command=lambda: webbrowser.open(check_res.release_page_url),
            bg=pal["secondary_btn"],
            fg=pal["ink"],
            activebackground=pal["secondary_btn_hover"],
            activeforeground=pal["ink"],
            relief="flat",
            bd=0,
            highlightbackground=pal["border"],
            highlightthickness=1,
            font=(font_family, 9),
            padx=12,
            pady=6,
            cursor="hand2",
        )
        btn_web.pack(side="left", padx=(0, 8))
        btn_web.bind("<Enter>", lambda _e: btn_web.configure(bg=pal["secondary_btn_hover"]))
        btn_web.bind("<Leave>", lambda _e: btn_web.configure(bg=pal["secondary_btn"]))

    def _on_sponsor_click() -> None:
        if callable(on_open_sponsor):
            try:
                on_open_sponsor()
                return
            except Exception:
                pass
        try:
            import webbrowser

            webbrowser.open(SPONSOR_PAGE_URL_DEFAULT)
        except Exception:
            pass

    btn_sponsor = tk.Button(
        btn_row,
        text="☕ 请喝咖啡",
        command=_on_sponsor_click,
        bg=pal["surface"],
        fg=pal["muted"],
        activebackground=pal["gold_soft"],
        activeforeground=pal["gold_fg"],
        relief="flat",
        bd=0,
        highlightbackground=pal["divider"],
        highlightthickness=1,
        font=(font_family, 8),
        padx=9,
        pady=6,
        cursor="hand2",
    )
    btn_sponsor.pack(side="left", padx=(0, 8))
    btn_sponsor.bind("<Enter>", lambda _e: btn_sponsor.configure(bg=pal["gold_soft"], fg=pal["gold_fg"]))
    btn_sponsor.bind("<Leave>", lambda _e: btn_sponsor.configure(bg=pal["surface"], fg=pal["muted"]))
    win._btn_sponsor = btn_sponsor  # type: ignore[attr-defined]
    win.bind(
        "<Destroy>",
        lambda ev, _w=win: setattr(_w, "_btn_sponsor", None) if getattr(ev, "widget", None) is _w else None,
        add="+",
    )

    btn_close = tk.Button(
        btn_row,
        text="稍后再说" if check_res.has_update else "知道了",
        command=_on_close_dialog,
        bg=pal["secondary_btn"] if check_res.has_update else pal["blue"],
        fg=pal["ink"] if check_res.has_update else "#FFFFFF",
        activebackground=pal["secondary_btn_hover"] if check_res.has_update else pal["blue_deep"],
        activeforeground=pal["ink"] if check_res.has_update else "#FFFFFF",
        relief="flat",
        bd=0,
        highlightbackground=pal["border"],
        highlightthickness=1 if check_res.has_update else 0,
        font=(font_family, 9, "normal" if check_res.has_update else "bold"),
        padx=14 if check_res.has_update else 22,
        pady=6,
        cursor="hand2",
    )
    btn_close.pack(side="right")
    if check_res.has_update:
        btn_close.bind("<Enter>", lambda _e: btn_close.configure(bg=pal["secondary_btn_hover"]))
        btn_close.bind("<Leave>", lambda _e: btn_close.configure(bg=pal["secondary_btn"]))
    else:
        btn_close.bind("<Enter>", lambda _e: btn_close.configure(bg=pal["blue_deep"]))
        btn_close.bind("<Leave>", lambda _e: btn_close.configure(bg=pal["blue"]))

    # ── 主体区：下载流量概览卡 + 漫画硬阴影更新说明白卡 ──
    body_wrap = tk.Frame(win, bg=pal["bg"])
    body_wrap.pack(fill="both", expand=True, padx=18, pady=(12, 10))

    if check_res.has_update:
        size_line = f"本次需下载：{format_bytes(check_res.total_download_bytes)}"
        if check_res.mode == "patch":
            if check_res.missing_assets:
                size_line += (
                    f"（代码与数据 {format_bytes(check_res.patch_bytes)}"
                    f" + {len(check_res.missing_assets)} 张新图 {format_bytes(check_res.missing_assets_bytes)}）"
                )
            else:
                size_line += "（轻量热更 · 免重下程序壳与老图片）"
        else:
            size_line += "（包含底层运行库升级）"

        info_strip = tk.Frame(
            body_wrap,
            bg=pal["well"],
            highlightbackground=pal["divider"],
            highlightthickness=1,
        )
        info_strip.pack(fill="x", pady=(0, 10))
        tk.Label(
            info_strip,
            text=f"◆ {size_line}",
            bg=pal["well"],
            fg=pal["ink"],
            font=(font_family, 9, "bold"),
            anchor="w",
            justify="left",
            padx=10,
            pady=7,
            wraplength=452,
        ).pack(fill="x")

    shadow = tk.Frame(body_wrap, bg=pal["border"])
    shadow.pack(fill="both", expand=True)
    card = tk.Frame(
        shadow,
        bg=pal["surface"],
        highlightbackground=pal["border"],
        highlightthickness=1,
    )
    card.pack(fill="both", expand=True, padx=(0, 3), pady=(0, 3))
    tk.Frame(card, bg=pal["blue"], height=3).pack(fill="x")

    text_row = tk.Frame(card, bg=pal["surface"])
    text_row.pack(fill="both", expand=True, padx=(10, 4), pady=8)

    notes_box = tk.Text(
        text_row,
        bg=pal["surface"],
        fg=pal["ink"],
        font=(font_family, 9),
        relief="flat",
        bd=0,
        highlightthickness=0,
        wrap="char",
        height=8,
        padx=6,
        pady=4,
        spacing1=2,
        spacing2=3,
        spacing3=4,
        cursor="arrow",
    )
    sb = tk.Scrollbar(
        text_row,
        orient="vertical",
        command=notes_box.yview,
        bg=pal["well"],
        troughcolor=pal["bg"],
        activebackground=pal["blue"],
        relief="flat",
        width=10,
    )
    notes_box.configure(yscrollcommand=sb.set)
    sb.pack(side="right", fill="y", padx=(4, 2))
    notes_box.pack(side="left", fill="both", expand=True)

    notes_box.tag_configure("headline", foreground=pal["ink"], font=(font_family, 10, "bold"), spacing3=6)
    notes_box.tag_configure("section", foreground=pal["blue"], font=(font_family, 9, "bold"), spacing1=7, spacing3=3)
    notes_box.tag_configure("bullet_dot", foreground=pal["primary"], font=(font_family, 8, "bold"))
    notes_box.tag_configure("bullet", foreground=pal["text_secondary"], font=(font_family, 9), lmargin1=2, lmargin2=14)
    notes_box.tag_configure("body", foreground=pal["text_secondary"], font=(font_family, 9))
    notes_box.tag_configure("strong", foreground=pal["ink"], font=(font_family, 9, "bold"))
    notes_box.tag_configure("code", foreground=pal["blue_deep"], background=pal["well"], font=(font_family, 8, "bold"))
    notes_box.tag_configure("muted", foreground=pal["muted"], font=(font_family, 9))
    notes_box.tag_configure("spacer", font=(font_family, 4))

    _populate_changelog_text(
        notes_box,
        check_res.notes or "（本次发布未填写详细更新说明）",
        check_res.latest_version or check_res.current_version,
    )
    notes_box.configure(state="disabled")
    win.bind("<Escape>", lambda _e: _on_close_dialog())
    return win


# ----------------------------------------------------------------------
# 更新后「本版更新内容」亮色弹窗（与桌面控制台校园篮球风一致）
# ----------------------------------------------------------------------

_CHANGELOG_THEME_DEFAULT = {
    "bg": "#F5F8FF",
    "surface": "#FFFFFF",
    "well": "#EAF1FF",
    "well_hover": "#DCE7FF",
    "ink": "#101B33",
    "border": "#1D2F55",
    "divider": "#DCE6FA",
    "text_secondary": "#435370",
    "muted": "#6C7D9C",
    "blue": "#1B5BFF",
    "blue_deep": "#1139A6",
    "primary": "#FF5126",
    "gold": "#FFB703",
    "gold_soft": "#FFF6DB",
    "gold_fg": "#8A4F00",
    "secondary_btn": "#EAF1FF",
    "secondary_btn_hover": "#DCE7FF",
}


def _insert_inline_formatted(text_widget, text: str, base_tag: str = "body") -> None:
    """将少量 Markdown 行内样式（**加粗**、`代码`）轻量化渲染进 Tkinter Text。"""
    pattern = re.compile(r"(\*\*[^*\n]+\*\*|`[^`\n]+`)")
    pos = 0
    for m in pattern.finditer(text):
        if m.start() > pos:
            text_widget.insert("end", text[pos : m.start()], (base_tag,))
        tok = m.group(0)
        if tok.startswith("**") and tok.endswith("**"):
            text_widget.insert("end", tok[2:-2], (base_tag, "strong"))
        elif tok.startswith("`") and tok.endswith("`"):
            text_widget.insert("end", f" {tok[1:-1]} ", (base_tag, "code"))
        pos = m.end()
    if pos < len(text):
        text_widget.insert("end", text[pos:], (base_tag,))


def _populate_changelog_text(text_widget, notes: str, version: str = "") -> None:
    """将更新日志渲染为层次分明的条目卡片文本（标题 / 小节 / 圆点高亮前缀 / 正文）。"""
    cleaned = clean_release_notes(notes, version)
    if not cleaned:
        text_widget.insert(
            "end",
            "本次版本未附带详细文字说明，可点击左下角「完整发布页」查看提交记录。",
            ("muted",),
        )
        return

    lines = cleaned.split("\n")
    first_nonempty_seen = False
    for raw_line in lines:
        s = raw_line.strip()
        if not s:
            if first_nonempty_seen:
                text_widget.insert("end", "\n", ("spacer",))
            continue

        # Markdown 标题（## / ###）
        hm = re.match(r"^#{1,4}\s+(.*)$", s)
        if hm:
            first_nonempty_seen = True
            text_widget.insert("end", hm.group(1).strip() + "\n", ("section",))
            continue

        # 列表条目（- / * / •）
        bm = re.match(r"^(?:[-*•]|(?:\d+\.))\s+(.*)$", s)
        if bm:
            first_nonempty_seen = True
            item_txt = bm.group(1).strip()
            text_widget.insert("end", "● ", ("bullet_dot",))
            # 拆分「主题：说明」使前导短语加粗更易扫读
            colon_m = re.match(r"^([^：:\n]{2,26})([：:])\s*(.+)$", item_txt)
            if colon_m and not colon_m.group(1).startswith("http"):
                lead = colon_m.group(1).strip().strip("*")
                sep = colon_m.group(2)
                rest = colon_m.group(3).strip()
                sp = "" if sep == "：" else " "
                text_widget.insert("end", f"{lead}{sep}{sp}", ("bullet", "strong"))
                _insert_inline_formatted(text_widget, rest, base_tag="bullet")
            else:
                _insert_inline_formatted(text_widget, item_txt, base_tag="bullet")
            text_widget.insert("end", "\n", ("bullet",))
            continue

        # 首行非列表通常为版本主题句
        if not first_nonempty_seen:
            first_nonempty_seen = True
            text_widget.insert("end", s.strip("*") + "\n", ("headline",))
            continue

        _insert_inline_formatted(text_widget, s, base_tag="body")
        text_widget.insert("end", "\n", ("body",))


def open_changelog_dialog(
    parent,
    app_meta: Optional[dict] = None,
    *,
    show_after_update: bool = True,
    on_change_show_after_update: Optional[Callable[[bool], None]] = None,
    is_post_update: bool = True,
    theme: Optional[dict] = None,
    grab_modal: bool = True,
    on_open_sponsor: Optional[Callable[[], None]] = None,
):
    """
    弹出亮色校园篮球风「本版更新内容」窗口：
    - 展示当前版本修复与改动要点（离线读取 app_meta.release_notes，零网络耗时）；
    - 左下角提供「以后更新不再自动弹出（可在设置中重新开启）」勾选框并即时回调持久化；
    - 返回 Toplevel 实例便于调用方复用或测试。
    """
    if tk is None:
        return None

    meta = app_meta if isinstance(app_meta, dict) else load_app_meta()
    pal = dict(_CHANGELOG_THEME_DEFAULT)
    if isinstance(theme, dict):
        pal.update(theme)

    font_family = "Microsoft YaHei UI" if pc.IS_WINDOWS else "Noto Sans CJK SC"
    version = str(meta.get("version") or "").strip() or "当前版本"
    repo = str(meta.get("github_repo") or "").strip().strip("/")
    notes = str(meta.get("release_notes") or "")
    published_raw = str(meta.get("published_at") or "").strip()
    date_label = published_raw[:10] if len(published_raw) >= 10 and published_raw[4:5] == "-" else ""

    win = tk.Toplevel(parent)
    win.title(f"HoopCoach {version} · 更新内容")
    win.configure(bg=pal["bg"])
    win.geometry("516x512")
    win.minsize(460, 420)
    win.resizable(True, True)
    try:
        win.transient(parent)
    except Exception:
        pass

    # 居中到父窗口附近
    try:
        parent.update_idletasks()
        pw = parent.winfo_width() or 548
        ph = parent.winfo_height() or 640
        px = parent.winfo_rootx()
        py = parent.winfo_rooty()
        dw, dh = 516, 512
        x = max(24, px + (pw - dw) // 2)
        y = max(24, py + (ph - dh) // 2)
        win.geometry(f"{dw}x{dh}+{x}+{y}")
    except Exception:
        pass

    # ── 顶部 3 色运动彩带（与主控制台保持一致） ──
    ribbon = tk.Frame(win, bg=pal["blue"], height=4)
    ribbon.pack(fill="x")
    ribbon.pack_propagate(False)
    tk.Frame(ribbon, bg=pal["blue"]).place(relx=0.0, rely=0.0, relwidth=0.52, relheight=1.0)
    tk.Frame(ribbon, bg=pal["primary"]).place(relx=0.52, rely=0.0, relwidth=0.30, relheight=1.0)
    tk.Frame(ribbon, bg=pal["gold"]).place(relx=0.82, rely=0.0, relwidth=0.18, relheight=1.0)

    # ── 顶栏白底 + 墨蓝分隔线 ──
    hdr_shell = tk.Frame(win, bg=pal["surface"])
    hdr_shell.pack(fill="x")
    hdr = tk.Frame(hdr_shell, bg=pal["surface"])
    hdr.pack(fill="x", padx=18, pady=(14, 12))
    tk.Frame(hdr_shell, bg=pal["ink"], height=2).pack(fill="x")

    hdr_top = tk.Frame(hdr, bg=pal["surface"])
    hdr_top.pack(fill="x")

    badge_text = f"NEW · {version}" if is_post_update else version
    tk.Label(
        hdr_top,
        text=badge_text,
        bg=pal["gold"],
        fg="#101B33",
        font=(font_family, 8, "bold"),
        padx=8,
        pady=2,
        highlightbackground=pal["ink"],
        highlightthickness=1,
    ).pack(side="left", padx=(0, 9))

    title_str = f"已更新至 {version}" if is_post_update else f"{version} 更新内容"
    tk.Label(
        hdr_top,
        text=title_str,
        bg=pal["surface"],
        fg=pal["ink"],
        font=(font_family, 12, "bold"),
        anchor="w",
    ).pack(side="left")

    if date_label:
        tk.Label(
            hdr_top,
            text=date_label,
            bg=pal["well"],
            fg=pal["text_secondary"],
            font=(font_family, 8),
            padx=7,
            pady=2,
        ).pack(side="right")

    sub_str = (
        "来看看这一版修了哪些大家反馈的问题与新改动～"
        if is_post_update
        else "以下为当前本地版本包含的主要修复与功能说明"
    )
    tk.Label(
        hdr,
        text=sub_str,
        bg=pal["surface"],
        fg=pal["muted"],
        font=(font_family, 9),
        anchor="w",
    ).pack(fill="x", pady=(6, 0))

    # ── 先锚定底栏（side="bottom"），避免 Text 默认高度把勾选框与按钮挤出窗外 ──
    footer_shell = tk.Frame(win, bg=pal["surface"])
    footer_shell.pack(side="bottom", fill="x")
    tk.Frame(footer_shell, bg=pal["divider"], height=1).pack(fill="x")
    footer = tk.Frame(footer_shell, bg=pal["surface"])
    footer.pack(fill="x", padx=18, pady=(10, 14))

    var_dont_show = tk.BooleanVar(value=not bool(show_after_update))

    def _on_toggle_dont_show() -> None:
        if on_change_show_after_update is not None:
            try:
                on_change_show_after_update(not bool(var_dont_show.get()))
            except Exception:
                pass

    chk = tk.Checkbutton(
        footer,
        text=" 以后更新不再自动弹出（随时可在「偏好与工具」里重新开启）",
        variable=var_dont_show,
        command=_on_toggle_dont_show,
        bg=pal["surface"],
        fg=pal["text_secondary"],
        selectcolor=pal["well"],
        activebackground=pal["surface"],
        activeforeground=pal["ink"],
        bd=0,
        highlightthickness=0,
        font=(font_family, 8),
        anchor="w",
        cursor="hand2",
    )
    chk.pack(fill="x", pady=(0, 10))

    btn_row = tk.Frame(footer, bg=pal["surface"])
    btn_row.pack(fill="x")

    def _close(_event=None) -> None:
        try:
            win.destroy()
        except Exception:
            pass

    if repo:
        import webbrowser

        rel_url = f"https://github.com/{repo}/releases/tag/{version}"
        btn_web = tk.Button(
            btn_row,
            text="查看完整发布页",
            command=lambda u=rel_url: webbrowser.open(u),
            bg=pal["secondary_btn"],
            fg=pal["ink"],
            activebackground=pal["secondary_btn_hover"],
            activeforeground=pal["ink"],
            relief="flat",
            bd=0,
            highlightbackground=pal["border"],
            highlightthickness=1,
            font=(font_family, 9),
            padx=12,
            pady=6,
            cursor="hand2",
        )
        btn_web.pack(side="left")
        btn_web.bind("<Enter>", lambda _e: btn_web.configure(bg=pal["secondary_btn_hover"]))
        btn_web.bind("<Leave>", lambda _e: btn_web.configure(bg=pal["secondary_btn"]))

    def _on_changelog_sponsor_click() -> None:
        if callable(on_open_sponsor):
            try:
                on_open_sponsor()
                return
            except Exception:
                pass
        try:
            import webbrowser

            webbrowser.open(SPONSOR_PAGE_URL_DEFAULT)
        except Exception:
            pass

    btn_sponsor = tk.Button(
        btn_row,
        text="☕ 请喝咖啡",
        command=_on_changelog_sponsor_click,
        bg=pal["surface"],
        fg=pal["muted"],
        activebackground=pal["gold_soft"],
        activeforeground=pal["gold_fg"],
        relief="flat",
        bd=0,
        highlightbackground=pal["divider"],
        highlightthickness=1,
        font=(font_family, 8),
        padx=10,
        pady=6,
        cursor="hand2",
    )
    btn_sponsor.pack(side="left", padx=(8 if repo else 0, 0))
    btn_sponsor.bind("<Enter>", lambda _e: btn_sponsor.configure(bg=pal["gold_soft"], fg=pal["gold_fg"]))
    btn_sponsor.bind("<Leave>", lambda _e: btn_sponsor.configure(bg=pal["surface"], fg=pal["muted"]))
    win._btn_sponsor = btn_sponsor  # type: ignore[attr-defined]
    win.bind(
        "<Destroy>",
        lambda ev, _w=win: setattr(_w, "_btn_sponsor", None) if getattr(ev, "widget", None) is _w else None,
        add="+",
    )

    btn_ok = tk.Button(
        btn_row,
        text="知道了",
        command=_close,
        bg=pal["blue"],
        fg="#FFFFFF",
        activebackground=pal["blue_deep"],
        activeforeground="#FFFFFF",
        relief="flat",
        bd=0,
        font=(font_family, 9, "bold"),
        padx=22,
        pady=6,
        cursor="hand2",
    )
    btn_ok.pack(side="right")
    btn_ok.bind("<Enter>", lambda _e: btn_ok.configure(bg=pal["blue_deep"]))
    btn_ok.bind("<Leave>", lambda _e: btn_ok.configure(bg=pal["blue"]))

    # ── 主体：漫画硬偏移阴影白卡 + 富文本更新日志 ──
    body_wrap = tk.Frame(win, bg=pal["bg"])
    body_wrap.pack(fill="both", expand=True, padx=18, pady=(14, 12))

    shadow = tk.Frame(body_wrap, bg=pal["border"])
    shadow.pack(fill="both", expand=True)
    card = tk.Frame(
        shadow,
        bg=pal["surface"],
        highlightbackground=pal["border"],
        highlightthickness=1,
    )
    card.pack(fill="both", expand=True, padx=(0, 3), pady=(0, 3))

    # 卡片顶缘细彩条
    tk.Frame(card, bg=pal["blue"], height=3).pack(fill="x")

    text_row = tk.Frame(card, bg=pal["surface"])
    text_row.pack(fill="both", expand=True, padx=(10, 4), pady=8)

    text_w = tk.Text(
        text_row,
        bg=pal["surface"],
        fg=pal["ink"],
        font=(font_family, 9),
        relief="flat",
        bd=0,
        highlightthickness=0,
        wrap="char",
        height=10,
        padx=6,
        pady=4,
        spacing1=2,
        spacing2=3,
        spacing3=5,
        cursor="arrow",
    )
    sb = tk.Scrollbar(
        text_row,
        orient="vertical",
        command=text_w.yview,
        bg=pal["well"],
        troughcolor=pal["bg"],
        activebackground=pal["blue"],
        width=10,
        relief="flat",
        bd=0,
    )
    text_w.configure(yscrollcommand=sb.set)
    sb.pack(side="right", fill="y", padx=(2, 2))
    text_w.pack(side="left", fill="both", expand=True)

    text_w.tag_configure("headline", font=(font_family, 10, "bold"), foreground=pal["blue_deep"], spacing1=2, spacing3=8)
    text_w.tag_configure("section", font=(font_family, 9, "bold"), foreground=pal["blue"], spacing1=8, spacing3=4)
    text_w.tag_configure("bullet_dot", font=(font_family, 8, "bold"), foreground=pal["primary"], lmargin1=2, lmargin2=18)
    text_w.tag_configure("bullet", font=(font_family, 9), foreground=pal["ink"], lmargin1=2, lmargin2=18, spacing3=6)
    text_w.tag_configure("body", font=(font_family, 9), foreground=pal["text_secondary"], spacing3=4)
    text_w.tag_configure("strong", font=(font_family, 9, "bold"), foreground=pal["ink"])
    text_w.tag_configure("code", font=(font_family, 8), background=pal["well"], foreground=pal["blue_deep"])
    text_w.tag_configure("muted", font=(font_family, 9), foreground=pal["muted"])
    text_w.tag_configure("spacer", font=(font_family, 4))

    _populate_changelog_text(text_w, notes, version=version)
    text_w.configure(state="disabled")

    win.protocol("WM_DELETE_WINDOW", _close)
    win.bind("<Escape>", _close)
    win.bind("<Return>", _close)
    if grab_modal:
        try:
            win.grab_set()
        except Exception:
            pass
    try:
        btn_ok.focus_set()
    except Exception:
        pass
    return win
