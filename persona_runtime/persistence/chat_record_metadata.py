"""Window-independent senders, literal line labels, and opaque quote locators in the transcript database."""
import json
from persona_runtime.persistence.archive import encoded, fingerprint
from persona_runtime.foundation.models import RuntimeErrorBase

SCHEMA="""
CREATE TABLE chatlog.participants (
 sender TEXT PRIMARY KEY, role TEXT NOT NULL, channel TEXT NOT NULL, native_id TEXT NOT NULL, persona_id TEXT NOT NULL
);
CREATE TABLE chatlog.line_labels (
 event_id TEXT NOT NULL REFERENCES messages(event_id) ON DELETE CASCADE,
 label_start INTEGER NOT NULL,label_end INTEGER NOT NULL,line_end INTEGER NOT NULL,
 label TEXT NOT NULL,PRIMARY KEY(event_id,label_start)
);
CREATE TABLE chatlog.reference_ids (
 session_id TEXT NOT NULL REFERENCES sessions(session_id) ON DELETE CASCADE,
 namespace TEXT NOT NULL,identifier TEXT NOT NULL,event_id TEXT NOT NULL REFERENCES messages(event_id) ON DELETE CASCADE,
 PRIMARY KEY(session_id,namespace,identifier,event_id)
);
CREATE INDEX chatlog.lookup_sender_time ON messages(session_id,json_extract(origin_json,'$.sender'),json_extract(origin_json,'$.timestamp'));
CREATE VIEW chatlog.message_records AS SELECT m.*,json_extract(origin_json,'$.sender') AS sender,
 json_extract(origin_json,'$.timestamp') AS message_time,json_extract(origin_json,'$.time_source') AS time_source
 FROM messages m;
"""


def line_labels(body):
    """Record visible prefix coordinates only. A textual prefix grants no platform identity."""
    cursor=0
    for line in body.splitlines(keepends=True):
        original=line.rstrip('\r\n')
        start=len(original)-len(original.lstrip())
        candidates=[p for c in ('：',':') if (p:=original.find(c,start))>=0]
        if candidates:
            pos=min(candidates)
            stop=len(original[:pos].rstrip())
            if start<stop<=start+64 and original[pos+1:].strip() and not original[pos+1:].startswith('//'):
                yield cursor+start,cursor+stop,cursor+len(original),original[start:stop]
        cursor+=len(line)


def decorate(db,row,origin,sender_account=None):
    native=sender_account if sender_account is not None else (
        (row['peer'] if origin['role']=='user' else row['bot']) if row['channel']=='qq'
        else (row['user_id'] if origin['role']=='user' else row['persona_id']))
    values=(origin['sender'],origin['role'],row['channel'],native,row['persona_id'])
    db.execute('INSERT OR IGNORE INTO chatlog.participants VALUES(?,?,?,?,?)',values)
    actor=db.execute('SELECT sender,role,channel,native_id,persona_id FROM chatlog.participants WHERE sender=?',(origin['sender'],)).fetchone()
    if not actor or tuple(actor)!=values:
        raise RuntimeErrorBase('chat_record_participant_conflict')
    if row['body'] is not None:
        db.executemany('INSERT OR IGNORE INTO chatlog.line_labels VALUES(?,?,?,?,?)',
                       ((row['event_id'],*span) for span in line_labels(row['body'])))
    if row['platform_id']:
        db.execute("INSERT OR IGNORE INTO chatlog.reference_ids VALUES(?,'platform',?,?)",
                   (row['session_id'],row['platform_id'],row['event_id']))
    if db.execute("SELECT 1 FROM chatlog.sqlite_schema WHERE name='message_clocks'").fetchone():
        save_clock(db,row,origin)


def install_clocks(db):
    db.execute("""CREATE TABLE chatlog.message_clocks(
        event_id TEXT PRIMARY KEY REFERENCES messages(event_id) ON DELETE CASCADE,
        recorded_at TEXT NOT NULL, source TEXT NOT NULL, precision TEXT NOT NULL, receipt_id TEXT)""")
    db.execute("""CREATE TRIGGER chatlog.original_coordinates BEFORE UPDATE OF seq,persona_id,user_id,channel,bot,peer,
        event_seq,event_created,publication_id,platform_time,platform_id,phase ON messages
        BEGIN SELECT RAISE(ABORT,'chat_record_immutable'); END""")
    db.execute("DROP TRIGGER IF EXISTS main.chat_capture_event_removed")
    for row in db.execute("SELECT * FROM chatlog.messages"):
        save_clock(db,row,json.loads(row['origin_json']))


def save_clock(db,row,origin):
    from persona_runtime.dialogue.message_time import stamp
    kind=origin['time_source']
    value=origin['timestamp']
    raw=receipt=None
    if not value or not origin['sender']:
        raise RuntimeErrorBase('chat_record_origin_missing')
    if kind in ('received','model_output'):
        value=row['recorded_at']
    elif kind=='event_recorded':
        value=row['event_created']
    if kind=='received' and row['channel']=='desktop':
        entry=db.execute('SELECT id FROM main.ingress_receipts WHERE event_id=?',(row['event_id'],)).fetchone()
        receipt=entry[0] if entry else None
    if kind=='imported':
        from persona_runtime.imports.import_history import imported_time
        split=row['event_id'].split('.')
        saved=db.execute('SELECT origin_json FROM main.turns WHERE id=?',(split[1],)).fetchone()
        metadata=json.loads(saved[0] or '{}') if saved else {}
        raw=metadata.get('sources',{}).get(row['event_id'],{}).get('raw_time')
        value=imported_time(metadata,row['event_id'],row['event_created']) or value
    item=stamp(value,kind,receipt,raw) or stamp(origin['timestamp'],kind)
    if not item:
        raise RuntimeErrorBase('chat_record_clock_invalid')
    db.execute('INSERT OR IGNORE INTO chatlog.message_clocks VALUES(?,?,?,?,?)',
               (row['event_id'],item['recorded_at'],kind,item['precision'],receipt))


