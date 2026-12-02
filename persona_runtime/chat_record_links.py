"""Retrieval provenance owned by the transcript. Only verified original addresses are stored here."""
import json
from .archive import encoded,fingerprint
from .models import RuntimeErrorBase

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
    from .storage import execute_schema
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


def carried(db,child):
    return [('event:'+r[0],None) for r in db.execute('SELECT l.parent_id FROM chatlog.message_links l '
        'JOIN temp.chat_history_events m ON m.id=l.parent_id AND m.digest=l.digest WHERE l.event_id=? ORDER BY m.archive_seq',
        (child,))]


def groups_for_output(db,child):
    groups={}
    for r in db.execute('SELECT m.turn_id,m.id,m.digest,m.role FROM chatlog.message_links l '
        'JOIN temp.chat_history_events m ON m.id=l.parent_id AND m.digest=l.digest WHERE l.event_id=? ORDER BY m.archive_seq',(child,)):
        groups.setdefault(r[0],[]).append(['event:'+r[1],r[2],r[3]])
    return groups


def link_new_output(db,row):
    """Bind actual decided source IDs at admission. Historical writer contexts are never imported as new edges."""
    if row['role']!='persona' or not row['turn_id']:return
    from . import single_retrieval
    frame=single_retrieval.saved(db,row['turn_id'],'source_index')
    if not frame or frame.get('archive_id')!=id_of(db):return
    refs=single_retrieval.saved(db,row['turn_id'],'memory') or ()
    for record in refs:
        if record.get('state')!='exchange_sources':continue
        for source in record.get('sources',()):
            if source.get('kind') not in ('anchor','quoted_source'):continue
            parent=source['id'].removeprefix('event:')
            r=db.execute('SELECT digest,session_id,recorded_at FROM chatlog.messages WHERE event_id=? AND retired=0',(parent,)).fetchone()
            if (not r or r[0]!=source['digest'] or r[1]!=row['session_id'] or parent==row['event_id']):
                raise RuntimeErrorBase('memory_recall_source_unavailable')
            from .transcript import _instant
            if _instant(r[2])>_instant(row['recorded_at']):raise RuntimeErrorBase('memory_recall_source_unavailable')
            kind='verified_quote' if source['kind']=='quoted_source' else 'decision_source'
            db.execute("INSERT OR IGNORE INTO chatlog.message_links VALUES(?,?,?,?)",(row['event_id'],parent,kind,r[0]))
