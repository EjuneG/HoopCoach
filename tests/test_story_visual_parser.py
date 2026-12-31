#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""剧情事件白底胶囊按需 OCR、估值接入、角标布局与双端自学习单测。"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import unittest

from PIL import Image, ImageDraw

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(ROOT_DIR, "src")
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

import edu_state_machine as esm
import ev_engine
import hud_badges
import local_ocr
import log_mirror
import story_visual_parser as svp


def _make_synthetic_story_frame(layout: str, size: tuple[int, int] = (1280, 720)) -> Image.Image:
    """构造含黄按钮 + 白底胶囊的标准 16:9 合成帧，供零外部依赖视觉布局单测使用。"""
    w, h = size
    img = Image.new("RGB", (w, h), (22, 30, 44))
    draw = ImageDraw.Draw(img)
    yellow = (242, 200, 62)
    white = (248, 248, 248)

    if layout == "two_options":
        for x0, x1 in ((0.21, 0.49), (0.51, 0.79)):
            draw.rectangle((int(w * x0), int(h * 0.80), int(w * x1), int(h * 0.93)), fill=yellow)
            draw.rectangle((int(w * (x0 + 0.03)), int(h * 0.865), int(w * (x1 - 0.03)), int(h * 0.915)), fill=white)
    elif layout == "three_options":
        for x0, x1 in ((0.09, 0.35), (0.37, 0.63), (0.65, 0.91)):
            draw.rectangle((int(w * x0), int(h * 0.80), int(w * x1), int(h * 0.93)), fill=yellow)
            draw.rectangle((int(w * (x0 + 0.025)), int(h * 0.865), int(w * (x1 - 0.025)), int(h * 0.915)), fill=white)
    elif layout == "vertical_two_options":
        for cy in (0.400, 0.531):
            draw.rectangle((int(w * 0.29), int(h * (cy - 0.036)), int(w * 0.71), int(h * (cy + 0.044))), fill=yellow)
            draw.rectangle((int(w * 0.34), int(h * (cy + 0.002)), int(w * 0.66), int(h * (cy + 0.036))), fill=white)
    elif layout == "vertical_three_options":
        for cy in (0.338, 0.466, 0.594):
            draw.rectangle((int(w * 0.29), int(h * (cy - 0.036)), int(w * 0.71), int(h * (cy + 0.044))), fill=yellow)
            draw.rectangle((int(w * 0.34), int(h * (cy + 0.002)), int(w * 0.66), int(h * (cy + 0.036))), fill=white)
    return img


def _make_stub_ocr_engine(outputs: list[tuple[str, float]]) -> local_ocr.LocalOcrEngine:
    idx = {"i": 0}

    def _backend(_img, *_args, **_kwargs):
        i = idx["i"]
        idx["i"] += 1
        if i < len(outputs):
            txt, conf = outputs[i]
            return {"ok": True, "text": txt, "lines": [txt], "confidence": conf, "backend": "stub"}
        return {"ok": False, "text": "", "lines": [], "confidence": 0.0, "backend": "stub", "error": "exhausted"}

    return local_ocr.LocalOcrEngine(backend=_backend)


class TestStoryPillGrammar(unittest.TestCase):
    def test_common_card_pills(self):
        r1 = svp.parse_story_pill_text("随机属性+10")
        self.assertTrue(r1["ok"])
        self.assertEqual(r1["branch"]["random_prop"], 10)
        self.assertEqual(r1["branch"]["source"], "ocr")

        r2 = svp.parse_story_pill_text("⚡ 精 力 + 10")
        self.assertTrue(r2["ok"])
        self.assertEqual(r2["branch"]["ps"], 10)

        r3 = svp.parse_story_pill_text("4 精力+15")
        self.assertTrue(r3["ok"])
        self.assertEqual(r3["branch"]["ps"], 15)

        r4 = svp.parse_story_pill_text("投射上限+30")
        self.assertTrue(r4["ok"])
        self.assertEqual(r4["branch"]["max_props"], {"101": 30})

        r5 = svp.parse_story_pill_text("随机属性上限+15")
        self.assertTrue(r5["ok"])
        self.assertEqual(r5["branch"]["random_max_prop"], 15)

        r6 = svp.parse_story_pill_text("随机2项属性+10")
        self.assertTrue(r6["ok"])
        self.assertEqual(r6["branch"]["random_prop"], 10)
        self.assertEqual(r6["branch"]["random_prop_count"], 2)

        r7 = svp.parse_story_pill_text("全属性+5")
        self.assertTrue(r7["ok"])
        self.assertEqual(r7["branch"]["props"], {str(k): 5 for k in range(101, 107)})

        r8 = svp.parse_story_pill_text("精力上限+10")
        self.assertTrue(r8["ok"])
        self.assertEqual(r8["branch"]["max_ps"], 10)

        r9 = svp.parse_story_pill_text("体能+15 精力-10 金币+30")
        self.assertTrue(r9["ok"])
        self.assertEqual(r9["branch"]["props"], {"104": 15})
        self.assertEqual(r9["branch"]["ps"], -10)
        self.assertEqual(r9["branch"]["coins"], 30)

        # OCR 形近字容错
        r10 = svp.parse_story_pill_text("投时+20")
        self.assertTrue(r10["ok"])
        self.assertEqual(r10["branch"]["props"], {"101": 20})

        r11 = svp.parse_story_pill_text("休能上跟+25")
        self.assertTrue(r11["ok"])
        self.assertEqual(r11["branch"]["max_props"], {"104": 25})

    def test_unmodeled_and_out_of_range_rejected(self):
        for bad in (
            "",
            "概率获得投射+30",
            "获得随机比赛技能",
            "心情大幅提升",
            "精力+10 队友亲密升温",
            "精力+999",
            "随便聊聊吧",
        ):
            res = svp.parse_story_pill_text(bad)
            self.assertFalse(res["ok"], f"Expected rejection for: {bad!r}, got {res}")


