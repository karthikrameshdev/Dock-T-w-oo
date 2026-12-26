"""In-App Open-Source Chromium Browser window and Dock companion drawer.

Provides:
- `AgentChromiumWindow`: Full multi-tabbed Chromium browser window sharing the persistent
  agent profile (`ForcePersistentCookies`), live agent handoff banner, 1-click encrypted
  Vault sign-in & credential saver, and embedded Visual Workflow Designer launcher.
- `BrowserAppWidget`: Dock companion drawer (`id="browser"`) for quick URL/Research launch,
  saved Vault auto-login site management, bookmarks, and recent agent visits.
"""

from __future__ import annotations

from typing import Any, Dict, Optional
import uuid

from PySide6.QtCore import QTimer, QUrl, Qt
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSizePolicy,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from dock_twoo.browser import (
    ChromiumBrowserManager,
    chromium_engine_info,
    get_browser_manager,
    normalize_browser_url,
    open_settings_in_app_browser,
)
from dock_twoo.ui.apps.base_app import BaseAttachedApp


class SaveVaultLoginDialog(QDialog):
    """Modal dialog to save or update a site credential in encrypted Vault."""

    def __init__(self, url: str = "", title: str = "", parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setWindowTitle("Save Site Login to Vault")
        self.setMinimumWidth(380)
        self.setStyleSheet(
            """
            QDialog { background: #111622; color: #e2e8f0; }
            QLabel { color: #cbd5e1; font-size: 12px; }
            QLineEdit {
                background: #1a2234; color: #f8fafc; border: 1px solid rgba(255,255,255,0.14);
                border-radius: 7px; padding: 7px 10px; font-size: 12px;
            }
            QCheckBox { color: #cbd5e1; font-size: 12px; }
            QPushButton {
                background: #2563eb; color: #ffffff; border: none; border-radius: 7px;
                padding: 7px 14px; font-weight: 600;
            }
            """
        )
        layout = QVBoxLayout(self)
        form = QFormLayout()
        form.setSpacing(10)

        self.url_input = QLineEdit(url, self)
        self.url_input.setPlaceholderText("https://vpn.example.com")
        self.title_input = QLineEdit(title, self)
        self.title_input.setPlaceholderText("Corporate VPN / Medium / YouTube")
        self.username_input = QLineEdit("", self)
        self.username_input.setPlaceholderText("Username or email")
        self.password_input = QLineEdit("", self)
        self.password_input.setEchoMode(QLineEdit.EchoMode.Password)
        self.password_input.setPlaceholderText("Password (AES-256-GCM encrypted in Vault)")
        self.auto_login_cb = QCheckBox("Automatically fill & sign in during agent and scheduled tasks", self)
        self.auto_login_cb.setChecked(True)

        form.addRow("Site URL:", self.url_input)
        form.addRow("Label:", self.title_input)
        form.addRow("Username:", self.username_input)
        form.addRow("Password:", self.password_input)
        layout.addLayout(form)
        layout.addWidget(self.auto_login_cb)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel,
            self,
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)


