import asyncio
import threading

import pytest


@pytest.mark.parametrize('text', ['Voice settings sample.', 'Saved Sketch narration.'])
def test_preview_and_replay_stop_cancels_synthesis(monkeypatch, qt_app, text):
    import companion_manager as module
    monkeypatch.setattr(module.skills_pkg, 'load_all', lambda: [])
    started, cancelled = threading.Event(), threading.Event()
    completed = []

    class TTS:
        async def speak(self, value):
            started.set()
            try:
                await asyncio.sleep(30)
                completed.append(value)
            except asyncio.CancelledError:
                cancelled.set()
                raise

    manager = module.CompanionManager()
    manager._get_tts = lambda: TTS()
    try:
        manager.speak_text(text)
        assert started.wait(5)
        manager.stop()
        assert cancelled.wait(5)
        assert not completed
    finally:
        manager.shutdown()
        manager._thread.join(5)


def test_local_speech_normal_completion_and_error_notice(monkeypatch, qt_app):
    from PyQt6.QtCore import Qt
    import companion_manager as module
    monkeypatch.setattr(module.skills_pkg, 'load_all', lambda: [])
    spoken, errors = [], []

    class TTS:
        async def speak(self, text):
            spoken.append(text)
            if text == 'fail':
                raise OSError('speaker disconnected')

    manager = module.CompanionManager()
    manager._get_tts = lambda: TTS()
    manager.sig_error.connect(errors.append, Qt.ConnectionType.DirectConnection)
    try:
        manager.speak_text('sample')
        manager._request_future.result(5)
        assert spoken == ['sample']
        manager.speak_text('fail')
        manager._request_future.result(5)
        assert len(errors) == 1 and 'speaker disconnected' in errors[0]
        assert manager._state == module.AppState.IDLE
    finally:
        manager.shutdown()
        manager._thread.join(5)


def test_cancelled_fallback_does_not_stop_new_playback(monkeypatch):
    from types import SimpleNamespace
    import numpy as np
    import audio.playback as playback

    class BrokenOutput:
        def __init__(self, **kwargs):
            raise OSError('use fallback')

    stopped = []
    old_stream = SimpleNamespace(active=True, abort=lambda: stopped.append('old'))
    new_stream = SimpleNamespace(active=True, abort=lambda: stopped.append('new'))
    active = [old_stream]
    old_event = playback._arm_audio()

    def next_playback(_milliseconds):
        playback._arm_audio()
        active[0] = new_stream

    monkeypatch.setattr(playback.sd, 'OutputStream', BrokenOutput)
    monkeypatch.setattr(playback.sd, 'play', lambda *args, **kwargs: None)
    monkeypatch.setattr(playback.sd, 'get_stream', lambda: active[0])
    monkeypatch.setattr(playback.sd, 'sleep', next_playback)
    monkeypatch.setattr(playback.sd, 'stop', lambda: stopped.append('global'))
    playback._blocking_play_chunked(np.ones(160), 16000, old_event)
    assert stopped == ['old']


@pytest.mark.parametrize('fallback', [False, True])
def test_playback_still_delivers_audio_normally(monkeypatch, fallback):
    from types import SimpleNamespace
    import numpy as np
    import audio.playback as playback
    written = []
    class Stream:
        def __enter__(self):
            if fallback:
                raise OSError('use compatible playback')
            return self
        def __exit__(self, *args):
            pass
        def write(self, samples):
            written.append(samples.flatten().copy())
    monkeypatch.setattr(playback.sd, 'OutputStream', lambda **kwargs: Stream())
    monkeypatch.setattr(playback.sd, 'play', lambda samples, **kwargs: written.append(samples.copy()))
    monkeypatch.setattr(playback.sd, 'get_stream', lambda: SimpleNamespace(active=False))
    pcm = np.linspace(-.1, .1, 1600, dtype=np.float32)
    playback._blocking_play_chunked(pcm, 16000, playback._arm_audio())
    assert np.array_equal(np.concatenate(written), pcm)


@pytest.mark.parametrize('mode', ['repeat', 'quiz'])
def test_repeat_and_quiz_report_speaker_failure(monkeypatch, qt_app, mode):
    from PyQt6.QtCore import Qt
    import companion_manager as module
    monkeypatch.setattr(module.skills_pkg, 'load_all', lambda: [])
    monkeypatch.setattr(module, 'active_window_title', lambda: 'Test editor')
    monkeypatch.setattr(module, 'capture_all_screens', lambda **kwargs: [])
    class TTS:
        async def speak(self, text):
            raise OSError('speaker disconnected')
    class LLM:
        async def stream_response(self, **kwargs):
            yield 'What do you see?'
    manager = module.CompanionManager()
    manager._get_tts = lambda: TTS()
    manager._get_llm = lambda: LLM()
    manager._last_response = 'Previous answer.'
    errors = []
    manager.sig_error.connect(errors.append, Qt.ConnectionType.DirectConnection)
    try:
        request = manager._process_query('repeat') if mode == 'repeat' else manager._kickoff_quiz()
        manager._submit(request).result(5)
        assert len(errors) == 1 and 'speaker disconnected' in errors[0]
        assert manager._state is module.AppState.IDLE
    finally:
        manager.shutdown()
        manager._thread.join(5)
