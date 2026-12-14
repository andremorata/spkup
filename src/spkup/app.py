import dataclasses
import logging
import os
import sys
import threading
import time
from pathlib import Path
from typing import cast

from PySide6.QtCore import Qt, QRectF, QTimer, QObject, QUrl, Signal
from PySide6.QtGui import QAction, QActionGroup, QColor, QDesktopServices, QIcon, QKeySequence, QPainter, QPixmap
from PySide6.QtWidgets import QApplication, QDialog, QMenu, QMenuBar, QMessageBox, QSystemTrayIcon

from spkup.accessibility import (
    focused_text_rect,
    frontmost_app,
    is_accessibility_trusted,
    is_input_monitoring_trusted,
    open_accessibility_settings,
    open_input_monitoring_settings,
    reactivate_if_needed,
    request_accessibility_trust,
    request_input_monitoring_trust,
)
from spkup.audio_devices import describe as describe_device
from spkup.audio_devices import list_input_devices, resolve_device, spec_from_device
from spkup.autostart import (
    autostart_available,
    disable_autostart,
    enable_autostart,
    is_autostart_enabled,
)
from spkup.clipboard import copy_to_clipboard, modifier_keys_held, paste_clipboard
from spkup.config import AppConfig, CONFIG_PATH, load, save
from spkup.hotkey import HotkeyListener
from spkup.model_manager import is_downloaded
from spkup.overlay import OverlayState, OverlayWidget, format_hotkey
from spkup.platform_support import is_macos, supports_playback_mute
from spkup.playback_mute import PlaybackMuteController
from spkup.read_aloud import ReadAloud
from spkup.recorder import AudioRecorder
from spkup.settings_workers import settings_workers
from spkup.sound_cues import play_cue
from spkup.transcription_history import TranscriptionHistory
from spkup.transcription_history_window import TranscriptionHistoryWindow
from spkup.transcriber import Transcriber
from spkup.update_checker import UpdateCheckWorker, UpdateInfo
from spkup.updater import (
    UpdateApplyError,
    UpdateDownloadWorker,
    can_auto_apply_update,
    launch_staged_update,
    mark_update_started,
    needs_manual_install,
)

_log = logging.getLogger(__name__)

# Minimum recording length (seconds) above which an empty transcription is
# treated as a likely mic problem and surfaced to the user. Shorter empties
# are silently ignored so accidental hotkey taps do not spam warnings.
EMPTY_WARNING_THRESHOLD_S = 5.0
RECORDING_COUNTDOWN_INTERVAL_MS = 100
# How long auto-paste waits for the hotkey's modifiers to be released.
PASTE_MODIFIER_WAIT_S = 1.0
TRIGGER_SUPPRESSION_WINDOW_S = 1.0


_TRAY_BARS = (0.30, 0.58, 1.0, 0.72, 0.42)  # same silhouette as the app icon
_RECORDING_RED = "#FF453A"
_APP_ICON_PATH = Path(__file__).with_name("resources") / "icon.png"


def _make_tray_icon(color: str | None = None) -> QIcon:
    """Draw the waveform glyph for the menu bar / system tray.

    With no *color* it is a template image on macOS, which the system tints for
    light and dark menu bars, and white on Windows. Pass a color for the
    recording state.
    """
    template = color is None and is_macos()
    c = QColor("#000000" if template else (color or "#ffffff"))
    icon = QIcon()
    for px in (22, 44):  # 1x and 2x of the 22 pt menu-bar slot
        pm = QPixmap(px, px)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(c)
        s = px / 22
        bar_w, gap, height = 2.2 * s, 1.6 * s, 15 * s
        x = (px - (len(_TRAY_BARS) * (bar_w + gap) - gap)) / 2
        for h in _TRAY_BARS:
            bh = max(bar_w, height * h)
            p.drawRoundedRect(QRectF(x, (px - bh) / 2, bar_w, bh), bar_w / 2, bar_w / 2)
            x += bar_w + gap
        p.end()
        icon.addPixmap(pm)
    icon.setIsMask(template)
    return icon


def _set_dock_visible(visible: bool) -> None:
    if QApplication.platformName() != "cocoa":
        return
    from AppKit import (
        NSApplication,
        NSApplicationActivationPolicyAccessory,
        NSApplicationActivationPolicyRegular,
    )

    app = NSApplication.sharedApplication()
    policy = NSApplicationActivationPolicyRegular if visible else NSApplicationActivationPolicyAccessory
    if app.activationPolicy() != policy:
        app.setActivationPolicy_(policy)


def _mac_menu_bar() -> QMenuBar:
    def edit_field(name: str) -> None:
        command = getattr(QApplication.focusWidget(), name, None)
        if command is not None:
            command()

    # A parentless menu bar serves both windows. Qt supplies the application menu and Cmd+Q.
    bar = QMenuBar()
    edit = bar.addMenu("Edit")
    for title, method, key in (
        ("Cut", "cut", QKeySequence.StandardKey.Cut),
        ("Copy", "copy", QKeySequence.StandardKey.Copy),
        ("Paste", "paste", QKeySequence.StandardKey.Paste),
        ("Select All", "selectAll", QKeySequence.StandardKey.SelectAll),
    ):
        action = edit.addAction(title)
        action.setShortcut(key)
        action.triggered.connect(lambda checked=False, name=method: edit_field(name))
    return bar


