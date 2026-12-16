from __future__ import annotations

import dataclasses
import html
import threading
import time
from typing import cast

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QFocusEvent, QKeyEvent, QPalette, QStandardItemModel
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QProgressDialog,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from spkup.audio_devices import list_input_devices, spec_from_device
from spkup.autostart import (
    autostart_available,
    disable_autostart,
    enable_autostart,
    is_autostart_enabled,
)
from spkup.config import AppConfig, retire_key_accounts, save
from spkup.hotkey import parse_hotkey
from spkup.keychain import (
    api_key_accounts,
    get_first_secret,
    has_secret,
    preferred_account,
    remove_api_secret,
    save_api_secret,
)
from spkup.model_manager import (
    _ModelDownloadWorker,
    delete_model,
    format_model_size,
    is_downloaded,
)
from spkup.platform_support import is_macos, supports_playback_mute, uses_mlx_engine
from spkup.post_processing import (
    KEYRING_SERVICE,
    KEYRING_USERNAME,
    OPENAI_BASE_URL,
    get_openai_key,
    loopback_base_url,
    normalize_base_url,
    openai_key_accounts,
    pack_openai_key,
)
from spkup.read_aloud import KEYRING_USERNAME as ELEVENLABS_KEYRING_USERNAME
from spkup.read_aloud import (
    READING_LANGUAGES,
    SPEED_MAX,
    SPEED_MIN,
    AccountVoice,
    VoiceListWorker,
    _SpeechWorker,
    elevenlabs_key_accounts,
    list_system_voices,
    reading_speed,
    reading_stability,
)
from spkup.settings_workers import settings_workers
from spkup.transcriber import VOCABULARY_PROMPT_MAX_CHARS
from spkup.update_checker import RELEASES_PAGE_URL, UpdateInfo
from spkup.updater import can_auto_apply_update

_PRIVACY_LINK = '<a href="https://pmr.dev/spkup/privacidade.html">Privacy policy</a>'
_TERMS_LINK = '<a href="https://pmr.dev/spkup/termos.html">Terms of use</a>'


def _linked_note(text: str) -> QLabel:
    label = QLabel(text)
    label.setWordWrap(True)
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
    label.setOpenExternalLinks(True)
    return label


def _detect_cuda() -> bool:
    """Return True if CUDA is available via ctranslate2."""
    try:
        import ctranslate2

        return bool(ctranslate2.get_supported_compute_types("cuda"))
    except Exception:
        return False


def _qt_key_to_str(key: int) -> str | None:
    """Convert a Qt key code to a pynput-compatible name string."""
    _SPECIAL: dict[int, str] = {
        Qt.Key.Key_Space.value: "space",
        Qt.Key.Key_Return.value: "enter",
        Qt.Key.Key_Enter.value: "enter",
        Qt.Key.Key_Backspace.value: "backspace",
        Qt.Key.Key_Tab.value: "tab",
        Qt.Key.Key_Escape.value: "escape",
        Qt.Key.Key_F1.value: "f1",
        Qt.Key.Key_F2.value: "f2",
        Qt.Key.Key_F3.value: "f3",
        Qt.Key.Key_F4.value: "f4",
        Qt.Key.Key_F5.value: "f5",
        Qt.Key.Key_F6.value: "f6",
        Qt.Key.Key_F7.value: "f7",
        Qt.Key.Key_F8.value: "f8",
        Qt.Key.Key_F9.value: "f9",
        Qt.Key.Key_F10.value: "f10",
        Qt.Key.Key_F11.value: "f11",
        Qt.Key.Key_F12.value: "f12",
    }
    if key in _SPECIAL:
        return _SPECIAL[key]
    # Printable ASCII: letters (0x41–0x5A) and digits (0x30–0x39)
    if 0x20 <= key <= 0x7E:
        return chr(key).lower()
    return None


class HotkeyEdit(QLineEdit):
    """Read-only line edit that captures a key combination on focus."""

    hotkey_changed = Signal(str)

    def __init__(self, initial: str = "", parent=None) -> None:
        super().__init__(parent)
        self.setReadOnly(True)
        # Capture only on an explicit click. Otherwise the dialog hands this
        # field initial focus on open, which swaps the saved hotkey for the
        # "Press hotkey…" placeholder before the user has done anything.
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self._current = initial
        self.setText(initial)
        self._capturing = False

    def focusInEvent(self, a0: QFocusEvent | None) -> None:
        self._capturing = True
        self.setText("Press hotkey…")
        self.setStyleSheet("")
        super().focusInEvent(a0)

    def focusOutEvent(self, a0: QFocusEvent | None) -> None:
        self._capturing = False
        self.setText(self._current)
        self.setStyleSheet("")
        super().focusOutEvent(a0)

    def keyPressEvent(self, a0: QKeyEvent | None) -> None:
        if a0 is None:
            return

        if not self._capturing:
            super().keyPressEvent(a0)
            return

        key = a0.key()
        _MODIFIER_KEYS = {
            Qt.Key.Key_Control.value,
            Qt.Key.Key_Shift.value,
            Qt.Key.Key_Alt.value,
            Qt.Key.Key_Meta.value,
            Qt.Key.Key_AltGr.value,
        }
        if key in _MODIFIER_KEYS:
            return  # wait for the trigger key

        mods = a0.modifiers()
        parts: list[str] = []
        # macOS Qt swaps Control and Command: the physical Control key arrives
        # as MetaModifier, which is what pynput reports as "ctrl" at runtime.
        # Match that here so capturing Ctrl+… on macOS isn't silently dropped.
        ctrl_modifier = (
            Qt.KeyboardModifier.MetaModifier
            if is_macos()
            else Qt.KeyboardModifier.ControlModifier
        )
        if mods & ctrl_modifier:
            parts.append("ctrl")
        if mods & Qt.KeyboardModifier.ShiftModifier:
            parts.append("shift")
        if mods & Qt.KeyboardModifier.AltModifier:
            parts.append("alt")

        trigger = _qt_key_to_str(key)
        if trigger is None:
            return

        parts.append(trigger)
        combo = "+".join(parts)

        try:
            parse_hotkey(combo)
            self._current = combo
            self.setText(combo)
            self.setStyleSheet("border: 1.5px solid #43A047;")
            self.hotkey_changed.emit(combo)
        except ValueError:
            self.setText(f"{combo}  ✗ invalid")
            self.setStyleSheet("border: 1.5px solid #E53935;")


_MODELS = ["tiny", "base", "small", "medium", "large-v2", "large-v3", "large-v3-turbo"]


def parse_replacements(text: str) -> dict[str, str]:
    """Parse one ``from -> to`` rule per line, skipping blank or malformed lines."""
    rules: dict[str, str] = {}
    for line in text.splitlines():
        source, arrow, target = line.partition("->")
        if arrow and source.strip():
            rules[source.strip()] = target.strip()
    return rules


_PAGE_MARGIN = 24
_CARD_RADIUS = 10


def _secondary(text: str, *, wrap: bool = True) -> QLabel:
    label = QLabel(text)
    label.setObjectName("secondary")
    label.setWordWrap(wrap)
    return label


