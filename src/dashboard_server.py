#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
HoopCoach 本地作战室后端服务与静态快照导出器 (src/dashboard_server.py)

定位：
- 提供本地历史战绩复盘、实盘笔记/器材配对、相性沙盒、计划攻略与实时对局面板；
- 严格只读访问本地归档与游戏明文日志（零内存注入、零进程侵入）；
- 复盘与配对 100% 复用 note_advisor / equipment_advisor / live_coach 真值引擎。

用法：
  python3 src/dashboard_server.py                 # 启动本地服务 http://127.0.0.1:8765
  python3 src/dashboard_server.py --port 8765     # 指定端口
  python3 src/dashboard_server.py --open          # 启动后自动打开浏览器
  python3 src/dashboard_server.py --export-static # 仅导出离线快照 dashboard/data/snapshot.js
"""

from __future__ import annotations

import argparse
import glob
import io
import json
import mimetypes
import os
import re
import subprocess
import sys
import threading
import time
import urllib.parse
import webbrowser
import zipfile
from collections import OrderedDict
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Optional

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(BASE_DIR, "src")
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

import analyzer
import battle_analyzer
import cap_supply_demand
import cloud_sync
import coach_catalogs
import crowd_dict
import daily_tracker
import equipment_advisor
import live_coach as lc
import note_advisor
import platform_compat
import profile_store
import skill_advisor
import storage_io
from ev import primitives as ev_primitives
from ev.run_pace import build_account_pace_prior_table
from log_mirror import LiveLogMirror

# 纯只读模式与冻结自动化模块彻底解耦（保留只读占位属性以兼容公开仓自检断言）
decision_bridge = None

BASE_DIR = platform_compat.BASE_DIR
DATA_DIR = os.path.join(BASE_DIR, "data")
RUNS_DIR = os.path.join(DATA_DIR, "runs")
ARCHIVE_DIR = os.path.join(RUNS_DIR, "archive")
BATTLES_DIR = os.path.join(DATA_DIR, "battles")
HEADS_DIR = os.path.join(DATA_DIR, "hoopgirls", "heads")
EQUIP_ICONS_DIR = os.path.join(DATA_DIR, "hoopgirls", "equipment_icons")
STATES_CATALOG_FILE = os.path.join(DATA_DIR, "hoopgirls", "states.json")
DASHBOARD_DIR = os.path.join(BASE_DIR, "dashboard")
DASHBOARD_DATA_DIR = os.path.join(DASHBOARD_DIR, "data")
PLANS_DIR = os.path.join(DATA_DIR, "plans")
DOCS_DIR = os.path.join(BASE_DIR, "docs")

DETAILED_RUNS_FILE = os.path.join(RUNS_DIR, "detailed_runs.json")
NOTE_POOL_FILE = os.path.join(DATA_DIR, "note_pool.json")
EQUIP_POOL_FILE = os.path.join(DATA_DIR, "equip_pool.json")
DAILY_QUEUE_FILE = os.path.join(DATA_DIR, "daily_queue.json")
DAILY_STATUS_FILE = os.path.join(DATA_DIR, "daily_status.json")
ACCOUNT_SNAPSHOT_FILE = os.path.join(DATA_DIR, "account_snapshot.json")
ACCOUNT_STATE_MD = os.path.join(BASE_DIR, "ai", "account_state.md")
HUD_CONFIG_FILE = os.path.join(BASE_DIR, "config", "hud_config.json")

_DEFAULT_BASE_DIR = BASE_DIR
_DEFAULT_DATA_DIR = DATA_DIR
_DEFAULT_RUNS_DIR = RUNS_DIR
_DEFAULT_ARCHIVE_DIR = ARCHIVE_DIR
_DEFAULT_BATTLES_DIR = BATTLES_DIR
_DEFAULT_PLANS_DIR = PLANS_DIR
_DEFAULT_DETAILED_RUNS_FILE = DETAILED_RUNS_FILE
_DEFAULT_NOTE_POOL_FILE = NOTE_POOL_FILE
_DEFAULT_EQUIP_POOL_FILE = EQUIP_POOL_FILE
_DEFAULT_DAILY_QUEUE_FILE = DAILY_QUEUE_FILE
_DEFAULT_DAILY_STATUS_FILE = DAILY_STATUS_FILE
_DEFAULT_ACCOUNT_SNAPSHOT_FILE = ACCOUNT_SNAPSHOT_FILE

_ACTIVE_ENGINE: Optional["DashboardEngine"] = None
last_profile_revision: int = profile_store.get_profile_revision()


def _base_override() -> Optional[str]:
    return BASE_DIR if BASE_DIR != _DEFAULT_BASE_DIR else None


def _get_runs_dir(*, ensure_parent: bool = False) -> str:
    if RUNS_DIR != _DEFAULT_RUNS_DIR:
        return RUNS_DIR
    if DATA_DIR != _DEFAULT_DATA_DIR:
        return os.path.join(DATA_DIR, "runs")
    return profile_store.get_runs_dir(base_dir=_base_override(), ensure_parent=ensure_parent)


def _get_archive_dir() -> str:
    if ARCHIVE_DIR != _DEFAULT_ARCHIVE_DIR:
        return ARCHIVE_DIR
    return os.path.join(_get_runs_dir(), "archive")


def _get_detailed_runs_file() -> str:
    if DETAILED_RUNS_FILE != _DEFAULT_DETAILED_RUNS_FILE:
        return DETAILED_RUNS_FILE
    return os.path.join(_get_runs_dir(), "detailed_runs.json")


def _get_battles_dir(*, ensure_parent: bool = False) -> str:
    if BATTLES_DIR != _DEFAULT_BATTLES_DIR:
        return BATTLES_DIR
    if DATA_DIR != _DEFAULT_DATA_DIR:
        return os.path.join(DATA_DIR, "battles")
    return profile_store.get_battles_dir(base_dir=_base_override(), ensure_parent=ensure_parent)


def _get_plans_dir() -> str:
    if PLANS_DIR != _DEFAULT_PLANS_DIR:
        return PLANS_DIR
    if DATA_DIR != _DEFAULT_DATA_DIR:
        return os.path.join(DATA_DIR, "plans")
    return profile_store.get_plans_dir(base_dir=_base_override())


def _get_note_pool_file(*, ensure_parent: bool = False) -> str:
    if NOTE_POOL_FILE != _DEFAULT_NOTE_POOL_FILE:
        return NOTE_POOL_FILE
    if DATA_DIR != _DEFAULT_DATA_DIR:
        return os.path.join(DATA_DIR, "note_pool.json")
    return profile_store.get_note_pool_path(base_dir=_base_override(), ensure_parent=ensure_parent)


def _get_equip_pool_file(*, ensure_parent: bool = False) -> str:
    if EQUIP_POOL_FILE != _DEFAULT_EQUIP_POOL_FILE:
        return EQUIP_POOL_FILE
    if DATA_DIR != _DEFAULT_DATA_DIR:
        return os.path.join(DATA_DIR, "equip_pool.json")
    return profile_store.get_equip_pool_path(base_dir=_base_override(), ensure_parent=ensure_parent)


def _get_roster_pool_file() -> str:
    if DATA_DIR != _DEFAULT_DATA_DIR:
        return os.path.join(DATA_DIR, "roster_pool.json")
    return profile_store.get_roster_pool_path(base_dir=_base_override())


def _get_daily_queue_file() -> str:
    if DAILY_QUEUE_FILE != _DEFAULT_DAILY_QUEUE_FILE:
        return DAILY_QUEUE_FILE
    if DATA_DIR != _DEFAULT_DATA_DIR:
        return os.path.join(DATA_DIR, "daily_queue.json")
    return profile_store.get_daily_queue_path(base_dir=_base_override())


def _get_daily_status_file(*, ensure_parent: bool = False) -> str:
    if DAILY_STATUS_FILE != _DEFAULT_DAILY_STATUS_FILE:
        return DAILY_STATUS_FILE
    if DATA_DIR != _DEFAULT_DATA_DIR:
        return os.path.join(DATA_DIR, "daily_status.json")
    return profile_store.get_daily_status_path(base_dir=_base_override(), ensure_parent=ensure_parent)


def _get_account_snapshot_file() -> str:
    if ACCOUNT_SNAPSHOT_FILE != _DEFAULT_ACCOUNT_SNAPSHOT_FILE:
        return ACCOUNT_SNAPSHOT_FILE
    if DATA_DIR != _DEFAULT_DATA_DIR:
        return os.path.join(DATA_DIR, "account_snapshot.json")
    return profile_store.get_account_snapshot_path(base_dir=_base_override())


def _get_card_swap_state_file(*, ensure_parent: bool = False) -> str:
    if DATA_DIR != _DEFAULT_DATA_DIR:
        return os.path.join(DATA_DIR, "card_swap_state.json")
    return profile_store.get_card_swap_state_path(base_dir=_base_override(), ensure_parent=ensure_parent)


def _get_note_overrides_file() -> str:
    return note_advisor.get_note_overrides_file()


def _clear_advisor_profile_caches() -> None:
    try:
        equipment_advisor.invalidate_profile_caches()
    except Exception:
        pass
    try:
        skill_advisor.invalidate_profile_caches()
    except Exception:
        pass
    try:
        note_advisor.invalidate_profile_caches()
    except Exception:
        pass
    try:
        import roster_pool as _rp
        _rp.invalidate_profile_caches()
    except Exception:
        pass
    try:
        import coach_catalogs as _cc
        _cc.invalidate_profile_caches()
    except Exception:
        pass


def invalidate_profile_caches(rebuild_snapshot: bool = True) -> None:
    """清空作战室与参谋模块内存缓存，并按需重新生成共享 dashboard/data/snapshot.js。"""
    global last_profile_revision
    _clear_advisor_profile_caches()
    engine = _ACTIVE_ENGINE
    if engine is not None:
        engine.invalidate_profile_caches(rebuild_snapshot=rebuild_snapshot)
        last_profile_revision = engine.last_profile_revision
    else:
        last_profile_revision = profile_store.get_profile_revision(base_dir=_base_override())


def _on_global_profile_change(_old_id: str = "", _new_id: str = "") -> None:
    _clear_advisor_profile_caches()
    engine = _ACTIVE_ENGINE
    if engine is not None:
        engine._mark_profile_cache_stale()


profile_store.register_profile_change_listener(_on_global_profile_change)

STAT_IDS = [101, 102, 103, 104, 105, 106]
STAT_NAMES = {
    101: "投射",
    102: "弹跳",
    103: "防守",
    104: "体能",
    105: "运控",
    106: "意识",
}
POS_ORDER = ["C", "PF", "SF", "SG", "PG"]
POS_CN = {"C": "中锋", "PF": "大前", "SF": "小前", "SG": "分卫", "PG": "控卫"}

# 全 38 名实装球员的拼音/首字母极速检索词（零第三方依赖）
CHAR_PINYIN_HINTS: dict[int, str] = {
    1001: "lingnai ln jianisi jns beikong bk",
    1002: "longgongsi lgs xinye xy beikong bk",
    1003: "jinjiang jj zou z beikong bk",
    1004: "hequan hq xiangzhi xz beikong bk",
    1005: "yalisha yls jiasimin jsm beikong bk",
    1006: "mingyao my yicheng yc",
    1007: "shantang st shantangdian std beikong bk",
    1009: "kelalisi klls boluo bl yicheng yc",
    1010: "zaolai zl qianqiu qq yicheng yc",
    1011: "yutian yt zhuzhixiang zzx yicheng yc",
    1012: "wangyue wy tou t yicheng yc",
    1013: "baimugui bmg jian j yinghai yh",
    1014: "tengsong ts jiulian jl yinghai yh",
    1015: "lvchuan lc luchuan bumeng bm yinghai yh",
    1016: "yusen ys liuli ll cangqi cq",
    1017: "jiechuan jc shi s mingriye mry",
    1018: "dudao dd daiye dy mingriye mry",
    1019: "mingxue mx shaye sy mingriye mry",
    1020: "zuojiujian zjj yunai yn mingriye mry",
    1021: "qiansheng qs beiersi bes mingriye mry",
    1022: "daoye dy xingli xl yinghai yh",
    1023: "qingshui qs wanli wl shengfeiluosi sfls",
    1024: "jiaben jb chunna cn shengfeiluosi sfls",
    1025: "chuncheng cc yongyuan yy shengfeiluosi sfls",
    1026: "sentian st lili ll beikong bk",
    1027: "meijia mj weilai wl beikong bk",
    1028: "wushilan wsl shiyin sy beikong bk",
    1029: "yulaichuan ylc yusechuan ysc cou c shengfeiluosi sfls",
    1030: "zhenqi zq huishi hs shengfeiluosi sfls",
    1032: "xiandou xd yueqi yq cangqi cq",
    1033: "woyun wy zhenzhou zz cangqi cq",
    1036: "hege hg chuxiao cx hegechuxiao hgcx waka cangqi cq",
    1041: "lanshan ls yinzi yz lanshanyinzi lsyz ginko arashiyama qinglan ql",
    1037: "yeshang ys long l shengshan ss",
    1038: "jiangqi jq qianhongsha qhs yeming ym",
    1039: "linyuan ly shuli sl qinglan ql",
    1040: "meixing mx liqi lq qinglan ql",
    1042: "yuanye yy tong t hongmeng hm",
    1045: "baishen bs shijiu sj shengshan ss",
    1046: "xiya xy aodaila adl shengshan ss",
    1047: "rixiang rx xun x rixiangxun rxx hinata jun hongmeng hm",
}


def _safe_read_json(path: str, default: Any = None) -> Any:
    if not os.path.exists(path):
        return default
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _file_mtime(path: str) -> float:
    try:
        return os.path.getmtime(path)
    except OSError:
        return 0.0


def _log_mtime_ns_key(path: str) -> tuple[int, str]:
    """按修改时间 (st_mtime_ns, basename) 排序游戏日志，避免跨年 12_31 压过 01_01。"""
    try:
        mt_ns = int(os.stat(path).st_mtime_ns)
    except OSError:
        mt_ns = 0
    return (mt_ns, os.path.basename(path))


def _file_fingerprint(path: str) -> tuple[str, int, int]:
    """返回文件路径与 (mtime_ns, size) 指纹，供进程内只读聚合缓存感知磁盘变更或测试路径替换。"""
    p = str(path or "")
    if not p:
        return ("", -1, -1)
    try:
        st = os.stat(p)
        return (p, int(st.st_mtime_ns), int(st.st_size))
    except OSError:
        return (p, -1, -1)


def _build_head_map() -> dict[int, str]:
    mapping: dict[int, str] = {}
    if not os.path.isdir(HEADS_DIR):
        return mapping
    for fn in os.listdir(HEADS_DIR):
        m = re.match(r"portrait_head_(\d+)_.*\.png$", fn)
        if m:
            mapping[int(m.group(1))] = fn
    return mapping


def _build_equip_icon_map() -> dict[int, str]:
    mapping: dict[int, str] = {}
    if not os.path.isdir(EQUIP_ICONS_DIR):
        return mapping
    for fn in os.listdir(EQUIP_ICONS_DIR):
        m = re.match(r"(\d+)_.*\.png$", fn)
        if m:
            mapping[int(m.group(1))] = fn
    return mapping


def _head_url(char_id: Optional[int], head_map: dict[int, str]) -> str:
    if not char_id:
        return ""
    fn = head_map.get(int(char_id))
    return f"/assets/heads/{urllib.parse.quote(fn)}" if fn else ""


def _equip_icon_url(cfg_id: Optional[int], icon_map: dict[int, str], icon_file: str = "") -> str:
    fn = icon_file or (icon_map.get(int(cfg_id), "") if cfg_id else "")
    return f"/assets/equips/{urllib.parse.quote(fn)}" if fn else ""


# 效率提升 I/II/III（训练体力消耗 -2%/-3%/-5%）在原始表中因负数值被标为 debuff，实际为正面增益
_STATE_POLARITY_BUFF_OVERRIDES = frozenset({201, 202, 203})
_STATES_CATALOG_CACHE_LOCK = threading.Lock()
_STATES_CATALOG_CACHE: dict[str, Any] = {"fp": None, "by_id": {}}


def _get_states_catalog() -> dict[int, dict[str, Any]]:
    """带文件指纹缓存读取 data/hoopgirls/states.json，返回 state_id -> 元数据映射。"""
    fp = _file_fingerprint(STATES_CATALOG_FILE)
    with _STATES_CATALOG_CACHE_LOCK:
        if _STATES_CATALOG_CACHE["fp"] == fp:
            return _STATES_CATALOG_CACHE["by_id"]
    by_id: dict[int, dict[str, Any]] = {}
    if os.path.exists(STATES_CATALOG_FILE):
        try:
            with open(STATES_CATALOG_FILE, encoding="utf-8-sig") as f:
                raw = json.load(f)
            rows = raw.get("states") if isinstance(raw, dict) else (raw if isinstance(raw, list) else [])
            for row in rows or ():
                if not isinstance(row, dict):
                    continue
                try:
                    sid = int(row.get("state_id") or 0)
                except (TypeError, ValueError):
                    continue
                if sid > 0:
                    by_id[sid] = row
        except Exception:
            by_id = {}
    with _STATES_CATALOG_CACHE_LOCK:
        _STATES_CATALOG_CACHE["fp"] = fp
        _STATES_CATALOG_CACHE["by_id"] = by_id
    return by_id


# 战中悬浮窗隐藏的底层常驻锚点 / 纯内部触发器（游戏内无图标与文案，避免以裸编码干扰玩家）
_LIVE_STATE_HIDDEN_IDS: frozenset[int] = frozenset((
    99034, 99036,      # 雪原建筑 Lv.6 伴生强化树内部触发器
    9306700,           # 温泉合宿 4 天通用底层触发器（头部已有温泉徽章）
    9306800, 9306802,  # 雪原开局 999 回合局外强化树底层常驻锚点
))

# 已实锤但未收录在旧版 states.json 中的雪原有效状态中文释义表
_LIVE_STATE_EXTRA_CATALOG: dict[int, dict[str, Any]] = {
    99011: {"name": "球场 Lv.9 联动", "polarity": "buff", "desc": "商店全桶永久 +5% PPA"},
    99012: {"name": "球场 Lv.6 联动", "polarity": "buff", "desc": "扭蛋与小游戏永久 +10% PPA"},
    99013: {"name": "餐车 Lv.6 联动", "polarity": "buff", "desc": "训练主属性永久 +10%"},
    99014: {"name": "餐车 Lv.9 联动", "polarity": "buff", "desc": "扭蛋与小游戏永久 +10% PPA"},
    99015: {"name": "营舍 Lv.6 联动", "polarity": "buff", "desc": "商店全桶永久 +5% PPA"},
    99016: {"name": "营舍 Lv.9 联动", "polarity": "buff", "desc": "训练主属性永久 +10%"},
    99020: {"name": "强化·球场 Lv.6", "polarity": "buff", "desc": "扭蛋与小游戏再 +4% PPA"},
    99021: {"name": "强化·餐车 Lv.6", "polarity": "buff", "desc": "训练主属性 +10%、副属性 +5%"},
    99022: {"name": "强化·营舍 Lv.6", "polarity": "buff", "desc": "商店全桶再 +18% PPA"},
    99033: {"name": "物超所值！", "polarity": "buff", "desc": "商店商品效果 +12%"},
    9307101: {"name": "薪火之灯·球场 Lv.6", "polarity": "buff", "desc": "队员训练出现率 +10%"},
    9307102: {"name": "薪火之灯·球场 Lv.9", "polarity": "buff", "desc": "器材暴击加成 +10%"},
}


def _is_innate_talent_white_skill(sid: int, entry: dict[str, Any]) -> bool:
    """判定是否为角色局外天赋树 / 升星强化 / 圣山天赋自带的白色天赋（非剧本内获得技能）。"""
    # skill_catalog 中 6100101~7900103 全为角色/升星/通用/定位/圣山天赋自带白技能（pt_cost=None），
    # 剧本内可学白色技能位于 200101~210540（pt_cost=10/20），连携战术位于 4000010~4000172。
    if 6000000 <= sid < 8000000:
        return True
    try:
        quality = int(entry.get("quality") or 1)
    except (TypeError, ValueError):
        quality = 1
    rarity = str(entry.get("rarity") or "白").strip() or "白"
    if (rarity == "白" or quality <= 1) and entry.get("pt_cost") is None:
        name = str(entry.get("name") or "")
        if "天赋" in name or "升星强化" in name or "升星通用" in name:
            return True
    return False


def _build_live_states(st: dict[str, Any]) -> list[dict[str, Any]]:
    """将实时状态机中的 active_states + state_rounds 整理为玩家可读的 Buff/Debuff 列表。"""
    raw_states = st.get("active_states") or ()
    raw_rounds = st.get("state_rounds") or {}
    catalog = _get_states_catalog()
    out: list[dict[str, Any]] = []
    seen: set[int] = set()
    for raw_sid in raw_states:
        try:
            sid = int(raw_sid)
        except (TypeError, ValueError):
            continue
        # 过滤非法 ID、底层常驻锚点与 9900000+ 内部/建筑/雪灯祭/温度系统状态（面板已有专属展示）
        if sid <= 0 or sid >= 9900000 or sid in _LIVE_STATE_HIDDEN_IDS or sid in seen:
            continue
        seen.add(sid)
        rounds_val = raw_rounds.get(sid, raw_rounds.get(str(sid)))
        if rounds_val is not None:
            try:
                rounds_val = int(rounds_val)
            except (TypeError, ValueError):
                rounds_val = None

        meta = catalog.get(sid)
        if meta is not None:
            show_in_ui = bool(meta.get("show_in_ui", True))
            is_illness = bool(meta.get("is_illness", False))
            desc = str(meta.get("description") or "").strip()
            effects = meta.get("effects") or []
            # 过滤纯内部触发/占位状态（如 305 系统解锁、385 早濑开始等既不展示也无说明的状态）
            if not show_in_ui and not is_illness and not desc:
                continue
            if not show_in_ui and not is_illness and not effects and not desc:
                continue
            polarity = (
                "buff"
                if sid in _STATE_POLARITY_BUFF_OVERRIDES
                else str(meta.get("polarity") or "buff")
            )
            name = str(meta.get("show_name") or meta.get("name") or "").strip()
            if not name:
                continue
            conflict_note = (
                str(meta.get("ui_vs_server_conflict_note") or "").strip()
                if meta.get("ui_vs_server_conflict")
                else ""
            )
        elif sid in _LIVE_STATE_EXTRA_CATALOG:
            extra = _LIVE_STATE_EXTRA_CATALOG[sid]
            is_illness = False
            polarity = str(extra.get("polarity") or "buff")
            name = str(extra.get("name") or "").strip()
            desc = str(extra.get("desc") or "").strip()
            conflict_note = ""
            if not name:
                continue
        else:
            # 无对应中文文本的未知编码状态不再以「状态#xxxx」裸编号展示给玩家
            continue

        out.append({
            "state_id": sid,
            "name": name,
            "polarity": polarity,
            "is_illness": is_illness,
            "rounds": rounds_val,
            "desc": desc,
            "conflict_note": conflict_note,
        })

    def _sort_key(item: dict[str, Any]) -> tuple[int, int, int, int]:
        pol = item["polarity"]
        group = 0 if item["is_illness"] else (1 if pol == "debuff" else (2 if pol == "special" else 3))
        r = item["rounds"]
        has_finite = 0 if (isinstance(r, int) and r > 0) else 1
        r_order = r if (isinstance(r, int) and r > 0) else 9999
        return (group, has_finite, r_order, item["state_id"])

    out.sort(key=_sort_key)
    return out


def _build_live_skills(st: dict[str, Any]) -> list[dict[str, Any]]:
    """将实时状态机中的 learned_skills 经 skill_advisor 图鉴翻译为品质有序列表（自动隐藏角色局外自带白天赋）。"""
    raw_skills = st.get("learned_skills") or ()
    out: list[dict[str, Any]] = []
    seen: set[int] = set()
    for raw_sid in raw_skills:
        try:
            sid = int(raw_sid)
        except (TypeError, ValueError):
            continue
        if sid <= 0 or sid in seen:
            continue
        seen.add(sid)
        entry = skill_advisor.get_skill_entry(sid) or {}
        if _is_innate_talent_white_skill(sid, entry):
            continue
        name = str(entry.get("name") or f"技能#{sid}").strip()
        rarity = str(entry.get("rarity") or "白").strip() or "白"
        try:
            quality = int(entry.get("quality") or 1)
        except (TypeError, ValueError):
            quality = 1
        role_tag = str(entry.get("role_tag") or "").strip()
        desc = str(entry.get("short_desc") or entry.get("desc") or "").strip()
        out.append({
            "skill_id": sid,
            "name": name,
            "rarity": rarity,
            "quality": quality,
            "role_tag": role_tag,
            "desc": desc,
            "is_action": bool(entry.get("is_action_card", False)),
        })
    out.sort(key=lambda x: (-x["quality"], x["skill_id"]))
    return out


def _build_live_shop_and_gasha(st: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """汇总实时商店货架与扭蛋池速览（含雪原有效词条翻译）。"""
    import hud_badges

    store_out: list[dict[str, Any]] = []
    for raw_it in st.get("store_items") or ():
        if not isinstance(raw_it, dict):
            continue
        iid = _safe_int(raw_it.get("id"), 0)
        if iid <= 0:
            continue
        meta = ev_primitives.get_store_item_meta(iid, st) or {}
        raw_name = str(meta.get("name") or f"商品#{iid}")
        disp_name = ev_primitives.clean_store_item_display_name(raw_name) or raw_name
        orig_p = raw_it.get("orig_price")
        item_rarity = hud_badges.resolve_store_item_rarity(iid, name=disp_name, state=st)
        store_out.append({
            "id": iid,
            "name": disp_name,
            "num": _safe_int(raw_it.get("num"), 0),
            "price": _safe_int(raw_it.get("price"), 0),
            "orig_price": _opt_int(orig_p),
            "frozen": bool(raw_it.get("frozen", False)),
            "restock_pct": _safe_int(raw_it.get("restock_effect_pct"), 0),
            "rarity": item_rarity,
        })

    gasha_items: list[dict[str, Any]] = []
    for raw_g in st.get("gashapon_list") or ():
        if not isinstance(raw_g, dict):
            continue
        cid = _safe_int(raw_g.get("cfg_id"), 0)
        idx = _safe_int(raw_g.get("idx"), 0)
        trans_ids = raw_g.get("trans_id_list") or []
        label = ""
        detail = ""
        score = 0
        try:
            _eff_id, eff_entry, _is_blz = ev_primitives.resolve_blizzard_gasha_effective_entry(
                cid,
                state=st,
                trans_id_list=trans_ids,
            )
            if isinstance(eff_entry, dict):
                label = str(eff_entry.get("short") or eff_entry.get("tag") or "").strip()
                detail = str(eff_entry.get("tag") or "").strip()
                score = _safe_int(eff_entry.get("score"), 0)
        except Exception:
            pass
        if not label:
            base_id, _tier = ev_primitives.normalize_gashapon_cfg_id(cid)
            note = coach_catalogs.GASHAPON_CFG_NOTES.get(cid) or coach_catalogs.GASHAPON_CFG_NOTES.get(base_id)
            if isinstance(note, dict):
                label = str(note.get("short") or note.get("tag") or "").strip()
                detail = str(note.get("tag") or "").strip()
                score = _safe_int(note.get("score"), 0)
        if not label:
            label = f"扭蛋#{cid}" if cid > 0 else f"货架#{idx}"
        gasha_items.append({
            "idx": idx,
            "cfg_id": cid,
            "name": label,
            "detail": detail if detail != label else "",
            "score": score,
            "price": _safe_int(raw_g.get("price"), 0),
            "mates": _safe_int(raw_g.get("mates"), 0),
        })

    gasha_out = {
        "items": gasha_items,
        "is_continue": bool(st.get("gasha_is_continue", False)),
        "is_special": bool(st.get("gasha_is_special", False)),
        "select_cnt": _safe_int(st.get("gasha_select_cnt"), 0),
        "refresh_cnt": _safe_int(st.get("gasha_refresh_cnt"), 0),
        "refresh_price": _safe_int(st.get("gasha_refresh_price"), 0),
        "group_refresh_cnt": _opt_int(st.get("gasha_group_refresh_cnt")),
    }
    return store_out, gasha_out


def _parse_account_diamonds() -> dict[str, str]:
    res = {"diamonds": "", "trust_level": "10 级", "updated_at": ""}
    if not os.path.exists(ACCOUNT_STATE_MD):
        return res
    try:
        with open(ACCOUNT_STATE_MD, encoding="utf-8") as f:
            text = f.read()
        m_dia = re.search(r"\*\*钻石\*\*\s*\|\s*\*\*([0-9,]+)\*\*", text)
        if m_dia:
            res["diamonds"] = m_dia.group(1)
        m_upd = re.search(r"\*\*最后更新\*\*[：:]\s*([0-9\-]+)", text)
        if m_upd:
            res["updated_at"] = m_upd.group(1)
    except Exception:
        pass
    return res


def _parse_run_date_label(
    run_id: str,
    log_name: str = "",
    *,
    end_log: str = "",
    ended_at: str = "",
    started_at: str = "",
) -> str:
    for ts in (ended_at, started_at):
        s = str(ts or "").strip()
        m_ts = re.match(r"(\d{2})-(\d{2})\s+(\d{2}):(\d{2})", s)
        if m_ts:
            return f"{m_ts.group(1)}-{m_ts.group(2)} {m_ts.group(3)}:{m_ts.group(4)}"
    rid = str(run_id or "")
    lg = str(log_name or "")
    elg = str(end_log or "")
    # 无真实行级时间戳的旧跨日志归档：优先取完赛所在日志名的时间（比开局日志更接近完赛时刻）
    if elg and elg != lg:
        m_end = re.match(r"(\d{2})_(\d{2})___(\d{2})_(\d{2})", elg)
        if m_end:
            return f"{m_end.group(1)}-{m_end.group(2)} {m_end.group(3)}:{m_end.group(4)}"
    if "__to__" in rid:
        right = rid.split("__to__", 1)[1]
        m_end = re.match(r"(\d{2})_(\d{2})___(\d{2})_(\d{2})", right)
        if m_end:
            return f"{m_end.group(1)}-{m_end.group(2)} {m_end.group(3)}:{m_end.group(4)}"
    src = rid or lg
    m = re.match(r"(\d{2})_(\d{2})___(\d{2})_(\d{2})", src)
    if m:
        return f"{m.group(1)}-{m.group(2)} {m.group(3)}:{m.group(4)}"
    return src[:16]


def _parse_run_sort_key(
    run_id: str,
    log_name: str = "",
    run_index: int = 0,
    *,
    end_log: str = "",
    ended_at: str = "",
    started_at: str = "",
) -> tuple:
    return analyzer.parse_archive_sort_key(
        run_id,
        log_name,
        end_log=end_log,
        run_index=run_index,
        ended_at=ended_at,
        started_at=started_at,
    )


def _extract_main_name(lineup: str) -> str:
    if not lineup:
        return "未知"
    s = lineup.strip()
    m = re.match(r"⭐?\s*([^+/\s(（]+)", s)
    return m.group(1) if m else s.split("+")[0].replace("⭐", "").strip()


_BLIZZARD_PASSTHROUGH_KEYS = (
    "final_temperature",
    "final_temperature_tier",
    "building_levels",
    "building_levels_by_mat",
    "building_total_level",
    "building_milestone_rounds",
    "has_lamp",
    "lamp_trammel",
    "lamp_awake_level",
    "lamp_break_level",
    "lamp_max_turn",
    "lamp_max_round",
    "witch_burst_triggered",
    "normal_store_buy_cnt",
    "blizzard_events",
    "blizzard_pass_count",
    "blizzard_great_count",
    "blizzard_fail_count",
    "blizzard_total_count",
)

_COLD_RESIST_SUMMARY_KEYS = (
    "note_cold_resist_stars",
    "note_cold_resist_carry_stars",
    "note_cold_resist_carry_count",
    "note_cold_resist_trigger_stars",
    "note_cold_resist_trigger_count",
    "note_cold_resist_settle_count",
    "note_cold_resist_skill_level",
)

_EXTRA_SCENARIO_SUMMARY_KEYS = (
    "note_extra_scenario_carry_stars",
    "note_extra_scenario_trigger_stars",
    "note_extra_scenario_trigger_count",
)


def _opt_int(val: Any) -> Optional[int]:
    if val is None or val == "" or isinstance(val, bool):
        return None
    try:
        return int(val)
    except (TypeError, ValueError):
        return None


def _safe_int(val: Any, default: int = 0) -> int:
    out = _opt_int(val)
    return default if out is None else out


def _normalize_scenario_meta(src: dict) -> dict[str, Any]:
    raw_ch = _opt_int(src.get("chapter_cfg_id"))
    ch_id = raw_ch if raw_ch and raw_ch > 0 else 5
    is_blizzard = (ch_id in (6, 7)) or bool(src.get("is_blizzard"))
    raw_season = _opt_int(src.get("season_id"))
    season_id = raw_season if raw_season and raw_season > 0 else (2 if is_blizzard else 1)
    raw_mode = str(src.get("mode_label") or "").strip()
    if raw_mode:
        mode_label = raw_mode
    elif ch_id == 6:
        mode_label = "雪原大师"
    elif ch_id == 7:
        mode_label = "雪原普通"
    else:
        mode_label = "东部"
    return {
        "chapter_cfg_id": ch_id,
        "season_id": season_id,
        "is_blizzard": is_blizzard,
        "mode_label": mode_label,
    }


def _normalize_blizzard_field(key: str, val: Any) -> Any:
    if key in ("final_temperature", "lamp_max_turn", "lamp_max_round"):
        return _opt_int(val)
    if key == "final_temperature_tier":
        return str(val or "")
    if key in ("building_levels", "building_levels_by_mat", "building_milestone_rounds"):
        return dict(val) if isinstance(val, dict) else {}
    if key in ("has_lamp", "witch_burst_triggered"):
        return bool(val)
    if key in ("blizzard_events", "building_upgrade_events"):
        return list(val) if isinstance(val, list) else []
    return _safe_int(val, 0)


def _extract_blizzard_fields(
    src: dict,
    *,
    include_defaults: bool = False,
    include_detail: bool = False,
) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key in _BLIZZARD_PASSTHROUGH_KEYS:
        if include_defaults or key in src:
            out[key] = _normalize_blizzard_field(key, src.get(key))
    if include_defaults and "blizzard_total_count" not in src and out.get("blizzard_events"):
        out["blizzard_total_count"] = len(out["blizzard_events"])
    if include_detail and (include_defaults or "building_upgrade_events" in src):
        out["building_upgrade_events"] = _normalize_blizzard_field(
            "building_upgrade_events",
            src.get("building_upgrade_events"),
        )
    return out


def _extract_note_scenario_fields(
    src: dict,
    *,
    include_detail: bool = False,
) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key in _COLD_RESIST_SUMMARY_KEYS:
        if key in src:
            val = src.get(key)
            if key == "note_cold_resist_stars":
                out[key] = list(val) if isinstance(val, list) else []
            elif key == "note_cold_resist_skill_level":
                out[key] = _opt_int(val)
            else:
                out[key] = _safe_int(val, 0)
    for key in _EXTRA_SCENARIO_SUMMARY_KEYS:
        if key in src:
            out[key] = _safe_int(src.get(key), 0)
    if include_detail:
        if "note_cold_resist_events" in src or any(k in src for k in _COLD_RESIST_SUMMARY_KEYS):
            ev = src.get("note_cold_resist_events")
            out["note_cold_resist_events"] = list(ev) if isinstance(ev, list) else []
        if "note_extra_scenario_events" in src or any(k in src for k in _EXTRA_SCENARIO_SUMMARY_KEYS):
            ev = src.get("note_extra_scenario_events")
            out["note_extra_scenario_events"] = list(ev) if isinstance(ev, list) else []
    return out


class DashboardEngine:
    """带文件 mtime 感知的本地作战室聚合引擎。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.head_map = _build_head_map()
        self.equip_icon_map = _build_equip_icon_map()
        self.chars, self.rules, self.rel_scores, self.entries_catalog = note_advisor.load_static_db()
        self.equip_db, _, _ = equipment_advisor.load_equip_data()

        self.name_to_char_id: dict[str, int] = {}
        for cid, c in self.chars.items():
            for alias in (
                c.get("short_name"),
                c.get("show_name"),
                *(c.get("aliases") or []),
            ):
                if alias:
                    self.name_to_char_id[str(alias).strip()] = cid

        self._runs_cache: list[dict] = []
        self._runs_by_id: dict[str, dict] = {}
        self._runs_mtime: float = -1.0
        self._runs_fp: Optional[tuple[str, int, int]] = None
        self._planner_sd_fp: Optional[tuple[str, int, int]] = None
        self._planner_sd_cache: tuple[list[dict], dict, Optional[int]] = ([], {}, None)
        self._archive_index: dict[str, str] = {}
        self._archive_file_sigs: dict[str, tuple[int, int, str]] = {}
        self._archive_dir_mtime: float = -1.0
        self._run_detail_lock = threading.Lock()
        self._run_detail_cache: OrderedDict[str, tuple[tuple, bytes]] = OrderedDict()
        self._run_detail_cache_max: int = 64
        self._compat_lock = threading.Lock()
        self._compat_cache_gen: int = 0
        self._compat_cache_key: Optional[tuple] = None
        self._compat_json_bytes: Optional[bytes] = None
        self._pool_sync_lock = threading.Lock()
        self._profile_sync_lock = threading.RLock()
        self._rebuilding_profile_caches: bool = False
        self._snapshot_stale: bool = False
        self.last_profile_revision: int = profile_store.get_profile_revision(base_dir=_base_override())
        global _ACTIVE_ENGINE, last_profile_revision
        _ACTIVE_ENGINE = self
        last_profile_revision = self.last_profile_revision
        self._live_scan_start_lock = threading.RLock()
        self._live_scan_lock = threading.RLock()
        self._equip_live_scan: dict[str, Any] = {
            "active": False,
            "finalizing": False,
            "stop_event": None,
            "thread": None,
            "session": None,
            "pipeline": None,
            "lease_token": None,
            "finalized": False,
            "started_at": 0.0,
            "finished_at": 0.0,
            "before_cfgs": set(),
            "status": None,
            "auto_stopped": False,
            "last_error": "",
            "commit_result": None,
        }
        self._note_live_scan: dict[str, Any] = {
            "active": False,
            "finalizing": False,
            "stop_event": None,
            "thread": None,
            "session": None,
            "pipeline": None,
            "lease_token": None,
            "finalized": False,
            "started_at": 0.0,
            "finished_at": 0.0,
            "before_own": 0,
            "before_borrowed": 0,
            "status": None,
            "auto_stopped": False,
            "auto_stop_reason": "",
            "last_error": "",
            "commit_result": None,
        }
        self._roster_live_scan: dict[str, Any] = {
            "active": False,
            "finalizing": False,
            "stop_event": None,
            "thread": None,
            "session": None,
            "pipeline": None,
            "lease_token": None,
            "finalized": False,
            "started_at": 0.0,
            "finished_at": 0.0,
            "auto_stopped": False,
            "last_error": "",
            "commit_result": None,
        }
        self.docs_dir: Optional[str] = None
        self.log_dir: Optional[str] = None
        self.strategy_name: str = "training_flow"
        self._auto_sync_lock = threading.Lock()
        self._sync_meta_lock = threading.Lock()
        self._runs_rev: int = 0
        self._battles_rev: int = 0
        self._pools_rev: int = 0
        self._auto_syncing: bool = False
        self._last_sync_event: Optional[dict[str, Any]] = None

    def set_game_dirs(self, docs_dir: Optional[str] = None, log_dir: Optional[str] = None) -> None:
        if docs_dir:
            self.docs_dir = docs_dir
        if log_dir:
            self.log_dir = log_dir

    def _char_pos_code(self, cid: Optional[int]) -> str:
        if not cid or cid not in self.chars:
            return ""
        bp = str(self.chars[cid].get("best_pos") or "").strip()
        return bp.split()[0] if bp else ""

    def _resolve_char_id(self, name: str) -> Optional[int]:
        if not name:
            return None
        if name in self.name_to_char_id:
            return self.name_to_char_id[name]
        for k, cid in self.name_to_char_id.items():
            if name in k or k in name:
                return cid
        return None

    def _get_runs_enriched(self) -> list[dict]:
        runs_file = _get_detailed_runs_file()
        mt = _file_mtime(runs_file)
        fp = _file_fingerprint(runs_file)
        with self._lock:
            if mt == self._runs_mtime and fp == self._runs_fp and self._runs_cache:
                return self._runs_cache

            raw = _safe_read_json(runs_file, [])
            if not isinstance(raw, list):
                raw = []

            enriched = []
            for idx, r in enumerate(raw):
                main_name = _extract_main_name(str(r.get("lineup") or ""))
                cid = self._resolve_char_id(main_name)
                pos = self._char_pos_code(cid)
                run_id = str(r.get("run_id") or f"run_{idx}")
                fstats = r.get("final_stats") or {}
                pmax = r.get("prop_max") or {}
                stats_clean = {str(sid): int(fstats.get(str(sid), fstats.get(sid, 0)) or 0) for sid in STAT_IDS}
                caps_clean = {str(sid): int(pmax.get(str(sid), pmax.get(sid, 1500)) or 1500) for sid in STAT_IDS}

                log_name = str(r.get("log") or "")
                end_log = str(r.get("end_log") or log_name)
                run_index = int(r.get("run_index") or 0)
                started_at = str(r.get("started_at") or "")
                ended_at = str(r.get("ended_at") or "")
                scenario_meta = _normalize_scenario_meta(r)

                entry = {
                    "seq_no": int(r.get("seq_no") or (idx + 1)),
                    "run_id": run_id,
                    "date_label": _parse_run_date_label(
                        run_id,
                        log_name,
                        end_log=end_log,
                        ended_at=ended_at,
                        started_at=started_at,
                    ),
                    "log": log_name,
                    "end_log": end_log,
                    "run_index": run_index,
                    "started_at": started_at,
                    "ended_at": ended_at,
                    "time_estimated": not bool(ended_at or started_at),
                    **scenario_meta,
                    "final_rank": int(r.get("final_rank") or 0),
                    "lineup": r.get("lineup", ""),
                    "main_name": main_name,
                    "main_char_id": cid,
                    "main_pos": pos,
                    "main_head": _head_url(cid, self.head_map),
                    "final_stats": stats_clean,
                    "prop_max": caps_clean,
                    "stat_sum": int(r.get("stat_sum") or sum(stats_clean.values())),
                    "min_stat": int(r.get("min_stat") or (min(stats_clean.values()) if stats_clean else 0)),
                    "max_stat": int(r.get("max_stat") or (max(stats_clean.values()) if stats_clean else 0)),
                    "capped_stats": list(r.get("capped_stats") or []),
                    "short_stats": list(r.get("short_stats") or []),
                    "mgr_explosive": int(r.get("mgr_explosive") or 0),
                    "mgr_max_explosive": int(r.get("mgr_max_explosive") or 0),
                    "equip_max_turns": r.get("equip_max_turns") or {},
                    "crit_equip_total": int(r.get("crit_equip_total") or 0),
                    "crit_maxed_total": int(r.get("crit_maxed_total") or 0),
                    "crit_maxed_by_t12": int(r.get("crit_maxed_by_t12") or 0),
                    "crit_maxed_by_t15": int(r.get("crit_maxed_by_t15") or 0),
                    "focus_levels": r.get("focus_levels") or {},
                    "train_count": int(r.get("train_count") or 0),
                    "coach_match_pct": float(r.get("coach_match_pct") or 0.0),
                    "coach_top2_pct": float(r.get("coach_top2_pct") or 0.0),
                    "avg_turn_ev_loss": float(r.get("avg_turn_ev_loss") or 0.0),
                    "train_expected_stat_sum": float(r.get("train_expected_stat_sum") or 0.0),
                    "train_actual_stat_est_sum": float(r.get("train_actual_stat_est_sum") or 0.0),
                    "train_luck_diff": float(r.get("train_luck_diff") or 0.0),
                    "train_fail_count": int(r.get("train_fail_count") or 0),
                    "train_luck_turns": int(r.get("train_luck_turns") or 0),
                    "train_bingo_count": int(r.get("train_bingo_count") or 0),
                    "train_coop_turns": int(r.get("train_coop_turns") or 0),
                    "train_bingo_pct": float(r.get("train_bingo_pct") or 0.0),
                    "weekend_count": int(r.get("weekend_count") or 0),
                    "weekend_match_pct": float(r.get("weekend_match_pct") or 0.0),
                    "store_buys": int(r.get("store_buys") or 0),
                    "slot_machines": int(r.get("slot_machines") or 0),
                    "slot_success_count": int(r.get("slot_success_count") or 0),
                    "slot_fail_count": int(r.get("slot_fail_count") or 0),
                    "note_egg_seen": r.get("note_egg_seen") if r.get("note_egg_seen") is not None else None,
                    "note_egg_seen_count": int(r.get("note_egg_seen_count") or 0),
                    "note_egg_picked_count": int(r.get("note_egg_picked_count") or 0),
                    "note_egg_rounds": list(r.get("note_egg_rounds") or []),
                    "note_scores": list(r.get("note_scores") or []),
                    "note_ranks": list(r.get("note_ranks") or []),
                    "note_superpower_stars": list(r.get("note_superpower_stars") or []),
                    "note_superpower_carry_stars": r.get("note_superpower_carry_stars") if "note_superpower_carry_stars" in r else None,
                    "note_superpower_carry_count": int(r.get("note_superpower_carry_count") or 0),
                    "note_superpower_trigger_stars": r.get("note_superpower_trigger_stars") if "note_superpower_trigger_stars" in r else None,
                    "note_superpower_trigger_count": int(r.get("note_superpower_trigger_count") or 0),
                    "note_superpower_stat_gain": int(r.get("note_superpower_stat_gain") or 0),
                    "note_superpower_settle_count": int(r.get("note_superpower_settle_count") or 0),
                }
                entry.update(_extract_blizzard_fields(r, include_defaults=scenario_meta["is_blizzard"]))
                entry.update(_extract_note_scenario_fields(r, include_detail=False))
                enriched.append(entry)

            # 统一按真实对局时间升序排列（修复历史补扫日志与跨日志 seq_no 乱序），并重编展示序号
            enriched.sort(
                key=lambda x: _parse_run_sort_key(
                    x["run_id"],
                    x.get("log", ""),
                    int(x.get("run_index") or 0),
                    end_log=str(x.get("end_log") or ""),
                    ended_at=str(x.get("ended_at") or ""),
                    started_at=str(x.get("started_at") or ""),
                )
            )
            for i, item in enumerate(enriched, start=1):
                item["seq_no"] = i
            self._runs_cache = enriched
            self._runs_by_id = {item["run_id"]: item for item in enriched}
            self._runs_mtime = mt
            self._runs_fp = fp
            return enriched

    def _get_archive_index(self) -> dict[str, str]:
        archive_dir = _get_archive_dir()
        mt = _file_mtime(archive_dir)
        with self._lock:
            if mt == self._archive_dir_mtime and self._archive_index:
                return self._archive_index
            idx: dict[str, str] = {}
            seen_paths: set[str] = set()
            if os.path.isdir(archive_dir):
                try:
                    with os.scandir(archive_dir) as it:
                        for entry in it:
                            if not entry.name.endswith(".json") or not entry.is_file():
                                continue
                            fp = entry.path
                            seen_paths.add(fp)
                            base = os.path.splitext(entry.name)[0]
                            idx[base] = fp
                            try:
                                st = entry.stat()
                                sig_key = (int(st.st_mtime_ns), int(st.st_size))
                            except OSError:
                                continue
                            cached_sig = self._archive_file_sigs.get(fp)
                            if cached_sig and cached_sig[0] == sig_key[0] and cached_sig[1] == sig_key[1]:
                                parsed_rid = cached_sig[2]
                            else:
                                parsed_rid = ""
                                try:
                                    with open(fp, encoding="utf-8") as f:
                                        head_txt = f.read(512)
                                    m = re.search(r'"run_id"\s*:\s*"([^"]+)"', head_txt)
                                    if m:
                                        parsed_rid = m.group(1)
                                except Exception:
                                    pass
                                self._archive_file_sigs[fp] = (sig_key[0], sig_key[1], parsed_rid)
                            if parsed_rid:
                                idx[parsed_rid] = fp
                except OSError:
                    pass
            # 清理已被删除的旧归档缓存项
            for old_fp in list(self._archive_file_sigs.keys()):
                if old_fp not in seen_paths:
                    self._archive_file_sigs.pop(old_fp, None)
            self._archive_index = idx
            self._archive_dir_mtime = mt
            return idx

    def _resolve_archive_path(self, run_id: str, summary: Optional[dict]) -> Optional[str]:
        """优先 O(1) 直达 archive/<run_id>.json，仅当旧命名不匹配时回退增量目录索引。"""
        archive_dir = _get_archive_dir()
        if run_id and "/" not in run_id and "\\" not in run_id and ".." not in run_id:
            direct_fp = os.path.join(archive_dir, f"{run_id}.json")
            if os.path.isfile(direct_fp):
                return direct_fp
        idx = self._get_archive_index()
        fp = idx.get(run_id)
        if not fp and summary:
            # 兼容跨日志命名
            for k, path in idx.items():
                if run_id in k or (summary.get("log") and summary["log"].replace("___log.txt", "") in k):
                    fp = path
                    break
        return fp

    def invalidate_caches(self) -> None:
        with self._lock:
            self._runs_mtime = -1.0
            self._runs_fp = None
            self._runs_cache = []
            self._runs_by_id = {}
            self._planner_sd_fp = None
            self._planner_sd_cache = ([], {}, None)
            self._archive_dir_mtime = -1.0
            self._archive_index = {}
            self._archive_file_sigs.clear()
            self._compat_cache_gen += 1
            self.equip_db, _, _ = equipment_advisor.load_equip_data(force_reload=True)
        with self._compat_lock:
            self._compat_cache_key = None
            self._compat_json_bytes = None
        with self._run_detail_lock:
            self._run_detail_cache.clear()

    def _mark_profile_cache_stale(self) -> None:
        with self._profile_sync_lock:
            if self._rebuilding_profile_caches:
                return
            self._snapshot_stale = True
            self.invalidate_caches()

    def invalidate_profile_caches(self, rebuild_snapshot: bool = True) -> None:
        """切号或跨进程版本变化时清空全量内存缓存并按需重建共享 snapshot.js。"""
        global last_profile_revision
        with self._profile_sync_lock:
            if self._rebuilding_profile_caches:
                return
            self._rebuilding_profile_caches = True
            try:
                _clear_advisor_profile_caches()
                self.invalidate_caches()
                cur_rev = profile_store.get_profile_revision(base_dir=_base_override())
                self.last_profile_revision = cur_rev
                last_profile_revision = cur_rev
                self._snapshot_stale = not bool(rebuild_snapshot)
                self._record_sync_revision(
                    runs=True,
                    battles=True,
                    pools=True,
                    event={"kind": "profile", "label": "已切换账号并刷新视图"},
                )
                if rebuild_snapshot:
                    try:
                        export_static_snapshot(self)
                    except Exception:
                        pass
            finally:
                self._rebuilding_profile_caches = False

    def check_profile_revision(self, *, rebuild_snapshot: bool = True) -> bool:
        """检测 profiles.json 跨进程变更；若版本号变化或快照已标脏则自动刷缓存。"""
        cur_rev = profile_store.get_profile_revision(base_dir=_base_override())
        if cur_rev != self.last_profile_revision or (rebuild_snapshot and self._snapshot_stale):
            self.invalidate_profile_caches(rebuild_snapshot=rebuild_snapshot)
            return True
        return False

    @staticmethod
    def _pool_business_digest(path: str) -> str:
        """计算本地池文件的业务内容摘要（忽略仅随日志追加变动的 scanned_logs）。"""
        raw = _safe_read_json(path, None)
        if not isinstance(raw, dict):
            return ""
        trimmed = {k: v for k, v in raw.items() if k != "scanned_logs"}
        try:
            return json.dumps(trimmed, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        except Exception:
            return ""

    def sync_local_pools(
        self,
        docs_dir: Optional[str] = None,
        log_dir: Optional[str] = None,
        force_rescan: bool = False,
    ) -> dict[str, Any]:
        """从本地游戏存档 (ob_*) 与近期日志增量同步已有角色、笔记池与器材池。"""
        with self._pool_sync_lock:
            note_pool_file = _get_note_pool_file()
            equip_pool_file = _get_equip_pool_file()
            before_note_dig = self._pool_business_digest(note_pool_file)
            before_equip_dig = self._pool_business_digest(equip_pool_file)
            res: dict[str, Any] = {
                "ok": False,
                "owned_actors": 0,
                "own_notes": 0,
                "owned_equips": 0,
                "changed": False,
            }
            try:
                note_pool = note_advisor.sync_note_and_actor_pool(
                    self.chars,
                    self.entries_catalog,
                    force_rescan=force_rescan,
                    docs_dir=docs_dir,
                    log_dir=log_dir,
                )
                res["owned_actors"] = len(note_pool.get("owned_actors") or [])
                res["own_notes"] = len(note_pool.get("own_notes") or {})
                res["ok"] = True
            except Exception as e:
                res["note_error"] = str(e)

            try:
                equip_pool = equipment_advisor.sync_equip_pool(
                    docs_dir=docs_dir,
                    log_dir=log_dir,
                    force_rescan=force_rescan,
                )
                res["owned_equips"] = len(equip_pool.get("owned_cards") or {})
            except Exception as e:
                res["equip_error"] = str(e)

            after_note_dig = self._pool_business_digest(note_pool_file)
            after_equip_dig = self._pool_business_digest(equip_pool_file)
            pools_changed = bool(
                force_rescan
                or before_note_dig != after_note_dig
                or before_equip_dig != after_equip_dig
            )
            res["changed"] = pools_changed
            if pools_changed:
                self.invalidate_caches()
            return res

    def _resolve_active_game_dirs(
        self,
        docs_dir: Optional[str] = None,
        log_dir: Optional[str] = None,
    ) -> tuple[Optional[str], Optional[str]]:
        active_docs = docs_dir or self.docs_dir
        active_logs = log_dir or self.log_dir
        if not active_docs or not active_logs:
            try:
                r_docs, r_logs = platform_compat.resolve_game_dirs(interactive_on_missing=False)
                if not active_docs and r_docs:
                    active_docs = r_docs
                if not active_logs and r_logs:
                    active_logs = r_logs
                self.set_game_dirs(active_docs, active_logs)
            except Exception:
                pass
        return active_docs, active_logs

    def get_sync_meta(self) -> dict[str, Any]:
        """返回极轻量的同步版本元数据（供 /api/live 驱动前端无感刷新，无扫盘开销）。"""
        self.check_profile_revision(rebuild_snapshot=True)
        bdir = getattr(self, "battles_dir", None) or _get_battles_dir()
        battles_idx = os.path.join(bdir, "index.json")
        pools_mtime = max(
            _file_mtime(_get_note_pool_file()),
            _file_mtime(_get_equip_pool_file()),
            _file_mtime(_get_roster_pool_file()),
        )
        active_info = profile_store.get_active_profile_info(base_dir=_base_override())
        with self._sync_meta_lock:
            last_ev = dict(self._last_sync_event) if isinstance(self._last_sync_event, dict) else None
            return {
                "runs_rev": int(self._runs_rev),
                "battles_rev": int(self._battles_rev),
                "pools_rev": int(self._pools_rev),
                "profile_rev": int(self.last_profile_revision),
                "profile_id": str(active_info.get("profile_id") or profile_store.DEFAULT_PROFILE_ID),
                "role_id": str(active_info.get("role_id") or ""),
                "runs_mtime": round(_file_mtime(_get_detailed_runs_file()), 3),
                "battles_mtime": round(_file_mtime(battles_idx), 3),
                "pools_mtime": round(pools_mtime, 3),
                "syncing": bool(self._auto_syncing),
                "last_event": last_ev,
            }

    def _record_sync_revision(
        self,
        *,
        runs: bool = False,
        battles: bool = False,
        pools: bool = False,
        event: Optional[dict[str, Any]] = None,
    ) -> None:
        with self._sync_meta_lock:
            if runs:
                self._runs_rev += 1
            if battles:
                self._battles_rev += 1
            if pools:
                self._pools_rev += 1
            if event is not None:
                self._last_sync_event = dict(event)

    def notify_pool_updated(self, event: Optional[dict[str, Any]] = None) -> None:
        """供同进程宿主（如桌面启动器自动收录彩笔记）通知作战室刷新池缓存与版本号。"""
        self.invalidate_caches()
        self._record_sync_revision(pools=True, event=event)

    def _export_snapshot_async(self) -> None:
        def _job() -> None:
            try:
                export_static_snapshot(self)
            except Exception:
                pass

        threading.Thread(target=_job, daemon=True, name="lqsn-snapshot-export").start()

    def _count_cached_battles(self) -> int:
        bdir = getattr(self, "battles_dir", None) or _get_battles_dir()
        idx_path = os.path.join(bdir, "index.json")
        raw = _safe_read_json(idx_path, {})
        if isinstance(raw, dict) and isinstance(raw.get("battles"), list):
            return len(raw["battles"])
        return 0

    def sync_runs_incremental(
        self,
        docs_dir: Optional[str] = None,
        log_dir: Optional[str] = None,
        strategy_name: Optional[str] = None,
        *,
        async_snapshot: bool = True,
    ) -> dict[str, Any]:
        """育成完赛触发的定向增量同步：仅刷新变化日志归档与本地角色/笔记/器材池。"""
        with self._auto_sync_lock:
            with self._sync_meta_lock:
                self._auto_syncing = True
            try:
                active_docs, active_logs = self._resolve_active_game_dirs(docs_dir=docs_dir, log_dir=log_dir)
                runs_file = _get_detailed_runs_file()
                prev_count = len(self._get_runs_enriched())
                prev_mtime = _file_mtime(runs_file)
                runs_scanned = False
                runs_total = prev_count
                new_runs = 0
                runs_error = ""

                if active_logs and os.path.isdir(active_logs):
                    try:
                        import analyzer as _az

                        _az.LOG_DIR = active_logs
                        runs = _az.extract_all_runs(
                            strategy_name=(strategy_name or "auto"),
                            force_rebuild=False,
                            log_dir=active_logs,
                        )
                        runs_scanned = True
                        runs_total = len(runs or [])
                        new_runs = max(0, runs_total - prev_count)
                    except Exception as e:
                        runs_error = str(e)

                sync_info = self.sync_local_pools(docs_dir=active_docs, log_dir=active_logs)
                new_mtime = _file_mtime(runs_file)
                runs_changed = bool(new_runs > 0 or (new_mtime > 0 and new_mtime != prev_mtime))
                pools_changed = bool(sync_info.get("changed", False))
                if not runs_scanned:
                    runs_total = len(self._get_runs_enriched())

                snapshot_missing = not os.path.isfile(os.path.join(DASHBOARD_DATA_DIR, "snapshot.js"))
                if runs_changed or pools_changed:
                    if new_runs > 0:
                        label = f"自动同步 +{new_runs} 局育成"
                    elif runs_changed:
                        label = "已自动同步育成记录"
                    else:
                        label = "已自动同步笔记/器材池"
                    self._record_sync_revision(
                        runs=runs_changed,
                        pools=pools_changed,
                        event={
                            "kind": "edu" if runs_changed else "pools",
                            "label": label,
                            "ts": time.strftime("%H:%M:%S"),
                            "new_runs": new_runs,
                            "new_battles": 0,
                        },
                    )
                if runs_changed or pools_changed or snapshot_missing:
                    if async_snapshot:
                        self._export_snapshot_async()
                    else:
                        try:
                            export_static_snapshot(self)
                        except Exception:
                            pass

                out: dict[str, Any] = {
                    "ok": not bool(runs_error),
                    "runs_scanned": runs_scanned,
                    "runs_total": runs_total,
                    "new_runs": new_runs,
                    "runs_changed": runs_changed,
                    "sync": sync_info,
                }
                if runs_error:
                    out["runs_error"] = runs_error
                return out
            finally:
                with self._sync_meta_lock:
                    self._auto_syncing = False

    def _explicit_battles_dir_override(self) -> Optional[str]:
        bdir_attr = getattr(self, "battles_dir", None)
        if bdir_attr:
            return bdir_attr
        if BATTLES_DIR != _DEFAULT_BATTLES_DIR:
            return BATTLES_DIR
        if DATA_DIR != _DEFAULT_DATA_DIR:
            return os.path.join(DATA_DIR, "battles")
        return None

    def sync_battles_incremental(
        self,
        docs_dir: Optional[str] = None,
        log_dir: Optional[str] = None,
    ) -> dict[str, Any]:
        """局外战斗结束触发的定向增量同步：极速扫描新战报并顺手层 2 回填注册球员库。"""
        with self._auto_sync_lock:
            with self._sync_meta_lock:
                self._auto_syncing = True
            try:
                active_docs, active_logs = self._resolve_active_game_dirs(docs_dir=docs_dir, log_dir=log_dir)
                override_bdir = self._explicit_battles_dir_override()
                bdir = override_bdir or _get_battles_dir()
                idx_path = os.path.join(bdir, "index.json")
                prev_total = self._count_cached_battles()
                prev_mtime = _file_mtime(idx_path)

                b_kwargs: dict[str, Any] = {
                    "data_dir": override_bdir,
                    "repo_root": BASE_DIR,
                }
                if active_docs:
                    b_kwargs["docs_root"] = active_docs
                if active_logs:
                    b_kwargs["log_dir"] = active_logs
                battles_info = battle_analyzer.sync_battles(**b_kwargs)

                new_total = int(battles_info.get("total") or prev_total)
                parsed_files = int(battles_info.get("parsed_files") or 0)
                new_battles = max(0, new_total - prev_total)
                new_mtime = _file_mtime(idx_path)
                changed = bool(new_battles > 0 or parsed_files > 0 or (new_mtime > 0 and new_mtime != prev_mtime))

                roster_updated = False
                if changed and active_docs:
                    try:
                        import roster_pool as _rp

                        bf_res = _rp.run_layer2_backfill_on_pool(docs_dir=active_docs)
                        roster_updated = bool(isinstance(bf_res, dict) and int(bf_res.get("updated") or 0) > 0)
                    except Exception:
                        pass

                if changed:
                    label = f"自动同步 +{new_battles} 场战报" if new_battles > 0 else "已自动同步最新战报"
                    self._record_sync_revision(
                        battles=True,
                        pools=roster_updated,
                        event={
                            "kind": "battle",
                            "label": label,
                            "ts": time.strftime("%H:%M:%S"),
                            "new_runs": 0,
                            "new_battles": new_battles,
                        },
                    )

                return {
                    "ok": bool(battles_info.get("ok", True)),
                    "total": new_total,
                    "new_battles": new_battles,
                    "parsed_files": parsed_files,
                    "changed": changed,
                    "roster_updated": roster_updated,
                    "battles": battles_info,
                }
            except Exception as e:
                return {
                    "ok": False,
                    "total": 0,
                    "new_battles": 0,
                    "parsed_files": 0,
                    "changed": False,
                    "error": str(e),
                }
            finally:
                with self._sync_meta_lock:
                    self._auto_syncing = False

    def refresh_all(
        self,
        docs_dir: Optional[str] = None,
        log_dir: Optional[str] = None,
        strategy_name: Optional[str] = None,
    ) -> dict[str, Any]:
        """网页端『重新加载』完整刷新：增量扫描新完赛战绩 + 同步角色/笔记/器材池 + 刷新缓存与离线快照。"""
        with self._auto_sync_lock:
            active_docs, active_logs = self._resolve_active_game_dirs(docs_dir=docs_dir, log_dir=log_dir)

            prev_count = len(self._get_runs_enriched())
            prev_battles_total = self._count_cached_battles()
            runs_scanned = False
            runs_total = prev_count
            new_runs = 0
            runs_error = ""

            if active_logs and os.path.isdir(active_logs):
                try:
                    import analyzer as _az

                    _az.LOG_DIR = active_logs
                    runs = _az.extract_all_runs(
                        strategy_name=(strategy_name or "auto"),
                        force_rebuild=False,
                        log_dir=active_logs,
                    )
                    runs_scanned = True
                    runs_total = len(runs or [])
                    new_runs = max(0, runs_total - prev_count)
                except Exception as e:
                    runs_error = str(e)

            sync_info = self.sync_local_pools(docs_dir=active_docs, log_dir=active_logs)
            if not runs_scanned:
                runs_total = len(self._get_runs_enriched())

            battles_info: dict[str, Any] = {}
            new_battles = 0
            try:
                override_bdir = self._explicit_battles_dir_override()
                b_kwargs: dict[str, Any] = {
                    "data_dir": override_bdir,
                    "repo_root": BASE_DIR,
                }
                if active_docs:
                    b_kwargs["docs_root"] = active_docs
                if active_logs:
                    b_kwargs["log_dir"] = active_logs
                battles_info = battle_analyzer.sync_battles(**b_kwargs)
                new_battles = max(0, int(battles_info.get("total") or prev_battles_total) - prev_battles_total)
            except Exception as e:
                battles_info = {"ok": False, "error": str(e)}

            if active_docs and (new_battles > 0 or int(battles_info.get("parsed_files") or 0) > 0):
                try:
                    import roster_pool as _rp

                    _rp.run_layer2_backfill_on_pool(docs_dir=active_docs)
                except Exception:
                    pass

            try:
                export_static_snapshot(self)
            except Exception:
                pass

            self._record_sync_revision(
                runs=bool(new_runs > 0 or runs_scanned),
                battles=bool(new_battles > 0 or int(battles_info.get("parsed_files") or 0) > 0),
                pools=bool(sync_info.get("ok")),
                event={
                    "kind": "manual",
                    "label": "手动同步完成",
                    "ts": time.strftime("%H:%M:%S"),
                    "new_runs": new_runs,
                    "new_battles": new_battles,
                },
            )

            out: dict[str, Any] = {
                "ok": True,
                "refreshed_at": time.strftime("%H:%M:%S"),
                "runs_scanned": runs_scanned,
                "runs_total": runs_total,
                "new_runs": new_runs,
                "new_battles": new_battles,
                "sync": sync_info,
                "battles": battles_info,
                "sync_meta": self.get_sync_meta(),
            }
            if runs_error:
                out["runs_error"] = runs_error
            return out

    def get_battles(self, auto_sync: bool = False) -> dict[str, Any]:
        self.check_profile_revision(rebuild_snapshot=True)
        override_bdir = self._explicit_battles_dir_override()
        b_kwargs: dict[str, Any] = {
            "data_dir": override_bdir,
            "repo_root": BASE_DIR,
            "auto_sync": auto_sync,
        }
        if self.docs_dir:
            b_kwargs["docs_root"] = self.docs_dir
        if self.log_dir:
            b_kwargs["log_dir"] = self.log_dir
        return battle_analyzer.load_battles_overview(**b_kwargs)

    def get_battle_detail(self, battle_id: str) -> Optional[dict[str, Any]]:
        bdir = getattr(self, "battles_dir", None) or _get_battles_dir()
        return battle_analyzer.load_battle_detail(battle_id, data_dir=bdir, repo_root=BASE_DIR)

    def save_battle_note(self, battle_id: str, note: str) -> dict[str, Any]:
        bdir = getattr(self, "battles_dir", None) or _get_battles_dir(ensure_parent=True)
        return battle_analyzer.save_battle_note(battle_id, note, data_dir=bdir)

    def get_battle_char_stats(self, char_id: int) -> dict[str, Any]:
        bdir = getattr(self, "battles_dir", None) or _get_battles_dir()
        return battle_analyzer.build_character_combat_stats(char_id, data_dir=bdir, repo_root=BASE_DIR)

    def _get_all_equip_metas(self) -> dict[int, dict]:
        raw = self.equip_db.get("equipments") if isinstance(self.equip_db, dict) else None
        src = raw if isinstance(raw, dict) else (self.equip_db if isinstance(self.equip_db, dict) else {})
        out: dict[int, dict] = {}
        for k, v in src.items():
            if isinstance(v, dict) and (str(k).isdigit() or str(v.get("id", "")).isdigit()):
                eid = int(v.get("id") or k)
                out[eid] = v
        return out

    def _get_equip_meta(self, cfg_id: int) -> dict:
        if isinstance(self.equip_db, dict):
            eqs = self.equip_db.get("equipments")
            if isinstance(eqs, dict):
                m = eqs.get(str(cfg_id)) or eqs.get(cfg_id)
                if isinstance(m, dict):
                    return m
            m2 = self.equip_db.get(cfg_id) or self.equip_db.get(str(cfg_id))
            if isinstance(m2, dict):
                return m2
        return {}

    def _load_effective_equip_pool(self, equip_pool: Optional[dict] = None) -> dict:
        raw = equip_pool if isinstance(equip_pool, dict) else (_safe_read_json(_get_equip_pool_file(), {}) or {})
        return equipment_advisor.apply_equip_overrides(raw, self.equip_db)

    def _trigger_cloud_push_background(self) -> None:
        """若用户已主动开启多端加密漫游，后台静默推送最新本地池（默认关闭零网络开销）。"""
        docs_dir = self.docs_dir

        def _worker() -> None:
            try:
                cloud_sync.push_if_enabled(docs_dir=docs_dir)
            except Exception:
                pass

        threading.Thread(target=_worker, name="dash-cloud-push", daemon=True).start()

    def _collect_known_friends(self, note_pool: Optional[dict] = None, equip_pool: Optional[dict] = None) -> list[str]:
        npool = note_pool if isinstance(note_pool, dict) else (_safe_read_json(_get_note_pool_file(), {}) or {})
        epool = equip_pool if isinstance(equip_pool, dict) else self._load_effective_equip_pool()
        names: set[str] = set()
        for nb in (npool.get("borrowed_notes") or {}).values():
            if isinstance(nb, dict):
                fr = str(nb.get("friend") or "").strip()
                if fr and fr != "好友助战" and not fr.startswith("v_nick_"):
                    names.add(fr)
        for rv in (npool.get("nickname_bindings") or {}).values():
            rs = str(rv or "").strip()
            if rs and rs != "好友助战" and not rs.startswith("v_nick_"):
                names.add(rs)
        for card in (epool.get("borrowed_cards") or {}).values():
            if isinstance(card, dict):
                bf = str(card.get("borrow_friend") or "").strip()
                if bf and not bf.startswith("v_nick_"):
                    names.add(bf)
        for entries in (epool.get("borrow_lenders") or {}).values():
            if isinstance(entries, list):
                for it in entries:
                    if isinstance(it, dict):
                        ln = str(it.get("lender_name") or "").strip()
                        if ln and not ln.startswith("v_nick_"):
                            names.add(ln)
        return sorted(names)

    @staticmethod
    def _build_note_buckets_status(note_pool: Optional[dict]) -> dict[str, Any]:
        npool = note_pool if isinstance(note_pool, dict) else {}
        summary = note_advisor.get_note_pool_bucket_summary(npool)
        fr = summary.get("freshness") if isinstance(summary.get("freshness"), dict) else {}
        b_map = fr.get("buckets") if isinstance(fr.get("buckets"), dict) else {}
        counts = {
            "own": int(summary.get("own_count") or 0),
            "friend": int(summary.get("friend_count") or 0),
            "guild": int(summary.get("guild_count") or 0),
        }
        labels = {"own": "我的", "friend": "好友", "guild": "协会"}
        buckets_out: dict[str, dict] = {}
        for bk in ("own", "friend", "guild"):
            binfo = b_map.get(bk) if isinstance(b_map.get(bk), dict) else {}
            st = str(binfo.get("state") or "log_only")
            buckets_out[bk] = {
                "bucket": bk,
                "label": labels[bk],
                "state": st,
                "state_label": str(binfo.get("label") or ("已核验最新" if st == "verified" else ("检测到变动" if st == "dirty" else "仅日志推算"))),
                "count": counts[bk],
                "last_sweep_mtime": float(binfo.get("last_sweep_mtime") or 0.0),
                "last_sweep_date": str(binfo.get("last_sweep_date") or ""),
            }
        return {
            "own": buckets_out["own"],
            "friend": buckets_out["friend"],
            "guild": buckets_out["guild"],
            "dual_source_count": int(summary.get("dual_source_count") or 0),
            "borrowed_total": int(summary.get("borrowed_total") or 0),
            "soft_archived_count": int(summary.get("soft_archived_count") or 0),
            "overall_state": str(fr.get("state") or "log_only"),
            "overall_label": str(fr.get("label") or "仅日志推算"),
        }

    def _compute_sync_status(
        self,
        runs: Optional[list[dict]] = None,
        note_pool: Optional[dict] = None,
        equip_pool: Optional[dict] = None,
        log_dir: Optional[str] = None,
    ) -> dict[str, Any]:
        runs_list = runs if runs is not None else self._get_runs_enriched()
        npool = note_pool if isinstance(note_pool, dict) else (_safe_read_json(_get_note_pool_file(), {}) or {})
        epool = self._load_effective_equip_pool(equip_pool)
        ld = log_dir or ""
        if not ld:
            try:
                _, ld = platform_compat.resolve_game_dirs(interactive_on_missing=False)
            except Exception:
                ld = ""
        log_dir_ok = bool(ld and os.path.isdir(ld))

        eq_sweep = float(epool.get("last_authoritative_sweep_mtime") or 0.0)
        note_sweep = float(npool.get("last_authoritative_sweep_mtime") or 0.0)
        unverified_events: list[dict] = []
        for ev in (epool.get("dirty_events") or []):
            if isinstance(ev, dict) and float(ev.get("mtime") or 0.0) > eq_sweep:
                unverified_events.append(ev)
        for ev in (npool.get("dirty_events") or []):
            if isinstance(ev, dict) and float(ev.get("mtime") or 0.0) > note_sweep:
                unverified_events.append(ev)
        unverified_events.sort(key=lambda x: float(x.get("mtime") or 0.0), reverse=True)

        dirty_reasons: list[str] = []
        for ev in unverified_events:
            lbl = str(ev.get("label") or ev.get("event") or "").strip()
            if lbl and lbl not in dirty_reasons:
                dirty_reasons.append(lbl)
            if len(dirty_reasons) >= 4:
                break

        if eq_sweep > 0.0 and note_sweep > 0.0 and not unverified_events:
            freshness = {
                "state": "verified",
                "label": "已核验最新",
                "hint": "已完成完整画面盘点，之后未检测到抽卡、分解或产新变动。",
                "dirty_reasons": [],
                "dirty_count": 0,
            }
        elif unverified_events:
            freshness = {
                "state": "dirty",
                "label": "检测到变动",
                "hint": f"检测到近期{'、'.join(dirty_reasons[:3])}，可前往「笔记与配装」跟拍对齐。",
                "dirty_reasons": dirty_reasons,
                "dirty_count": len(unverified_events),
            }
        else:
            freshness = {
                "state": "log_only",
                "label": "仅日志推算",
                "hint": "当前仅根据已上场育成日志自动推算，可在「笔记与配装」一键跟拍对齐。",
                "dirty_reasons": [],
                "dirty_count": 0,
            }

        owned_cards_map = epool.get("owned_cards") or {}
        owned_ssr_count = 0
        for cid_str, info in owned_cards_map.items():
            cid = int((info or {}).get("cfg_id") or (cid_str if str(cid_str).isdigit() else 0)) if isinstance(info, dict) else (int(cid_str) if str(cid_str).isdigit() else 0)
            meta = self._get_equip_meta(cid) if cid else {}
            rar = str(meta.get("rarity") or "").upper()
            if not rar or rar == "SSR":
                owned_ssr_count += 1

        eq_fr = dict(epool.get("freshness") or {})
        eq_fr["last_sweep_mtime"] = eq_sweep
        eq_fr["last_sweep_date"] = time.strftime("%Y-%m-%d", time.localtime(eq_sweep)) if eq_sweep > 0.0 else ""
        eq_fr["ssr_count"] = owned_ssr_count
        if eq_fr.get("state") == "dirty" and eq_fr.get("dirty_reasons"):
            eq_fr["hint"] = f"检测到近期{'、'.join(eq_fr['dirty_reasons'][:3])}，可点击「跟拍对齐」或手动补录。"

        note_buckets = self._build_note_buckets_status(npool)
        notes_dirty = bool((note_buckets.get("own") or {}).get("state") == "dirty")
        equips_dirty = bool(eq_fr.get("state") == "dirty")
        attn_parts: list[str] = []
        n_reasons: list[str] = []
        e_reasons: list[str] = []
        if notes_dirty:
            n_reasons = list((npool.get("freshness") or {}).get("dirty_reasons") or ["笔记变动"])
            attn_parts.append(f"笔记（{'、'.join(n_reasons[:2])}）")
        if equips_dirty:
            e_reasons = list(eq_fr.get("dirty_reasons") or ["器材变动"])
            attn_parts.append(f"器材（{'、'.join(e_reasons[:2])}）")
        notes_hint = (
            f"检测到近期{'、'.join(n_reasons[:3])}，点此进入后可「跟拍对齐」同步最新自备笔记"
            if notes_dirty
            else ""
        )
        equips_hint = (
            f"检测到近期{'、'.join(e_reasons[:3])}，点此进入后可「跟拍对齐」或手动补录核对"
            if equips_dirty
            else ""
        )
        asset_attention = {
            "dirty": bool(notes_dirty or equips_dirty),
            "notes_dirty": notes_dirty,
            "equips_dirty": equips_dirty,
            "notes_reasons": n_reasons,
            "equips_reasons": e_reasons,
            "notes_hint": notes_hint,
            "equips_hint": equips_hint,
            "summary": " · ".join(attn_parts),
        }

        return {
            "log_dir_ok": log_dir_ok,
            "runs_count": len(runs_list),
            "owned_actors": len(npool.get("owned_actors") or []),
            "own_notes": len(npool.get("own_notes") or {}),
            "borrowed_notes": len(npool.get("borrowed_notes") or {}),
            "owned_equips": owned_ssr_count,
            "owned_equips_total": len(owned_cards_map),
            "freshness": freshness,
            "equip_freshness": eq_fr,
            "note_buckets": note_buckets,
            "asset_attention": asset_attention,
        }

    def scan_runs_and_sync_pools(
        self,
        docs_dir: Optional[str] = None,
        log_dir: Optional[str] = None,
        force_rescan: bool = False,
    ) -> dict[str, Any]:
        """触发增量扫描历史战绩 + 同步本地角色/笔记/器材池，返回最新计数与同步状态。"""
        d_dir, l_dir = docs_dir, log_dir
        if not l_dir or not d_dir:
            try:
                rd, rl = platform_compat.resolve_game_dirs(interactive_on_missing=False)
                d_dir = d_dir or rd
                l_dir = l_dir or rl
            except Exception:
                pass

        scan_err = ""
        runs_scanned = 0
        if l_dir and os.path.isdir(l_dir):
            try:
                import analyzer as _az

                _az.LOG_DIR = l_dir
                extracted = _az.extract_all_runs(
                    strategy_name="auto",
                    force_rebuild=False,
                    log_dir=l_dir,
                )
                runs_scanned = len(extracted or [])
            except Exception as e:
                scan_err = str(e)

        pool_res = self.sync_local_pools(docs_dir=d_dir, log_dir=l_dir, force_rescan=force_rescan)
        try:
            import roster_pool as _rp

            _rp.run_layer2_backfill_on_pool(docs_dir=d_dir)
        except Exception:
            pass
        self.invalidate_caches()
        self._record_sync_revision(
            runs=bool(runs_scanned),
            pools=True,
            event={"kind": "pools", "label": "已同步最新战绩与笔记/器材池"},
        )
        sync_status = self._compute_sync_status(log_dir=l_dir)
        try:
            export_static_snapshot(self)
        except Exception:
            pass

        ok = bool(sync_status["log_dir_ok"] and not scan_err)
        if not sync_status["log_dir_ok"]:
            msg = "尚未绑定游戏日志目录，请先在桌面控制台选择游戏文件夹。"
        elif scan_err:
            msg = f"战绩扫描出现异常：{scan_err}"
        else:
            msg = (
                f"已归档 {sync_status['runs_count']} 局 · "
                f"识别 {sync_status['owned_actors']} 角色 / {sync_status['own_notes']} 自备笔记 / "
                f"{sync_status['owned_equips']} SSR 器材"
            )
        return {
            "ok": ok,
            "message": msg,
            "runs_scanned": runs_scanned,
            "scan_error": scan_err,
            "pool_sync": pool_res,
            "sync_status": sync_status,
            "sync_meta": self.get_sync_meta(),
            "scanned_at": time.strftime("%H:%M:%S"),
        }

    def archive_note(self, note_id: str, bucket: str = "auto") -> dict[str, Any]:
        """将单本笔记归档（已分解 / 好友已换下），同步持久化到 note_overrides.json 并刷新快照。"""
        res = note_advisor.archive_note(note_id, bucket=bucket)
        if not res.get("ok"):
            return res
        self.invalidate_caches()
        self._record_sync_revision(pools=True, event={"kind": "pools", "label": "已归档笔记"})
        try:
            export_static_snapshot(self)
        except Exception:
            pass
        self._trigger_cloud_push_background()
        res["sync_status"] = self._compute_sync_status()
        res["sync_meta"] = self.get_sync_meta()
        return res

    def clear_visual_notes(
        self,
        *,
        bucket: str = "all",
        note_id: Optional[str] = None,
    ) -> dict[str, Any]:
        """清理视觉扫描写入的临时笔记（v_*），严格保留所有游戏日志真值笔记，并刷新作战室缓存。"""
        if self._note_live_scan.get("active"):
            self.stop_note_live_scan(commit=False)
        pool_f = _get_note_pool_file(ensure_parent=True)
        res = note_advisor.clear_visual_notes(
            bucket=bucket,
            note_id=note_id,
            pool_file=pool_f,
            visual_cache_file=note_advisor.get_note_visual_cache_file(pool_file=pool_f),
        )
        if res.get("ok"):
            self.invalidate_caches()
            self._record_sync_revision(pools=True, event={"kind": "pools", "label": "已清空视觉笔记记录"})
            try:
                export_static_snapshot(self)
            except Exception:
                pass
            self._trigger_cloud_push_background()
        res["sync_status"] = self._compute_sync_status()
        res["sync_meta"] = self.get_sync_meta()
        return res

    def unarchive_note(
        self,
        note_id: str,
        docs_dir: Optional[str] = None,
        log_dir: Optional[str] = None,
    ) -> dict[str, Any]:
        """撤销指定笔记的归档状态，重新同步池子并刷新快照。"""
        d_dir = docs_dir or self.docs_dir
        l_dir = log_dir or self.log_dir
        res = note_advisor.unarchive_note(
            note_id,
            chars=self.chars,
            entries_catalog=self.entries_catalog,
            docs_dir=d_dir,
            log_dir=l_dir,
        )
        if not res.get("ok"):
            return res
        self.invalidate_caches()
        self._record_sync_revision(pools=True, event={"kind": "pools", "label": "已恢复归档笔记"})
        try:
            export_static_snapshot(self)
        except Exception:
            pass
        self._trigger_cloud_push_background()
        res["sync_status"] = self._compute_sync_status(log_dir=l_dir)
        res["sync_meta"] = self.get_sync_meta()
        return res

    def set_equip_override(
        self,
        cfg_id: int | str,
        owned: bool,
        level: int = 50,
        break_level: int = 4,
        awake_level: int = 0,
    ) -> dict[str, Any]:
        """手动纠偏/补录单张器材（写入 config/equip_overrides.json）并刷新缓存与离线快照。"""
        res = equipment_advisor.set_equip_override(
            cfg_id=cfg_id,
            owned=owned,
            level=level,
            break_level=break_level,
            awake_level=awake_level,
        )
        if not res.get("ok"):
            return res
        self.invalidate_caches()
        self._record_sync_revision(pools=True, event={"kind": "pools", "label": "已更新器材池"})
        try:
            export_static_snapshot(self)
        except Exception:
            pass
        self._trigger_cloud_push_background()
        res["sync_status"] = self._compute_sync_status()
        res["sync_meta"] = self.get_sync_meta()
        return res

    def clear_equip_override(self, cfg_id: int | str) -> dict[str, Any]:
        """清除单张器材手动纠偏，恢复为日志自动识别结果。"""
        res = equipment_advisor.clear_equip_override(cfg_id=cfg_id)
        if not res.get("ok"):
            return res
        self.invalidate_caches()
        self._record_sync_revision(pools=True, event={"kind": "pools", "label": "已恢复器材自动识别"})
        try:
            export_static_snapshot(self)
        except Exception:
            pass
        self._trigger_cloud_push_background()
        res["sync_status"] = self._compute_sync_status()
        res["sync_meta"] = self.get_sync_meta()
        return res

    def visual_scan_equip(
        self,
        image_base64: str = "",
        capture_window: bool = False,
        authoritative_sweep: Optional[bool] = None,
    ) -> dict[str, Any]:
        """P1-A 纯 Pillow 器材库截图识别（支持前端 Ctrl+V 贴图或直接抓游戏窗口一帧）。"""
        try:
            import equip_visual_scanner
            import screen_capture
        except Exception as exc:
            return {"ok": False, "error": f"视觉识别模块加载失败：{exc}"}

        try:
            if image_base64:
                img = screen_capture.load_image_from_base64(image_base64)
            elif capture_window:
                img = screen_capture.capture_game_frame()
                if img is None:
                    return {"ok": False, "error": "未检测到可见的《篮球少女》游戏窗口或抓屏失败，请先打开游戏器材库界面，或直接截图 Ctrl+V 粘贴到此处。"}
            else:
                return {"ok": False, "error": "请提供截图数据或开启 capture_window"}
        except Exception as exc:
            return {"ok": False, "error": f"读取截图失败：{exc}"}

        res = equip_visual_scanner.scan_single_image_and_commit(
            img,
            authoritative_sweep=authoritative_sweep,
            commit=True,
        )
        if not res.get("ok"):
            return res
        self.invalidate_caches()
        self._record_sync_revision(pools=True, event={"kind": "pools", "label": "已识别并更新器材库"})
        try:
            export_static_snapshot(self)
        except Exception:
            pass
        self._trigger_cloud_push_background()
        res["sync_status"] = self._compute_sync_status()
        res["sync_meta"] = self.get_sync_meta()
        return res

    def visual_scan_note(
        self,
        image_b64: str = "",
        capture_live: bool = False,
        view_type: str = "auto",
        cur_main_actor_id: Optional[int] = None,
        authoritative_sweep: Optional[bool] = None,
    ) -> dict[str, Any]:
        """P1-B 纯 Pillow 笔记全三池截图识别（支持前端抓取游戏窗口或选图/Ctrl+V 贴图即时识别入库）。"""
        try:
            import note_visual_scanner
            import screen_capture
        except Exception as exc:
            return {"ok": False, "error": f"笔记视觉识别模块加载失败：{exc}"}

        try:
            if image_b64:
                img = screen_capture.load_image_from_base64(image_b64)
            elif capture_live:
                img = screen_capture.capture_game_frame()
                if img is None:
                    return {
                        "ok": False,
                        "error": "未检测到可见的《篮球少女》游戏窗口或抓屏失败，请先打开游戏笔记界面，或直接截图 Ctrl+V 粘贴到此处。",
                    }
            else:
                return {"ok": False, "error": "请提供截图数据 (image_b64) 或开启 capture_live"}
        except Exception as exc:
            return {"ok": False, "error": f"读取截图失败：{exc}"}

        known_friends = self._collect_known_friends()
        res = note_visual_scanner.scan_single_note_image_and_commit(
            img,
            view_type=view_type or "auto",
            cur_main_actor_id=cur_main_actor_id,
            known_friends=known_friends,
            authoritative_sweep=authoritative_sweep,
            commit=True,
            pool_file=_get_note_pool_file(ensure_parent=True),
        )
        if not res.get("ok"):
            return res
        self.invalidate_caches()
        self._record_sync_revision(pools=True, event={"kind": "pools", "label": "已识别并更新笔记池"})
        try:
            export_static_snapshot(self)
        except Exception:
            pass
        self._trigger_cloud_push_background()
        sync_status = self._compute_sync_status()
        res["sync_status"] = sync_status
        res["note_buckets"] = sync_status.get("note_buckets") or {}
        res["sync_meta"] = self.get_sync_meta()
        return res

    # ── 连续后台只读跟拍会话（器材库 & 笔记全三池：点开始 -> 游戏里自然滑动 -> 自动亮绿完成） ──

    def _build_equip_live_snapshot(self, state_dict: dict[str, Any], *, include_sync: bool = False) -> dict[str, Any]:
        sess = state_dict.get("session")
        before_cfgs: set[int] = set(state_dict.get("before_cfgs") or set())
        finalizing = bool(state_dict.get("finalizing"))
        active = bool(state_dict.get("active")) or finalizing
        auto_stopped = bool(state_dict.get("auto_stopped"))
        last_error = str(state_dict.get("last_error") or "")
        started_at = float(state_dict.get("started_at") or 0.0)
        finished_at = float(state_dict.get("finished_at") or 0.0)
        elapsed = round(max(0.0, (time.time() if active else (finished_at or time.time())) - started_at), 1) if started_at else 0.0

        cards_out: list[dict[str, Any]] = []
        new_names: list[str] = []
        frames_processed = 0
        valid_frames = int(state_dict.get("valid_frames") or 0)
        reached_sr = False
        auth_sweep = False
        detail_count = 0

        if sess is not None:
            frames_processed = int(getattr(sess, "frames_processed", 0))
            reached_sr = bool(getattr(sess, "reached_sr_boundary", False))
            auth_sweep = bool(getattr(sess, "is_authoritative_sweep", False))
            detail_count = len(getattr(sess, "detail_updates", {}) or {})
            ssr_map = getattr(sess, "ssr_cards", {}) or {}
            for cid, card in sorted(ssr_map.items(), key=lambda kv: (-int(kv[1].get("level") or 0), -int(kv[1].get("awake_level") or 0), int(kv[0]))):
                is_new = int(cid) not in before_cfgs
                nm = str(card.get("name") or cid)
                if is_new:
                    new_names.append(nm)
                cards_out.append({
                    "cfg_id": int(cid),
                    "name": nm,
                    "level": int(card.get("level") or 50),
                    "awake_level": int(card.get("awake_level") or 0),
                    "break_level": int(card.get("break_level") or 0),
                    "is_new": is_new,
                })

        ssr_count = len(cards_out)
        commit_res = state_dict.get("commit_result") if isinstance(state_dict.get("commit_result"), dict) else None

        if finalizing:
            phase_state = "committing"
            phase_hint = f"正在核销并保存 {ssr_count} 张 SSR 器材入库，请稍候…"
        elif active:
            if last_error:
                phase_state = "waiting"
                phase_hint = last_error
            elif ssr_count == 0:
                phase_state = "scanning"
                phase_hint = "已开启实时跟拍！请切回游戏打开「器材库」（按品质降序），慢慢向下滑动即可自动识别。"
            elif reached_sr:
                phase_state = "finishing"
                phase_hint = f"已扫到 SR 紫框边界（累计 {ssr_count} 张 SSR），正在自动核销入库…"
            else:
                extra = f"，发现 {len(new_names)} 张新 SSR" if new_names else ""
                phase_hint = f"正在跟拍：已认出 {ssr_count} 张 SSR{extra} · 请继续在游戏里往下滑，露出 SR 紫框即自动完成（或随时点「停止并保存」）。"
                phase_state = "scanning"
        else:
            if auto_stopped and auth_sweep:
                phase_state = "done"
                extra = f"，新补录 {len(new_names)} 张" if new_names else "（与现有库一致，已刷新核验时间）"
                phase_hint = f"盘点完成！已扫过 SR 边界，共核验 {ssr_count} 张自有 SSR{extra}，器材库已亮 🟢 已核验最新。"
            elif commit_res and commit_res.get("ok") and ssr_count > 0:
                phase_state = "done"
                extra = f"，新增 {len(new_names)} 张" if new_names else ""
                phase_hint = f"已保存本次增量跟拍：共识别 {ssr_count} 张自有 SSR{extra}（未滑过 SR 边界，已有器材绝不被误删）。"
            elif ssr_count == 0 and started_at > 0:
                phase_state = "idle"
                phase_hint = last_error or "本次跟拍已停止，暂未识别到器材库卡片；请先在游戏内打开「器材库」再试。"
            else:
                phase_state = "idle"
                phase_hint = ""

        out: dict[str, Any] = {
            "ok": True,
            "active": active,
            "finalizing": finalizing,
            "phase_state": phase_state,
            "phase_hint": phase_hint,
            "elapsed_sec": elapsed,
            "frames_processed": frames_processed,
            "valid_frames": valid_frames,
            "ssr_count": ssr_count,
            "detail_count": detail_count,
            "new_count": len(new_names),
            "new_names": new_names,
            "cards": cards_out,
            "reached_sr_boundary": reached_sr,
            "authoritative_sweep": auth_sweep,
            "auto_stopped": auto_stopped,
            "last_error": last_error,
            "committed": bool(commit_res and commit_res.get("ok")),
            "commit_result": commit_res,
        }
        if include_sync:
            out["sync_status"] = self._compute_sync_status()
            out["sync_meta"] = self.get_sync_meta()
        return out

    @staticmethod
    def _publish_hud_live_scan(kind: str, snap: dict[str, Any]) -> None:
        try:
            import hud_badges

            payload = {
                "kind": kind,
                "active": bool(snap.get("active")),
                "phase_state": str(snap.get("phase_state") or "idle"),
                "phase_hint": str(snap.get("phase_hint") or ""),
                "active_view": str(snap.get("active_view") or ""),
                "active_tab": str(snap.get("active_tab") or ""),
                "total_cards": int(snap.get("total_cards") or 0),
                "rainbow_count": int(snap.get("rainbow_count") or 0),
                "red_count": int(snap.get("red_count") or 0),
                "gold_count": int(snap.get("gold_count") or 0),
                "min_rank": int(snap.get("min_rank") or 6),
                "continuity_broken": bool(snap.get("continuity_broken")),
                "continuity_gap_short": str(snap.get("continuity_gap_short") or ""),
                "mixed_order_detected": bool(snap.get("mixed_order_detected")),
                "scroll_speed_warn": bool(snap.get("scroll_speed_warn")),
                "draining_queue": bool(snap.get("draining_queue")),
                "pending_frames": int(snap.get("pending_frames") or 0),
                "three_lights": snap.get("three_lights") or {},
                "ssr_count": int(snap.get("ssr_count") or 0),
                "new_count": int(snap.get("new_count") or 0),
                "reached_sr_boundary": bool(snap.get("reached_sr_boundary")),
                "cutoff_tier": str(snap.get("cutoff_tier") or "SS"),
                "min_score": int(snap.get("min_score") or 9000),
                "card_count": int(snap.get("card_count") or 0),
                "in_team_count": int(snap.get("in_team_count") or 0),
                "cutoff_reached": bool(snap.get("cutoff_reached")),
                "bottom_reached": bool(snap.get("bottom_reached")),
                "filter_active": bool(snap.get("filter_active")),
            }
            hud_badges.publish_live_scan_hud_state(payload)
        except Exception:
            pass

    def start_equip_live_scan(self, *, interval_sec: float = 0.20, max_duration_sec: float = 120.0) -> dict[str, Any]:
        """开启器材库后台连续只读跟拍：高频低耗抓帧，滑过 SR 紫框自动提交核销并停止。"""
        try:
            import equip_visual_scanner
            import screen_capture
        except Exception as exc:
            return {"ok": False, "error": f"视觉识别模块加载失败：{exc}"}

        with self._live_scan_start_lock:
            # 锁内检查同作战室是否正在进行笔记/注册球员跟拍，若是则先有序收尾再切换
            with self._live_scan_lock:
                if self._equip_live_scan.get("active"):
                    return self._build_equip_live_snapshot(self._equip_live_scan)
                note_active = bool(self._note_live_scan.get("active"))
                roster_active = bool(self._roster_live_scan.get("active"))
            if note_active:
                self.stop_note_live_scan(commit=True)
            if roster_active:
                self.stop_roster_live_scan(commit=True)

            with self._live_scan_lock:
                if self._equip_live_scan.get("active"):
                    return self._build_equip_live_snapshot(self._equip_live_scan)

                ok_slot, lease_token, holder = storage_io.acquire_live_scan_slot(
                    "dashboard",
                    "equip",
                    label="作战室器材库跟拍",
                )
                if not ok_slot:
                    holder_lbl = str((holder or {}).get("label") or (holder or {}).get("owner") or "其他跟拍会话")
                    return {
                        "ok": False,
                        "conflict": True,
                        "active": False,
                        "active_owner": holder,
                        "error": f"当前已有跟拍任务正在运行（{holder_lbl}），请等待完成或先停止该跟拍后再试。",
                    }

                try:
                    pool_before = _safe_read_json(_get_equip_pool_file(), {})
                    owned_before = pool_before.get("owned_cards") or {}
                    before_cfgs: set[int] = set()
                    for k, v in owned_before.items():
                        cid = int((v or {}).get("cfg_id") or (k if str(k).isdigit() else 0)) if isinstance(v, dict) else (int(k) if str(k).isdigit() else 0)
                        if cid > 0:
                            before_cfgs.add(cid)

                    stop_evt = threading.Event()
                    session = equip_visual_scanner.EquipVisualScanSession(boundary_confirm_frames=2)
                    self._equip_live_scan.update({
                        "active": True,
                        "finalizing": False,
                        "stop_event": stop_evt,
                        "session": session,
                        "lease_token": lease_token,
                        "finalized": False,
                        "started_at": time.time(),
                        "finished_at": 0.0,
                        "before_cfgs": before_cfgs,
                        "valid_frames": 0,
                        "auto_stopped": False,
                        "last_error": "",
                        "commit_result": None,
                    })
                    init_snap = self._build_equip_live_snapshot(self._equip_live_scan)
                    self._publish_hud_live_scan("equip", init_snap)

                    my_token = lease_token

                    def _worker() -> None:
                        poll = max(0.10, min(2.0, float(interval_sec or 0.20)))
                        deadline = time.time() + max(10.0, float(max_duration_sec or 120.0))
                        last_pub = time.monotonic()
                        finalized_by_worker = False
                        try:
                            while not stop_evt.is_set():
                                t_loop = time.monotonic()
                                if time.time() >= deadline:
                                    finalized_by_worker = True
                                    self._finalize_equip_live_scan(auto_stopped=True, commit=True, expected_token=my_token)
                                    return
                                try:
                                    img = screen_capture.capture_game_frame()
                                    need_pub = (time.monotonic() - last_pub) >= 1.2
                                    if img is None:
                                        with self._live_scan_lock:
                                            if self._equip_live_scan.get("lease_token") != my_token:
                                                return
                                            self._equip_live_scan["last_error"] = "未检测到可见的《篮球少女》游戏窗口，请切到游戏并打开器材库。"
                                            snap_now = self._build_equip_live_snapshot(self._equip_live_scan)
                                        if need_pub:
                                            self._publish_hud_live_scan("equip", snap_now)
                                            last_pub = time.monotonic()
                                    else:
                                        feed = session.feed_image(img)
                                        with self._live_scan_lock:
                                            if self._equip_live_scan.get("lease_token") != my_token:
                                                return
                                            self._equip_live_scan["last_error"] = ""
                                            if feed.get("valid"):
                                                self._equip_live_scan["valid_frames"] = int(self._equip_live_scan.get("valid_frames") or 0) + 1
                                            snap_now = self._build_equip_live_snapshot(self._equip_live_scan)
                                        if feed.get("changed") or need_pub:
                                            self._publish_hud_live_scan("equip", snap_now)
                                            last_pub = time.monotonic()
                                        # 滑过 SR 紫框且至少识别过 1 张 SSR -> 自动核销收尾！
                                        if session.reached_sr_boundary and len(session.ssr_cards) >= 1:
                                            finalized_by_worker = True
                                            self._finalize_equip_live_scan(auto_stopped=True, commit=True, expected_token=my_token)
                                            return
                                except Exception as exc:
                                    with self._live_scan_lock:
                                        if self._equip_live_scan.get("lease_token") == my_token:
                                            self._equip_live_scan["last_error"] = f"跟拍帧异常：{exc}"
                                sleep_left = max(0.03, poll - (time.monotonic() - t_loop))
                                stop_evt.wait(sleep_left)
                        finally:
                            if not finalized_by_worker and not stop_evt.is_set():
                                self._finalize_equip_live_scan(auto_stopped=False, commit=False, expected_token=my_token)

                    t = threading.Thread(target=_worker, name="dashboard-equip-live-scan", daemon=True)
                    self._equip_live_scan["thread"] = t
                    t.start()
                    return init_snap
                except Exception:
                    self._equip_live_scan["active"] = False
                    self._equip_live_scan["lease_token"] = None
                    storage_io.release_live_scan_slot(lease_token)
                    raise

    def _finalize_equip_live_scan(
        self,
        *,
        auto_stopped: bool,
        commit: bool,
        expected_token: Optional[str] = None,
    ) -> dict[str, Any]:
        with self._live_scan_lock:
            st = self._equip_live_scan
            cur_token = st.get("lease_token")
            if expected_token is not None and cur_token != expected_token:
                return self._build_equip_live_snapshot(st, include_sync=True)
            if st.get("finalized"):
                return self._build_equip_live_snapshot(st, include_sync=True)
            if st.get("finalizing"):
                other_t = st.get("thread")
            else:
                other_t = None
                # 落盘期间保持 active=True + finalizing=True，避免前端轮询抢先拉取旧器材池
                st["finalizing"] = True
                if auto_stopped:
                    st["auto_stopped"] = True
                stop_evt = st.get("stop_event")
                if stop_evt is not None:
                    stop_evt.set()
                sess = st.get("session")
                already_committed = bool(st.get("commit_result") and st["commit_result"].get("ok"))
                lease_token = cur_token

        if other_t is not None:
            if other_t.is_alive() and other_t is not threading.current_thread():
                other_t.join(timeout=8.0)
            with self._live_scan_lock:
                return self._build_equip_live_snapshot(self._equip_live_scan, include_sync=True)

        try:
            commit_res = None
            if commit and sess is not None and not already_committed and (sess.ssr_cards or sess.detail_updates):
                try:
                    commit_res = sess.commit_to_pool()
                except Exception as exc:
                    commit_res = {"ok": False, "error": str(exc)}
                if commit_res and commit_res.get("ok"):
                    self.invalidate_caches()
                    self._record_sync_revision(pools=True, event={"kind": "pools", "label": "已完成器材库跟拍并刷新配装"})
                    try:
                        export_static_snapshot(self)
                    except Exception:
                        pass
                    self._trigger_cloud_push_background()

            with self._live_scan_lock:
                if self._equip_live_scan.get("lease_token") == lease_token:
                    if commit_res is not None:
                        self._equip_live_scan["commit_result"] = commit_res
                    self._equip_live_scan["finalized"] = True
                    self._equip_live_scan["finalizing"] = False
                    self._equip_live_scan["active"] = False
                    self._equip_live_scan["finished_at"] = time.time()
                final_snap = self._build_equip_live_snapshot(self._equip_live_scan, include_sync=True)
            self._publish_hud_live_scan("equip", final_snap)
            return final_snap
        except Exception:
            with self._live_scan_lock:
                if self._equip_live_scan.get("lease_token") == lease_token:
                    self._equip_live_scan["finalized"] = True
                    self._equip_live_scan["finalizing"] = False
                    self._equip_live_scan["active"] = False
                    self._equip_live_scan["finished_at"] = time.time()
            raise
        finally:
            storage_io.release_live_scan_slot(lease_token)

    def get_equip_live_scan_status(self) -> dict[str, Any]:
        with self._live_scan_lock:
            is_active = bool(self._equip_live_scan.get("active")) or bool(self._equip_live_scan.get("finalizing"))
            include_sync = (not is_active) and bool(self._equip_live_scan.get("commit_result"))
            return self._build_equip_live_snapshot(self._equip_live_scan, include_sync=include_sync)

    def stop_equip_live_scan(self, *, commit: bool = True) -> dict[str, Any]:
        with self._live_scan_lock:
            stop_evt = self._equip_live_scan.get("stop_event")
            t = self._equip_live_scan.get("thread")
            cur_token = self._equip_live_scan.get("lease_token")
            if stop_evt is not None:
                stop_evt.set()
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=5.0)
        return self._finalize_equip_live_scan(auto_stopped=False, commit=commit, expected_token=cur_token)

    def _build_note_live_snapshot(self, state_dict: dict[str, Any], *, include_sync: bool = False) -> dict[str, Any]:
        sess = state_dict.get("session")
        finalizing = bool(state_dict.get("finalizing"))
        active = bool(state_dict.get("active")) or finalizing
        auto_stopped = bool(state_dict.get("auto_stopped"))
        last_error = str(state_dict.get("last_error") or "")
        started_at = float(state_dict.get("started_at") or 0.0)
        finished_at = float(state_dict.get("finished_at") or 0.0)
        elapsed = round(max(0.0, (time.time() if active else (finished_at or time.time())) - started_at), 1) if started_at else 0.0

        view_labels = {
            "train_note_main_view_v2": "笔记背包",
            "formation_train_note_select_view": "开局选笔记三栏",
            "train_note_detail_view": "笔记详情弹窗",
            "friend_main_view_v2": "好友列表",
        }
        tab_labels = {"own": "我的", "friend": "好友", "guild": "协会"}

        snap = (
            sess.status_snapshot()
            if sess is not None
            else (state_dict.get("status") if isinstance(state_dict.get("status"), dict) else {})
        )
        active_view = str(snap.get("active_view") or "")
        active_tab = str(snap.get("active_tab") or "")
        active_view_label = view_labels.get(active_view, "")
        if active_view == "formation_train_note_select_view" and active_tab in tab_labels:
            active_view_label = f"选笔记 · {tab_labels[active_tab]}栏"

        counts = snap.get("counts") or {"own": 0, "friend": 0, "guild": 0}
        total_cards = sum(int(v or 0) for v in counts.values())
        tier_counts = snap.get("tier_counts") or {"rainbow": 0, "red": 0, "gold": 0, "other": 0}
        rainbow_count = int(snap.get("rainbow_count") or tier_counts.get("rainbow") or 0)
        red_count = int(snap.get("red_count") or tier_counts.get("red") or 0)
        gold_count = int(snap.get("gold_count") or tier_counts.get("gold") or 0)
        three_lights = snap.get("three_lights") or {}
        continuity_broken = bool(snap.get("continuity_broken"))
        continuity_gap_short = str(snap.get("continuity_gap_short") or "")
        mixed_order_detected = bool(snap.get("mixed_order_detected"))
        order_warning = str(snap.get("order_warning") or "")
        pipeline_obj = state_dict.get("pipeline")
        pipe_metrics = pipeline_obj.get_metrics() if (pipeline_obj is not None and hasattr(pipeline_obj, "get_metrics")) else {}
        scroll_speed_warn = bool(pipe_metrics.get("scroll_speed_warn"))
        draining_queue = bool(pipe_metrics.get("draining_queue"))
        pending_frames = int(pipe_metrics.get("pending_frames") or 0)
        capture_fps = float(pipe_metrics.get("capture_fps") or 0.0)
        continuity_warning = ""
        for binfo in three_lights.values():
            if isinstance(binfo, dict) and binfo.get("continuity_warning"):
                continuity_warning = str(binfo["continuity_warning"])
                if not continuity_gap_short and binfo.get("continuity_gap_short"):
                    continuity_gap_short = str(binfo["continuity_gap_short"])
                break

        recent_cards: list[dict[str, Any]] = []
        if sess is not None:
            for bname in ("own", "friend", "guild"):
                snap_cards = (
                    sess.snapshot_bucket_cards(bname)
                    if hasattr(sess, "snapshot_bucket_cards")
                    else list((sess.buckets.get(bname).cards.values()) if sess.buckets.get(bname) else ())
                )
                for c in snap_cards:
                    aid = int(c.get("actor_id") or 0)
                    cname = str(c.get("actor_name") or (self.chars.get(aid, {}) or {}).get("short_name") or (f"#{aid}" if aid else "未知"))
                    raw_fr = str(c.get("friend") or "").strip()
                    disp_fr = "待识名" if raw_fr.startswith("v_nick_") else raw_fr
                    recent_cards.append({
                        "bucket": bname,
                        "bucket_label": tab_labels.get(bname, bname),
                        "actor_name": cname,
                        "rank": int(c.get("rank") or 0),
                        "score": int(c.get("score") or 0),
                        "friend": disp_fr,
                        "_seq": int(c.get("_seq") or 0),
                    })
            # 按最新扫入顺序倒序展示，让玩家滚动到哪里就实时看到哪张新卡
            recent_cards.sort(key=lambda x: (-x["_seq"], -x["rank"], -x["score"], x["bucket"]))
            for rc in recent_cards:
                rc.pop("_seq", None)

        commit_res = state_dict.get("commit_result") if isinstance(state_dict.get("commit_result"), dict) else None
        auto_stop_reason = str(state_dict.get("auto_stop_reason") or "").strip()
        ocr_diag: dict[str, Any] = {}
        try:
            import local_ocr as _local_ocr
            ocr_diag = _local_ocr.get_ocr_diagnostics()
        except Exception:
            ocr_diag = {}
        ocr_lang_missing = bool(ocr_diag.get("language_unavailable"))
        ocr_backend_failed = bool(ocr_diag.get("backend_failed"))
        if ocr_lang_missing:
            ocr_lang_tip = "（未检测到系统中文 OCR 语言包，好友名将在开局后自动补全）"
        elif ocr_backend_failed:
            ocr_lang_tip = "（系统文字识别异常，部分好友名/词条待开局后补全，可点「反馈」附日志排查）"
        else:
            ocr_lang_tip = ""
        green_buckets = [tab_labels[k] for k in ("own", "friend", "guild") if (three_lights.get(k) or {}).get("light") == "green"]
        min_rank = int(snap.get("min_rank") or state_dict.get("min_rank") or 6)
        if min_rank not in (5, 6, 7):
            min_rank = 6
        mode_lbl = "仅彩" if min_rank >= 7 else ("彩+红+金" if min_rank <= 5 else "彩+红")
        cutoff_lbl = "红卡" if min_rank >= 7 else ("紫卡" if min_rank <= 5 else "金卡")
        tier_parts = [f"彩 {rainbow_count}"]
        if min_rank <= 6 or red_count > 0:
            tier_parts.append(f"红 {red_count}")
        if min_rank <= 5 or gold_count > 0:
            tier_parts.append(f"金 {gold_count}")
        tier_summary = " · ".join(tier_parts)

        if active:
            if finalizing:
                phase_state = "committing"
                phase_hint = f"正在精读词条并保存入库（{tier_summary}），请稍候…"
            elif last_error:
                phase_state = "waiting"
                phase_hint = last_error
            elif mixed_order_detected:
                phase_state = "warn"
                phase_hint = order_warning or f"检测到低品质与{mode_lbl}笔记混排，请先点【品质排序（降序）】再滑（当前仅安全增量入库）。"
            elif continuity_broken:
                phase_state = "warn"
                phase_hint = continuity_warning or "滑太快出现断层，请往回微滚半行接上（接上后会自动恢复绿灯）。"
            elif scroll_speed_warn and total_cards > 0:
                phase_state = "scanning"
                phase_hint = f"滑得略快，稍放缓一点更稳～（已扫 {tier_summary}）{ocr_lang_tip}"
            elif total_cards == 0:
                phase_state = "scanning"
                extra_newbie = "（新手首屏带金卡会顺手一起收）" if min_rank == 6 else ""
                phase_hint = f"已开启【{mode_lbl}】高速跟拍！切回游戏先点【品质排序（降序）】，顺滑往下滚至露出{cutoff_lbl}即自动完成{extra_newbie}。{ocr_lang_tip}"
            elif active_view == "formation_train_note_select_view":
                done_txt = f"已扫完【{'/'.join(green_buckets)}】栏；" if green_buckets else ""
                phase_state = "scanning"
                phase_hint = f"正在高速跟拍（{active_view_label} · {tier_summary}）：{done_txt}露{cutoff_lbl}即自动亮绿，可切下一栏或随时点「停止并保存」。{ocr_lang_tip}"
            else:
                phase_state = "scanning"
                phase_hint = f"正在高速跟拍（{active_view_label or '笔记页'} · {tier_summary}）：顺滑往下滚至露出{cutoff_lbl}即自动完成，或随时点「停止并保存」。{ocr_lang_tip}"
        else:
            if commit_res and commit_res.get("ok") and (
                total_cards > 0 or bool(green_buckets) or int(snap.get("detail_updates_count") or 0) > 0
            ):
                phase_state = "done"
                if green_buckets:
                    done_txt = f"（核验完整：{'/'.join(green_buckets)}）"
                elif continuity_broken:
                    done_txt = "（已安全补录新增/更新；因中途存在跳屏断层，暂保留旧卡防误删）"
                else:
                    done_txt = "（安全增量入库）"
                if auto_stop_reason == "timeout":
                    phase_hint = f"跟拍已达时长上限并自动保存：{tier_summary}（我的 {counts.get('own', 0)} / 好友 {counts.get('friend', 0)} / 协会 {counts.get('guild', 0)} 本）{done_txt}，如需补扫其余栏位可重新开启跟拍。{ocr_lang_tip}"
                elif auto_stop_reason == "bottom":
                    phase_hint = f"已滑至列表末尾并自动完成！已记录 {tier_summary}（我的 {counts.get('own', 0)} / 好友 {counts.get('friend', 0)} / 协会 {counts.get('guild', 0)} 本）{done_txt}。{ocr_lang_tip}"
                elif auto_stop_reason == "cutoff":
                    phase_hint = f"已扫到{cutoff_lbl}边界并自动完成！已记录 {tier_summary}（我的 {counts.get('own', 0)} / 好友 {counts.get('friend', 0)} / 协会 {counts.get('guild', 0)} 本）{done_txt}。{ocr_lang_tip}"
                else:
                    phase_hint = f"笔记跟拍完成！已记录 {tier_summary}（我的 {counts.get('own', 0)} / 好友 {counts.get('friend', 0)} / 协会 {counts.get('guild', 0)} 本）{done_txt}。{ocr_lang_tip}"
            elif started_at > 0:
                phase_state = "idle"
                if auto_stop_reason == "timeout" and not last_error:
                    phase_hint = f"本次跟拍已达时长上限并自动停止，暂未识别到笔记卡片；请打开游戏笔记页再试。{ocr_lang_tip}"
                else:
                    phase_hint = f"{last_error or '本次笔记跟拍已停止，暂未识别到笔记卡片；请打开游戏笔记页再试。'}{ocr_lang_tip}"
            else:
                phase_state = "idle"
                phase_hint = ""

        out: dict[str, Any] = {
            "ok": True,
            "active": active,
            "finalizing": finalizing,
            "min_rank": min_rank,
            "phase_state": phase_state,
            "phase_hint": phase_hint,
            "elapsed_sec": elapsed,
            "active_view": active_view,
            "active_view_label": active_view_label,
            "active_tab": active_tab,
            "frames_processed": int(snap.get("frames_processed") or 0),
            "valid_frames": int(state_dict.get("valid_frames") or 0),
            "counts": counts,
            "total_cards": total_cards,
            "tier_counts": tier_counts,
            "rainbow_count": rainbow_count,
            "red_count": red_count,
            "gold_count": gold_count,
            "detail_updates_count": int(snap.get("detail_updates_count") or 0),
            "three_lights": three_lights,
            "continuity_broken": continuity_broken,
            "continuity_warning": continuity_warning,
            "continuity_gap_short": continuity_gap_short,
            "mixed_order_detected": mixed_order_detected,
            "order_warning": order_warning,
            "scroll_speed_warn": scroll_speed_warn,
            "draining_queue": draining_queue,
            "pending_frames": pending_frames,
            "capture_fps": capture_fps,
            "recent_cards": recent_cards[:18],
            "auto_stopped": auto_stopped,
            "auto_stop_reason": auto_stop_reason,
            "ocr_language_unavailable": ocr_lang_missing,
            "ocr_backend_failed": ocr_backend_failed,
            "last_error": last_error,
            "committed": bool(commit_res and commit_res.get("ok")),
            "commit_result": commit_res,
        }
        if include_sync:
            sync_status = self._compute_sync_status()
            out["sync_status"] = sync_status
            out["note_buckets"] = sync_status.get("note_buckets") or {}
            out["sync_meta"] = self.get_sync_meta()
        return out

    def start_note_live_scan(
        self,
        *,
        view_type: str = "auto",
        cur_main_actor_id: Optional[int] = None,
        min_rank: Optional[int] = None,
        interval_sec: float = 0.045,
        max_duration_sec: float = 360.0,
    ) -> dict[str, Any]:
        """开启笔记页后台 20+ FPS 高速异步只读跟拍（按用户品阶偏好：仅彩 / 默认彩+红 / 彩+红+金），并实时推送游戏内 HUD。"""
        try:
            import note_visual_scanner
            import screen_capture
        except Exception as exc:
            return {"ok": False, "error": f"笔记视觉识别模块加载失败：{exc}"}

        if min_rank is None:
            try:
                min_rank = int(lc.load_hud_config().get("note_scan_min_rank") or 6)
            except Exception:
                min_rank = 6
        use_min_rank = int(min_rank) if int(min_rank) in (5, 6, 7) else 6

        with self._live_scan_start_lock:
            with self._live_scan_lock:
                if self._note_live_scan.get("active"):
                    return self._build_note_live_snapshot(self._note_live_scan)
                equip_active = bool(self._equip_live_scan.get("active"))
                roster_active = bool(self._roster_live_scan.get("active"))
            if equip_active:
                self.stop_equip_live_scan(commit=True)
            if roster_active:
                self.stop_roster_live_scan(commit=True)

            with self._live_scan_lock:
                if self._note_live_scan.get("active"):
                    return self._build_note_live_snapshot(self._note_live_scan)

                ok_slot, lease_token, holder = storage_io.acquire_live_scan_slot(
                    "dashboard",
                    "note",
                    label="作战室笔记跟拍",
                )
                if not ok_slot:
                    holder_lbl = str((holder or {}).get("label") or (holder or {}).get("owner") or "其他跟拍会话")
                    return {
                        "ok": False,
                        "conflict": True,
                        "active": False,
                        "active_owner": holder,
                        "error": f"当前已有跟拍任务正在运行（{holder_lbl}），请等待完成或先停止该跟拍后再试。",
                    }

                try:
                    stop_evt = threading.Event()
                    known_friends = self._collect_known_friends()
                    session = note_visual_scanner.NoteVisualScanSession(
                        cur_main_actor_id=cur_main_actor_id,
                        known_friends=known_friends,
                        min_rank=use_min_rank,
                        include_gold_for_newbie=(use_min_rank == 6),
                        boundary_confirm_frames=2,
                        mixed_order_confirm_frames=2,
                        debounce_ghost_cards=True,
                        async_ocr=True,
                    )
                    cap_interval = max(0.025, min(0.50, float(interval_sec or 0.045)))
                    vt = str(view_type or "auto").strip() or "auto"

                    def _should_auto_stop(s) -> tuple[bool, str]:
                        if (
                            s.active_view == "train_note_main_view_v2"
                            and s.is_bucket_authoritative("own")
                            and len(s.buckets["own"].cards) >= 1
                        ):
                            own_bs = s.buckets["own"]
                            return True, ("cutoff" if getattr(own_bs, "gold_boundary_seen", False) else "bottom")
                        if (
                            s.active_view == "formation_train_note_select_view"
                            and all(s.is_bucket_authoritative(b) for b in ("own", "friend", "guild"))
                        ):
                            all_cut = all(
                                getattr(s.buckets[b], "gold_boundary_seen", False)
                                for b in ("own", "friend", "guild")
                            )
                            return True, ("cutoff" if all_cut else "bottom")
                        return False, ""

                    self._note_live_scan.update({
                        "active": True,
                        "finalizing": False,
                        "stop_event": stop_evt,
                        "session": session,
                        "pipeline": None,
                        "min_rank": use_min_rank,
                        "lease_token": lease_token,
                        "finalized": False,
                        "started_at": time.time(),
                        "finished_at": 0.0,
                        "valid_frames": 0,
                        "auto_stopped": False,
                        "auto_stop_reason": "",
                        "last_error": "",
                        "commit_result": None,
                    })
                    init_snap = self._build_note_live_snapshot(self._note_live_scan)
                    self._publish_hud_live_scan("note", init_snap)

                    my_token = lease_token

                    def _worker() -> None:
                        last_pub = time.monotonic()
                        last_speed_warn = False
                        finalized_by_worker = False
                        use_default_cap = bool(getattr(screen_capture.capture_game_frame, "_is_default_capture_fn", False))

                        try:
                            with screen_capture.WindowCaptureSession() as cap_sess:
                                def _capture_one():
                                    if use_default_cap and getattr(screen_capture.capture_game_frame, "_is_default_capture_fn", False):
                                        return cap_sess.capture()
                                    return screen_capture.capture_game_frame()

                                def _on_frame(feed: dict) -> None:
                                    nonlocal last_pub
                                    now_t = time.monotonic()
                                    with self._live_scan_lock:
                                        if self._note_live_scan.get("lease_token") != my_token:
                                            return
                                        self._note_live_scan["last_error"] = ""
                                        if feed.get("valid"):
                                            self._note_live_scan["valid_frames"] = int(self._note_live_scan.get("valid_frames") or 0) + 1
                                        snap_now = self._build_note_live_snapshot(self._note_live_scan)
                                    now_warn = bool(feed.get("continuity_broken") or feed.get("mixed_order_detected"))
                                    need_pub = (now_t - last_pub) >= 0.8 or bool(snap_now.get("scroll_speed_warn"))
                                    if feed.get("changed") or now_warn or need_pub:
                                        self._publish_hud_live_scan("note", snap_now)
                                        last_pub = now_t

                                def _on_err(msg: str) -> None:
                                    nonlocal last_pub
                                    now_t = time.monotonic()
                                    with self._live_scan_lock:
                                        if self._note_live_scan.get("lease_token") != my_token:
                                            return
                                        self._note_live_scan["last_error"] = str(msg or "")
                                        snap_now = self._build_note_live_snapshot(self._note_live_scan)
                                    if (now_t - last_pub) >= 1.0:
                                        self._publish_hud_live_scan("note", snap_now)
                                        last_pub = now_t

                                pipeline = note_visual_scanner.HighSpeedNoteScanPipeline(
                                    session,
                                    _capture_one,
                                    view_type=vt,
                                    capture_interval_sec=cap_interval,
                                    max_duration_sec=max(15.0, float(max_duration_sec or 360.0)),
                                    on_frame_result=_on_frame,
                                    on_capture_error=_on_err,
                                    should_auto_stop=_should_auto_stop,
                                )
                                with self._live_scan_lock:
                                    if self._note_live_scan.get("lease_token") != my_token:
                                        return
                                    self._note_live_scan["pipeline"] = pipeline
                                pipeline.start()

                                while not stop_evt.is_set() and not pipeline._done_evt.is_set():
                                    stop_evt.wait(0.15)
                                    now_t = time.monotonic()
                                    pm = pipeline.get_metrics()
                                    sw = bool(pm.get("scroll_speed_warn"))
                                    if sw != last_speed_warn or (now_t - last_pub) >= 1.0:
                                        last_speed_warn = sw
                                        with self._live_scan_lock:
                                            if self._note_live_scan.get("lease_token") != my_token:
                                                break
                                            snap_hb = self._build_note_live_snapshot(self._note_live_scan)
                                        self._publish_hud_live_scan("note", snap_hb)
                                        last_pub = now_t

                                auto_stopped_p, stop_reason_p = pipeline.stop_and_drain(drain=True, timeout=3.0)

                            if auto_stopped_p and not stop_evt.is_set():
                                finalized_by_worker = True
                                self._finalize_note_live_scan(
                                    auto_stopped=True,
                                    auto_stop_reason=stop_reason_p or "cutoff",
                                    commit=True,
                                    expected_token=my_token,
                                )
                                return
                        finally:
                            if not finalized_by_worker and not stop_evt.is_set():
                                self._finalize_note_live_scan(auto_stopped=False, commit=False, expected_token=my_token)

                    t = threading.Thread(target=_worker, name="dashboard-note-live-scan", daemon=True)
                    self._note_live_scan["thread"] = t
                    t.start()
                    return init_snap
                except Exception:
                    self._note_live_scan["active"] = False
                    self._note_live_scan["lease_token"] = None
                    storage_io.release_live_scan_slot(lease_token)
                    raise

    def _finalize_note_live_scan(
        self,
        *,
        auto_stopped: bool,
        auto_stop_reason: str = "",
        commit: bool,
        expected_token: Optional[str] = None,
    ) -> dict[str, Any]:
        with self._live_scan_lock:
            st = self._note_live_scan
            cur_token = st.get("lease_token")
            if expected_token is not None and cur_token != expected_token:
                return self._build_note_live_snapshot(st, include_sync=True)
            if st.get("finalized"):
                return self._build_note_live_snapshot(st, include_sync=True)
            if st.get("finalizing"):
                other_t = st.get("thread")
            else:
                other_t = None
                # 落盘与 OCR 队列收尾期间保持 active=True + finalizing=True，避免前端轮询抢先拉取旧缓存
                st["finalizing"] = True
                if auto_stopped:
                    st["auto_stopped"] = True
                    if auto_stop_reason:
                        st["auto_stop_reason"] = str(auto_stop_reason)
                stop_evt = st.get("stop_event")
                if stop_evt is not None:
                    stop_evt.set()
                sess = st.get("session")
                already_committed = bool(st.get("commit_result") and st["commit_result"].get("ok"))
                lease_token = cur_token

        if other_t is not None:
            if other_t.is_alive() and other_t is not threading.current_thread():
                other_t.join(timeout=15.0)
            with self._live_scan_lock:
                return self._build_note_live_snapshot(self._note_live_scan, include_sync=True)

        try:
            commit_res = None
            has_data = bool(
                sess is not None
                and (
                    any(len(b.cards) > 0 for b in sess.buckets.values())
                    or any(sess.is_bucket_authoritative(bname) for bname in sess.buckets)
                    or len(sess.detail_updates) > 0
                )
            )
            if commit and sess is not None and not already_committed and has_data:
                try:
                    commit_res = sess.commit_to_pool(pool_file=_get_note_pool_file(ensure_parent=True))
                except Exception as exc:
                    commit_res = {"ok": False, "error": str(exc)}
                if commit_res and commit_res.get("ok"):
                    self.invalidate_caches()
                    self._record_sync_revision(pools=True, event={"kind": "pools", "label": "已完成笔记跟拍并刷新配对"})
                    try:
                        export_static_snapshot(self)
                    except Exception:
                        pass
                    self._trigger_cloud_push_background()
            if sess is not None and hasattr(sess, "close"):
                try:
                    sess.close()
                except Exception:
                    pass

            with self._live_scan_lock:
                if self._note_live_scan.get("lease_token") == lease_token:
                    if commit_res is not None:
                        self._note_live_scan["commit_result"] = commit_res
                    self._note_live_scan["pipeline"] = None
                    self._note_live_scan["finalized"] = True
                    self._note_live_scan["finalizing"] = False
                    self._note_live_scan["active"] = False
                    self._note_live_scan["finished_at"] = time.time()
                final_snap = self._build_note_live_snapshot(self._note_live_scan, include_sync=True)
            self._publish_hud_live_scan("note", final_snap)
            return final_snap
        except Exception:
            with self._live_scan_lock:
                if self._note_live_scan.get("lease_token") == lease_token:
                    self._note_live_scan["finalized"] = True
                    self._note_live_scan["finalizing"] = False
                    self._note_live_scan["active"] = False
                    self._note_live_scan["finished_at"] = time.time()
            raise
        finally:
            storage_io.release_live_scan_slot(lease_token)

    def get_note_live_scan_status(self) -> dict[str, Any]:
        with self._live_scan_lock:
            is_active = bool(self._note_live_scan.get("active")) or bool(self._note_live_scan.get("finalizing"))
            include_sync = (not is_active) and bool(self._note_live_scan.get("commit_result"))
            return self._build_note_live_snapshot(self._note_live_scan, include_sync=include_sync)

    def stop_note_live_scan(self, *, commit: bool = True) -> dict[str, Any]:
        with self._live_scan_lock:
            stop_evt = self._note_live_scan.get("stop_event")
            t = self._note_live_scan.get("thread")
            cur_token = self._note_live_scan.get("lease_token")
            if stop_evt is not None:
                stop_evt.set()
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=15.0)
        return self._finalize_note_live_scan(auto_stopped=False, commit=commit, expected_token=cur_token)

    def get_roster(self) -> dict[str, Any]:
        import roster_pool as _rp

        return {
            "ok": True,
            **_rp.summarize_roster_pool(),
        }

    def update_roster_config(self, body: dict[str, Any]) -> dict[str, Any]:
        import roster_pool as _rp

        pool = _rp.update_roster_config(body if isinstance(body, dict) else {})
        self.invalidate_caches()
        return {
            "ok": True,
            "config": pool.get("config"),
            "roster_summary": _rp.summarize_roster_pool(pool),
        }

    def run_roster_backfill(self) -> dict[str, Any]:
        import roster_pool as _rp

        res = _rp.run_layer2_backfill_on_pool(docs_dir=self.docs_dir)
        self.invalidate_caches()
        return {
            **res,
            "roster_summary": _rp.summarize_roster_pool(),
        }

    def archive_roster_cards(self, body: dict[str, Any]) -> dict[str, Any]:
        import roster_pool as _rp

        payload = body if isinstance(body, dict) else {}
        keys = payload.get("card_keys")
        if keys is None and payload.get("card_key"):
            keys = [str(payload.get("card_key") or "")]
        reason = str(payload.get("reason") or "manual_decomposed").strip() or "manual_decomposed"
        res = _rp.archive_roster_cards(keys, reason=reason)
        if not res.get("ok"):
            return {
                "ok": False,
                "reason": res.get("reason") or "archive_failed",
                "error": "未找到可移出的球员卡",
            }
        self.invalidate_caches()
        return {
            "ok": True,
            "archived_count": int(res.get("archived_count") or 0),
            "archived_cards": res.get("archived_cards") or [],
            "roster_summary": _rp.summarize_roster_pool(res.get("pool")),
        }

    def restore_roster_card(self, body: dict[str, Any]) -> dict[str, Any]:
        import roster_pool as _rp

        payload = body if isinstance(body, dict) else {}
        keys = payload.get("card_keys")
        if keys is None and payload.get("card_key"):
            keys = [str(payload.get("card_key") or "")]
        res = _rp.restore_roster_cards(keys)
        if not res.get("ok"):
            return {
                "ok": False,
                "reason": res.get("reason") or "restore_failed",
                "error": "归档中未找到可还原的球员卡",
            }
        self.invalidate_caches()
        return {
            "ok": True,
            "restored": True,
            "restored_count": int(res.get("restored_count") or 0),
            "card": res.get("card"),
            "restored_cards": res.get("restored_cards") or [],
            "roster_summary": _rp.summarize_roster_pool(res.get("pool")),
        }

    def scan_roster_image(self, body: dict[str, Any]) -> dict[str, Any]:
        """接收单帧图片（本地路径或 base64），自动识别列表页或详情/结算页并安全增量入库。"""
        import base64
        import io
        from PIL import Image as _PilImage
        import roster_detail_parser as _rdp
        import roster_pool as _rp
        import roster_visual_scanner as _rvs

        data = body if isinstance(body, dict) else {}
        img_obj = None
        img_path = str(data.get("image_path") or "").strip()
        b64_raw = str(data.get("image_base64") or "").strip()

        if img_path and os.path.isfile(img_path):
            with _PilImage.open(img_path) as im:
                img_obj = im.convert("RGB")
        elif b64_raw:
            if "," in b64_raw and b64_raw.startswith("data:"):
                b64_raw = b64_raw.split(",", 1)[1]
            try:
                raw_bytes = base64.b64decode(b64_raw)
                with _PilImage.open(io.BytesIO(raw_bytes)) as im:
                    img_obj = im.convert("RGB")
            except Exception as exc:
                return {"ok": False, "error": f"图片解码失败：{exc}"}
        else:
            return {"ok": False, "error": "缺少有效图片（image_path 或 image_base64）"}

        mode = str(data.get("mode") or "auto").strip().lower()
        # 1) 优先尝试详情/结算页识别
        if mode in ("auto", "detail"):
            det = _rdp.scan_roster_detail_frame(img_obj, min_score_filter=0, require_own_card=True)
            if det.get("skipped_other_player"):
                return {"ok": False, "error": "检测到这是他人展示或只读球员详情页（缺少左下角「标签」按钮），已自动跳过以免污染你的球员库"}
            if det.get("ok") and not det.get("skipped_below_threshold"):
                up = _rp.upsert_roster_detail(det["card"], docs_dir=self.docs_dir, auto_backfill=True)
                self.invalidate_caches()
                return {
                    "ok": True,
                    "detected_mode": det.get("view_kind") or "detail",
                    "action": up.get("action"),
                    "card": up.get("card"),
                    "roster_summary": _rp.summarize_roster_pool(),
                }
            if mode == "detail":
                return {"ok": False, "error": "未检测到注册球员详情页或结算页"}

        # 2) 列表页单帧增量扫描（单帧不触发权威核销，绝不误删）
        lst = _rvs.scan_roster_list_frame(img_obj, require_list_view=(mode == "auto"))
        if not lst.get("ok") or not lst.get("cards"):
            return {"ok": False, "error": "未在图片中识别到注册球员列表或详情页"}

        cfg = _rp.load_roster_pool().get("config") or _rp.DEFAULT_ROSTER_CONFIG
        cutoff_tier = str(data.get("cutoff_tier") or cfg.get("cutoff_tier") or "SS")
        min_score = int(data.get("min_score") or cfg.get("min_score") or _rp.DEFAULT_ROSTER_CONFIG["min_score"])
        eff_min = _rp.resolve_cutoff_min_score(cutoff_tier, min_score)
        keep_cards = [c for c in lst["cards"] if c.get("in_team") or int(c.get("score") or 0) >= eff_min]
        merged = _rp.merge_roster_sweep(
            keep_cards,
            authoritative_sweep=False,
            cutoff_tier=cutoff_tier,
            min_score=eff_min,
            docs_dir=self.docs_dir,
            auto_backfill=True,
        )
        self.invalidate_caches()
        return {
            "ok": True,
            "detected_mode": "list_single_frame",
            "scanned_count": len(keep_cards),
            "added": merged.get("added", 0),
            "updated": merged.get("updated", 0),
            "roster_summary": _rp.summarize_roster_pool(merged.get("pool")),
        }

    def _build_roster_live_snapshot(self, st: dict[str, Any], *, include_summary: bool = False) -> dict[str, Any]:
        sess = st.get("session")
        base_snap = sess.get_status_snapshot() if sess is not None else {
            "kind": "roster",
            "active": False,
            "phase_state": "idle",
            "cutoff_tier": "SS",
            "min_score": 9000,
            "card_count": 0,
            "in_team_count": 0,
            "non_team_count": 0,
            "frame_count": 0,
            "valid_frame_count": 0,
            "cutoff_reached": False,
            "bottom_reached": False,
            "can_authoritative_sweep": False,
            "filter_active": False,
            "mixed_order_detected": False,
            "continuity_broken": False,
            "completed": False,
            "message": "",
        }
        finalizing = bool(st.get("finalizing"))
        active = bool(st.get("active")) or finalizing
        last_error = str(st.get("last_error") or "")
        commit_ok = bool(st.get("commit_result") and st["commit_result"].get("ok"))
        if finalizing:
            phase_state = "committing"
        elif active:
            phase_state = "waiting" if last_error else str(base_snap.get("phase_state") or "scanning")
        elif commit_ok:
            phase_state = "done"
        else:
            phase_state = "idle"
        out = dict(base_snap)
        out.update({
            "ok": True,
            "active": active,
            "finalizing": finalizing,
            "phase_state": phase_state,
            "auto_stopped": bool(st.get("auto_stopped")),
            "last_error": last_error,
            "started_at": float(st.get("started_at") or 0.0),
            "finished_at": float(st.get("finished_at") or 0.0),
            "committed": commit_ok,
            "commit_result": {
                k: v for k, v in (st.get("commit_result") or {}).items()
                if k != "pool"
            } if isinstance(st.get("commit_result"), dict) else None,
        })
        if finalizing:
            out["message"] = "正在核销入库…"
        elif not active and not commit_ok and float(st.get("started_at") or 0.0) > 0:
            if int(base_snap.get("card_count") or 0) <= 0 and not last_error:
                out["message"] = "本次跟拍已停止，暂未识别到注册球员卡；请打开游戏「注册球员」列表再试。"
        if include_summary:
            try:
                import roster_pool as _rp

                out["roster_summary"] = _rp.summarize_roster_pool()
            except Exception:
                pass
        return out

    def start_roster_live_scan(
        self,
        *,
        cutoff_tier: Optional[str] = None,
        min_score: Optional[int] = None,
        interval_sec: float = 0.15,
        max_duration_sec: float = 150.0,
    ) -> dict[str, Any]:
        """开启注册球员列表后台连续只读跟拍：滑至停扫线自动核销入库并停止。"""
        try:
            import roster_pool as _rp
            import roster_visual_scanner as _rvs
            import screen_capture
        except Exception as exc:
            return {"ok": False, "error": f"注册球员跟拍模块加载失败：{exc}"}

        with self._live_scan_start_lock:
            with self._live_scan_lock:
                if self._roster_live_scan.get("active"):
                    return self._build_roster_live_snapshot(self._roster_live_scan)
                equip_active = bool(self._equip_live_scan.get("active"))
                note_active = bool(self._note_live_scan.get("active"))
            if equip_active:
                self.stop_equip_live_scan(commit=True)
            if note_active:
                self.stop_note_live_scan(commit=True)

            with self._live_scan_lock:
                if self._roster_live_scan.get("active"):
                    return self._build_roster_live_snapshot(self._roster_live_scan)

                ok_slot, lease_token, holder = storage_io.acquire_live_scan_slot(
                    "dashboard",
                    "roster",
                    label="作战室注册球员跟拍",
                )
                if not ok_slot:
                    holder_lbl = str((holder or {}).get("label") or (holder or {}).get("owner") or "其他跟拍会话")
                    return {
                        "ok": False,
                        "conflict": True,
                        "active": False,
                        "active_owner": holder,
                        "error": f"当前已有跟拍任务正在运行（{holder_lbl}），请等待完成或先停止该跟拍后再试。",
                    }

                try:
                    pool_cfg = (_rp.load_roster_pool().get("config") or _rp.DEFAULT_ROSTER_CONFIG)
                    use_tier = str(cutoff_tier or pool_cfg.get("cutoff_tier") or "SS").strip().upper()
                    use_min = int(min_score) if (min_score is not None and int(min_score) > 0) else int(pool_cfg.get("min_score") or _rp.DEFAULT_ROSTER_CONFIG["min_score"])
                    use_min = _rp.resolve_cutoff_min_score(use_tier, use_min)

                    stop_evt = threading.Event()
                    session = _rvs.RosterVisualScanSession(
                        cutoff_tier=use_tier,
                        min_score=use_min,
                        docs_dir=self.docs_dir,
                        defer_layer2_hints=True,
                    )
                    self._roster_live_scan.update({
                        "active": True,
                        "finalizing": False,
                        "stop_event": stop_evt,
                        "session": session,
                        "lease_token": lease_token,
                        "finalized": False,
                        "started_at": time.time(),
                        "finished_at": 0.0,
                        "auto_stopped": False,
                        "last_error": "",
                        "commit_result": None,
                    })
                    init_snap = self._build_roster_live_snapshot(self._roster_live_scan)
                    self._publish_hud_live_scan("roster", init_snap)

                    my_token = lease_token

                    def _worker() -> None:
                        poll = max(0.10, min(2.0, float(interval_sec or 0.15)))
                        deadline = time.time() + max(15.0, float(max_duration_sec or 150.0))
                        last_pub = time.monotonic()
                        finalized_by_worker = False
                        try:
                            while not stop_evt.is_set():
                                t_loop = time.monotonic()
                                if time.time() >= deadline:
                                    finalized_by_worker = True
                                    self._finalize_roster_live_scan(auto_stopped=True, commit=True, expected_token=my_token)
                                    return
                                try:
                                    img = screen_capture.capture_game_frame()
                                    need_pub = (time.monotonic() - last_pub) >= 1.0
                                    if img is None:
                                        with self._live_scan_lock:
                                            if self._roster_live_scan.get("lease_token") != my_token:
                                                return
                                            prev_err = self._roster_live_scan.get("last_error") or ""
                                            err_msg = "未检测到可见的《篮球少女》游戏窗口，请切回游戏打开「注册球员」列表。"
                                            self._roster_live_scan["last_error"] = err_msg
                                            snap_now = self._build_roster_live_snapshot(self._roster_live_scan)
                                        if need_pub or prev_err != err_msg:
                                            self._publish_hud_live_scan("roster", snap_now)
                                            last_pub = time.monotonic()
                                    else:
                                        st_frame = session.feed_image(img)
                                        with self._live_scan_lock:
                                            if self._roster_live_scan.get("lease_token") != my_token:
                                                return
                                            had_err = bool(self._roster_live_scan.get("last_error"))
                                            self._roster_live_scan["last_error"] = ""
                                            snap_now = self._build_roster_live_snapshot(self._roster_live_scan)
                                        if st_frame.get("completed"):
                                            self._publish_hud_live_scan("roster", snap_now)
                                            finalized_by_worker = True
                                            self._finalize_roster_live_scan(auto_stopped=True, commit=True, expected_token=my_token)
                                            return
                                        if (
                                            st_frame.get("changed")
                                            or had_err
                                            or st_frame.get("continuity_broken")
                                            or st_frame.get("mixed_order_detected")
                                            or st_frame.get("filter_active")
                                            or need_pub
                                        ):
                                            self._publish_hud_live_scan("roster", snap_now)
                                            last_pub = time.monotonic()
                                except Exception as exc:
                                    with self._live_scan_lock:
                                        if self._roster_live_scan.get("lease_token") == my_token:
                                            self._roster_live_scan["last_error"] = f"跟拍帧异常：{exc}"
                                elapsed = time.monotonic() - t_loop
                                stop_evt.wait(max(0.02, poll - elapsed))
                        finally:
                            if not finalized_by_worker and not stop_evt.is_set():
                                self._finalize_roster_live_scan(auto_stopped=False, commit=False, expected_token=my_token)

                    t = threading.Thread(target=_worker, name="DashboardRosterLiveScan", daemon=True)
                    self._roster_live_scan["thread"] = t
                    t.start()
                    return init_snap
                except Exception as exc:
                    self._roster_live_scan["active"] = False
                    self._roster_live_scan["finalizing"] = False
                    self._roster_live_scan["lease_token"] = None
                    self._roster_live_scan["session"] = None
                    storage_io.release_live_scan_slot(lease_token)
                    return {"ok": False, "error": f"启动注册球员跟拍失败：{exc}"}

    def _finalize_roster_live_scan(
        self,
        *,
        auto_stopped: bool,
        commit: bool,
        expected_token: Optional[str] = None,
    ) -> dict[str, Any]:
        with self._live_scan_lock:
            cur_token = self._roster_live_scan.get("lease_token")
            if expected_token is not None and cur_token != expected_token:
                return self._build_roster_live_snapshot(self._roster_live_scan, include_summary=True)
            if self._roster_live_scan.get("finalized"):
                return self._build_roster_live_snapshot(self._roster_live_scan, include_summary=True)
            if self._roster_live_scan.get("finalizing"):
                other_t = self._roster_live_scan.get("thread")
            else:
                other_t = None
                # 落盘期间保持 active=True + finalizing=True，避免前端轮询提前看到 active=False 而拿到旧总览数据
                self._roster_live_scan["finalizing"] = True
                self._roster_live_scan["auto_stopped"] = bool(auto_stopped)
                stop_evt = self._roster_live_scan.get("stop_event")
                if stop_evt is not None:
                    stop_evt.set()
                sess = self._roster_live_scan.get("session")
                lease_token = cur_token

        if other_t is not None:
            if other_t.is_alive() and other_t is not threading.current_thread():
                other_t.join(timeout=6.0)
            with self._live_scan_lock:
                return self._build_roster_live_snapshot(self._roster_live_scan, include_summary=True)

        try:
            commit_res = None
            if commit and sess is not None and len(sess.cards_by_key) > 0:
                try:
                    commit_res = sess.finalize_and_save()
                except Exception as exc:
                    commit_res = {"ok": False, "error": str(exc)}
                if commit_res and commit_res.get("ok"):
                    self.invalidate_caches()
                    self._record_sync_revision(pools=True, event={"kind": "pools", "label": "已完成注册球员库跟拍"})
                    try:
                        export_static_snapshot(self)
                    except Exception:
                        pass
            with self._live_scan_lock:
                if self._roster_live_scan.get("lease_token") == lease_token:
                    self._roster_live_scan["commit_result"] = commit_res
                    self._roster_live_scan["finalized"] = True
                    self._roster_live_scan["finalizing"] = False
                    self._roster_live_scan["active"] = False
                    self._roster_live_scan["finished_at"] = time.time()
                final_snap = self._build_roster_live_snapshot(self._roster_live_scan, include_summary=True)
            self._publish_hud_live_scan("roster", final_snap)
            return final_snap
        except Exception:
            with self._live_scan_lock:
                if self._roster_live_scan.get("lease_token") == lease_token:
                    self._roster_live_scan["finalized"] = True
                    self._roster_live_scan["finalizing"] = False
                    self._roster_live_scan["active"] = False
                    self._roster_live_scan["finished_at"] = time.time()
            raise
        finally:
            storage_io.release_live_scan_slot(lease_token)

    def get_roster_live_scan_status(self) -> dict[str, Any]:
        with self._live_scan_lock:
            is_active = bool(self._roster_live_scan.get("active")) or bool(self._roster_live_scan.get("finalizing"))
            return self._build_roster_live_snapshot(self._roster_live_scan, include_summary=not is_active)

    def stop_roster_live_scan(self, *, commit: bool = True) -> dict[str, Any]:
        with self._live_scan_lock:
            stop_evt = self._roster_live_scan.get("stop_event")
            t = self._roster_live_scan.get("thread")
            cur_token = self._roster_live_scan.get("lease_token")
            if stop_evt is not None:
                stop_evt.set()
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=4.0)
        return self._finalize_roster_live_scan(auto_stopped=False, commit=commit, expected_token=cur_token)

    def close_live_scans(self, *, commit: bool = False) -> None:
        """退出收口：停止作战室全部活跃视觉跟拍线程并释放跨模块互斥槽位。"""
        with self._live_scan_lock:
            equip_active = bool(self._equip_live_scan.get("active")) or (
                self._equip_live_scan.get("thread") is not None
                and self._equip_live_scan["thread"].is_alive()
            )
            note_active = bool(self._note_live_scan.get("active")) or (
                self._note_live_scan.get("thread") is not None
                and self._note_live_scan["thread"].is_alive()
            )
            roster_active = bool(self._roster_live_scan.get("active")) or (
                self._roster_live_scan.get("thread") is not None
                and self._roster_live_scan["thread"].is_alive()
            )
        if equip_active:
            try:
                self.stop_equip_live_scan(commit=commit)
            except Exception:
                pass
        if note_active:
            try:
                self.stop_note_live_scan(commit=commit)
            except Exception:
                pass
        if roster_active:
            try:
                self.stop_roster_live_scan(commit=commit)
            except Exception:
                pass

    def get_cloud_sync_status(self, docs_dir: Optional[str] = None) -> dict[str, Any]:
        """返回严格脱敏后的云漫游配置与账号锚点探测状态（绝不泄露明文口令或原始 UID）。"""
        d_dir = docs_dir or self.docs_dir
        cfg = cloud_sync.load_cloud_sync_config()
        sanitized = cloud_sync.get_sanitized_cloud_sync_config(cfg=cfg)
        explicit_uid = cfg.get("account_uid_override") or None
        detected_uid = cloud_sync.detect_account_uid(docs_dir=d_dir, explicit_uid=explicit_uid)
        uid_hint = cloud_sync.mask_account_uid(detected_uid) if detected_uid else sanitized.get("account_uid_hint", "")
        sanitized["account_uid_hint"] = uid_hint
        return {
            "ok": True,
            "config": sanitized,
            "uid_detected": bool(detected_uid),
            "account_uid_hint": uid_hint,
            "default_endpoint": cloud_sync.resolve_default_sync_endpoint(),
        }

    def update_cloud_sync_config(self, body: dict) -> dict[str, Any]:
        """更新多端加密漫游设置（启停、随机生成易读口令、保存自定义口令/endpoint），响应严格脱敏。"""
        data = body if isinstance(body, dict) else {}
        generated_pass = ""
        if data.get("generate_passphrase"):
            generated_pass = cloud_sync.generate_passphrase()

        passphrase_arg = None
        if data.get("clear_passphrase"):
            passphrase_arg = ""
        elif "passphrase" in data and data.get("passphrase") is not None:
            raw_p = str(data.get("passphrase") or "").strip()
            if raw_p:
                passphrase_arg = raw_p
        elif generated_pass and bool(data.get("save_generated", True)):
            passphrase_arg = generated_pass

        enabled_arg = None if "enabled" not in data or data.get("enabled") is None else bool(data.get("enabled"))
        endpoint_arg = (
            str(data.get("endpoint") or "").strip()
            if ("endpoint" in data and data.get("endpoint") is not None)
            else None
        )
        uid_ov_arg = (
            str(data.get("account_uid_override") or "").strip()
            if ("account_uid_override" in data and data.get("account_uid_override") is not None)
            else None
        )
        auto_start_arg = (
            None
            if "auto_sync_on_startup" not in data or data.get("auto_sync_on_startup") is None
            else bool(data.get("auto_sync_on_startup"))
        )
        auto_push_arg = (
            None
            if "auto_push_on_change" not in data or data.get("auto_push_on_change") is None
            else bool(data.get("auto_push_on_change"))
        )

        # 若仅请求预览生成随机口令（save_generated=False 且无其他配置变动），不覆写磁盘配置
        only_preview_gen = (
            bool(generated_pass)
            and not bool(data.get("save_generated", True))
            and enabled_arg is None
            and passphrase_arg is None
            and endpoint_arg is None
            and uid_ov_arg is None
            and auto_start_arg is None
            and auto_push_arg is None
        )
        if not only_preview_gen:
            cloud_sync.configure_cloud_sync(
                enabled=enabled_arg,
                passphrase=passphrase_arg,
                endpoint=endpoint_arg,
                account_uid_override=uid_ov_arg,
                auto_sync_on_startup=auto_start_arg,
                auto_push_on_change=auto_push_arg,
            )

        status = self.get_cloud_sync_status()
        out: dict[str, Any] = {
            "ok": True,
            "status": status,
        }
        if generated_pass:
            out["generated_passphrase"] = generated_pass
        return out

    def trigger_cloud_sync_now(self, docs_dir: Optional[str] = None) -> dict[str, Any]:
        """手动一键执行零知识端到端双向同步，并在成功后刷新本地缓存与快照。"""
        d_dir = docs_dir or self.docs_dir
        res = cloud_sync.sync_now(docs_dir=d_dir)
        if res.get("ok"):
            self.invalidate_caches()
            self._record_sync_revision(pools=True, event={"kind": "pools", "label": "已完成云端同步"})
            try:
                export_static_snapshot(self)
            except Exception:
                pass
        out = dict(res)
        out["cloud_status"] = self.get_cloud_sync_status(docs_dir=d_dir)
        out["sync_status"] = self._compute_sync_status()
        out["sync_meta"] = self.get_sync_meta()
        return out

    def get_overview(self) -> dict:
        self.check_profile_revision(rebuild_snapshot=True)
        runs = self._get_runs_enriched()
        note_pool = _safe_read_json(_get_note_pool_file(), {})
        equip_pool = _safe_read_json(_get_equip_pool_file(), {})
        daily_queue = _safe_read_json(_get_daily_queue_file(), {})
        account_meta = _parse_account_diamonds()

        # 1. 五位置最高评分底座（从全部真实归档实时汇总）
        pos_best: dict[str, dict] = {
            p: {
                "pos": p,
                "pos_cn": POS_CN[p],
                "best_rank": 0,
                "best_char": "",
                "best_char_id": None,
                "best_head": "",
                "best_run_id": "",
                "best_is_blizzard": False,
                "auto_est": 0,
                "is_10k": False,
                "run_count": 0,
            }
            for p in POS_ORDER
        }
        char_best: dict[int, dict] = {}
        blizzard_run_keys: set[tuple[int, int]] = set()
        for r in runs:
            pos = r["main_pos"]
            rk = r["final_rank"]
            cid = r["main_char_id"]
            is_blizz_r = bool(r.get("is_blizzard"))
            if is_blizz_r and cid and rk > 0:
                blizzard_run_keys.add((int(cid), int(rk)))
            if pos in pos_best:
                pos_best[pos]["run_count"] += 1
                if rk > pos_best[pos]["best_rank"]:
                    pos_best[pos].update({
                        "best_rank": rk,
                        "best_char": r["main_name"],
                        "best_char_id": cid,
                        "best_head": r["main_head"],
                        "best_run_id": r["run_id"],
                        "best_is_blizzard": is_blizz_r,
                        "auto_est": int(round(rk * 0.97)),
                        "is_10k": rk >= (12000 if is_blizz_r else 10000),
                    })
            if cid:
                if cid not in char_best or rk > char_best[cid]["best_rank"]:
                    char_best[cid] = {
                        "best_rank": rk,
                        "best_run_id": r["run_id"],
                        "run_count": char_best.get(cid, {}).get("run_count", 0) + 1,
                    }
                else:
                    char_best[cid]["run_count"] += 1

        # 2. 核心统计 KPI
        total_runs = len(runs)
        ranks = [r["final_rank"] for r in runs if r["final_rank"] > 0]
        over_10k = sum(1 for x in ranks if x >= 10000)
        recent10 = ranks[-10:] if ranks else []
        prev10 = ranks[-20:-10] if len(ranks) > 10 else []

        best_run = max((r for r in runs if r["final_rank"] > 0), key=lambda r: r["final_rank"], default=None)
        covered_positions = [p for p in pos_best.values() if p["best_rank"] > 0]
        pos_avg_best_rank = (
            round(sum(p["best_rank"] for p in covered_positions) / len(covered_positions))
            if covered_positions else 0
        )
        pos_avg_auto_est = (
            round(sum(p["auto_est"] for p in covered_positions) / len(covered_positions))
            if covered_positions else 0
        )
        weakest_pos = min(covered_positions, key=lambda p: p["best_rank"], default=None)

        own_notes_dict = note_pool.get("own_notes") or {}
        rainbow_own_notes = [n for n in own_notes_dict.values() if int(n.get("rank") or 0) >= 7]
        rainbow_chars = sorted({int(n.get("actor_id") or 0) for n in rainbow_own_notes if n.get("actor_id")})

        # 3. 养成队列与瓶颈摘要（丰富头像与最新历史最高分）
        bottlenecks = []
        for b in daily_queue.get("bottlenecks") or []:
            cid = b.get("char_id")
            live_best = char_best.get(cid, {}).get("best_rank", 0) if cid else 0
            cur_best = max(int(b.get("current_best_rank") or 0), live_best)
            target_rk = int(b.get("target_rank") or 0)
            bottlenecks.append({
                "char_id": cid,
                "char_name": b.get("char_name", ""),
                "full_name": b.get("full_name", ""),
                "role": b.get("role", ""),
                "priority": int(b.get("priority") or 99),
                "focus_stat": b.get("focus_stat", ""),
                "current_best_rank": cur_best,
                "target_rank": target_rk,
                "rank_gap": max(0, target_rk - cur_best),
                "has_rainbow_note": cid in rainbow_chars,
                "primary_bottleneck": b.get("primary_bottleneck", ""),
                "advice": b.get("advice", ""),
                "head": _head_url(cid, self.head_map),
            })

        queue_slots = []
        for q in daily_queue.get("queue") or []:
            cid = q.get("char_id")
            queue_slots.append({
                "slot": q.get("slot"),
                "char_id": cid,
                "char_name": q.get("char_name", ""),
                "head": _head_url(cid, self.head_map),
                "purpose": q.get("purpose", ""),
                "focus_stat": q.get("focus_stat", ""),
                "strategy": q.get("strategy", ""),
                "notes": q.get("notes") or {},
                "equipments": q.get("equipments") or {},
                "reason": q.get("reason", ""),
            })

        # 4. 筛选下拉所需的已出场角色列表 + 主力战绩速览墙数据
        played_chars = []
        seen_c = set()
        char_agg: dict[str, dict[str, Any]] = {}
        for r in runs:
            mn = r["main_name"]
            cid = r["main_char_id"]
            rk = int(r.get("final_rank") or 0)
            key = str(cid) if cid else mn
            if not key:
                continue
            ag = char_agg.get(key)
            if ag is None:
                ag = {
                    "char_id": cid,
                    "name": mn,
                    "pos": r["main_pos"],
                    "head": r["main_head"],
                    "best_rank": 0,
                    "best_run_id": "",
                    "best_is_blizzard": False,
                    "has_blizzard_run": False,
                    "rank_sum": 0,
                    "valid_runs": 0,
                    "run_count": 0,
                    "has_rainbow_note": bool(cid and cid in rainbow_chars),
                }
                char_agg[key] = ag
            ag["run_count"] += 1
            if r.get("is_blizzard"):
                ag["has_blizzard_run"] = True
            if rk > 0:
                ag["rank_sum"] += rk
                ag["valid_runs"] += 1
                if rk > ag["best_rank"]:
                    ag["best_rank"] = rk
                    ag["best_run_id"] = r["run_id"]
                    ag["best_is_blizzard"] = bool(r.get("is_blizzard"))

        char_records = []
        for ag in char_agg.values():
            avg_rk = round(ag["rank_sum"] / ag["valid_runs"]) if ag["valid_runs"] > 0 else 0
            char_records.append({
                "char_id": ag["char_id"],
                "name": ag["name"],
                "pos": ag["pos"],
                "head": ag["head"],
                "best_rank": ag["best_rank"],
                "avg_rank": avg_rk,
                "run_count": ag["run_count"],
                "best_run_id": ag["best_run_id"],
                "best_is_blizzard": ag["best_is_blizzard"],
                "has_blizzard_run": ag["has_blizzard_run"],
                "has_rainbow_note": ag["has_rainbow_note"],
            })
        char_records.sort(key=lambda x: (-x["best_rank"], -x["run_count"], x["name"]))

        for r in reversed(runs):
            mn = r["main_name"]
            if mn and mn not in seen_c:
                seen_c.add(mn)
                played_chars.append({
                    "name": mn,
                    "char_id": r["main_char_id"],
                    "pos": r["main_pos"],
                    "head": r["main_head"],
                })

        sync_status = self._compute_sync_status(runs=runs, note_pool=note_pool, equip_pool=equip_pool)
        try:
            import roster_pool as _rp

            roster_summary = _rp.summarize_roster_pool()
            if isinstance(roster_summary, dict) and blizzard_run_keys:
                for lst_key in ("cards", "archived_cards", "best_per_actor"):
                    for rc in roster_summary.get(lst_key) or []:
                        if isinstance(rc, dict) and not rc.get("is_blizzard"):
                            rc_aid = int(rc.get("actor_id") or 0)
                            rc_sc = int(rc.get("score") or 0)
                            if (rc_aid, rc_sc) in blizzard_run_keys:
                                rc["is_blizzard"] = True
        except Exception:
            roster_summary = None

        return {
            "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "sync_status": sync_status,
            "roster_summary": roster_summary,
            "char_records": char_records,
            "kpi": {
                "total_runs": total_runs,
                "best_rank": best_run["final_rank"] if best_run else 0,
                "best_char": best_run["main_name"] if best_run else "",
                "best_pos": best_run["main_pos"] if best_run else "",
                "best_run_id": best_run["run_id"] if best_run else "",
                "avg_rank_all": round(sum(ranks) / len(ranks), 1) if ranks else 0.0,
                "avg_rank_recent10": round(sum(recent10) / len(recent10), 1) if recent10 else 0.0,
                "avg_rank_prev10": round(sum(prev10) / len(prev10), 1) if prev10 else 0.0,
                "over_10k_count": over_10k,
                "pos_10k_count": sum(1 for p in pos_best.values() if p["is_10k"]),
                "pos_covered_count": len(covered_positions),
                "pos_avg_best_rank": pos_avg_best_rank,
                "pos_avg_auto_est": pos_avg_auto_est,
                "pos_min_pos": weakest_pos["pos"] if weakest_pos else "",
                "pos_min_rank": weakest_pos["best_rank"] if weakest_pos else 0,
                "own_notes_total": len(own_notes_dict),
                "rainbow_notes_count": len(rainbow_own_notes),
                "rainbow_chars_count": len(rainbow_chars),
                "borrowed_notes_total": len(note_pool.get("borrowed_notes") or {}),
                "diamonds": account_meta["diamonds"],
            },
            "positions": [pos_best[p] for p in POS_ORDER],
            "bottlenecks": bottlenecks,
            "queue": queue_slots,
            "goal_warnings": daily_queue.get("goal_warnings") or [],
            "played_chars": played_chars,
            "runs": runs,
            "daily_progress": self.get_daily_progress(),
        }

    def get_daily_progress(self, log_dir: Optional[str] = None) -> dict:
        ld = log_dir or self.log_dir
        try:
            return daily_tracker.get_daily_progress(
                logs_dir=ld,
                cache_file=_get_daily_status_file(),
                base_dir=_base_override(),
            )
        except Exception as exc:
            return {
                "day_key": "",
                "reset_hour": daily_tracker.DAILY_RESET_HOUR,
                "reset_label": f"{daily_tracker.DAILY_RESET_HOUR:02d}:00 重置",
                "logs_found": False,
                "scanned_files": 0,
                "edu_runs_today": 0,
                "core_all_done": False,
                "has_manual_override": False,
                "error": str(exc),
            }

    def adjust_daily_progress(self, key: str, action: str, log_dir: Optional[str] = None) -> dict:
        ld = log_dir or self.log_dir
        try:
            data = daily_tracker.adjust_daily_progress(
                key=key,
                action=action,
                logs_dir=ld,
                cache_file=_get_daily_status_file(ensure_parent=True),
                base_dir=_base_override(),
            )
            return {"ok": True, "daily_progress": data}
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        except Exception as exc:
            return {"ok": False, "error": f"保存每日进度调整失败: {exc}"}

    def _build_run_detail_from_parts(self, run_id: str, summary: Optional[dict], fp: Optional[str]) -> Optional[dict]:
        detail = _safe_read_json(fp, None) if fp else None
        if not detail and not summary:
            return None

        merged = dict(summary or {})
        if detail:
            # 补充逐回合精细复盘字段
            fstats = detail.get("final_stats") or merged.get("final_stats") or {}
            pmax = detail.get("prop_max") or merged.get("prop_max") or {}
            merged["final_stats"] = {str(s): int(fstats.get(str(s), fstats.get(s, 0)) or 0) for s in STAT_IDS}
            merged["prop_max"] = {str(s): int(pmax.get(str(s), pmax.get(s, 1500)) or 1500) for s in STAT_IDS}
            if detail.get("started_at") and not merged.get("started_at"):
                merged["started_at"] = str(detail.get("started_at") or "")
            if detail.get("ended_at") and not merged.get("ended_at"):
                merged["ended_at"] = str(detail.get("ended_at") or "")
            if detail.get("ended_at") or detail.get("started_at"):
                merged["time_estimated"] = False
                merged["date_label"] = _parse_run_date_label(
                    str(merged.get("run_id") or run_id),
                    str(merged.get("log") or ""),
                    end_log=str(merged.get("end_log") or detail.get("end_log") or ""),
                    ended_at=str(merged.get("ended_at") or ""),
                    started_at=str(merged.get("started_at") or ""),
                )
            merged["has_archive"] = True
            merged["weekday_timeline"] = detail.get("weekday_timeline") or []
            merged["weekend_timeline"] = detail.get("weekend_timeline") or []
            merged["slot_machine_results"] = detail.get("slot_machine_results") or []
            if detail.get("note_egg_seen") is not None:
                merged["note_egg_seen"] = bool(detail.get("note_egg_seen"))
                merged["note_egg_seen_count"] = int(detail.get("note_egg_seen_count") or 0)
                merged["note_egg_picked_count"] = int(detail.get("note_egg_picked_count") or 0)
                merged["note_egg_rounds"] = list(detail.get("note_egg_rounds") or [])
            if "note_superpower_trigger_stars" in detail or "note_superpower_events" in detail:
                merged["note_superpower_carry_stars"] = int(detail.get("note_superpower_carry_stars") or 0)
                merged["note_superpower_carry_count"] = int(detail.get("note_superpower_carry_count") or 0)
                merged["note_superpower_trigger_stars"] = int(detail.get("note_superpower_trigger_stars") or 0)
                merged["note_superpower_trigger_count"] = int(detail.get("note_superpower_trigger_count") or 0)
                merged["note_superpower_stat_gain"] = int(detail.get("note_superpower_stat_gain") or 0)
                merged["note_superpower_settle_count"] = int(detail.get("note_superpower_settle_count") or 0)
                merged["note_superpower_events"] = list(detail.get("note_superpower_events") or [])
            if "slot_success_count" in detail:
                merged["slot_success_count"] = int(detail.get("slot_success_count") or 0)
            if "slot_fail_count" in detail:
                merged["slot_fail_count"] = int(detail.get("slot_fail_count") or 0)
            merged["top_suboptimal_turns"] = detail.get("top_suboptimal_turns") or []
            merged["story_choices"] = detail.get("story_choices") or []
            merged["equip_max_turns"] = detail.get("equip_max_turns") or merged.get("equip_max_turns") or {}
            merged["equip_max_rounds"] = detail.get("equip_max_rounds") or {}
            merged["building_dist"] = detail.get("building_dist") or {}
            merged["team_building_choices"] = detail.get("team_building_choices") or []
            merged["train_dist"] = detail.get("train_dist") or {}
            merged["weekday_train_dist"] = detail.get("weekday_train_dist") or {}
            if detail.get("train_luck_turns"):
                merged["train_expected_stat_sum"] = float(detail.get("train_expected_stat_sum") or 0.0)
                merged["train_actual_stat_est_sum"] = float(detail.get("train_actual_stat_est_sum") or 0.0)
                merged["train_luck_diff"] = float(detail.get("train_luck_diff") or 0.0)
                merged["train_fail_count"] = int(detail.get("train_fail_count") or 0)
                merged["train_luck_turns"] = int(detail.get("train_luck_turns") or 0)
            if detail.get("train_coop_turns"):
                merged["train_bingo_count"] = int(detail.get("train_bingo_count") or 0)
                merged["train_coop_turns"] = int(detail.get("train_coop_turns") or 0)
                merged["train_bingo_pct"] = float(detail.get("train_bingo_pct") or 0.0)
            if "note_ranks" in detail:
                merged["note_ranks"] = list(detail.get("note_ranks") or [])
            if "note_superpower_stars" in detail:
                merged["note_superpower_stars"] = list(detail.get("note_superpower_stars") or [])
            meta_src = dict(merged)
            prev_ch = _safe_int(merged.get("chapter_cfg_id"), 5)
            det_ch = _opt_int(detail.get("chapter_cfg_id"))
            if det_ch and det_ch > 0:
                meta_src["chapter_cfg_id"] = det_ch
                if det_ch != prev_ch and not str(detail.get("mode_label") or "").strip():
                    meta_src.pop("mode_label", None)
                if det_ch != prev_ch and not _opt_int(detail.get("season_id")):
                    meta_src.pop("season_id", None)
            for mk in ("season_id", "is_blizzard", "mode_label"):
                if mk in detail and detail.get(mk) not in (None, ""):
                    meta_src[mk] = detail.get(mk)
            merged.update(_normalize_scenario_meta(meta_src))
            merged.update(_extract_blizzard_fields(detail, include_defaults=False, include_detail=True))
            if merged.get("is_blizzard"):
                for k, v in _extract_blizzard_fields(merged, include_defaults=True, include_detail=True).items():
                    merged.setdefault(k, v)
                if "blizzard_total_count" not in detail and (not summary or "blizzard_total_count" not in summary):
                    if merged.get("blizzard_events"):
                        merged["blizzard_total_count"] = len(merged["blizzard_events"])
            merged.update(_extract_note_scenario_fields(detail, include_detail=True))
        else:
            merged.update(_normalize_scenario_meta(merged))
            merged["has_archive"] = False
            merged["weekday_timeline"] = []
            merged["weekend_timeline"] = []
            merged["slot_machine_results"] = []
            merged["top_suboptimal_turns"] = []
            merged["story_choices"] = []
            if merged.get("is_blizzard"):
                for k, v in _extract_blizzard_fields(merged, include_defaults=True, include_detail=True).items():
                    merged.setdefault(k, v)

        # 补充器材名称，便于前端直接展示「哪张卡第几回合满级」
        eq_names = {}
        for eid_str in (merged.get("equip_max_turns") or {}).keys():
            eq = self._get_equip_meta(int(eid_str)) if str(eid_str).isdigit() else {}
            eq_names[str(eid_str)] = {
                "name": eq.get("name", f"器材#{eid_str}") if eq else f"器材#{eid_str}",
                "icon": _equip_icon_url(int(eid_str) if str(eid_str).isdigit() else None, self.equip_icon_map, eq.get("icon_file", "") if eq else ""),
                "turn": merged["equip_max_turns"][eid_str],
            }
        merged["equip_max_named"] = eq_names
        if merged.get("has_lamp") or "11010" in eq_names:
            lamp_meta = self._get_equip_meta(11010) or {}
            merged["lamp_icon"] = _equip_icon_url(
                11010, self.equip_icon_map, lamp_meta.get("icon_file", "")
            )
        return merged

    def get_run_detail_json_bytes(self, run_id: str) -> Optional[bytes]:
        """O(1) 直达单局归档并带文件指纹 LRU 缓存，命中时 <0.1ms 零反序列化直出 HTTP JSON 字节。"""
        self._get_runs_enriched()
        with self._lock:
            summary = self._runs_by_id.get(run_id)
            cache_gen = self._compat_cache_gen
        fp = self._resolve_archive_path(run_id, summary)
        if not fp and not summary:
            return None

        cache_key = (
            _file_fingerprint(fp) if fp else ("", -1, -1),
            _file_fingerprint(_get_detailed_runs_file()),
            cache_gen,
        )
        with self._run_detail_lock:
            hit = self._run_detail_cache.get(run_id)
            if hit is not None and hit[0] == cache_key:
                self._run_detail_cache.move_to_end(run_id)
                return hit[1]

        merged = self._build_run_detail_from_parts(run_id, summary, fp)
        if merged is None:
            return None
        body = json.dumps(merged, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        with self._run_detail_lock:
            self._run_detail_cache[run_id] = (cache_key, body)
            self._run_detail_cache.move_to_end(run_id)
            while len(self._run_detail_cache) > self._run_detail_cache_max:
                self._run_detail_cache.popitem(last=False)
        return body

    def get_run_detail(self, run_id: str) -> Optional[dict]:
        raw = self.get_run_detail_json_bytes(run_id)
        if raw is None:
            return None
        return json.loads(raw.decode("utf-8"))

    def get_box(self) -> dict:
        self.check_profile_revision(rebuild_snapshot=True)
        note_pool = _safe_read_json(_get_note_pool_file(), {})
        equip_pool = self._load_effective_equip_pool()
        runs = self._get_runs_enriched()

        owned_actor_ids = set(int(x) for x in (note_pool.get("owned_actors") or []))
        own_notes_raw = note_pool.get("own_notes") or {}
        bor_notes_raw = note_pool.get("borrowed_notes") or {}

        # 每位角色历史最高分与局数
        run_stats_by_cid: dict[int, dict] = {}
        for r in runs:
            cid = r.get("main_char_id")
            if not cid:
                continue
            st = run_stats_by_cid.setdefault(cid, {"best_rank": 0, "run_count": 0})
            st["run_count"] += 1
            if r["final_rank"] > st["best_rank"]:
                st["best_rank"] = r["final_rank"]

        # 归类自备笔记与好友笔记
        def _serialize_note(n: dict, source: str) -> dict:
            aid = int(n.get("actor_id") or 0)
            cobj = self.chars.get(aid, {})
            highlights = note_advisor.format_note_highlights(n, note_advisor.get_char_rec_stat_ids(cobj) if cobj else None)
            harmony_entries = note_advisor.normalize_harmony_entries(n)
            harmony_str = note_advisor.format_harmony_targets(n, self.chars) if harmony_entries else ""
            nid_str = str(n.get("note_id") or "")
            last_seen = str(n.get("last_seen") or "")
            origin, synced_date = note_advisor.classify_note_origin(nid_str, last_seen)
            native_pos = self._char_pos_code(aid)
            apt_info = note_advisor.extract_note_pos_aptitudes(n, native_pos)
            sp_info = note_advisor.get_note_superpower_info(n)
            return {
                "note_id": nid_str,
                "actor_id": aid,
                "actor_name": n.get("actor_name") or cobj.get("short_name") or str(aid),
                "pos": native_pos,
                "head": _head_url(aid, self.head_map),
                "rank": int(n.get("rank") or 0),
                "is_rainbow": int(n.get("rank") or 0) >= 7,
                "score": int(n.get("score") or 0),
                "entry_num": int(n.get("entry_num") or 0),
                "source": source,
                "friend": n.get("friend", ""),
                "borrow_sources": list(n.get("borrow_sources") or []),
                "precision_layer": str(n.get("precision_layer") or ""),
                "borrowed_today": bool(n.get("borrowed_today", False)),
                "last_seen": last_seen,
                "origin": origin,
                "synced_date": synced_date,
                "highlights": highlights,
                "sp_kind": str(sp_info.get("kind") or ""),
                "sp_star": sp_info.get("star"),
                "sp_known": bool(sp_info.get("known")),
                "harmony_str": harmony_str,
                "harmony_targets": {str(k): int(v) for k, v in (n.get("harmony_targets") or {}).items() if int(v) > 0},
                "harmony_entries": harmony_entries,
                "harmony_star": int(n.get("harmony_star") or 0),
                "stat_bonuses": n.get("stat_bonuses") or {},
                "cap_bonuses": n.get("cap_bonuses") or {},
                "position_sticker": str(n.get("position_sticker") or ""),
                "pos_aptitudes": apt_info["pos_aptitudes"],
                "cross_pos_codes": apt_info["cross_pos_codes"],
                "is_cross_pos_note": apt_info["is_cross_pos_note"],
            }

        own_notes = [_serialize_note(n, "own") for n in own_notes_raw.values()]
        own_notes.sort(key=lambda x: (-x["rank"], -x["score"], x["actor_id"]))

        bor_notes = [_serialize_note(n, "borrow") for n in bor_notes_raw.values()]
        bor_notes.sort(key=lambda x: (-x["rank"], -x["score"], x["actor_id"]))

        # 按角色统计自备最高笔记
        own_best_by_cid: dict[int, dict] = {}
        for n in own_notes:
            aid = n["actor_id"]
            cur = own_best_by_cid.get(aid)
            if not cur or (n["rank"], n["score"]) > (cur["rank"], cur["score"]):
                own_best_by_cid[aid] = {"rank": n["rank"], "score": n["score"], "count": 0}
            own_best_by_cid[aid]["count"] = own_best_by_cid[aid].get("count", 0) + 1

        # 角色清单（仅已实装 38 人）
        characters = []
        for cid, c in sorted(self.chars.items()):
            if not c.get("released", False):
                continue
            rst = run_stats_by_cid.get(cid, {"best_rank": 0, "run_count": 0})
            nb = own_best_by_cid.get(cid, {"rank": 0, "score": 0, "count": 0})
            characters.append({
                "id": cid,
                "short_name": c.get("short_name", ""),
                "show_name": c.get("show_name", ""),
                "pos": self._char_pos_code(cid),
                "best_pos": c.get("best_pos", ""),
                "quality_name": c.get("quality_name", ""),
                "role_type": list(c.get("role_type") or []),
                "recommend_train": list(c.get("recommend_train") or []),
                "head": _head_url(cid, self.head_map),
                "owned": cid in owned_actor_ids,
                "best_rank": rst["best_rank"],
                "run_count": rst["run_count"],
                "own_note_count": nb["count"],
                "best_own_note_rank": nb["rank"],
                "best_own_note_score": nb["score"],
                "has_rainbow_note": nb["rank"] >= 7,
            })

        # 自有与常用借卡器材池
        def _serialize_equip_card(cid_str: str, info: dict, is_borrow: bool) -> dict:
            cfg_id = int(info.get("cfg_id") or cid_str)
            meta = self._get_equip_meta(cfg_id)
            needs_verify, verify_hint = equipment_advisor.get_equip_verification_notice(meta)
            return {
                "cfg_id": cfg_id,
                "name": info.get("name") or meta.get("name") or str(cfg_id),
                "rarity": str(meta.get("rarity") or "SSR").upper(),
                "icon": _equip_icon_url(cfg_id, self.equip_icon_map, meta.get("icon_file", "")),
                "level": int(info.get("level") or 0),
                "break_level": int(info.get("break_level") or 0),
                "awake_level": int(info.get("awake_level") or 0),
                "preferred_training": meta.get("preferred_training", ""),
                "official_tag": meta.get("official_tag", ""),
                "tag_inferred": bool(meta.get("tag_inferred", False)),
                "action_card_style": str(meta.get("action_card_style") or ""),
                "needs_verify": needs_verify,
                "verify_hint": verify_hint,
                "stat_tier": meta.get("stat_tier", ""),
                "community_tier": meta.get("community_tier", ""),
                "skill_name": meta.get("skill_name", ""),
                "skill_summary": meta.get("skill_summary", ""),
                "is_borrow": is_borrow,
                "manual_override": bool(info.get("manual_override")),
                "override_mode": str(info.get("override_mode") or ""),
                "borrow_friend": str(info.get("borrow_friend") or ""),
                "borrow_friends": list(info.get("borrow_friends") or ([str(info["borrow_friend"])] if info.get("borrow_friend") else [])),
            }

        owned_equips = [
            _serialize_equip_card(k, v, False)
            for k, v in (equip_pool.get("owned_cards") or {}).items()
        ]
        owned_equips.sort(
            key=lambda x: (
                0 if x["cfg_id"] == 11010 else (2 if x["cfg_id"] == 11004 else 1),
                0 if x.get("rarity") == "SSR" else 1,
                -x["awake_level"],
                -x["break_level"],
                -x["level"],
                x["cfg_id"],
            )
        )

        borrowed_equips = [
            _serialize_equip_card(k, v, True)
            for k, v in (equip_pool.get("borrowed_cards") or {}).items()
        ]
        borrowed_equips.sort(
            key=lambda x: (
                0 if x["cfg_id"] == 11010 else (2 if x["cfg_id"] == 11004 else 1),
                -x["awake_level"],
                -x["break_level"],
                x["cfg_id"],
            )
        )

        owned_cfg_set = {x["cfg_id"] for x in owned_equips}
        borrowed_cfg_set = {x["cfg_id"] for x in borrowed_equips}
        excluded_ids = (equip_pool.get("manual_overrides") or {}).get("excluded_cfg_ids") or []
        excluded_equips = []
        for ex_str in excluded_ids:
            if not str(ex_str).isdigit():
                continue
            ex_id = int(ex_str)
            if ex_id in borrowed_cfg_set:
                continue
            meta = self._get_equip_meta(ex_id)
            excluded_equips.append({
                "cfg_id": ex_id,
                "name": meta.get("name") or f"器材{ex_id}",
                "icon": _equip_icon_url(ex_id, self.equip_icon_map, meta.get("icon_file", "")),
                "preferred_training": meta.get("preferred_training", ""),
                "community_tier": meta.get("community_tier", ""),
                "stat_tier": meta.get("stat_tier", ""),
                "skill_name": meta.get("skill_name", ""),
                "skill_summary": meta.get("skill_summary", ""),
                "manual_override": True,
                "override_mode": "excluded",
            })

        owned_info_by_cfg = {x["cfg_id"]: x for x in owned_equips}
        all_ssr_equips = []
        for eid, meta in sorted(self._get_all_equip_metas().items()):
            if not meta.get("released", False) or meta.get("rarity") != "SSR":
                continue
            ow = owned_info_by_cfg.get(eid)
            needs_verify, verify_hint = equipment_advisor.get_equip_verification_notice(meta)
            all_ssr_equips.append({
                "cfg_id": eid,
                "name": meta.get("name") or f"器材{eid}",
                "icon": _equip_icon_url(eid, self.equip_icon_map, meta.get("icon_file", "")),
                "preferred_training": meta.get("preferred_training", ""),
                "community_tier": meta.get("community_tier", ""),
                "stat_tier": meta.get("stat_tier", ""),
                "skill_name": meta.get("skill_name", ""),
                "tag_inferred": bool(meta.get("tag_inferred", False)),
                "action_card_style": str(meta.get("action_card_style") or ""),
                "needs_verify": needs_verify,
                "verify_hint": verify_hint,
                "owned": eid in owned_cfg_set,
                "level": int(ow["level"]) if ow else 50,
                "break_level": int(ow["break_level"]) if ow else 4,
                "awake_level": int(ow["awake_level"]) if ow else 0,
            })

        eq_sweep = float(equip_pool.get("last_authoritative_sweep_mtime") or 0.0)
        eq_fr = dict(equip_pool.get("freshness") or {})
        eq_fr["last_sweep_mtime"] = eq_sweep
        eq_fr["last_sweep_date"] = time.strftime("%Y-%m-%d", time.localtime(eq_sweep)) if eq_sweep > 0.0 else ""
        eq_fr["ssr_count"] = sum(1 for x in owned_equips if str(x.get("rarity") or "SSR").upper() == "SSR")
        if eq_fr.get("state") == "dirty" and eq_fr.get("dirty_reasons"):
            eq_fr["hint"] = f"检测到近期{'、'.join(eq_fr['dirty_reasons'][:3])}，点击「跟拍对齐」自动核销更新。"

        cur_hud_cfg = lc.load_hud_config()
        try:
            note_scan_min_rank = int(cur_hud_cfg.get("note_scan_min_rank") or 6)
        except Exception:
            note_scan_min_rank = 6
        if note_scan_min_rank not in (5, 6, 7):
            note_scan_min_rank = 6

        return {
            "characters": characters,
            "own_notes": own_notes,
            "borrowed_notes": bor_notes,
            "note_buckets": self._build_note_buckets_status(note_pool),
            "note_scan_min_rank": note_scan_min_rank,
            "equip_freshness": eq_fr,
            "owned_equips": owned_equips,
            "borrowed_equips": borrowed_equips,
            "borrow_lenders": equip_pool.get("borrow_lenders") if isinstance(equip_pool.get("borrow_lenders"), dict) else {},
            "excluded_equips": excluded_equips,
            "all_ssr_equips": all_ssr_equips,
        }

    def _get_planner_supply_demand_cache(self) -> tuple[list[dict], dict, Optional[int]]:
        """按当前 profile 的 detailed_runs.json 文件指纹缓存 (raw_runs, pace_prior_tbl, enhance_lv)。"""
        runs_file = _get_detailed_runs_file()
        fp = _file_fingerprint(runs_file)
        with self._lock:
            if fp == self._planner_sd_fp:
                return self._planner_sd_cache
        raw_loaded = _safe_read_json(runs_file, [])
        raw_runs = [r for r in raw_loaded if isinstance(r, dict)] if isinstance(raw_loaded, list) else []
        pace_tbl = build_account_pace_prior_table(raw_runs)
        enh_lv = cap_supply_demand.infer_account_enhance_lv(runs=raw_runs)
        res = (raw_runs, pace_tbl, enh_lv)
        with self._lock:
            self._planner_sd_fp = fp
            self._planner_sd_cache = res
        return res

    def get_planner(
        self,
        char_id: int,
        mode: str = "",
        focus_stat: str = "",
        plan_mode: str = "",
        target_pos: Optional[str] = None,
        sync_target_pos: bool = False,
        equip_mode: str = "",
        borrow_scope: str = "auto",
        equip_tab: str = "owned",
    ) -> dict:
        if char_id not in self.chars:
            raise ValueError(f"未知角色 ID: {char_id}")
        note_pool = _safe_read_json(_get_note_pool_file(), {})
        cobj = self.chars[char_id]
        rec_ids = note_advisor.get_char_rec_stat_ids(cobj)
        native_pos_code = note_advisor.normalize_pos_code(cobj.get("best_pos") or "")

        cur_hud_cfg = lc.load_hud_config()
        cur_skill_mode = skill_advisor.normalize_skill_mode(cur_hud_cfg.get("skill_mode"))

        raw_pm = str(plan_mode or "").strip().lower()
        raw_mode = str(mode or "").strip().lower()
        raw_eq_mode = str(equip_mode or "").strip().lower()
        eff_equip_tab = "bis" if str(equip_tab or "").strip().lower() == "bis" else "owned"

        if raw_pm in ("score", "combat"):
            eff_plan_mode = raw_pm
        elif raw_mode in ("pvp_22", "pvp_31", "combat"):
            eff_plan_mode = "combat"
        elif raw_mode == "score":
            eff_plan_mode = "score"
        else:
            eff_plan_mode = cur_skill_mode

        if raw_eq_mode in ("score", "pvp_22", "pvp_31"):
            eff_equip_mode = raw_eq_mode
        elif raw_mode in ("score", "pvp_22", "pvp_31"):
            eff_equip_mode = raw_mode
        else:
            # 雪原（ch6）不再在 combat 模式下默认强切 pvp_22 凑形（防踢掉金技/上限主力卡），
            # 统一默认按金技适配 + 突破/觉醒 + 供需上限红利 + 偏科综合选优；仅显式传参时启用拼形兼容模式
            eff_equip_mode = "score"

        if sync_target_pos:
            eff_target_pos = note_advisor.set_char_pregame_target_pos(
                char_id, str(target_pos or ""), native_pos_code
            )
        elif target_pos is not None:
            norm_tp = note_advisor.normalize_pos_code(target_pos)
            eff_target_pos = "" if (not norm_tp or norm_tp == native_pos_code) else norm_tp
        else:
            eff_target_pos = note_advisor.get_char_pregame_target_pos(char_id, native_pos_code)
        eff_borrow_scope = str(borrow_scope or "auto").strip().lower()
        if eff_borrow_scope not in ("auto", "all", "friend", "guild"):
            eff_borrow_scope = "auto"

        daily_prog = self.get_daily_progress()
        borrow_quota = (
            daily_prog
            if isinstance(daily_prog, dict) and (daily_prog.get("logs_found") or daily_prog.get("has_manual_override"))
            else None
        )

        # 0. 读取账号级供需先验缓存（流速 + 雪原强化等级 + 无感推断流派）
        raw_runs, pace_prior_tbl, enhance_lv = self._get_planner_supply_demand_cache()
        inferred_arch = cap_supply_demand.infer_char_archetype(cobj, runs=raw_runs, hud_cfg=cur_hud_cfg)

        # 1. 先算器材配装（透传真实笔记池做高压撞顶校验与 4破/冒头上限卡加权）
        focus_id: Any = None
        if focus_stat:
            for sid, sname in STAT_NAMES.items():
                if focus_stat in (str(sid), sname):
                    focus_id = sid
                    break
        eq_adv = equipment_advisor.recommend_equipments_for_character(
            char_id,
            mode=eff_equip_mode,
            focus_stat=focus_id,
            note_pool=note_pool,
            pace_prior_tbl=pace_prior_tbl,
            archetype=inferred_arch,
            enhance_lv=enhance_lv,
            runs=raw_runs,
            hud_cfg=cur_hud_cfg,
        )

        # 选取当前视图生效的 5 张器材卡透传给笔记引擎（切偏科 / PVP 3+1 / 实盘与顶配均实时联动重排笔记）
        owned_ld = eq_adv.get("owned_loadout") or []
        if eff_equip_tab == "bis" or (len(owned_ld) <= 1 and (eq_adv.get("bis_loadout") or [])):
            if eff_equip_mode == "pvp_22":
                active_equip_cards = eq_adv.get("pvp_22_loadout") or eq_adv.get("bis_loadout") or []
            elif eff_equip_mode == "pvp_31":
                active_equip_cards = eq_adv.get("pvp_31_loadout") or eq_adv.get("bis_loadout") or []
            else:
                active_equip_cards = eq_adv.get("bis_loadout") or []
            active_cap_check = eq_adv.get("bis_cap_check") or eq_adv.get("cap_check") or {}
        else:
            active_equip_cards = owned_ld
            active_cap_check = eq_adv.get("cap_check") or {}

        # 2. 再算笔记配对（将实盘/顶配器材卡 + 偏科 + 自动流派 + 账号流速 + 强化等级闭环透传）
        note_adv = note_advisor.recommend_notes_for_character(
            char_id,
            self.chars,
            self.rules,
            self.rel_scores,
            note_pool,
            plan_mode=eff_plan_mode,
            target_pos=eff_target_pos,
            borrow_quota=borrow_quota,
            borrow_scope=eff_borrow_scope,
            archetype=inferred_arch,
            equip_cards=active_equip_cards,
            focus_stat=focus_id,
            pace_prior_tbl=pace_prior_tbl,
            enhance_lv=enhance_lv,
        )
        ba_info = note_adv.get("borrow_availability") or {}
        ba_allowed = list(ba_info.get("allowed_sources") or [])

        def _fmt_skill_primary(sp: Any) -> Any:
            if not isinstance(sp, dict):
                return None
            return {
                "skill_id": int(sp.get("skill_id") or 0),
                "name": str(sp.get("name") or ""),
                "rarity": str(sp.get("rarity") or ""),
                "star": int(sp.get("star") or 1),
                "up_name": str(sp.get("up_name") or ""),
                "fit": str(sp.get("fit") or "neutral"),
                "passive_synergy": bool(sp.get("passive_synergy", False)),
                "passive_label": str(sp.get("passive_label") or ""),
                "eval_bonus": round(float(sp.get("eval_bonus") or 0.0), 1),
                "tag": str(sp.get("tag") or ""),
            }

        def _fmt_combo(c: dict) -> dict:
            n1 = c["note1"]
            n2 = c["note2"]
            a1 = int(n1.get("actor_id") or 0)
            a2 = int(n2.get("actor_id") or 0)
            s1_short, s1_long = note_advisor.get_borrow_source_tag(n1, ba_allowed if ba_allowed else None)
            s2_short, s2_long = note_advisor.get_borrow_source_tag(n2, ba_allowed if ba_allowed else None)
            return {
                "total_compat": c["total_compat"],
                "relation_total": c["relation_total"],
                "harmony_bonus": c["harmony_bonus"],
                "rank_name": c["rank_name"],
                "level": c["level"],
                "learn_times": c["learn_times"],
                "trig_min": c["trig_min"],
                "trig_max": c["trig_max"],
                "expected_triggers": round(float(c["expected_triggers"]), 1),
                "compat_tier_note": c.get("compat_tier_note", ""),
                "avg_note_score": round(float(c["avg_note_score"]), 1),
                "matched_cap_gain": int(c.get("matched_cap_gain") or 0),
                "total_cap_gain": int(c.get("total_cap_gain") or 0),
                "cap_saved_rank": round(float(c.get("cap_saved_rank") or 0.0), 1),
                "residual_overflow": round(float(c.get("residual_overflow") or 0.0), 1),
                "dim_saved_detail": list(c.get("dim_saved_detail") or []),
                "snow_policy_label": str(c.get("snow_policy_label") or ""),
                "snow_floor": int(c.get("snow_floor") or 0),
                "sp_star_1": c.get("sp_star_1"),
                "sp_star_2": c.get("sp_star_2"),
                "sp_known_1": bool(c.get("sp_known_1")),
                "sp_known_2": bool(c.get("sp_known_2")),
                "sp_kind_1": str(c.get("sp_kind_1") or ""),
                "sp_kind_2": str(c.get("sp_kind_2") or ""),
                "snow_exp_count": int(c.get("snow_exp_count") or 0),
                "snow_combat_bonus": round(float(c.get("snow_combat_bonus") or 0.0), 1),
                "sp_ev_per_round": round(float(c.get("sp_ev_per_round") or 0.0), 1),
                "plan_mode": c.get("plan_mode", eff_plan_mode),
                "native_pos": c.get("native_pos", ""),
                "target_pos": c.get("target_pos", ""),
                "is_cross_pos": bool(c.get("is_cross_pos", False)),
                "pos_apt_count": int(c.get("pos_apt_count") or 0),
                "p_unlock": round(float(c.get("p_unlock") or 0.0), 4),
                "p_purple": round(float(c.get("p_purple") or 0.0), 4),
                "p_gold": round(float(c.get("p_gold") or 0.0), 4),
                "p_rainbow": round(float(c.get("p_rainbow") or 0.0), 4),
                "expected_apt_pct": round(float(c.get("expected_apt_pct") or 0.0), 4),
                "apt_eval_bonus": round(float(c.get("apt_eval_bonus") or 0.0), 1),
                "combat_attr_bonus": round(float(c.get("combat_attr_bonus") or 0.0), 1),
                "skill_eval_bonus": round(float(c.get("skill_eval_bonus") or 0.0), 1),
                "skill_duplicate": bool(c.get("skill_duplicate", False)),
                "base_eval_score": round(float(c.get("base_eval_score", c["eval_score"])), 1),
                "combat_eval_score": round(float(c.get("combat_eval_score", c["eval_score"])), 1),
                "delta_vs_score_top1": c.get("delta_vs_score_top1"),
                "is_max_rainbow_alt": bool(c.get("is_max_rainbow_alt", False)),
                "eval_score": round(float(c["eval_score"]), 1),
                "note1": {
                    "note_id": str(n1.get("note_id") or ""),
                    "actor_id": a1,
                    "actor_name": n1.get("actor_name", ""),
                    "head": _head_url(a1, self.head_map),
                    "rank": int(n1.get("rank") or 0),
                    "score": int(n1.get("score") or 0),
                    "friend": n1.get("friend", ""),
                    "borrow_sources": list(note_advisor.normalize_borrow_sources(n1.get("borrow_sources"))),
                    "borrow_source_short": s1_short,
                    "borrow_source_long": s1_long,
                    "highlights": note_advisor.format_note_highlights(n1, rec_ids),
                    "harmony_bonus": int(c.get("b1") or 0),
                    "harmony_stars": list(c.get("stars1") or []),
                    "harmony_stars_text": note_advisor.format_harmony_stars_text(c.get("stars1") or []) if c.get("b1") else "",
                    "rel": int(c.get("r1") or 0),
                    "position_sticker": str(n1.get("position_sticker") or ""),
                    "pos_apt_has": bool(c.get("pos_apt_has_1", False)),
                    "pos_apt_star": c.get("pos_apt_star_1"),
                    "pos_apt_known": bool(c.get("pos_apt_known_1", False)),
                    "combat_attr_bonus": round(float(c.get("combat_attr_bonus_1") or 0.0), 1),
                    "combat_attr_tags": list(c.get("combat_attr_tags_1") or []),
                    "skill_eval_bonus": round(float(c.get("skill_eval_bonus_1") or 0.0), 1),
                    "skill_known": bool(c.get("skill_known_1", False)),
                    "skill_primary": _fmt_skill_primary(c.get("skill_primary_1")),
                    "skill_passive_synergy": bool(c.get("skill_passive_synergy_1", False)),
                },
                "note2": {
                    "note_id": str(n2.get("note_id") or ""),
                    "actor_id": a2,
                    "actor_name": n2.get("actor_name", ""),
                    "head": _head_url(a2, self.head_map),
                    "rank": int(n2.get("rank") or 0),
                    "score": int(n2.get("score") or 0),
                    "friend": n2.get("friend", ""),
                    "borrow_sources": list(note_advisor.normalize_borrow_sources(n2.get("borrow_sources"))),
                    "borrow_source_short": s2_short,
                    "borrow_source_long": s2_long,
                    "highlights": note_advisor.format_note_highlights(n2, rec_ids),
                    "harmony_bonus": int(c.get("b2") or 0),
                    "harmony_stars": list(c.get("stars2") or []),
                    "harmony_stars_text": note_advisor.format_harmony_stars_text(c.get("stars2") or []) if c.get("b2") else "",
                    "rel": int(c.get("r2") or 0),
                    "position_sticker": str(n2.get("position_sticker") or ""),
                    "pos_apt_has": bool(c.get("pos_apt_has_2", False)),
                    "pos_apt_star": c.get("pos_apt_star_2"),
                    "pos_apt_known": bool(c.get("pos_apt_known_2", False)),
                    "combat_attr_bonus": round(float(c.get("combat_attr_bonus_2") or 0.0), 1),
                    "combat_attr_tags": list(c.get("combat_attr_tags_2") or []),
                    "skill_eval_bonus": round(float(c.get("skill_eval_bonus_2") or 0.0), 1),
                    "skill_known": bool(c.get("skill_known_2", False)),
                    "skill_primary": _fmt_skill_primary(c.get("skill_primary_2")),
                    "skill_passive_synergy": bool(c.get("skill_passive_synergy_2", False)),
                },
            }

        def _fmt_loadout(items: list[dict]) -> list[dict]:
            out = []
            for it in items or []:
                eq = it.get("equip") or {}
                cid_eq = int(eq.get("id") or 0)
                se = it.get("skill_eval") or {}
                oi = it.get("owned_info") or {}
                needs_verify, verify_hint = equipment_advisor.get_equip_verification_notice(eq)
                out.append({
                    "id": cid_eq,
                    "name": eq.get("name", ""),
                    "icon": _equip_icon_url(cid_eq, self.equip_icon_map, eq.get("icon_file", "")),
                    "preferred_training": eq.get("preferred_training", ""),
                    "official_tag": eq.get("official_tag", ""),
                    "tag_inferred": bool(eq.get("tag_inferred", False)),
                    "action_card_style": str(eq.get("action_card_style") or ""),
                    "needs_verify": needs_verify,
                    "verify_hint": verify_hint,
                    "stat_tier": eq.get("stat_tier", ""),
                    "community_tier": eq.get("community_tier", ""),
                    "skill_name": eq.get("skill_name", ""),
                    "skill_summary": eq.get("skill_summary", ""),
                    "skill_ok": bool(se.get("active", True)),
                    "skill_reason": se.get("warn", "") or se.get("badge", ""),
                    "train_match": it.get("train_match", ""),
                    "total_score": round(float(it.get("total_score") or 0), 1),
                    "cap_saved_rank": round(float(it.get("cap_saved_rank") or 0.0), 1),
                    "is_borrow": bool(it.get("is_borrow", False)),
                    "borrow_source": str(it.get("borrow_source") or ""),
                    "borrow_lender": str(it.get("borrow_lender") or ""),
                    "borrow_friends": list(it.get("borrow_friends") or []),
                    "break_level": int(it.get("break_level") or oi.get("break_level") or 0),
                    "awake_level": int(oi.get("awake_level") or (3 if it.get("is_borrow") else 0)),
                })
            return out

        ab = note_adv.get("auto_breeders") or {}
        for k in ("same_pos_owned", "same_pos_all"):
            for item in ab.get(k) or []:
                item["head"] = _head_url(item.get("actor_id"), self.head_map)

        # 3. 角色双维进攻画像（起手站位 + 出手动作）与当前育成目标模式
        offense_profile = skill_advisor.get_char_offense_profile(char_id)
        replay_cache = _safe_read_json(os.path.join(DATA_DIR, "pvp_offense_stats.json"), {})
        if isinstance(replay_cache, dict):
            rc_char = replay_cache.get(str(char_id))
            if isinstance(rc_char, dict) and rc_char:
                offense_profile["replay_stats"] = rc_char

        sd_meta = note_adv.get("supply_demand_meta") or {}
        _arch_labels = {"store": "商店流", "training": "训练流", "gacha": "扭蛋流", "minigame": "小游戏流"}
        planner_meta = {
            "archetype": sd_meta.get("archetype", inferred_arch),
            "archetype_label": _arch_labels.get(sd_meta.get("archetype", inferred_arch), "商店流"),
            "raw_total": sd_meta.get("raw_total", 0.0),
            "pace_source": sd_meta.get("pace_source", "theory_only"),
            "enhance_lv": sd_meta.get("enhance_lv"),
            "snow_policy_tier": sd_meta.get("snow_policy_tier", ""),
            "snow_policy_label": sd_meta.get("snow_policy_label", ""),
            "snow_floor": int(sd_meta.get("snow_floor") or 0),
            "equip_tab": eff_equip_tab,
            "focus_stat_name": sd_meta.get("focus_stat_name", ""),
            "overflow_dims": list(sd_meta.get("overflow_dims") or []),
        }

        return {
            "character": {
                "id": char_id,
                "short_name": cobj.get("short_name", ""),
                "show_name": cobj.get("show_name", ""),
                "best_pos": cobj.get("best_pos", ""),
                "pos": self._char_pos_code(char_id),
                "head": _head_url(char_id, self.head_map),
                "roles_str": eq_adv.get("roles_str", ""),
                "recommend_train": list(cobj.get("recommend_train") or []),
                "rec_stats_str": note_adv.get("rec_stats_str", ""),
            },
            "planner_meta": planner_meta,
            "offense_profile": offense_profile,
            "skill_mode": cur_skill_mode,
            "plan_mode": note_adv.get("plan_mode", eff_plan_mode),
            "native_pos": note_adv.get("native_pos", self._char_pos_code(char_id)),
            "target_pos": note_adv.get("target_pos", self._char_pos_code(char_id)),
            "is_cross_pos": bool(note_adv.get("is_cross_pos", False)),
            "notes": {
                "is_empty_pool": bool(note_adv.get("is_empty_pool", False)),
                "plan_mode": note_adv.get("plan_mode", eff_plan_mode),
                "native_pos": note_adv.get("native_pos", self._char_pos_code(char_id)),
                "target_pos": note_adv.get("target_pos", self._char_pos_code(char_id)),
                "is_cross_pos": bool(note_adv.get("is_cross_pos", False)),
                "borrow_availability": ba_info,
                "borrow_combos": [_fmt_combo(c) for c in (note_adv.get("borrow_combos") or [])[:8]],
                "pure_own_combos": [_fmt_combo(c) for c in (note_adv.get("pure_own_combos") or [])[:5]],
                "generic_combos": [_fmt_combo(c) for c in (note_adv.get("generic_combos") or [])[:5]],
                "auto_breeders": ab,
                "revision_warning": note_adv.get("revision_warning", ""),
            },
            "equipments": {
                "mode": eq_adv.get("mode", eff_equip_mode),
                "owned_pattern": eq_adv.get("owned_pattern") or {},
                "owned_loadout": _fmt_loadout(eq_adv.get("owned_loadout") or []),
                "owned_benched": _fmt_loadout(eq_adv.get("owned_benched") or []),
                "borrow_alternatives": [
                    {
                        "id": int(a.get("id") or 0),
                        "name": str(a.get("name") or ""),
                        "pref": str(a.get("pref") or ""),
                        "icon": str(a.get("icon") or ""),
                        "borrow_source": str(a.get("borrow_source") or "theory"),
                        "borrow_lender": str(a.get("borrow_lender") or ""),
                    }
                    for a in (eq_adv.get("borrow_alternatives") or [])[:2]
                    if a.get("name")
                ],
                "bis_pattern": eq_adv.get("bis_pattern") or {},
                "bis_loadout": _fmt_loadout(eq_adv.get("bis_loadout") or []),
                "pvp_22_pattern": eq_adv.get("pvp_22_pattern") or {},
                "pvp_22_loadout": _fmt_loadout(eq_adv.get("pvp_22_loadout") or []),
                "pvp_31_pattern": eq_adv.get("pvp_31_pattern") or {},
                "pvp_31_loadout": _fmt_loadout(eq_adv.get("pvp_31_loadout") or []),
                "owned_pvp_note": eq_adv.get("owned_pvp_note", ""),
                "cap_check": eq_adv.get("cap_check") or {},
                "bis_cap_check": eq_adv.get("bis_cap_check") or {},
                "cap_warning_short": str(active_cap_check.get("cap_warning_short") or ""),
                "wish_headline": eq_adv.get("wish_headline", ""),
            },
        }

    def get_hud_config(self) -> dict:
        """读取当前 HUD 配置（含 skill_mode、note_scan_min_rank 与共享图鉴开关），供作战室与控制台双向同步。"""
        cfg = lc.load_hud_config()
        raw_mr = cfg.get("note_scan_min_rank", 6)
        try:
            mr = int(raw_mr)
        except Exception:
            mr = 6
        if mr not in (5, 6, 7):
            mr = 6
        try:
            ov_status = crowd_dict.get_overlay_status() or {}
            dict_ver = str(ov_status.get("dict_version") or "0")
        except Exception:
            dict_ver = "0"
        safe_cfg = dict(cfg)
        safe_cfg.pop("crowd_dict_install_salt", None)
        return {
            "ok": True,
            "skill_mode": skill_advisor.normalize_skill_mode(cfg.get("skill_mode")),
            "note_scan_min_rank": mr,
            "crowd_dict_enabled": bool(cfg.get("crowd_dict_enabled", False)),
            "crowd_dict_pull_enabled": bool(cfg.get("crowd_dict_pull_enabled", True)),
            "crowd_dict_prompted": bool(cfg.get("crowd_dict_prompted", False)),
            "crowd_dict_version": dict_ver,
            "config": safe_cfg,
        }

    def update_hud_config(self, patch: dict) -> dict:
        """安全更新 HUD 配置（含 skill_mode / note_scan_min_rank / 共享图鉴开关）并落盘至 config/hud_config.json。"""
        if not isinstance(patch, dict):
            return {"ok": False, "error": "请求体必须为 JSON 对象"}
        cfg = lc.load_hud_config()
        if "skill_mode" in patch:
            raw_mode = str(patch.get("skill_mode") or "").strip().lower()
            if raw_mode not in ("score", "combat"):
                return {"ok": False, "error": "skill_mode 仅支持 score 或 combat"}
            cfg["skill_mode"] = raw_mode
        if "note_scan_min_rank" in patch:
            try:
                mr = int(patch.get("note_scan_min_rank"))
            except Exception:
                return {"ok": False, "error": "note_scan_min_rank 仅支持 5（彩红金）、6（彩红）或 7（仅彩）"}
            if mr not in (5, 6, 7):
                return {"ok": False, "error": "note_scan_min_rank 仅支持 5（彩红金）、6（彩红）或 7（仅彩）"}
            cfg["note_scan_min_rank"] = mr
        if "diegetic_mode" in patch:
            cfg["diegetic_mode"] = bool(patch["diegetic_mode"])
        if "follow_game_focus" in patch:
            cfg["follow_game_focus"] = bool(patch["follow_game_focus"])
        if "crowd_dict_prompted" in patch:
            if not isinstance(patch["crowd_dict_prompted"], bool):
                return {"ok": False, "error": "crowd_dict_prompted 必须为布尔值"}
            cfg["crowd_dict_prompted"] = patch["crowd_dict_prompted"]
        if "crowd_dict_enabled" in patch:
            if not isinstance(patch["crowd_dict_enabled"], bool):
                return {"ok": False, "error": "crowd_dict_enabled 必须为布尔值"}
            prev_crowd = bool(cfg.get("crowd_dict_enabled", False))
            new_crowd = patch["crowd_dict_enabled"]
            cfg["crowd_dict_enabled"] = new_crowd
            if new_crowd:
                if not prev_crowd and "crowd_dict_prompted" not in patch:
                    cfg["crowd_dict_prompted"] = True
                crowd_dict.ensure_install_salt(cfg, persist=False)
        if "crowd_dict_pull_enabled" in patch:
            if not isinstance(patch["crowd_dict_pull_enabled"], bool):
                return {"ok": False, "error": "crowd_dict_pull_enabled 必须为布尔值"}
            cfg["crowd_dict_pull_enabled"] = patch["crowd_dict_pull_enabled"]
        saved = lc.save_hud_config(cfg)
        self.invalidate_caches()
        try:
            ov_status = crowd_dict.get_overlay_status() or {}
            dict_ver = str(ov_status.get("dict_version") or "0")
        except Exception:
            dict_ver = "0"
        safe_saved = dict(saved)
        safe_saved.pop("crowd_dict_install_salt", None)
        return {
            "ok": True,
            "skill_mode": skill_advisor.normalize_skill_mode(saved.get("skill_mode")),
            "note_scan_min_rank": int(saved.get("note_scan_min_rank") or 6),
            "crowd_dict_enabled": bool(saved.get("crowd_dict_enabled", False)),
            "crowd_dict_pull_enabled": bool(saved.get("crowd_dict_pull_enabled", True)),
            "crowd_dict_prompted": bool(saved.get("crowd_dict_prompted", False)),
            "crowd_dict_version": dict_ver,
            "config": safe_saved,
        }

    def _compat_fingerprint(self) -> tuple:
        with self._lock:
            gen = self._compat_cache_gen
        with self._sync_meta_lock:
            runs_rev = self._runs_rev
            pools_rev = self._pools_rev
        return (
            gen,
            runs_rev,
            pools_rev,
            _file_fingerprint(_get_note_pool_file()),
            _file_fingerprint(_get_note_overrides_file()),
            _file_fingerprint(_get_detailed_runs_file()),
        )

    def _compute_compatibility_data(self) -> dict:
        """
        实际计算笔记规划全量数据包（由带指纹缓存的 get_compatibility_json_bytes / get_compatibility_data 驱动）：
        - characters: 全已实装球员（含拼音首字母检索词、学校、位置、已拥有状态、自备最高/好友最高笔记摘要）
        - rel_scores: 精确角色基础关系分矩阵（源自 inheritance_rules.json）
        - rules: 档位门槛、单次触发词条区间、位置适性触发率与专属契合星级加分真值
        - own_notes / borrowed_notes: 完整个人与好友笔记（含 harmony_targets 与 pos_aptitudes / cross_pos_codes）
        - is_empty_pool: 是否为空池冷启动状态（前端据此保持无状态 100% 可用配方推演）
        """
        note_pool = _safe_read_json(_get_note_pool_file(), {})
        box = self.get_box()
        own_notes = box.get("own_notes") or []
        bor_notes = box.get("borrowed_notes") or []
        raw_owned_ids = [
            int(x) for x in (note_pool.get("owned_actors") or [])
            if int(x) in self.chars and self.chars[int(x)].get("released", True)
        ]
        is_empty_pool = (len(raw_owned_ids) == 0 and len(own_notes) == 0)

        best_bor_by_cid: dict[int, dict] = {}
        for n in bor_notes:
            aid = int(n.get("actor_id") or 0)
            cur = best_bor_by_cid.get(aid)
            if not cur or (n["rank"], n["score"]) > (cur["rank"], cur["score"]):
                best_bor_by_cid[aid] = {
                    "rank": n["rank"],
                    "score": n["score"],
                    "friend": n.get("friend", ""),
                    "count": (cur["count"] if cur else 0) + 1,
                }
            else:
                cur["count"] += 1

        released_ids: list[int] = []
        characters = []
        for c in box.get("characters") or []:
            cid = int(c["id"])
            released_ids.append(cid)
            raw_c = self.chars.get(cid, {})
            bor = best_bor_by_cid.get(cid) or {}
            rec_ids = note_advisor.get_char_rec_stat_ids(raw_c)
            characters.append({
                **c,
                "en_name": raw_c.get("en_name", ""),
                "aliases": list(raw_c.get("aliases") or []),
                "school": raw_c.get("school", ""),
                "edu_stream": raw_c.get("edu_stream", ""),
                "pinyin": CHAR_PINYIN_HINTS.get(cid, ""),
                "rec_stats": [int(s) for s in rec_ids],
                "rec_stats_names": [STAT_NAMES.get(int(s), str(s)) for s in rec_ids],
                "best_borrow_rank": int(bor.get("rank") or 0),
                "best_borrow_score": int(bor.get("score") or 0),
                "best_borrow_friend": bor.get("friend", ""),
                "borrow_note_count": int(bor.get("count") or 0),
            })

        rel_matrix: dict[str, dict[str, int]] = {}
        for cid in released_ids:
            rmap = self.rel_scores.get(cid, {})
            rel_matrix[str(cid)] = {
                str(pid): (0 if pid == cid else int(rmap.get(pid, 0)))
                for pid in released_ids
            }

        c_cfg = self.rules.get("compatibility_and_learn_times") or {}
        harmony_levels = c_cfg.get("harmony_levels") or [
            {"level": 1, "rank_name": "无", "min_compatibility_score": 0, "inheritance_learn_times": 1},
            {"level": 2, "rank_name": "差", "min_compatibility_score": 1, "inheritance_learn_times": 2},
            {"level": 3, "rank_name": "一般", "min_compatibility_score": 10, "inheritance_learn_times": 3},
            {"level": 4, "rank_name": "良", "min_compatibility_score": 20, "inheritance_learn_times": 4},
            {"level": 5, "rank_name": "优", "min_compatibility_score": 30, "inheritance_learn_times": 5},
            {"level": 6, "rank_name": "极", "min_compatibility_score": 45, "inheritance_learn_times": 5},
        ]
        trigger_tiers = c_cfg.get("entry_trigger_count_by_compatibility") or [
            {"required_compatibility_score": 0, "min_triggered_entries": 2, "max_triggered_entries": 4},
            {"required_compatibility_score": 5, "min_triggered_entries": 3, "max_triggered_entries": 5},
            {"required_compatibility_score": 10, "min_triggered_entries": 4, "max_triggered_entries": 6},
            {"required_compatibility_score": 15, "min_triggered_entries": 4, "max_triggered_entries": 7},
            {"required_compatibility_score": 20, "min_triggered_entries": 4, "max_triggered_entries": 8},
            {"required_compatibility_score": 40, "min_triggered_entries": 5, "max_triggered_entries": 10},
            {"required_compatibility_score": 60, "min_triggered_entries": 5, "max_triggered_entries": 11},
        ]

        return {
            "is_empty_pool": is_empty_pool,
            "characters": characters,
            "rel_scores": rel_matrix,
            "rules": {
                "harmony_bonus_by_star": {str(k): v for k, v in note_advisor.HARMONY_BONUS_BY_STAR.items()},
                "harmony_levels": harmony_levels,
                "entry_triggers": [t for t in trigger_tiers if int(t.get("required_compatibility_score", 0)) <= 100],
                "pos_apt": {
                    "trig_prob_by_star": {str(k): v for k, v in note_advisor.POS_APT_TRIG_PROB.items()},
                    "unknown_prior_prob": note_advisor.POS_APT_UNKNOWN_PRIOR_PROB,
                    "round_mix": [[r, w] for r, w in note_advisor.POS_APT_ROUND_MIX],
                    "full_scale_eval": note_advisor.POS_APT_FULL_SCALE_EVAL,
                    "valid_positions": list(note_advisor.VALID_POS_CODES),
                },
            },
            "own_notes": own_notes,
            "borrowed_notes": bor_notes,
            "revision_warning": note_advisor.NOTE_REVISION_WARNING,
        }

    def get_compatibility_json_bytes(self) -> bytes:
        """返回带文件指纹缓存的 /api/compatibility UTF-8 JSON 字节串，命中时 <1ms 且不锁主引擎。"""
        fp = self._compat_fingerprint()
        cached_bytes = self._compat_json_bytes
        if cached_bytes is not None and self._compat_cache_key == fp:
            return cached_bytes
        with self._compat_lock:
            fp = self._compat_fingerprint()
            if self._compat_json_bytes is not None and self._compat_cache_key == fp:
                return self._compat_json_bytes
            data = self._compute_compatibility_data()
            body = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            # 仅当计算期间指纹未变更时回填缓存，防止旧计算结果覆盖并发失效
            if self._compat_fingerprint() == fp:
                self._compat_cache_key = fp
                self._compat_json_bytes = body
            return body

    def get_compatibility_data(self) -> dict:
        """返回相性查询全量数据包（独立副本，防止调用方原地修改污染进程内缓存）。"""
        return json.loads(self.get_compatibility_json_bytes().decode("utf-8"))

    def get_plans(self) -> dict:
        """扫描 data/plans/*.md（兼容旧路径 docs/*_plan.md）与 docs/*_guide.md，汇总个人养成计划与攻略文档。"""
        items: list[dict] = []
        # (path, rel_path, is_plan) 按优先级收集：data/plans/*.md > docs/*_plan.md > docs/*_guide.md
        candidates: list[tuple[str, str, bool]] = []
        seen_slugs: set[str] = set()

        def _add_candidate(path: str, rel_prefix: str, is_plan: bool) -> None:
            fname = os.path.basename(path)
            slug = os.path.splitext(fname)[0]
            if slug in seen_slugs:
                return
            seen_slugs.add(slug)
            candidates.append((path, f"{rel_prefix}/{fname}", is_plan))

        plans_dir = _get_plans_dir()
        if os.path.isdir(plans_dir):
            for p in sorted(glob.glob(os.path.join(plans_dir, "*.md"))):
                _add_candidate(p, "data/plans", True)
        if os.path.isdir(DOCS_DIR):
            for p in sorted(glob.glob(os.path.join(DOCS_DIR, "*_plan.md"))):
                _add_candidate(p, "docs", True)
            for p in sorted(glob.glob(os.path.join(DOCS_DIR, "*_guide.md"))):
                _add_candidate(p, "docs", False)
        # 若当前 docs 目录未包含 quickstart_guide.md，则依次兜底检查程序自带的 docs/ 或 packaging/
        if "quickstart_guide" not in seen_slugs:
            for fallback_qs in (
                os.path.join(BASE_DIR, "docs", "quickstart_guide.md"),
                os.path.join(BASE_DIR, "packaging", "quickstart_guide.md"),
            ):
                if os.path.isfile(fallback_qs):
                    _add_candidate(fallback_qs, "docs", False)
                    break
        if not candidates:
            return {"generated_at": time.strftime("%Y-%m-%d %H:%M:%S"), "plans": items}

        char_db = self.chars
        head_map = self.head_map
        for path, rel_path, is_plan in candidates:
            fname = os.path.basename(path)
            slug = os.path.splitext(fname)[0]
            try:
                with open(path, encoding="utf-8") as f:
                    content = f.read()
            except OSError:
                continue

            # 解析标题（首个 # 标题）
            m_title = re.search(r"(?m)^#\s+(.+?)\s*$", content)
            title = m_title.group(1).strip() if m_title else slug

            # 解析可选 HTML 注释元信息（plan_tag / plan_status / plan_chars / plan_summary）
            meta: dict[str, str] = {}
            m_comment = re.search(r"<!--(.*?)-->", content, flags=re.S)
            if m_comment:
                for line in m_comment.group(1).splitlines():
                    if ":" in line:
                        k, v = line.split(":", 1)
                        meta[k.strip().lower()] = v.strip()

            tag = meta.get("plan_tag") or ("养成计划" if is_plan else "专题攻略")
            status = meta.get("plan_status") or ("进行中" if is_plan else "常驻参考")
            summary = meta.get("plan_summary") or ""
            if not summary:
                for line in content.splitlines():
                    s = line.strip()
                    if s and not s.startswith("#") and not s.startswith("<!--") and not s.startswith("-->") and not s.startswith("---"):
                        summary = re.sub(r"^[>\-\*\s]+", "", s)
                        summary = re.sub(r"\*\*(.+?)\*\*", r"\1", summary)
                        summary = summary[:110]
                        break

            related_chars = []
            raw_cids = meta.get("plan_chars", "")
            for tok in re.split(r"[,\s]+", raw_cids):
                if tok.isdigit():
                    cid = int(tok)
                    cinfo = char_db.get(cid) or {}
                    head_fn = head_map.get(cid)
                    related_chars.append({
                        "char_id": cid,
                        "name": cinfo.get("short_name") or cinfo.get("show_name") or str(cid),
                        "position": self._char_pos_code(cid) or str(cinfo.get("best_pos") or ""),
                        "head_url": f"/assets/heads/{head_fn}" if head_fn else "",
                    })

            mtime = _file_mtime(path)
            items.append({
                "id": slug,
                "filename": fname,
                "rel_path": rel_path,
                "kind": "plan" if is_plan else "guide",
                "title": title,
                "tag": tag,
                "status": status,
                "summary": summary,
                "related_chars": related_chars,
                "updated_at": time.strftime("%Y-%m-%d %H:%M", time.localtime(mtime)) if mtime else "",
                "mtime": mtime,
                "markdown": content,
            })

        # *_plan.md 排在前面，其次按更新时间倒序
        items.sort(key=lambda x: (0 if x["kind"] == "plan" else 1, -x["mtime"]))
        return {
            "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "plans": items,
        }

    def get_note_activation(
        self,
        note_id: str = "",
        actor_id: Optional[int] = None,
        harmony_star: int = 0,
        harmony_stars: Optional[object] = None,
    ) -> dict:
        """单本笔记/单角色反向激活真值表（100% 复用 note_advisor.evaluate_compatibility）。"""
        note_pool = _safe_read_json(_get_note_pool_file(), {})
        res = note_advisor.compute_single_note_activation_data(
            note_id,
            self.chars,
            self.rules,
            self.rel_scores,
            note_pool,
            actor_id=actor_id,
            harmony_star=harmony_star,
            harmony_stars=harmony_stars,
        )
        if not res.get("ok"):
            return res
        tn = res.get("target_note") or {}
        tn["head"] = _head_url(tn.get("actor_id"), self.head_map)
        for key in ("own_activations", "borrow_activations"):
            for item in res.get(key) or []:
                item["head"] = _head_url(item.get("char_id"), self.head_map)
                if item.get("partner"):
                    item["partner"]["head"] = _head_url(item["partner"].get("actor_id"), self.head_map)
        for item in res.get("static_rankings") or []:
            item["head"] = _head_url(item.get("char_id"), self.head_map)
        return res

    def _card_swap_path(self, *, ensure_parent: bool = False) -> str:
        explicit = getattr(self, "card_swap_state_file", None)
        if explicit:
            return str(explicit)
        return _get_card_swap_state_file(ensure_parent=ensure_parent)

    def get_card_swap_state(self) -> dict[str, Any]:
        """读取本地换卡池持久化状态（缺失返回 None，损坏安全降级且不覆写磁盘原文件；同赛季扩套自动右补 0）。"""
        path = self._card_swap_path()
        data, status = storage_io.read_json_safe(path, default=None, locked=True)
        if status == "missing":
            return {"ok": True, "state": None}
        if status == "corrupt" or not isinstance(data, dict):
            return {"ok": True, "state": None, "corrupt": True}
        return {"ok": True, "state": _upgrade_card_swap_state_length(data)}

    def save_card_swap_state(self, payload: dict[str, Any]) -> dict[str, Any]:
        """严格校验并原子持久化换卡池状态到当前账号的 card_swap_state.json。"""
        normalized = _validate_card_swap_payload(payload)
        path = self._card_swap_path(ensure_parent=True)
        storage_io.atomic_write_json(
            path,
            normalized,
            indent=2,
            ensure_ascii=False,
            trailing_newline=True,
        )
        return {"ok": True, "updated_at": normalized["updated_at"]}


_CARD_SWAP_BOOKS: dict[str, tuple[int, int]] = {
    "s2": (8, 10),
}
_CARD_SWAP_MAX_FRIENDS = 60
_CARD_SWAP_MAX_NAME_LEN = 24
_CARD_SWAP_MAX_ID_LEN = 64
_CARD_SWAP_MAX_TS_LEN = 64
_CARD_SWAP_MAX_BODY_BYTES = 256 * 1024
_CTRL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]+")


