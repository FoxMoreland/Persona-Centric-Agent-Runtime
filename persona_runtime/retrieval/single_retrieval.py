"""Freeze readable conversation turns for query translation and direct material handoff."""
import asyncio
import json

from persona_runtime.dialogue.replies import ordinary_materials
from persona_runtime.characters import persona_world
from persona_runtime.retrieval.web import public_lookup
from persona_runtime.retrieval import semantic_knowledge as semantic
from persona_runtime.dialogue.sessions import session_privacy
from persona_runtime.persistence.archive import encoded, fingerprint
from persona_runtime.retrieval.knowledge_service import turn_usable
from persona_runtime.foundation.models import RuntimeErrorBase
from persona_runtime.dialogue.turn_input import speaking_members

CONTEXT_VERSION = 'retrieval-context-25-v1'
HISTORY_TURNS = 25
INPUT_CHARS = 200_000

VERSION = 'single-retrieval-v1'
DIGEST = '6588961f19efd03c7925fa10354ad31d012b13f7f5fae224bb1c4fef7b73bb5b'
TRANSLATION_V2_DIGEST = '8f9dc9fc024e3944017582e6cf3f7ff681acb3a131a4ec5ac965b9db22876de7'
TRANSLATION_RANGE_V3_DIGEST = 'ca816b19a9a82a951e24784ea816eebbcf1bc1a7cd8f573613bbf03f4e7513c3'
SOURCE_ASSESSMENT_V2_DIGEST = 'b0f8bb1f7a7b470de55639b956da0ae044fd8206e7ed85f5c34c873873929dca'


def check_recipient(config,spec,base):
    cfg=config.load()
    destinations=session_privacy.recipients(config,cfg)
    recipient=spec['recipient']
    model=cfg['organization']['model']
    if (base['instance']!=spec['instance_id'] or base['persona'] not in spec['persona_ids']
            or not base['consent']['enabled'] or cfg['organization']['reuse_chat']
            or fingerprint(destinations)!=base['consent']['recipient_hash']
            or fingerprint(destinations)!=recipient['recipient_set_at_review']
            or destinations['organization']['account']!=recipient['receipt_account_fingerprint']
            or (model['base_url'],model['name'])!=(recipient['base_url'],recipient['model'])
            or model['max_input_chars']!=recipient['max_input_chars_at_review']
            or model['max_tokens']!=recipient['max_output_tokens_at_review']):
        raise RuntimeErrorBase('private_cloud_provider_not_authorized')
    return model


def key(tid,part):
    return 'private.single_retrieval.'+tid+'.'+part


def saved(db,tid,part):
    return public_lookup.saved(db,key(tid,part))


def freeze(db,tid,part,value):
    return public_lookup.freeze(db,key(tid,part),value)


def enrolled(db,tid):
    return bool(db.execute("""SELECT 1 FROM private_reply_source_sets WHERE turn_id=?
        AND json_type(source_json,'$.single_retrieval_bundle')='text'""",(tid,)).fetchone())


def budget(flow,phase):
    spec=flow.providers.retrieval_spec
    policy=getattr(flow.providers,'context_search',None)
    if policy and phase=='translate':
        return policy['translate_chars']
    return spec['recipient']['max_input_chars_at_review']-len(spec['phases'][phase]['system'])


def validate_packet(spec,phase,packet):
    fields=dict(spec['phases'][phase]['user_fields'])
    fields['current']=spec['phases']['translate']['user_fields']['current']
    validate_fields(fields,packet)


def validate_fields(fields,packet):
    def matches(value,shape):
        if isinstance(shape,dict):
            return isinstance(value,dict) and set(shape)==set(value) and all(matches(value[k],s) for k,s in shape.items())
        if isinstance(shape,list):
            return isinstance(value,list) and all(matches(entry,shape[0]) for entry in value)
        return value is None or type(value) in (str,int)
    if not matches(packet,fields):
        raise RuntimeErrorBase('private_chat_review_scope_changed')


