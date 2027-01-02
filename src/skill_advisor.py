#!/usr/bin/env python3
"""
《篮球少女：飞跃巅峰》育成选技能参谋与视觉自学习库 (src/skill_advisor.py)
- 加载 data/skill_catalog.json（已核实白技真值 + characters.json 专属传承被动技 + 实机自学习条目）
- 提取当前球员职责标签集合（得分手/防守者/组织者/篮板手/通用），裁决左中右三张卡职责契合度、已学重复与上下位覆盖
- 遇未知 skill_id 时后台抓 ~45KB 窗口小图调 gemini-api 识别三卡并原子写入 data/skill_catalog.json 后回调刷新 HUD
- 严禁将 supactor_card_id 当作器材专属金技硬绑（skill_lib_type=3 常为通用白技）
"""

from datetime import datetime, timedelta, timezone
import json
import os
import re
import subprocess
import sys
import threading
import time
from typing import Any, Callable

_SRC_DIR = os.path.dirname(os.path.abspath(__file__))
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

try:
    import game_constants
    import hud_badges
    import profile_store
    import screen_capture
    import storage_io
except ImportError:  # pragma: no cover
    from src import game_constants, hud_badges, profile_store, screen_capture, storage_io

BASE_DIR = storage_io.get_base_dir()
CATALOG_PATH = os.path.join(BASE_DIR, "data", "skill_catalog.json")
CHARS_PATH = os.path.join(BASE_DIR, "data", "hoopgirls", "characters.json")
NOTE_POOL_PATH = os.path.join(BASE_DIR, "data", "note_pool.json")
_DEFAULT_BASE_DIR = BASE_DIR
_DEFAULT_NOTE_POOL_PATH = NOTE_POOL_PATH
GEMINI_API_BIN = os.path.expanduser("~/.local/bin/gemini-api")
PROBE_IMAGE_PATH = "/tmp/lqsn_skill_probe.jpg"

VALID_ROLE_TAGS = ("得分手", "防守者", "组织者", "篮板手", "通用")
VALID_RARITIES = ("彩", "金", "蓝", "银", "白")

RARITY_BASE_SCORE = {
    "彩": 112.0,
    "SSR": 112.0,
    "金": 94.0,
    "SR": 94.0,
    # 2026-12-01 校准：蓝动作卡与白技同属 quality=1 / rank=25 / pt_cost=10，且总威力系数仅 100%（与自带基础卡同级），
    # 不再给予虚高 +18 基础分，避免跨职责蓝防卡凭基础分碾压核心白技。
    "蓝": 60.0,
    "银": 74.0,
    "白": 60.0,
    "未知": 50.0,
}

# 实战核心白技/通用技微调权重（仅对已核实技能生效；看破系经 74 场实机回放验证场均触发 ~2.1 次，高于前期加持 ~0.57 次）
# 注：速度优势/力量优势等单色卡威力技已交由 _evaluate_style_card_fit 按角色流派统一打分，不再无条件加权。
SKILL_PRACTICAL_BONUS = {
    "看破擅长": 2.5,
    "看破提升": 2.5,
    "看破增强": 2.5,
    "看破精通": 2.5,
    "前期加持": 2.0,
}

_CATALOG_LOCK = threading.RLock()
_CACHED_CATALOG: dict[str, Any] | None = None
_CACHED_CATALOG_MTIME: float = -1.0
_CACHED_CHARS_BY_ID: dict[int, dict[str, Any]] | None = None
_NOTE_POOL_LOCK = threading.RLock()
_CACHED_NOTE_POOL: dict[str, Any] | None = None
_CACHED_NOTE_POOL_MTIME: float = -1.0
_CACHED_NOTE_POOL_PATH: str = ""


def _get_note_pool_path() -> str:
    if NOTE_POOL_PATH != _DEFAULT_NOTE_POOL_PATH:
        return NOTE_POOL_PATH
    bdir = BASE_DIR if BASE_DIR != _DEFAULT_BASE_DIR else None
    return profile_store.get_note_pool_path(base_dir=bdir)


def invalidate_profile_caches(_old_id: str = "", _new_id: str = "") -> None:
    """切号时清空账号相关的笔记池内存缓存。"""
    global _CACHED_NOTE_POOL, _CACHED_NOTE_POOL_MTIME, _CACHED_NOTE_POOL_PATH
    with _NOTE_POOL_LOCK:
        _CACHED_NOTE_POOL = None
        _CACHED_NOTE_POOL_MTIME = -1.0
        _CACHED_NOTE_POOL_PATH = ""


profile_store.register_profile_change_listener(invalidate_profile_caches)

_INFLIGHT_LOCK = threading.Lock()
_IS_LEARNING: bool = False
_RECENT_ATTEMPTS: dict[tuple[int, ...], float] = {}
_ATTEMPT_COOLDOWN_SEC = 15.0

# 隔离实验钩子（默认均为 None；公开正式版绝不注册，确保未测试完毕的自学习逻辑零触达正式版）
_STAGING_SKILL_PROVIDER: Callable[[int], dict[str, Any] | None] | None = None
_UNKNOWN_SKILL_LEARNER: Callable[..., bool] | None = None

# 云端公共词典 Data Pack 技能热更补丁只读回调（DAG 零环注入：由 HUD/Launcher 注册 crowd_dict.lookup_overlay_skill_override）
_OVERLAY_SKILL_PROVIDER: Callable[[int], dict[str, Any] | None] | None = None


def register_overlay_skill_provider(
    provider_fn: Callable[[int], dict[str, Any] | None] | None,
) -> None:
    """注册/卸载云端公共词典技能补丁只读查询回调（支持免发 EXE 热修单卡三色/权重或热补新技能 ID）。"""
    global _OVERLAY_SKILL_PROVIDER
    _OVERLAY_SKILL_PROVIDER = provider_fn


def register_staging_skill_provider(
    provider_fn: Callable[[int], dict[str, Any] | None] | None,
) -> None:
    """注册/卸载实验性暂存技能只读查询回调（供隔离实验模块按需挂载）。"""
    global _STAGING_SKILL_PROVIDER
    _STAGING_SKILL_PROVIDER = provider_fn


def register_unknown_skill_learner(
    learner_fn: Callable[..., bool] | None,
) -> None:
    """注册/卸载实验性未知技能后台学习回调（供隔离实验模块按需挂载）。"""
    global _UNKNOWN_SKILL_LEARNER
    _UNKNOWN_SKILL_LEARNER = learner_fn


def has_experimental_skill_learner() -> bool:
    """返回当前是否已显式挂载隔离实验学习器。"""
    return callable(_UNKNOWN_SKILL_LEARNER)


def _now_iso() -> str:
    return datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds")


def _load_chars_by_id() -> dict[int, dict[str, Any]]:
    global _CACHED_CHARS_BY_ID
    if _CACHED_CHARS_BY_ID is not None:
        return _CACHED_CHARS_BY_ID
    chars_by_id = game_constants.load_characters_by_id(path=CHARS_PATH)
    _CACHED_CHARS_BY_ID = chars_by_id
    return chars_by_id


def _load_default_note_pool() -> dict[str, Any]:
    global _CACHED_NOTE_POOL, _CACHED_NOTE_POOL_MTIME, _CACHED_NOTE_POOL_PATH
    pool_path = _get_note_pool_path()
    with _NOTE_POOL_LOCK:
        if os.path.exists(pool_path):
            try:
                cur_mtime = os.path.getmtime(pool_path)
            except OSError:
                cur_mtime = -1.0
            if (
                _CACHED_NOTE_POOL is not None
                and _CACHED_NOTE_POOL_PATH == pool_path
                and cur_mtime == _CACHED_NOTE_POOL_MTIME
            ):
                return _CACHED_NOTE_POOL
            try:
                with open(pool_path, "r", encoding="utf-8") as f:
                    _CACHED_NOTE_POOL = json.load(f)
                    _CACHED_NOTE_POOL_MTIME = cur_mtime
                    _CACHED_NOTE_POOL_PATH = pool_path
                    return _CACHED_NOTE_POOL
            except Exception as exc:
                storage_io.log_throttled_error("skill_advisor.load_note_pool", exc, context=pool_path)
        elif (
            _CACHED_NOTE_POOL is not None
            and _CACHED_NOTE_POOL_PATH == pool_path
            and _CACHED_NOTE_POOL_MTIME == -1.0
        ):
            return _CACHED_NOTE_POOL
        _CACHED_NOTE_POOL = {}
        _CACHED_NOTE_POOL_MTIME = -1.0
        _CACHED_NOTE_POOL_PATH = pool_path
        return _CACHED_NOTE_POOL


