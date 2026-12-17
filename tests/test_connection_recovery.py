import asyncio
import socket
import sys
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest


def test_bridge_retries_occupied_port_without_blocking_chat(monkeypatch):
    from browser_bridge import BrowserBridge
    from companion_manager import CompanionManager

    async def scenario():
        bridge = BrowserBridge()
        with socket.socket() as busy:
            busy.bind(('127.0.0.1', 0))
            busy.listen()
            port = busy.getsockname()[1]
            manager = SimpleNamespace(_shutdown=threading.Event(), sig_notice=Mock(),
                                      _browser=SimpleNamespace(start=lambda: bridge.start(port)))
            sleep = asyncio.sleep
            async def release_port(delay):
                if delay == 0:
                    return await sleep(0)
                assert delay > 0 and bridge.runner is None
                busy.close()
            monkeypatch.setattr(asyncio, 'sleep', release_port)
            try:
                await CompanionManager._start_browser_bridge(manager)
                assert bridge.port == port
                manager.sig_notice.emit.assert_called_once()
            finally:
                await bridge.close()
    asyncio.run(scenario())


def test_cached_whisper_does_not_contact_hub(monkeypatch):
    import audio.stt.faster_whisper_stt as stt
    build = Mock()
    monkeypatch.setitem(sys.modules, 'faster_whisper', SimpleNamespace(WhisperModel=build))
    monkeypatch.setattr(stt, '_model_cache', None)
    assert stt._get_model() is build.return_value
    assert build.call_count == 1 and build.call_args.kwargs['local_files_only']


def test_first_download_failure_explains_typed_fallback(monkeypatch):
    import audio.stt.faster_whisper_stt as stt
    build = Mock(side_effect=[OSError('cache miss'), ConnectionError('offline')])
    monkeypatch.setitem(sys.modules, 'faster_whisper', SimpleNamespace(WhisperModel=build))
    monkeypatch.setattr(stt, '_model_cache', None)
    with pytest.raises(RuntimeError, match='type your question'):
        stt._get_model()
    assert stt._model_cache is None


def test_ollama_startup_runs_off_request_loop(monkeypatch):
    from ai import ollama_bootstrap
    from ai.ollama_provider import OllamaProvider

    async def scenario():
        provider = OllamaProvider()
        await provider.close()
        provider._base = 'http://127.0.0.1:11434'
        started = []
        def launch(timeout):
            started.append(threading.get_ident())
            return True
        def respond(request):
            if not started:
                raise httpx.ConnectError('offline', request=request)
            return httpx.Response(200, json={'capabilities': ['vision']})
        monkeypatch.setattr(ollama_bootstrap, 'ensure_ollama_running', launch)
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            provider._client = client
            assert await provider.supports_images('fixture')
            assert len(started) == 1 and started[0] != threading.get_ident()
    asyncio.run(scenario())