class TestStoryFrameAndLayoutDetection(unittest.TestCase):
    def test_two_options_frame_parsed(self):
        frame = _make_synthetic_story_frame("two_options")
        eng = _make_stub_ocr_engine([("随机属性+10", 0.99), ("精力+10", 0.98)])
        res = svp.parse_story_choice_frame(frame, ocr_engine=eng)
        self.assertTrue(res["ok"])
        self.assertEqual(res["layout_key"], "two_options")
        self.assertEqual(res["branches"]["1"]["random_prop"], 10)
        self.assertEqual(res["branches"]["2"]["ps"], 10)

    def test_three_options_frame_parsed(self):
        frame = _make_synthetic_story_frame("three_options")
        eng = _make_stub_ocr_engine([("投射+15", 0.95), ("精力+20", 0.96), ("金币+30", 0.97)])
        res = svp.parse_story_choice_frame(frame, ocr_engine=eng)
        self.assertTrue(res["ok"])
        self.assertEqual(res["layout_key"], "three_options")
        self.assertEqual(len(res["branches"]), 3)
        self.assertEqual(res["branches"]["3"]["coins"], 30)

    def test_vertical_two_options_detected(self):
        frame = _make_synthetic_story_frame("vertical_two_options")
        eng = _make_stub_ocr_engine([("弹跳+25", 0.93), ("弹跳上限+30", 0.94)])
        res = svp.parse_story_choice_frame(frame, ocr_engine=eng)
        self.assertTrue(res["ok"])
        self.assertEqual(res["layout_key"], "vertical_two_options")
        self.assertEqual(res["branches"]["1"]["props"], {"102": 25})
        self.assertEqual(res["branches"]["2"]["max_props"], {"102": 30})

    def test_blank_frame_or_low_conf_rejected(self):
        blank = Image.new("RGB", (1280, 720), (15, 20, 28))
        eng = _make_stub_ocr_engine([("精力+10", 0.99), ("随机属性+10", 0.99)])
        r_blank = svp.parse_story_choice_frame(blank, ocr_engine=eng)
        self.assertFalse(r_blank["ok"])
        self.assertEqual(r_blank["reason"], "no_story_buttons_detected")

        frame = _make_synthetic_story_frame("two_options")
        eng_low = _make_stub_ocr_engine([("随机属性+10", 0.40), ("精力+10", 0.99)])
        r_low = svp.parse_story_choice_frame(frame, ocr_engine=eng_low)
        self.assertFalse(r_low["ok"])
        self.assertIn("low_conf", r_low["reason"])


