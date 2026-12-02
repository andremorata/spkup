from __future__ import annotations

import functools
import sys

from spkup.platform_support import is_macos, supports_autostart

try:
    import winreg as _winreg
except ImportError:
    _winreg = None

_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
_APP_NAME = "spkup"

# SMAppServiceStatus values from <ServiceManagement/SMAppService.h>.
_SM_ENABLED = 1
_SM_REQUIRES_APPROVAL = 2


class AutostartUnavailableError(RuntimeError):
    """Raised when login autostart is not supported on the current platform."""


def autostart_available() -> bool:
    """True when this process can register itself to start on login.

    macOS registers the running .app bundle, so a dev checkout (plain python) cannot.
    """
    if not supports_autostart():
        return False
    if is_macos():
        return bool(getattr(sys, "frozen", False))
    return _winreg is not None


def _require_available() -> None:
    if not autostart_available():
        raise AutostartUnavailableError(
            "Start on login needs Windows or the packaged macOS app."
        )


@functools.cache
def _sm_app_service_class():
    """SMAppService through pyobjc-core alone, without the ServiceManagement wrapper package."""
    import objc

    objc.loadBundle(
        "ServiceManagement",
        {},
        bundle_path="/System/Library/Frameworks/ServiceManagement.framework",
    )
    for selector in (b"registerAndReturnError:", b"unregisterAndReturnError:"):
        objc.registerMetaDataForSelector(
            b"SMAppService", selector, {"arguments": {2: {"type_modifier": objc._C_OUT}}}
        )
    return objc.lookUpClass("SMAppService")


def _exe_command() -> str:
    """Return the command that launches spkup in dev or frozen mode."""
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}"'
    return f'"{sys.executable}" -m spkup'


def enable_autostart() -> None:
    """Register spkup to start when the current user logs in."""
    _require_available()
    if is_macos():
        service_class = _sm_app_service_class()
        service = service_class.mainAppService()
        ok, error = service.registerAndReturnError_(None)
        if not ok:
            raise RuntimeError(f"Could not add spkup to Login Items: {error}")
        if service.status() == _SM_REQUIRES_APPROVAL:
            service_class.openSystemSettingsLoginItems()
        return
    with _winreg.OpenKey(
        _winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, _winreg.KEY_SET_VALUE
    ) as key:
        _winreg.SetValueEx(key, _APP_NAME, 0, _winreg.REG_SZ, _exe_command())


def disable_autostart() -> None:
    """Stop spkup from starting on login; does nothing if it is not registered."""
    _require_available()
    if is_macos():
        service = _sm_app_service_class().mainAppService()
        # unregister fails when nothing is registered, so check first.
        if service.status() not in (_SM_ENABLED, _SM_REQUIRES_APPROVAL):
            return
        ok, error = service.unregisterAndReturnError_(None)
        if not ok:
            raise RuntimeError(f"Could not remove spkup from Login Items: {error}")
        return
    try:
        with _winreg.OpenKey(
            _winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, _winreg.KEY_SET_VALUE
        ) as key:
            _winreg.DeleteValue(key, _APP_NAME)
    except FileNotFoundError:
        pass


def is_autostart_enabled() -> bool:
    """Read the state from the system: the Run key on Windows, Login Items on macOS."""
    if not autostart_available():
        return False
    if is_macos():
        return _sm_app_service_class().mainAppService().status() == _SM_ENABLED
    try:
        with _winreg.OpenKey(_winreg.HKEY_CURRENT_USER, _RUN_KEY) as key:
            _winreg.QueryValueEx(key, _APP_NAME)
        return True
    except FileNotFoundError:
        return False
