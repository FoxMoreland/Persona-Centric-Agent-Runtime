"""Disposable local index. Pointers are checked against the paired original at read time."""

import asyncio
import json
import re
import sqlite3
import threading
from contextlib import closing

from persona_runtime.persistence.archive import fingerprint
from persona_runtime.characters.character_embedding import safe_path
from persona_runtime.memory.conversation_vectors import SCHEMA as VECTOR_SCHEMA
from persona_runtime.memory.conversation_vectors import VectorBank
from persona_runtime.foundation.models import RuntimeErrorBase
from persona_runtime.dialogue.sessions.owner_timeline import read_pair
from persona_runtime.dialogue.unified import original

VERSION = 3
SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(slot INTEGER PRIMARY KEY,identity TEXT,revision INTEGER,scope_revision INTEGER);
CREATE TABLE IF NOT EXISTS docs(seq INTEGER PRIMARY KEY,event_id TEXT UNIQUE,digest TEXT,vector BLOB,sketch BLOB);
CREATE INDEX IF NOT EXISTS pending_vectors ON docs(seq) WHERE vector IS NULL;
CREATE VIRTUAL TABLE IF NOT EXISTS words USING fts5(terms,tokenize='unicode61',content='',contentless_delete=1);
"""
ERRORS = (OSError, RuntimeErrorBase, ImportError, ValueError, sqlite3.Error, KeyError, TypeError)


def grams(text):
    data = "".join(c for c in text.lower() if c.isalnum())
    return list(dict.fromkeys(data[i : i + 2] for i in range(len(data) - 1)))


def encode(provider, bodies):
    import numpy as np

    parts, owners = [], []
    for n, body in enumerate(bodies):
        if not body.strip():
            continue
        for start in range(0, len(body), 24000):
            part = body[start : start + 24000]
            if not part.strip():
                continue
            chunks = [part] if len(part) <= 120 else [c["text"] for c in provider.chunks(part)]
            parts.extend(chunks)
            owners.extend([n] * len(chunks))
    result = np.zeros((len(bodies), 512), dtype=np.float32)
    if parts:
        np.add.at(result, owners, provider.embed_documents(parts))
    result /= np.maximum(np.linalg.norm(result, axis=1, keepdims=True), 1e-8)
    return result


class ConversationIndex:
    def __init__(self, conversation, provider=None):
        self.conversation = conversation
        self.cid = conversation.id
        self.work = conversation.work
        self.provider = provider
        home = self.work.store.paths.home
        self.path = safe_path(home, home / "indexes" / ("conversation-" + self.cid + ".sqlite3"))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.identity = fingerprint(
            [VERSION, self.cid, self.work.pair["archive"], provider.directory.name if provider else None]
        )
        self._write = threading.Lock()
        self._model = threading.Lock()
        self._stop = asyncio.Event()
        self._task = None
        self.bank = VectorBank()
        self._retried = False
        self.health = {"state": "starting", "indexed": 0, "vectors": 0, "revision": 0}
        self.ready = False

    def _read(self):
        return sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True, timeout=0.07)

    def _open(self):
        db = sqlite3.connect(self.path, timeout=1.5)
        try:
            if (
                not self.ready
                or not db.execute("SELECT 1 FROM sqlite_schema WHERE name='meta'").fetchone()
            ):
                existing = db.execute("SELECT 1 FROM sqlite_schema WHERE name='meta'").fetchone()
                if existing and db.execute("SELECT identity FROM meta").fetchone() != (self.identity,):
                    raise ValueError("conversation_index_changed")
                db.execute("PRAGMA journal_mode=WAL")
                db.executescript(SCHEMA + VECTOR_SCHEMA)
                db.execute("INSERT OR IGNORE INTO meta VALUES(1,?,0,0)", (self.identity,))
                db.commit()
            if db.execute("SELECT identity FROM meta").fetchone() != (self.identity,):
                raise ValueError("conversation_index_changed")
            self.ready = True
            return db
        except BaseException:
            db.close()
            raise

    def _reset(self, db):
        db.execute("DELETE FROM words")
        self.bank = VectorBank()
        db.execute("DELETE FROM docs")
        db.execute("DELETE FROM blocks")
        db.execute("UPDATE meta SET revision=0,scope_revision=0")

    def rebuild(self):
        with self._write:
            try:
                with closing(self._open()) as db, db:
                    self._reset(db)
            except (sqlite3.DatabaseError, ValueError):
                # Only the derived file for this instance may be replaced.
                self.ready = False
                for p in (
                    self.path,
                    self.path.with_name(self.path.name + "-wal"),
                    self.path.with_name(self.path.name + "-shm"),
                ):
                    if p.exists() and p.resolve() == p:
                        p.unlink()
                with closing(self._open()):
                    pass
            self.health = {"state": "rebuilding", "indexed": 0, "vectors": 0, "revision": 0}

    def _collect(self, db, limit):
        offset, scope_revision = db.execute("SELECT revision,scope_revision FROM meta").fetchone()
        with read_pair(self.work.store) as src:
            self.work.transport("desktop").check(src)
            last = src.execute(
                "SELECT coalesce(max(revision),0) FROM chatlog.conversation_changes WHERE conversation_id=?",
                (self.cid,),
            ).fetchone()[0]
            scope = src.execute(
                "SELECT coalesce(max(revision),0) FROM chatlog.conversation_changes WHERE conversation_id=? AND kind='scope'",
                (self.cid,),
            ).fetchone()[0]
            if offset > last or scope != scope_revision:
                self._reset(db)
                db.execute("UPDATE meta SET scope_revision=?", (scope,))
                offset = 0
            changes = src.execute(
                """SELECT revision,event_id,kind FROM chatlog.conversation_changes
                WHERE conversation_id=? AND revision>? ORDER BY revision LIMIT ?""",
                (self.cid, offset, limit),
            ).fetchall()
            if not changes:
                return False
            ids = set()
            for _, eid, kind in changes:
                if kind == "scope":
                    continue
                ids.add(eid)
                if kind in ("remove", "access"):
                    ids.update(
                        r[0]
                        for r in src.execute(
                            """SELECT event_id FROM chatlog.messages WHERE turn_id=(
                        SELECT turn_id FROM chatlog.messages WHERE event_id=?)""",
                            (eid,),
                        )
                    )
            rows = {eid: original(src, self.cid, eid) for eid in ids}
        for eid, row in rows.items():
            old = db.execute("SELECT seq,digest FROM docs WHERE event_id=?", (eid,)).fetchone()
            if old:
                if row and old == (row["seq"], row["digest"]):
                    continue
                db.execute("DELETE FROM words WHERE rowid=?", (old[0],))
                db.execute("DELETE FROM docs WHERE seq=?", (old[0],))
            if row:
                self._insert(db, row)
        db.execute("UPDATE meta SET revision=?", (changes[-1][0],))
        return True

    @staticmethod
    def _insert(db, row):
        db.execute(
            "INSERT INTO docs VALUES(?,?,?,NULL,NULL)", (row["seq"], row["event_id"], row["digest"])
        )
        db.execute(
            "INSERT INTO words(rowid,terms) VALUES(?,?)", (row["seq"], " ".join(grams(row["text"])))
        )

    def _vectors(self, db):
        pending = db.execute(
            "SELECT seq,event_id,digest FROM docs WHERE vector IS NULL ORDER BY seq LIMIT 16"
        ).fetchall()
        if not pending:
            return False
        with read_pair(self.work.store) as src:
            self.work.transport("desktop").check(src)
            rows = [original(src, self.cid, row[1]) for row in pending]
        good = [r for r in rows if r]
        if not good:
            return False
        with self._model:
            embeddings = encode(self.provider, [r["text"] for r in good])
        with db:
            for row, vector in zip(good, embeddings, strict=True):
                seq = row["seq"]
                import numpy as np

                db.execute(
                    "UPDATE docs SET vector=?,sketch=? WHERE seq=?",
                    (
                        (vector * 127).round().astype("int8").tobytes(),
                        np.packbits(vector > 0).tobytes(),
                        seq,
                    ),
                )
        return True

    def tick(self, limit=256):
        with self._write, closing(self._open()) as db:
            with db:
                changed = self._collect(db, limit)
            state = "lexical"
            if self.provider:
                try:
                    changed = self._vectors(db) or changed
                    state = "ready"
                except ERRORS:
                    state = "lexical"
            count = db.execute("SELECT count(*) FROM docs").fetchone()[0]
            pending = db.execute("SELECT count(*) FROM docs WHERE vector IS NULL").fetchone()[0]
            self.health = {
                "state": state,
                "indexed": count,
                "vectors": count - pending,
                "revision": db.execute("SELECT revision FROM meta").fetchone()[0],
            }
            return changed

    def filter(self, db, query):
        terms = grams(query)
        if not self.ready or not terms:
            return "", []
        db.execute("ATTACH DATABASE ? AS ucidx", (self.path.as_uri() + "?mode=ro",))
        row = db.execute("SELECT identity,revision FROM ucidx.meta").fetchone()
        if row[0] != self.identity:
            return "", []
        # Include the tail that has not yet reached the background index.
        return (
            """ AND c.seq IN (
            SELECT rowid FROM ucidx.words WHERE words MATCH ?
            UNION ALL SELECT ce.seq FROM chatlog.conversation_changes delta
            JOIN chatlog.conversation_events ce USING(event_id)
            WHERE delta.conversation_id=? AND delta.revision>?)""",
            [" AND ".join(terms[:48]), self.cid, row[1]],
        )

    def candidates(self, text, exclude=()):
        """Rank on this archive's distribution and keep exact terms as an independent signal."""
        if not self.ready:
            return []
        weights = {}
        excluded = set(exclude)
        terms = grams(text)[-48:]
        with closing(self._read()) as db:
            if db.execute("SELECT identity FROM meta").fetchone() != (self.identity,):
                return []
            if terms:
                matches = db.execute(
                    """SELECT event_id,rank FROM words JOIN docs ON docs.seq=words.rowid
                    WHERE words MATCH ? AND event_id NOT IN (SELECT value FROM json_each(?))
                    ORDER BY rank LIMIT 32""",
                    (" OR ".join(terms), json.dumps(list(excluded))),
                )
                best = None
                for n, (eid, rank) in enumerate(matches):
                    best = best or abs(rank) or 1
                    weights[eid] = (abs(rank) / best) / (1 + n / 8)
            if self.provider and self.health.get("vectors") and self._model.acquire(blocking=False):
                try:
                    query = text[-520:]
                    clauses = [
                        s.strip() for s in re.split(r"[。！？!?；;\n]+", query) if len(grams(s)) >= 3
                    ]
                    parts = clauses[-3:] if len(clauses) > 1 else []
                    vectors = encode(self.provider, [query, *parts])
                    for eid, score in self._nearest(db, vectors[0], excluded):
                        weights[eid] = weights.get(eid, 0) + score
                    for vector in vectors[1:]:
                        for eid, score in self._nearest(db, vector, excluded)[:1]:
                            weights[eid] = max(weights.get(eid, 0), score)
                except ERRORS:
                    pass
                finally:
                    self._model.release()
        return sorted(weights, key=weights.get, reverse=True)[:36]

    def _nearest(self, db, q, excluded):
        return self.bank.candidates(db, self.health["vectors"], q, excluded)

    async def run(self):
        while not self._stop.is_set():
            try:
                changed = await asyncio.to_thread(self.tick)
            except ERRORS as exc:
                self.health["state"] = "unavailable"
                self.ready = False
                changed = False
                if not self._retried and (
                    isinstance(exc, ValueError)
                    or getattr(exc, "sqlite_errorcode", None)
                    in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB, sqlite3.SQLITE_SCHEMA)
                ):
                    self._retried = True
                    try:
                        await asyncio.to_thread(self.rebuild)
                    except ERRORS:
                        pass
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=0.04 if changed else 1.8)
            except TimeoutError:
                pass

    def start(self):
        self.conversation.recall = self
        self._task = asyncio.create_task(self.run())

    async def close(self):
        self._stop.set()
        if self._task:
            await self._task
