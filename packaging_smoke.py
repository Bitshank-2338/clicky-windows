"""Exercise the shipped Qt runtime without starting Clicky's background services."""
import json
import sys


def run():
    from PyQt6.QtCore import QT_VERSION_STR, qVersion
    from PyQt6.QtGui import QImage, QPainter
    from PyQt6.QtWidgets import QApplication, QLabel, QVBoxLayout, QWidget
    from drawing import example_scene
    from ui.drawing_board import SketchCanvas
    from audio.devices import open_input_stream
    from audio.tts.edge_tts_provider import EdgeTTSProvider
    from importlib.metadata import version
    from audio.enhancement import enhance_pcm16
    import soxr
    from ai.ui_grounding import UIElement, UIObservation, physical_to_logical
    from browser_bridge import validate_request
    from drive import validate_plan
    from pathlib import Path
    import time

    observation = UIObservation('smoke', 1, 1, time.monotonic(),
        (UIElement('u1', 'Save', 'ButtonControl', (0, 0, 20, 20), (1,)),))
    assert '[TARGET:u1]' in observation.prompt()
    plan = validate_plan({'title': 'Smoke', 'observation_id': 'smoke',
                          'actions': [{'kind': 'click', 'target': 'u1'}]})
    assert plan.observation_id == observation.observation_id
    validate_request('snapshot', {})
    bundle = Path(getattr(sys, '_MEIPASS', Path(__file__).resolve().parent))
    manifest = json.loads((bundle / 'browser_extension' / 'manifest.json').read_text(encoding='utf-8'))
    assert 'debugger' in manifest['permissions']
    from uiautomation import UIAutomationInitializerInThread, GetRootControl
    with UIAutomationInitializerInThread():
        assert GetRootControl() is not None

    edge_version = version('edge-tts')
    assert tuple(map(int, edge_version.split('.')[:2])) >= (7, 3), 'Edge speech needs the updated handshake'
    sample = b"\xe8\x03" * 1600
    # A source run would read the user's optional filter setting.
    if getattr(sys, "frozen", False):
        assert enhance_pcm16(sample) == sample
    soxr.ResampleStream(48000, 16000, 1, dtype="float32", quality="HQ", vr=True)

    app = QApplication.instance() or QApplication([])
    window = QWidget()
    layout = QVBoxLayout(window)
    layout.addWidget(QLabel("Clicky packaged startup check"))
    layout.addWidget(SketchCanvas(example_scene()))
    window.resize(800, 600)
    window.show()
    app.processEvents()
    image = QImage(window.size(), QImage.Format.Format_ARGB32)
    image.fill(0)
    painter = QPainter(image)
    window.render(painter)
    painter.end()
    assert not image.isNull()
    window.close()
    app.processEvents()
    from ui.overlay import CursorOverlay
    overlay = CursorOverlay()
    try:
        assert len(overlay.windows) == len(app.screens())
        if app.platformName() == 'windows':
            import ctypes
            from ctypes import wintypes
            user = ctypes.WinDLL('user32', use_last_error=True)
            user.GetWindowDisplayAffinity.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
            overlay.show()
            app.processEvents()
            for screen, surface in overlay._windows.items():
                assert surface.isVisible()
                assert surface.screen() is screen
                assert abs(surface.devicePixelRatioF() - screen.devicePixelRatio()) < .01
                affinity = wintypes.DWORD()
                assert user.GetWindowDisplayAffinity(int(surface.winId()), ctypes.byref(affinity))
                assert affinity.value == 0x11
    finally:
        overlay.close()
        app.processEvents()
    report = {"ok": True, "qt_binding": QT_VERSION_STR, "qt_runtime": qVersion(),
              "checks": ["QtWidgets import", "native window", "Sketch rendering", "audio capture import", "Edge voice import", "PCM and native resampler",
                         "UI grounding and native UI Automation", "grounded Drive schema", "browser schema and extension bundle",
                         "per-screen overlay lifecycle and Windows capture exclusion"],
              "edge_tts": edge_version,
              "soxr": version('soxr'),
              "services_started": False}
    if "--smoke-report" in sys.argv:
        from pathlib import Path
        Path(sys.argv[sys.argv.index("--smoke-report") + 1]).write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report))
    return 0
