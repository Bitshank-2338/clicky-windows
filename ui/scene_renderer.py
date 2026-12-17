"""Shared painter for normalized lesson scenes on the board and live overlay."""
import math
from functools import lru_cache

from PyQt6.QtCore import Qt, QPointF, QRectF
from PyQt6.QtGui import QColor, QPainterPath, QPen, QFont

from drawing import expression, wireframe


COLORS = {"blue": "#5597ff", "red": "#ff727c", "green": "#77dba3", "cyan": "#6ddbdc",
          "purple": "#bf9dff", "orange": "#ffb36d", "yellow": "#ffe18a", "white": "#eef2fb"}


def scene_viewport(width, height):
    size = min(width, height)
    return (width - size) / 2, (height - size) / 2, size / 1000


@lru_cache(maxsize=128)
def _graph_samples(source, lo, hi):
    samples = []
    for i in range(161):
        try:
            value = expression(source, lo + (hi - lo) * i / 160)
            samples.append(value if math.isfinite(value) and abs(value) < 1e6 else None)
        except (ValueError, ZeroDivisionError, OverflowError):
            samples.append(None)
    return tuple(samples)


def paint_scene(p, scene, yaw=0.5, pitch=0.3, buttons=None):
    """Paint a validated scene in a 1000×1000 logical coordinate space."""
    if buttons is not None:
        buttons.clear()
    for item in scene["objects"]:
        color = QColor(COLORS.get(item.get("color", "blue"), COLORS["blue"]))
        p.setPen(QPen(color, 3))
        p.setBrush(Qt.BrushStyle.NoBrush)
        x, y = item.get("x", 50), item.get("y", 50)
        w, h = item.get("w", 350), item.get("h", 240)
        kind = item["kind"]
        if kind in {"text", "button"}:
            rect = QRectF(x, y, w, h if kind == "button" else 110)
            if kind == "button":
                p.setBrush(QColor("#203a5f"))
                p.drawRoundedRect(rect, 15, 15)
                if buttons is not None:
                    buttons.append((rect, item["question"]))
            p.setPen(QColor("#eef2fb") if kind == "button" else color)
            p.setFont(QFont("Segoe UI", 22))
            p.drawText(rect, Qt.AlignmentFlag.AlignCenter if kind == "button" else Qt.TextFlag.TextWordWrap, item.get("text", ""))
        elif kind in {"line", "arrow"}:
            x2, y2 = item.get("x2", x + 100), item.get("y2", y)
            p.drawLine(QPointF(x, y), QPointF(x2, y2))
            if kind == "arrow":
                angle = math.atan2(y2 - y, x2 - x)
                for side in (-0.5, 0.5):
                    p.drawLine(QPointF(x2, y2), QPointF(x2 - 20 * math.cos(angle + side), y2 - 20 * math.sin(angle + side)))
        elif kind == "rect":
            p.drawRoundedRect(QRectF(x, y, w, h), 10, 10)
        elif kind == "circle":
            r = item.get("r", 60)
            p.drawEllipse(QPointF(x, y), r, r)
        elif kind in {"cube", "sphere"}:
            points, edges = wireframe(kind, yaw, pitch)
            r = item.get("r", 100)
            for a, b in edges:
                p.drawLine(QPointF(x + points[a][0] * r, y + points[a][1] * r), QPointF(x + points[b][0] * r, y + points[b][1] * r))
        elif kind == "chart":
            values = item["values"]
            minimum, maximum = min(0, min(values)), max(0, max(values))
            span = maximum - minimum or 1
            baseline = y + h * maximum / span
            p.drawLine(QPointF(x, baseline), QPointF(x + w, baseline))
            for i, value in enumerate(values):
                bar = w / len(values)
                top = baseline - value / span * h
                p.fillRect(QRectF(x + i * bar + 3, min(baseline, top), max(1, bar - 6), abs(top - baseline)), color)
                labels = item.get("labels", [])
                if i < len(labels):
                    p.setFont(QFont("Segoe UI", 14))
                    p.drawText(QRectF(x + i * bar, y + h + 8, bar, 50), Qt.AlignmentFlag.AlignCenter, labels[i])
        elif kind == "graph":
            lo, hi = item.get("min", -5), item.get("max", 5)
            samples = _graph_samples(item["expression"], lo, hi)
            valid = [n for n in samples if n is not None]
            if valid:
                low, high = min(0, min(valid)), max(0, max(valid))
                span = high - low or 1
                p.setPen(QPen(QColor("#38485e"), 2))
                axis_y = y + h - (0 - low) / span * h
                p.drawLine(QPointF(x, axis_y), QPointF(x + w, axis_y))
                path, connected = QPainterPath(), False
                for i, value in enumerate(samples):
                    if value is None:
                        connected = False
                        continue
                    point = QPointF(x + i / 160 * w, y + h - (value - low) / span * h)
                    path.lineTo(point) if connected else path.moveTo(point)
                    connected = True
                p.setPen(QPen(color, 4))
                p.drawPath(path)
