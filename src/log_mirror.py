#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
log_mirror.py — LQSNCoach 纯只读实时日志状态镜像器（零侵入、零输入模拟）

与 live_coach 状态机 100% 同源：
- 仅通过只读打开游戏明文日志（_game_data_/Documents/Logs/*.txt）恢复当前育成状态；
- 支持大日志冷启动反向锚点快进（education.cs_start_education）与增量 poll；
- 供实时桌面 HUD、作战室 Dashboard 及其他扩展模块共享复用。
"""

from __future__ import annotations

import glob
import os
import re
import time
from collections import deque
from typing import Optional

from edu_log_parser import (
    RoleIdentityTracker,
    apply_facility_book_purchase,
    extract_complete_edu_model_token,
    extract_last_role_identity_before_offset,
    extract_role_identity_from_log_file,
)
from edu_state_machine import apply_load_story_event
import live_coach as lc
import profile_store

# 库存变动脏标事件表：(日志关键字, 域 equip|note, 人类可读提示)
INVENTORY_DIRTY_MARKERS: tuple[tuple[str, str, str], ...] = (
    ("card.sc_add_supactor", "equip", "抽到/获得新器材"),
    ("card.sc_remove_supactor", "equip", "分解/消耗器材"),
    ("card.cs_supactor_upgrade", "equip", "器材升级"),
    ("card.cs_supactor_break_upgrade", "equip", "器材突破"),
    ("gacha_result_view_supactor", "equip", "器材抽卡结算"),
    ("note.cs_compound_note", "note", "合成新笔记"),
    ("note.cs_batch_compound_note", "note", "批量合成笔记"),
    ("note.sc_note_decompose_info", "note", "分解笔记"),
    ("edu_end_note_breakdown_view", "note", "完赛产出/分解笔记"),
    ("card.sc_add_finalactor", "roster", "新签约/托管产出注册球员"),
    ("note.cs_batch_note_trans_finalactors", "roster", "分解注册球员成笔记"),
    ("card.cs_multi_finalactor_group", "roster", "更新出战编队"),
)


# 只读视觉跟拍视图名 -> state 布尔开关键映射（P1-A 器材库 + P1-B 笔记三池 + P1-C 选器材借卡大佬 + 出彩自动入库）
TRACKED_VISUAL_VIEW_FLAGS: dict[str, str] = {
    "equipment_main_view": "in_equipment_view",
    "train_note_main_view_v2": "in_note_bag_view",
    "formation_train_note_select_view": "in_formation_note_select_view",
    "train_note_detail_view": "in_note_detail_view",
    "friend_main_view_v2": "in_friend_view",
    "formation_support_select_view_v2": "in_support_select_view",
    "train_note_trans_result_view": "in_note_trans_result_view",
    "education_end_reward_view": "in_edu_end_reward_view",
    "education_auto_end_reward_view": "in_edu_auto_end_reward_view",
    "edu_end_note_breakdown_view": "in_edu_end_breakdown_view",
    "activity_edu_extra_pt_reward_view": "in_activity_extra_pt_popup",
    "finalactor_select_list_view_v2": "in_roster_list_view",
    "finalactor_base_info_view_v2": "in_roster_detail_view",
    "edu_end_sign_actor_detail_view": "in_edu_end_sign_detail_view",
}

ROSTER_VISUAL_VIEWS: frozenset[str] = frozenset({
    "finalactor_select_list_view_v2",
    "finalactor_base_info_view_v2",
    "edu_end_sign_actor_detail_view",
})

NOTE_VISUAL_VIEWS: frozenset[str] = frozenset({
    "train_note_main_view_v2",
    "formation_train_note_select_view",
    "train_note_detail_view",
    "friend_main_view_v2",
})

RAINBOW_AUTO_CAPTURE_VIEWS: frozenset[str] = frozenset({
    "train_note_trans_result_view",
    "education_end_reward_view",
    "education_auto_end_reward_view",
    "edu_end_note_breakdown_view",
    "activity_edu_extra_pt_reward_view",
    "train_note_detail_view",
})


class LiveLogMirror:
    """加载最新游戏日志，快速回放到当前进度，随后支持增量 poll 与状态事件监听。"""

    def __init__(
        self,
        log_dir: str,
        dir_scan_interval: float = 1.5,
        *,
        profile_base_dir: Optional[str] = None,
        track_profiles: Optional[bool] = None,
    ):
        self.log_dir = log_dir
        self.log_path: Optional[str] = None
        self._log_inode: int = 0
        self.fp = None
        self._profile_base_dir: Optional[str] = profile_base_dir
        # 安全默认：仅当调用方显式开启 track_profiles=True（正式运行态）或传入隔离 profile_base_dir（单测）时，
        # 才将日志内账号身份持久化写入 profiles.json 并参与自动切号；离线回放玩家日志默认只读不落盘。
        self._track_profiles: bool = (
            (profile_base_dir is not None) if track_profiles is None else bool(track_profiles)
        )
        self._role_tracker = RoleIdentityTracker()
        self._last_applied_role_id: str = ""
        self.state = lc.make_initial_state()
        self._refresh_active_profile_info()
        self._init_visual_mirror_state()
        self.cur_main_actor_id: Optional[int] = None
        self.has_edu_run: bool = False
        self.run_ended: bool = False
        self.last_train_cmds: list = []
        self.train_cmds_seq: int = 0
        # 保留最近 5 次完整平日 6 训面板及玩家实选（切回大厅/结算不清空，供策略类反馈追溯前几训上下文）
        self.recent_train_history: deque[dict] = deque(maxlen=5)
        self._skill_buf = [""]
        self._edu_buf = ""
        self._partial_line: bytes = b""
        self._dir_scan_interval: float = max(0.0, float(dir_scan_interval))
        self._last_dir_scan_ts: float = 0.0
        self._last_dir_mtime: float = -1.0
        self.recent_lines: deque[str] = deque(maxlen=45)
        self.recent_events: deque[dict] = deque(maxlen=60)
        self.inventory_dirty_flags: dict[str, dict] = {}
        self._last_other_detail_rpc_ts: float = 0.0

    def _init_visual_mirror_state(self, preserve_main_actor_id: Optional[int] = None) -> None:
        for flag_key in TRACKED_VISUAL_VIEW_FLAGS.values():
            self.state[flag_key] = False
        self.state["active_visual_views"] = set()
        self.state["cur_main_actor_id"] = preserve_main_actor_id

    def _set_cur_main_actor_id(self, actor_id: Optional[int]) -> None:
        if actor_id is not None and int(actor_id) > 0:
            aid = int(actor_id)
            self.cur_main_actor_id = aid
            self.state["cur_main_actor_id"] = aid

    def is_in_any_note_view(self) -> bool:
        active = self.state.get("active_visual_views")
        if isinstance(active, (set, list, tuple)):
            return any(v in NOTE_VISUAL_VIEWS for v in active)
        return any(bool(self.state.get(TRACKED_VISUAL_VIEW_FLAGS[v])) for v in NOTE_VISUAL_VIEWS)

    def is_in_any_roster_view(self) -> bool:
        active = self.state.get("active_visual_views")
        if isinstance(active, (set, list, tuple)):
            return any(v in ROSTER_VISUAL_VIEWS for v in active)
        return any(bool(self.state.get(TRACKED_VISUAL_VIEW_FLAGS[v])) for v in ROSTER_VISUAL_VIEWS)

    def clear_inventory_dirty_flags(self, domain: Optional[str] = None) -> None:
        if not domain:
            self.inventory_dirty_flags.clear()
            return
        for k in [k for k, v in self.inventory_dirty_flags.items() if v.get("domain") == domain]:
            self.inventory_dirty_flags.pop(k, None)

    def get_inventory_dirty_summary(self) -> list[dict]:
        return sorted(
            self.inventory_dirty_flags.values(),
            key=lambda x: float(x.get("ts") or 0.0),
            reverse=True,
        )

    def _record_recent_train_snapshot(self, cmds: list) -> None:
        if not isinstance(cmds, list) or len(cmds) != 6:
            return
        st = self.state if isinstance(self.state, dict) else {}
        er = int(st.get("exp_round") or 0)
        rd = int(st.get("round") or 0)
        entry = {
            "exp_round": er,
            "round": rd,
            "ps": int(st.get("ps") or 0),
            "gold": int(st.get("gold") or 0),
            "chosen_idx": None,
            "cmds": [dict(c) for c in cmds if isinstance(c, dict)],
        }
        if self.recent_train_history:
            tail = self.recent_train_history[-1]
            if (
                int(tail.get("exp_round") or 0) == er
                and int(tail.get("round") or 0) == rd
                and tail.get("chosen_idx") is None
            ):
                self.recent_train_history[-1] = entry
                return
        self.recent_train_history.append(entry)

    def _mark_recent_train_choice(self, chosen_idx: int) -> None:
        if not self.recent_train_history:
            return
        tail = self.recent_train_history[-1]
        if tail.get("chosen_idx") is None:
            tail["chosen_idx"] = int(chosen_idx)

    def _set_train_cmds(self, cmds: list) -> None:
        if cmds or self.last_train_cmds:
            self.train_cmds_seq += 1
        self.last_train_cmds = cmds
        if len(cmds) == 6:
            self._record_recent_train_snapshot(cmds)

    def close(self) -> None:
        self._partial_line = b""
        self._log_inode = 0
        if self.fp is not None:
            try:
                self.fp.close()
            except Exception:
                pass
            self.fp = None

    def __enter__(self) -> "LiveLogMirror":
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close()

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:
            pass

    def _find_latest_log(self) -> Optional[str]:
        if not self.log_dir or not os.path.isdir(self.log_dir):
            return None
        files = glob.glob(os.path.join(self.log_dir, "*.txt"))
        if not files:
            return None

        def _sort_key(p: str) -> tuple[int, str]:
            try:
                mt_ns = int(os.stat(p).st_mtime_ns)
            except OSError:
                mt_ns = -1
            return (mt_ns, os.path.basename(p))

        return max(files, key=_sort_key)

    _FAST_SKIP_PREFIXES = (
        "\t",
        "UnityEngine.",
        "XLua.",
        "P3Client.",
        "Animancer.",
        "DG.Tweening.",
        "System.",
    )
    _FAST_SKIP_PREFIXES_BYTES = tuple(p.encode("ascii") for p in _FAST_SKIP_PREFIXES)

    @staticmethod
    def _decode_log_line(raw_line: bytes) -> str:
        """将完整单行原始字节安全解码为 UTF-8 字符串，并规范化末尾 CRLF 为 LF。"""
        line = raw_line.decode("utf-8", errors="ignore")
        if line.endswith("\r\n"):
            return line[:-2] + "\n"
        return line

    @staticmethod
    def _find_fast_replay_offset(path: str, min_size_bytes: int = 1_500_000) -> int:
        """大日志冷启动加速：反向定位最后一次育成开局锚点 (cs_start_education / cs_start_auto_education) 所在行首，避免吃进上一局残留状态。"""
        try:
            fsize = os.path.getsize(path)
            if fsize < min_size_bytes:
                return 0
            anchors = (
                b"request_call:    education.cs_start_education",
                b"request_call:    education.cs_start_auto_education",
            )
            max_anchor_len = max(len(a) for a in anchors)
            chunk_size = 512 * 1024
            pos = fsize
            tail_overlap = b""
            with open(path, "rb") as bf:
                while pos > 0:
                    read_sz = min(chunk_size, pos)
                    pos -= read_sz
                    bf.seek(pos)
                    buf = bf.read(read_sz) + tail_overlap
                    idx = max(buf.rfind(a) for a in anchors)
                    if idx != -1:
                        abs_anchor = pos + idx
                        line_start = buf.rfind(b"\n", 0, idx)
                        if line_start != -1:
                            return pos + line_start + 1
                        return max(0, abs_anchor - 256)
                    tail_overlap = buf[: max_anchor_len + 64]
        except Exception:
            return 0
        return 0

    def _refresh_active_profile_info(self) -> dict:
        try:
            info = profile_store.get_active_profile_info(base_dir=self._profile_base_dir)
            self.state["active_profile_info"] = dict(info)
            if self._track_profiles:
                eff_eid = str(info.get("role_id") or "").strip()
                self.state["player_pace_profiles"] = lc.load_account_pace_profiles(
                    base_dir=self._profile_base_dir,
                    my_eid=eff_eid,
                )
            return info
        except Exception:
            return {}

    def _apply_role_identity_event(
        self,
        ev: Optional[dict[str, str]],
        *,
        record_events: bool,
    ) -> Optional[dict]:
        if not ev or not self._track_profiles:
            return None
        rid = profile_store.normalize_role_id(ev.get("role_id"))
        if not rid:
            return None
        rname = str(ev.get("role_name") or "").strip()
        prev_rid = self._last_applied_role_id
        try:
            res = profile_store.record_seen_profile(
                rid,
                rname,
                source="log",
                base_dir=self._profile_base_dir,
            )
            info = profile_store.get_active_profile_info(base_dir=self._profile_base_dir)
        except Exception:
            return None
        self._last_applied_role_id = rid

        # 同日志半途切号防护：账号真实变化或自动切号且当前已带上一局残留状态时，彻底清空前号单局态，
        # 防止新号读档/进大厅前持续残留旧号的商店、心愿、属性、主角色与训练指令。
        switched = bool(res.get("switched"))
        cur_story_val = self.state.get("cur_story")
        has_active_story = bool(
            (isinstance(cur_story_val, dict) and bool(cur_story_val))
            or (
                isinstance(cur_story_val, (tuple, list))
                and len(cur_story_val) > 0
                and str(cur_story_val[0] or "").strip() not in ("", "unknown")
            )
        )
        has_dirty_run_state = bool(
            self.has_edu_run
            or self.cur_main_actor_id is not None
            or self.last_train_cmds
            or int(self.state.get("gold") or 0) > 0
            or bool(self.state.get("props"))
            or bool(self.state.get("store_items"))
            or bool(self.state.get("active_wish_tasks"))
            or has_active_story
        )
        if (prev_rid and prev_rid != rid) or (switched and has_dirty_run_state):
            self._reset_for_new_run(clear_main_actor=True)

        self.state["active_profile_info"] = dict(info)
        if self._track_profiles:
            try:
                self.state["player_pace_profiles"] = lc.load_account_pace_profiles(
                    base_dir=self._profile_base_dir,
                    my_eid=rid,
                )
            except Exception:
                pass
        if not switched:
            return None
        display_name = str(info.get("display_name") or res.get("role_name") or rname or rid).strip()
        msg = f"已自动切换账号：{display_name}"
        notice = {
            "key": f"profile:{res.get('revision')}:{res.get('profile_id')}",
            "kind": "notice",
            "tag": "账号切换",
            "hud_text": msg,
            "text": msg,
            "level": "info",
            "profile_id": res.get("profile_id"),
            "role_id": rid,
            "display_name": display_name,
            "revision": res.get("revision"),
        }
        self.state["profile_notice"] = dict(notice)
        if not record_events:
            return None
        return {
            "kind": "profile_switched",
            "profile_id": res.get("profile_id"),
            "role_id": rid,
            "display_name": display_name,
            "revision": res.get("revision"),
            "profile_notice": dict(notice),
        }

    def _reset_for_new_run(self, *, clear_main_actor: bool = False) -> None:
        """开新局 (education.cs_start_education) 时彻底清空上一局残留状态（器材映射/哨子事件标记/训次/商店等）。"""
        preserved_aid = None if clear_main_actor else self.cur_main_actor_id
        prev_profile_info = None if clear_main_actor else self.state.get("active_profile_info")
        prev_profile_notice = None if clear_main_actor else self.state.get("profile_notice")
        self.state = lc.make_initial_state()
        if isinstance(prev_profile_info, dict):
            self.state["active_profile_info"] = dict(prev_profile_info)
            if self._track_profiles:
                try:
                    eff_eid = str(prev_profile_info.get("role_id") or "").strip()
                    self.state["player_pace_profiles"] = lc.load_account_pace_profiles(
                        base_dir=self._profile_base_dir,
                        my_eid=eff_eid,
                    )
                except Exception:
                    pass
        else:
            self._refresh_active_profile_info()
        if isinstance(prev_profile_notice, dict):
            self.state["profile_notice"] = dict(prev_profile_notice)
        self.has_edu_run = False
        self.run_ended = False
        if clear_main_actor:
            self.cur_main_actor_id = None
        self._init_visual_mirror_state(preserve_main_actor_id=preserved_aid)
        self._set_train_cmds([])
        self._skill_buf = [""]
        self._edu_buf = ""
        self._partial_line = b""

    def _get_log_dir_mtime(self) -> float:
        try:
            return os.stat(self.log_dir).st_mtime if self.log_dir else -1.0
        except OSError:
            return -1.0

    def _should_scan_latest_log(self, now: float) -> bool:
        if self.fp is None or not self.log_path:
            return True
        if self._dir_scan_interval <= 0.0:
            return True
        cur_mtime = self._get_log_dir_mtime()
        if cur_mtime != self._last_dir_mtime:
            self._last_dir_mtime = cur_mtime
            return True
        return (now - self._last_dir_scan_ts) >= self._dir_scan_interval

    def _is_current_log_truncated_or_replaced(self) -> bool:
        if not self.log_path or self.fp is None:
            return False
        try:
            st = os.stat(self.log_path)
            cur_pos = self.fp.tell()
            if st.st_size < cur_pos:
                return True
            if self._log_inode and st.st_ino and int(st.st_ino) != self._log_inode:
                return True
        except OSError:
            return False
        return False

    def attach_latest(self) -> bool:
        self._last_dir_scan_ts = time.monotonic()
        self._last_dir_mtime = self._get_log_dir_mtime()
        latest = self._find_latest_log()
        if not latest:
            return False
        if self.log_path == latest and self.fp is not None and not self._is_current_log_truncated_or_replaced():
            return True
        self.close()
        self.log_path = latest
        self._role_tracker.reset()
        self._last_applied_role_id = ""
        self._reset_for_new_run(clear_main_actor=True)
        self.recent_lines.clear()
        self.recent_events.clear()
        start_off = self._find_fast_replay_offset(latest)
        if start_off > 0:
            head_ident = extract_last_role_identity_before_offset(latest, start_off)
            head_rid = str(head_ident.get("role_id") or "").strip()
            if head_rid:
                head_rname = str(head_ident.get("role_name") or "").strip()
                self._role_tracker.role_id = head_rid
                if head_rname:
                    self._role_tracker.role_name = head_rname
                    self._role_tracker._verified_names[head_rid] = head_rname
                self._apply_role_identity_event(head_ident, record_events=False)
        self.fp = open(latest, "rb")
        try:
            self._log_inode = int(os.fstat(self.fp.fileno()).st_ino or 0)
        except OSError:
            self._log_inode = 0
        if start_off > 0:
            self.fp.seek(start_off)
            if start_off > 1:
                # 若落在行中则对齐到下一完整行首；若恰好紧跟 b'\n' 则不丢弃锚点行本身
                self.fp.seek(start_off - 1)
                if self.fp.read(1) != b"\n":
                    self.fp.readline()
        # 一次性快进读取历史行，精准恢复当前育成状态（快进时跳过纯 Unity/XLua 堆栈噪声行；末尾未换行残片以原始 bytes 暂存待后续 poll 拼齐，彻底免疫 UTF-8 跨块截断）
        skip_pfx_b = self._FAST_SKIP_PREFIXES_BYTES
        for raw_line in self.fp:
            if not raw_line.endswith(b"\n") and len(self._partial_line) + len(raw_line) < 65536:
                self._partial_line += raw_line
                break
            if not self._edu_buf and not self._skill_buf[0] and self._role_tracker._pending_kind is None:
                if (
                    not raw_line
                    or (raw_line.startswith(skip_pfx_b) and b"_s_set_isOn" not in raw_line)
                    or b"cs_heartbeat" in raw_line
                ):
                    continue
            line = self._decode_log_line(raw_line)
            self._feed_line(line, record_events=False)
        # 冷启动中途续玩兜底：若日志前半段未记录开局，基于 train_counts/exp_round 防止 round 卡在 1
        if int(self.state.get("round", 1) or 1) == 1:
            tc_sum = sum(int(v or 0) for v in (self.state.get("train_counts") or {}).values())
            exp_r = int(self.state.get("exp_round", 0) or 0)
            if tc_sum > 0:
                self.state["round"] = tc_sum + 1
            elif exp_r > 2:
                self.state["round"] = max(2, exp_r - ((exp_r - 1) // 7) * 2)
        return True

    def poll(self, force_dir_scan: bool = False) -> list[dict]:
        """增量读取日志新行（按目录 mtime 变化或 1.5s 兜底自动感知新日志文件，适配 25ms 高频轮询），返回本批捕获的关键事件列表。"""
        now = time.monotonic()
        if force_dir_scan or self._should_scan_latest_log(now):
            self._last_dir_scan_ts = now
            self._last_dir_mtime = self._get_log_dir_mtime()
            latest = self._find_latest_log()
            if latest and latest != self.log_path:
                self.attach_latest()
        if self.fp is not None and self._is_current_log_truncated_or_replaced():
            self.attach_latest()
        if not self.fp:
            return []
        batch_events: list[dict] = []
        while True:
            chunk = self.fp.readline()
            if not chunk:
                break
            if not chunk.endswith(b"\n") and len(self._partial_line) + len(chunk) < 65536:
                # 防止游戏引擎按 4KB/8KB 缓冲块刷新时在行中或 UTF-8 多字节汉字中间截断导致丢字/漏匹配
                self._partial_line += chunk
                break
            raw_line = (self._partial_line + chunk) if self._partial_line else chunk
            self._partial_line = b""
            line = self._decode_log_line(raw_line)
            evs = self._feed_line(line, record_events=True)
            if evs:
                batch_events.extend(evs)
        return batch_events

    def _feed_line(self, line: str, record_events: bool = True) -> list[dict]:
        events: list[dict] = []
        role_ev = self._role_tracker.feed_line(line)
        if role_ev:
            sw_ev = self._apply_role_identity_event(role_ev, record_events=record_events)
            if sw_ev and record_events:
                events.append(sw_ev)
        stripped = line.strip()
        if stripped and any(
            k in stripped
            for k in (
                "[EDU_MODEL]",
                "[UIManager]",
                "[SceneMgr]",
                "[SCENARIO]",
                "request_call:    education.",
                "dispatch:    education.",
            )
        ):
            self.recent_lines.append(stripped[:220])

        # 跟踪剧情加载事件 ID 与名称（同步标记哨子 70/100 熟练度事件与薪火之灯 50/70/100 专属事件已触发）
        if "[EDU_MODEL]_LoadStory:" in line:
            if record_events:
                events.append({
                    "kind": "story_finalize_learn",
                    "post_state": {
                        "ps": int(self.state.get("ps", 0) or 0),
                        "gold": int(self.state.get("gold", 0) or 0),
                        "props": dict(self.state.get("props") or {}),
                        "prop_max": dict(self.state.get("prop_max") or {}),
                    },
                })
            sm = re.search(
                r"\[EDU_MODEL\]_LoadStory:\s+(\d+)\s+([^\t\r\n]+?)(?:\s+new_disable_speed_up=|\s{2,}|$)",
                line,
            )
            if sm:
                apply_load_story_event(self.state, sm.group(1), sm.group(2).strip())

        if record_events and "[SCENARIO]触发事件效果:" in line:
            efm = re.search(r"\[SCENARIO\]触发事件效果:\s*(\d+)", line)
            if efm:
                events.append({"kind": "story_effect_id", "eff_id": int(efm.group(1))})

        if record_events and "[EDU_MODEL]_SwitchState 离开状态:" in line and re.search(r"离开状态:\s+2\b", line):
            events.append({
                "kind": "story_finalize_learn",
                "post_state": {
                    "ps": int(self.state.get("ps", 0) or 0),
                    "gold": int(self.state.get("gold", 0) or 0),
                    "props": dict(self.state.get("props") or {}),
                    "prop_max": dict(self.state.get("prop_max") or {}),
                },
            })

        # 跟踪商店购买、新局重置、平日训练/休息训次推进与关键 RPC 生命周期
        if "request_call:" in line and "education." in line:
            rm_all = re.search(r"(education\.cs_[a-z0-9_]+)", line)
            if rm_all:
                rpc_name = rm_all.group(1)
                if rpc_name == "education.cs_start_education":
                    self._reset_for_new_run()
                    self.has_edu_run = True
                    self.run_ended = False
                    am_start = re.search(r"(?:initactor_cfg_id|actor_cfg_id|actor_id)\s*=\s*(\d+)", line)
                    if am_start:
                        self._set_cur_main_actor_id(int(am_start.group(1)))
                elif rpc_name == "education.cs_edu_initactor_record":
                    if self.has_edu_run:
                        self.run_ended = True
                    am_init = re.search(r"\b(?:initactor_cfg_id|initactor_id|actor_cfg_id)\s*=\s*(\d+)", line)
                    if am_init:
                        self._set_cur_main_actor_id(int(am_init.group(1)))
                elif rpc_name == "education.cs_event_branch":
                    if record_events:
                        bm_ev = re.search(r"branch_idx\s*=\s*(\d+)", line)
                        cur_st_ev = self.state.get("cur_story")
                        if bm_ev and cur_st_ev:
                            sv_ocr_snap = self.state.get("story_visual_ocr")
                            events.append({
                                "kind": "story_branch_chosen",
                                "ev_id": str(cur_st_ev[0]),
                                "ev_name": str(cur_st_ev[1]),
                                "br_idx": bm_ev.group(1),
                                "snap_state": {
                                    "ps": int(self.state.get("ps", 0) or 0),
                                    "gold": int(self.state.get("gold", 0) or 0),
                                    "props": dict(self.state.get("props") or {}),
                                    "prop_max": dict(self.state.get("prop_max") or {}),
                                    "story_visual_ocr": dict(sv_ocr_snap) if isinstance(sv_ocr_snap, dict) else None,
                                },
                            })
                elif rpc_name == "education.cs_buy_edu_item":
                    self.state["store_buy_pending"] = True
                    bm = re.search(r"buy_num\s*=\s*(\d+),\s*store_item_id\s*=\s*(\d+)", line)
                    if bm:
                        iid = int(bm.group(2))
                        self.state["last_store_buy_req"] = {
                            "buy_num": int(bm.group(1)),
                            "store_item_id": iid,
                        }
                        apply_facility_book_purchase(self.state, iid)
                    else:
                        bm_i = re.search(r"store_item_id\s*=\s*(\d+)", line)
                        if bm_i:
                            apply_facility_book_purchase(self.state, int(bm_i.group(1)))
                elif rpc_name == "education.cs_train":
                    self.state["store_buy_pending"] = False
                    self.state["slot_machine_pending"] = False
                    self._set_train_cmds([])
                    cm_t = re.search(r"cmd_idx\s*=\s*(\d+)", line)
                    if cm_t:
                        c_idx = int(cm_t.group(1))
                        if 1 <= c_idx <= 6:
                            self._mark_recent_train_choice(c_idx)
                            self.state["train_counts"][c_idx] = self.state["train_counts"].get(c_idx, 0) + 1
                    self.state["round"] = int(self.state.get("round", 1) or 1) + 1
                elif rpc_name == "education.cs_decide":
                    self.state["store_buy_pending"] = False
                    self.state["slot_machine_pending"] = False
                    if re.search(r"decide_type\s*=\s*2\b", line):
                        self._mark_recent_train_choice(0)
                        self._set_train_cmds([])
                        self.state["round"] = int(self.state.get("round", 1) or 1) + 1
                elif rpc_name == "education.cs_select_edu_slot_machines":
                    self.state["slot_machine_pending"] = True
                elif rpc_name in (
                    "education.cs_match",
                    "education.cs_select_edu_activity",
                    "education.cs_end_education",
                    "education.cs_restore_education",
                ):
                    self.state["store_buy_pending"] = False
                    self.state["slot_machine_pending"] = False
                    if rpc_name == "education.cs_end_education":
                        self.run_ended = True
                        if record_events:
                            events.append({"kind": "edu_settled", "trigger": "cs_end_education"})
                    elif rpc_name == "education.cs_restore_education":
                        self.has_edu_run = True
                        self.run_ended = False
                    if rpc_name != "education.cs_restore_education":
                        self._set_train_cmds([])
                if record_events:
                    events.append({"kind": "rpc", "name": rpc_name})

        # 监听育成正式结算回包（确保正常完赛/提前放弃均将 run_ended 置位，防回大厅后误判仍在局内）
        if "dispatch:" in line and "education.sc_education_result" in line:
            self.run_ended = True
            if record_events:
                events.append({"kind": "edu_settled", "trigger": "sc_education_result"})

        # 监听局外战斗结束信号（竞技场 / 小组杯赛 BO3 / 协会赛 / 圣山模拟战，自动屏蔽育成局内目标赛）
        if "dispatch:" in line:
            if "match_mirror.sc_point_challenge_match_result" in line:
                if record_events:
                    events.append({
                        "kind": "battle_settled",
                        "mode": "holy_mountain",
                        "trigger": "sc_point_challenge_match_result",
                    })
            elif "pvp.cs_challenge_pvp" in line:
                if record_events:
                    events.append({
                        "kind": "battle_settled",
                        "mode": "arena",
                        "trigger": "pvp.cs_challenge_pvp",
                    })
            elif "group_pvp.cs_group_pvp_match" in line or "group_pvp.cs_start_match_round" in line:
                if record_events:
                    events.append({
                        "kind": "battle_settled",
                        "mode": "group_pvp",
                        "trigger": "group_pvp",
                    })
            elif "match.sc_match_result" in line and not (self.has_edu_run and not self.run_ended):
                if record_events:
                    events.append({
                        "kind": "battle_settled",
                        "mode": "pvp",
                        "trigger": "match.sc_match_result",
                    })

        # 监听笔记分解/合成回包（供出 7 阶彩自动入库精准触发）
        if "dispatch:" in line and "note." in line:
            nm_rpc = re.search(
                r"(note\.(?:cs_batch_note_trans_finalactors|cs_compound_note|cs_batch_compound_note))",
                line,
            )
            if nm_rpc and record_events:
                events.append({"kind": "note_rpc", "name": nm_rpc.group(1)})

        # 监听器材与笔记库存变动脏标（供实时提醒与 P1 画面盘点联动）
        if (
            "card." in line
            or "note." in line
            or "gacha_result_view_supactor" in line
            or "edu_end_note_breakdown_view" in line
        ):
            for marker, domain, label in INVENTORY_DIRTY_MARKERS:
                if marker in line:
                    self.inventory_dirty_flags[marker] = {
                        "event": marker,
                        "domain": domain,
                        "label": label,
                        "ts": round(time.time(), 3),
                        "log": os.path.basename(self.log_path or ""),
                    }
                    if record_events:
                        events.append({
                            "kind": "inventory_dirty",
                            "domain": domain,
                            "event": marker,
                            "label": label,
                        })

        # 监听查看他人展示球员 RPC（用于紧随 OpenUIView finalactor_base_info_view_v2 前置识别他人详情）
        if "cs_get_showcase_finalactor_detail" in line:
            self._last_other_detail_rpc_ts = time.monotonic()

        if "[UIManager]BlockInput:" in line:
            bm = re.search(r"BlockInput:\s+(true|false)", line)
            if bm:
                if bm.group(1) == "true":
                    self.state["block_input"] = True
                    self.state["block_input_ts"] = time.time()
                else:
                    self.state["block_input"] = False
                    self.state["block_input_ts"] = 0.0

        if "[UIManager]" in line and "CloseAll" in line:
            self.state["store_buy_pending"] = False
            self.state["slot_machine_pending"] = False
            self.state["block_input"] = False
            self.state["block_input_ts"] = 0.0
            active_vis = self.state.get("active_visual_views")
            prev_vis = list(active_vis) if isinstance(active_vis, (set, list, tuple)) else []
            for flag_key in TRACKED_VISUAL_VIEW_FLAGS.values():
                self.state[flag_key] = False
            self.state["active_visual_views"] = set()
            if record_events:
                for vn_old in prev_vis:
                    events.append({"kind": "view_close", "name": vn_old})
        elif "[UIManager]" in line and ("OpenUIView" in line or "CloseUIView" in line or "HideUIView" in line):
            um = re.search(
                r"(OpenUIView|CloseUIView|HideUIView)(?:</color>|:)?\s+(?:\d+\s+(?:(?:true|false)\s+)?)?((?:ui\.view\.|mini_game\.)[^\s,;\]]+)",
                line,
            )
            if not um:
                um = re.search(r"(OpenUIView|CloseUIView|HideUIView)(?:</color>|:)?\s+([a-zA-Z0-9_.]+)", line)
            if um:
                op, vn = um.group(1), um.group(2).rsplit(".", 1)[-1]
                if vn in ("edu_store_view", "edu_chapter_blizzard_store_view") and op in ("OpenUIView", "CloseUIView", "HideUIView"):
                    self.state["store_buy_pending"] = False
                if vn in ("education_train_view_v3", "edu_chapter_blizzard_train_view") and op == "OpenUIView":
                    self.has_edu_run = True
                    self.run_ended = False
                if vn == "slot_machine_view" and op in ("CloseUIView", "HideUIView"):
                    self.state["slot_machine_pending"] = False
                if vn in TRACKED_VISUAL_VIEW_FLAGS:
                    is_open = (op == "OpenUIView")
                    self.state[TRACKED_VISUAL_VIEW_FLAGS[vn]] = is_open
                    active_vis = self.state.get("active_visual_views")
                    if not isinstance(active_vis, set):
                        active_vis = set()
                        self.state["active_visual_views"] = active_vis
                    if is_open:
                        active_vis.add(vn)
                    else:
                        active_vis.discard(vn)
                if record_events:
                    ev_view: dict = {"kind": "view_open" if op == "OpenUIView" else "view_close", "name": vn}
                    if (
                        op == "OpenUIView"
                        and vn == "finalactor_base_info_view_v2"
                        and (time.monotonic() - self._last_other_detail_rpc_ts) <= 4.0
                    ):
                        ev_view["other_player"] = True
                    events.append(ev_view)
                    if (
                        op == "OpenUIView"
                        and vn == "match_result_main_view"
                        and not (self.has_edu_run and not self.run_ended)
                    ):
                        events.append({
                            "kind": "battle_settled",
                            "mode": "pvp",
                            "trigger": "match_result_main_view",
                        })
        if "[EDU_MODEL]_SwitchState" in line:
            em = re.search(r"进入状态:\s*(\d+)", line)
            if em:
                st_val = int(em.group(1))
                self.state["store_buy_pending"] = False
                if st_val == 5:
                    self.run_ended = True
                elif st_val > 0:
                    self.has_edu_run = True
                    self.run_ended = False
                if st_val != 21:
                    self.state["slot_machine_pending"] = False
                if record_events:
                    events.append({"kind": "state_id", "value": st_val})

        if "[EDU_MODEL] 更新育成数据" in line:
            self._edu_buf = line
        elif self._edu_buf:
            self._edu_buf += line
            if len(self._edu_buf) > 120000:
                self._edu_buf = ""

        ui_res = lc.update_ui_state_from_line(self.state, line, self._skill_buf)
        if self.state.get("ycjm_scene") in ("ycjm01", "ycjm02"):
            self.has_edu_run = True
            self.run_ended = False
        if self.state.get("pre_edu_char_id"):
            self._set_cur_main_actor_id(int(self.state["pre_edu_char_id"]))
        elif self.state.get("main_char_id"):
            self._set_cur_main_actor_id(int(self.state["main_char_id"]))
        elif "education.cs_edu_initactor_record" in line:
            am_any = re.search(r"initactor_cfg_id\s*=\s*(\d+)", line)
            if am_any:
                self._set_cur_main_actor_id(int(am_any.group(1)))
        token_updated = False

        tok = extract_complete_edu_model_token(self._edu_buf, line) if self._edu_buf else None
        if tok:
            self._edu_buf = ""
            prev_exp_round = int(self.state.get("exp_round") or 0)
            lc.update_state_from_token(self.state, tok)
            if not self.run_ended and (
                "experience_round" in tok
                or "train_cmds" in tok
                or "round_type" in tok
            ):
                self.has_edu_run = True
            if self.state.get("pre_edu_char_id"):
                self._set_cur_main_actor_id(int(self.state["pre_edu_char_id"]))
            elif self.state.get("main_char_id"):
                self._set_cur_main_actor_id(int(self.state["main_char_id"]))
            cur_exp_round = int(self.state.get("exp_round") or 0)
            cur_round_type = int(self.state.get("round_type", 1) or 1)
            token_updated = True
            if "edu_store_info" in tok and self.state.get("store_open") is False:
                self.state["store_buy_pending"] = False
            if "train_cmds = {}" in tok:
                self._set_train_cmds([])
            elif cur_round_type == 1 and "train_cmds" in tok:
                cmds = lc.parse_train_cmd_block(tok)
                if len(cmds) == 6:
                    self._set_train_cmds(cmds)
            elif cur_round_type != 1 or (prev_exp_round > 0 and cur_exp_round != prev_exp_round):
                # 跨天推进或切入周末/比赛日而当前包尚未携带新平日 train_cmds 时，清空前一天残留训练面板
                self._set_train_cmds([])

        if record_events and (ui_res.get("changed") or ui_res.get("skill_popup_ready") or token_updated):
            events.append({"kind": "state_changed", "mode": ui_res.get("mode", "")})

        if record_events and events:
            for ev in events:
                self.recent_events.append(ev)
        return events
