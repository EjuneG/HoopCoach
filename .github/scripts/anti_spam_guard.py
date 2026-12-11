#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
anti_spam_guard.py — GitHub Issue 评论区防毒/防投毒 Bot 自动卫士

针对公开仓库中高频出现的 LLM 驱动 ClickFix / InfoStealer 投毒 Bot：
- 仅依赖 Python 3 标准库，在 GitHub Actions 中秒级启动、零外部依赖；
- 通过 GITHUB_EVENT_PATH 读取事件 JSON（避免 workflow shell 插值注入风险）；
- 分级处置：
  * delete   : 明确命中远程下载执行 / PowerShell 混淆 / ClickFix 恶意载荷 -> 立即删除评论；
  * minimize : 陌生账号疑似密码压缩包钓鱼或极速英文 AI 模板诱导 -> 自动折叠为 SPAM；
  * allow    : 仓库维护者、协作白名单、正常玩家反馈 -> 放行。
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import json
import os
import re
import sys
import urllib.error
import urllib.request
from typing import Any

TRUSTED_ASSOCIATIONS = {"OWNER", "MEMBER", "COLLABORATOR"}

TRUSTED_LOGINS = {
    "hoopcoach-feedback-bot",
    "hoopcoach-feedback-bot[bot]",
    "github-actions[bot]",
    "dependabot[bot]",
}

# 零宽字符清理，对抗插入不可见字符绕过关键字扫描
_ZERO_WIDTH_RE = re.compile(r"[\u200b\u200c\u200d\u2060\ufeff]")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_URL_RE = re.compile(r"https?://[^\s<>)\"']+", re.IGNORECASE)

# 1. PowerShell 无文件远程执行（执行原语 + 拉取原语）
_PS_EXEC_RE = re.compile(
    r"(?:\biex\b|\binvoke-expression\b|\b(?:powershell|pwsh)(?:\.exe)?\b[^\n]{0,120}(?:\s-(?:c|command|e|enc|encodedcommand)\b|\|))",
    re.IGNORECASE,
)
_PS_FETCH_RE = re.compile(
    r"(?:\birm\b|\biwr\b|\binvoke-restmethod\b|\binvoke-webrequest\b|\bdownloadstring\b|\bdownloadfile\b|\bnet\.webclient\b|\bstart-bitstransfer\b)",
    re.IGNORECASE,
)
# 直接出现 iex (irm ...) 或 irm ... | iex 变体（允许中间夹括号/引号/变量）
_PS_IEX_IRM_COMBO_RE = re.compile(
    r"(?:\biex\b|\binvoke-expression\b)[\s(\"'`]{0,16}(?:\birm\b|\biwr\b|\binvoke-restmethod\b|\binvoke-webrequest\b)"
    r"|(?:\birm\b|\biwr\b|\binvoke-restmethod\b|\binvoke-webrequest\b)[^\n]{0,160}\|\s*(?:\biex\b|\binvoke-expression\b)",
    re.IGNORECASE,
)

# 2. PowerShell 混淆绕过特征（格式串拼域名、Base64 编码命令、char 拼接）
_PS_FORMAT_OBFUSCATION_RE = re.compile(
    r"(?:\birm\b|\biwr\b|\biex\b|\binvoke-(?:restmethod|webrequest|expression)\b)[^\n]{0,120}\{\d+\}[^\n]{0,80}-f\s*[\"']",
    re.IGNORECASE,
)
_PS_ENCODED_CMD_RE = re.compile(
    r"(?:\b(?:powershell|pwsh)(?:\.exe)?\b[^\n]{0,80}\s-(?:e|ec|enc|encodedcommand)\s+[A-Za-z0-9+/=]{24,}"
    r"|\bfrombase64string\b[^\n]{0,120}(?:\biex\b|\binvoke-expression\b|\bgetstring\b))",
    re.IGNORECASE,
)
_PS_CHAR_JOIN_RE = re.compile(
    r"(?:\birm\b|\biwr\b|\biex\b|\binvoke-(?:restmethod|webrequest|expression)\b)[^\n]{0,120}(?:\[char\]\s*\d+|-join\s*\()",
    re.IGNORECASE,
)

