"""System keychain access with macOS interaction disabled."""

from __future__ import annotations

import logging
import threading
from contextlib import contextmanager

import keyring

from spkup.platform_support import is_macos

_log = logging.getLogger(__name__)
_cache: dict[tuple[str, str], str | None] = {}
_lock = threading.Lock()
_read_warnings: set[str] = set()


@contextmanager
def _keychain_access():
    if not is_macos():
        yield
        return

    from ctypes import POINTER, byref, c_int32, c_ubyte

    from keyring.backends.macOS import api

    get_allowed = api._sec.SecKeychainGetUserInteractionAllowed
    get_allowed.argtypes = (POINTER(c_ubyte),)
    get_allowed.restype = c_int32
    set_allowed = api._sec.SecKeychainSetUserInteractionAllowed
    set_allowed.argtypes = (c_ubyte,)
    set_allowed.restype = c_int32
    previous = c_ubyte()
    api.Error.raise_for_status(get_allowed(byref(previous)))
    api.Error.raise_for_status(set_allowed(False))
    try:
        yield
    finally:
        status = set_allowed(previous.value)
        if status:
            _log.warning("Could not restore Keychain interaction (status %s)", status)


def _macos_item_exists(service: str, username: str) -> bool:
    from ctypes import CDLL, byref, c_void_p
    from ctypes.util import find_library

    from keyring.backends.macOS import api

    cf_release = CDLL(find_library("CoreFoundation")).CFRelease
    cf_release.argtypes = (c_void_p,)

    query = api.create_query(
        kSecClass=api.k_("kSecClassGenericPassword"),
        kSecMatchLimit=api.k_("kSecMatchLimitOne"),
        kSecAttrService=service,
        kSecAttrAccount=username,
        kSecReturnAttributes=True,
    )
    result = c_void_p()
    status = api.SecItemCopyMatching(query, byref(result))
    if result.value:
        cf_release(result)
    cf_release(query)
    if status not in (0, api.error.item_not_found):
        _log.warning("Keychain lookup for %s/%s failed with status %s", service, username, status)
    return status == 0


def has_secret(service: str, username: str) -> bool:
    """Return True when a secret is stored, without reading its value on macOS."""
    try:
        with _lock:
            if (service, username) in _cache:
                return _cache[(service, username)] is not None
            with _keychain_access():
                if is_macos():
                    return _macos_item_exists(service, username)
                return keyring.get_password(service, username) is not None
    except Exception:
        _log.warning("Could not check the keychain for %s/%s", service, username)
        return False


def get_secret(service: str, username: str) -> str | None:
    """Read a secret once per process; later calls reuse the value."""
    with _lock:
        if (service, username) in _cache:
            return _cache[(service, username)]
        with _keychain_access():
            value = keyring.get_password(service, username)
        _cache[(service, username)] = value
        return value


def set_secret(service: str, username: str, value: str) -> None:
    with _lock, _keychain_access():
        if is_macos():
            _macos_set_password(service, username, value)
        else:
            keyring.set_password(service, username, value)
        _cache[(service, username)] = value


def _macos_set_password(service: str, username: str, value: str) -> None:
    from ctypes import CDLL, c_char_p, c_long, c_void_p
    from ctypes.util import find_library

    from keyring.backends.macOS import api

    core = CDLL(find_library("CoreFoundation"))
    core.CFDataCreate.argtypes = (c_void_p, c_char_p, c_long)
    core.CFDataCreate.restype = c_void_p
    core.CFRelease.argtypes = (c_void_p,)
    core.CFRelease.restype = None
    update = api._sec.SecItemUpdate
    update.argtypes = (c_void_p, c_void_p)
    update.restype = api.OS_status
    fields = {
        "kSecClass": api.k_("kSecClassGenericPassword"),
        "kSecAttrService": service,
        "kSecAttrAccount": username,
    }
    encoded = value.encode("utf-8")
    data = c_void_p(core.CFDataCreate(None, encoded, len(encoded)))
    query = api.create_query(**fields)
    changes = api.create_query(kSecValueData=data)
    try:
        # keyring's macOS setter deletes before adding. An update keeps the old
        # key intact if the Keychain refuses an overwrite.
        status = update(query, changes)
        if status == api.error.item_not_found:
            item = api.create_query(**fields, kSecValueData=data)
            try:
                status = api.SecItemAdd(item, None)
            finally:
                core.CFRelease(item)
        api.Error.raise_for_status(status)
    finally:
        for ref in (changes, query, data):
            core.CFRelease(ref)


def delete_secret(service: str, username: str) -> None:
    with _lock, _keychain_access():
        keyring.delete_password(service, username)
        _cache[(service, username)] = None


def key_read_warning(provider: str) -> str | None:
    """Build the credential access notice once per provider per session."""
    with _lock:
        if provider in _read_warnings:
            return None
        _read_warnings.add(provider)
    _log.warning("Could not read the saved %s key", provider)
    return f"Could not read the saved {provider} key. Enter it again in Settings."