def reference_history(db,turn,material):
    """Use accepted reference links to keep a clarification on its subject."""
    from persona_runtime.retrieval.references import ReferenceError, prepare

    source=turn
    if not material['references']:
        previous=db.execute("""SELECT * FROM turns WHERE persona_id=? AND session_id=? AND channel='desktop'
            AND rowid<(SELECT rowid FROM turns WHERE id=?) ORDER BY rowid DESC LIMIT 1""",
            (turn['persona_id'],turn['session_id'],turn['id'])).fetchone()
        if not previous or previous['status']!='completed' or previous['cancelled_at'] or not turn_usable(db,previous['id']):
            return set()
        plan=saved(db,previous['id'],'plan')
        result=saved(db,previous['id'],'readback') or saved(db,previous['id'],'local')
        if not (plan and result and result['status']=='clarify'):
            return set()
        source=dict(previous)
    try:
        _,manifest=prepare(db,source)
    except ReferenceError:
        return set()
    origins=set(manifest['turn_ids'])
    if origins and source['id']!=turn['id']:
        origins.add(source['id'])
    return origins


def translation_input(db,turn,material,limit,*,event_refs=None,public_only=False,version=CONTEXT_VERSION,base=None):
    unified = version == CONTEXT_VERSION
    turn=dict(turn)
    from persona_runtime.dialogue.message_origin import spoken
    current=speaking_members(db,turn)
    packet={'as_of':turn['created_at'],'current':[],'history':[],'references':[]}
    events={} if event_refs is None else event_refs
    def message(row):
        ref=events.setdefault(row['id'],max(events.values(),default=0)+1)
        time=row.get('time') or row.get('created_at')
        if not time:
            original=db.execute('SELECT created_at FROM temp.chat_history_events WHERE id=?',(row['id'],)).fetchone()
            time=original[0] if original else None
        return {'ref':ref,'time':time,**spoken(row)}
    bound=[r['id'] for r in current]+material['references']
    if db.execute('SELECT 1 FROM source_exclusions WHERE event_id IN (SELECT value FROM json_each(?))',
                  (encoded(bound),)).fetchone():
        raise RuntimeErrorBase('private_reply_source_changed')
    from persona_runtime.retrieval import three_way_route
    if three_way_route.enrolled(db,turn['id']):
        if not base:
            raise RuntimeErrorBase('jev_route_binding_changed')
        by_id={row['id']:row for row in current}
        packet['current']=[message(by_id[t['event']])|{'text':t['text']}
                           for t in three_way_route.checked(db,turn,base) if t['route']=='web']
        if not packet['current'] or len(encoded(packet))>limit:
            raise RuntimeErrorBase('jev_public_projection_invalid')
        return packet
    packet['current']=[message(row) for row in current]
    if unified or not public_only:
        packet['references']=[message(material['catalog'][ref])|{'kind':'message'} for ref in material['references']]
    if not unified and len(encoded(packet))>limit:
        raise RuntimeErrorBase('retrieval_input_budget')
    cap=db.execute("""SELECT json_extract(source_json,'$.retrieval_history_turns'),
        json_extract(source_json,'$.retrieval_complete_history'),json_extract(source_json,'$.retrieval_reference_focus')
        FROM private_reply_source_sets WHERE turn_id=?""",(turn['id'],)).fetchone()
    history_limit=cap[0] if cap and cap[0] is not None else 50
    complete_history=bool(cap and cap[1])
    if unified:
        history_limit = HISTORY_TURNS
        complete_history = True
    elif public_only or not history_limit:
        return packet
    from persona_runtime.dialogue.replies.output_history import source_sql
    history=db.execute(f"""SELECT t.id FROM turns t WHERE persona_id=? AND session_id=? AND channel=?
        AND (status='completed' OR EXISTS(SELECT 1 FROM {source_sql(db)} o WHERE o.turn_id=t.id))
        AND cancelled_at IS NULL AND rowid<(SELECT rowid FROM turns WHERE id=?)
        AND NOT EXISTS(SELECT 1 FROM source_exclusions x WHERE x.event_id IN (t.user_event_id,t.reply_event_id)
            OR x.event_id IN (SELECT m.event_id FROM input_batch_members m WHERE m.batch_id=t.input_batch_id))
        ORDER BY rowid DESC""",(turn['persona_id'],turn['session_id'],turn['channel'] if unified else 'desktop',turn['id']))
    readable=0
    with ordinary_materials.history_access(db,turn['session_id'],True):
        focus=reference_history(db,turn,material) if not unified and cap and cap[2] else set()
        for (origin,) in history:
            if not turn_usable(db,origin):
                continue
            rows=ordinary_materials._dialogue(db,turn,origin,{},True)
            excluded={r[0] for r in db.execute("""SELECT event_id FROM source_exclusions
                WHERE event_id IN (SELECT value FROM json_each(?))""",(encoded([r['id'] for r in rows]),))}
            visible=[row for row in rows if row['id'] not in excluded
                     and (complete_history or row['id'] not in material['references'])]
            if not visible:
                continue
            if not focus or origin in focus:
                packet['history'].insert(0,{'messages':[message(row) for row in visible]})
                if not unified and len(encoded(packet))>limit:
                    packet['history'].pop(0)
                    break
            readable+=1
            if readable==history_limit:
                break
    return packet


