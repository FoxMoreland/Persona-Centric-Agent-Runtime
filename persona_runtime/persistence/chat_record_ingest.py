"""Write received inputs and admitted whole model outputs into the chat database. Never consume display text."""
from collections import Counter
import json

from persona_runtime.persistence.archive import encoded, fingerprint
from persona_runtime.foundation.models import RuntimeErrorBase, timestamp

INPUT = """
SELECT e.id AS event_id,e.seq AS event_seq,e.created_at AS event_created,e.session_id,e.persona_id,e.user_id,
 l.channel,l.bot,l.peer,l.state AS session_state,coalesce(t.id,b.id) AS turn_id,coalesce(t.created_at,b.created_at) AS turn_created,
 m.member_order,'user' AS role,'input' AS phase,NULL AS publication_id,e.text AS body,
 coalesce(ir.received_at,r.received_at,e.created_at) AS recorded_at,r.platform_message_id AS platform_id,r.platform_time
FROM events e JOIN session_lifecycle l ON l.session_id=e.session_id AND l.persona_id=e.persona_id AND l.user_id=e.user_id
LEFT JOIN raw_events r ON r.event_id=e.id
LEFT JOIN ingress_receipts ir ON ir.raw_event_id=r.id AND ir.event_id=e.id AND ir.session_id=l.session_id
LEFT JOIN input_batch_members m ON m.event_id=e.id
LEFT JOIN turns b ON b.input_batch_id=m.batch_id
LEFT JOIN turns t ON t.user_event_id=e.id
WHERE e.role='user' AND l.state<>'legacy_unmanaged' AND (
 (e.id GLOB 'imported.*' AND l.channel='desktop') OR
 (r.id IS NULL AND ((l.channel='desktop' AND t.id IS NOT NULL) OR
 (t.channel='qq' AND json_extract(t.origin_json,'$.bot')=l.bot AND json_extract(t.origin_json,'$.sender')=l.peer))) OR
 (r.channel=l.channel AND r.bot=l.bot AND r.peer=l.peer AND r.persona_id=e.persona_id AND r.user_id=e.user_id))
"""
OUTPUT = """
SELECT o.event_id,e.seq AS event_seq,e.created_at AS event_created,t.session_id,t.persona_id,l.user_id,l.channel,l.bot,l.peer,
 l.state AS session_state,t.id AS turn_id,t.created_at AS turn_created,NULL AS member_order,'persona' AS role,o.phase,
 o.publication_id,o.body,o.at AS recorded_at,NULL AS platform_id,NULL AS platform_time
FROM chat_output_admissions o JOIN turns t ON t.id=o.turn_id
JOIN session_lifecycle l ON l.session_id=t.session_id AND l.persona_id=t.persona_id AND l.channel=t.channel
JOIN events e ON e.id=o.event_id AND e.session_id=t.session_id AND e.persona_id=t.persona_id AND e.user_id=l.user_id AND e.role='persona'
WHERE l.state<>'legacy_unmanaged' AND (l.channel='desktop' OR
  (l.bot=json_extract(t.origin_json,'$.bot') AND l.peer=json_extract(t.origin_json,'$.sender')))
"""
MESSAGE_FIELDS=('event_id','session_id','persona_id','user_id','channel','bot','peer','turn_id','turn_created','event_seq','event_created',
                'member_order','role','phase','publication_id','recorded_at','platform_id','platform_time','origin_json','body','digest')


def _trigger(db,name,when,table,kind,expr,condition=None):
    predicate=' WHEN '+condition if condition else ''
    db.execute(f"""CREATE TRIGGER chat_capture_{name} AFTER {when} ON {table}{predicate} BEGIN
        INSERT INTO chat_archive_work(kind,source_id) SELECT '{kind}',{expr} WHERE {expr} IS NOT NULL
        ON CONFLICT(kind,source_id) DO NOTHING; END""")


