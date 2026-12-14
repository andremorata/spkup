# Third-party licenses

spkup is MIT licensed. Its packages also carry the components below, each under its own license.

Both release ZIPs include this folder as `third-party-licenses`, together with the license files
that each bundled Python package ships. `scripts/third_party_licenses.py` collects them during the
build, and the build fails when a bundled package or FFmpeg library has no license text.

The files here cover what the Python packages leave out: their native libraries, and packages
published without a license file. Each file starts with the address it was copied from. Not every
component is in every ZIP; for example Mesa, Intel oneDNN and the MinGW runtime are Windows only.

- PyQt6 is GPL v3 (text in its own package folder and in `GPL-3.0.txt`). Qt is LGPL v3. Qt lists
  the code it embeds at <https://doc.qt.io/qt-6/licenses-used-in-qt.html>.
- FFmpeg comes inside the `av` package, together with x264 and x265, which are GPL v2 or later.
- The NVIDIA CUDA and cuDNN libraries (Windows) are under the NVIDIA license in their package folders.
- The GCC runtime libraries (Windows) are GPL v3 with the exception in `GCC-runtime-exception.txt`.
- The Microsoft Visual C++ runtime (Windows) is redistributed under the Visual Studio license terms.
- `openai-whisper.txt` covers the tokenizer and filter files inside `mlx_whisper`, and
  `silero-vad.txt` the voice detection model inside `faster_whisper`.
