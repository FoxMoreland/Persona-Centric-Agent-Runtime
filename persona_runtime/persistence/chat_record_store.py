"""Authoritative whole conversation messages in an instance-bound SQLite file."""
from contextlib import closing
from pathlib import Path
import json
import sqlite3
from uuid import uuid4

from persona_runtime.persistence.archive import encoded, fingerprint
from persona_runtime.foundation.models import RuntimeErrorBase, timestamp

VERSION = 7
RUNTIME_VERSION = 42
APPLICATION_ID = 0x50434154
FILE = 'chat-transcript.sqlite3'

TABLES = """
CREATE TABLE chatlog.meta (slot INTEGER PRIMARY KEY CHECK(slot=1), archive_id TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL);
CREATE TABLE chatlog.sessions (
    session_id TEXT PRIMARY KEY, persona_id TEXT NOT NULL, user_id TEXT NOT NULL, channel TEXT,
    bot TEXT NOT NULL, peer TEXT NOT NULL, state TEXT NOT NULL, created_at TEXT NOT NULL, sealed_at TEXT,
    continued_from_session_id TEXT, branch_json TEXT
);
CREATE INDEX chatlog.sessions_window ON sessions(persona_id,user_id,channel,bot,peer,created_at);
CREATE TABLE chatlog.messages (
    seq INTEGER PRIMARY KEY AUTOINCREMENT, event_id TEXT NOT NULL UNIQUE, session_id TEXT NOT NULL
        REFERENCES sessions(session_id) ON DELETE CASCADE,
    persona_id TEXT NOT NULL, user_id TEXT NOT NULL, channel TEXT NOT NULL, bot TEXT NOT NULL, peer TEXT NOT NULL,
    turn_id TEXT, turn_created TEXT, event_seq INTEGER NOT NULL, event_created TEXT NOT NULL,
    member_order INTEGER, role TEXT NOT NULL CHECK(role IN ('user','persona')), phase TEXT NOT NULL,
    publication_id TEXT UNIQUE, recorded_at TEXT NOT NULL, platform_id TEXT, platform_time TEXT,
    origin_json TEXT NOT NULL, body TEXT, digest TEXT, retired INTEGER NOT NULL DEFAULT 0 CHECK(retired IN (0,1)),
    CHECK((retired=0 AND body IS NOT NULL AND digest IS NOT NULL) OR (retired=1 AND body IS NULL AND digest IS NULL))
);
CREATE INDEX chatlog.messages_session ON messages(session_id,seq);
CREATE INDEX chatlog.messages_turn ON messages(turn_id,role,seq);
CREATE INDEX chatlog.messages_platform ON messages(channel,bot,peer,platform_id);
CREATE TABLE chatlog.boundaries (
    persona_id TEXT NOT NULL,user_id TEXT NOT NULL,channel TEXT NOT NULL,bot TEXT NOT NULL,peer TEXT NOT NULL,
    generation INTEGER NOT NULL,cutoff INTEGER NOT NULL,cleared_at TEXT NOT NULL,
    PRIMARY KEY(persona_id,user_id,channel,bot,peer,generation)
);
CREATE TABLE chatlog.grants (session_id TEXT PRIMARY KEY REFERENCES sessions(session_id) ON DELETE CASCADE,
    enabled INTEGER NOT NULL CHECK(enabled IN (0,1)),changed_at TEXT NOT NULL);
CREATE TABLE chatlog.withdrawals (event_id TEXT PRIMARY KEY,withdrawn_at TEXT NOT NULL);
CREATE TABLE chatlog.intake_issues (event_id TEXT PRIMARY KEY,reason TEXT NOT NULL);
CREATE VIEW chatlog.outputs AS SELECT turn_id,phase,event_id,publication_id,body,recorded_at AS at
    FROM messages WHERE role='persona' AND retired=0;
CREATE TRIGGER chatlog.original_immutable BEFORE UPDATE OF body,digest,role,session_id,event_id,origin_json,recorded_at
    ON messages WHEN NEW.role<>OLD.role OR NEW.session_id<>OLD.session_id OR NEW.event_id<>OLD.event_id
    OR NEW.origin_json<>OLD.origin_json OR NEW.recorded_at<>OLD.recorded_at
    OR ((NEW.body IS NOT OLD.body OR NEW.digest IS NOT OLD.digest) AND NOT(OLD.retired=0 AND NEW.retired=1
    AND NEW.body IS NULL AND NEW.digest IS NULL))
    BEGIN SELECT RAISE(ABORT,'chat_record_immutable'); END;
"""
PRIMARY = """
CREATE TABLE chat_archive_link (slot INTEGER PRIMARY KEY CHECK(slot=1),archive_id TEXT NOT NULL UNIQUE,
    cutover_at TEXT NOT NULL, legacy_schema INTEGER NOT NULL);
CREATE TABLE chat_archive_work (seq INTEGER PRIMARY KEY AUTOINCREMENT,kind TEXT NOT NULL,source_id TEXT NOT NULL,
    UNIQUE(kind,source_id));
"""

