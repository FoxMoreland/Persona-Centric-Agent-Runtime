"""Schema 42/7. The transcript holds each original once. All projections address its event_id."""

from persona_runtime.persistence.storage import execute_schema

SCHEMA = """
CREATE TABLE conversations (
    conversation_id TEXT PRIMARY KEY, instance_id TEXT NOT NULL, owner_id TEXT NOT NULL,
    persona_id TEXT NOT NULL REFERENCES personas(id), archive_id TEXT NOT NULL, transport_id TEXT NOT NULL,
    created_at TEXT NOT NULL, UNIQUE(instance_id,owner_id,persona_id), UNIQUE(transport_id)
);
CREATE TABLE conversation_endpoints (
    endpoint_id TEXT PRIMARY KEY, conversation_id TEXT NOT NULL REFERENCES conversations,
    channel TEXT NOT NULL, recipient TEXT NOT NULL, subject TEXT NOT NULL,
    bound_at TEXT NOT NULL, enabled INTEGER NOT NULL CHECK(enabled IN (0,1)), revision INTEGER NOT NULL,
    UNIQUE(conversation_id,channel,recipient)
);
CREATE TABLE conversation_segments (
    segment_id TEXT PRIMARY KEY, conversation_id TEXT NOT NULL REFERENCES conversations,
    created_at TEXT NOT NULL, closed_at TEXT
);
CREATE UNIQUE INDEX current_segment ON conversation_segments(conversation_id) WHERE closed_at IS NULL;
CREATE TABLE conversation_receipts (
    publication_id TEXT PRIMARY KEY, endpoint_id TEXT NOT NULL REFERENCES conversation_endpoints,
    result TEXT NOT NULL CHECK(result IN ('presented','partial','unknown')),
    parts INTEGER NOT NULL, total INTEGER NOT NULL, platform_ids TEXT NOT NULL, settled_at TEXT NOT NULL,
    CHECK(parts>=0 AND total>=parts AND total>0)
);
CREATE TRIGGER uc_receipt_sealed BEFORE UPDATE ON conversation_receipts
    BEGIN SELECT RAISE(ABORT,'uc_receipt_sealed'); END;
CREATE TABLE conversation_settings (
    conversation_id TEXT PRIMARY KEY REFERENCES conversations, paused INTEGER NOT NULL DEFAULT 0,
    draft TEXT NOT NULL DEFAULT '', draft_revision INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE chatlog.conversation_events (
    event_id TEXT PRIMARY KEY REFERENCES messages(event_id) ON DELETE CASCADE,
    seq INTEGER NOT NULL UNIQUE REFERENCES messages(seq) ON DELETE CASCADE,
    conversation_id TEXT NOT NULL, segment_id TEXT NOT NULL, endpoint_id TEXT NOT NULL,
    channel TEXT NOT NULL, speaker TEXT NOT NULL, source_time TEXT NOT NULL, time_source TEXT NOT NULL,
    platform_id TEXT, quoted_id TEXT, kind TEXT NOT NULL CHECK(kind IN ('live','offline','correction')),
    UNIQUE(endpoint_id,platform_id)
);
CREATE INDEX chatlog.conversation_order ON conversation_events(conversation_id,seq);
CREATE INDEX chatlog.conversation_channel ON conversation_events(conversation_id,channel,seq);
CREATE INDEX chatlog.conversation_date ON conversation_events(conversation_id,source_time,seq);
CREATE INDEX chatlog.conversation_segment ON conversation_events(segment_id,seq);
CREATE INDEX chatlog.conversation_quotes ON conversation_events(quoted_id);
CREATE TRIGGER chatlog.uc_event_immutable BEFORE UPDATE ON conversation_events
    BEGIN SELECT RAISE(ABORT,'uc_event_immutable'); END;
CREATE TABLE chatlog.conversation_changes (
    revision INTEGER PRIMARY KEY AUTOINCREMENT, conversation_id TEXT NOT NULL,
    event_id TEXT, kind TEXT NOT NULL
);
CREATE INDEX chatlog.conversation_delta ON conversation_changes(conversation_id,revision);
CREATE INDEX chatlog.conversation_scope_changes ON conversation_changes(conversation_id,revision) WHERE kind='scope';
CREATE TRIGGER chatlog.uc_append AFTER INSERT ON conversation_events BEGIN
    INSERT INTO conversation_changes(conversation_id,event_id,kind) VALUES(NEW.conversation_id,NEW.event_id,'new');
END;
CREATE TRIGGER chatlog.uc_remove AFTER DELETE ON conversation_events BEGIN
    INSERT INTO conversation_changes(conversation_id,event_id,kind) VALUES(OLD.conversation_id,OLD.event_id,'remove');
END;
CREATE TRIGGER chatlog.uc_retire AFTER UPDATE OF retired ON messages WHEN NEW.retired=1 BEGIN
    INSERT INTO conversation_changes(conversation_id,event_id,kind)
    SELECT conversation_id,event_id,'remove' FROM conversation_events WHERE event_id=NEW.event_id;
END;
CREATE TRIGGER chatlog.uc_withdraw AFTER INSERT ON withdrawals BEGIN
    INSERT INTO conversation_changes(conversation_id,event_id,kind)
    SELECT conversation_id,event_id,'remove' FROM conversation_events WHERE event_id=NEW.event_id;
END;
CREATE TRIGGER chatlog.uc_grant AFTER INSERT ON grants BEGIN
    INSERT INTO conversation_changes(conversation_id,event_id,kind)
    SELECT DISTINCT e.conversation_id,NULL,'scope' FROM conversation_events e JOIN messages m USING(event_id)
    WHERE m.session_id=NEW.session_id;
END;
CREATE TRIGGER chatlog.uc_grant_update AFTER UPDATE OF enabled ON grants WHEN NEW.enabled!=OLD.enabled BEGIN
    INSERT INTO conversation_changes(conversation_id,event_id,kind)
    SELECT DISTINCT e.conversation_id,NULL,'scope' FROM conversation_events e JOIN messages m USING(event_id)
    WHERE m.session_id=NEW.session_id;
END;
CREATE TABLE chatlog.conversation_memories (
    id TEXT PRIMARY KEY, conversation_id TEXT NOT NULL, kind TEXT NOT NULL,
    body TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE chatlog.conversation_sources (
    memory_id TEXT NOT NULL REFERENCES conversation_memories ON DELETE CASCADE,
    event_id TEXT NOT NULL, digest TEXT NOT NULL, PRIMARY KEY(memory_id,event_id)
);
CREATE INDEX chatlog.conversation_evidence ON conversation_sources(event_id);
"""


def install(db):
    from persona_runtime.persistence.chat_record_ingest import _trigger

    execute_schema(db, SCHEMA)
    _trigger(db, "uc_exclude", "INSERT", "source_exclusions", "uc_access", "NEW.event_id")
    _trigger(db, "uc_include", "DELETE", "source_exclusions", "uc_access", "OLD.event_id")
    db.execute("""CREATE TRIGGER chatlog.uc_grant_delete AFTER DELETE ON grants BEGIN
        INSERT INTO conversation_changes(conversation_id,event_id,kind)
        SELECT DISTINCT e.conversation_id,NULL,'scope' FROM conversation_events e JOIN messages m USING(event_id)
        WHERE m.session_id=OLD.session_id;
    END""")
