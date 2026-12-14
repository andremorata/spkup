"""PyInstaller runtime hook: the one place that picks the MLX build for this macOS.

spkup.app carries two builds of the same MLX version. The one in mlx/ runs on
macOS 14. The one in mlx-macos26/ also uses the neural accelerators of the M5
GPU, but needs macOS 26.2. Only mlx.core and the libraries next to it differ.
"""

import logging
import os
import sys
from importlib.machinery import ExtensionFileLoader
from importlib.util import spec_from_file_location
from pathlib import Path

# Kernel version of macOS 26.2. An app built with an older SDK can get a made-up
# compatibility number from platform.mac_ver(); the kernel version is always real.
FAST_MLX_DARWIN = (25, 2)

_log = logging.getLogger("spkup.mlx")


def runs_fast_mlx(darwin_release: str) -> bool:
    major, minor = darwin_release.split(".")[:2]
    return (int(major), int(minor)) >= FAST_MLX_DARWIN


class _FastMlxLoader(ExtensionFileLoader):
    def __init__(self, name: str, path: str, fallback: str) -> None:
        super().__init__(name, path)
        self._fallback = fallback

    def create_module(self, spec):
        try:
            module = super().create_module(spec)
        except ImportError as exc:
            _log.warning("The macOS 26 MLX build did not load, using the macOS 14 one: %s", exc)
            self.path = spec.origin = self._fallback
            module = super().create_module(spec)
        _log.info("MLX loaded from %s", spec.origin)
        return module


class FastMlxFinder:
    def __init__(self, bundle_root: Path) -> None:
        self._root = bundle_root

    def find_spec(self, fullname, path=None, target=None):
        if fullname != "mlx.core":
            return None
        name = f"core.cpython-{sys.version_info.major}{sys.version_info.minor}-darwin.so"
        fast = str(self._root / "mlx-macos26" / name)
        loader = _FastMlxLoader(fullname, fast, str(self._root / "mlx" / name))
        return spec_from_file_location(fullname, fast, loader=loader)


if getattr(sys, "frozen", False) and runs_fast_mlx(os.uname().release):
    sys.meta_path.insert(0, FastMlxFinder(Path(sys._MEIPASS)))
