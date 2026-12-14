"""MLX choice, minimum macOS check and license texts. Nothing here loads the real MLX."""

import importlib.util
import logging
import plistlib
import re
import subprocess
import sys
from importlib.machinery import ExtensionFileLoader
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


def _load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


rthook_mlx = _load("rthook_mlx")
check_macos_minos = _load("check_macos_minos")
third_party_licenses = _load("third_party_licenses")


# macOS 14.4, 15.7, 26.1, 26.2 and 27.2
@pytest.mark.parametrize(
    ("darwin", "fast"),
    [("23.4.0", False), ("24.6.0", False), ("25.1.0", False), ("25.2.0", True), ("27.2.0", True)],
)
def test_fast_mlx_needs_macos_26_2(darwin, fast) -> None:
    assert rthook_mlx.runs_fast_mlx(darwin) is fast


def test_fast_mlx_finder_only_answers_for_mlx_core(tmp_path) -> None:
    finder = rthook_mlx.FastMlxFinder(tmp_path)

    assert finder.find_spec("mlx") is None
    assert finder.find_spec("mlx.nn") is None
    assert Path(finder.find_spec("mlx.core").origin).parent == tmp_path / "mlx-macos26"


@pytest.mark.parametrize(("broken", "used"), [(False, "mlx-macos26"), (True, "mlx")])
def test_fast_mlx_falls_back_to_the_macos_14_build(monkeypatch, caplog, tmp_path, broken, used) -> None:
    def create_module(self, spec):
        if broken and "mlx-macos26" in self.path:
            raise ImportError("Library not loaded")
        return SimpleNamespace(path=self.path)

    spec = rthook_mlx.FastMlxFinder(tmp_path).find_spec("mlx.core")
    monkeypatch.setattr(ExtensionFileLoader, "create_module", create_module)
    with caplog.at_level(logging.INFO, "spkup.mlx"):
        module = spec.loader.create_module(spec)

    assert Path(module.path).parent.name == Path(spec.origin).parent.name == used
    assert ("did not load" in caplog.text) is broken
    assert f"MLX loaded from {spec.origin}" in caplog.text


def _app(tmp_path: Path, binaries: dict[str, str | None], monkeypatch) -> Path:
    app = tmp_path / "spkup.app"
    for name in binaries:
        (app / name).parent.mkdir(parents=True, exist_ok=True)
        (app / name).write_bytes(b"\xcf\xfa\xed\xfe")
    (app / "Contents").mkdir(parents=True, exist_ok=True)
    (app / "Contents" / "Info.plist").write_bytes(plistlib.dumps({"LSMinimumSystemVersion": "14.4"}))
    monkeypatch.setattr(
        check_macos_minos, "minos", lambda path: binaries[path.relative_to(app).as_posix()]
    )
    return app


def test_minos_check_accepts_the_declared_version_and_the_fast_mlx(monkeypatch, tmp_path) -> None:
    binaries = {"Contents/a": "14.4", "Contents/b": "11.0", "Contents/mlx-macos26/core.so": "26.2"}

    assert check_macos_minos.too_new(_app(tmp_path, binaries, monkeypatch)) == []


@pytest.mark.parametrize(
    ("binaries", "problem"),
    [
        ({"Contents/a": "14.5"}, "needs macOS 14.5, limit is 14.4"),
        ({"Contents/mlx/core.so": "26.2"}, "needs macOS 26.2, limit is 14.4"),
        ({"Contents/mlx-macos26/core.so": "27.0"}, "needs macOS 27.0, limit is 26.2"),
        ({"Contents/a": None}, "no arm64 minimum macOS found"),
        ({}, "no binaries found"),
    ],
)
def test_minos_check_reports_a_binary_that_is_too_new(monkeypatch, tmp_path, binaries, problem) -> None:
    (found,) = check_macos_minos.too_new(_app(tmp_path, binaries, monkeypatch))

    assert problem in found


@pytest.mark.parametrize(
    ("otool", "expected"),
    [
        ("      cmd LC_BUILD_VERSION\n platform 1\n    minos 14.4\n      sdk 15.0\n", "14.4"),
        ("      cmd LC_VERSION_MIN_MACOSX\n  cmdsize 16\n  version 11.0\n      sdk 11.1\n", "11.0"),
        ("", None),
    ],
)
def test_minos_reads_both_load_commands(monkeypatch, otool, expected) -> None:
    monkeypatch.setattr(subprocess, "run", lambda *_a, **_k: SimpleNamespace(stdout=otool))

    assert check_macos_minos.minos(Path("any")) == expected


class _Distribution:
    def __init__(self, root: Path, name: str, files: list[str]) -> None:
        self.metadata = {"Name": name}
        self.files = [Path(file) for file in files]
        self._root = root
        for file in self.files:
            (root / file).parent.mkdir(parents=True, exist_ok=True)
            (root / file).write_text("text", encoding="utf-8")

    def locate_file(self, file: Path) -> Path:
        return self._root / file


def _licenses(monkeypatch, tmp_path: Path, bundled: str, *files: str) -> set[str]:
    dists = [
        _Distribution(tmp_path, "some.package", list(files)),
        _Distribution(tmp_path, "not-bundled", ["other/code.py"]),
        _Distribution(tmp_path, "pyinstaller", ["pyinstaller.dist-info/COPYING.txt"]),
    ]
    monkeypatch.setattr(third_party_licenses, "distributions", lambda: dists)
    toc = [("name", str(tmp_path / bundled), "BINARY")]
    return {name for name, _source, _type in third_party_licenses.license_entries(toc)}


