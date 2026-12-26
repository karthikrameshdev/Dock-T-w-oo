"""Real-Time Companion Intent Router for Dock T(w)oo.

Provides sub-20ms execution for proactive self-process management, cross-workspace
summaries, active-window system tracing, date-wise meeting management, and
real-time multi-voice translation — working seamlessly alongside the Cloud Agent.
"""

from __future__ import annotations

from datetime import date, datetime, time as dt_time, timedelta
from pathlib import Path
import re
from typing import Any, Dict, Optional

from dock_twoo.brain.voice_intelligence import SUPPORTED_LANGUAGES, get_voice_translator


LANGUAGE_ALIASES: Dict[str, str] = {
    'english': 'en', 'en': 'en',
    'spanish': 'es', 'español': 'es', 'espanol': 'es', 'es': 'es',
    'french': 'fr', 'français': 'fr', 'francais': 'fr', 'fr': 'fr',
    'german': 'de', 'deutsch': 'de', 'de': 'de',
    'hindi': 'hi', 'hi': 'hi',
    'arabic': 'ar', 'ar': 'ar',
    'japanese': 'ja', 'ja': 'ja',
    'chinese': 'zh', 'mandarin': 'zh', 'zh': 'zh',
    'portuguese': 'pt', 'pt': 'pt',
    'italian': 'it', 'it': 'it',
    'korean': 'ko', 'ko': 'ko',
}

WEEKDAYS = {
    'monday': 0, 'tuesday': 1, 'wednesday': 2, 'thursday': 3,
    'friday': 4, 'saturday': 5, 'sunday': 6,
}


def resolve_active_desktop_context(manager=None) -> Dict[str, Any]:
    """Gather the remembered frontmost external app, window title, document, and selection in <5ms."""
    base_mgr = getattr(manager, 'base', manager)
    ctx: Dict[str, Any] = {}
    reader = getattr(base_mgr, 'reader', None)
    backend = getattr(reader, 'backend', None)
    target = getattr(backend, 'last_target', None)
    if target is not None:
        ctx['window_title'] = getattr(target, 'title', '') or ''
        ctx['document'] = getattr(target, 'document', '') or ''
        ctx['pid'] = getattr(target, 'pid', 0)
    try:
        from dock_twoo.tracer import get_system_tracer, probe_active_window
        sample = get_system_tracer().current_sample
        if sample is None or not sample.is_active:
            import os
            if 'PYTEST_CURRENT_TEST' not in os.environ:
                sample = probe_active_window()
        if sample and sample.is_active and not sample.is_minimized and not sample.is_background:
            ctx['app_name'] = sample.app_name
            if sample.window_title:
                ctx['window_title'] = sample.window_title
            if sample.document:
                ctx['document'] = sample.document
    except Exception:
        pass
    return ctx


def _parse_relative_day(phrase: str, today: Optional[date] = None) -> str:
    ref = today or datetime.now().astimezone().date()
    low = (phrase or '').strip().lower()
    if 'day after tomorrow' in low:
        return (ref + timedelta(days=2)).isoformat()
    if 'tomorrow' in low:
        return (ref + timedelta(days=1)).isoformat()
    if 'yesterday' in low:
        return (ref - timedelta(days=1)).isoformat()
    if 'today' in low or 'tonight' in low:
        return ref.isoformat()
    for name, wd in WEEKDAYS.items():
        if re.search(rf'\b{name}\b', low):
            days_ahead = (wd - ref.weekday()) % 7
            if days_ahead == 0:
                days_ahead = 7
            return (ref + timedelta(days=days_ahead)).isoformat()
    iso_m = re.search(r'\b(20\d{2}-\d{2}-\d{2})\b', low)
    if iso_m:
        return date.fromisoformat(iso_m.group(1)).isoformat()
    return (ref + timedelta(days=1)).isoformat()


def _parse_spoken_time(text: str) -> Optional[str]:
    m = re.search(r'\bat\s+(\d{1,2})(?::(\d{2}))?\s*(am|pm|a\.m\.|p\.m\.)?\b', text, re.I)
    if not m:
        return None
    hour = int(m.group(1))
    minute = int(m.group(2) or 0)
    meridiem = (m.group(3) or '').lower().replace('.', '')
    if meridiem == 'pm' and hour < 12:
        hour += 12
    elif meridiem == 'am' and hour == 12:
        hour = 0
    if 0 <= hour <= 23 and 0 <= minute <= 59:
        return f'{hour:02d}:{minute:02d}'
    return None


