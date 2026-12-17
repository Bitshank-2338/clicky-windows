import threading
from typing import Callable, Optional

import numpy as np
import sounddevice as sd

SAMPLE_RATE = 16000
CHANNELS    = 1
BLOCK_SIZE  = 1024


class MicCapture:
    """
    Real-time microphone capture using sounddevice (PortAudio wrapper).
    No C compilation required — ships prebuilt wheels on Windows.
    """

    def __init__(
        self,
        on_audio_chunk: Callable[[bytes], None],
        on_level: Callable[[float], None],
    ):
        self._on_chunk = on_audio_chunk
        self._on_level = on_level
        self._stream: Optional[sd.InputStream] = None
        self._running = False

    def start(self):
        if self._running:
            return
        self._running = True
        try:
            from audio.devices import open_input_stream
            self._stream, _, _ = open_input_stream(self._callback)
        except Exception:
            self._running = False
            raise

    def stop(self):
        if self._stream:
            stream = self._stream
            try:
                from audio.devices import flush_input_stream
                flush_input_stream(stream)
            except Exception:
                pass
            self._running = False
            try:
                stream.close()
            except Exception:
                pass
            self._stream = None
        self._running = False

    def _callback(self, indata: np.ndarray, frames: int, time_info, status):
        if not self._running:
            return
        pcm_bytes = indata.tobytes()
        pcm_float = indata.astype(np.float32) / 32768.0
        rms = float(np.sqrt(np.mean(pcm_float ** 2)))
        self._on_level(rms)
        self._on_chunk(pcm_bytes)


