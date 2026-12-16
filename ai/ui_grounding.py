"""Local, bounded UI Automation grounding for precise desktop targets."""
from __future__ import annotations

import base64
import io
import logging
import time
import uuid
from dataclasses import dataclass

log = logging.getLogger("clicky.ui_grounding")
_MAX_NODES = 2500
_MAX_DEPTH = 32
_WALK_SECONDS = 1.5
_TEXT_INPUTS = {"EditControl", "DocumentControl", "PasswordBoxControl", "ComboBoxControl", "SpinnerControl"}


@dataclass(frozen=True)
class UIElement:
    ref: str
    label: str
    role: str
    bbox: tuple[int, int, int, int]
    runtime_id: tuple[int, ...]
    source: str = "uia"
    confidence: float = 1.0


@dataclass(frozen=True)
class UIObservation:
    observation_id: str
    hwnd: int
    pid: int
    captured_at: float
    elements: tuple[UIElement, ...]
    screen_bounds: tuple[int, int, int, int] | None = None

    def prompt(self, limit: int = 40) -> str:
        """Compact candidate list; never reads or emits ValuePattern contents."""
        count = max(0, min(int(limit), 100))
        lines = [f"UI observation {self.observation_id} (refs are local to this snapshot):"]
        for element in self.elements[:count]:
            label = " ".join(element.label.split())[:100]
            lines.append(f"[TARGET:{element.ref}] {element.role}: {label} @ {element.bbox}")
        return "\n".join(lines)

    def resolve(self, ref: str) -> UIElement:
        for element in self.elements:
            if element.ref == ref:
                return element
        raise ValueError("Unknown UI target reference")


def _rect(node):
    rect = node.BoundingRectangle
    if not rect:
        return None
    box = tuple(int(getattr(rect, key)) for key in ("left", "top", "right", "bottom"))
    if box[2] <= box[0] or box[3] <= box[1]:
        return None
    return box


def _safe_state(node):
    # UIA state only. Never query ValuePattern or read text from edit fields.
    try:
        return bool(node.IsEnabled) and not bool(node.GetPropertyValue(30022)) and not bool(node.GetPropertyValue(30019))
    except Exception:
        return False


def _label(node):
    """Return an accessible label without reading an editable control's value."""
    role = node.ControlTypeName or ""
    if role in _TEXT_INPUTS:
        try:
            automation_id = (node.AutomationId or "").strip()
            if automation_id:
                return automation_id[:100]
        except Exception:
            pass
        try:
            labelled_by = node.GetPropertyValue(30018)  # UIA_LabeledBy
            if labelled_by and labelled_by.ControlTypeName not in _TEXT_INPUTS:
                label = (labelled_by.Name or "").strip()
                if label:
                    return label[:100]
        except Exception:
            pass
        return "Editable field"
    return (node.Name or "").strip()[:100]


def _walk(root, deadline):
    queue = [(root, 0)]
    seen = 0
    while queue and seen < _MAX_NODES and time.monotonic() < deadline:
        node, depth = queue.pop(0)
        seen += 1
        yield node
        if depth < _MAX_DEPTH:
            try:
                queue.extend((child, depth + 1) for child in node.GetChildren())
            except Exception:
                pass


def _foreground():
    import desktop
    current = desktop.foreground()
    hwnd, pid = int(current.get("hwnd") or 0), int(current.get("pid") or 0)
    if not hwnd or not pid:
        raise ValueError("No foreground window is available")
    from tutor import is_sensitive_window
    if is_sensitive_window(current.get("title", "")):
        raise ValueError("The foreground window is private")
    return current, hwnd, pid


def _same_window(expected_hwnd, expected_pid):
    _, hwnd, pid = _foreground()
    if (hwnd, pid) != (expected_hwnd, expected_pid):
        raise ValueError("The foreground window changed")


def _image_from_shot(shot):
    if shot is None:
        return None
    from PIL import Image
    return Image.open(io.BytesIO(base64.b64decode(shot.base64_jpeg))).convert("RGB").resize(
        (shot.physical_width, shot.physical_height))


def _ocr_elements(shot, query, starting_ref):
    if shot is None or not query:
        return []
    try:
        from ai.hybrid_pointer import _get_ocr, _score_match
        engine = _get_ocr()
        image = _image_from_shot(shot)
        if engine is None or image is None:
            return []
        import numpy as np
        rows, _ = engine(np.asarray(image))
        found = []
        for row in rows or []:
            points, text, confidence = row
            score = _score_match(query, text, "")
            if confidence < .55 or score < .5:
                continue
            xs = [float(p[0]) for p in points]
            ys = [float(p[1]) for p in points]
            box = (int(min(xs) + shot.physical_left), int(min(ys) + shot.physical_top),
                   int(max(xs) + shot.physical_left), int(max(ys) + shot.physical_top))
            if box[2] > box[0] and box[3] > box[1]:
                found.append(UIElement(f"u{starting_ref + len(found)}", str(text)[:100], "OCRText", box, (), "ocr", float(confidence)))
        return found
    except Exception as exc:
        log.debug("Local OCR grounding unavailable: %s", exc)
        return []


def physical_to_logical(x: float, y: float, shots) -> tuple[int, int]:
    """Convert physical screen pixels using the one screenshot monitor containing the point."""
    matches = [shot for shot in shots
               if shot.physical_left <= x < shot.physical_left + shot.physical_width
               and shot.physical_top <= y < shot.physical_top + shot.physical_height]
    if len(matches) != 1:
        raise ValueError("Physical point is outside the captured monitors or monitor geometry is ambiguous")
    shot = matches[0]
    scale = float(shot.dpi_scale)
    if scale <= 0:
        raise ValueError("Monitor DPI scale must be positive")
    logical_x = shot.logical_left + (x - shot.physical_left) / scale
    logical_y = shot.logical_top + (y - shot.physical_top) / scale
    return int(round(logical_x)), int(round(logical_y))


