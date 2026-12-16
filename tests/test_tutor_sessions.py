import asyncio
import base64
import io
import json
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import companion_manager as manager_module
import tutor
from companion_manager import AppState, CompanionManager


class Signal:
    def __init__(self):
        self.values = []

    def emit(self, *args):
        self.values.append(args)


class Provider:
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []

    async def stream_response(self, **kwargs):
        self.calls.append(kwargs)
        for chunk in self.replies.pop(0):
            yield chunk


def test_target_name_extracts_control_terms_from_action_sentence():
    assert tutor.target_name("Please click the Save button, then open Settings menu") == "Save Settings"
    assert tutor.target_name("Where is the search bar?") == "search"


def test_spaced_review_asks_first_and_records_no_grade(monkeypatch):
    entry = {"id": 5, "question": "What is 2 + 2?", "answer": "4"}
    monkeypatch.setattr(manager_module.journal, "due_for_review", lambda limit: [entry])
    graded = Mock()
    monkeypatch.setattr(manager_module.journal, "mark_reviewed", graded)
    replies = []

    async def reply(message):
        replies.append(message)

    manager = SimpleNamespace(_reply_local=reply)
    asyncio.run(CompanionManager._spaced_review(manager))

    assert manager._pending_review is entry
    assert "What is 2 + 2?" in replies[0]
    assert "Answer: 4" not in replies[0]
    graded.assert_not_called()


def test_review_attempt_is_graded_against_only_pending_card(monkeypatch):
    entry = {"id": 5, "question": "What is two squared?", "answer": "4"}
    provider = Provider([[json.dumps({"correct": True, "feedback": "Correct."})]])
    replies = []
    grades = []

    async def reply(message):
        replies.append(message)

    manager = SimpleNamespace(_pending_review=entry, _get_llm=lambda: provider,
        _current_model="fixture", _reply_local=reply)
    monkeypatch.setattr(manager_module.journal, "mark_reviewed",
                        lambda row_id, correct: grades.append((row_id, correct)))

    asyncio.run(CompanionManager._handle_pending_review(manager, "4"))

    request = provider.calls[0]
    assert request["screenshots_b64"] == [] and request["history"] == []
    assert json.loads(request["user_text"]) == {
        "question": "What is two squared?", "expected_answer": "4", "user_answer": "4"}
    assert grades == [(5, True)]
    assert manager._pending_review is None
    assert "Answer: 4" in replies[0]


def test_wrong_review_answer_can_retry_without_revealing_answer(monkeypatch):
    entry = {"id": 5, "question": "What is two squared?", "answer": "4"}
    provider = Provider([[json.dumps({"correct": False, "feedback": "Not quite."})]])
    replies = []
    grades = []

    async def reply(message):
        replies.append(message)

    manager = SimpleNamespace(_pending_review=entry, _get_llm=lambda: provider,
        _current_model=None, _reply_local=reply)
    monkeypatch.setattr(manager_module.journal, "mark_reviewed",
                        lambda row_id, correct: grades.append((row_id, correct)))

    asyncio.run(CompanionManager._handle_pending_review(manager, "five"))

    assert grades == [(5, False)]
    assert manager._pending_review is entry
    assert entry["_attempts"] == 1
    assert "show answer" in replies[0]
    assert "4" not in replies[0]


def test_wrong_review_ignores_model_feedback_that_reveals_reference(monkeypatch):
    entry = {"id": 5, "question": "What is two squared?", "answer": "4"}
    provider = Provider([[json.dumps({"correct": False, "feedback": "The answer is 4"})]])
    replies = []

    async def reply(message):
        replies.append(message)

    manager = SimpleNamespace(_pending_review=entry, _get_llm=lambda: provider,
        _current_model=None, _reply_local=reply)
    monkeypatch.setattr(manager_module.journal, "mark_reviewed", lambda *_args, **_kwargs: None)

    asyncio.run(CompanionManager._handle_pending_review(manager, "five"))

    assert replies == ["Not quite. Try again, or say 'show answer'."]


