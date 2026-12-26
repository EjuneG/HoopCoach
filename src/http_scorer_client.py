"""
本机只读 HTTP 评分客户端（L3 `kind: "http_scorer"` · `weekday` v1）。

设计硬边界：
1. 默认零开销：非 `http_scorer` 策略绝不创建后台线程、不发任何请求；仅在首次有效提交时惰性启动单 daemon worker。
2. 仅允许本机回环：严格校验 scheme == "http" 且 host 仅限 `127.0.0.1` / `localhost`（禁止外网、禁止 userinfo、绕过系统代理）。
3. 纯标准库零依赖：仅使用 `rt1_allowed_stdlib` 白名单模块（严禁导入 `ipaddress` 等非白名单库）。
4. 只发脱敏快照、只收动作相对分/名次/短标签用于展示，绝不覆写官方 `item["score"]`，绝不执行任何游戏操作。
5. 未知字段严格传 `null`（绝不伪造 `0`）；超时、断连、非有限浮点、缺/重 `idx`、`version != 1`、`status != "ok"` 或过期 `request_id` 一律静默丢弃并回退官方 EV。
"""

import json
import math
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Optional

HTTP_SCORER_PROTOCOL_VERSION = 1
HTTP_SCORER_DEFAULT_TIMEOUT_MS = 150
HTTP_SCORER_MIN_TIMEOUT_MS = 50
HTTP_SCORER_MAX_TIMEOUT_MS = 1000
HTTP_SCORER_ALLOWED_HOSTS: tuple[str, ...] = ("127.0.0.1", "localhost")
HTTP_SCORER_SUPPORTED_NODES: tuple[str, ...] = ("weekday",)
HTTP_SCORER_KNOWN_NODES: tuple[str, ...] = ("weekday", "store", "weekend", "event")
HTTP_SCORER_BACKOFF_SCHEDULE_S: tuple[float, ...] = (2.0, 5.0, 10.0)
HTTP_SCORER_MAX_RESPONSE_BYTES = 256 * 1024
HTTP_SCORER_MAX_TOKEN_LEN = 256

BLIZZARD_LAMP_CFG_ID = 11010
_STAT_KEYS: tuple[int, ...] = (101, 102, 103, 104, 105, 106)
_MAT_KEYS: tuple[int, ...] = (21, 22, 23)
_TRAIN_IDXS: tuple[int, ...] = (1, 2, 3, 4, 5, 6)
_ALL_ACTION_IDXS: frozenset[int] = frozenset((0, 1, 2, 3, 4, 5, 6))
_MAX_VALID_CFG_ID = 999999


def _is_strict_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


def _is_finite_number(val: Any) -> bool:
    if isinstance(val, bool):
        return False
    if not isinstance(val, (int, float)):
        return False
    return math.isfinite(float(val))


def _dict_get_int_or_str(mapping: Any, key: int, default: Any = None) -> Any:
    if not isinstance(mapping, dict):
        return default
    if key in mapping:
        return mapping[key]
    sk = str(key)
    if sk in mapping:
        return mapping[sk]
    return default


def _to_valid_cfg_id(val: Any) -> Optional[int]:
    """仅接受合法配置 ID（1..999999），严格屏蔽 64 位实例 `card_id` 泄漏。"""
    if isinstance(val, bool) or val is None:
        return None
    try:
        iv = int(val)
    except (TypeError, ValueError):
        return None
    if 1 <= iv <= _MAX_VALID_CFG_ID:
        return iv
    return None


def _resolve_ps_max(state: dict) -> int:
    try:
        raw_cap = int((state or {}).get("ps_max", 130) or 130)
    except (TypeError, ValueError):
        raw_cap = 130
    return max(130, raw_cap)


