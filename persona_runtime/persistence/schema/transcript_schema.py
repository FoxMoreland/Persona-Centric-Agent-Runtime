"""Transactional source locators for the local transcript. Text stays at its source."""
from persona_runtime.persistence.storage import execute_schema

# The memory index contains event locators only. Delivery keeps its own receipt journal.
SOURCES = {'event': ('events','id','created_at')}

SCHEMA = """
CREATE TABLE transcript_entries (
    seq INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, source_id TEXT NOT NULL,
    UNIQUE(kind,source_id)
);
CREATE TABLE transcript_boundaries (
    persona_id TEXT NOT NULL REFERENCES personas(id) ON DELETE CASCADE,
    user_id TEXT NOT NULL REFERENCES users(id), channel TEXT NOT NULL,
    bot TEXT NOT NULL, peer TEXT NOT NULL, generation INTEGER NOT NULL, cutoff INTEGER NOT NULL,
    cleared_at TEXT NOT NULL, PRIMARY KEY(persona_id,user_id,channel,bot,peer,generation)
);
CREATE TABLE transcript_grants (
    session_id TEXT PRIMARY KEY REFERENCES sessions(id) ON DELETE CASCADE,
    enabled INTEGER NOT NULL CHECK(enabled IN (0,1)), changed_at TEXT NOT NULL
);
CREATE TABLE transcript_withdrawals (
    event_id TEXT PRIMARY KEY REFERENCES events(id) ON DELETE CASCADE, withdrawn_at TEXT NOT NULL
);
CREATE INDEX transcript_turn_input ON turns(user_event_id);
CREATE INDEX transcript_turn_reply ON turns(reply_event_id);
CREATE TRIGGER transcript_privacy_revoked AFTER INSERT ON session_privacy_events
WHEN NEW.enabled=0 BEGIN
  INSERT INTO transcript_grants VALUES(NEW.session_id,0,NEW.created_at) ON CONFLICT(session_id)
  DO UPDATE SET enabled=0,changed_at=excluded.changed_at;
END;
"""

INPUT_SOURCES = """
CREATE VIEW transcript_sources AS
SELECT 'event' kind,e.id source_id,e.session_id,e.persona_id,e.user_id,e.id event_id,e.seq event_seq,
       coalesce(t.id,b.id) turn_id,e.role,e.text,coalesce(ir.received_at,r.received_at,e.created_at) recorded_at,
       r.platform_message_id platform_id,r.platform_time,'input' phase,
       CASE WHEN e.id GLOB 'imported.*' AND l.channel='desktop' THEN 'imported'
         WHEN ((r.id IS NULL AND ((l.channel='desktop' AND t.id IS NOT NULL) OR
          (t.channel='qq' AND json_extract(t.origin_json,'$.bot')=l.bot AND json_extract(t.origin_json,'$.sender')=l.peer))) OR
          (r.channel=l.channel AND r.bot=l.bot AND r.peer=l.peer AND r.persona_id=e.persona_id AND r.user_id=e.user_id))
         THEN 'received' ELSE 'generated_only' END state,0 ordinal
FROM events e JOIN session_lifecycle l ON l.session_id=e.session_id
LEFT JOIN raw_events r ON r.event_id=e.id
LEFT JOIN ingress_receipts ir ON ir.raw_event_id=r.id AND ir.event_id=e.id AND ir.session_id=l.session_id
LEFT JOIN input_batch_members m ON m.event_id=e.id
LEFT JOIN turns b ON b.input_batch_id=m.batch_id
LEFT JOIN turns t ON t.user_event_id=e.id
WHERE e.role='user';
"""

DELIVERY_AUDIT = """
CREATE VIEW IF NOT EXISTS delivery_speech_audit AS
SELECT t.persona_id,t.session_id,t.channel,t.origin_json,u.turn_id,u.phase,u.source_kind,u.source_id,
       a.id writer_attempt_id,a.state writer_state,a.body writer_body,a.body_sha256,
       p.id publication_id,p.canonical_event_id,p.body published_body,p.state publication_state,
       i.id fragment_id,i.ordinal,i.state delivery_state,i.text fragment_text,v.receipt_id,v.presented_at,
       json_extract(k.value,'$') platform_message_id
FROM expression_speech_units u JOIN turns t ON t.id=u.turn_id
LEFT JOIN private_reply_attempts a ON a.id=u.source_id AND a.turn_id=t.id AND a.phase=u.phase
LEFT JOIN expression_speech_publications p ON p.utterance_id=u.id
LEFT JOIN expression_speech_items i ON i.publication_id=p.id AND i.revision=p.revision
LEFT JOIN expression_speech_visible v ON v.fragment_id=i.id AND v.publication_id=p.id
LEFT JOIN knowledge_control k ON k.key='qq.platform.speech.'||v.receipt_id;
"""

