"""Active-Window System Tracer for Dock T(w)oo.

Strictly traces foreground, visible, non-minimized active application windows
(excluding background processes, hidden applications, minimized windows, and
locked/AFK idle periods), computes engagement intensity & focus sessions, and
generates rich usage reports.
"""

from __future__ import annotations

from collections import defaultdict
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime
from html import escape
import os
from pathlib import Path
import platform
import re
import sqlite3
import subprocess
import threading
import time
from typing import Any, Callable, Dict, List, Optional

from dock_twoo.summary import format_duration_human, resolve_summary_period


@dataclass
class ActiveWindowSample:
    timestamp: float
    is_active: bool
    is_idle: bool = False
    idle_seconds: float = 0.0
    app_name: str = ''
    bundle_id: str = ''
    window_title: str = ''
    document: str = ''
    pid: int = 0
    is_minimized: bool = False
    is_background: bool = False


CATEGORY_RULES: List[tuple[str, re.Pattern]] = [
    (
        'Development',
        re.compile(
            r'\b(code|cursor|pycharm|intellij|webstorm|goland|clion|xcode|terminal|iterm|warp|'
            r'alacritty|kitty|wezterm|sublime|vim|neovim|emacs|docker|postman|insomnia|tableplus|'
            r'dbeaver|github|gitlab|zed|android studio|rider)\b',
            re.I,
        ),
    ),
    (
        'Meetings & Communication',
        re.compile(
            r'\b(teams|slack|zoom|webex|meet|discord|telegram|whatsapp|signal|messages|facetime|'
            r'skype|mail|outlook|thunderbird|spark|front)\b',
            re.I,
        ),
    ),
    (
        'Browsers & Research',
        re.compile(
            r'\b(chrome|safari|firefox|arc|brave|edge|opera|vivaldi|zen|orion|chromium)\b',
            re.I,
        ),
    ),
    (
        'Docs & Productivity',
        re.compile(
            r'\b(notion|obsidian|notes|word|excel|powerpoint|pages|numbers|keynote|preview|'
            r'acrobat|linear|jira|asana|todoist|things|bear|craft|evernote|libreoffice)\b',
            re.I,
        ),
    ),
    (
        'Design & Media',
        re.compile(
            r'\b(figma|blender|photoshop|illustrator|indesign|premiere|after effects|davinci|'
            r'sketch|canva|quicktime|vlc|spotify|music|audacity|obs)\b',
            re.I,
        ),
    ),
]


def categorize_app(app_name: str, bundle_id: str = '', window_title: str = '') -> str:
    """Classify an active application window into a meaningful productivity category."""
    combined = f'{app_name} {bundle_id}'
    # Detect web meeting tabs inside browsers specifically as Meetings & Communication
    if re.search(r'(?:google\s+meet|meet\s*-\s*[a-z]{3}-[a-z]{4}-[a-z]{3}|zoom\s+meeting|microsoft\s+teams|slack\s+huddle)', window_title, re.I):
        return 'Meetings & Communication'
    for category, pattern in CATEGORY_RULES:
        if pattern.search(combined):
            return category
    return 'System & Utilities'


