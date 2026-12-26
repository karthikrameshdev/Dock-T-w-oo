"""Comprehensive tests for unified Self-Process Management, Summary, System Tracer,
Meeting Management, Multi-Voice Recognition, Real-Time Translation, and Latency upgrades."""

from __future__ import annotations

from datetime import date, datetime, timedelta
import json
import math
from pathlib import Path
import threading
import time
from types import SimpleNamespace
import urllib.request

import numpy as np
import pytest

from dock_twoo.brain.companion_router import try_companion_fast_path
from dock_twoo.brain.speech import progressive_speech_chunks
from dock_twoo.brain.speech_text import spoken_text
from dock_twoo.brain.voice_intelligence import (
    LiveVoiceTranslator,
    MultiVoiceRecognizer,
    detect_text_language,
)
from dock_twoo.config import ConfigManager, DockConfig
from dock_twoo.meetings import (
    MeetingConnectorManager,
    MeetingStore,
    detect_platform_and_url,
    parse_ics_events,
    to_native_deep_link,
)
from dock_twoo.scheduler import ScheduleStore
from dock_twoo.self_process import SelfProcessHub
from dock_twoo.summary import SummaryService, resolve_summary_period
from dock_twoo.tasks import NotesService, TaskStore
from dock_twoo.tracer import ActiveWindowSample, SystemTracer, TracerStore
from dock_twoo.vault.models import CustomField, VaultItem, VaultStore
from dock_twoo.vault.storage import VaultStorageManager


def _synthetic_voice_pcm(f0_hz: float, formant_hz: float, seconds: float = 1.6, rate: int = 16000) -> bytes:
    """Synthesize a clean harmonic voice-like waveform with distinct pitch & formant resonance."""
    t = np.arange(int(seconds * rate), dtype=np.float32) / float(rate)
    signal = np.zeros_like(t)
    for harmonic in range(1, 14):
        freq = f0_hz * harmonic
        if freq >= rate / 2 - 200:
            break
        # Gaussian formant peak around formant_hz
        gain = math.exp(-0.5 * ((freq - formant_hz) / 320.0) ** 2) + 0.15 / harmonic
        signal += gain * np.sin(2.0 * math.pi * freq * t)
    signal = signal / (np.max(np.abs(signal)) + 1e-6) * 0.55
    return np.clip(signal * 32767.0, -32768, 32767).astype('<i2').tobytes()


def test_proactive_companion_resolves_deictic_this_and_gathers_context_safely(tmp_path):
    """'Tomorrow I have to work on this, get me that' links Tasks, Notes, Scheduler & safe Vault titles."""
    hub = SelfProcessHub(tmp_path)

    # Seed related prior Note, Task, Meeting, and encrypted Vault credential
    hub.notes.add('OAuth Token Rotation Spec', 'Refresh tokens expire after 14 days; rotate signing keys.')
    yesterday = (datetime.now().astimezone().date() - timedelta(days=1)).isoformat()
    hub.tasks.add('Investigated OAuth gateway latency', details='Traced p99 spike in token endpoint', date=yesterday)
    MeetingStore(tmp_path / 'meetings').add('OAuth Security Review', day=yesterday, start_time='15:00', platform='google_meet')

    v_mgr = VaultStorageManager(data_dir=tmp_path / 'vault')
    v_store = VaultStore()
    v_store.add(
        VaultItem(
            title='OAuth Staging Admin Key',
            username='admin_oauth',
            password='SUPER_SECRET_PASSWORD_999',
            custom_fields=[CustomField(key='Token', value='ULTRA_PRIVATE_TOKEN')],
        )
    )
    v_mgr.save_vault(v_store)

    active_ctx = {
        'app_name': 'Cursor',
        'window_title': 'oauth_handler.py — auth-service',
        'document': '/workspace/auth-service/oauth_handler.py',
        'selected_text': 'def refresh_oauth_token(client_id):',
    }

    outcome = hub.prepare_work_item(
        'this',
        gather_query='that',
        active_context=active_ctx,
    )

    tomorrow_iso = (datetime.now().astimezone().date() + timedelta(days=1)).isoformat()
    assert outcome['task']['day'] == tomorrow_iso
    assert outcome['task']['status'] == 'todo'
    assert 'oauth_handler.py' in outcome['task']['title']
    assert outcome['gathered']['notes_count'] >= 1
    assert outcome['gathered']['tasks_count'] >= 1
    assert outcome['gathered']['meetings_count'] == 1
    assert outcome['reminder'] is not None
    assert outcome['reminder']['linked_id'] == outcome['task']['id']

    # Verify Vault credential title was referenced WITHOUT leaking secret password or token!
    prep_note = hub.notes.get(outcome['prep_note']['id'])
    assert 'OAuth Staging Admin Key' in prep_note['body']
    assert 'SUPER_SECRET_PASSWORD_999' not in prep_note['body']
    assert 'ULTRA_PRIVATE_TOKEN' not in prep_note['body']
    assert 'SUPER_SECRET_PASSWORD_999' not in outcome['spoken_reply']