# 3. 通用系统下载即执行载荷（curl|sh, wget|sh, mshta, certutil, bitsadmin, regsvr32）
_UNIX_PIPE_EXEC_RE = re.compile(
    r"\b(?:curl|wget)\b[^\n|]{4,240}\|\s*(?:sudo\s+)?(?:ba|z|da|k)?sh\b"
    r"|\b(?:curl|wget)\b[^\n|]{4,240}\|\s*(?:python3?|perl|pwsh|powershell)\b",
    re.IGNORECASE,
)
_LOLBIN_DOWNLOAD_RE = re.compile(
    r"(?:\bmshta(?:\.exe)?\s+[\"']?https?://"
    r"|\bcertutil(?:\.exe)?\s+[^\n]{0,120}-urlcache\b"
    r"|\bbitsadmin(?:\.exe)?\s+[^\n]{0,120}/transfer\b"
    r"|\bregsvr32(?:\.exe)?\s+[^\n]{0,120}/i:https?://)",
    re.IGNORECASE,
)

# 4. 经典 ClickFix 社工引导 + 命令行粘贴执行
_CLICKFIX_PROMPT_RE = re.compile(
    r"(?:\bwin(?:dows)?\s*\+\s*[rx]\b|\bopen\s+(?:windows\s+)?powershell\b|\bopen\s+terminal\b|\bopen\s+run\s+dialog\b)",
    re.IGNORECASE,
)
_CLICKFIX_PASTE_RE = re.compile(
    r"(?:\bpaste\s+(?:this|the\s+following|and\s+run)\b|\bcopy\s*(?:&|and)\s*paste\b|\brun\s+this(?:\s+command)?\b)",
    re.IGNORECASE,
)
_CLICKFIX_PAYLOAD_HINT_RE = re.compile(
    r"(?:\birm\b|\biex\b|\biwr\b|\binvoke-restmethod\b|\binvoke-expression\b|\bcurl\b|\bwget\b|\bmshta\b|\bcmd\s+/c\b|\b-enc(?:odedcommand)?\b|\{\d+\}[^\n]{0,40}-f\s*[\"']|https?://)",
    re.IGNORECASE,
)

# 5. 中度可疑：外链压缩包/网盘 + 解压密码钓鱼
_ARCHIVE_OR_HOST_RE = re.compile(
    r"(?:\.(?:zip|7z|rar|exe|msi|scr|bat|cmd|ps1)\b|mediafire\.com|mega\.nz|dropbox\.com|gofile\.io|pixeldrain\.com|catbox\.moe|bit\.ly|tinyurl\.com|cutt\.ly|rb\.gy|is\.gd)",
    re.IGNORECASE,
)
_ARCHIVE_PASSWORD_RE = re.compile(
    r"(?:\b(?:password|passwd|pass|pwd|zip\s*pass(?:word)?|archive\s*pass(?:word)?|extract\s*pass(?:word)?)\s*[:=\-]\s*\S+|解压密码\s*[:：=]\s*\S+)",
    re.IGNORECASE,
)

# 6. 中度可疑：极速英文 AI 模板 + 系统/PowerShell/AppData 诱导
_AI_SPAM_OPENING_RE = re.compile(
    r"(?:\b(?:i\s+)?(?:hit|ran\s+into|had|encountered)\s+(?:this|the)\s+exact\s+(?:same\s+)?(?:thing|issue|bug|error|calc|weirdness|problem)\b"
    r"|\bfixed\s+it\s+completely\s+on\s+my\s+end\b"
    r"|\bhasn['’]t\s+come\s+back\s+since\b)",
    re.IGNORECASE,
)
_SUSPICIOUS_SYSTEM_GUIDE_RE = re.compile(
    r"(?:\bwin(?:dows)?\s*\+\s*[rx]\b|\bpowershell\b|\bcmd\.exe\b|\bappdata\b|\bregistry\b|\bregedit\b)",
    re.IGNORECASE,
)


