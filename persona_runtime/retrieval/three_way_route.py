"""Source-bound Jev choices. Only the selected current spans may become public tasks."""
import hashlib
import json
import math
import re

from persona_runtime.persistence.archive import encoded,fingerprint
from persona_runtime.foundation.models import RuntimeErrorBase

VERSION='jev-source-route-v3'
ROUTES=('web','memory','none')
# Keep URLs intact. The offsets are Unicode code point offsets in the original message.
_SEPARATOR=re.compile(r'https?://[^\s，。？！；]+|[；;\r\n，,]+|[。？！!?]+(?=[^（）()\s]|[^\S\r\n]+[^（）()\s])')


def segments(text):
    start=0
    for match in _SEPARATOR.finditer(text):
        if match.group().startswith(('https://','http://')):
            continue
        end=match.start()
        if match.group()[0] in '。？！!?':
            end=match.end()
        yield from trimmed(text,start,end)
        start=match.end()
    yield from trimmed(text,start,len(text))


def trimmed(text,start,end):
    while start<end and text[start].isspace():
        start+=1
    while end>start and text[end-1].isspace():
        end-=1
    if start<end:
        yield start,end


def inputs(messages):
    from persona_runtime.dialogue.message_origin import spoken
    current=[spoken(m,role='user') for m in messages]
    units=[]
    for i,message in enumerate(current,1):
        for start,end in segments(message['text']):
            units.append({'id':'s'+str(len(units)+1),'message':i,'start':start,'end':end,
                          'text':message['text'][start:end], 'message_origin':message['message_origin']})
    if not 1<=len(units)<=32:
        raise RuntimeErrorBase('jev_route_unit_budget')
    return {'current':current,'units':units}


def request(model, state, preset):
    if (not isinstance(preset,dict) or set(preset)!={'instructions','criteria'} or not isinstance(preset['criteria'],dict)
            or set(preset['criteria'])!=set(ROUTES)
            or not all(isinstance(s,str) and s.strip() for s in (preset['instructions'],*preset['criteria'].values()))):
        raise RuntimeErrorBase('jev_route_preset_invalid')
    body={'model':model['name'],'state':state,'questions':{
        u['id']:{'type':'choice','instructions':preset['instructions']+' 当前判断 '+u['id']+'。',
                 'criteria':preset['criteria']} for u in state['units']}}
    if len(encoded(body))>model['max_input_chars']:
        raise RuntimeErrorBase('jev_input_budget_exceeded')
    return body


def parse(raw, state):
    def unique(pairs):
        result=dict(pairs)
        if len(result)!=len(pairs):
            raise ValueError('duplicate_field')
        return result
    try:
        answers=json.loads(raw,object_pairs_hook=unique)['answers']
        if not isinstance(answers,dict) or set(answers)!={u['id'] for u in state['units']}:
            raise ValueError()
        result=[]
        for u in state['units']:
            a=answers[u['id']]
            probs=a['probabilities']
            if (a['type']!='choice' or a['choice'] not in ROUTES or set(probs)!=set(ROUTES)
                    or any(type(v) not in (float,int) or not math.isfinite(v) or not 0<=v<=1 for v in probs.values())
                    or not math.isclose(sum(probs.values()),1,abs_tol=.001)):
                raise ValueError()
            result.append(a['choice'])
        return result
    except (TypeError,ValueError,KeyError):
        raise RuntimeErrorBase('jev_route_response_invalid') from None


def project(messages,state,choices):
    if state!=inputs(messages) or not isinstance(choices,list) or len(choices)!=len(state['units']):
        raise RuntimeErrorBase('jev_route_binding_changed')
    tasks=[]
    for unit,choice in zip(state['units'],choices):
        if choice not in ROUTES:
            raise RuntimeErrorBase('jev_route_response_invalid')
        msg=messages[unit['message']-1]
        tasks.append({'route':choice,'event':msg['id'],'start':unit['start'],'end':unit['end'],'text':unit['text']})
    return tasks


def public_queries(tasks):
    return list(dict.fromkeys(t['text'] for t in tasks if t['route']=='web'))


def enrolled(db,tid):
    row=db.execute("""SELECT json_extract(source_json,'$.retrieval_route_version')
        FROM private_reply_source_sets WHERE turn_id=?""",(tid,)).fetchone()
    if row and row[0] is not None and row[0]!=VERSION:
        raise RuntimeErrorBase('jev_route_version_changed')
    return bool(row and row[0])


def current_messages(db,turn,target):
    from persona_runtime.dialogue.turn_input import speaking_members
    rows=speaking_members(db,dict(turn))
    return [row for row in rows if row['id']==target] or rows


