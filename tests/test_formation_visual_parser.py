#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
test_formation_visual_parser.py — Issue #65「选择队友」前景主练角色按需 OCR 校正单测
"""

from __future__ import annotations

import os
import sys
import threading
import unittest
from unittest.mock import MagicMock

from PIL import Image

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(ROOT_DIR, "src")
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

import edu_state_machine as esm
import formation_visual_parser as fvp


class _ScriptedOcrEngine:
    """按调用顺序返回预设 OCR 结果的轻量桩对象。"""

    def __init__(self, responses: list[dict]) -> None:
        self._responses = list(responses)
        self.calls: list[tuple[int, int]] = []

    def recognize_text(self, img) -> dict:
        self.calls.append(img.size)
        if not self._responses:
            return {"ok": False, "text": "", "lines": [], "error": "exhausted"}
        return dict(self._responses.pop(0))


class TestFormationStateMachineTeammateSeq(unittest.TestCase):
    def test_teammate_panel_open_increments_seq_and_marks_changed(self) -> None:
        st = esm.make_initial_state()
        sb = [""]
        # 进入选主力并先后点击 1007 -> 1037 -> 1046，然后点回已缓存的 1037（无新 RPC）
        lines = [
            "[12-30 23:34:47]:[INFO] [UIManager] <color=cyan>OpenUIView</color> 100 true ui.view.education.formation.ui_education_formation_main_player_panel_v2",
            "[12-30 23:34:48]:[INFO] [NETWORK] request_call: education.cs_edu_initactor_record {initactor_cfg_id = 1007}",
            "[12-30 23:34:50]:[INFO] [NETWORK] request_call: education.cs_edu_initactor_record {initactor_cfg_id = 1037}",
            "[12-30 23:34:52]:[INFO] [NETWORK] request_call: education.cs_edu_initactor_record {initactor_cfg_id = 1046}",
        ]
        for ln in lines:
            esm.update_ui_state_from_line(st, ln, sb)

        self.assertEqual(st["pre_edu_char_id"], 1046)
        self.assertEqual(st["pre_edu_teammate_seq"], 0)
        self.assertEqual(esm.compute_active_hud_view_mode(st), "hidden")
        self.assertFalse(fvp.is_teammate_panel_top_active(st))

        # 点击下一步打开选择队友：前 2 步不弹配装卡（mode 保持 hidden），但必须标记 changed=True 并推进 seq 触发静默 OCR 校正
        res1 = esm.update_ui_state_from_line(
            st,
            "[12-30 23:34:55]:[INFO] [UIManager] <color=cyan>OpenUIView</color> 120 true ui.view.education.formation.ui_education_formation_teammate_panel_v2",
            sb,
        )
        self.assertTrue(res1["changed"])
        self.assertEqual(res1["mode"], "hidden")
        self.assertEqual(st["pre_edu_teammate_seq"], 1)
        self.assertTrue(fvp.is_teammate_panel_top_active(st))

        # 已完成本次 OCR 核验后，进入选笔记开始展示配装卡（mode=initactor），退回选择队友立刻隐藏且不重复推进 seq（零重复抓屏）
        fvp.apply_visual_pre_edu_char_to_state(
            st,
            1037,
            expected_teammate_seq=1,
            parsed={"ok": True, "char_id": 1037, "char_name": "野上", "match_method": "exact"},
        )
        res_note = esm.update_ui_state_from_line(
            st,
            "[12-30 23:35:05]:[INFO] [UIManager] <color=cyan>OpenUIView</color> 150 true ui.view.education.formation.formation_train_note_select_view",
            sb,
        )
        self.assertEqual(res_note["mode"], "initactor")
        self.assertEqual(st["pre_edu_char_id"], 1037)
        self.assertFalse(fvp.is_teammate_panel_top_active(st))

        res_back_verified = esm.update_ui_state_from_line(
            st,
            "[12-30 23:35:10]:[INFO] [UIManager] <color=cyan>CloseUIView</color> 160 ui.view.education.formation.formation_train_note_select_view",
            sb,
        )
        self.assertTrue(fvp.is_teammate_panel_top_active(st))
        self.assertTrue(res_back_verified["changed"])
        self.assertEqual(res_back_verified["mode"], "hidden")
        self.assertEqual(st["pre_edu_teammate_seq"], 1)

        # 返回选主力，切回另一缓存角色后再次打开选择队友 -> seq 推进为 2
        esm.update_ui_state_from_line(
            st,
            "[12-30 23:35:12]:[INFO] [UIManager] <color=cyan>CloseUIView</color> 170 ui.view.education.formation.ui_education_formation_teammate_panel_v2",
            sb,
        )
        self.assertFalse(fvp.is_teammate_panel_top_active(st))
        res2 = esm.update_ui_state_from_line(
            st,
            "[12-30 23:35:18]:[INFO] [UIManager] <color=cyan>OpenUIView</color> 190 true ui.view.education.formation.ui_education_formation_teammate_panel_v2",
            sb,
        )
        self.assertTrue(res2["changed"])
        self.assertEqual(st["pre_edu_teammate_seq"], 2)

    def test_unverified_return_from_covering_view_retriggers_seq(self) -> None:
        st = esm.make_initial_state()
        sb = [""]
        for ln in (
            "[12-30 23:34:47]:[INFO] [UIManager] <color=cyan>OpenUIView</color> 100 true ui.view.education.formation.ui_education_formation_main_player_panel_v2",
            "[12-30 23:34:48]:[INFO] [NETWORK] request_call: education.cs_edu_initactor_record {initactor_cfg_id = 1046}",
            "[12-30 23:34:50]:[INFO] [UIManager] <color=cyan>OpenUIView</color> 120 true ui.view.education.formation.ui_education_formation_teammate_panel_v2",
        ):
            esm.update_ui_state_from_line(st, ln, sb)
        self.assertEqual(st["pre_edu_teammate_seq"], 1)

        # 关闭与覆层无关的普通提示/锁屏视图不应误推进 seq
        esm.update_ui_state_from_line(
            st,
            "[12-30 23:34:50]:[INFO] [UIManager] <color=cyan>OpenUIView</color> 121 true ui.view.common.request_lock_view",
            sb,
        )
        res_lock = esm.update_ui_state_from_line(
            st,
            "[12-30 23:34:50]:[INFO] [UIManager] <color=cyan>CloseUIView</color> 122 ui.view.common.request_lock_view",
            sb,
        )
        self.assertFalse(res_lock["changed"])
        self.assertEqual(st["pre_edu_teammate_seq"], 1)

        # 尚未完成 OCR 核验即秒切入「选择笔记」，随后折返「选择队友」-> 必须补推进 seq 并置 changed=True
        esm.update_ui_state_from_line(
            st,
            "[12-30 23:34:51]:[INFO] [UIManager] <color=cyan>OpenUIView</color> 125 true ui.view.education.formation.formation_train_note_select_view",
            sb,
        )
        self.assertFalse(fvp.is_teammate_panel_top_active(st))
        res_back = esm.update_ui_state_from_line(
            st,
            "[12-30 23:34:53]:[INFO] [UIManager] <color=cyan>CloseUIView</color> 130 ui.view.education.formation.formation_train_note_select_view",
            sb,
        )
        self.assertTrue(fvp.is_teammate_panel_top_active(st))
        self.assertTrue(res_back["changed"])
        self.assertEqual(st["pre_edu_teammate_seq"], 2)


class TestTeammateMainCharTextParser(unittest.TestCase):
    def setUp(self) -> None:
        self.catalog = fvp.load_playable_char_catalog()

    def test_catalog_loaded_and_excludes_npc(self) -> None:
        self.assertGreaterEqual(len(self.catalog["by_id"]), 40)
        self.assertIn(1037, self.catalog["by_id"])
        self.assertEqual(self.catalog["by_id"][1037]["short_name"], "野上")
        self.assertNotIn(1999, self.catalog["by_id"])

    def test_header_validation(self) -> None:
        self.assertTrue(fvp.is_teammate_header_text("选择队友"))
        self.assertTrue(fvp.is_teammate_header_text("<< 选择队友"))
        self.assertFalse(fvp.is_teammate_header_text("选择笔记"))
        self.assertFalse(fvp.is_teammate_header_text("选择主力"))
        self.assertFalse(fvp.is_teammate_header_text("选择器材"))
        self.assertFalse(fvp.is_teammate_header_text("4周 星期四"))
        self.assertFalse(fvp.is_teammate_header_text(""))

    def test_exact_and_merged_lines(self) -> None:
        r1 = fvp.parse_teammate_main_char_lines(
            ["指导", "SSR野上", "大前"],
            catalog=self.catalog,
            header_text="选择队友",
        )
        self.assertTrue(r1["ok"])
        self.assertEqual(r1["char_id"], 1037)
        self.assertEqual(r1["char_name"], "野上")
        self.assertEqual(r1["match_method"], "exact")

        r2 = fvp.parse_teammate_main_char_lines(
            ["★ 指导 SSR克拉丽丝 控卫"],
            catalog=self.catalog,
            header_text="选择队友",
        )
        self.assertTrue(r2["ok"])
        self.assertEqual(r2["char_id"], 1009)
        self.assertEqual(r2["char_name"], "克拉丽丝")

    def test_single_char_name_lin_strict_guard(self) -> None:
        # 1043 林（SSR）带前缀精确命中
        ok_lin = fvp.parse_teammate_main_char_lines(
            ["指导", "SSR林", "分卫"],
            catalog=self.catalog,
            header_text="选择队友",
        )
        self.assertTrue(ok_lin["ok"])
        self.assertEqual(ok_lin["char_id"], 1043)

        # 不带稀有度前缀的裸单字「林」必须拦截防噪点误判
        bare_lin = fvp.parse_teammate_main_char_lines(
            ["指导", "林", "分卫"],
            catalog=self.catalog,
            header_text="选择队友",
        )
        self.assertFalse(bare_lin["ok"])

        # 稀有度明显冲突（R林 vs SSR林）必须拦截
        bad_rar = fvp.parse_teammate_main_char_lines(
            ["指导", "R林", "分卫"],
            catalog=self.catalog,
            header_text="选择队友",
        )
        self.assertFalse(bad_rar["ok"])

    def test_fuzzy_ocr_typo_and_anti_false_positive(self) -> None:
        # Issue #65 同款同音形近字：SSR夜上 -> 野上 (1037)
        r_typo = fvp.parse_teammate_main_char_lines(
            ["指导", "SSR夜上", "大前"],
            catalog=self.catalog,
            header_text="选择队友",
        )
        self.assertTrue(r_typo["ok"])
        self.assertEqual(r_typo["char_id"], 1037)
        self.assertEqual(r_typo["match_method"], "fuzzy")

        # 3 字名 1 字错字容错：SR龙官寺 -> 龙宫寺 (1002)
        r_lgs = fvp.parse_teammate_main_char_lines(
            ["指导", "SR龙官寺", "控卫"],
            catalog=self.catalog,
            header_text="选择队友",
        )
        self.assertTrue(r_lgs["ok"])
        self.assertEqual(r_lgs["char_id"], 1002)

        # 缺少「指导」锚点必须拒绝
        r_no_guide = fvp.parse_teammate_main_char_lines(
            ["SSR野上", "大前"],
            catalog=self.catalog,
            header_text="选择队友",
        )
        self.assertFalse(r_no_guide["ok"])
        self.assertEqual(r_no_guide["reason"], "missing_guide_anchor")

        # 标题不是「选择队友」必须拒绝
        r_wrong_hdr = fvp.parse_teammate_main_char_lines(
            ["指导", "SSR野上", "大前"],
            catalog=self.catalog,
            header_text="选择笔记",
        )
        self.assertFalse(r_wrong_hdr["ok"])
        self.assertEqual(r_wrong_hdr["reason"], "header_mismatch")

        # 稀有度冲突（R野上 vs SSR野上）必须拒绝
        r_bad_rar = fvp.parse_teammate_main_char_lines(
            ["指导", "R野上", "大前"],
            catalog=self.catalog,
            header_text="选择队友",
        )
        self.assertFalse(r_bad_rar["ok"])

        # 纯噪声必须拒绝
        r_noise = fvp.parse_teammate_main_char_lines(
            ["指导", "契合度:良", "大前"],
            catalog=self.catalog,
            header_text="选择队友",
        )
        self.assertFalse(r_noise["ok"])


class TestTeammateFrameAndController(unittest.TestCase):
    def test_frame_parser_combined_and_deskew_retry(self) -> None:
        img = Image.new("RGB", (1920, 1080), (180, 225, 245))

        # 1) 常规组合 ROI 一次命中（仅 2 次小 ROI OCR）
        eng1 = _ScriptedOcrEngine([
            {"ok": True, "text": "选择队友", "lines": ["选择队友"]},
            {"ok": True, "text": "指导 SSR野上 大前", "lines": ["指导", "SSR野上", "大前"]},
        ])
        res1 = fvp.parse_teammate_main_char_frame(img, ocr_engine=eng1)
        self.assertTrue(res1["ok"])
        self.assertEqual(res1["char_id"], 1037)
        self.assertEqual(res1["pass"], "combined")
        self.assertEqual(len(eng1.calls), 2)

        # 2) 非选择队友页在标题检查后立刻短路（仅 1 次 OCR）
        eng2 = _ScriptedOcrEngine([
            {"ok": True, "text": "选择笔记", "lines": ["选择笔记"]},
            {"ok": True, "text": "指导 SSR野上", "lines": ["指导", "SSR野上"]},
        ])
        res2 = fvp.parse_teammate_main_char_frame(img, ocr_engine=eng2)
        self.assertFalse(res2["ok"])
        self.assertEqual(len(eng2.calls), 1)

        # 3) 倾斜名牌首次组合 ROI 只读出「指导」，自动走 -8° 纠偏重试命中
        eng3 = _ScriptedOcrEngine([
            {"ok": True, "text": "选择队友", "lines": ["选择队友"]},
            {"ok": True, "text": "指导", "lines": ["指导"]},
            {"ok": True, "text": "SSR希雅 中锋", "lines": ["SSR希雅", "中锋"]},
        ])
        res3 = fvp.parse_teammate_main_char_frame(img, ocr_engine=eng3)
        self.assertTrue(res3["ok"])
        self.assertEqual(res3["char_id"], 1046)
        self.assertEqual(res3["pass"], "deskew_retry")
        self.assertEqual(len(eng3.calls), 3)

        # 4) 超宽屏 (2560x1080) 归一化与裁剪不越界
        wide_img = Image.new("RGB", (2560, 1080), (180, 225, 245))
        eng4 = _ScriptedOcrEngine([
            {"ok": True, "text": "选择队友", "lines": ["选择队友"]},
            {"ok": True, "text": "指导 SSR望月 控卫", "lines": ["指导", "SSR望月", "控卫"]},
        ])
        res4 = fvp.parse_teammate_main_char_frame(wide_img, ocr_engine=eng4)
        self.assertTrue(res4["ok"])
        self.assertEqual(res4["char_id"], 1012)

    def test_apply_visual_pre_edu_char_guards(self) -> None:
        st = esm.make_initial_state()
        st["active_ui_views"] = {
            "ui.view.education.formation.ui_education_formation_main_player_panel_v2",
            "ui.view.education.formation.ui_education_formation_teammate_panel_v2",
        }
        st["pre_edu_char_id"] = 1046
        st["pre_edu_teammate_seq"] = 1

        # 错误 seq 拒绝覆盖
        self.assertFalse(fvp.apply_visual_pre_edu_char_to_state(st, 1037, expected_teammate_seq=2))
        self.assertEqual(st["pre_edu_char_id"], 1046)

        # 正确 seq 纠偏 1046 -> 1037
        self.assertTrue(
            fvp.apply_visual_pre_edu_char_to_state(
                st,
                1037,
                expected_teammate_seq=1,
                parsed={"char_name": "野上", "match_method": "exact", "elapsed_ms": 42.0},
            )
        )
        self.assertEqual(st["pre_edu_char_id"], 1037)

        # 相同 char_id 不重复触发重绘
        self.assertFalse(fvp.apply_visual_pre_edu_char_to_state(st, 1037, expected_teammate_seq=1))

        # 离开选择队友（进入选笔记）后拒绝延迟回调回写
        st["active_ui_views"].add("ui.view.education.formation.formation_train_note_select_view")
        self.assertFalse(fvp.apply_visual_pre_edu_char_to_state(st, 1007, expected_teammate_seq=1))
        self.assertEqual(st["pre_edu_char_id"], 1037)

    def test_controller_dedup_retry_and_cancel(self) -> None:
        img = Image.new("RGB", (1280, 720), (180, 225, 245))
        cap_calls = 0

        def _flaky_capture():
            nonlocal cap_calls
            cap_calls += 1
            if cap_calls == 1:
                return None  # 第 1 次模拟淡入未就绪
            return img

        eng = _ScriptedOcrEngine([
            {"ok": True, "text": "选择队友", "lines": ["选择队友"]},
            {"ok": True, "text": "指导 SSR野上 大前", "lines": ["指导", "SSR野上", "大前"]},
        ])
        done = threading.Event()
        got: list[tuple[int, int]] = []

        ctrl = fvp.FormationMainCharAutoCaptureController(
            on_resolved=lambda seq, cid, _p: (got.append((seq, cid)), done.set()),
            is_still_pending=lambda seq: seq == 1,
            capture_fn=_flaky_capture,
            ocr_engine=eng,
            initial_delay_sec=0.0,
            retry_delay_sec=0.01,
            max_attempts=3,
        )
        try:
            self.assertTrue(ctrl.trigger_for_teammate_panel(1))
            # 同 seq 去重
            self.assertFalse(ctrl.trigger_for_teammate_panel(1))
            self.assertTrue(done.wait(timeout=2.0))
            self.assertEqual(got, [(1, 1037)])
            self.assertEqual(cap_calls, 2)
        finally:
            ctrl.close()

    def test_win_launcher_sync_and_resolved_hook(self) -> None:
        import win_launcher

        app = object.__new__(win_launcher.LQSNCoachDesktopApp)
        app._closing = False
        app._formation_main_char_auto_capture = MagicMock()
        app.mirror = MagicMock()
        app.mirror.state = esm.make_initial_state()
        app.mirror.state["active_ui_views"] = {
            "ui.view.education.formation.ui_education_formation_main_player_panel_v2",
            "ui.view.education.formation.ui_education_formation_teammate_panel_v2",
        }
        app.mirror.state["pre_edu_char_id"] = 1046
        app.mirror.state["pre_edu_teammate_seq"] = 1
        app._render_current_state = MagicMock()

        # 在选择队友顶层页 -> 触发一次 seq=1
        app._sync_formation_main_char_auto_capture(app.mirror.state, "initactor")
        app._formation_main_char_auto_capture.trigger_for_teammate_panel.assert_called_once_with(1)

        # 回调命中 1037 -> 回写状态 + 更新 mirror 主角指针 + 强制重绘 HUD
        app._on_formation_main_char_ocr_resolved(
            1, 1037, {"ok": True, "char_id": 1037, "char_name": "野上", "match_method": "exact"}
        )
        self.assertEqual(app.mirror.state["pre_edu_char_id"], 1037)
        app.mirror._set_cur_main_actor_id.assert_called_once_with(1037)
        app._render_current_state.assert_called_once_with(force=True)

        # 切到选笔记页 -> 立刻取消挂起校验
        app.mirror.state["active_ui_views"].add(
            "ui.view.education.formation.formation_train_note_select_view"
        )
        app._sync_formation_main_char_auto_capture(app.mirror.state, "initactor")
        app._formation_main_char_auto_capture.cancel_pending.assert_called_once()

    def test_controller_graceful_degradation_on_capture_error(self) -> None:
        def _boom():
            raise RuntimeError("window closed")

        called: list[tuple] = []
        ctrl = fvp.FormationMainCharAutoCaptureController(
            on_resolved=lambda seq, cid, p: called.append((seq, cid, p)),
            is_still_pending=lambda _seq: True,
            capture_fn=_boom,
            initial_delay_sec=0.0,
            retry_delay_sec=0.0,
            max_attempts=2,
        )
        try:
            self.assertTrue(ctrl.trigger_for_teammate_panel(3))
            # 等待后台线程跑完 2 次并静默降级
            for _ in range(50):
                diag = ctrl.get_last_diagnostic()
                if diag and diag.get("attempt") == 2:
                    break
                threading.Event().wait(0.01)
            diag = ctrl.get_last_diagnostic()
            self.assertIsNotNone(diag)
            self.assertFalse(diag["ok"])
            self.assertIn("capture_error:RuntimeError", diag["reason"])
            self.assertEqual(called, [])
        finally:
            ctrl.close()


if __name__ == "__main__":
    unittest.main()