def validate_http_scorer_config(cfg: object) -> tuple[Optional[dict], list[str]]:
    """
    校验自定义策略中的 `http_scorer` 配置段。

    返回值约定：
    - 校验通过：`(clean_cfg, warnings)`（`clean_cfg` 为清洗后的字典，`warnings` 为非致命提示列表）；
    - 校验失败：`(None, errors)`（`errors` 为拒载原因列表，非空）。
    """
    if not isinstance(cfg, dict):
        return None, ["http_scorer 必须为 JSON 对象"]

    warnings: list[str] = []

    raw_ep = cfg.get("endpoint")
    if not isinstance(raw_ep, str) or not raw_ep.strip():
        return None, ["http_scorer.endpoint 不能为空"]
    ep = raw_ep.strip()
    if any(ch.isspace() or ord(ch) < 32 for ch in ep):
        return None, ["http_scorer.endpoint 不能包含空白或控制字符"]

    try:
        parsed = urllib.parse.urlsplit(ep)
    except Exception:
        return None, ["http_scorer.endpoint URL 格式非法"]

    scheme = (parsed.scheme or "").lower()
    if scheme != "http":
        return None, [f"http_scorer.endpoint 仅允许 http 回环协议（收到 {parsed.scheme or '<空>'!r}）"]

    if parsed.username is not None or parsed.password is not None:
        return None, ["http_scorer.endpoint 禁止携带用户名/密码凭据段"]

    host = (parsed.hostname or "").strip().lower()
    if host not in HTTP_SCORER_ALLOWED_HOSTS:
        return None, [f"http_scorer.endpoint 仅允许本机回环地址 127.0.0.1 或 localhost（收到 {host or '<空>'!r}）"]

    try:
        port = parsed.port
    except ValueError:
        return None, ["http_scorer.endpoint 端口号非法"]
    if port is not None and not (1 <= port <= 65535):
        return None, [f"http_scorer.endpoint 端口 {port} 超出有效范围 [1, 65535]"]

    if parsed.fragment:
        return None, ["http_scorer.endpoint 不允许包含片段标识 (#...)"]

    # 校验 timeout_ms
    raw_timeout = cfg.get("timeout_ms", HTTP_SCORER_DEFAULT_TIMEOUT_MS)
    if not _is_finite_number(raw_timeout):
        return None, ["http_scorer.timeout_ms 必须为有限数字"]
    timeout_f = float(raw_timeout)
    if timeout_f < HTTP_SCORER_MIN_TIMEOUT_MS or timeout_f > HTTP_SCORER_MAX_TIMEOUT_MS:
        return None, [
            f"http_scorer.timeout_ms={raw_timeout} 超出允许范围 [{HTTP_SCORER_MIN_TIMEOUT_MS}, {HTTP_SCORER_MAX_TIMEOUT_MS}]"
        ]
    timeout_ms = int(round(timeout_f))

    # 校验 enabled_nodes
    raw_nodes = cfg.get("enabled_nodes", list(HTTP_SCORER_SUPPORTED_NODES))
    if not isinstance(raw_nodes, (list, tuple)) or len(raw_nodes) == 0:
        return None, ["http_scorer.enabled_nodes 必须为非空字符串数组（首期支持 [\"weekday\"]）"]
    clean_nodes: list[str] = []
    seen_nodes: set[str] = set()
    for item in raw_nodes:
        if not isinstance(item, str) or not item.strip():
            return None, ["http_scorer.enabled_nodes 元素必须为非空字符串"]
        tok = item.strip().lower()
        if tok not in HTTP_SCORER_KNOWN_NODES:
            warnings.append(f"http_scorer.enabled_nodes 包含未识别节点 {tok!r}，已忽略")
            continue
        if tok not in seen_nodes:
            seen_nodes.add(tok)
            clean_nodes.append(tok)
    if not clean_nodes:
        return None, ["http_scorer.enabled_nodes 未包含任何有效节点（当前支持 weekday）"]
    if "weekday" not in clean_nodes:
        warnings.append("http_scorer 首期仅支持 weekday 节点，当前 enabled_nodes 暂不会触发外部评分")

    # 校验可选 auth_token
    raw_token = cfg.get("auth_token", "")
    if raw_token is None:
        token = ""
    elif isinstance(raw_token, str):
        if "\r" in raw_token or "\n" in raw_token:
            return None, ["http_scorer.auth_token 禁止包含换行符"]
        token = raw_token.strip()
        if len(token) > HTTP_SCORER_MAX_TOKEN_LEN:
            return None, [f"http_scorer.auth_token 长度不能超过 {HTTP_SCORER_MAX_TOKEN_LEN}"]
    else:
        return None, ["http_scorer.auth_token 必须为字符串"]

    known_cfg_keys = {"endpoint", "timeout_ms", "enabled_nodes", "auth_token"}
    for k in cfg.keys():
        ks = str(k)
        if ks in known_cfg_keys:
            continue
        if not (ks.startswith("_") or ks.endswith("_notes") or ks in ("note", "notes", "comment", "comments")):
            warnings.append(f"http_scorer.{ks} 为未识别键，已忽略")

    clean_cfg = {
        "endpoint": ep,
        "timeout_ms": timeout_ms,
        "enabled_nodes": clean_nodes,
        "auth_token": token,
    }
    return clean_cfg, warnings


def get_http_scorer_config(strategy: Optional[dict]) -> Optional[dict]:
    """从已加载的策略字典中安全提取 `_http_scorer` 配置段（非 http_scorer 策略返回 None）。"""
    if not isinstance(strategy, dict):
        return None
    cfg = strategy.get("_http_scorer")
    if not isinstance(cfg, dict) or not cfg.get("endpoint"):
        return None
    return cfg


def is_http_scorer_strategy(strategy: Optional[dict], node: str = "weekday") -> bool:
    """判断当前策略是否激活了指定节点的本机 HTTP 评分器（O(1)，无副作用）。"""
    cfg = get_http_scorer_config(strategy)
    if cfg is None:
        return False
    nodes = cfg.get("enabled_nodes") or ()
    return str(node or "").strip().lower() in nodes


def get_safe_http_scorer_diag(strategy_or_cfg: object) -> Optional[dict]:
    """
    提取可安全写入反馈诊断包的本机评分器元信息。
    严禁透传 `auth_token` 或完整 URL（仅保留脱敏端口、启用节点、超时与是否配置令牌布尔值）。
    """
    cfg: Optional[dict] = None
    if isinstance(strategy_or_cfg, dict):
        if isinstance(strategy_or_cfg.get("_http_scorer"), dict):
            cfg = strategy_or_cfg["_http_scorer"]
        elif "endpoint" in strategy_or_cfg:
            cfg = strategy_or_cfg
    if not cfg:
        return None

    port: Optional[int] = None
    try:
        parsed = urllib.parse.urlsplit(str(cfg.get("endpoint") or ""))
        port = parsed.port
    except Exception:
        port = None

    nodes = [str(x) for x in (cfg.get("enabled_nodes") or ()) if isinstance(x, str)]
    try:
        t_ms = int(cfg.get("timeout_ms", HTTP_SCORER_DEFAULT_TIMEOUT_MS))
    except (TypeError, ValueError):
        t_ms = HTTP_SCORER_DEFAULT_TIMEOUT_MS
    return {
        "is_http_scorer": True,
        "http_scorer_nodes": nodes,
        "http_scorer_port": port,
        "http_scorer_timeout_ms": t_ms,
        "http_scorer_has_token": bool(str(cfg.get("auth_token") or "").strip()),
    }


