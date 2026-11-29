"""Windows Community web retrieval, short notice and expiring source material."""
import asyncio
from hashlib import sha256
import json
from pathlib import Path

from . import community_lookup, temporary_search
from .archive import encoded, fingerprint
from .models import RuntimeErrorBase


RETENTION = 'temporary-search-v1'
SYSTEMS = {
    'notice': 'b5e080e79f620cc5e86214568a18168a23afc7fe8639fd0c56fc01beeb793fe9',
    'answer_knowledge': '50e5e45aef824f7e2e767a0eba47cf05ed2f3fcdb53de097d95e36e09da300f5',
}


def system_asset(role):
    name = f'community-{role}-v1.txt'
    raw = Path(__file__).with_name('release_assets').joinpath(name).read_bytes()
    if sha256(raw).hexdigest() != SYSTEMS[role]:
        raise RuntimeErrorBase('community_input_contract_changed')
    return raw.decode('utf-8')


def owner_valid(db, config, owner):
    from .community import public_search_enabled
    if not public_search_enabled() or config.load()['instance_id'] != owner['instance']:
        return False
    try:
        community_lookup.require_consent(db, config, owner['persona'], owner['session'],
                                        owner['consent'], owner['community_protocol'])
    except RuntimeErrorBase:
        return False
    return True


def _guard(processor, db, turn, inputs, protocol):
    from .knowledge_service import read
    current = db.execute('SELECT * FROM turns WHERE id=?', (turn['id'],)).fetchone()
    if (not current or current['cancelled_at'] or current['status'] != 'queued'
            or current['execution_revision'] != turn['execution_revision']):
        raise RuntimeErrorBase('knowledge_request_inactive')
    policy = read(db, 'processing.' + turn['persona_id'], processor.defaults())
    processor._grant(db, turn, policy, inputs, 'conversation_search',
                     community_search_protocol=protocol if protocol == community_lookup.AUTOMATIC else None)


def _notice_inputs(db, turn):
    from .recent_search_notice import packet
    return packet(db, turn, {'consent': {'enabled': True}},
                  {'max_bubbles': 1, 'max_bubble_chars': 24})


def validate_notice(db, config, turn, unit):
    from .expression_contract import text_hash
    row = db.execute('SELECT value FROM knowledge_control WHERE key=?',
                     ('community.search.notice.' + turn['id'],)).fetchone()
    saved = json.loads(row[0]) if row else {}
    context = json.loads(unit['context_json'])
    if (turn['cancelled_at'] or not owner_valid(db, config, context['owner'])
            or unit['body_hash'] != text_hash(unit['body']) or saved.get('state') != 'received'
            or saved.get('body_hash') != unit['body_hash'] or saved['binding'] != context['binding']):
        raise RuntimeErrorBase('community_search_notice_scope_changed')
    if _notice_inputs(db, turn)[1] != context['binding']:
        raise RuntimeErrorBase('community_search_notice_scope_changed')
    return turn


async def _notice(processor, turn, inputs, protocol, owner):
    from .call_limits import CallLimitPending, gate, turn_scope
    from .expression_contract import text_hash
    from .expression_utterance_publication import SpeechPublication
    from .tk_notice import required
    from .recent_search_notice import MAX_TOKENS
    config = processor.engine.config
    key = 'community.search.notice.' + turn['id']
    try:
        with processor.store.connection(write=True) as db:
            _guard(processor, db, turn, inputs, protocol)
            if not required(db, turn) or db.execute('SELECT 1 FROM knowledge_control WHERE key=?', (key,)).fetchone():
                return
            packet, binding = _notice_inputs(db, turn)
            model = config.load()['organization']['model'] | {'max_tokens': MAX_TOKENS}
            system = system_asset('notice')
            user = encoded(packet)
            if len(system) + len(user) > model['max_input_chars']:
                return
            gate(db, processor.store, 'private_lookup', turn_scope(turn))
            db.execute('INSERT INTO knowledge_control VALUES(?,?)',
                       (key, encoded({'state': 'sending', 'binding': binding})))
        async with asyncio.timeout(min(model['timeout'], 12)):
            raw, usage = await processor.engine.chat.client.complete(model, [
                {'role': 'system', 'content': system}, {'role': 'user', 'content': user}])
        body = raw.strip()
        with processor.store.connection(write=True) as db:
            _guard(processor, db, turn, inputs, protocol)
            receipt = {'state': 'received', 'binding': binding, 'raw_hash': fingerprint(raw),
                       'body_hash': text_hash(body), 'usage': usage}
            db.execute('UPDATE knowledge_control SET value=? WHERE key=?', (encoded(receipt), key))
            if not body:
                return
            outlet = processor.engine.chat.expression.outlet
            source = outlet._register(db, turn, 'search_notice', 'community_notice', turn['id'],
                receipt['raw_hash'], body, {}, {}, {'binding': binding, 'owner': owner, 'details': {}})
            SpeechPublication(outlet).publish(db, source, 'community_notice', body, [], 'community_search_notice')
    except (CallLimitPending, RuntimeErrorBase, OSError, TimeoutError, ValueError):
        # Search still owns its dispatch. A notice with unknown transport is not sent again.
        return


