from unittest.mock import Mock

import pytest


def test_model_picker_removes_missing_ollama_default_and_never_sends_display_label(qt_app, monkeypatch):
    import ui.panel as module
    monkeypatch.setattr(module.cfg, 'llm_provider', lambda: 'ollama')
    monkeypatch.setattr(module.cfg, 'get_ollama_model', lambda _kind: 'missing:old')
    panel = module.CompanionPanel()
    emitted = []
    panel.on_model_changed.connect(emitted.append)
    try:
        panel.set_ollama_models({'vision': ['installed:vision'], 'text': ['installed:text']})
        assert [panel._model_combo.itemData(i) for i in range(panel._model_combo.count())] == ['installed:vision', 'installed:text']
        assert emitted[-1] == 'installed:vision'
        panel.set_ollama_models({'vision': [], 'text': []})
        assert panel._model_combo.count() == 0 and emitted[-1] == ''
    finally:
        panel.close()
        panel.deleteLater()


def test_companion_panel_keeps_enter_submission_without_action_buttons(qt_app):
    from PyQt6.QtCore import Qt
    from PyQt6.QtTest import QTest
    from PyQt6.QtWidgets import QComboBox, QPushButton
    from ui.panel import CompanionPanel

    panel = CompanionPanel()
    submitted = []
    ptt = []
    panel.on_text_submitted.connect(submitted.append)
    panel.on_push_to_talk_pressed.connect(lambda: ptt.append('pressed'))
    panel.on_push_to_talk_released.connect(lambda: ptt.append('released'))
    try:
        labels = {button.text() for button in panel.findChildren(QPushButton)}
        assert labels.isdisjoint({'Send', 'Stop', 'New', 'Settings', 'Work & routines', 'Sketch'})
        assert panel._ptt_btn.text().startswith('Hold ')
        assert panel.findChildren(QComboBox) == [panel._model_combo]
        panel._composer.setText('  keep using Enter  ')
        QTest.keyClick(panel._composer, Qt.Key.Key_Return)
        assert submitted == ['keep using Enter']
        panel.show()
        QTest.mousePress(panel._ptt_btn, Qt.MouseButton.LeftButton)
        assert ptt == ['pressed']
        QTest.mouseRelease(panel._ptt_btn, Qt.MouseButton.LeftButton)
        assert ptt == ['pressed', 'released']
    finally:
        panel.close()
        panel.deleteLater()


def test_empty_copilot_catalogue_has_no_invented_free_model(qt_app, monkeypatch):
    import ui.panel as module
    import ai.github_copilot_provider as provider
    monkeypatch.setattr(module.cfg, 'llm_provider', lambda: 'copilot')
    monkeypatch.setattr(provider, 'sorted_model_ids', lambda: [])
    assert module._copilot_model_choices() == []
    panel = module.CompanionPanel()
    try:
        assert panel._model_combo.count() == 0
    finally:
        panel.close()
        panel.deleteLater()


def test_cloud_fallback_is_labelled_unverified_and_lmstudio_uses_its_own_model(qt_app, monkeypatch):
    import ui.panel as module
    import ai.model_registry as registry
    monkeypatch.setattr(module.cfg, 'llm_provider', lambda: 'openai')
    monkeypatch.setattr(registry, 'cached_models', lambda _: [{'id': 'fixture-model', 'vision': True, 'availability': 'unverified'}])
    monkeypatch.setattr(module.cfg, 'lmstudio_model', '')
    panel = module.CompanionPanel()
    emitted = []
    panel.on_model_changed.connect(emitted.append)
    try:
        assert 'availability not checked' in panel._model_combo.itemText(0)
        panel._set_models_for('lmstudio')
        assert panel._model_combo.count() == 1
        assert panel._model_combo.itemData(0) == '' and emitted[-1] == ''
        assert 'LM Studio' in panel._model_combo.itemText(0)
    finally:
        panel.close()
        panel.deleteLater()


@pytest.mark.parametrize('configured_model, expected_count, expected_value', [
    ('vendor/custom-chat', 1, 'vendor/custom-chat'),
    ('', 1, ''),
])
def test_custom_openai_compatible_server_picker_never_shows_public_models(
        qt_app, monkeypatch, configured_model, expected_count, expected_value):
    import ui.panel as module
    import ai.model_registry as registry
    monkeypatch.setattr(module.cfg, 'llm_provider', lambda: 'openai')
    monkeypatch.setattr(module.cfg, 'openai_base_url', 'http://local-compatible/v1')
    monkeypatch.setattr(module.cfg, 'openai_default_model', configured_model)
    monkeypatch.setattr(registry, 'cached_models', lambda _: pytest.fail('custom server must not use OpenAI catalogue'))
    panel = module.CompanionPanel()
    try:
        assert panel._model_combo.count() == expected_count
        assert panel._model_combo.itemData(0) == expected_value
        assert 'gpt-' not in panel._model_combo.itemText(0).lower()
        if not configured_model:
            assert 'OPENAI_DEFAULT_MODEL' in panel._model_combo.itemText(0)
    finally:
        panel.close()
        panel.deleteLater()


