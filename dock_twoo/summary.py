"""Cross-workspace Summary Engine for Dock T(w)oo.

Synthesizes unified daily, yesterday, last-week, monthly, and custom-range work summaries
across Tasks, Notes, Scheduler/Reminders, Meetings, Active-Window System Tracer, and
Voice/Assistant logs.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta
from html import escape
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


PERIOD_LABELS = {
    'today': 'Today',
    'yesterday': 'Yesterday',
    'last_week': 'Last Week',
    'this_week': 'This Week',
    '7d': 'Last 7 Days',
    'month': 'This Month',
    'custom': 'Custom Range',
}


def format_duration_human(seconds: float) -> str:
    total = max(0, int(round(seconds)))
    if total < 60:
        return f'{total}s'
    hours, rem = divmod(total, 3600)
    minutes = rem // 60
    if hours > 0:
        return f'{hours}h {minutes}m' if minutes else f'{hours}h'
    return f'{minutes}m'


def resolve_summary_period(
    period: str = 'yesterday',
    *,
    start: Optional[str] = None,
    end: Optional[str] = None,
    reference: Optional[date] = None,
) -> Tuple[str, str, str]:
    """Return `(start_iso, end_iso, human_label)` for a named or custom period."""
    today = reference or datetime.now().astimezone().date()
    norm = (period or 'yesterday').strip().lower().replace('-', '_').replace(' ', '_')
    if norm in ('custom', 'range') or (start and end):
        s = date.fromisoformat(start).isoformat() if start else today.isoformat()
        e = date.fromisoformat(end).isoformat() if end else s
        if s > e:
            raise ValueError('The start date must be on or before the end date.')
        label = s if s == e else f'{s} to {e}'
        return s, e, label
    if norm == 'today':
        s = today.isoformat()
        return s, s, f"Today ({today.strftime('%a, %d %b %Y')})"
    if norm == 'yesterday':
        y = today - timedelta(days=1)
        s = y.isoformat()
        return s, s, f"Yesterday ({y.strftime('%a, %d %b %Y')})"
    if norm in ('last_week', 'previous_week', 'past_week'):
        # Cover the trailing 7 completed days ending yesterday so asking on any weekday
        # (including Monday or weekend) always yields a rich 7-day window of recent work.
        end_d = today - timedelta(days=1)
        start_d = end_d - timedelta(days=6)
        return (
            start_d.isoformat(),
            end_d.isoformat(),
            f"Last Week ({start_d.strftime('%d %b')} – {end_d.strftime('%d %b %Y')})",
        )
    if norm in ('7d', 'last_7_days', 'seven_days'):
        start_d = today - timedelta(days=6)
        return (
            start_d.isoformat(),
            today.isoformat(),
            f"Last 7 Days ({start_d.strftime('%d %b')} – {today.strftime('%d %b %Y')})",
        )
    if norm == 'this_week':
        start_d = today - timedelta(days=today.weekday())
        return (
            start_d.isoformat(),
            today.isoformat(),
            f"This Week ({start_d.strftime('%d %b')} – {today.strftime('%d %b %Y')})",
        )
    if norm in ('month', 'this_month'):
        start_d = today.replace(day=1)
        return (
            start_d.isoformat(),
            today.isoformat(),
            f"This Month ({today.strftime('%B %Y')})",
        )
    # Check if caller passed a literal ISO date string as period
    try:
        specific = date.fromisoformat(period.strip())
        iso = specific.isoformat()
        return iso, iso, specific.strftime('%a, %d %b %Y')
    except ValueError:
        pass
    raise ValueError('Choose today, yesterday, last_week, this_week, 7d, month, or a valid ISO date range.')


class SummaryService:
    """Aggregates work across Tasks, Notes, Scheduler, Meetings, System Tracer, and Voice logs."""

    def __init__(self, storage_root: Optional[Path] = None):
        if storage_root is None:
            from dock_twoo.config import ConfigManager
            storage_root = ConfigManager().config.get_storage_path()
        self.root = Path(storage_root).expanduser().resolve()

    def _collect_tasks(self, start_iso: str, end_iso: str, query: str = '') -> Dict[str, Any]:
        from dock_twoo.tasks import TaskStore
        store = TaskStore(self.root / 'tasks')
        page = store.list(start=start_iso, end=end_iso, query=query)
        tasks = list(page['tasks'])
        while page['next_offset'] is not None and len(tasks) < 500:
            page = store.list(start=start_iso, end=end_iso, query=query, offset=page['next_offset'])
            tasks.extend(page['tasks'])
        counts = page['counts']
        total = page['total']
        completion_rate = round((counts['done'] / total) * 100) if total else 0
        by_day: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        for item in tasks:
            by_day[item['day']].append(item)
        return {
            'total': total,
            'counts': counts,
            'completion_rate': completion_rate,
            'items': tasks,
            'by_day': dict(by_day),
        }

    def _collect_notes(self, start_iso: str, end_iso: str, query: str = '') -> Dict[str, Any]:
        from dock_twoo.tasks import NotesService
        service = NotesService(self.root / 'notes')
        result = service.list(query=query, start=start_iso, end=end_iso, limit=200)
        notes = [n for n in result['notes'] if n.get('id') != 'welcome']
        tz = datetime.now().astimezone().tzinfo
        enriched = []
        for n in notes:
            updated_ts = float(n.get('updated_at') or n.get('created_at') or 0)
            created_ts = float(n.get('created_at') or updated_ts)
            u_day = datetime.fromtimestamp(updated_ts, tz).date().isoformat() if updated_ts > 0 else start_iso
            c_day = datetime.fromtimestamp(created_ts, tz).date().isoformat() if created_ts > 0 else u_day
            body_lines = [ln.strip(' -*•\t') for ln in str(n.get('body', '')).splitlines() if ln.strip()]
            snippet = ' · '.join(body_lines[:2])[:180]
            enriched.append({
                'id': n['id'],
                'title': n.get('title', 'Untitled Note'),
                'snippet': snippet,
                'created_day': c_day,
                'updated_day': u_day,
                'is_new': start_iso <= c_day <= end_iso,
                'tags': n.get('tags', []),
            })
        return {
            'total': len(enriched),
            'created_count': sum(1 for item in enriched if item['is_new']),
            'updated_count': sum(1 for item in enriched if not item['is_new']),
            'items': enriched,
        }

    def _collect_schedules(self, start_iso: str, end_iso: str, query: str = '') -> Dict[str, Any]:
        from dock_twoo.scheduler import ScheduleStore
        store = ScheduleStore(self.root / 'scheduler')
        items = store.list_range(start=start_iso, end=end_iso)
        if query:
            q = query.casefold()
            items = [item for item in items if q in item.get('title', '').casefold()]
        return {
            'total': len(items),
            'completed': sum(1 for item in items if item.get('state') == 'completed'),
            'scheduled': sum(1 for item in items if item.get('state') == 'scheduled'),
            'items': items[:100],
        }

    def _collect_meetings(self, start_iso: str, end_iso: str, query: str = '') -> Dict[str, Any]:
        meetings_dir = self.root / 'meetings'
        if not (meetings_dir / 'meetings.sqlite3').exists():
            return {'total': 0, 'total_minutes': 0, 'platforms': {}, 'items': []}
        try:
            from dock_twoo.meetings import MeetingStore
            store = MeetingStore(meetings_dir)
            res = store.list(start=start_iso, end=end_iso, query=query)
            items = res['meetings']
            platforms: Dict[str, int] = defaultdict(int)
            total_minutes = 0
            for m in items:
                if m.get('status') != 'cancelled':
                    platforms[m.get('platform', 'custom')] += 1
                    total_minutes += int(m.get('duration_min') or 30)
            return {
                'total': len(items),
                'total_minutes': total_minutes,
                'platforms': dict(platforms),
                'items': items[:100],
            }
        except Exception:
            return {'total': 0, 'total_minutes': 0, 'platforms': {}, 'items': []}

    def _collect_tracer(self, start_iso: str, end_iso: str) -> Dict[str, Any]:
        tracer_dir = self.root / 'tracer'
        if not (tracer_dir / 'tracer.sqlite3').exists():
            return {'total_active_seconds': 0, 'top_apps': [], 'categories': []}
        try:
            from dock_twoo.tracer import TracerStore
            store = TracerStore(tracer_dir)
            rep = store.report(start=start_iso, end=end_iso)
            return {
                'total_active_seconds': rep['total_active_seconds'],
                'total_active_human': rep['total_active_human'],
                'deep_focus_sessions': rep['deep_focus_sessions'],
                'engagement_score': rep['engagement_score'],
                'top_apps': rep['apps'][:6],
                'categories': rep['categories'],
            }
        except Exception:
            return {'total_active_seconds': 0, 'top_apps': [], 'categories': []}

    def _collect_assistant_logs(self, start_iso: str, end_iso: str, query: str = '') -> Dict[str, Any]:
        voice_act = self.root / 'voice' / 'activity' / 'activity.sqlite3'
        legacy_act = self.root / 'brain' / 'activity' / 'activity.sqlite3'
        db_path = voice_act if voice_act.exists() else (legacy_act if legacy_act.exists() else None)
        if db_path is None:
            return {'total': 0, 'voice_count': 0, 'items': []}
        try:
            import sqlite3
            with sqlite3.connect(db_path, timeout=3) as db:
                db.row_factory = sqlite3.Row
                rows = db.execute(
                    "SELECT id, started, source, request, state, reply FROM runs "
                    "WHERE substr(started, 1, 10) >= ? AND substr(started, 1, 10) <= ? "
                    "AND source IN ('voice', 'console', 'shortcut', 'click') "
                    "ORDER BY started DESC LIMIT 60",
                    (start_iso, end_iso),
                ).fetchall()
            items = []
            q = query.casefold()
            for r in rows:
                req = str(r['request'] or '').strip()
                if not req or req.startswith('[Speech') or req.lower() in ('brain', 'hey brain', 'stop'):
                    continue
                if q and q not in req.casefold() and q not in str(r['reply'] or '').casefold():
                    continue
                items.append({
                    'id': r['id'],
                    'day': str(r['started'])[:10],
                    'source': r['source'],
                    'request': req[:220],
                    'reply': str(r['reply'] or '')[:220],
                    'state': r['state'],
                })
            return {
                'total': len(items),
                'voice_count': sum(1 for i in items if i['source'] in ('voice', 'shortcut', 'click')),
                'items': items[:25],
            }
        except Exception:
            return {'total': 0, 'voice_count': 0, 'items': []}

    def generate(
        self,
        period: str = 'yesterday',
        *,
        start: Optional[str] = None,
        end: Optional[str] = None,
        query: str = '',
        reference: Optional[date] = None,
    ) -> Dict[str, Any]:
        """Generate a complete cross-workspace summary with spoken, Markdown, and HTML outputs."""
        start_iso, end_iso, label = resolve_summary_period(period, start=start, end=end, reference=reference)
        tasks = self._collect_tasks(start_iso, end_iso, query=query)
        notes = self._collect_notes(start_iso, end_iso, query=query)
        schedules = self._collect_schedules(start_iso, end_iso, query=query)
        meetings = self._collect_meetings(start_iso, end_iso, query=query)
        tracer = self._collect_tracer(start_iso, end_iso)
        assistant = self._collect_assistant_logs(start_iso, end_iso, query=query)

        highlights = self._build_highlights(tasks, notes, schedules, meetings, tracer, assistant)
        spoken = self._build_spoken_summary(label, tasks, notes, schedules, meetings, tracer, assistant)
        markdown = self._build_markdown(label, highlights, tasks, notes, schedules, meetings, tracer, assistant)
        html = self._build_html(label, highlights, tasks, notes, schedules, meetings, tracer, assistant)

        has_activity = any((
            tasks['total'] > 0,
            notes['total'] > 0,
            schedules['total'] > 0,
            meetings['total'] > 0,
            tracer.get('total_active_seconds', 0) > 0,
            assistant['total'] > 0,
        ))

        return {
            'period': period,
            'start': start_iso,
            'end': end_iso,
            'label': label,
            'has_activity': has_activity,
            'highlights': highlights,
            'tasks': tasks,
            'notes': notes,
            'schedules': schedules,
            'meetings': meetings,
            'tracer': tracer,
            'assistant': assistant,
            'spoken_summary': spoken,
            'markdown': markdown,
            'html': html,
        }

    @staticmethod
    def _build_highlights(tasks, notes, schedules, meetings, tracer, assistant) -> List[str]:
        bullets: List[str] = []
        if tasks['total']:
            c = tasks['counts']
            top_titles = [t['title'] for t in tasks['items'][:3]]
            bullets.append(
                f"{tasks['total']} work {'item' if tasks['total'] == 1 else 'items'} logged "
                f"({c['done']} completed, {c['in_progress']} in progress, {c['todo']} planned): "
                + '; '.join(top_titles)
            )
        if meetings['total']:
            dur = format_duration_human(meetings['total_minutes'] * 60)
            bullets.append(
                f"{meetings['total']} {'meeting' if meetings['total'] == 1 else 'meetings'} ({dur} total) "
                f"across {', '.join(p.replace('_', ' ').title() for p in meetings['platforms']) or 'local apps'}"
            )
        if notes['total']:
            titles = [n['title'] for n in notes['items'][:3]]
            bullets.append(
                f"{notes['total']} {'note' if notes['total'] == 1 else 'notes'} captured or updated: "
                + ', '.join(titles)
            )
        if schedules['total']:
            bullets.append(
                f"{schedules['total']} scheduled {'reminder' if schedules['total'] == 1 else 'reminders'} "
                f"({schedules['completed']} triggered, {schedules['scheduled']} upcoming)"
            )
        if tracer.get('total_active_seconds', 0) > 0:
            top_apps = ', '.join(
                f"{a['app_name']} ({format_duration_human(a['active_seconds'])})"
                for a in tracer.get('top_apps', [])[:3]
            )
            bullets.append(
                f"{format_duration_human(tracer['total_active_seconds'])} active foreground focus time"
                + (f" — top apps: {top_apps}" if top_apps else '')
            )
        if assistant['total']:
            bullets.append(
                f"{assistant['total']} assistant {'interaction' if assistant['total'] == 1 else 'interactions'} "
                f"({assistant['voice_count']} by voice)"
            )
        return bullets

    @staticmethod
    def _build_spoken_summary(label, tasks, notes, schedules, meetings, tracer, assistant) -> str:
        clean_label = label.split(' (')[0]
        parts: List[str] = []
        if tasks['total']:
            c = tasks['counts']
            done_items = [t['title'] for t in tasks['items'] if t['status'] == 'done'][:3]
            active_items = [t['title'] for t in tasks['items'] if t['status'] != 'done'][:2]
            seg = f"For {clean_label}, you logged {tasks['total']} work {'item' if tasks['total'] == 1 else 'items'}"
            if c['done']:
                seg += f", completing {c['done']}"
                if done_items:
                    seg += f" including {', '.join(done_items)}"
            if active_items:
                seg += f", with {', '.join(active_items)} still open"
            parts.append(seg + '.')
        if meetings['total']:
            names = ', '.join(m['title'] for m in meetings['items'][:2])
            parts.append(
                f"You had {meetings['total']} {'meeting' if meetings['total'] == 1 else 'meetings'} "
                f"totaling {format_duration_human(meetings['total_minutes'] * 60)}"
                + (f", including {names}." if names else '.')
            )
        if notes['total']:
            note_titles = ', '.join(n['title'] for n in notes['items'][:2])
            parts.append(
                f"You updated {notes['total']} {'note' if notes['total'] == 1 else 'notes'}"
                + (f" such as {note_titles}." if note_titles else '.')
            )
        if schedules['total']:
            parts.append(
                f"In Scheduler, {schedules['total']} {'reminder was' if schedules['total'] == 1 else 'reminders were'} tracked."
            )
        if tracer.get('total_active_seconds', 0) > 0:
            top = tracer.get('top_apps', [])
            top_phrase = f", led by {top[0]['app_name']}" if top else ''
            if len(top) > 1:
                top_phrase += f" and {top[1]['app_name']}"
            parts.append(
                f"Active window focus time was {format_duration_human(tracer['total_active_seconds'])}{top_phrase}."
            )
        if not parts and assistant['total']:
            topics = '; '.join(i['request'] for i in assistant['items'][:2])
            parts.append(f"For {clean_label}, you had {assistant['total']} assistant requests, including: {topics}.")
        if not parts:
            return f"No tasks, notes, meetings, reminders, or active window traces were recorded for {clean_label} yet."
        return ' '.join(parts)

    @staticmethod
    def _build_markdown(label, highlights, tasks, notes, schedules, meetings, tracer, assistant) -> str:
        lines = [f'# Work Summary — {label}', '']
        if not highlights:
            lines.append('_No recorded work items, notes, meetings, reminders, or active window usage in this period._')
            return '\n'.join(lines)
        lines.append('## Executive Highlights')
        for bullet in highlights:
            lines.append(f'- {bullet}')
        lines.append('')
        if tasks['items']:
            lines.append(f"## Tasks & Work Log ({tasks['total']})")
            for day_key in sorted(tasks['by_day'].keys(), reverse=True):
                lines.append(f'### {day_key}')
                for t in tasks['by_day'][day_key]:
                    badge = {'done': '[x]', 'in_progress': '[-]', 'todo': '[ ]'}.get(t['status'], '[ ]')
                    detail = f" — {t['details'].strip()}" if t.get('details', '').strip() else ''
                    lines.append(f"- {badge} **{t['title']}**{detail}")
            lines.append('')
        if meetings['items']:
            lines.append(f"## Meetings ({meetings['total']})")
            for m in meetings['items'][:25]:
                plat = str(m.get('platform', 'meeting')).replace('_', ' ').title()
                lines.append(f"- **{m['day']} {m.get('start_time', '')}** · **{m['title']}** ({plat}, {m.get('duration_min', 30)}m)")
            lines.append('')
        if notes['items']:
            lines.append(f"## Notes Captured & Updated ({notes['total']})")
            for n in notes['items'][:20]:
                snip = f" — {n['snippet']}" if n.get('snippet') else ''
                lines.append(f"- **{n['title']}** ({n['updated_day']}){snip}")
            lines.append('')
        if schedules['items']:
            lines.append(f"## Scheduled Reminders ({schedules['total']})")
            for s in schedules['items'][:20]:
                lines.append(f"- **{s['day']}** · {s['title']} _({s['state']})_")
            lines.append('')
        if tracer.get('top_apps'):
            lines.append(f"## Active Window Usage ({format_duration_human(tracer['total_active_seconds'])})")
            for app in tracer['top_apps']:
                lines.append(
                    f"- **{app['app_name']}** ({app['category']}): "
                    f"{format_duration_human(app['active_seconds'])} ({app['share_percent']}%, engagement {app['engagement_score']}%)"
                )
            lines.append('')
        if assistant['items']:
            lines.append(f"## Voice & Assistant Requests ({assistant['total']})")
            for a in assistant['items'][:10]:
                lines.append(f"- _{a['day']} ({a['source']})_: {a['request']}")
        return '\n'.join(lines).strip() + '\n'

    @staticmethod
    def _build_html(label, highlights, tasks, notes, schedules, meetings, tracer, assistant) -> str:
        parts = [f'<h3>{escape(label)}</h3>']
        if not highlights:
            parts.append('<p>No work entries, notes, meetings, scheduled items, or active window traces matched this period yet.</p>')
            return ''.join(parts)
        parts.append('<h4>Highlights</h4><ul>')
        for b in highlights:
            parts.append(f'<li>{escape(b)}</li>')
        parts.append('</ul>')

        if tasks['items']:
            c = tasks['counts']
            parts.append(
                f"<h4>Tasks ({tasks['total']} · {c['done']} completed, {c['in_progress']} in progress, {c['todo']} planned)</h4><ul>"
            )
            for t in tasks['items'][:40]:
                icon = {'done': '✓', 'in_progress': '◷', 'todo': '○'}.get(t['status'], '○')
                parts.append(f"<li>{icon} <b>{escape(t['title'])}</b> <span>({escape(t['day'])})</span>")
                if t.get('details', '').strip():
                    parts.append('<br>' + escape(t['details'].strip()[:260]).replace('\n', '<br>'))
                parts.append('</li>')
            parts.append('</ul>')

        if meetings['items']:
            parts.append(f"<h4>Meetings ({meetings['total']} · {format_duration_human(meetings['total_minutes'] * 60)})</h4><ul>")
            for m in meetings['items'][:25]:
                plat = str(m.get('platform', 'meeting')).replace('_', ' ').title()
                parts.append(
                    f"<li><b>{escape(m['title'])}</b> · {escape(plat)} · "
                    f"{escape(m['day'])} {escape(str(m.get('start_time', '')))} ({int(m.get('duration_min', 30))}m)</li>"
                )
            parts.append('</ul>')

        if notes['items']:
            parts.append(f"<h4>Notes ({notes['total']})</h4><ul>")
            for n in notes['items'][:20]:
                snip = f"<br>{escape(n['snippet'])}" if n.get('snippet') else ''
                parts.append(f"<li><b>{escape(n['title'])}</b> ({escape(n['updated_day'])}){snip}</li>")
            parts.append('</ul>')

        if schedules['items']:
            parts.append(f"<h4>Scheduler &amp; Reminders ({schedules['total']})</h4><ul>")
            for s in schedules['items'][:20]:
                parts.append(f"<li><b>{escape(s['title'])}</b> · {escape(s['day'])} ({escape(s['state'])})</li>")
            parts.append('</ul>')

        if tracer.get('top_apps'):
            parts.append(
                f"<h4>Active Window Focus ({escape(format_duration_human(tracer['total_active_seconds']))})</h4><ul>"
            )
            for app in tracer['top_apps']:
                parts.append(
                    f"<li><b>{escape(app['app_name'])}</b> ({escape(app['category'])}) — "
                    f"{escape(format_duration_human(app['active_seconds']))} · {app['share_percent']}%</li>"
                )
            parts.append('</ul>')

        if assistant['items']:
            parts.append(f"<h4>Assistant Logs ({assistant['total']})</h4><ul>")
            for a in assistant['items'][:10]:
                parts.append(f"<li><b>{escape(a['day'])}</b>: {escape(a['request'])}</li>")
            parts.append('</ul>')

        return ''.join(parts)
