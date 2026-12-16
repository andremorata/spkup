# spkup — Architecture

> Source of truth for component responsibilities, module boundaries, and the signal flow that connects them.

---

## 1. Overview

spkup is a single-process desktop application for Windows 11 x64 and Apple Silicon macOS. There is no server, no database, and no web frontend. Core transcription runs locally on the user's machine. The runtime network paths are the optional startup update check against GitHub Releases and the optional LLM post-processing call (off by default; a local server such as Ollama, or OpenAI).

- **Runtime:** Python 3.12, single process
- **GUI framework:** PySide6 — tray icon, overlay widget, settings dialog, clipboard
- **Inference:** runs on a QThread worker. Windows uses faster-whisper (CTranslate2) on CUDA. Apple Silicon uses mlx-whisper on the GPU, with faster-whisper's Silero VAD trimming silence first (`platform_support.uses_mlx_engine`)
- **GPU runtime packaging:** Windows release bundles include NVIDIA CUDA/cuDNN wheel DLLs and fail packaging validation if critical DLLs are missing
- **Audio:** sounddevice (PortAudio) — 16 kHz mono float32, stays in memory as numpy arrays
- **Hotkey:** pynput — background thread, marshalled to Qt main thread via QMetaObject. On macOS the global hotkey requires the **Input Monitoring** TCC grant (Privacy & Security → Privacy → Input Monitoring); `accessibility.py` detects the missing grant and guides the user, while **Start dictation** in the menu stays available without Input Monitoring
- **Persistence:** platform paths from `platform_support.py`
  - Windows: `%APPDATA%/spkup/config.json`, `%LOCALAPPDATA%/spkup/models`, `%LOCALAPPDATA%/spkup/updates`
  - macOS: `~/Library/Application Support/spkup/config.json`, `~/Library/Caches/spkup/models` (MLX weights under `mlx-<size>/`), `~/Library/Caches/spkup/updates`
- **Logging:** Windows writes `%LOCALAPPDATA%/spkup/spkup.log`; macOS writes `~/Library/Logs/spkup/spkup.log`

---

## 2. Component Diagram

```mermaid
flowchart TD
    User([User]) -- holds/releases hotkey --> HK[HotkeyListener\npynput thread]
    HK -- recording_started\nrecording_stopped --> App[App\nQt main thread]
  User -- tray click or menu command --> TI[System Tray\nQSystemTrayIcon]
  TI -- toggle dictation --> App
    App -- start / stop --> REC[AudioRecorder\nsounddevice]
    REC -- recording_finished\nnp.ndarray --> App
    App -- transcribe --> TR[Transcriber\nQObject facade]
    TR -- runs on --> TW[_TranscriptionWorker\nQThread]
    TW -- faster-whisper\nplatform device --> ML[(Model\nplatform cache)]
    TW -- optional\nchat/completions --> LLM[(LLM server\nOllama / OpenAI)]
    TW -- transcription_finished --> TR
    TR --> App
    App -- add/list/delete --> RH[TranscriptionHistory\nsession memory]
    App -- set_entries/show --> HW[TranscriptionHistoryWindow\nnon-modal QDialog]
    App -- mute / restore --> PM[PlaybackMuteController\nrecording session state]
    PM -- get_mute / set_mute --> PB[Windows/MacPlaybackMuteBackend\nctypes Core Audio]
    PM -- pause / resume --> MP[MacMediaPauser\nApple Events to Music, Spotify\nmacOS only]
    App -- setText --> CB[Clipboard\nQApplication]
    HW -- copy selected --> CB
    App -- show_state --> OV[OverlayWidget\nframeless QWidget]
    App -- showMessage / setIcon --> TI
    App -- load / save --> CFG[AppConfig\nconfig.json]
    App -- startup check --> UC[UpdateCheckWorker\nGitHub Releases]
    UC -- UpdateInfo --> App
    App -- confirm/download/apply --> UP[Updater\nstaged helper process]
    UP -- download ZIP --> GH[GitHub Releases\nplatform ZIP asset]
```

---

## 3. Module Responsibilities

