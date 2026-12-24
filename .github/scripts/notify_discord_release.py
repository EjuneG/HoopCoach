#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
notify_discord_release.py — HoopCoach 发版后自动推送更新卡片至 Discord 更新日志频道

设计要点：
1. 零第三方依赖（仅 Python 3 标准库），在 GitHub Actions Windows / Linux Runner 中秒级运行；
2. 直接消费 build_update_bundle.py 产出的 dist/manifest.json，自动过滤 GitHub Release
   顶部的安装与附件说明套话，仅向玩家呈现清爽的中文更新日志、热更体积与下载入口；
3. 显式携带 allowed_mentions={"parse": []}，防止更新日志中致谢 @贡献者 误艾特频道成员；
4. 所有日志与报错严格脱敏，绝不输出 Webhook URL 或 Token；未配置 Secret 时静默跳过返回 0。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

DEFAULT_REPO = "EjuneG/HoopCoach"
DEFAULT_SITE_URL = "https://ejuneg.github.io/HoopCoach/"
DEFAULT_ICON_URL = "https://ejuneg.github.io/HoopCoach/assets/site/logo.png"

# 配色：高优更新用暖琥珀金（呼应游戏内顶沿提示条），常规更新用清爽蓝
COLOR_NORMAL = 0x2563EB
COLOR_HIGH = 0xF59E0B

# Discord Embed description 硬上限 4096，留足余量给标题、字段与截断提示
MAX_EMBED_DESCRIPTION = 3600

ALLOWED_DISCORD_HOSTS = {
    "discord.com",
    "discordapp.com",
    "ptb.discord.com",
    "canary.discord.com",
}

_WEBHOOK_PATH_RE = re.compile(r"^/api(?:/v\d+)?/webhooks/\d+/[^/\s]+/?$")


def _format_size(num_bytes: Any) -> str:
    try:
        n = int(num_bytes)
    except (TypeError, ValueError):
        return ""
    if n <= 0:
        return ""
    if n >= 1024 * 1024:
        return f"{n / (1024 * 1024):.1f} MB"
    return f"{max(1, round(n / 1024))} KB"


def is_valid_discord_webhook_url(url: str) -> bool:
    """校验是否为合法的 HTTPS Discord Webhook URL，防止误配或非预期外发。"""
    raw = (url or "").strip()
    if not raw:
        return False
    try:
        parsed = urllib.parse.urlsplit(raw)
    except ValueError:
        return False
    if parsed.scheme != "https":
        return False
    host = (parsed.hostname or "").lower()
    if host not in ALLOWED_DISCORD_HOSTS:
        return False
    return bool(_WEBHOOK_PATH_RE.match(parsed.path or ""))


