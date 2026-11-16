# -*- mode: python ; coding: utf-8 -*-

from __future__ import annotations

import importlib.util
import os
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_submodules

# PyInstaller exposes SPECPATH as the directory containing this spec.
ROOT = Path(SPECPATH).resolve().parent

# Local knowledge notes are user data and must not enter release bundles.
required_data = (
    (ROOT / "ui" / "dist", "ui/dist"),
    (ROOT / "roles", "roles"),
    (ROOT / "personai" / "skills", "personai/skills"),
    (ROOT / "personai" / "prompts" / "protocols", "personai/prompts/protocols"),
    # The official plugin catalog the loader checks installed packages against (0014).
    # build_portable.ps1 passes the one filtered to this build's features.
    (Path(os.environ.get("PERSONAI_OFFICIAL_CATALOG") or ROOT / "personai" / "plugins" / "official-plugins.json"),
     "personai/plugins"),
    # Model list prices the usage page starts from offline (tools/model_prices.py).
    (ROOT / "personai" / "metrics" / "model-prices.json", "personai/metrics"),
    (ROOT / "examples" / "plugins", "examples/plugins"),
    (ROOT / ".personai" / "packs", ".personai/packs"),
    (ROOT / "personai" / "assets" / "companions", "personai/assets/companions"),
)
missing = [str(source) for source, _target in required_data if not source.exists()]
if missing:
    raise SystemExit(
        "Missing release resources. Run npm run build in ui first:"
        + os.linesep
        + os.linesep.join(missing)
    )

datas = [(str(source), target) for source, target in required_data]
binaries = []
feature_packages = {
    "api": ("fastapi", "uvicorn", "websockets"),
    "qq": ("websockets", "PIL"),
    "memory": ("faiss", "numpy"),
    "web": ("ddgs", "trafilatura"),
    "live2d": ("live2d", "OpenGL", "numpy"),
    "speech": ("sherpa_onnx", "edge_tts", "pypinyin", "numpy"),
    "vision": ("mss", "PIL"),
    "automation": ("mss", "PIL", "rapidocr", "onnxruntime", "numpy", "win32ui"),
}
requested_features = {
    value.strip().lower()
    for value in os.environ.get("PERSONAI_BUILD_FEATURES", "").split(",")
    if value.strip()
}
if "all" in requested_features:
    requested_features = set(feature_packages)
unknown_features = requested_features - set(feature_packages)
if unknown_features:
    raise SystemExit(
        "Unknown PERSONAI_BUILD_FEATURES: " + ", ".join(sorted(unknown_features))
    )
# The settings UI needs the local API in every desktop build.
requested_features.add("api")
selected_packages = {
    package
    for feature in requested_features
    for package in feature_packages[feature]
}
all_optional_packages = {
    package for packages in feature_packages.values() for package in packages
}
# The local CPU worker is currently a source-install feature, not a frozen entrypoint.
# An opt-in development environment must not silently add its model stack to releases.
all_optional_packages |= {"fastembed", "tokenizers", "huggingface_hub", "hf_xet", "py_rust_stemmers"}
hiddenimports = [
    "PySide6.QtWebChannel",
    "PySide6.QtWebEngineCore",
    "PySide6.QtWebEngineWidgets",
    "PySide6.QtMultimedia",
]
hiddenimports += collect_submodules(
    "personai",
    filter=lambda name: ".test_" not in name,
)
# Official plugin code lives outside the personai package (decision 0014); these
# stdlib or pywin32 modules are imported only there, so name them explicitly.
hiddenimports += ["unicodedata", "win32gui", "win32api", "win32process"]
if os.name == "nt":
    hiddenimports += ["win32ui"]


def include_optional(package: str) -> None:
    if importlib.util.find_spec(package) is None:
        return
    package_data, package_binaries, package_hidden = collect_all(package)
    datas.extend(package_data)
    binaries.extend(package_binaries)
    hiddenimports.extend(package_hidden)


# qfluentwidgets is imported statically by the UI and stores its resources in
# Python modules. collect_all() would also pull its unused multimedia/QML tree.
# Feature packages stay explicit so a full development venv cannot silently
# produce a multi-gigabyte build.
for optional_package in sorted(selected_packages):
    include_optional(optional_package)

a = Analysis(
    [str(ROOT / "main.py")],
    pathex=[str(ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", *sorted(all_optional_packages - selected_packages)],
    noarchive=False,
    optimize=1,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="PersonAI",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=os.environ.get("PERSONAI_BUILD_CONSOLE") == "1",
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    contents_directory="_internal",
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="PersonAI",
)