| Module | Class / Function | Responsibility |
| --- | --- | --- |
| `config.py` | `AppConfig` | Settings dataclass; JSON load/save with atomic write |
| `platform_support.py` | functions | Platform tags, path selection, platform-specific defaults, and feature capability gates |
| `hotkey.py` | `HotkeyListener` | pynput keyboard listener; emits `recording_started` / `recording_stopped` on Qt main thread. On macOS with Accessibility granted, the same listener installs a `darwin_intercept` hook: while `dictating`, Esc and Return emit `cancel_requested` / `finish_requested` and are swallowed so the focused app never sees them. If macOS disables that active tap (`kCGEventTapDisabledByTimeout` / `ByUserInput`), the hook re-enables it. No second listener |
| `recorder.py` | `AudioRecorder` | sounddevice stream; accumulates float32 chunks; exposes the live input loudness via `level()` (0..1, dB-mapped by `rms_to_level`); emits `recording_finished(np.ndarray)` |
| `transcriber.py` | `Transcriber` | Owns the worker and guards against concurrent requests. Cancellation disconnects result and progress signals once and uses `QThread.finished` to clean up the discarded worker. Emits `transcription_finished(str)` and `post_processing_failed(str)` |
| `transcriber.py` | `_TranscriptionWorker` | QThread worker; lazy model load; faster-whisper inference, or VAD + mlx-whisper on Apple Silicon; passes the vocabulary as `initial_prompt` (and `hotwords` on faster-whisper); then runs LLM post-processing (if enabled and the text has 15 words or more, announced by `post_processing_started`) and the replacements on the same thread; emits result or error. `warm_up(config)` loads Whisper, the VAD and the local LLM from a plain thread when recording starts |
| `post_processing.py` | `post_process`, `apply_replacements` | OpenAI-compatible `POST {base_url}/chat/completions` via `urllib` (20 s timeout); returns the raw text on failure. Looks up the key for the normalized Base URL and rejects redirects. Whole-word, case-insensitive replacements |
| `model_manager.py` | `ModelManager` | Cache dir management; `is_downloaded`; `repo_id` picks the CTranslate2 or MLX repo for the platform engine; `_ModelDownloadWorker` downloads public Hugging Face models anonymously. Package initialization disables Hub telemetry and implicit tokens before any Hub import |
| `overlay.py` | `OverlayWidget` | Frameless always-on-top pill, placed just above the text caret (`place_near`) or in the configured corner. RECORDING draws a still bell-shaped waveform from the recorder's live level next to the red dot, and swaps the dot for a countdown in the last 10 s. On macOS, hovering it (cursor polled on the 16 ms tick) shows cancel / elapsed time / finish with shortcut tooltips, and an AppKit nonactivating panel accepts clicks only while recording. Windows stays click-through. TRANSCRIBING / POLISHING name the current stage; DONE ("Copied") / PASTED / ERROR show a glyph and label. Width morphs between states; the overlay fades in and out |
| `read_aloud.py` | `ReadAloud`, `_SpeechWorker` | macOS-only. An `NSEvent` global key-down monitor (main thread) toggles reading on `read_aloud_hotkey` and stops on Esc. Gets the selection from the Accessibility API (`kAXSelectedTextAttribute`), or posts Cmd+C, polls `NSPasteboard.changeCount` on a `QTimer` and restores the previous clipboard in the same tick it sees the copy, so a later write (a dictation) is never overwritten. A copy that lands up to 2 s after the 0.5 s timeout, or after Esc, is still undone. `_SpeechWorker` applies `normalize_pt_br` only for Portuguese and streams ElevenLabs PCM (`read_aloud_elevenlabs_voice_id`, `eleven_v4_turbo` at 1× or `eleven_flash_v2_5` otherwise, selected language, 24 kHz mono) into a `sounddevice.RawOutputStream`; in system-only mode, without a readable key, or when the request fails before audio starts, it runs `say -v <read_aloud_system_voice> [-r <175 × speed>]`. Prefers the `elevenlabs-api-key-v2` account in the macOS Keychain. `list_system_voices` parses `say -v ?` for pt_BR voices; `VoiceListWorker` fetches `GET /v1/voices` for Settings |
| `dialogue_socket.py` | `DialogueSocket` | macOS Foundation WebSocket. An ephemeral session rejects redirects. The first frame registers one voice and authenticates. Only the next frame contains the selection. Each send and receive has a 10 s timeout. |
| `speech_text.py` | `normalize_pt_br` | Pure function. Rewrites pt-BR money (`R$ 27,80`), dates, `15h28`, versions (`v1.03`), decimals, percentages, ordinals and `#261` the way a person reads them, before the ElevenLabs request. Integers and acronyms stay as written; ElevenLabs `apply_text_normalization` is not used because it reads `#261` as "hashtag" |
| `clipboard.py` | `copy_to_clipboard`, `paste_clipboard` | `QApplication.clipboard().setText()` — Unicode-safe; `paste_clipboard` posts Cmd+V through pynput's `Controller` |
| `app.py` | `App` | `QApplication` + `QSystemTrayIcon`; instantiates all components; wires all signals; owns the tray recording toggle, trigger suppression, and the single `_cancel_active_transcription` entry point that discards an in-progress transcription (used today by the hotkey/tray start-trigger routing during the transcribing state, and reserved for a future overlay cancel button) |
| `settings_dialog.py` | `SettingsDialog` | Sidebar with pages of grouped rows: General (hotkey, microphone, playback mute, overlay position, start on login, updates), Transcription (model, device, compute type, idle unload), Vocabulary (vocabulary, replacements), AI Cleanup (LLM post-processing, OpenAI key written to `keyring`), on macOS Read Aloud (shortcut, ElevenLabs key written to `keyring`, ElevenLabs voice, system voice and speed, each list loaded only when its picker opens, and a Test voice button that runs a `_SpeechWorker`), and About (versions, release notes link, Check now / Update, which it asks `App` for through signals); applies changes on save |
| `settings_workers.py` | `SettingsWorkers` | Keeps pending Settings workers alive across dialog openings. Blocks a second model download until the first worker finishes. |
| `transcription_history.py` | `TranscriptionHistory` | Session-scoped in-memory store of the last 5 completed transcriptions |
| `transcription_history.py` | `TranscriptionHistoryEntry` | Immutable history item with stable session-local id and text |
| `transcription_history_window.py` | `TranscriptionHistoryWindow` | Non-modal recent-history window; previews entries and emits copy/delete requests |
| `playback_mute.py` | `PlaybackMuteController` | Snapshots the output mute state, applies mute only when needed, and restores only if the endpoint still has the state spkup applied; abrupt termination can still leave output muted |
| `playback_mute.py` | `WindowsPlaybackMuteBackend` | Windows-only Core Audio mute backend for the default playback endpoint via `ctypes` |
| `playback_mute.py` | `MacPlaybackMuteBackend` | macOS CoreAudio mute via `ctypes` on the default output device read at the start of each session; restore writes to that same device even if the default changed, and does not restore if it no longer reports the mute state applied by spkup. A removed device (`kAudioHardwareBadObjectError`) ends the session with nothing to restore, so paused media resumes; any other CoreAudio error keeps the restore pending |
| `playback_mute.py` | `MacMediaPauser` | macOS: through `NSAppleScript`, pauses Apple Music or Spotify only when the running app reports a playing track, saves its track id, and resumes only if still paused on that track. Browser audio is muted only; playback continues and may advance to another tab |
| `accessibility.py` | functions | macOS-only Input Monitoring and Accessibility trust detection, native grant prompt, and System Settings deep links; treats other platforms as already trusted and no-ops |
| `autostart.py` | functions | Start on login: HKCU Run key on Windows, `SMAppService.mainAppService` on macOS (packaged `.app` only). State is read from the system, never stored in `AppConfig`; the tray item rereads it each time the menu opens |
| `update_checker.py` | `UpdateCheckWorker`, `select_available_update` | Non-blocking GitHub Releases lookup; semantic version comparison; platform ZIP asset selection, including the `-notarized` macOS name |
| `keychain.py` | `has_secret`, `get_secret`, `save_api_secret`, `remove_api_secret` | API keys in the OS keychain via `keyring` and the macOS Security framework. All macOS operations disable interaction. Existence checks query only attributes. The first successful read is cached until deletion, replacement or exit |
| `updater.py` | `UpdateDownloadWorker`, `launch_staged_update` | Downloads confirmed release ZIPs and checks size and SHA-256; stages them (macOS: extracts the new `spkup.app` next to the installed one and checks the signer against the identities allowed by the installed version); launches the helper that swaps and restarts. Frozen builds only |
| `sound_cues.py` | `play_cue` | Plays the bundled `resources/sounds/*.wav` cues asynchronously via NSSound (macOS) or winsound (Windows); never opens a PortAudio stream. `scripts/make_sounds.py` regenerates the WAVs |
| `logging_setup.py` | `configure_logging` | Rotating file handler + stderr handler |
| `packaging_validation.py` | functions / CLI | Checks Windows GPU runtime DLLs and verifies shared Qt libraries, plugins and notices in both ZIPs |
| `__main__.py` | `main` | Entry point: repair missing standard streams in windowed builds, add bundled NVIDIA DLL directories to the Windows loader path, configure logging, create `App`, call `run()` |