class AgentChromiumWindow(QWidget):
    """Full interactive multi-tabbed Open-Source Chromium window shared with AI agents."""

    def __init__(self, manager: ChromiumBrowserManager, parent: Optional[QWidget] = None):
        super().__init__(parent, Qt.WindowType.Window)
        self.manager = manager
        info = chromium_engine_info(manager.storage_root)
        self.setWindowTitle(f"Dock T(w)oo Chromium ({info.get('chromium_version', 'Embedded')}) — Agent Browser")
        self.resize(1180, 780)
        self._views: Dict[str, Any] = {}
        self._tab_order: list[str] = []

        self.setStyleSheet(
            """
            QWidget#AgentChromiumRoot { background: #0b0f19; color: #e2e8f0; }
            QFrame#BrowserToolbar {
                background: #121826;
                border-bottom: 1px solid rgba(255, 255, 255, 0.09);
            }
            QFrame#AgentBanner {
                background: rgba(37, 99, 235, 0.22);
                border-bottom: 1px solid rgba(96, 165, 250, 0.45);
            }
            QLineEdit#Omnibox {
                background: #0b0f19;
                color: #f8fafc;
                border: 1px solid rgba(255, 255, 255, 0.14);
                border-radius: 8px;
                padding: 7px 12px;
                font-size: 13px;
            }
            QLineEdit#Omnibox:focus {
                border: 1px solid #3b82f6;
            }
            QPushButton {
                background: rgba(255, 255, 255, 0.06);
                color: #e2e8f0;
                border: 1px solid rgba(255, 255, 255, 0.1);
                border-radius: 7px;
                padding: 6px 11px;
                font-size: 12px;
                font-weight: 600;
            }
            QPushButton:hover { background: rgba(255, 255, 255, 0.12); }
            QPushButton[role="primary"] {
                background: #2563eb;
                border-color: #3b82f6;
                color: #ffffff;
            }
            QTabWidget::pane { border: none; background: #0b0f19; }
            QTabBar::tab {
                background: #131a29;
                color: #94a3b8;
                padding: 7px 14px;
                margin-right: 4px;
                border-top-left-radius: 7px;
                border-top-right-radius: 7px;
                max-width: 220px;
            }
            QTabBar::tab:selected {
                background: #1e293b;
                color: #f8fafc;
            }
            """
        )
        self.setObjectName("AgentChromiumRoot")
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # Navigation & Vault Toolbar
        toolbar = QFrame(self)
        toolbar.setObjectName("BrowserToolbar")
        tb = QHBoxLayout(toolbar)
        tb.setContentsMargins(10, 8, 10, 8)
        tb.setSpacing(6)

        self.back_btn = QPushButton("◀", toolbar)
        self.back_btn.setToolTip("Back")
        self.back_btn.clicked.connect(self._go_back)
        self.fwd_btn = QPushButton("▶", toolbar)
        self.fwd_btn.setToolTip("Forward")
        self.fwd_btn.clicked.connect(self._go_forward)
        self.reload_btn = QPushButton("↻", toolbar)
        self.reload_btn.setToolTip("Reload")
        self.reload_btn.clicked.connect(self._reload)

        self.omnibox = QLineEdit(toolbar)
        self.omnibox.setObjectName("Omnibox")
        self.omnibox.setPlaceholderText("Enter URL or search Google (sessions & logins persist for AI agents)…")
        self.omnibox.returnPressed.connect(self._navigate_from_omnibox)

        self.vault_fill_btn = QPushButton("🔐 Vault Sign-In", toolbar)
        self.vault_fill_btn.setToolTip("Auto-fill & sign in using saved Vault credentials for this domain")
        self.vault_fill_btn.clicked.connect(self._vault_login_current)

        self.vault_save_btn = QPushButton("+ Save Login", toolbar)
        self.vault_save_btn.setToolTip("Save credentials for this site into encrypted Vault")
        self.vault_save_btn.clicked.connect(self._open_save_vault_dialog)

        self.workflows_btn = QPushButton("⚡ Workflow Designer", toolbar)
        self.workflows_btn.setProperty("role", "primary")
        self.workflows_btn.clicked.connect(self.open_workflow_designer_tab)

        self.settings_btn = QPushButton("⚙ Settings", toolbar)
        self.settings_btn.setToolTip("Open Dock T(w)oo Configuration Console in this browser")
        self.settings_btn.clicked.connect(self.open_settings_tab)

        self.new_tab_btn = QPushButton("+ Tab", toolbar)
        self.new_tab_btn.clicked.connect(lambda: self.open_or_focus_tab(url=self.manager.home_url))

        for w in (
            self.back_btn,
            self.fwd_btn,
            self.reload_btn,
            self.omnibox,
            self.vault_fill_btn,
            self.vault_save_btn,
            self.workflows_btn,
            self.settings_btn,
            self.new_tab_btn,
        ):
            tb.addWidget(w, 1 if w is self.omnibox else 0)
        root.addWidget(toolbar)

        # Agent / Auth Status Banner
        self.banner = QFrame(self)
        self.banner.setObjectName("AgentBanner")
        bl = QHBoxLayout(self.banner)
        bl.setContentsMargins(14, 7, 14, 7)
        self.banner_label = QLabel("", self.banner)
        self.banner_label.setWordWrap(True)
        self.banner_label.setStyleSheet("color: #dbeafe; font-size: 12px;")
        dismiss_btn = QPushButton("Dismiss", self.banner)
        dismiss_btn.clicked.connect(self.banner.hide)
        bl.addWidget(self.banner_label, 1)
        bl.addWidget(dismiss_btn)
        self.banner.hide()
        root.addWidget(self.banner)

        # Tabbed Chromium Viewport
        self.tabs = QTabWidget(self)
        self.tabs.setTabsClosable(True)
        self.tabs.setDocumentMode(True)
        self.tabs.tabCloseRequested.connect(self._close_tab_index)
        self.tabs.currentChanged.connect(self._on_tab_switched)
        root.addWidget(self.tabs, 1)

        self.manager.credential_saved.connect(self._on_credential_captured)

    def _on_credential_captured(self, meta: dict) -> None:
        self.set_agent_banner(
            f"Saved login for {meta.get('domain')} ({meta.get('username') or 'account'}) to encrypted Vault. "
            "Agents and scheduled workflows can now sign in automatically."
        )

    def set_agent_banner(self, message: str) -> None:
        if not message:
            self.banner.hide()
            return
        self.banner_label.setText(message)
        self.banner.show()

    def current_tab_id(self) -> str:
        idx = self.tabs.currentIndex()
        if 0 <= idx < len(self._tab_order):
            return self._tab_order[idx]
        return ""

    def attach_existing_page(self, tab_id: str, page, *, title: str = "New Tab") -> str:
        if tab_id in self._views:
            idx = self._tab_order.index(tab_id)
            self.tabs.setCurrentIndex(idx)
            return tab_id

        from PySide6.QtWebEngineWidgets import QWebEngineView

        page.setAudioMuted(False)
        page.autonomous_mode = False
        view = QWebEngineView(self.tabs)
        view.setPage(page)
        self._views[tab_id] = view
        self._tab_order.append(tab_id)
        idx = self.tabs.addTab(view, (title or "Tab")[:28])
        self.tabs.setCurrentIndex(idx)

        page.titleChanged.connect(lambda t, tid=tab_id: self._update_tab_title(tid, t))
        page.urlChanged.connect(lambda qurl, tid=tab_id: self._update_tab_url(tid, qurl))
        if page.url().toString() and page.url().toString() != "about:blank":
            self.omnibox.setText(page.url().toString())
        return tab_id

    def open_or_focus_tab(self, tab_id: str = "", url: str = "") -> str:
        tid = tab_id or f"tab-{uuid.uuid4().hex[:6]}"
        page = self.manager._ensure_page_gui(tid, autonomous=False)
        self.attach_existing_page(tid, page, title=page.title() or "New Tab")
        if url:
            norm = normalize_browser_url(url)
            page.setUrl(QUrl(norm))
            self.omnibox.setText(norm)
        return tid

    def open_workflow_designer_tab(self) -> str:
        from dock_twoo.config import ConfigManager

        cfg = ConfigManager().config
        wf_url = f"http://127.0.0.1:{cfg.server_port}/workflows.html"
        return self.open_or_focus_tab(tab_id="workflow-designer", url=wf_url)

    def open_settings_tab(self) -> str:
        from dock_twoo.config import ConfigManager

        cfg = ConfigManager().config
        settings_url = f"http://{cfg.server_host}:{cfg.server_port}/"
        return self.open_or_focus_tab(tab_id="settings-console", url=settings_url)

    def _update_tab_title(self, tab_id: str, title: str) -> None:
        if tab_id in self._tab_order:
            idx = self._tab_order.index(tab_id)
            self.tabs.setTabText(idx, (title or "Tab")[:28])

    def _update_tab_url(self, tab_id: str, qurl: QUrl) -> None:
        if tab_id == self.current_tab_id():
            self.omnibox.setText(qurl.toString())

    def _on_tab_switched(self, idx: int) -> None:
        if 0 <= idx < len(self._tab_order):
            tid = self._tab_order[idx]
            page = self.manager._pages.get(tid)
            if page is not None:
                self.omnibox.setText(page.url().toString())

    def _navigate_from_omnibox(self) -> None:
        raw = self.omnibox.text().strip()
        if not raw:
            return
        try:
            norm = normalize_browser_url(raw)
        except ValueError as exc:
            self.set_agent_banner(str(exc))
            return
        tid = self.current_tab_id() or self.open_or_focus_tab()
        page = self.manager._ensure_page_gui(tid, autonomous=False)
        page.setUrl(QUrl(norm))

    def _go_back(self) -> None:
        page = self.manager._pages.get(self.current_tab_id())
        if page is not None:
            page.triggerAction(page.WebAction.Back)

    def _go_forward(self) -> None:
        page = self.manager._pages.get(self.current_tab_id())
        if page is not None:
            page.triggerAction(page.WebAction.Forward)

    def _reload(self) -> None:
        page = self.manager._pages.get(self.current_tab_id())
        if page is not None:
            page.triggerAction(page.WebAction.Reload)

    def _vault_login_current(self) -> None:
        tid = self.current_tab_id()
        if not tid:
            return
        res = self.manager.login_with_vault(tab_id=tid, prompt_if_missing=False)
        if res.get("used_vault") and res.get("authenticated"):
            self.set_agent_banner(f"Signed into {res.get('domain')} via Vault ({res.get('vault_title')}).")
        elif res.get("already_authenticated"):
            self.set_agent_banner("No login form detected on this page (session appears active).")
        else:
            self.set_agent_banner(res.get("message") or "No matching Vault credential found. Click '+ Save Login' to store one.")

    def _open_save_vault_dialog(self) -> None:
        tid = self.current_tab_id()
        page = self.manager._pages.get(tid) if tid else None
        cur_url = page.url().toString() if page is not None else self.omnibox.text().strip()
        cur_title = page.title() if page is not None else ""
        dlg = SaveVaultLoginDialog(url=cur_url, title=cur_title, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            try:
                saved = self.manager.vault_bridge.save_site_credential(
                    url=dlg.url_input.text().strip(),
                    username=dlg.username_input.text().strip(),
                    password=dlg.password_input.text(),
                    title=dlg.title_input.text().strip(),
                    auto_login=dlg.auto_login_cb.isChecked(),
                )
                self.set_agent_banner(
                    f"Encrypted and saved '{saved['title']}' in Vault. Auto-login enabled: {saved['auto_login']}."
                )
            except Exception as exc:
                self.set_agent_banner(f"Could not save login: {exc}")

    def detach_tab(self, tab_id: str) -> None:
        if tab_id not in self._tab_order:
            return
        idx = self._tab_order.index(tab_id)
        self._tab_order.pop(idx)
        view = self._views.pop(tab_id, None)
        self.tabs.removeTab(idx)
        if view is not None:
            try:
                view.setPage(None)
            except Exception:
                pass
            view.deleteLater()

    def _close_tab_index(self, idx: int) -> None:
        if 0 <= idx < len(self._tab_order):
            tid = self._tab_order[idx]
            if tid == "agent":
                # Detach view without destroying background agent page
                self.detach_tab(tid)
            else:
                self.manager.close_tab(tid)

    def prepare_shutdown(self) -> None:
        for tid in list(self._tab_order):
            self.detach_tab(tid)


def _breakable_text(value: str) -> str:
    """Allow long domains, emails, and URLs to wrap cleanly inside narrow cards."""
    text = str(value or "")
    for ch in ("@", "/", ".", "-", "_"):
        text = text.replace(ch, ch + "\u200b")
    return text


class BrowserAppWidget(BaseAttachedApp):
    """Dock drawer for the In-App Open-Source Chromium Browser & Vault Session Hub.

    Scrolls strictly top-to-bottom via `BaseAttachedApp.content_scroll` with zero
    horizontal overflow, zero nested scrollboxes, and fixed-width responsive cards.
    """

    def __init__(self, config, parent: Optional[QWidget] = None):
        super().__init__("browser", "Chromium Browser", config, parent)
        self._browser_mgr: Optional[ChromiumBrowserManager] = None
        self._signature = ""
        self._build_ui()

        self.timer = QTimer(self)
        self.timer.setInterval(3000)
        self.timer.timeout.connect(lambda: self.refresh() if self.isVisible() else None)
        self.refresh()

    @property
    def browser_mgr(self) -> ChromiumBrowserManager:
        if self._browser_mgr is None:
            self._browser_mgr = get_browser_manager(self.config.get_storage_path())
        return self._browser_mgr

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.refresh()
        self.timer.start()

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        self.timer.stop()

    def _button(
        self,
        text: str,
        callback,
        role: Optional[str] = None,
        *,
        height: int = 38,
        compact: bool = False,
    ) -> QPushButton:
        btn = QPushButton(text, self)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setMinimumWidth(0)
        btn.setMinimumHeight(height)
        btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        if compact:
            btn.setStyleSheet("padding: 6px 8px;")
        if role:
            btn.setProperty("role", role)
        btn.clicked.connect(callback)
        return btn

    def _wrapped_label(self, text: str, parent: QWidget, *, role: Optional[str] = None, bold: bool = False) -> QLabel:
        lbl = QLabel(text, parent)
        lbl.setTextFormat(Qt.TextFormat.PlainText)
        lbl.setWordWrap(True)
        lbl.setMinimumWidth(0)
        lbl.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        if role:
            lbl.setProperty("role", role)
        if bold:
            f = lbl.font()
            f.setBold(True)
            lbl.setFont(f)
        return lbl

    @staticmethod
    def _clear_layout(layout: QVBoxLayout) -> None:
        while layout.count():
            item = layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()

    def _build_ui(self) -> None:
        info = chromium_engine_info(self.config.get_storage_path())

        # 1. Engine Status & Primary Actions Card
        self.engine_card = QFrame(self)
        self.engine_card.setProperty("role", "card")
        self.engine_card.setMinimumWidth(0)
        el = QVBoxLayout(self.engine_card)
        el.setContentsMargins(14, 12, 14, 12)
        el.setSpacing(8)

        hdr_row = QHBoxLayout()
        hdr_row.setSpacing(8)
        ver = info.get("chromium_version", "Embedded")
        title = self._wrapped_label(f"Chromium {ver}", self.engine_card, bold=True)
        badge = QLabel("● Ready", self.engine_card)
        badge.setProperty("role", "success")
        badge.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        hdr_row.addWidget(title, 1)
        hdr_row.addWidget(badge, 0)
        el.addLayout(hdr_row)

        sub = self._wrapped_label(
            "Persistent logged-in cookies · Encrypted Vault auto-login",
            self.engine_card,
            role="muted",
        )
        el.addWidget(sub)

        # Primary full-width launch button (never cramped or clipped)
        self.open_browser_btn = self._button(
            "Open Chromium Window",
            self._open_full_window,
            "primary",
            height=40,
        )
        el.addWidget(self.open_browser_btn)

        # Balanced compact secondary row (2 spacious buttons — zero truncation even at 320px width)
        sec_row = QHBoxLayout()
        sec_row.setSpacing(8)
        self.open_workflows_btn = self._button(
            "⚡ Workflows",
            self._open_workflow_designer,
            height=36,
            compact=True,
        )
        self.open_workflows_btn.setToolTip("Open Visual Workflow Designer in In-App Chromium")
        self.open_settings_btn = self._button(
            "⚙ Settings",
            self._open_settings_console,
            height=36,
            compact=True,
        )
        self.open_settings_btn.setToolTip("Open Settings Console in In-App Chromium")
        sec_row.addWidget(self.open_workflows_btn, 1)
        sec_row.addWidget(self.open_settings_btn, 1)
        el.addLayout(sec_row)
        self.content_layout.addWidget(self.engine_card)

        # 2. Navigate or Deep Research Card
        self.nav_card = QFrame(self)
        self.nav_card.setProperty("role", "card")
        self.nav_card.setMinimumWidth(0)
        nl = QVBoxLayout(self.nav_card)
        nl.setContentsMargins(14, 12, 14, 12)
        nl.setSpacing(8)

        nl.addWidget(self._wrapped_label("OPEN SITE OR DEEP RESEARCH", self.nav_card, role="section"))

        self.url_input = QLineEdit(self.nav_card)
        self.url_input.setPlaceholderText("Enter URL or research topic…")
        self.url_input.setClearButtonEnabled(True)
        self.url_input.setMinimumWidth(0)
        self.url_input.setMinimumHeight(38)
        self.url_input.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.url_input.returnPressed.connect(self._launch_url)
        nl.addWidget(self.url_input)

        act_row = QHBoxLayout()
        act_row.setSpacing(8)
        self.launch_btn = self._button("Launch Site", self._launch_url, "primary", height=38, compact=True)
        self.research_btn = self._button("Deep Research", self._run_quick_research, height=38, compact=True)
        act_row.addWidget(self.launch_btn, 1)
        act_row.addWidget(self.research_btn, 1)
        nl.addLayout(act_row)

        quick_row = QHBoxLayout()
        quick_row.setSpacing(6)
        for label, target in (
            ("Google", "https://www.google.com"),
            ("Medium", "https://medium.com"),
            ("YouTube", "https://www.youtube.com"),
        ):
            b = self._button(label, lambda _=False, u=target: self._open_target(u), height=32, compact=True)
            quick_row.addWidget(b, 1)
        nl.addLayout(quick_row)
        self.content_layout.addWidget(self.nav_card)

        # 3. Saved Vault Auto-Login Sites (full-width vertical cards — zero horizontal scroll)
        vault_hdr = QHBoxLayout()
        vault_hdr.setSpacing(8)
        vh_lbl = self._wrapped_label("VAULT AUTO-LOGIN SITES", self, role="section")
        self.vault_count_lbl = QLabel("0 saved", self)
        self.vault_count_lbl.setProperty("role", "muted")
        self.vault_count_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        vault_hdr.addWidget(vh_lbl, 1)
        vault_hdr.addWidget(self.vault_count_lbl, 0)
        self.content_layout.addLayout(vault_hdr)

        self.add_login_btn = self._button(
            "+ Save Site Login to Vault",
            self._add_vault_login,
            height=36,
            compact=True,
        )
        self.add_login_btn.setToolTip("Save site credentials to encrypted Vault")
        self.content_layout.addWidget(self.add_login_btn)

        self.vault_sites_host = QWidget(self)
        self.vault_sites_host.setMinimumWidth(0)
        self.vault_sites_layout = QVBoxLayout(self.vault_sites_host)
        self.vault_sites_layout.setContentsMargins(0, 0, 0, 0)
        self.vault_sites_layout.setSpacing(8)
        self.content_layout.addWidget(self.vault_sites_host)

        # 4. Recent Chromium & Agent Activity (full-width vertical cards — zero horizontal scroll)
        self.content_layout.addWidget(
            self._wrapped_label("RECENT CHROMIUM & AGENT ACTIVITY", self, role="section")
        )
        self.visits_host = QWidget(self)
        self.visits_host.setMinimumWidth(0)
        self.visits_layout = QVBoxLayout(self.visits_host)
        self.visits_layout.setContentsMargins(0, 0, 0, 0)
        self.visits_layout.setSpacing(8)
        self.content_layout.addWidget(self.visits_host)

        self.content_layout.addStretch(1)

        self.status_hint = self._wrapped_label(
            "Log in once in Chromium; agents and scheduled workflows reuse the session automatically.",
            self,
            role="muted",
        )
        self.content_layout.addWidget(self.status_hint)

    def _build_vault_site_card(self, site: Dict[str, Any]) -> QFrame:
        card = QFrame(self.vault_sites_host)
        card.setProperty("role", "card")
        card.setMinimumWidth(0)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(6)

        top = QHBoxLayout()
        top.setSpacing(8)
        raw_title = site.get("title") or site.get("domain") or "Saved Login"
        title_lbl = self._wrapped_label(_breakable_text(raw_title), card, bold=True)
        auto_on = bool(site.get("auto_login", True))
        mode_lbl = QLabel("Auto-Login" if auto_on else "Manual", card)
        mode_lbl.setProperty("role", "success" if auto_on else "muted")
        mode_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignTop)
        top.addWidget(title_lbl, 1)
        top.addWidget(mode_lbl, 0)
        lay.addLayout(top)

        meta_parts = [p for p in (site.get("domain"), site.get("username")) if p]
        if meta_parts:
            meta_lbl = self._wrapped_label(_breakable_text(" · ".join(meta_parts)), card, role="muted")
            lay.addWidget(meta_lbl)

        target_url = site.get("url") or (f"https://{site['domain']}" if site.get("domain") else "")
        if target_url:
            open_btn = self._button(
                "Open & Sign In",
                lambda _=False, u=target_url: self._open_target(u),
                height=32,
                compact=True,
            )
            lay.addWidget(open_btn)
        return card

    def _build_visit_card(self, visit: Dict[str, Any]) -> QFrame:
        card = QFrame(self.visits_host)
        card.setProperty("role", "card")
        card.setMinimumWidth(0)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(12, 9, 12, 9)
        lay.setSpacing(5)

        label = visit.get("title") or visit.get("domain") or visit.get("url") or "Visited Page"
        lay.addWidget(self._wrapped_label(_breakable_text(label[:120]), card, bold=True))

        actor = visit.get("actor", "agent")
        auth_txt = "Authenticated" if visit.get("authenticated") else "Session"
        domain = visit.get("domain") or ""
        meta = " · ".join(p for p in (actor, domain, auth_txt) if p)
        lay.addWidget(self._wrapped_label(_breakable_text(meta), card, role="muted"))

        url = visit.get("url") or ""
        if url:
            btn = self._button(
                "Open in Chromium",
                lambda _=False, u=url: self._open_target(u),
                height=30,
                compact=True,
            )
            lay.addWidget(btn)
        return card

    def _build_empty_card(self, parent_host: QWidget, message: str) -> QFrame:
        card = QFrame(parent_host)
        card.setProperty("role", "subtle")
        card.setMinimumWidth(0)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.addWidget(self._wrapped_label(message, card, role="muted"))
        return card

    def _open_full_window(self) -> None:
        self.browser_mgr.show_browser_window(url=self.browser_mgr.home_url)

    def _open_workflow_designer(self) -> None:
        wf_url = f"http://127.0.0.1:{self.config.server_port}/workflows.html"
        self.browser_mgr.show_browser_window(url=wf_url, tab_id="workflow-designer")

    def _open_settings_console(self) -> None:
        open_settings_in_app_browser(config=self.config)

    def _open_target(self, url: str) -> None:
        self.browser_mgr.show_browser_window(url=url)

    def _launch_url(self) -> None:
        raw = self.url_input.text().strip() or self.browser_mgr.home_url
        self.browser_mgr.show_browser_window(url=raw)
        self.refresh()

    def _run_quick_research(self) -> None:
        topic = self.url_input.text().strip()
        if not topic:
            self.status_hint.setText("Enter a research topic above (e.g. 'Quantum computing breakthroughs').")
            return
        self.status_hint.setText(f"Running Chromium Deep Research on '{topic}'…")
        from dock_twoo.brain.manager import BrainManager

        mgr = BrainManager._instance
        if mgr is not None:
            mgr.submit_request(f"deep research {topic}", source="console")
        else:
            from dock_twoo.deep_research import DeepResearchEngine

            res = DeepResearchEngine(self.config.get_storage_path(), browser=self.browser_mgr).research(topic)
            self.status_hint.setText(f"Research saved to Notes ({res['source_count']} sources read).")
        self.refresh()

    def _add_vault_login(self) -> None:
        dlg = SaveVaultLoginDialog(url=self.url_input.text().strip(), parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            try:
                saved = self.browser_mgr.vault_bridge.save_site_credential(
                    url=dlg.url_input.text().strip(),
                    username=dlg.username_input.text().strip(),
                    password=dlg.password_input.text(),
                    title=dlg.title_input.text().strip(),
                    auto_login=dlg.auto_login_cb.isChecked(),
                )
                self.status_hint.setText(f"Saved '{saved['title']}' to encrypted Vault.")
                self.refresh()
            except Exception as exc:
                self.status_hint.setText(f"Error: {exc}")

    def refresh(self) -> None:
        from dock_twoo.browser import BrowserHistoryStore, BrowserVaultBridge

        storage_root = self.config.get_storage_path()
        sites = BrowserVaultBridge(vault_dir=storage_root / "vault").list_saved_sites()
        visits = BrowserHistoryStore(storage_root / "browser").recent_visits(10)
        sig = repr((sites, visits))
        if sig == self._signature:
            return
        self._signature = sig

        self.vault_count_lbl.setText(f"{len(sites)} saved")
        self._clear_layout(self.vault_sites_layout)
        if not sites:
            self.vault_sites_layout.addWidget(
                self._build_empty_card(
                    self.vault_sites_host,
                    "No web logins saved in Vault yet. Click '+ Save Login' or sign into any site in Chromium.",
                )
            )
        else:
            for s in sites:
                self.vault_sites_layout.addWidget(self._build_vault_site_card(s))

        self._clear_layout(self.visits_layout)
        if not visits:
            self.visits_layout.addWidget(
                self._build_empty_card(self.visits_host, "No Chromium visits recorded yet.")
            )
        else:
            for v in visits:
                self.visits_layout.addWidget(self._build_visit_card(v))