def _extract_state_equip_ids(state: dict) -> list[int]:
    """提取本局开局器材配置 ID 列表（仅由 supactor_card_to_cfg 等配置表映射，严禁泄漏 64 位 card_id）。"""
    seen: set[int] = set()
    c2c = state.get("supactor_card_to_cfg")
    if isinstance(c2c, dict) and c2c:
        for v in c2c.values():
            cid = _to_valid_cfg_id(v)
            if cid is not None:
                seen.add(cid)
    if not seen:
        raw_eq = state.get("equip_ids")
        if isinstance(raw_eq, (list, tuple, set)):
            for v in raw_eq:
                cid = _to_valid_cfg_id(v)
                if cid is not None:
                    seen.add(cid)
    if not seen:
        s_tram = state.get("supactor_trammel")
        if isinstance(s_tram, dict):
            for k in s_tram.keys():
                cid = _to_valid_cfg_id(k)
                if cid is not None and cid >= 1000:
                    seen.add(cid)
    return sorted(seen)


def _extract_cmd_equip_ids(cmd: dict, state: dict) -> list[int]:
    """将单训 `sup_cards` 经 `supactor_card_to_cfg` 映射为去重配置 ID 列表，严格剥离 64 位 `card_id`。"""
    c2c = state.get("supactor_card_to_cfg")
    c2c_map = c2c if isinstance(c2c, dict) else {}
    out: list[int] = []
    seen: set[int] = set()

    sup_cards = cmd.get("sup_cards")
    if isinstance(sup_cards, (list, tuple)):
        for entry in sup_cards:
            raw_cid = entry.get("card_id") if isinstance(entry, dict) else entry
            if raw_cid is None or isinstance(raw_cid, bool):
                continue
            mapped = None
            if raw_cid in c2c_map:
                mapped = c2c_map[raw_cid]
            else:
                try:
                    int_cid = int(raw_cid)
                except (TypeError, ValueError):
                    int_cid = None
                if int_cid is not None and int_cid in c2c_map:
                    mapped = c2c_map[int_cid]
                elif str(raw_cid) in c2c_map:
                    mapped = c2c_map[str(raw_cid)]
            cfg_id = _to_valid_cfg_id(mapped)
            if cfg_id is not None and cfg_id not in seen:
                seen.add(cfg_id)
                out.append(cfg_id)
        return out

    # 兼容构造快照中直接给出脱敏后的 equip_ids（同样过滤非合法配置 ID）
    raw_eq = cmd.get("equip_ids")
    if isinstance(raw_eq, (list, tuple)):
        for item in raw_eq:
            cfg_id = _to_valid_cfg_id(item)
            if cfg_id is not None and cfg_id not in seen:
                seen.add(cfg_id)
                out.append(cfg_id)
    return out


def _resolve_lamp_bond(state: dict, state_equip_ids: list[int]) -> Optional[int]:
    """仅当携带薪火之灯(11010)时返回 0..100 熟练度，否则严格返回 None。"""
    s_tram = state.get("supactor_trammel") if isinstance(state.get("supactor_trammel"), dict) else {}
    has_lamp = (
        bool(state.get("has_lamp"))
        or (BLIZZARD_LAMP_CFG_ID in state_equip_ids)
        or (BLIZZARD_LAMP_CFG_ID in s_tram)
        or (str(BLIZZARD_LAMP_CFG_ID) in s_tram)
    )
    if not has_lamp:
        return None
    raw_val = state.get("lamp_trammel")
    if raw_val is None or isinstance(raw_val, bool):
        raw_val = _dict_get_int_or_str(s_tram, BLIZZARD_LAMP_CFG_ID, 0)
    try:
        iv = int(raw_val or 0)
    except (TypeError, ValueError):
        return None
    return max(0, min(100, iv))


def _resolve_enhance_level(state: dict) -> Optional[int]:
    """仅在观测到真实 `season_enhance_total_lv` 时返回整数，未观测到严格返回 None（绝不伪造 0）。"""
    raw = state.get("season_enhance_total_lv")
    if _is_strict_int(raw) and raw >= 0:
        return int(raw)
    return None


def _resolve_temperature(state: dict) -> Optional[int]:
    raw = state.get("temperature")
    if raw is None or isinstance(raw, bool):
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def _extract_cmd_material_gains(cmd: dict) -> list[int]:
    curr = cmd.get("currency_tbl") if isinstance(cmd.get("currency_tbl"), dict) else {}
    npc = cmd.get("npc_currency_tbl") if isinstance(cmd.get("npc_currency_tbl"), dict) else {}
    out: list[int] = []
    for m in _MAT_KEYS:
        v_base = _dict_get_int_or_str(curr, m, 0)
        v_npc = _dict_get_int_or_str(npc, m, 0)
        try:
            total_m = int(v_base or 0) + int(v_npc or 0)
        except (TypeError, ValueError):
            total_m = 0
        out.append(total_m)
    return out


def _normalize_weekday_cmds_by_idx(cmds: Any) -> Optional[dict[int, dict]]:
    if not isinstance(cmds, (list, tuple)) or len(cmds) != 6:
        return None
    by_idx: dict[int, dict] = {}
    for c in cmds:
        if not isinstance(c, dict):
            return None
        raw_idx = c.get("idx")
        if not _is_strict_int(raw_idx) or not (1 <= raw_idx <= 6):
            return None
        if raw_idx in by_idx:
            return None
        by_idx[raw_idx] = c
    if len(by_idx) != 6:
        return None
    return by_idx


