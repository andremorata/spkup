from __future__ import annotations

from spkup.playback_mute import PlaybackMuteController


class FakePlaybackMuteBackend:
    def __init__(
        self,
        *,
        muted: bool,
        fail_on_get: bool = False,
        fail_on_set: bool = False,
    ) -> None:
        self.muted = muted
        self.fail_on_get = fail_on_get
        self.fail_on_set = fail_on_set
        self.calls: list[tuple[str, bool | None]] = []

    def get_mute(self) -> bool:
        self.calls.append(("get", None))
        if self.fail_on_get:
            raise OSError("default playback endpoint unavailable")
        return self.muted

    def set_mute(self, muted: bool) -> None:
        self.calls.append(("set", muted))
        if self.fail_on_set:
            raise OSError("failed to set mute")
        self.muted = muted


def test_mute_for_recording_snapshots_and_restores_previous_state() -> None:
    backend = FakePlaybackMuteBackend(muted=False)
    controller = PlaybackMuteController(backend=backend)

    assert controller.mute_for_recording() is True
    assert controller.restore_pending is True
    assert backend.muted is True

    assert controller.restore() is True
    assert controller.restore_pending is False
    assert backend.muted is False
    assert backend.calls == [("get", None), ("set", True), ("get", None), ("set", False)]


def test_mute_for_recording_preserves_already_muted_state() -> None:
    backend = FakePlaybackMuteBackend(muted=True)
    controller = PlaybackMuteController(backend=backend)

    assert controller.mute_for_recording() is True
    assert backend.muted is True

    assert controller.restore() is True
    assert backend.muted is True
    assert backend.calls == [("get", None)]


def test_restore_preserves_manual_unmute_during_recording() -> None:
    backend = FakePlaybackMuteBackend(muted=False)
    controller = PlaybackMuteController(backend=backend)

    controller.mute_for_recording()
    backend.muted = False  # User changed the endpoint while capture was active.

    assert controller.restore() is True
    assert backend.muted is False
    assert backend.calls == [("get", None), ("set", True), ("get", None)]


def test_restore_is_idempotent_after_successful_restore() -> None:
    backend = FakePlaybackMuteBackend(muted=False)
    controller = PlaybackMuteController(backend=backend)

    assert controller.mute_for_recording() is True
    assert controller.restore() is True
    assert controller.restore() is False
    assert backend.calls == [("get", None), ("set", True), ("get", None), ("set", False)]


def test_backend_failure_falls_back_to_no_op_behavior() -> None:
    backend = FakePlaybackMuteBackend(muted=False, fail_on_get=True)
    controller = PlaybackMuteController(backend=backend)

    assert controller.mute_for_recording() is False
    assert controller.restore_pending is False
    assert controller.restore() is False
    assert backend.calls == [("get", None)]


def test_set_mute_failure_during_mute_for_recording_leaves_no_restore_pending() -> None:
    """If set_mute raises while applying the mute, the snapshot is cleared so no restore is pending."""
    backend = FakePlaybackMuteBackend(muted=False, fail_on_set=True)
    controller = PlaybackMuteController(backend=backend)

    assert controller.mute_for_recording() is False
    assert controller.restore_pending is False
    assert controller.restore() is False
    assert backend.calls == [("get", None), ("set", True)]


def test_set_mute_failure_during_restore_leaves_snapshot_pending() -> None:
    """If set_mute raises while restoring, the snapshot is preserved so a retry can succeed later."""
    backend = FakePlaybackMuteBackend(muted=False)
    controller = PlaybackMuteController(backend=backend)

    assert controller.mute_for_recording() is True
    assert controller.restore_pending is True

    backend.fail_on_set = True
    assert controller.restore() is False
    assert controller.restore_pending is True


def test_mute_for_recording_is_idempotent_when_snapshot_already_set() -> None:
    """A second call to mute_for_recording before restore must not overwrite the snapshot."""
    backend = FakePlaybackMuteBackend(muted=False)
    controller = PlaybackMuteController(backend=backend)

    assert controller.mute_for_recording() is True
    assert controller.mute_for_recording() is True  # re-entry guard
    assert backend.calls == [("get", None), ("set", True)]  # backend called only once


class FakeMedia:
    def __init__(self, calls: list, playing: list[tuple[str, str]]) -> None:
        self.calls = calls
        self.playing = playing

    def pause_playing(self) -> list[tuple[str, str]]:
        self.calls.append(("pause", None))
        return list(self.playing)

    def resume(self, paused: list[tuple[str, str]]) -> None:
        self.calls.append(("resume", paused))


def test_media_pauses_before_mute_and_resumes_after_unmute() -> None:
    backend = FakePlaybackMuteBackend(muted=False)
    media = FakeMedia(backend.calls, [("com.apple.Music", "ABC")])
    controller = PlaybackMuteController(backend=backend, media=media)

    controller.mute_for_recording()
    controller.restore()
    controller.restore()

    assert backend.calls == [
        ("pause", None),
        ("get", None),
        ("set", True),
        ("get", None),
        ("set", False),
        ("resume", [("com.apple.Music", "ABC")]),
    ]
    assert controller.restore_pending is False


