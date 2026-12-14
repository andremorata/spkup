"""Exercise Settings with real Qt threads and held network operations."""

import gc
import subprocess
import sys
import threading
import weakref

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QEventLoop, QTimer
from PySide6.QtWidgets import QApplication, QMessageBox, QProgressDialog, QPushButton

from spkup import settings_dialog as settings
from spkup.config import AppConfig
from spkup.settings_dialog import SettingsDialog
from spkup.settings_workers import settings_workers

_qapp = QApplication.instance() or QApplication(sys.argv[:1])
pytestmark = pytest.mark.filterwarnings("error::RuntimeWarning")


def _flush():
    _qapp.processEvents()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    gc.collect()


@pytest.mark.parametrize("operation", ["preview", "response", "voices", "download"])
def test_close_processes_timer_while_operation_is_still_held(monkeypatch, operation):
    entered = threading.Event()
    release = threading.Event()
    ended = threading.Event()
    cancelled = threading.Event()
    late = []
    refs = []
    monkeypatch.setattr(settings, "is_macos", lambda: True)
    monkeypatch.setattr(settings, "_detect_cuda", lambda: False)
    monkeypatch.setattr(settings, "is_downloaded", lambda _: False)
    monkeypatch.setattr(settings, "list_input_devices", lambda: [])
    monkeypatch.setattr(settings, "autostart_available", lambda: False)
    monkeypatch.setattr(settings, "has_secret", lambda *_, **kw: False)
    monkeypatch.setattr(sys, "excepthook", lambda _typ, exc, _tb: late.append(exc))
    for name in ("_on_voice_test_finished", "_on_elevenlabs_voices_loaded",
                 "_on_voice_list_failed", "_on_download_done", "_on_download_error"):
        def callback(self, *args, name=name):
            late.append(name)
        monkeypatch.setattr(SettingsDialog, name, callback)

    def hold():
        entered.set()
        release.wait(2)  # Safety net for the blocking implementation.
        ended.set()

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            pass

        def read1(self, size):
            hold()
            return b""

        def close(self):
            release.wait(2)  # A buffered HTTP read can own the close lock.

    def urlopen(*args, **kwargs):
        if operation == "response":
            return Response()
        hold()
        raise OSError("simulated network failure")

    def download(worker):
        hold()
        worker.download_succeeded.emit()
        worker.error.emit("late error")

    def cancel(progress):
        refs.extend((weakref.ref(progress), weakref.ref(progress.parent()._download_worker)))
        assert entered.wait(2)
        QTimer.singleShot(0, progress.findChild(QPushButton).click)
        return modal_exec(progress)

    monkeypatch.setattr("spkup.read_aloud.urllib.request.urlopen", urlopen)
    monkeypatch.setattr(settings._SpeechWorker, "_speak_system", lambda self: late.append("say"))
    monkeypatch.setattr(settings._ModelDownloadWorker, "run", download)
    # Model a native operation that defers termination until it returns.
    monkeypatch.setattr(settings._ModelDownloadWorker, "terminate", lambda self: cancelled.set())
    modal_exec = QProgressDialog.exec
    monkeypatch.setattr(QProgressDialog, "exec", cancel)

    dialog = SettingsDialog(AppConfig())
    dialog._elevenlabs_key_edit.setText("fake")
    dialog_ref = weakref.ref(dialog)
    try:
        if operation == "download":
            dialog._on_download()
        elif operation == "voices":
            dialog._load_elevenlabs_voices()
            refs.append(weakref.ref(dialog._voice_list_worker))
        else:
            dialog._on_test_voice()
            refs.append(weakref.ref(dialog._test_worker))
        assert entered.wait(2)
        dialog.reject()
        dialog.dispose()
        del dialog
        _flush()

        loop = QEventLoop()
        QTimer.singleShot(20, loop.quit)
        loop.exec()
        assert not ended.is_set(), "the event loop only resumed after I/O completed"
        assert dialog_ref() is None
        assert refs[-1]() is not None
        if operation == "download":
            assert cancelled.is_set()
            assert refs[0]() is None
            reopened = SettingsDialog(AppConfig())
            reopened._on_download()
            reopened.dispose()
            assert len(refs) == 2
    finally:
        release.set()
        for ref in refs:
            worker = ref()
            if worker is not None and hasattr(worker, "wait"):
                assert worker.wait(2000)
            del worker
        _flush()
    assert not late
    assert all(ref() is None for ref in refs)
    assert not settings_workers().download_pending()


@pytest.mark.parametrize("success", [False, True])
def test_download_reports_normal_completion_without_termination(monkeypatch, success):
    monkeypatch.setattr(settings, "_detect_cuda", lambda: False)
    monkeypatch.setattr(settings, "is_downloaded", lambda _: False)
    monkeypatch.setattr(settings, "list_input_devices", lambda: [])
    monkeypatch.setattr(settings, "autostart_available", lambda: False)
    errors = []
    monkeypatch.setattr(QMessageBox, "critical", lambda _, title, msg: errors.append(msg))

    def download(worker):
        if success:
            worker.download_succeeded.emit()
        else:
            worker.error.emit("network unavailable")

    monkeypatch.setattr(settings._ModelDownloadWorker, "run", download)
    monkeypatch.setattr(settings._ModelDownloadWorker, "terminate", lambda _: errors.append("terminate"))
    dialog = SettingsDialog(AppConfig())
    timeout = QTimer(dialog)
    timeout.setSingleShot(True)
    timeout.timeout.connect(lambda: dialog._progress_dlg.reject())
    timeout.start(3000)
    dialog._on_download()
    assert timeout.isActive()
    assert errors == ([] if success else ["network unavailable"])
    assert dialog._download_btn.isHidden() == success
    dialog.dispose()
    _flush()


def test_quit_with_stuck_settings_workers_exits_after_qt_cleanup():
    # Exercise interpreter teardown in a child so a QThread destruction abort,
    # an unbounded wait or a wrong exit code all fail this test safely.
    script = """
import sys
import threading
from PySide6.QtCore import QObject, QThread, QTimer
from PySide6.QtWidgets import QApplication
from spkup.app import App
from spkup.settings_workers import settings_workers

class HeldThread(QThread):
    def run(self):
        threading.Event().wait(30)

controller = App.__new__(App)
QObject.__init__(controller)
controller._app = QApplication([])
controller._app.aboutToQuit.connect(lambda: print("cleanup", flush=True))
for _ in range(3):
    worker = HeldThread()
    worker.start()
    settings_workers().retain(worker)
QTimer.singleShot(10, lambda: controller._app.exit(7))
sys.exit(controller.run())
"""
    result = subprocess.run(
        [sys.executable, "-W", "error::RuntimeWarning", "-c", script],
        capture_output=True, text=True, timeout=12,
    )
    assert result.returncode == 7, result.stderr
    assert "cleanup" in result.stdout
    assert "QThread: Destroyed" not in result.stderr
