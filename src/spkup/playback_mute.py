from __future__ import annotations

import functools
import logging
import sys
from typing import Any, Protocol

from spkup.platform_support import is_macos, supports_playback_mute

_log = logging.getLogger(__name__)


class PlaybackMuteBackend(Protocol):
    def get_mute(self) -> bool | None:
        """Return the current mute state for the playback endpoint, or None once it is gone."""
        ...

    def set_mute(self, muted: bool) -> None:
        """Set the current mute state for the default playback endpoint."""
        ...


class PlaybackMuteController:
    """Snapshot and restore playback mute state for a recording session.

    On macOS it also pauses media players that report playing, before muting,
    and resumes them after the mute is restored.
    """

    def __init__(self, backend: PlaybackMuteBackend | None = None, media: Any = None) -> None:
        self._backend = backend if backend is not None else _create_default_backend()
        # Media control drives real apps, so an injected backend gets none unless passed.
        self._media = media if media is not None or backend is not None else _create_default_media()
        self._snapshot_muted: bool | None = None
        self._changed_mute = False
        self._paused_media: list[tuple[str, str]] = []

    @property
    def restore_pending(self) -> bool:
        return self._snapshot_muted is not None or bool(self._paused_media)

    def mute_for_recording(self) -> bool:
        """Pause playing media, then snapshot the current state and mute playback."""
        if self.restore_pending:
            return True

        if self._media is not None:
            self._paused_media = self._media.pause_playing()

        if self._backend is None:
            return False

        try:
            # The macOS backend pins one output device per session; start a new one.
            begin_session = getattr(self._backend, "begin_session", None)
            if begin_session is not None:
                begin_session()
            current_muted = self._backend.get_mute()
            self._snapshot_muted = current_muted
            self._changed_mute = False

            if not current_muted:
                self._backend.set_mute(True)
                self._changed_mute = True

            return True
        except Exception:
            self._snapshot_muted = None
            self._changed_mute = False
            _log.warning("Playback mute is unavailable; continuing without muting", exc_info=True)
            return False

    def restore(self) -> bool:
        """Restore the pre-recording mute state, then resume the media this session paused."""
        restored = self._restore_mute()
        if self._snapshot_muted is None and self._paused_media:
            paused, self._paused_media = self._paused_media, []
            self._media.resume(paused)
        return restored

    def _restore_mute(self) -> bool:
        if self._snapshot_muted is None:
            return False

        if self._backend is None:
            self._snapshot_muted = None
            self._changed_mute = False
            return False

        try:
            if self._changed_mute:
                # Restore only while the endpoint still has the state we applied.
                current_muted = self._backend.get_mute()
                if current_muted is True:
                    self._backend.set_mute(self._snapshot_muted)
                elif current_muted is not None:
                    _log.info("Playback mute changed during recording; preserving current state")

            self._snapshot_muted = None
            self._changed_mute = False
            return True
        except Exception:
            _log.warning(
                "Failed to restore playback mute state; leaving snapshot pending",
                exc_info=True,
            )
            return False


def _create_default_backend() -> PlaybackMuteBackend | None:
    if not supports_playback_mute():
        return None
    return MacPlaybackMuteBackend() if is_macos() else WindowsPlaybackMuteBackend()


def _create_default_media() -> MacMediaPauser | None:
    return MacMediaPauser() if is_macos() else None


# --- macOS --------------------------------------------------------------------

_AUDIO_SYSTEM_OBJECT = 1
# kAudioHardwareBadObjectError: the AudioObjectID no longer exists (device removed).
_BAD_OBJECT = int.from_bytes(b"!obj", "big")


@functools.cache
def _core_audio() -> Any:
    import ctypes
    from ctypes.util import find_library

    return ctypes.CDLL(find_library("CoreAudio"))