def references(packet):
    rows=list(packet['current'])
    for group in packet['history']:
        rows.extend(group['messages'])
    rows.extend(packet['references'])
    return {r['ref']:r for r in rows}


def translation(raw, packet):
    from persona_runtime.retrieval.web.search_v2_protocol import SearchV2Error, tool_arguments, wire_json

    refs = references(packet)
    issues = []
    grouped = {}
    if not isinstance(raw, dict) or raw.get('status')=='clarify' or raw.get('type')=='clarify':
        return {'status':'translation_unavailable','queries':[],'issues':['translation_protocol']}
    entries = raw.get('queries')
    if set(raw) != {'queries'} or not isinstance(entries,list):
        issues.append('translation_protocol')
    if not isinstance(entries,list):
        entries=[]
    for index, entry in enumerate(entries):
        text = entry.get('text') if isinstance(entry, dict) else None
        if not isinstance(text,str):
            issues.append([index,'invalid_query'])
            continue
        text=text.strip()
        try:
            tool_arguments({'function': {'name': 'web_search', 'arguments': wire_json({'query': text})}})
        except SearchV2Error:
            issues.append([index, 'invalid_query'])
            continue
        supplied = entry.get('refs')
        numbers = [n for n in supplied if type(n) is int and n in refs] if isinstance(supplied, list) else []
        if numbers != supplied or set(entry) != {'text','refs'}:
            issues.append([index, 'translation_fields'])
        item = grouped.setdefault(text, {'id': len(grouped)+1, 'text': text, 'refs': []})
        item['refs'] = list(dict.fromkeys(item['refs'] + numbers))
    return {'status': 'ready' if grouped else 'translation_unavailable', 'queries': list(grouped.values()),
            'issues': issues or ([] if grouped else ['empty_queries'])}


def check_context(db,turn,base,material,plan):
    if (not base['consent']['enabled'] or fingerprint(base['consent'])!=plan['consent']
            or not semantic.library.enabled(db,turn['persona_id'],turn['channel'])):
        raise RuntimeErrorBase('private_lookup_scope_changed')
    event_refs={}
    packet=translation_input(db,turn,material,plan['budget'],event_refs=event_refs,
                             public_only=plan.get('public_only',False),version=plan.get('context_version'),base=base)
    from persona_runtime.retrieval import three_way_route
    if three_way_route.enrolled(db,turn['id']) and plan['queries']!=span_queries(packet):
        raise RuntimeErrorBase('jev_public_projection_invalid')
    if fingerprint(packet)!=plan['context']:
        raise RuntimeErrorBase('private_lookup_scope_changed')
    if plan.get('context_version')==CONTEXT_VERSION:
        frozen=saved(db,turn['id'],'input')
        if (not frozen or frozen['refs']!=event_refs or frozen['sha256']!=plan['context']
                or frozen['packet']!=packet or frozen['consent']!=plan['consent']):
            raise RuntimeErrorBase('private_lookup_scope_changed')


