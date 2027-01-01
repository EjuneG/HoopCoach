#!/usr/bin/env python3
"""
HoopCoach 零知识端到端加密多端自动漫游引擎 (src/cloud_sync.py)

核心原则：
1. 纯 Python 标准库实现（零新第三方 pip 依赖，100% 兼容 Windows rt1 冻结壳）；
2. 默认关闭、自愿开启；客户端绝不向云端上传本机路径、用户名、Token、日志文件或原始 UID；
3. 零知识端到端认证加密（PBKDF2-HMAC-SHA256 + HKDF-like HMAC 域分离 + SHA-256 CTR + Encrypt-then-MAC）；
4. 三层真值 CRDT 无冲突双向合并：
   - 笔记池：日志真值精度 > 详情扫描 > 列表视觉扫描，物理指纹原地升格，借用双桶 borrow_sources 取并集，软归档协调；
   - 器材池：日志真值优先，等级/突破/觉醒取更高有效值，authoritative_sweep 以更新的盘点时间戳为准；
   - 手动覆写：per-key LWW + 删除墓碑 (_deleted)，防止删除后被旧端复活；
   - 偏好设置：严格白名单 + 深度路径/敏感词脱敏。
"""

from __future__ import annotations

import base64
import copy
import datetime
import glob
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import sys
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import zlib
from dataclasses import dataclass
from typing import Any, Optional

_SRC_DIR = os.path.dirname(os.path.abspath(__file__))
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

from platform_compat import BASE_DIR, fetch_url_resilient, resolve_game_dirs  # noqa: E402
import note_advisor  # noqa: E402
try:
    import storage_io  # noqa: E402
except ImportError:  # pragma: no cover
    from src import storage_io  # noqa: E402
try:
    import profile_store  # noqa: E402
except ImportError:  # pragma: no cover
    from src import profile_store  # noqa: E402

# =====================================================================
# 常量与异常定义（暴露路径常量便于热更保护与公开导出脱敏集成）
# =====================================================================

CLOUD_SYNC_CONFIG_RELPATH = "config/cloud_sync.json"
CLOUD_SYNC_CONFIG_FILE = os.path.join(BASE_DIR, "config", "cloud_sync.json")
CLOUD_SYNC_CONFIG_FILE_MODE = 0o600
APP_META_FILE = os.path.join(BASE_DIR, "config", "app_meta.json")

DEFAULT_WORKER_BASE_URL = "https://api.614614614.xyz"
DEFAULT_SYNC_ENDPOINT = f"{DEFAULT_WORKER_BASE_URL}/api/sync"

SYNC_PROTO_VERSION = 1
SYNC_BUNDLE_SCHEMA_VERSION = 1
SYNC_CONFIG_SCHEMA_VERSION = 1

PBKDF2_ITERATIONS = 200_000
PBKDF2_DOMAIN_SALT = b"HoopCoach.CloudSync.v1.PBKDF2.Salt"
SLOT_ID_DOMAIN = b"hoopcoach:sync:v1:slot_id\x01"
ENC_KEY_DOMAIN = b"hoopcoach:sync:v1:enc_key\x01"
MAC_KEY_DOMAIN = b"hoopcoach:sync:v1:mac_key\x01"

NONCE_LEN = 16
MAC_LEN = 32
MAX_SYNC_PAYLOAD_BYTES = 128 * 1024
MAX_DECOMPRESSED_BYTES = 4 * 1024 * 1024

_SYNC_IO_LOCK = threading.RLock()
_SLOT_ID_RE = re.compile(r"^[0-9a-f]{64}$")
_UID_SAFE_RE = re.compile(r"^[A-Za-z0-9_.\-]{1,64}$")
_LOG_TS_RE = re.compile(r"^(\d{2})_(\d{2})___(\d{2})_(\d{2})_(\d{2})")
_VISUAL_TS_RE = re.compile(r"visual_(\d{2})_(\d{2})(?:_(\d{2})_(\d{2}))?")

# 易读中文漫游口令词库（篮球少女主题，各 64 词 + 6 位无歧义字母数字混合后缀 -> 熵值 ~41.7 bits >= 40 bits）
PASSPHRASE_PREFIX_WORDS = (
    # 原有 16 词（保持向后兼容）
    "北空",
    "伊澄",
    "樱海",
    "苍骑",
    "圣山",
    "青岚",
    "明日叶",
    "圣菲",
    "闪耀",
    "巅峰",
    "晴空",
    "星夜",
    "疾风",
    "晨曦",
    "流火",
    "凌霄",
    # 扩充 48 词（共 64 词）
    "赤焰",
    "碧波",
    "银翼",
    "绯樱",
    "霜刃",
    "雷鸣",
    "霓虹",
    "极光",
    "曙光",
    "苍穹",
    "岚影",
    "翠羽",
    "金羽",
    "炽光",
    "惊雷",
    "追风",
    "逐月",
    "踏雪",
    "凌波",
    "破晓",
    "繁星",
    "银河",
    "彩云",
    "朝露",
    "晚霞",
    "飞燕",
    "苍鹰",
    "白鹿",
    "玉衡",
    "天枢",
    "瑶光",
    "开阳",
    "炽阳",
    "皓月",
    "清风",
    "细雨",
    "鸣蝉",
    "初雪",
    "枫红",
    "兰亭",
    "晴岚",
    "沧海",
    "青羽",
    "紫电",
    "玄冰",
    "烈风",
    "景明",
    "嘉禾",
)

PASSPHRASE_ACTION_WORDS = (
    # 原有 16 词（保持向后兼容）
    "三分",
    "扣篮",
    "绝杀",
    "盖帽",
    "抢断",
    "快攻",
    "空接",
    "篮板",
    "突破",
    "传球",
    "后仰",
    "哨声",
    "逆转",
    "连胜",
    "制胜",
    "全能",
    # 扩充 48 词（共 64 词）
    "抛投",
    "急停",
    "变向",
    "补篮",
    "补扣",
    "暴扣",
    "远投",
    "中投",
    "勾手",
    "擦板",
    "妙传",
    "助攻",
    "策应",
    "挡拆",
    "联防",
    "协防",
    "盯防",
    "封盖",
    "截断",
    "运球",
    "控场",
    "压哨",
    "反击",
    "追分",
    "领跑",
    "翻盘",
    "冲刺",
    "飞跃",
    "起跳",
    "滞空",
    "滑翔",
    "转身",
    "撤步",
    "欧洲步",
    "挑篮",
    "干拔",
    "跳投",
    "罚球",
    "跳球",
    "争球",
    "突分",
    "顺下",
    "切入",
    "空切",
    "追帽",
    "血帽",
    "绝平",
    "夺冠",
)

# 去除易混淆字符 (0/O/1/I/L) 的 31 字符字母数字表，6 位混合熵 = 6 * log2(31) ≈ 29.73 bits，总熵 ≈ 41.73 bits
PASSPHRASE_SUFFIX_ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"
PASSPHRASE_SUFFIX_LEN = 6

# 仅允许同步的无路径安全偏好键白名单（与 config/hud_config.json 对齐）
SAFE_PREF_TOP_KEYS = (
    "diegetic_mode",
    "auto_check_updates",
    "show_changelog_after_update",
    "last_seen_changelog_version",
    "strategy_name",
    "follow_game_focus",
    "recommendations",
    "focus",
    "theme",
    "ui_theme",
    "hud_style",
)

_SENSITIVE_KEY_FRAGMENTS = (
    "path",
    "dir",
    "folder",
    "file",
    "token",
    "secret",
    "password",
    "passphrase",
    "cookie",
    "auth",
    "uid",
    "user",
    "home",
    "log_file",
    "api_key",
)

_PATH_LIKE_PATTERNS = (
    re.compile(r"[A-Za-z]:[\\/]"),
    re.compile(r"^/(?:home|Users|root|var|tmp|mnt|opt|etc|Volumes)/", re.I),
    re.compile(r"\\\\[A-Za-z0-9_.\-]+\\"),
    re.compile(r"(?:^|[\s\"'])(?:/home/|/Users/|C:\\Users\\|D:\\)", re.I),
)

_DASH_CHARS = "\u2010\u2011\u2012\u2013\u2014\u2015\u2212\ufe63\uff0d"
_DASH_TRANS = str.maketrans({ch: "-" for ch in _DASH_CHARS})


class CloudSyncError(Exception):
    """云漫游模块基础异常。"""


class CloudSyncAuthError(CloudSyncError):
    """密文 MAC 认证失败（口令错误、UID 不匹配或数据被篡改）。"""


class CloudSyncFormatError(CloudSyncError):
    """密文帧格式、版本、压缩或 JSON 载荷异常。"""


class CloudSyncPayloadTooLargeError(CloudSyncError):
    """同步载荷体积超过 128 KB 上限。"""


@dataclass(frozen=True)
class SyncKeys:
    """本地零知识派生密钥三元组（仅驻留内存，绝不上传服务端）。"""

    slot_id: str
    enc_key: bytes
    mac_key: bytes


# =====================================================================
# 通用工具：原子落盘、时间戳解析、端点规范化
# =====================================================================

def _atomic_write_json(path: str, payload: Any, *, mode: Optional[int] = None) -> None:
    storage_io.atomic_write_json(
        path,
        payload,
        indent=2,
        ensure_ascii=False,
        mode=mode,
        fsync=True,
    )


def _read_json_dict(path: str) -> dict:
    if not path:
        return {}
    data, status = storage_io.read_json_safe(path, default={}, locked=True)
    return data if (status == "ok" and isinstance(data, dict)) else {}


def _now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_timestamp(value: Any) -> float:
    """兼容 epoch 数值、ISO 8601 字符串及 YYYY-MM-DD HH:MM:SS 字符串的时间戳解析。"""
    if value is None or isinstance(value, bool):
        return 0.0
    if isinstance(value, (int, float)):
        return float(value) if value > 0 else 0.0
    s = str(value).strip()
    if not s:
        return 0.0
    try:
        num = float(s)
        return num if num > 0 else 0.0
    except ValueError:
        pass
    try:
        iso_s = s[:-1] + "+00:00" if s.endswith("Z") else s
        dt = datetime.datetime.fromisoformat(iso_s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.timezone.utc)
        return dt.timestamp()
    except ValueError:
        pass
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y/%m/%d %H:%M:%S", "%Y-%m-%d"):
        try:
            dt = datetime.datetime.strptime(s, fmt).replace(tzinfo=datetime.timezone.utc)
            return dt.timestamp()
        except ValueError:
            continue
    return 0.0


def resolve_default_sync_endpoint(base_dir: Optional[str] = None) -> str:
    """从 config/app_meta.json 推导默认云漫游端点，缺失时回退内置官方 Worker 地址。"""
    root = base_dir or BASE_DIR
    meta = _read_json_dict(os.path.join(root, "config", "app_meta.json"))
    raw_base = str(meta.get("sync_worker_url") or meta.get("feedback_worker_url") or "").strip()
    if not raw_base:
        return DEFAULT_SYNC_ENDPOINT
    return normalize_sync_endpoint(raw_base)


def normalize_sync_endpoint(endpoint: Optional[str], base_dir: Optional[str] = None) -> str:
    """规范化同步接口 URL（支持传入根域名或完整 `/api/sync` 路径）。"""
    raw = str(endpoint or "").strip()
    if not raw:
        return resolve_default_sync_endpoint(base_dir=base_dir)
    raw = raw.rstrip("/")
    if raw.endswith("/api/sync"):
        return raw
    return f"{raw}/api/sync"


# =====================================================================
# 账号锚点探测 & 脱敏掩码
# =====================================================================

def _normalize_uid(raw_uid: Optional[str]) -> Optional[str]:
    if raw_uid is None:
        return None
    s = str(raw_uid).strip()
    if not s:
        return None
    if s.lower().startswith("ob_"):
        s = s[3:].strip()
    if not s or ".." in s or "/" in s or "\\" in s:
        return None
    if not _UID_SAFE_RE.match(s):
        return None
    return s


def mask_account_uid(uid: Optional[str]) -> str:
    """生成仅用于本机 UI 展示的脱敏账号提示，绝不暴露完整 UID。"""
    norm = _normalize_uid(uid)
    if not norm:
        return ""
    if len(norm) <= 4:
        return "ob_***"
    return f"ob_***{norm[-4:]}"


def _ob_dir_activity_mtime(ob_path: str) -> float:
    best = 0.0
    try:
        best = max(best, float(os.path.getmtime(ob_path)))
    except OSError:
        pass
    try:
        with os.scandir(ob_path) as it:
            for entry in it:
                try:
                    best = max(best, float(entry.stat().st_mtime))
                except OSError:
                    continue
    except OSError:
        pass
    return best


def detect_account_uid(
    docs_dir: Optional[str] = None,
    explicit_uid: Optional[str] = None,
) -> Optional[str]:
    """
    自动探测玩家账号 UID：
    1. 优先采用显式传入的 `explicit_uid`（自动兼容带/不带 `ob_` 前缀）；
    2. 扫描游戏 `Documents/ob_<uid>` 目录，若存在多个 `ob_*` 账号目录，优先取最新活跃修改的目录；
    3. 目录不存在或未找到时优雅返回 None。
    """
    if explicit_uid is not None and str(explicit_uid).strip():
        return _normalize_uid(explicit_uid)

    active_docs = str(docs_dir).strip() if docs_dir is not None else ""
    if docs_dir is None:
        try:
            active_docs, _ = resolve_game_dirs(interactive_on_missing=False)
        except Exception:
            active_docs = ""

    if not active_docs or not os.path.isdir(active_docs):
        return None

    candidates: list[tuple[float, str]] = []
    for path in glob.glob(os.path.join(active_docs, "ob_*")):
        if not os.path.isdir(path):
            continue
        name = os.path.basename(path)
        uid = _normalize_uid(name)
        if not uid:
            continue
        candidates.append((_ob_dir_activity_mtime(path), uid))

    if not candidates:
        return None
    candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return candidates[0][1]


# =====================================================================
# 漫游口令工具
# =====================================================================

def estimate_passphrase_entropy_bits() -> float:
    """计算当前默认随机口令生成空间的理论信息熵（bits）。"""
    space = (
        len(PASSPHRASE_PREFIX_WORDS)
        * len(PASSPHRASE_ACTION_WORDS)
        * (len(PASSPHRASE_SUFFIX_ALPHABET) ** PASSPHRASE_SUFFIX_LEN)
    )
    return math.log2(space) if space > 0 else 0.0


def generate_passphrase() -> str:
    """生成易读、跨端易手打的高熵中文漫游口令（如 `北空-三分-7K9M4X`，熵值 >= 40 bits）。"""
    w1 = secrets.choice(PASSPHRASE_PREFIX_WORDS)
    w2 = secrets.choice(PASSPHRASE_ACTION_WORDS)
    suffix = "".join(
        secrets.choice(PASSPHRASE_SUFFIX_ALPHABET)
        for _ in range(PASSPHRASE_SUFFIX_LEN)
    )
    return f"{w1}-{w2}-{suffix}"


def normalize_passphrase(raw: str) -> str:
    """规范化漫游口令：NFKC 全角转半角、统一全角/Unicode 横杠、去首尾与横杠旁多余空格。"""
    if raw is None:
        return ""
    s = unicodedata.normalize("NFKC", str(raw))
    s = s.translate(_DASH_TRANS)
    s = s.strip()
    if not s:
        return ""
    s = re.sub(r"\s*-\s*", "-", s)
    s = re.sub(r"\s+", " ", s)
    return s


# =====================================================================
# 配置持久化 (config/cloud_sync.json)
# =====================================================================

def _default_cloud_sync_config(base_dir: Optional[str] = None) -> dict:
    return {
        "schema_version": SYNC_CONFIG_SCHEMA_VERSION,
        "enabled": False,
        "endpoint": resolve_default_sync_endpoint(base_dir=base_dir),
        "passphrase": "",
        "account_uid_hint": "",
        "account_uid_override": "",
        "last_sync_version": 0,
        "last_sync_at": "",
        "last_sync_status": "idle",
        "last_error": "",
        "auto_sync_on_startup": True,
        "auto_push_on_change": True,
        "device_id": "",
    }


