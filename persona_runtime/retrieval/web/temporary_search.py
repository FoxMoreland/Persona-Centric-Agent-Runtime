"""Runtime storage for expiring search payloads and reusable public observations."""
from contextlib import closing, contextmanager
from datetime import datetime
import json
import sqlite3
import time

from persona_runtime.persistence.archive import encoded, fingerprint
from persona_runtime.characters.character_embedding import private_directory, safe_path

TTL = 86400


def epoch(value):
    return datetime.fromisoformat(value).timestamp()


def path_for(home):
    root = safe_path(home,home / 'private' / 'temporary-search')
    if not root.is_dir():
        private_directory(home,root)
    return safe_path(home, root / 'search.sqlite3')


def prepare(home):
    path = path_for(home)
    with closing(sqlite3.connect(path, timeout=5)) as db, db:
        db.execute('PRAGMA auto_vacuum=INCREMENTAL')
        db.execute('BEGIN IMMEDIATE')
        db.execute("""CREATE TABLE IF NOT EXISTS payloads(
            ledger TEXT, operation TEXT, expires REAL NOT NULL, raw BLOB, result TEXT,
            PRIMARY KEY(ledger, operation))""")
        db.execute("""CREATE TABLE IF NOT EXISTS material(
            turn TEXT, source TEXT, expires REAL NOT NULL, data TEXT NOT NULL,
            PRIMARY KEY(turn,source))""")
        db.execute("""CREATE TABLE IF NOT EXISTS attachments(
            turn TEXT, kind TEXT, expires REAL NOT NULL, data TEXT NOT NULL,
            PRIMARY KEY(turn,kind))""")
        for table in ('payloads','material','attachments'):
            db.execute(f'CREATE INDEX IF NOT EXISTS expiry_{table} ON {table}(expires)')
        db.execute("""CREATE TABLE IF NOT EXISTS topics(
            turn TEXT PRIMARY KEY, persona TEXT NOT NULL, expires REAL NOT NULL, query TEXT NOT NULL)""")
        db.execute('CREATE INDEX IF NOT EXISTS topic_persona ON topics(persona,expires)')
        db.execute('CREATE TABLE IF NOT EXISTS topic_terms(term TEXT, turn TEXT, PRIMARY KEY(term,turn))')
        db.execute('CREATE INDEX IF NOT EXISTS topic_terms_turn ON topic_terms(turn)')
        db.execute('''CREATE TRIGGER IF NOT EXISTS temporary_topic_removed AFTER DELETE ON topics
                      BEGIN DELETE FROM topic_terms WHERE turn=old.turn; END''')
    return path


@contextmanager
def connect(home, *, create=False):
    path = prepare(home) if create else home / 'private' / 'temporary-search' / 'search.sqlite3'
    path = safe_path(home, path)
    with closing(sqlite3.connect(path.as_uri()+'?mode=rw', uri=True, timeout=5)) as db, db:
        db.execute('PRAGMA secure_delete=ON')
        yield db


def save_material(home, turn, persona, query, sources, brief):
    if not sources:
        return
    with connect(home, create=True) as db:
        expiry = [epoch(source['acquired_at'])+TTL for source in sources]
        db.executemany('INSERT OR IGNORE INTO material VALUES(?,?,?,?)',
                       [(turn,s['id'],at,encoded(s)) for s,at in zip(sources,expiry)])
        db.execute('INSERT OR IGNORE INTO topics VALUES(?,?,?,?)',(turn,persona,max(expiry),query))
        from persona_runtime.retrieval.lexical import terms
        db.executemany('INSERT OR IGNORE INTO topic_terms VALUES(?,?)',[(term,turn) for term in terms(query)])
        if brief:
            db.execute("INSERT OR IGNORE INTO attachments VALUES(?,'brief',?,?)",
                       (turn,min(expiry),encoded({'text':brief,'sources':fingerprint(sources)})))


def store_attachment(home, turn, kind, data):
    with connect(home,create=True) as db:
        db.execute('INSERT OR REPLACE INTO attachments VALUES(?,?,?,?)',
                   (turn,kind,time.time()+TTL,encoded(data)))


def home_from(db):
    from pathlib import Path
    return Path(db.execute("SELECT file FROM pragma_database_list WHERE name='main'").fetchone()[0]).parents[2]


def sources(home, turn, *, now=None):
    now=time.time() if now is None else now
    try:
        with connect(home) as db:
            return [json.loads(row[0]) for row in db.execute(
                'SELECT data FROM material WHERE turn=? AND expires>? ORDER BY rowid',(turn,now))]
    except sqlite3.OperationalError:
        if (home/'private/temporary-search/search.sqlite3').exists():
            raise
        return []


def attachment(home, turn, kind, *, now=None):
    now=time.time() if now is None else now
    try:
        with connect(home) as db:
            row=db.execute('SELECT data FROM attachments WHERE turn=? AND kind=? AND expires>?',
                           (turn,kind,now)).fetchone()
            return json.loads(row[0]) if row else None
    except sqlite3.OperationalError:
        if (home/'private/temporary-search/search.sqlite3').exists():
            raise
        return None


def candidate_turns(home, persona, query_terms, now=None):
    now=time.time() if now is None else now
    try:
        with connect(home) as db:
            return db.execute('''SELECT t.turn,t.query FROM topics t JOIN topic_terms m ON m.turn=t.turn
                 WHERE t.persona=? AND t.expires>? AND m.term IN (SELECT value FROM json_each(?))
                 GROUP BY t.turn ORDER BY count(*) DESC,t.rowid DESC LIMIT 40''',
                 (persona,now,encoded(list(query_terms)))).fetchall()
    except sqlite3.OperationalError:
        if (home/'private/temporary-search/search.sqlite3').exists():
            raise
        return []


def sweep(home, *, now=None):
    if not (home/'private/temporary-search/search.sqlite3').is_file():
        return 0
    now=time.time() if now is None else now
    with connect(home) as db:
        removed=sum(db.execute(f'DELETE FROM {table} WHERE rowid IN '
                               f'(SELECT rowid FROM {table} WHERE expires<=? LIMIT 256)',(now,)).rowcount
                    for table in ('payloads','material','attachments','topics'))
    if removed:
        with connect(home) as db:
            db.execute('PRAGMA incremental_vacuum(256)')
    return removed


def statistics(home):
    path=home/'private/temporary-search/search.sqlite3'
    if not path.is_file():
        return 0,0
    with connect(home) as db:
        count=db.execute('SELECT count(*) FROM material WHERE expires>?',(time.time(),)).fetchone()[0]
    return count,path.stat().st_size


def locate(home, persona, source):
    if not (home/'private/temporary-search/search.sqlite3').is_file():
        return None
    with connect(home) as db:
        row=db.execute("""SELECT m.turn,json_extract(m.data,'$.url') FROM material m
            JOIN topics t ON t.turn=m.turn WHERE t.persona=? AND m.source=? AND m.expires>?
            ORDER BY m.rowid DESC LIMIT 1""",(persona,source,time.time())).fetchone()
        return row
