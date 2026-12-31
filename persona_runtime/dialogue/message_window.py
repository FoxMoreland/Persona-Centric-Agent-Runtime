"""Freeze a QQ reply reference as its parent message and same-window message neighbors."""
from bisect import insort
from persona_runtime.foundation.models import RuntimeErrorBase
from persona_runtime.persistence.transcript import read_messages,_instant


def quoted_parents(rows,visible):
    """Locate an explicit quotation in one earlier complete message of the same session."""
    from persona_runtime.dialogue.dialogue_continuity import QUOTATION
    visible=set(visible)
    pins=[]
    for child in rows:
        if child['event_id'] not in visible:
            continue
        for quote in QUOTATION.finditer(child['text']):
            text=quote.group(quote.lastindex)
            if not text.strip():
                continue
            parent=None
            for candidate in rows:
                if candidate['session_id']!=child['session_id'] or candidate['seq']>=child['seq']:
                    continue
                if _instant(candidate['recorded_at'])>_instant(child['recorded_at']):
                    continue
                start=candidate['text'].find(text)
                if start<0:
                    continue
                if parent is not None or candidate['text'].find(text,start+1)>=0:
                    parent=None
                    break
                parent=[candidate['id'],candidate['digest'],start,start+len(text)]
            if parent and parent[0].removeprefix('event:') not in visible:
                pins.append({'quoted_by':[child['id'],child['digest'],*quote.span(quote.lastindex)],'source':parent})
    return pins


def window(db,key,sid,target,*,before,after,cutoff=None,exclude=None):
    if any(type(n) is not int or not 0<=n<=50 for n in (before,after)):
        raise RuntimeErrorBase('reference_window_invalid')
    if key['channel']=='desktop' and target['kind']=='desktop_message':
        from persona_runtime.channels.desktop import desktop_messages
        message=desktop_messages.resolve(db,key['persona_id'],target,whole=True)
        if not message or message['session_id']!=sid:
            raise RuntimeErrorBase('reference_unavailable')
        ident='event:'+message['event_id']
    else:
        from persona_runtime.persistence.chat_record_store import target_event
        ident='event:'+target_event(db,key,sid,target)
    args=(key['persona_id'],sid,key['channel'],key['bot'],key['peer'])
    exact=read_messages(db,*args,message_id=ident,as_of=cutoff)['messages']
    if len(exact)!=1 or exact[0]['event_id']==exclude:
        raise RuntimeErrorBase('reference_unavailable')
    anchor=exact[0]
    position=(_instant(anchor['recorded_at']),anchor['seq'])
    preceding=[]
    following=[]
    cursor=0
    while True:
        page=read_messages(db,*args,limit=128,after=cursor,as_of=cutoff)
        for row in page['messages']:
            if row['session_id']!=sid or row['event_id']==exclude:
                continue
            order=(_instant(row['recorded_at']),row['seq'])
            if before and order<position:
                insort(preceding,(order,row))
                if len(preceding)>before:
                    preceding.pop(0)
            elif after and order>position:
                insort(following,(order,row))
                if len(following)>after:
                    following.pop()
        if page['next'] is None:
            break
        cursor=page['next']
    return {'anchor':anchor,'before':[r for _,r in preceding],'after':[r for _,r in following]}


def freeze(db,key,sid,accepted,target,limit):
    from persona_runtime.dialogue.quote_context import NEIGHBORS
    from persona_runtime.persistence.chat_record_store import ready
    ready(db)
    stamp=db.execute('SELECT created_at,length(text) FROM temp.chat_history_events WHERE id=? AND session_id=?',(accepted,sid)).fetchone()
    if not stamp:
        raise RuntimeErrorBase('reference_unavailable')
    rows=window(db,key,sid,target,before=NEIGHBORS,after=NEIGHBORS,cutoff=stamp[0],exclude=accepted)
    if limit is not None and len(rows['anchor']['text'])+stamp[1]>limit:
        raise RuntimeErrorBase('reference_budget_exceeded')
    def pin(row):
        return [row['id'],row['digest']]
    return {'status':'found','archive_id':rows['anchor']['archive_id'],'target':{'kind':'event','id':rows['anchor']['event_id']},'session':sid,'scope':key,
            'cutoff':stamp[0],'anchor':pin(rows['anchor']),'before':[pin(r) for r in rows['before']],
            'after':[pin(r) for r in rows['after']]}


def restore(db,turn,accepted,binding):
    from persona_runtime.persistence.archive import turn_scope
    from persona_runtime.persistence.chat_record_store import ready
    from persona_runtime.persistence.chat_record_links import id_of
    ready(db)
    key=turn_scope(db,turn)
    if binding.get('archive_id')!=id_of(db) or key!=binding['scope'] or turn['session_id']!=binding['session']:
        raise RuntimeErrorBase('reference_source_changed')
    def read(pin):
        page=read_messages(db,key['persona_id'],binding['session'],key['channel'],key['bot'],key['peer'],
                           message_id=pin[0],expected_digest=pin[1],as_of=binding['cutoff'])
        if len(page['messages'])!=1 or page['messages'][0]['session_id']!=binding['session']:
            raise RuntimeErrorBase('reference_source_changed')
        row=page['messages'][0]
        return {'id':row['event_id'],'event_id':row['event_id'],'role':'user' if row['role']=='user' else 'assistant',
                'text':row['text'],'time':row['recorded_at'],'target':{'kind':'event','id':row['event_id']},
                'message_origin':row['message_origin']}
    return {'anchor':read(binding['anchor']),'input_event_id':accepted,'latest':[],
            'before':[read(x) for x in binding['before']],'after':[read(x) for x in binding['after']]}