def record_sources(home, record):
    return temporary_search.sources(home, record['root_turn_id'])


def view(db, config, turn, record):
    from .knowledge_general import PROFILE
    from .knowledge_native_memory import apply_states
    from .retrieval_freshness import moment, order
    from .chat import terms
    from .knowledge_service import read
    owner = record['owner']
    sources, organized, remembered = [], {}, []
    retrieval = record['retrieval'].copy()
    if owner_valid(db, config, owner):
        home = config.paths.home
        current = record_sources(home, record)
        sources, _ = apply_states(db, turn['persona_id'], current, {})
        retrieval['material_acquired'] = bool(sources)
        if record.get('remembered_ids'):
            from .answer_knowledge import writer_context
            remembered = writer_context(db,config,{'answer_owner':owner,'answered_ids':record['remembered_ids'],
                                                   'answer_as_of':record['answer_as_of']})
        subject = terms(record['topic'])
        older = []
        if subject:
            for tid, query in temporary_search.candidate_turns(home, owner['persona'], subject):
                if tid == turn['id']:
                    continue
                other = read(db, 'conversation.record.' + tid, {})['data']
                words = terms(query)
                if (other.get('retention') == RETENTION and words
                        and len(words & subject) / max(len(words), len(subject)) >= .5
                        and other['owner']['recipient_hash'] == owner['recipient_hash']
                        and owner_valid(db, config, other['owner'])):
                    older.extend(record_sources(home, other)[:4])
                if len(older) >= 8:
                    break
        older, _ = apply_states(db, turn['persona_id'], older, {})
        available = {s['id']: s for s in older}
        available.update({s['id']: s for s in sources})
        retrieval['used_previous'] = bool(set(available) - {s['id'] for s in sources})
        as_of = moment(turn['created_at'])
        sources = order(list(available.values()), as_of, record['topic'])
        attachment = temporary_search.attachment(home, turn['id'], 'brief')
        if attachment and sources and fingerprint(current) == attachment['sources']:
            current_ids = {s['id'] for s in current}
            known_ids = {s['id'] for s in sources}
            if current_ids <= known_ids:
                organized = {'notes': attachment['text'], 'source_ids': [
                    s['id'] for s in sources if s['id'] in current_ids][:4]}
    else:
        retrieval['errors'] = retrieval['errors'] + ['community_search_consent_required']
    if record['source_pointers'] and not sources and not retrieval['errors']:
        retrieval['errors'] = ['search_v2_payload_expired']
    return {'retention': RETENTION, 'mode': PROFILE, 'state': 'ready' if sources else 'unavailable',
            'record_id': turn['id'], 'record_hash': fingerprint(record), 'source_query': record['topic'],
            'sources': sources, 'organized': organized, 'retrieval': retrieval, 'remembered_answers': remembered}


