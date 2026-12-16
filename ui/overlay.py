"""
Clicky's blue buddy cursor — faithful port of the original macOS overlay.

Matches clicky-main/leanring-buddy/OverlayWindow.swift:
  - Flat solid blue equilateral triangle (#3380FF), 16×16, rotated -35°
  - Sits at (+35, +25) relative to the real cursor
  - Soft blue drop shadow (radius ~8)
  - States cross-fade in place:
      idle / speaking → triangle
      listening       → 5-bar waveform
      thinking        → rotating arc spinner
      pointing        → triangle + speech bubble ("found it!" etc.)
"""

import math
import random
import time
from typing import Optional

from PyQt6.QtWidgets import QWidget, QApplication
from PyQt6.QtCore import Qt, QTimer, QPointF, QRectF, QObject, QEvent, pyqtSignal
from PyQt6.QtGui import (
    QPainter, QColor, QPen, QBrush, QPainterPath, QCursor, QFont,
)


MODE_IDLE      = "idle"
MODE_LISTENING = "listening"
MODE_THINKING  = "thinking"
MODE_SPEAKING  = "speaking"


# Exactly matches Swift source: buddyX = swiftUIPosition.x + 35; buddyY = +25
OFFSET_X = 35
OFFSET_Y = 25

# Triangle bounding box edge (Swift: frame(width: 16, height: 16))
TRI_SIZE = 16
# Swift: .rotationEffect(.degrees(-35))
TRI_ROTATION_DEG = -35.0

# #3380FF
CURSOR_BLUE = QColor(0x33, 0x80, 0xFF)

# Teaching-annotation palette. The LLM picks colors by name; default is the
# Clicky blue. Chosen for contrast on both light and dark content.
ANNOT_COLORS = {
    "blue":   QColor(0x33, 0x80, 0xFF),
    "red":    QColor(0xFF, 0x45, 0x55),
    "green":  QColor(0x2E, 0xCC, 0x71),
    "yellow": QColor(0xFF, 0xD5, 0x4F),
    "orange": QColor(0xFF, 0x8C, 0x2E),
    "purple": QColor(0xB5, 0x6C, 0xFF),
    "white":  QColor(0xF5, 0xF7, 0xFA),
    "cyan":   QColor(0x4F, 0xD9, 0xFF),
}

# Progressive stroke animation — shapes draw at "hand speed" (px/sec), so a
# long line takes visibly longer than a short tick mark. Queued sequentially;
# the buddy cursor rides the pen tip while each stroke draws.
STROKE_SPEED_PX_S   = 420.0
SHAPE_DRAW_MIN_S    = 0.6
SHAPE_DRAW_MAX_S    = 2.2
SHAPE_GAP_SECONDS   = 0.28

_TEXT_SIZES = {"s": 12, "m": 17, "l": 26}
_DRAW_KINDS = {"line", "arrow", "poly", "rect", "circle", "underline", "angle", "text"}


def _validated_shape(shape):
    """Reject malformed annotations before they enter the animation queue."""
    if not isinstance(shape, dict) or not isinstance(shape.get("kind"), str) or shape["kind"] not in _DRAW_KINDS:
        return None
    kind = shape["kind"]
    allowed = {
        "line": {"pts"}, "arrow": {"pts"}, "poly": {"pts"},
        "rect": {"x1", "y1", "x2", "y2"},
        "circle": {"x", "y", "r", "label"},
        "underline": {"x", "y", "w"},
        "angle": {"x", "y", "s", "rot"},
        "text": {"x", "y", "text", "size"},
    }[kind] | {"kind", "color", "ttl"}
    if set(shape) - allowed:
        return None
    clean = dict(shape)
    try:
        if kind in {"line", "arrow", "poly"}:
            pts = clean.get("pts")
            minimum = 3 if kind == "poly" else 2
            if not isinstance(pts, (list, tuple)) or not minimum <= len(pts) <= 100:
                return None
            for point in pts:
                if (not isinstance(point, (list, tuple)) or len(point) != 2
                        or any(type(n) not in (int, float) or not math.isfinite(n) or abs(n) > 100000 for n in point)):
                    return None
            clean["pts"] = [tuple(point) for point in pts]
        else:
            required = {"rect": ("x1", "y1", "x2", "y2"), "circle": ("x", "y", "r"),
                        "underline": ("x", "y", "w"), "angle": ("x", "y"), "text": ("x", "y")}[kind]
            if any(key not in clean for key in required):
                return None
            for key in required:
                number = clean[key]
                if type(number) not in (int, float) or not math.isfinite(number) or abs(number) > 100000:
                    return None
        for key in ({"r"} if kind == "circle" else {"w"} if kind == "underline" else {"s"} if kind == "angle" else set()):
            if key in clean and (type(clean[key]) not in (int, float) or not math.isfinite(clean[key]) or clean[key] <= 0):
                return None
        if kind == "angle" and "rot" in clean and (type(clean["rot"]) not in (int, float) or not math.isfinite(clean["rot"])):
            return None
        if kind == "text" or kind == "circle" and "label" in clean:
            key = "text" if kind == "text" else "label"
            value = clean.get(key)
            if not isinstance(value, str) or len(value) > 500 or (kind == "text" and not value.strip()):
                return None
        if kind == "text" and clean.get("size", "m") not in _TEXT_SIZES:
            return None
        if clean.get("color", "blue") not in ANNOT_COLORS:
            return None
        ttl = clean.get("ttl")
        if ttl is not None and (type(ttl) not in (int, float) or not math.isfinite(ttl) or ttl <= 0):
            return None
    except (TypeError, ValueError, OverflowError):
        return None
    return clean


