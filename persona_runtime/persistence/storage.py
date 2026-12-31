"""SQLite storage, schema checks and atomic transactions."""

from contextlib import contextmanager
import sqlite3

from persona_runtime.foundation.models import LOCAL_USER_ID, RuntimeErrorBase, timestamp
from persona_runtime.foundation.paths import RuntimePaths
from persona_runtime.persistence.schema.v05_memory import SCHEMA5, TABLES5
from persona_runtime.persistence.schema.v06_profiles import SCHEMA6, TABLES6

from persona_runtime.persistence.schema.v07_characters import SCHEMA7, TABLES7
from persona_runtime.persistence.schema.v08_ingress import SCHEMA8, TABLES8
from persona_runtime.persistence.schema.v09_reply_batches import SCHEMA9, TABLES9
from persona_runtime.persistence.schema.v10_delivery import SCHEMA10, TABLES10, refresh_development_scope_trigger

from persona_runtime.persistence.schema.v11_references import SCHEMA11, TABLES11
from persona_runtime.persistence.schema.v12_context import SCHEMA12, TABLES12
from persona_runtime.persistence.schema.v13_sessions import SCHEMA13, TABLES13
from persona_runtime.persistence.schema.schema_disposition import TABLES19
from persona_runtime.persistence.schema.schema_observation import TABLES20

SCHEMA_VERSION = 42
M1_TABLES = ("users", "personas", "relationships", "sessions", "events", "memories", "settings")
M2_TABLES = M1_TABLES + ("channel_sessions", "turns", "attempts", "deliveries")
M3_TABLES = M2_TABLES + ("request_activity", "service_notices")
M4_TABLES = M3_TABLES + TABLES5
M5_TABLES = M4_TABLES + TABLES6
M6_TABLES = M5_TABLES + TABLES7
TABLES = M6_TABLES + TABLES8 + TABLES9 + TABLES10 + TABLES11 + TABLES12 + TABLES13

SCHEMA = """
CREATE TABLE users (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE personas (
    id TEXT PRIMARY KEY, name TEXT NOT NULL,
    format_version INTEGER NOT NULL CHECK(format_version = 1),
    spec_json TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE settings (
    key TEXT PRIMARY KEY CHECK(key = 'current_persona'),
    value TEXT NOT NULL REFERENCES personas(id)
);
CREATE TABLE relationships (
    persona_id TEXT NOT NULL REFERENCES personas(id),
    user_id TEXT NOT NULL REFERENCES users(id),
    description TEXT NOT NULL, updated_at TEXT NOT NULL,
    PRIMARY KEY(persona_id, user_id)
);
CREATE TABLE sessions (
    id TEXT PRIMARY KEY, persona_id TEXT NOT NULL REFERENCES personas(id),
    user_id TEXT NOT NULL REFERENCES users(id),
    scope TEXT NOT NULL CHECK(scope = 'private'), created_at TEXT NOT NULL,
    UNIQUE(id, persona_id, user_id)
);
CREATE TABLE events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    id TEXT NOT NULL UNIQUE, session_id TEXT NOT NULL,
    persona_id TEXT NOT NULL, user_id TEXT NOT NULL,
    role TEXT NOT NULL CHECK(role IN ('user', 'persona', 'note')),
    text TEXT NOT NULL, created_at TEXT NOT NULL,
    UNIQUE(id, persona_id, user_id),
    FOREIGN KEY(session_id, persona_id, user_id) REFERENCES sessions(id, persona_id, user_id)
);
CREATE TABLE memories (
    id TEXT PRIMARY KEY, persona_id TEXT NOT NULL REFERENCES personas(id),
    user_id TEXT NOT NULL REFERENCES users(id),
    category TEXT NOT NULL CHECK(category IN
        ('user_fact', 'preference', 'shared_experience', 'relationship', 'world_knowledge')),
    text TEXT NOT NULL, source_event_id TEXT NOT NULL, root_id TEXT NOT NULL,
    previous_id TEXT UNIQUE, revision INTEGER NOT NULL CHECK(revision >= 1),
    status TEXT NOT NULL CHECK(status IN ('active', 'superseded', 'retracted')),
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
    UNIQUE(id, persona_id, user_id), UNIQUE(root_id, revision),
    FOREIGN KEY(source_event_id, persona_id, user_id) REFERENCES events(id, persona_id, user_id),
    FOREIGN KEY(previous_id, persona_id, user_id) REFERENCES memories(id, persona_id, user_id),
    FOREIGN KEY(root_id, persona_id, user_id) REFERENCES memories(id, persona_id, user_id)
);
CREATE UNIQUE INDEX one_active_memory ON memories(root_id) WHERE status = 'active';
CREATE INDEX events_session_order ON events(session_id, seq);
CREATE INDEX memories_scope ON memories(persona_id, user_id, status, updated_at);
"""

