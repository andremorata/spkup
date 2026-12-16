# spkup — Observability

> Logging and diagnostic strategy for a single-user local desktop application.
> There are no servers, no cloud metrics, no alerting pipelines. All observability is local.

---

## 1. Approach

spkup is a personal tool. Observability means: when something goes wrong, the user (who is also the developer) can find out what happened and why by reading a log file.

No APM, no distributed tracing, no metrics dashboards.

---

## 2. Log File

| Property | Value |
| --- | --- |
| Location | Windows: `%LOCALAPPDATA%\spkup\spkup.log`; macOS: `~/Library/Logs/spkup/spkup.log` |
| Rotation | `RotatingFileHandler`, max 5 MB per file, 3 backups |
| Format | `%(asctime)s %(levelname)-8s %(name)s — %(message)s` |
| Handlers | File (rotating) + stderr |
| Configured in | `src/spkup/logging_setup.py`, called at top of `__main__.py` |

---

## 3. Log Levels

| Level | Used for |
| --- | --- |
| `DEBUG` | Hotkey events, audio chunk counts, model load timing |
| `INFO` | App start/stop, recording started/stopped, transcription result, settings saved |
| `WARNING` | CUDA OOM (before CPU fallback), model not found, unexpected but recoverable states |
| `ERROR` | Mic not found, transcription failure, config write failure |
| `CRITICAL` | Unhandled exception in main thread (caught by top-level except) |

---

## 4. What Gets Logged

| Event | Level | Module |
| --- | --- | --- |
| App started | INFO | `__main__` |
| Settings or update workers still running after the shared 500 ms shutdown deadline | WARNING | `app` |
| Config loaded / created | INFO | `config` |
| Hotkey listener started | INFO | `hotkey` |
| Recording started | DEBUG | `hotkey` |
| Recording stopped, array shape | DEBUG | `recorder` |
| Transcription started | INFO | `transcriber` |
| Transcription finished, character and word counts | INFO | `app`, `transcriber` |
| Model loaded (first use), elapsed | INFO | `transcriber` |
| CUDA OOM, falling back to CPU | WARNING | `transcriber` |
| LLM post-processing completed, latency, provider, model | INFO | `post_processing` |
| LLM post-processing failed, provider, model, HTTP status or exception type; raw text used and a tray notification shows a short reason | WARNING | `post_processing` |
| Read aloud started: seconds from shortcut to the first ElevenLabs audio (model, character count), or to the `say` launch | INFO | `read_aloud` |
| Read aloud fell back to the system voice (WebSocket error or timeout, by exception type) or the stream broke mid-way; selected text and the API key are never logged | WARNING | `read_aloud` |
| Mic error | ERROR | `recorder` |
| Settings saved | INFO | `settings_dialog` |
| Model download progress | DEBUG | `model_manager` |
| App quit | INFO | `app` |

---

## 5. Error Visibility

Runtime errors surface to the user in two ways:

1. **Tray balloon notification** — short human-readable message (e.g. "Microphone not found")
2. **Log file** — diagnostic details. For AI requests this is limited to the HTTP status or exception type because remote errors can contain text or keys.

The overlay transitions to `HIDDEN` on any error so it does not get stuck in TRANSCRIBING state.

Dictation latency lines (INFO):

- `Warm-up finished in N s`: models loaded while the user spoke. `Whisper warm-up failed` / `Post-processing warm-up failed` are WARNINGs; the real transcription still runs and reports its own errors.
- `Post-processing skipped: N words`: the dictation was under 15 words, so the LLM was not called.
- `Dictation delivered N s after recording stopped (pasted=True|False)`: end of speech to text in the clipboard (and pasted). Use it to check the 1 to 1.8 s target.
- `Recording cancelled (source=esc|overlay)`: the recording was discarded.
- WARNING `Modifier keys still held; skipping auto-paste, text stays copied`: Ctrl, Shift or Option stayed down for 1 s after the dictation, so Cmd+V was not sent. `Auto-paste failed; text stays copied` logs the exception when posting Cmd+V fails.
- WARNING `macOS disabled the hotkey event tap (0x...); re-enabled`: the Esc / Return tap answered too late (or secure input turned it off) and was switched back on.

---

## 6. Troubleshooting

To diagnose an issue, open the platform log file.

Windows:

```
%LOCALAPPDATA%\spkup\spkup.log
```

macOS:

```
~/Library/Logs/spkup/spkup.log
```

Useful filters:
- `ERROR` or `WARNING` lines for failures
- `transcriber` logger for inference problems
- `hotkey` logger for missed key events
- `post_processing` logger for LLM latency and fallbacks. The API key is never logged

## Unhandled exceptions

`__main__._bootstrap` replaces `sys.excepthook` so that exceptions escaping Qt slots appear in the log as CRITICAL `Unhandled exception` with the traceback.