def _pad_profile_for_book(profile: Any, num_sets: int, slots_per_set: int) -> Any:
    if not isinstance(profile, dict):
        return profile
    total_cards = num_sets * slots_per_set
    out = dict(profile)
    st = out.get("states")
    if isinstance(st, list) and len(st) < total_cards and len(st) % slots_per_set == 0:
        out["states"] = list(st) + [0] * (total_cards - len(st))
    cov = out.get("coveredSets")
    if isinstance(cov, list) and len(cov) < num_sets:
        out["coveredSets"] = list(cov) + [False] * (num_sets - len(cov))
    return out


def _upgrade_card_swap_state_length(data: dict[str, Any]) -> dict[str, Any]:
    """同赛季新增波次套数后，平滑向后兼容旧版磁盘状态（右补 0 / False，不篡改原文件）。"""
    book_id = str(data.get("book_id") or "s2").strip().lower()
    spec = _CARD_SWAP_BOOKS.get(book_id)
    if not spec:
        return data
    num_sets, slots_per_set = spec
    out = dict(data)
    if "me" in out:
        out["me"] = _pad_profile_for_book(out["me"], num_sets, slots_per_set)
    if isinstance(out.get("friends"), list):
        out["friends"] = [_pad_profile_for_book(f, num_sets, slots_per_set) for f in out["friends"]]
    return out