---

## 4. Signal Flow

```
Hotkey held
  → HotkeyListener.recording_started
    → App-level trigger suppression check
    → if AppConfig.mute_playback_while_recording: play start cue, then PlaybackMuteController.mute_for_recording()
    → Transcriber.warm_up()                 # plain thread: Whisper + VAD + local LLM
    → frontmost_app() / focused_text_rect()  # macOS AX: where the text will go
    → OverlayWidget.place_near(caret)        # corner when the app exposes no caret
    → AudioRecorder.start()
    → OverlayWidget.show_state(RECORDING)
    → App updates OverlayWidget with the remaining recording time until the safety cutoff

Hotkey released
  → HotkeyListener.recording_stopped
    → App-level trigger suppression check (stop requests are always allowed while active)
    → AudioRecorder.stop() → recording_finished(audio)   # also emitted at the safety cutoff
      → App._on_recording_finished: PlaybackMuteController.restore() (unmute, then resume paused media)
      → OverlayWidget.show_state(TRANSCRIBING) → Transcriber.transcribe(audio)

Esc (macOS, Accessibility) or overlay ×
  → HotkeyListener.cancel_requested / OverlayWidget.cancel_requested
    → AudioRecorder.stop(discard=True)     # nothing is transcribed
    → OverlayWidget.show_state(HIDDEN)

Return (macOS, Accessibility) or overlay ✓
  → HotkeyListener.finish_requested / OverlayWidget.finish_requested
    → same path as "Hotkey released"

Windows tray left-click or macOS menu action
  → QSystemTrayIcon.activated(Trigger) on Windows or QAction.triggered on macOS
    → App toggles recording through the same start / stop request helpers used by the hotkey

Recording stop / cancel / error / transcription finalize
  → App arms a 1.0 s start-trigger suppression window
    → redundant hotkey or tray start requests inside that window are ignored

AudioRecorder.recording_finished(audio: np.ndarray)
  → Transcriber.transcribe(audio)
    → _TranscriptionWorker (QThread), with the current AppConfig:
      Whisper (+ vocabulary prompt)
      → post_process() if post_processing_enabled and the text has ≥ 15 words (raw text on failure)
        → post_processing_started → OverlayWidget.show_state(POLISHING)
      → apply_replacements()
      → result_ready(text)

Transcriber.transcription_finished(text: str)
  → copy_to_clipboard(text)
  → if auto_paste (macOS, Accessibility): reactivate the target app if a click made spkup active,
    wait up to 1 s for Ctrl / Shift / Option to be released, then paste_clipboard()
    (PASTED; DONE when the keys stay held or the paste fails)
  → TranscriptionHistory.add(text)
  → TranscriptionHistoryWindow.set_entries(current list)
  → OverlayWidget.show_state(PASTED or DONE)  # auto-hides
  → QSystemTrayIcon.showMessage(preview)

Transcriber.post_processing_failed(reason: str)  # LLM call failed; raw text still follows
  → QSystemTrayIcon.showMessage(reason)

Transcriber.transcription_error(msg: str)  # or AudioRecorder.recording_error
  → OverlayWidget.show_state(HIDDEN)
  → QSystemTrayIcon.showMessage(error msg)

AudioRecorder.recording_error(msg: str) or app shutdown during active capture
  → PlaybackMuteController.restore()

Tray action "Recent transcriptions"
  → App._show_transcription_history()
    → TranscriptionHistory.list_entries()
    → TranscriptionHistoryWindow.set_entries(entries)
    → App._show_window(history)

History window delete
  → delete_requested(entry_id)
    → TranscriptionHistory.delete(entry_id)
    → TranscriptionHistoryWindow.set_entries(updated list)

History window copy
  → QApplication.clipboard().setText(entry.text)
  → copy_requested(text)                   # logging/telemetry hook in App

Startup update check
  → if AppConfig.check_updates_on_startup
    → UpdateCheckWorker queries GitHub Releases on a QThread
    → if newer eligible release with matching platform ZIP exists
      → App stores it for Settings → About (Check now runs the same worker)
      → macOS shows a Notification Center notice
      → frozen build asks the user before download/apply (Update on About asks too)
      → UpdateDownloadWorker downloads the ZIP to platform update staging, checks size and SHA-256
      → Windows: validates the archive; launches a helper PowerShell process
        → App quits; helper extracts the new bundle and starts updated spkup.exe
      → macOS: extracts into `.spkup-update-X.Y.Z/` beside the installed app; checks bundle id,
        version, `codesign --verify`, and that one of the two known identities signed it; an unknown
        signer is refused once and the user gets the download page instead
        → App quits; helper bash process swaps old and new app atomically (renamex_np RENAME_SWAP),
          opens it, and swaps back if the new version writes no start marker within 45 s
```

