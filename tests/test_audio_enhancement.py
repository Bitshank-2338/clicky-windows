import asyncio
import builtins
import types

import numpy as np
import pytest


@pytest.fixture(autouse=True)
def explicitly_enable_cleanup_for_engine_tests():
    from storage import set_setting
    set_setting('speech_cleanup', True)


def test_installer_ignores_legacy_cleanup_setting(monkeypatch):
    import audio.enhancement as module
    monkeypatch.setattr(module, "CLEANUP_AVAILABLE", False)
    samples = b"\x01\x02" * 1600
    assert module.enhance_pcm16(samples) == samples


def test_default_cleanup_preserves_original_samples_without_loading_rnnoise(monkeypatch):
    import audio.enhancement as module
    monkeypatch.setattr(module, 'setting', lambda name, default: default)
    monkeypatch.setitem(__import__('sys').modules, 'pyrnnoise', types.SimpleNamespace(
        RNNoise=lambda **kwargs: (_ for _ in ()).throw(AssertionError('default loaded RNNoise'))))
    source = pcm(speech_like(seconds=0.2))
    assert module.enhance_pcm16(source) == source
    stream = module.RNNoiseStream()
    assert stream.process(source[:400]) + stream.process(source[400:], final=True) == source


def speech_like(rate=16000, seconds=1.6, amplitude=0.025):
    """Deterministic vowel/formant-like harmonics with a quiet consonant burst."""
    t = np.arange(round(rate * seconds), dtype=np.float32) / rate
    env = np.clip(np.minimum(t / 0.12, (seconds - t) / 0.18), 0, 1)
    voice = sum(np.sin(2 * np.pi * f * t) / (i + 1)
                for i, f in enumerate((130, 260, 390, 520, 780, 1040, 1560, 2080)))
    voice = amplitude * env * voice / 2.5
    # A low-energy /s/-like interval ensures quiet high-frequency speech is present.
    start, end = min(int(rate * 0.72), len(voice)), min(int(rate * 0.82), len(voice))
    rng = np.random.default_rng(42)
    voice[start:end] += rng.normal(0, amplitude * 0.12, end - start).astype(np.float32)
    return np.clip(voice, -0.95, 0.95)


def pcm(audio):
    return (np.clip(audio, -1, 1) * 32767).astype(np.int16).tobytes()


def real_engine():
    return pytest.importorskip("pyrnnoise", reason="Install the declared pyrnnoise audio dependency")


@pytest.mark.parametrize("rate", [8000, 16000, 32000, 48000])
def test_rnnoise_preserves_duration_and_valid_pcm_at_supported_rates(rate):
    real_engine()
    from audio.enhancement import enhance_pcm16
    source = pcm(speech_like(rate, amplitude=0.06))
    result = enhance_pcm16(source, rate)
    decoded = np.frombuffer(result, dtype=np.int16)
    assert len(decoded) == len(source) // 2
    assert decoded.dtype == np.int16
    assert np.max(np.abs(decoded.astype(np.int32))) <= 32768
    assert np.any(decoded)


def test_rnnoise_attenuates_noise_and_keeps_quiet_speech_audible():
    real_engine()
    from audio.enhancement import enhance_pcm16
    rate = 16000
    rng = np.random.default_rng(7)
    background = rng.normal(0, 0.012, rate).astype(np.float32)
    voice = speech_like(rate, seconds=1.0, amplitude=0.015)
    mixed = np.concatenate((background, voice + rng.normal(0, 0.004, rate).astype(np.float32)))
    cleaned = np.frombuffer(enhance_pcm16(pcm(mixed), rate), dtype=np.int16).astype(np.float32) / 32768
    noise_before = np.sqrt(np.mean(mixed[:rate] ** 2))
    noise_after = np.sqrt(np.mean(cleaned[:rate] ** 2))
    speech_before = np.sqrt(np.mean(voice ** 2))
    speech_after = np.sqrt(np.mean(cleaned[rate:] ** 2))
    assert noise_after < noise_before * 0.9
    assert speech_after > speech_before * 0.25


