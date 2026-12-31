"""Versioned additions for the community host. Both databases commit in one transaction.

The 42/7 core layout and the paired archive IDs stay intact. An edition upgrade appends
its own version row, so opening a 2.0 profile never switches to an empty conversation.
"""

from persona_runtime.channels.local.local_relay import require
from persona_runtime.foundation.models import timestamp
from persona_runtime.persistence.storage import execute_schema

VERSION = 1
SCHEMA = """
CREATE TABLE companion_edition (
    slot INTEGER PRIMARY KEY CHECK(slot=1), version INTEGER NOT NULL, installed TEXT NOT NULL,
    recovery TEXT, owner_label TEXT NOT NULL DEFAULT ''
);
CREATE TABLE companion_worlds (
    binding TEXT PRIMARY KEY, conversation_id TEXT NOT NULL REFERENCES conversations,
    root TEXT NOT NULL, world TEXT NOT NULL, details TEXT NOT NULL,
    active INTEGER NOT NULL CHECK(active IN (0,1)), control INTEGER NOT NULL CHECK(control IN (0,1)),
    changed TEXT NOT NULL
);
CREATE UNIQUE INDEX companion_one_active_world ON companion_worlds(conversation_id) WHERE active=1;
CREATE TABLE chatlog.external_sources (
    id TEXT PRIMARY KEY, conversation_id TEXT NOT NULL, label TEXT NOT NULL, created TEXT NOT NULL,
    UNIQUE(conversation_id, label)
);
CREATE TABLE chatlog.external_windows (
    id TEXT PRIMARY KEY REFERENCES sessions(session_id), source_id TEXT NOT NULL REFERENCES external_sources,
    native_id TEXT NOT NULL, title TEXT NOT NULL, branch INTEGER NOT NULL,
    lineage TEXT NOT NULL, enabled INTEGER NOT NULL CHECK(enabled IN (0,1)),
    UNIQUE(source_id, native_id)
);
CREATE TABLE chatlog.external_batches (
    id TEXT PRIMARY KEY, source_id TEXT NOT NULL REFERENCES external_sources, created TEXT NOT NULL,
    selection TEXT NOT NULL, added INTEGER NOT NULL
);
CREATE TABLE chatlog.external_nodes (
    event_id TEXT PRIMARY KEY REFERENCES messages(event_id) ON DELETE CASCADE,
    window_id TEXT NOT NULL REFERENCES external_windows(id), batch_id TEXT NOT NULL REFERENCES external_batches,
    node_id INTEGER NOT NULL, parent INTEGER, depth INTEGER NOT NULL, raw_time TEXT,
    body_hash TEXT NOT NULL, state TEXT NOT NULL CHECK(state IN ('current','superseded','excluded'))
);
CREATE UNIQUE INDEX chatlog.external_current ON external_nodes(window_id,node_id) WHERE state='current';
CREATE INDEX chatlog.external_identity ON external_nodes(window_id,node_id,body_hash);
CREATE INDEX chatlog.external_batch ON external_nodes(batch_id);
CREATE TABLE chatlog.companion_order (
    seq INTEGER PRIMARY KEY REFERENCES conversation_events(seq) ON DELETE CASCADE,
    conversation_id TEXT NOT NULL, effective TEXT NOT NULL, tie TEXT NOT NULL
);
CREATE INDEX chatlog.companion_time ON companion_order(conversation_id,effective,tie,seq);
CREATE TRIGGER chatlog.companion_arrival AFTER INSERT ON conversation_events BEGIN
    INSERT INTO companion_order VALUES (NEW.seq,NEW.conversation_id,NEW.source_time,'');
END;
INSERT INTO chatlog.companion_order SELECT seq,conversation_id,source_time,'' FROM chatlog.conversation_events;
CREATE TABLE companion_card_sources (
    version_id TEXT NOT NULL REFERENCES profile_versions, event_id TEXT NOT NULL,
    PRIMARY KEY(version_id,event_id)
);
"""


def install(db, recovery=None):
    execute_schema(db, SCHEMA)
    db.execute(
        "INSERT INTO companion_edition(slot,version,installed,recovery) VALUES(1,?,?,?)",
        (VERSION, timestamp(), recovery),
    )
    validate(db)


def validate(db):
    row = db.execute("SELECT version FROM companion_edition WHERE slot=1").fetchone()
    require(row and row[0] == VERSION, "community_schema_incompatible")
    tables = {r[0] for r in db.execute("SELECT name FROM chatlog.sqlite_schema WHERE type='table'")}
    require(
        {"external_sources", "external_windows", "external_batches", "external_nodes", "companion_order"}
        <= tables,
        "community_archive_incomplete",
    )