def delivery_ids(db,*,receipts=None,parts=None,publications=None):
    # These are addresses of displayed records. Their bodies and displayed portions are never copied.
    if receipts is None or receipts or publications:
        where=[];params=[]
        if receipts is not None:
            if receipts:
                where.append('i.receipt_id IN (SELECT value FROM json_each(?))');params.append(encoded(sorted(receipts)))
            if publications:
                where.append('i.publication_id IN (SELECT value FROM json_each(?))');params.append(encoded(sorted(publications)))
        extra=' AND ('+' OR '.join(where)+')' if where else ''
        rows=db.execute("""SELECT m.session_id,m.event_id,i.id,i.ordinal,json_extract(k.value,'$') AS platform
            FROM chatlog.messages m JOIN expression_speech_publications p ON p.id=m.publication_id
            JOIN expression_speech_items i ON i.publication_id=p.id AND i.revision=p.revision AND i.state='presented'
            LEFT JOIN knowledge_control k ON k.key='qq.platform.speech.'||i.receipt_id
            WHERE m.retired=0"""+extra,params)
        for sid,eid,part,ordinal,platform in rows:
            db.execute("INSERT OR IGNORE INTO chatlog.reference_ids VALUES(?,'local',?,?)",(sid,part,eid))
            db.execute("INSERT OR IGNORE INTO chatlog.reference_ids VALUES(?,'display_index',?,?)",(sid,encoded([eid,ordinal]),eid))
            if platform is not None:db.execute("INSERT OR IGNORE INTO chatlog.reference_ids VALUES(?,'platform',?,?)",(sid,str(platform),eid))
    if parts is None or parts or publications:
        where=[];params=[]
        if parts is not None:
            if parts:
                where.append('d.id IN (SELECT value FROM json_each(?))');params.append(encoded(sorted(parts)))
            if publications:
                where.append('d.reply_batch_id IN (SELECT value FROM json_each(?))');params.append(encoded(sorted(publications)))
        extra=' AND ('+' OR '.join(where)+')' if where else ''
        for sid,eid,part,ordinal,platform in db.execute("""SELECT m.session_id,m.event_id,d.id,d.stream_seq,d.platform_message_id
            FROM chatlog.messages m JOIN reply_delivery_parts d ON d.reply_batch_id=m.publication_id
            WHERE m.retired=0 AND d.state IN ('sent','resolved')"""+extra,params):
            db.execute("INSERT OR IGNORE INTO chatlog.reference_ids VALUES(?,'local',?,?)",(sid,part,eid))
            db.execute("INSERT OR IGNORE INTO chatlog.reference_ids VALUES(?,'display_index',?,?)",(sid,encoded([eid,ordinal]),eid))
            if platform is not None:db.execute("INSERT OR IGNORE INTO chatlog.reference_ids VALUES(?,'platform',?,?)",(sid,str(platform),eid))
    if publications is None or publications:
        where='' if publications is None else ' AND m.publication_id IN (SELECT value FROM json_each(?))'
        args=() if publications is None else (encoded(sorted(publications)),)
        for sid,eid,part,ordinal in db.execute("""SELECT m.session_id,m.event_id,u.id,u.ordinal FROM chatlog.messages m
                JOIN expression_utterances u ON u.publication_id=m.publication_id WHERE m.retired=0"""+where,args):
            db.execute("INSERT OR IGNORE INTO chatlog.reference_ids VALUES(?,'local',?,?)",(sid,part,eid))
            db.execute("INSERT OR IGNORE INTO chatlog.reference_ids VALUES(?,'display_index',?,?)",(sid,encoded([eid,ordinal]),eid))


def install(db):
    from persona_runtime.persistence.storage import execute_schema
    from persona_runtime.persistence.chat_record_ingest import _trigger
    execute_schema(db,SCHEMA)
    prefix='qq.platform.speech.'
    for action in ('INSERT','UPDATE'):
        _trigger(db,'platform_'+action.lower(),action,'knowledge_control','receipt',f'substr(NEW.key,{len(prefix)+1})',
                 f"NEW.key GLOB '{prefix}*'")
    _trigger(db,'speech_shown','UPDATE OF state,receipt_id','expression_speech_items','receipt','NEW.receipt_id',"NEW.state='presented'")
    for action in ('INSERT','UPDATE OF state,platform_message_id'):
        _trigger(db,'part_'+('insert' if action=='INSERT' else 'update'),action,'reply_delivery_parts','part','NEW.id',
                 "NEW.state IN ('sent','resolved')")


def upgrade_first_candidate(db):
    install(db)
    for row in db.execute('SELECT * FROM chatlog.messages'):
        decorate(db,row,json.loads(row['origin_json']))
    delivery_ids(db)
