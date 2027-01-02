#!/usr/bin/env python3
# -*- coding: utf-8 -*-
r"""
issue_reporter.py — 零 Token 安全反馈模块（支持 Cloudflare Worker 免登直投 + 可选截图 + GitHub 预填 + 超级现场诊断包）

核心设计：
1. 客户端绝不内置任何 GitHub Personal Access Token；
   - 若 config/app_meta.json 配置了 `feedback_worker_url`，支持免登一键直投至自建 Cloudflare Worker，由服务端安全创建 GitHub Issue；
   - 若未配置或直连失败，自动无缝降级为「预填 GitHub New Issue 网页」或「复制群聊摘要 + 导出完整现场 zip」；
2. 严格脱敏本机用户名、家目录路径（Linux `/home/<user>`、macOS `/Users/<user>`、Windows `C:\Users\<user>`）
   以及任何形似 Token、漫游口令或游戏 UID 的敏感片段，绝不打包个人账号池/本地路径配置；
3. 截图严格遵循「玩家主动触发 + 预览可见 + 随时可删」原则，绝不默认自动上传；
4. 超级现场诊断包 `hoopcoach_diag_YYYYMMDD_HHMMSS.zip` 包含：
   - `diagnostic_env.json`（脱敏环境、窗口比例与 HUD 模式）
   - `state_snapshot.json`（脱敏实时内存状态：训次/哨子标记/雪原建筑与电灯/实带器材/商店货架等）
   - `edu_log_compact.txt`（从本局开局起剥离 Unity/XLua 堆栈噪声后的整局精简关键协议日志）
   - `log_tail_sanitized.txt`（原始最新日志末尾 200 行脱敏片段）
   - `runtime_error_sanitized.log`（如有客户端运行异常日志）
   - `hud_config_sanitized.json`（仅开关与偏科，无本机路径）
   - `screenshot.png`（可选：勾选后截取当前游戏窗口画面）
"""

from __future__ import annotations

import base64
import ctypes
from datetime import datetime
import getpass
import io
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
import zipfile
from typing import Callable, Optional

try:
    import tkinter as tk
    from tkinter import filedialog, messagebox
except ImportError:
    tk = None
    filedialog = None
    messagebox = None

import platform_compat as pc
import storage_io

APP_META_FILE = os.path.join(pc.CONFIG_DIR, "app_meta.json")
MAX_GITHUB_ISSUE_URL_LEN = 7200
DISCORD_INVITE_URL_DEFAULT = "https://discord.gg/h7N4PQKfF8"
SPONSOR_PAGE_URL_DEFAULT = "https://ejuneg.github.io/HoopCoach/#support"
SPONSOR_QR_REL_CANDIDATES: tuple[str, ...] = (
    os.path.join("packaging", "assets", "site", "wechat_reward.jpg"),
    os.path.join("docs", "assets", "site", "wechat_reward.jpg"),
    os.path.join("assets", "site", "wechat_reward.jpg"),
)
ALIPAY_QR_REL_CANDIDATES: tuple[str, ...] = (
    os.path.join("packaging", "assets", "site", "alipay_qr.jpg"),
    os.path.join("docs", "assets", "site", "alipay_qr.jpg"),
    os.path.join("assets", "site", "alipay_qr.jpg"),
)
_LAUNCHER_UI_PREFS_REL = os.path.join("config", "launcher_ui.json")

# 桌面弹窗与作战室网页共用的 5 项场景快捷配置（严格对齐跨模块契约）
MANUAL_FEEDBACK_CATEGORIES: list[dict] = [
    {
        "key": "new_season",
        "label": "❄️ 新剧本适配",
        "prefix": "[新剧本]",
        "gh_labels": ["bug", "new-season", "from-app"],
        "placeholder": "雪原新剧本哪一幕出状况啦？比如温度提示、营地升级、电灯或温泉事件，直接说说现场～",
        "mascot_quip": "雪原前线情报？快写下来，我这就记到战术板上！",
    },
    {
        "key": "badge_offset",
        "label": "📐 角标没出/偏了",
        "prefix": "[角标偏移]",
        "gh_labels": ["bug", "ui", "from-app"],
        "placeholder": "角标在哪一页没出来或歪了呀？顺手点下方截一张游戏画面，一眼就能帮你对准位置～",
        "mascot_quip": "角标跑偏或躲起来啦？顺手截一张画面，马上帮它归位！",
    },
    {
        "key": "advice",
        "label": "🧮 建议算得怪",
        "prefix": "[策略建议]",
        "gh_labels": ["enhancement", "from-app"],
        "placeholder": "哪一回合的推荐让你觉得不对劲？比如训练打分、商店/扭蛋优先级或流派节奏，随便聊聊～",
        "mascot_quip": "军师这步算歪了吗？说说你的打法思路，一起调得更准！",
    },
    {
        "key": "recognition",
        "label": "🃏 识别/战绩异常",
        "prefix": "[识别异常]",
        "gh_labels": ["bug", "from-app"],
        "placeholder": "笔记/器材/阵容扫描漏认了，还是战绩没统计到？写下角色或卡片名，带张图更快定位～",
        "mascot_quip": "笔记或战绩认错人啦？写下卡名或贴张图，立刻来修！",
    },
    {
        "key": "feature",
        "label": "💡 点子/许愿",
        "prefix": "[建议]",
        "gh_labels": ["enhancement", "from-app"],
        "placeholder": "想要什么顺手的新功能、显示样式或配队小工具？想到什么就直接丢纸条过来～",
        "mascot_quip": "有新点子要许愿？尽管递纸条，好玩的想法都记下！",
    },
]

# 保留既有 4 元组结构 (key, label, prefix, gh_labels)，并补齐新赛季高频分类（100% 向后兼容）
ISSUE_CATEGORIES = [
    ("new_season", "❄️ 新剧本适配", "[新剧本]", "bug,new-season"),
    ("badge_offset", "📐 角标没出/偏了", "[角标偏移]", "bug,ui"),
    ("advice", "🧮 建议算得怪", "[策略建议]", "enhancement"),
    ("recognition", "🃏 识别/战绩异常", "[识别异常]", "bug"),
    ("feature", "💡 点子/许愿", "[建议]", "enhancement"),
    ("bug", "🐛 Bug 反馈", "[Bug]", "bug"),
    ("crash", "🚨 程序异常自动上报", "[自动报错]", "bug,auto-report"),
]

_CATEGORY_FALLBACK_TITLES: dict[str, str] = {
    "new_season": "新剧本适配问题",
    "badge_offset": "角标显示或位置异常",
    "advice": "策略建议反馈",
    "recognition": "识别或战绩统计异常",
    "feature": "功能改进建议",
    "bug": "问题反馈",
    "crash": "程序运行异常上报",
}

_MANUAL_CAT_BY_KEY: dict[str, dict] = {item["key"]: item for item in MANUAL_FEEDBACK_CATEGORIES}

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
    "group_refresh_count",
    "cs_refresh_team_building_group",
    "skill_list =",
    "is_special_team_building =",
    "is_continue =",
    "select_cnt =",
    "is_finish =",
    "refresh_cnt =",
    "edu_manager =",
    "ps =",
    "currency_list =",
    # 新赛季「雪原越冬合训 (blizzard)」协议关键词
    "chapter_cfg_id",
    "building_id",
    "building_cfg_id",
    "building_level",
    "building_consume",
    "sc_upgrade_building",
    "sc_refresh_witch_burst",
    "blizzard",
    "edu_chapter_blizzard_",
    "weekdays_activity_material",
    "temperature =",
    "is_burst =",
    "cs_edu_initactor_record",
)

# 笔记 / 器材 / 阵容 / 协会 / 借用扫描协议关键词（供 recognition 分类与大厅无开局锚点日志提取）
_COMPACT_LOG_SCAN_KEYWORDS = (
    "note.cs_compound_note",
    "note.cs_batch_compound_note",
    "note.cs_batch_note_trans_finalactors",
    "note.sc_note_decompose_info",
    "dispatch:    note.",
    "request_call:    note.",
    "friend.cs_get_friend_tbl",
    "borrow_note_info",
    "edu_note_list",
    "burn_state =",
    "note_data =",
    "card.cs_supactor_upgrade",
    "card.cs_supactor_break_upgrade",
    "card.sc_add_supactor",
    "card.sc_remove_supactor",
    "supactor_data =",
    "guild_war.sc_guild_war_phase_change",
    "guild_war.cs_guild_war_get_info",
    "cs_edu_initactor_record",
    "cs_get_showcase_finalactor_detail",
    "cs_multi_finalactor_group",
    "sc_add_finalactor",
    "formation_train_note_select_view",
    "train_note_main_view_v2",
    "edu_end_note_breakdown_view",
    "[UIManager]OpenUIView",
    "[UIManager]CloseUIView",
)

# 亮/暗双色桌面反馈弹窗调色板（对齐 win_launcher.py 校园球馆战术板日/夜视觉体系）
_PALETTE_LIGHT: dict[str, str] = {
    "bg": "#F5F8FF",
    "card": "#FFFFFF",
    "well": "#EEF4FF",
    "well_hover": "#DCE8FF",
    "input_bg": "#F6F9FF",
    "input_border": "#C4D6F5",
    "input_focus": "#1B5BFF",
    "border": "#2248A8",
    "card_shadow": "#B8CEF8",
    "divider": "#E2EAF8",
    "ink": "#101B33",
    "text_sec": "#435370",
    "muted": "#6C7D9C",
    "placeholder": "#8A9BB8",
    "blue": "#1B5BFF",
    "blue_dark": "#1139A6",
    "blue_soft": "#E8F0FF",
    "orange": "#FF5126",
    "orange_dark": "#E03A12",
    "gold": "#FFB703",
    "bubble_bg": "#FFF8E6",
    "bubble_border": "#E4B84D",
    "bubble_fg": "#1E293B",
    "bubble_meta": "#8A5A00",
    "chip_bg": "#F2F6FD",
    "chip_hover": "#E3EDFF",
    "chip_border": "#D2DFF6",
    "chip_fg": "#233454",
    "chip_active_bg": "#1B5BFF",
    "chip_active_fg": "#FFFFFF",
    "chip_active_border": "#1139A6",
    "chip_season_bg": "#E9F2FF",
    "chip_season_border": "#7EB0FF",
    "chip_season_fg": "#1139A6",
    "ok_bg": "#E6FAF4",
    "ok_border": "#8CE0C5",
    "ok_fg": "#097A58",
    "err_bg": "#FFF0F3",
    "err_border": "#E11D48",
    "err_fg": "#9F1239",
    "warn_bg": "#FFF4E5",
    "warn_border": "#F59E0B",
    "warn_fg": "#9A3412",
    "btn_sec_bg": "#EFF4FF",
    "btn_sec_hover": "#DFEBFF",
    "btn_sec_fg": "#1B2E52",
    "btn_sec_border": "#C5D7F6",
    "badge_bg": "#EEF4FF",
    "badge_fg": "#1139A6",
    "thumb_bg": "#F1F6FF",
    "thumb_border": "#C4D6F5",
    "menu_bg": "#FFFFFF",
    "menu_border": "#B8CDF2",
    "menu_fg": "#101B33",
    "menu_active_bg": "#E8F0FF",
    "menu_active_fg": "#1139A6",
}

_PALETTE_DARK: dict[str, str] = {
    "bg": "#0D1424",
    "card": "#152036",
    "well": "#1C2A45",
    "well_hover": "#26385B",
    "input_bg": "#101A2D",
    "input_border": "#2D426B",
    "input_focus": "#4D8BFF",
    "border": "#3B6FE8",
    "card_shadow": "#070C18",
    "divider": "#223250",
    "ink": "#EEF4FF",
    "text_sec": "#B4C4E0",
    "muted": "#8195BA",
    "placeholder": "#667BA0",
    "blue": "#3B7BFF",
    "blue_dark": "#2860E6",
    "blue_soft": "#1B2B4B",
    "orange": "#FF5D33",
    "orange_dark": "#E8471E",
    "gold": "#FFC42E",
    "bubble_bg": "#262115",
    "bubble_border": "#A87F24",
    "bubble_fg": "#F5E7C4",
    "bubble_meta": "#FFD66E",
    "chip_bg": "#1B2842",
    "chip_hover": "#253658",
    "chip_border": "#2E4268",
    "chip_fg": "#D5E2FA",
    "chip_active_bg": "#2D6BFF",
    "chip_active_fg": "#FFFFFF",
    "chip_active_border": "#5A90FF",
    "chip_season_bg": "#1A2E52",
    "chip_season_border": "#4D8BFF",
    "chip_season_fg": "#A8CBFF",
    "ok_bg": "#103730",
    "ok_border": "#1F6E5B",
    "ok_fg": "#4AE3B5",
    "err_bg": "#34131E",
    "err_border": "#F43F5E",
    "err_fg": "#FDA4AF",
    "warn_bg": "#2E2111",
    "warn_border": "#D97706",
    "warn_fg": "#FCD34D",
    "btn_sec_bg": "#1C2A45",
    "btn_sec_hover": "#26385B",
    "btn_sec_fg": "#DCE7FB",
    "btn_sec_border": "#30456E",
    "badge_bg": "#1B2740",
    "badge_fg": "#9DC0FF",
    "thumb_bg": "#101A2D",
    "thumb_border": "#2D426B",
    "menu_bg": "#152036",
    "menu_border": "#3B5994",
    "menu_fg": "#EEF4FF",
    "menu_active_bg": "#243658",
    "menu_active_fg": "#FFFFFF",
}


def load_app_meta() -> dict:
    """读取 config/app_meta.json（版本号、公开 GitHub 仓库、Discord 社群与可选反馈 Worker 地址）。"""
    meta = {
        "app_name": "HoopCoach",
        "version": "v0.11.0",
        "github_repo": "",
        "feedback_worker_url": "",
        "feedback_app_key": "",
        "discord_url": DISCORD_INVITE_URL_DEFAULT,
        "sponsor_page_url": SPONSOR_PAGE_URL_DEFAULT,
        "afdian_url": "",
    }
    if os.path.isfile(APP_META_FILE):
        try:
            with open(APP_META_FILE, "r", encoding="utf-8") as f:
                disk = json.load(f)
            if isinstance(disk, dict):
                for k in ("app_name", "version", "github_repo", "feedback_worker_url", "feedback_app_key", "afdian_url"):
                    if k in disk and isinstance(disk[k], str):
                        meta[k] = disk[k].strip()
                if isinstance(disk.get("discord_url"), str) and disk["discord_url"].strip():
                    meta["discord_url"] = disk["discord_url"].strip()
                if isinstance(disk.get("sponsor_page_url"), str) and disk["sponsor_page_url"].strip():
                    meta["sponsor_page_url"] = disk["sponsor_page_url"].strip()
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

    # 4. 脱敏可能误入日志的凭据样式与云漫游口令 / 游戏账号 UID / 匿名指纹
    out = re.sub(r"\b(ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9_]{12,}\b", "<REDACTED_TOKEN>", out)
    out = re.sub(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b", "<REDACTED_TOKEN>", out)
    out = re.sub(r"\bsk-[A-Za-z0-9_\-]{16,}\b", "<REDACTED_KEY>", out)
    out = re.sub(r"(?i)(Bearer\s+)[A-Za-z0-9._\-]{6,}", r"\1<REDACTED>", out)
    out = re.sub(r"\bob_[A-Za-z0-9_.\-]{4,64}\b", "ob_<UID>", out)
    out = re.sub(r"\bv_nick_[0-9a-fA-F]{6,}\b", "v_nick_<REDACTED>", out)
    out = re.sub(
        r'(?i)((?:\\?["\'])?(?:passphrase|account_uid_override|account_uid|auth_token|api_key|x-api-key|crowd_dict_install_salt|feedback_app_key|role_name|friend_name|nick_name|nickname)(?:\\?["\'])?\s*[:=]\s*\\?["\'])([^"\'\\\r\n]+)(\\?["\'])',
        r"\1<REDACTED_SECRET>\3",
        out,
    )
    out = re.sub(
        r'(?i)((?:\\?["\'])?(?:passphrase|account_uid_override|account_uid|auth_token|api_key|x-api-key|crowd_dict_install_salt|feedback_app_key|role_name|friend_name|nick_name|nickname)(?:\\?["\'])?\s*[:=]\s*)([^\s"\'\\\r\n,}]+)',
        r"\1<REDACTED_SECRET>",
        out,
    )

    # 5. 若本机存在 config/cloud_sync.json、config/app_meta.json 或 strategies/custom/*.json，
    #    精确脱敏其中配置的明文口令/UID/feedback_app_key/本机评分 auth_token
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
    try:
        am_path = os.path.join(pc.CONFIG_DIR, "app_meta.json")
        if os.path.isfile(am_path):
            with open(am_path, "r", encoding="utf-8") as af:
                am_cfg = json.load(af)
            if isinstance(am_cfg, dict):
                raw_app_key = str(am_cfg.get("feedback_app_key") or "").strip()
                if len(raw_app_key) >= 6:
                    out = out.replace(raw_app_key, "<REDACTED_APP_KEY>")
    except Exception:
        pass
    try:
        custom_strat_dirs: list[str] = []
        base_custom_dir = os.path.join(pc.BASE_DIR, "strategies", "custom")
        if base_custom_dir:
            custom_strat_dirs.append(base_custom_dir)
        try:
            import coach_catalogs

            eff_custom_dir = coach_catalogs.get_effective_custom_strategy_dir()
            if eff_custom_dir and eff_custom_dir not in custom_strat_dirs:
                custom_strat_dirs.append(eff_custom_dir)
        except Exception:
            pass
        for custom_strat_dir in custom_strat_dirs:
            if not os.path.isdir(custom_strat_dir):
                continue
            for fn in os.listdir(custom_strat_dir):
                if fn.startswith(("_", ".")) or not fn.lower().endswith(".json"):
                    continue
                fp = os.path.join(custom_strat_dir, fn)
                if not os.path.isfile(fp):
                    continue
                try:
                    with open(fp, "r", encoding="utf-8") as sf:
                        scfg = json.load(sf)
                    if isinstance(scfg, dict) and isinstance(scfg.get("http_scorer"), dict):
                        raw_tok = str(scfg["http_scorer"].get("auth_token") or "").strip()
                        if len(raw_tok) >= 3:
                            out = out.replace(raw_tok, "<REDACTED_HTTP_TOKEN>")
                except Exception:
                    continue
    except Exception:
        pass
    return out


_SENSITIVE_DIAG_KEYS: frozenset[str] = frozenset((
    "auth_token",
    "passphrase",
    "api_key",
    "x-api-key",
    "authorization",
    "crowd_dict_install_salt",
    "feedback_app_key",
    "role_id",
    "primary_role_id",
    "active_profile_id",
    "role_name",
    "friend_eid",
    "borrow_lenders",
    "nickname_bindings",
    "nickname_fingerprint",
    "active_friend_id",
))

# 仅在值为字符串（好友昵称）时脱敏，避免误伤 bucket_sweeps["friend"] / borrowed_by_channel["friend"] 等统计桶结构
_SENSITIVE_STR_DIAG_KEYS: frozenset[str] = frozenset(("friend",))


def sanitize_recursive(obj):
    if isinstance(obj, str):
        return sanitize_text(obj)
    if isinstance(obj, dict):
        cleaned = {}
        for k, v in obj.items():
            ks = str(k)
            k_low = ks.strip().lower()
            if k_low in _SENSITIVE_DIAG_KEYS:
                if v not in (None, ""):
                    cleaned[ks] = "<REDACTED_SECRET>"
                continue
            if k_low in _SENSITIVE_STR_DIAG_KEYS and isinstance(v, str):
                if v != "":
                    cleaned[ks] = "<REDACTED_SECRET>"
                continue
            cleaned[ks] = sanitize_recursive(v)
        return cleaned
    if isinstance(obj, (list, tuple)):
        return [sanitize_recursive(v) for v in obj]
    if isinstance(obj, set):
        return sorted(sanitize_recursive(list(obj)), key=lambda x: str(x))
    return obj


_sanitize_recursive = sanitize_recursive


_STRIP_EDGE_PUNCT = " \t\r\n，。、！？!?,.:;；：\"'“”‘’()（）[]【】~～-—·•"


def derive_title_from_description(
    description: str,
    category_key: str = "bug",
    max_len: int = 36,
) -> str:
    """从正文首句干净提炼短标题（去首尾空白/标点/换行；正文为空时按分类返回自然兜底短语）。"""
    limit = max(6, int(max_len or 36))
    clean_text = sanitize_text(str(description or ""))
    chosen = ""
    for raw_ln in clean_text.splitlines():
        ln = raw_ln.strip()
        if not ln:
            continue
        # 去除 Markdown 标题 / 列表前缀
        ln = re.sub(r"^(?:[#>*•\-]+\s*|\d+[.、)]\s*)+", "", ln).strip()
        ln = re.sub(r"\s+", " ", ln)
        ln = ln.strip(_STRIP_EDGE_PUNCT)
        if ln:
            chosen = ln
            break

    if not chosen:
        fallback = _CATEGORY_FALLBACK_TITLES.get(category_key, _CATEGORY_FALLBACK_TITLES["bug"])
        return fallback[:limit]

    if len(chosen) <= limit:
        return chosen

    # 若首行包含句末标点且首句长度适中，优先截取完整首句
    first_clause = re.split(r"[。！？!?;；]", chosen, maxsplit=1)[0].strip(_STRIP_EDGE_PUNCT)
    if 6 <= len(first_clause) <= limit:
        return first_clause

    cut = chosen[: max(1, limit - 1)].rstrip(_STRIP_EDGE_PUNCT)
    if not cut:
        cut = chosen[: max(1, limit - 1)]
    return f"{cut}…"


def encode_screenshot_for_upload(
    source,
    *,
    max_width: int = 1024,
    max_bytes: int = 180_000,
) -> tuple[str, str, bytes]:
    """
    将玩家主动提供的图片压缩为轻量 JPEG + Base64（不含 data URL 前缀）：
    - `source` 兼容 PNG/JPEG 等图片字节或 `PIL.Image.Image`；
    - 自动转 RGB（透明通道铺白底）、等比缩至 `width <= max_width`、按质量阶梯（84 -> 72 -> 60 -> 48）
      及必要时二次缩宽严格收敛至 `<= max_bytes`；
    - 缺失 Pillow 或无效输入时安全返回 `("", "", b"")`。
    """
    if source is None:
        return "", "", b""
    try:
        from PIL import Image  # type: ignore
    except Exception:
        return "", "", b""

    max_w = max(64, int(max_width or 1024))
    limit_bytes = max(2048, int(max_bytes or 180_000))

    try:
        img = None
        if isinstance(source, Image.Image):
            img = source.copy()
        elif isinstance(source, (bytes, bytearray, memoryview)):
            raw = bytes(source)
            if len(raw) < 16:
                return "", "", b""
            with Image.open(io.BytesIO(raw)) as opened:
                opened.load()
                img = opened.copy()
        else:
            return "", "", b""

        if img is None or img.width < 2 or img.height < 2:
            return "", "", b""

        # 安全转 RGB，防止透明 PNG 变黑底
        if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
            rgba = img.convert("RGBA")
            bg = Image.new("RGB", rgba.size, (255, 255, 255))
            bg.paste(rgba, mask=rgba.split()[-1])
            img = bg
        elif img.mode != "RGB":
            img = img.convert("RGB")

        resample = getattr(getattr(Image, "Resampling", Image), "LANCZOS", Image.LANCZOS)
        if img.width > max_w:
            new_h = max(1, int(round(img.height * (float(max_w) / float(img.width)))))
            img = img.resize((max_w, new_h), resample)

        def _save_jpeg(im, quality: int) -> bytes:
            buf = io.BytesIO()
            im.save(buf, format="JPEG", quality=quality, optimize=True)
            return buf.getvalue()

        # 第一轮：当前尺寸下按 84 -> 72 -> 60 -> 48 阶梯压缩
        for q in (84, 72, 60, 48):
            data = _save_jpeg(img, q)
            if len(data) <= limit_bytes:
                return base64.b64encode(data).decode("ascii"), "image/jpeg", data

        # 第二轮：遇到高分辨率或复杂噪点图，逐步二次缩宽直至严格收敛 <= limit_bytes
        cur = img
        for _ in range(10):
            next_w = max(64, int(round(cur.width * 0.78)))
            if next_w >= cur.width:
                next_w = max(48, cur.width - 32)
            next_h = max(1, int(round(cur.height * (float(next_w) / float(cur.width)))))
            cur = cur.resize((next_w, next_h), resample)
            for q in (72, 60, 48, 36, 28):
                data = _save_jpeg(cur, q)
                if len(data) <= limit_bytes:
                    return base64.b64encode(data).decode("ascii"), "image/jpeg", data
            if cur.width <= 64:
                break

        return "", "", b""
    except Exception:
        return "", "", b""


_CLIPBOARD_IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".webp", ".bmp")