def active(db):
    return db.execute('PRAGMA main.user_version').fetchone()[0]==RUNTIME_VERSION


def attached(db):
    return any(row[1]=='chatlog' for row in db.execute('PRAGMA database_list'))


def primary_path(db):
    name=next((r[2] for r in db.execute('PRAGMA database_list') if r[1]=='main'),None)
    if not name:
        raise RuntimeErrorBase('chat_record_primary_file_required')
    return Path(name)


def companion(primary):
    from persona_runtime.characters.character_embedding import safe_path
    primary=Path(primary).absolute()
    path=safe_path(primary.parent,primary.with_name(FILE if primary.name in ('runtime.sqlite3','database.sqlite3') else primary.stem+'.'+FILE))
    if primary.is_file() and path.is_file() and path.samefile(primary):
        raise RuntimeErrorBase('chat_record_pair_mismatch')
    return path


def attach(db, *, create=False, writable=False):
    if attached(db):
        return
    path=companion(primary_path(db))
    if not create and not path.is_file():
        raise RuntimeErrorBase('chat_record_database_missing')
    if create:
        target=str(path)
    else:
        target=path.as_uri()+('?mode=rw' if writable else '?mode=ro')
    db.execute('ATTACH DATABASE ? AS chatlog',(target,))


def check(db):
    try:
        pair=db.execute('SELECT p.archive_id,a.archive_id FROM main.chat_archive_link p,chatlog.meta a WHERE p.slot=1 AND a.slot=1').fetchall()
        version=db.execute('PRAGMA chatlog.user_version').fetchone()[0]
        app=db.execute('PRAGMA chatlog.application_id').fetchone()[0]
    except sqlite3.DatabaseError as exc:
        raise RuntimeErrorBase('chat_record_database_invalid') from exc
    if len(pair)!=1 or pair[0][0]!=pair[0][1] or version!=VERSION or app!=APPLICATION_ID:
        raise RuntimeErrorBase('chat_record_pair_mismatch')
    read_views(db)


def read_views(db):
    """Model-facing event columns are projected exclusively from stored whole bodies."""
    if db.execute("SELECT 1 FROM temp.sqlite_master WHERE name='chat_history_outputs'").fetchone():
        return
    required={'conversation_events','conversation_changes','conversation_memories','conversation_sources','messages','sessions','message_clocks','participants','line_labels','reference_ids','boundaries',
              'withdrawals','grants','recall_bindings','recall_calls','recall_sources','recall_results',
              'memory_citations','message_links','original_coordinates','derived_items','derived_original_immutable','unresolved_originals'}
    if not required<={r[0] for r in db.execute("SELECT name FROM chatlog.sqlite_schema")}:
        raise RuntimeErrorBase('chat_record_database_invalid')
    external = db.execute("SELECT 1 FROM chatlog.sqlite_schema WHERE name='external_nodes'").fetchone()
    imported = """(m.channel<>'deepseek' OR (m.phase='external' AND m.turn_id IS NULL
        AND m.publication_id IS NULL AND EXISTS (
            SELECT 1 FROM chatlog.external_nodes n JOIN chatlog.external_windows w ON w.id=n.window_id
            WHERE n.event_id=m.event_id AND w.id=m.session_id AND w.enabled=1 AND n.state='current')))"""
    if not external:
        imported = "m.channel<>'deepseek'"
    db.execute("""CREATE TEMP VIEW IF NOT EXISTS chat_history_events AS
        SELECT m.event_seq AS seq,m.event_id AS id,m.session_id,m.persona_id,m.user_id,m.role,m.body AS text,
               m.event_created AS created_at,m.seq AS archive_seq,m.turn_id,m.turn_created,m.member_order,
               m.recorded_at,m.origin_json,m.publication_id,m.platform_id,m.platform_time,m.channel,m.bot,m.peer,m.digest
        FROM chatlog.messages m WHERE m.retired=0 AND """+imported+"""
        AND NOT EXISTS(SELECT 1 FROM chatlog.grants g WHERE g.session_id=m.session_id AND g.enabled=0)
        AND NOT EXISTS(SELECT 1 FROM main.source_exclusions x WHERE x.event_id=m.event_id
              OR x.event_id IN (SELECT s.event_id FROM chatlog.messages s WHERE s.turn_id=m.turn_id))
        AND NOT EXISTS(SELECT 1 FROM chatlog.withdrawals w WHERE w.event_id=m.event_id OR
              w.event_id IN (SELECT s.event_id FROM chatlog.messages s WHERE s.turn_id=m.turn_id AND s.role='user'))
        AND NOT EXISTS(SELECT 1 FROM main.knowledge_control k WHERE k.key='qq.native.recalled.'||m.turn_id)
        AND NOT EXISTS(SELECT 1 FROM chatlog.messages before WHERE before.turn_id=m.turn_id AND before.role='user' AND before.retired=1)""")
    db.execute("""CREATE TEMP VIEW IF NOT EXISTS chat_history_outputs AS SELECT turn_id,'main' AS phase,id AS event_id,
        publication_id,text AS body,recorded_at AS at FROM chat_history_events WHERE role='persona' AND channel<>'deepseek'""")
    from persona_runtime.memory.chat_record_memory import read_views as memory_views
    memory_views(db)


