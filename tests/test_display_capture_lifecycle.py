import asyncio
import threading
from types import SimpleNamespace
from unittest.mock import Mock

from PyQt6.QtCore import QObject, QRect, pyqtSignal


class Screen(QObject):
    geometryChanged = pyqtSignal(object)
    logicalDotsPerInchChanged = pyqtSignal(float)
    physicalDotsPerInchChanged = pyqtSignal(float)

    def __init__(self, name, x, scale):
        super().__init__()
        self._name, self.x, self.scale = name, x, scale

    def name(self): return self._name
    def geometry(self): return QRect(self.x, 0, 1920, 1080)
    def devicePixelRatio(self): return self.scale


class Application(QObject):
    screenAdded = pyqtSignal(object)
    screenRemoved = pyqtSignal(object)
    primaryScreenChanged = pyqtSignal(object)

    def __init__(self, screens):
        super().__init__()
        self.displays = screens

    def screens(self): return list(self.displays)


def test_capture_refreshes_added_screen_dpi_and_detaches_removed_screen(monkeypatch):
    import screen.capture as capture
    monkeypatch.setattr(capture, '_display_layout', [])
    first = Screen('first', 0, 1.0)
    app = Application([first])
    watcher = capture.DisplayWatcher(app)
    changed = Mock()
    watcher.changed.connect(changed)
    added = Screen('added', 1920, 1.25)
    app.displays.append(added)
    app.screenAdded.emit(added)
    assert capture._display_geometry({'left': 1920, 'top': 0})[2] == 1.25
    added.scale = 1.5
    added.physicalDotsPerInchChanged.emit(144)
    assert capture._display_geometry({'left': 1920, 'top': 0})[2] == 1.5
    added.scale = 1.75
    added.logicalDotsPerInchChanged.emit(168)
    assert capture._display_geometry({'left': 1920, 'top': 0})[2] == 1.75
    app.displays.remove(added)
    app.screenRemoved.emit(added)
    assert len(capture._display_layout) == 1
    previous_calls = changed.call_count
    added.geometryChanged.emit(None)
    assert changed.call_count == previous_calls
    app.displays.append(added)
    app.screenAdded.emit(added)
    previous_calls = changed.call_count
    added.geometryChanged.emit(None)
    assert changed.call_count == previous_calls + 1


def test_display_change_stops_old_capture_before_async_flush_and_flushes_once():
    from companion_manager import CompanionManager
    pending = []
    manager = SimpleNamespace(
        _pending_drive=object(), _ui_observation=object(),
        _drive=SimpleNamespace(stop=Mock()), is_recording=True,
        _recorder=SimpleNamespace(_stop_evt=threading.Event()),
        stop_recording=Mock(return_value='saved'), sig_notice=Mock(),
        _submit=pending.append,
    )
    CompanionManager.display_configuration_changed(manager)
    CompanionManager.display_configuration_changed(manager)
    assert manager._recorder._stop_evt.is_set()
    assert manager._pending_drive is None and manager._ui_observation is None
    assert len(pending) == 1
    manager.stop_recording.assert_not_called()
    asyncio.run(pending[0])
    manager.stop_recording.assert_called_once()
    assert not manager._display_recording_stop
    assert 'saved' in manager.sig_notice.emit.call_args.args[0]