def _core_audio_u32(object_id: int, selector: str, scope: str, value: int | None = None) -> int:
    """Read, or write when *value* is given, a UInt32 CoreAudio property on the main element."""
    import ctypes

    class Address(ctypes.Structure):
        _fields_ = [
            ("selector", ctypes.c_uint32),
            ("scope", ctypes.c_uint32),
            ("element", ctypes.c_uint32),
        ]

    def fourcc(code: str) -> int:
        return int.from_bytes(code.encode("ascii"), "big")

    address = Address(fourcc(selector), fourcc(scope), 0)
    data = ctypes.c_uint32(value or 0)
    size = ctypes.c_uint32(ctypes.sizeof(data))
    obj = ctypes.c_uint32(object_id)
    if value is None:
        status = _core_audio().AudioObjectGetPropertyData(
            obj, ctypes.byref(address), ctypes.c_uint32(0), None, ctypes.byref(size), ctypes.byref(data)
        )
    else:
        status = _core_audio().AudioObjectSetPropertyData(
            obj, ctypes.byref(address), ctypes.c_uint32(0), None, size, ctypes.byref(data)
        )
    if status != 0:
        raise OSError(status, f"CoreAudio {selector!r} on object {object_id} failed with status {status}")
    return data.value


class MacPlaybackMuteBackend:
    """CoreAudio mute for the default output device.

    The first get_mute after begin_session picks the device for the session;
    later calls keep using that device even if the default output changes
    mid-recording. A removed device reads as None, so restore has nothing to do.
    """

    def __init__(self) -> None:
        self._device: int | None = None

    def begin_session(self) -> None:
        self._device = None

    def get_mute(self) -> bool | None:
        if self._device is None:
            self._device = _core_audio_u32(_AUDIO_SYSTEM_OBJECT, "dOut", "glob")
        try:
            return bool(_core_audio_u32(self._device, "mute", "outp"))
        except OSError as exc:
            if exc.errno != _BAD_OBJECT:
                raise
            _log.info("Output device %s is gone; nothing to restore", self._device)
            return None

    def set_mute(self, muted: bool) -> None:
        if self._device is None:
            raise OSError("No output device snapshot; get_mute must run first")
        if not self._device_alive():
            _log.info("Output device %s is gone; nothing to restore", self._device)
            return
        _core_audio_u32(self._device, "mute", "outp", int(muted))

    def _device_alive(self) -> bool:
        try:
            return bool(_core_audio_u32(self._device, "livn", "glob"))
        except OSError as exc:
            # Only a removed device counts as gone; other errors keep the restore pending.
            if exc.errno != _BAD_OBJECT:
                raise
            return False


# Players whose scripting dictionary exposes player state, a stable track id,
# pause and play. Browsers expose neither per-tab playback state nor media
# identity through a public API, so browser audio is only muted.
_MEDIA_PLAYERS = {
    "com.apple.Music": "persistent ID of current track",
    "com.spotify.client": "id of current track",
}


