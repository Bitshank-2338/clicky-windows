def test_recording_loop_uses_primary_when_mss_enumerates_secondary_first(monkeypatch):
    import numpy as np
    from types import SimpleNamespace

    import screen.privacy
    import storage
    import tutor_features.lesson_recorder as module

    secondary = {
        "left": 1920, "top": 0, "width": 2, "height": 2,
        "is_primary": False,
    }
    primary = {
        "left": 0, "top": 0, "width": 2, "height": 2,
        "is_primary": True,
    }

    class FakeCapture:
        monitors = [
            {"left": 0, "top": 0, "width": 1922, "height": 2},
            secondary,  # EnumDisplayMonitors returned the secondary first.
            primary,
        ]

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def grab(self, monitor):
            assert monitor is primary
            # BGRA bytes become RGB (11, 22, 33) through Pillow's BGRX decoder.
            return SimpleNamespace(size=(2, 2), bgra=bytes([33, 22, 11, 255]) * 4)

    class FakeWriter:
        def __init__(self, recorder):
            self.recorder = recorder
            self.frames = []

        def append_data(self, frame):
            self.frames.append(frame.copy())
            self.recorder._stop_evt.set()

    monkeypatch.setattr(module.mss, "mss", FakeCapture)
    monkeypatch.setattr(storage, "setting", lambda *_args: False)
    monkeypatch.setattr(screen.privacy, "redact", lambda image, *_args: image)

    recorder = module.LessonRecorder()
    writer = FakeWriter(recorder)
    recorder._writer = writer
    recorder._stop_evt.clear()
    recorder._loop()

    assert len(writer.frames) == 1
    frame = writer.frames[0]
    assert frame.shape == (2, 2, 3)
    assert np.all(frame == np.array([11, 22, 33], dtype=np.uint8))


def test_primary_monitor_falls_back_to_origin_then_legacy_first():
    from tutor_features.lesson_recorder import LessonRecorder

    origin = {"left": 0, "top": 0, "width": 10, "height": 10}
    other = {"left": -10, "top": 0, "width": 10, "height": 10}
    assert LessonRecorder._primary_monitor([{}, other, origin]) is origin

    first = {"left": -20, "top": 10, "width": 10, "height": 10}
    second = {"left": 30, "top": 10, "width": 10, "height": 10}
    assert LessonRecorder._primary_monitor([{}, first, second]) is first


def test_primary_monitor_fails_clearly_when_no_physical_monitor_exists():
    import pytest

    from tutor_features.lesson_recorder import LessonRecorder

    with pytest.raises(RuntimeError, match="No physical monitor"):
        LessonRecorder._primary_monitor([{}])
