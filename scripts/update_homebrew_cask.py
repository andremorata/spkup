"""Publish the notarized release's checksum to the Homebrew tap."""

import hashlib
import os
import re
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

TAP = "git@github.com:andremorata/homebrew-tap.git"
CASK = "Casks/spkup.rb"
# https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/githubs-ssh-key-fingerprints
HOST = "github.com ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl"
VERSION = r"[0-9]+\.[0-9]+\.[0-9]+"


def commit_update(repo: Path, version: str, digest: str) -> bool:
    cask = repo / CASK
    text = cask.read_text(encoding="utf-8")
    (current,) = re.findall(rf'^  version "({VERSION})"$', text, re.MULTILINE)
    if tuple(map(int, current.split("."))) > tuple(map(int, version.split("."))):
        print(f"Skipping {version}, the cask is already at {current}.")
        return False

    updated = re.sub(rf'^  version "{VERSION}"$', f'  version "{version}"', text, flags=re.MULTILINE)
    updated, count = re.subn(r'^  sha256 "[0-9a-f]{64}"$', f'  sha256 "{digest}"', updated, flags=re.MULTILINE)
    if count != 1:
        raise ValueError(f"Expected exactly one SHA-256 in {CASK}")
    if updated == text:
        print(f"The cask already matches {version}.")
        return False

    cask.write_text(updated, encoding="utf-8")
    subprocess.run(["git", "commit", "-m", f"Update spkup to {version}", "--", CASK], cwd=repo, check=True)
    return True


def publish(work: Path, version: str, digest: str) -> None:
    key = work / "deploy_key"
    hosts = work / "known_hosts"
    secret = os.environ.pop("TAP_DEPLOY_KEY", "")
    if not secret:
        raise SystemExit("TAP_DEPLOY_KEY is required for a notarized release.")
    key.touch(mode=0o600)
    key.write_text(secret.strip() + "\n", encoding="utf-8")
    hosts.write_text(HOST + "\n", encoding="utf-8")
    ssh = shlex.join([
        "ssh", "-F", "/dev/null", "-i", str(key), "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes",
        "-o", "StrictHostKeyChecking=yes", "-o", f"UserKnownHostsFile={hosts}", "-o", "GlobalKnownHostsFile=/dev/null",
    ])
    repo = work / "tap"

    def git(*args):
        return subprocess.check_output(
            ["git", *args], cwd=repo, env={**os.environ, "GIT_SSH_COMMAND": ssh}, text=True
        ).strip()

    repo.mkdir()
    git("clone", "--branch", "main", "--single-branch", TAP, ".")
    git("config", "user.name", "spkup release")
    git("config", "user.email", "41898282+github-actions[bot]@users.noreply.github.com")
    if not commit_update(repo, version, digest):
        return

    for attempt in range(3):
        try:
            git("push", "origin", "HEAD:main")
            return
        except subprocess.CalledProcessError:
            base = git("rev-parse", "origin/main")
            git("fetch", "origin")
            if attempt == 2 or git("rev-parse", "origin/main") == base:
                raise
            if git("diff", "--name-only", base, "origin/main", "--", CASK):
                # A competing spkup release may have won. Recheck its version before writing.
                git("switch", "--detach", "origin/main")
                if not commit_update(repo, version, digest):
                    return
            else:
                git("rebase", "origin/main")


def main(version: str) -> None:
    if not re.fullmatch(VERSION, version):
        raise SystemExit("Expected a release version in X.Y.Z format.")
    archive = Path("release-assets") / f"spkup-{version}-macos-arm64-notarized.zip"
    plain = archive.with_name(f"spkup-{version}-macos-arm64.zip")
    if not archive.is_file() and plain.is_file():
        print(f"Skipping Homebrew update for {version}: the macOS ZIP is not notarized.")
        return
    with archive.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    with tempfile.TemporaryDirectory() as work:
        publish(Path(work), version, digest)


if __name__ == "__main__":
    main(sys.argv[1])
