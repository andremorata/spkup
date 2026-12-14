from __future__ import annotations

import hashlib
import logging
import os
import plistlib
import shlex
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path, PurePosixPath
from textwrap import dedent
import urllib.error
import urllib.request

from PyQt6.QtCore import QThread, pyqtSignal

from spkup import __version__
from spkup.platform_support import (
    MACOS_ARM64_TAG,
    WINDOWS_X64_TAG,
    bundle_root_name,
    is_macos,
    supports_automatic_update_apply,
    update_staging_root,
)
from spkup.update_checker import UpdateInfo

_log = logging.getLogger(__name__)


# The only two signers a macOS update may have: the self-signed "spkup Code Signing" certificate
# and Developer ID of team PUPM94MU32 (docs/packaging-release.md §7).
_DEVELOPER_TEAM = "PUPM94MU32"
_SELF_SIGNED_REQUIREMENT = (
    'identifier "dev.andremorata.spkup" and '
    'certificate leaf = H"6e81321e82914d8e5c2112c1c0891139a6a0052e"'
)
_DEVELOPER_ID_REQUIREMENT = (
    'identifier "dev.andremorata.spkup" and anchor apple generic and '
    "certificate 1[field.1.2.840.113635.100.6.2.6] exists and "
    "certificate leaf[field.1.2.840.113635.100.6.1.13] exists and "
    f'certificate leaf[subject.OU] = "{_DEVELOPER_TEAM}"'
)


class UpdateApplyError(RuntimeError):
    """Raised when an update cannot be staged or applied."""


class UnknownSignerError(UpdateApplyError):
    """Raised when neither known identity signed an update, so only the user can install it."""


def can_auto_apply_update() -> bool:
    return supports_automatic_update_apply() and bool(getattr(sys, "frozen", False))


def update_staging_dir(version: str) -> Path:
    return update_staging_root() / version


def download_update_asset(update: UpdateInfo, destination_dir: Path | None = None) -> Path:
    target_dir = destination_dir or update_staging_dir(update.version)
    target_dir.mkdir(parents=True, exist_ok=True)
    destination = target_dir / update.asset.name
    temp_destination = destination.with_suffix(destination.suffix + ".tmp")

    request = urllib.request.Request(
        update.asset.browser_download_url,
        headers={"User-Agent": f"spkup-updater/{update.version}"},
    )

    digest = hashlib.sha256()
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            with temp_destination.open("wb") as file:
                while chunk := response.read(1024 * 1024):
                    digest.update(chunk)
                    file.write(chunk)
        _verify_download(temp_destination, update, digest.hexdigest())
        os.replace(temp_destination, destination)
    except (OSError, urllib.error.URLError, UpdateApplyError) as exc:
        temp_destination.unlink(missing_ok=True)
        if isinstance(exc, UpdateApplyError):
            raise
        raise UpdateApplyError(f"Could not download update: {exc}") from exc

    return destination


def _verify_download(path: Path, update: UpdateInfo, sha256: str) -> None:
    expected_size = update.asset.size
    if expected_size is not None and path.stat().st_size != expected_size:
        raise UpdateApplyError(
            f"Downloaded update has {path.stat().st_size} bytes, expected {expected_size}."
        )
    if update.asset.sha256 is None:
        _log.warning("Release asset %s has no published SHA-256; checked size only", update.asset.name)
    elif sha256 != update.asset.sha256:
        raise UpdateApplyError("Downloaded update does not match the published SHA-256 checksum.")


