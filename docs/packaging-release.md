# spkup — Packaging and Release Runbook

> Release/versioning contract baseline. This file defines the version source of truth, supported platform artifact shapes, and the operator workflow to prepare and cut a release.

---

## 1. Versioning Contract

The project uses one authoritative release version:

- Source version format: `X.Y.Z`
- Source of truth: `src/spkup/__init__.py`
- Build metadata source: Hatchling reads the version from `src/spkup/__init__.py`
- Git release tag format: `vX.Y.Z`
- Release title and artifact names: derived from the same `X.Y.Z`

Examples:

- Source version: `0.1.0`
- Git tag: `v0.1.0`
- Release artifacts: `spkup-0.1.0-windows-x64.zip`, `spkup-0.1.0-macos-arm64.zip`

Rules:

1. Do not set a release version anywhere else in the repository metadata.
2. Do not create a release tag that does not match `src/spkup/__init__.py`.
3. Do not rename release artifacts by hand to a different version string.

---

## 2. Platform Artifact Baseline

The Windows release artifact remains the production baseline:

- Platform: Windows 11 x64
- Packaging direction: PyInstaller frozen build
- Distribution channel: GitHub Releases
- Artifact form: versioned ZIP archive containing the runnable Windows app bundle

Baseline artifact naming:

- Archive: `spkup-X.Y.Z-windows-x64.zip`
- Expanded app folder: `spkup-X.Y.Z-windows-x64/`
- Primary executable inside the bundle: `spkup.exe`

Baseline expectations for the first packaged release:

- The artifact is built from a tagged commit
- The artifact launches on a clean Windows machine with the expected runtime files bundled
- The artifact includes the NVIDIA CUDA/cuDNN runtime DLLs required for GPU transcription on the target Windows RTX machine
- The artifact supports the core user flow: tray startup, hotkey capture, recording, transcription, overlay feedback, and clipboard output

The macOS ARM64 release artifact is additive and does not replace the Windows baseline:

- Platform: Apple Silicon macOS ARM64
- Packaging direction: PyInstaller `.app` bundle wrapped in a versioned ZIP folder
- Distribution channel: GitHub Releases
- Artifact form: `spkup-X.Y.Z-macos-arm64.zip`
- Expanded app folder: `spkup-X.Y.Z-macos-arm64/`
- Primary app inside the folder: `spkup.app`
- Primary executable inside the app: `spkup.app/Contents/MacOS/spkup`
- Runtime default: mlx-whisper `large-v3-turbo` on the Apple GPU
- The spec bundles `mlx` (including `mlx.metallib`), `mlx_whisper`, and scipy's vendored array-api shims, and excludes `torch`. The app folder is ~630 MB

The macOS artifact must be built on an Apple Silicon runner or host and the packaged executable must report `arm64` via `file`.

The bundled OpenSSL looks for CA certificates under the build machine's Python install (`/Library/Frameworks/Python.framework/.../etc/openssl` on the CI runner, `/opt/homebrew/etc/openssl@3` on a Homebrew build). Users' Macs usually have neither, so the frozen macOS app sets `SSL_CERT_FILE` to the bundled `certifi` CA file at startup (`__main__._use_bundled_ca_certificates`). A local Homebrew build can hide this problem, so test HTTPS (the update check) with the CI ZIP.

Current platform baselines do not yet promise:

- Apple Developer ID signing (macOS uses a self-signed identity, see §7)
- Installer UX
- macOS notarization
- Intel macOS or Linux artifacts

---

## 3. Release Preparation Checklist

Before cutting `vX.Y.Z`:

1. Confirm the working tree is ready for release.
2. Update `src/spkup/__init__.py` so `__version__` is the intended `X.Y.Z` release.
3. Run local automated validation:

```bash
QT_QPA_PLATFORM=offscreen PYTHONPATH=src pytest
```

4. If validating a Windows frozen release candidate, confirm the CUDA runtime DLL
   contract before packaging or upload:

```bash
python -m spkup.packaging_validation dist\spkup
```

5. If validating a macOS ARM64 release candidate, build and verify the package:

```bash
python -m PyInstaller --clean spkup-macos.spec
file dist/spkup.app/Contents/MacOS/spkup
```

Then wrap it as `spkup-X.Y.Z-macos-arm64.zip` with `spkup.app` inside the versioned top-level folder.

6. Run the local manual smoke checks required for the current release candidate on every affected platform:

