"""Close an actually selected historical exchange over its recorded source references."""
import json
from hashlib import sha256

from persona_runtime.characters.disposition import decision_sources as sources
from persona_runtime.retrieval import single_retrieval as storage, three_way_route as routing
from persona_runtime.persistence.archive import encoded,fingerprint
from persona_runtime.memory.memory_specialist import MAX_ITEMS,MAX_SOURCE_CHARS
from persona_runtime.foundation.models import RuntimeErrorBase
from persona_runtime.persistence.transcript import read_messages


def publication_decision(db,turn,exchange,output):
    row=db.execute("""SELECT d.decision_json,d.contract_json,d.binding,a.body_sha256,p.id AS publication FROM private_reply_decisions d
        JOIN private_reply_attempts a ON a.decision_id=d.id AND a.turn_id=d.turn_id AND a.phase=d.phase
        JOIN expression_speech_units u ON u.source_id=a.id AND u.turn_id=a.turn_id AND u.phase=a.phase
        JOIN expression_speech_publications p ON p.utterance_id=u.id
        WHERE d.turn_id=? AND d.phase='main' AND u.source_kind='maibot_private_reply' AND a.state='received'
        AND u.session_id=? AND u.persona_id=? AND u.body_hash=a.body_sha256 AND u.source_hash=a.body_sha256
        AND coalesce(p.canonical_event_id,'model.output.'||p.id)=?""",
        (exchange,turn['session_id'],turn['persona_id'],output['event_id'])).fetchall()
    if len(row)!=1:
        return None
    decision,contract=json.loads(row[0][0]),json.loads(row[0][1])
    proof=contract.get('ordinary') or {}
    if (fingerprint(contract)!=row[0][2] or proof.get('decision_hash')!=fingerprint(decision)
            or row[0]['body_sha256']!=sha256(output['text'].encode('utf8')).hexdigest()):
        raise RuntimeErrorBase('private_reply_source_changed')
    return decision,contract,row[0]['publication']


def _origins(db,turn,exchange,output):
    from persona_runtime.persistence.chat_record_links import carried
    from persona_runtime.dialogue.sessions.owner_window import for_turn
    return carried(db,output['event_id'],window=for_turn(db,turn))


def _turn_rows(db,turn,base,index,tid):
    from persona_runtime.dialogue.sessions.owner_window import for_turn
    window=for_turn(db,turn)
    if window:
        if index.get('owner_dialogue')!=window.pin:
            raise RuntimeErrorBase('dialogue_context_source_changed')
        return [r for r in window.history(tids=[tid],until=index['as_of']) if sources.precedes(db,index,r)]
    rows=read_messages(db,**routing.memory_scope(turn,base),session_id=turn['session_id'],turn_id=tid,
        as_of=index['as_of'],generation=index['generation'],limit=500)
    if rows['next'] is not None:
        raise RuntimeErrorBase('memory_recall_scan_budget')
    return [r for r in rows['messages'] if r['session_id']==turn['session_id'] and r['turn_id']==tid
            and sources.precedes(db,index,r)]


def resolve(db,turn,base,event,plan):
    index=storage.saved(db,turn['id'],'source_index')
    members=routing.current_messages(db,turn,plan['target'])
    message=next((i for i,m in enumerate(members,1) if m['id']==event),None)
    choice=next((s for s in plan.get('selections',()) if s['message']==message),None)
    if not choice:
        return None
    if not index or fingerprint(index)!=plan['index_digest']:
        raise RuntimeErrorBase('jev_route_binding_changed')
    records={'r'+str(i):g for i,g in enumerate(index['groups'],1)}
    primary=[];origins=[];neighbors=[]
    picked={records[r]['turn'] for r in choice['records']}
    for ident in choice['records']:
        g=records[ident];tid=g['turn']
        full=_turn_rows(db,turn,base,index,tid)
        actual={r['id']:r['digest'] for r in full}
        if not full or any(actual.get(mid)!=digest for mid,digest in g['refs']):
            raise RuntimeErrorBase('memory_recall_source_unavailable')
        primary.append((tid,full))
        output=next((r for r in full if r['role']=='persona'),None)
        for mid,quote in (_origins(db,turn,tid,output) if output else []):
            from persona_runtime.dialogue.sessions.owner_window import for_turn
            window=for_turn(db,turn)
            if window:
                try:
                    matches=[window.prior(mid,until=output['recorded_at'])]
                except RuntimeErrorBase as exc:
                    if str(exc)!='memory_recall_source_unavailable':
                        raise
                    matches=[]
            else:
                matches=read_messages(db,**routing.memory_scope(turn,base),session_id=turn['session_id'],
                    message_id=mid,as_of=output['recorded_at'],generation=index['generation'])['messages']
            if (len(matches)==1 and (window or matches[0]['session_id']==turn['session_id']) and matches[0]['turn_id'] not in picked
                    and sources.position(matches[0])<sources.position(output)
                    and matches[0]['turn_id']!=turn['id'] and (quote is None or quote in matches[0]['text'])):
                origins.append((tid,[matches[0]]))
        if choice['state']=='ambiguous' and g['previous'] and g['previous'] not in picked:
            neighbors.append((tid,_turn_rows(db,turn,base,index,g['previous'])))
    quoted=[]
    for witness in index.get('quoted_parents',()):
        cid,cd,cs,ce=witness['quoted_by']
        pid,pd,ps,pe=witness['source']
        child=sources.read_source(db,turn,base,index,cid,cd)
        parent=sources.read_source(db,turn,base,index,pid,pd)
        if (not 0<=cs<ce<=len(child['text']) or not 0<=ps<pe<=len(parent['text'])
                or sources.position(parent)>=sources.position(child) or parent['text'][ps:pe]!=child['text'][cs:ce]):
            raise RuntimeErrorBase('memory_recall_source_unavailable')
        quoted.append((child['turn_id'],[parent]))
    pointers={}
    chars=0
    limited=bool(choice['uncovered'])
    for kind,groups in [('anchor',primary),('used_source',origins),('adjacent',neighbors),('quoted_source',quoted)]:
        for parent,rows in groups:
            new=[r for r in rows if r['id'] not in pointers]
            cost=sum(len(encoded({'role':r['role'],'quote':r['text'],'message_id':r['id']})) for r in new)
            if len(pointers)+len(new)>MAX_ITEMS or chars+cost>MAX_SOURCE_CHARS:
                limited=True
                continue
            chars+=cost
            for r in new:
                pointers[r['id']]={'id':r['id'],'digest':r['digest'],'role':r['role'],'kind':kind,'parent':parent,'seq':r['seq']}
    return {'event':event,'state':'exchange_sources','result':'ambiguous' if limited else choice['state'],
            'budget_limited':limited,'index':plan['index_digest'],
            'sources':sorted(pointers.values(),key=lambda r:r['seq'])}


def handoff(db,turn,base,ref,plan):
    if ref!=resolve(db,turn,base,ref['event'],plan):
        raise RuntimeErrorBase('memory_recall_source_unavailable')
    index=storage.saved(db,turn['id'],'source_index')
    rows=[]
    if ref['sources']:
        read=sources.reader(db,turn,base,index,(pin['id'] for pin in ref['sources']))
    for pin in ref['sources']:
        source=read(pin['id'],pin['digest'])
        if source['role']!=pin['role']:
            raise RuntimeErrorBase('memory_recall_scope_changed')
        rows.append({'message_id':pin['id'],'role':source['role'],'start':0,'end':len(source['text']),
                     'digest':source['digest'],'quote':source['text'],'message_origin':source['message_origin']})
    return {'state':ref['result'] if rows else 'no_match','items':rows}