SCHEMA2 = """
CREATE TABLE channel_sessions (
    persona_id TEXT NOT NULL REFERENCES personas(id),
    channel TEXT NOT NULL CHECK(channel IN ('desktop','qq')),
    user_id TEXT NOT NULL REFERENCES users(id), session_id TEXT NOT NULL,
    PRIMARY KEY(persona_id, channel),
    FOREIGN KEY(session_id, persona_id, user_id) REFERENCES sessions(id, persona_id, user_id)
);
CREATE TABLE turns (
    id TEXT PRIMARY KEY, source_key TEXT NOT NULL UNIQUE,
    persona_id TEXT REFERENCES personas(id), session_id TEXT REFERENCES sessions(id),
    channel TEXT NOT NULL CHECK(channel IN ('desktop','qq','test')),
    user_event_id TEXT REFERENCES events(id), reply_event_id TEXT REFERENCES events(id),
    status TEXT NOT NULL CHECK(status IN ('queued','running','completed','failed','interrupted')),
    error_code TEXT, model_snapshot TEXT NOT NULL, usage_json TEXT,
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE attempts (
    id TEXT PRIMARY KEY, turn_id TEXT NOT NULL REFERENCES turns(id),
    started_epoch REAL NOT NULL, status TEXT NOT NULL,
    error_code TEXT, usage_json TEXT, model_snapshot TEXT NOT NULL
);
CREATE TABLE deliveries (
    turn_id TEXT PRIMARY KEY REFERENCES turns(id),
    state TEXT NOT NULL CHECK(state IN ('pending','sending','sent','uncertain','failed')),
    updated_at TEXT NOT NULL
);
CREATE INDEX turns_session ON turns(session_id, created_at);
CREATE INDEX attempts_quota ON attempts(started_epoch);
"""

SCHEMA3 = "ALTER TABLE turns ADD COLUMN origin_json TEXT NOT NULL DEFAULT '{}';\n"

SCHEMA4 = """
ALTER TABLE turns ADD COLUMN cancelled_at TEXT;
CREATE TABLE request_activity (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    turn_id TEXT NOT NULL REFERENCES turns(id),
    attempt_id TEXT REFERENCES attempts(id),
    event TEXT NOT NULL,
    at_epoch REAL NOT NULL
);
CREATE INDEX activity_turn ON request_activity(turn_id,seq);
CREATE TABLE service_notices (
    turn_id TEXT NOT NULL REFERENCES turns(id),
    kind TEXT NOT NULL CHECK(kind IN ('waiting','failure')),
    claimed_at TEXT NOT NULL,
    PRIMARY KEY(turn_id,kind)
);
"""


def execute_schema(conn, schema):
    statement = ""
    for line in schema.splitlines(keepends=True):
        statement += line
        if sqlite3.complete_statement(statement):
            conn.execute(statement)
            statement = ""


