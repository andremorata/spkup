from __future__ import annotations

import math
import time
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum

from PySide6.QtCore import QPoint, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QCursor,
    QFont,
    QFontMetricsF,
    QMouseEvent,
    QPaintEvent,
    QPainter,
    QPainterPath,
    QPen,
)
from PySide6.QtWidgets import QApplication, QWidget

from spkup.platform_support import is_macos, ui_font_family

_MARGIN = 16
_WIN_W, _WIN_H = 260, 84  # fixed window: tooltip strip on top, capsule below
_CAPSULE_H = 34
_CAPSULE_BOTTOM_PAD = 8  # room for the shadow under the capsule
_PAD_X = 14
_BAR_COUNT = 21
_BAR_W, _BAR_GAP = 2.0, 2.0
_BAR_MIN_H, _BAR_MAX_H = 2.0, 22.0
_BUTTON_R = 11.0
_TRANSCRIBING_BARS = 5
_TICK_MS = 16
_ATTACK, _RELEASE = 0.30, 0.07  # level smoothing: rise quickly, settle slowly
_ENVELOPE_WIDTH = 0.42  # bell width as a share of the strip: thin ends, tall middle
_COUNTDOWN_URGENT_THRESHOLD_S = 10.0
_ANCHOR_GAP = 6  # space between the text caret and the capsule

_BG = QColor(20, 20, 22, 235)
_BORDER = QColor(255, 255, 255, 30)
_FG = QColor(255, 255, 255, 235)
_MUTED = QColor(255, 255, 255, 150)
_BUTTON_BG = QColor(255, 255, 255, 28)
_KEYCAP_BG = QColor(255, 255, 255, 34)
_RED = QColor("#FF453A")
_GREEN = QColor("#30D158")
_AMBER = QColor("#FFD60A")


class OverlayState(Enum):
    HIDDEN = "hidden"
    RECORDING = "recording"
    TRANSCRIBING = "transcribing"
    POLISHING = "polishing"
    DONE = "done"
    PASTED = "pasted"
    ERROR = "error"


_STATE_LABELS: dict[OverlayState, str] = {
    OverlayState.TRANSCRIBING: "Transcribing",
    OverlayState.POLISHING: "Polishing",
    OverlayState.DONE: "Copied",
    OverlayState.PASTED: "Pasted",
    OverlayState.ERROR: "Failed",
}
_PROCESSING_STATES = (OverlayState.TRANSCRIBING, OverlayState.POLISHING)
_HIDE_DELAY_MS = {OverlayState.DONE: 1200, OverlayState.PASTED: 900, OverlayState.ERROR: 3000}


@dataclass(frozen=True)
class RecordingCountdownVisual:
    text: str
    urgent: bool


def build_recording_countdown_visual(
    seconds_remaining: float, max_seconds: float
) -> RecordingCountdownVisual:
    bounded_total = max(1.0, float(max_seconds))
    bounded_remaining = min(max(float(seconds_remaining), 0.0), bounded_total)
    minutes, seconds = divmod(int(math.ceil(bounded_remaining)), 60)
    return RecordingCountdownVisual(
        text=f"{minutes}:{seconds:02d}",
        urgent=bounded_remaining <= _COUNTDOWN_URGENT_THRESHOLD_S,
    )


def waveform_heights(level: float, t: float, count: int = _BAR_COUNT) -> list[float]:
    """Bar heights for a still, centered bell that swells with *level* (0..1).

    The ends stay at the dot height; only the middle grows. A slow per-bar
    sway keeps it alive without anything scrolling sideways.
    """
    center = (count - 1) / 2
    heights = []
    for i in range(count):
        envelope = math.exp(-(((i - center) / (center * _ENVELOPE_WIDTH * 2)) ** 2) * 2)
        sway = 0.82 + 0.18 * math.sin(t * 2.4 + i * 0.9)
        heights.append(_BAR_MIN_H + (_BAR_MAX_H - _BAR_MIN_H) * level * envelope * sway)
    return heights


def format_hotkey(hotkey: str) -> str:
    """'ctrl+shift+space' -> '⌃⇧Space' on macOS, 'Ctrl+Shift+Space' elsewhere."""
    parts = [part.strip() for part in hotkey.split("+")]
    if is_macos():
        symbols = {"ctrl": "⌃", "shift": "⇧", "alt": "⌥"}
        return "".join(symbols.get(p.lower(), p.capitalize()) for p in parts)
    return "+".join(p.capitalize() for p in parts)


