import httpx
import asyncio
import logging

from audio.tts.base_tts import BaseTTS
from audio.playback import play_mp3_async
from config import cfg

ELEVENLABS_TTS_URL = "https://api.elevenlabs.io/v1/text-to-speech/{voice_id}"
DEFAULT_VOICE_ID = "EXAVITQu4vr4xnSDxMaL"  # Sarah — natural, clear


class ElevenLabsProvider(BaseTTS):
    """ElevenLabs TTS — premium quality. Free tier: 10k chars/month."""

    def __init__(self):
        self._voice_id = cfg.elevenlabs_voice_id or DEFAULT_VOICE_ID
        self._fallback = None

    def stop(self):
        if self._fallback:
            self._fallback.stop()

    def set_voice(self, voice):
        import re
        if not re.fullmatch(r"[A-Za-z0-9_-]{10,100}", voice):
            raise ValueError("Use an ElevenLabs voice ID")
        self._voice_id = voice

    async def speak(self, text: str) -> None:
        if not text.strip():
            return

        url = ELEVENLABS_TTS_URL.format(voice_id=self._voice_id)
        headers = {
            "xi-api-key": cfg.elevenlabs_api_key,
            "Content-Type": "application/json",
        }
        payload = {
            "text": text,
            "model_id": "eleven_flash_v2_5",
            "voice_settings": {"stability": 0.5, "similarity_boost": 0.75},
        }

        if self._fallback:
            await self._fallback.speak(text)
            return
        try:
            async with httpx.AsyncClient(timeout=30) as client:
                r = await client.post(url, headers=headers, json=payload)
                r.raise_for_status()
                audio_bytes = r.content
        except asyncio.CancelledError:
            raise
        except Exception:
            logging.getLogger("clicky.voice").exception("ElevenLabs TTS failed; using Windows speech")
            from audio.tts.sapi_tts_provider import SapiTTSProvider
            self._fallback = SapiTTSProvider()
            await self._fallback.speak(text)
            return
        await play_mp3_async(audio_bytes)
