"""Exact int8 search for everyday histories. Larger histories use a 512-bit candidate pass."""

import json

BLOCK = 4096
EXACT_LIMIT = 65536
SHORTLIST = 4096
SCHEMA = """
CREATE TABLE IF NOT EXISTS blocks(id INTEGER PRIMARY KEY,rev INTEGER);
CREATE TRIGGER IF NOT EXISTS vector_change AFTER UPDATE OF vector ON docs BEGIN
    INSERT INTO blocks VALUES(NEW.seq/4096,1) ON CONFLICT(id) DO UPDATE SET rev=rev+1;
END;
CREATE TRIGGER IF NOT EXISTS vector_removed AFTER DELETE ON docs WHEN OLD.vector IS NOT NULL BEGIN
    INSERT INTO blocks VALUES(OLD.seq/4096,1) ON CONFLICT(id) DO UPDATE SET rev=rev+1;
END;
"""


class VectorBank:
    """Cache only changed pages. A new message never requires a full-vector reload."""

    def __init__(self, exact_limit=EXACT_LIMIT):
        self.exact_limit = exact_limit
        self.blocks = {}
        self.compact = False

    def read(self, db, count):
        import numpy as np

        compact = count > self.exact_limit
        if compact != self.compact:
            self.blocks = {}
            self.compact = compact
        field = "sketch" if compact else "vector"
        for key, rev in db.execute("SELECT id,rev FROM blocks"):
            if key in self.blocks and self.blocks[key][0] == rev:
                continue
            data = db.execute(
                "SELECT seq," + field + " FROM docs WHERE seq>=? AND seq<? AND vector IS NOT NULL",
                (key * BLOCK, (key + 1) * BLOCK),
            ).fetchall()
            ids = np.array([r[0] for r in data], dtype=np.int64)
            packed = b"".join(r[1] for r in data)
            if compact:
                matrix = np.frombuffer(packed, dtype=np.uint64).reshape(-1, 8)
            else:
                matrix = np.frombuffer(packed, dtype=np.int8).reshape(-1, 512)
            self.blocks[key] = (rev, ids, matrix)
        return [(item[1], item[2]) for item in self.blocks.values() if len(item[1])]

    def candidates(self, db, count, query, exclude):
        import numpy as np

        pages = self.read(db, count)
        if not pages:
            return []
        if self.compact:
            probe = np.packbits(query > 0).view(np.uint64)
            scores = np.concatenate(
                [np.bitwise_count(matrix ^ probe).sum(axis=1, dtype=np.uint16) for _, matrix in pages]
            )
            ids = np.concatenate([ids for ids, _ in pages])
            k = min(len(ids), SHORTLIST + len(exclude))
            selected = ids[np.argpartition(scores, k - 1)[:k]]
            rows = db.execute(
                """SELECT seq,vector FROM docs WHERE seq IN
                (SELECT value FROM json_each(?)) AND vector IS NOT NULL""",
                (json.dumps(selected.tolist()),),
            ).fetchall()
            if not rows:
                return []
            ids = np.asarray([r[0] for r in rows], dtype=np.int64)
            matrix = np.frombuffer(b"".join(r[1] for r in rows), dtype=np.int8).reshape(-1, 512)
        elif len(pages) == 1:
            ids, matrix = pages[0]
        else:
            ids = np.concatenate([r[0] for r in pages])
            matrix = np.concatenate([r[1] for r in pages])
        ignore = (
            [
                r[0]
                for r in db.execute(
                    "SELECT seq FROM docs WHERE event_id IN (SELECT value FROM json_each(?))",
                    (json.dumps(list(exclude)),),
                )
            ]
            if exclude
            else []
        )
        scores = np.einsum("ij,j->i", matrix, query) / 127
        keep = ~np.isin(ids, ignore) if ignore else np.ones(len(ids), dtype=bool)
        if not keep.any():
            return []
        if keep.sum() >= 8:
            top = np.argpartition(np.where(keep, scores, -np.inf), -3)[-3:]
            center = matrix[top].mean(axis=0, dtype=np.float32)
            adjusted = query + 0.6 * (center - matrix.mean(axis=0, dtype=np.float32)) / 127
            scores = np.einsum("ij,j->i", matrix, adjusted) / 127
            pool = scores[keep]
            scores = (scores - pool.mean()) / max(float(pool.std()), 0.001)
            keep &= scores > 1
        indices = np.flatnonzero(keep)
        if len(indices) == 0:
            return []
        ranked = indices[scores[indices].argsort()[::-1][:24]]
        results = dict(
            db.execute(
                "SELECT seq,event_id FROM docs WHERE seq IN (SELECT value FROM json_each(?))",
                (json.dumps(ids[ranked].tolist()),),
            )
        )
        return [(results[int(ids[i])], float(scores[i])) for i in ranked if int(ids[i]) in results]