def _approach(current: float, target: float, rate: float) -> float:
    return current + (target - current) * rate


class OverlayWidget(QWidget):
    """Frameless, always-on-top status pill shown near the text caret.

    RECORDING draws a still bell-shaped waveform driven by the live microphone
    level from *level_source*, with the red recording dot. On macOS, hovering
    it reveals cancel / elapsed time / finish controls with shortcut hints.
    TRANSCRIBING and POLISHING show the current stage; DONE / PASTED / ERROR a
    glyph and a short label. The capsule morphs between states and fades.
    """

    cancel_requested = Signal()
    finish_requested = Signal()

    def __init__(
        self,
        overlay_position: str = "bottom-center",
        *,
        level_source: Callable[[], float] | None = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._state = OverlayState.HIDDEN
        self._painted_state = OverlayState.HIDDEN  # keeps content while fading out
        self._overlay_position = overlay_position
        self._anchored = False  # True while placed over a text caret
        self._level_source = level_source
        self._recording_countdown_visual: RecordingCountdownVisual | None = None
        self._cancel_keys: list[str] = []
        self._finish_keys: list[str] = []
        # Hover controls need mouse input; Windows keeps the click-through overlay.
        self._interactive = is_macos()

        self._level = 0.0
        self._hover = 0.0  # 0..1 cross-fade between waveform and controls
        self._hovered_button: str | None = None
        self._opacity = 0.0
        self._capsule_w = float(_CAPSULE_H)
        self._phase_started = time.monotonic()

        if is_macos():
            self.setWindowFlags(
                Qt.WindowType.FramelessWindowHint
                | Qt.WindowType.WindowStaysOnTopHint
                | Qt.WindowType.WindowDoesNotAcceptFocus
                | Qt.WindowType.BypassWindowManagerHint
                # The system shadow follows a stale alpha mask while the capsule morphs.
                | Qt.WindowType.NoDropShadowWindowHint
            )
            self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        else:
            self.setWindowFlags(
                Qt.WindowType.FramelessWindowHint
                | Qt.WindowType.WindowStaysOnTopHint
                | Qt.WindowType.Tool
                | Qt.WindowType.WindowTransparentForInput
            )
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedSize(_WIN_W, _WIN_H)

        self._tick_timer = QTimer(self)
        self._tick_timer.setInterval(_TICK_MS)
        self._tick_timer.timeout.connect(self._tick)

        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.timeout.connect(self._do_hide)

        self._panel = None
        if QApplication.platformName() == "cocoa":
            # AppKit needs NonactivatingPanel at creation time, before Qt shows the view.
            import objc
            from AppKit import (
                NSBackingStoreBuffered, NSColor, NSModalPanelWindowLevel, NSPanel,
                NSWindowCollectionBehaviorFullScreenAuxiliary,
                NSWindowCollectionBehaviorMoveToActiveSpace, NSWindowStyleMaskNonactivatingPanel,
            )

            self._panel = NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(
                ((0, 0), (_WIN_W, _WIN_H)), NSWindowStyleMaskNonactivatingPanel,
                NSBackingStoreBuffered, False,
            )
            self._panel.setHidesOnDeactivate_(False)
            self._panel.setOpaque_(False)
            self._panel.setBackgroundColor_(NSColor.clearColor())
            self._panel.setHasShadow_(False)
            self._panel.setLevel_(NSModalPanelWindowLevel)
            self._panel.setCollectionBehavior_(
                NSWindowCollectionBehaviorFullScreenAuxiliary | NSWindowCollectionBehaviorMoveToActiveSpace
            )
            self._panel.contentView().addSubview_(objc.objc_object(c_void_p=int(self.winId())))
        self._reposition()

    def _move_overlay(self, x: int, y: int) -> None:
        if self._panel is None:
            self.move(x, y)
        else:
            # AppKit's origin is the bottom left of the primary screen.
            self._panel.setFrameTopLeftPoint_((x, QApplication.primaryScreen().size().height() - y))

    # ---------- Public API ----------

    def set_recording_countdown(
        self, seconds_remaining: float, max_seconds: float
    ) -> None:
        self._recording_countdown_visual = build_recording_countdown_visual(
            seconds_remaining, max_seconds
        )

    def clear_recording_countdown(self) -> None:
        self._recording_countdown_visual = None

    def set_shortcut_hints(self, cancel_keys: list[str], finish_keys: list[str]) -> None:
        """Keycaps shown in the hover tooltips, e.g. ``["Esc"]`` and ``["↵", "⌃⇧Space"]``."""
        self._cancel_keys = list(cancel_keys)
        self._finish_keys = list(finish_keys)

    def place_near(self, rect: tuple[float, float, float, float] | None) -> None:
        """Float the capsule just above *rect* (the caret, in global points).

        Falls back to the configured screen corner when *rect* is None.
        """
        if rect is None:
            self._anchored = False
            self._reposition()
            return
        x, y, w, h = rect
        screen = QApplication.screenAt(QPoint(int(x), int(y))) or QApplication.primaryScreen()
        if screen is None:
            return
        self._anchored = True
        avail = screen.availableGeometry()
        capsule_top_in_window = _WIN_H - _CAPSULE_BOTTOM_PAD - _CAPSULE_H
        center_x = x + min(w, 120.0) / 2  # a caret is ~1 pt wide; a whole field is not
        top = y - _ANCHOR_GAP - _CAPSULE_H - capsule_top_in_window
        if top < avail.top():  # no room above: go below the caret
            top = y + h + _ANCHOR_GAP - capsule_top_in_window
        left = center_x - _WIN_W / 2
        left = min(max(left, avail.left()), avail.right() - _WIN_W)
        top = min(max(top, avail.top()), avail.bottom() - _WIN_H)
        self._move_overlay(int(left), int(top))

    def show_state(self, state: OverlayState) -> None:
        """Transition to *state*, managing fade, morph and auto-hide."""
        self._hide_timer.stop()
        self._state = state

        if state != OverlayState.RECORDING:
            self._recording_countdown_visual = None
            self._set_mouse_input(False)

        if state == OverlayState.HIDDEN:
            return  # _tick fades out and hides

        if state == OverlayState.RECORDING:
            self._level = 0.0
            self._hover = 0.0
            self._hovered_button = None
            self._set_mouse_input(self._interactive)

        if not self.isVisible():
            self._capsule_w = float(_CAPSULE_H)  # grow out of a circle
        self._phase_started = time.monotonic()
        self._painted_state = state
        self.show()
        if self._panel is not None:
            self._panel.orderFrontRegardless()
        self._tick_timer.start()

        if state in _HIDE_DELAY_MS:
            self._hide_timer.start(_HIDE_DELAY_MS[state])

    # ---------- Internals ----------

    def _set_mouse_input(self, enabled: bool) -> None:
        if self._panel is not None:
            self._panel.setIgnoresMouseEvents_(not enabled)
        if is_macos():
            self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, not enabled)

    def _do_hide(self) -> None:
        self._state = OverlayState.HIDDEN

    def _tick(self) -> None:
        if self._state == OverlayState.RECORDING:
            if self._level_source is not None:
                target = max(0.0, min(1.0, float(self._level_source())))
                rate = _ATTACK if target > self._level else _RELEASE
                self._level = _approach(self._level, target, rate)
            if self._interactive:
                # Polled: a menu-bar app never gets enter/leave events while inactive.
                self._update_hover(QPointF(self.mapFromGlobal(QCursor.pos())))

        self._capsule_w = _approach(self._capsule_w, self._target_width(), 0.22)

        if self._state == OverlayState.HIDDEN:
            self._opacity = max(0.0, self._opacity - 0.12)
            if self._opacity <= 0.0:
                self._tick_timer.stop()
                self._painted_state = OverlayState.HIDDEN
                self.hide()
                if self._panel is not None:
                    self._panel.orderOut_(None)
                return
        else:
            self._opacity = min(1.0, self._opacity + 0.15)
        self.update()

    def _update_hover(self, pos: QPointF) -> None:
        capsule = self._capsule_rect()
        inside = capsule.adjusted(-4, -4, 4, 4).contains(pos)
        self._hover = _approach(self._hover, 1.0 if inside else 0.0, 0.2)
        self._hovered_button = None
        if inside:
            for name, rect in self._button_rects(capsule).items():
                if rect.adjusted(-3, -3, 3, 3).contains(pos):
                    self._hovered_button = name

    def mousePressEvent(self, a0: QMouseEvent | None) -> None:  # noqa: N802
        if a0 is None or self._state != OverlayState.RECORDING:
            return
        for name, rect in self._button_rects(self._capsule_rect()).items():
            if rect.adjusted(-3, -3, 3, 3).contains(a0.position()):
                (self.cancel_requested if name == "cancel" else self.finish_requested).emit()
                return

    def _label_font(self, size: int = 13) -> QFont:
        font = QFont(ui_font_family())
        font.setPixelSize(size)
        font.setWeight(QFont.Weight.DemiBold)
        return font

    def _countdown_text(self) -> str | None:
        visual = self._recording_countdown_visual
        if self._painted_state == OverlayState.RECORDING and visual and visual.urgent:
            return visual.text
        return None

    def _elapsed_text(self) -> str:
        minutes, seconds = divmod(int(time.monotonic() - self._phase_started), 60)
        return f"{minutes}:{seconds:02d}"

    def _leading_width(self) -> float:
        """Width of the slot before the bars / label: dot, countdown or glyph."""
        countdown = self._countdown_text()
        if countdown is not None:
            return QFontMetricsF(self._label_font()).horizontalAdvance(countdown) + 10
        return 18.0

    def _target_width(self) -> float:
        state = self._painted_state
        if state == OverlayState.RECORDING:
            bars = _BAR_COUNT * (_BAR_W + _BAR_GAP) - _BAR_GAP
            return 2 * _PAD_X + self._leading_width() + bars
        if state in _PROCESSING_STATES:
            bars = _TRANSCRIBING_BARS * (_BAR_W + 2.0) - 2.0
            text_w = QFontMetricsF(self._label_font()).horizontalAdvance(_STATE_LABELS[state])
            return 2 * _PAD_X + bars + 10 + text_w
        if state in _STATE_LABELS:
            text_w = QFontMetricsF(self._label_font()).horizontalAdvance(_STATE_LABELS[state])
            return 2 * _PAD_X + self._leading_width() + text_w
        return float(_CAPSULE_H)

    def _capsule_rect(self) -> QRectF:
        w = min(self._capsule_w, _WIN_W - 8.0)
        y = _WIN_H - _CAPSULE_BOTTOM_PAD - _CAPSULE_H
        pos = self._overlay_position
        if self._anchored:
            x = (_WIN_W - w) / 2
        elif pos.endswith("right"):
            x = _WIN_W - 4.0 - w
        elif pos.endswith("left"):
            x = 4.0
        else:
            x = (_WIN_W - w) / 2
        return QRectF(x, y, w, _CAPSULE_H)

    def _button_rects(self, capsule: QRectF) -> dict[str, QRectF]:
        d = 2 * _BUTTON_R
        cy = capsule.center().y()
        inset = (_CAPSULE_H - d) / 2
        return {
            "cancel": QRectF(capsule.left() + inset, cy - _BUTTON_R, d, d),
            "finish": QRectF(capsule.right() - inset - d, cy - _BUTTON_R, d, d),
        }

    def paintEvent(self, a0: QPaintEvent | None) -> None:  # noqa: N802
        state = self._painted_state
        if state == OverlayState.HIDDEN:
            return

        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setOpacity(self._opacity)

        capsule = self._capsule_rect()
        radius = _CAPSULE_H / 2

        # Soft shadow: a few widening low-alpha rings under the capsule.
        p.setPen(Qt.PenStyle.NoPen)
        for spread, alpha in ((6, 14), (4, 22), (2, 34)):
            p.setBrush(QColor(0, 0, 0, alpha))
            r = capsule.adjusted(-spread, -spread + 2, spread, spread + 2)
            p.drawRoundedRect(r, radius + spread, radius + spread)

        p.setBrush(_BG)
        p.setPen(QPen(_BORDER, 1.0))
        p.drawRoundedRect(capsule, radius, radius)

        if state == OverlayState.RECORDING and self._hovered_button is not None:
            self._paint_tooltip(p, capsule)

        clip = QPainterPath()
        clip.addRoundedRect(capsule, radius, radius)
        p.setClipPath(clip)

        if state == OverlayState.RECORDING:
            self._paint_recording(p, capsule)
        elif state in _PROCESSING_STATES:
            self._paint_processing(p, capsule, state)
        else:
            self._paint_result(p, capsule, state)
        p.end()

    def _paint_bars(
        self, p: QPainter, left: float, cy: float, heights: list[float], color: QColor,
        bar_w: float = _BAR_W, gap: float = _BAR_GAP,
    ) -> None:
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(color)
        x = left
        for h in heights:
            h = max(h, bar_w)
            p.drawRoundedRect(QRectF(x, cy - h / 2, bar_w, h), bar_w / 2, bar_w / 2)
            x += bar_w + gap

    def _paint_dot(self, p: QPainter, cx: float, cy: float, alpha: float) -> None:
        dot_r = 3.5 + 1.0 * self._level
        color = QColor(_RED)
        color.setAlphaF(alpha)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(color)
        p.drawEllipse(QRectF(cx - dot_r, cy - dot_r, 2 * dot_r, 2 * dot_r))

    def _paint_recording(self, p: QPainter, capsule: QRectF) -> None:
        cy = capsule.center().y()
        lead = self._leading_width()
        idle = 1.0 - self._hover
        countdown = self._countdown_text()
        if countdown is not None:
            color = QColor(_AMBER)
            color.setAlphaF(idle)
            p.setFont(self._label_font())
            p.setPen(color)
            p.drawText(
                QRectF(capsule.left() + _PAD_X, capsule.top(), lead, capsule.height()),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                countdown,
            )
        else:
            self._paint_dot(p, capsule.left() + _PAD_X + 4, cy, idle)

        bars_w = _BAR_COUNT * (_BAR_W + _BAR_GAP) - _BAR_GAP
        t = time.monotonic() - self._phase_started
        wave = QColor(_FG)
        wave.setAlphaF(_FG.alphaF() * (1.0 - 0.85 * self._hover))
        # Anchored right so the strip slides in while the capsule grows.
        self._paint_bars(
            p, capsule.right() - _PAD_X - bars_w, cy, waveform_heights(self._level, t), wave
        )

        if self._hover > 0.01:
            self._paint_controls(p, capsule)

    def _paint_controls(self, p: QPainter, capsule: QRectF) -> None:
        alpha = self._hover
        cy = capsule.center().y()
        buttons = self._button_rects(capsule)
        for name, rect in buttons.items():
            bg = QColor(_BUTTON_BG)
            bg.setAlphaF(bg.alphaF() * alpha * (2.0 if name == self._hovered_button else 1.0))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(bg)
            p.drawEllipse(rect)
            pen_color = QColor(_FG)
            pen_color.setAlphaF(alpha)
            pen = QPen(pen_color, 1.8)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            c = rect.center()
            path = QPainterPath()
            if name == "cancel":
                path.moveTo(c.x() - 4, c.y() - 4)
                path.lineTo(c.x() + 4, c.y() + 4)
                path.moveTo(c.x() + 4, c.y() - 4)
                path.lineTo(c.x() - 4, c.y() + 4)
            else:
                path.moveTo(c.x() - 4.5, c.y())
                path.lineTo(c.x() - 1.5, c.y() + 3.5)
                path.lineTo(c.x() + 4.5, c.y() - 3.5)
            p.drawPath(path)

        font = self._label_font()
        text = self._elapsed_text()
        text_w = QFontMetricsF(font).horizontalAdvance(text)
        middle = (buttons["cancel"].right() + buttons["finish"].left()) / 2
        dot_gap = 12.0
        left = middle - (text_w + dot_gap) / 2
        self._paint_dot(p, left + 3, cy, alpha)
        color = QColor(_FG)
        color.setAlphaF(alpha)
        p.setFont(font)
        p.setPen(color)
        p.drawText(
            QRectF(left + dot_gap, capsule.top(), text_w + 2, capsule.height()),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            text,
        )

    def _paint_tooltip(self, p: QPainter, capsule: QRectF) -> None:
        if self._hovered_button == "cancel":
            label, keys = "Cancel", self._cancel_keys
        else:
            label, keys = "Finish dictation", self._finish_keys
        font = self._label_font(12)
        metrics = QFontMetricsF(font)
        pieces: list[tuple[str, bool]] = [(label, False)]
        for i, key in enumerate(keys):
            if i:
                pieces.append(("or", False))
            pieces.append((key, True))
        gap, cap_pad = 6.0, 5.0
        widths = [
            metrics.horizontalAdvance(text) + (2 * cap_pad if cap else 0) for text, cap in pieces
        ]
        width = sum(widths) + gap * (len(pieces) - 1) + 20
        height = 24.0
        x = min(max(capsule.center().x() - width / 2, 2.0), _WIN_W - width - 2.0)
        box = QRectF(x, capsule.top() - height - 6, width, height)

        p.save()
        p.setOpacity(self._opacity * self._hover)
        p.setPen(QPen(_BORDER, 1.0))
        p.setBrush(_BG)
        p.drawRoundedRect(box, 7, 7)
        p.setFont(font)
        cursor = box.left() + 10
        for (text, cap), w in zip(pieces, widths):
            if cap:
                key_box = QRectF(cursor, box.center().y() - 9, w, 18)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(_KEYCAP_BG)
                p.drawRoundedRect(key_box, 4, 4)
                p.setPen(_FG)
                p.drawText(key_box, Qt.AlignmentFlag.AlignCenter, text)
            else:
                p.setPen(_FG if text != "or" else _MUTED)
                p.drawText(
                    QRectF(cursor, box.top(), w, box.height()),
                    Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                    text,
                )
            cursor += w + gap
        p.restore()

    def _paint_processing(self, p: QPainter, capsule: QRectF, state: OverlayState) -> None:
        t = time.monotonic() - self._phase_started
        heights = [
            4.0 + 8.0 * (0.5 + 0.5 * math.sin(t * 4.0 - i * 0.9))
            for i in range(_TRANSCRIBING_BARS)
        ]
        bars_w = _TRANSCRIBING_BARS * (_BAR_W + 2.0) - 2.0
        color = QColor(_AMBER if state == OverlayState.POLISHING else _FG)
        color.setAlpha(190)
        left = capsule.left() + _PAD_X
        self._paint_bars(p, left, capsule.center().y(), heights, color)

        p.setFont(self._label_font())
        p.setPen(_FG)
        text_left = left + bars_w + 10
        p.drawText(
            QRectF(text_left, capsule.top(), capsule.right() - text_left, capsule.height()),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            _STATE_LABELS[state],
        )

    def _paint_result(self, p: QPainter, capsule: QRectF, state: OverlayState) -> None:
        cy = capsule.center().y()
        gx = capsule.left() + _PAD_X + 5
        color = _RED if state == OverlayState.ERROR else _GREEN
        pen = QPen(color, 2.2)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        path = QPainterPath()
        if state == OverlayState.ERROR:
            path.moveTo(gx - 4, cy - 4)
            path.lineTo(gx + 4, cy + 4)
            path.moveTo(gx + 4, cy - 4)
            path.lineTo(gx - 4, cy + 4)
        else:
            path.moveTo(gx - 5, cy)
            path.lineTo(gx - 1.5, cy + 3.5)
            path.lineTo(gx + 5, cy - 4)
        p.drawPath(path)

        p.setFont(self._label_font())
        p.setPen(_FG)
        text_left = capsule.left() + _PAD_X + self._leading_width()
        p.drawText(
            QRectF(text_left, capsule.top(), capsule.right() - text_left, capsule.height()),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            _STATE_LABELS[state],
        )

    def _reposition(self) -> None:
        """Move to the configured corner of the primary screen."""
        screen = QApplication.primaryScreen()
        if screen is None:
            return
        avail = screen.availableGeometry()
        w, h = self.width(), self.height()
        pos = self._overlay_position

        cx = avail.left() + (avail.width() - w) // 2

        if pos == "bottom-right":
            x, y = avail.right() - w - _MARGIN, avail.bottom() - h - _MARGIN
        elif pos == "bottom-left":
            x, y = avail.left() + _MARGIN, avail.bottom() - h - _MARGIN
        elif pos == "bottom-center":
            x, y = cx, avail.bottom() - h - _MARGIN
        elif pos == "top-right":
            x, y = avail.right() - w - _MARGIN, avail.top() + _MARGIN
        elif pos == "top-left":
            x, y = avail.left() + _MARGIN, avail.top() + _MARGIN
        elif pos == "top-center":
            x, y = cx, avail.top() + _MARGIN
        else:
            x, y = cx, avail.bottom() - h - _MARGIN

        self._move_overlay(x, y)
