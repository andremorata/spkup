from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from spkup import __main__


def test_runtime_dir_uses_source_path_when_not_frozen() -> None:
    with patch.object(__main__.sys, "frozen", False, create=True):
        assert __main__.runtime_dir() == Path(__main__.__file__).resolve().parent


def test_runtime_dir_uses_executable_parent_when_frozen(tmp_path: Path) -> None:
    executable = tmp_path / "spkup" / "spkup"
    executable.parent.mkdir()
    executable.write_text("", encoding="utf-8")
    with patch.object(__main__.sys, "frozen", True, create=True), patch.object(
        __main__.sys, "_MEIPASS", str(executable.parent / "_internal"), create=True
    ), patch.object(__main__.sys, "executable", str(executable)):
        assert __main__.runtime_dir() == executable.parent.resolve()


def test_dll_search_dirs_scan_nvidia_bins_in_dev_mode(tmp_path: Path) -> None:
    cuda_bin = tmp_path / "site-packages" / "nvidia" / "cublas" / "bin"
    cuda_bin.mkdir(parents=True)

    with patch.object(__main__.sys, "platform", "win32"), patch.object(
        __main__.sys, "frozen", False, create=True
    ), patch.object(__main__.sys, "path", [str(tmp_path / "site-packages")]):
        assert __main__._dll_search_dirs() == [cuda_bin.resolve()]


def test_dll_search_dirs_include_bundle_dirs_in_frozen_mode(tmp_path: Path) -> None:
    runtime = tmp_path / "dist" / "spkup"
    bundle = runtime / "_internal"
    runtime_cuda_bin = runtime / "nvidia" / "cublas" / "bin"
    bundle_cuda_bin = bundle / "nvidia" / "cudnn" / "bin"
    runtime.mkdir(parents=True)
    bundle.mkdir(parents=True)
    runtime_cuda_bin.mkdir(parents=True)
    bundle_cuda_bin.mkdir(parents=True)

    with patch.object(__main__.sys, "platform", "win32"), patch.object(
        __main__.sys, "frozen", True, create=True
    ), patch.object(__main__.sys, "_MEIPASS", str(bundle), create=True), patch.object(
        __main__.sys, "executable", str(runtime / "spkup.exe")
    ):
        assert __main__._dll_search_dirs() == [
            runtime.resolve(),
            runtime_cuda_bin.resolve(),
            bundle.resolve(),
            bundle_cuda_bin.resolve(),
        ]


def test_frozen_macos_app_uses_certifi_ca_bundle(monkeypatch) -> None:
    from types import SimpleNamespace

    certifi = SimpleNamespace(where=lambda: "/bundle/certifi/cacert.pem")
    monkeypatch.setitem(__main__.sys.modules, "certifi", certifi)  # not installed on Windows CI
    monkeypatch.delenv("SSL_CERT_FILE", raising=False)
    monkeypatch.setattr(__main__, "is_frozen_build", lambda: True)
    monkeypatch.setattr(__main__.sys, "platform", "darwin")

    __main__._use_bundled_ca_certificates()

    assert __main__.os.environ["SSL_CERT_FILE"] == "/bundle/certifi/cacert.pem"


def test_ca_bundle_keeps_a_user_setting_and_skips_other_builds(monkeypatch) -> None:
    monkeypatch.setenv("SSL_CERT_FILE", "/custom/ca.pem")
    monkeypatch.setattr(__main__, "is_frozen_build", lambda: True)
    monkeypatch.setattr(__main__.sys, "platform", "darwin")
    __main__._use_bundled_ca_certificates()
    assert __main__.os.environ["SSL_CERT_FILE"] == "/custom/ca.pem"

    monkeypatch.delenv("SSL_CERT_FILE")
    monkeypatch.setattr(__main__, "is_frozen_build", lambda: False)
    __main__._use_bundled_ca_certificates()
    assert "SSL_CERT_FILE" not in __main__.os.environ


def test_unhandled_exceptions_are_logged_not_fatal(caplog) -> None:
    try:
        raise AttributeError("'App' object has no attribute '_tray'")
    except AttributeError as exc:
        __main__._log_unhandled_exception(type(exc), exc, exc.__traceback__)

    assert "Unhandled exception" in caplog.text
    assert "_tray" in caplog.text
