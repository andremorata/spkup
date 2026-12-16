# spkup — Testing Strategy

> Quality approach for a personal desktop tool: TDD for core logic, repeatable automated checks locally and in CI where practical, and manual verification for UI and hardware integration.

---

## 1. Philosophy

Validation starts locally and is reinforced by CI for checks that are practical to automate outside a live Windows desktop session. The test suite exists for two reasons:

1. **Prevent regressions** — core logic is easy to break silently; tests catch that instantly.
2. **Drive design** — writing tests first for pure logic (parsing, config, state machines) produces cleaner interfaces.

Testing effort is proportional to testability. Pure logic gets automated tests that run locally and in CI. Hardware-dependent or Qt-dependent code still gets manual verification on the target Windows and macOS machines.

---

## 2. Framework and Layout

| Area | Tooling |
| --- | --- |
| Test runner | pytest |
| Mocking | `unittest.mock` (stdlib) |
| Qt event loop in tests | Not used — Qt-dependent code is tested manually |
| Test directory | `tests/` at project root |

Run tests (Qt-dependent code needs the offscreen platform):

```bash
QT_QPA_PLATFORM=offscreen PYTHONPATH=src pytest
```

---

## 3. What Gets Unit Tests

| Module | Test file | What to test |
| --- | --- | --- |
| `sound_cues.py` | `tests/test_sound_cues.py` | Bundled WAVs are mono 16-bit, short and below half scale; Windows uses async `winsound` unless blocking; macOS reuses one NSSound per cue; player errors are logged, not raised |
| `config.py` | `tests/test_config.py` | Load defaults, round-trip save/load, unknown keys ignored, missing file creates defaults |
| `hotkey.py` (parser) | `tests/test_hotkey.py` | Valid combos, single key, modifier ordering, invalid strings raise `ValueError` |
| `recorder.py` | `tests/test_recorder.py` | Stop before start is safe, `recording_finished` emitted, safety timer fires, dtype is float32 |
| `model_manager.py` | `tests/test_model_manager.py` | Cache dir creation, path construction, `is_downloaded` with mock filesystem |
| `clipboard.py` | `tests/test_clipboard.py` | `setText` called with correct string (mock `QApplication.clipboard()`) |
| `platform_support.py` | `tests/test_platform_support.py` | Platform tags, paths, feature capabilities, and artifact names |
| `scripts/run_limited.py` | `tests/test_run_limited.py` | Time, process and memory limits over the whole tree, an orphan that left the process group, a failed measurement, a killed runner, refusal to start twice or low on memory. Uses only fake processes that end by themselves |
| `scripts/sign-macos.sh`, `scripts/package-macos.sh` | `tests/test_macos_release_scripts.py` | With fake Apple tools: no or partial secrets, self-signed and Developer ID signing of every binary, each way notarization can fail, ZIP name with and without a ticket |
| `scripts/rthook_mlx.py`, `rthook_numba.py`, `check_macos_minos.py`, `third_party_licenses.py`, `spkup.entitlements` | `tests/test_packaging_scripts.py` | MLX choice by kernel version and the fallback, with a fake loader; the `numba` stand-in covers what `mlx_whisper` uses; a binary that is too new or a missing license fails; no extra hardened runtime exception |
| frozen entry points | `tests/test_frozen_entrypoints.py` | `__main__.py` and `scripts/smoke_frozen.py` call `freeze_support()` first and run nothing at module level; the smoke refuses to run without the limits or from inside itself. Reads the source, never freezes or runs an app |
| platform-sensitive imports | `tests/test_platform_imports.py` | Config, logging, model manager, autostart, updater, and playback modules import on macOS without Windows-only env/modules |
| `accessibility.py` | `tests/test_accessibility.py` | Platform gating, trust detection via mocked `ApplicationServices`, prompt option passed, settings deep link, pyobjc-missing fallback |
| `autostart.py` | `tests/test_autostart.py` | Enable/disable/query with mocked `winreg` and a fake `SMAppService`; approval opens Login Items; unregister skipped when not registered; macOS source run unavailable |
| `settings_dialog.py` (start on login) | `tests/test_settings_autostart.py` | Switch shows the system state, Save enables/disables only on change, disabled when unavailable |
| `settings_workers.py`, `settings_dialog.py` | `tests/test_settings_workers.py` | A Qt timer fires while simulated network operations remain blocked. Closing releases the dialogs, suppresses late results and prevents overlapping downloads. A source-only subprocess checks bounded shutdown with stuck threads. |
| `playback_mute.py` | `tests/test_playback_mute.py` | Snapshot/restore behavior, already-muted path, backend failure handling, restore retry, re-entry guard; preserve a manual unmute; media pause before mute and resume after unmute; macOS restore to the original output device and skip when it is gone; removed device ends the session, media resumes and the next session mutes the new default; transient CoreAudio errors keep the restore pending; player pause only when running and reporting playback, resume only on the same track |
| `app.py` (playback-mute lifecycle) | `tests/test_app_playback_mute.py` | Begin-recording mute path, delayed-start no-op path, stop/error/cleanup restore behavior with mocked Qt-heavy dependencies |
| `app.py` (tray toggle + trigger guards) | `tests/test_app_trigger_guards.py` | Tray activation reasons, shared start/stop request gating, redundant trigger suppression after cancel/error/finalize, legitimate stop while active |
| `app.py` (manual transcription cancel) | `tests/test_app_transcription_cancel.py` | Hotkey/tray start triggers during the transcribing state route through the single `_cancel_active_transcription` entry point; canceled jobs skip clipboard/history, hide the overlay, disable retry, and arm the suppression window; `_transcribing_active` stays consistent across finished/error/timeout/auto-retry/manual-retry paths |
| `app.py` (recording countdown) | `tests/test_app_recording_countdown.py` | Countdown start/refresh/clear lifecycle, handoff into transcribing, and recording-error cleanup |
| `overlay.py` | `tests/test_overlay.py` | Countdown formatting, low-time urgency flag, clamping, countdown cleanup on hide, bell waveform shape, level smoothing, hover controls and their clicks, caret placement and corner fallback, hotkey symbols, fade-out then hide |
| `app.py` (dictation flow) | `tests/test_app_dictation_flow.py` | Warm-up and key capture on recording start, Esc / × cancel discards audio, paste only when enabled and trusted, POLISHING stage |
| `app.py` (startup) + `__main__.py` | `tests/test_app_startup.py`, `tests/test_main.py` | The macOS menu offers Start, Stop or Cancel based on the current state. A read-aloud notice emitted during `App.__init__` reaches the tray. The frozen macOS app points `SSL_CERT_FILE` at certifi without overriding a user value; unhandled exceptions are logged |
| `transcription_history.py` | `tests/test_transcription_history.py` | Add/list ordering, keep only last 5 entries, delete behavior, Unicode text, duplicate entries remain distinct |
| `post_processing.py` | `tests/test_post_processing.py` | Replacements (case, word boundary, empty), prompt building, request shape against a local fake HTTP server, auth header only for an approved address, redirect refusal, local proxy bypass and remote proxy use, `<think>` stripping, raw-text fallback on HTTP error / timeout / bad JSON / empty reply / missing key / keyring error, key never logged. `keyring` is always mocked |
| `transcriber.py` (text pipeline) | `tests/test_transcriber.py` | Vocabulary reaches `initial_prompt` / `hotwords` (None when empty), worker runs LLM then replacements, LLM skipped when disabled or text empty |
| `keychain.py` | `tests/test_keychain.py` | Each key is read once per process, a write updates the cached value, a failed read is retried, macOS existence checks never read the value, removal markers are verified and ignored as credentials. `tests/conftest.py` stubs `keyring` for every test so the suite never touches the real keychain |
| `settings_dialog.py` (Vocabulary, AI Cleanup and Read Aloud pages) | `tests/test_settings_text_pages.py` | Replacement parsing, vocabulary/replacements saved, provider switch defaults and privacy note, Base URL migration and reuse confirmation, Windows account replacement, no macOS secret reads on open, confirmed removal of legacy and `-v2` accounts across Cancel, microphone changes and restart, retry after unconfirmed removal or a settings file write failure, session-only keys, system voice without deleting the ElevenLabs key, read-aloud shortcut saved and rejected when equal to the push-to-talk shortcut, voice and speed defaults, ElevenLabs voices fetched only when the picker opens (typed key skips the Keychain, no key or an API error shows a message), system voices listed on open, speed options and an off-list value kept, Test voice runs and stops with unsaved choices, Windows keeps the read-aloud defaults |
| `read_aloud.py` | `tests/test_read_aloud.py` | Shortcut string → macOS key code and flags, exact-combo toggle, Esc stop, key repeat ignored, Accessibility selection spoken, missing Accessibility prompts, system-voice fallback without a key or on an ElevenLabs error (key never in the notice), default voice when Luciana (Enhanced) is missing, dialogue frames, cancellation, whole int16 samples, no restart after playback, account language hints, language and stability payloads, selected voice, clamped Flash speed and constant pitch with simulated 440 Hz audio, `say -v … -r …`, `say -v ?` parsed into unique pt_BR voices, ElevenLabs voice list parsed and its failure reported, Cmd+C path restores the clipboard (normal, late copy, Esc after Cmd+C, dictation written before Cmd+C) |

