"""Bind the writer's conversation material to archived messages, senders, clocks and citation ranges."""
from persona_runtime.characters.disposition import decision_sources
from persona_runtime.retrieval import three_way_route
from persona_runtime.persistence.archive import encoded
from persona_runtime.dialogue.message_origin import ROLES
from persona_runtime.foundation.models import RuntimeErrorBase
from persona_runtime.persistence.transcript import read_messages

MESSAGE_FIELDS=frozenset(('id','role','text','time','message_origin','literal_line_labels','message_times'))
CITATION_FIELDS=frozenset(('message_id','role','start','end','digest','quote','message_origin'))


def _map_rows(packet, visit):
    data = dict(packet)
    for field in ('dialogue', 'evidence', 'targets'):
        if field in packet:
            data[field] = [visit(row, field) for row in packet[field]]
    research = packet.get('research')
    if research and 'transcript_memory' in research:
        groups = [group | {'items': [visit(r, 'transcript') for r in group['items']]}
                  for group in research['transcript_memory']]
        data['research'] = research | {'transcript_memory': groups}
    return data


def _key(row, field):
    if 'current_message' in row and field == 'targets':
        if set(row)!={'current_message'} or type(row['current_message']) is not int or row['current_message']<1:
            raise RuntimeErrorBase('writer_history_source_changed')
        return None
    if row.get('role') not in ROLES:
        if field in ('current','dialogue','transcript'):
            raise RuntimeErrorBase('writer_history_source_changed')
        return None
    ident = row.get('message_id') if field == 'transcript' else row.get('id')
    if not isinstance(ident,str) or not ident:
        raise RuntimeErrorBase('writer_history_source_changed')
    return ident.removeprefix('event:')


def _range(row, field, source):
    if (ROLES.get(row.get('role')) != source['role']
            or row.get('message_origin') != source['message_origin']):
        raise RuntimeErrorBase('writer_history_source_changed')
    original = source['text']
    if field == 'transcript':
        left, right = row.get('start'), row.get('end')
        if (type(left) is not int or type(right) is not int or not 0 <= left < right <= len(original)
                or row.get('digest') != source['digest'] or row.get('quote') != original[left:right]):
            raise RuntimeErrorBase('writer_history_source_changed')
        return left, right
    if row.get('text') != original:
        raise RuntimeErrorBase('writer_history_source_changed')
    return 0, len(original)


def bind(db, turn, base, packet, *, authorized_recall=()):
    """Pin the eligible source and approved ranges while inside the ordinary writer's read transaction."""
    if not base['consent']['enabled']:
        raise RuntimeErrorBase('private_cloud_provider_not_authorized')
    args = three_way_route.memory_scope(turn,base) | {'session_id':turn['session_id']}
    from persona_runtime.dialogue.sessions.owner_window import for_turn
    window=for_turn(db,turn)
    if window and [r['id'] for r in packet['current']]!=[m['event_id'] for m in window.current]:
        raise RuntimeErrorBase('writer_history_source_changed')
    current = {}
    cutoff = None
    for i,item in enumerate(packet['current'],1):
        eid = item['id']
        raw = [window.current[i-1]] if window else read_messages(db,**args,message_id='event:'+eid)['messages']
        if (len(raw)!=1 or raw[0]['event_id']!=eid or raw[0]['role']!='user' or raw[0]['turn_id']!=turn['id']
                or (not window and raw[0]['session_id']!=turn['session_id']) or eid in current):
            raise RuntimeErrorBase('writer_history_source_changed')
        current[eid] = (i,raw[0])
        if cutoff is None or decision_sources.position(raw[0]) < decision_sources.position(cutoff):
            cutoff = raw[0]
    if cutoff is None:
        raise RuntimeErrorBase('writer_history_source_changed')

    # The accepted event time and the platform/source time are separate clocks in the archive.
    input_times=dict(db.execute('SELECT id,created_at FROM temp.chat_history_events '
            'WHERE id IN (SELECT value FROM json_each(?))',(encoded(list(current)),)))
    if input_times.keys()!=current.keys():
        raise RuntimeErrorBase('writer_history_source_changed')
    quote=packet.get('_accepted_quote_window')
    quoted=(quote['anchor'],*quote['before'],*quote['after'],*quote['latest']) if quote else ()
    if window:
        requested=set()
        def collect(row,field):
            eid=_key(row,field)
            if eid is not None and eid not in current:
                requested.add('event:'+eid)
            return row
        _map_rows(packet,collect)
        for item in quoted:
            collect(item,'dialogue')
        originals=window.priors(requested,until=cutoff['recorded_at'])
    pinned = {}
    timed = set()
    def pin(row, field):
        key = _key(row,field)
        if key is None:
            return row
        eid = row.get('event_id') or key
        if eid != key:
            raise RuntimeErrorBase('writer_history_source_changed')
        if eid not in pinned:
            if eid in current:
                index,source = current[eid]
            else:
                index = None
                raw = ([originals['event:'+eid]] if window else
                       read_messages(db,**args,message_id='event:'+eid,as_of=cutoff['recorded_at'])['messages'])
                if len(raw)!=1:
                    raise RuntimeErrorBase('writer_history_source_changed')
                source = raw[0]
                if (source['turn_id']==turn['id']
                        or decision_sources.position(source)>=decision_sources.position(cutoff)
                        or source['role']=='persona' and source['phase']!='main'):
                    raise RuntimeErrorBase('writer_history_source_changed')
            pinned[eid] = {'source':source,'current':index,'ranges':set(),
                           'time':input_times[eid] if index is not None else source['recorded_at']}
        record = pinned[eid]
        source=record['source']
        if source['event_id'] != eid:
            raise RuntimeErrorBase('writer_history_source_changed')
        if source['session_id'] != turn['session_id'] and (not window or field=='transcript'):
            if field != 'transcript' or (source['id'],source['digest']) not in authorized_recall:
                raise RuntimeErrorBase('writer_history_source_changed')
        record['ranges'].add(_range(row,field,source))
        if 'message_times' in row:
            timed.add(eid)
        return row
    for item in packet['current']:
        pin(item,'current')
    _map_rows(packet,pin)
    for row in quoted:
        pin(row,'dialogue')
    if timed:
        from persona_runtime.dialogue import message_time
        for eid,clocks in message_time.event_times(db,timed).items():
            pinned[eid]['message_times']=message_time.wire_times(clocks)
    return pinned


