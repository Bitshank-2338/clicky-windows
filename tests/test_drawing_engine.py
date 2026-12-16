import copy
import time

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QImage, QPainter

from drawing import example_scene, expression, validate_scene, wireframe


@pytest.mark.parametrize("mutate", [
    lambda scene: scene["objects"][0].update(x=float("nan")),
    lambda scene: scene["objects"][0].update(command="run"),
    lambda scene: scene["objects"][0].update(text="  "),
    lambda scene: scene["objects"].__setitem__(0, {"kind": "rect", "x": 1, "y": 2, "w": 0, "h": 30}),
    lambda scene: scene["objects"].__setitem__(0, {"kind": "chart", "x": 1, "y": 2, "w": 100, "h": 100, "values": [1, float("inf")]}),
    lambda scene: scene["objects"].__setitem__(0, {"kind": "graph", "x": 1, "y": 2, "w": 100, "h": 100, "expression": "__import__('os')"}),
])
def test_scene_validation_rejects_malformed_items(mutate):
    scene = copy.deepcopy(example_scene())
    mutate(scene)
    with pytest.raises(ValueError):
        validate_scene(scene)


def test_graph_validation_allows_partial_real_domain_but_rejects_unknown_syntax():
    scene = {"version": 1, "title": "Log", "objects": [
        {"kind": "graph", "x": 0, "y": 0, "w": 100, "h": 100, "expression": "log(x)"}
    ]}
    assert validate_scene(scene)["objects"][0]["expression"] == "log(x)"
    with pytest.raises(ValueError):
        validate_scene({**scene, "objects": [{**scene["objects"][0], "expression": "x.__class__"}]})
    with pytest.raises(ValueError):
        expression("x" * 121, 1)


def test_wireframe_rejects_invalid_inputs():
    with pytest.raises(ValueError):
        wireframe("pyramid", 0, 0)
    with pytest.raises(ValueError):
        wireframe("cube", float("nan"), 0)


def test_scene_image_covers_primitives_and_clips_to_canvas(qt_app):
    from ui.drawing_board import SketchCanvas

    scene = {"version": 1, "title": "Render", "objects": [
        {"kind": "text", "x": 40, "y": 70, "text": "Explain this"},
        {"kind": "line", "x": 40, "y": 140, "x2": 250, "y2": 140, "color": "red"},
        {"kind": "rect", "x": 300, "y": 60, "w": 180, "h": 150},
        {"kind": "circle", "x": 580, "y": 130, "r": 70},
        {"kind": "chart", "x": 40, "y": 250, "w": 280, "h": 160, "values": [-2, 3, 5]},
        {"kind": "graph", "x": 360, "y": 250, "w": 280, "h": 160, "expression": "sin(x)"},
        {"kind": "cube", "x": 760, "y": 250, "r": 100},
        {"kind": "sphere", "x": 760, "y": 560, "r": 100},
        {"kind": "button", "x": 40, "y": 800, "w": 280, "h": 80, "text": "Ask", "question": "Why?"},
    ]}
    canvas = SketchCanvas(scene)
    canvas.resize(1000, 1000)
    canvas.show()
    qt_app.processEvents()
    image = canvas.grab().toImage()
    assert not image.isNull()
    assert image.width() >= 1000 and image.height() >= 1000
    # The rendered image carries actual strokes and widgets, not only its opaque background.
    red = image.pixelColor(140, 140)
    assert red.red() > 180 and red.red() > red.green() * 1.3
    blue = image.pixelColor(650, 130)
    assert blue.blue() > blue.red() * 1.3
    assert image.pixelColor(50, 820).alpha() > 0
    assert image.pixelColor(999, 999).alpha() > 0
    canvas.close()