def _quote_applescript(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _player_script(bundle_id: str, body: str) -> str:
    # The in-script running check keeps a player that quit a moment ago from relaunching.
    return f"""
if application id "{bundle_id}" is running then
    tell application id "{bundle_id}"
        with timeout of 2 seconds
            {body}
        end timeout
    end tell
end if
return ""
"""


def _run_applescript(source: str) -> str:
    from Foundation import NSAppleScript

    result, error = NSAppleScript.alloc().initWithSource_(source).executeAndReturnError_(None)
    if result is None:
        raise OSError(f"AppleScript failed: {error}")
    return result.stringValue() or ""


def _app_running(bundle_id: str) -> bool:
    from AppKit import NSRunningApplication

    return len(NSRunningApplication.runningApplicationsWithBundleIdentifier_(bundle_id)) > 0


class MacMediaPauser:
    """Pause players that report playing; resume only the same track, only if still paused."""

    def pause_playing(self) -> list[tuple[str, str]]:
        paused: list[tuple[str, str]] = []
        for bundle_id, track_id in _MEDIA_PLAYERS.items():
            body = (
                f"if player state is playing then\n"
                f"set pausedTrack to {track_id}\n"
                f"pause\n"
                f"return pausedTrack\n"
                f"end if"
            )
            try:
                # Never compile a script for a player that is not running: that could
                # launch it, or ask where it is when it is not installed.
                if not _app_running(bundle_id):
                    continue
                paused_track = _run_applescript(_player_script(bundle_id, body))
            except Exception:
                _log.warning("Could not pause %s; relying on mute only", bundle_id, exc_info=True)
                continue
            if paused_track:
                _log.info("Paused %s for recording", bundle_id)
                paused.append((bundle_id, paused_track))
        return paused

    def resume(self, paused: list[tuple[str, str]]) -> None:
        for bundle_id, paused_track in paused:
            track_id = _MEDIA_PLAYERS[bundle_id]
            body = (
                f"if player state is paused and ({track_id}) is "
                f"{_quote_applescript(paused_track)} then play"
            )
            try:
                _run_applescript(_player_script(bundle_id, body))
            except Exception:
                _log.warning("Could not resume %s", bundle_id, exc_info=True)


# --- Windows ------------------------------------------------------------------


if sys.platform == "win32":
    import ctypes
    import uuid
    from ctypes import wintypes

    HRESULT = wintypes.LONG
    CLSCTX_INPROC_SERVER = 0x1
    E_RENDER = 0
    E_MULTIMEDIA = 1
    COINIT_APARTMENTTHREADED = 0x2
    RPC_E_CHANGED_MODE = ctypes.c_long(0x80010106).value

    class GUID(ctypes.Structure):
        _fields_ = [
            ("Data1", wintypes.DWORD),
            ("Data2", wintypes.WORD),
            ("Data3", wintypes.WORD),
            ("Data4", ctypes.c_ubyte * 8),
        ]

        @classmethod
        def from_string(cls, value: str) -> GUID:
            result = cls()
            raw = uuid.UUID(value).bytes_le
            result.Data1 = int.from_bytes(raw[0:4], "little")
            result.Data2 = int.from_bytes(raw[4:6], "little")
            result.Data3 = int.from_bytes(raw[6:8], "little")
            for index, item in enumerate(raw[8:]):
                result.Data4[index] = item
            return result


    QUERY_INTERFACE = ctypes.WINFUNCTYPE(HRESULT, ctypes.c_void_p, ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p))
    ADD_REF = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)
    RELEASE = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)
    GET_DEFAULT_AUDIO_ENDPOINT = ctypes.WINFUNCTYPE(
        HRESULT,
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.POINTER(ctypes.c_void_p),
    )
    ACTIVATE = ctypes.WINFUNCTYPE(
        HRESULT,
        ctypes.c_void_p,
        ctypes.POINTER(GUID),
        wintypes.DWORD,
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_void_p),
    )
    SET_MUTE = ctypes.WINFUNCTYPE(
        HRESULT,
        ctypes.c_void_p,
        wintypes.BOOL,
        ctypes.c_void_p,
    )
    GET_MUTE = ctypes.WINFUNCTYPE(
        HRESULT,
        ctypes.c_void_p,
        ctypes.POINTER(wintypes.BOOL),
    )


    class IUnknownVtbl(ctypes.Structure):
        _fields_ = [
            ("QueryInterface", QUERY_INTERFACE),
            ("AddRef", ADD_REF),
            ("Release", RELEASE),
        ]


    class IUnknown(ctypes.Structure):
        _fields_ = [("lpVtbl", ctypes.POINTER(IUnknownVtbl))]


    class IMMDeviceEnumeratorVtbl(ctypes.Structure):
        _fields_ = [
            ("QueryInterface", QUERY_INTERFACE),
            ("AddRef", ADD_REF),
            ("Release", RELEASE),
            ("EnumAudioEndpoints", ctypes.c_void_p),
            ("GetDefaultAudioEndpoint", GET_DEFAULT_AUDIO_ENDPOINT),
            ("GetDevice", ctypes.c_void_p),
            ("RegisterEndpointNotificationCallback", ctypes.c_void_p),
            ("UnregisterEndpointNotificationCallback", ctypes.c_void_p),
        ]


    class IMMDeviceEnumerator(ctypes.Structure):
        _fields_ = [("lpVtbl", ctypes.POINTER(IMMDeviceEnumeratorVtbl))]


    class IMMDeviceVtbl(ctypes.Structure):
        _fields_ = [
            ("QueryInterface", QUERY_INTERFACE),
            ("AddRef", ADD_REF),
            ("Release", RELEASE),
            ("Activate", ACTIVATE),
            ("OpenPropertyStore", ctypes.c_void_p),
            ("GetId", ctypes.c_void_p),
            ("GetState", ctypes.c_void_p),
        ]


    class IMMDevice(ctypes.Structure):
        _fields_ = [("lpVtbl", ctypes.POINTER(IMMDeviceVtbl))]


    class IAudioEndpointVolumeVtbl(ctypes.Structure):
        _fields_ = [
            ("QueryInterface", QUERY_INTERFACE),
            ("AddRef", ADD_REF),
            ("Release", RELEASE),
            ("RegisterControlChangeNotify", ctypes.c_void_p),
            ("UnregisterControlChangeNotify", ctypes.c_void_p),
            ("GetChannelCount", ctypes.c_void_p),
            ("SetMasterVolumeLevel", ctypes.c_void_p),
            ("SetMasterVolumeLevelScalar", ctypes.c_void_p),
            ("GetMasterVolumeLevel", ctypes.c_void_p),
            ("GetMasterVolumeLevelScalar", ctypes.c_void_p),
            ("SetChannelVolumeLevel", ctypes.c_void_p),
            ("SetChannelVolumeLevelScalar", ctypes.c_void_p),
            ("GetChannelVolumeLevel", ctypes.c_void_p),
            ("GetChannelVolumeLevelScalar", ctypes.c_void_p),
            ("SetMute", SET_MUTE),
            ("GetMute", GET_MUTE),
            ("GetVolumeStepInfo", ctypes.c_void_p),
            ("VolumeStepUp", ctypes.c_void_p),
            ("VolumeStepDown", ctypes.c_void_p),
            ("QueryHardwareSupport", ctypes.c_void_p),
            ("GetVolumeRange", ctypes.c_void_p),
        ]


    class IAudioEndpointVolume(ctypes.Structure):
        _fields_ = [("lpVtbl", ctypes.POINTER(IAudioEndpointVolumeVtbl))]


    EndpointVolumePointer = Any


    CLSID_MMDEVICE_ENUMERATOR = GUID.from_string("BCDE0395-E52F-467C-8E3D-C4579291692E")
    IID_IMMDEVICE_ENUMERATOR = GUID.from_string("A95664D2-9614-4F35-A746-DE8DB63617E6")
    IID_IAUDIO_ENDPOINT_VOLUME = GUID.from_string("5CDF2C82-841E-4546-9722-0CF74078229A")

    _ole32 = ctypes.WinDLL("ole32")
    _ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, wintypes.DWORD]
    _ole32.CoInitializeEx.restype = HRESULT
    _ole32.CoUninitialize.argtypes = []
    _ole32.CoUninitialize.restype = None
    _ole32.CoCreateInstance.argtypes = [
        ctypes.POINTER(GUID),
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(GUID),
        ctypes.POINTER(ctypes.c_void_p),
    ]
    _ole32.CoCreateInstance.restype = HRESULT


    def _check_hresult(result: int, operation: str) -> None:
        if result < 0:
            raise OSError(f"{operation} failed with HRESULT 0x{result & 0xFFFFFFFF:08X}")


    def _release(pointer: ctypes.c_void_p) -> None:
        if not pointer.value:
            return
        unknown = ctypes.cast(pointer, ctypes.POINTER(IUnknown))
        unknown.contents.lpVtbl.contents.Release(ctypes.cast(pointer, ctypes.c_void_p))


    class _EndpointVolumeHandle:
        def __init__(self) -> None:
            self._should_uninitialize = False
            self._enumerator = ctypes.c_void_p()
            self._device = ctypes.c_void_p()
            self._endpoint = ctypes.c_void_p()

        def __enter__(self) -> EndpointVolumePointer:
            init_result = _ole32.CoInitializeEx(None, COINIT_APARTMENTTHREADED)
            if init_result in (0, 1):
                self._should_uninitialize = True
            elif init_result != RPC_E_CHANGED_MODE:
                _check_hresult(init_result, "CoInitializeEx")

            try:
                _check_hresult(
                    _ole32.CoCreateInstance(
                        ctypes.byref(CLSID_MMDEVICE_ENUMERATOR),
                        None,
                        CLSCTX_INPROC_SERVER,
                        ctypes.byref(IID_IMMDEVICE_ENUMERATOR),
                        ctypes.byref(self._enumerator),
                    ),
                    "CoCreateInstance",
                )

                enumerator = ctypes.cast(
                    self._enumerator, ctypes.POINTER(IMMDeviceEnumerator)
                )
                _check_hresult(
                    enumerator.contents.lpVtbl.contents.GetDefaultAudioEndpoint(
                        ctypes.cast(self._enumerator, ctypes.c_void_p),
                        E_RENDER,
                        E_MULTIMEDIA,
                        ctypes.byref(self._device),
                    ),
                    "IMMDeviceEnumerator.GetDefaultAudioEndpoint",
                )

                device = ctypes.cast(self._device, ctypes.POINTER(IMMDevice))
                _check_hresult(
                    device.contents.lpVtbl.contents.Activate(
                        ctypes.cast(self._device, ctypes.c_void_p),
                        ctypes.byref(IID_IAUDIO_ENDPOINT_VOLUME),
                        CLSCTX_INPROC_SERVER,
                        None,
                        ctypes.byref(self._endpoint),
                    ),
                    "IMMDevice.Activate",
                )

                return ctypes.cast(
                    self._endpoint, ctypes.POINTER(IAudioEndpointVolume)
                )
            except Exception:
                self.close()
                raise

        def __exit__(self, exc_type, exc, tb) -> None:
            self.close()

        def close(self) -> None:
            _release(self._endpoint)
            _release(self._device)
            _release(self._enumerator)
            self._endpoint = ctypes.c_void_p()
            self._device = ctypes.c_void_p()
            self._enumerator = ctypes.c_void_p()

            if self._should_uninitialize:
                _ole32.CoUninitialize()
                self._should_uninitialize = False


    class WindowsPlaybackMuteBackend:
        """Windows Core Audio backend for the default playback endpoint."""

        def get_mute(self) -> bool:
            with _EndpointVolumeHandle() as endpoint:
                muted = wintypes.BOOL()
                _check_hresult(
                    endpoint.contents.lpVtbl.contents.GetMute(
                        ctypes.cast(endpoint, ctypes.c_void_p), ctypes.byref(muted)
                    ),
                    "IAudioEndpointVolume.GetMute",
                )
                return bool(muted.value)

        def set_mute(self, muted: bool) -> None:
            with _EndpointVolumeHandle() as endpoint:
                _check_hresult(
                    endpoint.contents.lpVtbl.contents.SetMute(
                        ctypes.cast(endpoint, ctypes.c_void_p),
                        wintypes.BOOL(bool(muted)),
                        None,
                    ),
                    "IAudioEndpointVolume.SetMute",
                )


else:

    class WindowsPlaybackMuteBackend:
        """Non-Windows stub used when the module is imported on other platforms."""

        def get_mute(self) -> bool:
            raise OSError("Windows playback mute is only available on Windows")

        def set_mute(self, muted: bool) -> None:
            raise OSError("Windows playback mute is only available on Windows")
