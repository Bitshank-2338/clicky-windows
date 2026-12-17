import asyncio
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest


@pytest.fixture(autouse=True)
def speech_in_synthetic_capture(monkeypatch):
    monkeypatch.setattr("audio.capture.has_speech", lambda pcm: True)


def test_stale_silence_watcher_cannot_end_restarted_capture():
    from companion_manager import CompanionManager, AppState

    manager = SimpleNamespace(
        _state=AppState.LISTENING,
        _capture_id=2,
        _end_claimed=False,
        _begin_lock=threading.Lock(),
        _last_rms=0.0,
        _listener=SimpleNamespace(stop_recording=Mock(side_effect=AssertionError("stale watcher stopped mic"))),
        _claim_end=lambda capture_id: CompanionManager._claim_end(manager, capture_id),
        _end_capture_and_process=Mock(),
    )
    asyncio.run(CompanionManager._auto_stop_on_silence(manager, 1))

    assert not manager._end_claimed
    manager._end_capture_and_process.assert_not_called()
    manager._listener.stop_recording.assert_not_called()


def _capture_manager(transcript, *, wake=False, dictating=False):
    from companion_manager import AppState

    captured_pcm = np.full(16000, 1000, dtype=np.int16).tobytes()

    class STT:
        async def transcribe(self, pcm):
            return transcript

    queries, states = [], []
    async def process_query(text, *args):
        queries.append(text)

    manager = SimpleNamespace(
        _state=AppState.LISTENING,
        _capture_id=7,
        _end_claimed=True,
        _begin_lock=threading.Lock(),
        _listener=SimpleNamespace(
            stop_recording=lambda: captured_pcm,
            on_recorded_pcm=None,
        ),
        _live_audio=None,
        _live_stt_future=None,
        _wake_capture=wake,
        _dictating=dictating,
        _dictation_context={},
        _current_task=None,
        _cancel_flag=False,
        _get_stt=lambda: STT(),
        _process_query=process_query,
        _emit_state=states.append,
        sig_error=Mock(),
        sig_notice=Mock(),
        sig_dictation_ready=Mock(),
        _test_pcm=captured_pcm,
    )
    return manager, queries, states


def test_genuine_thank_you_is_not_blacklisted(monkeypatch):
    from companion_manager import CompanionManager
    monkeypatch.setattr('audio.capture.has_speech', lambda pcm: True)
    manager, queries, _ = _capture_manager('Thank you.')
    asyncio.run(CompanionManager._end_capture_and_process(manager, 7))
    assert queries == ['Thank you.']


def test_queued_end_from_old_capture_cannot_stop_current_recording():
    from companion_manager import CompanionManager, AppState

    stop_recording = Mock(side_effect=AssertionError("stale end stopped newer mic"))
    manager = SimpleNamespace(
        _state=AppState.LISTENING,
        _capture_id=9,
        _end_claimed=True,
        _begin_lock=threading.Lock(),
        _listener=SimpleNamespace(stop_recording=stop_recording),
    )

    asyncio.run(CompanionManager._end_capture_and_process(manager, 8))

    stop_recording.assert_not_called()


def test_stop_restart_serializes_against_queued_old_end(monkeypatch):
    import companion_manager as module
    from companion_manager import CompanionManager, AppState

    class Listener:
        last_warning = ""
        on_recorded_pcm = None
        def __init__(self):
            self.stops = 0
            self.starts = 0
        def stop_recording(self):
            self.stops += 1
            return b""
        def start_recording(self, initial_pcm=b""):
            self.starts += 1

    listener = Listener()
    states = []
    manager = SimpleNamespace(
        _begin_lock=threading.Lock(),
        _state=AppState.LISTENING,
        _capture_id=10,
        _end_claimed=False,
        _cancel_flag=False,
        _dictating=True,
        _wake_capture=True,
        _listener=listener,
        _live_audio=None,
        _live_stt_future=None,
        _request_future=None,
        _drive=SimpleNamespace(stop=Mock()),
        _pending_drive=None,
        _guided=False,
        _guided_listener=None,
        _current_task=None,
        _loop=None,
        _tts=None,
        _lesson_steps=[],
        _lesson_step_idx=0,
        _voice_lang="en",
        sig_error=Mock(),
        sig_notice=Mock(),
        _begin_capture_locked=lambda *args: CompanionManager._begin_capture_locked(manager, *args),
        _emit_state=lambda state: (states.append(state), setattr(manager, "_state", state)),
    )
    old_capture_id = manager._capture_id
    monkeypatch.setattr(module.cfg, "stt_provider", lambda: "local")
    monkeypatch.setattr("audio.playback.stop_audio", Mock())

    CompanionManager.stop(manager)
    assert not manager._dictating
    new_capture_id = CompanionManager._claim_begin(manager)
    CompanionManager._begin_capture(manager, new_capture_id)
    stops_after_restart = listener.stops
    asyncio.run(CompanionManager._end_capture_and_process(manager, old_capture_id))

    assert listener.starts == 1
    assert listener.stops == stops_after_restart == 1
    assert manager._state is AppState.LISTENING


