"""Retrieve concrete, scoped conversation exchanges independently of a public tool decision."""
import json
import math
from datetime import datetime

from persona_runtime.retrieval import three_way_route
from persona_runtime.persistence.archive import encoded,fingerprint
from persona_runtime.memory.memory_recall import _shortlist
from persona_runtime.dialogue.message_origin import spoken
from persona_runtime.foundation.models import RuntimeErrorBase
from persona_runtime.persistence.transcript import message_position as position, read_messages

VERSION='conversation-source-selection-v1'
MAX_ANCHORS=3
MAX_GROUPS=12


def validate_presets(spec):
    def fields(value,keys):
        return isinstance(value,dict) and set(value)==set(keys) and all(
            isinstance(v,str) and v.strip() for v in value.values())
    operation=spec['operation']
    if (not fields(spec['source'],('instructions','omit','target'))
            or not fields(spec['pointer'],('instructions','current','missing','record'))
            or not isinstance(operation,dict) or set(operation)!={'instructions','criteria'}
            or not isinstance(operation['instructions'],str) or not operation['instructions'].strip()
            or not fields(operation['criteria'],('answer','act','express'))):
        raise ValueError('invalid Jev source decision registration')


def history_index(db,paths,turn,base,messages,*,recent_ids=()):
    """Pin source pointers, including their original speakers, before a paid decision."""
    if not base['consent']['enabled']:
        raise RuntimeErrorBase('private_cloud_provider_not_authorized')
    args=three_way_route.memory_scope(turn,base)
    sid=turn['session_id']
    from persona_runtime.dialogue.sessions.owner_window import for_turn
    window=for_turn(db,turn)
    current=[]
    for message in messages:
        if window:
            page={'messages':[m for m in window.current if m['event_id']==message['id']]}
        else:
            page=read_messages(db,**args,session_id=sid,message_id='event:'+message['id'])
        if len(page['messages'])!=1:
            raise RuntimeErrorBase('memory_recall_source_unavailable')
        row=page['messages'][0]
        if (row['role'],row['text'])!=('user',message['text']) or (not window and row['session_id']!=sid):
            raise RuntimeErrorBase('jev_route_binding_changed')
        current.append(row)
    first=window.current[0] if window else min(current,key=position)
    cutoff=position(first)
    rows=[]
    after=0
    if window:
        from persona_runtime.persistence.transcript import TranscriptService
        rows=window.history()
        page={'generation':TranscriptService._boundary(db,window.scope)[0]}
    while not window:
        page=read_messages(db,**args,session_id=sid,as_of=first['recorded_at'],after=after,limit=500)
        rows.extend(r for r in page['messages'] if r['turn_id'] and r['turn_id']!=turn['id'] and
                    r['session_id']==sid and position(r)<cutoff)
        if not page['next']:
            break
        if len(rows)>=20000:
            raise RuntimeErrorBase('memory_recall_scan_budget')
        after=page['next']
    anchors={'event:'+r[0] for r in db.execute("""SELECT m.source_event_id FROM temp.chat_memory_facts m
        JOIN temp.chat_history_events e ON e.id=m.source_event_id WHERE m.persona_id=? AND m.status='active'
        AND m.created_at<=? AND e.session_id=?""",(turn['persona_id'],first['recorded_at'],sid))}
    if window:
        anchors=window.anchors()
    ranked,ranker=_shortlist(paths,{'text':'\n'.join(r['text'] for r in current),'messages':current},rows,anchors,
                            pair_exchanges=True,chronological=False)
    order=list(dict.fromkeys(r['turn_id'] for r in ranked))[:MAX_GROUPS]
    eligible=sorted((r for r in ranked if r['turn_id'] in order),key=lambda r:r['seq'])
    groups={}
    for row in eligible:
        groups.setdefault(row['turn_id'],[]).append([row['id'],row['digest']])
    predecessors={}
    previous=None
    ordered=(dict.fromkeys(r['turn_id'] for r in rows) if window else
             (row[0] for row in db.execute("""SELECT id FROM turns WHERE session_id=? AND persona_id=? AND channel=?
            AND rowid<(SELECT rowid FROM turns WHERE id=?) ORDER BY rowid""",(sid,turn['persona_id'],turn['channel'],turn['id']))))
    for tid in ordered:
        if tid in groups:
            predecessors[tid]=previous
        previous=tid
    from persona_runtime.persistence.chat_record_links import id_of
    extra={}
    if window:
        extra['owner_dialogue']=window.pin
    if recent_ids:
        from persona_runtime.dialogue.message_window import quoted_parents
        pins=quoted_parents(rows,recent_ids)
        if pins:extra['quoted_parents']=pins
    return {**extra,'version':VERSION,'archive_id':id_of(db),'scope':[base['instance'],turn['persona_id'],sid,turn['id']],
            'generation':page['generation'],'consent':fingerprint(base['consent']),
            'as_of':first['recorded_at'],'before_seq':first['seq'],'current':[[r['id'],r['digest']] for r in current],
            'origin_hashes':{r['id']:fingerprint(r['message_origin']) for r in [*current,*eligible]},
            'groups':[{'turn':tid,'previous':predecessors.get(tid),'refs':refs} for tid,refs in groups.items()],
            'rank_order':order,'ranker':ranker}


