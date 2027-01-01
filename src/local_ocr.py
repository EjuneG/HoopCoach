#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
local_ocr.py — 通用开放文本/昵称纯本地 OCR 与指纹退化模块（供 P1-B 笔记三池 & P1-C 借卡大佬复用）

安全与依赖边界：
- 100% 纯只读、零内存读取、零 Hook DLL、零模拟键鼠输入；
- 零新第三方 pip 依赖（仅 Python 标准库 + Pillow），100% 兼容 Windows rt1 冻结壳；
- Windows 10/11 零依赖调用系统内置 Windows.Media.Ocr（通过短超时 PowerShell EncodedCommand + 环境变量传参，杜绝命令行注入）；
- Linux / 无语言包 / 测试环境自动优雅降级，并支持可注入自定义后端（便于单测与扩展）；
- 提供已知昵称模糊编辑距离纠偏与昵称条感知指纹退化槽位 (`v_nick_<hex>`)，便于后续日志自动回填真名。
"""

from __future__ import annotations

import atexit
import base64
from collections import OrderedDict
import hashlib
import io
import json
import os
import queue
import re
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
from typing import Callable, Iterable, Optional

try:
    from PIL import Image
except Exception:  # pragma: no cover
    Image = None  # type: ignore

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

from visual_primitives import img_pixels

IS_WINDOWS = sys.platform == "win32"

# 游戏界面占位词黑名单：这些词绝不是真实好友昵称
OCR_PLACEHOLDER_WORDS = frozenset({
    "好友",
    "好友助战",
    "助战",
    "协会",
    "协会助战",
    "我的",
    "默认",
    "玩家",
    "coach",
    "friend",
    "guild",
    "borrow",
    "租借",
    "已借",
    "已借用",
    "今日已借",
})

_NICK_FP_RE = re.compile(r"^v_nick_([0-9a-f]{8,32})$")

# Windows.Media.Ocr (zh-Hans/zh-Hant/ja) 会把每个汉字拆成独立 OcrWord 再用空格拼接，
# 例如 "投 射 增 加 + +"、"主 力 投 射 + 72"、"免 费"；精准折叠 CJK 伪空格，同时保留英文词间空格与 "100 90" 打折双价。
_CJK_CLASS = r"\u3000-\u303f\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uff00-\uffef"
_RE_WINRT_CJK_CJK = re.compile(rf"(?<=[{_CJK_CLASS}])\s+(?=[{_CJK_CLASS}])")
_RE_WINRT_CJK_SYM = re.compile(rf"(?<=[{_CJK_CLASS}])\s+(?=[\d\+\-%\[\]\(\)（）【】,，.。:：!！?？/·・•])")
_RE_WINRT_SYM_CJK = re.compile(rf"(?<=[\d\+\-%\[\]\(\)（）【】,，.。:：!！?？/·・•])\s+(?=[{_CJK_CLASS}])")
_RE_WINRT_PLUS_PLUS = re.compile(r"(?<=\+)\s+(?=\+)")
_RE_WINRT_PLUS_DIGIT = re.compile(r"(?<=\+)\s+(?=\d)")
_RE_WINRT_DIGIT_PCT = re.compile(r"(?<=\d)\s+(?=%)")


def collapse_cjk_ocr_spaces(text: str) -> str:
    """折叠 Windows.Media.Ocr 中文逐字插空格噪点，保留英文词间空格与空格分隔的独立数字（如 '100 90'）。"""
    s = str(text or "")
    if not s or " " not in s and "\t" not in s:
        return s
    s = _RE_WINRT_CJK_CJK.sub("", s)
    s = _RE_WINRT_CJK_SYM.sub("", s)
    s = _RE_WINRT_SYM_CJK.sub("", s)
    s = _RE_WINRT_PLUS_PLUS.sub("", s)
    s = _RE_WINRT_PLUS_DIGIT.sub("", s)
    s = _RE_WINRT_DIGIT_PCT.sub("", s)
    return s

# Windows.Media.Ocr PowerShell WinRT 脚本（通过环境变量接收图片路径与语言，杜绝路径引号/元字符注入）
# 严禁操作 [Console]::InputEncoding/OutputEncoding：在 PyInstaller console=False + CREATE_NO_WINDOW 无控制台句柄下会抛 IOException 崩溃，
# 一律改为基于 OpenStandardOutput 的无 BOM UTF-8 StreamWriter 直接写 stdout 管道；
# 同时用 .NET File.ReadAllBytes + MemoryStream + AsRandomAccessStream 彻底绕开 StorageFile.GetFileFromPathAsync（免疫 8.3 短路径/中文路径/ACL 失败）。
_WINRT_OCR_PS_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$utf8Out = [System.IO.StreamWriter]::new([Console]::OpenStandardOutput(), [System.Text.UTF8Encoding]::new($false))
$utf8Out.AutoFlush = $true
$imgPath = $env:LQSN_OCR_IMG
$langTag = $env:LQSN_OCR_LANG
if ([string]::IsNullOrWhiteSpace($imgPath) -or -not (Test-Path -LiteralPath $imgPath)) {
    $utf8Out.WriteLine((@{ ok = $false; error = 'image_not_found'; text = ''; lines = @() } | ConvertTo-Json -Compress))
    exit 0
}
function Format-WinRtError($step, $ex) {
    $cur = $ex
    while ($null -ne $cur) {
        if ($cur -is [System.AggregateException] -and $cur.InnerExceptions.Count -gt 0) {
            $cur = $cur.InnerExceptions[0]
            continue
        }
        if ($null -ne $cur.InnerException) {
            $cur = $cur.InnerException
            continue
        }
        break
    }
    if ($null -eq $cur) { return "[$step] unknown_winrt_error" }
    $hr = ('0x{0:X8}' -f ($cur.HResult -band 0xFFFFFFFF))
    return "[$step] $($cur.GetType().Name)($hr): $($cur.Message)"
}
$step = 'init'
try {
    Add-Type -AssemblyName System.Runtime.WindowsRuntime
    $asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
        $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
    })[0]
    function Await-WinRt($op, $resultType) {
        $task = $asTaskGeneric.MakeGenericMethod($resultType).Invoke($null, @($op))
        return $task.GetAwaiter().GetResult()
    }

    $null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType=WindowsRuntime]
    $null = [Windows.Graphics.Imaging.BitmapPixelFormat, Windows.Graphics.Imaging, ContentType=WindowsRuntime]
    $null = [Windows.Graphics.Imaging.BitmapAlphaMode, Windows.Graphics.Imaging, ContentType=WindowsRuntime]
    $null = [Windows.Graphics.Imaging.SoftwareBitmap, Windows.Graphics.Imaging, ContentType=WindowsRuntime]
    $null = [Windows.Media.Ocr.OcrEngine, Windows.Media.Ocr, ContentType=WindowsRuntime]
    $null = [Windows.Media.Ocr.OcrResult, Windows.Media.Ocr, ContentType=WindowsRuntime]
    $null = [Windows.Globalization.Language, Windows.Globalization, ContentType=WindowsRuntime]

    $step = 'engine'
    $engine = $null
    if (-not [string]::IsNullOrWhiteSpace($langTag)) {
        try {
            $lang = [Windows.Globalization.Language]::new($langTag)
            if ([Windows.Media.Ocr.OcrEngine]::IsLanguageSupported($lang)) {
                $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($lang)
            }
        } catch {
            $engine = $null
        }
    }
    if ($null -eq $engine) {
        $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
    }
    if ($null -eq $engine) {
        $utf8Out.WriteLine((@{ ok = $false; error = 'ocr_language_unavailable'; text = ''; lines = @() } | ConvertTo-Json -Compress))
        exit 0
    }

    $step = 'read_file'
    $bytes = [System.IO.File]::ReadAllBytes($imgPath)
    $ms = $null
    $stream = $null
    $bitmap = $null
    try {
        $step = 'stream'
        $ms = [System.IO.MemoryStream]::new($bytes)
        $stream = [System.IO.WindowsRuntimeStreamExtensions]::AsRandomAccessStream($ms)
        $step = 'decode'
        $decoder = Await-WinRt ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
        $step = 'bitmap'
        $bitmap = Await-WinRt ($decoder.GetSoftwareBitmapAsync([Windows.Graphics.Imaging.BitmapPixelFormat]::Bgra8, [Windows.Graphics.Imaging.BitmapAlphaMode]::Premultiplied)) ([Windows.Graphics.Imaging.SoftwareBitmap])
        $step = 'recognize'
        $ocrRes = Await-WinRt ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
        $lines = @()
        foreach ($ln in $ocrRes.Lines) {
            if ($ln.Text) {
                $lines += [string]$ln.Text
            }
        }
        $utf8Out.WriteLine((@{ ok = $true; error = ''; text = [string]$ocrRes.Text; lines = $lines } | ConvertTo-Json -Compress))
    } finally {
        if ($null -ne $bitmap) { try { $bitmap.Dispose() } catch {} }
        if ($null -ne $stream) { try { $stream.Dispose() } catch {} }
        if ($null -ne $ms) { try { $ms.Dispose() } catch {} }
    }
} catch {
    $utf8Out.WriteLine((@{ ok = $false; error = (Format-WinRtError $step $_.Exception); text = ''; lines = @() } | ConvertTo-Json -Compress))
}
""".strip()

