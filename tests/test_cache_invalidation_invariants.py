#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Task E-2.3 属性单测：多账号 / 换协会 / 半途读档缓存失效不变量全链路验证。

覆盖 7 大核心防串台不变量：
1. `note_visual_cache.json` 跨账号隔离（sync 不灌入副号，clear_visual_notes 不误清主号，box_scanner 不串读）
2. `daily_tracker` 同日/同日志切号借用配额隔离（含增量续读 + 跨号切号清空挂起请求）
3. `LiveLogMirror` 同日志半途切号彻底清空前号单局态 + 同路径日志原地截断/替换自愈
4. `box_scanner`（回放卡 + new_initactor）与 `match_replay_analyzer` 按活跃账号过滤 `ob_*`
5. 直接调用 `profile_store.set_active_profile` 时 `note_advisor`/`equipment_advisor`/`skill_advisor`/`coach_catalogs` 自动失效，且同秒内等长/不等长覆写（`st_mtime_ns + st_size`）精确失效
6. 换协会权威核销软归档后，遇缺 `source_type` 旧日志绝不复活已核销旧协会卡
7. `equipment_advisor.sync_equip_pool(force_rescan=True)` 保留 `visual_borrow_scan` 借用卡，与 `owned_cards` / `borrow_lenders` 保持对称
"""

from __future__ import annotations

import datetime
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

SRC_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

try:
    import box_scanner
except ImportError:  # pragma: no cover - public repo omits private box_scanner
    box_scanner = None  # type: ignore

import coach_catalogs
import daily_tracker
import equipment_advisor as ea
import log_mirror

try:
    import match_replay_analyzer as mra
except ImportError:  # pragma: no cover - public repo omits private match_replay_analyzer
    mra = None  # type: ignore

import note_advisor as na
import profile_store
import skill_advisor as sa
import storage_io


def _write_json(path: str, payload: object) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)


def _write_text(path: str, text: str, dt: datetime.datetime | None = None) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    if dt is not None:
        ts = dt.timestamp()
        os.utime(path, (ts, ts))


class TestCacheInvalidationInvariants(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base_dir = self._tmp.name
        os.makedirs(os.path.join(self.base_dir, "data"), exist_ok=True)
        os.makedirs(os.path.join(self.base_dir, "config"), exist_ok=True)
        self._env_patch = mock.patch.dict(os.environ, {}, clear=False)
        self._env_patch.start()
        os.environ.pop("LQSN_PROFILE", None)
        self._storage_base_patch = mock.patch.object(storage_io, "get_base_dir", return_value=self.base_dir)
        self._storage_base_patch.start()
        self._ps_base_patch = mock.patch.object(profile_store, "get_base_dir", return_value=self.base_dir)
        self._ps_base_patch.start()
        na.invalidate_profile_caches()
        ea.invalidate_profile_caches()
        sa.invalidate_profile_caches()
        coach_catalogs.invalidate_profile_caches()

    def tearDown(self) -> None:
        na.invalidate_profile_caches()
        ea.invalidate_profile_caches()
        sa.invalidate_profile_caches()
        coach_catalogs.invalidate_profile_caches()
        self._ps_base_patch.stop()
        self._storage_base_patch.stop()
        self._env_patch.stop()
        self._tmp.cleanup()

    def _bind_two_profiles(self) -> None:
        profile_store.record_seen_profile("10001", "主号甲", source="log", base_dir=self.base_dir)
        profile_store.record_seen_profile("20002", "副号乙", source="log", base_dir=self.base_dir, auto_switch=False)
        profile_store.set_active_profile("default", base_dir=self.base_dir)

    # ------------------------------------------------------------------
    # 不变量 1：note_visual_cache.json 跨账号读写/清空隔离
    # ------------------------------------------------------------------
    def test_note_visual_cache_isolated_across_profiles(self) -> None:
        self._bind_two_profiles()
        empty_logs = os.path.join(self.base_dir, "empty_logs")
        empty_docs = os.path.join(self.base_dir, "empty_docs")
        os.makedirs(empty_logs, exist_ok=True)
        os.makedirs(empty_docs, exist_ok=True)

        # 主号写入旧版 note_visual_cache.json
        p_vcache = na.get_note_visual_cache_file(ensure_parent=True)
        self.assertEqual(
            os.path.abspath(p_vcache),
            os.path.abspath(os.path.join(self.base_dir, "data", "note_visual_cache.json")),
        )
        _write_json(
            p_vcache,
            {
                "own_notes": {
                    "v_own_1002_660": {
                        "note_id": "v_own_1002_660",
                        "actor_id": 1002,
                        "actor_name": "龙宫寺",
                        "score": 660,
                        "rank": 7,
                        "stat_bonuses": {"101": 60},
                        "cap_bonuses": {},
                    }
                },
                "borrowed_notes": {
                    "v_borrow_1003_610": {
                        "note_id": "v_borrow_1003_610",
                        "actor_id": 1003,
                        "actor_name": "小鸟游",
                        "score": 610,
                        "rank": 7,
                        "friend": "主号好友",
                        "stat_bonuses": {"102": 50},
                        "cap_bonuses": {},
                    }
                },
                "archived_own_keys": [],
                "updated_at": "2027-01-03 00:00:00",
            },
        )

        # 切换到零水印副号执行 sync_note_pool：严禁叠加主号视觉缓存！
        profile_store.set_active_profile("20002", base_dir=self.base_dir)
        s_vcache = na.get_note_visual_cache_file(ensure_parent=True)
        self.assertIn(os.path.join("profiles", "20002"), s_vcache)
        self.assertNotEqual(os.path.abspath(p_vcache), os.path.abspath(s_vcache))

        s_pool = na.sync_note_pool(docs_dir=empty_docs, log_dir=empty_logs)
        self.assertEqual(s_pool.get("own_notes") or {}, {})
        self.assertEqual(s_pool.get("borrowed_notes") or {}, {})

        # 副号写入自己的视觉缓存并执行 clear_visual_notes：绝不可清空主号的 note_visual_cache.json！
        _write_json(
            s_vcache,
            {
                "own_notes": {
                    "v_own_1021_620": {
                        "note_id": "v_own_1021_620",
                        "actor_id": 1021,
                        "actor_name": "千圣",
                        "score": 620,
                        "rank": 7,
                    }
                },
                "borrowed_notes": {},
                "archived_own_keys": [],
            },
        )
        clr = na.clear_visual_notes(bucket="all")
        self.assertTrue(clr.get("ok"))

        with open(p_vcache, "r", encoding="utf-8") as f:
            p_after = json.load(f)
        self.assertIn("v_own_1002_660", p_after.get("own_notes") or {})
        self.assertIn("v_borrow_1003_610", p_after.get("borrowed_notes") or {})

        with open(s_vcache, "r", encoding="utf-8") as f:
            s_after = json.load(f)
        self.assertEqual(s_after.get("own_notes") or {}, {})

        # box_scanner 的 _get_note_visual_cache_file 也必须按激活账号解析（公开仓无 box_scanner 时跳过）
        if box_scanner is not None:
            self.assertEqual(
                os.path.abspath(box_scanner._get_note_visual_cache_file()),
                os.path.abspath(s_vcache),
            )

    # ------------------------------------------------------------------
    # 不变量 2：daily_tracker 同日/同日志切号借用配额隔离
    # ------------------------------------------------------------------
    def test_daily_tracker_isolates_borrow_quota_on_same_day_and_same_log_switch(self) -> None:
        self._bind_two_profiles()
        logs_dir = os.path.join(self.base_dir, "Logs")
        os.makedirs(logs_dir, exist_ok=True)
        _, cur_day_start, _ = daily_tracker.get_game_day_bounds()
        day_dt = cur_day_start + datetime.timedelta(hours=3)
        t_base = cur_day_start + datetime.timedelta(minutes=10)

        def _fmt_ts(offset_min: int) -> str:
            dt_v = t_base + datetime.timedelta(minutes=offset_min)
            return dt_v.strftime("%m-%d %H:%M:%S")

        def _mk_start_pair(offset_min: int, note_src: int, note_eid: int) -> str:
            ts_s = _fmt_ts(offset_min)
            return (
                f"[{ts_s}]:[INFO]    [NETWORK]    request_call:    education.cs_start_education    {{\n"
                f"  borrow_note_eid = {note_eid},\n"
                f"  note_source_type = {note_src},\n"
                f"}}\n"
                f"[{ts_s}]:[INFO]    [NETWORK]    dispatch:    education.cs_start_education    {{ ok = true }}\n"
            )

        # 同一个日志文件内：主号 10001 借满 3 次好友笔记，随后半途切到副号 20002（0 次好友借用，1 次协会借用）
        log_same = (
            f"[{_fmt_ts(0)}]:[INFO]    [NETWORK]    dispatch:    client.sc_enter_game    {{ eid = 10001, uid = 10001 }}\n"
            + _mk_start_pair(5, 1, 50001)
            + _mk_start_pair(15, 1, 50002)
            + _mk_start_pair(25, 1, 50003)
            # 额外模拟 A 号发出开局请求后未回包就切号到 B 号：严禁把 A 号的 pending_manual 算给 B 号！
            + f"[{_fmt_ts(30)}]:[INFO]    [NETWORK]    request_call:    education.cs_start_education    {{ borrow_note_eid = 50004, note_source_type = 1 }}\n"
            + f"[{_fmt_ts(31)}]:[INFO]    [NETWORK]    dispatch:    client.sc_enter_game    {{ eid = 20002, uid = 20002 }}\n"
            + f"[{_fmt_ts(32)}]:[INFO]    [NETWORK]    dispatch:    education.cs_start_education    {{ ok = true }}\n"
            + _mk_start_pair(60, 2, 60001)
        )
        log_path = os.path.join(logs_dir, "01_03___10_00_00___log.txt")
        _write_text(log_path, log_same, t_base + datetime.timedelta(minutes=65))

        # 主号视角：好友 3/3 已满、协会 0/3
        profile_store.set_active_profile("default", base_dir=self.base_dir)
        p_cache = profile_store.get_daily_status_path(base_dir=self.base_dir, ensure_parent=True)
        prog_a = daily_tracker.get_daily_progress(
            logs_dir=logs_dir, cache_file=p_cache, now_dt=day_dt, base_dir=self.base_dir
        )
        self.assertEqual(prog_a["note_borrow"]["friend"]["done"], 3)
        self.assertEqual(prog_a["note_borrow"]["friend"]["remaining"], 0)
        self.assertEqual(prog_a["note_borrow"]["guild"]["done"], 0)
        self.assertEqual(sorted(prog_a["note_borrow"]["borrowed_eids"]), [50001, 50002, 50003])

        # 副号视角：好友 0/3（未被主号耗尽！且未继承 A 号残余 pending_manual）、协会 1/3
        profile_store.set_active_profile("20002", base_dir=self.base_dir)
        s_cache = profile_store.get_daily_status_path(base_dir=self.base_dir, ensure_parent=True)
        prog_b = daily_tracker.get_daily_progress(
            logs_dir=logs_dir, cache_file=s_cache, now_dt=day_dt, base_dir=self.base_dir
        )
        self.assertEqual(prog_b["note_borrow"]["friend"]["done"], 0)
        self.assertEqual(prog_b["note_borrow"]["friend"]["remaining"], 3)
        self.assertEqual(prog_b["note_borrow"]["guild"]["done"], 1)
        self.assertEqual(prog_b["note_borrow"]["borrowed_eids"], [60001])

        # 验证增量追加：同文件末尾为 B 号追加 1 次好友借用，副号增量读后应从 0 -> 1 且不重算 A 号
        with open(log_path, "a", encoding="utf-8") as f:
            f.write(_mk_start_pair(90, 1, 70001))
        ts_new = (t_base + datetime.timedelta(minutes=95)).timestamp()
        os.utime(log_path, (ts_new, ts_new))

        prog_b2 = daily_tracker.get_daily_progress(
            logs_dir=logs_dir, cache_file=s_cache, now_dt=day_dt, base_dir=self.base_dir
        )
        self.assertEqual(prog_b2["note_borrow"]["friend"]["done"], 1)
        self.assertEqual(prog_b2["note_borrow"]["guild"]["done"], 1)
        self.assertEqual(sorted(prog_b2["note_borrow"]["borrowed_eids"]), [60001, 70001])

        # 联动 note_advisor.load_live_note_borrow_quota：零 mock 直接验证读取隔离后的副号配额
        live_q = na.load_live_note_borrow_quota(logs_dir=logs_dir, base_dir=self.base_dir)
        self.assertIsNotNone(live_q)
        self.assertEqual(live_q["note_borrow"]["friend"]["remaining"], 2)

    # ------------------------------------------------------------------
    # 不变量 3：LiveLogMirror 半途切号状态归零 + 同路径日志原地截断自愈
    # ------------------------------------------------------------------
    def test_live_log_mirror_mid_log_account_switch_resets_state_and_handles_truncate(self) -> None:
        self._bind_two_profiles()
        logs_dir = os.path.join(self.base_dir, "Logs")
        os.makedirs(logs_dir, exist_ok=True)
        log_path = os.path.join(logs_dir, "01_03___14_00_00___log.txt")

        part_a = (
            "[01-03 14:00:01]:[INFO]    [NETWORK]    dispatch:    client.sc_enter_game    { eid = 10001, uid = 10001 }\n"
            "[01-03 14:00:02]:[INFO]    [NETWORK]    request_call:    education.cs_start_education    { initactor_cfg_id = 1002 }\n"
            "[01-03 14:00:03]:[INFO]    [EDU_MODEL] 更新育成数据 { chapter_cfg_id = 6, experience_round = 12, round_type = 1, ps = 88, currency_list = { {key = 1, value = 360} }, initactor = { cfg_id = 1002, property_tbl = { [1] = {key = 101, value = 950} } } }\n"
        )
        _write_text(log_path, part_a)

        mirror = log_mirror.LiveLogMirror(logs_dir, dir_scan_interval=0.0, profile_base_dir=self.base_dir)
        try:
            self.assertTrue(mirror.attach_latest())
            self.assertTrue(mirror.has_edu_run)
            self.assertEqual(mirror.cur_main_actor_id, 1002)
            self.assertEqual(int(mirror.state.get("gold") or 0), 360)
            self.assertEqual(int((mirror.state.get("props") or {}).get(101) or 0), 950)

            # 注入额外局内残态字段（商店、心愿、剧情、训练指令）
            mirror.state["store_items"] = [{"id": 31027, "num": 1, "price": 30}]
            mirror.state["active_wish_tasks"] = [{"task_cfg_id": 9001, "status": 1}]
            mirror.state["cur_story"] = {"id": "9101", "name": "A号剧情"}
            mirror.last_train_cmds = [{"idx": 1}]

            # 同文件末尾切号到副号 20002（不发 cs_start_education）
            with open(log_path, "a", encoding="utf-8") as f:
                f.write(
                    "[01-03 14:10:00]:[INFO]    [NETWORK]    dispatch:    client.sc_enter_game    { eid = 20002, uid = 20002 }\n"
                )
            evs = mirror.poll(force_dir_scan=True)
            self.assertTrue(any(e.get("kind") == "profile_switched" and e.get("role_id") == "20002" for e in evs))
            # 断言 A 号单局状态已被彻底清空，且活跃身份已切到 20002
            self.assertFalse(mirror.has_edu_run)
            self.assertIsNone(mirror.cur_main_actor_id)
            self.assertEqual(mirror.last_train_cmds, [])
            self.assertEqual(int(mirror.state.get("gold") or 0), 0)
            self.assertEqual(mirror.state.get("store_items") or [], [])
            self.assertEqual(mirror.state.get("active_wish_tasks") or [], [])
            self.assertEqual(mirror.state.get("cur_story"), ("unknown", "未知事件"))
            self.assertEqual((mirror.state.get("active_profile_info") or {}).get("role_id"), "20002")

            # 原地截断重写同一路径日志文件：poll() 必须自动检测并重置偏移解析新内容
            part_trunc = (
                "[01-03 14:20:00]:[INFO]    [EDU_MODEL] 更新育成数据 { experience_round = 3, currency_list = { {key = 1, value = 125} } }\n"
            )
            with open(log_path, "w", encoding="utf-8") as f:
                f.write(part_trunc)
            mirror.poll(force_dir_scan=False)
            self.assertEqual(int(mirror.state.get("gold") or 0), 125)
            self.assertEqual(int(mirror.state.get("exp_round") or 0), 3)
        finally:
            mirror.close()

    # ------------------------------------------------------------------
    # 不变量 4：box_scanner & match_replay_analyzer 按激活账号隔离 ob_*
    # ------------------------------------------------------------------
    def test_ob_dir_filtering_in_box_scanner_and_match_replay_analyzer(self) -> None:
        if box_scanner is None and mra is None:
            self.skipTest("public repo omits private box_scanner and match_replay_analyzer")
        self._bind_two_profiles()
        docs_root = os.path.join(self.base_dir, "Documents")
        logs_dir = os.path.join(docs_root, "Logs")
        os.makedirs(logs_dir, exist_ok=True)

        # 为 A(10001) 与 B(20002) 分别构造 ob_* 回放与 new_initactor.json
        def _mk_replay(eid: str, char_id: int) -> str:
            rp_file = os.path.join(docs_root, f"ob_{eid}", f"c5cc_{eid}", "20270103", f"{eid}-match.json")
            _write_json(
                rp_file,
                {
                    "pre_match_data": {
                        "meta_data": {
                            "players": [
                                {
                                    "card_cfg_id": char_id,
                                    "score": 12000,
                                    "star": 5,
                                    "property_tbl": [],
                                    "skill_list": [],
                                }
                            ]
                        }
                    }
                },
            )
            _write_json(os.path.join(docs_root, f"ob_{eid}", "new_initactor.json"), {str(char_id): 1})
            return rp_file

        rp_a = _mk_replay("10001", 1002)
        rp_b = _mk_replay("20002", 1021)

        # 切到副号 20002：绝不能混入主号 10001 的回放与角色！
        profile_store.set_active_profile("20002", base_dir=self.base_dir)
        if box_scanner is not None:
            chars_by_id, _, _, _ = box_scanner.load_static_catalogs()

            cards_b = box_scanner._extract_pvp_replay_cards(docs_root, chars_by_id)["cards_by_id"]
            self.assertIn(1021, cards_b)
            self.assertNotIn(1002, cards_b)

            snap_b = box_scanner.build_account_snapshot(
                log_dir=logs_dir,
                out_path=None,
                max_logs=0,
            )
            owned_cids_b = {int(a["char_id"]) for a in (snap_b.get("owned_actors") or [])}
            self.assertIn(1021, owned_cids_b)
            self.assertNotIn(1002, owned_cids_b)

        if mra is not None:
            discovered_b = mra.discover_replay_files(docs_root=docs_root, base_dir=self.base_dir)
            self.assertEqual([os.path.abspath(p) for p in discovered_b], [os.path.abspath(rp_b)])

            # 切回主号 10001：只看主号
            profile_store.set_active_profile("default", base_dir=self.base_dir)
            discovered_a = mra.discover_replay_files(docs_root=docs_root, base_dir=self.base_dir)
            self.assertEqual([os.path.abspath(p) for p in discovered_a], [os.path.abspath(rp_a)])

    # ------------------------------------------------------------------
    # 不变量 5：直接 set_active_profile 自动失效全顾问缓存 + 同秒覆写精度失效
    # ------------------------------------------------------------------
    def test_direct_profile_switch_and_same_second_overwrite_invalidation(self) -> None:
        self._bind_two_profiles()

        # 1) 写入主/副账号不同的 detailed_runs.json，验证 note_advisor listener 已自动注册
        p_runs = profile_store.get_detailed_runs_path(profile_id="default", base_dir=self.base_dir, ensure_parent=True)
        s_runs = profile_store.get_detailed_runs_path(profile_id="20002", base_dir=self.base_dir, ensure_parent=True)
        _write_json(p_runs, [{"run_id": "r_primary_1", "char_id": 1002, "final_rank": 11000}])
        _write_json(s_runs, [{"run_id": "r_second_1", "char_id": 1021, "final_rank": 9500}, {"run_id": "r_second_2", "char_id": 1021, "final_rank": 9800}])

        hints_a = na.get_cached_account_supply_demand_hints(base_dir=self.base_dir)
        self.assertEqual(len(hints_a["runs"]), 1)
        self.assertTrue(na._ACCOUNT_SD_HINTS_CACHE)

        # 直接调用 profile_store.set_active_profile（不经 live_coach / dashboard_server）
        profile_store.set_active_profile("20002", base_dir=self.base_dir)
        # listener 必须已清空 note_advisor 的内存缓存
        self.assertEqual(na._ACCOUNT_SD_HINTS_CACHE, {})
        hints_b = na.get_cached_account_supply_demand_hints(base_dir=self.base_dir)
        self.assertEqual(len(hints_b["runs"]), 2)

        # 2) 验证 equipment_advisor 同秒内不等长覆写（固定同一秒 mtime_ns，仅改内容长度）必定穿透缓存
        s_eq = profile_store.get_equip_pool_path(profile_id="20002", base_dir=self.base_dir, ensure_parent=True)
        _write_json(s_eq, {"owned_cards": {"11001": {"cfg_id": 11001, "level": 30, "awake_level": 0, "break_level": 0}}, "borrowed_cards": {}})
        st1 = os.stat(s_eq)
        _, ep1, _ = ea.load_equip_data()
        self.assertIn("11001", ep1.get("owned_cards") or {})

        # 覆写并强制保持完全相同的 st_mtime_ns，仅改变文件字节数（验证 st_size 参与签名）
        _write_json(
            s_eq,
            {
                "owned_cards": {
                    "11001": {"cfg_id": 11001, "level": 30, "awake_level": 0, "break_level": 0},
                    "11002": {"cfg_id": 11002, "level": 50, "awake_level": 3, "break_level": 3},
                },
                "borrowed_cards": {},
            },
        )
        os.utime(s_eq, ns=(st1.st_atime_ns, st1.st_mtime_ns))
        _, ep2, _ = ea.load_equip_data()
        self.assertIn("11002", ep2.get("owned_cards") or {})

        # 3) 验证 skill_advisor 切号自动失效
        p_np = profile_store.get_note_pool_path(profile_id="default", base_dir=self.base_dir, ensure_parent=True)
        s_np = profile_store.get_note_pool_path(profile_id="20002", base_dir=self.base_dir, ensure_parent=True)
        _write_json(p_np, {"own_notes": {"p_n1": {"actor_id": 1002}}, "borrowed_notes": {}})
        _write_json(s_np, {"own_notes": {"s_n1": {"actor_id": 1021}}, "borrowed_notes": {}})
        self.assertIn("s_n1", sa._load_default_note_pool().get("own_notes") or {})
        profile_store.set_active_profile("default", base_dir=self.base_dir)
        self.assertIn("p_n1", sa._load_default_note_pool().get("own_notes") or {})

    # ------------------------------------------------------------------
    # 不变量 6：换协会权威核销软归档后，遇缺 source_type 旧日志绝不复活
    # ------------------------------------------------------------------
    def test_guild_switch_soft_archived_note_not_resurrected_by_sourceless_old_log(self) -> None:
        pool_file = os.path.join(self.base_dir, "data", "note_pool.json")
        logs_dir = os.path.join(self.base_dir, "Logs")
        empty_docs = os.path.join(self.base_dir, "empty_docs")
        os.makedirs(logs_dir, exist_ok=True)
        os.makedirs(empty_docs, exist_ok=True)

        now_ts = time.time()
        guild_sweep_ts = now_ts - 60.0
        old_log_ts = now_ts - 3600.0

        # 预设状态：玩家已换协会并完成 guild 权威空桶核销，旧协会笔记 88001 进入 soft_archived_borrowed，
        # 且玩家从未扫过好友列表（friend_sweep_ts == 0）
        _write_json(
            pool_file,
            {
                "owned_actors": [1002],
                "own_notes": {},
                "borrowed_notes": {},
                "min_kept_rank": 5,
                "archived_ids": [],
                "scanned_logs": {},
                "dirty_events": [],
                "last_authoritative_sweep_mtime": 0.0,
                "bucket_sweeps": {
                    "guild": {"mtime": guild_sweep_ts, "date": "2027-01-03", "count": 0},
                },
                "soft_archived_borrowed": {
                    "88001": {
                        "archived_at": guild_sweep_ts,
                        "archived_date": "2027-01-03",
                        "reason": "sweep_missing:guild",
                        "note": {
                            "note_id": 88001,
                            "actor_id": 1002,
                            "actor_name": "龙宫寺",
                            "rank": 7,
                            "score": 680,
                            "friend": "旧协会大佬",
                            "borrow_sources": ["guild"],
                        },
                    }
                },
            },
        )

        # 一份早于 guild_sweep_ts 且缺失 source_type / is_friend 的旧格式日志被重扫
        old_log = (
            "[01-03 10:00:00]:[INFO]    [NETWORK]    dispatch:    education.sc_get_borrow_note    {\n"
            "  borrow_note_info = {\n"
            "    friend_eid = 99901,\n"
            '    friend_name = "旧协会大佬",\n'
            "    note_data = {\n"
            "      entries = { [1] = { entry_id = 101, level = 1, type = 1, value = 60 } },\n"
            "      entry_num = 1,\n"
            "      initactor_cfg_id = 1002,\n"
            "      is_locked = false,\n"
            "      mark_type = 0,\n"
            "      note_id = 88001,\n"
            "      note_rank = 7,\n"
            "      note_score = 680,\n"
            "    }\n"
            "  }\n"
            "}\n"
        )
        old_log_path = os.path.join(logs_dir, "01_03___10_00_00___log.txt")
        with open(old_log_path, "w", encoding="utf-8") as f:
            f.write(old_log)
        os.utime(old_log_path, (old_log_ts, old_log_ts))

        res = na.sync_note_pool(docs_dir=empty_docs, log_dir=logs_dir, force_rescan=False)
        self.assertNotIn("88001", res.get("borrowed_notes") or {})
        self.assertIn("88001", res.get("soft_archived_borrowed") or {})

    # ------------------------------------------------------------------
    # 不变量 7：equipment_advisor force_rescan 保留 visual_borrow_scan 对称性
    # ------------------------------------------------------------------
    def test_equipment_force_rescan_preserves_visual_borrow_scan_symmetrically(self) -> None:
        eq_file = profile_store.get_equip_pool_path(profile_id="default", base_dir=self.base_dir, ensure_parent=True)
        empty_logs = os.path.join(self.base_dir, "empty_logs")
        empty_docs = os.path.join(self.base_dir, "empty_docs")
        os.makedirs(empty_logs, exist_ok=True)
        os.makedirs(empty_docs, exist_ok=True)

        _write_json(
            eq_file,
            {
                "schema_version": ea.EQUIP_POOL_SCHEMA_VERSION,
                "owned_cards": {
                    "11001": {
                        "card_id": 0,
                        "cfg_id": 11001,
                        "name": "自有视觉卡",
                        "level": 50,
                        "break_level": 3,
                        "awake_level": 3,
                        "source": "visual_scan",
                        "visual_seen_at": 1700000000.0,
                    },
                    "11002": {
                        "card_id": 999,
                        "cfg_id": 11002,
                        "name": "纯日志旧卡",
                        "level": 30,
                        "break_level": 0,
                        "awake_level": 0,
                        "source": "log",
                    },
                },
                "borrowed_cards": {
                    "12001": {
                        "card_id": 0,
                        "cfg_id": 12001,
                        "name": "视觉借用卡",
                        "level": 50,
                        "break_level": 3,
                        "awake_level": 3,
                        "borrow_friend": "满破大佬",
                        "borrow_friends": ["满破大佬"],
                        "source": "visual_borrow_scan",
                        "visual_seen_at": 1700000000.0,
                    },
                    "12002": {
                        "card_id": 888,
                        "cfg_id": 12002,
                        "name": "纯日志借用旧卡",
                        "level": 40,
                        "break_level": 1,
                        "awake_level": 1,
                        "source": "log",
                    },
                },
                "borrow_lenders": {
                    "12001": [{"lender_name": "满破大佬", "level": 50, "break_level": 3, "awake_level": 3}]
                },
                "scanned_logs": {},
                "dirty_events": [],
                "last_authoritative_sweep_mtime": 1700000000.0,
            },
        )

        res = ea.sync_equip_pool(docs_dir=empty_docs, log_dir=empty_logs, force_rescan=True)
        # 自有与借用视觉卡对称保留，纯日志旧卡在空日志重扫后被清掉
        self.assertIn("11001", res.get("owned_cards") or {})
        self.assertNotIn("11002", res.get("owned_cards") or {})
        self.assertIn("12001", res.get("borrowed_cards") or {})
        self.assertNotIn("12002", res.get("borrowed_cards") or {})
        self.assertIn("12001", res.get("borrow_lenders") or {})


if __name__ == "__main__":
    unittest.main()