@dataclasses.dataclass
class GuardDecision:
    action: str  # "allow" | "minimize" | "delete"
    reasons: list[str]
    author: str
    association: str
    comment_id: int | None = None
    comment_node_id: str = ""
    issue_number: int | None = None
    elapsed_seconds: float | None = None


def _normalize_text(text: str) -> str:
    cleaned = _ZERO_WIDTH_RE.sub("", text or "")
    return cleaned


def _parse_iso8601(ts: str | None) -> dt.datetime | None:
    if not ts:
        return None
    try:
        return dt.datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None


def _extract_external_urls(text: str, repo_full_name: str = "") -> list[str]:
    urls = _URL_RE.findall(text)
    repo_prefix = f"https://github.com/{repo_full_name.lower()}/" if repo_full_name else ""
    external: list[str] = []
    for u in urls:
        low = u.lower()
        if low.startswith("https://github.com/user-attachments/"):
            continue
        if repo_prefix and low.startswith(repo_prefix):
            continue
        external.append(u)
    return external


def evaluate_comment_event(event: dict[str, Any]) -> GuardDecision:
    """对 GitHub issue_comment 事件 JSON 进行纯规则安全评估。"""
    comment = event.get("comment") or {}
    issue = event.get("issue") or {}
    repo = event.get("repository") or {}

    user = comment.get("user") or {}
    author = str(user.get("login") or "").strip()
    association = str(comment.get("author_association") or "NONE").upper()
    body = _normalize_text(str(comment.get("body") or ""))
    repo_full_name = str(repo.get("full_name") or "")

    comment_id = comment.get("id")
    comment_node_id = str(comment.get("node_id") or "")
    issue_number = issue.get("number")

    issue_created = _parse_iso8601(issue.get("created_at"))
    comment_created = _parse_iso8601(comment.get("created_at"))
    elapsed_seconds: float | None = None
    if issue_created and comment_created:
        elapsed_seconds = (comment_created - issue_created).total_seconds()

    # 白名单直接放行
    if association in TRUSTED_ASSOCIATIONS or author.lower() in TRUSTED_LOGINS:
        return GuardDecision(
            action="allow",
            reasons=["trusted_author"],
            author=author,
            association=association,
            comment_id=comment_id,
            comment_node_id=comment_node_id,
            issue_number=issue_number,
            elapsed_seconds=elapsed_seconds,
        )

    if not body.strip():
        return GuardDecision(
            action="allow",
            reasons=["empty_body"],
            author=author,
            association=association,
            comment_id=comment_id,
            comment_node_id=comment_node_id,
            issue_number=issue_number,
            elapsed_seconds=elapsed_seconds,
        )

    delete_reasons: list[str] = []

    # 规则 1：PowerShell 无文件下载执行
    if _PS_IEX_IRM_COMBO_RE.search(body) or (_PS_EXEC_RE.search(body) and _PS_FETCH_RE.search(body)):
        delete_reasons.append("powershell_fileless_download_exec")

    # 规则 2：PowerShell 混淆绕过（格式串拼域名 / EncodedCommand / char 拼接）
    if _PS_FORMAT_OBFUSCATION_RE.search(body):
        delete_reasons.append("powershell_format_string_obfuscation")
    if _PS_ENCODED_CMD_RE.search(body):
        delete_reasons.append("powershell_encoded_command")
    if _PS_CHAR_JOIN_RE.search(body):
        delete_reasons.append("powershell_char_obfuscation")

    # 规则 3：Unix 管道下载执行 / Windows LOLBin 远端下载执行
    if _UNIX_PIPE_EXEC_RE.search(body):
        delete_reasons.append("shell_pipe_download_exec")
    if _LOLBIN_DOWNLOAD_RE.search(body):
        delete_reasons.append("windows_lolbin_remote_exec")

    # 规则 4：经典 ClickFix 社工诱导 + 粘贴恶意命令
    if (
        _CLICKFIX_PROMPT_RE.search(body)
        and _CLICKFIX_PASTE_RE.search(body)
        and _CLICKFIX_PAYLOAD_HINT_RE.search(body)
    ):
        delete_reasons.append("clickfix_social_engineering_command")

    if delete_reasons:
        return GuardDecision(
            action="delete",
            reasons=delete_reasons,
            author=author,
            association=association,
            comment_id=comment_id,
            comment_node_id=comment_node_id,
            issue_number=issue_number,
            elapsed_seconds=elapsed_seconds,
        )

    # 中度可疑（仅针对无仓库历史关联的陌生账号，只折叠隐藏不删，防误伤）
    minimize_reasons: list[str] = []
    if association == "NONE":
        external_urls = _extract_external_urls(body, repo_full_name)
        if external_urls and _ARCHIVE_OR_HOST_RE.search(body) and _ARCHIVE_PASSWORD_RE.search(body):
            minimize_reasons.append("password_protected_archive_lure")

        has_cjk = bool(_CJK_RE.search(body))
        is_fast_reply = elapsed_seconds is not None and 0 <= elapsed_seconds <= 180
        if (
            not has_cjk
            and is_fast_reply
            and _AI_SPAM_OPENING_RE.search(body)
            and (_SUSPICIOUS_SYSTEM_GUIDE_RE.search(body) or "```" in body)
        ):
            minimize_reasons.append("fast_english_ai_template_with_system_lure")

    if minimize_reasons:
        return GuardDecision(
            action="minimize",
            reasons=minimize_reasons,
            author=author,
            association=association,
            comment_id=comment_id,
            comment_node_id=comment_node_id,
            issue_number=issue_number,
            elapsed_seconds=elapsed_seconds,
        )

    return GuardDecision(
        action="allow",
        reasons=["clean"],
        author=author,
        association=association,
        comment_id=comment_id,
        comment_node_id=comment_node_id,
        issue_number=issue_number,
        elapsed_seconds=elapsed_seconds,
    )