def install(db):
    from persona_runtime.dialogue.replies.output_history import OUTPUTS_SQL
    from persona_runtime.persistence.schema.transcript_schema import DELIVERY_AUDIT
    db.execute(DELIVERY_AUDIT)
    db.execute('CREATE VIEW chat_input_admissions AS '+INPUT)
    db.execute('CREATE VIEW chat_output_admissions AS '+OUTPUTS_SQL)
    db.execute('CREATE VIEW chat_whole_output_admissions AS '+OUTPUT)
    for action,alias in [('INSERT','NEW'),('UPDATE','NEW'),('DELETE','OLD')]:
        _trigger(db,'session_'+action.lower(),action,'session_lifecycle','session',alias+'.session_id')
    _trigger(db,'event_new','INSERT','events','event','NEW.id',"NEW.role IN ('persona','user')")
    for table in ('raw_events','ingress_receipts','input_batch_members'):
        _trigger(db,table,'INSERT',table,'event','NEW.event_id')
    _trigger(db,'turn_new','INSERT','turns','turn','NEW.id')
    _trigger(db,'turn_link','UPDATE OF user_event_id,reply_event_id,input_batch_id,status','turns','turn','NEW.id',
             "NEW.user_event_id IS NOT OLD.user_event_id OR NEW.reply_event_id IS NOT OLD.reply_event_id OR NEW.input_batch_id IS NOT OLD.input_batch_id OR (NEW.status='completed' AND OLD.status<>'completed')")
    # Output admission can occur before the visible-event id is assigned. The canonical producer creates that event in the same transaction.
    for table,expr in [('expression_speech_publications','(SELECT turn_id FROM expression_speech_units WHERE id=NEW.utterance_id)'),
                       ('expression_publications','NEW.turn_id'),('reply_batches','NEW.turn_id')]:
        _trigger(db,table,'INSERT',table,'turn',expr)
        if table!='reply_batches':
            _trigger(db,table+'_link','UPDATE OF canonical_event_id',table,'turn',expr,'NEW.canonical_event_id IS NOT OLD.canonical_event_id')
    _trigger(db,'accepted_attempt','UPDATE OF status','attempts','turn','NEW.turn_id',"NEW.status='completed' AND OLD.status<>'completed'")
    _trigger(db,'context_receipt','INSERT','context_uses','turn','NEW.turn_id')
    _trigger(db,'privacy_revoke','INSERT','session_privacy_events','revoke','NEW.session_id','NEW.enabled=0')
    from persona_runtime.channels.desktop.desktop_messages import BRANCH_PREFIX
    for action,alias in [('INSERT','NEW'),('UPDATE','NEW'),('DELETE','OLD')]:
        _trigger(db,'branch_'+action.lower(),action,'knowledge_control','session',
                 f'substr({alias}.key,{len(BRANCH_PREFIX)+1})',f"{alias}.key GLOB '{BRANCH_PREFIX}*'")


def save_sessions(db, ids=None):
    from persona_runtime.channels.desktop.desktop_messages import BRANCH_PREFIX
    where='' if ids is None else ' WHERE l.session_id IN (SELECT value FROM json_each(?))'
    params=[BRANCH_PREFIX] if ids is None else [BRANCH_PREFIX,encoded(sorted(ids))]
    locked=db.execute("""SELECT 1 FROM chatlog.sessions a JOIN main.session_lifecycle l USING(session_id)
        WHERE (a.persona_id<>l.persona_id OR a.user_id<>l.user_id OR a.channel IS NOT l.channel OR a.bot<>l.bot OR a.peer<>l.peer)
        AND EXISTS(SELECT 1 FROM chatlog.messages m WHERE m.session_id=a.session_id) LIMIT 1""").fetchone()
    if locked:raise RuntimeErrorBase('chat_record_session_rebound')
    sql="""SELECT l.session_id,l.persona_id,l.user_id,l.channel,l.bot,l.peer,l.state,l.created_at,l.sealed_at,
               l.continued_from_session_id,k.value AS branch_json
        FROM session_lifecycle l LEFT JOIN knowledge_control k ON k.key=?||l.session_id"""+where
    db.execute("""INSERT INTO chatlog.sessions SELECT * FROM ("""+sql+""") WHERE 1
        ON CONFLICT(session_id) DO UPDATE SET state=excluded.state,sealed_at=excluded.sealed_at,
        continued_from_session_id=excluded.continued_from_session_id,branch_json=excluded.branch_json,
        channel=excluded.channel,bot=excluded.bot,peer=excluded.peer""",params)
    if ids:
        db.execute('DELETE FROM chatlog.sessions WHERE session_id IN (SELECT value FROM json_each(?)) '
                   'AND NOT EXISTS(SELECT 1 FROM main.session_lifecycle l WHERE l.session_id=chatlog.sessions.session_id)',
                   (encoded(sorted(ids)),))


