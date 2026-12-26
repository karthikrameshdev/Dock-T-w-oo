"""Workflow-driven Advanced Scheduler & Multi-Step Autonomous Pipeline Engine.

Upgrades Dock T(w)oo's basic reminder scheduler into a full workflow automation system
capable of acting on behalf of the user on a civil-time or interval schedule (or on demand):
- Open In-App Chromium & connect to VPN / web apps with automatic Vault sign-in
- Interact with logged-in web platforms (Medium, YouTube, dashboards, portals)
- Run multi-source Chromium Deep Research and synthesize cited reports
- Execute guarded local commands (`run_command`)
- Generate cross-workspace Work Summaries (`generate_summary`)
- Pipe outputs into AI Agent / Local Synthesizer / Enhanced Reading (`agent_synthesize`)
- Create linked Notes & Tasks and record durable execution history
"""

from __future__ import annotations

from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta
import json
from pathlib import Path
import re
import shlex
import sqlite3
import subprocess
import threading
import time
from typing import Any, Dict, List, Optional, Tuple
import uuid
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from dock_twoo.scheduler import REPEATS, ScheduleStore, civil_time, local_zone, next_occurrence


WORKFLOW_REPEATS = {
    **REPEATS,
    "interval": "Every N minutes",
}


WORKFLOW_STEP_CATALOG: List[Dict[str, Any]] = [
    {
        "type": "browser_open",
        "label": "Open Browser / URL (with Vault Auto-Login)",
        "category": "Chromium Browser",
        "description": "Navigate In-App Chromium to a URL (e.g. VPN portal, Medium, YouTube) and automatically sign in using saved Vault credentials if needed.",
        "fields": [
            {"name": "url", "label": "Target URL", "type": "text", "placeholder": "https://vpn.example.com/connect", "required": True},
            {"name": "auto_login_vault", "label": "Auto-fill & login from Vault", "type": "boolean", "default": True},
            {"name": "prompt_login_if_needed", "label": "Open browser for first-time login if missing", "type": "boolean", "default": True},
            {"name": "show_window", "label": "Show In-App Chromium window", "type": "boolean", "default": False},
        ],
    },
    {
        "type": "browser_login_vault",
        "label": "Vault Sign-In Check",
        "category": "Chromium Browser",
        "description": "Ensure the active or specified URL is authenticated in Chromium using encrypted Vault credentials.",
        "fields": [
            {"name": "url", "label": "Login Page URL (optional if already open)", "type": "text", "placeholder": "https://medium.com/m/signin"},
            {"name": "prompt_if_missing", "label": "Prompt user once if not yet in Vault", "type": "boolean", "default": True},
        ],
    },
    {
        "type": "browser_action",
        "label": "Browser Action / Extract Data",
        "category": "Chromium Browser",
        "description": "Click a button (e.g. 'Connect VPN'), fill a field, scroll, or extract rendered page data.",
        "fields": [
            {"name": "action", "label": "Action", "type": "select", "options": ["click", "fill", "submit", "scroll", "extract"], "default": "click"},
            {"name": "target", "label": "Button/Field Label or CSS Selector", "type": "text", "placeholder": "Connect VPN or #connect-btn"},
            {"name": "value", "label": "Input Value (for fill)", "type": "text", "placeholder": ""},
            {"name": "submit", "label": "Submit form after fill", "type": "boolean", "default": False},
        ],
    },
    {
        "type": "deep_research",
        "label": "Deep Research (Google -> Read Sites -> Summary)",
        "category": "Research & AI",
        "description": "Search Google in In-App Chromium, visit top sources, collect article data, and create a cited executive research briefing.",
        "fields": [
            {"name": "topic", "label": "Research Topic", "type": "text", "placeholder": "Quantum computing error correction breakthroughs", "required": True},
            {"name": "max_sources", "label": "Sources to Read (1-8)", "type": "number", "default": 4},
            {"name": "synthesis_mode", "label": "Summary Engine", "type": "select", "options": ["agent", "local", "enhanced_reading"], "default": "agent"},
            {"name": "save_to_notes", "label": "Save Research Report to Notes", "type": "boolean", "default": True},
        ],
    },
    {
        "type": "generate_summary",
        "label": "Generate Work Summary",
        "category": "Self-Process",
        "description": "Aggregate Tasks, Notes, Scheduler, Meetings, Voice logs, and Active-Window System Tracer into a summary.",
        "fields": [
            {"name": "period", "label": "Summary Period", "type": "select", "options": ["today", "yesterday", "last_week", "this_week", "7d", "month"], "default": "yesterday"},
            {"name": "save_to_notes", "label": "Save Summary to Notes", "type": "boolean", "default": True},
            {"name": "speak", "label": "Speak Summary Aloud", "type": "boolean", "default": False},
        ],
    },
    {
        "type": "run_command",
        "label": "Run Command",
        "category": "System",
        "description": "Execute a guarded command (argv without shell injection) in a local working directory and capture stdout.",
        "fields": [
            {"name": "command", "label": "Command (argv)", "type": "text", "placeholder": "pwd", "required": True},
            {"name": "cwd", "label": "Working Directory (optional)", "type": "text", "placeholder": ""},
        ],
    },
    {
        "type": "agent_synthesize",
        "label": "Agent / Enhanced Reading Summary",
        "category": "Research & AI",
        "description": "Send collected browser/command output ({{prev.text}}) to the AI agent or Enhanced Reader to summarize or read aloud.",
        "fields": [
            {"name": "prompt", "label": "Instruction", "type": "text", "placeholder": "Summarize key points from {{prev.title}}:\n{{prev.text}}", "required": True},
            {"name": "delivery", "label": "Delivery", "type": "select", "options": ["note", "enhanced_reading", "speak", "text"], "default": "note"},
            {"name": "note_title", "label": "Note Title (when saving to Notes)", "type": "text", "placeholder": "Workflow Briefing — {{date}}"},
        ],
    },
    {
        "type": "create_note",
        "label": "Save Note",
        "category": "Self-Process",
        "description": "Create a persistent Note using workflow variables ({{prev.text}}, {{prev.url}}, {{date}}).",
        "fields": [
            {"name": "title", "label": "Note Title", "type": "text", "placeholder": "Automated Digest — {{date}}", "required": True},
            {"name": "body", "label": "Note Body", "type": "textarea", "placeholder": "Source: {{prev.url}}\n\n{{prev.text}}", "required": True},
        ],
    },
    {
        "type": "create_task",
        "label": "Create Task",
        "category": "Self-Process",
        "description": "Add an actionable item to Daily Tasks.",
        "fields": [
            {"name": "title", "label": "Task Title", "type": "text", "placeholder": "Review morning research brief", "required": True},
            {"name": "details", "label": "Task Details", "type": "textarea", "placeholder": "{{prev.text}}"},
        ],
    },
]


