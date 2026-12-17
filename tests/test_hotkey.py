from types import SimpleNamespace

import hotkey


def test_start_stop_are_idempotent_and_release_held(monkeypatch):
    registered, removed, callbacks = [], [], []
    monkeypatch.setattr(hotkey.keyboard, "key_to_scan_codes", lambda key: [16])
    monkeypatch.setattr(hotkey.keyboard, "hook", lambda handler: registered.append(handler) or handler)
    monkeypatch.setattr(hotkey.keyboard, "unhook", removed.append)
    monitor = hotkey.GlobalHotkeyMonitor(lambda: callbacks.append("down"), lambda: callbacks.append("up"), "q")
    assert monitor.start() and monitor.start()
    registered[0](SimpleNamespace(scan_code=17, event_type="down"))
    assert not callbacks
    registered[0](SimpleNamespace(scan_code=16, event_type="down"))
    monitor.stop()
    monitor.stop()
    assert len(registered) == 1
    assert removed == registered
    assert callbacks == ["down", "up"]


def test_binding_failure_can_retry(monkeypatch):
    from unittest.mock import Mock
    monkeypatch.setattr(hotkey.keyboard, "hook", Mock(side_effect=[OSError(), "success"]))
    monitor = hotkey.GlobalHotkeyMonitor(lambda: None, lambda: None, "ctrl+win")
    assert monitor.start() is False
    assert monitor.start() is True


def test_stop_hotkey_owns_and_releases_handle(monkeypatch):
    removed = []
    monkeypatch.setattr(hotkey.keyboard, "add_hotkey", lambda *a, **k: "esc-handle")
    monkeypatch.setattr(hotkey.keyboard, "remove_hotkey", removed.append)
    stop = hotkey.StopHotkey(lambda: None)
    assert stop.start() and stop.start()
    stop.stop(); stop.stop()
    assert removed == ["esc-handle"]


def test_hook_callback_respects_key_edges(monkeypatch):
    monkeypatch.setattr(hotkey, "_is_down", lambda *_: False)
    calls = []
    monitor = hotkey.GlobalHotkeyMonitor(lambda: calls.append("down"), lambda: calls.append("up"), "ctrl+shift")
    monitor._on_any_event(SimpleNamespace(name="ctrl", event_type="down"))
    monitor._on_any_event(SimpleNamespace(name="shift", event_type="down"))
    monitor._on_any_event(SimpleNamespace(name="ctrl", event_type="up"))
    assert calls == ["down", "up"]