def _shape_path_pts(shape: dict):
    """(pts, closed) polyline for stroke-able shapes; None for circle/text."""
    kind = shape.get("kind")
    if kind in ("line", "arrow"):
        return list(shape["pts"]), False
    if kind == "poly":
        return list(shape["pts"]), True
    if kind == "rect":
        x1, y1, x2, y2 = shape["x1"], shape["y1"], shape["x2"], shape["y2"]
        return [(x1, y1), (x2, y1), (x2, y2), (x1, y2)], True
    if kind == "underline":
        return [(shape["x"], shape["y"]),
                (shape["x"] + shape["w"], shape["y"])], False
    if kind == "angle":
        s = shape.get("s", 22)
        rot = math.radians(shape.get("rot", 0))
        x, y = shape["x"], shape["y"]
        d1 = (math.cos(rot), math.sin(rot))
        d2 = (math.cos(rot + math.pi / 2), math.sin(rot + math.pi / 2))
        return [(x + d1[0] * s, y + d1[1] * s),
                (x + (d1[0] + d2[0]) * s, y + (d1[1] + d2[1]) * s),
                (x + d2[0] * s, y + d2[1] * s)], False
    return None, False


def _shape_length(shape: dict) -> float:
    """Approximate stroke length in logical px — drives draw duration."""
    kind = shape.get("kind")
    if kind == "circle":
        return 2 * math.pi * shape.get("r", 30)
    if kind == "text":
        return 90.0   # fixed short reveal
    pts, closed = _shape_path_pts(shape)
    if not pts or len(pts) < 2:
        return 60.0
    if closed:
        pts = pts + [pts[0]]
    return sum(math.hypot(b[0] - a[0], b[1] - a[1])
               for a, b in zip(pts, pts[1:]))


def _partial_pts(pts, closed, u):
    """First u-fraction of a polyline. Returns the drawn point list."""
    if closed and len(pts) >= 3:
        pts = list(pts) + [pts[0]]
    if len(pts) < 2:
        return list(pts)
    seg_lens = [math.hypot(b[0] - a[0], b[1] - a[1])
                for a, b in zip(pts, pts[1:])]
    total = sum(seg_lens)
    if total <= 0:
        return [pts[0]]
    budget = total * min(1.0, max(0.0, u))
    drawn = [pts[0]]
    for (a, b), L in zip(zip(pts, pts[1:]), seg_lens):
        if budget <= 0:
            break
        if L <= budget:
            drawn.append(b)
            budget -= L
        else:
            t = budget / L
            drawn.append((a[0] + (b[0] - a[0]) * t,
                          a[1] + (b[1] - a[1]) * t))
            budget = 0
    return drawn


def _stroke_tip(shape: dict, u: float):
    """Current pen-tip position of a shape at progress u — where the buddy
    hovers while 'drawing'. Returns (x, y) in logical screen coords."""
    kind = shape.get("kind")
    if kind == "circle":
        a = math.radians(90 - 360 * u)   # clockwise from 12 o'clock
        return (shape["x"] + shape["r"] * math.cos(a),
                shape["y"] - shape["r"] * math.sin(a))
    if kind == "text":
        return (shape["x"], shape["y"])
    pts, closed = _shape_path_pts(shape)
    if not pts:
        return None
    drawn = _partial_pts(pts, closed, u)
    return drawn[-1] if drawn else None

# Pointing phrases from the original
POINTER_PHRASES = (
    "right here!", "this one!", "over here!",
    "click this!", "here it is!", "found it!",
)

# Teacher-pace pointing timings (seconds)
# Flight duration scales with distance but stays slow enough to follow visually.
FLY_DURATION_MIN = 1.6
FLY_DURATION_MAX = 2.8
DWELL_SECONDS    = 4.0    # sits on the element while the LLM explains
RETURN_DURATION  = 1.4

# Pointing state machine
_PHASE_FOLLOW    = "follow"
_PHASE_FLYING    = "flying"
_PHASE_DWELLING  = "dwelling"
_PHASE_RETURNING = "returning"


def _cursor_target(cursor, screen):
    x, y = cursor.x() + OFFSET_X, cursor.y() + OFFSET_Y
    if screen is not None:
        bounds = screen.geometry()
        margin = min(TRI_SIZE + 4, max(0, (bounds.width() - 1) / 2), max(0, (bounds.height() - 3) / 2))
        left, right = bounds.left() + margin, bounds.right() - margin
        top, bottom = bounds.top() + margin, bounds.bottom() - margin - 2
        # Keep the buddy on the cursor's screen near borders and logical gaps.
        if x > right:
            x = cursor.x() - OFFSET_X
        if y > bottom:
            y = cursor.y() - OFFSET_Y
        x, y = min(max(x, left), right), min(max(y, top), bottom)
    return QPointF(x, y)


