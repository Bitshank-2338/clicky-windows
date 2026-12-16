"""
Always-on ambient audio listener.
Handles:
  - Continuous mic stream (single sounddevice input)
  - Energy-based VAD to detect speech segments
  - Wake-word detection via faster-whisper tiny model (triggers on "clicky" / "hey clicky")
  - Push-to-talk buffering when hotkey is held
  - Streams RMS level to UI (cursor waveform + panel)
"""

import threading
import time
from enum import Enum, auto
from typing import Callable, Optional

import numpy as np
import sounddevice as sd

from audio.capture import pcm16_to_wav, SAMPLE_RATE


class Mode(Enum):
    STANDBY       = auto()   # wake-word scanning
    RECORDING     = auto()   # actively buffering user utterance


# ── Tuning knobs ──────────────────────────────────────────────────────────────
BLOCK_MS           = 30              # mic callback granularity
FRAMES_PER_BLOCK   = int(SAMPLE_RATE * BLOCK_MS / 1000)
ENERGY_THRESHOLD   = 0.006           # lower = catches quieter speech
MIN_SPEECH_BLOCKS  = 3               # ~90ms of speech to start a segment
SILENCE_BLOCKS_END = 20              # ~600ms of silence ends a segment
MAX_SEGMENT_BLOCKS = 120             # ~3.6s max wake-word segment
PRE_ROLL_BLOCKS    = 18              # ~540ms of pre-roll for the wake word

# Wake phrases — whisper tiny often mis-transcribes "clicky" so we cover variants
WAKE_WORDS = (
    "clicky", "click e", "click he", "click me", "clickie", "clicki",
    "cliki", "klicki", "klicky", "kilicky", "clickey", "clickity",
    "hey clicky", "hi clicky", "hey click", "ok clicky", "yo clicky",
    "hey clicki", "hey klicki", "hey clickie",
)