class _Card(QFrame):
    """Rounded group of settings rows separated by hairlines, as in System Settings."""

    def __init__(self, title: str = "") -> None:
        super().__init__()
        self.setObjectName("card")
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(0)
        self._title = title
        self._has_rows = False

    def add(self, widget: QWidget) -> QWidget:
        if self._has_rows:
            line = QFrame()
            line.setObjectName("hairline")
            line.setFixedHeight(1)
            self._layout.addWidget(line)
        self._layout.addWidget(widget)
        self._has_rows = True
        return widget

    def row(self, title: str, control: QWidget, description: str = "") -> QWidget:
        """Title (and optional description) on the left, control on the right."""
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(14, 10, 14, 10)
        layout.setSpacing(16)
        text = QVBoxLayout()
        text.setSpacing(2)
        text.addWidget(QLabel(title))
        if description:
            text.addWidget(_secondary(description))
        layout.addLayout(text, 1)
        layout.addWidget(control, 0, Qt.AlignmentFlag.AlignVCenter)
        return self.add(row)

    def block(self, title: str, control: QWidget, description: str = "") -> QWidget:
        """Title and description above a full-width control (text editors)."""
        row = QWidget()
        layout = QVBoxLayout(row)
        layout.setContentsMargins(14, 10, 14, 12)
        layout.setSpacing(4)
        layout.addWidget(QLabel(title))
        if description:
            layout.addWidget(_secondary(description))
        layout.addSpacing(4)
        layout.addWidget(control)
        return self.add(row)


class _LazyComboBox(QComboBox):
    """Combo box that says when its list is about to open, so items load on demand."""

    about_to_show = Signal()

    def showPopup(self) -> None:
        self.about_to_show.emit()
        super().showPopup()


def _section(title: str) -> QLabel:
    label = QLabel(title)
    label.setObjectName("section")
    return label


def _page(title: str, *items: QWidget) -> QScrollArea:
    content = QWidget()
    content.setObjectName("page")
    layout = QVBoxLayout(content)
    layout.setContentsMargins(_PAGE_MARGIN, 18, _PAGE_MARGIN, _PAGE_MARGIN)
    layout.setSpacing(8)
    heading = QLabel(title)
    heading.setObjectName("pageTitle")
    layout.addWidget(heading)
    layout.addSpacing(6)
    for item in items:
        if isinstance(item, QLabel) and item.objectName() == "section":
            layout.addSpacing(10)
        layout.addWidget(item)
    layout.addStretch()
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QFrame.Shape.NoFrame)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    scroll.setWidget(content)
    return scroll


def _stylesheet(palette: QPalette) -> str:
    text = palette.color(QPalette.ColorRole.WindowText)
    window = palette.color(QPalette.ColorRole.Window)
    dark = window.lightness() < 128
    card = window.lighter(125) if dark else palette.color(QPalette.ColorRole.Base)
    sidebar = window.darker(115) if dark else window.darker(106)
    hairline = QColor(text)
    hairline.setAlphaF(0.10)
    secondary = QColor(text)
    secondary.setAlphaF(0.55)
    highlight = palette.color(QPalette.ColorRole.Highlight)
    field = window.darker(118) if dark else palette.color(QPalette.ColorRole.Base)
    border = QColor(text)
    border.setAlphaF(0.16)

    def rgba(color: QColor) -> str:
        return f"rgba({color.red()},{color.green()},{color.blue()},{color.alphaF():.2f})"

    return f"""
        QWidget#page {{ background: {window.name()}; }}
        QListWidget#sidebar {{
            background: {sidebar.name()}; border: none; outline: none; padding: 10px 8px;
        }}
        QListWidget#sidebar::item {{ padding: 7px 10px; border-radius: 6px; margin: 1px 0; }}
        QListWidget#sidebar::item:selected {{ background: {highlight.name()}; color: white; }}
        QFrame#card {{ background: {card.name()}; border-radius: {_CARD_RADIUS}px; }}
        QFrame#hairline {{ background: {rgba(hairline)}; margin: 0 14px; }}
        QLabel#pageTitle {{ font-size: 20px; font-weight: 600; }}
        QLabel#section {{ font-size: 12px; font-weight: 600; color: {rgba(secondary)}; padding-left: 4px; }}
        QLabel#secondary {{ font-size: 11px; color: {rgba(secondary)}; }}
        QLabel#warning {{ font-size: 11px; color: #E8710A; }}
        QLineEdit, QPlainTextEdit {{
            background: {field.name()}; border: 1px solid {rgba(border)}; border-radius: 6px;
            padding: 5px 8px; selection-background-color: {highlight.name()};
        }}
        QLineEdit:focus, QPlainTextEdit:focus {{ border: 1px solid {highlight.name()}; }}
        QLineEdit:disabled, QPlainTextEdit:disabled {{ color: {rgba(secondary)}; }}
        QLabel#banner {{
            background: {highlight.name()}; color: white; padding: 10px 12px; border-radius: 8px;
        }}
    """


