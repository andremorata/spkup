import hashlib
import io
import os
import plistlib
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from spkup.update_checker import ReleaseAsset, UpdateInfo
from spkup.updater import (
    UnknownSignerError,
    UpdateApplyError,
    build_macos_update_script,
    build_update_script,
    check_macos_bundle,
    current_app_bundle,
    download_update_asset,
    launch_staged_update,
    mark_update_started,
    needs_manual_install,
    stage_update,
    validate_update_archive,
)


def _update(version: str = "1.2.3") -> UpdateInfo:
    return UpdateInfo(
        version=version,
        tag_name=f"v{version}",
        release_name=f"spkup v{version}",
        html_url=f"https://github.com/andremorata/spkup/releases/tag/v{version}",
        prerelease=True,
        published_at=None,
        asset=ReleaseAsset(
            name=f"spkup-{version}-windows-x64.zip",
            browser_download_url=f"https://example.test/spkup-{version}.zip",
            size=100,
        ),
    )


def _write_update_zip(path: Path, version: str = "1.2.3") -> Path:
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(f"spkup-{version}-windows-x64/spkup.exe", "")
        archive.writestr(f"spkup-{version}-windows-x64/lib/example.dll", "")
    return path


def _write_macos_update_zip(path: Path, version: str = "1.2.3") -> Path:
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(
            f"spkup-{version}-macos-arm64/spkup.app/Contents/MacOS/spkup",
            "",
        )
    return path


def test_validate_update_archive_requires_expected_exe(tmp_path) -> None:
    archive = _write_update_zip(tmp_path / "update.zip")

    assert validate_update_archive(archive, "1.2.3") == "spkup-1.2.3-windows-x64"


def test_validate_update_archive_accepts_macos_bundle_shape(tmp_path) -> None:
    archive = _write_macos_update_zip(tmp_path / "macos-update.zip")

    assert (
        validate_update_archive(archive, "1.2.3", platform_tag="macos-arm64")
        == "spkup-1.2.3-macos-arm64"
    )


def test_validate_update_archive_rejects_wrong_shape(tmp_path) -> None:
    archive = tmp_path / "bad.zip"
    with zipfile.ZipFile(archive, "w") as zip_file:
        zip_file.writestr("spkup.exe", "")

    with pytest.raises(UpdateApplyError, match="unexpected top-level entry"):
        validate_update_archive(archive, "1.2.3")


def test_validate_update_archive_rejects_directory_traversal(tmp_path) -> None:
    archive = tmp_path / "bad-traversal.zip"
    with zipfile.ZipFile(archive, "w") as zip_file:
        zip_file.writestr("spkup-1.2.3-windows-x64/spkup.exe", "")
        zip_file.writestr("spkup-1.2.3-windows-x64/../evil.dll", "")

    with pytest.raises(UpdateApplyError, match="directory traversal"):
        validate_update_archive(archive, "1.2.3")


def test_validate_update_archive_rejects_entries_outside_bundle_root(tmp_path) -> None:
    archive = tmp_path / "bad-root.zip"
    with zipfile.ZipFile(archive, "w") as zip_file:
        zip_file.writestr("spkup-1.2.3-windows-x64/spkup.exe", "")
        zip_file.writestr("other-bundle/readme.txt", "")

    with pytest.raises(UpdateApplyError, match="unexpected top-level entry"):
        validate_update_archive(archive, "1.2.3")


def test_build_update_script_waits_extracts_and_restarts(tmp_path) -> None:
    archive = _write_update_zip(tmp_path / "update.zip")
    executable = tmp_path / "spkup-1.2.2-windows-x64" / "spkup.exe"
    executable.parent.mkdir()
    executable.write_text("", encoding="utf-8")

    script = build_update_script(
        zip_path=archive,
        version="1.2.3",
        current_pid=1234,
        current_executable=executable,
        script_path=tmp_path / "apply-update.ps1",
    )
    text = script.read_text(encoding="utf-8")

    assert "Wait-Process -Id $pidToWait" in text
    assert "Expand-Archive -Path $zipPath" in text
    assert "Start-Process -FilePath $newExe" in text
    assert "$bundleName = 'spkup-1.2.3-windows-x64'" in text


