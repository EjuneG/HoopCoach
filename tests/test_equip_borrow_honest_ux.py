#!/usr/bin/env python3
"""Issue #74 回归测试：借卡来源诚实分层（借用/借过 vs 好友/协会自选占位）、历史实借优先与备借过滤。"""

import os
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "src")
if SRC not in sys.path:
    sys.path.insert(0, SRC)

import equipment_advisor as eq_adv  # noqa: E402


def _make_owned_max_lamp_pool(extra_owned=None, borrowed_cards=None, borrow_lenders=None):
    owned = {
        "11010": {
            "card_id": 10001,
            "cfg_id": 11010,
            "name": "薪火之灯",
            "level": 50,
            "break_level": 4,
            "awake_level": 3,
        },
        "11007": {
            "card_id": 10002,
            "cfg_id": 11007,
            "name": "起跳之星",
            "level": 50,
            "break_level": 4,
            "awake_level": 1,
        },
        "13002": {
            "card_id": 10003,
            "cfg_id": 13002,
            "name": "赛场之星",
            "level": 50,
            "break_level": 4,
            "awake_level": 1,
        },
        "12002": {
            "card_id": 10004,
            "cfg_id": 12002,
            "name": "传球之星",
            "level": 50,
            "break_level": 4,
            "awake_level": 1,
        },
    }
    if extra_owned:
        owned.update(extra_owned)
    return {
        "schema_version": 2,
        "owned_cards": owned,
        "borrowed_cards": dict(borrowed_cards or {}),
        "borrow_lenders": dict(borrow_lenders or {}),
    }


