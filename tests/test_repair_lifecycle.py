import asyncio
import os
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import Mock

import pytest


def test_cancelled_reply_cannot_overwrite_restarted_microphone(monkeypatch):
    from companion_manager import AppState, CompanionManager

    async def scenario():
        async def speak(_text):
            await asyncio.sleep(30)
        manager = SimpleNamespace(
            _state=AppState.IDLE, _capture_id=1, _begin_lock=threading.Lock(),
            _listener=SimpleNamespace(on_recorded_pcm=None),
            _live_audio=None, _live_stt_future=None, _request_future=None,
            _drive=SimpleNamespace(stop=Mock()), _guided_listener=None,
            _tts=None, _current_task=None, _loop=asyncio.get_running_loop(),
            _get_tts=lambda: SimpleNamespace(speak=speak),
            sig_response_chunk=Mock(), sig_response_done=Mock(), sig_error=Mock(),
        )
        manager._emit_state = lambda value: setattr(manager, '_state', value)
        task = asyncio.create_task(CompanionManager._reply_local(manager, 'fixture'))
        await asyncio.sleep(0)
        assert manager._state is AppState.SPEAKING
        CompanionManager.stop(manager)
        capture_id = CompanionManager._claim_begin(manager)
        await asyncio.gather(task, return_exceptions=True)
        assert capture_id == manager._capture_id
        assert manager._state is AppState.LISTENING
    monkeypatch.setattr('audio.playback.stop_audio', Mock())
    asyncio.run(scenario())


def test_cancelled_quiz_cannot_overwrite_restarted_microphone(monkeypatch):
    import companion_manager as module
    from companion_manager import AppState, CompanionManager

    async def scenario():
        started = asyncio.Event()
        class Provider:
            async def stream_response(self, **_):
                started.set()
                await asyncio.sleep(30)
                yield 'Question?'
        manager = SimpleNamespace(
            _state=AppState.IDLE, _capture_id=1, _begin_lock=threading.Lock(),
            _listener=SimpleNamespace(on_recorded_pcm=None),
            _live_audio=None, _live_stt_future=None, _request_future=None,
            _drive=SimpleNamespace(stop=Mock()), _guided_listener=None,
            _tts=None, _current_task=None, _loop=asyncio.get_running_loop(),
            _privacy_guard=False, _current_model='fixture', _app_memory={},
            _get_llm=lambda: Provider(), sig_response_chunk=Mock(),
            sig_response_done=Mock(), sig_error=Mock(),
        )
        manager._emit_state = lambda value: setattr(manager, '_state', value)
        task = asyncio.create_task(CompanionManager._kickoff_quiz(manager))
        await asyncio.wait_for(started.wait(), 3)
        CompanionManager.stop(manager)
        CompanionManager._claim_begin(manager)
        await asyncio.gather(task, return_exceptions=True)
        assert manager._state is AppState.LISTENING
    monkeypatch.setattr(module, 'active_window_title', lambda: 'Fixture editor')
    monkeypatch.setattr(module, 'capture_all_screens', lambda **_: [])
    monkeypatch.setattr('audio.playback.stop_audio', Mock())
    asyncio.run(scenario())


def test_resampler_flush_failure_closes_microphone_and_clears_recording():
    from audio.ambient_listener import AmbientListener, Mode
    class BrokenStream:
        active = True
        closed = False
        def stop(self): raise OSError('driver failed to stop')
        def close(self): self.closed = True
    listener = AmbientListener(lambda *_: None, lambda *_: None, ambient=False)
    stream = listener._stream = BrokenStream()
    listener._running = True
    listener._mode = Mode.RECORDING
    listener._rec_buffer = [b'fixture']
    with pytest.raises(OSError, match='driver'):
        listener.stop_recording()
    assert stream.closed and listener._stream is None
    assert listener._mode is Mode.STANDBY and not listener._running
    assert not listener._rec_buffer


def test_stop_still_cancels_turn_and_returns_idle_when_microphone_stop_fails(monkeypatch):
    from companion_manager import AppState, CompanionManager
    manager = SimpleNamespace(
        _state=AppState.LISTENING, _capture_id=1, _begin_lock=threading.Lock(),
        _listener=SimpleNamespace(on_recorded_pcm=None, stop_recording=Mock(side_effect=OSError('driver'))),
        _live_audio=None, _live_stt_future=None, _request_future=None,
        _drive=SimpleNamespace(stop=Mock()), _guided_listener=None,
        _tts=None, _current_task=None, _loop=None, sig_error=Mock(),
    )
    manager._emit_state = lambda value: setattr(manager, '_state', value)
    monkeypatch.setattr('audio.playback.stop_audio', Mock())
    CompanionManager.stop(manager)
    assert manager._state is AppState.IDLE
    manager.sig_error.emit.assert_called_once()


