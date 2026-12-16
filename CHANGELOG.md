# Changelog

All notable user-visible changes. Format loosely follows
[Keep a Changelog](https://keepachangelog.com/); versions match the `vX.Y.Z` git tags
and the source `__version__`.

## [Unreleased]

## [0.10.2] — 2026-12-16

### Added
- On macOS, Read Aloud shows account voice languages and accents when available, lists Portuguese voices first and lets you choose the ElevenLabs reading language and stability.

## [0.10.1] — 2026-12-16

### Changed
- On macOS, Read Aloud and voice previews use ElevenLabs v4 Turbo at 1× and keep Flash v2.5 at other speeds to avoid shifting pitch.
- Read Aloud now reads standalone numeric references such as `#306` as “número trezentos e seis” in Portuguese.

## [0.10.0] — 2026-12-14

### Changed
- On macOS, either click opens the menu with Start and Stop dictation. Settings and Recent transcriptions now appear in the Dock and Cmd+Tab while open.
- On macOS, stale menu commands are ignored and saving unrelated settings preserves Start on login approvals.
- Both ZIPs now use PySide6 Essentials and omit PyAV, FFmpeg and the x264 and x265 video encoders.
- Windows no longer includes ASIO inputs. If you used ASIO, select another microphone before dictating.

## [0.9.1] — 2026-12-14

### Added
- The README now explains how to install spkup with Homebrew on Apple Silicon. The Homebrew cask updates automatically after each notarized release.

## [0.9.0] — 2026-12-14

### Added
- Settings lets you delete saved API keys, retry unconfirmed removals and open the privacy policy and terms of use.
- Read Aloud on macOS can use only the system voice while keeping the ElevenLabs key.

### Changed
- macOS builds are now signed with Developer ID and notarized by Apple. The first update from 0.8.0 or earlier requires you to grant Microphone, Input Monitoring and Accessibility permissions again.
- AI Cleanup asks before reusing a key at another Base URL and warns when Local sends text off the device or over unencrypted HTTP to another machine.
- Windows stores the Base URL with the key in Credential Manager. If you return to 0.8.0 or earlier after saving or reusing a key in this version, enter it again.
- macOS uses the Keychain without password prompts. If a saved key is inaccessible after an update, enter it again in Settings.
- Public model downloads disable Hugging Face telemetry and implicit authentication.
- spkup releases recorded audio after successful transcription and keeps it available for retry after a failure.

### Fixed
- If spkup cannot write the settings file, Settings keeps your edits open and asks you to save again.
- AI Cleanup bypasses proxies for on-device services and rejects redirects.
- AI Cleanup and Read Aloud omit service error messages from logs.

## [0.8.0] — 2026-12-14

### Added
- macOS: spkup now runs on macOS 14.4 or later. The app says so to Finder, and the build fails if a bundled library needs a newer version. Newer Macs keep the faster MLX build.
- macOS: the updater accepts the Apple Developer ID builds that come next. Versions 0.7.1 and earlier do not, so they update to this version first. If the updater meets a signature it does not know, it explains why and offers the download page instead of failing.
- Both ZIPs include the license texts of the bundled third-party components.

### Changed
- macOS: the app no longer carries `numba` and `llvmlite`, about 120 MB that it never used.

## [0.7.1] — 2026-12-11

### Fixed
- Read Aloud with ElevenLabs reads pt-BR symbols and numbers like a person: `#261` as "a 261", `R$ 27,80` as "27 reais e 80 centavos", `11/12/2026` as "11 de dezembro de 2026", `15h28` as "15 horas e 28", `v1.03` as "vê um ponto zero três", and `1.5` as "1 ponto 5".

## [0.7.0] — 2026-12-09

### Added
- Settings → Read Aloud: choose the ElevenLabs voice, the system voice and the reading speed, and test them with **Test voice**. Fernanda and Luciana (Enhanced) stay the defaults. The ElevenLabs voice list loads only when you open it, so opening Settings still never reads the key.

## [0.6.0] — 2026-12-09

### Added
- macOS: Mute playback while recording. spkup mutes the output and pauses Apple Music or Spotify only when the app is running and confirms a track is playing. It resumes only the same track if it remains paused. Browser audio and other apps are muted only; the browser keeps playing and may advance to another tab. If the output device is unplugged mid-recording, the paused track still resumes and the next dictation mutes the new output.

### Changed
- Playback is unmuted as soon as capture ends, including at the recording time limit, before transcription starts.
- Settings → AI Cleanup now calls the authenticated connection OpenAI Compatible API and explains that remote services receive the transcript at the configured Base URL.

## [0.5.1] — 2026-12-02

### Fixed
- macOS release builds sign in CI again. v0.5.0 was tagged but never published, because its macOS signing step failed; the changes listed under 0.5.0 ship first in 0.5.1.

## [0.5.0] — 2026-12-02 (not published)

### Added
- Start on login now works on macOS too, and Settings → General has a Start on login switch on both platforms. It stays in sync with the tray menu and with System Settings → Login Items. On macOS it needs the packaged app.
- Settings → About: current version, available version, a link to the release notes, **Check now** and **Update**.
- macOS: updates install themselves after you confirm. spkup downloads the release ZIP, checks its size and SHA-256, swaps `spkup.app` where it is installed and restarts. If the new version does not start, the previous one comes back.

### Changed
- Opening Settings no longer asks for the Keychain password. spkup only checks that a key exists, reads it the first time AI Cleanup (OpenAI) or Read Aloud (ElevenLabs) uses it, and keeps it in memory until it quits.
- macOS release builds are signed with a stable self-signed identity when the repository has it, so Accessibility, Input Monitoring and Microphone grants survive updates. The first signed version asks for them once more.

## [0.4.1] — 2026-12-02

### Fixed
- macOS: v0.4.0 quit a second after opening when the Accessibility permission was missing, which is always the case right after an update. The read-aloud notice now waits for the menu-bar icon, and an unexpected error in the app is logged instead of closing it.
- macOS: the downloaded app could not reach HTTPS servers (update check, OpenAI, ElevenLabs) and logged `CERTIFICATE_VERIFY_FAILED`. It now uses the CA certificates bundled with the app.

## [0.4.0] — 2026-12-02

### Added
- macOS: the dictation is pasted where your cursor is (Settings → General → Paste into the focused app, on by default). Needs the Accessibility permission; without it the text is only copied.
- New recording pill: it floats just above the text cursor (macOS), keeps the red dot, and shows a still waveform that swells with your voice instead of a fast scrolling graph. Hover it (macOS) for the elapsed time, a cancel button (Esc) and a finish button (↵ or your hotkey). It also shows the current stage: Transcribing, Polishing, Pasted or Copied.
- macOS: read the selected text aloud in any app. Press `ctrl+shift+r` to start; press it again or Esc to stop. With an ElevenLabs API key (Settings → Read Aloud, kept in the system keychain) it reads with the Fernanda voice; without one, or offline, the system voice Luciana (Enhanced) reads it. Needs the Accessibility permission.

### Changed
- Faster dictation: Whisper and the local LLM now load while you speak, and dictations under 15 words skip the LLM. From release to text: 3.0 s → 0.2 s for a short phrase and 4.5 s → 1.7 s for 27 s of speech on a cold start (M5 Max, `medium`, Ollama `gemma4:e4b`).

## [0.3.0] — 2026-11

### Added
- Redesigned Settings window: a sidebar with General, Transcription, Vocabulary and AI Cleanup pages, each a set of grouped rows with short explanations.
- Settings: a custom vocabulary that steers Whisper toward your spellings, whole-word
  replacement rules, and optional LLM post-processing through a local server (Ollama, LM Studio)
  or OpenAI. The OpenAI key is kept in the system keychain. On any LLM failure the raw text is
  copied.
- Settings → AI Cleanup: a thinking / reasoning effort option for LLM post-processing. It defaults to off, which makes `gemma4:e4b` about 5x faster. A failed LLM call now shows a notification with the reason.

## [0.2.9] — 2026-11

### Added
- Apple Silicon: transcription now runs on the Mac GPU through MLX. On an M5 Max, 25 s of speech
  transcribes in about 0.3 s, down from 14 s. New Mac installs default to the `large-v3-turbo`
  model. Existing Mac users must download a model again from Settings (MLX uses a different
  format), and `large-v3-turbo` is the recommended pick. The old files in
  `~/Library/Caches/spkup/models/<size>` can be deleted.
- `large-v3-turbo` is available in the model list on all platforms.
- macOS: spkup now detects when the **Input Monitoring** permission required by the global
  hotkey is missing (separate from Accessibility). It opens System Settings directly to the
  correct pane, shows a tray notification, and adds a persistent menu-bar entry that guides
  the user. The menu-bar icon still records via left-click while the permission is pending.

### Changed
- New minimal overlay: a dark capsule with a waveform that follows your actual voice level,
  a shimmer while transcribing, and a short "Copied" / "Failed" confirmation. It fades in and
  out and shows the remaining time only in the last 10 seconds. The 12 selectable animations
  and their Settings pickers were removed.
- The overlay now defaults to the bottom center of the screen. Existing configs keep their position.
- New icons. The app now has its own icon (dark tile with voice bars) on macOS and Windows,
  replacing the default PyInstaller one. The menu-bar/tray icon is a matching waveform glyph
  that follows the light or dark menu bar on macOS and turns red while recording.
- New sound cues: soft bell-like notes instead of raw beeps. A rising fifth when recording starts,
  a softer falling fifth when it stops, and a short chime when the text is copied.
- Sound cues now play through the native OS player (NSSound on macOS, winsound on Windows).
  The old PortAudio path froze the app for about 0.45 s per cue on Bluetooth headphones, which
  also delayed the start of recording.

### Fixed
- macOS: the Input Monitoring check always reported the permission as missing, even when it was
  granted, because it called a `tccutil` subcommand that does not exist. It now asks macOS
  directly, and the first prompt adds spkup to the Input Monitoring list.
- macOS: hotkeys combining Option (Alt) or Control with a letter/digit now fire.
  They were silently dead because macOS rewrites the typed character under those
  modifiers (⌥P → "π"); the trigger is now matched by physical key code.
- macOS: the Settings hotkey capture no longer drops the Control key (macOS Qt
  reports physical Control as the Meta modifier).
- Settings: the hotkey field now shows the currently saved hotkey on open instead
  of grabbing focus and replacing it with the capture placeholder.

### Changed
- macOS: a left-click on the menu-bar icon now only starts/stops recording; the
  context menu opens with a right-click (previously every click also popped the menu).
  Windows tray behavior is unchanged.
- Replaced the scaffold-era `specs/` roadmap machinery and the generic project-scaffold
  agent instructions with project-specific docs. Work is now tracked in GitHub Issues,
  decisions in `docs/adr/`, and history in this changelog. Documentation moved to
  flat names under `docs/` (`architecture`, `testing`, `observability`, `packaging-release`).

## [0.2.6] — 2026-05
### Added
- macOS ARM64 / Apple Silicon support: platform path and capability abstractions,
  CPU/int8 faster-whisper defaults, a dedicated `spkup-macos.spec` bundle, platform-aware
  update-asset selection, and macOS CI/release/nightly packaging paths. Windows-only
  features (autostart, playback mute, automatic update apply) are gated off on macOS.

## [0.2.5] — 2026-05
### Added
- Settings dialog title now shows the running version.

## [0.2.4] — 2026-05
### Added
- Opt-out startup update check against GitHub Releases with confirm-before-apply;
  Windows frozen builds stage and apply updates via a helper process.
- Live remaining-time countdown in the recording overlay with low-time urgency styling.
### Changed
- Nightly automation now publishes normal GitHub Releases instead of pre-releases.

## [0.2.3] — 2026-05
### Added
- Configurable idle unload of the transcription model to release memory when idle.

## [0.2.2] — 2026-04
### Added
- Model management in Settings: download busy indicator, approximate size hints, and delete.
### Fixed
- Model download crash in the frozen windowed build (missing stdout/stderr streams).

## [0.2.1] — 2026-04
### Added
- Manual cancellation of an in-progress transcription via the hotkey or a tray click.

## [0.2.0] — 2026-04
### Added
- Microphone input selection (tray submenu + Settings) and an empty-transcription warning.
- Recent transcription history (last 5 per session) with per-entry copy/delete.
- Optional playback muting during capture (Windows), restored on stop/error/quit.
- Audio start/transcribing/done cues.
- Transcription resilience: watchdog timeout, automatic CUDA→CPU fallback, and manual retry.
- Tray single-left-click recording toggle with redundant-trigger suppression.

## [0.1.x] — 2026-04
### Added
- Windows packaging (PyInstaller), GitHub Actions CI, tagged-release automation, and the
  `X.Y.Z` ↔ `vX.Y.Z` version contract.
### Fixed
- Bundle the NVIDIA CUDA/cuDNN runtime DLLs so release builds use the GPU instead of
  silently falling back to CPU.

## [0.1.0] — 2026-04
### Added
- Initial release: global push-to-talk hotkey (hold-to-record and quick-tap toggle),
  local faster-whisper transcription with PT+EN auto-detect, always-on-top recording
  overlay, clipboard output, settings dialog, system-tray operation, file logging,
  and Windows autostart.