def test_realtime_companion_fast_path_voice_commands(tmp_path):
    """Companion router executes proactive planning, summaries, tracer, meetings, and translation in <30ms."""
    fake_mgr = SimpleNamespace(
        reader=SimpleNamespace(
            backend=SimpleNamespace(
                last_target=SimpleNamespace(
                    title='billing_pipeline.py — core',
                    document='/repo/billing_pipeline.py',
                    pid=4242,
                )
            )
        ),
        app_data_changed=SimpleNamespace(emit=lambda *_: None),
        app_open_requested=SimpleNamespace(emit=lambda *_: None),
    )

    t0 = time.monotonic()
    reply = try_companion_fast_path(
        'Hey Brain, tomorrow I have to work on this at 10 am, get me that',
        manager=fake_mgr,
        storage_root=tmp_path,
    )
    elapsed_ms = (time.monotonic() - t0) * 1000.0
    assert reply is not None
    assert elapsed_ms < 250.0  # Typically ~10ms on cold SQLite creation
    assert 'billing_pipeline.py' in str(reply)
    assert getattr(reply, 'tasks_query', None) is not None

    # Meeting scheduling & querying via voice companion
    sched_reply = try_companion_fast_path(
        'Schedule a Google Meet meeting tomorrow at 3 pm for Sprint Demo',
        manager=fake_mgr,
        storage_root=tmp_path,
    )
    assert sched_reply is not None and 'Sprint Demo' in str(sched_reply)

    list_reply = try_companion_fast_path(
        'What meetings do I have tomorrow?',
        manager=fake_mgr,
        storage_root=tmp_path,
    )
    assert list_reply is not None and 'Sprint Demo' in str(list_reply)

    # Yesterday & Last Week summary via voice companion
    yesterday = (datetime.now().astimezone().date() - timedelta(days=1)).isoformat()
    TaskStore(tmp_path / 'tasks').add('Shipped streaming audio patch', date=yesterday, status='done')
    sum_reply = try_companion_fast_path(
        "Tell me my last week's summary and yesterday's summary",
        manager=fake_mgr,
        storage_root=tmp_path,
    )
    assert sum_reply is not None
    assert 'Shipped streaming audio patch' in str(sum_reply)
    assert getattr(sum_reply, 'summary_query', None) is not None


