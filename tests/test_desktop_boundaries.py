import asyncio
import sys
from contextlib import nullcontext
from types import ModuleType, SimpleNamespace

import pytest

import desktop
from drive import DriveController, validate_plan


def _uia(monkeypatch):
    module = ModuleType("uiautomation")
    module.UIAutomationInitializerInThread = nullcontext
    monkeypatch.setitem(sys.modules, "uiautomation", module)


def _field(runtime_id=(1, 2, 3), control_type="EditControl", *, password=False,
           enabled=True, readonly=False):
    return {"runtime_id": runtime_id, "type": control_type,
            "password": password, "enabled": enabled, "readonly": readonly}


def test_dictation_capture_uses_current_window_and_focused_field(monkeypatch):
    _uia(monkeypatch)
    actual = {"hwnd": 25, "pid": 42, "title": "Editor", "point": (1, 2)}
    monkeypatch.setattr(desktop, "foreground", lambda: dict(actual))
    monkeypatch.setattr(desktop, "focused_control_identity", lambda: _field())

    context = desktop.capture_dictation_target()

    assert context["hwnd"] == 25 and context["pid"] == 42
    assert context["field"]["runtime_id"] == (1, 2, 3)
    assert "field_error" not in context


def test_dictation_capture_records_failure_if_focus_changes_during_uia(monkeypatch):
    _uia(monkeypatch)
    original = {"hwnd": 25, "pid": 42, "title": "Editor", "point": (1, 2)}
    changed = {"hwnd": 26, "pid": 43, "title": "Other", "point": (1, 2)}
    seen = iter((original, changed))
    monkeypatch.setattr(desktop, "foreground", lambda: dict(next(seen)))
    monkeypatch.setattr(desktop, "focused_control_identity", lambda: _field())

    context = desktop.capture_dictation_target()

    assert "field" not in context and "changed" in context["field_error"]


@pytest.mark.parametrize("field", [
    _field(runtime_id=(9, 9)),
    _field(password=True),
    _field(enabled=False),
    _field(readonly=True),
    _field(control_type="Button"),
])
def test_dictation_rejects_changed_or_unsafe_focused_field(monkeypatch, field):
    _uia(monkeypatch)
    target = {"hwnd": 25, "pid": 42, "title": "Editor"}
    monkeypatch.setattr(desktop, "foreground", lambda: dict(target))
    monkeypatch.setattr(desktop, "focused_control_identity", lambda: field)
    context = {**target, "field": _field()}

    with pytest.raises(ValueError):
        desktop.verify_dictation_target(context, lambda title: False)


def test_dictation_accepts_same_document_field_without_value_pattern(monkeypatch):
    _uia(monkeypatch)
    target = {"hwnd": 25, "pid": 42, "title": "Editor"}
    monkeypatch.setattr(desktop, "foreground", lambda: dict(target))
    # A DocumentControl with no ValuePattern is represented as readonly=False;
    # unrelated UIA property 30025 (IsRequiredForForm) does not block it.
    document = _field(control_type="DocumentControl")
    monkeypatch.setattr(desktop, "focused_control_identity", lambda: document)
    context = {**target, "field": dict(document)}

    assert desktop.verify_dictation_target(context, lambda title: False)


def test_required_for_form_property_does_not_mean_readonly(monkeypatch):
    _uia(monkeypatch)

    class Control:
        ControlTypeName = "DocumentControl"
        def GetRuntimeId(self):
            return [1, 2, 3]
        def GetPropertyValue(self, property_id):
            if property_id == 30025:
                return True
            return {30019: False, 30010: True}[property_id]
        def GetValuePattern(self):
            raise RuntimeError("DocumentControl does not expose ValuePattern")

    module = sys.modules["uiautomation"]
    module.GetFocusedControl = lambda: Control()

    assert desktop.focused_control_identity() == _field(control_type="DocumentControl")


