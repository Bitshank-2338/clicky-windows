"""
Shared audio playback helper — decodes MP3 bytes via PyAV and plays them
through sounddevice with **mid-stream cancellation** so Esc / Stop kills
TTS instantly instead of waiting for the buffer to drain.

The cancel mechanism is a module-level threading.Event the manager flips
via stop_audio(). All in-flight playback loops poll it between chunks.
"""

import asyncio
import io
import threading
from typing import Optional

import numpy as np
import sounddevice as sd
import av


# Single global flag — flipping this stops every active playback in this process
_stop_event = threading.Event()
_playback_lock = threading.Lock()
_current_stop_event = None
_pcm_observer = None


def observe_pcm(callback):
    global _pcm_observer
    _pcm_observer = callback


def stop_audio() -> None:
    """Cancel any in-progress playback immediately. Safe to call from any thread."""
    with _playback_lock:
        _stop_event.set()
        if _current_stop_event is not None:
            _current_stop_event.set()
        try:
            sd.stop()
        except Exception:
            pass


def _arm_audio() -> threading.Event:
    """Create a cancellation flag that belongs only to this playback."""
    global _current_stop_event
    event = threading.Event()
    with _playback_lock:
        _stop_event.clear()
        if _current_stop_event is not None:
            _current_stop_event.set()
        _current_stop_event = event
    return event


def decode_mp3_to_pcm(mp3_bytes: bytes) -> tuple[np.ndarray, int]:
    """Decode MP3 (or any container PyAV supports) to float32 mono PCM."""
    container = av.open(io.BytesIO(mp3_bytes))
    stream = container.streams.audio[0]
    sample_rate = stream.rate

    chunks = []
    resampler = av.audio.resampler.AudioResampler(
        format="flt", layout="mono", rate=sample_rate
    )

    for frame in container.decode(stream):
        resampled = resampler.resample(frame)
        for rf in resampled:
            arr = rf.to_ndarray().flatten()
            chunks.append(arr)

    container.close()

    if not chunks:
        return np.zeros(0, dtype=np.float32), sample_rate

    pcm = np.concatenate(chunks).astype(np.float32)
    return pcm, sample_rate


def _blocking_play_chunked(pcm: np.ndarray, sr: int, stop_event=None) -> None:
    """Play PCM through an OutputStream, polling its stop event between blocks
    so cancellation takes effect within ~50 ms instead of 'when the buffer
    runs out'."""
    if pcm.size == 0:
        return
    stop_event = stop_event or _stop_event

    def cancelled():
        return stop_event.is_set() or _stop_event.is_set()

    block = max(1, int(sr * 0.05))    # 50 ms blocks
    pcm = pcm.reshape(-1, 1) if pcm.ndim == 1 else pcm

    try:
        with sd.OutputStream(samplerate=sr, channels=1, dtype="float32") as stream:
            i = 0
            while i < len(pcm):
                if cancelled():
                    return
                end = min(i + block, len(pcm))
                if _pcm_observer:
                    try:
                        _pcm_observer(pcm[i:end].flatten(), sr)
                    except Exception:
                        import logging
                        logging.getLogger('clicky.recording').exception('could not record narration audio')
                stream.write(pcm[i:end])
                i = end
    except Exception:
        if cancelled():
            return
        # Fallback: play everything in one shot. Less responsive to stop, but
        # supports devices that reject the chunked output stream.
        try:
            with _playback_lock:
                if cancelled():
                    return
                sd.play(pcm.flatten(), samplerate=sr)
                stream = sd.get_stream()
            # Poll the stop event during wait
            while stream.active:
                if cancelled():
                    stream.abort()
                    return
                sd.sleep(50)
        except Exception:
            if cancelled():
                return
            raise


async def play_mp3_async(mp3_bytes: bytes) -> None:
    """Decode and play MP3 audio asynchronously. Cancellable via stop_audio()."""
    if not mp3_bytes:
        return

    stop_event = _arm_audio()

    loop = asyncio.get_running_loop()
    pcm, sr = await loop.run_in_executor(None, decode_mp3_to_pcm, mp3_bytes)
    if pcm.size == 0:
        return

    if stop_event.is_set() or _stop_event.is_set():
        return  # cancelled while we were decoding

    await loop.run_in_executor(None, _blocking_play_chunked, pcm, sr, stop_event)
