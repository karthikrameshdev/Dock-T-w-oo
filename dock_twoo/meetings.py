"""Meeting Management, Local Meeting App Connectors, ICS Sync & Date-Wise Agenda Store.

Connects locally with Microsoft Teams, Slack, Google Meet, Zoom, Cisco Webex, and
custom meeting apps / `.ics` calendars, schedules meetings with automatic Scheduler
reminders, groups meetings date-wise, and bridges transcripts into Notes and Tasks.
"""

from __future__ import annotations

from collections import OrderedDict
from contextlib import contextmanager
from datetime import date, datetime, timedelta
import json
import os
from pathlib import Path
import platform
import re
import shutil
import sqlite3
import subprocess
import time
from typing import Any, Dict, List, Optional, Tuple
import urllib.parse
import urllib.request
import uuid

from dock_twoo.scheduler import REPEATS, ScheduleStore, local_zone


PLATFORMS: Dict[str, Dict[str, Any]] = {
    'google_meet': {
        'id': 'google_meet',
        'name': 'Google Meet',
        'badge': 'Meet',
        'scheme': 'https',
        'instant_url': 'https://meet.google.com/new',
        'home_url': 'https://meet.google.com/',
        'mac_apps': ['Google Meet.app'],
        'win_exes': [],
        'linux_bins': [],
    },
    'teams': {
        'id': 'teams',
        'name': 'Microsoft Teams',
        'badge': 'Teams',
        'scheme': 'msteams',
        'instant_url': 'https://teams.microsoft.com/l/meeting/new',
        'home_url': 'https://teams.microsoft.com/',
        'mac_apps': ['Microsoft Teams.app', 'Microsoft Teams (work or school).app', 'Microsoft Teams classic.app'],
        'win_exes': ['ms-teams.exe', 'Teams.exe'],
        'linux_bins': ['teams-for-linux', 'teams'],
    },
    'slack': {
        'id': 'slack',
        'name': 'Slack',
        'badge': 'Slack',
        'scheme': 'slack',
        'instant_url': 'slack://open',
        'home_url': 'https://app.slack.com/',
        'mac_apps': ['Slack.app'],
        'win_exes': ['slack.exe'],
        'linux_bins': ['slack'],
    },
    'zoom': {
        'id': 'zoom',
        'name': 'Zoom',
        'badge': 'Zoom',
        'scheme': 'zoommtg',
        'instant_url': 'zoommtg://zoom.us/start',
        'home_url': 'https://zoom.us/join',
        'mac_apps': ['zoom.us.app'],
        'win_exes': ['Zoom.exe'],
        'linux_bins': ['zoom'],
    },
    'webex': {
        'id': 'webex',
        'name': 'Cisco Webex',
        'badge': 'Webex',
        'scheme': 'webexteams',
        'instant_url': 'https://web.webex.com/',
        'home_url': 'https://www.webex.com/',
        'mac_apps': ['Webex.app', 'Cisco Webex Meetings.app'],
        'win_exes': ['CiscoCollabHost.exe', 'ptoneclk.exe'],
        'linux_bins': ['webex'],
    },
    'custom': {
        'id': 'custom',
        'name': 'Custom / Local App',
        'badge': 'Custom',
        'scheme': 'https',
        'instant_url': '',
        'home_url': '',
        'mac_apps': ['FaceTime.app', 'Discord.app'],
        'win_exes': ['Discord.exe'],
        'linux_bins': ['discord'],
    },
}

URL_PATTERNS: List[Tuple[str, re.Pattern]] = [
    ('google_meet', re.compile(r'https?://meet\.google\.com/[a-zA-Z0-9\-?=&/]+', re.I)),
    ('teams', re.compile(r'https?://(?:teams\.microsoft\.com|teams\.live\.com)/[^\s<>"\')]+', re.I)),
    ('slack', re.compile(r'(?:https?://[a-zA-Z0-9\-]+\.slack\.com/(?:huddle|archives)/[^\s<>"\')]+|https?://app\.slack\.com/huddle/[^\s<>"\')]+|slack://[^\s<>"\')]+)', re.I)),
    ('zoom', re.compile(r'(?:https?://[a-zA-Z0-9.\-]*zoom\.us/[jw]/[^\s<>"\')]+|zoommtg://[^\s<>"\')]+)', re.I)),
    ('webex', re.compile(r'https?://[a-zA-Z0-9.\-]*webex\.com/(?:meet|join)/[^\s<>"\')]+', re.I)),
]


def detect_platform_and_url(text: str) -> Tuple[Optional[str], Optional[str]]:
    """Extract meeting platform ID and join URL from freeform text, agenda, or ICS description."""
    if not text:
        return None, None
    for platform_id, pattern in URL_PATTERNS:
        m = pattern.search(text)
        if m:
            return platform_id, m.group(0).rstrip('.,;]')
    any_url = re.search(r'https?://[^\s<>"\')]+', text)
    if any_url:
        url = any_url.group(0).rstrip('.,;]')
        lower = url.lower()
        if 'meet.google' in lower:
            return 'google_meet', url
        if 'teams.' in lower:
            return 'teams', url
        if 'slack.com' in lower:
            return 'slack', url
        if 'zoom.us' in lower:
            return 'zoom', url
        if 'webex.com' in lower:
            return 'webex', url
        return 'custom', url
    return None, None