def test_hotkey_tap_keeps_listening_and_hold_ends_capture(monkeypatch):
    import time
    import companion_manager as module
    from companion_manager import CompanionManager, AppState

    monkeypatch.setattr(module.cfg, "tap_max_seconds", 0.2)
    tap = SimpleNamespace(
        _state=AppState.LISTENING,
        _hotkey_pressed_at=time.monotonic() - 0.1,
        _capture_id=3,
        _claim_end=Mock(),
        _submit=Mock(),
    )
    CompanionManager.on_hotkey_release(tap)
    tap._claim_end.assert_not_called()
    tap._submit.assert_not_called()

    hold = SimpleNamespace(
        _state=AppState.LISTENING,
        _hotkey_pressed_at=time.monotonic() - 1.0,
        _capture_id=4,
        _claim_end=Mock(return_value=True),
        _submit=Mock(),
        _end_capture_and_process=lambda capture_id: capture_id,
    )
    CompanionManager.on_hotkey_release(hold)
    hold._claim_end.assert_called_once_with(4)
    hold._submit.assert_called_once()


def test_silence_watchdog_waits_for_held_ptt_but_keeps_hard_cap(monkeypatch):
    import companion_manager as module
    from companion_manager import CompanionManager, AppState

    for release_at, expected_end in ((6.5, 6.5), (None, 45.0)):
        now = [0.0]
        manager = SimpleNamespace(
            _state=AppState.LISTENING, _capture_id=1, _end_claimed=False,
            _begin_lock=threading.Lock(), _last_rms=0.0, _hotkey_is_down=True,
            _SPEECH_RMS=CompanionManager._SPEECH_RMS,
            _END_SILENCE_S=CompanionManager._END_SILENCE_S,
            _NO_SPEECH_S=CompanionManager._NO_SPEECH_S,
            _MAX_UTTERANCE_S=CompanionManager._MAX_UTTERANCE_S,
            _claim_end=lambda capture_id: CompanionManager._claim_end(manager, capture_id),
        )
        ended = []
        async def finish(capture_id):
            ended.append((capture_id, now[0], manager._hotkey_is_down))
        manager._end_capture_and_process = finish

        async def advance(seconds):
            now[0] += seconds
            if release_at is not None and now[0] >= release_at:
                manager._hotkey_is_down = False

        monkeypatch.setattr(module.time, "monotonic", lambda: now[0])
        monkeypatch.setattr(module.asyncio, "sleep", advance)
        asyncio.run(CompanionManager._auto_stop_on_silence(manager, 1))
        assert ended and ended[0][0] == 1
        assert ended[0][1] >= expected_end
        assert ended[0][2] is (release_at is None)


def test_tap_and_wake_silence_still_ends_after_six_seconds(monkeypatch):
    import companion_manager as module
    from companion_manager import CompanionManager, AppState

    for held in (False,):
        now = [0.0]
        manager = SimpleNamespace(
            _state=AppState.LISTENING, _capture_id=1, _end_claimed=False,
            _begin_lock=threading.Lock(), _last_rms=0.0, _hotkey_is_down=held,
            _SPEECH_RMS=CompanionManager._SPEECH_RMS,
            _END_SILENCE_S=CompanionManager._END_SILENCE_S,
            _NO_SPEECH_S=CompanionManager._NO_SPEECH_S,
            _MAX_UTTERANCE_S=CompanionManager._MAX_UTTERANCE_S,
            _claim_end=lambda capture_id: CompanionManager._claim_end(manager, capture_id),
        )
        ended = []
        async def finish(capture_id):
            ended.append((capture_id, now[0]))
        manager._end_capture_and_process = finish
        async def advance(seconds):
            now[0] += seconds
        monkeypatch.setattr(module.time, "monotonic", lambda: now[0])
        monkeypatch.setattr(module.asyncio, "sleep", advance)
        asyncio.run(CompanionManager._auto_stop_on_silence(manager, 1))
        assert ended and ended[0][1] <= 6.1