def route_plan(db,turn,base,target):
    tid=turn['id']
    from persona_runtime.retrieval import source_plan
    if source_plan.enrolled(db,tid):
        return source_plan.compose(db,turn,base,target)
    row=db.execute("""SELECT attempt_id,state,usage_json,result_json FROM private_reply_nodes
        WHERE turn_id=? AND draft=0 AND node='J4'""",(tid,)).fetchone()
    if not row or row['state']!='received':
        raise RuntimeErrorBase('jev_route_receipt_required')
    usage=json.loads(row['usage_json'] or '{}')
    if usage.get('version')!=VERSION or not usage.get('wire_digest'):
        raise RuntimeErrorBase('jev_route_receipt_required')
    messages=current_messages(db,turn,target)
    tasks=project(messages,inputs(messages),json.loads(row['result_json']))
    return {'version':VERSION,'scope':[base['instance'],turn['persona_id'],turn['session_id'],tid],
            'revision':turn['execution_revision'],'consent':fingerprint(base['consent']),'target':target,
            'attempt':row['attempt_id'],'wire':usage['wire_digest'],'tasks':tasks}


def checked(db,turn,base):
    from persona_runtime.retrieval.single_retrieval import saved
    plan=saved(db,turn['id'],'routing')
    if not enrolled(db,turn['id']) or not plan or plan!=route_plan(db,turn,base,plan['target']):
        raise RuntimeErrorBase('jev_route_binding_changed')
    return plan['tasks']


def allows_web(db,turn,base,legacy='retrieve'):
    if enrolled(db,turn['id']):
        return bool(public_queries(checked(db,turn,base)))
    return bool(db.execute("""SELECT 1 FROM private_reply_nodes WHERE turn_id=? AND draft=0
        AND node='J4' AND state='received' AND result_json=?""",(turn['id'],encoded(legacy))).fetchone())


async def decide(flow,turn,base,material,target):
    from persona_runtime.retrieval import single_retrieval
    from persona_runtime.retrieval import source_plan
    with flow.store.connection() as db:
        grounding=source_plan.enrolled(db,turn['id'])
        messages=current_messages(db,turn,target)
    if grounding:
        return await source_plan.decide(flow,turn,base,material,target)
    state=inputs(messages)
    await flow._decision(turn['id'],0,'J4',state,(),base,material,structured='route3')
    with flow.store.connection(write=True) as db:
        _,live,actual=flow._snapshot(db,turn['id'])
        if live!=base or actual!=material:
            raise RuntimeErrorBase('jev_route_binding_changed')
        plan=route_plan(db,turn,base,target)
        single_retrieval.freeze(db,turn['id'],'routing',plan)
    return public_queries(plan['tasks'])


def memory_scope(turn,base):
    origin=base.get('qq_origin') or {}
    return {'persona_id':turn['persona_id'],'channel':turn['channel'],
            'bot':origin.get('bot',''),'peer':origin.get('sender','')}


