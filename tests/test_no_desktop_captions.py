import asyncio
import queue
from types import SimpleNamespace
from unittest.mock import Mock


def test_streaming_transcription_finishes_without_any_caption_callback():
    from companion_manager import CompanionManager
    audio = queue.Queue()
    audio.put(b'fixture audio')
    audio.put(None)
    received = []
    class STT:
        async def transcribe_stream(self, chunks, on_partial=None):
            assert on_partial is None
            async for chunk in chunks:
                received.append(chunk)
            return 'Final transcript'
    manager = SimpleNamespace(_get_stt=lambda: STT())
    assert asyncio.run(CompanionManager._live_transcription(manager, audio)) == 'Final transcript'
    assert received == [b'fixture audio']


def test_old_caption_setting_does_not_restore_desktop_caption_control(qt_app, monkeypatch):
    from PyQt6.QtWidgets import QCheckBox
    from storage import set_setting
    from ui.settings_window import SettingsWindow
    monkeypatch.setattr(SettingsWindow, 'refresh_microphones', lambda _: None)
    set_setting('captions', True)
    window = SettingsWindow(Mock())
    try:
        assert all('caption' not in box.text().lower() for box in window.findChildren(QCheckBox))
    finally:
        window.close()
        window.deleteLater()