def precedes(db,index,row):
    moment,seq=position(row)
    cutoff=datetime.fromisoformat(index['as_of'])
    if moment!=cutoff:
        return moment<cutoff
    first=index.get('before_seq')
    if first is None:
        # Initial candidate ledgers stored the exact input addresses and time without the tie breaker.
        ids=[ident.removeprefix('event:') for ident,_ in index['current']]
        first=db.execute("""SELECT min(seq) FROM chatlog.messages
            WHERE event_created=? AND event_id IN (SELECT value FROM json_each(?))""",
            (index['as_of'],encoded(ids))).fetchone()[0]
    return first is not None and seq<first


def reader(db,turn,base,index,idents):
    """Bind a set of source pointers once per decision or writer read transaction."""
    from persona_runtime.persistence.chat_record_links import id_of
    if index.get('archive_id')!=id_of(db):
        raise RuntimeErrorBase('chat_record_old_decision')
    if index['scope']!=[base['instance'],turn['persona_id'],turn['session_id'],turn['id']] or index['consent']!=fingerprint(base['consent']):
        raise RuntimeErrorBase('jev_route_binding_changed')
    from persona_runtime.dialogue.sessions.owner_window import for_turn
    window=for_turn(db,turn)
    if window:
        if index.get('owner_dialogue')!=window.pin:
            raise RuntimeErrorBase('jev_route_binding_changed')
        originals=window.priors(idents,until=index['as_of'])

    def read(ident,digest=None):
        if window:
            item=originals.get(ident)
            if not item or digest is not None and item['digest']!=digest:
                raise RuntimeErrorBase('memory_recall_source_unavailable')
        else:
            items=read_messages(db,**three_way_route.memory_scope(turn,base),session_id=turn['session_id'],
                as_of=index['as_of'],generation=index['generation'],message_id=ident,expected_digest=digest)['messages']
            if len(items)!=1 or items[0]['session_id']!=turn['session_id']:
                raise RuntimeErrorBase('memory_recall_source_unavailable')
            item=items[0]
        expected=index.get('origin_hashes',{}).get(ident)
        if not precedes(db,index,item) or expected is not None and fingerprint(item['message_origin'])!=expected:
            raise RuntimeErrorBase('memory_recall_source_unavailable')
        return item
    return read


def read_source(db,turn,base,index,ident,digest=None):
    return reader(db,turn,base,index,[ident])(ident,digest)


