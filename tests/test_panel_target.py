import os

import pytest

import desktop


def test_typed_screen_request_restores_previous_app_and_checks_process(monkeypatch):
    previous = {'hwnd': 20, 'pid': 99, 'title': 'Editor'}
    current = {'hwnd': 10, 'pid': os.getpid(), 'title': 'Clicky'}
    calls = []
    monkeypatch.setattr(desktop, 'foreground', lambda: dict(current))
    def restore(value):
        calls.append(value)
        current.update(previous)
    monkeypatch.setattr(desktop, 'restore', restore)
    assert desktop.query_target(previous) == previous
    assert calls == [previous]
    current.update(hwnd=10, pid=os.getpid())
    monkeypatch.setattr(desktop, 'restore', lambda _: current.update(hwnd=20, pid=100))
    with pytest.raises(OSError, match='changed'):
        desktop.query_target(previous)


def test_typed_request_uses_current_app_and_refuses_missing_previous_app(monkeypatch):
    current = {'hwnd': 20, 'pid': 99, 'title': 'Editor'}
    monkeypatch.setattr(desktop, 'foreground', lambda: dict(current))
    monkeypatch.setattr(desktop, 'restore', lambda _: pytest.fail('Do not switch an already focused app'))
    assert desktop.query_target({'hwnd': 30, 'pid': 88}) == current
    current.update(pid=os.getpid())
    with pytest.raises(OSError, match='Select the app'):
        desktop.query_target({})


def test_action_approval_displays_markup_literally_and_defaults_to_no(qt_app, monkeypatch):
    from PyQt6.QtWidgets import QMessageBox
    from PyQt6.QtCore import Qt
    from main import _confirm_action
    label = '<b>Save</b><style>p {color:white}</style>'
    def inspect(box):
        assert box.textFormat() == Qt.TextFormat.PlainText
        assert box.text() == label
        assert box.standardButton(box.defaultButton()) == QMessageBox.StandardButton.No
        return QMessageBox.StandardButton.No
    monkeypatch.setattr(QMessageBox, 'exec', inspect)
    assert not _confirm_action(None, 'Review', label)
