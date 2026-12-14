"""License texts of everything a PyInstaller bundle carries, for both spec files."""

from __future__ import annotations

import re
from importlib.metadata import distributions
from pathlib import Path

STATIC_DIR = Path(__file__).resolve().parents[1] / "third_party_licenses"
BUNDLE_DIR = "third-party-licenses"

_LICENSE_NAME_RE = re.compile(r"(licen[sc]es?|copying|notice|thirdpartynotices)\b.*", re.IGNORECASE)
# Historical notices for the decoder stack are kept in the repository only.
_DECODER_TEXTS = set("""
    FFmpeg FriBidi LAME Opus SVT-AV1 VMAF dav1d libass libiconv libunibreak
    libvpl libvpx libwebp mingw-w64-winpthreads x264 x265
""".split())
_QT_PACKAGES = {"pyside6-essentials", "shiboken6"}
_GPL = re.compile(r"\bA?GPL|GNU (?:Affero )?General Public License", re.I)

Entry = tuple[str, str, str]  # PyInstaller TOC entry: name in the bundle, source path, type


def _normalized(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _has_static_text(package: str) -> bool:
    if package in _QT_PACKAGES:
        return (STATIC_DIR / "LGPL-3.0.txt").is_file()
    name = "pyobjc" if package.startswith("pyobjc-") else package
    return name not in _DECODER_TEXTS and (STATIC_DIR / f"{name}.txt").is_file()


def _check_license(package: str, metadata) -> None:
    # Qt for Python offers LGPL as an alternative. PyInstaller's bootloader has
    # an explicit distribution exception. SciPy's long notice includes GCC's
    # runtime exception in a separate component notice.
    expression = metadata.get("License-Expression", "")
    declared = metadata.get("License", "")
    classifiers = metadata.get_all("Classifier", []) if hasattr(metadata, "get_all") else []
    if package in _QT_PACKAGES:
        # 6.9 uses License, 6.12 uses License-Expression.
        if not (expression or declared).startswith("LGPL-3.0-only OR "):
            raise SystemExit(f"Review Qt license for {package}: {expression}")
        version = metadata["Version"]
        notices = (STATIC_DIR / "README.md").read_text(encoding="utf-8")
        for module in ("qtbase", "qttranslations", "pyside-setup"):
            if f"{module}-everywhere-src-{version}.tar.xz" not in notices:
                raise SystemExit(f"Missing source link for {module} {version}")
        return
    if package == "pyinstaller" and "special exception" in declared:
        return
    if package == "scipy":
        before, marker, gcc = declared.partition("Name: GCC runtime library")
        section, _, after = gcc.partition("Name:")
        if marker and "License: GPL-3.0-or-later WITH GCC-exception-3.1" in section:
            declared = before + after
    terms = " ".join([expression, declared, *classifiers])
    if package == "av" or package.startswith("pyqt") or _GPL.search(" ".join(terms.split())):
        raise SystemExit(f"Disallowed package or GPL license: {package}")


def license_entries(*tocs: list[Entry]) -> list[Entry]:
    """Return data entries with the license texts of every package found in tocs."""
    sources = {str(Path(source).resolve()) for toc in tocs for _, source, _ in toc if source}
    for source in sources:
        if {"av", "av.libs"} & set(Path(source).parts):
            raise SystemExit(f"Unexpected PyAV file: {source}")
    entries = [
        (f"{BUNDLE_DIR}/{path.name}", str(path), "DATA") for path in sorted(STATIC_DIR.iterdir())
        if path.stem not in _DECODER_TEXTS
    ]
    missing = []
    for dist in distributions():
        package = _normalized(dist.metadata["Name"])
        files = [(file, Path(dist.locate_file(file)).resolve()) for file in dist.files or []]
        # The PyInstaller bootloader is the app's executable, but no TOC names the package.
        bundled = package == "pyinstaller" or any(str(path) in sources for _, path in files)
        if not bundled or package == "spkup":
            continue
        _check_license(package, dist.metadata)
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
    if missing:
        raise SystemExit(
            f"No license text for: {', '.join(missing)}. Add one to {STATIC_DIR.name}/ "
            "(and to scripts/third_party_licenses.py when it is a native library)."
        )
    return entries