These are the checks that are suitable for repeatable automated execution. They are run locally with `pytest`, and the same class of checks should remain compatible with CI.

---

## 4. What CI Can Cover

CI covers the automated checks above:

- Pure Python unit tests under `tests/`
- Mocked behavior for config, hotkey parsing, recorder lifecycle, platform path management, model path management, clipboard integration, Windows and macOS autostart calls, playback-mute controller and app lifecycle rules, update asset selection, and transcription history rules
- Regression tests for defects that can be reproduced without a live Qt desktop session, real audio devices, or GPU execution
- Windows frozen-bundle packaging validation for critical CUDA/cuDNN DLLs via `python -m spkup.packaging_validation dist\spkup`
- Both ZIPs undergo static checks for shared Qt libraries, QtCore, QtGui, QtWidgets and Shiboken bindings, native extensions, plugins and license texts. Unit tests import faster-whisper and its VAD with the audio hook and no model. They also check that a failed download never signals success and a transcription result reaches the main thread exactly once.
- Offscreen tests check that Save and Cancel clear password fields and release Settings and its controls. They also cover reopening the same macOS draft, menu changes during editing, saving during transcription and quitting during a model download. A real QThread pair with simulated transcription checks that cancelling a dictation and finishing its replacement delivers only the replacement, with runtime warnings treated as errors.
- macOS ARM64 CI packaging validation that asserts the runner and packaged executable are arm64 and that no binary needs a newer macOS than the app declares (`scripts/check_macos_minos.py`). CI never runs the frozen app

