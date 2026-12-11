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
import subprocess
import sys
import unittest
import urllib.request
from unittest.mock import patch

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(ROOT_DIR, "src")
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

import dashboard_server as ds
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
        # 规则与黄金三角存在
        self.assertGreaterEqual(len(data["rules"]["harmony_levels"]), 6)
        self.assertGreaterEqual(len(data["rules"]["entry_triggers"]), 6)
        self.assertGreater(len(data["breeding"]["triangles"]), 0)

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
            self.assertTrue(data["breeding"]["is_empty_pool"])
            self.assertGreater(len(data["breeding"]["triangles"]), 0)
            self.assertGreater(len(data["breeding"]["hub_ranking"]), 0)
            self.assertGreater(len(data["breeding"]["same_pos_loops"]), 0)
            for lp in data["breeding"]["same_pos_loops"]:
                self.assertEqual(lp["status"], "reference")
                self.assertIn(lp["pos"], na.SAME_POS_ORDER)
                self.assertIn(lp["loop_type"], ("mutual_same_pos", "same_pos_core"))
                self.assertIn("托管陪练位建议塞入目标角色", lp["support_tip"])
                self.assertEqual(len(lp["members"]), 3)
                for mem in lp["members"]:
                    self.assertIn("head", mem)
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

        # 4. 校验 DashboardEngine.get_compatibility_data() 为 same_pos_loops 成员补全头像
        data = self.engine.get_compatibility_data()
        self.assertIn("same_pos_loops", data["breeding"])
        self.assertGreater(len(data["breeding"]["same_pos_loops"]), 0)
        for lp in data["breeding"]["same_pos_loops"]:
            for mem in lp["members"]:
                self.assertTrue(mem.get("head"), f"缺少头像 URL: {mem}")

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
        server, url, _, _ = ds.start_background_server(port=0)
        try:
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
        finally:
            server.shutdown()
            server.server_close()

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


if __name__ == "__main__":
    unittest.main()
