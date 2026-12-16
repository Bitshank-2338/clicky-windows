import asyncio
import io
from openai import AsyncOpenAI

from audio.stt.base_stt import BaseSTT
from audio.capture import pcm16_to_wav
from config import cfg


class OpenAISTT(BaseSTT):
    """Transcribe recorded speech with OpenAI's current file transcription model."""

    def __init__(self):
        # OPENAI_BASE_URL can be a custom chat server. Never send it voice data or the official key.
        self._client = AsyncOpenAI(api_key=cfg.openai_api_key, base_url="https://api.openai.com/v1")

    async def transcribe(self, pcm_bytes: bytes, sample_rate: int = 16000) -> str:
        wav_bytes = await asyncio.to_thread(pcm16_to_wav, pcm_bytes, sample_rate)
        audio_file = io.BytesIO(wav_bytes)
        audio_file.name = "audio.wav"
        hints = {"keywords": ["Clicky"]}
        if cfg.whisper_language:
            hints["languages"] = [cfg.whisper_language]
        result = await self._client.audio.transcriptions.create(
            model="gpt-transcribe",
            file=audio_file,
            extra_body=hints,
        )
        return result.strip() if isinstance(result, str) else result.text.strip()