def validate_update_archive(
    zip_path: Path,
    version: str,
    platform_tag: str = WINDOWS_X64_TAG,
) -> str:
    expected_root = bundle_root_name(version, platform_tag)
    if expected_root is None:
        raise UpdateApplyError(f"Unsupported update platform: {platform_tag}")

    expected_exe = f"{expected_root}/spkup.exe"
    if platform_tag == "macos-arm64":
        expected_exe = f"{expected_root}/spkup.app/Contents/MacOS/spkup"

    try:
        with zipfile.ZipFile(zip_path) as archive:
            names = set()
            for raw_name in archive.namelist():
                name = raw_name.replace("\\", "/").rstrip("/")
                if not name:
                    continue
                path = PurePosixPath(name)
                parts = path.parts
                if name.startswith("/") or (parts and parts[0].endswith(":")):
                    raise UpdateApplyError(f"Archive contains unsafe absolute path: {raw_name}")
                if "." in parts or ".." in parts:
                    raise UpdateApplyError(
                        f"Archive contains unsafe directory traversal path: {raw_name}"
                    )
                if parts and parts[0] != expected_root:
                    raise UpdateApplyError(
                        f"Archive contains unexpected top-level entry outside {expected_root}: {raw_name}"
                    )
                names.add(name)
    except (OSError, zipfile.BadZipFile) as exc:
        raise UpdateApplyError(f"Downloaded update is not a valid ZIP archive: {exc}") from exc

    if expected_exe not in names:
        raise UpdateApplyError(
            f"Downloaded update does not contain expected executable: {expected_exe}"
        )

    return expected_root


def _ps_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def build_update_script(
    *,
    zip_path: Path,
    version: str,
    current_pid: int,
    current_executable: Path,
    script_path: Path,
) -> Path:
    bundle_name = validate_update_archive(zip_path, version)
    current_dir = current_executable.resolve().parent

    script = dedent(
        f"""
        $ErrorActionPreference = 'Stop'
        $pidToWait = {current_pid}
        $zipPath = {_ps_quote(str(zip_path.resolve()))}
        $currentDir = {_ps_quote(str(current_dir))}
        $bundleName = {_ps_quote(bundle_name)}
        $parentDir = Split-Path -Parent $currentDir
        $newBundleDir = Join-Path $parentDir $bundleName
        $backupDir = Join-Path $parentDir ((Split-Path -Leaf $currentDir) + '.backup-' + (Get-Date -Format 'yyyyMMddHHmmss'))

        try {{
          Wait-Process -Id $pidToWait -ErrorAction SilentlyContinue
        }} catch {{
        }}

        if (Test-Path $newBundleDir) {{
          Remove-Item $newBundleDir -Recurse -Force
        }}

        Expand-Archive -Path $zipPath -DestinationPath $parentDir -Force
        $newExe = Join-Path $newBundleDir 'spkup.exe'
        if (-not (Test-Path $newExe)) {{
          throw "Updated executable was not found at $newExe"
        }}

        if ((Resolve-Path $currentDir).Path -ne (Resolve-Path $newBundleDir).Path) {{
          if (Test-Path $currentDir) {{
            Rename-Item -Path $currentDir -NewName (Split-Path -Leaf $backupDir)
          }}
        }}

        Start-Process -FilePath $newExe
        """
    ).strip() + "\n"

    script_path.parent.mkdir(parents=True, exist_ok=True)
    script_path.write_text(script, encoding="utf-8")
    return script_path


def _run(command: list[str]) -> str:
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=600)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise UpdateApplyError(f"{command[0]} failed: {exc}") from exc
    if result.returncode != 0:
        raise UpdateApplyError(f"{command[0]} failed: {result.stderr.strip() or result.stdout.strip()}")
    return result.stdout + result.stderr


def current_app_bundle(executable: Path | None = None) -> Path:
    """Return the .app bundle that holds the running frozen macOS executable."""
    exe = Path(sys.executable if executable is None else executable).resolve()
    bundle = exe.parents[2]
    if exe.parent.name != "MacOS" or bundle.suffix != ".app":
        raise UpdateApplyError(f"spkup is not running from an app bundle: {exe}")
    if "AppTranslocation" in bundle.parts:
        raise UpdateApplyError(
            "macOS is running spkup from a temporary copy. Move spkup.app to "
            "Applications, open it from there, and try again."
        )
    return bundle


