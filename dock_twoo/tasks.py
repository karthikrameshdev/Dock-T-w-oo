"""Persistent dated work log and notes shared by the Tasks/Notes drawers, Summary engine, and voice agent."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import date, datetime, timedelta
import json
from pathlib import Path
import sqlite3
import threading
import time
from typing import Any, Dict, List, Optional
import uuid


def day(value=None) -> str:
    return date.fromisoformat(value).isoformat() if value else datetime.now().astimezone().date().isoformat()


def _normalize_json_list(value, *, max_items: int = 50) -> list:
    if value is None:
        return []
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
            if isinstance(parsed, list):
                return parsed[:max_items]
        except ValueError:
            return [part.strip() for part in value.split(',') if part.strip()][:max_items]
    if isinstance(value, (list, tuple)):
        return list(value)[:max_items]
    return []


def _hydrate_task(row) -> Dict[str, Any]:
    item = dict(row)
    for field in ('tags', 'links'):
        raw = item.get(field)
        if isinstance(raw, str):
            try:
                parsed = json.loads(raw)
                item[field] = parsed if isinstance(parsed, list) else []
            except ValueError:
                item[field] = []
        elif not isinstance(raw, list):
            item[field] = []
    return item


class TaskStore:
    def __init__(self, root=None):
        if root is None:
            from dock_twoo.config import ConfigManager
            root = ConfigManager().config.get_storage_path() / 'tasks'
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = self.root / 'tasks.sqlite3'
        with self._connect() as db:
            db.execute(
                'CREATE TABLE IF NOT EXISTS tasks ('
                'id TEXT PRIMARY KEY, day TEXT NOT NULL, title TEXT NOT NULL, '
                'details TEXT NOT NULL, status TEXT NOT NULL, created TEXT NOT NULL, '
                'updated TEXT NOT NULL, deleted_at TEXT, tags TEXT DEFAULT "[]", links TEXT DEFAULT "[]")'
            )
            for col_sql in (
                'ALTER TABLE tasks ADD COLUMN deleted_at TEXT',
                'ALTER TABLE tasks ADD COLUMN tags TEXT DEFAULT "[]"',
                'ALTER TABLE tasks ADD COLUMN links TEXT DEFAULT "[]"',
            ):
                try:
                    db.execute(col_sql)
                except sqlite3.OperationalError:
                    pass
            db.execute('CREATE INDEX IF NOT EXISTS tasks_day ON tasks(day)')
            db.execute('CREATE INDEX IF NOT EXISTS tasks_deleted ON tasks(deleted_at)')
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

    def purge_expired(self, days=30):
        """Hard-delete tasks that have been in soft-delete state for more than specified days."""
        cutoff = (datetime.now().astimezone() - timedelta(days=days)).isoformat()
        with self._connect() as db:
            db.execute('DELETE FROM tasks WHERE deleted_at IS NOT NULL AND deleted_at < ?', (cutoff,))

    def add(self, title, details='', date=None, status='done', *, tags=None, links=None):
        title = title.strip()
        date = day(date)
        if not title or len(title) > 1000 or len(details) > 16000:
            raise ValueError('Enter a task title and reasonably sized details.')
        if status not in ('todo', 'in_progress', 'done'):
            raise ValueError('Choose todo, in_progress or done.')
        tags_json = json.dumps([str(t).strip()[:60] for t in _normalize_json_list(tags) if str(t).strip()], ensure_ascii=False)
        links_json = json.dumps(_normalize_json_list(links), ensure_ascii=False)
        now = datetime.now().astimezone().isoformat()
        with self._connect() as db:
            existing = db.execute(
                'SELECT * FROM tasks WHERE day=? AND lower(title)=lower(?) AND deleted_at IS NULL',
                (date, title),
            ).fetchone()
            if existing:
                hydrated = _hydrate_task(existing)
                # Merge any newly supplied links/details if existing had none
                if links and not hydrated.get('links'):
                    merged_links = json.dumps(_normalize_json_list(links), ensure_ascii=False)
                    db.execute('UPDATE tasks SET links=?, updated=? WHERE id=?', (merged_links, now, hydrated['id']))
                    hydrated['links'] = _normalize_json_list(links)
                return {**hydrated, 'duplicate': True}
            ident = uuid.uuid4().hex
            db.execute(
                'INSERT INTO tasks (id, day, title, details, status, created, updated, deleted_at, tags, links) '
                'VALUES(?,?,?,?,?,?,?,NULL,?,?)',
                (ident, date, title, details, status, now, now, tags_json, links_json),
            )
            return _hydrate_task(db.execute('SELECT * FROM tasks WHERE id=?', (ident,)).fetchone())

    def list(self, date=None, start=None, end=None, query='', offset=0, status=None, include_deleted=False):
        clauses = []
        params = []
        if not include_deleted:
            clauses.append('deleted_at IS NULL')
        if start and end and day(start) > day(end):
            raise ValueError('The From date must be on or before the To date.')
        if status not in (None, '', 'todo', 'in_progress', 'done'):
            raise ValueError('Choose a valid task status.')
        for key, value, op in [('day', date, '='), ('day', start, '>='), ('day', end, '<=')]:
            if value:
                clauses.append(f'{key}{op}?')
                params.append(day(value))
        if status:
            clauses.append('status=?')
            params.append(status)
        if query:
            escaped = str(query).replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')
            clauses.append("(title LIKE ? ESCAPE '\\' OR details LIKE ? ESCAPE '\\' OR tags LIKE ? ESCAPE '\\')")
            params.extend(['%' + escaped + '%'] * 3)
        where = ' WHERE ' + ' AND '.join(clauses) if clauses else ''
        offset = max(0, int(offset))
        with self._connect() as db:
            counts = {key: 0 for key in ('todo', 'in_progress', 'done')}
            for row in db.execute('SELECT status,count(*) count FROM tasks' + where + ' GROUP BY status', params):
                if row['status'] in counts:
                    counts[row['status']] = row['count']
            rows = db.execute(
                'SELECT * FROM tasks' + where + ' ORDER BY day DESC,created,id LIMIT 101 OFFSET ?',
                params + [offset],
            ).fetchall()
            return {
                'tasks': [_hydrate_task(row) for row in rows[:100]],
                'next_offset': offset + 100 if len(rows) > 100 else None,
                'total': sum(counts.values()),
                'counts': counts,
            }

    def get(self, id):
        with self._connect() as db:
            row = db.execute('SELECT * FROM tasks WHERE id=?', (id,)).fetchone()
            if row is None:
                raise ValueError('The task was not found.')
            return _hydrate_task(row)

    def update(self, id, **changes):
        allowed = {key: value for key, value in changes.items() if key in ('title', 'details', 'status', 'day', 'tags', 'links')}
        if not allowed:
            raise ValueError('No task changes were supplied.')
        if 'day' in allowed:
            allowed['day'] = day(allowed['day'])
        if allowed.get('status', 'todo') not in ('todo', 'in_progress', 'done'):
            raise ValueError('Invalid task status.')
        if 'title' in allowed and not str(allowed['title']).strip():
            raise ValueError('Task title cannot be empty.')
        if 'title' in allowed:
            allowed['title'] = str(allowed['title']).strip()
            if len(allowed['title']) > 1000:
                raise ValueError('Use at most 1,000 characters for a task title.')
        if 'details' in allowed and len(allowed['details']) > 16000:
            raise ValueError('Use at most 16,000 characters for task details.')
        if 'tags' in allowed:
            allowed['tags'] = json.dumps([str(t).strip()[:60] for t in _normalize_json_list(allowed['tags']) if str(t).strip()], ensure_ascii=False)
        if 'links' in allowed:
            allowed['links'] = json.dumps(_normalize_json_list(allowed['links']), ensure_ascii=False)
        allowed['updated'] = datetime.now().astimezone().isoformat()
        with self._connect() as db:
            cursor = db.execute(
                'UPDATE tasks SET ' + ','.join(key + '=?' for key in allowed) + ' WHERE id=?',
                list(allowed.values()) + [id],
            )
            if not cursor.rowcount:
                raise ValueError('The task was not found.')
            return _hydrate_task(db.execute('SELECT * FROM tasks WHERE id=?', (id,)).fetchone())

    def delete(self, id, soft=True):
        """Soft-delete by default with 30-day recovery; or hard-delete."""
        self.purge_expired(days=30)
        now = datetime.now().astimezone().isoformat()
        with self._connect() as db:
            if soft:
                cursor = db.execute('UPDATE tasks SET deleted_at=? WHERE id=? AND deleted_at IS NULL', (now, id))
                if not cursor.rowcount:
                    row = db.execute('SELECT * FROM tasks WHERE id=?', (id,)).fetchone()
                    if row is None:
                        raise ValueError('The task was not found.')
                    return _hydrate_task(row)
                return _hydrate_task(db.execute('SELECT * FROM tasks WHERE id=?', (id,)).fetchone())
            else:
                cursor = db.execute('DELETE FROM tasks WHERE id=?', (id,))
                if not cursor.rowcount:
                    raise ValueError('The task was not found.')
                return {'id': id, 'deleted': True, 'hard': True}

    def restore(self, id):
        """Restore a soft-deleted task."""
        with self._connect() as db:
            cursor = db.execute('UPDATE tasks SET deleted_at=NULL WHERE id=?', (id,))
            if not cursor.rowcount:
                raise ValueError('The task was not found.')
            return _hydrate_task(db.execute('SELECT * FROM tasks WHERE id=?', (id,)).fetchone())


class NotesService:
    """Fast, atomic JSON notes service with mtime caching, date-range queries, links, and 30-day trash."""

    _file_cache: Dict[str, tuple[int, int, Dict[str, Any]]] = {}
    _cache_lock = threading.Lock()

    def __init__(self, root=None):
        if root is None:
            from dock_twoo.config import ConfigManager
            root = ConfigManager().config.get_notes_dir()
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.trash = self.root / '.trash'
        self.trash.mkdir(parents=True, exist_ok=True)
        self.purge_expired(days=30)

    def _read_note_cached(self, path: Path, is_trash: bool = False) -> Optional[Dict[str, Any]]:
        try:
            st = path.stat()
            key = str(path)
            with self._cache_lock:
                cached = self._file_cache.get(key)
                if cached and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
                    data = dict(cached[2])
                else:
                    data = json.loads(path.read_text(encoding='utf-8'))
                    if len(self._file_cache) > 1024:
                        self._file_cache.clear()
                    self._file_cache[key] = (st.st_mtime_ns, st.st_size, dict(data))
            data['id'] = path.stem
            if 'updated_at' not in data:
                data['updated_at'] = st.st_mtime
            if 'created_at' not in data:
                data['created_at'] = getattr(st, 'st_birthtime', st.st_ctime)
            data['tags'] = _normalize_json_list(data.get('tags'))
            data['links'] = _normalize_json_list(data.get('links'))
            data['deleted'] = bool(is_trash or data.get('deleted_at'))
            return data
        except (ValueError, OSError, TypeError):
            return None

    def _invalidate_cache(self, path: Path) -> None:
        with self._cache_lock:
            self._file_cache.pop(str(path), None)

    def _promote_in_state(self, note_id: str) -> None:
        state_file = self.root / '.state.json'
        try:
            state = json.loads(state_file.read_text(encoding='utf-8')) if state_file.exists() else {}
            if not isinstance(state, dict):
                state = {}
            order = [nid for nid in state.get('manual_order', []) if isinstance(nid, str) and nid != note_id]
            state['manual_order'] = [note_id] + order
            tmp = state_file.with_suffix('.json.tmp')
            tmp.write_text(json.dumps(state, indent=2), encoding='utf-8')
            tmp.replace(state_file)
        except Exception:
            pass

    def purge_expired(self, days=30):
        """Permanently delete trash notes older than 30 days."""
        cutoff = time.time() - (days * 86400)
        for path in self.trash.glob('*.json'):
            try:
                data = json.loads(path.read_text(encoding='utf-8'))
                deleted_at = data.get('deleted_at', path.stat().st_mtime)
                if deleted_at < cutoff:
                    path.unlink(missing_ok=True)
                    self._invalidate_cache(path)
            except Exception:
                pass

    @staticmethod
    def _note_local_days(note: Dict[str, Any]) -> tuple[str, str]:
        created_ts = float(note.get('created_at') or note.get('updated_at') or 0)
        updated_ts = float(note.get('updated_at') or created_ts or 0)
        tz = datetime.now().astimezone().tzinfo
        c_day = datetime.fromtimestamp(created_ts, tz).date().isoformat() if created_ts > 0 else ''
        u_day = datetime.fromtimestamp(updated_ts, tz).date().isoformat() if updated_ts > 0 else c_day
        return c_day, u_day

    def list(self, query='', include_deleted=False, *, date=None, start=None, end=None, limit=100):
        notes: List[Dict[str, Any]] = []
        source_dirs = [(self.root, False)]
        if include_deleted:
            source_dirs.append((self.trash, True))
        target_day = day(date) if date else None
        start_day = day(start) if start else None
        end_day = day(end) if end else None
        if start_day and end_day and start_day > end_day:
            raise ValueError('The From date must be on or before the To date.')
        q_fold = str(query or '').casefold()

        for folder, is_trash in source_dirs:
            for path in folder.glob('*.json'):
                if path.name.startswith('.'):
                    continue
                data = self._read_note_cached(path, is_trash=is_trash)
                if data is None:
                    continue
                if not include_deleted and data['deleted']:
                    continue
                if target_day or start_day or end_day:
                    c_day, u_day = self._note_local_days(data)
                    if target_day and target_day not in (c_day, u_day):
                        continue
                    if start_day and max(c_day, u_day) < start_day:
                        continue
                    if end_day and min(c_day or u_day, u_day) > end_day and u_day > end_day:
                        continue
                haystack = (data.get('title', '') + ' ' + data.get('body', '') + ' ' + ' '.join(map(str, data.get('tags', [])))).casefold()
                if q_fold and q_fold not in haystack:
                    continue
                notes.append(data)

        notes.sort(key=lambda item: (float(item.get('updated_at') or 0), item.get('id', '')), reverse=True)
        max_items = max(1, int(limit))
        return {'notes': notes[:max_items], 'total': len(notes), 'truncated': len(notes) > max_items}

    def get(self, id):
        path = self.root / f'{id}.json'
        if not path.exists():
            trash_path = self.trash / f'{id}.json'
            if trash_path.exists():
                data = self._read_note_cached(trash_path, is_trash=True)
                if data is not None:
                    return data
            raise ValueError('The note was not found.')
        data = self._read_note_cached(path, is_trash=False)
        if data is None:
            raise ValueError('The note could not be read.')
        return data

    def add(self, title, body, *, tags=None, links=None, note_id=None):
        title = title.strip() or 'Voice note'
        body = body.strip()
        if not note_id:
            for note in self.list(limit=500)['notes']:
                if note.get('title') == title and note.get('body') == body:
                    return {**note, 'duplicate': True}
        ident = note_id or uuid.uuid4().hex
        now = time.time()
        data: Dict[str, Any] = {'title': title, 'body': body, 'created_at': now, 'updated_at': now}
        if tags:
            data['tags'] = [str(t).strip()[:60] for t in _normalize_json_list(tags) if str(t).strip()]
        if links:
            data['links'] = _normalize_json_list(links)
        path = self.root / f'{ident}.json'
        temporary = path.with_suffix('.tmp')
        temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
        temporary.replace(path)
        self._invalidate_cache(path)
        self._promote_in_state(ident)
        return {'id': ident, 'tags': data.get('tags', []), 'links': data.get('links', []), **data}

    def update(self, id, title=None, body=None, *, tags=None, links=None):
        path = self.root / f'{id}.json'
        if not path.exists():
            raise ValueError('The note was not found.')
        data = json.loads(path.read_text(encoding='utf-8'))
        if title is not None:
            data['title'] = str(title).strip()
        if body is not None:
            data['body'] = str(body).strip()
        if tags is not None:
            data['tags'] = [str(t).strip()[:60] for t in _normalize_json_list(tags) if str(t).strip()]
        if links is not None:
            data['links'] = _normalize_json_list(links)
        data['updated_at'] = time.time()
        temporary = path.with_suffix('.tmp')
        temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
        temporary.replace(path)
        self._invalidate_cache(path)
        self._promote_in_state(id)
        return {'id': id, 'tags': data.get('tags', []), 'links': data.get('links', []), **data}

    def delete(self, id, soft=True):
        """Soft-delete note into .trash with 30-day recovery; or hard-delete."""
        self.purge_expired(days=30)
        path = self.root / f'{id}.json'
        trash_path = self.trash / f'{id}.json'
        if not path.exists() and not trash_path.exists():
            raise ValueError('The note was not found.')
        if not path.exists() and trash_path.exists():
            if not soft:
                trash_path.unlink(missing_ok=True)
                self._invalidate_cache(trash_path)
                return {'id': id, 'deleted': True, 'hard': True}
            data = json.loads(trash_path.read_text(encoding='utf-8'))
            return {'id': id, **data, 'deleted': True}
        if soft:
            data = json.loads(path.read_text(encoding='utf-8'))
            data['deleted_at'] = time.time()
            temp = trash_path.with_suffix('.tmp')
            temp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
            temp.replace(trash_path)
            path.unlink(missing_ok=True)
            self._invalidate_cache(path)
            self._invalidate_cache(trash_path)
            return {'id': id, **data, 'deleted': True}
        else:
            path.unlink(missing_ok=True)
            self._invalidate_cache(path)
            return {'id': id, 'deleted': True, 'hard': True}

    def restore(self, id):
        """Restore note from .trash."""
        trash_path = self.trash / f'{id}.json'
        if not trash_path.exists():
            path = self.root / f'{id}.json'
            if path.exists():
                return self.get(id)
            raise ValueError('The note was not found in trash.')
        data = json.loads(trash_path.read_text(encoding='utf-8'))
        data.pop('deleted_at', None)
        path = self.root / f'{id}.json'
        temp = path.with_suffix('.tmp')
        temp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
        temp.replace(path)
        trash_path.unlink(missing_ok=True)
        self._invalidate_cache(path)
        self._invalidate_cache(trash_path)
        self._promote_in_state(id)
        return {'id': id, **data}