class TestEquipBorrowHonestUX(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.guide_db, _, cls.chars_by_id = eq_adv.load_equip_data(force_reload=True)

    def test_theory_borrow_marked_honestly_with_compact_alternatives(self):
        pool = _make_owned_max_lamp_pool()
        with mock.patch.object(eq_adv, "load_equip_data", return_value=(self.guide_db, pool, self.chars_by_id)):
            rec = eq_adv.recommend_equipments_for_character(1012, mode="score")
            hud = eq_adv.build_equip_hud_summary(1012)

        borrow_items = [x for x in rec["owned_loadout"] if x.get("is_borrow")]
        self.assertEqual(len(borrow_items), 1)
        b0 = borrow_items[0]
        self.assertEqual(b0["borrow_source"], "theory")
        self.assertEqual(b0["borrow_lender"], "")

        alts = rec.get("borrow_alternatives") or []
        self.assertGreaterEqual(len(alts), 1)
        self.assertLessEqual(len(alts), 2)
        self.assertNotIn(int(b0["equip"]["id"]), [int(a["id"]) for a in alts])

        hud_borrows = [x for x in hud["icon_items"] if x.get("is_borrow")]
        self.assertEqual(len(hud_borrows), 1)
        self.assertEqual(hud_borrows[0]["borrow_source"], "theory")
        self.assertEqual(hud_borrows[0]["label"], "+ 好友/协会自选")
        # 纯理论备借不在 HUD 展示，避免强推未确认好友持有的具体卡名
        self.assertEqual(hud["borrow_alts"], [])

    def test_verified_history_borrow_preferred_and_visual_scan_ignored(self):
        # 先拿到理论前 2 名缺失 SSR，把第 2 名作为日志实借卡，验证主槽会优先推它
        base_pool = _make_owned_max_lamp_pool()
        with mock.patch.object(eq_adv, "load_equip_data", return_value=(self.guide_db, base_pool, self.chars_by_id)):
            base_rec = eq_adv.recommend_equipments_for_character(1012, mode="score")
        alts = base_rec.get("borrow_alternatives") or []
        self.assertTrue(alts)
        alt_id = int(alts[0]["id"])
        alt_name = str(alts[0]["name"])
        top_theory_id = int(next(x["equip"]["id"] for x in base_rec["owned_loadout"] if x.get("is_borrow")))

        # 1) 仅 visual_borrow_scan（未校准偷拍）不应进入日志真实曾借池
        dirty_pool = _make_owned_max_lamp_pool(
            borrowed_cards={
                str(alt_id): {
                    "card_id": 0,
                    "cfg_id": alt_id,
                    "name": alt_name,
                    "level": 50,
                    "break_level": 4,
                    "awake_level": 3,
                    "borrow_friend": "未校准误认",
                    "source": "visual_borrow_scan",
                }
            }
        )
        self.assertNotIn(alt_id, eq_adv._get_verified_history_borrow_cards(dirty_pool))

        # 2) 日志真实借用记录应优先作为主槽曾借推荐，同时把理论第一放到备借顺位里
        hist_pool = _make_owned_max_lamp_pool(
            borrowed_cards={
                str(alt_id): {
                    "card_id": 999888,
                    "cfg_id": alt_id,
                    "name": alt_name,
                    "level": 50,
                    "break_level": 4,
                    "awake_level": 3,
                    "borrow_friend": "风波糖藕鱼",
                }
            }
        )
        with mock.patch.object(eq_adv, "load_equip_data", return_value=(self.guide_db, hist_pool, self.chars_by_id)):
            rec = eq_adv.recommend_equipments_for_character(1012, mode="score")
            hud = eq_adv.build_equip_hud_summary(1012)

        b0 = next(x for x in rec["owned_loadout"] if x.get("is_borrow"))
        self.assertEqual(int(b0["equip"]["id"]), alt_id)
        self.assertEqual(b0["borrow_source"], "history")
        self.assertEqual(b0["borrow_lender"], "风波糖藕鱼")
        self.assertIn(top_theory_id, [int(a["id"]) for a in rec["borrow_alternatives"]])

        hud_b = next(x for x in hud["icon_items"] if x.get("is_borrow"))
        self.assertEqual(hud_b["borrow_source"], "history")
        self.assertTrue(hud_b["label"].startswith("借过"))

    def test_no_borrow_alts_when_borrowing_lamp_keeps_panel_compact(self):
        pool = _make_owned_max_lamp_pool()
        pool["owned_cards"].pop("11010", None)
        with mock.patch.object(eq_adv, "load_equip_data", return_value=(self.guide_db, pool, self.chars_by_id)):
            rec = eq_adv.recommend_equipments_for_character(1012, mode="score")
            hud = eq_adv.build_equip_hud_summary(1012)

        self.assertEqual(rec["borrow_alternatives"], [])
        self.assertEqual(hud["borrow_alts"], [])
        hud_b = next(x for x in hud["icon_items"] if x.get("is_borrow"))
        self.assertTrue(hud_b["label"].startswith("借用"))

    def test_win_and_linux_pregame_hud_render_theory_vs_history_compactly(self):
        import win_diegetic_hud as wdh

        base_card = {
            "char_id": 1012,
            "char_name": "白木圭",
            "pos_code": "SG",
            "pos_cn": "分卫",
            "rows": [
                {
                    "kind": "borrow",
                    "primary": True,
                    "badge_text": "1st · 借",
                    "badge_tone": "orange",
                    "left_name": "浅见",
                    "left_score": 680,
                    "right_name": "羽濑川",
                    "right_score": 710,
                    "right_is_borrow": True,
                    "borrow_source": "友",
                    "friend": "测试好友",
                    "superpower": "雪原",
                }
            ],
            "equip_items": [
                {"id": 11010, "name": "薪火之灯", "pref": "协助", "active": True, "is_borrow": False},
                {"id": 11007, "name": "起跳之星", "pref": "弹跳", "active": True, "is_borrow": False},
                {"id": 13002, "name": "赛场之星", "pref": "意识", "active": True, "is_borrow": False},
                {"id": 12002, "name": "传球之星", "pref": "控球", "active": True, "is_borrow": False},
                {
                    "id": 31003,
                    "name": "一砖入魂",
                    "pref": "投射",
                    "active": True,
                    "is_borrow": True,
                    "borrow_source": "theory",
                },
            ],
            "wish_short": "豪门 → 爽文",
            "alerts": [],
        }
        img_no_alts = wdh.render_pregame_card_rgba(base_card)

        card_with_theory_only_alts = dict(base_card)
        card_with_theory_only_alts["borrow_alts"] = [
            {"id": 32002, "name": "AIR Uplifting", "pref": "弹跳", "borrow_source": "theory", "borrow_lender": ""},
        ]
        img_theory_only_alts = wdh.render_pregame_card_rgba(card_with_theory_only_alts)
        self.assertEqual(img_theory_only_alts.height, img_no_alts.height)

        card_with_alts = dict(base_card)
        card_with_alts["borrow_alts"] = [
            {"id": 36004, "name": "力量之星", "pref": "体能", "borrow_source": "history", "borrow_lender": "好友A"},
            {"id": 32002, "name": "AIR Uplifting", "pref": "弹跳", "borrow_source": "theory", "borrow_lender": ""},
        ]
        img_with_alts = wdh.render_pregame_card_rgba(card_with_alts)
        self.assertIsNotNone(img_no_alts)
        self.assertIsNotNone(img_with_alts)
        # 仅当存在历史实借备选时增加极轻 1 行（约 20~26px），绝不撑爆面板
        dh = img_with_alts.height - img_no_alts.height
        self.assertGreater(dh, 10)
        self.assertLessEqual(dh, 32)

        # Linux Cairo 渲染对称验真（若当前环境装有 gi/cairo）
        try:
            import cairo
            import gi
            gi.require_version("Pango", "1.0")
            gi.require_version("PangoCairo", "1.0")
            from gi.repository import Pango, PangoCairo
            import linux_diegetic_hud as ldh
        except Exception:
            return

        lay0 = ldh.measure_pregame_card_cairo(cairo, Pango, PangoCairo, base_card)
        lay_th = ldh.measure_pregame_card_cairo(cairo, Pango, PangoCairo, card_with_theory_only_alts)
        lay1 = ldh.measure_pregame_card_cairo(cairo, Pango, PangoCairo, card_with_alts)
        self.assertTrue(lay1["borrow_alts_mk"])
        self.assertIn("力量之星", lay1["borrow_alts_mk"])
        self.assertNotIn("AIR", lay1["borrow_alts_mk"])
        self.assertFalse(lay0["borrow_alts_mk"])
        self.assertFalse(lay_th["borrow_alts_mk"])
        # 理论非协助借卡应渲染为虚线自选空位，不出现“荐借”或具体理论卡名
        open_chips = [m for m in lay0["measured_eqs"] if m.get("is_open_borrow")]
        self.assertEqual(len(open_chips), 1)
        self.assertIn("好友/协会自选", open_chips[0]["nm_mk"])
        self.assertNotIn("荐借", open_chips[0]["nm_mk"])
        self.assertNotIn("一砖入魂", open_chips[0]["nm_mk"])
        dh_linux = lay1["win_h"] - lay0["win_h"]
        self.assertGreater(dh_linux, 10)
        self.assertLessEqual(dh_linux, 32)
        surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, lay1["win_w"], lay1["win_h"])
        cr = cairo.Context(surf)
        ldh.draw_pregame_card_cairo(cr, cairo, None, PangoCairo, lay1)


if __name__ == "__main__":
    unittest.main()