class _ScreenOverlay(QWidget):
    """A native window must stay on one screen to retain that screen's DPR."""

    def __init__(self, owner, screen):
        super().__init__()
        self._owner = owner
        self._capture_error = None
        self._protecting = False
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint
                            | Qt.WindowType.WindowStaysOnTopHint
                            | Qt.WindowType.Tool
                            | Qt.WindowType.WindowTransparentForInput)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.bind_screen(screen)

    def bind_screen(self, screen):
        self.setScreen(screen)
        geometry = screen.geometry()
        # Keep each screen's auto-hide taskbar activation edge uncovered (#4).
        geometry.setBottom(geometry.bottom() - 2)
        self.setGeometry(geometry)

    def protect_capture(self):
        if self._protecting:
            return self._capture_error is None
        self._protecting = True
        try:
            from screen.privacy import exclude_window
            exclude_window(self)
            self._capture_error = None
        except OSError as exc:
            self._capture_error = str(exc)
            self.hide()
        finally:
            self._protecting = False
        return self._capture_error is None

    def event(self, event):
        result = super().event(event)
        if (event.type() == QEvent.Type.WinIdChange and hasattr(self, '_owner')
                and self.effectiveWinId()):
            # setScreen/DPI changes can recreate the HWND and clear affinity.
            if not self.protect_capture() and self._owner._visible:
                self._owner.sig_error.emit('Could not exclude Clicky overlay from capture: ' + self._capture_error)
        return result

    def paintEvent(self, event):
        painter = QPainter(self)
        try:
            self._owner._paint_frame(painter, self.geometry())
        finally:
            painter.end()


