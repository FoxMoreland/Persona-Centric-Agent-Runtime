"""Private, per-candidate receipt storage; never opens the business database."""

from contextlib import closing, contextmanager
import hashlib
import json
from pathlib import Path
import sqlite3

from persona_runtime.characters.character_embedding import private_directory, safe_path
from persona_runtime.operations.installation import validate_home
from persona_runtime.foundation.models import timestamp
from persona_runtime.retrieval.web import temporary_search
from persona_runtime.retrieval.web.search_v2_protocol import SearchV2Error, wire_json


_FILE = 'search-v2-receipts.sqlite3'
_SCHEMA = 1


class ReceiptLedger:
    def __init__(self, runtime_home, evidence_directory):
        home = validate_home(runtime_home)
        directory = Path(evidence_directory)
        if not directory.is_absolute() or directory == home:
            raise SearchV2Error('search_v2_isolated_evidence_required')
        self.temporary = None
        self.home = home
        self.path = private_directory(home, directory) / _FILE

    def use_temporary(self):
        self.temporary = temporary_search.prepare(self.home)
        return self

    @property
    def payload_key(self):
        return self.path.relative_to(self.home).as_posix()

    @contextmanager
    def _db(self):
        for suffix in ('', '-journal', '-wal', '-shm'):
            path = safe_path(self.home, self.path.with_name(self.path.name + suffix))
            if path.exists() and (not path.is_file() or path.stat().st_nlink != 1):
                raise SearchV2Error('search_v2_unsafe_receipt_file')
        with closing(sqlite3.connect(self.path, timeout=5)) as db:
            db.row_factory = sqlite3.Row
            db.execute('PRAGMA synchronous=FULL')
            if self.temporary is not None:
                db.execute('ATTACH DATABASE ? AS transient',(str(self.temporary),))
                db.execute('PRAGMA transient.secure_delete=ON')
                db.execute('PRAGMA transient.synchronous=FULL')
            with db:
                yield db

    def bind(self, scope_digest):
        with self._db() as db:
            db.execute('BEGIN IMMEDIATE')
            version = db.execute('PRAGMA user_version').fetchone()[0]
            if version == 0:
                if db.execute('SELECT 1 FROM sqlite_master LIMIT 1').fetchone():
                    raise SearchV2Error('search_v2_receipt_schema_changed')
                db.execute('CREATE TABLE scope (digest TEXT NOT NULL)')
                db.execute('''CREATE TABLE receipts (
                    operation TEXT PRIMARY KEY, kind TEXT NOT NULL, binding TEXT NOT NULL,
                    state TEXT NOT NULL CHECK(state IN ('sending','complete','empty','failed','unknown','not_sent')),
                    started TEXT NOT NULL, finished TEXT, error TEXT, diagnostics TEXT,
                    usage TEXT, raw BLOB, raw_sha256 TEXT, result TEXT
                )''')
                db.execute('INSERT INTO scope VALUES (?)', (scope_digest,))
                db.execute(f'PRAGMA user_version={_SCHEMA}')
            elif version != _SCHEMA or [r[0] for r in db.execute('SELECT digest FROM scope')] != [scope_digest]:
                raise SearchV2Error('search_v2_receipt_scope_changed')

    def initialized(self):
        if not self.path.is_file():
            return False
        with self._db() as db:
            return (db.execute('PRAGMA user_version').fetchone()[0] == _SCHEMA
                    and db.execute('SELECT 1 FROM scope LIMIT 1').fetchone() is not None)

    def reserve(self, operation, kind, binding, *, total_tool_limit):
        """Claim a physical request before it can be sent; never reclaim a row."""
        with self._db() as db:
            db.execute('BEGIN IMMEDIATE')
            prior = db.execute('SELECT * FROM receipts WHERE operation=?', (operation,)).fetchone()
            if prior is not None:
                self._check_binding(prior, kind, binding)
                return False
            if kind != 'model' and db.execute("SELECT count(*) FROM receipts WHERE kind!='model'").fetchone()[0] >= total_tool_limit:
                raise SearchV2Error('search_v2_tool_budget_exhausted')
            db.execute('INSERT INTO receipts(operation,kind,binding,state,started) VALUES (?,?,?,?,?)',
                       (operation, kind, binding, 'sending', timestamp()))
            return True

    @staticmethod
    def _check_binding(row, kind, binding):
        if (row['kind'], row['binding']) != (kind, binding):
            raise SearchV2Error('search_v2_receipt_binding_changed')

    def finish(self, operation, binding, state, *, raw=None, usage=None, diagnostics=None, result=None, error=None):
        digest = hashlib.sha256(raw).hexdigest() if raw is not None else None
        result_json = wire_json(result)
        if result is not None:
            diagnostics = {**(diagnostics or {}), 'result_sha256': hashlib.sha256(result_json.encode()).hexdigest()}
        finished=timestamp()
        with self._db() as db:
            db.execute('BEGIN IMMEDIATE')
            if self.temporary is not None and (raw is not None or result is not None):
                if not (diagnostics or {}).get('reused_from'):
                    expires=temporary_search.epoch(finished)+temporary_search.TTL
                    db.execute('INSERT INTO transient.payloads VALUES(?,?,?,?,?)',
                               (self.payload_key,operation,expires,raw,result_json))
                raw,result_json=None,None
            cursor = db.execute('''UPDATE receipts
                SET state=?,finished=?,error=?,diagnostics=?,usage=?,raw=?,raw_sha256=?,result=?
                WHERE operation=? AND binding=? AND state='sending' ''',
                (state, finished, error, wire_json(diagnostics), wire_json(usage),
                 raw, digest, result_json, operation, binding))
            if cursor.rowcount != 1:
                raise SearchV2Error('search_v2_receipt_write_conflict')

    def _payload(self,db,row,operation):
        if self.temporary is not None and row['raw'] is None and row['raw_sha256'] is not None:
            import time
            at=time.time()
            origin=(json.loads(row['diagnostics'] or 'null') or {}).get('reused_from') or operation
            completed=db.execute('SELECT finished FROM receipts WHERE operation=?',(origin,)).fetchone()
            if completed and temporary_search.epoch(completed[0])+temporary_search.TTL<=at:
                raise SearchV2Error('search_v2_payload_expired')
            payload=db.execute('SELECT raw,result FROM transient.payloads WHERE ledger=? AND operation=? AND expires>?',
                               (self.payload_key,origin,at)).fetchone()
            if payload is None:
                raise SearchV2Error('search_v2_receipt_digest_changed')
            row.update(raw=payload[0],result=payload[1])
        return row

    def read(self, operation, kind, binding):
        with self._db() as db:
            row = db.execute('SELECT * FROM receipts WHERE operation=?', (operation,)).fetchone()
            if row is None:
                return None
            self._check_binding(row, kind, binding)
            value = self._payload(db,dict(row),operation)
            raw = value['raw']
            if (hashlib.sha256(raw).hexdigest() if raw is not None else None) != value['raw_sha256']:
                raise SearchV2Error('search_v2_receipt_digest_changed')
            value['result'] = self._result(value)
            return value

    @staticmethod
    def _result(row):
        raw = row['result']
        meta = json.loads(row['diagnostics'] or 'null') or {}
        digest = meta.get('result_sha256')
        if digest is not None and (raw is None or hashlib.sha256(raw.encode()).hexdigest() != digest):
            raise SearchV2Error('search_v2_tool_result_changed')
        return json.loads(raw) if raw is not None else None

    def pending_tools(self, calls, *, total_tool_limit):
        """Check the full batch before any provider work starts."""
        with self._db() as db:
            count = db.execute("SELECT count(*) FROM receipts WHERE kind!='model'").fetchone()[0]
            for operation, kind, binding in calls:
                row = db.execute('SELECT kind,binding,state FROM receipts WHERE operation=?', (operation,)).fetchone()
                if row is None:
                    count += 1
                else:
                    self._check_binding(row, kind, binding)
                    if row['state'] in ('sending', 'unknown'):
                        raise SearchV2Error('search_v2_tool_outcome_unknown')
            if count > total_tool_limit:
                raise SearchV2Error('search_v2_tool_budget_exhausted')

    def summary(self):
        """Structured receipts only; never include the original source or reasoning text."""
        with self._db() as db:
            rows = db.execute('''SELECT operation,kind,state,started,finished,error,diagnostics,usage,raw_sha256
                                 FROM receipts ORDER BY rowid''').fetchall()
        result = []
        for row in rows:
            item = dict(row)
            if item['state'] == 'sending':
                item['state'] = 'unknown'
            for key in ('diagnostics', 'usage'):
                item[key] = json.loads(item[key]) if item[key] is not None else None
            result.append(item)
        return result

    def material(self, operation, raw_sha256):
        """Read normalized Search/Fetch material, not the model's protocol transcript."""
        with self._db() as db:
            row = db.execute('''SELECT kind,raw,raw_sha256,result,diagnostics,finished FROM receipts
                                WHERE operation=? AND state='complete' AND kind IN ('search','fetch')''',
                             (operation,)).fetchone()
            if row is not None:
                row=self._payload(db,dict(row),operation)
            if (row is None or row['raw'] is None or row['raw_sha256'] != raw_sha256
                    or hashlib.sha256(row['raw']).hexdigest() != raw_sha256):
                raise SearchV2Error('search_v2_receipt_digest_changed')
            return self._result(row)
