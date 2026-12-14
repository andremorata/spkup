"""License texts of everything a PyInstaller bundle carries, for both spec files."""

from __future__ import annotations

import re
from importlib.metadata import distributions
from pathlib import Path

STATIC_DIR = Path(__file__).resolve().parents[1] / "third_party_licenses"
BUNDLE_DIR = "third-party-licenses"

_LICENSE_NAME_RE = re.compile(r"(licen[sc]es?|copying|notice|thirdpartynotices)\b.*", re.IGNORECASE)
# Every library that PyAV ships next to FFmpeg has a text in STATIC_DIR. A new one fails the build.
_KNOWN_AV_LIBS_RE = re.compile(
    r"(lib)?(avcodec|avdevice|avfilter|avformat|avutil|swresample|swscale|ass|dav1d|freetype|fribidi"
    r"|gcc_s_seh|harfbuzz|iconv|mp3lame|opus|sharpyuv|stdc\+\+|SvtAv1Enc|unibreak|vmaf|vpl|vpx"
    r"|webp|webpmux|winpthread|x264|x265|z|zlib1)[-.]"
)

_AV_LIB_DIR_RE = re.compile(r"/av(\.libs|/\.dylibs)/[^/]+$")

Entry = tuple[str, str, str]  # PyInstaller TOC entry: name in the bundle, source path, type


def _normalized(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _has_static_text(package: str) -> bool:
    name = "pyobjc" if package.startswith("pyobjc-") else package
    return (STATIC_DIR / f"{name}.txt").is_file()


def license_entries(*tocs: list[Entry]) -> list[Entry]:
    """Return data entries with the license texts of every package found in tocs."""
    sources = {str(Path(source).resolve()) for toc in tocs for _, source, _ in toc if source}
    entries = [
        (f"{BUNDLE_DIR}/{path.name}", str(path), "DATA") for path in sorted(STATIC_DIR.iterdir())
    ]
    missing = []
    for dist in distributions():
        package = _normalized(dist.metadata["Name"])
        files = [(file, Path(dist.locate_file(file)).resolve()) for file in dist.files or []]
        # The PyInstaller bootloader is the app's executable, but no TOC names the package.
        bundled = package == "pyinstaller" or any(str(path) in sources for _, path in files)
        if not bundled or package == "spkup":
            continue
        texts = [
            (file, path) for file, path in files
            if _LICENSE_NAME_RE.fullmatch(file.name) and path.suffix not in (".py", ".pyc")
            and path.is_file()
        ]
        if not texts and not _has_static_text(package):
            missing.append(package)
        entries += [
            (f"{BUNDLE_DIR}/{package}/{'_'.join(file.parts[1:])}", str(path), "DATA")
            for file, path in texts
        ]
    missing += sorted(
        Path(source).name for source in sources
        if _AV_LIB_DIR_RE.search(Path(source).as_posix())
        and not _KNOWN_AV_LIBS_RE.match(Path(source).name)
    )
    if missing:
        raise SystemExit(
            f"No license text for: {', '.join(missing)}. Add one to {STATIC_DIR.name}/ "
            "(and to scripts/third_party_licenses.py when it is a native library)."
        )
    return entries
