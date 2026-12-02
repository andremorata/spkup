"""macOS Accessibility and Input Monitoring permission helpers.

The global push-to-talk hotkey relies on `pynput`, which on macOS observes
keyboard events through a CGEventTap. That tap is gated by two TCC grants:

1. **Input Monitoring** — required for the event tap to receive keyboard
   events (Privacy & Security → Privacy → Input Monitoring).
2. **Accessibility** — sometimes also required depending on how pynput
   interacts with the system (Privacy & Security → Privacy → Accessibility).

Without Input Monitoring, `pynput` silently receives no events and the hotkey
appears dead, so spkup needs to detect the state and guide the user to grant it.

There is no equivalent gate on Windows/Linux, so every function treats those
platforms as already trusted and no-ops.
"""

from __future__ import annotations

import logging
import subprocess

from spkup.platform_support import is_macos

_log = logging.getLogger(__name__)

# Deep link to the Input Monitoring pane in System Settings.
INPUT_MONITORING_SETTINGS_URL = (
    "x-apple.systempreferences:com.apple.preference.security?Privacy_ListenEvent"
)
# Deep link to the Accessibility pane in System Settings.
ACCESSIBILITY_SETTINGS_URL = (
    "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility"
)


def input_monitoring_required(sys_platform: str | None = None) -> bool:
    """Whether the running platform gates global input on Input Monitoring."""
    return is_macos(sys_platform)


def accessibility_required(sys_platform: str | None = None) -> bool:
    """Whether the running platform gates global input on Accessibility."""
    return is_macos(sys_platform)


def is_input_monitoring_trusted(sys_platform: str | None = None) -> bool:
    """Return True when the process may observe global keyboard events via CGEventTap.

    On non-macOS platforms there is no such gate, so this is always True. On
    macOS it asks ``CGPreflightListenEventAccess``, which answers for the
    *responsible* app: the ``.app`` bundle when packaged, or the terminal that
    launched ``python -m spkup`` in development.

    If Quartz is unavailable or the call fails, returns True so spkup never
    nags the user about a state it cannot actually verify.
    """
    if not is_macos(sys_platform):
        return True
    try:
        from Quartz import CGPreflightListenEventAccess
    except Exception:  # pragma: no cover - pyobjc Quartz ships with pynput
        _log.warning("Quartz unavailable; skipping Input Monitoring check")
        return True
    try:
        return bool(CGPreflightListenEventAccess())
    except Exception:  # pragma: no cover - defensive
        _log.exception("CGPreflightListenEventAccess() failed")
        return True


def is_accessibility_trusted(sys_platform: str | None = None) -> bool:
    """Return True when the process may observe global keyboard events.

    On non-macOS platforms there is no such gate, so this is always True. On
    macOS it queries ``AXIsProcessTrusted``. If pyobjc is somehow unavailable
    or the call fails, it returns True so spkup never nags the user about a
    state it cannot actually verify.
    """
    if not is_macos(sys_platform):
        return True
    try:
        from ApplicationServices import AXIsProcessTrusted
    except Exception:  # pragma: no cover - pyobjc ships transitively with pynput
        _log.warning("ApplicationServices unavailable; skipping Accessibility check")
        return True
    try:
        return bool(AXIsProcessTrusted())
    except Exception:  # pragma: no cover - defensive
        _log.exception("AXIsProcessTrusted() failed")
        return True


def request_input_monitoring_trust(sys_platform: str | None = None) -> bool:
    """Ask macOS for Input Monitoring and return the current trust state.

    ``CGRequestListenEventAccess`` shows the native prompt the first time and
    adds the responsible app to the Input Monitoring list, so the user only has
    to flip its toggle. Later calls return silently. Falls back to opening the
    settings pane if the call is unavailable. No-op / always True off macOS.
    """
    if not is_macos(sys_platform):
        return True
    try:
        from Quartz import CGRequestListenEventAccess

        return bool(CGRequestListenEventAccess())
    except Exception:  # pragma: no cover - defensive
        _log.exception("CGRequestListenEventAccess() failed; opening settings instead")
        open_input_monitoring_settings(sys_platform)
        return is_input_monitoring_trusted(sys_platform)


def request_accessibility_trust(sys_platform: str | None = None) -> bool:
    """Surface the native Accessibility prompt if the grant is missing.

    Returns the current trust state. When untrusted, macOS shows its standard
    dialog (with an "Open System Settings" button) the first time this is
    called for the process. No-op / always True off macOS.
    """
    if not is_macos(sys_platform):
        return True
    try:
        from ApplicationServices import (
            AXIsProcessTrustedWithOptions,
            kAXTrustedCheckOptionPrompt,
        )
    except Exception:  # pragma: no cover - pyobjc ships transitively with pynput
        _log.warning("ApplicationServices unavailable; skipping Accessibility prompt")
        return True
    try:
        return bool(AXIsProcessTrustedWithOptions({kAXTrustedCheckOptionPrompt: True}))
    except Exception:  # pragma: no cover - defensive
        _log.exception("AXIsProcessTrustedWithOptions() failed")
        return is_accessibility_trusted(sys_platform)


