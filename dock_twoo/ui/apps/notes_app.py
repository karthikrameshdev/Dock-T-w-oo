"""Notes application attached drawer with two-page design, search, state persistence, created/modified dates, and drag-and-drop reordering."""

from __future__ import annotations

import datetime
import json
from pathlib import Path
import time
import uuid
from typing import Dict, List, Optional

from PySide6.QtCore import QMimeData, QPoint, QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QDrag, QFont, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QTextEdit,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from dock_twoo.config import DockConfig, get_default_config_dir
from dock_twoo.ui.apps.base_app import BaseAttachedApp
from dock_twoo.ui.theme import create_app_font, get_scrollbar_style
from dock_twoo.ui.workspace import get_workspace_tokens as get_theme_tokens


def format_note_date(ts: float) -> str:
    """Format timestamp into a clean, human-readable date string."""
    if not ts:
        return "Unknown"
    try:
        dt = datetime.datetime.fromtimestamp(ts)
        now = datetime.datetime.now()
        time_part = dt.strftime("%I:%M %p").lstrip("0")
        if dt.date() == now.date():
            return f"Today, {time_part}"
        elif (now.date() - dt.date()).days == 1:
            return f"Yesterday, {time_part}"
        elif dt.year == now.year:
            return f"{dt.strftime('%b %d')}, {time_part}"
        else:
            return f"{dt.strftime('%b %d, %Y')}, {time_part}"
    except Exception:
        return ""


class NotesToast(QWidget):
    """Subtle floating notification inside the drawer."""

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._message = ""
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.hide)
        self.hide()

    def show_message(self, message: str, duration_ms: int = 2000) -> None:
        self._message = message
        self.adjustSize()
        if self.parentWidget():
            parent_w = self.parentWidget().width()
            parent_h = self.parentWidget().height()
            self.move((parent_w - self.width()) // 2, parent_h - 55)
        self.show()
        self.raise_()
        self._timer.start(duration_ms)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        path = QPainterPath()
        rect = self.rect().adjusted(1, 1, -1, -1)
        path.addRoundedRect(rect, 8, 8)

        painter.fillPath(path, QColor(24, 24, 27, 230))
        painter.setPen(QPen(QColor(255, 255, 255, 60), 1))
        painter.drawPath(path)

        painter.setPen(QColor(255, 255, 255))
        font = painter.font()
        font.setPointSize(11)
        font.setBold(True)
        painter.setFont(font)
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, self._message)
        painter.end()

    def sizeHint(self) -> QSize:
        return QSize(max(170, len(self._message) * 9 + 28), 32)


