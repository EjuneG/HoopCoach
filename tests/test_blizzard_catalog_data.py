#!/usr/bin/env python3
"""雪原越冬合训（blizzard）目录、器材库、事件库与机制真值库校验测试。"""

import json
import os
import sys
import unittest

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(BASE_DIR, "src"))

import coach_catalogs as cc  # noqa: E402


class TestBlizzardCatalogData(unittest.TestCase):
    def test_ch5_legacy_catalog_isolation(self):
        self.assertFalse(cc.is_blizzard_chapter(5))
        self.assertFalse(cc.is_blizzard_chapter(None))
        self.assertIsNone(cc.get_blizzard_mode(5))
        self.assertTrue(all(not (31000 <= int(k) < 32000) for k in cc.STORE_ITEM_CATALOG))
        self.assertIn(11004, cc.NON_CRIT_EQUIPMENT_IDS)
        self.assertIn(1191, cc.STORE_ITEM_CATALOG)
        self.assertIn(82, cc.GASHAPON_CFG_NOTES)

    def test_blizzard_modes_and_rounds(self):
        self.assertTrue(cc.is_blizzard_chapter(7))
        self.assertTrue(cc.is_blizzard_chapter(6))
        m7 = cc.get_blizzard_mode(7)
        m6 = cc.get_blizzard_mode(6)
        self.assertEqual(m7["total_rounds"], 43)
        self.assertEqual(m7["init_temp"], -33)
        self.assertEqual(m7["func_building_ids"], (5, 6, 7))
        self.assertFalse(m7["has_lamp_companion"])
        self.assertFalse(m7["has_witch_burst"])

        self.assertEqual(m6["total_rounds"], 49)
        self.assertEqual(m6["init_temp"], -35)
        self.assertEqual(m6["func_building_ids"], (2, 3, 4))
        self.assertTrue(m6["has_lamp_companion"])
        self.assertTrue(m6["has_witch_burst"])
        self.assertEqual(m6["witch_burst_state_id"], 9903300)
        self.assertEqual(cc.BLIZZARD_ROUNDS["blizzard_rounds"], (8, 21, 36))
        self.assertEqual(cc.BLIZZARD_ROUNDS["onsen_rounds"], (22, 23, 24, 25))
        self.assertEqual(cc.BLIZZARD_TARGET_THRESHOLDS["by_round"][36]["great_min_temp"], 5)
        self.assertEqual(cc.BLIZZARD_TARGET_THRESHOLDS["by_round"][36]["great_all_prop_cap"], 100)

    def test_blizzard_temp_tiers_and_target_thresholds(self):
        self.assertEqual(cc.get_blizzard_temp_tier(-35)["state_id"], 9903400)
        self.assertEqual(cc.get_blizzard_temp_tier(-31)["train_penalty_pct"], -50)
        self.assertEqual(cc.get_blizzard_temp_tier(-30)["state_id"], 9903414)
        self.assertEqual(cc.get_blizzard_temp_tier(-21)["train_penalty_pct"], -10)
        self.assertEqual(cc.get_blizzard_temp_tier(-20)["state_id"], 9903421)
        self.assertEqual(cc.get_blizzard_temp_tier(-20)["train_penalty_pct"], 0)
        self.assertEqual(cc.get_blizzard_temp_tier(0)["train_penalty_pct"], 0)

        thr = cc.BLIZZARD_TARGET_THRESHOLDS
        self.assertEqual(thr["success"]["min_temp"], -20)
        self.assertEqual(thr["great_success"]["min_temp"], 0)
        self.assertEqual(thr["great_minus_success"]["all_stats_total"], 90)
        self.assertEqual(thr["great_minus_success"]["all_materials_total"], 45)

    def test_blizzard_buildings_materials_and_lamp(self):
        self.assertEqual(cc.BLIZZARD_LAMP_EQUIP_ID, 11010)
        self.assertEqual(cc.BLIZZARD_LAMP_META["trammel_event_ids"], {50: 6101002, 70: 6101004, 100: 6101006})
        self.assertEqual(cc.get_blizzard_material_building(7, 21), 7)
        self.assertEqual(cc.get_blizzard_material_building(7, 22), 6)
        self.assertEqual(cc.get_blizzard_material_building(7, 23), 5)
        self.assertEqual(cc.get_blizzard_material_building(6, 21), 4)
        self.assertEqual(cc.get_blizzard_material_building(6, 22), 3)
        self.assertEqual(cc.get_blizzard_material_building(6, 23), 2)
        self.assertEqual(cc.get_blizzard_building_cost(7, 0), 10)
        self.assertEqual(cc.get_blizzard_building_cost(7, 5), 35)
        self.assertEqual(cc.get_blizzard_building_cost(7, 6), 40)
        self.assertIsNone(cc.get_blizzard_building_cost(7, 7))
        self.assertEqual(cc.get_blizzard_building_cost(6, 5), 38)
        self.assertEqual(cc.get_blizzard_building_cost(6, 8), 70)
        self.assertEqual(cc.BLIZZARD_BUILDING_UPGRADE_REWARDS["court"][8]["dual_prop_max"], 80)
        self.assertEqual(cc.BLIZZARD_LAMP_3STAR_GIFTS["diner"][3]["gold"], 50)

    def test_blizzard_store_catalog_verified_and_orig_price(self):
        cat = cc.BLIZZARD_STORE_ITEM_CATALOG
        verified_ids = {
            31000, 31001, 31007, 31011, 31012, 31017,
            31019, 31020, 31021, 31023, 31024, 31025, 31027, 31028, 31029,
            31031, 31032, 31033, 31035, 31036, 31037, 31039, 31040, 31041,
            31043, 31044, 31049, 31050, 31051, 31053, 31056, 31057,
            31059, 31060, 31061, 31070, 31073, 31076, 31077, 31078,
            31083, 31084, 31099, 31103, 31104, 31125, 31129, 31200, 31202, 31222, 31223,
        }
        bijection_ids = {
            31002, 31008, 31009, 31013, 31015, 31016,
            31045, 31047, 31054, 31063, 31064, 31065,
            31067, 31068, 31071, 31074,
            31080, 31081, 31085, 31087, 31088, 31090, 31091,
            31093, 31094, 31096, 31097, 31100, 31106,
            31108, 31109, 31110, 31112, 31113, 31114,
            31116, 31117, 31118, 31120, 31121, 31122,
            31124, 31126, 31128, 31130,
        }
        inferred_range_ids = {
            31085,
            31108, 31112, 31116, 31120, 31124, 31128,
            31110, 31114, 31118, 31122, 31126, 31130,
        }
        self.assertEqual(len(cat), 96)
        self.assertEqual(cat[31223]["orig_price"], 0)
        self.assertEqual(cat[31223]["gain"], 35)
        self.assertTrue(cat[31223]["is_free_gift"])
        self.assertTrue(cat[31223]["uses_store_ppa"])
        self.assertEqual(verified_ids & bijection_ids, set())
        self.assertEqual(set(cat.keys()), verified_ids | bijection_ids)
        # 未实锤雪原新品与未知占位号严禁入库
        for unknown_iid in (31206, 31999):
            self.assertNotIn(unknown_iid, cat)
        for iid, meta in cat.items():
            self.assertIn("orig_price", meta, f"{iid} missing orig_price")
            self.assertIn("name", meta)
            self.assertIn("uses_store_ppa", meta)
            if iid in verified_ids:
                self.assertTrue(meta.get("verified_from_log"), f"{iid} should be verified_from_log")
            else:
                self.assertTrue(meta.get("inferred_from_bijection"), f"{iid} should be inferred_from_bijection")
            if iid in inferred_range_ids:
                self.assertTrue(meta.get("inferred_range"), f"{iid} should mark inferred_range=True")
            else:
                self.assertFalse(meta.get("inferred_range"), f"{iid} should not mark inferred_range")
            if iid in (31056, 31057, 31222, 31223):
                self.assertEqual(meta["orig_price"], 0)
            else:
                self.assertGreater(meta["orig_price"], 0)
            if meta.get("cat") == "facility":
                self.assertIn("train_idx", meta, f"{iid} missing train_idx")
                self.assertIn(meta.get("lv_gain"), (1, 2), f"{iid} missing valid lv_gain")
        self.assertEqual(cat[31200]["name"], "牧场牛奶")
        self.assertEqual(cat[31200]["cat"], "stamina")
        self.assertEqual(cat[31200]["orig_price"], 70)
        self.assertEqual(cat[31200]["ps"], 60)
        self.assertEqual(cat[31200]["stat_delta"], 30)
        self.assertEqual(cat[31200]["mode"], "rec_1")
        self.assertTrue(cat[31200]["uses_store_ppa"])
        self.assertEqual(cat[31200]["ppa_bucket"], 3)
        self.assertEqual(cat[31202]["orig_price"], 150)
        self.assertEqual(cat[31202]["per_stat"], 13)
        self.assertTrue(cat[31202]["uses_store_ppa"])
        self.assertEqual(cat[31007]["per_stat"], 3)
        self.assertEqual(cat[31007]["orig_price"], 70)
        self.assertEqual(cat[31045]["trammel_gain"], 5)
        self.assertEqual(cat[31054]["stat_delta"], 20)
        self.assertTrue(cat[31054]["uses_store_ppa"])
        self.assertEqual(cat[31054]["ppa_bucket"], 3)
        self.assertEqual(cat[31067]["state_id"], 301)
        self.assertEqual(cat[31068]["state_id"], 302)
        self.assertEqual(cat[31070]["state_id"], 303)
        self.assertEqual(cat[31071]["state_id"], 304)
        self.assertEqual(cat[31071]["discount_pct"], 60)
        self.assertEqual(cat[31074]["stat_delta"], -15)
        self.assertEqual(cat[31077]["name"], "特调专属饮料+")
        self.assertEqual(cat[31077]["mode"], "rec_1")
        self.assertEqual(cat[31080]["train_idx"], 1)
        self.assertEqual(cat[31080]["lv_gain"], 1)
        self.assertEqual(cat[31081]["train_idx"], 1)
        self.assertEqual(cat[31081]["lv_gain"], 2)
        self.assertEqual(cat[31099]["train_idx"], 6)
        self.assertEqual(cat[31099]["lv_gain"], 1)
        self.assertEqual(cat[31100]["train_idx"], 6)
        self.assertEqual(cat[31100]["lv_gain"], 2)
        self.assertEqual(cat[31103]["state_id"], 337)
        self.assertEqual(cat[31103]["days"], 3)
        self.assertEqual(cat[31104]["state_id"], 337)
        self.assertEqual(cat[31104]["days"], 4)
        self.assertEqual(cat[31106]["state_id"], 420)
        self.assertEqual(cat[31106]["days"], 5)
        self.assertEqual(cat[31120]["stat"], 105)
        self.assertEqual(cat[31125]["stat"], 104)
        self.assertEqual(cat[31125]["gain"], 25)
        self.assertEqual(cat[31129]["stat"], 106)
        self.assertEqual(cat[31129]["gain"], 25)
        self.assertEqual(cat[31050]["state_id"], 205)
        self.assertEqual(cc.BLIZZARD_STORE_FREE_GIFT_ID, 31222)
        self.assertEqual(cc.BLIZZARD_STORE_FREE_GIFT_THRESHOLD, 5)
        # 雪原实锤 30xxx 扭蛋映射、双段升阶反解与未实锤 ID 安全兜底（致谢玩家：伍樱）
        self.assertEqual(cc.resolve_blizzard_gashapon_base_id(30005), 5)
        self.assertEqual(cc.resolve_blizzard_gashapon_base_id(30010), 10)
        self.assertEqual(cc.resolve_blizzard_gashapon_base_id(30021), 21)
        self.assertEqual(cc.resolve_blizzard_gashapon_base_id(30025), 31)
        self.assertEqual(cc.resolve_blizzard_gashapon_base_id(30044), 56)
        self.assertEqual(cc.resolve_blizzard_gashapon_base_id(30048), 60)
        self.assertEqual(cc.resolve_blizzard_gashapon_base_id(30051), 76)
        self.assertEqual(cc.resolve_blizzard_gashapon_base_id(30052), 82)
        self.assertEqual(cc.resolve_blizzard_gashapon_base_id(30057), 30057)
        self.assertEqual(cc.GASHAPON_CFG_NOTES[30057]["gain"], 200)
        self.assertEqual(cc.GASHAPON_CFG_NOTES[105]["gain"], 250)
        self.assertEqual(cc.resolve_blizzard_gashapon_base_id(30058), 106)
        self.assertEqual(cc.resolve_blizzard_gashapon_base_id(30059), 107)
        self.assertEqual(cc.resolve_blizzard_gashapon_base_id(30061), 109)
        self.assertEqual(cc.resolve_blizzard_gashapon_base_id(30070), 118)
        self.assertEqual(cc.resolve_blizzard_gashapon_base_id(30141), 1121)
        self.assertEqual(cc.resolve_blizzard_gashapon_base_id(30142), 1122)
        self.assertEqual(cc.resolve_blizzard_gashapon_base_id(30145), 1125)
        self.assertEqual(cc.resolve_blizzard_gashapon_base_id(30146), 1126)
        self.assertEqual(cc.resolve_blizzard_gashapon_base_id(30147), 1127)
        self.assertEqual(cc.resolve_blizzard_gashapon_base_id(30148), 10143)
        self.assertEqual(cc.resolve_blizzard_gashapon_base_id(30152), 10151)
        # 28/28 实机日志三段偏移：30001..48 (+70/+153)、30052..70 (+68/+150)、30145..47 (+82/+94)；30082 = 30012+70 (增强#12，绝非#82!)
        self.assertEqual(cc.resolve_blizzard_gashapon_base_and_tier(30080), (10, 1))
        self.assertEqual(cc.resolve_blizzard_gashapon_base_and_tier(30082), (12, 1))
        self.assertEqual(cc.resolve_blizzard_gashapon_base_and_tier(30095), (31, 1))
        self.assertEqual(cc.resolve_blizzard_gashapon_base_and_tier(30118), (60, 1))
        self.assertEqual(cc.resolve_blizzard_gashapon_base_and_tier(30176), (23, 2))
        self.assertEqual(cc.resolve_blizzard_gashapon_base_and_tier(30125), (30057, 1))
        self.assertEqual(cc.resolve_blizzard_gashapon_base_and_tier(30207), (30057, 2))
        self.assertEqual(cc.resolve_blizzard_gashapon_base_and_tier(30127), (107, 1))
        self.assertEqual(cc.resolve_blizzard_gashapon_base_and_tier(30133), (113, 1))
        self.assertEqual(cc.resolve_blizzard_gashapon_base_and_tier(30134), (114, 1))
        self.assertEqual(cc.resolve_blizzard_gashapon_base_and_tier(30120), (82, 1))
        self.assertEqual(cc.resolve_blizzard_gashapon_base_and_tier(30202), (82, 2))
        self.assertEqual(cc.resolve_blizzard_gashapon_base_and_tier(30228), (1126, 1))
        self.assertEqual(cc.resolve_blizzard_gashapon_base_and_tier(30229), (1127, 1))
        self.assertEqual(cc.resolve_blizzard_gashapon_base_and_tier(30240), (1126, 2))
        self.assertEqual(cc.resolve_blizzard_gashapon_base_and_tier(30241), (1127, 2))
        self.assertEqual(cc.resolve_blizzard_gashapon_base_and_tier(30080, trans_id_list=[30010, 30080]), (10, 1))
        self.assertEqual(cc.resolve_blizzard_gashapon_base_and_tier(30176, trans_id_list=[30023, 30093, 30176]), (23, 2))
        self.assertEqual(cc.resolve_blizzard_gashapon_base_and_tier(30241, trans_id_list=[30147, 30229, 30241]), (1127, 2))
        # 未实锤 ID 严禁猜映（含原误映为器材熟练度的 30026/30027）
        for unk_cid in (30026, 30027, 30053, 30062, 30063, 30140, 30999):
            self.assertEqual(cc.resolve_blizzard_gashapon_base_and_tier(unk_cid), (None, 0))
            self.assertIsNone(cc.resolve_blizzard_gashapon_base_id(unk_cid))

    def test_apply_blizzard_ppa_exact_math(self):
        # 31017 随机属性饮++ base=30, ppa=10%
        self.assertEqual(cc.apply_blizzard_ppa(30, 10, 979), 33)
        self.assertEqual(cc.apply_blizzard_ppa(30, 10, 1477), 16)
        # 31077 专精药 base=40, ppa=25%, >1200 -> 25
        self.assertEqual(cc.apply_blizzard_ppa(40, 25, 2099), 25)
        # 31053 酸奶 stat_delta=10, ppa=50%, >1200 -> 7
        self.assertEqual(cc.apply_blizzard_ppa(10, 50, 1700), 7)
        # 31222 base=20, ppa=15%, >1200 -> 11
        self.assertEqual(cc.apply_blizzard_ppa(20, 15, 1368), 11)
        # 跨 1200 分段折半 + 上限截断
        self.assertEqual(cc.apply_blizzard_ppa(20, 10, 1196), 13)  # boosted=22 -> 4 + 18//2 = 13
        self.assertEqual(cc.apply_blizzard_ppa(40, 25, 1190, prop_cap=1205), 15)

    def test_blizzard_weekend_catalog(self):
        self.assertEqual(set(cc.BLIZZARD_WEEKEND_BUILDINGS.keys()), {9, 10, 11, 12})
        self.assertEqual(cc.BLIZZARD_WEEKEND_BUILDINGS[9]["name"], "湖边步道")
        self.assertEqual(cc.BLIZZARD_WEEKEND_BUILDINGS[10]["name"], "渔港食堂")
        self.assertEqual(cc.BLIZZARD_WEEKEND_BUILDINGS[11]["name"], "林中小屋")
        self.assertEqual(cc.BLIZZARD_WEEKEND_BUILDINGS[12]["name"], "商业街")
        self.assertEqual(
            set(cc.BLIZZARD_WEEKEND_OPTIONS.keys()),
            {(9, 102), (9, 103), (10, 104), (10, 105), (11, 106), (12, 17)},
        )
        self.assertEqual(cc.BLIZZARD_WEEKEND_OPTIONS[(10, 104)]["default_base_salary"], 80)
        self.assertEqual(cc.BLIZZARD_WEEKEND_OPTIONS[(10, 105)]["default_base_salary"], 130)
        # 实机截图实锤：(9, 102) 前往后山鹿道 = +40体 + 20~60零用钱（期望+40金，0属性）
        deer = cc.BLIZZARD_WEEKEND_OPTIONS[(9, 102)]
        self.assertEqual(deer["name"], "后山鹿道")
        self.assertEqual(deer["ps_gain"], 40)
        self.assertEqual(deer["gold_min"], 20)
        self.assertEqual(deer["gold_max"], 60)
        self.assertEqual(deer["gold_avg"], 40)
        self.assertFalse(deer["gives_stat"])

        # 实机截图实锤：R8 暴风雪双门槛（成功 >= -20°C / 大成功 >= 5°C）
        r8 = cc.BLIZZARD_TARGET_THRESHOLDS["by_round"][8]
        self.assertEqual(r8["success_min_temp"], -20)
        self.assertEqual(r8["great_min_temp"], 5)
        self.assertEqual(r8["success_all_stats"], 10)
        self.assertEqual(r8["great_all_stats"], 10)
        self.assertEqual(r8["success_all_prop_cap"], 50)
        self.assertEqual(r8["great_all_prop_cap"], 100)
        self.assertEqual(r8["success_materials_each"], 10)
        self.assertEqual(r8["great_materials_each"], 15)

    def test_equipment_guide_db_has_11010_only(self):
        with open(os.path.join(BASE_DIR, "data", "equipment_guide_db.json"), encoding="utf-8") as f:
            gd = json.load(f)
        eqs = gd["equipments"]
        self.assertIn("11010", eqs)
        lamp = eqs["11010"]
        self.assertEqual(lamp["name"], "薪火之灯")
        self.assertTrue(lamp["released"])
        self.assertEqual(lamp["official_tag"], "通用")
        self.assertEqual(lamp["skill_name"], "克制加深")
        self.assertIn("克制时的选卡威力", lamp["skill_summary"])
        # 瓶中青芽 cfg_id 未实锤，不得强行编造条目；但实机截图已验真动作卡属性色为【力】
        self.assertFalse(any(v.get("name") == "瓶中青芽" for v in eqs.values()))
        build_script = os.path.join(BASE_DIR, "scripts", "build_equipment_guide_db.py")
        if os.path.isfile(build_script):
            import importlib.util
            spec = importlib.util.spec_from_file_location("build_equipment_guide_db", build_script)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            self.assertEqual(mod.VERIFIED_ACTION_CARD_STYLES.get("瓶中青芽"), "力")
            self.assertIn("近距落位1分钟", mod.CALIBRATED_73_BY_NAME["瓶中青芽"][6])
            self.assertIn("背抵千钧+", mod.CALIBRATED_73_BY_NAME["瓶中青芽"][6])
            self.assertIn("近距落位升2分钟", mod.CALIBRATED_73_BY_NAME["瓶中青芽"][6])

    def test_event_choices_preserved_and_incrementally_added(self):
        with open(os.path.join(BASE_DIR, "data", "event_choices.json"), encoding="utf-8") as f:
            ev = json.load(f)
        self.assertEqual(ev["6101002"]["branches"]["2"]["ps"], 40)
        self.assertEqual(ev["6101002"]["branches"]["2"]["effect_id"], 6110004)
        self.assertEqual(ev["6101002"]["branches"]["3"]["coins"], 40)
        self.assertEqual(ev["6101004"]["branches"]["1"]["random_max_prop"], 100)
        self.assertEqual(ev["6101004"]["branches"]["2"]["ps"], 68)
        self.assertEqual(ev["6101004"]["branches"]["2"]["effect_id"], 6110010)
        self.assertEqual(ev["6101006"]["branches"]["2"]["ps"], 70)
        self.assertEqual(ev["6101006"]["branches"]["3"]["coins"], 50)
        self.assertEqual(ev["6101006"]["branches"]["3"]["effect_id"], 6110018)
        self.assertNotIn("5200186", ev)
        self.assertEqual(ev["5200290"]["branches"]["2"]["ps"], 30)

    def test_verified_mechanics_artifacts_updated(self):
        with open(os.path.join(BASE_DIR, "data", "verified_mechanics.json"), encoding="utf-8") as f:
            mdb = json.load(f)
        self.assertIn("blizzard_mechanics", mdb)
        self.assertEqual(len(mdb["blizzard_mechanics"]["shop_items_31xxx"]), len(cc.BLIZZARD_STORE_ITEM_CATALOG))
        with open(os.path.join(BASE_DIR, "docs", "verified_mechanics.md"), encoding="utf-8") as f:
            md_text = f.read()
        html_path = os.path.join(BASE_DIR, "docs", "mechanics_db.html")
        html_text = None
        if os.path.isfile(html_path):
            with open(html_path, encoding="utf-8") as f:
                html_text = f.read()
        for token in (
            "11010", "31202", "踏雪游龙", "orig_price", "9903400", "31222",
            "102/102", "total_lv", "球场 8 / 餐车 5 / 营舍 7", "解锁托管功能", "解锁角色心愿",
            "后山鹿道", "物超所值！", "R8 暴风雪大成功",
        ):
            self.assertIn(token, md_text)
            if html_text is not None:
                self.assertIn(token, html_text)
        ems = mdb["blizzard_mechanics"]["enhance_milestones"]
        self.assertEqual(len(ems), 57)
        by_lv = {e["level"]: e["desc"] for e in ems}
        self.assertIn("托管", by_lv[200])
        self.assertIn("心愿", by_lv[210])
        self.assertIn("周中训练/出行", by_lv[60])
        self.assertIn("15级", by_lv[320])
        self.assertNotIn("托管", by_lv[180])


if __name__ == "__main__":
    unittest.main()