def _eligible(db,view,where='',args=()):
    return [dict(r) for r in db.execute('SELECT * FROM '+view+where,args)]


def bind_imported_turns(db,turns=None):
    """All members of a documentary turn share its verified ID, including the second and following user inputs."""
    sql="""SELECT m.event_id,t.id,t.created_at FROM chatlog.messages m JOIN main.turns t
        ON t.id=substr(m.event_id,10,instr(substr(m.event_id,10),'.')-1)
        AND t.source_key='imported.'||t.id AND t.session_id=m.session_id AND t.persona_id=m.persona_id
        WHERE m.turn_id IS NULL AND m.role='user' AND m.event_id GLOB 'imported.*.*'
        AND m.event_seq BETWEEN json_extract(t.origin_json,'$.first_seq') AND json_extract(t.origin_json,'$.last_seq')"""
    args=()
    if turns is not None:
        sql+=' AND t.id IN (SELECT value FROM json_each(?))'
        args=(encoded(sorted(turns)),)
    for eid,tid,clock in db.execute(sql,args).fetchall():
        db.execute('UPDATE chatlog.messages SET turn_id=?,turn_created=? WHERE event_id=? AND turn_id IS NULL',(tid,clock,eid))


def install_source_controls(db):
    db.execute("""CREATE TABLE chatlog.unresolved_originals(
        event_id TEXT PRIMARY KEY,session_id TEXT,role TEXT,body TEXT,raw_clock TEXT,origin_json TEXT)""")
    db.execute('DROP TRIGGER IF EXISTS main.chat_capture_fact_source')
    _trigger(db,'fact_source','INSERT','memory_sources','fact_citations','NEW.memory_id')
    _trigger(db,'shown_utterance','INSERT','expression_utterances','turn','NEW.turn_id')
    from persona_runtime.persistence.chat_record_metadata import delivery_ids
    delivery_ids(db)


def accept_local_user(db,event_id):
    """Admit an explicit local user's original at the desktop entry point, even without a model turn."""
    row=db.execute("""SELECT e.id AS event_id,e.seq AS event_seq,e.created_at AS event_created,e.session_id,
        e.persona_id,e.user_id,l.channel,l.bot,l.peer,NULL AS turn_id,NULL AS turn_created,NULL AS member_order,
        e.role,'input' AS phase,NULL AS publication_id,e.text AS body,e.created_at AS recorded_at,
        NULL AS platform_id,NULL AS platform_time FROM main.events e JOIN main.session_lifecycle l
        ON l.session_id=e.session_id AND l.persona_id=e.persona_id AND l.user_id=e.user_id
        WHERE e.id=? AND e.role='user' AND l.channel='desktop' AND l.state='active'""",(event_id,)).fetchone()
    if row is None:
        raise RuntimeErrorBase('chat_record_local_input_scope_invalid')
    save_sessions(db,{row['session_id']})
    _save(db,[dict(row)])