_WINRT_OCR_ENCODED_CMD = base64.b64encode(_WINRT_OCR_PS_SCRIPT.encode("utf-16-le")).decode("ascii")

# Windows.Media.Ocr 常驻单进程管道脚本：整个跟拍会话仅冷启一次 PowerShell，后续每条昵称仅 ~15~30ms
# 同样基于 OpenStandardInput/OpenStandardOutput + UTF-8 StreamReader/StreamWriter，彻底免疫无控制台句柄崩溃与代码页乱码；
# 优先通过 stdin JSON 直接接收 PNG base64 走内存流解码（零临时文件、零 8.3 短路径/中文路径/杀软锁文件风险），同时兼容 path 字段。
_WINRT_OCR_PERSISTENT_PS_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$utf8In = [System.IO.StreamReader]::new([Console]::OpenStandardInput(), [System.Text.Encoding]::UTF8)
$utf8Out = [System.IO.StreamWriter]::new([Console]::OpenStandardOutput(), [System.Text.UTF8Encoding]::new($false))
$utf8Out.AutoFlush = $true
function Format-WinRtError($step, $ex) {
    $cur = $ex
    while ($null -ne $cur) {
        if ($cur -is [System.AggregateException] -and $cur.InnerExceptions.Count -gt 0) {
            $cur = $cur.InnerExceptions[0]
            continue
        }
        if ($null -ne $cur.InnerException) {
            $cur = $cur.InnerException
            continue
        }
        break
    }
    if ($null -eq $cur) { return "[$step] unknown_winrt_error" }
    $hr = ('0x{0:X8}' -f ($cur.HResult -band 0xFFFFFFFF))
    return "[$step] $($cur.GetType().Name)($hr): $($cur.Message)"
}
try {
    Add-Type -AssemblyName System.Runtime.WindowsRuntime
    $asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
        $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
    })[0]
    function Await-WinRt($op, $resultType) {
        $task = $asTaskGeneric.MakeGenericMethod($resultType).Invoke($null, @($op))
        return $task.GetAwaiter().GetResult()
    }
    $null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType=WindowsRuntime]
    $null = [Windows.Graphics.Imaging.BitmapPixelFormat, Windows.Graphics.Imaging, ContentType=WindowsRuntime]
    $null = [Windows.Graphics.Imaging.BitmapAlphaMode, Windows.Graphics.Imaging, ContentType=WindowsRuntime]
    $null = [Windows.Graphics.Imaging.SoftwareBitmap, Windows.Graphics.Imaging, ContentType=WindowsRuntime]
    $null = [Windows.Media.Ocr.OcrEngine, Windows.Media.Ocr, ContentType=WindowsRuntime]
    $null = [Windows.Media.Ocr.OcrResult, Windows.Media.Ocr, ContentType=WindowsRuntime]
    $null = [Windows.Globalization.Language, Windows.Globalization, ContentType=WindowsRuntime]
    $engineCache = @{}
    function Get-OcrEngine($langTag) {
        $key = if ([string]::IsNullOrWhiteSpace($langTag)) { '__default__' } else { $langTag }
        if ($engineCache.ContainsKey($key)) { return $engineCache[$key] }
        $eng = $null
        if (-not [string]::IsNullOrWhiteSpace($langTag)) {
            try {
                $lang = [Windows.Globalization.Language]::new($langTag)
                if ([Windows.Media.Ocr.OcrEngine]::IsLanguageSupported($lang)) {
                    $eng = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($lang)
                }
            } catch { $eng = $null }
        }
        if ($null -eq $eng) {
            $eng = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
        }
        $engineCache[$key] = $eng
        return $eng
    }
    $utf8Out.WriteLine((@{ ready = $true } | ConvertTo-Json -Compress))
    while ($null -ne ($line = $utf8In.ReadLine())) {
        if ($line -eq '__QUIT__') { break }
        $step = 'parse_req'
        try {
            $req = $line | ConvertFrom-Json
            $b64 = [string]$req.b64
            $imgPath = [string]$req.path
            $langTag = [string]$req.lang
            $bytes = $null
            if (-not [string]::IsNullOrWhiteSpace($b64)) {
                $step = 'decode_b64'
                $bytes = [Convert]::FromBase64String($b64)
            } elseif (-not [string]::IsNullOrWhiteSpace($imgPath) -and (Test-Path -LiteralPath $imgPath)) {
                $step = 'read_file'
                $bytes = [System.IO.File]::ReadAllBytes($imgPath)
            } else {
                $utf8Out.WriteLine((@{ ok = $false; error = 'image_not_found'; text = ''; lines = @() } | ConvertTo-Json -Compress))
                continue
            }
            $step = 'engine'
            $engine = Get-OcrEngine $langTag
            if ($null -eq $engine) {
                $utf8Out.WriteLine((@{ ok = $false; error = 'ocr_language_unavailable'; text = ''; lines = @() } | ConvertTo-Json -Compress))
                continue
            }
            $ms = $null
            $stream = $null
            $bitmap = $null
            try {
                $step = 'stream'
                $ms = [System.IO.MemoryStream]::new($bytes)
                $stream = [System.IO.WindowsRuntimeStreamExtensions]::AsRandomAccessStream($ms)
                $step = 'decode'
                $decoder = Await-WinRt ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
                $step = 'bitmap'
                $bitmap = Await-WinRt ($decoder.GetSoftwareBitmapAsync([Windows.Graphics.Imaging.BitmapPixelFormat]::Bgra8, [Windows.Graphics.Imaging.BitmapAlphaMode]::Premultiplied)) ([Windows.Graphics.Imaging.SoftwareBitmap])
                $step = 'recognize'
                $ocrRes = Await-WinRt ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
                $lines = @()
                foreach ($ln in $ocrRes.Lines) {
                    if ($ln.Text) { $lines += [string]$ln.Text }
                }
                $utf8Out.WriteLine((@{ ok = $true; error = ''; text = [string]$ocrRes.Text; lines = $lines } | ConvertTo-Json -Compress))
            } finally {
                if ($null -ne $bitmap) { try { $bitmap.Dispose() } catch {} }
                if ($null -ne $stream) { try { $stream.Dispose() } catch {} }
                if ($null -ne $ms) { try { $ms.Dispose() } catch {} }
            }
        } catch {
            $utf8Out.WriteLine((@{ ok = $false; error = (Format-WinRtError $step $_.Exception); text = ''; lines = @() } | ConvertTo-Json -Compress))
        }
    }
} catch {
    $utf8Out.WriteLine((@{ ready = $false; error = (Format-WinRtError 'startup' $_.Exception) } | ConvertTo-Json -Compress))
}
""".strip()

_WINRT_OCR_PERSISTENT_ENCODED_CMD = base64.b64encode(
    _WINRT_OCR_PERSISTENT_PS_SCRIPT.encode("utf-16-le")
).decode("ascii")


def clean_ocr_text(text: str) -> str:
    """清洗 OCR 输出中的控制字符、多余空白与首尾装饰杂符。"""
    s = unicodedata.normalize("NFKC", str(text or ""))
    s = re.sub(r"[\x00-\x1f\x7f]", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    s = s.strip("`'\"“”‘’|[](){}【】<>《》·•:：;；,，.。~～!！?？-_—")
    return s.strip()


def normalize_for_match(text: str) -> str:
    """用于编辑距离比对的标准化字符串（保留中英文与数字，忽略大小写与标点空格）。"""
    s = unicodedata.normalize("NFKC", str(text or "")).lower()
    chars: list[str] = []
    for ch in s:
        cat = unicodedata.category(ch)
        if cat.startswith(("L", "N")):
            chars.append(ch)
    return "".join(chars)


def levenshtein_distance(a: str, b: str) -> int:
    """纯 Python Levenshtein 编辑距离。"""
    if a == b:
        return 0
    la, lb = len(a), len(b)
    if la == 0:
        return lb
    if lb == 0:
        return la
    if la < lb:
        a, b = b, a
        la, lb = lb, la
    prev = list(range(lb + 1))
    for i, ca in enumerate(a, 1):
        curr = [i] + [0] * lb
        for j, cb in enumerate(b, 1):
            cost = 0 if ca == cb else 1
            curr[j] = min(
                prev[j] + 1,      # delete
                curr[j - 1] + 1,  # insert
                prev[j - 1] + cost,
            )
        prev = curr
    return prev[lb]


def normalized_edit_similarity(a: str, b: str) -> float:
    """归一化编辑相似度 [0.0, 1.0]。"""
    if not a and not b:
        return 1.0
    if not a or not b:
        return 0.0
    dist = levenshtein_distance(a, b)
    return max(0.0, 1.0 - dist / float(max(len(a), len(b))))


def match_known_nickname(
    raw_text: str,
    known_names: Iterable[str],
    *,
    min_similarity: float = 0.55,
    min_gap: float = 0.05,
    allow_short_fuzzy: bool = False,
) -> dict:
    """
    将 OCR 原始识别结果与日志真值好友名/词典做模糊编辑距离匹配纠偏。

    返回：
    {
        "matched": bool,
        "name": str,          # 命中时为标准真名，未命中时为清洗后的 raw_text
        "raw_text": str,
        "similarity": float,
        "distance": int,
        "method": str,        # "exact" | "fuzzy" | "ambiguous" | "unmatched" | "empty"
    }
    """
    cleaned = clean_ocr_text(raw_text)
    raw_norm = normalize_for_match(cleaned)
    if not raw_norm:
        return {
            "matched": False,
            "name": "",
            "raw_text": cleaned,
            "similarity": 0.0,
            "distance": 0,
            "method": "empty",
        }

    # 去重并保留原名
    candidates: list[tuple[str, str]] = []
    seen_norm: set[str] = set()
    for kn in known_names or ():
        orig = str(kn or "").strip()
        kn_norm = normalize_for_match(orig)
        if not orig or not kn_norm or kn_norm in seen_norm:
            continue
        seen_norm.add(kn_norm)
        candidates.append((orig, kn_norm))

    if not candidates:
        return {
            "matched": False,
            "name": cleaned,
            "raw_text": cleaned,
            "similarity": 0.0,
            "distance": len(raw_norm),
            "method": "unmatched",
        }

    # 1. 精确归一化匹配
    for orig, kn_norm in candidates:
        if raw_norm == kn_norm:
            return {
                "matched": True,
                "name": orig,
                "raw_text": cleaned,
                "similarity": 1.0,
                "distance": 0,
                "method": "exact",
            }

    # 2. 编辑距离 + 子串容错打分
    scored: list[tuple[float, int, str, str]] = []
    for orig, kn_norm in candidates:
        dist = levenshtein_distance(raw_norm, kn_norm)
        max_len = max(len(raw_norm), len(kn_norm))
        min_len = min(len(raw_norm), len(kn_norm))
        sim = 1.0 - dist / float(max_len)

        # 处理 OCR 常见前后夹杂 1~2 个杂字符（如截到头像边角符号或截断末字）
        is_substr = min_len >= 2 and (raw_norm in kn_norm or kn_norm in raw_norm)
        if is_substr and (max_len - min_len) <= 2:
            sim = min(0.95, max(sim, min_len / float(max_len) + 0.14))

        # 短名防误伤闸门：开放好友昵称 <=2 字符禁止盲猜；封闭小词典（如 48 名球员简称）可显式开启 allow_short_fuzzy + min_gap 防歧义
        if not allow_short_fuzzy:
            if max_len <= 2 and dist >= 1 and not is_substr:
                sim = min(sim, 0.40)
            elif max_len == 3 and dist > 1 and not is_substr:
                sim = min(sim, 0.45)

        scored.append((sim, -dist, orig, kn_norm))

    scored.sort(reverse=True)
    best_sim, neg_best_dist, best_orig, _ = scored[0]
    best_dist = -neg_best_dist
    second_sim = scored[1][0] if len(scored) > 1 else 0.0

    if best_sim < min_similarity:
        return {
            "matched": False,
            "name": cleaned,
            "raw_text": cleaned,
            "similarity": round(best_sim, 4),
            "distance": best_dist,
            "method": "unmatched",
        }

    if len(scored) > 1 and best_sim < 0.92 and (best_sim - second_sim) < min_gap:
        return {
            "matched": False,
            "name": cleaned,
            "raw_text": cleaned,
            "similarity": round(best_sim, 4),
            "distance": best_dist,
            "method": "ambiguous",
        }

    return {
        "matched": True,
        "name": best_orig,
        "raw_text": cleaned,
        "similarity": round(best_sim, 4),
        "distance": best_dist,
        "method": "fuzzy",
    }


def is_nickname_fingerprint(name: str) -> bool:
    """判断字符串是否为昵称条图像指纹临时槽位（如 v_nick_0123456789abcdef）。"""
    return bool(_NICK_FP_RE.match(str(name or "").strip()))


def compute_nickname_strip_fingerprint(img, *, prefix: str = "v_nick_") -> str:
    """
    将好友/协会昵称条裁剪图像转换为稳定的 64-bit 混合 dHash 感知指纹临时槽位（v_nick_<16hex>）。
    特点：
    - 纯 Pillow 零第三方依赖，对分辨率缩放与轻微亮度/抗锯齿抖动鲁棒；
    - 同一好友昵称条跨帧/跨分辨率输出相同或极近汉明距离的指纹；
    - 便于后续玩家实际借卡上场触发日志真值时，自动按指纹回填并绑定真实昵称。
    """
    if Image is None or img is None:
        return ""
    try:
        gray = img.convert("L")
        w, h = gray.size
        if w < 4 or h < 4:
            return ""
        # 适度内缩 2px 避开外框线干扰
        mx = 1 if w >= 12 else 0
        my = 1 if h >= 10 else 0
        if mx or my:
            gray = gray.crop((mx, my, w - mx, h - my))

        pxs = img_pixels(gray)
        if not pxs:
            return ""
        lo = min(pxs)
        hi = max(pxs)

        # 纯色空白条退化为稳定亮度摘要，避免全 0 碰撞
        if hi - lo < 10:
            mean_v = int(round(sum(pxs) / float(len(pxs))))
            digest = hashlib.sha256(f"flat:{mean_v // 8}:{w}x{h}".encode("ascii")).hexdigest()[:16]
            return f"{prefix}{digest}"

        # 线性对比度拉伸，增强跨亮度一致性
        span = float(hi - lo)
        stretched = Image.new("L", gray.size)
        stretched.putdata([int(round((v - lo) * 255.0 / span)) for v in pxs])

        resample = getattr(getattr(Image, "Resampling", Image), "BILINEAR", 2)
        # 32-bit 水平梯度 dHash (9x4)
        h_img = stretched.resize((9, 4), resample)
        h_px = img_pixels(h_img)
        bits = 0
        for row in range(4):
            base = row * 9
            for col in range(8):
                bits = (bits << 1) | (1 if h_px[base + col] > h_px[base + col + 1] else 0)

        # 32-bit 垂直梯度 dHash (8x5)
        v_img = stretched.resize((8, 5), resample)
        v_px = img_pixels(v_img)
        for row in range(4):
            r0 = row * 8
            r1 = (row + 1) * 8
            for col in range(8):
                bits = (bits << 1) | (1 if v_px[r0 + col] > v_px[r1 + col] else 0)

        return f"{prefix}{bits:016x}"
    except Exception:
        return ""


def nickname_fingerprint_distance(fp_a: str, fp_b: str) -> int:
    """计算两个 v_nick_<hex> 感知指纹的汉明比特距离（0 表示完全一致；非法返回 64）。"""
    ma = _NICK_FP_RE.match(str(fp_a or "").strip())
    mb = _NICK_FP_RE.match(str(fp_b or "").strip())
    if not ma or not mb or len(ma.group(1)) != len(mb.group(1)):
        return 64
    xor_val = int(ma.group(1), 16) ^ int(mb.group(1), 16)
    return xor_val.bit_count() if hasattr(xor_val, "bit_count") else bin(xor_val).count("1")


def _prepare_winrt_ocr_image(img, *, single_line: bool = False):
    """
    为 Windows.Media.Ocr 预处理图像：
    - single_line=True（昵称条/单行属性框/药丸贴纸）：先紧裁剥离边缘杂边，适度放大至 ~64px 行高，
      并在四周补齐 Quiet Zone 留白，大幅提升 WinRT 对 1~6 字短文本的召回率；
    - single_line=False：仅对小图 (<48px) 适度放大 2~3×。
    """
    work_img = img.convert("RGB")
    resample = getattr(getattr(Image, "Resampling", Image), "BILINEAR", 2)
    if single_line:
        tight = _tight_crop_single_line_text(work_img)
        if tight is not None and tight.size[0] >= 8 and tight.size[1] >= 8:
            work_img = tight
        w, h = work_img.size
        if w > 0 and h > 0 and h < 48:
            scale = max(2, min(3, int(round(64.0 / float(h)))))
            work_img = work_img.resize((w * scale, h * scale), resample)
        w, h = work_img.size
        if w > 0 and h > 0:
            # 估算四周边沿底色：仅低饱和度浅灰白底使用纯白 Quiet Zone，金箔底/暗底统一沿用边沿中位色避免高反差伪边框
            px = work_img.load()
            step_x = max(1, w // 12)
            edge_rgb = [px[x, 0] for x in range(0, w, step_x)] + [px[x, h - 1] for x in range(0, w, step_x)]
            lumas = sorted(0.299 * r + 0.587 * g + 0.114 * b for (r, g, b) in edge_rgb)
            sats = sorted((max(r, g, b) - min(r, g, b)) for (r, g, b) in edge_rgb)
            med_luma = lumas[len(lumas) // 2] if lumas else 255.0
            med_chroma = sats[len(sats) // 2] if sats else 0
            if med_luma >= 210.0 and med_chroma <= 24:
                bg_rgb = (255, 255, 255)
            else:
                rs = sorted(c[0] for c in edge_rgb)
                gs = sorted(c[1] for c in edge_rgb)
                bs = sorted(c[2] for c in edge_rgb)
                mid = len(edge_rgb) // 2
                bg_rgb = (rs[mid], gs[mid], bs[mid]) if edge_rgb else (24, 28, 38)
            pad_x = max(16, int(round(h * 0.45)))
            pad_y = max(12, int(round(h * 0.35)))
            canvas = Image.new("RGB", (w + pad_x * 2, h + pad_y * 2), bg_rgb)
            canvas.paste(work_img, (pad_x, pad_y))
            work_img = canvas
        return work_img

    w, h = work_img.size
    if h < 48 and w > 0 and h > 0:
        scale = max(2, min(3, int(round(64.0 / float(h)))))
        work_img = work_img.resize((w * scale, h * scale), resample)
    return work_img


def _winrt_ocr_image(img, *, lang: str = "zh-Hans", timeout: float = 4.0, single_line: bool = False) -> dict:
    """
    Windows 10/11 零依赖调用系统内置 Windows.Media.Ocr。
    使用 -EncodedCommand + 环境变量传递临时图片路径，避免任何 shell 注入风险，
    并在超时、缺失 PowerShell 或缺失语言包时优雅降级。
    """
    if not IS_WINDOWS:
        return {
            "ok": False,
            "text": "",
            "lines": [],
            "confidence": 0.0,
            "backend": "unsupported_platform",
            "error": "winrt_ocr_windows_only",
        }
    if Image is None or img is None:
        return {
            "ok": False,
            "text": "",
            "lines": [],
            "confidence": 0.0,
            "backend": "winrt",
            "error": "invalid_image",
        }

    tmp_path = ""
    try:
        with tempfile.NamedTemporaryFile(prefix="lqsn_ocr_", suffix=".png", delete=False) as tf:
            tmp_path = tf.name
        work_img = _prepare_winrt_ocr_image(img, single_line=single_line)
        work_img.save(tmp_path, format="PNG")

        env = os.environ.copy()
        env["LQSN_OCR_IMG"] = tmp_path
        env["LQSN_OCR_LANG"] = str(lang or "zh-Hans")

        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-EncodedCommand",
                _WINRT_OCR_ENCODED_CMD,
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=max(0.5, float(timeout)),
            env=env,
            creationflags=creationflags,
        )
        stdout = (proc.stdout or "").strip()
        if proc.returncode != 0 or not stdout:
            stderr_tail = clean_ocr_text(str(proc.stderr or ""))[:160]
            err_msg = f"powershell_failed_rc_{proc.returncode}"
            if stderr_tail:
                err_msg = f"{err_msg}: {stderr_tail}"
            return {
                "ok": False,
                "text": "",
                "lines": [],
                "confidence": 0.0,
                "backend": "winrt",
                "error": err_msg,
            }
        # 取最后一个 JSON 对象，过滤可能混入的控制台提示
        m = re.search(r"\{.*\}\s*$", stdout, re.S)
        if not m:
            return {
                "ok": False,
                "text": "",
                "lines": [],
                "confidence": 0.0,
                "backend": "winrt",
                "error": "invalid_json_output",
            }
        parsed = json.loads(m.group(0))
        if not parsed.get("ok"):
            return {
                "ok": False,
                "text": "",
                "lines": [],
                "confidence": 0.0,
                "backend": "winrt",
                "error": str(parsed.get("error") or "winrt_ocr_failed"),
            }
        raw_lines = parsed.get("lines") or []
        if isinstance(raw_lines, str):
            raw_lines = [raw_lines]
        lines = [clean_ocr_text(collapse_cjk_ocr_spaces(x)) for x in raw_lines]
        lines = [x for x in lines if x]
        text = clean_ocr_text(collapse_cjk_ocr_spaces(parsed.get("text") or " ".join(lines)))
        return {
            "ok": bool(text or lines),
            "text": text,
            "lines": lines,
            "confidence": 0.85 if (text or lines) else 0.0,
            "backend": "winrt",
            "error": "",
        }
    except subprocess.TimeoutExpired:
        return {
            "ok": False,
            "text": "",
            "lines": [],
            "confidence": 0.0,
            "backend": "winrt",
            "error": "timeout",
        }
    except Exception as exc:
        return {
            "ok": False,
            "text": "",
            "lines": [],
            "confidence": 0.0,
            "backend": "winrt",
            "error": f"{type(exc).__name__}: {exc}",
        }
    finally:
        if tmp_path:
            try:
                os.remove(tmp_path)
            except OSError:
                pass


_RAPIDOCR_LOCK = threading.Lock()
_RAPIDOCR_INSTANCE = None
_RAPIDOCR_UNAVAILABLE = False


class _PersistentWinRtOcrWorker:
    """
    Windows 10/11 零第三方依赖常驻 WinRT OCR 管道：
    - 仅冷启一次 powershell.exe 加载 WinRT Assembly（~600ms），之后每条昵称条仅 ~15~30ms；
    - 异常或超时自动清理重启，并允许调用方无缝回退到单次 `_winrt_ocr_image`；
    - 注册 atexit 钩子确保进程退出零孤儿残留。
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: Optional[subprocess.Popen] = None
        self._reader_thread: Optional[threading.Thread] = None
        self._resp_q: queue.Queue = queue.Queue()
        self._ready = False
        self._dead = False
        self.last_error: str = ""
        self.start_failures: int = 0

    def _start_locked(self, startup_timeout: float = 6.0) -> bool:
        if self._proc is not None and self._proc.poll() is None and self._ready:
            return True
        self._close_locked()
        if not IS_WINDOWS:
            return False
        try:
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            proc = subprocess.Popen(
                [
                    "powershell.exe",
                    "-NoProfile",
                    "-NonInteractive",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-EncodedCommand",
                    _WINRT_OCR_PERSISTENT_ENCODED_CMD,
                ],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                creationflags=creationflags,
            )
            q: queue.Queue = queue.Queue()

            def _reader() -> None:
                try:
                    assert proc.stdout is not None
                    for line in proc.stdout:
                        q.put(line)
                except Exception:
                    pass
                finally:
                    q.put(None)

            rt = threading.Thread(target=_reader, name="winrt-ocr-stdout", daemon=True)
            rt.start()
            self._proc = proc
            self._reader_thread = rt
            self._resp_q = q

            # 跳过 PowerShell 启动偶发空行或系统提示行，提取末尾 JSON 对象；连续启动失败 >=3 次熔断避免反复空等
            deadline = time.monotonic() + max(1.5, float(startup_timeout))
            parsed = None
            while True:
                left = deadline - time.monotonic()
                if left <= 0:
                    raise queue.Empty()
                line = q.get(timeout=left)
                if line is None:
                    break
                s_line = line.strip()
                if not s_line:
                    continue
                m_json = re.search(r"\{.*\}\s*$", s_line)
                if not m_json:
                    continue
                parsed = json.loads(m_json.group(0))
                break
            if not isinstance(parsed, dict):
                rc = proc.poll()
                self.last_error = f"worker_empty_ready_rc_{rc}"
                self.start_failures += 1
                if self.start_failures >= 3:
                    self._dead = True
                self._close_locked()
                return False
            if not parsed.get("ready"):
                self.last_error = str(parsed.get("error") or "worker_not_ready")[:180]
                self.start_failures += 1
                if self.start_failures >= 3:
                    self._dead = True
                self._close_locked()
                return False
            self._ready = True
            self.start_failures = 0
            self.last_error = ""
            return True
        except Exception as exc:
            self.last_error = f"{type(exc).__name__}: {exc}"[:180]
            self.start_failures += 1
            if self.start_failures >= 3:
                self._dead = True
            self._close_locked()
            return False

    def recognize(
        self,
        img,
        *,
        lang: str = "zh-Hans",
        timeout: float = 4.0,
        single_line: bool = False,
    ) -> Optional[dict]:
        if not IS_WINDOWS or Image is None or img is None:
            return None
        try:
            work_img = _prepare_winrt_ocr_image(img, single_line=single_line)
            buf = io.BytesIO()
            work_img.save(buf, format="PNG")
            img_b64 = base64.b64encode(buf.getvalue()).decode("ascii")

            with self._lock:
                if self._dead or not self._start_locked(startup_timeout=max(5.0, float(timeout))):
                    return None
                assert self._proc is not None and self._proc.stdin is not None
                req = json.dumps({"b64": img_b64, "lang": str(lang or "zh-Hans")}, ensure_ascii=True)
                self._proc.stdin.write(req + "\n")
                self._proc.stdin.flush()
                req_deadline = time.monotonic() + max(1.0, float(timeout))
                parsed = None
                while True:
                    left = req_deadline - time.monotonic()
                    if left <= 0:
                        raise queue.Empty()
                    raw_line = self._resp_q.get(timeout=left)
                    if raw_line is None:
                        break
                    s_line = raw_line.strip()
                    if not s_line:
                        continue
                    m_json = re.search(r"\{.*\}\s*$", s_line)
                    if not m_json:
                        continue
                    parsed = json.loads(m_json.group(0))
                    break
                if not isinstance(parsed, dict):
                    rc = self._proc.poll()
                    self.last_error = f"worker_eof_rc_{rc}"
                    self._close_locked()
                    return None
                if not parsed.get("ok"):
                    err = str(parsed.get("error") or "winrt_ocr_failed")
                    self.last_error = err[:180]
                    return {
                        "ok": False,
                        "text": "",
                        "lines": [],
                        "confidence": 0.0,
                        "backend": "winrt_persistent",
                        "error": err,
                    }
                raw_lines = parsed.get("lines") or []
                if isinstance(raw_lines, str):
                    raw_lines = [raw_lines]
                lines = [clean_ocr_text(collapse_cjk_ocr_spaces(x)) for x in raw_lines]
                lines = [x for x in lines if x]
                text = clean_ocr_text(collapse_cjk_ocr_spaces(parsed.get("text") or " ".join(lines)))
                self.last_error = ""
                return {
                    "ok": bool(text or lines),
                    "text": text,
                    "lines": lines,
                    "confidence": 0.85 if (text or lines) else 0.0,
                    "backend": "winrt_persistent",
                    "error": "",
                }
        except Exception as exc:
            self.last_error = f"{type(exc).__name__}: {exc}"[:180]
            with self._lock:
                self._close_locked()
            return None

    def _close_locked(self) -> None:
        self._ready = False
        proc = self._proc
        self._proc = None
        if proc is not None:
            try:
                if proc.stdin and not proc.stdin.closed:
                    proc.stdin.write("__QUIT__\n")
                    proc.stdin.flush()
                    proc.stdin.close()
            except Exception:
                pass
            try:
                proc.wait(timeout=0.5)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
                try:
                    proc.wait(timeout=0.2)
                except Exception:
                    pass
            for pipe in (getattr(proc, "stdout", None), getattr(proc, "stderr", None)):
                if pipe is not None:
                    try:
                        pipe.close()
                    except Exception:
                        pass

    def close(self) -> None:
        try:
            atexit.unregister(self.close)
        except Exception:
            pass
        acquired = self._lock.acquire(timeout=0.3)
        if acquired:
            try:
                self._close_locked()
            finally:
                self._lock.release()
        else:
            # 另一线程可能正阻塞在 stdout.readline()，直接强杀子进程解除阻塞，避免 close() 永久卡死
            self._ready = False
            proc = self._proc
            self._proc = None
            if proc is not None:
                try:
                    proc.kill()
                except Exception:
                    pass