def _clean_card_swap_str(value: Any, max_len: int, field_name: str) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError(f"{field_name} 必须为字符串")
    cleaned = _CTRL_CHARS_RE.sub("", value).strip()
    return cleaned[:max_len]


def _validate_card_swap_states(raw: Any, expected_len: int, field_name: str) -> list[int]:
    if not isinstance(raw, list) or len(raw) != expected_len:
        raise ValueError(f"{field_name} 必须为长度为 {expected_len} 的数组")
    out: list[int] = []
    for v in raw:
        if isinstance(v, bool) or not isinstance(v, int) or v not in (0, 1, 2):
            raise ValueError(f"{field_name} 元素必须为 0/1/2 整数")
        out.append(v)
    return out


def _validate_card_swap_covered(
    raw: Any,
    states: list[int],
    num_sets: int,
    slots_per_set: int,
    field_name: str,
) -> list[bool]:
    if raw is None:
        out = [False] * num_sets
    else:
        if not isinstance(raw, list) or len(raw) != num_sets:
            raise ValueError(f"{field_name} 必须为长度为 {num_sets} 的布尔数组")
        if not all(isinstance(v, bool) for v in raw):
            raise ValueError(f"{field_name} 元素必须为布尔值")
        out = list(raw)
    for s in range(num_sets):
        base = s * slots_per_set
        if any(states[base + k] > 0 for k in range(slots_per_set)):
            out[s] = True
    return out