def test_silence_and_empty_pcm_bypass_engine_and_malformed_pcm_is_rejected():
    from audio.enhancement import enhance_pcm16
    assert enhance_pcm16(b"") == b""
    assert enhance_pcm16(bytes(3200)) == bytes(3200)
    with pytest.raises(ValueError, match="16-bit"):
        enhance_pcm16(b"\x01")


def test_disabled_cleanup_is_byte_exact_for_batch_and_stream(monkeypatch):
    import audio.enhancement as module
    monkeypatch.setattr(module, "setting", lambda name, default: False)
    monkeypatch.setitem(__import__("sys").modules, "pyrnnoise", types.SimpleNamespace(
        RNNoise=lambda **kwargs: (_ for _ in ()).throw(AssertionError("disabled cleanup loaded RNNoise"))))
    from audio.enhancement import RNNoiseStream, enhance_pcm16
    source = pcm(speech_like(seconds=0.2))
    assert enhance_pcm16(source) == source
    stream = RNNoiseStream()
    assert stream.process(source[:400]) == source[:400]
    assert stream.process(source[400:], final=True) == source[400:]


def test_trim_keeps_quiet_consonants_and_utterance_ends():
    from audio.capture import trim_silence
    rate = 16000
    phrase = speech_like(rate, seconds=0.7, amplitude=0.0015)
    phrase[:int(rate * 0.06)] += 0.0008  # weak initial consonant
    phrase[-int(rate * 0.06):] += 0.0008  # weak final consonant
    clip = np.concatenate((np.zeros(int(rate * 0.5)), phrase, np.zeros(int(rate * 0.6))))
    trimmed = np.frombuffer(trim_silence(pcm(clip)), dtype=np.int16)
    assert len(trimmed) >= int(rate * 0.7 * 2 * 0.85)
    assert len(trimmed) < len(clip)


