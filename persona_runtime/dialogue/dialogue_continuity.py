"""Carry verified original exchanges behind a prior message when this turn refers back to it."""
import asyncio
import json
import re
from datetime import datetime

from persona_runtime.characters.disposition import decision_sources as sources
from persona_runtime.dialogue import dialogue_stance
from persona_runtime.retrieval import single_retrieval as ledger
from persona_runtime.dialogue import source_evidence
from persona_runtime.retrieval import source_plan, three_way_route as routing
from persona_runtime.persistence.archive import encoded,fingerprint
from persona_runtime.memory.memory_specialist import MAX_ITEMS,MAX_SOURCE_CHARS
from persona_runtime.foundation.models import RuntimeErrorBase
from persona_runtime.persistence.transcript import read_messages

QUOTATION=re.compile(r'“([^”\r\n]+)”|「([^」\r\n]+)」|『([^』\r\n]+)』|‘([^’\r\n]+)’|"([^"\r\n]+)"')
PREFIX='continuity.'


def explicit_reference(members,recent,original):
    """One quoted span must address a unique complete prior reply in the readable window."""
    spoken={r['id']:r['text'] for r in recent if r['role'] in ('assistant','persona')}
    for member in members:
        for match in QUOTATION.finditer(member['text']):
            span=match.group(match.lastindex).strip()
            if span and [eid for eid,body in spoken.items() if span in body]==[original]:
                return True
    return False


def _at(db,turn,base,members):
    from persona_runtime.dialogue.sessions.owner_window import for_turn
    window=for_turn(db,turn)
    if window:
        from persona_runtime.persistence.transcript import TranscriptService
        active={r['event_id']:r for r in window.current}
        if any(m['id'] not in active or active[m['id']]['text']!=m['text'] for m in members):
            raise RuntimeErrorBase('memory_recall_scope_changed')
        first=window.current[0]
        return {'as_of':first['recorded_at'],'before_seq':first['seq'],
                'generation':TranscriptService._boundary(db,window.scope)[0],'owner_dialogue':window.pin}
    scope=routing.memory_scope(turn,base)
    rows=[]
    for m in members:
        page=read_messages(db,**scope,session_id=turn['session_id'],message_id='event:'+m['id'])
        if len(page['messages'])!=1:
            raise RuntimeErrorBase('memory_recall_source_unavailable')
        row=page['messages'][0]
        if (row['role'],row['session_id'],row['turn_id'],row['text'])!=('user',turn['session_id'],turn['id'],m['text']):
            raise RuntimeErrorBase('memory_recall_scope_changed')
        rows.append(row)
    first=min(rows,key=sources.position)
    return {'as_of':first['recorded_at'],'before_seq':first['seq'],'generation':page['generation']}


def _reply(db,tid,node):
    row=db.execute("SELECT result_json FROM private_reply_nodes WHERE turn_id=? AND node=? AND draft=0 AND state='received'",(tid,node)).fetchone()
    return json.loads(row[0]) if row else None


def origin_ids(proof):
    selected={}
    for ref in (proof.get('research') or {}).get('transcript_receipts',()):
        if ref.get('state')=='exchange_sources' and ref.get('result')=='found':
            for pin in ref['sources']:
                if pin['kind']=='anchor':
                    selected.setdefault(pin['parent'],[]).append([pin['id'],pin['digest'],pin['role']])
    return selected


def accepts_link(action,explicit):
    return action not in (None,'close','change_topic') and (explicit or action in ('support','clarify'))