def test_launch_staged_update_rejects_source_runs(monkeypatch, tmp_path) -> None:
    archive = _write_update_zip(tmp_path / "update.zip")
    monkeypatch.setattr(sys, "frozen", False, raising=False)

    with pytest.raises(UpdateApplyError, match="packaged app"):
        launch_staged_update(_update(), archive)


def test_launch_staged_update_wraps_popen_oserror(monkeypatch, tmp_path) -> None:
    archive = _write_update_zip(tmp_path / "update.zip")
    executable = tmp_path / "spkup-1.2.2-windows-x64" / "spkup.exe"
    executable.parent.mkdir()
    executable.write_text("", encoding="utf-8")
    monkeypatch.setattr("spkup.updater.can_auto_apply_update", lambda: True)
    monkeypatch.setattr("spkup.updater.is_macos", lambda: False)
    monkeypatch.setattr("spkup.updater.subprocess.Popen", lambda *args, **kwargs: (_ for _ in ()).throw(OSError("boom")))

    with pytest.raises(UpdateApplyError, match="Could not launch staged updater: boom"):
        launch_staged_update(_update(), archive, current_executable=executable)


def _serve(monkeypatch, payload: bytes) -> None:
    monkeypatch.setattr(
        "spkup.updater.urllib.request.urlopen",
        lambda *args, **kwargs: io.BytesIO(payload),
    )


def _asset_update(payload: bytes, *, size=None, sha256=None) -> UpdateInfo:
    update = _update()
    asset = ReleaseAsset(
        name=update.asset.name,
        browser_download_url=update.asset.browser_download_url,
        size=len(payload) if size is None else size,
        sha256=hashlib.sha256(payload).hexdigest() if sha256 is None else sha256,
    )
    return UpdateInfo(**{**update.__dict__, "asset": asset})


def test_download_update_asset_keeps_file_matching_size_and_sha256(monkeypatch, tmp_path) -> None:
    _serve(monkeypatch, b"zip bytes")

    path = download_update_asset(_asset_update(b"zip bytes"), tmp_path)

    assert path.read_bytes() == b"zip bytes"


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [({"size": 3}, "expected 3"), ({"sha256": "0" * 64}, "SHA-256")],
)
def test_download_update_asset_rejects_mismatch(monkeypatch, tmp_path, kwargs, message) -> None:
    _serve(monkeypatch, b"zip bytes")

    with pytest.raises(UpdateApplyError, match=message):
        download_update_asset(_asset_update(b"zip bytes", **kwargs), tmp_path)

    assert list(tmp_path.iterdir()) == []


def test_current_app_bundle_finds_the_app(tmp_path) -> None:
    exe = tmp_path / "spkup.app" / "Contents" / "MacOS" / "spkup"

    assert current_app_bundle(exe) == (tmp_path / "spkup.app").resolve()


def test_current_app_bundle_rejects_translocated_copy() -> None:
    exe = Path("/private/var/folders/x/AppTranslocation/ABC/d/spkup.app/Contents/MacOS/spkup")

    with pytest.raises(UpdateApplyError, match="temporary copy"):
        current_app_bundle(exe)


def _fake_app(path: Path, version: str, identifier: str = "dev.andremorata.spkup") -> Path:
    (path / "Contents" / "MacOS").mkdir(parents=True)
    (path / "Contents" / "Info.plist").write_bytes(
        plistlib.dumps({"CFBundleIdentifier": identifier, "CFBundleShortVersionString": version})
    )
    (path / "Contents" / "MacOS" / "spkup").write_text(version, encoding="utf-8")
    return path


def test_check_macos_bundle_rejects_other_identifier_or_version(tmp_path) -> None:
    current = _fake_app(tmp_path / "current.app", "1.2.2")

    with pytest.raises(UpdateApplyError, match="bundle identifier"):
        check_macos_bundle(_fake_app(tmp_path / "a.app", "1.2.3", "evil"), current, "1.2.3")
    with pytest.raises(UpdateApplyError, match="not version 1.2.3"):
        check_macos_bundle(_fake_app(tmp_path / "b.app", "1.2.4"), current, "1.2.3")


