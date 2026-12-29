#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
launcher/widgets.py — 2× 超采样真圆角自绘轻控件（PillButton、ToggleSwitch、CustomDropdown）。
"""

from __future__ import annotations

import time
from typing import Callable, Optional

try:
    import tkinter as tk
except ImportError:
    tk = None

try:
    from tkinter import font as tkfont
except Exception:
    tkfont = None

from .drawing import pil_to_tk_photo, render_rounded_box_pil
from .theme import (
    FONT_FAMILY,
    THEME,
    darken_hex,
    ease_out_cubic,
    lerp_hex,
    parse_hex_rgb,
)


class PillButton(tk.Canvas if tk is not None else object):
    """2× 超采样真圆角自绘按钮（支持矢量图标、悬停/按压手感与原生 tk.Button 兼容接口）。"""

    def __init__(
        self,
        parent,
        *,
        text: str = "",
        command=None,
        font=None,
        outer_bg: str = "#FFFFFF",
        bg: str = "#EFF4FF",
        hover_bg: Optional[str] = None,
        press_bg: Optional[str] = None,
        fg: str = "#101B33",
        hover_fg: Optional[str] = None,
        border: Optional[str] = None,
        hover_border: Optional[str] = None,
        border_w: int = 1,
        radius: int = 8,
        padx: int = 12,
        pady: int = 6,
        min_width: int = 0,
        height: Optional[int] = None,
        icon: Optional[str] = None,
        icon_side: str = "left",
        icon_size: int = 12,
        icon_color: Optional[str] = None,
        align: str = "center",
        disabled_bg: str = "#E6ECF5",
        disabled_fg: str = "#93A3BE",
        state: str = "normal",
    ) -> None:
        self._parent_ref = parent
        self._text = str(text)
        self._command = command
        self._font = font or (FONT_FAMILY, 9, "bold")
        self._outer_bg = outer_bg
        self._bg = bg
        self._hover_bg = hover_bg or darken_hex(bg, 0.94)
        self._press_bg = press_bg or darken_hex(self._hover_bg, 0.92)
        self._fg = fg
        self._hover_fg = hover_fg
        self._border = border
        self._hover_border = hover_border
        self._border_w = int(border_w)
        self._radius = int(radius)
        self._padx = int(padx)
        self._pady = int(pady)
        self._min_width = int(min_width)
        self._fixed_height = height
        self._icon = icon
        self._icon_side = icon_side
        self._icon_size = int(icon_size)
        self._icon_color = icon_color
        self._align = align
        self._disabled_bg = disabled_bg
        self._disabled_fg = disabled_fg
        self._state = state
        self._hovered = False
        self._pressed = False
        self._photo_ref = None
        self._last_draw_key = None

        req_w, req_h = self._measure_natural_size()
        super().__init__(
            parent,
            width=req_w,
            height=req_h,
            bg=outer_bg,
            bd=0,
            highlightthickness=0,
            cursor="hand2" if state != "disabled" else "",
        )
        self.bind("<Configure>", self._on_configure, add="+")
        self.bind("<Enter>", self._on_enter, add="+")
        self.bind("<Leave>", self._on_leave, add="+")
        self.bind("<ButtonPress-1>", self._on_press, add="+")
        self.bind("<ButtonRelease-1>", self._on_release, add="+")
        self._redraw(force=True)

    def _icon_gap_px(self) -> int:
        if not (self._icon and self._text):
            return 0
        return max(4, int(round(self._icon_size * 0.5)))

    def _measure_natural_size(self) -> tuple[int, int]:
        tw, th = len(self._text) * 11, 16
        if tkfont is not None:
            try:
                fobj = tkfont.Font(root=self._parent_ref, font=self._font)
                tw = int(fobj.measure(self._text)) if self._text else 0
                th = max(13, int(fobj.metrics("linespace")))
            except Exception:
                pass
        icon_extra = (self._icon_size + self._icon_gap_px()) if self._icon else 0
        w = max(self._min_width, tw + icon_extra + self._padx * 2)
        border_extra = (self._border_w * 2) if self._border else 0
        min_content_h = max(th, self._icon_size if self._icon else 0) + self._pady * 2 + border_extra
        if self._fixed_height is not None:
            h = max(int(self._fixed_height), min_content_h)
        else:
            h = max(24, min_content_h)
        return max(16, w), max(18, h)

    def _on_configure(self, _event=None) -> None:
        self._redraw()

    def _on_enter(self, _event=None) -> None:
        if self._state == "disabled":
            return
        self._hovered = True
        self._redraw()

    def _on_leave(self, _event=None) -> None:
        self._hovered = False
        self._pressed = False
        self._redraw()

    def _on_press(self, _event=None) -> None:
        if self._state == "disabled":
            return
        self._pressed = True
        self._redraw()

    def _on_release(self, event=None) -> None:
        was_pressed = self._pressed
        self._pressed = False
        if self._state == "disabled":
            self._redraw()
            return
        inside = self._hovered
        if event is not None:
            try:
                w = max(1, int(self.winfo_width()))
                h = max(1, int(self.winfo_height()))
                inside = (0 <= event.x <= w) and (0 <= event.y <= h)
            except Exception:
                pass
        self._hovered = inside
        self._redraw()
        if was_pressed and inside and callable(self._command):
            self._command()

    def _current_visual(self) -> tuple[str, str, Optional[str], str]:
        if self._state == "disabled":
            return (self._disabled_bg, self._disabled_fg, self._border, self._disabled_fg)
        if self._pressed:
            fg = self._hover_fg or self._fg
            bd = self._hover_border or self._border
            return (self._press_bg, fg, bd, self._icon_color or fg)
        if self._hovered:
            fg = self._hover_fg or self._fg
            bd = self._hover_border or self._border
            return (self._hover_bg, fg, bd, self._icon_color or fg)
        return (self._bg, self._fg, self._border, self._icon_color or self._fg)

    def _redraw(self, force: bool = False) -> None:
        try:
            w = int(self.winfo_width())
            h = int(self.winfo_height())
        except Exception:
            return
        if w <= 2 or h <= 2:
            w, h = self._measure_natural_size()
        fill, fg, bd, ic_col = self._current_visual()

        tw = 0
        if self._text and tkfont is not None:
            try:
                tw = int(tkfont.Font(root=self, font=self._font).measure(self._text))
            except Exception:
                tw = len(self._text) * 10
        icon_w = self._icon_size if self._icon else 0
        gap = self._icon_gap_px()

        icon_cx = None
        if self._align == "left":
            if self._icon and self._icon_side == "right":
                text_anchor = "w"
                text_x = float(self._padx)
                icon_cx = float(w - self._padx - icon_w * 0.5)
            elif self._icon and self._icon_side == "left":
                text_anchor = "w"
                icon_cx = float(self._padx + icon_w * 0.5)
                text_x = float(self._padx + icon_w + gap)
            else:
                text_anchor = "w"
                text_x = float(self._padx)
        else:
            total_w = tw + icon_w + gap
            start_x = (w - total_w) * 0.5
            text_anchor = "w"
            if self._icon and self._icon_side == "right":
                text_x = start_x
                icon_cx = start_x + tw + gap + icon_w * 0.5
            elif self._icon and self._icon_side == "left":
                icon_cx = start_x + icon_w * 0.5
                text_x = start_x + icon_w + gap
            else:
                text_anchor = "center"
                text_x = w * 0.5

        dkey = (
            w,
            h,
            self._text,
            fill,
            fg,
            bd,
            self._border_w,
            self._radius,
            self._outer_bg,
            self._icon,
            ic_col,
            round(icon_cx, 1) if icon_cx is not None else None,
            self._font,
        )
        if not force and self._last_draw_key == dkey:
            return
        self._last_draw_key = dkey

        try:
            self.delete("all")
            pil_im = render_rounded_box_pil(
                w,
                h,
                radius=self._radius,
                fill=fill,
                outline=bd,
                outline_w=self._border_w,
                outer_bg=self._outer_bg,
                icon=self._icon,
                icon_color=ic_col,
                icon_cx=icon_cx,
                icon_cy=h * 0.5,
                icon_size=self._icon_size,
            )
            photo = pil_to_tk_photo(pil_im) if pil_im is not None else None
            if photo is not None:
                self._photo_ref = photo
                self.create_image(0, 0, anchor="nw", image=photo)
            else:
                self.create_rectangle(
                    0,
                    0,
                    w - 1,
                    h - 1,
                    fill=fill,
                    outline=(bd or fill),
                    width=(self._border_w if bd else 0),
                )
            if self._text:
                self.create_text(
                    text_x,
                    h * 0.5,
                    text=self._text,
                    fill=fg,
                    font=self._font,
                    anchor=text_anchor,
                )
        except Exception:
            pass

    def configure(self, cnf=None, **kw):
        opts = dict(cnf or {})
        opts.update(kw)
        need_redraw = False
        need_resize = False
        if "text" in opts:
            self._text = str(opts.pop("text"))
            need_redraw = True
            need_resize = True
        if "command" in opts:
            self._command = opts.pop("command")
        if "bg" in opts:
            new_bg = opts.pop("bg")
            self._bg = new_bg
            if "hover_bg" not in opts and "activebackground" not in opts:
                self._hover_bg = darken_hex(new_bg, 0.93)
                self._press_bg = darken_hex(self._hover_bg, 0.92)
            need_redraw = True
        if "hover_bg" in opts:
            self._hover_bg = opts.pop("hover_bg")
            self._press_bg = darken_hex(self._hover_bg, 0.92)
            need_redraw = True
        if "activebackground" in opts:
            self._hover_bg = opts.pop("activebackground")
            self._press_bg = darken_hex(self._hover_bg, 0.92)
            need_redraw = True
        if "press_bg" in opts:
            self._press_bg = opts.pop("press_bg")
            need_redraw = True
        if "fg" in opts:
            self._fg = opts.pop("fg")
            need_redraw = True
        if "hover_fg" in opts:
            self._hover_fg = opts.pop("hover_fg")
            need_redraw = True
        if "activeforeground" in opts:
            self._hover_fg = opts.pop("activeforeground")
            need_redraw = True
        if "border" in opts:
            self._border = opts.pop("border")
            need_redraw = True
        if "hover_border" in opts:
            self._hover_border = opts.pop("hover_border")
            need_redraw = True
        if "highlightbackground" in opts:
            self._border = opts.pop("highlightbackground")
            need_redraw = True
        if "highlightthickness" in opts:
            ht = int(opts.pop("highlightthickness") or 0)
            self._border_w = ht
            if ht <= 0:
                self._border = None
            need_redraw = True
        if "outer_bg" in opts:
            self._outer_bg = opts.pop("outer_bg")
            opts["bg"] = self._outer_bg
            need_redraw = True
        if "disabled_bg" in opts:
            self._disabled_bg = opts.pop("disabled_bg")
            need_redraw = True
        if "disabled_fg" in opts:
            self._disabled_fg = opts.pop("disabled_fg")
            need_redraw = True
        if "icon" in opts:
            self._icon = opts.pop("icon")
            need_redraw = True
            need_resize = True
        if "icon_color" in opts:
            self._icon_color = opts.pop("icon_color")
            need_redraw = True
        if "font" in opts:
            self._font = opts.pop("font")
            need_redraw = True
            need_resize = True
        if "padx" in opts:
            self._padx = int(opts.pop("padx"))
            need_redraw = True
            need_resize = True
        if "pady" in opts:
            self._pady = int(opts.pop("pady"))
            need_redraw = True
            need_resize = True
        if "state" in opts:
            self._state = str(opts.pop("state"))
            opts["cursor"] = "hand2" if self._state != "disabled" else ""
            if self._state == "disabled":
                self._hovered = False
                self._pressed = False
            need_redraw = True

        if need_resize:
            req_w, req_h = self._measure_natural_size()
            if "width" not in opts:
                opts["width"] = req_w
            if "height" not in opts:
                opts["height"] = req_h

        res = super().configure(**opts) if opts else None
        if need_redraw:
            self._redraw(force=True)
        return res

    config = configure

    def cget(self, key: str):
        if key == "state":
            return self._state
        if key == "bg" or key == "background":
            return self._bg
        if key == "fg" or key == "foreground":
            return self._fg
        if key == "text":
            return self._text
        return super().cget(key)


class ToggleSwitch(tk.Canvas if tk is not None else object):
    """2× 超采样抗锯齿现代滑动开关（平滑位移动画 + BooleanVar 双向同步）。"""

    def __init__(
        self,
        parent,
        *,
        variable,
        command=None,
        width: int = 38,
        height: int = 21,
        outer_bg: str = "#FFFFFF",
        on_bg: str = "#12B886",
        off_bg: str = "#C5D2E6",
        knob_bg: str = "#FFFFFF",
    ) -> None:
        self._var = variable
        self._command = command
        # 注意：禁止使用 self._w（Tk Widget 基类内部保留字段），改用 _sw_w / _sw_h
        self._sw_w = int(width)
        self._sw_h = int(height)
        self._outer_bg = outer_bg
        self._on_bg = on_bg
        self._off_bg = off_bg
        self._knob_bg = knob_bg
        self._pos = 1.0 if bool(variable.get()) else 0.0
        self._anim_id = None
        self._photo_ref = None
        self._hovered = False

        super().__init__(
            parent,
            width=self._sw_w,
            height=self._sw_h,
            bg=outer_bg,
            bd=0,
            highlightthickness=0,
            cursor="hand2",
        )
        self.bind("<Button-1>", self._on_click, add="+")
        self.bind("<Enter>", self._on_enter, add="+")
        self.bind("<Leave>", self._on_leave, add="+")
        try:
            self._var.trace_add("write", self._on_var_changed)
        except Exception:
            pass
        self._draw(self._pos)

    def _on_enter(self, _e=None) -> None:
        self._hovered = True
        self._draw(self._pos)

    def _on_leave(self, _e=None) -> None:
        self._hovered = False
        self._draw(self._pos)

    def _on_click(self, _e=None) -> None:
        self.toggle()

    def toggle(self) -> None:
        if callable(self._command):
            # 允许外部 command 自行控制 BooleanVar（如 _on_toggle_hud）或由开关翻转后触发回调
            self._command()
            self.sync_from_var(animate=True)
        else:
            self._var.set(not bool(self._var.get()))

    def _on_var_changed(self, *_args) -> None:
        self.sync_from_var(animate=True)

    def sync_from_var(self, animate: bool = True) -> None:
        target = 1.0 if bool(self._var.get()) else 0.0
        if abs(self._pos - target) < 0.01:
            self._pos = target
            self._draw(target)
            return
        if self._anim_id is not None:
            try:
                self.after_cancel(self._anim_id)
            except Exception:
                pass
            self._anim_id = None
        if not animate:
            self._pos = target
            self._draw(target)
            return
        try:
            if not self.winfo_viewable():
                self._pos = target
                self._draw(target)
                return
        except Exception:
            self._pos = target
            self._draw(target)
            return

        start = self._pos
        t0 = time.monotonic()
        dur = 0.11

        def _tick() -> None:
            u = (time.monotonic() - t0) / dur
            if u >= 1.0:
                self._pos = target
                self._anim_id = None
                self._draw(target)
                return
            self._pos = start + (target - start) * ease_out_cubic(u)
            self._draw(self._pos)
            try:
                self._anim_id = self.after(15, _tick)
            except Exception:
                self._anim_id = None

        _tick()

    def configure_theme(
        self,
        *,
        outer_bg: Optional[str] = None,
        on_bg: Optional[str] = None,
        off_bg: Optional[str] = None,
        knob_bg: Optional[str] = None,
    ) -> None:
        if outer_bg is not None:
            self._outer_bg = outer_bg
            try:
                super().configure(bg=outer_bg)
            except Exception:
                pass
        if on_bg is not None:
            self._on_bg = on_bg
        if off_bg is not None:
            self._off_bg = off_bg
        if knob_bg is not None:
            self._knob_bg = knob_bg
        self._draw(self._pos)

    def _draw(self, pos: float) -> None:
        p = max(0.0, min(1.0, float(pos)))
        track_col = lerp_hex(self._off_bg, self._on_bg, p)
        if self._hovered:
            tr, tg, tb = parse_hex_rgb(track_col)
            if (tr * 0.299 + tg * 0.587 + tb * 0.114) < 110:
                track_col = lerp_hex(track_col, "#FFFFFF", 0.12)
            else:
                track_col = darken_hex(track_col, 0.93)
        try:
            from PIL import Image, ImageDraw  # type: ignore

            scale = 2
            w2, h2 = self._sw_w * scale, self._sw_h * scale
            img = Image.new("RGBA", (w2, h2), self._outer_bg)
            draw = ImageDraw.Draw(img)
            draw.rounded_rectangle([0, 0, w2 - 1, h2 - 1], radius=h2 // 2, fill=track_col)

            pad = max(4, int(round(h2 * 0.125)))
            d = h2 - pad * 2
            kx0 = pad + (w2 - pad * 2 - d) * p
            ky0 = pad
            # 用独立透明图层合成极柔和滑块底影，避免直接盖灰
            sh_layer = Image.new("RGBA", (w2, h2), (0, 0, 0, 0))
            sh_draw = ImageDraw.Draw(sh_layer)
            sh_dy = max(scale, int(round(h2 * 0.045)))
            sh_draw.ellipse(
                [kx0, ky0 + sh_dy, kx0 + d, ky0 + d + sh_dy],
                fill=(16, 27, 51, 42),
            )
            img = Image.alpha_composite(img, sh_layer)
            draw2 = ImageDraw.Draw(img)
            draw2.ellipse([kx0, ky0, kx0 + d, ky0 + d], fill=self._knob_bg)

            resample = getattr(getattr(Image, "Resampling", Image), "LANCZOS", Image.LANCZOS)
            out = img.resize((self._sw_w, self._sw_h), resample).convert("RGB")
            photo = pil_to_tk_photo(out)
            if photo is not None:
                self._photo_ref = photo
                self.delete("all")
                self.create_image(0, 0, anchor="nw", image=photo)
                return
        except Exception:
            pass
        # 缺 Pillow 兜底
        try:
            self.delete("all")
            self.create_rectangle(0, 0, self._sw_w - 1, self._sw_h - 1, fill=track_col, outline=track_col)
            pad = max(2, int(round(self._sw_h * 0.13)))
            d = self._sw_h - pad * 2
            kx = pad + (self._sw_w - pad * 2 - d) * p
            self.create_oval(kx, pad, kx + d, pad + d, fill=self._knob_bg, outline="")
        except Exception:
            pass


class CustomDropdown(PillButton):
    """自绘真圆角现代下拉选择器，替代原生灰框 ttk.Combobox（天然防滚轮误触、易适配暗色与 HiDPI）。"""

    def __init__(
        self,
        parent,
        *,
        variable,
        values: list[str],
        on_select=None,
        footer_actions: Optional[list[tuple[str, Callable[[], None]]]] = None,
        font=None,
        outer_bg: str = "#FFFFFF",
        root_win=None,
        theme: Optional[dict] = None,
        dpi_scale: float = 1.0,
    ) -> None:
        self._var = variable
        self._values = list(values)
        self._on_select = on_select
        self._footer_actions: list[tuple[str, Callable[[], None]]] = (
            list(footer_actions) if footer_actions else []
        )
        self._root_win = root_win
        self._theme = theme if isinstance(theme, dict) else THEME
        self._dpi_scale = max(1.0, float(dpi_scale or 1.0))
        self._popup = None
        pal = self._theme
        super().__init__(
            parent,
            text=str(variable.get() or ""),
            command=self._toggle_popup,
            font=font or (FONT_FAMILY, 9),
            outer_bg=outer_bg,
            bg=pal.get("input_bg", "#F7FAFF"),
            hover_bg=pal.get("input_hover", "#EFF5FF"),
            press_bg=pal.get("input_press", "#E4EEFF"),
            fg=pal["ink"],
            border=pal["border_soft"],
            hover_border=pal["blue"],
            disabled_bg=pal.get("disabled_bg", "#E6ECF5"),
            disabled_fg=pal.get("disabled_fg", "#93A3BE"),
            radius=self._ds(8),
            padx=self._ds(11),
            pady=self._ds(6),
            height=self._ds(32),
            icon="chevron_down",
            icon_side="right",
            icon_size=self._ds(11),
            icon_color=pal["muted"],
            align="left",
        )
        try:
            self._var.trace_add("write", self._sync_var_text)
        except Exception:
            pass

    def _ds(self, px: int | float, min_px: int = 1) -> int:
        return max(int(min_px), int(round(float(px) * self._dpi_scale)))

    def refresh_theme(self, *, outer_bg: Optional[str] = None, theme: Optional[dict] = None) -> None:
        if isinstance(theme, dict):
            self._theme = theme
        self._close_popup()
        pal = self._theme
        self.configure(
            outer_bg=outer_bg or pal["surface"],
            bg=pal.get("input_bg", "#F7FAFF"),
            hover_bg=pal.get("input_hover", "#EFF5FF"),
            press_bg=pal.get("input_press", "#E4EEFF"),
            fg=pal["ink"],
            border=pal["border_soft"],
            hover_border=pal["blue"],
            icon_color=pal["muted"],
            disabled_bg=pal.get("disabled_bg", "#E6ECF5"),
            disabled_fg=pal.get("disabled_fg", "#93A3BE"),
        )

    def _sync_var_text(self, *_args) -> None:
        try:
            val = str(self._var.get() or "")
            if val != self._text:
                self.configure(text=val)
        except Exception:
            pass

    def set_values(self, values: list[str]) -> None:
        """动态更新下拉可选项并关闭可能打开的旧菜单浮层。"""
        self._close_popup()
        self._values = list(values)
        self._sync_var_text()

    def set_footer_actions(
        self, actions: Optional[list[tuple[str, Callable[[], None]]]]
    ) -> None:
        """动态更新底部附加动作项并关闭可能打开的旧菜单浮层。"""
        self._close_popup()
        self._footer_actions = list(actions) if actions else []

    def _close_popup(self, _event=None) -> None:
        pop = self._popup
        self._popup = None
        if pop is not None:
            try:
                pop.destroy()
            except Exception:
                pass

    def _pick(self, val: str) -> None:
        self._close_popup()
        self._var.set(val)
        self.configure(text=val)
        if callable(self._on_select):
            self._on_select()

    def _run_footer_action(self, callback: Optional[Callable[[], None]]) -> None:
        self._close_popup()
        if callable(callback):
            callback()

    def _toggle_popup(self) -> None:
        if self._popup is not None:
            self._close_popup()
            return
        try:
            pal = self._theme
            top = self._root_win or self.winfo_toplevel()
            x = self.winfo_rootx()
            gap_y = self._ds(4)
            y = self.winfo_rooty() + self.winfo_height() + gap_y
            w = max(self._ds(210), int(self.winfo_width()))
            pop = tk.Toplevel(top)
            pop.wm_overrideredirect(True)
            pop.configure(bg=pal["border_soft"])
            try:
                pop.attributes("-topmost", True)
            except Exception:
                pass
            inner = tk.Frame(pop, bg=pal["surface"], padx=self._ds(4), pady=self._ds(4))
            inner.pack(fill="both", expand=True, padx=1, pady=1)

            cur = str(self._var.get() or "")
            sel_bg = pal.get("dropdown_sel_bg", "#EEF4FF")
            sel_hov = pal.get("dropdown_sel_hover", "#E3EEFF")
            norm_hov = pal.get("dropdown_hover", "#F3F7FF")
            row_px = self._ds(10)
            row_py = self._ds(7)
            for val in self._values:
                is_cur = (val == cur)
                row_bg = sel_bg if is_cur else pal["surface"]
                row_fg = pal["blue"] if is_cur else pal["ink"]
                prefix = "✓  " if is_cur else "    "
                row = tk.Label(
                    inner,
                    text=f"{prefix}{val}",
                    bg=row_bg,
                    fg=row_fg,
                    font=(self._font[0], self._font[1], "bold") if is_cur else self._font,
                    anchor="w",
                    padx=row_px,
                    pady=row_py,
                    cursor="hand2",
                )
                row.pack(fill="x", pady=1)
                row.bind("<Button-1>", lambda _e, v=val: self._pick(v))
                row.bind(
                    "<Enter>",
                    lambda _e, r=row, ic=is_cur, sh=sel_hov, nh=norm_hov: r.configure(bg=sh if ic else nh),
                )
                row.bind(
                    "<Leave>",
                    lambda _e, r=row, bg0=row_bg: r.configure(bg=bg0),
                )

            if self._footer_actions:
                divider_col = pal.get("divider") or pal.get("border_soft", "#D4E0F3")
                divider = tk.Frame(inner, bg=divider_col, height=1)
                divider.pack(fill="x", padx=self._ds(4), pady=(self._ds(4), self._ds(3)))

                footer_fg = (
                    pal.get("muted")
                    or pal.get("text_muted")
                    or pal.get("subtle")
                    or pal.get("text_secondary")
                    or pal["ink"]
                )
                footer_bg = pal["surface"]
                footer_font = self._font
                if (
                    isinstance(self._font, (tuple, list))
                    and len(self._font) >= 2
                    and isinstance(self._font[1], (int, float))
                ):
                    footer_font = (self._font[0], max(8, int(self._font[1]) - 1))
                footer_py = self._ds(6)
                for label, action_cb in self._footer_actions:
                    act_row = tk.Label(
                        inner,
                        text=f"    {label}",
                        bg=footer_bg,
                        fg=footer_fg,
                        font=footer_font,
                        anchor="w",
                        padx=row_px,
                        pady=footer_py,
                        cursor="hand2",
                    )
                    act_row.pack(fill="x", pady=1)
                    act_row.bind(
                        "<Button-1>",
                        lambda _e, cb=action_cb: self._run_footer_action(cb),
                    )
                    act_row.bind(
                        "<Enter>",
                        lambda _e, r=act_row, nh=norm_hov: r.configure(bg=nh),
                    )
                    act_row.bind(
                        "<Leave>",
                        lambda _e, r=act_row, bg0=footer_bg: r.configure(bg=bg0),
                    )

            pop.update_idletasks()
            pop_h = pop.winfo_reqheight()
            pop_w = max(w, pop.winfo_reqwidth())
            try:
                scr_h = int(top.winfo_screenheight() or 0)
                if scr_h > 200 and (y + pop_h > scr_h - self._ds(16)):
                    alt_y = self.winfo_rooty() - pop_h - gap_y
                    if alt_y >= 8:
                        y = alt_y
            except Exception:
                pass
            pop.wm_geometry(f"{pop_w}x{pop_h}+{x}+{y}")
            pop.bind("<FocusOut>", self._close_popup)
            pop.bind("<Escape>", self._close_popup)
            pop.focus_force()
            self._popup = pop
        except Exception:
            self._close_popup()