def test_media_resumes_even_when_mute_is_unavailable() -> None:
    backend = FakePlaybackMuteBackend(muted=False, fail_on_get=True)
    media = FakeMedia(backend.calls, [("com.spotify.client", "spotify:track:1")])
    controller = PlaybackMuteController(backend=backend, media=media)

    assert controller.mute_for_recording() is False
    assert controller.restore_pending is True

    controller.restore()

    assert backend.calls[-1] == ("resume", [("com.spotify.client", "spotify:track:1")])
    assert controller.restore_pending is False


def test_media_waits_while_unmute_is_still_pending() -> None:
    backend = FakePlaybackMuteBackend(muted=False)
    media = FakeMedia(backend.calls, [("com.apple.Music", "ABC")])
    controller = PlaybackMuteController(backend=backend, media=media)
    controller.mute_for_recording()

    backend.fail_on_set = True
    controller.restore()
    assert ("resume", [("com.apple.Music", "ABC")]) not in backend.calls

    backend.fail_on_set = False
    controller.restore()
    assert backend.calls[-1] == ("resume", [("com.apple.Music", "ABC")])


def test_injected_backend_gets_no_real_media_control() -> None:
    controller = PlaybackMuteController(backend=FakePlaybackMuteBackend(muted=False))
    assert controller._media is None


def test_mac_backend_restores_the_original_device_after_default_changes(monkeypatch) -> None:
    from spkup import playback_mute

    state = {"default": 40, "mute": {40: 0, 50: 0}, "alive": {40: 1, 50: 1}}

    def fake_u32(object_id, selector, scope, value=None):
        if selector == "dOut":
            return state["default"]
        if selector == "livn":
            return state["alive"][object_id]
        if value is None:
            return state["mute"][object_id]
        if selector == "mute" and scope == "outp":
            state["mute"][object_id] = value
        return value

    monkeypatch.setattr(playback_mute, "_core_audio_u32", fake_u32)
    controller = PlaybackMuteController(backend=playback_mute.MacPlaybackMuteBackend())

    controller.mute_for_recording()
    assert state["mute"] == {40: 1, 50: 0}

    state["default"] = 50  # headphones plugged in mid-recording
    controller.restore()
    assert state["mute"] == {40: 0, 50: 0}


def test_mac_backend_skips_unmute_when_device_is_gone(monkeypatch) -> None:
    from spkup import playback_mute

    writes = []

    def fake_u32(object_id, selector, scope, value=None):
        if selector == "livn":
            return 1
        if value is not None:
            writes.append(value)
        return 40 if selector == "dOut" else 0

    monkeypatch.setattr(playback_mute, "_core_audio_u32", fake_u32)
    controller = PlaybackMuteController(backend=playback_mute.MacPlaybackMuteBackend())

    controller.mute_for_recording()
    assert controller.restore() is True
    assert writes == [1]
    assert controller.restore_pending is False


def test_mac_pauser_only_touches_running_players_and_resumes_same_track(monkeypatch) -> None:
    from spkup import playback_mute

    scripts = []
    monkeypatch.setattr(playback_mute, "_app_running", lambda bundle_id: bundle_id == "com.apple.Music")

    def fake_run(source):
        scripts.append(source)
        return "ABC" if "pause\n" in source else ""

    monkeypatch.setattr(playback_mute, "_run_applescript", fake_run)
    pauser = playback_mute.MacMediaPauser()

    paused = pauser.pause_playing()
    pauser.resume(paused)

    assert paused == [("com.apple.Music", "ABC")]
    assert all("com.spotify.client" not in s for s in scripts)
    assert "if player state is playing then" in scripts[0]
    assert 'if player state is paused and (persistent ID of current track) is "ABC" then play' in scripts[1]
    assert "playpause" not in "".join(scripts)


def test_mac_pauser_falls_back_to_mute_only_when_a_player_refuses(monkeypatch) -> None:
    from spkup import playback_mute

    def refuse(source):
        raise OSError("errAEEventNotPermitted")

    monkeypatch.setattr(playback_mute, "_app_running", lambda bundle_id: True)
    monkeypatch.setattr(playback_mute, "_run_applescript", refuse)

    assert playback_mute.MacMediaPauser().pause_playing() == []


def test_quote_applescript_escapes_quotes_and_backslashes() -> None:
    from spkup.playback_mute import _quote_applescript

    assert _quote_applescript('a"b\\c') == '"a\\"b\\\\c"'


# CoreAudio status codes (AudioHardwareBase.h). A removed device's AudioObjectID
# stops existing, so every property call on it returns kAudioHardwareBadObjectError.
_BAD_OBJECT = int.from_bytes(b"!obj", "big")
_UNSPECIFIED = int.from_bytes(b"what", "big")


