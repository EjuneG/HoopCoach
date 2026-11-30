#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
test_integration_p1bc_p2.py — P1-B × P1-C × P2 集成收口与安全脱敏端到端回归测试

覆盖范围：
1. log_mirror：新增 5 个视觉只读视图状态开关（train_note_main_view_v2 / formation_train_note_select_view /
   train_note_detail_view / friend_main_view_v2 / formation_support_select_view_v2）与 cur_main_actor_id 提取；
2. P1-C 借卡大佬顺路识别：合成 formation_support_select_view_v2 帧识别官方器材图标 + OCR 纠偏/指纹退化 +
   等级/突破/觉醒，merge_visual_borrow_lenders 绝不污染 owned_cards，recommend_equipments_for_character 与
   DashboardEngine.get_planner 透传 borrow_lender / borrow_friends；
3. P1-B × P2 CRDT 联调：cloud_sync._merge_note_pool 无冲突保留 bucket_sweeps / nickname_bindings /
   soft_archived_borrowed（含恢复消解），_merge_equip_pool 合并保留 borrow_lenders；
4. Dashboard HTTP 实测：POST /api/notes/visual-scan（base64 贴图入库 + 三桶灯）、GET /api/box、
   GET /api/cloud-sync/status（零口令/零原始 UID 泄露）、POST /api/cloud-sync/config、POST /api/cloud-sync/sync-now；