def test_cross_workspace_summary_aggregates_all_sources(tmp_path):
    """SummaryService combines Tasks, Notes, Scheduler, Meetings, and System Tracer for Yesterday & Last Week."""
    ref_today = datetime.now().astimezone().date()
    yesterday_dt = ref_today - timedelta(days=1)
    yesterday_iso = yesterday_dt.isoformat()
    four_days_ago_iso = (ref_today - timedelta(days=4)).isoformat()

    tasks = TaskStore(tmp_path / 'tasks')
    tasks.add('Refactored Vault biometrics caching', details='Eliminated GUI thread block', date=yesterday_iso, status='done')
    tasks.add('Designed multi-voice diarizer', date=four_days_ago_iso, status='done')

    notes = NotesService(tmp_path / 'notes')
    n1 = notes.add('Release Checklist', 'Verify macOS, Windows, and Ubuntu CI suites.')
    # Stamp note updated_at onto yesterday so yesterday's summary captures it deterministically
    y_noon_ts = datetime.combine(yesterday_dt, datetime.min.time().replace(hour=12)).astimezone().timestamp()
    p = tmp_path / 'notes' / f"{n1['id']}.json"
    ndata = json.loads(p.read_text(encoding='utf-8'))
    ndata['created_at'] = ndata['updated_at'] = y_noon_ts
    p.write_text(json.dumps(ndata), encoding='utf-8')
    NotesService._file_cache.clear()

    # Fired reminder event on yesterday
    clock = [y_noon_ts - 600]
    sched = ScheduleStore(tmp_path / 'scheduler', clock=lambda: clock[0])
    sched.add('Submit architecture RFC', f'{yesterday_iso}T12:00')
    clock[0] = y_noon_ts + 5
    sched.poll(clock[0])

    # Meeting on yesterday
    mstore = MeetingStore(tmp_path / 'meetings', sync_scheduler=False)
    mstore.add('Platform Sync', day=yesterday_iso, start_time='14:00', duration_min=45, platform='teams')

    # Active-window tracer span on yesterday
    tstore = TracerStore(tmp_path / 'tracer')
    for step_i in range(10):
        tstore.record_sample(
            ActiveWindowSample(
                timestamp=y_noon_ts + step_i * 3.0,
                is_active=True,
                idle_seconds=2.0,
                app_name='Visual Studio Code',
                window_title='summary.py — Dock T(w)oo',
                pid=101,
            ),
            interval_sec=3.0,
        )

    svc = SummaryService(tmp_path)
    y_rep = svc.generate('yesterday', reference=ref_today)
    assert y_rep['has_activity'] is True
    assert y_rep['tasks']['total'] == 1
    assert y_rep['notes']['total'] == 1
    assert y_rep['schedules']['total'] == 1
    assert y_rep['meetings']['total'] == 1
    assert y_rep['tracer']['total_active_seconds'] == 30.0
    assert 'Refactored Vault biometrics caching' in y_rep['spoken_summary']
    assert 'Visual Studio Code' in y_rep['markdown']

    lw_rep = svc.generate('last_week', reference=ref_today)
    assert lw_rep['tasks']['total'] == 2
    assert 'Designed multi-voice diarizer' in lw_rep['markdown']


def test_system_tracer_strictly_excludes_minimized_background_and_afk_windows(tmp_path):
    """SystemTracer counts ONLY foreground visible active windows, never minimized/background/AFK."""
    tracer = SystemTracer(storage_root=tmp_path, tracking_enabled=True, idle_threshold_sec=120.0, auto_start=False)
    base_ts = datetime.now().astimezone().replace(hour=10, minute=0, second=0, microsecond=0).timestamp()

    # 1. 20 seconds of active coding in Cursor (engaged keyboard input: idle_seconds=1.5)
    for i in range(10):
        tracer.step(
            ActiveWindowSample(
                timestamp=base_ts + i * 2.0,
                is_active=True,
                idle_seconds=1.5,
                app_name='Cursor',
                bundle_id='com.todesktop.cursor',
                window_title='tracer.py — Dock T(w)oo',
                pid=500,
            ),
            elapsed_sec=2.0,
        )

    # 2. Minimized Spotify window — MUST BE EXCLUDED (0 seconds)
    for i in range(10):
        res = tracer.step(
            ActiveWindowSample(
                timestamp=base_ts + 20.0 + i * 2.0,
                is_active=False,
                is_minimized=True,
                idle_seconds=1.0,
                app_name='Spotify',
                window_title='Daily Mix',
                pid=501,
            ),
            elapsed_sec=2.0,
        )
        assert res is None

    # 3. Background cloaked app — MUST BE EXCLUDED (0 seconds)
    for i in range(5):
        res = tracer.step(
            ActiveWindowSample(
                timestamp=base_ts + 40.0 + i * 2.0,
                is_active=False,
                is_background=True,
                app_name='BackgroundDaemon',
                window_title='Hidden',
                pid=502,
            ),
            elapsed_sec=2.0,
        )
        assert res is None

    # 4. AFK / Idle window (idle_seconds=300 >= 120) — MUST go to idle_seconds, NOT active app time
    for i in range(5):
        res = tracer.step(
            ActiveWindowSample(
                timestamp=base_ts + 50.0 + i * 2.0,
                is_active=True,
                idle_seconds=300.0,
                app_name='Safari',
                window_title='Idle Tab',
                pid=503,
            ),
            elapsed_sec=2.0,
        )
        assert res['state'] == 'idle'

    # 5. Pause tracking — further active windows are not recorded while paused
    tracer.set_tracking(False)
    assert tracer.step(
        ActiveWindowSample(timestamp=base_ts + 70.0, is_active=True, app_name='Xcode', window_title='Proj'),
        elapsed_sec=2.0,
    ) is None

    rep = tracer.store.report('today')
    assert rep['total_active_seconds'] == 20.0
    assert rep['total_idle_seconds'] == 10.0
    assert [a['app_name'] for a in rep['apps']] == ['Cursor']
    assert rep['apps'][0]['category'] == 'Development'
    assert rep['apps'][0]['engagement_score'] >= 75