def write_mode(db):
    for name in ('main','chatlog'):
        mode=db.execute('PRAGMA '+name+'.journal_mode').fetchone()[0]
        sync=db.execute('PRAGMA '+name+'.synchronous').fetchone()[0]
        if mode not in ('delete','truncate','persist') or sync<2:
            raise RuntimeErrorBase('chat_record_atomic_journal_required')


def install(db, *, previous=0):
    """Called inside the single attached transaction; an existing archive is never claimed."""
    from persona_runtime.persistence.storage import execute_schema
    from persona_runtime.persistence import chat_record_ingest
    if previous:
        raise RuntimeErrorBase('pcar_legacy_database_incompatible')
    if not attached(db) or db.execute("SELECT 1 FROM chatlog.sqlite_master LIMIT 1").fetchone():
        raise RuntimeErrorBase('chat_record_target_not_empty')
    write_mode(db)
    execute_schema(db,TABLES)
    db.execute('PRAGMA chatlog.application_id='+str(APPLICATION_ID))
    db.execute('PRAGMA chatlog.user_version='+str(VERSION))
    execute_schema(db,PRIMARY)
    pair=str(uuid4());now=timestamp()
    db.execute('INSERT INTO main.chat_archive_link VALUES(1,?,?,?)',(pair,now,previous))
    db.execute('INSERT INTO chatlog.meta VALUES(1,?,?)',(pair,now))
    chat_record_ingest.install(db)
    from persona_runtime.persistence.chat_record_metadata import install as install_metadata
    install_metadata(db)
    from persona_runtime.persistence.chat_record_links import install as install_links
    install_links(db)
    from persona_runtime.persistence.chat_record_metadata import install_clocks
    install_clocks(db)
    from persona_runtime.memory.chat_record_memory import install as install_memory
    install_memory(db)
    chat_record_ingest.install_source_controls(db)
    from persona_runtime.persistence.schema.unified_schema import install as install_unified
    install_unified(db)
    return pair


def ready(db):
    if not active(db):
        raise RuntimeErrorBase('chat_record_upgrade_required')
    if not attached(db):
        attach(db)
    check(db)
    if db.execute('SELECT 1 FROM main.chat_archive_work LIMIT 1').fetchone():
        from persona_runtime.persistence.chat_record_ingest import flush
        if not db.in_transaction:
            raise RuntimeErrorBase('chat_record_recovery_required')
        flush(db)


def origins(db,ids):
    ready(db)
    if not ids:
        return {}
    return {r[0]:json.loads(r[1]) for r in db.execute(
        'SELECT id,origin_json FROM temp.chat_history_events WHERE id IN (SELECT value FROM json_each(?))',
        (encoded(list(ids)),))}


def originals(db,ids):
    ready(db)
    return {r['id']:dict(r) for r in db.execute('SELECT id,role,text,origin_json,digest FROM temp.chat_history_events '
            'WHERE id IN (SELECT value FROM json_each(?))',(encoded(list(ids)),))}


def labels(db,ids):
    ready(db)
    result={}
    for row in db.execute("""SELECT l.event_id,l.label,l.label_start,l.label_end,l.line_end FROM chatlog.line_labels l
        JOIN temp.chat_history_events m ON m.id=l.event_id WHERE l.event_id IN (SELECT value FROM json_each(?))
        ORDER BY l.event_id,l.label_start""",(encoded(list(ids)),)):
        record=dict(row);eid=record.pop('event_id')
        result.setdefault(eid,[]).append(record)
    return result