def apply_noise_gate(pcm_data: bytes, threshold: float = 0.008) -> bytes:
    """
    Legacy explicit gate helper. Do not apply this to speech: short quiet
    consonants and word endings can fall below a fixed block threshold.
    """
    audio = np.frombuffer(pcm_data, dtype=np.int16).astype(np.float32) / 32768.0
    if len(audio) == 0 or threshold <= 0:
        return pcm_data
    block = max(1, SAMPLE_RATE * 30 // 1000)  # ~30ms
    out = audio.copy()
    for i in range(0, len(audio), block):
        chunk = audio[i:i + block]
        if len(chunk) == 0:
            continue
        rms = float(np.sqrt(np.mean(chunk ** 2)))
        if rms < threshold:
            out[i:i + block] = 0.0
    return (out * 32767).astype(np.int16).tobytes()


def capture_problem(pcm_data: bytes) -> str:
    if len(pcm_data) < SAMPLE_RATE // 10 * 2:
        return 'No microphone audio arrived. Check the selected device and Windows microphone permissions in Settings → Microphone.'
    audio = np.frombuffer(pcm_data, dtype=np.int16).astype(np.int32)
    if np.max(np.abs(audio)) <= 2:
        return 'The microphone produced silence. Check mute, the Windows input level and the selected device. Use Settings → Microphone → Test microphone.'
    return ''


def has_speech(pcm_data: bytes) -> bool:
    """Return whether raw 16 kHz mono PCM16 contains a Silero speech segment."""
    from faster_whisper.vad import VadOptions, get_speech_timestamps

    audio = np.frombuffer(pcm_data, dtype=np.int16).astype(np.float32) / 32768.0
    options = VadOptions(threshold=0.35, min_speech_duration_ms=100, speech_pad_ms=300)
    return bool(get_speech_timestamps(audio, vad_options=options, sampling_rate=SAMPLE_RATE))


def trim_silence(pcm_data: bytes, threshold: float = 0.008, pad_ms: int = 250) -> bytes:
    """
    Trims leading/trailing silence from a recorded utterance before it goes
    to Whisper — reduces hallucinated/garbled transcriptions caused by
    long silent stretches at the start or end of a push-to-talk clip.
    Keeps a small padding around detected speech.
    """
    audio = np.frombuffer(pcm_data, dtype=np.int16).astype(np.float32) / 32768.0
    if len(audio) == 0:
        return pcm_data
    if len(audio) * 1000 // SAMPLE_RATE < 30:
        return pcm_data
    block = max(1, SAMPLE_RATE * 30 // 1000)
    levels = [float(np.sqrt(np.mean(audio[i:i + block] ** 2)))
              for i in range(0, len(audio), block)]
    # A fixed 0.008 threshold erased quiet speech; scale it down for quiet
    # recordings while retaining an absolute floor for ordinary room noise.
    active_threshold = max(2.0 / 32768.0, min(threshold, max(levels) * 0.12))
    is_speech = [level > active_threshold for level in levels]
    if not any(is_speech):
        return pcm_data  # all silence — let caller decide (e.g. skip/re-record)
    first = next(i for i, s in enumerate(is_speech) if s)
    last = len(is_speech) - 1 - next(i for i, s in enumerate(reversed(is_speech)) if s)
    pad_blocks = max(1, pad_ms * SAMPLE_RATE // 1000 // block)
    start = max(0, (first - pad_blocks) * block)
    end = min(len(audio), (last + 1 + pad_blocks) * block)
    trimmed = audio[start:end]
    return (trimmed * 32767).astype(np.int16).tobytes()


def resample_pcm(pcm_data: bytes, from_rate: int, to_rate: int = SAMPLE_RATE) -> bytes:
    """
    Band-limited sample-rate conversion for devices that cannot open at 16 kHz.
    """
    if from_rate <= 0 or to_rate <= 0:
        raise ValueError("sample rates must be positive")
    if len(pcm_data) % 2:
        raise ValueError("PCM16 audio must contain complete 16-bit samples")
    if from_rate == to_rate:
        return pcm_data
    audio = np.frombuffer(pcm_data, dtype=np.int16).astype(np.float32) / 32768.0
    if not len(audio):
        return pcm_data
    n_out = round(len(audio) * to_rate / from_rate)
    if n_out <= 0:
        return b""
    try:
        import soxr
        resampled = soxr.resample(audio, from_rate, to_rate, quality="HQ")
    except Exception as exc:
        raise RuntimeError("High-quality audio resampling is unavailable.") from exc
    resampled = np.asarray(resampled[:n_out], dtype=np.float32)
    if len(resampled) < n_out:
        resampled = np.pad(resampled, (0, n_out - len(resampled)))
    return (np.clip(resampled, -1.0, 1.0) * 32767.0).astype(np.int16).tobytes()


def normalize_audio(pcm_data: bytes, target_rms: float = 0.12) -> bytes:
    """
    Auto-gain: boosts quiet mics so Whisper gets a consistent volume level.
    Scales int16 PCM so its RMS matches target_rms, capped to avoid clipping.
    No-op on silence (avoids amplifying noise floor).
    """
    audio = np.frombuffer(pcm_data, dtype=np.int16).astype(np.float32) / 32768.0
    rms = float(np.sqrt(np.mean(audio ** 2))) if len(audio) else 0.0
    if rms < 1e-4:
        return pcm_data  # silence — nothing to boost
    peak = float(np.max(np.abs(audio)))
    gain = min(target_rms / rms, 4.0, 0.92 / peak if peak else 1.0)
    boosted = np.clip(audio * gain, -1.0, 1.0)
    return (boosted * 32767).astype(np.int16).tobytes()


def pcm16_to_wav(pcm_data: bytes, sample_rate: int = SAMPLE_RATE) -> bytes:
    """Wrap raw PCM16 bytes after RNNoise cleanup and safe gain normalization.
    (Silence trimming is applied separately by
    callers that record full utterances — see trim_silence — since the
    wake-word path intentionally pads short clips with silence.)"""
    from audio.enhancement import enhance_pcm16
    pcm_data = normalize_audio(enhance_pcm16(pcm_data, sample_rate))
    import struct
    channels = 1
    bits = 16
    byte_rate = sample_rate * channels * bits // 8
    block_align = channels * bits // 8
    data_size = len(pcm_data)
    header = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF", 36 + data_size, b"WAVE",
        b"fmt ", 16, 1, channels, sample_rate,
        byte_rate, block_align, bits,
        b"data", data_size,
    )
    return header + pcm_data
