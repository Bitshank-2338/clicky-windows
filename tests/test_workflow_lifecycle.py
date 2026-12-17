from types import SimpleNamespace
from unittest.mock import Mock

import pytest


@pytest.mark.parametrize('fail_keyboard', [False, True])
def test_workflow_start_reuses_active_hooks_and_cleans_up_partial_start(monkeypatch, fail_keyboard):
    import pynput.mouse
    import pynput.keyboard
    from tutor_features.workflow_capture import WorkflowCapture
    mouse = SimpleNamespace(start=Mock(), stop=Mock())
    keyboard = SimpleNamespace(start=Mock(side_effect=OSError('blocked') if fail_keyboard else None), stop=Mock())
    make_mouse, make_keyboard = Mock(return_value=mouse), Mock(return_value=keyboard)
    monkeypatch.setattr(pynput.mouse, 'Listener', make_mouse)
    monkeypatch.setattr(pynput.keyboard, 'Listener', make_keyboard)
    recorder = WorkflowCapture()
    assert recorder.start() is not fail_keyboard
    if fail_keyboard:
        assert not recorder.is_running
        mouse.stop.assert_called_once()
        keyboard.stop.assert_called_once()
    else:
        recorder._events.append({'kind': 'fixture'})
        assert recorder.start()
        assert len(recorder._events) == 1
        make_mouse.assert_called_once()
        make_keyboard.assert_called_once()
        assert recorder.stop() == [{'kind': 'fixture'}]
        mouse.stop.assert_called_once()
        keyboard.stop.assert_called_once()
