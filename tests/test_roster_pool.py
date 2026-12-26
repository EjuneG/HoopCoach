#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
test_roster_pool.py — 第 1 刀单测：注册球员库真值存储、层 2 零 OCR 回填与日志钩子
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest

SRC_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

import log_mirror as lm
import roster_pool as rp


class TestRosterPoolCore(unittest.TestCase):
    def test_tier_and_cutoff_resolution(self) -> None:
        # 2026-12-24 雪原改版球员总分实机实锤点全覆盖
        score_cases = [
            (17500, "★SSS+"),
            (16750, "★SSS"),
            (16000, "★SS+"),
            (15928, "★SS"),
            (15133, "★S+"),
            (14518, "★S+"),
            (14492, "★S"),
            (13802, "★S"),
            (13724, "★A+"),
            (13642, "★A+"),
            (12307, "★A"),
            (12040, "SSS+"),
            (11500, "SSS+"),
            (11294, "SSS"),
            (10830, "SSS"),
            (10797, "SSS"),
            (10738, "SS+"),
            (10014, "SS+"),
            (9922, "SS"),
            (9012, "SS"),
            (8951, "S+"),
            (8515, "S+"),
            (6762, "S"),
            (5500, "A+"),
            (5499, "A"),
        ]
        for score, expected in score_cases:
            with self.subTest(score=score):
                self.assertEqual(rp.infer_tier_from_score(score), expected)

        # 5 人小队编队总分评级（单人门槛 × 5）
        self.assertEqual(rp.infer_team_tier_from_score(73177), "★S+")
        self.assertEqual(rp.infer_team_tier_from_score(71284), "★S")
        self.assertEqual(rp.infer_team_tier_from_score(69501), "★S")

        # 停扫档位解析
        self.assertEqual(rp.resolve_cutoff_min_score("SS"), 9000)
        self.assertEqual(rp.resolve_cutoff_min_score("SS+"), 10000)
        self.assertEqual(rp.resolve_cutoff_min_score("SSS"), 10750)
        self.assertEqual(rp.resolve_cutoff_min_score("SSS+"), 11500)
        self.assertEqual(rp.resolve_cutoff_min_score("★A"), 12250)
        self.assertEqual(rp.resolve_cutoff_min_score("★S"), 13750)
        self.assertEqual(rp.resolve_cutoff_min_score("CUSTOM", 9200), 9200)

    def test_attr_tier_66_real_samples(self) -> None:
        # 2026-12-26 66 个实拍单项属性样本 66/66 零误差锁死回归
        samples = [
            (826, "A+"),
            (1087, "S"), (1191, "S"),
            (1247, "S+"), (1298, "S+"), (1312, "S+"), (1322, "S+"), (1336, "S+"),
            (1340, "S+"), (1385, "S+"), (1400, "S+"), (1428, "S+"), (1466, "S+"), (1488, "S+"),
            (1536, "SS"), (1569, "SS"), (1583, "SS"), (1609, "SS"), (1618, "SS"), (1638, "SS"),
            (1760, "SS+"), (1766, "SS+"), (1814, "SS+"), (1826, "SS+"), (1827, "SS+"), (1862, "SS+"),
            (1905, "SSS"), (1908, "SSS"), (1920, "SSS"), (1925, "SSS"), (1927, "SSS"), (1932, "SSS"),
            (1939, "SSS"), (1954, "SSS"), (1999, "SSS"), (2019, "SSS"), (2053, "SSS"), (2073, "SSS"),
            (2102, "SSS+"), (2131, "SSS+"), (2132, "SSS+"), (2192, "SSS+"), (2200, "SSS+"),
            (2201, "SSS+"), (2202, "SSS+"), (2215, "SSS+"), (2219, "SSS+"), (2299, "SSS+"),
            (2316, "★G"), (2385, "★G"), (2390, "★G"), (2428, "★G"),
            (2570, "★G+"), (2584, "★G+"), (2615, "★G+"), (2678, "★G+"),
            (3093, "★E"), (3124, "★E"),
            (3247, "★E+"),
            (3401, "★D"),
            (3635, "★C"), (3730, "★C"), (3745, "★C"),
            (3781, "★C+"),
            (4008, "★B"),
            (4487, "★A+"),
        ]
        self.assertEqual(len(samples), 66)
        for val, expected in samples:
            with self.subTest(val=val):
                self.assertEqual(rp.infer_attr_tier(val), expected)

    def test_normalize_roster_card_migrates_legacy_tier(self) -> None:
        # 存量旧 tier（如 12307 旧 SSS、10797 旧 SS+、10383 旧 SS）规范化时自动按新版重算
        c1 = rp.normalize_roster_card({"actor_id": 1041, "score": 12307, "tier": "SSS", "positions": ["PF"]})
        self.assertEqual(c1["tier"], "★A")
        c2 = rp.normalize_roster_card({"actor_id": 1020, "score": 10797, "tier": "SS+", "positions": ["C"]})
        self.assertEqual(c2["tier"], "SSS")
        c3 = rp.normalize_roster_card({"actor_id": 1013, "score": 10383, "tier": "SS", "positions": ["SF"]})
        self.assertEqual(c3["tier"], "SS+")

    def test_python_js_grade_tables_zero_drift(self) -> None:
        import re
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        js_path = os.path.join(root, "dashboard", "js", "utils.js")
        with open(js_path, "r", encoding="utf-8") as f:
            js = f.read()

        def _extract_pairs(const_name: str) -> list[tuple[str, int]]:
            m = re.search(rf"export const {const_name}\s*=\s*\[(.*?)\];", js, re.S)
            self.assertIsNotNone(m, f"{const_name} not found in dashboard/js/utils.js")
            return [(t, int(v)) for t, v in re.findall(r'tier:\s*"([^"]+)",\s*min:\s*(\d+)', m.group(1))]

        js_roster = _extract_pairs("ROSTER_TIER_THRESHOLDS")
        py_roster = [(t, rp.ROSTER_TIER_THRESHOLDS[t]) for t in rp.ROSTER_TIER_ORDER]
        self.assertEqual(js_roster, py_roster)

        js_attr = _extract_pairs("ATTR_TIER_THRESHOLDS")
        py_attr = [(t, rp.ATTR_TIER_THRESHOLDS[t]) for t in rp.ATTR_TIER_ORDER]
        self.assertEqual(js_attr, py_attr)

        m_cut = re.search(r"export const ROSTER_CUTOFF_CHOICES\s*=\s*\[(.*?)\];", js, re.S)
        self.assertIsNotNone(m_cut)
        js_cut = re.findall(r'"([^"]+)"', m_cut.group(1))
        py_cut = [t for t in rp.CUTOFF_TIER_CHOICES if t != "CUSTOM"]
        self.assertEqual(js_cut, py_cut)

    def test_positions_and_card_key(self) -> None:
        self.assertEqual(rp.normalize_positions(["小前", "控卫"]), ["PG", "SF"])
        self.assertEqual(rp.normalize_positions("摇摆人"), ["PG", "SG", "SF"])
        self.assertEqual(rp.make_roster_card_key(1013, 10383, ["控卫", "小前"]), "1013_10383_PG+SF")
        self.assertEqual(rp.make_roster_card_key(1013, 10383, ["控卫", "小前"], slot_hint=1), "1013_10383_PG+SF#1")
        pos, suit = rp.duty_suit_to_positions([1, 2, 3, 4, 0])
        self.assertEqual(pos, ["PG", "SG", "SF", "PF"])
        self.assertEqual(suit, {"PG": "gray", "SG": "purple", "SF": "gold", "PF": "rainbow"})

    def test_filter_display_skill_ids_excludes_talent_nodes_and_auras(self) -> None:
        # 实机 10199 闪堂 skill_cfg_id_list 样例
        raw = [
            6800103, 6400103, 6600102, 6900103, 6500102, 6700101,
            210325, 210427, 210371, 210423, 210386, 210053, 210293,
            1007001, 2007001, 3000016, 700012,
        ]
        filtered = rp.filter_display_skill_ids(raw)
        self.assertEqual(filtered[0], 1007001)
        self.assertEqual(filtered[1], 2007001)
        self.assertEqual(set(filtered[2:]), {210325, 210427, 210371, 210423, 210386, 210053, 210293})
        self.assertEqual(len(filtered), 9)

    def test_layer2_backfill_and_authoritative_sweep_archive(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pool_path = os.path.join(tmp, "roster_pool.json")
            runs_path = os.path.join(tmp, "detailed_runs.json")
            docs_dir = os.path.join(tmp, "Documents")
            replay_dir = os.path.join(docs_dir, "ob_115689", "c5cc_115689")
            os.makedirs(replay_dir, exist_ok=True)
            # 同时建立禁区 K3_PVP_REPLAY，验证绝不触碰
            k3_dir = os.path.join(docs_dir, "ob_115689", "K3_PVP_REPLAY")
            os.makedirs(k3_dir, exist_ok=True)
            with open(os.path.join(k3_dir, "forbidden.json"), "w", encoding="utf-8") as f:
                f.write("{invalid json that must never be touched")

            # 写入 1 份模拟战报回放
            replay_payload = {
                "pre_match_data": {
                    "meta_data": {
                        "players": [
                            {
                                "role_id": 115689,
                                "card_cfg_id": 1007,
                                "rank": 10199,
                                "duty_suit": [1, 2, 1, 0, 0],
                                "property": {
                                    "101": 1585, "102": 2493, "103": 1414,
                                    "104": 1566, "105": 2285, "106": 1628,
                                },
                                "skill_cfg_id_list": [
                                    6800103, 6400103, 210325, 210427, 210371,
                                    210423, 210386, 210053, 210293, 1007001, 2007001, 3000016,
                                ],
                            },
                        ] + [{"role_id": 115689, "card_cfg_id": 0, "rank": 0}] * 4
                        + [{"role_id": 999999, "card_cfg_id": 0, "rank": 0}] * 5
                    }
                }
            }
            with open(os.path.join(replay_dir, "replay_Pvp_vs_test.json"), "w", encoding="utf-8") as f:
                json.dump(replay_payload, f)

            # 写入 1 份模拟手操归档（裸卡六维）
            with open(runs_path, "w", encoding="utf-8") as f:
                json.dump([
                    {
                        "run_id": "run_shantang_10199",
                        "final_rank": 10199,
                        "lineup": "⭐闪堂+真崎/希雅/望月/百目鬼",
                        "ended_at": "12-04 01:49:34",
                        "final_stats": {
                            "101": 1416, "102": 2226, "103": 1263,
                            "104": 1399, "105": 2041, "106": 1454,
                        },
                    }
                ], f, ensure_ascii=False)

            # 第 1 次权威扫：包含 10199 闪堂 + 9900 希雅（稍后模拟被分解）+ 7070 望月（低于 SS 门槛）
            res1 = rp.merge_roster_sweep(
                [
                    {"actor_id": 1007, "score": 10199, "positions": ["摇摆人"], "in_team": True},
                    {"actor_id": 1046, "score": 9900, "positions": ["中锋"], "in_team": False},
                    {"actor_id": 1012, "score": 7070, "positions": ["小前"], "in_team": False},
                ],
                authoritative_sweep=True,
                cutoff_tier="S",
                min_score=6500,
                pool_path=pool_path,
                docs_dir=docs_dir,
                runs_path=runs_path,
            )
            self.assertTrue(res1["ok"])
            self.assertEqual(res1["active_total"], 3)
            shantang = next(c for c in res1["pool"]["active_roster"] if c["actor_id"] == 1007)
            # 裸卡六维取 manual_run，实战六维取 battle_replay，技能 9 条取 battle_replay
            self.assertEqual(shantang["stats_6d"]["101"], 1416)
            self.assertEqual(shantang["stats_source"], "manual_run")
            self.assertEqual(shantang["battle_stats_6d"]["101"], 1585)
            self.assertEqual(len(shantang["skill_ids"]), 9)
            self.assertEqual(shantang["skills_source"], "battle_replay")
            self.assertEqual(shantang["pos_suit"], {"PG": "gray", "SG": "purple", "SF": "gray"})
            self.assertEqual(shantang["completeness"], "full")

            # 第 2 次权威扫（门槛 SS=8500）：9900 希雅已分解消失 → 归档；7070 望月低于 8500 → 安全保留不误删！
            rp.mark_roster_dirty("分解注册球员成笔记", pool_path=pool_path)
            self.assertTrue(rp.load_roster_pool(pool_path)["dirty"])
            res2 = rp.merge_roster_sweep(
                [
                    {"actor_id": 1007, "score": 10199, "positions": ["摇摆人"], "in_team": True},
                ],
                authoritative_sweep=True,
                cutoff_tier="SS",
                min_score=8500,
                pool_path=pool_path,
                docs_dir=docs_dir,
                runs_path=runs_path,
            )
            self.assertEqual(res2["archived"], 1)
            self.assertFalse(res2["pool"]["dirty"])
            active_ids = {(c["actor_id"], c["score"]) for c in res2["pool"]["active_roster"]}
            archived_ids = {(c["actor_id"], c["score"]) for c in res2["pool"]["archived_roster"]}
            self.assertIn((1007, 10199), active_ids)
            self.assertIn((1012, 7070), active_ids)
            self.assertIn((1046, 9900), archived_ids)

    def test_upsert_detail_preserves_in_team_and_merges_skills(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pool_path = os.path.join(tmp, "roster_pool.json")
            rp.merge_roster_sweep(
                [{"actor_id": 1009, "score": 10035, "positions": ["PG"], "in_team": True}],
                authoritative_sweep=False,
                pool_path=pool_path,
                auto_backfill=False,
            )
            # 详情页补全第一屏技能
            r1 = rp.upsert_roster_detail(
                {
                    "actor_id": 1009,
                    "score": 10035,
                    "positions": ["控卫"],
                    "pos_suit": {"PG": "purple"},
                    "stats_6d": {"101": 1462, "102": 1427, "103": 1451, "104": 1438, "105": 1989, "106": 1918},
                    "skill_ids": [1009001, 2009001, 210245],
                    "skills_source": "visual_detail",
                    "stats_source": "visual_detail",
                },
                pool_path=pool_path,
                auto_backfill=False,
            )
            self.assertEqual(r1["action"], "updated")
            self.assertTrue(r1["changed"])
            self.assertTrue(r1["card"]["in_team"])
            self.assertEqual(r1["card"]["completeness"], "full")

            # 详情页滚屏增量补全第二屏技能
            r2 = rp.upsert_roster_detail(
                {
                    "actor_id": 1009,
                    "score": 10035,
                    "positions": ["控卫"],
                    "skill_ids": [210245, 210360, 210377, 210418, 210423],
                    "skills_source": "visual_detail",
                },
                pool_path=pool_path,
                auto_backfill=False,
            )
            self.assertEqual(r2["action"], "updated")
            self.assertTrue(r2["changed"])
            self.assertEqual(len(r2["card"]["skill_ids"]), 7)
            self.assertIn(210423, r2["card"]["skill_ids"])

            # 重复读取已完整录过的同卡（含同源六维偶发 OCR 微抖动）应判定为无实质变化且不写盘
            mtime_before = os.path.getmtime(pool_path)
            r3 = rp.upsert_roster_detail(
                {
                    "actor_id": 1009,
                    "score": 10035,
                    "positions": ["控卫"],
                    "pos_suit": {"PG": "purple"},
                    "stats_6d": {"101": 1468, "102": 1427, "103": 1451, "104": 1438, "105": 1989, "106": 1918},
                    "skill_ids": [1009001, 2009001, 210245],
                    "skills_source": "visual_detail",
                    "stats_source": "visual_detail",
                },
                pool_path=pool_path,
                auto_backfill=False,
            )
            self.assertTrue(r3["ok"])
            self.assertEqual(r3["action"], "unchanged")
            self.assertFalse(r3["changed"])
            self.assertEqual(r3["card"]["stats_6d"]["101"], 1462)
            self.assertEqual(os.path.getmtime(pool_path), mtime_before)

    def test_log_mirror_roster_views_and_dirty_markers(self) -> None:
        mirror = lm.LiveLogMirror(log_dir=".")
        evs = []
        evs.extend(mirror._feed_line("[UIManager] OpenUIView ui.view.card.finalactor.finalactor_select_list_view_v2"))
        self.assertTrue(mirror.state["in_roster_list_view"])
        self.assertTrue(mirror.is_in_any_roster_view())

        evs.extend(mirror._feed_line("[UIManager] OpenUIView ui.view.card.finalactor.finalactor_base_info_view_v2"))
        self.assertTrue(mirror.state["in_roster_detail_view"])

        evs.extend(mirror._feed_line("dispatch: card.sc_add_finalactor {...}"))
        evs.extend(mirror._feed_line("dispatch: note.cs_batch_note_trans_finalactors {...}"))
        evs.extend(mirror._feed_line("dispatch: card.cs_multi_finalactor_group {...}"))
        dirty_domains = [e["domain"] for e in evs if e.get("kind") == "inventory_dirty"]
        self.assertEqual(dirty_domains.count("roster"), 3)

        evs.extend(mirror._feed_line("[UIManager] CloseUIView ui.view.card.finalactor.finalactor_base_info_view_v2"))
        self.assertFalse(mirror.state["in_roster_detail_view"])

        # 查看他人展示球员：先收到 cs_get_showcase_finalactor_detail 再 OpenUIView，应带 other_player=True
        evs_other = []
        evs_other.extend(mirror._feed_line(
            "[NETWORK] request_call: role_info_sync.cs_get_showcase_finalactor_detail {card_id = 123, target_uid = 521244}"
        ))
        evs_other.extend(mirror._feed_line(
            "[UIManager] OpenUIView 889358 true ui.view.card.finalactor.finalactor_base_info_view_v2"
        ))
        open_ev = next(e for e in evs_other if e.get("kind") == "view_open")
        self.assertTrue(open_ev.get("other_player"))

    def test_archive_and_restore_roster_cards(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pool_path = os.path.join(tmp, "roster_pool.json")
            rp.merge_roster_sweep(
                [
                    {"actor_id": 1002, "score": 9939, "positions": ["PF"], "in_team": True},
                    {"actor_id": 1002, "score": 9662, "positions": ["PF"], "in_team": False},
                    {"actor_id": 1002, "score": 9407, "positions": ["PF"], "in_team": False},
                ],
                authoritative_sweep=False,
                pool_path=pool_path,
                auto_backfill=False,
            )

            # 1. 批量归档两张已分解卡
            arch = rp.archive_roster_cards(
                ["1002_9662_PF", "1002_9407_PF"],
                reason="manual_decomposed",
                pool_path=pool_path,
            )
            self.assertTrue(arch["ok"])
            self.assertEqual(arch["archived_count"], 2)
            self.assertEqual(arch["active_total"], 1)

            summary = rp.summarize_roster_pool(pool_path=pool_path)
            self.assertEqual(summary["counts"]["active"], 1)
            self.assertEqual(summary["counts"]["archived"], 2)
            self.assertEqual(len(summary["archived_cards"]), 2)
            self.assertTrue(all(c["archived"] for c in summary["archived_cards"]))
            self.assertEqual(summary["archived_cards"][0]["archive_reason"], "manual_decomposed")

            # 2. 一键还原其中一张卡回现存球员库
            rest = rp.restore_roster_card("1002_9662_PF", pool_path=pool_path)
            self.assertTrue(rest["ok"])
            self.assertTrue(rest["restored"])
            self.assertEqual(rest["restored_count"], 1)
            self.assertEqual(rest["active_total"], 2)
            self.assertEqual(rest["archived_total"], 1)
            self.assertNotIn("archived_at", rest["card"])

            # 2b. 再次批量归档两张后，批量一键撤销还原全部两张
            arch2 = rp.archive_roster_cards(
                ["1002_9662_PF", "1002_9939_PF"],
                reason="manual_decomposed",
                pool_path=pool_path,
            )
            self.assertTrue(arch2["ok"])
            self.assertEqual(arch2["active_total"], 0)
            self.assertEqual(arch2["archived_total"], 3)

            rest_batch = rp.restore_roster_cards(
                ["1002_9662_PF", "1002_9939_PF"],
                pool_path=pool_path,
            )
            self.assertTrue(rest_batch["ok"])
            self.assertEqual(rest_batch["restored_count"], 2)
            self.assertEqual(rest_batch["active_total"], 2)
            self.assertEqual(rest_batch["archived_total"], 1)

            # 3. 归档/还原不存在的卡应优雅返回 ok=False
            bad_a = rp.archive_roster_cards("9999_1000_PG", pool_path=pool_path)
            self.assertFalse(bad_a["ok"])
            bad_r = rp.restore_roster_card("9999_1000_PG", pool_path=pool_path)
            self.assertFalse(bad_r["ok"])
            bad_rb = rp.restore_roster_cards(["9999_1000_PG", "9999_1001_SG"], pool_path=pool_path)
            self.assertFalse(bad_rb["ok"])


if __name__ == "__main__":
    unittest.main()
