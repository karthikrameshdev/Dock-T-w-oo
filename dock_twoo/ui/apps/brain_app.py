"""Real-time AI Companion attached drawer wired directly to BrainManager."""

from __future__ import annotations

from typing import Optional

from PySide6.QtCore import QPointF, Qt, QTimer
from PySide6.QtGui import (
    QBrush,
    QColor,
    QLinearGradient,
    QPainter,
    QPen,
    QRadialGradient,
)
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from dock_twoo.config import DockConfig
from dock_twoo.ui.apps.base_app import BaseAttachedApp
from dock_twoo.ui.theme import get_theme_tokens


class VoiceOrbWidget(QWidget):
    """Pulsing voice visualizer orb for Brain agent."""

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setFixedHeight(110)
        self._pulse_phase = 0.0
        self._is_listening = False

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._animate_pulse)
        self._timer.setInterval(40)  # 25 fps, only while the drawer is visible.

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._timer.start()

    def hideEvent(self, event) -> None:
        self._timer.stop()
        super().hideEvent(event)

    def set_listening(self, listening: bool) -> None:
        self._is_listening = listening
        self.update()

    def _animate_pulse(self) -> None:
        self._pulse_phase = (self._pulse_phase + 0.08) % 6.28
        self.update()

    def paintEvent(self, event) -> None:
        import math
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        center_x = self.width() / 2
        center_y = self.height() / 2

        pulse_scale = 1.0 + 0.08 * math.sin(self._pulse_phase)
        if self._is_listening:
            pulse_scale = 1.0 + 0.18 * math.sin(self._pulse_phase * 2)

        base_radius = 38.0 * pulse_scale

        outer_grad = QRadialGradient(center_x, center_y, base_radius * 1.5)
        outer_grad.setColorAt(0.0, QColor(0, 230, 118, 90) if self._is_listening else QColor(108, 92, 231, 80))
        outer_grad.setColorAt(1.0, QColor(0, 0, 0, 0))
        painter.setBrush(QBrush(outer_grad))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(QPointF(center_x, center_y), base_radius * 1.5, base_radius * 1.5)

        core_grad = QLinearGradient(center_x - base_radius, center_y - base_radius, center_x + base_radius, center_y + base_radius)
        if self._is_listening:
            core_grad.setColorAt(0.0, QColor("#00E676"))
            core_grad.setColorAt(1.0, QColor("#1DE9B6"))
        else:
            core_grad.setColorAt(0.0, QColor("#7C3AED"))
            core_grad.setColorAt(0.5, QColor("#2563EB"))
            core_grad.setColorAt(1.0, QColor("#06B6D4"))

        painter.setBrush(QBrush(core_grad))
        painter.setPen(QPen(QColor(255, 255, 255, 160), 2))
        painter.drawEllipse(QPointF(center_x, center_y), base_radius, base_radius)

        painter.setBrush(QBrush(QColor(255, 255, 255, 60)))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(QPointF(center_x - base_radius * 0.3, center_y - base_radius * 0.3), base_radius * 0.4, base_radius * 0.25)
        painter.end()


