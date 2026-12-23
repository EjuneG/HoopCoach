#!/usr/bin/env python3
# -*- coding: utf-8 -*-
r"""
issue_reporter.py — 零 Token 安全反馈模块（支持 Cloudflare Worker 免登直投 + GitHub 预填 + 超级现场诊断包，纯标准库）

核心设计：
1. 客户端绝不内置任何 GitHub Personal Access Token；
   - 若 config/app_meta.json 配置了 `feedback_worker_url`，支持免登一键直投至自建 Cloudflare Worker，由服务端安全创建 GitHub Issue；
   - 若未配置或直连失败，自动无缝降级为「预填 GitHub New Issue 网页」或「复制群聊摘要 + 导出完整现场 zip」；
2. 严格脱敏本机用户名、家目录路径（Linux `/home/<user>`、macOS `/Users/<user>`、Windows `C:\Users\<user>`）
   以及任何形似 Token 的敏感片段，绝不打包个人账号池/本地路径配置；
3. 超级现场诊断包 `hoopcoach_diag_YYYYMMDD_HHMMSS.zip` 包含：
   - `diagnostic_env.json`（脱敏环境、窗口比例与 HUD 模式）
   - `state_snapshot.json`（脱敏实时内存状态：训次/哨子标记/实带器材/商店货架等）
   - `edu_log_compact.txt`（从本局开局起剥离 Unity/XLua 堆栈噪声后的整局精简关键协议日志）
   - `log_tail_sanitized.txt`（原始最新日志末尾 200 行脱敏片段）
   - `runtime_error_sanitized.log`（如有客户端运行异常日志）
   - `hud_config_sanitized.json`（仅开关与偏科，无本机路径）
   - `screenshot.png`（可选：勾选后截取当前游戏窗口画面）
"""

from __future__ import annotations

import ctypes
from datetime import datetime
import getpass
import io
import json
import os
import platform
import re
import subprocess
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
import zipfile
from typing import Callable, Optional

try:
    import tkinter as tk
    from tkinter import messagebox
except ImportError:
    tk = None
    messagebox = None

import platform_compat as pc

APP_META_FILE = os.path.join(pc.CONFIG_DIR, "app_meta.json")
MAX_GITHUB_ISSUE_URL_LEN = 7200

ISSUE_CATEGORIES = [
    ("bug", "🐛 Bug 反馈", "[Bug]", "bug"),
    ("badge_offset", "📐 角标位置偏移", "[角标偏移]", "bug,ui"),
    ("feature", "💡 功能改进建议", "[建议]", "enhancement"),
    ("crash", "🚨 程序异常自动上报", "[自动报错]", "bug,auto-report"),
]

_COMPACT_LOG_SKIP_PREFIXES = (
    "\t",
    "UnityEngine.",
    "XLua.",
    "P3Client.",
    "Animancer.",
    "DG.Tweening.",
    "System.",
)

_COMPACT_LOG_KEEP_KEYWORDS = (
    "[EDU_MODEL]",
    "[SCENARIO]",
    "[UIManager]OpenUIView",
    "[UIManager]CloseUIView",
    "[UIManager]HideUIView",
    "[UIManager]CloseAll",
    "[UIManager]BlockInput",
    "request_call:    education.",
    "dispatch:    education.",
    "dispatch:    card.sc_team_rank_reward",
    "dispatch:    pvp.cs_challenge_pvp",
    "new_rank =",
    "old_rank =",
    "experience_round =",
    "round_type =",
    "supactor_dict =",
    "supactor_borrow_info =",
    "card_id =",
    "cfg_id =",
    "trammel =",
    "edu_store_info =",
    "edu_item_id =",
    "edu_item_num =",
    "edu_item_price =",
    "edu_team_building_data =",
    "edu_team_building_state_data =",
    "team_building_refresh_",
    "is_special_team_building =",
    "is_continue =",
    "select_cnt =",
    "is_finish =",
    "refresh_cnt =",
    "edu_manager =",
    "ps =",
    "currency_list =",
)


def load_app_meta() -> dict:
    """读取 config/app_meta.json（版本号、公开 GitHub 仓库及可选反馈 Worker 地址）。"""
    meta = {
        "app_name": "HoopCoach",
        "version": "v0.11.0",
        "github_repo": "",
        "feedback_worker_url": "",
        "feedback_app_key": "",
    }
    if os.path.isfile(APP_META_FILE):
        try:
            with open(APP_META_FILE, "r", encoding="utf-8") as f:
                disk = json.load(f)
            if isinstance(disk, dict):
                for k in ("app_name", "version", "github_repo", "feedback_worker_url", "feedback_app_key"):
                    if k in disk and isinstance(disk[k], str):
                        meta[k] = disk[k].strip()
        except Exception:
            pass
    return meta