def locate(flow,db,turn,base,material):
    frozen=dialogue_stance.frozen_set(db,turn['id'])
    if frozen.get('dialogue_continuity_version')!=1 or base['phase']!='main' or material.get('quote_window'):
        return None
    action=_reply(db,turn['id'],'J2.action')
    if action in (None,'close','change_topic') or any(t['route']!='none' for t in routing.checked(db,turn,base)):
        return None
    _,stance=dialogue_stance.selected(flow,db,turn,base,material)
    if not stance['anchor']:
        return None
    rows=material['catalog']
    spoken=[eid for eid in stance['anchor'] if rows[eid]['role']=='assistant']
    if len(spoken)!=1:
        return None
    eid=spoken[0]
    members=routing.current_messages(db,turn,source_plan.checked_target(db,turn,base))
    explicit=explicit_reference(members,[rows[i] for i in material['recent']],eid)
    if not accepts_link(action,explicit):
        return None
    cutoff=_at(db,turn,base,members)
    scope=routing.memory_scope(turn,base)
    from persona_runtime.dialogue.sessions.owner_window import for_turn
    window=for_turn(db,turn)
    if window:
        candidates=[window.prior('event:'+eid,digest=fingerprint(rows[eid]['text']),until=cutoff['as_of'])]
    else:
        candidates=read_messages(db,**scope,session_id=turn['session_id'],message_id='event:'+eid,
            as_of=cutoff['as_of'],generation=cutoff['generation'],expected_digest=fingerprint(rows[eid]['text']))['messages']
    if len(candidates)!=1 or not sources.precedes(db,cutoff,candidates[0]):
        return None
    output=candidates[0];parent=output['turn_id']
    if parent==turn['id'] or parent not in material['history'] or output['role']!='persona' or (not window and output['session_id']!=turn['session_id']):
        return None
    donor=dict(db.execute('SELECT * FROM turns WHERE id=?',(parent,)).fetchone())
    verified=source_evidence.publication_decision(db,donor if window else turn,parent,output)
    if verified is None:
        return None
    _,contract,pub=verified
    from persona_runtime.dialogue.replies.output_history import delivery_state
    shown=[datetime.fromisoformat(r[0]) for r in db.execute('SELECT presented_at FROM expression_speech_visible WHERE publication_id=?',(pub,))]
    if not shown or max(shown)>datetime.fromisoformat(cutoff['as_of']) or delivery_state(db,pub)!='presented':
        return None
    if (contract.get('instance')!=base['instance'] or contract.get('session')!=output['session_id']
            or contract.get('persona')!=turn['persona_id']
            or contract['consent']['recipient_hash']!=base['consent']['recipient_hash']):
        return None
    if window:
        if (contract.get('owner_dialogue',{}).get('token')!=window.pin['token'] or
                contract.get('owner_dialogue')!=for_turn(db,donor).pin or
                contract.get('qq_origin')!=(json.loads(donor['origin_json']) if donor['channel']=='qq' else None)):
            return None
    elif (contract.get('qq_origin')!=base.get('qq_origin') or
          contract['consent']['revision']!=base['consent']['revision']):
        return None
    from persona_runtime.persistence.chat_record_links import groups_for_output,id_of
    target=_reply(db,parent,'J1') if contract.get('ordinary',{}).get('chat_archive_id')==id_of(db) else (donor['user_event_id'] or 'batch')
    if not target or target=='wait':
        return None
    before=_at(db,donor,base,routing.current_messages(db,donor,target))
    origins=groups_for_output(db,output['event_id'],window=window)
    if window and origins:
        regrouped={}
        for refs in origins.values():
            for ref in refs:
                origin=window.prior(ref[0],digest=ref[1],until=before['as_of'])
                regrouped.setdefault(origin['turn_id'],[]).append(ref)
        origins=regrouped
    # Older programs could publish a reply without a transcript decision. Reconstruct its context only
    # for a verified quotation. A new-format empty decision remains empty.
    if not origins and (not explicit or source_plan.enrolled(db,parent)):
        return None
    return {'parent':parent,'output':[output['id'],output['digest']],'witness':fingerprint(contract),
            'target':target,'cutoff':before,'current_cutoff':cutoff,'origins':origins,
            'mode':'published' if origins else 'retrospective','anchor_wire':stance['wire']}


def _bound(flow,db,turn,base):
    _,live,mat=flow._snapshot(db,turn['id'],base['phase'])
    link=ledger.saved(db,turn['id'],'context_parent')
    if not link or live!=base or link!=locate(flow,db,turn,base,mat):
        raise RuntimeErrorBase('dialogue_context_source_changed')
    donor=dict(db.execute('SELECT * FROM turns WHERE id=?',(link['parent'],)).fetchone())
    return link,donor,routing.current_messages(db,donor,link['target'])


def _read(db,tid,node):
    return source_plan.receipt(db,tid,PREFIX+node,source_plan.enrolled(db,tid))[0]


