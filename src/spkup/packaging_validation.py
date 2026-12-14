from __future__ import annotations

import argparse
import fnmatch
import re
from pathlib import Path, PurePosixPath
from zipfile import ZipFile


# Review new shared libraries and Qt plugins before allowing them into either ZIP.
# A list of forbidden codec names alone misses newly added transitive dependencies.
_LIBRARIES = re.compile(
    r"(?:"
    r"qt6(?:core|gui|widgets|network|dbus)|(?:lib)?(?:pyside6|shiboken6)(?:\.abi3)?(?:\.\d+)*"
    r"|(?:lib)?q(?:windows|cocoa|modernwindowsstyle|macstyle|schannelbackend|opensslbackend"
    r"|certonlybackend|securetransportbackend|applenetworkinformation|networklistmanager)"
    r"|libportaudio(?:64bit)?|lib(?:crypto|ssl|ffi)[-.]\d+|sqlite3|opengl32sw"
    r"|python3\d*|api-ms-win-[\w-]+|ucrtbase|(?:msvcp|vcruntime)140(?:_\d+)?(?:-[a-f0-9]+)?"
    r"|libscipy_openblas64_-[a-f0-9]+|libiomp5md|(?:lib)?ctranslate2(?:\.\d+)*"
    r"|lib(?:mlx|jaccl)|(?:lib)?onnxruntime(?:_providers_shared)?(?:\.\d+)*"
    r"|(?:cublas(?:lt)?|nvblas|cudnn(?:_[a-z_]+)?|nvrtc(?:-builtins)?)64_\d+(?:_\d+)?(?:\.alt)?"
    r")\.(?:dll|dylib)"
)
_FRAMEWORKS = {"qtcore", "qtwidgets", "qtgui", "qtnetwork", "qtdbus", "python"}
_FORBIDDEN = re.compile(
    r"pyqt|(?:^|/)(?:av(?:\.libs)?/|(?:lib)?(?:x26[45]|avcodec|avformat|avfilter|avdevice"
    r"|avutil|swscale|swresample|ffmpeg|postproc|xvid|vidstab|rubberband|fdk-aac))"
)


def validate_archive(path: Path) -> None:
    """Inspect the actual ZIP without extracting or running the application."""
    with ZipFile(path) as archive:
        names = {
            entry.filename.replace("\\", "/").lower()
            for entry in archive.infolist() if entry.file_size
        }
    unexpected = set()
    for name in names:
        file = PurePosixPath(name)
        if _FORBIDDEN.search(name):
            unexpected.add(name)
        if file.suffix in {".dll", ".dylib"} and not _LIBRARIES.fullmatch(file.name):
            unexpected.add(name)
        for part in file.parts:
            if part.endswith(".framework") and part.removesuffix(".framework") not in _FRAMEWORKS:
                unexpected.add(part)
    if unexpected:
        raise RuntimeError("Forbidden or unreviewed components: " + ", ".join(sorted(unexpected)))

    mac = any("/contents/macos/spkup" in name for name in names)
    required = [
        "third-party-licenses/README.md", "third-party-licenses/LGPL-3.0.txt",
        "third-party-licenses/GPL-3.0.txt",
        "plugins/platforms/libqcocoa.dylib" if mac else "plugins/platforms/qwindows.dll",
    ]
    for module in ("Core", "Gui", "Widgets"):
        required.append(f"Qt{module}.framework/Versions/A/Qt{module}" if mac else f"Qt6{module}.dll")
    for suffix in required:
        if not any(name.endswith("/" + suffix.lower()) for name in names):
            raise RuntimeError(f"Missing from ZIP: {suffix}")
    for binding in ("pyside6", "shiboken6"):
        if not any(f"/{binding}/" in name and name.endswith((".so", ".pyd")) for name in names):
            raise RuntimeError(f"Missing shared binding: {binding}")
    print(f"Validated {path.name} ({path.stat().st_size} bytes)")


REQUIRED_CUDA_DLL_PATTERNS: tuple[str, ...] = (
    "cublas64_12.dll",
    "cublasLt64_12.dll",
    "cudnn64_9.dll",
    "cudnn_ops64_9.dll",
    "cudnn_cnn64_9.dll",
    "nvrtc64_*.dll",
)


def missing_cuda_runtime_dlls(bundle_dir: Path) -> list[str]:
    if not bundle_dir.is_dir():
        raise FileNotFoundError(f"Bundle directory does not exist: {bundle_dir}")

    dll_names = {path.name.lower() for path in bundle_dir.rglob("*.dll")}
    missing: list[str] = []
    for pattern in REQUIRED_CUDA_DLL_PATTERNS:
        normalized = pattern.lower()
        if not any(fnmatch.fnmatchcase(name, normalized) for name in dll_names):
            missing.append(pattern)
    return missing


def validate_cuda_runtime_dlls(bundle_dir: Path) -> None:
    missing = missing_cuda_runtime_dlls(bundle_dir)
    if missing:
        joined = ", ".join(missing)
        raise RuntimeError(
            f"Frozen bundle is missing CUDA runtime DLLs required for GPU "
            f"transcription: {joined}"
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Validate CUDA DLLs in a Windows directory or shared libraries in a release ZIP."
    )
    parser.add_argument("bundle", type=Path)
    args = parser.parse_args(argv)

    try:
        if args.bundle.suffix.lower() == ".zip":
            validate_archive(args.bundle)
        else:
            validate_cuda_runtime_dlls(args.bundle)
            print(f"CUDA runtime DLL validation passed: {args.bundle}")
    except Exception as exc:
        print(f"ERROR: {exc}")
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