def _validate_card_swap_payload(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError("请求体必须为 JSON 对象")

    raw_schema = payload.get("schema", 1)
    if raw_schema is None:
        schema = 1
    elif isinstance(raw_schema, bool) or not isinstance(raw_schema, int) or raw_schema != 1:
        raise ValueError("不支持的 schema 版本")
    else:
        schema = raw_schema

    raw_book_id = payload.get("book_id", "s2")
    book_id = _clean_card_swap_str("s2" if raw_book_id is None else raw_book_id, 16, "book_id").lower()
    if book_id not in _CARD_SWAP_BOOKS:
        raise ValueError(f"不支持的 book_id: {book_id or '(空)'}")
    num_sets, slots_per_set = _CARD_SWAP_BOOKS[book_id]
    total_cards = num_sets * slots_per_set

    updated_at = _clean_card_swap_str(payload.get("updated_at"), _CARD_SWAP_MAX_TS_LEN, "updated_at")
    if not updated_at:
        updated_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

    raw_me = payload.get("me")
    if not isinstance(raw_me, dict):
        raise ValueError("缺少有效 me 对象")
    me_states = _validate_card_swap_states(raw_me.get("states"), total_cards, "me.states")
    me_covered = _validate_card_swap_covered(
        raw_me.get("coveredSets"), me_states, num_sets, slots_per_set, "me.coveredSets"
    )
    me_norm = {
        "name": _clean_card_swap_str(raw_me.get("name"), _CARD_SWAP_MAX_NAME_LEN, "me.name"),
        "states": me_states,
        "coveredSets": me_covered,
    }

    raw_friends = payload.get("friends", [])
    if raw_friends is None:
        raw_friends = []
    if not isinstance(raw_friends, list):
        raise ValueError("friends 必须为数组")
    if len(raw_friends) > _CARD_SWAP_MAX_FRIENDS:
        raise ValueError(f"friends 数量超过上限 ({_CARD_SWAP_MAX_FRIENDS})")

    friends_norm: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for idx, item in enumerate(raw_friends):
        if not isinstance(item, dict):
            raise ValueError(f"friends[{idx}] 必须为对象")
        fid = _clean_card_swap_str(item.get("id"), _CARD_SWAP_MAX_ID_LEN, f"friends[{idx}].id")
        if not fid:
            raise ValueError(f"friends[{idx}].id 不能为空")
        if fid in seen_ids:
            raise ValueError(f"friends[{idx}].id 重复: {fid}")
        seen_ids.add(fid)
        fname = _clean_card_swap_str(item.get("name"), _CARD_SWAP_MAX_NAME_LEN, f"friends[{idx}].name") or "好友"
        f_states = _validate_card_swap_states(item.get("states"), total_cards, f"friends[{idx}].states")
        f_covered = _validate_card_swap_covered(
            item.get("coveredSets"), f_states, num_sets, slots_per_set, f"friends[{idx}].coveredSets"
        )
        f_updated_at = _clean_card_swap_str(
            item.get("updated_at"), _CARD_SWAP_MAX_TS_LEN, f"friends[{idx}].updated_at"
        )
        friends_norm.append({
            "id": fid,
            "name": fname,
            "states": f_states,
            "coveredSets": f_covered,
            "updated_at": f_updated_at,
        })

    active_friend_id = _clean_card_swap_str(
        payload.get("active_friend_id"), _CARD_SWAP_MAX_ID_LEN, "active_friend_id"
    )
    if active_friend_id not in seen_ids:
        active_friend_id = ""

    return {
        "schema": schema,
        "book_id": book_id,
        "updated_at": updated_at,
        "me": me_norm,
        "friends": friends_norm,
        "active_friend_id": active_friend_id,
    }


class LiveMonitor:
    """复用 log_mirror.LiveLogMirror 的只读实时监控器（零侵入、增量读取）。"""

    def __init__(
        self,
        engine: DashboardEngine,
        *,
        auto_sync_enabled: bool = True,
        auto_sync_debounce_sec: float = 2.5,
        battle_followup_delay_sec: float = 6.0,
        watch_interval_sec: float = 2.0,
    ) -> None:
        self.engine = engine
        self._lock = threading.Lock()
        _, self.log_dir = platform_compat.resolve_game_dirs(interactive_on_missing=False)
        self.tailer: Optional[LiveLogMirror] = None
        self.attached = False
        self.last_error = ""
        self.auto_sync_enabled = bool(auto_sync_enabled)
        self.auto_sync_debounce_sec = max(0.05, float(auto_sync_debounce_sec))
        self.battle_followup_delay_sec = max(0.0, float(battle_followup_delay_sec))
        self.watch_interval_sec = max(0.2, float(watch_interval_sec))
        self._schedule_lock = threading.Lock()
        self._sync_timers: dict[str, Optional[threading.Timer]] = {
            "edu": None,
            "battle": None,
            "battle_followup": None,
        }
        self._stop_event = threading.Event()
        self._watcher_thread: Optional[threading.Thread] = None
        self._last_watched_sig: tuple[float, str, float, int] = (-1.0, "", -1.0, -1)
        self.coords_cfg = {}
        try:
            coords_p = os.path.join(BASE_DIR, "config", "button_coords.json")
            if os.path.exists(coords_p):
                with open(coords_p, "r", encoding="utf-8") as cf:
                    self.coords_cfg = json.load(cf)
        except Exception:
            self.coords_cfg = {}
        self._strategy_key: str = "training_flow"
        self.strategy = None
        self._sync_strategy_from_config(force=True)

    def _sync_strategy_from_config(self, force: bool = False) -> None:
        try:
            raw_strat = str((lc.load_hud_config() or {}).get("strategy_name") or "training_flow").strip() or "training_flow"
            saved_strat = lc.normalize_strategy_name(raw_strat)
        except Exception:
            saved_strat = "training_flow"
        if not force and self.strategy is not None and saved_strat == self._strategy_key:
            return
        try:
            self.strategy = lc.load_strategy(saved_strat)
            self._strategy_key = saved_strat
        except Exception:
            try:
                self.strategy = lc.load_strategy("training_flow")
                self._strategy_key = "training_flow"
            except Exception:
                self.strategy = None
                self._strategy_key = "training_flow"

    def _strategy_payload(self) -> dict:
        self._sync_strategy_from_config()
        meta = lc.get_strategy_meta(self.strategy)
        is_auto = bool(meta.get("is_auto", False)) or (self._strategy_key == "auto")
        eff_meta = meta
        if is_auto:
            tailer = getattr(self, "tailer", None)
            cur_st = getattr(tailer, "state", None) if tailer is not None else None
            if isinstance(cur_st, dict) and (cur_st.get("main_char_id") or cur_st.get("teammate_char_ids")):
                eff_strat = lc.resolve_turn_strategy(self.strategy, cur_st)
                eff_meta = lc.get_strategy_meta(eff_strat)
        github_repo = "EjuneG/HoopCoach"
        try:
            app_meta_p = os.path.join(BASE_DIR, "config", "app_meta.json")
            if os.path.exists(app_meta_p):
                with open(app_meta_p, "r", encoding="utf-8") as mf:
                    am = json.load(mf)
                    if isinstance(am, dict) and str(am.get("github_repo") or "").strip():
                        github_repo = str(am["github_repo"]).strip()
        except Exception:
            pass
        label_out = (
            f"自适应 → {eff_meta['short_label']}"
            if (is_auto and eff_meta.get("key") != "auto")
            else meta["label"]
        )
        short_out = (
            f"自动·{eff_meta['short_label']}"
            if (is_auto and eff_meta.get("key") != "auto")
            else meta["short_label"]
        )
        return {
            "key": meta["key"],
            "resolved_key": eff_meta["key"],
            "is_auto": is_auto,
            "label": label_out,
            "short_label": short_out,
            "is_experimental": bool(eff_meta.get("experimental", False)),
            "is_custom": bool(meta.get("is_custom", False)),
            "base_strategy": meta.get("base_strategy") or meta["key"],
            "github_repo": github_repo,
        }

    def set_log_dir(self, log_dir: str) -> None:
        with self._lock:
            if log_dir and log_dir != self.log_dir:
                self.log_dir = log_dir
                if self.tailer is not None:
                    self.tailer.close()
                self.tailer = None
                self.attached = False

    def close(self) -> None:
        """退出收口：停止后台守望、取消防抖定时器并安全关闭底层只读日志 tailer。"""
        self._stop_event.set()
        with self._schedule_lock:
            for k, tmr in list(self._sync_timers.items()):
                if tmr is not None:
                    try:
                        tmr.cancel()
                    except Exception:
                        pass
                self._sync_timers[k] = None
        with self._lock:
            if self.tailer is not None:
                try:
                    self.tailer.close()
                except Exception:
                    pass
                self.tailer = None
            self.attached = False

    def _cancel_timer_locked(self, slot: str) -> None:
        tmr = self._sync_timers.get(slot)
        if tmr is not None:
            try:
                tmr.cancel()
            except Exception:
                pass
            self._sync_timers[slot] = None

    def _schedule_auto_sync(
        self,
        kind: str,
        *,
        mode: str = "",
        delay: Optional[float] = None,
        allow_followup: bool = True,
        slot: Optional[str] = None,
    ) -> None:
        if not self.auto_sync_enabled or self._stop_event.is_set():
            return
        timer_slot = slot or kind
        wait_sec = self.auto_sync_debounce_sec if delay is None else max(0.05, float(delay))
        with self._schedule_lock:
            if self._stop_event.is_set():
                return
            self._cancel_timer_locked(timer_slot)
            if timer_slot == "battle":
                self._cancel_timer_locked("battle_followup")
            tmr = threading.Timer(
                wait_sec,
                self._run_auto_sync,
                kwargs={
                    "kind": kind,
                    "mode": mode,
                    "allow_followup": allow_followup,
                    "slot": timer_slot,
                },
            )
            tmr.daemon = True
            self._sync_timers[timer_slot] = tmr
            tmr.start()

    def _run_auto_sync(
        self,
        *,
        kind: str,
        mode: str = "",
        allow_followup: bool = True,
        slot: str = "",
    ) -> None:
        with self._schedule_lock:
            if slot and self._sync_timers.get(slot) is not None:
                self._sync_timers[slot] = None
        if self._stop_event.is_set() or not self.auto_sync_enabled:
            return
        try:
            if kind == "edu":
                self.engine.sync_runs_incremental(log_dir=self.log_dir, async_snapshot=True)
            elif kind == "battle":
                res = self.engine.sync_battles_incremental(log_dir=self.log_dir)
                # PVP / 协会赛明文 JSON 可能在退出结算画面数秒后才落盘，首次未命中时安排 1 次轻补查（~7ms）
                if (
                    allow_followup
                    and mode != "holy_mountain"
                    and not res.get("changed")
                    and self.battle_followup_delay_sec > 0.0
                    and not self._stop_event.is_set()
                ):
                    self._schedule_auto_sync(
                        "battle",
                        mode=mode,
                        delay=self.battle_followup_delay_sec,
                        allow_followup=False,
                        slot="battle_followup",
                    )
        except Exception:
            pass

    def _handle_mirror_events(self, events: list[dict]) -> None:
        if not events or self._stop_event.is_set():
            return
        profile_switched = False
        edu_hit = False
        battle_mode = ""
        battle_hit = False
        for ev in events:
            if not isinstance(ev, dict):
                continue
            ek = ev.get("kind")
            if ek == "profile_switched":
                profile_switched = True
            elif ek == "edu_settled":
                edu_hit = True
            elif ek == "battle_settled":
                battle_hit = True
                m = str(ev.get("mode") or "")
                if m == "holy_mountain" or not battle_mode:
                    battle_mode = m
        if profile_switched:
            try:
                if not self.engine.check_profile_revision(rebuild_snapshot=True):
                    self.engine.invalidate_profile_caches(rebuild_snapshot=True)
            except Exception:
                pass
        if not self.auto_sync_enabled:
            return
        if edu_hit:
            self._schedule_auto_sync("edu")
        if battle_hit:
            self._schedule_auto_sync("battle", mode=battle_mode, allow_followup=True)

    def _probe_log_activity_sig(self) -> tuple[float, str, float, int]:
        """仅靠两次 os.stat 探测日志目录与当前文件是否发生增长，零文件读取开销。"""
        ld = self.log_dir or ""
        dir_mt = _file_mtime(ld) if ld else -1.0
        lp = ""
        if self.tailer is not None and self.tailer.log_path:
            lp = self.tailer.log_path
        if lp:
            try:
                st = os.stat(lp)
                return (dir_mt, lp, st.st_mtime, st.st_size)
            except OSError:
                return (dir_mt, lp, -1.0, -1)
        return (dir_mt, "", -1.0, -1)

    def start_auto_sync_watcher(self) -> None:
        """启动极轻量后台日志守望：仅在日志文件真的写入新内容时增量读取几行并触发自动同步。"""
        if not self.auto_sync_enabled:
            return
        with self._schedule_lock:
            if self._watcher_thread is not None and self._watcher_thread.is_alive():
                return
            self._stop_event.clear()

            def _watch_loop() -> None:
                while not self._stop_event.wait(self.watch_interval_sec):
                    if not self.auto_sync_enabled or not self.log_dir or not os.path.isdir(self.log_dir):
                        continue
                    sig = self._probe_log_activity_sig()
                    if self.attached and sig == self._last_watched_sig:
                        continue
                    evs: list[dict] = []
                    with self._lock:
                        try:
                            evs = self._ensure_attached()
                        except Exception:
                            evs = []
                        self._last_watched_sig = self._probe_log_activity_sig()
                    if evs:
                        self._handle_mirror_events(evs)

            th = threading.Thread(target=_watch_loop, daemon=True, name="lqsn-auto-sync-watcher")
            self._watcher_thread = th
            th.start()

    def _ensure_attached(self) -> list[dict]:
        if not self.log_dir or not os.path.isdir(self.log_dir):
            self.last_error = f"未找到游戏日志目录: {self.log_dir}"
            return []
        if self.tailer is None:
            self.tailer = LiveLogMirror(self.log_dir, track_profiles=True)
        if not self.attached:
            self.attached = self.tailer.attach_latest()
            return []
        return self.tailer.poll() or []

    @staticmethod
    def _detect_processes() -> dict[str, bool]:
        out = {"game_running": False, "driver_running": False, "hud_running": False}
        if platform_compat.IS_WINDOWS:
            try:
                out["game_running"] = platform_compat.win32_query_game_rect() is not None
                out["hud_running"] = True
            except Exception:
                pass
            return out
        try:
            ps = subprocess.run(["ps", "-eo", "args"], capture_output=True, text=True, timeout=1.5)
            txt = ps.stdout or ""
            out["game_running"] = ("LQSN" in txt and (".exe" in txt or "wine" in txt or "proton" in txt.lower()))
            out["driver_running"] = False
            out["hud_running"] = ("live_coach.py" in txt)
        except Exception:
            pass
        return out

    def get_snapshot(self) -> dict:
        polled_evs: list[dict] = []
        with self._lock:
            try:
                polled_evs = self._ensure_attached()
                self.last_error = ""
            except Exception as e:
                self.last_error = str(e)
            self._last_watched_sig = self._probe_log_activity_sig()
        if polled_evs:
            self._handle_mirror_events(polled_evs)
        sync_meta = self.engine.get_sync_meta()
        with self._lock:
            procs = self._detect_processes()
            if not self.tailer or not self.tailer.log_path:
                return {
                    "ok": False,
                    "status": "offline",
                    "status_label": "未检测到游戏日志",
                    "error": self.last_error,
                    "processes": procs,
                    "timestamp": time.strftime("%H:%M:%S"),
                    "sync_meta": sync_meta,
                }

            st = self.tailer.state
            log_path = self.tailer.log_path
            log_mtime = _file_mtime(log_path)
            idle_sec = max(0, int(time.time() - log_mtime)) if log_mtime > 0 else 99999

            exp_round = int(st.get("exp_round") or 0)
            left_round = int(st.get("left_round") or 0)
            round_type = int(st.get("round_type") or 1)
            weekend_day = int(st.get("weekend_day") or 0)
            active_views = sorted(list(st.get("active_ui_views") or []))

            in_end_view = any(
                ("end_reward" in v or "edu_settlement" in v or "edu_end." in v or "edu_end_" in v)
                for v in active_views
            )
            pre_cid = st.get("pre_edu_char_id")
            if hasattr(self.tailer, "has_edu_run"):
                has_edu_run = bool(getattr(self.tailer, "has_edu_run", False))
                run_ended = bool(getattr(self.tailer, "run_ended", False))
                in_edu = bool(has_edu_run and not run_ended and not in_end_view)
            else:
                in_edu = bool(
                    st.get("main_char_id")
                    and exp_round > 0
                    and not in_end_view
                    and int(st.get("edu_state_id") or 0) != 5
                    and not pre_cid
                )

            if not procs["game_running"] and idle_sec > 180:
                status = "offline"
                status_label = f"游戏离线（上次日志 {idle_sec // 60} 分钟前）"
            elif in_end_view:
                status = "settlement"
                status_label = "停在育成结算页"
            elif in_edu:
                status = "running_edu"
                status_label = "全自动托管中" if procs["driver_running"] else "育成对局进行中"
            else:
                status = "lobby"
                status_label = "大厅 / 准备开局"

            # 大厅 / 备战选人态：彻底隔离上局残留数据，优先展示新选主力（pre_edu_char_id）
            if status == "lobby" or (status == "offline" and not in_edu and not in_end_view):
                is_pre_edu = bool(pre_cid)
                main_cid = int(pre_cid) if is_pre_edu else None
                main_obj = self.engine.chars.get(main_cid, {}) if main_cid else {}
                main_name = main_obj.get("short_name", str(main_cid)) if main_cid else "未开局"
                if status == "lobby" and is_pre_edu:
                    status_label = f"备战选人 · {main_name}"
                return {
                    "ok": True,
                    "status": status,
                    "status_label": status_label,
                    "timestamp": time.strftime("%H:%M:%S"),
                    "log_file": os.path.basename(log_path),
                    "idle_sec": idle_sec,
                    "processes": procs,
                    "edu": {
                        "main_char_id": main_cid,
                        "main_name": main_name,
                        "main_pos": self.engine._char_pos_code(main_cid) if main_cid else "",
                        "main_head": _head_url(main_cid, self.engine.head_map) if main_cid else "",
                        "is_pre_edu": is_pre_edu,
                        "teammates": [],
                        "rank": 0,
                        "exp_round": 0,
                        "left_round": 0,
                        "week_no": 0,
                        "day_label": "备战中" if is_pre_edu else "大厅",
                        "round_type": "备战" if is_pre_edu else "大厅",
                        "ps": 0,
                        "ps_max": 130,
                        "gold": 0,
                        "chapter_cfg_id": 6,
                        "is_blizzard": True,
                        "scenario_label": "雪原越冬合训",
                        "max_rounds": 49,
                        "temperature": None,
                        "temperature_tier": "",
                        "building_levels_by_mat": {"21": 0, "22": 0, "23": 0},
                        "building_total_level": 0,
                        "building_materials": {"21": 0, "22": 0, "23": 0},
                        "witch_burst": False,
                        "witch_burst_left_rounds": 0,
                        "is_onsen_scene": False,
                        "has_lamp": False,
                        "lamp_trammel": 0,
                        "lamp_awake_level": 0,
                        "lamp_break_level": 0,
                        "lamp_icon": "",
                        "mgr_energy": 0,
                        "mgr_explosive": 0,
                        "mgr_max_explosive": 0,
                        "is_beach": False,
                        "store_open": False,
                        "cur_story": [],
                        "active_views": active_views[-6:],
                        "stats": [],
                        "equips": [],
                        "active_states": [],
                        "learned_skills": [],
                        "store_items": [],
                        "gashapon": {
                            "items": [],
                            "is_continue": False,
                            "is_special": False,
                            "select_cnt": 0,
                            "refresh_cnt": 0,
                            "refresh_price": 0,
                            "group_refresh_cnt": None,
                        },
                        "train_top": [],
                        "strategy": self._strategy_payload(),
                        "next_action": (
                            f"已选定主力「{main_name}」，完成笔记与器材编队并开始育成后自动切入实时对局…"
                            if is_pre_edu
                            else "当前处于游戏大厅，进入育成选人或开始新对局后自动同步…"
                        ),
                    },
                    "recent_lines": list(self.tailer.recent_lines)[-18:],
                    "sync_meta": sync_meta,
                }

            # 主力与队友信息（局内或结算页展示本局数据）
            main_cid = st.get("main_char_id") or pre_cid
            main_obj = self.engine.chars.get(int(main_cid), {}) if main_cid else {}
            teammates = []
            for tcid in st.get("teammate_char_ids") or []:
                tc = self.engine.chars.get(int(tcid), {})
                teammates.append({
                    "id": int(tcid),
                    "name": tc.get("short_name") or str(tcid),
                    "head": _head_url(int(tcid), self.engine.head_map),
                })

            # 六维与属性上限
            props = st.get("props") or {}
            pmax = st.get("prop_max") or {}
            stats_list = []
            for sid in STAT_IDS:
                val = int(props.get(sid, props.get(str(sid), 0)) or 0)
                cap = int(pmax.get(sid, pmax.get(str(sid), 1500)) or 1500)
                lvl = int((st.get("focus_levels") or {}).get(sid - 100, 1) or 1)
                stats_list.append({
                    "id": sid,
                    "name": STAT_NAMES[sid],
                    "val": val,
                    "cap": cap,
                    "level": lvl,
                    "pct": round(min(100.0, (val / cap * 100.0) if cap > 0 else 0.0), 1),
                })

            # 器材熟度进度
            card_to_cfg = st.get("supactor_card_to_cfg") or {}
            card_trammel = st.get("supactor_card_trammel") or {}
            lamp_break_lv = int(st.get("lamp_break_level") or 0)
            lamp_awake_lv = int(st.get("lamp_awake_level") or 0)
            equips_progress = []
            for card_id, tram in card_trammel.items():
                cfg_id = card_to_cfg.get(card_id) or card_to_cfg.get(str(card_id))
                cfg_int = int(cfg_id) if cfg_id else 0
                eq = self.engine._get_equip_meta(cfg_int) if cfg_int else {}
                item_d = {
                    "cfg_id": cfg_int,
                    "name": eq.get("name", f"器材#{cfg_id or card_id}"),
                    "icon": _equip_icon_url(cfg_int if cfg_int else None, self.engine.equip_icon_map, eq.get("icon_file", "")),
                    "trammel": int(tram or 0),
                    "is_max": int(tram or 0) >= 100,
                }
                if cfg_int == 11010:
                    item_d["break_level"] = lamp_break_lv
                    item_d["awake_level"] = lamp_awake_lv
                equips_progress.append(item_d)
            equips_progress.sort(key=lambda x: (-x["trammel"], x["cfg_id"]))

            # 实时训练评分 Top 3 与当前军师建议
            train_top = []
            next_action_summary = ""
            try:
                self._sync_strategy_from_config()
                strat = self.strategy
                scored_live = None
                if strat and self.tailer.last_train_cmds and len(self.tailer.last_train_cmds) == 6:
                    scored_live = lc.score_training_turn(st, self.tailer.last_train_cmds, strat)
                    for item in (scored_live or [])[:3]:
                        cmd_obj = item.get("cmd") if isinstance(item.get("cmd"), dict) else {}
                        raw_ev = item.get("score") if item.get("score") is not None else item.get("ev", 0.0)
                        raw_fail = (
                            cmd_obj.get("fail_rate")
                            if cmd_obj.get("fail_rate") is not None
                            else item.get("fail_rate", 0)
                        )
                        raw_ps = (
                            cmd_obj.get("ps")
                            if cmd_obj.get("ps") is not None
                            else item.get("ps_cost", 0)
                        )
                        raw_tags = item.get("hud_tags") or item.get("tags") or []
                        train_top.append({
                            "idx": int(item.get("idx", 0)),
                            "name": item.get("name", ""),
                            "ev": round(float(raw_ev or 0.0), 1),
                            "fail_rate": int(raw_fail or 0),
                            "ps_cost": int(raw_ps or 0),
                            "tags": list(raw_tags)[:4],
                        })
                is_sp_gasha_live = bool(
                    round_type == 1
                    and hasattr(lc, "is_in_weekday_special_gasha")
                    and lc.is_in_weekday_special_gasha(st)
                )
                if (
                    (
                        round_type == 2
                        or is_sp_gasha_live
                        or (hasattr(lc, "has_weekday_outing") and lc.has_weekday_outing(st))
                    )
                    and strat
                    and hasattr(lc, "evaluate_weekend_and_shop")
                ):
                    wk = lc.evaluate_weekend_and_shop(
                        st,
                        strat,
                        weekday_train_scored=(scored_live if (round_type == 1 and not is_sp_gasha_live) else None),
                    )
                    if isinstance(wk, dict):
                        waka_tag = ""
                        waka_r_d = wk.get("waka_refresh_advice")
                        if isinstance(waka_r_d, dict) and waka_r_d.get("recommend") and waka_r_d.get("short_text"):
                            waka_tag = f" · {waka_r_d['short_text']}"
                        if (
                            round_type == 2
                            or is_sp_gasha_live
                            or wk.get("is_gasha_continue")
                            or (wk.get("best_act") or (0, 0))[0] > 0
                            or not train_top
                        ):
                            next_action_summary = (wk.get("best_compact") or wk.get("headline") or "") + waka_tag
                        elif train_top:
                            top0 = train_top[0]
                            act_lbl = "推荐休息" if int(top0.get("idx", 0)) == 0 else "推荐训练"
                            next_action_summary = f"{act_lbl}：{top0['name']} (EV {top0['ev']:.0f}) · 🌴可野上外出{waka_tag}"
                elif train_top:
                    top0 = train_top[0]
                    act_lbl = "推荐休息" if int(top0.get("idx", 0)) == 0 else "推荐训练"
                    next_action_summary = f"{act_lbl}：{top0['name']} (EV {top0['ev']:.0f})"
            except Exception:
                pass

            week_no = ((exp_round - 1) // 7 + 1) if exp_round > 0 else 0
            day_in_week = ((exp_round - 1) % 7 + 1) if exp_round > 0 else 0
            day_names = {1: "周一", 2: "周二", 3: "周三", 4: "周四", 5: "周五", 6: "周六", 7: "周日"}

            chapter_cfg_id = int(st.get("chapter_cfg_id") or 5)
            is_blizzard = chapter_cfg_id in (6, 7)
            scenario_label = (
                "雪原大师" if chapter_cfg_id == 6 else ("雪原普通" if chapter_cfg_id == 7 else "东部大赛")
            )
            max_rounds = 43 if chapter_cfg_id == 7 else 49
            raw_bldg_by_mat = st.get("building_levels_by_mat") or {}
            bldg_by_mat = {
                str(m): int(raw_bldg_by_mat.get(m, raw_bldg_by_mat.get(str(m), 0)) or 0)
                for m in (21, 22, 23)
            }
            raw_bldg_mats = st.get("building_materials") or {}
            bldg_mats = {
                str(m): int(raw_bldg_mats.get(m, raw_bldg_mats.get(str(m), 0)) or 0)
                for m in (21, 22, 23)
            }
            temp_val = st.get("temperature")
            live_states = _build_live_states(st)
            live_skills = _build_live_skills(st)
            live_store_items, live_gashapon = _build_live_shop_and_gasha(st)

            return {
                "ok": True,
                "status": status,
                "status_label": status_label,
                "timestamp": time.strftime("%H:%M:%S"),
                "log_file": os.path.basename(log_path),
                "idle_sec": idle_sec,
                "processes": procs,
                "edu": {
                    "main_char_id": main_cid,
                    "main_name": main_obj.get("short_name", "未识别"),
                    "main_pos": self.engine._char_pos_code(int(main_cid)) if main_cid else "",
                    "main_head": _head_url(int(main_cid), self.engine.head_map) if main_cid else "",
                    "is_pre_edu": False,
                    "teammates": teammates,
                    "rank": int(st.get("rank") or 0),
                    "exp_round": exp_round,
                    "left_round": left_round,
                    "week_no": week_no,
                    "day_label": day_names.get(day_in_week, "—"),
                    "round_type": "周末" if round_type == 2 else "平日",
                    "ps": int(st.get("ps") or 0),
                    "ps_max": int(st.get("ps_max") or 130),
                    "gold": int(st.get("gold") or 0),
                    "chapter_cfg_id": chapter_cfg_id,
                    "is_blizzard": is_blizzard,
                    "scenario_label": scenario_label,
                    "max_rounds": max_rounds,
                    "temperature": int(temp_val) if temp_val is not None else None,
                    "temperature_tier": str(st.get("temperature_tier") or ""),
                    "building_levels_by_mat": bldg_by_mat,
                    "building_total_level": int(st.get("building_total_level") or 0),
                    "building_materials": bldg_mats,
                    "witch_burst": bool(st.get("witch_burst", False)),
                    "witch_burst_left_rounds": int(st.get("witch_burst_left_rounds") or 0),
                    "is_onsen_scene": bool(st.get("is_onsen_scene", False)),
                    "has_lamp": bool(st.get("has_lamp", False)),
                    "lamp_trammel": int(st.get("lamp_trammel") or 0),
                    "lamp_awake_level": lamp_awake_lv,
                    "lamp_break_level": lamp_break_lv,
                    "lamp_icon": (
                        _equip_icon_url(
                            11010,
                            self.engine.equip_icon_map,
                            (self.engine._get_equip_meta(11010) or {}).get("icon_file", ""),
                        )
                        if st.get("has_lamp")
                        else ""
                    ),
                    "mgr_energy": int(st.get("mgr_energy") or 0),
                    "mgr_explosive": int(st.get("mgr_explosive") or 0),
                    "mgr_max_explosive": int(st.get("mgr_max_explosive") or 0),
                    "is_beach": bool(st.get("is_beach_scene", False)),
                    "store_open": bool(st.get("store_open", False)),
                    "cur_story": list(st.get("cur_story") or []),
                    "active_views": active_views[-6:],
                    "stats": stats_list,
                    "equips": equips_progress,
                    "active_states": live_states,
                    "learned_skills": live_skills,
                    "store_items": live_store_items,
                    "gashapon": live_gashapon,
                    "train_top": train_top,
                    "strategy": self._strategy_payload(),
                    "next_action": next_action_summary,
                },
                "recent_lines": list(self.tailer.recent_lines)[-18:],
                "sync_meta": sync_meta,
            }


def export_static_snapshot(engine: DashboardEngine) -> str:
    os.makedirs(DASHBOARD_DATA_DIR, exist_ok=True)
    overview = engine.get_overview()
    box = engine.get_box()
    compatibility = engine.get_compatibility_data()
    plans = engine.get_plans()
    # 静态离线模式下把图片路径改写为相对项目根目录路径，便于直接 file:// 双击预览
    def _rewrite_assets(obj: Any) -> Any:
        if isinstance(obj, str):
            if obj.startswith("/assets/heads/"):
                return "../data/hoopgirls/heads/" + obj[len("/assets/heads/"):]
            if obj.startswith("/assets/equips/"):
                return "../data/hoopgirls/equipment_icons/" + obj[len("/assets/equips/"):]
            return obj
        if isinstance(obj, list):
            return [_rewrite_assets(x) for x in obj]
        if isinstance(obj, dict):
            return {k: _rewrite_assets(v) for k, v in obj.items()}
        return obj

    payload = _rewrite_assets({
        "overview": overview,
        "box": box,
        "compatibility": compatibility,
        "plans": plans,
    })
    out_js = os.path.join(DASHBOARD_DATA_DIR, "snapshot.js")
    tmp_js = out_js + ".tmp"
    with open(tmp_js, "w", encoding="utf-8") as f:
        f.write("// Auto-generated personal snapshot (gitignored)\n")
        f.write("window.LQSN_DASHBOARD_SNAPSHOT = ")
        json.dump(payload, f, ensure_ascii=False, separators=(",", ":"))
        f.write(";\n")
    os.replace(tmp_js, out_js)
    return out_js


_LOCAL_HOST_SET = {"127.0.0.1", "localhost", "::1"}


class PayloadTooLargeError(ValueError):
    """HTTP 请求体超出最大允许字节数。"""


class InvalidJsonError(ValueError):
    """HTTP 请求体不是合法的 UTF-8 JSON 对象。"""


def _parse_local_host_header(raw_host: str) -> Optional[tuple[str, Optional[int]]]:
    """解析并校验 Host 头是否为本机回环地址（127.0.0.1 / localhost / [::1]）。"""
    s = str(raw_host or "").strip().lower()
    if not s or any(ch in s for ch in ("@", "/", "\\", " ", "\t", "\r", "\n")):
        return None
    if s.startswith("["):
        m = re.fullmatch(r"\[([^\]]+)\](?::(\d+))?", s)
        if not m:
            return None
        host = m.group(1)
        port_str = m.group(2)
    else:
        if s.count(":") > 1:
            return None
        if ":" in s:
            host, port_str = s.split(":", 1)
        else:
            host, port_str = s, None
    if host not in _LOCAL_HOST_SET:
        return None
    port: Optional[int] = None
    if port_str is not None:
        if not port_str.isdigit():
            return None
        port = int(port_str)
        if port < 1 or port > 65535:
            return None
    return host, port


def _is_local_origin_or_referer(raw_url: str, server_port: Optional[int]) -> bool:
    """校验 Origin 或 Referer 是否同源匹配本机回环 HTTP 地址。"""
    s = str(raw_url or "").strip()
    if not s or s.lower() == "null":
        return False
    try:
        parsed = urllib.parse.urlparse(s)
    except Exception:
        return False
    if (parsed.scheme or "").lower() != "http":
        return False
    host = (parsed.hostname or "").lower().strip("[]")
    if host not in _LOCAL_HOST_SET:
        return False
    try:
        req_port = parsed.port
    except ValueError:
        return False
    effective_port = req_port if req_port is not None else 80
    if effective_port < 1 or effective_port > 65535:
        return False
    if server_port is not None and server_port > 0 and effective_port != server_port:
        return False
    return True


def make_handler(engine: DashboardEngine, live_monitor: LiveMonitor):
    class DashboardHandler(BaseHTTPRequestHandler):
        def setup(self) -> None:
            try:
                conn = getattr(self, "connection", None)
                if conn is not None and hasattr(conn, "settimeout"):
                    conn.settimeout(15.0)
            except Exception:
                pass
            super().setup()

        def log_message(self, fmt: str, *args: Any) -> None:
            # 保持终端安静，只在出错时打印（PyInstaller console=False 下 sys.stderr 可能为 None）
            if args and len(args) >= 2 and str(args[1]).startswith(("4", "5")):
                err_stream = sys.stderr
                if err_stream is not None:
                    try:
                        err_stream.write(f"[Dashboard] {self.address_string()} - {fmt % args}\n")
                    except Exception:
                        pass

        def _get_server_port(self) -> Optional[int]:
            srv = getattr(self, "server", None)
            addr = getattr(srv, "server_address", None)
            if isinstance(addr, (tuple, list)) and len(addr) >= 2:
                try:
                    p = int(addr[1])
                    return p if p > 0 else None
                except (ValueError, TypeError):
                    return None
            return None

        def _verify_local_request(self, is_write: bool = False) -> bool:
            raw_host = (self.headers.get("Host") or "").strip()
            if _parse_local_host_header(raw_host) is None:
                self._send_json({"ok": False, "error": "禁止非本机 Host 访问"}, HTTPStatus.FORBIDDEN)
                return False
            if is_write:
                server_port = self._get_server_port()
                origin = (self.headers.get("Origin") or "").strip()
                referer = (self.headers.get("Referer") or "").strip()
                sec_fetch_site = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
                if origin and not _is_local_origin_or_referer(origin, server_port):
                    self._send_json({"ok": False, "error": "拒绝跨站写请求 (Origin)"}, HTTPStatus.FORBIDDEN)
                    return False
                if referer and not _is_local_origin_or_referer(referer, server_port):
                    self._send_json({"ok": False, "error": "拒绝跨站写请求 (Referer)"}, HTTPStatus.FORBIDDEN)
                    return False
                if not origin and not referer and sec_fetch_site == "cross-site":
                    self._send_json({"ok": False, "error": "拒绝跨站写请求 (Sec-Fetch-Site)"}, HTTPStatus.FORBIDDEN)
                    return False
            return True

        def _send_json_bytes(self, body: bytes, status: int = HTTPStatus.OK) -> None:
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            if getattr(self, "close_connection", False):
                self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)

        def _graceful_close_after_early_response(self, max_drain_bytes: int = 2 * 1024 * 1024) -> None:
            """提前返回 413 等错误后半关闭写端并有限排空输入缓冲，避免 Windows Winsock 发 TCP RST 截断响应。"""
            import socket

            try:
                self.wfile.flush()
            except Exception:
                pass
            conn = getattr(self, "connection", None)
            if conn is None:
                return
            try:
                conn.shutdown(socket.SHUT_WR)
            except OSError:
                pass
            try:
                prev_timeout = conn.gettimeout()
                conn.settimeout(0.5)
                drained = 0
                while drained < max_drain_bytes:
                    chunk = conn.recv(65536)
                    if not chunk:
                        break
                    drained += len(chunk)
                conn.settimeout(prev_timeout)
            except OSError:
                pass

        def _send_json(self, data: Any, status: int = HTTPStatus.OK) -> None:
            body = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            self._send_json_bytes(body, status=status)

        _STATIC_MIME_OVERRIDES = {
            ".js": "application/javascript",
            ".mjs": "application/javascript",
            ".css": "text/css",
            ".html": "text/html",
            ".htm": "text/html",
            ".json": "application/json",
            ".svg": "image/svg+xml",
            ".png": "image/png",
            ".webp": "image/webp",
            ".ico": "image/x-icon",
        }

        def _send_file(self, base_dir: str, rel_path: str) -> None:
            rel_clean = urllib.parse.unquote(rel_path).lstrip("/")
            if "\x00" in rel_clean:
                self.send_error(HTTPStatus.NOT_FOUND, "Not Found")
                return
            full = os.path.realpath(os.path.join(base_dir, rel_clean))
            base_real = os.path.realpath(base_dir)
            if not (full == base_real or full.startswith(base_real + os.sep)) or not os.path.isfile(full):
                self.send_error(HTTPStatus.NOT_FOUND, "Not Found")
                return
            ext = os.path.splitext(full)[1].lower()
            ctype = self._STATIC_MIME_OVERRIDES.get(ext)
            if not ctype:
                ctype, _ = mimetypes.guess_type(full)
            if not ctype:
                ctype = "application/octet-stream"
            if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
                ctype += "; charset=utf-8"
            with open(full, "rb") as f:
                raw = f.read()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-cache" if base_dir == DASHBOARD_DIR else "public, max-age=3600")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _read_json_body(self, max_bytes: int = 65536) -> dict:
            raw_cl = self.headers.get("Content-Length")
            if raw_cl is None or str(raw_cl).strip() == "":
                return {}
            try:
                length = int(str(raw_cl).strip())
            except (ValueError, TypeError) as exc:
                raise InvalidJsonError("无效的 Content-Length") from exc
            if length < 0:
                raise InvalidJsonError("无效的 Content-Length")
            if length == 0:
                return {}
            if length > max_bytes:
                raise PayloadTooLargeError(f"请求体过大，上限 {max_bytes} 字节")
            try:
                raw = self.rfile.read(length)
            except Exception as exc:
                raise InvalidJsonError("读取请求体失败") from exc
            if len(raw) > max_bytes:
                raise PayloadTooLargeError(f"请求体过大，上限 {max_bytes} 字节")
            if not raw:
                return {}
            try:
                obj = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise InvalidJsonError("请求体不是合法 JSON") from exc
            if not isinstance(obj, dict):
                raise InvalidJsonError("请求体必须为 JSON 对象")
            return obj

        def do_POST(self) -> None:
            if not self._verify_local_request(is_write=True):
                return
            try:
                self._handle_post()
            except PayloadTooLargeError as e:
                self.close_connection = True
                self._send_json({"ok": False, "error": str(e) or "请求体过大"}, HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
                self._graceful_close_after_early_response()
            except InvalidJsonError as e:
                self._send_json({"ok": False, "error": str(e) or "无效的 JSON 请求体"}, HTTPStatus.BAD_REQUEST)
            except (ValueError, TypeError):
                self._send_json({"ok": False, "error": "请求参数格式错误"}, HTTPStatus.BAD_REQUEST)
            except Exception:
                self._send_json({"ok": False, "error": "本地服务处理请求失败"}, HTTPStatus.INTERNAL_SERVER_ERROR)

        def _handle_post(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path not in ("/api/profiles/switch", "/api/profiles/auto_switch"):
                engine.check_profile_revision(rebuild_snapshot=True)
            if parsed.path == "/api/profiles/switch":
                body = self._read_json_body()
                pid = str(body.get("profile_id") or "").strip()
                if not pid:
                    self._send_json({"ok": False, "error": "缺少 profile_id"}, HTTPStatus.BAD_REQUEST)
                    return
                try:
                    sw = profile_store.set_active_profile(pid, base_dir=_base_override())
                except ValueError as exc:
                    self._send_json({"ok": False, "error": str(exc)}, HTTPStatus.BAD_REQUEST)
                    return
                except KeyError as exc:
                    self._send_json({"ok": False, "error": str(exc)}, HTTPStatus.NOT_FOUND)
                    return
                engine.invalidate_profile_caches(rebuild_snapshot=True)
                self._send_json({
                    "ok": True,
                    "switched": bool(sw.get("switched")),
                    "active": profile_store.get_active_profile_info(base_dir=_base_override()),
                    "profiles": profile_store.list_profiles(base_dir=_base_override()),
                })
                return
            if parsed.path == "/api/profiles/auto_switch":
                body = self._read_json_body()
                if "enabled" not in body:
                    self._send_json({"ok": False, "error": "缺少 enabled 参数"}, HTTPStatus.BAD_REQUEST)
                    return
                enabled = bool(body.get("enabled"))
                profile_store.set_auto_switch_on_login(enabled, base_dir=_base_override())
                engine.last_profile_revision = profile_store.get_profile_revision(base_dir=_base_override())
                self._send_json({
                    "ok": True,
                    "active": profile_store.get_active_profile_info(base_dir=_base_override()),
                })
                return
            if parsed.path == "/api/hud-config":
                body = self._read_json_body()
                res = engine.update_hud_config(body)
                self._send_json(res, HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_REQUEST)
                return
            if parsed.path == "/api/refresh":
                res = engine.refresh_all(log_dir=getattr(live_monitor, "log_dir", None))
                self._send_json(res)
                return
            if parsed.path == "/api/scan":
                ld = getattr(live_monitor, "log_dir", None) or engine.log_dir
                dd = engine.docs_dir or (
                    os.path.dirname(ld) if (ld and os.path.basename(ld).lower() == "logs") else None
                )
                res = engine.scan_runs_and_sync_pools(docs_dir=dd, log_dir=ld)
                self._send_json(res)
                return
            if parsed.path == "/api/notes/archive":
                body = self._read_json_body()
                nid = str(body.get("note_id") or "").strip()
                bucket = str(body.get("source") or body.get("bucket") or "auto").strip()
                if not nid:
                    self._send_json({"ok": False, "error": "缺少 note_id"}, HTTPStatus.BAD_REQUEST)
                    return
                res = engine.archive_note(nid, bucket=bucket)
                self._send_json(res, HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_REQUEST)
                return
            if parsed.path == "/api/notes/unarchive":
                body = self._read_json_body()
                nid = str(body.get("note_id") or "").strip()
                if not nid:
                    self._send_json({"ok": False, "error": "缺少 note_id"}, HTTPStatus.BAD_REQUEST)
                    return
                ld = getattr(live_monitor, "log_dir", None) or engine.log_dir
                dd = engine.docs_dir or (
                    os.path.dirname(ld) if (ld and os.path.basename(ld).lower() == "logs") else None
                )
                res = engine.unarchive_note(nid, docs_dir=dd, log_dir=ld)
                self._send_json(res, HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_REQUEST)
                return
            if parsed.path == "/api/notes/clear-visual":
                body = self._read_json_body()
                bucket = str(body.get("bucket") or "all").strip() or "all"
                nid = str(body.get("note_id") or "").strip() or None
                res = engine.clear_visual_notes(bucket=bucket, note_id=nid)
                self._send_json(res, HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_REQUEST)
                return
            if parsed.path == "/api/equips/override":
                body = self._read_json_body()
                cfg_id = body.get("cfg_id")
                if cfg_id is None or not str(cfg_id).strip().isdigit():
                    self._send_json({"ok": False, "error": "缺少有效 cfg_id"}, HTTPStatus.BAD_REQUEST)
                    return
                owned = bool(body.get("owned"))
                level = int(body.get("level") if body.get("level") is not None else 50)
                break_level = int(body.get("break_level") if body.get("break_level") is not None else 4)
                awake_level = int(body.get("awake_level") if body.get("awake_level") is not None else 0)
                res = engine.set_equip_override(
                    cfg_id=int(str(cfg_id).strip()),
                    owned=owned,
                    level=level,
                    break_level=break_level,
                    awake_level=awake_level,
                )
                self._send_json(res, HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_REQUEST)
                return
            if parsed.path == "/api/equips/reset-override":
                body = self._read_json_body()
                cfg_id = body.get("cfg_id")
                if cfg_id is None or not str(cfg_id).strip().isdigit():
                    self._send_json({"ok": False, "error": "缺少有效 cfg_id"}, HTTPStatus.BAD_REQUEST)
                    return
                res = engine.clear_equip_override(cfg_id=int(str(cfg_id).strip()))
                self._send_json(res, HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_REQUEST)
                return
            if parsed.path == "/api/equips/visual-scan":
                body = self._read_json_body(max_bytes=16 * 1024 * 1024)
                img_b64 = str(body.get("image_base64") or body.get("image_b64") or "")
                cap_win = bool(body.get("capture_window") or body.get("capture_live"))
                auth_raw = body.get("authoritative_sweep")
                auth_opt = None if auth_raw is None else bool(auth_raw)
                res = engine.visual_scan_equip(
                    image_base64=img_b64,
                    capture_window=cap_win,
                    authoritative_sweep=auth_opt,
                )
                self._send_json(res, HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_REQUEST)
                return
            if parsed.path == "/api/notes/visual-scan":
                body = self._read_json_body(max_bytes=16 * 1024 * 1024)
                img_b64 = str(body.get("image_b64") or body.get("image_base64") or "")
                cap_live = bool(body.get("capture_live") or body.get("capture_window"))
                view_type = str(body.get("view_type") or "auto").strip() or "auto"
                raw_aid = body.get("cur_main_actor_id")
                cur_aid = int(raw_aid) if (raw_aid is not None and str(raw_aid).strip().isdigit()) else None
                if cur_aid is None and live_monitor is not None and getattr(live_monitor, "tailer", None) is not None:
                    t_aid = getattr(live_monitor.tailer, "cur_main_actor_id", None)
                    if t_aid:
                        cur_aid = int(t_aid)
                auth_raw = body.get("authoritative_sweep")
                auth_opt = None if auth_raw is None else bool(auth_raw)
                res = engine.visual_scan_note(
                    image_b64=img_b64,
                    capture_live=cap_live,
                    view_type=view_type,
                    cur_main_actor_id=cur_aid,
                    authoritative_sweep=auth_opt,
                )
                self._send_json(res, HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_REQUEST)
                return
            if parsed.path == "/api/equips/live-scan/start":
                body = self._read_json_body()
                interval_sec = float(body.get("interval_sec") or 0.45)
                max_dur = float(body.get("max_duration_sec") or 120.0)
                res = engine.start_equip_live_scan(interval_sec=interval_sec, max_duration_sec=max_dur)
                self._send_json(res, HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_REQUEST)
                return
            if parsed.path == "/api/equips/live-scan/stop":
                body = self._read_json_body()
                commit = True if body.get("commit") is None else bool(body.get("commit"))
                res = engine.stop_equip_live_scan(commit=commit)
                self._send_json(res, HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_REQUEST)
                return
            if parsed.path == "/api/notes/live-scan/start":
                body = self._read_json_body()
                view_type = str(body.get("view_type") or "auto").strip() or "auto"
                raw_aid = body.get("cur_main_actor_id")
                cur_aid = int(raw_aid) if (raw_aid is not None and str(raw_aid).strip().isdigit()) else None
                if cur_aid is None and live_monitor is not None and getattr(live_monitor, "tailer", None) is not None:
                    t_aid = getattr(live_monitor.tailer, "cur_main_actor_id", None)
                    if t_aid:
                        cur_aid = int(t_aid)
                raw_mr = body.get("min_rank")
                req_min_rank = None
                if raw_mr is not None and str(raw_mr).strip() != "":
                    try:
                        cand_mr = int(raw_mr)
                        if cand_mr in (5, 6, 7):
                            req_min_rank = cand_mr
                    except Exception:
                        pass
                interval_sec = float(body.get("interval_sec") or 0.045)
                max_dur = float(body.get("max_duration_sec") or 150.0)
                res = engine.start_note_live_scan(
                    view_type=view_type,
                    cur_main_actor_id=cur_aid,
                    min_rank=req_min_rank,
                    interval_sec=interval_sec,
                    max_duration_sec=max_dur,
                )
                self._send_json(res, HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_REQUEST)
                return
            if parsed.path == "/api/notes/live-scan/stop":
                body = self._read_json_body()
                commit = True if body.get("commit") is None else bool(body.get("commit"))
                res = engine.stop_note_live_scan(commit=commit)
                self._send_json(res, HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_REQUEST)
                return
            if parsed.path == "/api/roster/config":
                body = self._read_json_body()
                res = engine.update_roster_config(body)
                self._send_json(res, HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_REQUEST)
                return
            if parsed.path == "/api/roster/backfill":
                res = engine.run_roster_backfill()
                self._send_json(res, HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_REQUEST)
                return
            if parsed.path == "/api/roster/archive":
                body = self._read_json_body()
                res = engine.archive_roster_cards(body)
                self._send_json(res, HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_REQUEST)
                return
            if parsed.path == "/api/roster/restore":
                body = self._read_json_body()
                res = engine.restore_roster_card(body)
                self._send_json(res, HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_REQUEST)
                return
            if parsed.path == "/api/roster/image":
                body = self._read_json_body()
                res = engine.scan_roster_image(body)
                self._send_json(res, HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_REQUEST)
                return
            if parsed.path in ("/api/roster/live-scan/start", "/api/roster/live_scan"):
                body = self._read_json_body()
                action = str(body.get("action") or "start").strip().lower()
                if action == "stop":
                    commit = True if body.get("commit") is None else bool(body.get("commit"))
                    res = engine.stop_roster_live_scan(commit=commit)
                else:
                    raw_ms = body.get("min_score")
                    req_ms = int(raw_ms) if (raw_ms is not None and str(raw_ms).strip().isdigit()) else None
                    res = engine.start_roster_live_scan(
                        cutoff_tier=body.get("cutoff_tier"),
                        min_score=req_ms,
                        interval_sec=float(body.get("interval_sec") or 0.15),
                        max_duration_sec=float(body.get("max_duration_sec") or 150.0),
                    )
                self._send_json(res, HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_REQUEST)
                return
            if parsed.path == "/api/roster/live-scan/stop":
                body = self._read_json_body()
                commit = True if body.get("commit") is None else bool(body.get("commit"))
                res = engine.stop_roster_live_scan(commit=commit)
                self._send_json(res, HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_REQUEST)
                return
            if parsed.path == "/api/cloud-sync/config":
                body = self._read_json_body()
                res = engine.update_cloud_sync_config(body)
                self._send_json(res, HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_REQUEST)
                return
            if parsed.path == "/api/daily/adjust":
                body = self._read_json_body()
                key = str(body.get("key") or "").strip()
                action = str(body.get("action") or "").strip()
                ld = getattr(live_monitor, "log_dir", None) or engine.log_dir
                res = engine.adjust_daily_progress(key=key, action=action, log_dir=ld)
                self._send_json(res, HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_REQUEST)
                return
            if parsed.path == "/api/battles/note":
                body = self._read_json_body()
                bid = str(body.get("battle_id") or "").strip()
                note = str(body.get("note") or "")
                if not bid or "/" in bid or "\\" in bid or ".." in bid:
                    self._send_json({"ok": False, "error": "缺少有效 battle_id"}, HTTPStatus.BAD_REQUEST)
                    return
                res = engine.save_battle_note(bid, note)
                self._send_json(res, HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_REQUEST)
                return
            if parsed.path == "/api/cloud-sync/sync-now":
                ld = getattr(live_monitor, "log_dir", None) or engine.log_dir
                dd = engine.docs_dir or (
                    os.path.dirname(ld) if (ld and os.path.basename(ld).lower() == "logs") else None
                )
                res = engine.trigger_cloud_sync_now(docs_dir=dd)
                self._send_json(res, HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_REQUEST)
                return
            if parsed.path == "/api/card-swap":
                body = self._read_json_body(max_bytes=_CARD_SWAP_MAX_BODY_BYTES)
                try:
                    res = engine.save_card_swap_state(body)
                except (ValueError, TypeError) as exc:
                    self._send_json({"ok": False, "error": str(exc)}, HTTPStatus.BAD_REQUEST)
                    return
                self._send_json(res, HTTPStatus.OK)
                return
            if parsed.path == "/api/feedback":
                body = self._read_json_body(max_bytes=512 * 1024)
                status_code, res = submit_dashboard_feedback(engine, live_monitor, body)
                self._send_json(res, status_code)
                return
            self.send_error(HTTPStatus.NOT_FOUND)

        def do_GET(self) -> None:
            if not self._verify_local_request(is_write=False):
                return
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            qs = urllib.parse.parse_qs(parsed.query)

            try:
                if path == "/api/health":
                    self._send_json({"ok": True})
                    return
                if path == "/api/profiles":
                    engine.check_profile_revision(rebuild_snapshot=True)
                    self._send_json({
                        "ok": True,
                        "active": profile_store.get_active_profile_info(base_dir=_base_override()),
                        "profiles": profile_store.list_profiles(base_dir=_base_override()),
                    })
                    return
                if path.startswith("/api/"):
                    engine.check_profile_revision(rebuild_snapshot=True)
                if path == "/api/overview":
                    self._send_json(engine.get_overview())
                    return
                if path == "/api/daily":
                    ld = getattr(live_monitor, "log_dir", None) or engine.log_dir
                    self._send_json(engine.get_daily_progress(log_dir=ld))
                    return
                if path == "/api/box":
                    self._send_json(engine.get_box())
                    return
                if path.startswith("/api/run/"):
                    run_id = urllib.parse.unquote(path[len("/api/run/"):]).strip("/")
                    detail_bytes = engine.get_run_detail_json_bytes(run_id)
                    if detail_bytes is None:
                        self._send_json({"error": f"未找到对局 {run_id}"}, HTTPStatus.NOT_FOUND)
                    else:
                        self._send_json_bytes(detail_bytes)
                    return
                if path == "/api/planner":
                    cid_str = (qs.get("char_id") or [""])[0]
                    if not cid_str.isdigit():
                        self._send_json({"error": "缺少有效 char_id"}, HTTPStatus.BAD_REQUEST)
                        return
                    mode = (qs.get("mode") or [""])[0]
                    focus = (qs.get("focus") or [""])[0]
                    plan_mode = (qs.get("plan_mode") or [""])[0]
                    has_target_pos = "target_pos" in qs
                    target_pos = (qs.get("target_pos") or [""])[0] if has_target_pos else None
                    sync_pos = (qs.get("sync_pos") or ["0"])[0] in ("1", "true")
                    equip_mode = (qs.get("equip_mode") or [""])[0]
                    borrow_scope = (qs.get("borrow_scope") or ["auto"])[0]
                    equip_tab = (qs.get("equip_tab") or ["owned"])[0]
                    self._send_json(
                        engine.get_planner(
                            int(cid_str),
                            mode=mode,
                            focus_stat=focus,
                            plan_mode=plan_mode,
                            target_pos=target_pos,
                            sync_target_pos=sync_pos,
                            equip_mode=equip_mode,
                            borrow_scope=borrow_scope,
                            equip_tab=equip_tab,
                        )
                    )
                    return
                if path == "/api/compatibility":
                    self._send_json_bytes(engine.get_compatibility_json_bytes())
                    return
                if path == "/api/plans":
                    self._send_json(engine.get_plans())
                    return
                if path == "/api/battles":
                    force_sync = (qs.get("sync") or ["0"])[0] in ("1", "true")
                    self._send_json(engine.get_battles(auto_sync=force_sync))
                    return
                if path.startswith("/api/battles/char/"):
                    cid_str = urllib.parse.unquote(path[len("/api/battles/char/"):]).strip("/")
                    if not cid_str.isdigit():
                        self._send_json({"error": "缺少有效 char_id"}, HTTPStatus.BAD_REQUEST)
                        return
                    self._send_json(engine.get_battle_char_stats(int(cid_str)))
                    return
                if path.startswith("/api/battle/"):
                    bid = urllib.parse.unquote(path[len("/api/battle/"):]).strip("/")
                    detail = engine.get_battle_detail(bid)
                    if detail is None:
                        self._send_json({"error": f"未找到战报 {bid}"}, HTTPStatus.NOT_FOUND)
                    else:
                        self._send_json(detail)
                    return
                if path == "/api/compatibility/note_activation":
                    note_id = (qs.get("note_id") or [""])[0]
                    aid_str = (qs.get("actor_id") or [""])[0]
                    h_str = (qs.get("harmony_star") or ["0"])[0]
                    hs_str = (qs.get("harmony_stars") or [""])[0]
                    aid = int(aid_str) if aid_str.isdigit() else None
                    h_star = int(h_str) if h_str.isdigit() else 0
                    self._send_json(engine.get_note_activation(note_id=note_id, actor_id=aid, harmony_star=h_star, harmony_stars=hs_str))
                    return
                if path == "/api/hud-config":
                    self._send_json(engine.get_hud_config())
                    return
                if path == "/api/live":
                    self._send_json(live_monitor.get_snapshot())
                    return
                if path == "/api/equips/live-scan/status":
                    self._send_json(engine.get_equip_live_scan_status())
                    return
                if path == "/api/notes/live-scan/status":
                    self._send_json(engine.get_note_live_scan_status())
                    return
                if path == "/api/roster":
                    self._send_json(engine.get_roster())
                    return
                if path in ("/api/roster/live-scan/status", "/api/roster/live_scan"):
                    self._send_json(engine.get_roster_live_scan_status())
                    return
                if path == "/api/cloud-sync/status":
                    ld = getattr(live_monitor, "log_dir", None) or engine.log_dir
                    dd = engine.docs_dir or (
                        os.path.dirname(ld) if (ld and os.path.basename(ld).lower() == "logs") else None
                    )
                    self._send_json(engine.get_cloud_sync_status(docs_dir=dd))
                    return
                if path == "/api/card-swap":
                    self._send_json(engine.get_card_swap_state())
                    return
                if path == "/api/feedback/meta":
                    self._send_json(get_feedback_meta(engine, live_monitor))
                    return
                if path == "/api/export-diag":
                    zbytes, fname = build_dashboard_diagnostic_zip_bytes(engine, live_monitor)
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "application/zip")
                    self.send_header("Content-Disposition", f'attachment; filename="{fname}"')
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Content-Length", str(len(zbytes)))
                    self.end_headers()
                    self.wfile.write(zbytes)
                    return

                # 静态头像与器材图标
                if path.startswith("/assets/heads/"):
                    self._send_file(HEADS_DIR, path[len("/assets/heads/"):])
                    return
                if path.startswith("/assets/equips/"):
                    self._send_file(EQUIP_ICONS_DIR, path[len("/assets/equips/"):])
                    return

                # 前端静态文件
                if path in ("/", "/index.html"):
                    self._send_file(DASHBOARD_DIR, "index.html")
                    return
                self._send_file(DASHBOARD_DIR, path)
            except Exception as e:
                self._send_json({"error": str(e)}, HTTPStatus.INTERNAL_SERVER_ERROR)

    return DashboardHandler


def _collect_dashboard_live_summary(
    engine: DashboardEngine,
    live_monitor: Optional[LiveMonitor] = None,
) -> dict[str, Any]:
    """安全提取作战室当前的实时对局概要（供反馈元数据与上下文附带，绝不抛出异常）。"""
    snap: dict[str, Any] = {}
    if live_monitor is not None:
        try:
            raw = live_monitor.get_snapshot()
            if isinstance(raw, dict):
                snap = raw
        except Exception:
            snap = {}

    tailer = getattr(live_monitor, "tailer", None) if live_monitor is not None else None
    tailer_state = getattr(tailer, "state", None) if tailer is not None else None
    if not isinstance(tailer_state, dict):
        tailer_state = {}

    edu = snap.get("edu") if isinstance(snap.get("edu"), dict) else {}
    status = str(snap.get("status") or ("running_edu" if snap.get("active") else "offline"))

    raw_round = tailer_state.get("round")
    if raw_round is None:
        raw_round = snap.get("round")
    if raw_round is None:
        raw_round = edu.get("round")
    round_no = int(raw_round or 0)

    raw_exp_round = edu.get("exp_round")
    if not raw_exp_round:
        raw_exp_round = snap.get("exp_round")
    if not raw_exp_round:
        raw_exp_round = tailer_state.get("exp_round")
    exp_round = int(raw_exp_round or 0)

    strat_val = edu.get("strategy")
    if isinstance(strat_val, dict):
        strategy = str(strat_val.get("name") or strat_val.get("label") or strat_val.get("key") or "")
    elif isinstance(strat_val, str):
        strategy = strat_val.strip()
    else:
        strategy = ""
    if not strategy:
        strategy = str(getattr(live_monitor, "strategy_name", "") or engine.strategy_name or "training_flow")

    return {
        "status": status,
        "round": round_no,
        "exp_round": exp_round,
        "strategy": strategy,
    }


def _find_latest_game_log_path(
    engine: DashboardEngine,
    live_monitor: Optional[LiveMonitor] = None,
) -> str:
    """仅取最新 1 份游戏日志文件路径，严禁扫描整个目录内容。"""
    tailer = getattr(live_monitor, "tailer", None) if live_monitor is not None else None
    tailer_lp = getattr(tailer, "log_path", None) if tailer is not None else None
    if isinstance(tailer_lp, str) and tailer_lp and os.path.isfile(tailer_lp):
        return tailer_lp

    log_dir_use = (getattr(live_monitor, "log_dir", None) if live_monitor is not None else None) or engine.log_dir or ""
    if log_dir_use and os.path.isdir(log_dir_use):
        log_files = sorted(glob.glob(os.path.join(log_dir_use, "*.txt")), key=_log_mtime_ns_key, reverse=True)
        if log_files:
            return log_files[0]
    return ""


def get_feedback_meta(
    engine: DashboardEngine,
    live_monitor: Optional[LiveMonitor] = None,
) -> dict[str, Any]:
    """返回作战室反馈弹窗初始化所需的元数据、本地记忆与当前状态概要。"""
    import issue_reporter as ir

    meta = ir.load_app_meta()
    worker_url = str(meta.get("feedback_worker_url") or "").strip()
    worker_enabled = bool(worker_url.startswith(("https://", "http://")))
    discord_default = str(getattr(ir, "DISCORD_INVITE_URL_DEFAULT", "https://discord.gg/h7N4PQKfF8"))
    discord_url = str(meta.get("discord_url") or discord_default).strip() or discord_default

    prefs: dict[str, Any] = {}
    if hasattr(ir, "load_feedback_prefs"):
        try:
            loaded = ir.load_feedback_prefs()
            if isinstance(loaded, dict):
                prefs = loaded
        except Exception:
            prefs = {}

    raw_cats = getattr(ir, "MANUAL_FEEDBACK_CATEGORIES", ())
    categories: list[dict[str, Any]] = []
    if isinstance(raw_cats, (list, tuple)):
        for item in raw_cats:
            if not isinstance(item, dict):
                continue
            entry = dict(item)
            if isinstance(entry.get("gh_labels"), tuple):
                entry["gh_labels"] = list(entry["gh_labels"])
            categories.append(entry)

    return {
        "ok": True,
        "version": str(meta.get("version") or "unknown"),
        "worker_enabled": worker_enabled,
        "github_repo": str(meta.get("github_repo") or ""),
        "discord_url": discord_url,
        "saved_reporter_note": str(prefs.get("feedback_reporter_note") or ""),
        "submit_count": int(prefs.get("feedback_submit_count") or 0),
        "categories": categories,
        "live_summary": _collect_dashboard_live_summary(engine, live_monitor),
    }


def submit_dashboard_feedback(
    engine: DashboardEngine,
    live_monitor: Optional[LiveMonitor],
    body: dict[str, Any],
) -> tuple[int, dict[str, Any]]:
    """处理本地作战室网页端免登直投反馈，采集脱敏上下文、二次守卫压缩截图并记入本地提交计数。"""
    import base64
    import issue_reporter as ir

    if not isinstance(body, dict):
        return int(HTTPStatus.BAD_REQUEST), {"ok": False, "error": "请求体必须为 JSON 对象"}

    category = str(body.get("category") or "new_season").strip() or "new_season"
    title = str(body.get("title") or "").strip()
    description = str(body.get("description") or "").strip()
    reporter_note = str(body.get("reporter_note") or "").strip()
    include_diag = True if body.get("include_diag") is None else bool(body.get("include_diag"))
    raw_view = str(body.get("dashboard_view") or "overview").strip()
    dashboard_view = re.sub(r"[^a-zA-Z0-9_\-:]", "", raw_view)[:32] or "overview"
    raw_shot_b64 = str(body.get("screenshot_b64") or "").strip()

    if not title and not description:
        return int(HTTPStatus.BAD_REQUEST), {"ok": False, "error": "请至少写一句想反馈的内容"}

    effective_title = title
    if not effective_title:
        effective_title = ir.derive_title_from_description(description, category_key=category)

    meta = ir.load_app_meta()
    worker_url = str(meta.get("feedback_worker_url") or "").strip()
    app_key = str(meta.get("feedback_app_key") or "").strip()
    github_repo = str(meta.get("github_repo") or "").strip()

    live_summary = _collect_dashboard_live_summary(engine, live_monitor)
    tailer = getattr(live_monitor, "tailer", None) if live_monitor is not None else None
    tailer_state = getattr(tailer, "state", None) if tailer is not None else None
    if not isinstance(tailer_state, dict):
        tailer_state = None

    hud_cfg: dict[str, Any] = {}
    try:
        loaded_cfg = engine.get_hud_config()
        if isinstance(loaded_cfg, dict):
            hud_cfg = loaded_cfg
    except Exception:
        hud_cfg = {}
    focus_cfg = hud_cfg.get("focus") if isinstance(hud_cfg.get("focus"), dict) else {}

    runs: list[dict[str, Any]] = []
    try:
        runs = engine._get_runs_enriched()
    except Exception:
        runs = []
    best_rank = max((int(r.get("final_rank") or 0) for r in runs), default=0)
    latest_run = runs[-1] if runs else None

    diag_info = ir.collect_diagnostic_info(
        {
            "active_view_mode": f"dashboard:{dashboard_view}",
            "hud_mode": "dashboard_web",
            "strategy": live_summary.get("strategy") or engine.strategy_name or "training_flow",
            "focus_stat": focus_cfg.get("stat"),
            "focus_bonus": focus_cfg.get("bonus"),
            "round": int(live_summary.get("round") or 0),
            "exp_round": int(live_summary.get("exp_round") or 0),
            "round_type": int((tailer_state or {}).get("round_type") or 1),
        }
    )

    state_snapshot: Optional[dict[str, Any]] = None
    scan_diag: Optional[dict[str, Any]] = None
    log_path = ""
    log_dir_use = ""
    if include_diag:
        dash_ctx = {
            "dashboard_view": dashboard_view,
            "live_status": str(live_summary.get("status") or "offline"),
            "runs_count": len(runs),
            "best_rank": best_rank,
            "latest_run_main": str(latest_run.get("main_name") or "") if latest_run else "",
            "latest_run_rank": int(latest_run.get("final_rank") or 0) if latest_run else 0,
        }
        crowd_status = None
        try:
            import crowd_dict as _cd_mod

            crowd_status = _cd_mod.get_overlay_status()
        except Exception:
            crowd_status = None
        if tailer_state:
            tailer_cmds = getattr(tailer, "last_train_cmds", None) if tailer is not None else None
            snap_extra: dict[str, Any] = {"dashboard_context": dash_ctx}
            if tailer_cmds:
                snap_extra["last_train_cmds"] = list(tailer_cmds)
            if isinstance(crowd_status, dict) and crowd_status:
                snap_extra["crowd_dict_overlay"] = crowd_status
            state_snapshot = ir.build_state_snapshot(tailer_state, extra=snap_extra)
        else:
            state_snapshot = ir.sanitize_recursive({"dashboard_context": dash_ctx})
        log_path = _find_latest_game_log_path(engine, live_monitor)
        log_dir_use = (
            str(getattr(live_monitor, "log_dir", None) or "")
            or str(engine.log_dir or "")
            or (os.path.dirname(log_path) if log_path else "")
        )
        if category != "feature":
            try:
                scan_diag = ir.build_scan_and_pool_diagnostic(
                    log_dir=log_dir_use,
                    hud_config=hud_cfg,
                    crowd_dict_status=crowd_status,
                )
            except Exception:
                scan_diag = None

    shot_b64 = ""
    shot_mime = ""
    if raw_shot_b64:
        b64_clean = raw_shot_b64
        if b64_clean.lower().startswith("data:") and "," in b64_clean:
            b64_clean = b64_clean.split(",", 1)[1].strip()
        try:
            raw_img_bytes = base64.b64decode(b64_clean)
        except Exception:
            raw_img_bytes = b""
        if raw_img_bytes:
            try:
                enc_b64, enc_mime, _ = ir.encode_screenshot_for_upload(raw_img_bytes)
                if enc_b64:
                    shot_b64 = enc_b64
                    shot_mime = enc_mime or "image/jpeg"
            except Exception:
                shot_b64 = ""
                shot_mime = ""

    try:
        ok, worker_res = ir.submit_feedback_via_worker(
            worker_url,
            category,
            effective_title,
            description,
            diag_info=diag_info,
            include_diag=include_diag,
            state_snapshot=state_snapshot,
            log_path=log_path,
            reporter_note=reporter_note,
            app_key=app_key,
            screenshot_b64=shot_b64,
            screenshot_mime=shot_mime,
            source="dashboard",
            scan_diag=scan_diag,
            hud_config=(hud_cfg if include_diag else None),
            log_dir=log_dir_use,
        )
    except Exception as exc:
        ok = False
        worker_res = {"error": f"提交反馈失败: {ir.sanitize_text(str(exc))}"}

    if ok and isinstance(worker_res, dict):
        is_dedup = bool(worker_res.get("deduplicated", False))
        submit_count = 0
        try:
            if is_dedup:
                prefs = ir.load_feedback_prefs() if hasattr(ir, "load_feedback_prefs") else {}
                submit_count = int((prefs or {}).get("feedback_submit_count") or 0)
            else:
                submit_count = int(ir.record_feedback_submission(reporter_note) or 0)
        except Exception:
            submit_count = 0
        out: dict[str, Any] = {
            "ok": True,
            "issue_number": worker_res.get("issue_number"),
            "issue_url": str(worker_res.get("issue_url") or ""),
            "deduplicated": is_dedup,
            "submit_count": submit_count,
        }
        if worker_res.get("image_url"):
            out["image_url"] = str(worker_res["image_url"])
        if worker_res.get("image_skipped_reason"):
            out["image_skipped_reason"] = str(worker_res["image_skipped_reason"])
        return int(HTTPStatus.OK), out

    err_msg = str((worker_res or {}).get("error") or "反馈提交失败，请稍后重试")
    err_out: dict[str, Any] = {"ok": False, "error": err_msg}
    if github_repo:
        try:
            body_md = ir.build_issue_markdown(
                category,
                effective_title,
                description,
                diag_info=diag_info,
                include_diag=include_diag,
                reporter_note=reporter_note,
            )
            gh_url, _ = ir.build_github_issue_url(github_repo, category, effective_title, body_md)
            if gh_url:
                err_out["fallback_github_url"] = gh_url
        except Exception:
            pass
    return int(HTTPStatus.BAD_GATEWAY), err_out


def build_dashboard_diagnostic_zip_bytes(
    engine: DashboardEngine,
    live_monitor: Optional[LiveMonitor] = None,
) -> tuple[bytes, str]:
    """构建作战室脱敏诊断 zip 包（供 /api/export-diag 下载，专门排查战绩/评分/日志解析异常）。"""
    import issue_reporter as ir

    ts = time.strftime("%Y%m%d_%H%M%S")
    fname = f"hoopcoach_dashboard_diag_{ts}.zip"
    buf = io.BytesIO()
    diag_env = ir.collect_diagnostic_info({"active_view_mode": "dashboard"})
    runs = engine._get_runs_enriched()
    hud_cfg: dict[str, Any] = {}
    try:
        loaded_cfg = engine.get_hud_config()
        if isinstance(loaded_cfg, dict):
            hud_cfg = loaded_cfg
    except Exception:
        hud_cfg = {}

    log_dir_use = getattr(live_monitor, "log_dir", None) or engine.log_dir or ""
    if not log_dir_use:
        try:
            _, log_dir_use = platform_compat.resolve_game_dirs(interactive_on_missing=False)
        except Exception:
            log_dir_use = ""

    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("diagnostic_env.json", json.dumps(diag_env, indent=2, ensure_ascii=False) + "\n")
        if hud_cfg:
            zf.writestr(
                "hud_config_sanitized.json",
                json.dumps(ir.sanitize_hud_config(hud_cfg, include_positions=True), indent=2, ensure_ascii=False) + "\n",
            )
        try:
            crowd_status = None
            try:
                import crowd_dict as _cd_mod

                crowd_status = _cd_mod.get_overlay_status()
            except Exception:
                crowd_status = None
            scan_diag = ir.build_scan_and_pool_diagnostic(
                log_dir=log_dir_use,
                hud_config=hud_cfg,
                crowd_dict_status=crowd_status,
            )
            if scan_diag:
                zf.writestr(
                    "scan_and_pool_diag.json",
                    json.dumps(scan_diag, indent=2, ensure_ascii=False) + "\n",
                )
        except Exception:
            pass
        # 脱敏战绩摘要表（不含个人路径）
        safe_runs = ir.sanitize_recursive(runs)
        zf.writestr("detailed_runs_sanitized.json", json.dumps(safe_runs, indent=2, ensure_ascii=False) + "\n")

        manifest_fp = os.path.join(_get_runs_dir(), "archive_manifest.json")
        if os.path.isfile(manifest_fp):
            try:
                with open(manifest_fp, "r", encoding="utf-8") as mf:
                    m_txt = ir.sanitize_text(mf.read())
                zf.writestr("archive_manifest_sanitized.json", m_txt)
            except Exception:
                pass

        # 附带最高分 2 局 + 最新 2 局的精简归档，方便定位榜单异常局
        pick_ids: list[str] = []
        for r in sorted(runs, key=lambda x: x.get("final_rank", 0), reverse=True)[:2]:
            rid = r.get("run_id")
            if rid and rid not in pick_ids:
                pick_ids.append(rid)
        for r in sorted(runs, key=lambda x: x.get("seq_no", 0), reverse=True)[:2]:
            rid = r.get("run_id")
            if rid and rid not in pick_ids:
                pick_ids.append(rid)
        for rid in pick_ids:
            detail = engine.get_run_detail(rid)
            if detail:
                zf.writestr(
                    f"sample_archives/{rid}.json",
                    json.dumps(ir.sanitize_recursive(detail), indent=2, ensure_ascii=False) + "\n",
                )

        # 提取最新 2 份日志中所有 new_rank 周围协议上下文（快速核对是否混入非育成协议）
        if log_dir_use and os.path.isdir(log_dir_use):
            log_files = sorted(glob.glob(os.path.join(log_dir_use, "*.txt")), key=_log_mtime_ns_key, reverse=True)[:2]
            rank_snips: list[str] = []
            for lp in log_files:
                bn = os.path.basename(lp)
                try:
                    with open(lp, "r", encoding="utf-8", errors="ignore") as f:
                        lines = f.readlines()
                    for idx_l, ln in enumerate(lines):
                        if "new_rank" in ln or "education.sc_education_result" in ln:
                            ctx = "".join(lines[max(0, idx_l - 2) : min(len(lines), idx_l + 3)])
                            rank_snips.append(f"[{bn}:{idx_l + 1}]\n{ir.sanitize_text(ctx.strip())}\n")
                            if len(rank_snips) >= 40:
                                break
                except Exception:
                    continue
            if rank_snips:
                zf.writestr("recent_rank_protocols_sanitized.txt", "\n---\n".join(rank_snips) + "\n")

            if log_files:
                compact = ir.extract_compact_run_log(log_files[0], max_chars=24000, category_key="recognition")
                if compact:
                    zf.writestr("latest_run_compact_log.txt", compact)

        err_txt = ir.read_sanitized_runtime_error_log(max_chars=8000)
        if err_txt:
            zf.writestr("runtime_error_sanitized.log", err_txt)

    return buf.getvalue(), fname


_LIVE_WARMUP_DELAY_SEC = 0.8
_STARTUP_SYNC_DELAY_SEC = 3.0


class DashboardHTTPServer(ThreadingHTTPServer):
    """带扩展监听队列与停服可取消延迟后台任务调度的本地作战室 HTTP 服务。"""

    request_queue_size = 64
    daemon_threads = True
    # Windows 下 SO_REUSEADDR 允许重复绑定已被监听的端口，会导致 8765..8784 避让失效；仅非 Windows 开启
    allow_reuse_address = (sys.platform != "win32")

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self._bg_timer_lock = threading.Lock()
        self._bg_timers: list[threading.Timer] = []
        self._closing_event = threading.Event()
        super().__init__(*args, **kwargs)

    def schedule_deferred_task(self, delay_sec: float, fn: Any) -> Optional[threading.Timer]:
        if self._closing_event.is_set():
            return None
        delay = max(0.0, float(delay_sec))

        def _runner() -> None:
            if self._closing_event.is_set():
                return
            try:
                fn()
            except Exception:
                pass

        tmr = threading.Timer(delay, _runner)
        tmr.daemon = True
        with self._bg_timer_lock:
            if self._closing_event.is_set():
                return None
            self._bg_timers.append(tmr)
        tmr.start()
        return tmr

    def cancel_deferred_tasks(self) -> None:
        self._closing_event.set()
        with self._bg_timer_lock:
            timers = list(self._bg_timers)
            self._bg_timers.clear()
        for tmr in timers:
            try:
                tmr.cancel()
            except Exception:
                pass

    def server_close(self) -> None:
        self.cancel_deferred_tasks()
        super().server_close()


def start_background_server(
    host: str = "127.0.0.1",
    port: int = 8765,
    log_dir: Optional[str] = None,
    docs_dir: Optional[str] = None,
) -> tuple[ThreadingHTTPServer, str, DashboardEngine, LiveMonitor]:
    """供桌面控制台内嵌拉起本地作战室服务，自动尝试空闲端口。"""
    engine = DashboardEngine()
    engine.set_game_dirs(docs_dir=docs_dir, log_dir=log_dir)
    live_monitor = LiveMonitor(engine)
    if log_dir:
        live_monitor.set_log_dir(log_dir)

    server = None
    actual_port = port
    for candidate_port in range(port, port + 20):
        try:
            server = DashboardHTTPServer((host, candidate_port), make_handler(engine, live_monitor))
            actual_port = int(server.server_address[1])
            break
        except OSError:
            continue
    if server is None:
        server = DashboardHTTPServer((host, 0), make_handler(engine, live_monitor))
        actual_port = int(server.server_address[1])

    def _serve_loop() -> None:
        try:
            server.serve_forever()
        except Exception as e:
            server._serve_error = e

    server._serve_error = None
    serve_thread = threading.Thread(target=_serve_loop, daemon=True, name="dashboard-http")
    server._serve_thread = serve_thread
    serve_thread.start()
    live_monitor.start_auto_sync_watcher()

    # 错峰预热与后台同步：把首秒 GIL 完整让给浏览器静态资源与首屏 API，停服时自动取消尚未触发的定时器
    def _warm_live() -> None:
        if live_monitor._stop_event.is_set():
            return
        live_monitor.get_snapshot()

    server.schedule_deferred_task(_LIVE_WARMUP_DELAY_SEC, _warm_live)

    has_log_dir = bool(log_dir and os.path.isdir(log_dir))
    has_docs_dir = bool(docs_dir and os.path.isdir(docs_dir))
    if has_log_dir or has_docs_dir:
        def _auto_upgrade_stale_runs() -> None:
            if live_monitor._stop_event.is_set():
                return
            try:
                if has_log_dir:
                    # sync_runs_incremental 内部已串联 sync_local_pools 与 snapshot 刷新
                    engine.sync_runs_incremental(docs_dir=docs_dir, log_dir=log_dir, async_snapshot=False)
                else:
                    engine.sync_local_pools(docs_dir=docs_dir, log_dir=log_dir)
                    try:
                        export_static_snapshot(engine)
                    except Exception:
                        pass
                engine.sync_battles_incremental(docs_dir=docs_dir, log_dir=log_dir)
            except Exception:
                pass
        server.schedule_deferred_task(_STARTUP_SYNC_DELAY_SEC, _auto_upgrade_stale_runs)

    return server, f"http://{host}:{actual_port}", engine, live_monitor


def main() -> None:
    parser = argparse.ArgumentParser(description="LQSNCoach 私人作战室本地服务")
    parser.add_argument("--host", default="127.0.0.1", help="监听地址（默认 127.0.0.1，仅本机访问）")
    parser.add_argument("--port", type=int, default=8765, help="监听端口（默认 8765）")
    parser.add_argument("--open", action="store_true", help="启动后自动打开默认浏览器")
    parser.add_argument("--export-static", action="store_true", help="仅导出离线快照 dashboard/data/snapshot.js 后退出")
    args = parser.parse_args()

    engine = DashboardEngine()
    d_dir, l_dir = "", ""
    try:
        d_dir, l_dir = platform_compat.resolve_game_dirs(interactive_on_missing=False)
        engine.set_game_dirs(docs_dir=d_dir, log_dir=l_dir)
    except Exception:
        pass

    has_log_dir = bool(l_dir and os.path.isdir(l_dir))
    has_docs_dir = bool(d_dir and os.path.isdir(d_dir))

    if args.export_static:
        if has_docs_dir or has_log_dir:
            try:
                engine.sync_local_pools(docs_dir=d_dir, log_dir=l_dir)
            except Exception:
                pass
        snap_path = export_static_snapshot(engine)
        print(f"✅ 已导出离线快照：{snap_path}", flush=True)
        return

    live_monitor = LiveMonitor(engine)
    if l_dir:
        live_monitor.set_log_dir(l_dir)

    server = DashboardHTTPServer((args.host, args.port), make_handler(engine, live_monitor))
    url = f"http://{args.host}:{args.port}"
    print(f"🏀 LQSNCoach 私人作战室已启动：{url}", flush=True)
    print("   已开启育成/战斗完赛自动增量同步（事件驱动，按 Ctrl+C 停止服务）。", flush=True)

    # 端口就绪后错峰后台预热实时日志 tailer 与启动增量同步（把首秒 GIL 完整让给浏览器首屏加载）
    live_monitor.start_auto_sync_watcher()

    def _warm_live() -> None:
        if live_monitor._stop_event.is_set():
            return
        live_monitor.get_snapshot()

    server.schedule_deferred_task(_LIVE_WARMUP_DELAY_SEC, _warm_live)

    def _startup_sync() -> None:
        if live_monitor._stop_event.is_set():
            return
        try:
            if has_log_dir:
                engine.sync_runs_incremental(docs_dir=d_dir, log_dir=l_dir, async_snapshot=True)
                engine.sync_battles_incremental(docs_dir=d_dir, log_dir=l_dir)
            elif has_docs_dir:
                engine.sync_local_pools(docs_dir=d_dir, log_dir=l_dir)
                engine.sync_battles_incremental(docs_dir=d_dir, log_dir=l_dir)
                export_static_snapshot(engine)
            else:
                export_static_snapshot(engine)
        except Exception:
            pass
    server.schedule_deferred_task(_STARTUP_SYNC_DELAY_SEC, _startup_sync)

    if args.open:
        threading.Timer(0.4, lambda: webbrowser.open(url)).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止私人作战室服务。")
    finally:
        live_monitor.close()
        server.server_close()


if __name__ == "__main__":
    main()