class TestTriggerPolicyEvEngineAndBadges(unittest.TestCase):
    def _base_state(self) -> dict:
        st = esm.make_initial_state()
        st["ps"] = 53
        st["ps_max"] = 130
        st["round"] = 36
        st["exp_round"] = 36
        st["round_type"] = 1
        st["props"] = {101: 650, 102: 700, 103: 680, 104: 660, 105: 620, 106: 640}
        st["prop_max"] = {101: 1500, 102: 1500, 103: 1500, 104: 1500, 105: 1500, 106: 1500}
        st["in_story_choice"] = True
        st["story_choice_seq"] = 3
        return st

    def test_should_trigger_policy(self):
        st = self._base_state()
        event_db = {
            "100050": {
                "name": "旧球星卡",
                "branches": {
                    "1": {"count": 2, "ps": 10, "coins": 0, "props": {}, "max_props": {}},
                    "2": {"count": 2, "ps": 0, "coins": 0, "props": {"101": 20}, "max_props": {}},
                },
            },
            "555001": {
                "name": "普通固定事件",
                "branches": {
                    "1": {"count": 2, "ps": 10, "coins": 0, "props": {}, "max_props": {}},
                    "2": {"count": 2, "ps": 0, "coins": 30, "props": {}, "max_props": {}},
                },
            },
        }
        # 1) 可升级的球星卡事件（即便已在库里）也实时触发 OCR 读本号真实档位
        self.assertTrue(svp.should_trigger_story_visual_ocr("100050", "旧球星卡", st, event_db, shared_kind="card_daily"))
        self.assertTrue(svp.should_trigger_story_visual_ocr("100255", "窗台新芽", st, event_db, shared_kind="card_daily"))
        # 2) 已收录完整双分支的普通固定事件走 0ms 快路径
        self.assertFalse(svp.should_trigger_story_visual_ocr("555001", "普通固定事件", st, event_db, shared_kind=None))
        # 3) 未收录的未知事件触发 OCR
        self.assertTrue(svp.should_trigger_story_visual_ocr("999123", "神秘新事件", st, event_db, shared_kind=None))
        # 4) 固定特殊模板事件跳过 OCR
        self.assertFalse(svp.should_trigger_story_visual_ocr("81001", "集训", st, event_db, shared_kind="camp_r10"))
        self.assertFalse(svp.should_trigger_story_visual_ocr("70", "器材加成-70熟练度", st, event_db, shared_kind=None))
        # 5) 同一 seq 已解析过则不重复触发
        st["story_visual_ocr"] = {"ok": True, "ev_id": "100255", "seq": 3, "branches": {"1": {}, "2": {}}}
        self.assertFalse(svp.should_trigger_story_visual_ocr("100255", "窗台新芽", st, event_db, shared_kind="card_daily"))

    def test_ev_engine_uses_live_ocr_over_stale_db_and_supports_new_card_fallback(self):
        st = self._base_state()
        strategy = ev_engine.load_strategy("training_flow")
        # A. 静态库里旧号录的是投射+20，但实拍 OCR 读出本号未升级版是 随机属性+10 vs 精力+10
        stale_db = {
            "100255": {
                "name": "窗台新芽",
                "branches": {
                    "1": {"count": 1, "ps": 0, "coins": 0, "props": {"101": 20}, "max_props": {}},
                    "2": {"count": 1, "ps": 10, "coins": 0, "props": {}, "max_props": {}},
                },
            }
        }
        st["cur_story"] = ("100255", "窗台新芽")
        applied = svp.apply_visual_story_choice_to_state(
            st,
            "100255",
            3,
            {
                "ok": True,
                "layout_key": "two_options",
                "branches": {
                    "1": {"count": 0, "ps": 0, "coins": 0, "props": {}, "max_props": {}, "random_prop": 10, "label": "随机属性+10", "source": "ocr"},
                    "2": {"count": 0, "ps": 10, "coins": 0, "props": {}, "max_props": {}, "label": "精力+10", "source": "ocr"},
                },
                "elapsed_ms": 42.0,
            },
        )
        self.assertTrue(applied)
        adv = ev_engine.evaluate_story_event("100255", "窗台新芽", st, strategy, stale_db)
        self.assertTrue(adv["visual_ocr_used"])
        self.assertEqual(adv["layout_key"], "two_options")
        self.assertEqual(len(adv["scored_options"]), 2)
        by_idx = {o["b_idx"]: o for o in adv["scored_options"]}
        self.assertIn("随机", by_idx["1"]["effects"])
        self.assertIn("精力+10", by_idx["2"]["effects"])

        # 角标系统优先采用 adv["layout_key"]
        badges, _ = hud_badges.build_badges_for_mode(
            "story_choice",
            st,
            last_story_adv=adv,
        )
        self.assertEqual(len(badges), 2)
        # 若 OCR 动态判定为 vertical_two_options，角标 rx 切换到 0.500 竖排坐标
        adv_vert = dict(adv, layout_key="vertical_two_options")
        badges_v, _ = hud_badges.build_badges_for_mode(
            "story_choice",
            st,
            last_story_adv=adv_vert,
        )
        self.assertEqual(len(badges_v), 2)
        self.assertAlmostEqual(badges_v[0]["rx"], 0.500, places=3)

        # B. 无屏/无 OCR 兜底：>100200 新卡反序（1=属性，2=精力+10），<=100200（含 #57 实机 100200 卫生评比红旗）保序（1=精力+10，2=属性）
        st["story_visual_ocr"] = None
        adv_new_fb = ev_engine.evaluate_story_event("100299", "未收录新球星卡", st, strategy, {})
        by_new = {o["b_idx"]: o for o in adv_new_fb["scored_options"]}
        self.assertIn("精力+10", by_new["2"]["effects"])
        self.assertIn("属性/上限", by_new["1"]["effects"])

        adv_old_fb = ev_engine.evaluate_story_event("100199", "未收录老球星卡", st, strategy, {})
        by_old = {o["b_idx"]: o for o in adv_old_fb["scored_options"]}
        self.assertIn("精力+10", by_old["1"]["effects"])

        adv_100200_fb = ev_engine.evaluate_story_event("100200", "卫生评比红旗", st, strategy, {})
        by_200_fb = {o["b_idx"]: o for o in adv_100200_fb["scored_options"]}
        self.assertIn("精力+10", by_200_fb["1"]["effects"])
        self.assertNotIn("精力+10", by_200_fb["2"]["effects"])

        import json as _json
        with open(os.path.join(os.path.dirname(os.path.dirname(__file__)), "data", "event_choices.json"), encoding="utf-8") as f:
            real_edb = _json.load(f)
        adv_100200_db = ev_engine.evaluate_story_event("100200", "卫生评比红旗", st, strategy, real_edb)
        by_200_db = {o["b_idx"]: o for o in adv_100200_db["scored_options"]}
        self.assertIn("精力+10", by_200_db["1"]["effects"])
        self.assertIn("弹跳上限+30", by_200_db["2"]["effects"])

        # C. 精力上限+10 估值支持
        st["cur_story"] = ("998877", "精力上限测试")
        st["story_visual_ocr"] = {
            "ok": True,
            "ev_id": "998877",
            "seq": 3,
            "layout_key": "two_options",
            "branches": {
                "1": {"count": 0, "ps": 0, "max_ps": 10, "coins": 0, "props": {}, "max_props": {}, "label": "精力上限+10"},
                "2": {"count": 0, "ps": 10, "coins": 0, "props": {}, "max_props": {}, "label": "精力+10"},
            },
        }
        adv_mp = ev_engine.evaluate_story_event("998877", "精力上限测试", st, strategy, {})
        by_mp = {o["b_idx"]: o for o in adv_mp["scored_options"]}
        self.assertGreater(by_mp["1"]["ev"], 0.0)
        self.assertIn("精力上限+10", by_mp["1"]["effects"])