@pytest.mark.parametrize("rates", [(44100, 16000), (48000, 16000), (16000, 48000)])
def test_bandlimited_resampling_has_expected_length_and_pcm(rates):
    from audio.capture import resample_pcm
    source_rate, target_rate = rates
    source = pcm(np.sin(2 * np.pi * 440 * np.arange(source_rate // 2) / source_rate) * 0.2)
    result = resample_pcm(source, source_rate, target_rate)
    decoded = np.frombuffer(result, dtype=np.int16)
    assert len(decoded) == round(source_rate // 2 * target_rate / source_rate)
    assert np.max(np.abs(decoded.astype(np.int32))) <= 32768


def test_continuous_resampling_keeps_irregular_chunks_and_rejects_aliases():
    import soxr
    source_rate, target_rate = 44100, 16000
    source = np.sin(2 * np.pi * 12000 * np.arange(source_rate) / source_rate).astype(np.float32)
    stream = soxr.ResampleStream(source_rate, target_rate, 1, dtype="float32", quality="HQ", vr=True)
    chunks, offset = [], 0
    for size in (137, 1111, 4000, 12345, 40000):
        chunk = source[offset:offset + size]
        offset += len(chunk)
        chunks.append(stream.resample_chunk(chunk))
    chunks.append(stream.resample_chunk(source[offset:], last=True))
    result = np.concatenate(chunks)
    assert len(result) == target_rate
    assert np.sqrt(np.mean(result ** 2)) < 0.002


def test_streaming_chunks_flush_tail_and_keep_pcm_duration(monkeypatch):
    from audio.enhancement import RNNoiseStream

    class FakeRNNoise:
        def __init__(self, sample_rate):
            assert sample_rate == 16000
            self.seen = []
        def denoise_chunk(self, samples, partial=False):
            self.seen.append((samples.copy(), partial))
            yield np.zeros(1), samples.copy()

    monkeypatch.setitem(__import__("sys").modules, "pyrnnoise", types.SimpleNamespace(RNNoise=FakeRNNoise))
    stream = RNNoiseStream()
    source = np.arange(401, dtype=np.int16).tobytes()
    out = stream.process(source[:322]) + stream.process(source[322:]) + stream.process(b"", final=True)
    assert len(out) == len(source)
    assert np.array_equal(np.frombuffer(out, dtype=np.int16), np.frombuffer(source, dtype=np.int16))
    assert stream._engine.seen[-1][1] is True


def test_native_rnnoise_stream_flushes_irregular_chunks_without_losing_samples():
    real_engine()
    from audio.enhancement import RNNoiseStream
    rate = 16000
    source = pcm(speech_like(rate, seconds=1.2, amplitude=0.06))
    stream = RNNoiseStream(rate)
    out = []
    offset = 0
    for samples in (137, 487, 1211, 59, 3001, 17, 8000, 5100):
        chunk = source[offset:offset + samples * 2]
        offset += len(chunk)
        out.append(stream.process(chunk))
    out.append(stream.process(source[offset:], final=True))
    cleaned = b"".join(out)
    assert len(cleaned) == len(source)
    assert np.any(np.frombuffer(cleaned, dtype=np.int16))


def test_missing_native_engine_has_actionable_error(monkeypatch):
    from audio.enhancement import AudioEnhancementError, RNNoiseStream
    original = builtins.__import__
    def missing(name, *args, **kwargs):
        if name == "pyrnnoise":
            raise ImportError("native DLL unavailable")
        return original(name, *args, **kwargs)
    monkeypatch.setattr(builtins, "__import__", missing)
    with pytest.raises(AudioEnhancementError, match="Reinstall Clicky's audio dependencies"):
        RNNoiseStream()


def test_deepgram_live_stream_cleans_before_sending_non_silent_chunks(monkeypatch):
    import audio.stt.deepgram_stt as module
    sent = []
    class FakeEnhancer:
        def __init__(self, sample_rate):
            assert sample_rate == 16000
        def process(self, chunk, final=False):
            return b"clean" if chunk and not final else (b"tail" if final else b"")
    class Socket:
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass
        async def send_bytes(self, data): sent.append(data)
        async def send_json(self, value): pass
        def __aiter__(self): return self
        async def __anext__(self): raise StopAsyncIteration
    class Session:
        def __init__(self, **kwargs): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass
        def ws_connect(self, *args, **kwargs): return Socket()
    monkeypatch.setattr(module.aiohttp, "ClientSession", Session)
    monkeypatch.setattr(module.cfg, "deepgram_api_key", "test-key")
    monkeypatch.setitem(__import__("sys").modules, "audio.enhancement", types.SimpleNamespace(RNNoiseStream=FakeEnhancer))
    async def chunks():
        yield b"\x01\x00"
    asyncio.run(module.DeepgramSTT().transcribe_stream(chunks()))
    assert sent == [b"clean", b"tail"]


def test_deepgram_slow_cleanup_does_not_block_loop_or_cancellation(monkeypatch):
    import threading
    import audio.stt.deepgram_stt as module
    started, release = threading.Event(), threading.Event()
    class SlowEnhancer:
        def __init__(self, sample_rate): pass
        def process(self, chunk, final=False):
            started.set()
            release.wait()
            return b"clean" if chunk else b""
    class Socket:
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass
        async def send_bytes(self, data): pass
        async def send_json(self, value): pass
        def __aiter__(self): return self
        async def __anext__(self): raise StopAsyncIteration
    class Session:
        def __init__(self, **kwargs): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass
        def ws_connect(self, *args, **kwargs): return Socket()
    monkeypatch.setattr(module.aiohttp, "ClientSession", Session)
    monkeypatch.setattr(module.cfg, "deepgram_api_key", "test-key")
    monkeypatch.setitem(__import__("sys").modules, "audio.enhancement", types.SimpleNamespace(RNNoiseStream=SlowEnhancer))
    async def chunks():
        yield b"\x01\x00"
    async def scenario():
        task = asyncio.create_task(module.DeepgramSTT().transcribe_stream(chunks()))
        assert await asyncio.to_thread(started.wait, 2)
        tick = asyncio.Event()
        asyncio.get_running_loop().call_soon(tick.set)
        await tick.wait()
        assert not task.done()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        release.set()
    try:
        asyncio.run(scenario())
    finally:
        release.set()