def test_overlay_rejects_bad_shape_before_queueing(qt_app, monkeypatch):
    import ui.overlay as overlay_module

    monkeypatch.setattr("screen.privacy.exclude_window", lambda _window: None)
    overlay = overlay_module.CursorOverlay()
    overlay._tick_timer.stop()
    try:
        assert overlay.add_shape({"kind": "line", "pts": [(0, 0), (float("nan"), 1)]}) is False
        assert overlay.add_shape({"kind": "poly", "pts": [(0, 0), (1, 1)]}) is False
        assert overlay.add_shape({"kind": "text", "x": 10, "y": 10, "text": "hello", "size": "xx"}) is False
        assert not overlay._annotations
        assert overlay.add_shape({"kind": "arrow", "pts": [(-100, -200), (300, 400)], "color": "cyan"}) is True
        assert overlay._annotations[0]["start"] <= time.monotonic()
    finally:
        overlay.close()
        overlay.deleteLater()
        qt_app.processEvents()


def test_scene_overlay_paints_only_selected_monitor_and_clears(qt_app, monkeypatch):
    import numpy as np
    from PyQt6.QtCore import QPointF, QRect
    import ui.overlay as overlay_module

    monkeypatch.setattr("screen.privacy.exclude_window", lambda _window: None)
    overlay = overlay_module.CursorOverlay()
    overlay._tick_timer.stop()
    overlay._display_pos = QPointF(-10000, -10000)
    scene = {"version": 1, "title": "Live", "objects": [
        {"kind": "graph", "x": 50, "y": 50, "w": 320, "h": 280, "expression": "sin(x)"},
        {"kind": "chart", "x": 430, "y": 50, "w": 320, "h": 280, "values": [2, -3, 4], "labels": ["A", "B", "C"]},
        {"kind": "text", "x": 70, "y": 500, "text": "Screen lesson"},
        {"kind": "rect", "x": 550, "y": 500, "w": 200, "h": 160, "color": "red"},
    ]}
    selected, other = QRect(0, 0, 1000, 1000), QRect(1000, 0, 800, 600)
    try:
        assert overlay.show_scene(scene, screen=type("Screen", (), {"geometry": lambda self: QRect(selected)})())
        selected_geometry = selected.adjusted(0, 0, 0, -2)
        rendered = QImage(selected_geometry.width(), selected_geometry.height(), QImage.Format.Format_RGBA8888)
        rendered.fill(Qt.GlobalColor.transparent)
        painter = QPainter(rendered)
        overlay._paint_frame(painter, selected_geometry)
        painter.end()
        pixels = np.frombuffer(rendered.bits().asstring(rendered.sizeInBytes()), np.uint8).reshape(rendered.height(), rendered.bytesPerLine())[:, :rendered.width() * 4].reshape(rendered.height(), rendered.width(), 4)
        assert (pixels[:, :, 3] > 0).any()
        assert (pixels[50:350, 50:370, 3] > 0).any()  # graph
        assert (pixels[50:350, 430:750, 3] > 0).any()  # chart
        assert (pixels[500:680, 550:750, 3] > 0).any()  # primitive
        blank = QImage(other.width(), other.height(), QImage.Format.Format_RGBA8888)
        blank.fill(Qt.GlobalColor.transparent)
        painter = QPainter(blank)
        overlay._paint_frame(painter, other)
        painter.end()
        assert blank.pixelColor(400, 300).alpha() == 0
        overlay.clear_annotations()
        assert overlay._scene is None
    finally:
        overlay.close()
        overlay.deleteLater()
        qt_app.processEvents()


def test_board_exposes_draw_and_clear_screen_actions(qt_app):
    from ui.drawing_board import DrawingBoard
    from PyQt6.QtWidgets import QPushButton

    board = DrawingBoard(example_scene())
    drawn, cleared = [], []
    board.draw_on_screen.connect(drawn.append)
    board.clear_screen_drawing.connect(lambda: cleared.append(True))
    buttons = {button.text(): button for button in board.findChildren(QPushButton)}
    buttons["Draw on screen"].click()
    buttons["Clear screen"].click()
    assert drawn == [board.canvas.scene]
    assert cleared == [True]
    board.close()