class TestControllerAndCrossPlatformLearner(unittest.TestCase):
    def test_controller_retries_and_stale_guard(self):
        calls = {"n": 0}
        resolved_ev = threading.Event()
        got = {}

        def _cap():
            calls["n"] += 1
            if calls["n"] == 1:
                return Image.new("RGB", (1280, 720), (10, 10, 10))
            return _make_synthetic_story_frame("two_options")

        eng = _make_stub_ocr_engine([("随机属性+10", 0.99), ("精力+10", 0.99)])

        def _on_res(ev_id, seq, parsed):
            got["ev_id"] = ev_id
            got["seq"] = seq
            got["parsed"] = parsed
            resolved_ev.set()

        ctrl = svp.StoryChoiceAutoCaptureController(
            on_resolved=_on_res,
            is_event_still_pending=lambda eid, s: eid == "100255" and s == 7,
            capture_fn=_cap,
            ocr_engine=eng,
            initial_delay_sec=0.0,
            retry_delay_sec=0.01,
            max_attempts=3,
        )
        try:
            self.assertTrue(ctrl.trigger_for_story("100255", 7))
            self.assertFalse(ctrl.trigger_for_story("100255", 7))  # 同 (ev_id, seq) 去重
            self.assertTrue(resolved_ev.wait(timeout=2.0))
            self.assertEqual(calls["n"], 2)
            self.assertTrue(got["parsed"]["ok"])
        finally:
            ctrl.close()

        # 序列过期守卫：seq 不一致拒绝写入
        st = esm.make_initial_state()
        st["in_story_choice"] = True
        st["cur_story"] = ("100255", "窗台新芽")
        st["story_choice_seq"] = 8
        self.assertFalse(svp.apply_visual_story_choice_to_state(st, "100255", 7, got["parsed"]))

    def test_story_event_learner_and_log_mirror_batch_snapshots(self):
        event_db: dict = {}
        saved = {"n": 0}

        def _save(_db):
            saved["n"] += 1

        learner = svp.StoryEventLearner()
        pre_state = {
            "ps": 53,
            "gold": 530,
            "props": {101: 600, 102: 600, 103: 600, 104: 600, 105: 600, 106: 600},
            "prop_max": {101: 1500, 102: 1500, 103: 1500, 104: 1500, 105: 1500, 106: 1500},
            "story_visual_ocr": {
                "ok": True,
                "ev_id": "100255",
                "seq": 2,
                "layout_key": "two_options",
                "branches": {
                    "1": {"ps": 0, "coins": 0, "props": {}, "max_props": {}, "random_prop": 10, "label": "随机属性+10", "source": "ocr"},
                    "2": {"ps": 10, "coins": 0, "props": {}, "max_props": {}, "label": "精力+10", "source": "ocr"},
                },
            },
        }
        learner.on_branch_selected("100255", "窗台新芽", "2", pre_state)
        learner.on_effect_id(7000)
        post_state = dict(pre_state, ps=63)
        ok = learner.finalize(post_state, event_db, classify_fn=ev_engine.classify_shared_story_event, save_fn=_save)
        self.assertTrue(ok)
        self.assertEqual(saved["n"], 1)
        self.assertEqual(event_db["100255"]["branches"]["2"]["ps"], 10)
        self.assertEqual(event_db["100255"]["branches"]["2"]["effect_id"], 7000)
        self.assertEqual(event_db["100255"]["branches"]["2"]["count"], 1)
        # 未选的另一侧由 OCR 顺手补齐并标记 source='ocr'
        self.assertEqual(event_db["100255"]["branches"]["1"]["random_prop"], 10)
        self.assertEqual(event_db["100255"]["branches"]["1"]["source"], "ocr")

        # 通用固定模板事件禁止落盘
        learner.on_branch_selected("81001", "澪奈集训事件", "2", pre_state)
        ok_skip = learner.finalize(post_state, event_db, classify_fn=ev_engine.classify_shared_story_event, save_fn=_save)
        self.assertFalse(ok_skip)
        self.assertNotIn("81001", event_db)

        # LogMirror 单次批量喂入能保持选前/选后快照隔离，且捕捉 source_type=13
        m = log_mirror.LiveLogMirror("")
        m.state["ps"] = 53
        m.state["gold"] = 530
        batch_lines = [
            "  event_source_data = {source_id = 20310,source_type = 13}\n",
            "[EDU_MODEL]_LoadStory:    100255    窗台新芽    new_disable_speed_up=    false\n",
            "[SCENARIO]进入选择节点\n",
            "[NETWORK] request_call:    education.cs_event_branch {branch_idx = 2,branch_node_id = 19999}\n",
            "[SCENARIO]触发事件效果:    7000\n",
            "[EDU_MODEL]_SwitchState 离开状态:    2\n",
        ]
        evs = []
        for ln in batch_lines:
            evs.extend(m._feed_line(ln, record_events=True))
        kinds = [e.get("kind") for e in evs if isinstance(e, dict)]
        self.assertIn("story_branch_chosen", kinds)
        self.assertIn("story_effect_id", kinds)
        self.assertIn("story_finalize_learn", kinds)
        br_ev = next(e for e in evs if e.get("kind") == "story_branch_chosen")
        self.assertEqual(br_ev["ev_id"], "100255")
        self.assertEqual(br_ev["br_idx"], "2")
        self.assertEqual(br_ev["snap_state"]["ps"], 53)

    def test_issue48_player_card_ps_guard_and_pill_crop_preprocess(self):
        """Issue #48 回归：球星卡事件 100xxx 拦截 OCR 把精力+10误识为+70，并支持二值复核与防写回污染。"""
        # 1) 预处理剥离顶边按钮大字下沿与左侧黄闪电图标，保留纯白底上的深色文字并垫白边
        pill = Image.new("RGB", (260, 38), (244, 198, 52))
        d = ImageDraw.Draw(pill)
        # 顶边大字下沿杂色
        d.rectangle((40, 0, 220, 6), fill=(35, 35, 40))
        # 中间白色圆角胶囊
        d.rounded_rectangle((12, 8, 248, 30), radius=10, fill=(255, 255, 255))
        # 左侧高饱和亮黄色闪电图标
        d.rectangle((90, 12, 102, 26), fill=(255, 210, 0))
        # 右侧深灰色正文像素块
        d.rectangle((112, 14, 170, 24), fill=(50, 52, 58))
        prep = svp._prepare_story_pill_crop_for_ocr(pill)
        self.assertGreater(prep.size[0], 100)
        # 闪电图标高饱和区域应已被涂白，深灰文字仍保留
        p_px = prep.load()
        has_yellow = any(
            (max(p_px[x, y]) - min(p_px[x, y])) >= 45
            for y in range(prep.size[1])
            for x in range(prep.size[0])
        )
        has_dark = any(
            p_px[x, y][0] < 100 and p_px[x, y][1] < 100 and p_px[x, y][2] < 100
            for y in range(prep.size[1])
            for x in range(prep.size[0])
        )
        self.assertFalse(has_yellow)
        self.assertTrue(has_dark)

        # 2) 100241 球星卡事件：首次 WinRT 误识精力+70、二值重认仍返回+70 -> 整帧拒识不污染 HUD
        img = _make_synthetic_story_frame("two_options")
        stub_bad = _make_stub_ocr_engine([
            ("随机属性+10", 0.0),
            ("精力+70", 0.0),
            ("精力+70", 0.0),  # 二值重认仍错 -> 拒识
        ])
        res_bad = svp.parse_story_choice_frame(img, ocr_engine=stub_bad, ev_id="100241")
        self.assertFalse(res_bad["ok"])
        self.assertIn("implausible_player_card_ps:70", res_bad["reason"])

        # 3) 首次误识+70、二值放大图重认恢复精力+10 -> 放行并采纳正确+10
        stub_recover = _make_stub_ocr_engine([
            ("随机属性+10", 0.0),
            ("精力+70", 0.0),
            ("精力+10", 0.0),  # 二值重认纠回 +10
        ])
        res_rec = svp.parse_story_choice_frame(img, ocr_engine=stub_recover, ev_id="100241")
        self.assertTrue(res_rec["ok"])
        self.assertEqual(res_rec["branches"]["2"]["ps"], 10)

        # 4) apply_visual_story_choice_to_state 与 StoryEventLearner 均拦截异常 ps=70 写回
        st = {"in_story_choice": True, "cur_story": ("100241", "不许说绝对"), "story_choice_seq": 1}
        fake_bad_parsed = {
            "ok": True,
            "layout_key": "two_options",
            "branches": {
                "1": {"ps": 0, "coins": 0, "props": {}, "max_props": {}, "random_prop": 10},
                "2": {"ps": 70, "coins": 0, "props": {}, "max_props": {}},
            },
        }
        self.assertFalse(svp.apply_visual_story_choice_to_state(st, "100241", 1, fake_bad_parsed))
        self.assertNotIn("story_visual_ocr", st)

        learner = svp.StoryEventLearner()
        ev_db: dict = {}
        pre_st = {
            "ps": 109,
            "gold": 120,
            "props": {},
            "prop_max": {},
            "cur_story_source_type": 13,
            "story_visual_ocr": {
                "ok": True,
                "ev_id": "100241",
                "branches": fake_bad_parsed["branches"],
            },
        }
        learner.on_branch_selected("100241", "不许说绝对", "1", pre_st)
        post_st = dict(pre_st, props={105: 10})
        learner.finalize(post_st, ev_db, classify_fn=ev_engine.classify_shared_story_event, save_fn=lambda _d: None)
        # 左分支正常记录实测属性，右分支异常 OCR ps=70 严禁写入
        self.assertIn("1", ev_db.get("100241", {}).get("branches", {}))
        self.assertNotIn("2", ev_db.get("100241", {}).get("branches", {}))

        # 5) 已知里程碑大回体事件（如 6101004 薪火之灯 +70）与非球星卡普通事件复核一致时允许放行
        self.assertTrue(svp.is_plausible_story_ocr_branch("6101004", {"ps": 70})[0])
        stub_mismatch = _make_stub_ocr_engine([
            ("投射+10", 0.0),
            ("精力+70", 0.0),
            ("精力+10", 0.0),  # 非球星卡未知事件两次不一致 -> 拒识
        ])
        res_mm = svp.parse_story_choice_frame(img, ocr_engine=stub_mismatch, ev_id="999999")
        self.assertFalse(res_mm["ok"])
        self.assertIn("ocr_ps_mismatch", res_mm["reason"])

    def test_train_fail_shared_template_layout_and_prob_stamina(self):
        # 1) 普通训练失败全角色归类为 train_fail，不误吞「训练大失败」与「加练事件」
        for eid, ename in (
            ("5300197", "训练失败"),
            ("5300198", "训练失败"),
            ("15002", "澪奈训练失败事件"),
            ("15005", "龙宫寺训练失败事件"),
            ("15032", "佐久间训练失败事件"),
            ("5200046", "百目鬼剑训练失败事件"),
            ("5200163", "训练失败事件"),
        ):
            self.assertEqual(ev_engine.classify_shared_story_event(eid, ename), "train_fail")
        self.assertIsNone(ev_engine.classify_shared_story_event("5300212", "训练大失败"))
        self.assertEqual(ev_engine.classify_shared_story_event("15001", "澪奈加练事件"), "extra_train")

        # 2) 无效果胶囊的普通训练失败界面跳过按需 OCR，但仍保留日志自学习回写
        st = esm.make_initial_state()
        st["ps"] = 46
        st["ps_max"] = 130
        st["round"] = 7
        st["exp_round"] = 7
        st["round_type"] = 2
        st["props"] = {101: 508, 102: 445, 103: 276, 104: 311, 105: 331, 106: 538}
        st["prop_max"] = {101: 2250, 102: 2282, 103: 2198, 104: 2075, 105: 2060, 106: 2122}
        st["in_story_choice"] = True
        st["story_choice_seq"] = 1
        st["cur_story"] = ("5300197", "训练失败")
        self.assertFalse(
            svp.should_trigger_story_visual_ocr("5300197", "训练失败", st, {}, shared_kind="train_fail")
        )
        learner = svp.StoryEventLearner()
        ev_db_learn: dict = {}
        learner.on_branch_selected("5300197", "训练失败", "1", st)
        post_st = dict(st, ps=56)
        self.assertTrue(
            learner.finalize(
                post_st,
                ev_db_learn,
                classify_fn=ev_engine.classify_shared_story_event,
                save_fn=lambda _d: None,
            )
        )
        self.assertEqual(ev_db_learn["5300197"]["branches"]["1"]["ps"], 10)

        # 3) Issue #66 未入库事件 & 单次欧皇 +20 样本污染事件：均稳健首选选项 1，不误导赌命、不虚标百分比
        strategy = ev_engine.load_strategy("training_flow")
        adv_new = ev_engine.evaluate_story_event("5300197", "训练失败", st, strategy, {})
        self.assertEqual(len(adv_new["scored_options"]), 2)
        self.assertEqual(adv_new["scored_options"][0]["b_idx"], "1")
        self.assertEqual(adv_new["scored_options"][1]["b_idx"], "2")
        self.assertGreater(adv_new["scored_options"][0]["ev"], 0.0)
        self.assertLess(adv_new["scored_options"][1]["ev"], adv_new["scored_options"][0]["ev"])
        self.assertNotIn("50%", adv_new["scored_options"][1]["effects"])
        self.assertEqual(
            hud_badges._format_story_badge_effect(adv_new["scored_options"][0]["effects"]),
            "精力+10",
        )
        self.assertEqual(
            hud_badges._format_story_badge_effect(adv_new["scored_options"][1]["effects"]),
            "概率精力+20 / 失败-20体",
        )

        # 仅含单次欧皇 +20 样本的 15005 也不得把选项 2 误判成 100% 必回 +20
        skewed_db = {
            "15005": {
                "name": "龙宫寺训练失败事件",
                "branches": {
                    "2": {"count": 1, "effect_id": 3, "ps": 20, "coins": 0, "props": {}, "max_props": {}}
                },
            }
        }
        adv_skew = ev_engine.evaluate_story_event("15005", "龙宫寺训练失败事件", st, strategy, skewed_db)
        self.assertEqual(adv_skew["scored_options"][0]["b_idx"], "1")
        self.assertGreater(adv_skew["scored_options"][0]["ev"], adv_skew["scored_options"][1]["ev"])

        # 4) 所有训练失败 / 训练大失败均对齐竖排双选项布局并正确挂贴纸
        self.assertEqual(hud_badges.resolve_story_option_layout("5300197", "训练失败", 2), "vertical_two_options")
        self.assertEqual(hud_badges.resolve_story_option_layout("15005", "龙宫寺训练失败事件", 2), "vertical_two_options")
        self.assertEqual(hud_badges.resolve_story_option_layout("5300212", "训练大失败", 2), "vertical_two_options")

        specs, trough = hud_badges._build_badges_story_choice(
            {
                "show_story": True,
                "last_story_adv": adv_new,
                "anc": hud_badges.DEFAULT_HUD_ANCHORS,
                "show_sec": True,
            }
        )
        self.assertEqual(trough, "")
        self.assertEqual(len(specs), 2)
        self.assertEqual(specs[0]["right"], "精力+10")
        self.assertEqual(specs[1]["right"], "概率精力+20 / 失败-20体")
        self.assertAlmostEqual(specs[0]["rx"], 0.500, places=3)
        self.assertAlmostEqual(specs[1]["rx"], 0.500, places=3)
        self.assertLess(specs[0]["ry"], specs[1]["ry"])


