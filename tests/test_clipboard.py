from unittest.mock import MagicMock, patch

from spkup.clipboard import copy_to_clipboard


def test_copy_to_clipboard_calls_set_text():
    """copy_to_clipboard() delegates to QApplication.clipboard().setText()."""
    mock_cb = MagicMock()
    with patch("spkup.clipboard.QApplication.clipboard", return_value=mock_cb):
        copy_to_clipboard("hello world")
    mock_cb.setText.assert_called_once_with("hello world")


def test_copy_to_clipboard_unicode():
    """copy_to_clipboard() passes unicode text through unchanged."""
    mock_cb = MagicMock()
    with patch("spkup.clipboard.QApplication.clipboard", return_value=mock_cb):
        copy_to_clipboard("Olá, mundo! 🎤")
    mock_cb.setText.assert_called_once_with("Olá, mundo! 🎤")


def test_copy_to_clipboard_empty_string():
    """copy_to_clipboard() accepts an empty string."""
    mock_cb = MagicMock()
    with patch("spkup.clipboard.QApplication.clipboard", return_value=mock_cb):
        copy_to_clipboard("")
    mock_cb.setText.assert_called_once_with("")


def test_modifier_keys_held_ignores_cmd(monkeypatch):
    """Ctrl / Option / Shift block the paste; a held Cmd does not."""
    import sys
    import types

    from spkup.clipboard import modifier_keys_held

    state = {"flags": 0}
    quartz = types.SimpleNamespace(
        CGEventSourceFlagsState=lambda _source: state["flags"],
        kCGEventFlagMaskAlternate=0x80000,
        kCGEventFlagMaskControl=0x40000,
        kCGEventFlagMaskShift=0x20000,
        kCGEventSourceStateCombinedSessionState=0,
    )
    monkeypatch.setitem(sys.modules, "Quartz", quartz)

    state["flags"] = 0x100000  # Cmd
    assert modifier_keys_held() is False
    for flag in (0x20000, 0x40000, 0x80000):
        state["flags"] = flag
        assert modifier_keys_held() is True
