"""Fail when a binary in spkup.app needs a newer macOS than the app declares.

Usage: python scripts/check_macos_minos.py dist/spkup.app

The limit is LSMinimumSystemVersion in the app's Info.plist. mlx-macos26/ is the
one exception: rthook_mlx.py loads it only on macOS 26.2 or later.
"""

from __future__ import annotations

import plistlib
import re
import subprocess
import sys
from pathlib import Path

FAST_MLX_DIR = "mlx-macos26"
FAST_MLX_MINOS = "26.2"

_MACHO_MAGIC = (b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe")  # 64-bit and universal
_MINOS_RE = re.compile(
    r"LC_BUILD_VERSION.*?minos ([\d.]+)|LC_VERSION_MIN_MACOSX.*?version ([\d.]+)", re.DOTALL
)


def version_key(version: str) -> tuple[int, ...]:
    parts = [int(part) for part in version.split(".")]
    return tuple(parts + [0] * (3 - len(parts)))


def minos(binary: Path) -> str | None:
    """Return the minimum macOS of the arm64 slice, or None when there is none to read."""
    output = subprocess.run(
        ["otool", "-arch", "arm64", "-l", str(binary)], capture_output=True, text=True, check=False
    ).stdout
    match = _MINOS_RE.search(output)
    return (match[1] or match[2]) if match else None


def too_new(app: Path) -> list[str]:
    info = plistlib.loads((app / "Contents" / "Info.plist").read_bytes())
    declared = info["LSMinimumSystemVersion"]
    problems, checked = [], 0
    for path in sorted(app.rglob("*")):
        if path.is_symlink() or not path.is_file():
            continue
        with path.open("rb") as file:
            if file.read(4) not in _MACHO_MAGIC:
                continue
        checked += 1
        limit = FAST_MLX_MINOS if FAST_MLX_DIR in path.parts else declared
        found = minos(path)
        if found is None:
            problems.append(f"{path.relative_to(app)}: no arm64 minimum macOS found")
        elif version_key(found) > version_key(limit):
            problems.append(f"{path.relative_to(app)}: needs macOS {found}, limit is {limit}")
    if not checked:
        problems.append("no binaries found")
    print(f"Checked {checked} binaries against macOS {declared}")
    return problems


def main() -> int:
    problems = too_new(Path(sys.argv[1]))
    for problem in problems:
        print(f"error: {problem}", file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