def to_native_deep_link(platform_id: str, join_url: str) -> str:
    """Convert an HTTPS meeting join link into a native desktop app deep link where supported."""
    url = (join_url or '').strip()
    if not url:
        return ''
    if platform_id == 'zoom' and url.startswith(('http://', 'https://')):
        m = re.search(r'zoom\.us/[jw]/(\d+)', url, re.I)
        if m:
            confno = m.group(1)
            parsed = urllib.parse.urlsplit(url)
            qs = urllib.parse.parse_qs(parsed.query)
            pwd = qs.get('pwd', [''])[0]
            deep = f'zoommtg://zoom.us/join?confno={confno}'
            if pwd:
                deep += f'&pwd={urllib.parse.quote(pwd)}'
            return deep
    if platform_id == 'teams' and url.startswith('https://teams.microsoft.com/'):
        return 'msteams://' + url[len('https://'):]
    return url


def format_date_heading(day_iso: str, reference: Optional[date] = None) -> str:
    today = reference or datetime.now().astimezone().date()
    d = date.fromisoformat(day_iso)
    pretty = d.strftime('%a, %d %b %Y')
    if d == today:
        return f'Today · {pretty}'
    if d == today + timedelta(days=1):
        return f'Tomorrow · {pretty}'
    if d == today - timedelta(days=1):
        return f'Yesterday · {pretty}'
    return pretty


