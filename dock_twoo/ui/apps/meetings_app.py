"""Meeting Management Companion Drawer App for Dock T(w)oo.

Displays meetings cleanly grouped date-wise, connects locally with Microsoft Teams,
Slack, Google Meet, Zoom, Webex, and `.ics` calendars, and integrates real-time
multi-voice speaker recognition & voice translation directly into the meeting flow.
"""

from __future__ import annotations

from html import escape
import json
from typing import Any, Dict, Optional

from PySide6.QtCore import QDate, QSize, QTime, Qt, QTimer
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDateEdit,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QStackedWidget,
    QTextBrowser,
    QTimeEdit,
    QVBoxLayout,
    QWidget,
)

from dock_twoo.brain.voice_intelligence import SUPPORTED_LANGUAGES, get_voice_translator
from dock_twoo.meetings import PLATFORMS, MeetingStore, detect_platform_and_url
from dock_twoo.scheduler import REPEATS
from dock_twoo.ui.apps.base_app import BaseAttachedApp
from dock_twoo.ui.workspace import CurrentPageStack


class MeetingCard(QFrame):
    """Date-grouped meeting card showing time slot, platform badge, title, and participants."""

    def __init__(self, meeting: Dict[str, Any], parent: Optional[QWidget] = None, *, date_heading: str = ''):
        super().__init__(parent)
        self.setProperty('role', 'card')
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 11, 14, 11)
        layout.setSpacing(5)

        if date_heading:
            hdr = QLabel(date_heading, self)
            hdr.setProperty('role', 'section')
            layout.addWidget(hdr)

        top = QHBoxLayout()
        time_lbl = QLabel(f"{meeting['start_time']} – {meeting['end_time']}  ({meeting['duration_min']}m)", self)
        time_lbl.setProperty('role', 'section')
        top.addWidget(time_lbl, 1)

        badge = QLabel(meeting['platform_badge'], self)
        badge.setProperty('role', 'muted')
        top.addWidget(badge)
        layout.addLayout(top)

        title = QLabel(meeting['title'], self)
        title.setTextFormat(Qt.TextFormat.PlainText)
        title.setWordWrap(True)
        title.setMaximumHeight(40)
        font = title.font()
        font.setBold(True)
        title.setFont(font)
        layout.addWidget(title)

        meta_parts = [meeting['platform_name']]
        if meeting.get('participants'):
            meta_parts.append(meeting['participants'][:55])
        if meeting.get('translation_lang'):
            lang_name = SUPPORTED_LANGUAGES.get(meeting['translation_lang'], {}).get('name', meeting['translation_lang'])
            meta_parts.append(f'Translate → {lang_name}')
        meta = QLabel('  ·  '.join(meta_parts), self)
        meta.setTextFormat(Qt.TextFormat.PlainText)
        meta.setProperty('role', 'muted')
        meta.setWordWrap(True)
        layout.addWidget(meta)