class BrainAppWidget(BaseAttachedApp):
    """Live Companion drawer interface connected to BrainManager."""

    def __init__(self, config: DockConfig, parent: Optional[QWidget] = None):
        super().__init__("brain", "Voice Assistant", config, parent)
        self._bound_manager = None
        self._init_brain_ui()

    def _init_brain_ui(self) -> None:
        tokens = get_theme_tokens(self.config)

        self.orb = VoiceOrbWidget(self)
        self.content_layout.addWidget(self.orb)

        self.status_label = QLabel("Ready • Real-time voice companion active", self)
        self.status_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.status_label.setProperty('role', 'success')
        self.content_layout.addWidget(self.status_label)

        self.mic_btn = QPushButton("🎙 Tap to Speak", self)
        self.mic_btn.setProperty('role', 'primary')
        self.mic_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.mic_btn.setMinimumHeight(38)
        self.mic_btn.clicked.connect(self._toggle_mic)
        self.content_layout.addWidget(self.mic_btn)

        # Quick companion action chips
        quick_row = QHBoxLayout()
        quick_row.setSpacing(6)
        for label, cmd in (
            ('Yesterday', "Give me yesterday's summary"),
            ('Last Week', "Tell me my last week's summary"),
            ('Meetings', 'What meetings do I have today?'),
        ):
            chip = QPushButton(label, self)
            chip.setCursor(Qt.CursorShape.PointingHandCursor)
            chip.setMinimumHeight(32)
            chip.clicked.connect(lambda _=False, c=cmd: self._dispatch_prompt(c))
            quick_row.addWidget(chip, 1)
        self.content_layout.addLayout(quick_row)

        self.chat_scroll = QScrollArea(self)
        self.chat_scroll.setWidgetResizable(True)
        self.chat_scroll.setStyleSheet("QScrollArea { border: none; background: transparent; }")

        self.chat_container = QWidget(self.chat_scroll)
        self.chat_layout = QVBoxLayout(self.chat_container)
        self.chat_layout.setContentsMargins(0, 8, 0, 8)
        self.chat_layout.setSpacing(8)

        self._add_message(
            "assistant",
            "Ready as your real-time companion. Say \"Tomorrow I have to work on this, get me that\", "
            "ask for yesterday's or last week's summary, schedule meetings, or start live voice translation.",
        )

        self.chat_layout.addStretch()
        self.chat_scroll.setWidget(self.chat_container)
        self.content_layout.addWidget(self.chat_scroll, 1)

        prompt_row = QHBoxLayout()
        prompt_row.setSpacing(8)

        self.prompt_input = QLineEdit(self)
        self.prompt_input.setPlaceholderText("Ask companion (e.g. Tomorrow I have to work on this, get me that)…")
        self.prompt_input.returnPressed.connect(self._send_prompt)
        prompt_row.addWidget(self.prompt_input, 1)

        send_btn = QPushButton("Send", self)
        send_btn.setProperty('role', 'primary')
        send_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        send_btn.clicked.connect(self._send_prompt)
        prompt_row.addWidget(send_btn)

        self.content_layout.addLayout(prompt_row)

    def _bind_brain_manager(self) -> None:
        from dock_twoo.brain.manager import BrainManager
        mgr = BrainManager._instance
        if mgr is not None and mgr is not self._bound_manager:
            self._unbind_brain_manager()
            self._bound_manager = mgr
            mgr.reply_received.connect(self._on_brain_reply)
            mgr.status_changed.connect(self._on_brain_status)

    def _unbind_brain_manager(self) -> None:
        if self._bound_manager is not None:
            for sig_name, slot in (('reply_received', self._on_brain_reply), ('status_changed', self._on_brain_status)):
                try:
                    getattr(self._bound_manager, sig_name).disconnect(slot)
                except (RuntimeError, TypeError):
                    pass
            self._bound_manager = None

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._bind_brain_manager()

    def hideEvent(self, event) -> None:
        self._unbind_brain_manager()
        super().hideEvent(event)

    def closeEvent(self, event) -> None:
        self._unbind_brain_manager()
        super().closeEvent(event)

    def _on_brain_reply(self, text: str) -> None:
        try:
            import shiboken6
            if not shiboken6.isValid(self):
                return
        except Exception:
            pass
        if text and self.isVisible():
            self._add_message("assistant", text)

    def _on_brain_status(self, status: str) -> None:
        try:
            import shiboken6
            if not shiboken6.isValid(self):
                return
        except Exception:
            pass
        if status and self.isVisible():
            self.status_label.setText(status[:90])

    def _toggle_mic(self) -> None:
        self._bind_brain_manager()
        if self._bound_manager is not None:
            self._bound_manager.toggle_talking()
            listening = bool(self._bound_manager.listener.is_recording)
        else:
            listening = not self.orb._is_listening
        self.orb.set_listening(listening)
        if listening:
            self.status_label.setText("Listening… (Speak now)")
            self.mic_btn.setText("⏹ Finish Speaking")
        else:
            self.status_label.setText("Ready • Real-time voice companion active")
            self.mic_btn.setText("🎙 Tap to Speak")

    def _send_prompt(self) -> None:
        text = self.prompt_input.text().strip()
        if not text:
            return
        self.prompt_input.clear()
        self._dispatch_prompt(text)

    def _dispatch_prompt(self, text: str) -> None:
        self._add_message("user", text)
        self._bind_brain_manager()
        if self._bound_manager is not None:
            self._bound_manager.submit_request(text, source='console')
            return
        from dock_twoo.brain.companion_router import try_companion_fast_path
        reply = try_companion_fast_path(text, storage_root=self.config.get_storage_path())
        if reply is not None:
            self._add_message("assistant", str(reply))

    def _add_message(self, sender: str, text: str) -> None:
        msg_box = QWidget(self.chat_container)
        msg_layout = QVBoxLayout(msg_box)
        msg_layout.setContentsMargins(10, 8, 10, 8)

        is_user = sender == "user"
        lbl = QLabel(text, msg_box)
        lbl.setTextFormat(Qt.TextFormat.PlainText)
        lbl.setWordWrap(True)
        lbl.setStyleSheet(f"font-size: 12px; color: {'#ffffff' if is_user else '#e2e8f0'};")

        msg_box.setStyleSheet(
            f"""
            QWidget {{
                background: {'rgba(59, 130, 246, 0.28)' if is_user else 'rgba(255, 255, 255, 0.05)'};
                border: 1px solid {'rgba(59, 130, 246, 0.5)' if is_user else 'rgba(255, 255, 255, 0.08)'};
                border-radius: 10px;
            }}
            """
        )
        msg_layout.addWidget(lbl)
        self.chat_layout.insertWidget(self.chat_layout.count() - 1, msg_box)
        QTimer.singleShot(0, self, self._scroll_chat_to_bottom)

    def _scroll_chat_to_bottom(self) -> None:
        bar = self.chat_scroll.verticalScrollBar()
        bar.setValue(bar.maximum())
