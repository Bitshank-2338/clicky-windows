"""A native Qt teaching canvas for Clicky's own Sketch format."""
import json
from pathlib import Path

from PyQt6.QtCore import QTimer, QPointF, pyqtSignal
from PyQt6.QtGui import QColor, QPainter
from PyQt6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QPushButton, QLabel, QFileDialog

from drawing import validate_scene
from storage import atomic_write, data_dir
from ui.scene_renderer import paint_scene, scene_viewport


class SketchCanvas(QWidget):
    question = pyqtSignal(str)

    def __init__(self, scene, parent=None):
        super().__init__(parent)
        self.scene = validate_scene(scene)
        self.yaw, self.pitch = 0.5, 0.3
        self._drag = None
        self._buttons = []
        self._button_widgets = []
        self.setMinimumSize(480, 360)
        self.setAccessibleName("Clicky interactive teaching canvas")
        self.rebuild_buttons()

    def rebuild_buttons(self):
        for button,item in self._button_widgets:button.deleteLater()
        self._button_widgets=[]
        for item in self.scene['objects']:
            if item['kind']!='button':continue
            button=QPushButton(item.get('text','Ask Clicky'),self)
            button.setAccessibleName(item.get('text','Ask Clicky'))
            button.setToolTip(item['question'])
            button.setStyleSheet('QPushButton { background:#203a5f; color:#eef2fb; border:2px solid #5597ff; border-radius:10px; padding:6px; } QPushButton:focus { border:3px solid #ffffff; }')
            button.clicked.connect(lambda _checked=False,question=item['question']:self.question.emit(question))
            self._button_widgets.append((button,item))
            button.show()
        self.position_buttons()

    def position_buttons(self):
        left, top, scale = scene_viewport(self.width(), self.height())
        for button,item in self._button_widgets:
            button.setGeometry(round(left + item['x'] * scale), round(top + item['y'] * scale), round(item['w'] * scale), round(item['h'] * scale))

    def resizeEvent(self,event):
        self.position_buttons()
        super().resizeEvent(event)

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(), QColor("#101722"))
        left, top, scale = scene_viewport(self.width(), self.height())
        p.translate(left, top)
        p.scale(scale, scale)
        paint_scene(p, self.scene, self.yaw, self.pitch, self._buttons)
        p.end()

    def mousePressEvent(self, event):
        left, top, scale = scene_viewport(self.width(), self.height())
        point = QPointF((event.position().x() - left) / scale, (event.position().y() - top) / scale)
        for rect, question in self._buttons:
            if rect.contains(point):
                self.question.emit(question)
                return
        self._drag = event.position()

    def mouseMoveEvent(self, event):
        if self._drag is not None:
            delta = event.position() - self._drag
            self.yaw += delta.x() / 120
            self.pitch += delta.y() / 120
            self._drag = event.position()
            self.update()

    def mouseReleaseEvent(self, _event):
        self._drag = None


class DrawingBoard(QWidget):
    question = pyqtSignal(str)
    narrate = pyqtSignal(str)
    draw_on_screen = pyqtSignal(dict)
    clear_screen_drawing = pyqtSignal()

    def __init__(self, scene, parent=None):
        super().__init__(parent)
        self.canvas = SketchCanvas(scene)
        self.setWindowTitle(self.canvas.scene["title"] or "Clicky Sketch")
        self.resize(850, 640)
        layout = QVBoxLayout(self)
        tools = QHBoxLayout()
        for text, callback in (("Save lesson", self.save), ("Open lesson", self.open), ("Replay voice", self.replay), ("Export PNG", self.export), ("Rotate / pause", self.toggle_rotation), ("Draw on screen", self.show_on_screen), ("Clear screen", self.clear_on_screen)):
            button = QPushButton(text)
            button.clicked.connect(callback)
            tools.addWidget(button)
        layout.addLayout(tools)
        layout.addWidget(self.canvas, stretch=1)
        self.caption = QLabel()
        self.caption.setWordWrap(True)
        self.caption.setAccessibleName("Lesson narration caption")
        self.caption.setText(self.canvas.scene.get('narration', ''))
        layout.addWidget(self.caption)
        self.canvas.question.connect(self.question)
        self._timer = QTimer(self)
        self._timer.setInterval(33)
        self._timer.timeout.connect(self._rotate)

    def _rotate(self):
        self.canvas.yaw += 0.015
        self.canvas.update()

    def toggle_rotation(self):
        self._timer.stop() if self._timer.isActive() else self._timer.start()

    def closeEvent(self, event):
        self._timer.stop()
        super().closeEvent(event)

    def save(self):
        folder = data_dir() / "lessons"
        folder.mkdir(exist_ok=True)
        path, _ = QFileDialog.getSaveFileName(self, "Save Clicky lesson", str(folder / "lesson.clicky.json"), "Clicky lesson (*.clicky.json)")
        if path:
            atomic_write(Path(path), json.dumps(self.canvas.scene, ensure_ascii=False, indent=2).encode("utf-8"))

    def set_caption(self,text):
        self.caption.setText(text)

    def replay(self):
        text=self.canvas.scene.get('narration','').strip()
        if text:self.narrate.emit(text)

    def show_on_screen(self):
        self.draw_on_screen.emit(self.canvas.scene)

    def clear_on_screen(self):
        self.clear_screen_drawing.emit()

    def open(self):
        path, _ = QFileDialog.getOpenFileName(self, "Open Clicky lesson", str(data_dir() / "lessons"), "Clicky lesson (*.json)")
        if path:
            from PyQt6.QtWidgets import QMessageBox
            try:
                if Path(path).stat().st_size > 200000:
                    raise ValueError("Lesson file is too large")
                self.canvas.scene = validate_scene(json.loads(Path(path).read_text(encoding="utf-8")))
                self.canvas.rebuild_buttons()
                self.caption.setText(self.canvas.scene.get('narration', ''))
                self.canvas.update()
                self.setWindowTitle(self.canvas.scene["title"])
            except (OSError, ValueError) as exc:
                QMessageBox.warning(self, "Could not open lesson", str(exc))

    def export(self):
        path, _ = QFileDialog.getSaveFileName(self, "Export lesson image", "lesson.png", "PNG (*.png)")
        if path:
            if not self.canvas.grab().save(path):
                from PyQt6.QtWidgets import QMessageBox
                QMessageBox.warning(self, "Export failed", "Could not write that image")