def test_drive_stops_remaining_type_or_chord_after_focus_changes(monkeypatch):
    _pynput(monkeypatch)
    _uia(monkeypatch)
    import tutor
    monkeypatch.setattr(tutor, "is_sensitive_window", lambda title: False)

    class Control:
        ControlTypeName = "EditControl"
        def GetRuntimeId(self):
            return [1, 2, 3]
        def GetPropertyValue(self, property_id):
            return {30019: False, 30010: True}[property_id]
        def GetValuePattern(self):
            raise RuntimeError("No ValuePattern")

    sys.modules["uiautomation"].GetFocusedControl = lambda: Control()
    target = {"hwnd": 1, "pid": 3, "title": "Editor"}

    for action, key in [
        ({"kind": "wait", "seconds": 0.1}, "wait"),
        ({"kind": "type", "text": "ab"}, "type"),
        ({"kind": "press", "keys": ["ctrl", "s"]}, "press"),
    ]:
        checks = 0
        def active_window():
            nonlocal checks
            checks += 1
            return dict(target if checks < 3 else {"hwnd": 2, "pid": 4, "title": "Other"})

        monkeypatch.setattr(desktop, "foreground", active_window)
        mouse, keyboard = _Mouse(), _Keyboard()
        plan = validate_plan({"title": "input", "actions": [action]})
        with pytest.raises(RuntimeError, match="approved window changed"):
            asyncio.run(DriveController().run(plan, _shot(), mouse=mouse,
                keyboard=keyboard, target=target))
        if key == "wait":
            assert keyboard.typed == [] and keyboard.presses == []
        elif key == "type":
            assert keyboard.typed == ["a"]
        else:
            assert keyboard.presses == ["ctrl"]


def test_dictation_rechecks_window_after_uia(monkeypatch):
    _uia(monkeypatch)
    original = {"hwnd": 25, "pid": 42, "title": "Editor"}
    changed = {"hwnd": 26, "pid": 43, "title": "Other"}
    seen = iter((original, changed))
    monkeypatch.setattr(desktop, "foreground", lambda: dict(next(seen)))
    monkeypatch.setattr(desktop, "focused_control_identity", lambda: _field())

    with pytest.raises(ValueError, match="destination changed"):
        desktop.verify_dictation_target({**original, "field": _field()}, lambda title: False)


class _Mouse:
    def __init__(self, position=(0, 0)):
        self._position = position
        self.presses = []
        self.releases = []
        self.scrolls = []

    @property
    def position(self):
        return self._position

    @position.setter
    def position(self, value):
        self._position = value

    def press(self, button):
        self.presses.append(button)

    def release(self, button):
        self.releases.append(button)

    def scroll(self, x, y):
        self.scrolls.append((x, y))


class _Keyboard:
    def __init__(self):
        self.typed = []
        self.presses = []

    def type(self, character):
        self.typed.append(character)

    def press(self, key):
        self.presses.append(key)

    def release(self, key):
        pass


def _pynput(monkeypatch):
    package = ModuleType("pynput")
    mouse_module = ModuleType("pynput.mouse")
    keyboard_module = ModuleType("pynput.keyboard")
    mouse_module.Controller = lambda: _Mouse()
    mouse_module.Button = SimpleNamespace(left="left", right="right")
    keyboard_module.Controller = lambda: _Keyboard()
    keyboard_module.Key = SimpleNamespace()
    package.mouse = mouse_module
    package.keyboard = keyboard_module
    monkeypatch.setitem(sys.modules, "pynput", package)
    monkeypatch.setitem(sys.modules, "pynput.mouse", mouse_module)
    monkeypatch.setitem(sys.modules, "pynput.keyboard", keyboard_module)


def _shot():
    return SimpleNamespace(physical_left=0, physical_top=0,
                           physical_width=1000, physical_height=1000)


def test_drive_stops_before_input_when_approved_window_changed(monkeypatch):
    _pynput(monkeypatch)
    import tutor
    monkeypatch.setattr(tutor, "is_sensitive_window", lambda title: False)
    monkeypatch.setattr(desktop, "foreground", lambda: {"hwnd": 2, "pid": 3, "title": "Other"})
    mouse = _Mouse()
    plan = validate_plan({"title": "click", "actions": [{"kind": "click", "x": 50, "y": 50}]})

    with pytest.raises(RuntimeError, match="approved window changed"):
        asyncio.run(DriveController().run(plan, _shot(), mouse=mouse,
            keyboard=_Keyboard(), target={"hwnd": 1, "pid": 3}))
    assert mouse.presses == []


