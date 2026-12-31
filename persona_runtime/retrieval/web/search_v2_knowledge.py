"""Opt-in bridge from an external search receipt to existing scoped knowledge."""

from dataclasses import dataclass
from decimal import Decimal
import json

from persona_runtime.persistence.archive import encoded, fingerprint
from persona_runtime.foundation.models import RuntimeErrorBase, timestamp
from persona_runtime.retrieval.web.search_v2_agent import JevReceipt, PublicTask, retrieve
from persona_runtime.retrieval.web.search_v2_receipts import ReceiptLedger


VERSION = 'search-v2-knowledge-v1'
_BOUND = 'private.search_v2.bound.'
_HANDOFF = 'private.search_v2.handoff.'


@dataclass(frozen=True)
class CandidateRun:
    decision: JevReceipt
    ledger: ReceiptLedger


def _read(db, key):
    row = db.execute('SELECT value FROM knowledge_control WHERE key=?', (key,)).fetchone()
    return json.loads(row[0]) if row else None


def _seal(db, key, value):
    payload = encoded(value)
    db.execute('INSERT OR IGNORE INTO knowledge_control VALUES (?,?)', (key, payload))
    if db.execute('SELECT value FROM knowledge_control WHERE key=?', (key,)).fetchone()[0] != payload:
        raise RuntimeErrorBase('search_v2_knowledge_binding_changed')


def handoff(db, tid):
    return _read(db, _HANDOFF + tid)


def bound(db, tid):
    return _read(db, _BOUND + tid) is not None


def verification_id(tid, source_id):
    return 'search-v2-source:' + fingerprint([tid, source_id])


def _scope(db, flow, turn, base, items):
    from persona_runtime.retrieval import private_lookup, single_retrieval
    from persona_runtime.retrieval.web import public_lookup
    from persona_runtime.dialogue.sessions import session_privacy

    tid = turn['id']
    if (turn['channel']!='desktop' and (turn['channel']!='qq' or base.get('knowledge_disabled')
            or not json.loads(turn['context_policy_snapshot'] or '{}').get('qq_public_lookup'))
            or public_lookup.active(db, tid)):
        raise RuntimeErrorBase('search_v2_knowledge_scope_changed')
    batch = single_retrieval.saved(db, tid, 'batch')
    if (not batch or items != batch['items'] or not batch['scope']['enabled']
            or batch['scope']['protocol'] != session_privacy.PUBLIC_QUESTION_SCOPE
            or batch['scope'] != single_retrieval.public_scope(flow, db, turn, base)):
        raise RuntimeErrorBase('search_v2_knowledge_scope_changed')
    query, model = private_lookup._tool_scope(flow, db, turn, base)
    plan=single_retrieval.saved(db,tid,'plan')
    if not plan or plan.get('context_version')!=single_retrieval.CONTEXT_VERSION:
        raise RuntimeErrorBase('pcar_legacy_message_chain_incompatible')
    root,live,material=flow._snapshot(db,tid)
    if live!=base:
        raise RuntimeErrorBase('search_v2_knowledge_scope_changed')
    single_retrieval.check_context(db,root,base,material,plan)
    approved=tuple(q['text'] for q in plan['queries'] if q['id'] in items)
    context=None
    if batch.get('fallback'):
        frozen=single_retrieval.saved(db,tid,'input')
        if (items or approved or fingerprint(frozen['packet'])!=plan['context']
                or frozen['consent']!=plan['consent'] or frozen['scope']!=batch['scope']):
            raise RuntimeErrorBase('search_v2_knowledge_scope_changed')
        context=encoded(frozen['packet'])
        expected='\n'.join(r['text'] for r in plan['current'])
    else:
        if not approved or list(items)!=[q['id'] for q in plan['queries']]:
            raise RuntimeErrorBase('search_v2_knowledge_scope_changed')
        expected='\n'.join(approved)
    if query['question']!=expected:
        raise RuntimeErrorBase('search_v2_knowledge_scope_changed')
    from persona_runtime.retrieval.retrieval_freshness import historical,moment
    as_of=moment(turn['created_at']) if plan.get('freshness') else None
    if historical(' '.join(row['text'] for row in plan['current'])):
        as_of=None
    task=PublicTask(expected,(query['url'],) if query.get('url') else (),approved,context,as_of)
    owner = {'instance': base['instance'], 'persona': turn['persona_id'], 'session': turn['session_id'],
             'turn': tid, 'audience':getattr(flow.providers,'audience','general'), 'task_sha256': task.digest(), 'items': list(items),
             'consent_revision': base['consent']['revision'], 'recipient_hash': base['consent']['recipient_hash'],
             'public_scope': batch['scope'], 'model_sha256': fingerprint(model)}
    return owner, query, task, model


