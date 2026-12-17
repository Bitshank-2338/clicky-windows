import sys
import time
from contextlib import nullcontext
from types import ModuleType

import pytest

import desktop


class Rect:
    def __init__(self, left, top, right, bottom):
        self.left, self.top, self.right, self.bottom = left, top, right, bottom

    def width(self):
        return self.right - self.left

    def height(self):
        return self.bottom - self.top


class Node:
    def __init__(self, name, role, box, rid, children=(), *, enabled=True, offscreen=False, password=False, automation_id=""):
        self._name, self.name_reads = name, 0
        self.ControlTypeName = role
        self.BoundingRectangle = Rect(*box)
        self._rid, self._children = rid, list(children)
        self.AutomationId = automation_id
        self.IsEnabled = enabled
        self._offscreen, self._password = offscreen, password
        self.value_reads = 0

    @property
    def Name(self):
        self.name_reads += 1
        return self._name

    def GetRuntimeId(self):
        return self._rid

    def GetChildren(self):
        return list(self._children)

    def GetPropertyValue(self, key):
        if key == 30022:
            return self._offscreen
        if key == 30019:
            return self._password
        return False

    def GetValuePattern(self):
        self.value_reads += 1
        raise AssertionError("ValuePattern must not be accessed")


def _setup(monkeypatch, root, *, hwnd=50, pid=70, title="Editor"):
    module = ModuleType("uiautomation")
    module.UIAutomationInitializerInThread = nullcontext
    module.ControlFromHandle = lambda value: root if int(value) == hwnd else None
    monkeypatch.setitem(sys.modules, "uiautomation", module)
    monkeypatch.setattr(desktop, "foreground", lambda: {"hwnd": hwnd, "pid": pid, "title": title})
    return module


def test_capture_produces_physical_candidates_and_safe_prompt(monkeypatch):
    button = Node("Save document", "ButtonControl", (1920, 20, 2060, 68), (4, 8))
    typed = Node("secret@example.test", "EditControl", (1920, 100, 2200, 140), (4, 9), automation_id="email-entry")
    selection = Node("private account selection", "ComboBoxControl", (2200, 100, 2400, 140), (4, 10),
                     automation_id="account-picker")
    root = Node("Editor", "WindowControl", (1920, 0, 3000, 1200), (1,), [button, typed, selection])
    _setup(monkeypatch, root)

    from ai.ui_grounding import capture_observation
    observed = capture_observation()

    assert observed.elements[0].bbox == (1920, 20, 2060, 68)
    assert "[TARGET:u1] Button: Save document" in observed.prompt()
    assert "secret@example.test" not in observed.prompt()
    assert "private account selection" not in observed.prompt()
    assert typed.value_reads == 0
    assert typed.name_reads == 0
    assert next(item for item in observed.elements if item.role == "Edit").label == "email-entry"
    assert selection.name_reads == 0
    assert next(item for item in observed.elements if item.role == "ComboBox").label == "account-picker"


def test_capture_rejects_wrong_window_and_limits_candidates(monkeypatch):
    controls = [Node(f"Button {i}", "ButtonControl", (10, 10 + i * 20, 100, 28 + i * 20), (i + 2,)) for i in range(3)]
    root = Node("Editor", "WindowControl", (0, 0, 500, 500), (1,), controls)
    _setup(monkeypatch, root)
    from ai.ui_grounding import capture_observation

    with pytest.raises(ValueError, match="foreground"):
        capture_observation(window_handle=51)
    assert len(capture_observation(limit=1).elements) == 1


def test_capture_refuses_sensitive_foreground_window(monkeypatch):
    root = Node("Password manager", "WindowControl", (0, 0, 200, 100), (1,), [])
    _setup(monkeypatch, root, title="Password manager")
    import tutor
    monkeypatch.setattr(tutor, "is_sensitive_window", lambda title: "password" in title.casefold())
    from ai.ui_grounding import capture_observation

    with pytest.raises(ValueError, match="private"):
        capture_observation()


def test_capture_observation_walk_has_wall_clock_budget(monkeypatch):
    root = Node("Editor", "WindowControl", (0, 0, 100, 100), (1,), [
        Node("Save", "ButtonControl", (1, 1, 20, 20), (2,))])
    _setup(monkeypatch, root)
    import ai.ui_grounding as grounding
    ticks = iter((10.0, 12.0))
    monkeypatch.setattr(grounding.time, "monotonic", lambda: next(ticks))

    assert grounding.capture_observation().elements == ()


