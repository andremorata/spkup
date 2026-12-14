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
- Release artifacts: `spkup-0.1.0-windows-x64.zip`, `spkup-0.1.0-macos-arm64.zip` (`spkup-0.1.0-macos-arm64-notarized.zip` once notarized, see §7)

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

- Platform: Apple Silicon, macOS 14.4 or later
- Packaging direction: PyInstaller `.app` bundle wrapped in a versioned ZIP folder
- Distribution channel: GitHub Releases
- Artifact form: `spkup-X.Y.Z-macos-arm64.zip`, or `spkup-X.Y.Z-macos-arm64-notarized.zip` for a notarized build (§7)
- Expanded app folder: `spkup-X.Y.Z-macos-arm64/`
- Primary app inside the folder: `spkup.app`
- Primary executable inside the app: `spkup.app/Contents/MacOS/spkup`
- Keep `LSUIElement` enabled for menu-bar startup. Opening Settings or Recent transcriptions switches the app to regular activation until the last window closes.
- Runtime default: mlx-whisper `large-v3-turbo` on the Apple GPU
- The spec bundles `mlx` (including `mlx.metallib`), `mlx_whisper`, and scipy's vendored array-api shims, and excludes `torch`, `numba` and `llvmlite`

### Minimum macOS

The floor is 14.4. `LSMinimumSystemVersion` in `spkup-macos.spec` says so, and Finder refuses to open the app on an older macOS. `scripts/check_macos_minos.py` reads the `minos` of every binary in the bundle and fails the CI build when one needs a newer macOS than the app declares.

The macOS wheel tag alone is insufficient. The PySide6 6.12.1 bindings require macOS 26
even though the Qt framework declares 14.4. Shiboken 6.10 and 6.11 require 15. The Mac
therefore uses 6.9.3, whose arm64 bindings declare 12. Windows uses 6.12.1.

The app carries two builds of the same MLX version. The macOS 14 one runs everywhere. The macOS 26 one also uses the neural accelerators of the M5 GPU. `scripts/rthook_mlx.py` is the only place that chooses: macOS 26.2 or later gets the fast one, and if it does not load, the app uses the other and logs a warning. Measured on an M5 Max with `large-v3-turbo`, the macOS 14 build takes 0.39 s instead of 0.18 s for a 4 s phrase, with the same text. The second build adds about 45 MB to the ZIP.

M1 to M4, and a Mac running macOS 14 or 15, have not been tested.

`scripts/freeze-macos.sh` does all of this and is the only build command. The build machine needs Apple Silicon and the python.org Python. Homebrew's Python is built for the current macOS, so a local build made with it may only run on that Mac. The script warns about it.

### Third-party licenses

Both ZIPs carry the license texts of the bundled components in `third-party-licenses/`. On macOS it is inside `spkup.app/Contents/Resources`, on Windows inside `_internal`. `scripts/third_party_licenses.py` takes them from the installed packages, plus the texts in `third_party_licenses/` for what ships none. A component without a text fails the build.

Keep PySide6-Essentials pinned to the version in [the source notices](../third_party_licenses/README.md).
When updating it, check the source archives and keep them available for recipients of each release.
Refresh `third_party_licenses/Qt-notices.txt` from the `qt_attribution.json` entries and
license files in both versions of Qt Base and Shiboken. Include Core, Gui, Widgets,
the native platform and style plugins and macOS D-Bus. Check optional code against the
packaged modules, including code built into the libraries such as double-conversion.
The QtGui hook keeps the native platform plugin. PNG support is built in. The sounddevice hook
keeps only the target's default PortAudio library, so the Windows package ignores `SD_ENABLE_ASIO`.
The audio runtime hook satisfies faster-whisper's import of `av` without bundling a file decoder.

CI, nightly and release run `python -m spkup.packaging_validation path/to/archive.zip` before upload.
Use the same Python environment as the build. The validator compares the full Qt notice
against the checkout, requires all four binding files and checks native extensions against
the interpreter and the installed file lists of reviewed packages, including both MLX builds.
Review licensing and notices before admitting a new library or plugin. The check cannot
identify every piece of code statically linked into a library.