def test_wake_capture_strips_prefix_and_processes_query():
    from companion_manager import CompanionManager, AppState

    manager, queries, states = _capture_manager("Hey Clicky, what is on screen?", wake=True)
    asyncio.run(CompanionManager._end_capture_and_process(manager, 7))

    assert queries == ["what is on screen?"]
    assert states[-1] is AppState.IDLE


def test_wake_capture_preserves_click_command_when_wake_word_was_omitted():
    from companion_manager import CompanionManager

    manager, queries, _ = _capture_manager("Click the Save button", wake=True)
    asyncio.run(CompanionManager._end_capture_and_process(manager, 7))

    assert queries == ["Click the Save button"]


def test_ptt_and_dictation_keep_literal_clicky_prefix():
    from companion_manager import CompanionManager

    manager, queries, _ = _capture_manager("Clicky is a word I am dictating", dictating=True)
    asyncio.run(CompanionManager._end_capture_and_process(manager, 7))

    manager.sig_dictation_ready.emit.assert_called_once_with("Clicky is a word I am dictating", {'capture_id': 7})
    assert not queries


def test_queued_dictation_keeps_its_original_capture_identity():
    from companion_manager import CompanionManager

    manager, _, _ = _capture_manager('old transcript', dictating=True)
    class ChangedDuringDelivery:
        def keys(self):
            manager._capture_id = 8
            return []
    manager._dictation_context = ChangedDuringDelivery()
    asyncio.run(CompanionManager._end_capture_and_process(manager, 7))
    text, context = manager.sig_dictation_ready.emit.call_args.args
    assert text == 'old transcript'
    assert context['capture_id'] == 7 != manager._capture_id


def test_ptt_normal_completion_keeps_literal_prefix():
    from companion_manager import CompanionManager, AppState

    manager, queries, states = _capture_manager("Clicky, what is on screen?")
    asyncio.run(CompanionManager._end_capture_and_process(manager, 7))

    assert queries == ["Clicky, what is on screen?"]
    assert states[-1] is AppState.IDLE


def test_non_speech_capture_skips_stt_and_query_and_cancels_live_future(monkeypatch):
    from concurrent.futures import Future
    from companion_manager import CompanionManager, AppState

    monkeypatch.setattr("audio.capture.has_speech", lambda pcm: False)
    manager, queries, states = _capture_manager("fabricated transcript")
    manager._get_stt = Mock(side_effect=AssertionError("non-speech reached STT"))
    live_future = Future()
    manager._live_stt_future = live_future

    asyncio.run(CompanionManager._end_capture_and_process(manager, 7))

    assert live_future.cancelled()
    assert manager._live_stt_future is None
    assert not manager.sig_error.emit.called
    assert "No speech detected" in manager.sig_notice.emit.call_args.args[0]
    assert not queries and not manager._dictating
    assert states[-1] is AppState.IDLE


def test_vad_failure_is_visible_and_preserves_newer_future_owner(monkeypatch):
    from companion_manager import CompanionManager, AppState

    manager, queries, states = _capture_manager("must not process")
    captured_future, newer_future = Mock(), Mock()
    manager._live_stt_future = captured_future
    def fail_check(pcm):
        manager._live_stt_future = newer_future
        raise RuntimeError("Silero model unavailable")
    monkeypatch.setattr("audio.capture.has_speech", fail_check)

    asyncio.run(CompanionManager._end_capture_and_process(manager, 7))

    captured_future.cancel.assert_called_once()
    assert manager._live_stt_future is newer_future
    assert "Speech check failed" in manager.sig_error.emit.call_args.args[0]
    assert "was not transcribed" in manager.sig_error.emit.call_args.args[0]
    assert not queries and not manager._dictating
    assert states[-1] is AppState.IDLE


def test_accepted_capture_reaches_stt_as_original_pcm():
    from companion_manager import CompanionManager

    manager, queries, _ = _capture_manager("Say hello")
    received = []
    class STT:
        async def transcribe(self, pcm):
            received.append(pcm)
            return "Say hello"
    manager._get_stt = lambda: STT()

    asyncio.run(CompanionManager._end_capture_and_process(manager, 7))

    assert received == [manager._test_pcm]
    assert queries == ["Say hello"]


