"""Retrieval provenance owned by the transcript. Only verified original addresses are stored here."""
import json
from persona_runtime.persistence.archive import encoded,fingerprint
from persona_runtime.foundation.models import RuntimeErrorBase

SCHEMA="""
CREATE TABLE chatlog.recall_bindings(receipt TEXT PRIMARY KEY,session_id TEXT NOT NULL REFERENCES sessions(session_id) ON DELETE CASCADE,
    question_event TEXT NOT NULL REFERENCES messages(event_id) ON DELETE CASCADE,data TEXT NOT NULL);
CREATE TABLE chatlog.recall_calls(slot TEXT PRIMARY KEY,data TEXT NOT NULL);
CREATE TABLE chatlog.recall_results(receipt TEXT NOT NULL REFERENCES recall_bindings(receipt) ON DELETE CASCADE,
    origin TEXT NOT NULL,state TEXT NOT NULL,PRIMARY KEY(receipt,origin));
CREATE TABLE chatlog.recall_sources(receipt TEXT NOT NULL,origin TEXT NOT NULL,ordinal INTEGER NOT NULL,event_id TEXT NOT NULL
    REFERENCES messages(event_id) ON DELETE CASCADE,start INTEGER NOT NULL,end INTEGER NOT NULL,digest TEXT NOT NULL,role TEXT NOT NULL,
    PRIMARY KEY(receipt,origin,ordinal),FOREIGN KEY(receipt,origin) REFERENCES recall_results(receipt,origin) ON DELETE CASCADE);
CREATE TABLE chatlog.message_links(event_id TEXT NOT NULL REFERENCES messages(event_id) ON DELETE CASCADE,
    parent_id TEXT NOT NULL REFERENCES messages(event_id) ON DELETE CASCADE,kind TEXT NOT NULL,digest TEXT NOT NULL,
    PRIMARY KEY(event_id,parent_id,kind));
CREATE TABLE chatlog.memory_citations(owner TEXT NOT NULL,event_id TEXT NOT NULL REFERENCES messages(event_id) ON DELETE CASCADE,
    start INTEGER NOT NULL,end INTEGER NOT NULL,digest TEXT NOT NULL,role TEXT NOT NULL,origin_hash TEXT NOT NULL,
    PRIMARY KEY(owner,event_id,start,end));
"""


def install(db):
    from persona_runtime.persistence.storage import execute_schema
    execute_schema(db,SCHEMA)
    for suffix,action in [('clear','UPDATE OF retired ON messages WHEN NEW.retired=1 AND OLD.retired=0'),('delete','DELETE ON messages')]:
        db.execute(f"""CREATE TRIGGER chatlog.recall_cleanup_{suffix} BEFORE {action} BEGIN
          UPDATE recall_calls SET data=json_remove(json_set(data,'$.state','retired'),'$.raw')
            WHERE json_extract(data,'$.receipt') IN (SELECT receipt FROM recall_bindings WHERE question_event=OLD.event_id
                    UNION SELECT receipt FROM recall_sources WHERE event_id=OLD.event_id);
          DELETE FROM recall_bindings WHERE question_event=OLD.event_id OR receipt IN
                 (SELECT receipt FROM recall_sources WHERE event_id=OLD.event_id);
          DELETE FROM memory_citations WHERE event_id=OLD.event_id;
          DELETE FROM message_links WHERE event_id=OLD.event_id OR parent_id=OLD.event_id;
        END""")


def id_of(db):
    return db.execute('SELECT archive_id FROM chatlog.meta WHERE slot=1').fetchone()[0]


def save_result(db,receipt,origin,result):
    items=[(i,r['message_id'].removeprefix('event:'),r['start'],r['end'],r['digest'],r['role']) for i,r in enumerate(result['items'])]
    previous=db.execute('SELECT state FROM chatlog.recall_results WHERE receipt=? AND origin=?',(receipt,origin)).fetchone()
    if previous:
        old=[tuple(r) for r in db.execute('SELECT ordinal,event_id,start,end,digest,role FROM chatlog.recall_sources '
             'WHERE receipt=? AND origin=? ORDER BY ordinal',(receipt,origin))]
        if previous[0]!=result['state'] or old!=items:
            raise RuntimeErrorBase('memory_recall_result_conflict')
        return
    db.execute('INSERT INTO chatlog.recall_results VALUES(?,?,?)',(receipt,origin,result['state']))
    db.executemany('INSERT INTO chatlog.recall_sources VALUES(?,?,?,?,?,?,?,?)',
                   ((receipt,origin,*r) for r in items))


def result(db,receipt,origin):
    row=db.execute('SELECT state FROM chatlog.recall_results WHERE receipt=? AND origin=?',(receipt,origin)).fetchone()
    if not row:raise RuntimeErrorBase('memory_recall_receipt_missing')
    items=[{'message_id':'event:'+r[0],'start':r[1],'end':r[2],'digest':r[3],'role':r[4]}
           for r in db.execute('SELECT event_id,start,end,digest,role FROM chatlog.recall_sources '
                               'WHERE receipt=? AND origin=? ORDER BY ordinal',(receipt,origin))]
    return {'state':row[0],'items':items}