@pytest.mark.parametrize("command, expected_calls, should_reveal", [
    ("again", [], False),
    ("show answer", [], True),
    ("correct", [(5, True)], True),
    ("wrong", [(5, False)], True),
])
def test_review_commands_retry_reveal_or_explicitly_mark(monkeypatch, command, expected_calls, should_reveal):
    entry = {"id": 5, "question": "Question", "answer": "Answer"}
    replies, graded = [], []

    async def reply(message):
        replies.append(message)

    manager = SimpleNamespace(_pending_review=entry, _reply_local=reply,
        _get_llm=lambda: pytest.fail("review commands must not invoke the grader"), _current_model=None)
    monkeypatch.setattr(manager_module.journal, "mark_reviewed",
        lambda row_id, correct: graded.append((row_id, correct)))

    asyncio.run(CompanionManager._handle_pending_review(manager, command))

    assert graded == expected_calls
    assert (manager._pending_review is entry) == (command == "again")
    assert ("Answer: Answer" in replies[0]) is should_reveal


def test_malformed_review_grade_keeps_question_pending(monkeypatch):
    entry = {"id": 5, "question": "Question", "answer": "Private answer"}
    provider = Provider([["not json"]])
    replies = []

    async def reply(message):
        replies.append(message)

    manager = SimpleNamespace(_pending_review=entry, _get_llm=lambda: provider,
        _current_model=None, _reply_local=reply)
    monkeypatch.setattr(manager_module.journal, "mark_reviewed",
                        lambda *_args, **_kwargs: pytest.fail("invalid grade must not update schedule"))

    asyncio.run(CompanionManager._handle_pending_review(manager, "an attempt"))

    assert manager._pending_review is entry
    assert "Private answer" not in replies[0]
    assert "couldn't grade" in replies[0]


def test_quiz_kickoff_stores_question_in_app_history_for_next_answer(monkeypatch):
    import ai.model_registry
    monkeypatch.setattr(manager_module.cfg, 'llm_provider', lambda: 'openai')
    monkeypatch.setattr(ai.model_registry, 'cached_models', lambda _: [{'id': 'fixture', 'vision': True}])
    monkeypatch.setattr(manager_module, "active_window_title", lambda: "Editor")
    monkeypatch.setattr(manager_module, "app_key", lambda *_args, **_kwargs: "editor")
    monkeypatch.setattr(manager_module, "capture_all_screens", lambda **_: [SimpleNamespace(base64_jpeg="fresh-screen")])
    provider = Provider([["What does the Save icon do?"]])
    spoken, changes = [], []

    async def speak(text):
        spoken.append(text)

    manager = SimpleNamespace(
        _state=AppState.IDLE, _privacy_guard=False, _current_task=None, _cancel_flag=False,
        _app_memory={}, _current_model="fixture", _get_llm=lambda: provider,
        _get_tts=lambda: SimpleNamespace(speak=speak), _emit_state=changes.append,
        sig_response_chunk=Signal(), sig_response_done=Signal(), sig_error=Signal(),
    )

    asyncio.run(CompanionManager._kickoff_quiz(manager))

    assert manager._quiz_pending_question == "What does the Save icon do?"
    assert manager._app_memory["editor"][-1].content == manager._quiz_pending_question
    assert spoken == [manager._quiz_pending_question]
    assert provider.calls[0]["screenshots_b64"] == ["fresh-screen"]
    prompt = manager_module._build_system_prompt(quiz_mode=True,
        quiz_pending_question=manager._quiz_pending_question)
    assert "What does the Save icon do?" in prompt


def test_quiz_toggle_starts_once_and_clears_old_pending_state(monkeypatch):
    monkeypatch.setattr(manager_module, "set_setting", Mock())
    submitted = []
    async def kickoff():
        pass
    manager = SimpleNamespace(_quiz_mode=False, _pending_review={"id": 1},
        _quiz_pending_question="stale question", _kickoff_quiz=kickoff,
        _submit=submitted.append)

    CompanionManager.set_quiz_mode(manager, True)
    assert manager._quiz_mode and manager._pending_review is None
    assert manager._quiz_pending_question is None and len(submitted) == 1
    submitted.pop().close()

    CompanionManager.set_quiz_mode(manager, True)
    assert submitted == []
    manager._quiz_pending_question = "pending"
    CompanionManager.set_quiz_mode(manager, False)
    assert not manager._quiz_mode and manager._quiz_pending_question is None