WORKFLOW_TEMPLATES: List[Dict[str, Any]] = [
    {
        "id": "tpl_morning_vpn",
        "name": "Morning VPN Auto-Connect",
        "description": "Every weekday morning, opens your VPN portal in In-App Chromium, automatically signs in via Vault credentials, and clicks Connect.",
        "trigger_type": "schedule",
        "repeat": "weekdays",
        "default_time": "08:30",
        "steps": [
            {
                "type": "browser_open",
                "name": "Open VPN Portal & Auto-Login via Vault",
                "config": {
                    "url": "https://vpn.example.com",
                    "auto_login_vault": True,
                    "prompt_login_if_needed": True,
                    "show_window": False,
                },
            },
            {
                "type": "browser_action",
                "name": "Click Connect VPN (optional button)",
                "on_error": "continue",
                "config": {
                    "action": "click",
                    "target": "Connect",
                },
            },
        ],
    },
    {
        "id": "tpl_deep_research",
        "name": "Deep Research & Executive Briefing",
        "description": "Uses In-App Chromium to search Google, open top websites, read and collect article data, and synthesize a cited report in Notes.",
        "trigger_type": "manual",
        "repeat": "once",
        "default_time": "09:00",
        "steps": [
            {
                "type": "deep_research",
                "name": "Chromium Multi-Source Deep Research",
                "config": {
                    "topic": "Quantum computer architecture and error correction",
                    "max_sources": 4,
                    "synthesis_mode": "agent",
                    "save_to_notes": True,
                },
            },
        ],
    },
    {
        "id": "tpl_medium_youtube_digest",
        "name": "Logged-In Platform Digest (Medium / YouTube)",
        "description": "Opens Medium or YouTube using your persistent logged-in Chromium session, extracts feed insights, and saves a clean briefing Note.",
        "trigger_type": "schedule",
        "repeat": "daily",
        "default_time": "09:15",
        "steps": [
            {
                "type": "browser_open",
                "name": "Open Logged-In Platform in Chromium",
                "config": {
                    "url": "https://medium.com",
                    "auto_login_vault": True,
                    "prompt_login_if_needed": True,
                    "show_window": False,
                },
            },
            {
                "type": "agent_synthesize",
                "name": "Summarize Platform Feed into Notes",
                "config": {
                    "prompt": "Create a concise reading digest from {{prev.title}} ({{prev.url}}):\n\n{{prev.text}}",
                    "delivery": "note",
                    "note_title": "Platform Digest — {{date}}",
                },
            },
        ],
    },
    {
        "id": "tpl_daily_work_summary",
        "name": "End-of-Day Work & Focus Summary",
        "description": "Generates your full daily summary across Tasks, Notes, Meetings, Voice logs, and Active-Window System Tracer at 6:00 PM.",
        "trigger_type": "schedule",
        "repeat": "weekdays",
        "default_time": "18:00",
        "steps": [
            {
                "type": "generate_summary",
                "name": "Compile Today's Cross-Workspace Summary",
                "config": {
                    "period": "today",
                    "save_to_notes": True,
                    "speak": False,
                },
            },
        ],
    },
]