def current_facts(db,turn,base,plan,assessment):
    output={}
    by_query={q['id']:q['text'] for q in plan['queries']}
    for row in assessment['items']:
        pins=row['facts']
        if pins:
            ids=[i for i,_ in pins]
            if plan.get('direct_material'):
                rows={f['id']:semantic.public_material(f) for f in semantic.recall_rows(db,turn,base,ids=ids)}
                found=[rows[i] for i in ids if i in rows]
                if 'filing_version' not in plan:
                    for fact,(_,digest) in zip(found,pins):
                        if fingerprint(fact)!=digest:
                            doc=db.execute('SELECT title,published_at,source_kind FROM local_knowledge_documents WHERE id=?',
                                           (fact['source_ids'][0],)).fetchone()
                            if doc:
                                fact.update(title=doc[0],date=doc[1],source_kind=doc[2])
            else:
                found=semantic.pinned(db,turn,base,by_query[row['id']],ids)
            if [[f['id'],fingerprint(f)] for f in found]!=pins:
                raise RuntimeErrorBase('private_reply_source_changed')
            output.update((f['id'],f) for f in found)
    return list(output.values())


def public_scope(flow,db,turn,base):
    return session_privacy.public_scope(db,flow.entry.config,base['instance'],turn['persona_id'],
                                        turn['session_id'],base['consent'])


async def collect_local(flow, turn, base, plan):
    """Recall readable passages without asking a model to approve them."""
    items = []
    for query in plan['queries']:
        with flow.store.connection() as db:
            rows = semantic.recall_rows(db,turn,base)
            from persona_runtime.retrieval.knowledge_filing import moment
            cutoff=moment(turn['created_at'])
            if cutoff is not None:
                rows=[r for r in rows if r.get('_observed') is None or r['_observed']<=cutoff]
        try:
            ranked = await asyncio.to_thread(semantic.rank,flow.store.paths,query['text'],rows,
                                             limit=3,minimum_score=-1.0) if rows else []
            state = 'available' if ranked else 'not_recalled'
        except RuntimeErrorBase as exc:
            if str(exc)!='local_knowledge_embedding_unavailable':
                raise
            ranked=[]
            state='local_embedding_unavailable'
        items.append({'id':query['id'], 'result':state,
                      'facts':[[row['id'],fingerprint(row)] for row in ranked]})
    return {'status':'recalled','items':items}


def direct_public_material(db, config, turn):
    """Pass receipt-bound retrieval output to the writer without a source verdict."""
    from persona_runtime.retrieval.private_lookup import evidence
    from persona_runtime.retrieval.web.search_v2_knowledge import read_brief
    tid,pid,sid=turn['id'],turn['persona_id'],turn['session_id']
    live=evidence(db,pid,sid,tid,active_turn=tid)
    if not live or not live.get('sources'):
        return None
    brief=read_brief(db,config,pid,sid,tid)
    from persona_runtime.retrieval.retrieval_freshness import chronology, historical, moment, order, page_dates
    plan=saved(db,tid,'plan') or {}
    query=' '.join(r['text'] for r in [*plan.get('current',[]),*plan.get('queries',[])])
    as_of=moment(turn['created_at'])
    rows=[row|{k:v for k,v in page_dates(row.get('content')).items() if not row.get(k)}
          for row in live['sources']]
    dated={row['url']:row['date'] for row in rows if moment(row.get('date')) is not None}
    rows=[row|{'date':dated[row['url']]} if not row.get('date') and row['url'] in dated else row for row in rows]
    rows=order(rows,as_of,query)
    compact={'notes':brief['text'][:6000] if brief else '', 'sources':[]}
    if as_of is not None and not historical(query):
        from datetime import datetime,timezone
        compact['as_of']=datetime.fromtimestamp(as_of,timezone.utc).date().isoformat()
        priorities=[chronology(row,as_of) for row in rows]
        if priorities and (min(priorities)<.25 or max(priorities)-min(priorities)>.35):
            compact['notes']=compact['notes'][:1500]
    observed=[r['acquired_at'] for r in rows if moment(r.get('acquired_at')) is not None]
    versioned=bool(plan.get('filing_version'))
    if observed and versioned:
        compact['acquired_at']=max(observed,key=moment)
    versions={}
    for row in rows:
        versions.setdefault(row['url'],[]).append(row)
    # Prefer the richest representation at the same reporting time.
    if as_of is not None and not historical(query):
        for group in versions.values():
            group.sort(key=lambda r:(-chronology(r,as_of),r['kind']!='page_content'))
    for original in rows:
        row=versions[original['url']].pop(0)
        text=row.get('content') or row.get('summary')
        if not text:
            continue
        entry={key:row[key] for key in ('title','url','date','kind','acquired_at','updated_at') if key in row}
        if not versioned:
            entry.pop('acquired_at',None)
            entry.pop('updated_at',None)
        if as_of is not None and not historical(query):
            entry['time_priority']=round(chronology(row,as_of),6)
        entry['text']=text[:850]
        proposed=compact['sources']+[entry]
        if len(encoded(proposed))>6500:
            break
        compact['sources']=proposed
    return compact


