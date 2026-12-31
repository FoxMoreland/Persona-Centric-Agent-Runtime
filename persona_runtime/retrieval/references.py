"""Accepted reference bindings and per-execution metadata, never model retries."""
import json
from persona_runtime.persistence.archive import (binding, encoded, read_exact, resolve, scope,
                      reference_group, reference_selection, serialize_reference_block)
from persona_runtime.foundation.models import LOCAL_USER_ID, RuntimeErrorBase, identifier, timestamp


class ReferenceError(ValueError):
    def __init__(self, code, manifest):
        super().__init__(code)
        self.manifest = manifest


def capture(conn, event_id, selected_scope, target, *, max_input_chars=None):
    from persona_runtime.dialogue import quote_context
    from persona_runtime.persistence.chat_record_store import ready
    ready(conn)
    original=conn.execute('SELECT session_id FROM temp.chat_history_events WHERE id=?',(event_id,)).fetchone()
    if not original:
        raise RuntimeErrorBase('reference_unavailable')
    sid=original[0]
    if selected_scope['channel']=='qq' and target.get('kind')=='platform_message':
        from persona_runtime.dialogue import message_window
        bound=message_window.freeze(conn,selected_scope,sid,event_id,target,max_input_chars)
        version=quote_context.QQ_VERSION
    elif quote_context.is_quote(target):
        bound = quote_context.freeze(conn, selected_scope['persona_id'], sid, event_id, target,
                                     max_input_chars=max_input_chars)
        version = quote_context.VERSION
    else:
        resolved = resolve(conn, selected_scope, target)
        if selected_scope['channel'] == 'desktop':
            from persona_runtime.channels.desktop.desktop_messages import branch
            if branch(conn, sid) and resolved.get('session_id') != sid:
                raise RuntimeErrorBase('reference_unavailable')
        bound = binding(resolved)
        version = 1
    conn.execute('INSERT INTO input_references VALUES (?,?,?,?,?,?,?,?,?,?)',
                 (event_id, selected_scope['persona_id'], LOCAL_USER_ID, selected_scope['channel'], selected_scope['bot'], selected_scope['peer'], encoded(target), encoded(bound), version, timestamp()))


def prepare(conn, turn):
    from persona_runtime.dialogue import quote_context
    try:
        quote = quote_context.read(conn, turn)
    except RuntimeErrorBase as error:
        raise ReferenceError(str(error), {'references': [{'status': str(error)}]}) from error
    if quote:
        return quote_context.content(quote), quote_context.manifest(quote)
    rows = conn.execute('SELECT r.* FROM input_references r JOIN input_batch_members m ON m.event_id=r.event_id WHERE m.batch_id=? ORDER BY m.member_order', (turn.get('input_batch_id'),)).fetchall()
    manifest = {'references':[], 'turn_ids':[], 'reference_characters':0}
    groups = []; seen = set(); selections = []
    for row in rows:
        row = dict(row); bound = json.loads(row['binding_json'])
        entry = {'input_event_id':row['event_id'],'accepted_status':bound['status'],'target':bound.get('target')}
        manifest['references'].append(entry)
        if bound['status'] != 'found':
            entry['status']=bound['status'];raise ReferenceError('reference_'+bound['status'],manifest)
        selected = scope(row['persona_id'],row['channel'],row['bot'],row['peer'])
        current = read_exact(conn, selected, bound['target'])
        if current['status']!='found':
            entry['status']=current['status'];raise ReferenceError('reference_unavailable',manifest)
        reply_order = {reply['id']: index for index,reply in enumerate(current['replies'])}
        # A newly confirmed output is not silently added to an accepted reference.
        current['replies']=[r for r in current['replies'] if r['id'] in bound['reply_ids']]
        if binding(current)['hash'] != bound['hash']:
            entry['status']='changed';raise ReferenceError('reference_source_changed',manifest)
        entry['status']='found'; entry['turn_id']=bound['turn_id']
        selections.append(reference_selection(row['event_id'],current))
        origin_key=('outbound',bound['outbound_id']) if bound.get('outbound_id') else ('turn',bound['turn_id'])
        if origin_key not in seen:
            seen.add(origin_key)
            if bound.get('outbound_id'):manifest.setdefault('outbound_ids',[]).append(bound['outbound_id'])
            else:manifest['turn_ids'].append(bound['turn_id'])
            groups.append(reference_group(current))
        group=next(g for g in groups if g['turn_id']==bound['turn_id'] and g.get('outbound_id')==bound.get('outbound_id'))
        if bound['target'] not in group['targets']:group['targets'].append(bound['target'])
        # Each accepted member may have a different confirmed-reply snapshot.
        # Merge only replies explicitly fixed by those bindings, never newly
        # sent text that was absent from every accepted choice.
        existing = {reply['id'] for reply in group['replies']}
        group['replies'].extend(reply for reply in current['replies'] if reply['id'] not in existing)
        group['replies'].sort(key=lambda reply:reply_order[reply['id']])
    from persona_runtime.dialogue import message_time
    if message_time.enabled(turn):
        proof = {}
        for group in groups:
            events = group['members'] + group['replies']
            times = message_time.event_times(conn, [e['id'] for e in events], group['turn_id'])
            message_time.annotate_events(events, times)
            proof.update(times)
        manifest['message_time_bindings'] = proof
    from persona_runtime.persistence.archive import bind_reference_origins
    for group in groups:
        bind_reference_origins(conn,group)
    block = serialize_reference_block(groups,selections)
    manifest['reference_characters']=len(block)
    if len(block)>12000:raise ReferenceError('reference_budget_exceeded',manifest)
    return block,manifest


def record_check(conn, turn, manifest, error=None, attempt_id=None):
    if not manifest.get('references'): return
    previous = conn.execute('SELECT 1 FROM reference_checks WHERE turn_id=?',(turn['id'],)).fetchone()
    conn.execute('INSERT INTO reference_checks VALUES (?,?,?,?,?,?,?,?,?)',
                 (identifier(),turn['id'],turn['persona_id'],LOCAL_USER_ID,'retry' if previous else 'initial',attempt_id,encoded(manifest),error,timestamp()))