def cite(db,owner,row,start,end):
    """Register an extracted memory's exact message and source span, without copying a second chat body."""
    if not owner or not 0<=start<end<=len(row['text']) or row['digest']!=fingerprint(row['text']):
        raise RuntimeErrorBase('memory_recall_source_unavailable')
    original=db.execute('SELECT text,digest,role,origin_json FROM temp.chat_history_events WHERE id=? AND session_id=?',
                        (row['event_id'],row['session_id'])).fetchone()
    if (not original or tuple(original[:3])!=(row['text'],row['digest'],row['role'])
            or json.loads(original[3])!=row['message_origin']):
        raise RuntimeErrorBase('memory_recall_source_unavailable')
    db.execute('INSERT OR IGNORE INTO chatlog.memory_citations VALUES(?,?,?,?,?,?,?)',
        (owner,row['event_id'],start,end,row['digest'],row['role'],fingerprint(row['message_origin'])))


def _linked(db,child,window):
    sql="""SELECT m.turn_id,m.id,m.digest,m.role,m.archive_seq FROM chatlog.message_links l
        JOIN temp.chat_history_events m ON m.id=l.parent_id AND m.digest=l.digest WHERE l.event_id=?"""
    args=[child]
    if window is not None:
        if window.db is not db:
            raise RuntimeErrorBase('owner_dialogue_binding_changed')
        sql+=""" UNION ALL SELECT m.turn_id,m.id,m.digest,m.role,m.archive_seq
            FROM chatlog.owner_dialogue_links l
            JOIN temp.chat_history_events m ON m.id=l.parent_id AND m.digest=l.digest
            WHERE l.event_id=? AND l.stream=? AND m.persona_id=? AND m.session_id IN (SELECT value FROM json_each(?))"""
        args.extend((child,window.pair['stream'],window.pid,encoded(list(window.scopes))))
    return db.execute(sql+" ORDER BY archive_seq",args)


def carried(db,child,*,window=None):
    return [('event:'+r[1],None) for r in _linked(db,child,window)]


def groups_for_output(db,child,*,window=None):
    groups={}
    for r in _linked(db,child,window):
        groups.setdefault(r[0],[]).append(['event:'+r[1],r[2],r[3]])
    return groups


def link_new_output(db,row):
    """Bind actual decided source IDs at admission. Historical writer contexts are never imported as new edges."""
    if row['role']!='persona' or not row['turn_id']:return
    from persona_runtime.retrieval import single_retrieval
    frame=single_retrieval.saved(db,row['turn_id'],'source_index')
    if not frame or frame.get('archive_id')!=id_of(db):return
    refs=single_retrieval.saved(db,row['turn_id'],'memory') or ()
    for record in refs:
        if record.get('state')!='exchange_sources':continue
        for source in record.get('sources',()):
            if source.get('kind') not in ('anchor','quoted_source'):continue
            parent=source['id'].removeprefix('event:')
            r=db.execute('SELECT digest,session_id,recorded_at FROM chatlog.messages WHERE event_id=? AND retired=0',(parent,)).fetchone()
            if (not r or r[0]!=source['digest'] or parent==row['event_id']):
                raise RuntimeErrorBase('memory_recall_source_unavailable')
            from persona_runtime.persistence.transcript import _instant
            if _instant(r[2])>_instant(row['recorded_at']):raise RuntimeErrorBase('memory_recall_source_unavailable')
            kind='verified_quote' if source['kind']=='quoted_source' else 'decision_source'
            edge=(row['event_id'],parent,kind,r[0])
            if r[1]==row['session_id']:
                db.execute("INSERT OR IGNORE INTO chatlog.message_links VALUES(?,?,?,?)",edge)
            else:
                from persona_runtime.dialogue.sessions.owner_window import linked_parent
                if not linked_parent(db,frame,row,parent):
                    raise RuntimeErrorBase('memory_recall_source_unavailable')
                db.execute("""INSERT OR IGNORE INTO chatlog.owner_dialogue_links
                    SELECT ?,?,?,?,stream,authority FROM owner_dialogue_groups WHERE turn_id=?""",
                    (*edge,row['turn_id']))


def check_owner_links(db):
    if not db.execute("""SELECT 1 FROM chatlog.sqlite_schema WHERE type='table'
                        AND name='owner_dialogue_links'""").fetchone():
        return
    if db.execute("""SELECT 1 FROM chatlog.owner_dialogue_links l
        LEFT JOIN chatlog.messages c ON c.event_id=l.event_id
        LEFT JOIN chatlog.messages p ON p.event_id=l.parent_id
        LEFT JOIN owner_dialogue_groups dest ON dest.turn_id=c.turn_id
        LEFT JOIN owner_dialogue_members m ON m.event_id=p.event_id
        LEFT JOIN owner_dialogue_groups src ON src.id=m.source_group
        LEFT JOIN owner_dialogue_groups carried ON carried.id=m.reply_group
        LEFT JOIN owner_dialogue_groups reply ON reply.turn_id=p.turn_id
        WHERE c.retired OR p.retired OR p.digest IS NOT l.digest OR c.role IS NOT 'persona'
            OR c.session_id=p.session_id OR c.persona_id<>p.persona_id OR c.user_id<>p.user_id
            OR dest.stream IS NOT l.stream OR dest.authority IS NOT l.authority
            OR dest.session_id IS NOT c.session_id OR dest.persona_id IS NOT c.persona_id
            OR p.seq>=dest.first_seq OR dest.first_seq>=c.seq
            OR (p.role='user' AND (src.session_id IS NOT p.session_id OR src.stream IS NOT l.stream
                OR carried.stream IS NOT l.stream OR m.digest IS NOT l.digest OR m.archive_seq<>p.seq))
            OR (p.role='persona' AND (reply.stream IS NOT l.stream OR reply.session_id IS NOT p.session_id))
        LIMIT 1""").fetchone():
        raise RuntimeErrorBase('chat_record_owner_link_invalid')