def wire_fields(packet):
    """Expose the conversation wire schema even for pure formatting and budget previews."""
    def project_row(row,field):
        if row.get('role') not in ROLES:
            return row
        fields=CITATION_FIELDS if field=='transcript' else MESSAGE_FIELDS
        return {key:value for key,value in row.items() if key in fields}
    data=_map_rows(packet,project_row)
    data['current']=[project_row(row,'current') for row in packet['current']]
    return data


def materialize(packet,sources):
    """Build conversational fields from bound archive originals. Administrative records have no message role."""
    def original(row,field):
        key=_key(row,field)
        if key is None:
            return row
        record=sources.get(key)
        if not record:
            raise RuntimeErrorBase('writer_history_source_changed')
        source=record['source']
        left,right=_range(row,field,source)
        if (left,right) not in record['ranges']:
            raise RuntimeErrorBase('writer_history_source_changed')
        if field=='transcript':
            return {'message_id':source['id'],'role':source['role'],'start':left,'end':right,'digest':source['digest'],
                    'quote':source['text'][left:right],'message_origin':source['message_origin']}
        item={'id':source['event_id'],'role':'assistant' if source['role']=='persona' else 'user',
              'text':source['text'],'time':record['time'],'message_origin':source['message_origin']}
        if source.get('literal_line_labels'):
            item['literal_line_labels']=source['literal_line_labels']
        if 'message_times' in row and record.get('message_times'):
            item['message_times']=record['message_times']
        return item

    data=_map_rows(packet,original)
    data['current']=[original(row,'current') for row in packet['current']]
    if window:=packet.get('_accepted_quote_window'):
        def window_item(row):
            item=original(row,'dialogue')
            eid=item['id']
            return item|{'event_id':eid,'target':{'kind':'event','id':eid}}
        data['_accepted_quote_window']={'input_event_id':window['input_event_id'],'anchor':window_item(window['anchor']),
                **{key:[window_item(row) for row in window[key]] for key in ('before','after','latest')}}
    return data


def project(data, sources):
    """Emit only surviving whole messages. Current members and partial quotations keep their own sources."""
    if sources is None:
        raise RuntimeErrorBase('writer_history_binding_required')
    selected, references = {}, []
    def move(row, field):
        key = _key(row,field)
        if key is None:
            return row
        record = sources.get(key)
        if record is None:
            raise RuntimeErrorBase('writer_history_source_changed')
        source = record['source']
        span = _range(row,field,source)
        if span not in record['ranges']:
            raise RuntimeErrorBase('writer_history_source_changed')
        if span != (0,len(source['text'])):
            return row
        content_field = 'quote' if field == 'transcript' else 'text'
        reference = {k:v for k,v in row.items() if k!=content_field}
        if record['current'] is not None:
            return reference | {'current_message':record['current']}
        selected[source['id']] = source
        references.append((reference,source['id']))
        return reference

    material = _map_rows(data,move)
    ordered = sorted(selected.values(),key=decision_sources.position)
    positions = {row['id']:i for i,row in enumerate(ordered,1)}
    for reference,eid in references:
        reference['history_message'] = positions[eid]
    messages = [{'role':'assistant' if r['role']=='persona' else 'user','content':r['text']} for r in ordered]
    return material,messages