def _tight_crop_single_line_text(rgb_img):
    """
    纯 Pillow 单行昵称条紧裁白边：剥离四周大片纯白背景与极细边沿噪点，
    使 RapidOCR(use_det=False) 单行识别稳定达到 9~12ms 且彻底消除检测框误切空格。
    """
    if Image is None or rgb_img is None:
        return rgb_img
    g = rgb_img.convert("L")
    cw, ch = g.size
    if cw < 12 or ch < 8:
        return rgb_img
    px = g.load()
    # 估算四周边沿背景亮度（实机好友昵称条为纯白底 245~255 + 深灰黑字 <185）
    edge_vals = [px[x, 0] for x in range(0, cw, max(1, cw // 16))] + [
        px[x, ch - 1] for x in range(0, cw, max(1, cw // 16))
    ]
    edge_vals.sort()
    bg_luma = edge_vals[len(edge_vals) // 2] if edge_vals else 245
    dark_text = bg_luma >= 150

    col_hits = [0] * cw
    row_hits = [0] * ch
    thresh = min(200, int(bg_luma - 45)) if dark_text else max(110, int(bg_luma + 45))
    for y in range(ch):
        rc = 0
        for x in range(cw):
            v = px[x, y]
            if (v < thresh) if dark_text else (v > thresh):
                col_hits[x] += 1
                rc += 1
        row_hits[y] = rc

    xs = [x for x, c in enumerate(col_hits) if c >= 2]
    ys = [y for y, c in enumerate(row_hits) if c >= 2]
    if not xs or not ys:
        return rgb_img
    pad_x = max(6, int(round(ch * 0.24)))
    pad_y = max(4, int(round(ch * 0.14)))
    x0 = max(0, xs[0] - pad_x)
    x1 = min(cw, xs[-1] + 1 + pad_x)
    y0 = max(0, ys[0] - pad_y)
    y1 = min(ch, ys[-1] + 1 + pad_y)
    if (x1 - x0) < 8 or (y1 - y0) < 8:
        return rgb_img
    return rgb_img.crop((x0, y0, x1, y1))


def _get_rapidocr_instance():
    """可选加载本地离线中文 OCR (rapidocr-onnxruntime)，进程内单例复用；未安装时静默返回 None。"""
    global _RAPIDOCR_INSTANCE, _RAPIDOCR_UNAVAILABLE
    if _RAPIDOCR_UNAVAILABLE:
        return None
    if _RAPIDOCR_INSTANCE is not None:
        return _RAPIDOCR_INSTANCE
    with _RAPIDOCR_LOCK:
        if _RAPIDOCR_INSTANCE is not None:
            return _RAPIDOCR_INSTANCE
        if _RAPIDOCR_UNAVAILABLE:
            return None
        try:
            from rapidocr_onnxruntime import RapidOCR  # type: ignore

            # 限制 ONNX CPU 线程池上限，避免多核机上按全核拉起几十条线程与游戏争抢时间片
            try:
                _RAPIDOCR_INSTANCE = RapidOCR(
                    use_cls=False,
                    intra_op_num_threads=3,
                    inter_op_num_threads=1,
                )
            except TypeError:
                _RAPIDOCR_INSTANCE = RapidOCR(use_cls=False)
            return _RAPIDOCR_INSTANCE
        except Exception:
            _RAPIDOCR_UNAVAILABLE = True
            return None


def _rapidocr_image(img, *, single_line: bool = False) -> dict:
    """
    使用 RapidOCR (ONNX CPU) 识别图像中的中英文文本（Linux/macOS 离线方案，零 GPU 占用）。
    single_line=True 时优先紧裁单行直跑识别器 (use_det=False, ~10ms/张，快 60× 且不切碎汉字)，
    仅当为空或低置信 (<0.72) 时自动回退完整检测+识别兜底。
    """
    if Image is None or img is None:
        return {
            "ok": False,
            "text": "",
            "lines": [],
            "confidence": 0.0,
            "backend": "rapidocr",
            "error": "pillow_or_image_missing",
        }
    engine = _get_rapidocr_instance()
    if engine is None:
        return {
            "ok": False,
            "text": "",
            "lines": [],
            "confidence": 0.0,
            "backend": "unavailable",
            "error": "rapidocr_not_installed",
        }
    try:
        import numpy as np  # type: ignore

        rgb = img.convert("RGB")
        if single_line:
            tight = _tight_crop_single_line_text(rgb)
            tw, th = tight.size
            if tw >= 8 and th >= 8:
                res_rec, _ = engine(np.asarray(tight), use_det=False, use_cls=False, use_rec=True)
                if res_rec and isinstance(res_rec, (list, tuple)) and len(res_rec) > 0:
                    first = res_rec[0]
                    if isinstance(first, (list, tuple)) and len(first) >= 2:
                        txt_fast = clean_ocr_text(str(first[0] or ""))
                        try:
                            conf_fast = float(first[1] or 0.0)
                        except Exception:
                            conf_fast = 0.0
                        if txt_fast and conf_fast >= 0.72:
                            return {
                                "ok": True,
                                "text": txt_fast,
                                "lines": [txt_fast],
                                "confidence": round(conf_fast, 4),
                                "backend": "rapidocr",
                                "error": "",
                            }

        w, h = rgb.size
        if w > 0 and h > 0 and h < 36:
            scale = min(2.0, 40.0 / float(h))
            resample = getattr(getattr(Image, "Resampling", Image), "BILINEAR", 2)
            rgb = rgb.resize((max(1, int(round(w * scale))), max(1, int(round(h * scale)))), resample)

        arr = np.asarray(rgb)
        res, _ = engine(arr)
        lines: list[str] = []
        confs: list[float] = []
        for item in res or []:
            if not isinstance(item, (list, tuple)) or len(item) < 3:
                continue
            txt_raw = clean_ocr_text(str(item[1] or ""))
            try:
                conf_v = float(item[2] or 0.0)
            except Exception:
                conf_v = 0.0
            if txt_raw and conf_v >= 0.55:
                lines.append(txt_raw)
                confs.append(conf_v)
        text = clean_ocr_text(" ".join(lines))
        avg_conf = (sum(confs) / float(len(confs))) if confs else 0.0
        return {
            "ok": bool(text or lines),
            "text": text,
            "lines": lines,
            "confidence": round(avg_conf, 4),
            "backend": "rapidocr",
            "error": "" if (text or lines) else "empty_text",
        }
    except Exception as exc:
        return {
            "ok": False,
            "text": "",
            "lines": [],
            "confidence": 0.0,
            "backend": "rapidocr",
            "error": f"{type(exc).__name__}: {exc}",
        }


def _normalize_backend_result(raw, backend_name: str = "custom") -> dict:
    """将自定义 OCR 后端返回的字符串 / 行列表 / 字典统一规整为标准结果字典。"""
    if raw is None:
        return {
            "ok": False,
            "text": "",
            "lines": [],
            "confidence": 0.0,
            "backend": backend_name,
            "error": "empty_result",
        }
    if isinstance(raw, str):
        lines = [clean_ocr_text(ln) for ln in raw.splitlines() if clean_ocr_text(ln)]
        text = clean_ocr_text(raw)
        return {
            "ok": bool(text or lines),
            "text": text,
            "lines": lines,
            "confidence": 0.9 if (text or lines) else 0.0,
            "backend": backend_name,
            "error": "",
        }
    if isinstance(raw, (list, tuple)):
        lines = [clean_ocr_text(str(ln)) for ln in raw if clean_ocr_text(str(ln))]
        text = " ".join(lines)
        return {
            "ok": bool(lines),
            "text": text,
            "lines": lines,
            "confidence": 0.9 if lines else 0.0,
            "backend": backend_name,
            "error": "",
        }
    if isinstance(raw, dict):
        raw_lines = raw.get("lines") or []
        if isinstance(raw_lines, str):
            raw_lines = [raw_lines]
        lines = [clean_ocr_text(str(ln)) for ln in raw_lines if clean_ocr_text(str(ln))]
        text = clean_ocr_text(str(raw.get("text") or " ".join(lines)))
        ok_flag = bool(raw.get("ok")) if "ok" in raw else bool(text or lines)
        return {
            "ok": ok_flag,
            "text": text,
            "lines": lines,
            "confidence": float(raw.get("confidence") or (0.9 if ok_flag else 0.0)),
            "backend": str(raw.get("backend") or backend_name),
            "error": str(raw.get("error") or ""),
        }
    return {
        "ok": False,
        "text": "",
        "lines": [],
        "confidence": 0.0,
        "backend": backend_name,
        "error": f"unsupported_backend_return:{type(raw).__name__}",
    }


class LocalOcrEngine:
    """
    通用本地 OCR 引擎：
    - 默认在 Windows 10/11 调用系统内置 Windows.Media.Ocr；
    - 在 Linux / 无语言包环境下优雅降级，并支持注入自定义 callable backend 便于单测与插件扩展；
    - 当系统 OCR 不可用或未识出合法文本时，自动退化为昵称条感知指纹槽位 `v_nick_<hex>`。
    """

    def __init__(
        self,
        *,
        backend: Optional[Callable] = None,
        default_lang: str = "zh-Hans",
        timeout: float = 4.0,
        use_persistent_winrt: bool = True,
    ):
        self.backend = backend
        self.default_lang = str(default_lang or "zh-Hans")
        self.timeout = float(timeout)
        self.use_persistent_winrt = bool(use_persistent_winrt)
        self._winrt_disabled_reason: str = ""
        self._last_backend: str = ""
        self._last_error: str = ""
        self._last_failure: str = ""
        self._total_calls: int = 0
        self._ok_calls: int = 0
        self._fail_calls: int = 0
        self._consecutive_winrt_errors: int = 0
        self._nick_ocr_cache: OrderedDict[str, dict] = OrderedDict()
        self._nick_cache_max_size: int = 512
        self._cache_lock = threading.Lock()
        self._worker_init_lock = threading.Lock()
        self._winrt_worker: Optional[_PersistentWinRtOcrWorker] = None

    def _record_ocr_diag(self, res: dict) -> dict:
        self._total_calls += 1
        bk = str(res.get("backend") or "")
        err = str(res.get("error") or "")
        if bk:
            self._last_backend = bk
        if res.get("ok"):
            self._ok_calls += 1
            self._last_error = ""
        else:
            self._fail_calls += 1
            if err:
                self._last_error = err[:180]
                self._last_failure = err[:180]
        return res

    def get_diagnostics(self) -> dict:
        worker = self._winrt_worker
        worker_err = str(getattr(worker, "last_error", "") or "")
        return {
            "platform": "windows" if IS_WINDOWS else sys.platform,
            "backend": self._last_backend or ("custom" if callable(self.backend) else ("winrt" if IS_WINDOWS else "rapidocr")),
            "last_error": self._last_error,
            "last_failure": self._last_failure,
            "disabled_reason": self._winrt_disabled_reason,
            "language_unavailable": (
                self._winrt_disabled_reason == "ocr_language_unavailable"
                or self._last_error == "ocr_language_unavailable"
            ),
            "backend_failed": bool(
                self._winrt_disabled_reason
                and self._winrt_disabled_reason != "ocr_language_unavailable"
            ),
            "persistent_worker_ready": bool(worker is not None and getattr(worker, "_ready", False)),
            "worker_last_error": worker_err,
            "calls": int(self._total_calls),
            "ok_calls": int(self._ok_calls),
            "fail_calls": int(self._fail_calls),
        }

    def close(self) -> None:
        with self._worker_init_lock:
            worker = self._winrt_worker
            self._winrt_worker = None
        if worker is not None:
            worker.close()

    def recognize_text(
        self,
        img,
        *,
        lang: Optional[str] = None,
        timeout: Optional[float] = None,
        single_line: bool = False,
    ) -> dict:
        if img is None:
            return {
                "ok": False,
                "text": "",
                "lines": [],
                "confidence": 0.0,
                "backend": "none",
                "error": "null_image",
            }
        use_lang = str(lang or self.default_lang)
        use_timeout = self.timeout if timeout is None else float(timeout)

        if callable(self.backend):
            try:
                try:
                    raw = self.backend(img, use_lang)
                except TypeError:
                    raw = self.backend(img)
                return _normalize_backend_result(raw, backend_name="custom")
            except Exception as exc:
                return {
                    "ok": False,
                    "text": "",
                    "lines": [],
                    "confidence": 0.0,
                    "backend": "custom",
                    "error": f"{type(exc).__name__}: {exc}",
                }

        if not IS_WINDOWS:
            rap = _rapidocr_image(img, single_line=single_line)
            if rap.get("backend") == "rapidocr":
                return self._record_ocr_diag(rap)
            return self._record_ocr_diag({
                "ok": False,
                "text": "",
                "lines": [],
                "confidence": 0.0,
                "backend": "unavailable",
                "error": "non_windows_no_local_ocr_backend",
            })

        if self._winrt_disabled_reason:
            return self._record_ocr_diag({
                "ok": False,
                "text": "",
                "lines": [],
                "confidence": 0.0,
                "backend": "winrt_disabled",
                "error": self._winrt_disabled_reason,
            })

        res: Optional[dict] = None
        if self.use_persistent_winrt:
            worker = self._winrt_worker
            if worker is None:
                with self._worker_init_lock:
                    if self._winrt_worker is None:
                        self._winrt_worker = _PersistentWinRtOcrWorker()
                        atexit.register(self._winrt_worker.close)
                    worker = self._winrt_worker
            res = worker.recognize(img, lang=use_lang, timeout=use_timeout, single_line=single_line)
        if res is None:
            res = _winrt_ocr_image(img, lang=use_lang, timeout=use_timeout, single_line=single_line)
        if res.get("ok"):
            self._consecutive_winrt_errors = 0
        else:
            err = str(res.get("error") or "")
            if err in ("ocr_language_unavailable", "FileNotFoundError"):
                self._winrt_disabled_reason = err
            elif err and err != "empty_text":
                self._consecutive_winrt_errors += 1
                # 若 WinRT 从未成功过且连续抛出异常 >=6 次，立即熔断避免跟拍收尾反复空等与 3 次重试雪崩
                if self._ok_calls == 0 and self._consecutive_winrt_errors >= 6:
                    self._winrt_disabled_reason = f"winrt_error:{err[:100]}"
        return self._record_ocr_diag(res)

    def recognize_nickname(
        self,
        img,
        known_names: Optional[Iterable[str]] = None,
        *,
        min_similarity: float = 0.55,
        lang: Optional[str] = None,
    ) -> dict:
        """
        识别昵称条：
        1. 先尝试本地 OCR（单行快速模式）；
        2. 过滤占位词黑名单并尝试日志真值好友名模糊编辑距离纠偏；
        3. 若 OCR 不可用或结果无效，自动退化为 `v_nick_<hash>` 感知指纹临时槽位；
           仅将成功读出非空有效文本的结果写入缓存，禁止把失败/超时/模糊空帧锁死在缓存中。
        """
        fp = compute_nickname_strip_fingerprint(img)
        cached = None
        if fp and self.backend is None:
            with self._cache_lock:
                cached = self._nick_ocr_cache.get(fp)
                if cached is not None:
                    self._nick_ocr_cache.move_to_end(fp)
        placeholder_norms = {normalize_for_match(w) for w in OCR_PLACEHOLDER_WORDS}
        if cached is not None:
            ocr_res = cached
            raw_text = clean_ocr_text(ocr_res.get("text") or "")
            if raw_text and normalize_for_match(raw_text) in placeholder_norms:
                raw_text = ""
        else:
            ocr_res = self.recognize_text(img, lang=lang, single_line=True)
            raw_text = clean_ocr_text(ocr_res.get("text") or "")
            if raw_text and normalize_for_match(raw_text) in placeholder_norms:
                raw_text = ""
            if (
                fp
                and self.backend is None
                and ocr_res.get("ok")
                and bool(normalize_for_match(raw_text))
                and ocr_res.get("backend") not in ("unavailable", "none", "winrt_disabled")
            ):
                with self._cache_lock:
                    self._nick_ocr_cache[fp] = ocr_res
                    self._nick_ocr_cache.move_to_end(fp)
                    max_sz = max(1, int(self._nick_cache_max_size or 512))
                    while len(self._nick_ocr_cache) > max_sz:
                        self._nick_ocr_cache.popitem(last=False)

        if ocr_res.get("ok") and raw_text:
            if known_names:
                matched = match_known_nickname(raw_text, known_names, min_similarity=min_similarity)
                if matched.get("matched"):
                    return {
                        "ok": True,
                        "name": matched["name"],
                        "raw_text": raw_text,
                        "source": "ocr_matched",
                        "matched_known": True,
                        "similarity": matched["similarity"],
                        "fingerprint": fp,
                        "is_fingerprint_fallback": False,
                        "backend": ocr_res.get("backend", ""),
                        "error": "",
                    }
            # 未命中已知好友但识出了合法开放昵称（新好友 / 协会大佬）
            if len(normalize_for_match(raw_text)) >= 1:
                return {
                    "ok": True,
                    "name": raw_text,
                    "raw_text": raw_text,
                    "source": "ocr_raw",
                    "matched_known": False,
                    "similarity": 0.0,
                    "fingerprint": fp,
                    "is_fingerprint_fallback": False,
                    "backend": ocr_res.get("backend", ""),
                    "error": "",
                }

        # 自动退化为图像感知指纹临时槽位
        return {
            "ok": bool(fp),
            "name": fp,
            "raw_text": raw_text,
            "source": "fingerprint",
            "matched_known": False,
            "similarity": 0.0,
            "fingerprint": fp,
            "is_fingerprint_fallback": True,
            "backend": ocr_res.get("backend", ""),
            "error": str(ocr_res.get("error") or ""),
        }


_DEFAULT_OCR_ENGINE: Optional[LocalOcrEngine] = None
_DEFAULT_OCR_ENGINE_LOCK = threading.Lock()


def get_default_ocr_engine() -> LocalOcrEngine:
    global _DEFAULT_OCR_ENGINE
    eng = _DEFAULT_OCR_ENGINE
    if eng is None:
        with _DEFAULT_OCR_ENGINE_LOCK:
            if _DEFAULT_OCR_ENGINE is None:
                _DEFAULT_OCR_ENGINE = LocalOcrEngine()
            eng = _DEFAULT_OCR_ENGINE
    return eng


def get_ocr_diagnostics() -> dict:
    """获取当前进程默认 OCR 引擎的脱敏运行诊断（不触发懒初始化）。"""
    eng = _DEFAULT_OCR_ENGINE
    if eng is None:
        return {
            "platform": "windows" if IS_WINDOWS else sys.platform,
            "backend": "winrt" if IS_WINDOWS else "rapidocr",
            "last_error": "",
            "last_failure": "",
            "disabled_reason": "",
            "language_unavailable": False,
            "persistent_worker_ready": False,
            "worker_last_error": "",
            "calls": 0,
            "ok_calls": 0,
            "fail_calls": 0,
        }
    return eng.get_diagnostics()


def recognize_text(
    img,
    *,
    lang: str = "zh-Hans",
    backend: Optional[Callable] = None,
    timeout: float = 4.0,
) -> dict:
    if backend is not None:
        return LocalOcrEngine(backend=backend, default_lang=lang, timeout=timeout).recognize_text(img)
    return get_default_ocr_engine().recognize_text(img, lang=lang, timeout=timeout)


def recognize_nickname(
    img,
    known_names: Optional[Iterable[str]] = None,
    *,
    backend: Optional[Callable] = None,
    min_similarity: float = 0.55,
    lang: str = "zh-Hans",
) -> dict:
    if backend is not None:
        return LocalOcrEngine(backend=backend, default_lang=lang).recognize_nickname(
            img, known_names=known_names, min_similarity=min_similarity
        )
    return get_default_ocr_engine().recognize_nickname(
        img, known_names=known_names, min_similarity=min_similarity, lang=lang
    )