def _save(db,rows,*,positions=None):
    from persona_runtime.dialogue.message_origin import receipt_origins
    from persona_runtime.persistence.chat_record_metadata import decorate
    counts=Counter(r['event_id'] for r in rows)
    origins=receipt_origins(db,counts,output_source='main.chat_output_admissions')
    ambiguous={eid for eid,n in counts.items() if n!=1}
    for eid in ambiguous:
        if db.execute('SELECT 1 FROM chatlog.messages WHERE event_id=?',(eid,)).fetchone():
            raise RuntimeErrorBase('chat_record_duplicate_source')
        db.execute("INSERT INTO chatlog.intake_issues VALUES(?,'ambiguous_source') ON CONFLICT(event_id) DO NOTHING",(eid,))
    for row in sorted(rows,key=lambda r:((positions or {}).get(r['event_id'],r['event_seq']),r['event_id'])):
        eid=row['event_id']
        if eid in ambiguous:
            continue
        if db.execute('SELECT 1 FROM chatlog.withdrawals WHERE event_id=?',(eid,)).fetchone():
            if positions is None:
                continue
        source=origins.get(eid)
        if not isinstance(row['body'],str):
            raise RuntimeErrorBase('chat_record_origin_missing')
        if not source or source['role']!=row['role'] or not source['sender'] or not source['timestamp']:
            db.execute("INSERT OR IGNORE INTO chatlog.intake_issues VALUES(?,'origin_unresolved')",(eid,))
            db.execute('INSERT OR IGNORE INTO chatlog.unresolved_originals VALUES(?,?,?,?,?,?)',
                       (eid,row['session_id'],row['role'],row['body'],row['platform_time'] or row['event_created'],encoded(source)))
            continue
        held=db.execute('SELECT body FROM chatlog.unresolved_originals WHERE event_id=?',(eid,)).fetchone()
        if held and held[0]!=row['body']:
            raise RuntimeErrorBase('chat_record_original_conflict')
        body=row['body']
        row.update(origin_json=encoded(source),digest=fingerprint(body))
        existing=db.execute('SELECT * FROM chatlog.messages WHERE event_id=?',(eid,)).fetchone()
        if existing:
            if existing['retired']:
                continue
            fixed=('session_id','persona_id','user_id','channel','bot','peer','role','publication_id','body','digest','origin_json')
            if any(existing[k]!=row[k] for k in fixed) or (existing['turn_id'] is not None and
                    row['turn_id'] is not None and existing['turn_id']!=row['turn_id']):
                raise RuntimeErrorBase('chat_record_original_conflict')
            db.execute('UPDATE chatlog.messages SET turn_id=coalesce(turn_id,?),turn_created=coalesce(turn_created,?),'
                       'member_order=coalesce(member_order,?) WHERE event_id=?',
                       (row['turn_id'],row['turn_created'],row['member_order'],eid))
        else:
            fields=list(MESSAGE_FIELDS)
            if positions is not None:
                if eid not in positions:raise RuntimeErrorBase('chat_record_migration_locator_missing')
                fields.insert(0,'seq');row['seq']=positions[eid]
            db.execute('INSERT INTO chatlog.messages('+','.join(fields)+') VALUES('+','.join('?' for _ in fields)+')',
                       [row[k] for k in fields])
        db.execute('DELETE FROM chatlog.intake_issues WHERE event_id=?',(eid,))
        db.execute('DELETE FROM chatlog.unresolved_originals WHERE event_id=?',(eid,))
        actor=None
        if eid.startswith('imported.') and row['role']=='user':
            from persona_runtime.dialogue.message_origin import document_sender
            meta=db.execute('SELECT origin_json FROM turns WHERE id=? AND session_id=?',(eid.split('.')[1],row['session_id'])).fetchone()
            actor=document_sender(json.loads(meta[0] or '{}'),eid) if meta else None
        decorate(db,row,source,sender_account=actor)
        if positions is None and row['role']=='persona':
            from persona_runtime.persistence.chat_record_links import link_new_output
            link_new_output(db,row)
            if not existing and db.execute("SELECT 1 FROM conversations WHERE transport_id=?", (row["session_id"],)).fetchone():
                from persona_runtime.dialogue.unified import record_reply
                record_reply(db, row)


def preserve_imported_outputs(db,ids=None):
    """Retain document evidence when it cannot establish an admitted PCAR model output."""
    where='' if ids is None else ' AND e.id IN (SELECT value FROM json_each(?))'
    args=() if ids is None else (encoded(sorted(ids)),)
    for row in db.execute("""SELECT e.id,e.session_id,e.role,e.text,e.created_at,t.origin_json
            FROM main.events e JOIN main.turns t ON e.id GLOB 'imported.'||t.id||'.*' AND e.session_id=t.session_id
            WHERE e.id GLOB 'imported.*' AND e.role='persona'
            AND NOT EXISTS(SELECT 1 FROM chatlog.messages m WHERE m.event_id=e.id)
            AND NOT EXISTS(SELECT 1 FROM chatlog.withdrawals w WHERE w.event_id=e.id)"""+where,args):
        eid,sid,role,text,at,meta=row
        detail=json.loads(meta or '{}').get('sources',{}).get(eid,{})
        db.execute("INSERT OR IGNORE INTO chatlog.intake_issues VALUES(?,'unverified_imported_output')",(eid,))
        db.execute('INSERT OR IGNORE INTO chatlog.unresolved_originals VALUES(?,?,?,?,?,?)',
                   (eid,sid,role,detail.get('original',text),detail.get('raw_time') or at,encoded(detail)))


