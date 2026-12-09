# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包配置（onedir，方便把 assets/config 放在 exe 旁边随时改）。

CI 里用法：
    pyinstaller packaging/ilafk.spec --noconfirm
产物：dist/ilafk/ilafk.exe + dist/ilafk/_internal/
再把 assets/、config/、start.bat、calibrate.bat 复制进 dist/ilafk/ 即可。
"""

import os

from PyInstaller.utils.hooks import collect_all

SPEC_DIR = os.path.dirname(os.path.abspath(SPEC))
PROJECT_ROOT = os.path.dirname(SPEC_DIR)

datas, binaries, hiddenimports = [], [], []
for package in ("rapidocr_onnxruntime", "onnxruntime"):
    pkg_datas, pkg_binaries, pkg_hidden = collect_all(package)
    datas += pkg_datas
    binaries += pkg_binaries
    hiddenimports += pkg_hidden

# dxcam 是可选加速，缺了会自动退回 printwindow；能收就收
try:
    dx_datas, dx_binaries, dx_hidden = collect_all("dxcam")
    datas += dx_datas
    binaries += dx_binaries
    hiddenimports += dx_hidden
except Exception:
    pass

hiddenimports += [
    "ilafk.tools.calibrate",
    "ilafk.tools.probe",
    "ilafk.tools.record_human",
    "ilafk.tools.fit_human",
    "ilafk.tools.selftest",
    "ilafk.tools.replay",
    "ilafk.tools.clicktest",
    "ilafk.tools.uimap_cli",
]

a = Analysis(
    [os.path.join(SPEC_DIR, "entry.py")],
    pathex=[os.path.join(PROJECT_ROOT, "src")],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["pytest", "ruff"],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="ilafk",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    disable_windowed_traceback=False,
    icon=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="ilafk",
)