---

## 5. Threading Model

| Thread | What runs there | Communication |
| --- | --- | --- |
| Qt main thread | `App`, `OverlayWidget` (polls `AudioRecorder.level()` on a 16 ms timer while visible), all signal slots | — |
| PortAudio callback thread | `AudioRecorder._audio_callback`: appends chunks and writes the latest level float | Plain attribute writes only; the main thread reads them. No Qt calls |
| pynput listener thread | `HotkeyListener._on_press` / `_on_release`, and `_intercept_dictation_keys` on macOS | `QMetaObject.invokeMethod` with `QueuedConnection` → main thread |
| Warm-up thread (`threading.Thread`, daemon) | `transcriber.warm_up`: Whisper load (plus a 1 s dummy MLX pass), Silero VAD, a 1-token request to the local LLM | No signals; it only fills module caches. `_model_load_lock` serializes it with model loads and MLX inference in the worker |
| `_TranscriptionWorker` (QThread) | Whisper inference, then the optional LLM HTTP call, `keyring` read and replacements | `Signal` → main thread |
| `_SpeechWorker` (QThread) | ElevenLabs streaming request and PCM playback, or the `say` subprocess | `Signal` (`notice`) → main thread; stopped through a `threading.Event`, cancelling the WebSocket and terminating `say` |
| `_ModelDownloadWorker` (QThread) | HuggingFace model download | `Signal` → main thread |
| `UpdateCheckWorker` (QThread) | GitHub Releases metadata request | `Signal` → main thread |
| `UpdateDownloadWorker` (QThread) | Confirmed release ZIP download | `Signal` → main thread |
| updater helper process | Wait for the frozen app to exit; Windows extracts the ZIP and starts the new exe, macOS swaps `spkup.app` and rolls back if it does not start | Separate PowerShell (Windows) or bash (macOS) process |