def _probe_macos(own_pid: int) -> ActiveWindowSample:
    now = time.time()
    try:
        import Quartz
        import ApplicationServices as AX
        from Cocoa import NSWorkspace

        session = Quartz.CGSessionCopyCurrentDictionary() or {}
        if session.get('CGSSessionScreenIsLocked') or not session.get('kCGSessionOnConsoleKey', True):
            return ActiveWindowSample(timestamp=now, is_active=False, is_idle=True, idle_seconds=9999.0)

        idle_sec = float(
            Quartz.CGEventSourceSecondsSinceLastEventType(
                Quartz.kCGEventSourceStateCombinedSessionState,
                Quartz.kCGAnyInputEventType,
            )
        )

        # Resolve frontmost application safely from any thread
        pid = 0
        app_name = ''
        bundle_id = ''
        sys_wide = AX.AXUIElementCreateSystemWide()
        err, focused_app = AX.AXUIElementCopyAttributeValue(sys_wide, 'AXFocusedApplication', None)
        if err == 0 and focused_app is not None:
            pid_err, ax_pid = AX.AXUIElementGetPid(focused_app, None)
            if pid_err == 0 and ax_pid:
                pid = int(ax_pid)

        front = NSWorkspace.sharedWorkspace().frontmostApplication()
        if front is not None:
            front_pid = int(front.processIdentifier())
            if not pid or pid == front_pid:
                pid = front_pid
                app_name = str(front.localizedName() or '')
                bundle_id = str(front.bundleIdentifier() or '')
            else:
                from Cocoa import NSRunningApplication
                running = NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
                if running is not None:
                    app_name = str(running.localizedName() or '')
                    bundle_id = str(running.bundleIdentifier() or '')

        if not pid or pid == own_pid:
            return ActiveWindowSample(timestamp=now, is_active=False, idle_seconds=idle_sec, pid=pid)

        # STRICT ACTIVE-WINDOW CHECK:
        # Must own at least one on-screen, visible layer-0 window (excludes minimized & hidden apps!)
        windows = Quartz.CGWindowListCopyWindowInfo(
            Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements,
            0,
        ) or []
        app_windows = [
            w for w in windows
            if int(w.get('kCGWindowOwnerPID', -1)) == pid
            and int(w.get('kCGWindowLayer', -1)) == 0
            and float(w.get('kCGWindowAlpha', 1.0)) > 0.01
            and int(w.get('kCGWindowBounds', {}).get('Width', 0)) >= 80
            and int(w.get('kCGWindowBounds', {}).get('Height', 0)) >= 60
        ]
        if not app_windows:
            return ActiveWindowSample(
                timestamp=now,
                is_active=False,
                idle_seconds=idle_sec,
                app_name=app_name,
                bundle_id=bundle_id,
                pid=pid,
                is_minimized=True,
            )

        top_win = app_windows[0]
        if not app_name:
            app_name = str(top_win.get('kCGWindowOwnerName') or '')
        win_title = str(top_win.get('kCGWindowName') or '')
        doc = ''

        # Query Accessibility focused window for exact title, document, and minimized state
        try:
            ax_app = AX.AXUIElementCreateApplication(pid)
            AX.AXUIElementSetMessagingTimeout(ax_app, 0.2)
            w_err, ax_win = AX.AXUIElementCopyAttributeValue(ax_app, 'AXFocusedWindow', None)
            if w_err == 0 and ax_win is not None:
                m_err, minimized = AX.AXUIElementCopyAttributeValue(ax_win, 'AXMinimized', None)
                if m_err == 0 and bool(minimized):
                    return ActiveWindowSample(
                        timestamp=now,
                        is_active=False,
                        idle_seconds=idle_sec,
                        app_name=app_name,
                        bundle_id=bundle_id,
                        pid=pid,
                        is_minimized=True,
                    )
                t_err, ax_title = AX.AXUIElementCopyAttributeValue(ax_win, 'AXTitle', None)
                if t_err == 0 and ax_title:
                    win_title = str(ax_title)
                d_err, ax_doc = AX.AXUIElementCopyAttributeValue(ax_win, 'AXDocument', None)
                if d_err == 0 and ax_doc:
                    doc = str(ax_doc)
        except Exception:
            pass

        return ActiveWindowSample(
            timestamp=now,
            is_active=True,
            is_idle=False,
            idle_seconds=max(0.0, idle_sec),
            app_name=app_name or 'Unknown App',
            bundle_id=bundle_id,
            window_title=win_title or app_name or 'Active Window',
            document=doc,
            pid=pid,
        )
    except Exception:
        return ActiveWindowSample(timestamp=now, is_active=False)