def test_licenses_cover_bundled_packages_and_the_static_texts(monkeypatch, tmp_path) -> None:
    names = _licenses(
        monkeypatch, tmp_path, "pkg/code.so", "pkg/code.so", "pkg.dist-info/licenses/LICENSE.txt"
    )

    assert "third-party-licenses/some-package/licenses_LICENSE.txt" in names
    assert "third-party-licenses/pyinstaller/COPYING.txt" in names
    assert "third-party-licenses/README.md" in names
    assert "third-party-licenses/LGPL-3.0.txt" in names
    assert "third-party-licenses/GPL-3.0.txt" in names
    assert "third-party-licenses/Qt-notices.txt" in names
    assert not any(name.endswith(("FFmpeg.txt", "x264.txt", "x265.txt")) for name in names)
    assert not any("not-bundled" in name for name in names)


def test_licenses_fail_the_build_when_a_text_is_missing(monkeypatch, tmp_path) -> None:
    with pytest.raises(SystemExit, match="some-package"):
        _licenses(monkeypatch, tmp_path, "pkg/code.so", "pkg/code.so")


@pytest.mark.parametrize("license", ["GPL-3.0-only", "AGPL-3.0-or-later", "GNU General Public License"])
def test_disallow_gpl_dependency_even_with_license_text(monkeypatch, tmp_path, license):
    dist = _Distribution(tmp_path, "example", ["example.py", "dist-info/LICENSE"])
    dist.metadata["License-Expression"] = license
    monkeypatch.setattr(third_party_licenses, "distributions", lambda: [dist])
    with pytest.raises(SystemExit, match="GPL license"):
        third_party_licenses.license_entries([("example", str(tmp_path / "example.py"), "PYMODULE")])


@pytest.mark.parametrize("declaration", [
    "License under the terms of\nGNU General Public License v3",
    "GNU Affero General\n Public License",
    "BSD\nGPL-3.0-only",
])
def test_reject_multiline_gpl_declarations(declaration):
    with pytest.raises(SystemExit, match="GPL license"):
        third_party_licenses._check_license("example", {"License": declaration})


def test_qt_notices_match_the_installed_lgpl_build():
    from importlib.metadata import metadata

    credits = (third_party_licenses.STATIC_DIR / "Qt-notices.txt").read_text(encoding="utf-8")
    for text in ("3.3.1 (doubleconversion)", "3.4.0 (doubleconversion)", "the V8 project authors",
                 "Redistributions in binary form", "THIS SOFTWARE IS PROVIDED"):
        assert text in credits
    for name in ("pyside6-essentials", "shiboken6"):
        third_party_licenses._check_license(name, metadata(name))
    with pytest.raises(SystemExit, match="Missing source link"):
        third_party_licenses._check_license("shiboken6", {
            "License-Expression": "LGPL-3.0-only OR GPL-3.0-only", "Version": "99.99.99",
        })


def test_licenses_fail_the_build_on_an_unknown_native_library(monkeypatch, tmp_path) -> None:
    library = "av/.dylibs/libnewcodec.1.dylib"

    with pytest.raises(SystemExit, match="libnewcodec"):
        _licenses(monkeypatch, tmp_path, library, library, "av.dist-info/LICENSE")


def test_array_transcription_and_vad_import_without_pyav() -> None:
    # Fresh interpreter so an earlier import cannot hide a dependency on the decoder.
    subprocess.run(
        [sys.executable, "-c", """
import os, runpy, sys
os.environ['SD_ENABLE_ASIO'] = '1'
runpy.run_path(sys.argv[1])
assert 'SD_ENABLE_ASIO' not in os.environ
from faster_whisper import WhisperModel
from faster_whisper.vad import collect_chunks, get_speech_timestamps
from unittest.mock import Mock, patch
import numpy as np
assert not hasattr(sys.modules['av'], 'open')
audio = np.zeros(16000, dtype=np.float32)
# Run the real array path up to VAD. Stop before loading a model.
model = Mock()
model.feature_extractor.sampling_rate = 16000
with patch('faster_whisper.transcribe.get_speech_timestamps', side_effect=StopIteration) as vad:
    try:
        WhisperModel.transcribe(model, audio, vad_filter=True)
    except StopIteration:
        pass
    assert vad.call_count == 1 and vad.call_args.args[0] is audio
""", str(SCRIPTS / "rthook_audio.py")],
        check=True, timeout=60,
    )


def test_hardened_runtime_exceptions_stay_at_the_two_the_app_needs() -> None:
    """disable-library-validation belongs only in the ad hoc signature of a local smoke build."""
    assert plistlib.loads((SCRIPTS / "spkup.entitlements").read_bytes()) == {
        "com.apple.security.device.audio-input": True,
        "com.apple.security.automation.apple-events": True,
    }


def test_numba_stand_in_covers_all_that_mlx_whisper_uses(monkeypatch) -> None:
    monkeypatch.setitem(sys.modules, "numba", None)
    numba = _load("rthook_numba").numba

    assert sys.modules["numba"] is numba
    assert numba.jit(nopython=True, parallel=True)(abs)(-1) == 1

    package = importlib.util.find_spec("mlx_whisper")  # finds it without importing it
    if package is None:
        pytest.skip("mlx-whisper is not installed")
    sources = Path(package.origin).parent.glob("*.py")
    used = {name for path in sources for name in re.findall(r"\bnumba\.(\w+)", path.read_text("utf-8"))}
    assert used == {"jit"}