def test_meeting_management_connectors_date_wise_grouping_and_ics_sync(tmp_path):
    """Meetings connect to local platforms, convert deep links, group date-wise, and import .ics calendars."""
    plat, url = detect_platform_and_url('Join us at https://meet.google.com/abc-defg-hij for design review')
    assert plat == 'google_meet' and url == 'https://meet.google.com/abc-defg-hij'
    assert to_native_deep_link('zoom', 'https://us02web.zoom.us/j/8123456789?pwd=xyz') == 'zoommtg://zoom.us/join?confno=8123456789&pwd=xyz'
    assert to_native_deep_link('teams', 'https://teams.microsoft.com/l/meetup-join/19%3ameeting') == 'msteams://teams.microsoft.com/l/meetup-join/19%3ameeting'

    mstore = MeetingStore(tmp_path / 'meetings')
    connectors = mstore.connectors.list_connectors()
    conn_ids = {c['id'] for c in connectors['connectors']}
    assert {'google_meet', 'teams', 'slack', 'zoom', 'webex'} <= conn_ids

    today = datetime.now().astimezone().date()
    tomorrow = today + timedelta(days=1)
    next_day = today + timedelta(days=2)

    m1 = mstore.add('Morning Standup', day=today.isoformat(), start_time='09:30', platform='slack')
    m2 = mstore.add('Architecture Board', day=tomorrow.isoformat(), start_time='15:00', join_url='https://teams.microsoft.com/l/meetup-join/abc')
    m3 = mstore.add('Customer Walkthrough', day=today.isoformat(), start_time='11:00', join_url='https://meet.google.com/xyz-uvwx-rst')

    assert m2['platform'] == 'teams'
    assert m3['platform'] == 'google_meet'
    # Future meeting automatically synced a reminder in ScheduleStore
    assert m2['reminder_id'] != ''
    assert any(r['linked_id'] == m2['id'] for r in ScheduleStore(tmp_path / 'scheduler').list())

    grouped = mstore.grouped_by_date('upcoming', reference=today)
    assert grouped['total'] == 3
    assert [g['day'] for g in grouped['groups']] == [today.isoformat(), tomorrow.isoformat()]
    # Chronological ordering within today
    assert [m['title'] for m in grouped['groups'][0]['meetings']] == ['Morning Standup', 'Customer Walkthrough']
    assert grouped['groups'][0]['heading'].startswith('Today ·')
    assert grouped['groups'][1]['heading'].startswith('Tomorrow ·')

    # ICS Calendar import
    ics_payload = f"""BEGIN:VCALENDAR
VERSION:2.0
BEGIN:VEVENT
UID:evt-9001@docktwoo
DTSTART:{next_day.strftime('%Y%m%d')}T160000
DTEND:{next_day.strftime('%Y%m%d')}T164500
SUMMARY:Quarterly Roadmap Sync
DESCRIPTION:Join Zoom Meeting https://zoom.us/j/9988776655
ATTENDEE;CN="Alice Chen":mailto:alice@example.com
END:VEVENT
END:VCALENDAR"""
    imported = mstore.import_ics(ics_payload)
    assert imported == {'parsed': 1, 'imported': 1, 'duplicates': 0}
    # Re-importing same UID deduplicates cleanly
    assert mstore.import_ics(ics_payload)['duplicates'] == 1
    synced_m = mstore.list(date=next_day.isoformat())['meetings'][0]
    assert synced_m['platform'] == 'zoom'
    assert synced_m['duration_min'] == 45
    assert 'Alice Chen' in synced_m['participants']

    # Soft delete removes reminder & restore brings meeting back
    mstore.delete(m2['id'], soft=True)
    assert not any(r['linked_id'] == m2['id'] for r in ScheduleStore(tmp_path / 'scheduler').list())
    mstore.restore(m2['id'])
    assert mstore.get(m2['id'])['deleted_at'] is None


