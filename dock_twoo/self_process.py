"""Unified Self-Process Management Hub for Dock T(w)oo.

Connects Tasks, Notes, Scheduler, Meetings, Vault metadata (zero-secret exposure),
and Active Window context into one cohesive workflow engine — powering proactive
real-time companion requests such as:
  "Tomorrow I have to work on this, get me that."
"""

from __future__ import annotations

from datetime import date, datetime, time as dt_time, timedelta
from pathlib import Path
import re
from typing import Any, Dict, List, Optional


DEICTIC_RE = re.compile(
    r'\b(?:this(?:\s+(?:one|project|file|doc|document|page|repo|issue|ticket|task|app|window|feature|bug))?|'
    r'current\s+(?:window|page|doc|document|project|app|file)|what\s+i(?:\s+am|\'m)\s+(?:working\s+on|looking\s+at|viewing))\b',
    re.I,
)


class SelfProcessHub:
    """Coordinates cross-store linking, context gathering, and proactive work preparation."""

    def __init__(self, storage_root: Optional[Path] = None):
        if storage_root is None:
            from dock_twoo.config import ConfigManager
            storage_root = ConfigManager().config.get_storage_path()
        self.root = Path(storage_root).expanduser().resolve()

    @property
    def tasks(self):
        from dock_twoo.tasks import TaskStore
        return TaskStore(self.root / 'tasks')

    @property
    def notes(self):
        from dock_twoo.tasks import NotesService
        return NotesService(self.root / 'notes')

    @property
    def scheduler(self):
        from dock_twoo.scheduler import ScheduleStore
        return ScheduleStore(self.root / 'scheduler')

    def safe_vault_references(self, query: str) -> List[Dict[str, str]]:
        """Search Vault item titles/origins ONLY — passwords and custom secret values are never exposed."""
        q = (query or '').strip().casefold()
        if not q or len(q) < 2:
            return []
        vault_dir = self.root / 'vault'
        if not (vault_dir / 'vault.enc').exists():
            return []
        try:
            from dock_twoo.vault.storage import VaultStorageManager
            store = VaultStorageManager(data_dir=vault_dir).load_vault()
            tokens = [tok for tok in re.findall(r'[a-z0-9]{3,}', q) if tok not in {'the', 'for', 'and', 'with', 'get', 'work', 'tomorrow', 'today'}]
            matches = []
            for item in store.items:
                if item.origin == 'system' and 'master guide' in item.title.lower():
                    continue
                haystack = f'{item.title} {item.origin}'.casefold()
                if q in haystack or any(tok in haystack for tok in tokens):
                    matches.append({
                        'id': item.id,
                        'title': item.title,
                        'username_hint': item.username[:2] + '***' if len(item.username) > 2 else ('set' if item.username else ''),
                        'origin': item.origin,
                    })
            return matches[:5]
        except Exception:
            return []

    def gather_related_context(self, query: str, *, active_context: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Search local Notes, Tasks, Meetings, Reminders, and Vault titles for matching context."""
        raw_q = (query or '').strip()
        keywords = [
            w for w in re.findall(r'[A-Za-z0-9]{3,}', raw_q)
            if w.lower() not in {
                'tomorrow', 'today', 'yesterday', 'work', 'working', 'have', 'need',
                'get', 'give', 'prepare', 'fetch', 'bring', 'find', 'this', 'that',
                'those', 'everything', 'related', 'notes', 'tasks', 'details', 'context',
                'from', 'with', 'about', 'for', 'and', 'the', 'please', 'py', 'ts', 'js', 'md',
            }
        ]
        # Deduplicate while preserving order
        keywords = list(dict.fromkeys(keywords))
        search_terms = [raw_q] if (raw_q and len(keywords) <= 1 and ' ' not in raw_q and '_' not in raw_q) else keywords[:5]
        if not search_terms and active_context:
            title = str(active_context.get('window_title') or active_context.get('app_name') or '').strip()
            if title:
                search_terms = list(dict.fromkeys(re.findall(r'[A-Za-z0-9]{3,}', title)))[:4]

        matched_notes: Dict[str, Dict[str, Any]] = {}
        matched_tasks: Dict[str, Dict[str, Any]] = {}
        matched_meetings: Dict[str, Dict[str, Any]] = {}

        notes_svc = self.notes
        tasks_store = self.tasks

        for term in (search_terms or ['']):
            if not term:
                continue
            for n in notes_svc.list(query=term, limit=8)['notes']:
                if n.get('id') != 'welcome':
                    matched_notes[n['id']] = n
            for t in tasks_store.list(query=term)['tasks'][:8]:
                matched_tasks[t['id']] = t
            meetings_db = self.root / 'meetings' / 'meetings.sqlite3'
            if meetings_db.exists():
                try:
                    from dock_twoo.meetings import MeetingStore
                    for m in MeetingStore(self.root / 'meetings').list(query=term)['meetings'][:5]:
                        matched_meetings[m['id']] = m
                except Exception:
                    pass

        vault_refs = self.safe_vault_references(' '.join(search_terms))
        return {
            'keywords': keywords,
            'notes': list(matched_notes.values())[:6],
            'tasks': list(matched_tasks.values())[:6],
            'meetings': list(matched_meetings.values())[:5],
            'vault_refs': vault_refs,
        }

    def resolve_topic_with_context(self, topic: str, active_context: Optional[Dict[str, Any]] = None) -> str:
        """Replace deictic references ('this', 'current window') with actual foreground workspace context."""
        cleaned = (topic or '').strip(' .,;:-')
        if not active_context:
            return cleaned or 'Planned work session'
        win = str(active_context.get('window_title') or '').strip()
        app = str(active_context.get('app_name') or '').strip()
        doc = str(active_context.get('document') or '').strip()
        selected = str(active_context.get('selected_text') or '').strip()
        context_label = ''
        if win and app and app.lower() not in win.lower():
            context_label = f'{win} ({app})'
        elif win:
            context_label = win
        elif app:
            context_label = app
        if doc and doc not in context_label:
            doc_name = Path(doc).name if '/' in doc or '\\' in doc else doc
            if doc_name and len(doc_name) <= 80:
                context_label = f'{context_label} — {doc_name}'.strip(' —')
        if not cleaned or DEICTIC_RE.fullmatch(cleaned):
            if context_label:
                return context_label[:240]
            if selected:
                return selected.splitlines()[0][:120]
            return 'Active workspace task'
        if DEICTIC_RE.search(cleaned) and context_label:
            return DEICTIC_RE.sub(context_label, cleaned, count=1)[:240]
        return cleaned

    def prepare_work_item(
        self,
        topic: str,
        *,
        target_date: Optional[str] = None,
        reminder_when: Optional[str] = None,
        gather_query: Optional[str] = None,
        active_context: Optional[Dict[str, Any]] = None,
        character_id: str = 'default',
        create_reminder: bool = True,
    ) -> Dict[str, Any]:
        """Execute a unified proactive companion workflow:
        1. Resolve deictic 'this' against active desktop window/selection.
        2. Gather related Notes, prior Tasks, Meetings, and safe Vault entry names ('get me that').
        3. Compile a linked Preparation Brief Note in Notes.
        4. Create the dated Task (`status='todo'` for future/today plan) linked to the Prep Note.
        5. Schedule a timely Reminder in Scheduler linked to the Task.
        """
        now_dt = datetime.now().astimezone()
        today = now_dt.date()
        work_day_iso = date.fromisoformat(target_date).isoformat() if target_date else (today + timedelta(days=1)).isoformat()
        work_day = date.fromisoformat(work_day_iso)

        resolved_title = self.resolve_topic_with_context(topic, active_context)
        lookup_query = (gather_query or '').strip()
        if not lookup_query or lookup_query.lower() in {'that', 'it', 'those', 'this', 'context', 'everything', 'the details', 'details'}:
            lookup_query = resolved_title

        gathered = self.gather_related_context(lookup_query, active_context=active_context)

        # Build rich Preparation Brief Note
        brief_lines = [
            f'# Prep Brief: {resolved_title}',
            f'- **Scheduled Work Date:** {work_day_iso}',
        ]
        if active_context and (active_context.get('app_name') or active_context.get('window_title')):
            ctx_parts = [p for p in (active_context.get('app_name'), active_context.get('window_title')) if p]
            brief_lines.append(f"- **Captured From Active Workspace:** {' · '.join(ctx_parts)}")
            if active_context.get('document'):
                brief_lines.append(f"- **Document / URL:** `{active_context['document']}`")
            if active_context.get('selected_text'):
                excerpt = ' '.join(str(active_context['selected_text']).split())[:400]
                brief_lines.append(f'- **Selected Excerpt:** "{excerpt}"')
        brief_lines.append('')

        if gathered['tasks']:
            brief_lines.append('## Related Prior Tasks')
            for t in gathered['tasks']:
                brief_lines.append(f"- [{t['day']}] **{t['title']}** ({t['status']})")
                if t.get('details', '').strip():
                    brief_lines.append(f"  - {t['details'].strip()[:200]}")
            brief_lines.append('')

        if gathered['notes']:
            brief_lines.append('## Gathered Notes & Context')
            for n in gathered['notes']:
                snippet = ' '.join(str(n.get('body', '')).split())[:240]
                brief_lines.append(f"- **{n.get('title', 'Note')}**: {snippet}")
            brief_lines.append('')

        if gathered['meetings']:
            brief_lines.append('## Related Meetings')
            for m in gathered['meetings']:
                plat = str(m.get('platform', 'meeting')).replace('_', ' ').title()
                brief_lines.append(f"- **{m['day']} {m.get('start_time', '')}** · {m['title']} ({plat})")
            brief_lines.append('')

        if gathered['vault_refs']:
            brief_lines.append('## Matching Vault Credentials (Ready in Vault)')
            for v in gathered['vault_refs']:
                brief_lines.append(f"- **{v['title']}** _(unlock Vault drawer to copy securely)_")
            brief_lines.append('')

        brief_lines.extend([
            '## Next Steps Checklist',
            f'- [ ] Complete: {resolved_title}',
            '- [ ] Update status in Tasks when done',
        ])

        prep_note = self.notes.add(
            title=f'Prep · {resolved_title}'[:180],
            body='\n'.join(brief_lines),
            tags=['prep', work_day_iso],
        )

        task_links = [{'kind': 'note', 'target': prep_note['id'], 'label': prep_note['title']}]
        if active_context and active_context.get('document'):
            task_links.append({'kind': 'document', 'target': str(active_context['document']), 'label': 'Source Document'})

        detail_summary_parts = [f"Prep brief saved in Notes: {prep_note['title']}."]
        if gathered['notes']:
            detail_summary_parts.append(f"Linked {len(gathered['notes'])} related {'note' if len(gathered['notes']) == 1 else 'notes'}.")
        if gathered['tasks']:
            detail_summary_parts.append(f"Referenced {len(gathered['tasks'])} prior {'task' if len(gathered['tasks']) == 1 else 'tasks'}.")
        if gathered['meetings']:
            detail_summary_parts.append(f"Matched {len(gathered['meetings'])} {'meeting' if len(gathered['meetings']) == 1 else 'meetings'}.")
        if gathered['vault_refs']:
            detail_summary_parts.append(f"Found Vault entry: {', '.join(v['title'] for v in gathered['vault_refs'])}.")

        task_status = 'todo' if work_day >= today else 'done'
        created_task = self.tasks.add(
            title=resolved_title,
            details=' '.join(detail_summary_parts),
            date=work_day_iso,
            status=task_status,
            tags=['companion', 'planned'],
            links=task_links,
        )

        # Back-link the prep note to the created task
        try:
            self.notes.update(
                prep_note['id'],
                links=[{'kind': 'task', 'target': created_task['id'], 'label': created_task['title']}],
            )
        except Exception:
            pass

        reminder = None
        if create_reminder:
            when_iso = reminder_when
            if not when_iso:
                if work_day > today:
                    when_dt = datetime.combine(work_day, dt_time(9, 0))
                else:
                    candidate = (now_dt + timedelta(hours=1)).replace(second=0, microsecond=0)
                    if candidate.date() > today:
                        when_dt = candidate.replace(tzinfo=None)
                    else:
                        when_dt = candidate.replace(tzinfo=None)
                when_iso = when_dt.strftime('%Y-%m-%dT%H:%M')
            try:
                reminder = self.scheduler.add(
                    title=f'Work on: {resolved_title}',
                    when=when_iso,
                    repeat='once',
                    character_id=character_id,
                    linked_type='task',
                    linked_id=created_task['id'],
                )
            except ValueError:
                reminder = None

        found_counts = []
        if gathered['notes']:
            found_counts.append(f"{len(gathered['notes'])} related {'note' if len(gathered['notes']) == 1 else 'notes'}")
        if gathered['tasks']:
            found_counts.append(f"{len(gathered['tasks'])} prior {'task' if len(gathered['tasks']) == 1 else 'tasks'}")
        if gathered['meetings']:
            found_counts.append(f"{len(gathered['meetings'])} {'meeting' if len(gathered['meetings']) == 1 else 'meetings'}")
        if gathered['vault_refs']:
            found_counts.append(f"{len(gathered['vault_refs'])} Vault credential {'reference' if len(gathered['vault_refs']) == 1 else 'references'}")

        day_word = 'tomorrow' if work_day == today + timedelta(days=1) else ('today' if work_day == today else f"on {work_day.strftime('%d %b')}")
        gathered_phrase = (
            f" I gathered {' and '.join(found_counts)} into a linked prep brief in Notes."
            if found_counts
            else ' I created a linked preparation brief in Notes ready for you.'
        )
        reminder_phrase = ''
        if reminder:
            rem_time = reminder['local_start'][11:16]
            reminder_phrase = f' I also set a reminder at {rem_time}.'

        spoken = f"All set — I added '{resolved_title}' to your Tasks for {day_word}.{gathered_phrase}{reminder_phrase}"

        return {
            'task': created_task,
            'prep_note': prep_note,
            'reminder': reminder,
            'gathered': {
                'notes_count': len(gathered['notes']),
                'tasks_count': len(gathered['tasks']),
                'meetings_count': len(gathered['meetings']),
                'vault_refs': gathered['vault_refs'],
            },
            'spoken_reply': spoken,
        }

    def unified_search(self, query: str) -> Dict[str, Any]:
        """Search across Tasks, Notes, Scheduler, Meetings, and safe Vault titles in one call."""
        q = (query or '').strip()
        tasks_res = self.tasks.list(query=q)['tasks'][:20]
        notes_res = [n for n in self.notes.list(query=q, limit=20)['notes'] if n.get('id') != 'welcome']
        sched_res = [r for r in self.scheduler.list() if not q or q.casefold() in r.get('title', '').casefold()][:20]
        meetings_res = []
        if (self.root / 'meetings' / 'meetings.sqlite3').exists():
            try:
                from dock_twoo.meetings import MeetingStore
                meetings_res = MeetingStore(self.root / 'meetings').list(query=q)['meetings'][:20]
            except Exception:
                meetings_res = []
        return {
            'query': q,
            'tasks': tasks_res,
            'notes': notes_res,
            'reminders': sched_res,
            'meetings': meetings_res,
            'vault_refs': self.safe_vault_references(q),
        }