def test_new_user_turn_preserves_pending_review_and_quiz_question():
    async def query(text):
        return text

    stops, submitted = [], []
    manager = SimpleNamespace(_guided=True, _pending_review={"id": 1},
        _quiz_pending_question="Current quiz question", _process_query=query,
        stop=lambda **kwargs: stops.append(kwargs), _submit=submitted.append)

    CompanionManager.submit_text(manager, "my answer")

    assert stops == [{"clear_sessions": False}]
    assert manager._pending_review["id"] == 1
    assert manager._quiz_pending_question == "Current quiz question"
    assert not manager._guided
    submitted.pop().close()


def test_guided_next_uses_fresh_screen_capture(monkeypatch):
    from ai.base_provider import Message
    # A clean Windows install defaults to Ollama without a model catalogue.
    # Make this fake provider explicitly vision-capable on every machine.
    from unittest.mock import AsyncMock
    monkeypatch.setattr(manager_module.cfg, "llm_provider", lambda: "ollama")
    monkeypatch.setattr(manager_module, "active_window_title", lambda: "Editor")
    monkeypatch.setattr(manager_module, "app_key", lambda *_args, **_kwargs: "editor")
    monkeypatch.setattr(manager_module.skills_pkg, "match", lambda *_args: None)
    import ai.figure_detector
    monkeypatch.setattr(ai.figure_detector, "detect_figures", lambda *_args: [])
    monkeypatch.setattr(ai.figure_detector, "figures_prompt", lambda *_args: "")
    shot = SimpleNamespace(base64_jpeg="new-screen", index=1, physical_left=0,
        physical_top=0, physical_width=800, physical_height=600, dpi_scale=1,
        logical_left=0, logical_top=0, width=800, height=600)
    captures = []

    def capture(**_kwargs):
        captures.append(shot)
        return [shot]

    monkeypatch.setattr(manager_module, "capture_all_screens", capture)
    provider = Provider([["Next step based on what is currently visible."]])
    provider.supports_images = AsyncMock(return_value=True)
    manager = SimpleNamespace(
        _current_task=None, _cancel_flag=False, _state=AppState.IDLE,
        _MAX_COMMAND_SECONDS=2.5, _guided=True, _guided_target=None,
        _pending_review=None, _desktop_context={"title": "Editor", "hwnd": 1, "pid": 2},
        _drive_context={}, _pending_drive=None, _pending_external=None, _ui_observation=None,
        _privacy_guard=False, _screens_ctx=[], _attached_images=[], _attached_docs=[],
        _figures_ctx=[], _lesson_steps=[], _lesson_step_idx=0, _quiz_mode=False,
        _web_search_enabled=False, _ocr_enabled=False, _code_mode_auto=False,
        _multilang=False, _journal_enabled=False, _app_memory={"editor": [Message("assistant", "Old step from yesterday.")]},
        _connector_catalog={}, _browser=SimpleNamespace(socket=None), _current_model=None,
        _guided_listener=None, _collab=None, _recorder=None, _get_llm=lambda: provider,
        _emit_state=lambda *_args: None, _parse_points=lambda *_args: None,
        _play_lesson=lambda *_args: asyncio.sleep(0), _stable_voice_language=lambda code: code,
        sig_turn_started=Signal(), sig_clear_drawings=Signal(), sig_response_chunk=Signal(),
        sig_response_done=Signal(), sig_error=Signal(), sig_point_hold=Signal(),
        sig_point_release=Signal(), sig_point_at=Signal(), sig_scene=Signal(),
        sig_drive_request=Signal(), sig_external_request=Signal(), sig_collab_message=Signal(),
    )

    asyncio.run(CompanionManager._process_query(manager, "next"))

    assert captures == [shot]
    call = provider.calls[0]
    assert "Review the current screen" in call["user_text"]
    assert call["screenshots_b64"] == ["new-screen"]
    assert manager._screens_ctx == [shot]