UNRESOLVED = """
CREATE VIEW transcript_unresolved AS
SELECT x.kind,x.source_id,CASE WHEN count(s.source_id)=0 THEN 'missing_session_or_source'
    WHEN count(s.source_id)>1 THEN 'ambiguous_source' WHEN max(l.state)='legacy_unmanaged' THEN 'unmanaged_session'
    ELSE 'unbound_input' END reason
FROM transcript_entries x LEFT JOIN transcript_sources s USING(kind,source_id)
LEFT JOIN session_lifecycle l ON l.session_id=s.session_id
WHERE EXISTS(SELECT 1 FROM events e WHERE e.id=x.source_id AND e.role='user')
GROUP BY x.seq HAVING count(s.source_id)<>1 OR max(l.state)='legacy_unmanaged'
    OR max(s.role='user' AND s.state='generated_only');
"""


def seed_query():
    sources = []
    for kind,(table,key,clock) in SOURCES.items():
        stamp = 'COALESCE(sent_at,created_at)' if kind=='part' else clock
        sources.append(f"SELECT '{kind}' kind,{key} source_id,{stamp} recorded_at,rowid source_order FROM {table}")
    return ("SELECT kind,source_id FROM ("+" UNION ALL ".join(sources)
            +") ORDER BY recorded_at,kind,source_order")


def install(db, *, backfill=True):
    execute_schema(db, SCHEMA)
    db.execute(INPUT_SOURCES)
    db.execute(DELIVERY_AUDIT)
    db.execute(UNRESOLVED)
    from persona_runtime.dialogue.replies.output_history import install_view
    install_view(db)
    db.execute("""INSERT INTO transcript_grants SELECT session_id,0,created_at FROM session_privacy_events e
        WHERE enabled=0 AND NOT EXISTS(SELECT 1 FROM session_privacy_events n WHERE
        n.session_id=e.session_id AND n.revision>e.revision)""")
    for kind, (table, key, _) in SOURCES.items():
        db.execute(f"""CREATE TRIGGER transcript_{kind}_insert AFTER INSERT ON {table}
            BEGIN INSERT INTO transcript_entries(kind,source_id) VALUES('{kind}',NEW.{key}); END""")
        db.execute(f"""CREATE TRIGGER transcript_{kind}_delete AFTER DELETE ON {table}
            BEGIN DELETE FROM transcript_entries WHERE kind='{kind}' AND source_id=OLD.{key}; END""")
    if backfill:
        db.execute("INSERT INTO transcript_entries(kind,source_id) "+seed_query())


def upgrade_message_index(db):
    """Retire obsolete memory locators. Original delivery records stay in their own tables."""
    from persona_runtime.persistence.chat_record_store import active
    if active(db):
        raise RuntimeError('legacy_transcript_frozen')
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='transcript_speech_audit'").fetchone():
        for kind in ('speech','expression','part'):
            for op in ('insert','delete'):
                db.execute(f'DROP TRIGGER IF EXISTS transcript_{kind}_{op}')
        db.execute('DROP TRIGGER IF EXISTS transcript_part_sent')
        db.execute('DROP VIEW transcript_speech_audit')
        db.execute('DROP VIEW transcript_unresolved')
        db.execute('DROP VIEW transcript_sources')
        db.execute(INPUT_SOURCES)
        db.execute(DELIVERY_AUDIT)
        db.execute(UNRESOLVED)
        db.execute("DELETE FROM transcript_entries WHERE kind!='event'")
    from persona_runtime.dialogue.replies.output_history import install_view
    install_view(db)


def check(db):
    required = {'transcript_entries','transcript_grants','transcript_withdrawals','transcript_boundaries','transcript_sources','transcript_unresolved',
                'transcript_privacy_revoked'}
    required.update(f'transcript_{kind}_{op}' for kind in SOURCES for op in ('insert','delete'))
    present = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE name GLOB 'transcript_*'")}
    if not required <= present:
        from persona_runtime.foundation.models import RuntimeErrorBase
        raise RuntimeErrorBase('transcript_schema_incomplete')
