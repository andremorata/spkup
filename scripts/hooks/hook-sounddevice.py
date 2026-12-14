"""The upstream hook collects every platform, architecture and optional ASIO build."""
import sys
from pathlib import Path

from PyInstaller.utils.hooks import get_module_file_attribute

root = Path(get_module_file_attribute("sounddevice")).parent
dest = "_sounddevice_data/portaudio-binaries"
library = "libportaudio64bit.dll" if sys.platform == "win32" else "libportaudio.dylib"
binaries = [(str(root / dest / library), dest)]
