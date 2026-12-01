# -*- mode: python ; coding: utf-8 -*-
"""
PyInstaller --onedir 壳肉分离绿色目录包构建配置（Windows 纯只读版 HoopCoach）

打包后目录结构（解压即用、无黑框、零 Python 安装门槛、日常 ~0.6 MB 轻量热更新）：
  HoopCoach/
  ├── HoopCoach.exe      # 稳定运行时引导外壳（src/bootstrap.py）
  ├── _internal/         # Python 运行时、标准库、Tkinter、Pillow（壳不变则永不重下）
  ├── src/               # 平铺纯只读业务模块（日常热更新仅替换此处与静态数据）
  ├── config/            # 用户热配置（hud_config.json / local_paths.json 受保护；app_meta.json 随更）
  ├── dashboard/         # 本地作战室前端页面
  ├── data/              # 机制库、器材库、技能库、角色数据（运行时在此生成 runs/）
  └── strategies/        # 训练流 / 商店流 / 扭蛋流权重配置

说明：
1. 本 spec 仅将 `src/bootstrap.py` 与运行库打入 exe/_internal/，业务 `.py` 模块平铺在 `src/` 目录；
2. 显式排除一切自动化点击驱动模块，确保产物 100% 纯只读零侵入。
"""

import json
import os
from PyInstaller.building.build_main import Analysis, PYZ, EXE, COLLECT

SPEC_DIR = os.path.dirname(os.path.abspath(SPEC))
ROOT_DIR = os.path.dirname(SPEC_DIR)
SRC_DIR = os.path.join(ROOT_DIR, "src")
ICON_PATH = os.path.join(SPEC_DIR, "assets", "hoopcoach.ico")
RELEASE_MANIFEST_PATH = os.path.join(SPEC_DIR, "release_manifest.json")

with open(RELEASE_MANIFEST_PATH, "r", encoding="utf-8") as _mf_f:
    _RELEASE_MANIFEST = json.load(_mf_f)

# 运行时壳必须预装的标准库与第三方依赖（单一真值来源：packaging/release_manifest.json）
hiddenimports = list(_RELEASE_MANIFEST["frozen_hidden_imports"])

# 排除业务模块（使其平铺在外部 src/ 以支持 ~0.6 MB 轻量热更新）+ 排除一切私有自动化模块
_public_business_mods = [
    os.path.splitext(os.path.basename(p))[0]
    for p in _RELEASE_MANIFEST["public_src_files"]
    if p != "src/bootstrap.py"
]
_private_src_mods = [
    os.path.splitext(os.path.basename(p))[0]
    for p in _RELEASE_MANIFEST["private_forbidden_paths"]
    if p.startswith("src/") and p.endswith(".py")
]
_extra_excludes = list(_RELEASE_MANIFEST.get("spec_extra_excludes") or ["gi", "cairo", "pytest", "unittest"])
excludes = _public_business_mods + _private_src_mods + _extra_excludes

a = Analysis(
    [os.path.join(SRC_DIR, "bootstrap.py")],
    pathex=[],  # 故意不加入 SRC_DIR，彻底防止业务模块被意外封死进 PYZ
    binaries=[],
    datas=[],  # 业务源码与静态数据由构建脚本平铺至 HoopCoach.exe 同级目录
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="HoopCoach",
    icon=ICON_PATH if os.path.isfile(ICON_PATH) else None,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,  # 关闭 UPX 压缩，大幅降低 Windows Defender / 杀软误报率
    console=False,  # 无黑框控制台窗口
    disable_windowed_traceback=False,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="HoopCoach",
)