def _probe_windows(own_pid: int) -> ActiveWindowSample:
    now = time.time()
    try:
        import ctypes
        from ctypes import wintypes
        import psutil

        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32

        # Check workstation lock
        hdesk = user32.OpenInputDesktop(0, False, 0x0100)
        if not hdesk:
            return ActiveWindowSample(timestamp=now, is_active=False, is_idle=True, idle_seconds=9999.0)
        user32.CloseDesktop(hdesk)

        class LASTINPUTINFO(ctypes.Structure):
            _fields_ = [('cbSize', wintypes.UINT), ('dwTime', wintypes.DWORD)]

        lii = LASTINPUTINFO()
        lii.cbSize = ctypes.sizeof(LASTINPUTINFO)
        idle_sec = 0.0
        if user32.GetLastInputInfo(ctypes.byref(lii)):
            ticks = kernel32.GetTickCount64()
            idle_sec = max(0.0, ((ticks & 0xFFFFFFFF) - lii.dwTime) / 1000.0)

        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return ActiveWindowSample(timestamp=now, is_active=False, idle_seconds=idle_sec)

        # Strictly exclude hidden or minimized (IsIconic) windows
        if not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
            return ActiveWindowSample(timestamp=now, is_active=False, idle_seconds=idle_sec, is_minimized=True)

        try:
            dwmapi = ctypes.windll.dwmapi
            cloaked = ctypes.c_int(0)
            if dwmapi.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(cloaked), ctypes.sizeof(cloaked)) == 0 and cloaked.value != 0:
                return ActiveWindowSample(timestamp=now, is_active=False, idle_seconds=idle_sec, is_background=True)
        except Exception:
            pass

        pid_val = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid_val))
        pid = int(pid_val.value)
        if not pid or pid == own_pid:
            return ActiveWindowSample(timestamp=now, is_active=False, idle_seconds=idle_sec, pid=pid)

        length = user32.GetWindowTextLengthW(hwnd)
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        win_title = buf.value.strip()

        proc = psutil.Process(pid)
        exe_name = proc.name()
        clean_app = re.sub(r'\.exe$', '', exe_name, flags=re.I)

        return ActiveWindowSample(
            timestamp=now,
            is_active=True,
            idle_seconds=idle_sec,
            app_name=clean_app or 'Application',
            bundle_id=exe_name,
            window_title=win_title or clean_app,
            pid=pid,
        )
    except Exception:
        return ActiveWindowSample(timestamp=now, is_active=False)


def _probe_linux(own_pid: int) -> ActiveWindowSample:
    now = time.time()
    try:
        import psutil
        idle_sec = 0.0
        try:
            out = subprocess.check_output(['xprintidle'], timeout=0.6, stderr=subprocess.DEVNULL).decode().strip()
            if out.isdigit():
                idle_sec = int(out) / 1000.0
        except Exception:
            pass

        root_out = subprocess.check_output(
            ['xprop', '-root', '_NET_ACTIVE_WINDOW'],
            timeout=0.8,
            stderr=subprocess.DEVNULL,
        ).decode(errors='replace')
        match = re.search(r'0x[0-9a-fA-F]+', root_out)
        if not match or match.group(0) == '0x0':
            return ActiveWindowSample(timestamp=now, is_active=False, idle_seconds=idle_sec)

        win_id = match.group(0)
        win_props = subprocess.check_output(
            ['xprop', '-id', win_id, '_NET_WM_PID', '_NET_WM_NAME', 'WM_NAME', '_NET_WM_STATE', 'WM_CLASS'],
            timeout=0.8,
            stderr=subprocess.DEVNULL,
        ).decode(errors='replace')

        if '_NET_WM_STATE_HIDDEN' in win_props:
            return ActiveWindowSample(timestamp=now, is_active=False, idle_seconds=idle_sec, is_minimized=True)

        pid_match = re.search(r'_NET_WM_PID\(CARDINAL\)\s*=\s*(\d+)', win_props)
        pid = int(pid_match.group(1)) if pid_match else 0
        if pid == own_pid:
            return ActiveWindowSample(timestamp=now, is_active=False, idle_seconds=idle_sec, pid=pid)

        title_match = re.search(r'(?:_NET_WM_NAME|WM_NAME)\([^)]+\)\s*=\s*"(.*)"', win_props)
        win_title = title_match.group(1) if title_match else ''
        cls_match = re.search(r'WM_CLASS\([^)]+\)\s*=\s*"[^"]*",\s*"([^"]+)"', win_props)
        app_name = cls_match.group(1) if cls_match else ''
        exe_name = ''
        if pid:
            try:
                proc = psutil.Process(pid)
                exe_name = proc.name()
                if not app_name:
                    app_name = exe_name
            except Exception:
                pass

        if not app_name and not win_title:
            return ActiveWindowSample(timestamp=now, is_active=False, idle_seconds=idle_sec)

        return ActiveWindowSample(
            timestamp=now,
            is_active=True,
            idle_seconds=idle_sec,
            app_name=app_name or 'Application',
            bundle_id=exe_name,
            window_title=win_title or app_name,
            pid=pid,
        )
    except Exception:
        return ActiveWindowSample(timestamp=now, is_active=False)