def _fake_codesign(monkeypatch, *, team: str = "not set", known_signer: bool = True) -> list[list[str]]:
    """Stand in for codesign: the running app has that team, the new one a known signer or not."""
    calls = []

    def fake_run(command):
        calls.append(command)
        if command[:2] == ["codesign", "-dv"]:
            return f"Identifier=dev.andremorata.spkup\nTeamIdentifier={team}\n"
        if not known_signer and any(arg.startswith("-R=") for arg in command):
            raise UpdateApplyError("test-requirement: code failed to satisfy specified code requirement(s)")
        return ""

    monkeypatch.setattr("spkup.updater._run", fake_run)
    return calls


def _requirement(calls: list[list[str]]) -> str:
    (requirement,) = [arg for command in calls for arg in command if arg.startswith("-R=")]
    return requirement


# "not set" is both the self-signed identity and an ad hoc build.
@pytest.mark.parametrize("team", ["not set", "ABCDE12345"])
def test_check_macos_bundle_accepts_only_the_two_known_signers(monkeypatch, tmp_path, team) -> None:
    current = _fake_app(tmp_path / "current.app", "1.2.2")
    calls = _fake_codesign(monkeypatch, team=team)

    check_macos_bundle(_fake_app(tmp_path / "new.app", "1.2.3"), current, "1.2.3")

    self_signed, developer_id = _requirement(calls).split(" or ")
    assert 'certificate leaf = H"6e81321e82914d8e5c2112c1c0891139a6a0052e"' in self_signed
    assert "anchor apple generic" in developer_id
    assert 'certificate leaf[subject.OU] = "PUPM94MU32"' in developer_id
    for requirement in (self_signed, developer_id):
        assert 'identifier "dev.andremorata.spkup"' in requirement


def test_check_macos_bundle_keeps_a_developer_id_app_on_developer_id(monkeypatch, tmp_path) -> None:
    current = _fake_app(tmp_path / "current.app", "1.2.2")
    calls = _fake_codesign(monkeypatch, team="PUPM94MU32")

    check_macos_bundle(_fake_app(tmp_path / "new.app", "1.2.3"), current, "1.2.3")

    assert "PUPM94MU32" in _requirement(calls)
    assert "6e81321e" not in _requirement(calls)


@pytest.mark.skipif(sys.platform != "darwin", reason="codesign is macOS-only")
def test_check_macos_bundle_refuses_an_ad_hoc_update(tmp_path) -> None:
    """The real codesign parses the requirement and refuses a build that nobody signed."""
    apps = [_fake_app(tmp_path / f"{v}.app", v) for v in ("1.2.2", "1.2.3")]
    for app in apps:
        shutil.copy("/usr/bin/true", app / "Contents" / "MacOS" / "spkup")
        info = plistlib.loads((app / "Contents" / "Info.plist").read_bytes())
        (app / "Contents" / "Info.plist").write_bytes(
            plistlib.dumps({**info, "CFBundleExecutable": "spkup"})
        )
        subprocess.run(["codesign", "--force", "--sign", "-", str(app)], check=True, capture_output=True)

    with pytest.raises(UnknownSignerError, match="does not know"):
        check_macos_bundle(apps[1], apps[0], "1.2.3")


def _stage_macos_update(monkeypatch, tmp_path: Path, error: UpdateApplyError) -> Path:
    def fail(*_args):
        raise error

    monkeypatch.setattr("spkup.updater.is_macos", lambda: True)
    monkeypatch.setattr("spkup.updater.update_staging_root", lambda: tmp_path)
    monkeypatch.setattr("spkup.updater.current_app_bundle", lambda: tmp_path / "spkup.app")
    monkeypatch.setattr("spkup.updater.prepare_macos_update", fail)
    zip_path = tmp_path / "update.zip"
    zip_path.write_bytes(b"zip")
    with pytest.raises(type(error)):
        stage_update(_update(), zip_path)
    return zip_path


