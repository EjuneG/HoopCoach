#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
test_hud_render.py — 贴身角标 HUD 离线渲染、设计 Token 对齐与 Q 版头像懒加载/降级单测
"""

from __future__ import annotations

import copy
import os
import sys
import tempfile
import unittest

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(ROOT_DIR, "src")
TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
for _p in (SRC_DIR, TESTS_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from helpers import ensure_offscreen_tk_display  # noqa: E402
import hud_badges
import win_diegetic_hud


def _rgb_f_to_hex(rgb_f: tuple[float, float, float]) -> str:
    return "#{:02X}{:02X}{:02X}".format(
        int(round(rgb_f[0] * 255)),
        int(round(rgb_f[1] * 255)),
        int(round(rgb_f[2] * 255)),
    )


def _is_valid_hex(val: object) -> bool:
    s = str(val or "")
    return len(s) == 7 and s[0] == "#" and all(c in "0123456789ABCDEFabcdef" for c in s[1:])


def _rel_luminance(hex_color: str) -> float:
    h = hex_color.lstrip("#")
    chans = []
    for i in (0, 2, 4):
        c = int(h[i : i + 2], 16) / 255.0
        chans.append(c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4)
    return 0.2126 * chans[0] + 0.7152 * chans[1] + 0.0722 * chans[2]


def _contrast_ratio(h1: str, h2: str) -> float:
    l1, l2 = sorted((_rel_luminance(h1), _rel_luminance(h2)), reverse=True)
    return (l1 + 0.05) / (l2 + 0.05)


def _rgb_distance(h1: str, h2: str) -> float:
    a = tuple(int(h1.lstrip("#")[i : i + 2], 16) for i in (0, 2, 4))
    b = tuple(int(h2.lstrip("#")[i : i + 2], 16) for i in (0, 2, 4))
    return sum((x - y) ** 2 for x, y in zip(a, b)) ** 0.5


class TestHudDesignTokensAndSpecs(unittest.TestCase):
    def test_shared_anime_palette_tokens(self) -> None:
        # 校验核心运动色板键完整、为合法 #RRGGBB、且具备显著色差与可读对比度
        paper = _rgb_f_to_hex(hud_badges.HUD_PAPER_RGB)
        stroke = _rgb_f_to_hex(hud_badges.HUD_INK_STROKE_RGB)
        gold = _rgb_f_to_hex(hud_badges.HUD_CHAMPION_GOLD_RGB)
        ink = str(hud_badges.HUD_TEXT_INK)

        for name, val in (("paper", paper), ("stroke", stroke), ("gold", gold), ("ink", ink)):
            self.assertTrue(_is_valid_hex(val), f"{name} 色值非法: {val}")
        self.assertGreater(_rel_luminance(paper), 0.85, "纸面底色应保持高亮")
        self.assertLess(_rel_luminance(stroke), 0.08, "描边色应保持深色")
        self.assertGreater(_contrast_ratio(paper, ink), 7.0, "纸面与正文文字对比度应 >= 7:1")
        self.assertGreater(_rgb_distance(gold, paper), 120.0, "冠军金与纸面应有明显色差")

        for key in ("best", "second", "shop", "warn"):
            self.assertIn(key, hud_badges.ACCENT_PALETTES)
            pal = hud_badges.ACCENT_PALETTES[key]
            self.assertGreaterEqual(len(pal), 5)
            self.assertTrue(_is_valid_hex(_rgb_f_to_hex(pal[0])), f"{key} 主色非法")
            self.assertTrue(_is_valid_hex(_rgb_f_to_hex(pal[1])), f"{key} 渐变辅色非法")
            self.assertTrue(_is_valid_hex(_rgb_f_to_hex(pal[2][:3])), f"{key} 描边色非法")
            self.assertTrue(_is_valid_hex(pal[4]), f"{key} 文字色非法")
            self.assertGreater(_contrast_ratio(paper, pal[4]), 7.0, f"{key} 文字在纸面上的对比度不足")

        accent_hexes = {k: _rgb_f_to_hex(hud_badges.ACCENT_PALETTES[k][0]) for k in ("best", "second", "shop", "warn")}
        # 主视觉四大语义色相互之间应有明显色差，避免玩家混淆
        self.assertGreater(_rgb_distance(accent_hexes["best"], accent_hexes["second"]), 150.0)
        self.assertGreater(_rgb_distance(accent_hexes["best"], accent_hexes["shop"]), 150.0)
        self.assertGreater(_rgb_distance(accent_hexes["second"], accent_hexes["shop"]), 120.0)
        self.assertGreater(_rgb_distance(accent_hexes["second"], accent_hexes["warn"]), 150.0)

    def test_extract_active_char_id_and_specs_carry_char_id(self) -> None:
        self.assertEqual(hud_badges.extract_active_char_id({"main_char_id": 1002}), 1002)
        self.assertEqual(hud_badges.extract_active_char_id({"pre_edu_char_id": "1046"}), 1046)
        self.assertEqual(
            hud_badges.extract_active_char_id({"main_char_id": 1007, "pre_edu_char_id": 1030}),
            1030,
        )
        self.assertIsNone(hud_badges.extract_active_char_id({"main_char_id": 0}))
        self.assertIsNone(hud_badges.extract_active_char_id(None))

        state = {
            "main_char_id": 1046,
            "round": 8,
            "exp_round": 15,
            "round_type": 1,
            "ps": 82,
            "gold": 120,
            "props": {101: 600, 102: 600, 103: 600, 104: 600, 105: 600, 106: 600},
            "prop_max": {101: 1600, 102: 1600, 103: 1600, 104: 1600, 105: 1600, 106: 1600},
        }
        scored = [
            {"idx": 1, "name": "1号·投射", "score": 165.0, "hud_tags": ["哨冲"], "cmd": {"ps": -18}},
            {"idx": 3, "name": "3号·防守", "score": 152.0, "hud_tags": [], "cmd": {"ps": -18}},
        ]
        specs, trough = hud_badges.build_badges_for_mode(
            "ycjm01",
            state,
            hud_config={"recommendations": {"train": True, "shop": False, "secondary": True}},
            last_turn_scored=scored,
        )
        self.assertGreaterEqual(len(specs), 2)
        for sp in specs:
            self.assertEqual(sp.get("char_id"), 1046)

        trough_spec = hud_badges.build_trough_spec(trough, char_id=1046, focus_badge="偏投射")
        self.assertEqual(trough_spec["char_id"], 1046)
        self.assertEqual(trough_spec["focus_badge"], "偏投射")

    def test_no_dev_jargon_in_match_or_trough_copy(self) -> None:
        forbidden = ("纯只读", "零侵入", "Pillow", "Win32", "免命令行", "➔", "▸")
        state = {
            "main_char_id": 1002,
            "round": 28,
            "exp_round": 50,
            "gold": 180,
            "store_items": [{"id": 1101, "num": 1, "price": 0}],
        }
        specs, trough = hud_badges.build_badges_for_mode(
            "match_ready",
            state,
            hud_config={"recommendations": {"train": True, "shop": True}},
        )
        combined = trough + " " + " ".join(f"{s.get('left', '')} {s.get('right', '')}" for s in specs)
        for bad in forbidden:
            self.assertNotIn(bad, combined)
        self.assertEqual(win_diegetic_hud._strip_unsupported_emoji("扫完商店 ▸ 开赛 ➔ 🎯"), "扫完商店 ▶ 开赛 → ")


@unittest.skipUnless(win_diegetic_hud.PIL_AVAILABLE, "当前环境未安装 Pillow")
class TestHudOfflineRenderingAndAvatars(unittest.TestCase):
    def setUp(self) -> None:
        win_diegetic_hud.clear_render_caches()

    def test_render_badge_rgba_all_styles_and_tail(self) -> None:
        cases = [
            {"left": "★ EV 168", "right": "投射<span size='88%' foreground='#E03A12'> · 哨冲</span>", "style": "best", "tail": True, "char_id": 1002},
            {"left": "EV 154", "right": "防守", "style": "second", "tail": True},
            {"left": "商店", "right": "0金免费领", "style": "shop", "tail": False},
            {"left": "控体", "right": "退回休息更赚", "style": "warn", "tail": True},
            {"left": "跳过", "right": "职责不符", "style": "muted", "tail": False},
            {"left": "单区高光", "right": "", "style": "best", "tail": False},
        ]
        for sp in cases:
            img = win_diegetic_hud.render_badge_rgba(sp, dpi_scale=1.0, gh=1080)
            self.assertEqual(img.mode, "RGBA")
            w, h = img.size
            self.assertGreater(w, 48)
            self.assertGreater(h, 24)
            # 左上角留白透明，中心不透明
            self.assertEqual(img.getpixel((0, 0))[3], 0)
            self.assertGreater(img.getpixel((w // 2, h // 2))[3], 230)

        # 验证相同 spec 命中内存 LRU 缓存
        im1 = win_diegetic_hud.render_badge_rgba(cases[0], dpi_scale=1.0, gh=1080)
        im2 = win_diegetic_hud.render_badge_rgba(cases[0], dpi_scale=1.0, gh=1080)
        self.assertIs(im1, im2)

        # 验证带底部尖角比无尖角略高，且尖角底部中点非透明
        no_tail = win_diegetic_hud.render_badge_rgba({"left": "★ 首选", "right": "投射", "style": "best", "tail": False})
        with_tail = win_diegetic_hud.render_badge_rgba({"left": "★ 首选", "right": "投射", "style": "best", "tail": True})
        self.assertGreater(with_tail.size[1], no_tail.size[1])
        tw, th = with_tail.size
        # 尖角尖端附近应存在实心像素
        tip_col_alphas = [with_tail.getpixel((tw // 2, y))[3] for y in range(th - 10, th)]
        self.assertGreater(max(tip_col_alphas), 180)

    def test_q_avatar_lazy_load_lru_cache_and_fallback(self) -> None:
        # 1. 仓库内置主练角色 1002（龙宫寺）与 1046（希雅）命中 data/hoopgirls/heads/q_head_s_<id>_*.png
        p1002 = hud_badges.resolve_q_avatar_path(1002)
        p1046 = hud_badges.resolve_q_avatar_path(1046)
        self.assertIsNotNone(p1002)
        self.assertIsNotNone(p1046)
        self.assertIn("q_head_s_1002", os.path.basename(p1002))
        self.assertIn("q_head_s_1046", os.path.basename(p1046))

        # 2. 未知角色 / 缺省 char_id 平滑降级到默认 1001（澪奈）
        p_def = hud_badges.resolve_q_avatar_path(None)
        p_unk = hud_badges.resolve_q_avatar_path(99999)
        self.assertIsNotNone(p_def)
        self.assertIn("1001", os.path.basename(p_def))
        self.assertEqual(p_def, p_unk)

        # 3. 懒加载 + LRU 缓存命中同一对象
        av1 = win_diegetic_hud.load_q_avatar_rgba(1002, size_px=48)
        av2 = win_diegetic_hud.load_q_avatar_rgba(1002, size_px=48)
        self.assertIsNotNone(av1)
        self.assertIs(av1, av2)
        self.assertEqual(av1.size, (48, 48))
        self.assertEqual(av1.getpixel((0, 0))[3], 0)
        self.assertGreater(av1.getpixel((24, 24))[3], 240)

        # 4. 仅存在 packaging/assets/site/q_<id>.png 时的二级回退路径
        from PIL import Image
        with tempfile.TemporaryDirectory(prefix="hoopcoach_site_q_") as tmp_dir:
            site_dir = os.path.join(tmp_dir, "packaging", "assets", "site")
            os.makedirs(site_dir, exist_ok=True)
            site_png = os.path.join(site_dir, "q_1099.png")
            Image.new("RGBA", (64, 64), (255, 81, 38, 255)).save(site_png)
            resolved = hud_badges.resolve_q_avatar_path(1099, base_dir=tmp_dir, default_char_id=None)
            self.assertEqual(resolved, site_png)
            av_site = win_diegetic_hud.load_q_avatar_rgba(1099, size_px=48, base_dir=tmp_dir, default_char_id=None)
            self.assertIsNotNone(av_site)
            self.assertEqual(av_site.size, (48, 48))

        # 5. 全目录缺失或图片损坏时平滑降级为几何星徽，绝不抛异常
        with tempfile.TemporaryDirectory(prefix="hoopcoach_empty_av_") as empty_dir:
            self.assertIsNone(hud_badges.resolve_q_avatar_path(1002, base_dir=empty_dir))
            emblem = win_diegetic_hud.load_q_avatar_rgba(1002, size_px=48, base_dir=empty_dir)
            self.assertIsNotNone(emblem)
            self.assertEqual(emblem.size, (48, 48))
            self.assertGreater(emblem.getpixel((24, 24))[3], 240)

            # 损坏 PNG 文件也不崩溃
            bad_heads = os.path.join(empty_dir, "data", "hoopgirls", "heads")
            os.makedirs(bad_heads, exist_ok=True)
            with open(os.path.join(bad_heads, "q_head_s_1002_bad.png"), "wb") as f:
                f.write(b"not-a-valid-png")
            win_diegetic_hud.clear_render_caches()
            emblem_bad = win_diegetic_hud.load_q_avatar_rgba(1002, size_px=48, base_dir=empty_dir)
            self.assertIsNotNone(emblem_bad)
            self.assertEqual(emblem_bad.size, (48, 48))

    def test_load_q_avatar_no_pillow_graceful_none(self) -> None:
        orig = win_diegetic_hud.PIL_AVAILABLE
        win_diegetic_hud.PIL_AVAILABLE = False
        try:
            self.assertIsNone(win_diegetic_hud.load_q_avatar_rgba(1002, size_px=48))
        finally:
            win_diegetic_hud.PIL_AVAILABLE = orig

    def test_render_trough_pill_rgba_with_and_without_char_id(self) -> None:
        img_ryu = win_diegetic_hud.render_trough_pill_rgba(
            "14训｜哨子 <span foreground='#1B5BFF'>68/100</span> · 下回彩圈留体",
            char_id=1002,
            focus_badge="🎯偏投射×1.15",
        )
        img_xia = win_diegetic_hud.render_trough_pill_rgba(
            "选技(外线)｜首选：精准三分 · 契合度 S+",
            is_bottom=True,
            char_id=1046,
        )
        img_def = win_diegetic_hud.render_trough_pill_rgba(
            "待命｜进入选人或育成自动贴标",
            char_id=None,
        )
        for im in (img_ryu, img_xia, img_def):
            self.assertEqual(im.mode, "RGBA")
            self.assertGreater(im.size[0], 180)
            self.assertGreaterEqual(im.size[1], 32)
            self.assertEqual(im.getpixel((0, 0))[3], 0)
            self.assertGreater(im.getpixel((im.size[0] // 2, im.size[1] // 2))[3], 230)

        # 缺失素材目录也能无错渲染带几何星徽的胶囊
        with tempfile.TemporaryDirectory(prefix="hoopcoach_trough_fallback_") as empty_dir:
            img_fb = win_diegetic_hud.render_trough_pill_rgba(
                "01训｜开局参谋就绪",
                char_id=1002,
                avatar_base_dir=empty_dir,
            )
            self.assertEqual(img_fb.mode, "RGBA")
            self.assertGreater(img_fb.size[0], 150)

    def test_render_pregame_card_rgba_variants_and_fallback(self) -> None:
        card = {
            "char_id": 1012,
            "char_name": "望月",
            "pos_code": "SF",
            "pos_cn": "小前",
            "rows": [
                {
                    "kind": "borrow",
                    "primary": True,
                    "badge_text": "借 33·优",
                    "badge_tone": "green",
                    "left_name": "百目鬼",
                    "left_score": 699,
                    "right_name": "稻叶",
                    "right_score": 624,
                    "right_is_borrow": True,
                    "borrow_source": "友",
                    "friend": "流萤宝宝",
                    "superpower": "超能力 3★+2★",
                },
                {
                    "kind": "own",
                    "primary": False,
                    "badge_text": "自 33·优",
                    "badge_tone": "soft_blue",
                    "left_name": "百目鬼",
                    "left_score": 699,
                    "right_name": "稻叶",
                    "right_score": 636,
                    "right_is_borrow": False,
                    "friend": "",
                    "superpower": "",
                },
            ],
            "note_hint": "",
            "equip_items": [
                {"id": 11004, "name": "支援口哨", "pref": "运", "icon_path": "", "active": True, "is_borrow": True},
                {"id": 31003, "name": "一砖入魂", "pref": "投", "icon_path": "", "active": True, "is_borrow": False},
                {"id": 32003, "name": "起跳之星", "pref": "弹", "icon_path": "", "active": False, "is_borrow": False},
            ],
            "formation_short": "1+1+1+1 均衡",
            "formation_tone": "neutral",
            "wish_short": "豪门 → 爽文 → 权谋",
            "is_generic_equip": False,
            "alerts": [],
        }
        img_base = win_diegetic_hud.render_pregame_card_rgba(card, focus_badge="◆ 投射")
        self.assertEqual(img_base.mode, "RGBA")
        self.assertGreater(img_base.size[0], 380)
        self.assertGreater(img_base.size[1], 120)
        self.assertEqual(img_base.getpixel((0, 0))[3], 0)
        self.assertGreater(img_base.getpixel((img_base.size[0] // 2, img_base.size[1] // 2))[3], 230)

        # 带轮休提醒时高度自然增加
        card_al = dict(card)
        card_al["alerts"] = [{"tone": "rose", "text": "轮休：高级跳绳（金技不适配）"}]
        img_al = win_diegetic_hud.render_pregame_card_rgba(card_al, focus_badge="")
        self.assertGreater(img_al.size[1], img_base.size[1])

        # 渠道切换（友 → 协）必须击穿缓存并产出不同像素，且不再绘制过时的阵型文案
        card_guild = copy.deepcopy(card)
        card_guild["rows"][0]["borrow_source"] = "协"
        card_guild["formation_short"] = "弹2 · 意1 · 防1"
        img_guild = win_diegetic_hud.render_pregame_card_rgba(card_guild, focus_badge="◆ 投射")
        self.assertNotEqual(img_guild.tobytes(), img_base.tobytes())

        # 拖拽态与缺失头像目录优雅兜底
        with tempfile.TemporaryDirectory(prefix="hoopcoach_pregame_fb_") as empty_dir:
            img_drag = win_diegetic_hud.render_pregame_card_rgba(
                card, drag_status="snapped", avatar_base_dir=empty_dir
            )
            self.assertEqual(img_drag.mode, "RGBA")
            self.assertEqual(img_drag.size[1], img_base.size[1])


class TestFastTrainBadgeTransition(unittest.TestCase):
    """回归：进训练角标换位极速化（热区命中 / 600ms 预判回退 / CameraStack 提前切镜 / 缓存预热 / 轮询节流）。"""

    def test_hit_test_train_entry_weekday_and_aspect_ratio(self) -> None:
        st = {"train_anim_lock": False, "store_open": False, "in_story_choice": False}
        rect_16_9 = (0, 0, 1920, 1080)
        # 命中右下「训练」主按钮
        self.assertTrue(
            hud_badges.hit_test_train_entry_click(
                "ycjm01", st, rect_16_9, int(1920 * 0.840), int(1080 * 0.868)
            )
        )
        # 绝不误碰上方休息 / 右上商店 / 画面中央
        self.assertFalse(
            hud_badges.hit_test_train_entry_click(
                "ycjm01", st, rect_16_9, int(1920 * 0.880), int(1080 * 0.648)
            )
        )
        self.assertFalse(
            hud_badges.hit_test_train_entry_click(
                "ycjm01", st, rect_16_9, int(1920 * 0.920), int(1080 * 0.165)
            )
        )
        self.assertFalse(
            hud_badges.hit_test_train_entry_click(
                "ycjm01", st, rect_16_9, 960, 540
            )
        )
        # 21:9 带鱼屏（左右各 320px 黑边，有效 16:9 盒 x=320..2240）
        rect_21_9 = (0, 0, 2560, 1080)
        self.assertTrue(
            hud_badges.hit_test_train_entry_click(
                "ycjm01", st, rect_21_9, 320 + int(1920 * 0.840), int(1080 * 0.868)
            )
        )
        self.assertFalse(
            hud_badges.hit_test_train_entry_click(
                "ycjm01", st, rect_21_9, 2500, int(1080 * 0.868)
            )
        )
        # 过场锁 / 商店 / 剧情期间严禁触发预判
        for flag in ("train_anim_lock", "store_open", "in_story_choice"):
            st_locked = dict(st, **{flag: True})
            self.assertFalse(
                hud_badges.hit_test_train_entry_click(
                    "ycjm01", st_locked, rect_16_9, int(1920 * 0.840), int(1080 * 0.868)
                )
            )

    def test_hit_test_weekend_sat_train_entry(self) -> None:
        rect = (0, 0, 1920, 1080)
        st_sat = {"weekend_train": True}
        st_no_sat = {"weekend_train": False}
        # 周六有加训：命中右中「加训」，不误碰下方「外出」
        self.assertTrue(
            hud_badges.hit_test_train_entry_click(
                "weekend_main", st_sat, rect, int(1920 * 0.860), int(1080 * 0.665)
            )
        )
        self.assertFalse(
            hud_badges.hit_test_train_entry_click(
                "weekend_main", st_sat, rect, int(1920 * 0.837), int(1080 * 0.856)
            )
        )
        # 无加训周末严禁命中
        self.assertFalse(
            hud_badges.hit_test_train_entry_click(
                "weekend_main", st_no_sat, rect, int(1920 * 0.860), int(1080 * 0.665)
            )
        )

    def test_predictive_view_state_confirm_diverge_and_timeout(self) -> None:
        pv = hud_badges.PredictiveViewState(timeout_sec=0.60)
        # 1. 正常确认链路：预判 -> 保持 ycjm02 -> 日志确认无缝清空
        pv.arm("ycjm01", "ycjm02", now=10.0)
        self.assertTrue(pv.is_active(now=10.05))
        self.assertEqual(pv.resolve("ycjm01", now=10.05), "ycjm02")
        self.assertEqual(pv.resolve("ycjm02", now=10.12), "ycjm02")
        self.assertFalse(pv.is_active(now=10.12))

        # 2. 偏离取消链路：日志切去商店/过场 -> 立刻废除预判
        pv.arm("ycjm01", "ycjm02", now=20.0)
        self.assertEqual(pv.resolve("store", now=20.08), "store")
        self.assertFalse(pv.is_active(now=20.08))

        # 3. 600ms 显式超时兜底回退：一直停在 ycjm01 未确认 -> 超时自动退回 ycjm01
        pv.arm("ycjm01", "ycjm02", now=30.0)
        self.assertEqual(pv.resolve("ycjm01", now=30.55), "ycjm02")
        self.assertEqual(pv.resolve("ycjm01", now=30.61), "ycjm01")
        self.assertFalse(pv.is_active(now=30.61))

        # 4. 默认构造（timeout_sec=None）：解决 3958B<4KB 日志缓冲未落盘时 6 选 1 静止思考 0.6s 误跳回 ycjm01
        pv_default = hud_badges.PredictiveViewState()
        tok1 = hud_badges.build_predictive_state_token({"exp_round": 12, "round": 8, "round_type": 1})
        tok2 = hud_badges.build_predictive_state_token({"exp_round": 13, "round": 9, "round_type": 1})
        pv_default.arm("ycjm01", "ycjm02", now=100.0, token=tok1)
        self.assertEqual(pv_default.resolve("ycjm01", now=115.0, token=tok1), "ycjm02")
        self.assertTrue(pv_default.is_active(now=115.0))
        # 跨回合令牌变化时自动清空旧预判，绝不串回合
        self.assertEqual(pv_default.resolve("ycjm01", now=115.1, token=tok2), "ycjm01")
        self.assertFalse(pv_default.is_active(now=115.1))

    def test_hit_test_train_back_and_scene_reset_anti_flash(self) -> None:
        import live_coach as lc

        st = lc.make_initial_state()
        rect = (0, 0, 1920, 1080)
        # 1. 6 选 1 右上角返回热区命中，不误碰 1 号训练 / 商店 / 一级主界面
        self.assertTrue(
            hud_badges.hit_test_train_back_click("ycjm02", st, rect, int(1920 * 0.950), int(1080 * 0.045))
        )
        self.assertFalse(
            hud_badges.hit_test_train_back_click("ycjm02", st, rect, int(1920 * 0.840), int(1080 * 0.220))
        )
        self.assertFalse(
            hud_badges.hit_test_train_back_click("ycjm01", st, rect, int(1920 * 0.950), int(1080 * 0.045))
        )

        # 2. 提交 cs_train 后 ycjm_scene 立即复位为 ycjm01，下回合解锁不闪左面 ycjm02
        st["ycjm_scene"] = "ycjm02"
        st["edu_state_id"] = 1
        st["round_type"] = 1
        lc.update_ui_state_from_line(
            st,
            "[11-29 15:37:55]:[INFO][NETWORK] request_call: education.cs_train {cmd_idx = 6}\n",
        )
        self.assertTrue(st["train_anim_lock"])
        self.assertEqual(st["ycjm_scene"], "ycjm01")
        st["train_anim_lock"] = False
        self.assertEqual(lc.compute_active_hud_view_mode(st), "ycjm01")

        # 3. 连续剧情衔接（edu_state_id=2 且无选择节点）保持 hidden，不闪现主界面角标
        st["edu_state_id"] = 2
        st["in_story_choice"] = False
        self.assertEqual(lc.compute_active_hud_view_mode(st), "hidden")
        st["in_story_choice"] = True
        self.assertEqual(lc.compute_active_hud_view_mode(st), "story_choice")

    def test_camera_stack_early_scene_switch_and_guards(self) -> None:
        import live_coach as lc

        st = lc.make_initial_state()
        st["ycjm_scene"] = "ycjm01"
        st["round_type"] = 1
        # 1. 无过场锁时，EduSceneCamera2-1 提前切至 ycjm02
        ev = lc.update_ui_state_from_line(
            st,
            "[11-29 03:44:20]:[CameraStack]ResetBaseCamera: [GlobalCamera-0] => [EduSceneCamera2-1]\n",
        )
        self.assertTrue(ev["changed"])
        self.assertEqual(ev["mode"], "ycjm02")
        self.assertEqual(st["ycjm_scene"], "ycjm02")

        # 2. 无过场锁时，EduSceneCamera1-1 提前切回 ycjm01
        ev2 = lc.update_ui_state_from_line(
            st,
            "[11-29 03:44:22]:[CameraStack]ResetBaseCamera: [GlobalCamera-0] => [EduSceneCamera1-1]\n",
        )
        self.assertTrue(ev2["changed"])
        self.assertEqual(ev2["mode"], "ycjm01")
        self.assertEqual(st["ycjm_scene"], "ycjm01")

        # 3. 过场动画锁或非 -1 镜头（EduSceneCamera2-2）绝不误触发
        st["train_anim_lock"] = True
        lc.update_ui_state_from_line(
            st,
            "[11-29 03:44:30]:[CameraStack]ResetBaseCamera: [GlobalCamera-0] => [EduSceneCamera2-1]\n",
        )
        self.assertEqual(st["ycjm_scene"], "ycjm01")
        st["train_anim_lock"] = False
        lc.update_ui_state_from_line(
            st,
            "[11-29 03:44:30]:[CameraStack]ResetBaseCamera: [GlobalCamera-0] => [EduSceneCamera2-2]\n",
        )
        self.assertEqual(st["ycjm_scene"], "ycjm01")

    def test_badge_pool_prewarm_populates_lru_cache(self) -> None:
        if not win_diegetic_hud.PIL_AVAILABLE:
            self.skipTest("Pillow unavailable")
        win_diegetic_hud.clear_render_caches()
        self.assertEqual(len(win_diegetic_hud._BADGE_IMG_CACHE), 0)
        pool = win_diegetic_hud.Win32BadgePool(size=4)
        specs = [
            {"left": "★ EV 248", "right": "弹跳 · 满彩", "style": "best", "tail": False},
            {"left": "EV 232", "right": "投射", "style": "second", "tail": False},
            {"left": "商店", "right": "暂无必买", "style": "muted", "tail": False, "font_scale": 0.88},
        ]
        warmed = pool.prewarm_specs(specs, (0, 0, 1920, 1080))
        self.assertEqual(warmed, 3)
        self.assertEqual(len(win_diegetic_hud._BADGE_IMG_CACHE), 3)
        pool.destroy_all()

    def test_log_mirror_dir_scan_throttled_and_detects_new_file(self) -> None:
        import time as _time
        from log_mirror import LiveLogMirror

        with tempfile.TemporaryDirectory(prefix="hoopcoach_mirror_throttle_") as tmp:
            log1 = os.path.join(tmp, "11_29___01_00_00___log.txt")
            with open(log1, "w", encoding="utf-8") as f:
                f.write("[11-29 01:00:00]:[INFO][SceneMgr]SetActiveScene: 育成一级界面场景 ycjm01_001_Pack\n")
            mirror = LiveLogMirror(tmp, dir_scan_interval=30.0)
            self.assertTrue(mirror.attach_latest())
            self.assertEqual(mirror.log_path, log1)

            # 常规 poll 读取增量行且不重复全目录扫描
            with open(log1, "a", encoding="utf-8") as f:
                f.write("[11-29 01:00:01]:[CameraStack]ResetBaseCamera: [GlobalCamera-0] => [EduSceneCamera2-1]\n")
            evs = mirror.poll()
            self.assertTrue(any(e.get("kind") == "state_changed" for e in evs))
            self.assertEqual(mirror.state.get("ycjm_scene"), "ycjm02")

            # 同目录新建更晚日志：即使在 30s 节流期内也能通过目录 mtime 变化立刻切换
            log2 = os.path.join(tmp, "11_29___02_00_00___log.txt")
            with open(log2, "w", encoding="utf-8") as f:
                f.write("[11-29 02:00:00]:[INFO][SceneMgr]SetActiveScene: 育成一级界面场景 ycjm01_001_Pack\n")
            now_t = _time.time() + 5.0
            os.utime(log2, (now_t, now_t))
            os.utime(tmp, (now_t, now_t))
            mirror.poll()
            self.assertEqual(mirror.log_path, log2)
            self.assertEqual(mirror.state.get("ycjm_scene"), "ycjm01")
            mirror.close()

    def test_skill_choice_six_stats_strip_badge_and_rendering(self) -> None:
        # 1) 空 props / 全 0 不生成无意义六维条
        self.assertEqual(hud_badges.format_six_stats_strip({}), "")
        self.assertEqual(hud_badges.format_six_stats_strip({"props": {101: 0, 102: 0}}), "")

        # 2) 兼容 int/str 键，自动高亮最高维(#E03A12)与次高维(#1B5BFF)
        state = {
            "main_char_id": 1002,
            "props": {"101": 1120, 102: 740, "103": 980, 104: 810, 105: 690, 106: 640},
        }
        strip_light = hud_badges.format_six_stats_strip(state, dark_bg=False)
        self.assertIn("<span foreground='#E03A12'>投1120</span>", strip_light)
        self.assertIn("<span foreground='#1B5BFF'>防980</span>", strip_light)
        self.assertIn("意640", strip_light)

        # 3) skill_choice 模式下生成底部居中六维条；即使 slot_uncertain=True 也照常展示六维条
        evals_uncertain = [
            {"slot_idx": 0, "skill_id": 219999, "skill_name": "未知", "rank": 2, "style_key": "unknown", "is_unknown": True, "slot_uncertain": True},
            {"slot_idx": 1, "skill_id": 210418, "skill_name": "后段稳固", "rank": 1, "style_key": "best", "badge_text": "👑 契合首选", "slot_uncertain": True},
        ]
        specs_u, _ = hud_badges.build_badges_for_mode("skill_choice", state, last_skill_evals=evals_uncertain)
        stats_specs = [sp for sp in specs_u if sp.get("left") == "当前六维"]
        self.assertEqual(len(stats_specs), 1)
        sp0 = stats_specs[0]
        self.assertAlmostEqual(sp0["rx"], 0.500, places=3)
        self.assertAlmostEqual(sp0["ry"], 0.858, places=3)
        self.assertEqual(sp0["anchor"], "bottom_center")
        self.assertFalse(sp0["tail"])
        self.assertEqual(sp0.get("char_id"), 1002)

        if win_diegetic_hud.PIL_AVAILABLE:
            img = win_diegetic_hud.render_badge_rgba(sp0, dpi_scale=1.0, gh=1080)
            self.assertGreater(img.width, 280)
            self.assertLess(img.width, 720)
            self.assertGreater(img.height, 24)
            self.assertLess(img.height, 60)

    @staticmethod
    def _make_shop_stack_fixture():
        import live_coach as lc

        st = lc.make_initial_state()
        st["exp_round"] = 22
        st["round"] = 14
        st["round_type"] = 1
        st["ps"] = 52
        st["gold"] = 260
        st["teammate_char_ids"] = [1007, 1012, 1013, 1046]
        st["char_talents"] = {1012: {101201: 7}}
        st["supactor_trammel"] = {11004: 65}
        st["active_states"] = {420}
        st["state_rounds"] = {420: 3}
        st["store_items"] = [
            {"id": 1151, "num": 1, "price": 0},
            {"id": 1001, "num": 1, "price": 30},
            {"id": 1192, "num": 1, "price": 60},
        ]
        cmd = {
            "idx": 2,
            "gains": {102: 45, 106: 18},
            "total_stat_gain": 63,
            "mate_extra_gains": 0,
            "sup_cards": [],
            "sup_count": 0,
            "gold_count": 0,
            "rainbow_count": 0,
            "mate_ids": [1007],
            "mate_count": 1,
            "is_manager": False,
            "fail_rate": 0,
            "ps": -20,
            "pt": 10,
        }
        strat = lc.load_strategy("training_flow")
        scored = lc.score_training_turn(st, [cmd], strat)
        return lc, st, cmd, strat, scored

    def test_weekday_stacked_independent_shop_pills_and_capacity(self) -> None:
        # 1) 同时命中「0金免费领 + 买药保望月55体 + 必买特训牛奶+」时拆成 3 枚独立纵向堆叠胶囊
        lc, st, cmd, strat, scored = self._make_shop_stack_fixture()

        badge_str = lc.extract_weekday_shop_badge(st, scored)
        self.assertIn("0金 老板的赠礼", badge_str)
        self.assertIn("保55体", badge_str)
        self.assertIn("特训牛奶+", badge_str)

        for mode in ("ycjm01", "ycjm02"):
            specs, trough = hud_badges.build_badges_for_mode(
                mode,
                st,
                last_turn_scored=scored,
                hud_config={"recommendations": {"train": True, "shop": True, "secondary": True}},
            )
            shop_specs = [sp for sp in specs if sp.get("style") == "shop"]
            self.assertEqual(len(shop_specs), 3, f"{mode} 应拆分为 3 枚独立胶囊(买药/商店/0金): {shop_specs}")
            self.assertEqual([sp["left"] for sp in shop_specs], ["买药", "商店", "0金"])
            self.assertLess(shop_specs[0]["ry"], shop_specs[1]["ry"])
            self.assertLess(shop_specs[1]["ry"], shop_specs[2]["ry"])
            self.assertIn("65/100", trough, f"{mode} 顶栏不应被 Buff 吞掉哨子进度: {trough}")
            self.assertIn("同心3天", trough, f"{mode} 顶栏应同步显示生效 Buff: {trough}")

        # 2) 极限全成立：平日 5 项商店提示 + 哨75/100 + ID70前瞻 + 生效Buff 全部保留且双端角标池容量充足
        st_full = lc.clone_state_snapshot(st)
        st_full["gold"] = 500
        st_full["active_states"] = {304}
        st_full["state_rounds"] = {304: 2}
        st_full["supactor_trammel"] = {11004: 75, 11002: 85, 32003: 80}
        st_full["store_items"] = [
            {"id": 1151, "num": 1, "price": 0},
            {"id": 1001, "num": 1, "price": 30},
            {"id": 1191, "num": 1, "price": 50},
            {"id": 21010, "num": 1, "price": 100},
            {"id": 1182, "num": 1, "price": 130},
        ]
        cmd_crit = dict(
            cmd,
            gains={102: 85, 106: 35},
            total_stat_gain=120,
            sup_cards=[{"card_id": 11002, "val": 2}],
            sup_count=1,
            gold_count=1,
            rainbow_count=1,
        )
        scored_full = lc.score_training_turn(st_full, [cmd_crit], strat)
        badge_full = lc.extract_weekday_shop_badge(st_full, scored_full)
        for kw in ("0金 老板的赠礼", "保55体", "特训牛奶", "同心护符", "器材指导书+"):
            self.assertIn(kw, badge_full, f"全成立时不应吞掉 {kw}: {badge_full}")
        specs_f, trough_f = hud_badges.build_badges_for_mode("ycjm02", st_full, last_turn_scored=scored_full)
        self.assertIn("75/100", trough_f)
        self.assertIn("下训哨70+40体", trough_f)
        self.assertIn("牛奶+2天", trough_f)
        shop_f = [sp for sp in specs_f if sp.get("style") == "shop"]
        # 含 3 种商店货 + 1 种买药 + 1 种 0金免费领：平日与周末统一口径，大扫货将买药整合进单条「商店」摘要 + 独立「0金」胶囊
        self.assertEqual([sp["left"] for sp in shop_f], ["商店", "0金"], f"3+种商店货扫店应整合买药为单条商店+0金胶囊: {shop_f}")
        self.assertEqual(shop_f[0]["right"], "扫货4件(310金·含买药)")
        self.assertEqual(shop_f[1]["right"], "老板的赠礼")
        import linux_diegetic_hud as ldh
        self.assertGreaterEqual(ldh.FloatingHUD.BADGE_POOL_SIZE, 14)
        self.assertGreaterEqual(win_diegetic_hud.Win32BadgePool().size, 14)

    def test_weekend_four_track_pills_single_item_and_two_day_ev_label(self) -> None:
        # 1) 周末全成立：#82 笔记继承彩蛋 + 0金免费 + 买药 + 商店投资 4 轨独立堆叠
        lc, st, _cmd, _strat, scored = self._make_shop_stack_fixture()
        wk_mock = {
            "day_tag": "第2周·周六(1/2·可加训)",
            "best_ev": 520.0,
            "best_act": (6, 17),
            "best_compact": "①周六 🎰扭蛋【📜计算一次笔记】(120金) ➔ ②周日 🏋️留待周日加训(看池机动·少训险12%)",
            "has_weekend_train": True,
            "best_train_opt": {"act": (0, 2), "total_ev": 430.0, "train_item": scored[0]},
            "scored_sat_trains": scored,
            "note_egg_alert": {"idx": 1, "price": 120, "can_buy": True, "short_gold": 0, "ev": 235.0, "short_text": "🌈扭蛋出笔记继承"},
            "recommended_shop_buys": [
                {"id": 1151, "count": 1, "cat": "free", "reason": "0金免费领取"},
                {"id": 1002, "count": 1, "cat": "stamina", "reason": "周末回体(精力饮料+)"},
                {"id": 1112, "count": 1, "cat": "bond", "reason": "周末投资(全器材熟+15)"},
            ],
        }
        st_wk = lc.clone_state_snapshot(st)
        st_wk["round_type"] = 2
        st_wk["weekend_day"] = 1
        st_wk["weekend_train"] = True
        for wk_mode in ("weekend_main", "ycjm02"):
            w_specs, w_trough = hud_badges.build_badges_for_mode(wk_mode, st_wk, last_wk_adv=wk_mock)
            side_lefts = [sp["left"] for sp in w_specs if sp.get("left") in ("彩蛋", "买药", "商店", "0金")]
            self.assertEqual(side_lefts, ["彩蛋", "买药", "商店", "0金"], f"{wk_mode} 应独立堆叠4轨胶囊: {w_specs}")
            side_rys = [sp["ry"] for sp in w_specs if sp.get("left") in ("彩蛋", "买药", "商店", "0金")]
            self.assertEqual(side_rys, sorted(side_rys))
            self.assertGreater(side_rys[-1] - side_rys[0], 0.10)
            self.assertIn("留待周日加训", w_trough, f"{wk_mode} 顶栏不应截断2星百目鬼两步路线: {w_trough}")

        # 2) hud_shop_tip 含道具后缀「+」与括号内「+」「·」时不得切碎；第5周周日「先逛店→行动」门控期间只亮商店不冒 B 标，无店时单步不标「两天」
        wk_tip_only = {
            "day_tag": "第5周·周日(2/2)",
            "is_two_day_plan": False,
            "best_ev": 143.0,
            "best_act": (3, 6),
            "best_compact": "🎮街机【意识·简单】(60金)",
            "hud_shop_tip": "商店好货：防守秘籍+(100金+40防守·实+39)",
            "recommended_shop_buys": [],
        }
        w_sp_t, _ = hud_badges.build_badges_for_mode("weekend_main", st_wk, last_wk_adv=wk_tip_only)
        shop_t_pills = [sp for sp in w_sp_t if sp.get("left") == "商店"]
        self.assertEqual(len(shop_t_pills), 1, f"完整单个商品不得被切碎为多枚胶囊: {shop_t_pills}")
        self.assertEqual(shop_t_pills[0]["right"], "防守秘籍+(100金+40防守·实+39)")
        self.assertFalse(any(sp.get("style") == "best" for sp in w_sp_t), f"周日先逛店未买完时应压掉 B 气泡: {w_sp_t}")

        wk_sun_clear = dict(wk_tip_only, hud_shop_tip="")
        w_sp_clear, _ = hud_badges.build_badges_for_mode("weekend_main", st_wk, last_wk_adv=wk_sun_clear)
        best_sun_pill = next(sp for sp in w_sp_clear if sp.get("style") == "best")
        self.assertEqual(best_sun_pill["left"], "★ EV 143")

        # 3) 周六两步规划明确标明「两天EV」并在右章提示当步单独 EV「(今+xxx)」
        wk_two_day = {
            "day_tag": "第3周·周六(1/2·可加训)",
            "is_two_day_plan": True,
            "best_ev": 447.0,
            "best_act": (1, 14),
            "best_compact": "①周六 🧺外出野餐(+70体) ➔ ②周日 🏋️留待周日加训(看池机动)",
            "act_ev_map": {
                (1, 14): {"total_ev": 447.0, "sat_ev": 110.0, "compact": "①周六 🧺外出野餐(+70体) ➔ ②周日 🏋️留待周日加训"},
                (6, 17): {"total_ev": 420.0, "sat_ev": 95.0, "compact": "①周六 🎰扭蛋 ➔ ②周日 🏋️留待周日加训"},
            },
            "recommended_shop_buys": [],
        }
        wm_specs, _ = hud_badges.build_badges_for_mode("weekend_main", st_wk, last_wk_adv=wk_two_day)
        best_sat_main = next(sp for sp in wm_specs if sp.get("style") == "best")
        self.assertEqual(best_sat_main["left"], "★ 两天447")
        self.assertIn("(今+110)", best_sat_main["right"])

        wmap_specs, _ = hud_badges.build_badges_for_mode("weekend_map", st_wk, last_wk_adv=wk_two_day)
        best_sat_map = next(sp for sp in wmap_specs if sp.get("style") == "best")
        self.assertEqual(best_sat_map["left"], "★ 两天447")
        self.assertIn("(今+110)", best_sat_map["right"])

    @staticmethod
    def _make_store_consistency_fixture():
        import live_coach as lc

        st = lc.make_initial_state()
        st["round_type"] = 2
        st["exp_round"] = 42
        st["weekend_day"] = 2
        st["ps"] = 93
        st["ps_max"] = 130
        st["gold"] = 684
        st["store_items"] = [
            {"id": 1101, "num": 2, "price": 60},
            {"id": 1061, "num": 2, "price": 60},
            {"id": 1002, "num": 2, "price": 50},
            {"id": 1162, "num": 1, "price": 40},
        ]
        wk_adv = {
            "day_tag": "第6周·周日(2/2)",
            "is_two_day_plan": False,
            "best_ev": 184.0,
            "best_act": (6, 17),
            "best_compact": "🛒意识秘籍(60金·+20意识·实+19)+弹跳秘籍(60金·+20弹跳·实+10) + 🎰抽扭蛋【🌈投射+100彩蛋(实+50)】(120金)",
            "shop_one_line": "🛒 商店货架: ⚡精力饮料+×2(50金+45体)/怪味饮料+×1(40金50%+60/0体) | 🌟意识秘籍(60金)",
            "recommended_shop_buys": [
                {"id": 1101, "count": 1, "cat": "stat", "reason": "周末投资(+20意识·实+19)"},
                {"id": 1061, "count": 1, "cat": "stat", "reason": "周末投资(+20弹跳·实+10)"},
            ],
            "hud_free_tip": "",
            "hud_shop_tip": "",
        }
        return lc, st, wk_adv

    def test_store_mode_consistency_and_multi_item_priority(self) -> None:
        """进商店前后推荐严格同源、不把货架库存当推荐、多件店货时顶栏解耦且店内底部逐件列明。"""
        lc, st, wk_adv = self._make_store_consistency_fixture()
        w_specs, w_trough = hud_badges.build_badges_for_mode(
            "weekend_main", st, last_wk_adv=wk_adv, store_item_catalog=lc.STORE_ITEM_CATALOG
        )
        s_specs, s_trough = hud_badges.build_badges_for_mode(
            "store", st, last_wk_adv=wk_adv, store_item_catalog=lc.STORE_ITEM_CATALOG
        )
        self.assertEqual(s_trough, "商店｜先买①意识秘籍 · 共2件")
        self.assertLessEqual(len(s_trough), 20)
        checklist = [sp for sp in s_specs if sp.get("row_group") == "store_checklist"]
        self.assertEqual([(sp["left"], sp["right"], sp["style"]) for sp in checklist], [
            ("①买", "意识秘籍 · 60金", "best"),
            ("②买", "弹跳秘籍 · 60金", "shop"),
        ])
        flat_s = " ".join(f"{sp.get('left')} {sp.get('right')}" for sp in s_specs) + " " + s_trough
        self.assertNotIn("精力饮料", flat_s)
        self.assertNotIn("怪味饮料", flat_s)
        self.assertNotIn("商店｜商店:", s_trough)

        shop_pill = next(sp for sp in w_specs if sp.get("left") == "商店")
        self.assertIn("意识秘籍", shop_pill["right"])
        self.assertIn("弹跳秘籍", shop_pill["right"])
        self.assertIn("逛店(2件)", w_trough)
        self.assertIn("抽扭蛋", w_trough)
        w_body = w_trough.split("｜", 1)[1]
        self.assertTrue(
            w_body.startswith("先逛店(2件) → "),
            f"第2~6周周日顶栏应将购物建议置于建筑行为前: {w_trough}",
        )
        self.assertLess(w_body.index("逛店(2件)"), w_body.index("抽扭蛋"))
        self.assertLessEqual(len(w_body), 44)

        wk_many = dict(
            wk_adv,
            best_compact=(
                "🛒意识秘籍(60金·+20意识·实+10)+专属双维饮料(60金·双推+20·实+10)+随机属性饮(30金·随机+10·实均+5)"
                " + 精力饮料+(+45体)"
                " + 🎰抽扭蛋【🌈投射+100彩蛋(实+50)】(120金)"
            ),
            recommended_shop_buys=[
                {"id": 1101, "count": 1, "cat": "stat", "reason": "周末投资(+20意识·实+10)"},
                {"id": 13031, "count": 1, "cat": "stat", "reason": "周末投资(双推+20·实+10)"},
                {"id": 1041, "count": 1, "cat": "stat", "reason": "周末投资(随机+10·实均+5)"},
                {"id": 1002, "count": 1, "cat": "stamina", "reason": "周末回体(精力饮料+)"},
            ],
        )
        _, many_trough = hud_badges.build_badges_for_mode(
            "weekend_main", st, last_wk_adv=wk_many, store_item_catalog=lc.STORE_ITEM_CATALOG
        )
        many_body = many_trough.split("｜", 1)[1]
        self.assertTrue(
            many_body.startswith(
                (
                    "先逛店(4件) → 🎰抽扭蛋【🌈投射+100彩蛋(实+50)】(120金)",
                    "先逛店(4件) → 抽扭蛋【投射+100彩蛋(实+50)】(120金)",
                )
            ),
            f"周日多件店货时应先提示逛店再接完整核心行动: {many_trough}",
        )
        self.assertIn("逛店(4件)", many_body)
        self.assertNotIn("精力饮料+", many_body)
        self.assertLessEqual(len(many_body), 44)

        wk_empty = dict(wk_adv, recommended_shop_buys=[])
        e_specs, s_empty = hud_badges.build_badges_for_mode(
            "store", st, last_wk_adv=wk_empty, store_item_catalog=lc.STORE_ITEM_CATALOG
        )
        self.assertEqual(s_empty, "商店｜暂无必买")
        self.assertEqual(e_specs, [])
        self.assertNotIn("精力饮料", s_empty)

    def test_gamble_potion_order_in_hud_and_ev_engine(self) -> None:
        """赌狗怪味饮料 + 稳定精力饮料同时推荐时：先赌后补，引擎与 HUD 严格同序。"""
        import ev_engine as ev

        lc, st, wk_adv = self._make_store_consistency_fixture()
        wk_mix = dict(
            wk_adv,
            recommended_shop_buys=[
                {"id": 1002, "count": 1, "cat": "stamina", "reason": "周末回体(精力饮料+)"},
                {"id": 1162, "count": 1, "cat": "stamina", "reason": "先赌回体(怪味饮料+)"},
            ],
        )
        m_specs, _ = hud_badges.build_badges_for_mode(
            "weekend_main", st, last_wk_adv=wk_mix, store_item_catalog=lc.STORE_ITEM_CATALOG
        )
        s_specs_mix, m_store = hud_badges.build_badges_for_mode(
            "store", st, last_wk_adv=wk_mix, store_item_catalog=lc.STORE_ITEM_CATALOG
        )
        pot_pill = next(sp for sp in m_specs if sp.get("left") == "买药")
        self.assertIn("先赌怪味饮料+(40金) → 备精力饮料+(50金)", pot_pill["right"])
        self.assertEqual(m_store, "商店｜先买①怪味饮料+ · 共2件")
        mix_cl = [sp for sp in s_specs_mix if sp.get("row_group") == "store_checklist"]
        self.assertEqual([(sp["left"], sp["right"], sp["style"]) for sp in mix_cl], [
            ("①赌", "怪味饮料+ · 40金", "warn"),
            ("②备", "精力饮料+ · 50金", "second"),
        ])

        st_low = lc.make_initial_state()
        st_low["round_type"] = 2
        st_low["exp_round"] = 20
        st_low["weekend_day"] = 2
        st_low["ps"] = 30
        st_low["ps_max"] = 130
        st_low["gold"] = 300
        st_low["store_items"] = [
            {"id": 1002, "num": 1, "price": 50},
            {"id": 1162, "num": 1, "price": 35},
        ]
        strat = lc.load_strategy()
        shop_ctx = ev._build_weekend_shop_optimizer(
            st_low,
            strat,
            {
                "ps": 30,
                "ps_cap": 130,
                "gold": 300,
                "props": st_low["props"],
                "prop_max": st_low["prop_max"],
                "round_num": 10,
                "wk_day": 2,
                "sched_ctx": ev.get_upcoming_schedule_context(st_low),
                "arch": ev.detect_lineup_archetype(st_low, strat),
                "arch_shop_stat_buy": False,
                "week_no": 3,
                "next_week_trains": 5,
                "is_final_single_weekend": False,
                "gold_keep_unit_ev": 0.30,
                "note_egg_exhausted": True,
            },
        )
        pot_mix = shop_ctx["plan_shop_potions"](30, 300, allow_gamble=True)
        pot_ids = [it["id"] for it in pot_mix["items"]]
        self.assertEqual(pot_ids, [1162, 1002], f"30/130 低体混买药水应同时入选且赌狗药排首位: {pot_mix}")
        self.assertIn("先赌怪味饮料+", pot_mix["str"])
        self.assertIn("→未中补精力饮料+", pot_mix["str"])

    def test_weekday_store_source_and_zero_fail_rest_copy(self) -> None:
        """平日商店与进店前角标同源；0失败护盾下因保周六加训/蓄力推荐休息时不误写「低体高危」。"""
        import live_coach as lc

        st_wd = lc.make_initial_state()
        st_wd["round_type"] = 1
        st_wd["exp_round"] = 9
        st_wd["ps"] = 85
        st_wd["gold"] = 250
        wd_specs, wd_store = hud_badges.build_badges_for_mode(
            "store",
            st_wd,
            store_item_catalog=lc.STORE_ITEM_CATALOG,
            extract_weekday_shop_badge_fn=lambda _s, _sc: "🛒 刷店前买精力饮料×2(60金)",
            format_weekday_shop_tip_fn=lambda _s, **_kw: "💡 ✨Buff:同心护符(3天) | 📅明日R10集训回+30体 | 🛒明日刷店囤药",
        )
        self.assertEqual(wd_store, "商店｜先买①精力饮料 · 共2件")
        wd_cl = [sp for sp in wd_specs if sp.get("row_group") == "store_checklist"]
        self.assertEqual([(sp["left"], sp["right"]) for sp in wd_cl], [("①囤药×2", "精力饮料 · 30金")])
        self.assertNotIn("Buff", wd_store)

        st_tr = lc.make_initial_state()
        st_tr["round"] = 18
        st_tr["round_type"] = 1
        st_tr["exp_round"] = 26
        st_tr["ps"] = 0
        sc_sat = [
            {"idx": 0, "name": "💤休息", "score": 137.5, "cmd": {"idx": 0, "fail_rate": 0}, "reasons": "本日0失败但明日周六加训低体高危"},
            {"idx": 6, "name": "6号·意识", "score": 36.6, "cmd": {"idx": 6, "fail_rate": 0, "gains": {106: 19}}, "reasons": "周六加训低体风险-88", "hud_tags": ["周六险-88"]},
            {"idx": 3, "name": "3号·防守", "score": 31.1, "cmd": {"idx": 3, "fail_rate": 0, "gains": {103: 30}}, "reasons": "周六加训低体风险-88", "hud_tags": ["周六险-88"]},
        ]
        _, tr_sat = hud_badges.build_badges_for_mode("ycjm02", st_tr, last_turn_scored=sc_sat)
        self.assertIn("保周六加训：建议退回点休息", tr_sat)
        self.assertNotIn("低体高危", tr_sat)

        sc_save = [
            {"idx": 0, "name": "💤休息", "score": 137.5, "cmd": {"idx": 0, "fail_rate": 0}, "reasons": "本日0失败但低体蓄力更赚"},
            {"idx": 6, "name": "6号·意识", "score": 124.6, "cmd": {"idx": 6, "fail_rate": 0, "gains": {106: 19}}, "reasons": "回体+4", "hud_tags": []},
        ]
        _, tr_save = hud_badges.build_badges_for_mode("ycjm02", st_tr, last_turn_scored=sc_save)
        self.assertIn("蓄力更赚：建议退回点休息", tr_save)
        self.assertNotIn("低体高危", tr_save)

        sc_fail = [
            {"idx": 0, "name": "💤休息", "score": 112.0, "cmd": {"idx": 0, "fail_rate": 0}, "reasons": "低体安全蓄力防炸训练"},
            {"idx": 3, "name": "3号·防守", "score": -10.0, "cmd": {"idx": 3, "fail_rate": 28, "gains": {103: 22}}, "reasons": "⚠️失败率28%", "hud_tags": []},
        ]
        _, tr_fail = hud_badges.build_badges_for_mode("ycjm02", st_tr, last_turn_scored=sc_fail)
        self.assertIn("低体高危：建议退回点休息", tr_fail)

    def test_weekend_saturday_shop_badge_ignores_sunday_fallback_cart(self):
        """周六两天规划 best_compact 仅在 '➔ ②周日' 备选中出现 🛒 时，周六商店角标不得跨日误抓。"""
        import live_coach as lc
        st = lc.make_initial_state()
        st["round_type"] = 2
        st["exp_round"] = 6
        st["weekend_day"] = 1
        st["gold"] = 120
        st["ps"] = 77
        wk_sat = {
            "day_tag": "第1周·周六(1/2·可加训)",
            "is_two_day_plan": True,
            "best_ev": 263.1,
            "best_act": (0, 1),
            "best_compact": "①周六 🏋️加训【1号·投射】(-6体) ➔ ②周日 🎰抽盲盒(或🛒4号体能设施书I+💼打工)",
            "recommended_shop_buys": [],
            "hud_free_tip": "",
            "hud_shop_tip": "",
        }
        w_specs, _ = hud_badges.build_badges_for_mode(
            "weekend_main", st, last_wk_adv=wk_sat, store_item_catalog=lc.STORE_ITEM_CATALOG
        )
        shop_pill = next(sp for sp in w_specs if sp.get("left") == "商店")
        self.assertEqual(shop_pill["right"], "暂无必买")
        self.assertEqual(shop_pill["style"], "muted")
        self.assertEqual(hud_badges._extract_weekend_shop_badge_text(wk_sat), "")

        # 当步（①周六）本身包含 🛒 时仍正常抓取，且道具描述中的 'Lv2➔Lv3' 不会被误截断
        wk_sat_buy = dict(
            wk_sat,
            best_compact="①周六 🛒4号体能设施书I(100金·Lv2➔Lv3) + 💼打工 ➔ ②周日 🎰抽盲盒",
        )
        w_specs_buy, _ = hud_badges.build_badges_for_mode(
            "weekend_main", st, last_wk_adv=wk_sat_buy, store_item_catalog=lc.STORE_ITEM_CATALOG
        )
        shop_pill_buy = next(sp for sp in w_specs_buy if sp.get("left") == "商店")
        self.assertIn("4号体能设施书I", shop_pill_buy["right"])
        self.assertEqual(shop_pill_buy["style"], "shop")

    def test_weekend_train_anchor_and_bidirectional_back_guard_issue21(self):
        """回归 Issue #21：周末主界面加训角标锚定右中 sat_train_btn，大地图与加训页均具双向退回防呆。"""
        import live_coach as lc

        st = lc.make_initial_state()
        st["round_type"] = 2
        st["exp_round"] = 35
        st["weekend_day"] = 2
        st["weekend_train"] = True
        st["ps"] = 85
        st["gold"] = 180

        train_item_1 = {
            "idx": 1,
            "name": "投射",
            "prop_id": 101,
            "score": 280.4,
            "route_ev": 280.4,
            "reasons": "彩圈",
            "gain_dict": {101: 68},
        }
        train_item_2 = {
            "idx": 2,
            "name": "弹跳",
            "prop_id": 102,
            "score": 165.0,
            "route_ev": 165.0,
            "reasons": "",
            "gain_dict": {102: 34},
        }

        # 1) 周日加训更优（EV 280.4 vs 划船 EV 98.9）
        wk_sun_train = {
            "day_tag": "第5周·周日(2/2·可加训)",
            "is_two_day_plan": False,
            "has_weekend_train": True,
            "best_ev": 280.4,
            "best_act": (0, 1),
            "best_compact": "🏋️加训【1号·投射】",
            "best_train_opt": {"act": (0, 1), "total_ev": 280.4, "train_item": train_item_1},
            "scored_sat_trains": [train_item_1, train_item_2],
            "act_ev_map": {
                (0, 1): {"total_ev": 280.4, "sat_ev": 280.4},
                (1, 13): {"total_ev": 98.9, "sat_ev": 98.9},
                (8, 19): {"total_ev": 72.0, "sat_ev": 72.0},
            },
            "recommended_shop_buys": [],
        }

        # 1a) DEFAULT_HUD_ANCHORS["weekend_map"] 含 sat_train_btn 且 weekend_main 加训角标准确贴在右中而非右下外出键
        sat_anc = hud_badges.DEFAULT_HUD_ANCHORS["weekend_map"]["sat_train_btn"]
        self.assertAlmostEqual(sat_anc["rx"], 0.860, places=3)
        self.assertAlmostEqual(sat_anc["top_edge_ry"], 0.614, places=3)

        main_specs, _ = hud_badges.build_badges_for_mode("weekend_main", st, last_wk_adv=wk_sun_train)
        best_main = next(sp for sp in main_specs if sp.get("style") == "best")
        self.assertAlmostEqual(best_main["rx"], 0.860, places=3)
        self.assertAlmostEqual(best_main["ry"], 0.614, places=3)
        self.assertNotAlmostEqual(best_main["ry"], 0.790, places=2)
        self.assertIn("加训", best_main["right"])

        # 1b) 自定义 anchors 仅填 sat_train_btn.rx/ry 省略 top_edge_ry 时自动推导 top_edge_ry
        custom_anc = {
            "weekend_map": {
                "entry_btn": {"rx": 0.837, "ry": 0.856, "top_edge_ry": 0.790},
                "sat_train_btn": {"rx": 0.865, "ry": 0.660},
            }
        }
        main_specs_c, _ = hud_badges.build_badges_for_mode(
            "weekend_main", st, last_wk_adv=wk_sun_train, anchors=custom_anc
        )
        best_main_c = next(sp for sp in main_specs_c if sp.get("style") == "best")
        self.assertAlmostEqual(best_main_c["rx"], 0.865, places=3)
        self.assertAlmostEqual(best_main_c["ry"], 0.609, places=3)

        # 1c) weekend_map 在加训更优时严禁出现 style="best" 或 "★" 建筑角标，最高建筑降级 warn 并提示退回加训
        map_specs, _ = hud_badges.build_badges_for_mode("weekend_map", st, last_wk_adv=wk_sun_train)
        bldg_specs = [sp for sp in map_specs if sp.get("left") not in ("商店", "买药", "免费", "彩蛋")]
        self.assertTrue(bldg_specs)
        self.assertFalse(any(sp.get("style") == "best" for sp in bldg_specs), f"加训更优时大地图不应标 best: {bldg_specs}")
        self.assertFalse(any("★" in str(sp.get("left", "")) for sp in bldg_specs), f"加训更优时大地图不应带★: {bldg_specs}")
        top_bldg = bldg_specs[0]
        self.assertEqual(top_bldg["style"], "warn")
        self.assertEqual(top_bldg["left"], "EV 99")
        self.assertIn("划船散心", top_bldg["right"])
        self.assertIn("退回加训(280)", top_bldg["right"])

        # 1d) 周日加训更优时进入 ycjm02 仍正常给最高加训标金色 ★
        tr_specs_best, _ = hud_badges.build_badges_for_mode("ycjm02", st, last_wk_adv=wk_sun_train)
        tr_main_best = [sp for sp in tr_specs_best if sp.get("anchor") == "right"]
        self.assertEqual(tr_main_best[0]["style"], "best")
        self.assertIn("★", tr_main_best[0]["left"])

        # 2) 周六两天规划加训更优时 weekend_map 同样降级 warn 并提示退回加训更优
        wk_sat_two_day = dict(
            wk_sun_train,
            day_tag="第5周·周六(1/2·可加训)",
            is_two_day_plan=True,
            best_ev=395.0,
            act_ev_map={
                (0, 1): {"total_ev": 395.0, "sat_ev": 210.0},
                (1, 13): {"total_ev": 260.0, "sat_ev": 98.9},
            },
        )
        map_specs_2d, _ = hud_badges.build_badges_for_mode("weekend_map", st, last_wk_adv=wk_sat_two_day)
        bldg_2d = [sp for sp in map_specs_2d if sp.get("left") not in ("商店", "买药", "免费", "彩蛋")]
        self.assertEqual(bldg_2d[0]["style"], "warn")
        self.assertEqual(bldg_2d[0]["left"], "两天260")
        self.assertIn("退回加训更优", bldg_2d[0]["right"])

        # 3) 对称防呆：周末可加训但外出扭蛋更优（best_act=(6, 17), EV 340 vs 加训 EV 210）
        train_item_low = dict(train_item_1, score=210.0, route_ev=210.0)
        wk_out_best = {
            "day_tag": "第5周·周日(2/2·可加训)",
            "is_two_day_plan": False,
            "has_weekend_train": True,
            "best_ev": 340.0,
            "best_act": (6, 17),
            "best_compact": "🎰抽扭蛋【彩蛋】",
            "best_train_opt": {"act": (0, 1), "total_ev": 210.0, "train_item": train_item_low},
            "scored_sat_trains": [train_item_low, train_item_2],
            "act_ev_map": {
                (6, 17): {"total_ev": 340.0, "sat_ev": 340.0},
                (1, 13): {"total_ev": 98.9, "sat_ev": 98.9},
            },
            "recommended_shop_buys": [],
        }
        # 3a) weekend_main 锚定在右下外出按钮 entry_btn (0.837, 0.790)
        main_out_specs, _ = hud_badges.build_badges_for_mode("weekend_main", st, last_wk_adv=wk_out_best)
        best_out_main = next(sp for sp in main_out_specs if sp.get("style") == "best")
        self.assertAlmostEqual(best_out_main["rx"], 0.837, places=3)
        self.assertAlmostEqual(best_out_main["ry"], 0.790, places=3)
        self.assertIn("外出·扭蛋机", best_out_main["right"])

        # 3b) weekend_map 正常给扭蛋机标金色 ★
        map_out_specs, _ = hud_badges.build_badges_for_mode("weekend_map", st, last_wk_adv=wk_out_best)
        bldg_out = [sp for sp in map_out_specs if sp.get("left") not in ("商店", "买药", "免费", "彩蛋")]
        self.assertEqual(bldg_out[0]["style"], "best")
        self.assertIn("★ EV 340", bldg_out[0]["left"])

        # 3c) 进入 ycjm02 时最高加训降级为 warn 且提示退回扭蛋(340)，绝不误标金色 ★
        tr_out_specs, _ = hud_badges.build_badges_for_mode("ycjm02", st, last_wk_adv=wk_out_best)
        tr_out_rows = [sp for sp in tr_out_specs if sp.get("anchor") == "right"]
        self.assertTrue(tr_out_rows)
        self.assertFalse(any(sp.get("style") == "best" for sp in tr_out_rows))
        self.assertFalse(any("★" in str(sp.get("left", "")) for sp in tr_out_rows))
        self.assertEqual(tr_out_rows[0]["style"], "warn")
        self.assertEqual(tr_out_rows[0]["left"], "EV 210")
        self.assertIn("退回扭蛋(340)", tr_out_rows[0]["right"])

    def test_weekend_outing_state_machine_and_park_restaurant_badges(self):
        """回归周末外出全链路：AMB_SCENE_WEEKEND 直落大地图、公园/餐厅免确认框即时切屏、圆圈下方锚定与零日志热区。"""
        import edu_state_machine as esm

        st = esm.make_initial_state()
        st["round_type"] = 2
        st["exp_round"] = 35
        st["weekend_day"] = 2
        st["ycjm_scene"] = "ycjm01"

        # 1) 无加训周末/周日进场发 AMB_SCENE_WEEKEND 直接落大地图 weekend_map（不再误回 weekend_main）
        r1 = esm.update_ui_state_from_line(
            st, "[12-07 02:52:40]:[INFO][AudioMgr] PostAMBEvent:    育成训练-周末主界面    AMB_SCENE_WEEKEND"
        )
        self.assertEqual(r1["mode"], "weekend_map")

        # 2) 从大地图进扭蛋机再点返回，发 AMB_SCENE_WEEKEND 精准回到 weekend_map
        esm.update_ui_state_from_line(st, "[INFO][EDU_MODEL]_SwitchState 进入状态:    104    {")
        esm.update_ui_state_from_line(st, "[INFO][EDU_MODEL]_SwitchState 进入状态:    11    {}")
        r_g = esm.update_ui_state_from_line(
            st, "[UIManager] <color=cyan>OpenUIView</color>    1    true    ui.view.education.edu_item.edu_item_select_view"
        )
        self.assertEqual(r_g["mode"], "weekend_gashapon")
        esm.update_ui_state_from_line(
            st, "[UIManager] <color=cyan>CloseUIView</color>    1    ui.view.education.edu_item.edu_item_select_view"
        )
        esm.update_ui_state_from_line(st, "[INFO][EDU_MODEL]_SwitchState 进入状态:    1    {")
        r_back_map = esm.update_ui_state_from_line(
            st, "[12-07 02:52:45]:[INFO][AudioMgr] PostAMBEvent:    育成训练-周末主界面    AMB_SCENE_WEEKEND"
        )
        self.assertEqual(r_back_map["mode"], "weekend_map")

        # 3) 点公园进三圆圈（无 edu_travel_selection_info_view），PostAMBEvent: 公园 立即切 weekend_park
        esm.update_ui_state_from_line(st, "[INFO][EDU_MODEL]_SwitchState 进入状态:    104    {")
        esm.update_ui_state_from_line(st, "[INFO][EDU_MODEL]_SwitchState 进入状态:    1    {")
        r_pk = esm.update_ui_state_from_line(
            st, "[12-07 02:52:46]:[INFO][AudioMgr] PostAMBEvent:    育成训练-公园    AMB_SCENE_PARK_NATURAL"
        )
        self.assertEqual(r_pk["mode"], "weekend_park")

        # 4) 公园三圆圈标签锚定在绿字正下方 (anchor=top_center, tail=False, ry≈0.626)，绝不遮挡顶部头像气泡
        wk_park_best = {
            "day_tag": "第5周·周日",
            "is_two_day_plan": False,
            "best_ev": 106.0,
            "best_act": (1, 13),
            "best_compact": "划船特活(+30体+40属)",
            "act_ev_map": {
                (1, 13): {"total_ev": 106.0, "sat_ev": 106.0},
                (1, 14): {"total_ev": 68.0, "sat_ev": 68.0},
                (3, 6): {"total_ev": 80.0, "sat_ev": 80.0},
            },
            "recommended_shop_buys": [],
        }
        pk_specs, _ = hud_badges.build_badges_for_mode("weekend_park", st, last_wk_adv=wk_park_best)
        pk_pills = [sp for sp in pk_specs if sp.get("left") not in ("商店", "买药", "免费", "彩蛋")]
        self.assertEqual(len(pk_pills), 2)
        self.assertEqual(pk_pills[0]["style"], "best")
        self.assertIn("划船散心", pk_pills[0]["right"])
        self.assertEqual(pk_pills[0]["anchor"], "top_center")
        self.assertFalse(pk_pills[0]["tail"])
        self.assertAlmostEqual(pk_pills[0]["rx"], 0.503, places=3)
        self.assertAlmostEqual(pk_pills[0]["ry"], 0.626, places=3)
        self.assertEqual(pk_pills[1]["style"], "second")
        self.assertIn("野餐回体", pk_pills[1]["right"])
        self.assertAlmostEqual(pk_pills[1]["rx"], 0.715, places=3)

        # 验证 top_center 锚点向下展开（ty == gy + gh * ry）
        tx, ty, pw, ph = hud_badges.compute_badge_position(
            (40, 19, 1621, 912), pw=180, ph=34, rx=0.503, ry=0.626, anchor="top_center"
        )
        self.assertEqual(ty, int(19 + 912 * 0.626))
        self.assertEqual(tx, int(40 + 1621 * 0.503) - 90)

        # 5) 点击圆圈弹出确认详情窗 edu_travel_selection_info_view -> 仍为 weekend_park，但自动隐藏圆圈贴身标防遮挡；
        #    关闭确认详情窗后不清空 travel_sub_scene，稳稳保持 weekend_park 且圆圈角标立刻恢复
        r_pop = esm.update_ui_state_from_line(
            st, "[UIManager] <color=cyan>OpenUIView</color>    2    true    ui.view.education.travel.edu_travel_selection_info_view"
        )
        self.assertEqual(r_pop["mode"], "weekend_park")
        pop_specs, _ = hud_badges.build_badges_for_mode("weekend_park", st, last_wk_adv=wk_park_best)
        self.assertFalse(
            any(sp.get("anchor") == "top_center" for sp in pop_specs),
            f"确认弹窗打开时应隐藏圆圈贴身角标: {pop_specs}",
        )
        r_close_pop = esm.update_ui_state_from_line(
            st, "[UIManager] <color=cyan>CloseUIView</color>    2    ui.view.education.travel.edu_travel_selection_info_view"
        )
        self.assertEqual(r_close_pop["mode"], "weekend_park")
        self.assertEqual(st.get("travel_sub_scene"), "park")
        restored_specs, _ = hud_badges.build_badges_for_mode("weekend_park", st, last_wk_adv=wk_park_best)
        self.assertEqual(len([sp for sp in restored_specs if sp.get("anchor") == "top_center"]), 2)

        # 6) 若在公园内但扭蛋更优 -> 最高项降级 warn 提示退回扭蛋，严禁误标 ★
        wk_gasha_best = dict(wk_park_best, best_ev=240.0, best_act=(6, 17))
        pk_warn_specs, _ = hud_badges.build_badges_for_mode("weekend_park", st, last_wk_adv=wk_gasha_best)
        pk_warn_pills = [sp for sp in pk_warn_specs if sp.get("anchor") == "top_center"]
        self.assertEqual(pk_warn_pills[0]["style"], "warn")
        self.assertNotIn("★", pk_warn_pills[0]["left"])
        self.assertIn("退回扭蛋(240)", pk_warn_pills[0]["right"])

        # 7) 切到餐厅 -> PostAMBEvent: 餐厅 立刻切 weekend_restaurant 且角标在圆圈下方
        r_rest = esm.update_ui_state_from_line(
            st, "[12-07 02:55:34]:[INFO][AudioMgr] PostAMBEvent:    育成训练-餐厅    AMB_SCENE_RESTAURANT_NOISE"
        )
        self.assertEqual(r_rest["mode"], "weekend_restaurant")

        # 8) 带百目鬼周六切回 ycjm01 清除周末地图与子场景残留，且点击热区命中「外出」与右上「返回」
        r_sat = esm.update_ui_state_from_line(st, "[INFO][SceneMgr]SetActiveScene:    育成一级界面场景    ycjm01_001_Pack")
        st["weekend_train"] = True
        self.assertEqual(r_sat["mode"], "weekend_main")
        self.assertFalse(st["weekend_map_open"])
        self.assertEqual(st["travel_sub_scene"], "")

        rect = (0, 0, 1600, 900)
        # 右下「外出」按钮热区命中，上方「加训」按钮不误触发
        self.assertTrue(hud_badges.hit_test_weekend_outing_entry_click("weekend_main", st, rect, int(1600 * 0.84), int(900 * 0.86)))
        self.assertFalse(hud_badges.hit_test_weekend_outing_entry_click("weekend_main", st, rect, int(1600 * 0.86), int(900 * 0.66)))
        # 公园/餐厅/带加训大地图右上角「返回」热区命中
        self.assertTrue(hud_badges.hit_test_weekend_back_click("weekend_park", st, rect, int(1600 * 0.95), int(900 * 0.05)))
        self.assertTrue(hud_badges.hit_test_weekend_back_click("weekend_restaurant", st, rect, int(1600 * 0.95), int(900 * 0.05)))
        self.assertTrue(hud_badges.hit_test_weekend_back_click("weekend_map", st, rect, int(1600 * 0.95), int(900 * 0.05)))
        st_no_wt = dict(st, weekend_train=False)
        self.assertFalse(hud_badges.hit_test_weekend_back_click("weekend_map", st_no_wt, rect, int(1600 * 0.95), int(900 * 0.05)))

    def test_weekend_badges_display_normalized_net_ev(self):
        """龙宫寺等高底仓局：贴身角标在主界面/地图/餐厅/公园/周六加训全部显示扣除底仓后的净增 EV。"""
        import edu_state_machine as esm

        st = esm.make_initial_state()
        st["round_type"] = 2
        st["exp_round"] = 27
        st["weekend_day"] = 1
        st["weekend_train"] = True
        wk_ryu = {
            "day_tag": "第4周·周六(1/2·可加训)",
            "is_two_day_plan": True,
            "best_act": (8, 19),
            "best_ev": 1320.7,
            "base_keep_gold_ev": 1089.0,
            "net_best_ev": 231.7,
            "best_compact": "①周六 💼轻打工(+60金) ➔ ②周日 💼轻打工(+60金)",
            "has_weekend_train": True,
            "scored_sat_trains": [
                {
                    "idx": 1,
                    "name": "投射",
                    "score": 82.0,
                    "route_ev": 1240.0,
                    "net_route_ev": 151.0,
                    "cmd": {"idx": 1, "ps": -20, "fail_rate": 0, "gains": {101: 40}},
                    "hud_tags": [],
                }
            ],
            "best_train_opt": {
                "act": (0, 1),
                "total_ev": 1240.0,
                "net_total_ev": 151.0,
                "compact": "加训【投射】",
                "train_item": {"idx": 1, "name": "投射", "score": 82.0, "route_ev": 1240.0, "net_route_ev": 151.0, "cmd": {"ps": -20}},
            },
            "act_ev_map": {
                (8, 19): {"total_ev": 1320.7, "net_total_ev": 231.7, "sat_ev": 107.8, "compact": "轻打工"},
                (8, 20): {"total_ev": 1295.0, "net_total_ev": 206.0, "sat_ev": 82.1, "compact": "重打工"},
                (1, 14): {"total_ev": 1210.0, "net_total_ev": 121.0, "sat_ev": 18.0, "compact": "野餐"},
                (0, 1): {"total_ev": 1240.0, "net_total_ev": 151.0, "sat_ev": 82.0, "compact": "加训【投射】"},
            },
        }
        # 1) weekend_main
        s_main, _ = hud_badges.build_badges_for_mode("weekend_main", st, last_wk_adv=wk_ryu)
        self.assertTrue(any("两天232" in sp["left"] for sp in s_main), f"weekend_main 应展示净增 232 而非 1321: {s_main}")
        # 2) weekend_map
        s_map, _ = hud_badges.build_badges_for_mode("weekend_map", st, last_wk_adv=wk_ryu)
        self.assertTrue(any("两天232" in sp["left"] for sp in s_map), f"weekend_map 应展示净增 232: {s_map}")
        self.assertFalse(any("1321" in sp["left"] for sp in s_map))
        # 3) weekend_restaurant
        s_rest, _ = hud_badges.build_badges_for_mode("weekend_restaurant", st, last_wk_adv=wk_ryu)
        self.assertTrue(any("两天232" in sp["left"] for sp in s_rest), f"weekend_restaurant 应展示净增 232: {s_rest}")
        self.assertTrue(any("两天206" in sp["left"] for sp in s_rest), f"weekend_restaurant 次选应展示净增 206: {s_rest}")
        # 4) weekend_park (单日降级提示退回打工括号内也应为净增 EV)
        wk_sun_ryu = dict(wk_ryu, is_two_day_plan=False)
        s_park, _ = hud_badges.build_badges_for_mode("weekend_park", st, last_wk_adv=wk_sun_ryu)
        self.assertTrue(any("EV 121" in sp["left"] and "退回打工(232)" in sp["right"] for sp in s_park), f"weekend_park 应展示净增 121 与退回打工(232): {s_park}")
        # 5) ycjm02 周六加训
        s_tr, _ = hud_badges.build_badges_for_mode("ycjm02", st, last_wk_adv=wk_sun_ryu)
        self.assertTrue(any("EV 151" in sp["left"] and "退回打工(232)" in sp["right"] for sp in s_tr), f"ycjm02 周末加训应展示净增 151 与退回打工(232): {s_tr}")


