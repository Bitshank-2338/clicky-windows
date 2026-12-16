import asyncio
import json
import time
from types import SimpleNamespace

import pytest

import companion_manager as manager_module
from companion_manager import CompanionManager


class Signal:
    def __init__(self):
        self.values = []

    def emit(self, *value):
        self.values.append(value)


class FakeBrowser:
    def __init__(self, result):
        self.result = result
        self.calls = []
        self.socket = None

    async def command(self, operation, **arguments):
        self.calls.append((operation, arguments))
        return self.result

    def grant_upload(self, paths):
        raise AssertionError("upload path is outside this test")


class FakeProvider:
    def __init__(self, response="Done."):
        self.response = response
        self.calls = []

    def supports_images(self, model=None):
        self.calls.append(("supports_images", model))
        async def result():
            return False
        return result()

    async def stream_response(self, **kwargs):
        self.calls.append(("stream_response", kwargs))
        yield self.response


def external_manager(proposal, result=None, response="Done."):
    provider = FakeProvider(response)
    bridge = FakeBrowser(result)
    manager = SimpleNamespace(
        _pending_external=None,
        _cancel_flag=False,
        _current_task=None,
        _attached_docs=[],
        _browser=bridge,
        _app_memory={},
        _current_model=None,
        sig_external_request=Signal(),
        sig_external_result=Signal(),
        sig_response_chunk=Signal(),
        sig_response_done=Signal(),
        sig_error=Signal(),
        _get_llm=lambda: provider,
    )
    manager.external_is_current = lambda candidate: CompanionManager.external_is_current(manager, candidate)
    manager._publish_external = lambda *args: CompanionManager._publish_external(manager, *args)
    manager._browser_followup = lambda *args: CompanionManager._browser_followup(manager, *args)
    manager.run_external = lambda *args, **kwargs: CompanionManager.run_external(manager, *args, **kwargs)
    return manager, provider, bridge


def test_connected_request_is_single_use_and_rejects_mutation_and_expiry():
    async def scenario():
        proposal = {"kind": "tool", "request": {"connector": "c1", "tool": "read", "arguments": {}}}
        manager, _, _ = external_manager(proposal)
        CompanionManager._publish_external(manager, proposal, "read notes", "editor")
        assert manager.external_is_current(proposal)

        proposal["request"]["arguments"]["path"] = "changed"
        assert not manager.external_is_current(proposal)
        await CompanionManager.run_external(manager, proposal)
        assert manager._pending_external is not None

        proposal["request"]["arguments"].pop("path")
        manager._pending_external = (proposal, json.dumps(proposal, sort_keys=True), time.monotonic() - 121, "goal", "app")
        assert not manager.external_is_current(proposal)
        await CompanionManager.run_external(manager, proposal)
        assert manager._pending_external is not None
        assert manager.sig_error.values
    asyncio.run(scenario())


def test_connected_approval_consumes_pending_request_once():
    async def scenario():
        proposal = {"kind": "browser", "request": {"operation": "snapshot"}}
        result = {"snapshot": {"tabId": 7, "epoch": "fresh"}}
        manager, _, bridge = external_manager(proposal, result)
        CompanionManager._publish_external(manager, proposal, "inspect page", "browser")
        await CompanionManager.run_external(manager, proposal)
        assert bridge.calls == [("snapshot", {})]
        assert manager._pending_external is None
        # A replay of the same proposal is rejected before reaching the bridge.
        await CompanionManager.run_external(manager, proposal)
        assert bridge.calls == [("snapshot", {})]
    asyncio.run(scenario())


def test_cancelled_connected_action_is_consumed_and_never_followed_up():
    async def scenario():
        entered, blocked = asyncio.Event(), asyncio.Event()
        class BlockingBrowser(FakeBrowser):
            async def command(self, operation, **arguments):
                self.calls.append((operation, arguments))
                entered.set()
                await blocked.wait()
        proposal = {"kind": "browser", "request": {"operation": "snapshot"}}
        manager, _, _ = external_manager(proposal)
        manager._browser = BlockingBrowser({})
        CompanionManager._publish_external(manager, proposal, "inspect page", "browser")
        task = asyncio.create_task(CompanionManager.run_external(manager, proposal))
        await entered.wait()
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        assert manager._pending_external is None
        assert manager._browser.calls == [("snapshot", {})]
        assert not manager.sig_response_done.values
    asyncio.run(scenario())


