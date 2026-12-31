"""Present actual incoming user messages separately from attributed dialogue and scoped lookup material."""
from datetime import datetime,timedelta,timezone

from persona_runtime.retrieval import source_plan, three_way_route
from persona_runtime.persistence.archive import encoded
from persona_runtime.foundation.models import RuntimeErrorBase

CURRENT_USER_LAYOUTS={'current_last','conversation_history'}
LAYOUTS={'packet_with_clock',*CURRENT_USER_LAYOUTS}
ZONE='Asia/Shanghai'


def local_clock(value):
    try:
        parsed=datetime.fromisoformat(value)
    except (TypeError,ValueError):
        raise RuntimeErrorBase('reply_input_time_invalid') from None
    if parsed.tzinfo is None:
        raise RuntimeErrorBase('reply_input_timezone_required')
    # The registered QQ beta uses the same UTC+08:00 clock as its workbench conversation assembly.
    return parsed.astimezone(timezone(timedelta(hours=8))).isoformat(timespec='seconds')


def capture(db,turn,base,material):
    ids=material['current']
    from persona_runtime.persistence.chat_record_store import ready
    ready(db)
    from persona_runtime.dialogue.sessions.owner_window import for_turn
    window=for_turn(db,turn)
    if window and [m['event_id'] for m in window.current]!=ids:
        raise RuntimeErrorBase('reply_input_scope_changed')
    rows=db.execute("""SELECT e.id,e.recorded_at,e.digest,e.bot,e.peer,e.channel,e.persona_id,e.session_id,
               json_extract(e.origin_json,'$.time_source') AS clock_source FROM temp.chat_history_events e
        WHERE e.role='user' AND e.persona_id=? AND e.session_id IN (SELECT value FROM json_each(?))
        AND e.id IN (SELECT value FROM json_each(?))""",
        (turn['persona_id'],encoded(list(window.scopes) if window else [turn['session_id']]),encoded(ids))).fetchall()
    by_id={r['id']:r for r in rows}
    if len(by_id)!=len(ids) or not base.get('qq_origin'):
        raise RuntimeErrorBase('reply_input_scope_changed')
    clocks=[];witnesses=[]
    for i,eid in enumerate(ids,1):
        row=by_id[eid]
        expected=(base['qq_origin']['bot'],base['qq_origin']['sender'],'qq',turn['persona_id'],turn['session_id'])
        if window and window.current[i-1]['session_id']==window.pair['desktop']:
            expected=('','','desktop',turn['persona_id'],window.pair['desktop'])
        if (row['bot'],row['peer'],row['channel'],row['persona_id'],row['session_id'])!=expected:
            raise RuntimeErrorBase('reply_input_scope_changed')
        stamp=row['recorded_at']
        clocks.append({'message':i,'local_time':local_clock(stamp),
                       'source':'received' if row['clock_source'] in ('platform','received') else 'event_recorded'})
        witnesses.append({'event':eid,'digest':row['digest'],'recorded_at':stamp})
    tasks=three_way_route.checked(db,turn,base)
    if tasks and any(t['route']!='web' for t in tasks):
        operations,_=source_plan.receipt(db,turn['id'],source_plan.OPERATION,source_plan.enrolled(db,turn['id']))
    else:
        operations=['answer']*len(tasks)
    spans=[]
    indices={eid:i for i,eid in enumerate(ids,1)}
    for unit,(task,op) in enumerate(zip(tasks,operations,strict=True),1):
        eid=task['event'];left,right=task['start'],task['end']
        if (eid not in indices or op not in ('answer','act','express') or material['catalog'][eid]['text'][left:right]!=task['text']):
            raise RuntimeErrorBase('reply_input_scope_changed')
        spans.append({'unit':unit,'message':indices[eid],'start':left,'end':right,'purpose':op,'route':task['route']})
    return {'zone':ZONE,'inputs':clocks,'units':spans,'witnesses':witnesses}


def control(proof,layout):
    """Only verified clocks, finite operations and indices can be promoted into the system context."""
    if layout not in LAYOUTS or proof.get('zone')!=ZONE:
        raise RuntimeErrorBase('reply_input_scope_changed')
    clocks=[]
    for i,clock in enumerate(proof['inputs'],1):
        value=clock['local_time']
        if (clock['message']!=i or clock['source'] not in ('received','event_recorded') or local_clock(value)!=value):
            raise RuntimeErrorBase('reply_input_scope_changed')
        clocks.append({'message':i,'local_time':value,'source':clock['source']})
    result={'conversation_clock':{'time_zone':ZONE,'incoming_messages':clocks}}
    if layout in CURRENT_USER_LAYOUTS:
        spans=[]
        for i,unit in enumerate(proof['units'],1):
            if (unit['unit']!=i or unit['purpose'] not in ('answer','act','express') or unit['route'] not in three_way_route.ROUTES or
                    any(type(unit[k]) is not int for k in ('unit','message','start','end')) or not 1<=unit['message']<=len(clocks)
                    or not 0<=unit['start']<unit['end']):
                raise RuntimeErrorBase('reply_input_scope_changed')
            spans.append({k:unit[k] for k in ('unit','message','start','end','purpose','route')})
        result['current_message_tasks']=spans
    return result


def messages(packet,role,history_sources=None):
    if not role or role.layout not in CURRENT_USER_LAYOUTS:
        raise RuntimeErrorBase('reply_input_layout_required')
    from persona_runtime.dialogue.replies import writer_history
    # Quote fitting and budget trimming may have changed the visible rows since binding.
    data=(writer_history.materialize(packet,history_sources) if history_sources is not None
          else writer_history.wire_fields(packet))
    current=data.pop('current')
    if not current or any(r['role']!='user' or not isinstance(r['text'],str) for r in current):
        raise RuntimeErrorBase('reply_input_scope_changed')
    indices={r['id']:i for i,r in enumerate(current,1)}
    if len(indices)!=len(current):
        raise RuntimeErrorBase('reply_input_scope_changed')
    data['current_message_refs']=[{k:v for k,v in r.items() if k!='text'} for r in current]
    targets=[]
    for target in data['targets']:
        if 'current_message' in target:
            index=target['current_message']
            if set(target)!={'current_message'} or type(index) is not int or not 1<=index<=len(current):
                raise RuntimeErrorBase('reply_input_scope_changed')
            targets.append({'current_message':index})
            continue
        index=indices.get(target['id'])
        if index:
            if target!=current[index-1]:
                raise RuntimeErrorBase('reply_input_scope_changed')
            targets.append({'current_message':index})
        else:
            targets.append(target)
    data['targets']=targets
    if data.get('style')==role.audience_text:
        data.pop('style')
    history=[]
    if role.layout=='conversation_history':
        data,history=writer_history.project(data,history_sources)
    return [{'role':'system','content':role.system},{'role':'user','content':encoded(data)},*history,
            *[{'role':'user','content':r['text']} for r in current]]


def link_memory(research,refs,proof,material):
    if not research.get('transcript_memory'):
        return
    owners=[ref['event'] for ref in refs if ref['state']!='exact_message_window']
    records=research['transcript_memory']
    if len(records)!=len(owners):
        raise RuntimeErrorBase('reply_input_scope_changed')
    index={eid:i for i,eid in enumerate(material['current'],1)}
    for record,eid in zip(records,owners,strict=True):
        record['source_type']='transcript_record'
        record['for_current_units']=[unit['unit'] for unit in proof['units'] if unit['message']==index[eid] and unit['route']=='memory']