def grab_clipboard_image() -> bytes:
    """
    从系统剪贴板读取图片（支持截图位图或复制的本地单张图片文件路径），返回 PNG 字节；
    非图片内容、无 Pillow 或无头环境下静默返回 `b""`。
    """
    try:
        from PIL import Image, ImageGrab  # type: ignore
    except Exception:
        return b""

    try:
        clip = ImageGrab.grabclipboard()
    except Exception:
        return b""

    if clip is None:
        return b""

    try:
        if isinstance(clip, Image.Image):
            buf = io.BytesIO()
            clip.save(buf, format="PNG")
            return buf.getvalue()

        if isinstance(clip, (list, tuple)):
            for item in clip:
                if not isinstance(item, str):
                    continue
                fp = item.strip()
                if not fp or not os.path.isfile(fp):
                    continue
                if not fp.lower().endswith(_CLIPBOARD_IMAGE_EXTS):
                    continue
                try:
                    if os.path.getsize(fp) > 25 * 1024 * 1024:
                        continue
                    with Image.open(fp) as im:
                        im.load()
                        buf = io.BytesIO()
                        im.save(buf, format="PNG")
                        return buf.getvalue()
                except Exception:
                    continue
    except Exception:
        return b""
    return b""


def load_feedback_prefs(base_dir: Optional[str] = None) -> dict:
    """读取 config/launcher_ui.json 中的反馈记忆（署名昵称与本地提交计数），缺省安全返回默认值。"""
    root = base_dir or pc.BASE_DIR
    path = os.path.join(root, _LAUNCHER_UI_PREFS_REL)
    out = {"feedback_reporter_note": "", "feedback_submit_count": 0}
    if not os.path.isfile(path):
        return out
    try:
        with storage_io.path_lock(path):
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
        if isinstance(data, dict):
            raw_note = data.get("feedback_reporter_note")
            if isinstance(raw_note, str):
                out["feedback_reporter_note"] = sanitize_text(raw_note.strip())[:120]
            raw_cnt = data.get("feedback_submit_count")
            try:
                out["feedback_submit_count"] = max(0, int(raw_cnt or 0))
            except Exception:
                out["feedback_submit_count"] = 0
    except Exception:
        pass
    return out


def record_feedback_submission(reporter_note: str = "", base_dir: Optional[str] = None) -> int:
    """
    增量更新 config/launcher_ui.json 的反馈提交计数与署名记忆（绝不覆写 mascot_char_id / theme_mode 等既有键）。
    返回递增后的总次数。
    """
    root = base_dir or pc.BASE_DIR
    path = os.path.join(root, _LAUNCHER_UI_PREFS_REL)
    clean_note = sanitize_text((reporter_note or "").strip())[:120]

    try:
        with storage_io.path_lock(path):
            disk: dict = {}
            if os.path.isfile(path):
                with open(path, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                if isinstance(loaded, dict):
                    disk = loaded
                else:
                    # 异常格式不强行覆盖未知文件
                    return 1

            prev_cnt = 0
            try:
                prev_cnt = max(0, int(disk.get("feedback_submit_count") or 0))
            except Exception:
                prev_cnt = 0
            new_cnt = prev_cnt + 1
            disk["feedback_submit_count"] = new_cnt
            if clean_note:
                disk["feedback_reporter_note"] = clean_note
            else:
                disk.setdefault("feedback_reporter_note", "")
            storage_io.atomic_write_json(path, disk, indent=2)
            return new_cnt
    except Exception:
        return 1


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


def _compact_recent_train_history(raw, *, max_rounds: int = 5) -> list[dict]:
    """将最近若干次平日 6 训面板与玩家实选压缩为超紧凑脱敏列表（单条仅核心数值，零隐私信息）。"""
    if not isinstance(raw, (list, tuple)):
        return []
    limit = max(1, int(max_rounds or 5))
    out: list[dict] = []
    for rec in list(raw)[-limit:]:
        if not isinstance(rec, dict):
            continue
        raw_cmds = rec.get("cmds")
        if not isinstance(raw_cmds, (list, tuple)) or not raw_cmds:
            continue
        compact_cmds: list[dict] = []
        for cmd in raw_cmds[:6]:
            if not isinstance(cmd, dict):
                continue
            row: dict = {}
            idx_val = cmd.get("i") if "i" in cmd else cmd.get("idx")
            if idx_val is not None and not isinstance(idx_val, bool):
                try:
                    row["i"] = int(idx_val)
                except (TypeError, ValueError):
                    pass
            gains_raw = cmd.get("gains")
            if "sg" in cmd and cmd.get("sg") is not None and not isinstance(cmd.get("sg"), bool):
                try:
                    row["sg"] = int(cmd["sg"])
                except (TypeError, ValueError):
                    pass
            else:
                sg_val = cmd.get("stat_gain") if "stat_gain" in cmd else cmd.get("total_stat_gain")
                if isinstance(sg_val, dict):
                    row["sg"] = sum(int(v) for v in sg_val.values() if isinstance(v, int) and not isinstance(v, bool))
                elif sg_val is not None and not isinstance(sg_val, bool):
                    try:
                        row["sg"] = int(sg_val)
                    except (TypeError, ValueError):
                        pass
                elif isinstance(gains_raw, dict):
                    row["sg"] = sum(int(v) for v in gains_raw.values() if isinstance(v, int) and not isinstance(v, bool))
            if "ps" in cmd and cmd.get("ps") is not None and not isinstance(cmd.get("ps"), bool):
                try:
                    row["ps"] = int(cmd["ps"])
                except (TypeError, ValueError):
                    pass
            for dst, src_keys in (
                ("fr", ("fr", "fail_rate")),
                ("sup", ("sup", "sup_cnt", "sup_count")),
                ("crit", ("crit", "crit_cnt", "rainbow_count")),
            ):
                for sk in src_keys:
                    val = cmd.get(sk)
                    if val is not None and not isinstance(val, bool):
                        try:
                            iv = int(val)
                            if iv != 0:
                                row[dst] = iv
                        except (TypeError, ValueError):
                            pass
                        break
            for sk in ("mgr", "is_mgr", "is_manager"):
                if sk in cmd and cmd.get(sk) is not None:
                    if bool(cmd.get(sk)):
                        row["mgr"] = True
                    break
            for dst, src_keys in (
                ("mat", ("mat", "currency_tbl")),
                ("nmat", ("nmat", "npc_currency_tbl")),
            ):
                for sk in src_keys:
                    tbl = cmd.get(sk)
                    if isinstance(tbl, dict) and tbl:
                        clean_tbl = {
                            str(k): int(v)
                            for k, v in tbl.items()
                            if isinstance(v, int) and not isinstance(v, bool) and v != 0
                        }
                        if clean_tbl:
                            row[dst] = clean_tbl
                        break
            if row:
                compact_cmds.append(row)
        if not compact_cmds:
            continue
        item: dict = {}
        for k in ("exp_round", "round", "ps", "gold"):
            val = rec.get(k)
            if val is not None and not isinstance(val, bool):
                try:
                    item[k] = int(val)
                except (TypeError, ValueError):
                    pass
        chosen = rec.get("chosen_idx")
        if chosen is not None and not isinstance(chosen, bool):
            try:
                item["chosen_idx"] = int(chosen)
            except (TypeError, ValueError):
                pass
        else:
            item["chosen_idx"] = None
        item["cmds"] = compact_cmds
        out.append(item)
    return out


def _extract_train_history_from_single_log(log_path: str, *, max_rounds: int = 5, max_scan_bytes: int = 4 * 1024 * 1024) -> list[dict]:
    """纯只读扫描单份游戏日志尾部，提取最近若干次平日 6 训面板与玩家实选（L0 解析，零上层依赖）。"""
    if not log_path or not os.path.isfile(log_path):
        return []
    try:
        try:
            import edu_log_parser as _elp
        except ImportError:
            from src import edu_log_parser as _elp
    except Exception:
        return []

    try:
        fsize = os.path.getsize(log_path)
        scan_bytes = min(fsize, max(256 * 1024, int(max_scan_bytes)))
        with open(log_path, "rb") as f:
            if fsize > scan_bytes:
                f.seek(fsize - scan_bytes)
                raw = f.read(scan_bytes)
                nl = raw.find(b"\n")
                if nl != -1:
                    raw = raw[nl + 1 :]
            else:
                raw = f.read()
        text = raw.decode("utf-8", errors="ignore")
    except Exception:
        return []

    re_exp_round = re.compile(r"\bexperience_round\s*=\s*(\d+)")
    re_round_type = re.compile(r"\bround_type\s*=\s*(\d+)")
    re_top_ps = re.compile(r"(?:^|\n)\s{0,2}ps\s*=\s*(\d+)")
    re_gold_cur = re.compile(r"key\s*=\s*1,\s*value\s*=\s*(\d+)")
    re_cmd_idx = re.compile(r"cmd_idx\s*=\s*(\d+)")

    history: list[dict] = []
    cur_er = 0
    cur_rt = 1
    cur_ps = 0
    cur_gold = 0
    in_edu = False
    edu_lines: list[str] = []
    brace_depth = 0
    edu_chars = 0

    def _flush_edu_block() -> None:
        nonlocal cur_er, cur_rt, cur_ps, cur_gold
        if not edu_lines:
            return
        tok = "".join(edu_lines)
        m_er = re_exp_round.search(tok)
        if m_er:
            cur_er = int(m_er.group(1))
        m_rt = re_round_type.search(tok)
        if m_rt:
            cur_rt = int(m_rt.group(1))
        m_ps = re_top_ps.search(tok)
        if m_ps:
            cur_ps = int(m_ps.group(1))
        if "currency_list" in tok:
            m_g = re_gold_cur.search(tok)
            if m_g:
                cur_gold = int(m_g.group(1))
        if cur_rt == 1 and "train_cmds" in tok and "train_cmds = {}" not in tok and "train_cmds = {...}" not in tok:
            cmds = _elp.parse_train_cmd_block(tok)
            if len(cmds) == 6:
                rec = {
                    "exp_round": cur_er,
                    "ps": cur_ps,
                    "gold": cur_gold,
                    "chosen_idx": None,
                    "cmds": cmds,
                }
                if (
                    history
                    and int(history[-1].get("exp_round") or 0) == cur_er
                    and history[-1].get("chosen_idx") is None
                ):
                    history[-1] = rec
                else:
                    history.append(rec)

    for line in text.splitlines(keepends=True):
        if in_edu:
            if line.startswith("[") and brace_depth <= 0:
                _flush_edu_block()
                in_edu = False
                edu_lines = []
                brace_depth = 0
                edu_chars = 0
            else:
                edu_lines.append(line)
                edu_chars += len(line)
                brace_depth += line.count("{") - line.count("}")
                if brace_depth <= 0 or edu_chars > 120000:
                    _flush_edu_block()
                    in_edu = False
                    edu_lines = []
                    brace_depth = 0
                    edu_chars = 0
                continue

        if "[EDU_MODEL] 更新育成数据" in line:
            in_edu = True
            edu_lines = [line]
            brace_depth = line.count("{") - line.count("}")
            edu_chars = len(line)
            if brace_depth <= 0:
                _flush_edu_block()
                in_edu = False
                edu_lines = []
                brace_depth = 0
                edu_chars = 0
        elif "request_call:" in line and "education.cs_train" in line:
            m_c = re_cmd_idx.search(line)
            if m_c and history and history[-1].get("chosen_idx") is None:
                c_idx = int(m_c.group(1))
                if 1 <= c_idx <= 6:
                    history[-1]["chosen_idx"] = c_idx
        elif "request_call:" in line and "education.cs_decide" in line:
            if re.search(r"decide_type\s*=\s*2\b", line) and history and history[-1].get("chosen_idx") is None:
                history[-1]["chosen_idx"] = 0

    if in_edu and edu_lines:
        _flush_edu_block()

    return _compact_recent_train_history(history, max_rounds=max_rounds)


def extract_recent_train_history_from_log(
    log_path: str = "",
    *,
    log_dir: str = "",
    max_rounds: int = 5,
    max_fallback_files: int = 2,
) -> list[dict]:
    """
    从最新游戏日志提取最近若干次训练回合摘要；若最新日志刚启动/停在大厅不含训练记录，
    则按 mtime_ns 倒序最多回看 log_dir 内最近 2 份历史日志，补齐策略反馈的训练上下文。
    """
    candidates: list[str] = []
    seen_real: set[str] = set()
    if log_path and os.path.isfile(log_path):
        rp = os.path.realpath(log_path)
        candidates.append(log_path)
        seen_real.add(rp)

    eff_dir = str(log_dir or (os.path.dirname(log_path) if log_path else "")).strip()
    if eff_dir and os.path.isdir(eff_dir) and max_fallback_files > 0:
        ranked: list[tuple[int, str, str]] = []
        try:
            with os.scandir(eff_dir) as it:
                for ent in it:
                    if not ent.name.lower().endswith(".txt"):
                        continue
                    try:
                        if not ent.is_file():
                            continue
                        st = ent.stat()
                    except OSError:
                        continue
                    if st.st_size <= 0:
                        continue
                    ranked.append((int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9))), ent.name, ent.path))
        except OSError:
            ranked = []
        ranked.sort(key=lambda x: (x[0], x[1]), reverse=True)
        added = 0
        for _mt, _nm, fpath in ranked:
            rp = os.path.realpath(fpath)
            if rp in seen_real:
                continue
            seen_real.add(rp)
            candidates.append(fpath)
            added += 1
            if added >= max_fallback_files:
                break

    for cpath in candidates:
        hist = _extract_train_history_from_single_log(cpath, max_rounds=max_rounds)
        if hist:
            return hist
    return []


def build_state_snapshot(state: Optional[dict], extra: Optional[dict] = None) -> dict:
    """提取脱敏后的实时育成内存状态快照，帮助快速定位状态机/雪原新剧本/事件/器材/商店类 Bug。"""
    if not isinstance(state, dict):
        return {}

    def _compact_int_dict(raw) -> dict[str, int]:
        if not isinstance(raw, dict):
            return {}
        out: dict[str, int] = {}
        for k, v in raw.items():
            if isinstance(v, bool) or not isinstance(v, int):
                continue
            out[str(k)] = v
        return out

    def _compact_train_cmds(raw) -> list[dict]:
        if not isinstance(raw, (list, tuple)):
            return []
        out: list[dict] = []
        for cmd in raw:
            if not isinstance(cmd, dict):
                continue
            item: dict = {}
            gains_compact = _compact_int_dict(cmd.get("gains"))
            if gains_compact:
                item["gains"] = gains_compact
            sg_val = cmd.get("stat_gain") if "stat_gain" in cmd else cmd.get("total_stat_gain")
            if isinstance(sg_val, dict):
                sg_dict = _compact_int_dict(sg_val)
                if sg_dict:
                    item["stat_gain"] = sg_dict
                    item.setdefault("gains", sg_dict)
            elif sg_val is not None and not isinstance(sg_val, bool):
                try:
                    item["stat_gain"] = int(sg_val)
                except (TypeError, ValueError):
                    pass
            elif gains_compact:
                item["stat_gain"] = sum(gains_compact.values())
            for dst, src_keys in (
                ("idx", ("idx",)),
                ("ps", ("ps",)),
                ("fail_rate", ("fail_rate",)),
                ("sup_cnt", ("sup_cnt", "sup_count")),
                ("crit_cnt", ("crit_cnt", "rainbow_count")),
            ):
                for sk in src_keys:
                    val = cmd.get(sk)
                    if val is not None and not isinstance(val, bool):
                        try:
                            item[dst] = int(val)
                        except (TypeError, ValueError):
                            pass
                        break
            for sk in ("is_mgr", "is_manager"):
                if sk in cmd and cmd.get(sk) is not None:
                    item["is_mgr"] = bool(cmd.get(sk))
                    break
            for tbl_key in ("currency_tbl", "npc_currency_tbl"):
                if isinstance(cmd.get(tbl_key), dict):
                    item[tbl_key] = _compact_int_dict(cmd.get(tbl_key))
            if item:
                out.append(item)
        return out

    def _compact_gasha_ocr_items(raw) -> list[dict]:
        if not isinstance(raw, (list, tuple)):
            return []
        out: list[dict] = []
        for it in raw:
            if not isinstance(it, dict):
                continue
            item: dict = {}
            for k in ("slot", "cfg_id"):
                val = it.get(k)
                if val is not None and not isinstance(val, bool):
                    try:
                        item[k] = int(val)
                    except (TypeError, ValueError):
                        pass
            if "enhanced" in it and it.get("enhanced") is not None:
                item["enhanced"] = bool(it.get("enhanced"))
            if item:
                out.append(item)
        return out

    extra_dict = dict(extra) if isinstance(extra, dict) else {}
    raw_train_cmds = extra_dict.pop("last_train_cmds", state.get("last_train_cmds"))
    raw_train_history = extra_dict.pop("recent_train_history", state.get("recent_train_history"))
    raw_gasha_ocr = extra_dict.pop("gasha_ocr_items", state.get("gasha_ocr_items"))

    chapter_cfg_id = int(state.get("chapter_cfg_id") or 5)
    b_data = state.get("blizzard_data")
    b_opts = b_data.get("option_list") if isinstance(b_data, dict) else None
    blizzard_opt_cnt = (
        len(b_opts) if isinstance(b_opts, (list, tuple)) else int(state.get("blizzard_option_count") or 0)
    )
    lamp_fired = sorted(
        (int(x) if str(x).isdigit() else str(x) for x in (state.get("lamp_fired_events") or ())),
        key=lambda v: str(v),
    )

    snap = {
        "chapter_cfg_id": chapter_cfg_id,
        "round": int(state.get("round") or 0),
        "exp_round": int(state.get("exp_round") or 0),
        "round_type": int(state.get("round_type") or 1),
        "edu_state_id": int(state.get("edu_state_id") or 0),
        "ps": int(state.get("ps") or 0),
        "ps_max": int(state.get("ps_max") or 130),
        "gold": int(state.get("gold") or 0),
        "props": _compact_int_dict(state.get("props")),
        "prop_max": _compact_int_dict(state.get("prop_max")),
        "last_train_cmds": _compact_train_cmds(raw_train_cmds),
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
        "store_feature_open": bool(state.get("store_feature_open", False)),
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
        "gasha_group_refresh_cnt": state.get("gasha_group_refresh_cnt"),
        "waka_refresh_used_weeks": sorted(
            int(x) for x in (state.get("waka_refresh_used_weeks") or ()) if str(x).isdigit()
        ),
        "story_visual_ocr": (
            {
                "ev_id": str(state["story_visual_ocr"].get("ev_id") or ""),
                "layout_key": str(state["story_visual_ocr"].get("layout_key") or ""),
                "branches": dict(state["story_visual_ocr"].get("branches") or {}),
                "options_debug": list(state["story_visual_ocr"].get("options_debug") or []),
            }
            if isinstance(state.get("story_visual_ocr"), dict)
            else None
        ),
        "ycjm_scene": str(state.get("ycjm_scene") or ""),
        "active_ui_views": sorted(str(v) for v in (state.get("active_ui_views") or [])),
        # 新赛季「雪原越冬合训」状态字段（老剧本保持安全零值）
        "building_total_level": int(state.get("building_total_level") or 0),
        "building_levels": {str(k): int(v) for k, v in (state.get("building_levels") or {}).items()},
        "building_materials": {str(k): int(v) for k, v in (state.get("building_materials") or {}).items()},
        "has_lamp": bool(state.get("has_lamp", False)),
        "lamp_trammel": int(state.get("lamp_trammel") or 0),
        "lamp_fired_events": lamp_fired,
        "blizzard_option_count": blizzard_opt_cnt,
    }
    gasha_ocr_compact = _compact_gasha_ocr_items(raw_gasha_ocr)
    if gasha_ocr_compact:
        snap["gasha_ocr_items"] = gasha_ocr_compact
    recent_hist_compact = _compact_recent_train_history(raw_train_history, max_rounds=5)
    if recent_hist_compact:
        snap["recent_train_history"] = recent_hist_compact
    if chapter_cfg_id in (6, 7) or state.get("temperature") is not None:
        snap["temperature"] = state.get("temperature")
        snap["temperature_tier"] = str(state.get("temperature_tier") or "")
        snap["witch_burst"] = bool(state.get("witch_burst", False))
    enh_lv = state.get("season_enhance_total_lv")
    enh_lv_inf = state.get("season_enhance_total_lv_inferred")
    if enh_lv is not None and not isinstance(enh_lv, bool):
        try:
            snap["season_enhance_total_lv"] = int(enh_lv)
        except (TypeError, ValueError):
            pass
    if enh_lv_inf is not None and not isinstance(enh_lv_inf, bool):
        try:
            snap["season_enhance_total_lv_inferred"] = int(enh_lv_inf)
        except (TypeError, ValueError):
            pass
    raw_gt = state.get("active_gold_task")
    if isinstance(raw_gt, dict) and raw_gt:
        gt_out: dict = {}
        for k in ("id", "target", "progress", "left_round", "deadline_round", "status"):
            val = raw_gt.get(k)
            if val is not None and not isinstance(val, bool):
                try:
                    gt_out[k] = int(val)
                except (TypeError, ValueError):
                    pass
        if gt_out:
            snap["active_gold_task"] = gt_out
    try:
        import local_ocr as _local_ocr

        _od = _local_ocr.get_ocr_diagnostics()
        snap["ocr_diag"] = {
            "platform": str(_od.get("platform") or ""),
            "backend": str(_od.get("backend") or ""),
            "backend_failed": bool(_od.get("backend_failed", False)),
            "language_unavailable": bool(_od.get("language_unavailable", False)),
            "persistent_worker_ready": bool(_od.get("persistent_worker_ready", False)),
            "last_error": str(_od.get("last_error") or ""),
            "last_failure": str(_od.get("last_failure") or ""),
            "disabled_reason": str(_od.get("disabled_reason") or ""),
            "worker_last_error": str(_od.get("worker_last_error") or ""),
            "calls": int(_od.get("calls") or 0),
            "ok_calls": int(_od.get("ok_calls") or 0),
            "fail_calls": int(_od.get("fail_calls") or 0),
        }
    except Exception:
        pass

    # 编队主角色 / 商店详情 / 雪原扭蛋链条 OCR 诊断（白名单紧凑提取，仅非空时写入）
    raw_form_ocr = extra_dict.pop("formation_main_char_ocr_diag", state.get("_formation_main_char_ocr_diag"))
    if isinstance(raw_form_ocr, dict) and raw_form_ocr:
        f_out: dict = {}
        for k in ("seq", "char_id", "prev_char_id", "elapsed_ms"):
            val = raw_form_ocr.get(k)
            if val is not None and not isinstance(val, bool):
                try:
                    f_out[k] = int(val)
                except (TypeError, ValueError):
                    pass
        if "ok" in raw_form_ocr and raw_form_ocr.get("ok") is not None:
            f_out["ok"] = bool(raw_form_ocr.get("ok"))
        for k in ("char_name", "match_method"):
            val = raw_form_ocr.get(k)
            if isinstance(val, str) and val.strip():
                f_out[k] = val.strip()[:48]
        if f_out:
            snap["formation_main_char_ocr_diag"] = f_out

    raw_store_ocr = extra_dict.pop("store_ocr_diag", state.get("_store_ocr_diag"))
    if isinstance(raw_store_ocr, dict) and raw_store_ocr:
        s_out: dict = {}
        for item_id, entry in list(raw_store_ocr.items())[:12]:
            if not isinstance(entry, dict):
                continue
            row: dict = {}
            for k in ("name", "cat", "mode", "reason"):
                val = entry.get(k)
                if isinstance(val, str) and val.strip():
                    row[k] = val.strip()[:64]
            if "confidence" in entry and entry.get("confidence") is not None and not isinstance(entry.get("confidence"), bool):
                try:
                    row["confidence"] = round(float(entry["confidence"]), 3)
                except (TypeError, ValueError):
                    pass
            if "approx" in entry and entry.get("approx") is not None:
                row["approx"] = bool(entry.get("approx"))
            if row:
                s_out[str(item_id)] = row
        if s_out:
            snap["store_ocr_diag"] = s_out

    raw_gasha_learned = extra_dict.pop("gasha_blizzard_learned_diag", state.get("_gasha_blizzard_learned_diag"))
    if isinstance(raw_gasha_learned, dict) and raw_gasha_learned:
        g_out: dict = {}
        for cfg_k, entry in list(raw_gasha_learned.items())[:12]:
            if not isinstance(entry, dict):
                continue
            row = {}
            for k in ("orig_cfg_id", "base_cfg_id", "price"):
                val = entry.get(k)
                if val is not None and not isinstance(val, bool):
                    try:
                        row[k] = int(val)
                    except (TypeError, ValueError):
                        pass
            for k in ("tier_color", "reason", "title"):
                val = entry.get(k)
                if isinstance(val, str) and val.strip():
                    row[k] = val.strip()[:64]
            if row:
                g_out[str(cfg_k)] = row
        if g_out:
            snap["gasha_blizzard_learned_diag"] = g_out

    raw_cd = extra_dict.pop("crowd_dict_overlay", None)
    cd_summary = _extract_crowd_dict_summary(raw_cd, base_dir=pc.BASE_DIR)
    if cd_summary:
        snap["crowd_dict_overlay"] = cd_summary

    if extra_dict:
        snap.update(extra_dict)
    return _sanitize_recursive(snap)