def test_capture_excludes_disabled_offscreen_and_password_controls(monkeypatch):
    controls = [
        Node("Disabled", "ButtonControl", (1, 1, 40, 30), (2,), enabled=False),
        Node("Hidden", "ButtonControl", (1, 1, 40, 30), (3,), offscreen=True),
        Node("Secret", "EditControl", (1, 1, 40, 30), (4,), password=True),
    ]
    root = Node("Editor", "WindowControl", (0, 0, 400, 300), (1,), controls)
    _setup(monkeypatch, root)
    from ai.ui_grounding import capture_observation

    assert capture_observation().elements == ()


def test_resolve_rechecks_fresh_identity_geometry_and_window(monkeypatch):
    button = Node("Submit", "ButtonControl", (100, 200, 180, 240), (8, 2))
    root = Node("Editor", "WindowControl", (0, 0, 500, 500), (1,), [button])
    _setup(monkeypatch, root)
    from ai.ui_grounding import capture_observation, resolve_live_target
    observation = capture_observation("submit")

    assert resolve_live_target(observation, "u1").runtime_id == (8, 2)
    with pytest.raises(ValueError, match="Unknown"):
        observation.resolve("u99")

    changed = Node("Cancel", "ButtonControl", (100, 200, 180, 240), (8, 2))
    root._children = [changed]
    with pytest.raises(ValueError, match="changed"):
        resolve_live_target(observation, "u1")


def test_resolve_rejects_stale_observation_and_changed_foreground(monkeypatch):
    button = Node("Open", "ButtonControl", (20, 20, 70, 50), (2, 2))
    root = Node("Editor", "WindowControl", (0, 0, 300, 200), (1,), [button])
    _setup(monkeypatch, root)
    from ai.ui_grounding import UIObservation, capture_observation, resolve_live_target
    observation = capture_observation("open")
    stale = UIObservation(observation.observation_id, observation.hwnd, observation.pid,
                          time.time() - 500, observation.elements)
    with pytest.raises(ValueError, match="stale"):
        resolve_live_target(stale, "u1")
    monkeypatch.setattr(desktop, "foreground", lambda: {"hwnd": 51, "pid": 70, "title": "Other"})
    with pytest.raises(ValueError, match="changed"):
        resolve_live_target(observation, "u1")


def test_hybrid_pointer_refuses_duplicate_names_and_unrelated_role_bonus(monkeypatch):
    from ai.hybrid_pointer import _scan_uia, _score_match
    buttons = [Node("Save", "ButtonControl", (1, 1, 30, 30), (2,)),
               Node("Save", "ButtonControl", (40, 1, 70, 30), (3,))]
    root = Node("Editor", "WindowControl", (0, 0, 100, 100), (1,), buttons)
    _setup(monkeypatch, root)

    assert _scan_uia("save") is None
    assert _score_match("settings", "Save", "ButtonControl") == 0


def test_capture_local_ocr_uses_only_provided_image(monkeypatch):
    # A no-match UIA tree drives OCR; there is deliberately no screen-capture hook.
    root = Node("Canvas", "WindowControl", (0, 0, 100, 100), (1,), [])
    _setup(monkeypatch, root)
    import ai.hybrid_pointer as pointer
    import numpy as np
    import base64
    import io
    from PIL import Image
    image = Image.new("RGB", (100, 60), "white")
    data = io.BytesIO()
    image.save(data, format="JPEG")
    screenshot = type("Shot", (), {"base64_jpeg": base64.b64encode(data.getvalue()).decode(),
        "physical_width": 100, "physical_height": 60, "physical_left": -100, "physical_top": 200})()
    monkeypatch.setattr(pointer, "_get_ocr", lambda: lambda arr: ([([[2, 3], [30, 3], [30, 20], [2, 20]], "Save", .95)], None))

    from ai.ui_grounding import capture_observation
    found = capture_observation("save", shot=screenshot)
    assert found.elements[0].bbox == (-98, 203, -70, 220)
    assert found.elements[0].runtime_id == ()