VALID_STEP_TYPES = {item["type"] for item in WORKFLOW_STEP_CATALOG}

FORBIDDEN_LOCAL_BINARIES = {"sudo", "su", "rm", "del", "rmdir", "mkfs", "dd", "shutdown", "reboot", "diskutil", "format"}


def _interpolate_template(value: Any, context: Dict[str, Any]) -> Any:
    if isinstance(value, list):
        return [_interpolate_template(v, context) for v in value]
    if isinstance(value, dict):
        return {k: _interpolate_template(v, context) for k, v in value.items()}
    if not isinstance(value, str) or "{{" not in value:
        return value

    def _replace(match: re.Match) -> str:
        expr = match.group(1).strip()
        if expr == "date":
            return str(context.get("date", ""))
        if expr == "datetime":
            return str(context.get("datetime", ""))
        if expr == "workflow.name":
            return str(context.get("workflow_name", ""))
        if expr.startswith("prev."):
            key = expr.split(".", 1)[1]
            prev = context.get("prev") or {}
            return str(prev.get(key, ""))
        if expr.startswith("steps."):
            parts = expr.split(".", 2)
            if len(parts) == 3:
                step_map = context.get("steps") or {}
                step_val = step_map.get(parts[1]) or {}
                return str(step_val.get(parts[2], ""))
        return match.group(0)

    return re.sub(r"\{\{\s*([a-zA-Z0-9_.\-]+)\s*\}\}", _replace, value)


def validate_workflow_steps(steps: Any) -> List[Dict[str, Any]]:
    if not isinstance(steps, list) or not (1 <= len(steps) <= 25):
        raise ValueError("A workflow must contain between 1 and 25 steps.")
    normalized: List[Dict[str, Any]] = []
    for idx, raw in enumerate(steps, start=1):
        if not isinstance(raw, dict):
            raise ValueError(f"Step {idx} must be an object.")
        stype = str(raw.get("type") or "").strip()
        if stype not in VALID_STEP_TYPES:
            raise ValueError(f"Unsupported workflow step type at step {idx}: {stype}")
        on_error = str(raw.get("on_error") or "stop").strip().lower()
        if on_error not in ("stop", "continue"):
            on_error = "stop"
        cfg = raw.get("config") if isinstance(raw.get("config"), dict) else {
            k: v for k, v in raw.items() if k not in {"id", "type", "name", "on_error", "config"}
        }
        normalized.append({
            "id": str(raw.get("id") or f"step_{idx}"),
            "type": stype,
            "name": str(raw.get("name") or stype.replace("_", " ").title()).strip()[:160],
            "on_error": on_error,
            "config": dict(cfg),
        })
    return normalized


