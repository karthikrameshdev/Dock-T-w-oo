"""Active-Window System Tracer Companion Drawer App for Dock T(w)oo.

Provides live active-window tracking controls, foreground application usage
leaderboards with visual share bars & engagement scores, and detailed reports.
"""

from __future__ import annotations

import json
from typing import Any, Dict, Optional

from PySide6.QtCore import QDate, QSize, Qt, QTimer
from PySide6.QtGui import QGuiApplication, QTextCursor
from PySide6.QtWidgets import (
    QComboBox,
    QDateEdit,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from dock_twoo.tracer import SystemTracer, get_system_tracer
from dock_twoo.ui.apps.base_app import BaseAttachedApp
from dock_twoo.ui.workspace import CurrentPageStack, get_workspace_tokens


class AppUsageCard(QFrame):
    """Visual card displaying active foreground time, share bar, engagement, and top window."""

    def __init__(self, entry: Dict[str, Any], accent_color: str, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setProperty('role', 'card')
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 10, 14, 10)
        layout.setSpacing(5)

        top = QHBoxLayout()
        title = QLabel(entry['app_name'], self)
        title.setTextFormat(Qt.TextFormat.PlainText)
        font = title.font()
        font.setBold(True)
        title.setFont(font)
        top.addWidget(title, 1)

        dur = QLabel(f"{entry['active_human']}  ({entry['share_percent']}%)", self)
        dur.setProperty('role', 'section')
        top.addWidget(dur)
        layout.addLayout(top)

        bar = QProgressBar(self)
        bar.setRange(0, 100)
        bar.setValue(max(2, min(100, round(entry['share_percent']))))
        bar.setTextVisible(False)
        bar.setFixedHeight(6)
        bar.setStyleSheet(
            f'QProgressBar {{ background: rgba(128,128,140,0.18); border: none; border-radius: 3px; }}'
            f'QProgressBar::chunk {{ background: {accent_color}; border-radius: 3px; }}'
        )
        layout.addWidget(bar)

        meta = QLabel(
            f"{entry['category']}  ·  {entry['engagement_label']} activity ({entry['engagement_score']}%)  ·  "
            f"{entry['sessions']} {'span' if entry['sessions'] == 1 else 'spans'}",
            self,
        )
        meta.setProperty('role', 'muted')
        meta.setWordWrap(True)
        layout.addWidget(meta)

        if entry.get('top_windows'):
            w0 = entry['top_windows'][0]
            win_lbl = QLabel(f"Active window: {w0['title'][:72]} ({w0['active_human']})", self)
            win_lbl.setTextFormat(Qt.TextFormat.PlainText)
            win_lbl.setProperty('role', 'muted')
            win_lbl.setWordWrap(True)
            layout.addWidget(win_lbl)


class SystemTracerAppWidget(BaseAttachedApp):
    """System Tracer drawer showing active-window-only usage & detailed report."""

    def __init__(self, config, parent: Optional[QWidget] = None, *, tracer: Optional[SystemTracer] = None):
        super().__init__('tracer', 'System Tracer', config, parent)
        self.config_manager = None
        self.tracer = tracer or get_system_tracer()
        self.tracer.apply_config(config)
        self._signature = ''
        self._latest_report: Optional[Dict[str, Any]] = None

        self.stack = CurrentPageStack(self)
        self.stack.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        self.content_layout.addWidget(self.stack)

        self._build_overview()
        self._build_report_page()

        for field in self.findChildren(QComboBox) + self.findChildren(QDateEdit):
            field.setMinimumWidth(0)
            field.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)

        self.timer = QTimer(self)
        self.timer.setInterval(2500)
        self.timer.timeout.connect(self._poll)

        self.refresh()

    def _button(self, text: str, callback, role: Optional[str] = None) -> QPushButton:
        btn = QPushButton(text, self)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setMinimumWidth(0)
        btn.setMinimumHeight(38)
        if role:
            btn.setProperty('role', role)
        btn.clicked.connect(callback)
        return btn

    def _build_overview(self) -> None:
        self.overview = QWidget(self)
        layout = QVBoxLayout(self.overview)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        # 1. Live Tracking Control Banner
        self.control_card = QFrame(self)
        self.control_card.setProperty('role', 'card')
        ctrl_lay = QVBoxLayout(self.control_card)
        ctrl_lay.setContentsMargins(14, 12, 14, 12)
        ctrl_lay.setSpacing(8)

        ctrl_top = QHBoxLayout()
        self.tracking_badge = QLabel('● Tracking Active', self.control_card)
        self.tracking_badge.setProperty('role', 'success')
        font = self.tracking_badge.font()
        font.setBold(True)
        self.tracking_badge.setFont(font)
        ctrl_top.addWidget(self.tracking_badge, 1)

        self.toggle_btn = self._button('Pause Tracking', self.toggle_tracking)
        self.toggle_btn.setAccessibleName('Toggle active window tracking')
        self.toggle_btn.setMinimumHeight(34)
        ctrl_top.addWidget(self.toggle_btn)
        ctrl_lay.addLayout(ctrl_top)

        self.live_window_lbl = QLabel(
            'Tracks active foreground windows only (minimized & background excluded).',
            self.control_card,
        )
        self.live_window_lbl.setProperty('role', 'muted')
        self.live_window_lbl.setWordWrap(True)
        self.live_window_lbl.setTextFormat(Qt.TextFormat.PlainText)
        ctrl_lay.addWidget(self.live_window_lbl)

        idle_row = QHBoxLayout()
        idle_lbl = QLabel('Idle / AFK cutoff', self.control_card)
        idle_lbl.setProperty('role', 'muted')
        idle_row.addWidget(idle_lbl, 1)
        self.idle_combo = QComboBox(self.control_card)
        self.idle_combo.setAccessibleName('Idle cutoff threshold')
        for label, secs in [('2 min', 120), ('3 min', 180), ('5 min', 300), ('10 min', 600)]:
            self.idle_combo.addItem(label, secs)
        idx = self.idle_combo.findData(int(self.tracer.idle_threshold_sec))
        self.idle_combo.setCurrentIndex(idx if idx >= 0 else 1)
        self.idle_combo.currentIndexChanged.connect(self._on_idle_changed)
        idle_row.addWidget(self.idle_combo)
        ctrl_lay.addLayout(idle_row)
        layout.addWidget(self.control_card)

        # 2. Period Filter + Report Button
        filter_row = QHBoxLayout()
        filter_row.setSpacing(8)
        self.period = QComboBox(self)
        self.period.setAccessibleName('Tracer report period')
        for label, key in [
            ('Today', 'today'),
            ('Yesterday', 'yesterday'),
            ('Last Week', 'last_week'),
            ('Last 7 Days', '7d'),
            ('This Month', 'month'),
            ('Custom Range', 'custom'),
        ]:
            self.period.addItem(label, key)
        self.period.setCursor(Qt.CursorShape.PointingHandCursor)
        self.period.currentIndexChanged.connect(self._on_period_changed)
        filter_row.addWidget(self.period, 1)

        self.report_btn = self._button('Full Report', self.show_report, 'primary')
        self.report_btn.setAccessibleName('Open system tracer report')
        filter_row.addWidget(self.report_btn)
        layout.addLayout(filter_row)

        self.date_row = QWidget(self)
        d_lay = QHBoxLayout(self.date_row)
        d_lay.setContentsMargins(0, 0, 0, 0)
        d_lay.setSpacing(6)
        self.from_date = QDateEdit(QDate.currentDate().addDays(-6), self)
        self.from_date.setCalendarPopup(True)
        self.from_date.setDisplayFormat('d MMM yyyy')
        self.from_date.dateChanged.connect(self.refresh)
        self.to_date = QDateEdit(QDate.currentDate(), self)
        self.to_date.setCalendarPopup(True)
        self.to_date.setDisplayFormat('d MMM yyyy')
        self.to_date.dateChanged.connect(self.refresh)
        d_lay.addWidget(QLabel('From', self))
        d_lay.addWidget(self.from_date, 1)
        d_lay.addWidget(QLabel('To', self))
        d_lay.addWidget(self.to_date, 1)
        self.date_row.hide()
        layout.addWidget(self.date_row)

        # 3. Summary Metrics Strip
        self.metrics_lbl = QLabel(self)
        self.metrics_lbl.setProperty('role', 'muted')
        self.metrics_lbl.setWordWrap(True)
        layout.addWidget(self.metrics_lbl)

        # 4. Active App Leaderboard List / Empty State
        self.results = QStackedWidget(self)
        self.list = QListWidget(self)
        self.list.setFrameShape(QFrame.Shape.NoFrame)
        self.list.setSpacing(6)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.setAccessibleName('Active application usage list')
        self.list.itemClicked.connect(self._open_app_detail)
        self.results.addWidget(self.list)

        self.empty = QFrame(self)
        self.empty.setProperty('role', 'card')
        empty_lay = QVBoxLayout(self.empty)
        empty_lay.setContentsMargins(20, 24, 20, 24)
        empty_lay.setSpacing(10)
        empty_lay.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.empty_title = QLabel('No active windows traced yet', self.empty)
        self.empty_title.setProperty('role', 'section')
        self.empty_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_hint = QLabel(
            'Keep Tracking Active while you work. Only the frontmost visible window is counted — '
            'minimized and background apps are never included.',
            self.empty,
        )
        self.empty_hint.setProperty('role', 'muted')
        self.empty_hint.setWordWrap(True)
        self.empty_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        empty_lay.addWidget(self.empty_title)
        empty_lay.addWidget(self.empty_hint)
        self.results.addWidget(self.empty)
        layout.addWidget(self.results, 1)

        self.stack.addWidget(self.overview)

    def _build_report_page(self) -> None:
        self.report_page = QWidget(self)
        layout = QVBoxLayout(self.report_page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        self.report_scope = QLabel(self)
        self.report_scope.setProperty('role', 'muted')
        self.report_scope.setWordWrap(True)
        layout.addWidget(self.report_scope)

        self.report_browser = QTextBrowser(self)
        self.report_browser.setAccessibleName('System tracer usage report')
        self.report_browser.setOpenExternalLinks(False)
        self.report_browser.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.report_browser.setMinimumWidth(0)
        layout.addWidget(self.report_browser, 1)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        self.speak_report_btn = self._button('Speak Report', self.speak_report, 'primary')
        self.copy_report_btn = self._button('Copy', self.copy_report)
        self.clear_btn = self._button('Clear', self.clear_current_period, 'danger')
        btn_row.addWidget(self.speak_report_btn, 1)
        btn_row.addWidget(self.copy_report_btn, 0)
        btn_row.addWidget(self.clear_btn, 0)
        layout.addLayout(btn_row)

        self.stack.addWidget(self.report_page)

    def _persist_tracer_setting(self, **changes) -> None:
        if self.config_manager is not None:
            self.config_manager.update({'app_settings': {'tracer': changes}})
        else:
            self.config.app_settings.setdefault('tracer', {}).update(changes)

    def toggle_tracking(self) -> None:
        new_state = not self.tracer.tracking_enabled
        self.tracer.set_tracking(new_state)
        self._persist_tracer_setting(tracking_enabled=new_state)
        self._signature = ''
        self.refresh()

    def _on_idle_changed(self) -> None:
        secs = int(self.idle_combo.currentData() or 180)
        self.tracer.idle_threshold_sec = float(secs)
        self._persist_tracer_setting(idle_threshold_sec=secs)

    def _on_period_changed(self) -> None:
        key = self.period.currentData()
        self.date_row.setVisible(key == 'custom')
        self._signature = ''
        self.refresh()

    def _current_report(self) -> Dict[str, Any]:
        key = self.period.currentData() or 'today'
        start = self.from_date.date().toString('yyyy-MM-dd') if key == 'custom' else None
        end = self.to_date.date().toString('yyyy-MM-dd') if key == 'custom' else None
        return self.tracer.store.report(period=key, start=start, end=end)

    def refresh(self, *_) -> None:
        enabled = self.tracer.tracking_enabled
        self.tracking_badge.setText('● Tracking Active' if enabled else '○ Tracking Paused')
        self.tracking_badge.setProperty('role', 'success' if enabled else 'muted')
        self.tracking_badge.style().unpolish(self.tracking_badge)
        self.tracking_badge.style().polish(self.tracking_badge)
        self.toggle_btn.setText('Pause' if enabled else 'Start Tracking')

        sample = self.tracer.current_sample
        if not enabled:
            self.live_window_lbl.setText('Active window tracing is paused. Click Start Tracking to resume.')
        elif sample and sample.is_active and not sample.is_minimized and not sample.is_background:
            self.live_window_lbl.setText(f"Active now: {sample.app_name} — {sample.window_title[:75]}")
        else:
            self.live_window_lbl.setText('Monitoring foreground active windows (background & minimized excluded).')

        try:
            rep = self._current_report()
            self._latest_report = rep
            self.metrics_lbl.setText(
                f"{rep['total_active_human']} active focus  ·  {rep['app_count']} "
                f"{'app' if rep['app_count'] == 1 else 'apps'}  ·  "
                f"{rep['engagement_score']}% engagement  ·  {rep['deep_focus_sessions']} deep focus"
            )
            accent = get_workspace_tokens(self.config).accent_color
            sig = json.dumps([rep['apps'], accent], sort_keys=True)
            if sig != self._signature:
                pos = self.list.verticalScrollBar().value()
                self.list.clear()
                for app_entry in rep['apps']:
                    item = QListWidgetItem()
                    item.setData(Qt.ItemDataRole.UserRole, app_entry)
                    item.setData(Qt.ItemDataRole.AccessibleTextRole, app_entry['app_name'])
                    card = AppUsageCard(app_entry, accent, self.list)
                    item.setSizeHint(QSize(0, 108 if app_entry.get('top_windows') else 88))
                    self.list.addItem(item)
                    self.list.setItemWidget(item, card)
                self.list.verticalScrollBar().setValue(pos)
                self._signature = sig
            self.results.setCurrentWidget(self.list if rep['apps'] else self.empty)
        except (ValueError, OSError) as exc:
            self.metrics_lbl.setText(str(exc))

    def _open_app_detail(self, item: QListWidgetItem) -> None:
        entry = item.data(Qt.ItemDataRole.UserRole)
        if not entry:
            return
        self.show_report(focus_app=entry['app_name'])

    def show_overview(self) -> None:
        self.set_nav_header('System Tracer')
        self.set_subtitle('Active foreground window analytics.')
        self.stack.setCurrentWidget(self.overview)
        self.refresh()

    def show_report(self, _checked: bool = False, *, focus_app: Optional[str] = None) -> None:
        rep = self._current_report()
        self._latest_report = rep
        self.report_scope.setText(rep['label'])
        html = rep['html_report']
        if focus_app:
            matched = next((a for a in rep['apps'] if a['app_name'] == focus_app), None)
            if matched:
                from html import escape
                win_rows = ''.join(
                    f"<li><b>{escape(w['title'])}</b> — {escape(w['active_human'])}</li>"
                    for w in matched['top_windows']
                )
                html = (
                    f"<h3>{escape(matched['app_name'])}</h3>"
                    f"<p><b>Active Time:</b> {escape(matched['active_human'])} ({matched['share_percent']}%) · "
                    f"<b>Activity:</b> {escape(matched['engagement_label'])} ({matched['engagement_score']}%) · "
                    f"<b>Longest Focus:</b> {escape(matched['longest_session_human'])}</p>"
                    f"<h4>Active Windows</h4><ul>{win_rows}</ul><hr>"
                ) + html
        self.report_browser.setHtml(html)
        self.report_browser.moveCursor(QTextCursor.MoveOperation.Start)
        self.set_nav_header('Usage Report', True, self.show_overview)
        self.set_subtitle('Foreground active window breakdown.')
        self.stack.setCurrentWidget(self.report_page)

    def speak_report(self) -> None:
        rep = self._latest_report or self._current_report()
        text = rep['spoken_summary']
        try:
            from dock_twoo.brain.manager import BrainManager
            mgr = BrainManager._instance
            if mgr is not None and getattr(mgr, 'assistant_available', True):
                mgr.speech_start_requested.emit(text)
                self.report_scope.setText('Speaking report aloud…')
                return
        except Exception:
            pass
        self.report_scope.setText(text)

    def copy_report(self) -> None:
        rep = self._latest_report or self._current_report()
        cb = QGuiApplication.clipboard()
        if cb is not None:
            cb.setText(rep['markdown_report'])
            self.report_scope.setText('Copied Markdown report to clipboard.')

    def clear_current_period(self) -> None:
        key = self.period.currentData() or 'today'
        if key == 'today':
            self.tracer.store.clear(day=QDate.currentDate().toString('yyyy-MM-dd'))
        else:
            self.tracer.store.clear()
        self._signature = ''
        self.show_overview()

    def _poll(self) -> None:
        if self.isVisible() and self.stack.currentWidget() == self.overview:
            self.refresh()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.refresh()
        self.timer.start()

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        self.timer.stop()

    def update_config(self, config) -> None:
        super().update_config(config)
        self.tracer.apply_config(config)
        self._signature = ''
        self.refresh()