class SettingsDialog(QDialog):
    """Settings window: a sidebar of sections, each a page of grouped rows."""

    settings_saved = Signal(object)  # AppConfig
    check_updates_requested = Signal()
    install_update_requested = Signal(object)  # UpdateInfo

    def __init__(self, config: AppConfig, first_run: bool = False, parent=None) -> None:
        super().__init__(parent)
        from spkup import __version__
        self.setWindowTitle("spkup Settings")
        if is_macos():
            self.setWindowFlags(Qt.WindowType.Window)
        else:
            self.setModal(True)
        self.resize(780, 580)
        self.setMinimumSize(700, 480)
        self.setStyleSheet(_stylesheet(self.palette()))

        # Cancel discards draft settings. Confirmed removals update the shared lists immediately.
        self._config = dataclasses.replace(config)
        self._download_worker: _ModelDownloadWorker | None = None
        self._progress_dlg: QProgressDialog | None = None
        self._voice_list_worker: VoiceListWorker | None = None
        self._test_worker: _SpeechWorker | None = None
        self._elevenlabs_voices_loaded = False
        self._system_voices_loaded = False

        pages = [
            ("General", self._build_general_page(config)),
            ("Transcription", self._build_transcription_page(config, first_run)),
            ("Vocabulary", self._build_vocabulary_page(config)),
            ("AI Cleanup", self._build_cleanup_page(config)),
        ]
        if is_macos():
            pages.append(("Read Aloud", self._build_read_aloud_page(config)))
        pages.append(("About", self._build_about_page()))

        self._sidebar = QListWidget()
        self._sidebar.setObjectName("sidebar")
        self._sidebar.setFixedWidth(190)
        self._stack = QStackedWidget()
        for name, page in pages:
            self._sidebar.addItem(QListWidgetItem(name))
            self._stack.addWidget(page)
        self._sidebar.currentRowChanged.connect(self._stack.setCurrentIndex)
        # First run lands on the model, which must be downloaded before anything works.
        self._sidebar.setCurrentRow(1 if first_run else 0)

        footer = QWidget()
        footer_layout = QHBoxLayout(footer)
        footer_layout.setContentsMargins(_PAGE_MARGIN, 10, _PAGE_MARGIN, 14)
        footer_layout.addWidget(_secondary(f"spkup {__version__}", wrap=False))
        footer_layout.addStretch()
        cancel_btn = QPushButton("Cancel")
        cancel_btn.clicked.connect(self.reject)
        save_btn = QPushButton("Save")
        save_btn.setDefault(True)
        save_btn.clicked.connect(self._on_save)
        footer_layout.addWidget(cancel_btn)
        footer_layout.addWidget(save_btn)

        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(0)
        right_layout.addWidget(self._stack, 1)
        right_layout.addWidget(footer)

        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(self._sidebar)
        root.addWidget(right, 1)

    # ---------- Pages --------------------------------------------------------

    def _build_general_page(self, config: AppConfig) -> QScrollArea:
        self._hotkey_edit = HotkeyEdit(config.hotkey)
        self._hotkey_edit.setFixedWidth(200)
        self._hotkey_edit.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._hotkey_edit.hotkey_changed.connect(
            lambda v: setattr(self._config, "hotkey", v)
        )
        shortcut = _Card()
        shortcut.row(
            "Push-to-talk shortcut",
            self._hotkey_edit,
            "Hold to record, release to transcribe. Click the field, then press the keys.",
        )
        self._auto_paste_checkbox = QCheckBox()
        self._auto_paste_checkbox.setChecked(config.auto_paste and is_macos())
        self._auto_paste_checkbox.setEnabled(is_macos())
        self._auto_paste_checkbox.toggled.connect(
            lambda checked: setattr(self._config, "auto_paste", checked)
        )
        shortcut.row(
            "Paste into the focused app",
            self._auto_paste_checkbox,
            "Types the text where your cursor is. Needs the Accessibility permission."
            if is_macos()
            else "Available on macOS only. The text is copied to the clipboard.",
        )

        self._mic_combo = QComboBox()
        self._mic_combo.setFixedWidth(260)
        self._mic_combo.addItem("System default", None)
        current_mic = config.input_device
        selected_idx = 0
        for i, dev in enumerate(list_input_devices(), start=1):
            label = f"{dev['name']} ({dev['hostapi']})"
            if dev["is_default"]:
                label += "  • default"
            spec = spec_from_device(dev)
            self._mic_combo.addItem(label, spec)
            if (
                current_mic is not None
                and current_mic.get("name") == spec["name"]
                and current_mic.get("hostapi") == spec["hostapi"]
            ):
                selected_idx = i
        self._mic_combo.setCurrentIndex(selected_idx)
        self._mic_combo.currentIndexChanged.connect(
            lambda idx: setattr(
                self._config, "input_device", self._mic_combo.itemData(idx)
            )
        )

        self._mute_playback_checkbox = QCheckBox()
        self._mute_playback_checkbox.setChecked(config.mute_playback_while_recording)
        mute_description = "Silence other audio while you speak."
        if is_macos():
            mute_description = "Pause Apple Music and Spotify, and silence other audio, while you speak."
        if not supports_playback_mute():
            self._mute_playback_checkbox.setChecked(False)
            self._mute_playback_checkbox.setEnabled(False)
            mute_description = "Available on Windows and macOS only."
            self._config.mute_playback_while_recording = False
        self._mute_playback_checkbox.toggled.connect(
            lambda checked: setattr(self._config, "mute_playback_while_recording", checked)
        )
        audio = _Card()
        audio.row("Microphone", self._mic_combo)
        audio.row("Mute playback while recording", self._mute_playback_checkbox, mute_description)

        self._overlay_combo = QComboBox()
        self._overlay_combo.setFixedWidth(180)
        for value in (
            "bottom-center", "bottom-left", "bottom-right",
            "top-center", "top-left", "top-right",
        ):
            self._overlay_combo.addItem(value.replace("-", " ").capitalize(), value)
        self._overlay_combo.setCurrentIndex(
            max(0, self._overlay_combo.findData(config.overlay_position))
        )
        self._overlay_combo.currentIndexChanged.connect(
            lambda _i: setattr(self._config, "overlay_position", self._overlay_combo.currentData())
        )
        overlay = _Card()
        overlay.row(
            "Overlay position",
            self._overlay_combo,
            "Where the recording indicator appears when spkup cannot find the text cursor."
            if is_macos()
            else "Where the recording indicator appears on screen.",
        )

        # Not in AppConfig: the Run key or Login Items hold the real state.
        self._autostart_checkbox = QCheckBox()
        self._autostart_checkbox.toggled.connect(self._on_autostart_edited)
        self.sync_autostart()
        self._autostart_checkbox.setEnabled(autostart_available())
        startup = _Card()
        startup.row(
            "Start on login",
            self._autostart_checkbox,
            "Open spkup when you log in."
            if autostart_available()
            else "Available in the packaged app only.",
        )

        self._updates_checkbox = QCheckBox()
        self._updates_checkbox.setChecked(config.check_updates_on_startup)
        self._updates_checkbox.toggled.connect(
            lambda checked: setattr(self._config, "check_updates_on_startup", checked)
        )
        updates = _Card()
        updates.row(
            "Check for updates on startup",
            self._updates_checkbox,
            "spkup asks before downloading or installing anything.",
        )

        return _page(
            "General",
            _section("Shortcut"), shortcut,
            _section("Audio"), audio,
            _section("Appearance"), overlay,
            _section("Startup"), startup,
            _section("Updates"), updates,
        )

    def _build_transcription_page(self, config: AppConfig, first_run: bool) -> QScrollArea:
        items: list[QWidget] = []
        if first_run:
            banner = QLabel(
                "Welcome to spkup! Pick a Whisper model and click Download to get started."
            )
            banner.setObjectName("banner")
            banner.setWordWrap(True)
            items.append(banner)

        self._model_combo = QComboBox()
        self._model_combo.setFixedWidth(220)
        for m in _MODELS:
            badge = "✓" if is_downloaded(m) else "↓"
            size = format_model_size(m)
            suffix = f" ({size})" if size else ""
            self._model_combo.addItem(f"{badge}  {m}{suffix}", m)
        idx = _MODELS.index(config.model_size) if config.model_size in _MODELS else 0
        self._model_combo.setCurrentIndex(idx)
        self._model_combo.currentIndexChanged.connect(self._on_model_changed)

        self._download_btn = QPushButton("Download")
        self._download_btn.clicked.connect(self._on_download)
        self._download_btn.setVisible(not is_downloaded(config.model_size))
        self._download_btn.setToolTip(self._download_tooltip(config.model_size))

        self._delete_btn = QPushButton("Delete")
        self._delete_btn.clicked.connect(self._on_delete)
        self._delete_btn.setVisible(is_downloaded(config.model_size))
        self._delete_btn.setToolTip("Remove this model from the local cache to free disk space.")

        model_controls = QWidget()
        model_layout = QHBoxLayout(model_controls)
        model_layout.setContentsMargins(0, 0, 0, 0)
        model_layout.addWidget(self._model_combo)
        model_layout.addWidget(self._download_btn)
        model_layout.addWidget(self._delete_btn)

        model = _Card()
        model.row(
            "Whisper model",
            model_controls,
            "Larger models are more accurate and slower. ✓ means downloaded.",
        )

        self._device_combo = QComboBox(self)
        self._device_combo.setFixedWidth(120)
        self._device_combo.addItems(["cuda", "cpu"])
        if not _detect_cuda():
            items_model = cast(QStandardItemModel | None, self._device_combo.model())
            if items_model is not None:
                item = items_model.item(0)
                if item is not None:
                    item.setEnabled(False)
            self._device_combo.setCurrentText("cpu")
            self._config.device = "cpu"
        else:
            self._device_combo.setCurrentText(config.device)
        self._device_combo.currentTextChanged.connect(
            lambda v: setattr(self._config, "device", v)
        )

        self._compute_combo = QComboBox(self)
        self._compute_combo.setFixedWidth(120)
        self._compute_combo.addItems(["float16", "int8", "float32"])
        self._compute_combo.setCurrentText(config.compute_type)
        self._compute_combo.currentTextChanged.connect(
            lambda v: setattr(self._config, "compute_type", v)
        )

        # MLX always runs on the Apple GPU; device and compute type do not apply.
        if uses_mlx_engine():
            self._device_combo.hide()
            self._compute_combo.hide()
        else:
            model.row("Device", self._device_combo, "CUDA needs an NVIDIA GPU.")
            model.row("Compute type", self._compute_combo, "int8 uses the least memory.")

        self._idle_unload_combo = QComboBox()
        self._idle_unload_combo.setFixedWidth(140)
        minutes = sorted({0, 5, 10, 15, 30, 60, 120, 240, config.model_idle_unload_minutes})
        for value in minutes:
            self._idle_unload_combo.addItem("Never" if value == 0 else f"After {value} min", value)
        self._idle_unload_combo.setCurrentIndex(
            self._idle_unload_combo.findData(config.model_idle_unload_minutes)
        )
        self._idle_unload_combo.currentIndexChanged.connect(
            lambda _i: setattr(
                self._config,
                "model_idle_unload_minutes",
                self._idle_unload_combo.currentData(),
            )
        )
        memory = _Card()
        memory.row(
            "Unload model after inactivity",
            self._idle_unload_combo,
            "Frees memory when idle. The next dictation reloads it, which takes a few seconds.",
        )

        items += [_section("Model"), model, _section("Memory"), memory]
        return _page("Transcription", *items)

    def _build_vocabulary_page(self, config: AppConfig) -> QScrollArea:
        self._vocabulary_edit = QPlainTextEdit("\n".join(config.vocabulary))
        self._vocabulary_edit.setPlaceholderText("Tempobase\nspkup\nDiagnet")
        self._vocabulary_edit.setFixedHeight(120)

        self._replacements_edit = QPlainTextEdit(
            "\n".join(f"{source} -> {target}" for source, target in config.replacements.items())
        )
        self._replacements_edit.setPlaceholderText("temple base -> Tempobase\nspeak up -> spkup")
        self._replacements_edit.setFixedHeight(120)

        vocabulary = _Card()
        vocabulary.block(
            "Vocabulary",
            self._vocabulary_edit,
            "Names and terms Whisper should spell your way, one per line. "
            "It is a strong hint, not a guarantee.",
        )
        replacements = _Card()
        replacements.block(
            "Replacements",
            self._replacements_edit,
            "One “from -> to” rule per line. Applied last, ignoring case, whole words only.",
        )
        return _page("Vocabulary", vocabulary, replacements)

    def _build_cleanup_page(self, config: AppConfig) -> QScrollArea:
        self._post_processing_toggle = QCheckBox()
        self._post_processing_toggle.setChecked(config.post_processing_enabled)
        toggle = _Card()
        toggle.row(
            "Clean up with an LLM",
            self._post_processing_toggle,
            "A language model fixes errors, punctuation and casing and follows your "
            "instructions. If it fails, the raw text is copied and a notification says why.",
        )

        self._provider_combo = QComboBox()
        self._provider_combo.setFixedWidth(240)
        self._provider_combo.addItem("Local (Ollama, LM Studio)", "local")
        self._provider_combo.addItem("OpenAI Compatible API", "openai")
        self._provider_combo.setCurrentIndex(
            max(0, self._provider_combo.findData(config.post_processing_provider))
        )
        self._provider = self._provider_combo.currentData()
        self._provider_fields: dict[str, tuple[str, str, str]] = {}
        self._provider_combo.currentIndexChanged.connect(self._on_provider_changed)

        self._privacy_note = _linked_note("")
        self._privacy_note.setObjectName("warning")

        self._base_url_edit = QLineEdit(config.post_processing_base_url)
        self._base_url_edit.setFixedWidth(240)
        self._base_url_edit.textChanged.connect(self._update_provider_widgets)
        self._llm_model_edit = QLineEdit(config.post_processing_model)
        self._llm_model_edit.setFixedWidth(240)

        self._effort_combo = QComboBox()
        self._effort_combo.setFixedWidth(240)
        for label, value in (
            ("Off (fastest)", "none"),
            ("Low", "low"),
            ("Medium", "medium"),
            ("High", "high"),
            ("Model default (send nothing)", ""),
        ):
            self._effort_combo.addItem(label, value)
        self._effort_combo.setCurrentIndex(
            max(0, self._effort_combo.findData(config.post_processing_reasoning_effort))
        )

        self._api_key_edit = QLineEdit()
        self._api_key_edit.setFixedWidth(240)
        self._api_key_edit.setEchoMode(QLineEdit.EchoMode.Password)

        provider = _Card()
        provider_row = provider.row("Connection type", self._provider_combo)
        provider_row.layout().itemAt(0).layout().addWidget(self._privacy_note)
        provider.row("Base URL", self._base_url_edit)
        provider.row("Model", self._llm_model_edit)
        provider.row(
            "Thinking",
            self._effort_combo,
            "Off is fastest. Pick “Model default” if the model rejects the setting.",
        )
        self._api_key_row = provider.row(
            "API key", self._api_key_edit, "Kept in the system keychain, never in config files."
        )
        self._delete_openai_key_btn = QPushButton("Delete saved key…")
        self._delete_openai_key_btn.clicked.connect(self._delete_openai_key)
        self._delete_openai_key_row = provider.row("Saved API key", self._delete_openai_key_btn)

        self._instructions_edit = QPlainTextEdit(config.post_processing_instructions)
        self._instructions_edit.setPlaceholderText(
            "e.g. Use a formal tone. Format lists as bullets."
        )
        self._instructions_edit.setFixedHeight(120)
        instructions = _Card()
        instructions.block(
            "Instructions",
            self._instructions_edit,
            "Extra guidance for the model. Your vocabulary is always included.",
        )

        self._cleanup_details = (instructions,)
        self._post_processing_toggle.toggled.connect(self._update_cleanup_enabled)
        self._update_cleanup_enabled(config.post_processing_enabled)
        self._update_provider_widgets()

        return _page(
            "AI Cleanup",
            toggle,
            _section("Connection"), provider,
            _section("Prompt"), instructions,
        )

    def _build_read_aloud_page(self, config: AppConfig) -> QScrollArea:
        self._read_aloud_hotkey_edit = HotkeyEdit(config.read_aloud_hotkey)
        self._read_aloud_hotkey_edit.setFixedWidth(200)
        self._read_aloud_hotkey_edit.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._read_aloud_hotkey_edit.hotkey_changed.connect(
            lambda v: setattr(self._config, "read_aloud_hotkey", v)
        )
        shortcut = _Card()
        shortcut.row(
            "Read selection aloud",
            self._read_aloud_hotkey_edit,
            "Press to read the selected text. Press again or Esc to stop. "
            "A new shortcut takes effect after restarting spkup.",
        )

        self._elevenlabs_key_edit = QLineEdit()
        self._elevenlabs_key_edit.setFixedWidth(240)
        self._elevenlabs_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        # Existence only: reading the value would ask for the Keychain password.
        accounts = elevenlabs_key_accounts(config)
        stored = any(has_secret(KEYRING_SERVICE, account, usable_only=True) for account in accounts)
        self._elevenlabs_key_stored = stored
        self._elevenlabs_key_edit.setPlaceholderText(
            "Stored in the system keychain. Leave blank to keep it."
            if stored
            else "Paste your ElevenLabs API key"
        )
        voice = _Card()
        self._system_voice_only = QCheckBox()
        self._system_voice_only.setChecked(config.read_aloud_use_system_voice)
        system_only_row = voice.row(
            "Use system voice only", self._system_voice_only,
            "Read locally and keep your ElevenLabs key for later.",
        )
        system_only_row.layout().itemAt(0).layout().addWidget(_linked_note(
            "When ElevenLabs is used, selected text is sent to ElevenLabs. " + _PRIVACY_LINK
        ))
        voice.row(
            "ElevenLabs API key",
            self._elevenlabs_key_edit,
            "Without a key or internet, the system voice reads it.",
        )
        self._delete_elevenlabs_key_btn = QPushButton("Delete saved key…")
        self._delete_elevenlabs_key_btn.setEnabled(
            self._can_delete_key(ELEVENLABS_KEYRING_USERNAME)
        )
        self._delete_elevenlabs_key_btn.clicked.connect(self._delete_elevenlabs_key)
        voice.row("Saved ElevenLabs key", self._delete_elevenlabs_key_btn)

        # Only the saved voice until the user opens the list: fetching needs the key.
        self._elevenlabs_voice_combo = _LazyComboBox()
        self._elevenlabs_voice_combo.setAccessibleName("ElevenLabs voice")
        self._elevenlabs_voice_combo.setFixedWidth(240)
        self._elevenlabs_voice_combo.addItem(
            config.read_aloud_elevenlabs_voice_name or config.read_aloud_elevenlabs_voice_id,
            config.read_aloud_elevenlabs_voice_id,
        )
        self._elevenlabs_voice_combo.about_to_show.connect(self._load_elevenlabs_voices)
        self._elevenlabs_voice_combo.currentIndexChanged.connect(self._on_elevenlabs_voice_changed)
        self._elevenlabs_voice_combo.setDisabled(config.read_aloud_use_system_voice)
        self._system_voice_only.toggled.connect(self._elevenlabs_voice_combo.setDisabled)
        self._system_voice_only.toggled.connect(
            lambda checked: setattr(self._config, "read_aloud_use_system_voice", checked)
        )
        voice.row(
            "ElevenLabs voice", self._elevenlabs_voice_combo,
            "Portuguese voices first when identified in your account.",
        )

        self._language_combo = QComboBox()
        for code, (name, _) in READING_LANGUAGES.items():
            self._language_combo.addItem(name, code)
        index = self._language_combo.findData(config.read_aloud_language)
        self._language_combo.setCurrentIndex(max(0, index))
        self._language_combo.currentIndexChanged.connect(
            lambda _: setattr(self._config, "read_aloud_language", self._language_combo.currentData())
        )
        self._stability_combo = QComboBox()
        self._stability_combo.addItem("Voice default", None)
        for label, value in (("Expressive", 0.0), ("Balanced", 0.5), ("Steady", 1.0)):
            self._stability_combo.addItem(label, value)
        stability = reading_stability(config)
        index = self._stability_combo.findData(stability)
        if stability is not None and index < 0:
            index = self._stability_combo.count()
            self._stability_combo.addItem(f"{stability:g}", stability)
        self._stability_combo.setCurrentIndex(max(0, index))
        self._stability_combo.currentIndexChanged.connect(
            lambda _: setattr(self._config, "read_aloud_stability", self._stability_combo.currentData())
        )
        for title, combo, hint in (
            ("Reading language", self._language_combo, "ElevenLabs only. Choose the language of your text."),
            ("Stability", self._stability_combo, "Higher stability reduces variation in delivery."),
        ):
            combo.setFixedWidth(240)
            combo.setAccessibleName(title)
            combo.setDisabled(config.read_aloud_use_system_voice)
            self._system_voice_only.toggled.connect(combo.setDisabled)
            voice.row(title, combo, hint)

        self._system_voice_combo = _LazyComboBox()
        self._system_voice_combo.setFixedWidth(240)
        self._system_voice_combo.addItem(config.read_aloud_system_voice)
        self._system_voice_combo.about_to_show.connect(self._load_system_voices)
        self._system_voice_combo.currentTextChanged.connect(
            lambda v: setattr(self._config, "read_aloud_system_voice", v)
        )
        voice.row(
            "System voice",
            self._system_voice_combo,
            "Portuguese (Brazil) voices installed on this Mac. Add more in System Settings → "
            "Accessibility → Spoken Content → System voice → Manage Voices.",
        )

        self._speed_combo = QComboBox()
        self._speed_combo.setAccessibleName("Speed")
        self._speed_combo.setFixedWidth(240)
        steps = round((SPEED_MAX - SPEED_MIN) * 10)
        for speed in (round(SPEED_MIN + step / 10, 1) for step in range(steps + 1)):
            self._speed_combo.addItem(f"{speed:.1f}×" + (" (normal)" if speed == 1.0 else ""), speed)
        speed = reading_speed(config)
        index = self._speed_combo.findData(speed)
        if index < 0:
            index = self._speed_combo.count()
            self._speed_combo.addItem(f"{speed:g}×", speed)
        self._speed_combo.setCurrentIndex(index)
        self._speed_combo.currentIndexChanged.connect(
            lambda _i: setattr(self._config, "read_aloud_speed", self._speed_combo.currentData())
        )
        self._model_label = _secondary("")
        speed_row = voice.row("Speed", self._speed_combo)
        speed_row.layout().itemAt(0).layout().addWidget(self._model_label)
        self._speed_combo.currentIndexChanged.connect(self._update_reading_model)
        self._system_voice_only.toggled.connect(self._update_reading_model)
        self._elevenlabs_key_edit.textChanged.connect(self._update_reading_model)
        self._update_reading_model()

        self._test_voice_btn = QPushButton("Test voice")
        self._test_voice_btn.clicked.connect(self._on_test_voice)
        self._voice_status = _secondary("")
        test_row = voice.row(
            "Test", self._test_voice_btn, "Reads a short sentence with the settings above."
        )
        test_row.layout().itemAt(0).layout().addWidget(self._voice_status)
        return _page(
            "Read Aloud",
            _section("Shortcut"), shortcut,
            _section("Voice"), voice,
        )

    def _update_reading_model(self) -> None:
        has_key = self._elevenlabs_key_stored or self._elevenlabs_key_edit.text().strip()
        if self._system_voice_only.isChecked() or not has_key:
            label = "macOS system voice"
        elif self._speed_combo.currentData() == 1.0:
            label = "ElevenLabs v4 Turbo at 1×"
        else:
            label = "ElevenLabs Flash v2.5 for custom speed"
        self._model_label.setText(label)
        self._speed_combo.setAccessibleDescription(label)

    def _build_about_page(self) -> QScrollArea:
        from spkup import __version__

        self._available_update: UpdateInfo | None = None
        self._update_status_label = QLabel()
        self._release_notes_label = QLabel()
        self._release_notes_label.setOpenExternalLinks(True)
        self._check_updates_btn = QPushButton("Check now")
        self._check_updates_btn.clicked.connect(self._on_check_updates)
        self._install_update_btn = QPushButton("Update")
        self._install_update_btn.clicked.connect(
            lambda: self.install_update_requested.emit(self._available_update)
        )
        buttons = QWidget()
        buttons_layout = QHBoxLayout(buttons)
        buttons_layout.setContentsMargins(0, 0, 0, 0)
        buttons_layout.addWidget(self._check_updates_btn)
        buttons_layout.addWidget(self._install_update_btn)

        about = _Card()
        about.row("Current version", QLabel(__version__))
        about.row("Available version", self._update_status_label)
        about.row("Release notes", self._release_notes_label)
        about.row("Privacy & terms", _linked_note(
            f"{_PRIVACY_LINK} · {_TERMS_LINK} (Portuguese)"
        ))
        about.row(
            "Software update",
            buttons,
            "spkup asks before installing, then restarts on the new version."
            if can_auto_apply_update()
            else "Install updates from the release page. Automatic install needs the packaged app.",
        )
        self.show_update_status(None, "Not checked yet")
        return _page("About", about)

    def sync_autostart(self) -> None:
        self._autostart_checkbox.setChecked(is_autostart_enabled())
        self._autostart_edited = False

    def _on_autostart_edited(self) -> None:
        self._autostart_edited = True

    def select_microphone(self, spec: dict | None) -> None:
        # The tray may have discovered a new input since this window opened.
        index = self._mic_combo.findData(spec) if spec is not None else 0
        if index < 0 and spec is not None:
            index = self._mic_combo.count()
            self._mic_combo.addItem(f"{spec['name']} ({spec['hostapi']})", spec)
        self._mic_combo.setCurrentIndex(index)
        self._config.input_device = spec

    def show_update_status(self, update: UpdateInfo | None, text: str) -> None:
        """Show the latest update check result on the About page."""
        from spkup import __version__

        self._available_update = update
        self._update_status_label.setText(text)
        version = update.version if update else __version__
        url = (update.html_url if update else "") or f"{RELEASES_PAGE_URL}/tag/v{version}"
        self._release_notes_label.setText(f'<a href="{url}">spkup {version}</a>')
        self._check_updates_btn.setEnabled(True)
        self._install_update_btn.setEnabled(update is not None and can_auto_apply_update())

    # ---------- Slots --------------------------------------------------------

    def done(self, a0: int) -> None:
        if self._progress_dlg is not None:
            self._progress_dlg.reject()
        # setText also resets the line edit's undo history.
        self._api_key_edit.setText("")
        if hasattr(self, "_elevenlabs_key_edit"):
            self._elevenlabs_key_edit.setText("")
        super().done(a0)

    def dispose(self) -> None:
        """Drop UI callbacks and let pending requests finish outside this dialog."""
        if self._test_worker is not None:
            preview = self._test_worker
            preview.notice.disconnect(self._voice_status.setText)
            preview.finished.disconnect(self._on_voice_test_finished)
            preview.stop()
            settings_workers().retain(preview)
            self._test_worker = None
        if self._voice_list_worker is not None:
            voices = self._voice_list_worker
            voices.loaded.disconnect(self._on_elevenlabs_voices_loaded)
            voices.failed.disconnect(self._on_voice_list_failed)
            voices.requestInterruption()
            settings_workers().retain(voices)
            self._voice_list_worker = None
        self.deleteLater()

    def _elevenlabs_key(self) -> str | None:
        """Typed key, else the stored one. Reads the Keychain, so call it only on a user action."""
        typed = self._elevenlabs_key_edit.text().strip()
        if typed:
            return typed
        accounts = elevenlabs_key_accounts(self._config)
        if not any(has_secret(KEYRING_SERVICE, account) for account in accounts):
            return None
        return get_first_secret(KEYRING_SERVICE, accounts)

    def _load_elevenlabs_voices(self) -> None:
        worker = self._voice_list_worker
        if self._elevenlabs_voices_loaded or (worker is not None and worker.isRunning()):
            return
        try:
            api_key = self._elevenlabs_key()
        except Exception:
            self._voice_status.setText("Could not read the ElevenLabs key. Enter it again above.")
            return
        if not api_key:
            self._voice_status.setText("Add an ElevenLabs API key to list your voices.")
            return
        self._voice_status.setText("Loading ElevenLabs voices…")
        self._voice_list_worker = VoiceListWorker(api_key)
        self._voice_list_worker.loaded.connect(self._on_elevenlabs_voices_loaded)
        self._voice_list_worker.failed.connect(self._on_voice_list_failed)
        self._voice_list_worker.start()

    def _on_voice_list_failed(self, msg: str) -> None:
        self._voice_status.setText(f"Could not load ElevenLabs voices: {msg}")

    def _on_elevenlabs_voices_loaded(self, voices: list) -> None:
        combo = self._elevenlabs_voice_combo
        current = AccountVoice(
            combo.currentData(), self._config.read_aloud_elevenlabs_voice_name or combo.currentData()
        )
        default = AccountVoice(
            AppConfig.read_aloud_elevenlabs_voice_id, AppConfig.read_aloud_elevenlabs_voice_name
        )
        entries = list(voices)
        # Keep the saved voice and Fernanda even when the account list lacks them (library voices).
        for extra in (current, default):
            if not any(v.voice_id == extra.voice_id for v in entries):
                entries.insert(0, extra)
        combo.blockSignals(True)
        combo.clear()
        for entry in sorted(entries, key=lambda v: not v.portuguese):
            combo.addItem(entry.label, entry.voice_id)
            combo.setItemData(combo.count() - 1, entry.name, Qt.ItemDataRole.UserRole + 1)
        combo.setCurrentIndex(combo.findData(current.voice_id))
        combo.blockSignals(False)
        self._elevenlabs_voices_loaded = True
        self._voice_status.setText("")

    def _on_elevenlabs_voice_changed(self, _index: int) -> None:
        self._config.read_aloud_elevenlabs_voice_id = self._elevenlabs_voice_combo.currentData()
        self._config.read_aloud_elevenlabs_voice_name = self._elevenlabs_voice_combo.currentData(
            Qt.ItemDataRole.UserRole + 1
        )

    def _load_system_voices(self) -> None:
        if self._system_voices_loaded:
            return
        combo = self._system_voice_combo
        current = combo.currentText()
        voices = list_system_voices()
        combo.blockSignals(True)
        combo.clear()
        combo.addItems(voices if current in voices else [current, *voices])
        combo.setCurrentText(current)
        combo.blockSignals(False)
        self._system_voices_loaded = bool(voices)

    def _on_test_voice(self) -> None:
        worker = self._test_worker
        if worker is not None and worker.isRunning():
            worker.stop()
            return
        try:
            api_key = None if self._system_voice_only.isChecked() else self._elevenlabs_key()
        except Exception:
            self._voice_status.setText("Could not read the ElevenLabs key. Enter it again above.")
            api_key = None
        self._test_worker = _SpeechWorker(
            READING_LANGUAGES[self._language_combo.currentData() if api_key else "pt"][1],
            api_key, time.monotonic(), dataclasses.replace(self._config)
        )
        self._test_worker.notice.connect(self._voice_status.setText)
        self._test_worker.finished.connect(self._on_voice_test_finished)
        self._test_voice_btn.setText("Stop")
        self._test_worker.start()

    def _on_voice_test_finished(self) -> None:
        self._test_voice_btn.setText("Test voice")

    def _on_check_updates(self) -> None:
        self._update_status_label.setText("Checking…")
        self._check_updates_btn.setEnabled(False)
        self.check_updates_requested.emit()


    def _update_cleanup_enabled(self, enabled: bool) -> None:
        for card in self._cleanup_details:
            card.setEnabled(enabled)

    def _on_model_changed(self, index: int) -> None:
        model_size = self._model_combo.currentData()
        self._config.model_size = model_size
        downloaded = is_downloaded(model_size)
        self._download_btn.setVisible(not downloaded)
        self._download_btn.setToolTip(self._download_tooltip(model_size))
        self._delete_btn.setVisible(downloaded)

    def _download_tooltip(self, model_size: str) -> str:
        size = format_model_size(model_size)
        if size:
            return f"Download the {model_size} model ({size})."
        return f"Download the {model_size} model."

    def _set_combo_badge(self, model_size: str, badge: str) -> None:
        """Update the currently selected combo row with a new badge prefix."""
        idx = self._model_combo.currentIndex()
        size = format_model_size(model_size)
        suffix = f" ({size})" if size else ""
        self._model_combo.setItemText(idx, f"{badge}  {model_size}{suffix}")

    def _on_download(self) -> None:
        if self._download_worker is not None or settings_workers().download_pending():
            return
        model_size = self._model_combo.currentData()

        size_hint = format_model_size(model_size)
        label = (
            f"Downloading {model_size}"
            + (f" ({size_hint})" if size_hint else "")
            + "…\nThis can take a while."
        )
        # Indeterminate busy indicator: huggingface_hub does not expose a
        # byte-level progress callback that works in the windowed build,
        # and file-by-file jumps stall on the big model file. A marquee
        # bar is a more honest signal that work is ongoing.
        self._progress_dlg = QProgressDialog(label, "Cancel", 0, 0, self)
        self._progress_dlg.setWindowModality(Qt.WindowModality.WindowModal)
        self._progress_dlg.setMinimumDuration(0)

        self._download_worker = _ModelDownloadWorker(model_size)
        self._download_worker.download_succeeded.connect(self._on_download_done)
        self._download_worker.error.connect(self._on_download_error)
        self._download_worker.start()
        settings_workers().retain(self._download_worker)
        try:
            self._progress_dlg.exec()
        finally:
            worker = self._download_worker
            worker.download_succeeded.disconnect(self._on_download_done)
            worker.error.disconnect(self._on_download_error)
            if self._progress_dlg.wasCanceled() and worker.isRunning():
                # Even requesting termination can block in native code.
                threading.Thread(target=worker.terminate, daemon=True).start()
            self._download_worker = None
            self._progress_dlg.deleteLater()
            self._progress_dlg = None

    def _on_download_done(self) -> None:
        if self.sender() is not self._download_worker or self._progress_dlg is None:
            return
        self._progress_dlg.accept()
        model_size = self._model_combo.currentData()
        self._set_combo_badge(model_size, "✓")
        self._download_btn.setVisible(False)
        self._delete_btn.setVisible(True)

    def _on_download_error(self, msg: str) -> None:
        if self.sender() is not self._download_worker or self._progress_dlg is None:
            return
        self._progress_dlg.reject()
        QMessageBox.critical(self, "Download failed", msg)

    def _on_delete(self) -> None:
        model_size = self._model_combo.currentData()
        if not is_downloaded(model_size):
            self._download_btn.setVisible(True)
            self._delete_btn.setVisible(False)
            return

        size_hint = format_model_size(model_size)
        detail = (
            f"Remove the {model_size} model"
            + (f" ({size_hint})" if size_hint else "")
            + " from the local cache?\n\n"
            "You can download it again later from this dialog."
        )
        reply = QMessageBox.question(
            self,
            "Delete model",
            detail,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        try:
            delete_model(model_size)
        except (OSError, ValueError) as exc:
            QMessageBox.critical(self, "Delete failed", str(exc))
            return

        self._set_combo_badge(model_size, "↓")
        self._download_btn.setVisible(True)
        self._download_btn.setToolTip(self._download_tooltip(model_size))
        self._delete_btn.setVisible(False)

    def _is_openai(self) -> bool:
        return self._provider_combo.currentData() == "openai"

    def _on_provider_changed(self, _index: int) -> None:
        # Each provider keeps what the user typed, so flipping back and forth loses nothing.
        self._provider_fields[self._provider] = (
            self._base_url_edit.text(),
            self._llm_model_edit.text(),
            self._effort_combo.currentData(),
        )
        self._provider = self._provider_combo.currentData()
        defaults = {
            "local": (
                AppConfig.post_processing_base_url,
                AppConfig.post_processing_model,
                AppConfig.post_processing_reasoning_effort,
            ),
            # Leave reasoning effort unset for compatibility with configured API services.
            "openai": (OPENAI_BASE_URL, "", ""),
        }
        base_url, model, effort = self._provider_fields.get(
            self._provider, defaults[self._provider]
        )
        self._base_url_edit.setText(base_url)
        self._llm_model_edit.setText(model)
        self._effort_combo.setCurrentIndex(self._effort_combo.findData(effort))
        self._update_provider_widgets()

    def _update_provider_widgets(self) -> None:
        openai = self._is_openai()
        try:
            base_url = normalize_base_url(self._base_url_edit.text())
        except ValueError:
            base_url = ""
        remote = bool(base_url) and not loopback_base_url(base_url)
        note = "Transcribed text is sent to the service at the Base URL."
        if remote:
            note += " The text leaves this device."
            if base_url.startswith("http://"):
                note += " This HTTP connection is unencrypted."
        self._privacy_note.setText(f"{note} {_PRIVACY_LINK}")
        self._privacy_note.setVisible(openai or remote)
        for widget in (self._api_key_row, self._api_key_edit, self._delete_openai_key_row):
            widget.setVisible(openai)
        self._llm_model_edit.setPlaceholderText("Model name for this service" if openai else "")
        if not openai:
            return
        stored = base_url and any(
            has_secret(KEYRING_SERVICE, account, usable_only=True)
            for account in openai_key_accounts(self._config, base_url)
        )
        self._delete_openai_key_btn.setEnabled(self._can_delete_key(KEYRING_USERNAME))
        self._api_key_edit.setPlaceholderText(
            "Stored in the system keychain. Leave blank to keep it."
            if stored
            else "Enter the API key for this service"
        )

    def _has_openai_key(self, base_url: str) -> bool:
        return any(
            has_secret(KEYRING_SERVICE, account)
            for account in openai_key_accounts(self._config, base_url)
        )

    def _unbound_legacy_key(self) -> bool:
        return (
            not self._config.post_processing_approved_url
            and KEYRING_USERNAME not in self._config.retired_key_accounts
            and (preferred_account(KEYRING_USERNAME) != KEYRING_USERNAME
                 or not self._config.post_processing_key_url)
            and has_secret(KEYRING_SERVICE, KEYRING_USERNAME)
        )

    def _can_delete_key(self, account: str) -> bool:
        active = api_key_accounts(KEYRING_SERVICE, account, self._config.retired_key_accounts)
        for name in (preferred_account(account), account):
            if name in active and has_secret(KEYRING_SERVICE, name):
                return True
            if name in self._config.pending_key_deletions and has_secret(
                KEYRING_SERVICE, name, check_storage=True
            ):
                return True
        return False

    def _confirm_delete_key(self, account: str, description: str) -> bool:
        if QMessageBox.question(
            self, "Delete saved API key?", f"Delete {description} from the system keychain now?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        ) != QMessageBox.StandardButton.Yes:
            return False
        preferred = preferred_account(account)
        accounts = (account, preferred)
        if preferred != account:
            try:
                retire_key_accounts(self._config, accounts)
            except (OSError, ValueError):
                QMessageBox.warning(
                    self, "Key not deleted",
                    "spkup could not save the removal request. Check disk space and try again.",
                )
                return False
        try:
            remaining = remove_api_secret(KEYRING_SERVICE, account)
        except Exception:
            QMessageBox.warning(self, "Key not deleted", "The system keychain refused the deletion.")
            return False
        if preferred != account:
            cleared_accounts = tuple(name for name in accounts if remaining.get(name, True))
            if cleared_accounts:
                try:
                    retire_key_accounts(self._config, accounts, cleared=cleared_accounts)
                except (OSError, ValueError):
                    QMessageBox.warning(
                        self, "Removal status not saved",
                        "spkup stopped using the key. Try deleting it again to update its status.",
                    )
        if remaining:
            details = []
            for name, cleared in remaining.items():
                status = (
                    "The key was erased. Only an empty entry remains."
                    if cleared else "The key may still be stored. spkup could not verify removal."
                )
                details.append(f"{name} — {status}")
            QMessageBox.warning(
                self,
                "Keychain entry remains",
                "spkup stopped using the key. macOS refused to delete these entries. "
                f"In Keychain Access, find the item “{KEYRING_SERVICE}” and delete the "
                "following accounts:\n\n" + "\n".join(details),
            )
        return True

    def _delete_openai_key(self) -> None:
        if self._confirm_delete_key(KEYRING_USERNAME, "the OpenAI-compatible API key"):
            self._api_key_edit.clear()
            self._post_processing_toggle.setChecked(False)
        self._update_provider_widgets()

    def _delete_elevenlabs_key(self) -> None:
        if self._confirm_delete_key(ELEVENLABS_KEYRING_USERNAME, "the ElevenLabs API key"):
            self._elevenlabs_key_stored = False
            self._elevenlabs_key_edit.clear()
            self._update_reading_model()
            self._elevenlabs_key_edit.setPlaceholderText("Paste your ElevenLabs API key")
            self._delete_elevenlabs_key_btn.setEnabled(
                self._can_delete_key(ELEVENLABS_KEYRING_USERNAME)
            )
            self._elevenlabs_voices_loaded = False

    def _prepare_openai_key(self, base_url: str, typed_key: str) -> str | None:
        """Return a key to write, an empty string to keep the key, or None to cancel."""
        if not typed_key:
            if not self._post_processing_toggle.isChecked() or self._has_openai_key(base_url):
                return ""
            previous_url = ""
            for candidate in (
                self._config.post_processing_key_url, self._config.post_processing_approved_url,
            ):
                try:
                    old_url = normalize_base_url(candidate)
                except ValueError:
                    continue
                if self._has_openai_key(old_url):
                    previous_url = old_url
                    break
            unbound = self._unbound_legacy_key()
            if not previous_url and not unbound:
                QMessageBox.warning(
                    self, "API key missing",
                    "Enter the API key for the configured service, or turn post-processing off.",
                )
                return None
            if QMessageBox.question(
                self, "Use saved key at this Base URL?",
                f"<p>Previous Base URL: {html.escape(previous_url or 'Unknown')}<br>"
                f"New Base URL: <b>{html.escape(base_url)}</b></p>"
                "Send the saved API key and your transcribed text to the new service?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            ) != QMessageBox.StandardButton.Yes:
                return None
            if not previous_url:
                self._config.post_processing_approved_url = base_url
                return ""
            try:
                typed_key = get_openai_key(self._config, previous_url)
            except Exception:
                QMessageBox.warning(
                    self, "API key unavailable", "Could not read the saved key. Enter it again."
                )
                return None
            if not typed_key:
                QMessageBox.warning(self, "API key missing", "Enter the API key for this service.")
                return None
        return pack_openai_key(base_url, typed_key)

    def _save_key(self, account: str, description: str, value: str) -> bool:
        try:
            verified = save_api_secret(KEYRING_SERVICE, account, value)
        except Exception:
            QMessageBox.warning(self, "API key not saved", "The system keychain refused the write.")
            return False
        preferred = preferred_account(account)
        if not verified:
            # An unverified write might have replaced a previously confirmed marker.
            if (
                preferred in self._config.retired_key_accounts
                and preferred not in self._config.pending_key_deletions
            ):
                self._config.pending_key_deletions.append(preferred)
            QMessageBox.warning(
                self, "API key available for this session only",
                f"spkup could not verify the saved {description} in the Keychain. "
                "This key will be used until you quit spkup. If this keeps happening, "
                f"delete the “{KEYRING_SERVICE}” item with account {preferred} "
                "in Keychain Access and enter the key again.",
            )
        else:
            self._config.retired_key_accounts = [
                retired for retired in self._config.retired_key_accounts if retired != preferred
            ]
            self._config.pending_key_deletions = [
                name for name in self._config.pending_key_deletions if name != preferred
            ]
        return True

    def _on_save(self) -> None:
        if is_macos() and parse_hotkey(self._config.read_aloud_hotkey) == parse_hotkey(
            self._config.hotkey
        ):
            QMessageBox.warning(
                self,
                "Shortcut already in use",
                "The read-aloud shortcut must differ from the push-to-talk shortcut.",
            )
            return
        if self._post_processing_toggle.isChecked() and not (
            self._base_url_edit.text().strip() and self._llm_model_edit.text().strip()
        ):
            QMessageBox.warning(
                self,
                "Post-processing incomplete",
                "Fill in the base URL and the model, or turn post-processing off.",
            )
            return
        base_url = self._base_url_edit.text().strip()
        api_key = self._api_key_edit.text().strip()
        if self._post_processing_toggle.isChecked() or (self._is_openai() and api_key):
            try:
                base_url = normalize_base_url(base_url)
            except ValueError:
                QMessageBox.warning(self, "Invalid Base URL", "Enter a valid HTTP or HTTPS Base URL.")
                return
        prepared_key = self._prepare_openai_key(base_url, api_key) if self._is_openai() else ""
        if prepared_key is None:
            return
        self._config.vocabulary = [
            term.strip()
            for term in self._vocabulary_edit.toPlainText().splitlines()
            if term.strip()
        ]
        self._config.replacements = parse_replacements(
            self._replacements_edit.toPlainText()
        )
        self._config.post_processing_enabled = self._post_processing_toggle.isChecked()
        self._config.post_processing_provider = self._provider_combo.currentData()
        self._config.post_processing_base_url = base_url
        self._config.post_processing_model = self._llm_model_edit.text().strip()
        self._config.post_processing_reasoning_effort = self._effort_combo.currentData()
        self._config.post_processing_instructions = (
            self._instructions_edit.toPlainText().strip()
        )
        elevenlabs_key = (
            self._elevenlabs_key_edit.text().strip() if is_macos() else ""
        )
        autostart = self._autostart_checkbox.isChecked()
        # macOS can approve a pending login item after the last menu sync.
        apply_autostart = not is_macos() or self._autostart_edited
        if apply_autostart and autostart_available() and autostart != is_autostart_enabled():
            try:
                if autostart:
                    enable_autostart()
                else:
                    disable_autostart()
            except Exception as exc:
                QMessageBox.warning(self, "Start on login not changed", str(exc))
                return
        if len(", ".join(self._config.vocabulary)) > VOCABULARY_PROMPT_MAX_CHARS:
            message = (
                f"Only the first {VOCABULARY_PROMPT_MAX_CHARS} characters of the vocabulary "
                "reach Whisper."
            )
            if self._config.post_processing_enabled:
                message += " The LLM still gets every term."
            QMessageBox.information(self, "Vocabulary too long", message)
        if prepared_key:
            if not self._save_key(KEYRING_USERNAME, "OpenAI-compatible API key", prepared_key):
                return
            self._config.post_processing_key_url = base_url
            if preferred_account(KEYRING_USERNAME) == KEYRING_USERNAME:
                self._config.post_processing_approved_url = ""
        if elevenlabs_key and not self._save_key(
            ELEVENLABS_KEYRING_USERNAME, "ElevenLabs API key", elevenlabs_key
        ):
            return
        try:
            save(self._config)
        except OSError:
            QMessageBox.warning(
                self, "Settings not saved",
                "spkup could not write the settings file. API keys may already have changed. "
                "Check disk space and permissions, then click Save again.",
            )
            return
        self.settings_saved.emit(self._config)
        self.accept()

