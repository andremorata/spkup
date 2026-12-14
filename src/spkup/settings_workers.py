"""Retain Settings and read-aloud workers until they finish or the app exits."""

from functools import cache

from PySide6.QtCore import QDeadlineTimer, QObject, QThread, Qt, Slot

from spkup.model_manager import _ModelDownloadWorker


class SettingsWorkers(QObject):
    def __init__(self) -> None:
        super().__init__()
        self._pending: set[QThread] = set()

    def retain(self, worker: QThread) -> None:
        # Connect first so even a worker finishing during handoff is released.
        worker.finished.connect(self._release, Qt.ConnectionType.QueuedConnection)
        if worker.isRunning():
            self._pending.add(worker)

    @Slot()
    def _release(self) -> None:
        self._pending.discard(self.sender())

    def download_pending(self) -> bool:
        return any(isinstance(worker, _ModelDownloadWorker) for worker in self._pending)

    def drained_on_exit(self) -> bool:
        # Only after QApplication.exec returns. One deadline for all workers.
        deadline = QDeadlineTimer(500)
        return all(worker.wait(deadline) for worker in self._pending)


@cache
def settings_workers() -> SettingsWorkers:
    """One owner for the lifetime of the Qt event loop, created on its thread."""
    return SettingsWorkers()