- App starts successfully
- Tray/menu-bar icon appears and quit still works
- Hotkey starts and stops capture correctly
- A spoken sample produces transcription output
- Overlay state changes remain correct
- Clipboard receives the transcription result
- macOS prompts or already has Microphone and Accessibility/Input Monitoring permissions
- macOS unsigned-app launch friction is documented for the candidate

7. Verify the release version contract is still aligned:

- `src/spkup/__init__.py` contains `X.Y.Z`
- Intended Git tag is `vX.Y.Z`
- Intended artifact names use `X.Y.Z` for both platform ZIPs

If any of those values differ, stop and correct the version source before tagging.

---

### Local build and install

`scripts/build-macos.sh` and `scripts/build-windows.ps1` run the same PyInstaller steps as the
release workflow (including the arm64 check on macOS and `spkup.packaging_validation` on
Windows), then install the bundle for the current user: `/Applications/spkup.app` on macOS,
`%LOCALAPPDATA%\Programs\spkup` plus a Start Menu shortcut on Windows. `SPKUP_INSTALL_DIR`
overrides the target. They do not create release ZIPs.

`build-windows.ps1` builds its `.venv` from an x64 Python 3.12 found via `py -0p`, also on
Windows on ARM, because the artifact is windows-x64 and the NVIDIA wheels have no ARM64
build. A python.org x64 install or `uv python install cpython-3.12-windows-x86_64-none`
both work. An existing non-x64 `.venv` stops the build; delete it and rerun.

Local macOS builds carry a new ad-hoc signature each time, so macOS may ask for Input
Monitoring again after a reinstall.

## 4. Cutting the Release

Use the following operator workflow to prepare and publish a release:

1. Commit the release-preparation changes, including the version bump if one was required.
2. Create an annotated tag that matches the source version exactly:

```bash
git tag -a vX.Y.Z -m "spkup vX.Y.Z"
```

3. Push the commit and tag:

```bash
git push origin <branch>
git push origin vX.Y.Z
```

4. Push the matching `vX.Y.Z` tag.
5. The GitHub Actions workflow in `.github/workflows/release.yml` builds Windows and macOS ARM64 artifacts and publishes both ZIPs to the matching GitHub Release only after both platform builds succeed.

The local validation and version-alignment checks above still happen before tagging. The release workflow automates packaging and upload after the matching tag is pushed; it does not change the version contract.

---

## 5. Automation Boundary

Future workflow changes should preserve this contract rather than replace it:

- Packaging configuration should derive artifact names from `src/spkup.__version__`
- CI should validate tests and packaging against the same version source
- Release automation should trigger only from `vX.Y.Z` tags
- GitHub Release names and uploaded artifacts should use the same `X.Y.Z`

If a future workflow needs additional metadata, add it around this contract instead of introducing a second version source.

Windows release and nightly packaging jobs install the `gpu` optional dependency
group before PyInstaller runs. This makes NVIDIA runtime wheels available for
`spkup.spec`, which collects their DLLs into the frozen bundle. The workflows
then run `python -m spkup.packaging_validation dist\spkup` before ZIP
publication; missing critical CUDA/cuDNN DLLs fail the Windows build instead of
publishing a CPU-fallback artifact.

macOS release and nightly packaging jobs intentionally do not install the
Windows `gpu` optional dependency group and do not run CUDA DLL validation. They
build from `spkup-macos.spec`, assert `uname -m` is `arm64`, and verify the
packaged executable is arm64 before ZIP publication.

---

## 6. Runtime Auto-Update Contract

Packaged builds check GitHub Releases on startup by default. The runtime updater uses the same release contract defined above:

- Eligible release tags are semantic `vX.Y.Z` tags.
- Draft releases are ignored.
- Scheduled nightly builds publish normal GitHub Releases, so the updater primarily tracks normal releases.
- Older pre-releases may still exist in release history, but future scheduled artifacts should not carry the pre-release badge.
- The app only considers a release relevant when it includes the current platform asset:
  - Windows: `spkup-X.Y.Z-windows-x64.zip`
  - macOS ARM64: `spkup-X.Y.Z-macos-arm64.zip`
- The user is prompted before any download or apply step.
- Source/development runs can detect that an update exists, but automatic apply is only supported in frozen builds.
- The download must match the asset `size` and the `digest` (SHA-256) that the GitHub Releases API reports for it. GitHub computes the digest on upload, so the workflows publish no separate checksum file.

