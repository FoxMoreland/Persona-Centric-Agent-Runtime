"""Bind a conversational message to its stored sender and source time without changing its body."""
import hashlib
import json
from datetime import datetime, timedelta, timezone

from persona_runtime.foundation.models import RuntimeErrorBase

ZONE = timezone(timedelta(hours=8))
ROLES = {'user':'user', 'persona':'persona', 'assistant':'persona'}


def source_time(value):
    """Only convert values with a defined timezone, including OneBot Unix seconds."""
    try:
        if isinstance(value, str) and value.isascii() and value.isdigit() and len(value) in (10, 13):
            divisor = 1000 if len(value) == 13 else 1
            parsed = datetime.fromtimestamp(int(value) / divisor, timezone.utc)
        elif isinstance(value, str):
            parsed = datetime.fromisoformat(value)
        else:
            return None
        if parsed.tzinfo is None:
            return None
        return parsed.astimezone(ZONE).isoformat()
    except (OSError, OverflowError, ValueError):
        return None


def sender_key(scope, role):
    role = ROLES.get(role)
    if role is None:
        raise RuntimeErrorBase('message_origin_role_invalid')
    channel = scope.get('channel')
    if channel == 'qq':
        actor = scope.get('peer') if role == 'user' else scope.get('bot')
    else:
        actor = scope.get('user_id') if role == 'user' else scope.get('persona_id')
    if not actor or not channel or not scope.get('persona_id'):
        return None
    # A local persona namespace prevents a platform account number from appearing in model input.
    identity = [scope['persona_id'], channel, role, actor]
    digest = hashlib.sha256(json.dumps(identity,ensure_ascii=False,separators=(',',':')).encode()).hexdigest()
    return role + '.' + digest[:24]


def document_sender(metadata,event_id):
    """An identified participant in an imported document has a distinct local source identity."""
    source=metadata.get('sources',{}).get(event_id,{})
    speaker=source.get('speaker')
    document=metadata.get('import_document')
    if isinstance(speaker,str) and speaker.strip() and document:
        return 'import:'+json.dumps([document,speaker],ensure_ascii=False,separators=(',',':'))
    return None


def binding(scope, role, *clocks):
    canonical = ROLES.get(role)
    if canonical is None:
        raise RuntimeErrorBase('message_origin_role_invalid')
    for name, value in clocks:
        stamp = source_time(value)
        if stamp is not None:
            return {'role':canonical, 'sender':sender_key(scope,canonical), 'timestamp':stamp, 'time_source':name}
    return {'role':canonical, 'sender':sender_key(scope,canonical), 'timestamp':None, 'time_source':'unknown'}


def event_origins(db, event_ids):
    """A model-facing binding is always read from the same store as the original conversation."""
    from persona_runtime.persistence import chat_record_store
    return chat_record_store.origins(db,list(event_ids))


def receipt_origins(db,event_ids,*,output_source=None):
    """Resolve technical source metadata at intake or for a non-dialogue service notice."""
    ids = list(dict.fromkeys(i for i in event_ids if isinstance(i,str) and i))
    if not ids:
        return {}
    encoded_ids = json.dumps(ids)
    from persona_runtime.dialogue.replies.output_history import OUTPUTS_SQL
    outputs = dict(db.execute('SELECT event_id,at FROM '+(output_source or '('+OUTPUTS_SQL+')')+
                              ' WHERE event_id IN (SELECT value FROM json_each(?))',(encoded_ids,)))
    rows = db.execute("""SELECT e.id,e.role,e.session_id,e.persona_id,e.user_id,e.created_at,l.channel,l.bot,l.peer,
             r.channel AS raw_channel,r.bot AS raw_bot,r.peer AS raw_peer,r.platform_time,
             r.received_at AS raw_received,i.received_at AS received,
             i.channel AS ingress_channel,i.bot AS ingress_bot,i.peer AS ingress_peer
        FROM events e LEFT JOIN session_lifecycle l ON l.session_id=e.session_id AND l.persona_id=e.persona_id AND l.user_id=e.user_id
        LEFT JOIN raw_events r ON r.event_id=e.id AND r.persona_id=e.persona_id AND r.user_id=e.user_id
        LEFT JOIN ingress_receipts i ON i.event_id=e.id AND i.session_id=e.session_id AND i.persona_id=e.persona_id
        WHERE e.id IN (SELECT value FROM json_each(?)) AND e.role IN ('user','persona')""",(encoded_ids,))
    result = {}
    imported = {}
    for row in rows:
        eid,role = row['id'],row['role']
        lifecycle = (row['channel'],row['bot'],row['peer'])
        raw_scope = (row['raw_channel'],row['raw_bot'],row['raw_peer'])
        receipt_scope=(row['ingress_channel'],row['ingress_bot'],row['ingress_peer'])
        known={key for key in (lifecycle,raw_scope,receipt_scope) if key[0]}
        if len(known)>1:
            raise RuntimeErrorBase('message_origin_scope_changed')
        channel,bot,peer = next(iter(known),lifecycle)
        scope = {'persona_id':row['persona_id'],'user_id':row['user_id'],'channel':channel,'bot':bot,'peer':peer}
        if not known:
            from persona_runtime.persistence.archive import find_turn,turn_scope
            turn=find_turn(db,'event',eid)
            if turn and (turn['session_id'],turn['persona_id'])==(row['session_id'],row['persona_id']):
                scope=turn_scope(db,dict(turn))
                channel=scope['channel']
        if eid.startswith('imported.'):
            from persona_runtime.imports.import_history import imported_time
            tid = eid.split('.')[1]
            if tid not in imported:
                record = db.execute('SELECT origin_json FROM turns WHERE id=? AND session_id=?',(tid,row['session_id'])).fetchone()
                imported[tid] = json.loads(record[0] or '{}') if record else {}
            origin = imported[tid]
            if role=='user':
                scope=dict(scope,user_id=document_sender(origin,eid))
            clocks = [('imported',imported_time(origin,eid,row['created_at'])),('import_recorded',origin.get('imported_at')),
                      ('event_recorded',row['created_at'])]
        elif role == 'persona':
            clocks = [('model_output',outputs.get(eid)),('event_recorded',row['created_at'])]
        else:
            clocks = [('platform',row['platform_time'] if channel=='qq' else None),('received',row['received'] or row['raw_received']),
                      ('event_recorded',row['created_at'])]
        found = binding(scope,role,*clocks)
        if eid in result and result[eid] != found:
            raise RuntimeErrorBase('message_origin_ambiguous')
        result[eid] = found
    return result


