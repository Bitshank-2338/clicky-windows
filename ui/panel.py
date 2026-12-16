import asyncio
import time
from enum import Enum, auto
from typing import Callable, Optional

from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel,
    QPushButton, QScrollArea, QSizePolicy, QComboBox, QFrame, QLineEdit
)
from PyQt6.QtCore import Qt, QTimer, pyqtSignal, QPropertyAnimation, QEasingCurve
from PyQt6.QtGui import QColor, QPainter, QPen, QBrush, QFont, QCursor

from ui.design import (
    PANEL_QSS, PANEL_WIDTH, PANEL_HEIGHT, PANEL_RADIUS,
    STATE_IDLE, STATE_LISTENING, STATE_THINKING, STATE_SPEAKING,
    FONT_TITLE, FONT_STATUS, FONT_RESPONSE, FONT_LABEL,
    SURFACE, TEXT_SECONDARY, BORDER, ANIM_FAST_MS
)
from config import cfg


class AppState(Enum):
    IDLE      = auto()
    LISTENING = auto()
    THINKING  = auto()
    SPEAKING  = auto()


def _hotkey_label() -> str:
    """Human-readable hotkey from config, e.g. 'ctrl+win' -> 'Ctrl+Win'."""
    try:
        from config import cfg
        return "+".join(p.strip().capitalize() for p in cfg.hotkey.split("+"))
    except Exception:
        return "Ctrl+Win"


STATE_LABELS = {
    AppState.IDLE:      f"Say 'Clicky' or {_hotkey_label()}" if cfg.ambient_mic() else f"Type below or hold {_hotkey_label()}",
    AppState.LISTENING: "Listening...",
    AppState.THINKING:  "Thinking...",
    AppState.SPEAKING:  "Speaking...",
}

STATE_COLORS = {
    AppState.IDLE:      STATE_IDLE,
    AppState.LISTENING: STATE_LISTENING,
    AppState.THINKING:  STATE_THINKING,
    AppState.SPEAKING:  STATE_SPEAKING,
}


