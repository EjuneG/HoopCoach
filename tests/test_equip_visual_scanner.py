#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
P1-A 纯 Pillow 器材库 2 秒无感跟拍引擎专项回归测试（零私有截图依赖，公开仓/CI 可独立全绿）
"""

from __future__ import annotations

import base64
import glob
import io
import json
import os
import sys
import tempfile
import time
import unittest
from PIL import Image, ImageDraw

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(ROOT_DIR, "src")
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

import equip_visual_scanner as evs
import equipment_advisor as eq_adv
import log_mirror
import screen_capture
from _visual_test_helpers import draw_baked_digits


def _find_icon_path(cfg_id: int) -> str:
    if not os.path.isdir(evs.ICONS_DIR):
        raise unittest.SkipTest(f"缺少器材图标目录 {evs.ICONS_DIR}")
    matches = glob.glob(os.path.join(evs.ICONS_DIR, f"{cfg_id}_*.png"))
    if not matches:
        raise AssertionError(f"缺少官方图标 {cfg_id}")
    return matches[0]


def _draw_baked_digit(img: Image.Image, digit: str, x0: int, y0: int, w: int = 24, h: int = 34) -> None:
    draw_baked_digits(img, digit, x0, y0, dw=w, dh=h, gap=0, color=(32, 42, 60))


def _build_synthetic_equip_frame(
    cards: list[dict],
    *,
    detail_cfg_id: int = 35002,
    detail_breaks: int = 4,
    detail_awakes: int = 2,
) -> Image.Image:
    """
    合成一张 1920×1080 实机几何对齐的器材库画面（复用官方透明图标 PNG），
    用于在无私有截图的公开仓/CI 环境下端到端验证图标、等级、觉醒星、SR 边界与右侧详情突破识别。
    """
    img = Image.new("RGB", (1920, 1080), (132, 228, 253))
    dr = ImageDraw.Draw(img)

    row_ys = [155, 501]
    col_xs = [385, 661, 937]

    for idx, card in enumerate(cards[:6]):
        r_idx = idx // 3
        c_idx = idx % 3
        cx = col_xs[c_idx]
        y_lv = row_ys[r_idx]
        rarity = str(card.get("rarity") or "SSR").upper()
        lv = int(card.get("level") or 50)
        awake = int(card.get("awake_level") or 0)
        cid = int(card["cfg_id"])

        # 卡盒背景 + 顶栏品质色带
        banner_col = (248, 198, 45) if rarity == "SSR" else ((165, 85, 220) if rarity == "SR" else (60, 150, 235))
        dr.rectangle((cx, y_lv - 26, cx + 212, y_lv + 245), fill=(252, 232, 165) if rarity == "SSR" else (218, 195, 245))
        dr.rectangle((cx + 68, y_lv - 24, cx + 165, y_lv + 6), fill=banner_col)

        # `-LV-` 6px 暗色横条
        dr.rectangle((cx - 2, y_lv, cx + 48, y_lv + 5), fill=(35, 45, 65))

        # 粘贴官方原画布图标到实机标定框 (cx-3, y_lv+28, 200x200)
        with Image.open(_find_icon_path(cid)) as ic:
            ic_rgba = ic.convert("RGBA").resize((200, 200), Image.Resampling.BILINEAR)
            img.paste(ic_rgba, (cx - 3, y_lv + 28), ic_rgba)

        # 画 LV 两位数字（最后画防止被图标盖住）
        lv_str = str(lv)
        if len(lv_str) == 2:
            _draw_baked_digit(img, lv_str[0], cx - 2, y_lv + 17, 23, 33)
            _draw_baked_digit(img, lv_str[1], cx + 26, y_lv + 17, 23, 33)
        else:
            _draw_baked_digit(img, lv_str[0], cx + 10, y_lv + 17, 23, 33)

        # 画底边觉醒星（0~3 颗菱形金星）
        star_offsets = {0: [], 1: [107], 2: [90, 124], 3: [75, 107, 141]}[awake]
        for sdx in star_offsets:
            sx = cx + sdx
            sy = y_lv + 285
            dr.polygon([(sx, sy - 14), (sx + 10, sy), (sx, sy + 14), (sx - 10, sy)], fill=(250, 195, 45))

    # 右侧详情面板背景
    dr.rectangle((1185, 36, 1875, 1030), fill=(252, 252, 255))
    dr.rectangle((1185, 36, 1875, 255), fill=(252, 206, 85))
    with Image.open(_find_icon_path(detail_cfg_id)) as dic:
        dic_rgba = dic.convert("RGBA").resize((248, 248), Image.Resampling.BILINEAR)
        img.paste(dic_rgba, (1590, 22), dic_rgba)

    # 详情 3 颗觉醒星（点亮金 vs 未点亮灰蓝）
    for i, scx in enumerate((1233, 1278, 1323)):
        col = (255, 210, 40) if i < detail_awakes else (138, 148, 162)
        dr.polygon([(scx, 193), (scx + 12, 209), (scx, 225), (scx - 12, 209)], fill=col)

    # 详情 4 行突破圆勾
    for i, cy in enumerate((671, 735, 799, 863)):
        col = (242, 182, 32) if i < detail_breaks else (205, 212, 224)
        dr.ellipse((1224, cy - 16, 1258, cy + 16), fill=col)

    return img


class TestEquipVisualScanner(unittest.TestCase):
    def test_normalize_strips_windows_titlebar_and_ultrawide(self):
        # 1. 模拟 Windows 窗口截图（1922×1112：顶部 31px 白标题栏 + 1920×1080 画面）
        win_img = Image.new("RGB", (1922, 1112), (244, 244, 244))
        game_area = Image.new("RGB", (1920, 1080), (132, 228, 253))
        win_img.paste(game_area, (1, 31))
        norm = screen_capture.normalize_game_frame(win_img)
        self.assertEqual(norm.size, (1920, 1080))

        # 2. 模拟 21:9 带鱼屏（2560×1080 左右黑边）
        uw = Image.new("RGB", (2560, 1080), (0, 0, 0))
        uw.paste(game_area, (320, 0))
        norm_uw = screen_capture.normalize_game_frame(uw)
        self.assertEqual(norm_uw.size, (1920, 1080))

    def test_scan_synthetic_frame_all_fields_and_720p_scaling(self):
        frame = _build_synthetic_equip_frame(
            [
                {"cfg_id": 11007, "rarity": "SSR", "level": 50, "awake_level": 0},
                {"cfg_id": 32003, "rarity": "SSR", "level": 45, "awake_level": 2},
                {"cfg_id": 35002, "rarity": "SSR", "level": 50, "awake_level": 0},
                {"cfg_id": 11004, "rarity": "SSR", "level": 50, "awake_level": 3},
                {"cfg_id": 11002, "rarity": "SSR", "level": 40, "awake_level": 1},
                {"cfg_id": 21002, "rarity": "SR", "level": 30, "awake_level": 0},
            ],
            detail_cfg_id=35002,
            detail_breaks=3,
            detail_awakes=2,
        )

        # 1080p 原尺寸识别
        res = evs.scan_equipment_frame(frame)
        self.assertTrue(res["valid"])
        self.assertTrue(res["reached_sr_boundary"])
        by_cid = {c["cfg_id"]: c for c in res["grid_cards"]}
        self.assertEqual(set(by_cid.keys()), {11007, 32003, 35002, 11004, 11002, 21002})
        self.assertEqual((by_cid[11007]["level"], by_cid[11007]["awake_level"]), (50, 0))
        self.assertEqual((by_cid[32003]["level"], by_cid[32003]["awake_level"]), (45, 2))
        self.assertEqual((by_cid[11004]["level"], by_cid[11004]["awake_level"]), (50, 3))
        self.assertEqual((by_cid[11002]["level"], by_cid[11002]["awake_level"]), (40, 1))
        self.assertEqual(res["detail_card"]["cfg_id"], 35002)
        self.assertEqual(res["detail_card"]["break_level"], 3)
        self.assertEqual(res["detail_card"]["awake_level"], 2)

        # 720p 缩放分辨率自适应识别
        frame_720 = frame.resize((1280, 720), Image.Resampling.BILINEAR)
        res_720 = evs.scan_equipment_frame(frame_720)
        self.assertTrue(res_720["valid"])
        self.assertTrue(res_720["reached_sr_boundary"])
        by_cid_720 = {c["cfg_id"]: c for c in res_720["grid_cards"]}
        self.assertEqual(set(by_cid_720.keys()), {11007, 32003, 35002, 11004, 11002, 21002})
        self.assertEqual(by_cid_720[11004]["awake_level"], 3)
        self.assertEqual(res_720["detail_card"]["break_level"], 3)

    def test_session_incremental_vs_authoritative_sweep_merge(self):
        with tempfile.TemporaryDirectory() as tmp:
            pool_file = os.path.join(tmp, "equip_pool.json")
            # 预先写入带脏标与一张旧幽灵 SSR (15004) + 一张有真实 card_id 的 35002
            init_pool = {
                "schema_version": eq_adv.EQUIP_POOL_SCHEMA_VERSION,
                "owned_cards": {
                    "35002": {
                        "card_id": 884557105414621,
                        "cfg_id": 35002,
                        "name": "伊澄11号球衣",
                        "level": 50,
                        "break_level": 4,
                        "awake_level": 0,
                    },
                    "15004": {
                        "card_id": 111222333,
                        "cfg_id": 15004,
                        "name": "“进攻之路”录音带",
                        "level": 40,
                        "break_level": 2,
                        "awake_level": 0,
                    },
                },
                "borrowed_cards": {},
                "dirty_events": [
                    {"event": "gacha_result_view_supactor", "label": "抽取器材", "mtime": 1000.0, "log": "a.txt"}
                ],
                "last_authoritative_sweep_mtime": 0.0,
            }
            with open(pool_file, "w", encoding="utf-8") as f:
                json.dump(init_pool, f, ensure_ascii=False)

            # 1) 非完整核销（只有 6 张 SSR、未触及 SR 边界）：增量加入新卡，绝不误删 15004
            f_partial = _build_synthetic_equip_frame(
                [
                    {"cfg_id": 11007, "rarity": "SSR", "level": 50, "awake_level": 0},
                    {"cfg_id": 32003, "rarity": "SSR", "level": 45, "awake_level": 1},
                    {"cfg_id": 35002, "rarity": "SSR", "level": 50, "awake_level": 0},
                    {"cfg_id": 11004, "rarity": "SSR", "level": 50, "awake_level": 3},
                    {"cfg_id": 11002, "rarity": "SSR", "level": 40, "awake_level": 1},
                    {"cfg_id": 12006, "rarity": "SSR", "level": 45, "awake_level": 0},
                ],
                detail_cfg_id=35002,
                detail_breaks=4,
                detail_awakes=1,
            )
            sess1 = evs.EquipVisualScanSession()
            sess1.feed_image(f_partial)
            self.assertFalse(sess1.is_authoritative_sweep)
            m1 = sess1.commit_to_pool(pool_file=pool_file)
            self.assertTrue(m1["ok"])
            self.assertFalse(m1["authoritative_sweep"])
            self.assertEqual(m1["removed"], [])
            with open(pool_file, encoding="utf-8") as f:
                d1 = json.load(f)
            # 保留旧卡 15004 + 保留 35002 真实 card_id 且升级了详情觉醒到 1
            self.assertIn("15004", d1["owned_cards"])
            self.assertIn("11004", d1["owned_cards"])
            self.assertEqual(d1["owned_cards"]["35002"]["card_id"], 884557105414621)
            self.assertEqual(d1["owned_cards"]["35002"]["awake_level"], 1)
            self.assertEqual(d1["freshness"]["state"], "dirty")

            # 2) 完整核销（遇到 SR 边界 21002）：核销未见幽灵卡 15004，新鲜度直接亮 🟢 verified
            f_full = _build_synthetic_equip_frame(
                [
                    {"cfg_id": 11007, "rarity": "SSR", "level": 50, "awake_level": 0},
                    {"cfg_id": 35002, "rarity": "SSR", "level": 50, "awake_level": 0},
                    {"cfg_id": 11004, "rarity": "SSR", "level": 50, "awake_level": 3},
                    {"cfg_id": 21002, "rarity": "SR", "level": 30, "awake_level": 0},
                ],
                detail_cfg_id=35002,
                detail_breaks=4,
                detail_awakes=1,
            )
            sess2 = evs.EquipVisualScanSession()
            sess2.feed_image(f_full)
            self.assertTrue(sess2.is_authoritative_sweep)
            m2 = sess2.commit_to_pool(pool_file=pool_file)
            self.assertTrue(m2["ok"])
            self.assertTrue(m2["authoritative_sweep"])
            self.assertIn(15004, m2["removed"])
            with open(pool_file, encoding="utf-8") as f:
                d2 = json.load(f)
            self.assertNotIn("15004", d2["owned_cards"])
            self.assertEqual(set(d2["owned_cards"].keys()), {"11007", "35002", "11004"})
            self.assertEqual(d2["freshness"]["state"], "verified")
            self.assertGreater(d2["last_authoritative_sweep_mtime"], 1000.0)

    def test_log_mirror_tracks_equipment_main_view(self):
        m = log_mirror.LiveLogMirror(log_dir=tempfile.gettempdir())
        ev_open = m._feed_line(
            "[11-29 03:42:34]:[INFO][UIManager] <color=cyan>OpenUIView</color>    51559    ui.view.card.equipment.equipment_main_view    NormalRoot\n"
        )
        self.assertTrue(m.state.get("in_equipment_view"))
        self.assertTrue(any(e.get("kind") == "view_open" and e.get("name") == "equipment_main_view" for e in ev_open))

        ev_close = m._feed_line(
            "[11-29 03:43:01]:[INFO][UIManager] <color=cyan>CloseUIView</color>    52200    ui.view.card.equipment.equipment_main_view    NormalRoot\n"
        )
        self.assertFalse(m.state.get("in_equipment_view"))
        self.assertTrue(any(e.get("kind") == "view_close" and e.get("name") == "equipment_main_view" for e in ev_close))

    def test_base64_load_and_scan_helper(self):
        frame = _build_synthetic_equip_frame(
            [
                {"cfg_id": 11004, "rarity": "SSR", "level": 50, "awake_level": 3},
                {"cfg_id": 21002, "rarity": "SR", "level": 30, "awake_level": 0},
            ],
            detail_cfg_id=11004,
            detail_breaks=4,
            detail_awakes=3,
        )
        buf = io.BytesIO()
        frame.save(buf, format="PNG")
        data_url = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
        loaded = screen_capture.load_image_from_base64(data_url)
        self.assertEqual(loaded.size, (1920, 1080))
        with tempfile.TemporaryDirectory() as tmp:
            pf = os.path.join(tmp, "pool.json")
            out = evs.scan_single_image_and_commit(loaded, commit=True, pool_file=pf)
            self.assertTrue(out["ok"])
            self.assertEqual(out["status"]["ssr_count"], 1)
            self.assertTrue(out["merge"]["authoritative_sweep"])

    def test_scan_width_matched_cropped_widescreen_2560x1372(self):
        """回归测试：2560×1372（16:9 去系统栏窗口，按宽缩放并上下居中各裁 34px）全 6 卡 + 详情 4 破 2 觉零误差。"""
        base = _build_synthetic_equip_frame(
            [
                {"cfg_id": 11002, "rarity": "SSR", "level": 50, "awake_level": 2},
                {"cfg_id": 16002, "rarity": "SSR", "level": 50, "awake_level": 3},
                {"cfg_id": 32003, "rarity": "SSR", "level": 50, "awake_level": 0},
                {"cfg_id": 35002, "rarity": "SSR", "level": 50, "awake_level": 1},
                {"cfg_id": 16004, "rarity": "SSR", "level": 50, "awake_level": 1},
                {"cfg_id": 16003, "rarity": "SSR", "level": 50, "awake_level": 1},
            ],
            detail_cfg_id=11002,
            detail_breaks=4,
            detail_awakes=2,
        )
        # 缩放到 2560×1440 后上下各裁 34px 模拟 2560×1372 无黑边窗口
        scaled = base.resize((2560, 1440), Image.Resampling.BILINEAR)
        cropped = scaled.crop((0, 34, 2560, 1406))
        self.assertEqual(cropped.size, (2560, 1372))

        res = evs.scan_equipment_frame(cropped)
        self.assertTrue(res["valid"])
        self.assertFalse(res["reached_sr_boundary"])
        by_cid = {c["cfg_id"]: c for c in res["grid_cards"]}
        self.assertEqual(set(by_cid.keys()), {11002, 16002, 32003, 35002, 16004, 16003})
        self.assertEqual((by_cid[11002]["level"], by_cid[11002]["awake_level"]), (50, 2))
        self.assertEqual((by_cid[16002]["level"], by_cid[16002]["awake_level"]), (50, 3))
        self.assertEqual((by_cid[32003]["level"], by_cid[32003]["awake_level"]), (50, 0))
        self.assertEqual((by_cid[35002]["level"], by_cid[35002]["awake_level"]), (50, 1))
        self.assertIsNotNone(res["detail_card"])
        self.assertEqual(res["detail_card"]["cfg_id"], 11002)
        self.assertEqual(res["detail_card"]["break_level"], 4)
        self.assertEqual(res["detail_card"]["awake_level"], 2)

    def test_reject_non_equipment_false_positive_frames(self):
        """回归测试：大厅/背景伪线条或品质冲突且无合法 LV 的非器材库画面绝不误判为 valid 或 SR 边界。"""
        fake = Image.new("RGB", (2560, 1372), (185, 118, 92))
        dr = ImageDraw.Draw(fake)
        # 模拟大厅球场边线制造 6px 伪暗条 + 蓝底噪点，但无任何合法等级或真实器材卡
        dr.rectangle((480, 620, 640, 626), fill=(35, 45, 65))
        dr.rectangle((560, 595, 700, 625), fill=(45, 145, 225))
        res = evs.scan_equipment_frame(fake)
        self.assertFalse(res["valid"])
        self.assertFalse(res["reached_sr_boundary"])
        self.assertEqual(res["grid_cards"], [])
        self.assertIsNone(res["detail_card"])

    def test_session_boundary_confirm_frames_debounce_and_static_confirm(self):
        """回归测试：实时跟拍双帧防抖——单张 SR 露头首帧不秒停，第二帧静止复验自动确认收尾。"""
        f_sr = _build_synthetic_equip_frame(
            [
                {"cfg_id": 11007, "rarity": "SSR", "level": 50, "awake_level": 0},
                {"cfg_id": 35002, "rarity": "SSR", "level": 50, "awake_level": 0},
                {"cfg_id": 11004, "rarity": "SSR", "level": 50, "awake_level": 3},
                {"cfg_id": 21002, "rarity": "SR", "level": 30, "awake_level": 0},
            ],
            detail_cfg_id=35002,
            detail_breaks=4,
            detail_awakes=1,
        )
        sess = evs.EquipVisualScanSession(boundary_confirm_frames=2)
        r1 = sess.feed_image(f_sr)
        self.assertTrue(r1["valid"])
        self.assertFalse(sess.reached_sr_boundary)
        # 第二帧画面完全静止时，待确认状态应自动放行复验并完成确认，不会卡死
        r2 = sess.feed_image(f_sr)
        self.assertTrue(r2["valid"])
        self.assertTrue(sess.reached_sr_boundary)
        self.assertTrue(sess.is_authoritative_sweep)

    def test_equip_watermark_and_unverified_level_does_not_lock_true_level(self):
        with tempfile.TemporaryDirectory() as tmp:
            pool_file = os.path.join(tmp, "equip_pool.json")
            ov_file = os.path.join(tmp, "equip_overrides.json")
            docs_dir = os.path.join(tmp, "Documents")
            log_dir = os.path.join(docs_dir, "Logs")
            os.makedirs(log_dir, exist_ok=True)

            old_ts = time.time() - 3600.0
            ts_prefix = time.strftime("[%m-%d %H:%M:%S]", time.localtime(old_ts))
            log_path = os.path.join(log_dir, time.strftime("%m_%d___%H_%M_%S___log.txt", time.localtime(old_ts)))
            with open(log_path, "w", encoding="utf-8") as f:
                f.write(
                    f"{ts_prefix} supactor_card_ids = {{ [1] = 10001, [2] = 10002 }}\n"
                    f"{ts_prefix} supactor_borrow_info = {{ abbr_info = {{ avatar = {{}} }}, supactor_data = {{}} }}\n"
                    f"{ts_prefix} supactor_dict = {{\n"
                    f"  [10001] = {{ awake_level = 0, break_level = 1, card_id = 10001, cfg_id = 11002, level = 30, used_status = 0 }},\n"
                    f"  [10002] = {{ awake_level = 0, break_level = 0, card_id = 10002, cfg_id = 15002, level = 20, used_status = 0 }}\n"
                    f"}}\n"
                )
            os.utime(log_path, (old_ts, old_ts))

            orig_pool, orig_ov = eq_adv.EQUIP_POOL_FILE, eq_adv.EQUIP_OVERRIDES_FILE
            try:
                eq_adv.EQUIP_POOL_FILE = pool_file
                eq_adv.EQUIP_OVERRIDES_FILE = ov_file
                eq_adv._CACHED_DATA = None
                eq_adv._CACHED_MTIMES = None

                # 1. 视觉完整核销只看到 11002（且未读出等级 level_detected=False），没看到 15002
                r_vis = eq_adv.merge_visual_equip_scan(
                    [{"cfg_id": 11002, "level": 50, "level_detected": False, "awake_level": 0, "break_level": 0}],
                    authoritative_sweep=True,
                    pool_file=pool_file,
                )
                self.assertTrue(r_vis["ok"])
                self.assertTrue(r_vis["authoritative_sweep"])

                # 2. 日志重扫：15002 早于水印绝不复活；11002 因 level_verified=False，日志真实 Lv.30 正确覆盖假 Lv.50！
                ep = eq_adv.sync_equip_pool(docs_dir=docs_dir, log_dir=log_dir, force_rescan=True)
                self.assertIn("11002", ep["owned_cards"])
                self.assertNotIn("15002", ep["owned_cards"])
                self.assertEqual(ep["owned_cards"]["11002"]["level"], 30)
                self.assertEqual(ep["owned_cards"]["11002"]["card_id"], 10001)
            finally:
                eq_adv.EQUIP_POOL_FILE = orig_pool
                eq_adv.EQUIP_OVERRIDES_FILE = orig_ov
                eq_adv._CACHED_DATA = None
                eq_adv._CACHED_MTIMES = None

    def test_issue60_detail_card_backfills_ssr_and_double_sr_keeps_two_frame_debounce(self):
        """回归测试(#60)：右侧高置信详情 SSR 顺手补录进 ssr_cards；单帧 2 张 SR 不绕过双帧防抖；底行 ry=0.564 不被误裁。"""
        self.assertGreaterEqual(evs.GRID_FULL_ROW_RY_MAX, 0.60)
        # 1) 双帧防抖：单帧 2 张 SR 首帧仍不秒停，第二帧复验后才置位 reached_sr_boundary
        f_two_sr = _build_synthetic_equip_frame(
            [
                {"cfg_id": 11007, "rarity": "SSR", "level": 50, "awake_level": 0},
                {"cfg_id": 21002, "rarity": "SR", "level": 30, "awake_level": 0},
                {"cfg_id": 22001, "rarity": "SR", "level": 30, "awake_level": 0},
            ],
            detail_cfg_id=15003,
            detail_breaks=2,
            detail_awakes=0,
        )
        sess = evs.EquipVisualScanSession(boundary_confirm_frames=2)
        r1 = sess.feed_image(f_two_sr)
        self.assertTrue(r1["valid"])
        self.assertFalse(sess.reached_sr_boundary)
        # 右侧详情面板认出的 15003 筋膜枪虽不在网格中，也应自动补录进 ssr_cards
        self.assertIn(15003, sess.ssr_cards)
        self.assertTrue(sess.ssr_cards[15003]["break_verified"])
        self.assertEqual(sess.ssr_cards[15003]["break_level"], 2)

        r2 = sess.feed_image(f_two_sr)
        self.assertTrue(r2["valid"])
        self.assertTrue(sess.reached_sr_boundary)


if __name__ == "__main__":
    unittest.main()
