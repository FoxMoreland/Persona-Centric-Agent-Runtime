"""Windows-user protected task checkpoints. Source text and credentials stay out."""

import json
import time
from pathlib import Path
from uuid import UUID

from persona_runtime.foundation.config import atomic_json
from persona_runtime.foundation.models import RuntimeErrorBase, identifier
from persona_runtime.foundation.security import protect, unprotect
from persona_runtime.persistence.archive import encoded, fingerprint
from persona_runtime.providers.management.resolution import check

TTL = 7 * 24 * 3600


class Progress:
    def __init__(self, root, *, clock=time.time):
        self.root = Path(root)
        self.clock = clock
        self.active = {}

    def path(self, key):
        check(isinstance(key, str) and str(UUID(key)) == key, "invalid_progress")
        path = self.root / (key + ".json")
        check(path.is_absolute() and path.resolve() == path, "invalid_progress")
        return path

    def read(self, key):
        path = self.path(key)
        if not path.is_file():
            return None
        try:
            doc = json.loads(unprotect(json.loads(path.read_bytes())["protected"]))
            check(doc["version"] == 1 and doc["id"] == key, "invalid_progress")
            if self.clock() >= doc["updated"] + TTL:
                self.discard(key)
                return None
            return doc
        except (OSError, KeyError, TypeError, ValueError):
            raise RuntimeErrorBase("invalid_progress") from None

    def write(self, doc, *, touch=True):
        path = self.path(doc["id"])
        if touch:
            doc["updated"] = self.clock()
        self.root.mkdir(parents=True, exist_ok=True)
        atomic_json(path, {"protected": protect(encoded(doc))}, durable=True)

    def discard(self, key):
        if record := self.active.pop(key, None):
            record.cancelled = True
        self.path(key).unlink(missing_ok=True)

    def saved(self):
        if not self.root.is_dir():
            return
        for path in self.root.glob("*.json"):
            try:
                doc = self.read(path.stem)
            except (ValueError, RuntimeErrorBase):
                continue
            if doc:
                yield doc

    def sweep(self, work=None):
        """Check source visibility even after a crash between withdrawal and cleanup."""
        records = list(self.saved())
        if not work or not records:
            return
        removed = set()
        with work.store.connection() as db:
            for doc in records:
                if not doc["batch"]:
                    continue
                visible = {
                    row[0]
                    for row in db.execute(
                        """SELECT n.event_id FROM chatlog.external_nodes n
                        JOIN chatlog.external_windows w ON w.id=n.window_id AND w.enabled=1
                        JOIN temp.chat_history_events e ON e.id=n.event_id
                        WHERE n.batch_id=? AND n.state='current'""",
                        (doc["batch"],),
                    )
                }
                removed.update(set(doc["sources"]) - visible)
        if removed:
            self.invalidate(removed)

    def listing(self, *, batch=None, source=None):
        result = []
        for doc in self.saved():
            if batch and doc["batch"] != batch or source and doc["source"] != source:
                continue
            result.append(
                {
                    **{k: doc[k] for k in ("id", "batch", "parts", "updated", "service", "pending")},
                    "expires": doc["updated"] + TTL,
                    "done": len(doc["completed"]),
                    "running": doc["id"] in self.active,
                    "changed": doc.get("changed", False),
                }
            )
        return sorted(result, key=lambda d: -d["updated"])

    def invalidate(self, ids):
        """Invalidate actual inputs including indirect notes, independent of cited IDs."""
        ids = set(ids)
        for doc in self.saved():
            if ids.isdisjoint(doc["sources"]):
                continue
            if record := self.active.pop(doc["id"], None):
                record.cancelled = True
            doc["completed"] = {
                key: item for key, item in doc["completed"].items() if ids.isdisjoint(item["sources"])
            }
            if not doc["completed"]:
                self.discard(doc["id"])
                continue
            doc["sources"] = [x for x in doc["sources"] if x not in ids]
            doc["changed"] = True
            doc["pending"] = None
            self.write(doc, touch=False)

    def start(self, *, source, batch, ids, card, service, choice=None, confirm_unknown=False):
        docs = [d for d in self.saved() if d["source"] == source]
        old = docs[0] if docs else None
        check(choice in (None, "resume", "restart"), "invalid_progress")
        if old:
            check(choice, "progress_choice_required")
            check(not old["pending"] or confirm_unknown is True, "progress_unconfirmed")
        if choice == "resume":
            check(old and old["card"] == card and old["sources"] == ids, "progress_source_changed")
        elif old:
            self.discard(old["id"])
            old = None
        doc = old or {
            "version": 1,
            "id": identifier(),
            "source": source,
            "batch": batch,
            "sources": ids,
            "card": card,
            "parts": 0,
            "completed": {},
            "pending": None,
        }
        doc.update(service=service, changed=False)
        job = Record(self, doc)
        self.active[doc["id"]] = job
        return job


class Record:
    def __init__(self, owner, doc):
        self.owner, self.doc = owner, doc
        self.id = doc["id"]
        self.cancelled = False
        self.dependencies = {}

    def check(self):
        check(not self.cancelled and self.owner.active.get(self.id) is self, "card_cancelled")

    def identify(self, stage, data):
        ids = self.doc["sources"]
        if "lines" in data:
            refs = sorted({ids[row["id"] - 1] for row in data["lines"]})
        else:
            # If any parent has no provenance the whole source set is required.
            refs = sorted(
                {ref for note in data["notes"] for ref in self.dependencies.get(fingerprint(note), ids)}
            )
        key = fingerprint([stage, data, refs])
        return key, refs

    def before(self, stage, data, count):
        self.check()
        key, refs = self.identify(stage, data)
        cached = self.doc["completed"].get(key)
        if cached:
            self.remember(cached["result"], refs)
            return cached["result"]
        self.doc.update(parts=count, pending={"stage": stage, "index": len(self.doc["completed"]) + 1})
        self.owner.write(self.doc)
        return None

    def unsent(self):
        self.check()
        self.doc["pending"] = None
        self.owner.write(self.doc)

    def remember(self, result, refs):
        self.dependencies.setdefault(fingerprint(result), set()).update(refs)

    def after(self, stage, data, result):
        self.check()
        key, refs = self.identify(stage, data)
        self.remember(result, refs)
        self.doc["completed"][key] = {"sources": refs, "result": result}
        self.doc["pending"] = None
        self.owner.write(self.doc)

    def close(self, *, completed):
        if not self.cancelled:
            self.owner.active.pop(self.id, None)
            if completed:
                self.owner.discard(self.id)
