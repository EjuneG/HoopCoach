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
        # R21 按剧本分轨：普通 ch7 为 0°C/+30属性/+25材，大师 ch6 实拍纠偏为 5°C/+15属性/+50→+100全上限/+10→+15材
        r21_ch7 = cc.get_blizzard_target_threshold(7, 21)
        r21_ch6 = cc.get_blizzard_target_threshold(6, 21)
        self.assertEqual(r21_ch7["great_min_temp"], 0)
        self.assertEqual(r21_ch7["great_all_stats"], 30)
        self.assertEqual(r21_ch7["great_materials_each"], 25)
        self.assertEqual(r21_ch6["great_min_temp"], 5)
        self.assertEqual(r21_ch6["great_all_stats"], 15)
        self.assertEqual(r21_ch6["success_all_prop_cap"], 50)
        self.assertEqual(r21_ch6["great_all_prop_cap"], 100)
        self.assertEqual(r21_ch6["great_materials_each"], 15)
        self.assertEqual(r21_ch6["great_onsen_mat_pct"], 60)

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
        self.assertEqual(cc.BLIZZARD_BUILDING_UPGRADE_REWARDS["court"][6]["stat"], 36)
        self.assertEqual(cc.BLIZZARD_BUILDING_UPGRADE_REWARDS["court"][8]["stat"], 24)
        self.assertEqual(cc.BLIZZARD_BUILDING_UPGRADE_REWARDS["court"][8]["dual_prop_max"], 80)
        self.assertEqual(cc.BLIZZARD_BUILDING_UPGRADE_REWARDS["court"][9]["stat"], 24)
        self.assertEqual(cc.BLIZZARD_BUILDING_UPGRADE_REWARDS["diner"][6]["gold"], 60)
        self.assertEqual(cc.BLIZZARD_BUILDING_UPGRADE_REWARDS["diner"][7]["gold"], 24)
        self.assertEqual(cc.BLIZZARD_BUILDING_UPGRADE_REWARDS["diner"][8]["gold"], 24)
        self.assertEqual(cc.BLIZZARD_BUILDING_UPGRADE_REWARDS["diner"][8]["dual_prop_max"], 80)
        self.assertEqual(cc.BLIZZARD_BUILDING_UPGRADE_REWARDS["diner"][9]["gold"], 120)
        self.assertEqual(cc.BLIZZARD_BUILDING_UPGRADE_REWARDS["diner"][10]["gold"], 20)
        self.assertEqual(cc.BLIZZARD_DINER_STORE_PPA_DELTA_BY_LV[8], {})
        self.assertEqual(cc.BLIZZARD_DINER_STORE_PPA_DELTA_BY_LV[10], {2: 8, 3: 8, 4: 8, 5: 8})
        self.assertEqual(cc.get_blizzard_diner_eff_ppa_delta(6, 40), 1.5)
        self.assertEqual(cc.get_blizzard_diner_eff_ppa_delta(6, 50), 6.5)
        self.assertEqual(cc.get_blizzard_diner_eff_ppa_delta(8, 110), 0.0)
        self.assertEqual(cc.get_blizzard_diner_eff_ppa_delta(10, 110), 8.0)
        self.assertEqual(cc.BLIZZARD_BUILDING_CAP_DIMS, {23: (101, 106), 22: (104, 103), 21: (102, 105)})
        self.assertEqual(cc.BLIZZARD_BUILDING_UPGRADE_REWARDS["camp_ch6"][9]["stat"], 24)
        self.assertEqual(cc.BLIZZARD_BUILDING_UPGRADE_REWARDS["camp_ch6"][10], {})
        self.assertEqual(cc.BLIZZARD_BUILDING_UPGRADE_REWARDS["camp_ch6"][11], {"dual_prop_max": 120})
        self.assertEqual(cc.BLIZZARD_BUILDING_UPGRADE_REWARDS["camp_ch6"][12], {})
        self.assertEqual(cc.BLIZZARD_BUILDING_UPGRADE_REWARDS["court"][11], {"dual_prop_max": 120})
        self.assertEqual(cc.BLIZZARD_BUILDING_UPGRADE_REWARDS["court"][12], {})
        self.assertEqual(cc.BLIZZARD_BUILDING_LV3_PASSIVES[22]["sat_gold_bonus"], 30)
        self.assertEqual(cc.BLIZZARD_BUILDING_LV3_PASSIVES[21]["fri_night_ps_heal"], 20)
        self.assertEqual(cc.BLIZZARD_BUILDING_LV3_PASSIVES[23]["appear_rate_pct"], 20)
        self.assertEqual(cc.BLIZZARD_BUILDING_LV3_PASSIVES[23]["work_gold_bonus"], 20)
        self.assertEqual(cc.BLIZZARD_COURT_TRAIN_BONUS_BY_LV[6], (20, 10))
        self.assertEqual(cc.BLIZZARD_COURT_TRAIN_BONUS_BY_LV[9], (30, 10))
        self.assertEqual(cc.BLIZZARD_COURT_TRAIN_BONUS_BY_LV[11], (35, 10))
        self.assertEqual(cc.BLIZZARD_COURT_TRAIN_BONUS_BY_LV[12], (40, 10))
        # 营舍 Lv.1~12 逐级 PPA 累加校验：Lv.10 全桶恰好 70%，Lv.12 蓝紫 75% / 金彩 80%
        camp_cum_10 = {b: sum(cc.BLIZZARD_CAMP_GACHA_PPA_DELTA_BY_LV[lv].get(b, 0) for lv in range(1, 11)) for b in (2, 3, 4, 5)}
        camp_cum_12 = {b: sum(cc.BLIZZARD_CAMP_GACHA_PPA_DELTA_BY_LV[lv].get(b, 0) for lv in range(1, 13)) for b in (2, 3, 4, 5)}
        self.assertEqual(camp_cum_10, {2: 70, 3: 70, 4: 70, 5: 70})
        self.assertEqual(camp_cum_12, {2: 75, 3: 75, 4: 80, 5: 80})
        self.assertEqual(cc.get_blizzard_camp_eff_ppa_delta(6, 100), 15.0)
        self.assertEqual(cc.get_blizzard_camp_eff_ppa_delta(6, 160), 20.0)
        self.assertEqual(cc.get_blizzard_camp_eff_ppa_delta(8, 200), 0.0)
        self.assertEqual(cc.get_blizzard_camp_eff_ppa_delta(10, 200), 5.0)
        self.assertEqual(cc.get_blizzard_camp_eff_ppa_delta(11, 200), 0.0)
        self.assertEqual(cc.get_blizzard_camp_eff_ppa_delta(12, 200), 7.5)
        self.assertEqual(cc.BLIZZARD_BUILTIN_CROSS_BUILDING_LINKS[6][21]["pct"], 5)
        self.assertEqual(cc.BLIZZARD_BUILTIN_CROSS_BUILDING_LINKS[6][22]["pct"], 10)
        self.assertEqual(cc.BLIZZARD_BUILTIN_CROSS_BUILDING_LINKS[9][23]["pct"], 5)
        self.assertEqual(cc.BLIZZARD_CROSS_BUILDING_LINKS[100][21]["pct"], 18)
        self.assertEqual(cc.BLIZZARD_CROSS_BUILDING_LINKS[100][22]["kind"], "train_main_pct")
        self.assertEqual(cc.BLIZZARD_CROSS_BUILDING_LINKS[100][22]["sub_pct"], 5)
        self.assertEqual(cc.BLIZZARD_CROSS_BUILDING_LINKS[100][23]["pct"], 4)
        self.assertEqual(cc.BLIZZARD_CROSS_BUILDING_LINKS[390][23]["kind"], "store_ppa_pct")
        self.assertEqual(cc.BLIZZARD_LAMP_3STAR_GIFTS["diner"][3]["gold"], 50)

    def test_blizzard_store_catalog_invariants_and_anchors(self):
        cat = cc.BLIZZARD_STORE_ITEM_CATALOG
        # 规模与来源标签不变量（替代手抄 96 个 ID 集合）
        self.assertGreaterEqual(len(cat), 90)
        free_zero_ids = {31056, 31057, 31208, 31222, 31223, 31224, 31226, 31227, 31228, 31229, 31231}
        for unknown_iid in (31999,):
            self.assertNotIn(unknown_iid, cat)

        verified_cnt = 0
        bijection_cnt = 0
        for iid, meta in cat.items():
            self.assertTrue(31000 <= int(iid) < 32000, f"非雪原段商品 ID: {iid}")
            for req in ("name", "orig_price", "uses_store_ppa"):
                self.assertIn(req, meta, f"{iid} missing {req}")
            self.assertIsInstance(meta["name"], str)
            self.assertTrue(meta["name"].strip(), f"{iid} empty name")
            is_ver = bool(meta.get("verified_from_log"))
            is_bij = bool(meta.get("inferred_from_bijection"))
            self.assertNotEqual(is_ver, is_bij, f"{iid} 必须恰好标为 verified_from_log 或 inferred_from_bijection 之一")
            verified_cnt += int(is_ver)
            bijection_cnt += int(is_bij)
            if meta.get("inferred_range"):
                self.assertTrue(is_bij, f"{iid} inferred_range 仅允许出现在映射条目上")
            if iid in free_zero_ids:
                self.assertEqual(meta["orig_price"], 0, f"{iid} 免费赠礼 orig_price 必须为 0")
            else:
                self.assertGreater(meta["orig_price"], 0, f"{iid} 非免费商品 orig_price 必须 > 0")
            if meta.get("cat") == "facility":
                self.assertIn(meta.get("train_idx"), range(1, 7), f"{iid} invalid train_idx")
                self.assertIn(meta.get("lv_gain"), (1, 2), f"{iid} invalid lv_gain")
            if meta.get("cat") == "stat" and "stat" in meta:
                self.assertIn(meta["stat"], (0, *range(101, 107)), f"{iid} invalid stat id")

        self.assertGreater(verified_cnt, 40)
        self.assertGreater(bijection_cnt, 30)

        # 关键商品锚点（12/29 实机分桶蓝2/紫3/金4零误差校准）
        anchors = {
            31204: {"name": "自选三明治", "cat": "stat", "orig_price": 130, "mode": "rec_2", "per_stat": 40, "gain": 80, "uses_store_ppa": True, "ppa_bucket": 4},
            31206: {"name": "盲盒三明治", "cat": "stat", "orig_price": 60, "mode": "rand_1", "gain": 40, "uses_store_ppa": True, "ppa_bucket": 4},
            31208: {"name": "年货福袋", "cat": "stat", "orig_price": 0, "mode": "rand_1", "gain": 20, "gold_gain": 20, "is_free_gift": True, "uses_store_ppa": True, "ppa_bucket": 4},
            31212: {"name": "巧克力夹心薄饼", "cat": "stamina", "orig_price": 130, "ps": 120, "stat_delta": 30, "uses_store_ppa": True, "ppa_bucket": 4},
            31223: {"name": "神秘补给箱(随机+30)", "orig_price": 0, "gain": 30, "is_free_gift": True, "uses_store_ppa": True, "ppa_bucket": 3},
            31224: {"name": "神秘补给箱(随机+40)", "orig_price": 0, "gain": 40, "is_free_gift": True, "uses_store_ppa": True, "ppa_bucket": 4},
            31226: {"name": "神秘补给箱(随机+40)", "orig_price": 0, "gain": 40, "is_free_gift": True, "uses_store_ppa": True, "ppa_bucket": 4},
            31227: {"name": "买5赠礼(随机+30)", "orig_price": 0, "gain": 30, "is_free_gift": True, "uses_store_ppa": True, "ppa_bucket": 2},
            31228: {"name": "神秘补给箱(随机+45)", "orig_price": 0, "gain": 45, "is_free_gift": True, "uses_store_ppa": True, "ppa_bucket": 3},
            31229: {"name": "豪华补给箱(随机+60)", "orig_price": 0, "gain": 60, "is_free_gift": True, "uses_store_ppa": True, "ppa_bucket": 4},
            31231: {"name": "豪华补给箱(随机+60)", "orig_price": 0, "gain": 60, "is_free_gift": True, "uses_store_ppa": True, "ppa_bucket": 4},
            31200: {"name": "牧场牛奶", "cat": "stamina", "orig_price": 70, "ps": 60, "stat_delta": 30, "mode": "rec_1", "uses_store_ppa": True, "ppa_bucket": 3},
            31202: {"orig_price": 150, "per_stat": 13, "uses_store_ppa": True, "ppa_bucket": 4},
            31007: {"per_stat": 3, "orig_price": 70},
            31045: {"trammel_gain": 5},
            31050: {"state_id": 205},
            31054: {"stat_delta": 20, "uses_store_ppa": True, "ppa_bucket": 4},
            31067: {"state_id": 301},
            31068: {"state_id": 302},
            31070: {"state_id": 303},
            31071: {"state_id": 304, "discount_pct": 60},
            31074: {"stat_delta": -15},
            31077: {"name": "特调专属饮料+", "mode": "rec_1"},
            31080: {"train_idx": 1, "lv_gain": 1},
            31081: {"train_idx": 1, "lv_gain": 2},
            31099: {"train_idx": 6, "lv_gain": 1},
            31100: {"train_idx": 6, "lv_gain": 2},
            31103: {"state_id": 337, "days": 3},
            31104: {"state_id": 337, "days": 4},
            31106: {"state_id": 420, "days": 5},
            31120: {"stat": 105},
            31125: {"stat": 104, "gain": 25},
            31129: {"stat": 106, "gain": 25},
        }
        for iid, exp_fields in anchors.items():
            for k, v in exp_fields.items():
                self.assertEqual(cat[iid][k], v, f"cat[{iid}][{k}] expected {v!r}, got {cat[iid].get(k)!r}")
        self.assertEqual(cc.BLIZZARD_STORE_FREE_GIFT_ID, 31222)
        self.assertEqual(cc.BLIZZARD_STORE_FREE_GIFT_THRESHOLD, 5)

        # 雪原 30xxx 扭蛋基础映射与三段升阶反解关键锚点（含 30082!=#82 避坑与 11 个同系列推演补全）
        base_map_anchors = {
            30005: 5, 30010: 10, 30021: 21, 30025: 31, 30026: 32, 30027: 33,
            30044: 56, 30046: 58, 30047: 59, 30048: 60,
            30051: 76, 30052: 82, 30057: 30057, 30058: 106, 30059: 107,
            30061: 109, 30062: 110, 30063: 111, 30064: 112,
            30070: 118, 30139: 1119, 30140: 1120, 30141: 1121, 30142: 1122,
            30143: 1123, 30144: 1124, 30145: 1125, 30146: 1126, 30147: 1127,
            30148: 10143, 30149: 10144, 30152: 10151,
        }
        for cid, exp_base in base_map_anchors.items():
            self.assertEqual(cc.resolve_blizzard_gashapon_base_id(cid), exp_base, f"base id mismatch for {cid}")
        for cid, base_id in cc.BLIZZARD_GASHAPON_ID_MAP.items():
            self.assertIn(base_id, cc.GASHAPON_CFG_NOTES, f"mapped base id {base_id} (from {cid}) missing in GASHAPON_CFG_NOTES")
        self.assertEqual(cc.GASHAPON_CFG_NOTES[30057]["gain"], 200)
        self.assertEqual(cc.GASHAPON_CFG_NOTES[105]["gain"], 250)

        tier_anchors = {
            30080: (10, 1), 30082: (12, 1), 30095: (31, 1), 30096: (32, 1), 30097: (33, 1),
            30116: (58, 1), 30117: (59, 1), 30118: (60, 1),
            30176: (23, 2), 30119: (76, 1), 30202: (76, 2),
            30054: (96, 0), 30122: (96, 1),
            30125: (30057, 1), 30127: (107, 1),
            30130: (110, 1), 30131: (111, 1), 30132: (112, 1),
            30133: (113, 1), 30134: (114, 1), 30120: (82, 1),
            30208: (106, 2), 30215: (113, 2),
            30228: (1126, 1), 30229: (1127, 1), 30240: (1126, 2), 30241: (1127, 2),
            30150: (10143, 1), 30151: (10144, 1), 30230: (10143, 2), 30231: (10144, 2),
            30053: (95, 0), 30121: (95, 1), 30056: (104, 0), 30124: (104, 1),
            # 30303 冰湖冬钓++ 实机双证独立建档（+12/+24 自动覆盖 30315/30327）；30301/30302 已撤出老双推误映
            30303: (30303, 0), 30315: (30303, 1), 30327: (30303, 2),
        }
        for cid, exp_pair in tier_anchors.items():
            self.assertEqual(cc.resolve_blizzard_gashapon_base_and_tier(cid), exp_pair, f"tier mismatch for {cid}")
        for unverified_ice in (30301, 30302, 30313, 30314, 30325, 30326):
            self.assertEqual(cc.resolve_blizzard_gashapon_base_and_tier(unverified_ice), (None, 0))
        self.assertEqual(cc.resolve_blizzard_gashapon_base_and_tier(30080, trans_id_list=[30010, 30080]), (10, 1))
        self.assertEqual(cc.resolve_blizzard_gashapon_base_and_tier(30176, trans_id_list=[30023, 30093, 30176]), (23, 2))
        self.assertEqual(cc.resolve_blizzard_gashapon_base_and_tier(30241, trans_id_list=[30147, 30229, 30241]), (1127, 2))
        self.assertEqual(cc.resolve_blizzard_gashapon_base_and_tier(30202, trans_id_list=[30051, 30119, 30202]), (76, 2))
        self.assertEqual(cc.resolve_blizzard_gashapon_base_and_tier(30230, trans_id_list=[30148, 30150, 30230]), (10143, 2))
        self.assertEqual(cc.resolve_blizzard_gashapon_base_and_tier(30231, trans_id_list=[30149, 30151, 30231]), (10144, 2))
        # 1 阶起跳再升 2 阶（伍樱实机路径 [30133, 30215] / [30134, 30216]）：不得提前 return (None, 0)，应回落偏移精准解为 2 阶
        self.assertEqual(cc.resolve_blizzard_gashapon_base_and_tier(30215, trans_id_list=[30133, 30215]), (113, 2))
        self.assertEqual(cc.resolve_blizzard_gashapon_base_and_tier(30216, trans_id_list=[30134, 30216]), (114, 2))
        self.assertEqual(cc.resolve_blizzard_gashapon_base_and_tier(30121, trans_id_list=[30053, 30121]), (95, 1))
        self.assertEqual(cc.resolve_blizzard_gashapon_base_and_tier(30124, trans_id_list=[30056, 30124]), (104, 1))
        self.assertEqual(cc.resolve_blizzard_gashapon_base_and_tier(30123, trans_id_list=[30055, 30123]), (None, 0))
        self.assertNotIn(30202, cc.BLIZZARD_NOTE_EGG_CFG_IDS)
        # 真未知 ID 与跳号未实锤区间严禁猜映（30060 实测 100 金绝非 #108，30055 待核销，30203..30207 含跳号；30053/30054/30056 已实锤核销）
        for unk_cid in (30055, 30060, 30203, 30204, 30205, 30206, 30207, 30999):
            self.assertEqual(cc.resolve_blizzard_gashapon_base_and_tier(unk_cid), (None, 0))
            self.assertIsNone(cc.resolve_blizzard_gashapon_base_id(unk_cid))
        # 31216 拉丝昆布汁与 31220 苦荞茶已实锤入库
        kelp = cc.BLIZZARD_STORE_ITEM_CATALOG.get(31216)
        self.assertIsNotNone(kelp)
        self.assertEqual(kelp["name"], "拉丝昆布汁")
        self.assertEqual(kelp["orig_price"], 50)
        self.assertEqual(kelp["gain"], 55)
        self.assertEqual(kelp["ppa_bucket"], 4)

        tea = cc.BLIZZARD_STORE_ITEM_CATALOG.get(31220)
        self.assertIsNotNone(tea)
        self.assertEqual(tea["name"], "苦荞茶")
        self.assertEqual(tea["orig_price"], 100)
        self.assertEqual(tea["gain"], 100)
        self.assertEqual(tea["ps_cap_delta"], -10)
        self.assertEqual(tea["ppa_bucket"], 4)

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

    def test_equipment_guide_db_has_11010_and_36004(self):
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

        # 瓶中青芽 cfg_id=36004 已实机日志+截图双实锤正式入库
        self.assertIn("36004", eqs)
        sprout = eqs["36004"]
        self.assertEqual(sprout["name"], "瓶中青芽")
        self.assertTrue(sprout["released"])
        self.assertEqual(sprout["preferred_training"], "弹跳")
        self.assertEqual(sprout["stat_id"], 102)
        self.assertEqual(sprout["official_tag"], "得分手/动作")
        self.assertEqual(sprout["action_card_style"], "力")
        self.assertEqual(sprout["lv50_composite"], 165)
        self.assertEqual(sprout["stat_tier"], "S")
        self.assertNotEqual(sprout["community_tier"], "未上榜")
        self.assertIn("近距落位1分钟", sprout["skill_summary"])
        self.assertIn("背抵千钧+", sprout["skill_summary"])
        self.assertIn("近距落位升2分钟", sprout["skill_summary"])

        build_script = os.path.join(BASE_DIR, "scripts", "build_equipment_guide_db.py")
        if os.path.isfile(build_script):
            import importlib.util
            spec = importlib.util.spec_from_file_location("build_equipment_guide_db", build_script)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            self.assertEqual(mod.NEW_SEASON_EQUIP_STUBS["瓶中青芽"]["id"], 36004)
            self.assertEqual(mod.VERIFIED_ACTION_CARD_STYLES.get("瓶中青芽"), "力")

    def test_event_choices_preserved_and_incrementally_added(self):
        with open(os.path.join(BASE_DIR, "data", "event_choices.json"), encoding="utf-8") as f:
            ev = json.load(f)
        self.assertEqual(ev["6101002"]["branches"]["2"]["ps"], 40)
        self.assertEqual(ev["6101002"]["branches"]["2"]["effect_id"], 6110004)
        self.assertEqual(ev["6101002"]["branches"]["3"]["coins"], 40)
        self.assertEqual(ev["6101004"]["branches"]["1"]["random_max_prop"], 100)
        self.assertEqual(ev["6101004"]["branches"]["2"]["ps"], 70)
        self.assertEqual(ev["6101004"]["branches"]["2"]["effect_id"], 6110010)
        self.assertEqual(ev["6101006"]["branches"]["2"]["ps"], 70)
        self.assertEqual(ev["6101006"]["branches"]["3"]["coins"], 50)
        self.assertEqual(ev["6101006"]["branches"]["3"]["effect_id"], 6110018)
        self.assertNotIn("5200186", ev)
        self.assertNotIn("5200290", ev)
        self.assertNotIn("9104720", ev)
        self.assertNotIn("9104722", ev)

    def test_verified_mechanics_artifacts_updated(self):
        with open(os.path.join(BASE_DIR, "data", "verified_mechanics.json"), encoding="utf-8") as f:
            mdb = json.load(f)
        self.assertIn("blizzard_mechanics", mdb)
        self.assertEqual(len(mdb["blizzard_mechanics"]["shop_items_31xxx"]), len(cc.BLIZZARD_STORE_ITEM_CATALOG))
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