def span_queries(packet):
    parsed=translation({'queries':[{'text':r['text'],'refs':[r['ref']]} for r in packet['current']]},packet)
    if parsed['issues'] or not parsed['queries']:
        raise RuntimeErrorBase('jev_public_projection_invalid')
    return parsed['queries']


async def decide(flow,turn,base,material,target,web_allowed):
    from persona_runtime.retrieval import private_lookup
    from persona_runtime.retrieval import three_way_route
    tid=turn['id']
    limit=budget(flow,'translate')
    with flow.store.connection(write=True) as db:
        if not base['consent']['enabled']:
            raise RuntimeErrorBase('private_cloud_provider_not_authorized')
        scope=public_scope(flow,db,turn,base)
        if web_allowed and scope['enabled'] and scope['protocol']==session_privacy.PUBLIC_QUESTION_SCOPE and private_lookup.enabled(db,turn['persona_id'],turn['channel']):
            from persona_runtime.retrieval.knowledge_filing import new_search
            new_search(db,tid)
            queued=freeze(db,tid,'queued',{'target':target,'scope':scope,'basis':private_lookup._basis(base,material)})
            if not private_lookup.notice_ready(db,tid):
                notice=private_lookup.notice(db,tid) if turn['channel']=='qq' else None
                if notice and notice['state'] in ('complete','closed','unknown'):
                    raise RuntimeErrorBase('search_notice_not_fully_presented')
                return
        event_refs={}
        typed=three_way_route.enrolled(db,tid)
        packet=translation_input(db,turn,material,limit,event_refs=event_refs,base=base)
        digest=fingerprint(packet)
        freeze(db,tid,'input',{'version':CONTEXT_VERSION,'packet':packet,'refs':event_refs,
                               'consent':fingerprint(base['consent']),'scope':scope,'sha256':digest})
    def check(db):
        live_refs={}
        if (fingerprint(translation_input(db,turn,material,limit,event_refs=live_refs,base=base))!=digest or live_refs!=event_refs
                or public_scope(flow,db,turn,base)!=scope):
            raise RuntimeErrorBase('private_reply_source_changed')
    with flow.store.connection() as db:
        plan=saved(db,tid,'plan')
    if plan is None:
        from persona_runtime.foundation.call_limits import CallLimitPending
        try:
            if typed:
                queries=span_queries(packet)
                parsed={'queries':queries,'status':'ready','issues':[]}
            else:
                raw=await flow._decision(tid,0,'retrieval.translate',packet,(),base,material,
                                         structured='translate',check_evidence=check)
                parsed=translation(raw,packet)
        except CallLimitPending as exc:
            parsed={'status':'translation_unavailable','queries':[],'issues':['quota_'+exc.reason]}
        with flow.store.connection(write=True) as db:
            check(db)
            raw_recall=db.execute('SELECT raw_recall FROM web_filing_settings').fetchone()[0]
            plan=parsed|{'budget':limit,'context_version':CONTEXT_VERSION,'context':digest,
                         'current':packet['current'],'consent':fingerprint(base['consent']),
                         'direct_material':True,'filing_version':int(not raw_recall),'freshness':1}
            freeze(db,tid,'plan',plan)
    elif plan.get('context_version')!=CONTEXT_VERSION or plan['context']!=digest:
        raise RuntimeErrorBase('private_lookup_scope_changed')
    if plan['status']=='ready':
        result=await collect_local(flow,turn,base,plan)
    else:
        result={'status':plan['status'],'items':[]}
    with flow.store.connection() as db:
        gaps=[v['id'] for v in result['items']]
        allow_public=(web_allowed and scope['enabled'] and scope['protocol']==session_privacy.PUBLIC_QUESTION_SCOPE
                      and private_lookup.enabled(db,turn['persona_id'],turn['channel']))
    allowed=gaps if allow_public else []
    fallback=bool(not typed and allow_public and not plan['queries'])
    with flow.store.connection(write=True) as db:
        _,live,actual=flow._snapshot(db,tid)
        if live!=base or actual!=material:
            raise RuntimeErrorBase('private_lookup_scope_changed')
        check_context(db,turn,base,material,plan)
        facts=current_facts(db,turn,base,plan,result)
        task=None
        if allowed or fallback:
            if scope!=public_scope(flow,db,turn,base) or not private_lookup.enabled(db,turn['persona_id'],turn['channel']):
                raise RuntimeErrorBase('private_lookup_scope_changed')
            from persona_runtime.retrieval.web.search_v2_protocol import public_page
            try:
                if typed:
                    projection=next(({'url':q['text']} for q in plan['queries']
                                     if q['text'].startswith(('http://','https://'))),None)
                else:
                    projection,_=private_lookup.projection(db,dict(turn),material['current'],True)
                url=public_page(projection['url']) if projection and projection.get('url') else None
            except RuntimeErrorBase as exc:
                if str(exc) not in ('public_web_address_required','search_v2_public_url_required'):
                    raise
                url=None
            texts=[plan['queries'][i-1]['text'] for i in allowed]
            task={'question':'\n'.join(texts or [r['text'] for r in packet['current']])}
            if url:
                task.update(intent='read_link',url=url)
        freeze(db,tid,'batch',{'items':allowed,'scope':scope,'fallback':fallback})
        freeze(db,tid,'local',result)
        state='ready' if task else 'none'
        db.execute('INSERT INTO private_lookup_intents VALUES(?,?,?,?,?,?,?,?,?,?)',
                   (tid,encoded(target),'session','retrieve',private_lookup._basis(base,material),None,
                    state,encoded(task) if task else None,None,base['consent']['revision']))
        full=bool(result['items']) and all(r['result']=='complete' for r in result['items'])
        outcome='hit' if full else 'partial' if facts else 'miss'
        db.execute('INSERT INTO local_knowledge_reads VALUES(?,?,?,?,?,?)',
                   (tid,fingerprint(plan),outcome,encoded([f['id'] for f in facts]),turn['created_at'],None))
        for prefix,value in [('private.study.version.',encoded(flow.providers.version)),
                             ('private.study.structured.','true'),('private.study.revisions.','true'),
                             ('private.semantic.turn.','true')]:
            db.execute('INSERT INTO knowledge_control VALUES(?,?)',(prefix+tid,value))