def flush(db):
    jobs=db.execute('SELECT kind,source_id FROM main.chat_archive_work ORDER BY seq').fetchall()
    if not jobs:return
    by_kind={}
    for kind,ident in jobs:by_kind.setdefault(kind,set()).add(ident)
    turns=by_kind.get('turn',set());events=by_kind.get('event',set())
    sessions=by_kind.get('session',set())
    if sessions:save_sessions(db,sessions)
    if any(e.startswith('imported.') for e in events):
        preserve_imported_outputs(db,{e for e in events if e.startswith('imported.')})
    if turns or events:
        terms=[];args=[]
        for name,values in [('turn_id',turns),('event_id',events)]:
            if values:
                terms.append(name+' IN (SELECT value FROM json_each(?))');args.append(encoded(sorted(values)))
        where=' AS candidate WHERE ('+' OR '.join(terms)+') AND NOT EXISTS(SELECT 1 FROM chatlog.messages stored WHERE stored.event_id=candidate.event_id)'
        rows=_eligible(db,'main.chat_input_admissions',where,args)
        rows.extend(_eligible(db,'main.chat_whole_output_admissions',where,args))
        if rows:
            save_sessions(db,{r['session_id'] for r in rows})
            _save(db,rows)
        # Ingress can precede turn formation. Complete only the relationship, never reread an archived body.
        if turns:
            links=db.execute("""SELECT t.id,t.created_at,t.session_id,t.persona_id,e.id AS event_id,b.member_order
                FROM turns t JOIN events e ON e.id=t.user_event_id OR e.id IN
                    (SELECT event_id FROM input_batch_members WHERE batch_id=t.input_batch_id)
                LEFT JOIN input_batch_members b ON b.batch_id=t.input_batch_id AND b.event_id=e.id
                WHERE t.id IN (SELECT value FROM json_each(?)) AND e.role='user'""",(encoded(sorted(turns)),))
            for tid,at,sid,pid,eid,ordinal in links:
                old=db.execute('SELECT turn_id FROM chatlog.messages WHERE event_id=? AND session_id=? AND persona_id=?',(eid,sid,pid)).fetchone()
                if old and old[0] not in (None,tid):raise RuntimeErrorBase('chat_record_original_conflict')
                if old:db.execute('UPDATE chatlog.messages SET turn_id=?,turn_created=coalesce(turn_created,?),'
                                  'member_order=coalesce(member_order,?) WHERE event_id=?',(tid,at,ordinal,eid))
        if turns:
            bind_imported_turns(db,turns)
    from persona_runtime.persistence.chat_record_metadata import delivery_ids
    publications={r[0] for r in db.execute('SELECT publication_id FROM chatlog.messages WHERE turn_id IN '
                  '(SELECT value FROM json_each(?)) AND publication_id IS NOT NULL',(encoded(sorted(turns)),))} if turns else set()
    delivery_ids(db,receipts=by_kind.get('receipt',set()),parts=by_kind.get('part',set()),publications=publications)
    # Older construction copies can still enqueue receipt deletion. Only explicit archive
    # clear, withdrawal, or session deletion may affect an already admitted message.
    for sid in by_kind.get('revoke',()):
        revoke=db.execute('SELECT created_at FROM session_privacy_events WHERE session_id=? AND enabled=0 '
                          'ORDER BY revision DESC LIMIT 1',(sid,)).fetchone()
        if revoke and db.execute('SELECT 1 FROM chatlog.sessions WHERE session_id=?',(sid,)).fetchone():
            db.execute('INSERT INTO chatlog.grants VALUES(?,0,?) ON CONFLICT(session_id) DO UPDATE SET enabled=0,changed_at=excluded.changed_at',
                       (sid,revoke[0]))
    from persona_runtime.memory.chat_record_memory import admit,append_citations
    for kind in ('fact','summary'):
        for ident in by_kind.get(kind,()):
            admit(db,kind,ident)
    for ident in by_kind.get('fact_citations',()):
        append_citations(db,ident)
    for event_id in by_kind.get('uc_access',()):
        db.execute("""INSERT INTO chatlog.conversation_changes(conversation_id,event_id,kind)
            SELECT conversation_id,event_id,'access' FROM chatlog.conversation_events WHERE event_id=?""",(event_id,))
    db.executemany('DELETE FROM main.chat_archive_work WHERE kind=? AND source_id=?',jobs)