def test_browser_followup_uses_fresh_result_and_next_action_waits_for_new_approval():
    async def scenario():
        fresh = {"tabId": 7, "epoch": "fresh-epoch", "elements": [{"ref": 2, "label": "Continue"}]}
        response = 'I found the next step.\n```clicky-browser\n' + json.dumps({
            "operation": "click", "tabId": 7, "epoch": "fresh-epoch", "ref": 2,
        }) + "\n```"
        proposal = {"kind": "browser", "request": {"operation": "snapshot"}}
        manager, provider, bridge = external_manager(proposal, {"snapshot": fresh}, response)
        CompanionManager._publish_external(manager, proposal, "continue the setup", "browser")
        await CompanionManager.run_external(manager, proposal)

        assert bridge.calls == [("snapshot", {})]
        assert manager.external_is_current(manager._pending_external[0])
        followup = next(args for name, args in provider.calls if name == "stream_response")
        assert followup["screenshots_b64"] == []
        assert "fresh-epoch" in followup["system_prompt"]
        assert "continue the setup" in followup["system_prompt"]
        assert manager._pending_external[0]["request"]["epoch"] == "fresh-epoch"

        # Merely proposing the next step did not execute it. It runs only after
        # the new proposal is explicitly approved via run_external.
        assert len(bridge.calls) == 1
        next_proposal = manager._pending_external[0]
        await manager.run_external(next_proposal)
        assert len(bridge.calls) == 2
    asyncio.run(scenario())


def test_grounded_drive_approval_hands_off_observation_as_fifth_item():
    async def scenario():
        calls = []
        pending = ("plan", "shot", 10.0, {"hwnd": 1, "pid": 2}, "observation")
        async def run_drive(*args):
            calls.append(args)
        manager = SimpleNamespace(_pending_drive=pending, _run_drive=run_drive)
        await CompanionManager._approve_drive(manager, True, pending)
        await CompanionManager._approve_drive(manager, True, pending)
        assert manager._pending_drive is None
        assert calls == [pending]
        assert calls[0][4] == "observation"
    asyncio.run(scenario())


def _quiet_manager(provider):
    manager = SimpleNamespace(
        _current_task=None, _cancel_flag=False, _desktop_context={"title": "Editor", "hwnd": 1, "pid": 2},
        _MAX_COMMAND_SECONDS=2.5,
        _pending_review=None,
        _drive_context={}, _pending_drive=None, _pending_external=None, _ui_observation=None,
        _privacy_guard=False, _screens_ctx=[], _attached_images=[], _attached_docs=[],
        _figures_ctx=[], _lesson_steps=[], _lesson_step_idx=0, _quiz_mode=False,
        _web_search_enabled=False, _ocr_enabled=False, _code_mode_auto=False, _multilang=False,
        _journal_enabled=False, _app_memory={}, _connector_catalog={}, _browser=SimpleNamespace(socket=None),
        _current_model=None, _guided=False, _guided_target=None, _guided_listener=None,
        _collab=None, _recorder=None, _stable_voice_language=lambda code: code,
        _get_llm=lambda: provider, _emit_state=lambda *_: None, _parse_points=lambda *_: None,
        _play_lesson=lambda *_: asyncio.sleep(0),
        sig_turn_started=Signal(), sig_clear_drawings=Signal(), sig_response_chunk=Signal(),
        sig_response_done=Signal(), sig_error=Signal(), sig_point_hold=Signal(),
        sig_point_release=Signal(), sig_point_at=Signal(), sig_drive_request=Signal(),
        sig_external_request=Signal(), sig_scene=Signal(), sig_drive_progress=Signal(),
    )
    return manager


