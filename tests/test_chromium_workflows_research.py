"""End-to-end tests for In-App Open-Source Chromium, Vault Auto-Login, Deep Research & Workflow Scheduler."""

from __future__ import annotations

from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import threading
import urllib.parse
import urllib.request

import pytest

from dock_twoo.brain.agent_tools import LocalTools
from dock_twoo.brain.companion_router import try_companion_fast_path
from dock_twoo.browser import (
    BrowserVaultBridge,
    ChromiumBrowserManager,
    chromium_engine_info,
    is_trusted_credential_origin,
)
from dock_twoo.config import ConfigManager
from dock_twoo.deep_research import DeepResearchEngine
from dock_twoo.server.web_server import ConsoleHTTPServer, ConsoleRequestHandler
from dock_twoo.summary import SummaryService
from dock_twoo.tasks import NotesService
from dock_twoo.ui.apps.browser_app import BrowserAppWidget
from dock_twoo.ui.apps.scheduler_app import SchedulerAppWidget
from dock_twoo.workflows import WorkflowEngine, WorkflowStore


class _LocalTestSiteHandler(BaseHTTPRequestHandler):
    """Local test web platform simulating VPN Portal, Medium/YouTube login wall, CAPTCHA gate, and Google SERP."""

    vpn_connected = False

    def log_message(self, format, *args):
        pass

    def _cookies(self) -> dict[str, str]:
        raw = self.headers.get("Cookie", "")
        out = {}
        for chunk in raw.split(";"):
            if "=" in chunk:
                k, v = chunk.strip().split("=", 1)
                out[k.strip()] = v.strip()
        return out

    def _html(self, body: str, *, status: int = 200, set_cookie: str = "") -> None:
        data = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Connection", "close")
        if set_cookie:
            self.send_header("Set-Cookie", set_cookie)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query)
        cookies = self._cookies()

        # 1. Corporate VPN Portal
        if path == "/vpn":
            if cookies.get("vpn_auth") == "ok":
                state = "Connected to VPN: Zero-Trust Tunnel Active" if _LocalTestSiteHandler.vpn_connected else "Authenticated · Tunnel Disconnected"
                self._html(
                    f"""<!DOCTYPE html><html><head><title>Corp VPN Gateway</title></head>
                    <body><main><h1>Corporate VPN Gateway</h1><p id="status">{state}</p>
                    <form method="POST" action="/vpn/connect"><button id="connect-btn" type="submit">Connect</button></form>
                    <a href="/vpn/logout">Disconnect</a></main></body></html>"""
                )
                return
            self._html(
                """<!DOCTYPE html><html><head><title>Corp VPN Sign In</title></head>
                <body><form method="POST" action="/vpn/login">
                <label for="user">Username</label><input id="user" name="username" type="text" />
                <label for="pw">Password</label><input id="pw" name="password" type="password" />
                <button type="submit">Sign In</button>
                </form></body></html>"""
            )
            return

        # 2. Authenticated Content Platform (Medium / YouTube style)
        if path == "/platform/article":
            if cookies.get("vpn_auth") == "ok":
                self._html(
                    """<!DOCTYPE html><html><head><title>Fault-Tolerant Quantum Systems — Member Digest</title>
                    <meta property="og:site_name" content="Medium" /></head>
                    <body><article><h1>Fault-Tolerant Quantum Systems</h1>
                    <p>Logical qubits suppress physical gate error rates below the 0.1% surface-code threshold using real-time syndrome decoding.</p>
                    <a href="/logout">Sign out</a></article></body></html>"""
                )
                return
            self._html(
                """<!DOCTYPE html><html><head><title>Sign in to Medium</title></head>
                <body><form method="POST" action="/vpn/login?next=/platform/article">
                <input name="email" type="email" placeholder="Email" />
                <input name="password" type="password" placeholder="Password" />
                <button type="submit">Sign In</button></form></body></html>"""
            )
            return

        # 3. Anti-bot / CAPTCHA human verification page (must NEVER be bypassed or clicked!)
        if path == "/challenge":
            self._html(
                """<!DOCTYPE html><html><head><title>Security Check</title></head>
                <body><div class="g-recaptcha"></div><p>Verify you are human to continue.</p>
                <button id="secret-btn">Continue</button></body></html>"""
            )
            return

        # 4. Search Engine SERP + 3 Deep Research Articles
        if path == "/search":
            q = query.get("q", [""])[0]
            host = f"http://127.0.0.1:{self.server.server_address[1]}"
            self._html(
                f"""<!DOCTYPE html><html><head><title>{q} - Search</title></head><body>
                <div class="g"><a href="{host}/research/qubits"><h3>Superconducting &amp; Trapped-Ion Qubits Overview</h3></a>
                <div class="VwiC3b">Quantum computers process information using coherent quantum superposition and entanglement.</div></div>
                <div class="g"><a href="{host}/research/error-correction"><h3>Surface Code Quantum Error Correction</h3></a>
                <div class="VwiC3b">Logical error rates drop exponentially when physical gate fidelity exceeds 99.5%.</div></div>
                <div class="g"><a href="{host}/research/applications"><h3>Quantum Simulation in Chemistry &amp; Materials</h3></a>
                <div class="VwiC3b">Quantum phase estimation accelerates molecular ground-state energy calculations by orders of magnitude.</div></div>
                </body></html>"""
            )
            return

        if path == "/research/qubits":
            self._html(
                """<!DOCTYPE html><html><head><title>Superconducting & Trapped-Ion Qubits Overview</title></head>
                <body><article><h1>Qubit Hardware Modalities</h1>
                <p>Superconducting transmon qubits operate at 15 millikelvin inside dilution refrigerators with two-qubit gate times under 40 nanoseconds.</p>
                <p>Trapped-ion quantum processors achieve all-to-all qubit connectivity and coherence times exceeding 10 seconds.</p>
                </article></body></html>"""
            )
            return

        if path == "/research/error-correction":
            self._html(
                """<!DOCTYPE html><html><head><title>Surface Code Quantum Error Correction</title></head>
                <body><article><h1>Topological Surface Codes</h1>
                <p>Surface code architectures encode one logical qubit across a 2D lattice of data and syndrome qubits to correct bit-flip and phase-flip errors simultaneously.</p>
                <p>Recent experiments demonstrated below-threshold error suppression with distance-7 logical qubit memories achieving 99.85% per-cycle fidelity.</p>
                </article></body></html>"""
            )
            return

        if path == "/research/applications":
            self._html(
                """<!DOCTYPE html><html><head><title>Quantum Simulation in Chemistry & Materials</title></head>
                <body><article><h1>Catalysis and Cryptography Impact</h1>
                <p>Fault-tolerant quantum computers target nitrogen-fixation catalyst simulation, battery electrolyte modeling, and lattice-based post-quantum cryptography analysis.</p>
                </article></body></html>"""
            )
            return

        self._html("<html><body>Not found</body></html>", status=404)

    def do_POST(self) -> None:
        parsed = urllib.parse.urlsplit(self.path)
        query = urllib.parse.parse_qs(parsed.query)
        length = int(self.headers.get("Content-Length", 0))
        form = urllib.parse.parse_qs(self.rfile.read(length).decode("utf-8"))

        if parsed.path == "/vpn/login":
            user = (form.get("username") or form.get("email") or [""])[0]
            pw = (form.get("password") or [""])[0]
            next_path = (query.get("next") or ["/vpn"])[0]
            if user == "karthik@corp.example" and pw == "VpnUltraSecret#2026":
                self.send_response(302)
                self.send_header("Set-Cookie", "vpn_auth=ok; Path=/; Max-Age=86400")
                self.send_header("Location", next_path)
                self.end_headers()
                return
            self._html("<html><body><p>Invalid credentials</p></body></html>", status=401)
            return

        if parsed.path == "/vpn/connect":
            if self._cookies().get("vpn_auth") == "ok":
                _LocalTestSiteHandler.vpn_connected = True
                self.send_response(302)
                self.send_header("Location", "/vpn")
                self.end_headers()
                return
            self._html("<html><body>Unauthorized</body></html>", status=403)
            return

        self._html("<html><body>Not found</body></html>", status=404)


