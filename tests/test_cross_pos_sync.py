import os
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

import dashboard_server
import note_advisor as na
import win_diegetic_hud


def _make_mock_note(
    note_id: str,
    actor_id: int,
    actor_name: str,
    *,
    score: int = 620,
    rank: int = 7,
    pos_entry_id: int = 0,
    pos_star: int = 2,
    friend: str = "",
) -> dict:
    special = [{"entry_id": 314, "name": "经理的超能力", "star": 3}]
    if pos_entry_id:
        special.append({"entry_id": pos_entry_id, "name": "大前适性", "star": pos_star})
    note = {
        "note_id": note_id,
        "actor_id": actor_id,
        "actor_name": actor_name,
        "rank": rank,
        "score": score,
        "harmony_targets": {},
        "cap_bonuses": {102: 140},
        "stat_bonuses": {102: 65},
        "special_entries": special,
    }
    if friend:
        note["friend"] = friend
        note["borrow_sources"] = ["friend"]
    return note


class TestCrossPosScoreAndSync(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.chars, cls.rules, cls.rel_scores, _ = na.load_static_db()
        cls.xiya_id = na.resolve_character_id("希雅", cls.chars)
        assert cls.xiya_id, "希雅应存在于静态角色库"

    def test_score_mode_cross_pos_prioritizes_unlock_and_keeps_native_zero_drift(self):
        # 构造可控池：2 张高分无 PF 适性 + 2 张略低分带 PF(entry_id=204) 适性
        n_own_no_pf = _make_mock_note("own_1", 1002, "龙宫寺", score=740, pos_entry_id=0)
        n_own_pf = _make_mock_note("own_2", 1029, "羽濑川", score=600, pos_entry_id=204, pos_star=3)
        n_bor_no_pf = _make_mock_note("bor_1", 1037, "野上", score=760, pos_entry_id=0, friend="友A")
        n_bor_pf = _make_mock_note("bor_2", 1045, "白神", score=610, pos_entry_id=204, pos_star=2, friend="友B")
        pool = {
            "min_kept_rank": 5,
            "own_notes": {n_own_no_pf["note_id"]: n_own_no_pf, n_own_pf["note_id"]: n_own_pf},
            "borrowed_notes": {n_bor_no_pf["note_id"]: n_bor_no_pf, n_bor_pf["note_id"]: n_bor_pf},
        }

        # 1. 评分模式原生位置：严守零漂移（apt_eval_bonus == 0）
        adv_native = na.recommend_notes_for_character(
            self.xiya_id, self.chars, self.rules, self.rel_scores, pool,
            plan_mode="score", target_pos="",
        )
        self.assertEqual(adv_native["plan_mode"], "score")
        self.assertFalse(adv_native["is_cross_pos"])
        self.assertEqual(adv_native["native_pos"], "C")
        self.assertEqual(adv_native["target_pos"], "C")
        top_native = adv_native["borrow_combos"][0]
        self.assertEqual(top_native["apt_eval_bonus"], 0.0)
        self.assertEqual(top_native["combat_attr_bonus"], 0.0)
        self.assertEqual(top_native["skill_eval_bonus"], 0.0)
        self.assertEqual(top_native["eval_score"], top_native["base_eval_score"])

        # 2. 评分模式跨位 PF：强保带 PF 适性的组合置顶，同时保持实战属性/技能项为 0
        adv_pf = na.recommend_notes_for_character(
            self.xiya_id, self.chars, self.rules, self.rel_scores, pool,
            plan_mode="score", target_pos="PF",
        )
        self.assertEqual(adv_pf["plan_mode"], "score")
        self.assertTrue(adv_pf["is_cross_pos"])
        self.assertEqual(adv_pf["target_pos"], "PF")
        top_pf = adv_pf["borrow_combos"][0]
        self.assertGreaterEqual(top_pf["pos_apt_count"], 1)
        self.assertGreater(top_pf["p_unlock"], 0.5)
        self.assertGreater(top_pf["apt_eval_bonus"], 0.0)
        self.assertEqual(top_pf["combat_attr_bonus"], 0.0)
        self.assertEqual(top_pf["skill_eval_bonus"], 0.0)
        self.assertEqual(top_pf["snow_combat_bonus"], 0.0)
        self.assertAlmostEqual(
            top_pf["eval_score"],
            round(top_pf["base_eval_score"] + top_pf["apt_eval_bonus"], 1),
            places=1,
        )

        # 3. HUD pregame_card 跨位数据完整输出
        na.format_character_note_advice_hud_markup(adv_pf)
        card = adv_pf["pregame_card"]
        self.assertTrue(card["is_cross_pos"])
        self.assertEqual(card["native_pos"], "C")
        self.assertEqual(card["target_pos"], "PF")
        self.assertEqual(card["pos_code"], "C→PF")
        self.assertEqual(card["pos_cn"], "转大前")
        self.assertTrue(card["rows"])
        self.assertIn("解锁", card["rows"][0]["apt_tag"])

    def test_pregame_target_pos_temp_sync_ttl_and_cycle(self):
        orig_pool = na.NOTE_POOL_CACHE_FILE
        with tempfile.TemporaryDirectory() as tmpdir:
            na.NOTE_POOL_CACHE_FILE = os.path.join(tmpdir, "note_pool.json")
            try:
                t0 = 1_700_000_000.0
                self.assertEqual(na.get_char_pregame_target_pos(1046, "C", now_ts=t0), "")
                # 写入希雅转 PF
                res = na.set_char_pregame_target_pos(1046, "pf", "C", now_ts=t0)
                self.assertEqual(res, "PF")
                self.assertEqual(na.get_char_pregame_target_pos(1046, "C", now_ts=t0 + 60), "PF")
                # 按角色隔离：其他角色不受影响
                self.assertEqual(na.get_char_pregame_target_pos(1018, "SG", now_ts=t0 + 60), "")
                # 超过 6 小时自动过期
                self.assertEqual(
                    na.get_char_pregame_target_pos(1046, "C", now_ts=t0 + na.PREGAME_TARGET_POS_TTL_SEC + 10),
                    "",
                )
                # 写回原生位即清除
                self.assertEqual(na.set_char_pregame_target_pos(1046, "C", "C", now_ts=t0 + 120), "")
                self.assertEqual(na.get_char_pregame_target_pos(1046, "C", now_ts=t0 + 120), "")

                # 循环切换：C 原生 -> PG -> SG -> SF -> PF -> "" (回到原生)
                seq = [na.cycle_char_pregame_target_pos(1046, "C", now_ts=t0 + 200 + i) for i in range(5)]
                self.assertEqual(seq, ["PG", "SG", "SF", "PF", ""])
            finally:
                na.NOTE_POOL_CACHE_FILE = orig_pool

    def test_dashboard_planner_syncs_target_pos_in_score_mode(self):
        orig_pool = na.NOTE_POOL_CACHE_FILE
        with tempfile.TemporaryDirectory() as tmpdir:
            na.NOTE_POOL_CACHE_FILE = os.path.join(tmpdir, "note_pool.json")
            try:
                eng = dashboard_server.DashboardEngine()
                # 1. 评分模式下显式同步转练 PF
                p1 = eng.get_planner(
                    self.xiya_id, plan_mode="score", target_pos="PF", sync_target_pos=True,
                )
                self.assertEqual(p1["plan_mode"], "score")
                self.assertTrue(p1["is_cross_pos"])
                self.assertEqual(p1["target_pos"], "PF")
                self.assertEqual(na.get_char_pregame_target_pos(self.xiya_id, "C"), "PF")

                # 2. 不传 target_pos 重查，自动回显已同步的 PF
                p2 = eng.get_planner(self.xiya_id, plan_mode="score")
                self.assertTrue(p2["is_cross_pos"])
                self.assertEqual(p2["target_pos"], "PF")

                # 3. 传空 target_pos + sync_target_pos=True 复原原生
                p3 = eng.get_planner(
                    self.xiya_id, plan_mode="score", target_pos="", sync_target_pos=True,
                )
                self.assertFalse(p3["is_cross_pos"])
                self.assertEqual(p3["target_pos"], "C")
                self.assertEqual(na.get_char_pregame_target_pos(self.xiya_id, "C"), "")
            finally:
                na.NOTE_POOL_CACHE_FILE = orig_pool

    def test_win_pregame_card_renders_amber_pill_and_bbox_for_cross_pos(self):
        if not win_diegetic_hud.PIL_AVAILABLE:
            self.skipTest("Pillow unavailable")
        base_card = {
            "char_id": self.xiya_id,
            "char_name": "希雅",
            "pos_code": "C",
            "pos_cn": "中锋",
            "pos_full": "C 中锋",
            "native_pos": "C",
            "target_pos": "C",
            "is_cross_pos": False,
            "rows": [
                {
                    "kind": "borrow",
                    "primary": True,
                    "badge_text": "友借 30·优",
                    "badge_tone": "green",
                    "left_name": "龙宫寺",
                    "left_score": 632,
                    "right_name": "野上",
                    "right_score": 585,
                    "right_is_borrow": True,
                    "friend": "好友",
                    "superpower": "超能力3★+雪原1★",
                }
            ],
            "equip_items": [],
            "alerts": [],
        }
        cross_card = dict(base_card)
        cross_card.update({
            "pos_code": "C→PF",
            "pos_cn": "转大前",
            "target_pos": "PF",
            "is_cross_pos": True,
            "note_hint": "点位置胶囊切位 · 右键秒回原生",
        })
        im_native = win_diegetic_hud.render_pregame_card_rgba(base_card, dpi_scale=1.0, gh=1080)
        im_cross = win_diegetic_hud.render_pregame_card_rgba(cross_card, dpi_scale=1.0, gh=1080)

        rect_n = im_native.info.get("pos_pill_rect")
        rect_c = im_cross.info.get("pos_pill_rect")
        self.assertIsInstance(rect_n, tuple)
        self.assertIsInstance(rect_c, tuple)
        self.assertEqual(len(rect_c), 4)
        px, py, pw, ph = rect_c
        self.assertGreater(pw, 30)
        self.assertGreater(ph, 12)
        # 检查胶囊内上边缘附近背景像素为暖琥珀色 (R > G > B)
        sample_px = im_cross.getpixel((int(px + 4), int(py + 3)))
        self.assertGreater(sample_px[0], sample_px[2] + 30)


if __name__ == "__main__":
    unittest.main()