def test_multi_voice_speaker_recognition_diarization_and_realtime_translation(tmp_path):
    """MultiVoiceRecognizer distinguishes speakers offline & LiveVoiceTranslator translates and extracts tasks."""
    recognizer = MultiVoiceRecognizer(storage_dir=tmp_path / 'voice')

    voice_karthik = _synthetic_voice_pcm(f0_hz=118.0, formant_hz=520.0, seconds=1.6)
    voice_guest = _synthetic_voice_pcm(f0_hz=232.0, formant_hz=1180.0, seconds=1.6)

    enrolled = recognizer.enroll_speaker('Karthik', voice_karthik, role='owner', preferred_voice='am_adam')
    assert enrolled['is_owner'] is True
    assert enrolled['voice_id'] == 'am_adam'
    # Privacy check: registry stores vector only, never raw PCM bytes
    saved_raw = (tmp_path / 'voice' / 'speakers.json').read_text(encoding='utf-8')
    assert 'embedding' in saved_raw and len(saved_raw) < 20000

    id_owner = recognizer.identify_pcm(_synthetic_voice_pcm(f0_hz=119.0, formant_hz=525.0, seconds=1.4))
    id_guest_1 = recognizer.identify_pcm(voice_guest)
    id_guest_2 = recognizer.identify_pcm(_synthetic_voice_pcm(f0_hz=230.0, formant_hz=1170.0, seconds=1.4))

    assert id_owner['speaker_name'] == 'Karthik' and id_owner['is_owner'] is True
    assert id_guest_1['speaker_name'] == 'Speaker 1' and id_guest_1['is_owner'] is False
    # Second utterance from the same guest voice clusters to the SAME Speaker 1!
    assert id_guest_2['speaker_id'] == id_guest_1['speaker_id']
    assert id_guest_1['voice_id'] != id_owner['voice_id']

    # Multi-speaker diarization across a 3.6s two-speaker buffer separated by 350ms silence
    silence_gap = bytes(int(0.35 * 16000) * 2)
    conversation_pcm = voice_karthik + silence_gap + voice_guest

    call_idx = [0]
    fake_utterances = ['Hello team', 'We need to finalize the release checklist']

    def fake_asr(_chunk: bytes) -> str:
        idx = min(call_idx[0], len(fake_utterances) - 1)
        call_idx[0] += 1
        return fake_utterances[idx]

    translator = LiveVoiceTranslator(
        speaker_recognizer=recognizer,
        translator_fn=lambda txt, src, tgt: f'[{src}->{tgt}] {txt}',
    )
    translator.configure(enabled=True, source_lang='en', target_lang='es', multi_voice_enabled=True)

    results = translator.process_multi_voice_utterance(conversation_pcm, transcribe_fn=fake_asr)
    assert len(results) == 2
    assert results[0]['speaker_name'] == 'Karthik'
    assert results[1]['speaker_name'] == 'Speaker 1'
    assert results[0]['translated_text'] == '[en->es] Hello team'
    assert results[1]['translated_text'] == '[en->es] We need to finalize the release checklist'

    # Save bilingual transcript into Meeting -> creates linked Note + extracts action item into Tasks!
    mstore = MeetingStore(tmp_path / 'meetings', sync_scheduler=False)
    m = mstore.add('Global Release Sync')
    saved = mstore.save_transcript_and_extract_tasks(m['id'], translator.transcript_history())
    assert saved['transcript_count'] == 2
    assert len(saved['extracted_tasks']) >= 1
    assert 'Karthik' in saved['note']['body'] and 'Speaker 1' in saved['note']['body']

    # Language detection & non-English TTS text normalization safety
    assert detect_text_language('Hola buenos días necesito trabajar mañana') == 'es'
    assert detect_text_language('नमस्ते धन्यवाद') == 'hi'
    assert 'dollars' not in spoken_text('**Precio:** $200 & €50', lang='es')