async def prepare_memory(flow,turn,base,tasks):
    from persona_runtime.memory import memory_specialist
    from persona_runtime.retrieval import single_retrieval
    from persona_runtime.dialogue import quote_context
    from persona_runtime.memory.memory_recall import MemoryRecall
    args=memory_scope(turn,base)|{'session_id':turn['session_id']}
    tid=turn['id']
    pid,sid=turn['persona_id'],turn['session_id']
    api=MemoryRecall(flow.store)
    events=list(dict.fromkeys(t['event'] for t in tasks if t['route']=='memory'))
    if not events:
        return []
    refs=[]
    with flow.store.connection() as db:
        row=db.execute("""SELECT json_extract(source_json,'$.retrieval_memory_focus')
            FROM private_reply_source_sets WHERE turn_id=?""",(tid,)).fetchone()
        use_focus=bool(row and row[0]==1)
        if use_focus and checked(db,turn,base)!=tasks:
            raise RuntimeErrorBase('jev_route_binding_changed')
        window=quote_context.read(db,dict(turn))
    for event in events:
        if window and window['input_event_id']==event:
            refs.append({'event':event,'state':'exact_message_window','digest':quote_context.source_digest(window)})
            continue
        from persona_runtime.dialogue import source_evidence
        with flow.store.connection() as db:
            plan=single_retrieval.saved(db,tid,'routing')
            bound=source_evidence.resolve(db,turn,base,event,plan) if plan and plan.get('source_contract') else None
        if bound:
            refs.append(bound)
            continue
        own=[t for t in tasks if t['event']==event]
        ranges=([[t['start'],t['end']] for t in own if t['route']=='memory']
                if any(t['route']=='web' for t in own) else None)
        focus=None
        if use_focus:
            focus=[{'id':f's{i}','start':t['start'],'end':t['end']} for i,t in enumerate(tasks,1)
                   if t['event']==event and t['route']=='memory']
        data=api.prepare(**args,question_id='event:'+event,question_ranges=ranges,memory_focus=focus)
        record=memory_specialist.registered(flow.entry.config,pid,sid,'recall')
        ref={'event':event,'receipt':data['receipt']}
        if record is None:
            refs.append(ref|{'state':'specialist_unavailable','reason':'not_registered'})
            continue
        try:
            result=await api.select(data['receipt'],**args)
        except (TimeoutError,OSError):
            refs.append(ref|{'state':'specialist_unavailable','reason':'transport_unsettled'})
        except RuntimeErrorBase as exc:
            from persona_runtime.providers.contracts import ModelError
            if str(exc) not in ('memory_specialist_budget','memory_specialist_unreviewed_request',
                                'memory_specialist_dispatch_unsettled','memory_specialist_archived_selection','memory_specialist_output_invalid',
                                'memory_specialist_item_invalid','memory_specialist_source_unknown',
                                'memory_specialist_quote_invalid','memory_specialist_quote_not_unique') and not isinstance(exc,ModelError):
                raise
            refs.append(ref|{'state':'specialist_unavailable','reason':type(exc).__name__ if isinstance(exc,ModelError) else str(exc)})
        else:
            refs.append(ref|{'state':result['state'],'origin':'flash.'+record['reviewed_digest']})
    if refs:
        with flow.store.connection(write=True) as db:
            if checked(db,turn,base)!=tasks:
                raise RuntimeErrorBase('jev_route_binding_changed')
            single_retrieval.freeze(db,tid,'memory',refs)
    return refs


def memory_material(db,config,turn,base,refs):
    from persona_runtime.memory import memory_specialist
    from persona_runtime.retrieval import single_retrieval
    from persona_runtime.persistence.archive import scope
    from persona_runtime.memory.memory_recall import MemoryRecall
    key=scope(**memory_scope(turn,base))
    sid=turn['session_id']
    tasks=checked(db,turn,base)
    events=list(dict.fromkeys(t['event'] for t in tasks if t['route']=='memory'))
    if ([r['event'] for r in refs]!=events or single_retrieval.saved(db,turn['id'],'memory')!=refs):
        raise RuntimeErrorBase('jev_route_binding_changed')
    evidence=[]
    for ref in refs:
        if ref['state']=='exchange_sources':
            from persona_runtime.dialogue import source_evidence
            evidence.append(source_evidence.handoff(db,turn,base,ref,single_retrieval.saved(db,turn['id'],'routing')))
            continue
        if ref['state']=='exact_message_window':
            from persona_runtime.dialogue import quote_context
            window=quote_context.read(db,dict(turn))
            if not window or window['input_event_id']!=ref['event'] or quote_context.source_digest(window)!=ref['digest']:
                raise RuntimeErrorBase('reference_source_changed')
            # The writer already consumes this verified window once in its quote context.
            continue
        binding=MemoryRecall._binding(db,ref['receipt'],key,sid)
        if binding['question'][0]!='event:'+ref['event']:
            raise RuntimeErrorBase('memory_recall_scope_changed')
        if 'origin' not in ref:
            evidence.append({'state':ref['state'],'items':[]})
            continue
        record=memory_specialist.registered(config,turn['persona_id'],sid,'recall')
        if not record or ref['origin']!='flash.'+record['reviewed_digest']:
            raise RuntimeErrorBase('memory_specialist_binding_changed')
        result=MemoryRecall.read_result(db,ref['receipt'],key,sid,ref['origin'])
        if result['state']!=ref['state']:
            raise RuntimeErrorBase('memory_recall_scope_changed')
        from persona_runtime.memory.memory_recall import _exact
        from persona_runtime.dialogue.sessions.owner_window import for_receipt
        window=for_receipt(db,binding)
        originals={item['message_id']:(window.prior(item['message_id'],digest=item['digest']) if window else
                   _exact(db,key,sid,item['message_id'],expected_digest=item['digest'])) for item in result['items']}
        other_sessions={r['session_id'] for r in originals.values()}-{sid}
        if other_sessions:
            from persona_runtime.dialogue.sessions import session_privacy
            from persona_runtime import main_reply
            row=db.execute('SELECT data FROM chatlog.recall_calls WHERE slot=?',(MemoryRecall.selection_key(binding),)).fetchone()
            selection=json.loads(row[0]) if row else {}
            cfg=config.load()
            destinations=session_privacy.recipients(config,cfg)
            writer=json.loads(turn['model_snapshot']).get(main_reply.MARKER)
            for source_sid in other_sessions:
                grant=session_privacy.current(db,config,cfg,turn['persona_id'],source_sid,destinations)
                if (not grant['enabled'] or selection.get('grants',{}).get(source_sid)!=grant['revision']
                        or writer and not session_privacy.writer_consent(db,config,cfg,turn['persona_id'],source_sid,writer)['enabled']):
                    raise RuntimeErrorBase('memory_specialist_session_consent_required')
        evidence.append(result|{'items':[item|{'message_origin':originals[item['message_id']]['message_origin']}
                                         for item in result['items']]})
    return evidence


