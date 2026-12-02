import sys
from unittest.mock import MagicMock

import pytest

import spkup.keychain as keychain

# Captured at import, before conftest stubs it for every test.
_real_macos_item_exists = keychain._macos_item_exists


def test_get_secret_reads_the_keychain_once(monkeypatch) -> None:
    kr = MagicMock()
    kr.get_password.return_value = "value"
    monkeypatch.setattr(keychain, "keyring", kr)

    assert keychain.get_secret("svc", "user") == "value"
    assert keychain.get_secret("svc", "user") == "value"

    kr.get_password.assert_called_once_with("svc", "user")


def test_set_secret_updates_the_cached_value(monkeypatch) -> None:
    kr = MagicMock()
    kr.get_password.return_value = None
    monkeypatch.setattr(keychain, "keyring", kr)
    assert keychain.get_secret("svc", "user") is None

    keychain.set_secret("svc", "user", "new")

    assert keychain.get_secret("svc", "user") == "new"
    assert keychain.has_secret("svc", "user") is True
    kr.get_password.assert_called_once()


def test_failed_read_is_not_cached(monkeypatch) -> None:
    kr = MagicMock()
    kr.get_password.side_effect = [RuntimeError("prompt cancelled"), "value"]
    monkeypatch.setattr(keychain, "keyring", kr)

    with pytest.raises(RuntimeError):
        keychain.get_secret("svc", "user")
    assert keychain.get_secret("svc", "user") == "value"


def test_has_secret_on_macos_checks_existence_without_reading(monkeypatch) -> None:
    kr = MagicMock()
    monkeypatch.setattr(keychain, "keyring", kr)
    monkeypatch.setattr(keychain, "is_macos", lambda: True)
    monkeypatch.setattr(keychain, "_macos_item_exists", lambda service, user: user == "there")

    assert keychain.has_secret("svc", "there") is True
    assert keychain.has_secret("svc", "missing") is False
    kr.get_password.assert_not_called()


@pytest.mark.skipif(sys.platform != "darwin", reason="Security framework is macOS-only")
def test_macos_attribute_query_reports_a_missing_item() -> None:
    assert _real_macos_item_exists("spkup-test-never-stored", "nobody") is False
