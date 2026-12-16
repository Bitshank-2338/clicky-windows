"""
Hybrid pointer — Clicky pointing accuracy upgrade.

The original grid-locator was inaccurate because it asked the LLM to guess
pixel coordinates from a numbered grid overlay. Vision models trained on
natural images don't have pixel-precise spatial reasoning, so they'd often
pick a neighboring cell or off-by-one row, sending Clicky's blue cursor to
the wrong button.

This module uses a three-tier resolver, each tier much more accurate than the next:

Tier 1  Windows UI Automation (UIA)     fast      accessible control bounds
          Walks the active window's bounded accessibility tree. Coverage and
          geometry depend on the application exposing useful UI Automation data.

Tier 2  Offline OCR (RapidOCR/ONNX)     local     text-based estimate
          For canvas apps where UIA gives no tree: Figma, Photoshop, games,
          older Java/Swing UIs. Runs entirely on CPU, no API calls.

  Tier 3  Vision LLM grid fallback        ~1-3 s    best effort
          Only used when UIA + OCR both whiff. Delegates to the existing
          element_locator.py — kept as a safety net.

Public API:
    find_target(query: str) -> Optional[Target]

The caller (companion_manager) treats Target as opaque — its coordinates are
physical screen pixels. Callers that draw an overlay must convert for the
target monitor's DPI and origin.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Optional, List, Tuple

log = logging.getLogger("clicky.pointer")


@dataclass
class Target:
    """A pointing estimate with coordinates in PHYSICAL screen pixels."""
    x: int                # center X
    y: int                # center Y
    bbox: Tuple[int, int, int, int]   # (left, top, right, bottom)
    label: str            # what we matched (button text, control type, etc.)
    source: str           # "uia" | "ocr" | "vision"
    confidence: float     # 0.0–1.0

    @property
    def center_xy(self) -> Tuple[int, int]:
        return (self.x, self.y)


# ──────────────────────────────────────────────────────────────────────────────
#  TIER 1 — Windows UI Automation
# ──────────────────────────────────────────────────────────────────────────────

_INTERACTIVE_TYPES = {
    # Most reliable click targets in UIA
    "Button", "Hyperlink", "MenuItem", "TabItem", "TreeItem", "ListItem",
    "RadioButton", "CheckBox", "ComboBox", "Edit", "Text",
    "Custom",  # often used by Electron / web apps
}
_VALUE_CONTROLS = {"EditControl", "DocumentControl", "PasswordBoxControl", "ComboBoxControl", "SpinnerControl"}


def _normalize(s: str) -> str:
    return re.sub(r"[^\w]+", " ", (s or "").casefold(), flags=re.UNICODE).strip()


def _score_match(query: str, element_name: str, element_type: str) -> float:
    """Fuzzy match score 0..1. Boosts:
      - exact substring match in the element name
      - interactive control types
      - whole-word match
    """
    q = _normalize(query)
    name = _normalize(element_name)
    if not q or not name:
        return 0.0
    score = 0.0
    if q == name:
        score = 1.0
    elif q in name:
        score = 0.85
    else:
        # Word overlap
        q_words = set(q.split())
        n_words = set(name.split())
        if q_words and n_words:
            overlap = len(q_words & n_words) / max(len(q_words), 1)
            score = overlap * 0.7
    if score and element_type.removesuffix("Control") in _INTERACTIVE_TYPES:
        score = min(1.0, score + 0.1)
    return score


def _find_via_uia(query: str, min_score: float = 0.5, window_handle=None) -> Optional[Target]:
    try:
        import uiautomation as auto
        with auto.UIAutomationInitializerInThread():
            return _scan_uia(query, min_score, window_handle)
    except Exception as exc:
        log.debug("UIA lookup unavailable: %s", exc)
        return None


def _scan_uia(query: str, min_score: float = 0.5, window_handle=None) -> Optional[Target]:
    """Walk the UIA tree for the foreground window + descendants, find best match."""
    try:
        import uiautomation as auto
    except ImportError:
        log.warning("uiautomation not installed — Tier 1 (UIA) disabled")
        return None

    try:
        # Get the focused (foreground) window — pointing is almost always
        # for the active app, and walking the whole desktop is slow.
        import desktop
        active = desktop.foreground()
        if window_handle is not None and int(window_handle) != int(active.get("hwnd") or 0):
            return None
        from tutor import is_sensitive_window
        if is_sensitive_window(active.get("title", "")):
            return None
        root = auto.ControlFromHandle(active["hwnd"])
        expected = (active.get("hwnd"), active.get("pid"))
    except Exception as e:
        log.debug("UIA root lookup failed: %s", e)
        return None

    best: Optional[Tuple[float, "auto.Control"]] = None
    matches = []
    # Bounded walk — UIA trees can be huge in Chrome/Electron
    queue: List[Tuple["auto.Control", int]] = [(root, 0)]
    visited = 0
    MAX_NODES = 2500
    MAX_DEPTH = 32
    import time
    deadline = time.monotonic() + 1.5

    while queue and visited < MAX_NODES and time.monotonic() < deadline:
        node, depth = queue.pop(0)
        visited += 1
        try:
            ctrl_type = node.ControlTypeName or ""
            if ctrl_type in _VALUE_CONTROLS:
                name = getattr(node, "AutomationId", "") or ""
            else:
                name = node.Name or ""
            rect = node.BoundingRectangle  # mss/uia returns Rect
        except Exception:
            continue
        # Skip off-screen / zero-size
        if not rect or rect.width() <= 0 or rect.height() <= 0:
            pass
        else:
            try:
                if (not node.IsEnabled or node.GetPropertyValue(30022)
                        or node.GetPropertyValue(30019)):
                    score = 0
                else:
                    score = _score_match(query, name, ctrl_type)
            except Exception:
                score = 0
            # Also try AutomationId and HelpText as backup match sources
            if score < 0.85:
                try:
                    aid = getattr(node, "AutomationId", "") or ""
                    if aid:
                        score = max(score, _score_match(query, aid, ctrl_type) * 0.8)
                except Exception:
                    pass
            if score >= min_score and (best is None or score > best[0]):
                best = (score, node)
            if score >= min_score:
                matches.append((score, node))

        if depth < MAX_DEPTH:
            try:
                for child in node.GetChildren():
                    queue.append((child, depth + 1))
            except Exception:
                continue

    if not best:
        log.debug("UIA: no match for %r (scanned %d nodes)", query, visited)
        return None

    # Identically named visible controls cannot be safely disambiguated by text.
    if len(matches) != 1:
        log.info("UIA: refusing %d ambiguous matches for %r", len(matches), query)
        return None
    try:
        now = desktop.foreground()
        if (now.get("hwnd"), now.get("pid")) != expected or is_sensitive_window(now.get("title", "")):
            return None
    except Exception:
        return None
    score, node = best
    r = node.BoundingRectangle
    cx = int((r.left + r.right) // 2)
    cy = int((r.top + r.bottom) // 2)
    log.info("UIA hit: %r -> %s [%s] @ (%d,%d) score=%.2f",
             query, getattr(node, "AutomationId", "") if node.ControlTypeName in _VALUE_CONTROLS else node.Name,
             node.ControlTypeName, cx, cy, score)
    label = (getattr(node, "AutomationId", "") or "Editable field") if node.ControlTypeName in _VALUE_CONTROLS else (node.Name or node.ControlTypeName)
    return Target(
        x=cx, y=cy,
        bbox=(int(r.left), int(r.top), int(r.right), int(r.bottom)),
        label=label,
        source="uia",
        confidence=score,
    )


# ──────────────────────────────────────────────────────────────────────────────
#  TIER 2 — Offline OCR (RapidOCR, ONNX)
# ──────────────────────────────────────────────────────────────────────────────

_ocr_engine = None


def _get_ocr():
    global _ocr_engine
    if _ocr_engine is None:
        try:
            from rapidocr_onnxruntime import RapidOCR
            _ocr_engine = RapidOCR()
        except ImportError:
            log.warning("rapidocr-onnxruntime not installed — Tier 2 (OCR) disabled")
            return None
        except Exception as e:
            log.warning("OCR engine init failed: %s", e)
            return None
    return _ocr_engine


def _find_via_ocr(query: str, screenshot_path: Optional[str] = None,
                  pil_image=None, min_score: float = 0.5) -> Optional[Target]:
    """Run OCR on the primary screen, fuzzy-match the query against detected text."""
    ocr = _get_ocr()
    if ocr is None:
        return None

    try:
        if pil_image is None and screenshot_path is None:
            # Capture primary screen at full resolution
            import mss
            with mss.mss() as sct:
                mon = sct.monitors[1]
                raw = sct.grab(mon)
                from PIL import Image
                pil_image = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")

        import numpy as np
        if pil_image is not None:
            img_arr = np.array(pil_image)
        else:
            img_arr = screenshot_path  # RapidOCR accepts paths directly

        result, _ = ocr(img_arr)
        if not result:
            log.debug("OCR returned no detections")
            return None

        best: Optional[Tuple[float, dict]] = None
        for det in result:
            # RapidOCR format: [bbox(4 corners), text, score]
            try:
                box, text, conf = det
            except Exception:
                continue
            if conf < 0.4:
                continue
            score = _score_match(query, text, "")
            if score >= min_score and (best is None or score > best[0]):
                # Compute bbox from 4 corners
                xs = [int(p[0]) for p in box]
                ys = [int(p[1]) for p in box]
                best = (score, {
                    "text": text,
                    "bbox": (min(xs), min(ys), max(xs), max(ys)),
                    "conf": conf,
                })

        if not best:
            log.debug("OCR: no text matched %r", query)
            return None

        score, hit = best
        l, t, r, b = hit["bbox"]
        cx, cy = (l + r) // 2, (t + b) // 2
        log.info("OCR hit: %r -> %r @ (%d,%d) score=%.2f",
                 query, hit["text"], cx, cy, score)
        return Target(
            x=cx, y=cy, bbox=hit["bbox"],
            label=hit["text"], source="ocr",
            confidence=score * hit["conf"],
        )
    except Exception as e:
        log.warning("OCR tier failed: %s", e)
        return None


# ──────────────────────────────────────────────────────────────────────────────
#  TIER 3 — Vision LLM grid fallback (delegated to existing element_locator)
# ──────────────────────────────────────────────────────────────────────────────

def _find_via_vision(query: str, screenshot, llm_provider) -> Optional[Target]:
    """Last-resort: use the grid-locator path (element_locator.py)."""
    try:
        import asyncio
        from ai.universal_locator import detect_element_universal
    except ImportError:
        log.warning("element_locator not available — Tier 3 (vision) disabled")
        return None

    try:
        coord = asyncio.run(detect_element_universal(
            llm=llm_provider, screenshot_jpeg_b64=screenshot.base64_jpeg,
            original_width=screenshot.width, original_height=screenshot.height,
            screen_index=screenshot.index, user_question=query,
            physical_width=screenshot.physical_width, physical_height=screenshot.physical_height,
            physical_left=screenshot.physical_left, physical_top=screenshot.physical_top,
            dpi_scale=screenshot.dpi_scale,
            logical_left=screenshot.logical_left, logical_top=screenshot.logical_top,
        ))
        if not coord:
            return None
        x = screenshot.physical_left + (coord.x - screenshot.logical_left) * screenshot.dpi_scale
        y = screenshot.physical_top + (coord.y - screenshot.logical_top) * screenshot.dpi_scale
        return Target(
            x=x, y=y, bbox=(x - 20, y - 20, x + 20, y + 20),
            label=query, source="vision",
            confidence=0.5,   # vision is least trustworthy
        )
    except Exception as e:
        log.warning("Vision tier failed: %s", e)
        return None


# ──────────────────────────────────────────────────────────────────────────────
#  PUBLIC API
# ──────────────────────────────────────────────────────────────────────────────

def find_target(
    query: str,
    *,
    screenshot=None,
    pil_image=None,
    llm_provider=None,
    skip_uia: bool = False,
    skip_ocr: bool = False,
    skip_vision: bool = False,
    window_handle=None,
) -> Optional[Target]:
    """Resolve a natural-language pointing query into pixel coordinates.

    Tries UIA → OCR → Vision in order. Returns the first hit with confidence
    >= the tier's threshold. Returns None if all three tiers whiff.

    Args:
        query:        what the user asked Clicky to point at (e.g. "save button",
                      "send icon", "login text field").
        screenshot:   ScreenShot object (from screen.capture) — used by vision tier.
        pil_image:    PIL.Image of the full screen — used by OCR tier. Optional;
                      OCR will capture its own if not provided.
        llm_provider: BaseLLMProvider instance — needed only for vision fallback.
        skip_*:       Force-skip a tier (for testing or perf-sensitive paths).

        Returns:
        Target with .center_xy in physical screen pixels, or None.
    """
    if not query or not query.strip():
        return None
    from tutor import target_name
    query = target_name(query)

    # Tier 1: UIA — fast, free, often perfect
    if not skip_uia:
        t = _find_via_uia(query, window_handle=window_handle)
        if t is not None and t.confidence >= 0.5:
            return t

    # Tier 2: OCR — text-based fallback for canvas apps
    if not skip_ocr:
        if pil_image is None and screenshot is not None:
            import base64, io
            from PIL import Image
            pil_image = Image.open(io.BytesIO(base64.b64decode(screenshot.base64_jpeg)))
            pil_image = pil_image.resize((screenshot.physical_width, screenshot.physical_height))
        t = _find_via_ocr(query, pil_image=pil_image)
        if t is not None and screenshot is not None:
            t.x += screenshot.physical_left
            t.y += screenshot.physical_top
            l, top, r, b = t.bbox
            t.bbox = (l + screenshot.physical_left, top + screenshot.physical_top,
                      r + screenshot.physical_left, b + screenshot.physical_top)
        if t is not None and t.confidence >= 0.5:
            return t

    # Tier 3: vision LLM grid — last resort
    if not skip_vision and screenshot is not None and llm_provider is not None:
        t = _find_via_vision(query, screenshot, llm_provider)
        if t is not None:
            return t

    log.info("All pointer tiers failed for query: %r", query)
    return None


__all__ = ["Target", "find_target"]