def probe_active_window(*, own_pid: Optional[int] = None) -> ActiveWindowSample:
    """Inspect ONLY the current foreground, visible, non-minimized active window."""
    pid = os.getpid() if own_pid is None else own_pid
    sys_name = platform.system().lower()
    if sys_name == 'darwin':
        return _probe_macos(pid)
    if sys_name == 'windows':
        return _probe_windows(pid)
    if sys_name == 'linux':
        return _probe_linux(pid)
    return ActiveWindowSample(timestamp=time.time(), is_active=False)


class TracerStore:
    """SQLite store recording active foreground window focus spans and daily metrics."""

    def __init__(self, root: Optional[Path] = None):
        if root is None:
            from dock_twoo.config import ConfigManager
            root = ConfigManager().config.get_storage_path() / 'tracer'
        self.root = Path(root).expanduser().resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = self.root / 'tracer.sqlite3'
        self._lock = threading.RLock()
        with self._connect() as db:
            db.executescript(
                '''
                CREATE TABLE IF NOT EXISTS focus_spans (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    day TEXT NOT NULL,
                    app_name TEXT NOT NULL,
                    bundle_id TEXT NOT NULL,
                    window_title TEXT NOT NULL,
                    document TEXT NOT NULL DEFAULT '',
                    category TEXT NOT NULL,
                    start_ts REAL NOT NULL,
                    end_ts REAL NOT NULL,
                    duration_sec REAL NOT NULL,
                    samples INTEGER NOT NULL DEFAULT 1,
                    engaged_samples INTEGER NOT NULL DEFAULT 1
                );
                CREATE INDEX IF NOT EXISTS focus_spans_day ON focus_spans(day);
                CREATE INDEX IF NOT EXISTS focus_spans_app ON focus_spans(day, app_name);
                CREATE TABLE IF NOT EXISTS daily_metrics (
                    day TEXT PRIMARY KEY,
                    idle_seconds REAL NOT NULL DEFAULT 0,
                    context_switches INTEGER NOT NULL DEFAULT 0
                );
                '''
            )

    @contextmanager
    def _connect(self):
        with self._lock:
            db = sqlite3.connect(self.path, timeout=5)
            db.row_factory = sqlite3.Row
            try:
                with db:
                    yield db
            finally:
                db.close()

    def record_sample(
        self,
        sample: ActiveWindowSample,
        interval_sec: float = 2.0,
        *,
        idle_threshold_sec: float = 180.0,
    ) -> Optional[Dict[str, Any]]:
        """Persist an active-window sample; strictly rejects minimized, background, and AFK windows."""
        interval = max(0.1, min(30.0, float(interval_sec)))
        tz = datetime.now().astimezone().tzinfo
        sample_day = datetime.fromtimestamp(sample.timestamp, tz).date().isoformat()

        # Background or minimized windows are NEVER recorded as active usage
        if sample.is_minimized or sample.is_background:
            return None

        # Idle / AFK or locked state counts toward idle_seconds, not active app usage
        if sample.is_idle or sample.idle_seconds >= idle_threshold_sec:
            with self._connect() as db:
                db.execute(
                    'INSERT INTO daily_metrics (day, idle_seconds, context_switches) VALUES (?, ?, 0) '
                    'ON CONFLICT(day) DO UPDATE SET idle_seconds = idle_seconds + ?',
                    (sample_day, interval, interval),
                )
            return {'state': 'idle', 'day': sample_day, 'added_idle_sec': interval}

        if not sample.is_active or not sample.app_name.strip():
            return None

        app_name = sample.app_name.strip()[:160]
        bundle_id = (sample.bundle_id or '').strip()[:200]
        window_title = (sample.window_title or app_name).strip()[:300]
        document = (sample.document or '').strip()[:400]
        category = categorize_app(app_name, bundle_id, window_title)
        # User is actively engaged with keyboard/mouse if last input was < 25s ago
        engaged = 1 if sample.idle_seconds < 25.0 else 0

        with self._connect() as db:
            last = db.execute(
                'SELECT * FROM focus_spans WHERE day = ? ORDER BY id DESC LIMIT 1',
                (sample_day,),
            ).fetchone()
            merge_gap = max(12.0, interval * 4.0)
            if (
                last is not None
                and last['app_name'] == app_name
                and last['window_title'] == window_title
                and 0 <= (sample.timestamp - float(last['end_ts'])) <= merge_gap
            ):
                new_end = max(float(last['end_ts']), sample.timestamp)
                new_dur = float(last['duration_sec']) + interval
                db.execute(
                    'UPDATE focus_spans SET end_ts=?, duration_sec=?, samples=samples+1, '
                    'engaged_samples=engaged_samples+? WHERE id=?',
                    (new_end, new_dur, engaged, last['id']),
                )
                return {
                    'state': 'active',
                    'merged': True,
                    'span_id': last['id'],
                    'app_name': app_name,
                    'window_title': window_title,
                    'category': category,
                }

            switched_app = 1 if (last is not None and last['app_name'] != app_name) else 0
            if switched_app:
                db.execute(
                    'INSERT INTO daily_metrics (day, idle_seconds, context_switches) VALUES (?, 0, 1) '
                    'ON CONFLICT(day) DO UPDATE SET context_switches = context_switches + 1',
                    (sample_day,),
                )
            cur = db.execute(
                'INSERT INTO focus_spans '
                '(day, app_name, bundle_id, window_title, document, category, start_ts, end_ts, duration_sec, samples, engaged_samples) '
                'VALUES (?,?,?,?,?,?,?,?,?,1,?)',
                (
                    sample_day,
                    app_name,
                    bundle_id,
                    window_title,
                    document,
                    category,
                    sample.timestamp - interval,
                    sample.timestamp,
                    interval,
                    engaged,
                ),
            )
            return {
                'state': 'active',
                'merged': False,
                'span_id': cur.lastrowid,
                'app_name': app_name,
                'window_title': window_title,
                'category': category,
            }

    def clear(self, day: Optional[str] = None) -> Dict[str, Any]:
        with self._connect() as db:
            if day:
                d = date.fromisoformat(day).isoformat()
                db.execute('DELETE FROM focus_spans WHERE day = ?', (d,))
                db.execute('DELETE FROM daily_metrics WHERE day = ?', (d,))
                return {'cleared': d}
            db.execute('DELETE FROM focus_spans')
            db.execute('DELETE FROM daily_metrics')
            return {'cleared': 'all'}

    def report(
        self,
        period: str = 'today',
        *,
        start: Optional[str] = None,
        end: Optional[str] = None,
        reference: Optional[date] = None,
    ) -> Dict[str, Any]:
        start_iso, end_iso, label = resolve_summary_period(period, start=start, end=end, reference=reference)
        with self._connect() as db:
            spans = [
                dict(r)
                for r in db.execute(
                    'SELECT * FROM focus_spans WHERE day >= ? AND day <= ? ORDER BY start_ts ASC',
                    (start_iso, end_iso),
                ).fetchall()
            ]
            metrics_rows = [
                dict(r)
                for r in db.execute(
                    'SELECT * FROM daily_metrics WHERE day >= ? AND day <= ?',
                    (start_iso, end_iso),
                ).fetchall()
            ]

        total_idle = sum(float(r['idle_seconds']) for r in metrics_rows)
        context_switches = sum(int(r['context_switches']) for r in metrics_rows)
        total_active = sum(float(s['duration_sec']) for s in spans)

        # Group contiguous app sessions (ignoring minor title changes inside the same app)
        app_stats: Dict[str, Dict[str, Any]] = {}
        category_totals: Dict[str, float] = defaultdict(float)
        daily_totals: Dict[str, float] = defaultdict(float)

        deep_focus_sessions = 0
        current_streak_app = None
        current_streak_sec = 0.0

        for s in spans:
            app = s['app_name']
            dur = float(s['duration_sec'])
            cat = s['category']
            category_totals[cat] += dur
            daily_totals[s['day']] += dur

            if app == current_streak_app:
                current_streak_sec += dur
            else:
                if current_streak_sec >= 900.0:  # >= 15 min continuous foreground focus
                    deep_focus_sessions += 1
                current_streak_app = app
                current_streak_sec = dur

            entry = app_stats.setdefault(
                app,
                {
                    'app_name': app,
                    'bundle_id': s['bundle_id'],
                    'category': cat,
                    'active_seconds': 0.0,
                    'samples': 0,
                    'engaged_samples': 0,
                    'sessions': 0,
                    'longest_span_seconds': 0.0,
                    'windows': defaultdict(float),
                },
            )
            entry['active_seconds'] += dur
            entry['samples'] += max(1, int(s['samples']))
            entry['engaged_samples'] += int(s['engaged_samples'])
            entry['sessions'] += 1
            entry['longest_span_seconds'] = max(entry['longest_span_seconds'], dur)
            entry['windows'][s['window_title']] += dur

        if current_streak_sec >= 900.0:
            deep_focus_sessions += 1

        apps_list: List[Dict[str, Any]] = []
        total_samples = 0
        total_engaged = 0
        for app, entry in app_stats.items():
            sec = entry['active_seconds']
            share = round((sec / total_active) * 100.0, 1) if total_active > 0 else 0.0
            input_ratio = entry['engaged_samples'] / max(1, entry['samples'])
            # Combine active input cadence (75% weight) + sustained focus depth (25% weight)
            sustained_bonus = min(1.0, entry['longest_span_seconds'] / 600.0)
            eng_score = min(100, max(5, round((input_ratio * 75.0) + (sustained_bonus * 25.0))))
            eng_label = 'High' if eng_score >= 75 else ('Moderate' if eng_score >= 45 else 'Passive')
            total_samples += entry['samples']
            total_engaged += entry['engaged_samples']
            top_windows = [
                {
                    'title': title,
                    'active_seconds': round(w_sec, 1),
                    'active_human': format_duration_human(w_sec),
                }
                for title, w_sec in sorted(entry['windows'].items(), key=lambda kv: kv[1], reverse=True)[:5]
            ]
            apps_list.append({
                'app_name': app,
                'bundle_id': entry['bundle_id'],
                'category': entry['category'],
                'active_seconds': round(sec, 1),
                'active_human': format_duration_human(sec),
                'share_percent': share,
                'engagement_score': eng_score,
                'engagement_label': eng_label,
                'sessions': entry['sessions'],
                'longest_session_human': format_duration_human(entry['longest_span_seconds']),
                'top_windows': top_windows,
            })

        apps_list.sort(key=lambda x: (-x['active_seconds'], x['app_name']))

        categories_list = [
            {
                'category': cat,
                'active_seconds': round(sec, 1),
                'active_human': format_duration_human(sec),
                'share_percent': round((sec / total_active) * 100.0, 1) if total_active > 0 else 0.0,
            }
            for cat, sec in sorted(category_totals.items(), key=lambda kv: kv[1], reverse=True)
        ]

        overall_engagement = round((total_engaged / max(1, total_samples)) * 100) if total_samples else 0
        active_ratio = round((total_active / (total_active + total_idle)) * 100, 1) if (total_active + total_idle) > 0 else 0.0

        spoken = self._build_spoken(label, total_active, apps_list, overall_engagement, deep_focus_sessions)
        markdown = self._build_markdown(label, total_active, total_idle, overall_engagement, context_switches, deep_focus_sessions, apps_list, categories_list)
        html = self._build_html(label, total_active, total_idle, overall_engagement, context_switches, deep_focus_sessions, apps_list, categories_list)

        return {
            'period': period,
            'start': start_iso,
            'end': end_iso,
            'label': label,
            'total_active_seconds': round(total_active, 1),
            'total_active_human': format_duration_human(total_active),
            'total_idle_seconds': round(total_idle, 1),
            'total_idle_human': format_duration_human(total_idle),
            'active_ratio_percent': active_ratio,
            'engagement_score': overall_engagement,
            'context_switches': context_switches,
            'deep_focus_sessions': deep_focus_sessions,
            'app_count': len(apps_list),
            'apps': apps_list,
            'categories': categories_list,
            'daily_breakdown': [
                {'day': d, 'active_seconds': round(sec, 1), 'active_human': format_duration_human(sec)}
                for d, sec in sorted(daily_totals.items(), reverse=True)
            ],
            'spoken_summary': spoken,
            'markdown_report': markdown,
            'html_report': html,
        }

    @staticmethod
    def _build_spoken(label: str, total_active: float, apps: List[Dict[str, Any]], engagement: int, deep_sessions: int) -> str:
        clean_label = label.split(' (')[0]
        if total_active <= 0 or not apps:
            return f'No active foreground window usage has been recorded for {clean_label} yet.'
        top_parts = [f"{a['app_name']} at {a['active_human']} ({a['share_percent']}%)" for a in apps[:3]]
        deep_phrase = f' with {deep_sessions} deep focus {"session" if deep_sessions == 1 else "sessions"}' if deep_sessions else ''
        return (
            f"For {clean_label}, your active foreground window time is {format_duration_human(total_active)} "
            f"across {len(apps)} {'application' if len(apps) == 1 else 'applications'} at {engagement}% active engagement{deep_phrase}. "
            f"Top active apps: {', '.join(top_parts)}."
        )

    @staticmethod
    def _build_markdown(label, total_active, total_idle, engagement, switches, deep_sessions, apps, categories) -> str:
        lines = [
            f'# System Tracer — Active Window Report ({label})',
            '',
            '_Strictly measures active foreground, visible, non-minimized windows only. Background and minimized apps are excluded._',
            '',
            f'- **Active Window Focus Time:** {format_duration_human(total_active)}',
            f'- **Idle / AFK Time Excluded:** {format_duration_human(total_idle)}',
            f'- **Active Engagement Score:** {engagement}%',
            f'- **App Context Switches:** {switches}',
            f'- **Deep Focus Sessions (>=15m):** {deep_sessions}',
            '',
        ]
        if categories:
            lines.append('## Focus by Category')
            for c in categories:
                lines.append(f"- **{c['category']}**: {c['active_human']} ({c['share_percent']}%)")
            lines.append('')
        if apps:
            lines.append('## Active Applications Breakdown')
            for idx, a in enumerate(apps, 1):
                lines.append(
                    f"### {idx}. {a['app_name']} — {a['active_human']} ({a['share_percent']}%) · "
                    f"{a['engagement_label']} Activity ({a['engagement_score']}%)"
                )
                lines.append(f"- Category: {a['category']} · Focus spans: {a['sessions']} · Longest span: {a['longest_session_human']}")
                for w in a['top_windows'][:3]:
                    lines.append(f"  - `{w['title']}` ({w['active_human']})")
                lines.append('')
        return '\n'.join(lines).strip() + '\n'

    @staticmethod
    def _build_html(label, total_active, total_idle, engagement, switches, deep_sessions, apps, categories) -> str:
        parts = [
            f'<h3>{escape(label)}</h3>',
            '<p><i>Active foreground windows only — minimized, hidden, background, and AFK windows are excluded.</i></p>',
            f'<p><b>Active Focus:</b> {escape(format_duration_human(total_active))} &nbsp;·&nbsp; '
            f'<b>Engagement:</b> {engagement}% &nbsp;·&nbsp; '
            f'<b>Switches:</b> {switches} &nbsp;·&nbsp; '
            f'<b>Deep Focus:</b> {deep_sessions}</p>',
        ]
        if not apps:
            parts.append('<p>No active window traces recorded for this period yet.</p>')
            return ''.join(parts)
        if categories:
            parts.append('<h4>Categories</h4><ul>')
            for c in categories:
                parts.append(f"<li><b>{escape(c['category'])}</b>: {escape(c['active_human'])} ({c['share_percent']}%)</li>")
            parts.append('</ul>')
        parts.append('<h4>Applications &amp; Active Windows</h4><ul>')
        for a in apps:
            parts.append(
                f"<li><b>{escape(a['app_name'])}</b> — {escape(a['active_human'])} "
                f"({a['share_percent']}%) · {escape(a['engagement_label'])} ({a['engagement_score']}%)"
            )
            if a['top_windows']:
                win_items = '; '.join(f"{escape(w['title'][:65])} ({escape(w['active_human'])})" for w in a['top_windows'][:3])
                parts.append(f'<br><span>Top windows: {win_items}</span>')
            parts.append('</li>')
        parts.append('</ul>')
        return ''.join(parts)