def migrate_40(db):
    save_sessions(db)
    db.execute('INSERT INTO chatlog.boundaries SELECT * FROM main.transcript_boundaries')
    db.execute('INSERT INTO chatlog.grants SELECT g.* FROM main.transcript_grants g JOIN chatlog.sessions s USING(session_id)')
    db.execute('INSERT INTO chatlog.withdrawals SELECT * FROM main.transcript_withdrawals')
    last=0
    while True:
        chunk=db.execute("SELECT seq,source_id FROM main.transcript_entries WHERE kind='event' AND seq>? ORDER BY seq LIMIT 1000",(last,)).fetchall()
        if not chunk:break
        positions={eid:seq for seq,eid in chunk};last=chunk[-1][0]
        where=' WHERE event_id IN (SELECT value FROM json_each(?))'
        args=(encoded(list(positions)),)
        rows=_eligible(db,'main.chat_input_admissions',where,args)+_eligible(db,'main.chat_whole_output_admissions',where,args)
        _save(db,rows,positions=positions)
    expected=db.execute("""SELECT count(*) FROM (SELECT event_id FROM main.chat_input_admissions GROUP BY event_id HAVING count(*)=1
        UNION ALL SELECT event_id FROM main.chat_whole_output_admissions)""").fetchone()[0]
    if expected!=db.execute('SELECT (SELECT count(*) FROM chatlog.messages)+(SELECT count(*) FROM chatlog.unresolved_originals)').fetchone()[0]:
        raise RuntimeErrorBase('chat_record_backfill_mismatch')
    db.execute("""INSERT OR IGNORE INTO chatlog.intake_issues SELECT source_id,reason FROM main.transcript_unresolved u
        WHERE u.kind='event' AND NOT EXISTS(SELECT 1 FROM chatlog.messages m WHERE m.event_id=u.source_id)""")
    db.execute("""INSERT OR IGNORE INTO chatlog.unresolved_originals
        SELECT e.id,e.session_id,e.role,e.text,e.created_at,NULL FROM main.events e JOIN chatlog.intake_issues i ON i.event_id=e.id
        WHERE e.role='user'""")
    preserve_imported_outputs(db)
    bind_imported_turns(db)
    # Keep pre-existing pagination and privacy watermarks even when the highest locator was a non-chat event.
    old=db.execute('SELECT coalesce(max(seq),0) FROM main.transcript_entries').fetchone()[0]
    seq=db.execute("SELECT seq FROM chatlog.sqlite_sequence WHERE name='messages'").fetchone()
    if seq:db.execute("UPDATE chatlog.sqlite_sequence SET seq=max(seq,?) WHERE name='messages'",(old,))
    elif old:db.execute("INSERT INTO chatlog.sqlite_sequence VALUES('messages',?)",(old,))
    db.execute("""UPDATE chatlog.messages AS m SET retired=1,body=NULL,digest=NULL WHERE EXISTS
        (SELECT 1 FROM chatlog.boundaries b WHERE b.persona_id=m.persona_id AND b.user_id=m.user_id AND b.channel=m.channel
        AND b.bot=m.bot AND b.peer=m.peer AND m.seq<=b.cutoff)""")
    db.execute('DELETE FROM chatlog.line_labels WHERE event_id IN (SELECT event_id FROM chatlog.messages WHERE retired=1)')
    from persona_runtime.persistence.chat_record_metadata import delivery_ids
    delivery_ids(db)
    return expected


