#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
launcher/mascot.py — Q 版看板娘贴纸扫描与 2× 超采样渲染、圣诞节日窗口判断与顶栏仙女灯丝渲染。
"""

from __future__ import annotations

from datetime import datetime
import glob
import os
import re
from typing import Optional

import platform_compat as pc

from .theme import THEME, darken_hex, parse_hex_rgb


# Q 版看板娘精选顺位与元气应援台词
MASCOT_FEATURED_IDS = (1001, 1002, 1046, 1012, 1007, 1030, 1045, 1004, 1021, 1018)

MASCOT_FALLBACK_NAMES: dict[int, str] = {
    1001: "澪奈",
    1002: "龙宫寺",
    1004: "和泉",
    1007: "闪堂",
    1008: "仓理",
    1009: "克拉丽丝",
    1011: "羽田",
    1012: "望月",
    1013: "百目鬼",
    1016: "雨森",
    1017: "皆川",
    1018: "毒岛",
    1020: "佐久间",
    1021: "千圣",
    1025: "春澄",
    1030: "真崎",
    1036: "和歌",
    1042: "远野",
    1045: "白神",
    1046: "希雅",
}

MASCOT_COACH_QUIPS: dict[int, str] = {
    1001: "今天也要元气满满冲破万！",
    1002: "彩圈一亮，直接拉满拿下！",
    1046: "稳住节奏，每回合都在涨分！",
    1012: "体力算准，绝不白白赌失败率！",
    1007: "外线手感火热，这把稳了！",
    1030: "控场到位，队友羁绊全拉满！",
    1045: "冷静看 EV，稳稳冲出新纪录！",
    1004: "内线卡位就绪，篮板全部收下！",
    1021: "篮下统治力全开，冲向 S+！",
    1018: "关键回合果断出手，绝不手软！",
}

MASCOT_GENERIC_QUIPS = (
    "场边应援已就位，这把一起冲新高！",
    "哨子充能看好时机，收益直接起飞！",
    "商店好货别错过，属性冲起来！",
    "羁绊拉满彩圈多，破万近在眼前！",
)

MASCOT_XMAS_QUIPS = (
    "圣诞快乐！戴好圣诞帽一起冲破万！",
    "平安夜的彩圈特别亮，这把稳稳拿下！",
    "圣诞许愿一张 7 阶彩笔记，今天必出货！",
    "下雪天打球也要算准体力，绝不翻车！",
    "场边彩灯亮起来啦，外线手感直接拉满！",
)

XMAS_ACCENT_COLORS_LIGHT = {
    "base": "#14966E",     # 清透冬青翡翠
    "primary": "#E03A4B",  # 莓果圣诞红
    "gold": "#F5BE3B",     # 香槟暖金
}

XMAS_ACCENT_COLORS_DARK = {
    "base": "#19A87B",     # 夜场翡翠松绿
    "primary": "#EF4A5A",  # 夜场绯红
    "gold": "#FFCA42",     # 夜场香槟金
}

XMAS_ACCENT_COLORS = dict(XMAS_ACCENT_COLORS_LIGHT)

XMAS_BULB_PALETTE_LIGHT = ("#DF4152", "#EAA526", "#189E72", "#F2B83B")
XMAS_BULB_PALETTE_DARK = ("#FF5B6D", "#FFD25A", "#2FD69E", "#FFE07D")
XMAS_BULB_PALETTE = XMAS_BULB_PALETTE_LIGHT
XMAS_GARLAND_FULL_H = 15
XMAS_BULB_COUNT = 12
XMAS_FESTIVAL_AUTO_ENABLED = True


def is_christmas_festival_window(
    now: Optional[datetime] = None,
    *,
    auto_enabled: Optional[bool] = None,
) -> bool:
    """判断当前是否处于圣诞节氛围窗口期（每年 12/17～12/26；支持 HOOPCOACH_FESTIVAL=christmas|off 覆盖）。"""
    env_val = str(os.environ.get("HOOPCOACH_FESTIVAL") or "").strip().lower()
    if env_val in ("christmas", "xmas", "on", "1", "true"):
        return True
    if env_val in ("off", "none", "0", "false"):
        return False
    enabled = XMAS_FESTIVAL_AUTO_ENABLED if auto_enabled is None else bool(auto_enabled)
    if not enabled:
        return False
    dt = now or datetime.now()
    return dt.month == 12 and 17 <= dt.day <= 26


def is_christmas_dismissed_in_prefs(prefs: Optional[dict], now: Optional[datetime] = None) -> bool:
    """检查用户当年是否已在启动器收起圣诞装饰（环境变量强制开启时忽略收起记录）。"""
    env_val = str(os.environ.get("HOOPCOACH_FESTIVAL") or "").strip().lower()
    if env_val in ("christmas", "xmas", "on", "1", "true"):
        return False
    if not isinstance(prefs, dict):
        return False
    dt = now or datetime.now()
    return str(prefs.get("xmas_dismissed_year") or "").strip() == str(dt.year)


def discover_mascot_stickers(base_dir: Optional[str] = None) -> list[dict]:
    """扫描可用的 Q 版篮球少女贴纸素材（优先 heads/q_head_s_*.png，回退 site/q_*.png）。"""
    root = base_dir or pc.BASE_DIR
    found: dict[int, dict] = {}

    head_pattern = os.path.join(root, "data", "hoopgirls", "heads", "q_head_s_*.png")
    for fp in sorted(glob.glob(head_pattern)):
        bn = os.path.basename(fp)
        m = re.match(r"^q_head_s_(\d+)_(.+)\.png$", bn)
        if not m:
            continue
        cid = int(m.group(1))
        name = m.group(2).strip() or MASCOT_FALLBACK_NAMES.get(cid, f"球员{cid}")
        quip = MASCOT_COACH_QUIPS.get(
            cid, MASCOT_GENERIC_QUIPS[cid % len(MASCOT_GENERIC_QUIPS)]
        )
        found[cid] = {"char_id": cid, "name": name, "path": fp, "quip": quip}

    if not found:
        fallback_patterns = (
            os.path.join(root, "packaging", "assets", "site", "q_*.png"),
            os.path.join(root, "assets", "site", "q_*.png"),
        )
        for pat in fallback_patterns:
            for fp in sorted(glob.glob(pat)):
                bn = os.path.basename(fp)
                m = re.match(r"^q_(\d+)\.png$", bn)
                if not m:
                    continue
                cid = int(m.group(1))
                name = MASCOT_FALLBACK_NAMES.get(cid, f"球员{cid}")
                quip = MASCOT_COACH_QUIPS.get(
                    cid, MASCOT_GENERIC_QUIPS[cid % len(MASCOT_GENERIC_QUIPS)]
                )
                found[cid] = {"char_id": cid, "name": name, "path": fp, "quip": quip}
            if found:
                break

    if not found:
        return []

    featured_rank = {cid: idx for idx, cid in enumerate(MASCOT_FEATURED_IDS)}
    return sorted(
        found.values(),
        key=lambda item: (featured_rank.get(item["char_id"], 9999), item["char_id"]),
    )


def render_mascot_sticker_image(
    img_path: str,
    size: int = 44,
    hover: bool = False,
    bg_hex: str = "#FFFFFF",
    content_scale: float = 1.0,
    santa_hat: bool = False,
    theme: Optional[dict] = None,
):
    """用 Pillow 2× 超采样渲染带墨蓝硬边与漫画阴影的圆角 Q 版贴纸（缺库/缺图返回 None）。"""
    if not img_path or not os.path.isfile(img_path):
        return None
    try:
        from PIL import Image, ImageDraw  # type: ignore
    except Exception:
        return None

    try:
        pal = theme if isinstance(theme, dict) else THEME
        scale = 2
        offset = 2 if size <= 50 else max(2, int(round(size * 0.05)))
        out_w = size + offset
        out_h = size + offset
        w2, h2 = out_w * scale, out_h * scale
        s2 = size * scale
        off2 = offset * scale
        rad2 = max(8 * scale, int(round(size * 0.25 * scale)))
        border_w = max(2 * scale, int(round(size * 0.05 * scale)))

        bg_r, bg_g, bg_b = parse_hex_rgb(bg_hex)
        dark_bg = (bg_r * 0.299 + bg_g * 0.587 + bg_b * 0.114) < 128

        canvas = Image.new("RGBA", (w2, h2), bg_hex)
        draw = ImageDraw.Draw(canvas)

        # 硬边漫画偏移阴影（深色顶栏加深衬托，亮色底保持深墨蓝）
        shadow_col = "#050A15" if dark_bg else "#101B33"
        draw.rounded_rectangle(
            [off2, off2, off2 + s2 - 1, off2 + s2 - 1],
            radius=rad2,
            fill=shadow_col,
        )

        # 圆角底色
        if dark_bg:
            fill_bg = "#362A14" if hover else "#1E2D4A"
        else:
            fill_bg = pal.get("gold_soft", "#FFF6DB") if hover else pal.get("well", "#EAF1FF")
        draw.rounded_rectangle(
            [0, 0, s2 - 1, s2 - 1],
            radius=rad2,
            fill=fill_bg,
        )

        # 头像等比缩放并按圆角裁剪贴入
        inner_pad = border_w + 1
        inner_box = s2 - inner_pad * 2
        with Image.open(img_path) as raw:
            avatar = raw.convert("RGBA")
        resample = getattr(getattr(Image, "Resampling", Image), "LANCZOS", Image.LANCZOS)
        # 适度放大 8% 让 Q 版头部更饱满可爱
        crop_s = int(inner_box * 1.08)
        avatar = avatar.resize((crop_s, crop_s), resample)
        dx = (crop_s - inner_box) // 2
        dy = max(0, int((crop_s - inner_box) * 0.35))
        avatar_cropped = avatar.crop((dx, dy, dx + inner_box, dy + inner_box))

        mask = Image.new("L", (inner_box, inner_box), 0)
        ImageDraw.Draw(mask).rounded_rectangle(
            [0, 0, inner_box - 1, inner_box - 1],
            radius=max(4, rad2 - inner_pad),
            fill=255,
        )
        tile = Image.new("RGBA", (inner_box, inner_box), (0, 0, 0, 0))
        tile.paste(avatar_cropped, (0, 0), mask)
        canvas.alpha_composite(tile, (inner_pad, inner_pad))

        # 清晰描边：深墨蓝顶栏上用柔蓝白/冠军金提亮徽章轮廓，亮底保留深墨蓝/宝蓝
        if dark_bg:
            stroke_col = pal.get("gold", "#FFC42E") if hover else "#7FA7F5"
        else:
            stroke_col = pal.get("blue", "#1B5BFF") if hover else "#101B33"
        draw.rounded_rectangle(
            [0, 0, s2 - 1, s2 - 1],
            radius=rad2,
            outline=stroke_col,
            width=border_w,
        )

        # 圣诞彩蛋：贴纸右上角斜戴漫画硬边迷你圣诞帽（固定深墨轮廓 + 蓬松云朵绒边，日/夜双态皆通透立体）
        if santa_hat:
            hat_ink = "#18243D"
            hat_sc = max(1.0, float(size) / 40.0)
            lw = max(2, int(round(1.45 * scale * hat_sc)))
            # 红帽身（右上轻巧斜扣，曲线圆润不压人物眉眼）
            hat_poly = [
                (int(s2 * 0.47), int(s2 * 0.22)),
                (int(s2 * 0.56), int(s2 * 0.09)),
                (int(s2 * 0.68), int(s2 * 0.03)),
                (int(s2 * 0.82), int(s2 * 0.04)),
                (int(s2 * 0.92), int(s2 * 0.12)),
                (int(s2 * 0.94), int(s2 * 0.23)),
                (int(s2 * 0.86), int(s2 * 0.35)),
            ]
            draw.polygon(hat_poly, fill="#E03748")
            # 帽身下半微暗折影，增加布料体积感
            shade_poly = [
                (int(s2 * 0.52), int(s2 * 0.23)),
                (int(s2 * 0.85), int(s2 * 0.34)),
                (int(s2 * 0.93), int(s2 * 0.22)),
                (int(s2 * 0.77), int(s2 * 0.22)),
            ]
            draw.polygon(shade_poly, fill="#BC2335")
            # 左上柔亮高光弧
            draw.line(
                [
                    (int(s2 * 0.57), int(s2 * 0.14)),
                    (int(s2 * 0.70), int(s2 * 0.08)),
                    (int(s2 * 0.82), int(s2 * 0.10)),
                ],
                fill="#FF96A0",
                width=max(2, int(round(1.15 * scale))),
                joint="curve",
            )
            draw.line(hat_poly + [hat_poly[0]], fill=hat_ink, width=lw, joint="curve")

            # 蓬松云朵白绒帽檐（5 团重叠小圆外描墨边 + 内填暖白，彻底告别硬直条）
            puff_specs = (
                (0.47, 0.23, 0.068),
                (0.56, 0.26, 0.072),
                (0.66, 0.29, 0.074),
                (0.76, 0.32, 0.072),
                (0.85, 0.35, 0.068),
            )
            pad_out = max(2, int(round(1.45 * scale)))
            for px_f, py_f, pr_f in puff_specs:
                pcx, pcy, pr = int(s2 * px_f), int(s2 * py_f), int(round(s2 * pr_f))
                draw.ellipse(
                    [pcx - pr - pad_out, pcy - pr - pad_out, pcx + pr + pad_out, pcy + pr + pad_out],
                    fill=hat_ink,
                )
            for px_f, py_f, pr_f in puff_specs:
                pcx, pcy, pr = int(s2 * px_f), int(s2 * py_f), int(round(s2 * pr_f))
                draw.ellipse([pcx - pr, pcy - pr, pcx + pr, pcy + pr], fill="#E7ECF5")
                draw.ellipse(
                    [pcx - pr + 1, pcy - pr, pcx + pr, pcy + pr - max(2, scale)],
                    fill="#FFFDF8",
                )

            # 右侧俏皮白毛球（饱满圆润 + 极轻暖灰底影 + 纯白高光）
            pr = int(round(s2 * 0.088))
            pcx, pcy = int(s2 * 0.91), int(s2 * 0.23)
            draw.ellipse(
                [pcx - pr, pcy - pr, pcx + pr, pcy + pr],
                fill="#FFFDF8",
                outline=hat_ink,
                width=lw,
            )
            draw.ellipse(
                [pcx - int(pr * 0.52), pcy - int(pr * 0.55), pcx + int(pr * 0.1), pcy + int(pr * 0.08)],
                fill="#FFFFFF",
            )

        out_img = canvas.resize((out_w, out_h), resample).convert("RGB")
        c_scale = max(0.80, min(1.14, float(content_scale)))
        if abs(c_scale - 1.0) > 0.005:
            frame = Image.new("RGB", (out_w, out_h), bg_hex)
            nw = max(8, int(round(out_w * c_scale)))
            nh = max(8, int(round(out_h * c_scale)))
            scaled = out_img.resize((nw, nh), resample)
            px = (out_w - nw) // 2
            py = (out_h - nh) // 2
            frame.paste(scaled, (px, py))
            return frame
        return out_img
    except Exception:
        return None


def render_xmas_garland_image(
    width: int,
    height: int,
    bulb_lit: list[bool],
    *,
    is_dark: bool,
    bg_hex: str,
):
    """用 Pillow 2× 超采样渲染克制精致的顶栏冬日仙女灯丝（4 拱对称水滴灯 + 高斯零裁边柔光）。"""
    iw = max(120, int(width))
    ih = int(height)
    if ih <= 1:
        return None
    try:
        from PIL import Image, ImageDraw, ImageFilter  # type: ignore
    except Exception:
        return None

    try:
        scale = 2
        w2, h2 = iw * scale, ih * scale
        img = Image.new("RGBA", (w2, h2), bg_hex)

        # 舒缓 4 拱对称细灯丝（按实际画布高度相对 15px 基准等比缩放，适配 100%~200% HiDPI）
        hs = max(0.8, float(ih) / float(XMAS_GARLAND_FULL_H))
        seg_count = 4
        seg_w = w2 / float(seg_count)
        wire_pts: list[tuple[float, float]] = []
        steps_per_seg = 24
        y_top = min(2.8 * hs, max(1.0, h2 * 0.09))
        max_sag = min(max(2.0 * hs, h2 - 19.0 * hs), 6.4 * hs)
        for s in range(seg_count):
            x0 = s * seg_w
            for st in range(steps_per_seg + (1 if s == seg_count - 1 else 0)):
                u = st / float(steps_per_seg)
                px = x0 + u * seg_w
                arch = 4.0 * u * (1.0 - u)
                py = y_top + arch * max_sag
                wire_pts.append((px, py))

        wire_layer = Image.new("RGBA", (w2, h2), (0, 0, 0, 0))
        wdraw = ImageDraw.Draw(wire_layer)
        wire_rgba = (94, 126, 178, 175) if is_dark else (148, 168, 200, 200)
        if len(wire_pts) >= 2:
            wdraw.line(wire_pts, fill=wire_rgba, width=max(1, int(round(1.0 * scale * hs))), joint="curve")
        img = Image.alpha_composite(img, wire_layer)

        # 对称分布的纤巧水滴仙女灯（12 颗默认按 4 拱 × 每拱 u=0.22/0.50/0.78 排布）
        bulb_n = max(1, len(bulb_lit))
        palette = XMAS_BULB_PALETTE_DARK if is_dark else XMAS_BULB_PALETTE_LIGHT
        glow_layer = Image.new("RGBA", (w2, h2), (0, 0, 0, 0))
        gdraw = ImageDraw.Draw(glow_layer)
        bulb_layer = Image.new("RGBA", (w2, h2), (0, 0, 0, 0))
        bdraw = ImageDraw.Draw(bulb_layer)

        cap_col = (156, 134, 92, 230) if is_dark else (168, 138, 86, 230)
        off_fill = (42, 58, 92, 215) if is_dark else (218, 228, 244, 225)
        off_out = (70, 94, 140, 220) if is_dark else (178, 194, 220, 220)

        bulb_xs: list[float] = []
        if bulb_n == seg_count * 3:
            for s in range(seg_count):
                for local_u in (0.22, 0.50, 0.78):
                    bulb_xs.append((s + local_u) * seg_w)
        else:
            for i in range(bulb_n):
                bulb_xs.append((i + 0.5) * (w2 / float(bulb_n)))

        bulb_out_w = max(1, int(round(1.0 * hs)))
        for i, bx in enumerate(bulb_xs):
            local_u = (bx % seg_w) / seg_w
            arch = 4.0 * local_u * (1.0 - local_u)
            wire_y = y_top + arch * max_sag
            by = min(h2 - 7.6 * hs, wire_y + 4.8 * hs)
            lit = bool(bulb_lit[i])

            # 迷你古铜金小灯座
            bdraw.rounded_rectangle(
                [bx - 1.9 * hs, wire_y - 0.5 * hs, bx + 1.9 * hs, wire_y + 2.2 * hs],
                radius=max(1, int(round(1.0 * hs))),
                fill=cap_col,
            )

            rx = 3.1 * hs
            ry = 4.0 * hs
            if lit:
                col_hex = palette[i % len(palette)]
                cr, cg, cb = parse_hex_rgb(col_hex)
                if is_dark:
                    gdraw.ellipse([bx - 7.2 * hs, by - 6.8 * hs, bx + 7.2 * hs, by + 7.2 * hs], fill=(cr, cg, cb, 140))
                    gdraw.ellipse([bx - 4.0 * hs, by - 4.0 * hs, bx + 4.0 * hs, by + 4.2 * hs], fill=(255, 245, 220, 90))
                    bdraw.ellipse(
                        [bx - rx, by - ry, bx + rx, by + ry],
                        fill=(cr, cg, cb, 255),
                        outline=(255, 248, 232, 130),
                        width=bulb_out_w,
                    )
                    bdraw.ellipse(
                        [bx - 1.3 * hs, by - 2.0 * hs, bx + 0.9 * hs, by + 0.3 * hs],
                        fill=(255, 252, 242, 235),
                    )
                else:
                    gdraw.ellipse([bx - 6.0 * hs, by - 5.6 * hs, bx + 6.0 * hs, by + 6.0 * hs], fill=(cr, cg, cb, 64))
                    dr, dg, db = parse_hex_rgb(darken_hex(col_hex, 0.78))
                    bdraw.ellipse(
                        [bx - rx, by - ry, bx + rx, by + ry],
                        fill=(cr, cg, cb, 248),
                        outline=(dr, dg, db, 155),
                        width=bulb_out_w,
                    )
                    bdraw.ellipse(
                        [bx - 1.3 * hs, by - 2.0 * hs, bx + 0.7 * hs, by - 0.1 * hs],
                        fill=(255, 255, 255, 225),
                    )
            else:
                bdraw.ellipse(
                    [bx - rx, by - ry, bx + rx, by + ry],
                    fill=off_fill,
                    outline=off_out,
                    width=bulb_out_w,
                )

        # 统一高斯柔光模糊 + 上下边缘平滑渐隐，彻底杜绝光晕平切边
        glow_blur = (3.6 if is_dark else 2.4) * hs
        glow_layer = glow_layer.filter(ImageFilter.GaussianBlur(radius=glow_blur))
        if h2 >= 12:
            fade_h = min(max(6, int(round(6 * hs))), h2 // 4)
            g_alpha = glow_layer.split()[3]
            px = g_alpha.load()
            if px is not None:
                for yy in range(fade_h):
                    fac = yy / float(fade_h)
                    for xx in range(w2):
                        px[xx, yy] = int(px[xx, yy] * fac)
                        px[xx, h2 - 1 - yy] = int(px[xx, h2 - 1 - yy] * fac)
                glow_layer.putalpha(g_alpha)

        img = Image.alpha_composite(img, glow_layer)
        img = Image.alpha_composite(img, bulb_layer)
        resample = getattr(getattr(Image, "Resampling", Image), "LANCZOS", Image.LANCZOS)
        return img.resize((iw, ih), resample).convert("RGB")
    except Exception:
        return None
