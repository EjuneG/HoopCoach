#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
test_feedback_v2.py — 玩家反馈体系 v2（Track B：核心脱敏采集增强 + 递战术纸条桌面弹窗）回归单测
"""

from __future__ import annotations

import base64
import gc
import io
import json
import os
import sys
import tempfile
import unittest
import zipfile
from unittest import mock

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(ROOT_DIR, "src")
TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
for _p in (SRC_DIR, TESTS_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from helpers import FakeUrlopenResponse, ensure_offscreen_tk_display
import issue_reporter as ir
import platform_compat as pc

try:
    from PIL import Image
except Exception:
    Image = None


def _can_create_tk() -> bool:
    if ir.tk is None:
        return False
    ensure_offscreen_tk_display()
    try:
        r = ir.tk.Tk()
        r.withdraw()
        r.destroy()
        return True
    except Exception:
        return False


class TestFeedbackV2ContractsAndCore(unittest.TestCase):
    def test_categories_and_app_meta_discord_url(self) -> None:
        # 1. ISSUE_CATEGORIES 保留 4 元组兼容结构，涵盖全部 7 项 key
        keys = [row[0] for row in ir.ISSUE_CATEGORIES]
        for row in ir.ISSUE_CATEGORIES:
            self.assertEqual(len(row), 4)
        for req_k in ("new_season", "badge_offset", "advice", "recognition", "feature", "bug", "crash"):
            self.assertIn(req_k, keys)

        # 2. MANUAL_FEEDBACK_CATEGORIES 为 5 项且字段齐备
        self.assertEqual(len(ir.MANUAL_FEEDBACK_CATEGORIES), 5)
        self.assertEqual(
            [c["key"] for c in ir.MANUAL_FEEDBACK_CATEGORIES],
            ["new_season", "badge_offset", "advice", "recognition", "feature"],
        )
        for item in ir.MANUAL_FEEDBACK_CATEGORIES:
            for field in ("key", "label", "prefix", "gh_labels", "placeholder", "mascot_quip"):
                self.assertIn(field, item)
                self.assertTrue(item[field], f"{item['key']} 缺少 {field}")
            self.assertIsInstance(item["gh_labels"], list)
            self.assertIn("from-app", item["gh_labels"])

        # 3. app_meta.json 正确读取 discord_url，缺失时回落默认常量
        self.assertEqual(ir.DISCORD_INVITE_URL_DEFAULT, "https://discord.gg/h7N4PQKfF8")
        meta = ir.load_app_meta()
        self.assertEqual(meta["discord_url"], "https://discord.gg/h7N4PQKfF8")

        with tempfile.TemporaryDirectory() as tmp:
            fake_meta = os.path.join(tmp, "app_meta.json")
            with open(fake_meta, "w", encoding="utf-8") as f:
                json.dump({"app_name": "HoopCoach", "version": "v0.99.0"}, f)
            with mock.patch.object(ir, "APP_META_FILE", fake_meta):
                m2 = ir.load_app_meta()
                self.assertEqual(m2["discord_url"], ir.DISCORD_INVITE_URL_DEFAULT)

    def test_derive_title_from_description(self) -> None:
        # 普通首行清洗
        self.assertEqual(
            ir.derive_title_from_description("  \n- 雪原营地升到 3 级后角标没刷新！\n第二行补充", "new_season"),
            "雪原营地升到 3 级后角标没刷新",
        )
        # 超长文本优先截首句或带省略号且不超 max_len
        long_desc = "雪原模式第18回合进入温泉事件后角标没有消失！后面还有很长一段关于体温和体力的详细复现过程记录。"
        t1 = ir.derive_title_from_description(long_desc, "new_season", max_len=24)
        self.assertLessEqual(len(t1), 24)
        self.assertIn("雪原模式", t1)

        very_long_one_clause = "一二三四五六七八九十" * 6
        t2 = ir.derive_title_from_description(very_long_one_clause, "bug", max_len=20)
        self.assertLessEqual(len(t2), 20)
        self.assertTrue(t2.endswith("…"))

        # 空内容按分类兜底
        self.assertEqual(ir.derive_title_from_description("   \n...  ", "new_season"), "新剧本适配问题")
        self.assertEqual(ir.derive_title_from_description("", "badge_offset"), "角标显示或位置异常")

        # 脱敏不漏用户名
        t_safe = ir.derive_title_from_description(r"读取 C:\Users\AlicePlayer\Logs 失败", "bug")
        self.assertNotIn("AlicePlayer", t_safe)
        self.assertIn("<USER>", t_safe)

    def test_blizzard_state_snapshot_compact_log_and_last_view_mode(self) -> None:
        # 1. 雪原新赛季状态快照
        blizz_state = {
            "chapter_cfg_id": 7,
            "round": 11,
            "exp_round": 18,
            "round_type": 1,
            "ps": 82,
            "gold": 190,
            "temperature": -33,
            "temperature_tier": "extreme_cold",
            "witch_burst": True,
            "building_total_level": 7,
            "building_levels": {5: 3, 6: 2, 7: 2},
            "building_materials": {21: 45, 22: 20, 23: 30},
            "has_lamp": True,
            "lamp_trammel": 65,
            "lamp_fired_events": {11010001, 11010002},
            "blizzard_data": {"auto_select": False, "option_list": [{"id": 1}, {"id": 2}, {"id": 3}]},
        }
        snap = ir.build_state_snapshot(blizz_state)
        self.assertEqual(snap["chapter_cfg_id"], 7)
        self.assertEqual(snap["building_total_level"], 7)
        self.assertEqual(snap["building_levels"], {"5": 3, "6": 2, "7": 2})
        self.assertEqual(snap["building_materials"], {"21": 45, "22": 20, "23": 30})
        self.assertTrue(snap["has_lamp"])
        self.assertEqual(snap["lamp_trammel"], 65)
        self.assertEqual(snap["lamp_fired_events"], [11010001, 11010002])
        self.assertEqual(snap["blizzard_option_count"], 3)
        self.assertEqual(snap["temperature"], -33)
        self.assertTrue(snap["witch_burst"])

        # 2. 老剧本最小字典零破坏
        old_snap = ir.build_state_snapshot({"round": 4, "fired_70": True})
        self.assertEqual(old_snap["round"], 4)
        self.assertTrue(old_snap["fired_70"])
        self.assertEqual(old_snap["chapter_cfg_id"], 5)
        self.assertFalse(old_snap["has_lamp"])
        self.assertEqual(old_snap["blizzard_option_count"], 0)

        # 3. 雪原精简日志关键词完整保留
        with tempfile.TemporaryDirectory() as tmp:
            log_fp = os.path.join(tmp, "blizzard_run.txt")
            with open(log_fp, "w", encoding="utf-8") as f:
                f.write(
                    "UnityEngine.Debug:Log()\n"
                    "request_call:    education.cs_start_education    {chapter_cfg_id = 7}\n"
                    "request_call:    cs_heartbeat    {}\n"
                    "dispatch:    education.sc_upgrade_building    {building_id = 5, building_level = 3}\n"
                    "dispatch:    education.sc_refresh_witch_burst    {is_burst = true}\n"
                    "building_cfg_id = 5, building_consume = {key = 23, value = 20}\n"
                    "weekdays_activity_material_list = {21, 22}\n"
                    "[UIManager]OpenUIView edu_chapter_blizzard_basecamp_view\n"
                    "blizzard_data = {auto_select = false}\n"
                )
            compact = ir.extract_compact_run_log(log_fp, max_chars=8000)
            for kw in (
                "chapter_cfg_id = 7",
                "sc_upgrade_building",
                "sc_refresh_witch_burst",
                "building_cfg_id = 5",
                "building_consume",
                "weekdays_activity_material_list",
                "edu_chapter_blizzard_basecamp_view",
                "blizzard_data",
            ):
                self.assertIn(kw, compact)
            self.assertNotIn("UnityEngine.Debug", compact)
            self.assertNotIn("cs_heartbeat", compact)

        # 4. collect_diagnostic_info + _format_env_lines 支持 hidden (切窗前: <mode>)
        diag_hidden = ir.collect_diagnostic_info({
            "active_view_mode": "hidden",
            "last_active_view_mode": "ycjm02",
            "round": 12,
            "exp_round": 20,
        })
        self.assertEqual(diag_hidden["last_active_view_mode"], "ycjm02")
        env_md = ir._format_env_lines(diag_hidden)
        self.assertIn("hidden (切窗前: ycjm02)", env_md)

        diag_active = ir.collect_diagnostic_info({
            "active_view_mode": "ycjm01",
            "last_active_view_mode": "ycjm02",
        })
        env_md_active = ir._format_env_lines(diag_active)
        self.assertIn("`ycjm01`", env_md_active)
        self.assertNotIn("切窗前", env_md_active)

    def test_encode_screenshot_ladder_and_clipboard_grab(self) -> None:
        if Image is None:
            self.skipTest("当前环境缺少 Pillow")

        # 1. 高分辨率纯随机噪点 RGBA 图像必须收敛至 <= 180 KB 且宽 <= 1024
        noise_bytes = os.urandom(1920 * 1080 * 4)
        noisy_img = Image.frombytes("RGBA", (1920, 1080), noise_bytes)
        b64_str, mime, jpeg_bytes = ir.encode_screenshot_for_upload(noisy_img, max_width=1024, max_bytes=180_000)
        self.assertEqual(mime, "image/jpeg")
        self.assertTrue(b64_str)
        self.assertFalse(b64_str.startswith("data:"))
        self.assertLessEqual(len(jpeg_bytes), 180_000)
        self.assertTrue(jpeg_bytes.startswith(b"\xff\xd8\xff"))
        self.assertEqual(base64.b64decode(b64_str), jpeg_bytes)
        with Image.open(io.BytesIO(jpeg_bytes)) as decoded:
            self.assertLessEqual(decoded.width, 1024)
            self.assertEqual(decoded.mode, "RGB")

        # 2. 兼容 PNG bytes 输入与极紧上限（<= 24 KB）
        buf = io.BytesIO()
        Image.new("RGBA", (1280, 720), (30, 90, 210, 180)).save(buf, format="PNG")
        b64_2, mime_2, jpg_2 = ir.encode_screenshot_for_upload(buf.getvalue(), max_width=800, max_bytes=24_000)
        self.assertEqual(mime_2, "image/jpeg")
        self.assertTrue(b64_2)
        self.assertLessEqual(len(jpg_2), 24_000)

        # 3. 非法输入安全返回空三元组
        self.assertEqual(ir.encode_screenshot_for_upload(b"not-an-image"), ("", "", b""))
        self.assertEqual(ir.encode_screenshot_for_upload(None), ("", "", b""))

        # 4. grab_clipboard_image 兼容 PIL.Image 与文件路径列表，非图片静默返回 b""
        from PIL import ImageGrab

        sample_im = Image.new("RGB", (64, 48), (255, 100, 40))
        with mock.patch.object(ImageGrab, "grabclipboard", return_value=sample_im):
            raw_clip = ir.grab_clipboard_image()
            self.assertTrue(raw_clip.startswith(b"\x89PNG"))

        with tempfile.TemporaryDirectory() as tmp:
            img_fp = os.path.join(tmp, "shot.png")
            sample_im.save(img_fp, format="PNG")
            with mock.patch.object(ImageGrab, "grabclipboard", return_value=[img_fp]):
                raw_file_clip = ir.grab_clipboard_image()
                self.assertTrue(raw_file_clip.startswith(b"\x89PNG"))

        with mock.patch.object(ImageGrab, "grabclipboard", return_value=None):
            self.assertEqual(ir.grab_clipboard_image(), b"")
        with mock.patch.object(ImageGrab, "grabclipboard", side_effect=RuntimeError("no xclip")):
            self.assertEqual(ir.grab_clipboard_image(), b"")

    def test_feedback_prefs_incremental_merge_preserves_existing_keys(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_dir = os.path.join(tmp, "config")
            os.makedirs(cfg_dir, exist_ok=True)
            prefs_path = os.path.join(cfg_dir, "launcher_ui.json")
            seed = {
                "mascot_char_id": 1022,
                "theme_mode": "dark",
                "xmas_dismissed_year": "2026",
            }
            with open(prefs_path, "w", encoding="utf-8") as f:
                json.dump(seed, f)

            p0 = ir.load_feedback_prefs(tmp)
            self.assertEqual(p0, {"feedback_reporter_note": "", "feedback_submit_count": 0})

            c1 = ir.record_feedback_submission("球馆阿星", base_dir=tmp)
            self.assertEqual(c1, 1)
            c2 = ir.record_feedback_submission("", base_dir=tmp)
            self.assertEqual(c2, 2)

            p1 = ir.load_feedback_prefs(tmp)
            self.assertEqual(p1["feedback_submit_count"], 2)
            # 空署名提交不应抹掉上次记住的昵称
            self.assertEqual(p1["feedback_reporter_note"], "球馆阿星")

            with open(prefs_path, "r", encoding="utf-8") as f:
                disk = json.load(f)
            self.assertEqual(disk["mascot_char_id"], 1022)
            self.assertEqual(disk["theme_mode"], "dark")
            self.assertEqual(disk["xmas_dismissed_year"], "2026")
            self.assertEqual(disk["feedback_submit_count"], 2)
            self.assertEqual(disk["feedback_reporter_note"], "球馆阿星")

    def test_submit_feedback_via_worker_empty_title_screenshot_and_timeout(self) -> None:
        captured: dict = {}

        def _fake_open(req, timeout=15.0, **_kw):
            captured["url"] = req.full_url
            captured["timeout"] = timeout
            captured["body"] = json.loads(req.data.decode("utf-8"))
            return FakeUrlopenResponse({
                "ok": True,
                "issue_number": 99,
                "issue_url": "https://github.com/EjuneG/HoopCoach/issues/99",
                "image_url": "https://api.614614614.xyz/api/feedback-img/abc.jpg",
            })

        # 1. 标题与正文皆空拒绝提交
        ok_empty, res_empty = ir.submit_feedback_via_worker(
            "https://api.614614614.xyz", "new_season", "", "   "
        )
        self.assertFalse(ok_empty)
        self.assertIn("error", res_empty)

        # 2. 空标题 + 非空正文 + 携带 data URL 截图 -> 自动提炼标题、剥离前缀、timeout 抬至 >= 22s
        with mock.patch.object(pc, "open_url_resilient", side_effect=_fake_open):
            ok, res = ir.submit_feedback_via_worker(
                "https://api.614614614.xyz",
                "new_season",
                "",
                "雪原营地升完级后角标还是旧的！\n第2行补充",
                {"version": "v0.28.0", "active_view_mode": "hidden", "last_active_view_mode": "ycjm01"},
                include_diag=True,
                reporter_note="阿星",
                timeout=10.0,
                screenshot_b64="data:image/jpeg;base64,AAAA",
                source="dashboard",
            )
        self.assertTrue(ok)
        self.assertEqual(res["issue_number"], 99)
        self.assertGreaterEqual(captured["timeout"], 22.0)
        self.assertEqual(captured["body"]["title"], "雪原营地升完级后角标还是旧的")
        self.assertEqual(captured["body"]["screenshot_b64"], "AAAA")
        self.assertEqual(captured["body"]["screenshot_mime"], "image/jpeg")
        self.assertEqual(captured["body"]["source"], "dashboard")
        self.assertIn("hidden (切窗前: ycjm01)", captured["body"]["env_markdown"])

    def test_feedback_super_diag_zip_compact_log_and_worker_relay(self) -> None:
        import dashboard_server as ds
        import live_coach as lc

        with tempfile.TemporaryDirectory() as tmp:
            log_fp = os.path.join(tmp, "11_27___12_30_00___log.txt")
            sample_log = (
                "UnityEngine.Logger:Log(LogType, Object)\n"
                "XLua.DelegateBridge:PCall(IntPtr, Int32, Int32, Int32)\n"
                "request_call:    education.cs_start_education    {initactor_cfg_id = 1020}\n"
                "request_call:    cs_heartbeat    {}\n"
                r"[11-27 12:31:00]:[INFO] path=C:\Users\SecretPlayer\Desktop\LQSN" + "\n"
                "[EDU_MODEL]_LoadStory:    70    器材加成-70熟练度    0\n"
                "[11-27 12:35:00]:[INFO]    [NETWORK]    dispatch:    education.sc_education_result    {\n"
                "  new_rank = 10520,\n"
                "  new_record = true\n"
                "}\n"
            )
            with open(log_fp, "w", encoding="utf-8") as f:
                f.write(sample_log)

            compact = ir.extract_compact_run_log(log_fp, max_chars=8000)
            self.assertIn("education.cs_start_education", compact)
            self.assertIn("器材加成-70熟练度", compact)
            self.assertIn("new_rank = 10520", compact)
            self.assertNotIn("UnityEngine.Logger", compact)
            self.assertNotIn("cs_heartbeat", compact)
            self.assertNotIn("SecretPlayer", compact)

            st = lc.make_initial_state()
            st["round"] = 5
            st["fired_70"] = True
            snap = ir.build_state_snapshot(st)
            self.assertEqual(snap["round"], 5)
            self.assertTrue(snap["fired_70"])

            diag = ir.collect_diagnostic_info({"active_view_mode": "ycjm01", "round": 5})
            zpath = ir.export_diagnostic_zip(
                diag,
                log_path=log_fp,
                out_dir=tmp,
                hud_config={"diegetic_mode": True},
                state_snapshot=snap,
            )
            with zipfile.ZipFile(zpath, "r") as zf:
                names = set(zf.namelist())
                self.assertIn("diagnostic_env.json", names)
                self.assertIn("state_snapshot.json", names)
                self.assertIn("edu_log_compact.txt", names)
                self.assertIn("log_tail_sanitized.txt", names)

            captured: dict = {}

            def _fake_urlopen(req, timeout=15.0):
                captured["url"] = req.full_url
                captured["headers"] = dict(req.header_items())
                captured["body"] = json.loads(req.data.decode("utf-8"))
                return FakeUrlopenResponse(
                    {"ok": True, "issue_number": 42, "issue_url": "https://github.com/EjuneG/HoopCoach/issues/42"}
                )

            with mock.patch.object(ir.urllib.request, "urlopen", side_effect=_fake_urlopen):
                ok, res = ir.submit_feedback_via_worker(
                    "https://hoopcoach.example.workers.dev",
                    "bug",
                    "测试标题",
                    "测试描述",
                    diag,
                    include_diag=True,
                    state_snapshot=snap,
                    log_path=log_fp,
                    app_key="demo-key",
                )
            self.assertTrue(ok)
            self.assertEqual(res["issue_number"], 42)
            self.assertEqual(captured["url"], "https://hoopcoach.example.workers.dev/api/feedback")
            self.assertEqual(captured["headers"].get("X-app-key"), "demo-key")
            self.assertIn("education.cs_start_education", captured["body"]["compact_log"])
            self.assertIn('"fired_70": true', captured["body"]["state_snapshot"])

            engine = ds.DashboardEngine()
            zbytes, zname = ds.build_dashboard_diagnostic_zip_bytes(engine, live_monitor=None)
            self.assertTrue(zname.startswith("hoopcoach_dashboard_diag_"))
            with zipfile.ZipFile(io.BytesIO(zbytes), "r") as zf:
                self.assertIn("diagnostic_env.json", zf.namelist())
                self.assertIn("detailed_runs_sanitized.json", zf.namelist())

    def test_feedback_dialog_high_dpi_geometry_and_bottom_pinned(self) -> None:
        """高 DPI（4K 1.5x / 1080p 1.5x / 矮屏）弹窗尺寸自适应。"""
        w4k, h4k, mw4k, mh4k = ir.compute_feedback_dialog_geometry(
            1.5, 3840, 2100, has_auto_banner=True
        )
        self.assertGreater(w4k, 700)
        self.assertGreater(h4k, 900)
        self.assertLessEqual(mw4k, w4k)
        self.assertLessEqual(mh4k, h4k)

        w1080, h1080, _, _ = ir.compute_feedback_dialog_geometry(
            1.5, 1920, 1032, has_auto_banner=True
        )
        self.assertLessEqual(w1080, 1920 - 40)
        self.assertLessEqual(h1080, 1032 - 48)

        w768, h768, mw768, mh768 = ir.compute_feedback_dialog_geometry(
            1.25, 1366, 720, has_auto_banner=True
        )
        self.assertLessEqual(h768, 720 - 48)
        self.assertLessEqual(mh768, h768)
        self.assertLessEqual(mw768, w768)

    def test_sanitize_text_redacts_custom_app_dir(self) -> None:
        """非 Users 盘自定义路径同步脱敏为 <APP_DIR>。"""
        with mock.patch.object(pc, "BASE_DIR", r"E:\dev\HoopCoach\HoopCoach"), \
             mock.patch.object(pc, "IS_WINDOWS", True):
            raw = 'File "e:\\dev\\HoopCoach\\HoopCoach\\src\\win_launcher.py", line 3126'
            cleaned = ir.sanitize_text(raw)
            self.assertNotIn("E:\\dev", cleaned)
            self.assertNotIn("e:\\dev", cleaned)
            self.assertIn("<APP_DIR>", cleaned)
            self.assertIn("win_launcher.py", cleaned)


class TestFeedbackV2DesktopDialogTk(unittest.TestCase):
    def setUp(self) -> None:
        if not _can_create_tk():
            self.skipTest("当前环境无可用 Tk / Xvfb 显示")
        self.root = ir.tk.Tk()
        self.root.withdraw()

    def tearDown(self) -> None:
        import gc

        root = getattr(self, "root", None)
        self.root = None
        if root is not None:
            try:
                root.update_idletasks()
            except Exception:
                pass
            try:
                root.destroy()
            except Exception:
                pass
        gc.collect()

    def test_layout_guard_preserved(self) -> None:
        """通过真实 Tk 布局契约确保底部操作栏在主容器先占位锚定、且在矮窗口下仍位于正文下方不被挤出。"""
        def _direct_child_of(widget, ancestor):
            cur = widget
            while cur is not None and cur.master is not None:
                if cur.master is ancestor:
                    return cur
                cur = cur.master
            return None

        dlg = ir.open_feedback_dialog(self.root, is_dark=False)
        try:
            st = dlg.feedback_state
            dlg.geometry("580x500+10000+10000")
            self.root.update()

            submit_btn = st["btn_submit"]
            footer_container = _direct_child_of(submit_btn, dlg)
            body_container = _direct_child_of(st["txt_desc"], dlg)
            self.assertIsNotNone(footer_container, "提交按钮必须挂在对话框顶层容器下")
            self.assertIsNotNone(body_container, "正文输入框必须挂在对话框顶层容器下")
            self.assertIsNot(footer_container, body_container)

            # 关键布局顺序：footer_wrap 必须先于 body_wrap pack(side="bottom")，确保矮屏下提交栏不被挤出
            self.assertEqual(footer_container.pack_info()["side"], "bottom")
            self.assertEqual(body_container.pack_info()["side"], "top")
            self.assertIn(str(body_container.pack_info()["expand"]), ("1", "True", "true"))
            slaves = list(dlg.pack_slaves())
            self.assertLess(slaves.index(footer_container), slaves.index(body_container))

            # 实际几何断言：提交按钮底部不超出对话框可视底边，且位于正文容器下方
            btn_top = submit_btn.winfo_rooty()
            btn_bottom = btn_top + submit_btn.winfo_height()
            dlg_bottom = dlg.winfo_rooty() + dlg.winfo_height()
            body_bottom = body_container.winfo_rooty() + body_container.winfo_height()
            self.assertGreaterEqual(btn_top, body_bottom - 2)
            self.assertLessEqual(btn_bottom, dlg_bottom + 2)
        finally:
            dlg.feedback_state.clear()
            dlg._feedback_img_refs.clear()
            dlg.destroy()
            gc.collect()

    def test_dialog_light_dark_chips_placeholder_screenshot_and_inpage_success(self) -> None:
        titlebar_calls: list[bool] = []

        with tempfile.TemporaryDirectory() as tmp:
            # 构造一枚真实临时看板娘 PNG 与示例截图
            mascot_fp = ""
            shot_bytes = b""
            if Image is not None:
                mascot_fp = os.path.join(tmp, "q_head_s_1001_test.png")
                Image.new("RGBA", (96, 96), (70, 140, 255, 255)).save(mascot_fp, format="PNG")
                buf = io.BytesIO()
                Image.new("RGB", (640, 360), (24, 52, 110)).save(buf, format="PNG")
                shot_bytes = buf.getvalue()

            with mock.patch.object(pc, "BASE_DIR", tmp):
                # 1. 深色模式构造 + 标题栏回调 + 初始模板标题防串题
                dlg = ir.open_feedback_dialog(
                    self.root,
                    get_context_fn=lambda: {
                        "active_view_mode": "hidden",
                        "last_active_view_mode": "ycjm02",
                        "round": 8,
                        "exp_round": 12,
                    },
                    initial_category="advice",
                    initial_title="流派策略建议：测试",
                    is_dark=True,
                    mascot_info={"char_id": 1001, "name": "小星", "image_path": mascot_fp},
                    apply_dark_titlebar_fn=lambda _w, dark: titlebar_calls.append(bool(dark)),
                )
                try:
                    self.root.update_idletasks()
                    st = dlg.feedback_state
                    self.assertTrue(st["is_dark"])
                    self.assertEqual(titlebar_calls, [True])
                    self.assertEqual(st["var_cat"].get(), "advice")
                    # 未输入真实内容时，Placeholder 绝不当作正文返回
                    self.assertEqual(st["get_description"](), "")
                    # 传入 initial_title 时标题栏默认展开
                    self.assertTrue(bool(st["ent_title"].winfo_manager()))

                    # 切换 Chip 同步刷新气泡文案，并自动清空未手动编辑过的旧模板标题防串题
                    old_quip = st["var_mascot_quip"].get()
                    st["select_category"]("new_season")
                    self.assertEqual(st["var_cat"].get(), "new_season")
                    self.assertNotEqual(st["var_mascot_quip"].get(), old_quip)
                    self.assertEqual(st["var_title"].get(), "")
                    self.assertFalse(bool(st["ent_title"].winfo_manager()))

                    # 贴图预览与 Ctrl+V 智能分流
                    if shot_bytes:
                        with mock.patch.object(ir, "grab_clipboard_image", return_value=shot_bytes):
                            res_img_paste = st["on_dialog_ctrl_v"]()
                        self.assertEqual(res_img_paste, "break")
                        self.assertTrue(st["attached_shot"]["b64"])
                        self.assertTrue(bool(st["thumb_frame"].winfo_manager()))

                        st["clear_screenshot"]()
                        self.assertEqual(st["attached_shot"]["b64"], "")
                        self.assertFalse(bool(st["thumb_frame"].winfo_manager()))

                    with mock.patch.object(ir, "grab_clipboard_image", return_value=b""):
                        self.assertIsNone(st["on_dialog_ctrl_v"]())

                    # 查看详情折叠切换
                    self.assertFalse(bool(st["detail_box"].winfo_manager()))
                    st["toggle_details"]()
                    self.assertTrue(bool(st["detail_box"].winfo_manager()))
                    st["toggle_details"]()
                    self.assertFalse(bool(st["detail_box"].winfo_manager()))

                    # 页内「传球到位」感谢卡切换（替代阻塞 askyesno）且同步更新 launcher_ui.json 计数
                    with mock.patch.object(ir.messagebox, "askyesno") as m_ask:
                        st["var_reporter_note"].set("场边测试员")
                        st["on_worker_done"](
                            True,
                            {
                                "ok": True,
                                "issue_number": 58,
                                "issue_url": "https://github.com/EjuneG/HoopCoach/issues/58",
                                "deduplicated": False,
                                "image_url": "https://api.614614614.xyz/api/feedback-img/123.jpg",
                            },
                            submitted_sig=("new_season", "t", "d", "场边测试员", 0),
                            submitted_note="场边测试员",
                            had_shot=True,
                        )
                        self.root.update_idletasks()
                        m_ask.assert_not_called()
                    self.assertFalse(bool(st["form_view"].winfo_manager()))
                    self.assertTrue(bool(st["success_view"].winfo_manager()))
                    saved_p = ir.load_feedback_prefs(tmp)
                    self.assertEqual(saved_p["feedback_submit_count"], 1)
                    self.assertEqual(saved_p["feedback_reporter_note"], "场边测试员")

                    # 点「再写一条」安全切回表单态
                    st["show_form_view"](reset_content=True)
                    self.root.update_idletasks()
                    self.assertTrue(bool(st["form_view"].winfo_manager()))
                    self.assertFalse(bool(st["success_view"].winfo_manager()))

                    # 提交失败时在状态栏 + 页内温和提供 fail_bar（绝不弹阻塞 askyesno）
                    with mock.patch.object(ir.messagebox, "askyesno") as m_ask_fail:
                        st["on_worker_done"](False, {"error": "网络超时"})
                        self.root.update_idletasks()
                        m_ask_fail.assert_not_called()
                    self.assertTrue(bool(st["fail_bar"].winfo_manager()))
                    self.assertIn("网络超时", st["var_status"].get())
                finally:
                    dlg.feedback_state.clear()
                    dlg._feedback_img_refs.clear()
                    dlg.destroy()
                    del st, dlg
                    gc.collect()

                # 2. 亮色模式 + 自动报错模式锁定 crash + 无图降级
                muted_vals: list[bool] = []
                dlg_err = ir.open_feedback_dialog(
                    self.root,
                    initial_category="bug",
                    initial_title="渲染异常",
                    initial_description="traceback details",
                    auto_error_banner="检测到运行异常，请一键上报",
                    show_mute_session_cb=lambda v: muted_vals.append(bool(v)),
                    is_dark=False,
                    mascot_info=None,
                )
                try:
                    self.root.update_idletasks()
                    st_e = dlg_err.feedback_state
                    self.assertFalse(st_e["is_dark"])
                    self.assertEqual(st_e["var_cat"].get(), "crash")
                    self.assertIn("traceback details", st_e["get_description"]())
                finally:
                    dlg_err.feedback_state.clear()
                    dlg_err._feedback_img_refs.clear()
                    dlg_err.destroy()
                    del st_e, dlg_err
                    gc.collect()

    def test_custom_more_popover_capture_no_shift_inline_alert_and_linux_zenity(self) -> None:
        """回归 #20：自绘悬浮卡点外部必关/点击项触发、穿透抓拍不挪位、截图原地提醒、Linux zenity 选图。"""
        import types

        shot_bytes = b""
        if Image is not None:
            buf = io.BytesIO()
            Image.new("RGB", (640, 360), (20, 60, 120)).save(buf, format="PNG")
            shot_bytes = buf.getvalue()

        # 1. 穿透抓拍回调：不调用 withdraw，空结果弹原地 shot_alert_frame，成功则切为预览条
        cap_result = [b""]
        dlg = ir.open_feedback_dialog(
            self.root,
            get_context_fn=lambda: {"active_view_mode": "ycjm01", "game_rect": (10, 20, 1280, 720)},
            is_dark=True,
            capture_game_screenshot_fn=lambda: cap_result[0],
        )
        try:
            self.root.update_idletasks()
            st = dlg.feedback_state

            # 按钮栏无易裂彩色 Emoji
            self.assertEqual(st["btn_capture"].cget("text"), "截取游戏画面")
            self.assertEqual(st["btn_paste"].cget("text"), "Ctrl+V 贴图")
            self.assertEqual(st["btn_pick"].cget("text"), "选图")
            self.assertNotIn("🏀", st["btn_submit"].cget("text"))

            with mock.patch.object(dlg, "withdraw") as m_wd:
                # 抓拍失败 -> 零 withdraw + 原地高亮提示条展开
                st["on_capture_game_screen"]()
                self.root.update_idletasks()
                m_wd.assert_not_called()
                self.assertTrue(bool(st["shot_alert_frame"].winfo_manager()))
                self.assertIn("未找到运行中的游戏窗口", st["var_shot_alert"].get())

                # 抓拍成功 -> 零 withdraw + 自动收起原地提示条 + 显示缩略图预览条
                if shot_bytes:
                    cap_result[0] = shot_bytes
                    st["on_capture_game_screen"]()
                    self.root.update_idletasks()
                    m_wd.assert_not_called()
                    self.assertFalse(bool(st["shot_alert_frame"].winfo_manager()))
                    self.assertTrue(bool(st["thumb_frame"].winfo_manager()))
                    st["clear_screenshot"]()

            # 剪贴板无图 -> 原地高亮提示条展开
            with mock.patch.object(ir, "grab_clipboard_image", return_value=b""):
                st["on_paste_clipboard_button"]()
                self.root.update_idletasks()
                self.assertTrue(bool(st["shot_alert_frame"].winfo_manager()))
                self.assertIn("剪贴板", st["var_shot_alert"].get())
                st["clear_shot_alert"]()

            # 2. 自绘「更多方式 ▾」悬浮卡：打开 -> 核查纯中文项 -> 点内部不提前关 -> 点外部必关 -> Esc 必关 -> 点击项触发
            st["toggle_more_popup"]()
            self.root.update_idletasks()
            pop = st["get_more_popup"]()
            self.assertIsNotNone(pop)
            self.assertIsInstance(pop, ir.tk.Toplevel)
            self.assertNotIsInstance(pop, ir.tk.Menu)
            self.assertTrue(bool(pop.overrideredirect()))
            self.assertFalse(any(isinstance(ch, ir.tk.Menu) for ch in dlg.winfo_children()))
            self.assertFalse(any(isinstance(ch, ir.tk.Menu) for ch in pop.winfo_children()))
            labels = [it["label"] for it in pop.menu_items]
            self.assertEqual(
                labels,
                ["导出本地诊断包 (.zip)", "复制群聊精简摘要", "在浏览器打开 GitHub", "去 Discord 聊两句"],
            )

            # 点悬浮卡内部控件不应被 outside-click 提前关闭
            st["on_outside_click"](types.SimpleNamespace(widget=pop.menu_items[0]["row"]))
            self.assertIsNotNone(st["get_more_popup"]())

            # 点弹窗空白/正文框等外部控件 -> 立即关闭
            st["on_outside_click"](types.SimpleNamespace(widget=st["txt_desc"]))
            self.root.update_idletasks()
            self.assertIsNone(st["get_more_popup"]())

            # 再打开 -> 按 Esc 立即关闭
            st["toggle_more_popup"]()
            self.root.update_idletasks()
            self.assertIsNotNone(st["get_more_popup"]())
            self.assertEqual(st["on_escape_dismiss_more"](), "break")
            self.assertIsNone(st["get_more_popup"]())

            # 再打开 -> 点击「去 Discord 聊两句」立即关闭并触发打开外链
            st["toggle_more_popup"]()
            self.root.update_idletasks()
            pop2 = st["get_more_popup"]()
            with mock.patch.object(ir.webbrowser, "open") as m_wb:
                pop2.menu_items[-1]["trigger"]()
                self.root.update_idletasks()
                m_wb.assert_called_once()
            self.assertIsNone(st["get_more_popup"]())
        finally:
            dlg.feedback_state.clear()
            dlg._feedback_img_refs.clear()
            dlg.destroy()
            del st, dlg
            gc.collect()

        # 3. 回退区域抓拍模式：短避让前保存 geometry，恢复后按原坐标还原防挪位
        dlg_fb = ir.open_feedback_dialog(
            self.root,
            get_context_fn=lambda: {"game_rect": (0, 0, 1280, 720)},
            is_dark=False,
            capture_game_screenshot_fn=None,
        )
        try:
            dlg_fb.geometry("580x685+123+145")
            self.root.update_idletasks()
            st_fb = dlg_fb.feedback_state
            scheduled: list = []
            geom_calls: list[str] = []
            orig_geom = dlg_fb.geometry

            def _track_geom(*args):
                if args:
                    geom_calls.append(args[0])
                return orig_geom(*args)

            with mock.patch.object(dlg_fb, "after", side_effect=lambda ms, fn: scheduled.append((ms, fn))), \
                 mock.patch.object(dlg_fb, "geometry", side_effect=_track_geom), \
                 mock.patch.object(dlg_fb, "withdraw") as m_wd2, \
                 mock.patch.object(dlg_fb, "deiconify") as m_de2, \
                 mock.patch.object(ir, "capture_window_screenshot_png", return_value=b""):
                st_fb["on_capture_game_screen"]()
                m_wd2.assert_called_once()
                cap_jobs = [fn for ms, fn in scheduled if ms == 120]
                self.assertEqual(len(cap_jobs), 1)
                cap_jobs[0]()
                m_de2.assert_called_once()
                self.assertTrue(any("+123+145" in g for g in geom_calls))
        finally:
            dlg_fb.feedback_state.clear()
            dlg_fb._feedback_img_refs.clear()
            dlg_fb.destroy()
            del st_fb, dlg_fb
            gc.collect()

        # 4. Linux 选图优先 zenity（成功 / 取消不回退 Tk），Windows 走 filedialog
        fake_ok = types.SimpleNamespace(returncode=0, stdout="/tmp/demo_shot.png\n")
        fake_cancel = types.SimpleNamespace(returncode=1, stdout="")
        with mock.patch.object(pc, "IS_WINDOWS", False), \
             mock.patch.object(ir.sys, "platform", "linux"), \
             mock.patch.object(ir.shutil, "which", side_effect=lambda n: "/usr/bin/zenity" if n == "zenity" else None), \
             mock.patch.object(ir.subprocess, "run", return_value=fake_ok) as m_run, \
             mock.patch.object(ir.filedialog, "askopenfilename") as m_tk_fd:
            picked = ir.pick_image_file_dialog(parent=self.root)
            self.assertEqual(picked, "/tmp/demo_shot.png")
            self.assertEqual(m_run.call_args.args[0][0], "/usr/bin/zenity")
            m_tk_fd.assert_not_called()

        with mock.patch.object(pc, "IS_WINDOWS", False), \
             mock.patch.object(ir.sys, "platform", "linux"), \
             mock.patch.object(ir.shutil, "which", side_effect=lambda n: "/usr/bin/zenity" if n == "zenity" else None), \
             mock.patch.object(ir.subprocess, "run", return_value=fake_cancel), \
             mock.patch.object(ir.filedialog, "askopenfilename") as m_tk_fd2:
            self.assertEqual(ir.pick_image_file_dialog(parent=self.root), "")
            m_tk_fd2.assert_not_called()

        with mock.patch.object(pc, "IS_WINDOWS", True), \
             mock.patch.object(ir.subprocess, "run") as m_run_win, \
             mock.patch.object(ir.filedialog, "askopenfilename", return_value=r"C:\shots\a.png") as m_tk_win:
            self.assertEqual(ir.pick_image_file_dialog(parent=self.root), r"C:\shots\a.png")
            m_tk_win.assert_called_once()
            m_run_win.assert_not_called()

    def test_feedback_cooldown_notice_and_sponsor_dialog_qr_fallback(self) -> None:
        # 1. 本地赞赏码探测应定位到 packaging/assets/site/wechat_reward.jpg
        qr_path = ir.resolve_sponsor_qr_path(ROOT_DIR)
        self.assertTrue(qr_path.endswith(os.path.join("assets", "site", "wechat_reward.jpg")))
        self.assertTrue(os.path.isfile(qr_path))
        ali_path = ir.resolve_alipay_qr_path(ROOT_DIR)
        self.assertTrue(ali_path.endswith(os.path.join("assets", "site", "alipay_qr.jpg")))
        self.assertTrue(os.path.isfile(ali_path))

        # 2. 手动反馈弹窗展示业余维护降温声明且感谢卡不含赞赏入口；auto_error 模式不展示降温声明
        dlg_manual = ir.open_feedback_dialog(self.root, is_dark=False)
        try:
            st = dlg_manual.feedback_state
            self.assertIsNotNone(st["lbl_maint_notice"])
            self.assertIn("业余", str(st["lbl_maint_notice"].cget("text")))
            self.assertNotIn("btn_suc_sponsor", st)
            def _walk_texts(w):
                res = []
                try:
                    t = w.cget("text")
                    if t:
                        res.append(str(t))
                except Exception:
                    pass
                for c in w.winfo_children():
                    res.extend(_walk_texts(c))
                return res
            self.assertFalse(any("咖啡" in t for t in _walk_texts(st["success_view"])))
        finally:
            dlg_manual.feedback_state.clear()
            dlg_manual._feedback_img_refs.clear()
            dlg_manual.destroy()
            gc.collect()

        dlg_err = ir.open_feedback_dialog(
            self.root,
            auto_error_banner="检测到运行异常，请一键上报",
            initial_category="crash",
            is_dark=True,
        )
        try:
            self.assertIsNone(dlg_err.feedback_state["lbl_maint_notice"])
        finally:
            dlg_err.feedback_state.clear()
            dlg_err._feedback_img_refs.clear()
            dlg_err.destroy()
            gc.collect()

        # 3. 共享赞赏弹窗：微信 + 支付宝双码（暗色）/ 单码 / 缺图优雅回退官网 #support（亮色）
        dlg_qr = ir.open_sponsor_dialog(
            self.root, is_dark=True, qr_image_path=qr_path, alipay_image_path=ali_path, grab_modal=False
        )
        try:
            sp = dlg_qr.sponsor_state
            self.assertTrue(sp["is_dark"])
            self.assertEqual(sp["qr_path"], qr_path)
            self.assertEqual(sp["alipay_path"], ali_path)
            if Image is not None:
                self.assertTrue(sp["has_qr_image"])
                self.assertEqual(sp["qr_labels"], ["微信", "支付宝"])
                self.assertIsNone(sp["btn_fallback_page"])
        finally:
            dlg_qr.sponsor_state.clear()
            dlg_qr._sponsor_img_refs.clear()
            dlg_qr.destroy()
            gc.collect()

        dlg_qr = ir.open_sponsor_dialog(self.root, is_dark=False, qr_image_path=qr_path, alipay_image_path="", grab_modal=False)
        try:
            if Image is not None:
                self.assertEqual(dlg_qr.sponsor_state["qr_labels"], ["微信"])
        finally:
            dlg_qr.sponsor_state.clear()
            dlg_qr._sponsor_img_refs.clear()
            dlg_qr.destroy()
            gc.collect()

        dlg_fb = ir.open_sponsor_dialog(self.root, is_dark=False, qr_image_path="", alipay_image_path="", grab_modal=False)
        try:
            sp_fb = dlg_fb.sponsor_state
            self.assertFalse(sp_fb["has_qr_image"])
            self.assertIsNotNone(sp_fb["btn_fallback_page"])
            self.assertEqual(sp_fb["sponsor_page_url"], ir.SPONSOR_PAGE_URL_DEFAULT)
            with mock.patch.object(ir.webbrowser, "open") as m_open:
                sp_fb["btn_fallback_page"].invoke()
                m_open.assert_called_once_with(ir.SPONSOR_PAGE_URL_DEFAULT)
        finally:
            dlg_fb.sponsor_state.clear()
            dlg_fb._sponsor_img_refs.clear()
            dlg_fb.destroy()
            gc.collect()


if __name__ == "__main__":
    unittest.main()
