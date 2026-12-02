from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from spkup import autostart


@pytest.fixture
def fake_winreg(monkeypatch):
    module = SimpleNamespace(
        HKEY_CURRENT_USER=object(),
        KEY_SET_VALUE=1,
        REG_SZ=1,
        OpenKey=MagicMock(),
        SetValueEx=MagicMock(),
        DeleteValue=MagicMock(),
        QueryValueEx=MagicMock(),
    )
    monkeypatch.setattr(autostart, "_winreg", module)
    monkeypatch.setattr(autostart, "supports_autostart", lambda: True)
    monkeypatch.setattr(autostart, "is_macos", lambda: False)
    return module


class _FakeSMAppService:
    """Stands in for SMAppService; status values match SMAppServiceStatus."""

    status_value = 3  # notFound
    register_result = (True, None)
    opened_settings = False

    @classmethod
    def mainAppService(cls):
        return cls()

    @classmethod
    def openSystemSettingsLoginItems(cls):
        cls.opened_settings = True

    def status(self):
        return type(self).status_value

    def registerAndReturnError_(self, _error):
        if self.register_result[0]:
            type(self).status_value = 1
        return self.register_result

    def unregisterAndReturnError_(self, _error):
        type(self).status_value = 0
        return (True, None)


@pytest.fixture
def fake_sm(monkeypatch):
    service = type("Service", (_FakeSMAppService,), {})
    monkeypatch.setattr(autostart, "supports_autostart", lambda: True)
    monkeypatch.setattr(autostart, "is_macos", lambda: True)
    monkeypatch.setattr(autostart.sys, "frozen", True, raising=False)
    monkeypatch.setattr(autostart, "_sm_app_service_class", lambda: service)
    return service


def test_exe_command_uses_python_module_in_dev_mode():
    with patch.object(autostart.sys, "executable", r"C:\Python312\python.exe"):
        assert autostart._exe_command() == r'"C:\Python312\python.exe" -m spkup'


def test_exe_command_uses_frozen_executable_when_packaged():
    with patch.object(autostart.sys, "frozen", True, create=True), patch.object(
        autostart.sys, "executable", r"C:\Apps\spkup\spkup.exe"
    ):
        assert autostart._exe_command() == r'"C:\Apps\spkup\spkup.exe"'


def test_enable_autostart_calls_set_value_ex(fake_winreg):
    """enable_autostart() writes value name 'spkup' to the Run key."""
    mock_key = MagicMock()
    fake_winreg.OpenKey.return_value.__enter__.return_value = mock_key

    autostart.enable_autostart()

    fake_winreg.SetValueEx.assert_called_once()
    assert fake_winreg.SetValueEx.call_args.args[1] == "spkup"
    assert fake_winreg.SetValueEx.call_args.args[4] == autostart._exe_command()


def test_disable_autostart_calls_delete_value(fake_winreg):
    """disable_autostart() deletes value name 'spkup' from the Run key."""
    mock_key = MagicMock()
    fake_winreg.OpenKey.return_value.__enter__.return_value = mock_key

    autostart.disable_autostart()

    fake_winreg.DeleteValue.assert_called_once()
    assert fake_winreg.DeleteValue.call_args.args[1] == "spkup"


def test_disable_autostart_ignores_missing_key(fake_winreg):
    """disable_autostart() does not raise when the registry key is absent."""
    fake_winreg.OpenKey.side_effect = FileNotFoundError

    autostart.disable_autostart()  # must not raise


def test_is_autostart_enabled_true(fake_winreg):
    """is_autostart_enabled() returns True when the registry key exists."""
    fake_winreg.OpenKey.return_value.__enter__.return_value = MagicMock()
    fake_winreg.QueryValueEx.return_value = ("cmd", 1)

    assert autostart.is_autostart_enabled() is True


def test_is_autostart_enabled_false(fake_winreg):
    """is_autostart_enabled() returns False when the registry key is absent."""
    fake_winreg.OpenKey.side_effect = FileNotFoundError

    assert autostart.is_autostart_enabled() is False


def test_is_autostart_enabled_false_when_unsupported(monkeypatch):
    monkeypatch.setattr(autostart, "supports_autostart", lambda: False)

    assert autostart.is_autostart_enabled() is False


def test_enable_autostart_raises_when_unsupported(monkeypatch):
    monkeypatch.setattr(autostart, "supports_autostart", lambda: False)

    with pytest.raises(autostart.AutostartUnavailableError):
        autostart.enable_autostart()


def test_macos_dev_checkout_cannot_autostart(monkeypatch):
    """A plain python process is not an .app bundle, so SMAppService cannot register it."""
    monkeypatch.setattr(autostart, "supports_autostart", lambda: True)
    monkeypatch.setattr(autostart, "is_macos", lambda: True)
    monkeypatch.delattr(autostart.sys, "frozen", raising=False)

    assert autostart.autostart_available() is False
    assert autostart.is_autostart_enabled() is False
    with pytest.raises(autostart.AutostartUnavailableError):
        autostart.enable_autostart()


def test_macos_enable_registers_main_app_service(fake_sm):
    assert autostart.is_autostart_enabled() is False

    autostart.enable_autostart()

    assert autostart.is_autostart_enabled() is True
    assert fake_sm.opened_settings is False


def test_macos_enable_opens_login_items_when_approval_is_needed(fake_sm):
    fake_sm.registerAndReturnError_ = lambda self, _e: (True, None)
    fake_sm.status_value = 2  # requiresApproval

    autostart.enable_autostart()

    assert fake_sm.opened_settings is True
    assert autostart.is_autostart_enabled() is False


def test_macos_enable_raises_on_register_failure(fake_sm):
    fake_sm.register_result = (False, "denied")

    with pytest.raises(RuntimeError, match="denied"):
        autostart.enable_autostart()


def test_macos_disable_unregisters(fake_sm):
    fake_sm.status_value = 1

    autostart.disable_autostart()

    assert autostart.is_autostart_enabled() is False


def test_macos_disable_skips_unregister_when_not_registered(fake_sm):
    """SMAppService errors on unregister when nothing is registered."""
    fake_sm.unregisterAndReturnError_ = lambda self, _e: pytest.fail("unregister called")

    autostart.disable_autostart()  # must not raise