class Store:
    def __init__(self, paths: RuntimePaths, timeout: float = 5.0):
        self.paths = paths
        self.path = paths.directories()["database"] / "runtime.sqlite3"
        self.timeout = timeout

    def _connect(self, *, create: bool = False) -> sqlite3.Connection:
        if create:
            conn = sqlite3.connect(self.path.as_uri()+'?mode=rwc',uri=True,timeout=self.timeout,isolation_level=None)
        else:
            if not self.path.is_file():
                raise RuntimeErrorBase("Database is not initialized; run db init")
            conn = sqlite3.connect(self.path.as_uri() + "?mode=rw", uri=True,
                                   timeout=self.timeout, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA temp_store = MEMORY")
        from persona_runtime.persistence import chat_record_store as archive
        try:
            if archive.active(conn):
                archive.attach(conn,writable=True)
                archive.check(conn)
            elif not create:
                raise RuntimeErrorBase('pcar_legacy_database_incompatible')
        except BaseException:
            conn.close()
            raise
        return conn

    @staticmethod
    def _check(conn: sqlite3.Connection, *, expected=SCHEMA_VERSION) -> None:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version != expected:
            raise RuntimeErrorBase(f"Incompatible database schema version {version}; expected {expected}")
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if expected == 40:
            from persona_runtime.persistence.schema.transcript_schema import check as check_transcript
            check_transcript(conn)
        if expected >= 42 and not {'conversations','conversation_endpoints','conversation_segments',
                                   'conversation_settings','conversation_receipts'} <= tables:
            raise RuntimeErrorBase('conversation_schema_incomplete')
        if expected >= 41 and not {'chat_archive_link','chat_archive_work'}<=tables:
            raise RuntimeErrorBase('chat_record_schema_incomplete')
        if expected >= 39 and not {'answer_knowledge_jobs','answer_knowledge_revisions',
                'answer_knowledge_witnesses','answer_knowledge_control'}.issubset(tables):
            raise RuntimeErrorBase('answer_knowledge_schema_incomplete')
        if expected >= 38 and not {'web_filing_settings','web_observations','web_filing_passages','web_filing_jobs','web_filing_links','web_filing_uses','web_filing_families','web_filing_revisions','web_search_activity'}.issubset(tables):
            raise RuntimeErrorBase('web_filing_schema_incomplete')
        if expected >= 36:
            from persona_runtime.persistence.schema.schema_local_knowledge import STUDY_TABLES
            if not set(STUDY_TABLES).issubset(tables):
                raise RuntimeErrorBase('knowledge_study_schema_incomplete')
        if expected >= 35:
            from persona_runtime.persistence.schema.schema_local_knowledge import TABLES as local_tables, INDEX
            if not set((*local_tables, INDEX)).issubset(tables):
                raise RuntimeErrorBase('local_knowledge_schema_incomplete')
        if expected >= 34:
            from persona_runtime.persistence.schema.schema_private_reply import TABLES as private_reply_tables
            if not set(private_reply_tables).issubset(tables):
                raise RuntimeErrorBase('private_reply_schema_incomplete')
        if expected >= 33:
            from persona_runtime.persistence.schema.schema_dialogue import check
            check(tables)
        if expected>=32:
            from persona_runtime.persistence.schema.schema_expression_utterance import TABLES as speech_tables
            tables32={r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if not set(speech_tables).issubset(tables32):raise RuntimeErrorBase('expression_speech_schema_incomplete')
        if expected>=31:
            from persona_runtime.persistence.schema.schema_expression_runtime import TABLES as expression_runtime_tables
            if not set(expression_runtime_tables).issubset(tables):raise RuntimeErrorBase('Expression runtime schema is incomplete')
        if expected>=30:
            from persona_runtime.persistence.schema.schema_expression_assets import TABLES as expression_asset_tables
            if not set(expression_asset_tables).issubset(tables):raise RuntimeErrorBase('Expression asset schema is incomplete')
        if expected>=29:
            from persona_runtime.persistence.schema.schema_recall_runtime import TABLES as runtime_recall_tables
            if not set(runtime_recall_tables).issubset(tables):raise RuntimeErrorBase('Recall runtime schema is incomplete')
        if expected>=28:
            from persona_runtime.persistence.schema.schema_recall_support import TABLES as recall_support_tables
            if not set(recall_support_tables).issubset(tables):raise RuntimeErrorBase('Recall support schema is incomplete')
        if expected>=27:
            from persona_runtime.persistence.schema.legacy_observations import TABLES as recall_tables
            if not set(recall_tables).issubset(tables):raise RuntimeErrorBase('Recall shadow schema is incomplete')
        if expected>=26:
            from persona_runtime.persistence.schema.public_sources import TABLES as public_knowledge_tables
            if not set(public_knowledge_tables).issubset(tables):raise RuntimeErrorBase('Public knowledge schema is incomplete')
        if expected>=25:
            from persona_runtime.persistence.schema.knowledge_packages import TABLES as knowledge_tables
            if not set(knowledge_tables).issubset(tables):raise RuntimeErrorBase('Knowledge schema is incomplete')
        if expected>=24:
            from persona_runtime.persistence.schema.desktop_lifecycle import TABLES as application_tables
            if not set(application_tables).issubset(tables):raise RuntimeErrorBase('Application runtime schema is incomplete')
        if expected>=23:
            from persona_runtime.persistence.schema.automatic_memory import TABLES as automatic_tables
            if not set(automatic_tables).issubset(tables):
                raise RuntimeErrorBase('Automatic memory schema is incomplete')
        if expected>=22:
            from persona_runtime.persistence.schema.organization_tasks import TABLES as managed_tables
            if not set(managed_tables).issubset(tables):
                raise RuntimeErrorBase('Managed task schema is incomplete')
        if not set(TABLES + (('character_selection_attempts','quota_reservations') if expected>=15 else ()) + (('persona_lifecycle','persona_operations') if expected>=16 else ()) + (('reply_display_messages',) if expected>=17 else ()) + (TABLES19 if expected>=19 else ()) + (TABLES20 if expected>=20 else ()) + (('organization_receipts',) if expected>=21 else ())).issubset(tables):
            raise RuntimeErrorBase("Database schema is incomplete; restore a verified backup")

    @contextmanager
    def connection(self, *, write: bool = False):
        conn = self._connect()
        try:
            from persona_runtime.persistence import chat_record_store as archive, chat_record_ingest as ingest
            if not write and conn.execute('SELECT 1 FROM chat_archive_work LIMIT 1').fetchone():
                archive.write_mode(conn)
                conn.execute('BEGIN IMMEDIATE')
                ingest.flush(conn)
                conn.commit()
            conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            self._check(conn)
            if write:
                archive.write_mode(conn)
                ingest.flush(conn)
            yield conn
            if write:
                ingest.flush(conn)
            conn.commit()
        except BaseException as error:
            conn.rollback()
            if isinstance(error,sqlite3.Error) and getattr(error,'sqlite_errorcode',0)&255 in (8,10,13):
                from persona_runtime.operations.maintenance import mark_write_fault
                mark_write_fault(self.paths,self.path.parent)
            raise
        finally:
            conn.close()

    def initialize(self) -> None:
        self.paths.initialize()
        conn = self._connect(create=True)
        try:
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            conn.execute("PRAGMA foreign_keys = OFF")
            conn.execute("PRAGMA legacy_alter_table = ON")
            if version==0:
                from persona_runtime.persistence.chat_record_store import attach
                attach(conn,create=True)
            conn.execute("BEGIN IMMEDIATE")
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if version == 0 and not tables:
                execute_schema(conn, SCHEMA)
                execute_schema(conn, SCHEMA2)
                execute_schema(conn, SCHEMA3)
                execute_schema(conn, SCHEMA4)
                execute_schema(conn, SCHEMA5)
                conn.execute("INSERT INTO users VALUES (?, ?, ?)",
                             (LOCAL_USER_ID, "本地用户", timestamp()))
            else:
                self._check(conn)
            if version < 6:
                execute_schema(conn, SCHEMA6)
                from persona_runtime.characters.profile import initialize_profiles
                initialize_profiles(conn)
            if version < 7:
                execute_schema(conn, SCHEMA7)
                from persona_runtime.characters.character import initialize_characters
                initialize_characters(conn)
            if version < 8:
                execute_schema(conn, SCHEMA8)
            if version < 9:
                execute_schema(conn, SCHEMA9)
            if version < 10:
                execute_schema(conn, SCHEMA10)
            if version < 11:
                execute_schema(conn, SCHEMA11)
            if version < 12:
                execute_schema(conn, SCHEMA12)
                from persona_runtime.dialogue.context_policy import initialize
                initialize(conn)
            if version < 13:
                execute_schema(conn, SCHEMA13)
                from persona_runtime.persistence.schema.v13_sessions import initialize as initialize_sessions
                initialize_sessions(conn)
            if version < 14:
                from persona_runtime.persistence.schema.v14_presentation import migrate
                migrate(conn)
            if version < 15 and SCHEMA_VERSION>=15:
                from persona_runtime.persistence.schema.v15_selector import migrate as migrate_selector
                migrate_selector(conn)
            if version < 16 and SCHEMA_VERSION>=16:
                from persona_runtime.characters.persona_management import SCHEMA as management_schema
                execute_schema(conn,management_schema)
            if version < 17 and SCHEMA_VERSION>=17:
                from persona_runtime.persistence.schema.schema_rolling_chat import SCHEMA as rolling_schema
                execute_schema(conn,rolling_schema)
            if version < 18 and SCHEMA_VERSION>=18:
                from persona_runtime.persistence.schema.schema_bubbles import migrate as migrate_bubbles
                migrate_bubbles(conn)
            if version < 19 and SCHEMA_VERSION>=19:
                from persona_runtime.persistence.schema.schema_disposition import migrate as migrate_disposition
                migrate_disposition(conn)
            if version < 20 and SCHEMA_VERSION>=20:
                from persona_runtime.persistence.schema.schema_observation import migrate as migrate_observation
                migrate_observation(conn)
            refresh_development_scope_trigger(conn)
            if version < 21 and SCHEMA_VERSION >= 21:
                from persona_runtime.memory.organization_output import migrate as migrate_organization_receipts
                migrate_organization_receipts(conn)
            if version < 22 and SCHEMA_VERSION >= 22:
                from persona_runtime.persistence.schema.organization_tasks import migrate as migrate_managed
                migrate_managed(conn)
            if version < 23 and SCHEMA_VERSION >= 23:
                from persona_runtime.persistence.schema.automatic_memory import migrate as migrate_automatic
                migrate_automatic(conn)
            if version < 24 and SCHEMA_VERSION >= 24:
                from persona_runtime.persistence.schema.desktop_lifecycle import migrate as migrate_application
                migrate_application(conn)
            if version < 25 and SCHEMA_VERSION >= 25:
                from persona_runtime.persistence.schema.knowledge_packages import migrate as migrate_knowledge
                migrate_knowledge(conn)
            if version < 26 and SCHEMA_VERSION >= 26:
                from persona_runtime.persistence.schema.public_sources import migrate as migrate_public_knowledge
                migrate_public_knowledge(conn)
            if version < 27 and SCHEMA_VERSION >= 27:
                from persona_runtime.persistence.schema.legacy_observations import migrate as migrate_recall_shadow
                migrate_recall_shadow(conn)
            if version < 28 and SCHEMA_VERSION >= 28:
                from persona_runtime.persistence.schema.schema_recall_support import migrate as migrate_recall_support
                migrate_recall_support(conn)
            if version < 29 and SCHEMA_VERSION >= 29:
                from persona_runtime.persistence.schema.schema_recall_runtime import migrate as migrate_recall_runtime
                migrate_recall_runtime(conn)
            if version < 30 and SCHEMA_VERSION >= 30:
                from persona_runtime.persistence.schema.schema_expression_assets import migrate as migrate_expression_assets
                migrate_expression_assets(conn)
            if version < 31 and SCHEMA_VERSION >= 31:
                from persona_runtime.persistence.schema.schema_expression_runtime import migrate as migrate_expression_runtime
                migrate_expression_runtime(conn)
            if version < 32 and SCHEMA_VERSION >= 32:
                from persona_runtime.persistence.schema.schema_expression_utterance import migrate as migrate_expression_speech
                migrate_expression_speech(conn)
            if version < 33 and SCHEMA_VERSION >= 33:
                from persona_runtime.persistence.schema.schema_dialogue import migrate as migrate_dialogue
                migrate_dialogue(conn)
            if version < 34 and SCHEMA_VERSION >= 34:
                from persona_runtime.persistence.schema.schema_private_reply import migrate as migrate_private_reply
                migrate_private_reply(conn)
            if SCHEMA_VERSION >= 34:
                from persona_runtime.persistence.schema.schema_private_reply import initialize_nodes
                initialize_nodes(conn)
            if version < 35 and SCHEMA_VERSION >= 35:
                from persona_runtime.persistence.schema.schema_local_knowledge import migrate as migrate_local_knowledge
                migrate_local_knowledge(conn)
            if version < 36 and SCHEMA_VERSION >= 36:
                from persona_runtime.persistence.schema.schema_local_knowledge import migrate_study
                migrate_study(conn)
            if SCHEMA_VERSION >= 36:
                conn.execute("CREATE INDEX IF NOT EXISTS local_knowledge_predecessor ON local_knowledge_facts(previous_id) WHERE previous_id IS NOT NULL")
                conn.execute("CREATE INDEX IF NOT EXISTS local_knowledge_document_facts ON local_knowledge_facts(document_id)")
            if SCHEMA_VERSION >= 33:
                conn.execute("""CREATE TABLE IF NOT EXISTS organization_foreground_execution (
                    id TEXT PRIMARY KEY CHECK(id='singleton'), task_id TEXT REFERENCES organization_tasks(id),
                    owner TEXT, generation INTEGER NOT NULL DEFAULT 0, lease_until REAL NOT NULL DEFAULT 0)""")
                conn.execute("INSERT OR IGNORE INTO organization_foreground_execution(id) VALUES ('singleton')")
                from persona_runtime.foundation.call_limits import initialize as initialize_call_limits
                initialize_call_limits(conn)
                conn.execute("CREATE TABLE IF NOT EXISTS memory_scan_positions(name TEXT PRIMARY KEY,position INTEGER NOT NULL)")
                conn.execute("""CREATE INDEX IF NOT EXISTS desktop_paused_backlog ON turns(persona_id,session_id)
                    WHERE channel='desktop' AND error_code IN ('desktop_network_wait','desktop_storage_wait') AND status IN ('queued','running') AND cancelled_at IS NULL""")
                conn.execute("""CREATE INDEX IF NOT EXISTS organization_network_backlog ON organization_tasks(id)
                    WHERE status='queued' AND error_code='organization_network_wait'""")
                conn.execute("CREATE INDEX IF NOT EXISTS memory_scan_session ON sessions(persona_id)")
                conn.execute("""CREATE INDEX IF NOT EXISTS memory_scan_native ON turns(session_id)
                    WHERE status='completed' AND source_key NOT GLOB 'imported.*'""")
                conn.execute("""CREATE INDEX IF NOT EXISTS memory_scan_imported ON turns(session_id)
                    WHERE status='completed' AND source_key GLOB 'imported.*'""")
                conn.execute("CREATE INDEX IF NOT EXISTS memory_scan_pending ON memory_coverage(persona_id,disposition,turn_id)")
                conn.execute("""CREATE INDEX IF NOT EXISTS desktop_native_turn_page ON turns(persona_id,session_id)
                             WHERE channel='desktop' AND source_key NOT GLOB 'imported.*'""")
                conn.execute("CREATE INDEX IF NOT EXISTS non_desktop_session ON turns(session_id) WHERE channel!='desktop'")
                conn.execute("""CREATE INDEX IF NOT EXISTS structured_turns_by_session ON turns(persona_id,session_id,channel)
                                WHERE reply_mode_snapshot='natural_structured'""")
                conn.execute("CREATE INDEX IF NOT EXISTS context_uses_turn ON context_uses(turn_id)")
                from persona_runtime.memory.portable_memory import protect_history_remaps
                protect_history_remaps(conn)
            if conn.execute("PRAGMA foreign_key_check").fetchone():
                raise RuntimeErrorBase("Migration foreign key verification failed")
            if version == 0:
                from persona_runtime.retrieval.knowledge_filing import SCHEMA as filing_schema
                execute_schema(conn, filing_schema)
                from persona_runtime.retrieval.answer_knowledge import SCHEMA as answer_schema
                execute_schema(conn, answer_schema)
                from persona_runtime.persistence.chat_record_store import install
                install(conn)
                conn.execute(f'PRAGMA user_version={SCHEMA_VERSION}')
                conn.execute('UPDATE web_filing_settings SET backfill_cursor=-1')
            self._check(conn)
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()

    def status(self) -> dict:
        from persona_runtime.persistence.schema.schema_recall_support import TABLES as recall_support_tables
        with self.connection() as conn:
            return {
                "database": str(self.path), "schema_version": SCHEMA_VERSION,
                "current_persona": self.current(conn, required=False),
                "counts": {t: conn.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in TABLES + (TABLES19 if SCHEMA_VERSION>=19 else ()) + (TABLES20 if SCHEMA_VERSION>=20 else ()) + (recall_support_tables if SCHEMA_VERSION>=28 else ()) + ('character_selection_attempts','quota_reservations','persona_lifecycle','persona_operations','reply_display_messages')},
            }

    @staticmethod
    def current(conn: sqlite3.Connection, *, required: bool = True) -> str | None:
        row = conn.execute("SELECT value FROM settings WHERE key='current_persona'").fetchone()
        if not row and required:
            raise RuntimeErrorBase("No persona selected; run persona use ID")
        return row[0] if row else None