@pytest.mark.parametrize('clear', [False, True])
def test_rejected_provider_save_keeps_runtime_selection(monkeypatch, clear):
    from config import Config
    cfg = Config.__new__(Config)
    cfg._write_env = Mock(side_effect=OSError('disk full'))
    monkeypatch.setenv('CLICKY_ACTIVE_LLM', 'ollama')
    with pytest.raises(OSError):
        cfg.clear_active_llm() if clear else cfg.set_active_llm('claude')
    assert os.environ['CLICKY_ACTIVE_LLM'] == 'ollama'


def test_failed_provider_switch_keeps_active_request_and_clients(monkeypatch):
    import companion_manager as module
    manager = SimpleNamespace(stop=Mock(), _retire_llm=Mock(), _stt=object(), _tts=object())
    before = (manager._stt, manager._tts)
    monkeypatch.setattr(module.cfg, 'set_active_llm', Mock(side_effect=OSError('disk full')))
    with pytest.raises(OSError):
        module.CompanionManager.set_active_provider(manager, 'claude')
    manager.stop.assert_not_called()
    manager._retire_llm.assert_not_called()
    assert (manager._stt, manager._tts) == before


def test_ollama_selection_is_persisted_and_failed_write_does_not_change_it(monkeypatch):
    from config import Config
    from storage import setting
    cfg = Config.__new__(Config)
    monkeypatch.setenv('CLICKY_OLLAMA_TEXT_MODEL', '')
    cfg.set_ollama_model('text', 'installed:tag')
    assert setting('CLICKY_OLLAMA_TEXT_MODEL') == 'installed:tag'
    cfg._write_env = Mock(side_effect=OSError('disk full'))
    with pytest.raises(OSError):
        cfg.set_ollama_model('text', 'other:tag')
    assert cfg.get_ollama_model('text') == 'installed:tag'


@pytest.mark.parametrize('backend', ['faster', 'cpp'])
def test_overlapping_local_transcriptions_load_only_one_model(monkeypatch, backend):
    calls = []
    entered = threading.Event()
    release = threading.Event()
    def build(*_args, **_kwargs):
        calls.append(object())
        entered.set()
        assert release.wait(3)
        return calls[-1]
    if backend == 'faster':
        import audio.stt.faster_whisper_stt as module
        monkeypatch.setattr(module, '_model_cache', None)
        monkeypatch.setitem(sys.modules, 'faster_whisper', SimpleNamespace(WhisperModel=build))
        load = module._get_model
    else:
        from audio.stt.whisper_cpp_stt import WhisperCppSTT
        monkeypatch.setitem(sys.modules, 'pywhispercpp.model', SimpleNamespace(Model=build))
        load = WhisperCppSTT()._load
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(load)
        assert entered.wait(3)
        second = pool.submit(load)
        time.sleep(0.03)
        release.set()
        assert first.result(3) is second.result(3)
    assert len(calls) == 1


def test_second_process_cannot_acquire_live_instance_lock():
    from main import _acquire_instance
    lock = _acquire_instance()
    assert lock is not None
    try:
        child = subprocess.run(
            [sys.executable, '-c', 'from main import _acquire_instance; print(_acquire_instance() is None)'],
            capture_output=True, text=True, check=True, timeout=20)
        assert child.stdout.strip() == 'True'
    finally:
        lock.unlock()
    next_lock = _acquire_instance()
    assert next_lock is not None
    next_lock.unlock()


def test_key_reveal_fails_closed_and_reprotects_recreated_native_handle(qt_app, monkeypatch):
    from PyQt6.QtCore import QEvent
    from PyQt6.QtWidgets import QLineEdit
    from ui.api_keys_dialog import ApiKeysDialog
    from tutor import is_sensitive_window
    protect = Mock()
    monkeypatch.setattr('screen.privacy.exclude_window', protect)
    dialog = ApiKeysDialog()
    try:
        dialog.show()
        assert protect.called and is_sensitive_window(dialog.windowTitle())
        dialog._reveal.setChecked(True)
        assert all(edit.echoMode() == QLineEdit.EchoMode.Normal for edit in dialog._edits.values())
        protect.side_effect = OSError('affinity unavailable')
        qt_app.sendEvent(dialog, QEvent(QEvent.Type.WinIdChange))
        assert not dialog._reveal.isChecked()
        assert all(edit.echoMode() == QLineEdit.EchoMode.Password for edit in dialog._edits.values())
        dialog._reveal.setChecked(True)
        assert not dialog._reveal.isChecked()
        assert all(edit.echoMode() == QLineEdit.EchoMode.Password for edit in dialog._edits.values())
    finally:
        dialog.close()
        dialog.deleteLater()
