"""Attached companion drawer window pinned right next to Dock T(w)oo."""

from __future__ import annotations

from typing import Dict, Optional

from PySide6.QtCore import QPoint, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QFrame,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from dock_twoo.config import DockConfig
from dock_twoo.os_integration.screen_manager import ScreenManager
from dock_twoo.ui.apps import (
    BaseAttachedApp,
    BrainAppWidget,
    BrowserAppWidget,
    MeetingsAppWidget,
    NotesAppWidget,
    SummaryAppWidget,
    SystemTracerAppWidget,
    TasksAppWidget,
    SchedulerAppWidget,
    DashboardAppWidget,
    LiveTrailAppWidget,
    VaultAppWidget,
)
from dock_twoo.ui.theme import paint_color
from dock_twoo.ui.workspace import CurrentPageStack, get_workspace_tokens


class AttachedWindow(QWidget):
    """The attached application window that always stays pinned right next to the dock."""

    window_closed = Signal(str)  # closed app_id
    window_shown = Signal()

    def __init__(self, config: DockConfig, parent: Optional[QWidget] = None):
        super().__init__(parent, Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.Tool)
        from dock_twoo.brain.control_surfaces import protect_controls
        protect_controls(self)
        self.config = config
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

        self._current_app_id: Optional[str] = None
        self._apps: Dict[str, BaseAttachedApp] = {}

        self._setup_ui()
        ScreenManager.apply_window_levels(self, 8)


    def _setup_ui(self) -> None:
        self.main_layout = QVBoxLayout(self)
        self.main_layout.setContentsMargins(8, 8, 8, 8)

        # Outer card container
        self.card_container = QFrame(self)
        self.card_container.setStyleSheet('QFrame { background: transparent; border: none; }')
        self.card_layout = QVBoxLayout(self.card_container)
        self.card_layout.setContentsMargins(0, 0, 0, 0)

        # Active-page stack so inactive drawers never inflate width/height minima
        self.stack = CurrentPageStack(self.card_container)
        self.stack.setMinimumWidth(0)
        self.card_layout.addWidget(self.stack)

        self.main_layout.addWidget(self.card_container)

        self._init_apps()

    def _init_apps(self) -> None:
        """Instantiate supported companion apps (Notes, Vault, and Brain)."""
        app_classes = {
            "notes": NotesAppWidget,
            "tasks": TasksAppWidget,
            "summary": SummaryAppWidget,
            "tracer": SystemTracerAppWidget,
            "browser": BrowserAppWidget,
            "meetings": MeetingsAppWidget,
            "scheduler": SchedulerAppWidget,
            "dashboard": DashboardAppWidget,
            "activity": LiveTrailAppWidget,
            "vault": VaultAppWidget,
            "brain": BrainAppWidget,
        }

        for app_id, cls in app_classes.items():
            widget = cls(self.config, self)
            widget.close_requested.connect(self.hide_window)
            self._apps[app_id] = widget
            self.stack.addWidget(widget)

    def update_config(self, config: DockConfig) -> None:
        """Update configuration and refresh active app widgets."""
        self.config = config
        for widget in self._apps.values():
            widget.update_config(config)
        self.update()

    def show_app(self, app_id: str, dock_geom: QRect, icon_center_y: int) -> None:
        """Switch to requested app and attach window right beside the dock."""
        if app_id not in self._apps:
            # Map fallback or launcher
            app_id = "notes"

        widget = self._apps[app_id]
        self.stack.setCurrentWidget(widget)
        self._current_app_id = app_id

        # Uniform fixed drawer width across all attached panels
        eff_width = int(self.config.attached_width)
        self.setMinimumWidth(eff_width)
        self.setMaximumWidth(eff_width)

        # Calculate attached geometry pinned beside dock
        target_geom = ScreenManager.calculate_attached_geometry(
            dock_geom=dock_geom,
            config=self.config,
            target_center_y=icon_center_y,
            actual_width=eff_width,
        )

        self.setGeometry(target_geom)
        self.show()

        # Extra safety guarantee: verify that right/bottom edges never breach dock boundary
        gap = self.config.attached_gap
        if self.config.edge == "right":
            max_right = dock_geom.left() - gap
            if self.geometry().right() > max_right or self.x() + self.width() > max_right:
                self.move(max_right - self.width(), self.y())
        elif self.config.edge == "left":
            min_left = dock_geom.right() + gap
            if self.geometry().left() < min_left:
                self.move(min_left, self.y())
        elif self.config.edge == "top":
            min_top = dock_geom.bottom() + gap
            if self.geometry().top() < min_top:
                self.move(self.x(), min_top)
        elif self.config.edge == "bottom":
            max_bottom = dock_geom.top() - gap
            if self.geometry().bottom() > max_bottom or self.y() + self.height() > max_bottom:
                self.move(self.x(), max_bottom - self.height())

        self.raise_()
        ScreenManager.apply_window_levels(self, 8)
        self.activateWindow()
        self.update()

    def raise_(self) -> None:
        super().raise_()
        ScreenManager.apply_window_levels(self, 8)
        self.window_shown.emit()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        ScreenManager.apply_window_levels(self, 8)
        self.raise_()

    def hide_window(self) -> None:
        """Dismiss the attached drawer."""
        if self._current_app_id:
            closed_id = self._current_app_id
            self._current_app_id = None
            self.hide()
            self.window_closed.emit(closed_id)

    def is_showing_app(self, app_id: str) -> bool:
        """Return True if currently visible and displaying app_id."""
        return self.isVisible() and self._current_app_id == app_id

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        tokens = get_workspace_tokens(self.config)
        is_dark = self.config.get_effective_theme() == "dark"

        glow_pad = 8 if self.config.glow_enabled else 2
        card_rect = QRectF(glow_pad, glow_pad, self.width() - 2 * glow_pad, self.height() - 2 * glow_pad)
        radius = self.config.attached_corner_radius

        # 1. Ambient Glow matching Dock
        if self.config.glow_enabled:
            glow_color = QColor(255, 255, 255) if is_dark else QColor(0, 0, 0)
            max_alpha = 18 if is_dark else 12
            for step in range(glow_pad, 0, -2):
                alpha = int(max_alpha * (1.0 - (step / glow_pad) ** 1.3))
                glow_col = QColor(glow_color.red(), glow_color.green(), glow_color.blue(), alpha)
                pen = QPen(glow_col, step * 2)
                pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
                painter.setPen(pen)
                painter.setBrush(Qt.BrushStyle.NoBrush)
                g_path = QPainterPath()
                g_path.addRoundedRect(card_rect, radius, radius)
                painter.drawPath(g_path)

        path = QPainterPath()
        path.addRoundedRect(card_rect, radius, radius)

        # 2. Background acrylic fill matching Dock's effective background color
        dock_bg_str = self.config.get_effective_dock_bg() if is_dark else tokens.bg_color
        bg_col = paint_color(dock_bg_str)
        bg_col.setAlphaF(self.config.attached_opacity)
        painter.setBrush(QBrush(bg_col))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawPath(path)

        # 3. High-contrast luminous glass border matching Dock
        rim_col = QColor(255, 255, 255, 75) if is_dark else QColor(0, 0, 0, 45)
        painter.setPen(QPen(rim_col, 1.2))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(path)
        painter.end()
