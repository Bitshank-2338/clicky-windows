import asyncio
from types import SimpleNamespace

import pytest


@pytest.mark.parametrize("provider_name", ["openai", "elevenlabs"])
def test_cloud_tts_synthesis_failure_uses_sapi_once(monkeypatch, provider_name):
    import audio.tts.sapi_tts_provider as sapi
    spoken, stopped = [], []

    class Local:
        async def speak(self, text):
            spoken.append(text)
        def stop(self):
            stopped.append(True)

    monkeypatch.setattr(sapi, "SapiTTSProvider", Local)
    if provider_name == "openai":
        import audio.tts.openai_tts_provider as module
        class Speech:
            async def create(self, **kwargs):
                raise OSError("offline")
        class Client:
            def __init__(self, **kwargs):
                self.audio = SimpleNamespace(speech=Speech())
        monkeypatch.setattr(module, "AsyncOpenAI", Client)
        provider = module.OpenAITTSProvider()
    else:
        import audio.tts.elevenlabs_provider as module
        class Client:
            async def __aenter__(self): return self
            async def __aexit__(self, *args): pass
            async def post(self, *args, **kwargs): raise OSError("offline")
        monkeypatch.setattr(module.httpx, "AsyncClient", lambda **kwargs: Client())
        provider = module.ElevenLabsProvider()
    asyncio.run(provider.speak("Hello"))
    provider.stop()
    assert spoken == ["Hello"] and stopped == [True]


@pytest.mark.parametrize("provider_name", ["openai", "elevenlabs"])
def test_cloud_tts_playback_failure_does_not_retry_sapi(monkeypatch, provider_name):
    import audio.tts.sapi_tts_provider as sapi
    class Local:
        def __init__(self): raise AssertionError("must not retry playback")
    monkeypatch.setattr(sapi, "SapiTTSProvider", Local)
    async def broken(_): raise OSError("speaker disconnected")
    if provider_name == "openai":
        import audio.tts.openai_tts_provider as module
        class Speech:
            async def create(self, **kwargs): return SimpleNamespace(content=b"audio")
        class Client:
            def __init__(self, **kwargs): self.audio = SimpleNamespace(speech=Speech())
        monkeypatch.setattr(module, "AsyncOpenAI", Client)
        monkeypatch.setattr(module, "play_mp3_async", broken)
        provider = module.OpenAITTSProvider()
    else:
        import audio.tts.elevenlabs_provider as module
        class Response:
            content = b"audio"
            def raise_for_status(self): pass
        class Client:
            async def __aenter__(self): return self
            async def __aexit__(self, *args): pass
            async def post(self, *args, **kwargs): return Response()
        monkeypatch.setattr(module.httpx, "AsyncClient", lambda **kwargs: Client())
        monkeypatch.setattr(module, "play_mp3_async", broken)
        provider = module.ElevenLabsProvider()
    with pytest.raises(OSError, match="speaker disconnected"):
        asyncio.run(provider.speak("Hello"))
