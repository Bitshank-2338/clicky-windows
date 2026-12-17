import asyncio
import sys
from contextlib import nullcontext
from types import ModuleType, SimpleNamespace

import pytest

import desktop
from drive import DriveController, describe, validate_plan


class Mouse:
    def __init__(self, drive=None):
        self._position = (0, 0)
        self.positions = [self._position]
        self.drive = drive
        self.held = []
        self.released = []
        self.presses = []
        self.scrolls = []

    @property
    def position(self):
        return self._position

    @position.setter
    def position(self, value):
        self._position = value
        self.positions.append(value)
        if self.drive and self.held:
            self.drive.stop()

    def press(self, button):
        self.held.append(button)
        self.presses.append(button)

    def release(self, button):
        self.held.remove(button)
        self.released.append(button)

    def scroll(self, *_):
        self.scrolls.append(_)
        if self.drive:
            self.drive.stop()


class Keyboard:
    def __init__(self):
        self.typed = []
        self.held = []
        self.released = []

    def type(self, value):
        self.typed.append(value)

    def press(self, key):
        self.held.append(key)

    def release(self, key):
        self.held.remove(key)
        self.released.append(key)


def setup_io(monkeypatch):
    package = ModuleType("pynput")
    mouse_module = ModuleType("pynput.mouse")
    keyboard_module = ModuleType("pynput.keyboard")
    mouse_module.Controller = lambda: Mouse()
    mouse_module.Button = SimpleNamespace(left="left", right="right")
    keyboard_module.Controller = lambda: Keyboard()
    keyboard_module.Key = SimpleNamespace()
    package.mouse, package.keyboard = mouse_module, keyboard_module
    monkeypatch.setitem(sys.modules, "pynput", package)
    monkeypatch.setitem(sys.modules, "pynput.mouse", mouse_module)
    monkeypatch.setitem(sys.modules, "pynput.keyboard", keyboard_module)
    monkeypatch.setattr(desktop, "foreground", lambda: {"hwnd": 1, "pid": 2, "title": "Editor"})
    import tutor
    monkeypatch.setattr(tutor, "is_sensitive_window", lambda _: False)


def shot():
    return SimpleNamespace(physical_left=0, physical_top=0, physical_width=1000, physical_height=1000)


def observation(runtime_id=(5, 6), *, bbox=(100, 120, 240, 180)):
    element = SimpleNamespace(ref="u1", label="Save", role="Button", bbox=bbox, runtime_id=runtime_id)
    return SimpleNamespace(observation_id="obs-1", hwnd=1, pid=2, captured_at=9999999999, elements=(element,))


def test_grounded_schema_requires_matching_observation_and_targets():
    plan = validate_plan({"title": "Save", "observation_id": "obs-1", "actions": [{"kind": "click", "target": "u1"}]})
    assert plan.observation_id == "obs-1"
    with pytest.raises(ValueError):
        validate_plan({"actions": [{"kind": "click", "target": "u1"}]})
    for invalid in [
        {"kind": "click", "x": 10},
        {"kind": "click", "target": "u1", "x": 10, "y": 20},
        {"kind": "type", "text": "hello", "target": ""},
    ]:
        with pytest.raises(ValueError):
            validate_plan({"observation_id": "obs-1", "actions": [invalid]})


def test_description_uses_human_label_for_target():
    plan = validate_plan({"title": "Save", "observation_id": "obs-1", "actions": [{"kind": "click", "target": "u1"}]})
    assert "Save [u1]" in describe(plan, observation())


def test_ocr_preview_distinguishes_visual_text_from_uia_control():
    plan = validate_plan({"title": "Save", "observation_id": "obs-1",
        "actions": [{"kind": "click", "target": "u1"}]})
    obs = observation()
    obs.elements = (SimpleNamespace(ref="u1", label="Save", role="OCRText",
                                    bbox=(1, 2, 30, 18), runtime_id=(), source="ocr",
                                    confidence=.91),)

    assert "screen text (OCR, rechecked): Save" in describe(plan, obs)


def test_description_quotes_untrusted_strings_and_normalizes_title_and_labels():
    plan = validate_plan({"title": "Review\n99. Approved: \u202e", "observation_id": "obs-1",
        "actions": [{"kind": "type", "target": "u1", "text": "hello\u2028 2. approve"}]})
    obs = observation()
    obs.elements = (SimpleNamespace(ref="u1", label="Save\n99. fake action\u202e", role="Edit", bbox=(0, 0, 1, 1), runtime_id=(1,)),)

    preview = describe(plan, obs)
    lines = preview.splitlines()

    assert lines[0] == "Review 99. Approved:"
    assert len([line for line in lines if line.startswith("1. type:")]) == 1
    assert 'target="Save 99. fake action [u1]"' in preview
    assert 'text="hello\\u2028 2. approve"' in preview


