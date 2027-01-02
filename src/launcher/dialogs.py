#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
launcher/dialogs.py — HoopCoach 桌面控制台独立轻弹窗（共建图鉴确认卡、本机发送审计窗、1 分钟上手图例）。

设计边界：
- 仅承载与主轮询/配置写入解耦的 `tk.Toplevel` 弹窗构造，严格通过参数/回调与 `LQSNCoachDesktopApp` 交互；
- 保持 `app._crowd_optin_win` / `app._crowd_audit_win` 窗口句柄契约与外部 monkeypatch 注入能力完全兼容。
"""

from __future__ import annotations

import json
from typing import Any, Callable, Optional

try:
    import tkinter as _tk_default
    from tkinter import ttk as _ttk_default
except ImportError:
    _tk_default = None
    _ttk_default = None

import platform_compat as pc

from .theme import apply_win32_window_dark_titlebar
from .widgets import PillButton


def open_crowd_dict_optin_dialog(
    app: Any,
    *,
    tk_mod: Any = None,
    pill_button_cls: Any = None,
):
    """打开单次「共建共享新剧本图鉴」轻确认卡（平等双按钮，无视觉绑架，关闭即永久记住）。"""
    tk = _tk_default if tk_mod is None else tk_mod
    btn_cls = PillButton if pill_button_cls is None else pill_button_cls
    if tk is None or getattr(app, "root", None) is None:
        return None
    existing = getattr(app, "_crowd_optin_win", None)
    if existing is not None:
        try:
            if bool(existing.winfo_exists()):
                existing.lift()
                return existing
        except Exception:
            pass

    T = app._t()
    dlg = tk.Toplevel(app.root)
    app._crowd_optin_win = dlg
    dlg.title("新剧本开荒，一起探路图鉴 — HoopCoach")
    dlg.configure(bg=T["bg"])
    dlg.resizable(False, False)
    apply_win32_window_dark_titlebar(dlg, bool(getattr(app, "_is_dark_theme", False)))
    try:
        dlg.transient(app.root)
    except Exception:
        pass

    top = tk.Frame(dlg, bg=T["surface"])
    top.pack(side="top", fill="x")
    tk.Label(
        top,
        text="新剧本开荒，一起探路图鉴",
        bg=T["surface"],
        fg=T["ink"],
        font=app._font(12, bold=True),
        anchor="w",
        padx=app._s(18),
        pady=app._s(12),
    ).pack(fill="x")
    tk.Frame(top, bg=T["card_border"], height=2).pack(fill="x")

    # 底部平等双按钮（同等视觉权重，无主次逼迫与颜色绑架）
    btn_bar = tk.Frame(dlg, bg=T["bg"])
    btn_bar.pack(side="bottom", fill="x", padx=app._s(18), pady=(app._s(6), app._s(16)))
    btn_bar.columnconfigure(0, weight=1, uniform="optin_eq")
    btn_bar.columnconfigure(1, weight=1, uniform="optin_eq")

    btn_decline = btn_cls(
        btn_bar,
        text="暂不参与",
        command=lambda: app._apply_crowd_optin_decision(False),
        font=app._font(9, bold=True),
        outer_bg=T["bg"],
        bg=T["secondary_btn"],
        hover_bg=T["secondary_btn_hover"],
        fg=T["ink"],
        border=T["border_soft"],
        hover_border=T["blue"],
        disabled_bg=T["disabled_bg"],
        disabled_fg=T["disabled_fg"],
        radius=app._s(8),
        padx=app._s(12),
        pady=app._s(6),
        height=app._s(34),
    )
    btn_decline.grid(row=0, column=0, sticky="ew", padx=(0, app._s(10)))

    btn_enable = btn_cls(
        btn_bar,
        text="开启图鉴互助",
        command=lambda: app._apply_crowd_optin_decision(True),
        font=app._font(9, bold=True),
        outer_bg=T["bg"],
        bg=T["secondary_btn"],
        hover_bg=T["secondary_btn_hover"],
        fg=T["ink"],
        border=T["border_soft"],
        hover_border=T["blue"],
        disabled_bg=T["disabled_bg"],
        disabled_fg=T["disabled_fg"],
        radius=app._s(8),
        padx=app._s(12),
        pady=app._s(6),
        height=app._s(34),
    )
    btn_enable.grid(row=0, column=1, sticky="ew")

    # 主体事实卡片（2 条极简事实，零说教）
    body = tk.Frame(dlg, bg=T["bg"])
    body.pack(side="top", fill="both", expand=True, padx=app._s(18), pady=(app._s(14), app._s(8)))

    card = tk.Frame(
        body,
        bg=T["surface"],
        highlightbackground=T["border_soft"],
        highlightthickness=1,
        padx=app._s(14),
        pady=app._s(12),
    )
    card.pack(fill="both", expand=True)

    wrap_w = app._s(376)
    facts = (
        (
            "1. 一人遇到新道具，全服更快有参考",
            "跑局遇到不认识的新道具、扭蛋或数值改动时，仅匿名汇总编号与效果变化；绝不上传账号、昵称、阵容、战绩或截图，设置页随时可查发送记录或关闭。",
        ),
        (
            "2. 只问一次无打扰，不开也同享新图鉴",
            "大家探出的新图鉴经核实后会免费同步给全服。无论开不开，都能照常免费更新公共图鉴；点「暂不参与」不影响军师任何功能，本窗口只问一次、不再打扰。",
        ),
    )
    for idx, (ftitle, fbody) in enumerate(facts):
        if idx > 0:
            tk.Frame(card, bg=T["divider"], height=1).pack(fill="x", pady=app._s(10))
        tk.Label(
            card,
            text=ftitle,
            bg=T["surface"],
            fg=T["ink"],
            font=app._font(9, bold=True),
            anchor="w",
            justify="left",
            wraplength=wrap_w,
        ).pack(fill="x", pady=(0, app._s(4)))
        tk.Label(
            card,
            text=fbody,
            bg=T["surface"],
            fg=T["text_secondary"],
            font=app._font(9),
            anchor="w",
            justify="left",
            wraplength=wrap_w,
        ).pack(fill="x")

    dlg.protocol("WM_DELETE_WINDOW", lambda: app._apply_crowd_optin_decision(None))
    dlg.bind("<Escape>", lambda _e: app._apply_crowd_optin_decision(None))
    dlg._btn_enable = btn_enable
    dlg._btn_decline = btn_decline

    try:
        dlg.update_idletasks()
        avail_w, avail_h = app._get_screen_work_area()
        req_w = max(app._s(446), dlg.winfo_reqwidth())
        req_h = max(app._s(290), dlg.winfo_reqheight())
        init_w = min(req_w, max(420, avail_w - app._s(40)))
        init_h = min(req_h, max(280, avail_h - app._s(48)))
        pos_x = max(16, (avail_w - init_w) // 2)
        pos_y = max(16, (avail_h - init_h) // 2)
        dlg.geometry(f"{init_w}x{init_h}+{pos_x}+{pos_y}")
        if str(app.root.state()) == "withdrawn":
            dlg.withdraw()
        else:
            dlg.grab_set()
    except Exception:
        pass
    return dlg


def open_crowd_audit_dialog(
    app: Any,
    *,
    tk_mod: Any = None,
    ttk_mod: Any = None,
    pill_button_cls: Any = None,
    read_audit_log_fn: Optional[Callable[..., list[dict[str, Any]]]] = None,
    is_windows: Optional[bool] = None,
):
    """打开「本机最近发送记录」透明审计窗（读取 data/cache/crowd_upload_audit.jsonl 最近 20 条）。"""
    tk = _tk_default if tk_mod is None else tk_mod
    ttk = _ttk_default if ttk_mod is None else ttk_mod
    btn_cls = PillButton if pill_button_cls is None else pill_button_cls
    if tk is None or getattr(app, "root", None) is None:
        return None
    existing = getattr(app, "_crowd_audit_win", None)
    if existing is not None:
        try:
            if bool(existing.winfo_exists()):
                existing.destroy()
        except Exception:
            pass

    if read_audit_log_fn is None:
        import crowd_dict  # noqa: PLC0415

        read_audit_log_fn = crowd_dict.read_upload_audit_log
    use_win_font = pc.IS_WINDOWS if is_windows is None else bool(is_windows)

    T = app._t()
    dlg = tk.Toplevel(app.root)
    app._crowd_audit_win = dlg
    dlg.title("本机最近发送记录 — HoopCoach")
    dlg.configure(bg=T["bg"])
    apply_win32_window_dark_titlebar(dlg, bool(getattr(app, "_is_dark_theme", False)))
    try:
        dlg.transient(app.root)
    except Exception:
        pass

    top = tk.Frame(dlg, bg=T["surface"])
    top.pack(side="top", fill="x")
    tk.Label(
        top,
        text="本机最近发送记录（最多保留最近 20 条）",
        bg=T["surface"],
        fg=T["ink"],
        font=app._font(11, bold=True),
        anchor="w",
        padx=app._s(16),
        pady=app._s(11),
    ).pack(fill="x")
    tk.Frame(top, bg=T["card_border"], height=2).pack(fill="x")

    btn_bar = tk.Frame(dlg, bg=T["bg"])
    btn_bar.pack(side="bottom", fill="x", padx=app._s(16), pady=(app._s(6), app._s(14)))
    btn_close = btn_cls(
        btn_bar,
        text="关闭",
        command=dlg.destroy,
        font=app._font(9, bold=True),
        outer_bg=T["bg"],
        bg=T["secondary_btn"],
        hover_bg=T["secondary_btn_hover"],
        fg=T["ink"],
        border=T["border_soft"],
        hover_border=T["blue"],
        disabled_bg=T["disabled_bg"],
        disabled_fg=T["disabled_fg"],
        radius=app._s(8),
        padx=app._s(18),
        pady=app._s(5),
        height=app._s(31),
    )
    btn_close.pack(side="right")

    body = tk.Frame(dlg, bg=T["bg"])
    body.pack(side="top", fill="both", expand=True, padx=app._s(16), pady=(app._s(12), app._s(6)))

    entries = read_audit_log_fn(limit=20)
    if not entries:
        empty_card = tk.Frame(
            body,
            bg=T["surface"],
            highlightbackground=T["border_soft"],
            highlightthickness=1,
            padx=app._s(16),
            pady=app._s(24),
        )
        empty_card.pack(fill="both", expand=True)
        tk.Label(
            empty_card,
            text="本机尚未发送过任何观测记录",
            bg=T["surface"],
            fg=T["text_secondary"],
            font=app._font(10),
            anchor="center",
        ).pack(fill="both", expand=True)
    else:
        list_wrap = tk.Frame(
            body,
            bg=T["surface"],
            highlightbackground=T["border_soft"],
            highlightthickness=1,
        )
        list_wrap.pack(fill="both", expand=True)
        mono_family = "Consolas" if use_win_font else "DejaVu Sans Mono"
        txt = tk.Text(
            list_wrap,
            wrap="word",
            bg=T["surface"],
            fg=T["text_secondary"],
            relief="flat",
            bd=0,
            highlightthickness=0,
            font=(mono_family, 8),
            padx=app._s(10),
            pady=app._s(8),
        )
        if ttk is not None:
            sb = ttk.Scrollbar(list_wrap, orient="vertical", command=txt.yview)
            txt.configure(yscrollcommand=sb.set)
            sb.pack(side="right", fill="y")
        txt.pack(side="left", fill="both", expand=True)
        lines = []
        for idx, item in enumerate(reversed(entries), start=1):
            ts = str(item.get("ts") or "")
            key = str(item.get("obs_key") or "")
            kind = str(item.get("obs_kind") or "")
            grade = str(item.get("clean_grade") or "")
            payload_s = json.dumps(item.get("payload") or {}, ensure_ascii=False, separators=(",", ":"))
            lines.append(f"[{idx:02d}] {ts}  {key}  ({kind}/{grade})\n     {payload_s}")
        txt.insert("1.0", "\n\n".join(lines))
        txt.configure(state="disabled")

    dlg.bind("<Escape>", lambda _e: dlg.destroy())
    try:
        avail_w, avail_h = app._get_screen_work_area()
        init_w = min(app._s(520), max(440, avail_w - app._s(40)))
        init_h = min(app._s(360), max(280, avail_h - app._s(48)))
        pos_x = max(16, (avail_w - init_w) // 2)
        pos_y = max(16, (avail_h - init_h) // 2)
        dlg.geometry(f"{init_w}x{init_h}+{pos_x}+{pos_y}")
        if str(app.root.state()) == "withdrawn":
            dlg.withdraw()
    except Exception:
        pass
    return dlg


def open_quickstart_legend_dialog(
    app: Any,
    *,
    tk_mod: Any = None,
):
    """打开 1 屏清爽的「上手与角标图例」卡片窗（高 DPI 自适应 + 底栏常驻）。"""
    tk = _tk_default if tk_mod is None else tk_mod
    if tk is None or getattr(app, "root", None) is None:
        return None
    dlg = tk.Toplevel(app.root)
    dlg.title("上手与角标图例 — HoopCoach")
    dpi = max(1.0, min(3.0, float(getattr(app, "_dpi_scale", 1.0) or 1.0)))
    avail_w, avail_h = app._get_screen_work_area()
    scale_w = 1.0 + (dpi - 1.0) * 0.60
    scale_h = 1.0 + (dpi - 1.0) * 0.68
    init_w = min(int(round(520 * scale_w)), max(440, avail_w - 40))
    init_h = min(int(round(500 * scale_h)), max(420, avail_h - 48))
    pos_x = max(16, (avail_w - init_w) // 2)
    pos_y = max(16, (avail_h - init_h) // 2)
    T = app._t()
    dlg.geometry(f"{init_w}x{init_h}+{pos_x}+{pos_y}")
    dlg.minsize(min(int(round(460 * scale_w)), init_w), min(int(round(420 * scale_h)), init_h))
    dlg.configure(bg=T["bg"])
    apply_win32_window_dark_titlebar(dlg, bool(getattr(app, "_is_dark_theme", False)))
    dlg.transient(app.root)
    try:
        dlg.grab_set()
    except Exception:
        pass

    top = tk.Frame(dlg, bg=T["surface"])
    top.pack(side="top", fill="x")
    tk.Label(
        top,
        text="? 1 分钟上手与角标图例",
        bg=T["surface"],
        fg=T["ink"],
        font=app._font(12, bold=True),
        anchor="w",
        padx=16,
        pady=11,
    ).pack(fill="x")
    tk.Frame(top, bg=T["card_border"], height=2).pack(fill="x")

    # 底部确认按钮优先固定，防止高 DPI / 小屏被正文挤出窗外
    btn_wrap = tk.Frame(dlg, bg=T["bg"])
    btn_wrap.pack(side="bottom", fill="x", pady=(6, 14))
    tk.Button(
        btn_wrap,
        text="知道了",
        command=dlg.destroy,
        bg=T["primary"],
        fg="#FFFFFF",
        activebackground=T["primary_hover"],
        activeforeground="#FFFFFF",
        relief="flat",
        highlightbackground=T["card_border"],
        highlightthickness=2,
        font=app._font(9, bold=True),
        padx=22,
        pady=6,
        cursor="hand2",
    ).pack()

    body = tk.Frame(dlg, bg=T["bg"])
    body.pack(side="top", fill="both", expand=True, padx=16, pady=(12, 4))

    sections = [
        (
            T["primary"],
            "1. 贴身角标怎么看（颜色 / EV / 哨冲）",
            "• 橙金 ★ 首选：当前综合期望收益 (EV) 最高；灰蓝 🥈/🥉 为次选对比。\n"
            "• EV 数值：已折算 1200 折半、属性上限与经理充能后的等效属性分。\n"
            "• 哨冲 / 控体提示：支援口哨快满 70/100 熟度时自动提醒留体或冲线。",
        ),
        (
            T["blue"],
            "2. 个人角色 / 笔记 / 器材池自动同步",
            "• 无需任何手动录入！正常打开游戏或点「扫描历史战绩」，就会自动从本地日志识别你已有的角色、自备/好友笔记与 SSR 器材。\n"
            "• 首次进入开局选人页与作战室网页，即可直接看到按你手头库存算出的最优配对。",
        ),
        (
            T["ok_dot"],
            "3. 自动隐身与窗口化小提示",
            "• 贴身角标 100% 鼠标穿透，切到微信/浏览器或进大厅、过场与比赛时自动隐身。\n"
            "• 游戏画面内看不到角标时，请确认游戏设为「无边框窗口化」或「窗口化」（独占全屏会压住桌面置顶窗）。",
        ),
    ]

    wrap_w = max(320, init_w - 88)
    for bar_col, title_txt, desc_txt in sections:
        card = tk.Frame(
            body,
            bg=T["surface"],
            highlightbackground=T["card_border"],
            highlightthickness=1,
        )
        card.pack(fill="x", pady=(0, 10))
        tk.Frame(card, bg=bar_col, width=4).pack(side="left", fill="y")
        inner = tk.Frame(card, bg=T["surface"], padx=11, pady=9)
        inner.pack(side="left", fill="both", expand=True)
        tk.Label(
            inner,
            text=title_txt,
            bg=T["surface"],
            fg=T["ink"],
            font=app._font(9, bold=True),
            anchor="w",
        ).pack(fill="x", pady=(0, 4))
        tk.Label(
            inner,
            text=desc_txt,
            bg=T["surface"],
            fg=T["text_secondary"],
            font=app._font(8),
            anchor="w",
            justify="left",
            wraplength=wrap_w,
        ).pack(fill="x")
    return dlg


__all__ = [
    "open_crowd_audit_dialog",
    "open_crowd_dict_optin_dialog",
    "open_quickstart_legend_dialog",
]