def _accounting(rows):
    tools = [r for r in rows if r['kind'] in ('search', 'fetch')]
    models = [r for r in rows if r['kind'] == 'model']

    def physical(row):
        return ((row['diagnostics'] or {}).get('request_headers_sent') is True
                or row['state'] == 'unknown')

    meter = {'tools': {'physical_or_unknown': sum(physical(r) for r in tools),
                       'billable': sum((r['usage'] or {}).get('billable') is True for r in tools),
                       'estimated_usd_known': str(sum((Decimal(r['usage']['estimated_amount_usd']) for r in tools
                                                   if (r['usage'] or {}).get('estimated_amount_usd') is not None), Decimal(0))),
                       'unknown_charges': sum(physical(r) and (r['usage'] or {}).get('estimated_amount_usd') is None
                                              for r in tools)},
             'model': {'physical_or_unknown': sum(physical(r) for r in models),
                       'known_tokens': sum((r['usage'] or {}).get('total_tokens', 0) for r in models),
                       'unknown_usage': sum(physical(r) and 'total_tokens' not in (r['usage'] or {}) for r in models)}}
    return meter


def _sources(turn, ledger, refs, rows):
    from persona_runtime.retrieval.private_lookup import normalized_sources

    sources, lineage, omitted = {}, {}, []
    for ref in refs:
        row = rows.get(ref.operation)
        if (not row or row['state'] != 'complete' or row['kind'] != ref.kind
                or row['raw_sha256'] != ref.raw_sha256 or (row['diagnostics'] or {}).get('reused_from')):
            raise RuntimeErrorBase('search_v2_material_receipt_changed')
        from persona_runtime.retrieval.web.search_v2_protocol import SearchV2Error
        try:
            value = ledger.material(ref.operation, ref.raw_sha256)
        except SearchV2Error as exc:
            if str(exc)!='search_v2_payload_expired':
                raise
            omitted.append({'operation':ref.operation,'reason':str(exc)})
            continue
        if ref.kind == 'search':
            candidates = value['results']
        elif ref.kind == 'fetch':
            candidates = [value]
        else:
            raise RuntimeErrorBase('search_v2_material_receipt_changed')
        for candidate in candidates:
            if ref.kind == 'search':
                data = {k: candidate[k] for k in ('url', 'title', 'date') if k in candidate}
                data.update(kind='search_summary', summary=candidate.get('summary') or candidate.get('snippet'))
            else:
                data = {k: candidate[k] for k in ('url', 'title', 'content')}
                data['kind'] = 'page_content'
            body = data.get('content') or data.get('summary')
            if not body or not body.strip():
                continue
            if '\0' in body or len(body) > 4_000_000:
                omitted.append({'operation':ref.operation, 'url':data['url'], 'reason':'local_document_limit'})
                continue
            title = data.get('title') or ''
            data['title'] = title.replace('\0', '').strip()[:1000] or data['url'][:1000]
            for source_id, source in normalized_sources(turn, [data], by_id=True).items():
                source.update(site_name=candidate.get('site_name'), acquired_at=row['finished'])
                from persona_runtime.retrieval.knowledge_filing import page_updated
                updated=page_updated(source.get('content'))
                if updated:
                    source['updated_at']=updated
                sources.setdefault(source_id, source)
                lineage.setdefault(source_id, []).append({'operation':ref.operation, 'raw_sha256':ref.raw_sha256})
    from persona_runtime.retrieval.retrieval_freshness import moment, page_dates
    dates={source['url']:source['date'] for source in sources.values()
           if moment(source.get('date')) is not None}
    for source in sources.values():
        for key,value in page_dates(source.get('content')).items():
            if not source.get(key):
                source[key]=value
        if not source.get('date') and source['url'] in dates:
            source['date']=dates[source['url']]
    return list(sources.values()), lineage, omitted


def _rows(ledger):
    return {row['operation']: row for row in ledger.summary()} if ledger.path.is_file() else {}


