#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
test_roster_detail_parser.py — 第 3 刀单测：详情页/结算页解析、闭集技能纠偏与被动监听控制器
"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest

SRC_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")
ROOT_DIR = os.path.dirname(SRC_DIR)
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

import roster_detail_parser as rdp
import roster_pool as rp

REF_DIR = os.path.join(ROOT_DIR, "screenshots", "roster_calibration_refs")
REF_SIGN = os.path.join(REF_DIR, "01_edu_end_sign_detail_10035.jpg")
REF_SHANTANG = os.path.join(REF_DIR, "02_finalactor_detail_shantang_10199.jpg")
REF_BAIMUGUI = os.path.join(REF_DIR, "05_finalactor_detail_baimugui_10383.jpg")
REF_DUDAO_GOLD = os.path.join(REF_DIR, "06_finalactor_detail_dudao_9379_gold.jpg")
REF_OTHER_RAINBOW = os.path.join(REF_DIR, "07_finalactor_detail_other_baimugui_11551_rainbow.jpg")


class TestRosterDetailParser(unittest.TestCase):
    def test_closed_set_skill_matching_and_color_disambiguation(self) -> None:
        # 同名技能「无惧重围」：金(210386/210391) vs 蓝(210401)
        m_gold = rdp.match_skill_from_catalog("无惧重围", "gold")
        self.assertTrue(m_gold["matched"])
        self.assertEqual(m_gold["quality"], 2)
        self.assertIn(m_gold["skill_id"], (210386, 210391))

        m_blue = rdp.match_skill_from_catalog("无惧重围", "blue")
        self.assertTrue(m_blue["matched"])
        self.assertEqual(m_blue["quality"], 1)
        self.assertEqual(m_blue["skill_id"], 210401)

        # 1 字 OCR 误差自动闭集纠偏
        m_typo = rdp.match_skill_from_catalog("中投抗干犹", "blue")
        self.assertTrue(m_typo["matched"])
        self.assertEqual(m_typo["name"], "中投抗干扰")
        self.assertEqual(m_typo["skill_id"], 210055)

        # 角色大招与自带天赋精准按 actor_id 锁定
        m_ult = rdp.match_skill_from_catalog("闪电突袭", "rainbow", actor_id=1007)
        self.assertTrue(m_ult["matched"])
        self.assertEqual(m_ult["skill_id"], 1007001)

        m_tal = rdp.match_skill_from_catalog("无情终结者", "green", actor_id=1013)
        self.assertTrue(m_tal["matched"])
        self.assertEqual(m_tal["skill_id"], 2013001)

    @unittest.skipUnless(
        os.path.exists(REF_SHANTANG) and os.path.exists(REF_BAIMUGUI) and os.path.exists(REF_SIGN),
        "实机标定截图仅在主仓本地存在",
    )
    def test_real_detail_and_sign_screenshots_exact_truth(self) -> None:
        eng = rdp.locr.get_default_ocr_engine()

        # 1) 闪堂电 10199 详情页（摇摆人：控卫灰/分卫紫/小前灰 + 6维 + 9技能）
        res_st = rdp.scan_roster_detail_frame(REF_SHANTANG, ocr_engine=eng)
        self.assertTrue(res_st["ok"])
        self.assertEqual(res_st["view_kind"], "finalactor_base_info_view_v2")
        c_st = res_st["card"]
        self.assertEqual(c_st["actor_id"], 1007)
        self.assertEqual(c_st["score"], 10199)
        self.assertEqual(c_st["stats_6d"], {"101": 1416, "102": 2226, "103": 1263, "104": 1399, "105": 2041, "106": 1454})
        self.assertEqual(c_st["positions"], ["PG", "SG", "SF"])
        self.assertEqual(c_st["pos_suit"], {"PG": "gray", "SG": "purple", "SF": "gray"})
        self.assertEqual(len(c_st["skill_ids"]), 9)
        self.assertEqual(c_st["unverified_skills"], [])
        self.assertIn(1007001, c_st["skill_ids"])
        self.assertIn(210427, c_st["skill_ids"])

        # 2) 百目鬼 10383 详情页（双紫位 控卫紫/小前紫 + 6维 + 9技能）
        res_bm = rdp.scan_roster_detail_frame(REF_BAIMUGUI, ocr_engine=eng)
        self.assertTrue(res_bm["ok"])
        c_bm = res_bm["card"]
        self.assertEqual(c_bm["actor_id"], 1013)
        self.assertEqual(c_bm["score"], 10383)
        self.assertEqual(c_bm["stats_6d"], {"101": 2354, "102": 1844, "103": 1230, "104": 1322, "105": 1651, "106": 1582})
        self.assertEqual(c_bm["positions"], ["PG", "SF"])
        self.assertEqual(c_bm["pos_suit"], {"PG": "purple", "SF": "purple"})
        self.assertEqual(len(c_bm["skill_ids"]), 9)
        self.assertEqual(c_bm["unverified_skills"], [])

        # 3) 克拉丽丝 10035 托管结算注册页（6维 + 7技能）
        res_cl = rdp.scan_roster_detail_frame(REF_SIGN, ocr_engine=eng)
        self.assertTrue(res_cl["ok"])
        self.assertEqual(res_cl["view_kind"], "edu_end_sign_actor_detail_view")
        c_cl = res_cl["card"]
        self.assertEqual(c_cl["actor_id"], 1009)
        self.assertEqual(c_cl["score"], 10035)
        self.assertEqual(c_cl["stats_6d"], {"101": 1462, "102": 1427, "103": 1451, "104": 1438, "105": 1989, "106": 1918})
        self.assertEqual(len(c_cl["skill_ids"]), 7)
        self.assertEqual(c_cl["unverified_skills"], [])

        # 4) 门槛门禁过滤：设为 10500 (SS+) 时，10199 应静默跳过！
        res_skip = rdp.scan_roster_detail_frame(REF_SHANTANG, min_score_filter=10500, ocr_engine=eng)
        self.assertTrue(res_skip["ok"])
        self.assertTrue(res_skip["skipped_below_threshold"])

    @unittest.skipUnless(
        os.path.exists(REF_DUDAO_GOLD) and os.path.exists(REF_OTHER_RAINBOW),
        "金位与他人彩位实机标定截图仅在主仓本地存在",
    )
    def test_gold_vs_rainbow_pill_and_other_player_guard(self) -> None:
        eng = rdp.locr.get_default_ocr_engine()

        # 1) 己方毒岛 9379：必须识别为金位 (gold) 而非彩位，且通过己方门禁
        res_dd = rdp.scan_roster_detail_frame(REF_DUDAO_GOLD, ocr_engine=eng)
        self.assertTrue(res_dd["ok"])
        self.assertFalse(res_dd.get("skipped_other_player"))
        self.assertTrue(res_dd.get("is_own_card"))
        c_dd = res_dd["card"]
        self.assertEqual(c_dd["actor_id"], 1018)
        self.assertEqual(c_dd["score"], 9379)
        self.assertEqual(c_dd["positions"], ["SG"])
        self.assertEqual(c_dd["pos_suit"], {"SG": "gold"})
        self.assertEqual(c_dd["stats_6d"], {"101": 1731, "102": 1302, "103": 1616, "104": 1459, "105": 1446, "106": 1500})
        self.assertEqual(len(c_dd["skill_ids"]), 8)

        # 2) 他人展示百目鬼 11551：默认 require_own_card=True 必须拦截，严禁写入己方球员库
        res_other_blocked = rdp.scan_roster_detail_frame(REF_OTHER_RAINBOW, ocr_engine=eng)
        self.assertTrue(res_other_blocked["ok"])
        self.assertTrue(res_other_blocked.get("skipped_other_player"))
        self.assertFalse(res_other_blocked.get("is_own_card"))
        self.assertNotIn("card", res_other_blocked)

        # 3) 离线显式关闭己方门禁时，验证彩位 (rainbow) 能被精准判出（区别于金位/紫位）
        res_other_raw = rdp.scan_roster_detail_frame(REF_OTHER_RAINBOW, require_own_card=False, ocr_engine=eng)
        self.assertTrue(res_other_raw["ok"])
        self.assertFalse(res_other_raw.get("is_own_card"))
        c_ob = res_other_raw["card"]
        self.assertEqual(c_ob["actor_id"], 1013)
        self.assertEqual(c_ob["score"], 11551)
        self.assertEqual(c_ob["positions"], ["SF"])
        self.assertEqual(c_ob["pos_suit"], {"SF": "rainbow"})
        self.assertEqual(c_ob["stats_6d"], {"101": 2050, "102": 1978, "103": 2045, "104": 2013, "105": 1455, "106": 1735})
        self.assertEqual(len(c_ob["skill_ids"]), 7)

        # 4) 自动补全控制器拦截验证：视觉拦截 + 日志前置拦截均 0 入库
        with tempfile.TemporaryDirectory() as tmp:
            pool_path = os.path.join(tmp, "roster_pool.json")
            captured = []
            ctrl = rdp.RosterDetailAutoCaptureController(
                owner="test_other_guard",
                pool_path=pool_path,
                on_captured=lambda info: captured.append(info),
                ocr_engine=eng,
            )
            try:
                out = ctrl.process_frame_once(REF_OTHER_RAINBOW, view_hint="finalactor_base_info_view_v2")
                self.assertTrue(out.get("skipped_other_player"))
                self.assertEqual(len(captured), 0)
                self.assertEqual(rp.load_roster_pool(pool_path)["active_roster"], [])

                # 日志前置拦截：收到 cs_get_showcase_finalactor_detail 后打开详情页不应启动监听线程
                ctrl.feed_log_line(
                    "[NETWORK] request_call: role_info_sync.cs_get_showcase_finalactor_detail {card_id = 1097, target_uid = 521244}"
                )
                ctrl.feed_log_line(
                    "[UIManager] OpenUIView 889358 true ui.view.card.finalactor.finalactor_base_info_view_v2"
                )
                self.assertEqual(ctrl._active_view, "")
            finally:
                ctrl.close()

    @unittest.skipUnless(os.path.exists(REF_BAIMUGUI), "实机标定截图仅在主仓本地存在")
    def test_auto_capture_controller_process_and_dirty_event(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pool_path = os.path.join(tmp, "roster_pool.json")
            captured = []
            ctrl = rdp.RosterDetailAutoCaptureController(
                owner="test_ctrl",
                pool_path=pool_path,
                on_captured=lambda info: captured.append(info),
            )
            try:
                # 1. 脏标日志行自动标脏
                ctrl.feed_log_line("dispatch: card.sc_add_finalactor {...}")
                self.assertTrue(rp.load_roster_pool(pool_path)["dirty"])

                # 2. 单帧处理达标卡自动原地入库，并验证 HUD 胶囊状态可被正常读取（不被 phase_state 过滤丢弃）
                import hud_badges as hb

                hud_state_path = os.path.join(tmp, "live_scan_hud_state.json")
                orig_get_hud_path = hb.get_live_scan_hud_state_path
                hb.get_live_scan_hud_state_path = lambda: hud_state_path
                try:
                    out = ctrl.process_frame_once(REF_BAIMUGUI, view_hint="finalactor_base_info_view_v2")
                    self.assertTrue(out["ok"])
                    self.assertEqual(len(captured), 1)
                    self.assertIn("百目鬼", out["message"])
                    hud_st = hb.read_active_live_scan_hud_state(path=hud_state_path)
                    self.assertIsNotNone(hud_st)
                    self.assertEqual(hud_st["kind"], "roster_detail")
                    self.assertEqual(hud_st["phase_state"], "done")
                finally:
                    hb.get_live_scan_hud_state_path = orig_get_hud_path
                pool = rp.load_roster_pool(pool_path)
                self.assertEqual(len(pool["active_roster"]), 1)
                self.assertEqual(pool["active_roster"][0]["completeness"], "full")
            finally:
                ctrl.close()

    def test_sign_view_staging_discard_on_breakdown_and_commit_on_keep(self) -> None:
        from unittest import mock

        fake_card = rp.normalize_roster_card({
            "actor_id": 1002,
            "actor_name": "龙宫寺",
            "score": 9662,
            "positions": ["PF"],
            "stats_6d": {"101": 1400, "102": 1800, "103": 1600, "104": 1500, "105": 1300, "106": 1450},
            "stats_source": "visual_detail",
            "skill_ids": [1002001, 2002001, 210427],
            "skills_source": "visual_detail",
            "data_source": "visual_detail",
        })
        fake_parsed = {
            "ok": True,
            "skipped_below_threshold": False,
            "skipped_other_player": False,
            "is_own_card": True,
            "view_kind": "edu_end_sign_actor_detail_view",
            "raw_name": "龙宫寺",
            "card": fake_card,
        }

        with tempfile.TemporaryDirectory() as tmp:
            pool_path = os.path.join(tmp, "roster_pool.json")
            events_log: list[dict] = []
            ctrl = rdp.RosterDetailAutoCaptureController(
                owner="test_sign_staging",
                pool_path=pool_path,
                on_captured=lambda info: events_log.append(info),
                capture_fn=lambda: None,
            )
            try:
                with mock.patch.object(rdp, "scan_roster_detail_frame", return_value=fake_parsed), \
                     mock.patch.object(rdp.hb, "publish_live_scan_hud_state"):
                    # 场景 1：结算页打开 -> 暂存(不落盘) -> 进奖励页停抓屏 -> 分解成笔记 -> 退出结算，零入库且不误标脏
                    ctrl.feed_log_line("[UIManager] OpenUIView 100 true ui.view.education.edu_end.edu_end_sign_actor_detail_view")
                    sid1 = ctrl._sign_session["id"]
                    r_stage = ctrl.process_frame_once("dummy_frame", view_hint="edu_end_sign_actor_detail_view", session_id=sid1)
                    self.assertTrue(r_stage["ok"])
                    self.assertTrue(r_stage.get("staged"))
                    self.assertEqual(rp.load_roster_pool(pool_path)["active_roster"], [])

                    ctrl.feed_log_line("[UIManager] OpenUIView 101 true ui.view.education.edu_end.education_end_reward_view")
                    self.assertEqual(ctrl._active_view, "")

                    ctrl.feed_log_line("[UIManager] OpenUIView 102 true ui.view.education.edu_end.edu_end_note_breakdown_view")
                    ctrl.feed_log_line("[NETWORK] dispatch: note.cs_batch_note_trans_finalactors {finish_finalactor_card_ids = {...}}")
                    ctrl.feed_log_line("[UIManager] CloseUIView 103 ui.view.education.edu_end.edu_end_note_breakdown_view")
                    ctrl.feed_log_line("[UIManager] CloseUIView 104 ui.view.education.edu_end.edu_end_sign_actor_detail_view")

                    pool1 = rp.load_roster_pool(pool_path)
                    self.assertEqual(pool1["active_roster"], [])
                    self.assertFalse(pool1["dirty"])
                    self.assertTrue(any(e.get("action") == "discarded_decomposed" for e in events_log))

                    # 场景 2：快手竞态——OCR 还没算完，玩家已经点分解并退出结算；晚到的 OCR 必须被直接丢弃
                    ctrl.feed_log_line("[UIManager] OpenUIView 200 true ui.view.education.edu_end.edu_end_sign_actor_detail_view")
                    sid2 = ctrl._sign_session["id"]
                    ctrl.feed_log_line("[NETWORK] dispatch: note.cs_batch_note_trans_finalactors {finish_finalactor_card_ids = {...}}")
                    ctrl.feed_log_line("[UIManager] CloseUIView 201 ui.view.education.edu_end.edu_end_sign_actor_detail_view")
                    r_late = ctrl.process_frame_once("dummy_frame", view_hint="edu_end_sign_actor_detail_view", session_id=sid2)
                    self.assertTrue(r_late.get("discarded_decomposed"))
                    self.assertEqual(rp.load_roster_pool(pool_path)["active_roster"], [])

                    # 场景 3：结算保留（未分解）——退出结算时正式落盘入库
                    ctrl.feed_log_line("[UIManager] OpenUIView 300 true ui.view.education.edu_end.edu_end_sign_actor_detail_view")
                    sid3 = ctrl._sign_session["id"]
                    r_stage3 = ctrl.process_frame_once("dummy_frame", view_hint="edu_end_sign_actor_detail_view", session_id=sid3)
                    self.assertTrue(r_stage3.get("staged"))
                    self.assertEqual(rp.load_roster_pool(pool_path)["active_roster"], [])
                    ctrl.feed_log_line("[UIManager] OpenUIView 301 true ui.view.education.edu_end.education_end_reward_view")
                    ctrl.feed_log_line("[UIManager] CloseUIView 302 ui.view.education.edu_end.edu_end_sign_actor_detail_view")
                    pool3 = rp.load_roster_pool(pool_path)
                    self.assertEqual(len(pool3["active_roster"]), 1)
                    self.assertEqual(pool3["active_roster"][0]["card_key"], "1002_9662_PF")

                    # 场景 4：快手保留竞态——OCR 算完前已退出结算且未分解，算完后立即补交入库
                    rp.archive_roster_cards("1002_9662_PF", pool_path=pool_path)
                    ctrl.feed_log_line("[UIManager] OpenUIView 400 true ui.view.education.edu_end.edu_end_sign_actor_detail_view")
                    sid4 = ctrl._sign_session["id"]
                    ctrl.feed_log_line("[UIManager] CloseUIView 401 ui.view.education.edu_end.edu_end_sign_actor_detail_view")
                    r_late_keep = ctrl.process_frame_once("dummy_frame", view_hint="edu_end_sign_actor_detail_view", session_id=sid4)
                    self.assertTrue(r_late_keep["ok"])
                    self.assertEqual(len(rp.load_roster_pool(pool_path)["active_roster"]), 1)

                    # 场景 5：结算外在笔记页批量分解老卡 -> 正常标脏提醒
                    ctrl.feed_log_line("[NETWORK] dispatch: note.cs_batch_note_trans_finalactors {finish_finalactor_card_ids = {...}}")
                    pool5 = rp.load_roster_pool(pool_path)
                    self.assertTrue(pool5["dirty"])
            finally:
                ctrl.close()


if __name__ == "__main__":
    unittest.main()