def check_item(flow,db,turn,base,item):
    plan=saved(db,turn['id'],'plan')
    batch=saved(db,turn['id'],'batch')
    root,live,material=flow._snapshot(db,turn['id'])
    if (live!=base or item not in batch['items'] or not batch['scope']['enabled']
            or public_scope(flow,db,turn,base)!=batch['scope']):
        raise RuntimeErrorBase('private_lookup_scope_changed')
    check_context(db,root,base,material,plan)
    if not plan.get('direct_material'):
        raise RuntimeErrorBase('pcar_legacy_message_chain_incompatible')
    if plan.get('context_version')!=CONTEXT_VERSION:
        raise RuntimeErrorBase('pcar_legacy_message_chain_incompatible')
    return plan['queries'][item-1]['text']


def init_item_calls(db):
    db.execute("""CREATE TABLE IF NOT EXISTS retrieval_item_calls (
        turn_id TEXT NOT NULL REFERENCES private_lookup_intents(turn_id), item_id INTEGER NOT NULL CHECK(item_id>0),
        step TEXT NOT NULL CHECK(step IN ('native','search','fetch')), query_hash TEXT NOT NULL,
        attempt_id TEXT UNIQUE NOT NULL REFERENCES private_lookup_calls(attempt_id) ON DELETE CASCADE,
        PRIMARY KEY(turn_id,item_id,step))""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS retrieval_item_sealed BEFORE UPDATE ON retrieval_item_calls
        BEGIN SELECT RAISE(ABORT,'immutable retrieval item'); END""")
    db.execute("DROP TRIGGER IF EXISTS retrieval_item_retained")
    db.execute("""CREATE TRIGGER IF NOT EXISTS retrieval_item_retained_v2 BEFORE DELETE ON retrieval_item_calls
        WHEN NOT EXISTS(SELECT 1 FROM knowledge_control WHERE key='private.lookup.unsent.'||OLD.attempt_id)
        AND NOT EXISTS(SELECT 1 FROM desktop_stage_attempts WHERE attempt_id=OLD.attempt_id AND turn_id=OLD.turn_id
        AND stage='lookup' AND outcome='terminal' AND operation IS NOT NULL AND archived IS NOT NULL)
        BEGIN SELECT RAISE(ABORT,'retained retrieval item'); END""")