def _extract_crowd_dict_summary(
    crowd_dict_status: Optional[dict] = None,
    *,
    base_dir: Optional[str] = None,
    hud_config: Optional[dict] = None,
) -> dict:
    """
    提取众包词典叠加层摘要（严禁反向 import crowd_dict 以保持公开 src/ 严格 DAG 无环）：
    - 优先消费上层注入的 `crowd_dict.get_overlay_status()`；
    - 未注入时纯只读解析本地 `data/cache/community_dict_overlay.json` 兜底。
    """
    out: dict = {}
    if isinstance(crowd_dict_status, dict) and crowd_dict_status:
        out = {
            "dict_version": str(crowd_dict_status.get("dict_version") or ""),
            "source": str(crowd_dict_status.get("source") or ""),
            "ingest_enabled": bool(crowd_dict_status.get("ingest_enabled", False)),
            "ingest_paused": bool(crowd_dict_status.get("ingest_paused", False)),
            "min_client_version": str(crowd_dict_status.get("min_client_version") or ""),
            "published_at": str(crowd_dict_status.get("published_at") or ""),
            "store_blizzard_count": int(crowd_dict_status.get("store_blizzard_count") or 0),
            "store_ch5_count": int(crowd_dict_status.get("store_ch5_count") or 0),
            "gasha_count": int(crowd_dict_status.get("gasha_count") or 0),
            "last_refresh_ts": crowd_dict_status.get("last_refresh_ts"),
            "last_refresh_result": str(crowd_dict_status.get("last_refresh_result") or ""),
        }
    else:
        root = str(base_dir or pc.BASE_DIR or "")
        ov_fp = os.path.join(root, "data", "cache", "community_dict_overlay.json") if root else ""
        try:
            ov = _read_json_bounded(ov_fp, 256 * 1024)
            if isinstance(ov, dict) and "_skipped_too_large_bytes" not in ov:
                si = ov.get("store_items") if isinstance(ov.get("store_items"), dict) else {}
                blizz = si.get("blizzard") if isinstance(si.get("blizzard"), dict) else {}
                ch5 = si.get("ch5") if isinstance(si.get("ch5"), dict) else {}
                gasha = ov.get("blizzard_gashapon") if isinstance(ov.get("blizzard_gashapon"), dict) else {}
                out = {
                    "dict_version": str(ov.get("dict_version") or ""),
                    "source": "cache_file",
                    "ingest_enabled": bool(ov.get("ingest_enabled", False)),
                    "ingest_paused": False,
                    "min_client_version": str(ov.get("min_client_version") or ""),
                    "published_at": str(ov.get("published_at") or ""),
                    "store_blizzard_count": len(blizz),
                    "store_ch5_count": len(ch5),
                    "gasha_count": len(gasha),
                    "last_refresh_ts": None,
                    "last_refresh_result": "",
                }
        except Exception:
            out = {}
    if out and isinstance(hud_config, dict):
        out["cfg_enabled"] = hud_config.get("crowd_dict_enabled")
        out["cfg_pull_enabled"] = hud_config.get("crowd_dict_pull_enabled")
    return out


_HUD_CONFIG_SAFE_SCALARS: tuple[str, ...] = (
    "schema_version",
    "diegetic_mode",
    "strategy_name",
    "skill_mode",
    "note_scan_min_rank",
    "follow_game_focus",
    "minimize_to_tray",
    "auto_check_updates",
    "show_changelog_after_update",
    "last_seen_changelog_version",
    "crowd_dict_enabled",
    "crowd_dict_prompted",
    "crowd_dict_pull_enabled",
)


def sanitize_hud_config(hud_config: Optional[dict], *, include_positions: bool = True) -> dict:
    """按显式白名单脱敏导出 hud_config（绝不泄露 crowd_dict_install_salt 等私密键）。"""
    if not isinstance(hud_config, dict):
        return {}
    safe_cfg: dict = {
        "diegetic_mode": bool(hud_config.get("diegetic_mode", True)),
        "recommendations": dict(hud_config.get("recommendations") or {}),
        "focus": dict(hud_config.get("focus") or {}),
    }
    for k in _HUD_CONFIG_SAFE_SCALARS:
        if k == "diegetic_mode":
            continue
        if k in hud_config:
            safe_cfg[k] = hud_config[k]
    if include_positions and isinstance(hud_config.get("hud_positions"), dict):
        safe_cfg["hud_positions"] = dict(hud_config["hud_positions"])
    return _sanitize_recursive(safe_cfg)


_LIVE_SCAN_HUD_SAFE_KEYS: tuple[str, ...] = (
    "kind",
    "active",
    "phase_state",
    "active_view",
    "active_tab",
    "total_cards",
    "rainbow_count",
    "red_count",
    "gold_count",
    "min_rank",
    "continuity_broken",
    "mixed_order_detected",
    "three_lights",
    "ssr_count",
    "new_count",
    "reached_sr_boundary",
    "cutoff_tier",
    "min_score",
    "card_count",
    "in_team_count",
    "cutoff_reached",
    "bottom_reached",
    "filter_active",
    "updated_at",
    "expires_at",
)


def _read_json_bounded(path: str, max_bytes: int) -> Optional[dict]:
    if not path or not os.path.isfile(path):
        return None
    if os.path.getsize(path) > max_bytes:
        return {"_skipped_too_large_bytes": int(os.path.getsize(path))}
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    return data if isinstance(data, dict) else None


def build_scan_and_pool_diagnostic(
    *,
    base_dir: Optional[str] = None,
    log_dir: str = "",
    hud_config: Optional[dict] = None,
    crowd_dict_status: Optional[dict] = None,
) -> dict:
    """
    构建扫描/资产池/众包词典/日志排序的纯只读匿名诊断摘要：
    - 严禁导出任何原始好友名、nickname_bindings、borrow_lenders、role_id、role_name 或本机路径；
    - 严禁触碰 log_index.sqlite 或 data/battles/ 等重型目录；
    - 每个子块独立 try/except 隔离，单个文件损坏绝不影响主反馈链路。
    """
    root = str(base_dir or pc.BASE_DIR or "")
    data_dir = os.path.join(root, "data") if root else ""
    out: dict = {}

    note_scanned_names: set[str] = set()
    equip_scanned_names: set[str] = set()

    # 1. 实时扫描 HUD 状态（data/live_scan_hud_state.json）
    try:
        lsh_fp = os.path.join(data_dir, "live_scan_hud_state.json") if data_dir else ""
        lsh = _read_json_bounded(lsh_fp, 64 * 1024)
        if isinstance(lsh, dict):
            if "_skipped_too_large_bytes" in lsh:
                out["live_scan_hud"] = lsh
            else:
                compact_lsh = {k: lsh[k] for k in _LIVE_SCAN_HUD_SAFE_KEYS if k in lsh}
                if compact_lsh:
                    out["live_scan_hud"] = compact_lsh
    except Exception as e:
        out["live_scan_hud"] = {"_err": type(e).__name__}

    # 2. 笔记池匿名结构摘要（data/note_pool.json，绝不泄露好友名/指纹/绑定表）
    try:
        np_fp = os.path.join(data_dir, "note_pool.json") if data_dir else ""
        np_data = _read_json_bounded(np_fp, 6 * 1024 * 1024)
        if isinstance(np_data, dict):
            if "_skipped_too_large_bytes" in np_data:
                out["note_pool"] = np_data
            else:
                own_notes = np_data.get("own_notes")
                borrowed_notes = np_data.get("borrowed_notes")
                own_iter = (
                    own_notes.values()
                    if isinstance(own_notes, dict)
                    else (own_notes if isinstance(own_notes, list) else ())
                )
                borrowed_iter = (
                    borrowed_notes.values()
                    if isinstance(borrowed_notes, dict)
                    else (borrowed_notes if isinstance(borrowed_notes, list) else ())
                )
                own_cnt = len(own_notes) if isinstance(own_notes, (dict, list)) else 0
                borrowed_cnt = len(borrowed_notes) if isinstance(borrowed_notes, (dict, list)) else 0
                ch_counts: dict[str, int] = {"guild": 0, "friend": 0, "both": 0, "unknown": 0}
                for bn in borrowed_iter:
                    if not isinstance(bn, dict):
                        continue
                    srcs = bn.get("borrow_sources")
                    src_set = {str(s).strip().lower() for s in srcs} if isinstance(srcs, list) else set()
                    has_g = "guild" in src_set
                    has_f = "friend" in src_set
                    if has_g and has_f:
                        ch_counts["both"] += 1
                    elif has_g:
                        ch_counts["guild"] += 1
                    elif has_f:
                        ch_counts["friend"] += 1
                    else:
                        ch_counts["unknown"] += 1
                _ = own_iter

                scanned_logs = np_data.get("scanned_logs")
                latest_np_mt = 0.0
                if isinstance(scanned_logs, dict):
                    note_scanned_names = {os.path.basename(str(k)) for k in scanned_logs.keys()}
                    for meta_v in scanned_logs.values():
                        if isinstance(meta_v, dict):
                            try:
                                latest_np_mt = max(latest_np_mt, float(meta_v.get("mtime") or 0))
                            except (TypeError, ValueError):
                                pass

                sweeps_out: dict = {}
                raw_sweeps = np_data.get("bucket_sweeps")
                if isinstance(raw_sweeps, dict):
                    for bk in ("own", "friend", "guild"):
                        bv = raw_sweeps.get(bk)
                        if isinstance(bv, dict):
                            sweeps_out[bk] = {
                                "date": str(bv.get("date") or ""),
                                "mtime": bv.get("mtime"),
                                "count": int(bv.get("count") or 0),
                            }

                fresh_out: dict = {}
                raw_fresh = np_data.get("freshness")
                if isinstance(raw_fresh, dict):
                    fresh_out["state"] = str(raw_fresh.get("state") or "")
                    fresh_out["dirty_count"] = int(raw_fresh.get("dirty_count") or 0)
                    dr = raw_fresh.get("dirty_reasons")
                    if isinstance(dr, list) and dr:
                        fresh_out["dirty_reasons"] = [str(x)[:80] for x in dr[:5]]
                    raw_fb = raw_fresh.get("buckets")
                    if isinstance(raw_fb, dict):
                        fb_out = {}
                        for bk in ("own", "friend", "guild"):
                            bv = raw_fb.get(bk)
                            if isinstance(bv, dict):
                                fb_out[bk] = {
                                    "state": str(bv.get("state") or ""),
                                    "last_sweep_date": str(bv.get("last_sweep_date") or ""),
                                    "last_sweep_mtime": bv.get("last_sweep_mtime"),
                                }
                        if fb_out:
                            fresh_out["buckets"] = fb_out

                dirty_ev = np_data.get("dirty_events")
                recent_dirty = []
                if isinstance(dirty_ev, list):
                    for ev in dirty_ev[-5:]:
                        if isinstance(ev, dict):
                            recent_dirty.append({
                                "event": str(ev.get("event") or "")[:48],
                                "label": str(ev.get("label") or "")[:64],
                                "mtime": ev.get("mtime"),
                            })

                out["note_pool"] = {
                    "own_count": own_cnt,
                    "borrowed_count": borrowed_cnt,
                    "borrowed_by_channel": ch_counts,
                    "owned_actors_count": len(np_data.get("owned_actors") or []),
                    "archived_count": len(np_data.get("archived_ids") or []),
                    "soft_archived_own_count": len(np_data.get("soft_archived_own") or []),
                    "soft_archived_borrowed_count": len(np_data.get("soft_archived_borrowed") or []),
                    "min_kept_rank": np_data.get("min_kept_rank"),
                    "scanned_logs_count": len(scanned_logs) if isinstance(scanned_logs, dict) else 0,
                    "latest_scanned_mtime": round(latest_np_mt, 2) if latest_np_mt else 0,
                    "last_authoritative_sweep_mtime": np_data.get("last_authoritative_sweep_mtime"),
                    "settlement_auto_captured_mtime": np_data.get("settlement_auto_captured_mtime"),
                    "bucket_sweeps": sweeps_out,
                    "freshness": fresh_out,
                    "dirty_events_count": len(dirty_ev) if isinstance(dirty_ev, list) else 0,
                    "recent_dirty_events": recent_dirty,
                }
    except Exception as e:
        out["note_pool"] = {"_err": type(e).__name__}

    # 3. 器材池匿名结构摘要（data/equip_pool.json，绝不泄露 borrow_lenders）
    try:
        ep_fp = os.path.join(data_dir, "equip_pool.json") if data_dir else ""
        ep_data = _read_json_bounded(ep_fp, 2 * 1024 * 1024)
        if isinstance(ep_data, dict):
            if "_skipped_too_large_bytes" in ep_data:
                out["equip_pool"] = ep_data
            else:
                ep_scanned = ep_data.get("scanned_logs")
                if isinstance(ep_scanned, dict):
                    equip_scanned_names = {os.path.basename(str(k)) for k in ep_scanned.keys()}
                raw_unk = ep_data.get("unknown_cfg_ids")
                unk_ids = [int(x) for x in (raw_unk or [])[:30] if str(x).isdigit()] if isinstance(raw_unk, list) else []
                mo = ep_data.get("manual_overrides") if isinstance(ep_data.get("manual_overrides"), dict) else {}
                ep_fresh = ep_data.get("freshness") if isinstance(ep_data.get("freshness"), dict) else {}
                out["equip_pool"] = {
                    "schema_version": ep_data.get("schema_version"),
                    "owned_count": len(ep_data.get("owned_cards") or {}),
                    "borrowed_count": len(ep_data.get("borrowed_cards") or {}),
                    "total_owned_card_ids_in_cache": ep_data.get("total_owned_card_ids_in_cache"),
                    "scanned_logs_count": len(ep_scanned) if isinstance(ep_scanned, dict) else 0,
                    "unknown_cfg_ids": unk_ids,
                    "manual_override_counts": {
                        "owned": len(mo.get("owned_cfg_ids") or []),
                        "excluded": len(mo.get("excluded_cfg_ids") or []),
                    },
                    "dirty_events_count": len(ep_data.get("dirty_events") or []),
                    "last_authoritative_sweep_mtime": ep_data.get("last_authoritative_sweep_mtime"),
                    "freshness": {
                        "state": str(ep_fresh.get("state") or ""),
                        "dirty_count": int(ep_fresh.get("dirty_count") or 0),
                        "dirty_reasons": [str(x)[:80] for x in (ep_fresh.get("dirty_reasons") or [])[:5]],
                    },
                }
    except Exception as e:
        out["equip_pool"] = {"_err": type(e).__name__}

    # 4. 阵容成品卡池匿名摘要（data/roster_pool.json）
    try:
        rp_fp = os.path.join(data_dir, "roster_pool.json") if data_dir else ""
        rp_data = _read_json_bounded(rp_fp, 2 * 1024 * 1024)
        if isinstance(rp_data, dict):
            if "_skipped_too_large_bytes" in rp_data:
                out["roster_pool"] = rp_data
            else:
                dr_list = rp_data.get("dirty_reasons")
                recent_rp_dirty = []
                if isinstance(dr_list, list):
                    for item in dr_list[-5:]:
                        if isinstance(item, dict):
                            recent_rp_dirty.append({
                                "reason": str(item.get("reason") or "")[:64],
                                "ts": item.get("ts"),
                            })
                        else:
                            recent_rp_dirty.append({"reason": str(item)[:64]})
                out["roster_pool"] = {
                    "schema_version": rp_data.get("schema_version"),
                    "updated_at": rp_data.get("updated_at"),
                    "active_count": len(rp_data.get("active_roster") or []),
                    "archived_count": len(rp_data.get("archived_roster") or []),
                    "authoritative_sweep_ts": rp_data.get("authoritative_sweep_ts"),
                    "authoritative_cutoff_tier": rp_data.get("authoritative_cutoff_tier"),
                    "authoritative_min_score": rp_data.get("authoritative_min_score"),
                    "dirty": bool(rp_data.get("dirty", False)),
                    "dirty_reasons_count": len(dr_list) if isinstance(dr_list, list) else 0,
                    "recent_dirty_reasons": recent_rp_dirty,
                }
    except Exception as e:
        out["roster_pool"] = {"_err": type(e).__name__}

    # 5. 多账号注册表匿名状态（data/profiles/profiles.json，绝不输出 role_id/role_name）
    try:
        pf_fp = os.path.join(data_dir, "profiles", "profiles.json") if data_dir else ""
        pf_data = _read_json_bounded(pf_fp, 128 * 1024)
        if isinstance(pf_data, dict) and "_skipped_too_large_bytes" not in pf_data:
            raw_profiles = pf_data.get("profiles")
            primary_id = str(pf_data.get("primary_role_id") or "").strip()
            active_id = str(pf_data.get("active_profile_id") or "").strip()
            out["profiles"] = {
                "schema_version": pf_data.get("schema_version"),
                "profile_count": len(raw_profiles) if isinstance(raw_profiles, dict) else 0,
                "auto_switch_on_login": bool(pf_data.get("auto_switch_on_login", False)),
                "has_primary": bool(primary_id),
                "is_active_primary": bool(
                    not active_id
                    or active_id.lower() == "default"
                    or (primary_id and active_id == primary_id)
                ),
            }
    except Exception as e:
        out["profiles"] = {"_err": type(e).__name__}

    # 6. 众包公共词典本地叠加层状态（优先消费上层注入，兜底纯只读本地缓存，零循环依赖）
    try:
        cd_out = _extract_crowd_dict_summary(
            crowd_dict_status,
            base_dir=root,
            hud_config=hud_config,
        )
        if cd_out:
            out["crowd_dict"] = cd_out
    except Exception as e:
        out["crowd_dict"] = {"_err": type(e).__name__}

    # 7. 游戏日志目录纯 stat 元数据体检（不读文件内容；检测跨年/mtime 排序差异）
    try:
        eff_log_dir = str(log_dir or "").strip()
        if eff_log_dir and os.path.isdir(eff_log_dir):
            entries: list[tuple[int, str, int]] = []
            with os.scandir(eff_log_dir) as it:
                for ent in it:
                    if not ent.name.lower().endswith(".txt"):
                        continue
                    try:
                        if not ent.is_file():
                            continue
                        st_f = ent.stat()
                        entries.append((int(st_f.st_mtime_ns), ent.name, int(st_f.st_size)))
                    except OSError:
                        continue
            if entries:
                by_mtime = sorted(entries, key=lambda x: (x[0], x[1]), reverse=True)
                by_lex = sorted(entries, key=lambda x: x[1], reverse=True)
                recent_meta = []
                for mt_ns, nm, sz in by_mtime[:5]:
                    try:
                        mt_iso = datetime.fromtimestamp(mt_ns / 1e9).strftime("%Y-%m-%d %H:%M:%S")
                    except Exception:
                        mt_iso = ""
                    recent_meta.append({
                        "name": nm,
                        "size_bytes": sz,
                        "mtime_iso": mt_iso,
                        "in_note_scanned": nm in note_scanned_names,
                        "in_equip_scanned": nm in equip_scanned_names,
                    })
                out["log_files_meta"] = {
                    "total_txt_count": len(entries),
                    "lex_vs_mtime_mismatch": bool(by_mtime[0][1] != by_lex[0][1]),
                    "recent_logs": recent_meta,
                }
    except Exception as e:
        out["log_files_meta"] = {"_err": type(e).__name__}

    # 8. 脱敏核心配置摘要（不含 hud_positions 坐标表，省直投预算）
    if isinstance(hud_config, dict) and hud_config:
        out["hud_config"] = sanitize_hud_config(hud_config, include_positions=False)

    return _sanitize_recursive(out)