def reload_skill_catalog() -> dict[str, Any]:
    """强制从磁盘重新加载 data/skill_catalog.json 并刷新内存缓存。"""
    global _CACHED_CATALOG, _CACHED_CATALOG_MTIME
    with _CATALOG_LOCK:
        if os.path.exists(CATALOG_PATH):
            with open(CATALOG_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
            _CACHED_CATALOG_MTIME = os.path.getmtime(CATALOG_PATH)
        else:
            data = {"version": 1, "updated_at": _now_iso(), "skills": {}}
            _CACHED_CATALOG_MTIME = -1.0
        if not isinstance(data.get("skills"), dict):
            data["skills"] = {}
        _CACHED_CATALOG = data
        return data


def _get_catalog() -> dict[str, Any]:
    with _CATALOG_LOCK:
        if _CACHED_CATALOG is not None:
            if os.path.exists(CATALOG_PATH):
                try:
                    if os.path.getmtime(CATALOG_PATH) == _CACHED_CATALOG_MTIME:
                        return _CACHED_CATALOG
                except OSError:
                    return _CACHED_CATALOG
            else:
                return _CACHED_CATALOG
        return reload_skill_catalog()


def get_base_skill_entry(skill_id: int) -> dict[str, Any] | None:
    """仅查询官方静态图鉴 data/skill_catalog.json 中的技能条目，未收录返回 None。"""
    try:
        sid_key = str(int(skill_id))
    except (TypeError, ValueError):
        return None
    catalog = _get_catalog()
    entry = catalog.get("skills", {}).get(sid_key)
    return dict(entry) if isinstance(entry, dict) else None


def get_skill_entry(skill_id: int) -> dict[str, Any] | None:
    """查询已知技能条目（静态图鉴 + 云端 Data Pack 技能热更补丁叠加；未收录时再查云端热补新卡与隔离实验暂存库）。"""
    try:
        sid = int(skill_id)
    except (TypeError, ValueError):
        return None
    if sid <= 0:
        return None
    entry = get_base_skill_entry(sid)
    overlay_provider = _OVERLAY_SKILL_PROVIDER
    if callable(overlay_provider):
        try:
            ov = overlay_provider(sid)
            if isinstance(ov, dict) and ov:
                clean_ov = {k: v for k, v in ov.items() if not str(k).startswith("_")}
                if entry is not None:
                    merged = dict(entry)
                    merged.update(clean_ov)
                    merged["skill_id"] = sid
                    return merged
                if str(clean_ov.get("name") or "").strip():
                    hot_added: dict[str, Any] = {
                        "skill_id": sid,
                        "role_tag": "通用",
                        "rarity": "白",
                        "quality": 1,
                        "source": "crowd_dict_overlay",
                    }
                    hot_added.update(clean_ov)
                    hot_added["skill_id"] = sid
                    return hot_added
        except Exception as exc:
            storage_io.log_throttled_error("skill_advisor.overlay_provider", exc)
    if entry is not None:
        return entry
    provider = _STAGING_SKILL_PROVIDER
    if callable(provider):
        try:
            staged = provider(sid)
            if isinstance(staged, dict):
                return dict(staged)
        except Exception as exc:
            storage_io.log_throttled_error("skill_advisor.staging_provider", exc)
    return None


_POS_CODE_TO_CN = {"PG": "控卫", "SG": "分卫", "SF": "小前", "PF": "大前", "C": "中锋"}
VALID_SKILL_MODES = ("score", "combat")

_STANCE_ZONE_CN = {"near": "近框", "mid": "中距", "far": "远距"}
_STANCE_SKILL_HINT = {"near": "近框擅长", "mid": "中投好手/大师", "far": "远投擅长"}
_SHOT_ACTION_CN = {
    "dunk": "扣篮",
    "layup": "上篮",
    "mid_shot": "中投",
    "three": "三分",
    "drive": "突破",
}

# 74+ 场本地实机 PVP / 协会赛回放校准表（覆盖特殊起手站位、终结出手结构与真实攻防三色卡占比）
# 注：90 场实机回放（含 130 场希雅 / 156 场闪堂 / 124 场真崎 / 108 场佐久间）实锤：
# 决定出牌颜色（力/速/技）的本质是三维潜力（弹跳→力、运控→速、投射→技）+ 大招/常用动作卡，而非队伍羁绊标签（全能/球商等）。
_REPLAY_CALIBRATED_PROFILES: dict[int, dict[str, Any]] = {
    # 1001 澪奈：中距起手 84.2%，纯扣篮+上篮冲筐锋线（实机攻 力71%/技20%/速8%，防 力67%/速18%/技15%）
    1001: {
        "stance_weights": {"near": 0.40, "mid": 0.95, "far": 0.05},
        "shot_weights": {"dunk": 1.00, "layup": 0.70, "mid_shot": 0.35, "three": 0.05, "drive": 0.45},
        "style_weights": {"速度": 0.09, "力量": 0.71, "技巧": 0.20},
        "def_style_weights": {"速度": 0.18, "力量": 0.67, "技巧": 0.15},
        "archetype_label": "内线扣篮",
        "stance_label": "中距起手",
    },
    # 1002 龙宫寺：站位均衡（近32.7%/中40.4%/远26.9%），中投31.0%+三分27.5%双核+上篮27.5%次级（实机攻 技58%/力25%/速17%）
    1002: {
        "stance_weights": {"near": 0.55, "mid": 0.85, "far": 0.65},
        "shot_weights": {"dunk": 0.30, "layup": 0.55, "mid_shot": 0.92, "three": 0.92, "drive": 0.30},
        "style_weights": {"速度": 0.17, "力量": 0.25, "技巧": 0.58},
        "def_style_weights": {"速度": 0.20, "力量": 0.24, "技巧": 0.56},
        "archetype_label": "外线投射",
        "stance_label": "均衡站位",
    },
    # 1004 和泉：三分线外起手突破控卫（远距 40.5%，实机攻 速52%/技25%/力23%，防 速55%/力23%/技22%）
    1004: {
        "stance_weights": {"near": 0.08, "mid": 0.80, "far": 0.88},
        "shot_weights": {"dunk": 0.10, "layup": 0.78, "mid_shot": 0.50, "three": 0.45, "drive": 0.98},
        "style_weights": {"速度": 0.52, "力量": 0.23, "技巧": 0.25},
        "def_style_weights": {"速度": 0.55, "力量": 0.23, "技巧": 0.22},
        "archetype_label": "外线突破",
        "stance_label": "外线起手",
    },
    # 1005 亚理纱：纯 C 近框常驻（59.4%）；虽标「速度」羁绊但潜弹260/潜运110，实机攻 力56%/技26%/速18%，防 力72%/技17%/速11%
    1005: {
        "stance_weights": {"near": 0.92, "mid": 0.55, "far": 0.05},
        "shot_weights": {"dunk": 0.85, "layup": 0.85, "mid_shot": 0.20, "three": 0.05, "drive": 0.20},
        "style_weights": {"速度": 0.18, "力量": 0.56, "技巧": 0.26},
        "def_style_weights": {"速度": 0.11, "力量": 0.72, "技巧": 0.17},
        "archetype_label": "禁区篮板",
        "stance_label": "篮下禁区",
    },
    # 1007 闪堂：中距起手 76.6%（中投好手场均3.14次），上篮81.5%+扣篮13.8%+专属突破瞬雷（实机攻 速53%/力29%/技18%）
    1007: {
        "stance_weights": {"near": 0.40, "mid": 0.96, "far": 0.06},
        "shot_weights": {"dunk": 0.55, "layup": 1.00, "mid_shot": 0.15, "three": 0.05, "drive": 0.92},
        "style_weights": {"速度": 0.53, "力量": 0.29, "技巧": 0.18},
        "def_style_weights": {"速度": 0.38, "力量": 0.41, "技巧": 0.21},
        "archetype_label": "突破上篮",
        "stance_label": "中距起手",
    },
    # 1009 克拉丽丝：远距起手控卫（56.2%，防 速60%/技23%/力17%）
    1009: {
        "stance_weights": {"near": 0.05, "mid": 0.65, "far": 0.92},
        "shot_weights": {"dunk": 0.08, "layup": 0.55, "mid_shot": 0.60, "three": 0.60, "drive": 0.80},
        "style_weights": {"速度": 0.36, "力量": 0.24, "技巧": 0.40},
        "def_style_weights": {"速度": 0.60, "力量": 0.17, "技巧": 0.23},
        "archetype_label": "外线控场",
        "stance_label": "外线起手",
    },
    # 1011 羽田：外线三分核心（远距 65.0%，三分 77.4%；实机攻 技69%/速24%/力7%，防 技51%/速42%/力7%）
    1011: {
        "stance_weights": {"near": 0.05, "mid": 0.55, "far": 0.98},
        "shot_weights": {"dunk": 0.05, "layup": 0.20, "mid_shot": 0.55, "three": 1.00, "drive": 0.40},
        "style_weights": {"速度": 0.24, "力量": 0.07, "技巧": 0.69},
        "def_style_weights": {"速度": 0.42, "力量": 0.07, "技巧": 0.51},
        "archetype_label": "外线三分",
        "stance_label": "外线起手",
    },
    # 1012 望月：中投核心（中距 74.4%，中投 68.8%；实机攻 速48%/技38%/力15%，防 技45%/速40%/力15%）
    1012: {
        "stance_weights": {"near": 0.15, "mid": 0.96, "far": 0.30},
        "shot_weights": {"dunk": 0.20, "layup": 0.40, "mid_shot": 1.00, "three": 0.25, "drive": 0.45},
        "style_weights": {"速度": 0.48, "力量": 0.14, "技巧": 0.38},
        "def_style_weights": {"速度": 0.40, "力量": 0.15, "技巧": 0.45},
        "archetype_label": "中投核心",
        "stance_label": "中距起手",
    },
    # 1013 百目鬼：中投核心（中距 75.7%，中投 68.2%；实机攻 技69%/力20%/速11%，防 力49%/技41%/速10%）
    1013: {
        "stance_weights": {"near": 0.18, "mid": 0.96, "far": 0.28},
        "shot_weights": {"dunk": 0.25, "layup": 0.42, "mid_shot": 1.00, "three": 0.22, "drive": 0.40},
        "style_weights": {"速度": 0.11, "力量": 0.20, "技巧": 0.69},
        "def_style_weights": {"速度": 0.10, "力量": 0.49, "技巧": 0.41},
        "archetype_label": "中投核心",
        "stance_label": "中距起手",
    },
    # 1019 名雪：外线控卫（远距 57.1%，实机攻 技48%/速32%/力20%，防 技58%/力25%/速17%）
    1019: {
        "stance_weights": {"near": 0.05, "mid": 0.65, "far": 0.92},
        "shot_weights": {"dunk": 0.08, "layup": 0.50, "mid_shot": 0.60, "three": 0.58, "drive": 0.72},
        "style_weights": {"速度": 0.32, "力量": 0.20, "技巧": 0.48},
        "def_style_weights": {"速度": 0.17, "力量": 0.25, "技巧": 0.58},
        "archetype_label": "外线控场",
        "stance_label": "外线起手",
    },
    # 1020 佐久间：中距起手 77.5%，扣54.8%+上33.3%（实机攻 力66%/技24%/速10%，防 力61%/技23%/速16%）
    1020: {
        "stance_weights": {"near": 0.45, "mid": 0.95, "far": 0.05},
        "shot_weights": {"dunk": 1.00, "layup": 0.65, "mid_shot": 0.45, "three": 0.05, "drive": 0.35},
        "style_weights": {"速度": 0.10, "力量": 0.66, "技巧": 0.24},
        "def_style_weights": {"速度": 0.16, "力量": 0.61, "技巧": 0.23},
        "archetype_label": "内线扣篮",
        "stance_label": "中距起手",
    },
    # 1021 千圣：纯 C 近框常驻（68.5%；球商羁绊但潜弹260，实机攻 力58%/技23%/速19%，防 力71%/技19%/速10%）
    1021: {
        "stance_weights": {"near": 0.96, "mid": 0.52, "far": 0.05},
        "shot_weights": {"dunk": 0.85, "layup": 0.85, "mid_shot": 0.20, "three": 0.05, "drive": 0.20},
        "style_weights": {"速度": 0.16, "力量": 0.61, "技巧": 0.23},
        "def_style_weights": {"速度": 0.10, "力量": 0.71, "技巧": 0.19},
        "archetype_label": "禁区篮板",
        "stance_label": "篮下禁区",
    },
    # 1029 羽濑川：中距起手 90.7% 上篮锋线（球商羁绊但潜弹260，实机攻 力64%/技27%/速9%，防 技44%/力40%/速16%）
    1029: {
        "stance_weights": {"near": 0.35, "mid": 0.96, "far": 0.05},
        "shot_weights": {"dunk": 0.55, "layup": 1.00, "mid_shot": 0.35, "three": 0.05, "drive": 0.65},
        "style_weights": {"速度": 0.09, "力量": 0.64, "技巧": 0.27},
        "def_style_weights": {"速度": 0.16, "力量": 0.40, "技巧": 0.44},
        "archetype_label": "突破上篮",
        "stance_label": "中距起手",
    },
    # 1030 真崎：三分线外起手突破控卫（远距 43.0%；实机攻 速43%/技32%/力25%）
    1030: {
        "stance_weights": {"near": 0.05, "mid": 0.80, "far": 0.90},
        "shot_weights": {"dunk": 0.10, "layup": 0.70, "mid_shot": 0.55, "three": 0.45, "drive": 1.00},
        "style_weights": {"速度": 0.43, "力量": 0.25, "技巧": 0.32},
        "def_style_weights": {"速度": 0.35, "力量": 0.36, "技巧": 0.29},
        "archetype_label": "外线突破",
        "stance_label": "外线起手",
    },
    # 1033 卧云：远距突破中投分卫（远距 45.7%，实机攻 技65%/力23%/速12%）
    1033: {
        "stance_weights": {"near": 0.08, "mid": 0.82, "far": 0.88},
        "shot_weights": {"dunk": 0.10, "layup": 0.45, "mid_shot": 0.92, "three": 0.60, "drive": 0.92},
        "style_weights": {"速度": 0.15, "力量": 0.20, "技巧": 0.65},
        "def_style_weights": {"速度": 0.31, "力量": 0.21, "技巧": 0.48},
        "archetype_label": "突破中投",
        "stance_label": "外线起手",
    },
    # 1037 野上：空间重炮 PF（全能羁绊但潜投199，实机攻 技72%/力20%/速8%，防 技66%/力23%/速11%）
    1037: {
        "stance_weights": {"near": 0.15, "mid": 0.72, "far": 0.90},
        "shot_weights": {"dunk": 0.15, "layup": 0.25, "mid_shot": 0.82, "three": 0.96, "drive": 0.20},
        "style_weights": {"速度": 0.08, "力量": 0.20, "技巧": 0.72},
        "def_style_weights": {"速度": 0.11, "力量": 0.23, "技巧": 0.66},
        "archetype_label": "外线三分",
        "stance_label": "外线起手",
    },
    # 1045 白神：全能 PG 防守/组织（防守/运控，实机攻 速52%/技38%/力10%，防 速55%/技32%/力13%）
    1045: {
        "stance_weights": {"near": 0.08, "mid": 0.76, "far": 0.82},
        "shot_weights": {"dunk": 0.10, "layup": 0.55, "mid_shot": 0.60, "three": 0.55, "drive": 0.82},
        "style_weights": {"速度": 0.52, "力量": 0.10, "技巧": 0.38},
        "def_style_weights": {"速度": 0.55, "力量": 0.13, "技巧": 0.32},
        "archetype_label": "外线控场",
        "stance_label": "外线起手",
    },
    # 1046 希雅：禁区双塔 C（全能羁绊但弹跳260+力量大招，130场实机攻 力49.5%/技42.4%[外学起跳之星]/速8.1%，防 力78.3%/技10.9%/速10.8%）
    1046: {
        "stance_weights": {"near": 0.92, "mid": 0.65, "far": 0.05},
        "shot_weights": {"dunk": 0.85, "layup": 0.85, "mid_shot": 0.40, "three": 0.05, "drive": 0.25},
        "style_weights": {"速度": 0.09, "力量": 0.66, "技巧": 0.25},
        "def_style_weights": {"速度": 0.11, "力量": 0.78, "技巧": 0.11},
        "archetype_label": "禁区双塔",
        "stance_label": "篮下禁区",
    },
}

# 少数未入进攻校准表但实机回放已验明攻防色卡的角色（如 1017 皆川 / 1022 稻叶）
_REPLAY_EXTRA_STYLE_WEIGHTS: dict[int, tuple[dict[str, float], dict[str, float]]] = {
    1017: ({"速度": 0.24, "力量": 0.39, "技巧": 0.37}, {"速度": 0.57, "力量": 0.28, "技巧": 0.15}),
    1022: ({"速度": 0.30, "力量": 0.50, "技巧": 0.20}, {"速度": 0.64, "力量": 0.13, "技巧": 0.23}),
}

_OFFENSE_PROFILE_CACHE: dict[int, dict[str, Any]] = {}


def normalize_skill_mode(mode: Any) -> str:
    """规范化选技模式（仅接受 'score' | 'combat'，缺省或非法值回落 'score'）。"""
    m = str(mode or "").strip().lower()
    return m if m in VALID_SKILL_MODES else "score"


def _clamp01(v: float) -> float:
    return round(max(0.0, min(1.0, float(v))), 2)


def _extract_char_skill_texts(char_obj: dict[str, Any]) -> tuple[str, str]:
    """提取角色绝技描述与专属被动描述文本。"""
    ult_parts: list[str] = []
    ult = char_obj.get("ultimate_skill") or {}
    if isinstance(ult, dict):
        if ult.get("name"):
            ult_parts.append(str(ult["name"]))
        if ult.get("desc"):
            ult_parts.append(str(ult["desc"]))
        for lv in ult.get("levels") or ():
            if isinstance(lv, dict) and lv.get("desc"):
                ult_parts.append(str(lv["desc"]))
                break

    ext_parts: list[str] = []
    for ext in char_obj.get("extra_skill_details") or ():
        if not isinstance(ext, dict):
            continue
        if ext.get("name"):
            ext_parts.append(str(ext["name"]))
        if ext.get("desc"):
            ext_parts.append(str(ext["desc"]))
        for lv in ext.get("levels") or ():
            if isinstance(lv, dict) and lv.get("desc"):
                ext_parts.append(str(lv["desc"]))
                break

    return " ".join(ult_parts), " ".join(ext_parts)


def _extract_main_pos(char_obj: dict[str, Any]) -> str:
    best_pos = str(char_obj.get("best_pos") or "").upper()
    for code in ("C", "PF", "SF", "SG", "PG"):
        if re.search(rf"\b{code}\b", best_pos):
            return code
    pos_suit = char_obj.get("position_suit") or {}
    if isinstance(pos_suit, dict):
        for grade in ("S", "A", "B"):
            for code in ("C", "PF", "SF", "SG", "PG"):
                if str(pos_suit.get(code) or "").strip().upper() == grade:
                    return code
    return ""


def _build_offense_hints(
    stance_weights: dict[str, float],
    shot_weights: dict[str, float],
    archetype_label: str,
    stance_label: str,
) -> tuple[list[str], list[str]]:
    """生成前端/HUD 友好的 2~3 条高优提示与 1~2 条慎选提示。"""
    prefer: list[str] = []
    avoid: list[str] = []

    sorted_shots = sorted(shot_weights.items(), key=lambda kv: (-kv[1], kv[0]))
    for act, w in sorted_shots:
        if w >= 0.75 and len(prefer) < 2:
            prefer.append(_SHOT_ACTION_CN[act])

    sorted_zones = sorted(stance_weights.items(), key=lambda kv: (-kv[1], kv[0]))
    for z, w in sorted_zones:
        if w >= 0.80 and len(prefer) < 3:
            hint = _STANCE_SKILL_HINT[z]
            if hint not in prefer:
                prefer.append(hint)
                break

    if not prefer:
        prefer.append(archetype_label)

    # 慎选：优先放空转最严重的出手动作 + 空转站位技
    low_shots = [act for act, w in sorted(shot_weights.items(), key=lambda kv: (kv[1], kv[0])) if w < 0.22]
    low_zones = [z for z, w in sorted(stance_weights.items(), key=lambda kv: (kv[1], kv[0])) if w < 0.22]
    if low_shots:
        avoid.append(_SHOT_ACTION_CN[low_shots[0]])
    if low_zones:
        z_hint = _STANCE_SKILL_HINT[low_zones[0]].split("/")[0]
        if z_hint not in avoid:
            avoid.append(z_hint)
    if len(avoid) < 2 and len(low_shots) > 1:
        avoid.append(_SHOT_ACTION_CN[low_shots[1]])

    return prefer[:3], avoid[:2]


def get_char_offense_profile(char_id: int) -> dict[str, Any]:
    """
    推导球员双维进攻画像（起手站位权重 + 终结出手权重 + 前端友好标签）。
    - 纯静态 4 信号自动推导（potential_6d、recommend_train、ultimate_skill、extra_skill_details + 位置），
      覆盖全游 49 位角色及未来新角色，零网络/回放依赖；
    - 对 74 场实机回放已验真角色叠加精准校准表；
    - 未知角色或 NPC 返回中性兜底画像（不触发误杀错配）。
    """
    try:
        cid = int(char_id)
    except (TypeError, ValueError):
        cid = 0

    cached = _OFFENSE_PROFILE_CACHE.get(cid)
    if cached is not None:
        return {
            **cached,
            "stance_weights": dict(cached["stance_weights"]),
            "shot_weights": dict(cached["shot_weights"]),
            "prefer_hints": list(cached["prefer_hints"]),
            "avoid_hints": list(cached["avoid_hints"]),
        }

    neutral_default = {
        "char_id": cid,
        "known_char": False,
        "is_neutral": True,
        "calibrated": False,
        "main_pos": "",
        "stance_weights": {"near": 0.50, "mid": 0.50, "far": 0.50},
        "shot_weights": {"dunk": 0.50, "layup": 0.50, "mid_shot": 0.50, "three": 0.50, "drive": 0.50},
        "archetype_label": "全能均衡",
        "stance_label": "均衡站位",
        "prefer_hints": ["泛用高阶技"],
        "avoid_hints": [],
    }

    char_obj = _load_chars_by_id().get(cid)
    if not char_obj:
        return neutral_default

    roles = [str(r).strip() for r in (char_obj.get("role_type") or ()) if str(r).strip()]
    if "陪练NPC" in roles or cid == 10001:
        npc_prof = dict(neutral_default)
        npc_prof["known_char"] = True
        _OFFENSE_PROFILE_CACHE[cid] = npc_prof
        return dict(npc_prof)

    main_pos = _extract_main_pos(char_obj)
    p6 = char_obj.get("potential_6d") or {}
    shoot = int(p6.get("投射") or 0)
    jump = int(p6.get("弹跳") or 0)
    ctrl = int(p6.get("运控") or 0)
    diff = shoot - jump
    rec_attrs = {str(a).strip() for a in (char_obj.get("recommend_train") or ()) if str(a).strip()}
    ult_text, ext_text = _extract_char_skill_texts(char_obj)
    skill_text = f"{ult_text} {ext_text}"

    # 1) 校准表直出（74 场实机铁证）
    if cid in _REPLAY_CALIBRATED_PROFILES:
        cal = _REPLAY_CALIBRATED_PROFILES[cid]
        stance_w = {k: _clamp01(v) for k, v in cal["stance_weights"].items()}
        shot_w = {k: _clamp01(v) for k, v in cal["shot_weights"].items()}
        arch_label = cal["archetype_label"]
        stance_label = cal["stance_label"]
        prefer_hints, avoid_hints = _build_offense_hints(stance_w, shot_w, arch_label, stance_label)
        res = {
            "char_id": cid,
            "known_char": True,
            "is_neutral": False,
            "calibrated": True,
            "main_pos": main_pos,
            "stance_weights": stance_w,
            "shot_weights": shot_w,
            "archetype_label": arch_label,
            "stance_label": stance_label,
            "prefer_hints": prefer_hints,
            "avoid_hints": avoid_hints,
        }
        _OFFENSE_PROFILE_CACHE[cid] = res
        return {
            **res,
            "stance_weights": dict(stance_w),
            "shot_weights": dict(shot_w),
            "prefer_hints": list(prefer_hints),
            "avoid_hints": list(avoid_hints),
        }

    # 2) 4 信号自动推导（通用覆盖所有其余角色与未来新角色）
    ult_drive = "在三分线外发起突破" in ult_text or "发起突破" in ult_text or ("突破" in ult_text and "降低" not in ult_text)
    ult_three = (
        ("三分线外投篮" in ult_text)
        or ("三分线内一步发动后撤" in ult_text)
        or (("三分" in ult_text) and ("三分线外发起突破" not in ult_text) and ("降低" not in ult_text))
    )
    ult_mid = ("在中距离投篮" in ult_text) or ("中投" in ult_text and "降低" not in ult_text)
    ult_dunk = "发起扣篮" in ult_text or "扣篮命中" in ult_text
    ult_layup = "发起上篮" in ult_text or "上篮或扣篮" in ult_text

    # 基础位置模板
    if main_pos == "C":
        if ult_three or (diff > 10 and "投射" in rec_attrs):
            stance_w = {"near": 0.45, "mid": 0.72, "far": 0.85}
            shot_w = {"dunk": 0.35, "layup": 0.40, "mid_shot": 0.70, "three": 0.92, "drive": 0.20}
            arch_label, stance_label = "空间内线", "外线起手"
        else:
            stance_w = {"near": 0.90, "mid": 0.58, "far": 0.05}
            shot_w = {"dunk": 0.85, "layup": 0.85, "mid_shot": 0.22, "three": 0.05, "drive": 0.20}
            arch_label, stance_label = "禁区双塔", "篮下禁区"
    elif main_pos == "PF":
        if ult_three or ult_mid or (diff > 10 and "投射" in rec_attrs):
            stance_w = {"near": 0.40, "mid": 0.86, "far": 0.70 if ult_three else 0.45}
            shot_w = {
                "dunk": 0.32,
                "layup": 0.45,
                "mid_shot": 0.90,
                "three": 0.88 if ult_three else 0.55,
                "drive": 0.28,
            }
            arch_label = "空间投射" if ult_three else "中投大前"
            stance_label = "外线起手" if ult_three else "中距起手"
        else:
            stance_w = {"near": 0.48, "mid": 0.90, "far": 0.06}
            shot_w = {"dunk": 0.92, "layup": 0.78, "mid_shot": 0.32, "three": 0.05, "drive": 0.35}
            arch_label, stance_label = "内线冲筐", "中距起手"
    elif main_pos == "SF":
        if ult_three:
            stance_w = {"near": 0.10, "mid": 0.65, "far": 0.92}
            shot_w = {"dunk": 0.15, "layup": 0.35, "mid_shot": 0.65, "three": 0.95, "drive": 0.35}
            arch_label, stance_label = "外线三分", "外线起手"
        elif ult_mid or diff > 20 or "投射" in rec_attrs:
            stance_w = {"near": 0.20, "mid": 0.94, "far": 0.35}
            shot_w = {"dunk": 0.25, "layup": 0.45, "mid_shot": 0.94, "three": 0.45, "drive": 0.45}
            arch_label, stance_label = "中投锋线", "中距起手"
        else:
            stance_w = {"near": 0.38, "mid": 0.92, "far": 0.10}
            shot_w = {"dunk": 0.82, "layup": 0.86, "mid_shot": 0.32, "three": 0.08, "drive": 0.55}
            arch_label, stance_label = "锋线冲筐", "中距起手"
    elif main_pos == "SG":
        if ult_three:
            stance_w = {"near": 0.08, "mid": 0.60, "far": 0.95}
            shot_w = {"dunk": 0.10, "layup": 0.25, "mid_shot": 0.60, "three": 0.96, "drive": 0.40}
            arch_label, stance_label = "外线三分", "外线起手"
        elif ult_mid or (diff >= 60 and not ult_layup):
            stance_w = {"near": 0.10, "mid": 0.94, "far": 0.50}
            shot_w = {"dunk": 0.10, "layup": 0.30, "mid_shot": 0.96, "three": 0.62, "drive": 0.40}
            arch_label, stance_label = "中投射手", "中距起手"
        elif ult_layup or diff <= -20 or ("弹跳" in rec_attrs and "投射" not in rec_attrs):
            stance_w = {"near": 0.32, "mid": 0.94, "far": 0.15}
            shot_w = {"dunk": 0.55, "layup": 0.94, "mid_shot": 0.35, "three": 0.12, "drive": 0.78}
            arch_label, stance_label = "突破上篮", "中距起手"
        else:
            stance_w = {"near": 0.12, "mid": 0.80, "far": 0.78}
            shot_w = {"dunk": 0.18, "layup": 0.50, "mid_shot": 0.78, "three": 0.75, "drive": 0.65}
            arch_label, stance_label = "外线分卫", "外线起手"
    else:  # PG or fallback
        if ult_three:
            stance_w = {"near": 0.06, "mid": 0.62, "far": 0.95}
            shot_w = {"dunk": 0.06, "layup": 0.32, "mid_shot": 0.62, "three": 0.96, "drive": 0.60}
            arch_label, stance_label = "外线三分", "外线起手"
        elif ult_mid:
            stance_w = {"near": 0.08, "mid": 0.92, "far": 0.58}
            shot_w = {"dunk": 0.08, "layup": 0.42, "mid_shot": 0.94, "three": 0.52, "drive": 0.68}
            arch_label, stance_label = "中投控卫", "中距起手"
        elif ult_drive or ctrl >= 200:
            stance_w = {"near": 0.08, "mid": 0.80, "far": 0.86}
            shot_w = {"dunk": 0.10, "layup": 0.70, "mid_shot": 0.55, "three": 0.48, "drive": 0.94}
            arch_label, stance_label = "外线突破", "外线起手"
        else:
            stance_w = {"near": 0.10, "mid": 0.76, "far": 0.82}
            shot_w = {"dunk": 0.12, "layup": 0.55, "mid_shot": 0.62, "three": 0.55, "drive": 0.75}
            arch_label, stance_label = "外线控场", "外线起手"

    # 3) 专属被动与绝技细化微调（不推翻主结构，仅精修自身进攻倾向；排除给接球队友/全队加buff的被动）
    ext_self_only = not any(k in ext_text for k in ("接球队友", "接球者", "该队友", "我方任意队友"))
    if ult_dunk or (ext_self_only and "扣篮" in ext_text and "降低" not in ext_text):
        shot_w["dunk"] = max(shot_w["dunk"], 0.92)
        if main_pos in ("PF", "SF"):
            arch_label = "内线扣篮"
    if ult_layup or (ext_self_only and "上篮" in ext_text and "降低" not in ext_text):
        shot_w["layup"] = max(shot_w["layup"], 0.90)
    if ext_self_only and "中投" in ext_text and "降低" not in ext_text:
        shot_w["mid_shot"] = max(shot_w["mid_shot"], 0.90)
        stance_w["mid"] = max(stance_w["mid"], 0.88)
    if ext_self_only and "三分" in ext_text and "降低" not in ext_text and "防守属性" not in ext_text:
        shot_w["three"] = max(shot_w["three"], 0.88)
        stance_w["far"] = max(stance_w["far"], 0.82)
    if ext_self_only and "突破" in ext_text and "降低" not in ext_text:
        shot_w["drive"] = max(shot_w["drive"], 0.86)
    if "在三分线外发起突破" in skill_text:
        stance_w["far"] = max(stance_w["far"], 0.86)
        stance_label = "外线起手"
    if "从中距离起跳" in skill_text or "在中距离发起上篮" in skill_text:
        stance_w["mid"] = max(stance_w["mid"], 0.92)
        stance_label = "中距起手"

    stance_w = {k: _clamp01(v) for k, v in stance_w.items()}
    shot_w = {k: _clamp01(v) for k, v in shot_w.items()}
    prefer_hints, avoid_hints = _build_offense_hints(stance_w, shot_w, arch_label, stance_label)

    res = {
        "char_id": cid,
        "known_char": True,
        "is_neutral": False,
        "calibrated": False,
        "main_pos": main_pos,
        "stance_weights": stance_w,
        "shot_weights": shot_w,
        "archetype_label": arch_label,
        "stance_label": stance_label,
        "prefer_hints": prefer_hints,
        "avoid_hints": avoid_hints,
    }
    _OFFENSE_PROFILE_CACHE[cid] = res
    return {
        **res,
        "stance_weights": dict(stance_w),
        "shot_weights": dict(shot_w),
        "prefer_hints": list(prefer_hints),
        "avoid_hints": list(avoid_hints),
    }


def get_char_role_tags(char_id: int) -> set[str]:
    """提取球员生效的职责流派标签集合（固定包含 '通用'）。"""
    tags: set[str] = {"通用"}
    try:
        cid = int(char_id)
    except (TypeError, ValueError):
        return tags
    char_obj = _load_chars_by_id().get(cid)
    if not char_obj:
        return tags
    for role in char_obj.get("role_type") or ():
        r = str(role).strip()
        if r and r != "陪练NPC":
            tags.add(r)
    return tags


def _derive_char_style_weights(cid: int, char_obj: dict[str, Any]) -> tuple[dict[str, float], dict[str, float]]:
    """
    推导球员的进攻/防守三色出牌权重 (速度, 力量, 技巧)，覆盖全游 49 人及未来新角色（含全能/球商）。
    - 物理底层：运控→速卡(突破/抢断)、弹跳→力卡(扣篮/盖帽)、投射→技卡(投篮/盯防)；
    - 优先读取 90 场实机回放校准值，其余角色由 potential_6d + recommend_train + 绝技描述 + 位置自动推导。
    """
    cal = _REPLAY_CALIBRATED_PROFILES.get(cid)
    if cal and cal.get("style_weights") and cal.get("def_style_weights"):
        return dict(cal["style_weights"]), dict(cal["def_style_weights"])
    if cid in _REPLAY_EXTRA_STYLE_WEIGHTS:
        ow, dw = _REPLAY_EXTRA_STYLE_WEIGHTS[cid]
        return dict(ow), dict(dw)

    roles = [str(r).strip() for r in (char_obj.get("role_type") or ()) if str(r).strip()]
    if "陪练NPC" in roles or cid == 10001:
        eq = {"速度": 0.34, "力量": 0.33, "技巧": 0.33}
        return dict(eq), dict(eq)

    p6 = char_obj.get("potential_6d") or {}
    ctrl = float(p6.get("运控") or 130.0)
    jump = float(p6.get("弹跳") or 130.0)
    shoot = float(p6.get("投射") or 130.0)
    rec = {str(a).strip() for a in (char_obj.get("recommend_train") or ()) if str(a).strip()}
    st = str(char_obj.get("style") or "").strip()
    ult_text, _ = _extract_char_skill_texts(char_obj)
    main_pos = _extract_main_pos(char_obj)

    # 进攻三色权重
    o_spd = max(8.0, ctrl - 90.0) + (35.0 if "运控" in rec else 0.0) + (20.0 if st == "速度" else 0.0)
    o_pwr = max(8.0, jump - 90.0) + (35.0 if "弹跳" in rec else 0.0) + (20.0 if st == "力量" else 0.0)
    o_tec = max(8.0, shoot - 90.0) + (35.0 if "投射" in rec else 0.0) + (20.0 if st == "技巧" else 0.0)
    if "(力)" in ult_text or "扣篮" in ult_text:
        o_pwr += 25.0
    if "(技)" in ult_text or "投篮出手" in ult_text:
        o_tec += 25.0
    if "(速)" in ult_text or "发起突破" in ult_text:
        o_spd += 25.0
    o_tot = o_spd + o_pwr + o_tec
    off_w = {
        "速度": round(o_spd / o_tot, 3),
        "力量": round(o_pwr / o_tot, 3),
        "技巧": round(o_tec / o_tot, 3),
    }

    # 防守三色权重（基础防卡：盖帽=力/弹跳、抢断=速/运控、盯防=技/投射）
    d_spd = max(8.0, ctrl - 90.0) + (35.0 if "运控" in rec else 0.0) + (15.0 if main_pos == "PG" else 0.0)
    d_pwr = max(8.0, jump - 90.0) + (35.0 if "弹跳" in rec else 0.0) + (25.0 if main_pos == "C" else 0.0)
    d_tec = max(8.0, shoot - 90.0) + (35.0 if "投射" in rec else 0.0) + (10.0 if main_pos in ("PG", "SG") else 0.0)
    if "盖帽" in ult_text:
        d_pwr += 35.0
    if "抢断" in ult_text:
        d_spd += 35.0
    if "贴身盯防" in ult_text or "盯防" in ult_text:
        d_tec += 35.0
    d_tot = d_spd + d_pwr + d_tec
    def_w = {
        "速度": round(d_spd / d_tot, 3),
        "力量": round(d_pwr / d_tot, 3),
        "技巧": round(d_tec / d_tot, 3),
    }
    return off_w, def_w


def _get_char_profile(char_id: int) -> dict[str, Any]:
    """提取球员的职责、适性位置、球风、攻防三色权重、主练属性、身高与看破联动画像；未知 char_id 时返回宽松默认画像（不做位置误杀）。"""
    roles = get_char_role_tags(char_id)
    profile: dict[str, Any] = {
        "known_char": False,
        "roles": roles,
        "playable_positions": set(),
        "primary_positions": set(),
        "style": "",
        "style_weights": {},
        "def_style_weights": {},
        "recommend_attrs": set(),
        "height_cm": 0,
        "foresee_synergy": False,
    }
    try:
        cid = int(char_id)
    except (TypeError, ValueError):
        return profile
    char_obj = _load_chars_by_id().get(cid)
    if not char_obj:
        return profile

    profile["known_char"] = True
    pos_suit = char_obj.get("position_suit") or {}
    if isinstance(pos_suit, dict):
        for p_code, grade in pos_suit.items():
            g = str(grade or "").strip().upper()
            if g in ("S", "A", "B"):
                profile["playable_positions"].add(str(p_code).strip().upper())
            if g in ("S", "A"):
                profile["primary_positions"].add(str(p_code).strip().upper())

    best_pos = str(char_obj.get("best_pos") or "").upper()
    for code in _POS_CODE_TO_CN:
        if re.search(rf"\b{code}\b", best_pos):
            profile["playable_positions"].add(code)
            profile["primary_positions"].add(code)

    profile["style"] = str(char_obj.get("style") or "").strip()
    off_sw, def_sw = _derive_char_style_weights(cid, char_obj)
    profile["style_weights"] = off_sw
    profile["def_style_weights"] = def_sw
    p6_raw = char_obj.get("potential_6d") or {}
    profile["potential_6d"] = {
        str(k).strip(): int(v or 0)
        for k, v in p6_raw.items()
        if str(k).strip()
    }
    for attr in (char_obj.get("recommend_train") or ()):
        a = str(attr).strip()
        if a:
            profile["recommend_attrs"].add(a)
    try:
        profile["height_cm"] = int(char_obj.get("height_cm") or 0)
    except (TypeError, ValueError):
        profile["height_cm"] = 0

    ult_text, ext_text = _extract_char_skill_texts(char_obj)
    for seg in (ult_text, ext_text):
        if "看破" in seg and not any(k in seg for k in ("我方小前", "我方中锋", "我方大前", "我方任意队友", "全队")):
            profile["foresee_synergy"] = True
            break
    return profile


def _normalize_learned_set(learned_skills: Any) -> set[int]:
    out: set[int] = set()
    if not learned_skills:
        return out
    items = learned_skills.keys() if isinstance(learned_skills, dict) else learned_skills
    for item in items:
        try:
            sid = int(item.get("skill_id") if isinstance(item, dict) else item)
            if sid > 0:
                out.add(sid)
        except (TypeError, ValueError):
            continue
    return out


def _lookup_note_skill_star(note_id: int, note_pool: list | dict | None) -> int:
    """查询 note_id 对应的笔记技能词条（#601 出现率提升）星级（未命中或无星级信息时返回 1；仅作来源记录，不计入技能评分）。"""
    if note_id <= 0:
        return 0
    pool = _load_default_note_pool() if note_pool is None else note_pool
    nid_str = str(note_id)
    note_obj = None

    if isinstance(pool, dict):
        if nid_str in pool and isinstance(pool[nid_str], dict):
            note_obj = pool[nid_str]
        else:
            for sec in ("own_notes", "borrowed_notes", "borrow_notes"):
                sec_map = pool.get(sec)
                if isinstance(sec_map, dict) and nid_str in sec_map:
                    note_obj = sec_map[nid_str]
                    break
    elif isinstance(pool, list):
        for item in pool:
            if isinstance(item, dict) and str(item.get("note_id", "")) == nid_str:
                note_obj = item
                break

    if not isinstance(note_obj, dict):
        return 1

    for e in note_obj.get("special_entries") or ():
        if isinstance(e, dict) and int(e.get("type") or 0) == 6:
            return max(1, int(e.get("star") or 1))
    for e in note_obj.get("entries") or ():
        if isinstance(e, dict) and int(e.get("entry_type") or 0) == 6:
            return max(1, int(e.get("entry_star_id") or e.get("star") or 1))
    return 1


def _split_role_tags(raw_tag: str) -> set[str]:
    parts = [p.strip() for p in re.split(r"[/、,，\s]+", str(raw_tag or "")) if p.strip()]
    return set(parts) if parts else {"通用"}


def _is_role_matched(role_tag: str, char_roles: set[str]) -> bool:
    tag_parts = _split_role_tags(role_tag)
    if "通用" in tag_parts:
        return True
    return bool(tag_parts & (char_roles - {"通用"}))


def _evaluate_offense_fit(
    entry: dict[str, Any],
    offense_profile: dict[str, Any],
    skill_mode: str,
) -> tuple[str, float, float, str, float]:
    """
    计算单张技能卡在双维进攻画像（起手站位 + 出手动作）上的契合度。
    返回: (offense_fit, offense_delta, role_bonus_penalty, short_note, bonus_pos_scale)
    """
    if not offense_profile or offense_profile.get("is_neutral"):
        return "neutral", 0.0, 0.0, "", 1.0

    domain = str(entry.get("skill_trigger_domain") or "").strip()
    if domain not in ("stance_zone", "shot_action"):
        return "neutral", 0.0, 0.0, "", 1.0

    stance_zone = str(entry.get("stance_zone") or "").strip()
    shot_actions = [str(a).strip() for a in (entry.get("shot_actions") or ()) if str(a).strip()]
    stance_w = offense_profile.get("stance_weights") or {}
    shot_w = offense_profile.get("shot_weights") or {}

    zone_val = float(stance_w.get(stance_zone, 0.5)) if stance_zone else None
    best_act = ""
    act_val = None
    if shot_actions:
        best_act = max(shot_actions, key=lambda a: float(shot_w.get(a, 0.5)))
        act_val = float(shot_w.get(best_act, 0.5))

    if act_val is not None and zone_val is not None:
        fit_val = 0.7 * act_val + 0.3 * zone_val
    elif act_val is not None:
        fit_val = act_val
    elif zone_val is not None:
        fit_val = zone_val
    else:
        return "neutral", 0.0, 0.0, "", 1.0

    is_combat = skill_mode == "combat"
    is_stance_primary = domain == "stance_zone"
    # 「站位 + 单色卡」双重限制技（如 千锤百炼/稳步精进：在中距离仅提升技卡威力）在机制上窄于无距离限制的同色卡技（如 技术强势），
    # 严禁发放全卡色站位技（中投大师/近框舞者/远程部署）的 +14~+16 核心大奖，避免「限制越苛刻分越高」的倒挂；
    # 站位空转（fit_val < 0.25）时仍完整保留避坑惩罚。
    is_style_restricted_stance = bool(
        is_stance_primary and str(entry.get("preferred_style") or "").strip()
    )
    zone_cn = _STANCE_ZONE_CN.get(stance_zone, "")
    act_cn = _SHOT_ACTION_CN.get(best_act, "")

    if fit_val >= 0.75:
        if is_style_restricted_stance:
            delta = -1.5 if is_combat else -0.5
            return "secondary", delta, 0.0, "", 1.0
        offense_fit = "core"
        if is_combat:
            delta = 14.0 + (fit_val - 0.75) * 8.0  # +14.0 ~ +16.0
        else:
            delta = 8.0 + (fit_val - 0.75) * 8.0  # +8.0 ~ +10.0
        note = f"{zone_cn}起手核心" if is_stance_primary else f"契合{act_cn}"
        return offense_fit, round(delta, 2), 0.0, note, 1.0

    if fit_val >= 0.35:
        if is_style_restricted_stance:
            delta = -5.0 if is_combat else -2.0
            return "secondary", delta, 0.0, f"{zone_cn}限距偏窄", 1.0
        offense_fit = "secondary"
        if is_combat:
            delta = 1.5 + (fit_val - 0.35) * 3.0  # +1.5 ~ +2.7
        else:
            delta = 1.0 + (fit_val - 0.35) * 5.0  # +1.0 ~ +3.0
        note = f"{zone_cn}次级站位" if is_stance_primary else f"{act_cn}次级可用"
        return offense_fit, round(delta, 2), 0.0, note, 1.0

    if fit_val < 0.25:
        offense_fit = "mismatch"
        if is_stance_primary:
            if stance_zone == "far":
                note = "外线空转慎选" if is_combat else "射程偏外·冲分"
            elif stance_zone == "near":
                note = "篮下空转慎选" if is_combat else "射程偏内·冲分"
            else:
                note = "站位空转慎选" if is_combat else "站位错配·冲分"
        else:
            if best_act == "three":
                note = "外线空转慎选" if is_combat else "射程偏外·冲分"
            elif best_act in ("dunk", "layup"):
                note = "篮下空转慎选" if is_combat else "射程偏内·冲分"
            else:
                note = "出手空转慎选" if is_combat else "出手错配·冲分"
        if is_combat:
            return offense_fit, -28.0, 8.0, note, 0.0
        return offense_fit, -9.0, 0.0, note, 0.4

    # 0.25 <= fit_val < 0.35：偏低但未到完全空转（如龙宫寺扣篮 0.30）
    delta = -4.0 if is_combat else -2.0
    note = f"{act_cn}偏弱" if act_cn else (f"{zone_cn}偏少" if zone_cn else "")
    return "neutral", delta, 0.0, note, 0.6


def evaluate_skill_name_offense_fit(
    char_id: int | None,
    skill_name: str,
    *,
    skill_mode: str = "combat",
) -> dict[str, Any]:
    """
    按技能中文名与主练角色 ID，复用局内双维进攻画像（起手站位 + 出手动作）评估契合度。
    供局外配装参谋 (equipment_advisor) 与局内选技 (skill_advisor) 共用同一真值口径，
    避免「局外推荐带、局内标错配慎选」的口径割裂（#77）。
    """
    neutral = {
        "offense_fit": "neutral",
        "offense_delta": 0.0,
        "short_note": "",
        "domain": "",
        "stance_zone": "",
        "shot_actions": [],
    }
    nm = str(skill_name or "").strip()
    if not nm or char_id is None:
        return neutral
    try:
        cid = int(char_id)
    except (TypeError, ValueError):
        return neutral
    if cid <= 0:
        return neutral

    catalog = _get_catalog()
    skills = catalog.get("skills") if isinstance(catalog, dict) else None
    if not isinstance(skills, dict):
        return neutral

    best_entry: dict[str, Any] | None = None
    best_rank = (-1, -1)
    for ent in skills.values():
        if not isinstance(ent, dict):
            continue
        if str(ent.get("name") or "").strip() != nm:
            continue
        has_domain = 1 if str(ent.get("skill_trigger_domain") or "").strip() in ("stance_zone", "shot_action") else 0
        q = int(ent.get("quality") or 0)
        cand_rank = (has_domain, q)
        if cand_rank > best_rank:
            best_rank = cand_rank
            best_entry = ent

    if not best_entry or best_rank[0] == 0:
        return neutral

    profile = get_char_offense_profile(cid)
    fit, delta, _pen, note, _scale = _evaluate_offense_fit(best_entry, profile, skill_mode)
    return {
        "offense_fit": fit,
        "offense_delta": float(delta),
        "short_note": str(note or ""),
        "domain": str(best_entry.get("skill_trigger_domain") or ""),
        "stance_zone": str(best_entry.get("stance_zone") or ""),
        "shot_actions": [str(a) for a in (best_entry.get("shot_actions") or ()) if str(a).strip()],
    }


_SELF_FORESEE_SKILL_NAMES = frozenset({"看破擅长", "看破提升", "看破增强", "看破精通"})
_CARD_STYLES = frozenset({"速度", "力量", "技巧"})
_ATTR_TO_STYLE = {"运控": "速度", "弹跳": "力量", "投射": "技巧"}
_DEF_PASSIVE_ACTION_MAP = {
    "盖帽擅长": ("盖帽", "力量"),
    "盖帽精通": ("盖帽", "力量"),
    "抢断擅长": ("抢断", "速度"),
    "抢断精通": ("抢断", "速度"),
    "盯防擅长": ("盯防", "技巧"),
    "盯防精通": ("盯防", "技巧"),
}
_DEF_ZONE_PASSIVE_MAP = {
    "内线防守": "near",
    "固若金汤": "near",
    "快速锁防": "near",
    "疾影锁防": "near",
    "外线防守": "far",
    "外线扫荡": "far",
}


def _evaluate_style_card_fit(
    pref_style: str,
    char_profile: dict[str, Any],
    skill_mode: str,
    *,
    is_offense_only_passive: bool = False,
) -> tuple[float, str, bool, bool]:
    """
    评估「自身单色卡威力/克制增强」技能（preferred_style ∈ {速度, 力量, 技巧}）与角色真实出牌色卡权重的契合度。
    返回: (style_delta, note, prepend_note, is_mismatch)
    - 90 场本地实机回放实锤（含 130 场希雅 / 156 场闪堂 / 108 场佐久间 / 11 场野上 / 5 场白神）：
      决定出牌三色占比的是三维潜力（弹跳→力、运控→速、投射→技）+ 大招/动作卡，而非羁绊标签（全能/球商等）：
      例：希雅虽标「全能」，但实战进攻 力49.5%/技42.4%/速仅8.1%（防守 力78.3%/速10.8%），速度强势场均有效命中仅 ~0.15 次。
    - 通用法则「定位符合但属性/色卡不符时，不如同品质通用技」：
      1) 主色契合（最高权重色或与羁绊同色且占比 ≥35%）：combat +8.0 / score +4.5；
      2) 非得分手 + 跨色纯进攻被动（如皆川拿速度强势）：combat -26.0 并标 mismatch（保本职白技压准空转金）；
      3) 明确弱色（实机/推导占比 <18%，如希雅/佐久间/百目鬼/野上拿速卡、羽田/白神/望月拿力卡）：
         combat -13.0 并标 mismatch（低于通用金 102.0）；score -8.0（同品质低于通用金，但跨品质仍压白卡保总评）；
      4) 次可用跨色（18% ≤ 占比 < 主色，如闪堂拿技卡、希雅含外学拿技卡）：
         combat / score 均 -6.0（定位+13 与 -6 抵消后 101.0 < 通用金 102.0，同品质让位给稳效通用技）。
    """
    if not pref_style or pref_style not in _CARD_STYLES or not char_profile.get("known_char"):
        return 0.0, "", False, False
    weights = char_profile.get("style_weights") or {}
    if not weights:
        return 0.0, "", False, False
    w = float(weights.get(pref_style, 0.33))
    max_w = max(float(v) for v in weights.values())
    char_style = str(char_profile.get("style") or "").strip()
    is_combat = skill_mode == "combat"

    # 陪练 NPC 等完全均衡权重不触发跨色误扣
    if max_w - min(float(v) for v in weights.values()) < 0.05:
        return 0.0, "", False, False

    is_primary = (w >= max_w - 0.04 and w >= 0.35) or (char_style == pref_style and w >= 0.35)
    if is_primary:
        return (8.0 if is_combat else 4.5), f"契合{pref_style}流", False, False

    if is_combat and is_offense_only_passive and ("得分手" not in (char_profile.get("roles") or set())):
        return -26.0, f"跨色准空转[{pref_style}卡]", True, True

    if w < 0.18:
        if is_combat:
            return -13.0, f"属性不符[{pref_style}卡]", True, True
        return -8.0, f"跨色[{pref_style}卡]·冲分", True, False

    if is_combat:
        return -6.0, f"跨色[{pref_style}卡]", True, False
    return -6.0, f"偏跨色[{pref_style}卡]", False, False


def _evaluate_defense_fit(
    entry: dict[str, Any],
    char_profile: dict[str, Any],
    skill_mode: str,
) -> tuple[str, float, str]:
    """
    统一评估防守类技能（蓝/金防守动作卡、盖帽/抢断/盯防三色防守被动、内外线防守区域技）对当前球员的适配度。
    - 非防守者拿蓝防卡：矮个外线盖帽 combat -18.0(mismatch) / score -4.0；其余非防守者蓝防卡 combat -6.0；
    - 防守者拿「定位符合但属性/防守方式/区域不符」的技能（如内线力量 C 希雅拿抢断精通/盯防精通/外线扫荡，
      或外线速控 PG 白神拿盖帽精通/固若金汤），按与得分手对称的法则折减，使其在双模式下同品质均低于稳定通用技。
    """
    if not entry or not char_profile.get("known_char"):
        return "neutral", 0.0, ""

    name = str(entry.get("name") or "")
    rarity = str(entry.get("rarity") or "")
    domain = str(entry.get("skill_trigger_domain") or "").strip()
    char_roles = char_profile.get("roles") or set()
    primary_pos = set(char_profile.get("primary_positions") or ())
    height_cm = int(char_profile.get("height_cm") or 0)
    is_combat = skill_mode == "combat"
    is_short_perimeter = (not (primary_pos & {"C", "PF"})) and (0 < height_cm < 176)
    def_weights = char_profile.get("def_style_weights") or {}

    # 1) 防守三色动作被动（盖帽=力/弹跳、抢断=速/运控、盯防=技/投射）
    if name in _DEF_PASSIVE_ACTION_MAP and ("防守者" in char_roles) and def_weights:
        act_cn, act_style = _DEF_PASSIVE_ACTION_MAP[name]
        w = float(def_weights.get(act_style, 0.33))
        max_w = max(float(v) for v in def_weights.values())
        if max_w - min(float(v) for v in def_weights.values()) >= 0.05:
            if w >= max_w - 0.04 and w >= 0.35:
                return "core", (8.0 if is_combat else 4.5), f"契合{act_cn}"
            if w < 0.18:
                if is_combat:
                    return "mismatch", -13.0, f"属性不符[{act_cn}]"
                return "neutral", -8.0, f"非主防[{act_cn}]·冲分"
            return "secondary", -6.0, f"次级防守[{act_cn}]"

    # 2) 防守区域限定技（内线防守/固若金汤 vs 外线防守/外线扫荡）
    if name in _DEF_ZONE_PASSIVE_MAP and ("防守者" in char_roles) and primary_pos:
        d_zone = _DEF_ZONE_PASSIVE_MAP[name]
        if d_zone == "far" and primary_pos.issubset({"C", "PF"}):
            if is_combat:
                return "mismatch", -13.0, "内线外防空转"
            return "neutral", -8.0, "外防偏窄·冲分"
        if d_zone == "near" and primary_pos.issubset({"PG", "SG"}):
            if is_combat:
                return "mismatch", -13.0, "外线内防空转"
            return "neutral", -8.0, "内防偏窄·冲分"

    # 3) 防守动作卡（含蓝卡与金卡）
    is_def_action = (domain == "defense_action") or (
        bool(entry.get("is_action_card")) and any(k in name for k in ("盖帽", "抢断", "盯防"))
    )
    if not is_def_action:
        return "neutral", 0.0, ""

    is_block_card = "盖帽" in name
    is_steal_card = "抢断" in name
    is_guard_card = "盯防" in name

    if "防守者" in char_roles:
        if is_block_card and is_short_perimeter:
            if is_combat:
                return "mismatch", -13.0, "矮个盖帽不符"
            return "neutral", -8.0, "非主防[盖帽]·冲分"
        # 防守动作卡（含蓝/金跨色换型卡，如【力】大力抢断=防70%+弹30%、【速】快速盯防）严禁按动作名词盲猜三色：
        # 仅当已实锤真实三色 `card_style` 且既不契合卡色也不契合该动作本职防色时，才判属性不符；
        # 未实锤 `card_style` 的动作卡优雅降级为 neutral，避免误贴「错配慎选」。
        card_style = str(entry.get("card_style") or "").strip()
        if card_style in _CARD_STYLES and def_weights and max(def_weights.values()) - min(def_weights.values()) >= 0.05:
            card_w = float(def_weights.get(card_style, 0.33))
            native_style = (
                "力量"
                if is_block_card
                else ("速度" if is_steal_card else ("技巧" if is_guard_card else ""))
            )
            native_w = float(def_weights.get(native_style, 0.0)) if native_style else 0.0
            if card_w < 0.18 and native_w < 0.18:
                if is_combat:
                    return "mismatch", -13.0, f"属性不符[{card_style}防卡]"
                return "neutral", -8.0, f"非主防[{card_style}防卡]·冲分"
        return "neutral", 0.0, ""

    # 非防守者拿蓝防卡：延续 12-01 实机护栏
    if rarity != "蓝":
        return "neutral", 0.0, ""
    if is_block_card and is_short_perimeter:
        if is_combat:
            return "mismatch", -18.0, "矮个盖帽慎选"
        return "neutral", -4.0, "盖帽偏弱"
    if is_combat:
        return "neutral", -6.0, "防卡抢牌慎选"
    return "neutral", 0.0, ""


def _score_single_card(
    slot_idx: int,
    card: dict[str, Any],
    char_profile: dict[str, Any],
    learned_set: set[int],
    note_pool: list | dict | None,
    offense_profile: dict[str, Any] | None = None,
    skill_mode: str = "score",
) -> dict[str, Any]:
    skill_id = int(card.get("skill_id") or card.get("id") or 0)
    note_id = int(card.get("note_id") or 0)
    skill_lib_type = int(card.get("skill_lib_type") or 0)
    char_roles: set[str] = char_profile["roles"]
    mode = normalize_skill_mode(skill_mode)

    entry = get_skill_entry(skill_id)
    is_unknown = entry is None
    if entry is not None:
        skill_name = str(entry.get("name") or f"技能#{skill_id}")
        role_tag = str(entry.get("role_tag") or "通用")
        rarity = str(entry.get("rarity") or "白")
        desc = str(entry.get("desc") or "")
        replaces_ids = [int(x) for x in (entry.get("replaces_skill_ids") or ()) if int(x) > 0]
        replaced_by_ids = [int(x) for x in (entry.get("replaced_by_skill_ids") or ()) if int(x) > 0]
        net_upgrade_delta = int(entry.get("net_score_delta_on_upgrade") or entry.get("rank") or 25)
        req_positions = [str(p).upper() for p in (entry.get("required_positions") or ())]
        bonus_positions = [str(p).upper() for p in (entry.get("bonus_positions") or ())]
        pref_roles = [str(r).strip() for r in (entry.get("preferred_roles") or ()) if str(r).strip()]
        pref_style = str(entry.get("preferred_style") or "").strip()
        pref_attrs = [str(a).strip() for a in (entry.get("preferred_attrs") or ()) if str(a).strip()]
        action_attr_weights = {
            str(k).strip(): int(v)
            for k, v in (entry.get("action_attr_weights") or {}).items()
            if str(k).strip()
        }
        is_action_card = bool(entry.get("is_action_card"))
    else:
        skill_name = f"技能#{skill_id}" if skill_id > 0 else "未知技能"
        role_tag = "未知"
        rarity = "未知"
        desc = ""
        replaces_ids = []
        replaced_by_ids = []
        net_upgrade_delta = 25
        req_positions = []
        bonus_positions = []
        pref_roles = []
        pref_style = ""
        pref_attrs = []
        action_attr_weights = {}
        is_action_card = False

    is_exact_dup = skill_id > 0 and skill_id in learned_set
    is_superseded = bool(replaced_by_ids and any(uid in learned_set for uid in replaced_by_ids))
    is_learned = is_exact_dup or is_superseded
    upgrades_learned = bool((not is_learned) and replaces_ids and any(lid in learned_set for lid in replaces_ids))

    # 注：游戏三选一技能无 PT 消耗，笔记 #601 词条仅提高出现概率；note_id > 0 仅作来源记录，不给予额外评分加权或省 PT 标注
    from_note = note_id > 0
    note_star = _lookup_note_skill_star(note_id, note_pool) if from_note else 0

    duty_match = True if is_unknown else _is_role_matched(role_tag, char_roles)
    pos_match = True
    if not is_unknown and req_positions and char_profile.get("known_char") and char_profile.get("playable_positions"):
        pos_match = bool(set(req_positions) & set(char_profile["playable_positions"]))
    role_match = duty_match and pos_match

    base = RARITY_BASE_SCORE.get(rarity, 55.0)
    offense_fit = "neutral"

    if is_learned:
        priority_tier = 0
        score = -200.0 + base * 0.1
        reason = "已学上位技能，下位不叠加" if (is_superseded and not is_exact_dup) else "已学习该技能，重复选择收益极低"
    elif not role_match:
        priority_tier = 1
        score = -60.0 + base * 0.1
        if not pos_match:
            pos_cn = "/".join(_POS_CODE_TO_CN.get(p, p) for p in req_positions)
            reason = f"技能限定[{pos_cn}]，当前球员位置不符将空转"
        else:
            reason = f"技能限定[{role_tag}]，当前球员职责不符将空转"
    elif is_unknown:
        priority_tier = 2
        lib_bonus = 6.0 if skill_lib_type == 1 else 0.0
        score = base + lib_bonus
        parts = ["未收录待识别"]
        if skill_lib_type == 1:
            parts.append("固有/传承池")
        reason = " · ".join(parts)
    else:
        priority_tier = 3
        is_specific_duty = role_tag != "通用" and duty_match
        matched_pref_roles = [r for r in pref_roles if r in (char_roles - {"通用"})]

        if is_specific_duty:
            role_bonus = 18.0
            parts = [f"契合[{role_tag}]"]
        elif matched_pref_roles:
            role_bonus = 13.0
            parts = [f"契合[{'/'.join(matched_pref_roles)}]"]
        elif pref_roles:
            role_bonus = 3.0
            parts = ["跨职责泛用"]
        else:
            role_bonus = 8.0
            parts = ["通用泛用"]

        offense_fit, offense_delta, role_pen, fit_note, bonus_pos_scale = _evaluate_offense_fit(
            entry or {},
            offense_profile or {},
            mode,
        )
        if offense_fit == "neutral" and offense_delta == 0.0 and not fit_note:
            def_fit, def_delta, def_note = _evaluate_defense_fit(
                entry or {},
                char_profile,
                mode,
            )
            if def_fit != "neutral" or def_delta != 0.0 or def_note:
                offense_fit = def_fit
                offense_delta = def_delta
                fit_note = def_note
        # 2026-12-01 76 场实战回放校准：非得分手（纯组织/防守/篮板）携带得分手进攻技不会空转，
        # 但触发频次仅 0.20~0.94 次/场，远低于本职核心金技（1.7~6.1 次/场）；
        # 故仅折减非得分手的「进攻类」正向加分（不误折防守者本职盖帽/抢断/盯防核心加分），
        # 保持「跨品质金压白照常拿、同品质本职稳压得分技」，同时保留完整的负向错配惩罚以避开空转远投/扣篮。
        is_offense_domain_skill = str((entry or {}).get("skill_trigger_domain") or "").strip() in ("stance_zone", "shot_action")
        if char_profile.get("known_char") and ("得分手" not in char_roles) and is_offense_domain_skill and offense_delta > 0.0:
            offense_delta = round(offense_delta * 0.35, 2)
            bonus_pos_scale = round(bonus_pos_scale * 0.4, 2)
        if role_pen > 0.0:
            role_bonus = max(0.0, role_bonus - role_pen)

        synergy_bonus = 0.0
        if bonus_positions and (set(bonus_positions) & set(char_profile.get("primary_positions") or ())):
            pos_add = round(5.0 * bonus_pos_scale, 2)
            synergy_bonus += pos_add
            if pos_add >= 3.0:
                parts.append("位置额外加成")
        is_offense_only_style_passive = (not is_action_card) and (pref_roles == ["得分手"])
        style_delta, style_note, prepend_style_note, style_mismatch = _evaluate_style_card_fit(
            pref_style,
            char_profile,
            mode,
            is_offense_only_passive=is_offense_only_style_passive,
        )
        # 防守区域限定 + 单色双限技（如快速锁防/疾影锁防）一旦站位区域本身空转（外线PG/SG拿近距防技），
        # 不再给色卡正向契合加分，避免 +8.0/+4.5 速度流加分抵消空转惩罚、反超同品质稳定通用技。
        if skill_name in _DEF_ZONE_PASSIVE_MAP and offense_delta < 0.0 and style_delta > 0.0:
            style_delta = 0.0
            style_note = ""
        if style_delta != 0.0:
            synergy_bonus += style_delta
        if style_mismatch and offense_fit != "mismatch":
            offense_fit = "mismatch"
        # 云端 Data Pack 紧急熔断开关：若某卡显式配置 disable_mismatch=True，立即抑制误判错配角标与负向重罚
        if bool((entry or {}).get("disable_mismatch")) and offense_fit == "mismatch":
            offense_fit = "neutral"
            if offense_delta < 0.0:
                offense_delta = 0.0
                fit_note = ""
            if style_mismatch and style_delta < 0.0:
                synergy_bonus -= style_delta
                style_delta = 0.0
                style_note = ""
                style_mismatch = False
        if style_note:
            if prepend_style_note:
                parts.insert(0, style_note)
            else:
                parts.append(style_note)

        rec_attrs = set(char_profile.get("recommend_attrs") or ())
        missed_primary_action_attr = False
        primary_action_attrs: list[str] = []
        if action_attr_weights and rec_attrs:
            max_w = max(action_attr_weights.values())
            primary_action_attrs = [a for a, w in action_attr_weights.items() if w >= max_w]
            if set(primary_action_attrs) & rec_attrs:
                synergy_bonus += 3.0
            else:
                missed_primary_action_attr = True
                if set(action_attr_weights.keys()) & rec_attrs:
                    # 仅沾到 30%~40% 副系数（如力量扣篮佐久间沾到漂移中投的弹跳*40%），不再给满额 +3.0
                    synergy_bonus += 0.5
        elif pref_attrs and (set(pref_attrs) & rec_attrs):
            synergy_bonus += 3.0
        elif (
            (not is_action_card)
            and (not pref_style)
            and len(pref_attrs) == 1
            and pref_attrs[0] in _ATTR_TO_STYLE
            and char_profile.get("known_char")
        ):
            attr = pref_attrs[0]
            p6 = char_profile.get("potential_6d") or {}
            attr_pot = int(p6.get(attr) or 0)
            core_pots = [int(p6.get(a) or 0) for a in _ATTR_TO_STYLE if int(p6.get(a) or 0) > 0]
            max_pot = max(core_pots) if core_pots else 0
            if 0 < attr_pot <= 135 and (max_pot - attr_pot) >= 60:
                synergy_bonus += -6.0 if mode == "combat" else -3.0
                parts.append(f"非主属性[{attr}]")

        # 2026-12-01 / 12-13 校准：外学进攻行为卡带自动战斗 choose_score +1200 强锁出牌优先级；
        # 若该动作卡仅属次级出手（非核心）且 70%~90% 主属性不在球员推荐属性内（如力量扣篮佐久间拿投射*80%漂移中投），
        # 双模式下均给予 -8.0 抢牌折减：同品质内战让位于看破提升/通用金（同为 +50 评价分不亏总评），
        # 跨品质（89.69~101.95 > 最高白技 88.0）在 score 冲分模式下仍稳压白卡保总评。
        if (
            is_action_card
            and str((entry or {}).get("skill_trigger_domain") or "") == "shot_action"
            and offense_fit == "secondary"
            and missed_primary_action_attr
        ):
            offense_delta = round(offense_delta - 8.0, 2)
            fit_note = f"副系行为卡·吃{'/'.join(primary_action_attrs)}"

        if skill_name in _SELF_FORESEE_SKILL_NAMES:
            if char_profile.get("foresee_synergy"):
                synergy_bonus += 8.0
                parts.insert(0, "契合看破机制")
            elif "防守者" in char_roles:
                synergy_bonus += 4.0
                parts.append("契合防守看破")

        upgrade_overwrite_adj = -14.0 if upgrades_learned else 0.0
        practical_bonus = SKILL_PRACTICAL_BONUS.get(skill_name, 0.0)
        score = base + role_bonus + synergy_bonus + offense_delta + practical_bonus + upgrade_overwrite_adj

        if fit_note:
            parts.insert(0, fit_note)

        if rarity in ("彩", "金"):
            parts.append(f"{rarity}级核心")
        elif rarity == "蓝":
            parts.append("动作卡")
        elif practical_bonus > 0:
            parts.append("实战高优白技")
        if upgrades_learned:
            parts.append(f"覆盖下位(净评+{net_upgrade_delta})")
        reason = " · ".join(parts)

    return {
        "slot_idx": slot_idx,
        "skill_id": skill_id,
        "skill_name": skill_name,
        "role_tag": role_tag,
        "rarity": rarity,
        "desc": desc,
        "score": round(score, 2),
        "rank": 0,
        "badge_text": "",
        "style_key": "second",
        "role_match": role_match,
        "pos_match": pos_match,
        "is_learned": is_learned,
        "is_superseded": is_superseded and not is_exact_dup,
        "upgrades_learned": upgrades_learned,
        "from_note": from_note,
        "has_note_discount": False,
        "note_star": note_star,
        "is_unknown": is_unknown,
        "offense_fit": offense_fit,
        "skill_mode": mode,
        "reason": reason,
        "_priority_tier": priority_tier,
    }


def score_skill_for_character(
    char_id: int,
    skill_id: int,
    *,
    skill_mode: str = "combat",
) -> dict[str, Any]:
    """公开单技能评分接口：供笔记配对参谋等模块安全复用双维画像、三色出牌与防守适配评分。"""
    char_profile = _get_char_profile(int(char_id))
    offense_profile = get_char_offense_profile(int(char_id))
    return _score_single_card(
        0,
        {"skill_id": int(skill_id)},
        char_profile,
        set(),
        {},
        offense_profile=offense_profile,
        skill_mode=normalize_skill_mode(skill_mode),
    )


_UI_RARITY_QUALITY_FALLBACK = {"彩": 4, "SSR": 4, "金": 2, "SR": 2, "蓝": 1, "银": 1, "白": 1, "未知": 0}


def _get_card_ui_quality(entry: dict | None) -> int:
    """获取游戏客户端三选一 UI 排序使用的品质权重（彩=4 / 超金=3 / 金=2 / 蓝白=1 / 未知=0）。"""
    if not isinstance(entry, dict):
        return 0
    raw_q = entry.get("quality")
    try:
        q = int(raw_q)
        if q > 0:
            return q
    except (TypeError, ValueError):
        pass
    rar = str(entry.get("rarity") or "未知")
    return _UI_RARITY_QUALITY_FALLBACK.get(rar, 0)


def sort_skill_choices_for_ui(skill_list: list[dict]) -> list[dict]:
    """
    按游戏实机三选一界面的真实展示顺序重排技能卡（2026-11-29 13 组实机点击+截图 13/13 验证）：
    客户端先按技能表 quality 降序（彩 4 > 超金 3 > 金 2 > 蓝/白 1），同品质再按 skill_id 升序排列。
    """
    indexed = []
    for raw_idx, card in enumerate(skill_list or ()):
        c = dict(card or {})
        try:
            sid = int(c.get("skill_id") or c.get("id") or 0)
        except (TypeError, ValueError):
            sid = 0
        entry = get_skill_entry(sid) if sid > 0 else None
        q = _get_card_ui_quality(entry)
        indexed.append((-q, sid if sid > 0 else 10**9, raw_idx, c))
    indexed.sort(key=lambda x: (x[0], x[1], x[2]))
    return [x[3] for x in indexed]


def evaluate_skill_choices(
    char_id: int,
    skill_list: list[dict],
    learned_skills: set[int] | list[int] = (),
    note_pool: list | dict | None = None,
    skill_mode: str = "score",
) -> list[dict]:
    """
    评估选技能左中右候选卡，按实机 UI 展示顺序 (slot_idx=0..N-1) 返回完整评分、排名、短角标与样式 key。
    - skill_mode: "score"（🏆 评分优先 · 默认）| "combat"（⚔️ 实战优先）
    - 若存在未知技能（品质未确认，可能导致左中右排序与实机不一致），标记 slot_uncertain=True。
    """
    if not skill_list:
        return []
    mode = normalize_skill_mode(skill_mode)
    char_profile = _get_char_profile(char_id)
    offense_profile = get_char_offense_profile(char_id)
    learned_set = _normalize_learned_set(learned_skills)
    ui_cards = sort_skill_choices_for_ui(skill_list)

    results = [
        _score_single_card(
            idx,
            card or {},
            char_profile,
            learned_set,
            note_pool,
            offense_profile=offense_profile,
            skill_mode=mode,
        )
        for idx, card in enumerate(ui_cards)
    ]
    slot_uncertain = any(r["is_unknown"] for r in results) and len(results) > 1

    ordered = sorted(
        results,
        key=lambda r: (-r["_priority_tier"], -r["score"], r["slot_idx"]),
    )
    for rank_idx, item in enumerate(ordered, start=1):
        item["rank"] = rank_idx
        item["slot_uncertain"] = slot_uncertain
        is_mismatch = item.get("offense_fit") == "mismatch"
        if item["is_learned"]:
            item["style_key"] = "dup"
            item["badge_text"] = "♻️ 已学上位" if item.get("is_superseded") else "♻️ 已学重复"
        elif not item["role_match"]:
            item["style_key"] = "warn"
            item["badge_text"] = "⚠️ 位置不符空转" if not item.get("pos_match", True) else "⚠️ 职责不符空转"
        elif item["is_unknown"]:
            item["style_key"] = "unknown"
            item["badge_text"] = "🔍 未收录"
        elif rank_idx == 1:
            if is_mismatch and mode == "combat":
                item["style_key"] = "mismatch"
                item["badge_text"] = "⚠️ 错配兜底"
            else:
                item["style_key"] = "best"
                item["badge_text"] = "👑 契合首选"
        elif is_mismatch and mode == "combat":
            item["style_key"] = "mismatch"
            item["badge_text"] = "⚠️ 错配慎选"
        elif rank_idx == 2:
            item["style_key"] = "second"
            item["badge_text"] = "🥈 备选"
        else:
            item["style_key"] = "second"
            item["badge_text"] = "🥉 末选"

    for item in results:
        item.pop("_priority_tier", None)
    return results


def has_unknown_skills(skill_list: list[dict]) -> bool:
    """判断候选列表中是否存在未收录 skill_id（若已挂载实验学习器，亦允许对仅含短描述的暂存条目触发补全）。"""
    allow_staging_upgrade = callable(_UNKNOWN_SKILL_LEARNER)
    for card in skill_list or ():
        try:
            c = card or {}
            sid = int(c.get("skill_id") or c.get("id") or 0)
        except (TypeError, ValueError):
            continue
        if sid <= 0:
            continue
        entry = get_skill_entry(sid)
        if entry is None:
            return True
        if allow_staging_upgrade and entry.get("staging") and entry.get("detail_level") != "full":
            return True
    return False


def _normalize_role_tag(raw: str) -> str:
    s = str(raw or "").strip()
    for tag in VALID_ROLE_TAGS:
        if tag in s:
            return tag
    return "通用"


def _normalize_rarity(raw: str) -> str:
    s = str(raw or "").strip().upper()
    if "彩" in s or "SSR" in s or "UR" in s:
        return "彩"
    if "金" in s or "SR" in s:
        return "金"
    if "蓝" in s:
        return "蓝"
    if "银" in s or "R" == s:
        return "银"
    return "白"


def _persist_learned_skills(new_entries: dict[str, dict[str, Any]]) -> dict[int, dict[str, Any]]:
    """原子合并写入 data/skill_catalog.json 并刷新内存缓存。"""
    global _CACHED_CATALOG, _CACHED_CATALOG_MTIME
    if not new_entries:
        return {}
    written: dict[int, dict[str, Any]] = {}
    with _CATALOG_LOCK:
        catalog = reload_skill_catalog()
        skills_map = catalog.setdefault("skills", {})
        for sid_str, info in new_entries.items():
            existing = skills_map.get(sid_str)
            # 不覆盖已人工核实或静态库真值
            if isinstance(existing, dict) and existing.get("source", "").startswith(
                ("verified_", "characters.json", "hoopgirls.live")
            ):
                continue
            skills_map[sid_str] = info
            written[int(sid_str)] = dict(info)

        if not written:
            return {}

        seeds = catalog.get("observed_log_seeds")
        if isinstance(seeds, dict) and isinstance(seeds.get("unknown_210xxx_ids"), list):
            seeds["unknown_210xxx_ids"] = [
                x for x in seeds["unknown_210xxx_ids"] if str(x) not in skills_map
            ]

        catalog["updated_at"] = _now_iso()
        catalog["skills"] = dict(sorted(skills_map.items(), key=lambda kv: int(kv[0])))

        storage_io.atomic_write_json(CATALOG_PATH, catalog, indent=2, ensure_ascii=False)
        _CACHED_CATALOG = catalog
        _CACHED_CATALOG_MTIME = os.path.getmtime(CATALOG_PATH)
    return written


def _resolve_capture_display(display: str | None = None) -> str:
    """解析截图使用的 DISPLAY：显式参数 > screen_capture.query_game_window_display_and_xid() > 环境变量 DISPLAY。"""
    if display:
        return str(display)
    try:
        disp, _ = screen_capture.query_game_window_display_and_xid()
        if disp:
            return str(disp)
    except Exception as exc:
        storage_io.log_throttled_error("skill_advisor.resolve_display", exc)
    return str(os.environ.get("DISPLAY") or "").strip()


def _probe_and_learn_sync(
    wid: str,
    skill_snapshot: list[dict[str, Any]],
    unknown_key: tuple[int, ...],
    on_learned_cb: Callable[[dict[int, dict[str, Any]]], None] | None,
    display: str | None = None,
) -> None:
    global _IS_LEARNING
    try:
        # 稍等弹窗淡入动画稳定
        time.sleep(0.25)
        env = os.environ.copy()
        resolved_display = _resolve_capture_display(display)
        if resolved_display:
            env["DISPLAY"] = resolved_display
        elif not env.get("DISPLAY"):
            env.pop("DISPLAY", None)

        subprocess.run(
            ["import", "-window", wid, "-resize", "960x540", "-quality", "75", PROBE_IMAGE_PATH],
            env=env,
            capture_output=True,
            timeout=8.0,
            check=True,
        )
        if not os.path.exists(PROBE_IMAGE_PATH) or os.path.getsize(PROBE_IMAGE_PATH) < 1024:
            return

        prompt = (
            "你是《篮球少女：飞跃巅峰》「选择技能」界面卡片识别器。\n"
            "请读取截图中自左向右排列的 3 张技能卡（slot=0 左、slot=1 中、slot=2 右），提取每张卡的信息：\n"
            "- slot: 0 / 1 / 2\n"
            "- name: 技能名称（纯中文名，不要包含职责标签或后缀）\n"
            "- role_tag: 卡片上标示的生效职责，只能从 [\"得分手\", \"防守者\", \"组织者\", \"篮板手\", \"通用\"] 中选一（若无专属职责限定则填 \"通用\"）\n"
            "- rarity: 卡片品质底色，只能从 [\"彩\", \"金\", \"银\", \"白\"] 中选一\n"
            "- desc: 技能效果描述全文\n"
            "仅输出严格合法的 JSON（不要附加 Markdown 或解释），格式：\n"
            "{\"cards\": [{\"slot\": 0, \"name\": \"...\", \"role_tag\": \"通用\", \"rarity\": \"白\", \"desc\": \"...\"}]}"
        )
        proc = subprocess.run(
            [GEMINI_API_BIN, "analyze", "-i", PROBE_IMAGE_PATH, prompt],
            capture_output=True,
            text=True,
            timeout=25.0,
        )
        if proc.returncode != 0 or not proc.stdout:
            return

        m = re.search(r"\{[\s\S]*\}", proc.stdout)
        if not m:
            return
        parsed = json.loads(m.group(0))
        cards = parsed.get("cards") or []
        if not isinstance(cards, list):
            return

        new_entries: dict[str, dict[str, Any]] = {}
        for item in cards:
            if not isinstance(item, dict):
                continue
            try:
                slot = int(item.get("slot"))
            except (TypeError, ValueError):
                continue
            if not (0 <= slot < len(skill_snapshot)):
                continue
            sid = int((skill_snapshot[slot] or {}).get("skill_id") or 0)
            name = str(item.get("name") or "").strip()
            if sid <= 0 or not name or get_skill_entry(sid) is not None:
                continue
            new_entries[str(sid)] = {
                "skill_id": sid,
                "name": name,
                "role_tag": _normalize_role_tag(item.get("role_tag", "通用")),
                "rarity": _normalize_rarity(item.get("rarity", "白")),
                "desc": str(item.get("desc") or "").strip(),
                "source": "gemini_vision",
                "learned_at": _now_iso(),
            }

        learned_map = _persist_learned_skills(new_entries)
        if learned_map and on_learned_cb is not None:
            try:
                on_learned_cb(learned_map)
            except Exception as exc:
                storage_io.log_throttled_error("skill_advisor.on_learned_cb", exc)
    except Exception as exc:
        storage_io.log_throttled_error("skill_advisor.probe_and_learn", exc, context=f"wid={wid}")
    finally:
        with _INFLIGHT_LOCK:
            _IS_LEARNING = False
            _RECENT_ATTEMPTS[unknown_key] = time.monotonic()


def learn_unknown_skills_from_window_async(
    wid: int | str,
    skill_list: list[dict],
    on_learned_cb: Callable[[dict[int, dict[str, Any]]], None] | None = None,
    display: str | None = None,
) -> bool:
    """
    遇未收录 skill_id 时的后台学习入口。
    仅当显式挂载了隔离实验学习器时才会执行，避免未测试完毕的自学习逻辑误入正式版或污染 data/skill_catalog.json。
    """
    learner = _UNKNOWN_SKILL_LEARNER
    if not callable(learner) or not skill_list:
        return False
    return bool(learner(wid, skill_list, on_learned_cb=on_learned_cb, display=display))


hud_badges.register_hud_badge_callbacks(get_char_role_tags_fn=get_char_role_tags)