def _resolve_config_path(config_path: Optional[str] = None, base_dir: Optional[str] = None) -> str:
    if config_path:
        return config_path
    if base_dir:
        return os.path.join(base_dir, "config", "cloud_sync.json")
    return CLOUD_SYNC_CONFIG_FILE


def load_cloud_sync_config(
    config_path: Optional[str] = None,
    base_dir: Optional[str] = None,
) -> dict:
    """读取本机云漫游配置（默认关闭 `enabled=False`）。"""
    path = _resolve_config_path(config_path=config_path, base_dir=base_dir)
    cfg = _default_cloud_sync_config(base_dir=base_dir)
    raw = _read_json_dict(path)
    if raw:
        for key in cfg:
            if key in raw and raw[key] is not None:
                cfg[key] = raw[key]
    cfg["schema_version"] = SYNC_CONFIG_SCHEMA_VERSION
    cfg["enabled"] = bool(cfg.get("enabled", False))
    cfg["endpoint"] = normalize_sync_endpoint(cfg.get("endpoint"), base_dir=base_dir)
    cfg["passphrase"] = normalize_passphrase(cfg.get("passphrase") or "")
    cfg["account_uid_hint"] = str(cfg.get("account_uid_hint") or "").strip()
    cfg["account_uid_override"] = _normalize_uid(cfg.get("account_uid_override")) or ""
    try:
        cfg["last_sync_version"] = max(0, int(cfg.get("last_sync_version") or 0))
    except (TypeError, ValueError):
        cfg["last_sync_version"] = 0
    cfg["last_sync_at"] = str(cfg.get("last_sync_at") or "").strip()
    cfg["last_sync_status"] = str(cfg.get("last_sync_status") or "idle").strip() or "idle"
    cfg["last_error"] = str(cfg.get("last_error") or "").strip()
    cfg["auto_sync_on_startup"] = bool(cfg.get("auto_sync_on_startup", True))
    cfg["auto_push_on_change"] = bool(cfg.get("auto_push_on_change", True))
    cfg["device_id"] = str(cfg.get("device_id") or "").strip()
    return cfg


def save_cloud_sync_config(
    cfg: dict,
    config_path: Optional[str] = None,
    base_dir: Optional[str] = None,
) -> dict:
    """原子持久化云漫游配置至 `config/cloud_sync.json`。"""
    path = _resolve_config_path(config_path=config_path, base_dir=base_dir)
    merged = _default_cloud_sync_config(base_dir=base_dir)
    if isinstance(cfg, dict):
        for key in merged:
            if key in cfg and cfg[key] is not None:
                merged[key] = cfg[key]
    merged["schema_version"] = SYNC_CONFIG_SCHEMA_VERSION
    merged["enabled"] = bool(merged.get("enabled", False))
    merged["endpoint"] = normalize_sync_endpoint(merged.get("endpoint"), base_dir=base_dir)
    merged["passphrase"] = normalize_passphrase(merged.get("passphrase") or "")
    merged["account_uid_override"] = _normalize_uid(merged.get("account_uid_override")) or ""
    merged["last_sync_version"] = max(0, int(merged.get("last_sync_version") or 0))
    if not merged.get("device_id"):
        merged["device_id"] = secrets.token_hex(6)
    with _SYNC_IO_LOCK, storage_io.path_lock(path):
        _atomic_write_json(path, merged, mode=CLOUD_SYNC_CONFIG_FILE_MODE)
    return merged


def get_sanitized_cloud_sync_config(
    cfg: Optional[dict] = None,
    config_path: Optional[str] = None,
    base_dir: Optional[str] = None,
) -> dict:
    """返回脱敏后的云漫游配置摘要（隐藏口令与完整 UID，可供 Dashboard / 诊断日志安全展示）。"""
    src = dict(cfg) if isinstance(cfg, dict) else load_cloud_sync_config(config_path=config_path, base_dir=base_dir)
    has_pass = bool(normalize_passphrase(src.get("passphrase") or ""))
    uid_hint = str(src.get("account_uid_hint") or "")
    if not uid_hint and src.get("account_uid_override"):
        uid_hint = mask_account_uid(src.get("account_uid_override"))
    return {
        "schema_version": SYNC_CONFIG_SCHEMA_VERSION,
        "enabled": bool(src.get("enabled", False)),
        "endpoint": normalize_sync_endpoint(src.get("endpoint"), base_dir=base_dir),
        "passphrase_configured": has_pass,
        "account_uid_hint": uid_hint,
        "last_sync_version": max(0, int(src.get("last_sync_version") or 0)),
        "last_sync_at": str(src.get("last_sync_at") or ""),
        "last_sync_status": str(src.get("last_sync_status") or "idle"),
        "last_error": str(src.get("last_error") or ""),
        "auto_sync_on_startup": bool(src.get("auto_sync_on_startup", True)),
        "auto_push_on_change": bool(src.get("auto_push_on_change", True)),
    }


def configure_cloud_sync(
    *,
    enabled: Optional[bool] = None,
    passphrase: Optional[str] = None,
    endpoint: Optional[str] = None,
    account_uid_override: Optional[str] = None,
    auto_sync_on_startup: Optional[bool] = None,
    auto_push_on_change: Optional[bool] = None,
    config_path: Optional[str] = None,
    base_dir: Optional[str] = None,
) -> dict:
    """便捷更新并保存云漫游配置；切换口令或账号时自动重置 `last_sync_version` 防止跨槽位冲突。"""
    path = _resolve_config_path(config_path=config_path, base_dir=base_dir)
    with _SYNC_IO_LOCK, storage_io.path_lock(path):
        cfg = load_cloud_sync_config(config_path=config_path, base_dir=base_dir)
        prev_pass = cfg["passphrase"]
        prev_uid_ov = cfg["account_uid_override"]
        if enabled is not None:
            cfg["enabled"] = bool(enabled)
        if passphrase is not None:
            cfg["passphrase"] = normalize_passphrase(passphrase)
        if endpoint is not None:
            cfg["endpoint"] = normalize_sync_endpoint(endpoint, base_dir=base_dir)
        if account_uid_override is not None:
            cfg["account_uid_override"] = _normalize_uid(account_uid_override) or ""
            if cfg["account_uid_override"]:
                cfg["account_uid_hint"] = mask_account_uid(cfg["account_uid_override"])
        if auto_sync_on_startup is not None:
            cfg["auto_sync_on_startup"] = bool(auto_sync_on_startup)
        if auto_push_on_change is not None:
            cfg["auto_push_on_change"] = bool(auto_push_on_change)
        if cfg["passphrase"] != prev_pass or cfg["account_uid_override"] != prev_uid_ov:
            cfg["last_sync_version"] = 0
            cfg["last_sync_at"] = ""
            cfg["last_sync_status"] = "idle"
            cfg["last_error"] = ""
        return save_cloud_sync_config(cfg, config_path=config_path, base_dir=base_dir)


# =====================================================================
# 零知识密码学核心（纯标准库：PBKDF2 + HKDF-like HMAC + SHA-256 CTR + HMAC）
# =====================================================================

def derive_sync_keys(
    account_uid: str,
    passphrase: str,
    iterations: int = PBKDF2_ITERATIONS,
) -> SyncKeys:
    """
    零知识密钥派生：
    1. 使用长度前缀将 `account_uid` 与域分离固定盐组合为 PBKDF2 salt（消除拼接碰撞）；
    2. `PBKDF2-HMAC-SHA256`（默认 200,000 次迭代）派生 32 字节 `master_key`；
    3. 通过 HKDF-like HMAC-SHA256 域分离派生三个密码学互不相关的值：
       - `slot_id`: 64 位小写 hex（用作云端匿名槽位主键，无法反推 UID 或密钥）；
       - `enc_key`: 32 字节流加密密钥；
       - `mac_key`: 32 字节认证密钥（与 `enc_key` 严格隔离）。
    """
    uid = _normalize_uid(account_uid)
    if not uid:
        raise ValueError("account_uid 不能为空且不能包含非法路径字符")
    norm_pass = normalize_passphrase(passphrase)
    if not norm_pass:
        raise ValueError("漫游口令不能为空")
    iters = int(iterations)
    if iters < 10_000:
        raise ValueError("PBKDF2 迭代次数过低（至少 10,000 次）")

    uid_bytes = uid.encode("utf-8")
    pass_bytes = norm_pass.encode("utf-8")
    salt = hashlib.sha256(
        PBKDF2_DOMAIN_SALT + b"\x00" + len(uid_bytes).to_bytes(4, "big") + uid_bytes
    ).digest()

    master_key = hashlib.pbkdf2_hmac("sha256", pass_bytes, salt, iters, dklen=32)

    slot_id = hmac.new(master_key, SLOT_ID_DOMAIN, hashlib.sha256).hexdigest()
    enc_key = hmac.new(master_key, ENC_KEY_DOMAIN, hashlib.sha256).digest()
    mac_key = hmac.new(master_key, MAC_KEY_DOMAIN, hashlib.sha256).digest()
    return SyncKeys(slot_id=slot_id, enc_key=enc_key, mac_key=mac_key)


def _sha256_ctr_xor(data: bytes, enc_key: bytes, nonce: bytes) -> bytes:
    """纯标准库 SHA-256 CTR 流加密/解密：`keystream_i = SHA256(enc_key || nonce || counter_be32)`。"""
    if not data:
        return b""
    out = bytearray(len(data))
    prefix = enc_key + nonce
    counter = 0
    total = len(data)
    offset = 0
    while offset < total:
        block = hashlib.sha256(prefix + counter.to_bytes(4, "big")).digest()
        chunk_len = min(32, total - offset)
        chunk = data[offset : offset + chunk_len]
        xored = (
            int.from_bytes(chunk, "big") ^ int.from_bytes(block[:chunk_len], "big")
        ).to_bytes(chunk_len, "big")
        out[offset : offset + chunk_len] = xored
        offset += chunk_len
        counter += 1
        if counter >= 0xFFFFFFFF:
            raise CloudSyncFormatError("数据块计数器溢出")
    return bytes(out)


