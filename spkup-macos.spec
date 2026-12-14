"""PyInstaller baseline for building the macOS ARM64 spkup release artifact.

Build command (fetches both MLX builds first, then checks the result):
    scripts/freeze-macos.sh

This spec omits Windows-only NVIDIA CUDA runtime collection. Transcription runs
on the Apple GPU through mlx-whisper; faster-whisper stays bundled for its
Silero VAD. torch is excluded: mlx-whisper only imports it in its checkpoint
conversion script, which spkup never runs. numba and llvmlite are excluded too:
see scripts/rthook_numba.py.

The bundle carries two builds of MLX: see scripts/rthook_mlx.py.
"""

import os
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_submodules


project_root = Path(SPECPATH).resolve()
src_root = project_root / "src"
sys.path[:0] = [str(src_root), str(project_root / "scripts")]

from spkup import __version__
from third_party_licenses import license_entries

# SPKUP_SMOKE_BUILD=1 builds spkup-smoke.app instead: same contents, another entry point and
# bundle id. See docs/testing.md before running it.
smoke = os.environ.get("SPKUP_SMOKE_BUILD") == "1"
entry_point = (
    project_root / "scripts" / "smoke_frozen.py" if smoke else src_root / "spkup" / "__main__.py"
)
app_name = "spkup-smoke" if smoke else "spkup"

spkup_datas, spkup_binaries, spkup_hiddenimports = collect_all("spkup")
fw_datas, fw_binaries, fw_hiddenimports = collect_all("faster_whisper")
ct_datas, ct_binaries, ct_hiddenimports = collect_all("ctranslate2")
hf_datas, hf_binaries, hf_hiddenimports = collect_all("huggingface_hub")
mlx_datas, mlx_binaries, mlx_hiddenimports = collect_all("mlx")
mw_datas, mw_binaries, mw_hiddenimports = collect_all("mlx_whisper")
# scipy (pulled in by mlx_whisper.timing) imports its vendored array-api shims by
# name at runtime, which PyInstaller's static analysis cannot see.
scipy_hiddenimports = collect_submodules("scipy._external.array_api_compat")

datas = spkup_datas + fw_datas + ct_datas + hf_datas + mlx_datas + mw_datas
binaries = (
    spkup_binaries + fw_binaries + ct_binaries + hf_binaries
    + mlx_binaries + mw_binaries
)
hiddenimports = (
    spkup_hiddenimports
    + fw_hiddenimports
    + ct_hiddenimports
    + hf_hiddenimports
    + ["PySide6.support.deprecated"]
    + mlx_hiddenimports
    + mw_hiddenimports
    + scipy_hiddenimports
)

a = Analysis(
    [str(entry_point)],
    pathex=[str(src_root)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[str(project_root / "scripts" / "hooks")],
    hooksconfig={},
    runtime_hooks=[
        str(project_root / "scripts" / "rthook_audio.py"),
        str(project_root / "scripts" / "rthook_mlx.py"),
        str(project_root / "scripts" / "rthook_numba.py"),
    ],
    excludes=["av", "PyQt6", "torch", "numba", "llvmlite"],
    noarchive=False,
    optimize=0,
)
a.datas += license_entries(a.pure, a.binaries, a.datas)
# Added after Analysis, which would rewrite the library paths of this second MLX build
# to point at the first one.
fast_mlx = project_root / "build" / "mlx-macos26" / "mlx"
a.datas += [
    (f"mlx-macos26/{path.relative_to(fast_mlx)}", str(path), "DATA")
    for path in [*fast_mlx.glob("core.*.so"), *sorted((fast_mlx / "lib").iterdir())]
    if path.is_file()
]
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    name=app_name,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    exclude_binaries=True,
    target_arch="arm64",
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,
    name=app_name,
)

app = BUNDLE(
    coll,
    name=f"{app_name}.app",
    icon=str(src_root / "spkup" / "resources" / "spkup.icns"),
    bundle_identifier=f"dev.andremorata.{app_name}",
    info_plist={
        "CFBundleName": "spkup",
        "CFBundleDisplayName": "spkup",
        "CFBundleShortVersionString": __version__,
        "CFBundleVersion": __version__,
        # The highest minimum among the bundled libraries (Qt). check_macos_minos.py enforces it.
        "LSMinimumSystemVersion": "14.4",
        "LSUIElement": True,
        "NSMicrophoneUsageDescription": (
            "spkup records microphone audio while the push-to-talk trigger is active."
        ),
        "NSAppleEventsUsageDescription": (
            "spkup pauses Apple Music or Spotify while you dictate and resumes them afterwards."
        ),
    },
)
