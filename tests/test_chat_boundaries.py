import asyncio
import json
from pathlib import Path

import pytest


@pytest.mark.parametrize("provider", ["ollama", "lmstudio"])
def test_saved_anthropic_key_does_not_enable_computer_use(monkeypatch, provider):
    import companion_manager as manager_module
    monkeypatch.setattr(manager_module.cfg, "llm_provider", lambda: provider)
    monkeypatch.setattr(manager_module.cfg, "anthropic_api_key", "saved-test-key")
    monkeypatch.setattr("ai.element_locator.is_available", lambda: True)
    assert not manager_module._computer_use_available()


def test_claude_can_use_computer_use(monkeypatch):
    import companion_manager as manager_module
    import ai.element_locator as locator
    monkeypatch.setattr(manager_module.cfg, "llm_provider", lambda: "claude")
    monkeypatch.setattr(manager_module.cfg, "anthropic_api_key", "saved-test-key")
    monkeypatch.setattr(locator, "_unavailable_until", 0)
    assert locator.is_available()
    assert manager_module._computer_use_available()


def test_claude_direct_locator_keeps_computer_use_path(monkeypatch):
    import base64
    import io
    from PIL import Image
    import ai.element_locator as locator

    monkeypatch.setattr(locator.cfg, "llm_provider", lambda: "claude")
    monkeypatch.setattr(locator.cfg, "anthropic_api_key", "saved-test-key")
    monkeypatch.setattr(locator, "_unavailable_until", 0)
    observed = {}
    class Response:
        status_code = 200
        def json(self):
            return {"content": [{"type": "tool_use", "input": {"coordinate": [512, 384]}}]}
    class Client:
        def __init__(self, **kwargs):
            pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            pass
        async def post(self, url, *, json, headers):
            observed["url"] = url
            observed["headers"] = headers
            observed["body"] = json
            return Response()
    monkeypatch.setattr(locator.httpx, "AsyncClient", Client)
    image = Image.new("RGB", (24, 24), "blue")
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG")
    result = asyncio.run(locator.detect_element(
        screenshot_jpeg_b64=base64.b64encode(buffer.getvalue()).decode("ascii"),
        original_width=24, original_height=24, screen_index=0, user_question="locate",
    ))
    assert result is not None
    assert observed["url"] == locator._API_URL
    assert observed["headers"]["x-api-key"] == "saved-test-key"


@pytest.mark.parametrize("provider", ["ollama", "lmstudio"])
def test_direct_computer_use_locator_refuses_other_providers(monkeypatch, provider):
    import companion_manager as manager_module
    import ai.element_locator as locator

    monkeypatch.setattr(manager_module.cfg, "llm_provider", lambda: provider)
    monkeypatch.setattr(manager_module.cfg, "anthropic_api_key", "saved-test-key")
    assert not locator.is_available()
    result = asyncio.run(locator.detect_element(
        screenshot_jpeg_b64="not-decoded-because-the-provider-is-local",
        original_width=1, original_height=1, screen_index=0, user_question="locate",
    ))
    assert result is None


@pytest.mark.parametrize("provider", ["ollama", "lmstudio"])
@pytest.mark.parametrize("image_capable", [True, False], ids=["vision", "text-or-unknown"])
def test_local_pointing_uses_universal_locator_only_for_confirmed_vision(monkeypatch, qt_app, provider, image_capable):
    import threading
    from types import SimpleNamespace
    import companion_manager as module
    import ai.element_locator as element_locator
    import ai.hybrid_pointer as hybrid_pointer
    import ai.universal_locator as universal_locator

    monkeypatch.setattr(module.skills_pkg, "load_all", lambda: [])
    monkeypatch.setattr(module, "active_window_title", lambda: "Test editor")
    monkeypatch.setattr(module.cfg, "llm_provider", lambda: provider)
    monkeypatch.setattr(module.cfg, "anthropic_api_key", "saved-test-key")
    shot = SimpleNamespace(base64_jpeg="dummy", width=100, height=100,
                           physical_width=100, physical_height=100,
                           physical_left=0, physical_top=0, dpi_scale=1,
                           logical_left=0, logical_top=0, index=0)
    monkeypatch.setattr(module, "capture_all_screens", lambda **kwargs: [shot])
    monkeypatch.setattr(hybrid_pointer, "find_target", lambda *args, **kwargs: None)
    monkeypatch.setattr("ai.ui_grounding.capture_observation", lambda *args, **kwargs: None)
    calls = []
    async def universal(**kwargs):
        calls.append(kwargs["llm"])
        return SimpleNamespace(x=20, y=30, screen_index=0)
    async def anthropic_sink(**kwargs):
        raise AssertionError("local provider screenshot reached Anthropic")
    monkeypatch.setattr(universal_locator, "detect_element_universal", universal)
    monkeypatch.setattr(element_locator, "detect_element", anthropic_sink)

    class LLM:
        async def supports_images(self, model=None):
            return image_capable
        async def stream_response(self, **kwargs):
            assert kwargs["screenshots_b64"] == (["dummy"] if image_capable else [])
            yield "I found the Save button."
    class TTS:
        async def speak(self, text):
            pass
    manager = module.CompanionManager()
    manager._journal_enabled = False
    llm = LLM()
    manager._get_llm = lambda: llm
    manager._get_tts = lambda: TTS()
    try:
        asyncio.run_coroutine_threadsafe(manager._process_query("Where is the Save button?"), manager._loop).result(15)
        assert calls == ([llm] if image_capable else [])
    finally:
        manager.shutdown()
        manager._thread.join(timeout=5)