def material(db,turn,base,index,messages):
    state=three_way_route.inputs(messages)
    if index['current']!=[['event:'+m['id'],fingerprint(m['text'])] for m in messages]:
        raise RuntimeErrorBase('jev_route_binding_changed')
    records={}
    if index['groups']:
        read=reader(db,turn,base,index,(mid for group in index['groups'] for mid,_ in group['refs']))
    for i,group in enumerate(index['groups'],1):
        items=[]
        for ident,digest in group['refs']:
            source=read(ident,digest)
            if source['turn_id']!=group['turn'] or source['turn_id']==turn['id']:
                raise RuntimeErrorBase('jev_route_binding_changed')
            items.append(spoken(source))
        records['r'+str(i)]=items
    return state|{'records':records}


def request(model,state,preset):
    if (not isinstance(preset,dict) or set(preset)!={'instructions','omit','target'} or
            not all(isinstance(v,str) and v.strip() for v in preset.values())):
        raise RuntimeErrorBase('jev_route_preset_invalid')
    criteria={'omit':preset['omit']}|{u['id']:preset['target']+' '+u['id'] for u in state['units']}
    questions={ident:{'type':'choice','instructions':preset['instructions']+' '+ident,'criteria':criteria}
               for ident in state['records']}
    wire={'model':model['name'],'state':state,'questions':questions}
    if len(encoded(wire))>model['max_input_chars']:
        raise RuntimeErrorBase('jev_input_budget_exceeded')
    return wire


def parse_sources(raw,wire):
    answers=validated_answers(raw,wire)
    picks=[]
    for record,answer in answers.items():
        unit=answer['choice']
        if unit=='omit':
            continue
        probabilities=answer['probabilities']
        picks.append({'record':record,'unit':unit,'weight':probabilities[unit],
                      'support':{u['id']:probabilities[u['id']]-probabilities['omit']
                                 for u in wire['state']['units']}})
    return picks


def weak_links(state,groups,prior,operations,picks):
    """An isolated topical association cannot promote a previously direct task on its own."""
    allowed={u['id'] for u in private_units(state,prior,operations)}
    by_unit={u['id']:(u['message'],p) for u,p in zip(state['units'],prior,strict=True)}
    records={'r'+str(i):g for i,g in enumerate(groups,1)}
    linked={}
    for p in picks:
        if p['unit'] in allowed:
            linked.setdefault(by_unit[p['unit']][0],set()).add(p['record'])
    weak=[]
    for p in picks:
        uid=p['unit']
        if uid not in allowed or by_unit[uid][1]=='memory':
            continue
        g=records[p['record']]
        connected=any(records[r]['previous']==g['turn'] or records[r]['turn']==g['previous']
                      for r in linked[by_unit[uid][0]])
        if not connected:
            weak.append((p['record'],uid))
    return weak


def needs_pointer(state,groups,prior,operations,picks):
    weak=set(weak_links(state,groups,prior,operations,picks))
    supported={p['unit'] for p in picks if (p['record'],p['unit']) not in weak}
    return any(uid not in supported for _,uid in weak)