async def acquire(processor, turn, inputs, protocol=None):
    from .call_limits import gate, turn_scope
    from .deepseek_native_contract import private_research_model
    from .knowledge_filing import new_search
    from .knowledge_service import read
    from .knowledge_wait import mark
    from .retrieval_freshness import moment, order
    from .search_v2_agent import JevReceipt, PublicTask, retrieve
    from .search_v2_knowledge import _rows, _sources
    from .search_v2_protocol import RETRIEVAL_SYSTEM_PROMPT
    from .search_v2_receipts import ReceiptLedger
    from .session_privacy import destination

    protocol = protocol or community_lookup.PROTOCOL
    config = processor.engine.config
    tid, pid, sid = turn['id'], turn['persona_id'], turn['session_id']
    query = inputs['query']
    key = 'conversation.record.' + tid
    with processor.store.connection(write=True) as db:
        _guard(processor, db, turn, inputs, protocol)
        previous = read(db, key, {})['data']
        if previous.get('retention') == RETENTION:
            return view(db, config, turn, previous)
        new_search(db, tid)
        cfg = config.load()
    consent = inputs['community_consent']
    owner = {'instance': cfg['instance_id'], 'persona': pid, 'session': sid, 'turn': tid,
             'audience': 'community', 'recipient_hash': fingerprint([cfg['instance_id'], destination(config, cfg['model'])]),
             'community_protocol': protocol, 'consent': consent}

    def authorize(stage, payload):
        with processor.store.connection() as db:
            _guard(processor, db, turn, inputs, protocol)
        return True

    def admit(stage):
        with processor.store.connection(write=True) as db:
            _guard(processor, db, turn, inputs, protocol)
            gate(db, processor.store, 'private_lookup', turn_scope(turn))

    from .answer_knowledge import rows as answers
    from .knowledge_filing import query_cutoff
    from .knowledge_revisions import query_parts
    from .semantic_knowledge import rank

    as_of = query_cutoff(query)
    with processor.store.connection() as db:
        remembered = answers(db, config, owner, as_of=as_of)
    versions, _ = query_parts(query)
    if versions:
        remembered = [row for row in remembered if versions & query_parts(
            row['topic']+' '+row['conditions']+' '+row['text'])[0]]
    try:
        remembered_ids = [row['id'] for row in rank(config.paths, query, remembered, limit=3)] if remembered else []
    except RuntimeErrorBase as error:
        if str(error) != 'local_knowledge_embedding_unavailable':
            raise
        remembered_ids = []

    mark(processor.service, turn, 'knowledge_search_web')
    await _notice(processor, turn, inputs, protocol, owner)
    home = processor.store.paths.home
    ledger = ReceiptLedger(home, home / 'private/search-v2/community' / fingerprint(tid)).use_temporary()
    task = PublicTask(query, queries=(query,), as_of=moment(turn['created_at']))
    decision = JevReceipt('web', fingerprint([turn['id'], protocol, inputs]), task.digest())
    report = await retrieve(decision=decision, public_task=task, model=private_research_model(config),
        ledger=ledger, authorize=authorize, admit=admit, system_prompt=RETRIEVAL_SYSTEM_PROMPT,
        total_timeout=180, turn_binding=fingerprint(owner))
    rows = _rows(ledger)
    with processor.store.connection(write=True) as db:
        _guard(processor, db, turn, inputs, protocol)
        sources, _, _ = _sources(turn, ledger, report.materials, rows)
        temporary_search.save_material(home, tid, pid, query, sources, report.text)
        pointers = [{k: s.get(k) for k in ('id', 'url', 'acquired_at', 'date', 'updated_at', 'effective_at')}
                    for s in order(sources, task.as_of, query)[:8]]
        tools = [row for row in rows.values() if row['kind'] in ('search', 'fetch')]
        operations = [row['operation'] for row in tools]
        error_http = next(((row['diagnostics'] or {}).get('http_status') for row in tools
                           if row['state']=='failed'),None)
        errors = [row['error'] for row in tools if row['error']]
        if report.state not in ('complete', 'partial'):
            errors.append(report.stop_reason)
        outcome = ('unconfirmed' if report.state == 'blocked_unknown' else
                   'completed' if sources or any(row['state']=='empty' for row in tools) else 'unavailable')
        retrieval = {'executor': protocol, 'retention': RETENTION, 'needed': True, 'used_previous': False,
                     'search_outcome': outcome, 'material_acquired': bool(sources), 'task_ids': operations,
                     'errors': list(dict.fromkeys(errors)), 'tool_http_status': error_http}
        record = {'root_turn_id': tid, 'persona_id': pid, 'session_id': sid, 'channel': turn['channel'],
                  'owner': owner, 'topic': query, 'retention': RETENTION, 'source_pointers': pointers,
                  'remembered_ids': remembered_ids, 'answer_as_of': as_of,
                  'sources': [], 'organized': {}, 'retrieval': retrieval}
        db.execute('INSERT OR REPLACE INTO knowledge_control VALUES(?,?)',
                   ('knowledge.' + key, encoded({'revision': 0, 'data': record})))
        return view(db, config, turn, record)
