"""Exercise the release step with a local Git remote and no SSH access."""

import hashlib
import os
import subprocess
import tempfile

import pytest

from scripts import update_homebrew_cask as update


def test_update_cask(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GIT_ALLOW_PROTOCOL", "file")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    monkeypatch.delenv("TAP_DEPLOY_KEY", raising=False)
    assets = tmp_path / "release-assets"
    assets.mkdir()
    (assets / "spkup-0.10.0-macos-arm64.zip").touch()
    update.main("0.10.0")  # A non-notarized release needs no key.

    tap = tmp_path / "tap"
    tap.mkdir()
    monkeypatch.setattr(update, "TAP", str(tap))

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=tap, text=True).strip()

    git("init", "-b", "main")
    git("config", "user.name", "test")
    git("config", "user.email", "test@example.com")
    git("config", "receive.denyCurrentBranch", "updateInstead")
    cask = tap / "Casks/spkup.rb"
    cask.parent.mkdir()
    cask.write_text('  version "0.9.0"\n  sha256 "' + "0" * 64 + '"\n  auto_updates true\n')
    git("add", ".")
    git("commit", "-m", "Seed tap")

    def publish(version, content=b"zip"):
        monkeypatch.setenv("TAP_DEPLOY_KEY", "fake")
        (assets / f"spkup-{version}-macos-arm64-notarized.zip").write_bytes(content)
        update.main(version)

    # A second app lands between the clone and the first push.
    original = update.commit_update

    def race(*args):
        changed = original(*args)
        monkeypatch.setattr(update, "commit_update", original)
        (tap / "Casks/other.rb").touch()
        git("add", ".")
        git("commit", "-m", "Add another app")
        return changed

    monkeypatch.setattr(update, "commit_update", race)
    publish("0.10.0")
    assert (tap / "Casks/other.rb").exists()
    assert cask.read_text() == (
        f'  version "0.10.0"\n  sha256 "{hashlib.sha256(b"zip").hexdigest()}"\n  auto_updates true\n'
    )
    head = git("rev-parse", "HEAD")
    publish("0.10.0")
    publish("0.9.1")
    assert git("rev-parse", "HEAD") == head
    publish("0.10.0", b"rebuilt")
    assert hashlib.sha256(b"rebuilt").hexdigest() in cask.read_text()

    def newer_release(*args):
        monkeypatch.setattr(update, "commit_update", original)
        changed = original(*args)
        cask.write_text(cask.read_text().replace("0.10.0", "0.12.0"))
        git("commit", "-am", "Publish a newer spkup")
        return changed

    monkeypatch.setattr(update, "commit_update", newer_release)
    publish("0.11.0")
    assert "0.12.0" in cask.read_text()

    git("config", "receive.denyCurrentBranch", "refuse")
    with pytest.raises(subprocess.CalledProcessError):
        publish("0.13.0")
    assert "0.12.0" in cask.read_text()
    assert not list(tmp_path.rglob("deploy_key"))
