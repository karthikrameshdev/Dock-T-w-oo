"""The main floating Dock T(w)oo window pinned to the screen edge."""

from __future__ import annotations

import os
from typing import Dict, List, Optional

from PySide6.QtCore import (
    QEasingCurve,
    QPoint,
    QPointF,
    QPropertyAnimation,
    QRect,
    QRectF,
    QSize,
    Qt,
    QTimer,
)
from PySide6.QtGui import QBrush, QColor, QCursor, QGuiApplication, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from dock_twoo.brain import get_brain_manager
from dock_twoo.ui.theme import paint_color
from dock_twoo.config import ConfigManager, DockAppItem, DockConfig
from dock_twoo.icons import IconManager
from dock_twoo.os_integration.margin_manager import DesktopMarginManager
from dock_twoo.os_integration.screen_manager import MacOSCursorHelper, ScreenManager
from dock_twoo.ui.attached_window import AttachedWindow
from dock_twoo.ui.dock_icon import DockIconButton
from dock_twoo.ui.tooltip import DockTooltip


class DockScrollArea(QScrollArea):
    """Seamless scroll area for dock icons supporting horizontal or vertical wheel and swipe scrolling."""

    def __init__(self, is_horizontal: bool, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.is_horizontal = is_horizontal
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setStyleSheet("background: transparent; border: none;")

    def minimumSizeHint(self) -> QSize:
        return QSize(0, 0)

    def sizeHint(self) -> QSize:
        if self.widget():
            return self.widget().sizeHint()
        return QSize(0, 0)

    def wheelEvent(self, event) -> None:
        if self.is_horizontal:
            delta_x = event.angleDelta().x()
            delta_y = event.angleDelta().y()
            delta = delta_x if abs(delta_x) > abs(delta_y) else delta_y
            hbar = self.horizontalScrollBar()
            if hbar:
                hbar.setValue(hbar.value() - delta)
            event.accept()
        else:
            vbar = self.verticalScrollBar()
            if vbar:
                vbar.setValue(vbar.value() - event.angleDelta().y())
            event.accept()


class DockLogoWidget(QWidget):
    """Top Dock T(w)oo logo widget."""

    def __init__(self, config: DockConfig, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.config = config
        self._is_hover = False
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setMouseTracking(True)
        # Arrow cursor strictly for the top brand logo (no hand symbol on the dock2 logo)
        self.setCursor(Qt.CursorShape.ArrowCursor)
        self._update_geometry()

    def update_config(self, config: DockConfig) -> None:
        self.config = config
        self._update_geometry()
        self.update()

    def _update_geometry(self) -> None:
        base_dim = self.config.dock_height if self.config.edge in ("top", "bottom") else self.config.dock_width
        dim = base_dim - (self.config.dock_padding_x * 2)
        self.setFixedSize(dim, dim)

    def set_hover(self, hover: bool) -> None:
        """Programmatically set hover state and show/hide brand tooltip."""
        if self._is_hover != hover:
            self._is_hover = hover
            self.update()
            if hover:
                DockTooltip.get_instance(self.config).show_for_widget(
                    self,
                    "Dock T(w)oo",
                    edge=self.config.edge,
                )
            else:
                DockTooltip.get_instance().hide_tooltip()

    def enterEvent(self, event) -> None:
        self.set_hover(True)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self.set_hover(False)
        super().leaveEvent(event)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)

        rect = QRectF(2, 2, self.width() - 4, self.height() - 4)
        if self._is_hover:
            hover_bg = paint_color(self.config.get_effective_hover_bg())
            painter.setBrush(QBrush(hover_bg))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawEllipse(rect)

        icon_mgr = IconManager.get_instance()
        pixmap = icon_mgr.render_pixmap(
            name="logo",
            size=self.config.icon_size,
            color=self.config.get_effective_icon_color(),
            opacity=self.config.icon_opacity,
        )

        dest_x = (self.width() - self.config.icon_size) / 2
        dest_y = (self.height() - self.config.icon_size) / 2
        painter.drawPixmap(int(dest_x), int(dest_y), pixmap)
        painter.end()


class ThreeDotsDivider(QWidget):
    """Subtle 3-dots divider looking like a divider, not as an icon."""

    def __init__(self, config: DockConfig, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.config = config
        self._update_size()
        self.setCursor(Qt.CursorShape.ArrowCursor)

    def _update_size(self) -> None:
        base_dim = self.config.dock_height if self.config.edge in ("top", "bottom") else self.config.dock_width
        dim = base_dim - (self.config.dock_padding_x * 2)
        if self.config.edge in ("top", "bottom"):
            self.setFixedSize(14, dim)
        else:
            self.setFixedSize(dim, 14)

    def update_config(self, config: DockConfig) -> None:
        self.config = config
        self._update_size()
        self.update()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        color = QColor(255, 255, 255, 40) if self.config.get_effective_theme() == "dark" else QColor(0, 0, 0, 40)
        painter.setBrush(QBrush(color))
        painter.setPen(Qt.PenStyle.NoPen)

        cx = self.width() / 2
        cy = self.height() / 2
        spacing = 4.5
        r = 1.3
        if self.config.edge in ("top", "bottom"):
            # Vertical slice of 3 dots
            painter.drawEllipse(QPointF(cx, cy - spacing), r, r)
            painter.drawEllipse(QPointF(cx, cy), r, r)
            painter.drawEllipse(QPointF(cx, cy + spacing), r, r)
        else:
            # Horizontal row of 3 dots
            painter.drawEllipse(QPointF(cx - spacing, cy), r, r)
            painter.drawEllipse(QPointF(cx, cy), r, r)
            painter.drawEllipse(QPointF(cx + spacing, cy), r, r)
        painter.end()


class DockWindow(QWidget):
    """The resident secondary dock window pinned to a screen edge."""

    def __init__(self, config_manager: ConfigManager, *, screen_id=None, screen_index=None):
        # Frameless and stays on top — NO Qt.WindowType.Tool so macOS never hides it on deactivate!
        super().__init__(None, Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint)
        from dock_twoo.brain.control_surfaces import protect_controls
        protect_controls(self)
        self.config_manager = config_manager
        self.screen_id = screen_id
        self.display_index = screen_index
        self.config = self._display_config(config_manager.config)
        self._current_edge: str = self.config.edge
        self._apps_signature = [(a.id, a.enabled, a.is_bottom) for a in self.config.apps]
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

        self._icon_buttons: Dict[str, DockIconButton] = {}
        self.attached_window = AttachedWindow(self.config)
        if 'tracer' in self.attached_window._apps:
            self.attached_window._apps['tracer'].config_manager = self.config_manager
        self.attached_window.window_closed.connect(self._on_attached_closed)
        self.attached_window.window_shown.connect(self._raise_companion_above)
        self.brain_manager = get_brain_manager()
        self.brain_manager.app_open_requested.connect(self._open_voice_app)
        self.brain_manager.tasks_view_requested.connect(self._show_task_summary)
        self.brain_manager.summary_view_requested.connect(self._show_work_summary)
        self.brain_manager.app_data_changed.connect(self._refresh_app_data)
        self.awake_timer=QTimer(self)
        self.awake_timer.setInterval(1000)
        def update_awake():
            from dock_twoo.keep_awake import get_keep_awake
            button=self._icon_buttons.get('keep_awake')
            if button:
                enabled=get_keep_awake().status()['enabled'];button.set_active(enabled)
                button.item.tooltip='Keep Awake · '+('On' if enabled else 'Off')
        self.awake_timer.timeout.connect(update_awake);self.awake_timer.start()
        self.brain_manager.visibility_changed.connect(self._on_brain_visibility)

        # Margin Manager ensures other application windows stop at Dock 2 and don't slide behind it
        self.margin_manager = DesktopMarginManager(self.config, self)

        self._is_collapsed: bool = False
        self._anim: Optional[QPropertyAnimation] = None
        self._has_hand_cursor_override: bool = False

        self._edge_sensor_timer = QTimer(self)
        self._edge_sensor_timer.setInterval(35)
        self._edge_sensor_timer.timeout.connect(self._inspect_hover_and_edge)

        self._hide_countdown_timer = QTimer(self)
        self._hide_countdown_timer.setSingleShot(True)
        self._hide_countdown_timer.timeout.connect(self._slide_out)

        self._setup_ui()
        self.reposition_dock()
        ScreenManager.apply_window_levels(self)
        self.margin_manager.start()
        self._ax_notice_timer = QTimer(self)
        self._ax_notice_timer.setSingleShot(True)
        self._ax_notice_timer.timeout.connect(self._notify_accessibility_if_needed)
        if "PYTEST_CURRENT_TEST" not in os.environ and not DesktopMarginManager.is_accessibility_trusted():
            self._ax_notice_timer.start(2500)

        # Thread-safe Qt Signal dispatch guarantees GUI updates occur strictly on the main thread
        self.config_manager.config_updated.connect(self.on_config_updated)

    def _notify_accessibility_if_needed(self) -> None:
        if getattr(self, "_closed", False) or DesktopMarginManager.is_accessibility_trusted():
            return
        notifications = getattr(self.brain_manager, "notifications", None)
        if notifications is not None:
            notifications.show(
                "Dock T(w)oo requires Accessibility permission to keep windows from sliding behind the dock."
            )

    def _display_config(self, config):
        from dataclasses import replace
        return config if self.display_index is None else replace(config, screen_index=self.display_index)

    def set_display_index(self, index):
        self.display_index = index
        self.on_config_updated(self.config_manager.config)

    def _refresh_app_data(self, ident):
        if ident in ('scheduler', 'tasks', 'summary', 'tracer', 'meetings', 'browser') and ident in self.attached_window._apps:
            self.attached_window._apps[ident].refresh()
        if ident == 'notes' and ident in self.attached_window._apps:
            widget = self.attached_window._apps[ident]
            if widget.stack.currentIndex() == 0:
                widget._load_notes()

    def _on_brain_visibility(self, _visible):
        visible = self.brain_manager.companion_for(self.screen_id).isVisible()
        self._set_active_icon('brain' if visible else None)

    def _setup_ui(self) -> None:
        self._icon_buttons.clear()

        # Cleanly detach and remove old layout items and child widgets
        if self.layout() is not None:
            old_layout = self.layout()
            while old_layout.count():
                item = old_layout.takeAt(0)
                w = item.widget()
                if w is not None:
                    w.setParent(None)
                    w.deleteLater()
            QWidget().setLayout(old_layout)

        glow_pad = 8 if self.config.glow_enabled else 2
        is_horizontal = self.config.edge in ("top", "bottom")
        base_thickness = self.config.dock_height if is_horizontal else self.config.dock_width
        thickness = base_thickness + (glow_pad * 2)

        # Explicitly reset minimum/maximum size limits when reconstructing layout
        self.setMinimumSize(0, 0)
        self.setMaximumSize(16777215, 16777215)
        if is_horizontal:
            self.setFixedHeight(thickness)
            self.setMinimumWidth(0)
            self.setMaximumWidth(16777215)
        else:
            self.setFixedWidth(thickness)
            self.setMinimumHeight(0)
            self.setMaximumHeight(16777215)

        if is_horizontal:
            self.main_layout = QHBoxLayout(self)
            self.main_layout.setContentsMargins(
                self.config.dock_padding_y + glow_pad,
                self.config.dock_padding_x + glow_pad,
                self.config.dock_padding_y + glow_pad,
                self.config.dock_padding_x + glow_pad,
            )
            self.main_layout.setSpacing(self.config.icon_spacing)
            self.main_layout.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        else:
            self.main_layout = QVBoxLayout(self)
            self.main_layout.setContentsMargins(
                self.config.dock_padding_x + glow_pad,
                self.config.dock_padding_y + glow_pad,
                self.config.dock_padding_x + glow_pad,
                self.config.dock_padding_y + glow_pad,
            )
            self.main_layout.setSpacing(self.config.icon_spacing)
            self.main_layout.setAlignment(Qt.AlignmentFlag.AlignHCenter)

        # 1. Top/Left Brand Logo
        self.logo_widget = DockLogoWidget(self.config, self)
        self.main_layout.addWidget(self.logo_widget)

        # 2. Divider below/right of logo
        self.top_divider = ThreeDotsDivider(self.config, self)
        self.main_layout.addWidget(self.top_divider)

        # 3. Scrollable app icons container (Notes is the first app icon)
        self.scroll_area = DockScrollArea(is_horizontal=is_horizontal, parent=self)
        dim = base_thickness - (self.config.dock_padding_x * 2)
        if is_horizontal:
            self.scroll_area.setFixedHeight(dim)
            self.scroll_area.setSizePolicy(
                QSizePolicy.Policy.Expanding,
                QSizePolicy.Policy.Fixed,
            )
        else:
            self.scroll_area.setFixedWidth(dim)
            self.scroll_area.setSizePolicy(
                QSizePolicy.Policy.Fixed,
                QSizePolicy.Policy.Expanding,
            )

        self.icons_container = QWidget(self.scroll_area)
        self.icons_container.setStyleSheet("background: transparent;")
        if is_horizontal:
            self.icons_layout = QHBoxLayout(self.icons_container)
            self.icons_layout.setAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
        else:
            self.icons_layout = QVBoxLayout(self.icons_container)
            self.icons_layout.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
        self.icons_layout.setContentsMargins(0, 0, 0, 0)
        self.icons_layout.setSpacing(self.config.icon_spacing)

        self._populate_icons()
        self.scroll_area.setWidget(self.icons_container)
        self.main_layout.addWidget(self.scroll_area)

        # 4. Flexible stretch spacer in the middle
        self.main_layout.addStretch(1)

        # 5. Bottom/Right items: 3-dots divider -> Settings -> 3-dots divider -> Brain
        self.bottom_container = QWidget(self)
        if is_horizontal:
            self.bottom_layout = QHBoxLayout(self.bottom_container)
            self.bottom_layout.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        else:
            self.bottom_layout = QVBoxLayout(self.bottom_container)
            self.bottom_layout.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        self.bottom_layout.setContentsMargins(0, 0, 0, 0)
        self.bottom_layout.setSpacing(self.config.icon_spacing)

        self._populate_bottom_items()
        self.main_layout.addWidget(self.bottom_container)

    def _populate_icons(self) -> None:
        """Populate first apps (Notes first)."""
        for item in self.config.apps:
            if not item.enabled or item.is_bottom:
                continue

            if item.is_separator:
                div = ThreeDotsDivider(self.config, self.icons_container)
                self.icons_layout.addWidget(div)
                continue

            btn = DockIconButton(item, self.config, self.icons_container)
            btn.clicked.connect(self._handle_icon_click)
            btn.right_clicked.connect(self._handle_icon_right_click)
            self._icon_buttons[item.id] = btn
            self.icons_layout.addWidget(btn)

    def _populate_bottom_items(self) -> None:
        """Populate sticky trailing items: 3-dots divider, Settings, 3-dots divider, Brain."""
        for item in self.config.apps:
            if not item.enabled or not item.is_bottom:
                continue

            if item.is_separator:
                div = ThreeDotsDivider(self.config, self.bottom_container)
                self.bottom_layout.addWidget(div)
                continue

            btn = DockIconButton(item, self.config, self.bottom_container)
            btn.clicked.connect(self._handle_icon_click)
            btn.right_clicked.connect(self._handle_icon_right_click)
            self._icon_buttons[item.id] = btn
            self.bottom_layout.addWidget(btn)

    def _show_task_summary(self, payload) -> None:
        if self.screen_id and self.screen_id != self.brain_manager.active_screen_id:
            return
        widget=self.attached_window._apps.get('tasks')
        if widget:
            widget.show_query(payload.get('filters',{}),summary_text=payload.get('summary',''))
            self._open_voice_app('tasks')

    def _show_work_summary(self, payload) -> None:
        if self.screen_id and self.screen_id != self.brain_manager.active_screen_id:
            return
        widget = self.attached_window._apps.get('summary')
        if widget:
            widget.show_query(payload if isinstance(payload, dict) else {'period': 'yesterday'})
            self._open_voice_app('summary')

    def _open_voice_app(self, app_id: str) -> None:
        """An agent's open request is idempotent, unlike a dock click toggle."""
        if self.screen_id and self.screen_id != self.brain_manager.active_screen_id:
            return
        if app_id == 'brain':
            self.brain_manager.show_mini_agent()
            return
        if self.attached_window.is_showing_app(app_id):
            self.attached_window.show()
            self.attached_window.raise_()
            return
        button = self._icon_buttons.get(app_id)
        center = button.mapToGlobal(button.rect().center()) if button else self.geometry().center()
        self._handle_icon_click(app_id, center)

    def _handle_icon_click(self, app_id: str, icon_center_global: QPoint) -> None:
        """Handle user clicking an icon button."""
        if app_id == "keep_awake":
            from dock_twoo.keep_awake import get_keep_awake
            awake=get_keep_awake();status=awake.set_enabled(not awake.status()['enabled'])
            self._set_active_icon('keep_awake' if status['enabled'] else None)
            return
        # Click on Settings opens the Configuration Console directly inside In-App Chromium
        if app_id in ("settings", "console"):
            from dock_twoo.browser import open_settings_in_app_browser

            open_settings_in_app_browser(config=self.config)
            return

        # Any custom URL dock item also opens strictly inside In-App Chromium
        app_item = next((a for a in self.config.apps if a.id == app_id), None)
        if app_item is not None and app_item.action_type == "url" and app_item.url:
            from dock_twoo.browser import open_in_app_browser

            open_in_app_browser(
                app_item.url,
                tab_id=f"dock-{app_id}",
                storage_root=self.config.get_storage_path(),
            )
            return

        # Click on Brain summons or activates the desktop robot mini agent directly
        if app_id in ("brain",):
            self.attached_window.hide_window()
            self.brain_manager.toggle_talking(self.screen_id)
            self._set_active_icon("brain" if self.brain_manager.is_mini_agent_visible() else None)
            return

        anchor = icon_center_global.x() if self.config.edge in ("top", "bottom") else icon_center_global.y()
        self._toggle_attached_window(app_id, anchor)

    def _handle_icon_right_click(self, app_id: str, global_pos: QPoint) -> None:
        """Handle right-click context menu on a dock icon button."""
        if app_id == "brain":
            self.brain_manager.show_context_menu(global_pos, self.screen_id)
            self._set_active_icon("brain" if self.brain_manager.is_mini_agent_visible() else None)
        elif app_id in ("settings", "console"):
            from dock_twoo.browser import open_settings_in_app_browser

            open_settings_in_app_browser(config=self.config)

    def _toggle_attached_window(self, app_id: str, icon_anchor: int) -> None:
        """Toggle or switch attached companion window."""
        if self.attached_window.is_showing_app(app_id):
            # Already active: toggle closed
            self.attached_window.hide_window()
            self._set_active_icon(None)
        else:
            # Switch to app
            self._set_active_icon(app_id)
            self.attached_window.show_app(app_id, self.geometry(), icon_anchor)

    def _set_active_icon(self, active_id: Optional[str]) -> None:
        for app_id, btn in self._icon_buttons.items():
            if app_id=='keep_awake':
                from dock_twoo.keep_awake import get_keep_awake
                btn.set_active(get_keep_awake().status()['enabled'])
            else:btn.set_active(app_id == active_id)

    def _on_attached_closed(self, closed_app_id: str) -> None:
        self._set_active_icon(None)

    def reposition_dock(self) -> None:
        """Calculate screen edge position and update dock geometry."""
        glow_pad = 8 if self.config.glow_enabled else 2
        is_horizontal = self.config.edge in ("top", "bottom")
        base_thickness = self.config.dock_height if is_horizontal else self.config.dock_width
        thickness = base_thickness + (glow_pad * 2)

        # Explicitly reset minimum/maximum size limits to avoid stale orientation constraints
        self.setMinimumSize(0, 0)
        self.setMaximumSize(16777215, 16777215)

        if is_horizontal:
            self.setFixedHeight(thickness)
            self.setMinimumWidth(0)
            self.setMaximumWidth(16777215)
        else:
            self.setFixedWidth(thickness)
            self.setMinimumHeight(0)
            self.setMaximumHeight(16777215)

        geom = ScreenManager.calculate_dock_geometry(self.config)
        self.setGeometry(geom)
        self.resize(geom.size())

        # Clamping guarantee: Ensure dock never extends beyond screen boundary on any edge
        avail = ScreenManager.get_available_geometry(self.config.screen_index)
        margin_x = self.config.edge_offset_x
        eff_width = self.width()
        eff_height = self.height()

        if self.config.edge == "right":
            max_right = avail.right() - margin_x
            if self.geometry().right() > max_right or self.x() + eff_width > max_right:
                self.move(max_right - eff_width + 1, self.y())
        elif self.config.edge == "left":
            min_left = avail.left() + margin_x
            if self.geometry().left() < min_left:
                self.move(min_left, self.y())
        elif self.config.edge == "top":
            min_top = avail.top() + margin_x
            if self.geometry().top() < min_top:
                self.move(self.x(), min_top)
        elif self.config.edge == "bottom":
            max_bottom = avail.bottom() - margin_x
            if self.geometry().bottom() > max_bottom or self.y() + eff_height > max_bottom:
                self.move(self.x(), max_bottom - eff_height + 1)

        if hasattr(self, "margin_manager"):
            self.margin_manager.update_dock_geometry(self.geometry())

    def _raise_companion_above(self) -> None:
        """Ensure mini agent companion stays topmost above the dock and attached drawer window."""
        if hasattr(self, "brain_manager") and hasattr(self.brain_manager, "companion_for"):
            try:
                comp = self.brain_manager.companion_for(self.screen_id)
                if comp and comp.isVisible():
                    comp.raise_()
            except Exception:
                pass

    def raise_(self) -> None:
        super().raise_()
        ScreenManager.apply_window_levels(self, 8)
        self._raise_companion_above()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.reposition_dock()
        ScreenManager.apply_window_levels(self)
        if hasattr(self, "attached_window"):
            ScreenManager.apply_window_levels(self.attached_window)
        self._raise_companion_above()
        if hasattr(self, "margin_manager"):
            self.margin_manager.update_dock_geometry(self.geometry())
            self.margin_manager.start()
        # Always run inspector timer so hover/tooltips work when dock is visible, regardless of active window
        self._edge_sensor_timer.start(35)

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        self._restore_default_cursor()
        if hasattr(self, "margin_manager"):
            self.margin_manager.stop()
        self._edge_sensor_timer.stop()
        self._hide_countdown_timer.stop()

    def _set_pointing_hand_cursor(self) -> None:
        """Set override pointing hand cursor so inactive window displays hand cursor when hovered."""
        if not self._has_hand_cursor_override:
            QGuiApplication.setOverrideCursor(Qt.CursorShape.PointingHandCursor)
            self._has_hand_cursor_override = True
        MacOSCursorHelper.set_pointing_hand()

    def _restore_default_cursor(self) -> None:
        """Release our own hover cursor without overriding another app's cursor."""
        if not self._has_hand_cursor_override:
            return
        self._has_hand_cursor_override = False
        if QGuiApplication.overrideCursor() is not None:
            QGuiApplication.restoreOverrideCursor()
        # Never force the WindowServer arrow while hovering the browser, an
        # editor, or another app. Its control owns the cursor at that position.
        if self.geometry().contains(QCursor.pos()):
            MacOSCursorHelper.set_arrow()

    def _is_mouse_over(self) -> bool:
        cursor = QCursor.pos()
        if self.geometry().contains(cursor):
            return True
        if self.attached_window.isVisible() and self.attached_window.geometry().contains(cursor):
            return True
        return False

    def _inspect_hover_and_edge(self) -> None:
        """Periodic inspector: ensures hand cursor and tooltips trigger even when another window has focus,
        and manages auto-hide edge collisions."""
        if not self.isVisible():
            self._restore_default_cursor()
            return

        cursor = QCursor.pos()
        # Fast-path idle bailout: avoid QScreen/availableGeometry and widget scans 28x/sec
        # when cursor is nowhere near the dock, dock is expanded, and auto_hide is off.
        if (
            not self._is_collapsed
            and not self.config.auto_hide
            and not self._has_hand_cursor_override
            and not self.logo_widget._is_hover
            and not self.geometry().adjusted(-16, -16, 16, 16).contains(cursor)
        ):
            if not any(b._is_hover for b in self._icon_buttons.values()):
                return

        screen = ScreenManager.get_screen(self.config.screen_index)
        avail = ScreenManager.get_available_geometry(self.config.screen_index)
        screen_geom = screen.geometry() if screen else avail
        edge = self.config.edge

        # 1. If currently collapsed, check for edge touch or dock sliver hover to slide in
        if self._is_collapsed:
            at_edge = False
            if edge == "right" and cursor.x() >= min(avail.right(), screen_geom.right()) - 6:
                at_edge = True
            elif edge == "left" and cursor.x() <= max(avail.left(), screen_geom.left()) + 6:
                at_edge = True
            elif edge == "top" and cursor.y() <= max(avail.top(), screen_geom.top()) + 6:
                at_edge = True
            elif edge == "bottom" and cursor.y() >= min(avail.bottom(), screen_geom.bottom()) - 6:
                at_edge = True

            if at_edge or self.geometry().contains(cursor):
                self._slide_in()
                self._hide_countdown_timer.stop()
            return

        # 2. Dock is expanded: inspect whether mouse is over dock or companion window
        in_dock = self.geometry().contains(cursor)
        in_attached = self.attached_window.isVisible() and self.attached_window.geometry().contains(cursor)

        if in_dock:
            if self.config.auto_hide:
                self._hide_countdown_timer.stop()

            # Inspect child widgets under cursor
            hovered_btn: Optional[DockIconButton] = None
            for btn in self._icon_buttons.values():
                if btn.isVisible() and btn.rect().contains(btn.mapFromGlobal(cursor)):
                    if hasattr(self, "scroll_area") and btn.parent() == self.icons_container:
                        vp = self.scroll_area.viewport()
                        if not vp.rect().contains(vp.mapFromGlobal(cursor)):
                            continue
                    hovered_btn = btn
                    break

            if hovered_btn is not None:
                # App icon button hovered: set hand cursor and trigger tooltip
                self._set_pointing_hand_cursor()
                hovered_btn.set_hover(True)
                for btn in self._icon_buttons.values():
                    if btn is not hovered_btn:
                        btn.set_hover(False)
                self.logo_widget.set_hover(False)
            elif self.logo_widget.isVisible() and self.logo_widget.rect().contains(self.logo_widget.mapFromGlobal(cursor)):
                # STRICT CONSTRAINT: Arrow cursor only on Dock 2 logo (never pointing hand!)
                self._restore_default_cursor()
                self.logo_widget.set_hover(True)
                for btn in self._icon_buttons.values():
                    btn.set_hover(False)
            else:
                # Over dock background, padding, or dividers
                self._restore_default_cursor()
                self.logo_widget.set_hover(False)
                for btn in self._icon_buttons.values():
                    btn.set_hover(False)
                DockTooltip.get_instance().hide_tooltip()
        else:
            # Mouse is outside dock
            self._restore_default_cursor()
            self.logo_widget.set_hover(False)
            for btn in self._icon_buttons.values():
                btn.set_hover(False)

            if not in_attached:
                DockTooltip.get_instance().hide_tooltip()

            if self.config.auto_hide and not in_attached:
                if not self._is_collapsed and not self._hide_countdown_timer.isActive():
                    self._hide_countdown_timer.start(550)

    def _slide_in(self) -> None:
        if not self._is_collapsed:
            return
        self._is_collapsed = False
        target_geom = ScreenManager.calculate_dock_geometry(self.config)
        avail = ScreenManager.get_available_geometry(self.config.screen_index)
        margin_x = self.config.edge_offset_x
        if self.config.edge == "right":
            max_right = avail.right() - margin_x
            if target_geom.left() + self.width() - 1 > max_right:
                target_geom.moveLeft(max_right - self.width() + 1)
        elif self.config.edge == "left":
            min_left = avail.left() + margin_x
            if target_geom.left() < min_left:
                target_geom.moveLeft(min_left)
        elif self.config.edge == "top":
            min_top = avail.top() + margin_x
            if target_geom.top() < min_top:
                target_geom.moveTop(min_top)
        elif self.config.edge == "bottom":
            max_bottom = avail.bottom() - margin_x
            if target_geom.top() + self.height() - 1 > max_bottom:
                target_geom.moveTop(max_bottom - self.height() + 1)

        if self._anim:
            self._anim.stop()
        self._anim = QPropertyAnimation(self, b"geometry")
        self._anim.setDuration(220)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.setStartValue(self.geometry())
        self._anim.setEndValue(target_geom)
        self._anim.start()

    def _slide_out(self) -> None:
        if self._is_collapsed or not self.config.auto_hide or self.attached_window.isVisible() or self._is_mouse_over():
            return
        self._is_collapsed = True
        collapsed_geom = self._get_collapsed_geometry()
        if self._anim:
            self._anim.stop()
        self._anim = QPropertyAnimation(self, b"geometry")
        self._anim.setDuration(250)
        self._anim.setEasingCurve(QEasingCurve.Type.InCubic)
        self._anim.setStartValue(self.geometry())
        self._anim.setEndValue(collapsed_geom)
        self._anim.start()

    def _get_collapsed_geometry(self) -> QRect:
        avail = ScreenManager.get_available_geometry(self.config.screen_index)
        geom = QRect(self.geometry())
        edge = self.config.edge
        if edge == "right":
            geom.moveLeft(avail.right() - 2)
        elif edge == "left":
            geom.moveLeft(avail.left() - geom.width() + 2)
        elif edge == "top":
            geom.moveTop(avail.top() - geom.height() + 2)
        elif edge == "bottom":
            geom.moveTop(avail.bottom() - 2)
        return geom

    def enterEvent(self, event) -> None:
        if self.config.auto_hide:
            self._hide_countdown_timer.stop()
            if self._is_collapsed:
                self._slide_in()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._restore_default_cursor()
        if self.config.auto_hide and not self.attached_window.isVisible():
            if not self._is_mouse_over():
                self._hide_countdown_timer.start(550)
        super().leaveEvent(event)

    def on_config_updated(self, config: DockConfig) -> None:
        """Handle live configuration updates from Web Console."""
        config = self._display_config(config)
        edge_changed = (self._current_edge != config.edge)
        new_apps_sig = [(a.id, a.enabled, a.is_bottom) for a in config.apps]
        apps_changed = (new_apps_sig != getattr(self, '_apps_signature', None))
        self._current_edge = config.edge
        self._apps_signature = new_apps_sig
        self.config = config
        IconManager.get_instance().clear_cache()
        if hasattr(self, "margin_manager"):
            self.margin_manager.update_config(config)

        if edge_changed or apps_changed:
            self._setup_ui()
        else:
            for btn in self._icon_buttons.values():
                btn.update_config(config)
            if hasattr(self, "logo_widget"):
                self.logo_widget.update_config(config)
            if hasattr(self, "top_divider"):
                self.top_divider.update_config(config)

        self.attached_window.update_config(config)
        self.reposition_dock()

        # Update auto-hide sensor timer
        if self.config.auto_hide:
            if self.isVisible() and not self._edge_sensor_timer.isActive():
                self._edge_sensor_timer.start(35)
        else:
            self._hide_countdown_timer.stop()
            if self._is_collapsed:
                self._slide_in()
            if self.isVisible() and not self._edge_sensor_timer.isActive():
                self._edge_sensor_timer.start(35)

        self.update()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        glow_pad = 8 if self.config.glow_enabled else 2
        capsule_rect = QRectF(glow_pad, glow_pad, self.width() - 2 * glow_pad, self.height() - 2 * glow_pad)
        radius = self.config.dock_corner_radius
        is_dark = self.config.get_effective_theme() == "dark"

        # 1. Radiant Ambient Halo / Glow
        if self.config.glow_enabled:
            glow_color = QColor(255, 255, 255) if is_dark else QColor(0, 0, 0)
            max_alpha = 18 if is_dark else 14
            for step in range(glow_pad, 0, -2):
                alpha = int(max_alpha * (1.0 - (step / glow_pad) ** 1.3))
                glow_col = QColor(glow_color.red(), glow_color.green(), glow_color.blue(), alpha)
                pen = QPen(glow_col, step * 2)
                pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
                painter.setPen(pen)
                painter.setBrush(Qt.BrushStyle.NoBrush)
                g_path = QPainterPath()
                g_path.addRoundedRect(capsule_rect, radius, radius)
                painter.drawPath(g_path)

        path = QPainterPath()
        path.addRoundedRect(capsule_rect, radius, radius)

        # 2. Main Capsule Fill
        bg_col = paint_color(self.config.get_effective_dock_bg())
        bg_col.setAlphaF(self.config.dock_opacity)
        painter.setBrush(QBrush(bg_col))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawPath(path)

        # 3. Crisp Luminous High-Contrast Glass Border
        rim_col = QColor(255, 255, 255, 75) if is_dark else QColor(0, 0, 0, 45)
        painter.setPen(QPen(rim_col, 1.2))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(path)
        painter.end()

    def closeEvent(self, event) -> None:
        if getattr(self, '_closed', False):
            super().closeEvent(event)
            return
        self._closed = True
        for signal, slot in ((self.config_manager.config_updated, self.on_config_updated),
                             (self.brain_manager.app_open_requested, self._open_voice_app),
                             (self.brain_manager.tasks_view_requested, self._show_task_summary),
                             (self.brain_manager.summary_view_requested, self._show_work_summary),
                             (self.brain_manager.app_data_changed, self._refresh_app_data),
                             (self.brain_manager.visibility_changed, self._on_brain_visibility)):
            try:
                signal.disconnect(slot)
            except (RuntimeError, TypeError):
                pass
        self.awake_timer.stop()
        self._restore_default_cursor()
        if hasattr(self, "margin_manager"):
            self.margin_manager.stop()
        if hasattr(self, "_edge_sensor_timer"):
            self._edge_sensor_timer.stop()
        if hasattr(self, "_hide_countdown_timer"):
            self._hide_countdown_timer.stop()
        if hasattr(self, "_ax_notice_timer"):
            self._ax_notice_timer.stop()
        if hasattr(self, "attached_window"):
            self.attached_window.close()
        try:
            DockTooltip.get_instance().close()
        except Exception:
            pass
        super().closeEvent(event)
