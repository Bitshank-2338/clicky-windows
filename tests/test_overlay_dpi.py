import time

import numpy as np
import pytest
from PyQt6.QtCore import QPoint, QPointF, QRect, QEvent, Qt
from PyQt6.QtGui import QImage, QPainter
from PyQt6.QtWidgets import QApplication

import ui.overlay as module


@pytest.fixture
def overlay(qt_app, monkeypatch):
    monkeypatch.setattr('screen.privacy.exclude_window', lambda window: None)
    owner = module.CursorOverlay()
    owner._tick_timer.stop()
    yield owner
    owner.close()
    owner.deleteLater()
    qt_app.processEvents()


def render(owner, geometry, scale):
    image = QImage(round(geometry.width() * scale), round(geometry.height() * scale), QImage.Format.Format_RGBA8888)
    image.setDevicePixelRatio(scale)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    owner._paint_frame(painter, geometry)
    painter.end()
    pixels = np.frombuffer(image.bits().asstring(image.sizeInBytes()), np.uint8)
    return pixels.reshape(image.height(), image.bytesPerLine())[:, :image.width() * 4].reshape(image.height(), image.width(), 4)


def blue(pixels):
    return np.all(pixels[:, :, :3] == (0x33, 0x80, 0xFF), axis=2) & (pixels[:, :, 3] == 255)


@pytest.mark.parametrize('physical,origin,geometry,scale', [
    ((300, 250), (0, 0), QRect(0, 0, 1920, 1080), 1.0),
    ((1300, 750), (0, 0), QRect(0, 0, 1920, 1080), 1.0),
    ((307, -830), (7, -1080), QRect(7, -1080, 1536, 864), 1.25),
    ((1307, -330), (7, -1080), QRect(7, -1080, 1536, 864), 1.25),
])
def test_reported_points_render_with_their_own_screen_scale(overlay, physical, origin, geometry, scale):
    x = geometry.x() + (physical[0] - origin[0]) / scale
    y = geometry.y() + (physical[1] - origin[1]) / scale
    overlay._display_pos = QPointF(x + module.OFFSET_X, y + module.OFFSET_Y)
    ys, xs = np.where(blue(render(overlay, geometry, scale)))
    assert len(xs) > 20
    assert abs(origin[0] + xs.mean() - physical[0] - module.OFFSET_X * scale) < 1.6
    assert abs(origin[1] + ys.mean() - physical[1] - module.OFFSET_Y * scale) < 1.6
    other = QRect(7, -1080, 1536, 864) if origin == (0, 0) else QRect(0, 0, 1920, 1080)
    assert not blue(render(overlay, other, 1.25 if origin == (0, 0) else 1)).any()


def test_pointing_and_drawings_render_on_correct_screens(overlay):
    primary, upper = QRect(0, 0, 1920, 1080), QRect(7, -1080, 1536, 864)
    overlay.set_point_hold(True)
    overlay.point_at(300, -600, 'Save')
    overlay._fly_t0 = time.monotonic() - overlay._fly_duration - 1
    overlay._tick()
    assert overlay._display_pos == QPointF(300, -600)
    assert blue(render(overlay, upper, 1.25)).any()
    assert not blue(render(overlay, primary, 1)).any()
    overlay._display_pos = QPointF(10000, 10000)
    overlay._ring = None
    overlay._locked_pos = None
    overlay.add_shape({'kind': 'line', 'pts': [(200, 300), (200, -600)], 'color': 'red'})
    overlay._annotations[0]['start'] = time.monotonic() - 5
    for geometry, scale in [(primary, 1), (upper, 1.25)]:
        pixels = render(overlay, geometry, scale)
        assert ((pixels[:, :, 0] > 150) & (pixels[:, :, 1] < 120) & (pixels[:, :, 3] > 128)).any()
    assert len(overlay._annotations) == 1