def parse_ics_events(ics_text: str) -> List[Dict[str, Any]]:
    """Parse RFC 5545 VEVENT entries from `.ics` calendar text into meeting dicts."""
    if not ics_text or 'BEGIN:VEVENT' not in ics_text:
        return []
    # Unfold RFC 5545 folded lines (CRLF/LF followed by space or tab)
    unfolded = re.sub(r'\r?\n[ \t]', '', ics_text)
    events: List[Dict[str, Any]] = []
    in_event = False
    props: Dict[str, str] = {}
    attendees: List[str] = []

    def _parse_dt(raw: str) -> Optional[datetime]:
        val = raw.strip()
        if not val:
            return None
        is_utc = val.endswith('Z')
        clean = val.rstrip('Z')
        for fmt in ('%Y%m%dT%H%M%S', '%Y%m%dT%H%M', '%Y%m%d'):
            try:
                dt = datetime.strptime(clean, fmt)
                if is_utc:
                    from datetime import timezone
                    dt = dt.replace(tzinfo=timezone.utc).astimezone().replace(tzinfo=None)
                return dt
            except ValueError:
                continue
        return None

    for line in unfolded.splitlines():
        stripped = line.strip()
        if stripped == 'BEGIN:VEVENT':
            in_event = True
            props = {}
            attendees = []
            continue
        if stripped == 'END:VEVENT':
            in_event = False
            start_dt = _parse_dt(props.get('DTSTART', ''))
            if start_dt is not None:
                end_dt = _parse_dt(props.get('DTEND', ''))
                duration_min = 30
                if end_dt is not None and end_dt > start_dt:
                    duration_min = max(5, min(720, int((end_dt - start_dt).total_seconds() // 60)))
                summary = props.get('SUMMARY', 'Calendar Meeting').replace('\\,', ',').replace('\\n', ' ').strip()
                desc = props.get('DESCRIPTION', '').replace('\\n', '\n').replace('\\,', ',').strip()
                loc = props.get('LOCATION', '').replace('\\,', ',').strip()
                conf = props.get('X-GOOGLE-CONFERENCE', '').strip()
                plat, url = detect_platform_and_url(f'{conf}\n{loc}\n{desc}')
                events.append({
                    'uid': props.get('UID', ''),
                    'title': summary or 'Calendar Meeting',
                    'day': start_dt.date().isoformat(),
                    'start_time': start_dt.strftime('%H:%M'),
                    'duration_min': duration_min,
                    'platform': plat or 'custom',
                    'join_url': url or '',
                    'participants': ', '.join(attendees[:12]),
                    'agenda': desc[:2000],
                })
            continue
        if not in_event or ':' not in stripped:
            continue
        key_part, value = stripped.split(':', 1)
        base_key = key_part.split(';', 1)[0].upper()
        if base_key == 'ATTENDEE':
            cn_match = re.search(r'CN=([^;:]+)', key_part, re.I)
            email = value.replace('mailto:', '').strip()
            label = cn_match.group(1).strip('"') if cn_match else email
            if label:
                attendees.append(label)
        else:
            props[base_key] = value

    return events


class MeetingConnectorManager:
    """Discovers, connects, and launches local meeting applications & calendar `.ics` sources."""

    def __init__(self, root: Optional[Path] = None):
        if root is None:
            from dock_twoo.config import ConfigManager
            root = ConfigManager().config.get_storage_path() / 'meetings'
        self.root = Path(root).expanduser().resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.config_file = self.root / 'connectors.json'

    def _load_saved(self) -> Dict[str, Any]:
        if self.config_file.exists():
            try:
                data = json.loads(self.config_file.read_text(encoding='utf-8'))
                if isinstance(data, dict):
                    return data
            except Exception:
                pass
        return {'connectors': {}, 'default_platform': 'google_meet', 'ics_sources': []}

    def _save(self, data: Dict[str, Any]) -> None:
        tmp = self.config_file.with_suffix('.json.tmp')
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
        tmp.replace(self.config_file)

    @staticmethod
    def _detect_local_app(platform_id: str) -> Tuple[bool, Optional[str]]:
        spec = PLATFORMS.get(platform_id, {})
        sys_name = platform.system().lower()
        if sys_name == 'darwin':
            search_roots = [Path('/Applications'), Path.home() / 'Applications']
            # Google Meet works out-of-the-box in any local browser; mark native app only if dedicated bundle exists
            candidates = ['Google Meet.app'] if platform_id == 'google_meet' else spec.get('mac_apps', [])
            for app_bundle in candidates:
                for base in search_roots:
                    candidate = base / app_bundle
                    if candidate.exists():
                        return True, str(candidate)
            return False, None
        if sys_name == 'windows':
            local_app = Path(os.environ.get('LOCALAPPDATA', ''))
            prog_files = Path(os.environ.get('PROGRAMFILES', 'C:/Program Files'))
            for exe in spec.get('win_exes', []):
                found = shutil.which(exe)
                if found:
                    return True, found
                for sub in (
                    local_app / 'Microsoft' / 'Teams' / 'current' / exe,
                    local_app / 'slack' / exe,
                    local_app / 'Zoom' / 'bin' / exe,
                    prog_files / 'Zoom' / 'bin' / exe,
                ):
                    if sub.exists():
                        return True, str(sub)
            return False, None
        for binary in spec.get('linux_bins', []):
            found = shutil.which(binary)
            if found:
                return True, found
        return False, None

    def list_connectors(self) -> Dict[str, Any]:
        saved = self._load_saved()
        saved_map = saved.get('connectors', {})
        items = []
        for pid, spec in PLATFORMS.items():
            if pid == 'custom':
                continue
            installed, app_path = self._detect_local_app(pid)
            browser_ready = pid in ('google_meet', 'teams', 'zoom', 'webex', 'slack')
            user_cfg = saved_map.get(pid, {})
            connected = bool(user_cfg.get('connected', installed or pid == 'google_meet'))
            items.append({
                'id': pid,
                'name': spec['name'],
                'badge': spec['badge'],
                'installed': installed,
                'app_path': app_path or '',
                'browser_ready': browser_ready,
                'connected': connected,
                'prefer_native_app': bool(user_cfg.get('prefer_native_app', installed)),
                'default_room_url': str(user_cfg.get('default_room_url', '')),
                'status_label': (
                    'Connected · Native App' if (connected and installed)
                    else ('Connected · In-App Chromium' if connected else ('Installed Locally' if installed else 'Available via In-App Chromium'))
                ),
            })
        return {
            'default_platform': saved.get('default_platform', 'google_meet'),
            'connectors': items,
            'ics_sources': list(saved.get('ics_sources', [])),
        }

    def configure_connector(
        self,
        platform_id: str,
        *,
        connected: Optional[bool] = None,
        prefer_native_app: Optional[bool] = None,
        default_room_url: Optional[str] = None,
        set_default: bool = False,
    ) -> Dict[str, Any]:
        if platform_id not in PLATFORMS:
            raise ValueError(f'Unsupported meeting platform: {platform_id}')
        saved = self._load_saved()
        entry = saved.setdefault('connectors', {}).setdefault(platform_id, {})
        if connected is not None:
            entry['connected'] = bool(connected)
        if prefer_native_app is not None:
            entry['prefer_native_app'] = bool(prefer_native_app)
        if default_room_url is not None:
            entry['default_room_url'] = str(default_room_url).strip()[:500]
        if set_default:
            saved['default_platform'] = platform_id
        self._save(saved)
        return self.list_connectors()

    def detect_live_meeting(self) -> Optional[Dict[str, str]]:
        """Inspect active/running local processes or foreground window for a live meeting call."""
        try:
            from dock_twoo.tracer import probe_active_window
            sample = probe_active_window()
            if sample.is_active:
                title = sample.window_title or ''
                app = sample.app_name or ''
                if re.search(r'meet\s*-\s*[a-z]{3}-[a-z]{4}-[a-z]{3}|google\s+meet', title, re.I):
                    return {'platform': 'google_meet', 'name': 'Google Meet', 'title': title}
                if 'zoom meeting' in title.lower() or 'zoom webinar' in title.lower():
                    return {'platform': 'zoom', 'name': 'Zoom', 'title': title}
                if 'huddle' in title.lower() and 'slack' in app.lower():
                    return {'platform': 'slack', 'name': 'Slack Huddle', 'title': title}
                if 'teams' in app.lower() and not any(x in title.lower() for x in ('chat |', 'activity |', 'calendar |')):
                    return {'platform': 'teams', 'name': 'Microsoft Teams', 'title': title}
        except Exception:
            pass
        return None

    def open_target(self, platform_id: str, join_url: str = '') -> Dict[str, Any]:
        """Launch a meeting URL or local desktop meeting app cleanly across OSes."""
        if platform_id not in PLATFORMS:
            platform_id = 'custom'
        spec = PLATFORMS[platform_id]
        saved = self._load_saved().get('connectors', {}).get(platform_id, {})
        installed, app_path = self._detect_local_app(platform_id)
        prefer_native = bool(saved.get('prefer_native_app', installed))

        target_url = (join_url or saved.get('default_room_url') or '').strip()
        if not target_url:
            target_url = spec['instant_url'] if (installed and prefer_native and spec['instant_url']) else (spec['home_url'] or spec['instant_url'])

        launch_target = to_native_deep_link(platform_id, target_url) if (installed and prefer_native) else target_url
        is_native_protocol = launch_target.startswith(('zoommtg://', 'msteams://', 'slack://', 'webexteams://'))

        if 'PYTEST_CURRENT_TEST' in os.environ and (is_native_protocol or (not launch_target and installed and app_path)):
            return {
                'launched': True,
                'platform': platform_id,
                'target': launch_target or app_path,
                'in_app_browser': False,
                'simulated': True,
            }

        sys_name = platform.system().lower()
        if not launch_target and installed and app_path:
            if sys_name == 'darwin':
                subprocess.Popen(['/usr/bin/open', app_path])
                return {'launched': True, 'platform': platform_id, 'target': app_path, 'in_app_browser': False}
            if sys_name == 'windows':
                os.startfile(app_path)  # type: ignore[attr-defined]
                return {'launched': True, 'platform': platform_id, 'target': app_path, 'in_app_browser': False}
            subprocess.Popen([app_path])
            return {'launched': True, 'platform': platform_id, 'target': app_path, 'in_app_browser': False}

        if is_native_protocol:
            if sys_name == 'darwin':
                subprocess.Popen(['/usr/bin/open', launch_target])
            elif sys_name == 'windows':
                os.startfile(launch_target)  # type: ignore[attr-defined]
            elif installed and app_path:
                subprocess.Popen([app_path, launch_target])
            return {'launched': True, 'platform': platform_id, 'target': launch_target, 'in_app_browser': False}

        if launch_target:
            from dock_twoo.browser import open_in_app_browser

            res = open_in_app_browser(
                launch_target,
                tab_id=f'meeting-{platform_id}',
                storage_root=self.root.parent,
            )
            return {
                'launched': True,
                'in_app_browser': True,
                'platform': platform_id,
                'target': launch_target,
                'tab_id': res.get('tab_id', ''),
                'simulated': bool(res.get('simulated') or res.get('offscreen')),
            }

        raise ValueError('No meeting join URL or local app target was supplied.')


class MeetingStore:
    """Persistent SQLite store for date-wise meetings, reminders sync, transcripts, and notes/tasks bridging."""

    def __init__(self, root: Optional[Path] = None, *, sync_scheduler: bool = True):
        if root is None:
            from dock_twoo.config import ConfigManager
            root = ConfigManager().config.get_storage_path() / 'meetings'
        self.root = Path(root).expanduser().resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = self.root / 'meetings.sqlite3'
        self.sync_scheduler = sync_scheduler
        self.connectors = MeetingConnectorManager(self.root)
        with self._connect() as db:
            db.executescript(
                '''
                CREATE TABLE IF NOT EXISTS meetings (
                    id TEXT PRIMARY KEY,
                    external_uid TEXT DEFAULT '',
                    title TEXT NOT NULL,
                    day TEXT NOT NULL,
                    start_time TEXT NOT NULL,
                    end_time TEXT NOT NULL,
                    duration_min INTEGER NOT NULL DEFAULT 30,
                    timezone TEXT NOT NULL,
                    platform TEXT NOT NULL DEFAULT 'google_meet',
                    join_url TEXT NOT NULL DEFAULT '',
                    participants TEXT NOT NULL DEFAULT '',
                    agenda TEXT NOT NULL DEFAULT '',
                    repeat TEXT NOT NULL DEFAULT 'once',
                    status TEXT NOT NULL DEFAULT 'scheduled',
                    translation_lang TEXT NOT NULL DEFAULT '',
                    multi_voice INTEGER NOT NULL DEFAULT 1,
                    note_id TEXT NOT NULL DEFAULT '',
                    reminder_id TEXT NOT NULL DEFAULT '',
                    transcript TEXT NOT NULL DEFAULT '[]',
                    created TEXT NOT NULL,
                    updated TEXT NOT NULL,
                    deleted_at TEXT
                );
                CREATE INDEX IF NOT EXISTS meetings_day ON meetings(day, start_time);
                CREATE INDEX IF NOT EXISTS meetings_deleted ON meetings(deleted_at);
                '''
            )
        self.purge_expired(days=30)

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def purge_expired(self, days: int = 30) -> None:
        cutoff = (datetime.now().astimezone() - timedelta(days=days)).isoformat()
        with self._connect() as db:
            db.execute('DELETE FROM meetings WHERE deleted_at IS NOT NULL AND deleted_at < ?', (cutoff,))

    @staticmethod
    def _normalize_time(value: str) -> str:
        raw = (value or '09:00').strip()
        for fmt in ('%H:%M', '%H:%M:%S', '%I:%M %p', '%I:%M%p', '%I %p'):
            try:
                return datetime.strptime(raw.upper(), fmt).strftime('%H:%M')
            except ValueError:
                continue
        raise ValueError('Enter start time in HH:MM format (for example 14:30).')

    @staticmethod
    def _compute_end_time(day_iso: str, start_hhmm: str, duration_min: int) -> str:
        base = datetime.fromisoformat(f'{day_iso}T{start_hhmm}:00')
        return (base + timedelta(minutes=duration_min)).strftime('%H:%M')

    @staticmethod
    def _hydrate(row) -> Dict[str, Any]:
        d = dict(row)
        d['multi_voice'] = bool(d.get('multi_voice', 1))
        raw_tx = d.get('transcript', '[]')
        try:
            parsed = json.loads(raw_tx) if isinstance(raw_tx, str) else raw_tx
            d['transcript'] = parsed if isinstance(parsed, list) else []
        except ValueError:
            d['transcript'] = []
        d['platform_name'] = PLATFORMS.get(d['platform'], PLATFORMS['custom'])['name']
        d['platform_badge'] = PLATFORMS.get(d['platform'], PLATFORMS['custom'])['badge']
        return d

    def _scheduler_store(self) -> ScheduleStore:
        return ScheduleStore(self.root.parent / 'scheduler')

    def _sync_reminder(self, meeting: Dict[str, Any], character_id: str = 'default') -> str:
        if not self.sync_scheduler:
            return ''
        sched = self._scheduler_store()
        sched.delete_by_link('meeting', meeting['id'])
        if meeting.get('status') == 'cancelled' or meeting.get('deleted_at'):
            return ''
        when_iso = f"{meeting['day']}T{meeting['start_time']}"
        try:
            plat_name = PLATFORMS.get(meeting['platform'], PLATFORMS['custom'])['name']
            rem = sched.add(
                title=f"Meeting ({plat_name}): {meeting['title']}",
                when=when_iso,
                repeat=meeting.get('repeat', 'once') if meeting.get('repeat') in REPEATS else 'once',
                timezone=meeting.get('timezone') or local_zone(),
                character_id=character_id,
                linked_type='meeting',
                linked_id=meeting['id'],
            )
            return rem.get('id', '')
        except ValueError:
            # Past meetings don't need future one-time reminders
            return ''

    def add(
        self,
        title: str,
        day: Optional[str] = None,
        start_time: str = '10:00',
        *,
        duration_min: int = 30,
        platform: str = '',
        join_url: str = '',
        participants: str = '',
        agenda: str = '',
        repeat: str = 'once',
        timezone: Optional[str] = None,
        translation_lang: str = '',
        multi_voice: bool = True,
        external_uid: str = '',
        character_id: str = 'default',
    ) -> Dict[str, Any]:
        clean_title = (title or '').strip()
        if not clean_title or len(clean_title) > 500:
            raise ValueError('Enter a meeting title of up to 500 characters.')
        day_iso = date.fromisoformat(day).isoformat() if day else datetime.now().astimezone().date().isoformat()
        norm_start = self._normalize_time(start_time)
        dur = max(5, min(720, int(duration_min or 30)))
        end_hhmm = self._compute_end_time(day_iso, norm_start, dur)

        detected_plat, detected_url = detect_platform_and_url(f'{join_url}\n{agenda}')
        resolved_url = (join_url or '').strip() or (detected_url or '')
        resolved_plat = (platform or '').strip().lower() or detected_plat or self.connectors.list_connectors()['default_platform']
        if resolved_plat not in PLATFORMS:
            resolved_plat = 'custom'
        if repeat not in REPEATS:
            repeat = 'once'
        tz_name = timezone or local_zone()
        now_iso = datetime.now().astimezone().isoformat()

        with self._connect() as db:
            if external_uid:
                existing = db.execute(
                    'SELECT * FROM meetings WHERE external_uid=? AND deleted_at IS NULL',
                    (external_uid,),
                ).fetchone()
                if existing:
                    return {**self._hydrate(existing), 'duplicate': True}
            dup = db.execute(
                'SELECT * FROM meetings WHERE day=? AND start_time=? AND lower(title)=lower(?) AND deleted_at IS NULL',
                (day_iso, norm_start, clean_title),
            ).fetchone()
            if dup:
                return {**self._hydrate(dup), 'duplicate': True}

            ident = uuid.uuid4().hex
            db.execute(
                '''
                INSERT INTO meetings (
                    id, external_uid, title, day, start_time, end_time, duration_min,
                    timezone, platform, join_url, participants, agenda, repeat, status,
                    translation_lang, multi_voice, note_id, reminder_id, transcript,
                    created, updated, deleted_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,NULL)
                ''',
                (
                    ident,
                    external_uid,
                    clean_title,
                    day_iso,
                    norm_start,
                    end_hhmm,
                    dur,
                    tz_name,
                    resolved_plat,
                    resolved_url,
                    (participants or '').strip()[:1000],
                    (agenda or '').strip()[:8000],
                    repeat,
                    'scheduled',
                    (translation_lang or '').strip()[:20],
                    1 if multi_voice else 0,
                    '',
                    '',
                    '[]',
                    now_iso,
                    now_iso,
                ),
            )
            meeting = self._hydrate(db.execute('SELECT * FROM meetings WHERE id=?', (ident,)).fetchone())

        rem_id = self._sync_reminder(meeting, character_id=character_id)
        if rem_id:
            with self._connect() as db:
                db.execute('UPDATE meetings SET reminder_id=? WHERE id=?', (rem_id, meeting['id']))
            meeting['reminder_id'] = rem_id
        return meeting

    def get(self, meeting_id: str) -> Dict[str, Any]:
        with self._connect() as db:
            row = db.execute('SELECT * FROM meetings WHERE id=?', (meeting_id,)).fetchone()
            if row is None:
                raise ValueError('Meeting not found.')
            return self._hydrate(row)

    def update(self, meeting_id: str, **changes) -> Dict[str, Any]:
        current = self.get(meeting_id)
        allowed = {}
        if 'title' in changes:
            t = str(changes['title']).strip()
            if not t:
                raise ValueError('Meeting title cannot be empty.')
            allowed['title'] = t[:500]
        if 'day' in changes and changes['day']:
            allowed['day'] = date.fromisoformat(str(changes['day'])).isoformat()
        if 'start_time' in changes and changes['start_time']:
            allowed['start_time'] = self._normalize_time(str(changes['start_time']))
        if 'duration_min' in changes and changes['duration_min'] is not None:
            allowed['duration_min'] = max(5, min(720, int(changes['duration_min'])))
        if any(k in allowed for k in ('day', 'start_time', 'duration_min')):
            d_iso = allowed.get('day', current['day'])
            s_tm = allowed.get('start_time', current['start_time'])
            dur = allowed.get('duration_min', current['duration_min'])
            allowed['end_time'] = self._compute_end_time(d_iso, s_tm, dur)
        if 'platform' in changes and changes['platform']:
            p = str(changes['platform']).lower()
            allowed['platform'] = p if p in PLATFORMS else 'custom'
        if 'join_url' in changes:
            url = str(changes['join_url'] or '').strip()[:1000]
            allowed['join_url'] = url
            if url and 'platform' not in allowed:
                det_p, _ = detect_platform_and_url(url)
                if det_p:
                    allowed['platform'] = det_p
        for str_key, cap in (('participants', 1000), ('agenda', 8000), ('translation_lang', 20), ('note_id', 120)):
            if str_key in changes and changes[str_key] is not None:
                allowed[str_key] = str(changes[str_key]).strip()[:cap]
        if 'repeat' in changes and changes['repeat'] in REPEATS:
            allowed['repeat'] = changes['repeat']
        if 'status' in changes and changes['status'] in ('scheduled', 'completed', 'cancelled'):
            allowed['status'] = changes['status']
        if 'multi_voice' in changes:
            allowed['multi_voice'] = 1 if changes['multi_voice'] else 0
        if 'transcript' in changes and isinstance(changes['transcript'], list):
            allowed['transcript'] = json.dumps(changes['transcript'], ensure_ascii=False)
        if not allowed:
            return current
        allowed['updated'] = datetime.now().astimezone().isoformat()
        with self._connect() as db:
            db.execute(
                'UPDATE meetings SET ' + ','.join(f'{k}=?' for k in allowed) + ' WHERE id=?',
                list(allowed.values()) + [meeting_id],
            )
            updated = self._hydrate(db.execute('SELECT * FROM meetings WHERE id=?', (meeting_id,)).fetchone())
        rem_id = self._sync_reminder(updated)
        if rem_id != updated.get('reminder_id', ''):
            with self._connect() as db:
                db.execute('UPDATE meetings SET reminder_id=? WHERE id=?', (rem_id, meeting_id))
            updated['reminder_id'] = rem_id
        return updated

    def delete(self, meeting_id: str, *, soft: bool = True) -> Dict[str, Any]:
        self.purge_expired(days=30)
        now_iso = datetime.now().astimezone().isoformat()
        if self.sync_scheduler:
            self._scheduler_store().delete_by_link('meeting', meeting_id)
        with self._connect() as db:
            if soft:
                cur = db.execute(
                    'UPDATE meetings SET deleted_at=?, reminder_id="" WHERE id=? AND deleted_at IS NULL',
                    (now_iso, meeting_id),
                )
                if not cur.rowcount:
                    row = db.execute('SELECT * FROM meetings WHERE id=?', (meeting_id,)).fetchone()
                    if row is None:
                        raise ValueError('Meeting not found.')
                    return self._hydrate(row)
                return self._hydrate(db.execute('SELECT * FROM meetings WHERE id=?', (meeting_id,)).fetchone())
            cur = db.execute('DELETE FROM meetings WHERE id=?', (meeting_id,))
            if not cur.rowcount:
                raise ValueError('Meeting not found.')
            return {'id': meeting_id, 'deleted': True, 'hard': True}

    def restore(self, meeting_id: str) -> Dict[str, Any]:
        with self._connect() as db:
            cur = db.execute('UPDATE meetings SET deleted_at=NULL WHERE id=?', (meeting_id,))
            if not cur.rowcount:
                raise ValueError('Meeting not found.')
            restored = self._hydrate(db.execute('SELECT * FROM meetings WHERE id=?', (meeting_id,)).fetchone())
        rem_id = self._sync_reminder(restored)
        if rem_id:
            with self._connect() as db:
                db.execute('UPDATE meetings SET reminder_id=? WHERE id=?', (rem_id, meeting_id))
            restored['reminder_id'] = rem_id
        return restored

    def list(
        self,
        *,
        date: Optional[str] = None,
        start: Optional[str] = None,
        end: Optional[str] = None,
        platform: str = '',
        query: str = '',
        status: str = '',
        include_deleted: bool = False,
    ) -> Dict[str, Any]:
        from datetime import date as civil_date
        clauses = []
        params: List[Any] = []
        if not include_deleted:
            clauses.append('deleted_at IS NULL')
        if date:
            clauses.append('day = ?')
            params.append(civil_date.fromisoformat(date).isoformat())
        if start:
            clauses.append('day >= ?')
            params.append(civil_date.fromisoformat(start).isoformat())
        if end:
            clauses.append('day <= ?')
            params.append(civil_date.fromisoformat(end).isoformat())
        if start and end and start > end:
            raise ValueError('The start date must be on or before the end date.')
        if platform:
            clauses.append('platform = ?')
            params.append(platform.lower().strip())
        if status:
            clauses.append('status = ?')
            params.append(status.lower().strip())
        if query:
            escaped = str(query).replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')
            clauses.append("(title LIKE ? ESCAPE '\\' OR agenda LIKE ? ESCAPE '\\' OR participants LIKE ? ESCAPE '\\')")
            params.extend([f'%{escaped}%'] * 3)
        where = (' WHERE ' + ' AND '.join(clauses)) if clauses else ''
        with self._connect() as db:
            rows = db.execute(
                'SELECT * FROM meetings' + where + ' ORDER BY day ASC, start_time ASC, id ASC LIMIT 500',
                params,
            ).fetchall()
        meetings = [self._hydrate(r) for r in rows]
        return {'meetings': meetings, 'total': len(meetings)}

    def grouped_by_date(
        self,
        period: str = 'upcoming',
        *,
        specific_date: Optional[str] = None,
        start: Optional[str] = None,
        end: Optional[str] = None,
        platform: str = '',
        query: str = '',
        reference: Optional[date] = None,
    ) -> Dict[str, Any]:
        """Return meetings organized date-wise with human-friendly day headers."""
        today = reference or datetime.now().astimezone().date()
        p = (period or 'upcoming').lower().strip()
        f_date = f_start = f_end = None
        if p == 'today':
            f_date = today.isoformat()
        elif p == 'tomorrow':
            f_date = (today + timedelta(days=1)).isoformat()
        elif p == 'yesterday':
            f_date = (today - timedelta(days=1)).isoformat()
        elif p == 'upcoming':
            f_start = today.isoformat()
        elif p in ('this_week', 'week'):
            f_start = today.isoformat()
            f_end = (today + timedelta(days=7)).isoformat()
        elif p in ('last_week', '7d'):
            f_start = (today - timedelta(days=6)).isoformat()
            f_end = today.isoformat()
        elif p == 'date' and specific_date:
            f_date = specific_date
        elif p == 'custom':
            f_start, f_end = start, end

        listing = self.list(date=f_date, start=f_start, end=f_end, platform=platform, query=query)
        groups_map: OrderedDict[str, List[Dict[str, Any]]] = OrderedDict()
        for m in listing['meetings']:
            groups_map.setdefault(m['day'], []).append(m)

        groups = [
            {
                'day': d_iso,
                'heading': format_date_heading(d_iso, reference=today),
                'count': len(items),
                'meetings': items,
            }
            for d_iso, items in groups_map.items()
        ]
        return {
            'period': p,
            'total': listing['total'],
            'groups': groups,
            'meetings': listing['meetings'],
        }

    def next_upcoming(self) -> Optional[Dict[str, Any]]:
        now = datetime.now().astimezone()
        today_iso = now.date().isoformat()
        now_hhmm = now.strftime('%H:%M')
        listing = self.list(start=today_iso, status='scheduled')['meetings']
        for m in listing:
            if m['day'] > today_iso or m['end_time'] >= now_hhmm:
                return m
        return None

    def join(self, meeting_id: Optional[str] = None) -> Dict[str, Any]:
        meeting = self.get(meeting_id) if meeting_id else self.next_upcoming()
        if meeting is None:
            raise ValueError('No upcoming meeting found to join.')
        res = self.connectors.open_target(meeting['platform'], meeting['join_url'])
        return {**res, 'meeting': meeting}

    def import_ics(self, source: str) -> Dict[str, Any]:
        """Import meetings from a local `.ics` file path, HTTPS calendar feed URL, or raw ICS string."""
        raw_text = ''
        src = (source or '').strip()
        if not src:
            raise ValueError('Supply a local .ics file path or HTTPS iCal URL.')
        if 'BEGIN:VCALENDAR' in src:
            raw_text = src
        elif src.startswith(('https://', 'webcal://')):
            fetch_url = 'https://' + src[len('webcal://'):] if src.startswith('webcal://') else src
            parsed = urllib.parse.urlsplit(fetch_url)
            if parsed.scheme != 'https' or not parsed.hostname:
                raise ValueError('Calendar feed URLs must use HTTPS.')
            req = urllib.request.Request(fetch_url, headers={'User-Agent': 'DockTwoo-Meetings/1.0'})
            with urllib.request.urlopen(req, timeout=10) as resp:
                raw_text = resp.read(5 * 1024 * 1024).decode('utf-8', errors='replace')
            saved = self.connectors._load_saved()
            sources = [s for s in saved.get('ics_sources', []) if s.get('source') != src]
            sources.append({'source': src, 'synced_at': time.time()})
            saved['ics_sources'] = sources[-10:]
            self.connectors._save(saved)
        else:
            path = Path(src).expanduser().resolve()
            if not path.is_file():
                raise ValueError(f'ICS file not found: {src}')
            raw_text = path.read_text(encoding='utf-8', errors='replace')

        events = parse_ics_events(raw_text)
        added = 0
        duplicates = 0
        for ev in events:
            res = self.add(
                title=ev['title'],
                day=ev['day'],
                start_time=ev['start_time'],
                duration_min=ev['duration_min'],
                platform=ev['platform'],
                join_url=ev['join_url'],
                participants=ev['participants'],
                agenda=ev['agenda'],
                external_uid=ev['uid'],
            )
            if res.get('duplicate'):
                duplicates += 1
            else:
                added += 1
        return {'parsed': len(events), 'imported': added, 'duplicates': duplicates}

    def ensure_prep_note(self, meeting_id: str) -> Dict[str, Any]:
        """Create or fetch the linked Notes entry for a meeting's agenda, transcript & minutes."""
        from dock_twoo.tasks import NotesService
        meeting = self.get(meeting_id)
        notes = NotesService(self.root.parent / 'notes')
        if meeting.get('note_id'):
            try:
                existing = notes.get(meeting['note_id'])
                if not existing.get('deleted'):
                    return existing
            except ValueError:
                pass
        body_lines = [
            f"# {meeting['title']}",
            f"- **Date & Time:** {meeting['day']} · {meeting['start_time']}–{meeting['end_time']} ({meeting['duration_min']} min)",
            f"- **Platform:** {meeting['platform_name']}",
        ]
        if meeting.get('join_url'):
            body_lines.append(f"- **Join Link:** {meeting['join_url']}")
        if meeting.get('participants'):
            body_lines.append(f"- **Participants:** {meeting['participants']}")
        body_lines.append('')
        if meeting.get('agenda'):
            body_lines.extend(['## Agenda', meeting['agenda'], ''])
        body_lines.extend(['## Key Discussion Notes', '- ', '', '## Action Items', '- [ ] '])
        note = notes.add(
            title=f"Meeting · {meeting['title']} ({meeting['day']})"[:180],
            body='\n'.join(body_lines),
            tags=['meeting', meeting['platform'], meeting['day']],
            links=[{'kind': 'meeting', 'target': meeting['id'], 'label': meeting['title']}],
        )
        self.update(meeting_id, note_id=note['id'])
        return note

    def save_transcript_and_extract_tasks(
        self,
        meeting_id: str,
        transcript_entries: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """Persist speaker-attributed / translated transcript into the meeting, linked Note, and Tasks."""
        from dock_twoo.tasks import NotesService, TaskStore
        meeting = self.get(meeting_id)
        entries = transcript_entries if transcript_entries is not None else meeting.get('transcript', [])
        self.update(meeting_id, transcript=entries)
        note = self.ensure_prep_note(meeting_id)
        notes_svc = NotesService(self.root.parent / 'notes')
        tasks_store = TaskStore(self.root.parent / 'tasks')

        tx_lines = []
        extracted_tasks = []
        action_pattern = re.compile(
            r'\b(?:todo|action item|need to|have to|will|follow up on|prepare|schedule|fix|review|send)\s+(.{6,140})',
            re.I,
        )

        for item in entries:
            speaker = item.get('speaker_name') or 'Speaker'
            orig = (item.get('original_text') or item.get('text') or '').strip()
            trans = (item.get('translated_text') or '').strip()
            if not orig and not trans:
                continue
            line = f"- **{speaker}:** {orig}"
            if trans and trans.lower() != orig.lower():
                line += f"  _(Translated: {trans})_"
            tx_lines.append(line)

            probe_text = trans if (trans and item.get('target_lang', 'en').startswith('en')) else orig
            m = action_pattern.search(probe_text)
            if m and len(extracted_tasks) < 8:
                action_title = m.group(1).strip(' .,;!?')
                if len(action_title) >= 6:
                    task = tasks_store.add(
                        title=f"[{meeting['title']}] {action_title}"[:220],
                        details=f"Captured from {speaker} in {meeting['platform_name']} meeting on {meeting['day']}.",
                        date=meeting['day'],
                        status='todo',
                        tags=['meeting-action', meeting['platform']],
                        links=[{'kind': 'meeting', 'target': meeting['id'], 'label': meeting['title']}],
                    )
                    extracted_tasks.append(task)

        if tx_lines:
            updated_body = note.get('body', '').rstrip() + '\n\n## Multi-Voice & Translated Transcript\n' + '\n'.join(tx_lines) + '\n'
            note = notes_svc.update(note['id'], body=updated_body)

        return {
            'meeting': self.get(meeting_id),
            'note': note,
            'extracted_tasks': extracted_tasks,
            'transcript_count': len(tx_lines),
        }