class TestWindowsFloatingHudGlue(unittest.TestCase):
    """回归：WindowsFloatingHUD 选人贴纸卡与训练顶栏胶囊胶水层，严禁因常量误写静默降级为旧直角双窗。"""

    def test_get_focus_pill_state_reads_stat_short_names(self) -> None:
        import game_constants
        import win_floating_hud

        stub = win_floating_hud.WindowsFloatingHUD.__new__(win_floating_hud.WindowsFloatingHUD)
        stub.stat_names = dict(game_constants.STAT_NAMES)
        stub.hud_config = {"focus": {"stat": None, "last_stat": 101}}
        self.assertEqual(stub._get_focus_pill_state(), (False, "投", "投射"))

        stub.hud_config = {"focus": {"stat": 105, "last_stat": 101}}
        self.assertEqual(stub._get_focus_pill_state(), (True, "运", "运控"))

        stub.hud_config = {"focus": {"stat": "bad", "last_stat": 103}}
        self.assertEqual(stub._get_focus_pill_state(), (True, "投", "投射"))

    def _create_windows_hud_session(self):
        import tkinter as tk
        import game_constants
        import win_floating_hud

        ensure_offscreen_tk_display()
        try:
            master = tk.Tk()
            master.withdraw()
        except tk.TclError as exc:
            self.skipTest(f"当前环境无可用 Tk 显示服务: {exc}")
            return None, None

        def _compute_mode(state: dict) -> str:
            return "initactor" if state.get("in_init_actor") else "ycjm01"

        hud = win_floating_hud.WindowsFloatingHUD(
            strategy={},
            auto_play=False,
            stat_names=dict(game_constants.STAT_NAMES),
            get_whistle_step_fn=lambda _s: (0, 0),
            note_markup_fn=lambda adv, scan_status_line="": "选人配装文本回退",
            hud_config={
                "diegetic_mode": True,
                "focus": {"stat": 101, "last_stat": 101},
                "recommendations": {"note": True, "train": True, "shop": True, "secondary": True},
            },
            master=master,
            follow_game_focus=False,
            diegetic_mode=True,
            compute_view_mode_fn=_compute_mode,
        )
        master.update_idletasks()
        return master, hud

    @staticmethod
    def _cleanup_windows_hud_session(master, hud) -> None:
        import gc

        if hud is not None:
            try:
                hud.close_cleanly(quit_main_loop=False)
            except Exception:
                pass
        if master is not None:
            try:
                master.update_idletasks()
            except Exception:
                pass
            try:
                master.destroy()
            except Exception:
                pass
        gc.collect()

    @staticmethod
    def _sample_pregame_adv() -> dict:
        return {
            "character": {"id": 1012, "short_name": "望月", "best_pos": "SF"},
            "borrow_combos": [],
            "pure_own_combos": [],
            "equip_icon_items": [],
            "hud_tip_markup": "",
            "pregame_card": {
                "char_id": 1012,
                "char_name": "望月",
                "pos_code": "SF",
                "pos_cn": "小前",
                "rows": [
                    {
                        "kind": "borrow",
                        "primary": True,
                        "badge_text": "借 33·优",
                        "badge_tone": "green",
                        "left_name": "百目鬼",
                        "left_score": 699,
                        "right_name": "稻叶",
                        "right_score": 624,
                        "right_is_borrow": True,
                        "friend": "流萤宝宝",
                        "superpower": "",
                    }
                ],
                "note_hint": "",
                "equip_items": [
                    {"id": 11004, "name": "支援口哨", "pref": "运", "icon_path": "", "active": True, "is_borrow": True},
                ],
                "formation_short": "1+1+1+1 均衡",
                "formation_tone": "neutral",
                "wish_short": "豪门 → 爽文 → 权谋",
                "is_generic_equip": False,
                "alerts": [],
            },
        }

    @unittest.skipUnless(win_diegetic_hud.PIL_AVAILABLE, "当前环境未安装 Pillow")
    def test_pregame_card_and_native_slot_pill_never_fallback_to_ribbon(self) -> None:
        master, hud = self._create_windows_hud_session()
        if master is None:
            return
        try:
            # 1) 启动待命态即走圆角贴纸胶囊，严禁退回旧三色彩带
            self.assertTrue(hud._using_pill_visual)
            self.assertTrue(hud._slot_pill_lbl.winfo_ismapped())
            self.assertFalse(hud._ribbon_frame.winfo_ismapped())
            self.assertEqual(hud.body_win.state(), "withdrawn")

            # 2) render_note_selection 与后续 refresh_scene_overlay 均保持 2× 贴纸卡且 body_win 隐藏
            hud.render_note_selection(self._sample_pregame_adv())
            master.update_idletasks()
            self.assertEqual(hud._active_view_mode, "initactor")
            self.assertTrue(hud._render_pregame_card_visual())
            self.assertTrue(hud._using_pill_visual)
            self.assertTrue(hud._slot_pill_lbl.winfo_ismapped())
            self.assertFalse(hud._ribbon_frame.winfo_ismapped())
            self.assertEqual(hud.body_win.state(), "withdrawn")

            hud.refresh_scene_overlay({"in_init_actor": True, "pre_edu_char_id": 1012})
            master.update_idletasks()
            self.assertTrue(hud._using_pill_visual)
            self.assertFalse(hud._ribbon_frame.winfo_ismapped())
            self.assertEqual(hud.body_win.state(), "withdrawn")

            # 3) 右键折叠选人卡为单行胶囊，依然走圆角贴纸渲染
            hud.collapsed = True
            self.assertTrue(hud._render_pregame_card_visual())
            hud.collapsed = False

            # 4) 进入训练态 ycjm01，顶栏走 _render_native_slot_pill 贴纸胶囊且无三色彩带
            st_train = {
                "in_init_actor": False,
                "main_char_id": 1012,
                "round": 5,
                "exp_round": 10,
                "round_type": 1,
                "ps": 85,
                "gold": 120,
                "props": {101: 600, 102: 600, 103: 600, 104: 600, 105: 600, 106: 600},
                "prop_max": {101: 1600, 102: 1600, 103: 1600, 104: 1600, 105: 1600, 106: 1600},
            }
            hud.refresh_scene_overlay(st_train)
            master.update_idletasks()
            self.assertEqual(hud._active_view_mode, "ycjm01")
            self.assertTrue(hud._render_native_slot_pill("05训｜首选投射"))
            self.assertTrue(hud._using_pill_visual)
            self.assertTrue(hud._slot_pill_lbl.winfo_ismapped())
            self.assertFalse(hud._ribbon_frame.winfo_ismapped())
            self.assertEqual(hud.body_win.state(), "withdrawn")
        finally:
            self._cleanup_windows_hud_session(master, hud)

    @unittest.skipUnless(win_diegetic_hud.PIL_AVAILABLE, "当前环境未安装 Pillow")
    def test_windows_hud_close_cleans_photos_and_bg_gc_safe(self) -> None:
        import gc
        import threading

        master, hud = self._create_windows_hud_session()
        if master is None:
            return
        try:
            hud.render_note_selection(self._sample_pregame_adv())
            master.update_idletasks()
            hud.close_cleanly(quit_main_loop=False)
            self.assertIsNone(hud._slot_pill_photo)
            self.assertIsNone(hud._header_avatar_photo)
            self.assertEqual(hud._equip_strip_photos, [])
            self.assertIsNone(hud.GLib._root)
            self.assertEqual(hud.GLib._jobs, set())
            self.assertIsNone(hud.Gtk._root)
        finally:
            self._cleanup_windows_hud_session(master, hud)

        worker_err: list[BaseException] = []

        def _bg_gc():
            try:
                gc.collect()
            except BaseException as exc:  # pragma: no cover
                worker_err.append(exc)

        t = threading.Thread(target=_bg_gc, daemon=True)
        t.start()
        t.join(timeout=5.0)
        self.assertEqual(worker_err, [])