def test_stage_update_remembers_a_refused_signer(monkeypatch, tmp_path) -> None:
    zip_path = _stage_macos_update(monkeypatch, tmp_path, UnknownSignerError("no"))

    assert needs_manual_install("1.2.3")
    assert not needs_manual_install("1.2.4")
    assert not zip_path.exists()


def test_check_macos_bundle_does_not_blame_the_signer_when_codesign_fails(monkeypatch, tmp_path) -> None:
    current = _fake_app(tmp_path / "current.app", "1.2.2")

    def fake_run(command):
        if any(arg.startswith("-R=") for arg in command):
            raise UpdateApplyError("codesign failed: timed out after 600 seconds")
        return ""

    monkeypatch.setattr("spkup.updater._run", fake_run)
    with pytest.raises(UpdateApplyError, match="timed out") as caught:
        check_macos_bundle(_fake_app(tmp_path / "new.app", "1.2.3"), current, "1.2.3")

    assert not isinstance(caught.value, UnknownSignerError)


def test_stage_update_lets_other_failures_be_tried_again(monkeypatch, tmp_path) -> None:
    _stage_macos_update(monkeypatch, tmp_path, UpdateApplyError("disk full"))

    assert not needs_manual_install("1.2.3")


def _run_swap(tmp_path: Path, new_app_starts: bool) -> Path:
    """Run the real swap script (real osascript swap) with fake open/ps on throwaway bundles.

    A started app writes the marker and then quits at once, as when the user
    closes it seconds after the update: that must still count as a good update.
    """
    app = _fake_app(tmp_path / "Applications" / "spkup.app", "1.2.2")
    staging = tmp_path / "Applications" / ".spkup-update-1.2.3"
    new_app = _fake_app(staging / "spkup-1.2.3-macos-arm64" / "spkup.app", "1.2.3")
    marker = tmp_path / "started"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    touch = f'touch "{marker}"\n' if new_app_starts else ""
    (bin_dir / "open").write_text(f'#!/bin/bash\necho "$1" >> "$OPEN_LOG"\n{touch}', encoding="utf-8")
    (bin_dir / "ps").write_text("#!/bin/bash\n", encoding="utf-8")
    for tool in bin_dir.iterdir():
        tool.chmod(0o755)
    exited = subprocess.Popen(["true"])
    exited.wait()
    script = build_macos_update_script(
        new_app=new_app,
        current_app=app,
        current_pid=exited.pid,
        script_path=tmp_path / "apply-update.sh",
        log_path=tmp_path / "apply-update.log",
        started_marker=marker,
        start_timeout_seconds=1,
    )
    env = {**os.environ, "PATH": f"{bin_dir}:/usr/bin:/bin", "OPEN_LOG": str(tmp_path / "open.log")}
    subprocess.run(["/bin/bash", str(script)], env=env, check=False, timeout=60)
    assert not staging.exists(), (tmp_path / "apply-update.log").read_text(encoding="utf-8")
    assert (tmp_path / "open.log").read_text(encoding="utf-8").splitlines()[-1] == str(app)
    return app


@pytest.mark.skipif(sys.platform != "darwin", reason="the swap helper is macOS-only")
def test_macos_swap_script_keeps_new_app_even_if_user_quits_it(tmp_path) -> None:
    app = _run_swap(tmp_path, new_app_starts=True)

    assert (app / "Contents" / "MacOS" / "spkup").read_text(encoding="utf-8") == "1.2.3"


@pytest.mark.skipif(sys.platform != "darwin", reason="the swap helper is macOS-only")
def test_macos_swap_script_restores_old_app_when_new_one_never_starts(tmp_path) -> None:
    app = _run_swap(tmp_path, new_app_starts=False)

    assert (app / "Contents" / "MacOS" / "spkup").read_text(encoding="utf-8") == "1.2.2"


def test_mark_update_started_only_after_an_update(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr("spkup.updater.update_staging_root", lambda: tmp_path)

    mark_update_started("1.2.3")
    assert not (tmp_path / "1.2.3").exists()

    (tmp_path / "1.2.3").mkdir()
    mark_update_started("1.2.3")
    assert (tmp_path / "1.2.3" / "started").exists()