The apply flow is staged because neither platform can safely replace the running app. After the user confirms, spkup downloads the ZIP under the platform update staging folder.

- Windows: validates that the ZIP contains the expected `spkup.exe`, launches a helper PowerShell process, exits, and lets the helper extract and start the new bundle.
- macOS: extracts the ZIP with `ditto` into `.spkup-update-X.Y.Z/` in the folder that holds the installed `spkup.app` (same volume, so the swap is a rename). It checks the bundle id, the version, `codesign --verify --deep --strict`, and, when the installed app is signed with a certificate, that the new app satisfies the installed app's designated requirement. A helper bash process waits up to 30 s for spkup to quit (otherwise it cancels), then swaps the new and old app in one atomic step (`renamex_np` with `RENAME_SWAP`, called through `osascript -l JavaScript`), so the install path always holds a whole app even if the helper dies. It opens the new app and waits up to 45 s for the start marker `~/Library/Caches/spkup/updates/X.Y.Z/started`, which the new version writes 5 s after launch. With the marker, or with the new app still running, the update stays even if the user quits it right away; otherwise the helper swaps the previous version back. Its log is `~/Library/Caches/spkup/updates/X.Y.Z/apply-update.log`. The folder must be writable by the user; a translocated app (run from the ZIP without moving it) is refused. Files downloaded with `urllib` get no `com.apple.quarantine` attribute, so Gatekeeper does not block the new app.

Current limitations:

- Windows ZIPs are not code-signed.
- The first update from 0.4.x installs whatever certificate the release carries: an ad hoc app has no certificate requirement to pin the signer to. From then on the updater refuses a build signed by another identity.
- The SHA-256 comes from the same GitHub API response as the download URL, so it protects against corruption and partial downloads, not against a compromised GitHub account.
- There is no channel selector yet; scheduled releases are treated as the active release stream by design.
- macOS artifacts are unsigned and non-notarized.

---

## 7. macOS Signing Identity

macOS ties Accessibility, Input Monitoring and Microphone grants to the app's designated requirement. PyInstaller signs ad hoc, which pins one build's `cdhash`, so every new build looks like a different app and the grants stop working. `scripts/sign-macos.sh` re-signs `spkup.app` with the stable self-signed identity "spkup Code Signing". The requirement then becomes `identifier "dev.andremorata.spkup" and certificate leaf = H"<cert>"`, which every build signed with the same certificate satisfies.

Keychain items work the same way: an item's access list holds the requirement of the app that may read it without asking. With the stable identity, a new build is already on the list, so the Keychain stops asking for the login password after each update.

`release.yml`, `nightly.yml` and `scripts/build-macos.sh` run the script. CI reads the identity from the `MACOS_SIGNING_P12_BASE64` and `MACOS_SIGNING_P12_PASSWORD` repository secrets. Local builds use the identity from your keychain. Without either, the script keeps the ad hoc signature and prints a warning.

One-time setup, on a Mac, with Homebrew `openssl` (OpenSSL 3):

```bash
openssl req -x509 -newkey rsa:2048 -nodes -days 3650 -subj "/CN=spkup Code Signing" \
  -addext "keyUsage=critical,digitalSignature" \
  -addext "extendedKeyUsage=critical,codeSigning" \
  -keyout spkup-signing.key -out spkup-signing.crt
openssl pkcs12 -export -legacy -inkey spkup-signing.key -in spkup-signing.crt \
  -out spkup-signing.p12            # prompts for an export password
gh secret set MACOS_SIGNING_P12_PASSWORD -R andremorata/spkup     # paste the export password
base64 -i spkup-signing.p12 | gh secret set MACOS_SIGNING_P12_BASE64 -R andremorata/spkup
security import spkup-signing.p12 -k ~/Library/Keychains/login.keychain-db -T /usr/bin/codesign
rm spkup-signing.key spkup-signing.crt
```

Keep `spkup-signing.p12` and its password in a password manager. Losing it means a new certificate, and every user grants the permissions once more. Anyone holding it can sign an app that inherits spkup's grants, so never commit it.

The first signed release still asks for the permissions once, because the installed ad hoc app's grants pin its `cdhash`. From then on the grants carry over. The certificate is not trusted by Gatekeeper; that is fine because the in-app updater's download carries no quarantine attribute, and a first install from the browser still needs the usual right-click → Open.