def _truncate_description(text: str, release_url: str, max_len: int = MAX_EMBED_DESCRIPTION) -> str:
    clean = (text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if len(clean) <= max_len:
        return clean
    suffix = f"\n\n…完整说明请查看 [Release 页面]({release_url})"
    budget = max(200, max_len - len(suffix))
    clipped = clean[:budget].rstrip()
    # 尽量截断在换行处，避免把 Markdown 加粗或链接腰斩
    last_nl = clipped.rfind("\n")
    if last_nl >= int(budget * 0.6):
        clipped = clipped[:last_nl].rstrip()
    return clipped + suffix


def _infer_repo(manifest: dict[str, Any], repo_arg: str = "") -> str:
    candidate = (repo_arg or "").strip().strip("/")
    if candidate:
        return candidate
    env_repo = (os.environ.get("GITHUB_REPOSITORY") or "").strip().strip("/")
    if env_repo:
        return env_repo
    for section_key in ("full", "patch"):
        sec = manifest.get(section_key)
        if isinstance(sec, dict):
            url = str(sec.get("url") or "")
            m = re.match(r"^https://github\.com/([^/]+/[^/]+)/releases/", url)
            if m:
                return m.group(1)
    return DEFAULT_REPO


def build_discord_payload(
    manifest: dict[str, Any],
    *,
    repo: str = "",
    site_url: str = DEFAULT_SITE_URL,
    icon_url: str = DEFAULT_ICON_URL,
) -> dict[str, Any]:
    """根据 manifest.json 构建面向玩家的 Discord Webhook JSON Payload。"""
    version = str(manifest.get("version") or "").strip()
    if not version:
        raise ValueError("manifest.json 缺少有效的 version 字段")

    app_name = str(manifest.get("app_name") or "HoopCoach").strip() or "HoopCoach"
    repo_slug = _infer_repo(manifest, repo)
    release_url = f"https://github.com/{repo_slug}/releases/tag/{version}"

    urgency = str(manifest.get("urgency") or "normal").strip().lower()
    is_high = urgency in ("high", "urgent", "critical")

    notes = str(manifest.get("notes") or "").strip() or f"{app_name} {version} 更新发布"
    hud_hint = str(manifest.get("hud_hint") or "").strip()

    # 若设置了精炼的 hud_hint 且未在正文中重复出现，作为顶部导语增强 3 秒扫读感
    desc_parts: list[str] = []
    if hud_hint and hud_hint not in notes:
        desc_parts.append(f"**{hud_hint}**")
    desc_parts.append(notes)
    description = _truncate_description("\n\n".join(desc_parts), release_url)

    patch_info = manifest.get("patch") if isinstance(manifest.get("patch"), dict) else {}
    patch_size_str = _format_size(patch_info.get("size"))
    patch_size_hint = f"约 {patch_size_str}，" if patch_size_str else ""

    full_info = manifest.get("full") if isinstance(manifest.get("full"), dict) else {}
    full_url = str(full_info.get("url") or "").strip() or release_url
    full_size_str = _format_size(full_info.get("size"))
    full_size_tag = f"（约 {full_size_str}）" if full_size_str else ""

    entry_links = [
        f"[Windows 便携包{full_size_tag}]({full_url})",
        f"[Release 页面]({release_url})",
    ]
    if site_url:
        entry_links.append(f"[官网与国内镜像]({site_url})")

    embed: dict[str, Any] = {
        "color": COLOR_HIGH if is_high else COLOR_NORMAL,
        "author": {
            "name": f"{app_name} 更新日志",
            "url": site_url or release_url,
        },
        "title": f"🏀 {app_name} {version} {'重要更新发布' if is_high else '更新发布'}",
        "url": release_url,
        "description": description,
        "fields": [
            {
                "name": "⚡ 已有旧版（推荐）",
                "value": f"直接打开 `HoopCoach.exe`，点顶部更新提示即可一键热更（{patch_size_hint}保留配置与战绩）。",
                "inline": False,
            },
            {
                "name": "📦 首次安装 / 相关入口",
                "value": " · ".join(entry_links),
                "inline": False,
            },
        ],
        "footer": {
            "text": f"{app_name} {version} · 纯只读日志解析",
        },
    }
    if icon_url:
        embed["author"]["icon_url"] = icon_url

    published_at = str(manifest.get("published_at") or "").strip()
    if re.match(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$", published_at):
        embed["timestamp"] = published_at

    return {
        "embeds": [embed],
        "allowed_mentions": {"parse": []},
    }


def post_discord_webhook(
    webhook_url: str,
    payload: dict[str, Any],
    *,
    timeout: float = 15.0,
    max_attempts: int = 3,
    sleep_fn=time.sleep,
) -> int:
    """发送 Webhook POST 请求，内置 429/5xx 短重试；错误信息绝不泄露 Webhook URL。"""
    if not is_valid_discord_webhook_url(webhook_url):
        raise ValueError("Discord Webhook URL 格式不合法（仅接受 https://discord.com/api/webhooks/...）")

    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {
        "Content-Type": "application/json; charset=utf-8",
        "Accept": "application/json",
        # Discord/Cloudflare 会拦截默认 Python-urllib UA，必须显式提供合规 UA
        "User-Agent": "HoopCoach-ReleaseNotifier/1.0 (+https://github.com/EjuneG/HoopCoach)",
    }

    last_err = ""
    for attempt in range(1, max(1, max_attempts) + 1):
        req = urllib.request.Request(webhook_url.strip(), data=data, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return int(getattr(resp, "status", 204))
        except urllib.error.HTTPError as exc:
            status = int(exc.code)
            err_body = ""
            try:
                err_body = exc.read().decode("utf-8", errors="replace")
            except Exception:
                pass
            if status == 429 and attempt < max_attempts:
                retry_after = 2.0
                try:
                    body_obj = json.loads(err_body or "{}")
                    if isinstance(body_obj, dict) and body_obj.get("retry_after") is not None:
                        retry_after = float(body_obj["retry_after"])
                except Exception:
                    hdr_ra = exc.headers.get("Retry-After") if exc.headers else None
                    if hdr_ra:
                        try:
                            retry_after = float(hdr_ra)
                        except ValueError:
                            pass
                sleep_fn(min(max(0.5, retry_after), 10.0))
                continue
            if 500 <= status < 600 and attempt < max_attempts:
                sleep_fn(min(2.0 * attempt, 6.0))
                continue
            snippet = err_body.strip().replace("\n", " ")[:240]
            last_err = f"Discord Webhook 返回 HTTP {status}" + (f": {snippet}" if snippet else "")
            raise RuntimeError(last_err) from None
        except urllib.error.URLError as exc:
            if attempt < max_attempts:
                sleep_fn(min(2.0 * attempt, 6.0))
                continue
            last_err = f"连接 Discord Webhook 网络失败: {exc.reason}"
            raise RuntimeError(last_err) from None

    raise RuntimeError(last_err or "Discord Webhook 推送失败")


def _write_step_summary(version: str, status_text: str) -> None:
    summary_path = (os.environ.get("GITHUB_STEP_SUMMARY") or "").strip()
    if not summary_path:
        return
    try:
        with open(summary_path, "a", encoding="utf-8") as f:
            f.write(f"### Discord 更新日志播报\n- **版本**: `{version}`\n- **状态**: {status_text}\n")
    except Exception:
        pass


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    parser = argparse.ArgumentParser(description="将 HoopCoach 发版更新卡片推送至 Discord 更新日志频道")
    parser.add_argument("--manifest", default="dist/manifest.json", help="发版生成的 manifest.json 路径")
    parser.add_argument("--repo", default="", help="GitHub 仓库 owner/repo（默认读 GITHUB_REPOSITORY）")
    parser.add_argument("--site-url", default=DEFAULT_SITE_URL, help="官网链接")
    parser.add_argument("--icon-url", default=DEFAULT_ICON_URL, help="Embed 左上角图标 URL")
    parser.add_argument("--dry-run", action="store_true", help="仅打印构建后的 JSON Payload，不发起网络请求")
    args = parser.parse_args(argv)

    manifest_path = os.path.abspath(args.manifest)
    if not os.path.isfile(manifest_path):
        print(f"[discord-notify] 未找到 manifest 文件: {manifest_path}", file=sys.stderr)
        return 1

    with open(manifest_path, "r", encoding="utf-8") as f:
        manifest = json.load(f)
    if not isinstance(manifest, dict):
        print("[discord-notify] manifest.json 内容格式异常（非 JSON 对象）", file=sys.stderr)
        return 1

    payload = build_discord_payload(
        manifest,
        repo=args.repo,
        site_url=args.site_url,
        icon_url=args.icon_url,
    )
    version = str(manifest.get("version") or "unknown")

    if args.dry_run:
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return 0

    webhook_url = (
        os.environ.get("DISCORD_WEBHOOK_URL")
        or os.environ.get("DISCORD_CHANGELOG_WEBHOOK")
        or ""
    ).strip()
    if not webhook_url:
        print(f"[discord-notify] 未配置 DISCORD_CHANGELOG_WEBHOOK Secret，已跳过 {version} 的 Discord 播报。")
        _write_step_summary(version, "已跳过（未配置 `DISCORD_CHANGELOG_WEBHOOK` Secret）")
        return 0

    status = post_discord_webhook(webhook_url, payload)
    print(f"[discord-notify] 已成功推送 {version} 更新卡片至 Discord 更新日志频道 (HTTP {status})。")
    _write_step_summary(version, f"已推送至更新日志频道 (HTTP `{status}`)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