def build_weekday_score_payload(
    state: dict,
    cmds: list,
    *,
    request_id: str,
) -> Optional[dict]:
    """
    组装 `HoopCoach-v1` 附录 A 标准平日 `weekday` 评分请求快照。
    不满足前置条件（非平日、野上出行、周末加训、休息不可选、缺 6 训、缺阵容/六维）时返回 None。
    """
    if not isinstance(state, dict) or not isinstance(request_id, str) or not request_id.strip():
        return None

    # 1. 前置场景门禁：严格限平日 7 选 1
    raw_rt = state.get("round_type", 1)
    if not _is_strict_int(raw_rt) or raw_rt != 1:
        return None
    if bool(state.get("weekend_train", False)):
        return None
    if bool(state.get("weekday_outing", False)) or bool(state.get("weekend_map_open", False)) or bool(state.get("travel_sub_scene")):
        return None
    if not bool(state.get("rest_status", True)):
        return None

    by_idx = _normalize_weekday_cmds_by_idx(cmds)
    if by_idx is None:
        return None

    # 2. 必填基础字段完整性校验
    raw_ch = state.get("chapter_cfg_id")
    if not _is_strict_int(raw_ch) or raw_ch <= 0:
        return None
    raw_exp_r = state.get("exp_round")
    if not _is_strict_int(raw_exp_r) or not (1 <= raw_exp_r <= 49):
        return None

    main_cid = state.get("main_char_id")
    mates_raw = state.get("teammate_char_ids")
    if not _is_strict_int(main_cid) or main_cid <= 0:
        return None
    if not isinstance(mates_raw, (list, tuple)) or len(mates_raw) != 4:
        return None
    mate_ids: list[int] = []
    for mid in mates_raw:
        if not _is_strict_int(mid) or mid <= 0:
            return None
        mate_ids.append(int(mid))
    team_ids = [int(main_cid)] + mate_ids

    props_d = state.get("props")
    pmax_d = state.get("prop_max")
    if not isinstance(props_d, dict) or not isinstance(pmax_d, dict):
        return None
    props_arr: list[int] = []
    pmax_arr: list[int] = []
    for k in _STAT_KEYS:
        pv = _dict_get_int_or_str(props_d, k, None)
        mv = _dict_get_int_or_str(pmax_d, k, None)
        if not _is_finite_number(pv) or not _is_finite_number(mv):
            return None
        props_arr.append(int(pv))
        pmax_arr.append(int(mv))

    raw_ps = state.get("ps")
    if not _is_finite_number(raw_ps):
        return None
    ps = int(raw_ps)
    ps_max = _resolve_ps_max(state)

    # 3. 器材、温度、建筑、进度与小灯字段
    equip_ids = _extract_state_equip_ids(state)
    temperature = _resolve_temperature(state)
    mats_d = state.get("building_materials") if isinstance(state.get("building_materials"), dict) else {}
    blvl_d = state.get("building_levels_by_mat") if isinstance(state.get("building_levels_by_mat"), dict) else {}
    materials = [int(_dict_get_int_or_str(mats_d, m, 0) or 0) for m in _MAT_KEYS]
    building_levels = [int(_dict_get_int_or_str(blvl_d, m, 0) or 0) for m in _MAT_KEYS]
    lamp_bond = _resolve_lamp_bond(state, equip_ids)
    tcnt_d = state.get("train_counts") if isinstance(state.get("train_counts"), dict) else {}
    train_progress = [int(_dict_get_int_or_str(tcnt_d, i, 0) or 0) for i in _TRAIN_IDXS]

    # 4. 组装 7 动作数组（idx=0 休息 + idx=1..6 六项训练）
    actions: list[dict[str, Any]] = [{"idx": 0}]
    for idx in _TRAIN_IDXS:
        cmd = by_idx[idx]
        gains_d = cmd.get("gains") if isinstance(cmd.get("gains"), dict) else {}
        gains_arr = [int(_dict_get_int_or_str(gains_d, k, 0) or 0) for k in _STAT_KEYS]
        cmd_ps = int(cmd.get("ps", 0) or 0)
        cmd_fail = int(cmd.get("fail_rate", 0) or 0)
        if "mate_ids" in cmd and isinstance(cmd.get("mate_ids"), (list, tuple, set)):
            cmd_mate_cnt = len(cmd["mate_ids"])
        else:
            cmd_mate_cnt = int(cmd.get("mate_count", 0) or 0)
        cmd_xiaodeng = bool(
            cmd.get("has_xiaodeng", False)
            or int(cmd.get("extra_train_player_type", 0) or 0) == 2
        )
        cmd_equip_ids = _extract_cmd_equip_ids(cmd, state)
        cmd_mat_gains = _extract_cmd_material_gains(cmd)
        actions.append({
            "idx": idx,
            "gains": gains_arr,
            "ps": cmd_ps,
            "fail_rate": cmd_fail,
            "mate_count": cmd_mate_cnt,
            "has_xiaodeng": cmd_xiaodeng,
            "equip_ids": cmd_equip_ids,
            "material_gains": cmd_mat_gains,
        })

    return {
        "version": HTTP_SCORER_PROTOCOL_VERSION,
        "request_id": request_id.strip(),
        "node": "weekday",
        "chapter_cfg_id": int(raw_ch),
        "exp_round": int(raw_exp_r),
        "team_ids": team_ids,
        "stars": None,
        "enhance_level": _resolve_enhance_level(state),
        "equip_ids": equip_ids,
        "props": props_arr,
        "prop_max": pmax_arr,
        "ps": ps,
        "ps_max": ps_max,
        "temperature": temperature,
        "materials": materials,
        "building_levels": building_levels,
        "next_cost": None,
        "lamp_bond": lamp_bond,
        "train_progress": train_progress,
        "actions": actions,
    }