async def acquire_formal(flow, turn, base, items):
    """Bind the approved public projection to the persisted J4 decision."""
    from persona_runtime.foundation.call_limits import gate, turn_scope

    tid = turn['id']
    with flow.store.connection() as db:
        row = db.execute("""SELECT attempt_id,request_hash,result_json FROM private_reply_nodes
            WHERE turn_id=? AND draft=0 AND node='J4' AND state='received'""", (tid,)).fetchone()
        from persona_runtime.retrieval.three_way_route import allows_web
        if not row or not allows_web(db,turn,base):
            raise RuntimeErrorBase('search_v2_jev_receipt_required')
        decision_hash = fingerprint(dict(row))

    home = flow.store.paths.home
    ledger = ReceiptLedger(home, home/'private'/'search-v2'/'formal'/fingerprint(tid))

    def choose(turn_id, task):
        if turn_id != tid:
            raise RuntimeErrorBase('search_v2_knowledge_binding_changed')
        return CandidateRun(JevReceipt('web', decision_hash, task.digest()), ledger)

    def admit(stage):
        with flow.store.connection(write=True) as db:
            _scope(db, flow, turn, base, items)
            gate(db, flow.store, 'private_lookup', turn_scope(turn))

    policy=getattr(flow.providers,'context_search',None)
    if not policy:
        raise RuntimeErrorBase('context_search_review_required')
    return await acquire_candidate(flow, turn, base, items, choose, system_prompt=policy['synthesis'],
                                   planner_system=policy['planner'], admit=admit,total_timeout=180)


async def acquire_candidate(flow, turn, base, items, choose, *, system_prompt=None, planner_system=None, admit=None, total_timeout=None):
    """Called only by an explicitly installed candidate on the normal post-notice seam."""
    from persona_runtime.retrieval.single_retrieval import CONTEXT_VERSION as single_context_version

    tid = turn['id']
    with flow.store.connection() as db:
        owner, query, task, model = _scope(db, flow, turn, base, items)
    run = choose(tid, task)
    if (not isinstance(run, CandidateRun) or not isinstance(run.ledger, ReceiptLedger)
            or run.ledger.home != flow.store.paths.home
            or not isinstance(run.decision, JevReceipt)
            or run.decision.choice == 'web' and run.decision.approved_task_sha256 != task.digest()):
        raise RuntimeErrorBase('search_v2_knowledge_candidate_not_bound')
    binding = {'version':VERSION, 'owner':owner, 'jev':run.decision.response_sha256,
               'ledger':fingerprint(str(run.ledger.path))}
    binding['context_version']=single_context_version
    from persona_runtime.retrieval.web import temporary_search
    run.ledger.use_temporary()
    binding['retention']='temporary-search-v1'
    if planner_system is None and task.context is not None:
        policy=getattr(flow.providers,'context_search',None)
        if not policy:
            raise RuntimeErrorBase('context_search_review_required')
        planner_system=policy['planner']
    if planner_system is not None:
        binding['planner_system']=fingerprint(planner_system)
    if system_prompt is not None:
        binding['system_prompt'] = fingerprint(system_prompt)
    with flow.store.connection(write=True) as db:
        if _scope(db, flow, turn, base, items)[0] != owner:
            raise RuntimeErrorBase('search_v2_knowledge_scope_changed')
        previous = handoff(db, tid)
        if previous:
            if previous['binding'] != fingerprint(binding):
                raise RuntimeErrorBase('search_v2_knowledge_binding_changed')
            if previous['state'] == 'blocked_unknown':
                raise RuntimeErrorBase('reply_dispatch_unknown')
            return True
        if any(db.execute(f'SELECT 1 FROM {table} WHERE turn_id=? LIMIT 1', (tid,)).fetchone()
               for table in ('private_lookup_records', 'knowledge_study_commits', 'private_lookup_calls')):
            raise RuntimeErrorBase('search_v2_knowledge_existing_history')
        if _read(db, 'private.search_v2.started.'+tid) and not run.ledger.initialized():
            raise RuntimeErrorBase('search_v2_candidate_receipts_missing')
        _seal(db, _BOUND + tid, binding)

    def started():
        with flow.store.connection(write=True) as db:
            if _read(db,_BOUND+tid)!=binding:
                raise RuntimeErrorBase('search_v2_knowledge_binding_changed')
            _seal(db,'private.search_v2.started.'+tid,fingerprint(binding))

    def authorize(stage, packet):
        with flow.store.connection() as db:
            return _read(db, _BOUND + tid) == binding and _scope(db, flow, turn, base, items)[0] == owner

    brief = await retrieve(decision=run.decision, public_task=task, model=model, ledger=run.ledger,
                           authorize=authorize, turn_binding=fingerprint(binding),
                           system_prompt=system_prompt,planner_system=planner_system,admit=admit,total_timeout=total_timeout,on_bound=started,
                           continuation_chars=(getattr(flow.providers,'context_search',None) or {}).get('search_chars',200_000))
    if brief.state == 'denied':
        raise RuntimeErrorBase('search_v2_knowledge_scope_changed')
    receipts = _rows(run.ledger)
    sources, lineage, omitted = _sources(turn, run.ledger, brief.materials, receipts) if brief.state in (
        'complete', 'partial') else ([], {}, [])
    signature = fingerprint(binding)
    temporary_search.save_material(flow.store.paths.home,tid,turn['persona_id'],
                                   ' '.join(task.queries),sources,brief.text)
    from persona_runtime.retrieval.retrieval_freshness import order
    ranked_sources=order(sources,task.as_of,task.text)
    receipt = {'version':VERSION, 'retention':'temporary-search-v1', 'binding':signature, 'owner':owner, 'state':brief.state,
               'stop_reason':brief.stop_reason, 'sources_sha256':fingerprint(sources), 'source_refs':lineage,
               'source_pointers':[{k:s[k] for k in ('id','url','acquired_at','date','updated_at') if k in s}
                                  for s in ranked_sources[:8]],
               'omitted':omitted, 'accounting':_accounting(receipts.values()), 'calls':list(receipts.values())}
    with flow.store.connection(write=True) as db:
        if _scope(db, flow, turn, base, items)[0] != owner or _read(db, _BOUND + tid) != binding:
            raise RuntimeErrorBase('search_v2_knowledge_scope_changed')
        previous = handoff(db, tid)
        if previous is not None:
            if previous['binding'] != signature:
                raise RuntimeErrorBase('search_v2_knowledge_binding_changed')
        else:
            _seal(db, _HANDOFF + tid, receipt)
            if brief.state != 'blocked_unknown':
                db.execute('INSERT INTO private_lookup_records VALUES (?,?,?,?,?,?,?,?)',
                           (tid,turn['persona_id'],turn['session_id'],'acquired' if sources else 'unavailable',
                            '','[]',None,timestamp()))
    if brief.state == 'blocked_unknown':
        raise RuntimeErrorBase('reply_dispatch_unknown')
    return True


