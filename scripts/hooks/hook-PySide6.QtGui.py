"""Keep the native platform plugin. PNG support is built into QtGui.

Filter before dependency analysis so unused image plugins (notably qpdf)
cannot pull their own Qt modules into the app.
"""
from pathlib import Path

from PyInstaller.utils.hooks.qt import add_qt6_dependencies

hiddenimports, binaries, datas = add_qt6_dependencies(__file__)
binaries = [(src, dst) for src, dst in binaries if Path(src).name in {"libqcocoa.dylib", "qwindows.dll"}]
