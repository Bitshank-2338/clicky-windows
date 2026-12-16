import asyncio
import io
from types import SimpleNamespace
from unittest.mock import AsyncMock
import wave

import numpy as np
import pytest


@pytest.mark.parametrize('language', ['en', 'fr', ''])
def test_openai_transcription_uses_current_model_and_language_without_rewriting(monkeypatch, language):
    import audio.stt.openai_stt as module
    from storage import set_setting

    set_setting('speech_cleanup', False)
    monkeypatch.setattr(module.cfg, 'whisper_language', language)
    create = AsyncMock(return_value=SimpleNamespace(text='  Hey Clicky.  '))
    monkeypatch.setattr(module, 'AsyncOpenAI', lambda **kwargs: SimpleNamespace(
        audio=SimpleNamespace(transcriptions=SimpleNamespace(create=create))))
    pcm = (np.sin(np.arange(16000) * .2) * 2000).astype(np.int16).tobytes()

    result = asyncio.run(module.OpenAISTT().transcribe(pcm))

    assert result == 'Hey Clicky.'
    create.assert_awaited_once()
    args = create.call_args.kwargs
    assert args['model'] == 'gpt-transcribe'
    assert args['extra_body'] == ({'keywords': ['Clicky'], 'languages': [language]}
                                  if language else {'keywords': ['Clicky']})
    assert 'prompt' not in args
    assert 'response_format' not in args
    with wave.open(io.BytesIO(args['file'].getvalue()), 'rb') as audio:
        assert audio.getframerate() == 16000
        assert audio.getnchannels() == 1
        assert audio.getnframes() == 16000
