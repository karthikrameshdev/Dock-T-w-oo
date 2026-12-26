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

        self.new_tab_btn = QPushButton("+ Tab", toolbar)
        self.new_tab_btn.clicked.connect(lambda: self.open_or_focus_tab(url="https://www.google.com"))

        for w in (
            self.back_btn,
            self.fwd_btn,
            self.reload_btn,
            self.omnibox,
            self.vault_fill_btn,
            self.vault_save_btn,
            self.workflows_btn,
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


class BrowserAppWidget(BaseAttachedApp):
    """Dock drawer for the In-App Open-Source Chromium Browser & Vault Session Hub."""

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

    def _button(self, text: str, callback, role: Optional[str] = None) -> QPushButton:
        btn = QPushButton(text, self)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setMinimumHeight(38)
        if role:
            btn.setProperty("role", role)
        btn.clicked.connect(callback)
        return btn

    def _build_ui(self) -> None:
        info = chromium_engine_info(self.config.get_storage_path())

        # Engine status card
        engine_card = QFrame(self)
        engine_card.setProperty("role", "card")
        el = QVBoxLayout(engine_card)
        el.setContentsMargins(12, 10, 12, 10)
        el.setSpacing(5)

        title = QLabel(f"Open-Source Chromium {info.get('chromium_version', '')}", engine_card)
        f = title.font()
        f.setBold(True)
        title.setFont(f)
        el.addWidget(title)

        sub = QLabel(
            "Agent-optimized persistent browser · Shared logged-in cookies · Encrypted Vault auto-login",
            engine_card,
        )
        sub.setProperty("role", "muted")
        sub.setWordWrap(True)
        el.addWidget(sub)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        self.open_browser_btn = self._button("Open Chromium Window", self._open_full_window, "primary")
        self.open_workflows_btn = self._button("⚡ Workflow Designer", self._open_workflow_designer)
        btn_row.addWidget(self.open_browser_btn, 1)
        btn_row.addWidget(self.open_workflows_btn, 1)
        el.addLayout(btn_row)
        self.content_layout.addWidget(engine_card)

        # Quick Navigate or Deep Research Input
        nav_card = QFrame(self)
        nav_card.setProperty("role", "card")
        nl = QVBoxLayout(nav_card)
        nl.setContentsMargins(12, 10, 12, 10)
        nl.setSpacing(8)

        lbl = QLabel("OPEN SITE OR DEEP RESEARCH", nav_card)
        lbl.setProperty("role", "section")
        nl.addWidget(lbl)

        self.url_input = QLineEdit(nav_card)
        self.url_input.setPlaceholderText("URL (https://medium.com, VPN URL) or research topic…")
        self.url_input.setMinimumHeight(38)
        self.url_input.returnPressed.connect(self._launch_url)
        nl.addWidget(self.url_input)

        act_row = QHBoxLayout()
        act_row.setSpacing(8)
        act_row.addWidget(self._button("Launch & Login", self._launch_url, "primary"), 1)
        act_row.addWidget(self._button("🔍 Deep Research", self._run_quick_research), 1)
        nl.addLayout(act_row)

        # Quick platform shortcuts
        quick_row = QHBoxLayout()
        quick_row.setSpacing(6)
        for label, target in (
            ("Google", "https://www.google.com"),
            ("Medium", "https://medium.com"),
            ("YouTube", "https://www.youtube.com"),
        ):
            b = self._button(label, lambda _=False, u=target: self._open_target(u))
            b.setMinimumHeight(32)
            quick_row.addWidget(b, 1)
        nl.addLayout(quick_row)
        self.content_layout.addWidget(nav_card)

        # Saved Vault Auto-Login Sites
        vault_hdr = QHBoxLayout()
        vh_lbl = QLabel("VAULT AUTO-LOGIN SITES", self)
        vh_lbl.setProperty("role", "section")
        vault_hdr.addWidget(vh_lbl, 1)
        add_cred_btn = self._button("+ Add Site Login", self._add_vault_login)
        add_cred_btn.setMinimumHeight(30)
        vault_hdr.addWidget(add_cred_btn)
        self.content_layout.addLayout(vault_hdr)

        self.vault_sites_list = QListWidget(self)
        self.vault_sites_list.setFrameShape(QFrame.Shape.NoFrame)
        self.vault_sites_list.setMaximumHeight(140)
        self.vault_sites_list.itemDoubleClicked.connect(self._open_selected_vault_site)
        self.content_layout.addWidget(self.vault_sites_list)

        # Recent Agent & User Visits
        rec_lbl = QLabel("RECENT CHROMIUM & AGENT ACTIVITY", self)
        rec_lbl.setProperty("role", "section")
        self.content_layout.addWidget(rec_lbl)

        self.visits_list = QListWidget(self)
        self.visits_list.setFrameShape(QFrame.Shape.NoFrame)
        self.visits_list.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.visits_list.itemDoubleClicked.connect(self._open_selected_visit)
        self.content_layout.addWidget(self.visits_list, 1)

        self.status_hint = QLabel("Log in once in Chromium; agents & scheduled workflows reuse the session automatically.", self)
        self.status_hint.setProperty("role", "muted")
        self.status_hint.setWordWrap(True)
        self.content_layout.addWidget(self.status_hint)

    def _open_full_window(self) -> None:
        self.browser_mgr.show_browser_window(url="https://www.google.com")

    def _open_workflow_designer(self) -> None:
        wf_url = f"http://127.0.0.1:{self.config.server_port}/workflows.html"
        self.browser_mgr.show_browser_window(url=wf_url, tab_id="workflow-designer")

    def _open_target(self, url: str) -> None:
        self.browser_mgr.show_browser_window(url=url)

    def _launch_url(self) -> None:
        raw = self.url_input.text().strip() or "https://www.google.com"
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

    def _open_selected_vault_site(self, item: QListWidgetItem) -> None:
        data = item.data(Qt.ItemDataRole.UserRole) or {}
        if data.get("url"):
            self.browser_mgr.show_browser_window(url=data["url"])

    def _open_selected_visit(self, item: QListWidgetItem) -> None:
        data = item.data(Qt.ItemDataRole.UserRole) or {}
        if data.get("url"):
            self.browser_mgr.show_browser_window(url=data["url"])

    def refresh(self) -> None:
        from dock_twoo.browser import BrowserHistoryStore, BrowserVaultBridge

        storage_root = self.config.get_storage_path()
        sites = BrowserVaultBridge(vault_dir=storage_root / "vault").list_saved_sites()
        visits = BrowserHistoryStore(storage_root / "browser").recent_visits(12)
        sig = repr((sites, visits))
        if sig == self._signature:
            return
        self._signature = sig

        self.vault_sites_list.clear()
        if not sites:
            empty = QListWidgetItem("No web logins saved in Vault yet")
            empty.setFlags(Qt.ItemFlag.NoItemFlags)
            self.vault_sites_list.addItem(empty)
        else:
            for s in sites:
                auto_tag = "Auto-Login" if s.get("auto_login") else "Manual"
                user_part = f" · {s['username']}" if s.get("username") else ""
                it = QListWidgetItem(f"🔐 {s['title']} ({s['domain']}{user_part}) · {auto_tag}")
                it.setData(Qt.ItemDataRole.UserRole, s)
                it.setToolTip("Double-click to open in Chromium")
                self.vault_sites_list.addItem(it)

        self.visits_list.clear()
        if not visits:
            empty_v = QListWidgetItem("No Chromium visits recorded yet")
            empty_v.setFlags(Qt.ItemFlag.NoItemFlags)
            self.visits_list.addItem(empty_v)
        else:
            for v in visits:
                actor = v.get("actor", "agent")
                auth_icon = "🟢" if v.get("authenticated") else "🟡"
                label = v.get("title") or v.get("domain") or v.get("url")
                it = QListWidgetItem(f"{auth_icon} [{actor}] {label[:54]}")
                it.setData(Qt.ItemDataRole.UserRole, v)
                it.setToolTip(v.get("url", ""))
                self.visits_list.addItem(it)