def accepted_signers(current_app: Path) -> str:
    """Return the code requirement an update must satisfy.

    An app on Developer ID stays on it: going back would cost the macOS privacy grants.
    """
    if f"TeamIdentifier={_DEVELOPER_TEAM}" in _run(["codesign", "-dv", str(current_app)]).splitlines():
        return _DEVELOPER_ID_REQUIREMENT
    return f"({_SELF_SIGNED_REQUIREMENT}) or ({_DEVELOPER_ID_REQUIREMENT})"


def check_macos_bundle(new_app: Path, current_app: Path, version: str) -> None:
    """Refuse a bundle that is damaged, mislabeled, or signed by an unknown identity."""
    try:
        new_info = plistlib.loads((new_app / "Contents" / "Info.plist").read_bytes())
        current_info = plistlib.loads((current_app / "Contents" / "Info.plist").read_bytes())
    except (OSError, plistlib.InvalidFileException) as exc:
        raise UpdateApplyError(f"Could not read the app's Info.plist: {exc}") from exc
    if new_info.get("CFBundleIdentifier") != current_info.get("CFBundleIdentifier"):
        raise UpdateApplyError("The downloaded app has a different bundle identifier.")
    if new_info.get("CFBundleShortVersionString") != version:
        raise UpdateApplyError(f"The downloaded app is not version {version}.")

    _run(["codesign", "--verify", "--deep", "--strict", str(new_app)])
    requirement = accepted_signers(current_app)
    try:
        _run(["codesign", "--verify", "--strict", f"-R={requirement}", str(new_app)])
    except UpdateApplyError as exc:
        if "failed to satisfy" not in str(exc):
            raise  # codesign itself failed, which says nothing about the signer
        _log.error("Update %s refused: %s", version, exc)
        raise UnknownSignerError(
            f"spkup {version} is signed with an identity that this version does not know, "
            "so it was not installed."
        ) from exc


def prepare_macos_update(update: UpdateInfo, zip_path: Path, current_app: Path) -> Path:
    """Extract the new spkup.app next to the running one and verify it. Returns its path."""
    root = validate_update_archive(zip_path, update.version, MACOS_ARM64_TAG)
    parent = current_app.parent
    if not os.access(parent, os.W_OK):
        raise UpdateApplyError(
            f"spkup cannot write to {parent}. Download the update from the release page."
        )

    # Same folder as the installed app, so the swap is a rename on one volume.
    staging = parent / f".spkup-update-{update.version}"
    shutil.rmtree(staging, ignore_errors=True)
    try:
        _run(["ditto", "-x", "-k", str(zip_path), str(staging)])
        new_app = staging / root / "spkup.app"
        check_macos_bundle(new_app, current_app, update.version)
    except UpdateApplyError:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return new_app


# renamex_np(RENAME_SWAP) exchanges two paths in one atomic step, so the install
# path always holds a whole app even if the helper dies mid-update. osascript's
# JavaScript bridge reaches it without shipping a compiled helper.
_SWAP_JS = (
    "function run(a){ObjC.bindFunction('renamex_np',['int',['char *','char *','unsigned int']]);"
    "if($.renamex_np(a[0],a[1],2)!==0)throw new Error('renamex_np failed')}"
)


def update_started_marker(version: str) -> Path:
    return update_staging_dir(version) / "started"


def mark_update_started(version: str = __version__) -> None:
    """Tell a waiting macOS update helper that this version came up and stayed up."""
    marker = update_started_marker(version)
    if not marker.parent.is_dir():
        return
    try:
        marker.touch()
    except OSError as exc:
        _log.warning("Could not write the update start marker: %s", exc)