def _github_request(
    url: str,
    token: str,
    method: str = "GET",
    payload: dict[str, Any] | None = None,
) -> tuple[int, str]:
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "HoopCoach-AntiSpamGuard",
    }
    data = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"GitHub API {method} {url} 失败 (HTTP {exc.code}): {err_body}") from exc


def delete_issue_comment(repo_full_name: str, comment_id: int, token: str, api_base: str) -> None:
    url = f"{api_base.rstrip('/')}/repos/{repo_full_name}/issues/comments/{comment_id}"
    _github_request(url, token, method="DELETE")


def minimize_issue_comment(comment_node_id: str, token: str, graphql_url: str) -> None:
    query = """
    mutation($subjectId: ID!) {
      minimizeComment(input: {subjectId: $subjectId, classifier: SPAM}) {
        minimizedComment {
          isMinimized
          minimizedReason
        }
      }
    }
    """
    _, raw = _github_request(
        graphql_url,
        token,
        method="POST",
        payload={"query": query, "variables": {"subjectId": comment_node_id}},
    )
    parsed = json.loads(raw or "{}")
    if parsed.get("errors"):
        raise RuntimeError(f"GraphQL minimizeComment 失败: {parsed['errors']}")


def _write_step_summary(decision: GuardDecision, dry_run: bool, body_preview: str) -> None:
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY", "").strip()
    if not summary_path:
        return
    mode_tag = " [DRY-RUN]" if dry_run else ""
    lines = [
        f"### Anti-Spam Comment Guard{mode_tag}",
        f"- **Action**: `{decision.action}`",
        f"- **Issue**: `#{decision.issue_number}` | **Comment ID**: `{decision.comment_id}`",
        f"- **Author**: `{decision.author}` (`{decision.association}`)",
        f"- **Reasons**: `{', '.join(decision.reasons)}`",
    ]
    if decision.elapsed_seconds is not None:
        lines.append(f"- **Seconds after issue opened**: `{decision.elapsed_seconds:.1f}s`")
    if decision.action != "allow":
        safe_preview = body_preview.replace("`", "'").replace("\n", " ")[:300]
        lines.append(f"- **Captured snippet (defanged)**: `{safe_preview}`")
    with open(summary_path, "a", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


def main() -> int:
    event_path = os.environ.get("GITHUB_EVENT_PATH", "").strip()
    if not event_path or not os.path.isfile(event_path):
        print("未找到 GITHUB_EVENT_PATH，跳过检查。")
        return 0

    with open(event_path, "r", encoding="utf-8") as f:
        event = json.load(f)

    # 手动 workflow_dispatch 干跑支持（通过 env 传入测试文本）
    if os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch":
        sample_body = os.environ.get("SAMPLE_COMMENT_BODY", "")
        sample_author = os.environ.get("SAMPLE_AUTHOR", "SuspiciousBot99")
        event = {
            "repository": {"full_name": os.environ.get("GITHUB_REPOSITORY", "")},
            "issue": {"number": 0, "created_at": "2026-01-01T00:00:00Z"},
            "comment": {
                "id": 0,
                "node_id": "",
                "user": {"login": sample_author},
                "author_association": "NONE",
                "created_at": "2026-01-01T00:00:45Z",
                "body": sample_body,
            },
        }
        dry_run = True
    else:
        dry_run = os.environ.get("DRY_RUN", "").strip().lower() in {"1", "true", "yes"}

    decision = evaluate_comment_event(event)
    body_preview = str((event.get("comment") or {}).get("body") or "")

    print(
        f"[anti-spam-guard] issue=#{decision.issue_number} comment={decision.comment_id} "
        f"author={decision.author} assoc={decision.association} "
        f"action={decision.action} reasons={decision.reasons}"
    )

    if decision.action == "allow":
        _write_step_summary(decision, dry_run, body_preview)
        return 0

    if dry_run:
        print("[anti-spam-guard] DRY_RUN=true，仅记录判定结果，不修改评论。")
        _write_step_summary(decision, dry_run, body_preview)
        return 0

    token = os.environ.get("GITHUB_TOKEN", "").strip()
    repo_full_name = str((event.get("repository") or {}).get("full_name") or os.environ.get("GITHUB_REPOSITORY", ""))
    api_base = os.environ.get("GITHUB_API_URL", "https://api.github.com")
    graphql_url = os.environ.get("GITHUB_GRAPHQL_URL", "https://api.github.com/graphql")

    if not token:
        raise RuntimeError("缺少 GITHUB_TOKEN，无法执行评论处置。")

    if decision.action == "delete":
        if not decision.comment_id or not repo_full_name:
            raise RuntimeError("缺少 comment_id 或 repository，无法删除评论。")
        delete_issue_comment(repo_full_name, int(decision.comment_id), token, api_base)
        print(f"[anti-spam-guard] 已自动删除高危恶意评论 #{decision.comment_id} (author={decision.author})。")
    elif decision.action == "minimize":
        if not decision.comment_node_id:
            raise RuntimeError("缺少 comment node_id，无法折叠评论。")
        minimize_issue_comment(decision.comment_node_id, token, graphql_url)
        print(f"[anti-spam-guard] 已将可疑评论 #{decision.comment_id} 折叠为 SPAM (author={decision.author})。")

    _write_step_summary(decision, dry_run, body_preview)
    return 0


if __name__ == "__main__":
    sys.exit(main())