class TestEventChoicesLocalOverlay(unittest.TestCase):
    """静态基线只读 + 本地叠加层差分读写。"""

    def setUp(self):
        import live_coach

        self.lc = live_coach
        self._td = tempfile.TemporaryDirectory()
        self.td = self._td.name
        self.base_path = os.path.join(self.td, "event_choices.json")
        self.local_path = os.path.join(self.td, "event_choices.local.json")
        self.base_db = {
            "100": {
                "name": "官方事件",
                "branches": {
                    "1": {
                        "count": 3,
                        "ps": 10,
                        "coins": 0,
                        "props": {},
                        "max_props": {},
                        "random_max_prop": 100,
                        "label": "选项1",
                    }
                },
            }
        }
        with open(self.base_path, "w", encoding="utf-8") as f:
            json.dump(self.base_db, f, ensure_ascii=False, indent=2)
        self._orig_events = self.lc.EVENTS_FILE
        self._orig_local = self.lc.LOCAL_EVENTS_FILE
        self._repo_base = os.path.join(ROOT_DIR, "data", "event_choices.json")
        self._repo_local = os.path.join(ROOT_DIR, "data", "event_choices.local.json")
        with open(self._repo_base, "rb") as f:
            self._repo_base_bytes = f.read()
        self._repo_local_existed = os.path.exists(self._repo_local)
        self.lc.EVENTS_FILE = self.base_path

    def tearDown(self):
        self.lc.EVENTS_FILE = self._orig_events
        self.lc.LOCAL_EVENTS_FILE = self._orig_local
        self._td.cleanup()
        with open(self._repo_base, "rb") as f:
            self.assertEqual(f.read(), self._repo_base_bytes, "测试不得改写仓库 data/event_choices.json")
        if not self._repo_local_existed:
            self.assertFalse(
                os.path.exists(self._repo_local),
                "测试不得在仓库生成 data/event_choices.local.json",
            )

    def test_save_writes_local_overlay_and_keeps_baseline_readonly(self):
        learned = self.lc.load_event_db()
        learned["100"]["branches"]["1"]["count"] = 4
        learned["100"]["branches"]["1"]["ps"] = 12
        learned["100"]["branches"]["2"] = {
            "count": 1,
            "ps": 0,
            "coins": 30,
            "props": {},
            "max_props": {},
            "label": "选项2",
        }
        learned["99999"] = {
            "name": "本地新学事件",
            "branches": {
                "1": {
                    "count": 1,
                    "ps": -20,
                    "coins": 0,
                    "props": {},
                    "max_props": {},
                    "label": "选项1",
                }
            },
        }
        self.lc.save_event_db(learned)

        with open(self.base_path, "r", encoding="utf-8") as f:
            saved_base = json.load(f)
        self.assertEqual(saved_base, self.base_db)

        self.assertTrue(os.path.isfile(self.local_path))
        with open(self.local_path, "r", encoding="utf-8") as f:
            overlay = json.load(f)
        self.assertEqual(
            overlay,
            {
                "100": {
                    "branches": {
                        "1": learned["100"]["branches"]["1"],
                        "2": learned["100"]["branches"]["2"],
                    }
                },
                "99999": learned["99999"],
            },
        )
        self.assertNotIn("name", overlay["100"])
        self.assertEqual(overlay["100"]["branches"]["1"]["random_max_prop"], 100)

        reloaded = self.lc.load_event_db()
        self.assertEqual(reloaded["100"]["name"], "官方事件")
        self.assertEqual(reloaded["100"]["branches"]["2"]["coins"], 30)
        self.assertEqual(reloaded["99999"]["name"], "本地新学事件")

    def test_merge_read_preserves_baseline_extension_fields(self):
        overlay = {
            "100": {
                "branches": {
                    "1": {
                        "count": 9,
                        "ps": 15,
                        "coins": 0,
                        "props": {},
                        "max_props": {},
                        "label": "选项1",
                    }
                }
            }
        }
        with open(self.local_path, "w", encoding="utf-8") as f:
            json.dump(overlay, f, ensure_ascii=False, indent=2)

        merged = self.lc.load_event_db()
        branch = merged["100"]["branches"]["1"]
        self.assertEqual(branch["count"], 9)
        self.assertEqual(branch["ps"], 15)
        self.assertEqual(branch["random_max_prop"], 100)
        self.assertEqual(merged["100"]["name"], "官方事件")

    def test_no_diff_does_not_create_empty_local_file(self):
        loaded = self.lc.load_event_db()
        self.lc.save_event_db(loaded)
        self.assertFalse(os.path.exists(self.local_path))

    def test_corrupt_local_overlay_falls_back_to_baseline(self):
        with open(self.local_path, "w", encoding="utf-8") as f:
            f.write("{not-json")
        loaded = self.lc.load_event_db()
        self.assertEqual(loaded["100"]["name"], "官方事件")
        self.assertEqual(loaded["100"]["branches"]["1"]["random_max_prop"], 100)
        with open(self.local_path, "r", encoding="utf-8") as f:
            self.assertEqual(f.read(), "{not-json")

    def test_monkeypatch_events_file_derives_sibling_local_json(self):
        root_local = os.path.join(ROOT_DIR, "data", "event_choices.local.json")
        existed_before = os.path.exists(root_local)
        bytes_before = open(root_local, "rb").read() if existed_before else None

        derived = self.lc.get_effective_local_events_file()
        self.assertEqual(os.path.normcase(derived), os.path.normcase(self.local_path))
        learned = self.lc.load_event_db()
        learned["100"]["branches"]["1"]["count"] = 8
        self.lc.save_event_db(learned)
        self.assertTrue(os.path.isfile(self.local_path))
        if existed_before:
            self.assertEqual(open(root_local, "rb").read(), bytes_before)
        else:
            self.assertFalse(os.path.exists(root_local))


if __name__ == "__main__":
    unittest.main()
