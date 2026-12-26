"""Unified Cross-Workspace Summary Drawer App for Dock T(w)oo.

Displays executive digests across Tasks, Notes, Scheduler, Meetings,
Active-Window System Tracer, and Voice Assistant conversations for Yesterday,
Last Week, Today, This Month, or Custom Date Ranges.
"""

from __future__ import annotations

from html import escape
from typing import Optional

from PySide6.QtCore import QDate, QSignalBlocker, Qt, QTimer
from PySide6.QtGui import QGuiApplication, QTextCursor
from PySide6.QtWidgets import (
    QComboBox,
    QDateEdit,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from dock_twoo.summary import SummaryService, format_duration_human
from dock_twoo.ui.apps.base_app import BaseAttachedApp
from dock_twoo.ui.workspace import CurrentPageStack


class SummaryAppWidget(BaseAttachedApp):
    """Cross-workspace daily & weekly work summary companion drawer."""

    def __init__(self, config, parent: Optional[QWidget] = None):
        super().__init__('summary', 'Summary', config, parent)
        self.service = SummaryService(config.get_storage_path())
        self._last_report = None
        self._model_narrative: Optional[str] = None

        self.stack = CurrentPageStack(self)
        self.stack.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        self.content_layout.addWidget(self.stack)

        self._build_main_page()
        for field in self.findChildren(QComboBox) + self.findChildren(QDateEdit):
            field.setMinimumWidth(0)
            field.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)

        self.search_timer = QTimer(self)
        self.search_timer.setSingleShot(True)
        self.search_timer.setInterval(200)
        self.search_timer.timeout.connect(self.refresh)
        self.search.textChanged.connect(lambda: self.search_timer.start())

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

    def _metric_box(self, title: str) -> tuple[QFrame, QLabel]:
        box = QFrame(self)
        box.setProperty('role', 'card')
        lay = QVBoxLayout(box)
        lay.setContentsMargins(10, 8, 10, 8)
        lay.setSpacing(2)
        val = QLabel('0', box)
        val.setProperty('role', 'panelTitle')
        cap = QLabel(title, box)
        cap.setProperty('role', 'section')
        lay.addWidget(val)
        lay.addWidget(cap)
        return box, val

    def _build_main_page(self) -> None:
        self.main_page = QWidget(self)
        layout = QVBoxLayout(self.main_page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        # Quick 1-click period chips (Yesterday & Last Week prioritized per user workflow)
        chip_row = QHBoxLayout()
        chip_row.setSpacing(6)
        self.chip_yesterday = self._button('Yesterday', lambda: self.select_period('yesterday'))
        self.chip_last_week = self._button('Last Week', lambda: self.select_period('last_week'))
        self.chip_today = self._button('Today', lambda: self.select_period('today'))
        for chip in (self.chip_yesterday, self.chip_last_week, self.chip_today):
            chip.setCheckable(True)
            chip.setMinimumHeight(34)
            chip_row.addWidget(chip, 1)
        layout.addLayout(chip_row)

        # Period dropdown + optional search
        filter_row = QHBoxLayout()
        filter_row.setSpacing(8)
        self.period_combo = QComboBox(self)
        self.period_combo.setAccessibleName('Summary period')
        for label, key in [
            ('Yesterday', 'yesterday'),
            ('Last Week (7 completed days)', 'last_week'),
            ('Today', 'today'),
            ('This Week', 'this_week'),
            ('Last 7 Days (incl. today)', '7d'),
            ('This Month', 'month'),
            ('Custom Range', 'custom'),
        ]:
            self.period_combo.addItem(label, key)
        self.period_combo.setCursor(Qt.CursorShape.PointingHandCursor)
        self.period_combo.currentIndexChanged.connect(self._on_period_changed)
        filter_row.addWidget(self.period_combo, 1)

        self.refresh_btn = self._button('Refresh', self.refresh)
        filter_row.addWidget(self.refresh_btn)
        layout.addLayout(filter_row)

        # Custom date range row
        self.date_row = QWidget(self)
        date_lay = QHBoxLayout(self.date_row)
        date_lay.setContentsMargins(0, 0, 0, 0)
        date_lay.setSpacing(6)
        self.from_date = QDateEdit(QDate.currentDate().addDays(-7), self)
        self.from_date.setCalendarPopup(True)
        self.from_date.setDisplayFormat('d MMM yyyy')
        self.from_date.setMinimumHeight(38)
        self.from_date.dateChanged.connect(self.refresh)
        self.to_date = QDateEdit(QDate.currentDate(), self)
        self.to_date.setCalendarPopup(True)
        self.to_date.setDisplayFormat('d MMM yyyy')
        self.to_date.setMinimumHeight(38)
        self.to_date.dateChanged.connect(self.refresh)
        date_lay.addWidget(QLabel('From', self))
        date_lay.addWidget(self.from_date, 1)
        date_lay.addWidget(QLabel('To', self))
        date_lay.addWidget(self.to_date, 1)
        self.date_row.hide()
        layout.addWidget(self.date_row)

        # Search across all summarized items
        self.search = QLineEdit(self)
        self.search.setPlaceholderText('Filter summary by topic, project, note, or app…')
        self.search.setAccessibleName('Filter summary')
        self.search.setClearButtonEnabled(True)
        self.search.setMinimumHeight(38)
        layout.addWidget(self.search)

        # 4 Compact Cross-Source KPI Cards
        metrics_row1 = QHBoxLayout()
        metrics_row1.setSpacing(8)
        b_tasks, self.val_tasks = self._metric_box('TASKS DONE / TOTAL')
        b_meetings, self.val_meetings = self._metric_box('MEETINGS')
        metrics_row1.addWidget(b_tasks, 1)
        metrics_row1.addWidget(b_meetings, 1)
        layout.addLayout(metrics_row1)

        metrics_row2 = QHBoxLayout()
        metrics_row2.setSpacing(8)
        b_notes, self.val_notes = self._metric_box('NOTES & REMINDERS')
        b_focus, self.val_focus = self._metric_box('ACTIVE FOCUS')
        metrics_row2.addWidget(b_notes, 1)
        metrics_row2.addWidget(b_focus, 1)
        layout.addLayout(metrics_row2)

        # Rich HTML Summary Browser
        self.browser = QTextBrowser(self)
        self.browser.setAccessibleName('Unified work summary')
        self.browser.setOpenLinks(False)
        self.browser.setOpenExternalLinks(False)
        self.browser.anchorClicked.connect(self._open_summary_link_in_app_browser)
        self.browser.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.browser.setMinimumWidth(0)
        self.browser.setMinimumHeight(200)
        layout.addWidget(self.browser, 1)

        # Bottom Action Bar: Speak Aloud via Brain + Copy Markdown
        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.speak_btn = self._button('Speak Summary', self.speak_summary, 'primary')
        self.copy_btn = self._button('Copy Markdown', self.copy_markdown)
        actions.addWidget(self.speak_btn, 1)
        actions.addWidget(self.copy_btn, 1)
        layout.addLayout(actions)

        self.status_lbl = QLabel('Aggregates Tasks, Notes, Scheduler, Meetings & System Tracer.', self)
        self.status_lbl.setProperty('role', 'muted')
        self.status_lbl.setWordWrap(True)
        layout.addWidget(self.status_lbl)

        self.stack.addWidget(self.main_page)

    def select_period(self, period_key: str, *, model_narrative: Optional[str] = None) -> None:
        idx = self.period_combo.findData(period_key)
        self._model_narrative = model_narrative
        if idx >= 0 and self.period_combo.currentIndex() != idx:
            self.period_combo.setCurrentIndex(idx)
        else:
            self._sync_chips(period_key)
            self.refresh()

    def show_query(self, payload: dict) -> None:
        period = payload.get('period') or 'yesterday'
        self._model_narrative = payload.get('narrative')
        if payload.get('start') and payload.get('end') and period == 'custom':
            blocker1 = QSignalBlocker(self.from_date)
            blocker2 = QSignalBlocker(self.to_date)
            self.from_date.setDate(QDate.fromString(payload['start'], 'yyyy-MM-dd'))
            self.to_date.setDate(QDate.fromString(payload['end'], 'yyyy-MM-dd'))
            del blocker1, blocker2
        self.select_period(period, model_narrative=self._model_narrative)

    def _sync_chips(self, period_key: str) -> None:
        self.chip_yesterday.setChecked(period_key == 'yesterday')
        self.chip_last_week.setChecked(period_key == 'last_week')
        self.chip_today.setChecked(period_key == 'today')

    def _on_period_changed(self) -> None:
        key = self.period_combo.currentData()
        self._model_narrative = None
        self.date_row.setVisible(key == 'custom')
        self._sync_chips(key)
        self.refresh()

    def refresh(self, *_) -> None:
        key = self.period_combo.currentData() or 'yesterday'
        self._sync_chips(key)
        self.date_row.setVisible(key == 'custom')
        start = self.from_date.date().toString('yyyy-MM-dd') if key == 'custom' else None
        end = self.to_date.date().toString('yyyy-MM-dd') if key == 'custom' else None
        try:
            rep = self.service.generate(
                period=key,
                start=start,
                end=end,
                query=self.search.text().strip(),
            )
            self._last_report = rep
            t_counts = rep['tasks']['counts']
            self.val_tasks.setText(f"{t_counts['done']} / {rep['tasks']['total']}")
            m_total = rep['meetings']['total']
            m_dur = format_duration_human(rep['meetings']['total_minutes'] * 60) if rep['meetings']['total_minutes'] else '0m'
            self.val_meetings.setText(f"{m_total} ({m_dur})" if m_total else '0')
            self.val_notes.setText(f"{rep['notes']['total']} notes · {rep['schedules']['total']} sched")
            focus_sec = rep['tracer'].get('total_active_seconds', 0)
            self.val_focus.setText(format_duration_human(focus_sec) if focus_sec else '0m')

            html = ''
            if self._model_narrative:
                html += (
                    '<h4>Assistant Narrative</h4><p>'
                    + escape(self._model_narrative).replace('\n', '<br>')
                    + '</p>'
                )
            html += rep['html']
            self.browser.setHtml(html)
            self.browser.moveCursor(QTextCursor.MoveOperation.Start)
            self.status_lbl.setText(rep['label'])
        except (ValueError, OSError) as exc:
            self.status_lbl.setText(str(exc))

    def speak_summary(self) -> None:
        if not self._last_report:
            self.refresh()
        if not self._last_report:
            return
        text = self._model_narrative or self._last_report['spoken_summary']
        try:
            from dock_twoo.brain.manager import BrainManager
            mgr = BrainManager._instance
            if mgr is not None and getattr(mgr, 'assistant_available', True):
                mgr.speech_start_requested.emit(text)
                self.status_lbl.setText('Speaking summary aloud…')
                return
        except Exception:
            pass
        self.status_lbl.setText(text)

    def copy_markdown(self) -> None:
        if not self._last_report:
            self.refresh()
        if self._last_report:
            cb = QGuiApplication.clipboard()
            if cb is not None:
                cb.setText(self._last_report['markdown'])
                self.status_lbl.setText('Copied Markdown summary to clipboard.')

    def _open_summary_link_in_app_browser(self, qurl) -> None:
        raw = qurl.toString() if hasattr(qurl, 'toString') else str(qurl or '')
        if raw.startswith(('http://', 'https://')):
            from dock_twoo.browser import open_in_app_browser

            open_in_app_browser(raw, storage_root=self.config.get_storage_path())

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.refresh()

    def update_config(self, config) -> None:
        super().update_config(config)
        new_root = config.get_storage_path()
        if self.service.root != new_root:
            self.service = SummaryService(new_root)
            self.refresh()