def compute_weekday_snapshot_sig(
    state: dict,
    cmds: list,
    cfg: Optional[dict],
) -> tuple:
    """计算平日快照去重签名：仅当影响评分的面板/雪原状态或目标端点真正变化时才触发一次新请求。"""
    if not isinstance(state, dict):
        return ()
    ep = str((cfg or {}).get("endpoint") or "")
    equip_ids = tuple(_extract_state_equip_ids(state))
    props_d = state.get("props") if isinstance(state.get("props"), dict) else {}
    pmax_d = state.get("prop_max") if isinstance(state.get("prop_max"), dict) else {}
    mats_d = state.get("building_materials") if isinstance(state.get("building_materials"), dict) else {}
    blvl_d = state.get("building_levels_by_mat") if isinstance(state.get("building_levels_by_mat"), dict) else {}
    tcnt_d = state.get("train_counts") if isinstance(state.get("train_counts"), dict) else {}
    flvl_d = state.get("focus_levels") if isinstance(state.get("focus_levels"), dict) else {}

    by_idx = _normalize_weekday_cmds_by_idx(cmds)
    cmds_sig_list: list[tuple] = []
    if by_idx is not None:
        for idx in _TRAIN_IDXS:
            c = by_idx[idx]
            gains_d = c.get("gains") if isinstance(c.get("gains"), dict) else {}
            gains_t = tuple(int(_dict_get_int_or_str(gains_d, k, 0) or 0) for k in _STAT_KEYS)
            if "mate_ids" in c and isinstance(c.get("mate_ids"), (list, tuple, set)):
                m_cnt = len(c["mate_ids"])
            else:
                m_cnt = int(c.get("mate_count", 0) or 0)
            xd = bool(c.get("has_xiaodeng", False) or int(c.get("extra_train_player_type", 0) or 0) == 2)
            cmds_sig_list.append((
                idx,
                gains_t,
                int(c.get("ps", 0) or 0),
                int(c.get("fail_rate", 0) or 0),
                m_cnt,
                xd,
                tuple(_extract_cmd_equip_ids(c, state)),
                tuple(_extract_cmd_material_gains(c)),
            ))

    return (
        ep,
        state.get("chapter_cfg_id"),
        state.get("exp_round"),
        int(state.get("round_type", 1) or 1),
        bool(state.get("rest_status", True)),
        state.get("main_char_id"),
        tuple(state.get("teammate_char_ids") or ()),
        _resolve_enhance_level(state),
        equip_ids,
        state.get("ps"),
        _resolve_ps_max(state),
        tuple(_dict_get_int_or_str(props_d, k, None) for k in _STAT_KEYS),
        tuple(_dict_get_int_or_str(pmax_d, k, None) for k in _STAT_KEYS),
        _resolve_temperature(state),
        tuple(int(_dict_get_int_or_str(mats_d, m, 0) or 0) for m in _MAT_KEYS),
        tuple(int(_dict_get_int_or_str(blvl_d, m, 0) or 0) for m in _MAT_KEYS),
        _resolve_lamp_bond(state, list(equip_ids)),
        tuple(int(_dict_get_int_or_str(tcnt_d, i, 0) or 0) for i in _TRAIN_IDXS),
        tuple(int(_dict_get_int_or_str(flvl_d, i, 0) or 0) for i in _TRAIN_IDXS),
        tuple(cmds_sig_list),
    )