def handoff(db,turn,base,plan,result):
    tid=turn['id']
    paper=db.execute('SELECT outcome FROM private_lookup_records WHERE turn_id=?',(tid,)).fetchone()
    items=[]
    states={}
    from persona_runtime.retrieval.web.search_v2_knowledge import handoff as external_handoff
    external=external_handoff(db,tid) if paper else None
    if paper and not external:
        for row in db.execute("""SELECT i.item_id,c.state,c.result_json,i.step FROM retrieval_item_calls i
            JOIN private_lookup_calls c ON c.attempt_id=i.attempt_id WHERE i.turn_id=?""",(tid,)):
            data=json.loads(row[2] or '{}')
            has_sources=bool(data.get('sources') and (row[3]!='native' or data.get('tool_calls')))
            states.setdefault(row[0],[]).append((row[1],has_sources))
    for q in plan['queries']:
        state=next((r for r in result['items'] if r['id']==q['id']),None)
        receipts=states.get(q['id'],[])
        tool='not_dispatched'
        if external and q['id'] in external['owner']['items']:
            if plan.get('context_version')==CONTEXT_VERSION:
                index=external['owner']['items'].index(q['id'])
                initial=next((r for r in external['calls'] if r['operation']==f'initial:{index}'),None)
                if initial:
                    tool={'complete':'acquired','empty':'empty'}.get(initial['state'],'failed')
            elif paper['outcome']=='acquired':
                tool='acquired'
            elif any(r['kind'] in ('search','fetch') and r['state']=='empty' for r in external['calls']):
                tool='empty'
            elif external['accounting']['tools']['physical_or_unknown']:
                tool='failed'
        elif receipts:
            if any(s=='received' and has_sources for s,has_sources in receipts):
                tool='acquired'
            elif any(s=='received' for s,v in receipts):
                tool='empty'
            else:
                tool='failed'
        item={'id':q['id'],'question':q['text'],
              'result':('available' if plan.get('direct_material') and tool=='acquired'
                        else state['result'] if state else result['status']),
              'facts':[i for i,_ in state['facts']] if state else [],'tool':tool}
        reason=saved(db,tid,f"item.{q['id']}.skip") or saved(db,tid,f"item.{q['id']}.fallback")
        if reason:
            item['tool_reason']=reason
        items.append(item)
    actions={q['tool'] for q in items}
    tool=next((state for state in ('acquired','failed','empty') if state in actions),'not_dispatched')
    out={'status':result['status'],'items':items,'tool':tool}
    if plan.get('context_version')==CONTEXT_VERSION and external:
        out['stop_reason']=external['stop_reason']
        calls=[r for r in external['calls'] if r['kind'] in ('search','fetch')]
        out['tool']=('acquired' if paper['outcome']=='acquired' else 'empty' if any(r['state']=='empty' for r in calls) else 'failed' if calls else 'not_dispatched')
    if result['status']=='clarify':
        out['anchors']=plan['anchors']
    return out