def turn_inputs(db,turn):
    ready(db)
    if (turn.get('source_key') or '').startswith('imported.'):
        bounds=json.loads(turn['origin_json'])
        where='session_id=? AND persona_id=? AND seq BETWEEN ? AND ?'
        args=(turn['session_id'],turn['persona_id'],bounds['first_seq'],bounds['last_seq'])
    else:
        where='turn_id=? AND session_id=? AND persona_id=?'
        args=(turn['id'],turn['session_id'],turn['persona_id'])
    return [dict(r) for r in db.execute('SELECT id,role,text,created_at FROM temp.chat_history_events '
        "WHERE role='user' AND "+where+' ORDER BY coalesce(member_order,seq),archive_seq',args)]


def target_event(db,key,sid,target):
    """Resolve delivery identifiers to one stored original. No part content is selected."""
    ready(db)
    kind=target.get('kind')
    if kind=='event':
        return target['id']
    if kind not in ('platform_message','part'):
        raise RuntimeErrorBase('reference_unavailable')
    args=(sid,key['persona_id'],key['channel'],key['bot'],key['peer'])
    where='m.session_id=? AND m.persona_id=? AND m.channel=? AND m.bot=? AND m.peer=?'
    namespace='platform' if kind=='platform_message' else 'local'
    ident=target['message_id'] if kind=='platform_message' else target['id']
    found={r[0] for r in db.execute('SELECT m.id FROM temp.chat_history_events m JOIN chatlog.reference_ids ref '
        'ON ref.event_id=m.id AND ref.session_id=m.session_id WHERE '+where+' AND ref.namespace=? AND ref.identifier=?',
        (*args,namespace,ident))}
    if len(found)!=1:
        raise RuntimeErrorBase('reference_ambiguous' if found else 'reference_unavailable')
    return found.pop()


def integrity(db):
    ready(db)
    if (db.execute('PRAGMA chatlog.integrity_check').fetchone()[0]!='ok'
            or db.execute('PRAGMA chatlog.foreign_key_check').fetchone()):
        raise RuntimeErrorBase('chat_record_integrity_failed')
    from persona_runtime.dialogue.message_origin import valid
    for row in db.execute("""SELECT m.body,m.digest,m.origin_json,m.role,p.sender,p.role,s.persona_id,s.user_id,s.channel,s.bot,s.peer,
                             m.persona_id,m.user_id,m.channel,m.bot,m.peer FROM chatlog.messages m
        LEFT JOIN chatlog.participants p ON p.sender=json_extract(m.origin_json,'$.sender')
        JOIN chatlog.sessions s ON s.session_id=m.session_id WHERE m.retired=0"""):
        if fingerprint(row[0])!=row[1]:
            raise RuntimeErrorBase('chat_record_digest_mismatch')
        if not valid(json.loads(row[2]),row[3]) or not row[4] or row[5]!=row[3] or tuple(row[6:11])!=tuple(row[11:16]):
            raise RuntimeErrorBase('chat_record_origin_mismatch')
    if db.execute("""SELECT 1 FROM chatlog.line_labels l JOIN chatlog.messages m ON m.event_id=l.event_id
        WHERE m.retired OR l.label_start<0 OR l.label_end<=l.label_start OR l.line_end>length(m.body)
          OR substr(m.body,l.label_start+1,l.label_end-l.label_start)<>l.label LIMIT 1""").fetchone():
        raise RuntimeErrorBase('chat_record_label_mismatch')
    from persona_runtime.memory.chat_record_memory import integrity as check_memory
    check_memory(db)
    if db.execute("""SELECT 1 FROM chatlog.messages m LEFT JOIN chatlog.message_clocks c USING(event_id)
        WHERE m.retired=0 AND (c.event_id IS NULL OR c.source<>json_extract(m.origin_json,'$.time_source')
        OR json_extract(m.origin_json,'$.timestamp') IS NULL) LIMIT 1""").fetchone():
        raise RuntimeErrorBase('chat_record_clock_invalid')
    return {'schema':VERSION,'messages':db.execute('SELECT count(*) FROM chatlog.messages WHERE retired=0').fetchone()[0],
            'sessions':db.execute('SELECT count(*) FROM chatlog.sessions').fetchone()[0],
            'unresolved':db.execute('SELECT count(*) FROM chatlog.intake_issues').fetchone()[0]}
