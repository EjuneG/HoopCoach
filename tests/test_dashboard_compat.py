#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Dashboard 笔记相性查询模块回归测试：
1. 验证 /api/compatibility 返回完整 38 角色、38×38 关系矩阵、拼音检索词、规则与种马循环数据；
2. 验证 /api/compatibility/note_activation（真实笔记 & 虚拟角色推演）与 note_advisor.evaluate_compatibility() 100% 一致；
3. 验证空笔记池冷启动模式下优雅降级不报错。
"""

import json
import os
import re
import subprocess
import sys
import unittest
import urllib.request
from unittest.mock import patch

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(ROOT_DIR, "src")
TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
for _p in (SRC_DIR, TESTS_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import dashboard_server as ds
from helpers import isolated_dashboard_env, isolated_dashboard_server
import note_advisor as na


class TestDashboardCompatibility(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.engine = ds.DashboardEngine()
        cls.chars, cls.rules, cls.rel_scores, _ = na.load_static_db()
        cls.released_count = sum(1 for c in cls.chars.values() if c.get("released", True))

    def test_compatibility_payload_structure_and_rel_matrix(self) -> None:
        data = self.engine.get_compatibility_data()
        chars = data["characters"]
        self.assertEqual(len(chars), self.released_count)
        self.assertGreaterEqual(len(chars), 39)
        self.assertIn(1036, {c["id"] for c in chars})
        # 每位实装角色都应具备拼音检索词与学校/位置字段
        for c in chars:
            self.assertTrue(c.get("pinyin"), f"缺少拼音检索词: {c['id']} {c['short_name']}")
            self.assertTrue(c.get("pos"), f"缺少位置字段: {c['id']} {c['short_name']}")
        # 抽检关系矩阵与 inheritance_rules.json 零误差一致
        rel_mat = data["rel_scores"]
        self.assertEqual(len(rel_mat), self.released_count)
        for core_id in (1002, 1007, 1030, 1046):
            for partner_id in (1002, 1007, 1011, 1030, 1046):
                expected = 0 if core_id == partner_id else int(self.rel_scores[core_id].get(partner_id, 0))
                self.assertEqual(rel_mat[str(core_id)][str(partner_id)], expected)
        # 规则完备且已移除旧版笨重 breeding / 黄金三角字段
        self.assertGreaterEqual(len(data["rules"]["harmony_levels"]), 6)
        self.assertGreaterEqual(len(data["rules"]["entry_triggers"]), 6)
        self.assertIn("pos_apt", data["rules"])
        self.assertIn("is_empty_pool", data)
        self.assertNotIn("breeding", data)
        for note in (data["own_notes"][:5] + data["borrowed_notes"][:5]):
            self.assertIn("pos_aptitudes", note)
            self.assertIn("cross_pos_codes", note)
            self.assertIn("is_cross_pos_note", note)

    def test_note_activation_matches_evaluate_compatibility(self) -> None:
        # 1. 虚拟角色推演（2★契合）
        res = self.engine.get_note_activation(actor_id=1007, harmony_star=2)
        self.assertTrue(res["ok"])
        self.assertTrue(res["is_virtual"])
        self.assertEqual(len(res["static_rankings"]), self.released_count - 1)
        for item in res["static_rankings"][:5]:
            cid = item["char_id"]
            expected_rel = int(self.rel_scores[cid].get(1007, 0))
            self.assertEqual(item["rel"], expected_rel)
            self.assertEqual(item["harmony_bonus"], 5)
            self.assertEqual(item["single_contrib"], expected_rel + 5)

        # 2. 若本地存在自备笔记，逐条校验返回总相性分与 evaluate_compatibility() 完全一致
        pool = ds._safe_read_json(ds.NOTE_POOL_FILE, {})
        own_notes = list((pool.get("own_notes") or {}).values())
        if own_notes:
            sample = max(own_notes, key=lambda n: int(n.get("score") or 0))
            res_real = self.engine.get_note_activation(note_id=str(sample["note_id"]))
            self.assertTrue(res_real["ok"])
            self.assertFalse(res_real["is_virtual"])
            for act in res_real["own_activations"][:5]:
                p_nid = act["partner"]["note_id"]
                p_note = (pool.get("own_notes") or {}).get(p_nid)
                self.assertIsNotNone(p_note)
                ev = na.evaluate_compatibility(
                    act["char_id"], sample, p_note, self.rel_scores, self.rules
                )
                self.assertEqual(act["total_compat"], ev["total_compat"])
                self.assertEqual(act["rank_name"], ev["rank_name"])
                self.assertEqual(act["learn_times"], ev["learn_times"])

    def test_empty_pool_cold_start_graceful_fallback(self) -> None:
        with patch.object(ds, "NOTE_POOL_FILE", "/nonexistent/empty_note_pool.json"):
            data = self.engine.get_compatibility_data()
            self.assertEqual(len(data["characters"]), self.released_count)
            self.assertEqual(data["own_notes"], [])
            self.assertEqual(data["borrowed_notes"], [])
            self.assertTrue(data["is_empty_pool"])
            self.assertNotIn("breeding", data)

            # CLI / 底层 compute_breeding_cycle_data 仍保持空池优雅降级且不再包含黄金三角
            empty_br = na.compute_breeding_cycle_data(
                self.chars, self.rules, self.rel_scores, {"owned_actors": [], "own_notes": {}, "borrowed_notes": {}}
            )
            self.assertTrue(empty_br["is_empty_pool"])
            self.assertNotIn("triangles", empty_br)
            self.assertGreater(len(empty_br["hub_ranking"]), 0)
            self.assertGreater(len(empty_br["same_pos_loops"]), 0)
            for lp in empty_br["same_pos_loops"]:
                self.assertEqual(lp["status"], "reference")
                self.assertIn(lp["pos"], na.SAME_POS_ORDER)
                self.assertIn(lp["loop_type"], ("mutual_same_pos", "same_pos_core"))
                self.assertIn("托管陪练位建议塞入目标角色", lp["support_tip"])
                self.assertEqual(len(lp["members"]), 3)
                for mem in lp["members"]:
                    self.assertIn("is_same_pos", mem)

            rev = self.engine.get_note_activation(actor_id=1002, harmony_star=0)
            self.assertTrue(rev["ok"])
            self.assertEqual(len(rev["static_rankings"]), self.released_count - 1)

    def test_same_pos_loops_matches_evaluate_compatibility_and_statuses(self) -> None:
        # 1. 空池全图鉴：覆盖全部 5 个位置，逐组逐人核对与 evaluate_compatibility() 零误差一致
        empty_br = na.compute_breeding_cycle_data(
            self.chars, self.rules, self.rel_scores, {"owned_actors": [], "own_notes": {}, "borrowed_notes": {}}
        )
        self.assertTrue(empty_br["is_empty_pool"])
        by_pos = empty_br["same_pos_loops_by_pos"]
        for pos in na.SAME_POS_ORDER:
            self.assertIn(pos, by_pos)
            self.assertGreater(len(by_pos[pos]), 0, f"全图鉴下位置 {pos} 应至少找到 1 组同位刷彩方案")

        def _dummy_note(aid: int) -> dict:
            return {"actor_id": aid, "score": 400, "rank": 6, "harmony_targets": {}}

        for lp in empty_br["same_pos_loops"]:
            self.assertEqual(lp["status"], "reference")
            members = lp["members"]
            self.assertEqual(len(members), 3)
            same_pos_members = [m for m in members if m["is_same_pos"]]
            self.assertGreaterEqual(len(same_pos_members), 2)
            self.assertTrue(any(m["compat_from_others"] >= 30 for m in same_pos_members))

            recomputed = []
            for idx, m in enumerate(members):
                others = [o for oi, o in enumerate(members) if oi != idx]
                ev = na.evaluate_compatibility(
                    m["actor_id"],
                    _dummy_note(others[0]["actor_id"]),
                    _dummy_note(others[1]["actor_id"]),
                    self.rel_scores,
                    self.rules,
                )
                self.assertEqual(m["compat_from_others"], ev["total_compat"])
                recomputed.append(ev["total_compat"])
            self.assertEqual(lp["min_compat"], min(recomputed))
            self.assertEqual(lp["avg_compat"], round(sum(recomputed) / 3.0, 1))
            if lp["loop_type"] == "mutual_same_pos":
                self.assertGreaterEqual(lp["min_compat"], 30)

        # 2. 构造个人池，验证 complete / near / open 状态与服务端 head 头像补全
        # 选出全图鉴第一组 PG / SG / PF 组合，分别构造 3/3 (complete)、2/3 (near)、0/3 (open)
        pg_loop = by_pos["PG"][0]
        sg_loop = by_pos["SG"][0]
        pf_loop = by_pos["PF"][0]
        pg_ids = [m["actor_id"] for m in pg_loop["members"]]
        sg_ids = [m["actor_id"] for m in sg_loop["members"]]
        pf_ids = [m["actor_id"] for m in pf_loop["members"]]

        owned_subset = sorted(set(pg_ids + sg_ids + pf_ids))
        own_notes_map = {}
        # PG 组合全员自备 -> complete
        for aid in pg_ids:
            own_notes_map[f"own_{aid}"] = {
                "note_id": f"own_{aid}",
                "actor_id": aid,
                "actor_name": self.chars[aid]["short_name"],
                "rank": 7,
                "score": 560,
                "harmony_targets": {},
            }
        # PF 组合先只给 2 人自备（排除与 PG 重叠的若存在）-> 精确控制缺失人数
        pf_missing_id = next((aid for aid in pf_ids if aid not in pg_ids), None)
        for aid in pf_ids:
            if aid != pf_missing_id and f"own_{aid}" not in own_notes_map:
                own_notes_map[f"own_{aid}"] = {
                    "note_id": f"own_{aid}",
                    "actor_id": aid,
                    "actor_name": self.chars[aid]["short_name"],
                    "rank": 6,
                    "score": 450,
                    "harmony_targets": {},
                }

        custom_pool = {
            "owned_actors": owned_subset,
            "own_notes": own_notes_map,
            "borrowed_notes": {},
            "min_kept_rank": 5,
        }
        custom_br = na.compute_breeding_cycle_data(self.chars, self.rules, self.rel_scores, custom_pool)
        self.assertFalse(custom_br["is_empty_pool"])
        pg_match = next(
            (lp for lp in custom_br["same_pos_loops_by_pos"]["PG"] if {m["actor_id"] for m in lp["members"]} == set(pg_ids)),
            None,
        )
        self.assertIsNotNone(pg_match)
        self.assertEqual(pg_match["status"], "complete")
        self.assertTrue(all(m["has_own"] and m["own_rank"] == 7 for m in pg_match["members"]))

        if pf_missing_id is not None:
            pf_match = next(
                (lp for lp in custom_br["same_pos_loops_by_pos"]["PF"] if {m["actor_id"] for m in lp["members"]} == set(pf_ids)),
                None,
            )
            self.assertIsNotNone(pf_match)
            self.assertEqual(pf_match["status"], "near")

        # 仅有 1 组且 0 自备但有 owned_actors 时应为 open
        open_pool = {
            "owned_actors": pg_ids,
            "own_notes": {},
            "borrowed_notes": {},
            "min_kept_rank": 5,
        }
        open_br = na.compute_breeding_cycle_data(self.chars, self.rules, self.rel_scores, open_pool)
        self.assertFalse(open_br["is_empty_pool"])
        self.assertGreater(len(open_br["same_pos_loops_by_pos"]["PG"]), 0)
        self.assertEqual(open_br["same_pos_loops_by_pos"]["PG"][0]["status"], "open")

        # 2.5 回归守卫：倒序/重复 owned_actors 不得产出重复三人组
        for pos, raw_ids in (
            ("SF", [1038, 1013, 1001, 1038]),
            ("C", [1024, 1015, 1005, 1005]),
        ):
            unsorted_br = na.compute_breeding_cycle_data(
                self.chars,
                self.rules,
                self.rel_scores,
                {"owned_actors": raw_ids, "own_notes": {}, "borrowed_notes": {}, "min_kept_rank": 5},
            )
            pos_loops = unsorted_br["same_pos_loops_by_pos"][pos]
            member_sets = [frozenset(m["actor_id"] for m in lp["members"]) for lp in pos_loops]
            self.assertEqual(len(member_sets), len(set(member_sets)), f"倒序/重复 owned_actors 在 {pos} 产出重复组合: {pos_loops}")
            self.assertEqual(len(pos_loops), 1, f"{pos} 仅 3 名同位角色时应只产出 1 组唯一闭环")

        # 3. 位置筛选格式化函数验证
        pg_txt = na.format_same_pos_loop_plan(self.chars, self.rules, self.rel_scores, custom_pool, pos_filter="pg")
        self.assertIn("[PG · 控卫]", pg_txt)
        self.assertNotIn("[PF · 大前]", pg_txt)
        self.assertIn("托管陪练位建议塞入目标角色", pg_txt)
        bad_txt = na.format_same_pos_loop_plan(self.chars, self.rules, self.rel_scores, custom_pool, pos_filter="XX")
        self.assertIn("无效的位置参数", bad_txt)

        # 4. 校验 analyze_breeding_cycle 已删黄金三角且不破坏 strategy_planner 枢纽/铺路正则提取
        report = na.analyze_breeding_cycle(self.chars, self.rules, self.rel_scores, custom_pool)
        self.assertNotIn("黄金三角", report)
        try:
            import strategy_planner as sp
        except ImportError:
            sp = None
        if sp is not None:
            hub_ids, _ = sp._extract_breeding_cycle_hub_ids(report, self.chars)
            self.assertGreater(len(hub_ids), 0)

    def test_cross_pos_note_activation_and_note_planner_frontend_contract(self) -> None:
        # 1. 构造野上(PF)携带 SF 2★ 跨位适性的真实笔记，验证后端统一识别与单卡反查跨位匹配
        pf_id = next(cid for cid, c in self.chars.items() if c.get("released", True) and na.normalize_pos_code(c.get("best_pos")) == "PF")
        sf_ids = {cid for cid, c in self.chars.items() if c.get("released", True) and na.normalize_pos_code(c.get("best_pos")) == "SF"}
        self.assertGreater(len(sf_ids), 0)

        cross_note = {
            "note_id": "cross_sf_test_001",
            "actor_id": pf_id,
            "actor_name": self.chars[pf_id]["short_name"],
            "rank": 7,
            "score": 560,
            "entry_num": 12,
            "precision_layer": "log_gt",
            "harmony_targets": {},
            "special_entries": [
                {"entry_id": 208, "type": 3, "name": "小前适性", "star": 2},
            ],
        }
        apt_info = na.extract_note_pos_aptitudes(cross_note, "PF")
        self.assertTrue(apt_info["is_cross_pos_note"])
        self.assertEqual(apt_info["cross_pos_codes"], ["SF"])
        self.assertEqual(apt_info["pos_aptitudes"]["SF"]["star"], 2)

        pool = {
            "owned_actors": [pf_id, *list(sf_ids)[:3]],
            "own_notes": {"cross_sf_test_001": cross_note},
            "borrowed_notes": {},
            "min_kept_rank": 5,
        }
        res = na.compute_single_note_activation_data("cross_sf_test_001", self.chars, self.rules, self.rel_scores, pool)
        self.assertTrue(res["ok"])
        self.assertTrue(res["target_note"]["is_cross_pos_note"])
        self.assertEqual(res["target_note"]["cross_pos_codes"], ["SF"])
        sf_rows = [r for r in res["static_rankings"] if r["char_id"] in sf_ids]
        self.assertGreater(len(sf_rows), 0)
        for row in sf_rows:
            self.assertTrue(row["matches_target_native_pos"])
            self.assertTrue(row["matches_cross_pos_apt"])
            self.assertEqual(row["matched_pos_apt"]["star"], 2)
        non_sf_rows = [r for r in res["static_rankings"] if r["pos"] != "SF"]
        for row in non_sf_rows:
            self.assertFalse(row["matches_cross_pos_apt"])

        # 2. 校验前端笔记规划三子页与去黄金三角静态契约
        with open(os.path.join(ROOT_DIR, "dashboard", "index.html"), encoding="utf-8") as f:
            index_html = f.read()
        with open(os.path.join(ROOT_DIR, "dashboard", "js", "state.js"), encoding="utf-8") as f:
            state_js = f.read()
        with open(os.path.join(ROOT_DIR, "dashboard", "js", "view_compat.js"), encoding="utf-8") as f:
            compat_js = f.read()
        with open(os.path.join(ROOT_DIR, "dashboard", "css", "views_compat.css"), encoding="utf-8") as f:
            compat_css = f.read()

        self.assertIn('>笔记规划<span class="nav-beta-tag">测试版</span></button>', index_html)
        self.assertIn('class="compat-beta-badge"', index_html)
        self.assertNotIn('>相性查询</button>', index_html)
        self.assertIn('id="compat-pane-plan"', index_html)
        self.assertIn('id="compat-pane-breed"', index_html)
        self.assertIn('id="compat-rules-popover"', index_html)
        self.assertNotIn('id="compat-pane-breeding"', index_html)
        self.assertNotIn('compat-mode-desc', index_html)
        self.assertIn('compatSubMode: "plan"', state_js)
        self.assertIn('compatPlanCrossMode: "score"', state_js)
        self.assertIn("compatPlanFocusIds:", state_js)
        self.assertIn("compatPlanHelperOverrides:", state_js)
        self.assertNotIn("compatPlanPosMode", state_js)
        self.assertIn('compatBreedCarrierId:', state_js)
        self.assertIn("renderNoteFarmingPlan", compat_js)
        self.assertIn("renderNoteBreedingAdvisor", compat_js)
        self.assertIn("_rankBreedHelpers", compat_js)
        self.assertIn("_buildHelperPopoverChoices", compat_js)
        self.assertIn("plan-group", compat_js)
        self.assertIn("data-plan-cross", compat_js)
        self.assertIn("plan-helper-popover", compat_js)
        self.assertNotIn("renderCompatBreeding", compat_js)
        self.assertNotIn("plan-sop-list", compat_js)
        self.assertNotIn("Top2 裸分", compat_js)
        self.assertNotIn("父母 A", compat_js)
        self.assertNotIn("想喂下家", compat_js)
        self.assertNotIn("专属契合 (501)", index_html)
        self.assertNotIn(".triangle-grid", compat_css)
        self.assertNotIn(".stepping-list", compat_css)

        # 3. 校验 /api/compatibility 返回的 characters 含 edu_stream（供「刷笔记带谁」按流派快筛）
        payload = self.engine.get_compatibility_data()
        streams = {c.get("edu_stream") for c in payload["characters"] if c.get("edu_stream")}
        self.assertIn("商店流", streams)

    def test_note_advisor_loop_plan_cli_smoke(self) -> None:
        script = os.path.join(SRC_DIR, "note_advisor.py")
        res_all = subprocess.run(
            [sys.executable, script, "--loop-plan"],
            cwd=ROOT_DIR,
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertEqual(res_all.returncode, 0, res_all.stderr)
        self.assertIn("同位闭环刷彩规划器", res_all.stdout)
        self.assertIn("托管陪练位建议塞入目标角色", res_all.stdout)

        res_pg = subprocess.run(
            [sys.executable, script, "--loop-plan", "--pos", "PG"],
            cwd=ROOT_DIR,
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertEqual(res_pg.returncode, 0, res_pg.stderr)
        self.assertIn("[PG · 控卫]", res_pg.stdout)
        self.assertNotIn("[SG · 分卫]", res_pg.stdout)

    def test_http_endpoints_smoke(self) -> None:
        with isolated_dashboard_server(prefix="hc_compat_smoke_") as srv:
            url = srv.url
            with urllib.request.urlopen(f"{url}/api/health", timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                health = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(health["ok"])

            with urllib.request.urlopen(f"{url}/api/compatibility", timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                payload = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(len(payload["characters"]), self.released_count)

            with urllib.request.urlopen(
                f"{url}/api/compatibility/note_activation?actor_id=1007&harmony_star=1",
                timeout=5,
            ) as resp:
                self.assertEqual(resp.status, 200)
                act = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(act["ok"])
                self.assertEqual(act["target_note"]["actor_id"], 1007)
            with urllib.request.urlopen(
                f"{url}/api/compatibility/note_activation?actor_id=1007&harmony_stars=3,1,1",
                timeout=5,
            ) as resp:
                self.assertEqual(resp.status, 200)
                act_multi = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(act_multi["ok"])
                self.assertIn("3★+1★+1★", act_multi["source_tag"])
                masaki_row = next((r for r in act_multi["static_rankings"] if r["char_id"] == 1030), None)
                self.assertIsNotNone(masaki_row)
                self.assertEqual(masaki_row["harmony_stars"], [3, 1, 1])
                self.assertEqual(masaki_row["harmony_bonus"], 14)
                self.assertEqual(masaki_row["single_contrib"], masaki_row["rel"] + 14)

    def test_multi_harmony_entries_stacking_end_to_end(self) -> None:
        """同本笔记携带多条同角色专属契合（如 3★+1★+1★）全链路逐条累加回归守卫。"""
        import cloud_sync
        import note_card_parser as ncp

        # 1. 明文日志 _parse_entries 解析 3★+1★+1★ 真崎契合 + 1★ 龙宫寺契合
        entries_raw = (
            "{entry_id = 501, entry_star_id = 3, entry_type = 5, entry_value = {harmony_initactor = 1030}}, "
            "{entry_id = 501, entry_star_id = 1, entry_type = 5, entry_value = {harmony_initactor = 1030}}, "
            "{entry_id = 501, entry_star_id = 1, entry_type = 5, entry_value = {harmony_initactor = 1030}}, "
            "{entry_id = 501, entry_star_id = 1, entry_type = 5, entry_value = {harmony_initactor = 1002}}"
        )
        parsed = na._parse_entries(entries_raw, {}, self.chars)
        self.assertEqual(parsed["harmony_targets"], {"1030": 3, "1002": 1})
        self.assertEqual(parsed["harmony_entries"], {"1030": [3, 1, 1], "1002": [1]})
        self.assertEqual(parsed["harmony_star"], 3)
        self.assertEqual(parsed["harmony_bonus"], 14)

        # 2. 视觉详情文本 parse_detail_entry_lines 同步累加
        det = ncp.parse_detail_entry_lines(
            ["真崎契合 3★", "真崎契合 1★", "真崎契合 1★", "投射上限 +150"],
            self.chars,
        )
        self.assertEqual(det["harmony_targets"].get("1030"), 3)
        self.assertEqual(det["harmony_entries"].get("1030"), [3, 1, 1])
        self.assertEqual(det["harmony_bonus"], 14)

        # 3. evaluate_compatibility 实算：闪堂(1007, 3★+1★+1★真崎) + 羽濑川(1029, 0★) 练真崎(1030) = 12+14+19 = 45 (极)
        note_shando = {
            "note_id": "990001",
            "actor_id": 1007,
            "actor_name": "闪堂",
            "rank": 7,
            "score": 600,
            "harmony_targets": parsed["harmony_targets"],
            "harmony_entries": parsed["harmony_entries"],
            "cap_bonuses": {},
            "stat_bonuses": {},
        }
        note_hase = {
            "note_id": "990002",
            "actor_id": 1029,
            "actor_name": "羽濑川",
            "rank": 7,
            "score": 766,
            "harmony_targets": {},
            "cap_bonuses": {},
            "stat_bonuses": {},
        }
        ev = na.evaluate_compatibility(1030, note_shando, note_hase, self.rel_scores, self.rules)
        self.assertEqual(ev["r1"], 12)
        self.assertEqual(ev["b1"], 14)
        self.assertEqual(ev["stars1"], [3, 1, 1])
        self.assertEqual(ev["r2"], 19)
        self.assertEqual(ev["total_compat"], 45)
        self.assertEqual(ev["rank_name"], "极")
        self.assertIn("3★+1★+1★(+14)", na.format_harmony_targets(note_shando, self.chars, active_core_id=1030))

        # 4. 旧数据无 harmony_entries 时向后兼容
        legacy_note = {"actor_id": 1020, "actor_name": "佐久间", "rank": 7, "score": 587, "harmony_targets": {"1030": 2}}
        self.assertEqual(na.get_note_harmony_stars(legacy_note, 1030), [2])
        self.assertEqual(na.calc_harmony_bonus(na.get_note_harmony_stars(legacy_note, 1030)), 5)

        # 5. 云同步合并保留多条 harmony_entries 且高星列表不被单星旧卡覆盖
        _, merged = cloud_sync._merge_single_note(
            "990001",
            dict(note_shando, precision_layer="log_gt", last_seen="12_09___00_05_00___log.txt"),
            "v_own_old",
            {"note_id": "v_own_old", "actor_id": 1007, "score": 600, "harmony_targets": {"1030": 3}, "precision_layer": "visual_detail"},
        )
        self.assertEqual(merged["harmony_entries"]["1030"], [3, 1, 1])
        self.assertEqual(merged["harmony_bonus"], 14)

        # 6. harmony_targets 升星纠偏时替换旧最高星而非追加，杜绝 [1] + 3 -> [3, 1] 重复计分
        self.assertEqual(
            na.normalize_harmony_entries({"harmony_entries": {"1006": [1]}, "harmony_targets": {"1006": 3}}),
            {"1006": [3]},
        )
        self.assertEqual(
            na.normalize_harmony_entries({"harmony_entries": {"1006": [2, 1]}, "harmony_targets": {"1006": 3}}),
            {"1006": [3, 1]},
        )
        self.assertEqual(
            na.calc_harmony_bonus(
                na.normalize_harmony_entries({"harmony_entries": {"1006": [1]}, "harmony_targets": {"1006": 2}})["1006"]
            ),
            5,
        )

    def test_superpower_scoring_highlights_and_pruning(self) -> None:
        """验证经理超能力双乘区打分、高亮点显式防吞以及无损剪枝保留 3★ 超能力。"""
        def _mk_note(nid, aid, name, score, sp_star, rank=7, layer="log_gt", harmony=None, cap=None, stat=None):
            sp_entries = [{"entry_id": 201, "name": "控卫适性", "star": 1, "type": 3}]
            if sp_star is not None and sp_star > 0:
                sp_entries.append({"entry_id": 314, "name": "经理的超能力", "star": sp_star, "type": 103})
            return {
                "note_id": str(nid),
                "actor_id": aid,
                "actor_name": name,
                "rank": rank,
                "score": score,
                "precision_layer": layer,
                "harmony_targets": harmony or {},
                "cap_bonuses": cap or {},
                "stat_bonuses": stat or {},
                "special_entries": sp_entries if layer == "log_gt" else [],
            }

        # 1. get_note_superpower_info 三态准确区分：已知 1★/2★/3★、已知 0★、视觉仅正面未知先验、虚拟 0 阶
        sp3 = na.get_note_superpower_info(_mk_note(1, 1030, "真崎", 650, 3))
        sp2 = na.get_note_superpower_info(_mk_note(2, 1030, "真崎", 632, 2))
        sp1 = na.get_note_superpower_info(_mk_note(3, 1007, "闪堂", 587, 1))
        sp0 = na.get_note_superpower_info(_mk_note(4, 1007, "闪堂", 580, 0, layer="log_gt"))
        sp_unk = na.get_note_superpower_info(_mk_note(5, 1009, "克拉丽丝", 600, None, layer="visual_front"))
        sp_virt = na.get_note_superpower_info({"actor_id": 1009, "rank": 0, "score": 0})

        self.assertTrue(sp3["known"] and sp3["star"] == 3)
        self.assertTrue(sp0["known"] and sp0["star"] == 0 and sp0["ev_per_round"] == 0.0)
        self.assertFalse(sp_unk["known"])
        self.assertIsNone(sp_unk["star"])
        self.assertGreater(sp3["ev_per_round"], sp2["ev_per_round"])
        self.assertGreater(sp2["ev_per_round"], sp_unk["ev_per_round"])
        self.assertGreater(sp_unk["ev_per_round"], sp1["ev_per_round"])
        self.assertEqual(sp_virt["ev_per_round"], 0.0)

        # 2. format_note_highlights 不再被排在前面的「控卫适性1★」吞掉「经理的超能力3★」
        n_mzk = _mk_note(10, 1030, "真崎", 650, 3, cap={"101": 157}, stat={"106": 87})
        hl = na.format_note_highlights(n_mzk, [101, 106])
        self.assertIn("✨超能力3★", hl)
        self.assertIn("控卫适性1★", hl)

        # 3. 龙宫寺(1002)：33分优 双彩3★ 应显著反超 40分优 双彩1★
        n_sd_3 = _mk_note(11, 1007, "闪堂", 690, 3, harmony={"1002": 1}, cap={"102": 155}, stat={"102": 86})
        n_sd_1 = _mk_note(12, 1007, "闪堂", 587, 1, harmony={"1002": 2}, cap={"101": 144}, stat={"102": 63})
        n_cl_1 = _mk_note(13, 1009, "克拉丽丝", 565, 1, cap={"101": 164}, stat={"105": 75})
        ev_33_s3 = na.evaluate_compatibility(1002, n_mzk, n_sd_3, self.rel_scores, self.rules, [101, 106])
        ev_40_s1 = na.evaluate_compatibility(1002, n_sd_1, n_cl_1, self.rel_scores, self.rules, [101, 106])
        self.assertEqual(ev_33_s3["total_compat"], 33)
        self.assertEqual(ev_40_s1["total_compat"], 40)
        self.assertGreater(ev_33_s3["eval_score"], ev_40_s1["eval_score"])
        self.assertEqual((ev_33_s3["sp_star_1"], ev_33_s3["sp_star_2"]), (3, 3))

        # 4. _prune_by_actor_star 在同桶拥挤(>12本借用)时不裁掉分数略低但带彩3★超能力的笔记
        borrowed = {}
        for i in range(15):
            borrowed[f"b_{i}"] = _mk_note(
                200 + i, 1007, "闪堂", 610 + i, 1, harmony={"1002": 1}, cap={"101": 150}
            )
        borrowed["b_sp3"] = _mk_note(
            299, 1007, "闪堂", 605, 3, harmony={"1002": 1}, cap={"101": 150}
        )
        pool = {
            "min_kept_rank": 5,
            "owned_actors": [1002, 1030, 1007],
            "own_notes": {"o_1": n_mzk},
            "borrowed_notes": borrowed,
        }
        adv = na.recommend_notes_for_character(1002, self.chars, self.rules, self.rel_scores, pool)
        self.assertTrue(adv["borrow_combos"])
        self.assertEqual(adv["borrow_combos"][0]["note2"]["note_id"], "299")

    def test_position_aptitude_combat_mode_and_cross_position(self):
        """评分模式零漂移、实战模式动态权衡与无损剪枝、跨位解锁优先及正面/日志星级区分。"""
        def _mk_note(
            nid,
            aid,
            name,
            score,
            sp_star=2,
            pos_eid=0,
            pos_star=1,
            pos_sticker="",
            pl="log_gt",
            harmony=None,
            cap=None,
        ):
            se = []
            if sp_star:
                se.append({"entry_id": 314, "name": "经理的超能力", "star": sp_star, "type": 103})
            if pos_eid:
                se.append({"entry_id": pos_eid, "name": "适性", "star": pos_star, "type": 3})
            elif pos_sticker and pl == "visual_front" and pos_star > 0:
                se.append({"name": f"{pos_sticker}适性", "star": pos_star, "type": 3})
            return {
                "note_id": str(nid),
                "actor_id": aid,
                "actor_name": name,
                "rank": 7,
                "score": score,
                "precision_layer": pl,
                "position_sticker": pos_sticker,
                "harmony_targets": harmony or {},
                "cap_bonuses": cap or {"101": 150},
                "stat_bonuses": {"102": 60},
                "special_entries": se,
            }

        # 1. 纯正面位置字母贴纸无判星 (known=False, 15%先验) vs 正面药丸实测判星 (known=True, 兼容历史无entry_id) vs 日志真值
        n_front_unknown = _mk_note(1, 1020, "佐久间", 650, sp_star=0, pos_eid=0, pos_star=0, pos_sticker="PF", pl="visual_front")
        n_front_pill3 = _mk_note(3, 1020, "佐久间", 650, sp_star=0, pos_eid=0, pos_star=3, pos_sticker="PF", pl="visual_front")
        n_log3 = _mk_note(2, 1020, "佐久间", 650, sp_star=2, pos_eid=204, pos_star=3, pos_sticker="PF", pl="log_gt")
        pa_front_unk = na.get_note_position_aptitude(n_front_unknown, "PF")
        pa_front_pill3 = na.get_note_position_aptitude(n_front_pill3, "PF")
        pa_log3 = na.get_note_position_aptitude(n_log3, "PF")
        self.assertTrue(pa_front_unk["has_apt"])
        self.assertFalse(pa_front_unk["known"])
        self.assertIsNone(pa_front_unk["star"])
        self.assertAlmostEqual(pa_front_unk["trig_prob"], na.POS_APT_UNKNOWN_PRIOR_PROB)
        self.assertTrue(pa_front_pill3["has_apt"])
        self.assertTrue(pa_front_pill3["known"])
        self.assertEqual(pa_front_pill3["star"], 3)
        self.assertAlmostEqual(pa_front_pill3["trig_prob"], na.POS_APT_TRIG_PROB[3])
        self.assertTrue(pa_log3["has_apt"])
        self.assertTrue(pa_log3["known"])
        self.assertEqual(pa_log3["star"], 3)
        self.assertAlmostEqual(pa_log3["trig_prob"], na.POS_APT_TRIG_PROB[3])

        # 2. 评分模式零漂移：同一笔记带不带 PF 3★ 在 plan_mode="score" 下 eval_score 严格 0.000 零差
        n_base_a = _mk_note(10, 1030, "真崎", 660, sp_star=2, pos_eid=201, pos_star=1, pos_sticker="PG")
        n_no_pf = _mk_note(11, 1007, "闪堂", 660, sp_star=2, pos_eid=202, pos_star=1, pos_sticker="SG")
        n_with_pf3 = _mk_note(12, 1007, "闪堂", 660, sp_star=2, pos_eid=204, pos_star=3, pos_sticker="PF")
        ev_score_0 = na.evaluate_compatibility(
            1002, n_base_a, n_no_pf, self.rel_scores, self.rules, [101, 102],
            plan_mode="score", target_pos="PF", native_pos="PF",
        )
        ev_score_3 = na.evaluate_compatibility(
            1002, n_base_a, n_with_pf3, self.rel_scores, self.rules, [101, 102],
            plan_mode="score", target_pos="PF", native_pos="PF",
        )
        self.assertEqual(ev_score_0["eval_score"], ev_score_3["eval_score"])
        self.assertEqual(ev_score_3["apt_eval_bonus"], 0.0)

        # 3. 实战模式权衡：高适性微亏面板应胜出；低契合烂卡硬凑适性应被拦截
        n_pf3_slightly_lower = _mk_note(13, 1007, "闪堂", 610, sp_star=2, pos_eid=204, pos_star=3, pos_sticker="PF")
        n_trash_pf1 = _mk_note(14, 1001, "烂卡", 320, sp_star=0, pos_eid=204, pos_star=1, pos_sticker="PF", cap={})
        n_trash_pf1["rank"] = 5
        ev_combat_top = na.evaluate_compatibility(
            1002, n_base_a, n_no_pf, self.rel_scores, self.rules, [101, 102],
            plan_mode="combat", target_pos="PF", native_pos="PF",
        )
        ev_combat_pf3 = na.evaluate_compatibility(
            1002, n_base_a, n_pf3_slightly_lower, self.rel_scores, self.rules, [101, 102],
            plan_mode="combat", target_pos="PF", native_pos="PF",
        )
        ev_combat_trash = na.evaluate_compatibility(
            1002, n_base_a, n_trash_pf1, self.rel_scores, self.rules, [101, 102],
            plan_mode="combat", target_pos="PF", native_pos="PF",
        )
        self.assertGreater(ev_combat_pf3["eval_score"], ev_combat_top["eval_score"])
        self.assertGreater(ev_combat_top["eval_score"], ev_combat_trash["eval_score"])

        # 4. 大池子(>12本借用)无损剪枝：同角色高分无适性卡不会误杀带目标位置适性 3★ 的好友卡
        borrowed = {}
        for i in range(16):
            borrowed[f"b_{i}"] = _mk_note(
                300 + i, 1007, "闪堂", 670 + i, sp_star=2, pos_eid=202, pos_star=1, pos_sticker="SG"
            )
        borrowed["b_pf3"] = _mk_note(
            399, 1007, "闪堂", 620, sp_star=2, pos_eid=204, pos_star=3, pos_sticker="PF"
        )
        # 加一张自备 PF 1★ 用于验证原生实战「🌈 最高冲彩」保底卡与跨位 SG 排序
        n_own_pf1 = _mk_note(401, 1020, "佐久间", 560, sp_star=1, pos_eid=204, pos_star=1, pos_sticker="PF")
        borrowed["b_sg3"] = _mk_note(
            499, 1007, "闪堂", 615, sp_star=2, pos_eid=202, pos_star=3, pos_sticker="SG"
        )
        pool = {
            "min_kept_rank": 5,
            "owned_actors": [1002, 1030, 1020, 1007],
            "own_notes": {"o_1": n_base_a, "o_2": n_own_pf1},
            "borrowed_notes": borrowed,
        }
        adv_combat_pf = na.recommend_notes_for_character(
            1002, self.chars, self.rules, self.rel_scores, pool, plan_mode="combat", target_pos="PF"
        )
        self.assertEqual(adv_combat_pf["borrow_combos"][0]["note2"]["note_id"], "399")
        # 校验账本严格加减守恒
        for cb in adv_combat_pf["borrow_combos"]:
            d = cb["delta_vs_score_top1"]
            self.assertIsNotNone(d)
            self.assertAlmostEqual(
                d["base_delta"] + d["apt_delta"] + d["attr_delta"] + d["skill_delta"],
                d["net_delta"],
                places=1,
            )

        # 5. 跨位模式（龙宫寺 PF 转打 SG）：解锁概率高的 SG 3★ 稳稳压过 0 本高分卡
        adv_cross_sg = na.recommend_notes_for_character(
            1002, self.chars, self.rules, self.rel_scores, pool, plan_mode="combat", target_pos="SG"
        )
        self.assertTrue(adv_cross_sg["is_cross_pos"])
        self.assertEqual(adv_cross_sg["target_pos"], "SG")
        self.assertEqual(adv_cross_sg["borrow_combos"][0]["note2"]["note_id"], "499")
        self.assertGreater(adv_cross_sg["borrow_combos"][0]["p_unlock"], 0.55)

        # 6. DashboardEngine.get_planner 接口透传校验（默认 combat 走综合最优 score，显式 equip_mode 保持向后兼容）
        res_score = self.engine.get_planner(1002, plan_mode="score")
        res_combat_default = self.engine.get_planner(1002, plan_mode="combat")
        res_combat = self.engine.get_planner(1002, plan_mode="combat", equip_mode="pvp_22")
        res_cross = self.engine.get_planner(1002, plan_mode="combat", target_pos="SG", equip_mode="pvp_31")
        self.assertEqual(res_score["plan_mode"], "score")
        self.assertEqual(res_score["equipments"]["mode"], "score")
        self.assertEqual(res_combat_default["plan_mode"], "combat")
        self.assertEqual(res_combat_default["equipments"]["mode"], "score")
        self.assertEqual(res_combat["plan_mode"], "combat")
        self.assertEqual(res_combat["equipments"]["mode"], "pvp_22")
        self.assertFalse(res_combat["is_cross_pos"])
        self.assertEqual(res_cross["plan_mode"], "combat")
        self.assertEqual(res_cross["target_pos"], "SG")
        self.assertTrue(res_cross["is_cross_pos"])
        self.assertEqual(res_cross["equipments"]["mode"], "pvp_31")

    def test_combat_attr_reweighting_and_note_skill_passive_synergy(self):
        """验证 #601 skill_group 解析、实战推荐/被动联动属性重加权、零中心白因子倾斜、技能被动协同与双本同名递减。"""
        # 1. _parse_entries 正确解析 #601 skill_group 为真实技能名、ID 与品质
        raw_entries = (
            "{entry_id = 601, entry_star_id = 3, entry_type = 6, entry_value = {skill_group = 210386}}, "
            "{entry_id = 601, entry_star_id = 2, entry_type = 6, entry_value = {skill_group = 210376}}, "
            "{entry_id = 10021, entry_star_id = 3, entry_type = 4, entry_value = {}}"
        )
        parsed = na._parse_entries(raw_entries, {}, self.chars)
        sk_map = {x["skill_id"]: x for x in parsed["skill_entries"]}
        self.assertIn(210386, sk_map)
        self.assertEqual(sk_map[210386]["name"], "无惧重围")
        self.assertEqual(sk_map[210386]["rarity"], "金")
        self.assertEqual(sk_map[210386]["star"], 3)
        self.assertIn(210376, sk_map)
        self.assertEqual(sk_map[210376]["name"], "看破擅长")
        self.assertEqual(sk_map[210376]["star"], 2)

        def _mk(nid, aid, name, score, cap, stat, skill_entries=None, white_stars=None, sp_star=2, pl="log_gt"):
            se = [{"entry_id": 314, "name": "经理的超能力", "star": sp_star, "type": 103}]
            for eid, st in (white_stars or []):
                se.append({"entry_id": eid, "name": f"白{eid}", "star": st, "type": 4})
            return {
                "note_id": str(nid),
                "actor_id": aid,
                "actor_name": name,
                "rank": 7,
                "score": score,
                "precision_layer": pl,
                "harmony_targets": {},
                "cap_bonuses": cap,
                "stat_bonuses": stat,
                "special_entries": se if pl == "log_gt" else [],
                "skill_entries": list(skill_entries or []),
            }

        # 2. 角色被动联动属性提取（1005 亚理纱 rec=[体能,弹跳]，专属被动猛攻的心得受「意识」影响）
        prof_arisa = na.get_char_combat_attr_profile(1005)
        self.assertIn(106, prof_arisa["extra_passive_ids"])
        self.assertGreaterEqual(prof_arisa["weights"][106], 0.80)
        self.assertIn("后期", prof_arisa["passive_triggers"])

        n_arisa_aware = _mk(1, 1020, "佐久间", 620, cap={"106": 160}, stat={"106": 80})
        n_arisa_dump = _mk(2, 1020, "佐久间", 620, cap={"101": 160}, stat={"101": 80})
        ca_aware = na.calc_note_combat_attr_bonus(n_arisa_aware, prof_arisa)
        ca_dump = na.calc_note_combat_attr_bonus(n_arisa_dump, prof_arisa)
        self.assertGreater(ca_aware["eval_bonus"], ca_dump["eval_bonus"] + 45.0)
        self.assertTrue(any("被动联动·意识" in t for t in ca_aware["tags"]))

        # 3. 白因子零均值倾斜：均匀白因子与正面无白因子均为 0.0，主练集中为正、废属性集中为负
        uniform_w = [(10021, 2), (10024, 2), (10027, 2), (10030, 2), (10033, 2), (10036, 2)]
        rec_w = [(10021, 3), (10024, 1), (10027, 1), (10030, 1), (10033, 1), (10036, 3)]
        dump_w = [(10021, 1), (10024, 3), (10027, 3), (10030, 3), (10033, 3), (10036, 1)]
        prof_ryu = na.get_char_combat_attr_profile(1002)  # 龙宫寺 rec=[投射101, 意识106]
        t_uni = na.calc_note_combat_attr_bonus(_mk(3, 1030, "真崎", 600, {}, {}, white_stars=uniform_w), prof_ryu)["white_tilt"]
        t_front = na.calc_note_combat_attr_bonus(_mk(4, 1030, "真崎", 600, {}, {}, pl="visual_front"), prof_ryu)["white_tilt"]
        t_rec = na.calc_note_combat_attr_bonus(_mk(5, 1030, "真崎", 600, {}, {}, white_stars=rec_w), prof_ryu)["white_tilt"]
        t_dump = na.calc_note_combat_attr_bonus(_mk(6, 1030, "真崎", 600, {}, {}, white_stars=dump_w), prof_ryu)["white_tilt"]
        self.assertAlmostEqual(t_uni, 0.0, places=3)
        self.assertAlmostEqual(t_front, 0.0, places=3)
        self.assertGreater(t_rec, 5.0)
        self.assertLess(t_dump, -5.0)

        # 4. 评分模式零漂移 vs 实战模式推荐属性 + 技能被动协同反超
        n_mzk_base = _mk(10, 1030, "真崎", 640, cap={"101": 160}, stat={"106": 80})
        n_sd_rec_sk = _mk(
            11, 1007, "闪堂", 630, cap={"101": 160}, stat={"106": 80},
            skill_entries=[{"skill_id": 210389, "name": "渐入佳境", "rarity": "金", "star": 2, "type": 6}],
        )
        n_sd_dump_badsk = _mk(
            12, 1007, "闪堂", 630, cap={"103": 160}, stat={"103": 80},
            skill_entries=[{"skill_id": 210286, "name": "速度优势", "rarity": "白", "star": 3, "type": 6}],
        )
        ev_s_a = na.evaluate_compatibility(1002, n_mzk_base, n_sd_rec_sk, self.rel_scores, self.rules, [101, 106], plan_mode="score", native_pos="PF")
        ev_s_b = na.evaluate_compatibility(1002, n_mzk_base, n_sd_dump_badsk, self.rel_scores, self.rules, [101, 106], plan_mode="score", native_pos="PF")
        self.assertEqual(ev_s_a["combat_attr_bonus"], 0.0)
        self.assertEqual(ev_s_a["skill_eval_bonus"], 0.0)
        self.assertEqual(ev_s_b["combat_attr_bonus"], 0.0)
        self.assertEqual(ev_s_b["skill_eval_bonus"], 0.0)

        ev_c_a = na.evaluate_compatibility(1002, n_mzk_base, n_sd_rec_sk, self.rel_scores, self.rules, [101, 106], plan_mode="combat", native_pos="PF")
        ev_c_b = na.evaluate_compatibility(1002, n_mzk_base, n_sd_dump_badsk, self.rel_scores, self.rules, [101, 106], plan_mode="combat", native_pos="PF")
        self.assertGreater(ev_c_a["combat_attr_bonus"], ev_c_b["combat_attr_bonus"] + 50.0)
        self.assertGreater(ev_c_a["skill_eval_bonus"], 20.0)
        self.assertLess(ev_c_b["skill_eval_bonus"], 0.0)
        self.assertGreater(ev_c_a["eval_score"], ev_c_b["eval_score"] + 80.0)

        # 5. 双本同名 #601 技能（无惧重围 + 无惧重围）边际递减守卫（次本 0.20×）
        n_sk_dup1 = _mk(20, 1030, "真崎", 630, cap={"105": 150}, stat={"102": 70}, skill_entries=[{"skill_id": 210386, "name": "无惧重围", "rarity": "金", "star": 2, "type": 6}])
        n_sk_dup2 = _mk(21, 1013, "百目鬼", 630, cap={"105": 150}, stat={"102": 70}, skill_entries=[{"skill_id": 210386, "name": "无惧重围", "rarity": "金", "star": 2, "type": 6}])
        n_sk_none = _mk(22, 1013, "百目鬼", 630, cap={"105": 150}, stat={"102": 70}, pl="visual_front")
        ev_dup = na.evaluate_compatibility(1007, n_sk_dup1, n_sk_dup2, self.rel_scores, self.rules, [102, 105], plan_mode="combat", native_pos="SG")
        ev_one = na.evaluate_compatibility(1007, n_sk_dup1, n_sk_none, self.rel_scores, self.rules, [102, 105], plan_mode="combat", native_pos="SG")
        self.assertTrue(ev_dup["skill_duplicate"])
        self.assertFalse(ev_one["skill_duplicate"])
        self.assertGreater(ev_dup["skill_eval_bonus"], ev_one["skill_eval_bonus"])
        self.assertAlmostEqual(ev_dup["skill_eval_bonus"], round(ev_one["skill_eval_bonus"] * 1.2, 1), delta=0.2)

        # 6. 角色专属被动协同（真崎 + 看破擅长；亚理纱 + 终局磐石；希雅 + 远投擅长严禁误发协同）
        sk_mzk = na.evaluate_note_skill_synergy(
            _mk(30, 1018, "毒岛", 600, {}, {}, skill_entries=[{"skill_id": 210376, "name": "看破擅长", "star": 3, "type": 6}]),
            1030, na.get_char_combat_attr_profile(1030),
        )
        self.assertTrue(sk_mzk["passive_synergy"])
        self.assertGreater(sk_mzk["eval_bonus"], 10.0)

        sk_xiya_bad = na.evaluate_note_skill_synergy(
            _mk(31, 1001, "澪奈", 600, {}, {}, skill_entries=[{"skill_id": 210296, "name": "远投擅长", "star": 3, "type": 6}]),
            1046, na.get_char_combat_attr_profile(1046),
        )
        self.assertFalse(sk_xiya_bad["passive_synergy"])
        self.assertLess(sk_xiya_bad["eval_bonus"], -10.0)

        # 6b. Issue #29 回归：笔记含未收录于 skill_catalog.json 的未知 skill_id 时不抛 KeyError('star')，
        #     且 >12 本借用池进入 _prune_by_actor_star 剪枝与混存已知/未知技能时行为稳定
        prof_1045 = na.get_char_combat_attr_profile(1045)
        n_unk_only = _mk(
            32, 1018, "毒岛", 610, {}, {},
            skill_entries=[{"skill_id": 99999999, "name": "技能#99999999", "star": 3, "type": 6}],
        )
        sk_unk = na.evaluate_note_skill_synergy(n_unk_only, 1045, prof_1045)
        self.assertFalse(sk_unk["known"])
        self.assertEqual(sk_unk["eval_bonus"], 0.0)
        self.assertIsNone(sk_unk["primary_skill"])

        n_mix_sk = _mk(
            33, 1018, "毒岛", 610, {}, {},
            skill_entries=[
                {"skill_id": 99999999, "name": "技能#99999999", "star": 3, "type": 6},
                {"skill_id": 210376, "name": "看破擅长", "star": 1, "type": 6},
            ],
        )
        sk_mix = na.evaluate_note_skill_synergy(n_mix_sk, 1030, na.get_char_combat_attr_profile(1030))
        self.assertTrue(sk_mix["known"])
        self.assertIsNotNone(sk_mix["primary_skill"])
        self.assertEqual(sk_mix["primary_skill"]["skill_id"], 210376)

        big_borrow = {
            f"b_{i}": _mk(
                100 + i, 1001 + (i % 5), f"球员{i}", 580 + i, {}, {},
                skill_entries=([{"skill_id": 99999999, "name": "技能#99999999", "star": 2, "type": 6}] if i == 0 else []),
            )
            for i in range(14)
        }
        adv_1045 = na.recommend_notes_for_character(
            1045, self.chars, self.rules, self.rel_scores,
            {"own_notes": {n_sk_dup1["note_id"]: n_sk_dup1}, "borrowed_notes": big_borrow},
            plan_mode="combat",
        )
        self.assertTrue(adv_1045["borrow_combos"])

        # format_note_highlights 遇到缺少 star 字段的特殊词条也不抛 KeyError
        hl = na.format_note_highlights({
            "special_entries": [{"entry_id": 201, "name": "控卫适性", "type": 3}],
        })
        self.assertIn("控卫适性", hl)

        # 7. DashboardEngine.get_planner 实战透传新增字段且账本守恒（使用隔离合成笔记池，兼容无本地 data/note_pool.json 的公开仓 CI）
        import json
        import tempfile
        from unittest.mock import patch

        synthetic_pool = {
            "own_notes": {n_sk_dup1["note_id"]: n_sk_dup1},
            "borrowed_notes": {
                n_sk_dup2["note_id"]: n_sk_dup2,
                n_sk_none["note_id"]: n_sk_none,
            },
        }
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_pool_path = os.path.join(tmp_dir, "note_pool.json")
            with open(tmp_pool_path, "w", encoding="utf-8") as tf:
                json.dump(synthetic_pool, tf, ensure_ascii=False)
            with patch.object(ds, "NOTE_POOL_FILE", tmp_pool_path):
                res_combat = self.engine.get_planner(1005, plan_mode="combat", equip_mode="pvp_22")
        combos = res_combat["notes"]["borrow_combos"]
        self.assertTrue(combos)
        c0 = combos[0]
        self.assertIn("combat_attr_bonus", c0)
        self.assertIn("skill_eval_bonus", c0)
        self.assertIn("skill_primary", c0["note1"])
        d0 = c0["delta_vs_score_top1"]
        self.assertIsNotNone(d0)
        self.assertAlmostEqual(d0["base_delta"] + d0["apt_delta"] + d0["attr_delta"] + d0["skill_delta"], d0["net_delta"], places=1)

    def test_compatibility_data_cache_hit_invalidation_and_mutation_isolation(self) -> None:
        """验证 DashboardEngine.get_compatibility_data() 指纹缓存命中、隔离防污染与双路径失效。"""
        import json
        import tempfile
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as tmp:
            pool_path = os.path.join(tmp, "note_pool.json")
            ov_path = os.path.join(tmp, "note_overrides.json")
            runs_path = os.path.join(tmp, "detailed_runs.json")
            with open(runs_path, "w", encoding="utf-8") as f:
                json.dump([], f)
            with open(pool_path, "w", encoding="utf-8") as f:
                json.dump({
                    "owned_actors": [1002, 1007, 1030],
                    "own_notes": {
                        "n1": {
                            "note_id": "n1",
                            "actor_id": 1007,
                            "actor_name": "山堂",
                            "rank": 7,
                            "score": 610,
                            "harmony_targets": {"1002": 2},
                            "cap_bonuses": {"101": 100},
                            "stat_bonuses": {"101": 40},
                        }
                    },
                    "borrowed_notes": {},
                }, f, ensure_ascii=False)

            with (
                patch.object(ds, "NOTE_POOL_FILE", pool_path),
                patch.object(ds, "DETAILED_RUNS_FILE", runs_path),
                patch.object(na, "NOTE_OVERRIDES_FILE", ov_path),
            ):
                eng = ds.DashboardEngine()
                calls = {"n": 0}
                orig_compute = eng._compute_compatibility_data

                def _counting_compute():
                    calls["n"] += 1
                    return orig_compute()

                eng._compute_compatibility_data = _counting_compute

                # 1. 首次冷算，后续命中进程内缓存
                d1 = eng.get_compatibility_data()
                b1 = eng.get_compatibility_json_bytes()
                d2 = eng.get_compatibility_data()
                self.assertEqual(calls["n"], 1)
                self.assertEqual(len(d1["own_notes"]), 1)
                self.assertEqual(d1, d2)
                self.assertEqual(b1, eng.get_compatibility_json_bytes())

                # 2. 原地修改返回 dict 不污染缓存
                d1["characters"].clear()
                d1["own_notes"].clear()
                d3 = eng.get_compatibility_data()
                self.assertEqual(calls["n"], 1)
                self.assertEqual(len(d3["characters"]), self.released_count)
                self.assertEqual(len(d3["own_notes"]), 1)

                # 3. invalidate_caches() 主动失效
                eng.invalidate_caches()
                _ = eng.get_compatibility_data()
                self.assertEqual(calls["n"], 2)

                # 4. 磁盘 NOTE_POOL_FILE 内容变更（size / mtime_ns 变化）自动感知并重算
                with open(pool_path, "w", encoding="utf-8") as f:
                    json.dump({
                        "owned_actors": [1002, 1007, 1030],
                        "own_notes": {
                            "n1": {
                                "note_id": "n1",
                                "actor_id": 1007,
                                "actor_name": "山堂",
                                "rank": 7,
                                "score": 610,
                                "harmony_targets": {"1002": 2},
                                "cap_bonuses": {"101": 100},
                                "stat_bonuses": {"101": 40},
                            },
                            "n2": {
                                "note_id": "n2",
                                "actor_id": 1030,
                                "actor_name": "真崎",
                                "rank": 7,
                                "score": 640,
                                "harmony_targets": {"1002": 3},
                                "cap_bonuses": {"105": 120},
                                "stat_bonuses": {"105": 60},
                            },
                        },
                        "borrowed_notes": {},
                    }, f, ensure_ascii=False)
                d4 = eng.get_compatibility_data()
                self.assertEqual(calls["n"], 3)
                self.assertEqual(len(d4["own_notes"]), 2)

    def test_recommend_and_breeding_fast_path_zero_drift_against_brute_force(self) -> None:
        """验证预提取热点路径在 score/combat/cross-pos 与 breeding 场景下 100% 数值与排序零漂移。"""
        own_notes = {}
        bor_notes = {}
        actors = [1002, 1005, 1007, 1018, 1029, 1030, 1038]
        for idx, aid in enumerate(actors):
            cname = self.chars[aid]["short_name"]
            own_notes[f"own_{idx}_a"] = {
                "note_id": f"own_{idx}_a",
                "actor_id": aid,
                "actor_name": cname,
                "rank": 7,
                "score": 560 + idx * 17,
                "precision_layer": "log_gt",
                "harmony_targets": {"1002": (idx % 3) + 1} if aid != 1002 else {},
                "harmony_entries": {"1002": [(idx % 3) + 1, 1]} if (aid != 1002 and idx % 2 == 0) else {},
                "cap_bonuses": {"101": 80 + idx * 10, "105": 50},
                "stat_bonuses": {"101": 30, "106": 25},
                "special_entries": [
                    {"entry_id": 314, "name": "经理的超能力", "star": (idx % 3) + 1, "type": 1},
                    {"entry_id": 201 + (idx % 5), "name": "适性", "star": (idx % 3) + 1, "type": 3},
                ],
                "skill_entries": (
                    [{"skill_id": 210376, "name": "看破擅长", "star": 2, "type": 6}]
                    if idx % 2 == 0 else []
                ),
            }
            bor_notes[f"bor_{idx}_a"] = {
                "note_id": f"bor_{idx}_a",
                "actor_id": aid,
                "actor_name": cname,
                "rank": 7,
                "score": 590 + idx * 13,
                "friend": f"好友{idx}",
                "precision_layer": "log_gt",
                "harmony_targets": {"1030": (idx % 3) + 1} if aid != 1030 else {},
                "cap_bonuses": {"103": 90, "106": 70},
                "stat_bonuses": {"103": 35, "106": 30},
                "special_entries": [
                    {"entry_id": 314, "name": "经理的超能力", "star": ((idx + 1) % 3) + 1, "type": 1},
                    {"entry_id": 203, "name": "小前适性", "star": (idx % 3) + 1, "type": 3},
                ],
                "skill_entries": (
                    [{"skill_id": 210376, "name": "看破擅长", "star": 1, "type": 6}]
                    if idx % 3 == 0 else []
                ),
            }
        pool = {
            "min_kept_rank": 5,
            "owned_actors": actors,
            "own_notes": own_notes,
            "borrowed_notes": bor_notes,
        }

        def _brute_force_top(core_id: int, plan_mode: str, target_pos: str) -> tuple[list[dict], list[dict]]:
            cobj = self.chars[core_id]
            rec_stats = na.get_char_rec_stat_ids(cobj)
            native_pos = na.normalize_pos_code(cobj.get("best_pos") or "")
            eff_tpos = na.normalize_pos_code(target_pos) if plan_mode == "combat" else native_pos
            if not eff_tpos:
                eff_tpos = native_pos
            is_cross = bool(plan_mode == "combat" and eff_tpos and native_pos and eff_tpos != native_pos)
            own_l = list(own_notes.values())
            bor_l = list(bor_notes.values())

            def _fin(combos: list[dict]) -> list[dict]:
                if not combos:
                    return []
                st1 = max(combos, key=lambda x: (x["base_eval_score"], x["total_compat"], x["avg_note_score"]))
                st1_k = tuple(sorted((str(st1["note1"]["note_id"]), str(st1["note2"]["note_id"]))))
                combos.sort(key=lambda x: (-x["eval_score"], -x["total_compat"], -x["avg_note_score"]))
                sel = list(combos[:5])
                if plan_mode == "combat" and not is_cross and eff_tpos:
                    if not any(int(c.get("pos_apt_count") or 0) >= 2 for c in sel[:3]):
                        floor_b = float(st1["base_eval_score"]) - 320.0
                        duals = [
                            c for c in combos
                            if int(c.get("pos_apt_count") or 0) >= 2
                            and (int(c.get("total_compat") or 0) >= 20 or float(c["base_eval_score"]) >= floor_b)
                            and float(c["base_eval_score"]) >= floor_b - 80.0
                        ]
                        if duals:
                            bd = max(duals, key=lambda x: (x["p_rainbow"], x["combat_eval_score"], x["base_eval_score"]))
                            bdk = tuple(sorted((str(bd["note1"]["note_id"]), str(bd["note2"]["note_id"]))))
                            eidx = next((i for i, c in enumerate(sel) if tuple(sorted((str(c["note1"]["note_id"]), str(c["note2"]["note_id"])))) == bdk), None)
                            if eidx is not None:
                                sel[eidx]["is_max_rainbow_alt"] = True
                            else:
                                bd["is_max_rainbow_alt"] = True
                                sel[-1] = bd
                for c in sel:
                    c.setdefault("is_max_rainbow_alt", False)
                    if plan_mode == "combat":
                        ck = tuple(sorted((str(c["note1"]["note_id"]), str(c["note2"]["note_id"]))))
                        bd = round(float(c["base_eval_score"]) - float(st1["base_eval_score"]), 1)
                        ad = round(float(c["apt_eval_bonus"]) - float(st1["apt_eval_bonus"]), 1)
                        atd = round(float(c.get("combat_attr_bonus") or 0.0) - float(st1.get("combat_attr_bonus") or 0.0), 1)
                        sd = round(float(c.get("skill_eval_bonus") or 0.0) - float(st1.get("skill_eval_bonus") or 0.0), 1)
                        c["delta_vs_score_top1"] = {
                            "is_same_as_score_top1": ck == st1_k,
                            "base_delta": bd,
                            "apt_delta": ad,
                            "attr_delta": atd,
                            "skill_delta": sd,
                            "net_delta": round(bd + ad + atd + sd, 1),
                            "score_top1_eval": st1["base_eval_score"],
                        }
                    else:
                        c["delta_vs_score_top1"] = None
                return sel

            own_c = [
                na.evaluate_compatibility(core_id, own_l[i], own_l[j], self.rel_scores, self.rules, rec_stats, plan_mode=plan_mode, target_pos=eff_tpos, native_pos=native_pos)
                for i in range(len(own_l))
                for j in range(i + 1, len(own_l))
                if int(own_l[i]["actor_id"]) != int(own_l[j]["actor_id"])
            ]
            bor_c = [
                na.evaluate_compatibility(core_id, n1, nb, self.rel_scores, self.rules, rec_stats, plan_mode=plan_mode, target_pos=eff_tpos, native_pos=native_pos)
                for n1 in own_l
                for nb in bor_l
                if int(n1["actor_id"]) != int(nb["actor_id"])
            ]
            return _fin(own_c), _fin(bor_c)

        for cid in (1002, 1005, 1030):
            for mode, tpos in (("score", ""), ("combat", ""), ("combat", "SF")):
                fast_adv = na.recommend_notes_for_character(
                    cid, self.chars, self.rules, self.rel_scores, pool, plan_mode=mode, target_pos=tpos
                )
                bf_own, bf_bor = _brute_force_top(cid, mode, tpos)
                self.assertEqual(fast_adv["pure_own_combos"], bf_own, f"pure_own 漂移: cid={cid} mode={mode} tpos={tpos}")
                self.assertEqual(fast_adv["borrow_combos"], bf_bor, f"borrow 漂移: cid={cid} mode={mode} tpos={tpos}")

        # 共享缓存 vs 无共享缓存的 compute_breeding_cycle_data 结果完全一致
        br_shared = na.compute_breeding_cycle_data(self.chars, self.rules, self.rel_scores, pool)
        self.assertEqual(len(br_shared["hub_ranking"]), len(actors))
        for item in br_shared["hub_ranking"]:
            ref_adv = na.recommend_notes_for_character(item["actor_id"], self.chars, self.rules, self.rel_scores, pool)
            top_own = ref_adv["pure_own_combos"][0] if ref_adv["pure_own_combos"] else None
            self.assertEqual(item["best_2own"]["total_compat"], top_own["total_compat"])

    def test_dashboard_http_server_queue_and_deferred_task_cancellation(self) -> None:
        """验证 DashboardHTTPServer 扩大并发监听队列且停服时自动取消未到期延迟后台任务。"""
        import threading
        import time

        srv = ds.DashboardHTTPServer(("127.0.0.1", 0), ds.make_handler(self.engine, ds.LiveMonitor(self.engine, auto_sync_enabled=False)))
        self.assertGreaterEqual(srv.request_queue_size, 64)
        self.assertTrue(srv.daemon_threads)

        fired_early = threading.Event()
        fired_cancelled = threading.Event()
        srv.schedule_deferred_task(0.02, fired_early.set)
        srv.schedule_deferred_task(0.40, fired_cancelled.set)
        self.assertTrue(fired_early.wait(timeout=1.0), "短延迟任务应正常执行")

        srv.server_close()
        time.sleep(0.45)
        self.assertFalse(fired_cancelled.is_set(), "server_close() 应取消尚未触发的延迟后台任务")

    def test_frontend_startup_decoupling_and_offline_snapshot_lazy_fallback(self) -> None:
        """契约守卫：首屏不无条件预载 snapshot.js 且不阻塞 /api/compatibility，保留离线快照动态降级。"""
        idx_path = os.path.join(ROOT_DIR, "dashboard", "index.html")
        api_path = os.path.join(ROOT_DIR, "dashboard", "js", "api.js")
        with open(idx_path, "r", encoding="utf-8") as f:
            idx_html = f.read()
        with open(api_path, "r", encoding="utf-8") as f:
            api_js = f.read()

        self.assertNotIn('src="data/snapshot.js"', idx_html, "index.html 不应在线无条件预加载 700KB+ snapshot.js")
        self.assertIn('src="js/main.js"', idx_html)
        self.assertRegex(api_js, r"export\s+function\s+ensureOfflineSnapshotLoaded\s*\(")
        self.assertIn("data/snapshot.js", api_js)
        self.assertRegex(api_js, r"export\s+async\s+function\s+ensureCompatDataLoaded\s*\(")

        # 通过正则提取 loadCoreData 的首个 Promise.all(...) 调用参数，验证核心首屏请求不含 /api/compatibility
        m = re.search(
            r"export\s+async\s+function\s+loadCoreData\b[\s\S]*?Promise\.all\(\s*\[(?P<reqs>[\s\S]*?)\]\s*\)",
            api_js,
        )
        self.assertIsNotNone(m, "loadCoreData 应通过 Promise.all 并行拉取核心接口")
        reqs = m.group("reqs")
        self.assertNotIn("/api/compatibility", reqs)
        for endpoint in ("/api/overview", "/api/box", "/api/plans"):
            self.assertIn(endpoint, reqs)

    def test_dashboard_refresh_all_scans_new_completed_runs(self) -> None:
        from test_analyzer_regression import _make_synthetic_run_text

        with isolated_dashboard_env(prefix="hc_compat_refresh_", mock_snapshot=False) as env:
            snap_js = os.path.join(env.dashboard_data_dir, "snapshot.js")
            eng = ds.DashboardEngine()
            eng.set_game_dirs(docs_dir=env.base_dir, log_dir=env.logs_dir)
            self.assertEqual(len(eng.get_overview()["runs"]), 0)

            # 模拟玩家刚打完一局新完赛日志，直接在网页点击『重新加载』(/api/refresh -> engine.refresh_all)
            log_fp = os.path.join(env.logs_dir, "11_28___12_30_00___log.txt")
            with open(log_fp, "w", encoding="utf-8") as f:
                f.write(_make_synthetic_run_text())

            res = eng.refresh_all()
            self.assertTrue(res["ok"])
            self.assertTrue(res["runs_scanned"])
            self.assertEqual(res["new_runs"], 1)
            self.assertEqual(res["runs_total"], 1)
            self.assertEqual(len(eng.get_overview()["runs"]), 1)
            self.assertTrue(os.path.isfile(snap_js))

    def test_guild_empty_sweep_refreshes_compat_and_frontend_guards(self) -> None:
        """Issue #70：0 达标卡权威核销同步刷新 /api/compatibility，且前端指纹含 borrow_sources、compat 重载会清理已删槽位。"""
        import note_advisor as na

        with isolated_dashboard_env(prefix="hc_guild_empty_sweep_") as env:
            with open(env.note_pool_path, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "owned_actors": [1002, 1007],
                        "own_notes": {},
                        "borrowed_notes": {
                            "990001": {
                                "note_id": 990001, "actor_id": 1007, "actor_name": "闪堂",
                                "rank": 7, "score": 650, "friend": "旧协会佬",
                                "borrow_sources": ["guild"], "precision_layer": "log_gt",
                            },
                            "990002": {
                                "note_id": 990002, "actor_id": 1002, "actor_name": "希雅",
                                "rank": 7, "score": 640, "friend": "双栖佬",
                                "borrow_sources": ["friend", "guild"], "precision_layer": "log_gt",
                            },
                        },
                        "archived_ids": [],
                    },
                    f,
                    ensure_ascii=False,
                )
            eng = ds.DashboardEngine()
            before = eng.get_compatibility_data()
            self.assertEqual(len(before["borrowed_notes"]), 2)

            res = na.merge_visual_note_scan(
                [],
                bucket="guild",
                authoritative_sweep=True,
                allow_empty_sweep=True,
                pool_file=env.note_pool_path,
                sweep_date="2027-01-01",
            )
            self.assertTrue(res["ok"])
            self.assertTrue(res["authoritative_sweep"])
            eng.invalidate_caches()
            after = eng.get_compatibility_data()
            self.assertEqual(len(after["borrowed_notes"]), 1)
            self.assertEqual(after["borrowed_notes"][0]["note_id"], "990002")
            self.assertEqual(after["borrowed_notes"][0]["borrow_sources"], ["friend"])

        with open(os.path.join(ROOT_DIR, "dashboard", "js", "api.js"), "r", encoding="utf-8") as f:
            api_js = f.read()
        self.assertIn("borrow_sources", api_js)
        with open(os.path.join(ROOT_DIR, "dashboard", "js", "view_compat.js"), "r", encoding="utf-8") as f:
            compat_js = f.read()
        self.assertIn("_reconcileCompatSlotsWithPool", compat_js)

    def test_snow_exp_note_advisor_dual_track_and_hud_pill(self) -> None:
        """雪原的历练：同档计价 + kind='snow_exp' 双轨标签 + 混搭/纯雪原 HUD 贴纸渲染零异常。"""
        import note_advisor as na

        snow_red_2 = {
            "actor_id": 1037,
            "actor_name": "野上",
            "rank": 6,
            "score": 477,
            "precision_layer": "visual_front",
            "stat_bonuses": {"105": 66},
            "cap_bonuses": {"103": 149},
            "special_entries": [
                {"entry_id": 209, "name": "大前适性", "star": 2, "type": 3},
                {"entry_id": 0, "name": "雪原的历练", "star": 2, "type": 104},
            ],
        }
        snow_rb_3 = {
            "actor_id": 1018,
            "actor_name": "毒岛",
            "rank": 7,
            "score": 660,
            "precision_layer": "visual_detail",
            "special_entries": [
                {"entry_id": 0, "name": "雪原的历练", "star": 3, "type": 104},
            ],
        }
        east_rb_3 = {
            "actor_id": 1012,
            "actor_name": "亚理纱",
            "rank": 7,
            "score": 660,
            "precision_layer": "log_gt",
            "special_entries": [
                {"entry_id": 314, "name": "经理的超能力", "star": 3, "type": 103},
            ],
        }

        info_s2 = na.get_note_superpower_info(snow_red_2)
        self.assertTrue(info_s2["known"])
        self.assertEqual(info_s2["star"], 2)
        self.assertEqual(info_s2["kind"], "snow_exp")
        # 6 阶红 2★ 应与 317 红 2★ 同档计价（180 * 0.63 = 113.4）
        self.assertAlmostEqual(info_s2["ev_per_round"], 113.4, places=1)

        info_s3 = na.get_note_superpower_info(snow_rb_3)
        info_e3 = na.get_note_superpower_info(east_rb_3)
        self.assertEqual(info_s3["kind"], "snow_exp")
        self.assertEqual(info_e3["kind"], "superpower")
        self.assertEqual(info_s3["ev_per_round"], info_e3["ev_per_round"])

        hl_snow = na.format_note_highlights(snow_red_2)
        self.assertIn("❄️雪原2★", hl_snow)
        self.assertNotIn("雪原的历练", hl_snow)  # 不可重复展示
        self.assertIn("大前适性2★", hl_snow)

        self.assertEqual(na._format_combo_superpower_tag(snow_red_2, snow_rb_3), "雪原 2★+3★")
        self.assertEqual(na._format_combo_superpower_tag(east_rb_3, snow_red_2), "超能力3★+雪原2★")
        self.assertEqual(na._format_combo_superpower_tag(east_rb_3, east_rb_3), "超能力 3★+3★")

        # 确认 win_diegetic_hud 渲染纯雪原冰蓝胶囊 & 混搭淡紫胶囊均零异常
        try:
            import win_diegetic_hud as wdh
            if wdh.PIL_AVAILABLE:
                card_img = wdh.render_pregame_card_rgba(
                    {
                        "char_id": 1012,
                        "char_name": "亚理纱",
                        "pos_code": "SG",
                        "pos_cn": "分卫",
                        "rows": [
                            {
                                "kind": "borrow",
                                "primary": True,
                                "badge_text": "借 42·特级",
                                "badge_tone": "orange",
                                "left_name": "野上",
                                "left_score": 477,
                                "right_name": "毒岛",
                                "right_score": 660,
                                "right_is_borrow": True,
                                "friend": "好友A",
                                "superpower": "雪原 2★+3★",
                            },
                            {
                                "kind": "own",
                                "primary": False,
                                "badge_text": "自 38·高级",
                                "badge_tone": "soft_blue",
                                "left_name": "亚理纱",
                                "left_score": 660,
                                "right_name": "野上",
                                "right_score": 477,
                                "right_is_borrow": False,
                                "friend": "",
                                "superpower": "超能力3★+雪原2★",
                            },
                        ],
                    }
                )
                self.assertGreater(card_img.size[0], 200)
        except ImportError:
            pass


if __name__ == "__main__":
    unittest.main()