def validate_weekday_score_response(
    raw_obj: object,
    *,
    expected_request_id: str,
) -> tuple[Optional[dict], str, str]:
    """
    严格校验本机评分服务返回的 JSON 响应。

    返回 `(validated_resp | None, state_code, reason)`：
    - 合法 `"ok"` 响应：`(normalized_dict, "connected", "")`
    - 合法 `"unsupported"` 响应：`(None, "unsupported", reason)`
    - 过期 `request_id`：`(None, "stale", "request_id mismatch")`
    - 任意协议/字段错误：`(None, "invalid_response", reason)`
    """
    if not isinstance(raw_obj, dict):
        return None, "invalid_response", "response must be JSON object"

    ver = raw_obj.get("version")
    if not _is_strict_int(ver) or ver != HTTP_SCORER_PROTOCOL_VERSION:
        return None, "invalid_response", f"unsupported protocol version: {ver!r}"

    req_id = raw_obj.get("request_id")
    if not isinstance(req_id, str) or req_id != expected_request_id:
        return None, "stale", f"request_id mismatch (got {req_id!r}, expected {expected_request_id!r})"

    status = raw_obj.get("status")
    if not isinstance(status, str) or not status.strip():
        return None, "invalid_response", "missing status"
    status_low = status.strip().lower()
    if status_low != "ok":
        reason_str = " ".join(str(raw_obj.get("reason") or status_low).strip().split())[:80]
        state_code = "unsupported" if status_low == "unsupported" else "invalid_response"
        return None, state_code, reason_str or status_low

    best_idx = raw_obj.get("best_idx")
    if not _is_strict_int(best_idx) or best_idx not in _ALL_ACTION_IDXS:
        return None, "invalid_response", f"invalid best_idx: {best_idx!r}"

    raw_results = raw_obj.get("results")
    if not isinstance(raw_results, list) or len(raw_results) != 7:
        return None, "invalid_response", "results must be a list of length 7"

    by_idx: dict[int, dict[str, Any]] = {}
    norm_results: list[dict[str, Any]] = []
    for entry in raw_results:
        if not isinstance(entry, dict):
            return None, "invalid_response", "result entry must be object"
        idx = entry.get("idx")
        if not _is_strict_int(idx) or idx not in _ALL_ACTION_IDXS:
            return None, "invalid_response", f"invalid result idx: {idx!r}"
        if idx in by_idx:
            return None, "invalid_response", f"duplicate result idx: {idx}"

        raw_score = entry.get("score")
        if not _is_finite_number(raw_score):
            return None, "invalid_response", f"non-finite score for idx={idx}"
        score_f = float(raw_score)

        rank = entry.get("rank")
        if not _is_strict_int(rank) or not (1 <= rank <= 7):
            return None, "invalid_response", f"invalid rank for idx={idx}: {rank!r}"

        raw_tag = entry.get("tag", "")
        if raw_tag is None:
            tag_s = ""
        elif isinstance(raw_tag, str):
            tag_s = " ".join(raw_tag.strip().split())[:24]
        else:
            return None, "invalid_response", f"invalid tag type for idx={idx}"

        norm_item = {
            "idx": int(idx),
            "score": score_f,
            "rank": int(rank),
            "tag": tag_s,
        }
        by_idx[int(idx)] = norm_item
        norm_results.append(norm_item)

    if set(by_idx.keys()) != _ALL_ACTION_IDXS:
        return None, "invalid_response", "results missing required action indices 0..6"

    raw_model = raw_obj.get("model", "")
    model_s = " ".join(str(raw_model or "").strip().split())[:48] if isinstance(raw_model, str) else ""

    norm_results.sort(
        key=lambda x: (0 if x["idx"] == best_idx else 1, x["rank"], -x["score"], x["idx"])
    )

    return {
        "version": HTTP_SCORER_PROTOCOL_VERSION,
        "request_id": req_id,
        "status": "ok",
        "model": model_s,
        "best_idx": int(best_idx),
        "results": norm_results,
        "by_idx": by_idx,
    }, "connected", ""