@pytest.mark.parametrize("selected_model", [None, "picked-vision-model"], ids=["automatic", "explicit-selection"])
def test_local_ollama_ui_request_uses_text_model_and_drops_screenshot(monkeypatch, selected_model):
    from types import SimpleNamespace as NS

    provider = FakeProvider("I can see the Save button.")
    manager = _quiet_manager(provider)
    manager._current_model = selected_model
    expected_model = selected_model or "text-model"
    shot = NS(base64_jpeg="screen-bytes", physical_left=0, physical_top=0,
              physical_width=100, physical_height=100, logical_left=0, logical_top=0,
              dpi_scale=1, index=1, width=100, height=100)
    observation = NS(observation_id="obs1", elements=(NS(ref="u1", label="Save", role="Button"),),
                     prompt=lambda limit=40: "UI observation obs1: [TARGET:u1] Button: Save")
    monkeypatch.setattr(manager_module, "is_stop", lambda _: False)
    monkeypatch.setattr(manager_module, "is_locate", lambda _: False)
    monkeypatch.setattr(manager_module, "is_multistep", lambda _: False)
    monkeypatch.setattr(manager_module, "is_identity_question", lambda _: False)
    monkeypatch.setattr(manager_module, "app_key", lambda *a, **k: "editor")
    monkeypatch.setattr(manager_module.skills_pkg, "match", lambda _: None)
    monkeypatch.setattr(manager_module, "capture_all_screens", lambda **_: [shot])
    import ai.ui_grounding
    monkeypatch.setattr(ai.ui_grounding, "capture_observation", lambda *a, **k: observation)
    monkeypatch.setattr(manager_module.cfg, "llm_provider", lambda: "ollama")
    monkeypatch.setattr(manager_module.cfg, "get_ollama_model", lambda role: f"{role}-model")

    asyncio.run(CompanionManager._process_query(manager, "click the Save button"))

    assert ("supports_images", expected_model) in provider.calls
    request = next(args for name, args in provider.calls if name == "stream_response")
    assert request["model"] == expected_model
    assert request["screenshots_b64"] == []
    assert "UI observation obs1" in request["system_prompt"]


def test_text_only_quiz_uses_uia_context_without_sending_screen(monkeypatch):
    from types import SimpleNamespace as NS

    shot = NS(base64_jpeg="screen-bytes")
    observation = NS(elements=(NS(ref="u1", label="Save", role="Button"),),
                     prompt=lambda limit=40: "UI observation quiz1: [TARGET:u1] Button: Save")
    monkeypatch.setattr(manager_module, "active_window_title", lambda: "Editor")
    monkeypatch.setattr(manager_module, "capture_all_screens", lambda **_: [shot])
    monkeypatch.setattr(manager_module.cfg, "llm_provider", lambda: "lmstudio")
    monkeypatch.setattr(manager_module.cfg, "lmstudio_model", "studio-text")
    import ai.ui_grounding
    monkeypatch.setattr(ai.ui_grounding, "capture_observation", lambda *a, **k: observation)

    class LLM:
        async def supports_images(self, model=None):
            assert model == "studio-text"
            return False
        async def stream_response(self, **request):
            assert request["model"] == "studio-text"
            assert request["screenshots_b64"] == []
            assert "UI observation quiz1" in request["system_prompt"]
            assert "do not claim to see image pixels" in request["system_prompt"]
            yield "What is the Save button for?"

    manager = NS(
        _state=manager_module.AppState.IDLE, _privacy_guard=False, _current_model=None,
        _cancel_flag=False, _app_memory={}, _quiz_pending_question=None,
        _emit_state=lambda *_: None, _get_llm=lambda: LLM(),
        _get_tts=lambda: NS(speak=lambda _: asyncio.sleep(0)),
        sig_response_chunk=Signal(), sig_response_done=Signal(), sig_error=Signal(),
    )
    asyncio.run(CompanionManager._kickoff_quiz(manager))