**Rule:** No `QWidget` or `QApplication` method is ever called from a non-Qt thread.

On macOS, Settings and Recent transcriptions are non-modal Qt windows. Opening either
sets the AppKit activation policy to Regular. Closing the last restores Accessory,
even during dictation. The overlay never changes this policy. A shared Edit menu
targets the focused field. Settings keeps a single draft until Save or Cancel.
Saving updates the existing transcriber so a running job keeps its signals and
watchdog. The next transcription reads the new model settings.

Settings disconnects UI callbacks on close and hands running voice and model download
workers to a process-wide owner. Its queued `QThread.finished` slot releases them on
the Qt thread. Voice preview sets its stop flag immediately. Cancelling the session
interrupts pending WebSocket operations. Foundation callbacks put results on a queue
for the speech worker. Calling `terminate()` on a cancelled model download can block,
so it runs on a daemon thread. The voice list ignores interrupted results.

After `aboutToQuit` cleanup and the return of `QApplication.exec()`, pending Settings
and update workers share a 500 ms shutdown deadline. If one is still running, the app logs a
warning and calls `os._exit` with Qt's exit code. This fallback skips Python finalizers
to avoid destroying a running `QThread` during interpreter teardown.

---

## 6. Configuration

`AppConfig` fields and defaults:

| Field | Default | Notes |
| --- | --- | --- |
| `hotkey` | `"ctrl+shift+space"` | Parsed by `parse_hotkey()` in `hotkey.py` |
| `model_size` | Windows: `"large-v3"`; Apple Silicon: `"large-v3-turbo"` | `tiny` … `large-v3`, `large-v3-turbo` |
| `device` | Windows: `"cuda"`; macOS: `"cpu"` | `"cuda"` or `"cpu"`; ignored on Apple Silicon (MLX always uses the GPU), and hidden in Settings there along with `compute_type` |
| `compute_type` | `"int8"` | `"float16"`, `"int8"`, or `"float32"` |
| `overlay_position` | `"bottom-center"` | `"bottom-center"`, `"bottom-right"`, `"bottom-left"`, `"top-center"`, `"top-right"`, `"top-left"` |
| `max_recording_seconds` | `120` | Safety cutoff for `AudioRecorder`; also drives the live recording countdown shown in the overlay |
| `mute_playback_while_recording` | `False` | Windows: mute the default endpoint. macOS: pause Apple Music/Spotify if playing, then mute the default output |
| `check_updates_on_startup` | `True` | When enabled, startup checks GitHub Releases for a newer platform ZIP; frozen builds can install it after confirmation. Settings → About can always check on demand |
| `vocabulary` | `[]` | Terms joined into Whisper's `initial_prompt` (both engines) and `hotwords` (faster-whisper), capped at 300 characters on whole terms so the 448-token window keeps room for the text. Empty → `None`, same as before. Also listed in the LLM prompt |
| `replacements` | `{}` | `from → to` rules, case-insensitive, whole words; applied last |
| `post_processing_enabled` | `False` | Runs the LLM step after transcription |
| `post_processing_provider` | `"local"` | `"local"` (no auth header) or `"openai"` (`Authorization: Bearer` from `keyring`) |
| `post_processing_base_url` | `"http://localhost:11434/v1"` | OpenAI-compatible base URL; Settings switches it to `https://api.openai.com/v1` for OpenAI |
| `post_processing_approved_url` | `""` | Base URL authorized to use the legacy OpenAI credential. Migration binds a pre-existing OpenAI configuration to its already saved URL |
| `post_processing_key_url` | `""` | Base URL associated with the current OpenAI-compatible credential. The credential also carries the binding to protect workers that still have an earlier configuration |
| `post_processing_model` | `"gemma4:e4b"` | Model name sent to the server; OpenAI has no default |
| `post_processing_instructions` | `""` | Free-form instructions appended to the system prompt |
| `auto_paste` | `True` | macOS: paste the dictation into the focused app with Cmd+V. Needs Accessibility; without it the text is only copied. Ignored on Windows |
| `post_processing_reasoning_effort` | `"none"` | Sent as `reasoning_effort` (`none`, `low`, `medium`, `high`). `""` sends nothing (model default). Settings defaults OpenAI to `""` because non-reasoning models reject the field |
| `read_aloud_hotkey` | `"ctrl+shift+r"` | macOS only. Reads the selected text aloud; press again or Esc to stop. A change takes effect after a restart |
| `read_aloud_elevenlabs_voice_id` | `"KHmfNHtEjHhLK9eER20w"` | macOS only. ElevenLabs voice (Fernanda). Applies from the next reading |
| `read_aloud_elevenlabs_voice_name` | `"Fernanda"` | macOS only. Label Settings shows before the voice list is fetched |
| `read_aloud_language` | `"pt"` | macOS only. ElevenLabs language code for selection and preview. Supports pt, en, es, fr, it and de. Unknown values fall back to pt |
| `read_aloud_stability` | `None` | macOS only. Omit stability by default. Expressive, Balanced and Steady send 0, 0.5 and 1 respectively. Ignore invalid values outside 0–1 |
| `read_aloud_system_voice` | `"Luciana (Enhanced)"` | macOS only. `say -v` voice; a missing voice falls back to the default voice |
| `read_aloud_use_system_voice` | `False` | macOS only. When enabled, readings and voice previews use macOS without accessing the ElevenLabs key |
| `read_aloud_speed` | `1.0` | macOS only. Clamped to 0.7–1.2. At speeds other than 1×, send `voice_settings.speed` to Flash. Always play PCM at 24 kHz. Pass `say` `-r` 175 × speed except at 1.0 |
| `retired_key_accounts` | `[]` | Legacy and `-v2` macOS accounts disabled by a confirmed removal. A verified replacement reactivates only the `-v2` account |
| `pending_key_deletions` | `[]` | Disabled macOS accounts whose removal is unconfirmed. Settings offers another attempt while an item exists. A successful deletion or verified marker clears the pending state |

API keys live in the macOS Keychain or Windows Credential Manager. The OpenAI-compatible key is bound to the normalized scheme, host, port and path. Migration approves only a previously configured OpenAI-compatible address, recording an empty approval for Local. Settings shows the old and new addresses before reusing a key. AI Cleanup skips proxies for localhost, loopback and unspecified addresses, including warm-up requests. Remote requests keep the configured proxy. Neither path follows redirects.

On macOS, new entries use the fixed accounts `openai-api-key-v2` and `elevenlabs-api-key-v2`, under service `spkup`. Reads prefer the new account and fall back to the legacy account when it is eligible. The OpenAI-compatible legacy key is eligible only at its approved URL. Every operation disables Keychain interaction. If neither account is readable, the app falls back to raw text or the system voice and asks for the key again once per session. After writing to the new account, the app reads it back. If it cannot verify the write, the just-entered key is available for the current session.