def apply_external_scores(scored_list: list[dict], resp: dict) -> list[dict]:
    """
    将校验通过的外部评分响应以独立字段挂到 `scored_list` 浅拷贝上，严禁覆写官方 `item["score"]`。

    返回按外部名次升序排列的新列表（`external_is_best` 永远排在首位），供展示层渲染。
    若输入缺少匹配 `idx`，则安全回退返回浅拷贝原列表而不产生半成品状态。
    """
    if not isinstance(scored_list, list) or not scored_list or not isinstance(resp, dict):
        return [dict(x) for x in scored_list] if isinstance(scored_list, list) else []

    by_idx = resp.get("by_idx")
    if not isinstance(by_idx, dict):
        by_idx = {}
        for r in resp.get("results") or ():
            if isinstance(r, dict) and _is_strict_int(r.get("idx")):
                by_idx[int(r["idx"])] = r

    best_idx = resp.get("best_idx")
    if not _is_strict_int(best_idx) or best_idx not in _ALL_ACTION_IDXS:
        return [dict(x) for x in scored_list]

    model_s = str(resp.get("model") or "")
    req_id_s = str(resp.get("request_id") or "")

    out: list[dict] = []
    for item in scored_list:
        if not isinstance(item, dict):
            return [dict(x) for x in scored_list if isinstance(x, dict)]
        idx = item.get("idx")
        if not _is_strict_int(idx) or idx not in by_idx:
            return [dict(x) for x in scored_list]
        ext = by_idx[idx]
        cloned = dict(item)
        # 硬红线：严禁改动 cloned["score"]，仅附加独立外部展示字段
        cloned["external_score"] = float(ext["score"])
        cloned["external_rank"] = int(ext["rank"])
        cloned["external_tag"] = str(ext.get("tag") or "")
        cloned["external_is_best"] = bool(idx == best_idx)
        cloned["external_model"] = model_s
        cloned["external_request_id"] = req_id_s
        out.append(cloned)

    out.sort(
        key=lambda x: (
            0 if x.get("external_is_best") else 1,
            int(x.get("external_rank", 99)),
            -float(x.get("external_score", 0.0)),
            int(x.get("idx", 0)),
        )
    )
    return out


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """严禁跟随任何 3xx 重定向，防止回环服务借 301/302/307/308 将快照或 auth_token 重定向至外网。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class AsyncHttpScorerClient:
    """
    单线程异步本机 HTTP 评分客户端（惰性启动、队列深度 1、单调 `request_id`、指数退避）。

    - 非 `http_scorer` 策略永远不触发 `submit_weekday`，不会创建后台线程；
    - 队列深度固定为 1：新快照到来直接覆盖尚未发出的旧快照，避免连点或高频刷新积压；
    - 响应到达后按 `active_req_id` 严格丢弃过期结果；
    - 断连/超时按 `2s -> 5s -> 10s` 指数退避，连上或切换策略即重置。
    """

    def __init__(
        self,
        *,
        clock_fn: Optional[Callable[[], float]] = None,
        backoff_schedule: tuple[float, ...] = HTTP_SCORER_BACKOFF_SCHEDULE_S,
    ) -> None:
        self._clock_fn: Callable[[], float] = clock_fn or time.monotonic
        self._backoff_schedule: tuple[float, ...] = (
            tuple(float(x) for x in backoff_schedule) if backoff_schedule else HTTP_SCORER_BACKOFF_SCHEDULE_S
        )
        self._lock = threading.Lock()
        self._wake_event = threading.Event()
        self._worker_thread: Optional[threading.Thread] = None
        self._closed = False

        self._run_epoch = 1
        self._seq = 0
        self._active_req_id: Optional[str] = None
        self._last_sent_sig: Optional[tuple] = None
        self._queued_job: Optional[dict[str, Any]] = None
        self._pending_result: Optional[dict[str, Any]] = None
        self._display_response: Optional[dict[str, Any]] = None
        self._backoff_until: float = 0.0
        self._consecutive_failures: int = 0
        self._status_info: dict[str, Any] = {
            "state": "idle",
            "model": "",
            "reason": "",
            "latency_ms": None,
            "updated_at": 0.0,
        }
        # 显式禁用系统代理与 3xx 重定向：既防代理劫持 127.0.0.1，也防回环端口重定向外泄快照与令牌
        self._opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            _NoRedirectHandler(),
        )

    @property
    def worker_started(self) -> bool:
        with self._lock:
            return self._worker_thread is not None

    def get_status_info(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._status_info)

    def format_status_line(self, strategy: Optional[dict]) -> str:
        """生成面向控制台的 1 行平静连接状态文案（非 http_scorer 返回空串）。"""
        if not is_http_scorer_strategy(strategy, "weekday"):
            return ""
        info = self.get_status_info()
        st = info.get("state", "idle")
        model = str(info.get("model") or "").strip()
        reason = str(info.get("reason") or "").strip()
        if st == "connected":
            mdl_s = f"（模型 {model}）" if model else ""
            return f"本机评分服务已连接{mdl_s}"
        if st == "unsupported":
            rsn_s = f"：{reason}" if reason else ""
            return f"本机评分暂不支持当前局面{rsn_s}，已自动回退官方"
        if st in ("disconnected", "timeout", "invalid_response"):
            return "本机评分未连接或超时，已自动回退官方基座"
        return "本机评分待命中（进入平日训练自动连接，未启动时回退官方）"

    def invalidate(self, *, new_run: bool = False, reset_status: bool = False) -> None:
        """切局、切场景、切策略或停用时立即作废在途/缓存结果，跨局时递增 run_epoch。"""
        with self._lock:
            if new_run:
                self._run_epoch += 1
            self._active_req_id = None
            self._last_sent_sig = None
            self._queued_job = None
            self._pending_result = None
            self._display_response = None
            if reset_status:
                self._backoff_until = 0.0
                self._consecutive_failures = 0
                self._status_info = {
                    "state": "idle",
                    "model": "",
                    "reason": "",
                    "latency_ms": None,
                    "updated_at": self._clock_fn(),
                }

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._active_req_id = None
            self._queued_job = None
            self._pending_result = None
            self._display_response = None
            th = self._worker_thread
        self._wake_event.set()
        if th is not None and th.is_alive() and th is not threading.current_thread():
            try:
                th.join(timeout=0.5)
            except Exception:
                pass

    def submit_weekday(
        self,
        state: dict,
        cmds: list,
        strategy: Optional[dict],
        *,
        is_weekday_outing: bool = False,
    ) -> Optional[str]:
        """
        异步提交平日快照评分请求。

        - 若非 `http_scorer` 策略或未启用 `weekday` 节点：直接返回 None（零线程开销）；
        - 若快照签名与最近一次已提交快照一致：静默跳过返回 None；
        - 若处于断连退避窗口内：作废旧请求并静默跳过返回 None（保留官方 EV）；
        - 成功入队时返回新生成的 `request_id`。
        """
        if is_weekday_outing or not is_http_scorer_strategy(strategy, "weekday"):
            return None

        cfg = get_http_scorer_config(strategy)
        if cfg is None:
            return None

        sig = compute_weekday_snapshot_sig(state, cmds, cfg)
        now = self._clock_fn()

        with self._lock:
            if self._closed:
                return None
            if sig == self._last_sent_sig and self._active_req_id is not None:
                return None
            if self._backoff_until > 0.0 and now < self._backoff_until:
                # 面板已变化但仍在退避期内：作废旧结果避免错配，等待退避结束再重试
                self._active_req_id = None
                self._pending_result = None
                self._display_response = None
                self._queued_job = None
                return None

            self._seq += 1
            req_id = f"{self._run_epoch}-{self._seq}"

        payload = build_weekday_score_payload(state, cmds, request_id=req_id)
        if payload is None:
            with self._lock:
                self._active_req_id = None
                self._pending_result = None
                self._display_response = None
                self._queued_job = None
            return None

        with self._lock:
            if self._closed:
                return None
            self._active_req_id = req_id
            self._last_sent_sig = sig
            self._pending_result = None
            self._display_response = None
            self._queued_job = {
                "req_id": req_id,
                "sig": sig,
                "cfg": dict(cfg),
                "payload": payload,
            }
            if self._worker_thread is None:
                th = threading.Thread(
                    target=self._worker_loop,
                    name="http-scorer-worker",
                    daemon=True,
                )
                self._worker_thread = th
                th.start()

        self._wake_event.set()
        return req_id

    def poll_result(self) -> Optional[dict[str, Any]]:
        """供主线程 tick 非阻塞消费最新且匹配 `active_req_id` 的校验结果。"""
        with self._lock:
            res = self._pending_result
            if res is None:
                return None
            if res.get("request_id") != self._active_req_id:
                self._pending_result = None
                return None
            self._pending_result = None
            self._display_response = res
            return res

    def current_display_response(
        self,
        state: dict,
        cmds: list,
        strategy: Optional[dict],
    ) -> Optional[dict[str, Any]]:
        """仅当已消费的有效响应仍归属于当前活动快照时才允许重绘复用。"""
        cfg = get_http_scorer_config(strategy)
        if not cfg:
            return None
        sig = compute_weekday_snapshot_sig(state, cmds, cfg)
        with self._lock:
            resp = self._display_response
            if (
                not self._closed
                and resp is not None
                and self._active_req_id is not None
                and self._active_req_id == resp.get("request_id")
                and self._last_sent_sig == sig
            ):
                return resp
        return None

    def _worker_loop(self) -> None:
        while True:
            self._wake_event.wait(timeout=0.5)
            self._wake_event.clear()
            while True:
                with self._lock:
                    if self._closed:
                        return
                    job = self._queued_job
                    self._queued_job = None
                if job is None:
                    break
                self._execute_job(job)

    def _execute_job(self, job: dict[str, Any]) -> None:
        req_id = str(job["req_id"])
        cfg = job["cfg"]
        payload = job["payload"]
        endpoint = str(cfg["endpoint"])
        timeout_s = max(0.05, min(1.0, float(cfg.get("timeout_ms", HTTP_SCORER_DEFAULT_TIMEOUT_MS)) / 1000.0))
        auth_token = str(cfg.get("auth_token") or "").strip()

        # 发包前二次核验，避免已被新快照/切局作废的请求白跑一次网络往返
        with self._lock:
            if self._closed or self._active_req_id != req_id:
                return

        t0 = self._clock_fn()
        body_bytes = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        headers = {
            "Content-Type": "application/json; charset=utf-8",
            "Accept": "application/json",
        }
        if auth_token:
            headers["Authorization"] = f"Bearer {auth_token}"

        req = urllib.request.Request(endpoint, data=body_bytes, headers=headers, method="POST")

        raw_body: Optional[bytes] = None
        net_state: Optional[str] = None
        net_reason = ""
        try:
            with self._opener.open(req, timeout=timeout_s) as resp:
                status_code = getattr(resp, "status", None)
                if status_code is None and hasattr(resp, "getcode"):
                    status_code = resp.getcode()
                if status_code != 200:
                    net_state = "disconnected"
                    net_reason = f"HTTP {status_code}"
                else:
                    raw_body = resp.read(HTTP_SCORER_MAX_RESPONSE_BYTES + 1)
                    if len(raw_body) > HTTP_SCORER_MAX_RESPONSE_BYTES:
                        net_state = "invalid_response"
                        net_reason = "response too large"
                        raw_body = None
        except urllib.error.HTTPError as exc:
            net_state = "disconnected"
            net_reason = f"HTTP {exc.code}"
        except urllib.error.URLError as exc:
            reason_obj = getattr(exc, "reason", None)
            if isinstance(reason_obj, TimeoutError) or "timed out" in str(reason_obj).lower():
                net_state = "timeout"
                net_reason = "timeout"
            else:
                net_state = "disconnected"
                net_reason = "connection failed"
        except TimeoutError:
            net_state = "timeout"
            net_reason = "timeout"
        except OSError as exc:
            if "timed out" in str(exc).lower():
                net_state = "timeout"
                net_reason = "timeout"
            else:
                net_state = "disconnected"
                net_reason = "connection failed"
        except Exception:
            net_state = "disconnected"
            net_reason = "request error"

        now = self._clock_fn()
        latency_ms = round(max(0.0, (now - t0) * 1000.0), 2)

        if net_state is not None:
            with self._lock:
                if self._closed:
                    return
                if net_state in ("disconnected", "timeout"):
                    self._consecutive_failures += 1
                    idx_b = min(self._consecutive_failures - 1, len(self._backoff_schedule) - 1)
                    self._backoff_until = now + self._backoff_schedule[idx_b]
                if self._active_req_id == req_id:
                    self._pending_result = None
                    self._status_info = {
                        "state": net_state,
                        "model": "",
                        "reason": net_reason,
                        "latency_ms": latency_ms,
                        "updated_at": now,
                    }
            return

        # 解析并严格校验响应 JSON
        try:
            parsed_obj = json.loads((raw_body or b"").decode("utf-8"))
        except Exception:
            with self._lock:
                if self._closed or self._active_req_id != req_id:
                    return
                self._pending_result = None
                self._status_info = {
                    "state": "invalid_response",
                    "model": "",
                    "reason": "invalid JSON",
                    "latency_ms": latency_ms,
                    "updated_at": now,
                }
            return

        validated, st_code, reason_s = validate_weekday_score_response(
            parsed_obj,
            expected_request_id=req_id,
        )

        with self._lock:
            if self._closed or self._active_req_id != req_id:
                # 迟到/已作废响应一律静默丢弃
                return
            if validated is not None:
                self._consecutive_failures = 0
                self._backoff_until = 0.0
                self._pending_result = validated
                self._status_info = {
                    "state": "connected",
                    "model": validated.get("model", ""),
                    "reason": "",
                    "latency_ms": latency_ms,
                    "updated_at": now,
                }
            elif st_code == "unsupported":
                # 服务在线但明确不支持当前局面：清网络退避，保持官方 EV
                self._consecutive_failures = 0
                self._backoff_until = 0.0
                self._pending_result = None
                self._status_info = {
                    "state": "unsupported",
                    "model": str(parsed_obj.get("model") or "") if isinstance(parsed_obj, dict) else "",
                    "reason": reason_s,
                    "latency_ms": latency_ms,
                    "updated_at": now,
                }
            else:
                self._pending_result = None
                self._status_info = {
                    "state": "invalid_response",
                    "model": "",
                    "reason": reason_s,
                    "latency_ms": latency_ms,
                    "updated_at": now,
                }