class NoteCard(QFrame):
    """Clean card representing a note in the list view with title, preview, created & modified dates, and drag-and-drop."""

    clicked = Signal(str)  # note_id
    delete_requested = Signal(str, str)  # note_id, title

    def __init__(
        self,
        note_id: str,
        title: str,
        body: str,
        updated_at: float,
        config: DockConfig,
        created_at: Optional[float] = None,
        parent: Optional[QWidget] = None,
    ):
        super().__init__(parent)
        self.note_id = note_id
        self.title = title
        self.body = body
        self.updated_at = updated_at
        self.created_at = created_at if created_at else updated_at
        self.config = config
        self._drag_start_pos: Optional[QPoint] = None

        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName('Open note: '+(self.title or 'Untitled note'))
        self._setup_ui()

    def _setup_ui(self) -> None:
        self.setProperty('role', 'card')
        self.setStyleSheet(f'NoteCard:focus {{ border-color: {get_theme_tokens(self.config).accent_color}; }}')
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(8)
        header = QHBoxLayout()
        self.title_lbl = QLabel(self.title or 'Untitled note', self)
        self.title_lbl.setTextFormat(Qt.TextFormat.PlainText)
        self.title_lbl.setWordWrap(True)
        self.title_lbl.setProperty('role', 'itemTitle')
        header.addWidget(self.title_lbl, 1)
        self.delete_btn = QPushButton('×', self)
        self.delete_btn.setFixedWidth(40)
        self.delete_btn.setProperty('role', 'danger')
        self.delete_btn.setToolTip('Delete note')
        self.delete_btn.setAccessibleName('Delete '+(self.title or 'note'))
        self.delete_btn.clicked.connect(self._on_delete_clicked)
        header.addWidget(self.delete_btn)
        layout.addLayout(header)
        first_line = ' '.join((self.body or '').split())
        snippet = first_line[:130]+('…' if len(first_line)>130 else '')
        self.snippet_lbl = QLabel(snippet or 'An empty note, ready for your ideas.', self)
        self.snippet_lbl.setTextFormat(Qt.TextFormat.PlainText)
        self.snippet_lbl.setWordWrap(True)
        self.snippet_lbl.setProperty('role', 'muted')
        layout.addWidget(self.snippet_lbl)
        self.created_lbl = QLabel('Created: '+format_note_date(self.created_at), self)
        self.modified_lbl = QLabel('Modified: '+format_note_date(self.updated_at), self)
        for label in (self.created_lbl, self.modified_lbl):
            label.setProperty('role', 'muted')
            label.setWordWrap(True)
            layout.addWidget(label)
        self.setToolTip('Open note · drag to reorder')

    def _apply_frame_style(self, hover: bool) -> None:
        self.setProperty('hovered', hover)
        self.style().unpolish(self)
        self.style().polish(self)

    def enterEvent(self, event) -> None:
        self._apply_frame_style(True)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._apply_frame_style(False)
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_start_pos = event.pos()
        super().mousePressEvent(event)

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.clicked.emit(self.note_id)
            event.accept()
        else:
            super().keyPressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if event.buttons() & Qt.MouseButton.LeftButton and self._drag_start_pos is not None:
            if (event.pos() - self._drag_start_pos).manhattanLength() >= 8:
                self._start_drag(event)
                return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._drag_start_pos is not None:
            if (event.pos() - self._drag_start_pos).manhattanLength() < 8:
                self.clicked.emit(self.note_id)
            self._drag_start_pos = None
        super().mouseReleaseEvent(event)

    def _start_drag(self, event) -> None:
        drag = QDrag(self)
        mime = QMimeData()
        mime.setText(self.note_id)
        mime.setData("application/x-note-id", self.note_id.encode("utf-8"))
        drag.setMimeData(mime)

        pixmap = self.grab()
        drag.setPixmap(pixmap)
        drag.setHotSpot(event.pos())
        drag.exec(Qt.DropAction.MoveAction)
        self._drag_start_pos = None
        self._apply_frame_style(False)

    def _on_delete_clicked(self) -> None:
        self.delete_requested.emit(self.note_id, self.title)