class CursorOverlay(QObject):
    sig_error = pyqtSignal(str)

    def __init__(self):
        super().__init__(QApplication.instance())
        self._visible = False
        self._closed = False
        self._windows = {}
        self._screen_connections = {}
        self._follow_screen = None
        self._layout = None
        self._scene = None
        self._scene_overlay_geometry = None

        # Spring follow state
        self._display_pos = QPointF(0, 0)
        self._vel = QPointF(0, 0)
        self._mode: str = MODE_IDLE
        self._audio_level: float = 0.0
        self._phase: float = 0.0

        # Pointing / speech bubble
        self._locked_pos: Optional[QPointF] = None
        self._bubble_text: str = ""
        self._bubble_alpha: float = 0.0
        self._bubble_scale: float = 0.5
        self._rotation_deg: float = TRI_ROTATION_DEG

        # Bezier flight state (teacher pace)
        self._flight_phase: str = _PHASE_FOLLOW
        self._fly_start_pos = QPointF(0, 0)
        self._fly_end_pos   = QPointF(0, 0)
        self._fly_control   = QPointF(0, 0)
        self._fly_t0: float = 0.0
        self._fly_duration: float = 1.8
        self._flight_scale: float = 1.0
        self._dwell_until: float = 0.0
        # When True, dwell never expires — manager releases after TTS finishes
        self._hold_dwell: bool = False

        # Slow mode — doubles flight + dwell so Clicky feels more like a teacher
        self._slow_mode: bool = False

        # Optional highlight ring around detected element (x, y, radius)
        self._ring: Optional[tuple] = None
        self._ring_phase: float = 0.0

        # Teaching annotations — list of shape dicts the overlay paints each
        # tick. Shapes animate in sequentially (progressive strokes) and
        # persist until clear_annotations() — a lesson stays on screen while
        # the student studies it.
        self._annotations: list[dict] = []
        self._draw_queue_end: float = 0.0   # when the last queued stroke finishes
        self._last_tip = None               # pen position held between strokes

        # Thinking spinner phase
        self._spin_phase: float = 0.0

        app = QApplication.instance()
        app.screenAdded.connect(self._sync_screens)
        app.screenRemoved.connect(self._screen_removed)
        app.aboutToQuit.connect(self.close)
        self._sync_screens()

        # Seed position so we don't flash at (0, 0)
        qp = QCursor.pos()
        self._display_pos = _cursor_target(qp, QApplication.screenAt(qp))

        # 60 FPS
        self._tick_timer = QTimer(self)
        self._tick_timer.timeout.connect(self._tick)
        self._tick_timer.start(16)

        # Release bubble / pointing
        self._lock_timer = QTimer(self)
        self._lock_timer.setSingleShot(True)
        self._lock_timer.timeout.connect(self._release_lock)

    # ── Public API ────────────────────────────────────────────────────────────

    @property
    def windows(self):
        return tuple(self._windows.values())

    @property
    def primary_window(self):
        return self._windows.get(QApplication.primaryScreen())

    def show(self):
        self._visible = True
        for window in self.windows:
            self._show_window(window)

    def hide(self):
        self._visible = False
        for window in self.windows:
            window.hide()

    def close(self):
        if self._closed:
            return
        self._closed = True
        self.hide()
        self._tick_timer.stop()
        self._lock_timer.stop()
        app = QApplication.instance()
        app.screenAdded.disconnect(self._sync_screens)
        app.screenRemoved.disconnect(self._screen_removed)
        for screen in list(self._windows):
            self._remove_screen(screen)

    def update(self):
        for window in self.windows:
            window.update()

    def set_mode(self, mode: str):
        self._mode = mode

    def set_audio_level(self, rms: float):
        # Match Swift easing: eased = pow(min(rms*2.85, 1), 0.76)
        norm = max(rms - 0.008, 0.0)
        eased = min(norm * 2.85, 1.0) ** 0.76
        self._audio_level = self._audio_level * 0.55 + eased * 0.45

    def point_at(self, x: float, y: float, label: str = ""):
        """Fly to an on-screen target at teacher pace, dwell, then fly back.

        (x, y) is the EXACT pixel of the UI element in logical screen space
        (same space Qt's QCursor.pos() uses). The buddy lands with the tip of
        its triangle on that pixel — the highlight ring marks the exact spot."""
        # Buddy's tip should sit on the target pixel. The triangle is drawn
        # centred on _display_pos, so we just plant _display_pos there.
        self._locked_pos = QPointF(x, y)
        self._bubble_text = label or random.choice(POINTER_PHRASES)
        self._bubble_scale = 0.5
        self._bubble_alpha = 0.0
        # Halo ring around the actual target pixel
        self._ring = (x, y, 26.0)
        self._ring_phase = 0.0
        self._lock_timer.stop()   # dwell controlled by phase machine, not timer
        self._begin_flight(self._display_pos, self._locked_pos, _PHASE_FLYING)

    def set_slow_mode(self, enabled: bool):
        """Doubles flight + dwell duration so students can track the motion."""
        self._slow_mode = enabled

    def set_point_hold(self, hold: bool):
        """Called by manager when TTS starts (True) / ends (False).
        While held, dwell never auto-expires — the buddy stays on the element
        the entire time Clicky speaks."""
        self._hold_dwell = hold
        if hold and self._flight_phase == _PHASE_DWELLING:
            self._dwell_until = float("inf")

    def release_point(self):
        """Manager signals that TTS is done — fly buddy back to cursor now.
        Teaching drawings are NOT cleared here — they persist so the student
        can keep studying them; the manager clears them on the next query."""
        self._hold_dwell = False
        if self._flight_phase == _PHASE_DWELLING:
            self._dwell_until = 0.0   # expires this tick → triggers return
        # Fade ring on next paint
        self._ring = None

    # ── Teaching annotations ─────────────────────────────────────────────────

    def add_shape(self, shape: dict):
        """Queue a shape for progressive drawing. Logical screen coords.

        shape: {"kind": "line"|"arrow"|"circle"|"rect"|"poly"|"text"|
                        "underline"|"angle",
                ...kind-specific fields...,
                "color": palette name (optional),
                "ttl": seconds or None (None = persist until cleared)}

        Shapes animate in arrival order: each waits for the previous stroke
        to finish, like a hand drawing on a board.
        """
        shape = _validated_shape(shape)
        if shape is None:
            return False
        now = time.monotonic()
        start = max(now, self._draw_queue_end)
        shape = dict(shape)
        # Draw at hand speed — long strokes take visibly longer
        dur = _shape_length(shape) / STROKE_SPEED_PX_S
        dur = max(SHAPE_DRAW_MIN_S, min(SHAPE_DRAW_MAX_S, dur))
        shape["start"] = start
        shape["dur"] = dur
        shape.setdefault("color", "blue")
        shape.setdefault("ttl", None)
        self._draw_queue_end = start + dur + SHAPE_GAP_SECONDS
        self._annotations.append(shape)
        for window in self.windows:
            window.update()
        return True

    def show_scene(self, scene, screen=None):
        """Draw a normalized teaching scene over one monitor, without a backdrop."""
        from drawing import validate_scene
        scene = validate_scene(scene)
        screen = screen or QApplication.screenAt(QCursor.pos()) or QApplication.primaryScreen()
        if screen is None:
            return False
        geometry = screen.geometry()
        geometry.setBottom(geometry.bottom() - 2)
        self._scene = scene
        self._scene_overlay_geometry = geometry
        for window in self.windows:
            window.update()
        return True

    # Legacy single-shape helpers (kept for compatibility with old signals)
    def add_arrow(self, x1, y1, x2, y2, ttl=None):
        self.add_shape({"kind": "arrow", "pts": [(x1, y1), (x2, y2)], "ttl": ttl})

    def add_circle(self, x, y, radius=30.0, ttl=None):
        self.add_shape({"kind": "circle", "x": x, "y": y, "r": radius, "ttl": ttl})

    def add_underline(self, x, y, width, ttl=None):
        self.add_shape({"kind": "underline", "x": x, "y": y, "w": width, "ttl": ttl})

    def add_text(self, x, y, text, ttl=None):
        self.add_shape({"kind": "text", "x": x, "y": y, "text": text,
                        "size": "s", "ttl": ttl})

    def clear_annotations(self):
        self._annotations = []
        self._draw_queue_end = 0.0
        self._last_tip = None
        self._scene = None
        self._scene_overlay_geometry = None
        for window in self.windows:
            window.update()

    def _active_stroke_tip(self):
        """Pen tip of the currently-animating shape, or None. The buddy
        rides this point so Clicky visibly draws each stroke."""
        now = time.monotonic()
        active = None
        for ann in self._annotations:
            if ann["start"] <= now < ann["start"] + ann["dur"]:
                if active is None or ann["start"] > active["start"]:
                    active = ann
        if active is None:
            return None
        u = (now - active["start"]) / active["dur"]
        return _stroke_tip(active, u)

    def _begin_flight(self, start: QPointF, end: QPointF, phase: str):
        dx, dy = end.x() - start.x(), end.y() - start.y()
        dist = math.hypot(dx, dy)
        mult = 1.7 if self._slow_mode else 1.0
        # Scale duration by distance so short hops don't feel sluggish
        dur = max(FLY_DURATION_MIN, min(FLY_DURATION_MAX, FLY_DURATION_MIN + dist / 700.0))
        if phase == _PHASE_RETURNING:
            dur = RETURN_DURATION
        dur *= mult
        # Arc up over the midpoint
        mid = QPointF((start.x() + end.x()) / 2, (start.y() + end.y()) / 2)
        arc_height = min(dist * 0.22, 90.0)
        self._fly_control   = QPointF(mid.x(), mid.y() - arc_height)
        self._fly_start_pos = QPointF(start.x(), start.y())
        self._fly_end_pos   = QPointF(end.x(), end.y())
        self._fly_t0 = time.monotonic()
        self._fly_duration = dur
        self._flight_phase = phase
        self._vel = QPointF(0, 0)

    def hide_cursor(self):
        self._release_lock()
        self.set_mode(MODE_IDLE)

    # ── Internal ──────────────────────────────────────────────────────────────

    def _show_window(self, window):
        if window.protect_capture():
            window.show()
        else:
            self.sig_error.emit('Could not exclude Clicky overlay from capture: ' + window._capture_error)

    def _remove_screen(self, screen):
        window = self._windows.pop(screen)
        for signal in self._screen_connections.pop(screen):
            try:
                signal.disconnect(self._sync_screens)
            except (TypeError, RuntimeError):
                pass
        window.close()
        window.deleteLater()

    def _screen_removed(self, screen):
        self._sync_screens(removed=screen)

    def _sync_screens(self, _value=None, removed=None):
        if self._closed:
            return
        screens = [s for s in QApplication.screens() if s is not removed]
        layout = tuple((s, s.geometry().getRect(), s.devicePixelRatio()) for s in screens)
        if self._layout is not None and layout != self._layout:
            # Old targets and ink refer to the previous screen coordinate map.
            self._release_lock()
            self.clear_annotations()
            self._follow_screen = None
        self._layout = layout
        for screen in list(self._windows):
            if screen not in screens:
                self._remove_screen(screen)
        for screen in screens:
            if screen not in self._windows:
                self._windows[screen] = _ScreenOverlay(self, screen)
                signals = (screen.geometryChanged, screen.logicalDotsPerInchChanged,
                           screen.physicalDotsPerInchChanged)
                for signal in signals:
                    signal.connect(self._sync_screens)
                self._screen_connections[screen] = signals
            else:
                self._windows[screen].bind_screen(screen)
            if self._visible:
                self._show_window(self._windows[screen])

    def _release_lock(self):
        self._locked_pos = None
        self._bubble_text = ""
        self._bubble_alpha = 0.0
        self._bubble_scale = 0.5
        self._flight_phase = _PHASE_FOLLOW
        self._flight_scale = 1.0
        self._rotation_deg = TRI_ROTATION_DEG
        self._hold_dwell = False
        self._ring = None

    def _tick(self):
        qp = QCursor.pos()
        screen = QApplication.screenAt(qp)
        cursor_target = _cursor_target(qp, screen)

        # ── Pointing phase machine ──
        if self._flight_phase in (_PHASE_FLYING, _PHASE_RETURNING):
            elapsed = time.monotonic() - self._fly_t0
            lp = min(1.0, elapsed / max(0.001, self._fly_duration))
            # Smoothstep easing — gentle start and end, teacher-friendly
            t = lp * lp * (3.0 - 2.0 * lp)
            omt = 1.0 - t
            bx = omt * omt * self._fly_start_pos.x() \
                 + 2 * omt * t * self._fly_control.x() \
                 + t * t * self._fly_end_pos.x()
            by = omt * omt * self._fly_start_pos.y() \
                 + 2 * omt * t * self._fly_control.y() \
                 + t * t * self._fly_end_pos.y()
            self._display_pos = QPointF(bx, by)
            # Rotate to tangent so the triangle "leans into" the flight
            tgx = 2 * omt * (self._fly_control.x() - self._fly_start_pos.x()) \
                  + 2 * t * (self._fly_end_pos.x() - self._fly_control.x())
            tgy = 2 * omt * (self._fly_control.y() - self._fly_start_pos.y()) \
                  + 2 * t * (self._fly_end_pos.y() - self._fly_control.y())
            self._rotation_deg = math.degrees(math.atan2(tgy, tgx)) + 90.0
            # Swoop scale pulse at midpoint
            self._flight_scale = 1.0 + math.sin(lp * math.pi) * 0.25
            # Bubble eases in during the flight
            if self._flight_phase == _PHASE_FLYING:
                self._bubble_alpha = min(1.0, lp * 1.4)
                self._bubble_scale = 0.5 + lp * 0.5
            if lp >= 1.0:
                if self._flight_phase == _PHASE_FLYING:
                    self._flight_phase = _PHASE_DWELLING
                    if self._hold_dwell:
                        self._dwell_until = float("inf")
                    else:
                        mult = 1.7 if self._slow_mode else 1.0
                        self._dwell_until = time.monotonic() + DWELL_SECONDS * mult
                    self._flight_scale = 1.0
                    self._rotation_deg = TRI_ROTATION_DEG
                else:  # RETURNING
                    self._release_lock()
            self._phase += 0.10
            self.update()
            return

        if self._flight_phase == _PHASE_DWELLING:
            # Gentle breathing pulse while the LLM explains
            breathe = 1.0 + 0.05 * math.sin(self._phase * 1.4)
            self._flight_scale = breathe
            self._bubble_alpha = min(1.0, self._bubble_alpha + 0.05)
            self._bubble_scale = self._bubble_scale + (1.0 - self._bubble_scale) * 0.15
            # Stay planted on the element
            self._display_pos = QPointF(self._locked_pos.x(), self._locked_pos.y())
            if time.monotonic() >= self._dwell_until:
                self._begin_flight(self._display_pos, cursor_target, _PHASE_RETURNING)
                # Fade bubble out during return
                self._bubble_alpha = 0.0
            self._phase += 0.10
            self.update()
            return

        # ── Drawing mode: buddy rides the pen tip of the active stroke, and
        # holds at the last tip between strokes while the lesson is still
        # playing (no yo-yo back to the mouse cursor mid-lesson) ──
        tip = self._active_stroke_tip()
        if tip is not None:
            self._last_tip = tip
        elif time.monotonic() >= self._draw_queue_end + 2.5:
            self._last_tip = None   # lesson over — resume cursor follow
        hold = tip or self._last_tip
        if hold is not None:
            # Strong pull toward the pen tip — smooth but keeps up with it
            tx, ty = hold[0] + 6, hold[1] + 6
            self._display_pos = QPointF(
                self._display_pos.x() + (tx - self._display_pos.x()) * 0.45,
                self._display_pos.y() + (ty - self._display_pos.y()) * 0.45,
            )
            self._vel = QPointF(0, 0)
            self._phase += 0.10
            self.update()
            return

        # ── Normal cursor-follow spring ──
        target = cursor_target
        if screen is not self._follow_screen:
            # Mixed-DPI screen geometries can have gaps: don't spring through
            # an unpaintable gap when the cursor crosses to another monitor.
            self._follow_screen = screen
            self._display_pos = QPointF(target)
            self._vel = QPointF(0, 0)
        stiffness, damping = 0.28, 0.62

        # Spring
        ax = (target.x() - self._display_pos.x()) * stiffness
        ay = (target.y() - self._display_pos.y()) * stiffness
        self._vel = QPointF(self._vel.x() * damping + ax,
                            self._vel.y() * damping + ay)
        self._display_pos = QPointF(
            self._display_pos.x() + self._vel.x(),
            self._display_pos.y() + self._vel.y(),
        )

        self._phase += 0.10
        self._spin_phase += 0.14  # ~0.8s per rev @ 60fps matches Swift
        self._ring_phase += 0.08

        self.update()

    # ── Painting ──────────────────────────────────────────────────────────────

    def _paint_frame(self, p, geometry):
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.save()
        p.translate(-geometry.x(), -geometry.y())

        if self._scene is not None and geometry == self._scene_overlay_geometry:
            from ui.scene_renderer import paint_scene, scene_viewport
            p.save()
            left, top, scale = scene_viewport(geometry.width(), geometry.height())
            p.translate(geometry.x() + left, geometry.y() + top)
            p.scale(scale, scale)
            paint_scene(p, self._scene)
            p.restore()

        # Ring goes UNDER the buddy
        if self._ring is not None and self._flight_phase in (
            _PHASE_DWELLING, _PHASE_FLYING
        ):
            self._draw_ring(p)

        # Whiteboard annotations — drawn under the buddy too
        if self._annotations:
            self._draw_annotations(p)

        cx = self._display_pos.x()
        cy = self._display_pos.y()

        if self._mode == MODE_LISTENING:
            self._draw_waveform(p, cx, cy)
        elif self._mode == MODE_THINKING:
            self._draw_spinner(p, cx, cy)
        else:
            # idle, speaking, pointing
            self._draw_triangle(p, cx, cy)

        if self._locked_pos is not None and self._bubble_text:
            self._draw_bubble(p, cx, cy, self._bubble_text)

        p.restore()

    def _draw_annotations(self, p):
        """Render teaching shapes with progressive draw-in animation.

        Each shape animates from 0→100% over SHAPE_DRAW_SECONDS starting at
        its queued "start" time. Shapes with ttl=None persist at full alpha;
        shapes with a ttl fade out over their last 25%.
        """
        now = time.monotonic()
        keep = []
        for ann in self._annotations:
            u = (now - ann["start"]) / ann.get("dur", 0.6)
            if u <= 0:
                keep.append(ann)     # queued, not started yet
                continue
            u = min(1.0, u)

            alpha = 1.0
            ttl = ann.get("ttl")
            if ttl is not None:
                age = now - ann["start"]
                if age > ttl:
                    continue         # expired — drop
                if age > ttl * 0.75:
                    alpha = max(0.0, 1.0 - (age - ttl * 0.75) / (ttl * 0.25))
            keep.append(ann)

            col = QColor(ANNOT_COLORS.get(ann.get("color", "blue"), CURSOR_BLUE))
            col.setAlpha(int(235 * alpha))
            kind = ann["kind"]
            try:
                if kind in ("line", "arrow"):
                    self._paint_stroke_path(p, ann["pts"], False, u, col,
                                            arrow=(kind == "arrow"))
                elif kind == "poly":
                    self._paint_stroke_path(p, ann["pts"], True, u, col)
                elif kind == "rect":
                    x1, y1, x2, y2 = ann["x1"], ann["y1"], ann["x2"], ann["y2"]
                    pts = [(x1, y1), (x2, y1), (x2, y2), (x1, y2)]
                    self._paint_stroke_path(p, pts, True, u, col)
                elif kind == "circle":
                    self._paint_circle(p, ann, u, col, alpha)
                elif kind == "underline":
                    pts = [(ann["x"], ann["y"]), (ann["x"] + ann["w"], ann["y"])]
                    self._paint_stroke_path(p, pts, False, u, col)
                elif kind == "angle":
                    self._paint_angle(p, ann, u, col)
                elif kind == "text":
                    self._paint_text(p, ann, u, col, alpha)
            except Exception:
                continue   # a malformed shape must never break the paint loop
        self._annotations = keep

    def _pens(self, col, width=4.0):
        """(under, main) pen pair — dark under-stroke keeps lines readable
        over light content, like a marker outline."""
        under_col = QColor(0, 0, 0)
        under_col.setAlpha(min(110, col.alpha()))
        under = QPen(under_col, width + 2.5)
        under.setCapStyle(Qt.PenCapStyle.RoundCap)
        under.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        main = QPen(col, width)
        main.setCapStyle(Qt.PenCapStyle.RoundCap)
        main.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        return under, main

    def _paint_stroke_path(self, p, pts, closed, u, col, arrow=False, width=4.0):
        """Draw the first u-fraction of a polyline (progressive stroke)."""
        pts = list(pts)
        drawn = _partial_pts(pts, closed, u)
        if len(drawn) < 2:
            return
        if closed and len(pts) >= 3:
            pts = pts + [pts[0]]
        path = QPainterPath(QPointF(*drawn[0]))
        for pt in drawn[1:]:
            path.lineTo(QPointF(*pt))
        p.setBrush(Qt.BrushStyle.NoBrush)
        for pen in self._pens(col, width):
            p.setPen(pen)
            p.drawPath(path)
        # Arrowhead appears once the line is fully drawn
        if arrow and u >= 1.0 and len(pts) >= 2:
            (x1, y1), (x2, y2) = pts[-2], pts[-1]
            ang = math.atan2(y2 - y1, x2 - x1)
            head = 15
            for pen in self._pens(col, width):
                p.setPen(pen)
                for sign in (-1, 1):
                    ax = x2 - head * math.cos(ang + sign * math.radians(28))
                    ay = y2 - head * math.sin(ang + sign * math.radians(28))
                    p.drawLine(QPointF(x2, y2), QPointF(ax, ay))

    def _paint_circle(self, p, ann, u, col, alpha):
        x = ann["x"]
        y = ann["y"]
        r = ann["r"]
        rect = QRectF(x - r, y - r, 2 * r, 2 * r)
        p.setBrush(Qt.BrushStyle.NoBrush)
        # Sweep the arc clockwise from 12 o'clock as it draws in
        span = int(-360 * 16 * u)
        for pen in self._pens(col, 3.5):
            p.setPen(pen)
            p.drawArc(rect, 90 * 16, span)
        label = ann.get("label", "")
        if label and u >= 1.0:
            f = QFont("Segoe UI", 11, QFont.Weight.Bold)
            p.setFont(f)
            fm = p.fontMetrics()
            tx = x - fm.horizontalAdvance(label) / 2
            ty = y - r - 8
            self._outlined_text(p, tx, ty, label, col, alpha)

    def _paint_angle(self, p, ann, u, col):
        """Right-angle marker: a small square corner at (x,y), rotated rot°."""
        x, y = ann["x"], ann["y"]
        s = ann.get("s", 22)
        rot = math.radians(ann.get("rot", 0))
        d1 = (math.cos(rot), math.sin(rot))
        d2 = (math.cos(rot + math.pi / 2), math.sin(rot + math.pi / 2))
        p1 = (x + d1[0] * s, y + d1[1] * s)
        p2 = (x + (d1[0] + d2[0]) * s, y + (d1[1] + d2[1]) * s)
        p3 = (x + d2[0] * s, y + d2[1] * s)
        self._paint_stroke_path(p, [p1, p2, p3], False, u, col, width=3.0)

    def _paint_text(self, p, ann, u, col, alpha):
        x = ann["x"]
        y = ann["y"]
        pt_size = _TEXT_SIZES.get(ann.get("size", "m"), 17)
        font = QFont("Segoe UI", pt_size, QFont.Weight.Bold)
        p.setFont(font)
        # Ease in: fade + slight rise
        fade = u * alpha
        y += (1.0 - u) * 6
        self._outlined_text(p, x, y, ann["text"], col, fade)

    def _outlined_text(self, p, x, y, text, col, alpha):
        """Text with a dark outline so it reads on any background."""
        shadow = QColor(0, 0, 0)
        shadow.setAlpha(int(170 * alpha))
        p.setPen(QPen(shadow, 1))
        for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1), (1, 1)):
            p.drawText(QPointF(x + dx, y + dy), text)
        c = QColor(col)
        c.setAlpha(int(255 * alpha))
        p.setPen(QPen(c, 1))
        p.drawText(QPointF(x, y), text)

    def _draw_ring(self, p):
        """Pulsing blue ring around the detected UI element."""
        rx, ry, base_r = self._ring
        pulse = (math.sin(self._ring_phase) + 1) / 2   # 0..1
        r = base_r + pulse * 6
        # Outer halo
        glow = QColor(CURSOR_BLUE)
        glow.setAlpha(60)
        pen = QPen(glow, 4)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(QPointF(rx, ry), r + 3, r + 3)
        # Crisp inner ring
        inner = QColor(CURSOR_BLUE)
        inner.setAlpha(190)
        pen = QPen(inner, 2)
        p.setPen(pen)
        p.drawEllipse(QPointF(rx, ry), r, r)

    def _draw_glow(self, p, cx, cy, radius, color_alpha=90):
        """Cheap soft shadow approximating Swift's .shadow(radius: 8)."""
        g = QColor(CURSOR_BLUE)
        for i, r_mul in enumerate((1.6, 1.25, 1.0)):
            g.setAlpha(color_alpha // (i + 1))
            p.setBrush(QBrush(g))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawEllipse(QPointF(cx, cy), radius * r_mul, radius * r_mul)

    def _draw_triangle(self, p, cx, cy):
        """Flat blue equilateral triangle, rotated -35° → cursor-like tilt."""
        size = TRI_SIZE
        height = size * math.sqrt(3) / 2

        # Build triangle in local coords, then rotate/translate
        path = QPainterPath()
        path.moveTo(0, -height / 1.5)              # top vertex
        path.lineTo(-size / 2, height / 3)         # bottom-left
        path.lineTo( size / 2, height / 3)         # bottom-right
        path.closeSubpath()

        p.save()
        p.translate(cx, cy)

        # Glow — drawn unrotated so it's a round halo
        glow = QColor(CURSOR_BLUE)
        for i, (r_mul, alpha) in enumerate(((2.2, 35), (1.6, 55), (1.15, 85))):
            glow.setAlpha(alpha)
            p.setBrush(QBrush(glow))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawEllipse(QPointF(0, 0), size * r_mul * 0.5, size * r_mul * 0.5)

        p.rotate(self._rotation_deg)
        p.scale(self._flight_scale, self._flight_scale)
        p.setBrush(QBrush(CURSOR_BLUE))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawPath(path)

        p.restore()

    def _draw_waveform(self, p, cx, cy):
        """5 vertical rounded bars reacting to audio (mirrors BlueCursorWaveformView)."""
        bar_count = 5
        profile = (0.4, 0.7, 1.0, 0.7, 0.4)
        bar_w = 2.0
        spacing = 2.0
        total_w = bar_count * bar_w + (bar_count - 1) * spacing

        # Glow behind bars
        glow = QColor(CURSOR_BLUE)
        for r_mul, a in ((2.0, 40), (1.3, 70)):
            glow.setAlpha(a)
            p.setBrush(QBrush(glow))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawEllipse(QPointF(cx, cy), 10 * r_mul, 10 * r_mul)

        p.setBrush(QBrush(CURSOR_BLUE))
        p.setPen(Qt.PenStyle.NoPen)

        for i in range(bar_count):
            phase = self._phase * 1.8 + i * 0.35
            reactive = self._audio_level * 10 * profile[i]
            idle_pulse = (math.sin(phase) + 1) / 2 * 1.5
            h = 3 + reactive + idle_pulse
            x = cx - total_w / 2 + i * (bar_w + spacing)
            y = cy - h / 2
            p.drawRoundedRect(QRectF(x, y, bar_w, h), 1.2, 1.2)

    def _draw_spinner(self, p, cx, cy):
        """Rotating arc — mirrors BlueCursorSpinnerView (trim 0.15 → 0.85)."""
        diameter = 14.0
        rect = QRectF(cx - diameter / 2, cy - diameter / 2, diameter, diameter)

        # Glow
        glow = QColor(CURSOR_BLUE)
        for r_mul, a in ((2.0, 40), (1.3, 70)):
            glow.setAlpha(a)
            p.setBrush(QBrush(glow))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawEllipse(QPointF(cx, cy), diameter * r_mul * 0.5, diameter * r_mul * 0.5)

        pen = QPen(CURSOR_BLUE, 2.5)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)

        # 70% of the circle (0.15→0.85), rotating
        start_deg = -self._spin_phase * 180 / math.pi * 2
        span_deg = 252   # 0.7 * 360
        p.drawArc(rect, int(start_deg * 16) % (360 * 16), int(span_deg * 16))

    def _draw_bubble(self, p, cx, cy, label: str):
        """Speech bubble next to the buddy, matches Swift pill style."""
        font = QFont("Segoe UI", 9, QFont.Weight.Medium)
        p.setFont(font)
        fm = p.fontMetrics()

        pad_x, pad_y = 8, 4
        tw = fm.horizontalAdvance(label) + pad_x * 2
        th = fm.height() + pad_y * 2

        # Swift positions bubble at (cursor.x + 10 + bubbleW/2, cursor.y + 18)
        box_x = cx + 10
        box_y = cy + 18 - th / 2

        # Apply scale-bounce entrance around the bubble's left edge
        scale = max(0.01, self._bubble_scale)
        p.save()
        p.translate(box_x, box_y + th / 2)
        p.scale(scale, scale)
        p.translate(-box_x, -(box_y + th / 2))

        a = int(255 * self._bubble_alpha)
        bg = QColor(CURSOR_BLUE)
        bg.setAlpha(a)
        glow = QColor(CURSOR_BLUE)
        glow.setAlpha(int(90 * self._bubble_alpha))

        # Glow
        p.setBrush(QBrush(glow))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawRoundedRect(QRectF(box_x - 4, box_y - 4, tw + 8, th + 8), 9, 9)

        # Pill
        p.setBrush(QBrush(bg))
        p.drawRoundedRect(QRectF(box_x, box_y, tw, th), 6, 6)

        # Text
        text_color = QColor(255, 255, 255, a)
        p.setPen(QPen(text_color, 1))
        p.drawText(QRectF(box_x, box_y, tw, th), Qt.AlignmentFlag.AlignCenter, label)

        p.restore()