The bundled OpenSSL looks for CA certificates under the build machine's Python install (`/Library/Frameworks/Python.framework/.../etc/openssl` on the CI runner, `/opt/homebrew/etc/openssl@3` on a Homebrew build). Users' Macs usually have neither, so the frozen macOS app sets `SSL_CERT_FILE` to the bundled `certifi` CA file at startup (`__main__._use_bundled_ca_certificates`). A local Homebrew build can hide this problem, so test HTTPS (the update check) with the CI ZIP.

Current platform baselines do not yet promise:

- Windows code signing
- Installer UX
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
scripts/freeze-macos.sh
scripts/sign-macos.sh dist/spkup.app
scripts/package-macos.sh X.Y.Z
```

6. Run the local manual smoke checks required for the current release candidate on every affected platform:

- App starts successfully
- Tray/menu-bar icon appears and quit still works
- Hotkey starts and stops capture correctly
- A spoken sample produces transcription output
- Overlay state changes remain correct
- Clipboard receives the transcription result
- macOS prompts or already has Microphone and Accessibility/Input Monitoring permissions
- A notarized macOS ZIP opens from the browser download without an approval step

7. Verify the release version contract is still aligned:

- `src/spkup/__init__.py` contains `X.Y.Z`
- Intended Git tag is `vX.Y.Z`
- Intended artifact names use `X.Y.Z` for both platform ZIPs

If any of those values differ, stop and correct the version source before tagging.

---

### Local build and install

`scripts/build-macos.sh` and `scripts/build-windows.ps1` run the same PyInstaller steps as the
release workflow (including the arm64 and minimum macOS checks on macOS, and `spkup.packaging_validation` on
Windows), then install the bundle for the current user: `/Applications/spkup.app` on macOS,
`%LOCALAPPDATA%\Programs\spkup` plus a Start Menu shortcut on Windows. `SPKUP_INSTALL_DIR`
overrides the target. They do not create release ZIPs.

`build-windows.ps1` builds its `.venv` from an x64 Python 3.12 found via `py -0p`, also on
Windows on ARM, because the artifact is windows-x64 and the NVIDIA wheels have no ARM64
build. A python.org x64 install or `uv python install cpython-3.12-windows-x86_64-none`
both work. An existing non-x64 `.venv` stops the build; delete it and rerun.

Without the self-signed identity in your keychain (§7), a local macOS build carries a new ad hoc
signature each time, so macOS may ask for Input Monitoring again after a reinstall.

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
- Releases should come only from `vX.Y.Z` tags. Started by hand, `release.yml` builds and signs the Mac ZIP and publishes nothing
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
build with `scripts/freeze-macos.sh`, sign with `scripts/sign-macos.sh` and zip with
`scripts/package-macos.sh`.

### Homebrew tap

Store the private SSH deploy key in the spkup Actions secret `TAP_DEPLOY_KEY`.
Grant its public key write access only to `andremorata/homebrew-tap`.
The script pins GitHub's [Ed25519 host key](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/githubs-ssh-key-fingerprints)
and removes its temporary key and clone on exit.

After a tag release or a scheduled nightly publishes to GitHub, both workflows
run `scripts/update_homebrew_cask.py` with the release version. It hashes the
downloaded `spkup-X.Y.Z-macos-arm64-notarized.zip` and updates only the version
and SHA-256 in `Casks/spkup.rb` on the tap's `main` branch. A non-notarized ZIP
leaves the tap unchanged. Manual runs of either workflow never publish or update the tap.

A failed tap update fails the job and leaves the published release intact.
To retry just the tap update, download the published notarized ZIP into
`release-assets/` and run `python3 scripts/update_homebrew_cask.py X.Y.Z` with
the deploy key in the environment. The script skips older versions and identical
retries. A rebuilt ZIP for the current version updates its checksum.

---

## 6. Runtime Auto-Update Contract

Packaged builds check GitHub Releases on startup by default. The runtime updater uses the same release contract defined above:

- Eligible release tags are semantic `vX.Y.Z` tags.
- Draft releases are ignored.
- Scheduled nightly builds publish normal GitHub Releases, so the updater primarily tracks normal releases.
- Older pre-releases may still exist in release history, but future scheduled artifacts should not carry the pre-release badge.
- The app only considers a release relevant when it includes the current platform asset:
  - Windows: `spkup-X.Y.Z-windows-x64.zip`
  - macOS ARM64: `spkup-X.Y.Z-macos-arm64.zip` or `spkup-X.Y.Z-macos-arm64-notarized.zip`. Versions up to 0.7.1 know only the first name
- The user is prompted before any download or apply step.
- Source/development runs can detect that an update exists, but automatic apply is only supported in frozen builds.
- The download must match the asset `size` and the `digest` (SHA-256) that the GitHub Releases API reports for it. GitHub computes the digest on upload, so the workflows publish no separate checksum file.

The apply flow is staged because neither platform can safely replace the running app. After the user confirms, spkup downloads the ZIP under the platform update staging folder.

- Windows: validates that the ZIP contains the expected `spkup.exe`, launches a helper PowerShell process, exits, and lets the helper extract and start the new bundle.
- macOS: extracts the ZIP with `ditto` into `.spkup-update-X.Y.Z/` in the folder that holds the installed `spkup.app` (same volume, so the swap is a rename). It checks the bundle id, the version, `codesign --verify --deep --strict`, and that one of the two identities in §7 signed the new app. An installed app that is already on Developer ID accepts only Developer ID. When the signer is neither, spkup warns that the file may not be genuine, offers the release page, and does not download that version again. A helper bash process waits up to 30 s for spkup to quit (otherwise it cancels), then swaps the new and old app in one atomic step (`renamex_np` with `RENAME_SWAP`, called through `osascript -l JavaScript`), so the install path always holds a whole app even if the helper dies. It opens the new app and waits up to 45 s for the start marker `~/Library/Caches/spkup/updates/X.Y.Z/started`, which the new version writes 5 s after launch. With the marker, or with the new app still running, the update stays even if the user quits it right away; otherwise the helper swaps the previous version back. Its log is `~/Library/Caches/spkup/updates/X.Y.Z/apply-update.log`. The folder must be writable by the user; a translocated app (run from the ZIP without moving it) is refused. Files downloaded with `urllib` get no `com.apple.quarantine` attribute, so Gatekeeper does not block the new app.

Current limitations:

- Windows ZIPs are not code-signed.
- The SHA-256 comes from the same GitHub API response as the download URL, so it protects against corruption and partial downloads, not against a compromised GitHub account.
- There is no channel selector yet; scheduled releases are treated as the active release stream by design.

---

## 7. macOS signing and notarization

macOS ties the Accessibility, Input Monitoring and Microphone grants to the app's designated requirement (the rule that says which builds count as the same app). PyInstaller signs ad hoc, which pins one build's `cdhash`, so every new build looks like a different app and the grants stop working. `scripts/sign-macos.sh` signs `spkup.app` again with one of two identities. The updater accepts these two and no other:

| Identity | Requirement | When |
| --- | --- | --- |
| Self-signed "spkup Code Signing" | `certificate leaf = H"6e81321e82914d8e5c2112c1c0891139a6a0052e"` | While the Developer ID secrets do not exist |
| Developer ID, team `PUPM94MU32` | Apple's Developer ID chain and `certificate leaf[subject.OU] = "PUPM94MU32"` | When all five secrets below exist |

Grants survive an update signed with the same identity. They do not survive the change from one identity to the other, so that one update asks for them again.

### Developer ID secrets

`nightly.yml` and `release.yml` sign with Developer ID, turn on the hardened runtime, send the app to Apple, staple the ticket and check the result with Gatekeeper once these five repository secrets exist. The ZIP is then named `spkup-X.Y.Z-macos-arm64-notarized.zip`. With some of them missing, or when Apple refuses the build, the job fails and nothing is published. With none, the log says `No Developer ID secrets` and the build uses the self-signed identity.

```bash
base64 -i DeveloperID.p12 | gh secret set DEVELOPER_ID_P12 -R andremorata/spkup
gh secret set DEVELOPER_ID_P12_PASSWORD -R andremorata/spkup   # asks for the .p12 password
gh secret set NOTARY_KEY -R andremorata/spkup < AuthKey_XXXXXXXXXX.p8
gh secret set NOTARY_KEY_ID -R andremorata/spkup               # asks for the key id, the XXXXXXXXXX above
gh secret set NOTARY_ISSUER_ID -R andremorata/spkup            # asks for the issuer id
```

`DeveloperID.p12` is the "Developer ID Application" certificate with its private key, exported from Keychain Access. The `.p8` file, its key id and the issuer id come from App Store Connect → Users and Access → Integrations → App Store Connect API.

Do not create the secrets before the order below says so, because the next release would use them. Once a notarized release is out, never delete them. Apps on Developer ID refuse the self-signed build that would follow.

### Moving to Developer ID

Version 0.7.1 and earlier refuse any signer other than their own, so users need one self-signed release in between, the bridge. It already knows both identities.

1. Run `release.yml` by hand with no Developer ID secrets, to see the self-signed build work without publishing. Then publish the bridge.
2. Update a 0.7.1 install to the bridge. Change the download button of the site, which looks for the old ZIP name.
3. Create the five secrets.
4. Make a proof build: run `release.yml` by hand (`gh workflow run release.yml -R andremorata/spkup`). It signs and notarizes the Mac ZIP and leaves it as a workflow artifact. It creates no tag and no release.
5. Install the proof build and dictate one sentence. No automated test records from the microphone.
6. Publish the first notarized release.

A release comes from a `vX.Y.Z` tag or the `nightly.yml` schedule. If the schedule runs between steps 3 and 6 and `main` has new commits, it publishes a notarized release early.

0.7.1 skips the `-notarized` name and finds the bridge behind it, as long as the bridge is among the 30 newest releases, the only ones it reads. After that, users of 0.7.1 have to download by hand.

### Hardened runtime

Notarization requires it. `scripts/spkup.entitlements` holds the only two exceptions:

| Entitlement | Why |
| --- | --- |
| `com.apple.security.device.audio-input` | Record the dictation |
| `com.apple.security.automation.apple-events` | Pause and resume Apple Music and Spotify |

The app must not generate machine code, which the hardened runtime punishes by killing it. That is why the bundle leaves out `numba` and `llvmlite`: see `scripts/rthook_numba.py`.

### Saved API keys

The self-signed identity does not stop the Keychain from asking for the login password after an update. Each item in the login keychain also has a partition list. An app signed with Developer ID is on it by team (`teamid:PUPM94MU32`), so later builds of that team match. Any other app is on it by `cdhash`, so the next build does not match. I checked the self-signed case with two builds and a throwaway keychain in `~/Library/Keychains`. The second build could not read the item (`errSecAuthFailed`). The Developer ID case comes from Apple's `securityd` source and still has to be seen in the proof build.

### Self-signed identity

CI reads it from the `MACOS_SIGNING_P12_BASE64` and `MACOS_SIGNING_P12_PASSWORD` repository secrets. Local builds use the identity from your keychain. Without it, a local build gets an ad hoc signature and a warning, and a CI build fails.

It already exists. This is how it was made, with Homebrew `openssl` (OpenSSL 3):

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

Keep `spkup-signing.p12` and its password in a password manager. The updater has the certificate's hash in its code, so a new certificate needs a new bridge release. Anyone holding the file can sign an app that inherits spkup's grants, so never commit it.

Gatekeeper does not trust this certificate. The in-app updater is not affected, because its download carries no quarantine attribute. A first install from the browser needs the user's approval in System Settings → Privacy & Security.