class TestShopChecklistAndZeroNoiseHUD(unittest.TestCase):
    """商店底部逐件清单贴纸、水平居中排布防溢出、局内零实验/流派噪音与商店流平日透传回归。"""

    def test_store_checklist_semantics_buy_one_disappear_one_and_overflow_cap(self) -> None:
        import live_coach as lc

        # 1a) 恰好 5 种（max_slots + 1）时不浪费 1 格折叠成「其余｜还有1种」，直接展开第 ⑤ 枚
        items_5 = [
            {"kind": "stat", "name": "意识秘籍", "count": 2, "price": 30},
            {"kind": "stat", "name": "专属饮料", "count": 2, "price": 30},
            {"kind": "gamble_pot", "name": "怪味饮料+", "count": 1, "price": 10},
            {"kind": "stat", "name": "特调专属饮料++", "count": 1, "price": 100},
            {"kind": "stat", "name": "全能饮料++", "count": 1, "price": 120},
        ]
        cl_specs_5 = hud_badges._build_store_checklist_specs(items_5, rx=0.5, ry=0.918, max_slots=4)
        self.assertEqual(len(cl_specs_5), 5)
        self.assertEqual(
            [(sp["left"], sp["right"], sp["style"]) for sp in cl_specs_5],
            [
                ("①买×2", "意识秘籍 · 30金", "best"),
                ("②买×2", "专属饮料 · 30金", "shop"),
                ("③赌", "怪味饮料+ · 10金", "warn"),
                ("④买", "特调专属饮料++ · 100金", "shop"),
                ("⑤买", "全能饮料++ · 120金", "shop"),
            ],
        )

        # 1b) 语义分级与超 5 种收口（第 5 枚「其余｜还有N种」，N>=2）
        items_6 = [
            {"kind": "free_urgent", "name": "老板的赠礼(50金)", "count": 1, "price": 0},
            {"kind": "gamble_pot", "name": "怪味饮料+", "count": 1, "price": 40},
            {"kind": "backup_pot", "name": "精力饮料+", "count": 1, "price": 50},
            {"kind": "stat", "name": "投射秘籍", "count": 2, "price": 60},
            {"kind": "stat", "name": "防守秘籍", "count": 1, "price": 60},
            {"kind": "stat", "name": "运控秘籍", "count": 1, "price": 60},
        ]
        cl_specs = hud_badges._build_store_checklist_specs(items_6, rx=0.5, ry=0.918, max_slots=4)
        self.assertEqual(len(cl_specs), 5)
        self.assertEqual(
            [(sp["left"], sp["right"], sp["style"]) for sp in cl_specs],
            [
                ("①0金·速领", "老板的赠礼", "best"),
                ("②赌", "怪味饮料+ · 40金", "warn"),
                ("③备", "精力饮料+ · 50金", "second"),
                ("④买×2", "投射秘籍 · 60金", "shop"),
                ("其余", "还有2种", "muted"),
            ],
        )
        for sp in cl_specs:
            self.assertEqual(sp.get("row_group"), "store_checklist")
            self.assertAlmostEqual(sp["ry"], 0.918, places=3)
            self.assertNotIn("(50金)", sp["right"])

        # 2) 保体力线 + 买药 + 囤药颜色语义与顺序号
        cl_pot = hud_badges._build_store_checklist_specs([
            {"kind": "passive_pot", "name": "精力饮料", "count": 1, "price": 30, "passive_thresh": 55},
            {"kind": "potion", "name": "精力饮料+", "count": 1, "price": 50},
            {"kind": "restock_pot", "name": "精力饮料", "count": 2, "price": 30},
        ])
        self.assertEqual(
            [(sp["left"], sp["right"], sp["style"]) for sp in cl_pot],
            [
                ("①保55体", "精力饮料 · 30金", "warn"),
                ("②买药", "精力饮料+ · 50金", "shop"),
                ("③囤药×2", "精力饮料 · 30金", "shop"),
            ],
        )

        # 3) 模拟「买 1 件消 1 枚」：买完 1 件库存归 0 后贴纸即时消失、顶栏同步倒数至暂无必买
        st = lc.make_initial_state()
        st["round_type"] = 2
        st["exp_round"] = 20
        st["weekend_day"] = 2
        st["gold"] = 300
        st["store_items"] = [
            {"id": 1151, "num": 1, "price": 0},
            {"id": 1101, "num": 1, "price": 60},
            {"id": 1061, "num": 1, "price": 60},
        ]
        wk_adv = {
            "day_tag": "第3周·周日(2/2)",
            "recommended_shop_buys": [
                {"id": 1151, "count": 1, "cat": "free", "reason": "0金免费领"},
                {"id": 1101, "count": 1, "cat": "stat", "reason": "周末投资"},
                {"id": 1061, "count": 1, "cat": "stat", "reason": "周末投资"},
            ],
        }
        sp3, tr3 = hud_badges.build_badges_for_mode("store", st, last_wk_adv=wk_adv, store_item_catalog=lc.STORE_ITEM_CATALOG)
        self.assertEqual(tr3, "商店｜先领①老板的赠礼 · 共3件")
        self.assertEqual(len([s for s in sp3 if s.get("row_group") == "store_checklist"]), 3)
        self.assertLessEqual(len(tr3), 20)

        # 买完第 1 件（0金赠礼 num=0），下一件自动顶成 ①
        st["store_items"][0]["num"] = 0
        sp2, tr2 = hud_badges.build_badges_for_mode("store", st, last_wk_adv=wk_adv, store_item_catalog=lc.STORE_ITEM_CATALOG)
        self.assertEqual(tr2, "商店｜先买①意识秘籍 · 共2件")
        self.assertEqual(
            [(s["left"], s["right"]) for s in sp2 if s.get("row_group") == "store_checklist"],
            [("①买", "意识秘籍 · 60金"), ("②买", "弹跳秘籍 · 60金")],
        )

        # 全买完后清空贴纸、顶栏变为暂无必买
        st["store_items"][1]["num"] = 0
        st["store_items"][2]["num"] = 0
        sp0, tr0 = hud_badges.build_badges_for_mode("store", st, last_wk_adv=wk_adv, store_item_catalog=lc.STORE_ITEM_CATALOG)
        self.assertEqual(tr0, "商店｜暂无必买")
        self.assertEqual(sp0, [])

    def test_store_checklist_multi_count_weekday_and_weekend_shrink(self) -> None:
        import live_coach as lc

        # 1) 平日商店流货架有双库存属性书且预算充足：底部清单标「买×2」、右上微窗标「×2(总价金)」，买 1 件后自动缩回「买」
        store_strat = {
            "archetype": "store",
            "strategy_key": "store",
            "char_name": "测试",
            "rec_stats": [101, 102],
        }
        st_wd = lc.make_initial_state()
        st_wd["chapter_cfg_id"] = 5
        st_wd["round_type"] = 1
        st_wd["round"] = 10
        st_wd["exp_round"] = 10
        st_wd["ps"] = 130
        st_wd["gold"] = 800
        st_wd["props"] = {101: 500, 102: 500, 103: 400, 104: 400, 105: 400, 106: 400}
        st_wd["prop_max"] = {k: 1600 for k in range(101, 107)}
        st_wd["store_items"] = [
            {"id": 1072, "num": 2, "price": 100},  # 防守秘籍+
            {"id": 1091, "num": 2, "price": 60},   # 体能秘籍
        ]
        wd_items = lc.extract_weekday_shop_items(st_wd, scored_cmds=[], strategy=store_strat)
        by_id = {int(it["id"]): it for it in wd_items}
        self.assertEqual(by_id[1072]["count"], 2)
        self.assertEqual(by_id[1091]["count"], 2)

        badge_s = lc.extract_weekday_shop_badge(st_wd, scored_cmds=[], strategy=store_strat)
        self.assertIn("×2(200金)", badge_s)
        self.assertIn("×2(120金)", badge_s)

        sp_wd, tr_wd = hud_badges.build_badges_for_mode(
            "store",
            st_wd,
            strategy=store_strat,
            store_item_catalog=lc.STORE_ITEM_CATALOG,
            extract_weekday_shop_items_fn=lc.extract_weekday_shop_items,
        )
        cl_wd = [s for s in sp_wd if s.get("row_group") == "store_checklist"]
        self.assertEqual(tr_wd, "商店｜先买①防守秘籍+ · 共4件")
        self.assertEqual([s["left"] for s in cl_wd], ["①买×2", "②买×2"])

        # 玩家买掉 1 本防守秘籍+（库存 2 -> 1，金币 800 -> 700），贴纸即时从「买×2」缩为「买」
        st_wd["store_items"][0]["num"] = 1
        st_wd["gold"] = 700
        sp_wd_after, tr_wd_after = hud_badges.build_badges_for_mode(
            "store",
            st_wd,
            strategy=store_strat,
            store_item_catalog=lc.STORE_ITEM_CATALOG,
            extract_weekday_shop_items_fn=lc.extract_weekday_shop_items,
        )
        cl_wd_after = {s["right"].split(" · ")[0]: s["left"] for s in sp_wd_after if s.get("row_group") == "store_checklist"}
        self.assertEqual(tr_wd_after, "商店｜先买①防守秘籍+ · 共3件")
        self.assertEqual(cl_wd_after.get("防守秘籍+"), "①买")
        self.assertEqual(cl_wd_after.get("体能秘籍"), "②买×2")

        # 2) 周末推荐买 2 件，玩家先买 1 件（库存 2 -> 1）后，_filter_available_rec_buys 自动把 count 缩减为 1 且不污染原清单
        st_wk = lc.make_initial_state()
        st_wk["round_type"] = 2
        st_wk["exp_round"] = 20
        st_wk["weekend_day"] = 2
        st_wk["gold"] = 400
        st_wk["store_items"] = [{"id": 1072, "num": 2, "price": 100}]
        wk_adv = {
            "day_tag": "第3周·周日(2/2)",
            "recommended_shop_buys": [{"id": 1072, "count": 2, "cat": "stat", "reason": "周末投资"}],
        }
        sp_wk2, tr_wk2 = hud_badges.build_badges_for_mode("store", st_wk, last_wk_adv=wk_adv, store_item_catalog=lc.STORE_ITEM_CATALOG)
        self.assertEqual(tr_wk2, "商店｜先买①防守秘籍+ · 共2件")
        self.assertEqual([s["left"] for s in sp_wk2 if s.get("row_group") == "store_checklist"], ["①买×2"])

        st_wk["store_items"][0]["num"] = 1
        sp_wk1, tr_wk1 = hud_badges.build_badges_for_mode("store", st_wk, last_wk_adv=wk_adv, store_item_catalog=lc.STORE_ITEM_CATALOG)
        self.assertEqual(tr_wk1, "商店｜先买①防守秘籍+")
        self.assertEqual([s["left"] for s in sp_wk1 if s.get("row_group") == "store_checklist"], ["①买"])
        self.assertEqual(wk_adv["recommended_shop_buys"][0]["count"], 2)

    def test_layout_badge_row_positions_center_and_overflow_guard(self) -> None:
        # 1) 1920x1080 标准屏：3 枚居中对称、间距严格等于 gap_px、零重叠
        rect_1080 = (0, 0, 1920, 1080)
        sizes = [(180, 36), (220, 36), (200, 36)]
        boxes = hud_badges.layout_badge_row_positions(rect_1080, sizes, rx=0.5, ry=0.918, gap_px=12)
        self.assertEqual(len(boxes), 3)
        # 相邻净距严格 12px
        self.assertEqual(boxes[1][0] - (boxes[0][0] + boxes[0][2]), 12)
        self.assertEqual(boxes[2][0] - (boxes[1][0] + boxes[1][2]), 12)
        # 整体水平居中于 960
        row_center = (boxes[0][0] + (boxes[-1][0] + boxes[-1][2])) / 2.0
        self.assertLessEqual(abs(row_center - 960.0), 1.0)
        # 全部落在 ry=0.918 底部留白带
        for tx, ty, pw, ph in boxes:
            self.assertGreaterEqual(tx, 0)
            self.assertLessEqual(tx + pw, 1920)
            self.assertLessEqual(abs((ty + ph / 2.0) - 1080 * 0.918), 2.0)

        # 2) 极端窄屏 (480x270) 放 5 枚宽贴纸：严守内容盒左右边界零溢出
        rect_narrow = (100, 50, 480, 270)
        wide_sizes = [(150, 30)] * 5
        boxes_narrow = hud_badges.layout_badge_row_positions(rect_narrow, wide_sizes, rx=0.5, ry=0.918, gap_px=10)
        self.assertEqual(len(boxes_narrow), 5)
        for tx, ty, pw, ph in boxes_narrow:
            self.assertGreaterEqual(tx, 100)
            self.assertLessEqual(tx + pw, 100 + 480)
            self.assertGreaterEqual(ty, 50)
            self.assertLessEqual(ty + ph, 50 + 270)

        # 3) Win32BadgePool.apply_specs 端到端 Pillow 渲染 row_group 零重叠居中
        if win_diegetic_hud.PIL_AVAILABLE:
            pool = win_diegetic_hud.Win32BadgePool(size=8)
            cl_specs = hud_badges._build_store_checklist_specs([
                {"kind": "free", "name": "老板的赠礼", "count": 1, "price": 0},
                {"kind": "gamble_pot", "name": "怪味饮料+", "count": 1, "price": 40},
                {"kind": "backup_pot", "name": "精力饮料+", "count": 1, "price": 50},
                {"kind": "stat", "name": "投射秘籍+", "count": 1, "price": 100},
            ])
            rendered_boxes = pool.apply_specs(cl_specs, (0, 0, 1920, 1080), dpi_scale=1.0)
            self.assertEqual(len(rendered_boxes), 4)
            for i in range(len(rendered_boxes) - 1):
                self.assertGreater(
                    rendered_boxes[i + 1][0],
                    rendered_boxes[i][0] + rendered_boxes[i][2],
                    f"第 {i} 与 {i + 1} 枚底部清单贴纸重叠: {rendered_boxes}",
                )
            mid = (rendered_boxes[0][0] + rendered_boxes[-1][0] + rendered_boxes[-1][2]) / 2.0
            self.assertLessEqual(abs(mid - 960.0), 2.0)

    def test_in_game_hud_zero_archetype_and_experimental_noise(self) -> None:
        import hud_controller_base as hcb
        import live_coach as lc

        st = lc.make_initial_state()
        st["round"] = 8
        st["exp_round"] = 10
        st["round_type"] = 1
        st["ps"] = 90
        st["gold"] = 260
        st["store_items"] = [{"id": 1061, "num": 1, "price": 40}]

        for key, exp_name in (("store_flow", ""), ("gacha_flow", "扭蛋流"), ("minigame_flow", "小游戏流")):
            strat = lc.load_strategy(key)
            # 控制台保留识别能力（商店流已转正返回空串，扭蛋/小游戏流保留实验版短名）
            self.assertEqual(hud_badges.get_experimental_strategy_label(strat), exp_name)
            # 局内全视图模式零流派/实验版噪音
            for mode in ("ycjm01", "ycjm02", "store"):
                specs, trough = hud_badges.build_badges_for_mode(
                    mode, st, strategy=strat, last_turn_scored=[], store_item_catalog=lc.STORE_ITEM_CATALOG
                )
                flat = trough + " " + " ".join(f"{s.get('left')} {s.get('right')}" for s in specs)
                for bad in ("实验版", "🧪", "商店流", "扭蛋流", "小游戏流"):
                    self.assertNotIn(bad, flat, f"局内 {mode} ({key}) 不应出现 {bad}: {flat}")

        # 控制器实验提示恒返回空串
        ctrl = hcb.HUDControllerBase()
        ctrl.strategy = lc.load_strategy("store_flow")
        self.assertEqual(ctrl._experimental_strategy_tip_markup(), "")

    def test_weekday_store_flow_strategy_passthrough_and_linux_slot_cleanup(self) -> None:
        import linux_diegetic_hud as ldh
        import live_coach as lc

        store_strat = lc.load_strategy("store_flow")
        train_strat = lc.load_strategy("training_flow")

        st = lc.make_initial_state()
        st["main_char_id"] = 1002
        st["teammate_char_ids"] = [1045, 1011, 1006, 1037]
        st["char_talents"] = {1045: {104501: 5}, 1011: {101101: 5}, 1006: {100601: 5}}
        st["exp_round"] = 10
        st["round"] = 7
        st["round_type"] = 1
        st["ps"] = 98
        st["gold"] = 360
        st["store_spent_gold"] = 320
        st["store_items"] = [
            {"id": 1061, "num": 1, "price": 40},
            {"id": 30001, "num": 1, "price": 30},
        ]

        # 1) 商店流平日：ycjm01 与 store 正确透传 strategy，推出白神30金特供与低价弹跳秘籍
        sp_01_st, _ = hud_badges.build_badges_for_mode("ycjm01", st, strategy=store_strat, last_turn_scored=[])
        flat_01_st = " ".join(f"{s.get('left')} {s.get('right')}" for s in sp_01_st)
        self.assertIn("白神超强力商品#30001", flat_01_st)

        sp_store_st, tr_store_st = hud_badges.build_badges_for_mode("store", st, strategy=store_strat, last_turn_scored=[])
        cl_st = [s for s in sp_store_st if s.get("row_group") == "store_checklist"]
        self.assertGreaterEqual(len(cl_st), 2, f"商店流平日进店应透传 strategy 列出底部逐件贴纸: {sp_store_st}")
        self.assertTrue(tr_store_st.startswith("商店｜先买①"))

        # 2) 同局切回训练流：不推平日属性货
        sp_store_tr, tr_store_tr = hud_badges.build_badges_for_mode("store", st, strategy=train_strat, last_turn_scored=[])
        self.assertEqual(tr_store_tr, "商店｜暂无必买")
        self.assertEqual(sp_store_tr, [])

        # 3) 周末路线与购物明细解耦（含经典卡片与两天连招）
        simp1 = hud_badges.simplify_weekend_route_for_display(
            "🛒投射秘籍+(100金·实+20) + 🛒防守秘籍(60金) + 💼重度打工(-25体+140金)",
            rec_buys=[
                {"id": 1022, "count": 1, "cat": "stat"},
                {"id": 1081, "count": 1, "cat": "stat"},
            ],
            catalog=lc.STORE_ITEM_CATALOG,
            strip_emoji=False,
        )
        self.assertEqual(simp1, "💼重度打工(-25体+140金) · 逛店(2件)")

        simp2 = hud_badges.simplify_weekend_route_for_display(
            "①周六 🛒投射秘籍+(100金) + 💼重度打工 ➔ ②周日 🛒精力饮料+(50金) + 🎰抽盲盒",
            rec_buys=[{"id": 1022, "count": 1, "cat": "stat"}],
            catalog=lc.STORE_ITEM_CATALOG,
            strip_emoji=True,
        )
        self.assertEqual(simp2, "①周六 💼重度打工(逛店1件) ➔ ②周日 先逛店 → 🎰抽盲盒")

        # 4) Linux 顶栏 Emoji 清理与安全截断
        cleaned_em = ldh.FloatingHUD._strip_slot_emoji("🛍️ 投射秘籍+ ➔ 💼打工")
        self.assertEqual(cleaned_em, " 投射秘籍+ → 打工")
        self.assertEqual(hud_badges.truncate_badge_label("抽扭蛋【彩蛋】(120金)", 12), "抽扭蛋【彩蛋】")

    def test_sunday_shop_before_action_except_week1(self) -> None:
        """除第1周跨周日不刷店外，周日与R48末周购买建议永远排在建筑行为前；周六与平日外出保持行动置顶。"""
        import coach_catalogs
        import live_coach as lc

        # 1) 雪原第 5 周周日单件购物（复现截图场景）：先买体能秘籍 → 抽扭蛋...
        st_w5_sun = lc.make_initial_state()
        st_w5_sun["chapter_cfg_id"] = 6
        st_w5_sun["round_type"] = 2
        st_w5_sun["exp_round"] = 35
        st_w5_sun["weekend_day"] = 2
        st_w5_sun["gold"] = 260
        st_w5_sun["store_items"] = [{"id": 31035, "num": 1, "price": 60}]
        wk_w5_sun = {
            "day_tag": "第5周·周日(2/2)",
            "wk_day": 2,
            "is_two_day_plan": False,
            "best_ev": 195.0,
            "best_act": (12, 17),
            "best_compact": "🛒体能秘籍(60金) + 🎰抽扭蛋【体能+72(+18)·2】(100金)",
            "recommended_shop_buys": [{"id": 31035, "count": 1, "cat": "stat", "reason": "周末投资(+20体能)"}],
        }
        _, tr_w5_sun = hud_badges.build_badges_for_mode(
            "weekend_main",
            st_w5_sun,
            last_wk_adv=wk_w5_sun,
            store_item_catalog=coach_catalogs.BLIZZARD_STORE_ITEM_CATALOG,
        )
        self.assertEqual(tr_w5_sun, "第5周·周日｜先买体能秘籍 → 🎰抽扭蛋【体能+72(+18)·2】(100金)")

        # 2) 第 1 周周日例外（store_id=8 跨周日保留至下周二不刷店）：不强行前置，且下周一后置买法保持原样
        st_w1_sun = lc.make_initial_state()
        st_w1_sun["round_type"] = 2
        st_w1_sun["exp_round"] = 7
        st_w1_sun["weekend_day"] = 2
        st_w1_sun["gold"] = 200
        st_w1_sun["store_items"] = [{"id": 1091, "num": 1, "price": 60}]
        wk_w1_sun = {
            "day_tag": "第1周·周日(2/2)",
            "wk_day": 2,
            "is_two_day_plan": False,
            "best_ev": 130.0,
            "best_act": (6, 17),
            "best_compact": "🛒体能秘籍(60金) + 🎰抽扭蛋【体能+72(+18)·2】(100金)",
            "recommended_shop_buys": [{"id": 1091, "count": 1, "cat": "stat", "reason": "周末投资"}],
        }
        _, tr_w1_sun = hud_badges.build_badges_for_mode(
            "weekend_main",
            st_w1_sun,
            last_wk_adv=wk_w1_sun,
            store_item_catalog=lc.STORE_ITEM_CATALOG,
        )
        self.assertEqual(tr_w1_sun, "第1周·周日｜🎰抽扭蛋【体能+72(+18)·2】(100金) · 买体能秘籍")

        wk_w1_post = dict(
            wk_w1_sun,
            best_act=(8, 20),
            best_compact="💼重度打工(-25体+140金) + 下周一🛒全器材熟练度(100金)",
            recommended_shop_buys=[],
        )
        specs_w1_post, tr_w1_post = hud_badges.build_badges_for_mode(
            "weekend_main",
            st_w1_sun,
            last_wk_adv=wk_w1_post,
            store_item_catalog=lc.STORE_ITEM_CATALOG,
        )
        self.assertEqual(tr_w1_post, "第1周·周日｜💼重度打工(-25体+140金) + 下周一全器材熟练度(100金)")
        shop_pill_w1_post = next(sp for sp in specs_w1_post if sp.get("left") == "商店")
        self.assertEqual(shop_pill_w1_post["right"], "留周一买")
        self.assertEqual(shop_pill_w1_post["style"], "muted")
        self.assertEqual(hud_badges._extract_weekend_shop_badge_text(wk_w1_post), "")

        # 回归：W1 周日延后到下周一领白神特制饮料(+70体) / R48 延后到决赛前清仓，严禁误弹当日可买绿标或被 '+' 截出半截左括号，
        # 同时将 muted 商店胶囊与进店顶栏明确标为「留周一买 / 留决赛前买」，避免与顶栏延后购物文案看似冲突
        wk_w1_shira_defer = dict(
            wk_w1_sun,
            best_act=(10, 105),
            best_compact="🔨重打工(-25体+110+30金) + 下周一🛒白神特制饮料(+70体)",
            recommended_shop_buys=[],
            hud_shop_tip="",
            hud_free_tip="",
        )
        specs_shira_defer, _ = hud_badges.build_badges_for_mode(
            "weekend_main",
            st_w1_sun,
            last_wk_adv=wk_w1_shira_defer,
            store_item_catalog=lc.STORE_ITEM_CATALOG,
        )
        shop_pill_shira = next(sp for sp in specs_shira_defer if sp.get("left") == "商店")
        self.assertEqual(shop_pill_shira["right"], "留周一买")
        self.assertEqual(shop_pill_shira["style"], "muted")
        self.assertEqual(hud_badges._extract_weekend_shop_badge_text(wk_w1_shira_defer), "")
        _, store_tr_w1_defer = hud_badges.build_badges_for_mode(
            "store",
            st_w1_sun,
            last_wk_adv=wk_w1_shira_defer,
            store_item_catalog=lc.STORE_ITEM_CATALOG,
        )
        self.assertEqual(store_tr_w1_defer, "商店｜留周一买")

        wk_r48_defer = dict(
            wk_w1_sun,
            best_compact="🔨重打工(-25体+110+30金) + 决赛前🛒体能秘籍+(60金)",
            recommended_shop_buys=[],
            hud_shop_tip="",
            hud_free_tip="",
        )
        self.assertEqual(hud_badges._extract_weekend_shop_badge_text(wk_r48_defer), "")
        specs_r48_defer, _ = hud_badges.build_badges_for_mode(
            "weekend_main",
            st_w1_sun,
            last_wk_adv=wk_r48_defer,
            store_item_catalog=lc.STORE_ITEM_CATALOG,
        )
        shop_pill_r48 = next(sp for sp in specs_r48_defer if sp.get("left") == "商店")
        self.assertEqual(shop_pill_r48["right"], "留决赛前买")
        self.assertEqual(shop_pill_r48["style"], "muted")
        _, store_tr_r48_defer = hud_badges.build_badges_for_mode(
            "store",
            st_w1_sun,
            last_wk_adv=wk_r48_defer,
            store_item_catalog=lc.STORE_ITEM_CATALOG,
        )
        self.assertEqual(store_tr_r48_defer, "商店｜留决赛前买")

        # 回归：决赛前尾段含「盲盒三明治」时，严禁误命中「盲盒」行动词把「重打工 + 决赛前...」拆反为「先逛店 → 决赛前...」
        raw_r48_blindbox = (
            "🔨重打工(-25体+180+50金) + 决赛前🛒特调专属饮料+(随机推+78·实均+39)"
            "+盲盒三明治(随机+68·实均+34·加成+73%)+岚山补货"
        )
        self.assertEqual(hud_badges._extract_weekend_single_action_tail(raw_r48_blindbox), ("", raw_r48_blindbox))
        st_ch6_r48 = dict(st_w1_sun, chapter_cfg_id=6, exp_round=48, round_type=2, weekend_day=1)
        simp_r48_bb = hud_badges.simplify_weekend_route_for_display(
            raw_r48_blindbox,
            rec_buys=[],
            catalog=lc.STORE_ITEM_CATALOG,
            state=st_ch6_r48,
            wk={"day_tag": "第7周(末周)·周六(仅1动·无周日)", "wk_day": 1},
            strip_emoji=True,
        )
        self.assertIn("重打工", simp_r48_bb.split(" + ")[0], f"不得拆反成先逛店: {simp_r48_bb}")
        self.assertNotIn("先逛店", simp_r48_bb)

        # 回归：当步前置确实包含带 '(+20体)' 的药水时，兜底正则不得在 '+' 处截断留半截左括号
        wk_cur_pot = dict(
            wk_w1_sun,
            best_compact="🛒精力饮料(+20体) + 🔨重打工(-25体+110+30金) + 下周一🛒白神特制饮料(+70体)",
            recommended_shop_buys=[],
            hud_shop_tip="",
            hud_free_tip="",
        )
        self.assertEqual(hud_badges._extract_weekend_shop_badge_text(wk_cur_pot), "精力饮料(+20体)")

        # 3) 第 5 周周六（非末周）：单步保持核心行动置顶；两天连招仅②周日段购物前置
        st_w5_sat = lc.make_initial_state()
        st_w5_sat["round_type"] = 2
        st_w5_sat["exp_round"] = 34
        st_w5_sat["weekend_day"] = 1
        st_w5_sat["store_items"] = [{"id": 1091, "num": 1, "price": 60}]
        wk_w5_sat = {"day_tag": "第5周·周六(1/2)", "wk_day": 1}
        simp_sat = hud_badges.simplify_weekend_route_for_display(
            "🛒体能秘籍(60金) + 🎰抽扭蛋【体能+72】(100金)",
            rec_buys=[{"id": 1091, "count": 1, "cat": "stat"}],
            catalog=lc.STORE_ITEM_CATALOG,
            state=st_w5_sat,
            wk=wk_w5_sat,
            strip_emoji=True,
        )
        self.assertEqual(simp_sat, "🎰抽扭蛋【体能+72】(100金) · 买体能秘籍")

        # 第 1 周两天连招：②周日段也遵循第 1 周例外
        st_w1_sat = lc.make_initial_state()
        st_w1_sat["round_type"] = 2
        st_w1_sat["exp_round"] = 6
        st_w1_sat["weekend_day"] = 1
        simp_w1_two = hud_badges.simplify_weekend_route_for_display(
            "①周六 🛒投射秘籍+(100金) + 💼重度打工 ➔ ②周日 🛒精力饮料+(50金) + 🎰抽盲盒",
            rec_buys=[{"id": 1022, "count": 1, "cat": "stat"}],
            catalog=lc.STORE_ITEM_CATALOG,
            state=st_w1_sat,
            wk={"day_tag": "第1周·周六(1/2)", "wk_day": 1},
            strip_emoji=True,
        )
        self.assertEqual(simp_w1_two, "①周六 💼重度打工(逛店1件) ➔ ②周日 🎰抽盲盒(先逛店)")

        # 4) 第 7 周末周 R48 单动（执行完直接毕业无法再买）：购物必须置前
        st_r48 = lc.make_initial_state()
        st_r48["round_type"] = 2
        st_r48["exp_round"] = 48
        st_r48["weekend_day"] = 1
        st_r48["store_items"] = [{"id": 1091, "num": 1, "price": 60}]
        simp_r48 = hud_badges.simplify_weekend_route_for_display(
            "🛒体能秘籍(60金) + 🎰抽扭蛋【投射+100】(120金)",
            rec_buys=[{"id": 1091, "count": 1, "cat": "stat"}],
            catalog=lc.STORE_ITEM_CATALOG,
            state=st_r48,
            wk={"day_tag": "第7周(末周)·周六(仅1动·无周日)", "wk_day": 1},
            strip_emoji=True,
        )
        self.assertEqual(simp_r48, "先买体能秘籍 → 🎰抽扭蛋【投射+100】(120金)")

        # 5) 野上平日额外出行（不刷店）：保持核心行动置顶
        st_wd_out = lc.make_initial_state()
        st_wd_out["round_type"] = 1
        st_wd_out["exp_round"] = 17
        st_wd_out["weekend_day"] = 0
        st_wd_out["store_items"] = [{"id": 1091, "num": 1, "price": 60}]
        simp_wd_out = hud_badges.simplify_weekend_route_for_display(
            "🛒体能秘籍(60金) + 🎰抽扭蛋【投射+100】(120金)",
            rec_buys=[{"id": 1091, "count": 1, "cat": "stat"}],
            catalog=lc.STORE_ITEM_CATALOG,
            state=st_wd_out,
            wk={"day_tag": "第3周·野上额外出行", "wk_day": 2, "is_weekday_outing": True},
            strip_emoji=True,
        )
        self.assertEqual(simp_wd_out, "🎰抽扭蛋【投射+100】(120金) · 买体能秘籍")

    def test_linux_cairo_pregame_card_hierarchy_and_reveal_guard(self) -> None:
        """验证 Linux 原生 Cairo 选人配装卡片字号层级（主角名 > 蓝标、器材清晰）及主窗首帧防黑框守卫。"""
        import linux_diegetic_hud as ldh

        try:
            import cairo
            import gi
            gi.require_version("Pango", "1.0")
            gi.require_version("PangoCairo", "1.0")
            from gi.repository import Pango, PangoCairo
        except Exception:
            self.skipTest("Cairo / PangoCairo 未就绪，跳过 Linux Cairo 渲染验收")

        card = {
            "char_id": 1013,
            "char_name": "百目鬼",
            "pos_code": "SF",
            "pos_cn": "小前",
            "rows": [
                {
                    "kind": "borrow",
                    "primary": True,
                    "badge_text": "借 40·优",
                    "badge_tone": "orange",
                    "left_name": "早濑",
                    "left_score": 517,
                    "right_name": "榎本",
                    "right_score": 784,
                    "right_is_borrow": True,
                    "borrow_source": "协",
                    "friend": "鸠鸠呀",
                    "superpower": "超能力 1★+3★",
                },
                {
                    "kind": "own",
                    "primary": False,
                    "badge_text": "自 30·优",
                    "badge_tone": "soft_blue",
                    "left_name": "远野",
                    "left_score": 587,
                    "right_name": "希雅",
                    "right_score": 612,
                    "right_is_borrow": False,
                    "friend": "",
                    "superpower": "超能力 2★+3★",
                },
            ],
            "note_hint": "",
            "equip_items": [
                {"id": 11010, "name": "薪火之灯", "pref": "协", "icon_path": "", "active": True, "is_borrow": False},
                {"id": 32003, "name": "起跳之星", "pref": "弹", "icon_path": "", "active": True, "is_borrow": False},
                {"id": 31003, "name": "一砖入魂", "pref": "投", "icon_path": "", "active": True, "is_borrow": True},
            ],
            "formation_short": "3+1 极攻",
            "formation_tone": "green",
            "wish_short": "豪门 → 爽文 → 权谋",
            "is_generic_equip": False,
            "alerts": [{"tone": "amber", "text": "轮休：高级跳绳（金技不适配）"}],
        }
        lay = ldh.measure_pregame_card_cairo(
            cairo, Pango, PangoCairo, card, gh=1372, focus_badge="◆ 投射", drag_status=""
        )
        self.assertGreater(lay["win_w"], 420)
        self.assertGreater(lay["win_h"], 140)
        # 核心视觉层级守卫：主角名字高必须严格大于克制蓝标「选人配装」，杜绝头重脚轻
        self.assertGreater(lay["nh"], lay["th"])
        self.assertEqual(len(lay["measured_rows"]), 2)
        self.assertEqual(len(lay["measured_eqs"]), 3)
        # 借用渠道清晰展示 [协会] 且底栏彻底移除过时的「阵型」与选人期「星愿」文案
        self.assertIn("[协会]", lay["measured_rows"][0]["main_mk"])
        self.assertIn("#B45309", lay["measured_rows"][0]["main_mk"])
        self.assertNotIn("阵型", lay["foot_mk"])
        self.assertNotIn("星愿", lay["foot_mk"])

        card_friend = copy.deepcopy(card)
        card_friend["rows"][0]["borrow_source"] = "友"
        card_friend["wish_short"] = "豪门 → 爽文 → 权谋"
        card_friend["alerts"] = []
        lay_f = ldh.measure_pregame_card_cairo(
            cairo, Pango, PangoCairo, card_friend, gh=1372, focus_badge="◆ 投射", drag_status=""
        )
        self.assertIn("[好友]", lay_f["measured_rows"][0]["main_mk"])
        self.assertIn("#047857", lay_f["measured_rows"][0]["main_mk"])
        self.assertNotIn("星愿", lay_f["foot_mk"])
        self.assertFalse(lay_f["has_footer"])

        surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, lay["win_w"], lay["win_h"])
        cr = cairo.Context(surf)
        ldh.draw_pregame_card_cairo(cr, cairo, None, PangoCairo, lay)
        # 卡片中心像素不透明（奶白底板已绘制），四角保留透明抗锯齿外沿
        surf.flush()
        data = bytes(surf.get_data())
        stride = surf.get_stride()
        mid_off = (lay["win_h"] // 2) * stride + (lay["win_w"] // 2) * 4
        self.assertGreater(data[mid_off + 3], 240)

        # 验证主窗防黑框守卫：_on_note_selection_before_render 绝不提前 refresh_markup=True 亮出旧框
        calls: list[tuple] = []
        stub = ldh.FloatingHUD.__new__(ldh.FloatingHUD)
        stub.hud_config = {"recommendations": {"note": True}}
        stub._set_scene_hidden = lambda hidden, refresh_markup=True: calls.append((hidden, refresh_markup))
        stub.hide_all_badges = lambda: None
        stub._cancel_deferred_hide = lambda: None
        self.assertTrue(stub._on_note_selection_before_render({}, "", ""))
        self.assertEqual(calls, [(False, False)])

    def test_store_checklist_item_rarity_colors_and_cache_isolation(self) -> None:
        """商店道具贴纸按游戏内蓝/紫/金品质着色（方案 A：右半边统一奶白底 + 底部细彩条 + 品阶深色商品名），全目录覆盖且双端缓存隔离。"""
        import coach_catalogs
        import dashboard_server as ds

        # 1) 雪原内联回退表与全量目录的 ppa_bucket / rarity 100% 同步防漂移，且全部 31xxx 均有合法品质
        blz = coach_catalogs.BLIZZARD_STORE_ITEM_CATALOG
        fb = hud_badges.BLIZZARD_STORE_ITEM_FALLBACK
        self.assertEqual(set(blz.keys()), set(fb.keys()))
        st_blz = {"chapter_cfg_id": 6}
        for iid, meta in blz.items():
            self.assertEqual(
                fb[iid].get("ppa_bucket"),
                meta.get("ppa_bucket"),
                f"BLIZZARD_STORE_ITEM_FALLBACK[{iid}] ppa_bucket 与 coach_catalogs 漂移",
            )
            self.assertEqual(
                fb[iid].get("rarity"),
                meta.get("rarity"),
                f"BLIZZARD_STORE_ITEM_FALLBACK[{iid}] rarity 与 coach_catalogs 漂移",
            )
            self.assertIn(
                hud_badges.resolve_store_item_rarity(iid, catalog=blz, state=st_blz),
                ("blue", "purple", "gold", "rainbow"),
                f"雪原商店道具 {iid} ({meta.get('name')}) 缺失品质映射",
            )

        # 老剧本全量目录同样无漏项
        st_ch5 = {"chapter_cfg_id": 5}
        for iid, meta in coach_catalogs.STORE_ITEM_CATALOG.items():
            self.assertIn(
                hud_badges.resolve_store_item_rarity(iid, catalog=coach_catalogs.STORE_ITEM_CATALOG, state=st_ch5),
                ("blue", "purple", "gold", "rainbow"),
                f"老剧本商店道具 {iid} ({meta.get('name')}) 缺失品质映射",
            )

        # 2) 品质解析抽检：含属性书、体力饮料、免费赠礼、教科书、Buff，且无 ID 跨档同名仍保持空串不瞎猜
        self.assertEqual(hud_badges.resolve_store_item_rarity(31035, state=st_blz), "blue")
        self.assertEqual(hud_badges.resolve_store_item_rarity(31036, state=st_blz), "purple")
        self.assertEqual(hud_badges.resolve_store_item_rarity(31037, state=st_blz), "gold")
        self.assertEqual(hud_badges.resolve_store_item_rarity(31000, state=st_blz), "blue")
        self.assertEqual(hud_badges.resolve_store_item_rarity(31001, state=st_blz), "purple")
        self.assertEqual(hud_badges.resolve_store_item_rarity(31002, state=st_blz), "gold")
        self.assertEqual(hud_badges.resolve_store_item_rarity(31056, state=st_blz), "purple")
        self.assertEqual(hud_badges.resolve_store_item_rarity(31057, state=st_blz), "gold")
        self.assertEqual(hud_badges.resolve_store_item_rarity(31060, state=st_blz), "purple")
        self.assertEqual(hud_badges.resolve_store_item_rarity(31080, state=st_blz), "purple")
        self.assertEqual(hud_badges.resolve_store_item_rarity(31081, state=st_blz), "gold")
        self.assertEqual(hud_badges.resolve_store_item_rarity(31053, state=st_blz), "purple")
        self.assertEqual(hud_badges.resolve_store_item_rarity(31054, state=st_blz), "gold")
        self.assertEqual(hud_badges.resolve_store_item_rarity(31223, state=st_blz), "purple")
        self.assertEqual(hud_badges.resolve_store_item_rarity(31224, state=st_blz), "gold")
        # 老剧本实锤复用与双写法兼容
        self.assertEqual(
            hud_badges.resolve_store_item_rarity(1002, catalog=coach_catalogs.STORE_ITEM_CATALOG),
            "purple",
        )
        self.assertEqual(hud_badges.resolve_store_item_rarity(0, name="老板的馈赠", state=st_blz), "purple")
        self.assertEqual(hud_badges.resolve_store_item_rarity(0, name="神秘补给箱", state=st_blz), "")
        self.assertEqual(hud_badges.resolve_store_item_rarity(99999, name="未知道具++", state=st_blz), "")

        # 3) _build_store_checklist_specs 保留 right 纯文本并挂 item_rarity，左侧 style 顺序语义不变
        specs = hud_badges._build_store_checklist_specs(
            [
                {"id": 31037, "name": "体能秘籍++", "kind": "stat", "price": 130, "count": 1},
                {"id": 31001, "name": "精力饮料+", "kind": "pot", "price": 20, "count": 1},
                {"id": 31035, "name": "体能秘籍", "kind": "stat", "price": 60, "count": 1},
                {"id": 31060, "name": "怪味饮料+", "kind": "gamble_pot", "price": 40, "count": 1},
            ],
            state=st_blz,
        )
        self.assertEqual([sp["style"] for sp in specs], ["best", "shop", "shop", "warn"])
        self.assertEqual([sp.get("item_rarity") for sp in specs], ["gold", "purple", "blue", "purple"])
        self.assertEqual(specs[0]["right"], "体能秘籍++ · 130金")

        # 4) resolve_badge_markups 正确分色商品名与价格/策略后缀
        _, rm_gold = hud_badges.resolve_badge_markups(
            left_markup="①买", right_markup="体能秘籍++ · 130金", style_key="best", item_rarity="gold"
        )
        self.assertIn(hud_badges.STORE_ITEM_RARITY_PALETTES["gold"]["name_fg"], rm_gold)
        self.assertIn(hud_badges.STORE_ITEM_RARITY_PALETTES["gold"]["meta_fg"], rm_gold)
        _, rm_gamble = hud_badges.resolve_badge_markups(
            left_markup="②赌药", right_markup="怪味饮料+·中重/未中轻", style_key="warn", item_rarity="purple"
        )
        self.assertIn(hud_badges.STORE_ITEM_RARITY_PALETTES["purple"]["name_fg"], rm_gamble)
        self.assertIn(hud_badges.STORE_ITEM_RARITY_PALETTES["purple"]["meta_fg"], rm_gamble)

        # 5) Win 渲染缓存键隔离 item_rarity：右半边保持统一奶白底，底部细彩条按蓝/紫/金显著区分
        win_diegetic_hud.clear_render_caches()
        base_sp = {"left": "②买", "right": "测试道具 · 60金", "style": "shop", "tail": False}
        im_plain = win_diegetic_hud.render_badge_rgba(base_sp, dpi_scale=1.0, gh=1080)
        im_blue = win_diegetic_hud.render_badge_rgba(dict(base_sp, item_rarity="blue"), dpi_scale=1.0, gh=1080)
        im_purple = win_diegetic_hud.render_badge_rgba(dict(base_sp, item_rarity="purple"), dpi_scale=1.0, gh=1080)
        im_gold = win_diegetic_hud.render_badge_rgba(dict(base_sp, item_rarity="gold"), dpi_scale=1.0, gh=1080)
        self.assertIsNot(im_plain, im_blue)
        self.assertIsNot(im_blue, im_purple)
        self.assertIsNot(im_purple, im_gold)

        # 右侧顶部留白区统一保持纯奶白底（不染蓝/紫/黄与左侧撞色）
        for lbl, im in (("plain", im_plain), ("blue", im_blue), ("purple", im_purple), ("gold", im_gold)):
            w, h = im.size
            bg_px = im.getpixel((int(w * 0.72), 6))
            self.assertGreaterEqual(min(bg_px[:3]), 240, f"{lbl} 右侧顶底应为统一奶白: {bg_px}")
            self.assertLessEqual(max(bg_px[:3]) - min(bg_px[:3]), 12, f"{lbl} 右侧顶底不应染色: {bg_px}")

        # 采样右侧底边彩条区（紧贴底描边内侧），校验蓝/紫/金主导色通道
        def _sample_bottom_bar(im):
            w, h = im.size
            # 从底部向上避开阴影与 1.5px 描边，找到饱和度最高的一行彩条像素
            x = int(w * 0.72)
            best = (0, 0, 0, 0)
            best_sat = -1
            for y in range(max(0, h - 12), h - 2):
                px = im.getpixel((x, y))
                sat = max(px[:3]) - min(px[:3])
                if sat > best_sat:
                    best_sat = sat
                    best = px
            return best

        bar_b = _sample_bottom_bar(im_blue)
        bar_p = _sample_bottom_bar(im_purple)
        bar_g = _sample_bottom_bar(im_gold)
        self.assertGreater(bar_b[2], bar_b[0] + 60, f"蓝档底边彩条应偏天蓝: {bar_b}")
        self.assertGreater(bar_p[2], bar_p[1] + 60, f"紫档底边彩条应偏紫: {bar_p}")
        self.assertGreater(bar_g[0], bar_g[2] + 80, f"金档底边彩条应偏琥珀金: {bar_g}")

        # 6) 作战室实时商店货架透出 rarity 字段（含精力饮料等非属性道具）
        live_items, _ = ds._build_live_shop_and_gasha(
            {
                "chapter_cfg_id": 6,
                "store_items": [
                    {"id": 31035, "num": 1, "price": 60},
                    {"id": 31001, "num": 1, "price": 20},
                    {"id": 31037, "num": 1, "price": 130},
                    {"id": 31056, "num": 1, "price": 0},
                ],
            }
        )
        self.assertEqual([x["rarity"] for x in live_items], ["blue", "purple", "gold", "purple"])

    def test_capped_stat_manual_empty_shop_hint_sync(self):
        """货架存在买得起且对应单维已顶满的秘籍时，商店内外空栏胶囊与进店顶栏应同步提示「X已满·暂无必买」。"""
        import live_coach as lc

        st_r48 = {
            "chapter_cfg_id": 6,
            "exp_round": 48,
            "round_type": 2,
            "weekend_day": 1,
            "gold": 269,
            "stamina": 76,
            "stamina_max": 100,
            "props": {101: 2001, 102: 2561, 103: 2742, 104: 2337, 105: 2330, 106: 1454},
            "prop_max": {101: 2262, 102: 2855, 103: 2742, 104: 3013, 105: 2330, 106: 2365},
            "store_items": [
                {"id": 31027, "num": 2, "price": 30},  # 防守秘籍（防守已满，买得起）
                {"id": 31000, "num": 2, "price": 0},   # 精力饮料
                {"id": 31061, "num": 1, "price": 20},  # 怪味饮料++
            ],
        }
        wk_idle = {
            "best_act": (3, 6),
            "best_compact": "🎮街机【意识·普通(实+63)】(80金)",
            "recommended_shop_buys": [],
            "hud_shop_tip": "",
            "hud_free_tip": "",
            "top_candidates": [],
        }

        # 1) 周末外层入口（weekend_main / weekend_map）与进店顶栏同步显示「防守已满·暂无必买」
        specs_wk, _ = hud_badges.build_badges_for_mode(
            "weekend_main",
            st_r48,
            last_wk_adv=wk_idle,
            store_item_catalog=lc.STORE_ITEM_CATALOG,
        )
        pill_wk = next(sp for sp in specs_wk if sp.get("left") == "商店")
        self.assertEqual(pill_wk["right"], "防守已满·暂无必买")
        self.assertEqual(pill_wk["style"], "muted")

        _, tr_store = hud_badges.build_badges_for_mode(
            "store",
            st_r48,
            last_wk_adv=wk_idle,
            store_item_catalog=lc.STORE_ITEM_CATALOG,
        )
        self.assertEqual(tr_store, "商店｜防守已满·暂无必买")

        # 2) 平日主界面（ycjm01）与训练界面（ycjm02）同样同步展示
        st_wd = dict(st_r48, exp_round=46, round_type=1)
        specs_01, _ = hud_badges.build_badges_for_mode(
            "ycjm01",
            st_wd,
            last_turn_scored=[],
            store_item_catalog=lc.STORE_ITEM_CATALOG,
            extract_weekday_shop_badge_fn=lambda *a, **kw: "",
            extract_weekday_shop_items_fn=lambda *a, **kw: [],
        )
        pill_01 = next(sp for sp in specs_01 if sp.get("left") == "商店")
        self.assertEqual(pill_01["right"], "防守已满·暂无必买")
        self.assertEqual(pill_01["style"], "muted")

        specs_02, _ = hud_badges.build_badges_for_mode(
            "ycjm02",
            st_wd,
            last_turn_scored=[],
            store_item_catalog=lc.STORE_ITEM_CATALOG,
            extract_weekday_shop_badge_fn=lambda *a, **kw: "",
            extract_weekday_shop_items_fn=lambda *a, **kw: [],
        )
        pill_02 = next(sp for sp in specs_02 if sp.get("left") == "商店")
        self.assertEqual(pill_02["right"], "防守已满·暂无必买")
        self.assertEqual(pill_02["style"], "muted")

        # 3) 双维秘籍皆满时缩写为「防/运已满·暂无必买」
        st_two = dict(
            st_r48,
            store_items=[
                {"id": 31027, "num": 1, "price": 30},  # 防守秘籍
                {"id": 31031, "num": 1, "price": 60},  # 运控秘籍（运控也满）
            ],
        )
        _, tr_two = hud_badges.build_badges_for_mode(
            "store",
            st_two,
            last_wk_adv=wk_idle,
            store_item_catalog=lc.STORE_ITEM_CATALOG,
        )
        self.assertEqual(tr_two, "商店｜防/运已满·暂无必买")

        # 4) 买不起 / 已售罄 / 已冻结 / 属性未满时不触发，保持「暂无必买」
        for st_case in (
            dict(st_r48, gold=20),  # 买不起 30 金防守秘籍
            dict(st_r48, store_items=[{"id": 31027, "num": 0, "price": 30}]),  # 已售罄
            dict(st_r48, store_items=[{"id": 31027, "num": 1, "price": 30, "frozen": True}]),  # 已冻结
            dict(st_r48, props={**st_r48["props"], 103: 2741}),  # 差 1 点未满
        ):
            _, tr_c = hud_badges.build_badges_for_mode(
                "store",
                st_case,
                last_wk_adv=wk_idle,
                store_item_catalog=lc.STORE_ITEM_CATALOG,
            )
            self.assertEqual(tr_c, "商店｜暂无必买")

        # 5) 延期标签（留决赛前买）优先级高于满属性提示，不被覆盖
        wk_defer = dict(wk_idle, best_compact="🔨重打工(-25体+180金) + 决赛前🛒体能秘籍+(60金)")
        _, tr_defer = hud_badges.build_badges_for_mode(
            "store",
            st_r48,
            last_wk_adv=wk_defer,
            store_item_catalog=lc.STORE_ITEM_CATALOG,
        )
        self.assertEqual(tr_defer, "商店｜留决赛前买")

        # 6) 决赛清仓（余金 > 0 且无推荐项）货架只剩满属性秘籍时，顶栏展示「决赛清仓｜余269金 · 防守已满」
        st_final = dict(st_r48, exp_round=49, round_type=3)
        _, tr_final = hud_badges.build_badges_for_mode(
            "store",
            st_final,
            store_item_catalog=lc.STORE_ITEM_CATALOG,
            plan_final_match_shop_clearance_fn=lambda *a, **kw: {"items": [], "cost": 0},
        )
        self.assertEqual(tr_final, "决赛清仓｜余269金 · 防守已满")


if __name__ == "__main__":
    unittest.main()
