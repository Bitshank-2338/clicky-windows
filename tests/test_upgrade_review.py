import asyncio
import base64
import io
from types import SimpleNamespace

import pytest
from PIL import Image


def _jpeg(width=24, height=24):
    image = Image.new("RGB", (width, height), "white")
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG")
    return base64.b64encode(buffer.getvalue()).decode("ascii")


@pytest.mark.parametrize("origins, expected", [
    ((None, None), (-1853, -1030)),
    ((-1280, -720), (-1213, -670)),
])
def test_universal_locator_uses_logical_monitor_origin(monkeypatch, origins, expected):
    import ai.universal_locator as locator

    # First stage chooses cell 1; second stage falls back to that cell's center.
    calls = iter((1, None))
    async def cell(*args, **kwargs):
        return next(calls)
    monkeypatch.setattr(locator, "_ask_grid_pick", cell)
    args = dict(llm=object(), screenshot_jpeg_b64=_jpeg(1200, 600),
        original_width=1200, original_height=600, screen_index=2,
        user_question="target", physical_width=2400, physical_height=1200,
        physical_left=-1920, physical_top=-1080, dpi_scale=1.5)
    if origins[0] is not None:
        args.update(logical_left=origins[0], logical_top=origins[1])

    found = asyncio.run(locator.detect_element_universal(**args))

    assert (found.x, found.y) == expected
    assert found.screen_index == 2


@pytest.mark.parametrize("origins, expected", [
    ((None, None), (-1120, -680)),
    ((-1280, -720), (-480, -320)),
])
def test_computer_use_locator_uses_logical_monitor_origin(monkeypatch, origins, expected):
    import ai.element_locator as locator
    monkeypatch.setattr(locator, "is_available", lambda: True)
    monkeypatch.setattr(locator.cfg, "anthropic_api_key", "test-key")

    class Response:
        status_code = 200
        def json(self):
            return {"content": [{"type": "tool_use", "input": {"coordinate": [512, 384]}}]}

    class Client:
        def __init__(self, **kwargs): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass
        async def post(self, *args, **kwargs): return Response()

    monkeypatch.setattr(locator.httpx, "AsyncClient", Client)
    args = dict(screenshot_jpeg_b64=_jpeg(), original_width=24, original_height=24,
        screen_index=2, user_question="target", physical_width=2400,
        physical_height=1200, physical_left=-1920, physical_top=-1080,
        dpi_scale=1.5)
    if origins[0] is not None:
        args.update(logical_left=origins[0], logical_top=origins[1])

    found = asyncio.run(locator.detect_element(**args))

    assert (found.x, found.y) == expected
    assert found.screen_index == 2