For release preparation, these same tests remain the required automated baseline before cutting a version. A release candidate is not ready if `pytest` is failing locally, even if CI is green.

The current local automated baseline includes playback-mute coverage in `tests/test_playback_mute.py` and `tests/test_app_playback_mute.py`. The latest full local suite rerun in this workspace used `.venv\Scripts\python -m pytest tests\ -q` and exited 0.

---

## 5. What Still Requires Manual Validation

These modules involve Qt widget painting, hardware I/O, or CUDA inference — none of which are practical to unit test:

| Module | Manual check |
| --- | --- |
| `overlay.py` | Visual inspection: the recording waveform is a still bell that swells in the middle when you speak and flattens to dots in silence, with no sideways motion; the red dot stays; the countdown appears in amber only in the last 10 s; the pill floats just above the caret in TextEdit, Safari and an Electron app, and falls back to the configured corner elsewhere; on macOS hovering shows × / elapsed time / ✓ with "Cancel Esc" and "Finish dictation ↵ or ⌃⇧Space" tooltips, and clicking them cancels or finishes; Transcribing, then Polishing (long dictations with AI Cleanup on), then Pasted or Copied, auto-hide with a fade; no stale shadow or opaque corners on macOS and Windows |
| Faster dictation (`app.py`, `transcriber.py`) | With Accessibility granted: Esc cancels and Return finishes without reaching the focused app (a chat box does not send). The text pastes into the app that had focus, also after clicking ✓. Without Accessibility the native prompt appears once and the text is only copied. After quitting Ollama's model (`ollama stop <model>`) and idling past the Whisper unload, a 5 s dictation still lands within ~1 s of release. The log shows `Warm-up finished` and `Dictation delivered N s after recording stopped` |
| `sound_cues.py` | Start / stop / done cues are audible on speakers and Bluetooth headphones, the overlay appears without a visible pause after the start cue, and the start cue is not audible in the transcribed text |
| `app.py` (tray) | Tray icon appears as the waveform glyph (on macOS dark on a light menu bar and light on a dark one; red while recording); the packaged app shows the spkup app icon in Finder/Explorer; Windows left-click toggles recording and right-click opens the menu. Either click on macOS opens the menu with Start dictation, Stop dictation or Cancel transcription. **Recent transcriptions** opens the history window; Quit exits |
| `hotkey.py` (listener) | Windows and macOS: hold hotkey emits started once; release emits stopped; no flooding. macOS requires Accessibility/Input Monitoring permission. |
| Mac windows | Open Settings twice and verify a single draft. Copy text from another app, return via Cmd+Tab or the Dock, and try Cmd+A/C/V. Dictate in the other app with Settings open and check focus and delivery. Change microphone and Start on login from the menu, then Save. Open history too and close the windows in either order. Only the last close removes the Dock icon. Cmd+Q quits with Settings open. |
| `accessibility.py` + `app.py` (macOS onboarding) | Without Input Monitoring, startup prompts for the grant and the menu offers to open Input Monitoring settings. Start and Stop dictation still work from the menu. After granting and restarting, the entry/notification are gone and the hotkey fires. On Windows none of this UI appears. |
| `recorder.py` (stream) | Windows and macOS: hold hotkey, speak, release → non-empty array shape printed to stdout. macOS requires Microphone permission. |
| `transcriber.py` | Audio captured → text transcribed correctly in PT and EN, including mixed PT/EN in one recording; Windows validates CUDA path, Apple Silicon validates the MLX path (log shows `engine=mlx`) and that a silent recording yields no text |
| `settings_dialog.py` | Dialog opens; hotkey capture works; save writes to `config.json`. About shows the current version, Check now updates "Available version", the release notes link opens GitHub, and Update is enabled only in packaged builds with a newer release |
| `updater.py` (macOS apply) | On a copy of `spkup.app` outside `/Applications`, signed with the "spkup Code Signing" identity: Update downloads, the app quits and the new version opens from the same path; `~/Library/Caches/spkup/updates/X.Y.Z/apply-update.log` ends with `update applied`; Accessibility and Input Monitoring stay granted. A ZIP with a wrong SHA-256 or an unknown signer is refused and the installed app is untouched. An unknown signer also opens the question about the release page, once per version |
| API key upgrades and removal | Use disposable test credentials and an isolated account. On macOS, test consecutive Developer ID builds with a disposable keychain under `~/Library/Keychains`. Check silent access to legacy and `-v2` entries, re-entry after access denial, and removal after restart even if the original creator owns deletion. Verify each remaining entry in Keychain Access. Check that **Use system voice only** prevents ElevenLabs requests during preview and reading. On Windows, replace the key for another URL, switch back and verify that Settings asks before reuse. |
| Vocabulary / AI Cleanup pages + `post_processing.py` | Dictate "Tempobase", "spkup" and "Diagnet" in three setups: vocabulary only, Ollama with the default local model, and OpenAI. Check the log for post-processing latency. Stop Ollama mid-use: the raw text still lands in the clipboard and a WARNING is logged. The OpenAI key shows up in Keychain Access / Credential Manager under `spkup`, never in `config.json` or the log. Packaged builds on both platforms read the stored key |
| `read_aloud.py` (macOS) | Open the voice picker with keyboard navigation. Verify Portuguese matches appear first and unknown languages are not guessed. Switch to English and compare preview and selection at 1× and 1.2×. Save and reopen to check language, voice and stability. In system-only mode the cloud controls must be disabled. Return to Portuguese. Check that `O #306 entrou em 91e37aed` reads the number without “hashtag” and preserves the hash. Compare tempo and pitch in both preview and selection at 0.7×, 1× and 1.2×. Check that logs show Flash v2.5 at 0.7× and 1.2× and v4 Turbo at 1×. Interrupt the stream after playback begins and verify it never repeats through the system voice. Select text in TextEdit (Accessibility path) and in Chrome or VS Code (Cmd+C path), press `ctrl+shift+r`: reading starts, and the clipboard holds what it held before. Press the shortcut again, then Esc, mid-sentence: audio stops at once. Without an ElevenLabs key, Luciana (Enhanced) reads; with a key, Fernanda reads and the log shows `first ElevenLabs audio after`; with Wi-Fi off and a key, Luciana reads and a notification explains why. Without Accessibility, the native prompt and a notification appear. Packaged build reads the stored key. Settings → Read Aloud: opening Settings asks for no Keychain password; opening the ElevenLabs voice list loads the account voices (a wrong key shows the HTTP error); the system voice list shows the installed pt_BR voices; pick a voice and 1.2×, press Test voice: it reads faster with that voice and the button turns into Stop; after Save the shortcut reads with the same choices |
| `autostart.py` (start on login) | Packaged app: turn on Start on login in Settings → the tray item is checked, and spkup is in the Run key (Windows) or System Settings → General → Login Items (macOS); log out and in, spkup starts. Turn it off in Login Items → the tray item and Settings show it off. On a macOS source run the switch is disabled and the tray item is absent |
| `playback_mute.py` + recording flow | On Windows, enabling **Mute playback while recording** mutes only during active capture, restores the exact prior mute state on stop, restores after recording error or app quit, and behaves the same for hold-to-record and quick-tap toggle flows. On macOS (packaged app, so the Automation prompt names spkup): with Apple Music playing, dictate → Music pauses, then the output mutes; stop → the output unmutes and Music resumes the same track before the text appears. Same with Spotify, and with both playing at once. Pause Music yourself before dictating → it stays paused. Skip to another track while recording → it is not resumed. Change the output (plug headphones) mid-recording → the speakers are unmuted at the end and the headphones are never touched. Unplug a USB or Bluetooth output mid-recording → Music resumes at the end on the new output, which is never muted; the next dictation pauses Music and mutes the new output again. Cancel with Esc, hit the time limit, quit mid-recording, and deny the Automation prompt → the output is always unmuted, and with the prompt denied Music keeps playing while muted. A YouTube video in Chrome or Safari is muted, not paused. |
| `transcription_history_window.py` | Window shows newest-first session entries; copy/delete act on the selected entry; close/reopen preserves session history while the app stays running |
| `app.py` (trigger suppression) | On Windows, rapid repeated tray clicks or hotkey retriggers within 1 second after stop/cancel/error/finalize do not start extra recording/transcription work, and a legitimate stop while recording is active is never blocked |
| `app.py` (manual transcription cancel) | During the transcribing state, pressing the hotkey, choosing Cancel transcription on macOS or left-clicking the Windows tray icon cancels the in-progress transcription; the overlay hides, nothing is copied to the clipboard or added to history, and a new recording can be started after the 1-second suppression window. Outside the transcribing state the gesture behaves as before. |

