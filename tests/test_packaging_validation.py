from pathlib import Path
from zipfile import ZipFile

import pytest

from spkup.packaging_validation import (
    REQUIRED_CUDA_DLL_PATTERNS,
    missing_cuda_runtime_dlls,
    validate_archive,
    validate_cuda_runtime_dlls,
)


def _touch_dll(bundle_dir: Path, relative_path: str) -> None:
    path = bundle_dir / relative_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"dll")


def test_missing_cuda_runtime_dlls_reports_absent_required_files(tmp_path: Path) -> None:
    _touch_dll(tmp_path, "_internal/ctranslate2/ctranslate2.dll")

    assert missing_cuda_runtime_dlls(tmp_path) == list(REQUIRED_CUDA_DLL_PATTERNS)


def test_validate_cuda_runtime_dlls_accepts_gpu_bundle(tmp_path: Path) -> None:
    _touch_dll(tmp_path, "_internal/nvidia/cublas/bin/cublas64_12.dll")
    _touch_dll(tmp_path, "_internal/nvidia/cublas/bin/cublasLt64_12.dll")
    _touch_dll(tmp_path, "_internal/nvidia/cudnn/bin/cudnn64_9.dll")
    _touch_dll(tmp_path, "_internal/nvidia/cudnn/bin/cudnn_ops64_9.dll")
    _touch_dll(tmp_path, "_internal/nvidia/cudnn/bin/cudnn_cnn64_9.dll")
    _touch_dll(tmp_path, "_internal/nvidia/cuda_nvrtc/bin/nvrtc64_120_0.dll")

    validate_cuda_runtime_dlls(tmp_path)


def test_validate_cuda_runtime_dlls_rejects_cpu_only_bundle(tmp_path: Path) -> None:
    _touch_dll(tmp_path, "_internal/ctranslate2/ctranslate2.dll")

    with pytest.raises(RuntimeError, match="missing CUDA runtime DLLs"):
        validate_cuda_runtime_dlls(tmp_path)


def test_missing_cuda_runtime_dlls_requires_existing_bundle(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        missing_cuda_runtime_dlls(tmp_path / "missing")


def _archive(tmp_path, *, mac=False, extra=None, omit=None, notices=None):
    files = [
        "third-party-licenses/README.md", "third-party-licenses/LGPL-3.0.txt",
        "third-party-licenses/GPL-3.0.txt",
        "third-party-licenses/Qt-notices.txt",
    ]
    if mac:
        files += [
            "PySide6/QtCore.abi3.so", "PySide6/QtGui.abi3.so", "PySide6/QtWidgets.abi3.so",
            "shiboken6/Shiboken.abi3.so",
            "PySide6/Qt/plugins/platforms/libqcocoa.dylib", "libpyside6.abi3.6.9.dylib",
        ]
        files += [f"Qt{m}.framework/Versions/A/Qt{m}" for m in ("Core", "Gui", "Widgets")]
    else:
        files += [
            "PySide6/QtCore.pyd", "PySide6/QtGui.pyd", "PySide6/QtWidgets.pyd",
            "shiboken6/Shiboken.pyd", "PySide6/plugins/platforms/qwindows.dll",
            "Qt6Core.dll", "Qt6Gui.dll", "Qt6Widgets.dll", "nvrtc64_120_0.dll",
        ]
    if extra:
        files.append(extra)
    path = tmp_path / ("spkup-0.9.0-macos-arm64-notarized.zip" if mac else "test.zip")
    if notices is None:
        notices = (Path(__file__).parents[1] / "third_party_licenses/Qt-notices.txt").read_bytes()
    with ZipFile(path, "w") as archive:
        if mac:
            archive.writestr("spkup/spkup.app/Contents/MacOS/spkup", b"app")
        for name in files:
            if name != omit:
                prefix = "spkup/_internal/"
                if mac:
                    resources = name.startswith(("third-party-licenses/", "mlx-macos26/"))
                    prefix = "spkup/spkup.app/Contents/" + ("Resources/" if resources else "Frameworks/")
                archive.writestr(prefix + name, notices if name.endswith("Qt-notices.txt") else b"data")
    return path


@pytest.mark.parametrize("mac", [True, False])
def test_release_zip_uses_shared_qt_and_carries_license_texts(tmp_path, mac):
    validate_archive(_archive(tmp_path, mac=mac))


@pytest.mark.parametrize("mac", [True, False])
@pytest.mark.parametrize("module", ["PySide6/QtCore", "PySide6/QtGui", "PySide6/QtWidgets",
                                     "shiboken6/Shiboken"])
def test_archive_requires_each_binding(tmp_path, mac, module):
    with pytest.raises(RuntimeError, match="Missing"):
        validate_archive(_archive(tmp_path, mac=mac, omit=module + (".abi3.so" if mac else ".pyd")))


@pytest.mark.parametrize("mac,extra", [
    (True, "libgplcodec.so"), (True, "mlx-macos26/unknown.so"), (False, "unknown.pyd"),
    (True, "PySide6/QtGui.pyd"), (False, "PySide6/QtGui.abi3.so"),
])
def test_unknown_extension_fails(tmp_path, mac, extra):
    with pytest.raises(RuntimeError, match="Forbidden"):
        validate_archive(_archive(tmp_path, mac=mac, extra=extra))


@pytest.mark.parametrize("mac", [True, False])
def test_qt_credits_required_in_full(tmp_path, mac):
    with pytest.raises(RuntimeError, match="Qt-notices"):
        validate_archive(_archive(tmp_path, mac=mac, omit="third-party-licenses/Qt-notices.txt"))
    with pytest.raises(RuntimeError, match="Qt-notices"):
        validate_archive(_archive(tmp_path, mac=mac, notices=b"V8 project authors"))


@pytest.mark.parametrize("extra", [
    "PyQt6/QtGui.pyd", "libx264.165.dylib", "av.libs/libx265-abcd.dll", "x265.dll",
    "av/__dot__dylibs/libavfilter.12.dylib", "av/audio.abi3.so", "Qt6Graphs.dll",
    "QtQuick3D.framework/Versions/A/QtQuick3D", "plugins/imageformats/libqpdf.dylib",
    "libportaudio64bit-asio.dll", "new-library.dll", "libxvidcore.so",
])
def test_archive_rejects_decoders_and_unreviewed_libraries(tmp_path, extra):
    with pytest.raises(RuntimeError, match="Forbidden"):
        validate_archive(_archive(tmp_path, extra=extra))


@pytest.mark.parametrize("omit", [
    "third-party-licenses/LGPL-3.0.txt", "third-party-licenses/GPL-3.0.txt",
    "Qt6Core.dll",
])
def test_archive_rejects_missing_libraries_or_licenses(tmp_path, omit):
    with pytest.raises(RuntimeError, match="Missing"):
        validate_archive(_archive(tmp_path, omit=omit))
