from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

import spkup.keychain as keychain

_real_keychain_access = keychain._keychain_access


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
    kr.get_password.side_effect = [RuntimeError("access denied"), "value"]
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


def test_delete_clears_cache_and_keeps_other_key(monkeypatch) -> None:
    kr = MagicMock()
    monkeypatch.setattr(keychain, "keyring", kr)
    keychain.set_secret("svc", "deleted", "one")
    keychain.set_secret("svc", "retained", "two")

    keychain.delete_secret("svc", "deleted")

    kr.delete_password.assert_called_once_with("svc", "deleted")
    assert keychain.get_secret("svc", "deleted") is None
    assert keychain.get_secret("svc", "retained") == "two"


def test_failed_delete_leaves_cached_key_intact(monkeypatch) -> None:
    kr = MagicMock()
    kr.delete_password.side_effect = RuntimeError("access denied")
    monkeypatch.setattr(keychain, "keyring", kr)
    keychain.set_secret("svc", "user", "existing")

    with pytest.raises(RuntimeError):
        keychain.delete_secret("svc", "user")

    assert keychain.get_secret("svc", "user") == "existing"


def test_windows_api_key_keeps_the_original_account(monkeypatch) -> None:
    kr = MagicMock()
    monkeypatch.setattr(keychain, "keyring", kr)
    monkeypatch.setattr(keychain, "is_macos", lambda: False)

    assert keychain.save_api_secret("spkup", "openai-api-key", "key")
    assert keychain.remove_api_secret("spkup", "openai-api-key") == {}

    kr.set_password.assert_called_once_with("spkup", "openai-api-key", "key")
    kr.delete_password.assert_called_once_with("spkup", "openai-api-key")


def test_removal_marker_is_never_a_credential(monkeypatch) -> None:
    monkeypatch.setattr(keychain.keyring, "get_password", lambda *_: "spkup:removed")
    assert keychain.get_first_secret("spkup", ("elevenlabs-api-key-v2", "elevenlabs-api-key")) is None


def test_marker_read_failure_is_not_reported_as_verified(monkeypatch) -> None:
    kr = MagicMock()
    monkeypatch.setattr(keychain, "keyring", kr)
    monkeypatch.setattr(keychain, "is_macos", lambda: True)
    kr.delete_password.side_effect = RuntimeError("denied")
    kr.get_password.side_effect = [RuntimeError("denied"), "spkup:removed"]
    assert keychain.remove_api_secret("spkup", "openai-api-key") == {
        "openai-api-key-v2": False, "openai-api-key": True,
    }


def test_macos_disables_interaction_and_restores_it_after_read_failure(monkeypatch) -> None:
    import sys
    from keyring.backends import macOS

    interaction = MagicMock(return_value=0)
    def get_allowed(previous):
        previous._obj.value = 1
        return 0

    api = SimpleNamespace(
        _sec=SimpleNamespace(
            SecKeychainGetUserInteractionAllowed=MagicMock(side_effect=get_allowed),
            SecKeychainSetUserInteractionAllowed=interaction,
        ),
        Error=SimpleNamespace(raise_for_status=MagicMock()),
    )
    monkeypatch.setitem(sys.modules, "keyring.backends.macOS.api", api)
    monkeypatch.setattr(macOS, "api", api, raising=False)
    monkeypatch.setattr(keychain, "is_macos", lambda: True)
    monkeypatch.setattr(keychain, "_keychain_access", _real_keychain_access)
    kr = MagicMock()
    kr.get_password.side_effect = RuntimeError("access denied")
    monkeypatch.setattr(keychain, "keyring", kr)

    with pytest.raises(RuntimeError):
        keychain.get_secret("svc", "user")

    assert [call.args for call in interaction.call_args_list] == [(False,), (1,)]