def resolve_sources(state,groups,prior,operations,picks,reciprocal,*,fill_spare_slots=True):
    """Join the demand for information with retrieved antecedents, without granting new web authority."""
    allowed={u['id'] for u in private_units(state,prior,operations)}
    by_unit={u['id']:u for u in state['units']}
    weak=set(weak_links(state,groups,prior,operations,picks))
    links=[p for p in picks if p['unit'] in allowed and
           ((p['record'],p['unit']) not in weak or reciprocal.get(p['unit'])==p['record'])]
    uses={p['unit'] for p in links}
    routes=['memory' if u['id'] in uses else p for u,p in zip(state['units'],prior,strict=True)]
    groups_by_ref={'r'+str(i):g for i,g in enumerate(groups,1)}
    decisions=[]
    for message in sorted({by_unit[k]['message'] for k in uses}):
        local=[p for p in links if by_unit[p['unit']]['message']==message]
        turns={groups_by_ref[p['record']]['turn']:p for p in local}
        components={}
        for p in local:
            g=groups_by_ref[p['record']]
            visited=set()
            while g['previous'] in turns:
                if g['turn'] in visited:
                    raise RuntimeErrorBase('jev_route_binding_changed')
                visited.add(g['turn'])
                g=groups_by_ref[turns[g['previous']]['record']]
            components.setdefault(g['turn'],[]).append(p)
        # Each episode can support several requests even though each record nominates just one position.
        remaining={p['unit'] for p in local}
        winners=[]
        while components and remaining and len(winners)<MAX_ANCHORS:
            def support(episode):
                return sum(sum(sorted((max(0,p['support'][u]) for p in episode),reverse=True)[:2]) for u in sorted(remaining))
            best=max(components,key=lambda k:support(components[k]))
            episode=components.pop(best)
            ranked=sorted(episode,key=lambda p:-p['weight'])
            take=ranked[:MAX_ANCHORS-len(winners)]
            winners.extend(p['record'] for p in take)
            remaining-={u for u in remaining if any(p['support'][u]>0 or p['unit']==u for p in take)}
        # Several disconnected singleton antecedents give alternatives, not a uniquely identified utterance.
        uncertain=(len({p['unit'] for p in local})==1 and len(local)>1 and
                   not any(groups_by_ref[p['record']]['previous'] in turns for p in local))
        # Covering a question does not exhaust its evidence. Fill spare slots from
        # the other explicitly linked exchanges after the same pointer checks.
        if fill_spare_slots or uncertain:
            for p in sorted(local,key=lambda p:-p['weight']):
                if len(winners)>=MAX_ANCHORS:
                    break
                if p['record'] not in winners:
                    winners.append(p['record'])
        decisions.append({'message':message,'records':winners,'state':'ambiguous' if uncertain else 'found',
                          'uncovered':sorted(remaining)})
    return routes,decisions


def operation_request(model,state,preset):
    current={k:state[k] for k in ('current','units')}
    questions={u['id']:{'type':'choice','instructions':preset['instructions']+' '+u['id'],'criteria':preset['criteria']}
               for u in current['units']}
    return bounded(model,current,questions)


def private_units(state,prior,operations):
    return [u for u,p,a in zip(state['units'],prior,operations,strict=True)
            if p!='web' and (p=='memory' or a=='answer')]


def pointer_request(model,state,preset,units):
    criteria={'current':preset['current'],'missing':preset['missing']}
    criteria.update({ident:preset['record']+' '+ident for ident in state['records']})
    questions={u['id']:{'type':'choice','instructions':preset['instructions']+' '+u['id'],'criteria':criteria} for u in units}
    return bounded(model,state,questions)


def bounded(model,state,questions):
    wire={'model':model['name'],'state':state,'questions':questions}
    if len(encoded(wire))>model['max_input_chars']:
        raise RuntimeErrorBase('jev_input_budget_exceeded')
    return wire


def validated_answers(raw,wire):
    def unique(pairs):
        result=dict(pairs)
        if len(result)!=len(pairs):
            raise ValueError()
        return result
    try:
        response=json.loads(raw,object_pairs_hook=unique)
        answers=response['answers']
        if response.get('model')!=wire['model'] or answers.keys()!=wire['questions'].keys():
            raise ValueError()
        result={}
        for q,definition in wire['questions'].items():
            a=answers[q]
            probs=a['probabilities']
            if (a['type']!='choice' or a['choice'] not in definition['criteria'] or probs.keys()!=definition['criteria'].keys()
                    or any(type(v) not in (int,float) or not math.isfinite(v) or not 0<=v<=1 for v in probs.values())
                    or not math.isclose(sum(probs.values()),1,abs_tol=.001)):
                raise ValueError()
            result[q]=a
        return result
    except (ValueError,TypeError,KeyError,AttributeError):
        raise RuntimeErrorBase('jev_source_decision_invalid') from None


def parse_choices(raw,wire):
    return {q:a['choice'] for q,a in validated_answers(raw,wire).items()}