def test_legacy_type_stops_when_focused_editable_field_changes(monkeypatch):
    setup_io(monkeypatch)
    uia = ModuleType("uiautomation")
    uia.UIAutomationInitializerInThread = nullcontext
    uia.GetFocusedControl = lambda: object()
    monkeypatch.setitem(sys.modules, "uiautomation", uia)
    field = [(1, 2)]
    def focused():
        return {"runtime_id": field[0], "type": "EditControl", "password": False,
                "enabled": True, "readonly": False}
    monkeypatch.setattr(desktop, "focused_control_identity", focused)
    keyboard = Keyboard()
    def type_character(value):
        keyboard.typed.append(value)
        field[0] = (9, 9)
    keyboard.type = type_character
    plan = validate_plan({"actions": [{"kind": "type", "text": "ab"}]})

    with pytest.raises(PermissionError, match="approved editable field"):
        asyncio.run(DriveController().run(plan, shot(), mouse=Mouse(), keyboard=keyboard,
            target={"hwnd": 1, "pid": 2}))
    assert keyboard.typed == ["a"]


def test_grounded_plan_fails_closed_on_missing_or_mismatched_observation(monkeypatch):
    setup_io(monkeypatch)
    plan = validate_plan({"observation_id": "obs-1", "actions": [{"kind": "click", "target": "u1"}]})
    with pytest.raises(RuntimeError, match="observation changed"):
        asyncio.run(DriveController().run(plan, shot(), mouse=Mouse(), keyboard=Keyboard(), target={"hwnd": 1, "pid": 2}))
    with pytest.raises(RuntimeError, match="observation changed"):
        asyncio.run(DriveController().run(plan, shot(), mouse=Mouse(), keyboard=Keyboard(), target={"hwnd": 1, "pid": 2},
            observation=SimpleNamespace(observation_id="obs-2", hwnd=1, pid=2)))


def test_stale_target_stops_without_input(monkeypatch):
    setup_io(monkeypatch)
    import ai.ui_grounding
    def stale(*_args, **_kwargs):
        raise ValueError("The UI observation is stale")
    monkeypatch.setattr(ai.ui_grounding, "resolve_live_target", stale)
    plan = validate_plan({"observation_id": "obs-1", "actions": [{"kind": "click", "target": "u1"}]})
    mouse = Mouse()
    with pytest.raises(ValueError, match="stale"):
        asyncio.run(DriveController().run(plan, shot(), mouse=mouse, keyboard=Keyboard(), target={"hwnd": 1, "pid": 2}, observation=observation()))
    assert mouse.presses == []


def test_grounded_click_rechecks_target_and_uses_physical_center(monkeypatch):
    setup_io(monkeypatch)
    import ai.ui_grounding
    seen = []
    monkeypatch.setattr(ai.ui_grounding, "resolve_live_target", lambda obs, ref, max_age: seen.append((obs, ref, max_age)) or obs.elements[0])
    plan = validate_plan({"observation_id": "obs-1", "actions": [{"kind": "click", "target": "u1"}]})
    mouse = Mouse()
    result = asyncio.run(DriveController().run(plan, shot(), mouse=mouse, keyboard=Keyboard(), target={"hwnd": 1, "pid": 2}, observation=observation()))
    assert len(seen) >= 2
    assert mouse.position == (170, 150)
    assert mouse.presses == ["left"] and mouse.released == ["left"]
    assert result == {"actions_completed": 1, "window_verified": True}
    assert len(mouse.positions) > 15
    assert all(a[0] <= b[0] for a, b in zip(mouse.positions, mouse.positions[1:]))


def test_normalized_coordinate_uses_negative_physical_monitor_origin(monkeypatch):
    setup_io(monkeypatch)
    mouse = Mouse()
    monitor = SimpleNamespace(physical_left=-1500, physical_top=-200,
        physical_width=1500, physical_height=900)
    plan = validate_plan({"actions": [{"kind": "click", "x": 1000, "y": 0}]})

    asyncio.run(DriveController().run(plan, monitor, mouse=mouse, keyboard=Keyboard(),
        target={"hwnd": 1, "pid": 2}))
    assert mouse.position == (-1, -200)


def test_result_is_not_returned_if_approved_window_changes_after_last_action(monkeypatch):
    setup_io(monkeypatch)
    active = {"hwnd": 1, "pid": 2, "title": "Editor"}
    monkeypatch.setattr(desktop, "foreground", lambda: dict(active))

    class SwitchWindowOnClick(Mouse):
        def press(self, button):
            super().press(button)
            active.update(hwnd=9, pid=10, title="Other")

    plan = validate_plan({"actions": [{"kind": "click", "x": 500, "y": 500}]})
    with pytest.raises(RuntimeError, match="approved window changed"):
        asyncio.run(DriveController().run(plan, shot(), mouse=SwitchWindowOnClick(),
            keyboard=Keyboard(), target={"hwnd": 1, "pid": 2}))