def attach(db, rows):
    """Load the body and its actor from the transcript, including when a caller holds an older projection."""
    rows=list(rows)
    ids = [(r.get('event_id') or r['id']).removeprefix('event:') for r in rows]
    from persona_runtime.persistence.chat_record_store import originals,labels
    found=originals(db,ids)
    prefixes=labels(db,ids)
    output = []
    for row,eid in zip(rows,ids,strict=True):
        source = found.get(eid)
        if source is None or ROLES.get(row['role']) != source['role']:
            raise RuntimeErrorBase('message_origin_source_changed')
        item=dict(row,text=source['text'],message_origin=json.loads(source['origin_json']))
        if eid in prefixes:item['literal_line_labels']=prefixes[eid]
        output.append(item)
    return output


def organization_input(db, payload):
    """Bind older pending organization inputs from original events before constructing a new request."""
    events=payload.get('events')
    if not events:
        return payload
    fresh=attach(db,events)
    for old,new in zip(events,fresh,strict=True):
        if 'message_origin' in old and old['message_origin']!=new['message_origin']:
            raise RuntimeErrorBase('message_origin_source_changed')
    result=payload|{'events':fresh}
    meta=payload.get('automatic_memory',{})
    specialist=meta.get('specialist')
    if specialist:
        sources=dict(specialist['sources'])
        for item in fresh:
            source=sources[item['id']]
            if 'message_origin' in source and source['message_origin']!=item['message_origin']:
                raise RuntimeErrorBase('message_origin_source_changed')
            sources[item['id']]=source|{'message_origin':item['message_origin']}
        result['automatic_memory']=meta|{'specialist':specialist|{'sources':sources}}
    return result


def spoken(row, *, role=None):
    """Re-project a complete input or a selected span with its own source binding."""
    actual = ROLES.get(row.get('role',role))
    if actual is None or (role is not None and actual!=ROLES.get(role)):
        raise RuntimeErrorBase('message_origin_role_invalid')
    origin = row.get('message_origin')
    if origin is None:
        # Local adapters may have a known role and a recorded time without an authenticated account.
        # This also keeps old stored projections readable without inventing an actor ID or time.
        clock = row.get('recorded_at') or row.get('time') or row.get('created_at')
        origin = binding({},actual,('event_recorded',clock))
    if not valid(origin,actual):
        raise RuntimeErrorBase('message_origin_source_changed')
    result={'role':actual,'text':row['text'],'message_origin':dict(origin)}
    if row.get('literal_line_labels'):result['literal_line_labels']=row['literal_line_labels']
    return result


def valid(origin,role):
    if not isinstance(origin,dict) or set(origin)!={'role','sender','timestamp','time_source'}:
        return False
    canonical=ROLES.get(role)
    if canonical is None or origin['role']!=canonical:
        return False
    sender=origin['sender']
    if sender is not None:
        if not isinstance(sender,str) or not sender.startswith(canonical+'.'):
            return False
        token=sender[len(canonical)+1:]
        if len(token)!=24 or any(c not in '0123456789abcdef' for c in token):
            return False
    stamp=origin['timestamp']
    if stamp is None:
        return origin['time_source']=='unknown'
    return (origin['time_source'] in ('platform','received','model_output','event_recorded','imported','import_recorded','archive_recorded')
            and isinstance(stamp,str) and source_time(stamp)==stamp)


def encoder_text(text, origin):
    """Format a local model input without changing offsets in the archived text."""
    if origin is None:
        return text
    return json.dumps(origin,ensure_ascii=False,sort_keys=True,separators=(',',':'))+'\n'+text