def _trim_state_snapshot_for_category(state_snapshot: dict, category_key: str) -> dict:
    """识别类反馈在未开局默认空态下剔除零值育成占位字段，把预算留给扫描与 OCR 现场。"""
    if not isinstance(state_snapshot, dict) or not state_snapshot:
        return {}
    if category_key != "recognition":
        return dict(state_snapshot)
    is_idle_edu = (
        int(state_snapshot.get("round") or 0) <= 1
        and not state_snapshot.get("last_train_cmds")
        and state_snapshot.get("main_char_id") is None
        and int(state_snapshot.get("gold") or 0) == 0
        and not state_snapshot.get("store_items")
    )
    if not is_idle_edu:
        return dict(state_snapshot)
    drop_idle_keys = {
        "props",
        "prop_max",
        "last_train_cmds",
        "supactor_cfg_ids",
        "supactor_trammel",
        "focus_levels",
        "train_counts",
        "store_items",
        "building_levels",
        "building_materials",
        "waka_refresh_used_weeks",
        "gasha_dirty_slots",
        "lamp_fired_events",
        "active_states",
    }
    trimmed = {k: v for k, v in state_snapshot.items() if k not in drop_idle_keys}
    trimmed["_idle_edu_fields_omitted"] = True
    return trimmed


def _compact_json_for_budget(obj: dict, max_chars: int) -> str:
    """
    在字符预算内序列化 JSON：超限时先切紧凑排版，再按优先级裁剪可丢弃大字段，
    绝不从字符串中间硬切破坏 JSON 结构。
    """
    safe_obj = _sanitize_recursive(obj)
    pretty = json.dumps(safe_obj, indent=2, ensure_ascii=False)
    if len(pretty) <= max_chars:
        return pretty

    compact = json.dumps(safe_obj, ensure_ascii=False, separators=(",", ":"))
    if len(compact) <= max_chars:
        return compact

    shrunk = dict(safe_obj)
    # 逐级瘦身次要大块
    if isinstance(shrunk.get("story_visual_ocr"), dict) and "options_debug" in shrunk["story_visual_ocr"]:
        sv = dict(shrunk["story_visual_ocr"])
        sv.pop("options_debug", None)
        shrunk["story_visual_ocr"] = sv
        shrunk["_budget_trimmed"] = True
        compact = json.dumps(shrunk, ensure_ascii=False, separators=(",", ":"))
        if len(compact) <= max_chars:
            return compact

    for big_k in ("store_ocr_diag", "gasha_blizzard_learned_diag", "active_ui_views", "recent_train_history", "last_train_cmds"):
        val = shrunk.get(big_k)
        if big_k == "recent_train_history" and isinstance(val, list) and len(val) > 3:
            shrunk[big_k] = val[-3:]
            shrunk["_budget_trimmed"] = True
        elif isinstance(val, list) and len(val) > 4:
            shrunk[big_k] = val[:4]
            shrunk["_budget_trimmed"] = True
        elif isinstance(val, dict) and len(val) > 4:
            shrunk[big_k] = dict(list(val.items())[:4])
            shrunk["_budget_trimmed"] = True
        compact = json.dumps(shrunk, ensure_ascii=False, separators=(",", ":"))
        if len(compact) <= max_chars:
            return compact

    # 极端兜底：按序列化大小从大到小移除超额键，保证 JSON 语法 100% 有效
    while len(compact) > max_chars and len(shrunk) > 2:
        largest_k = max(
            (k for k in shrunk.keys() if k != "_budget_trimmed"),
            key=lambda k: len(json.dumps(shrunk[k], ensure_ascii=False, separators=(",", ":"))),
        )
        shrunk.pop(largest_k, None)
        shrunk["_budget_trimmed"] = True
        compact = json.dumps(shrunk, ensure_ascii=False, separators=(",", ":"))
    return compact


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

    strat_str = str(ctx.get("strategy") or "training_flow").strip() or "training_flow"
    is_custom_strat = bool(ctx.get("is_custom_strategy", strat_str.lower().startswith("custom:")))
    base_strat = str(ctx.get("base_strategy") or "").strip() or None
    is_http_scorer = bool(ctx.get("is_http_scorer", False))
    http_nodes_raw = ctx.get("http_scorer_nodes") if is_http_scorer else []
    http_nodes = [str(n).strip() for n in (http_nodes_raw or ()) if isinstance(n, str) and str(n).strip()]
    raw_http_port = ctx.get("http_scorer_port") if is_http_scorer else None
    http_port = int(raw_http_port) if (isinstance(raw_http_port, int) and not isinstance(raw_http_port, bool) and 1 <= raw_http_port <= 65535) else None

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
        "strategy": strat_str,
        "is_custom_strategy": is_custom_strat,
        "base_strategy": base_strat,
        "is_http_scorer": is_http_scorer,
        "http_scorer_nodes": http_nodes,
        "http_scorer_port": http_port,
        "focus_stat": ctx.get("focus_stat"),
        "focus_bonus": ctx.get("focus_bonus"),
        "active_view_mode": ctx.get("active_view_mode") or "unknown",
        "last_active_view_mode": str(ctx.get("last_active_view_mode") or "").strip(),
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