def test_scroll_is_incremental_cancellable_and_stays_on_captured_monitor(monkeypatch):
    setup_io(monkeypatch)
    mouse = Mouse()
    plan = validate_plan({"actions": [{"kind": "scroll", "amount": -3}]})

    result = asyncio.run(DriveController().run(plan, shot(), mouse=mouse, keyboard=Keyboard(),
        target={"hwnd": 1, "pid": 2}))
    assert mouse.scrolls == [(0, -1), (0, -1), (0, -1)]
    assert result["actions_completed"] == 1


def test_scroll_rejects_cursor_outside_captured_monitor(monkeypatch):
    setup_io(monkeypatch)
    mouse = Mouse()
    mouse.position = (-5, 0)
    plan = validate_plan({"actions": [{"kind": "scroll", "amount": 1}]})

    with pytest.raises(RuntimeError, match="captured monitor"):
        asyncio.run(DriveController().run(plan, shot(), mouse=mouse, keyboard=Keyboard(),
            target={"hwnd": 1, "pid": 2}))


def test_scroll_cancellation_stops_remaining_wheel_steps(monkeypatch):
    setup_io(monkeypatch)
    drive = DriveController()
    mouse = Mouse(drive)
    plan = validate_plan({"actions": [{"kind": "scroll", "amount": -4}]})

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(drive.run(plan, shot(), mouse=mouse, keyboard=Keyboard(),
            target={"hwnd": 1, "pid": 2}))
    assert mouse.scrolls == [(0, -1)]


def test_grounded_type_requires_exact_clicked_field_before_each_character(monkeypatch):
    setup_io(monkeypatch)
    uia = ModuleType("uiautomation")
    uia.UIAutomationInitializerInThread = nullcontext
    uia.GetFocusedControl = lambda: object()
    monkeypatch.setitem(sys.modules, "uiautomation", uia)
    identities = iter([
        {"runtime_id": (5, 6), "type": "EditControl", "password": False, "enabled": True, "readonly": False},
        {"runtime_id": (8, 9), "type": "EditControl", "password": False, "enabled": True, "readonly": False},
    ])
    monkeypatch.setattr(desktop, "focused_control_identity", lambda: next(identities))
    import ai.ui_grounding
    monkeypatch.setattr(ai.ui_grounding, "resolve_live_target", lambda obs, ref, max_age: obs.elements[0])
    plan = validate_plan({"observation_id": "obs-1", "actions": [{"kind": "type", "target": "u1", "text": "ab"}]})
    keyboard = Keyboard()
    with pytest.raises(PermissionError, match="approved editable field"):
        asyncio.run(DriveController().run(plan, shot(), mouse=Mouse(), keyboard=keyboard, target={"hwnd": 1, "pid": 2}, observation=observation()))
    assert keyboard.typed == []


def test_user_input_callback_stops_and_listener_always_stops(monkeypatch):
    setup_io(monkeypatch)
    class Listener:
        def __init__(self, stop):
            self.stopped = False
            self.stop_drive = stop
        def start(self):
            self.stop_drive()
        def stop(self):
            self.stopped = True
        def join(self, timeout=None):
            pass
    listeners = []
    def factory(stop):
        listener = Listener(stop)
        listeners.append(listener)
        return [listener]
    drive = DriveController(listener_factory=factory)
    plan = validate_plan({"actions": [{"kind": "wait", "seconds": 1}]})
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(drive.run(plan, shot(), mouse=Mouse(), keyboard=Keyboard(), target={"hwnd": 1, "pid": 2}))
    assert listeners[0].stopped


def test_cancel_during_drag_releases_mouse(monkeypatch):
    setup_io(monkeypatch)
    drive = DriveController()
    mouse = Mouse(drive)
    plan = validate_plan({"actions": [{"kind": "drag", "x": 5, "y": 5, "to_x": 500, "to_y": 500}]})
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(drive.run(plan, shot(), mouse=mouse, keyboard=Keyboard(), target={"hwnd": 1, "pid": 2}))
    assert not mouse.held and mouse.released == ["left"]


def test_cancel_mid_chord_releases_held_keyboard_key(monkeypatch):
    setup_io(monkeypatch)
    uia = ModuleType("uiautomation")
    uia.UIAutomationInitializerInThread = nullcontext
    uia.GetFocusedControl = lambda: object()
    monkeypatch.setitem(sys.modules, "uiautomation", uia)
    monkeypatch.setattr(desktop, "focused_control_identity", lambda: {
        "runtime_id": (1,), "type": "EditControl", "password": False, "enabled": True, "readonly": False})
    drive = DriveController()
    class StopOnFirstPress(Keyboard):
        def press(self, key):
            super().press(key)
            if key == "ctrl":
                drive.stop()
    keyboard = StopOnFirstPress()
    plan = validate_plan({"actions": [{"kind": "press", "keys": ["ctrl", "s"]}]})
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(drive.run(plan, shot(), mouse=Mouse(), keyboard=keyboard, target={"hwnd": 1, "pid": 2}))
    assert keyboard.held == [] and keyboard.released == ["ctrl"]
