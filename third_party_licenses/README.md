# Third-party licenses

spkup is MIT licensed. Its packages also carry the components below, each under its own license.

Both release ZIPs include `third-party-licenses` with these notices and license files from
the bundled Python packages. The build omits historical notices for unused media decoders.

The files here cover what the Python packages leave out: their native libraries, and packages
published without a license file. Each file starts with the address it was copied from. Not every
component is in every ZIP. For example, Mesa and Intel oneDNN are Windows only.

## Qt for Python

spkup uses Qt, PySide6 Essentials and Shiboken6 from The Qt Company Ltd. and
contributors under the GNU Lesser General Public License version 3. See `LGPL-3.0.txt`
and `GPL-3.0.txt` (incorporated into the LGPL). The libraries are unmodified and
dynamically linked. See also [third-party code in Qt](https://doc.qt.io/qt-6/licenses-used-in-qt.html).

These archives include the corresponding source and build scripts at no charge.

**Qt 6.9.3 on macOS**

- [Qt Base, including the platform and style plugins](https://download.qt.io/archive/qt/6.9/6.9.3/submodules/qtbase-everywhere-src-6.9.3.tar.xz)
- [Qt translations](https://download.qt.io/archive/qt/6.9/6.9.3/submodules/qttranslations-everywhere-src-6.9.3.tar.xz)
- [PySide and Shiboken](https://download.qt.io/official_releases/QtForPython/pyside6/PySide6-6.9.3-src/pyside-setup-everywhere-src-6.9.3.tar.xz)

**Qt 6.12.1 on Windows**

- [Qt Base, including the platform and style plugins](https://download.qt.io/archive/qt/6.12/6.12.1/submodules/qtbase-everywhere-src-6.12.1.tar.xz)
- [Qt translations](https://download.qt.io/archive/qt/6.12/6.12.1/submodules/qttranslations-everywhere-src-6.12.1.tar.xz)
- [PySide and Shiboken](https://download.qt.io/official_releases/QtForPython/pyside6/PySide6-6.12.1-src/pyside-setup-everywhere-src-6.12.1.tar.xz)

If a link stops working, [request the corresponding source from spkup](https://github.com/andremorata/spkup/issues/new).
You may modify and replace these libraries and reverse engineer spkup to debug your changes.
Use a copy of the extracted app and keep the same names and compatible interfaces.
On Windows replace the shared libraries in `_internal/PySide6` and `_internal/shiboken6`.
On macOS replace them under `spkup.app/Contents/Frameworks`, preserving symlinks.
Changing signed code invalidates its signature. For a local copy you can re-sign with
`codesign --force --deep --sign - spkup.app`. macOS may ask for permissions again.
You can also run spkup from source with your own build of Qt for Python.

## Other components

- The PyInstaller bootloader uses its distribution exception (see `pyinstaller/licenses_COPYING.txt`).
- [pynput](https://github.com/moses-palmer/pynput) uses the LGPL. Its text is in `pynput/`.
- The NVIDIA CUDA and cuDNN libraries (Windows) are under the NVIDIA license in their package folders.
- The GCC runtime in numerical libraries uses the exception in `GCC-runtime-exception.txt`.
- The Microsoft Visual C++ runtime (Windows) is redistributed under the Visual Studio license terms.
- `openai-whisper.txt` covers the tokenizer and filter files inside `mlx_whisper`, and
  `silero-vad.txt` the voice detection model inside `faster_whisper`.