def test_physical_to_logical_selects_monitor_with_negative_origin_and_dpi():
    from ai.ui_grounding import physical_to_logical
    primary = type("Shot", (), {"physical_left": 0, "physical_top": 0,
        "physical_width": 1920, "physical_height": 1080,
        "logical_left": 0, "logical_top": 0, "dpi_scale": 1.0})()
    left = type("Shot", (), {"physical_left": -1920, "physical_top": 0,
        "physical_width": 1920, "physical_height": 1440,
        "logical_left": -1280, "logical_top": 0, "dpi_scale": 1.5})()

    assert physical_to_logical(-1500, 300, [primary, left]) == (-1000, 200)
    assert physical_to_logical(100, 50, [left, primary]) == (100, 50)
    with pytest.raises(ValueError, match="outside"):
        physical_to_logical(2500, 50, [primary, left])


def test_physical_to_logical_rejects_ambiguous_monitor_geometry():
    from ai.ui_grounding import physical_to_logical
    shot = type("Shot", (), {"physical_left": 0, "physical_top": 0,
        "physical_width": 100, "physical_height": 100,
        "logical_left": 0, "logical_top": 0, "dpi_scale": 1.0})()
    with pytest.raises(ValueError, match="ambiguous"):
        physical_to_logical(10, 10, [shot, shot])


@pytest.mark.parametrize("matches, message", [
    ([((11, 21, 61, 41), .96)], None),
    ([((11, 21, 61, 41), .96), ((200, 200, 250, 220), .99)], "ambiguous"),
    ([((30, 40, 80, 60), .96)], "moved"),
    ([((11, 21, 61, 41), .60)], "ambiguous"),
])
def test_ocr_drive_revalidates_unique_confident_stationary_text(monkeypatch, matches, message):
    import ai.ui_grounding as grounding
    from ai.ui_grounding import UIElement, UIObservation, resolve_live_target

    bounds = (0, 0, 500, 400)
    target = UIElement("u1", "Save", "OCRText", (10, 20, 60, 40), (), "ocr", .91)
    observation = UIObservation("obs", 50, 70, time.time(), (target,), bounds)
    shot = type("Shot", (), dict(zip(
        ("physical_left", "physical_top", "physical_width", "physical_height"), bounds)))()
    monkeypatch.setattr(desktop, "foreground", lambda: {"hwnd": 50, "pid": 70, "title": "Editor"})
    import tutor
    monkeypatch.setattr(tutor, "is_sensitive_window", lambda _: False)
    monkeypatch.setattr("screen.capture.capture_all_screens", lambda privacy_guard: [shot])
    monkeypatch.setattr(grounding, "_ocr_elements", lambda *_args: [
        UIElement(f"u{i}", "Save", "OCRText", box, (), "ocr", confidence)
        for i, (box, confidence) in enumerate(matches, 1)])

    if message:
        with pytest.raises(ValueError, match=message):
            resolve_live_target(observation, "u1")
    else:
        assert resolve_live_target(observation, "u1") is target


def test_ocr_drive_rejects_changed_monitor(monkeypatch):
    import ai.ui_grounding as grounding
    from ai.ui_grounding import UIElement, UIObservation, resolve_live_target

    target = UIElement("u1", "Save", "OCRText", (10, 20, 60, 40), (), "ocr", .91)
    observation = UIObservation("obs", 50, 70, time.time(), (target,), (0, 0, 500, 400))
    monkeypatch.setattr(desktop, "foreground", lambda: {"hwnd": 50, "pid": 70, "title": "Editor"})
    import tutor
    monkeypatch.setattr(tutor, "is_sensitive_window", lambda _: False)
    monkeypatch.setattr("screen.capture.capture_all_screens", lambda privacy_guard: [])

    with pytest.raises(ValueError, match="monitor changed"):
        resolve_live_target(observation, "u1")


def test_ocr_drive_rejects_stale_observation_before_recapture(monkeypatch):
    from ai.ui_grounding import UIElement, UIObservation, resolve_live_target

    target = UIElement("u1", "Save", "OCRText", (10, 20, 60, 40), (), "ocr", .91)
    observation = UIObservation("obs", 50, 70, time.time() - 121, (target,), (0, 0, 500, 400))
    monkeypatch.setattr("screen.capture.capture_all_screens",
                        lambda **kwargs: pytest.fail("stale observation must not trigger capture"))

    with pytest.raises(ValueError, match="stale"):
        resolve_live_target(observation, "u1")
