"""Bounded, transaction-consistent projections of canonical ordinary archives."""
from persona_runtime.persistence.archive import encoded, fingerprint, project_turn
from persona_runtime.persistence.archive_query import MAX_DOCUMENTS, MAX_SOURCE_CHARS, SearchFailure
from persona_runtime.imports.import_history import group as imported_group
from persona_runtime.imports.import_memory_scope import imported
from persona_runtime.foundation.models import LOCAL_USER_ID, timestamp


def chunks(rows, size=400):
    for start in range(0, len(rows), size):
        yield rows[start:start+size]


def capture(store, spec, budget):
    with store.connection() as conn:
        return capture_connection(conn,spec,budget)


def capture_connection(conn,spec,budget,*,before_order=None,prefer_session=None,keys_only=False):
    selected=spec['scope']
    budget.watch(conn)
    if not conn.execute('SELECT 1 FROM personas WHERE id=?', (selected['persona_id'],)).fetchone():
        raise SearchFailure('unavailable')
    args = [selected['persona_id'], selected['channel'], selected['bot'], selected['peer']]
    from persona_runtime.dialogue.replies.output_history import source_sql
    sql = f"""SELECT t.rowid AS creation_order,t.id,t.input_batch_id,t.persona_id,t.session_id,
        t.channel,t.user_event_id,t.reply_event_id,t.status,t.created_at,t.origin_json,t.source_key FROM turns t
        LEFT JOIN input_batches b ON b.id=t.input_batch_id
        WHERE t.persona_id=? AND t.channel=? AND (t.status='completed' OR EXISTS(SELECT 1 FROM {source_sql(conn)} o WHERE o.turn_id=t.id))
        AND (t.source_key NOT LIKE 'imported.%' OR t.user_event_id IS NOT NULL OR t.reply_event_id IS NOT NULL)
        AND COALESCE(b.bot,json_extract(t.origin_json,'$.bot'),'')=?
        AND COALESCE(b.peer,json_extract(t.origin_json,'$.sender'),'')=?"""
    if spec['session_id']:
        sql += ' AND t.session_id=?'
        args.append(spec['session_id'])
        known = conn.execute('SELECT 1 FROM turns t LEFT JOIN input_batches b ON b.id=t.input_batch_id WHERE t.session_id=? AND t.persona_id=? AND t.channel=? AND COALESCE(b.bot,json_extract(t.origin_json,\'$.bot\'),\'\')=? AND COALESCE(b.peer,json_extract(t.origin_json,\'$.sender\'),\'\')=? LIMIT 1',
                             (spec['session_id'], *args[:4])).fetchone()
        current = conn.execute('SELECT 1 FROM channel_sessions WHERE session_id=? AND persona_id=? AND channel=? AND user_id=?',
                               (spec['session_id'], selected['persona_id'],selected['channel'],LOCAL_USER_ID)).fetchone()
        if not known and not (current and selected['channel']=='desktop'):
            raise SearchFailure('unavailable')
    if before_order is not None:
        sql += ' AND t.rowid<?';args.append(before_order)
    # The same source set as load_turn_sources, including the reply Event.
    sql += """ AND NOT EXISTS(SELECT 1 FROM source_exclusions x WHERE
        x.event_id=t.user_event_id OR x.event_id=t.reply_event_id OR
        x.event_id IN (SELECT m.event_id FROM input_batch_members m WHERE m.batch_id=t.input_batch_id))
        """
    if prefer_session is not None:
        sql += ' ORDER BY CASE WHEN t.session_id=? THEN 0 ELSE 1 END,t.rowid DESC,t.id ASC LIMIT ?'
        args.append(prefer_session)
    else:
        sql += ' ORDER BY t.rowid DESC,t.id ASC LIMIT ?'
    args.append(50 if spec['window']=='recent_50' or spec['window'].startswith('dialogue_') else MAX_DOCUMENTS+1)
    from persona_runtime.retrieval.knowledge_service import turn_usable
    turns = [dict(r) for r in conn.execute(sql,args) if turn_usable(conn,r['id'])]
    if len(turns)>MAX_DOCUMENTS:
        raise SearchFailure('query_budget_exceeded')
    if keys_only:return {'turn_ids':[t['id'] for t in turns],'orders':{t['id']:t['creation_order'] for t in turns}}
    groups, documents = [], []
    characters = 0
    for batch in chunks(turns):
        budget.check()
        turn_ids = [t['id'] for t in batch]
        from persona_runtime.dialogue.replies.output_history import archive_replies,admitted_outputs
        outputs=admitted_outputs(conn,turn_ids)
        marks = ','.join('?' for _ in turn_ids)
        member_rows = list(conn.execute(f'''SELECT t.id AS tid,m.member_order,e.id,e.role,e.text,e.created_at
            FROM turns t JOIN input_batch_members m ON m.batch_id=t.input_batch_id
            JOIN temp.chat_history_events e ON e.id=m.event_id AND e.persona_id=t.persona_id AND e.user_id=?
            WHERE t.id IN ({marks}) ORDER BY m.member_order''',(LOCAL_USER_ID,*turn_ids)))
        members = {}
        for row in member_rows:
            members.setdefault(row['tid'],[]).append({k:row[k] for k in ('id','role','text','created_at')})
        event_ids = list({t['user_event_id'] for t in batch}|{t['reply_event_id'] for t in batch if t['reply_event_id']})
        events = {}
        for event_chunk in chunks(event_ids):
            slots=','.join('?' for _ in event_chunk)
            events.update({r['id']:dict(r) for r in conn.execute(f'SELECT id,role,text,created_at FROM temp.chat_history_events WHERE id IN ({slots})',event_chunk)})
        raws = {}
        for row in conn.execute(f'''SELECT e.turn_id AS tid,r.id,e.id AS event_id,e.platform_id AS platform_message_id,e.platform_time,
            e.recorded_at AS received_at,r.representation FROM temp.chat_history_events e JOIN main.raw_events r ON r.event_id=e.id
            WHERE e.turn_id IN ({marks}) AND e.role='user' ORDER BY e.archive_seq''',turn_ids):
            raws.setdefault(row['tid'],[]).append({k:row[k] for k in row.keys() if k!='tid'})
        for turn in batch:
            budget.check()
            tid = turn['id']
            semantic = events.get(turn['reply_event_id'])
            if imported(turn):
                # Role packages and legacy transcripts use the same canonical turn identity.
                group=imported_group(conn,turn,selected,{'kind':'turn','id':tid})
            else:
                single=events.get(turn['user_event_id'])
                mem = members.get(tid,[]) if turn['input_batch_id'] else ([single] if single else [])
                group = project_turn(turn,selected,{'kind':'turn','id':tid},mem,raws.get(tid,[]),False,outputs.get(tid,()))
            group=archive_replies(group,outputs.get(tid,()),conn)
            if group['status']!='found':
                continue
            groups.append(group)
            from persona_runtime.persistence.chat_record_store import origins
            recorded_origins=origins(conn,[s['id'] for s in group['members']+group['replies']])
            raw_by_id = {r['event_id']:r for r in group['raw_metadata']}
            for source in group['members']+group['replies']:
                sid=source['id']
                raw = raw_by_id.get(sid,{})
                recorded = source.get('created_at') or (semantic or {}).get('created_at')
                if group["coverage"] == "imported_transcript":
                    recorded = source.get("created_at")
                document = {'document_id':sid,'turn_id':tid,'session_id':turn['session_id'],
                    'target':{'kind':'event','id':sid},
                    'source_kind':'imported_message' if group['coverage']=='imported_transcript' else 'user_event' if source.get('role')=='user' else 'model_output',
                    'text':source['text'],'source_hash':fingerprint(source['text']),'message_origin':recorded_origins[sid],
                    'times':{'recorded':recorded,'received':raw.get('received_at'),'platform':raw.get('platform_time'),
                             'sent':None},'coverage':group['coverage']}
                characters += len(document['text'])
                documents.append(document)
                if len(documents)>MAX_DOCUMENTS or characters>MAX_SOURCE_CHARS:
                    raise SearchFailure('query_budget_exceeded')
    budget.check()
    # Include membership, order, eligibility, delivery state and time gaps.
    payload = {'scope':selected,'session_id':spec['session_id'],'window':spec['window'],
               'groups':groups,'documents':documents}
    return payload | {'digest':fingerprint(payload),'read_at':timestamp(),'characters':characters,'orders':{t['id']:t['creation_order'] for t in turns}}


def window_manifest(corpus):
    return {'kind':corpus['window'],'order':'turn_creation_desc','turn_ids':[g['turn_id'] for g in corpus['groups']],
            'turn_count':len(corpus['groups']),'source_digest':corpus['digest'],
            'coverage':'most_recent_50_usable_turns' if corpus['window']=='recent_50' else 'authorized_partition'}