def _emit_ui(manager, *, open_app: Optional[str] = None, changed: tuple[str, ...] = ()) -> None:
    base = getattr(manager, 'base', manager)
    if base is None:
        return

    def _deliver():
        for app_id in changed:
            if hasattr(base, 'app_data_changed'):
                base.app_data_changed.emit(app_id)
        if open_app and hasattr(base, 'app_open_requested'):
            base.app_open_requested.emit(open_app)

    if hasattr(base, 'run_on_main_thread'):
        base.run_on_main_thread(_deliver)
    else:
        _deliver()


def _storage_root_for(manager) -> Optional[Path]:
    base = getattr(manager, 'base', manager)
    store = getattr(base, 'store', None)
    data_dir = getattr(store, 'data_dir', None)
    if data_dir is not None:
        return Path(data_dir).resolve().parent
    return None


def try_companion_fast_path(
    prompt: str,
    *,
    manager=None,
    storage_root: Optional[Path] = None,
    character_id: str = 'default',
    last_pcm: bytes = b'',
):
    """Attempt instant real-time companion execution (<20ms). Returns `AgentReply` or `None`."""
    from dock_twoo.brain.agent import AgentReply

    raw = (prompt or '').strip()
    if not raw:
        return None
    text = re.sub(r'^(?:(?:hey|hello|hi|okay|ok)\s+)?(?:brain|buddy)[,:\s]+', '', raw, flags=re.I).strip()
    low = text.lower().strip(' .!?')
    root = Path(storage_root).resolve() if storage_root else _storage_root_for(manager)

    base_mgr = getattr(manager, 'base', manager)
    profile_mgr = getattr(base_mgr, 'profile_mgr', None)
    voice_dir = (root / 'voice') if root else None
    translator = get_voice_translator(profile_manager=profile_mgr, storage_dir=voice_dir)

    # 1. Live Voice Translation Mode Controls
    stop_trans = re.fullmatch(
        r'(?:please\s+)?(?:stop|disable|turn\s+off|end)\s+(?:live\s+)?(?:voice\s+)?translat(?:ion|ing|or)',
        low,
    )
    if stop_trans:
        translator.configure(enabled=False)
        _emit_ui(manager, changed=('meetings',))
        return AgentReply('Live voice translation is now turned off.', emotion='calm', gesture='nod')

    start_trans = re.match(
        r'^(?:please\s+)?(?:start|enable|turn\s+on|begin)\s+(?:live\s+|real[-\s]?time\s+)?(?:voice\s+)?translat(?:ion|ing|or)(?:\s+(?:to|into|in)\s+([a-zA-Zñç]+))?$',
        low,
    )
    if start_trans:
        lang_word = (start_trans.group(1) or 'spanish').lower()
        code = LANGUAGE_ALIASES.get(lang_word)
        if not code:
            return AgentReply(f"I don't recognize the target language {lang_word}. Try Spanish, French, German, Hindi, Japanese, or Mandarin.", emotion='concerned')
        st = translator.configure(enabled=True, target_lang=code, multi_voice_enabled=True)
        _emit_ui(manager, open_app='meetings', changed=('meetings',))
        return AgentReply(
            f"Live multi-voice translation into {st['target_lang_name']} is active. Speak naturally and I will identify each speaker and translate in real time.",
            emotion='excited',
            gesture='nod',
        )

    direct_trans = re.match(
        r'^(?:please\s+)?translate\s+["\']?(.+?)["\']?\s+(?:to|into|in)\s+([a-zA-Zñç]+)$',
        text.strip(' .!?'),
        re.I,
    )
    if direct_trans:
        phrase = direct_trans.group(1).strip()
        lang_word = direct_trans.group(2).lower()
        code = LANGUAGE_ALIASES.get(lang_word)
        if code:
            entry = translator.translate_text(phrase, target_lang=code, speaker_name='You')
            _emit_ui(manager, changed=('meetings',))
            reply = AgentReply(entry['translated_text'], emotion='happy', gesture='nod')
            reply.tts_lang = entry.get('kokoro_lang', 'en-us')
            return reply

    # If Live Translation Mode is currently ON and user isn't asking a system/summary/dock command,
    # interpret the utterance immediately with multi-voice speaker attribution!
    is_control_query = bool(
        re.search(
            r'\b(summary|summarize|system\s+tracer|active\s+apps|open\s+(?:notes|tasks|meetings|scheduler|vault|summary|tracer|browser|chromium|workflow)|'
            r'deep\s+research|workflow\s+designer|schedule\s+(?:a\s+)?(?:meeting|vpn|workflow)|join\s+(?:my\s+)?meeting|tomorrow\s+i\s+(?:have|need)\s+to\s+work)\b',
            low,
        )
    )
    if translator.enabled and not is_control_query:
        entries = translator.process_multi_voice_utterance(last_pcm, fallback_transcript=text)
        if entries:
            last_entry = entries[-1]
            _emit_ui(manager, changed=('meetings',))
            spoken_out = ' '.join(e['translated_text'] for e in entries if e.get('translated_text'))
            reply = AgentReply(spoken_out or text, emotion='calm')
            reply.voice_override = last_entry.get('voice_id')
            reply.tts_lang = SUPPORTED_LANGUAGES.get(last_entry.get('target_lang', 'en'), {}).get('kokoro_lang', 'en-us')
            return reply

    # 2. Direct Dock Drawer & In-App Chromium / Settings / Workflow Designer Open Commands
    if re.fullmatch(
        r'(?:please\s+)?(?:open|show|launch)\s+(?:the\s+|my\s+)?(?:dock\s+)?(?:settings|configuration|web\s+console|settings\s+console|browser\s+settings)',
        low,
    ):
        from dock_twoo.browser import open_settings_in_app_browser

        page_hash = 'workflows' if 'browser' in low else ''
        open_settings_in_app_browser(page_hash, storage_root=root)
        return AgentReply('Opening Settings in In-App Chromium.', emotion='happy', gesture='nod')

    if re.fullmatch(r'(?:please\s+)?(?:open|show|launch)\s+(?:the\s+|my\s+)?workflow\s+designer', low):
        from dock_twoo.config import ConfigManager
        from dock_twoo.browser import open_in_app_browser
        cfg = ConfigManager().config
        wf_url = f'http://127.0.0.1:{cfg.server_port}/workflows.html'
        open_in_app_browser(wf_url, tab_id='workflow-designer', storage_root=root)
        _emit_ui(manager, open_app='scheduler')
        return AgentReply('Opening the Visual Workflow Designer in In-App Chromium.', emotion='happy', gesture='nod')

    open_dock = re.fullmatch(
        r'(?:please\s+)?(?:open|show|launch)\s+(?:my\s+|the\s+)?'
        r'(summary|work\s+summary|system\s+tracer|tracer|app\s+tracer|browser|chromium|in[-\s]?app\s+browser|inbuilt\s+browser|meetings?|meeting\s+management|tasks?|notes?|scheduler|reminders?|vault|dashboard|live\s+trail)',
        low,
    )
    if open_dock:
        target_word = re.sub(r'[-\s]+', ' ', open_dock.group(1)).strip()
        mapping = {
            'summary': ('summary', 'Summary'),
            'work summary': ('summary', 'Summary'),
            'system tracer': ('tracer', 'System Tracer'),
            'tracer': ('tracer', 'System Tracer'),
            'app tracer': ('tracer', 'System Tracer'),
            'browser': ('browser', 'Chromium Browser'),
            'chromium': ('browser', 'Chromium Browser'),
            'in app browser': ('browser', 'Chromium Browser'),
            'inbuilt browser': ('browser', 'Chromium Browser'),
            'meeting': ('meetings', 'Meetings'),
            'meetings': ('meetings', 'Meetings'),
            'meeting management': ('meetings', 'Meetings'),
            'task': ('tasks', 'Tasks'),
            'tasks': ('tasks', 'Tasks'),
            'note': ('notes', 'Notes'),
            'notes': ('notes', 'Notes'),
            'scheduler': ('scheduler', 'Scheduler'),
            'reminder': ('scheduler', 'Scheduler'),
            'reminders': ('scheduler', 'Scheduler'),
            'vault': ('vault', 'Vault'),
            'dashboard': ('dashboard', 'Dashboard'),
            'live trail': ('activity', 'Live Trail'),
        }
        app_id, label = mapping[target_word]
        _emit_ui(manager, open_app=app_id)
        return AgentReply(f'Opening {label}.', emotion='happy', gesture='nod')

    # 3. Cross-Workspace Summary Queries ("Tell me my last week's summary and yesterday's summary", "What did I work on yesterday?")
    if re.search(
        r'\b(?:last\s+week(?:\'s)?\s+summary|yesterday(?:\'s)?\s+summary|today(?:\'s)?\s+summary|'
        r'this\s+week(?:\'s)?\s+summary|this\s+month(?:\'s)?\s+summary|weekly\s+summary|daily\s+summary|'
        r'summary\s+(?:of|for)\s+(?:yesterday|today|last\s+week|this\s+week|last\s+7\s+days|this\s+month)|'
        r'what\s+did\s+i\s+work\s+on\s+(?:yesterday|today|last\s+week|this\s+week|this\s+month))\b',
        low,
    ):
        from dock_twoo.summary import SummaryService
        svc = SummaryService(root)
        wants_yesterday = 'yesterday' in low
        wants_last_week = any(k in low for k in ('last week', 'past week', 'previous week', 'weekly', 'last 7 days'))
        if wants_yesterday and wants_last_week:
            rep_y = svc.generate('yesterday')
            rep_w = svc.generate('last_week')
            combined = f"{rep_y['spoken_summary']} {rep_w['spoken_summary']}"
            reply = AgentReply(combined, emotion='happy', gesture='nod')
            reply.summary_query = {'period': 'last_week', 'narrative': combined}
            return reply
        period = (
            'yesterday' if wants_yesterday
            else 'last_week' if wants_last_week
            else 'this_week' if 'this week' in low
            else 'month' if 'month' in low
            else 'today'
        )
        rep = svc.generate(period)
        reply = AgentReply(rep['spoken_summary'], emotion='happy', gesture='nod')
        reply.summary_query = {'period': period}
        return reply

    # 4. System Tracer Controls & Active-Window Usage Reports
    tracer_toggle = re.fullmatch(
        r'(?:please\s+)?(start|enable|resume|pause|stop|disable)\s+(?:the\s+)?(?:system\s+tracer|active\s+window\s+trac(?:er|ing)|app\s+trac(?:er|ing))',
        low,
    )
    if tracer_toggle:
        from dock_twoo.tracer import get_system_tracer
        enable = tracer_toggle.group(1) in ('start', 'enable', 'resume')
        tracer = get_system_tracer()
        if root:
            from dock_twoo.tracer import TracerStore
            tracer.store = TracerStore(root / 'tracer')
        tracer.set_tracking(enable)
        _emit_ui(manager, open_app='tracer', changed=('tracer',))
        state_word = 'active and monitoring foreground windows' if enable else 'paused'
        return AgentReply(f'System Tracer is now {state_word}.', emotion='calm', gesture='nod')

    if re.search(
        r'\b(?:system\s+tracer\s+report|active\s+window\s+report|app\s+usage\s+report|'
        r'what\s+apps?\s+(?:am\s+i|have\s+i\s+been|did\s+i)\s+us(?:e|ing)|'
        r'how\s+much\s+time\s+(?:did\s+i\s+spend|have\s+i\s+spent)\s+(?:on|in)\s+apps?)\b',
        low,
    ):
        from dock_twoo.tracer import TracerStore
        t_period = 'yesterday' if 'yesterday' in low else ('last_week' if 'last week' in low else 'today')
        store = TracerStore(root / 'tracer' if root else None)
        rep = store.report(t_period)
        _emit_ui(manager, open_app='tracer', changed=('tracer',))
        return AgentReply(rep['spoken_summary'], emotion='curious', gesture='nod')

    # 5. Proactive Companion Planning ("Tomorrow I have to work on this, get me that")
    plan_match = re.match(
        r'^(?:(tomorrow|today|day\s+after\s+tomorrow|(?:next\s+|on\s+)?(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday))\s+)?'
        r'i\s+(?:have\s+to|need\s+to|must|want\s+to|should|will|am\s+going\s+to|\'m\s+going\s+to)\s+'
        r'(?:work\s+on|focus\s+on|finish|tackle|prepare|build|review)\s+(.+)$',
        text.strip(' .!?'),
        re.I,
    )
    if not plan_match:
        # Also match trailing "tomorrow": "I have to work on X tomorrow, get me Y"
        plan_match_trailing = re.match(
            r'^i\s+(?:have\s+to|need\s+to|must|want\s+to)\s+work\s+on\s+(.+?)\s+(tomorrow|today)(?:[,;\s]+(.+))?$',
            text.strip(' .!?'),
            re.I,
        )
        if plan_match_trailing:
            day_token = plan_match_trailing.group(2)
            rest_clause = plan_match_trailing.group(1)
            extra_clause = plan_match_trailing.group(3) or ''
            if extra_clause:
                rest_clause = f'{rest_clause}, {extra_clause}'
            plan_parts = (day_token, rest_clause)
        else:
            plan_parts = None
    else:
        plan_parts = (plan_match.group(1) or '', plan_match.group(2))

    if plan_parts is not None and (
        plan_parts[0]
        or re.search(r'\b(?:get\s+me|prepare|gather|fetch|bring\s+me|remind\s+me)\b', plan_parts[1], re.I)
    ):
        from dock_twoo.self_process import SelfProcessHub
        day_phrase, body_clause = plan_parts
        target_iso = _parse_relative_day(day_phrase or body_clause)
        hhmm = _parse_spoken_time(body_clause)
        # Strip time phrase from topic if present
        cleaned_clause = re.sub(r'\bat\s+\d{1,2}(?::\d{2})?\s*(?:am|pm|a\.m\.|p\.m\.)?\b', '', body_clause, flags=re.I).strip(' ,;')

        gather_q = None
        split_get = re.split(
            r'(?:[,;]\s*|\s+and\s+)(?:please\s+)?(?:get\s+me|prepare(?:\s+me)?|fetch(?:\s+me)?|gather|bring\s+me|pull\s+up)\s+',
            cleaned_clause,
            maxsplit=1,
            flags=re.I,
        )
        topic_part = split_get[0].strip(' .,;')
        if len(split_get) > 1:
            gather_q = split_get[1].strip(' .,;')

        active_ctx = resolve_active_desktop_context(manager)
        hub = SelfProcessHub(root)
        when_iso = f'{target_iso}T{hhmm}' if hhmm else None
        outcome = hub.prepare_work_item(
            topic_part,
            target_date=target_iso,
            reminder_when=when_iso,
            gather_query=gather_q,
            active_context=active_ctx,
            character_id=character_id,
        )
        _emit_ui(manager, changed=('tasks', 'notes', 'scheduler', 'summary'))
        reply = AgentReply(outcome['spoken_reply'], emotion='happy', gesture='nod')
        reply.tasks_query = {'date': target_iso}
        return reply

    # 6. Direct Retrospective Work Log ("Today I worked on X", "Yesterday I worked on Y")
    worked_match = re.match(
        r'^(?:(today|yesterday)\s+)?i\s+(?:worked\s+on|completed|finished)\s+(.+)$',
        text.strip(' .!?'),
        re.I,
    )
    if worked_match:
        from dock_twoo.tasks import TaskStore
        day_word = (worked_match.group(1) or 'today').lower()
        target_iso = _parse_relative_day(day_word)
        task_title = worked_match.group(2).strip(' .!?')
        if task_title:
            store = TaskStore(root / 'tasks' if root else None)
            item = store.add(task_title, date=target_iso, status='done')
            _emit_ui(manager, changed=('tasks', 'summary'))
            reply = AgentReply(
                f"Logged '{item['title']}' as completed for {day_word}.",
                emotion='happy',
                gesture='nod',
            )
            return reply

    # 7. Meeting Management Commands (List, Join, Schedule)
    if re.fullmatch(r'(?:please\s+)?join\s+(?:my\s+)?(?:next\s+|upcoming\s+|current\s+)?meeting', low):
        from dock_twoo.meetings import MeetingStore
        m_store = MeetingStore(root / 'meetings' if root else None)
        try:
            joined = m_store.join()
            m = joined['meeting']
            _emit_ui(manager, open_app='meetings')
            return AgentReply(
                f"Joining '{m['title']}' on {m['platform_name']}.",
                emotion='excited',
                gesture='nod',
            )
        except ValueError as exc:
            _emit_ui(manager, open_app='meetings')
            return AgentReply(str(exc), emotion='concerned')

    if re.search(
        r'\b(?:what\s+meetings?\s+do\s+i\s+have|list\s+(?:my\s+)?meetings|my\s+meetings\s+(?:for\s+)?(?:today|tomorrow|this\s+week))\b',
        low,
    ):
        from dock_twoo.meetings import MeetingStore
        m_store = MeetingStore(root / 'meetings' if root else None)
        m_period = 'tomorrow' if 'tomorrow' in low else ('this_week' if 'week' in low else 'today')
        grouped = m_store.grouped_by_date(m_period)
        _emit_ui(manager, open_app='meetings')
        if not grouped['meetings']:
            return AgentReply(f"You have no meetings scheduled for {m_period.replace('_', ' ')}.", emotion='calm')
        preview = ', '.join(
            f"{m['title']} at {m['start_time']} on {m['platform_name']}"
            for m in grouped['meetings'][:4]
        )
        return AgentReply(
            f"You have {grouped['total']} {'meeting' if grouped['total'] == 1 else 'meetings'} for {m_period.replace('_', ' ')}: {preview}.",
            emotion='happy',
            gesture='nod',
        )

    sched_meeting = re.match(
        r'^(?:please\s+)?schedule\s+(?:a\s+)?(?:(google\s+meet|meet|microsoft\s+teams|teams|slack|zoom|webex)\s+)?'
        r'meeting\s+(.+)$',
        text.strip(' .!?'),
        re.I,
    )
    if sched_meeting:
        from dock_twoo.meetings import MeetingStore
        plat_raw = (sched_meeting.group(1) or '').lower().strip()
        plat_map = {
            'google meet': 'google_meet', 'meet': 'google_meet',
            'microsoft teams': 'teams', 'teams': 'teams',
            'slack': 'slack', 'zoom': 'zoom', 'webex': 'webex',
        }
        plat_id = plat_map.get(plat_raw, '')
        remainder = sched_meeting.group(2)
        m_day = _parse_relative_day(remainder) if re.search(r'\b(today|tomorrow|monday|tuesday|wednesday|thursday|friday|saturday|sunday|20\d{2}-\d{2}-\d{2})\b', remainder, re.I) else datetime.now().astimezone().date().isoformat()
        m_time = _parse_spoken_time(remainder) or '10:00'

        title_clean = re.sub(
            r'\b(?:for\s+|on\s+)?(?:today|tomorrow|monday|tuesday|wednesday|thursday|friday|saturday|sunday|20\d{2}-\d{2}-\d{2})\b',
            '',
            remainder,
            flags=re.I,
        )
        title_clean = re.sub(r'\bat\s+\d{1,2}(?::\d{2})?\s*(?:am|pm|a\.m\.|p\.m\.)?\b', '', title_clean, flags=re.I)
        title_clean = re.sub(r'^(?:for|about|titled|called|regarding)\s+', '', title_clean.strip(' ,;-'), flags=re.I).strip(' ,;-') or 'Team Sync'

        m_store = MeetingStore(root / 'meetings' if root else None)
        created = m_store.add(
            title=title_clean,
            day=m_day,
            start_time=m_time,
            platform=plat_id,
            character_id=character_id,
        )
        _emit_ui(manager, open_app='meetings', changed=('meetings', 'scheduler', 'summary'))
        return AgentReply(
            f"Scheduled '{created['title']}' on {created['platform_name']} for {created['day']} at {created['start_time']}, with automatic reminders.",
            emotion='happy',
            gesture='nod',
        )

    # 8. In-App Chromium Deep Research ("Deep research quantum computer", "Do deep research on quantum computing")
    research_match = re.match(
        r'^(?:please\s+)?(?:do\s+|run\s+|start\s+)?deep\s+research\s+(?:on\s+|about\s+|for\s+)?(.+)$',
        text.strip(' .!?'),
        re.I,
    )
    if research_match:
        from dock_twoo.deep_research import DeepResearchEngine
        topic = research_match.group(1).strip(' "\'.!?')
        if topic:
            engine = DeepResearchEngine(root, profile_manager=profile_mgr, brain_manager=base_mgr)
            res = engine.research(topic, max_sources=4, synthesis_mode='agent', save_to_notes=True)
            _emit_ui(manager, open_app='notes', changed=('notes', 'browser', 'summary'))
            return AgentReply(res['spoken_summary'], emotion='curious', gesture='nod')

    # 9. Schedule Automated VPN / Browser Login Workflow ("Schedule VPN connection every morning at 8:30 am for https://vpn.corp.com")
    vpn_sched = re.match(
        r'^(?:please\s+)?schedule\s+(?:my\s+|a\s+)?vpn(?:\s+connection)?\s+(.+)$',
        text.strip(' .!?'),
        re.I,
    )
    if vpn_sched:
        from dock_twoo.workflows import WorkflowStore
        clause = vpn_sched.group(1)
        url_m = re.search(r'(https?://[^\s,]+)', clause, re.I)
        vpn_url = url_m.group(1) if url_m else 'https://vpn.example.com'
        hhmm = _parse_spoken_time(clause) or '08:30'
        repeat = 'weekdays' if 'weekday' in clause.lower() else ('daily' if any(w in clause.lower() for w in ('every morning', 'every day', 'daily')) else 'weekdays')
        tomorrow_iso = (datetime.now().astimezone().date() + timedelta(days=1)).isoformat()
        wf_store = WorkflowStore(root / 'workflows' if root else None)
        wf = wf_store.save(
            name='Morning VPN Auto-Connect',
            description=f'Automatically open {vpn_url} in In-App Chromium and sign in via Vault credentials.',
            trigger_type='schedule',
            schedule_when=f'{tomorrow_iso}T{hhmm}',
            repeat=repeat,
            character_id=character_id,
            authored_by='agent',
            steps=[
                {
                    'type': 'browser_open',
                    'name': 'Open VPN Portal & Auto-Login via Vault',
                    'config': {
                        'url': vpn_url,
                        'auto_login_vault': True,
                        'prompt_login_if_needed': True,
                        'show_window': False,
                    },
                },
                {
                    'type': 'browser_action',
                    'name': 'Click Connect VPN',
                    'on_error': 'continue',
                    'config': {'action': 'click', 'target': 'Connect'},
                },
            ],
        )
        _emit_ui(manager, open_app='scheduler', changed=('scheduler',))
        return AgentReply(
            f"Scheduled '{wf['name']}' ({repeat} at {hhmm}) using In-App Chromium and encrypted Vault auto-login.",
            emotion='happy',
            gesture='nod',
        )

    # 10. Run or List Workflows
    run_wf_match = re.match(r'^(?:please\s+)?run\s+workflow\s+(.+)$', text.strip(' .!?'), re.I)
    if run_wf_match:
        from dock_twoo.workflows import WorkflowEngine, WorkflowStore
        q = run_wf_match.group(1).strip(' "\'.!?').lower()
        wf_store = WorkflowStore(root / 'workflows' if root else None)
        found = next((w for w in wf_store.list() if w['name'].lower() == q or q in w['name'].lower()), None)
        if not found:
            return AgentReply(f"I couldn't find a saved workflow matching '{q}'.", emotion='concerned')
        eng = WorkflowEngine(root, store=wf_store, brain_manager=base_mgr)
        try:
            run_res = eng.run_workflow(found['id'], trigger_source='voice_companion')
        finally:
            eng.close()
        _emit_ui(manager, changed=('scheduler', 'notes', 'tasks', 'summary', 'browser'))
        return AgentReply(run_res['summary'], emotion='happy', gesture='nod')

    return None