def test_windows_are_click_through_and_privacy_reapplies_after_native_id_change(overlay, monkeypatch):
    protected = []
    monkeypatch.setattr('screen.privacy.exclude_window', lambda window: protected.append(window))
    overlay.show()
    window = overlay.primary_window
    assert window in protected
    assert window.windowFlags() & Qt.WindowType.WindowTransparentForInput
    assert window.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
    before = len(protected)
    window.event(QEvent(QEvent.Type.WinIdChange))
    assert len(protected) > before
    errors = []
    overlay.sig_error.connect(errors.append)
    def denied(_window):
        raise OSError('fixture denial')
    monkeypatch.setattr('screen.privacy.exclude_window', denied)
    overlay.show()
    assert not window.isVisible()
    assert any('fixture denial' in error for error in errors)


class Signal:
    def __init__(self):
        self.callbacks = []
    def connect(self, callback):
        self.callbacks.append(callback)
    def disconnect(self, callback):
        self.callbacks.remove(callback)
    def emit(self, value):
        for callback in tuple(self.callbacks):
            callback(value)


class Screen:
    def __init__(self, geometry, scale):
        self.rect, self.scale = geometry, scale
        self.geometryChanged = Signal()
        self.logicalDotsPerInchChanged = Signal()
        self.physicalDotsPerInchChanged = Signal()
    def geometry(self):
        return QRect(self.rect)
    def devicePixelRatio(self):
        return self.scale


class Window:
    def __init__(self, owner, screen):
        self.closed = self.deleted = self.visible = False
        self.bind_screen(screen)
    def bind_screen(self, screen):
        self.screen = screen
        self.rect = screen.geometry().adjusted(0, 0, 0, -2)
    def protect_capture(self):
        return True
    def show(self):
        self.visible = True
    def hide(self):
        self.visible = False
    def close(self):
        self.closed = True
    def deleteLater(self):
        self.deleted = True
    def update(self):
        pass


def test_screen_hotplug_scale_changes_follow_gaps_and_cleanup(qt_app, monkeypatch):
    primary = Screen(QRect(0, 0, 1920, 1080), 1)
    upper = Screen(QRect(7, -1080, 1536, 864), 1.25)
    screens = [primary, upper]
    monkeypatch.setattr(module, '_ScreenOverlay', Window)
    monkeypatch.setattr(QApplication, 'screens', lambda: list(screens))
    monkeypatch.setattr(QApplication, 'primaryScreen', lambda: primary)
    cursor = [QPoint(300, 250)]
    monkeypatch.setattr(module.QCursor, 'pos', lambda: cursor[0])
    monkeypatch.setattr(QApplication, 'screenAt', lambda point: next((s for s in screens if s.rect.contains(point)), None))
    owner = module.CursorOverlay()
    try:
        owner._tick_timer.stop()
        owner.show()
        assert len(owner.windows) == 2
        assert owner.primary_window is owner._windows[primary]
        assert owner._windows[upper].rect == QRect(7, -1080, 1536, 862)
        owner._tick()
        cursor[0] = QPoint(247, -880)
        owner._tick()
        assert owner._display_pos == QPointF(282, -855)
        assert owner._vel == QPointF(0, 0)
        cursor[0] = QPoint(500, -218)
        for _ in range(120):
            owner._tick()
        assert upper.rect.contains(owner._display_pos.toPoint())
        assert owner._display_pos.y() < cursor[0].y()
        owner.point_at(300, -600)
        owner.add_shape({'kind': 'line', 'pts': [(100, -600), (300, -600)]})
        upper.rect = QRect(7, -1080, 1280, 720)
        upper.scale = 1.5
        upper.logicalDotsPerInchChanged.emit(144)
        assert owner._windows[upper].rect == QRect(7, -1080, 1280, 718)
        assert owner._locked_pos is None and not owner._annotations
        detached = owner._windows[upper]
        screens.remove(upper)
        owner._screen_removed(upper)
        assert detached.closed and detached.deleted
        assert not upper.geometryChanged.callbacks
        screens.append(upper)
        owner._sync_screens()
        assert owner._windows[upper] is not detached
        windows = owner.windows
        owner.close()
        assert all(window.closed and window.deleted for window in windows)
        assert not owner.windows
        assert not owner._tick_timer.isActive()
    finally:
        owner.close()
        owner.deleteLater()