class AmbientListener:
    """
    Single sounddevice input stream with three outputs:
      1. level callback (always): drives cursor/panel waveform
      2. wake-word callback (standby): transcribes VAD segments with tiny whisper
      3. recording buffer (recording): full PCM buffer returned on stop_recording()
    """

    def __init__(
        self,
        on_level: Callable[[float], None],
        on_wake: Callable[[bytes], None],
        device: Optional[int] = None,
        ambient: bool = True,
        identity=None,
    ):
        self._on_level = on_level
        self._on_wake = on_wake
        self._device = device       # None = system default input device
        self._identity = identity
        self.device_name = ''
        self.last_warning = ''
        # ambient=False → the mic stays closed until start_recording(). No
        # wake-word scanning, no continuous Whisper passes, and no microphone
        # indicator in the system tray while Clicky is idle.
        self._ambient = ambient

        self._mode: Mode = Mode.STANDBY
        self._stream: Optional[sd.InputStream] = None
        self._running = False

        # Rolling pre-roll ring buffer (small)
        self._preroll: list[np.ndarray] = []
        # Current speech segment buffer (for wake-word transcription)
        self._seg_buffer: list[np.ndarray] = []
        self._seg_speech_blocks = 0
        self._seg_silence_blocks = 0
        self._in_segment = False

        # Recording buffer (hotkey push-to-talk OR post-wake capture)
        self._rec_buffer: list[bytes] = []
        self.on_recorded_pcm = None

        # Lazy tiny whisper for wake word
        self._wake_model = None
        self._wake_lock = threading.Lock()
        self._wake_inflight = False

        # Enable/disable toggle
        self._wake_word_enabled = True

    # ── Public API ────────────────────────────────────────────────────────────

    def start(self):
        """Begin listening. In hotkey mode this arms the listener without
        actually opening the microphone — that happens in start_recording()."""
        if self._running:
            return
        self._running = True
        if self._ambient:
            try:
                self._open_stream()
            except Exception:
                self._running = False
                raise

    def _open_stream(self):
        if self._stream is not None:
            try:
                if self._stream.active:
                    return
            except Exception:
                pass
            self._close_stream()
        from audio.devices import open_input_stream
        self._stream, info, self.last_warning = open_input_stream(self._callback, self._device, self._identity)
        self.device_name = info['name'] + ' (' + info['host_name'] + ')'

    def stop(self):
        self._running = False
        self._close_stream()

    def _close_stream(self):
        if self._stream:
            try:
                self._stream.stop()
            except Exception:
                pass
            try:
                self._stream.close()
            except Exception:
                pass
            self._stream = None

    def start_recording(self, initial_pcm: bytes = b"") -> None:
        """Switch to RECORDING mode; all audio buffered for STT.

        Opens the microphone first when running in hotkey mode. Raises if the
        device can't be opened so the caller can surface a real error rather
        than silently recording nothing.
        """
        self._rec_buffer = []
        if initial_pcm:
            self._rec_buffer.append(initial_pcm)
            if self.on_recorded_pcm:
                self.on_recorded_pcm(initial_pcm)
        self._mode = Mode.RECORDING
        if not self._running:
            self._running = True
        try:
            self._open_stream()
        except Exception:
            self._mode = Mode.STANDBY
            self._running = False
            raise

    def stop_recording(self) -> bytes:
        """Return buffered PCM16 bytes and resume standby."""
        stream = self._stream
        if stream:
            from audio.devices import flush_input_stream
            try:
                flush_input_stream(stream)
            except Exception:
                self._mode = Mode.STANDBY
                self._rec_buffer = []
                self._reset_segment()
                self._close_stream()
                self._running = False
                raise
        pcm = b"".join(self._rec_buffer)
        self._rec_buffer = []
        self._mode = Mode.STANDBY
        self._reset_segment()
        # Hotkey mode: release the device so the mic indicator goes away and
        # nothing is being captured between questions.
        if not self._ambient:
            self._close_stream()
        elif stream:
            try:
                stream.start()
            except Exception:
                self._close_stream()
                self._running = False
                self.last_warning = 'The microphone could not resume listening after recording. Check the selected input device.'
        return pcm

    def set_wake_word_enabled(self, enabled: bool):
        self._wake_word_enabled = enabled

    def set_ambient(self, ambient: bool) -> None:
        """Switch between always-listening and hotkey-only at runtime."""
        if ambient == self._ambient:
            return
        previous = self._ambient
        self._ambient = ambient
        if not self._running:
            return
        if ambient:
            try:
                self._open_stream()
            except Exception:
                self._ambient = previous
                raise
        elif self._mode != Mode.RECORDING:
            self._close_stream()

    @property
    def ambient(self) -> bool:
        return self._ambient

    @property
    def wake_word_enabled(self) -> bool:
        return self._wake_word_enabled

    # ── Audio callback ────────────────────────────────────────────────────────

    def _callback(self, indata: np.ndarray, frames: int, time_info, status):
        if not self._running:
            return

        pcm_int16 = indata[:, 0] if indata.ndim == 2 else indata
        pcm_float = pcm_int16.astype(np.float32) / 32768.0
        rms = float(np.sqrt(np.mean(pcm_float ** 2)))
        self._on_level(rms)

        if self._mode == Mode.RECORDING:
            data = pcm_int16.tobytes()
            self._rec_buffer.append(data)
            sink = self.on_recorded_pcm
            if sink:
                sink(data)
            return

        # Standby: VAD-based segment capture for wake-word
        if not self._wake_word_enabled:
            return

        # Maintain tiny pre-roll
        self._preroll.append(pcm_int16.copy())
        if len(self._preroll) > PRE_ROLL_BLOCKS:
            self._preroll.pop(0)

        is_speech = rms > ENERGY_THRESHOLD

        if not self._in_segment:
            if is_speech:
                self._seg_speech_blocks += 1
                self._seg_buffer.append(pcm_int16.copy())
                if self._seg_speech_blocks >= MIN_SPEECH_BLOCKS:
                    self._in_segment = True
                    # Prepend pre-roll so we catch the start of the word
                    self._seg_buffer = list(self._preroll) + self._seg_buffer
            else:
                self._seg_speech_blocks = max(0, self._seg_speech_blocks - 1)
                if not self._seg_speech_blocks:
                    self._seg_buffer = []
            return

        # In-segment
        self._seg_buffer.append(pcm_int16.copy())
        if is_speech:
            self._seg_silence_blocks = 0
        else:
            self._seg_silence_blocks += 1

        end = (
            self._seg_silence_blocks >= SILENCE_BLOCKS_END
            or len(self._seg_buffer) >= MAX_SEGMENT_BLOCKS
        )
        if end:
            seg = np.concatenate(self._seg_buffer).astype(np.int16).tobytes()
            self._reset_segment()
            self._dispatch_wake_check(seg)

    def _reset_segment(self):
        self._seg_buffer = []
        self._seg_speech_blocks = 0
        self._seg_silence_blocks = 0
        self._in_segment = False

    # ── Wake-word transcription (off the audio thread) ────────────────────────

    def _dispatch_wake_check(self, pcm: bytes):
        if self._wake_inflight:
            return
        self._wake_inflight = True
        t = threading.Thread(target=self._check_wake, args=(pcm,), daemon=True)
        t.start()

    def _check_wake(self, pcm: bytes):
        try:
            text = self._transcribe_tiny(pcm).lower().strip()
            if not text:
                return
            if any(w in text for w in WAKE_WORDS):
                self._on_wake(pcm)
        except Exception:
            pass
        finally:
            self._wake_inflight = False

    def _transcribe_tiny(self, pcm: bytes) -> str:
        """Pad PCM with silence (whisper accuracy degrades on ultra-short clips)."""
        from audio.stt.faster_whisper_stt import wav_to_whisper_input
        model = self._get_model()
        pad = bytes(int(SAMPLE_RATE * 0.4) * 2)    # 400ms silence each side
        padded = pad + pcm + pad
        wav = pcm16_to_wav(padded)
        segments, _ = model.transcribe(
            wav_to_whisper_input(wav),
            beam_size=5,
            language="en",
            condition_on_previous_text=False,
            no_speech_threshold=0.45,
            temperature=0.0,
            initial_prompt="Clicky is a helpful AI assistant.",
        )
        return " ".join(s.text for s in segments)

    def _get_model(self):
        with self._wake_lock:
            if self._wake_model is None:
                from faster_whisper import WhisperModel
                self._wake_model = WhisperModel(
                    "tiny.en", device="cpu", compute_type="int8"
                )
            return self._wake_model
