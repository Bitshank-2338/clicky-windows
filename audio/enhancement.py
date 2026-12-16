"""Speech-oriented microphone denoising through the CPU RNNoise engine."""

from __future__ import annotations

import sys
import numpy as np
from storage import setting

# The public Windows installer omits the experimental filter and its weights.
CLEANUP_AVAILABLE = not getattr(sys, "frozen", False)


class AudioEnhancementError(RuntimeError):
    """RNNoise is required for cleanup but could not be loaded or run."""


class RNNoiseStream:
    """Stateful RNNoise wrapper for mono PCM16 chunks at the input rate."""

    def __init__(self, sample_rate: int = 16000):
        if sample_rate <= 0:
            raise ValueError("sample_rate must be positive")
        # Quiet laptop speech became unrelated words after RNNoise in a real-mic A/B test.
        self.enabled = CLEANUP_AVAILABLE and setting("speech_cleanup", False)
        self._engine = None
        if self.enabled:
            try:
                from pyrnnoise import RNNoise
                self._engine = RNNoise(sample_rate=sample_rate)
            except Exception as exc:
                raise AudioEnhancementError(
                    "Speech cleanup could not load RNNoise. Reinstall Clicky's audio dependencies."
                ) from exc
        self.sample_rate = sample_rate
        self._finished = False
        self._processed = False
        self._pending = b""

    def process(self, pcm: bytes, *, final: bool = False) -> bytes:
        if self._finished:
            raise RuntimeError("audio stream already finalized")
        if len(pcm) % 2:
            raise ValueError("PCM16 audio must contain complete 16-bit samples")
        if not self.enabled:
            if final:
                self._finished = True
            return pcm
        if not pcm and not final:
            return b""
        if not self._processed and not self._pending and pcm and not np.any(np.frombuffer(pcm, dtype=np.int16)):
            if final:
                self._finished = True
            return pcm

        if final:
            current = self._pending + pcm
            self._pending = b""
        elif self._pending:
            current, self._pending = self._pending, pcm
        else:
            self._pending = pcm
            return b""
        if not current:
            self._finished = final
            return b""
        samples = np.frombuffer(current, dtype=np.int16).reshape(1, -1)
        output = []
        try:
            for _, clean_frame in self._engine.denoise_chunk(samples, partial=final):
                clean_frame = np.asarray(clean_frame, dtype=np.int16).reshape(-1)
                output.append(clean_frame)
        except Exception as exc:
            raise AudioEnhancementError("RNNoise failed while cleaning microphone audio.") from exc
        self._processed = True
        if final:
            self._finished = True
        return np.concatenate(output).astype(np.int16, copy=False).tobytes() if output else b""


def enhance_pcm16(pcm: bytes, sample_rate: int = 16000) -> bytes:
    """Denoise one complete utterance, retaining its duration and PCM format."""
    if sample_rate <= 0:
        raise ValueError("sample_rate must be positive")
    if len(pcm) % 2:
        raise ValueError("PCM16 audio must contain complete 16-bit samples")
    if not pcm or not np.any(np.frombuffer(pcm, dtype=np.int16)):
        return pcm
    stream = RNNoiseStream(sample_rate)
    cleaned = stream.process(pcm, final=True)
    if len(cleaned) != len(pcm):
        raise AudioEnhancementError(
            f"RNNoise changed utterance length ({len(pcm) // 2} to {len(cleaned) // 2} samples)."
        )
    return cleaned