def encrypt_sync_payload(
    payload_dict: dict,
    enc_key: bytes,
    mac_key: bytes,
    max_bytes: int = MAX_SYNC_PAYLOAD_BYTES,
) -> str:
    """
    Encrypt-then-MAC 封装：
    JSON -> zlib.compress -> 16B 随机 nonce -> SHA-256 CTR 加密 -> HMAC-SHA256(version || nonce || ciphertext) -> Base64。
    强制校验编码后体积 <= `max_bytes`（默认 128 KB）。
    """
    if not isinstance(payload_dict, dict):
        raise CloudSyncFormatError("payload_dict 必须为 JSON 对象 (dict)")
    if not isinstance(enc_key, (bytes, bytearray)) or len(enc_key) != 32:
        raise ValueError("enc_key 必须为 32 字节")
    if not isinstance(mac_key, (bytes, bytearray)) or len(mac_key) != 32:
        raise ValueError("mac_key 必须为 32 字节")

    try:
        raw_json = json.dumps(
            payload_dict,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise CloudSyncFormatError(f"载荷无法序列化为 JSON: {exc}") from exc

    compressed = zlib.compress(raw_json, level=6)
    nonce = os.urandom(NONCE_LEN)
    ciphertext = _sha256_ctr_xor(compressed, bytes(enc_key), nonce)

    version_byte = bytes([SYNC_PROTO_VERSION])
    auth_input = version_byte + nonce + ciphertext
    mac = hmac.new(bytes(mac_key), auth_input, hashlib.sha256).digest()
    token_b64 = base64.b64encode(auth_input + mac).decode("ascii")

    if len(token_b64) > max_bytes:
        raise CloudSyncPayloadTooLargeError(
            f"加密载荷体积 ({len(token_b64)} bytes) 超过上限 ({max_bytes} bytes)"
        )
    return token_b64


def decrypt_sync_payload(
    token_b64: str,
    enc_key: bytes,
    mac_key: bytes,
    max_bytes: int = MAX_SYNC_PAYLOAD_BYTES,
) -> dict:
    """
    先常量时间校验 HMAC-SHA256（Encrypt-then-MAC），再解密并解压回 JSON 字典。
    MAC 不匹配统一抛出 `CloudSyncAuthError`；格式/版本/解压损坏抛出 `CloudSyncFormatError`。
    """
    if not isinstance(enc_key, (bytes, bytearray)) or len(enc_key) != 32:
        raise ValueError("enc_key 必须为 32 字节")
    if not isinstance(mac_key, (bytes, bytearray)) or len(mac_key) != 32:
        raise ValueError("mac_key 必须为 32 字节")
    if not isinstance(token_b64, str) or not token_b64.strip():
        raise CloudSyncFormatError("密文载荷为空")

    cleaned = token_b64.strip()
    if len(cleaned.encode("utf-8")) > max_bytes:
        raise CloudSyncPayloadTooLargeError(
            f"密文体积超过上限 ({max_bytes} bytes)"
        )

    try:
        frame = base64.b64decode(cleaned.encode("ascii"), validate=True)
    except Exception as exc:
        raise CloudSyncFormatError(f"密文不是合法 Base64: {exc}") from exc

    min_len = 1 + NONCE_LEN + 2 + MAC_LEN
    if len(frame) < min_len:
        raise CloudSyncFormatError("密文帧长度不足")

    auth_input = frame[:-MAC_LEN]
    got_mac = frame[-MAC_LEN:]
    expected_mac = hmac.new(bytes(mac_key), auth_input, hashlib.sha256).digest()
    if not hmac.compare_digest(expected_mac, got_mac):
        raise CloudSyncAuthError("密文认证失败：漫游口令错误、账号不匹配或数据已被篡改")

    version = frame[0]
    if version != SYNC_PROTO_VERSION:
        raise CloudSyncFormatError(f"不支持的云漫游协议版本: {version}")

    nonce = frame[1 : 1 + NONCE_LEN]
    ciphertext = frame[1 + NONCE_LEN : -MAC_LEN]
    compressed = _sha256_ctr_xor(ciphertext, bytes(enc_key), nonce)

    try:
        decomp = zlib.decompressobj()
        raw_json = decomp.decompress(compressed, MAX_DECOMPRESSED_BYTES)
        if decomp.unconsumed_tail:
            raise CloudSyncFormatError("解压后数据超过安全上限")
        raw_json += decomp.flush()
    except CloudSyncFormatError:
        raise
    except Exception as exc:
        raise CloudSyncFormatError(f"密文解压失败: {exc}") from exc

    try:
        data = json.loads(raw_json.decode("utf-8"))
    except Exception as exc:
        raise CloudSyncFormatError(f"解密后 JSON 解析失败: {exc}") from exc

    if not isinstance(data, dict):
        raise CloudSyncFormatError("同步载荷顶层必须为对象")
    return data


# =====================================================================
# 路径脱敏 & 安全偏好过滤
# =====================================================================

def _is_path_like_string(val: str) -> bool:
    s = val.strip()
    if not s:
        return False
    return any(pat.search(s) for pat in _PATH_LIKE_PATTERNS)


def _is_sensitive_key(key: str) -> bool:
    low = str(key or "").strip().lower()
    if not low:
        return False
    return any(frag in low for frag in _SENSITIVE_KEY_FRAGMENTS)


def _sanitize_value(val: Any) -> tuple[bool, Any]:
    """递归过滤含路径或敏感键的值；返回 (是否保留, 清洗后值)。"""
    if val is None or isinstance(val, (bool, int, float)):
        return True, val
    if isinstance(val, str):
        if _is_path_like_string(val):
            return False, None
        return True, val
    if isinstance(val, list):
        cleaned_list = []
        for item in val:
            ok, c_item = _sanitize_value(item)
            if ok:
                cleaned_list.append(c_item)
        return True, cleaned_list
    if isinstance(val, dict):
        cleaned_dict = {}
        for k, v in val.items():
            ks = str(k)
            if _is_sensitive_key(ks):
                continue
            ok, c_val = _sanitize_value(v)
            if ok:
                cleaned_dict[ks] = c_val
        return True, cleaned_dict
    return False, None


def extract_safe_preferences(raw_prefs: Optional[dict]) -> dict:
    """
    仅提取安全无路径的偏好设置（HUD 风格、偏科倍率、自动更新开关、主题等），
    严格剥离任何本机路径、用户名、Token、日志路径或未知敏感字段。
    """
    if not isinstance(raw_prefs, dict):
        return {}

    # 支持直接传入 hud_config 字典，或 {"hud_config": {...}, "_updated_at": ...} 包装格式
    source = raw_prefs.get("hud_config") if isinstance(raw_prefs.get("hud_config"), dict) else raw_prefs
    cleaned_hud: dict[str, Any] = {}
    for key in SAFE_PREF_TOP_KEYS:
        if key not in source:
            continue
        ok, c_val = _sanitize_value(source[key])
        if ok:
            cleaned_hud[key] = c_val

    # 同时允许顶层直接放 theme / ui_theme / hud_style（兼容精简偏好对象）
    for extra_k in ("theme", "ui_theme", "hud_style"):
        if extra_k not in cleaned_hud and extra_k in raw_prefs:
            ok, c_val = _sanitize_value(raw_prefs[extra_k])
            if ok:
                cleaned_hud[extra_k] = c_val

    updated_at = _parse_timestamp(raw_prefs.get("_updated_at") or raw_prefs.get("updated_at"))
    result: dict[str, Any] = {"hud_config": cleaned_hud}
    if updated_at > 0:
        result["_updated_at"] = updated_at
    if isinstance(raw_prefs.get("_field_updated_at"), dict):
        f_ts = {}
        for k, v in raw_prefs["_field_updated_at"].items():
            if k in SAFE_PREF_TOP_KEYS:
                ts = _parse_timestamp(v)
                if ts > 0:
                    f_ts[str(k)] = ts
        if f_ts:
            result["_field_updated_at"] = f_ts
    return result


# =====================================================================
# CRDT 无冲突双向合并引擎（三层真值规则）
# =====================================================================

def _dedup_dirty_events(events_a: list, events_b: list) -> list[dict]:
    dedup: dict[tuple[str, str], dict] = {}
    for ev in list(events_a or []) + list(events_b or []):
        if not isinstance(ev, dict):
            continue
        ev_name = str(ev.get("event") or "").strip()
        if not ev_name:
            continue
        log_name = os.path.basename(str(ev.get("log") or "").strip())
        key = (log_name, ev_name)
        mtime = float(ev.get("mtime") or 0.0)
        prev = dedup.get(key)
        if not prev or mtime >= float(prev.get("mtime") or 0.0):
            dedup[key] = {
                "event": ev_name,
                "label": str(ev.get("label") or ""),
                "log": log_name,
                "mtime": round(mtime, 3),
            }
    return sorted(
        dedup.values(),
        key=lambda x: (float(x.get("mtime") or 0.0), str(x.get("log") or ""), str(x.get("event") or "")),
    )[-20:]


def _note_precision_tier(nid_str: str, note: dict) -> int:
    """
    判定单本笔记的字段精度等级（越大越权威）：
    - 3: 日志精确真值（真实数字 note_id，非 v_ 视觉临时键、非 visual/ocr 来源）
    - 2: 详情弹窗扫描 / 手动确认（含背面专属契合或技能词条，或 detail_scanned=True）
    - 1: 列表正面视觉扫描
    """
    nid = str(note.get("note_id") or nid_str or "").strip()
    ls = str(note.get("last_seen") or "").strip()
    src = str(note.get("source") or "").strip().lower()

    is_visual_id = nid.startswith("v_") or not nid.isdigit()
    is_visual_src = src in ("visual", "visual_scan", "ocr") or ls.startswith("visual")
    if not is_visual_id and not is_visual_src and ls != "manual_confirmed":
        return 3
    if (
        ls == "manual_confirmed"
        or bool(note.get("detail_scanned"))
        or bool(note.get("harmony_targets"))
        or bool(note.get("skill_entries"))
        or bool(note.get("special_entries"))
    ):
        return 2
    return 1


def _note_last_seen_sort_key(last_seen: str) -> tuple[int, str]:
    ls = str(last_seen or "").strip()
    if not ls:
        return (0, "")
    m_log = _LOG_TS_RE.match(ls)
    if m_log:
        return (3, "".join(m_log.groups()))
    if ls == "manual_confirmed":
        return (2, ls)
    m_vis = _VISUAL_TS_RE.search(ls)
    if m_vis:
        parts = [p or "00" for p in m_vis.groups()]
        return (1, "".join(parts))
    return (1, ls)


def _note_richness_score(note: dict) -> tuple[int, int, int, int]:
    return (
        len(note.get("harmony_targets") or {}),
        len(note.get("skill_entries") or []),
        len(note.get("special_entries") or []),
        len(note.get("stat_bonuses") or {}) + len(note.get("cap_bonuses") or {}),
    )


def _note_physical_fingerprint(note: dict) -> tuple:
    """物理指纹：(actor_id, score, sorted(stat_bonuses), sorted(cap_bonuses))。"""
    aid = int(note.get("actor_id") or 0)
    sc = int(note.get("score") or 0)
    sb = tuple(
        sorted((int(k), int(v)) for k, v in (note.get("stat_bonuses") or {}).items() if str(k).isdigit() and int(v) > 0)
    )
    cb = tuple(
        sorted((int(k), int(v)) for k, v in (note.get("cap_bonuses") or {}).items() if str(k).isdigit() and int(v) > 0)
    )
    return (aid, sc, sb, cb)


def _merge_borrow_sources(note_a: dict, note_b: dict) -> list[str]:
    sources: set[str] = set()
    for n in (note_a, note_b):
        raw = n.get("borrow_sources")
        if isinstance(raw, (list, tuple, set)):
            for item in raw:
                s = str(item or "").strip().lower()
                if s:
                    sources.add(s)
        single = str(n.get("borrow_source") or "").strip().lower()
        if single:
            sources.add(single)
    return sorted(sources)


def _merge_stat_dict(primary_dict: dict, secondary_dict: dict, primary_is_gt: bool) -> dict:
    out: dict[str, int] = {}
    for k, v in (primary_dict or {}).items():
        try:
            iv = int(v)
        except (TypeError, ValueError):
            continue
        if iv > 0:
            out[str(k)] = iv
    if primary_is_gt and out:
        return out
    for k, v in (secondary_dict or {}).items():
        try:
            iv = int(v)
        except (TypeError, ValueError):
            continue
        if iv > 0:
            ks = str(k)
            out[ks] = max(out.get(ks, 0), iv)
    return out


def _merge_skill_entries(primary_list: list, secondary_list: list, primary_is_gt: bool) -> list:
    if primary_is_gt and primary_list:
        return copy.deepcopy(list(primary_list))
    by_name: dict[str, dict] = {}
    ordered_keys: list[str] = []
    for src_list in (primary_list or [], secondary_list or []):
        for item in src_list:
            if isinstance(item, dict):
                name = str(item.get("name") or item.get("entry_id") or "").strip()
                if not name:
                    continue
                if name not in by_name:
                    by_name[name] = copy.deepcopy(item)
                    ordered_keys.append(name)
                else:
                    old_star = int(by_name[name].get("star") or 0)
                    new_star = int(item.get("star") or 0)
                    if new_star > old_star:
                        by_name[name] = copy.deepcopy(item)
    return [by_name[k] for k in ordered_keys]


def _merge_special_entries(primary_list: list, secondary_list: list, primary_is_gt: bool) -> list:
    if primary_is_gt and primary_list:
        return copy.deepcopy(list(primary_list))
    merged = copy.deepcopy(list(primary_list or []))
    seen = {json.dumps(x, ensure_ascii=False, sort_keys=True) for x in merged}
    for item in secondary_list or []:
        sig = json.dumps(item, ensure_ascii=False, sort_keys=True)
        if sig not in seen:
            seen.add(sig)
            merged.append(copy.deepcopy(item))
    return merged


def _merge_single_note(nid_a: str, note_a: dict, nid_b: str, note_b: dict) -> tuple[str, dict]:
    """
    按「日志真值 > 详情扫描 > 列表视觉扫描」不降级铁律合并两份同一物理笔记的记录。
    返回 (胜出 note_id_str, 合并后的笔记 dict)。
    """
    tier_a = _note_precision_tier(nid_a, note_a)
    tier_b = _note_precision_tier(nid_b, note_b)

    rank_a = (tier_a, _note_richness_score(note_a), _note_last_seen_sort_key(note_a.get("last_seen") or ""), int(note_a.get("score") or 0))
    rank_b = (tier_b, _note_richness_score(note_b), _note_last_seen_sort_key(note_b.get("last_seen") or ""), int(note_b.get("score") or 0))

    if rank_b > rank_a:
        p_nid, primary, s_nid, secondary, p_tier = nid_b, note_b, nid_a, note_a, tier_b
    else:
        p_nid, primary, s_nid, secondary, p_tier = nid_a, note_a, nid_b, note_b, tier_a

    p_is_gt = p_tier >= 3
    merged = copy.deepcopy(primary)

    # 真实数字 note_id 始终优先
    if p_is_gt:
        if str(p_nid).isdigit():
            merged["note_id"] = int(p_nid)
        merged.pop("source", None) if merged.get("source") in ("visual", "visual_scan", "ocr") else None
    else:
        merged["note_id"] = merged.get("note_id") or p_nid

    # 补全核心缺失字段（但日志真值绝不被视觉扫描覆写）
    if not p_is_gt:
        for k in ("actor_id", "actor_name", "rank", "score", "entry_num"):
            if not merged.get(k) and secondary.get(k):
                merged[k] = secondary[k]

    # friend 名：优先非空且非默认占位符
    p_friend = str(merged.get("friend") or "").strip()
    s_friend = str(secondary.get("friend") or "").strip()
    if (not p_friend or p_friend == "好友助战") and s_friend and s_friend != "好友助战":
        merged["friend"] = s_friend

    # last_seen：取更高优先级与更新的时间
    p_ls = str(merged.get("last_seen") or "")
    s_ls = str(secondary.get("last_seen") or "")
    if _note_last_seen_sort_key(s_ls) > _note_last_seen_sort_key(p_ls):
        # 日志真值不降级为 visual_* 的 last_seen
        if not (p_is_gt and s_ls.startswith("visual")):
            merged["last_seen"] = s_ls

    # harmony_targets / harmony_entries（背面专属契合，支持同目标多条累加）：日志真值若已有则绝不降级；否则正向并集取更高累计分
    p_he = note_advisor.normalize_harmony_entries(merged)
    s_he = note_advisor.normalize_harmony_entries(secondary)
    if p_is_gt and p_he:
        ht, he, max_h, max_b = note_advisor.summarize_harmony_map(p_he)
        merged["harmony_targets"] = ht
        if merged.get("harmony_entries") is not None or any(len(v) > 1 for v in he.values()):
            merged["harmony_entries"] = he
        merged["harmony_star"] = max_h
        merged["harmony_bonus"] = max(max_b, int(merged.get("harmony_bonus") or 0))
    elif p_he or s_he:
        ht, he, max_h, max_b = note_advisor.merge_harmony_maps(merged, secondary)
        merged["harmony_targets"] = ht
        if merged.get("harmony_entries") is not None or secondary.get("harmony_entries") is not None or any(len(v) > 1 for v in he.values()):
            merged["harmony_entries"] = he
        merged["harmony_star"] = max_h
        merged["harmony_bonus"] = max(max_b, int(merged.get("harmony_bonus") or 0), int(secondary.get("harmony_bonus") or 0))
    else:
        merged["harmony_star"] = max(int(merged.get("harmony_star") or 0), int(secondary.get("harmony_star") or 0))
        merged["harmony_bonus"] = max(int(merged.get("harmony_bonus") or 0), int(secondary.get("harmony_bonus") or 0))

    # 属性加点与上限加点
    for dict_key in ("stat_bonuses", "cap_bonuses", "stat_stars", "cap_stars"):
        if dict_key in merged or dict_key in secondary:
            merged[dict_key] = _merge_stat_dict(merged.get(dict_key) or {}, secondary.get(dict_key) or {}, p_is_gt)

    # 技能词条与特殊词条
    if "skill_entries" in merged or "skill_entries" in secondary:
        merged["skill_entries"] = _merge_skill_entries(
            merged.get("skill_entries") or [],
            secondary.get("skill_entries") or [],
            p_is_gt,
        )
    if "special_entries" in merged or "special_entries" in secondary:
        merged["special_entries"] = _merge_special_entries(
            merged.get("special_entries") or [],
            secondary.get("special_entries") or [],
            p_is_gt,
        )

    # 摘要文案：日志真值优先，绝不用"视觉"占位覆盖精确摘要
    p_top = str(merged.get("top_entries_str") or "")
    s_top = str(secondary.get("top_entries_str") or "")
    if s_top and (not p_top or ("视觉" in p_top and "视觉" not in s_top)):
        merged["top_entries_str"] = s_top

    # 借用双桶来源取并集（friend ∪ guild）
    borrow_sources = _merge_borrow_sources(note_a, note_b)
    if borrow_sources:
        merged["borrow_sources"] = borrow_sources

    # 软归档时间戳 / 重新见到时间戳协调
    vis_ts = max(
        _parse_timestamp(note_a.get("visual_seen_at")),
        _parse_timestamp(note_b.get("visual_seen_at")),
    )
    log_ts = max(
        _parse_timestamp(note_a.get("log_seen_at")),
        _parse_timestamp(note_b.get("log_seen_at")),
    )
    seen_ts = max(
        _parse_timestamp(note_a.get("seen_at") or note_a.get("visual_seen_at")),
        _parse_timestamp(note_b.get("seen_at") or note_b.get("visual_seen_at")),
        vis_ts,
    )
    soft_arch_ts = max(
        _parse_timestamp(note_a.get("soft_archived_at")),
        _parse_timestamp(note_b.get("soft_archived_at")),
    )
    unarch_ts = max(
        _parse_timestamp(note_a.get("unarchived_at")),
        _parse_timestamp(note_b.get("unarchived_at")),
    )
    if vis_ts > 0:
        merged["visual_seen_at"] = vis_ts
    if log_ts > 0:
        merged["log_seen_at"] = log_ts
    if seen_ts > 0:
        merged["seen_at"] = seen_ts
    if unarch_ts > 0:
        merged["unarchived_at"] = unarch_ts
    if soft_arch_ts > 0:
        if seen_ts > soft_arch_ts or unarch_ts > soft_arch_ts:
            merged.pop("soft_archived_at", None)
            merged["soft_archived"] = False
            merged["miss_count"] = 0
        else:
            merged["soft_archived_at"] = soft_arch_ts
            merged["soft_archived"] = True
            merged["miss_count"] = max(int(note_a.get("miss_count") or 0), int(note_b.get("miss_count") or 0))

    if bool(note_a.get("detail_scanned")) or bool(note_b.get("detail_scanned")):
        merged["detail_scanned"] = True

    return p_nid, merged


def _find_matching_own_note_id(
    pool_map: dict[str, dict],
    cand_nid: str,
    cand_note: dict,
) -> Optional[str]:
    """查找已有自备池中对应的同一物理笔记（支持 note_id 精确匹配与物理指纹原地升格）。"""
    if cand_nid in pool_map:
        return cand_nid

    cand_fp = _note_physical_fingerprint(cand_note)
    cand_aid = cand_fp[0]
    cand_score = cand_fp[1]
    cand_has_stats = bool(cand_fp[2] or cand_fp[3])

    # 1. 完整物理指纹匹配 (actor_id, score, sorted(stat_bonuses), sorted(cap_bonuses))
    if cand_aid > 0 and cand_score > 0 and cand_has_stats:
        for exist_nid, exist_note in pool_map.items():
            if _note_physical_fingerprint(exist_note) == cand_fp:
                return exist_nid

    # 2. 视觉临时键与日志真值之间：同 actor_id + 分差 <= 1 且属性无冲突时原地升格
    cand_is_vis = str(cand_nid).startswith("v_")
    if cand_aid > 0 and cand_score > 0:
        for exist_nid, exist_note in pool_map.items():
            exist_is_vis = str(exist_nid).startswith("v_")
            if cand_is_vis == exist_is_vis:
                continue
            if int(exist_note.get("actor_id") or 0) != cand_aid:
                continue
            if abs(int(exist_note.get("score") or 0) - cand_score) > 1:
                continue
            # 若双方都有非空 stat_bonuses / cap_bonuses，要求视觉子集与日志一致防误合并两张同角色同分不同卡
            vis_n = cand_note if cand_is_vis else exist_note
            gt_n = exist_note if cand_is_vis else cand_note
            conflict = False
            for dkey in ("stat_bonuses", "cap_bonuses"):
                vd = {str(k): int(v) for k, v in (vis_n.get(dkey) or {}).items() if int(v or 0) > 0}
                gd = {str(k): int(v) for k, v in (gt_n.get(dkey) or {}).items() if int(v or 0) > 0}
                if vd and gd:
                    for sk, sv in vd.items():
                        if gd.get(sk) != sv:
                            conflict = True
                            break
                if conflict:
                    break
            if not conflict:
                return exist_nid
    return None


def _find_matching_borrow_note_id(
    pool_map: dict[str, dict],
    cand_nid: str,
    cand_note: dict,
) -> Optional[str]:
    if cand_nid in pool_map:
        return cand_nid
    cand_friend = str(cand_note.get("friend") or "").strip()
    cand_aid = int(cand_note.get("actor_id") or 0)
    cand_score = int(cand_note.get("score") or 0)
    cand_fp = _note_physical_fingerprint(cand_note)
    cand_is_vis = str(cand_nid).startswith("v_")

    for exist_nid, exist_note in pool_map.items():
        exist_friend = str(exist_note.get("friend") or "").strip()
        if cand_friend and exist_friend and cand_friend != "好友助战" and exist_friend != "好友助战":
            if cand_friend != exist_friend:
                continue
            if cand_aid > 0 and int(exist_note.get("actor_id") or 0) == cand_aid and abs(int(exist_note.get("score") or 0) - cand_score) <= 1:
                return exist_nid
            if cand_fp[2] and _note_physical_fingerprint(exist_note) == cand_fp:
                return exist_nid
        elif cand_is_vis != str(exist_nid).startswith("v_"):
            if cand_fp[0] > 0 and cand_fp[1] > 0 and (cand_fp[2] or cand_fp[3]) and _note_physical_fingerprint(exist_note) == cand_fp:
                return exist_nid
    return None


def _merge_note_overrides(
    local_ov: Optional[dict],
    remote_ov: Optional[dict],
    local_bundle_ts: float,
    remote_bundle_ts: float,
) -> dict:
    """
    合并 config/note_overrides.json：
    - archived_own_note_ids / archived_borrow_note_ids：逐 note_id LWW（支持 _deleted 撤销归档墓碑）；
    - manual_borrow_overrides：逐 key LWW（支持 item 内嵌 `_updated_at`/`_deleted` 及 `_lww_meta` 墓碑防复活）；
    - archived_snapshots：保留活跃归档条目快照（最多 60 条）。
    """
    l_ov = local_ov if isinstance(local_ov, dict) else {}
    r_ov = remote_ov if isinstance(remote_ov, dict) else {}

    def _extract_arch_map(ov: dict, list_key: str, meta_bucket: str, default_ts: float) -> dict[str, tuple[float, bool]]:
        out: dict[str, tuple[float, bool]] = {}
        meta = ((ov.get("_lww_meta") or {}).get(meta_bucket) or {}) if isinstance(ov.get("_lww_meta"), dict) else {}
        if isinstance(meta, dict):
            for k, rec in meta.items():
                ks = str(k).strip()
                if not ks or not isinstance(rec, dict):
                    continue
                ts = _parse_timestamp(rec.get("_updated_at") or rec.get("updated_at"))
                out[ks] = (ts, bool(rec.get("_deleted", False)))
        for item in ov.get(list_key) or []:
            ks = str(item).strip()
            if not ks:
                continue
            if ks not in out:
                out[ks] = (default_ts, False)
            elif out[ks][1]:
                # 列表与墓碑同时存在时以墓碑为准（说明显式标记已删除）
                pass
        return out

    def _merge_arch_maps(
        map_a: dict[str, tuple[float, bool]],
        map_b: dict[str, tuple[float, bool]],
    ) -> tuple[list[str], dict[str, dict]]:
        all_keys = sorted(set(map_a.keys()) | set(map_b.keys()))
        active: list[str] = []
        meta_out: dict[str, dict] = {}
        for k in all_keys:
            a = map_a.get(k)
            b = map_b.get(k)
            if a is None:
                win_ts, win_del = b  # type: ignore[misc]
            elif b is None:
                win_ts, win_del = a
            else:
                # 时间戳严格更新者胜；相同时若一方为删除墓碑优先尊重删除（防复活）
                if b[0] > a[0]:
                    win_ts, win_del = b
                elif a[0] > b[0]:
                    win_ts, win_del = a
                else:
                    win_ts = a[0]
                    win_del = bool(a[1] or b[1])
            meta_out[k] = {"_updated_at": round(win_ts, 3), "_deleted": bool(win_del)}
            if not win_del:
                active.append(k)
        return active, meta_out

    own_active, own_meta = _merge_arch_maps(
        _extract_arch_map(l_ov, "archived_own_note_ids", "archived_own", local_bundle_ts),
        _extract_arch_map(r_ov, "archived_own_note_ids", "archived_own", remote_bundle_ts),
    )
    bor_active, bor_meta = _merge_arch_maps(
        _extract_arch_map(l_ov, "archived_borrow_note_ids", "archived_borrow", local_bundle_ts),
        _extract_arch_map(r_ov, "archived_borrow_note_ids", "archived_borrow", remote_bundle_ts),
    )

    def _extract_manual_map(ov: dict, default_ts: float) -> dict[str, tuple[float, bool, Optional[dict]]]:
        out: dict[str, tuple[float, bool, Optional[dict]]] = {}
        meta = ((ov.get("_lww_meta") or {}).get("manual_borrow") or {}) if isinstance(ov.get("_lww_meta"), dict) else {}
        if isinstance(meta, dict):
            for k, rec in meta.items():
                ks = str(k).strip()
                if not ks or not isinstance(rec, dict):
                    continue
                ts = _parse_timestamp(rec.get("_updated_at") or rec.get("updated_at"))
                out[ks] = (ts, bool(rec.get("_deleted", False)), None)
        raw_manual = ov.get("manual_borrow_overrides")
        if isinstance(raw_manual, dict):
            for k, v in raw_manual.items():
                ks = str(k).strip()
                if not ks or not isinstance(v, dict):
                    continue
                item_ts = _parse_timestamp(v.get("_updated_at") or v.get("updated_at"))
                is_del = bool(v.get("_deleted", False))
                prev = out.get(ks)
                eff_ts = item_ts if item_ts > 0 else (prev[0] if prev else default_ts)
                if prev and prev[0] > eff_ts:
                    continue
                clean_val = None if is_del else {ck: copy.deepcopy(cv) for ck, cv in v.items() if ck != "_deleted"}
                out[ks] = (eff_ts, is_del, clean_val)
        return out

    l_man = _extract_manual_map(l_ov, local_bundle_ts)
    r_man = _extract_manual_map(r_ov, remote_bundle_ts)
    manual_active: dict[str, dict] = {}
    manual_meta: dict[str, dict] = {}
    for k in sorted(set(l_man.keys()) | set(r_man.keys())):
        a = l_man.get(k)
        b = r_man.get(k)
        if a is None:
            win = b  # type: ignore[assignment]
        elif b is None:
            win = a
        elif b[0] > a[0]:
            win = b
        elif a[0] > b[0]:
            win = a
        else:
            # 同时间戳：若一方显式删除墓碑则以删除为准
            win = b if b[1] and not a[1] else a
        win_ts, win_del, win_val = win
        manual_meta[k] = {"_updated_at": round(win_ts, 3), "_deleted": bool(win_del)}
        if not win_del and isinstance(win_val, dict):
            val_copy = copy.deepcopy(win_val)
            if win_ts > 0:
                val_copy["_updated_at"] = round(win_ts, 3)
            manual_active[k] = val_copy

    # 合并归档快照（仅保留仍处于归档态的快照，上限 60 条）
    active_arch_set = set(own_active) | set(bor_active)
    snaps: dict[str, dict] = {}
    for src_ov in (r_ov, l_ov):
        raw_snaps = src_ov.get("archived_snapshots")
        if isinstance(raw_snaps, dict):
            for sk, sv in raw_snaps.items():
                sks = str(sk).strip()
                if sks in active_arch_set and isinstance(sv, dict):
                    snaps[sks] = copy.deepcopy(sv)
    if len(snaps) > 60:
        for old_k in list(snaps.keys())[:-60]:
            snaps.pop(old_k, None)

    return {
        "archived_own_note_ids": own_active,
        "archived_borrow_note_ids": bor_active,
        "manual_borrow_overrides": manual_active,
        "archived_snapshots": snaps,
        "_lww_meta": {
            "archived_own": own_meta,
            "archived_borrow": bor_meta,
            "manual_borrow": manual_meta,
        },
    }


def _merge_equip_overrides(
    local_ov: Optional[dict],
    remote_ov: Optional[dict],
    local_bundle_ts: float,
    remote_bundle_ts: float,
) -> dict:
    """
    合并 config/equip_overrides.json：
    per-key (cfg_id) LWW + 删除墓碑 (_deleted / mode="cleared")，防止清除手动覆写后被旧端复活。
    """
    l_ov = local_ov if isinstance(local_ov, dict) else {}
    r_ov = remote_ov if isinstance(remote_ov, dict) else {}

    def _extract_entries(ov: dict, default_ts: float) -> dict[str, tuple[float, str, bool, Optional[dict]]]:
        entries: dict[str, tuple[float, str, bool, Optional[dict]]] = {}
        meta = ov.get("_lww_meta")
        if isinstance(meta, dict):
            for k, rec in meta.items():
                ks = str(k).strip()
                if not ks.isdigit() or not isinstance(rec, dict):
                    continue
                ts = _parse_timestamp(rec.get("_updated_at") or rec.get("updated_at"))
                is_del = bool(rec.get("_deleted", False)) or str(rec.get("mode") or "") == "cleared"
                mode = "cleared" if is_del else str(rec.get("mode") or "owned")
                entries[ks] = (ts, mode, is_del, None)

        owned_raw = ov.get("owned_overrides")
        if isinstance(owned_raw, dict):
            for k, v in owned_raw.items():
                ks = str(k).strip()
                if not ks.isdigit() or not isinstance(v, dict):
                    continue
                item_ts = _parse_timestamp(v.get("_updated_at") or v.get("updated_at"))
                is_del = bool(v.get("_deleted", False))
                prev = entries.get(ks)
                eff_ts = item_ts if item_ts > 0 else (prev[0] if prev else default_ts)
                if prev and prev[0] > eff_ts:
                    continue
                if is_del:
                    entries[ks] = (eff_ts, "cleared", True, None)
                else:
                    clean_item = {
                        "cfg_id": int(ks),
                        "level": max(1, min(50, int(v.get("level", 50) or 50))),
                        "break_level": max(0, min(4, int(v.get("break_level", 4) if v.get("break_level") is not None else 4))),
                        "awake_level": max(0, min(3, int(v.get("awake_level", 0) or 0))),
                        "updated_at": str(v.get("updated_at") or ""),
                    }
                    if eff_ts > 0:
                        clean_item["_updated_at"] = round(eff_ts, 3)
                    entries[ks] = (eff_ts, "owned", False, clean_item)

        excl_raw = ov.get("excluded_cfg_ids")
        if isinstance(excl_raw, list):
            for x in excl_raw:
                ks = str(x).strip()
                if not ks.isdigit():
                    continue
                prev = entries.get(ks)
                if prev and prev[0] > default_ts:
                    continue
                if prev and prev[1] == "owned" and not prev[2]:
                    continue
                if prev and prev[2]:
                    continue
                entries[ks] = (prev[0] if prev else default_ts, "excluded", False, None)
        return entries

    l_map = _extract_entries(l_ov, local_bundle_ts)
    r_map = _extract_entries(r_ov, remote_bundle_ts)

    owned_out: dict[str, dict] = {}
    excl_out: list[str] = []
    meta_out: dict[str, dict] = {}

    for ks in sorted(set(l_map.keys()) | set(r_map.keys()), key=int):
        a = l_map.get(ks)
        b = r_map.get(ks)
        if a is None:
            win = b  # type: ignore[assignment]
        elif b is None:
            win = a
        elif b[0] > a[0]:
            win = b
        elif a[0] > b[0]:
            win = a
        else:
            # 同时间戳：显式删除墓碑优先防复活；否则保留已有值
            win = b if b[2] and not a[2] else a

        win_ts, win_mode, win_del, win_item = win
        meta_out[ks] = {
            "mode": "cleared" if win_del else win_mode,
            "_updated_at": round(win_ts, 3),
            "_deleted": bool(win_del),
        }
        if not win_del:
            if win_mode == "owned" and isinstance(win_item, dict):
                owned_out[ks] = win_item
            elif win_mode == "excluded":
                excl_out.append(ks)

    return {
        "owned_overrides": owned_out,
        "excluded_cfg_ids": sorted(set(excl_out), key=int),
        "_lww_meta": meta_out,
    }


def _merge_note_pool(
    local_pool: Optional[dict],
    remote_pool: Optional[dict],
    merged_note_overrides: dict,
) -> dict:
    """
    合并 data/note_pool.json：
    - own_notes：按 note_id + 物理指纹合并，日志真值原地升格视觉临时键，永不降级；
    - borrowed_notes：按 note_id + 好友物理匹配合并，borrow_sources 取并集；
    - 与 merged_note_overrides 的归档/撤销归档墓碑联动过滤。
    """
    lp = local_pool if isinstance(local_pool, dict) else {}
    rp = remote_pool if isinstance(remote_pool, dict) else {}

    # 1. 合并 own_notes（先注入高精度日志真值，再合入视觉扫描，保证原地升格零分身）
    all_own_items: list[tuple[int, str, dict]] = []
    for src_pool in (lp, rp):
        for nid_str, note in (src_pool.get("own_notes") or {}).items():
            if not isinstance(note, dict):
                continue
            k = str(nid_str).strip()
            if not k:
                continue
            all_own_items.append((_note_precision_tier(k, note), k, copy.deepcopy(note)))
    all_own_items.sort(key=lambda x: (-x[0], x[1]))

    merged_own: dict[str, dict] = {}
    for _, nid_str, note in all_own_items:
        match_id = _find_matching_own_note_id(merged_own, nid_str, note)
        if match_id is None:
            merged_own[nid_str] = note
        else:
            win_id, win_note = _merge_single_note(match_id, merged_own[match_id], nid_str, note)
            if win_id != match_id:
                merged_own.pop(match_id, None)
            merged_own[win_id] = win_note

    # 2. 合并 borrowed_notes（同样高精度先行 + borrow_sources 取并集）
    all_bor_items: list[tuple[int, str, dict]] = []
    for src_pool in (lp, rp):
        for nid_str, note in (src_pool.get("borrowed_notes") or {}).items():
            if not isinstance(note, dict):
                continue
            k = str(nid_str).strip()
            if not k:
                continue
            all_bor_items.append((_note_precision_tier(k, note), k, copy.deepcopy(note)))
    all_bor_items.sort(key=lambda x: (-x[0], x[1]))

    merged_bor: dict[str, dict] = {}
    for _, nid_str, note in all_bor_items:
        match_id = _find_matching_borrow_note_id(merged_bor, nid_str, note)
        if match_id is None:
            if note.get("borrow_sources") or note.get("borrow_source"):
                note["borrow_sources"] = _merge_borrow_sources(note, {})
            merged_bor[nid_str] = note
        else:
            win_id, win_note = _merge_single_note(match_id, merged_bor[match_id], nid_str, note)
            if win_id != match_id:
                merged_bor.pop(match_id, None)
            merged_bor[win_id] = win_note

    # 3. 协调归档集合（尊重 note_overrides 中的取消归档墓碑 _deleted=True）
    ov_meta = merged_note_overrides.get("_lww_meta") if isinstance(merged_note_overrides.get("_lww_meta"), dict) else {}
    unarchived_tombstones: set[str] = set()
    for bucket_name in ("archived_own", "archived_borrow"):
        bmeta = ov_meta.get(bucket_name) if isinstance(ov_meta, dict) else None
        if isinstance(bmeta, dict):
            for nid, rec in bmeta.items():
                if isinstance(rec, dict) and bool(rec.get("_deleted", False)):
                    unarchived_tombstones.add(str(nid).strip())

    archived_ids: set[str] = set()
    for x in merged_note_overrides.get("archived_own_note_ids") or []:
        if str(x).strip():
            archived_ids.add(str(x).strip())
    for x in merged_note_overrides.get("archived_borrow_note_ids") or []:
        if str(x).strip():
            archived_ids.add(str(x).strip())
    for src_pool in (lp, rp):
        for x in src_pool.get("archived_ids") or []:
            xs = str(x).strip()
            if xs and xs not in unarchived_tombstones:
                archived_ids.add(xs)

    for nid_str in list(merged_own.keys()):
        if nid_str in merged_bor or nid_str in archived_ids:
            merged_own.pop(nid_str, None)
    for nid_str in list(merged_bor.keys()):
        if nid_str in archived_ids:
            merged_bor.pop(nid_str, None)

    # 4. 其他元数据字段合并
    owned_actors: set[int] = set()
    for src_pool in (lp, rp):
        for aid in src_pool.get("owned_actors") or []:
            try:
                iaid = int(aid)
                if iaid > 0:
                    owned_actors.add(iaid)
            except (TypeError, ValueError):
                continue

    l_min = int(lp.get("min_kept_rank") or 0)
    r_min = int(rp.get("min_kept_rank") or 0)
    if l_min > 0 and r_min > 0:
        min_kept_rank = max(l_min, r_min)
    else:
        min_kept_rank = l_min or r_min or 5

    dirty_sorted = _dedup_dirty_events(lp.get("dirty_events") or [], rp.get("dirty_events") or [])
    last_sweep = max(
        float(lp.get("last_authoritative_sweep_mtime") or 0.0),
        float(rp.get("last_authoritative_sweep_mtime") or 0.0),
    )

    # 5. 合并 P1-B 顶层扩展字段：bucket_sweeps / nickname_bindings / soft_archived_own / soft_archived_borrowed
    merged_bucket_sweeps: dict[str, dict] = {}
    for src_pool in (rp, lp):
        raw_bs = src_pool.get("bucket_sweeps")
        if not isinstance(raw_bs, dict):
            continue
        for bname, binfo in raw_bs.items():
            bk = str(bname or "").strip().lower()
            if not bk or not isinstance(binfo, dict):
                continue
            cand_mt = float(binfo.get("mtime") or 0.0)
            cand_date = str(binfo.get("date") or "").strip()
            prev = merged_bucket_sweeps.get(bk)
            if prev is None:
                merged_bucket_sweeps[bk] = copy.deepcopy(binfo)
            else:
                prev_mt = float(prev.get("mtime") or 0.0)
                prev_date = str(prev.get("date") or "").strip()
                if (cand_mt, cand_date) > (prev_mt, prev_date):
                    merged_bucket_sweeps[bk] = copy.deepcopy(binfo)
    if "own" in merged_bucket_sweeps:
        last_sweep = max(last_sweep, float(merged_bucket_sweeps["own"].get("mtime") or 0.0))

    # 5.5 权威存在性协调（与 _merge_equip_pool 对称）：
    # 若某端拥有严格更新的 bucket_sweeps[bk].mtime，则淘汰另一端未在新盘点中出现且观测时间早于水印的旧残留卡
    def _note_obs_ts(note: dict) -> float:
        return max(
            _parse_timestamp(note.get("visual_seen_at")),
            _parse_timestamp(note.get("seen_at")),
            _parse_timestamp(note.get("log_seen_at")),
        )

    def _bucket_sweep_mtime(src_pool: dict, bk: str) -> float:
        bs = src_pool.get("bucket_sweeps") if isinstance(src_pool.get("bucket_sweeps"), dict) else {}
        mt = float((bs.get(bk) or {}).get("mtime") or 0.0) if isinstance(bs.get(bk), dict) else 0.0
        if bk == "own":
            mt = max(mt, float(src_pool.get("last_authoritative_sweep_mtime") or 0.0))
        return mt

    swept_out_own: dict[str, dict] = {}
    l_own_sw = _bucket_sweep_mtime(lp, "own")
    r_own_sw = _bucket_sweep_mtime(rp, "own")
    if l_own_sw != r_own_sw and max(l_own_sw, r_own_sw) > 0.0:
        newer_own_pool = lp if l_own_sw > r_own_sw else rp
        newer_own_ts = max(l_own_sw, r_own_sw)
        newer_own_map = newer_own_pool.get("own_notes") if isinstance(newer_own_pool.get("own_notes"), dict) else {}
        if newer_own_map:
            for nid_str in list(merged_own.keys()):
                note = merged_own[nid_str]
                in_newer = (
                    nid_str in newer_own_map
                    or _find_matching_own_note_id(newer_own_map, nid_str, note) is not None
                )
                if not in_newer and _note_obs_ts(note) <= newer_own_ts:
                    popped = merged_own.pop(nid_str)
                    if not str(nid_str).startswith("v_"):
                        swept_out_own[nid_str] = {
                            "archived_at": newer_own_ts,
                            "archived_date": str((merged_bucket_sweeps.get("own") or {}).get("date") or ""),
                            "reason": "cloud_sweep_missing:own",
                            "note": popped,
                        }

    swept_out_bor: dict[str, dict] = {}
    for bk in ("friend", "guild"):
        l_bk_sw = _bucket_sweep_mtime(lp, bk)
        r_bk_sw = _bucket_sweep_mtime(rp, bk)
        if l_bk_sw == r_bk_sw or max(l_bk_sw, r_bk_sw) <= 0.0:
            continue
        newer_pool = lp if l_bk_sw > r_bk_sw else rp
        newer_ts = max(l_bk_sw, r_bk_sw)
        newer_bor_all = newer_pool.get("borrowed_notes") if isinstance(newer_pool.get("borrowed_notes"), dict) else {}
        newer_bor_bk = {
            k: v
            for k, v in newer_bor_all.items()
            if isinstance(v, dict) and bk in _merge_borrow_sources(v, {})
        }
        newer_bs_map = newer_pool.get("bucket_sweeps") if isinstance(newer_pool.get("bucket_sweeps"), dict) else {}
        newer_bs_info = newer_bs_map.get(bk) if isinstance(newer_bs_map.get(bk), dict) else {}
        explicit_empty_sweep = bool(newer_bs_info and newer_bs_info.get("count") == 0)
        if not newer_bor_bk and not explicit_empty_sweep:
            continue
        for nid_str in list(merged_bor.keys()):
            nb = merged_bor[nid_str]
            srcs = _merge_borrow_sources(nb, {})
            if srcs and bk not in srcs:
                continue
            if not srcs and bk != "friend":
                continue
            in_newer = (
                nid_str in newer_bor_bk
                or _find_matching_borrow_note_id(newer_bor_bk, nid_str, nb) is not None
            )
            if not in_newer and _note_obs_ts(nb) <= newer_ts:
                rem = [s for s in (srcs or ["friend"]) if s != bk]
                if rem:
                    nb["borrow_sources"] = rem
                else:
                    popped_b = merged_bor.pop(nid_str)
                    swept_out_bor[nid_str] = {
                        "archived_at": newer_ts,
                        "archived_date": str((merged_bucket_sweeps.get(bk) or {}).get("date") or ""),
                        "reason": f"cloud_sweep_missing:{bk}",
                        "note": popped_b,
                    }

    merged_nick_bindings: dict[str, str] = {}
    for src_pool in (rp, lp):
        raw_nb = src_pool.get("nickname_bindings")
        if not isinstance(raw_nb, dict):
            continue
        for fp_key, real_name in raw_nb.items():
            fk = str(fp_key or "").strip()
            rv = str(real_name or "").strip()
            if not fk or not rv or rv.startswith("v_nick_") or rv == "好友助战":
                continue
            merged_nick_bindings[fk] = rv

    merged_soft_archived_own: dict[str, dict] = dict(swept_out_own)
    for src_pool in (rp, lp):
        raw_sao = src_pool.get("soft_archived_own")
        if not isinstance(raw_sao, dict):
            continue
        for nid_str, sa_obj in raw_sao.items():
            k = str(nid_str or "").strip()
            if not k or not isinstance(sa_obj, dict):
                continue
            if k in merged_own or k in archived_ids:
                continue
            sa_note = sa_obj.get("note")
            if isinstance(sa_note, dict) and _find_matching_own_note_id(merged_own, k, sa_note) is not None:
                continue
            prev_sa = merged_soft_archived_own.get(k)
            if prev_sa is None or _parse_timestamp(sa_obj.get("archived_at")) >= _parse_timestamp(prev_sa.get("archived_at")):
                merged_soft_archived_own[k] = copy.deepcopy(sa_obj)

    merged_soft_archived: dict[str, dict] = dict(swept_out_bor)
    for src_pool in (rp, lp):
        raw_sa = src_pool.get("soft_archived_borrowed")
        if not isinstance(raw_sa, dict):
            continue
        for nid_str, sa_obj in raw_sa.items():
            k = str(nid_str or "").strip()
            if not k or not isinstance(sa_obj, dict):
                continue
            # 已在活跃借用池恢复或已被手动永久归档的笔记不再保留软归档副本
            if k in merged_bor or k in archived_ids:
                continue
            sa_note = sa_obj.get("note")
            if isinstance(sa_note, dict):
                # 若同好友同物理笔记已在 merged_bor 中活跃，同样视为已解除软归档
                if _find_matching_borrow_note_id(merged_bor, k, sa_note) is not None:
                    continue
            prev_sa = merged_soft_archived.get(k)
            if prev_sa is None:
                merged_soft_archived[k] = copy.deepcopy(sa_obj)
            else:
                cand_ts = _parse_timestamp(sa_obj.get("archived_at"))
                prev_ts = _parse_timestamp(prev_sa.get("archived_at"))
                winner = copy.deepcopy(sa_obj if cand_ts >= prev_ts else prev_sa)
                other_note = prev_sa.get("note") if cand_ts >= prev_ts else sa_obj.get("note")
                if isinstance(winner.get("note"), dict) and isinstance(other_note, dict):
                    _, best_note = _merge_single_note(k, winner["note"], k, other_note)
                    winner["note"] = best_note
                merged_soft_archived[k] = winner

    return {
        "owned_actors": sorted(owned_actors),
        "own_notes": merged_own,
        "borrowed_notes": merged_bor,
        "min_kept_rank": min_kept_rank,
        "archived_ids": sorted(archived_ids),
        "dirty_events": dirty_sorted,
        "last_authoritative_sweep_mtime": last_sweep,
        "bucket_sweeps": merged_bucket_sweeps,
        "nickname_bindings": merged_nick_bindings,
        "soft_archived_own": merged_soft_archived_own,
        "soft_archived_borrowed": merged_soft_archived,
    }


def _equip_card_is_log_truth(card: dict) -> bool:
    cid = int(card.get("card_id") or 0)
    src = str(card.get("source") or "").strip().lower()
    return cid > 0 and src != "visual_scan"


def _equip_card_seen_ts(card: dict) -> float:
    return max(
        _parse_timestamp(card.get("visual_seen_at")),
        _parse_timestamp(card.get("seen_at")),
        _parse_timestamp(card.get("updated_at")),
    )


def _merge_single_equip_card(card_a: dict, card_b: dict) -> dict:
    """
    合并同 cfg_id 的两份器材记录：
    - 日志真值（card_id > 0 且非 visual_scan）优先；
    - level / break_level / awake_level 取更高有效值（支持详情核验 break_verified 精确更新）。
    """
    a_gt = _equip_card_is_log_truth(card_a)
    b_gt = _equip_card_is_log_truth(card_b)

    if b_gt and not a_gt:
        primary, secondary = card_b, card_a
    elif a_gt and not b_gt:
        primary, secondary = card_a, card_b
    else:
        key_a = (int(card_a.get("level") or 0), int(card_a.get("break_level") or 0), int(card_a.get("awake_level") or 0), _equip_card_seen_ts(card_a))
        key_b = (int(card_b.get("level") or 0), int(card_b.get("break_level") or 0), int(card_b.get("awake_level") or 0), _equip_card_seen_ts(card_b))
        primary, secondary = (card_b, card_a) if key_b > key_a else (card_a, card_b)

    merged = copy.deepcopy(primary)
    cid = max(int(card_a.get("card_id") or 0), int(card_b.get("card_id") or 0))
    merged["card_id"] = cid
    if cid > 0 and (a_gt or b_gt):
        if merged.get("source") == "visual_scan":
            merged.pop("source", None)

    cfg_id = int(merged.get("cfg_id") or secondary.get("cfg_id") or 0)
    if cfg_id > 0:
        merged["cfg_id"] = cfg_id

    if not merged.get("name") and secondary.get("name"):
        merged["name"] = str(secondary["name"])

    merged["level"] = max(
        1,
        min(50, max(int(card_a.get("level") or 0), int(card_b.get("level") or 0), 1)),
    )
    merged["awake_level"] = max(
        0,
        min(3, max(int(card_a.get("awake_level") or 0), int(card_b.get("awake_level") or 0))),
    )
    # break_level 默认取更高有效值；若其中一方带更新时间戳的 break_verified 详扫，优先取最大有效值
    br_a = max(0, min(4, int(card_a.get("break_level") or 0)))
    br_b = max(0, min(4, int(card_b.get("break_level") or 0)))
    merged["break_level"] = max(br_a, br_b)

    vis_ts = max(float(card_a.get("visual_seen_at") or 0.0), float(card_b.get("visual_seen_at") or 0.0))
    if vis_ts > 0:
        merged["visual_seen_at"] = vis_ts

    seen_ts = max(_equip_card_seen_ts(card_a), _equip_card_seen_ts(card_b))
    if seen_ts > 0 and ("seen_at" in card_a or "seen_at" in card_b):
        merged["seen_at"] = seen_ts

    if not merged.get("borrow_friend") and secondary.get("borrow_friend"):
        merged["borrow_friend"] = str(secondary["borrow_friend"])

    return merged


def _merge_equip_pool(local_pool: Optional[dict], remote_pool: Optional[dict]) -> dict:
    """
    合并 data/equip_pool.json：
    - owned_cards：按 cfg_id（以及同 card_id 匹配）合并，日志真值优先，等级/破/觉取高；
    - authoritative_sweep：当某一方拥有严格更新的完整盘点时间戳时，以更新盘点结果的在库集合为准
      （但保留任何晚于该盘点时间戳的新观测卡，防误删刚抽到的卡）；
    - borrowed_cards：按 cfg_id 合并取高并保留借用大佬昵称。
    """
    lp = local_pool if isinstance(local_pool, dict) else {}
    rp = remote_pool if isinstance(remote_pool, dict) else {}

    l_owned = {str(k): dict(v) for k, v in (lp.get("owned_cards") or {}).items() if isinstance(v, dict)}
    r_owned = {str(k): dict(v) for k, v in (rp.get("owned_cards") or {}).items() if isinstance(v, dict)}

    l_sweep_ts = float(lp.get("last_authoritative_sweep_mtime") or 0.0)
    r_sweep_ts = float(rp.get("last_authoritative_sweep_mtime") or 0.0)

    # 先按 cfg_id（兼顾不同 key 但同真实 card_id）合并全部条目
    merged_owned: dict[str, dict] = {}
    card_id_to_cfg: dict[int, str] = {}

    def _insert_card(cfg_key: str, card: dict) -> None:
        cid = int(card.get("card_id") or 0)
        eff_cfg = str(card.get("cfg_id") or cfg_key).strip()
        if cid > 0 and cid in card_id_to_cfg:
            eff_cfg = card_id_to_cfg[cid]
        if eff_cfg in merged_owned:
            merged_owned[eff_cfg] = _merge_single_equip_card(merged_owned[eff_cfg], card)
        else:
            merged_owned[eff_cfg] = copy.deepcopy(card)
        final_cid = int(merged_owned[eff_cfg].get("card_id") or 0)
        if final_cid > 0:
            card_id_to_cfg[final_cid] = eff_cfg

    for k, v in l_owned.items():
        _insert_card(k, v)
    for k, v in r_owned.items():
        _insert_card(k, v)

    # authoritative_sweep 权威存在性协调：更新的完整盘点淘汰旧端残留幽灵卡
    newer_sweep_pool = None
    newer_sweep_ts = 0.0
    if l_sweep_ts > r_sweep_ts and l_sweep_ts > 0:
        newer_sweep_pool = lp
        newer_sweep_ts = l_sweep_ts
    elif r_sweep_ts > l_sweep_ts and r_sweep_ts > 0:
        newer_sweep_pool = rp
        newer_sweep_ts = r_sweep_ts

    if newer_sweep_pool is not None:
        raw_auth_ids = newer_sweep_pool.get("authoritative_sweep_owned_ids")
        if isinstance(raw_auth_ids, list) and raw_auth_ids:
            auth_set = {str(x).strip() for x in raw_auth_ids if str(x).strip()}
        else:
            auth_set = set((newer_sweep_pool.get("owned_cards") or {}).keys())
        if auth_set:
            for cfg_str in list(merged_owned.keys()):
                if cfg_str not in auth_set:
                    card_ts = _equip_card_seen_ts(merged_owned[cfg_str])
                    if card_ts <= newer_sweep_ts:
                        merged_owned.pop(cfg_str, None)

    # borrowed_cards 合并
    merged_bor: dict[str, dict] = {}
    for src_pool in (lp, rp):
        for k, v in (src_pool.get("borrowed_cards") or {}).items():
            if not isinstance(v, dict):
                continue
            ks = str(v.get("cfg_id") or k).strip()
            if ks in merged_bor:
                merged_bor[ks] = _merge_single_equip_card(merged_bor[ks], v)
            else:
                merged_bor[ks] = copy.deepcopy(v)

    # P1-C borrow_lenders 合并（按 cfg_id -> lender_name 去重取更高练度与更新观测时间，绝不污染 owned_cards）
    merged_lenders: dict[str, list[dict]] = {}
    for src_pool in (rp, lp):
        raw_bl = src_pool.get("borrow_lenders")
        if not isinstance(raw_bl, dict):
            continue
        for k, entries in raw_bl.items():
            ks = str(k).strip()
            if not ks.isdigit() or not isinstance(entries, list):
                continue
            by_name: dict[str, dict] = {
                str(x.get("lender_name") or x.get("friend") or "").strip(): dict(x)
                for x in merged_lenders.get(ks, [])
                if isinstance(x, dict) and str(x.get("lender_name") or x.get("friend") or "").strip()
            }
            for item in entries:
                if not isinstance(item, dict):
                    continue
                lname = str(item.get("lender_name") or item.get("friend") or "").strip()
                if not lname:
                    continue
                prev_it = by_name.get(lname)
                cand_rank = (
                    int(item.get("break_level") or 0),
                    int(item.get("awake_level") or 0),
                    int(item.get("level") or 0),
                    _parse_timestamp(item.get("seen_at") or item.get("visual_seen_at")),
                )
                if prev_it is None:
                    by_name[lname] = copy.deepcopy(item)
                else:
                    prev_rank = (
                        int(prev_it.get("break_level") or 0),
                        int(prev_it.get("awake_level") or 0),
                        int(prev_it.get("level") or 0),
                        _parse_timestamp(prev_it.get("seen_at") or prev_it.get("visual_seen_at")),
                    )
                    if cand_rank >= prev_rank:
                        by_name[lname] = copy.deepcopy(item)
            if by_name:
                merged_lenders[ks] = sorted(
                    by_name.values(),
                    key=lambda x: (
                        -int(x.get("break_level") or 0),
                        -int(x.get("awake_level") or 0),
                        -int(x.get("level") or 0),
                        str(x.get("lender_name") or x.get("friend") or ""),
                    ),
                )[:12]

    dirty_sorted = _dedup_dirty_events(lp.get("dirty_events") or [], rp.get("dirty_events") or [])
    last_sweep = max(l_sweep_ts, r_sweep_ts)
    last_vis = max(float(lp.get("last_visual_scan_ts") or 0.0), float(rp.get("last_visual_scan_ts") or 0.0))

    result = {
        "schema_version": max(2, int(lp.get("schema_version") or 2), int(rp.get("schema_version") or 2)),
        "total_owned_card_ids_in_cache": max(
            len(merged_owned),
            int(lp.get("total_owned_card_ids_in_cache") or 0),
            int(rp.get("total_owned_card_ids_in_cache") or 0),
        ),
        "owned_cards": merged_owned,
        "borrowed_cards": merged_bor,
        "dirty_events": dirty_sorted,
        "last_authoritative_sweep_mtime": last_sweep,
        "last_visual_scan_ts": last_vis,
    }
    if merged_lenders:
        result["borrow_lenders"] = merged_lenders
    if newer_sweep_pool is not None and isinstance(newer_sweep_pool.get("authoritative_sweep_owned_ids"), list):
        result["authoritative_sweep_owned_ids"] = sorted(
            {str(x).strip() for x in newer_sweep_pool["authoritative_sweep_owned_ids"] if str(x).strip()}
        )
    elif last_sweep > 0 and merged_owned:
        result["authoritative_sweep_owned_ids"] = sorted(merged_owned.keys())
    return result


def _merge_preferences(
    local_prefs: Optional[dict],
    remote_prefs: Optional[dict],
    local_bundle_ts: float,
    remote_bundle_ts: float,
) -> dict:
    l_safe = extract_safe_preferences(local_prefs)
    r_safe = extract_safe_preferences(remote_prefs)

    l_hud = l_safe.get("hud_config") or {}
    r_hud = r_safe.get("hud_config") or {}
    l_ts = float(l_safe.get("_updated_at") or local_bundle_ts or 0.0)
    r_ts = float(r_safe.get("_updated_at") or remote_bundle_ts or 0.0)
    l_fts = l_safe.get("_field_updated_at") or {}
    r_fts = r_safe.get("_field_updated_at") or {}

    merged_hud: dict[str, Any] = {}
    merged_fts: dict[str, float] = {}

    for key in SAFE_PREF_TOP_KEYS:
        in_l = key in l_hud
        in_r = key in r_hud
        if not in_l and not in_r:
            continue
        if in_l and not in_r:
            merged_hud[key] = copy.deepcopy(l_hud[key])
            ts_k = float(l_fts.get(key) or l_ts)
            if ts_k > 0:
                merged_fts[key] = round(ts_k, 3)
        elif in_r and not in_l:
            merged_hud[key] = copy.deepcopy(r_hud[key])
            ts_k = float(r_fts.get(key) or r_ts)
            if ts_k > 0:
                merged_fts[key] = round(ts_k, 3)
        else:
            lk_ts = float(l_fts.get(key) or l_ts)
            rk_ts = float(r_fts.get(key) or r_ts)
            if rk_ts > lk_ts:
                merged_hud[key] = copy.deepcopy(r_hud[key])
                merged_fts[key] = round(rk_ts, 3)
            else:
                merged_hud[key] = copy.deepcopy(l_hud[key])
                if lk_ts > 0:
                    merged_fts[key] = round(lk_ts, 3)

    out: dict[str, Any] = {
        "hud_config": merged_hud,
        "_updated_at": round(max(l_ts, r_ts), 3),
    }
    if merged_fts:
        out["_field_updated_at"] = merged_fts
    return out


def merge_sync_bundle(local_bundle: Optional[dict], remote_bundle: Optional[dict]) -> dict:
    """
    CRDT 无冲突双向合并引擎（纯函数，不原地修改输入）：
    按三层真值规则合并 note_pool、equip_pool、note_overrides、equip_overrides 与安全 preferences。
    """
    lb = local_bundle if isinstance(local_bundle, dict) else {}
    rb = remote_bundle if isinstance(remote_bundle, dict) else {}

    l_ts = _parse_timestamp(lb.get("updated_at"))
    r_ts = _parse_timestamp(rb.get("updated_at"))
    merged_ts = round(max(l_ts, r_ts, time.time()), 3) if (l_ts or r_ts) else round(time.time(), 3)

    merged_note_ov = _merge_note_overrides(
        lb.get("note_overrides"),
        rb.get("note_overrides"),
        l_ts,
        r_ts,
    )
    merged_equip_ov = _merge_equip_overrides(
        lb.get("equip_overrides"),
        rb.get("equip_overrides"),
        l_ts,
        r_ts,
    )
    merged_notes = _merge_note_pool(
        lb.get("note_pool"),
        rb.get("note_pool"),
        merged_note_ov,
    )
    merged_equips = _merge_equip_pool(
        lb.get("equip_pool"),
        rb.get("equip_pool"),
    )
    merged_prefs = _merge_preferences(
        lb.get("preferences"),
        rb.get("preferences"),
        l_ts,
        r_ts,
    )

    local_bound_rid = profile_store.normalize_role_id(lb.get("bound_role_id"))
    remote_bound_rid = profile_store.normalize_role_id(rb.get("bound_role_id"))
    merged_bound_rid = local_bound_rid or remote_bound_rid

    out = {
        "schema_version": SYNC_BUNDLE_SCHEMA_VERSION,
        "updated_at": merged_ts,
        "note_pool": merged_notes,
        "equip_pool": merged_equips,
        "note_overrides": merged_note_ov,
        "equip_overrides": merged_equip_ov,
        "preferences": merged_prefs,
    }
    if merged_bound_rid:
        out["bound_role_id"] = merged_bound_rid
    return out


# =====================================================================
# 多账号防串号护栏（副账号物理隔离 + 主账号 bound_role_id 绑定校验）
# =====================================================================

def _build_profile_block_result(
    *,
    error_code: str,
    message: str,
    extra: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    res: dict[str, Any] = {
        "ok": False,
        "blocked_by_profile": True,
        "error_code": error_code,
        "error_type": error_code,
        "error": message,
        "message": message,
    }
    if extra:
        res.update(extra)
    return res


def get_profile_sync_guard(base_dir: Optional[str] = None) -> dict[str, Any]:
    """
    检查当前激活账号是否允许使用云漫游同步（供启动器/UI 与同步入口共用）。
    副账号处于物理隔离模式，绝不向主账号云端槽位推送或拉取覆盖本地数据。
    """
    root = base_dir or BASE_DIR
    info = profile_store.get_active_profile_info(base_dir=root)
    is_primary = bool(info.get("is_primary", True))
    profile_id = str(info.get("profile_id") or profile_store.DEFAULT_PROFILE_ID)
    role_id = str(info.get("role_id") or "")
    display_name = str(info.get("display_name") or profile_id)
    primary_role_id = str(info.get("primary_role_id") or "")

    if is_primary:
        return {
            "allowed": True,
            "blocked_by_profile": False,
            "error_code": "",
            "error": "",
            "message": "",
            "profile_id": profile_id,
            "role_id": role_id,
            "display_name": display_name,
            "is_primary": True,
            "primary_role_id": primary_role_id,
        }

    label = (
        display_name
        if (role_id and role_id in display_name)
        else (f"{display_name} ({role_id})" if role_id else display_name)
    )
    msg = (
        f"当前处于副账号「{label}」隔离模式，已禁用云漫游以避免覆盖主账号云端数据；"
        "请切回主账号后再使用云同步。"
    )
    return {
        "allowed": False,
        "blocked_by_profile": True,
        "error_code": "secondary_profile_isolated",
        "error": msg,
        "message": msg,
        "profile_id": profile_id,
        "role_id": role_id,
        "display_name": display_name,
        "is_primary": False,
        "primary_role_id": primary_role_id,
    }


def _check_remote_role_binding(
    remote_bundle: Optional[dict],
    *,
    local_role_id: Optional[str] = None,
    base_dir: Optional[str] = None,
    allow_role_mismatch: bool = False,
) -> Optional[dict[str, Any]]:
    """
    校验远端同步包 bound_role_id 与本机主账号 role_id 是否匹配。
    任意一方为空时放行（兼容历史云包与尚未登录的单账号）；双方均非空且不一致时拦截。
    """
    if allow_role_mismatch or not isinstance(remote_bundle, dict):
        return None
    remote_rid = profile_store.normalize_role_id(remote_bundle.get("bound_role_id") or "")
    if not remote_rid:
        return None
    if local_role_id is None:
        local_rid = profile_store.get_primary_role_id(base_dir=base_dir or BASE_DIR)
    else:
        local_rid = profile_store.normalize_role_id(local_role_id)
    if not local_rid or local_rid == remote_rid:
        return None

    msg = (
        f"云端同步包绑定的角色 ID ({remote_rid}) 与本机主账号 ({local_rid}) 不一致，"
        "已拦截同步以防止跨机串号覆盖；请确认当前登录账号、口令或 UID 是否正确。"
    )
    return _build_profile_block_result(
        error_code="profile_role_mismatch",
        message=msg,
        extra={
            "local_role_id": local_rid,
            "remote_role_id": remote_rid,
        },
    )


# =====================================================================
# 本地状态采集 & 原子写回
# =====================================================================

def _strip_local_only_pool_fields(pool: dict) -> dict:
    """去除本机日志文件索引等无需上云的字段，保持同步包轻量且零本机隐私。"""
    cleaned = copy.deepcopy(pool) if isinstance(pool, dict) else {}
    cleaned.pop("scanned_logs", None)
    cleaned.pop("last_edu_supactor", None)
    return cleaned


def collect_local_sync_bundle(base_dir: Optional[str] = None) -> dict:
    """从本地主号 data/ 与 config/ 收集零隐私同步包（锁定主号槽位，自动剥离本机路径、日志索引与凭据）。"""
    root = base_dir or BASE_DIR
    # 云漫游仅服务主号：显式锁定 DEFAULT_PROFILE_ID，杜绝并发切号 TOCTOU 读错副号文件
    target_pid = profile_store.DEFAULT_PROFILE_ID
    note_pool_path = profile_store.resolve_profile_path("note_pool.json", profile_id=target_pid, base_dir=root)
    equip_pool_path = profile_store.resolve_profile_path("equip_pool.json", profile_id=target_pid, base_dir=root)
    note_ov_path = profile_store.resolve_profile_path("note_overrides.json", profile_id=target_pid, base_dir=root)
    equip_ov_path = profile_store.resolve_profile_path("equip_overrides.json", profile_id=target_pid, base_dir=root)
    # config/hud_config.json 属于共享全局配置，永不按账号隔离
    hud_cfg_path = os.path.join(root, "config", "hud_config.json")

    with storage_io.multi_path_lock([note_pool_path, equip_pool_path, note_ov_path, equip_ov_path, hud_cfg_path]):
        note_pool_raw = _read_json_dict(note_pool_path)
        equip_pool_raw = _read_json_dict(equip_pool_path)
        note_ov_raw = _read_json_dict(note_ov_path)
        equip_ov_raw = _read_json_dict(equip_ov_path)
        hud_cfg_raw = _read_json_dict(hud_cfg_path)

        hud_mtime = 0.0
        if os.path.isfile(hud_cfg_path):
            try:
                hud_mtime = round(float(os.path.getmtime(hud_cfg_path)), 3)
            except OSError:
                hud_mtime = 0.0

    prefs_input: dict[str, Any] = {"hud_config": hud_cfg_raw}
    if hud_mtime > 0:
        prefs_input["_updated_at"] = hud_mtime

    note_pool = _strip_local_only_pool_fields(note_pool_raw)
    equip_pool = _strip_local_only_pool_fields(equip_pool_raw)
    if float(equip_pool.get("last_authoritative_sweep_mtime") or 0.0) > 0 and "authoritative_sweep_owned_ids" not in equip_pool:
        equip_pool["authoritative_sweep_owned_ids"] = sorted((equip_pool.get("owned_cards") or {}).keys())

    # 通过自合并规范化所有字段与脱敏偏好
    now_ts = round(time.time(), 3)
    raw_bundle = {
        "schema_version": SYNC_BUNDLE_SCHEMA_VERSION,
        "updated_at": now_ts,
        "note_pool": note_pool,
        "equip_pool": equip_pool,
        "note_overrides": note_ov_raw,
        "equip_overrides": equip_ov_raw,
        "preferences": extract_safe_preferences(prefs_input),
    }
    primary_rid = profile_store.get_primary_role_id(base_dir=root)
    if primary_rid:
        raw_bundle["bound_role_id"] = primary_rid
    return raw_bundle


def apply_sync_bundle_to_local(
    bundle: dict,
    base_dir: Optional[str] = None,
    *,
    allow_role_mismatch: bool = False,
) -> dict:
    """
    将合并后的同步包原子写回本地主号各数据池与覆写配置（写临时文件再 os.replace）。
    保留本地专属字段（如 `scanned_logs`、`last_edu_supactor` 及非同步区的本地设置）。
    写回前再次校验主号护栏与 `bound_role_id` 绑定，并锁定主号路径，防止 HTTP 飞行期间切号导致 TOCTOU 串写副号。
    """
    if not isinstance(bundle, dict):
        return {"ok": False, "written": []}

    root = base_dir or BASE_DIR
    guard = get_profile_sync_guard(base_dir=root)
    if not guard["allowed"]:
        blocked = _build_profile_block_result(
            error_code=guard["error_code"],
            message=guard["message"],
            extra={
                "profile_id": guard["profile_id"],
                "role_id": guard["role_id"],
                "display_name": guard["display_name"],
            },
        )
        blocked["written"] = []
        return blocked

    mismatch = _check_remote_role_binding(
        bundle,
        base_dir=root,
        allow_role_mismatch=allow_role_mismatch,
    )
    if mismatch is not None:
        mismatch["written"] = []
        return mismatch

    abs_root = os.path.abspath(root)
    written: list[str] = []

    def _rel(target_path: str) -> str:
        return os.path.relpath(os.path.abspath(target_path), abs_root).replace(os.sep, "/")

    target_pid = profile_store.DEFAULT_PROFILE_ID
    note_pool_path = profile_store.resolve_profile_path("note_pool.json", profile_id=target_pid, base_dir=root)
    equip_pool_path = profile_store.resolve_profile_path("equip_pool.json", profile_id=target_pid, base_dir=root)
    note_ov_path = profile_store.resolve_profile_path("note_overrides.json", profile_id=target_pid, base_dir=root)
    equip_ov_path = profile_store.resolve_profile_path("equip_overrides.json", profile_id=target_pid, base_dir=root)
    # config/hud_config.json 属于共享全局配置，永不按账号隔离
    hud_path = os.path.join(root, "config", "hud_config.json")

    lock_paths: list[str] = []
    if isinstance(bundle.get("note_pool"), dict):
        lock_paths.append(note_pool_path)
    if isinstance(bundle.get("equip_pool"), dict):
        lock_paths.append(equip_pool_path)
    if isinstance(bundle.get("note_overrides"), dict):
        lock_paths.append(note_ov_path)
    if isinstance(bundle.get("equip_overrides"), dict):
        lock_paths.append(equip_ov_path)
    if isinstance(bundle.get("preferences"), dict):
        lock_paths.append(hud_path)

    with _SYNC_IO_LOCK, storage_io.multi_path_lock(lock_paths):
        # 1. note_pool.json
        if isinstance(bundle.get("note_pool"), dict):
            existing_np = _read_json_dict(note_pool_path)
            new_np = copy.deepcopy(bundle["note_pool"])
            if isinstance(existing_np.get("scanned_logs"), dict):
                new_np["scanned_logs"] = existing_np["scanned_logs"]
            else:
                new_np.setdefault("scanned_logs", {})
            _atomic_write_json(note_pool_path, new_np)
            written.append(_rel(note_pool_path))

        # 2. equip_pool.json
        if isinstance(bundle.get("equip_pool"), dict):
            existing_ep = _read_json_dict(equip_pool_path)
            new_ep = copy.deepcopy(bundle["equip_pool"])
            if isinstance(existing_ep.get("scanned_logs"), dict):
                new_ep["scanned_logs"] = existing_ep["scanned_logs"]
            else:
                new_ep.setdefault("scanned_logs", {})
            if isinstance(existing_ep.get("last_edu_supactor"), list):
                new_ep["last_edu_supactor"] = existing_ep["last_edu_supactor"]
            else:
                new_ep.setdefault("last_edu_supactor", [])
            _atomic_write_json(equip_pool_path, new_ep)
            written.append(_rel(equip_pool_path))

        # 3. note_overrides.json
        if isinstance(bundle.get("note_overrides"), dict):
            _atomic_write_json(note_ov_path, bundle["note_overrides"])
            written.append(_rel(note_ov_path))

        # 4. equip_overrides.json
        if isinstance(bundle.get("equip_overrides"), dict):
            _atomic_write_json(equip_ov_path, bundle["equip_overrides"])
            written.append(_rel(equip_ov_path))

        # 5. config/hud_config.json（仅覆写白名单安全偏好，不破坏本机其他设置；遇损坏 JSON 不静默覆盖）
        if isinstance(bundle.get("preferences"), dict):
            safe_prefs = extract_safe_preferences(bundle["preferences"])
            hud_updates = safe_prefs.get("hud_config") or {}
            if hud_updates:
                existing_hud, hud_status = storage_io.read_json_safe(hud_path, default={}, locked=False)
                if hud_status != "corrupt":
                    merged_hud = dict(existing_hud) if isinstance(existing_hud, dict) else {}
                    for k, v in hud_updates.items():
                        if k in SAFE_PREF_TOP_KEYS:
                            if k == "strategy_name" and isinstance(v, str) and v.strip().lower().startswith("custom:"):
                                try:
                                    import coach_catalogs
                                    if not coach_catalogs.is_valid_custom_strategy_in_dir(v, base_dir=root):
                                        merged_hud[k] = "training_flow"
                                        continue
                                except Exception:
                                    merged_hud[k] = "training_flow"
                                    continue
                            merged_hud[k] = copy.deepcopy(v)
                    storage_io.atomic_write_json(
                        hud_path,
                        merged_hud,
                        indent=2,
                        ensure_ascii=False,
                        trailing_newline=True,
                        fsync=True,
                    )
                    written.append("config/hud_config.json")

    return {"ok": True, "written": written}


# =====================================================================
# 端到端 HTTP 同步客户端 (urllib.request + 乐观锁 409 自动合并重试)
# =====================================================================

class CloudSyncClient:
    """
    零知识端到端加密云漫游客户端：
    - 纯标准库 `urllib.request` 对接 Cloudflare Worker `/api/sync`；
    - 全程仅传输匿名 `slot_id` 与端到端认证密文 `payload_b64`；
    - 遇到 HTTP 409 乐观锁冲突时自动解密远端最新密文 -> CRDT 合并 -> 重新加密重试（默认最多 3 次）。
    """

    def __init__(
        self,
        endpoint: str,
        account_uid: str,
        passphrase: str,
        *,
        timeout_sec: float = 12.0,
        max_retries: int = 3,
        iterations: int = PBKDF2_ITERATIONS,
        user_agent: str = "HoopCoach-CloudSync/1.0",
    ):
        self.endpoint = normalize_sync_endpoint(endpoint)
        self.timeout_sec = max(1.0, float(timeout_sec))
        self.max_retries = max(1, int(max_retries))
        self.user_agent = user_agent
        self.keys = derive_sync_keys(account_uid, passphrase, iterations=iterations)

    @property
    def slot_id(self) -> str:
        return self.keys.slot_id

    def _request_json(
        self,
        method: str,
        url: str,
        body_dict: Optional[dict] = None,
    ) -> tuple[int, dict, Optional[str]]:
        headers = {
            "Accept": "application/json",
            "User-Agent": self.user_agent,
        }
        data_bytes = None
        if body_dict is not None:
            data_bytes = json.dumps(body_dict, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"

        req = urllib.request.Request(url, data=data_bytes, headers=headers, method=method)
        try:
            status, _headers, raw_bytes = fetch_url_resilient(
                req,
                timeout=self.timeout_sec,
                max_attempts=3,
                connect_timeout=4.5,
                retry_on_read_timeout=True,
            )
            raw = raw_bytes.decode("utf-8", errors="replace")
            parsed = json.loads(raw) if raw.strip() else {}
            return status, (parsed if isinstance(parsed, dict) else {}), None
        except urllib.error.HTTPError as err:
            status = int(err.code)
            try:
                raw = err.read().decode("utf-8", errors="replace")
                parsed = json.loads(raw) if raw.strip() else {}
            except Exception:
                parsed = {}
            return status, (parsed if isinstance(parsed, dict) else {}), None
        except urllib.error.URLError as err:
            return 0, {}, f"网络请求失败: {err.reason}"
        except TimeoutError:
            return 0, {}, "云漫游请求超时"
        except Exception as exc:
            return 0, {}, f"请求异常: {exc}"

    def pull_remote(self) -> dict:
        """拉取云端密文并在本地解密验证。网络或认证失败时优雅返回结构化结果。"""
        query = urllib.parse.urlencode({"slot": self.keys.slot_id})
        sep = "&" if "?" in self.endpoint else "?"
        url = f"{self.endpoint}{sep}{query}"

        status, body, net_err = self._request_json("GET", url)
        if net_err:
            return {"ok": False, "error": net_err, "error_type": "network", "status": 0}
        if status == 404:
            return {
                "ok": True,
                "exists": False,
                "version": 0,
                "bundle": None,
                "updated_at": "",
                "status": 404,
            }
        if status != 200:
            err_msg = str(body.get("error") or f"HTTP {status}")
            err_type = "rate_limit" if status == 429 else ("unavailable" if status == 503 else "http")
            return {"ok": False, "error": err_msg, "error_type": err_type, "status": status}

        payload_b64 = str(body.get("payload_b64") or "")
        version = int(body.get("version") or 0)
        updated_at = str(body.get("updated_at") or "")
        try:
            bundle = decrypt_sync_payload(payload_b64, self.keys.enc_key, self.keys.mac_key)
        except CloudSyncAuthError as exc:
            return {"ok": False, "error": str(exc), "error_type": "auth", "status": status}
        except CloudSyncError as exc:
            return {"ok": False, "error": str(exc), "error_type": "format", "status": status}

        return {
            "ok": True,
            "exists": True,
            "version": version,
            "bundle": bundle,
            "updated_at": updated_at,
            "status": 200,
        }

    def push_bundle(self, bundle: dict, base_version: int = 0) -> dict:
        """加密并向云端推送指定版本的同步包（返回 200 成功或 409 冲突载荷）。"""
        try:
            token_b64 = encrypt_sync_payload(bundle, self.keys.enc_key, self.keys.mac_key)
        except CloudSyncPayloadTooLargeError as exc:
            return {"ok": False, "conflict": False, "error": str(exc), "error_type": "payload_too_large", "status": 0}
        except CloudSyncError as exc:
            return {"ok": False, "conflict": False, "error": str(exc), "error_type": "format", "status": 0}

        req_body = {
            "slot_id": self.keys.slot_id,
            "base_version": max(0, int(base_version)),
            "payload_b64": token_b64,
        }
        status, body, net_err = self._request_json("PUT", self.endpoint, body_dict=req_body)
        if net_err:
            return {"ok": False, "conflict": False, "error": net_err, "error_type": "network", "status": 0}

        if status == 200 and body.get("ok"):
            return {
                "ok": True,
                "conflict": False,
                "version": int(body.get("version") or (base_version + 1)),
                "size_bytes": int(body.get("size_bytes") or len(token_b64)),
                "updated_at": str(body.get("updated_at") or _now_iso()),
                "status": 200,
            }

        if status == 409:
            return {
                "ok": False,
                "conflict": True,
                "error": str(body.get("error") or "version_conflict"),
                "error_type": "conflict",
                "version": int(body.get("version") or 0),
                "payload_b64": str(body.get("payload_b64") or ""),
                "updated_at": str(body.get("updated_at") or ""),
                "status": 409,
            }

        err_msg = str(body.get("error") or f"HTTP {status}")
        err_type = "rate_limit" if status == 429 else ("payload_too_large" if status == 413 else "http")
        return {
            "ok": False,
            "conflict": False,
            "error": err_msg,
            "error_type": err_type,
            "status": status,
        }

    def sync_bundle(
        self,
        local_bundle: dict,
        *,
        base_version: Optional[int] = None,
        pull_first: bool = True,
        local_role_id: Optional[str] = None,
        allow_role_mismatch: bool = False,
    ) -> dict:
        """
        完整双向同步：
        1. 若 `pull_first=True`（或未提供 `base_version`），先 GET 拉取云端并做 CRDT 合并；
        2. PUT 推送合并结果；
        3. 若收到 HTTP 409 乐观锁冲突，直接取响应里的远端 `version` + `payload_b64`，
           本地解密 -> CRDT 合并 -> 重新加密并以新 `base_version` 自动重试（最多 `max_retries` 次）。
        """
        merged = merge_sync_bundle(local_bundle, None)
        cur_version = max(0, int(base_version or 0))
        pulled_remote = False
        effective_local_rid = (
            profile_store.normalize_role_id((local_bundle or {}).get("bound_role_id"))
            if local_role_id is None
            else profile_store.normalize_role_id(local_role_id)
        )

        if pull_first or base_version is None:
            pull_res = self.pull_remote()
            if not pull_res.get("ok"):
                return {
                    "ok": False,
                    "error": pull_res.get("error", "拉取云端数据失败"),
                    "error_type": pull_res.get("error_type", "network"),
                    "status": pull_res.get("status", 0),
                    "version": cur_version,
                    "merged_bundle": merged,
                }
            if pull_res.get("exists") and isinstance(pull_res.get("bundle"), dict):
                mismatch = _check_remote_role_binding(
                    pull_res["bundle"],
                    local_role_id=effective_local_rid,
                    allow_role_mismatch=allow_role_mismatch,
                )
                if mismatch is not None:
                    mismatch["version"] = int(pull_res.get("version") or cur_version)
                    return mismatch
                merged = merge_sync_bundle(merged, pull_res["bundle"])
                pulled_remote = True
            cur_version = int(pull_res.get("version") or 0)

        conflicts_resolved = 0
        for attempt in range(self.max_retries + 1):
            push_res = self.push_bundle(merged, base_version=cur_version)
            if push_res.get("ok"):
                return {
                    "ok": True,
                    "version": int(push_res["version"]),
                    "updated_at": str(push_res.get("updated_at") or _now_iso()),
                    "size_bytes": int(push_res.get("size_bytes") or 0),
                    "merged_bundle": merged,
                    "pulled_remote": pulled_remote,
                    "conflicts_resolved": conflicts_resolved,
                    "retries": attempt,
                }

            if not push_res.get("conflict"):
                return {
                    "ok": False,
                    "error": push_res.get("error", "云端推送失败"),
                    "error_type": push_res.get("error_type", "network"),
                    "status": push_res.get("status", 0),
                    "version": cur_version,
                    "merged_bundle": merged,
                    "conflicts_resolved": conflicts_resolved,
                }

            # 409 乐观锁冲突：用响应中的最新远端密文做 CRDT 合并后重试
            if attempt >= self.max_retries:
                break

            remote_ver = int(push_res.get("version") or 0)
            remote_b64 = str(push_res.get("payload_b64") or "")
            if remote_b64:
                try:
                    remote_bundle = decrypt_sync_payload(remote_b64, self.keys.enc_key, self.keys.mac_key)
                except CloudSyncAuthError as exc:
                    return {
                        "ok": False,
                        "error": str(exc),
                        "error_type": "auth",
                        "status": 409,
                        "version": remote_ver,
                        "merged_bundle": merged,
                        "conflicts_resolved": conflicts_resolved,
                    }
                except CloudSyncError as exc:
                    return {
                        "ok": False,
                        "error": str(exc),
                        "error_type": "format",
                        "status": 409,
                        "version": remote_ver,
                        "merged_bundle": merged,
                        "conflicts_resolved": conflicts_resolved,
                    }
                mismatch = _check_remote_role_binding(
                    remote_bundle,
                    local_role_id=effective_local_rid,
                    allow_role_mismatch=allow_role_mismatch,
                )
                if mismatch is not None:
                    mismatch["version"] = remote_ver
                    mismatch["conflicts_resolved"] = conflicts_resolved
                    return mismatch
                merged = merge_sync_bundle(merged, remote_bundle)
                pulled_remote = True

            cur_version = remote_ver
            conflicts_resolved += 1

        return {
            "ok": False,
            "error": "乐观锁版本冲突重试次数已达上限，请稍后重试",
            "error_type": "conflict",
            "status": 409,
            "version": cur_version,
            "merged_bundle": merged,
            "conflicts_resolved": conflicts_resolved,
        }


# =====================================================================
# 便捷顶层同步入口（优雅降级，绝不抛未捕获异常打断主程序）
# =====================================================================

def _update_config_after_sync(
    cfg: dict,
    *,
    ok: bool,
    version: Optional[int] = None,
    updated_at: Optional[str] = None,
    uid: Optional[str] = None,
    error: str = "",
    status_label: Optional[str] = None,
    config_path: Optional[str] = None,
    base_dir: Optional[str] = None,
) -> None:
    """在路径锁内重读最新磁盘配置后增量更新同步状态字段，消除旧配置快照覆盖并发用户修改。"""
    try:
        path = _resolve_config_path(config_path=config_path, base_dir=base_dir)
        with _SYNC_IO_LOCK, storage_io.path_lock(path):
            disk_exists = os.path.isfile(path)
            if disk_exists:
                next_cfg = load_cloud_sync_config(config_path=config_path, base_dir=base_dir)
            else:
                next_cfg = dict(cfg) if isinstance(cfg, dict) else _default_cloud_sync_config(base_dir=base_dir)

            # 若同步进行期间用户切换了口令或账号锚点，旧槽位的同步结果不再覆写新槽位状态
            if disk_exists and isinstance(cfg, dict):
                orig_pass = normalize_passphrase(cfg.get("passphrase") or "")
                orig_uid_ov = _normalize_uid(cfg.get("account_uid_override")) or ""
                if (orig_pass and next_cfg.get("passphrase") != orig_pass) or (
                    next_cfg.get("account_uid_override") != orig_uid_ov
                ):
                    return

            if uid:
                next_cfg["account_uid_hint"] = mask_account_uid(uid)
            if version is not None and version >= 0:
                next_cfg["last_sync_version"] = int(version)
            if ok:
                next_cfg["last_sync_at"] = updated_at or _now_iso()
                next_cfg["last_sync_status"] = status_label or "synced"
                next_cfg["last_error"] = ""
            else:
                next_cfg["last_sync_status"] = status_label or "error"
                next_cfg["last_error"] = str(error or "")[:240]
            save_cloud_sync_config(next_cfg, config_path=config_path, base_dir=base_dir)
    except Exception:
        pass


def _resolve_runtime_sync_params(
    *,
    base_dir: Optional[str] = None,
    docs_dir: Optional[str] = None,
    config_path: Optional[str] = None,
    account_uid: Optional[str] = None,
    passphrase: Optional[str] = None,
    endpoint: Optional[str] = None,
) -> tuple[dict, Optional[str], str, str]:
    cfg = load_cloud_sync_config(config_path=config_path, base_dir=base_dir)
    eff_pass = normalize_passphrase(passphrase if passphrase is not None else cfg.get("passphrase") or "")
    eff_endpoint = normalize_sync_endpoint(
        endpoint if endpoint is not None else cfg.get("endpoint"),
        base_dir=base_dir,
    )
    explicit = account_uid if account_uid is not None else (cfg.get("account_uid_override") or None)
    eff_uid = detect_account_uid(docs_dir=docs_dir, explicit_uid=explicit)
    return cfg, eff_uid, eff_pass, eff_endpoint


def sync_now(
    *,
    base_dir: Optional[str] = None,
    docs_dir: Optional[str] = None,
    config_path: Optional[str] = None,
    account_uid: Optional[str] = None,
    passphrase: Optional[str] = None,
    endpoint: Optional[str] = None,
    pull_first: bool = True,
    max_retries: int = 3,
    timeout_sec: float = 12.0,
    iterations: int = PBKDF2_ITERATIONS,
    persist_config: bool = True,
    allow_role_mismatch: bool = False,
) -> dict:
    """
    立即执行一次完整的零知识端到端双向同步：
    收集本地池与覆写 -> 拉取/合并/乐观锁推送（409 自动重试）-> 原子写回本地 -> 更新同步状态。
    """
    try:
        guard = get_profile_sync_guard(base_dir=base_dir)
        if not guard["allowed"]:
            return _build_profile_block_result(
                error_code=guard["error_code"],
                message=guard["message"],
                extra={
                    "profile_id": guard["profile_id"],
                    "role_id": guard["role_id"],
                    "display_name": guard["display_name"],
                },
            )

        cfg, eff_uid, eff_pass, eff_endpoint = _resolve_runtime_sync_params(
            base_dir=base_dir,
            docs_dir=docs_dir,
            config_path=config_path,
            account_uid=account_uid,
            passphrase=passphrase,
            endpoint=endpoint,
        )
        if not eff_uid:
            err = "未检测到游戏账号目录 (Documents/ob_<uid>)，请先运行一次游戏或手动指定账号锚点"
            if persist_config:
                _update_config_after_sync(cfg, ok=False, error=err, config_path=config_path, base_dir=base_dir)
            return {"ok": False, "error": err, "error_type": "missing_uid"}
        if not eff_pass:
            err = "尚未设置漫游口令"
            if persist_config:
                _update_config_after_sync(cfg, ok=False, uid=eff_uid, error=err, config_path=config_path, base_dir=base_dir)
            return {"ok": False, "error": err, "error_type": "missing_passphrase"}

        local_rid = profile_store.get_primary_role_id(base_dir=base_dir or BASE_DIR)
        local_bundle = collect_local_sync_bundle(base_dir=base_dir)
        client = CloudSyncClient(
            endpoint=eff_endpoint,
            account_uid=eff_uid,
            passphrase=eff_pass,
            timeout_sec=timeout_sec,
            max_retries=max_retries,
            iterations=iterations,
        )
        res = client.sync_bundle(
            local_bundle,
            base_version=int(cfg.get("last_sync_version") or 0),
            pull_first=pull_first,
            local_role_id=local_rid,
            allow_role_mismatch=allow_role_mismatch,
        )
        if not res.get("ok"):
            if persist_config:
                _update_config_after_sync(
                    cfg,
                    ok=False,
                    uid=eff_uid,
                    error=str(res.get("error") or "同步失败"),
                    status_label=(str(res.get("error_code")) if res.get("blocked_by_profile") else None),
                    config_path=config_path,
                    base_dir=base_dir,
                )
            return res

        apply_res = apply_sync_bundle_to_local(
            res["merged_bundle"],
            base_dir=base_dir,
            allow_role_mismatch=allow_role_mismatch,
        )
        if not apply_res.get("ok"):
            if (
                persist_config
                and apply_res.get("blocked_by_profile")
                and apply_res.get("error_code") != "secondary_profile_isolated"
            ):
                _update_config_after_sync(
                    cfg,
                    ok=False,
                    uid=eff_uid,
                    error=str(apply_res.get("error") or "同步被拦截"),
                    status_label=str(apply_res.get("error_code") or "profile_role_mismatch"),
                    config_path=config_path,
                    base_dir=base_dir,
                )
            return apply_res
        if persist_config:
            _update_config_after_sync(
                cfg,
                ok=True,
                version=int(res["version"]),
                updated_at=str(res.get("updated_at") or _now_iso()),
                uid=eff_uid,
                config_path=config_path,
                base_dir=base_dir,
            )
        return {
            "ok": True,
            "version": int(res["version"]),
            "updated_at": str(res.get("updated_at") or ""),
            "size_bytes": int(res.get("size_bytes") or 0),
            "pulled_remote": bool(res.get("pulled_remote", False)),
            "conflicts_resolved": int(res.get("conflicts_resolved") or 0),
            "written_files": apply_res.get("written", []),
            "account_uid_hint": mask_account_uid(eff_uid),
        }
    except Exception as exc:
        return {"ok": False, "error": f"云漫游执行异常: {exc}", "error_type": "internal"}


def push_if_enabled(
    *,
    base_dir: Optional[str] = None,
    docs_dir: Optional[str] = None,
    config_path: Optional[str] = None,
    account_uid: Optional[str] = None,
    passphrase: Optional[str] = None,
    endpoint: Optional[str] = None,
    max_retries: int = 3,
    timeout_sec: float = 12.0,
    iterations: int = PBKDF2_ITERATIONS,
    allow_role_mismatch: bool = False,
) -> dict:
    """
    若本机已开启云漫游且开启自动推送，则以本地记录版本号乐观推送（遇 409 自动拉取合并重试）；
    默认未开启时零网络开销直接返回 `skipped=True`。
    """
    try:
        cfg = load_cloud_sync_config(config_path=config_path, base_dir=base_dir)
        if not cfg.get("enabled"):
            return {"ok": True, "skipped": True, "reason": "disabled"}
        guard = get_profile_sync_guard(base_dir=base_dir)
        if not guard["allowed"]:
            return _build_profile_block_result(
                error_code=guard["error_code"],
                message=guard["message"],
                extra={
                    "profile_id": guard["profile_id"],
                    "role_id": guard["role_id"],
                    "display_name": guard["display_name"],
                },
            )
        if not cfg.get("auto_push_on_change", True):
            return {"ok": True, "skipped": True, "reason": "auto_push_disabled"}
        eff_pass = normalize_passphrase(passphrase if passphrase is not None else cfg.get("passphrase") or "")
        if not eff_pass:
            return {"ok": True, "skipped": True, "reason": "missing_passphrase"}
        return sync_now(
            base_dir=base_dir,
            docs_dir=docs_dir,
            config_path=config_path,
            account_uid=account_uid,
            passphrase=eff_pass,
            endpoint=endpoint,
            pull_first=False,
            max_retries=max_retries,
            timeout_sec=timeout_sec,
            iterations=iterations,
            persist_config=True,
            allow_role_mismatch=allow_role_mismatch,
        )
    except Exception as exc:
        return {"ok": False, "error": f"静默推送异常: {exc}", "error_type": "internal"}


def pull_and_merge_if_enabled(
    *,
    base_dir: Optional[str] = None,
    docs_dir: Optional[str] = None,
    config_path: Optional[str] = None,
    account_uid: Optional[str] = None,
    passphrase: Optional[str] = None,
    endpoint: Optional[str] = None,
    push_back: bool = False,
    max_retries: int = 3,
    timeout_sec: float = 12.0,
    iterations: int = PBKDF2_ITERATIONS,
    allow_role_mismatch: bool = False,
) -> dict:
    """
    若本机已开启云漫游，启动时 1 秒自动拉取云端密文、本地解密并按 CRDT 规则无冲突合入本地；
    默认未开启时零网络开销直接返回 `skipped=True`。
    """
    try:
        cfg, eff_uid, eff_pass, eff_endpoint = _resolve_runtime_sync_params(
            base_dir=base_dir,
            docs_dir=docs_dir,
            config_path=config_path,
            account_uid=account_uid,
            passphrase=passphrase,
            endpoint=endpoint,
        )
        if not cfg.get("enabled"):
            return {"ok": True, "skipped": True, "reason": "disabled"}
        guard = get_profile_sync_guard(base_dir=base_dir)
        if not guard["allowed"]:
            return _build_profile_block_result(
                error_code=guard["error_code"],
                message=guard["message"],
                extra={
                    "profile_id": guard["profile_id"],
                    "role_id": guard["role_id"],
                    "display_name": guard["display_name"],
                },
            )
        if not cfg.get("auto_sync_on_startup", True) and not push_back:
            return {"ok": True, "skipped": True, "reason": "auto_sync_disabled"}
        if not eff_pass:
            return {"ok": True, "skipped": True, "reason": "missing_passphrase"}
        if not eff_uid:
            return {"ok": False, "error": "未检测到游戏账号目录 (Documents/ob_<uid>)", "error_type": "missing_uid"}

        if push_back:
            return sync_now(
                base_dir=base_dir,
                docs_dir=docs_dir,
                config_path=config_path,
                account_uid=eff_uid,
                passphrase=eff_pass,
                endpoint=eff_endpoint,
                pull_first=True,
                max_retries=max_retries,
                timeout_sec=timeout_sec,
                iterations=iterations,
                persist_config=True,
                allow_role_mismatch=allow_role_mismatch,
            )

        client = CloudSyncClient(
            endpoint=eff_endpoint,
            account_uid=eff_uid,
            passphrase=eff_pass,
            timeout_sec=timeout_sec,
            max_retries=max_retries,
            iterations=iterations,
        )
        pull_res = client.pull_remote()
        if not pull_res.get("ok"):
            _update_config_after_sync(
                cfg,
                ok=False,
                uid=eff_uid,
                error=str(pull_res.get("error") or "拉取失败"),
                config_path=config_path,
                base_dir=base_dir,
            )
            return pull_res

        if not pull_res.get("exists") or not isinstance(pull_res.get("bundle"), dict):
            _update_config_after_sync(
                cfg,
                ok=True,
                version=0,
                uid=eff_uid,
                status_label="empty_remote",
                config_path=config_path,
                base_dir=base_dir,
            )
            return {
                "ok": True,
                "exists": False,
                "merged": False,
                "version": 0,
                "written_files": [],
                "account_uid_hint": mask_account_uid(eff_uid),
            }

        mismatch = _check_remote_role_binding(
            pull_res["bundle"],
            base_dir=base_dir,
            allow_role_mismatch=allow_role_mismatch,
        )
        if mismatch is not None:
            _update_config_after_sync(
                cfg,
                ok=False,
                uid=eff_uid,
                error=mismatch["message"],
                status_label=mismatch["error_code"],
                config_path=config_path,
                base_dir=base_dir,
            )
            mismatch["version"] = int(pull_res.get("version") or 0)
            return mismatch

        local_bundle = collect_local_sync_bundle(base_dir=base_dir)
        merged = merge_sync_bundle(local_bundle, pull_res["bundle"])
        apply_res = apply_sync_bundle_to_local(
            merged,
            base_dir=base_dir,
            allow_role_mismatch=allow_role_mismatch,
        )
        if not apply_res.get("ok"):
            return apply_res
        _update_config_after_sync(
            cfg,
            ok=True,
            version=int(pull_res["version"]),
            updated_at=str(pull_res.get("updated_at") or _now_iso()),
            uid=eff_uid,
            status_label="pulled",
            config_path=config_path,
            base_dir=base_dir,
        )
        return {
            "ok": True,
            "exists": True,
            "merged": True,
            "version": int(pull_res["version"]),
            "updated_at": str(pull_res.get("updated_at") or ""),
            "written_files": apply_res.get("written", []),
            "account_uid_hint": mask_account_uid(eff_uid),
        }
    except Exception as exc:
        return {"ok": False, "error": f"拉取合并异常: {exc}", "error_type": "internal"}