class SystemTracer:
    """Background active-window tracer service with user toggle & configurable idle cutoff."""

    _instance: Optional[SystemTracer] = None
    _instance_lock = threading.Lock()

    def __init__(
        self,
        storage_root: Optional[Path] = None,
        *,
        probe_fn: Callable[[], ActiveWindowSample] = probe_active_window,
        poll_interval_sec: float = 2.0,
        tracking_enabled: bool = True,
        idle_threshold_sec: float = 180.0,
        auto_start: bool = False,
    ):
        self.store = TracerStore(Path(storage_root) / 'tracer' if storage_root else None)
        self.probe_fn = probe_fn
        self.poll_interval_sec = max(0.5, float(poll_interval_sec))
        self.tracking_enabled = bool(tracking_enabled)
        self.idle_threshold_sec = max(30.0, float(idle_threshold_sec))
        self.current_sample: Optional[ActiveWindowSample] = None
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._state_lock = threading.Lock()
        self._last_tick_ts: Optional[float] = None
        if auto_start and self.tracking_enabled and 'PYTEST_CURRENT_TEST' not in os.environ:
            self.start()

    @classmethod
    def get_instance(cls, config_manager=None) -> SystemTracer:
        with cls._instance_lock:
            if cls._instance is None:
                root = None
                enabled = True
                idle_cutoff = 180.0
                if config_manager is not None:
                    cfg = config_manager.config
                    root = cfg.get_storage_path()
                    t_cfg = cfg.app_settings.get('tracer', {})
                    enabled = bool(t_cfg.get('tracking_enabled', True))
                    idle_cutoff = float(t_cfg.get('idle_threshold_sec', 180))
                cls._instance = cls(
                    storage_root=root,
                    tracking_enabled=enabled,
                    idle_threshold_sec=idle_cutoff,
                    auto_start=('PYTEST_CURRENT_TEST' not in os.environ),
                )
            elif config_manager is not None:
                cls._instance.apply_config(config_manager.config)
            return cls._instance

    def apply_config(self, config) -> None:
        new_tracer_root = config.get_storage_path() / 'tracer'
        if self.store.root != new_tracer_root.resolve():
            self.store = TracerStore(new_tracer_root)
        t_cfg = (config.app_settings or {}).get('tracer', {})
        if 'idle_threshold_sec' in t_cfg:
            self.idle_threshold_sec = max(30.0, float(t_cfg['idle_threshold_sec']))
        if 'tracking_enabled' in t_cfg:
            self.set_tracking(bool(t_cfg['tracking_enabled']))

    def set_tracking(self, enabled: bool) -> Dict[str, Any]:
        self.tracking_enabled = bool(enabled)
        if self.tracking_enabled:
            if 'PYTEST_CURRENT_TEST' not in os.environ:
                self.start()
        else:
            self._last_tick_ts = None
            self.current_sample = None
        return self.status()

    def start(self) -> None:
        with self._state_lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event = threading.Event()
            self._last_tick_ts = time.time()
            self._thread = threading.Thread(
                target=self._run_loop,
                args=(self._stop_event,),
                daemon=True,
                name='dock-system-tracer',
            )
            self._thread.start()

    def stop(self) -> None:
        with self._state_lock:
            self._stop_event.set()
            self._last_tick_ts = None

    def step(self, sample: Optional[ActiveWindowSample] = None, elapsed_sec: Optional[float] = None) -> Optional[Dict[str, Any]]:
        """Execute a single tracing sample (callable deterministically in tests)."""
        if not self.tracking_enabled:
            return None
        observed = sample if sample is not None else self.probe_fn()
        self.current_sample = observed
        now = observed.timestamp
        if elapsed_sec is not None:
            dt = elapsed_sec
        elif self._last_tick_ts is not None:
            dt = min(self.poll_interval_sec * 3.0, max(0.2, now - self._last_tick_ts))
        else:
            dt = self.poll_interval_sec
        self._last_tick_ts = now
        return self.store.record_sample(observed, interval_sec=dt, idle_threshold_sec=self.idle_threshold_sec)

    def _run_loop(self, stop_event: threading.Event) -> None:
        while not stop_event.wait(self.poll_interval_sec):
            if not self.tracking_enabled:
                continue
            try:
                self.step()
            except Exception:
                pass

    def status(self) -> Dict[str, Any]:
        sample = self.current_sample
        current_win = None
        if self.tracking_enabled and sample and sample.is_active and not sample.is_minimized and not sample.is_background:
            current_win = {
                'app_name': sample.app_name,
                'window_title': sample.window_title,
                'category': categorize_app(sample.app_name, sample.bundle_id, sample.window_title),
                'idle_seconds': round(sample.idle_seconds, 1),
            }
        today_rep = self.store.report('today')
        top_app = today_rep['apps'][0]['app_name'] if today_rep['apps'] else None
        return {
            'tracking_enabled': self.tracking_enabled,
            'idle_threshold_sec': self.idle_threshold_sec,
            'poll_interval_sec': self.poll_interval_sec,
            'current_window': current_win,
            'today_active_seconds': today_rep['total_active_seconds'],
            'today_active_human': today_rep['total_active_human'],
            'today_engagement_score': today_rep['engagement_score'],
            'today_app_count': today_rep['app_count'],
            'today_top_app': top_app,
        }


def get_system_tracer(config_manager=None) -> SystemTracer:
    return SystemTracer.get_instance(config_manager=config_manager)