def registration_path(config,base):
    from persona_runtime.characters.character_embedding import safe_path
    home=config.paths.home
    return safe_path(home,home/'private/jev-route-v3'/fingerprint([base['persona'],base['session']])/'registration.json')


def focus_enabled(config,base):
    from persona_runtime.characters.character_embedding import safe_path
    registration=registration_path(config,base)
    marker=safe_path(config.paths.home,registration.with_name('memory-focus.json'))
    if not marker.is_file():
        return False
    record=json.loads(registration.read_bytes())
    spec=record['spec']
    scope=[base['instance'],base['persona'],base['session']]
    expected={'version':1,'scope':scope,'route_registration':fingerprint(spec)}
    if (json.loads(marker.read_bytes())!=expected or spec['scope']!=scope
            or record['reviewed_digest']!=expected['route_registration']):
        raise RuntimeErrorBase('jev_route_binding_changed')
    return True


def requested(providers,base):
    value=getattr(providers,'three_way_retrieval',False)
    return value(base) if callable(value) else bool(value)


def authorize(config,base,state):
    from persona_runtime.retrieval.knowledge_routing import configured_model
    from persona_runtime.dialogue.sessions.session_privacy import destination
    path=registration_path(config,base)
    if not path.is_file():
        raise RuntimeErrorBase('jev_route_review_required')
    try:
        record=json.loads(path.read_bytes())
        spec=record['spec']
        if (not isinstance(spec,dict) or set(spec)!={'scope','recipient','version','preset','requests'}
                or not isinstance(spec['requests'],list) or not spec['requests']
                or not all(isinstance(item,str) and re.fullmatch('[0-9a-f]{64}',item) for item in spec['requests'])):
            raise ValueError()
    except (ValueError,TypeError,KeyError):
        raise RuntimeErrorBase('jev_route_registration_invalid') from None
    model=configured_model(config.paths)
    body=request(model,state,spec['preset'])
    if (not base['consent']['enabled'] or spec['version']!=VERSION or spec['scope']!=[base['instance'],base['persona'],base['session']]
            or record.get('reviewed_digest')!=fingerprint(spec) or spec['recipient']!=destination(config,model)
            or model['name']!='jev-1.14.0' or model['base_url'].rstrip('/')!='https://api.typesafe.ai/v1'
            or fingerprint(body) not in spec['requests']):
        raise RuntimeErrorBase('jev_route_unreviewed_request')
    return model,body


def bind(flow,base,state):
    from persona_runtime.retrieval.knowledge_routing import binding
    from persona_runtime.retrieval.web.knowledge_web_decision import usage
    provider=flow.providers
    model,body=authorize(flow.entry.config,base,state)
    async def choose(_attempt):
        current,wire=authorize(flow.entry.config,base,state)
        if current!=model or wire!=body:
            raise RuntimeErrorBase('jev_route_binding_changed')
        with flow.store.connection() as db:
            _,live=flow.entry._binding(db,base['turn'],base['phase'])
            if live!=base:
                raise RuntimeErrorBase('jev_route_binding_changed')
        key=binding(model)
        if key not in provider.connections:
            provider.connections[key]=provider.jev_factory(model)
        timing={}
        status,raw=await provider.connections[key].complete(body,on_dispatch=lambda _:None,on_receipt=lambda _:None,
                                                           diagnostics=timing.update)
        audit={'http_status':status,'timing':timing,'raw_sha256':hashlib.sha256(raw.encode()).hexdigest()}
        if status!=200:
            return None,audit
        try:
            choices=parse(raw,state)
        except RuntimeErrorBase:
            return None,audit
        return choices,audit|{'usage':usage(json.loads(raw))}
    return choose,{'version':VERSION,'wire_digest':fingerprint(body)}