def test_wake_pcm_is_buffered_and_sent_to_stream_once(monkeypatch):
    from audio.ambient_listener import AmbientListener

    listener = AmbientListener(lambda _: None, lambda _: None, ambient=False)
    listener._open_stream = lambda: None
    listener._running = True
    streamed = []
    listener.on_recorded_pcm = streamed.append
    wake_pcm = np.full(16000, 1000, dtype=np.int16).tobytes()
    query_pcm = np.full(480, 2000, dtype=np.int16)

    listener.start_recording(wake_pcm)
    listener._callback(query_pcm.reshape(-1, 1), len(query_pcm), None, None)

    assert listener.stop_recording() == wake_pcm + query_pcm.tobytes()
    assert streamed == [wake_pcm, query_pcm.tobytes()]


def test_wake_prefix_is_removed_but_query_and_wake_only_are_handled():
    from companion_manager import _strip_wake_prefix

    assert _strip_wake_prefix("Hey Clicky, what is on screen?") == "what is on screen?"
    assert _strip_wake_prefix("clicky") == ""
    assert _strip_wake_prefix("click the Save button") == "click the Save button"
    assert _strip_wake_prefix("click e, show me") == "show me"
    assert _strip_wake_prefix("Could you clicky open the menu") == "Could you clicky open the menu"


def test_playback_surfaces_error_when_both_output_paths_fail(monkeypatch):
    import audio.playback as playback

    class BrokenStream:
        def __init__(self, **kwargs):
            raise OSError("stream unavailable")

    monkeypatch.setattr(playback.sd, "OutputStream", BrokenStream)
    monkeypatch.setattr(playback.sd, "play", Mock(side_effect=OSError("device unavailable")))
    monkeypatch.setattr(playback.sd, "get_stream", Mock(return_value=SimpleNamespace(active=False)))
    playback._stop_event.clear()

    with __import__("pytest").raises(OSError, match="device unavailable"):
        playback._blocking_play_chunked(np.ones(10, dtype=np.float32), 16000)


def test_playback_swallows_output_error_after_cancellation(monkeypatch):
    import audio.playback as playback

    class BrokenStream:
        def __init__(self, **kwargs):
            raise OSError("stream stopped during cancellation")

    monkeypatch.setattr(playback.sd, "OutputStream", BrokenStream)
    monkeypatch.setattr(playback.sd, "play", Mock(side_effect=AssertionError("fallback after cancel")))
    playback._stop_event.set()

    playback._blocking_play_chunked(np.ones(10, dtype=np.float32), 16000)
    playback._stop_event.clear()


def test_new_playback_cannot_revive_cancelled_worker(monkeypatch):
    import audio.playback as playback

    old_playback = playback._arm_audio()
    old_playback.set()
    playback._arm_audio()  # models the next answer clearing the shared event
    class Stream:
        write = Mock()
        def __enter__(self): return self
        def __exit__(self, *args): pass
    stream = Stream()
    monkeypatch.setattr(playback.sd, "OutputStream", lambda **kwargs: stream)
    playback._stop_event.clear()

    playback._blocking_play_chunked(np.ones(10, dtype=np.float32), 16000, old_playback)

    stream.write.assert_not_called()


def test_new_capture_waits_until_stop_cleanup_finishes(monkeypatch):
    import companion_manager as module

    stopping, release, attempted, started = (threading.Event() for _ in range(4))
    def pause_cleanup():
        stopping.set()
        assert release.wait(5)

    manager = SimpleNamespace(
        _begin_lock=threading.Lock(), _capture_id=0, _state=module.AppState.IDLE,
        _listener=SimpleNamespace(on_recorded_pcm=None),
        _live_audio=None, _live_stt_future=None, _request_future=None,
        _drive=SimpleNamespace(stop=pause_cleanup), _guided_listener=None,
        _current_task=None, _loop=None, _tts=None,
        _emit_state=lambda state: setattr(manager, '_state', state),
    )
    monkeypatch.setattr('audio.playback.stop_audio', Mock())
    stopper = threading.Thread(target=module.CompanionManager.stop, args=(manager,))
    def begin():
        attempted.set()
        if module.CompanionManager._claim_begin(manager):
            started.set()
    beginner = threading.Thread(target=begin)
    stopper.start()
    try:
        assert stopping.wait(5)
        beginner.start()
        assert attempted.wait(5)
        assert not started.wait(.05)
    finally:
        release.set()
        stopper.join(5)
        if beginner.ident:
            beginner.join(5)
    assert started.is_set()
    assert manager._state is module.AppState.LISTENING