def capture_observation(query: str = "", window_handle=None, shot=None, limit: int = 40) -> UIObservation:
    """Capture safe UIA labels from the current foreground window; no network access."""
    _, hwnd, pid = _foreground()
    if window_handle is not None and int(window_handle) != hwnd:
        raise ValueError("Requested window is not the foreground window")
    try:
        import uiautomation as auto
    except ImportError as exc:
        raise RuntimeError("Windows UI Automation is unavailable") from exc
    candidates = []
    deadline = time.monotonic() + _WALK_SECONDS
    with auto.UIAutomationInitializerInThread():
        _same_window(hwnd, pid)
        root = auto.ControlFromHandle(hwnd)
        if root is None:
            raise RuntimeError("Foreground window has no UI Automation root")
        root_box = _rect(root)
        if root_box is None:
            raise RuntimeError("Foreground window has no visible bounds")
        for node in _walk(root, deadline):
            if node is root:
                continue
            try:
                if not _safe_state(node):
                    continue
                box = _rect(node)
                if box is None or box[0] < root_box[0] or box[1] < root_box[1] or box[2] > root_box[2] or box[3] > root_box[3]:
                    continue
                label = _label(node)
                role = (node.ControlTypeName or "").removesuffix("Control")
                rid = tuple(int(value) for value in node.GetRuntimeId())
                if label and role and rid:
                    candidates.append((label, role, box, rid))
            except Exception:
                continue
        _same_window(hwnd, pid)

    from ai.hybrid_pointer import _normalize
    q = _normalize(query)
    candidates = [item for item in candidates if not q or q in _normalize(item[0]) or
                  bool(set(q.split()) & set(_normalize(item[0]).split()))]
    candidates.sort(key=lambda item: (0 if q and q in _normalize(item[0]) else 1, item[1], item[0].casefold()))
    cap = max(0, min(int(limit), 100))
    elements = [UIElement(f"u{i + 1}", label[:100], role, box, rid)
                for i, (label, role, box, rid) in enumerate(candidates[:cap])]
    if not elements and shot is not None and query:
        elements = _ocr_elements(shot, query, 1)[:cap]
    _same_window(hwnd, pid)
    bounds = None if shot is None else (shot.physical_left, shot.physical_top,
                                         shot.physical_width, shot.physical_height)
    return UIObservation(uuid.uuid4().hex, hwnd, pid, time.time(), tuple(elements), bounds)


def _resolve_ocr_target(observation: UIObservation, target: UIElement) -> UIElement:
    """Re-read OCR text locally and require a unique, high-confidence, unmoved match."""
    bounds = observation.screen_bounds
    if not bounds or len(bounds) != 4:
        raise ValueError("The OCR target has no captured monitor identity")
    try:
        from screen.capture import capture_all_screens
        shots = capture_all_screens(privacy_guard=True)
    except Exception as exc:
        raise ValueError("The OCR target could not be rechecked on screen") from exc
    shot = next((item for item in shots if (item.physical_left, item.physical_top,
                 item.physical_width, item.physical_height) == bounds), None)
    if shot is None:
        raise ValueError("The OCR target monitor changed")
    _same_window(observation.hwnd, observation.pid)
    from ai.hybrid_pointer import _score_match
    matches = [item for item in _ocr_elements(shot, target.label, 1)
               if _score_match(target.label, item.label, "") >= .85]
    # OCR has no stable OS control identity. Require one strong text match whose
    # geometry stayed put; never silently follow a moved or duplicated label.
    if len(matches) != 1 or matches[0].confidence < .80:
        raise ValueError("The OCR target is missing or ambiguous")
    current = matches[0]
    if any(abs(a - b) > 4 for a, b in zip(current.bbox, target.bbox)):
        raise ValueError("The OCR target moved since it was observed")
    _same_window(observation.hwnd, observation.pid)
    return target


def resolve_live_target(observation: UIObservation, ref: str, max_age: float = 120) -> UIElement:
    """Revalidate window, freshness, identity and geometry against fresh UIA/OCR data."""
    target = observation.resolve(ref)
    if max_age < 0 or time.time() - observation.captured_at > max_age:
        raise ValueError("The UI observation is stale")
    _same_window(observation.hwnd, observation.pid)
    if target.role == "OCRText" and not target.runtime_id:
        return _resolve_ocr_target(observation, target)
    if not target.runtime_id:
        raise ValueError("The target has no stable UI identity")
    import uiautomation as auto
    deadline = time.monotonic() + _WALK_SECONDS
    with auto.UIAutomationInitializerInThread():
        _same_window(observation.hwnd, observation.pid)
        root = auto.ControlFromHandle(observation.hwnd)
        match = None
        for node in _walk(root, deadline):
            try:
                if tuple(int(value) for value in node.GetRuntimeId()) == target.runtime_id:
                    match = node
                    break
            except Exception:
                continue
        if match is None or not _safe_state(match):
            raise ValueError("The target is no longer available")
        try:
            label, role, box = _label(match), (match.ControlTypeName or "").removesuffix("Control"), _rect(match)
        except Exception as exc:
            raise ValueError("The target is no longer available") from exc
        if (label[:100] != target.label or role != target.role or box != target.bbox):
            raise ValueError("The target changed since it was observed")
        _same_window(observation.hwnd, observation.pid)
    return target


__all__ = ["UIElement", "UIObservation", "capture_observation", "resolve_live_target", "physical_to_logical"]