def test_changing_voice_provider_loads_that_providers_own_voice(qt_app, monkeypatch):
    from storage import set_setting
    from ui.settings_window import SettingsWindow
    set_setting('tts_provider', 'sapi')
    set_setting('voice', 'Installed Windows voice')
    set_setting('voice_edge_tts', 'en-US-AvaNeural')
    monkeypatch.setattr(SettingsWindow, 'refresh_microphones', lambda _: None)
    window = SettingsWindow(Mock())
    try:
        assert window.voice_name.text() == 'Installed Windows voice'
        window.provider.setCurrentIndex(window.provider.findData('edge_tts'))
        assert window.voice_name.text() == 'en-US-AvaNeural'
        window.provider.setCurrentIndex(window.provider.findData('sapi'))
        assert window.voice_name.text() == 'Installed Windows voice'
    finally:
        window.close()
        window.deleteLater()


def test_voice_settings_expose_and_persist_local_speech_cleanup(qt_app, monkeypatch):
    from storage import set_setting, setting
    from ui.settings_window import SettingsWindow
    set_setting('tts_provider', 'sapi')
    set_setting('speech_cleanup', True)
    monkeypatch.setattr(SettingsWindow, 'refresh_microphones', lambda _: None)
    window = SettingsWindow(Mock())
    window.apply = lambda callback: callback()
    try:
        assert window.speech_cleanup.isChecked()
        window.speech_cleanup.setChecked(False)
        window.save_voice()
        assert setting('speech_cleanup') is False
    finally:
        window.close()
        window.deleteLater()


@pytest.mark.parametrize('shape', [
    {'kind': 'text', 'x': 0, 'y': 0},
    {'kind': 'text', 'x': 0, 'y': 0, 'text': 42},
    {'kind': 'text', 'x': 0, 'y': 0, 'text': ' '},
])
def test_bad_overlay_text_is_rejected_before_paint(shape):
    from ui.overlay import _validated_shape
    assert _validated_shape(shape) is None


def test_unlabelled_circle_is_not_dropped():
    from ui.overlay import _validated_shape
    assert _validated_shape({'kind': 'circle', 'x': 100, 'y': 100, 'r': 20, 'label': ''}) is not None


def test_malformed_graph_has_a_handled_validation_error():
    from drawing import validate_scene
    with pytest.raises(ValueError, match='syntax'):
        validate_scene({'version': 1, 'title': 'Test', 'objects': [{'kind': 'graph', 'x': 0, 'y': 0, 'w': 100, 'h': 100, 'expression': 'x +'}]})


def test_scene_retains_square_geometry_and_graph_sampling_is_not_repeated(qt_app, monkeypatch):
    from PyQt6.QtGui import QImage, QPainter
    from ui.drawing_board import SketchCanvas
    import ui.scene_renderer as renderer
    scene = {'version': 1, 'title': 'Circle', 'objects': [{'kind': 'circle', 'x': 500, 'y': 500, 'r': 100, 'color': 'red'}]}
    canvas = SketchCanvas(scene)
    canvas.resize(1000, 500)
    image = canvas.grab().toImage()
    pixels = [(x, y) for x in range(image.width()) for y in range(image.height()) if image.pixelColor(x, y).red() > 180 and image.pixelColor(x, y).green() < 160]
    xs, ys = zip(*pixels)
    assert abs((max(xs) - min(xs)) - (max(ys) - min(ys))) <= 2
    canvas.close()
    canvas.deleteLater()
    renderer._graph_samples.cache_clear()
    original = renderer.expression
    compute = Mock(side_effect=original)
    monkeypatch.setattr(renderer, 'expression', compute)
    graph = {'objects': [{'kind': 'graph', 'x': 10, 'y': 10, 'w': 100, 'h': 100, 'expression': 'x*x'}]}
    target = QImage(1000, 1000, QImage.Format.Format_ARGB32_Premultiplied)
    painter = QPainter(target)
    try:
        renderer.paint_scene(painter, graph)
        assert compute.call_count == 161
        renderer.paint_scene(painter, graph)
        assert compute.call_count == 161
    finally:
        painter.end()
        renderer._graph_samples.cache_clear()
