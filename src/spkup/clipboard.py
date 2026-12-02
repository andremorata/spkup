from PyQt6.QtWidgets import QApplication

from spkup.platform_support import is_macos


def copy_to_clipboard(text: str) -> None:
    """Copy *text* to the system clipboard (Unicode-safe)."""
    clipboard = QApplication.clipboard()
    if clipboard is not None:
        clipboard.setText(text)


def paste_clipboard() -> None:
    """Send Cmd+V (macOS) or Ctrl+V to the focused app. Needs Accessibility on macOS."""
    from pynput.keyboard import Controller, Key

    keyboard = Controller()
    with keyboard.pressed(Key.cmd if is_macos() else Key.ctrl):
        keyboard.tap("v")
