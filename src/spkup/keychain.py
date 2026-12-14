"""System keychain access with macOS interaction disabled."""

from __future__ import annotations

import logging
import threading
from collections.abc import Iterator
from contextlib import contextmanager

import keyring
from keyring.errors import PasswordDeleteError

from spkup.platform_support import is_macos

_log = logging.getLogger(__name__)
_cache: dict[tuple[str, str], str | None] = {}
_lock = threading.Lock()
_read_warnings: set[str] = set()
_unreadable: set[tuple[str, str]] = set()
_REMOVED = "spkup:removed"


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


def has_secret(
    service: str, username: str, *, usable_only: bool = False, check_storage: bool = False
) -> bool:
    """Return True when a secret is stored, without reading its value on macOS."""
    try:
        with _lock:
            if not check_storage and (service, username) in _cache:
                return _cache[(service, username)] is not None
            if usable_only and (service, username) in _unreadable:
                return False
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
        try:
            with _keychain_access():
                value = keyring.get_password(service, username)
        except Exception:
            _unreadable.add((service, username))
            raise
        _unreadable.discard((service, username))
        if value == _REMOVED:
            value = None
        _cache[(service, username)] = value
        return value


def set_secret(service: str, username: str, value: str) -> None:
    with _lock, _keychain_access():
        if is_macos():
            _macos_set_password(service, username, value)
        else:
            keyring.set_password(service, username, value)
        _cache[(service, username)] = value


def preferred_account(username: str) -> str:
    return f"{username}-v2" if is_macos() else username


def api_key_accounts(service: str, username: str, retired: list[str]) -> tuple[str, ...]:
    preferred = preferred_account(username)
    with _lock:
        # Removal clears the cache. A later re-entry can supply a session-only key
        # without allowing a retired credential to be read again after restart.
        use_preferred = preferred not in retired or bool(_cache.get((service, preferred)))
    accounts = (preferred,) if use_preferred else ()
    if preferred != username and username not in retired:
        accounts += (username,)
    return accounts


def iter_secrets(service: str, accounts: tuple[str, ...]) -> Iterator[str]:
    failure = None
    for account in accounts:
        try:
            if value := get_secret(service, account):
                yield value
        except Exception as exc:
            failure = exc
    if failure is not None:
        raise failure


def get_first_secret(service: str, accounts: tuple[str, ...]) -> str | None:
    return next(iter_secrets(service, accounts), None)


def save_api_secret(service: str, username: str, value: str) -> bool:
    """Store the API key, or retain it for this session if macOS cannot verify it."""
    account = preferred_account(username)
    if not is_macos():
        set_secret(service, account, value)
        return True
    with _lock:
        try:
            with _keychain_access():
                _macos_set_password(service, account, value)
                verified = keyring.get_password(service, account) == value
        except Exception:
            verified = False
        _cache[(service, account)] = value
        return verified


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
        if status == api.error.item_not_found and value != _REMOVED:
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
        try:
            keyring.delete_password(service, username)
        except PasswordDeleteError as exc:
            if not is_macos():
                raise
            from keyring.backends.macOS import api

            if not isinstance(exc.__cause__, api.NotFound):
                raise
        _cache[(service, username)] = None


def remove_api_secret(service: str, username: str) -> dict[str, bool]:
    """Map undeletable accounts to whether a non-secret replacement was verified."""
    if not is_macos():
        delete_secret(service, username)
        return {}
    remaining = {}
    for account in (preferred_account(username), username):
        try:
            delete_secret(service, account)
        except Exception:
            # Only after a confirmed deletion. An empty value can leave the key intact.
            try:
                with _lock, _keychain_access():
                    _macos_set_password(service, account, _REMOVED)
                    remaining[account] = keyring.get_password(service, account) == _REMOVED
            except Exception:
                remaining[account] = False
        finally:
            with _lock:
                _cache[(service, account)] = None
    return remaining


def key_read_warning(provider: str) -> str | None:
    """Build the credential access notice once per provider per session."""
    with _lock:
        if provider in _read_warnings:
            return None
        _read_warnings.add(provider)
    _log.warning("Could not read the saved %s key", provider)
    return f"Could not read the saved {provider} key. Enter it again in Settings."
