#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
test_blizzard_hud_badges.py — 新赛季「雪原越冬合训 (blizzard)」HUD 角标与视图展示单测
"""

from __future__ import annotations

import os
import sys
import unittest

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(ROOT_DIR, "src")
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

import coach_catalogs
import edu_state_machine as esm
import hud_badges


_FORBIDDEN_PREACH_WORDS = (
    "禁选",
    "禁买",
    "务必",
    "千万别",
    "勿买",
    "漏借",
    "没带",
    "马后炮",
    "赶紧",
    "反思",
    "病因",
    "诊断",
    "提升建议",
)


def _blizzard_state(chapter_cfg_id: int = 7, **overrides) -> dict:
    st = esm.make_initial_state()
    st["chapter_cfg_id"] = chapter_cfg_id
    st["season_id"] = 2
    st["main_char_id"] = 1041
    st["round"] = 10
    st["exp_round"] = 18
    st["round_type"] = 1
    st["ps"] = 80
    st["ps_max"] = 130
    st["gold"] = 180
    st["props"] = {101: 700, 102: 750, 103: 720, 104: 680, 105: 650, 106: 660}
    st["prop_max"] = {101: 1600, 102: 1600, 103: 1600, 104: 1600, 105: 1600, 106: 1600}
    st["temperature"] = -25
    st["temperature_tier"] = "severe_cold"
    st.update(overrides)
    return st


def _flatten_output(specs: list[dict], trough: str) -> str:
    parts = [hud_badges.strip_markup_to_clean_text(trough)]
    for sp in specs:
        parts.append(hud_badges.strip_markup_to_clean_text(str(sp.get("left") or "")))
        parts.append(hud_badges.strip_markup_to_clean_text(str(sp.get("right") or "")))
    return " ".join(p for p in parts if p)


class TestBlizzardHudBadges(unittest.TestCase):
    def test_view_constants_match_state_machine_and_sidebar_never_occludes(self) -> None:
        self.assertEqual(hud_badges.BLIZZARD_CHAPTER_IDS, esm.BLIZZARD_CHAPTER_IDS)
        self.assertEqual(hud_badges.BLIZZARD_NON_OCCLUDING_VIEWS, esm.BLIZZARD_NON_OCCLUDING_VIEWS)
        self.assertEqual(hud_badges.TRAIN_MAIN_VIEW_SUFFIXES, esm.TRAIN_MAIN_VIEW_SUFFIXES)
        self.assertEqual(hud_badges.STORE_VIEW_SUFFIXES, esm.STORE_VIEW_SUFFIXES)
        self.assertEqual(hud_badges.GASHAPON_VIEW_SUFFIXES, esm.GASHAPON_VIEW_SUFFIXES)
        self.assertEqual(hud_badges.MINIGAME_VIEW_SUFFIXES, esm.MINIGAME_VIEW_SUFFIXES)
        self.assertEqual(hud_badges.TRAVEL_INFO_VIEW_SUFFIXES, esm.TRAVEL_INFO_VIEW_SUFFIXES)
        self.assertEqual(
            hud_badges.BLIZZARD_STORE_FREE_GIFT_THRESHOLD,
            coach_catalogs.BLIZZARD_STORE_FREE_GIFT_THRESHOLD,
        )
        self.assertEqual(
            hud_badges.BLIZZARD_STORE_FREE_GIFT_ID,
            coach_catalogs.BLIZZARD_STORE_FREE_GIFT_ID,
        )
        # 95 种雪原道具内联轻量回退表与 BLIZZARD_STORE_ITEM_CATALOG 逐项严格一致（严守 DAG 不反向导入）
        self.assertEqual(
            set(hud_badges.BLIZZARD_STORE_ITEM_FALLBACK.keys()),
            set(coach_catalogs.BLIZZARD_STORE_ITEM_CATALOG.keys()),
        )
        for iid, meta in coach_catalogs.BLIZZARD_STORE_ITEM_CATALOG.items():
            fb = hud_badges.BLIZZARD_STORE_ITEM_FALLBACK[iid]
            for field in ("name", "cat", "orig_price", "is_free_gift", "stat_delta", "state_id", "is_gamble", "ps", "max_ps"):
                if field in meta:
                    self.assertEqual(
                        fb.get(field),
                        meta[field],
                        f"BLIZZARD_STORE_ITEM_FALLBACK[{iid}][{field}] 与 BLIZZARD_STORE_ITEM_CATALOG 不一致",
                    )
            self.assertEqual(
                hud_badges.BLIZZARD_DEFAULT_ORIG_PRICES.get(iid),
                meta["orig_price"],
                f"原价兜底与 BLIZZARD_STORE_ITEM_CATALOG 不一致: {iid}",
            )

        # 常驻侧边栏绝不被判定为遮挡；雪原旅行二级确认窗必须遮挡防串台
        self.assertFalse(hud_badges.is_view_occluding_hud("edu_chapter_blizzard_basecamp_entry_sidebar"))
        self.assertFalse(
            hud_badges.is_view_occluding_hud("ui.view.education.edu_chapter_blizzard_basecamp_entry_sidebar")
        )
        self.assertTrue(hud_badges.is_view_occluding_hud("edu_chapter_blizzard_week_summarize_view"))
        self.assertTrue(hud_badges.is_view_occluding_hud("edu_chapter_blizzard_travel_selection_info_view"))

        # 雪原旅行确认弹窗正确识别
        st_pop = _blizzard_state(active_ui_views={"ui.view.education.edu_chapter_blizzard_travel_selection_info_view"})
        self.assertTrue(hud_badges._is_travel_confirm_popup_open(st_pop))
        st_no_pop = _blizzard_state(active_ui_views={"ui.view.education.edu_chapter_blizzard_basecamp_entry_sidebar"})
        self.assertFalse(hud_badges._is_travel_confirm_popup_open(st_no_pop))

    def test_blizzard_weekday_trough_no_fake_whistle_and_shows_objective_state(self) -> None:
        whistle_called = []

        def _fake_whistle(_s):
            whistle_called.append(True)
            return (0, "3星哨 熟65/100(+12/次)")

        def _fake_tips(_s, _sc, include_shop=True):
            return [
                "哨子达70必弹ID70",
                "49R冲刺",
                "禁买体力药",
                "❄️距R21暴风雪2回合(当前-25°C)  ·  特训牛奶2天",
            ]

        st = _blizzard_state(
            chapter_cfg_id=6,
            round=19,
            exp_round=19,
            temperature=-25,
            temperature_tier="severe_cold",
            lamp_trammel=72,
            supactor_card_to_cfg={9001: 11010},
        )
        scored = [
            {"idx": 2, "name": "2号·弹跳", "score": 168.0, "hud_tags": [], "cmd": {"ps": -18}},
            {"idx": 3, "name": "3号·防守", "score": 140.0, "hud_tags": [], "cmd": {"ps": -18}},
        ]
        specs, trough = hud_badges.build_badges_for_mode(
            "ycjm01",
            st,
            hud_config={"recommendations": {"train": True, "shop": False, "secondary": True}},
            last_turn_scored=scored,
            get_whistle_step_fn=_fake_whistle,
            format_weekday_hud_tips_fn=_fake_tips,
        )
        self.assertEqual(whistle_called, [], "雪原剧本严禁调用老剧本哨子回调")
        clean_t = hud_badges.strip_markup_to_clean_text(trough)
        self.assertIn("灯72/100", clean_t)
        self.assertIn("特训牛奶2天", clean_t)
        for redundant in ("-25°C", "严寒", "距R21", "暴风雪", "最省"):
            self.assertNotIn(redundant, clean_t)
        for bad in ("哨", "ID70", "ID71", "49R") + _FORBIDDEN_PREACH_WORDS:
            self.assertNotIn(bad, _flatten_output(specs, trough))

        # 满熟灯 100/100：不重复显示左侧已有温度与雪灯祭旁白
        st_witch = _blizzard_state(
            chapter_cfg_id=6,
            round=37,
            exp_round=37,
            temperature=-12,
            temperature_tier="cold",
            witch_burst=True,
            lamp_trammel=100,
        )
        trough_w = hud_badges.build_weekday_trough_line(st_witch, scored, get_whistle_step_fn=_fake_whistle)
        clean_w = hud_badges.strip_markup_to_clean_text(trough_w)
        self.assertEqual(clean_w, "37训｜灯100/100")
        self.assertNotIn("哨", clean_w)

        # 未携带薪火之灯且无隐藏提醒 -> 简洁回落参谋就绪，不展示假灯进度或温度/温泉旁白
        st_onsen = _blizzard_state(
            chapter_cfg_id=7,
            round=23,
            exp_round=23,
            temperature=-18,
            active_states={9903412, 9903421},
        )
        trough_o = hud_badges.strip_markup_to_clean_text(hud_badges.build_weekday_trough_line(st_onsen, scored))
        self.assertEqual(trough_o, "23训｜雪原参谋就绪")
        self.assertNotIn("灯", trough_o)  # 未携带薪火之灯不展示假灯进度

    def test_blizzard_store_hides_redundant_buy5_gift_badges(self) -> None:
        """雪原商店不再展示「买5赠礼」右上角胶囊与顶栏后缀（游戏内老板娘已自带常客回馈倒计时且 5 件后仍有后续档位）。"""
        for cnt in (0, 1, 4, 5, 6, 10, 15):
            st = _blizzard_state(
                chapter_cfg_id=7,
                normal_store_buy_cnt=cnt,
                store_items=[{"id": 31001, "num": 1, "price": 50, "orig_price": None}],
            )
            specs, trough = hud_badges.build_badges_for_mode(
                "store",
                st,
                hud_config={"recommendations": {"shop": True}},
                store_item_catalog=coach_catalogs.BLIZZARD_STORE_ITEM_CATALOG,
            )
            self.assertFalse(any(sp.get("left") == "买5赠礼" for sp in specs))
            self.assertNotIn("买5赠礼", trough)
            self.assertNotIn("赠礼已达成", _flatten_output(specs, trough))
            flat = _flatten_output(specs, trough)
            for bad in _FORBIDDEN_PREACH_WORDS:
                self.assertNotIn(bad, flat)

    def test_arashiyama_restock_uses_orig_price_including_zero_gold_shirakami(self) -> None:
        cat = coach_catalogs.BLIZZARD_STORE_ITEM_CATALOG
        # 2★ 白神：原价 30 金被名雪减到 0 金 -> 仍合法触发岚山补货！
        shira_2star = {"id": 30999, "num": 1, "price": 0, "orig_price": 30}
        self.assertTrue(hud_badges.can_trigger_arashiyama_restock(shira_2star, catalog=cat))
        self.assertEqual(hud_badges.resolve_store_item_orig_price(shira_2star, catalog=cat), 30)

        # 实锤 0 元赠礼 -> 原价 0，绝不可触发岚山补货
        for free_id in (31056, 31057, 31222, 31223, 31224, 31226, 31227, 31228, 31229, 31231):
            self.assertFalse(
                hud_badges.can_trigger_arashiyama_restock({"id": free_id, "num": 1, "price": 0, "orig_price": None}, catalog=cat)
            )
            self.assertFalse(
                hud_badges.can_trigger_arashiyama_restock({"id": free_id, "num": 1, "price": 0}, catalog={})
            )

        # 协议省略 orig_price 时回落目录原价：31077 原价 100 即使折后 0 金仍可补货
        self.assertTrue(
            hud_badges.can_trigger_arashiyama_restock({"id": 31077, "num": 1, "price": 0, "orig_price": None}, catalog=cat)
        )
        # 未知 31xxx 且无 orig_price 保守返回 False
        self.assertFalse(
            hud_badges.can_trigger_arashiyama_restock({"id": 31999, "num": 1, "price": 50, "orig_price": None}, catalog=cat)
        )
        # 即使 catalog 未传，内置兜底也能识别已实锤 31077 / 31222 原价
        self.assertTrue(hud_badges.can_trigger_arashiyama_restock({"id": 31077, "num": 1, "price": 0}, catalog={}))
        self.assertFalse(hud_badges.can_trigger_arashiyama_restock({"id": 31222, "num": 1, "price": 0}, catalog={}))

        st = _blizzard_state(
            chapter_cfg_id=6,
            normal_store_buy_cnt=3,
            item_restock_tbl={31077: 2, 31001: 1},
            store_items=[
                shira_2star,
                {"id": 31056, "num": 1, "price": 0, "orig_price": None},
                {"id": 31077, "num": 1, "price": 100, "orig_price": None},
                {"id": 31999, "num": 1, "price": 60, "orig_price": None},
            ],
        )
        # 后台摘要仍准确统计已补次数与可补件数（含 2★ 白神 0 金可补），但游戏商店页已原生展示补给次数横幅，HUD 不再画重复气泡
        summary_s = hud_badges.build_blizzard_shop_status_summary(st, catalog=cat)
        self.assertTrue(summary_s["show_restock"])
        self.assertEqual(summary_s["restock_total"], 3)
        self.assertIn("已补3次", summary_s["restock_text"])
        self.assertIn("可补2件(含1件0金)", summary_s["restock_text"])

        specs, trough = hud_badges.build_badges_for_mode(
            "store",
            st,
            hud_config={"recommendations": {"shop": True}},
            store_item_catalog=cat,
        )
        self.assertFalse(any(sp.get("left") == "岚山补货" for sp in specs))
        self.assertLessEqual(len(trough), 22)

        st_idle = _blizzard_state(
            chapter_cfg_id=6,
            normal_store_buy_cnt=1,
            item_restock_tbl={},
            store_items=[shira_2star],
        )
        summary_idle = hud_badges.build_blizzard_shop_status_summary(st_idle, catalog=cat)
        self.assertIn("可补1件(含1件0金)", summary_idle["restock_text"])
        specs_idle, _ = hud_badges.build_badges_for_mode(
            "store",
            st_idle,
            hud_config={"recommendations": {"shop": True}},
            store_item_catalog=cat,
        )
        self.assertFalse(any(sp.get("left") == "岚山补货" for sp in specs_idle))

    def test_unknown_31xxx_and_30xxx_never_show_legacy_shirakami_labels(self) -> None:
        st_blz = _blizzard_state(
            chapter_cfg_id=7,
            exp_round=43,
            round_type=3,
            left_round=0,
            gold=200,
            store_items=[
                {"id": 30052, "num": 1, "price": 0},
                {"id": 31999, "num": 1, "price": 0},
            ],
        )
        specs_m, trough_m = hud_badges.build_badges_for_mode(
            "match_ready",
            st_blz,
            hud_config={"recommendations": {"shop": True}},
            store_item_catalog=coach_catalogs.BLIZZARD_STORE_ITEM_CATALOG,
        )
        flat_m = _flatten_output(specs_m, trough_m)
        self.assertIn("决赛日", flat_m)
        self.assertIn("商品#30052", flat_m)
        self.assertNotIn("白神", flat_m)

        # 商店视图同样为决赛清仓，不误标白神
        specs_s, trough_s = hud_badges.build_badges_for_mode(
            "store",
            st_blz,
            hud_config={"recommendations": {"shop": True}},
            store_item_catalog=coach_catalogs.BLIZZARD_STORE_ITEM_CATALOG,
        )
        flat_s = _flatten_output(specs_s, trough_s)
        self.assertIn("决赛清仓", flat_s)
        self.assertIn("商品#30052", flat_s)
        self.assertIn("道具#31999", flat_s)
        self.assertNotIn("白神", flat_s)

        # 扭蛋视图 30051 (已实锤为球员位置#76) 不误标笔记继承彩蛋；实锤 30052 正确识别为笔记继承彩蛋
        wk_g_pos = {
            "day_tag": "周日",
            "best_compact": "抽扭蛋",
            "scored_gashapon": [
                {"idx": 1, "cfg_id": 30051, "base_cfg_id": 76, "is_unknown_cfg": False, "price": 120, "ev": 12.0, "net_ev": -20.0, "short_tag": "🔄随机换位置(主控0属性)"},
            ],
        }
        specs_g, trough_g = hud_badges.build_badges_for_mode(
            "weekend_gashapon",
            _blizzard_state(round_type=2, gold=120),
            last_wk_adv=wk_g_pos,
        )
        flat_g = _flatten_output(specs_g, trough_g)
        self.assertNotIn("笔记继承", flat_g)
        self.assertNotIn("白神", flat_g)
        self.assertIn("随机换位置", flat_g)

        wk_g_note = {
            "day_tag": "周日",
            "best_compact": "抽扭蛋",
            "scored_gashapon": [
                {"idx": 1, "cfg_id": 30052, "price": 120, "ev": 230.0, "net_ev": 170.0, "short_tag": "📜计算一次笔记"},
                {"idx": 2, "cfg_id": 30005, "price": 60, "ev": 65.0, "net_ev": 30.0, "short_tag": "🔵弹跳+30(+10)"},
                {"idx": 3, "cfg_id": 30061, "price": 60, "ev": 50.0, "net_ev": 10.0, "short_tag": "🔵蓝蛋#30061(超长截断测试"},
            ],
        }
        specs_gn, trough_gn = hud_badges.build_badges_for_mode(
            "weekend_gashapon",
            _blizzard_state(round_type=2, gold=120),
            last_wk_adv=wk_g_note,
        )
        rights_gn = [sp.get("right", "") for sp in specs_gn]
        self.assertIn("笔记继承彩蛋", rights_gn)
        self.assertIn("🔵弹跳+30(+10)", rights_gn)
        # 绝不出现未闭合半截括号截断
        for r_txt in rights_gn:
            self.assertEqual(r_txt.count("("), r_txt.count(")"), f"未闭合括号截断: {r_txt!r}")

    def test_blizzard_weekend_new_building_ids_and_ch7_vs_ch6_vs_ch5_final(self) -> None:
        wk_blz = {
            "day_tag": "周六",
            "best_act": (11, 106),
            "best_ev": 150.0,
            "net_best_ev": 150.0,
            "best_compact": "电玩城",
            "act_ev_map": {
                (11, 106): {"total_ev": 150.0, "net_total_ev": 150.0},
                (12, 17): {"total_ev": 135.0, "net_total_ev": 135.0},
                (10, 104): {"total_ev": 120.0, "net_total_ev": 120.0},
                (10, 105): {"total_ev": 128.0, "net_total_ev": 128.0},
                (9, 102): {"total_ev": 100.0, "net_total_ev": 100.0},
                (9, 103): {"total_ev": 118.0, "net_total_ev": 118.0},
            },
        }
        st_wk = _blizzard_state(chapter_cfg_id=7, round_type=2)
        for mode, expected in (
            ("weekend_main", "林中小屋"),
            ("weekend_map", "林中小屋"),
            ("weekend_park", "大休回体"),
            ("weekend_restaurant", "重度打工"),
        ):
            specs, trough = hud_badges.build_badges_for_mode(mode, st_wk, last_wk_adv=wk_blz)
            flat = _flatten_output(specs, trough)
            self.assertIn(expected, flat, f"模式 {mode} 应识别雪原新建筑 ID")
            for bad in _FORBIDDEN_PREACH_WORDS:
                self.assertNotIn(bad, flat)

        # 终局回合判定隔离：ch7=43R、ch6=49R、ch5=49R
        self.assertTrue(hud_badges._is_final_match_round(_blizzard_state(chapter_cfg_id=7, exp_round=43)))
        self.assertFalse(hud_badges._is_final_match_round(_blizzard_state(chapter_cfg_id=7, exp_round=29)))
        self.assertFalse(hud_badges._is_final_match_round(_blizzard_state(chapter_cfg_id=6, exp_round=43)))
        self.assertTrue(hud_badges._is_final_match_round(_blizzard_state(chapter_cfg_id=6, exp_round=49)))

        st_ch5_43 = {
            "chapter_cfg_id": 5,
            "exp_round": 43,
            "round_type": 3,
            "gold": 120,
            "store_items": [{"id": 30001, "num": 1, "price": 0}],
        }
        self.assertFalse(hud_badges._is_final_match_round(st_ch5_43))
        specs_5, trough_5 = hud_badges.build_badges_for_mode("match_ready", st_ch5_43)
        flat_5 = _flatten_output(specs_5, trough_5)
        self.assertIn("比赛日", flat_5)
        self.assertNotIn("决赛日", flat_5)
        self.assertIn("白神的训练手册", flat_5)

        # ch5 平日保持原哨子展示且 store 不附加雪原买5/岚山胶囊
        st_ch5_wd = {
            "chapter_cfg_id": 5,
            "round": 12,
            "exp_round": 12,
            "round_type": 1,
            "gold": 120,
            "normal_store_buy_cnt": 2,
            "store_items": [],
        }
        trough_ch5 = hud_badges.build_weekday_trough_line(
            st_ch5_wd,
            [],
            get_whistle_step_fn=lambda _s: (0, "3星哨 熟60/100(+12/次)"),
        )
        self.assertIn("哨子 60/100", hud_badges.strip_markup_to_clean_text(trough_ch5))
        specs_ch5_st, trough_ch5_st = hud_badges.build_badges_for_mode("store", st_ch5_wd)
        self.assertEqual(specs_ch5_st, [])
        self.assertNotIn("买5赠礼", trough_ch5_st)
        self.assertNotIn("岚山补货", trough_ch5_st)

    def test_blizzard_lazy_catalog_merge_and_mirrored_act_ev_map_no_duplicates(self) -> None:
        # 1. 上层仅传老 STORE_ITEM_CATALOG 时，雪原仍自动合并 BLIZZARD_STORE_ITEM_CATALOG 拿到真名与原价
        st_final = _blizzard_state(
            chapter_cfg_id=7,
            exp_round=43,
            round_type=3,
            left_round=0,
            gold=200,
            store_items=[
                {"id": 31202, "num": 1, "price": 150, "orig_price": None},
                {"id": 31077, "num": 1, "price": 0, "orig_price": None},
            ],
        )
        specs_st, trough_st = hud_badges.build_badges_for_mode(
            "store",
            st_final,
            store_item_catalog=coach_catalogs.STORE_ITEM_CATALOG,
        )
        flat_st = _flatten_output(specs_st, trough_st)
        self.assertIn("招牌三明治", flat_st)
        # 31077 原价>0 折成 0 金且带岚山可补货（见下方 restock_text 断言），#7 起左标显「折0金」防误导
        self.assertIn("①折0金", flat_st)
        self.assertIn("②买", flat_st)
        self.assertNotIn("岚山补货", flat_st)
        # 后台摘要即便只传老剧本 STORE_ITEM_CATALOG 也能兜底识别雪原商品的可补数量
        sum_st = hud_badges.build_blizzard_shop_status_summary(
            st_final,
            catalog=coach_catalogs.STORE_ITEM_CATALOG,
        )
        self.assertIn("可补2件(含1件0金)", sum_st["restock_text"])

        # 2. ev_engine 镜像双写规范键 + 雪原原生键时，weekend_park/weekend_map 零重复且优先显示原生标签
        wk_mirrored = {
            "day_tag": "周日",
            "best_act": (1, 14),
            "best_ev": 140.0,
            "net_best_ev": 140.0,
            "best_compact": "休养",
            "act_ev_map": {
                (1, 14): {"total_ev": 140.0, "net_total_ev": 140.0},
                (9, 103): {"total_ev": 140.0, "net_total_ev": 140.0},
                (1, 13): {"total_ev": 110.0, "net_total_ev": 110.0},
                (9, 102): {"total_ev": 110.0, "net_total_ev": 110.0},
                (3, 6): {"total_ev": 135.0, "net_total_ev": 135.0},
                (11, 106): {"total_ev": 135.0, "net_total_ev": 135.0},
            },
        }
        st_wk = _blizzard_state(chapter_cfg_id=7, round_type=2)
        pk_specs, _ = hud_badges.build_badges_for_mode("weekend_park", st_wk, last_wk_adv=wk_mirrored)
        pk_anchors = [sp for sp in pk_specs if sp.get("anchor") == "top_center"]
        self.assertEqual(len(pk_anchors), 2)
        self.assertEqual({sp["right"] for sp in pk_anchors}, {"大休回体", "鹿道休+金"})

        map_specs, _ = hud_badges.build_badges_for_mode("weekend_map", st_wk, last_wk_adv=wk_mirrored)
        map_rights = {sp["right"] for sp in map_specs if sp.get("anchor") == "bottom_center"}
        self.assertIn("湖边大休", map_rights)
        self.assertIn("林中小屋", map_rights)

    def test_non_arashiyama_lineup_hides_restock_and_store_filters_lamp_tip(self) -> None:
        # 1. 非岚山阵容（Run1: 1046 希雅 + [1030,1012,1013,1007] 且 restock_tbl 为空）不显示「岚山补货」
        st_no_ara = _blizzard_state(
            chapter_cfg_id=7,
            main_char_id=1046,
            teammate_char_ids=[1030, 1012, 1013, 1007],
            normal_store_buy_cnt=2,
            item_restock_tbl={},
            store_items=[{"id": 31077, "num": 1, "price": 100, "orig_price": None}],
        )
        specs_na, trough_na = hud_badges.build_badges_for_mode(
            "store",
            st_no_ara,
            store_item_catalog=coach_catalogs.BLIZZARD_STORE_ITEM_CATALOG,
            extract_weekday_shop_badge_fn=lambda *_a, **_kw: "",
            format_weekday_shop_tip_fn=lambda *_a, **_kw: "💡 🏮薪火之灯50熟：下训前可触发回体(+40体/+40金)",
        )
        self.assertEqual(specs_na, [])
        self.assertNotIn("买5赠礼", trough_na)
        self.assertNotIn("岚山补货", _flatten_output(specs_na, trough_na))
        self.assertNotIn("可补", trough_na)
        # 2. +40金 / 🏮日程提示绝不被误吸进商店推荐买单
        self.assertNotIn("薪火之灯", trough_na)
        self.assertNotIn("+40金", trough_na)
        self.assertEqual(trough_na, "商店｜暂无必买")

        # 3. 若真有 0金免费 提示则正常保留；游戏原生已有补给横幅，即使队友含 1041 岚山也不再画重复「岚山补货」气泡
        st_ara_mate = _blizzard_state(
            chapter_cfg_id=7,
            main_char_id=1046,
            teammate_char_ids=[1041, 1012, 1013, 1007],
            normal_store_buy_cnt=2,
            item_restock_tbl={},
            store_items=[{"id": 31056, "num": 1, "price": 0}, {"id": 31077, "num": 1, "price": 100}],
        )
        specs_am, trough_am = hud_badges.build_badges_for_mode(
            "store",
            st_ara_mate,
            store_item_catalog=coach_catalogs.BLIZZARD_STORE_ITEM_CATALOG,
            extract_weekday_shop_badge_fn=lambda *_a, **_kw: "",
            format_weekday_shop_tip_fn=lambda *_a, **_kw: (
                "💡 🏮薪火之灯50熟：下训前可触发回体(+40体/+40金) | 0金免费领老板赠礼 | ❄️极寒降温"
            ),
        )
        restock_am = [sp for sp in specs_am if sp.get("left") == "岚山补货"]
        self.assertEqual(len(restock_am), 0)
        cl_am = [sp for sp in specs_am if sp.get("row_group") == "store_checklist"]
        self.assertEqual([(sp["left"], sp["right"]) for sp in cl_am], [("①0金", "老板赠礼")])
        self.assertEqual(trough_am, "商店｜先领①老板赠礼")
        self.assertNotIn("买5赠礼", trough_am)
        self.assertNotIn("薪火之灯", _flatten_output(specs_am, trough_am))
        self.assertNotIn("极寒降温", _flatten_output(specs_am, trough_am))

    def test_blizzard_disables_predictive_weekend_click_and_handles_frozen_store_items(self) -> None:
        rect = (0, 0, 1600, 900)
        px, py = int(1600 * 0.84), int(900 * 0.86)
        # 1. 雪原禁用无超时外出点击预切，老剧本 ch5 保持可用
        st_blz_wk = _blizzard_state(chapter_cfg_id=6, round_type=2)
        st_ch5_wk = {"chapter_cfg_id": 5, "round_type": 2}
        self.assertFalse(hud_badges.hit_test_weekend_outing_entry_click("weekend_main", st_blz_wk, rect, px, py))
        self.assertTrue(hud_badges.hit_test_weekend_outing_entry_click("weekend_main", st_ch5_wk, rect, px, py))

        # 2. 商店冰封商品：不再绘制遮挡关闭 X 的「冰封」胶囊，但后台仍排除冻结商品不计入决赛清仓与可补货；买5文案无「0元礼」
        st_frz = _blizzard_state(
            chapter_cfg_id=7,
            exp_round=43,
            round_type=3,
            left_round=0,
            gold=200,
            normal_store_buy_cnt=2,
            store_items=[
                {"id": 31077, "num": 1, "price": 100, "frozen": True},
                {"id": 31031, "num": 2, "price": 60, "frozen": False},
            ],
        )
        specs_f, trough_f = hud_badges.build_badges_for_mode(
            "store",
            st_frz,
            store_item_catalog=coach_catalogs.BLIZZARD_STORE_ITEM_CATALOG,
        )
        by_left = {sp.get("left"): sp for sp in specs_f}
        self.assertNotIn("冰封", by_left)
        self.assertNotIn("冰封", _flatten_output(specs_f, trough_f))
        self.assertNotIn("买5赠礼", by_left)
        self.assertNotIn("买5赠礼", trough_f)
        self.assertNotIn("0元礼", _flatten_output(specs_f, trough_f))
        # 冻结的 31077 不应出现在决赛清仓推荐中，也不计入可补货（仅未冻结的 31031 计入）
        flat_f = _flatten_output(specs_f, trough_f)
        self.assertEqual(trough_f, "决赛清仓｜先买①运控秘籍 · 共2件/120金")
        self.assertIn("运控秘籍", flat_f)
        self.assertNotIn("特调专属饮料+", flat_f)
        self.assertNotIn("岚山补货", flat_f)
        sum_frz = hud_badges.build_blizzard_shop_status_summary(st_frz, catalog=coach_catalogs.BLIZZARD_STORE_ITEM_CATALOG)
        self.assertIn("可补1件", sum_frz["restock_text"])

    def test_blizzard_weekday_trough_hides_redundant_left_panel_info_and_compacts_lamp_tips(self) -> None:
        """雪原平日顶栏严禁重复展示左侧面板已可见的温度、建筑缺材与暴风雪算术缺口，仅保留灯熟度与隐藏前瞻/Buff。"""
        scored = [{"idx": 1, "name": "1号·投射", "score": 120.0, "hud_tags": [], "cmd": {"ps": -18}}]

        # 1) 01训开局 (-35°C极寒, 三建筑 5/10, 带 0 熟薪火之灯) -> 极简只留「01训｜灯0/100」
        st_r1 = _blizzard_state(
            chapter_cfg_id=6,
            round=1,
            exp_round=1,
            temperature=-35,
            temperature_tier="extreme_cold",
            lamp_trammel=0,
            supactor_card_to_cfg={9001: 11010},
            building_levels_by_mat={21: 0, 22: 0, 23: 0},
            building_materials={21: 5, 22: 5, 23: 5},
        )
        t_r1 = hud_badges.strip_markup_to_clean_text(hud_badges.build_blizzard_weekday_trough_line(st_r1, scored))
        self.assertEqual(t_r1, "01训｜灯0/100")

        # 2) W4~W5 极寒/温泉周也不显示温度缺口、最省建筑缺材与温泉旁白，但保留压缩后的下训灯回体前瞻与商店 Buff
        st_e25 = _blizzard_state(
            chapter_cfg_id=6,
            round=18,
            exp_round=25,
            temperature=-21,
            temperature_tier="severe_cold",
            lamp_trammel=50,
            supactor_card_to_cfg={9001: 11010},
            active_states={9903412, 9903414},
            building_levels_by_mat={21: 5, 22: 3, 23: 7},
            building_materials={21: 2, 22: 10, 23: 33},
        )
        t_e25 = hud_badges.strip_markup_to_clean_text(
            hud_badges.build_blizzard_weekday_trough_line(
                st_e25,
                scored,
                format_weekday_hud_tips_fn=lambda *_a, **_kw: [
                    "🏮薪火之灯50熟：下训前可触发回体(+40体/+40金)  ·  特训牛奶2天",
                    "♨️温泉合宿(R22~R25全设施Lv5)",
                ],
            )
        )
        self.assertEqual(t_e25, "18训｜灯50/100 · 下训灯50+40体 · 特训牛奶2天")
        for redundant in ("°C", "极寒", "严寒", "距R", "最省", "差15材", "温泉合宿", "雪灯祭"):
            self.assertNotIn(redundant, t_e25)
        for bad in _FORBIDDEN_PREACH_WORDS:
            self.assertNotIn(bad, t_e25)

        # 3) 70/100 熟前瞻短语压缩核验
        st_70 = _blizzard_state(chapter_cfg_id=7, round=20, exp_round=28, lamp_trammel=70, supactor_card_to_cfg={9001: 11010})
        t_70 = hud_badges.strip_markup_to_clean_text(
            hud_badges.build_blizzard_weekday_trough_line(
                st_70,
                scored,
                format_weekday_hud_tips_fn=lambda *_a, **_kw: ["🏮薪火之灯70熟：下训前可触发事件(+60体/上限+100)"],
            )
        )
        self.assertEqual(t_70, "20训｜灯70/100 · 下训灯70+60体")

    def test_shop_recommend_badge_never_truncates_avg_real_tag(self) -> None:
        """右上角商店推荐胶囊完整展示实得/实均短标签，绝不截断成残缺 `实均+)`。"""
        self.assertEqual(
            hud_badges._shorten_buy_tag("防守秘籍(60金+20防守·实+12)"),
            "实+12",
        )
        self.assertEqual(
            hud_badges._shorten_buy_tag("特调专属饮料(随机推+24 · 实均+21.5)"),
            "实均+21.5",
        )
        self.assertEqual(
            hud_badges._shorten_buy_tag("特调专属饮料(随机推+24·投射/弹跳)"),
            "推+24",
        )

        st_wk = _blizzard_state(chapter_cfg_id=6, round_type=2, gold=200)
        wk_adv = {
            "best_act": (12, 17),
            "best_ev": 180.0,
            "net_best_ev": 120.0,
            "best_compact": "商业街",
            "act_ev_map": {(12, 17): {"total_ev": 180.0, "net_total_ev": 120.0}},
            "recommended_shop_buys": [
                {"id": 31027, "count": 1, "cat": "stat", "reason": "防守秘籍(60金+20防守·实+12)"},
                {"id": 31076, "count": 1, "cat": "stat", "reason": "特调专属饮料(随机推+24 · 实均+18)"},
            ],
        }
        specs = hud_badges._build_weekend_stacked_side_specs(
            wk_adv,
            rx=0.972,
            ry=0.118,
            catalog=coach_catalogs.BLIZZARD_STORE_ITEM_CATALOG,
            state=st_wk,
        )
        shop_sp = next(sp for sp in specs if sp.get("left") == "商店")
        self.assertIn("防守秘籍", shop_sp["right"])
        self.assertIn("特调专属饮料", shop_sp["right"])
        self.assertNotIn("实均+)", shop_sp["right"])
        self.assertNotIn("实+12", shop_sp["right"])

    def test_blizzard_unknown_gasha_honest_muted_badge_and_never_steals_star(self) -> None:
        """未知 30xxx 挂平静 muted 标（未收录/识卡中）、不显假 EV、绝不抢 ★ 头标、绝不挤飞已知第二/三卡。"""
        # 1) 池含 1 张未收录未知卡 (即便排在前面且带假高 ev) + 2 张已知卡 (30011 EV 99 & 30009 EV 60)
        wk_mix = {
            "day_tag": "周六",
            "best_compact": "商业街",
            "scored_gashapon": [
                {"idx": 1, "cfg_id": 30061, "is_unknown_cfg": True, "tier_ico": "🔵", "price": 60, "ev": 177.0, "net_ev": 153.0, "short_tag": "🔵未收录#30061"},
                {"idx": 2, "cfg_id": 30009, "is_unknown_cfg": False, "tier_ico": "🔵", "price": 30, "ev": 60.0, "net_ev": 48.0, "short_tag": "🔵意识+30(+28)"},
                {"idx": 3, "cfg_id": 30011, "is_unknown_cfg": False, "tier_ico": "🟣", "price": 40, "ev": 99.0, "net_ev": 82.0, "short_tag": "🟣弹跳+48(+45)"},
            ],
        }
        st_idle = _blizzard_state(chapter_cfg_id=6, round_type=2, gold=180, _blizzard_gasha_ocr_pending=False)
        specs_idle, _ = hud_badges.build_badges_for_mode("weekend_gashapon", st_idle, last_wk_adv=wk_mix)
        self.assertEqual(len(specs_idle), 3)

        # 按 rx 定位三张卡：1 左、2 中、3 右
        specs_by_right = {sp["right"]: sp for sp in specs_idle}
        sp_unk = specs_by_right["🔵#30061"]
        sp_best = specs_by_right["🟣弹跳+48(+45)"]
        sp_sec = specs_by_right["🔵意识+30(+28)"]

        self.assertEqual(sp_unk["style"], "muted")
        self.assertEqual(sp_unk["left"], "未收录")
        self.assertNotIn("EV", sp_unk["left"])
        self.assertNotIn("★", sp_unk["left"])

        self.assertEqual(sp_best["style"], "best")
        self.assertIn("★", sp_best["left"])
        self.assertIn("EV 99", sp_best["left"])

        self.assertEqual(sp_sec["style"], "second")
        self.assertIn("EV 60", sp_sec["left"])

        # 2) OCR 识卡进行中：平静灰标切为「识卡中」，仍不显假 EV 不抢 ★
        st_pend = _blizzard_state(chapter_cfg_id=6, round_type=2, gold=180, _blizzard_gasha_ocr_pending=True)
        specs_pend, _ = hud_badges.build_badges_for_mode("weekend_gashapon", st_pend, last_wk_adv=wk_mix)
        sp_unk_p = next(sp for sp in specs_pend if sp["right"] == "🔵#30061")
        self.assertEqual(sp_unk_p["style"], "muted")
        self.assertEqual(sp_unk_p["left"], "识卡中")

        # 3) 全池均为未收录未知卡：全部挂平静 muted 标，无任何 ★ 瞎指挥
        wk_all_unk = {
            "day_tag": "周六",
            "best_compact": "商业街",
            "scored_gashapon": [
                {"idx": 1, "cfg_id": 30061, "is_unknown_cfg": True, "price": 60, "ev": 24.0, "net_ev": 10.0, "short_tag": "🔵未收录#30061"},
                {"idx": 2, "cfg_id": 30053, "is_unknown_cfg": True, "price": 80, "ev": 38.0, "net_ev": 15.0, "short_tag": "🟣未收录#30053"},
                {"idx": 3, "cfg_id": 30057, "is_unknown_cfg": True, "price": 100, "ev": 52.0, "net_ev": 20.0, "short_tag": "✨未收录#30057"},
            ],
        }
        specs_all_u, _ = hud_badges.build_badges_for_mode("weekend_gashapon", st_idle, last_wk_adv=wk_all_unk)
        self.assertEqual(len(specs_all_u), 3)
        for sp in specs_all_u:
            self.assertEqual(sp["style"], "muted")
            self.assertEqual(sp["left"], "未收录")
            self.assertNotIn("★", sp["left"])
            self.assertNotIn("EV", sp["left"])

    def test_blizzard_deferred_free_gift_silent_on_weekday_and_explained_in_store(self) -> None:
        """平日餐车未满时 31222/31223 主界面静默，进商店温和用「建筑加成」说明，周末/刷店前恢复领奖提示。"""
        st_wd = _blizzard_state(
            chapter_cfg_id=6,
            exp_round=18,
            round=12,
            round_type=1,
            normal_store_buy_cnt=5,
            building_levels_by_mat={21: 4, 22: 3, 23: 4},
            store_items=[{"id": 31222, "num": 1, "price": 0, "orig_price": 0}],
        )
        # 1) 进商店：不再展示「买5赠礼」冗余计数胶囊，顶栏温和用「建筑加成」说明且零 PPA 黑话
        specs_st, trough_st = hud_badges.build_badges_for_mode(
            "store",
            st_wd,
            hud_config={"recommendations": {"shop": True}},
            store_item_catalog=coach_catalogs.BLIZZARD_STORE_ITEM_CATALOG,
            extract_weekday_shop_badge_fn=lambda _s, _sc: "",
            format_weekday_shop_tip_fn=lambda _s, **kw: "",
        )
        self.assertFalse(any(sp.get("left") == "买5赠礼" for sp in specs_st))
        self.assertEqual(trough_st, "商店｜赠礼留周末领")
        self.assertNotIn("买5赠礼", trough_st)
        self.assertNotIn("PPA", _flatten_output(specs_st, trough_st))

        # 1b) W1 周末（首店跨周未刷新）白神的馈赠 30021：不再误报「留周末领」，改为「留刷店前领」且说明事件加成
        st_w1_sun = _blizzard_state(
            chapter_cfg_id=6,
            exp_round=7,
            round=7,
            round_type=2,
            gold=339,
            normal_store_buy_cnt=1,
            building_levels_by_mat={21: 1, 22: 1, 23: 1},
            store_items=[{"id": 30021, "num": 1, "price": 0, "orig_price": 0}],
        )
        st_w1_sun["teammate_char_ids"] = [1045]
        sum_w1 = hud_badges.build_blizzard_shop_status_summary(
            st_w1_sun, catalog=coach_catalogs.BLIZZARD_STORE_ITEM_CATALOG
        )
        self.assertTrue(sum_w1["has_deferred_gift"])
        self.assertEqual(sum_w1["deferred_gift_badge"], "商店｜赠礼留刷店前领")
        self.assertIn("事件加成", sum_w1["gift_text"])
        self.assertNotIn("餐车建筑加成", sum_w1["gift_text"])
        _sp_w1, trough_w1 = hud_badges.build_badges_for_mode(
            "store",
            st_w1_sun,
            hud_config={"recommendations": {"shop": True}},
            store_item_catalog=coach_catalogs.BLIZZARD_STORE_ITEM_CATALOG,
            extract_weekday_shop_badge_fn=lambda _s, _sc: "",
            format_weekday_shop_tip_fn=lambda _s, **kw: "",
        )
        self.assertEqual(trough_w1, "商店｜赠礼留刷店前领")
        self.assertNotIn("留周末领", trough_w1)

        # 2) 非决赛比赛日主界面同样不催领留置期赠礼
        st_match = dict(st_wd, exp_round=15, round_type=3)
        specs_m, trough_m = hud_badges.build_badges_for_mode(
            "match_ready",
            st_match,
            hud_config={"recommendations": {"shop": True}},
            store_item_catalog=coach_catalogs.BLIZZARD_STORE_ITEM_CATALOG,
            extract_weekday_shop_badge_fn=lambda _s, _sc: "",
        )
        self.assertFalse(any(sp.get("left") == "商店" for sp in specs_m))
        self.assertNotIn("0金", trough_m)

        # 3) 周末进店：不再留置，底部恢复 0金 贴纸且剥离括号后缀，不挂冗余「买5赠礼」进度胶囊
        st_wknd = dict(st_wd, exp_round=20, round_type=2)
        specs_wk, trough_wk = hud_badges.build_badges_for_mode(
            "store",
            st_wknd,
            hud_config={"recommendations": {"shop": True}},
            store_item_catalog=coach_catalogs.BLIZZARD_STORE_ITEM_CATALOG,
            last_wk_adv={"hud_free_tip": "🎁 0金：买5赠礼", "recommended_shop_buys": []},
        )
        self.assertFalse(any(sp.get("left") == "买5赠礼" for sp in specs_wk))
        self.assertEqual(trough_wk, "商店｜先领①买5赠礼")
        wk_cl = [sp for sp in specs_wk if sp.get("row_group") == "store_checklist"]
        self.assertEqual([(sp["left"], sp["right"]) for sp in wk_cl], [("①0金", "买5赠礼")])

        # 4) 端到端回归：30 件(31224)与 60 件(31226)神秘补给箱、以及强化Ⅰ档 31227/31228/31229/31231 周末进店正常显示对应名称，不回退成 道具#ID
        import ev_engine
        strat = coach_catalogs.load_strategy("store_flow")
        for gift_id, buy_cnt, exp_name in (
            (31224, 30, "神秘补给箱"),
            (31226, 60, "神秘补给箱"),
            (31227, 5, "买5赠礼"),
            (31228, 15, "神秘补给箱"),
            (31229, 30, "豪华补给箱"),
            (31231, 60, "豪华补给箱"),
        ):
            st_g = dict(
                st_wd,
                exp_round=35,
                round=22,
                round_type=2,
                gold=200,
                normal_store_buy_cnt=buy_cnt,
                store_items=[{"id": gift_id, "num": 1, "price": 0, "orig_price": 0}],
            )
            wk_adv_g = ev_engine.evaluate_weekend_and_shop(st_g, strat)
            specs_g, trough_g = hud_badges.build_badges_for_mode(
                "store",
                st_g,
                hud_config={"recommendations": {"shop": True}},
                store_item_catalog=coach_catalogs.BLIZZARD_STORE_ITEM_CATALOG,
                last_wk_adv=wk_adv_g,
            )
            flat_g = _flatten_output(specs_g, trough_g)
            self.assertIn(exp_name, flat_g)
            self.assertNotIn(f"道具#{gift_id}", flat_g)
            self.assertNotIn("随机+", flat_g)

    def test_story_choice_blizzard_skill_event_badge(self):
        """《雪原的历练》HUD 贴纸在选项 2 挂金色「★ 必选技能」角标，选项 1 降为 muted 备选。"""
        import ev_engine

        strat = coach_catalogs.load_strategy("training_flow")
        st = _blizzard_state(chapter_cfg_id=6, exp_round=39, round=25, ps=30, gold=100)
        adv = ev_engine.evaluate_story_event("6103208", "雪原的历练", st, strat, {})
        specs, trough = hud_badges.build_badges_for_mode(
            "story_choice",
            st,
            hud_config={"recommendations": {"story": True}, "show_secondary_badges": True},
            last_story_adv=adv,
        )
        self.assertEqual(len(specs), 2)
        self.assertEqual(specs[0]["left"], "★ 必选技能")
        self.assertEqual(specs[0]["style"], "best")
        self.assertIn("踏雪游龙", specs[0]["right"])
        self.assertEqual(specs[1]["style"], "muted")
        self.assertEqual(trough, "")

    def test_story_choice_firelamp_vertical_layout_and_clean_copy(self):
        """回归：薪火之灯-70/100熟不被老口哨70/71截胡、角标对齐竖排三选一正上方且文案不截断不漏括号。"""
        import ev_engine

        strat = coach_catalogs.load_strategy("training_flow")
        st = _blizzard_state(
            chapter_cfg_id=6,
            exp_round=9,
            round=7,
            ps=130,
            gold=428,
            has_lamp=True,
            lamp_trammel=75,
            props={101: 400, 102: 400, 103: 400, 104: 400, 105: 400, 106: 400},
            prop_max={101: 1800, 102: 1800, 103: 1800, 104: 1800, 105: 1800, 106: 1800},
        )
        # 构造带真实 event_choices.json 形态的 6101004（含 br1=random_max_prop:100, br2=ps:68, br3=coins:50）
        edb = {
            "6101004": {
                "name": "薪火之灯-70熟练度",
                "branches": {
                    "1": {"count": 1, "effect_id": None, "ps": 0, "coins": 0, "props": {}, "max_props": {}, "random_max_prop": 100},
                    "2": {"count": 5, "effect_id": 6110010, "ps": 68, "coins": 0, "props": {}, "max_props": {}},
                    "3": {"count": 3, "effect_id": 6110012, "ps": 0, "coins": 50, "props": {}, "max_props": {}},
                },
            },
            "6101006": {
                "name": "薪火之灯-100熟练度",
                "branches": {
                    "2": {"count": 7, "effect_id": 6110016, "ps": 70, "coins": 0, "props": {}, "max_props": {}},
                    "3": {"count": 2, "effect_id": 6110018, "ps": 0, "coins": 50, "props": {}, "max_props": {}},
                },
            },
        }
        adv70 = ev_engine.evaluate_story_event("6101004", "薪火之灯-70熟练度", st, strat, edb)
        by_idx = {o["b_idx"]: o for o in adv70["scored_options"]}
        # 严守顺序：1=随机上限+100，2=精力+70（满体实回0 => EV=0.0，绝不串混 br1 的 12.7 EV），3=金币+50（EV=19.0）
        self.assertEqual(set(by_idx.keys()), {"1", "2", "3"})
        self.assertIn("随机1项上限+100", by_idx["1"]["effects"])
        self.assertIn("精力+70", by_idx["2"]["effects"])
        self.assertEqual(by_idx["2"]["ev"], 0.0)
        self.assertIn("金币+50", by_idx["3"]["effects"])
        self.assertAlmostEqual(by_idx["3"]["ev"], 19.0, places=1)

        specs, trough = hud_badges.build_badges_for_mode(
            "story_choice",
            st,
            hud_config={"recommendations": {"story": True}, "show_secondary_badges": True},
            last_story_adv=adv70,
            anchors=hud_badges.load_ui_anchor_coords(),
        )
        self.assertEqual(len(specs), 3)
        # 剧情选项页已由按钮正上方贴纸直接给出收益与 EV，顶栏不再挂老旧重复横条
        self.assertEqual(trough, "")
        # 保留标题精简工具自身单测覆盖，确保其他引用口径不退化
        self.assertEqual(hud_badges._format_story_trough_title("薪火之灯-70熟练度"), "薪火之灯70熟")
        # 全部落在竖排三选一居中正上方（rx=0.500，ry 依次对应 1/2/3 号按钮上沿，不再落在底部 0.825）
        for sp in specs:
            self.assertAlmostEqual(sp["rx"], 0.500, places=3)
            self.assertLess(sp["ry"], 0.60)
            # 无残缺左括号、无残余骰子符号
            self.assertEqual(sp["right"].count("("), sp["right"].count(")"), sp["right"])
            self.assertNotIn("🎲", sp["right"])
        by_ry = sorted(specs, key=lambda x: x["ry"])
        self.assertIn("随机上限+100", by_ry[0]["right"])
        self.assertIn("精力+70", by_ry[1]["right"])
        self.assertIn("满体溢出", by_ry[1]["right"])
        self.assertIn("金币+50", by_ry[2]["right"])
        self.assertEqual(by_ry[2]["style"], "best")

        # 6101006（薪火之灯-100熟练度）同样不被老口哨 71 截胡
        adv100 = ev_engine.evaluate_story_event("6101006", "薪火之灯-100熟练度", st, strat, edb)
        by_idx_100 = {o["b_idx"]: o for o in adv100["scored_options"]}
        self.assertEqual(set(by_idx_100.keys()), {"1", "2", "3"})
        self.assertIn("随机1项上限+100", by_idx_100["1"]["effects"])
        self.assertIn("精力+70", by_idx_100["2"]["effects"])
        self.assertEqual(by_idx_100["2"]["ev"], 0.0)
        self.assertIn("金币+50", by_idx_100["3"]["effects"])

        # 横排三选一（400105 理事长的神秘理疗）保持底部横排不变
        self.assertEqual(hud_badges.resolve_story_option_layout("400105", "理事长的神秘理疗", 3), "three_options")
        self.assertEqual(hud_badges.resolve_story_option_layout("5200094", "神秘的梦", 3), "three_options")
        self.assertEqual(hud_badges.resolve_story_option_layout("70", "器材加成-70熟练度", 3), "vertical_three_options")
        self.assertEqual(hud_badges.resolve_story_option_layout("910021", "陌生人来访", 2), "vertical_two_options")
        self.assertEqual(hud_badges.resolve_story_option_layout("36004010", "瓶中青芽·一", 2), "vertical_two_options")
        self.assertEqual(hud_badges.resolve_story_option_layout("31003010", "一砖入魂·一", 2), "vertical_two_options")
        self.assertEqual(hud_badges.resolve_story_option_layout("39009010", "未来新器材·一", 2), "vertical_two_options")
        self.assertEqual(hud_badges.resolve_story_option_layout("5300226", "经理技能事件", 2), "two_options")

    def test_final_match_shop_clearance_optimal_knapsack_and_hud_sync(self) -> None:
        """实机回归：决战前商店清仓走精确有界背包，绝不把互斥货平铺一排，正确处理跨1200折半、买5赠礼、0金送钱与牧场牛奶。"""
        import live_coach as lc

        base_items = [
            {"id": 31028, "num": 1, "price": 95, "frozen": False},  # 防守秘籍+
            {"id": 31040, "num": 2, "price": 95, "frozen": False},  # 意识秘籍+
            {"id": 31027, "num": 2, "price": 55, "frozen": False},  # 防守秘籍
            {"id": 31031, "num": 2, "price": 55, "frozen": False},  # 运控秘籍
            {"id": 31039, "num": 2, "price": 55, "frozen": False},  # 意识秘籍
            {"id": 31076, "num": 1, "price": 55, "frozen": False},  # 特调专属饮料
            {"id": 31083, "num": 2, "price": 55, "frozen": False},  # 摇摆专属饮料（110金双买<95金单买40点）
            {"id": 31999, "num": 2, "price": 20, "frozen": False},  # 未知道具(待核验EV=0)
        ]

        # 1) 实机 127 金 R49 现场（全6维>=1200）：只给唯一最优 1x95 金，不平铺 4+3 互斥项、不推未知 31999
        st_127 = _blizzard_state(
            chapter_cfg_id=6,
            exp_round=49,
            round_type=3,
            left_round=0,
            gold=127,
            ps=65,
            props={101: 1321, 102: 2200, 103: 1356, 104: 2614, 105: 1246, 106: 1297},
            prop_max={101: 1713, 102: 2500, 103: 2513, 104: 2800, 105: 2075, 106: 2161},
            store_ppa={0: 15, 1: 15, 2: 35, 3: 30, 4: 30, 5: 30},
            store_extra_effect_pct=12,
            normal_store_buy_cnt=22,
            store_items=base_items,
        )
        plan_127 = lc.plan_final_match_shop_clearance(st_127)
        self.assertEqual(plan_127["cost"], 95)
        self.assertEqual(len(plan_127["items"]), 1)
        self.assertNotIn(31999, [x["id"] for x in plan_127["items"]])

        specs_s, tr_s = hud_badges.build_badges_for_mode("store", st_127, hud_config={"recommendations": {"shop": True}})
        cl_s = [sp for sp in specs_s if sp.get("row_group") == "store_checklist"]
        self.assertEqual(len(cl_s), 1)
        self.assertEqual(tr_s, "决赛清仓｜先买①防守秘籍+ · 95金")
        self.assertNotIn("其余", _flatten_output(specs_s, tr_s))
        self.assertNotIn("摇摆专属饮料", _flatten_output(specs_s, tr_s))

        specs_m, tr_m = hud_badges.build_badges_for_mode("match_ready", st_127, hud_config={"recommendations": {"shop": True}})
        self.assertIn("花95金", tr_m)
        self.assertTrue(any(sp.get("left") == "决赛清仓" and "95金" in sp.get("right", "") for sp in specs_m))

        # 2) 同 127 金若运控=1150 (<1200 不折半)：2x55 运控秘籍反超 1x95
        st_under = dict(st_127, props={**st_127["props"], 105: 1150})
        plan_u = lc.plan_final_match_shop_clearance(st_under)
        self.assertEqual(plan_u["cost"], 110)
        self.assertEqual([(x["id"], x["count"]) for x in plan_u["items"]], [(31031, 2)])
        specs_u, tr_u = hud_badges.build_badges_for_mode("store", st_under, hud_config={"recommendations": {"shop": True}})
        cl_u = [sp for sp in specs_u if sp.get("row_group") == "store_checklist"]
        self.assertEqual([(sp["left"], sp["right"], sp["style"]) for sp in cl_u], [("①买×2", "运控秘籍 · 55金", "best")])
        self.assertEqual(tr_u, "决赛清仓｜先买①运控秘籍 · 共2件/110金")

        # 3) 雪原买5赠礼凑单跳档（normal_store_buy_cnt=3）：买 2x55 凑满5件触发买5赠礼反超 1x95
        st_gift5 = dict(st_127, normal_store_buy_cnt=3)
        plan_g5 = lc.plan_final_match_shop_clearance(st_gift5)
        self.assertEqual(plan_g5["cost"], 110)
        self.assertIn("买5赠礼", plan_g5["gift_triggered"])
        self.assertEqual(sum(x["count"] for x in plan_g5["items"]), 2)

        # 4) 0金老板的赠礼(50金) 自动计入后续清仓预算（60+50=110 解锁 100金 秘籍+）
        st_free_g = dict(
            st_127,
            gold=60,
            store_items=[
                {"id": 31056, "num": 1, "price": 0, "frozen": False},
                {"id": 31028, "num": 1, "price": 100, "frozen": False},
                {"id": 31027, "num": 1, "price": 60, "frozen": False},
            ],
        )
        plan_fg = lc.plan_final_match_shop_clearance(st_free_g)
        self.assertEqual(plan_fg["effective_gold"], 110)
        self.assertEqual(plan_fg["cost"], 100)
        self.assertEqual([(x["id"], x["kind"]) for x in plan_fg["items"]], [(31056, "free_urgent"), (31028, "stat")])

        # 5) 带正属性体力药（31200 牧场牛奶 70金 +30推）在决赛清仓被纳入预算求解
        st_milk = dict(
            st_127,
            gold=70,
            store_items=[
                {"id": 31028, "num": 1, "price": 95, "frozen": False},
                {"id": 31200, "num": 1, "price": 70, "frozen": False},
            ],
        )
        plan_mk = lc.plan_final_match_shop_clearance(st_milk)
        self.assertEqual([(x["id"], x["count"]) for x in plan_mk["items"]], [(31200, 1)])

        # 6) 买完后仅余 32 金无正收益可买项：店内清空贴纸提示可开赛，进店前不再催进空店
        st_rem = dict(st_127, gold=32)
        specs_rs, tr_rs = hud_badges.build_badges_for_mode("store", st_rem, hud_config={"recommendations": {"shop": True}})
        self.assertEqual([sp for sp in specs_rs if sp.get("row_group") == "store_checklist"], [])
        self.assertEqual(tr_rs, "决赛清仓｜余32金 · 可开赛")
        specs_rm, tr_rm = hud_badges.build_badges_for_mode("match_ready", st_rem, hud_config={"recommendations": {"shop": True}})
        self.assertFalse(any(sp.get("left") == "决赛清仓" for sp in specs_rm))
        self.assertIn("直接开赛", _flatten_output(specs_rm, tr_rm))

        # 7) 独立兜底路径（未注册回调时）同样严守预算、不平铺超支组合
        fb_plan = hud_badges._fallback_final_match_shop_clearance(st_127, coach_catalogs.BLIZZARD_STORE_ITEM_CATALOG)
        self.assertLessEqual(fb_plan["cost"], 127)
        self.assertEqual(len(fb_plan["items"]), 1)
        self.assertNotIn(31999, [x["id"] for x in fb_plan["items"]])

    def test_store_purchase_order_hinata_rebate_dependency_and_restock_priority(self):
        """商店购买顺序守卫：
        1) 决赛清仓带 1047 日向巡需先买便宜件触发 +30 金返现才能解锁贵货时，返回顺序必须可执行（便宜垫件排在贵货前）；
        2) 雪原带岚山且已补 < 6 次时，同桶商品里可触发补货的自动优先排 ①，且商店画面不绘制重复「岚山补货」气泡。
        """
        import live_coach as lc

        # 1) 日向巡 1047，已买 2 件，手里 85 金：
        #    货架有 15 金便宜秘籍(31025) + 95 金高级秘籍(31028)；
        #    必须先买 15 金凑满 3 件触发 +30 金返现（85 - 15 + 30 = 100 金）才能买 95 金秘籍！
        st_hinata = _blizzard_state(
            chapter_cfg_id=6,
            exp_round=49,
            round_type=3,
            left_round=0,
            gold=85,
            main_char_id=1019,
            teammate_char_ids=[1047, 1041, 1030, 1006],
            normal_store_buy_cnt=2,
            props={101: 900, 102: 900, 103: 900, 104: 900, 105: 900, 106: 900},
            prop_max={k: 2000 for k in range(101, 107)},
            store_items=[
                {"id": 31025, "num": 1, "price": 15, "frozen": False},  # 投射秘籍(便宜垫件)
                {"id": 31028, "num": 1, "price": 95, "frozen": False},  # 防守秘籍+(高EV贵货)
            ],
        )
        plan_h = lc.plan_final_match_shop_clearance(st_hinata)
        ids_order = [int(x["id"]) for x in plan_h["items"]]
        self.assertEqual(ids_order, [31025, 31028], f"带日向返现依赖时便宜垫件必须排在贵货前: {plan_h}")

        specs_h, trough_h = hud_badges.build_badges_for_mode("store", st_hinata, hud_config={"recommendations": {"shop": True}})
        cl_h = [(sp["left"], sp["right"]) for sp in specs_h if sp.get("row_group") == "store_checklist"]
        self.assertEqual(cl_h[0][0], "①买")
        self.assertIn("15金", cl_h[0][1])
        self.assertEqual(cl_h[1][0], "②买")
        self.assertIn("95金", cl_h[1][1])
        self.assertTrue(trough_h.startswith("决赛清仓｜先买①"))
        self.assertFalse(any(sp.get("left") == "岚山补货" for sp in specs_h))

        # 2) 雪原带岚山且已补 1/6 次：同桶待买项中，可触发补货(31031 原价>0)应排在不可补货项(31999 未知原价)之前
        st_rst = _blizzard_state(
            chapter_cfg_id=6,
            exp_round=6,
            round_type=2,
            weekend_day=1,
            gold=200,
            main_char_id=1019,
            teammate_char_ids=[1041, 1030, 1006, 1020],
            item_restock_tbl={31001: 1},
            store_items=[
                {"id": 31999, "num": 1, "price": 20, "orig_price": None},
                {"id": 31031, "num": 2, "price": 30, "orig_price": 60},
            ],
        )
        wk_rst = {
            "day_tag": "第1周·周六",
            "recommended_shop_buys": [
                {"id": 31999, "count": 1, "cat": "stat", "price": 20, "reason": "商店好货(杂项)"},
                {"id": 31031, "count": 2, "cat": "stat", "price": 30, "reason": "周末投资(运控秘籍)"},
            ],
        }
        specs_r, trough_r = hud_badges.build_badges_for_mode(
            "store",
            st_rst,
            last_wk_adv=wk_rst,
            hud_config={"recommendations": {"shop": True}},
            store_item_catalog=coach_catalogs.BLIZZARD_STORE_ITEM_CATALOG,
        )
        self.assertFalse(any(sp.get("left") == "岚山补货" for sp in specs_r))
        cl_r = [(sp["left"], sp["right"], sp["style"]) for sp in specs_r if sp.get("row_group") == "store_checklist"]
        self.assertEqual(cl_r[0], ("①买×2", "运控秘籍 · 30金", "best"))
        self.assertEqual(cl_r[1][0], "②买")
        self.assertEqual(trough_r, "商店｜先买①运控秘籍 · 共3件")

    def test_pre_store_bulk_shop_pills_collapsed_and_verified_shirakami_names(self) -> None:
        """2026-12-26 实机回归：进商店前 >=3 种大扫货折叠为单条清爽摘要胶囊，不炸出 4 条长胶囊；白神实锤原名准确。"""
        st_wk = _blizzard_state(
            chapter_cfg_id=6,
            exp_round=14,
            round_type=2,
            weekend_day=2,
            gold=500,
            main_char_id=1045,
            teammate_char_ids=[1038, 1011, 1019, 1041],
            store_items=[
                {"id": 30007, "num": 1, "price": 0},
                {"id": 31124, "num": 2, "price": 15},
                {"id": 31023, "num": 2, "price": 30},
                {"id": 31125, "num": 2, "price": 30},
                {"id": 31076, "num": 2, "price": 30},
                {"id": 31011, "num": 2, "price": 30},
                {"id": 31007, "num": 2, "price": 40},
            ],
        )
        wk_bulk = {
            "day_tag": "第2周·周日",
            "best_ev": 420.0,
            "best_act": (10, 104),
            "best_compact": "💼轻度打工(+80金)",
            "hud_free_tip": "⚠️ 刷店前领0金：白神的训练手册",
            "recommended_shop_buys": [
                {"id": 30007, "count": 1, "cat": "free", "price": 0, "reason": "0金免费领取(白神的训练手册)"},
                {"id": 31124, "count": 2, "cat": "stat", "price": 15, "reason": "周末投资"},
                {"id": 31023, "count": 2, "cat": "stat", "price": 30, "reason": "周末投资"},
                {"id": 31125, "count": 2, "cat": "stat", "price": 30, "reason": "周末投资"},
                {"id": 31076, "count": 2, "cat": "stat", "price": 30, "reason": "周末投资"},
                {"id": 31011, "count": 2, "cat": "stat", "price": 30, "reason": "周末投资"},
                {"id": 31007, "count": 2, "cat": "stat", "price": 40, "reason": "周末投资"},
            ],
        }
        # 1) 进商店前 (weekend_main / weekend_map)：6 种×2 共 12 件(350金) 只出 1 条「商店」胶囊 + 1 条「0金·速领」胶囊
        for mode in ("weekend_main", "weekend_map"):
            specs, _ = hud_badges.build_badges_for_mode(
                mode,
                st_wk,
                last_wk_adv=wk_bulk,
                hud_config={"recommendations": {"weekend": True, "shop": True}},
                store_item_catalog=coach_catalogs.BLIZZARD_STORE_ITEM_CATALOG,
            )
            shop_pills = [sp for sp in specs if sp.get("left") == "商店"]
            free_pills = [sp for sp in specs if sp.get("left") == "0金·速领"]
            self.assertEqual(len(shop_pills), 1, f"{mode} 大扫货应收敛为 1 条商店胶囊: {shop_pills}")
            self.assertEqual(shop_pills[0]["right"], "扫货6种·共12件(350金)")
            self.assertEqual(len(free_pills), 1)
            self.assertEqual(free_pills[0]["right"], "白神的训练手册")

        # 2) 进商店后 (store)：底栏逐件贴纸依然保留 ①②③④ + 其余，① 显示「白神的训练手册」
        specs_in, trough_in = hud_badges.build_badges_for_mode(
            "store",
            st_wk,
            last_wk_adv=wk_bulk,
            hud_config={"recommendations": {"shop": True}},
            store_item_catalog=coach_catalogs.BLIZZARD_STORE_ITEM_CATALOG,
        )
        cl_in = [sp for sp in specs_in if sp.get("row_group") == "store_checklist"]
        self.assertGreaterEqual(len(cl_in), 4)
        self.assertEqual(cl_in[0]["right"], "白神的训练手册")
        self.assertIn("白神的训练手册", trough_in)

        # 3) 白神 0★ 四件套 (30007/30021/30035/30049) 与偶然饮料 (31015) 在 HUD 标签中准确解析
        self.assertEqual(hud_badges._resolve_store_item_label(30021, 0, coach_catalogs.BLIZZARD_STORE_ITEM_CATALOG, st_wk), "白神的馈赠")
        self.assertEqual(hud_badges._resolve_store_item_label(30035, 0, coach_catalogs.BLIZZARD_STORE_ITEM_CATALOG, st_wk), "白神的笔记")
        self.assertEqual(hud_badges._resolve_store_item_label(30049, 0, coach_catalogs.BLIZZARD_STORE_ITEM_CATALOG, st_wk), "白神特制饮料")
        self.assertEqual(hud_badges._resolve_store_item_label(31015, 30, coach_catalogs.BLIZZARD_STORE_ITEM_CATALOG, st_wk), "偶然饮料")
        self.assertEqual(hud_badges._resolve_store_item_label(30057, 0, coach_catalogs.BLIZZARD_STORE_ITEM_CATALOG, st_wk), "白神超强力商品")
        self.assertEqual(hud_badges._resolve_store_item_label(30088, 0, coach_catalogs.BLIZZARD_STORE_ITEM_CATALOG, st_wk), "白神超强力商品")

    def test_hud_store_checklist_respects_arashiyama_big_item_priority_over_potion_and_zero_discounted_item(self) -> None:
        """2026-12-26 回归：带岚山且已补 < 6 次时，HUD 商店贴纸严格保留引擎排好的「真免费不占槽 → 大件吃满补货 → 药水/0金折后小件」顺序。"""
        cat = coach_catalogs.BLIZZARD_STORE_ITEM_CATALOG
        st = _blizzard_state(
            chapter_cfg_id=6,
            exp_round=42,
            round_type=2,
            weekend_day=2,
            gold=500,
            main_char_id=1045,
            teammate_char_ids=[1041, 1011, 1038, 1019],
            item_restock_tbl={},
            store_items=[
                {"id": 31056, "num": 1, "price": 0, "orig_price": 0},    # 真免费不占槽
                {"id": 31015, "num": 1, "price": 0, "orig_price": 30},   # 名雪折成 0 金但会偷吃补货槽
                {"id": 31000, "num": 1, "price": 30, "orig_price": 30},  # 体力药（会偷吃补货槽）
                {"id": 31204, "num": 1, "price": 130, "orig_price": 130},  # 自选三明治（吃槽大件）
            ],
        )
        wk_adv = {
            "day_tag": "第6周·周日",
            "recommended_shop_buys": [
                {"id": 31056, "count": 1, "cat": "free", "price": 0, "reason": "0金免费领取(老板的赠礼)"},
                {"id": 31204, "count": 1, "cat": "stat", "price": 130, "arashiyama_restock_prio": True, "reason": "周末投资(自选三明治)"},
                {"id": 31000, "count": 1, "cat": "stamina", "price": 30, "reason": "买药回体"},
                {"id": 31015, "count": 1, "cat": "free", "price": 0, "reason": "0金折后领取(偶然饮料)"},
            ],
        }
        specs, trough = hud_badges.build_badges_for_mode(
            "store",
            st,
            last_wk_adv=wk_adv,
            hud_config={"recommendations": {"shop": True}},
            store_item_catalog=cat,
        )
        cl = [(sp["left"], sp["right"]) for sp in specs if sp.get("row_group") == "store_checklist"]
        self.assertEqual(len(cl), 4)
        # ① 真免费老板的赠礼(不占补货槽) → ② 吃槽大件自选三明治 → ③ 名雪0金折后偶然饮料(白嫖属性吃余槽) → ④ 体力药(最后补体免抢属性槽)
        self.assertIn("老板的赠礼", cl[0][1])
        self.assertIn("自选三明治", cl[1][1])
        self.assertIn("偶然饮料", cl[2][1])
        self.assertEqual(cl[2][0], "③折0金")
        self.assertIn("精力饮料", cl[3][1])
        self.assertIn("老板的赠礼", trough)

    def test_issue41_and_42_hud_checklist_labels_and_restock_summary(self) -> None:
        """Issue #41 & #42 HUD 回归：2★白神折0金计入可补货且贴纸标「折0金」区别于0★；大乐透(gold_arb)置顶先买。"""
        cat = coach_catalogs.BLIZZARD_STORE_ITEM_CATALOG
        st_41 = _blizzard_state(
            chapter_cfg_id=6,
            exp_round=42,
            round_type=2,
            weekend_day=2,
            gold=500,
            main_char_id=1041,
            teammate_char_ids=[1045, 1011, 1019, 1038],
            store_items=[
                {"id": 30057, "num": 1, "price": 0},
                {"id": 31040, "num": 1, "price": 70},
                {"id": 31047, "num": 1, "price": 30},
            ],
        )
        summary = hud_badges.build_blizzard_shop_status_summary(st_41, cat)
        self.assertIn(30057, summary["restockable_ids"])
        self.assertEqual(summary["zero_price_restockable_cnt"], 1)

        wk_adv = {
            "recommended_shop_buys": [
                {"id": 31040, "count": 1, "cat": "stat", "price": 70, "arashiyama_restock_prio": True, "reason": "周末投资(意识秘籍+)"},
                {"id": 30057, "count": 1, "cat": "special", "price": 0, "arashiyama_restock_prio": True, "reason": "周末投资(白神2★特供)"},
                {"id": 31047, "count": 1, "cat": "gold_arb", "price": 30, "reason": "周末投资(大乐透)"},
            ],
        }
        specs, trough = hud_badges.build_badges_for_mode(
            "store",
            st_41,
            last_wk_adv=wk_adv,
            hud_config={"recommendations": {"shop": True}},
            store_item_catalog=cat,
        )
        cl = [(sp["left"], sp["right"]) for sp in specs if sp.get("row_group") == "store_checklist"]
        self.assertEqual(cl[0], ("①买", "大乐透 · 30金"))
        self.assertEqual(cl[1], ("②买", "意识秘籍+ · 70金"))
        self.assertEqual(cl[2], ("③买", "白神超强力商品 · 折0金"))
        self.assertIn("先买①大乐透", trough)

    def test_31208_and_unknown_zero_gold_hud_defer_and_no_id_truncation(self) -> None:
        """#3 HUD 回归：31208 年货福袋准确解析；未收录 0 金道具 #31298 在 R10 静默不抢头标，R14 解封且顶栏完整展示 道具#31298 不截断。"""
        from unittest import mock

        cat = coach_catalogs.BLIZZARD_STORE_ITEM_CATALOG
        bag = {"id": 31208, "num": 1, "price": 0}
        unk = {"id": 31298, "num": 1, "price": 0}

        st_r10_unk = _blizzard_state(
            chapter_cfg_id=6, exp_round=10, round_type=1, gold=200,
            store_items=[unk],
        )
        st_r10_mix = _blizzard_state(
            chapter_cfg_id=6, exp_round=10, round_type=1, gold=200,
            store_items=[unk, bag],
        )
        st_r14_unk = _blizzard_state(
            chapter_cfg_id=6, exp_round=14, round_type=2, weekend_day=2, gold=200,
            store_items=[unk],
        )

        # 31208 内联回退表与 ID 池同步
        self.assertIn(31208, hud_badges.BLIZZARD_STORE_FREE_GIFT_IDS)
        self.assertEqual(hud_badges._resolve_store_item_label(31208, 0, cat, st_r10_mix), "年货福袋")

        with mock.patch.object(hud_badges, "get_registered_hud_callback", return_value=None):
            # 1) R10 仅未收录 #31298：不推推荐，诚实文案，进店不抢 先领①
            self.assertTrue(hud_badges._is_blizzard_deferred_free_gift_for_hud(unk, st_r10_unk, cat))
            self.assertFalse(hud_badges._is_recommended_free_item_for_hud(unk, st_r10_unk, cat))
            sum_unk = hud_badges.build_blizzard_shop_status_summary(st_r10_unk, cat)
            self.assertTrue(sum_unk["has_deferred_gift"])
            self.assertEqual(sum_unk["deferred_gift_badge"], "商店｜未收录0金留刷店前看")
            self.assertEqual(sum_unk["gift_text"], "未收录0金货可留刷店前看")

            specs_store_r10, trough_store_r10 = hud_badges.build_badges_for_mode(
                "store",
                st_r10_unk,
                hud_config={"recommendations": {"shop": True}},
                store_item_catalog=cat,
            )
            cl_r10 = [sp for sp in specs_store_r10 if sp.get("row_group") == "store_checklist"]
            self.assertEqual(cl_r10, [])
            self.assertEqual(trough_store_r10, "商店｜未收录0金留刷店前看")

            # 主界面（ycjm01 训练模式）不催领 #31298
            specs_train_r10, trough_train_r10 = hud_badges.build_badges_for_mode(
                "ycjm01",
                st_r10_unk,
                last_turn_scored=[],
                hud_config={"recommendations": {"shop": True}},
                store_item_catalog=cat,
            )
            self.assertNotIn("31298", trough_train_r10)
            self.assertFalse(any("31298" in str(sp.get("right") or "") for sp in specs_train_r10))

            # 2) 含已知赠礼 31208 时沿用已知赠礼文案
            sum_mix = hud_badges.build_blizzard_shop_status_summary(st_r10_mix, cat)
            self.assertEqual(sum_mix["deferred_gift_badge"], "商店｜赠礼留周末领")

            # 3) R14 周末（刷店前夜）：放开提示且顶栏完整展示 道具#31298，绝不截断成 道具#3129
            self.assertFalse(hud_badges._is_blizzard_deferred_free_gift_for_hud(unk, st_r14_unk, cat))
            self.assertTrue(hud_badges._is_recommended_free_item_for_hud(unk, st_r14_unk, cat))
            wk_r14 = {
                "day_tag": "第2周·周日",
                "recommended_shop_buys": [
                    {"id": 31298, "count": 1, "cat": "free", "price": 0, "reason": "0金免费领取(道具#31298)"},
                ],
            }
            specs_store_r14, trough_store_r14 = hud_badges.build_badges_for_mode(
                "store",
                st_r14_unk,
                last_wk_adv=wk_r14,
                hud_config={"recommendations": {"shop": True}},
                store_item_catalog=cat,
            )
            cl_r14 = [sp for sp in specs_store_r14 if sp.get("row_group") == "store_checklist"]
            self.assertEqual(len(cl_r14), 1)
            self.assertIn("先领①道具#31298", trough_store_r14)
            self.assertNotIn("道具#3129 ", trough_store_r14)
            self.assertFalse(trough_store_r14.endswith("道具#3129"))

    def test_blizzard_boss_gift_defer_event_label_and_cash_unlock_order(self) -> None:
        """
        雪原 31057 老板的赠礼+ 事件加成延后文案 + 缺钱/破底线动态解封 HUD 联调回归：
        1) W4 周一现金充裕、不缺体时，31057 延后不催领且文案标「等刷店前事件加成」；
        2) 同在 W4 周一低体急需 100 金酸奶+(31077) 且身上仅 60 金或 120 金时，
           主界面与进店清单均自动解封 31057 并排为 ①先领 老板的赠礼+ → ②买 酸奶+；
        3) 身上仅 10 金凑不够时绝不白拆 31057；纯吃 PPA 属性礼 31222/31223 绝不被误解封。
        """
        import ev_engine as ev

        cat = coach_catalogs.BLIZZARD_STORE_ITEM_CATALOG
        strat = {"archetype": "training_flow", "weekend_focus": "training"}
        gift_80 = {"id": 31057, "num": 1, "price": 0, "orig_price": 0}
        yogurt_100 = {"id": 31054, "num": 1, "price": 100, "orig_price": 130}

        # 1) W4 周一现金充裕不缺体：31057 延后，摘要文案明确标「等刷店前事件加成」
        st_rich = _blizzard_state(
            chapter_cfg_id=6, exp_round=22, round=15, round_type=1,
            gold=300, ps=125, building_levels_by_mat={21: 3, 22: 9, 23: 3},
            store_items=[gift_80, yogurt_100],
        )
        summary_rich = hud_badges.build_blizzard_shop_status_summary(st_rich, cat)
        self.assertTrue(summary_rich["has_deferred_gift"])
        self.assertIn("等刷店前事件加成", summary_rich["gift_text"])
        self.assertNotIn("餐车建筑加成", summary_rich["gift_text"])

        specs_store_rich, trough_store_rich = hud_badges.build_badges_for_mode(
            "store",
            st_rich,
            last_turn_scored=[],
            hud_config={"recommendations": {"shop": True}},
            store_item_catalog=cat,
            extract_weekday_shop_items_fn=ev.extract_weekday_shop_items,
            extract_weekday_shop_badge_fn=ev.extract_weekday_shop_badge,
            strategy=strat,
        )
        self.assertEqual([sp for sp in specs_store_rich if sp.get("row_group") == "store_checklist"], [])
        self.assertEqual(trough_store_rich, "商店｜赠礼留周末领")

        # 2) W4 周一低体急需 100 金酸奶+：身上 60 金（买不起）与 120 金（破留金底线）均自动解封并置顶
        scored_low_ps = [
            {"idx": 0, "name": "休息", "score": 80.0, "cmd": {"ps": 75, "fail_rate": 0, "total_stat_gain": 0}},
            {
                "idx": 1,
                "name": "弹跳",
                "score": 68.0,
                "raw_zero_fail_score": 195.0,
                "cmd": {"ps": -26, "fail_rate": 45, "total_stat_gain": 120, "mate_count": 3},
            },
        ]
        for g_val in (60, 120):
            st_need = _blizzard_state(
                chapter_cfg_id=6, exp_round=22, round=15, round_type=1,
                gold=g_val, ps=36,
                store_items=[gift_80, yogurt_100],
            )
            # 进店模式：底部清单严格排为 ①0金·速领 老板的赠礼+ → ②买药 酸奶+
            specs_st, trough_st = hud_badges.build_badges_for_mode(
                "store",
                st_need,
                last_turn_scored=scored_low_ps,
                hud_config={"recommendations": {"shop": True}},
                store_item_catalog=cat,
                extract_weekday_shop_items_fn=ev.extract_weekday_shop_items,
                extract_weekday_shop_badge_fn=ev.extract_weekday_shop_badge,
                strategy=strat,
            )
            cl = [sp for sp in specs_st if sp.get("row_group") == "store_checklist"]
            self.assertEqual(len(cl), 2, f"gold={g_val} 应输出2件清单")
            self.assertIn("①0金", cl[0]["left"])
            self.assertIn("老板的赠礼+", cl[0]["right"])
            self.assertIn("②", cl[1]["left"])
            self.assertIn("酸奶+", cl[1]["right"])
            self.assertIn("先领①老板的赠礼+", trough_st)

            # 主界面 ycjm01：商店微窗同步提示 老板的赠礼+ 与 酸奶+
            specs_tr, _ = hud_badges.build_badges_for_mode(
                "ycjm01",
                st_need,
                last_turn_scored=scored_low_ps,
                hud_config={"recommendations": {"shop": True}},
                store_item_catalog=cat,
                extract_weekday_shop_items_fn=ev.extract_weekday_shop_items,
                extract_weekday_shop_badge_fn=ev.extract_weekday_shop_badge,
                strategy=strat,
            )
            shop_txt = " ".join(str(sp.get("right") or "") for sp in specs_tr)
            self.assertIn("老板的赠礼+", shop_txt)
            self.assertIn("酸奶+", shop_txt)

        # 3) 身上仅 10 金凑不够时绝不白拆 31057
        st_10 = _blizzard_state(
            chapter_cfg_id=6, exp_round=22, round=15, round_type=1,
            gold=10, ps=36,
            store_items=[gift_80, yogurt_100],
        )
        specs_10, trough_10 = hud_badges.build_badges_for_mode(
            "store",
            st_10,
            last_turn_scored=scored_low_ps,
            hud_config={"recommendations": {"shop": True}},
            store_item_catalog=cat,
            extract_weekday_shop_items_fn=ev.extract_weekday_shop_items,
            extract_weekday_shop_badge_fn=ev.extract_weekday_shop_badge,
            strategy=strat,
        )
        self.assertEqual([sp for sp in specs_10 if sp.get("row_group") == "store_checklist"], [])
        self.assertEqual(trough_10, "商店｜赠礼留周末领")

        # 4) 纯吃 PPA 属性礼 31222/31223 绝不被缺钱逻辑误解封
        st_ppa = _blizzard_state(
            chapter_cfg_id=6, exp_round=22, round=15, round_type=1,
            gold=60, ps=36,
            store_items=[{"id": 31222, "num": 1, "price": 0}, {"id": 31223, "num": 1, "price": 0}, yogurt_100],
        )
        specs_ppa, trough_ppa = hud_badges.build_badges_for_mode(
            "store",
            st_ppa,
            last_turn_scored=scored_low_ps,
            hud_config={"recommendations": {"shop": True}},
            store_item_catalog=cat,
            extract_weekday_shop_items_fn=ev.extract_weekday_shop_items,
            extract_weekday_shop_badge_fn=ev.extract_weekday_shop_badge,
            strategy=strat,
        )
        self.assertEqual([sp for sp in specs_ppa if sp.get("row_group") == "store_checklist"], [])
        self.assertEqual(trough_ppa, "商店｜赠礼留周末领")

    def test_arashiyama_discounted_zero_checklist_order_and_label(self) -> None:
        """
        #7 HUD 回归：带岚山且本轮有剩余补货槽时，折后 0 金占槽小件 (31015) 在周末/低金/比赛日下
        均必压在可补货付费属性大件之后，且左标显『折0金』而非『0金·速领』；真免费 (31056/31222) 稳居①速领。
        """
        cat = coach_catalogs.BLIZZARD_STORE_ITEM_CATALOG
        shelf_wk = [
            {"id": 31015, "num": 1, "price": 0, "orig_price": 30},
            {"id": 31008, "num": 1, "price": 80, "orig_price": 110},
            {"id": 31019, "num": 1, "price": 30, "orig_price": 60},
            {"id": 31011, "num": 1, "price": 30, "orig_price": 60},
        ]
        st_wk = _blizzard_state(
            chapter_cfg_id=6,
            exp_round=42,
            round_type=2,
            weekend_day=2,
            gold=500,
            ps=120,
            main_char_id=1045,
            teammate_char_ids=[1011, 1038, 1041, 1019],
            item_restock_tbl={31008: 1},
            props={k: 1400 for k in range(101, 107)},
            store_items=shelf_wk,
        )
        # 1) 即使引擎在 1200+ 折半下未贴 arashiyama_restock_prio，周末拼装与 _order_store_checklist_items 仍须把 31015 压后并标『折0金』
        wk_adv = {
            "hud_free_tip": "⚠️ 刷店前领0金：偶然饮料",
            "recommended_shop_buys": [
                {"id": 31008, "count": 1, "cat": "stat", "price": 80, "reason": "全能饮料+"},
                {"id": 31019, "count": 1, "cat": "stat", "price": 30, "reason": "投射秘籍"},
                {"id": 31011, "count": 1, "cat": "stat", "price": 30, "reason": "专属饮料"},
                {"id": 31015, "count": 1, "cat": "free", "price": 0, "is_discounted_zero": True, "reason": "折0金(偶然饮料)"},
            ],
        }
        specs_wk, _ = hud_badges.build_badges_for_mode(
            "store",
            st_wk,
            last_wk_adv=wk_adv,
            hud_config={"recommendations": {"shop": True}},
            store_item_catalog=cat,
        )
        chk_wk = [sp for sp in specs_wk if sp.get("row_group") == "store_checklist"]
        self.assertEqual(len(chk_wk), 4)
        self.assertIn("偶然饮料", chk_wk[-1]["right"], f"31015 须排在付费大件后: {chk_wk}")
        self.assertEqual(chk_wk[-1]["left"], "④折0金")
        self.assertNotIn("0金·速领", " ".join(sp["left"] for sp in chk_wk))

        # 2) 低金（gold=120）且 rec_buys 故意把 31015 放在前排时，HUD 仍强制压到可补货付费大件 31019/31011 之后
        st_low = dict(st_wk, gold=120)
        wk_adv_low = {
            "hud_free_tip": "⚠️ 刷店前领0金：偶然饮料",
            "recommended_shop_buys": [
                {"id": 31015, "count": 1, "cat": "free", "price": 0, "reason": "偶然饮料"},
                {"id": 31019, "count": 1, "cat": "stat", "price": 30, "reason": "投射秘籍"},
                {"id": 31011, "count": 1, "cat": "stat", "price": 30, "reason": "专属饮料"},
            ],
        }
        specs_low, _ = hud_badges.build_badges_for_mode(
            "store",
            st_low,
            last_wk_adv=wk_adv_low,
            hud_config={"recommendations": {"shop": True}},
            store_item_catalog=cat,
        )
        chk_low = [sp for sp in specs_low if sp.get("row_group") == "store_checklist"]
        self.assertIn("偶然饮料", chk_low[-1]["right"])
        self.assertEqual(chk_low[-1]["left"], "③折0金")

        # 3) 6/6 补货槽刚满时，引擎标 inline_finish_prio=True 的焦点商品排在折0金/普通药水之前，不被插队
        st_full6 = dict(
            st_wk,
            item_restock_tbl={31008: 2, 31019: 2, 31011: 2},
            store_items=[
                {"id": 31056, "num": 1, "price": 0, "orig_price": 0},
                {"id": 31000, "num": 1, "price": 0, "orig_price": 30},
                {"id": 31015, "num": 1, "price": 0, "orig_price": 30},
                {"id": 31011, "num": 1, "price": 30, "orig_price": 60},
            ],
        )
        wk_adv_full6 = {
            "hud_free_tip": "",
            "recommended_shop_buys": [
                {"id": 31056, "count": 1, "cat": "free", "price": 0, "reason": "老板的赠礼"},
                {"id": 31011, "count": 1, "cat": "stat", "price": 30, "inline_finish_prio": True, "reason": "专属饮料"},
                {"id": 31000, "count": 1, "cat": "stamina", "price": 0, "reason": "精力饮料"},
                {"id": 31015, "count": 1, "cat": "free", "price": 0, "is_discounted_zero": True, "reason": "偶然饮料"},
            ],
        }
        specs_f6, _ = hud_badges.build_badges_for_mode(
            "store",
            st_full6,
            last_wk_adv=wk_adv_full6,
            hud_config={"recommendations": {"shop": True}},
            store_item_catalog=cat,
        )
        chk_f6 = [sp for sp in specs_f6 if sp.get("row_group") == "store_checklist"]
        self.assertEqual(len(chk_f6), 4)
        self.assertIn("赠礼", chk_f6[0]["right"], f"真免费仍居首: {chk_f6}")
        self.assertIn("专属饮料", chk_f6[1]["right"], f"6/6 满槽焦点商品须排在药水/折0金之前: {chk_f6}")

        # 3) 真免费 (31056) + 付费大件 (31008/31019) + 折0金 (31015)：真免费稳居 ①0金·速领，31015 压在 ④折0金
        st_tf = dict(st_wk, store_items=[{"id": 31056, "num": 1, "price": 0, "orig_price": 0}] + shelf_wk)
        wk_adv_tf = {
            "hud_free_tip": "⚠️ 刷店前领0金：老板的赠礼",
            "recommended_shop_buys": [
                {"id": 31056, "count": 1, "cat": "free", "price": 0, "reason": "0金免费领取(老板的赠礼)"},
                {"id": 31008, "count": 1, "cat": "stat", "price": 80, "reason": "全能饮料+"},
                {"id": 31019, "count": 1, "cat": "stat", "price": 30, "reason": "投射秘籍"},
                {"id": 31015, "count": 1, "cat": "free", "price": 0, "is_discounted_zero": True, "reason": "折0金(偶然饮料)"},
            ],
        }
        specs_tf, _ = hud_badges.build_badges_for_mode(
            "store",
            st_tf,
            last_wk_adv=wk_adv_tf,
            hud_config={"recommendations": {"shop": True}},
            store_item_catalog=cat,
        )
        chk_tf = [sp for sp in specs_tf if sp.get("row_group") == "store_checklist"]
        self.assertEqual(chk_tf[0]["left"], "①0金·速领")
        self.assertIn("老板的赠礼", chk_tf[0]["right"])
        self.assertEqual(chk_tf[-1]["left"], "④折0金")
        self.assertIn("偶然饮料", chk_tf[-1]["right"])

        # 4) 比赛日分支：同样把 31015 压在可补货付费大件之后并标『折0金』
        st_match = dict(
            st_wk,
            exp_round=29,
            round_type=3,
            building_levels_by_mat={21: 6, 22: 12, 23: 9},
            store_items=[
                {"id": 31015, "num": 1, "price": 0, "orig_price": 30},
                {"id": 31019, "num": 1, "price": 30, "orig_price": 60},
            ],
        )
        specs_m, _ = hud_badges.build_badges_for_mode(
            "store",
            st_match,
            hud_config={"recommendations": {"shop": True}},
            store_item_catalog=cat,
            extract_weekday_shop_items_fn=lambda st, sc, strategy=None: [
                {"id": 31019, "kind": "stat", "name": "投射秘籍", "count": 1, "price": 30},
                {"id": 31015, "kind": "stat", "name": "偶然饮料", "count": 1, "price": 0},
            ],
        )
        chk_m = [sp for sp in specs_m if sp.get("row_group") == "store_checklist"]
        self.assertEqual(len(chk_m), 2)
        self.assertIn("投射秘籍", chk_m[0]["right"])
        self.assertIn("偶然饮料", chk_m[1]["right"])
        self.assertEqual(chk_m[1]["left"], "②折0金")

        # 5) R35 现场回归：岚山 5/6 仅剩「精力饮料+(20金)」与「偶然饮料(折0金)」时，0金偶然饮料必先于药水吃最后 1 槽
        st_r35 = _blizzard_state(
            chapter_cfg_id=6,
            exp_round=35,
            round_type=2,
            weekend_day=2,
            gold=1221,
            ps=43,
            main_char_id=1039,
            teammate_char_ids=[1045, 1011, 1041, 1038],
            item_restock_tbl={31017: 2, 31016: 1, 31076: 2},
            store_items=[
                {"id": 31001, "num": 2, "price": 20, "orig_price": 50},
                {"id": 31015, "num": 2, "price": 0, "orig_price": 30},
            ],
        )
        # 5a) 引擎未标 prio 兜底排序也不可将折0金偶然饮料压到精力饮料+之后
        wk_r35_raw = {
            "recommended_shop_buys": [
                {"id": 31001, "count": 1, "cat": "stamina", "price": 20, "reason": "买药(精力饮料+)"},
                {"id": 31015, "count": 2, "cat": "free", "price": 0, "is_discounted_zero": True, "reason": "折0金(偶然饮料)"},
            ],
        }
        specs_r35, cap_r35 = hud_badges.build_badges_for_mode(
            "store",
            st_r35,
            last_wk_adv=wk_r35_raw,
            hud_config={"recommendations": {"shop": True}},
            store_item_catalog=cat,
        )
        chk_r35 = [sp for sp in specs_r35 if sp.get("row_group") == "store_checklist"]
        self.assertEqual([(sp["left"], sp["right"]) for sp in chk_r35], [("①折0金", "偶然饮料×2"), ("②买药", "精力饮料+ · 20金")])
        self.assertIn("先领①偶然饮料", cap_r35)

        # 5b) 0金精力饮料(31000) + 0金偶然饮料(31015)：0金偶然饮料先吃补给槽，0金精力饮料在后且标折0金
        st_zz = dict(
            st_r35,
            store_items=[
                {"id": 31000, "num": 2, "price": 0, "orig_price": 30},
                {"id": 31015, "num": 2, "price": 0, "orig_price": 30},
            ],
        )
        wk_zz = {
            "recommended_shop_buys": [
                {"id": 31000, "count": 1, "cat": "stamina", "price": 0, "reason": "买药(精力饮料)"},
                {"id": 31015, "count": 2, "cat": "free", "price": 0, "is_discounted_zero": True, "reason": "折0金(偶然饮料)"},
            ],
        }
        specs_zz, _ = hud_badges.build_badges_for_mode(
            "store",
            st_zz,
            last_wk_adv=wk_zz,
            hud_config={"recommendations": {"shop": True}},
            store_item_catalog=cat,
        )
        chk_zz = [sp for sp in specs_zz if sp.get("row_group") == "store_checklist"]
        self.assertEqual([(sp["left"], sp["right"]) for sp in chk_zz], [("①折0金", "偶然饮料×2"), ("②买药", "精力饮料 · 折0金")])

        # 5c) 0金精力饮料(31000) + 20金精力饮料+(31001) 无属性货：0金精力饮料不被误压到 20金药水之后
        st_pp = dict(
            st_r35,
            store_items=[
                {"id": 31000, "num": 1, "price": 0, "orig_price": 30},
                {"id": 31001, "num": 1, "price": 20, "orig_price": 50},
            ],
        )
        wk_pp = {
            "recommended_shop_buys": [
                {"id": 31000, "count": 1, "cat": "stamina", "price": 0, "reason": "买药(精力饮料)"},
                {"id": 31001, "count": 1, "cat": "stamina", "price": 20, "reason": "买药(精力饮料+)"},
            ],
        }
        specs_pp, _ = hud_badges.build_badges_for_mode(
            "store",
            st_pp,
            last_wk_adv=wk_pp,
            hud_config={"recommendations": {"shop": True}},
            store_item_catalog=cat,
        )
        chk_pp = [sp for sp in specs_pp if sp.get("row_group") == "store_checklist"]
        self.assertEqual([(sp["left"], sp["right"]) for sp in chk_pp], [("①买药", "精力饮料 · 折0金"), ("②买药", "精力饮料+ · 20金")])

    def test_ch6_r43_full_max_buildings_defers_to_r44_without_weekend_wording(self) -> None:
        """任务 #8 HUD 回归：ch6 R43 三建筑满级仍延后至 R44 周二刷店前领，且进店气泡不误说「留周末领」；R44 与 ch7 R43 正常放行。"""
        cat = coach_catalogs.BLIZZARD_STORE_ITEM_CATALOG
        shelf = [
            {"id": 30035, "num": 1, "price": 0, "orig_price": 0},
            {"id": 31015, "num": 1, "price": 0, "orig_price": 30},
            {"id": 31032, "num": 1, "price": 50, "orig_price": 100},
        ]
        st_r43 = _blizzard_state(
            chapter_cfg_id=6,
            exp_round=43,
            round_type=3,
            gold=500,
            ps=120,
            main_char_id=1019,
            teammate_char_ids=[1038, 1041, 1011, 1047],
            building_levels_by_mat={21: 6, 22: 12, 23: 9},
            store_ppa={0: 15, 1: 15, 2: 35, 3: 30, 4: 30, 5: 30},
            store_items=shelf,
        )
        summary_r43 = hud_badges.build_blizzard_shop_status_summary(st_r43, catalog=cat)
        self.assertTrue(summary_r43["has_deferred_gift"])
        self.assertEqual(summary_r43["deferred_gift_badge"], "商店｜赠礼留刷店前领")
        self.assertNotIn("留周末", summary_r43["deferred_gift_badge"])
        self.assertNotIn("留周末", summary_r43["gift_text"])

        specs_store, trough_store = hud_badges.build_badges_for_mode(
            "store",
            st_r43,
            hud_config={"recommendations": {"shop": True}},
            store_item_catalog=cat,
        )
        self.assertEqual(trough_store, "商店｜赠礼留刷店前领")
        self.assertNotIn("留周末", _flatten_output(specs_store, trough_store))

        specs_match, trough_match = hud_badges.build_badges_for_mode(
            "match_ready",
            st_r43,
            hud_config={"recommendations": {"shop": True}},
            store_item_catalog=cat,
        )
        self.assertNotIn("白神的笔记", _flatten_output(specs_match, trough_match))
        self.assertNotIn("偶然饮料", _flatten_output(specs_match, trough_match))

        # 切到 R44 后立即解封
        st_r44 = dict(st_r43, exp_round=44, round_type=1)
        summary_r44 = hud_badges.build_blizzard_shop_status_summary(st_r44, catalog=cat)
        self.assertFalse(summary_r44["has_deferred_gift"])

        # ch7 R43 终战清仓不受影响
        st_ch7_r43 = dict(st_r43, chapter_cfg_id=7, left_round=0)
        summary_ch7 = hud_badges.build_blizzard_shop_status_summary(st_ch7_r43, catalog=cat)
        self.assertFalse(summary_ch7["has_deferred_gift"])

    def test_zero_gold_potion_pill_stays_in_potion_track_and_discounted_zero_marked(self):
        """
        2026-12-27 实机回归：
        1) `🛒 买药 白神特制饮料(0金)` / `🛒 买药 精力饮料(0金)` 必须归入「买药」轨，严禁被 `(0金)` 正则误归「0金」轨输出 `0金 | 买药 XXX(0金)`；
        2) 进店底栏清单中，不占岚山槽的 0 金白神特制饮料保持干净原名，占岚山补给槽的折 0 金精力饮料 (31000) 明确标 `· 折0金`。
        """
        specs_shira = hud_badges._build_stacked_shop_specs("🛒 买药 白神特制饮料(0金)", rx=0.86, ry=0.22)
        self.assertEqual(len(specs_shira), 1)
        self.assertEqual(specs_shira[0]["left"], "买药")
        self.assertEqual(specs_shira[0]["right"], "白神特制饮料(0金)")

        specs_disc = hud_badges._build_stacked_shop_specs("🛒 买药 精力饮料(0金)", rx=0.86, ry=0.22)
        self.assertEqual(len(specs_disc), 1)
        self.assertEqual(specs_disc[0]["left"], "买药")
        self.assertEqual(specs_disc[0]["right"], "精力饮料(0金)")

        blz_sum = {"show_restock": True, "restock_total": 0, "restockable_ids": {31000}}
        chk_specs = hud_badges._build_store_checklist_specs(
            [
                {"id": 30049, "kind": "potion", "name": "白神特制饮料", "count": 1, "price": 0},
                {"id": 31000, "kind": "potion", "name": "精力饮料", "count": 1, "price": 0},
            ],
            rx=0.5,
            ry=0.918,
            blz_summary=blz_sum,
        )
        self.assertEqual(chk_specs[0]["right"], "白神特制饮料")
        self.assertEqual(chk_specs[1]["right"], "精力饮料 · 折0金")

    def test_step_gating_shop_before_action_hides_b_badge_until_cleared(self):
        """
        2026-12-27 UX 升级：严格「先 A(逛店/买药/清仓) → 再 B(外出/训练/休息/开赛)」气泡门控回归：
        1) weekend_main 第 2 周周日有未买完商店项时只亮商店胶囊、压掉外出红标，顶栏保留完整预告；
           玩家买空最后一件（即使 last_wk_adv 未重算）立刻解锁外出红标且顶栏消去陈旧「先买…」；
        2) weekend_main 第 1 周周日（跨周不刷店）与周六不压 B 气泡；
        3) ycjm01 仅对严格前置（买药救训/速领/保体）压掉训练/休息气泡；普通可选好货（如常规器材手册）不压训练气泡；
        4) match_ready 决赛清仓未买完时只亮清仓胶囊、压掉开赛红标，清完立刻恢复「直接开赛」。
        """
        cat = coach_catalogs.BLIZZARD_STORE_ITEM_CATALOG
        # 1) 第 2 周周日门控前/后
        st_w2_sun = {
            "chapter_cfg_id": 6, "exp_round": 14, "round_type": 2, "weekend_day": 2,
            "gold": 200, "ps": 60, "max_ps": 130,
            "store_items": [{"id": 31045, "price": 50, "num": 1}],
        }
        wk14 = {
            "day_tag": "第2周·周日", "is_two_day_plan": False, "best_ev": 379.0, "best_act": (8, 20),
            "best_compact": "🛒器材手册(50金) + 💼重打工(-25体+130+30金)",
            "hud_shop_tip": "商店好货：器材手册(50金)",
            "recommended_shop_buys": [{"id": 31045, "count": 1, "cat": "bond", "price": 50, "reason": "周末投资"}],
        }
        sp_pre, tr_pre = hud_badges.build_badges_for_mode("weekend_main", st_w2_sun, last_wk_adv=wk14, store_item_catalog=cat)
        self.assertTrue(any(s.get("style") == "shop" for s in sp_pre))
        self.assertFalse(any(s.get("style") == "best" for s in sp_pre), f"先逛店未买完应压掉外出 B 标: {sp_pre}")
        self.assertIn("先买器材手册 →", tr_pre)

        st_w2_sun_done = dict(st_w2_sun, store_items=[{"id": 31045, "price": 50, "num": 0}])
        sp_post, tr_post = hud_badges.build_badges_for_mode("weekend_main", st_w2_sun_done, last_wk_adv=wk14, store_item_catalog=cat)
        self.assertTrue(any(s.get("style") == "best" and "外出·餐厅打工" in str(s.get("right", "")) for s in sp_post))
        self.assertNotIn("先买器材手册", tr_post)

        # 2) 第 1 周周日不刷店不压 B 标
        st_w1_sun = dict(st_w2_sun, exp_round=7)
        wk7 = dict(wk14, day_tag="第1周·周日")
        sp_w1, _ = hud_badges.build_badges_for_mode("weekend_main", st_w1_sun, last_wk_adv=wk7, store_item_catalog=cat)
        self.assertTrue(any(s.get("style") == "shop" for s in sp_w1))
        self.assertTrue(any(s.get("style") == "best" for s in sp_w1))

        # 3) ycjm01 仅普通可选好货不压训练标，买药救训才压
        st_wd = {"chapter_cfg_id": 6, "exp_round": 8, "round_type": 1, "gold": 128, "ps": 90, "max_ps": 130}
        sc_wd = [{"idx": 4, "name": "4号·体能", "score": 120.0, "raw_zero_fail_score": 120.0, "reasons": "+40", "cmd": {"fail_rate": 0, "ps": -18}}]
        sp_opt, _ = hud_badges.build_badges_for_mode(
            "ycjm01", st_wd, last_turn_scored=sc_wd,
            extract_weekday_shop_badge_fn=lambda *_a, **_kw: "🛒 器材手册(50金)",
        )
        self.assertTrue(any(s.get("style") == "best" for s in sp_opt), f"普通可选好货不得压掉训练标: {sp_opt}")
        sp_pot, tr_pot = hud_badges.build_badges_for_mode(
            "ycjm01", st_wd, last_turn_scored=sc_wd,
            extract_weekday_shop_badge_fn=lambda *_a, **_kw: "🛒 买药 白神特制饮料(0金)",
        )
        self.assertFalse(any(s.get("style") == "best" for s in sp_pot), f"严格先买药应压掉训练标: {sp_pot}")
        self.assertIn("先买药再训", tr_pot)

    def test_w7_tue_weekday_and_weekend_bulk_sweep_consolidate_potions(self):
        """
        2026-12-27 实机回归（第七周周二 R44 平日扫店 & 周末大扫货整合精力药）：
        1) 平日 R44 刷店前夜同时有「0金速领 + 赌药 + >=3种商店货（含折0金）」时，不再拆出 4 条胶囊，
           也绝不因旧 stat_shown<2 截断丢失第 3+ 种商品；统一收口为 `商店 | 扫货X种·共Y件(Z金·含赌药)` + `0金·速领`（2 条），
           且 ycjm01 先逛店门控仍正常压掉训练标并在顶栏保留救训提示；
        2) 周末大扫货（>=3 种商店货）含买药/赌药时，同样把精力药整合进单条 `商店` 扫货胶囊；
        3) 非扫店（1~2 种商店货 + 买药）仍保持 `买药` 独立胶囊与直展商品名；
        4) 纯文本回退 `_build_stacked_shop_specs(badge_str)` 在 >=3 种商品 + 买药时同样收口为单条扫货摘要。
        """
        cat = coach_catalogs.BLIZZARD_STORE_ITEM_CATALOG
        st_r44 = _blizzard_state(
            chapter_cfg_id=6,
            exp_round=44,
            round_type=1,
            gold=300,
            ps=45,
            main_char_id=1045,
            teammate_char_ids=[1041, 1011, 1038, 1019],
        )
        sc_r44 = [
            {
                "idx": 4,
                "name": "4号·体能",
                "score": 160.0,
                "raw_zero_fail_score": 180.0,
                "reasons": "+50",
                "cmd": {"fail_rate": 25, "ps": -20},
            }
        ]
        # 复刻截图场景（并额外含第 3 种付费属性货以验证不再被 stat_shown<2 截断）
        wd_items = [
            {"id": 30007, "kind": "free_urgent", "name": "白神的训练手册", "count": 1, "price": 0, "is_discounted_zero": False},
            {"id": 31002, "kind": "gamble_pot", "name": "怪味饮料+", "count": 1, "price": 10, "is_gamble": True},
            {"id": 31034, "kind": "stat", "name": "双维特调饮++", "count": 1, "price": 100},
            {"id": 31023, "kind": "stat", "name": "体能秘籍", "count": 2, "price": 30},
            {"id": 31019, "kind": "stat", "name": "投射秘籍", "count": 1, "price": 30},
            {"id": 31015, "kind": "free", "name": "偶然饮料", "count": 2, "price": 0, "is_discounted_zero": True},
        ]
        wd_badge = (
            "🎁 0金·速领 白神的训练手册 · 🛒 赌 怪味饮料+(10金) · "
            "🛍️ 双维特调饮++(100金) · 🛍️ 体能秘籍×2(60金) · 🛍️ 投射秘籍(30金) · 🏷️ 折0金 偶然饮料×2"
        )
        for mode in ("ycjm01", "ycjm02"):
            specs, trough = hud_badges.build_badges_for_mode(
                mode,
                st_r44,
                last_turn_scored=sc_r44,
                hud_config={"recommendations": {"train": True, "shop": True, "secondary": True}},
                store_item_catalog=cat,
                extract_weekday_shop_items_fn=lambda *_a, **_kw: wd_items,
                extract_weekday_shop_badge_fn=lambda *_a, **_kw: wd_badge,
            )
            shop_pills = [sp for sp in specs if sp.get("style") == "shop"]
            self.assertEqual([sp["left"] for sp in shop_pills], ["商店", "0金·速领"], f"{mode} 扫店应收口为2条: {shop_pills}")
            # 4 种商店货(6件,190金) + 1 种赌药(1件,10金) = 5种·共7件(200金·含赌药)
            self.assertEqual(shop_pills[0]["right"], "扫货5种·共7件(200金·含赌药)")
            self.assertEqual(shop_pills[1]["right"], "白神的训练手册")
            if mode == "ycjm01":
                self.assertFalse(any(sp.get("style") == "best" for sp in specs), f"ycjm01 严格先逛店应压掉训练标: {specs}")
                self.assertIn("先赌药再训", trough)

        # 2) 周末大扫货 + 买药/赌药整合进单条「商店」胶囊
        st_wk = _blizzard_state(
            chapter_cfg_id=6,
            exp_round=35,
            round_type=2,
            weekend_day=2,
            gold=400,
            main_char_id=1045,
            teammate_char_ids=[1041, 1011, 1038, 1019],
            store_items=[
                {"id": 30007, "num": 1, "price": 0},
                {"id": 31001, "num": 1, "price": 30},
                {"id": 31034, "num": 1, "price": 100},
                {"id": 31023, "num": 2, "price": 30},
                {"id": 31015, "num": 2, "price": 0},
            ],
        )
        wk_sweep_pot = {
            "day_tag": "第5周·周日",
            "best_ev": 380.0,
            "best_act": (10, 104),
            "best_compact": "💼轻度打工(+80金)",
            "hud_free_tip": "⚠️ 刷店前领0金：白神的训练手册",
            "recommended_shop_buys": [
                {"id": 30007, "count": 1, "cat": "free", "price": 0, "reason": "0金免费领取(白神的训练手册)"},
                {"id": 31001, "count": 1, "cat": "stamina", "price": 30, "reason": "周末回体(精力饮料)"},
                {"id": 31034, "count": 1, "cat": "stat", "price": 100, "reason": "周末扫货"},
                {"id": 31023, "count": 2, "cat": "stat", "price": 30, "reason": "周末扫货"},
                {"id": 31015, "count": 2, "cat": "free", "price": 0, "is_discounted_zero": True, "reason": "折0金(偶然饮料)"},
            ],
        }
        specs_wk, _ = hud_badges.build_badges_for_mode(
            "weekend_main",
            st_wk,
            last_wk_adv=wk_sweep_pot,
            hud_config={"recommendations": {"weekend": True, "shop": True}},
            store_item_catalog=cat,
        )
        wk_shop_pills = [sp for sp in specs_wk if sp.get("style") == "shop"]
        self.assertEqual([sp["left"] for sp in wk_shop_pills], ["商店", "0金·速领"], f"周末扫店含买药应收口为2条: {wk_shop_pills}")
        # 3 种商店货(含折0金偶然饮料×2，共5件160金) + 1 种精力药(1件30金) = 4种·共6件(190金·含买药)
        self.assertEqual(wk_shop_pills[0]["right"], "扫货4种·共6件(190金·含买药)")
        self.assertEqual(wk_shop_pills[1]["right"], "白神的训练手册")

        # 3) 非扫店（2 种商店货 + 买药）保持买药独立胶囊与直展商品名
        wd_small = [
            {"id": 31002, "kind": "gamble_pot", "name": "怪味饮料+", "count": 1, "price": 10, "is_gamble": True},
            {"id": 31034, "kind": "stat", "name": "双维特调饮++", "count": 1, "price": 100},
            {"id": 31023, "kind": "stat", "name": "体能秘籍", "count": 2, "price": 30},
        ]
        sp_small = hud_badges._build_stacked_shop_specs("", rx=0.86, ry=0.22, shop_items=wd_small)
        self.assertEqual([sp["left"] for sp in sp_small], ["买药", "商店"])
        self.assertEqual(sp_small[0]["right"], "赌 怪味饮料+(10金)")
        self.assertEqual(sp_small[1]["right"], "双维特调饮++(100金) · 体能秘籍×2(60金)")

        # 4) 纯文本回退模式（与截图完全相同的 4 段文本）：同样折叠为 2 条且正确统计件数与含赌药
        sp_txt = hud_badges._build_stacked_shop_specs(
            "🎁 0金·速领 白神的训练手册 · 🛒 赌 怪味饮料+(10金) · 🛍️ 双维特调饮++(100金) · 🛍️ 体能秘籍×2(60金) · 🏷️ 折0金 偶然饮料×2",
            rx=0.86,
            ry=0.22,
        )
        self.assertEqual([sp["left"] for sp in sp_txt], ["商店", "0金·速领"])
        self.assertEqual(sp_txt[0]["right"], "扫货4种·共6件(170金·含赌药)")
        self.assertEqual(sp_txt[1]["right"], "白神的训练手册")

    def test_issue44_45_46_shirakami_super_drink_30063_hud_parity(self) -> None:
        """Issue #44/#45/#46 HUD 回归：30063 超·白神特制饮料精确命名、占岚山补货槽、防溢体/终局清仓与引擎零漂移。"""
        from unittest import mock

        cat = coach_catalogs.BLIZZARD_STORE_ITEM_CATALOG
        st_r6 = _blizzard_state(
            chapter_cfg_id=6,
            exp_round=6,
            round_type=2,
            weekend_day=1,
            ps=66,
            ps_max=130,
            gold=250,
            main_char_id=1041,
            teammate_char_ids=[1045, 1011, 1019, 1038],
            store_items=[{"id": 30063, "num": 1, "price": 0}],
        )
        # 1) 精确命名 + 原价 30 + 占岚山补货槽
        self.assertEqual(hud_badges._resolve_shirakami_item_name(30063, False), "超·白神特制饮料")
        self.assertEqual(hud_badges._resolve_shirakami_item_name(30063, True), "超·白神特制饮料")
        self.assertEqual(hud_badges._resolve_store_item_label(30063, 0, cat, st_r6), "超·白神特制饮料")
        self.assertEqual(hud_badges._resolve_store_item_label(30063, 30, cat, st_r6), "超·白神特制饮料")
        self.assertEqual(hud_badges.resolve_store_item_orig_price({"id": 30063, "price": 0}, cat, st_r6), 30)
        self.assertTrue(hud_badges.can_trigger_arashiyama_restock({"id": 30063, "price": 0}, cat, st_r6))
        self.assertTrue(hud_badges.can_trigger_arashiyama_restock({"id": 30063, "price": 30}, cat, st_r6))
        summary = hud_badges.build_blizzard_shop_status_summary(st_r6, cat)
        self.assertIn(30063, summary["restockable_ids"])
        self.assertEqual(summary["zero_price_restockable_cnt"], 1)

        # 2) 独立兜底（无 ev_engine 回调）：防溢体、付费拒绝、刷店前夜放行、终局清仓排除 30063
        with mock.patch.object(hud_badges, "get_registered_hud_callback", return_value=None):
            self.assertFalse(hud_badges._is_recommended_free_item_for_hud({"id": 30063, "num": 1, "price": 0}, st_r6, cat))
            st_r7 = dict(st_r6, exp_round=7, weekend_day=2, ps=41)
            self.assertFalse(hud_badges._is_recommended_free_item_for_hud({"id": 30063, "num": 1, "price": 0}, st_r7, cat))
            st_r14_full = dict(st_r6, exp_round=14, weekend_day=2, ps=130)
            self.assertFalse(hud_badges._is_recommended_free_item_for_hud({"id": 30063, "num": 1, "price": 0}, st_r14_full, cat))
            st_r14_low = dict(st_r6, exp_round=14, weekend_day=2, ps=41)
            self.assertTrue(hud_badges._is_recommended_free_item_for_hud({"id": 30063, "num": 1, "price": 0}, st_r14_low, cat))
            self.assertFalse(hud_badges._is_recommended_free_item_for_hud({"id": 30063, "num": 1, "price": 30}, st_r14_low, cat))

            st_fin = dict(
                st_r6,
                exp_round=49,
                round_type=3,
                ps=40,
                gold=200,
                store_items=[{"id": 30063, "num": 1, "price": 0}, {"id": 30063, "num": 1, "price": 30}, {"id": 31020, "num": 1, "price": 70}],
            )
            fb_clr = hud_badges._fallback_final_match_shop_clearance(st_fin, cat)
            self.assertNotIn(30063, [x["id"] for x in (fb_clr.get("items") or [])])

        # 3) 进店清单贴纸：0 金标「折0金」，30 金标「30金」
        for p_v, exp_right in ((0, "超·白神特制饮料 · 折0金"), (30, "超·白神特制饮料 · 30金")):
            st_store = dict(st_r6, exp_round=14, weekend_day=2, ps=41, store_items=[{"id": 30063, "num": 1, "price": p_v}])
            wk_adv = {
                "recommended_shop_buys": [
                    {"id": 30063, "count": 1, "cat": "stamina", "price": p_v, "reason": "周末回体(超·白神特制饮料)"},
                ],
            }
            specs, _ = hud_badges.build_badges_for_mode(
                "store",
                st_store,
                last_wk_adv=wk_adv,
                hud_config={"recommendations": {"shop": True}},
                store_item_catalog=cat,
            )
            cl = [(sp["left"], sp["right"]) for sp in specs if sp.get("row_group") == "store_checklist"]
            self.assertEqual(cl, [("①买药", exp_right)])

    def test_shirakami_0star_special_drink_stamina_cat_displays_real_name(self):
        """回归：0★ 白神特制饮料 (30043..30049) 切入 cat='stamina' 后，周末 4 条名称展示链路必须显示原名「白神特制饮料」，严禁退化为「白神超强力商品」。"""
        cat = coach_catalogs.BLIZZARD_STORE_ITEM_CATALOG
        st_r6 = _blizzard_state(
            chapter_cfg_id=6,
            exp_round=6,
            round_type=2,
            weekend_day=1,
            ps=36,
            ps_max=130,
            gold=284,
            main_char_id=1016,
            teammate_char_ids=[1045, 1011, 1019, 1041],
            store_items=[
                {"id": 30049, "num": 1, "price": 0},
                {"id": 31076, "num": 2, "price": 30},
            ],
        )
        rec_buys = [
            {"id": 30049, "count": 1, "cat": "stamina", "price": 0, "reason": "周六重打工补体(白神特制饮料)"},
        ]
        wk_adv = {
            "day_tag": "第1周·周六(1/2)",
            "wk_day": 1,
            "is_two_day_plan": True,
            "best_act": (10, 105),
            "best_compact": "🛒白神特制饮料(+70体) + 🔨重打工(-25体+150金)",
            "recommended_shop_buys": rec_buys,
        }

        # 1) 进店底部逐件清单（截图直击路径：①买药 | 白神特制饮料）
        specs_store, tr_store = hud_badges.build_badges_for_mode(
            "store",
            st_r6,
            last_wk_adv=wk_adv,
            hud_config={"recommendations": {"shop": True}},
            store_item_catalog=cat,
        )
        cl = [(sp["left"], sp["right"]) for sp in specs_store if sp.get("row_group") == "store_checklist"]
        self.assertEqual(cl, [("①买药", "白神特制饮料")])
        self.assertNotIn("白神超强力商品", tr_store)

        # 2) 周末进店前单行摘要格式化
        fmt_txt = hud_badges._format_rec_buys_for_hud(rec_buys, cat, st_r6)
        self.assertIn("白神特制饮料", fmt_txt)
        self.assertNotIn("白神超强力商品", fmt_txt)

        # 3) 周末主界面右侧分轨胶囊
        side_specs = hud_badges._build_weekend_stacked_side_specs(
            wk_adv,
            rx=0.90,
            ry=0.12,
            catalog=cat,
            state=st_r6,
        )
        side_flat = " ".join(f"{s.get('left')} {s.get('right')}" for s in side_specs)
        self.assertIn("白神特制饮料", side_flat)
        self.assertNotIn("白神超强力商品", side_flat)

        # 4) 周末路线精简展示（含无 state 仅传 rec_buys 兜底）
        simp = hud_badges.simplify_weekend_route_for_display(
            "🛒白神特制饮料(+70体) + 🔨重打工(-25体+150金)",
            rec_buys=rec_buys,
            catalog=cat,
            state=st_r6,
            wk=wk_adv,
        )
        self.assertIn("白神特制饮料", simp)
        self.assertNotIn("白神超强力商品", simp)

        # 5) 守卫：2★ 非 0★ 池商品 (30057) 即使被名雪折至 0 金，仍保持「白神超强力商品」不误标 0★ 原名
        st_2star = dict(st_r6, store_items=[{"id": 30057, "num": 1, "price": 0}])
        wk_2star = dict(wk_adv, recommended_shop_buys=[{"id": 30057, "count": 1, "cat": "special", "price": 0}])
        specs_2star, _ = hud_badges.build_badges_for_mode(
            "store",
            st_2star,
            last_wk_adv=wk_2star,
            hud_config={"recommendations": {"shop": True}},
            store_item_catalog=cat,
        )
        cl_2star = [(sp["left"], sp["right"]) for sp in specs_2star if sp.get("row_group") == "store_checklist"]
        self.assertEqual(cl_2star, [("①买", "白神超强力商品 · 折0金")])

    def test_issue59_blizzard_weekday_activity_material_select_mode_and_badges(self) -> None:
        """回归测试(#59)：野上平日出行额外建材三选一视图识别、结构化解析与按实机左中右(球场23/餐车22/营舍21)贴标。"""
        import edu_state_machine as esm
        import live_coach as lc

        st = esm.make_initial_state()
        st["chapter_cfg_id"] = 6
        st["round"] = 22
        st["exp_round"] = 26
        st["round_type"] = 1
        st["weekday_outing"] = True
        st["weekend_map_open"] = True
        st["building_levels"] = {1: 7, 2: 7, 3: 7, 4: 8}
        st["building_levels_by_mat"] = {21: 8, 22: 7, 23: 7}
        st["building_materials"] = {21: 18, 22: 14, 23: 12}
        st["temperature"] = 8
        st["temperature_tier"] = "cold"
        st["has_lamp"] = True
        st["active_ui_views"] = [
            "ui.view.education.chapter.blizzard.edu_chapter_blizzard_activity_material_select_view",
        ]
        lua_tok = (
            "building_data = { weekdays_activity_material_index = 0, "
            "weekdays_activity_material_list = { {cnt = 23,id = 21}, {cnt = 23,id = 22}, {cnt = 23,id = 23} } }"
        )
        esm.update_state_from_token(st, lua_tok)
        self.assertEqual(
            st["weekdays_activity_material_list"],
            [{"id": 21, "cnt": 23}, {"id": 22, "cnt": 23}, {"id": 23, "cnt": 23}],
        )
        self.assertEqual(st["weekdays_activity_material_index"], 0)

        mode = esm.compute_active_hud_view_mode(st)
        self.assertEqual(mode, "blizzard_material_select")

        strat = lc.load_strategy("training_flow")
        specs, trough = hud_badges.build_badges_for_mode(mode, st, strategy=strat)
        self.assertEqual(len(specs), 3)
        self.assertEqual(specs[0]["style"], "best")
        self.assertTrue(specs[0]["left"].startswith("★ EV "))
        self.assertIn("野上出行建材", trough)
        # 验证实机卡片从左到右映射：球场(23)在左(0.194)、餐车(22)在中(0.500)、营舍(21)在右(0.806)
        rx_by_name = {
            ("球场" if "球场" in s["right"] else ("餐车" if "餐车" in s["right"] else "营舍")): s["rx"]
            for s in specs
        }
        self.assertAlmostEqual(rx_by_name["球场"], 0.194, places=3)
        self.assertAlmostEqual(rx_by_name["餐车"], 0.500, places=3)
        self.assertAlmostEqual(rx_by_name["营舍"], 0.806, places=3)

    def test_tuesday_refresh_eve_uncleared_shop_hides_main_entry_but_shows_train_ev_in_ycjm02(self) -> None:
        """
        QoL 回归：第 2 周周二 (R09) 与第 7 周周二 (R44) 刷店前夜未清仓时，
        1) ycjm01 主界面压掉训练入口气泡并在顶栏标出「明日刷店 · 先清商店」（含纯付费货/囤药，不依赖「0金·速领」字样）；
        2) 若玩家仍主动点进 ycjm02 训练页，保留右上角「↩ 退回清仓」警示胶囊、商店清单与顶栏提醒，
           同时仍照常显示训练 EV 数值（Fail-Open，避免商店误判把玩家卡死）；
        3) 仅剩普通付费属性书或买完清仓后，ycjm01 / ycjm02 均放行正常训练 EV 且不弹退回清仓；
        4) 非刷店平日（如 R02 / R08）与关闭 show_shop 时均正常放行且不弹退回清仓；
        5) 外部打分器模式与 W2~W6 周日未清仓进入 ycjm02 同样「保留退回清仓警告 + 照常显示训练分」，
           且 weekend_main 首屏仍隐藏入口引导。
        """
        cat = coach_catalogs.BLIZZARD_STORE_ITEM_CATALOG
        sc_wd = [
            {
                "idx": 4,
                "name": "4号·体能",
                "score": 185.0,
                "raw_zero_fail_score": 185.0,
                "reasons": "+52",
                "cmd": {"fail_rate": 0, "ps": -18, "gains": {104: 52}},
            },
            {
                "idx": 1,
                "name": "1号·投射",
                "score": 170.0,
                "raw_zero_fail_score": 170.0,
                "reasons": "+46",
                "cmd": {"fail_rate": 0, "ps": -18, "gains": {101: 46}},
            },
        ]
        paid_items = [{"id": 31045, "kind": "bond", "name": "器材手册", "count": 1, "price": 50}]
        paid_badge = "🛒 器材手册(50金)"

        # 1) 第 2 周周二 (R09, 雪原与老剧本 ch5) 未清仓：ycjm01 压掉入口引导；ycjm02 保留退回清仓警告且照常显示训练 EV
        for cid in (6, 7, 5):
            st_r09 = {
                "chapter_cfg_id": cid,
                "round": 6,
                "exp_round": 9,
                "round_type": 1,
                "gold": 200,
                "ps": 90,
                "max_ps": 130,
            }
            sp01, tr01 = hud_badges.build_badges_for_mode(
                "ycjm01",
                st_r09,
                last_turn_scored=sc_wd,
                store_item_catalog=cat,
                extract_weekday_shop_items_fn=lambda *_a, **_kw: paid_items,
                extract_weekday_shop_badge_fn=lambda *_a, **_kw: paid_badge,
            )
            self.assertFalse(any(s.get("style") in ("best", "second") for s in sp01), f"ch{cid} R09 ycjm01 应压掉训练入口标: {sp01}")
            self.assertTrue(any(s.get("style") == "shop" for s in sp01))
            self.assertIn("明日刷店 · 先清商店", tr01)

            sp02, tr02 = hud_badges.build_badges_for_mode(
                "ycjm02",
                st_r09,
                last_turn_scored=sc_wd,
                store_item_catalog=cat,
                extract_weekday_shop_items_fn=lambda *_a, **_kw: paid_items,
                extract_weekday_shop_badge_fn=lambda *_a, **_kw: paid_badge,
            )
            self.assertTrue(
                any(s.get("style") == "best" and "EV 185" in str(s.get("left", "")) for s in sp02),
                f"ch{cid} R09 ycjm02 应照常显示训练 EV: {sp02}",
            )
            ret_specs = [s for s in sp02 if s.get("style") == "warn" and "退回清仓" in str(s.get("left", ""))]
            self.assertEqual(len(ret_specs), 1, f"ch{cid} R09 ycjm02 应保留 1 枚退回清仓警告胶囊: {sp02}")
            self.assertIn("明日刷店", ret_specs[0]["right"])
            self.assertTrue(any(s.get("style") == "shop" for s in sp02))
            self.assertIn("明日刷店 · 退回清仓", tr02)

        # 2) 第 2 周周二 R09 仅剩普通付费纯属性书 (kind='stat') 时软放行，不藏死训练入口也不弹退回清仓；买空后同样放行
        st_r09_done = {"chapter_cfg_id": 6, "round": 6, "exp_round": 9, "round_type": 1, "gold": 150, "ps": 90, "max_ps": 130}
        stat_only_items = [
            {"id": 31020, "kind": "stat", "name": "投射秘籍+", "count": 2, "price": 70},
            {"id": 31035, "kind": "stat", "name": "体能秘籍", "count": 2, "price": 30},
        ]
        stat_only_badge = "🛍️ 投射秘籍+×2(140金) · 🛍️ 体能秘籍×2(60金)"
        for mode in ("ycjm01", "ycjm02"):
            sp_stat, tr_stat = hud_badges.build_badges_for_mode(
                mode,
                st_r09_done,
                last_turn_scored=sc_wd,
                store_item_catalog=cat,
                extract_weekday_shop_items_fn=lambda *_a, **_kw: stat_only_items,
                extract_weekday_shop_badge_fn=lambda *_a, **_kw: stat_only_badge,
            )
            self.assertTrue(
                any(s.get("style") == "best" and "EV 185" in str(s.get("left", "")) for s in sp_stat),
                f"{mode} 仅剩普通付费属性书应软放行训练 EV: {sp_stat}",
            )
            self.assertTrue(any(s.get("style") == "shop" for s in sp_stat), f"{mode} 仍应保留右上商店提示: {sp_stat}")
            self.assertFalse(any("退回清仓" in str(s.get("left", "")) for s in sp_stat))
            self.assertNotIn("退回清仓", tr_stat)

            # 纯文本回退（未注 items 桩）：纯 🛍️ 付费属性书同样软放行
            sp_stat_txt, _ = hud_badges.build_badges_for_mode(
                mode,
                st_r09_done,
                last_turn_scored=sc_wd,
                store_item_catalog=cat,
                extract_weekday_shop_badge_fn=lambda *_a, **_kw: stat_only_badge,
            )
            self.assertTrue(
                any(s.get("style") == "best" and "EV 185" in str(s.get("left", "")) for s in sp_stat_txt),
                f"{mode} 纯文本属性书回退应软放行: {sp_stat_txt}",
            )

        # 2b) 买空清仓后：ycjm01 / ycjm02 立即放行正常训练 EV 且清除退回清仓提示
        for mode in ("ycjm01", "ycjm02"):
            sp_done, tr_done = hud_badges.build_badges_for_mode(
                mode,
                st_r09_done,
                last_turn_scored=sc_wd,
                store_item_catalog=cat,
                extract_weekday_shop_items_fn=lambda *_a, **_kw: [],
                extract_weekday_shop_badge_fn=lambda *_a, **_kw: "",
            )
            self.assertTrue(any(s.get("style") == "best" and "EV 185" in str(s.get("left", "")) for s in sp_done), f"{mode} 清仓后应恢复训练 EV: {sp_done}")
            self.assertFalse(any("退回清仓" in str(s.get("left", "")) for s in sp_done))
            self.assertNotIn("退回清仓", tr_done)

        # 3) 第 7 周周二 R44：ycjm01 压掉入口引导，ycjm02 保留退回清仓警告且照常显示训练 EV；非刷店平日与关闭 show_shop 均不弹退回清仓
        st_r44 = {"chapter_cfg_id": 6, "round": 31, "exp_round": 44, "round_type": 1, "gold": 200, "ps": 90, "max_ps": 130}
        sp44_01, tr44_01 = hud_badges.build_badges_for_mode(
            "ycjm01",
            st_r44,
            last_turn_scored=sc_wd,
            store_item_catalog=cat,
            extract_weekday_shop_items_fn=lambda *_a, **_kw: paid_items,
            extract_weekday_shop_badge_fn=lambda *_a, **_kw: paid_badge,
        )
        self.assertFalse(any(s.get("style") in ("best", "second") for s in sp44_01))
        self.assertIn("明日刷店 · 先清商店", tr44_01)

        sp44, tr44 = hud_badges.build_badges_for_mode(
            "ycjm02",
            st_r44,
            last_turn_scored=sc_wd,
            store_item_catalog=cat,
            extract_weekday_shop_items_fn=lambda *_a, **_kw: paid_items,
            extract_weekday_shop_badge_fn=lambda *_a, **_kw: paid_badge,
        )
        self.assertTrue(any(s.get("style") == "best" and "EV 185" in str(s.get("left", "")) for s in sp44))
        self.assertTrue(any(s.get("style") == "shop" for s in sp44))
        self.assertTrue(any(s.get("style") == "warn" and "退回清仓" in str(s.get("left", "")) for s in sp44))
        self.assertIn("明日刷店 · 退回清仓", tr44)

        for non_rf_r in (2, 8):
            st_norm = {"chapter_cfg_id": 6, "round": non_rf_r, "exp_round": non_rf_r, "round_type": 1, "gold": 200, "ps": 90, "max_ps": 130}
            sp_n, tr_n = hud_badges.build_badges_for_mode(
                "ycjm02",
                st_norm,
                last_turn_scored=sc_wd,
                store_item_catalog=cat,
                extract_weekday_shop_items_fn=lambda *_a, **_kw: paid_items,
                extract_weekday_shop_badge_fn=lambda *_a, **_kw: paid_badge,
            )
            self.assertTrue(any(s.get("style") == "best" and "EV 185" in str(s.get("left", "")) for s in sp_n), f"R{non_rf_r} 非刷店日不得拦截训练 EV: {sp_n}")
            self.assertFalse(any("退回清仓" in str(s.get("left", "")) for s in sp_n))
            self.assertNotIn("退回清仓", tr_n)

        sp_no_shop, _ = hud_badges.build_badges_for_mode(
            "ycjm02",
            st_r09_done,
            hud_config={"recommendations": {"train": True, "shop": False, "secondary": True}},
            last_turn_scored=sc_wd,
            store_item_catalog=cat,
            extract_weekday_shop_items_fn=lambda *_a, **_kw: paid_items,
            extract_weekday_shop_badge_fn=lambda *_a, **_kw: paid_badge,
        )
        self.assertTrue(any(s.get("style") == "best" for s in sp_no_shop))
        self.assertFalse(any("退回清仓" in str(s.get("left", "")) for s in sp_no_shop))

        # 4) 外部打分器模式在 R09 未清仓进 ycjm02 同样保留退回清仓警告并照常显示训练分
        sc_ext = [
            dict(sc_wd[0], external_score=88.5, external_rank=1, external_is_best=True, external_tag="优选"),
            dict(sc_wd[1], external_score=72.0, external_rank=2, external_is_best=False, external_tag=""),
        ]
        sp_ext, tr_ext = hud_badges.build_badges_for_mode(
            "ycjm02",
            st_r09_done,
            last_turn_scored=sc_ext,
            store_item_catalog=cat,
            extract_weekday_shop_items_fn=lambda *_a, **_kw: paid_items,
            extract_weekday_shop_badge_fn=lambda *_a, **_kw: paid_badge,
        )
        self.assertTrue(any(s.get("style") == "best" and "88.5" in str(s.get("left", "")) for s in sp_ext))
        self.assertTrue(any(s.get("style") == "shop" for s in sp_ext))
        self.assertTrue(any(s.get("style") == "warn" and "退回清仓" in str(s.get("left", "")) for s in sp_ext))
        self.assertIn("退回清仓", tr_ext)

        # 5) W2~W6 周日未清仓：weekend_main 首屏仍隐藏入口引导；进 ycjm02 保留退回清仓警告同时照常显示训练 EV
        st_w2_sun = {
            "chapter_cfg_id": 6,
            "exp_round": 14,
            "round_type": 2,
            "weekend_day": 2,
            "gold": 200,
            "ps": 80,
            "max_ps": 130,
            "store_items": [{"id": 31045, "price": 50, "num": 1}],
        }
        wk_sun_train = {
            "day_tag": "第2周·周日",
            "is_two_day_plan": False,
            "has_weekend_train": True,
            "best_ev": 260.0,
            "best_act": (0, 4),
            "best_compact": "🛒器材手册(50金) + 加训·体能",
            "hud_shop_tip": "商店好货：器材手册(50金)",
            "recommended_shop_buys": [{"id": 31045, "count": 1, "cat": "bond", "price": 50, "reason": "周末投资"}],
            "scored_sat_trains": [dict(sc_wd[0], route_ev=260.0)],
            "act_ev_map": {(0, 4): {"total_ev": 260.0, "sat_ev": 260.0}},
        }
        sp_sun_main, _ = hud_badges.build_badges_for_mode(
            "weekend_main", st_w2_sun, last_wk_adv=wk_sun_train, store_item_catalog=cat
        )
        self.assertFalse(any(s.get("style") == "best" for s in sp_sun_main))
        self.assertTrue(any(s.get("style") == "shop" for s in sp_sun_main))

        sp_sun_02, tr_sun_02 = hud_badges.build_badges_for_mode(
            "ycjm02", st_w2_sun, last_wk_adv=wk_sun_train, store_item_catalog=cat
        )
        self.assertTrue(any(s.get("style") == "best" and "EV 260" in str(s.get("left", "")) for s in sp_sun_02))
        self.assertTrue(any(s.get("style") == "shop" for s in sp_sun_02))
        self.assertTrue(any(s.get("style") == "warn" and "退回清仓" in str(s.get("left", "")) for s in sp_sun_02))
        self.assertIn("退回清仓", tr_sun_02)

        st_w1_sun = dict(st_w2_sun, exp_round=7)
        sp_w1_02, tr_w1_02 = hud_badges.build_badges_for_mode(
            "ycjm02", st_w1_sun, last_wk_adv=dict(wk_sun_train, day_tag="第1周·周日"), store_item_catalog=cat
        )
        self.assertTrue(any(s.get("style") == "best" for s in sp_w1_02))
        self.assertFalse(any("退回清仓" in str(s.get("left", "")) for s in sp_w1_02))
        self.assertNotIn("退回清仓", tr_w1_02)

    def test_sunday_gamble_work_option_hud_badges_never_show_unconditional_heavy_work(self):
        """周日怪味饮料+ 动态期权：地图/打工馆/商店清单精准展示条件动作，不误渲染为无条件重度打工。"""
        cat = coach_catalogs.BLIZZARD_STORE_ITEM_CATALOG
        st_r7 = _blizzard_state(
            chapter_cfg_id=6,
            exp_round=7,
            round=6,
            round_type=2,
            weekend_day=2,
            ps=49,
            max_ps=130,
            gold=414,
            teammate_char_ids=[1045, 1011, 1041, 1038],
            store_items=[
                {"id": 31060, "price": 10, "num": 1, "orig_price": 40},
                {"id": 31031, "price": 30, "num": 2, "orig_price": 60},
            ],
        )
        gwo_b = {
            "item_id": 31060,
            "item_name": "怪味饮料+",
            "hit_act": (8, 20),
            "miss_act": (8, 19),
            "max_gamble_bottles": 3,
            "hit_prob": 0.7578,
            "exp_burns": 1.03,
            "clear_arashi_slots_first": False,
            "arashi_rem_slots": 6,
            "path_mode": "gamble_restock_chain",
        }
        wk_b = {
            "day_tag": "第1周·周日",
            "wk_day": 2,
            "is_two_day_plan": False,
            "best_act": (8, 20),
            "blizzard_best_act": (10, 105),
            "best_ev": 516.9,
            "net_best_ev": 142.5,
            "base_keep_gold_ev": 374.4,
            "best_compact": "🛒先赌怪味饮料+(追补≤3·76%)｜中➔重打工/未中➔轻打工",
            "gamble_work_option": gwo_b,
            "act_ev_map": {
                (8, 20): {"total_ev": 516.9, "net_total_ev": 142.5, "compact": "🛒先赌怪味饮料+(追补≤3·76%)｜中➔重打工/未中➔轻打工", "gamble_work_option": gwo_b},
                (10, 105): {"total_ev": 516.9, "net_total_ev": 142.5, "compact": "🛒先赌怪味饮料+(追补≤3·76%)｜中➔重打工/未中➔轻打工", "gamble_work_option": gwo_b},
                (8, 19): {"total_ev": 468.5, "net_total_ev": 94.1, "compact": "💼轻打工(+80+20金)"},
                (10, 104): {"total_ev": 468.5, "net_total_ev": 94.1, "compact": "💼轻打工(+80+20金)"},
            },
            "recommended_shop_buys": [{
                "id": 31060,
                "count": 1,
                "cat": "stamina",
                "price": 10,
                "is_gamble": True,
                "gamble_work_option": True,
                "gamble_work_option_first": True,
                "max_gamble_bottles": 3,
                "reason": "先赌重打工(中停➔重/未中补货续赌≤3)",
            }],
        }

        # 1) weekend_map：角标显示条件动作，不出现裸「重度打工」
        sp_map, tr_map = hud_badges.build_badges_for_mode("weekend_map", st_r7, last_wk_adv=wk_b, store_item_catalog=cat)
        flat_map = _flatten_output(sp_map, tr_map)
        self.assertIn("先赌饮料·中重/未中轻", flat_map)
        self.assertNotIn("重度打工", flat_map)
        for fw in _FORBIDDEN_PREACH_WORDS:
            self.assertNotIn(fw, flat_map)

        # 2) weekend_restaurant：未喝药时重打工卡片降为 warn 且明示先去商店赌
        sp_rs, _ = hud_badges.build_badges_for_mode("weekend_restaurant", st_r7, last_wk_adv=wk_b, store_item_catalog=cat)
        heavy_sp = [s for s in sp_rs if "赌中选重" in str(s.get("right", ""))]
        light_sp = [s for s in sp_rs if "未中选轻" in str(s.get("right", ""))]
        self.assertEqual(len(heavy_sp), 1)
        self.assertEqual(heavy_sp[0]["style"], "warn")
        self.assertEqual(len(light_sp), 1)

        # 3) store 清单（路径 B）：①赌 怪味饮料+ · 10金·中停/补续≤3
        sp_st, _ = hud_badges.build_badges_for_mode("store", st_r7, last_wk_adv=wk_b, store_item_catalog=cat)
        chk_b = [s for s in sp_st if s.get("row_group") == "store_checklist"]
        self.assertEqual(len(chk_b), 1)
        self.assertIn("①赌", chk_b[0]["left"])
        self.assertIn("中停/补续≤3", chk_b[0]["right"])

        # 4) store 清单（路径 A 先清岚山槽后零槽赌）：属性书排①，怪味饮料+排②
        gwo_a = dict(gwo_b, clear_arashi_slots_first=True, max_gamble_bottles=1, path_mode="drain_then_gamble")
        wk_a = dict(
            wk_b,
            gamble_work_option=gwo_a,
            act_ev_map={
                (8, 20): {"total_ev": 510.0, "net_total_ev": 135.6, "compact": "🛒先清6岚山槽→零槽赌怪味饮料+(50%)｜中➔重打工/未中➔轻打工", "gamble_work_option": gwo_a},
                (10, 105): {"total_ev": 510.0, "net_total_ev": 135.6, "compact": "🛒先清6岚山槽→零槽赌怪味饮料+(50%)｜中➔重打工/未中➔轻打工", "gamble_work_option": gwo_a},
                (8, 19): {"total_ev": 468.5, "net_total_ev": 94.1, "compact": "💼轻打工(+80+20金)"},
                (10, 104): {"total_ev": 468.5, "net_total_ev": 94.1, "compact": "💼轻打工(+80+20金)"},
            },
            recommended_shop_buys=[
                {"id": 31031, "count": 2, "cat": "stat", "price": 30, "arashi_early_drain": True, "arashiyama_restock_prio": True, "reason": "先清6岚山槽免占槽"},
                {"id": 31060, "count": 1, "cat": "stamina", "price": 10, "is_gamble": True, "gamble_work_option": True, "after_arashi_drain": True, "max_gamble_bottles": 1, "reason": "清槽后零槽赌重打工"},
            ],
        )
        sp_map_a, _ = hud_badges.build_badges_for_mode("weekend_map", st_r7, last_wk_adv=wk_a, store_item_catalog=cat)
        self.assertIn("先清槽赌·中重/未中轻", _flatten_output(sp_map_a, ""))
        sp_st_a, _ = hud_badges.build_badges_for_mode("store", st_r7, last_wk_adv=wk_a, store_item_catalog=cat)
        chk_a = [s for s in sp_st_a if s.get("row_group") == "store_checklist"]
        self.assertEqual(len(chk_a), 2)
        self.assertIn("①", chk_a[0]["left"])
        self.assertIn("运控秘籍", chk_a[0]["right"])
        self.assertIn("②赌", chk_a[1]["left"])
        self.assertIn("中重/未中轻", chk_a[1]["right"])

        # 5) 赌中刷新后（gamble_work_option=None）：自动恢复确定性 ★ 重度打工
        wk_done = dict(
            wk_b,
            gamble_work_option=None,
            act_ev_map={
                (8, 20): {"total_ev": 588.0, "net_total_ev": 213.6, "compact": "🔨重打工(-25体+130+30金)"},
                (10, 105): {"total_ev": 588.0, "net_total_ev": 213.6, "compact": "🔨重打工(-25体+130+30金)"},
                (8, 19): {"total_ev": 468.5, "net_total_ev": 94.1, "compact": "💼轻打工(+80+20金)"},
                (10, 104): {"total_ev": 468.5, "net_total_ev": 94.1, "compact": "💼轻打工(+80+20金)"},
            },
            recommended_shop_buys=[],
        )
        sp_map_done, _ = hud_badges.build_badges_for_mode("weekend_map", dict(st_r7, ps=109), last_wk_adv=wk_done, store_item_catalog=cat)
        self.assertTrue(any(s.get("style") == "best" and s.get("right") == "重度打工" for s in sp_map_done))

    def test_issue73_outer_shop_entry_shows_deferred_gift_label(self) -> None:
        """Issue #73-B 回归：雪原货架有刻意延后的老板的赠礼(31056/31057)且无其他必买时，外层商店入口必须明示留领原因而非写死「暂无必买」。"""
        import coach_catalogs as cc
        import ev_engine as ev

        cat = cc.BLIZZARD_STORE_ITEM_CATALOG
        strat = ev.load_strategy("gacha_flow")
        gift_50 = {"id": 31056, "num": 1, "price": 0, "orig_price": 0}
        scored_ok = [
            {"id": 1, "name": "投射", "score": 80.0, "ps_cost": 18, "fail_rate": 0.0, "props_gain": {101: 40}},
            {"id": 2, "name": "弹跳", "score": 60.0, "ps_cost": 18, "fail_rate": 0.0, "props_gain": {102: 30}},
        ]

        # 1) 平日主界面(ycjm01) + 训练界(ycjm02)：W3 周二 R16，老板的赠礼延后至周末领
        st_wd = _blizzard_state(
            chapter_cfg_id=6, exp_round=16, round=10, round_type=1,
            gold=200, ps=100, store_items=[gift_50],
        )
        for m_name in ("ycjm01", "ycjm02"):
            specs_wd, _ = hud_badges.build_badges_for_mode(
                m_name,
                st_wd,
                last_turn_scored=scored_ok,
                hud_config={"recommendations": {"shop": True}},
                store_item_catalog=cat,
                extract_weekday_shop_items_fn=ev.extract_weekday_shop_items,
                extract_weekday_shop_badge_fn=ev.extract_weekday_shop_badge,
                strategy=strat,
            )
            shop_pills = [s for s in specs_wd if s.get("left") == "商店"]
            self.assertTrue(shop_pills, f"{m_name} 应输出外层商店胶囊")
            self.assertEqual(shop_pills[0].get("style"), "muted")
            self.assertEqual(shop_pills[0].get("right"), "赠礼留周末领")

        # 2) 周六大地图(weekend_map)：W3 周六 R20，老板的赠礼延后至周日一起领
        st_sat = _blizzard_state(
            chapter_cfg_id=6, exp_round=20, round=12, round_type=2,
            weekend_day=1, gold=200, ps=100, store_items=[gift_50],
        )
        wk_sat = {
            "best_act": (12, 17),
            "best_compact": "🎰商业街",
            "recommended_shop_buys": [],
            "act_ev_map": {(12, 17): {"total_ev": 180.0, "net_total_ev": 80.0, "compact": "🎰商业街"}},
        }
        specs_sat, _ = hud_badges.build_badges_for_mode(
            "weekend_map", st_sat, last_wk_adv=wk_sat, store_item_catalog=cat
        )
        sat_pills = [s for s in specs_sat if s.get("left") == "商店"]
        self.assertTrue(sat_pills)
        self.assertEqual(sat_pills[0].get("style"), "muted")
        self.assertEqual(sat_pills[0].get("right"), "赠礼留周日一起领")

    def test_unmodeled_wish_and_non_gold_store_items_manual_pill_and_no_free_mislead(self) -> None:
        """通用防误导回归（岚山生长道具 / 泠奈汉堡券 / 未来同类角色）：
        1) `cat == "other"` 且 `orig_price > 0` 被折 0 金（如岚山 104105 命运洛阳铲）绝不误推「0金·速领」，
           并识别为占岚山补货槽；
        2) 消耗非金币专属代币 `currency_tbl`（如汉堡券）的商品，即便未录表也天生不进 0 金免费/延后赠礼通道；
        3) 商店页统一追加平静中性灰蓝（style='unknown'）「自选 | <商品名>·未纳算」尾标，
           超过 3 项常规推荐时自动折成 3+其余+自选（≤5 槽不撑爆底栏）；无常规必买时顶栏透明提示按需自选。
        """
        from unittest import mock
        import coach_catalogs as cc
        from ev import shop_core

        cat = dict(cc.BLIZZARD_STORE_ITEM_CATALOG)
        ov_map = {
            104101: {"name": "狂暴生长素", "cat": "other", "orig_price": 50, "desc": "当前生长度×2"},
            104104: {"name": "养生续命盆", "cat": "other", "orig_price": 20, "desc": "生长度+30"},
            104105: {"name": "命运洛阳铲", "cat": "other", "orig_price": 10, "desc": "生长度+10"},
        }
        cat_with_ov = dict(cat)
        cat_with_ov.update(ov_map)

        # 1) 岚山折 0 金道具（104105 原价 10 -> 折 0 金）绝不进 0 金真免费，且识别为占补货槽
        it_shovel = {"id": 104105, "num": 1, "price": 0, "frozen": False, "currency_tbl": {}}
        it_growth = {"id": 104101, "num": 1, "price": 20, "frozen": False, "currency_tbl": {}}
        it_burger_voucher = {"id": 100199, "num": 1, "price": 0, "frozen": False, "currency_tbl": {201: 1}}
        st_r9 = _blizzard_state(
            chapter_cfg_id=6,
            exp_round=9,
            round=7,
            round_type=1,
            gold=300,
            main_char_id=1041,
            teammate_char_ids=[1045, 1019, 1011, 1038],
            store_items=[it_growth, it_shovel, it_burger_voucher],
        )

        with mock.patch("ev.primitives.get_store_item_meta", side_effect=lambda iid, _st=None: cat_with_ov.get(int(iid))), \
             mock.patch("ev.shop_core.get_store_item_meta", side_effect=lambda iid, _st=None: cat_with_ov.get(int(iid))):
            self.assertTrue(shop_core.is_store_item_arashiyama_restockable(it_shovel, st_r9))
            self.assertFalse(shop_core.is_recommended_free_store_item(it_shovel, st_r9))
            # 消耗汉堡券(currency_tbl 非空)即使未录表也天生不进 0 金免费 / 延后赠礼
            self.assertFalse(shop_core.is_recommended_free_store_item(it_burger_voucher, st_r9))
            self.assertFalse(shop_core.is_blizzard_deferred_free_gift(it_burger_voucher, st_r9))

        self.assertFalse(hud_badges._is_blizzard_deferred_free_gift_for_hud(it_burger_voucher, st_r9, cat))

        # 2) 商店同时有 5 种常规必买 + 2 件岚山道具：常规折叠为 3 + 其余(还有2种) + 1 枚中性灰蓝「自选」尾标（总计 5 槽）
        st_mix = _blizzard_state(
            chapter_cfg_id=6,
            exp_round=14,
            round=10,
            round_type=2,
            weekend_day=2,
            gold=400,
            main_char_id=1041,
            teammate_char_ids=[1045, 1019, 1011, 1038],
            store_items=[
                {"id": 31019, "num": 1, "price": 30, "frozen": False},
                {"id": 31027, "num": 1, "price": 30, "frozen": False},
                {"id": 31031, "num": 1, "price": 30, "frozen": False},
                {"id": 31039, "num": 1, "price": 30, "frozen": False},
                {"id": 31023, "num": 1, "price": 30, "frozen": False},
                it_growth,
                it_shovel,
            ],
        )
        wk_mix = {
            "day_tag": "第2周·周日",
            "recommended_shop_buys": [
                {"id": 31019, "count": 1, "cat": "stat", "price": 30, "reason": "周末投资"},
                {"id": 31027, "count": 1, "cat": "stat", "price": 30, "reason": "周末投资"},
                {"id": 31031, "count": 1, "cat": "stat", "price": 30, "reason": "周末投资"},
                {"id": 31039, "count": 1, "cat": "stat", "price": 30, "reason": "周末投资"},
                {"id": 31023, "count": 1, "cat": "stat", "price": 30, "reason": "周末投资"},
            ],
        }
        specs_mix, trough_mix = hud_badges.build_badges_for_mode(
            "store",
            st_mix,
            last_wk_adv=wk_mix,
            hud_config={"recommendations": {"shop": True}},
            store_item_catalog=cat_with_ov,
        )
        cl_mix = [sp for sp in specs_mix if sp.get("row_group") == "store_checklist"]
        self.assertEqual(len(cl_mix), 5)
        self.assertEqual(cl_mix[-2]["left"], "其余")
        self.assertEqual(cl_mix[-2]["right"], "还有2种")
        self.assertEqual(cl_mix[-1]["left"], "自选")
        self.assertEqual(cl_mix[-1]["right"], "狂暴生长素等2件·未纳算")
        self.assertEqual(cl_mix[-1]["style"], "unknown")
        self.assertNotIn("道具#104105", trough_mix)

        # 3) 无常规必买且仅有 1 件 cat="other"（养生续命盆）：顶栏透明提示按需自选 + 底栏灰蓝尾标
        st_only_wish = _blizzard_state(
            chapter_cfg_id=6,
            exp_round=16,
            round=10,
            round_type=1,
            gold=200,
            main_char_id=1041,
            store_items=[{"id": 104104, "num": 1, "price": 0, "frozen": False}],
        )
        with mock.patch("ev.primitives.get_store_item_meta", side_effect=lambda iid, _st=None: cat_with_ov.get(int(iid))), \
             mock.patch("ev.shop_core.get_store_item_meta", side_effect=lambda iid, _st=None: cat_with_ov.get(int(iid))):
            specs_ow, trough_ow = hud_badges.build_badges_for_mode(
                "store",
                st_only_wish,
                last_turn_scored=[],
                hud_config={"recommendations": {"shop": True}},
                store_item_catalog=cat_with_ov,
                extract_weekday_shop_badge_fn=lambda _s, _sc: "",
                extract_weekday_shop_items_fn=lambda _s, _sc, **_kw: [],
            )
        self.assertEqual(trough_ow, "商店｜养生续命盆未纳算 · 按需自选")
        cl_ow = [sp for sp in specs_ow if sp.get("row_group") == "store_checklist"]
        self.assertEqual([(sp["left"], sp["right"], sp["style"]) for sp in cl_ow], [("自选", "养生续命盆·未纳算", "unknown")])

        # 4) 未录表但消耗汉堡券(currency_tbl 非空)的商品：进商店自动亮出自选尾标与空店透明提示
        st_voucher_only = _blizzard_state(
            chapter_cfg_id=6,
            exp_round=16,
            round=10,
            round_type=1,
            gold=200,
            main_char_id=1001,
            store_items=[it_burger_voucher],
        )
        specs_vo, trough_vo = hud_badges.build_badges_for_mode(
            "store",
            st_voucher_only,
            last_turn_scored=[],
            hud_config={"recommendations": {"shop": True}},
            store_item_catalog=cat,
            extract_weekday_shop_badge_fn=lambda _s, _sc: "",
            extract_weekday_shop_items_fn=lambda _s, _sc, **_kw: [],
        )
        self.assertIn("未纳算 · 按需自选", trough_vo)
        cl_vo = [sp for sp in specs_vo if sp.get("row_group") == "store_checklist"]
        self.assertEqual(len(cl_vo), 1)
        self.assertEqual(cl_vo[0]["left"], "自选")
        self.assertEqual(cl_vo[0]["style"], "unknown")


if __name__ == "__main__":
    unittest.main()
