"""Secrets in the system keychain, read as rarely as possible.

On macOS, reading a keychain item's data asks for the login password unless the
app's signature is on the item's access list. Checking that an item exists reads
only its attributes, which never asks. So spkup checks existence to draw
Settings, reads a secret only when a feature uses it, and keeps the value in
memory for the rest of the process.
"""

from __future__ import annotations

import logging
import threading

import keyring

from spkup.platform_support import is_macos

_log = logging.getLogger(__name__)
_cache: dict[tuple[str, str], str | None] = {}
_lock = threading.Lock()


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
    with _lock:
        if (service, username) in _cache:
            return _cache[(service, username)] is not None
    try:
        if is_macos():
            return _macos_item_exists(service, username)
        # Windows Credential Manager never prompts, so a plain read is fine.
        return keyring.get_password(service, username) is not None
    except Exception as exc:
        _log.warning("Could not check the keychain for %s/%s: %s", service, username, exc)
        return False


def get_secret(service: str, username: str) -> str | None:
    """Read a secret once per process; later calls reuse the value."""
    with _lock:
        if (service, username) in _cache:
            return _cache[(service, username)]
        # Exceptions propagate uncached, so a cancelled prompt can be retried later.
        value = keyring.get_password(service, username)
        _cache[(service, username)] = value
        return value


def set_secret(service: str, username: str, value: str) -> None:
    with _lock:
        keyring.set_password(service, username, value)
        _cache[(service, username)] = value