def public_source_receipts(db, tid, work):
    """Verify S4 source snapshots before the existing world attestation consumes them."""
    receipt = handoff(db, tid)
    if receipt is None:
        return None
    from persona_runtime.characters.persona_world import _source_signature
    owner = receipt['owner']
    bound = _read(db, _BOUND + tid)
    if (receipt['version'] != VERSION or not bound or fingerprint(bound) != receipt['binding']
            or bound['owner'] != owner or work.get('baseline_receipt') != receipt['binding']
            or any(owner[key] != work[key] for key in ('turn','instance','persona','session'))
            or receipt['state'] not in ('complete','partial')):
        return {}
    row = db.execute('SELECT sources_json FROM private_lookup_records WHERE turn_id=?',(tid,)).fetchone()
    sources = json.loads(row[0]) if row else []
    if not sources and receipt.get('retention')=='temporary-search-v1':
        from persona_runtime.retrieval.web.temporary_search import home_from,sources as live_sources
        sources=live_sources(home_from(db),tid)
    if fingerprint(sources) != receipt['sources_sha256']:
        return {}
    calls = {r['operation']:r for r in receipt['calls'] if r['state']=='complete' and r['kind'] in ('search','fetch')}
    result = {}
    for source in sources:
        for ref in receipt['source_refs'].get(source['id'], []):
            call = calls.get(ref['operation'])
            wanted = 'search' if source['kind'] == 'search_summary' else 'fetch'
            if call and call['kind'] == wanted and call['raw_sha256'] == ref['raw_sha256']:
                key = _source_signature(source)
                if key is not None:
                    result[key] = 'search-v2:' + fingerprint([receipt['binding'], ref])
                break
    return result