def freeze_legacy(db):
    # Operational evidence remains owned by its original subsystem. All retired transcript tables stop receiving writes.
    for name, in db.execute("SELECT name FROM main.sqlite_master WHERE type='trigger' AND name GLOB 'transcript_*'").fetchall():
        db.execute('DROP TRIGGER "'+name.replace('"','""')+'"')
    for view in ('transcript_unresolved','transcript_messages','transcript_sources','transcript_output_messages'):
        db.execute('DROP VIEW IF EXISTS '+view)
    for table in ('transcript_entries','transcript_boundaries','transcript_grants','transcript_withdrawals'):
        if db.execute("SELECT 1 FROM main.sqlite_master WHERE type='table' AND name=?",(table,)).fetchone():
            # A frozen locator cannot veto legitimate session or persona deletion through an old foreign key.
            if db.execute('PRAGMA main.foreign_key_list('+table+')').fetchone():
                db.execute('CREATE TABLE frozen40_detached AS SELECT * FROM '+table)
                db.execute('DROP TABLE '+table)
                db.execute('ALTER TABLE frozen40_detached RENAME TO '+table)
            for action in ('INSERT','UPDATE','DELETE'):
                db.execute(f"""CREATE TRIGGER IF NOT EXISTS frozen40_{table}_{action.lower()} BEFORE {action} ON {table}
                    BEGIN SELECT RAISE(ABORT,'legacy_transcript_frozen'); END""")


def receive_group(store,pid,bot,group,author,platform_id,platform_time,received,body):
    """Intake for already-authorized group text events. The window and the actual sender are distinct coordinates."""
    from persona_runtime.persistence import chat_record_store
    from persona_runtime.persistence.chat_record_metadata import decorate
    from persona_runtime.dialogue.message_origin import binding,source_time
    from persona_runtime.foundation.models import LOCAL_USER_ID
    from persona_runtime.dialogue.sessions.sessions import select
    if (not all(isinstance(v,str) and v for v in (pid,bot,group,author,platform_id,body))
            or author==bot or not source_time(received)):
        raise RuntimeErrorBase('chat_record_group_receipt_invalid')
    peer='group:'+group
    with store.connection(write=True) as db:
        chat_record_store.ready(db)
        eid='group.input.'+fingerprint([pid,bot,group,platform_id])
        clock=None if platform_time is None else str(platform_time)
        prior=db.execute('SELECT * FROM chatlog.messages WHERE event_id=?',(eid,)).fetchone()
        current_scope={'persona_id':pid,'user_id':LOCAL_USER_ID,'channel':'qq','bot':bot,'peer':author}
        origin=binding(current_scope,'user',('platform',clock),('received',prior['recorded_at'] if prior else received))
        if prior:
            if (prior['persona_id']!=pid or prior['bot']!=bot or prior['peer']!=peer or prior['origin_json']!=encoded(origin) or prior['platform_time']!=clock
                    or not prior['retired'] and (prior['body']!=body or prior['digest']!=fingerprint(body))):
                raise RuntimeErrorBase('chat_record_original_conflict')
            return eid
        sid=select(db,pid,'qq',origin={'bot':bot,'sender':peer})
        chat_record_store.ready(db)
        row={'event_id':eid,'session_id':sid,'persona_id':pid,'user_id':LOCAL_USER_ID,'channel':'qq','bot':bot,'peer':peer,
             'turn_id':None,'turn_created':None,'event_seq':0,'event_created':received,'member_order':None,'role':'user','phase':'input',
             'publication_id':None,'recorded_at':received,'platform_id':platform_id,'platform_time':clock,
             'origin_json':encoded(origin),'body':body,'digest':fingerprint(body)}
        db.execute('INSERT INTO chatlog.messages('+','.join(MESSAGE_FIELDS)+') VALUES('+','.join('?' for _ in MESSAGE_FIELDS)+')',
                   [row[k] for k in MESSAGE_FIELDS])
        decorate(db,row,origin,sender_account=author)
        return eid