class _DaemonHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


@pytest.fixture
def local_test_site():
    _LocalTestSiteHandler.vpn_connected = False
    server = _DaemonHTTPServer(("127.0.0.1", 0), _LocalTestSiteHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


def test_embedded_chromium_persistent_session_vault_autologin_and_challenge_safety(qapp, tmp_path, local_test_site):
    info = chromium_engine_info(tmp_path)
    assert info["available"] is True
    assert info["chromium_version"] not in ("", "unknown")

    # Origin policy: HTTPS required for public domains; loopback allowed for local gateways/tests
    assert is_trusted_credential_origin("https://vpn.corp.example.com/login")[0] is True
    assert is_trusted_credential_origin("http://evil.example.com/login")[0] is False
    assert is_trusted_credential_origin(f"{local_test_site}/vpn")[0] is True

    browser = ChromiumBrowserManager(storage_root=tmp_path)
    try:
        # 1. First visit without saved Vault credentials reports login_required=True
        first = browser.open_url(f"{local_test_site}/platform/article", tab_id="agent-1", auto_login_vault=True)
        assert first["login_required"] is True

        # 2. Save credential into AES-256-GCM Vault; zero secrets exposed in metadata
        secret_pw = "VpnUltraSecret#2026"
        saved_meta = browser.vault_bridge.save_site_credential(
            url=f"{local_test_site}/vpn",
            username="karthik@corp.example",
            password=secret_pw,
            title="Corporate VPN & SSO",
            auto_login=True,
        )
        assert saved_meta["saved"] is True
        assert secret_pw not in json.dumps(saved_meta)
        assert secret_pw not in json.dumps(browser.vault_bridge.list_saved_sites())

        # 3. Re-opening the protected article automatically signs in via Vault and extracts full article!
        authed = browser.open_url(f"{local_test_site}/platform/article", tab_id="agent-1", auto_login_vault=True)
        assert authed["vault_login"]["used_vault"] is True
        assert authed["vault_login"]["authenticated"] is True
        assert "Fault-Tolerant Quantum Systems" in authed["title"]
        assert "0.1% surface-code threshold" in authed["text"]
        assert secret_pw not in json.dumps(authed)

        # 4. Opening another tab in the same Chromium profile reuses persistent cookies WITHOUT needing to re-login!
        second_tab = browser.open_url(f"{local_test_site}/vpn", tab_id="agent-2", auto_login_vault=False)
        assert second_tab["login_required"] is False
        assert "Corporate VPN Gateway" in second_tab["text"]

        # 5. CAPTCHA / anti-bot gate is detected and strictly NEVER clicked or bypassed
        gated = browser.open_url(f"{local_test_site}/challenge", tab_id="agent-2", auto_login_vault=False)
        assert gated["human_action_required"] is True
        act_res = browser.act("click", tab_id="agent-2", target="#secret-btn")
        assert act_res["ok"] is False
        assert act_res.get("human_action_required") is True
    finally:
        browser.shutdown()


def test_seven_stage_chromium_deep_research_pipeline(qapp, tmp_path, local_test_site):
    browser = ChromiumBrowserManager(storage_root=tmp_path)
    try:
        engine = DeepResearchEngine(tmp_path, browser=browser)
        res = engine.research(
            "quantum computer error correction",
            max_sources=3,
            search_url_template=f"{local_test_site}/search?q={{query}}",
            synthesis_mode="local",
            save_to_notes=True,
        )
        assert res["source_count"] == 3
        stages = [step["stage"] for step in res["trace"]]
        for expected in (
            "navigate_search_engine",
            "search_query",
            "collect_search_results",
            "open_website",
            "read_website",
            "collect_corpus",
            "synthesize_summary",
        ):
            assert expected in stages

        assert "99.85%" in res["markdown"] or "millikelvin" in res["markdown"] or "surface" in res["markdown"].lower()
        assert res["note"] is not None
        notes = NotesService(tmp_path / "notes").list(query="Deep Research")
        assert notes["total"] == 1
        assert "quantum computer error correction" in notes["notes"][0]["title"]
    finally:
        browser.shutdown()


def test_workflow_scheduler_morning_vpn_pipeline_commands_and_summary(qapp, tmp_path, local_test_site):
    browser = ChromiumBrowserManager(storage_root=tmp_path)
    browser.vault_bridge.save_site_credential(
        url=f"{local_test_site}/vpn",
        username="karthik@corp.example",
        password="VpnUltraSecret#2026",
        title="Morning VPN",
        auto_login=True,
    )

    now_box = [time.time() if "time" in globals() else 1_790_000_000.0]
    import time as _time
    now_box[0] = _time.time()

    wf_store = WorkflowStore(tmp_path / "workflows", clock=lambda: now_box[0])
    due_dt = (datetime.now() + timedelta(minutes=5)).replace(second=0, microsecond=0)

    wf = wf_store.save(
        name="Morning VPN Auto-Connect & Briefing",
        description="Connects VPN in Chromium via Vault, runs pwd, and saves status note",
        trigger_type="schedule",
        schedule_when=due_dt.isoformat(),
        repeat="weekdays",
        authored_by="agent",
        steps=[
            {
                "type": "browser_open",
                "name": "Open VPN & Sign In via Vault",
                "config": {"url": f"{local_test_site}/vpn", "auto_login_vault": True, "show_window": False},
            },
            {
                "type": "browser_action",
                "name": "Click Connect VPN",
                "config": {"action": "click", "target": "Connect"},
            },
            {
                "type": "run_command",
                "name": "Verify Workspace Directory",
                "config": {"command": "pwd", "cwd": str(tmp_path)},
            },
            {
                "type": "create_note",
                "name": "Log VPN Connection Note",
                "config": {
                    "title": "VPN Connected — {{date}}",
                    "body": "VPN connected via workflow {{workflow.name}} in {{prev.text}}",
                },
            },
        ],
    )

    # Agent-authored workflow attempting unguarded command fails closed
    bad_wf = wf_store.save(
        name="Blocked Arbitrary Shell",
        trigger_type="manual",
        authored_by="agent",
        steps=[{"type": "run_command", "name": "Disallowed python", "config": {"command": "python3 -c 'print(1)'"}}],
    )

    engine = WorkflowEngine(tmp_path, store=wf_store, browser=browser)
    try:
        bad_run = engine.run_workflow(bad_wf["id"])
        assert bad_run["status"] == "failed"

        # Advance clock past due_dt -> poll_due claims the scheduled VPN workflow and advances next_due!
        now_box[0] = wf["next_due"] + 5.0
        claimed = wf_store.poll_due(now=now_box[0])
        assert len(claimed) == 1
        assert claimed[0]["id"] == wf["id"]
        assert claimed[0]["next_due"] > now_box[0]

        run_res = engine.run_workflow(wf["id"], trigger_source="schedule")
        assert run_res["status"] == "completed"
        assert _LocalTestSiteHandler.vpn_connected is True

        notes = NotesService(tmp_path / "notes").list(query="VPN Connected")
        assert notes["total"] == 1

        # Scheduled workflow run is also reflected in Today's cross-workspace Summary!
        summary_rep = SummaryService(tmp_path).generate("today")
        assert summary_rep["schedules"]["total"] >= 1
    finally:
        engine.close()
        browser.shutdown()


def test_visual_workflow_designer_apis_drawers_and_brain_tools(qtbot, qapp, tmp_path):
    cfg_mgr = ConfigManager(tmp_path / "config.json")
    cfg_mgr.update({"storage_path": str(tmp_path / "storage")})

    # Verify BrowserAppWidget and SchedulerAppWidget workflow controls instantiate cleanly
    browser_drawer = BrowserAppWidget(cfg_mgr.config)
    sched_drawer = SchedulerAppWidget(cfg_mgr.config)
    qtbot.addWidget(browser_drawer)
    qtbot.addWidget(sched_drawer)
    assert hasattr(sched_drawer, "workflow_designer_btn")

    # Fast-path voice scheduling for Morning VPN
    reply = try_companion_fast_path(
        "Schedule VPN connection every morning at 8:30 am for https://vpn.corp.example.com",
        storage_root=cfg_mgr.config.get_storage_path(),
    )
    assert reply is not None
    assert "Morning VPN Auto-Connect" in str(reply)

    # Validate Brain LocalTools list_workflows
    tools = LocalTools(manager=None)
    wf_store = WorkflowStore(cfg_mgr.config.get_storage_path() / "workflows")
    assert len(wf_store.list()) == 1

    # Start local WebConsoleServer and test /workflows.html + REST endpoints
    handler_cls = type("BoundTestConsoleHandler", (ConsoleRequestHandler,), {"config_manager": cfg_mgr})
    httpd = ConsoleHTTPServer(("127.0.0.1", 0), handler_cls)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        for asset in ("/workflows.html", "/workflows.js", "/workflows.css", "/icons/browser.svg"):
            with urllib.request.urlopen(base + asset) as r:
                assert r.status == 200
                assert len(r.read()) > 50

        req_wf = urllib.request.Request(base + "/api/workflows", headers={"X-Brain-Request": "local"})
        with urllib.request.urlopen(req_wf) as r:
            wf_payload = json.loads(r.read().decode("utf-8"))
            assert len(wf_payload["catalog"]) >= 8
            assert len(wf_payload["templates"]) >= 4
            assert len(wf_payload["workflows"]) == 1

        # Saving Vault login over /api/browser/vault requires X-Brain-Request: local and never returns secret
        post_vault = urllib.request.Request(
            base + "/api/browser/vault",
            data=json.dumps({
                "url": "https://medium.com/m/signin",
                "username": "reader@example.com",
                "password": "NeverReturnThisPassword!99",
                "title": "Medium Account",
            }).encode("utf-8"),
            headers={"Content-Type": "application/json", "X-Brain-Request": "local"},
            method="POST",
        )
        with urllib.request.urlopen(post_vault) as r:
            res_vault = json.loads(r.read().decode("utf-8"))
            assert res_vault["success"] is True
            assert "NeverReturnThisPassword!99" not in json.dumps(res_vault)

        req_browser = urllib.request.Request(base + "/api/browser", headers={"X-Brain-Request": "local"})
        with urllib.request.urlopen(req_browser) as r:
            b_payload = json.loads(r.read().decode("utf-8"))
            assert "NeverReturnThisPassword!99" not in json.dumps(b_payload)
            assert any(s["domain"] == "medium.com" for s in b_payload["saved_vault_sites"])
    finally:
        httpd.shutdown()
        httpd.server_close()


@pytest.mark.parametrize("panel_width", [320, 390])
def test_all_drawers_enforce_fixed_width_vertical_only_scroll_and_zero_button_clipping(qtbot, qapp, tmp_path, panel_width):
    from PySide6.QtCore import QRect, QTimer
    from PySide6.QtWidgets import QAbstractScrollArea, QFrame, QLineEdit, QPushButton
    from dock_twoo.browser import BrowserHistoryStore, BrowserVaultBridge
    from dock_twoo.config import DockConfig
    from dock_twoo.ui.attached_window import AttachedWindow

    storage = tmp_path / f"storage_{panel_width}"
    BrowserVaultBridge(vault_dir=storage / "vault").save_site_credential(
        url="https://cloud.mongodb.com/v2/org/login",
        username="karthik.ramesh@very-long-enterprise-organization-domain.example.com",
        password="TestVaultPassword#2026",
        title="MongoDB Atlas Production Cluster Console",
        auto_login=True,
    )
    BrowserHistoryStore(storage / "browser").record_visit(
        url="https://cloud.mongodb.com/v2/org/clusters/metrics/overview",
        title="MongoDB Atlas Cluster Metrics & Real-Time Performance Overview",
        tab_id="agent",
        actor="agent",
        authenticated=True,
    )

    cfg = DockConfig(storage_path=str(storage), edge="right", attached_width=panel_width, attached_height=620)
    drawer = AttachedWindow(cfg)
    qtbot.addWidget(drawer)
    dock_geom = QRect(1400, 40, 60, 720)

    for app_id in ("browser", "scheduler", "meetings", "summary", "tracer", "tasks", "notes", "vault", "brain"):
        drawer.show_app(app_id, dock_geom, icon_center_y=360)
        page = drawer._apps[app_id]
        if hasattr(page, "refresh"):
            page.refresh()
        qtbot.wait(20)

        # 1. Fixed uniform panel width across every drawer
        assert drawer.width() == panel_width, f"{app_id} violated fixed panel width"

        # 2. Inner content_widget never exceeds viewport width (strictly vertical-only scrolling)
        vp_w = page.content_scroll.viewport().width()
        assert vp_w > 0
        assert page.content_widget.width() <= vp_w, f"{app_id} content_widget overflowed viewport ({page.content_widget.width()} > {vp_w})"
        assert page.content_scroll.horizontalScrollBar().maximum() == 0

        # 3. Zero horizontal scrollbars on any child scroll/list/text area
        for sa in page.findChildren(QAbstractScrollArea):
            if sa.isVisible():
                assert sa.horizontalScrollBar().maximum() == 0 or not sa.horizontalScrollBar().isVisible(), (
                    f"{app_id} showed horizontal scrollbar in {type(sa).__name__}"
                )

        # 4. Every visible button, input, and card right edge stays strictly inside content_scroll viewport
        if app_id == "browser":
            for ctrl in page.findChildren(QPushButton) + page.findChildren(QLineEdit) + page.findChildren(QFrame):
                if not ctrl.isVisible() or ctrl in (page.close_btn, page.back_btn):
                    continue
                if not page.content_widget.isAncestorOf(ctrl):
                    continue
                top_left = ctrl.mapTo(page.content_widget, ctrl.rect().topLeft())
                bottom_right = ctrl.mapTo(page.content_widget, ctrl.rect().bottomRight())
                assert top_left.x() >= 0, f"Control clipped on left in {app_id}: {ctrl}"
                assert bottom_right.x() <= vp_w + 1, (
                    f"Control clipped on right in {app_id} ({bottom_right.x()} > {vp_w}): "
                    f"{getattr(ctrl, 'text', lambda: type(ctrl).__name__)()}"
                )
                if isinstance(ctrl, QPushButton) and ctrl.text():
                    avail_text_w = ctrl.width() - 12
                    needed_w = ctrl.fontMetrics().horizontalAdvance(ctrl.text())
                    assert needed_w <= avail_text_w + 4, (
                        f"Button label '{ctrl.text()}' truncated ({needed_w}px > {avail_text_w}px at panel={panel_width})"
                    )

    for timer in drawer.findChildren(QTimer):
        timer.stop()
    drawer.close()


def test_background_worker_thread_chromium_and_workflow_dispatch(qtbot, qapp, tmp_path, local_test_site):
    """Ensure HTTP / scheduler worker threads safely instantiate and drive Chromium on the Qt main thread."""
    ChromiumBrowserManager._instance = None
    outcome = {}

    def _worker():
        try:
            mgr = ChromiumBrowserManager.get_instance(storage_root=tmp_path)
            res = mgr.open_url(f"{local_test_site}/research/qubits", tab_id="bg-worker", auto_login_vault=False)
            outcome["title"] = res["title"]
            outcome["text"] = res["text"]
        except Exception as exc:
            outcome["error"] = exc

    worker = threading.Thread(target=_worker, daemon=True)
    worker.start()
    qtbot.waitUntil(lambda: not worker.is_alive(), timeout=15000)
    worker.join(timeout=1.0)
    try:
        assert "error" not in outcome, f"Worker thread failed: {outcome.get('error')}"
        assert "Superconducting" in outcome["title"]
        assert "millikelvin" in outcome["text"]
    finally:
        if ChromiumBrowserManager._instance is not None:
            ChromiumBrowserManager._instance.shutdown()
            ChromiumBrowserManager._instance = None


def test_zero_external_browser_imports_or_target_blank_across_codebase():
    """Verify not a single module or static page in Dock T(w)oo invokes external OS browsers."""
    repo_root = Path(__file__).resolve().parent.parent
    pkg_dir = repo_root / "dock_twoo"
    forbidden_py = ("import webbrowser", "webbrowser.open", "QDesktopServices.openUrl", "xdg-open")
    for py_file in pkg_dir.rglob("*.py"):
        src = py_file.read_text(encoding="utf-8")
        for token in forbidden_py:
            assert token not in src, f"Forbidden external browser call '{token}' found in {py_file}"

    static_dir = pkg_dir / "server" / "static"
    for web_file in list(static_dir.rglob("*.html")) + list(static_dir.rglob("*.js")):
        src = web_file.read_text(encoding="utf-8")
        assert 'target="_blank"' not in src and "target='_blank'" not in src, (
            f"External/popup target='_blank' found in {web_file}"
        )


def test_all_settings_and_web_launches_route_strictly_to_in_app_chromium(qtbot, qapp, tmp_path):
    """Ensure Dock Settings, Tray Console, Brain Settings, Meetings, Voice Router & open_url all use In-App Chromium."""
    from PySide6.QtCore import QPoint
    from PySide6.QtWidgets import QWidget
    from dock_twoo.browser import BrowserHistoryStore, get_browser_manager, open_settings_in_app_browser
    from dock_twoo.config import DockConfig
    from dock_twoo.meetings import MeetingConnectorManager
    from dock_twoo.server.web_server import WebConsoleServer
    from dock_twoo.ui.apps.settings_app import SettingsAppWidget
    from dock_twoo.ui.tray import DockTrayIcon

    ChromiumBrowserManager._instance = None
    cfg_mgr = ConfigManager(tmp_path / "config.json")
    cfg_mgr.update({"storage_path": str(tmp_path / "data"), "server_port": 29842})
    mgr = get_browser_manager(cfg_mgr.config.get_storage_path())
    cfg_mgr.config_updated.connect(
        lambda cfg: mgr.apply_browser_settings(cfg.app_settings.get("browser", {}))
    )

    try:
        # 1. Settings helper & Brain `#brain` deep link
        s1 = open_settings_in_app_browser(config=cfg_mgr.config)
        assert s1["shown"] is True and s1["in_app_browser"] is True
        assert s1["tab_id"] == "settings-console"
        assert s1["url"] == "http://127.0.0.1:29842/"

        s_brain = open_settings_in_app_browser("brain", config=cfg_mgr.config)
        assert s_brain["url"] == "http://127.0.0.1:29842/#brain"
        assert mgr.last_window_request["url"] == "http://127.0.0.1:29842/#brain"

        # 2. SettingsAppWidget button handler
        settings_widget = SettingsAppWidget(cfg_mgr.config)
        qtbot.addWidget(settings_widget)
        settings_widget._open_web_console()
        assert mgr.last_window_request["tab_id"] == "settings-console"
        assert mgr.last_window_request["url"] == "http://127.0.0.1:29842/"

        # 3. Tray 'Open Settings Console...' handler
        dummy_dock = QWidget()
        qtbot.addWidget(dummy_dock)
        tray = DockTrayIcon(dummy_dock, cfg_mgr)
        tray._open_console()
        assert mgr.last_window_request["tab_id"] == "settings-console"
        assert mgr.last_window_request["url"] == "http://127.0.0.1:29842/"

        # 4. WebConsoleServer.open_browser() (--console CLI path)
        ws = WebConsoleServer(cfg_mgr)
        ws_res = ws.open_browser("workflows")
        assert ws_res["in_app_browser"] is True
        assert ws_res["url"] == "http://127.0.0.1:29842/#workflows"

        # 5. Companion Voice Router ("Open settings" / "Open browser settings")
        r_set = try_companion_fast_path("Open settings", storage_root=cfg_mgr.config.get_storage_path())
        assert r_set is not None and "In-App Chromium" in str(r_set)
        r_bset = try_companion_fast_path("Open browser settings", storage_root=cfg_mgr.config.get_storage_path())
        assert r_bset is not None and "In-App Chromium" in str(r_bset)
        assert mgr.last_window_request["url"].endswith("/#workflows")

        # 6. Agent LocalTools `open_url` tool (strictly HTTPS + no embedded credentials + In-App Chromium)
        tools = LocalTools(manager=None)
        cancel = threading.Event()
        opened = tools.execute("open_url", {"url": "https://medium.com/tag/quantum-computing"}, cancel)
        assert opened["opened"] == "https://medium.com/tag/quantum-computing"
        assert opened["in_app_browser"] is True
        assert mgr.last_window_request["url"] == "https://medium.com/tag/quantum-computing"
        with pytest.raises(ValueError):
            tools.execute("open_url", {"url": "http://insecure.example.com"}, cancel)
        with pytest.raises(ValueError):
            tools.execute("open_url", {"url": "https://user:secret@example.com"}, cancel)

        # 7. Meetings web join URL (Google Meet -> In-App Chromium)
        cmgr = MeetingConnectorManager(cfg_mgr.config.get_storage_path() / "meetings")
        connectors = cmgr.list_connectors()["connectors"]
        gmeet = next(c for c in connectors if c["id"] == "google_meet")
        assert "In-App Chromium" in gmeet["status_label"] or gmeet["installed"]
        joined = cmgr.open_target("google_meet", "https://meet.google.com/abc-defg-hij")
        assert joined["launched"] is True
        assert joined["in_app_browser"] is True
        assert joined["tab_id"] == "meeting-google_meet"
        assert mgr.last_window_request["url"] == "https://meet.google.com/abc-defg-hij"

        visits = BrowserHistoryStore(cfg_mgr.config.get_storage_path() / "browser").recent_visits(20)
        visited_urls = [v["url"] for v in visits]
        assert "https://meet.google.com/abc-defg-hij" in visited_urls
        assert "https://medium.com/tag/quantum-computing" in visited_urls
    finally:
        mgr.shutdown()
        ChromiumBrowserManager._instance = None


def test_in_app_chromium_settings_console_api_and_history_clear(tmp_path):
    """Verify `/api/browser/settings` updates In-App Chromium settings live and clears visit history."""
    from dock_twoo.browser import BrowserHistoryStore

    cfg_mgr = ConfigManager(tmp_path / "config.json")
    cfg_mgr.update({"storage_path": str(tmp_path / "data")})
    hist = BrowserHistoryStore(cfg_mgr.config.get_storage_path() / "browser")
    hist.record_visit(url="https://arxiv.org/abs/2501.00001", title="Quantum Paper", tab_id="agent", actor="agent")
    assert len(hist.recent_visits(10)) == 1

    handler_cls = type("BoundHandler", (ConsoleRequestHandler,), {"config_manager": cfg_mgr})
    httpd = ConsoleHTTPServer(("127.0.0.1", 0), handler_cls)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{port}"
    headers = {"Content-Type": "application/json", "X-Brain-Request": "local"}

    try:
        req = urllib.request.Request(
            f"{base}/api/browser/settings",
            data=json.dumps({
                "auto_save_logins": False,
                "block_ads_and_trackers": False,
                "home_url": "duckduckgo.com",
                "clear_history": True,
            }).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        assert payload["success"] is True
        assert payload["cleared_visits"] == 1
        b_state = payload["browser"]
        assert b_state["auto_save_logins"] is False
        assert b_state["block_ads_and_trackers"] is False
        assert b_state["home_url"] == "https://duckduckgo.com"
        assert b_state["recent_visits"] == []

        # Verify persisted into ConfigManager
        saved_bcfg = cfg_mgr.config.app_settings["browser"]
        assert saved_bcfg["auto_save_logins"] is False
        assert saved_bcfg["block_ads_and_trackers"] is False
        assert saved_bcfg["home_url"] == "https://duckduckgo.com"
    finally:
        httpd.shutdown()
        httpd.server_close()