class WaveformWidget(QWidget):
    """Animated waveform bars shown while listening."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(36)
        self._levels = [0.0] * 12
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._decay)

    def set_level(self, rms: float):
        import random
        peak = min(1.0, rms * 3)
        self._levels = [min(1.0, peak * (0.4 + random.random() * 0.6)) for _ in self._levels]
        self.update()

    def _decay(self):
        self._levels = [max(0.0, v * 0.85) for v in self._levels]
        self.update()

    def start(self):
        self._timer.start(50)

    def stop(self):
        self._timer.stop()
        self._levels = [0.0] * 12
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        bar_w = max(3, (w - 4 * len(self._levels)) // len(self._levels))
        spacing = (w - bar_w * len(self._levels)) // (len(self._levels) + 1)
        for i, level in enumerate(self._levels):
            x = spacing + i * (bar_w + spacing)
            bar_h = max(4, int(level * (h - 8)))
            y = (h - bar_h) // 2
            alpha = max(80, int(level * 255))
            color = QColor(0, 120, 255, alpha)
            painter.setBrush(QBrush(color))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawRoundedRect(x, y, bar_w, bar_h, bar_w // 2, bar_w // 2)
        painter.end()


PROVIDER_LABELS = {
    "claude":  "Claude",
    "openai":  "OpenAI",
    "gemini":  "Gemini",
    "copilot": "Copilot",
    "ollama":  f"Ollama ({cfg.ollama_model})",
}

# Provider model lists are fetched live from each vendor's /models endpoint
# (see ai/model_registry.py for Claude/OpenAI/Gemini and
# ai/github_copilot_provider.py for Copilot). The hardcoded lists below are
# only used as offline fallbacks when no cache exists yet.


def _copilot_model_choices() -> list[tuple[str, str]]:
    """Returns [(model_id, display_label), ...] for the dropdown.
    Free models first, then ascending multiplier. Display shows '(free)' /
    '(1×)' so the user always knows what burns premium quota."""
    try:
        from ai.github_copilot_provider import (
            cached_models, sorted_model_ids, model_label,
        )
    except Exception:
        return []
    out = []
    for mid in sorted_model_ids():
        out.append((mid, model_label(mid)))
    return out


class ProviderBadge(QLabel):
    """Small pill showing active provider."""

    def __init__(self, provider: str, parent=None):
        super().__init__(parent)
        self.set_provider(provider)
        self.setStyleSheet(
            "background: rgba(0,120,255,25); border: 1px solid rgba(0,120,255,100);"
            "border-radius: 8px; color: rgb(140,180,255); font-size: 11px; padding: 2px 8px;"
        )

    def set_provider(self, provider: str):
        custom = provider == "openai" and cfg.openai_base_url
        self.setText("Custom" if custom else PROVIDER_LABELS.get(provider, provider))


class CompanionPanel(QWidget):
    """Floating companion control panel — equivalent to CompanionPanelView.swift."""

    on_push_to_talk_pressed  = pyqtSignal()
    on_push_to_talk_released = pyqtSignal()
    on_model_changed         = pyqtSignal(str)
    on_ollama_refresh_requested = pyqtSignal()
    on_document_dropped      = pyqtSignal(str)
    on_text_submitted        = pyqtSignal(str)
    _sig_copilot_code        = pyqtSignal(str, str)   # (user_code, verification_uri)
    _sig_copilot_error       = pyqtSignal(str)
    _sig_copilot_status      = pyqtSignal(str)        # sign-in progress / success message

    def __init__(self):
        super().__init__()
        self._state = AppState.IDLE
        self._response_text = ""
        self._transcript = ""
        self._ollama_installed: dict[str, list[str]] = {"vision": [], "text": []}
        self._ollama_pick: Optional[str] = None
        self._ollama_polled_at = 0.0
        self._setup_window()
        self._build_ui()
        self._position_bottom_right()
        # Wire internal thread-safe signals → main-thread slots
        self._sig_copilot_code.connect(self._on_copilot_code)
        self._sig_copilot_error.connect(self._on_copilot_error)
        self._sig_copilot_status.connect(self._on_copilot_status)

    def _setup_window(self):
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setFixedSize(PANEL_WIDTH, PANEL_HEIGHT)
        self.setObjectName("panel")
        self.setStyleSheet(PANEL_QSS)
        self.setAcceptDrops(True)   # drag-drop PDFs / DOCX / TXT

    # ── Drag-drop handlers ───────────────────────────────────────────────────
    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event):
        for url in event.mimeData().urls():
            path = url.toLocalFile()
            if path:
                self.on_document_dropped.emit(path)
        event.acceptProposedAction()

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 18, 18, 18)
        root.setSpacing(12)

        # Header
        header = QHBoxLayout()
        title = QLabel("Clicky")
        title.setObjectName("title")
        title.setFont(FONT_TITLE)
        header.addWidget(title)
        header.addStretch()
        provider = cfg.llm_provider()
        self._badge = ProviderBadge(provider)
        header.addWidget(self._badge)

        # Minimize button — hides the panel back to tray
        self._min_btn = QPushButton("—")
        self._min_btn.setFixedSize(24, 24)
        self._min_btn.setStyleSheet(
            "QPushButton { background: rgba(60,60,75,180); color: rgb(220,220,230);"
            "border: none; border-radius: 12px; font-size: 14px; font-weight: bold; }"
            "QPushButton:hover { background: rgba(80,80,95,220); }"
        )
        self._min_btn.setToolTip("Hide panel (use tray to reopen)")
        self._min_btn.clicked.connect(self.hide)
        header.addWidget(self._min_btn)
        root.addLayout(header)

        # Divider
        div = QFrame()
        div.setFrameShape(QFrame.Shape.HLine)
        div.setStyleSheet("color: rgba(60,60,75,180);")
        root.addWidget(div)

        # Status row
        self._status_dot = QLabel("●")
        self._status_dot.setStyleSheet(f"color: rgb({STATE_IDLE.red()},{STATE_IDLE.green()},{STATE_IDLE.blue()}); font-size: 10px;")
        self._status_label = QLabel(STATE_LABELS[AppState.IDLE])
        self._status_label.setObjectName("status")
        self._status_label.setFont(FONT_STATUS)
        status_row = QHBoxLayout()
        status_row.addWidget(self._status_dot)
        status_row.addWidget(self._status_label)
        status_row.addStretch()
        root.addLayout(status_row)

        # Waveform
        self._waveform = WaveformWidget()
        self._waveform.setVisible(False)
        root.addWidget(self._waveform)

        # Response area
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._response_label = QLabel()
        self._response_label.setTextFormat(Qt.TextFormat.PlainText)
        self._response_label.setObjectName("response")
        self._response_label.setFont(FONT_RESPONSE)
        self._response_label.setWordWrap(True)
        self._response_label.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self._response_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self._response_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        scroll.setWidget(self._response_label)
        root.addWidget(scroll, stretch=1)

        self._composer = QLineEdit()
        self._composer.setPlaceholderText("Ask Clicky about your screen…")
        self._composer.setAccessibleName("Message to Clicky")
        self._composer.setMaxLength(12000)
        self._composer.returnPressed.connect(self._send_text)
        root.addWidget(self._composer)

        # Push-to-talk button
        self._ptt_btn = QPushButton(f"Hold to speak (or {_hotkey_label()})")
        self._ptt_btn.setObjectName("hotkey_btn")
        self._ptt_btn.setFont(FONT_LABEL)
        self._ptt_btn.setFixedHeight(44)
        self._ptt_btn.pressed.connect(self.on_push_to_talk_pressed)
        self._ptt_btn.released.connect(self.on_push_to_talk_released)
        root.addWidget(self._ptt_btn)

        # Footer: model selector + provider info
        footer = QHBoxLayout()
        lbl = QLabel("Model:")
        lbl.setFont(FONT_LABEL)
        lbl.setStyleSheet("color: rgb(100,100,120); font-size: 11px;")
        self._model_combo = QComboBox()
        self._model_combo.setStyleSheet(
            "background: rgba(40,40,50,200); border: 1px solid rgba(60,60,75,180);"
            "border-radius: 6px; color: rgb(200,200,215); padding: 2px 6px; font-size: 11px;"
        )
        self._populate_models()
        self._model_combo.activated.connect(
            lambda _i: self._remember_ollama_pick()
        )
        # Emit the model id (stored in userData), not the display label
        self._model_combo.currentIndexChanged.connect(
            lambda _idx: self.on_model_changed.emit(
                self._model_combo.currentData() or ""
            )
        )
        footer.addWidget(lbl)
        footer.addWidget(self._model_combo, stretch=1)
        root.addLayout(footer)

    def _populate_models(self):
        self._set_models_for(cfg.llm_provider())

    def _set_models_for(self, provider: str):
        # Remember what the user picked: a background refresh rebuilds this list
        # (daily now), and re-selecting the first entry every time would quietly
        # switch them off the model they chose.
        previous = self._model_combo.currentData() if self._model_combo.count() else None
        # Avoid firing on_model_changed while we rebuild
        self._model_combo.blockSignals(True)
        self._model_combo.clear()
        self._model_combo.setPlaceholderText("No models — refresh or sign in")
        if provider == "copilot":
            for mid, label in _copilot_model_choices():
                self._model_combo.addItem(label, userData=mid)
        elif provider == "openai" and cfg.openai_base_url:
            # A compatible server has a separate model namespace; never show
            # direct OpenAI catalogue entries or query api.openai.com here.
            model = cfg.openai_default_model.strip()
            if model:
                self._model_combo.addItem(model, userData=model)
                self._model_combo.setToolTip("Configured custom-server model ID")
            else:
                self._model_combo.addItem("Set OPENAI_DEFAULT_MODEL for this server", userData="")
                self._model_combo.setToolTip("Set the model ID supported by the configured OpenAI-compatible server.")
        elif provider in ("claude", "openai", "gemini"):
            try:
                from ai.model_registry import cached_models
                for m in cached_models(provider):
                    label = m["id"]
                    if not m.get("vision"):
                        label += "  (no vision)"
                    if m.get("availability") != "listed":
                        label += "  (availability not checked)"
                    self._model_combo.addItem(label, userData=m["id"])
            except Exception:
                self._model_combo.setPlaceholderText("Refresh models to choose")
        elif provider == "lmstudio":
            self._model_combo.addItem(cfg.lmstudio_model or "Loaded model (LM Studio)", userData=cfg.lmstudio_model or "")
        elif provider == "ollama":
            self._fill_ollama_models()
            # A pick made in the tray menu wins over what the dropdown held.
            previous = self._ollama_pick or previous
        if previous:
            idx = self._model_combo.findData(previous)
            if idx >= 0:
                self._model_combo.setCurrentIndex(idx)
        if self._model_combo.count() and self._model_combo.currentIndex() < 0:
            self._model_combo.setCurrentIndex(0)
        self._model_combo.blockSignals(False)
        # Fire once with the new default model id (NOT the display label) so
        # the manager picks it up — important when label != id.
        self.on_model_changed.emit(self._model_combo.currentData() or "")

    def _remember_ollama_pick(self):
        if cfg.llm_provider() == "ollama":
            self._ollama_pick = self._model_combo.currentData()

    def _fill_ollama_models(self):
        """List what is actually installed in Ollama, not just the configured
        model — otherwise a model the user pulls later can never be chosen here
        (the panel's selection is what gets sent with every question)."""
        wanted = cfg.get_ollama_model("vision") or cfg.ollama_model
        shown = set()
        for name in self._ollama_installed.get("vision", []):
            self._model_combo.addItem(name, userData=name)
            shown.add(name)
        for name in self._ollama_installed.get("text", []):
            self._model_combo.addItem(f"{name}  (text only)", userData=name)
            shown.add(name)
        if wanted not in shown:
            self._model_combo.setToolTip("The configured model is not installed. Choose an installed model or pull one from the tray menu.")
        else:
            self._model_combo.setToolTip("")
        if not shown:
            self._model_combo.setPlaceholderText("No installed models — refresh or pull one")
        idx = self._model_combo.findData(wanted)
        if idx >= 0:
            self._model_combo.setCurrentIndex(idx)

    def set_ollama_models(self, classified: dict):
        """Installed Ollama models arrived (startup, panel open, tray refresh)."""
        self._ollama_installed = {
            "vision": list(classified.get("vision", [])),
            "text":   list(classified.get("text", [])),
        }
        if cfg.llm_provider() == "ollama":
            self._set_models_for("ollama")

    def select_ollama_model(self, name: str):
        """The model was chosen from the tray menu — mirror it here."""
        self._ollama_pick = name
        if cfg.llm_provider() == "ollama":
            self._set_models_for("ollama")

    def showEvent(self, event):
        super().showEvent(event)
        # A model pulled while Clicky was running should appear without a
        # restart; a throttled re-poll on open keeps the list current.
        if cfg.llm_provider() == "ollama":
            now = time.monotonic()
            if now - self._ollama_polled_at > 5:
                self._ollama_polled_at = now
                self.on_ollama_refresh_requested.emit()

    def refresh_for_provider(self, provider: str):
        """Called from outside when the active provider is switched at runtime."""
        self._badge.set_provider(provider)
        self._set_models_for(provider)

    def _position_bottom_right(self):
        from PyQt6.QtWidgets import QApplication
        screen = QApplication.primaryScreen().geometry()
        x = screen.right() - PANEL_WIDTH - 24
        y = screen.bottom() - PANEL_HEIGHT - 60
        self.move(x, y)

    # ── Public API ────────────────────────────────────────────────────────────

    def set_state(self, state: AppState):
        self._state = state
        color = STATE_COLORS[state]
        self._status_dot.setStyleSheet(
            f"color: rgb({color.red()},{color.green()},{color.blue()}); font-size: 10px;"
        )
        self._status_label.setText(STATE_LABELS[state])
        self._waveform.setVisible(state == AppState.LISTENING)
        if state == AppState.LISTENING:
            self._waveform.start()
        else:
            self._waveform.stop()

    def update_response(self, text: str):
        """Append streaming text chunk."""
        self._response_text = text
        self._response_label.setText(self._transcript + text)

    def append_response_chunk(self, chunk: str):
        self._response_text += chunk
        self._response_label.setText(self._transcript + self._response_text)

    def _send_text(self):
        text = self._composer.text().strip()
        if text:
            self._composer.clear()
            self.on_text_submitted.emit(text)

    def begin_turn(self, question):
        if self._response_text:
            self._transcript += self._response_text + "\n\n"
        self._transcript += "You: " + question + "\n\nClicky: "
        self._transcript = self._transcript[-40000:]
        self._response_text = ""
        self._response_label.setText(self._transcript)

    def set_audio_level(self, rms: float):
        self._waveform.set_level(rms)

    def clear_response(self):
        self._transcript = ""
        self._response_text = ""
        self._response_label.setText("")

    def show_copilot_code(self, user_code: str, verification_uri: str):
        """Thread-safe: can be called from any thread. Emits a queued signal
        so the UI update always runs on the Qt main thread."""
        self._sig_copilot_code.emit(user_code, verification_uri)

    def show_copilot_error(self, error: str):
        """Thread-safe version of showing a Copilot login error."""
        self._sig_copilot_error.emit(error)

    def show_copilot_status(self, message: str):
        """Thread-safe: replace the sign-in instructions with a progress or
        success message. Without this the "Waiting for Copilot authorization"
        text stayed on screen after a successful sign-in."""
        self._sig_copilot_status.emit(message)

    # ── Private slots (always run on Qt main thread) ──────────────────────────

    def _on_copilot_code(self, user_code: str, verification_uri: str):
        self.show()   # bring panel to front
        self.raise_()
        self._response_text = (
            "── GitHub Copilot Sign-In ──\n\n"
            f"1.  Open:  {verification_uri}\n\n"
            f"2.  Enter code:\n\n"
            f"        {user_code}\n\n"
            "3.  Click Authorize in GitHub.\n\n"
            "Clicky will sign in automatically once you authorize."
        )
        self._response_label.setText(self._response_text)
        self._status_label.setText("Waiting for Copilot authorization…")

    def _on_copilot_error(self, error: str):
        self._response_text = f"Copilot login failed:\n\n{error}"
        self._response_label.setText(self._response_text)
        self._status_label.setText(STATE_LABELS[self._state])

    def _on_copilot_status(self, message: str):
        self._response_text = message
        self._response_label.setText(message)
        self._status_label.setText(STATE_LABELS[self._state])

    # ── Mouse drag to reposition ──────────────────────────────────────────────
    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()

    def mouseMoveEvent(self, event):
        if event.buttons() == Qt.MouseButton.LeftButton and hasattr(self, '_drag_pos'):
            self.move(event.globalPosition().toPoint() - self._drag_pos)

    # ── Painting: rounded glass background ───────────────────────────────────
    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setBrush(QBrush(QColor(18, 18, 22, 235)))
        painter.setPen(QPen(QColor(60, 60, 75, 180), 1))
        painter.drawRoundedRect(self.rect(), PANEL_RADIUS, PANEL_RADIUS)
        painter.end()