def test_drive_runs_approved_actions_while_target_stays_same(monkeypatch):
    _pynput(monkeypatch)
    import tutor
    monkeypatch.setattr(tutor, "is_sensitive_window", lambda title: False)
    monkeypatch.setattr(desktop, "foreground", lambda: {"hwnd": 1, "pid": 3, "title": "Editor"})
    mouse = _Mouse()
    plan = validate_plan({"title": "click", "actions": [{"kind": "click", "x": 50, "y": 50}]})

    asyncio.run(DriveController().run(plan, _shot(), mouse=mouse,
        keyboard=_Keyboard(), target={"hwnd": 1, "pid": 3}))
    assert mouse.presses == ["left"] and mouse.releases == ["left"]


def test_dictation_stops_mid_transcript_when_field_changes(monkeypatch):
    _uia(monkeypatch)
    window = {"hwnd": 25, "pid": 42, "title": "Editor"}
    field = [_field()]
    monkeypatch.setattr(desktop, "foreground", lambda: dict(window))
    monkeypatch.setattr(desktop, "focused_control_identity", lambda: field[0])
    context = {**window, "field": _field()}
    typed = []
    def type_character(character):
        typed.append(character)
        field[0] = _field(runtime_id=(9, 9))
    keyboard = SimpleNamespace(type=type_character)
    with pytest.raises(desktop.DictationStopped) as failure:
        desktop.type_dictation("hello", context, lambda _: False, keyboard, lambda: False)
    assert typed == ['h']
    assert failure.value.remaining == 'ello'


def test_dictation_types_unicode_in_same_field_and_honors_stop(monkeypatch):
    _uia(monkeypatch)
    window = {"hwnd": 25, "pid": 42, "title": "Editor"}
    monkeypatch.setattr(desktop, "foreground", lambda: dict(window))
    monkeypatch.setattr(desktop, "focused_control_identity", lambda: _field())
    context = {**window, "field": _field()}
    typed = []
    desktop.type_dictation("नमस्ते", context, lambda _: False,
                           SimpleNamespace(type=typed.append), lambda: False)
    assert ''.join(typed) == "नमस्ते"
    typed.clear()
    with pytest.raises(desktop.DictationStopped) as failure:
        desktop.type_dictation("hello", context, lambda _: False,
            SimpleNamespace(type=typed.append), lambda: bool(typed))
    assert typed == ['h'] and failure.value.remaining == 'ello'


@pytest.mark.parametrize('approved', [False, True])
def test_drive_approval_claims_only_exact_reviewed_plan(approved):
    from companion_manager import CompanionManager
    reviewed, replacement = object(), object()
    ran = []
    async def run(*args):
        ran.append(args)
    manager = SimpleNamespace(_pending_drive=replacement, _run_drive=run)
    asyncio.run(CompanionManager._approve_drive(manager, approved, reviewed))
    assert manager._pending_drive is replacement and ran == []
    pending = ('plan', 'screen', 'created', 'target')
    manager._pending_drive = pending
    asyncio.run(CompanionManager._approve_drive(manager, approved, pending))
    assert manager._pending_drive is None
    assert ran == ([pending] if approved else [])


def test_drive_review_passes_snapshot_even_if_replaced_during_restore(monkeypatch):
    import ast
    from pathlib import Path
    original = (validate_plan({'title': 'Reviewed', 'actions': [{'kind': 'wait', 'seconds': 0}]}),
                None, 0, {'hwnd': 1, 'pid': 1})
    replacement = object()
    received = []
    manager = SimpleNamespace(_pending_drive=original,
        approve_drive=lambda approved, pending: received.append((approved, pending)))
    tree = ast.parse((Path(__file__).resolve().parents[1] / 'main.py').read_text(encoding='utf-8'))
    handler = next(node for node in ast.walk(tree)
                   if isinstance(node, ast.FunctionDef) and node.name == '_review_drive')
    namespace = {'manager': manager, 'panel': None,
        '_confirm_action': lambda *args: True,
        'tray': SimpleNamespace(show_notification=lambda *args: None),
        'restore': lambda context: setattr(manager, '_pending_drive', replacement),
        'foreground': lambda: {'hwnd': 1, 'pid': 1}}
    exec(compile(ast.Module(body=[handler], type_ignores=[]), 'main.py', 'exec'), namespace)
    namespace['_review_drive']({'title': original[0].title, 'actions': list(original[0].actions)})
    assert received == [(True, original)]