5. bootstrap 热更保护 config/cloud_sync.json、issue_reporter 脱敏与诊断包零泄露、热更与公开仓白名单完整校验。
"""

from __future__ import annotations

import base64
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.request
import zipfile

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(ROOT_DIR, "src")
SCRIPTS_DIR = os.path.join(ROOT_DIR, "scripts")
for p in (SRC_DIR, SCRIPTS_DIR):
    if p not in sys.path:
        sys.path.insert(0, p)

from PIL import Image, ImageDraw  # noqa: E402

import bootstrap  # noqa: E402
import build_update_bundle  # noqa: E402
import cloud_sync  # noqa: E402
import dashboard_server  # noqa: E402
import equip_visual_scanner as evs  # noqa: E402
import equipment_advisor as ea  # noqa: E402
try:
    import export_public_repo  # noqa: E402
except ImportError:
    export_public_repo = None  # 公开仓内不含私有导出脚本
import issue_reporter as ir  # noqa: E402
import local_ocr  # noqa: E402
from log_mirror import LiveLogMirror  # noqa: E402
import note_advisor as na  # noqa: E402
import note_visual_scanner as nvs  # noqa: E402
import platform_compat as pc  # noqa: E402


def _draw_12x16_digits(img: Image.Image, text: str, x0: int, y0: int, *, fg=(30, 35, 50), scale: float = 1.6) -> None:
    px = img.load()
    w, h = img.size
    step = max(1, int(round(12 * scale)) + max(2, int(round(2.5 * scale))))
    cur_x = x0
    for ch in text:
        bm = evs._DIGIT_BITMAPS_12X16.get(ch)
        if not bm:
            cur_x += step
            continue
        for ry, row in enumerate(bm):
            for rx, bit in enumerate(row):
                if bit != "#":
                    continue
                px0 = int(round(cur_x + rx * scale))
                py0 = int(round(y0 + ry * scale))
                px1 = int(round(cur_x + (rx + 1) * scale))
                py1 = int(round(y0 + (ry + 1) * scale))
                for yy in range(max(0, py0), min(h, max(py0 + 1, py1))):
                    for xx in range(max(0, px0), min(w, max(px0 + 1, px1))):
                        px[xx, yy] = fg
        cur_x += step


def _build_synthetic_support_select_frame(entries: list[dict], width: int = 1280, height: int = 720) -> Image.Image:
    """构造 16:9 合成 formation_support_select_view_v2 借卡列表图，贴入真实官方器材图标。"""
    canvas = Image.new("RGB", (width, height), (235, 241, 250))
    draw = ImageDraw.Draw(canvas)
    matcher = evs.get_default_matcher()
    matcher.ensure_loaded()
    icon_files = {}
    for fn in os.listdir(evs.ICONS_DIR):
        if fn.endswith(".png") and "_" in fn:
            cid_s = fn.split("_", 1)[0]
            if cid_s.isdigit():
                icon_files[int(cid_s)] = os.path.join(evs.ICONS_DIR, fn)

    cw = int(round(evs.SUPPORT_SELECT_CARD_W_RX * width))
    ch = int(round(evs.SUPPORT_SELECT_CARD_H_RY * height))
    resample = getattr(getattr(Image, "Resampling", Image), "LANCZOS", 1)

    for idx, item in enumerate(entries):
        r = idx // len(evs.SUPPORT_SELECT_COL_RX)
        c = idx % len(evs.SUPPORT_SELECT_COL_RX)
        if r >= len(evs.SUPPORT_SELECT_ROW_RYS):
            break
        x0 = int(round(evs.SUPPORT_SELECT_COL_RX[c] * width))
        y0 = int(round(evs.SUPPORT_SELECT_ROW_RYS[r] * height))
        draw.rectangle([x0, y0, x0 + cw - 1, y0 + ch - 1], fill=(250, 252, 255), outline=(185, 200, 224), width=2)

        # 左侧官方器材图标
        cid = int(item["cfg_id"])
        icon_box_w = int(round(cw * 0.42))
        icon_box_h = int(round(ch * 0.66))
        side = min(icon_box_w, icon_box_h)
        ix0 = x0 + int(round(cw * 0.04))
        iy0 = y0 + int(round(ch * 0.08))
        ico_path = icon_files[cid]
        with Image.open(ico_path) as raw_ico:
            rgba = raw_ico.convert("RGBA").resize((side, side), resample)
            canvas.paste(rgba, (ix0, iy0), rgba)

        # 底部觉醒星（亮金块）
        awake = int(item.get("awake_level", 0))
        star_y0 = iy0 + side + 4
        star_y1 = min(y0 + ch - 4, star_y0 + max(8, int(ch * 0.12)))
        for s_i in range(awake):
            sx0 = ix0 + 6 + s_i * max(16, int(side * 0.28))
            sx1 = sx0 + max(8, int(side * 0.14))
            draw.rectangle([sx0, star_y0, sx1, star_y1], fill=(248, 198, 42))

        # 昵称条区域：写入唯一纹理色块供测试后端/指纹区分
        tag_col = item.get("nick_color", (40 + idx * 35, 80 + idx * 20, 140))
        nx0 = x0 + int(round(cw * 0.50))
        ny0 = y0 + int(round(ch * 0.14))
        nx1 = x0 + int(round(cw * 0.92))
        ny1 = y0 + int(round(ch * 0.36))
        draw.rectangle([nx0, ny0, nx1, ny1], fill=(242, 246, 252))
        draw.rectangle([nx0 + 6, ny0 + 6, nx0 + 28 + idx * 14, ny1 - 6], fill=tag_col)

        # 等级数字（12x16 点阵）
        lv_str = str(int(item.get("level", 50)))
        lx0 = x0 + int(round(cw * 0.54))
        ly0 = y0 + int(round(ch * 0.48))
        _draw_12x16_digits(canvas, lv_str, lx0, ly0, fg=(28, 36, 52), scale=max(1.1, ch / 120.0))

        # 右下突破金点（0~4）
        br = int(item.get("break_level", 4))
        py0 = y0 + int(round(ch * 0.78))
        py1 = y0 + int(round(ch * 0.90))
        for b_i in range(br):
            bx0 = x0 + int(round(cw * (0.50 + b_i * 0.11)))
            bx1 = bx0 + max(8, int(cw * 0.06))
            draw.rectangle([bx0, py0, bx1, py1], fill=(240, 185, 45))

    return canvas


def _build_synthetic_note_bag_b64(cards: list[dict], width: int = 1920, height: int = 1080) -> str:
    """构造 16:9 合成笔记背包截图（严格对齐 note_visual_scanner 实机坐标）并编码为 data URL base64。"""
    canvas = Image.new("RGB", (width, height), (26, 36, 56))
    head_files = {}
    for fn in os.listdir(nvs.HEADS_DIR):
        if fn.startswith("portrait_head_") and fn.endswith(".png"):
            parts = fn.split("_")
            if len(parts) >= 3 and parts[2].isdigit():
                head_files[int(parts[2])] = os.path.join(nvs.HEADS_DIR, fn)

    cw = int(round(nvs.BAG_CARD_W_RX * width))
    ch = int(round(nvs.BAG_CARD_H_RY * height))
    resample = getattr(getattr(Image, "Resampling", Image), "BILINEAR", 2)

    for idx, c in enumerate(cards):
        r = idx // len(nvs.BAG_COL_RX)
        col = idx % len(nvs.BAG_COL_RX)
        x0 = int(round(nvs.BAG_COL_RX[col] * width))
        y0 = int(round(nvs.BAG_DEFAULT_ROW_RYS[r] * height))
        card_img = Image.new("RGB", (cw, ch), (246, 248, 252))
        cdr = ImageDraw.Draw(card_img)
        border_col = (240, 62, 85) if int(c.get("rank", 7)) >= 7 else (245, 194, 42)
        cdr.rectangle([0, 0, cw - 1, ch - 1], outline=border_col, width=6)

        aid = int(c["actor_id"])
        ax0, ay0, ax1, ay1 = int(cw * 0.06), int(ch * 0.08), int(cw * 0.56), int(ch * 0.64)
        with Image.open(head_files[aid]) as raw_h:
            rgba = raw_h.convert("RGBA").resize((ax1 - ax0, ay1 - ay0), resample)
            card_img.paste(rgba, (ax0, ay0), rgba)

        # 评分数字绘制到右上区域（与 _scan_compact_note_card 对齐）
        sc_str = str(int(c["score"]))
        sx0 = int(cw * 0.57)
        sy0 = int(ch * 0.14)
        dw = max(10, min(22, int((cw * 0.36) / max(3, len(sc_str))) - 3))
        dh = max(16, int(ch * 0.20))
        cpx = card_img.load()
        cur_x = sx0
        for ch_d in sc_str:
            rows = evs._DIGIT_BITMAPS_12X16[ch_d]
            bmp = Image.new("L", (12, 16), 0)
            for ry, row in enumerate(rows):
                for rx, bit in enumerate(row):
                    if bit == "#":
                        bmp.putpixel((rx, ry), 255)
            resized = bmp.resize((dw, dh), getattr(getattr(Image, "Resampling", Image), "NEAREST", 0))
            for dy in range(dh):
                for dx in range(dw):
                    if resized.getpixel((dx, dy)) > 128:
                        tx, ty = cur_x + dx, sy0 + dy
                        if 0 <= tx < cw and 0 <= ty < ch:
                            cpx[tx, ty] = (28, 36, 52)
            cur_x += dw + 3
        canvas.paste(card_img, (x0, y0))

    buf = io.BytesIO()
    canvas.save(buf, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def _http_json(url: str, method: str = "GET", payload: dict | None = None) -> tuple[int, dict]:
    data = None
    headers = {"Accept": "application/json"}
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return int(resp.status), json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        raw = err.read().decode("utf-8", errors="replace")
        return int(err.code), json.loads(raw) if raw.strip() else {}


class TestP1BCP2Integration(unittest.TestCase):
    def test_log_mirror_tracks_new_visual_views_and_cur_main_actor_id(self) -> None:
        with tempfile.TemporaryDirectory(prefix="lqsncoach_mirror_p1bc_") as tmp_dir:
            log_file = os.path.join(tmp_dir, "11_29___21_00_00___log.txt")
            with open(log_file, "w", encoding="utf-8") as f:
                f.write("[UIManager]OpenUIView 101 ui.view.lobby_main_view\n")

            mirror = LiveLogMirror(tmp_dir, dir_scan_interval=0.0)
            self.assertTrue(mirror.attach_latest())
            self.assertIsNone(mirror.cur_main_actor_id)
            self.assertFalse(mirror.is_in_any_note_view())

            def _append(line: str) -> list[dict]:
                with open(log_file, "a", encoding="utf-8") as f:
                    f.write(line + "\n")
                return mirror.poll()

            # 1. 选人记录提取 cur_main_actor_id
            _append("request_call:    education.cs_edu_initactor_record {initactor_cfg_id = 1012}")
            self.assertEqual(mirror.cur_main_actor_id, 1012)
            self.assertEqual(mirror.state.get("cur_main_actor_id"), 1012)

            # 2. 依次验证全部 5 个新增只读视觉视图开关与事件
            view_flag_pairs = [
                ("train_note_main_view_v2", "in_note_bag_view", True),
                ("formation_train_note_select_view", "in_formation_note_select_view", True),
                ("train_note_detail_view", "in_note_detail_view", True),
                ("friend_main_view_v2", "in_friend_view", True),
                ("formation_support_select_view_v2", "in_support_select_view", False),
            ]
            for vname, flag_key, is_note_view in view_flag_pairs:
                evs_open = _append(f"[UIManager]OpenUIView 200 ui.view.{vname}")
                self.assertTrue(mirror.state.get(flag_key), f"打开 {vname} 应置 {flag_key}=True")
                self.assertIn(vname, mirror.state.get("active_visual_views") or set())
                self.assertEqual(mirror.is_in_any_note_view(), is_note_view)
                self.assertTrue(any(e.get("kind") == "view_open" and e.get("name") == vname for e in evs_open))

                evs_close = _append(f"[UIManager]CloseUIView 200 ui.view.{vname}")
                self.assertFalse(mirror.state.get(flag_key), f"关闭 {vname} 应置 {flag_key}=False")
                self.assertNotIn(vname, mirror.state.get("active_visual_views") or set())
                self.assertTrue(any(e.get("kind") == "view_close" and e.get("name") == vname for e in evs_close))

            # 3. CloseAll 清空所有视觉视图并发出关闭事件
            _append("[UIManager]OpenUIView 201 ui.view.formation_train_note_select_view")
            self.assertTrue(mirror.is_in_any_note_view())
            evs_all = _append("[UIManager]CloseAll")
            self.assertFalse(mirror.is_in_any_note_view())
            self.assertFalse(mirror.state.get("in_formation_note_select_view"))
            self.assertTrue(any(e.get("kind") == "view_close" and e.get("name") == "formation_train_note_select_view" for e in evs_all))
            mirror.close()

    def test_p1c_borrow_lender_scan_no_owned_pollution_and_advisor_passthrough(self) -> None:
        # 合成开局选器材借卡页：卡片 0 为 11004 支援口哨（OCR 返回略带错字的「北空大佬」-> 纠偏为「北空老大」）；
        # 卡片 1 为 32003 起跳之星（OCR 返回空 -> 自动退化为 v_nick_<hash> 指纹）
        frame = _build_synthetic_support_select_frame([
            {"cfg_id": 11004, "level": 50, "awake_level": 3, "break_level": 4, "nick_color": (210, 45, 45)},
            {"cfg_id": 32003, "level": 45, "awake_level": 2, "break_level": 3, "nick_color": (35, 110, 210)},
        ])

        def _fake_ocr(crop_img):
            # 根据昵称条色块区分卡片 0（偏红）与卡片 1（偏蓝，模拟 OCR 失败触发指纹退化）
            rgb = crop_img.convert("RGB")
            w, h = rgb.size
            p = rgb.load()
            red_hits = 0
            for y in range(h):
                for x in range(w):
                    r, g, b = p[x, y]
                    if r > 180 and b < 80:
                        red_hits += 1
            if red_hits > 15:
                return {"ok": True, "text": "北空老犬", "lines": ["北空老犬"], "backend": "fake"}
            return {"ok": False, "text": "", "lines": [], "backend": "fake"}

        ocr_eng = local_ocr.LocalOcrEngine(backend=_fake_ocr)
        sess = evs.SupportSelectScanSession(
            ocr_engine=ocr_eng,
            known_friends=["北空老大", "星辰大海"],
        )
        feed = sess.feed_image(frame, force=True)
        self.assertTrue(feed["valid"])
        snap = sess.status_snapshot()
        self.assertEqual(snap["lender_count"], 2)

        by_cfg = {it["cfg_id"]: it for it in snap["items"]}
        self.assertIn(11004, by_cfg)
        self.assertEqual(by_cfg[11004]["lender_name"], "北空老大")
        self.assertEqual(by_cfg[11004]["level"], 50)
        self.assertEqual(by_cfg[11004]["awake_level"], 3)
        self.assertEqual(by_cfg[11004]["break_level"], 4)

        self.assertIn(32003, by_cfg)
        self.assertTrue(local_ocr.is_nickname_fingerprint(by_cfg[32003]["lender_name"]))
        self.assertGreaterEqual(by_cfg[32003]["break_level"], 3)

        # 写入临时 equip_pool.json：断言严禁污染 owned_cards，同时配装推荐自动透传 borrow_lender / borrow_friends
        with tempfile.TemporaryDirectory(prefix="lqsncoach_p1c_pool_") as tmp_dir:
            pool_file = os.path.join(tmp_dir, "equip_pool.json")
            orig_owned = {
                "16002": {
                    "card_id": 99001,
                    "cfg_id": 16002,
                    "name": "高级跳绳",
                    "level": 50,
                    "break_level": 4,
                    "awake_level": 1,
                }
            }
            with open(pool_file, "w", encoding="utf-8") as f:
                json.dump({"schema_version": 2, "owned_cards": orig_owned, "borrowed_cards": {}}, f, ensure_ascii=False)

            orig_ep_file = ea.EQUIP_POOL_FILE
            orig_ov_file = ea.EQUIP_OVERRIDES_FILE
            ea.EQUIP_POOL_FILE = pool_file
            ea.EQUIP_OVERRIDES_FILE = os.path.join(tmp_dir, "equip_overrides.json")
            ea.load_equip_data(force_reload=True)
            try:
                commit_res = sess.commit_to_pool(pool_file=pool_file)
                self.assertTrue(commit_res["ok"])
                self.assertEqual(commit_res["recorded"], 2)

                with open(pool_file, "r", encoding="utf-8") as f:
                    saved_pool = json.load(f)
                # 硬红线：owned_cards 绝不能被任何借用卡污染！
                self.assertEqual(set(saved_pool["owned_cards"].keys()), {"16002"})
                self.assertNotIn("11004", saved_pool["owned_cards"])
                self.assertNotIn("32003", saved_pool["owned_cards"])
                self.assertIn("11004", saved_pool["borrow_lenders"])
                self.assertEqual(saved_pool["borrow_lenders"]["11004"][0]["lender_name"], "北空老大")

                # 配装推荐透传借卡大佬昵称
                rec = ea.recommend_equipments_for_character(1012, force_reload=True)
                whistle_item = next(
                    (x for x in rec["owned_loadout"] if int(x["equip"]["id"]) == 11004),
                    None,
                )
                self.assertIsNotNone(whistle_item)
                self.assertTrue(whistle_item["is_borrow"])
                self.assertEqual(whistle_item["borrow_lender"], "北空老大")
                self.assertIn("北空老大", whistle_item["borrow_friends"])
            finally:
                ea.EQUIP_POOL_FILE = orig_ep_file
                ea.EQUIP_OVERRIDES_FILE = orig_ov_file
                ea.load_equip_data(force_reload=True)

    def test_cloud_sync_merge_preserves_p1b_three_buckets_and_p1c_lenders(self) -> None:
        local_bundle = {
            "schema_version": 1,
            "updated_at": 1700000100.0,
            "note_pool": {
                "owned_actors": [1002],
                "own_notes": {},
                "borrowed_notes": {},
                "bucket_sweeps": {
                    "own": {"mtime": 1700000090.0, "date": "2026-11-29", "count": 12},
                    "friend": {"mtime": 1700000010.0, "date": "2026-11-28", "count": 5},
                },
                "nickname_bindings": {
                    "v_nick_1111222233334444": "大佬甲",
                },
                "soft_archived_borrowed": {
                    "9001": {
                        "archived_at": 1700000050.0,
                        "archived_date": "2026-11-28",
                        "reason": "missed_2_sweep_days:friend",
                        "note": {"note_id": 9001, "actor_id": 1002, "score": 590, "friend": "大佬甲"},
                    },
                    "9002": {
                        "archived_at": 1700000060.0,
                        "archived_date": "2026-11-28",
                        "reason": "missed_2_sweep_days:guild",
                        "note": {"note_id": 9002, "actor_id": 1012, "score": 560, "friend": "协会乙"},
                    },
                },
            },
            "equip_pool": {
                "schema_version": 2,
                "owned_cards": {},
                "borrowed_cards": {},
                "borrow_lenders": {
                    "11004": [
                        {"cfg_id": 11004, "lender_name": "大佬甲", "level": 50, "break_level": 4, "awake_level": 3, "seen_at": 1700000080.0}
                    ]
                },
            },
        }
        remote_bundle = {
            "schema_version": 1,
            "updated_at": 1700000200.0,
            "note_pool": {
                "owned_actors": [1012],
                "own_notes": {},
                "borrowed_notes": {
                    # 远端重新见到 9001，合并后应自动解除软归档
                    "9001": {"note_id": 9001, "actor_id": 1002, "score": 590, "friend": "大佬甲", "borrow_sources": ["friend"]},
                },
                "bucket_sweeps": {
                    "friend": {"mtime": 1700000180.0, "date": "2026-11-29", "count": 8},
                    "guild": {"mtime": 1700000190.0, "date": "2026-11-29", "count": 6},
                },
                "nickname_bindings": {
                    "v_nick_aaaa5555bbbb6666": "大佬丙",
                },
                "soft_archived_borrowed": {},
            },
            "equip_pool": {
                "schema_version": 2,
                "owned_cards": {},
                "borrowed_cards": {},
                "borrow_lenders": {
                    "11004": [
                        {"cfg_id": 11004, "lender_name": "大佬丙", "level": 50, "break_level": 4, "awake_level": 2, "seen_at": 1700000150.0}
                    ]
                },
            },
        }

        merged = cloud_sync.merge_sync_bundle(local_bundle, remote_bundle)
        m_np = merged["note_pool"]
        self.assertEqual(m_np["bucket_sweeps"]["own"]["mtime"], 1700000090.0)
        self.assertEqual(m_np["bucket_sweeps"]["friend"]["mtime"], 1700000180.0)
        self.assertEqual(m_np["bucket_sweeps"]["guild"]["mtime"], 1700000190.0)
        self.assertEqual(m_np["nickname_bindings"]["v_nick_1111222233334444"], "大佬甲")
        self.assertEqual(m_np["nickname_bindings"]["v_nick_aaaa5555bbbb6666"], "大佬丙")
        # 9001 已在远端活跃恢复，不得残留于 soft_archived_borrowed；9002 保留
        self.assertIn("9001", m_np["borrowed_notes"])
        self.assertNotIn("9001", m_np["soft_archived_borrowed"])
        self.assertIn("9002", m_np["soft_archived_borrowed"])

        # P1-C borrow_lenders 双向无冲突合并，且 owned_cards 保持纯净为空
        m_ep = merged["equip_pool"]
        self.assertEqual(m_ep["owned_cards"], {})
        lender_names = [x["lender_name"] for x in m_ep["borrow_lenders"]["11004"]]
        self.assertEqual(set(lender_names), {"大佬甲", "大佬丙"})

    def test_dashboard_endpoints_notes_visual_scan_and_cloud_sync(self) -> None:
        # 搭建本地 Mock 云同步 Worker
        worker_store: dict[str, dict] = {}

        class _MockWorkerHandler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                pass

            def do_GET(self):
                qs = urllib.request.urlparse(self.path).query
                params = dict(p.split("=", 1) for p in qs.split("&") if "=" in p)
                slot = params.get("slot", "")
                rec = worker_store.get(slot)
                if not rec:
                    self.send_response(404)
                    self.end_headers()
                    self.wfile.write(b'{"error":"not_found"}')
                    return
                body = json.dumps(rec).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)

            def do_PUT(self):
                length = int(self.headers.get("Content-Length") or "0")
                data = json.loads(self.rfile.read(length).decode("utf-8"))
                slot = data["slot_id"]
                base_v = int(data.get("base_version") or 0)
                cur = worker_store.get(slot)
                cur_v = int(cur["version"]) if cur else 0
                if cur_v != base_v:
                    self.send_response(409)
                    self.end_headers()
                    self.wfile.write(json.dumps(cur or {}).encode("utf-8"))
                    return
                new_v = cur_v + 1
                worker_store[slot] = {
                    "version": new_v,
                    "payload_b64": data["payload_b64"],
                    "updated_at": "2026-11-29T13:30:00Z",
                }
                resp = {"ok": True, "version": new_v, "size_bytes": len(data["payload_b64"]), "updated_at": "2026-11-29T13:30:00Z"}
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(resp).encode("utf-8"))

        mock_worker = ThreadingHTTPServer(("127.0.0.1", 0), _MockWorkerHandler)
        mock_port = mock_worker.server_address[1]
        threading.Thread(target=mock_worker.serve_forever, daemon=True).start()

        with tempfile.TemporaryDirectory(prefix="lqsncoach_dash_p1bc_p2_") as tmp_dir:
            docs_dir = os.path.join(tmp_dir, "Documents")
            os.makedirs(os.path.join(docs_dir, "ob_77889900"), exist_ok=True)
            os.makedirs(os.path.join(tmp_dir, "data", "runs"), exist_ok=True)
            os.makedirs(os.path.join(tmp_dir, "config"), exist_ok=True)

            orig_dash = {
                "DATA_DIR": dashboard_server.DATA_DIR,
                "RUNS_DIR": dashboard_server.RUNS_DIR,
                "ARCHIVE_DIR": dashboard_server.ARCHIVE_DIR,
                "DASHBOARD_DATA_DIR": dashboard_server.DASHBOARD_DATA_DIR,
                "DETAILED_RUNS_FILE": dashboard_server.DETAILED_RUNS_FILE,
                "NOTE_POOL_FILE": dashboard_server.NOTE_POOL_FILE,
                "EQUIP_POOL_FILE": dashboard_server.EQUIP_POOL_FILE,
                "DAILY_QUEUE_FILE": dashboard_server.DAILY_QUEUE_FILE,
                "ACCOUNT_STATE_MD": dashboard_server.ACCOUNT_STATE_MD,
            }
            orig_cs_base = cloud_sync.BASE_DIR
            orig_cs_cfg = cloud_sync.CLOUD_SYNC_CONFIG_FILE
            orig_cs_iters = cloud_sync.PBKDF2_ITERATIONS
            orig_ea_pool = ea.EQUIP_POOL_FILE
            orig_ea_ov = ea.EQUIP_OVERRIDES_FILE
            orig_na_pool = na.NOTE_POOL_CACHE_FILE

            dashboard_server.DATA_DIR = os.path.join(tmp_dir, "data")
            dashboard_server.RUNS_DIR = os.path.join(tmp_dir, "data", "runs")
            dashboard_server.ARCHIVE_DIR = os.path.join(tmp_dir, "data", "runs", "archive")
            dashboard_server.DASHBOARD_DATA_DIR = os.path.join(tmp_dir, "dashboard_data")
            dashboard_server.DETAILED_RUNS_FILE = os.path.join(tmp_dir, "data", "runs", "detailed_runs.json")
            dashboard_server.NOTE_POOL_FILE = os.path.join(tmp_dir, "data", "note_pool.json")
            dashboard_server.EQUIP_POOL_FILE = os.path.join(tmp_dir, "data", "equip_pool.json")
            dashboard_server.DAILY_QUEUE_FILE = os.path.join(tmp_dir, "data", "daily_queue.json")
            dashboard_server.ACCOUNT_STATE_MD = os.path.join(tmp_dir, "account_state.md")
            cloud_sync.BASE_DIR = tmp_dir
            cloud_sync.CLOUD_SYNC_CONFIG_FILE = os.path.join(tmp_dir, "config", "cloud_sync.json")
            cloud_sync.PBKDF2_ITERATIONS = 10_000
            ea.EQUIP_POOL_FILE = dashboard_server.EQUIP_POOL_FILE
            ea.EQUIP_OVERRIDES_FILE = os.path.join(tmp_dir, "config", "equip_overrides.json")
            na.NOTE_POOL_CACHE_FILE = dashboard_server.NOTE_POOL_FILE
            ea.load_equip_data(force_reload=True)

            dash_srv = None
            try:
                engine = dashboard_server.DashboardEngine()
                engine.set_game_dirs(docs_dir=docs_dir, log_dir=os.path.join(docs_dir, "Logs"))
                live_mon = dashboard_server.LiveMonitor(engine)
                dash_srv = ThreadingHTTPServer(("127.0.0.1", 0), dashboard_server.make_handler(engine, live_mon))
                base_url = f"http://127.0.0.1:{dash_srv.server_address[1]}"
                threading.Thread(target=dash_srv.serve_forever, daemon=True).start()

                # 1. POST /api/notes/visual-scan（单帧合成笔记背包贴图入库）
                img_b64 = _build_synthetic_note_bag_b64([
                    {"actor_id": 1002, "score": 598, "rank": 7},
                    {"actor_id": 1012, "score": 308, "rank": 5},
                ])
                code, scan_res = _http_json(
                    f"{base_url}/api/notes/visual-scan",
                    method="POST",
                    payload={"image_b64": img_b64, "view_type": "train_note_main_view_v2"},
                )
                self.assertEqual(code, 200, f"visual-scan 返回异常: {scan_res}")
                self.assertTrue(scan_res["ok"])
                self.assertEqual(scan_res["note_buckets"]["own"]["state"], "verified")
                self.assertGreaterEqual(scan_res["note_buckets"]["own"]["count"], 2)

                # 2. GET /api/box 透出三桶灯
                code_box, box_res = _http_json(f"{base_url}/api/box")
                self.assertEqual(code_box, 200)
                self.assertIn("note_buckets", box_res)
                self.assertEqual(box_res["note_buckets"]["own"]["state"], "verified")

                # 3. GET /api/cloud-sync/status 默认关闭且绝不泄原始 UID
                code_st, st0 = _http_json(f"{base_url}/api/cloud-sync/status")
                self.assertEqual(code_st, 200)
                self.assertFalse(st0["config"]["enabled"])
                self.assertTrue(st0["uid_detected"])
                self.assertNotIn("77889900", json.dumps(st0, ensure_ascii=False))
                self.assertNotIn("passphrase", st0["config"])

                # 4. POST /api/cloud-sync/config 生成随机口令并保存自定义 endpoint
                code_cfg, cfg_res = _http_json(
                    f"{base_url}/api/cloud-sync/config",
                    method="POST",
                    payload={
                        "enabled": True,
                        "generate_passphrase": True,
                        "save_generated": True,
                        "endpoint": f"http://127.0.0.1:{mock_port}/api/sync",
                    },
                )
                self.assertEqual(code_cfg, 200)
                self.assertTrue(cfg_res["ok"])
                gen_pass = cfg_res.get("generated_passphrase", "")
                self.assertRegex(gen_pass, r"^.+-.+-\d{4}$")

                # 5. 再次 GET /api/cloud-sync/status：绝对不可泄露明文口令！
                code_st2, st1 = _http_json(f"{base_url}/api/cloud-sync/status")
                self.assertEqual(code_st2, 200)
                self.assertTrue(st1["config"]["enabled"])
                self.assertTrue(st1["config"]["passphrase_configured"])
                self.assertNotIn(gen_pass, json.dumps(st1, ensure_ascii=False))
                self.assertNotIn("77889900", json.dumps(st1, ensure_ascii=False))

                # 6. POST /api/cloud-sync/sync-now 一键加密推送至 Mock Worker
                code_sn, sn_res = _http_json(f"{base_url}/api/cloud-sync/sync-now", method="POST", payload={})
                self.assertEqual(code_sn, 200, f"sync-now 失败: {sn_res}")
                self.assertTrue(sn_res["ok"])
                self.assertEqual(sn_res["version"], 1)
                self.assertEqual(len(worker_store), 1)
                # 云端盲存密文中不得出现明文口令或原始 UID
                cloud_dump = json.dumps(worker_store, ensure_ascii=False)
                self.assertNotIn(gen_pass, cloud_dump)
                self.assertNotIn("77889900", cloud_dump)
            finally:
                if dash_srv is not None:
                    dash_srv.shutdown()
                    dash_srv.server_close()
                mock_worker.shutdown()
                mock_worker.server_close()
                for k, v in orig_dash.items():
                    setattr(dashboard_server, k, v)
                cloud_sync.BASE_DIR = orig_cs_base
                cloud_sync.CLOUD_SYNC_CONFIG_FILE = orig_cs_cfg
                cloud_sync.PBKDF2_ITERATIONS = orig_cs_iters
                ea.EQUIP_POOL_FILE = orig_ea_pool
                ea.EQUIP_OVERRIDES_FILE = orig_ea_ov
                na.NOTE_POOL_CACHE_FILE = orig_na_pool
                ea.load_equip_data(force_reload=True)

    def test_bootstrap_protection_issue_reporter_sanitization_and_whitelists(self) -> None:
        # 1. bootstrap.PROTECTED_REL_PATHS 保护 config/cloud_sync.json
        self.assertIn("config/cloud_sync.json", bootstrap.PROTECTED_REL_PATHS)
        self.assertTrue(bootstrap.is_protected_relpath("config/cloud_sync.json"))
        self.assertTrue(bootstrap.is_protected_relpath("config\\cloud_sync.json"))

        with tempfile.TemporaryDirectory(prefix="lqsncoach_hotpatch_cs_") as tmp_dir:
            cfg_path = os.path.join(tmp_dir, "config", "cloud_sync.json")
            os.makedirs(os.path.dirname(cfg_path), exist_ok=True)
            secret_pass = "北空-绝杀-9527"
            secret_uid = "9876543210"
            with open(cfg_path, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "enabled": True,
                        "passphrase": secret_pass,
                        "account_uid_override": secret_uid,
                    },
                    f,
                    ensure_ascii=False,
                )

            # 模拟恶意/误打包的补丁尝试覆写 config/cloud_sync.json -> 必须被热更引擎跳过保护
            staging_payload = os.path.join(tmp_dir, bootstrap.STAGING_DIR_NAME, "payload")
            os.makedirs(os.path.join(staging_payload, "config"), exist_ok=True)
            with open(os.path.join(staging_payload, "config", "cloud_sync.json"), "w", encoding="utf-8") as f:
                f.write('{"enabled": false, "passphrase": ""}')
            with open(os.path.join(tmp_dir, bootstrap.STAGING_DIR_NAME, "ready.json"), "w", encoding="utf-8") as f:
                json.dump({"mode": "patch", "target_version": "v0.14.0"}, f)

            ok, _msg = bootstrap.apply_staged_patch_update(tmp_dir)
            self.assertTrue(ok)
            with open(cfg_path, "r", encoding="utf-8") as f:
                after = json.load(f)
            self.assertEqual(after["passphrase"], secret_pass)
            self.assertEqual(after["account_uid_override"], secret_uid)

            # 2. issue_reporter 脱敏与诊断 zip 绝不泄露口令与原始 UID
            orig_cfg_dir = pc.CONFIG_DIR
            orig_cs_cfg = cloud_sync.CLOUD_SYNC_CONFIG_FILE
            pc.CONFIG_DIR = os.path.join(tmp_dir, "config")
            cloud_sync.CLOUD_SYNC_CONFIG_FILE = cfg_path
            try:
                raw_text = (
                    f"读取 C:\\Game\\Documents\\ob_{secret_uid}\\log.txt 失败，"
                    f'payload={{"passphrase": "{secret_pass}", "account_uid_override": "{secret_uid}"}} '
                    f"原文泄漏测试 {secret_pass} / {secret_uid}"
                )
                clean = ir.sanitize_text(raw_text)
                self.assertNotIn(secret_pass, clean)
                self.assertNotIn(secret_uid, clean)
                self.assertIn("ob_<UID>", clean)

                diag = ir.collect_diagnostic_info({"active_view_mode": "train"})
                diag_json = json.dumps(diag, ensure_ascii=False)
                self.assertNotIn(secret_pass, diag_json)
                self.assertNotIn(secret_uid, diag_json)

                err_log = os.path.join(tmp_dir, "runtime_error.log")
                with open(err_log, "w", encoding="utf-8") as ef:
                    ef.write(raw_text + "\n")
                zip_path = ir.export_diagnostic_zip(
                    diag,
                    out_dir=tmp_dir,
                    runtime_error_path=err_log,
                )
                with zipfile.ZipFile(zip_path, "r") as zf:
                    names = zf.namelist()
                    self.assertNotIn("config/cloud_sync.json", names)
                    self.assertNotIn("cloud_sync.json", names)
                    for nm in names:
                        content = zf.read(nm).decode("utf-8", errors="ignore")
                        self.assertNotIn(secret_pass, content, f"诊断包 {nm} 泄露了漫游口令！")
                        self.assertNotIn(secret_uid, content, f"诊断包 {nm} 泄露了原始 UID！")
            finally:
                pc.CONFIG_DIR = orig_cfg_dir
                cloud_sync.CLOUD_SYNC_CONFIG_FILE = orig_cs_cfg

        # 3. 热更白名单 & 公开仓白名单/黑名单审计
        for mod in ("src/local_ocr.py", "src/note_visual_scanner.py", "src/cloud_sync.py"):
            self.assertIn(mod, build_update_bundle.PATCH_SRC_FILES)
            if export_public_repo is not None:
                self.assertIn(mod, export_public_repo.PUBLIC_SRC_FILES)
        if export_public_repo is not None:
            for tfile in (
                "tests/test_note_visual_scanner.py",
                "tests/test_cloud_sync.py",
                "tests/test_integration_p1bc_p2.py",
            ):
                self.assertIn(tfile, export_public_repo.PUBLIC_STATIC_FILES)
            self.assertIn("config/cloud_sync.json", export_public_repo.FORBIDDEN_PATHS)

    def test_dashboard_live_scan_start_status_stop_endpoints(self) -> None:
        import dashboard_server as ds
        import screen_capture as sc

        engine = ds.DashboardEngine()
        orig_cap = sc.capture_game_frame
        sc.capture_game_frame = lambda *a, **kw: None
        try:
            st0 = engine.get_equip_live_scan_status()
            self.assertTrue(st0["ok"])
            self.assertFalse(st0["active"])

            started = engine.start_equip_live_scan(interval_sec=0.2, max_duration_sec=10.0)
            self.assertTrue(started["ok"])
            self.assertTrue(started["active"])
            self.assertIn("器材库", started["phase_hint"])

            stopped = engine.stop_equip_live_scan(commit=False)
            self.assertTrue(stopped["ok"])
            self.assertFalse(stopped["active"])

            nst0 = engine.get_note_live_scan_status()
            self.assertTrue(nst0["ok"])
            self.assertFalse(nst0["active"])

            nstarted = engine.start_note_live_scan(interval_sec=0.2, max_duration_sec=10.0)
            self.assertTrue(nstarted["ok"])
            self.assertTrue(nstarted["active"])
            self.assertIn("three_lights", nstarted)

            nstopped = engine.stop_note_live_scan(commit=False)
            self.assertTrue(nstopped["ok"])
            self.assertFalse(nstopped["active"])
        finally:
            sc.capture_game_frame = orig_cap

    def test_screen_capture_win32_helpers_do_not_shadow_ctypes(self) -> None:
        """回归测试：防止函数体内局部 `import ctypes.wintypes` 遮蔽模块级 `ctypes` 导致 UnboundLocalError。"""
        import screen_capture as sc

        for fn_name in (
            "_find_windows_game_hwnd",
            "_capture_windows_hwnd_printwindow",
            "_capture_windows_hwnd_imagegrab",
        ):
            fn = getattr(sc, fn_name)
            self.assertNotIn(
                "ctypes",
                fn.__code__.co_varnames,
                f"{fn_name} 不应将 ctypes 绑定为局部变量",
            )

    def test_dashboard_clear_visual_notes_endpoint(self) -> None:
        """端到端测试：POST /api/notes/clear-visual 仅清视觉临时笔记且保留日志真值。"""
        import dashboard_server as ds
        import note_advisor as na

        with tempfile.TemporaryDirectory() as td:
            pool_file = os.path.join(td, "note_pool.json")
            with open(pool_file, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "owned_actors": [1007],
                        "own_notes": {
                            "123456": {"note_id": "123456", "actor_id": 1007, "actor_name": "闪堂", "rank": 7, "score": 617, "precision_layer": "log_gt"},
                            "v_own_err": {"note_id": "v_own_err", "actor_id": 1007, "actor_name": "闪堂", "rank": 6, "score": 310, "precision_layer": "visual_front"},
                        },
                        "borrowed_notes": {},
                        "archived_ids": [],
                    },
                    f,
                    ensure_ascii=False,
                )

            orig_pool = ds.NOTE_POOL_FILE
            orig_vcache = na.NOTE_VISUAL_CACHE_FILE
            ds.NOTE_POOL_FILE = pool_file
            na.NOTE_VISUAL_CACHE_FILE = os.path.join(td, "note_visual_cache.json")
            try:
                engine = ds.DashboardEngine()
                res = engine.clear_visual_notes(bucket="own")
                self.assertTrue(res["ok"])
                self.assertEqual(res["total_removed"], 1)
                with open(pool_file, "r", encoding="utf-8") as f:
                    after = json.load(f)
                self.assertEqual(list(after["own_notes"].keys()), ["123456"])
            finally:
                ds.NOTE_POOL_FILE = orig_pool
                na.NOTE_VISUAL_CACHE_FILE = orig_vcache


if __name__ == "__main__":
    unittest.main()