---

### Frozen app smoke test

`scripts/smoke_frozen.py` checks that the bundled libraries work under the hardened runtime:
Python callbacks from C and Objective-C, audio output, AppleScript, HTTPS, VAD and one short
transcription. It opens no window, records nothing and reads no key. `spkup-macos.spec` builds it
as `spkup-smoke.app`, with another bundle id and the same contents as `spkup.app`.

Rules, after a frozen test app froze the maintainer's 128 GB Mac twice on 2026-12-14:

1. Never swap the entry point of a frozen app for a script that does not call
   `multiprocessing.freeze_support()` first.
2. Run a frozen app only through `scripts/run_limited.py`.
3. The timeout of your tool does not end the process.
4. If the machine freezes or restarts during a test, that test is the suspect until proven
   otherwise. Do not repeat it without the maintainer's approval.

What happened: `mlx_whisper.transcribe()` loads the model and then creates a `tqdm` progress bar.
`tqdm` creates a `multiprocessing.RLock`, and Python starts a helper for it by running
`sys.executable -c "from multiprocessing.resource_tracker import main;main(N)"`. In a frozen app
`sys.executable` is the app. `freeze_support()` recognizes those arguments, runs the helper and
exits. The old test script did not call it, so each copy ran the whole test again, loaded another
model and started one more copy. Each copy also waited for the next one before exiting, so none
of them freed its memory.