def build_macos_update_script(
    *,
    new_app: Path,
    current_app: Path,
    current_pid: int,
    script_path: Path,
    log_path: Path,
    started_marker: Path,
    start_timeout_seconds: int = 45,
) -> Path:
    q = shlex.quote
    staging = new_app.parent.parent
    script = dedent(
        f"""
        #!/bin/bash
        # Swap spkup.app once the running copy quits. The previous version stays in
        # the staging folder until the new one writes its start marker.
        pid={current_pid}
        app={q(str(current_app))}
        new={q(str(new_app))}
        staging={q(str(staging))}
        marker={q(str(started_marker))}
        exec >>{q(str(log_path))} 2>&1
        echo "$(date) updating $app"
        swap() {{ osascript -l JavaScript -e {q(_SWAP_JS)} "$1" "$2"; }}

        for _ in $(seq 1 150); do kill -0 "$pid" 2>/dev/null || break; sleep 0.2; done
        if kill -0 "$pid" 2>/dev/null; then
          echo "spkup did not quit; update cancelled"
          rm -rf "$staging"
          exit 1
        fi

        rm -f "$marker"
        if ! swap "$new" "$app"; then
          echo "could not swap in the new app; update cancelled"
          rm -rf "$staging"
          open "$app"
          exit 1
        fi
        # "$new" now holds the previous version.

        open "$app"
        for ((i = 0; i < {start_timeout_seconds}; i++)); do
          [ -e "$marker" ] && break
          sleep 1
        done
        # The marker means the new version started; the user may have quit it since.
        # Still running without a marker yet counts too: never swap out a live app.
        if [ -e "$marker" ] || ps -axo comm= | grep -Fxq "$app/Contents/MacOS/spkup"; then
          echo "update applied"
          rm -rf "$staging"
          exit 0
        fi

        echo "the new version did not start; restoring the previous one"
        if swap "$new" "$app"; then
          rm -rf "$staging"
        else
          echo "could not restore; the previous version is at $new"
        fi
        open "$app"
        exit 1
        """
    ).strip() + "\n"

    script_path.parent.mkdir(parents=True, exist_ok=True)
    script_path.write_text(script, encoding="utf-8")
    return script_path


def _refused_marker(version: str) -> Path:
    return update_staging_dir(version) / "refused"


def needs_manual_install(version: str) -> bool:
    """True when this app already refused the signature of that version."""
    return _refused_marker(version).exists()


def stage_update(update: UpdateInfo, zip_path: Path) -> Path:
    """Get a downloaded update ready to apply. Returns what launch_staged_update takes."""
    if not is_macos():
        return zip_path
    try:
        return prepare_macos_update(update, zip_path, current_app_bundle())
    except UnknownSignerError:
        # Remembered, so the app does not download and refuse it again at every start.
        marker = _refused_marker(update.version)
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.touch()
        zip_path.unlink(missing_ok=True)
        raise


def launch_staged_update(
    update: UpdateInfo,
    staged_path: Path,
    *,
    current_pid: int | None = None,
    current_executable: Path | None = None,
) -> Path:
    if not can_auto_apply_update():
        raise UpdateApplyError("Automatic update apply is available only in the packaged app.")

    pid = os.getpid() if current_pid is None else current_pid
    executable = Path(sys.executable) if current_executable is None else current_executable
    staging_dir = update_staging_dir(update.version)
    if is_macos():
        script = build_macos_update_script(
            new_app=staged_path,
            current_app=current_app_bundle(executable),
            current_pid=pid,
            script_path=staging_dir / "apply-update.sh",
            log_path=staging_dir / "apply-update.log",
            started_marker=update_started_marker(update.version),
        )
        command = ["/bin/bash", str(script)]
    else:
        script = build_update_script(
            zip_path=staged_path,
            version=update.version,
            current_pid=pid,
            current_executable=executable,
            script_path=staging_dir / "apply-update.ps1",
        )
        command = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)]

    _log.info("Launching staged updater script: %s", script)
    try:
        # A new session keeps the helper alive after spkup quits.
        subprocess.Popen(command, close_fds=True, start_new_session=is_macos())
    except OSError as exc:
        raise UpdateApplyError(f"Could not launch staged updater: {exc}") from exc
    return script


class UpdateDownloadWorker(QThread):
    download_finished = pyqtSignal(object, object)
    error = pyqtSignal(str)

    def __init__(self, update: UpdateInfo) -> None:
        super().__init__()
        self._update = update

    def run(self) -> None:
        try:
            staged_path = stage_update(self._update, download_update_asset(self._update))
        except UpdateApplyError as exc:
            self.error.emit(str(exc))
            return

        self.download_finished.emit(self._update, staged_path)