async def finish(flow,turn,base,material,context):
    from persona_runtime.retrieval import private_lookup
    from persona_runtime.retrieval import three_way_route
    tid=turn['id']
    with flow.store.connection() as db:
        plan=saved(db,tid,'plan')
        typed=three_way_route.enrolled(db,tid)
        batch=saved(db,tid,'batch')
        check_context(db,turn,base,material,plan)
        local=saved(db,tid,'local')
        paper=db.execute('SELECT outcome FROM private_lookup_records WHERE turn_id=?',(tid,)).fetchone()
        queued=bool(batch['items'] or batch.get('fallback'))
        if queued and public_scope(flow,db,turn,base)!=batch['scope']:
            raise RuntimeErrorBase('private_lookup_scope_changed')
        if queued and not paper:
            notice=private_lookup.notice(db,tid)
            if not notice:
                return context|{'phase':'search_notice','status':'before_search','explicit_long':False}
            if not private_lookup.notice_ready(db,tid):
                if notice['state'] in ('unknown','closed'):
                    raise RuntimeErrorBase('search_notice_not_fully_presented')
                return None
    from persona_runtime.retrieval.answer_knowledge import context_for,first_answer_in_recent_turns
    topic=' '.join(q['text'] for q in plan['queries']) or ' '.join(m['text'] for m in plan['current'])
    memory={} if typed else await context_for(flow,turn,base,topic)
    if turn['channel']=='desktop' and queued and not paper and memory and getattr(flow.providers,'can_recall_answer',lambda:False)():
        with flow.store.connection() as db:
            remembered=db.execute("""SELECT p.state FROM expression_speech_units u
               JOIN expression_speech_publications p ON p.utterance_id=u.id
               WHERE u.turn_id=? AND u.phase='search_recall'""",(tid,)).fetchone()
            skip=saved(db,tid,'recall_skip')
            if (not remembered and not skip
                    and not first_answer_in_recent_turns(db,turn,memory['answered_ids'])):
                return context|memory|{'phase':'search_recall','status':'before_search','explicit_long':False}
            if remembered and remembered[0] in ('pending','partial'):
                return None
    if queued and not paper:
        if not await acquire(flow,turn,base,batch['items']):
            return None
    result=local
    with flow.store.connection() as db:
        paper=db.execute('SELECT outcome FROM private_lookup_records WHERE turn_id=?',(tid,)).fetchone()
        got=bool(paper and paper[0]=='acquired')
    if not plan.get('direct_material'):
        raise RuntimeErrorBase('pcar_legacy_message_chain_incompatible')
    with flow.store.connection(write=True) as db:
        check_context(db,turn,base,material,plan)
        facts=current_facts(db,turn,base,plan,result)
        summary=handoff(db,turn,base,plan,result)
        material=direct_public_material(db,flow.entry.config,turn) if got else None
        from persona_runtime.retrieval.answer_knowledge import owner_for,recent_sources
        owner=owner_for(flow,db,turn,base)
        if not typed and owner and topic.strip():
            candidates=recent_sources(db,flow.entry.config,owner,topic,flow.store.paths.home)
            if candidates:
                memory |= {'material_owner':owner,'previous_material':[
                    {k:v for k,v in row.items() if k not in ('text','title')} for row in candidates]}
    return context|memory|{'status':'material_available' if facts or material or memory else 'insufficient',
                    'facts':facts,'j5_receipt':None,'lookup_outcome':'studied' if got else summary['status'],
                    'retrieval':summary,'lookup_material_ref':tid if material else None}


async def acquire(flow,turn,base,items):
    from persona_runtime.retrieval import private_lookup as lookup
    from persona_runtime.retrieval.web.search_v2_knowledge import acquire_candidate, acquire_formal, bound as external_bound
    candidate=getattr(flow.providers,'external_search_candidate',None)
    if candidate is not None:
        return await acquire_candidate(flow,turn,base,items,candidate)
    with flow.store.connection() as db:
        formal = db.execute("""SELECT 1 FROM private_reply_source_sets WHERE turn_id=?
            AND json_extract(source_json,'$.private_search_backend')='external'""", (turn['id'],)).fetchone()
        if not formal and external_bound(db,turn['id']):
            raise RuntimeErrorBase('search_v2_candidate_required_for_resume')
    if formal:
        return await acquire_formal(flow,turn,base,items)
    raise RuntimeErrorBase('pcar_legacy_message_chain_incompatible')