def test_new_chat_clears_attachments_and_connected_results(monkeypatch):
    import companion_manager as manager_module
    from types import SimpleNamespace
    import session_store

    manager = SimpleNamespace(
        stop=lambda: None,
        _attached_docs=[("connected-result.txt", "tool output")],
        _attached_images=["image-data"],
        _history=["old"], _app_memory={"app": ["old"]}, _guided=True,
        _lesson_steps=["step"], _lesson_step_idx=1,
    )
    manager.clear_attachments = lambda: manager_module.CompanionManager.clear_attachments(manager)
    monkeypatch.setattr(session_store, "clear", lambda: None)
    manager_module.CompanionManager.clear_history(manager)
    assert manager._attached_docs == [] and manager._attached_images == []
    assert manager._app_memory == {}
    assert manager._history == [] and not manager._guided
    assert manager._lesson_steps == [] and manager._lesson_step_idx == 0


def test_followup_does_not_clear_attachments(monkeypatch, qt_app):
    import companion_manager as module

    monkeypatch.setattr(module.skills_pkg, "load_all", lambda: [])
    monkeypatch.setattr(module, "active_window_title", lambda: "Test editor")
    class LLM:
        async def stream_response(self, **kwargs):
            yield "Follow-up answer."
    class TTS:
        async def speak(self, text):
            pass
    manager = module.CompanionManager()
    manager._journal_enabled = False
    manager._get_llm = lambda: LLM()
    manager._get_tts = lambda: TTS()
    manager._attached_docs = [("notes.txt", "still attached")]
    manager._attached_images = ["image-data"]
    try:
        asyncio.run_coroutine_threadsafe(manager._process_query("Who is Ada Lovelace?"), manager._loop).result(10)
        asyncio.run_coroutine_threadsafe(manager._process_query("Who is Grace Hopper?"), manager._loop).result(10)
        assert manager._attached_docs == [("notes.txt", "still attached")]
        assert manager._attached_images == ["image-data"]
    finally:
        manager.shutdown()
        manager._thread.join(timeout=5)


def test_sketch_retains_only_its_scene_narration(qt_app, monkeypatch, tmp_path):
    from drawing import example_scene
    from PyQt6.QtWidgets import QFileDialog
    from ui.drawing_board import DrawingBoard

    first = {**example_scene(), "narration": "First lesson narration."}
    second = {**example_scene(), "narration": "Second lesson narration."}
    board_a, board_b = DrawingBoard(first), DrawingBoard(second)
    board_a.set_caption("An unrelated later conversation.")
    board_b.set_caption("Another unrelated caption.")
    assert board_a.canvas.scene["narration"] == "First lesson narration."
    assert board_b.canvas.scene["narration"] == "Second lesson narration."

    emitted = []
    board_a.narrate.connect(emitted.append)
    board_a.replay()
    assert emitted == ["First lesson narration."]

    path = tmp_path / "lesson.clicky.json"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: (str(path), ""))
    board_a.save()
    assert json.loads(path.read_text(encoding="utf-8"))["narration"] == "First lesson narration."

    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *args: (str(path), ""))
    board_b.open()
    assert board_b.canvas.scene["narration"] == "First lesson narration."
    assert board_b.caption.text() == "First lesson narration."
    board_a.close()
    board_b.close()


def test_scene_gets_full_answer_narration_even_when_block_is_late(monkeypatch, qt_app):
    import threading
    import companion_manager as module
    from drawing import example_scene

    monkeypatch.setattr(module.skills_pkg, "load_all", lambda: [])
    monkeypatch.setattr(module, "active_window_title", lambda: "Test editor")
    spoken = threading.Event()
    first = "The first explanation is spoken early."
    second = "The complete ending belongs to this scene."

    class LLM:
        async def stream_response(self, **kwargs):
            yield first
            await asyncio.to_thread(spoken.wait, 5)
            yield "\n" + second + "\n```clicky-scene\n" + json.dumps(example_scene()) + "\n```"

    class TTS:
        async def speak(self, text):
            spoken.set()

    manager = module.CompanionManager()
    manager._journal_enabled = False
    manager._get_llm = lambda: LLM()
    manager._get_tts = lambda: TTS()
    scenes = []
    manager.sig_scene.connect(scenes.append)
    try:
        manager.submit_text("Who is Ada Lovelace?")
        for _ in range(100):
            if scenes:
                break
            qt_app.processEvents()
            threading.Event().wait(0.05)
        assert scenes
        assert scenes[0]["narration"] == first + " " + second
    finally:
        manager.shutdown()
        manager._thread.join(timeout=5)