`run_limited.py` stops the whole tree past 180 s, 8 processes or 12 GB in total, and when the
Mac has less than 20% of its memory free. It refuses to start below 40% free, next to another run,
with processes left from an earlier one, or on an app in `/Applications`.

```bash
SPKUP_SMOKE_BUILD=1 python -m PyInstaller --noconfirm spkup-macos.spec   # after scripts/freeze-macos.sh
python scripts/run_limited.py -- \
  dist/spkup-smoke.app/Contents/MacOS/spkup-smoke AUDIO_16KHZ_MONO.wav MLX_MODEL_DIR
```

To test the hardened runtime without a Developer ID, sign every binary of `spkup-smoke.app` and then
the app with `codesign --force --sign - --options runtime`. Give the app the entitlements of
`scripts/spkup.entitlements` plus `com.apple.security.cs.disable-library-validation`, in a copy of the
file. The hardened runtime only loads libraries of the app's own team, and an ad hoc signature has
none. The published app must not have that exception.

Results on 2026-12-14 (M5 Max, macOS 27.2.1, whisper-tiny). In the first run macOS killed the app while
`mlx_whisper` imported `numba`, so the app no longer carries it. The second run passed every check,
transcription included, with 2 processes and 0.76 GB at most. The second process was the
`resource_tracker` helper, which ended by itself. Still unproven: the microphone, and the check that all
libraries belong to one team, which needs a Developer ID build.