Confirmed removal disables both macOS accounts immediately in the running configuration and on disk, even if the user cancels Settings or changes microphones afterward. For each entry macOS refuses to delete, spkup attempts to overwrite the value with `spkup:removed` and checks the result by reading it back without interaction. This marker is never used as a credential. Settings names each remaining entry for manual removal in Keychain Access and warns that the key might remain if verification failed. Only a verified new key reactivates the `-v2` account across restarts.

Save and Cancel clear the password fields. The dialog and its model download progress window can be released while cancelled requests finish in the background.

Windows keeps the existing credential account. Saving a new or reused key replaces its value with the key and Base URL together and clears the legacy approval. Versions through 0.8.0 expect only the key, so users who downgrade after this change must enter it again.

The recorder releases its chunks once it hands off the combined audio array. The transcriber releases its retry copy after success or cancellation and retains it after a failed transcription for **Retry last transcription**.

---

## 7. Architectural Decisions

| Date | Decision | Rationale |
| --- | --- | --- |
| 2026-04-01 | Audio stays as numpy arrays, never written to disk | Simplicity; faster-whisper accepts arrays directly |
| 2026-12-14 | Use shared PySide6 Essentials and omit PyAV in both ZIPs | Qt Core, Gui and Widgets cover the UI. The array path bypasses file decoding. A runtime hook satisfies the unconditional import in faster-whisper, including when macOS imports its VAD. Worker success signals are distinct from QThread.finished, which also fires on failure. |
| 2026-04-01 | `language=None` for auto-detect | Best PT+EN code-switching support |
| 2026-04-01 | Lazy model load on first transcription | Avoid consuming VRAM at startup |
| 2026-04-01 | pynput over `keyboard` lib | Distinct press/release callbacks; no admin required |
| 2026-04-01 | QThread for transcription | Never block the UI thread during inference |
| 2026-04-01 | Atomic config write (temp file → rename) | Prevent corrupt config on crash during save |
| 2026-05-20 | Confirm-before-apply startup updates | Use the existing GitHub Releases ZIP channel without silent downloads or silent installs |
| 2026-11-24 | mlx-whisper on Apple Silicon, large-v3-turbo default there | Measured on an M5 Max: 0.27 s vs 14.1 s (faster-whisper CPU) for 25 s of PT+EN speech. MLX large-v3 translated the English parts into Portuguese; turbo kept both languages. Windows engine and default unchanged |
| 2026-11-24 | One voice-reactive overlay replaces the 12 selectable animations | The meter shows real input loudness, which also confirms the mic works; one design is less code and fewer settings. Old `*_animation` config keys are ignored on load |
| 2026-12-02 | Faster dictation stays local: warm the models when recording starts, skip the LLM under 15 words, paste with Cmd+V | Cold loads (Whisper import + load, Ollama model load) were most of the wait; loading while the user speaks hides them. Short phrases are already well punctuated by Whisper. A cloud streaming STT would gain a few hundred ms more at the cost of a dependency, a key and the no-cloud promise |
| 2026-12-02 | Esc / Return during dictation go through a `darwin_intercept` hook on the existing pynput listener, not an `NSEvent` monitor | A global `NSEvent` monitor only observes, so Return would also reach the focused app (sending a chat message before the paste). The hook swallows them, needs Accessibility (an active event tap), and is installed only when that grant exists at startup, so the hotkey keeps working without it |
| 2026-12-02 | MLX warm-up runs a 1 s dummy pass instead of only loading the model | MLX ties lazily built arrays to the creating thread's stream while that thread lives; the worker thread then fails with "There is no Stream(gpu, N) in current thread" |
| 2026-11-26 | Order: Whisper with vocabulary → optional LLM → replacements, all in `_TranscriptionWorker` | No new thread or signal. Replacements run last so they are the final word. Any LLM failure keeps the raw text so a dictation is never lost |
| 2026-12-02 | Read aloud: ElevenLabs Fernanda on `eleven_flash_v2_5`, streamed as PCM, with `say` (Luciana Enhanced) as fallback; shortcut through an `NSEvent` global monitor | Flash v2.5 has the lowest ElevenLabs latency (~75 ms model time) and accepts `language_code`, so pt-BR needs no accent prompt (v4 models reject `pt-BR`). A second pynput listener crashed the process when it started next to the dictation listener (both call the keyboard-layout API off the main thread); the `NSEvent` monitor runs on the main thread and adds no thread. No new dependency |
| 2026-12-02 | Settings checks macOS Keychain attributes on open. A feature reads its key on first use with interaction disabled | Reading both values on open used to trigger two password prompts after a signature change. The login keychain pins each self-signed build’s `cdhash` (see [packaging §7](packaging-release.md#7-macos-signing-and-notarization)). A disposable keychain outside `~/Library/Keychains` allowed cross-build reads with the same certificate. Inside that directory, the first build could read and delete its own `-v2` entry in a fresh process. The second could read attributes but got `errSecAuthFailed` for both values. With keyring 25.7.0, re-entering the `-v2` key let the second build verify it and read it after restart. Only the creator could delete it. Developer ID upgrades still need verification. |
| 2026-12-02 | macOS self-update swaps `spkup.app` in place and verifies with the GitHub asset digest; release builds sign with a stable self-signed identity | TCC stores the designated requirement. Ad hoc builds pin a per-build `cdhash`, so every update dropped the Accessibility and Input Monitoring grants. A self-signed certificate pins `identifier + certificate leaf`, which every build signed with it satisfies; a paid Developer ID is not needed for that. Through 0.7.1 the updater refused any other signer. The bridge release also accepts the designated Developer ID. Once on Developer ID, spkup requires it for later updates. GitHub's per-asset `digest` gives a SHA-256 without a separate checksum file |
| 2026-12-02 | macOS start on login through `SMAppService.mainAppService`, loaded with pyobjc-core (`objc.loadBundle`), not a LaunchAgent | Tested with an ad-hoc signed, non-notarized PyInstaller bundle: register returns success, status becomes Enabled and Background Task Management lists it as enabled. It shows in System Settings → Login Items, where the user can turn it off, and the status call reports that. No new dependency. A source run is not an app bundle, so the control is disabled there |
| 2026-12-14 | macOS 14.4 minimum, with two MLX builds in the app | The Mac uses PySide6 Essentials 6.9.3 to preserve the 14.4 floor. The macOS 14 MLX runs everywhere but takes about twice as long on an M5, so the macOS 26 build ships too and `scripts/rthook_mlx.py` picks one. Cost: about 45 MB in the ZIP |
| 2026-12-14 | Move macOS releases to Developer ID through one self-signed bridge release; notarized ZIPs get another name | 0.7.1 refuses any signer but its own, so it must skip notarized builds and update to a version that knows both identities. The name is the only thing it looks at before the download |
| 2026-12-14 | No `numba` in the macOS app | It tries out generated machine code on import, and the hardened runtime kills the app for that. Only the word timestamps of `mlx_whisper` use it, and spkup does not ask for them |
| 2026-05-27 | Add macOS ARM64 support without migrating Windows baseline | Platform abstractions preserve Windows paths, artifacts, CUDA validation, and auto-update apply while adding CPU-oriented Apple Silicon runtime and packaging |

Read Aloud uses the [v4 Turbo dialogue protocol](https://elevenlabs.io/docs/eleven-api/guides/how-to/websockets/realtime-tdd)
at 1× for selections and previews. The worker sends `close_socket` after one input
and consumes audio until `is_final`. Dialogue has no speed field. At other speeds,
the worker uses the Flash v2.5 HTTPS stream with server-side tempo and a 10 s
socket timeout. Both paths reject redirects and play PCM at its original sample
rate to avoid shifting pitch. A failed stream only falls back to the system
voice before the first successful write.

The account picker reads `labels` and `verified_languages` from the existing on-demand
voice list, keeping language and accent from the same record. It prioritizes Portuguese
matches and keeps the saved voice and Fernanda selectable. Only the original name and
ID persist. These hints do not select a language or guarantee model compatibility.

The [dialogue schema](https://elevenlabs.io/docs/api-reference/text-to-dialogue/ttd-websocket)
accepts `voice_settings.stability` in the registration frame only. The
[Flash stream](https://elevenlabs.io/docs/api-reference/text-to-speech/stream)
accepts it alongside speed in the request body. Neither route exposes pitch.

---

## 8. Repository Layout

```text
spkup/
  pyproject.toml
  requirements.txt
  run.bat                  # Windows launch helper
  spkup.spec               # PyInstaller spec — Windows
  spkup-macos.spec         # PyInstaller spec — macOS ARM64
  CHANGELOG.md
  AGENTS.md                # contributor & agent guide (CLAUDE.md + copilot are symlinks)
  spkup/                   # repo-root import shim for `python -m spkup`
  src/spkup/               # application code (one module per row in §3 above)
    resources/             # icon.png (window), spkup.icns (macOS bundle), spkup.ico (Windows exe)
  scripts/make_icons.py    # regenerates the app icon assets
  tests/                   # pytest suite, mirrors src module names
  docs/
    architecture.md
    testing.md
    observability.md
    packaging-release.md
    adr/
```