def extract_compact_run_log(log_path: str, max_chars: int = 24000, *, category_key: str = "") -> str:
    """
    从最新游戏日志提取高密度脱敏协议日志（几十 MB -> 10～24 KB）：
    - 常规育成场景：从最后一次开局锚点 (education.cs_start_education) 起，剥离 Unity/XLua 堆栈与心跳噪声；
    - `recognition` 识别/扫描分类或大厅无开局锚点日志：自动纳入笔记/协会/好友/器材/阵容扫描协议关键词，
      避免再出现大厅反馈仅捞到几行无关日志的盲区。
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

        is_recognition = str(category_key or "").strip().lower() == "recognition"
        idx = chunk.rfind(anchor)
        if is_recognition:
            # 识别/扫描类反馈可能发生在大厅或切回主界面，取尾部最多 2 MB 覆盖完整扫描过程
            sub_bytes = chunk[-min(len(chunk), 2 * 1024 * 1024) :]
        elif idx != -1:
            line_start = chunk.rfind(b"\n", 0, idx)
            sub_bytes = chunk[line_start + 1 if line_start != -1 else idx :]
        else:
            # 无开局锚点时取尾部最多 1 MB
            sub_bytes = chunk[-min(len(chunk), 1024 * 1024) :]

        include_scan_kw = is_recognition or (idx == -1)
        active_keywords = (
            _COMPACT_LOG_KEEP_KEYWORDS + _COMPACT_LOG_SCAN_KEYWORDS
            if include_scan_kw
            else _COMPACT_LOG_KEEP_KEYWORDS
        )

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
            if any(kw in s for kw in active_keywords):
                line_lim = 800 if ("skill_list" in s or "team_building" in s) else 240
                kept.append(sanitize_text(s[:line_lim]))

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
    scan_diag: Optional[dict] = None,
    include_scan_diag: bool = True,
    category_key: str = "",
    log_dir: str = "",
    screenshot_bytes: bytes = b"",
    screenshot_mime: str = "",
    crowd_dict_status: Optional[dict] = None,
) -> str:
    """
    一键导出超级脱敏诊断 zip 包：
    - diagnostic_env.json（脱敏环境与窗口信息）
    - state_snapshot.json（脱敏实时内存状态快照，如有）
    - scan_and_pool_diag.json（脱敏扫描/资产池/词典/日志排序体检摘要，如有）
    - edu_log_compact.txt（本局剥离堆栈后的精简关键日志，如有）
    - log_tail_sanitized.txt（最新日志末尾 200 行脱敏片段，如有）
    - runtime_error_sanitized.log（客户端运行异常日志，如有）
    - hud_config_sanitized.json（显式白名单脱敏配置，无本机路径与私密盐）
    - screenshot.png / screenshot.jpg（可选：玩家主动附带或勾选的游戏窗口截图）
    """
    target_dir = out_dir
    if not target_dir:
        desktop = os.path.join(os.path.expanduser("~"), "Desktop")
        target_dir = desktop if os.path.isdir(desktop) else pc.BASE_DIR
    os.makedirs(target_dir, exist_ok=True)

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    zip_path = os.path.join(target_dir, f"hoopcoach_diag_{ts}.zip")

    eff_log_dir = str(log_dir or (os.path.dirname(log_path) if log_path else "")).strip()
    eff_scan_diag = scan_diag
    if eff_scan_diag is None and include_scan_diag:
        try:
            eff_scan_diag = build_scan_and_pool_diagnostic(
                log_dir=eff_log_dir,
                hud_config=hud_config,
                crowd_dict_status=crowd_dict_status,
            )
        except Exception:
            eff_scan_diag = None

    safe_diag = _sanitize_recursive(diag_info or {})
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "diagnostic_env.json",
            json.dumps(safe_diag, indent=2, ensure_ascii=False) + "\n",
        )
        if isinstance(state_snapshot, dict) and state_snapshot:
            snap_to_write = dict(state_snapshot)
            if (
                not snap_to_write.get("recent_train_history")
                and str(category_key or "").strip().lower() not in ("feature", "recognition")
            ):
                try:
                    fb_hist = extract_recent_train_history_from_log(log_path, log_dir=eff_log_dir, max_rounds=5)
                    if fb_hist:
                        snap_to_write["recent_train_history"] = fb_hist
                except Exception:
                    pass
            zf.writestr(
                "state_snapshot.json",
                json.dumps(_sanitize_recursive(snap_to_write), indent=2, ensure_ascii=False) + "\n",
            )
        if isinstance(eff_scan_diag, dict) and eff_scan_diag:
            zf.writestr(
                "scan_and_pool_diag.json",
                json.dumps(_sanitize_recursive(eff_scan_diag), indent=2, ensure_ascii=False) + "\n",
            )
        if isinstance(hud_config, dict):
            safe_cfg = sanitize_hud_config(hud_config, include_positions=True)
            zf.writestr(
                "hud_config_sanitized.json",
                json.dumps(safe_cfg, indent=2, ensure_ascii=False) + "\n",
            )
        compact_txt = extract_compact_run_log(log_path, max_chars=28000, category_key=category_key)
        if compact_txt:
            zf.writestr("edu_log_compact.txt", compact_txt)
        tail_txt = _read_sanitized_log_tail(log_path, max_lines=200)
        if tail_txt:
            zf.writestr("log_tail_sanitized.txt", tail_txt)
        err_txt = _read_sanitized_runtime_error_log(runtime_error_path, max_chars=8000)
        if err_txt:
            zf.writestr("runtime_error_sanitized.log", err_txt)
        if screenshot_bytes:
            shot_name = "screenshot.jpg" if str(screenshot_mime or "").lower() == "image/jpeg" else "screenshot.png"
            zf.writestr(shot_name, bytes(screenshot_bytes))
        elif include_screenshot and game_rect:
            png_bytes = capture_window_screenshot_png(game_rect)
            if png_bytes:
                zf.writestr("screenshot.png", png_bytes)

    return zip_path


def _format_scene_mode_label(safe_d: dict) -> str:
    view_mode = str(safe_d.get("active_view_mode") or "unknown")
    last_view = str(safe_d.get("last_active_view_mode") or "").strip()
    if view_mode == "hidden" and last_view and last_view != "hidden":
        return f"hidden (切窗前: {last_view})"
    return view_mode


def _format_env_lines(diag_info: Optional[dict]) -> str:
    if not diag_info:
        return ""
    safe_d = _sanitize_recursive(diag_info)
    scene_label = _format_scene_mode_label(safe_d)
    strat_disp = f"`{safe_d.get('strategy')}`"
    if safe_d.get("is_custom_strategy"):
        base_s = safe_d.get("base_strategy") or "training_flow"
        if safe_d.get("is_http_scorer"):
            nodes_s = ",".join(safe_d.get("http_scorer_nodes") or ["weekday"])
            port_v = safe_d.get("http_scorer_port")
            port_s = f", port={port_v}" if port_v else ""
            strat_disp = f"`{safe_d.get('strategy')}` (本机HTTP评分 · nodes=`{nodes_s}`{port_s} · 基座=`{base_s}`)"
        else:
            strat_disp = f"`{safe_d.get('strategy')}` (自定义 · 基座=`{base_s}`)"
    elif safe_d.get("is_http_scorer"):
        nodes_s = ",".join(safe_d.get("http_scorer_nodes") or ["weekday"])
        strat_disp = f"`{safe_d.get('strategy')}` (本机HTTP评分 · nodes=`{nodes_s}`)"
    lines = [
        f"- **版本**: `{safe_d.get('version', 'unknown')}` (exe={safe_d.get('frozen_exe')})",
        f"- **系统**: `{safe_d.get('os', 'unknown')}` / Python `{safe_d.get('python', '')}`",
        f"- **屏幕 / DPI**: `{safe_d.get('screen_resolution', '未知')}` @ `{safe_d.get('dpi_scale', 1.0)}x`",
        f"- **游戏客户区**: `{safe_d.get('game_client_size', '未知')}` (比例 `{safe_d.get('game_aspect_ratio')}`, 16:9内容盒 `{safe_d.get('content_box_size')}`)",
        f"- **HUD 状态**: `{safe_d.get('hud_mode', 'unknown')}` | Pillow=`{safe_d.get('pil_available')}` | 焦点跟随=`{safe_d.get('follow_game_focus')}`",
        f"- **策略与场景**: 流派={strat_disp} | 偏科=`{safe_d.get('focus_stat')}`×`{safe_d.get('focus_bonus')}` | 场景=`{scene_label}` (第{safe_d.get('round')}训 / R{safe_d.get('exp_round')})",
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
    clean_desc = sanitize_text((description or "").strip())
    clean_title = sanitize_text((title or "").strip()) or (
        derive_title_from_description(clean_desc, category_key) if clean_desc else "未填标题"
    )
    scene_label = _format_scene_mode_label(safe_d)
    lines = [
        f"{prefix} {clean_title}",
        f"版本：{safe_d.get('version', 'unknown')} | 系统：{safe_d.get('os', '')} | 场景：{scene_label} (第{safe_d.get('round', 0)}训/R{safe_d.get('exp_round', 0)})",
        f"说明：{clean_desc or '（见截图/诊断包）'}",
    ]
    if zip_filename:
        lines.append(f"现场诊断包：{sanitize_text(os.path.basename(zip_filename))}（可一并附带至 GitHub Issue）")
    return "\n".join(lines)


FEEDBACK_DEDUP_TTL_SECONDS = 60.0
_RECENT_SUBMIT_CACHE_MAX = 64
_RECENT_SUBMIT_LOCK = threading.Lock()
_RECENT_SUBMIT_CACHE: dict[tuple[str, str, str, bool], tuple[float, dict]] = {}


def clear_recent_feedback_cache() -> None:
    """清空客户端 60 秒防连点内存缓存（用于单元测试隔离）。"""
    with _RECENT_SUBMIT_LOCK:
        _RECENT_SUBMIT_CACHE.clear()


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
    screenshot_b64: str = "",
    screenshot_mime: str = "",
    source: str = "desktop",
    scan_diag: Optional[dict] = None,
    hud_config: Optional[dict] = None,
    log_dir: str = "",
    crowd_dict_status: Optional[dict] = None,
) -> tuple[bool, dict]:
    """
    通过自建 Cloudflare Worker 免登一键提交结构化脱敏反馈至 GitHub Issue。
    内置 60 秒成功提交指纹缓存（`(category, title.strip(), description.strip())`），静默防手滑连点；
    提交失败绝不写入缓存，确保失败后立即重试不受拦。
    返回 `(ok, result_dict)`：
    - 成功：`ok=True`, `result_dict={"issue_number": ..., "issue_url": ..., ...}`
    - 失败：`ok=False`, `result_dict={"error": ...}`
    """
    base = (worker_url or "").strip().rstrip("/")
    if not base or not base.startswith(("https://", "http://")):
        return False, {"error": "尚未配置合法的反馈中转地址"}

    endpoint = base if base.endswith("/api/feedback") else f"{base}/api/feedback"
    clean_title = sanitize_text((title or "").strip())
    clean_desc = sanitize_text((description or "").strip())
    if not clean_title and not clean_desc:
        return False, {"error": "请先简单写几句内容或标题"}
    if not clean_title:
        clean_title = derive_title_from_description(clean_desc, category_key)

    dedup_key = (
        str(category_key or "").strip(),
        (title or "").strip(),
        (description or "").strip(),
        bool(str(screenshot_b64 or "").strip()),
    )
    now_ts = time.monotonic()
    with _RECENT_SUBMIT_LOCK:
        expired = [k for k, (ts, _res) in _RECENT_SUBMIT_CACHE.items() if now_ts - ts >= FEEDBACK_DEDUP_TTL_SECONDS]
        for k in expired:
            _RECENT_SUBMIT_CACHE.pop(k, None)
        cached = _RECENT_SUBMIT_CACHE.get(dedup_key)
        if cached is not None and (now_ts - cached[0]) < FEEDBACK_DEDUP_TTL_SECONDS:
            hit_res = dict(cached[1])
            hit_res["deduplicated"] = True
            return True, hit_res

    payload: dict = {
        "category": category_key,
        "title": clean_title,
        "description": clean_desc,
        "reporter_note": sanitize_text((reporter_note or "").strip()),
        "source": (str(source or "desktop").strip() or "desktop")[:32],
    }
    if include_diag:
        payload["env_markdown"] = _format_env_lines(diag_info)
        eff_ld = str(log_dir or (os.path.dirname(log_path) if log_path else "")).strip()
        if isinstance(state_snapshot, dict) and state_snapshot:
            trimmed_snap = _trim_state_snapshot_for_category(state_snapshot, category_key)
            if (
                not trimmed_snap.get("recent_train_history")
                and str(category_key or "").strip().lower() not in ("feature", "recognition")
            ):
                try:
                    fb_hist = extract_recent_train_history_from_log(log_path, log_dir=eff_ld, max_rounds=5)
                    if fb_hist:
                        trimmed_snap = dict(trimmed_snap)
                        trimmed_snap["recent_train_history"] = fb_hist
                except Exception:
                    pass
            payload["state_snapshot"] = _compact_json_for_budget(trimmed_snap, 13500)
        eff_scan_diag = scan_diag
        if eff_scan_diag is None and str(category_key or "").strip().lower() != "feature":
            try:
                eff_scan_diag = build_scan_and_pool_diagnostic(
                    log_dir=eff_ld,
                    hud_config=hud_config,
                    crowd_dict_status=crowd_dict_status,
                )
            except Exception:
                eff_scan_diag = None
        if isinstance(eff_scan_diag, dict) and eff_scan_diag:
            payload["scan_diag"] = _compact_json_for_budget(eff_scan_diag, 7800)
        compact_log = extract_compact_run_log(log_path, max_chars=24000, category_key=category_key)
        if compact_log:
            payload["compact_log"] = compact_log
        err_txt = _read_sanitized_runtime_error_log(runtime_error_path, max_chars=5000)
        if err_txt:
            payload["runtime_error"] = err_txt

    shot_b64 = str(screenshot_b64 or "").strip()
    shot_mime = str(screenshot_mime or "").strip().lower()
    if shot_b64.startswith("data:"):
        m_data = re.match(r"^data:(image/[a-zA-Z0-9.+-]+);base64,(.*)$", shot_b64, re.S)
        if m_data:
            if not shot_mime:
                shot_mime = m_data.group(1).strip().lower()
            shot_b64 = m_data.group(2).strip()

    effective_timeout = float(timeout or 15.0)
    if shot_b64:
        if shot_mime not in ("image/jpeg", "image/png"):
            shot_mime = "image/jpeg"
        payload["screenshot_b64"] = shot_b64
        payload["screenshot_mime"] = shot_mime
        effective_timeout = max(effective_timeout, 22.0)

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
            timeout=effective_timeout,
            max_attempts=3,
            connect_timeout=4.5,
            retry_on_read_timeout=False,
        ) as resp:
            body_txt = resp.read().decode("utf-8", errors="ignore")
            data = json.loads(body_txt) if body_txt else {}
            if isinstance(data, dict) and data.get("ok"):
                with _RECENT_SUBMIT_LOCK:
                    if len(_RECENT_SUBMIT_CACHE) >= _RECENT_SUBMIT_CACHE_MAX:
                        oldest_key = min(_RECENT_SUBMIT_CACHE, key=lambda k: _RECENT_SUBMIT_CACHE[k][0])
                        _RECENT_SUBMIT_CACHE.pop(oldest_key, None)
                    _RECENT_SUBMIT_CACHE[dedup_key] = (time.monotonic(), dict(data))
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
    if isinstance(labels, (list, tuple)):
        labels_str = ",".join(str(x) for x in labels if x)
    else:
        labels_str = str(labels or "bug")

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
            "labels": labels_str,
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
    - 1.0x 下保持 580x685（自动报错横幅 580x735）的清爽尺寸；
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


def _pil_to_tk_photo(pil_img, master=None):
    """将 PIL.Image 转为 Tk PhotoImage：优先 PIL.ImageTk，缺失或失败时回退 Tk 8.6 原生 PNG data。"""
    if pil_img is None or tk is None:
        return None
    try:
        from PIL import ImageTk  # type: ignore

        return ImageTk.PhotoImage(pil_img, master=master)
    except Exception:
        pass
    try:
        buf = io.BytesIO()
        pil_img.save(buf, format="PNG")
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        return tk.PhotoImage(data=b64, master=master)
    except Exception:
        return None


def _render_mascot_sticker_image(
    image_path: str = "",
    *,
    size: int = 44,
    bg_hex: str = "#FFFFFF",
    is_dark: bool = False,
):
    """
    2× 超采样抗锯齿渲染看板娘圆角贴纸（有图贴图，无图则绘制精致双色篮球徽章）；
    缺失 Pillow 时返回 None，由调用方优雅降级为轻量 Tk 徽章。
    """
    try:
        from PIL import Image, ImageDraw  # type: ignore
    except Exception:
        return None

    try:
        scale = 2
        offset = 2
        out_w = size + offset
        out_h = size + offset
        w2, h2 = out_w * scale, out_h * scale
        s2 = size * scale
        off2 = offset * scale
        rad2 = max(10 * scale, int(round(size * 0.26 * scale)))
        border_w = max(2 * scale, int(round(size * 0.05 * scale)))

        canvas = Image.new("RGBA", (w2, h2), bg_hex)
        draw = ImageDraw.Draw(canvas)

        shadow_col = "#060B16" if is_dark else "#9EBDF4"
        draw.rounded_rectangle(
            [off2, off2, off2 + s2 - 1, off2 + s2 - 1],
            radius=rad2,
            fill=shadow_col,
        )

        fill_bg = "#1E2D4A" if is_dark else "#EAF1FF"
        draw.rounded_rectangle(
            [0, 0, s2 - 1, s2 - 1],
            radius=rad2,
            fill=fill_bg,
        )

        resample = getattr(getattr(Image, "Resampling", Image), "LANCZOS", Image.LANCZOS)
        has_img = bool(image_path and os.path.isfile(image_path))
        if has_img:
            inner_pad = border_w + 1
            inner_box = s2 - inner_pad * 2
            with Image.open(image_path) as raw:
                avatar = raw.convert("RGBA")
            crop_s = int(inner_box * 1.08)
            avatar = avatar.resize((crop_s, crop_s), resample)
            dx = (crop_s - inner_box) // 2
            dy = max(0, int((crop_s - inner_box) * 0.34))
            avatar_cropped = avatar.crop((dx, dy, dx + inner_box, dy + inner_box))

            mask = Image.new("L", (inner_box, inner_box), 0)
            ImageDraw.Draw(mask).rounded_rectangle(
                [0, 0, inner_box - 1, inner_box - 1],
                radius=max(4, rad2 - inner_pad),
                fill=255,
            )
            tile = Image.new("RGBA", (inner_box, inner_box), (0, 0, 0, 0))
            tile.paste(avatar_cropped, (0, 0), mask)
            canvas.alpha_composite(tile, (inner_pad, inner_pad))
        else:
            # 无图时绘制 2× 超采样精致篮球徽章
            pad = int(s2 * 0.16)
            bx0, by0, bx1, by1 = pad, pad, s2 - pad - 1, s2 - pad - 1
            ball_fill = "#FF6538" if is_dark else "#FF5A26"
            ball_seam = "#3B1B12" if is_dark else "#5C2210"
            draw.ellipse([bx0, by0, bx1, by1], fill=ball_fill, outline=ball_seam, width=3)
            mid_x = (bx0 + bx1) // 2
            mid_y = (by0 + by1) // 2
            draw.line([(bx0 + 3, mid_y), (bx1 - 3, mid_y)], fill=ball_seam, width=3)
            draw.line([(mid_x, by0 + 3), (mid_x, by1 - 3)], fill=ball_seam, width=3)
            arc_pad = int((bx1 - bx0) * 0.24)
            draw.arc([bx0 - arc_pad, by0 + 4, mid_x - 2, by1 - 4], start=-65, end=65, fill=ball_seam, width=2)
            draw.arc([mid_x + 2, by0 + 4, bx1 + arc_pad, by1 - 4], start=115, end=245, fill=ball_seam, width=2)

        stroke_col = "#7FA7F5" if is_dark else "#2248A8"
        draw.rounded_rectangle(
            [0, 0, s2 - 1, s2 - 1],
            radius=rad2,
            outline=stroke_col,
            width=border_w,
        )
        return canvas.resize((out_w, out_h), resample)
    except Exception:
        return None


def _render_thumbnail_image(img_bytes: bytes, *, max_w: int = 76, max_h: int = 44):
    """生成用于截图预览条的等比缩略图 PIL.Image（缺失 Pillow 返回 None）。"""
    if not img_bytes:
        return None
    try:
        from PIL import Image  # type: ignore

        with Image.open(io.BytesIO(img_bytes)) as opened:
            im = opened.convert("RGB")
        ratio = min(float(max_w) / max(1, im.width), float(max_h) / max(1, im.height), 1.0)
        nw = max(16, int(round(im.width * ratio)))
        nh = max(12, int(round(im.height * ratio)))
        resample = getattr(getattr(Image, "Resampling", Image), "LANCZOS", Image.LANCZOS)
        return im.resize((nw, nh), resample)
    except Exception:
        return None


def _format_local_counter_badge(count: int) -> str:
    n = max(1, int(count or 1))
    if n == 1:
        return f"场边新秀 · 已递出第 {n} 张战术纸条"
    if n <= 4:
        return f"场边侦察员 · 已递出第 {n} 张战术纸条"
    if n <= 9:
        return f"战术分析助教 · 已递出第 {n} 张战术纸条"
    return f"球队荣誉军师 · 已递出第 {n} 张战术纸条"


def _strip_tk_emoji(label: str) -> str:
    """移除在 Tk 桌面按钮中易渲染为线框或豆腐块的前导彩色符号，保持界面清爽。"""
    s = str(label or "").strip()
    s = re.sub(r"^[^\w\u4e00-\u9fff]+", "", s).strip()
    return s or str(label or "").strip()


def pick_image_file_dialog(parent=None) -> str:
    """
    跨平台唤起系统原生选图文件窗：
    - Windows / macOS：走 `tkinter.filedialog.askopenfilename`（系统原生资源管理器/Finder）；
    - Linux：优先通过 `zenity` / `kdialog` 唤起现代桌面原生文件选择器（用户取消直接返回空串），
      仅当两者不可用或运行失败时才回退 `tkinter.filedialog`。
    """
    if not pc.IS_WINDOWS and sys.platform != "darwin":
        zenity_bin = shutil.which("zenity")
        if zenity_bin:
            try:
                proc = subprocess.run(
                    [
                        zenity_bin,
                        "--file-selection",
                        "--title=选择要附带的游戏截图",
                        "--file-filter=图片文件 | *.png *.jpg *.jpeg *.webp *.bmp *.PNG *.JPG *.JPEG *.WEBP *.BMP",
                        "--file-filter=所有文件 | *",
                    ],
                    capture_output=True,
                    text=True,
                    timeout=120,
                )
                if proc.returncode == 0:
                    return (proc.stdout or "").strip()
                if proc.returncode in (1, 5):
                    return ""
            except Exception:
                pass

        kdialog_bin = shutil.which("kdialog")
        if kdialog_bin:
            try:
                proc = subprocess.run(
                    [
                        kdialog_bin,
                        "--getopenfilename",
                        os.path.expanduser("~"),
                        "*.png *.jpg *.jpeg *.webp *.bmp|图片文件",
                        "--title",
                        "选择要附带的游戏截图",
                    ],
                    capture_output=True,
                    text=True,
                    timeout=120,
                )
                if proc.returncode == 0:
                    return (proc.stdout or "").strip()
                if proc.returncode == 1:
                    return ""
            except Exception:
                pass

    if filedialog is None:
        return ""
    try:
        fp = filedialog.askopenfilename(
            parent=parent,
            title="选择要附带的游戏截图",
            filetypes=[("图片文件", "*.png *.jpg *.jpeg *.webp *.bmp"), ("所有文件", "*.*")],
        )
        return str(fp or "").strip()
    except Exception:
        return ""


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
    is_dark: bool = False,
    mascot_info: Optional[dict] = None,
    apply_dark_titlebar_fn: Optional[Callable[[object, bool], object]] = None,
    capture_game_screenshot_fn: Optional[Callable[[], bytes]] = None,
):
    """
    打开「给场边军师递战术纸条」桌面反馈弹窗：
    - 亮/暗双色主题（对齐 win_launcher.py）+ 可选 Win32 深色标题栏回调；
    - 看板娘 2× 超采样贴纸 + 随 5 枚场景 Chip 切换的元气对话气泡（auto_error_banner 锁定 crash 红条）；
    - 单框直说（柔灰 Placeholder 防误提交）+ 默认折叠的可选短标题 + 可选可控截图预览槽；
    - 提交成功直接切换页内「🏀 传球到位」感谢卡，绝不弹阻塞式系统确认框。
    """
    if tk is None:
        raise RuntimeError("当前环境缺少 tkinter")

    meta = load_app_meta()
    prefs = load_feedback_prefs()
    ctx = get_context_fn() if callable(get_context_fn) else {}
    diag_info = collect_diagnostic_info(ctx)
    log_path = str(ctx.get("log_path") or "")
    log_dir = str(ctx.get("log_dir") or (os.path.dirname(log_path) if log_path else ""))
    hud_config = ctx.get("hud_config") if isinstance(ctx.get("hud_config"), dict) else None
    state_snapshot = ctx.get("state_snapshot") if isinstance(ctx.get("state_snapshot"), dict) else None
    scan_diag = ctx.get("scan_diag") if isinstance(ctx.get("scan_diag"), dict) else None
    crowd_dict_status = ctx.get("crowd_dict_status") if isinstance(ctx.get("crowd_dict_status"), dict) else None
    game_rect = ctx.get("game_rect") if isinstance(ctx.get("game_rect"), (list, tuple)) else None
    runtime_error_path = str(ctx.get("runtime_error_path") or "")
    worker_url = str(meta.get("feedback_worker_url") or "").strip()
    app_key = str(meta.get("feedback_app_key") or "").strip()
    discord_url = str(meta.get("discord_url") or DISCORD_INVITE_URL_DEFAULT).strip() or DISCORD_INVITE_URL_DEFAULT

    dark_mode = bool(is_dark)
    P = _PALETTE_DARK if dark_mode else _PALETTE_LIGHT
    font_family = "Microsoft YaHei UI" if pc.IS_WINDOWS else "Noto Sans CJK SC"

    is_auto_error = bool(auto_error_banner) or (initial_category == "crash")
    if is_auto_error:
        init_cat = "crash"
    elif initial_category in _MANUAL_CAT_BY_KEY:
        init_cat = initial_category
    else:
        # 旧调用默认传入 "bug" 时，手动弹窗首推「❄️ 新剧本适配」
        init_cat = "new_season"

    saved_note = sanitize_text(initial_reporter_note or prefs.get("feedback_reporter_note") or "")
    initial_template_title = sanitize_text(initial_title or "").strip()

    dlg = tk.Toplevel(parent)
    dlg.title("程序异常一键上报 — HoopCoach" if is_auto_error else "给军师递战术纸条 — HoopCoach")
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
    dlg.configure(bg=P["bg"])
    if callable(apply_dark_titlebar_fn):
        try:
            apply_dark_titlebar_fn(dlg, dark_mode)
        except Exception:
            pass
    dlg.transient(parent)
    try:
        dlg.grab_set()
    except Exception:
        pass

    var_cat = tk.StringVar(value=init_cat)
    var_title = tk.StringVar(value=initial_template_title)
    var_reporter_note = tk.StringVar(value=saved_note)
    var_include_diag = tk.BooleanVar(value=True)
    var_mute_session = tk.BooleanVar(value=False)
    var_status = tk.StringVar(
        value=(
            "写几句话就能直接发 · 不会附带账号与本机路径"
            if worker_url
            else (
                f"目标仓库：{meta['github_repo']} · 预填打开或导出诊断包"
                if meta.get("github_repo")
                else "可导出脱敏诊断包或复制摘要发给开发者"
            )
        )
    )

    exported_zip = [""]
    submitting = [False]
    wrap_targets: list[tuple[object, int]] = []
    img_refs: list[object] = []
    dlg._feedback_img_refs = img_refs  # 保活 PhotoImage 引用防 GC 变空白

    # 截图状态：{"b64": str, "mime": str, "bytes": bytes, "source_label": str}
    attached_shot: dict = {"b64": "", "mime": "", "bytes": b"", "source_label": ""}
    title_user_edited = [False]
    title_expanded = [bool(initial_template_title) or is_auto_error]
    details_expanded = [False]
    placeholder_active = [False]
    current_placeholder = [
        _MANUAL_CAT_BY_KEY.get(init_cat, MANUAL_FEEDBACK_CATEGORIES[0])["placeholder"]
        if not is_auto_error
        else "可补充你当时正在点什么操作（不写也能直接发送）"
    ]
    last_submitted_sig: list = [None]
    last_submitted_issue: list = [""]
    current_issue_info: dict = {"number": "", "url": "", "deduplicated": False, "image_url": ""}

    # 解析看板娘素材
    m_info = mascot_info if isinstance(mascot_info, dict) else {}
    mascot_name = str(m_info.get("name") or "").strip()
    mascot_img_path = str(m_info.get("image_path") or m_info.get("path") or "").strip()
    mascot_pil = _render_mascot_sticker_image(
        mascot_img_path,
        size=44,
        bg_hex=P["card"],
        is_dark=dark_mode,
    )
    mascot_photo = _pil_to_tk_photo(mascot_pil, master=dlg) if mascot_pil is not None else None
    if mascot_photo is not None:
        img_refs.append(mascot_photo)

    # 0. 顶部 3 色校园运动彩带
    ribbon = tk.Frame(dlg, bg=P["blue"], height=4)
    ribbon.pack(side="top", fill="x")
    ribbon.pack_propagate(False)
    tk.Frame(ribbon, bg=P["blue"]).place(relx=0.0, rely=0.0, relwidth=0.52, relheight=1.0)
    tk.Frame(ribbon, bg=P["orange"]).place(relx=0.52, rely=0.0, relwidth=0.30, relheight=1.0)
    tk.Frame(ribbon, bg=P["gold"]).place(relx=0.82, rely=0.0, relwidth=0.18, relheight=1.0)

    # 1. 顶栏（固定在顶部）
    hdr_shell = tk.Frame(dlg, bg=P["card"])
    hdr_shell.pack(side="top", fill="x")
    hdr = tk.Frame(hdr_shell, bg=P["card"])
    hdr.pack(fill="x", padx=16, pady=(11, 10))
    tk.Frame(hdr_shell, bg=P["divider"], height=1).pack(fill="x")

    tk.Label(
        hdr,
        text="异常上报" if is_auto_error else "战术纸条",
        bg=P["err_border"] if is_auto_error else P["gold"],
        fg="#FFFFFF" if is_auto_error else "#101B33",
        font=(font_family, 8, "bold"),
        padx=7,
        pady=2,
    ).pack(side="left", padx=(0, 8))
    tk.Label(
        hdr,
        text="程序异常一键上报" if is_auto_error else "给场边军师递纸条",
        bg=P["card"],
        fg=P["err_fg"] if is_auto_error else P["ink"],
        font=(font_family, 12, "bold"),
    ).pack(side="left")
    badge_txt = f"{meta['version']} · 免登直投" if worker_url else f"{meta['version']} · 自动脱敏"
    tk.Label(
        hdr,
        text=badge_txt,
        bg=P["badge_bg"],
        fg=P["badge_fg"],
        font=(font_family, 8, "bold"),
        padx=8,
        pady=2,
    ).pack(side="right")

    if auto_error_banner:
        banner = tk.Frame(
            dlg,
            bg=P["err_bg"],
            highlightbackground=P["err_border"],
            highlightthickness=1,
            padx=10,
            pady=7,
        )
        banner.pack(side="top", fill="x", padx=16, pady=(8, 0))
        lbl_banner = tk.Label(
            banner,
            text=sanitize_text(auto_error_banner),
            bg=P["err_bg"],
            fg=P["err_fg"],
            font=(font_family, 8, "bold"),
            anchor="w",
            justify="left",
            wraplength=max(340, init_w - 60),
        )
        lbl_banner.pack(fill="x")
        wrap_targets.append((lbl_banner, 60))

    # 2. 底部固定栏（必须在中间表单之前 pack(side="bottom")，确保任何 DPI/屏幕高度下提交按钮永不被挤出）
    footer_wrap = tk.Frame(dlg, bg=P["card"])
    footer_wrap.pack(side="bottom", fill="x")
    tk.Frame(footer_wrap, bg=P["divider"], height=1).pack(side="top", fill="x")
    footer_inner = tk.Frame(footer_wrap, bg=P["card"])
    footer_inner.pack(fill="x", padx=16, pady=(8, 11))

    lbl_status = tk.Label(
        footer_inner,
        textvariable=var_status,
        bg=P["card"],
        fg=P["muted"],
        font=(font_family, 8),
        anchor="w",
        justify="left",
        wraplength=max(340, init_w - 40),
    )
    lbl_status.pack(side="bottom", fill="x", pady=(6, 0))
    wrap_targets.append((lbl_status, 40))

    # 失败时的页内温和补救条（默认收起，绝不弹阻塞 askyesno）
    fail_bar = tk.Frame(footer_inner, bg=P["err_bg"], highlightbackground=P["err_border"], highlightthickness=1, padx=8, pady=5)

    # 正常表单模式底栏按钮区
    btn_bar = tk.Frame(footer_inner, bg=P["card"])
    btn_bar.pack(side="bottom", fill="x")

    # 感谢卡模式底栏按钮区（默认收起）
    done_bar = tk.Frame(footer_inner, bg=P["card"])

    # 3. 中间主内容区（Canvas + 按需滚动条，含表单视图与页内感谢卡视图）
    body_wrap = tk.Frame(dlg, bg=P["bg"])
    body_wrap.pack(side="top", fill="both", expand=True, padx=16, pady=(10, 10))

    scroll_canvas = tk.Canvas(body_wrap, bg=P["bg"], bd=0, highlightthickness=0)
    v_scroll = tk.Scrollbar(body_wrap, orient="vertical", command=scroll_canvas.yview)
    scroll_canvas.configure(yscrollcommand=v_scroll.set)
    scroll_canvas.pack(side="left", fill="both", expand=True)

    card_shadow = tk.Frame(scroll_canvas, bg=P["card_shadow"])
    card = tk.Frame(
        card_shadow,
        bg=P["card"],
        highlightbackground=P["border"],
        highlightcolor=P["border"],
        highlightthickness=1,
    )
    card.pack(fill="both", expand=True, padx=(0, 3), pady=(0, 3))
    tk.Frame(card, bg=P["blue"], height=3).pack(fill="x")
    card_win_id = scroll_canvas.create_window((0, 0), window=card_shadow, anchor="nw")
    scroll_shown = [False]
    sync_job_ref: list = [None]

    def _cancel_pending_sync_job() -> None:
        jid = sync_job_ref[0]
        sync_job_ref[0] = None
        if jid is not None:
            try:
                dlg.after_cancel(jid)
            except Exception:
                pass

    def _schedule_sync_scroll(delay_ms: int = 10) -> None:
        _cancel_pending_sync_job()
        try:
            if dlg.winfo_exists():
                sync_job_ref[0] = dlg.after(delay_ms, _sync_scroll_layout)
        except Exception:
            sync_job_ref[0] = None

    def _sync_scroll_layout(_event=None) -> None:
        sync_job_ref[0] = None
        try:
            if not dlg.winfo_exists():
                return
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
                    widget.configure(wraplength=max(240, dlg_w - pad))
                except Exception:
                    pass
        except Exception:
            pass

    card_shadow.bind("<Configure>", _sync_scroll_layout)
    card.bind("<Configure>", _sync_scroll_layout)
    scroll_canvas.bind("<Configure>", _sync_scroll_layout)

    # ---- 主表单视图 ----
    form_view = tk.Frame(card, bg=P["card"])
    form_view.pack(fill="both", expand=True, padx=14, pady=(10, 10))

    # 3.1 看板娘贴纸 + 动态对话气泡（非自动报错模式展示）
    var_mascot_quip = tk.StringVar(
        value=_MANUAL_CAT_BY_KEY.get(init_cat, MANUAL_FEEDBACK_CATEGORIES[0])["mascot_quip"]
    )
    if not is_auto_error:
        mascot_row = tk.Frame(form_view, bg=P["card"])
        mascot_row.pack(fill="x", pady=(0, 10))

        if mascot_photo is not None:
            avatar_lbl = tk.Label(mascot_row, image=mascot_photo, bg=P["card"], bd=0)
            avatar_lbl.pack(side="left", padx=(0, 10))
        else:
            avatar_lbl = tk.Label(
                mascot_row,
                text="HC",
                bg=P["orange"],
                fg="#FFFFFF",
                font=(font_family, 13, "bold"),
                width=3,
                padx=4,
                pady=8,
                highlightbackground=P["border"],
                highlightthickness=1,
            )
            avatar_lbl.pack(side="left", padx=(0, 10))

        bubble = tk.Frame(
            mascot_row,
            bg=P["bubble_bg"],
            highlightbackground=P["bubble_border"],
            highlightthickness=1,
            padx=10,
            pady=6,
        )
        bubble.pack(side="left", fill="x", expand=True)
        speaker_title = f"{mascot_name} · 场边小记" if mascot_name else "场边军师"
        tk.Label(
            bubble,
            text=speaker_title,
            bg=P["bubble_bg"],
            fg=P["bubble_meta"],
            font=(font_family, 8, "bold"),
            anchor="w",
        ).pack(fill="x")
        lbl_quip = tk.Label(
            bubble,
            textvariable=var_mascot_quip,
            bg=P["bubble_bg"],
            fg=P["bubble_fg"],
            font=(font_family, 9),
            anchor="w",
            justify="left",
            wraplength=max(260, init_w - 150),
        )
        lbl_quip.pack(fill="x", pady=(1, 0))
        wrap_targets.append((lbl_quip, 150))

    # 3.1b 业余维护温和预期说明（仅手动反馈页展示，不阻拦异常崩溃上报）
    lbl_maint_notice = None
    if not is_auto_error:
        maint_notice_frame = tk.Frame(
            form_view,
            bg=P["well"],
            highlightbackground=P["divider"],
            highlightthickness=1,
            padx=9,
            pady=5,
        )
        maint_notice_frame.pack(fill="x", pady=(0, 8))
        lbl_maint_notice = tk.Label(
            maint_notice_frame,
            text="本工具为业余自用开源项目，反馈会定期批量查看，优先修崩溃与通用问题，未必每条及时回复或采纳，感谢理解～",
            bg=P["well"],
            fg=P["text_sec"],
            font=(font_family, 8),
            anchor="w",
            justify="left",
            wraplength=max(300, init_w - 96),
        )
        lbl_maint_notice.pack(fill="x")
        wrap_targets.append((lbl_maint_notice, 96))

    # 3.2 5 枚场景化快捷 Chips（手动模式展示；auto_error 模式锁定 crash 不展示）
    chip_buttons: dict[str, tk.Button] = {}

    def _style_chips() -> None:
        cur = var_cat.get()
        for c_key, btn in chip_buttons.items():
            if c_key == cur:
                btn.configure(
                    bg=P["chip_active_bg"],
                    fg=P["chip_active_fg"],
                    activebackground=P["chip_active_bg"],
                    activeforeground=P["chip_active_fg"],
                    highlightbackground=P["chip_active_border"],
                    font=(font_family, 9, "bold"),
                )
            elif c_key == "new_season":
                btn.configure(
                    bg=P["chip_season_bg"],
                    fg=P["chip_season_fg"],
                    activebackground=P["chip_hover"],
                    activeforeground=P["chip_season_fg"],
                    highlightbackground=P["chip_season_border"],
                    font=(font_family, 9, "bold"),
                )
            else:
                btn.configure(
                    bg=P["chip_bg"],
                    fg=P["chip_fg"],
                    activebackground=P["chip_hover"],
                    activeforeground=P["ink"],
                    highlightbackground=P["chip_border"],
                    font=(font_family, 9),
                )

    def _apply_placeholder_if_empty(force_replace: bool = False) -> None:
        if placeholder_active[0] and force_replace:
            txt_desc.delete("1.0", "end")
            txt_desc.insert("1.0", current_placeholder[0])
            txt_desc.configure(fg=P["placeholder"])
            return
        if not placeholder_active[0] and not txt_desc.get("1.0", "end-1c").strip():
            txt_desc.delete("1.0", "end")
            txt_desc.insert("1.0", current_placeholder[0])
            txt_desc.configure(fg=P["placeholder"])
            placeholder_active[0] = True

    def _clear_placeholder_on_edit(_event=None) -> None:
        if placeholder_active[0]:
            if txt_desc.get("1.0", "end-1c").strip() == current_placeholder[0].strip():
                txt_desc.delete("1.0", "end")
            txt_desc.configure(fg=P["ink"])
            placeholder_active[0] = False

    def _set_real_description(text: str) -> None:
        txt_desc.delete("1.0", "end")
        clean = sanitize_text(text or "")
        if clean.strip():
            txt_desc.configure(fg=P["ink"])
            txt_desc.insert("1.0", clean)
            placeholder_active[0] = False
        else:
            placeholder_active[0] = False
            _apply_placeholder_if_empty(force_replace=True)

    def _get_real_description() -> str:
        if placeholder_active[0]:
            return ""
        raw = txt_desc.get("1.0", "end-1c")
        if raw.strip() == current_placeholder[0].strip():
            return ""
        return raw.strip()

    def _set_title_expanded(expanded: bool) -> None:
        title_expanded[0] = bool(expanded)
        if title_expanded[0]:
            lbl_title_toggle.configure(text="▾ 收起短标题（留空会自动提炼）")
            if not ent_title.winfo_manager():
                ent_title.pack(fill="x", pady=(4, 0), ipady=5)
        else:
            lbl_title_toggle.configure(text="+ 补充短标题（可选，不填也能直接发）")
            if ent_title.winfo_manager():
                ent_title.pack_forget()
        _schedule_sync_scroll(10)

    def _select_category(new_key: str) -> None:
        if is_auto_error or new_key not in _MANUAL_CAT_BY_KEY:
            return
        prev_key = var_cat.get()
        var_cat.set(new_key)
        cat_cfg = _MANUAL_CAT_BY_KEY[new_key]
        var_mascot_quip.set(cat_cfg["mascot_quip"])
        current_placeholder[0] = cat_cfg["placeholder"]
        _style_chips()
        _apply_placeholder_if_empty(force_replace=True)

        # 智能清理旧默认模板标题，根治切换分类后串题（#32）
        if (
            new_key != prev_key
            and not title_user_edited[0]
            and initial_template_title
            and var_title.get().strip() == initial_template_title
        ):
            var_title.set("")
            _set_title_expanded(False)

    if not is_auto_error:
        chips_wrap = tk.Frame(form_view, bg=P["card"])
        chips_wrap.pack(fill="x", pady=(0, 8))
        row1 = tk.Frame(chips_wrap, bg=P["card"])
        row1.pack(fill="x", pady=(0, 5))
        row2 = tk.Frame(chips_wrap, bg=P["card"])
        row2.pack(fill="x")

        for idx_m, item in enumerate(MANUAL_FEEDBACK_CATEGORIES):
            target_row = row1 if idx_m < 3 else row2
            c_key = item["key"]
            btn_chip = tk.Button(
                target_row,
                text=_strip_tk_emoji(item["label"]),
                command=lambda k=c_key: _select_category(k),
                relief="flat",
                bd=0,
                highlightthickness=1,
                padx=11,
                pady=4,
                cursor="hand2",
            )
            btn_chip.pack(side="left", padx=(0, 6))
            chip_buttons[c_key] = btn_chip

            def _bind_chip_hover(b: tk.Button, key_ref: str) -> None:
                b.bind(
                    "<Enter>",
                    lambda _e: b.configure(bg=P["chip_hover"]) if var_cat.get() != key_ref else None,
                )
                b.bind(
                    "<Leave>",
                    lambda _e: _style_chips(),
                )

            _bind_chip_hover(btn_chip, c_key)
        _style_chips()

    # 3.3 默认收起的可选短标题（有外部 initial_title 或自动报错时自动展开）
    title_wrap = tk.Frame(form_view, bg=P["card"])
    title_wrap.pack(fill="x", pady=(0, 6))

    lbl_title_toggle = tk.Label(
        title_wrap,
        text="▾ 收起短标题（留空会自动提炼）" if title_expanded[0] else "+ 补充短标题（可选，不填也能直接发）",
        bg=P["card"],
        fg=P["blue"],
        font=(font_family, 8, "bold"),
        anchor="w",
        cursor="hand2",
    )
    lbl_title_toggle.pack(fill="x")
    lbl_title_toggle.bind("<Button-1>", lambda _e: _set_title_expanded(not title_expanded[0]))

    ent_title = tk.Entry(
        title_wrap,
        textvariable=var_title,
        bg=P["input_bg"],
        fg=P["ink"],
        insertbackground=P["ink"],
        relief="flat",
        highlightbackground=P["input_border"],
        highlightcolor=P["input_focus"],
        highlightthickness=1,
        font=(font_family, 9),
    )

    def _on_title_key(_event=None) -> None:
        if var_title.get().strip() != initial_template_title:
            title_user_edited[0] = True

    ent_title.bind("<KeyRelease>", _on_title_key)
    if title_expanded[0]:
        ent_title.pack(fill="x", pady=(4, 0), ipady=5)

    # 3.4 主输入框（单框直说 + 柔灰 Placeholder）
    txt_desc = tk.Text(
        form_view,
        bg=P["input_bg"],
        fg=P["ink"],
        insertbackground=P["ink"],
        relief="flat",
        highlightbackground=P["input_border"],
        highlightcolor=P["input_focus"],
        highlightthickness=1,
        font=(font_family, 9),
        height=6,
        wrap="word",
        padx=9,
        pady=7,
    )
    txt_desc.pack(fill="both", expand=True, pady=(0, 8))

    clean_init_desc = sanitize_text(initial_description or "")
    if clean_init_desc.strip():
        txt_desc.insert("1.0", clean_init_desc)
        placeholder_active[0] = False
    else:
        _apply_placeholder_if_empty(force_replace=True)

    txt_desc.bind("<FocusIn>", _clear_placeholder_on_edit)
    txt_desc.bind("<KeyPress>", lambda e: _clear_placeholder_on_edit() if (placeholder_active[0] and getattr(e, "char", "")) else None)
    txt_desc.bind("<FocusOut>", lambda _e: _apply_placeholder_if_empty(force_replace=False))

    # 3.5 可选可控截图操作条 + 原地醒目提示条 + 横向缩略图预览槽
    shot_bar = tk.Frame(form_view, bg=P["card"])
    shot_bar.pack(fill="x", pady=(0, 6))

    shot_alert_frame = tk.Frame(
        form_view,
        bg=P["warn_bg"],
        highlightbackground=P["warn_border"],
        highlightcolor=P["warn_border"],
        highlightthickness=1,
        padx=9,
        pady=5,
    )
    var_shot_alert = tk.StringVar(value="")
    lbl_shot_alert = tk.Label(
        shot_alert_frame,
        textvariable=var_shot_alert,
        bg=P["warn_bg"],
        fg=P["warn_fg"],
        font=(font_family, 8, "bold"),
        anchor="w",
        justify="left",
        wraplength=max(280, init_w - 110),
    )
    lbl_shot_alert.pack(side="left", fill="x", expand=True)
    wrap_targets.append((lbl_shot_alert, 110))

    def _clear_shot_alert() -> None:
        var_shot_alert.set("")
        if shot_alert_frame.winfo_manager():
            shot_alert_frame.pack_forget()
        _schedule_sync_scroll(10)

    def _show_shot_alert(msg: str) -> None:
        clean_msg = sanitize_text(str(msg or "")).strip()
        if not clean_msg:
            _clear_shot_alert()
            return
        var_shot_alert.set(clean_msg)
        var_status.set(f"! {clean_msg}")
        if not shot_alert_frame.winfo_manager():
            shot_alert_frame.pack(fill="x", pady=(0, 8), after=shot_bar)
        _schedule_sync_scroll(10)

    btn_close_shot_alert = tk.Button(
        shot_alert_frame,
        text="×",
        command=_clear_shot_alert,
        bg=P["warn_bg"],
        fg=P["warn_fg"],
        activebackground=P["warn_bg"],
        activeforeground=P["ink"],
        relief="flat",
        bd=0,
        highlightthickness=0,
        font=(font_family, 9, "bold"),
        padx=4,
        pady=0,
        cursor="hand2",
    )
    btn_close_shot_alert.pack(side="right", padx=(6, 0))

    thumb_frame = tk.Frame(
        form_view,
        bg=P["thumb_bg"],
        highlightbackground=P["thumb_border"],
        highlightcolor=P["thumb_border"],
        highlightthickness=1,
        padx=8,
        pady=6,
    )
    thumb_img_lbl = tk.Label(thumb_frame, bg=P["thumb_bg"], fg=P["blue"], font=(font_family, 9, "bold"))
    thumb_img_lbl.pack(side="left", padx=(0, 10))

    thumb_meta = tk.Frame(thumb_frame, bg=P["thumb_bg"])
    thumb_meta.pack(side="left", fill="x", expand=True)
    var_thumb_title = tk.StringVar(value="")
    var_thumb_sub = tk.StringVar(value="")
    tk.Label(
        thumb_meta,
        textvariable=var_thumb_title,
        bg=P["thumb_bg"],
        fg=P["ink"],
        font=(font_family, 9, "bold"),
        anchor="w",
    ).pack(fill="x")
    tk.Label(
        thumb_meta,
        textvariable=var_thumb_sub,
        bg=P["thumb_bg"],
        fg=P["muted"],
        font=(font_family, 8),
        anchor="w",
    ).pack(fill="x")

    def _clear_screenshot() -> None:
        attached_shot["b64"] = ""
        attached_shot["mime"] = ""
        attached_shot["bytes"] = b""
        attached_shot["source_label"] = ""
        thumb_img_lbl.configure(image="", text="")
        _clear_shot_alert()
        if thumb_frame.winfo_manager():
            thumb_frame.pack_forget()
        if not lbl_shot_hint.winfo_manager():
            lbl_shot_hint.pack(side="right")
        var_status.set("已移除附带图片")
        _schedule_sync_scroll(10)

    btn_remove_shot = tk.Button(
        thumb_frame,
        text="× 移除",
        command=_clear_screenshot,
        bg=P["btn_sec_bg"],
        fg=P["err_fg"],
        activebackground=P["err_bg"],
        activeforeground=P["err_fg"],
        relief="flat",
        bd=0,
        highlightbackground=P["btn_sec_border"],
        highlightthickness=1,
        font=(font_family, 8, "bold"),
        padx=8,
        pady=3,
        cursor="hand2",
    )
    btn_remove_shot.pack(side="right", padx=(8, 0))

    def _attach_screenshot_bytes(raw_bytes: bytes, source_label: str = "附带画面") -> bool:
        b64_str, mime_str, jpeg_bytes = encode_screenshot_for_upload(raw_bytes)
        if not b64_str or not jpeg_bytes:
            _show_shot_alert("这张图片无法读取或体积超限，请换一张常见 PNG/JPG 再试")
            return False
        _clear_shot_alert()
        attached_shot["b64"] = b64_str
        attached_shot["mime"] = mime_str
        attached_shot["bytes"] = jpeg_bytes
        attached_shot["source_label"] = source_label
        kb_val = max(1, int(round(len(jpeg_bytes) / 1024.0)))
        var_thumb_title.set(f"{source_label}已就绪")
        var_thumb_sub.set(f"约 {kb_val} KB · 随本次纸条一并发送（30 天后自动清理）")

        thumb_pil = _render_thumbnail_image(jpeg_bytes, max_w=76, max_h=44)
        thumb_photo = _pil_to_tk_photo(thumb_pil, master=dlg) if thumb_pil is not None else None
        if thumb_photo is not None:
            img_refs.append(thumb_photo)
            thumb_img_lbl.configure(image=thumb_photo, text="")
        else:
            thumb_img_lbl.configure(image="", text="[已附图]")

        if lbl_shot_hint.winfo_manager():
            lbl_shot_hint.pack_forget()
        if not thumb_frame.winfo_manager():
            thumb_frame.pack(fill="x", pady=(0, 8), after=shot_bar)
        var_status.set(f"✓ 已附上画面预览（约 {kb_val} KB），不想发随时可点「× 移除」")
        _schedule_sync_scroll(10)
        return True

    def _finish_capture_result(raw: bytes) -> None:
        try:
            btn_capture.configure(state="normal", text="截取游戏画面")
        except Exception:
            return
        if raw:
            _attach_screenshot_bytes(raw, source_label="游戏画面")
        else:
            _show_shot_alert("未找到运行中的游戏窗口，可改用 Ctrl+V 贴图或点「选图」")

    def _on_capture_game_screen() -> None:
        if submitting[0]:
            return
        _clear_shot_alert()

        # 优先使用穿透式游戏窗直抓回调：零隐藏、零闪烁、绝不挪位
        if callable(capture_game_screenshot_fn):
            btn_capture.configure(state="disabled", text="截取中...")
            try:
                dlg.update_idletasks()
            except Exception:
                pass
            raw = b""
            try:
                raw = capture_game_screenshot_fn() or b""
            except Exception:
                raw = b""
            _finish_capture_result(raw)
            return

        # 仅在回退纯屏幕区域抓拍且已知 game_rect 时才短避让，并严格还原原窗口坐标防挪位
        if not game_rect:
            _finish_capture_result(b"")
            return

        btn_capture.configure(state="disabled", text="截取中...")
        var_status.set("正在避开反馈窗截取当前游戏画面...")
        saved_geom = ""
        try:
            saved_geom = dlg.geometry()
            dlg.withdraw()
            dlg.update_idletasks()
        except Exception:
            saved_geom = ""

        def _do_fallback_capture() -> None:
            raw = b""
            try:
                raw = capture_window_screenshot_png(tuple(game_rect))
            except Exception:
                raw = b""
            try:
                dlg.deiconify()
                if saved_geom:
                    dlg.geometry(saved_geom)
                dlg.lift()
                dlg.focus_force()
            except Exception:
                pass
            _finish_capture_result(raw)

        dlg.after(120, _do_fallback_capture)

    def _on_paste_clipboard_button() -> None:
        raw = grab_clipboard_image()
        if raw:
            _attach_screenshot_bytes(raw, source_label="剪贴板贴图")
        else:
            _show_shot_alert("剪贴板里暂时没有图片，截图后按 Ctrl+V 就能直接贴上来")

    def _on_pick_image_file() -> None:
        try:
            fp = pick_image_file_dialog(parent=dlg)
            if not fp:
                return
            if not os.path.isfile(fp):
                _show_shot_alert("未能找到所选图片文件，请重新选择")
                return
            if os.path.getsize(fp) > 25 * 1024 * 1024:
                _show_shot_alert("所选图片体积超过 25 MB，请换一张小一点的截图")
                return
            with open(fp, "rb") as f:
                raw = f.read()
            _attach_screenshot_bytes(raw, source_label="本地选图")
        except Exception:
            _show_shot_alert("读取本地图片失败，可改用 Ctrl+V 粘贴截图")

    def _make_pill_btn(parent_frame, text: str, cmd) -> tk.Button:
        b = tk.Button(
            parent_frame,
            text=text,
            command=cmd,
            bg=P["btn_sec_bg"],
            fg=P["btn_sec_fg"],
            activebackground=P["btn_sec_hover"],
            activeforeground=P["ink"],
            relief="flat",
            bd=0,
            highlightbackground=P["btn_sec_border"],
            highlightthickness=1,
            font=(font_family, 8),
            padx=10,
            pady=4,
            cursor="hand2",
        )
        b.bind("<Enter>", lambda _e: b.configure(bg=P["btn_sec_hover"]) if str(b["state"]) == "normal" else None)
        b.bind("<Leave>", lambda _e: b.configure(bg=P["btn_sec_bg"]) if str(b["state"]) == "normal" else None)
        return b

    btn_capture = _make_pill_btn(shot_bar, "截取游戏画面", _on_capture_game_screen)
    btn_capture.pack(side="left", padx=(0, 6))
    btn_paste = _make_pill_btn(shot_bar, "Ctrl+V 贴图", _on_paste_clipboard_button)
    btn_paste.pack(side="left", padx=(0, 6))
    btn_pick = _make_pill_btn(shot_bar, "选图", _on_pick_image_file)
    btn_pick.pack(side="left", padx=(0, 6))

    lbl_shot_hint = tk.Label(
        shot_bar,
        text="仅在你附上后随纸条发送",
        bg=P["card"],
        fg=P["muted"],
        font=(font_family, 8),
    )
    lbl_shot_hint.pack(side="right")

    # 弹窗级 Ctrl+V 智能分流：剪贴板为图片则直接入预览槽，否则放行正常文字粘贴
    def _on_dialog_ctrl_v(_event=None):
        raw_img = grab_clipboard_image()
        if raw_img:
            _attach_screenshot_bytes(raw_img, source_label="剪贴板贴图")
            return "break"
        return None

    dlg.bind("<Control-v>", _on_dialog_ctrl_v)
    dlg.bind("<Control-V>", _on_dialog_ctrl_v)

    # 3.6 选填署名（单行紧凑布局，自动回填上次署名）
    note_row = tk.Frame(form_view, bg=P["card"])
    note_row.pack(fill="x", pady=(2, 8))
    tk.Label(
        note_row,
        text="怎么称呼你（选填）",
        bg=P["card"],
        fg=P["text_sec"],
        font=(font_family, 8, "bold"),
    ).pack(side="left", padx=(0, 8))
    ent_note = tk.Entry(
        note_row,
        textvariable=var_reporter_note,
        bg=P["input_bg"],
        fg=P["ink"],
        insertbackground=P["ink"],
        relief="flat",
        highlightbackground=P["input_border"],
        highlightcolor=P["input_focus"],
        highlightthickness=1,
        font=(font_family, 9),
    )
    ent_note.pack(side="left", fill="x", expand=True, ipady=4)

    # 3.7 隐私勾选 + 可折叠「查看详情 ▾」
    privacy_row = tk.Frame(form_view, bg=P["card"])
    privacy_row.pack(fill="x", pady=(0, 4))

    chk_diag = tk.Checkbutton(
        privacy_row,
        text="附带本局脱敏进度与屏幕信息（不含账号与路径）",
        variable=var_include_diag,
        bg=P["card"],
        fg=P["text_sec"],
        selectcolor=P["well"],
        activebackground=P["card"],
        activeforeground=P["ink"],
        bd=0,
        highlightthickness=0,
        font=(font_family, 8),
        anchor="w",
        cursor="hand2",
    )
    chk_diag.pack(side="left", fill="x", expand=True)

    detail_box = tk.Frame(
        form_view,
        bg=P["well"],
        highlightbackground=P["divider"],
        highlightthickness=1,
        padx=9,
        pady=6,
    )
    scene_preview = _format_scene_mode_label(diag_info)
    hud_preview = "贴身角标" if diag_info.get("hud_mode") == "diegetic_badges" else "紧凑浮窗"
    env_preview_text = (
        f"版本 {diag_info.get('version', 'unknown')} · {diag_info.get('os', '')}\n"
        f"屏幕 {diag_info.get('screen_resolution', '未知')} ({diag_info.get('dpi_scale', 1.0)}×) · "
        f"游戏画面 {diag_info.get('game_client_size', '未检测')}\n"
        f"HUD {hud_preview} · 场景 {scene_preview} (第{diag_info.get('round', 0)}训 / R{diag_info.get('exp_round', 0)})"
    )
    lbl_env_detail = tk.Label(
        detail_box,
        text=env_preview_text,
        bg=P["well"],
        fg=P["muted"],
        font=(font_family, 8),
        anchor="w",
        justify="left",
        wraplength=max(300, init_w - 86),
    )
    lbl_env_detail.pack(fill="x")
    wrap_targets.append((lbl_env_detail, 86))

    def _toggle_details(_event=None) -> None:
        details_expanded[0] = not details_expanded[0]
        if details_expanded[0]:
            lbl_detail_toggle.configure(text="收起详情 ▴")
            detail_box.pack(fill="x", pady=(2, 6), after=privacy_row)
        else:
            lbl_detail_toggle.configure(text="查看详情 ▾")
            detail_box.pack_forget()
        _schedule_sync_scroll(10)

    lbl_detail_toggle = tk.Label(
        privacy_row,
        text="查看详情 ▾",
        bg=P["card"],
        fg=P["blue"],
        font=(font_family, 8, "bold"),
        cursor="hand2",
    )
    lbl_detail_toggle.pack(side="right", padx=(6, 0))
    lbl_detail_toggle.bind("<Button-1>", _toggle_details)

    if callable(show_mute_session_cb):
        chk_mute = tk.Checkbutton(
            form_view,
            text="本次运行不再自动弹出异常提示（仍可在控制台红条手动上报）",
            variable=var_mute_session,
            command=lambda: show_mute_session_cb(bool(var_mute_session.get())),
            bg=P["card"],
            fg=P["err_fg"],
            selectcolor=P["err_bg"],
            activebackground=P["card"],
            activeforeground=P["err_fg"],
            bd=0,
            highlightthickness=0,
            font=(font_family, 8, "bold"),
            anchor="w",
            justify="left",
            wraplength=max(300, init_w - 86),
            cursor="hand2",
        )
        chk_mute.pack(fill="x", pady=(4, 2))
        wrap_targets.append((chk_mute, 86))

    # ---- 页内「传球到位」感谢卡视图（提交成功后替换 form_view，绝不弹阻塞弹窗） ----
    success_view = tk.Frame(card, bg=P["card"])

    suc_mascot_row = tk.Frame(success_view, bg=P["card"])
    suc_mascot_row.pack(fill="x", pady=(6, 14))
    if mascot_photo is not None:
        tk.Label(suc_mascot_row, image=mascot_photo, bg=P["card"], bd=0).pack(side="left", padx=(0, 10))
    else:
        tk.Label(
            suc_mascot_row,
            text="HC",
            bg=P["orange"],
            fg="#FFFFFF",
            font=(font_family, 13, "bold"),
            width=3,
            padx=4,
            pady=8,
        ).pack(side="left", padx=(0, 10))

    suc_bubble = tk.Frame(
        suc_mascot_row,
        bg=P["ok_bg"],
        highlightbackground=P["ok_border"],
        highlightthickness=1,
        padx=10,
        pady=7,
    )
    suc_bubble.pack(side="left", fill="x", expand=True)
    var_suc_quip = tk.StringVar(value="传球到位！这张纸条我已经稳稳贴到战术板上啦～")
    lbl_suc_quip = tk.Label(
        suc_bubble,
        textvariable=var_suc_quip,
        bg=P["ok_bg"],
        fg=P["ok_fg"],
        font=(font_family, 9, "bold"),
        anchor="w",
        justify="left",
        wraplength=max(260, init_w - 150),
    )
    lbl_suc_quip.pack(fill="x")
    wrap_targets.append((lbl_suc_quip, 150))

    var_suc_headline = tk.StringVar(value="传球到位！已记入战术板")
    lbl_suc_headline = tk.Label(
        success_view,
        textvariable=var_suc_headline,
        bg=P["card"],
        fg=P["ink"],
        font=(font_family, 14, "bold"),
        anchor="w",
        justify="left",
        wraplength=max(320, init_w - 76),
    )
    lbl_suc_headline.pack(fill="x", pady=(0, 6))
    wrap_targets.append((lbl_suc_headline, 76))

    var_suc_sub = tk.StringVar(value="")
    lbl_suc_sub = tk.Label(
        success_view,
        textvariable=var_suc_sub,
        bg=P["card"],
        fg=P["text_sec"],
        font=(font_family, 9),
        anchor="w",
        justify="left",
        wraplength=max(320, init_w - 76),
    )
    lbl_suc_sub.pack(fill="x", pady=(0, 12))
    wrap_targets.append((lbl_suc_sub, 76))

    var_suc_badge = tk.StringVar(value="")
    lbl_suc_badge = tk.Label(
        success_view,
        textvariable=var_suc_badge,
        bg=P["bubble_bg"],
        fg=P["bubble_meta"],
        highlightbackground=P["bubble_border"],
        highlightthickness=1,
        font=(font_family, 9, "bold"),
        padx=10,
        pady=5,
        anchor="w",
    )
    lbl_suc_badge.pack(anchor="w", pady=(0, 16))

    suc_actions = tk.Frame(success_view, bg=P["card"])
    suc_actions.pack(fill="x", pady=(0, 6))
    suc_actions.columnconfigure(0, weight=1)
    suc_actions.columnconfigure(1, weight=1)

    def _copy_to_clipboard(text: str) -> None:
        try:
            dlg.clipboard_clear()
            dlg.clipboard_append(text)
            dlg.update()
        except Exception:
            pass

    def _on_copy_issue_no() -> None:
        no = current_issue_info.get("number", "")
        url = current_issue_info.get("url", "")
        clip_txt = f"#{no} {url}".strip() if no else url
        if clip_txt:
            _copy_to_clipboard(clip_txt)
            var_status.set(f"✓ 已复制编号 #{no} 与链接到剪贴板" if no else "✓ 已复制反馈链接到剪贴板")

    def _on_open_issue_url() -> None:
        url = current_issue_info.get("url", "")
        if url:
            webbrowser.open(url)
            var_status.set("已在浏览器打开反馈进展页面")

    def _on_open_discord() -> None:
        webbrowser.open(discord_url)
        var_status.set("已在浏览器打开 Discord 社区链接")

    def _show_form_view(reset_content: bool = False) -> None:
        _close_more_popup()
        if success_view.winfo_manager():
            success_view.pack_forget()
        if done_bar.winfo_manager():
            done_bar.pack_forget()
        if fail_bar.winfo_manager():
            fail_bar.pack_forget()
        if not form_view.winfo_manager():
            form_view.pack(fill="both", expand=True, padx=14, pady=(10, 10))
        if not btn_bar.winfo_manager():
            btn_bar.pack(side="bottom", fill="x")

        if reset_content:
            var_title.set("")
            title_user_edited[0] = False
            _set_title_expanded(False)
            txt_desc.delete("1.0", "end")
            placeholder_active[0] = False
            _apply_placeholder_if_empty(force_replace=True)
            _clear_screenshot()
            last_submitted_sig[0] = None
            var_status.set("写完直接点右下角发送，署名已为你自动记住～")

        btn_submit.configure(
            state="normal",
            text=(
                "一键免登发送错误报告"
                if (worker_url and is_auto_error)
                else ("递出纸条 · 免登直投" if worker_url else "打开 GitHub 提交")
            ),
        )
        scroll_canvas.yview_moveto(0.0)
        _schedule_sync_scroll(15)

    def _show_success_view(res: dict, submit_count: int, had_screenshot: bool = False) -> None:
        _close_more_popup()
        issue_no = str(res.get("issue_number") or "")
        issue_url = str(res.get("issue_url") or "")
        dedup = bool(res.get("deduplicated"))
        image_url = str(res.get("image_url") or "")
        skipped_reason = str(res.get("image_skipped_reason") or "")

        current_issue_info["number"] = issue_no
        current_issue_info["url"] = issue_url
        current_issue_info["deduplicated"] = dedup
        current_issue_info["image_url"] = image_url

        if dedup:
            var_suc_quip.set("刚才这张纸条已经收好啦，帮你合并进同一条记录，不用重复发～")
            var_suc_headline.set(f"已合并至原记录 #{issue_no}" if issue_no else "已合并至刚才的反馈记录")
        else:
            var_suc_quip.set("传球到位！这张纸条我已经稳稳贴到战术板上啦～")
            var_suc_headline.set(f"传球到位！已记入战术板 #{issue_no}" if issue_no else "传球到位！反馈已送达")

        sub_parts = ["感谢搭档顺手反馈，脱敏进度与日志已一并附好，排查起来超省心。"]
        if image_url:
            sub_parts.append("附带的游戏画面也已安全贴上（30 天后自动清理）。")
        elif had_screenshot and skipped_reason:
            sub_parts.append("文字与日志已送达（附图未能上传，不影响排查）。")
        var_suc_sub.set("\n".join(sub_parts))
        var_suc_badge.set(_format_local_counter_badge(submit_count))

        btn_suc_open.configure(state="normal" if issue_url else "disabled")
        btn_suc_copy.configure(state="normal" if (issue_no or issue_url) else "disabled")

        if form_view.winfo_manager():
            form_view.pack_forget()
        if fail_bar.winfo_manager():
            fail_bar.pack_forget()
        if btn_bar.winfo_manager():
            btn_bar.pack_forget()
        if not success_view.winfo_manager():
            success_view.pack(fill="both", expand=True, padx=16, pady=(12, 12))
        if not done_bar.winfo_manager():
            done_bar.pack(side="bottom", fill="x")

        var_status.set(f"✓ 已生成记录 #{issue_no} · 随时可点「查看进展」跟进修复" if issue_no else "✓ 反馈已送达！")
        scroll_canvas.yview_moveto(0.0)
        _schedule_sync_scroll(15)

    def _make_suc_btn(text: str, cmd) -> tk.Button:
        b = tk.Button(
            suc_actions,
            text=text,
            command=cmd,
            bg=P["btn_sec_bg"],
            fg=P["btn_sec_fg"],
            activebackground=P["btn_sec_hover"],
            activeforeground=P["ink"],
            relief="flat",
            bd=0,
            highlightbackground=P["btn_sec_border"],
            highlightthickness=1,
            font=(font_family, 9),
            padx=10,
            pady=7,
            cursor="hand2",
        )
        b.bind("<Enter>", lambda _e: b.configure(bg=P["btn_sec_hover"]) if str(b["state"]) == "normal" else None)
        b.bind("<Leave>", lambda _e: b.configure(bg=P["btn_sec_bg"]) if str(b["state"]) == "normal" else None)
        return b

    btn_suc_copy = _make_suc_btn("复制编号", _on_copy_issue_no)
    btn_suc_copy.grid(row=0, column=0, sticky="ew", padx=(0, 6), pady=(0, 8))
    btn_suc_open = _make_suc_btn("查看进展", _on_open_issue_url)
    btn_suc_open.grid(row=0, column=1, sticky="ew", padx=(6, 0), pady=(0, 8))
    btn_suc_discord = _make_suc_btn("去 Discord 聊两句", _on_open_discord)
    btn_suc_discord.grid(row=1, column=0, sticky="ew", padx=(0, 6))
    btn_suc_more = _make_suc_btn("再写一条", lambda: _show_form_view(reset_content=True))
    btn_suc_more.grid(row=1, column=1, sticky="ew", padx=(6, 0))

    # 感谢卡底部低打扰赞赏轻露出（纯自愿，不挡主操作）
    tk.Frame(success_view, bg=P["divider"], height=1).pack(fill="x", pady=(14, 10))
    suc_sponsor_row = tk.Frame(success_view, bg=P["card"])
    suc_sponsor_row.pack(fill="x", pady=(0, 4))

    def _on_open_sponsor_from_success() -> None:
        open_sponsor_dialog(
            dlg,
            is_dark=is_dark,
            apply_dark_titlebar_fn=apply_dark_titlebar_fn,
        )

    btn_suc_sponsor = tk.Button(
        suc_sponsor_row,
        text="☕ 请喝杯咖啡",
        command=_on_open_sponsor_from_success,
        bg=P["bubble_bg"],
        fg=P["bubble_meta"],
        activebackground=P["well_hover"],
        activeforeground=P["ink"],
        relief="flat",
        bd=0,
        highlightbackground=P["bubble_border"],
        highlightthickness=1,
        font=(font_family, 8, "bold"),
        padx=10,
        pady=5,
        cursor="hand2",
    )
    btn_suc_sponsor.pack(side="right", padx=(10, 0))
    btn_suc_sponsor.bind("<Enter>", lambda _e: btn_suc_sponsor.configure(bg=P["well_hover"], fg=P["ink"]))
    btn_suc_sponsor.bind("<Leave>", lambda _e: btn_suc_sponsor.configure(bg=P["bubble_bg"], fg=P["bubble_meta"]))

    lbl_suc_sponsor = tk.Label(
        suc_sponsor_row,
        text="永久免费开源，顺手的话也欢迎请作者喝杯咖啡～",
        bg=P["card"],
        fg=P["muted"],
        font=(font_family, 8),
        anchor="w",
        justify="left",
        wraplength=max(200, init_w - 200),
    )
    lbl_suc_sponsor.pack(side="left", fill="x", expand=True)
    wrap_targets.append((lbl_suc_sponsor, 200))

    # 感谢卡底栏完成按钮
    btn_done_close = tk.Button(
        done_bar,
        text="完成",
        command=dlg.destroy,
        bg=P["blue"],
        fg="#FFFFFF",
        activebackground=P["blue_dark"],
        activeforeground="#FFFFFF",
        relief="flat",
        bd=0,
        highlightthickness=0,
        font=(font_family, 9, "bold"),
        padx=22,
        pady=7,
        cursor="hand2",
    )
    btn_done_close.pack(side="right")

    # 鼠标滚轮支持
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

    # 业务逻辑：摘要 / 诊断包 / GitHub 降级 / Worker 直投
    def _effective_title_and_desc() -> tuple[str, str]:
        desc_s = _get_real_description()
        title_s = var_title.get().strip()
        if not title_s and desc_s:
            title_s = derive_title_from_description(desc_s, var_cat.get())
        return title_s, desc_s

    def _build_current_md() -> str:
        title_s, desc_s = _effective_title_and_desc()
        return build_issue_markdown(
            var_cat.get(),
            title_s,
            desc_s,
            diag_info,
            include_diag=var_include_diag.get(),
            zip_filename=exported_zip[0],
            reporter_note=var_reporter_note.get(),
        )

    def _on_export_zip() -> None:
        try:
            inc_diag = bool(var_include_diag.get())
            zpath = export_diagnostic_zip(
                diag_info,
                log_path=log_path,
                hud_config=hud_config,
                state_snapshot=(state_snapshot if inc_diag else None),
                runtime_error_path=(runtime_error_path if inc_diag else ""),
                include_screenshot=False,
                game_rect=tuple(game_rect) if game_rect else None,
                scan_diag=scan_diag,
                include_scan_diag=True,
                category_key=var_cat.get(),
                log_dir=log_dir,
                screenshot_bytes=(attached_shot["bytes"] if attached_shot.get("bytes") else b""),
                screenshot_mime=(attached_shot["mime"] if attached_shot.get("bytes") else ""),
                crowd_dict_status=crowd_dict_status,
            )
            exported_zip[0] = zpath
            var_status.set(f"✓ 已导出本地诊断包：{os.path.basename(zpath)}（可拖入 GitHub 或群聊）")
            reveal_file_in_explorer(zpath)
        except Exception as e:
            var_status.set(f"! 导出诊断包失败：{sanitize_text(str(e))}")

    def _on_copy_chat() -> None:
        title_s, desc_s = _effective_title_and_desc()
        summary = build_chat_summary(
            var_cat.get(),
            title_s,
            desc_s,
            diag_info,
            zip_filename=exported_zip[0],
        )
        _copy_to_clipboard(summary)
        var_status.set("✓ 已复制精简诊断摘要到剪贴板，可直接粘贴分享！")

    def _fallback_open_github() -> None:
        title_s, _desc_s = _effective_title_and_desc()
        md = _build_current_md()
        repo = meta.get("github_repo", "")
        url, truncated = build_github_issue_url(repo, var_cat.get(), title_s, md)
        if not url:
            _copy_to_clipboard(md)
            var_status.set("✓ 已将脱敏反馈内容复制到剪贴板，可直接发给开发者")
            return
        if truncated:
            _copy_to_clipboard(md)
        webbrowser.open(url)
        if truncated:
            var_status.set("已在浏览器打开 GitHub 并在剪贴板备好完整正文，页面内按 Ctrl+V 粘贴即可")
        else:
            var_status.set("已在浏览器打开预填的 GitHub Issue 页面！")

    def _show_failure_bar() -> None:
        if not fail_bar.winfo_manager():
            fail_bar.pack(side="bottom", fill="x", pady=(6, 0), before=lbl_status)

    def _hide_failure_bar() -> None:
        if fail_bar.winfo_manager():
            fail_bar.pack_forget()

    def _on_submit_primary() -> None:
        _close_more_popup()
        if not worker_url:
            _fallback_open_github()
            return
        if submitting[0]:
            return
        raw_title = var_title.get().strip()
        desc_s = _get_real_description()
        if not raw_title and not desc_s:
            var_status.set("先随便写一两句话告诉我遇到了什么吧～（不用填标题也能发）")
            txt_desc.focus_set()
            return

        cat_s = var_cat.get()
        title_s = raw_title or derive_title_from_description(desc_s, cat_s)
        inc_diag = bool(var_include_diag.get())
        note_s = var_reporter_note.get().strip()
        shot_b64 = attached_shot["b64"]
        shot_mime = attached_shot["mime"]
        cur_sig = (cat_s, title_s, desc_s, note_s, len(shot_b64))

        if last_submitted_sig[0] is not None and cur_sig == last_submitted_sig[0]:
            var_status.set(f"这条纸条刚才已经提交过（#{last_submitted_issue[0]}），无需重复发送～")
            return

        _hide_failure_bar()
        submitting[0] = True
        btn_submit.configure(state="disabled", text="正在递出纸条...")
        var_status.set("正在安全送出脱敏纸条" + ("与附带画面..." if shot_b64 else "..."))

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
                screenshot_b64=shot_b64,
                screenshot_mime=shot_mime,
                source="desktop",
                scan_diag=(scan_diag if inc_diag else None),
                hud_config=(hud_config if inc_diag else None),
                log_dir=(log_dir if inc_diag else ""),
                crowd_dict_status=(crowd_dict_status if inc_diag else None),
            )
            try:
                dlg.after(0, lambda: _on_worker_done(ok, res, cur_sig, note_s, bool(shot_b64)))
            except Exception:
                pass

        threading.Thread(target=_worker, daemon=True).start()

    def _on_worker_done(ok: bool, res: dict, submitted_sig=None, submitted_note: str = "", had_shot: bool = False) -> None:
        submitting[0] = False
        if ok:
            issue_no = str(res.get("issue_number") or "")
            last_submitted_sig[0] = submitted_sig
            last_submitted_issue[0] = issue_no
            submit_count = record_feedback_submission(submitted_note)
            _show_success_view(res, submit_count, had_screenshot=had_shot)
        else:
            try:
                btn_submit.configure(
                    state="normal",
                    text="一键免登发送错误报告" if is_auto_error else "递出纸条 · 免登直投",
                )
            except Exception:
                return
            err = sanitize_text(str(res.get("error") or "网络波动"))
            var_status.set(f"! 纸条暂时没传出去（{err}），可以重试或换下方备用方式")
            _show_failure_bar()

    # 填充失败页内温和补救条
    tk.Label(
        fail_bar,
        text="备用通道：",
        bg=P["err_bg"],
        fg=P["err_fg"],
        font=(font_family, 8, "bold"),
    ).pack(side="left", padx=(0, 6))
    for lbl_fb, cmd_fb in (
        ("重试提交", _on_submit_primary),
        ("浏览器提交", _fallback_open_github),
        ("导出诊断包", _on_export_zip),
    ):
        b_fb = tk.Button(
            fail_bar,
            text=lbl_fb,
            command=cmd_fb,
            bg=P["card"],
            fg=P["ink"],
            activebackground=P["well"],
            activeforeground=P["ink"],
            relief="flat",
            bd=0,
            highlightbackground=P["err_border"],
            highlightthickness=1,
            font=(font_family, 8),
            padx=9,
            pady=2,
            cursor="hand2",
        )
        b_fb.pack(side="left", padx=(0, 6))

    # 底部左侧「更多方式 ▾」自绘无边框主题悬浮卡（替代原生 tk.Menu，完美适配亮/暗主题且点外部必关）
    more_popup_ref: list = [None]
    more_popup_geom_ref: list = [None]

    def _is_inside_more_popup(widget) -> bool:
        pop = more_popup_ref[0]
        if pop is None or widget is None:
            return False
        try:
            if not pop.winfo_exists():
                return False
            return widget is pop or widget.winfo_toplevel() is pop
        except Exception:
            return False

    def _close_more_popup(_event=None) -> None:
        pop = more_popup_ref[0]
        more_popup_ref[0] = None
        more_popup_geom_ref[0] = None
        if pop is not None:
            try:
                if pop.winfo_exists():
                    pop.destroy()
            except Exception:
                pass
        try:
            if btn_more.winfo_exists():
                btn_more.configure(text="更多方式 ▾", bg=P["btn_sec_bg"])
        except Exception:
            pass

    def _on_dlg_click_maybe_dismiss_more(event=None) -> None:
        if more_popup_ref[0] is None:
            return
        w = getattr(event, "widget", None)
        if w is btn_more or _is_inside_more_popup(w):
            return
        _close_more_popup()

    def _on_dlg_focus_out_maybe_dismiss_more(_event=None) -> None:
        if more_popup_ref[0] is None:
            return

        def _check_focus() -> None:
            pop = more_popup_ref[0]
            if pop is None:
                return
            try:
                if not pop.winfo_exists():
                    more_popup_ref[0] = None
                    return
                fw = dlg.focus_get()
                if fw is None or fw.winfo_toplevel() not in (dlg, pop):
                    _close_more_popup()
            except Exception:
                _close_more_popup()

        try:
            dlg.after(30, _check_focus)
        except Exception:
            _close_more_popup()

    def _on_dlg_configure_maybe_dismiss_more(event=None) -> None:
        if more_popup_ref[0] is None or getattr(event, "widget", None) is not dlg:
            return
        try:
            cur_g = (dlg.winfo_x(), dlg.winfo_y(), dlg.winfo_width(), dlg.winfo_height())
            if more_popup_geom_ref[0] is not None and cur_g != more_popup_geom_ref[0]:
                _close_more_popup()
        except Exception:
            pass

    def _on_escape_dismiss_more(_event=None):
        if more_popup_ref[0] is not None:
            _close_more_popup()
            return "break"
        return None

    def _toggle_more_popup() -> None:
        if more_popup_ref[0] is not None:
            _close_more_popup()
            return

        pop = tk.Toplevel(dlg)
        pop.withdraw()
        pop.overrideredirect(True)
        pop.transient(dlg)
        pop.configure(bg=P["menu_border"])

        panel = tk.Frame(pop, bg=P["menu_bg"], padx=4, pady=5)
        panel.pack(fill="both", expand=True, padx=1, pady=1)

        menu_spec = (
            ("导出本地诊断包 (.zip)", "含脱敏环境与日志", _on_export_zip),
            ("复制群聊精简摘要", "适合群内或贴吧求助", _on_copy_chat),
            None,
            ("在浏览器打开 GitHub", "手动预填提交 Issue", _fallback_open_github),
            ("去 Discord 聊两句", "社群甩图与交流", _on_open_discord),
        )
        pop_items: list[dict] = []

        for entry in menu_spec:
            if entry is None:
                tk.Frame(panel, bg=P["divider"], height=1).pack(fill="x", padx=8, pady=4)
                continue
            item_title, item_hint, item_cmd = entry
            row = tk.Frame(panel, bg=P["menu_bg"], padx=10, pady=6, cursor="hand2")
            row.pack(fill="x")
            lbl_t = tk.Label(
                row,
                text=item_title,
                bg=P["menu_bg"],
                fg=P["menu_fg"],
                font=(font_family, 9),
                anchor="w",
                cursor="hand2",
            )
            lbl_t.pack(side="left")
            lbl_h = tk.Label(
                row,
                text=item_hint,
                bg=P["menu_bg"],
                fg=P["muted"],
                font=(font_family, 8),
                anchor="e",
                cursor="hand2",
            )
            lbl_h.pack(side="right", padx=(16, 0))

            def _make_handlers(r_w, t_w, h_w, fn_cmd):
                def _on_enter(_e=None):
                    try:
                        r_w.configure(bg=P["menu_active_bg"])
                        t_w.configure(bg=P["menu_active_bg"], fg=P["menu_active_fg"])
                        h_w.configure(bg=P["menu_active_bg"], fg=P["text_sec"])
                    except Exception:
                        pass

                def _on_leave(_e=None):
                    try:
                        r_w.configure(bg=P["menu_bg"])
                        t_w.configure(bg=P["menu_bg"], fg=P["menu_fg"])
                        h_w.configure(bg=P["menu_bg"], fg=P["muted"])
                    except Exception:
                        pass

                def _on_click(_e=None):
                    _close_more_popup()
                    fn_cmd()
                    return "break"

                return _on_enter, _on_leave, _on_click

            h_enter, h_leave, h_click = _make_handlers(row, lbl_t, lbl_h, item_cmd)
            for w_part in (row, lbl_t, lbl_h):
                w_part.bind("<Enter>", h_enter)
                w_part.bind("<Leave>", h_leave)
                w_part.bind("<Button-1>", h_click)

            pop_items.append({"label": item_title, "hint": item_hint, "row": row, "trigger": h_click})

        pop.bind("<Escape>", _on_escape_dismiss_more)
        pop.menu_items = pop_items  # 供单测与验证脚本核查与触发
        pop.update_idletasks()
        pw = max(258, pop.winfo_reqwidth())
        ph = pop.winfo_reqheight()
        bx = btn_more.winfo_rootx()
        by = btn_more.winfo_rooty()
        sw = max(640, dlg.winfo_screenwidth() or 1440)
        sh = max(480, dlg.winfo_screenheight() or 900)
        px = max(8, min(bx, sw - pw - 8))
        py = by - ph - 6
        if py < 8:
            py = min(sh - ph - 8, by + max(28, btn_more.winfo_height()) + 6)
        pop.geometry(f"{pw}x{ph}+{px}+{py}")
        pop.deiconify()
        pop.lift()

        more_popup_ref[0] = pop
        try:
            more_popup_geom_ref[0] = (dlg.winfo_x(), dlg.winfo_y(), dlg.winfo_width(), dlg.winfo_height())
            btn_more.configure(text="更多方式 ▴", bg=P["btn_sec_hover"])
        except Exception:
            pass

    def _on_dlg_destroy(event=None) -> None:
        if getattr(event, "widget", None) is dlg:
            _cancel_pending_sync_job()
            _close_more_popup()

    dlg.bind("<Button-1>", _on_dlg_click_maybe_dismiss_more, add="+")
    dlg.bind("<FocusOut>", _on_dlg_focus_out_maybe_dismiss_more, add="+")
    dlg.bind("<Configure>", _on_dlg_configure_maybe_dismiss_more, add="+")
    dlg.bind("<Escape>", _on_escape_dismiss_more, add="+")
    dlg.bind("<Destroy>", _on_dlg_destroy, add="+")

    btn_more = tk.Button(
        btn_bar,
        text="更多方式 ▾",
        command=_toggle_more_popup,
        bg=P["btn_sec_bg"],
        fg=P["btn_sec_fg"],
        activebackground=P["btn_sec_hover"],
        activeforeground=P["ink"],
        relief="flat",
        bd=0,
        highlightbackground=P["btn_sec_border"],
        highlightthickness=1,
        font=(font_family, 9),
        padx=12,
        pady=7,
        cursor="hand2",
    )
    btn_more.pack(side="left", padx=(0, 10))
    btn_more.bind("<Enter>", lambda _e: btn_more.configure(bg=P["btn_sec_hover"]))
    btn_more.bind("<Leave>", lambda _e: btn_more.configure(bg=P["btn_sec_hover"] if more_popup_ref[0] is not None else P["btn_sec_bg"]))

    submit_bg = P["orange"] if worker_url else P["blue"]
    submit_hover = P["orange_dark"] if worker_url else P["blue_dark"]
    submit_text = (
        "一键免登发送错误报告"
        if (worker_url and is_auto_error)
        else ("递出纸条 · 免登直投" if worker_url else "打开 GitHub 提交")
    )
    btn_submit = tk.Button(
        btn_bar,
        text=submit_text,
        command=_on_submit_primary,
        bg=submit_bg,
        fg="#FFFFFF",
        activebackground=submit_hover,
        activeforeground="#FFFFFF",
        relief="flat",
        bd=0,
        highlightthickness=0,
        font=(font_family, 9, "bold"),
        padx=14,
        pady=7,
        cursor="hand2",
    )
    btn_submit.pack(side="right", fill="x", expand=True)
    btn_submit.bind("<Enter>", lambda _e: btn_submit.configure(bg=submit_hover) if str(btn_submit["state"]) == "normal" else None)
    btn_submit.bind("<Leave>", lambda _e: btn_submit.configure(bg=submit_bg) if str(btn_submit["state"]) == "normal" else None)

    # 暴露轻量测试与离屏验证引用（不污染公开模块 API）
    dlg.feedback_state = {
        "is_dark": dark_mode,
        "var_cat": var_cat,
        "var_title": var_title,
        "var_reporter_note": var_reporter_note,
        "var_status": var_status,
        "var_mascot_quip": var_mascot_quip,
        "var_include_diag": var_include_diag,
        "var_shot_alert": var_shot_alert,
        "attached_shot": attached_shot,
        "select_category": _select_category,
        "get_description": _get_real_description,
        "set_description": _set_real_description,
        "attach_screenshot_bytes": _attach_screenshot_bytes,
        "clear_screenshot": _clear_screenshot,
        "show_shot_alert": _show_shot_alert,
        "clear_shot_alert": _clear_shot_alert,
        "on_capture_game_screen": _on_capture_game_screen,
        "on_paste_clipboard_button": _on_paste_clipboard_button,
        "on_pick_image_file": _on_pick_image_file,
        "toggle_more_popup": _toggle_more_popup,
        "close_more_popup": _close_more_popup,
        "get_more_popup": lambda: more_popup_ref[0],
        "on_outside_click": _on_dlg_click_maybe_dismiss_more,
        "on_escape_dismiss_more": _on_escape_dismiss_more,
        "toggle_title_row": _set_title_expanded,
        "toggle_details": _toggle_details,
        "show_success_view": _show_success_view,
        "show_form_view": _show_form_view,
        "on_submit_primary": _on_submit_primary,
        "on_worker_done": _on_worker_done,
        "on_dialog_ctrl_v": _on_dialog_ctrl_v,
        "txt_desc": txt_desc,
        "ent_title": ent_title,
        "btn_submit": btn_submit,
        "btn_more": btn_more,
        "btn_capture": btn_capture,
        "btn_paste": btn_paste,
        "btn_pick": btn_pick,
        "chip_buttons": chip_buttons,
        "form_view": form_view,
        "success_view": success_view,
        "thumb_frame": thumb_frame,
        "shot_alert_frame": shot_alert_frame,
        "detail_box": detail_box,
        "fail_bar": fail_bar,
        "mascot_photo": mascot_photo,
        "lbl_maint_notice": lbl_maint_notice,
        "btn_suc_sponsor": btn_suc_sponsor,
    }

    _schedule_sync_scroll(30)
    return dlg


def _resolve_site_asset(rel_candidates: tuple[str, ...], base_dir: Optional[str] = None) -> str:
    """按优先级探测本地站点图片资源（兼容开发态、公开仓、冻结态与 PyInstaller _MEIPASS）。"""
    roots: list[str] = []
    for cand in (
        base_dir,
        getattr(pc, "BASE_DIR", ""),
        getattr(sys, "_MEIPASS", ""),
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    ):
        s = str(cand or "").strip()
        if s and s not in roots:
            roots.append(s)

    for root in roots:
        for rel in rel_candidates:
            full = os.path.join(root, rel)
            if os.path.isfile(full):
                return full
    return ""


def resolve_sponsor_qr_path(base_dir: Optional[str] = None) -> str:
    """探测本地微信赞赏码图片路径。"""
    return _resolve_site_asset(SPONSOR_QR_REL_CANDIDATES, base_dir)


def resolve_alipay_qr_path(base_dir: Optional[str] = None) -> str:
    """探测本地支付宝收款码图片路径。"""
    return _resolve_site_asset(ALIPAY_QR_REL_CANDIDATES, base_dir)


def open_sponsor_dialog(
    parent,
    *,
    is_dark: bool = False,
    apply_dark_titlebar_fn: Optional[Callable[[object, bool], None]] = None,
    qr_image_path: Optional[str] = None,
    alipay_image_path: Optional[str] = None,
    sponsor_page_url: str = "",
    afdian_url: str = "",
    grab_modal: bool = True,
):
    """弹出低打扰赞赏窗口（微信 + 支付宝双码并排，单码时居中大图，缺图时优雅回退至官网 #support）。"""
    if tk is None:
        return None

    meta = load_app_meta()
    page_url = str(sponsor_page_url or meta.get("sponsor_page_url") or SPONSOR_PAGE_URL_DEFAULT).strip()
    if not page_url:
        page_url = SPONSOR_PAGE_URL_DEFAULT
    ext_afdian = str(afdian_url or meta.get("afdian_url") or "").strip()

    P = _PALETTE_DARK if is_dark else _PALETTE_LIGHT
    font_family = "Microsoft YaHei UI" if pc.IS_WINDOWS else "Noto Sans CJK SC"

    qr_path = str(qr_image_path).strip() if qr_image_path is not None else resolve_sponsor_qr_path()
    ali_path = str(alipay_image_path).strip() if alipay_image_path is not None else resolve_alipay_qr_path()

    def _load_qr(path: str, size: int):
        if not path or not os.path.isfile(path):
            return None
        try:
            from PIL import Image  # type: ignore

            with Image.open(path) as im:
                rgb = im.convert("RGB")
                resample = getattr(getattr(Image, "Resampling", Image), "LANCZOS", Image.BICUBIC)
                return rgb.resize((size, size), resample)
        except Exception:
            return None

    dual = bool(qr_path and os.path.isfile(qr_path) and ali_path and os.path.isfile(ali_path))
    qr_size = 176 if dual else 208
    # (标签, 品牌色, PIL 图)；顺序固定：微信在左、支付宝在右
    qr_specs = [
        ("微信", "#07C160", _load_qr(qr_path, qr_size)),
        ("支付宝", "#1677FF", _load_qr(ali_path, qr_size)),
    ]
    qr_specs = [spec for spec in qr_specs if spec[2] is not None]

    dlg = tk.Toplevel(parent)
    dlg.title("请作者喝杯咖啡 — HoopCoach")
    dlg.configure(bg=P["bg"])
    dlg.resizable(False, False)
    try:
        dlg.transient(parent)
    except Exception:
        pass

    qr_items: list[tuple[str, str, object]] = []
    for lbl, color, pil_img in qr_specs:
        ph = _pil_to_tk_photo(pil_img, master=dlg)
        if ph is not None:
            qr_items.append((lbl, color, ph))
    qr_photo = qr_items[0][2] if qr_items else None

    init_w = 444 if len(qr_items) >= 2 else 396
    if len(qr_items) >= 2:
        init_h = 466
    elif qr_photo is not None:
        init_h = 492
    else:
        init_h = 310
    if ext_afdian:
        init_h += 38

    try:
        parent.update_idletasks()
        pw = parent.winfo_width() or 548
        ph = parent.winfo_height() or 640
        px = parent.winfo_rootx()
        py = parent.winfo_rooty()
        x = max(24, px + (pw - init_w) // 2)
        y = max(24, py + (ph - init_h) // 2)
        dlg.geometry(f"{init_w}x{init_h}+{x}+{y}")
    except Exception:
        dlg.geometry(f"{init_w}x{init_h}")

    if callable(apply_dark_titlebar_fn):
        try:
            apply_dark_titlebar_fn(dlg, bool(is_dark))
        except Exception:
            pass

    img_refs: list = [ph for _lbl, _c, ph in qr_items]
    dlg._sponsor_img_refs = img_refs  # type: ignore[attr-defined]

    def _clear_sponsor_refs(ev=None, _d=dlg, _refs=img_refs) -> None:
        if ev is not None and getattr(ev, "widget", None) is not _d:
            return
        _refs.clear()
        try:
            _d._sponsor_img_refs = None  # type: ignore[attr-defined]
        except Exception:
            pass

    dlg.bind("<Destroy>", _clear_sponsor_refs, add="+")

    # 顶部 3 色运动彩带
    ribbon = tk.Frame(dlg, bg=P["blue"], height=4)
    ribbon.pack(fill="x")
    ribbon.pack_propagate(False)
    tk.Frame(ribbon, bg=P["blue"]).place(relx=0.0, rely=0.0, relwidth=0.52, relheight=1.0)
    tk.Frame(ribbon, bg=P["orange"]).place(relx=0.52, rely=0.0, relwidth=0.30, relheight=1.0)
    tk.Frame(ribbon, bg=P["gold"]).place(relx=0.82, rely=0.0, relwidth=0.18, relheight=1.0)

    # 顶栏
    hdr_shell = tk.Frame(dlg, bg=P["card"])
    hdr_shell.pack(fill="x")
    hdr = tk.Frame(hdr_shell, bg=P["card"])
    hdr.pack(fill="x", padx=16, pady=(12, 10))
    tk.Frame(hdr_shell, bg=P["border"], height=2).pack(fill="x")

    hdr_top = tk.Frame(hdr, bg=P["card"])
    hdr_top.pack(fill="x")
    tk.Label(
        hdr_top,
        text="☕ 随心支持",
        bg=P["gold"],
        fg="#101B33",
        font=(font_family, 8, "bold"),
        padx=7,
        pady=2,
        highlightbackground=P["border"],
        highlightthickness=1,
    ).pack(side="left", padx=(0, 8))
    tk.Label(
        hdr_top,
        text="请作者喝杯咖啡",
        bg=P["card"],
        fg=P["ink"],
        font=(font_family, 11, "bold"),
        anchor="w",
    ).pack(side="left")

    tk.Label(
        hdr,
        text="HoopCoach 永久免费开源，赞赏仅用于补贴域名与业余维护成本～",
        bg=P["card"],
        fg=P["muted"],
        font=(font_family, 8),
        anchor="w",
        justify="left",
        wraplength=init_w - 36,
    ).pack(fill="x", pady=(6, 0))

    # 底部按钮条（先锚定防挤压）
    footer_shell = tk.Frame(dlg, bg=P["card"])
    footer_shell.pack(side="bottom", fill="x")
    tk.Frame(footer_shell, bg=P["divider"], height=1).pack(fill="x")
    footer = tk.Frame(footer_shell, bg=P["card"])
    footer.pack(fill="x", padx=16, pady=(10, 12))

    def _close(_ev=None) -> None:
        try:
            dlg.destroy()
        except Exception:
            pass

    def _open_page() -> None:
        try:
            webbrowser.open(page_url)
        except Exception:
            pass

    btn_open_page = tk.Button(
        footer,
        text="官网支持页 ↗",
        command=_open_page,
        bg=P["btn_sec_bg"],
        fg=P["btn_sec_fg"],
        activebackground=P["btn_sec_hover"],
        activeforeground=P["ink"],
        relief="flat",
        bd=0,
        highlightbackground=P["btn_sec_border"],
        highlightthickness=1,
        font=(font_family, 8),
        padx=10,
        pady=5,
        cursor="hand2",
    )
    btn_open_page.pack(side="left")
    btn_open_page.bind("<Enter>", lambda _e: btn_open_page.configure(bg=P["btn_sec_hover"]))
    btn_open_page.bind("<Leave>", lambda _e: btn_open_page.configure(bg=P["btn_sec_bg"]))

    btn_close = tk.Button(
        footer,
        text="关闭",
        command=_close,
        bg=P["blue"],
        fg="#FFFFFF",
        activebackground=P["blue_dark"],
        activeforeground="#FFFFFF",
        relief="flat",
        bd=0,
        highlightthickness=0,
        font=(font_family, 9, "bold"),
        padx=20,
        pady=5,
        cursor="hand2",
    )
    btn_close.pack(side="right")
    btn_close.bind("<Enter>", lambda _e: btn_close.configure(bg=P["blue_dark"]))
    btn_close.bind("<Leave>", lambda _e: btn_close.configure(bg=P["blue"]))

    # 主体卡片
    body = tk.Frame(dlg, bg=P["bg"])
    body.pack(fill="both", expand=True, padx=16, pady=12)

    shadow = tk.Frame(body, bg=P["card_shadow"])
    shadow.pack(fill="both", expand=True)
    card = tk.Frame(
        shadow,
        bg=P["card"],
        highlightbackground=P["border"],
        highlightthickness=1,
        padx=16,
        pady=14,
    )
    card.pack(fill="both", expand=True, padx=(0, 3), pady=(0, 3))

    btn_fallback_page = None
    if qr_items:
        qr_row = tk.Frame(card, bg=P["card"])
        qr_row.pack(pady=(2, 10))
        for idx, (lbl, color, photo) in enumerate(qr_items):
            col = tk.Frame(qr_row, bg=P["card"])
            col.pack(side="left", padx=(0, 14) if idx < len(qr_items) - 1 else (0, 0))
            qr_wrap = tk.Frame(
                col,
                bg="#FFFFFF",
                highlightbackground=P["border"],
                highlightthickness=1,
                padx=4,
                pady=4,
            )
            qr_wrap.pack()
            tk.Label(qr_wrap, image=photo, bg="#FFFFFF", bd=0).pack()
            cap = tk.Frame(col, bg=P["card"])
            cap.pack(pady=(6, 0))
            tk.Label(cap, text="●", bg=P["card"], fg=color, font=(font_family, 8)).pack(side="left", padx=(0, 4))
            tk.Label(cap, text=lbl, bg=P["card"], fg=P["ink"], font=(font_family, 9, "bold")).pack(side="left")
        scan_hint = "微信 / 支付宝扫一扫" if len(qr_items) >= 2 else f"{qr_items[0][0]}扫一扫"
        tk.Label(
            card,
            text=f"{scan_hint} · 纯属自愿，用得顺手就是最大鼓励～",
            bg=P["card"],
            fg=P["text_sec"],
            font=(font_family, 9, "bold"),
            justify="center",
            wraplength=init_w - 72,
        ).pack(pady=(0, 2))
        tk.Label(
            card,
            text="所有功能完全免费开放，绝无付费墙或门槛",
            bg=P["card"],
            fg=P["muted"],
            font=(font_family, 8),
            justify="center",
            wraplength=init_w - 72,
        ).pack()
    else:
        tk.Label(
            card,
            text="当前未找到本地赞赏码图片",
            bg=P["card"],
            fg=P["ink"],
            font=(font_family, 10, "bold"),
            justify="center",
        ).pack(pady=(8, 6))
        tk.Label(
            card,
            text="可以点击下方按钮前往官网支持区扫码，所有功能同样永久免费开放～",
            bg=P["card"],
            fg=P["text_sec"],
            font=(font_family, 8),
            justify="center",
            wraplength=init_w - 76,
        ).pack(pady=(0, 12))
        btn_fallback_page = tk.Button(
            card,
            text="打开官网赞赏页 ↗",
            command=_open_page,
            bg=P["orange"],
            fg="#FFFFFF",
            activebackground=P["orange_dark"],
            activeforeground="#FFFFFF",
            relief="flat",
            bd=0,
            highlightthickness=0,
            font=(font_family, 9, "bold"),
            padx=16,
            pady=7,
            cursor="hand2",
        )
        btn_fallback_page.pack()
        btn_fallback_page.bind("<Enter>", lambda _e: btn_fallback_page.configure(bg=P["orange_dark"]))
        btn_fallback_page.bind("<Leave>", lambda _e: btn_fallback_page.configure(bg=P["orange"]))

    btn_afdian = None
    if ext_afdian:
        btn_afdian = tk.Button(
            card,
            text="前往爱发电支持 ↗",
            command=lambda u=ext_afdian: webbrowser.open(u),
            bg=P["bubble_bg"],
            fg=P["bubble_meta"],
            activebackground=P["well_hover"],
            activeforeground=P["ink"],
            relief="flat",
            bd=0,
            highlightbackground=P["bubble_border"],
            highlightthickness=1,
            font=(font_family, 8, "bold"),
            padx=12,
            pady=5,
            cursor="hand2",
        )
        btn_afdian.pack(pady=(10, 0))

    dlg.sponsor_state = {  # type: ignore[attr-defined]
        "is_dark": bool(is_dark),
        "qr_path": qr_path,
        "alipay_path": ali_path,
        "has_qr_image": qr_photo is not None,
        "qr_labels": [lbl for lbl, _c, _ph in qr_items],
        "sponsor_page_url": page_url,
        "afdian_url": ext_afdian,
        "btn_open_page": btn_open_page,
        "btn_fallback_page": btn_fallback_page,
        "btn_afdian": btn_afdian,
        "btn_close": btn_close,
    }

    dlg.protocol("WM_DELETE_WINDOW", _close)
    dlg.bind("<Escape>", _close)
    dlg.bind("<Return>", _close)
    if grab_modal:
        try:
            dlg.grab_set()
        except Exception:
            pass
    try:
        btn_close.focus_set()
    except Exception:
        pass
    return dlg