def sanitize_text(text: str) -> str:
    """严格脱敏路径中的用户名、家目录与敏感 Token 模式。"""
    if not text:
        return ""
    out = str(text)

    # 0. 优先脱敏程序安装目录（避免非 Users 盘符下的自定义路径如 E:\dev\HoopCoach 暴露）
    try:
        raw_base = str(getattr(pc, "BASE_DIR", "") or "").strip()
        if raw_base:
            if re.match(r"^[A-Za-z]:[\\/]", raw_base):
                base_dir = raw_base.rstrip("\\/")
            else:
                base_dir = os.path.abspath(raw_base).rstrip("\\/")
            if len(base_dir) >= 4 and base_dir not in ("/", "~", "\\"):
                base_variants = {base_dir, base_dir.replace("\\", "/"), base_dir.replace("/", "\\")}
                flags = re.IGNORECASE if (pc.IS_WINDOWS or re.match(r"^[A-Za-z]:[\\/]", base_dir)) else 0
                for bpath in sorted(base_variants, key=len, reverse=True):
                    if len(bpath) >= 4:
                        out = re.sub(re.escape(bpath), "<APP_DIR>", out, flags=flags)
    except Exception:
        pass

    # 1. 优先脱敏当前系统家目录绝对路径
    try:
        home_dir = os.path.expanduser("~")
        if home_dir and home_dir not in ("/", "~", "\\"):
            out = out.replace(home_dir, "<HOME>")
            out = out.replace(home_dir.replace("\\", "/"), "<HOME>")
    except Exception:
        pass

    # 2. 脱敏常见 OS 用户目录路径（兼容任意其他用户名，便于跨机测试）
    out = re.sub(r"(?i)([A-Z]:\\Users\\)([^\\/\r\n\"'<>]+)", r"\1<USER>", out)
    out = re.sub(r"(?i)([A-Z]:/Users/)([^\\/\r\n\"'<>]+)", r"\1<USER>", out)
    out = re.sub(r"(/home/)([^/\r\n\"'<>:\s]+)", r"\1<USER>", out)
    out = re.sub(r"(/Users/)([^/\r\n\"'<>:\s]+)", r"\1<USER>", out)

    # 3. 脱敏当前系统登录用户名（仅在非极短词时替换，避免误伤普通字符）
    candidates = set()
    for getter in (
        lambda: getpass.getuser(),
        lambda: os.environ.get("USERNAME", ""),
        lambda: os.environ.get("USER", ""),
    ):
        try:
            val = (getter() or "").strip()
            if len(val) >= 3 and val.lower() not in ("user", "admin", "root", "test", "coach"):
                candidates.add(val)
        except Exception:
            pass
    for uname in sorted(candidates, key=len, reverse=True):
        out = re.sub(rf"(?<=[\\/:=\s\"']){re.escape(uname)}(?=[\\/:=\s\"']|$)", "<USER>", out)

    # 4. 脱敏可能误入日志的凭据样式与云漫游口令 / 游戏账号 UID
    out = re.sub(r"\b(ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9_]{12,}\b", "<REDACTED_TOKEN>", out)
    out = re.sub(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b", "<REDACTED_TOKEN>", out)
    out = re.sub(r"\bsk-[A-Za-z0-9_\-]{16,}\b", "<REDACTED_KEY>", out)
    out = re.sub(r"(?i)(Bearer\s+)[A-Za-z0-9._\-]{16,}", r"\1<REDACTED>", out)
    out = re.sub(r"\bob_[A-Za-z0-9_.\-]{4,64}\b", "ob_<UID>", out)
    out = re.sub(
        r'(?i)("?(?:passphrase|account_uid_override|account_uid)"?\s*[:=]\s*["\']?)([^"\'\r\n,}]+)(["\']?)',
        r"\1<REDACTED_SECRET>\3",
        out,
    )

    # 5. 若本机存在 config/cloud_sync.json，精确脱敏其中配置的明文漫游口令与显式 UID
    try:
        cs_path = os.path.join(pc.CONFIG_DIR, "cloud_sync.json")
        if os.path.isfile(cs_path):
            with open(cs_path, "r", encoding="utf-8") as cf:
                cs_cfg = json.load(cf)
            if isinstance(cs_cfg, dict):
                raw_pass = str(cs_cfg.get("passphrase") or "").strip()
                if len(raw_pass) >= 3:
                    out = out.replace(raw_pass, "<REDACTED_PASSPHRASE>")
                raw_uid = str(cs_cfg.get("account_uid_override") or "").strip()
                if len(raw_uid) >= 4:
                    out = out.replace(f"ob_{raw_uid}", "ob_<UID>")
                    out = out.replace(raw_uid, "<REDACTED_UID>")
    except Exception:
        pass
    return out


def sanitize_recursive(obj):
    if isinstance(obj, str):
        return sanitize_text(obj)
    if isinstance(obj, dict):
        return {str(k): sanitize_recursive(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [sanitize_recursive(v) for v in obj]
    if isinstance(obj, set):
        return sorted(sanitize_recursive(list(obj)), key=lambda x: str(x))
    return obj


_sanitize_recursive = sanitize_recursive


def _detect_screen_and_dpi() -> tuple[str, float]:
    """探测屏幕分辨率与 DPI 缩放比例（纯只读）。"""
    dpi_scale = 1.0
    res_str = "未知"
    if pc.IS_WINDOWS:
        try:
            user32 = ctypes.windll.user32
            sw = int(user32.GetSystemMetrics(0))
            sh = int(user32.GetSystemMetrics(1))
            if sw > 0 and sh > 0:
                res_str = f"{sw}x{sh}"
            if hasattr(user32, "GetDpiForSystem"):
                dpi = int(user32.GetDpiForSystem() or 96)
                dpi_scale = round(dpi / 96.0, 2)
        except Exception:
            pass
    elif tk is not None:
        try:
            root = getattr(tk, "_default_root", None)
            if root is not None:
                res_str = f"{root.winfo_screenwidth()}x{root.winfo_screenheight()}"
                dpi_scale = round(float(root.winfo_fpixels("1i")) / 96.0, 2)
        except Exception:
            pass
    return res_str, dpi_scale


def build_state_snapshot(state: Optional[dict], extra: Optional[dict] = None) -> dict:
    """提取脱敏后的实时育成内存状态快照，帮助快速定位状态机/事件/器材/商店类 Bug。"""
    if not isinstance(state, dict):
        return {}
    snap = {
        "round": int(state.get("round") or 0),
        "exp_round": int(state.get("exp_round") or 0),
        "round_type": int(state.get("round_type") or 1),
        "edu_state_id": int(state.get("edu_state_id") or 0),
        "ps": int(state.get("ps") or 0),
        "ps_max": int(state.get("ps_max") or 130),
        "gold": int(state.get("gold") or 0),
        "main_char_id": state.get("main_char_id"),
        "pre_edu_char_id": state.get("pre_edu_char_id"),
        "teammate_char_ids": list(state.get("teammate_char_ids") or []),
        "supactor_cfg_ids": sorted({int(v) for v in (state.get("supactor_card_to_cfg") or {}).values() if v}),
        "supactor_trammel": {str(k): int(v) for k, v in (state.get("supactor_trammel") or {}).items()},
        "whistle_awake_level": state.get("whistle_awake_level"),
        "whistle_break_level": state.get("whistle_break_level"),
        "fired_70": bool(state.get("fired_70", False)),
        "fired_71": bool(state.get("fired_71", False)),
        "mgr_energy": int(state.get("mgr_energy") or 0),
        "mgr_explosive": int(state.get("mgr_explosive") or 0),
        "focus_levels": {str(k): int(v) for k, v in (state.get("focus_levels") or {}).items()},
        "train_counts": {str(k): int(v) for k, v in (state.get("train_counts") or {}).items()},
        "store_open": bool(state.get("store_open", False)),
        "store_items": [
            {"id": int(it.get("id") or 0), "price": int(it.get("price") or 0), "num": int(it.get("num") or 0)}
            for it in (state.get("store_items") or [])
            if isinstance(it, dict)
        ],
        "active_states": sorted(int(x) for x in (state.get("active_states") or []) if str(x).isdigit()),
        "cur_story": list(state["cur_story"]) if state.get("cur_story") else None,
        "in_story_choice": bool(state.get("in_story_choice", False)),
        "weekend_map_open": bool(state.get("weekend_map_open", False)),
        "weekday_outing": bool(state.get("weekday_outing", False)),
        "travel_sub_scene": str(state.get("travel_sub_scene") or ""),
        "gasha_is_continue": bool(state.get("gasha_is_continue", False)),
        "gasha_pool_stale": bool(state.get("gasha_pool_stale", False)),
        "gasha_select_cnt": int(state.get("gasha_select_cnt") or 0),
        "gasha_dirty_slots": sorted(int(x) for x in (state.get("gasha_dirty_slots") or ()) if str(x).isdigit()),
        "gasha_last_ocr_diag": dict(state["_gasha_last_ocr_diag"]) if isinstance(state.get("_gasha_last_ocr_diag"), dict) else None,
        "gasha_refresh_cnt": int(state.get("gasha_refresh_cnt") or 0),
        "gasha_refresh_price": int(state.get("gasha_refresh_price") or 0),
        "gasha_refreshed_in_session": bool(state.get("gasha_refreshed_in_session", False)),
        "ycjm_scene": str(state.get("ycjm_scene") or ""),
        "active_ui_views": sorted(str(v) for v in (state.get("active_ui_views") or [])),
    }
    if isinstance(extra, dict):
        snap.update(extra)
    return _sanitize_recursive(snap)


def collect_diagnostic_info(app_context: Optional[dict] = None) -> dict:
    """采集脱敏运行环境、窗口比例、HUD 配置与场景状态信息。"""
    meta = load_app_meta()
    ctx = dict(app_context or {})
    screen_res, dpi_scale = _detect_screen_and_dpi()
    if ctx.get("screen_resolution"):
        screen_res = str(ctx["screen_resolution"])
    if ctx.get("dpi_scale"):
        dpi_scale = float(ctx["dpi_scale"])

    try:
        from win_diegetic_hud import PIL_AVAILABLE
    except Exception:
        PIL_AVAILABLE = False

    cloud_sync_diag: Optional[dict] = None
    try:
        import cloud_sync

        cloud_sync_diag = cloud_sync.get_sanitized_cloud_sync_config()
    except Exception:
        cloud_sync_diag = None

    diag = {
        "app_name": meta["app_name"],
        "version": meta["version"],
        "frozen_exe": pc.IS_FROZEN,
        "os": f"{platform.system()} {platform.release()} ({platform.machine()})",
        "python": platform.python_version(),
        "pil_available": bool(ctx.get("pil_available", PIL_AVAILABLE)),
        "screen_resolution": screen_res,
        "dpi_scale": dpi_scale,
        "game_client_size": ctx.get("game_client_size") or "未检测到游戏窗口",
        "game_aspect_ratio": ctx.get("game_aspect_ratio"),
        "content_box_size": ctx.get("content_box_size"),
        "hud_mode": ctx.get("hud_mode") or "unknown",
        "follow_game_focus": ctx.get("follow_game_focus"),
        "strategy": ctx.get("strategy") or "training_flow",
        "focus_stat": ctx.get("focus_stat"),
        "focus_bonus": ctx.get("focus_bonus"),
        "active_view_mode": ctx.get("active_view_mode") or "unknown",
        "round": ctx.get("round", 0),
        "exp_round": ctx.get("exp_round", 0),
        "round_type": ctx.get("round_type", 1),
        "cloud_sync": cloud_sync_diag,
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    return _sanitize_recursive(diag)


def _read_sanitized_log_tail(log_path: str, max_lines: int = 200) -> str:
    if not log_path or not os.path.isfile(log_path):
        return ""
    try:
        fsize = os.path.getsize(log_path)
        read_bytes = min(fsize, 256 * 1024)
        with open(log_path, "rb") as f:
            if fsize > read_bytes:
                f.seek(fsize - read_bytes)
            raw = f.read().decode("utf-8", errors="ignore")
        lines = raw.splitlines()[-max_lines:]
        cleaned = [sanitize_text(ln) for ln in lines]
        return "\n".join(cleaned) + ("\n" if cleaned else "")
    except Exception as e:
        return f"# 读取日志片段失败: {sanitize_text(str(e))}\n"


def extract_compact_run_log(log_path: str, max_chars: int = 24000) -> str:
    """
    从最新游戏日志的最后一次开局锚点 (education.cs_start_education) 起，
    剥离 Unity/XLua 堆栈与心跳噪声，浓缩为高密度脱敏协议日志（几十 MB -> 10~24 KB）。
    """
    if not log_path or not os.path.isfile(log_path):
        return ""
    try:
        fsize = os.path.getsize(log_path)
        # 反向查找最后一次 cs_start_education（最多向前扫 6 MB，避免大日志卡顿）
        scan_bytes = min(fsize, 6 * 1024 * 1024)
        anchor = b"request_call:    education.cs_start_education"
        with open(log_path, "rb") as f:
            start_pos = fsize - scan_bytes
            f.seek(start_pos)
            chunk = f.read(scan_bytes)
        idx = chunk.rfind(anchor)
        if idx != -1:
            line_start = chunk.rfind(b"\n", 0, idx)
            sub_bytes = chunk[line_start + 1 if line_start != -1 else idx :]
        else:
            # 无开局锚点时取尾部最多 512 KB
            sub_bytes = chunk[-512 * 1024 :]

        text = sub_bytes.decode("utf-8", errors="ignore")
        kept: list[str] = []
        in_compact_block = False
        block_lines = 0
        for raw_ln in text.splitlines():
            if not raw_ln or raw_ln.startswith(_COMPACT_LOG_SKIP_PREFIXES) or "cs_heartbeat" in raw_ln:
                continue
            s = raw_ln.strip()
            if not s:
                continue
            if any(
                hdr in s
                for hdr in (
                    "dispatch:    education.sc_education_result",
                    "dispatch:    card.sc_team_rank_reward",
                    "dispatch:    pvp.cs_challenge_pvp",
                )
            ):
                in_compact_block = True
                block_lines = 0
                kept.append(sanitize_text(s[:220]))
                continue
            if in_compact_block:
                block_lines += 1
                kept.append("  " + sanitize_text(s[:200]))
                if s == "}" or block_lines >= 20:
                    in_compact_block = False
                continue
            if any(kw in s for kw in _COMPACT_LOG_KEEP_KEYWORDS):
                kept.append(sanitize_text(s[:240]))

        if not kept:
            return _read_sanitized_log_tail(log_path, max_lines=120)[:max_chars]

        joined = "\n".join(kept)
        if len(joined) > max_chars:
            # 保留开局前 25%（选人/器材/笔记）+ 最新 75%（故障发生现场）
            head_len = max(1500, int(max_chars * 0.25))
            tail_len = max(2000, max_chars - head_len - 80)
            joined = (
                joined[:head_len]
                + f"\n... [中间省略 {len(joined) - head_len - tail_len} 字符] ...\n"
                + joined[-tail_len:]
            )
        return joined + "\n"
    except Exception as e:
        return f"# 提取精简日志失败: {sanitize_text(str(e))}\n"


def read_sanitized_runtime_error_log(error_log_path: str = "", max_chars: int = 5000) -> str:
    path = error_log_path or os.path.join(pc.BASE_DIR, "runtime_error.log")
    if not path or not os.path.isfile(path):
        return ""
    try:
        fsize = os.path.getsize(path)
        read_bytes = min(fsize, 32 * 1024)
        with open(path, "rb") as f:
            if fsize > read_bytes:
                f.seek(fsize - read_bytes)
            raw = f.read().decode("utf-8", errors="ignore")
        clean = sanitize_text(raw).strip()
        if len(clean) > max_chars:
            clean = "...(truncated)\n" + clean[-max_chars:]
        return clean + ("\n" if clean else "")
    except Exception:
        return ""


_read_sanitized_runtime_error_log = read_sanitized_runtime_error_log


def capture_window_screenshot_png(game_rect: Optional[tuple[int, int, int, int]] = None) -> bytes:
    """尽力截取游戏窗口画面（PNG 字节），缺失 Pillow/ImageGrab 或无头环境下静默返回空字节。"""
    if not game_rect or len(game_rect) != 4:
        return b""
    try:
        x, y, w, h = [int(v) for v in game_rect]
        if w < 100 or h < 100:
            return b""
        from PIL import ImageGrab

        img = ImageGrab.grab(bbox=(x, y, x + w, y + h), all_screens=True)
        # 若分辨率过高，等比压到宽 <= 1280 保持 zip 轻量
        if img.width > 1280:
            nh = max(1, int(round(img.height * (1280.0 / img.width))))
            img = img.resize((1280, nh))
        buf = io.BytesIO()
        img.save(buf, format="PNG", optimize=True)
        return buf.getvalue()
    except Exception:
        return b""


def export_diagnostic_zip(
    diag_info: dict,
    log_path: str = "",
    out_dir: str = "",
    hud_config: Optional[dict] = None,
    *,
    state_snapshot: Optional[dict] = None,
    runtime_error_path: str = "",
    include_screenshot: bool = False,
    game_rect: Optional[tuple[int, int, int, int]] = None,
) -> str:
    """
    一键导出超级脱敏诊断 zip 包：
    - diagnostic_env.json（脱敏环境与窗口信息）
    - state_snapshot.json（脱敏实时内存状态快照，如有）
    - edu_log_compact.txt（本局剥离堆栈后的精简关键日志，如有）
    - log_tail_sanitized.txt（最新日志末尾 200 行脱敏片段，如有）
    - runtime_error_sanitized.log（客户端运行异常日志，如有）
    - hud_config_sanitized.json（仅开关与偏科，无本机路径）
    - screenshot.png（可选：当前游戏窗口截图）
    """
    target_dir = out_dir
    if not target_dir:
        desktop = os.path.join(os.path.expanduser("~"), "Desktop")
        target_dir = desktop if os.path.isdir(desktop) else pc.BASE_DIR
    os.makedirs(target_dir, exist_ok=True)

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    zip_path = os.path.join(target_dir, f"hoopcoach_diag_{ts}.zip")

    safe_diag = _sanitize_recursive(diag_info or {})
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "diagnostic_env.json",
            json.dumps(safe_diag, indent=2, ensure_ascii=False) + "\n",
        )
        if isinstance(state_snapshot, dict) and state_snapshot:
            zf.writestr(
                "state_snapshot.json",
                json.dumps(_sanitize_recursive(state_snapshot), indent=2, ensure_ascii=False) + "\n",
            )
        if isinstance(hud_config, dict):
            safe_cfg = {
                "diegetic_mode": bool(hud_config.get("diegetic_mode", True)),
                "recommendations": dict(hud_config.get("recommendations") or {}),
                "focus": dict(hud_config.get("focus") or {}),
            }
            zf.writestr(
                "hud_config_sanitized.json",
                json.dumps(_sanitize_recursive(safe_cfg), indent=2, ensure_ascii=False) + "\n",
            )
        compact_txt = extract_compact_run_log(log_path, max_chars=28000)
        if compact_txt:
            zf.writestr("edu_log_compact.txt", compact_txt)
        tail_txt = _read_sanitized_log_tail(log_path, max_lines=200)
        if tail_txt:
            zf.writestr("log_tail_sanitized.txt", tail_txt)
        err_txt = _read_sanitized_runtime_error_log(runtime_error_path, max_chars=8000)
        if err_txt:
            zf.writestr("runtime_error_sanitized.log", err_txt)
        if include_screenshot and game_rect:
            png_bytes = capture_window_screenshot_png(game_rect)
            if png_bytes:
                zf.writestr("screenshot.png", png_bytes)

    return zip_path


def _format_env_lines(diag_info: Optional[dict]) -> str:
    if not diag_info:
        return ""
    safe_d = _sanitize_recursive(diag_info)
    lines = [
        f"- **版本**: `{safe_d.get('version', 'unknown')}` (exe={safe_d.get('frozen_exe')})",
        f"- **系统**: `{safe_d.get('os', 'unknown')}` / Python `{safe_d.get('python', '')}`",
        f"- **屏幕 / DPI**: `{safe_d.get('screen_resolution', '未知')}` @ `{safe_d.get('dpi_scale', 1.0)}x`",
        f"- **游戏客户区**: `{safe_d.get('game_client_size', '未知')}` (比例 `{safe_d.get('game_aspect_ratio')}`, 16:9内容盒 `{safe_d.get('content_box_size')}`)",
        f"- **HUD 状态**: `{safe_d.get('hud_mode', 'unknown')}` | Pillow=`{safe_d.get('pil_available')}` | 焦点跟随=`{safe_d.get('follow_game_focus')}`",
        f"- **策略与场景**: 流派=`{safe_d.get('strategy')}` | 偏科=`{safe_d.get('focus_stat')}`×`{safe_d.get('focus_bonus')}` | 场景=`{safe_d.get('active_view_mode')}` (第{safe_d.get('round')}训 / R{safe_d.get('exp_round')})",
    ]
    return "\n".join(lines)


def build_issue_markdown(
    category_key: str,
    title: str,
    description: str,
    diag_info: Optional[dict] = None,
    *,
    include_diag: bool = True,
    zip_filename: str = "",
    reporter_note: str = "",
) -> str:
    """生成结构清晰的 GitHub Issue Markdown 正文（已自动脱敏）。"""
    cat_label = next((lbl for k, lbl, _pfx, _lb in ISSUE_CATEGORIES if k == category_key), "🐛 Bug 反馈")
    clean_desc = sanitize_text((description or "").strip()) or "（请在此补充问题描述与复现步骤）"
    clean_note = sanitize_text((reporter_note or "").strip())

    sections = [
        f"### 反馈类型\n{cat_label}",
        f"### 问题描述 / 建议内容\n{clean_desc}",
    ]
    if clean_note:
        sections.append(f"### 联系方式 / 昵称\n{clean_note}")
    if include_diag and diag_info:
        sections.append("### 自动采集的脱敏环境信息\n" + _format_env_lines(diag_info))

    if zip_filename:
        sections.append(
            f"### 诊断包附件（可选）\n已本地导出脱敏诊断包 `{sanitize_text(os.path.basename(zip_filename))}`，可直接拖拽到此处上传。"
        )
    else:
        sections.append("### 截图 / 附件（可选）\n如有画面偏移或报错，可直接粘贴截图或拖入诊断包。")

    return "\n\n".join(sections) + "\n"


def build_auto_error_payload(
    context: str,
    exc_or_detail: object,
    *,
    traceback_text: str = "",
) -> dict:
    """将运行期或启动期异常构造为严格脱敏的自动报错预填包（title / description / category）。"""
    clean_ctx = sanitize_text(str(context or "未知阶段")).strip() or "未知阶段"
    if isinstance(exc_or_detail, BaseException):
        exc_type = type(exc_or_detail).__name__
        exc_msg = sanitize_text(str(exc_or_detail)).strip()
    else:
        exc_type = "Error"
        exc_msg = sanitize_text(str(exc_or_detail or "")).strip()

    first_line = (exc_msg.splitlines()[0] if exc_msg else "").strip()[:90]
    title = sanitize_text(f"{clean_ctx}异常 ({exc_type}{(': ' + first_line) if first_line else ''})")[:115]

    desc_parts = [
        f"自动捕获到运行异常，触发环节：**{clean_ctx}**",
        f"- 异常类型：`{exc_type}`",
    ]
    if exc_msg:
        desc_parts.append(f"- 异常信息：`{exc_msg[:400]}`")
    clean_tb = sanitize_text((traceback_text or "").strip())
    if clean_tb:
        if len(clean_tb) > 2200:
            clean_tb = "...(truncated)\n" + clean_tb[-2200:]
        desc_parts.append(f"\n脱敏堆栈摘要：\n```text\n{clean_tb}\n```")
    desc_parts.append("\n（如需补充你当时正在进行的操作，可直接写在这里）")

    return {
        "category": "crash",
        "context": clean_ctx,
        "exc_type": exc_type,
        "title": title,
        "description": sanitize_text("\n".join(desc_parts)),
    }


def build_chat_summary(
    category_key: str,
    title: str,
    description: str,
    diag_info: Optional[dict] = None,
    zip_filename: str = "",
) -> str:
    """生成适合粘贴分享或附带到 Issue 的精简脱敏诊断摘要。"""
    prefix = next((pfx for k, _lbl, pfx, _lb in ISSUE_CATEGORIES if k == category_key), "[Bug]")
    safe_d = _sanitize_recursive(diag_info or {})
    clean_title = sanitize_text((title or "").strip()) or "未填标题"
    clean_desc = sanitize_text((description or "").strip()) or "（见截图/诊断包）"
    lines = [
        f"{prefix} {clean_title}",
        f"版本：{safe_d.get('version', 'unknown')} | 系统：{safe_d.get('os', '')} | 场景：{safe_d.get('active_view_mode', 'unknown')} (第{safe_d.get('round', 0)}训/R{safe_d.get('exp_round', 0)})",
        f"说明：{clean_desc}",
    ]
    if zip_filename:
        lines.append(f"现场诊断包：{sanitize_text(os.path.basename(zip_filename))}（可一并附带至 GitHub Issue）")
    return "\n".join(lines)


def submit_feedback_via_worker(
    worker_url: str,
    category_key: str,
    title: str,
    description: str,
    diag_info: Optional[dict] = None,
    *,
    include_diag: bool = True,
    state_snapshot: Optional[dict] = None,
    log_path: str = "",
    runtime_error_path: str = "",
    reporter_note: str = "",
    app_key: str = "",
    timeout: float = 15.0,
) -> tuple[bool, dict]:
    """
    通过自建 Cloudflare Worker 免登一键提交结构化脱敏反馈至 GitHub Issue。
    返回 `(ok, result_dict)`：
    - 成功：`ok=True`, `result_dict={"issue_number": ..., "issue_url": ...}`
    - 失败：`ok=False`, `result_dict={"error": ...}`
    """
    base = (worker_url or "").strip().rstrip("/")
    if not base or not base.startswith(("https://", "http://")):
        return False, {"error": "尚未配置合法的反馈中转地址"}

    endpoint = base if base.endswith("/api/feedback") else f"{base}/api/feedback"
    clean_title = sanitize_text((title or "").strip())
    if not clean_title:
        return False, {"error": "请先填写简短标题"}

    payload: dict = {
        "category": category_key,
        "title": clean_title,
        "description": sanitize_text((description or "").strip()),
        "reporter_note": sanitize_text((reporter_note or "").strip()),
    }
    if include_diag:
        payload["env_markdown"] = _format_env_lines(diag_info)
        if isinstance(state_snapshot, dict) and state_snapshot:
            payload["state_snapshot"] = json.dumps(_sanitize_recursive(state_snapshot), indent=2, ensure_ascii=False)
        compact_log = extract_compact_run_log(log_path, max_chars=24000)
        if compact_log:
            payload["compact_log"] = compact_log
        err_txt = _read_sanitized_runtime_error_log(runtime_error_path, max_chars=5000)
        if err_txt:
            payload["runtime_error"] = err_txt

    raw_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {
        "Content-Type": "application/json; charset=utf-8",
        "User-Agent": f"HoopCoach/{(diag_info or {}).get('version', 'dev')}",
    }
    if app_key:
        headers["X-App-Key"] = app_key.strip()

    req = urllib.request.Request(endpoint, data=raw_bytes, headers=headers, method="POST")
    try:
        with pc.open_url_resilient(
            req,
            timeout=timeout,
            max_attempts=3,
            connect_timeout=4.5,
            retry_on_read_timeout=False,
        ) as resp:
            body_txt = resp.read().decode("utf-8", errors="ignore")
            data = json.loads(body_txt) if body_txt else {}
            if isinstance(data, dict) and data.get("ok"):
                return True, data
            return False, {"error": (data.get("error") if isinstance(data, dict) else "未知响应") or "提交失败"}
    except urllib.error.HTTPError as e:
        try:
            err_raw = e.read().decode("utf-8", errors="ignore")
            err_json = json.loads(err_raw) if err_raw else {}
            msg = err_json.get("error") if isinstance(err_json, dict) else err_raw[:160]
        except Exception:
            msg = str(e)
        return False, {"error": f"HTTP {e.code}: {msg}"}
    except Exception as e:
        return False, {"error": f"网络请求失败: {sanitize_text(str(e))}"}


def build_github_issue_url(
    github_repo: str,
    category_key: str,
    title: str,
    body_md: str,
    max_url_len: int = MAX_GITHUB_ISSUE_URL_LEN,
) -> tuple[str, bool]:
    """
    构造 GitHub New Issue 预填 URL。
    返回 `(url, was_truncated)`；若 `github_repo` 非合法 `owner/repo` 格式，返回 `("", False)`。
    """
    repo = (github_repo or "").strip().strip("/")
    if not re.match(r"^[A-Za-z0-9_.\-]+/[A-Za-z0-9_.\-]+$", repo):
        return "", False

    prefix, labels = next(
        ((pfx, lb) for k, _lbl, pfx, lb in ISSUE_CATEGORIES if k == category_key),
        ("[Bug]", "bug"),
    )
    clean_title = sanitize_text((title or "").strip())
    if not clean_title:
        clean_title = f"{prefix} 请填写简短标题"
    elif not clean_title.startswith("["):
        clean_title = f"{prefix} {clean_title}"

    clean_body = sanitize_text(body_md or "")
    base_url = f"https://github.com/{repo}/issues/new"

    def _encode(b: str) -> str:
        params = {
            "title": clean_title,
            "body": b,
            "labels": labels,
        }
        return f"{base_url}?{urllib.parse.urlencode(params)}"

    full_url = _encode(clean_body)
    if len(full_url) <= max_url_len:
        return full_url, False

    notice = "\n\n> ⚠️ 反馈正文较长，已完整复制到剪贴板，请直接全选本框并按 Ctrl+V 粘贴完整内容。\n"
    lo, hi = 0, len(clean_body)
    best_url = _encode(notice.strip())
    while lo <= hi:
        mid = (lo + hi) // 2
        cand = _encode(clean_body[:mid] + notice)
        if len(cand) <= max_url_len:
            best_url = cand
            lo = mid + 1
        else:
            hi = mid - 1
    return best_url, True


def reveal_file_in_explorer(file_path: str) -> None:
    """在系统文件管理器中打开/选中导出的诊断 zip 所在文件夹。"""
    if not file_path:
        return
    try:
        if pc.IS_WINDOWS:
            subprocess.Popen(["explorer", "/select,", os.path.normpath(file_path)])
        elif sys.platform == "darwin":
            subprocess.Popen(["open", "-R", file_path])
        else:
            subprocess.Popen(["xdg-open", os.path.dirname(os.path.abspath(file_path))])
    except Exception:
        pass


def compute_feedback_dialog_geometry(
    dpi_scale: float,
    avail_w: int,
    avail_h: int,
    *,
    has_auto_banner: bool = False,
) -> tuple[int, int, int, int]:
    """
    按当前 DPI 缩放比与屏幕可用工作区计算反馈弹窗的 `(init_w, init_h, min_w, min_h)`：
    - 1.0x 下保持 580x680（自动报错横幅 580x730）的清爽尺寸；
    - 1.5x/2.0x 高 DPI 下同步放大物理像素尺寸，同时严格限幅在屏幕可用工作区内，
      避免按钮栏在 4K 150% 或 1080p 150% 屏幕上被裁切。
    """
    dpi = max(1.0, min(3.0, float(dpi_scale or 1.0)))
    aw = max(480, int(avail_w or 1280))
    ah = max(480, int(avail_h or 800))

    scale_w = 1.0 + (dpi - 1.0) * 0.62
    scale_h = 1.0 + (dpi - 1.0) * 0.72

    base_w = 580
    base_h = 735 if has_auto_banner else 685
    max_w = max(460, aw - 40)
    max_h = max(460, ah - 48)

    init_w = min(int(round(base_w * scale_w)), max_w)
    init_h = min(int(round(base_h * scale_h)), max_h)
    min_w = min(int(round(500 * scale_w)), init_w)
    min_h = min(int(round(460 * scale_h)), init_h)
    return init_w, init_h, min_w, min_h


def _detect_tk_dpi_and_work_area(win) -> tuple[float, int, int]:
    """读取当前 Tk 缩放比与除去任务栏后的屏幕可用工作区宽高（物理像素）。"""
    dpi_scale = 1.0
    try:
        tk_scaling = float(win.tk.call("tk", "scaling") or (96.0 / 72.0))
        dpi_scale = max(1.0, min(3.0, tk_scaling / (96.0 / 72.0)))
    except Exception:
        dpi_scale = 1.0

    avail_w = 1440
    avail_h = 900
    try:
        avail_w = int(win.winfo_screenwidth() or 1440)
        avail_h = int(win.winfo_screenheight() or 900)
    except Exception:
        pass

    if pc.IS_WINDOWS:
        try:
            class _WinRect(ctypes.Structure):
                _fields_ = [
                    ("left", ctypes.c_long),
                    ("top", ctypes.c_long),
                    ("right", ctypes.c_long),
                    ("bottom", ctypes.c_long),
                ]

            rect = _WinRect()
            if ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(rect), 0):
                rw = int(rect.right - rect.left)
                rh = int(rect.bottom - rect.top)
                if rw >= 480 and rh >= 420:
                    avail_w, avail_h = rw, rh
        except Exception:
            pass
    return dpi_scale, avail_w, avail_h


def open_feedback_dialog(
    parent,
    get_context_fn: Optional[Callable[[], dict]] = None,
    *,
    initial_category: str = "bug",
    initial_title: str = "",
    initial_description: str = "",
    initial_reporter_note: str = "",
    auto_error_banner: str = "",
    show_mute_session_cb: Optional[Callable[[bool], None]] = None,
):
    """打开「反馈 Bug / 提建议 / 自动报错」快捷弹窗（亮色校园篮球番主题，高 DPI 自适应 + 底栏常驻 + 按需滚动）。"""
    if tk is None:
        raise RuntimeError("当前环境缺少 tkinter")

    meta = load_app_meta()
    ctx = get_context_fn() if callable(get_context_fn) else {}
    diag_info = collect_diagnostic_info(ctx)
    log_path = str(ctx.get("log_path") or "")
    hud_config = ctx.get("hud_config") if isinstance(ctx.get("hud_config"), dict) else None
    state_snapshot = ctx.get("state_snapshot") if isinstance(ctx.get("state_snapshot"), dict) else None
    game_rect = ctx.get("game_rect") if isinstance(ctx.get("game_rect"), (list, tuple)) else None
    runtime_error_path = str(ctx.get("runtime_error_path") or "")
    worker_url = str(meta.get("feedback_worker_url") or "").strip()
    app_key = str(meta.get("feedback_app_key") or "").strip()

    C_BG = "#F5F8FF"
    C_CARD = "#FFFFFF"
    C_WELL = "#EAF1FF"
    C_WELL_HOVER = "#DCE7FF"
    C_BORDER = "#1D2F55"
    C_INPUT_BORDER = "#B9CCF0"
    C_DIVIDER = "#DCE6FA"
    C_INK = "#101B33"
    C_MUTED = "#435370"
    C_BLUE = "#1B5BFF"
    C_BLUE_DARK = "#1139A6"
    C_ORANGE = "#FF5126"
    C_ORANGE_DARK = "#E03A12"
    C_GOLD = "#FFB703"
    C_ERR_BG = "#FFF0F3"
    C_ERR_BORDER = "#E11D48"
    C_ERR_FG = "#9F1239"
    font_family = "Microsoft YaHei UI" if pc.IS_WINDOWS else "Noto Sans CJK SC"

    valid_cats = {k for k, *_ in ISSUE_CATEGORIES}
    init_cat = initial_category if initial_category in valid_cats else "bug"

    dlg = tk.Toplevel(parent)
    dlg.title("程序异常一键上报 — HoopCoach" if auto_error_banner else "反馈 Bug / 提改进建议 — HoopCoach")
    dpi_scale, avail_w, avail_h = _detect_tk_dpi_and_work_area(dlg)
    init_w, init_h, min_w, min_h = compute_feedback_dialog_geometry(
        dpi_scale,
        avail_w,
        avail_h,
        has_auto_banner=bool(auto_error_banner),
    )
    pos_x = max(16, (avail_w - init_w) // 2)
    pos_y = max(16, (avail_h - init_h) // 2)
    dlg.geometry(f"{init_w}x{init_h}+{pos_x}+{pos_y}")
    dlg.minsize(min_w, min_h)
    dlg.configure(bg=C_BG)
    dlg.transient(parent)
    try:
        dlg.grab_set()
    except Exception:
        pass

    var_cat = tk.StringVar(value=init_cat)
    var_title = tk.StringVar(value=sanitize_text(initial_title or ""))
    var_reporter_note = tk.StringVar(value=sanitize_text(initial_reporter_note or ""))
    var_include_diag = tk.BooleanVar(value=True)
    var_include_shot = tk.BooleanVar(value=bool(game_rect))
    var_mute_session = tk.BooleanVar(value=False)
    var_status = tk.StringVar(
        value=(
            "已启用免登直投 · 提交时自动附带脱敏环境、状态快照与本局精简日志"
            if worker_url
            else (
                f"目标仓库：{meta['github_repo']} · 零 Token 预填跳转，或一键导出完整现场诊断包"
                if meta.get("github_repo")
                else "可一键导出完整脱敏诊断包或复制精简诊断摘要提交给开发者"
            )
        )
    )
    exported_zip = [""]
    submitting = [False]
    wrap_targets: list[tuple[object, int]] = []

    # 0. 顶部 3 色校园运动彩带（与主控制台 / 更新日志完全一致）
    ribbon = tk.Frame(dlg, bg=C_BLUE, height=4)
    ribbon.pack(side="top", fill="x")
    ribbon.pack_propagate(False)
    tk.Frame(ribbon, bg=C_BLUE).place(relx=0.0, rely=0.0, relwidth=0.52, relheight=1.0)
    tk.Frame(ribbon, bg=C_ORANGE).place(relx=0.52, rely=0.0, relwidth=0.30, relheight=1.0)
    tk.Frame(ribbon, bg=C_GOLD).place(relx=0.82, rely=0.0, relwidth=0.18, relheight=1.0)

    # 1. 白底顶栏 + 2px 墨蓝底线（固定在顶部）
    hdr_shell = tk.Frame(dlg, bg=C_CARD)
    hdr_shell.pack(side="top", fill="x")
    hdr = tk.Frame(hdr_shell, bg=C_CARD)
    hdr.pack(fill="x", padx=16, pady=(12, 10))
    tk.Frame(hdr_shell, bg=C_INK, height=2).pack(fill="x")

    tk.Label(
        hdr,
        text="异常上报" if auto_error_banner else "FEEDBACK",
        bg=C_ERR_BORDER if auto_error_banner else C_GOLD,
        fg="#FFFFFF" if auto_error_banner else C_INK,
        font=(font_family, 8, "bold"),
        padx=7,
        pady=2,
        highlightbackground=C_INK,
        highlightthickness=1,
    ).pack(side="left", padx=(0, 8))
    tk.Label(
        hdr,
        text="程序异常一键上报" if auto_error_banner else "反馈 Bug / 提改进建议",
        bg=C_CARD,
        fg=C_ERR_FG if auto_error_banner else C_INK,
        font=(font_family, 12, "bold"),
    ).pack(side="left")
    badge_txt = f"{meta['version']} · 免登直投" if worker_url else f"{meta['version']} · 自动脱敏"
    tk.Label(
        hdr,
        text=badge_txt,
        bg=C_WELL,
        fg=C_BLUE_DARK,
        font=(font_family, 8, "bold"),
        padx=8,
        pady=2,
    ).pack(side="right")

    if auto_error_banner:
        banner = tk.Frame(
            dlg,
            bg=C_ERR_BG,
            highlightbackground=C_ERR_BORDER,
            highlightthickness=1,
            padx=10,
            pady=7,
        )
        banner.pack(side="top", fill="x", padx=16, pady=(8, 0))
        lbl_banner = tk.Label(
            banner,
            text=sanitize_text(auto_error_banner),
            bg=C_ERR_BG,
            fg=C_ERR_FG,
            font=(font_family, 8, "bold"),
            anchor="w",
            justify="left",
            wraplength=max(360, init_w - 60),
        )
        lbl_banner.pack(fill="x")
        wrap_targets.append((lbl_banner, 60))

    # 2. 底部固定栏（必须在中间表单之前 pack(side="bottom")，确保任何 DPI/屏幕高度下提交按钮永不被挤出）
    footer_wrap = tk.Frame(dlg, bg=C_CARD)
    footer_wrap.pack(side="bottom", fill="x")
    tk.Frame(footer_wrap, bg=C_DIVIDER, height=1).pack(side="top", fill="x")
    footer_inner = tk.Frame(footer_wrap, bg=C_CARD)
    footer_inner.pack(fill="x", padx=16, pady=(8, 12))

    lbl_status = tk.Label(
        footer_inner,
        textvariable=var_status,
        bg=C_CARD,
        fg=C_MUTED,
        font=(font_family, 8),
        anchor="w",
        justify="left",
        wraplength=max(360, init_w - 40),
    )
    lbl_status.pack(side="bottom", fill="x", pady=(6, 0))
    wrap_targets.append((lbl_status, 40))

    btn_bar = tk.Frame(footer_inner, bg=C_CARD)
    btn_bar.pack(side="bottom", fill="x")

    # 3. 中间表单区（Canvas + 按需滚动条，漫画硬阴影白卡）
    body_wrap = tk.Frame(dlg, bg=C_BG)
    body_wrap.pack(side="top", fill="both", expand=True, padx=16, pady=(10, 10))

    scroll_canvas = tk.Canvas(body_wrap, bg=C_BG, bd=0, highlightthickness=0)
    v_scroll = tk.Scrollbar(body_wrap, orient="vertical", command=scroll_canvas.yview)
    scroll_canvas.configure(yscrollcommand=v_scroll.set)
    scroll_canvas.pack(side="left", fill="both", expand=True)

    card_shadow = tk.Frame(scroll_canvas, bg=C_BORDER)
    card = tk.Frame(card_shadow, bg=C_CARD, highlightbackground=C_BORDER, highlightthickness=1)
    card.pack(fill="both", expand=True, padx=(0, 3), pady=(0, 3))
    tk.Frame(card, bg=C_BLUE, height=3).pack(fill="x")
    card_win_id = scroll_canvas.create_window((0, 0), window=card_shadow, anchor="nw")
    scroll_shown = [False]

    def _sync_scroll_layout(_event=None) -> None:
        try:
            cw = max(320, scroll_canvas.winfo_width())
            ch = max(120, scroll_canvas.winfo_height())
            req_h = card_shadow.winfo_reqheight()
            need_scroll = req_h > (ch + 2)
            if need_scroll and not scroll_shown[0]:
                v_scroll.pack(side="right", fill="y", padx=(4, 0))
                scroll_shown[0] = True
                cw = max(320, scroll_canvas.winfo_width())
            elif not need_scroll and scroll_shown[0]:
                v_scroll.pack_forget()
                scroll_shown[0] = False
                scroll_canvas.yview_moveto(0.0)
                cw = max(320, scroll_canvas.winfo_width())
            scroll_canvas.itemconfigure(card_win_id, width=cw, height=max(ch, req_h))
            scroll_canvas.configure(scrollregion=(0, 0, cw, max(ch, req_h)))
            dlg_w = max(420, dlg.winfo_width() or init_w)
            for widget, pad in wrap_targets:
                try:
                    widget.configure(wraplength=max(260, dlg_w - pad))
                except Exception:
                    pass
        except Exception:
            pass

    card_shadow.bind("<Configure>", _sync_scroll_layout)
    card.bind("<Configure>", _sync_scroll_layout)
    scroll_canvas.bind("<Configure>", _sync_scroll_layout)

    # 1. 反馈类型（2×2 整齐网格）
    tk.Label(
        card,
        text="1. 反馈类型",
        bg=C_CARD,
        fg=C_BLUE_DARK,
        font=(font_family, 9, "bold"),
        anchor="w",
    ).pack(fill="x", padx=12, pady=(10, 4))
    cat_grid = tk.Frame(card, bg=C_CARD)
    cat_grid.pack(fill="x", padx=12, pady=(0, 6))
    cat_grid.columnconfigure(0, weight=1)
    cat_grid.columnconfigure(1, weight=1)
    for idx_c, (key, label, _pfx, _lb) in enumerate(ISSUE_CATEGORIES):
        r_c, c_c = divmod(idx_c, 2)
        tk.Radiobutton(
            cat_grid,
            text=label,
            variable=var_cat,
            value=key,
            bg=C_CARD,
            fg=C_INK,
            selectcolor=C_WELL,
            activebackground=C_CARD,
            activeforeground=C_BLUE,
            bd=0,
            highlightthickness=0,
            font=(font_family, 9),
            anchor="w",
            cursor="hand2",
        ).grid(row=r_c, column=c_c, sticky="w", padx=(0, 10), pady=2)

    # 2. 简短标题
    tk.Label(
        card,
        text="2. 简短标题（必填）",
        bg=C_CARD,
        fg=C_BLUE_DARK,
        font=(font_family, 9, "bold"),
        anchor="w",
    ).pack(fill="x", padx=12, pady=(2, 4))
    ent_title = tk.Entry(
        card,
        textvariable=var_title,
        bg=C_WELL,
        fg=C_INK,
        insertbackground=C_INK,
        relief="flat",
        highlightbackground=C_INPUT_BORDER,
        highlightthickness=1,
        font=(font_family, 10),
    )
    ent_title.pack(fill="x", padx=12, pady=(0, 8), ipady=5)

    # 3. 详细说明
    tk.Label(
        card,
        text="3. 问题描述 / 复现步骤 / 改进想法",
        bg=C_CARD,
        fg=C_BLUE_DARK,
        font=(font_family, 9, "bold"),
        anchor="w",
    ).pack(fill="x", padx=12, pady=(0, 4))
    txt_desc = tk.Text(
        card,
        bg=C_WELL,
        fg=C_INK,
        insertbackground=C_INK,
        relief="flat",
        highlightbackground=C_INPUT_BORDER,
        highlightthickness=1,
        font=(font_family, 9),
        height=6,
        wrap="word",
        padx=8,
        pady=6,
    )
    txt_desc.pack(fill="both", expand=True, padx=12, pady=(0, 8))
    if initial_description:
        txt_desc.insert("1.0", sanitize_text(initial_description))

    # 4. 联系方式 / 昵称（选填）
    tk.Label(
        card,
        text="4. 联系方式 / 昵称（选填，便于修复后回复）",
        bg=C_CARD,
        fg=C_BLUE_DARK,
        font=(font_family, 9, "bold"),
        anchor="w",
    ).pack(fill="x", padx=12, pady=(0, 4))
    ent_note = tk.Entry(
        card,
        textvariable=var_reporter_note,
        bg=C_WELL,
        fg=C_INK,
        insertbackground=C_INK,
        relief="flat",
        highlightbackground=C_INPUT_BORDER,
        highlightthickness=1,
        font=(font_family, 9),
    )
    ent_note.pack(fill="x", padx=12, pady=(0, 8), ipady=4)

    # 5. 现场诊断信息选项
    chk_diag = tk.Checkbutton(
        card,
        text="附带自动脱敏的环境信息、内存状态快照与本局精简日志（不含本机路径或账号）",
        variable=var_include_diag,
        bg=C_CARD,
        fg=C_INK,
        selectcolor=C_WELL,
        activebackground=C_CARD,
        activeforeground=C_BLUE,
        bd=0,
        highlightthickness=0,
        font=(font_family, 8),
        anchor="w",
        justify="left",
        wraplength=max(320, init_w - 86),
    )
    chk_diag.pack(fill="x", padx=12, pady=(0, 3))
    wrap_targets.append((chk_diag, 86))

    chk_shot = tk.Checkbutton(
        card,
        text="导出本地现场包时顺带截取当前游戏窗口画面（仅保存在本机 zip，不自动上传）",
        variable=var_include_shot,
        bg=C_CARD,
        fg=C_MUTED,
        selectcolor=C_WELL,
        activebackground=C_CARD,
        activeforeground=C_BLUE,
        bd=0,
        highlightthickness=0,
        font=(font_family, 8),
        anchor="w",
        justify="left",
        wraplength=max(320, init_w - 86),
    )
    chk_shot.pack(fill="x", padx=12, pady=(0, 5))
    wrap_targets.append((chk_shot, 86))

    if callable(show_mute_session_cb):
        chk_mute = tk.Checkbutton(
            card,
            text="本次运行不再自动弹出异常提示（仍可在控制台红条手动上报）",
            variable=var_mute_session,
            command=lambda: show_mute_session_cb(bool(var_mute_session.get())),
            bg=C_CARD,
            fg=C_ERR_FG,
            selectcolor=C_ERR_BG,
            activebackground=C_CARD,
            activeforeground=C_ERR_FG,
            bd=0,
            highlightthickness=0,
            font=(font_family, 8, "bold"),
            anchor="w",
            justify="left",
            wraplength=max(320, init_w - 86),
        )
        chk_mute.pack(fill="x", padx=12, pady=(0, 5))
        wrap_targets.append((chk_mute, 86))

    env_preview = (
        f"版本 {diag_info['version']} · {diag_info['os']} · 屏幕 {diag_info['screen_resolution']} "
        f"({diag_info['dpi_scale']}×) · 游戏窗 {diag_info['game_client_size']} · "
        f"HUD {'贴身角标' if diag_info['hud_mode'] == 'diegetic_badges' else '紧凑浮窗'} · "
        f"场景 {diag_info['active_view_mode']} (第{diag_info['round']}训/R{diag_info['exp_round']})"
    )
    lbl_env = tk.Label(
        card,
        text=env_preview,
        bg=C_WELL,
        fg=C_MUTED,
        font=(font_family, 8),
        anchor="w",
        justify="left",
        wraplength=max(320, init_w - 76),
        padx=8,
        pady=6,
    )
    lbl_env.pack(fill="x", padx=12, pady=(2, 10))
    wrap_targets.append((lbl_env, 76))

    def _on_mousewheel(event) -> None:
        if not scroll_shown[0]:
            return
        if getattr(event, "widget", None) is txt_desc:
            return
        delta = getattr(event, "delta", 0)
        if delta:
            step = -1 if delta > 0 else 1
            scroll_canvas.yview_scroll(step, "units")
        elif getattr(event, "num", None) == 4:
            scroll_canvas.yview_scroll(-1, "units")
        elif getattr(event, "num", None) == 5:
            scroll_canvas.yview_scroll(1, "units")

    dlg.bind("<MouseWheel>", _on_mousewheel)
    dlg.bind("<Button-4>", _on_mousewheel)
    dlg.bind("<Button-5>", _on_mousewheel)

    def _copy_to_clipboard(text: str) -> None:
        try:
            dlg.clipboard_clear()
            dlg.clipboard_append(text)
            dlg.update()
        except Exception:
            pass

    def _build_current_md() -> str:
        return build_issue_markdown(
            var_cat.get(),
            var_title.get(),
            txt_desc.get("1.0", "end-1c"),
            diag_info,
            include_diag=var_include_diag.get(),
            zip_filename=exported_zip[0],
            reporter_note=var_reporter_note.get(),
        )

    def _on_export_zip() -> None:
        try:
            zpath = export_diagnostic_zip(
                diag_info,
                log_path=log_path,
                hud_config=hud_config,
                state_snapshot=(state_snapshot if var_include_diag.get() else None),
                runtime_error_path=(runtime_error_path if var_include_diag.get() else ""),
                include_screenshot=bool(var_include_shot.get() and game_rect),
                game_rect=tuple(game_rect) if game_rect else None,
            )
            exported_zip[0] = zpath
            var_status.set(f"✅ 已导出完整诊断包：{os.path.basename(zpath)}（可直接拖入 GitHub Issue）")
            reveal_file_in_explorer(zpath)
        except Exception as e:
            messagebox.showerror("导出诊断包失败", str(e), parent=dlg)

    def _on_copy_chat() -> None:
        summary = build_chat_summary(
            var_cat.get(),
            var_title.get(),
            txt_desc.get("1.0", "end-1c"),
            diag_info,
            zip_filename=exported_zip[0],
        )
        _copy_to_clipboard(summary)
        var_status.set("✅ 已复制精简诊断摘要到剪贴板，可直接粘贴反馈！")

    def _fallback_open_github() -> None:
        md = _build_current_md()
        repo = meta.get("github_repo", "")
        url, truncated = build_github_issue_url(repo, var_cat.get(), var_title.get(), md)
        if not url:
            _copy_to_clipboard(md)
            messagebox.showinfo(
                "已复制反馈内容",
                "已将脱敏反馈 Markdown 复制到剪贴板，你可以直接粘贴发给开发者。",
                parent=dlg,
            )
            return
        if truncated:
            _copy_to_clipboard(md)
        webbrowser.open(url)
        if truncated:
            messagebox.showinfo(
                "已打开 GitHub 提交页（正文已复制）",
                "反馈正文略长，已自动将完整 Markdown 复制到剪贴板。\n在浏览器页面中全选正文框并按 Ctrl+V 粘贴即可！",
                parent=dlg,
            )
        else:
            var_status.set("🚀 已在浏览器打开预填的 GitHub Issue 页面！")

    last_submitted_sig: list = [None]
    last_submitted_issue: list = [""]

    def _on_submit_primary() -> None:
        if not worker_url:
            _fallback_open_github()
            return
        if submitting[0]:
            return
        title_s = var_title.get().strip()
        if not title_s:
            messagebox.showwarning("请填写标题", "先写一句简短标题（例如：70熟练度提示没消失），方便定位哦！", parent=dlg)
            ent_title.focus_set()
            return
        desc_s = txt_desc.get("1.0", "end-1c")
        cat_s = var_cat.get()
        inc_diag = var_include_diag.get()
        note_s = var_reporter_note.get().strip()
        cur_sig = (cat_s, title_s, desc_s.strip(), note_s)
        if last_submitted_sig[0] is not None:
            if cur_sig == last_submitted_sig[0]:
                messagebox.showinfo(
                    "已提交成功，无需重复发送",
                    f"这条反馈已成功生成 Issue #{last_submitted_issue[0]}，请勿重复点击哦！\n如要补充信息，可直接编辑标题/说明，或去刚才的 Issue 页面评论。",
                    parent=dlg,
                )
                return
            if not messagebox.askyesno(
                "确认再次新建 Issue",
                f"刚才已成功创建 Issue #{last_submitted_issue[0]}。\n检测到你修改了内容，是否要再新建一条独立的 Issue？",
                parent=dlg,
            ):
                return
        submitting[0] = True
        btn_submit.configure(state="disabled", text="提交中...")
        var_status.set("⏳ 正在安全提交脱敏反馈与本局精简日志...")

        def _worker():
            ok, res = submit_feedback_via_worker(
                worker_url,
                cat_s,
                title_s,
                desc_s,
                diag_info,
                include_diag=inc_diag,
                state_snapshot=(state_snapshot if inc_diag else None),
                log_path=(log_path if inc_diag else ""),
                runtime_error_path=(runtime_error_path if inc_diag else ""),
                reporter_note=note_s,
                app_key=app_key,
            )
            dlg.after(0, lambda: _on_worker_done(ok, res, cur_sig))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_worker_done(ok: bool, res: dict, submitted_sig=None) -> None:
        submitting[0] = False
        if ok:
            issue_no = res.get("issue_number", "")
            issue_url = str(res.get("issue_url") or "")
            last_submitted_sig[0] = submitted_sig
            last_submitted_issue[0] = str(issue_no or "")
            try:
                btn_submit.configure(state="normal", text=f"✅ 已提交 (#{issue_no})" if issue_no else "✅ 已提交")
            except Exception:
                return
            if issue_url:
                _copy_to_clipboard(issue_url)
            var_status.set(f"🎉 提交成功！已生成 Issue #{issue_no}（链接已复制，请勿重复提交）")
            msg = f"感谢反馈！已自动附上本局精简日志并创建 Issue #{issue_no}。\n\n{issue_url}"
            if exported_zip[0]:
                msg += f"\n\n如想补充截图，打开链接后把桌面的 {os.path.basename(exported_zip[0])} 拖进去即可。"
            if issue_url and messagebox.askyesno("反馈提交成功", msg + "\n\n是否在浏览器打开查看这条 Issue？", parent=dlg):
                webbrowser.open(issue_url)
        else:
            try:
                btn_submit.configure(state="normal", text="🚀 免登一键提交")
            except Exception:
                return
            err = res.get("error", "网络异常")
            var_status.set(f"⚠️ 直投失败（{err}），已为你准备备用提交方式")
            if messagebox.askyesno(
                "免登直投暂时不可用",
                f"直连反馈服务失败：{err}\n\n"
                "点击「是」改为自动复制反馈并尝试打开 GitHub 网页；\n"
                "点击「否」可点左下角「导出完整现场包」或「复制精简诊断摘要」。",
                parent=dlg,
            ):
                _fallback_open_github()

    # 填充已固定在底部的按钮栏（对齐校园漫画风：次按钮浅蓝+墨蓝框，主按钮高饱和炽橙/宝蓝 + hover 变色）
    btn_zip = tk.Button(
        btn_bar,
        text="📦 导出完整现场包",
        command=_on_export_zip,
        bg=C_WELL,
        fg=C_INK,
        activebackground=C_WELL_HOVER,
        activeforeground=C_INK,
        relief="flat",
        bd=0,
        highlightbackground=C_BORDER,
        highlightthickness=1,
        font=(font_family, 9),
        padx=10,
        pady=6,
        cursor="hand2",
    )
    btn_zip.pack(side="left", padx=(0, 8))
    btn_zip.bind("<Enter>", lambda _e: btn_zip.configure(bg=C_WELL_HOVER))
    btn_zip.bind("<Leave>", lambda _e: btn_zip.configure(bg=C_WELL))

    btn_copy = tk.Button(
        btn_bar,
        text="📋 复制精简诊断摘要",
        command=_on_copy_chat,
        bg=C_WELL,
        fg=C_INK,
        activebackground=C_WELL_HOVER,
        activeforeground=C_INK,
        relief="flat",
        bd=0,
        highlightbackground=C_BORDER,
        highlightthickness=1,
        font=(font_family, 9),
        padx=10,
        pady=6,
        cursor="hand2",
    )
    btn_copy.pack(side="left", padx=(0, 8))
    btn_copy.bind("<Enter>", lambda _e: btn_copy.configure(bg=C_WELL_HOVER))
    btn_copy.bind("<Leave>", lambda _e: btn_copy.configure(bg=C_WELL))

    submit_bg = C_ORANGE if worker_url else C_BLUE
    submit_hover = C_ORANGE_DARK if worker_url else C_BLUE_DARK
    btn_submit = tk.Button(
        btn_bar,
        text="🚀 免登一键提交" if worker_url else "🚀 打开 GitHub 提交",
        command=_on_submit_primary,
        bg=submit_bg,
        fg="#FFFFFF",
        activebackground=submit_hover,
        activeforeground="#FFFFFF",
        relief="flat",
        bd=0,
        font=(font_family, 9, "bold"),
        padx=12,
        pady=7,
        cursor="hand2",
    )
    btn_submit.pack(side="right", fill="x", expand=True)
    btn_submit.bind("<Enter>", lambda _e: btn_submit.configure(bg=submit_hover) if str(btn_submit["state"]) == "normal" else None)
    btn_submit.bind("<Leave>", lambda _e: btn_submit.configure(bg=submit_bg) if str(btn_submit["state"]) == "normal" else None)

    dlg.after(30, _sync_scroll_layout)
    return dlg
