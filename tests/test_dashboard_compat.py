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

    def test_compatibility_payload_structure_and_rel_matrix(self) -> None:
        data = self.engine.get_compatibility_data()
        chars = data["characters"]
        self.assertEqual(len(chars), 38)
        # 每位实装角色都应具备拼音检索词与学校/位置字段
        for c in chars:
            self.assertTrue(c.get("pinyin"), f"缺少拼音检索词: {c['id']} {c['short_name']}")
            self.assertTrue(c.get("pos"), f"缺少位置字段: {c['id']} {c['short_name']}")
        # 抽检 38×38 关系矩阵与 inheritance_rules.json 零误差一致
        rel_mat = data["rel_scores"]
        self.assertEqual(len(rel_mat), 38)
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
        self.assertEqual(len(res["static_rankings"]), 37)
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
            self.assertEqual(len(data["characters"]), 38)
            self.assertEqual(data["own_notes"], [])
            self.assertEqual(data["borrowed_notes"], [])
            self.assertTrue(data["breeding"]["is_empty_pool"])
            self.assertGreater(len(data["breeding"]["triangles"]), 0)
            self.assertGreater(len(data["breeding"]["hub_ranking"]), 0)

            rev = self.engine.get_note_activation(actor_id=1002, harmony_star=0)
            self.assertTrue(rev["ok"])
            self.assertEqual(len(rev["static_rankings"]), 37)

    def test_http_endpoints_smoke(self) -> None:
        server, url, _, _ = ds.start_background_server(port=0)
        try:
            with urllib.request.urlopen(f"{url}/api/compatibility", timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                payload = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(len(payload["characters"]), 38)

            with urllib.request.urlopen(
                f"{url}/api/compatibility/note_activation?actor_id=1007&harmony_star=1",
                timeout=5,
            ) as resp:
                self.assertEqual(resp.status, 200)
                act = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(act["ok"])
                self.assertEqual(act["target_note"]["actor_id"], 1007)
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
