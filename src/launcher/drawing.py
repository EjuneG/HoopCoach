#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
launcher/drawing.py — 2× 超采样真圆角卡片/按钮图像生成、LRU 缓存、小矢量图标绘制与 Tk PhotoImage 适配。
"""

from __future__ import annotations

import base64
from collections import OrderedDict
import io
from typing import Optional

try:
    import tkinter as tk
except ImportError:
    tk = None


ROUNDED_PIL_CACHE: OrderedDict = OrderedDict()
ROUNDED_PIL_CACHE_MAX = 360


def pil_to_tk_photo(pil_img, tk_mod=None):
    """将 PIL.Image 转为 Tk PhotoImage：优先 PIL.ImageTk，缺失时回退 Tk 8.6 原生 PNG data（兼容 rt1 热更壳）。"""
    target_tk = tk if tk_mod is None else tk_mod
    if pil_img is None or target_tk is None:
        return None
    try:
        from PIL import ImageTk  # type: ignore

        return ImageTk.PhotoImage(pil_img)
    except Exception:
        pass
    try:
        buf = io.BytesIO()
        pil_img.save(buf, format="PNG")
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        return target_tk.PhotoImage(data=b64)
    except Exception:
        return None


def draw_vector_icon_2x(draw, icon_name: str, cx: float, cy: float, size2: float, color: str) -> None:
    """在 2× 超采样画布上绘制清晰干练的小矢量图标，彻底告别模糊黑白 Emoji。"""
    if not icon_name:
        return
    r = size2 * 0.5
    lw = max(2, int(round(size2 * 0.135)))
    if icon_name == "arrow_ur":
        x0, y0 = cx - r * 0.62, cy + r * 0.62
        x1, y1 = cx + r * 0.64, cy - r * 0.64
        draw.line([(x0, y0), (x1, y1)], fill=color, width=lw)
        arm = r * 0.72
        draw.line([(x1 - arm, y1), (x1, y1), (x1, y1 + arm)], fill=color, width=lw, joint="curve")
    elif icon_name == "camera":
        bw, bh = r * 1.62, r * 1.18
        top_y = cy - bh * 0.44
        bot_y = cy + bh * 0.58
        draw.rounded_rectangle(
            [cx - bw * 0.5, top_y, cx + bw * 0.5, bot_y],
            radius=max(3, int(round(size2 * 0.16))),
            outline=color,
            width=lw,
        )
        # 顶部取景器小凸起
        tw = bw * 0.34
        th = bh * 0.22
        draw.rounded_rectangle(
            [cx - tw * 0.5, top_y - th * 0.78, cx + tw * 0.5, top_y + lw * 0.4],
            radius=max(2, int(round(size2 * 0.08))),
            fill=color,
        )
        # 镜头圆环
        lr = r * 0.34
        lcy = (top_y + bot_y) * 0.52
        draw.ellipse([cx - lr, lcy - lr, cx + lr, lcy + lr], outline=color, width=lw)
    elif icon_name == "stop":
        sr = r * 0.56
        draw.rounded_rectangle(
            [cx - sr, cy - sr, cx + sr, cy + sr],
            radius=max(2, int(round(size2 * 0.12))),
            fill=color,
        )
    elif icon_name == "refresh":
        rr = r * 0.66
        draw.arc(
            [cx - rr, cy - rr, cx + rr, cy + rr],
            start=35,
            end=325,
            fill=color,
            width=lw,
        )
        # 右上角顺时针小箭头
        ax = cx + rr * 0.82
        ay = cy - rr * 0.56
        ah = r * 0.36
        draw.polygon(
            [(ax + ah * 0.25, ay + ah * 0.55), (ax + ah * 0.55, ay - ah * 0.65), (ax - ah * 0.70, ay - ah * 0.05)],
            fill=color,
        )
    elif icon_name == "trophy":
        # 简约高脚奖杯轮廓
        cw = r * 0.62
        top_y = cy - r * 0.68
        mid_y = cy + r * 0.08
        bot_y = cy + r * 0.68
        draw.rounded_rectangle(
            [cx - cw, top_y, cx + cw, mid_y + r * 0.10],
            radius=max(3, int(round(r * 0.38))),
            outline=color,
            width=lw,
        )
        # 左右小耳
        ear_r = r * 0.28
        draw.arc(
            [cx - cw - ear_r * 1.4, top_y + r * 0.12, cx - cw + ear_r * 0.4, mid_y - r * 0.02],
            90,
            270,
            fill=color,
            width=lw,
        )
        draw.arc(
            [cx + cw - ear_r * 0.4, top_y + r * 0.12, cx + cw + ear_r * 1.4, mid_y - r * 0.02],
            270,
            90,
            fill=color,
            width=lw,
        )
        # 杯脚与底座
        draw.line([(cx, mid_y + r * 0.10), (cx, bot_y)], fill=color, width=lw)
        draw.line([(cx - r * 0.46, bot_y), (cx + r * 0.46, bot_y)], fill=color, width=lw)
    elif icon_name == "bolt":
        # 锐利爆发力闪电图标（实战优先）
        pts = [
            (cx + r * 0.14, cy - r * 0.78),
            (cx - r * 0.54, cy + r * 0.08),
            (cx - r * 0.02, cy + r * 0.08),
            (cx - r * 0.18, cy + r * 0.78),
            (cx + r * 0.54, cy - r * 0.10),
            (cx + r * 0.04, cy - r * 0.10),
        ]
        draw.polygon(pts, fill=color)
    elif icon_name == "chevron_down":
        dx = r * 0.58
        dy = r * 0.32
        draw.line(
            [(cx - dx, cy - dy * 0.55), (cx, cy + dy * 0.85), (cx + dx, cy - dy * 0.55)],
            fill=color,
            width=lw,
            joint="curve",
        )
    elif icon_name == "check":
        pts = [
            (cx - r * 0.56, cy + r * 0.02),
            (cx - r * 0.14, cy + r * 0.48),
            (cx + r * 0.62, cy - r * 0.44),
        ]
        draw.line(pts, fill=color, width=max(2, int(round(lw * 1.1))), joint="curve")
    elif icon_name == "check_circle_on":
        cr = r * 0.76
        draw.ellipse([cx - cr, cy - cr, cx + cr, cy + cr], fill=color)
        pts = [
            (cx - cr * 0.44, cy + cr * 0.02),
            (cx - cr * 0.10, cy + cr * 0.36),
            (cx + cr * 0.46, cy - cr * 0.32),
        ]
        draw.line(pts, fill="#FFFFFF", width=max(2, int(round(size2 * 0.14))), joint="curve")
    elif icon_name == "check_circle_off":
        cr = r * 0.74
        draw.ellipse([cx - cr, cy - cr, cx + cr, cy + cr], outline=color, width=lw)
    elif icon_name == "folder":
        bw, bh = r * 1.56, r * 1.18
        x0, x1 = cx - bw * 0.5, cx + bw * 0.5
        y0, y1 = cy - bh * 0.44, cy + bh * 0.56
        draw.rounded_rectangle(
            [x0, y0, x1, y1],
            radius=max(2, int(round(size2 * 0.13))),
            outline=color,
            width=lw,
        )
        draw.line([(x0 + lw * 0.5, y0 - bh * 0.14), (x0 + bw * 0.44, y0 - bh * 0.14)], fill=color, width=lw)


def render_rounded_box_pil(
    w: int,
    h: int,
    *,
    radius: int = 10,
    fill: str = "#FFFFFF",
    outline: Optional[str] = None,
    outline_w: float = 1.0,
    outer_bg: str = "#F5F8FF",
    shadow_color: Optional[str] = None,
    shadow_dx: int = 0,
    shadow_dy: int = 0,
    icon: Optional[str] = None,
    icon_color: Optional[str] = None,
    icon_cx: Optional[float] = None,
    icon_cy: Optional[float] = None,
    icon_size: int = 12,
):
    """用 Pillow 2× 超采样生成抗锯齿真圆角背景图（可选水平/垂直偏移阴影与内嵌矢量图标）。"""
    iw = max(4, int(w))
    ih = max(4, int(h))
    sh_dx = max(0, int(shadow_dx)) if shadow_color else 0
    sh_dy = max(0, int(shadow_dy)) if shadow_color else 0
    rad = max(0, min(int(radius), (ih - sh_dy) // 2, (iw - sh_dx) // 2))
    ow_f = round(max(0.0, float(outline_w)), 2)
    key = (
        iw,
        ih,
        rad,
        str(fill),
        str(outline or ""),
        ow_f,
        str(outer_bg),
        str(shadow_color or ""),
        sh_dx,
        sh_dy,
        str(icon or ""),
        str(icon_color or ""),
        round(float(icon_cx), 1) if icon_cx is not None else None,
        round(float(icon_cy), 1) if icon_cy is not None else None,
        int(icon_size),
    )
    cached = ROUNDED_PIL_CACHE.get(key)
    if cached is not None:
        ROUNDED_PIL_CACHE.move_to_end(key)
        return cached
    try:
        from PIL import Image, ImageDraw  # type: ignore
    except Exception:
        return None
    try:
        scale = 2
        w2, h2 = iw * scale, ih * scale
        rad2 = rad * scale
        sh_dx2 = sh_dx * scale
        sh_dy2 = sh_dy * scale
        img = Image.new("RGBA", (w2, h2), outer_bg)
        draw = ImageDraw.Draw(img)

        if shadow_color and (sh_dx2 > 0 or sh_dy2 > 0):
            draw.rounded_rectangle(
                [sh_dx2, sh_dy2, w2 - 1, h2 - 1],
                radius=rad2,
                fill=shadow_color,
            )

        body_right = w2 - 1 - sh_dx2
        body_bot = h2 - 1 - sh_dy2
        ow2 = max(1, int(round(ow_f * scale))) if outline and ow_f > 0 else 0
        draw.rounded_rectangle(
            [0, 0, body_right, body_bot],
            radius=rad2,
            fill=fill,
            outline=(outline if ow2 > 0 else None),
            width=ow2,
        )

        if icon:
            icx = (float(icon_cx) if icon_cx is not None else ((iw - sh_dx) * 0.5)) * scale
            icy = (float(icon_cy) if icon_cy is not None else ((ih - sh_dy) * 0.5)) * scale
            draw_vector_icon_2x(draw, icon, icx, icy, float(icon_size * scale), icon_color or "#101B33")

        resample = getattr(getattr(Image, "Resampling", Image), "LANCZOS", Image.LANCZOS)
        out = img.resize((iw, ih), resample).convert("RGB")
        ROUNDED_PIL_CACHE[key] = out
        if len(ROUNDED_PIL_CACHE) > ROUNDED_PIL_CACHE_MAX:
            ROUNDED_PIL_CACHE.popitem(last=False)
        return out
    except Exception:
        return None


def attach_rounded_bg(
    frame,
    *,
    radius: int = 12,
    fill: str = "#FFFFFF",
    outline: Optional[str] = None,
    outline_w: float = 1.0,
    outer_bg: str = "#F5F8FF",
    shadow_color: Optional[str] = None,
    shadow_dx: int = 0,
    shadow_dy: int = 0,
):
    """给任意 Tk Frame 铺设 2× 超采样抗锯齿真圆角背景（不干扰原有 pack 尺寸测量）。"""
    cfg = {
        "radius": radius,
        "fill": fill,
        "outline": outline,
        "outline_w": outline_w,
        "outer_bg": outer_bg,
        "shadow_color": shadow_color,
        "shadow_dx": shadow_dx,
        "shadow_dy": shadow_dy,
    }
    state = {"last_key": None, "photo": None}
    bg_lbl = tk.Label(frame, bg=outer_bg, bd=0, highlightthickness=0)
    bg_lbl.place(x=0, y=0, relwidth=1.0, relheight=1.0)
    bg_lbl.lower()

    def _redraw(_event=None, force: bool = False) -> None:
        try:
            w = int(frame.winfo_width())
            h = int(frame.winfo_height())
        except Exception:
            return
        if w < 8 or h < 8:
            return
        rkey = (
            w,
            h,
            cfg["radius"],
            cfg["fill"],
            cfg["outline"],
            cfg["outline_w"],
            cfg["outer_bg"],
            cfg["shadow_color"],
            cfg["shadow_dx"],
            cfg["shadow_dy"],
        )
        if not force and state["last_key"] == rkey:
            return
        pil_im = render_rounded_box_pil(
            w,
            h,
            radius=cfg["radius"],
            fill=cfg["fill"],
            outline=cfg["outline"],
            outline_w=cfg["outline_w"],
            outer_bg=cfg["outer_bg"],
            shadow_color=cfg["shadow_color"],
            shadow_dx=cfg["shadow_dx"],
            shadow_dy=cfg["shadow_dy"],
        )
        photo = pil_to_tk_photo(pil_im) if pil_im is not None else None
        if photo is not None:
            state["photo"] = photo
            state["last_key"] = rkey
            try:
                bg_lbl.configure(image=photo, bg=cfg["outer_bg"])
            except Exception:
                pass
        else:
            # 缺 Pillow 时静默降级为清晰细边框原生 Frame
            try:
                bg_lbl.place_forget()
                frame.configure(
                    bg=cfg["fill"],
                    highlightbackground=cfg["outline"] or cfg["fill"],
                    highlightthickness=max(1, int(round(cfg["outline_w"]))) if cfg["outline"] else 0,
                )
            except Exception:
                pass

    def _update_style(**new_opts) -> None:
        cfg.update(new_opts)
        _redraw(force=True)

    frame.bind("<Configure>", _redraw, add="+")
    frame._rounded_bg_label = bg_lbl  # type: ignore[attr-defined]
    frame._update_rounded_bg = _update_style  # type: ignore[attr-defined]
    return _update_style