class WorkflowStore:
    """Durable SQLite store for scheduled & manual multi-step workflows and execution history."""

    def __init__(self, root: Optional[Path] = None, clock=time.time):
        if root is None:
            from dock_twoo.config import ConfigManager

            root = ConfigManager().config.get_storage_path() / "workflows"
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = self.root / "workflows.sqlite3"
        self.clock = clock
        with self.db() as db:
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS workflows (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    trigger_type TEXT NOT NULL DEFAULT 'manual',
                    schedule_when TEXT NOT NULL DEFAULT '',
                    repeat TEXT NOT NULL DEFAULT 'once',
                    interval_minutes INTEGER NOT NULL DEFAULT 60,
                    timezone TEXT NOT NULL DEFAULT 'UTC',
                    next_due REAL,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    character_id TEXT NOT NULL DEFAULT 'default',
                    authored_by TEXT NOT NULL DEFAULT 'user_local',
                    steps_json TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    last_run_at REAL,
                    last_status TEXT NOT NULL DEFAULT ''
                );
                CREATE INDEX IF NOT EXISTS workflows_due_idx ON workflows(enabled, next_due);

                CREATE TABLE IF NOT EXISTS workflow_runs (
                    id TEXT PRIMARY KEY,
                    workflow_id TEXT NOT NULL,
                    workflow_name TEXT NOT NULL,
                    trigger_source TEXT NOT NULL,
                    status TEXT NOT NULL,
                    started_at REAL NOT NULL,
                    finished_at REAL,
                    summary TEXT NOT NULL DEFAULT '',
                    step_results_json TEXT NOT NULL DEFAULT '[]',
                    error TEXT NOT NULL DEFAULT ''
                );
                CREATE INDEX IF NOT EXISTS workflow_runs_wf_idx ON workflow_runs(workflow_id, started_at DESC);
                """
            )

    @contextmanager
    def db(self):
        conn = sqlite3.connect(self.path, timeout=3)
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _compute_next_due(
        self,
        *,
        trigger_type: str,
        schedule_when: str,
        repeat: str,
        interval_minutes: int,
        zone_name: str,
        now: float,
    ) -> Tuple[Optional[float], str]:
        if trigger_type != "schedule":
            return None, schedule_when
        try:
            zone = ZoneInfo(zone_name)
        except ZoneInfoNotFoundError as exc:
            raise ValueError("Choose a valid IANA time zone, such as Asia/Kolkata or UTC.") from exc

        if repeat not in WORKFLOW_REPEATS:
            raise ValueError(f"Choose a supported schedule recurrence: {', '.join(WORKFLOW_REPEATS)}")

        if not schedule_when:
            default_dt = datetime.fromtimestamp(now + 300, zone).replace(second=0, microsecond=0)
            local_iso = default_dt.replace(tzinfo=None).isoformat()
        else:
            parsed = datetime.fromisoformat(schedule_when)
            if parsed.tzinfo:
                parsed = parsed.astimezone(zone).replace(tzinfo=None)
            local_iso = parsed.replace(second=0, microsecond=0).isoformat()

        start_dt = datetime.fromisoformat(local_iso)
        due = civil_time(start_dt, zone).timestamp()

        if repeat == "interval":
            mins = max(1, min(10080, int(interval_minutes or 60)))
            while due <= now:
                due += mins * 60.0
            return due, local_iso

        row_stub = {"repeat": repeat, "timezone": zone_name, "local_start": local_iso}
        if repeat == "weekdays" and start_dt.weekday() > 4:
            due = next_occurrence(row_stub, due - 1)
        if due <= now:
            if repeat == "once":
                raise ValueError("Choose a future date and time for a one-time scheduled workflow.")
            due = next_occurrence(row_stub, now)
        return due, local_iso

    @staticmethod
    def _deserialize(row: sqlite3.Row) -> Dict[str, Any]:
        d = dict(row)
        try:
            d["steps"] = json.loads(d.pop("steps_json", "[]"))
        except Exception:
            d["steps"] = []
        d["enabled"] = bool(d["enabled"])
        return d

    def save(
        self,
        *,
        name: str,
        steps: List[Dict[str, Any]],
        workflow_id: str = "",
        description: str = "",
        trigger_type: str = "manual",
        schedule_when: str = "",
        repeat: str = "once",
        interval_minutes: int = 60,
        timezone: Optional[str] = None,
        enabled: bool = True,
        character_id: str = "default",
        authored_by: str = "user_local",
    ) -> Dict[str, Any]:
        clean_name = str(name or "").strip()
        if not clean_name or len(clean_name) > 200:
            raise ValueError("Enter a workflow name of 1 to 200 characters.")
        trigger_type = str(trigger_type or "manual").strip().lower()
        if trigger_type not in ("manual", "schedule"):
            raise ValueError("trigger_type must be 'manual' or 'schedule'.")
        validated_steps = validate_workflow_steps(steps)
        zone_name = (timezone or "").strip() or local_zone()
        now = self.clock()
        next_due, norm_when = self._compute_next_due(
            trigger_type=trigger_type,
            schedule_when=str(schedule_when or "").strip(),
            repeat=str(repeat or "once").strip(),
            interval_minutes=int(interval_minutes or 60),
            zone_name=zone_name,
            now=now,
        )
        if not enabled:
            # Keep next_due calculated when scheduled, or leave as computed so resuming works cleanly
            pass

        wf_id = str(workflow_id or "").strip() or uuid.uuid4().hex
        authored = "agent" if authored_by == "agent" else "user_local"

        with self.db() as db:
            existing = db.execute("SELECT * FROM workflows WHERE id=?", (wf_id,)).fetchone()
            created_at = existing["created_at"] if existing else now
            # Preserve lesser privilege if previously agent-authored and not explicitly re-saved by user_local
            if existing and authored_by == "agent":
                authored = "agent"
            db.execute(
                """
                INSERT OR REPLACE INTO workflows(
                    id, name, description, trigger_type, schedule_when, repeat, interval_minutes,
                    timezone, next_due, enabled, character_id, authored_by, steps_json,
                    created_at, updated_at, last_run_at, last_status
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    wf_id,
                    clean_name,
                    str(description or "").strip()[:1000],
                    trigger_type,
                    norm_when,
                    str(repeat or "once"),
                    max(1, min(10080, int(interval_minutes or 60))),
                    zone_name,
                    next_due if trigger_type == "schedule" else None,
                    int(bool(enabled)),
                    str(character_id or "default"),
                    authored,
                    json.dumps(validated_steps, ensure_ascii=False),
                    created_at,
                    now,
                    existing["last_run_at"] if existing else None,
                    existing["last_status"] if existing else "",
                ),
            )
            saved_row = db.execute("SELECT * FROM workflows WHERE id=?", (wf_id,)).fetchone()
        return self._deserialize(saved_row)

    def get(self, workflow_id: str) -> Dict[str, Any]:
        with self.db() as db:
            row = db.execute("SELECT * FROM workflows WHERE id=?", (str(workflow_id),)).fetchone()
        if row is None:
            raise ValueError("Workflow not found.")
        return self._deserialize(row)

    def list(self) -> List[Dict[str, Any]]:
        with self.db() as db:
            rows = db.execute(
                "SELECT * FROM workflows ORDER BY enabled DESC, CASE WHEN next_due IS NULL THEN 1 ELSE 0 END, next_due ASC, updated_at DESC"
            ).fetchall()
        return [self._deserialize(r) for r in rows]

    def delete(self, workflow_id: str) -> Dict[str, Any]:
        with self.db() as db:
            cur = db.execute("DELETE FROM workflows WHERE id=?", (str(workflow_id),))
            if not cur.rowcount:
                raise ValueError("Workflow not found.")
        return {"deleted": str(workflow_id)}

    def set_enabled(self, workflow_id: str, enabled: bool) -> Dict[str, Any]:
        now = self.clock()
        with self.db() as db:
            row = db.execute("SELECT * FROM workflows WHERE id=?", (str(workflow_id),)).fetchone()
            if row is None:
                raise ValueError("Workflow not found.")
            wf = self._deserialize(row)
            next_due = wf["next_due"]
            if enabled and wf["trigger_type"] == "schedule" and (next_due is None or next_due <= now):
                if wf["repeat"] == "interval":
                    next_due = now + max(1, int(wf["interval_minutes"])) * 60.0
                elif wf["repeat"] != "once":
                    next_due = next_occurrence(
                        {"repeat": wf["repeat"], "timezone": wf["timezone"], "local_start": wf["schedule_when"]},
                        now,
                    )
            db.execute(
                "UPDATE workflows SET enabled=?, next_due=?, updated_at=? WHERE id=?",
                (int(bool(enabled)), next_due, now, wf["id"]),
            )
            updated = db.execute("SELECT * FROM workflows WHERE id=?", (wf["id"],)).fetchone()
        return self._deserialize(updated)

    def poll_due(self, now: Optional[float] = None) -> List[Dict[str, Any]]:
        """Atomically claim all due scheduled workflows and advance their `next_due`."""
        now = self.clock() if now is None else float(now)
        claimed: List[Dict[str, Any]] = []
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            rows = db.execute(
                "SELECT * FROM workflows WHERE enabled=1 AND trigger_type='schedule' AND next_due IS NOT NULL AND next_due <= ? ORDER BY next_due ASC",
                (now,),
            ).fetchall()
            for row in rows:
                wf = self._deserialize(row)
                due = float(row["next_due"])
                if wf["repeat"] == "once":
                    following = None
                    still_enabled = 0
                elif wf["repeat"] == "interval":
                    step_sec = max(1, int(wf["interval_minutes"])) * 60.0
                    following = due + step_sec
                    while following <= now:
                        following += step_sec
                    still_enabled = 1
                else:
                    following = next_occurrence(
                        {"repeat": wf["repeat"], "timezone": wf["timezone"], "local_start": wf["schedule_when"]},
                        max(due, now),
                    )
                    still_enabled = 1
                db.execute(
                    "UPDATE workflows SET next_due=?, enabled=?, updated_at=? WHERE id=?",
                    (following, still_enabled, now, wf["id"]),
                )
                wf["claimed_due"] = due
                wf["next_due"] = following
                claimed.append(wf)
        return claimed

    def record_run_start(self, workflow: Dict[str, Any], trigger_source: str = "manual") -> str:
        run_id = uuid.uuid4().hex
        now = self.clock()
        with self.db() as db:
            db.execute(
                "INSERT INTO workflow_runs(id, workflow_id, workflow_name, trigger_source, status, started_at) VALUES(?,?,?,?,?,?)",
                (run_id, workflow["id"], workflow["name"], trigger_source, "running", now),
            )
            db.execute(
                "UPDATE workflows SET last_run_at=?, last_status='running' WHERE id=?",
                (now, workflow["id"]),
            )
        return run_id

    def record_run_finish(
        self,
        run_id: str,
        workflow_id: str,
        *,
        status: str,
        summary: str,
        step_results: List[Dict[str, Any]],
        error: str = "",
    ) -> Dict[str, Any]:
        now = self.clock()
        with self.db() as db:
            db.execute(
                "UPDATE workflow_runs SET status=?, finished_at=?, summary=?, step_results_json=?, error=? WHERE id=?",
                (
                    status,
                    now,
                    summary[:2000],
                    json.dumps(step_results, ensure_ascii=False),
                    error[:1000],
                    run_id,
                ),
            )
            db.execute(
                "UPDATE workflows SET last_run_at=?, last_status=? WHERE id=?",
                (now, status, workflow_id),
            )
            row = db.execute("SELECT * FROM workflow_runs WHERE id=?", (run_id,)).fetchone()
        return self._deserialize_run(row)

    @staticmethod
    def _deserialize_run(row: sqlite3.Row) -> Dict[str, Any]:
        d = dict(row)
        try:
            d["step_results"] = json.loads(d.pop("step_results_json", "[]"))
        except Exception:
            d["step_results"] = []
        return d

    def list_runs(self, workflow_id: str = "", limit: int = 25) -> List[Dict[str, Any]]:
        lim = max(1, min(100, int(limit or 25)))
        with self.db() as db:
            if workflow_id:
                rows = db.execute(
                    "SELECT * FROM workflow_runs WHERE workflow_id=? ORDER BY started_at DESC LIMIT ?",
                    (str(workflow_id), lim),
                ).fetchall()
            else:
                rows = db.execute(
                    "SELECT * FROM workflow_runs ORDER BY started_at DESC LIMIT ?",
                    (lim,),
                ).fetchall()
        return [self._deserialize_run(r) for r in rows]