class App(QObject):
    _session_ready = Signal()

    def __init__(self):
        super().__init__()
        self._app = cast(QApplication, QApplication.instance() or QApplication(sys.argv))
        self._app.setQuitOnLastWindowClosed(False)
        self._app.setWindowIcon(QIcon(str(_APP_ICON_PATH)))

        is_first_run = not CONFIG_PATH.exists()
        self._config = load()
        self._listener_active = False
        self._recording_start_pending = False
        self._recording_active = False
        self._transcribing_active = False
        self._start_trigger_suppression_until = 0.0
        self._recording_deadline_monotonic: float | None = None
        self._paste_target = None  # app that had focus when recording started
        self._recording_stopped_at = 0.0
        self._paste_deadline = 0.0

        # Core components
        self._recorder = AudioRecorder(
            device=resolve_device(self._config.input_device),
            max_seconds=self._config.max_recording_seconds,
        )
        self._last_recording_duration: float = 0.0
        self._transcriber = Transcriber(self._config)
        self._overlay = OverlayWidget(
            self._config.overlay_position,
            level_source=self._recorder.level,
        )
        self._overlay.cancel_requested.connect(lambda: self._cancel_recording("overlay"))
        self._overlay.finish_requested.connect(lambda: self._request_recording_stop("overlay"))
        self._playback_mute = PlaybackMuteController()
        self._session_ready.connect(self._begin_recording_session)
        self._recording_countdown_timer = QTimer()
        self._recording_countdown_timer.timeout.connect(
            self._refresh_recording_countdown
        )
        self._transcription_watchdog = QTimer()
        self._transcription_watchdog.setSingleShot(True)
        self._transcription_watchdog.timeout.connect(self._on_transcription_timeout)
        self._timeout_was_cuda_retry = False
        self._transcription_history = TranscriptionHistory(max_entries=5)
        self._transcription_history_window = TranscriptionHistoryWindow()
        self._transcription_history_window.delete_requested.connect(
            self._delete_transcription_history_entry
        )
        self._transcription_history_window.copy_requested.connect(
            self._on_transcription_history_copy_requested
        )
        self._update_check_worker: UpdateCheckWorker | None = None
        self._update_download_worker: UpdateDownloadWorker | None = None
        self._update_status: tuple[UpdateInfo | None, str] = (None, "Not checked yet")
        self._settings_dialog = None

        self._recorder.recording_finished.connect(self._on_recording_finished)
        self._recorder.recording_error.connect(self._on_recording_error)

        # Transcription outputs
        self._transcriber.transcription_finished.connect(self._on_transcription_finished)
        self._transcriber.transcription_error.connect(self._on_transcription_error)
        self._transcriber.post_processing_failed.connect(self._on_post_processing_failed)
        self._transcriber.post_processing_started.connect(self._on_post_processing_started)

        # Hotkey listener (started only after a model is confirmed ready)
        self._listener = HotkeyListener(
            self._config.hotkey, capture_dictation_keys=is_accessibility_trusted()
        )
        self._listener.recording_started.connect(self._on_hotkey_recording_started)
        self._listener.recording_stopped.connect(self._on_hotkey_recording_stopped)
        self._listener.cancel_requested.connect(lambda: self._cancel_recording("esc"))
        self._listener.finish_requested.connect(lambda: self._request_recording_stop("enter"))
        hotkey_hint = format_hotkey(self._config.hotkey)
        if self._listener.captures_dictation_keys:
            self._overlay.set_shortcut_hints(["Esc"], ["↵", hotkey_hint])
        else:
            self._overlay.set_shortcut_hints([], [hotkey_hint])

        self._app.aboutToQuit.connect(self._cleanup)

        # Tray icon & menu
        self._tray = QSystemTrayIcon(_make_tray_icon())
        self._tray.setToolTip("spkup — Push to Talk")
        self._tray.activated.connect(self._on_tray_activated)

        self._menu = QMenu()
        if is_macos():
            _set_dock_visible(False)
            self._menu_bar = _mac_menu_bar()
            self._transcription_history_window.finished.connect(self._sync_dock)
            self._dictation_action = self._menu.addAction("Start dictation")
            self._dictation_action.triggered.connect(self._toggle_dictation)
            self._menu.aboutToShow.connect(self._sync_dictation_action)
            self._menu.addSeparator()
        # macOS-only: the global hotkey is dead until the user grants
        # Input Monitoring. Surface a prominent, persistent entry to fix it.
        self._input_monitoring_action: QAction | None = None
        if is_macos() and not is_input_monitoring_trusted():
            self._input_monitoring_action = self._menu.addAction(
                "⚠ Grant Input Monitoring permission for the hotkey…"
            )
            assert self._input_monitoring_action is not None
            self._input_monitoring_action.triggered.connect(self._on_open_input_monitoring)
            self._menu.addSeparator()
        settings_action = self._menu.addAction("Settings")
        assert settings_action is not None
        settings_action.triggered.connect(self._on_settings)
        self._menu.addSeparator()
        self._autostart_action: QAction | None = None
        if autostart_available():
            self._autostart_action = self._menu.addAction("Start on login")
            assert self._autostart_action is not None
            self._autostart_action.setCheckable(True)
            self._autostart_action.triggered.connect(self._on_autostart_toggled)
            # The system owns this state (Settings, System Settings), so reread it on every open.
            self._menu.aboutToShow.connect(self._sync_autostart_action)
            self._menu.addSeparator()
        history_action = self._menu.addAction("Recent transcriptions")
        assert history_action is not None
        history_action.triggered.connect(self._show_transcription_history)
        self._retry_action = cast(
            QAction, self._menu.addAction("Retry last transcription")
        )
        self._retry_action.setEnabled(False)
        self._retry_action.triggered.connect(self._on_retry_last)
        self._menu.addSeparator()
        self._mic_menu = cast(QMenu, self._menu.addMenu("Microphone"))
        self._mic_action_group: QActionGroup | None = None
        self._mic_menu.aboutToShow.connect(self._rebuild_mic_menu)
        self._menu.addSeparator()
        quit_action = self._menu.addAction("Quit")
        assert quit_action is not None
        quit_action.triggered.connect(QApplication.quit)

        # Cocoa opens the attached menu on either click, Windows only on right-click.
        self._tray.setContextMenu(self._menu)
        self._tray.show()

        # Read aloud (macOS): its own shortcut toggles reading the selection; Esc stops it.
        # Started after the tray: start() emits `notice` right away when Accessibility is
        # missing (always true after an update re-signs the app), and the slot uses the tray.
        self._read_aloud: ReadAloud | None = None
        if is_macos():
            self._read_aloud = ReadAloud(self._config.read_aloud_hotkey, self._config)
            self._read_aloud.notice.connect(self._on_read_aloud_notice)
            self._read_aloud.start()

        _log.info(
            "spkup starting (first_run=%s, model=%s)", is_first_run, self._config.model_size
        )

        if is_first_run or not is_downloaded(self._config.model_size):
            QTimer.singleShot(300, self._show_first_run_settings)
        else:
            self._listener.start()
            self._listener_active = True
            _log.info("Hotkey listener active: %s", self._config.hotkey)

        if self._input_monitoring_action is not None:
            QTimer.singleShot(300, self._notify_input_monitoring_needed)

        QTimer.singleShot(1500, self._start_update_check_if_enabled)
        # Late enough to miss a crash right after launch, as in the 0.4.0 startup abort.
        QTimer.singleShot(5000, mark_update_started)

    # ---------- Settings -----------------------------------------------------

    def _on_settings(self) -> None:
        self._show_settings(first_run=False)

    def _show_first_run_settings(self) -> None:
        self._show_settings(first_run=True)

    def _show_settings(self, first_run: bool) -> None:
        from spkup.settings_dialog import SettingsDialog

        if self._settings_dialog is not None:
            self._show_window(self._settings_dialog)
            return
        dlg = SettingsDialog(self._config, first_run=first_run)
        dlg.settings_saved.connect(self._on_settings_saved)
        dlg.check_updates_requested.connect(self._check_for_updates)
        dlg.install_update_requested.connect(self._confirm_and_install_update)
        dlg.show_update_status(*self._update_status)
        self._settings_dialog = dlg
        if is_macos():
            dlg.finished.connect(self._settings_closed)
            self._show_window(dlg)
            return
        try:
            dlg.exec()
        finally:
            self._settings_closed()

    def _settings_closed(self) -> None:
        dlg, self._settings_dialog = self._settings_dialog, None
        dlg.dispose()
        if is_macos():
            self._sync_dock()

    def _sync_dock(self) -> None:
        _set_dock_visible(
            self._settings_dialog is not None or self._transcription_history_window.isVisible()
        )

    def _show_window(self, window: QDialog) -> None:
        if is_macos():
            _set_dock_visible(True)
        if window.isMinimized():
            window.showNormal()
        window.show()
        window.raise_()
        window.activateWindow()

    def _on_settings_saved(self, new_config: AppConfig) -> None:
        old = self._config
        self._config = new_config
        if self._read_aloud is not None:
            self._read_aloud.config = new_config  # voice and speed apply from the next reading

        _log.info(
            "Settings saved: model=%s device=%s hotkey=%s",
            new_config.model_size, new_config.device, new_config.hotkey,
        )

        # Restart hotkey listener if hotkey changed
        if old.hotkey != new_config.hotkey:
            if is_macos():
                # pynput's macOS backend calls TSMGetInputSourceProperty via
                # CFRunLoop/CGEventTap teardown; on macOS 14+ this triggers a
                # dispatch_assert_queue SIGTRAP when stop()+start() are
                # invoked in the same process. The new hotkey is already
                # persisted by SettingsDialog._on_save, so defer activation
                # to the next launch instead of restarting the listener.
                _log.info(
                    "Hotkey changed on macOS; deferring activation to next "
                    "launch to avoid pynput in-process restart crash"
                )
                if QSystemTrayIcon.supportsMessages():
                    self._tray.showMessage(
                        "spkup",
                        (
                            f"Hotkey saved as {new_config.hotkey}. "
                            "Restart spkup for it to take effect."
                        ),
                        QSystemTrayIcon.MessageIcon.Information,
                        6000,
                    )
            else:
                if self._listener_active:
                    self._listener.stop()
                self._listener = HotkeyListener(new_config.hotkey)
                self._listener.recording_started.connect(self._on_hotkey_recording_started)
                self._listener.recording_stopped.connect(self._on_hotkey_recording_stopped)
                if self._listener_active:
                    self._listener.start()

        # Reinitialize transcriber if model / device / compute type changed
        model_changed = (
            old.model_size != new_config.model_size
            or old.device != new_config.device
            or old.compute_type != new_config.compute_type
        )
        if model_changed and not is_macos():
            self._transcription_watchdog.stop()
            self._timeout_was_cuda_retry = False
            self._retry_action.setEnabled(False)
            old_transcriber = self._transcriber
            old_transcriber.transcription_finished.disconnect(
                self._on_transcription_finished
            )
            old_transcriber.transcription_error.disconnect(self._on_transcription_error)
            old_transcriber.post_processing_failed.disconnect(
                self._on_post_processing_failed
            )
            old_transcriber.post_processing_started.disconnect(
                self._on_post_processing_started
            )

            self._transcriber = Transcriber(new_config)
            self._transcriber.transcription_finished.connect(
                self._on_transcription_finished
            )
            self._transcriber.transcription_error.connect(self._on_transcription_error)
            self._transcriber.post_processing_failed.connect(
                self._on_post_processing_failed
            )
            self._transcriber.post_processing_started.connect(
                self._on_post_processing_started
            )
        else:
            # Non-modal Settings can save mid-transcription. Keep the worker's owner and watchdog.
            self._transcriber.update_config(new_config)
            if model_changed and not self._transcribing_active:
                self._transcriber.clear_retry_state()
                self._set_retry_action_enabled(False)

        # Update input device if changed
        if old.input_device != new_config.input_device:
            self._recorder.set_device(resolve_device(new_config.input_device))
            _log.info(
                "Input device changed via settings: %s",
                describe_device(new_config.input_device),
            )

        if old.max_recording_seconds != new_config.max_recording_seconds:
            self._recorder.set_max_seconds(new_config.max_recording_seconds)

        # Reposition overlay if corner changed
        if old.overlay_position != new_config.overlay_position:
            self._overlay._overlay_position = new_config.overlay_position
            self._overlay._reposition()

        # First-run: activate listener once a model is confirmed downloaded
        if not self._listener_active and is_downloaded(new_config.model_size):
            self._listener_active = True
            self._listener.start()
            _log.info("Hotkey listener activated: %s", new_config.hotkey)
            if QSystemTrayIcon.supportsMessages():
                self._tray.showMessage(
                    "spkup",
                    f"spkup is ready. Hold {new_config.hotkey} to record.",
                    QSystemTrayIcon.MessageIcon.Information,
                    4000,
                )

    # ---------- Updates ------------------------------------------------------

    def _start_update_check_if_enabled(self) -> None:
        if not self._config.check_updates_on_startup:
            _log.info("Startup update check disabled in settings")
            return
        self._check_for_updates()

    def _check_for_updates(self) -> None:
        worker = self._update_check_worker
        if worker is not None and worker.isRunning():
            return

        _log.info("Checking for application updates")
        self._update_check_worker = UpdateCheckWorker()
        self._update_check_worker.update_available.connect(self._on_update_available)
        self._update_check_worker.no_update.connect(self._on_update_check_no_update)
        self._update_check_worker.error.connect(self._on_update_check_error)
        self._update_check_worker.finished.connect(self._on_update_check_finished)
        self._update_check_worker.start()

    def _on_update_check_finished(self) -> None:
        self._update_check_worker = None

    def _set_update_status(self, update: UpdateInfo | None, text: str) -> None:
        self._update_status = (update, text)
        if self._settings_dialog is not None:
            self._settings_dialog.show_update_status(update, text)

    def _on_update_check_no_update(self) -> None:
        _log.info("No application update available")
        self._set_update_status(None, "Up to date")

    def _on_update_check_error(self, msg: str) -> None:
        _log.warning("Update check unavailable: %s", msg)
        self._set_update_status(self._update_status[0], "Could not check for updates")

    def _on_update_available(self, update: UpdateInfo) -> None:
        _log.info(
            "Application update available: version=%s prerelease=%s",
            update.version,
            update.prerelease,
        )

        if needs_manual_install(update.version):
            # Refused before. Only the About page says so; its Update button offers the link.
            self._set_update_status(update, f"spkup {update.version} must be downloaded by hand")
            return

        self._set_update_status(update, f"spkup {update.version} is available")
        if self._settings_dialog is not None:
            return  # The About page shows it; its Update button asks to install.

        can_apply = can_auto_apply_update()
        if (is_macos() or not can_apply) and QSystemTrayIcon.supportsMessages():
            hint = "" if can_apply else " Download it from GitHub Releases."
            self._tray.showMessage(
                "spkup update available",
                f"spkup {update.version} is available.{hint}",
                QSystemTrayIcon.MessageIcon.Information,
                6000,
            )
        if can_apply:
            self._confirm_and_install_update(update)

    def _offer_manual_download(self, update: UpdateInfo) -> None:
        self._set_update_status(update, f"spkup {update.version} must be downloaded by hand")
        reply = QMessageBox.question(
            None,
            "spkup update",
            (
                f"spkup did not install version {update.version}, because it is signed with an "
                "identity that this version does not know. Either spkup changed its signing "
                "certificate, or the file is not genuine.\n\n"
                "Read the release page before you install it by hand. If it does not mention a "
                f"new certificate, do not install it.\n\n{update.html_url}\n\n"
                "Open the release page now?"
            ),
        )
        if reply == QMessageBox.StandardButton.Yes:
            QDesktopServices.openUrl(QUrl(update.html_url))

    def _confirm_and_install_update(self, update: UpdateInfo) -> None:
        if needs_manual_install(update.version):
            self._offer_manual_download(update)
            return

        release_kind = "nightly pre-release" if update.prerelease else "release"
        reply = QMessageBox.question(
            None,
            "spkup update available",
            (
                f"spkup {update.version} is available as a {release_kind}.\n\n"
                "Download and install it now? spkup will close and restart after "
                "the update is staged."
            ),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            _log.info("User declined update %s", update.version)
            return

        self._download_and_apply_update(update)

    def _download_and_apply_update(self, update: UpdateInfo) -> None:
        if self._update_download_worker is not None and self._update_download_worker.isRunning():
            return

        self._set_update_status(update, f"Downloading spkup {update.version}…")
        if QSystemTrayIcon.supportsMessages():
            self._tray.showMessage(
                "spkup update",
                f"Downloading spkup {update.version}...",
                QSystemTrayIcon.MessageIcon.Information,
                4000,
            )

        self._update_download_worker = UpdateDownloadWorker(update)
        self._update_download_worker.download_finished.connect(
            self._on_update_download_finished
        )
        self._update_download_worker.error.connect(self._on_update_download_error)
        self._update_download_worker.finished.connect(self._on_update_download_worker_done)
        self._update_download_worker.start()

    def _on_update_download_worker_done(self) -> None:
        self._update_download_worker = None

    def _on_update_download_error(self, msg: str) -> None:
        _log.error("Update download failed: %s", msg)
        update = self._update_status[0]
        if update is not None and needs_manual_install(update.version):
            self._offer_manual_download(update)
            return
        self._set_update_status(update, "Update failed")
        QMessageBox.critical(None, "spkup update failed", msg)

    def _on_update_download_finished(self, update: UpdateInfo, staged_path) -> None:
        # Ask first: the helper starts waiting for spkup to quit as soon as it launches.
        QMessageBox.information(
            None,
            "spkup update",
            "The update is ready. spkup will close and restart automatically.",
        )
        try:
            launch_staged_update(update, staged_path)
        except UpdateApplyError as exc:
            _log.error("Update apply failed: %s", exc)
            self._set_update_status(update, "Update failed")
            QMessageBox.critical(None, "spkup update failed", str(exc))
            return

        if self._settings_dialog is not None:
            self._settings_dialog.reject()
        QApplication.quit()

    # ---------- Microphone submenu -------------------------------------------

    def _rebuild_mic_menu(self) -> None:
        """Repopulate the tray microphone submenu.

        Called on `aboutToShow` so hot-plugged devices appear the next time
        the user opens the menu.
        """
        self._mic_menu.clear()
        self._mic_action_group = QActionGroup(self._mic_menu)
        self._mic_action_group.setExclusive(True)

        current = self._config.input_device

        default_action = self._mic_menu.addAction("System default")
        assert default_action is not None
        default_action.setCheckable(True)
        default_action.setChecked(current is None)
        default_action.triggered.connect(lambda _=False: self._on_mic_selected(None))
        self._mic_action_group.addAction(default_action)

        devices = list_input_devices()
        if not devices:
            placeholder = self._mic_menu.addAction("(no input devices found)")
            assert placeholder is not None
            placeholder.setEnabled(False)
            return

        self._mic_menu.addSeparator()
        for dev in devices:
            spec = spec_from_device(dev)
            label = f"{dev['name']} ({dev['hostapi']})"
            if dev["is_default"]:
                label += "  • default"
            action = self._mic_menu.addAction(label)
            assert action is not None
            action.setCheckable(True)
            is_current = (
                current is not None
                and current.get("name") == spec["name"]
                and current.get("hostapi") == spec["hostapi"]
            )
            action.setChecked(is_current)
            action.triggered.connect(
                lambda _checked=False, s=spec: self._on_mic_selected(s)
            )
            self._mic_action_group.addAction(action)

    def _on_mic_selected(self, spec: dict | None) -> None:
        if self._settings_dialog is not None:
            self._settings_dialog.select_microphone(spec)
        if self._config.input_device == spec:
            return
        self._config = dataclasses.replace(self._config, input_device=spec)
        save(self._config)
        self._recorder.set_device(resolve_device(spec))
        _log.info("Input device changed: %s", describe_device(spec))

    # ---------- Recording lifecycle ------------------------------------------

    def _arm_start_trigger_suppression(self) -> None:
        self._start_trigger_suppression_until = (
            time.monotonic() + TRIGGER_SUPPRESSION_WINDOW_S
        )

    def _is_start_trigger_suppressed(self, now: float | None = None) -> bool:
        current_time = time.monotonic() if now is None else now
        return current_time < self._start_trigger_suppression_until

    def _request_recording_start(self, source: str) -> None:
        if self._transcribing_active:
            _log.info(
                "Routing %s start trigger to cancel active transcription",
                source,
            )
            self._cancel_active_transcription(source)
            return

        if self._recording_active or self._recording_start_pending:
            _log.debug(
                "Ignoring %s start trigger: recording already active=%s pending=%s",
                source,
                self._recording_active,
                self._recording_start_pending,
            )
            return

        current_time = time.monotonic()
        if self._is_start_trigger_suppressed(current_time):
            _log.debug(
                "Ignoring %s start trigger during %.2fs suppression window",
                source,
                self._start_trigger_suppression_until - current_time,
            )
            return

        self._on_recording_started()

    def _cancel_active_transcription(self, source: str) -> bool:
        """Single App-level cancel entry point for an in-progress transcription.

        Only succeeds when the app is in the transcribing state. Discards the
        active worker result, clears retained retry audio, hides the overlay,
        and arms the start-trigger suppression window so the cancel gesture
        itself does not bounce the app straight back into recording.

        Returns ``True`` when a cancel was actually performed. Future overlay
        cancel buttons should route here rather than duplicating teardown.
        """
        if not self._transcribing_active:
            _log.debug(
                "Ignoring %s cancel request: not currently transcribing",
                source,
            )
            return False

        _log.info("Cancelling active transcription (source=%s)", source)
        self._transcribing_active = False
        self._stop_transcription_watchdog()
        self._timeout_was_cuda_retry = False

        transcriber = getattr(self, "_transcriber", None)
        if transcriber is not None:
            transcriber.cancel_active()
            transcriber.clear_retry_state()

        self._set_retry_action_enabled(False)
        self._overlay.show_state(OverlayState.HIDDEN)
        self._arm_start_trigger_suppression()
        return True

    def _cancel_recording(self, source: str) -> None:
        """Drop the recording in progress without transcribing it (Esc / overlay ×)."""
        if not self._recording_active and not self._recording_start_pending:
            return
        _log.info("Recording cancelled (source=%s)", source)
        self._listener.end_dictation()
        self._tray.setIcon(_make_tray_icon())
        self._stop_recording_countdown()
        self._recording_start_pending = False
        if self._recording_active:
            self._recording_active = False
            self._recorder.stop(discard=True)
        self._restore_playback_mute()
        self._overlay.show_state(OverlayState.HIDDEN)
        self._arm_start_trigger_suppression()

    def _request_recording_stop(self, source: str) -> None:
        if not self._recording_active and not self._recording_start_pending:
            _log.debug("Ignoring %s stop trigger: recording already idle", source)
            return

        self._on_recording_stopped()

    def _start_recording_countdown(self) -> None:
        max_seconds = max(1, int(self._config.max_recording_seconds))
        self._recording_deadline_monotonic = time.monotonic() + max_seconds
        timer = getattr(self, "_recording_countdown_timer", None)
        if timer is not None:
            timer.start(RECORDING_COUNTDOWN_INTERVAL_MS)
        self._refresh_recording_countdown()

    def _refresh_recording_countdown(self) -> None:
        deadline = self._recording_deadline_monotonic
        if deadline is None:
            return

        remaining = max(0.0, deadline - time.monotonic())
        overlay = getattr(self, "_overlay", None)
        if overlay is not None:
            overlay.set_recording_countdown(
                remaining,
                self._config.max_recording_seconds,
            )

    def _stop_recording_countdown(self) -> None:
        self._recording_deadline_monotonic = None

        timer = getattr(self, "_recording_countdown_timer", None)
        if timer is not None:
            timer.stop()

        overlay = getattr(self, "_overlay", None)
        if overlay is not None:
            overlay.clear_recording_countdown()

    def _on_hotkey_recording_started(self) -> None:
        self._request_recording_start("hotkey")

    def _on_hotkey_recording_stopped(self) -> None:
        self._request_recording_stop("hotkey")

    def _notify_input_monitoring_needed(self) -> None:
        """Tell the user the hotkey needs Input Monitoring and surface the settings."""
        _log.warning(
            "Input Monitoring permission missing; global hotkey will not fire until granted"
        )
        # Open System Settings to Input Monitoring pane
        request_input_monitoring_trust()
        if QSystemTrayIcon.supportsMessages():
            self._tray.showMessage(
                "spkup needs Input Monitoring permission",
                (
                    "The global hotkey stays inactive until you allow spkup under "
                    "System Settings → Privacy & Security → Input Monitoring, then "
                    "restart spkup. You can still choose Start dictation from the menu bar."
                ),
                QSystemTrayIcon.MessageIcon.Warning,
                8000,
            )

    def _on_open_input_monitoring(self) -> None:
        request_input_monitoring_trust()
        open_input_monitoring_settings()

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if not is_macos() and reason == QSystemTrayIcon.ActivationReason.Trigger:
            self._toggle_dictation()

    def _dictation_command(self) -> str:
        if self._recording_active or self._recording_start_pending:
            return "stop"
        if self._transcribing_active:
            return "cancel"
        return "start"

    def _sync_dictation_action(self) -> None:
        command = self._dictation_command()
        self._dictation_action.setData(command)
        self._dictation_action.setText({
            "start": "Start dictation",
            "stop": "Stop dictation",
            "cancel": "Cancel transcription",
        }[command])

    def _toggle_dictation(self) -> None:
        # A recording or transcription can finish while the native menu is open.
        if is_macos() and self._dictation_action.data() != self._dictation_command():
            return
        if self._recording_active or self._recording_start_pending:
            self._request_recording_stop("tray")
            return

        self._request_recording_start("tray")

    def _capture_recording_duration(self, audio) -> None:
        try:
            self._last_recording_duration = len(audio) / 16000.0
        except Exception:
            self._last_recording_duration = 0.0

    def _begin_recording_session(self) -> None:
        if not self._recording_start_pending:
            return

        self._recording_start_pending = False
        self._recording_active = True

        if self._config.mute_playback_while_recording and supports_playback_mute():
            self._playback_mute.mute_for_recording()

        self._recorder.start()
        if not self._recording_active:
            return

        self._overlay.show_state(OverlayState.RECORDING)
        self._start_recording_countdown()

    def _restore_playback_mute(self) -> None:
        if self._playback_mute.restore_pending:
            self._playback_mute.restore()

    def _start_transcription_watchdog(self) -> None:
        watchdog = getattr(self, "_transcription_watchdog", None)
        if watchdog is not None:
            watchdog.start(self._config.transcription_timeout_seconds * 1000)

    def _stop_transcription_watchdog(self) -> None:
        watchdog = getattr(self, "_transcription_watchdog", None)
        if watchdog is not None:
            watchdog.stop()

    def _set_retry_action_enabled(self, enabled: bool) -> None:
        retry_action = getattr(self, "_retry_action", None)
        if retry_action is not None:
            retry_action.setEnabled(enabled)

    def _on_recording_started(self) -> None:
        _log.debug("Recording started")
        self._tray.setIcon(_make_tray_icon(color=_RECORDING_RED))
        # Load Whisper and the local LLM while the user speaks, not after.
        self._transcriber.warm_up()
        self._paste_target = frontmost_app()
        self._overlay.place_near(focused_text_rect(self._paste_target))
        self._listener.dictating = True

        self._stop_transcription_watchdog()
        self._timeout_was_cuda_retry = False
        self._set_retry_action_enabled(False)

        if self._config.mute_playback_while_recording and supports_playback_mute():
            self._recording_start_pending = True
            threading.Thread(target=self._play_start_cue_then_begin, daemon=True).start()
            return

        self._recording_active = True
        play_cue("start")
        self._recorder.start()
        if not self._recording_active:
            return

        self._overlay.show_state(OverlayState.RECORDING)
        self._start_recording_countdown()

    def _play_start_cue_then_begin(self) -> None:
        play_cue("start", blocking=True)
        if self._recording_start_pending:
            self._session_ready.emit()

    def _on_recording_stopped(self) -> None:
        if self._recording_active:
            self._recorder.stop()
        else:
            self._cancel_recording("early release")

    def _on_recording_finished(self, audio) -> None:
        if not self._recording_active:
            return
        _log.debug("Recording stopped; transcribing")
        self._recording_stopped_at = time.monotonic()
        self._recording_active = False
        self._listener.end_dictation()
        self._tray.setIcon(_make_tray_icon())
        self._stop_recording_countdown()
        self._restore_playback_mute()
        self._capture_recording_duration(audio)
        self._transcribing_active = True
        self._overlay.show_state(OverlayState.TRANSCRIBING)
        self._timeout_was_cuda_retry = False
        self._start_transcription_watchdog()
        self._arm_start_trigger_suppression()
        play_cue("transcribing")
        self._transcriber.transcribe(audio)

    def _on_recording_error(self, msg: str) -> None:
        _log.error("Recording error: %s", msg)
        self._listener.end_dictation()
        self._recording_start_pending = False
        self._recording_active = False
        self._stop_recording_countdown()
        self._arm_start_trigger_suppression()
        self._restore_playback_mute()
        self._tray.setIcon(_make_tray_icon())
        self._overlay.show_state(OverlayState.HIDDEN)
        if QSystemTrayIcon.supportsMessages():
            self._tray.showMessage(
                "spkup",
                f"Recording error: {msg}",
                QSystemTrayIcon.MessageIcon.Warning,
                3000,
            )

    # ---------- Transcription output -----------------------------------------

    def _show_transcription_history(self) -> None:
        entries = self._transcription_history.list_entries()
        _log.info("Opening transcription history (%d entries)", len(entries))
        self._transcription_history_window.set_entries(entries)
        self._show_window(self._transcription_history_window)

    def _delete_transcription_history_entry(self, entry_id: str) -> None:
        deleted = self._transcription_history.delete(entry_id)
        _log.info(
            "Deleted transcription history entry id=%s deleted=%s",
            entry_id,
            deleted,
        )
        self._transcription_history_window.set_entries(
            self._transcription_history.list_entries()
        )

    def _on_transcription_history_copy_requested(self, text: str) -> None:
        _log.debug("Copied transcription history entry: %d chars", len(text))

    def _on_transcription_finished(self, text: str) -> None:
        self._stop_transcription_watchdog()
        self._transcribing_active = False
        self._arm_start_trigger_suppression()
        stripped = text.strip()
        duration = self._last_recording_duration
        _log.info(
            "Transcription finished: %d chars (duration=%.1fs)",
            len(stripped), duration,
        )

        if not stripped:
            # Do not overwrite clipboard with an empty string or push an
            # empty entry into history. Warn only when the recording was
            # long enough that the user plainly tried to say something.
            if duration >= EMPTY_WARNING_THRESHOLD_S:
                _log.warning(
                    "Empty transcription after %.1fs of audio — likely mic issue",
                    duration,
                )
                self._overlay.show_state(OverlayState.ERROR)
                if QSystemTrayIcon.supportsMessages():
                    self._tray.showMessage(
                        "spkup — No speech detected",
                        "Nothing was transcribed. Check that the correct "
                        "microphone is selected and not muted.",
                        QSystemTrayIcon.MessageIcon.Warning,
                        4000,
                    )
            else:
                self._overlay.show_state(OverlayState.DONE)
            self._set_retry_action_enabled(False)
            return

        copy_to_clipboard(stripped)
        pasting = self._paste_transcription()
        if not pasting:
            self._log_delivery(pasted=False)
        entry = self._transcription_history.add(stripped)
        _log.info("Added transcription history entry id=%s", entry.id)
        self._transcription_history_window.set_entries(
            self._transcription_history.list_entries()
        )
        self._set_retry_action_enabled(False)
        if not pasting:  # otherwise _paste_when_keys_released shows the outcome
            self._overlay.show_state(OverlayState.DONE)
        play_cue("done")

    def _log_delivery(self, *, pasted: bool) -> None:
        _log.info(
            "Dictation delivered %.2f s after recording stopped (pasted=%s)",
            time.monotonic() - self._recording_stopped_at,
            pasted,
        )

    def _paste_transcription(self) -> bool:
        """Start pasting the copied text into the app that had focus.

        Returns False when the text only stays copied.
        """
        if not (self._config.auto_paste and is_macos()):
            return False
        if not is_accessibility_trusted():
            request_accessibility_trust()  # native prompt, shown once
            return False
        # A click on the overlay makes spkup active; give focus back before pasting.
        delay_ms = 150 if reactivate_if_needed(self._paste_target) else 0
        self._paste_deadline = time.monotonic() + PASTE_MODIFIER_WAIT_S
        QTimer.singleShot(delay_ms, self._paste_when_keys_released)
        return True

    def _paste_when_keys_released(self) -> None:
        # Cmd+V sent while the hotkey's Ctrl / Shift / Option are still down is another shortcut.
        if modifier_keys_held():
            if time.monotonic() < self._paste_deadline:
                QTimer.singleShot(20, self._paste_when_keys_released)
                return
            _log.warning("Modifier keys still held; skipping auto-paste, text stays copied")
            self._log_delivery(pasted=False)
            self._overlay.show_state(OverlayState.DONE)
            return
        try:
            paste_clipboard()
        except Exception:
            _log.exception("Auto-paste failed; text stays copied")
            self._log_delivery(pasted=False)
            self._overlay.show_state(OverlayState.DONE)
            return
        self._log_delivery(pasted=True)
        self._overlay.show_state(OverlayState.PASTED)

    def _on_post_processing_started(self) -> None:
        if self._transcribing_active:
            self._overlay.show_state(OverlayState.POLISHING)

    def _on_post_processing_failed(self, reason: str) -> None:
        if QSystemTrayIcon.supportsMessages():
            self._tray.showMessage(
                "spkup — Post-processing failed",
                f"The raw transcription was copied. {reason}",
                QSystemTrayIcon.MessageIcon.Warning,
                5000,
            )

    def _on_read_aloud_notice(self, message: str) -> None:
        if QSystemTrayIcon.supportsMessages():
            self._tray.showMessage(
                "spkup", message, QSystemTrayIcon.MessageIcon.Information, 5000
            )

    def _on_transcription_error(self, msg: str) -> None:
        self._stop_transcription_watchdog()
        self._transcribing_active = False
        self._arm_start_trigger_suppression()
        _log.error("Transcription error: %s", msg)
        self._overlay.show_state(OverlayState.ERROR)
        self._set_retry_action_enabled(self._transcriber.has_pending_retry)
        if QSystemTrayIcon.supportsMessages():
            self._tray.showMessage(
                "spkup",
                f"Transcription error: {msg}",
                QSystemTrayIcon.MessageIcon.Warning,
                3000,
            )

    def _on_transcription_timeout(self) -> None:
        device = self._config.device
        _log.error(
            "Transcription watchdog timeout after %d s (device=%s, model=%s)",
            self._config.transcription_timeout_seconds,
            device,
            self._config.model_size,
        )

        self._transcriber.cleanup_worker()

        if device != "cpu" and not self._timeout_was_cuda_retry:
            _log.info("Auto-retrying transcription on CPU after timeout")
            self._timeout_was_cuda_retry = True
            if self._transcriber.retry_last(force_cpu=True):
                self._transcribing_active = True
                self._overlay.show_state(OverlayState.TRANSCRIBING)
                self._start_transcription_watchdog()
                return

        self._transcribing_active = False
        self._timeout_was_cuda_retry = False
        self._arm_start_trigger_suppression()
        self._overlay.show_state(OverlayState.ERROR)
        self._set_retry_action_enabled(self._transcriber.has_pending_retry)
        if QSystemTrayIcon.supportsMessages():
            self._tray.showMessage(
                "spkup",
                "Transcription timed out. Use 'Retry last transcription' to try again.",
                QSystemTrayIcon.MessageIcon.Warning,
                4000,
            )

    def _on_retry_last(self) -> None:
        if self._transcriber.retry_last():
            _log.info("Retrying last transcription")
            self._transcribing_active = True
            self._overlay.show_state(OverlayState.TRANSCRIBING)
            self._timeout_was_cuda_retry = False
            self._start_transcription_watchdog()
            self._set_retry_action_enabled(False)
        else:
            _log.warning("No audio available for retry")

    def _sync_autostart_action(self) -> None:
        if self._autostart_action is not None:
            self._autostart_action.setChecked(is_autostart_enabled())

    def _on_autostart_toggled(self, checked: bool) -> None:
        try:
            if checked:
                enable_autostart()
                _log.info("Autostart enabled")
            else:
                disable_autostart()
                _log.info("Autostart disabled")
        except Exception:
            _log.exception("Could not change start on login")
        self._sync_autostart_action()
        if self._settings_dialog is not None:
            self._settings_dialog.sync_autostart()

    # ---------- Lifecycle ----------------------------------------------------

    def _cleanup(self) -> None:
        _log.info("spkup shutting down")
        self._recording_start_pending = False
        if self._settings_dialog is not None:
            self._settings_dialog.reject()
        for worker in (self._update_check_worker, self._update_download_worker):
            if worker is not None and worker.isRunning():
                settings_workers().retain(worker)
        self._stop_transcription_watchdog()
        self._recording_active = False
        self._transcribing_active = False
        self._stop_recording_countdown()
        self._recorder.stop(discard=True)
        self._restore_playback_mute()
        transcriber = getattr(self, "_transcriber", None)
        if transcriber is not None:
            transcriber.cleanup_worker()
        listener = getattr(self, "_listener", None)
        if listener is not None:
            listener.stop()
        read_aloud = getattr(self, "_read_aloud", None)
        if read_aloud is not None:
            read_aloud.shutdown()

    def run(self) -> int:
        code = self._app.exec()
        if not settings_workers().drained_on_exit():
            # aboutToQuit cleanup has run. Destroying a running QThread during
            # interpreter teardown would abort, even for a blocked HTTP read.
            _log.warning("Exiting with unfinished Settings or update workers")
            os._exit(code)
        return code