def test_clear_history_resets_pending_review_and_quiz_state(monkeypatch):
    import threading
    import session_store
    monkeypatch.setattr(session_store, "clear", Mock())
    monkeypatch.setattr("audio.playback.stop_audio", Mock())
    manager = SimpleNamespace(
        _begin_lock=threading.Lock(), _cancel_flag=False, _capture_id=1,
        _dictating=False, _wake_capture=False,
        _listener=SimpleNamespace(on_recorded_pcm=None), _live_audio=None,
        _live_stt_future=None, _state=AppState.IDLE, _request_future=None,
        _drive=SimpleNamespace(stop=Mock()), _pending_drive=None, _pending_external=None,
        _ui_observation=None, _browser=None, _guided_listener=None,
        _current_task=None, _loop=None, _tts=None,
        sig_clear_drawings=Signal(),
        _emit_state=lambda state: setattr(manager, "_state", state),
        _history=["old"], _app_memory={"editor": ["old"]}, _guided=True,
        _lesson_steps=["step"], _lesson_step_idx=1, _pending_review={"id": 5},
        _quiz_pending_question="Question", _attached_docs=[("file", "text")],
        _attached_images=["image"],
    )
    manager.stop = lambda: CompanionManager.stop(manager)
    manager.clear_attachments = lambda: CompanionManager.clear_attachments(manager)

    CompanionManager.clear_history(manager)

    assert manager._pending_review is None and manager._quiz_pending_question is None
    assert manager._history == [] and manager._app_memory == {}
    assert not manager._guided and manager._lesson_steps == [] and manager._lesson_step_idx == 0
    assert manager._attached_docs == [] and manager._attached_images == []
    assert manager.sig_clear_drawings.values == [()]


def test_drive_post_action_observation_reports_execution_without_claiming_goal_success(monkeypatch):
    from PIL import Image

    def jpeg(color):
        stream = io.BytesIO()
        Image.new("RGB", (80, 60), color).save(stream, format="JPEG")
        return base64.b64encode(stream.getvalue()).decode("ascii")

    old = jpeg("white")
    changed = jpeg("black")
    shot = SimpleNamespace(base64_jpeg=old, physical_left=0, physical_top=0,
        physical_width=80, physical_height=60)
    pre = SimpleNamespace(base64_jpeg=old, physical_left=0, physical_top=0,
        physical_width=80, physical_height=60)
    post = SimpleNamespace(base64_jpeg=changed, physical_left=0, physical_top=0,
        physical_width=80, physical_height=60)
    frames = iter(([pre], [post]))
    monkeypatch.setattr(manager_module, "capture_all_screens", lambda **_: next(frames))
    monkeypatch.setattr("desktop.foreground", lambda: {"hwnd": 1, "pid": 2, "title": "Editor"})
    import ai.ui_grounding
    observation = SimpleNamespace(elements=("Save",))
    monkeypatch.setattr(ai.ui_grounding, "capture_observation", lambda *args, **kwargs: observation)
    messages = []

    async def run(*_args, **_kwargs):
        return {"actions_completed": 2, "window_verified": True}

    manager = SimpleNamespace(
        _current_task=None, _cancel_flag=False, _state=AppState.IDLE,
        _emit_state=lambda *_args: None, _drive=SimpleNamespace(run=run),
        sig_drive_progress=SimpleNamespace(emit=messages.append), sig_error=Signal(),
    )

    asyncio.run(CompanionManager._run_drive(manager, SimpleNamespace(actions=()), shot, time.monotonic(),
        {"hwnd": 1, "pid": 2}, observation))

    assert not manager.sig_error.values, manager.sig_error.values
    assert len(messages) == 2  # running status, then the observed outcome
    assert "2 approved actions" in messages[-1]
    assert "post-action screen changed" in messages[-1]
    assert "app-level success is unverified" in messages[-1]
    assert manager._ui_observation is observation