class CardsContainerWidget(QWidget):
    """Container holding note cards with drag-and-drop reordering and drop indicator."""

    order_changed = Signal(list)  # list of note_ids

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setAcceptDrops(True)
        self._drop_indicator_index: Optional[int] = None

        self._indicator_line = QFrame(self)
        self._indicator_line.setFrameShape(QFrame.Shape.HLine)
        self._indicator_line.setFixedHeight(3)
        self._indicator_line.setStyleSheet("background-color: #3b82f6; border-radius: 1px; border: none;")
        self._indicator_line.hide()

    def dragEnterEvent(self, event) -> None:
        if event.mimeData().hasFormat("application/x-note-id"):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event) -> None:
        if event.mimeData().hasFormat("application/x-note-id"):
            pos = event.position().toPoint()
            target_idx = self._get_drop_index(pos.y())
            self._drop_indicator_index = target_idx
            self._update_indicator_line(target_idx)
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragLeaveEvent(self, event) -> None:
        self._indicator_line.hide()
        self._drop_indicator_index = None
        event.accept()

    def dropEvent(self, event) -> None:
        self._indicator_line.hide()
        if event.mimeData().hasFormat("application/x-note-id"):
            dragged_id = event.mimeData().text()
            target_idx = self._drop_indicator_index if self._drop_indicator_index is not None else -1
            layout = self.layout()
            if layout is None:
                event.ignore()
                return

            cards: List[NoteCard] = []
            for i in range(layout.count()):
                w = layout.itemAt(i).widget()
                if isinstance(w, NoteCard):
                    cards.append(w)

            dragged_card = next((c for c in cards if c.note_id == dragged_id), None)
            if dragged_card:
                cards.remove(dragged_card)
                if target_idx < 0 or target_idx >= len(cards):
                    cards.append(dragged_card)
                else:
                    cards.insert(target_idx, dragged_card)

                for c in cards:
                    layout.removeWidget(c)
                for i, c in enumerate(cards):
                    layout.insertWidget(i, c)

                new_order = [c.note_id for c in cards]
                self.order_changed.emit(new_order)

            event.acceptProposedAction()
        else:
            event.ignore()

    def _get_drop_index(self, y: int) -> int:
        layout = self.layout()
        if layout is None:
            return 0
        idx = 0
        for i in range(layout.count()):
            w = layout.itemAt(i).widget()
            if isinstance(w, NoteCard):
                mid_y = w.y() + w.height() // 2
                if y > mid_y:
                    idx = idx + 1
        return idx

    def _update_indicator_line(self, index: int) -> None:
        layout = self.layout()
        if layout is None:
            self._indicator_line.hide()
            return
        cards = [layout.itemAt(i).widget() for i in range(layout.count()) if isinstance(layout.itemAt(i).widget(), NoteCard)]
        if not cards:
            self._indicator_line.hide()
            return
        if index <= 0:
            top_y = cards[0].y() - 4
        elif index >= len(cards):
            top_y = cards[-1].y() + cards[-1].height() + 2
        else:
            top_y = cards[index].y() - 4
        self._indicator_line.setGeometry(8, max(0, top_y), max(10, self.width() - 16), 3)
        self._indicator_line.show()
        self._indicator_line.raise_()


