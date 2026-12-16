# spkup

Push-to-talk speech-to-text for **Windows 11 x64** and **Apple Silicon macOS**, plus Read Aloud text-to-speech on macOS. Hold a global hotkey, speak and release — transcribed text lands in your clipboard, and on macOS it is pasted directly at your cursor. Core transcription runs locally on your GPU with no cloud or API key required.

## Highlights

- **Zero-friction capture**: global hotkey (`Ctrl+Shift+Space` by default, configurable) supporting both hold-to-record and quick-tap toggle, plus a tray click on Windows or a menu command on macOS.
- **Local GPU Whisper inference**: [faster-whisper](https://github.com/SYSTRAN/faster-whisper) with bundled NVIDIA CUDA/cuDNN on Windows, and [mlx-whisper](https://github.com/ml-explore/mlx-examples/tree/main/whisper) with Silero VAD on the Apple Silicon GPU. Audio stays in memory and is never written to disk.
- **Multilingual auto-detect**: handles mixed Portuguese + English dictation automatically (`language=None`).
- **Fast response**: Whisper (and any local LLM) warm up in the background while you speak, and dictations under 15 words skip LLM cleanup. About 0.2 s from release to text for a short phrase and 1.7 s for 30 s of speech with AI Cleanup on (M5 Max, `medium`, `gemma4:e4b`).
- **Custom vocabulary, replacements & AI Cleanup**: steer Whisper toward your spellings, apply deterministic whole-word replacements, and optionally polish transcripts with a local LLM server (Ollama, LM Studio) or an authenticated **OpenAI Compatible API** (OpenAI, Azure AI Foundry, OpenRouter, etc.).
- **Voice-reactive floating overlay**: compact dark pill with a live voice waveform, recording dot, last-10-second countdown, and stage status (`Transcribing`, `Polishing`, `Copied` / `Pasted` / `Failed`).
- **Quiet playback while recording**: optional mute during capture (Windows and macOS), plus smart pause/resume for Apple Music and Spotify on macOS.
- **Read selected text aloud (macOS)**: press `ctrl+shift+r` to read selected text in any app using streamed ElevenLabs voices or offline macOS system voices, with configurable speed and in-Settings voice testing.
- **Everyday tray controls**: live microphone switcher, session history of the last 5 transcriptions (copy/delete), manual retry on error, native sound cues, Start on login, and confirm-before-apply updates from GitHub Releases.

---

## Platform Support

**Supported platforms:** Windows 11 x64 and macOS 14.4 or later on Apple Silicon, Python 3.12. Intel macOS and Linux are not currently packaged or supported.

| Feature | Windows 11 x64 | macOS ARM64 (Apple Silicon) |
| --- | --- | --- |
| **Whisper engine & default model** | `faster-whisper` on NVIDIA CUDA (`large-v3`, `int8`), auto-fallback to CPU | `mlx-whisper` on Apple Silicon GPU (`large-v3-turbo`) + Silero VAD |
| **Device / compute type settings** | Configurable (`cuda`/`cpu`, `float16`/`int8`/`float32`) | Managed automatically by MLX (GPU) |
| **Dictation output** | Copied to clipboard | Copied to clipboard + auto-pasted at cursor (`Cmd+V`, requires Accessibility) |
| **Recording overlay** | Click-through pill at configured screen position | Floats above text cursor (fallback to screen position); hover reveals elapsed time, cancel (`×`), and finish (`✓`); `Esc`/`Return` intercepted while dictating (requires Accessibility) |
| **Mute playback while recording** | Mutes default output endpoint during capture | Pauses playing Apple Music / Spotify track (resumes same track if still paused) and mutes default output; browsers/other apps are muted only |
| **Read Aloud (text-to-speech)** | Not available | Supported (`ctrl+shift+r`, ElevenLabs streaming or macOS system voices) |
| **Tray / menu-bar icon** | Left-click toggles recording and right-click opens the menu | Either click opens the menu. Choose **Start dictation** or **Stop dictation** |
| **Start on login** | `Settings → General` or tray menu (Registry Run key; packaged or source) | `Settings → General` or menu-bar menu (`Login Items`; packaged `spkup.app` only) |
| **In-app updates** | Confirm-before-apply ZIP download, SHA-256 verification, restart (packaged builds) | Confirm-before-apply ZIP download, SHA-256 & signature verification, atomic swap with rollback (packaged builds in a writable folder) |
| **API key storage** | Windows Credential Manager | macOS Keychain (attribute-only check on Settings open; no password prompt until first use) |
| **Signing / OS prompts** | Release ZIPs are not code-signed | Signed with a stable identity; ZIPs named `-notarized` are also notarized by Apple, the others need your approval on first install; requires Microphone, Input Monitoring, and Accessibility grants |

---

## Install & Setup

### Install with Homebrew (Apple Silicon, macOS 14.4 or later)

```sh
brew install --cask andremorata/tap/spkup
```

### Download a pre-built release

Download the latest archive for your platform from [GitHub Releases](https://github.com/andremorata/spkup/releases):

- **Windows 11 x64**: `spkup-X.Y.Z-windows-x64.zip` — extract the folder and run `spkup.exe`. Includes bundled NVIDIA CUDA/cuDNN runtime DLLs for GPU transcription. (Release ZIPs are not code-signed.)
- **Apple Silicon, macOS 14.4 or later**: `spkup-X.Y.Z-macos-arm64.zip` or `spkup-X.Y.Z-macos-arm64-notarized.zip` — extract and move `spkup.app` into a writable folder such as `/Applications` or `~/Applications` before launching (do not run directly from the ZIP). If the ZIP name does not end in `-notarized`, macOS blocks the first launch: approve it in **System Settings → Privacy & Security → Open Anyway**.

On first launch, **Settings → Transcription** opens so you can download a Whisper model before dictating.

spkup is MIT licensed. The ZIPs use shared Qt, PySide6 Essentials and Shiboken6 libraries under LGPLv3.
See [third-party notices and corresponding sources](third_party_licenses/README.md) or open
`third-party-licenses` in `_internal` on Windows or `spkup.app/Contents/Resources` on macOS.
Dictation uses in-memory audio. The ZIPs omit PyAV and FFmpeg, though pip installs PyAV for faster-whisper in development.

### Run from source

**Windows:**

```bash
cd path\to\spkup
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python -m spkup
# or
run.bat
```

On Windows, `requirements.txt` includes the NVIDIA CUDA/cuDNN runtime wheels so local runs and PyInstaller bundles match the GPU-capable GitHub Release artifacts.

**macOS ARM64:**

```bash
cd /path/to/spkup
python3 -m venv .venv
. .venv/bin/activate
pip install -e ".[dev,build]"
python -m spkup
```

From the repository root, `python -m spkup` resolves the current checkout's `src/spkup` code even if you also have an editable install from another clone or worktree.

### Build and install locally

Build and install the packaged app from a local checkout:

```bash
scripts/build-macos.sh                                            # macOS → /Applications/spkup.app
powershell -ExecutionPolicy Bypass -File scripts\build-windows.ps1  # Windows → %LOCALAPPDATA%\Programs\spkup
```

Both scripts create `.venv` if needed, build with PyInstaller, quit a running `spkup`, and replace the installed copy. Set `SPKUP_INSTALL_DIR` to install elsewhere. The Windows script also validates the bundled CUDA/cuDNN DLLs and creates a Start Menu shortcut.

### macOS permissions

macOS gates several features behind Privacy & Security grants:

- **Microphone**: required for recording.
- **Input Monitoring** (`System Settings → Privacy & Security → Input Monitoring`): required for the global push-to-talk hotkey. On first launch, spkup detects a missing grant, triggers the native macOS prompt (which adds spkup to the list), and adds a **Grant Input Monitoring permission…** action to the menu-bar menu. Grant it and restart spkup for the hotkey to fire. You can always choose **Start dictation** from the menu bar without this permission. When running from source (`python -m spkup`), macOS checks the grant of the terminal app that launched it rather than Python.
- **Accessibility** (`System Settings → Privacy & Security → Accessibility`): required for auto-paste (`Cmd+V`), floating the overlay above the text cursor, intercepting `Esc`/`Return` during dictation, and **Read Aloud**. Without it, dictation still copies to the clipboard and the overlay uses your configured screen position.

macOS ties these permissions to the app's code signature. Release builds keep your grants across updates, with one exception: the first notarized version is signed with a new identity, so macOS asks for them again. Local ad hoc builds lose them on every rebuild (see [docs/packaging-release.md §7](docs/packaging-release.md#7-macos-signing-and-notarization)).

---

## Dictation & Controls

- **Start / stop recording**:
  - **Hold-to-record**: hold your hotkey (default `Ctrl+Shift+Space`) while speaking, then release.
  - **Quick-tap toggle**: tap the hotkey briefly (< 0.3 s) to start recording, and press it again to stop.
  - On Windows, left-click the tray icon to start or stop recording. On macOS, click the menu-bar icon with either button and choose **Start dictation** or **Stop dictation**. If recording or transcription finishes while the menu is open, the old command does nothing. Reopen the menu for the current command.
  - Changing the push-to-talk hotkey in **Settings → General** takes effect immediately on Windows and after restarting spkup on macOS.
- **Cancel or finish**:
  - While recording on macOS (with Accessibility), press `Esc` or click `×` on the hovered overlay to discard without transcribing, or press `Return` (`↵`), click `✓`, or press your hotkey to finish.
  - To cancel a transcription in progress, press the hotkey, left-click the Windows tray icon or choose **Cancel transcription** in the Mac menu.
- **Safety cutoff & recovery**:
  - Recording stops automatically at the safety limit (120 s by default), with a countdown displayed in the overlay during the last 10 seconds.
  - Recordings of 5 seconds or more that yield no speech trigger a microphone warning without overwriting your clipboard.
  - If a transcription errors or times out (300 s watchdog, with automatic CUDA → CPU fallback on Windows), use **Retry last transcription** in the tray menu.
- **Mac windows** — While **Settings** or **Recent transcriptions** is open, use the Dock or `Cmd+Tab` to switch back to spkup. You can copy a key in another app and paste it into Settings with `Cmd+V`. Closing the last window leaves spkup running in the menu bar. `Cmd+Q` quits the app.
- **Start on login** — If macOS asks for approval in Login Items, you can approve it while Settings is open. Saving other preferences keeps your approval.
- **Models & memory** (**Settings → Transcription**):
  - Choose from `tiny`, `base`, `small`, `medium`, `large-v2`, `large-v3`, and `large-v3-turbo`, with approximate sizes shown and Download / Delete controls.
  - Optionally unload the model from memory after inactivity (`Never`, or `5`–`240` minutes).
- **Audio, cues & history**:
  - Switch microphones anytime from the tray **Microphone** submenu (refreshes hot-plugged devices when opened) or **Settings → General**.
  - Native sound cues (`NSSound` on macOS, `winsound` on Windows) play on start, transcribing, and done without stalling Bluetooth audio.
  - **Recent transcriptions** in the tray menu keeps the last 5 completed transcriptions for the current session with copy and delete actions.
- **Quiet while dictating** (**Settings → General → Mute playback while recording**, off by default):
  - Restores the output mute state as soon as capture ends (including at the recording time limit or on cancel/error), before transcription starts.
  - On **Windows**, mutes the default playback endpoint.
  - On **macOS**, pauses **Apple Music** or **Spotify** only when that running app confirms a track is playing, then mutes the default output device; on stop it unmutes and resumes only that same track if it is still paused. Browser audio and other apps are muted only (a browser keeps playing and may advance to another tab). If the output device is unplugged mid-recording, paused media still resumes and the next dictation mutes the new output.

---

## Vocabulary, Replacements & AI Cleanup

Open **Settings → Vocabulary** for vocabulary and replacements, and **Settings → AI Cleanup** for LLM post-processing.

- **Vocabulary**: one term per line (e.g., `Tempobase`, `spkup`). Whisper receives the first 300 characters as a spelling hint (`initial_prompt` on both engines, plus `hotwords` on `faster-whisper`) — it helps steer spelling, though it is not a guarantee. When AI Cleanup is enabled, the LLM receives every term in your list.
- **Replacements**: one `from -> to` rule per line (e.g., `temple base -> Tempobase`). Rules ignore case, match whole words only, and run last (after Whisper and optional LLM cleanup).
- **Clean up with an LLM** (off by default): sends dictations of **15 words or more** to a chat completions model that fixes transcription errors, punctuation, and casing, keeps the original language (never translates), and follows your optional **Instructions**. Dictations under 15 words skip the LLM for speed. If the call fails or exceeds the 20 s timeout, the raw transcript is delivered and a notification shows the reason.
  - **Local (Ollama, LM Studio)**: an unauthenticated OpenAI-compatible server. Defaults to Base URL `http://localhost:11434/v1` and model `gemma4:e4b` (with [Ollama](https://ollama.com), run `ollama pull gemma4:e4b`). Local servers are warmed up while you speak.
  - **OpenAI Compatible API**: any authenticated `/chat/completions` endpoint using `Authorization: Bearer` — works with OpenAI (default Base URL `https://api.openai.com/v1`), Azure AI Foundry, OpenRouter, or other OpenAI-compatible services. Enter the service's **Base URL**, **Model**, and **API key**.
  - **Thinking** (`reasoning_effort`): **Off (fastest)** is the default for Local (`gemma4:e4b` runs about 5× faster without thinking). **Model default (send nothing)** is the default when switching to OpenAI Compatible API so non-reasoning models do not reject the field; choose it if your server rejects `reasoning_effort`.
  - **Credentials & privacy**: API keys are stored in the macOS Keychain or Windows Credential Manager, never in `config.json` or logs. Leave the API key field blank to keep the stored key. Opening Settings only checks whether a key exists (no macOS Keychain password prompt); the key is read once per session on first use. Transcripts are sent to the configured **Base URL** — if the service is remote, the transcript leaves your device.

---

## Read Aloud (macOS)

Select text in any app and press `ctrl+shift+r` to hear it read aloud. Press the shortcut again, or `Esc`, to stop. Change the shortcut in **Settings → Read Aloud** (a new shortcut takes effect after restarting spkup).

- **Selection capture**: reads selected text via the macOS Accessibility API first so your clipboard stays untouched. For apps that do not expose selection (Chrome, Electron apps, terminals), spkup simulates `Cmd+C` and restores your previous clipboard immediately (clipboard managers may still record that copy).
- **ElevenLabs voices** (optional): paste an ElevenLabs API key in **Settings → Read Aloud** to stream speech via `eleven_v4_turbo` over a secure Text to Dialogue WebSocket at 1× or via `eleven_flash_v2_5` over HTTPS at other speeds so playback begins before the full audio finishes generating. **Fernanda** is the default voice. **When using ElevenLabs, the selected text leaves your device.** The key is stored in the macOS Keychain, never in `config.json` or logs; opening Settings checks only that a key exists and never reads the Keychain, and your account's voice list is fetched on demand only when you open the **ElevenLabs voice** picker.
- **Voice and reading language**. The picker shows language and accent when provided by the account, with Portuguese matches first. Choosing a voice never adds it to your account or changes the reading language. Choose Portuguese (default), English, Spanish, French, Italian or German for ElevenLabs. The preview uses a sample in that language. The offline system voice remains configured separately.
- **Stability**. Leave **Voice default** to keep the provider setting, or choose **Expressive**, **Balanced** or **Steady** for progressively less variation. This applies to both ElevenLabs models.
- **Symbols and numbers**. Only when reading in Portuguese, spkup rewrites pt-BR symbols and numbers the way a person reads them, so `O #306` becomes "O número trezentos e seis", `PR #261` stays "PR 261", `R$ 27,80` "27 reais e 80 centavos", `11/12/2026` "11 de dezembro de 2026" and `v1.03` "vê um ponto zero três". Acronyms such as `PR` and `API` are left as written.
- **macOS system voices** (offline / no key / fallback): without an ElevenLabs key, offline, or if an ElevenLabs request fails before audio starts, spkup reads with macOS `say` using installed Portuguese (Brazil) system voices (**Luciana (Enhanced)** by default; falls back to the system default voice if missing). Download additional voices in **System Settings → Accessibility → Spoken Content → System voice → Manage Voices**.
- **Speed & Test voice**: pick a speed from `0.7×` to `1.2×` for both voices. ElevenLabs adjusts the tempo on the server to avoid a local pitch shift. Click **Test voice** to preview your choices or **Stop** to interrupt.
- **Permission**: requires macOS **Accessibility** permission (**System Settings → Privacy & Security → Accessibility**).

---

## Updates & Release Versioning

Packaged builds check GitHub Releases on startup by default (**Settings → General → Check for updates on startup**) and always ask before downloading or installing. **Settings → About** displays the current version, available version, release notes link, **Check now**, and **Update**.

After you confirm, packaged Windows and macOS builds download the matching platform ZIP, verify its size and SHA-256 digest from GitHub Releases, install it, and restart. On macOS, spkup swaps `spkup.app` atomically inside its install folder (so the folder must be writable), verifies the bundle and signing identity, and automatically rolls back to the previous version if the new one does not start. Source runs can detect available updates but do not auto-apply them.

The project uses one single-source release version contract:

- Source version lives in `src/spkup/__init__.py` as `__version__ = "X.Y.Z"`
- Build metadata reads that version via Hatchling dynamic metadata in `pyproject.toml`
- Git release tags match `vX.Y.Z` for the same source version
- Release artifacts derive from that same version:
  - `spkup-X.Y.Z-windows-x64.zip`
  - `spkup-X.Y.Z-macos-arm64.zip`

---

## Privacy & terms

The [privacy policy](https://pmr.dev/spkup/privacidade.html) and [terms of use](https://pmr.dev/spkup/termos.html) are in Portuguese. You can also open them in **Settings → About**.

**AI Cleanup** warns when text leaves this device and when a remote connection uses unencrypted HTTP. To use an existing key at a new Base URL, confirm in Settings or enter the key for that address.

On macOS, **Settings → Read Aloud → Use system voice only** keeps spoken text on this device and preserves the ElevenLabs key. Use **Delete saved key…** on either page to remove its key. If macOS refuses to delete an entry, spkup disables it and tries to replace the key with a non-secret marker. Settings tells you whether it verified the replacement and identifies the item to remove in Keychain Access.

---

## Project Docs

| File | Contents |
| --- | --- |
| [docs/architecture.md](docs/architecture.md) | Component diagram, signal flow, threading model, configuration, module responsibilities |
| [docs/observability.md](docs/observability.md) | Logging config, log paths, log levels, troubleshooting |
| [docs/testing.md](docs/testing.md) | Unit-vs-manual test split, manual verification checklist |
| [docs/packaging-release.md](docs/packaging-release.md) | Versioning contract, platform artifact baselines, macOS signing, release workflow |
| [docs/adr/](docs/adr/) | Architecture decision records |
| [AGENTS.md](AGENTS.md) | Contributor & AI-agent guide |
| [CHANGELOG.md](CHANGELOG.md) | User-visible change history |

Work is tracked in [GitHub Issues](https://github.com/andremorata/spkup/issues).
