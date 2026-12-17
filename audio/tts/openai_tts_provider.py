from openai import AsyncOpenAI

from audio.tts.base_tts import BaseTTS
from audio.playback import play_mp3_async
from config import cfg
import asyncio
import logging
from storage import setting


class OpenAITTSProvider(BaseTTS):
    """OpenAI TTS — high quality, $15/1M chars."""

    def __init__(self):
        # Ignore OPENAI_BASE_URL overrides used by compatible chat backends.
        self._client = AsyncOpenAI(api_key=cfg.openai_api_key, base_url="https://api.openai.com/v1")
        self._voice = setting("voice_openai", "alloy") or "alloy"
        self._fallback = None

    def set_voice(self, voice):
        if voice not in {"alloy", "ash", "ballad", "coral", "echo", "fable", "nova", "onyx", "sage", "shimmer"}:
            raise ValueError("Unknown OpenAI voice")
        self._voice = voice

    async def speak(self, text: str) -> None:
        if not text.strip():
            return

        if self._fallback:
            await self._fallback.speak(text)
            return
        try:
            response = await self._client.audio.speech.create(
                model="tts-1", voice=self._voice, input=text, response_format="mp3",
            )
        except asyncio.CancelledError:
            raise
        except Exception:
            logging.getLogger("clicky.voice").exception("OpenAI TTS failed; using Windows speech")
            from audio.tts.sapi_tts_provider import SapiTTSProvider
            self._fallback = SapiTTSProvider()
            await self._fallback.speak(text)
            return
        await play_mp3_async(response.content)

    def stop(self):
        if self._fallback:
            self._fallback.stop()