def open_input_monitoring_settings(sys_platform: str | None = None) -> None:
    """Open the Input Monitoring pane in System Settings. No-op off macOS."""
    if not is_macos(sys_platform):
        return
    try:
        subprocess.run(["open", INPUT_MONITORING_SETTINGS_URL], check=False)
    except Exception:  # pragma: no cover - defensive
        _log.exception("Failed to open Input Monitoring settings")


def open_accessibility_settings(sys_platform: str | None = None) -> None:
    """Open the Accessibility pane in System Settings. No-op off macOS."""
    if not is_macos(sys_platform):
        return
    try:
        subprocess.run(["open", ACCESSIBILITY_SETTINGS_URL], check=False)
    except Exception:  # pragma: no cover - defensive
        _log.exception("Failed to open Accessibility settings")


def frontmost_app(sys_platform: str | None = None):
    """The app that owns keyboard focus (an ``NSRunningApplication``), or None off macOS."""
    if not is_macos(sys_platform):
        return None
    try:
        from AppKit import NSWorkspace

        return NSWorkspace.sharedWorkspace().frontmostApplication()
    except Exception:  # pragma: no cover - defensive
        _log.exception("Could not read the frontmost app")
        return None


def reactivate_if_needed(app) -> bool:
    """Give focus back to *app* when a click on the overlay made spkup active.

    Returns True when it had to, so the caller waits a moment before pasting.
    """
    if app is None:
        return False
    try:
        from AppKit import NSRunningApplication

        if not NSRunningApplication.currentApplication().isActive():
            return False
        return bool(app.activateWithOptions_(0))
    except Exception:  # pragma: no cover - defensive
        _log.exception("Could not reactivate the target app")
        return False


def focused_text_rect(app=None) -> tuple[float, float, float, float] | None:
    """Screen rect ``(x, y, w, h)`` of the caret in *app*, else of its focused element.

    Coordinates are top-left based points, the same space Qt uses for global
    positions on macOS. Returns None when Accessibility is not granted or the
    app exposes nothing.
    """
    if app is None or not is_accessibility_trusted():
        return None
    try:
        from ApplicationServices import (
            AXUIElementCopyAttributeValue,
            AXUIElementCopyParameterizedAttributeValue,
            AXUIElementCreateApplication,
            AXUIElementSetAttributeValue,
            AXUIElementSetMessagingTimeout,
            AXValueGetValue,
            kAXBoundsForRangeParameterizedAttribute,
            kAXFocusedUIElementAttribute,
            kAXPositionAttribute,
            kAXSelectedTextRangeAttribute,
            kAXSizeAttribute,
            kAXValueCGPointType,
            kAXValueCGRectType,
            kAXValueCGSizeType,
        )

        element = AXUIElementCreateApplication(app.processIdentifier())
        # A hung app must not freeze the recording start.
        AXUIElementSetMessagingTimeout(element, 0.2)
        # Electron and Chromium build their accessibility tree only when asked.
        AXUIElementSetAttributeValue(element, "AXManualAccessibility", True)
        _, focused = AXUIElementCopyAttributeValue(element, kAXFocusedUIElementAttribute, None)
        if focused is None:
            return None
        AXUIElementSetMessagingTimeout(focused, 0.2)

        _, text_range = AXUIElementCopyAttributeValue(
            focused, kAXSelectedTextRangeAttribute, None
        )
        if text_range is not None:
            _, bounds = AXUIElementCopyParameterizedAttributeValue(
                focused, kAXBoundsForRangeParameterizedAttribute, text_range, None
            )
            if bounds is not None:
                ok, rect = AXValueGetValue(bounds, kAXValueCGRectType, None)
                if ok and rect.size.height > 0:
                    return (rect.origin.x, rect.origin.y, rect.size.width, rect.size.height)

        _, position = AXUIElementCopyAttributeValue(focused, kAXPositionAttribute, None)
        _, size = AXUIElementCopyAttributeValue(focused, kAXSizeAttribute, None)
        if position is None or size is None:
            return None
        _, point = AXValueGetValue(position, kAXValueCGPointType, None)
        _, extent = AXValueGetValue(size, kAXValueCGSizeType, None)
        return (point.x, point.y, extent.width, extent.height)
    except Exception:
        _log.debug("Could not read the focused text position", exc_info=True)
        return None