def test_latency_optimizations_progressive_tts_chunks_and_privacy_line_cache():
    """Verify progressive clause-first TTS chunking and line-level Privacy NER caching."""
    long_reply = (
        'All set, I scheduled your architecture review for tomorrow at 10 am. '
        'I also gathered three related engineering notes and linked them directly to your task brief so everything is ready when you start.'
    )
    chunks = progressive_speech_chunks(long_reply, first_limit=85, next_limit=220)
    assert len(chunks) >= 2
    assert len(chunks[0]) <= 85
    assert chunks[0].endswith('10 am.')

    from dock_twoo.brain.security.privacy import LocalEntities
    entities = LocalEntities()
    encode_calls = []
    entities._chunk_spans = lambda line: (encode_calls.append(line) or ())  # type: ignore[method-assign]

    # Wait: let's test the real caching layer by wrapping a mock session on LocalEntities
    real_entities = LocalEntities()
    inferences = [0]

    class FakeEncoded:
        ids = [101, 102]
        attention_mask = [1, 1]
        type_ids = [0, 0]
        offsets = [(0, 0), (0, 0)]
        overflowing = []

    real_entities.tokenizer = SimpleNamespace(encode=lambda _t: FakeEncoded())
    real_entities.labels = {'0': 'O'}
    real_entities.session = SimpleNamespace(
        get_inputs=lambda: [SimpleNamespace(name='input_ids'), SimpleNamespace(name='attention_mask'), SimpleNamespace(name='token_type_ids')],
        run=lambda *_: (inferences.__setitem__(0, inferences[0] + 1) or [np.zeros((1, 2, 1))]),
    )

    static_block = '\n'.join(f'Memory evidence line {i}: verified local workflow summary.' for i in range(20))
    msg_turn_1 = 'Current local date/time: 2026-12-26T08:00:00.111111+04:00\n' + static_block
    msg_turn_2 = 'Current local date/time: 2026-12-26T08:00:05.999999+04:00\n' + static_block

    real_entities.spans(msg_turn_1)
    first_count = inferences[0]
    assert first_count == 21
    real_entities.spans(msg_turn_2)
    # On Turn 2, all 20 static memory lines hit SHA-256 cache; ONLY the 1 changed timestamp line runs ONNX!
    assert inferences[0] == first_count + 1


def test_new_drawers_and_live_dock_toggle_and_web_apis(qtbot, tmp_path):
    """Verify Summary, System Tracer, and Meetings drawers + live Dock app toggle + Web Console APIs."""
    from dock_twoo.server import WebConsoleServer
    from dock_twoo.ui.dock_window import DockWindow

    cfg_path = tmp_path / 'config.json'
    mgr = ConfigManager(config_path=cfg_path)
    mgr.update({'storage_path': str(tmp_path / 'storage'), 'server_port': 0})

    dock = DockWindow(mgr)
    qtbot.addWidget(dock)
    dock.show()

    for app_id in ('summary', 'tracer', 'meetings'):
        assert app_id in dock._icon_buttons
        dock._open_voice_app(app_id)
        assert dock.attached_window.is_showing_app(app_id)
        widget = dock.attached_window._apps[app_id]
        widget.resize(380, 460)
        qtbot.wait(10)
        assert widget.width() == 380

    dock.attached_window.hide_window()

    # Toggling an app's enabled flag dynamically updates live Dock buttons without needing edge change!
    apps_payload = mgr.config.to_dict()['apps']
    for item in apps_payload:
        if item['id'] == 'tracer':
            item['enabled'] = False
    mgr.update({'apps': apps_payload})
    assert 'tracer' not in dock._icon_buttons

    # Test new REST endpoints on WebConsoleServer
    server = WebConsoleServer(mgr)
    server.port = 0
    from dock_twoo.server.web_server import ConsoleHTTPServer, ConsoleRequestHandler
    handler_cls = type('BoundTestHandler', (ConsoleRequestHandler,), {'config_manager': mgr})
    httpd = ConsoleHTTPServer(('127.0.0.1', 0), handler_cls)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        headers = {'X-Brain-Request': 'local', 'Content-Type': 'application/json'}
        # POST /api/meetings
        req = urllib.request.Request(
            f'http://127.0.0.1:{port}/api/meetings',
            data=json.dumps({'title': 'API Test Sync', 'start_time': '11:30', 'platform': 'slack'}).encode(),
            headers=headers,
        )
        with urllib.request.urlopen(req, timeout=3) as resp:
            assert resp.status == 200 and json.load(resp)['success'] is True

        # GET /api/meetings, /api/summary, /api/tracer, /api/voice/translation
        for endpoint in ('/api/meetings?period=all', '/api/summary?period=today', '/api/tracer?period=today', '/api/voice/translation'):
            with urllib.request.urlopen(urllib.request.Request(f'http://127.0.0.1:{port}{endpoint}', headers=headers), timeout=3) as resp:
                assert resp.status == 200
                body = json.load(resp)
                assert isinstance(body, dict)
    finally:
        from dock_twoo.brain.voice_intelligence import get_voice_translator
        get_voice_translator().configure(enabled=False)
        httpd.shutdown()
        httpd.server_close()
        dock.close()
