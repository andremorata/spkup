import pytest
from pynput import keyboard

from spkup.hotkey import HotkeyListener, parse_hotkey


@pytest.mark.parametrize(
    ("hotkey_str", "expected"),
    [
        ("ctrl+shift+space", ({"ctrl", "shift"}, "space")),
        ("alt+f1", ({"alt"}, "f1")),
        ("ctrl+space", ({"ctrl"}, "space")),
        ("space", (set(), "space")),
        ("shift+ctrl+space", ({"ctrl", "shift"}, "space")),
    ],
)
def test_parse_hotkey_valid_inputs(hotkey_str, expected):
    assert parse_hotkey(hotkey_str) == expected


@pytest.mark.parametrize(
    "hotkey_str",
    [
        "",
        "   ",
        "ctrl+shift",
        "hyper+space",
        "ctrl++space",
    ],
)
def test_parse_hotkey_invalid_inputs_raise_value_error(hotkey_str):
    with pytest.raises(ValueError):
        parse_hotkey(hotkey_str)


class _DummyKey(keyboard.KeyCode):
    def __init__(self, *, char=None, name=None, vk=None):
        super().__init__(char=char, vk=vk)
        self.name = name


def test_macos_trigger_matches_by_vk_despite_option_composition(monkeypatch, direct_invoke):
    # On macOS, ⌥P emits the composed character "π" but the physical vk (35)
    # is stable. The listener must still fire for an "alt+p" hotkey.
    monkeypatch.setattr("spkup.hotkey.is_macos", lambda *a, **k: True)
    listener = HotkeyListener("alt+p")
    assert listener._trigger_vk == 35
    events = []
    listener.recording_started.connect(lambda: events.append("started"))

    monkeypatch.setattr("spkup.hotkey.time.monotonic", lambda: 10.0)
    listener._on_press(_DummyKey(name="alt", vk=0x3A))
    listener._on_press(_DummyKey(char="π", vk=35))

    assert events == ["started"]


def test_non_macos_trigger_matches_by_char(monkeypatch, direct_invoke):
    monkeypatch.setattr("spkup.hotkey.is_macos", lambda *a, **k: False)
    listener = HotkeyListener("alt+p")
    assert listener._trigger_vk is None
    events = []
    listener.recording_started.connect(lambda: events.append("started"))

    monkeypatch.setattr("spkup.hotkey.time.monotonic", lambda: 10.0)
    listener._on_press(_DummyKey(name="alt"))
    listener._on_press(_DummyKey(char="p"))

    assert events == ["started"]


@pytest.fixture
def direct_invoke(monkeypatch):
    def _invoke_method(obj, method_name, connection_type):
        getattr(obj, method_name)()
        return True

    monkeypatch.setattr("spkup.hotkey.QMetaObject.invokeMethod", _invoke_method)


def test_hold_mode_stops_on_trigger_release(monkeypatch, direct_invoke):
    listener = HotkeyListener("ctrl+space")
    events = []
    listener.recording_started.connect(lambda: events.append("started"))
    listener.recording_stopped.connect(lambda: events.append("stopped"))

    times = iter([10.0, 10.5])
    monkeypatch.setattr("spkup.hotkey.time.monotonic", lambda: next(times))

    listener._on_press(_DummyKey(name="ctrl"))
    listener._on_press(_DummyKey(name="space"))
    listener._on_release(_DummyKey(name="space"))

    assert events == ["started", "stopped"]
    assert listener._is_active is False
    assert listener._toggle_mode is False


def test_quick_tap_enters_toggle_mode_and_second_combo_stops(monkeypatch, direct_invoke):
    listener = HotkeyListener("ctrl+space")
    events = []
    listener.recording_started.connect(lambda: events.append("started"))
    listener.recording_stopped.connect(lambda: events.append("stopped"))

    times = iter([20.0, 20.1])
    monkeypatch.setattr("spkup.hotkey.time.monotonic", lambda: next(times))

    listener._on_press(_DummyKey(name="ctrl"))
    listener._on_press(_DummyKey(name="space"))
    listener._on_release(_DummyKey(name="space"))

    assert events == ["started"]
    assert listener._is_active is True
    assert listener._toggle_mode is True

    listener._on_release(_DummyKey(name="ctrl"))
    listener._on_press(_DummyKey(name="ctrl"))
    listener._on_press(_DummyKey(name="space"))

    assert events == ["started", "stopped"]
    assert listener._is_active is False
    assert listener._toggle_mode is False


class _FakeQuartz:
    kCGEventKeyDown, kCGEventKeyUp, kCGEventFlagsChanged = 10, 11, 12
    kCGKeyboardEventKeycode = 9
    enabled: list = []

    @staticmethod
    def CGEventTapEnable(tap, on):  # noqa: N802
        _FakeQuartz.enabled.append((tap, on))

    @staticmethod
    def CGEventGetIntegerValueField(event, _field):  # noqa: N802
        return event


def test_dictation_keys_are_swallowed_only_while_dictating(monkeypatch) -> None:
    import sys

    from unittest.mock import patch

    monkeypatch.setitem(sys.modules, "Quartz", _FakeQuartz)
    listener = HotkeyListener("ctrl+shift+space")
    esc, ret, letter = 53, 36, 0
    with patch("spkup.hotkey.QMetaObject.invokeMethod") as invoke:
        assert listener._intercept_dictation_keys(10, esc) == esc  # not dictating
        listener.dictating = True
        assert listener._intercept_dictation_keys(10, esc) is None
        assert listener._intercept_dictation_keys(11, ret) is None  # key-up swallowed too
        assert listener._intercept_dictation_keys(10, ret) is None
        assert listener._intercept_dictation_keys(10, letter) == letter
        assert listener._intercept_dictation_keys(12, esc) == esc  # modifier change

    assert [call.args[1] for call in invoke.call_args_list] == ["_emit_cancel", "_emit_finish"]


def test_dictation_keys_need_macos(monkeypatch) -> None:
    monkeypatch.setattr("spkup.hotkey.is_macos", lambda: False)
    assert HotkeyListener("ctrl+space", capture_dictation_keys=True).captures_dictation_keys is False


def test_end_dictation_forgets_a_toggle_ended_elsewhere() -> None:
    listener = HotkeyListener("ctrl+space")
    listener._is_active = True
    listener._toggle_mode = True
    listener.dictating = True

    listener.end_dictation()

    assert (listener._is_active, listener._toggle_mode, listener.dictating) == (False, False, False)


def test_disabled_tap_is_switched_back_on_even_when_idle(monkeypatch) -> None:
    import sys

    monkeypatch.setitem(sys.modules, "Quartz", _FakeQuartz)
    _FakeQuartz.enabled.clear()
    listener = HotkeyListener("ctrl+shift+space")
    fake = type("FakeListener", (), {"_create_event_tap": lambda self: "tap"})()
    listener._keep_event_tap(fake)
    assert fake._create_event_tap() == "tap"  # pynput creates it on its thread

    for disabled in (0xFFFFFFFE, 0xFFFFFFFF):
        assert listener._intercept_dictation_keys(disabled, "evt") == "evt"

    assert _FakeQuartz.enabled == [("tap", True), ("tap", True)]


def test_keep_event_tap_tolerates_a_pynput_without_the_hook() -> None:
    listener = HotkeyListener("ctrl+shift+space")
    listener._keep_event_tap(object())  # no _create_event_tap: nothing to wrap
    assert listener._event_tap is None