class MeetingsAppWidget(BaseAttachedApp):
    """Date-wise Meeting Management drawer with local app connectors & live multi-voice translation."""

    def __init__(self, config, parent: Optional[QWidget] = None):
        super().__init__('meetings', 'Meetings', config, parent)
        self.store = MeetingStore(config.get_storage_path() / 'meetings')
        self.translator = get_voice_translator(storage_dir=config.get_voice_dir())
        self._editing_id: Optional[str] = None
        self._signature = ''

        self.stack = CurrentPageStack(self)
        self.stack.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        self.content_layout.addWidget(self.stack)

        self._build_overview()
        self._build_editor()
        self._build_connectors_page()
        self._build_live_voice_page()

        for field in (
            self.findChildren(QComboBox)
            + self.findChildren(QDateEdit)
            + self.findChildren(QTimeEdit)
            + self.findChildren(QSpinBox)
        ):
            field.setMinimumWidth(0)
            field.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)

        self.search_timer = QTimer(self)
        self.search_timer.setSingleShot(True)
        self.search_timer.setInterval(180)
        self.search_timer.timeout.connect(self._filter_changed)
        self.search.textChanged.connect(lambda: self.search_timer.start())

        self.timer = QTimer(self)
        self.timer.setInterval(3000)
        self.timer.timeout.connect(self._poll)

        self.refresh()

    def _button(self, text: str, callback, role: Optional[str] = None) -> QPushButton:
        btn = QPushButton(text, self)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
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

        # Search + Schedule Meeting button
        top_row = QHBoxLayout()
        top_row.setSpacing(8)
        self.search = QLineEdit(self)
        self.search.setPlaceholderText('Search meetings, people, agenda…')
        self.search.setAccessibleName('Search meetings')
        self.search.setClearButtonEnabled(True)
        self.search.setMinimumHeight(38)
        top_row.addWidget(self.search, 1)
        self.add_btn = self._button('+ Meeting', self.new_meeting, 'primary')
        self.add_btn.setAccessibleName('Schedule meeting')
        top_row.addWidget(self.add_btn)
        layout.addLayout(top_row)

        # Connectors + Live Multi-Voice & Translation quick buttons
        hub_row = QHBoxLayout()
        hub_row.setSpacing(8)
        self.connectors_btn = self._button('Connect Apps', self.show_connectors)
        self.live_voice_btn = self._button('Live Voice & Translate', self.show_live_voice)
        hub_row.addWidget(self.connectors_btn, 1)
        hub_row.addWidget(self.live_voice_btn, 1)
        layout.addLayout(hub_row)

        # Date-wise period filter + Platform filter
        filter_row = QHBoxLayout()
        filter_row.setSpacing(8)
        self.period = QComboBox(self)
        self.period.setAccessibleName('Meeting date filter')
        for label, key in [
            ('Upcoming & Today', 'upcoming'),
            ('Today', 'today'),
            ('Tomorrow', 'tomorrow'),
            ('This Week', 'this_week'),
            ('Yesterday', 'yesterday'),
            ('Last 7 Days', '7d'),
            ('Specific Date', 'date'),
            ('All Dates', 'all'),
        ]:
            self.period.addItem(label, key)
        self.period.setCursor(Qt.CursorShape.PointingHandCursor)
        self.period.currentIndexChanged.connect(self._filter_changed)
        filter_row.addWidget(self.period, 1)

        self.platform_filter = QComboBox(self)
        self.platform_filter.setAccessibleName('Meeting platform filter')
        self.platform_filter.addItem('All Apps', '')
        for pid, spec in PLATFORMS.items():
            self.platform_filter.addItem(spec['name'], pid)
        self.platform_filter.setCursor(Qt.CursorShape.PointingHandCursor)
        self.platform_filter.currentIndexChanged.connect(self._filter_changed)
        filter_row.addWidget(self.platform_filter, 1)
        layout.addLayout(filter_row)

        self.specific_date_row = QWidget(self)
        sd_lay = QHBoxLayout(self.specific_date_row)
        sd_lay.setContentsMargins(0, 0, 0, 0)
        sd_lay.addWidget(QLabel('Date', self))
        self.specific_date = QDateEdit(QDate.currentDate(), self)
        self.specific_date.setCalendarPopup(True)
        self.specific_date.setDisplayFormat('d MMM yyyy')
        self.specific_date.dateChanged.connect(self._filter_changed)
        sd_lay.addWidget(self.specific_date, 1)
        self.specific_date_row.hide()
        layout.addWidget(self.specific_date_row)

        self.stats_lbl = QLabel(self)
        self.stats_lbl.setProperty('role', 'muted')
        self.stats_lbl.setWordWrap(True)
        layout.addWidget(self.stats_lbl)

        # Date-wise Grouped List
        self.results = QStackedWidget(self)
        self.list = QListWidget(self)
        self.list.setFrameShape(QFrame.Shape.NoFrame)
        self.list.setSpacing(6)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.setCursor(Qt.CursorShape.PointingHandCursor)
        self.list.setAccessibleName('Date-wise meetings list')
        self.list.currentItemChanged.connect(self._on_selection_changed)
        self.list.itemDoubleClicked.connect(lambda _item: self.edit_selected())
        self.results.addWidget(self.list)

        self.empty = QFrame(self)
        self.empty.setProperty('role', 'card')
        e_lay = QVBoxLayout(self.empty)
        e_lay.setContentsMargins(20, 24, 20, 24)
        e_lay.setSpacing(10)
        e_lay.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.empty_title = QLabel('No meetings in this view', self.empty)
        self.empty_title.setProperty('role', 'section')
        self.empty_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_hint = QLabel(
            'Schedule a meeting for Google Meet, Teams, Slack, or Zoom, or import your local .ics calendar.',
            self.empty,
        )
        self.empty_hint.setProperty('role', 'muted')
        self.empty_hint.setWordWrap(True)
        self.empty_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        e_lay.addWidget(self.empty_title)
        e_lay.addWidget(self.empty_hint)
        e_lay.addWidget(self._button('Schedule a Meeting', self.new_meeting, 'primary'))
        e_lay.addWidget(self._button('Connect Local Apps / Import .ics', self.show_connectors))
        self.results.addWidget(self.empty)
        layout.addWidget(self.results, 1)

        # Selected Meeting Action Strip (Join / Prep Note / Edit / Delete)
        self.selection_card = QFrame(self)
        self.selection_card.setProperty('role', 'card')
        sel_lay = QVBoxLayout(self.selection_card)
        sel_lay.setContentsMargins(12, 10, 12, 10)
        sel_lay.setSpacing(6)
        self.sel_title = QLabel(self.selection_card)
        self.sel_title.setTextFormat(Qt.TextFormat.PlainText)
        self.sel_title.setWordWrap(True)
        font = self.sel_title.font()
        font.setBold(True)
        self.sel_title.setFont(font)
        sel_lay.addWidget(self.sel_title)

        act_row1 = QHBoxLayout()
        act_row1.setSpacing(6)
        self.join_btn = self._button('Join Now', self.join_selected, 'primary')
        self.note_btn = self._button('Prep Note', self.open_prep_note)
        act_row1.addWidget(self.join_btn, 1)
        act_row1.addWidget(self.note_btn, 1)
        sel_lay.addLayout(act_row1)

        act_row2 = QHBoxLayout()
        act_row2.setSpacing(6)
        self.edit_btn = self._button('Edit', self.edit_selected)
        self.del_btn = self._button('Delete', self.delete_selected, 'danger')
        act_row2.addWidget(self.edit_btn, 1)
        act_row2.addWidget(self.del_btn, 1)
        sel_lay.addLayout(act_row2)
        self.selection_card.hide()
        layout.addWidget(self.selection_card)

        self.stack.addWidget(self.overview)

    def _build_editor(self) -> None:
        self.editor = QWidget(self)
        layout = QVBoxLayout(self.editor)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        form_widget = QWidget(self)
        fields = QVBoxLayout(form_widget)
        fields.setContentsMargins(0, 0, 4, 0)
        fields.setSpacing(10)

        fields.addWidget(QLabel('Meeting title', self))
        self.title_input = QLineEdit(self)
        self.title_input.setPlaceholderText('Architecture sync, client demo, sprint planning…')
        self.title_input.setAccessibleName('Meeting title')
        self.title_input.setMaxLength(500)
        fields.addWidget(self.title_input)

        row_app = QHBoxLayout()
        row_app.setSpacing(10)
        col_plat = QVBoxLayout()
        col_plat.addWidget(QLabel('Meeting app', self))
        self.ed_platform = QComboBox(self)
        self.ed_platform.setAccessibleName('Meeting app')
        for pid, spec in PLATFORMS.items():
            self.ed_platform.addItem(spec['name'], pid)
        col_plat.addWidget(self.ed_platform)
        row_app.addLayout(col_plat, 1)

        col_rep = QVBoxLayout()
        col_rep.addWidget(QLabel('Repeat', self))
        self.ed_repeat = QComboBox(self)
        self.ed_repeat.setAccessibleName('Meeting recurrence')
        for key, label in REPEATS.items():
            self.ed_repeat.addItem(label, key)
        col_rep.addWidget(self.ed_repeat)
        row_app.addLayout(col_rep, 1)
        fields.addLayout(row_app)

        fields.addWidget(QLabel('Join link / deep link (optional — auto-detects app)', self))
        self.url_input = QLineEdit(self)
        self.url_input.setPlaceholderText('https://meet.google.com/... or Teams / Zoom / Slack URL')
        self.url_input.setAccessibleName('Meeting join URL')
        self.url_input.textChanged.connect(self._auto_detect_url_platform)
        fields.addWidget(self.url_input)

        row_dt = QHBoxLayout()
        row_dt.setSpacing(8)
        col_d = QVBoxLayout()
        col_d.addWidget(QLabel('Date', self))
        self.ed_date = QDateEdit(QDate.currentDate(), self)
        self.ed_date.setCalendarPopup(True)
        self.ed_date.setDisplayFormat('d MMM yyyy')
        col_d.addWidget(self.ed_date)
        row_dt.addLayout(col_d, 1)

        col_t = QVBoxLayout()
        col_t.addWidget(QLabel('Start', self))
        self.ed_time = QTimeEdit(QTime(10, 0), self)
        self.ed_time.setDisplayFormat('hh:mm AP')
        col_t.addWidget(self.ed_time)
        row_dt.addLayout(col_t, 1)
        fields.addLayout(row_dt)

        row_dur = QHBoxLayout()
        row_dur.setSpacing(8)
        col_dur = QVBoxLayout()
        col_dur.addWidget(QLabel('Duration (min)', self))
        self.ed_duration = QSpinBox(self)
        self.ed_duration.setRange(5, 480)
        self.ed_duration.setSingleStep(15)
        self.ed_duration.setValue(30)
        col_dur.addWidget(self.ed_duration)
        row_dur.addLayout(col_dur, 1)

        col_lang = QVBoxLayout()
        col_lang.addWidget(QLabel('Live translation', self))
        self.ed_lang = QComboBox(self)
        self.ed_lang.addItem('Off (No translation)', '')
        for code, info in SUPPORTED_LANGUAGES.items():
            if code != 'auto':
                self.ed_lang.addItem(f"Translate → {info['name']}", code)
        col_lang.addWidget(self.ed_lang)
        row_dur.addLayout(col_lang, 1)
        fields.addLayout(row_dur)

        fields.addWidget(QLabel('Participants', self))
        self.participants_input = QLineEdit(self)
        self.participants_input.setPlaceholderText('Names or emails (comma-separated)')
        fields.addWidget(self.participants_input)

        fields.addWidget(QLabel('Agenda & preparation notes', self))
        self.agenda_input = QPlainTextEdit(self)
        self.agenda_input.setPlaceholderText('Topics to discuss, links, goals…')
        self.agenda_input.setMinimumHeight(90)
        fields.addWidget(self.agenda_input)

        self.ed_multivoice = QCheckBox('Enable multi-voice speaker recognition for this meeting', self)
        self.ed_multivoice.setChecked(True)
        fields.addWidget(self.ed_multivoice)

        scroll.setWidget(form_widget)
        form_widget.setAutoFillBackground(False)
        scroll.viewport().setAutoFillBackground(False)
        layout.addWidget(scroll, 1)

        self.editor_error = QLabel(self)
        self.editor_error.setProperty('role', 'danger')
        self.editor_error.setWordWrap(True)
        layout.addWidget(self.editor_error)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        btn_row.addWidget(self._button('Cancel', self.show_overview))
        self.save_button = self._button('Save Meeting', self.save_meeting, 'primary')
        btn_row.addWidget(self.save_button, 1)
        layout.addLayout(btn_row)

        self.stack.addWidget(self.editor)

    def _build_connectors_page(self) -> None:
        self.connectors_page = QWidget(self)
        layout = QVBoxLayout(self.connectors_page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        body = QWidget(self)
        self.connectors_body_lay = QVBoxLayout(body)
        self.connectors_body_lay.setContentsMargins(0, 0, 4, 0)
        self.connectors_body_lay.setSpacing(10)

        self.connectors_cards_host = QWidget(body)
        self.connectors_cards_lay = QVBoxLayout(self.connectors_cards_host)
        self.connectors_cards_lay.setContentsMargins(0, 0, 0, 0)
        self.connectors_cards_lay.setSpacing(8)
        self.connectors_body_lay.addWidget(self.connectors_cards_host)

        # Calendar / ICS Import Card
        ics_card = QFrame(body)
        ics_card.setProperty('role', 'card')
        ics_lay = QVBoxLayout(ics_card)
        ics_lay.setContentsMargins(14, 12, 14, 12)
        ics_lay.setSpacing(8)
        ics_hdr = QLabel('CALENDAR & .ICS SYNC', ics_card)
        ics_hdr.setProperty('role', 'section')
        ics_lay.addWidget(ics_hdr)
        ics_desc = QLabel(
            'Import meetings from a local .ics file or paste an HTTPS iCal feed URL (Google Calendar, Outlook/Teams, Apple Calendar).',
            ics_card,
        )
        ics_desc.setProperty('role', 'muted')
        ics_desc.setWordWrap(True)
        ics_lay.addWidget(ics_desc)
        self.ics_input = QLineEdit(ics_card)
        self.ics_input.setPlaceholderText('https://.../basic.ics or /path/to/calendar.ics')
        ics_lay.addWidget(self.ics_input)
        ics_btns = QHBoxLayout()
        ics_btns.addWidget(self._button('Browse .ics…', self._browse_ics_file), 1)
        ics_btns.addWidget(self._button('Sync Calendar', self._sync_ics, 'primary'), 1)
        ics_lay.addLayout(ics_btns)
        self.ics_status = QLabel(ics_card)
        self.ics_status.setProperty('role', 'muted')
        self.ics_status.setWordWrap(True)
        ics_lay.addWidget(self.ics_status)
        self.connectors_body_lay.addWidget(ics_card)
        self.connectors_body_lay.addStretch()

        scroll.setWidget(body)
        body.setAutoFillBackground(False)
        scroll.viewport().setAutoFillBackground(False)
        layout.addWidget(scroll, 1)

        self.stack.addWidget(self.connectors_page)

    def _build_live_voice_page(self) -> None:
        self.live_page = QWidget(self)
        layout = QVBoxLayout(self.live_page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        ctrl = QFrame(self)
        ctrl.setProperty('role', 'card')
        c_lay = QVBoxLayout(ctrl)
        c_lay.setContentsMargins(14, 12, 14, 12)
        c_lay.setSpacing(8)

        self.live_trans_chk = QCheckBox('Real-Time Voice Translation', ctrl)
        self.live_trans_chk.toggled.connect(self._apply_live_voice_settings)
        c_lay.addWidget(self.live_trans_chk)

        self.live_mv_chk = QCheckBox('Multi-Voice Speaker Recognition & Voice Mapping', ctrl)
        self.live_mv_chk.setChecked(True)
        self.live_mv_chk.toggled.connect(self._apply_live_voice_settings)
        c_lay.addWidget(self.live_mv_chk)

        self.live_speak_chk = QCheckBox('Speak Translated Audio Aloud (Per-Speaker Voices)', ctrl)
        self.live_speak_chk.setChecked(True)
        self.live_speak_chk.toggled.connect(self._apply_live_voice_settings)
        c_lay.addWidget(self.live_speak_chk)

        lang_row = QHBoxLayout()
        lang_row.setSpacing(8)
        self.src_lang_combo = QComboBox(ctrl)
        self.src_lang_combo.setAccessibleName('Source language')
        for code, info in SUPPORTED_LANGUAGES.items():
            self.src_lang_combo.addItem(f"From: {info['name']}", code)
        self.src_lang_combo.currentIndexChanged.connect(self._apply_live_voice_settings)
        lang_row.addWidget(self.src_lang_combo, 1)

        self.tgt_lang_combo = QComboBox(ctrl)
        self.tgt_lang_combo.setAccessibleName('Target language')
        for code, info in SUPPORTED_LANGUAGES.items():
            if code != 'auto':
                self.tgt_lang_combo.addItem(f"To: {info['name']}", code)
        es_idx = self.tgt_lang_combo.findData('es')
        if es_idx >= 0:
            self.tgt_lang_combo.setCurrentIndex(es_idx)
        self.tgt_lang_combo.currentIndexChanged.connect(self._apply_live_voice_settings)
        lang_row.addWidget(self.tgt_lang_combo, 1)
        c_lay.addLayout(lang_row)

        self.speakers_lbl = QLabel('Recognized voices: Ready for multi-speaker tracking.', ctrl)
        self.speakers_lbl.setProperty('role', 'muted')
        self.speakers_lbl.setWordWrap(True)
        c_lay.addWidget(self.speakers_lbl)
        layout.addWidget(ctrl)

        # Quick live phrase test / manual interpreter input
        test_row = QHBoxLayout()
        test_row.setSpacing(6)
        self.quick_translate_input = QLineEdit(self)
        self.quick_translate_input.setPlaceholderText('Speak to assistant or type text to translate…')
        self.quick_translate_input.returnPressed.connect(self._translate_manual_input)
        test_row.addWidget(self.quick_translate_input, 1)
        test_row.addWidget(self._button('Translate', self._translate_manual_input, 'primary'))
        layout.addLayout(test_row)

        self.transcript_browser = QTextBrowser(self)
        self.transcript_browser.setAccessibleName('Live multi-voice translation transcript')
        self.transcript_browser.setMinimumHeight(140)
        layout.addWidget(self.transcript_browser, 1)

        bottom_row = QHBoxLayout()
        bottom_row.setSpacing(8)
        self.save_minutes_btn = self._button('Save Minutes & Tasks', self._save_transcript_to_meeting, 'primary')
        self.clear_tx_btn = self._button('Clear Feed', self._clear_live_transcript)
        bottom_row.addWidget(self.save_minutes_btn, 1)
        bottom_row.addWidget(self.clear_tx_btn)
        layout.addLayout(bottom_row)

        self.live_status_lbl = QLabel(self)
        self.live_status_lbl.setProperty('role', 'muted')
        self.live_status_lbl.setWordWrap(True)
        layout.addWidget(self.live_status_lbl)

        self.stack.addWidget(self.live_page)

    def _auto_detect_url_platform(self, text: str) -> None:
        plat, _ = detect_platform_and_url(text)
        if plat:
            idx = self.ed_platform.findData(plat)
            if idx >= 0:
                self.ed_platform.setCurrentIndex(idx)

    def selected_meeting(self) -> Optional[Dict[str, Any]]:
        item = self.list.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def _filter_changed(self, *_) -> None:
        self._signature = ''
        self.specific_date_row.setVisible(self.period.currentData() == 'date')
        self.refresh()

    def refresh(self, *_) -> None:
        p = self.period.currentData() or 'upcoming'
        self.specific_date_row.setVisible(p == 'date')
        spec_d = self.specific_date.date().toString('yyyy-MM-dd') if p == 'date' else None
        plat = self.platform_filter.currentData() or ''
        q = self.search.text().strip()

        grouped = self.store.grouped_by_date(period=p, specific_date=spec_d, platform=plat, query=q)
        live_call = self.store.connectors.detect_live_meeting()
        live_prefix = f"● Live now: {live_call['name']}  ·  " if live_call else ''
        tx_prefix = ' · 🌐 Live Translate ON' if self.translator.enabled else ''
        self.stats_lbl.setText(
            f"{live_prefix}{grouped['total']} {'meeting' if grouped['total'] == 1 else 'meetings'} "
            f"across {len(grouped['groups'])} {'date' if len(grouped['groups']) == 1 else 'dates'}{tx_prefix}"
        )

        sig = json.dumps(grouped['groups'], sort_keys=True)
        if sig != self._signature:
            selected_id = (self.selected_meeting() or {}).get('id')
            pos = self.list.verticalScrollBar().value()
            self.list.clear()
            for grp in grouped['groups']:
                for idx, m in enumerate(grp['meetings']):
                    heading = grp['heading'] if idx == 0 else ''
                    item = QListWidgetItem()
                    item.setData(Qt.ItemDataRole.UserRole, m)
                    item.setData(Qt.ItemDataRole.AccessibleTextRole, m['title'])
                    card = MeetingCard(m, self.list, date_heading=heading)
                    item.setSizeHint(QSize(0, 118 if heading else 94))
                    self.list.addItem(item)
                    self.list.setItemWidget(item, card)
                    if m['id'] == selected_id:
                        self.list.setCurrentItem(item)
            self.list.verticalScrollBar().setValue(pos)
            self._signature = sig

        self.results.setCurrentWidget(self.list if grouped['meetings'] else self.empty)
        self._on_selection_changed()

    def _on_selection_changed(self, *_) -> None:
        m = self.selected_meeting()
        for i in range(self.list.count()):
            it = self.list.item(i)
            card = self.list.itemWidget(it)
            sel = it is self.list.currentItem()
            if card and card.property('selected') != sel:
                card.setProperty('selected', sel)
                card.style().unpolish(card)
                card.style().polish(card)
                card.update()
        self.selection_card.setVisible(bool(m))
        if m:
            self.sel_title.setText(f"{m['title']}  ·  {m['day']} {m['start_time']} ({m['platform_badge']})")

    def show_overview(self) -> None:
        self.set_nav_header('Meetings')
        self.set_subtitle('Connected local apps, organized by date.')
        self.stack.setCurrentWidget(self.overview)
        self._signature = ''
        self.refresh()

    def new_meeting(self) -> None:
        self._editing_id = None
        self.title_input.clear()
        self.url_input.clear()
        self.participants_input.clear()
        self.agenda_input.clear()
        self.ed_date.setDate(self.specific_date.date() if self.period.currentData() == 'date' else QDate.currentDate())
        next_hour = (QTime.currentTime().hour() + 1) % 24
        self.ed_time.setTime(QTime(next_hour, 0))
        self.ed_duration.setValue(30)
        self.ed_repeat.setCurrentIndex(0)
        self.ed_lang.setCurrentIndex(0)
        self.ed_multivoice.setChecked(True)
        default_plat = self.store.connectors.list_connectors()['default_platform']
        idx = self.ed_platform.findData(default_plat)
        if idx >= 0:
            self.ed_platform.setCurrentIndex(idx)
        self.editor_error.clear()
        self.set_nav_header('Schedule Meeting', True, self.show_overview)
        self.set_subtitle('Syncs with Scheduler alerts & Notes.')
        self.stack.setCurrentWidget(self.editor)
        self.title_input.setFocus()

    def edit_selected(self) -> None:
        m = self.selected_meeting()
        if not m:
            return
        self._editing_id = m['id']
        self.title_input.setText(m['title'])
        self.url_input.setText(m.get('join_url', ''))
        self.participants_input.setText(m.get('participants', ''))
        self.agenda_input.setPlainText(m.get('agenda', ''))
        self.ed_date.setDate(QDate.fromString(m['day'], 'yyyy-MM-dd'))
        self.ed_time.setTime(QTime.fromString(m['start_time'], 'HH:mm'))
        self.ed_duration.setValue(int(m.get('duration_min', 30)))
        self.ed_platform.setCurrentIndex(max(0, self.ed_platform.findData(m['platform'])))
        self.ed_repeat.setCurrentIndex(max(0, self.ed_repeat.findData(m.get('repeat', 'once'))))
        self.ed_lang.setCurrentIndex(max(0, self.ed_lang.findData(m.get('translation_lang', ''))))
        self.ed_multivoice.setChecked(bool(m.get('multi_voice', True)))
        self.editor_error.clear()
        self.set_nav_header('Edit Meeting', True, self.show_overview)
        self.set_subtitle('Update schedule, link, or translation preferences.')
        self.stack.setCurrentWidget(self.editor)

    def save_meeting(self) -> None:
        try:
            payload = dict(
                title=self.title_input.text().strip(),
                day=self.ed_date.date().toString('yyyy-MM-dd'),
                start_time=self.ed_time.time().toString('HH:mm'),
                duration_min=int(self.ed_duration.value()),
                platform=self.ed_platform.currentData(),
                join_url=self.url_input.text().strip(),
                participants=self.participants_input.text().strip(),
                agenda=self.agenda_input.toPlainText().strip(),
                repeat=self.ed_repeat.currentData(),
                translation_lang=self.ed_lang.currentData() or '',
                multi_voice=self.ed_multivoice.isChecked(),
            )
            if self._editing_id:
                self.store.update(self._editing_id, **payload)
            else:
                self.store.add(**payload)
            self._signature = ''
            self.show_overview()
        except (ValueError, OSError) as exc:
            self.editor_error.setText(str(exc))

    def delete_selected(self) -> None:
        m = self.selected_meeting()
        if not m:
            return
        self.store.delete(m['id'], soft=True)
        self._signature = ''
        self.refresh()

    def join_selected(self) -> None:
        m = self.selected_meeting()
        if not m:
            return
        try:
            if m.get('translation_lang'):
                self.translator.configure(
                    enabled=True,
                    target_lang=m['translation_lang'],
                    multi_voice_enabled=bool(m.get('multi_voice', True)),
                    active_meeting_id=m['id'],
                )
            elif m.get('multi_voice'):
                self.translator.configure(multi_voice_enabled=True, active_meeting_id=m['id'])
            res = self.store.join(m['id'])
            self.stats_lbl.setText(f"Launching {m['platform_name']} ({res['target'][:60]})…")
        except (ValueError, OSError) as exc:
            self.stats_lbl.setText(str(exc))

    def open_prep_note(self) -> None:
        m = self.selected_meeting()
        if not m:
            return
        note = self.store.ensure_prep_note(m['id'])
        self.stats_lbl.setText(f"Prepared linked note: {note['title']}")
        try:
            from dock_twoo.brain.manager import BrainManager
            if BrainManager._instance is not None:
                BrainManager._instance.app_data_changed.emit('notes')
                BrainManager._instance.app_open_requested.emit('notes')
        except Exception:
            pass

    def show_connectors(self) -> None:
        self._populate_connectors_cards()
        self.set_nav_header('Connected Apps', True, self.show_overview)
        self.set_subtitle('Local Teams, Slack, Google Meet, Zoom & Calendar sync.')
        self.stack.setCurrentWidget(self.connectors_page)

    def _populate_connectors_cards(self) -> None:
        while self.connectors_cards_lay.count():
            item = self.connectors_cards_lay.takeAt(0)
            w = item.widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()

        snap = self.store.connectors.list_connectors()
        default_id = snap['default_platform']
        for conn in snap['connectors']:
            card = QFrame(self.connectors_cards_host)
            card.setProperty('role', 'card')
            lay = QVBoxLayout(card)
            lay.setContentsMargins(14, 10, 14, 10)
            lay.setSpacing(6)

            top = QHBoxLayout()
            name_lbl = QLabel(conn['name'] + ('  ★ Default' if conn['id'] == default_id else ''), card)
            font = name_lbl.font()
            font.setBold(True)
            name_lbl.setFont(font)
            top.addWidget(name_lbl, 1)

            st_lbl = QLabel(conn['status_label'], card)
            st_lbl.setProperty('role', 'success' if conn['connected'] else 'muted')
            top.addWidget(st_lbl)
            lay.addLayout(top)

            btns = QHBoxLayout()
            btns.setSpacing(6)
            pid = conn['id']
            toggle_text = 'Disconnect' if conn['connected'] else 'Connect'
            btns.addWidget(self._button(toggle_text, lambda _=False, p=pid, c=conn['connected']: self._toggle_connector(p, not c)), 1)
            btns.addWidget(self._button('Set Default', lambda _=False, p=pid: self._set_default_connector(p)), 1)
            btns.addWidget(self._button('Open App', lambda _=False, p=pid: self._launch_connector(p)), 1)
            lay.addLayout(btns)
            self.connectors_cards_lay.addWidget(card)

    def _toggle_connector(self, platform_id: str, connected: bool) -> None:
        self.store.connectors.configure_connector(platform_id, connected=connected)
        self._populate_connectors_cards()

    def _set_default_connector(self, platform_id: str) -> None:
        self.store.connectors.configure_connector(platform_id, connected=True, set_default=True)
        self._populate_connectors_cards()

    def _launch_connector(self, platform_id: str) -> None:
        try:
            res = self.store.connectors.open_target(platform_id)
            self.ics_status.setText(f"Opened {PLATFORMS[platform_id]['name']} ({res['target']})")
        except Exception as exc:
            self.ics_status.setText(str(exc))

    def _browse_ics_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, 'Import Calendar (.ics)', '', 'iCalendar Files (*.ics)')
        if path:
            self.ics_input.setText(path)
            self._sync_ics()

    def _sync_ics(self) -> None:
        try:
            res = self.store.import_ics(self.ics_input.text().strip())
            self.ics_status.setText(
                f"Imported {res['imported']} new {'meeting' if res['imported'] == 1 else 'meetings'} "
                f"({res['duplicates']} already synced)."
            )
            self._signature = ''
        except Exception as exc:
            self.ics_status.setText(str(exc))

    def show_live_voice(self) -> None:
        st = self.translator.status()
        self.live_trans_chk.blockSignals(True)
        self.live_mv_chk.blockSignals(True)
        self.live_speak_chk.blockSignals(True)
        self.src_lang_combo.blockSignals(True)
        self.tgt_lang_combo.blockSignals(True)

        self.live_trans_chk.setChecked(st['enabled'])
        self.live_mv_chk.setChecked(st['multi_voice_enabled'])
        self.live_speak_chk.setChecked(st['speak_aloud'])
        self.src_lang_combo.setCurrentIndex(max(0, self.src_lang_combo.findData(st['source_lang'])))
        self.tgt_lang_combo.setCurrentIndex(max(0, self.tgt_lang_combo.findData(st['target_lang'])))

        self.live_trans_chk.blockSignals(False)
        self.live_mv_chk.blockSignals(False)
        self.live_speak_chk.blockSignals(False)
        self.src_lang_combo.blockSignals(False)
        self.tgt_lang_combo.blockSignals(False)

        sel = self.selected_meeting()
        if sel:
            self.translator.configure(active_meeting_id=sel['id'])
        self._render_live_transcript()
        self.set_nav_header('Live Voice & Translate', True, self.show_overview)
        self.set_subtitle('Multi-voice recognition & real-time translation.')
        self.stack.setCurrentWidget(self.live_page)

    def _apply_live_voice_settings(self, *_) -> None:
        self.translator.configure(
            enabled=self.live_trans_chk.isChecked(),
            multi_voice_enabled=self.live_mv_chk.isChecked(),
            speak_aloud=self.live_speak_chk.isChecked(),
            source_lang=self.src_lang_combo.currentData() or 'auto',
            target_lang=self.tgt_lang_combo.currentData() or 'es',
        )
        self._render_live_transcript()

    def _translate_manual_input(self) -> None:
        txt = self.quick_translate_input.text().strip()
        if not txt:
            return
        self.quick_translate_input.clear()
        entry = self.translator.translate_text(txt, speaker_name='You')
        self._render_live_transcript()
        if self.translator.speak_aloud and entry.get('translated_text'):
            try:
                from dock_twoo.brain.manager import BrainManager
                if BrainManager._instance is not None and getattr(BrainManager._instance, 'assistant_available', True):
                    BrainManager._instance.speech_start_requested.emit(entry['translated_text'])
            except Exception:
                pass

    def _render_live_transcript(self) -> None:
        st = self.translator.status()
        speakers = st['speakers']
        if speakers:
            names = ', '.join(f"{s['name']} ({s['voice_id']})" for s in speakers[:6])
            self.speakers_lbl.setText(f'Tracked voices ({len(speakers)}): {names}')
        else:
            self.speakers_lbl.setText('Multi-voice tracker ready — distinct voices are clustered automatically.')

        entries = self.translator.transcript_history()
        if not entries:
            self.transcript_browser.setHtml(
                '<p><i>Speak to the voice assistant or type above during a meeting. '
                'Each speaker is identified and translated in real time.</i></p>'
            )
            return
        rows = []
        for item in entries[-60:]:
            spk = escape(item.get('speaker_name', 'Speaker'))
            orig = escape(item.get('original_text', ''))
            trans = escape(item.get('translated_text', ''))
            t_str = escape(item.get('time_str', ''))
            src_c = escape(item.get('source_lang', '').upper())
            tgt_c = escape(item.get('target_lang', '').upper())
            line = f'<p><b>[{t_str}] {spk}</b> ({src_c}): {orig}'
            if trans and trans != orig:
                line += f'<br><span>→ <b>{tgt_c}:</b> {trans}</span>'
            line += '</p>'
            rows.append(line)
        self.transcript_browser.setHtml(''.join(rows))

    def _save_transcript_to_meeting(self) -> None:
        entries = self.translator.transcript_history()
        target_id = self.translator.active_meeting_id or (self.selected_meeting() or {}).get('id')
        if not target_id:
            upcoming = self.store.next_upcoming()
            if upcoming:
                target_id = upcoming['id']
            else:
                created = self.store.add('Ad-Hoc Live Meeting')
                target_id = created['id']
        res = self.store.save_transcript_and_extract_tasks(target_id, entries)
        self.live_status_lbl.setText(
            f"Saved {res['transcript_count']} lines to Notes & extracted {len(res['extracted_tasks'])} action tasks."
        )
        try:
            from dock_twoo.brain.manager import BrainManager
            if BrainManager._instance is not None:
                BrainManager._instance.app_data_changed.emit('notes')
                BrainManager._instance.app_data_changed.emit('tasks')
        except Exception:
            pass

    def _clear_live_transcript(self) -> None:
        self.translator.clear_transcript()
        self._render_live_transcript()

    def _poll(self) -> None:
        if not self.isVisible():
            return
        cur = self.stack.currentWidget()
        if cur == self.overview:
            self.refresh()
        elif cur == self.live_page:
            self._render_live_transcript()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.refresh()
        self.timer.start()

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        self.timer.stop()

    def update_config(self, config) -> None:
        super().update_config(config)
        new_root = config.get_storage_path() / 'meetings'
        if self.store.root != new_root.resolve():
            self.store = MeetingStore(new_root)
            self._signature = ''
            self.show_overview()