class FakeCoreAudio:
    """Models AudioObjectGet/SetPropertyData for the selectors the macOS backend uses."""

    def __init__(self, default: int, devices: dict[int, int]) -> None:
        self.default = default
        self.mute = dict(devices)
        self.removed: set[int] = set()
        self.transient: set[int] = set()
        self.log: list[tuple[int, str, str]] = []

    def __call__(self, object_id, selector, scope, value=None):
        self.log.append((object_id, selector, "r" if value is None else "w"))
        if selector == "dOut":
            return self.default
        if object_id in self.removed:
            raise OSError(_BAD_OBJECT, f"CoreAudio {selector!r} on object {object_id} failed")
        if object_id in self.transient and selector == "mute":
            raise OSError(_UNSPECIFIED, f"CoreAudio {selector!r} on object {object_id} failed")
        if selector == "livn":
            return 1
        if value is None:
            return self.mute[object_id]
        self.mute[object_id] = value
        return value

    def remove(self, object_id: int, new_default: int) -> None:
        self.removed.add(object_id)
        del self.mute[object_id]
        self.default = new_default


def _mac_controller(monkeypatch, audio: FakeCoreAudio, media: FakeMedia | None = None):
    from spkup import playback_mute

    monkeypatch.setattr(playback_mute, "_core_audio_u32", audio)
    return PlaybackMuteController(backend=playback_mute.MacPlaybackMuteBackend(), media=media)


def test_mac_removed_output_device_ends_the_session_and_next_one_mutes_again(monkeypatch) -> None:
    audio = FakeCoreAudio(default=40, devices={40: 0, 50: 0})
    media = FakeMedia([], [("com.apple.Music", "ABC")])
    controller = _mac_controller(monkeypatch, audio, media)

    controller.mute_for_recording()
    audio.remove(40, new_default=50)  # USB speakers unplugged mid-recording
    restore_start = len(audio.log)

    assert controller.restore() is True
    assert controller.restore_pending is False
    assert media.calls[-1] == ("resume", [("com.apple.Music", "ABC")])
    assert all(obj != 50 for obj, _, _ in audio.log[restore_start:])
    assert audio.mute[50] == 0

    controller.mute_for_recording()
    assert media.calls[-1] == ("pause", None)
    assert audio.mute[50] == 1
    controller.restore()
    assert audio.mute[50] == 0


def test_mac_transient_mute_read_failure_keeps_restore_pending(monkeypatch) -> None:
    audio = FakeCoreAudio(default=40, devices={40: 0})
    media = FakeMedia([], [("com.apple.Music", "ABC")])
    controller = _mac_controller(monkeypatch, audio, media)

    controller.mute_for_recording()
    audio.transient.add(40)

    assert controller.restore() is False
    assert controller.restore_pending is True
    assert ("resume", [("com.apple.Music", "ABC")]) not in media.calls
    assert audio.mute[40] == 1

    audio.transient.clear()
    assert controller.restore() is True
    assert audio.mute[40] == 0
    assert media.calls[-1] == ("resume", [("com.apple.Music", "ABC")])


def test_mac_next_session_mutes_the_new_default_device(monkeypatch) -> None:
    audio = FakeCoreAudio(default=40, devices={40: 0, 50: 0})
    controller = _mac_controller(monkeypatch, audio)

    controller.mute_for_recording()
    controller.restore()
    audio.default = 50  # headphones plugged in between recordings

    controller.mute_for_recording()
    assert audio.mute == {40: 0, 50: 1}
    controller.restore()
    assert audio.mute == {40: 0, 50: 0}


def test_mac_next_session_after_already_muted_session_reads_the_new_default(monkeypatch) -> None:
    audio = FakeCoreAudio(default=40, devices={40: 1, 50: 0})
    controller = _mac_controller(monkeypatch, audio)

    controller.mute_for_recording()  # already muted: nothing to change or restore
    controller.restore()
    audio.default = 50

    controller.mute_for_recording()
    assert audio.mute == {40: 1, 50: 1}


def test_mac_transient_liveness_failure_keeps_restore_pending(monkeypatch) -> None:
    from spkup import playback_mute

    audio = FakeCoreAudio(default=40, devices={40: 0})
    controller = _mac_controller(monkeypatch, audio)
    controller.mute_for_recording()

    def flaky_livn(object_id, selector, scope, value=None):
        if selector == "livn":
            raise OSError(_UNSPECIFIED, "CoreAudio 'livn' failed")
        return audio(object_id, selector, scope, value)

    monkeypatch.setattr(playback_mute, "_core_audio_u32", flaky_livn)
    assert controller.restore() is False
    assert controller.restore_pending is True
    assert audio.mute[40] == 1

    monkeypatch.setattr(playback_mute, "_core_audio_u32", audio)
    assert controller.restore() is True
    assert audio.mute[40] == 0