class NotesAppWidget(BaseAttachedApp):
    """Notes attached drawer with a dedicated two-page design, drag-and-drop reordering, dates, and state persistence."""

    def __init__(self, config: DockConfig, parent: Optional[QWidget] = None):
        super().__init__("notes", "Notes", config, parent)
        self.set_subtitle("Capture ideas. Keep the details.")
        default_dir = get_default_config_dir()
        if default_dir != Path.home() / ".dock_twoo" and config.storage_path == str(Path.home() / ".dock2"):
            self.notes_dir = default_dir / "notes"
        else:
            self.notes_dir = self.config.get_notes_dir()
        self.notes_dir.mkdir(parents=True, exist_ok=True)
        self.state_file = self.notes_dir / ".state.json"

        self._current_note_id: Optional[str] = None
        self._note_cards: Dict[str, NoteCard] = {}

        self._init_notes_ui()
        self._load_notes()
        self._restore_state()

    def _read_state_dict(self) -> dict:
        if self.state_file.exists():
            try:
                with open(self.state_file, "r", encoding="utf-8") as f:
                    return json.load(f)
            except Exception:
                pass
        return {}

    def _write_state_dict(self, state: dict) -> None:
        try:
            with open(self.state_file, "w", encoding="utf-8") as f:
                json.dump(state, f, indent=2)
        except Exception:
            pass

    def _has_welcome_been_created(self) -> bool:
        state = self._read_state_dict()
        return bool(state.get("welcome_created", False))

    def _mark_welcome_created(self) -> None:
        state = self._read_state_dict()
        state["welcome_created"] = True
        self._write_state_dict(state)

    def _get_manual_order(self) -> List[str]:
        state = self._read_state_dict()
        return list(state.get("manual_order", []))

    def _save_manual_order(self, order: List[str]) -> None:
        state = self._read_state_dict()
        state["manual_order"] = order
        self._write_state_dict(state)

    def _promote_note_to_top(self, note_id: str) -> None:
        manual_order = self._get_manual_order()
        if note_id in manual_order:
            manual_order.remove(note_id)
        manual_order.insert(0, note_id)
        self._save_manual_order(manual_order)

    def _init_notes_ui(self) -> None:
        self.back_btn.clicked.connect(lambda: self._go_back_to_list())
        self.stack = QStackedWidget(self)
        self.content_layout.addWidget(self.stack, 1)
        self.list_page = QWidget(self)
        layout = QVBoxLayout(self.list_page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(16)
        toolbar = QHBoxLayout()
        toolbar.setSpacing(10)
        self.search_input = QLineEdit(self.list_page)
        self.search_input.setPlaceholderText('Search your notes')
        self.search_input.setClearButtonEnabled(True)
        self.search_input.textChanged.connect(self._filter_notes)
        toolbar.addWidget(self.search_input, 1)
        self.new_btn = QPushButton('New note', self.list_page)
        self.new_btn.setProperty('role', 'primary')
        self.new_btn.clicked.connect(self._create_new_note)
        toolbar.addWidget(self.new_btn)
        layout.addLayout(toolbar)
        self.collection_label = QLabel('Your notes', self.list_page)
        self.collection_label.setProperty('role', 'muted')
        layout.addWidget(self.collection_label)
        self.scroll_area = QScrollArea(self.list_page)
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll_area.setFrameShape(QFrame.Shape.NoFrame)
        self.cards_container = CardsContainerWidget()
        self.cards_container.order_changed.connect(self._on_cards_reordered)
        self.cards_layout = QVBoxLayout(self.cards_container)
        self.cards_layout.setContentsMargins(0, 0, 2, 0)
        self.cards_layout.setSpacing(12)
        self.cards_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.empty_label = QLabel('Your next idea starts here.\nCreate a note to save it.', self.cards_container)
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_label.setWordWrap(True)
        self.empty_label.setMinimumHeight(160)
        self.empty_label.setProperty('role', 'muted')
        self.empty_label.hide()
        self.cards_layout.addWidget(self.empty_label)
        self.scroll_area.setWidget(self.cards_container)
        layout.addWidget(self.scroll_area, 1)
        hint = QLabel('Saved on this device · Drag notes to reorder', self.list_page)
        hint.setProperty('role', 'muted')
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.stack.addWidget(self.list_page)

        self.editor_page = QWidget(self)
        editor = QVBoxLayout(self.editor_page)
        editor.setContentsMargins(0, 0, 0, 0)
        editor.setSpacing(12)
        self.title_input = QLineEdit(self.editor_page)
        self.title_input.setPlaceholderText('Note title')
        self.title_input.setAccessibleName('Note title')
        self.title_input.textChanged.connect(self._on_content_changed)
        editor.addWidget(self.title_input)
        self.editor_meta_lbl = QLabel('', self.editor_page)
        self.editor_meta_lbl.setWordWrap(True)
        self.editor_meta_lbl.setProperty('role', 'muted')
        editor.addWidget(self.editor_meta_lbl)
        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.edit_mode_btn = QPushButton('Edit', self.editor_page)
        self.preview_btn = QPushButton('Preview', self.editor_page)
        for button in (self.edit_mode_btn, self.preview_btn):
            button.setCheckable(True)
            actions.addWidget(button)
        self.edit_mode_btn.clicked.connect(lambda: self._show_preview(False))
        self.preview_btn.clicked.connect(lambda: self._show_preview(True))
        actions.addStretch()
        self.editor_delete_btn = QPushButton('Delete', self.editor_page)
        self.editor_delete_btn.setProperty('role', 'danger')
        self.editor_delete_btn.clicked.connect(self._on_editor_delete_clicked)
        actions.addWidget(self.editor_delete_btn)
        editor.addLayout(actions)
        self.editor_stack = QStackedWidget(self.editor_page)
        self.body_edit = QTextEdit(self.editor_stack)
        self.body_edit.setAcceptRichText(False)
        self.body_edit.setPlaceholderText('Write a note…\n\nMarkdown headings, lists and links are supported.')
        self.body_edit.textChanged.connect(self._on_content_changed)
        self.editor_stack.addWidget(self.body_edit)
        self.preview = QTextBrowser(self.editor_stack)
        self.preview.setOpenLinks(False)
        self.preview.setOpenExternalLinks(False)
        self.preview.anchorClicked.connect(self._open_note_link_in_app_browser)
        self.editor_stack.addWidget(self.preview)
        editor.addWidget(self.editor_stack, 1)
        self.save_status = QLabel('Changes are saved automatically', self.editor_page)
        self.save_status.setProperty('role', 'muted')
        editor.addWidget(self.save_status)
        self.stack.addWidget(self.editor_page)
        self.toast = NotesToast(self)
        self._show_preview(False)

    def _open_note_link_in_app_browser(self, qurl) -> None:
        raw = qurl.toString() if hasattr(qurl, 'toString') else str(qurl or '')
        if raw.startswith(('http://', 'https://')):
            from dock_twoo.browser import open_in_app_browser

            open_in_app_browser(raw, storage_root=self.config.get_storage_path())

    def _show_preview(self, enabled: bool) -> None:
        if enabled:self.preview.setMarkdown(self.body_edit.toPlainText())
        self.editor_stack.setCurrentIndex(1 if enabled else 0)
        self.edit_mode_btn.setChecked(not enabled)
        self.preview_btn.setChecked(enabled)

    def _on_cards_reordered(self, new_order: List[str]) -> None:
        """Handle user manually reordering notes via drag and drop."""
        self._save_manual_order(new_order)
        self.toast.show_message("Notes reordered")

    def _load_notes(self) -> None:
        """Load all notes from disk, apply ordering, and populate list cards."""
        # Clear existing cards
        for card in list(self._note_cards.values()):
            self.cards_layout.removeWidget(card)
            card.hide()
            card.deleteLater()
        self._note_cards.clear()

        # Gather note JSON files
        json_files = [f for f in self.notes_dir.glob("*.json") if not f.name.startswith(".")]

        # Only create initial welcome note once on first launch if not yet created
        if not json_files and not self._has_welcome_been_created():
            self._create_welcome_note()
            json_files = [f for f in self.notes_dir.glob("*.json") if not f.name.startswith(".")]

        notes_data: List[dict] = []
        for file in json_files:
            try:
                with open(file, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    data["id"] = file.stem
                    updated_at = data.get("updated_at", file.stat().st_mtime)
                    created_at = data.get("created_at")
                    if not created_at:
                        try:
                            created_at = file.stat().st_birthtime
                        except AttributeError:
                            created_at = file.stat().st_ctime
                    data["created_at"] = created_at
                    data["updated_at"] = updated_at
                    notes_data.append(data)
            except Exception:
                pass

        # Sort:
        # If manual order exists, follow it. Notes not in manual order (newly created/edited) go to top by updated_at descending.
        manual_order = self._get_manual_order()
        if manual_order:
            order_map = {nid: idx for idx, nid in enumerate(manual_order)}
            notes_data.sort(
                key=lambda x: (
                    0 if x["id"] in order_map else -1,
                    order_map.get(x["id"], -x.get("updated_at", 0)),
                )
            )
        else:
            notes_data.sort(key=lambda x: x.get("updated_at", 0), reverse=True)

        for n in notes_data:
            card = NoteCard(
                note_id=n["id"],
                title=n.get("title", "Untitled Note"),
                body=n.get("body", ""),
                updated_at=n.get("updated_at", 0),
                config=self.config,
                created_at=n.get("created_at"),
                parent=self.cards_container,
            )
            card.clicked.connect(self._open_note)
            card.delete_requested.connect(self._delete_note)
            self._note_cards[n["id"]] = card
            self.cards_layout.addWidget(card)

        # Re-apply search filter if user already typed in search bar
        self._filter_notes(self.search_input.text())

    def _create_welcome_note(self) -> None:
        welcome_file = self.notes_dir / "welcome.json"
        now = time.time()
        data = {
            "title": "Welcome to Notes",
            "body": "Welcome to your persistent secondary dock companion!\n\n- Write fast thoughts and meeting notes\n- Drag and drop notes to reorder anytime\n- View create & modified dates on every card\n- Auto-saves instantly as you type\n- Attached drawer stays beside your dock.",
            "created_at": now,
            "updated_at": now,
        }
        with open(welcome_file, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        self._mark_welcome_created()

    def _save_state(self, page_index: int, note_id: Optional[str]) -> None:
        """Persist current view state so reopen preserves exact position."""
        state = self._read_state_dict()
        state["last_page"] = page_index
        state["last_note_id"] = note_id
        self._write_state_dict(state)

    def _restore_state(self) -> None:
        """Restore user's previous state (Page 0 List vs Page 1 Editor) on launch."""
        state = self._read_state_dict()
        last_page = state.get("last_page", 0)
        last_note_id = state.get("last_note_id")
        if last_page == 1 and last_note_id:
            note_file = self.notes_dir / f"{last_note_id}.json"
            if note_file.exists():
                self._open_note(last_note_id, save_state=False)
                return
        self._go_back_to_list(save_state=False)

    def _create_new_note(self) -> None:
        """Create a new note, place it at top, and immediately open it in the editor."""
        note_id = "note_" + uuid.uuid4().hex
        now = time.time()
        data = {
            "title": "Untitled Note",
            "body": "",
            "created_at": now,
            "updated_at": now,
        }
        file_path = self.notes_dir / f"{note_id}.json"
        try:
            with open(file_path, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2)
            self._promote_note_to_top(note_id)
        except Exception:
            pass

        self._open_note(note_id)
        self.title_input.setFocus()
        self.title_input.selectAll()
        self.toast.show_message("New note created")

    def _open_note(self, note_id: str, save_state: bool = True) -> None:
        """Open the selected note in Page 1 (Editor View)."""
        self._flush_pending_save()
        file_path = self.notes_dir / f"{note_id}.json"
        if not file_path.exists():
            self._go_back_to_list()
            return

        self._current_note_id = note_id
        self._current_created_at = None
        try:
            with open(file_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            self._current_created_at = data.get("created_at", data.get("updated_at", time.time()))
            self.title_input.blockSignals(True)
            self.body_edit.blockSignals(True)
            self.title_input.setText(data.get("title", ""))
            self.body_edit.setPlainText(data.get("body", ""))
            self._show_preview(False)
            self.title_input.blockSignals(False)
            self.body_edit.blockSignals(False)
            self._update_editor_meta(
                self._current_created_at,
                data.get("updated_at", 0),
                data.get("body", ""),
            )
        except Exception:
            pass

        # Switch to Editor View and show Header Back Button
        self.stack.setCurrentIndex(1)
        self.set_nav_header('Note', show_back=True, on_back=lambda: self._go_back_to_list())

        if save_state:
            self._save_state(page_index=1, note_id=note_id)

    def _go_back_to_list(self, save_state: bool = True) -> None:
        """Return to Page 0 (List View) and hide Header Back Button."""
        self._flush_pending_save()
        self._current_note_id = None
        self.stack.setCurrentIndex(0)
        self.set_nav_header('Notes', show_back=False)

        # Reload list cards so latest updates, dates, and order are fresh
        self._load_notes()

        if save_state:
            self._save_state(page_index=0, note_id=None)

    def _update_editor_meta(self, created_at: float, updated_at: float, body: str) -> None:
        words = len((body or "").split())
        created_str = format_note_date(created_at) if created_at else ""
        updated_str = format_note_date(updated_at) if updated_at else ""
        meta_parts = []
        if created_str:
            meta_parts.append(f"Created {created_str}")
        if updated_str:
            meta_parts.append(f"Modified {updated_str}")
        meta_parts.append(f"{words} {'word' if words == 1 else 'words'}")
        self.editor_meta_lbl.setText(" • ".join(meta_parts))

    def _ensure_save_timer(self) -> QTimer:
        timer = getattr(self, "_save_debounce_timer", None)
        if timer is None:
            timer = QTimer(self)
            timer.setSingleShot(True)
            timer.setInterval(260)
            timer.timeout.connect(self._flush_pending_save)
            self._save_debounce_timer = timer
        return timer

    def _on_content_changed(self) -> None:
        """Debounce note disk writes while keeping editor word-count & preview responsive."""
        if not self._current_note_id:
            return
        now = time.time()
        created_at = getattr(self, "_current_created_at", None) or now
        self._note_dirty = True
        self._update_editor_meta(created_at, now, self.body_edit.toPlainText())
        self._ensure_save_timer().start()

    def _flush_pending_save(self) -> None:
        """Atomically flush any pending editor changes to disk."""
        timer = getattr(self, "_save_debounce_timer", None)
        if timer is not None and timer.isActive():
            timer.stop()
        if not getattr(self, "_note_dirty", False) or not self._current_note_id:
            return
        self._note_dirty = False
        file_path = self.notes_dir / f"{self._current_note_id}.json"
        title = self.title_input.text().strip()
        body = self.body_edit.toPlainText()
        now = time.time()

        prev_extra = {}
        created_at = getattr(self, "_current_created_at", None)
        if file_path.exists():
            try:
                with open(file_path, "r", encoding="utf-8") as f:
                    prev = json.load(f)
                    if created_at is None:
                        created_at = prev.get("created_at", now)
                    for k in ("tags", "links"):
                        if k in prev:
                            prev_extra[k] = prev[k]
            except Exception:
                pass
        if created_at is None:
            created_at = now
        self._current_created_at = created_at

        data = {
            **prev_extra,
            "title": title or "Untitled Note",
            "body": body,
            "created_at": created_at,
            "updated_at": now,
        }
        try:
            tmp_path = file_path.with_suffix(".json.tmp")
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
            tmp_path.replace(file_path)
            from dock_twoo.tasks import NotesService
            NotesService._file_cache.pop(str(file_path), None)
            self._update_editor_meta(created_at, now, body)
            self._promote_note_to_top(self._current_note_id)
        except Exception:
            pass

    def hideEvent(self, event) -> None:
        self._flush_pending_save()
        super().hideEvent(event)

    def _on_editor_delete_clicked(self) -> None:
        """Handle user clicking the delete button inside the editor."""
        if self._current_note_id:
            self._delete_note(self._current_note_id, self.title_input.text())

    def _delete_note(self, note_id: str, title: str = "") -> None:
        """Delete a note with user confirmation."""
        display_title = title or "this note"
        reply = QMessageBox.question(
            self,
            "Delete Note",
            f"Are you sure you want to delete '{display_title}'?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        # Mark welcome created so deleting welcome note never resurrects it
        self._mark_welcome_created()

        # Remove from manual order
        manual_order = self._get_manual_order()
        if note_id in manual_order:
            manual_order.remove(note_id)
            self._save_manual_order(manual_order)

        # Soft-delete note into .trash (recoverable for 30 days)
        try:
            from dock_twoo.tasks import NotesService
            NotesService(self.notes_dir).delete(note_id, soft=True)
        except Exception:
            file_path = self.notes_dir / f"{note_id}.json"
            if file_path.exists():
                try:
                    file_path.unlink()
                except Exception:
                    pass

        # If currently open in editor, navigate back to list view
        if self._current_note_id == note_id:
            self._go_back_to_list()
        else:
            self._load_notes()

        self.toast.show_message("Note moved to trash (recoverable for 30 days)")

    def _filter_notes(self, query: str) -> None:
        """Filter notes list in real-time matching both title and note content."""
        q = query.strip().lower()
        visible_count = 0
        for card in self._note_cards.values():
            if not q:
                card.setVisible(True)
                visible_count += 1
            else:
                matches_title = q in card.title.lower()
                matches_body = q in card.body.lower()
                is_match = matches_title or matches_body
                card.setVisible(is_match)
                if is_match:
                    visible_count += 1

        self.collection_label.setText(f"{visible_count} of {len(self._note_cards)} notes" if q else f"{visible_count} notes · Your collection")
        if visible_count == 0:
            if q:
                self.empty_label.setText(f"No notes matching \"{query}\"")
            else:
                self.empty_label.setText("Your next idea starts here.\nCreate a note to save it.")
            self.empty_label.setVisible(True)
        else:
            self.empty_label.setVisible(False)

    def update_config(self, config: DockConfig) -> None:
        super().update_config(config)
        new_notes_dir = self.config.get_notes_dir()
        if new_notes_dir != self.notes_dir:
            self.notes_dir = new_notes_dir
            self.notes_dir.mkdir(parents=True, exist_ok=True)
            self.state_file = self.notes_dir / '.state.json'
        self._load_notes()