---

## 6. TDD Rules

These apply to every module in the "unit tests" table above:

1. Write the failing test **before** or **alongside** the implementation — never after the phase, spec, or task is declared done.
2. A task is not complete until its tests exist and pass.
3. Bug fixes must include a regression test at the unit level where practical.

---

## 7. Mocking Conventions

- Use `unittest.mock.patch` for filesystem operations (`pathlib.Path.open`, `os.replace`)
- Use `unittest.mock.MagicMock` for `sounddevice.InputStream` and `winreg` calls
- Do **not** instantiate `QApplication` in unit tests — mock `QApplication.clipboard()` at the call site

---

## 8. Definition of Done

A change is done when:

- All unit tests in scope pass (`pytest` exits 0) locally and in CI
- The manual checks relevant to the change (§5) have been performed
- Docs that own the changed concern are updated (see `AGENTS.md` § Keep docs in sync)
- `CHANGELOG.md` has an entry if the change is user-visible

For release-related work specifically, the minimum local release-validation baseline is:

- `pytest`
- Windows: `python -m spkup.packaging_validation dist\spkup` after building a frozen bundle
- macOS: `scripts/freeze-macos.sh` must pass (arm64 and minimum macOS of every binary)
- Manual Windows smoke check of the runnable app build under the current source version
- Manual macOS ARM64 smoke check of the source run and packaged `.app`, including permissions
- Verification that the source version in `src/spkup/__init__.py` matches the intended Git tag `vX.Y.Z`