def historical_wire(flow,db,turn,base,node,registered):
    tid=turn['id'];record,model,prior_preset=registered
    link,donor,members=_bound(flow,db,turn,base)
    if link['mode']!='retrospective':
        raise RuntimeErrorBase('dialogue_context_source_changed')
    kind=node.removeprefix(PREFIX)
    state=routing.inputs(members)
    if kind==source_plan.PRIOR:
        return routing.request(model,state,prior_preset)
    if kind==source_plan.OPERATION:
        return sources.operation_request(model,state,record['spec']['operation'])
    index=ledger.saved(db,tid,'context_index')
    if not index or index['as_of']!=link['cutoff']['as_of'] or index['generation']!=link['cutoff']['generation']:
        raise RuntimeErrorBase('dialogue_context_source_changed')
    state=sources.material(db,donor,base,index,members)
    if kind==source_plan.MATCH:
        return sources.request(model,state,record['spec']['source'])
    if kind==source_plan.POINTER:
        units=sources.private_units(state,_read(db,tid,source_plan.PRIOR),_read(db,tid,source_plan.OPERATION))
        return sources.pointer_request(model,state,record['spec']['pointer'],units)
    raise RuntimeErrorBase('source_plan_unknown_node')


async def reconstruct(flow,turn,base,material):
    tid=turn['id']
    async def stage(name):
        node=PREFIX+name
        with flow.store.connection() as db:
            _,wire,_=source_plan.wire_for(flow,db,turn,base,node)
        result=await flow._decision(tid,0,node,wire,(),base,material,structured='source_plan')
        if result is None:
            raise RuntimeErrorBase('source_plan_receipt_required')
        return result
    prior=await stage(source_plan.PRIOR)
    if all(p=='web' for p in prior):
        return
    operations=await stage(source_plan.OPERATION)
    def bounded():
        with flow.store.connection() as db:
            _,donor,members=_bound(flow,db,turn,base)
            state=routing.inputs(members)
            if not sources.private_units(state,prior,operations):
                return state,None
            index=ledger.saved(db,tid,'context_index')
            if index is None:
                reg=source_plan.registration(flow.entry.config,base)
                if not reg or reg[0]['digest']!=source_plan.enrolled(db,tid):
                    raise RuntimeErrorBase('source_plan_registration_changed')
                index=source_plan.bounded_index(db,flow.store.paths,donor,base,members,reg,prior,operations)
            return state,index
    state,index=await asyncio.to_thread(bounded)
    if index is None:
        return
    with flow.store.connection(write=True) as db:
        ledger.freeze(db,tid,'context_index',index)
    if index['groups']:
        picks=await stage(source_plan.MATCH)
        if sources.needs_pointer(state,index['groups'],prior,operations,picks):
            await stage(source_plan.POINTER)


def reconstructed_origins(db,tid,members):
    state=routing.inputs(members)
    prior=_read(db,tid,source_plan.PRIOR)
    if all(p=='web' for p in prior):
        return {}
    ops=_read(db,tid,source_plan.OPERATION)
    if not sources.private_units(state,prior,ops):
        return {}
    index=ledger.saved(db,tid,'context_index')
    if index is None:
        raise RuntimeErrorBase('dialogue_context_source_changed')
    groups=index['groups']
    if not groups:
        return {}
    picks=_read(db,tid,source_plan.MATCH)
    reverse=_read(db,tid,source_plan.POINTER) if sources.needs_pointer(state,groups,prior,ops,picks) else {}
    _,selections=sources.resolve_sources(state,groups,prior,ops,picks,reverse)
    origins={}
    addressed={'r'+str(i):g for i,g in enumerate(groups,1)}
    for selection in selections:
        if selection['state']!='found' or selection['uncovered']:
            continue
        for record in selection['records']:
            g=addressed[record]
            origins[g['turn']]=g['refs']
    return origins