class WorkflowEngine:
    """Executes step-by-step workflows across Chromium, Vault, Deep Research, Commands, and Self-Process stores."""

    def __init__(
        self,
        storage_root: Optional[Path] = None,
        *,
        store: Optional[WorkflowStore] = None,
        browser: Any = None,
        brain_manager: Any = None,
    ):
        if storage_root is None:
            from dock_twoo.config import ConfigManager

            storage_root = ConfigManager().config.get_storage_path()
        self.storage_root = Path(storage_root).expanduser().resolve()
        self.store = store or WorkflowStore(self.storage_root / "workflows")
        self._browser = browser
        self.brain_manager = brain_manager
        self._pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="workflow-engine")

    @property
    def browser(self):
        if self._browser is None:
            from dock_twoo.browser import get_browser_manager

            self._browser = get_browser_manager(self.storage_root)
        return self._browser

    def close(self) -> None:
        self._pool.shutdown(wait=False, cancel_futures=True)

    def _run_guarded_command(
        self,
        cfg: Dict[str, Any],
        *,
        authored_by: str,
        cancel: threading.Event,
    ) -> Dict[str, Any]:
        raw_cmd = cfg.get("argv") if isinstance(cfg.get("argv"), list) else cfg.get("command", "")
        if isinstance(raw_cmd, list):
            argv = [str(x) for x in raw_cmd if str(x)]
        else:
            argv = shlex.split(str(raw_cmd or "").strip())
        if not argv:
            raise ValueError("Supply a command to execute.")

        cwd_raw = str(cfg.get("cwd") or "").strip()
        cwd = Path(cwd_raw).expanduser().resolve() if cwd_raw else Path.cwd()
        if not cwd.is_dir():
            raise ValueError(f"Working directory does not exist: {cwd}")

        from dock_twoo.brain.security.files import FileGuard
        from dock_twoo.brain.agent_tools import LocalTools

        guard = FileGuard()
        tools = LocalTools(manager=self.brain_manager)

        # First try portable FileGuard commands (always allowed for both agent & user_local)
        try:
            res = guard.command(argv, cwd, cancel, tools.execute)
            out_text = json.dumps(res, ensure_ascii=False) if not isinstance(res.get("stdout"), str) else res["stdout"]
            return {"command": argv, "cwd": str(cwd), "mode": "portable_guard", "text": out_text, "result": res}
        except PermissionError:
            if authored_by == "agent":
                raise

        # User-authored local workflow step (never shell=True; blocks destructive binaries)
        prog_name = Path(argv[0]).name.lower()
        if prog_name in FORBIDDEN_LOCAL_BINARIES:
            raise PermissionError(f"Command '{prog_name}' is blocked in automated workflows for safety.")
        proc = subprocess.run(
            argv,
            cwd=str(cwd),
            shell=False,
            capture_output=True,
            text=True,
            timeout=min(60.0, max(2.0, float(cfg.get("timeout_sec") or 20.0))),
        )
        stdout = (proc.stdout or "").strip()[:16000]
        stderr = (proc.stderr or "").strip()[:4000]
        if proc.returncode != 0:
            raise RuntimeError(f"Command exited with code {proc.returncode}: {stderr or stdout}")
        return {
            "command": argv,
            "cwd": str(cwd),
            "returncode": proc.returncode,
            "mode": "local_argv",
            "text": stdout or "(completed with empty stdout)",
            "stderr": stderr,
        }

    def _execute_single_step(
        self,
        step: Dict[str, Any],
        context: Dict[str, Any],
        *,
        workflow: Dict[str, Any],
        tab_id: str,
        cancel: threading.Event,
    ) -> Dict[str, Any]:
        stype = step["type"]
        cfg = _interpolate_template(step.get("config") or {}, context)

        if stype == "browser_open":
            res = self.browser.open_url(
                cfg.get("url", ""),
                tab_id=tab_id,
                auto_login_vault=bool(cfg.get("auto_login_vault", True)),
                prompt_login_if_needed=bool(cfg.get("prompt_login_if_needed", True)),
                show_window=bool(cfg.get("show_window", False)),
                wait_ms=int(cfg.get("wait_ms", 350)),
                actor=f"workflow:{workflow['name']}",
            )
            return {
                "title": res.get("title", ""),
                "url": res.get("url", ""),
                "domain": res.get("domain", ""),
                "authenticated": not res.get("login_required", False),
                "vault_login": res.get("vault_login", {}),
                "login_required": res.get("login_required", False),
                "human_action_required": res.get("human_action_required", False),
                "text": (res.get("text") or "")[:10000],
            }

        if stype == "browser_login_vault":
            res = self.browser.login_with_vault(
                cfg.get("url", ""),
                tab_id=tab_id,
                vault_item_id=str(cfg.get("vault_item_id") or ""),
                prompt_if_missing=bool(cfg.get("prompt_if_missing", True)),
            )
            return {
                **res,
                "text": res.get("text_preview", "") or f"Authenticated={res.get('authenticated')} on {res.get('domain', '')}",
            }

        if stype == "browser_action":
            res = self.browser.act(
                cfg.get("action", "click"),
                tab_id=tab_id,
                target=str(cfg.get("target") or ""),
                value=str(cfg.get("value") or ""),
                submit=bool(cfg.get("submit", False)),
                pixels=int(cfg.get("pixels") or 600),
            )
            if not res.get("ok", False):
                raise RuntimeError(res.get("error") or res.get("reason") or "Browser action failed.")
            return {
                "action": cfg.get("action", "click"),
                "url": res.get("url", ""),
                "title": res.get("title", ""),
                "text": (res.get("text") or "")[:10000],
            }

        if stype == "deep_research":
            from dock_twoo.deep_research import DeepResearchEngine

            engine = DeepResearchEngine(
                self.storage_root,
                browser=self.browser,
                brain_manager=self.brain_manager,
            )
            seed_urls = cfg.get("seed_urls") if isinstance(cfg.get("seed_urls"), list) else None
            res = engine.research(
                cfg.get("topic", ""),
                max_sources=int(cfg.get("max_sources") or 4),
                seed_urls=seed_urls,
                search_url_template=cfg.get("search_url_template"),
                synthesis_mode=str(cfg.get("synthesis_mode") or "agent"),
                save_to_notes=bool(cfg.get("save_to_notes", True)),
                prompt_login_if_needed=bool(cfg.get("prompt_login_if_needed", False)),
                tab_id=tab_id,
                cancel=cancel,
            )
            return {
                "topic": res["topic"],
                "source_count": res["source_count"],
                "sources": res["sources"],
                "title": f"Deep Research: {res['topic']}",
                "url": (res["sources"][0]["url"] if res["sources"] else ""),
                "text": res["markdown"],
                "spoken_summary": res["spoken_summary"],
                "note_id": (res.get("note") or {}).get("id", ""),
            }

        if stype == "generate_summary":
            from dock_twoo.summary import SummaryService

            rep = SummaryService(self.storage_root).generate(
                period=str(cfg.get("period") or "yesterday"),
                query=str(cfg.get("query") or ""),
            )
            note = None
            if cfg.get("save_to_notes", True):
                from dock_twoo.tasks import NotesService

                note = NotesService(self.storage_root / "notes").add(
                    title=f"Work Summary ({rep['label']})",
                    body=rep["markdown"],
                    tags=["summary", "workflow"],
                )
            if cfg.get("speak") and self.brain_manager is not None:
                try:
                    self.brain_manager.speech_start_requested.emit(rep["spoken_summary"])
                except Exception:
                    pass
            return {
                "period": rep["period"],
                "label": rep["label"],
                "title": f"Work Summary ({rep['label']})",
                "text": rep["markdown"],
                "spoken_summary": rep["spoken_summary"],
                "note_id": (note or {}).get("id", ""),
            }

        if stype == "run_command":
            return self._run_guarded_command(cfg, authored_by=workflow.get("authored_by", "user_local"), cancel=cancel)

        if stype == "agent_synthesize":
            prompt_text = str(cfg.get("prompt") or "").strip()
            prev = context.get("prev") or {}
            source_blob = str(prev.get("text") or "")
            from dock_twoo.deep_research import synthesize_local_research

            synth = synthesize_local_research(
                workflow["name"],
                [{"title": prev.get("title") or workflow["name"], "url": prev.get("url", ""), "domain": prev.get("domain", ""), "text": source_blob or prompt_text}],
            )
            body = f"{prompt_text[:400]}\n\n---\n\n{synth['markdown']}" if source_blob else prompt_text
            delivery = str(cfg.get("delivery") or "note")
            note = None
            if delivery == "note":
                from dock_twoo.tasks import NotesService

                ntitle = str(cfg.get("note_title") or f"{workflow['name']} — {context['date']}").strip()
                note = NotesService(self.storage_root / "notes").add(
                    title=ntitle,
                    body=body,
                    tags=["workflow", "briefing"],
                )
            elif delivery in ("speak", "enhanced_reading") and self.brain_manager is not None:
                try:
                    self.brain_manager.speech_start_requested.emit(synth["spoken_summary"])
                except Exception:
                    pass
            return {
                "delivery": delivery,
                "title": (note or {}).get("title", workflow["name"]),
                "text": synth["markdown"],
                "spoken_summary": synth["spoken_summary"],
                "note_id": (note or {}).get("id", ""),
            }

        if stype == "create_note":
            from dock_twoo.tasks import NotesService

            note = NotesService(self.storage_root / "notes").add(
                title=str(cfg.get("title") or workflow["name"]),
                body=str(cfg.get("body") or ""),
                tags=["workflow"],
            )
            return {"note_id": note["id"], "title": note["title"], "text": note["body"][:4000]}

        if stype == "create_task":
            from dock_twoo.tasks import TaskStore

            task = TaskStore(self.storage_root / "tasks").add(
                title=str(cfg.get("title") or workflow["name"]),
                details=str(cfg.get("details") or ""),
                status="todo",
            )
            return {"task_id": task["id"], "title": task["title"], "text": task["title"]}

        raise ValueError(f"Unknown workflow step type: {stype}")

    def run_workflow(
        self,
        workflow_id: str,
        *,
        trigger_source: str = "manual",
        cancel: Optional[threading.Event] = None,
    ) -> Dict[str, Any]:
        """Execute all steps of `workflow_id` sequentially and record durable trace."""
        wf = self.store.get(workflow_id)
        ev_cancel = cancel or threading.Event()
        run_id = self.store.record_run_start(wf, trigger_source=trigger_source)
        tab_id = f"wf-{wf['id'][:10]}"

        now_dt = datetime.now()
        context: Dict[str, Any] = {
            "date": now_dt.strftime("%Y-%m-%d"),
            "datetime": now_dt.strftime("%Y-%m-%d %H:%M"),
            "workflow_name": wf["name"],
            "prev": {},
            "steps": {},
        }

        step_results: List[Dict[str, Any]] = []
        final_status = "completed"
        final_error = ""

        for idx, step in enumerate(wf["steps"], start=1):
            if ev_cancel.is_set():
                final_status = "cancelled"
                final_error = "Workflow execution cancelled."
                break
            t0 = time.time()
            try:
                out = self._execute_single_step(step, context, workflow=wf, tab_id=tab_id, cancel=ev_cancel)
                elapsed_ms = round((time.time() - t0) * 1000, 1)
                entry = {
                    "index": idx,
                    "step_id": step["id"],
                    "name": step["name"],
                    "type": step["type"],
                    "status": "completed",
                    "duration_ms": elapsed_ms,
                    "output": out,
                }
                step_results.append(entry)
                context["prev"] = out
                context["steps"][step["id"]] = out
                context["steps"][str(idx)] = out
            except Exception as exc:
                elapsed_ms = round((time.time() - t0) * 1000, 1)
                step_results.append({
                    "index": idx,
                    "step_id": step["id"],
                    "name": step["name"],
                    "type": step["type"],
                    "status": "failed",
                    "duration_ms": elapsed_ms,
                    "error": str(exc),
                })
                if step.get("on_error") == "continue":
                    continue
                final_status = "failed"
                final_error = f"Step {idx} ({step['name']}): {exc}"
                break

        ok_count = sum(1 for r in step_results if r["status"] == "completed")
        summary = (
            f"Workflow '{wf['name']}' {final_status} ({ok_count}/{len(wf['steps'])} steps succeeded)."
            + (f" Error: {final_error}" if final_error else "")
        )

        # Log scheduled executions into ScheduleStore events so Work Summary includes automated workflows!
        try:
            sched = ScheduleStore(self.storage_root / "scheduler")
            now_ts = time.time()
            with sched.db() as db:
                db.execute(
                    "INSERT OR REPLACE INTO schedule_events(id, reminder_id, title, day, due, fired_at, linked_type, linked_id) "
                    "VALUES(?,?,?,?,?,?,?,?)",
                    (
                        f"wf:{run_id}",
                        wf["id"],
                        f"[Workflow] {wf['name']} ({final_status})",
                        now_dt.strftime("%Y-%m-%d"),
                        wf.get("claimed_due") or now_ts,
                        now_ts,
                        "workflow",
                        wf["id"],
                    ),
                )
        except Exception:
            pass

        if self.brain_manager is not None:
            for ident in ("scheduler", "notes", "tasks", "summary"):
                try:
                    self.brain_manager.app_data_changed.emit(ident)
                except Exception:
                    pass

        return self.store.record_run_finish(
            run_id,
            wf["id"],
            status=final_status,
            summary=summary,
            step_results=step_results,
            error=final_error,
        )

    def submit_workflow(self, workflow_id: str, *, trigger_source: str = "schedule") -> Future:
        return self._pool.submit(self.run_workflow, workflow_id, trigger_source=trigger_source)

    def tick_scheduled(self, now: Optional[float] = None) -> List[Future]:
        """Claim any due scheduled workflows and dispatch them on the background workflow pool."""
        due_workflows = self.store.poll_due(now=now)
        futures: List[Future] = []
        for wf in due_workflows:
            futures.append(self.submit_workflow(wf["id"], trigger_source="schedule"))
        return futures
