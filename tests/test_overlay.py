import sys
from unittest.mock import Mock, patch

from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication

from spkup.overlay import (
    OverlayState,
    OverlayWidget,
    build_recording_countdown_visual,
    format_hotkey,
    waveform_heights,
)

_qapp: QApplication = QApplication.instance() or QApplication(sys.argv[:1])  # type: ignore[assignment]


def test_build_recording_countdown_visual_formats_m_ss() -> None:
    visual = build_recording_countdown_visual(119.2, 120)

    assert visual.text == "2:00"
    assert visual.urgent is False


def test_build_recording_countdown_visual_marks_low_time_as_urgent() -> None:
    visual = build_recording_countdown_visual(9.1, 120)

    assert visual.text == "0:10"
    assert visual.urgent is True


def test_build_recording_countdown_visual_clamps_bounds() -> None:
    assert build_recording_countdown_visual(999.0, 120).text == "2:00"
    assert build_recording_countdown_visual(-5.0, 120).text == "0:00"


def test_mac_overlay_stays_visible_without_taking_focus() -> None:
    with patch("spkup.overlay.is_macos", return_value=True):
        overlay = OverlayWidget()
        assert overlay.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus
        assert overlay.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        panel = overlay._panel = Mock()
        overlay.place_near((400, 300, 1, 18))
        panel.setFrameTopLeftPoint_.assert_called_once()
        overlay.show_state(OverlayState.RECORDING)
        panel.setIgnoresMouseEvents_.assert_called_with(False)
        panel.orderFrontRegardless.assert_called_once()
        overlay.show_state(OverlayState.TRANSCRIBING)
        panel.setIgnoresMouseEvents_.assert_called_with(True)
        overlay.show_state(OverlayState.HIDDEN)
        overlay._tick()
        panel.orderOut_.assert_called_once_with(None)


def test_hidden_state_clears_recording_countdown_visual() -> None:
    overlay = OverlayWidget()
    overlay.set_recording_countdown(12.0, 120)

    overlay.show_state(OverlayState.HIDDEN)

    assert overlay._recording_countdown_visual is None


def test_waveform_is_a_still_bell_that_grows_with_the_level() -> None:
    quiet = waveform_heights(0.0, t=1.0)
    loud = waveform_heights(1.0, t=1.0)
    middle = len(loud) // 2

    assert set(quiet) == {quiet[0]}  # silence: a flat row of dots
    assert loud[middle] > 4 * loud[0]  # thin ends, tall middle
    assert loud[0] == loud[0] and abs(loud[0] - loud[-1]) < 1.0  # symmetric ends
    assert max(waveform_heights(0.5, t=1.0)) < max(loud)


def test_recording_level_rises_fast_and_settles_slowly() -> None:
    level = {"value": 1.0}
    overlay = OverlayWidget(level_source=lambda: level["value"])
    overlay._interactive = False
    overlay.show_state(OverlayState.RECORDING)
    for _ in range(10):
        overlay._tick()
    assert overlay._level > 0.9

    level["value"] = 0.0
    overlay._tick()
    assert overlay._level > 0.8  # no jumpy drop between words
    for _ in range(80):
        overlay._tick()
    assert overlay._level < 0.05
    overlay.show_state(OverlayState.HIDDEN)


def test_clicking_the_hover_buttons_requests_cancel_and_finish() -> None:
    overlay = OverlayWidget()
    overlay.show_state(OverlayState.RECORDING)
    overlay._capsule_w = overlay._target_width()
    cancelled, finished = [], []
    overlay.cancel_requested.connect(lambda: cancelled.append(True))
    overlay.finish_requested.connect(lambda: finished.append(True))

    for name, sink in (("cancel", cancelled), ("finish", finished)):
        center = overlay._button_rects(overlay._capsule_rect())[name].center()
        event = QMouseEvent(
            QEvent.Type.MouseButtonPress, center, center,
            Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
        )
        overlay.mousePressEvent(event)
        assert sink == [True]
    overlay.show_state(OverlayState.HIDDEN)


def test_hover_reveals_controls_only_over_the_capsule() -> None:
    overlay = OverlayWidget()
    overlay.show_state(OverlayState.RECORDING)
    overlay._capsule_w = overlay._target_width()
    capsule = overlay._capsule_rect()

    for _ in range(30):
        overlay._update_hover(overlay._button_rects(capsule)["finish"].center())
    assert overlay._hover > 0.95
    assert overlay._hovered_button == "finish"

    for _ in range(30):
        overlay._update_hover(QPointF(1, 1))
    assert overlay._hover < 0.05
    assert overlay._hovered_button is None
    overlay.show_state(OverlayState.HIDDEN)


def test_place_near_puts_the_capsule_just_above_the_caret() -> None:
    overlay = OverlayWidget()
    screen = QApplication.primaryScreen().availableGeometry()
    caret = (screen.left() + 400.0, screen.top() + 300.0, 1.0, 18.0)

    overlay.place_near(caret)

    capsule = overlay._capsule_rect().translated(overlay.x(), overlay.y())
    assert abs(capsule.center().x() - 400.5 - screen.left()) <= 1
    assert capsule.bottom() <= caret[1]
    assert caret[1] - capsule.bottom() < 12


def test_place_near_without_a_caret_falls_back_to_the_corner() -> None:
    overlay = OverlayWidget("bottom-center")
    overlay.place_near((10.0, 10.0, 1.0, 18.0))
    overlay.place_near(None)

    assert overlay._anchored is False


def test_format_hotkey_uses_mac_symbols() -> None:
    with patch("spkup.overlay.is_macos", return_value=True):
        assert format_hotkey("ctrl+shift+space") == "⌃⇧Space"
    with patch("spkup.overlay.is_macos", return_value=False):
        assert format_hotkey("ctrl+shift+space") == "Ctrl+Shift+Space"


def test_hidden_state_fades_out_and_hides() -> None:
    overlay = OverlayWidget()
    overlay.show_state(OverlayState.DONE)
    for _ in range(10):
        overlay._tick()
    assert overlay.isVisible()

    overlay.show_state(OverlayState.HIDDEN)
    for _ in range(20):
        overlay._tick()

    assert not overlay.isVisible()
    assert not overlay._tick_timer.isActive()