def proof_for(flow,db,turn,base,material):
    link,donor,members=_bound(flow,db,turn,base)
    cutoff=link['cutoff']
    origins=link['origins'] if link['mode']=='published' else reconstructed_origins(db,turn['id'],members)
    groups=[];count=0;size=0;limited=False
    available=set(material['recent'])|set(material['references'])
    for parent,pins in origins.items():
        rows=source_evidence._turn_rows(db,donor,base,cutoff,parent)
        by_id={r['id']:r for r in rows}
        if any(p[0] not in by_id or by_id[p[0]]['digest']!=p[1] or
               len(p)>2 and by_id[p[0]]['role']!=p[2] for p in pins):
            raise RuntimeErrorBase('dialogue_context_source_changed')
        if not rows or any(r['event_id'] in available for r in rows):
            continue
        cost=sum(len(encoded({'id':r['id'],'text':r['text'],'role':r['role']})) for r in rows)
        if len(groups)>=sources.MAX_ANCHORS or count+len(rows)>MAX_ITEMS or size+cost>MAX_SOURCE_CHARS:
            limited=True
            continue
        groups.append({'turn':parent,'first':rows[0]['seq'],'messages':[[r['id'],r['digest'],r['role']] for r in rows]})
        count+=len(rows);size+=cost
    return {'parent':donor['id'],'parent_message':link['output'],'origin':link['mode'],'parent_witness':link['witness'],
            'generation':cutoff['generation'],'as_of':cutoff['as_of'],'budget_limited':limited,
            'groups':sorted(groups,key=lambda g:g['first'])}


def unavailable_receipt(db,tid,*,seal=False):
    """An uncertain optional historical lookup remains charged and cannot be sent again."""
    previous=ledger.saved(db,tid,'context_unavailable')
    if not previous and not seal:
        return None
    if dialogue_stance.frozen_set(db,tid).get('dialogue_continuity_version')!=1:
        return None
    parent=ledger.saved(db,tid,'context_parent') or {}
    if parent.get('mode')!='retrospective':
        return None
    nodes=tuple(PREFIX+n for n in source_plan.NODES)
    row=db.execute("""SELECT node,attempt_id,request_hash,state FROM private_reply_nodes
        WHERE turn_id=? AND draft=0 AND node IN (?,?,?,?) AND
              (state='unknown' OR (state='received' AND result_json='null'))""",(tid,*nodes)).fetchall()
    if len(row)!=1:
        return None
    key,attempt,request,state=row[0]
    record={'node':key,'attempt':attempt,'request':request,'state':state,'parent':fingerprint(parent)}
    if seal:
        ledger.freeze(db,tid,'context_unavailable',record)
    elif previous!=record:
        return None
    return record


async def prepare(flow,turn,base,material):
    with flow.store.connection(write=True) as db:
        link=locate(flow,db,turn,base,material)
        if not link:
            if ledger.saved(db,turn['id'],'context_parent'):
                raise RuntimeErrorBase('dialogue_context_source_changed')
            return None
        ledger.freeze(db,turn['id'],'context_parent',link)
        if unavailable_receipt(db,turn['id']):
            return None
    if link['mode']=='retrospective':
        try:
            await reconstruct(flow,turn,base,material)
        except RuntimeErrorBase as error:
            from persona_runtime.providers.contracts import ModelError
            if not isinstance(error,ModelError) and str(error) not in ('source_plan_receipt_required','reply_dispatch_unknown'):
                raise
            with flow.store.connection(write=True) as db:
                if not unavailable_receipt(db,turn['id'],seal=True):
                    raise
            return None
    with flow.store.connection(write=True) as db:
        proof=proof_for(flow,db,turn,base,material)
        ledger.freeze(db,turn['id'],'context_receipt',proof)
    return proof if proof['groups'] else None


def readback(flow,db,turn,base,material,proof):
    if ledger.saved(db,turn['id'],'context_receipt')!=proof or proof!=proof_for(flow,db,turn,base,material):
        raise RuntimeErrorBase('dialogue_context_source_changed')
    from persona_runtime.dialogue.replies.ordinary_materials import _dialogue
    from persona_runtime.dialogue import message_time
    groups=[]
    for group in proof['groups']:
        original={r['id']:r for r in _dialogue(db,turn,group['turn'],material['jev_model'],True)}
        ids=[p[0].removeprefix('event:') for p in group['messages']]
        times=message_time.event_times(db,ids) if 'message_time_bindings' in material else None
        rows=[]
        for eid,(_,digest,role) in zip(ids,group['messages'],strict=True):
            r=original.get(eid)
            if not r or fingerprint(r['text'])!=digest or r['role']!={'persona':'assistant','user':'user'}[role]:
                raise RuntimeErrorBase('dialogue_context_source_changed')
            if times is not None:
                r.pop('time',None)
                if clock:=message_time.wire_times(times.get(eid,[])):
                    r['message_times']=clock
            rows.append(r)
        groups.append(rows)
    return groups