def _live_base(db, config, owner):
    from persona_runtime.retrieval import local_knowledge
    from persona_runtime.dialogue.sessions import session_privacy

    cfg = config.load()
    pid, sid, instance = owner['persona'], owner['session'], owner['instance']
    session=db.execute('SELECT channel FROM session_lifecycle WHERE session_id=?',(sid,)).fetchone()
    channel=session[0] if session else 'desktop'
    if cfg['instance_id'] != instance or not local_knowledge.enabled(db,pid,channel):
        return None
    try:
        consent = session_privacy.current(db, config, cfg, pid, sid, session_privacy.recipients(config,cfg))
        scope = session_privacy.public_scope(db,config,instance,pid,sid,consent,
                                            protocol=owner['public_scope']['protocol'],historical=True)
    except RuntimeErrorBase:
        return None
    if (not consent['enabled'] or consent['revision'] != owner['consent_revision']
            or consent['recipient_hash'] != owner['recipient_hash'] or scope != owner['public_scope']):
        return None
    live={'instance':instance,'consent':consent}
    if channel=='qq':
        from persona_runtime.channels.qq.qq_native_reply import public_lookup_enabled
        if not public_lookup_enabled(config.paths,cfg,pid,sid):
            return None
        live['qq_origin']={'bot':cfg['bot_qq'],'sender':cfg['owner_qq']}
    return live


def read_brief(db, config, pid, sid, tid):
    from persona_runtime.retrieval.private_lookup import evidence
    from persona_runtime.characters.persona_world import withdrawn
    import hashlib

    report = handoff(db, tid)
    binding = _read(db, _BOUND + tid)
    note = _read(db, 'private.search_v2.brief.' + tid)
    if (not report or report['state'] != 'complete'
            or not binding or fingerprint(binding) != report['binding'] or binding['owner'] != report['owner']
            or (report['owner']['persona'], report['owner']['session']) != (pid,sid)
            or _live_base(db, config, report['owner']) is None):
        return None
    if report and report.get('retention')=='temporary-search-v1':
        from persona_runtime.retrieval.web.temporary_search import attachment, home_from
        if ((report['owner']['persona'],report['owner']['session'])!=(pid,sid)
                or _live_base(db,config,report['owner']) is None):
            return None
        cached=attachment(home_from(db),tid,'brief')
        live=evidence(db,pid,sid,tid,active_turn=tid)
        if cached and live and fingerprint([{k:v for k,v in r.items() if k!='state_revision'} for r in live['sources']])==cached['sources']:
            return {'kind':'model_synthesis','text':cached['text']}
        return None
    if not note:
        return None
    live = evidence(db,pid,sid,tid,active_turn=tid)
    if not live or fingerprint(live['sources']) != note['live_sources_sha256']:
        return None
    if any(withdrawn(db,report['owner']['instance'],pid,source['url'],
                     hashlib.sha256((source.get('content') or source['summary']).encode()).hexdigest())
           for source in live['sources']):
        return None
    return {'kind':note['kind'],'text':note['text']}


def record_correction(db, paths, pid, sid, url):
    """Index the current human correction; the original source state stays authoritative."""
    from persona_runtime.foundation.config import ConfigStore
    from persona_runtime.retrieval.private_lookup import evidence
    from persona_runtime.retrieval.semantic_knowledge import store_sources

    rows = db.execute("""SELECT t.* FROM turns t JOIN private_lookup_records r ON r.turn_id=t.id
        JOIN knowledge_control k ON k.key=?||t.id, json_each(r.sources_json) s
        WHERE r.persona_id=? AND r.session_id=? AND r.outcome='acquired' AND t.cancelled_at IS NULL
        AND json_extract(s.value,'$.url')=? ORDER BY t.rowid DESC""", (_HANDOFF, pid, sid, url))
    for row in rows:
        report = handoff(db, row['id'])
        base = _live_base(db,ConfigStore(paths),report['owner'])
        if not base:
            continue
        data = evidence(db,pid,sid,row['id'],active_turn=row['id'])
        correction = next((s for s in (data or {}).get('sources', [])
                           if s['url'] == url and s['kind']=='user_correction'),None)
        if correction is None:
            continue
        revision = 'search-v2-correction:' + fingerprint([row['id'], correction])
        store_sources(db,dict(row),base,{'sources':[correction]}, {},
                      verification_receipt=revision,verified_at=timestamp())
        return
