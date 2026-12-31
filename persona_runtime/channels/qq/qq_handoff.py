"""Durable, content-free arbitration for the two-home QQ simulation.

The local harness supplies a trusted event-creation witness. A real platform
adapter is deliberately not registered here, in the server, or at startup.
"""

import json
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path

from persona_runtime.persistence.archive import encoded, fingerprint
from persona_runtime.operations.instance import current_process_identity, process_identity_alive
from persona_runtime.foundation.models import identifier
from persona_runtime.dialogue.sessions.owner_timeline import read_pair
from persona_runtime.channels.qq.qq_handoff_checks import Endpoint, require


@dataclass(frozen=True)
class Ticket:
    generation: int
    owner: str
    nonce: str


_SCHEMA = (
    """CREATE TABLE route(singleton INTEGER PRIMARY KEY CHECK(singleton=1),
       route TEXT NOT NULL,owner TEXT NOT NULL,generation INTEGER NOT NULL,
       registration TEXT NOT NULL,fence TEXT NOT NULL,phase TEXT NOT NULL CHECK(phase IN ('active','frozen')))""",
    """CREATE TABLE messages(address TEXT PRIMARY KEY,owner TEXT NOT NULL,generation INTEGER NOT NULL,
       direction TEXT NOT NULL CHECK(direction IN ('in','out')),witness TEXT NOT NULL,parent TEXT,
       state TEXT NOT NULL CHECK(state IN ('observed','receiving','accepted','sent','withdrawn','held')))""",
    """CREATE TABLE dispatch(offer TEXT PRIMARY KEY,owner TEXT NOT NULL,generation INTEGER NOT NULL,
       state TEXT NOT NULL CHECK(state IN ('offered','sending','presented','before_transport','unknown')),address TEXT UNIQUE)""",
    """CREATE TABLE quarantine(address TEXT PRIMARY KEY,generation INTEGER NOT NULL,reason TEXT NOT NULL)""",
    """CREATE TABLE history(seq INTEGER PRIMARY KEY,generation INTEGER NOT NULL,owner TEXT NOT NULL,
       operation TEXT NOT NULL,counts TEXT NOT NULL)""",
)


def _key(route, mid):
    require(type(mid) is str and mid.strip() and len(mid) <= 200, "qq_handoff_address_invalid")
    return fingerprint([route, mid])


def _offer_key(value):
    return fingerprint([value[k] for k in ("utterance_id", "id", "lease_id", "body_hash")])


def _fence(endpoint, ticket):
    sender = endpoint.bridge.sender
    return fingerprint(
        [ticket.owner, ticket.generation, ticket.nonce, sender["generation"], sender["process"]]
    )


def _log(db, row, operation, counts=None):
    db.execute(
        "INSERT INTO history(generation,owner,operation,counts) VALUES(?,?,?,?)",
        (row["generation"], row["owner"], operation, encoded(counts or {})),
    )


class Ledger:
    """One explicitly created file per bot and owner pair. Reopening never creates a new route."""

    def __init__(self, path):
        self.path = Path(path).absolute()

    @contextmanager
    def _db(self, *, write=True):
        mode = "rw" if write else "ro"
        with closing(
            sqlite3.connect(self.path.as_uri() + "?mode=" + mode, uri=True, isolation_level=None, timeout=8)
        ) as db:
            db.row_factory = sqlite3.Row
            if write:
                db.execute("PRAGMA synchronous=FULL")
            with db:
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                yield db

    @staticmethod
    def _row(db):
        row = db.execute("SELECT * FROM route WHERE singleton=1").fetchone()
        require(row, "qq_handoff_uninitialized")
        return row

    def bootstrap(self, endpoint: Endpoint):
        binding = endpoint.inspect()
        require(endpoint.bridge.sender["process"] == current_process_identity(), "qq_handoff_stale_owner")
        require(not endpoint.blockers(), "qq_handoff_not_settled")
        require(
            not self.path.resolve().is_relative_to(endpoint.store.paths.home.resolve()),
            "qq_handoff_separate_ledger_required",
        )
        # Exclusive creation prevents a restarted process from resetting the fence.
        with self.path.open("xb"):
            pass
        ticket = Ticket(1, binding.owner, identifier())
        with self._db() as db:
            for command in _SCHEMA:
                db.execute(command)
            db.execute(
                "INSERT INTO route VALUES(1,?,?,1,?,?,'active')",
                (binding.route, binding.owner, binding.registration, _fence(endpoint, ticket)),
            )
            _log(db, self._row(db), "start")
        return ticket

    def _check(self, db, ticket, endpoint, *, settle=False):
        row = self._row(db)
        require(
            endpoint.bridge.sender["process"] == current_process_identity()
            and isinstance(ticket, Ticket)
            and ticket.owner == row["owner"]
            and ticket.generation == row["generation"]
            and row["fence"] == _fence(endpoint, ticket),
            "qq_handoff_stale_owner",
        )
        require(settle or row["phase"] == "active", "qq_handoff_frozen")
        binding = endpoint.inspect()
        require(
            (binding.route, binding.owner, binding.registration)
            == (row["route"], row["owner"], row["registration"])
        )
        return row

    def freeze(self, ticket, endpoint):
        with self._db() as db:
            row = self._check(db, ticket, endpoint, settle=True)
            if row["phase"] == "active":
                db.execute("UPDATE route SET phase='frozen'")
                _log(db, row, "freeze")
            return self._pending(db, endpoint)

    @staticmethod
    def _pending(db, endpoint):
        counts = endpoint.blockers()
        for key, sql in (
            ("admission", "SELECT count(*) FROM messages WHERE state='receiving'"),
            ("dispatch", "SELECT count(*) FROM dispatch WHERE state IN ('sending','offered','unknown')"),
            ("before_transport", "SELECT count(*) FROM dispatch WHERE state='before_transport'"),
        ):
            count = db.execute(sql).fetchone()[0]
            if count:
                counts[key] = count
        return counts

    def transfer(self, ticket, source, target):
        """Only a frozen owner can transfer. A refused switch leaves the old window frozen."""
        with self._db() as db:
            row = self._check(db, ticket, source, settle=True)
            require(row["phase"] == "frozen", "qq_handoff_freeze_required")
            old, new = source.inspect(), target.inspect()
            require(process_identity_alive(target.bridge.sender["process"]), "qq_handoff_inactive_target")
            left = source.store.paths.home.resolve()
            right = target.store.paths.home.resolve()
            require(
                new.route == row["route"]
                and new.owner != row["owner"]
                and old.instance != new.instance
                and old.archive != new.archive
                and not left.is_relative_to(right)
                and not right.is_relative_to(left)
                and not self.path.resolve().is_relative_to(right),
                "qq_handoff_isolation_required",
            )
            counts = self._pending(db, source)
            counts.update({"target_" + k: v for k, v in target.blockers().items()})
            if counts:
                _log(db, row, "blocked", counts)
                return None, counts
            next_ticket = Ticket(row["generation"] + 1, new.owner, identifier())
            db.execute(
                """UPDATE route SET owner=?,generation=?,registration=?,fence=?,phase='active'""",
                (new.owner, next_ticket.generation, new.registration, _fence(target, next_ticket)),
            )
            _log(db, self._row(db), "transfer")
            return next_ticket, {}

    def restart(self, ticket, previous, replacement):
        """Rotate the process fence, preserving the event boundary and any unsettled receipts."""
        with self._db() as db:
            row = self._check(db, ticket, previous, settle=True)
            require(
                previous.inspect() == replacement.inspect()
                and process_identity_alive(replacement.bridge.sender["process"])
                and previous.bridge.sender["generation"] != replacement.bridge.sender["generation"]
            )
            new = Ticket(ticket.generation, ticket.owner, identifier())
            db.execute("UPDATE route SET fence=?", (_fence(replacement, new),))
            _log(db, row, "restart")
            return new

    def observe_creation(self, ticket, endpoint, mid, reference=None):
        """Test platform only. Called on creation, never on delivery, reconnect or replay."""
        witness = identifier()
        with self._db() as db:
            row = self._check(db, ticket, endpoint)
            address = _key(row["route"], mid)
            parent = None if reference is None else _key(row["route"], reference)
            require(
                not db.execute(
                    "SELECT 1 FROM messages WHERE address=? UNION ALL SELECT 1 FROM quarantine WHERE address=?",
                    (address, address),
                ).fetchone(),
                "qq_handoff_address_reused",
            )
            db.execute(
                "INSERT INTO messages VALUES(?,?,?,'in',?,?,'observed')",
                (address, ticket.owner, ticket.generation, fingerprint(witness), parent),
            )
        return witness

    @staticmethod
    def _hold(db, row, address, reason):
        if db.execute(
            "INSERT OR IGNORE INTO quarantine VALUES(?,?,?)", (address, row["generation"], reason)
        ).rowcount:
            _log(db, row, reason)
        return reason

    def reserve(self, ticket, endpoint, mid, witness, reference=None):
        """Reserve before calling ingress. A crash cannot turn an uncertain admission into a fresh one."""
        with self._db() as db:
            row = self._check(db, ticket, endpoint)
            key = _key(row["route"], mid)
            event = db.execute("SELECT * FROM messages WHERE address=?", (key,)).fetchone()
            if not event or event["direction"] != "in":
                return self._hold(db, row, key, "unproven")
            if event["generation"] != ticket.generation or event["owner"] != ticket.owner:
                return "previous_owner"
            if event["state"] != "observed":
                return "duplicate" if event["state"] in ("accepted", "withdrawn") else "held"
            parent = _key(row["route"], reference) if reference is not None else None
            if not witness or event["witness"] != fingerprint(witness) or event["parent"] != parent:
                db.execute("UPDATE messages SET state='held' WHERE address=?", (key,))
                return self._hold(db, row, key, "unproven")
            if (
                parent
                and not db.execute(
                    """SELECT 1 FROM messages WHERE address=? AND owner=?
                     AND generation=? AND state IN ('accepted','sent')""",
                    (parent, ticket.owner, ticket.generation),
                ).fetchone()
            ):
                db.execute("UPDATE messages SET state='held' WHERE address=?", (key,))
                return self._hold(db, row, key, "foreign_reference")
            db.execute("UPDATE messages SET state='receiving' WHERE address=?", (key,))
            _log(db, row, "reserve")
            return "reserved"

    def admit(self, ticket, endpoint, ingress, payload):
        """Recheck process ownership immediately before the durable PCAR write."""
        with self._db() as db:
            row = self._check(db, ticket, endpoint, settle=True)
            cfg = endpoint.bridge.config.load()
            require(
                ingress.store is endpoint.store
                and (
                    payload.get("channel"),
                    payload.get("persona_id"),
                    payload.get("bot"),
                    payload.get("sender"),
                )
                == ("qq", cfg["runtime"]["qq_persona_id"], cfg["bot_qq"], cfg["owner_qq"])
            )
            addr = _key(row["route"], payload.get("platform_message_id"))
            ref = payload.get("reference")
            parent = _key(row["route"], ref["message_id"]) if ref else None
            require(
                db.execute(
                    """SELECT 1 FROM messages WHERE address=? AND direction='in'
                AND owner=? AND generation=? AND state='receiving' AND parent IS ?""",
                    (addr, ticket.owner, ticket.generation, parent),
                ).fetchone(),
                "qq_handoff_admission_not_owned",
            )
            return ingress.accept(payload)

    def confirm_input(self, ticket, endpoint, mid):
        with self._db() as db:
            row = self._check(db, ticket, endpoint, settle=True)
            cfg = endpoint.bridge.config.load()
            with read_pair(endpoint.store) as source:
                accepted = source.execute(
                    """SELECT 1 FROM chatlog.messages m
                    JOIN ingress_receipts r ON r.event_id=m.event_id AND r.session_id=m.session_id
                    JOIN session_heads h ON h.session_id=m.session_id AND h.persona_id=m.persona_id
                     AND h.user_id=m.user_id AND h.channel=m.channel AND h.bot=m.bot AND h.peer=m.peer
                    WHERE m.channel='qq' AND m.role='user' AND m.platform_id=? AND m.bot=? AND m.peer=?
                    AND m.persona_id=?""",
                    (mid, cfg["bot_qq"], cfg["owner_qq"], cfg["runtime"]["qq_persona_id"]),
                ).fetchall()
                require(len(accepted) == 1, "qq_handoff_input_unconfirmed")
            changed = db.execute(
                """UPDATE messages SET state='accepted' WHERE address=? AND owner=? AND generation=?
                     AND direction='in' AND state='receiving'""",
                (_key(row["route"], mid), ticket.owner, ticket.generation),
            )
            require(changed.rowcount == 1, "qq_handoff_input_unconfirmed")
            _log(db, row, "accepted")

    def offer(self, ticket, endpoint, delivery, presenter, *, drain=False):
        """Only the old operator can finish pre-freeze publications during an explicit drain."""
        with self._db() as db:
            row = self._check(db, ticket, endpoint, settle=drain)
            require(delivery.store is endpoint.store and presenter == endpoint.bridge.sender["generation"])
            require(not endpoint.bridge.delivery_halted(), "qq_delivery_halted")
            if db.execute("SELECT 1 FROM dispatch WHERE state!='presented'").fetchone():
                return {"state": "unsettled"}
            offered = delivery.next(presenter)
            if offered["state"] == "offered":
                db.execute(
                    "INSERT INTO dispatch VALUES(?,?,?,'offered',NULL)",
                    (_offer_key(offered), ticket.owner, ticket.generation),
                )
                _log(db, row, "offered")
            return offered

    def begin_send(self, ticket, endpoint, offer, *, drain=False):
        with self._db() as db:
            row = self._check(db, ticket, endpoint, settle=drain)
            require(not endpoint.bridge.delivery_halted(), "qq_delivery_halted")
            claimed = db.execute(
                """UPDATE dispatch SET state='sending' WHERE offer=? AND owner=? AND generation=?
                                  AND state='offered'""",
                (_offer_key(offer), ticket.owner, ticket.generation),
            )
            require(claimed.rowcount == 1, "qq_handoff_send_not_owned")
            _log(db, row, "sending")

    def confirm_output(self, ticket, endpoint, delivery, receipt):
        with self._db() as db:
            row = self._check(db, ticket, endpoint, settle=True)
            require(delivery.store is endpoint.store)
            offer = _offer_key(receipt)
            item = db.execute(
                "SELECT * FROM dispatch WHERE offer=? AND owner=? AND generation=?",
                (offer, ticket.owner, ticket.generation),
            ).fetchone()
            require(item, "qq_handoff_receipt_not_owned")
            state = receipt["state"]
            require(state in ("presented", "unknown"), "qq_handoff_receipt_invalid")
            address = (
                _key(row["route"], receipt.get("platform_message_id")) if state == "presented" else None
            )
            # The native ACK protocol has two states. In this rehearsal every
            # platform send must first pass begin_send. Preserve that distinction
            # without inventing a third native ACK or silently releasing a lease.
            recorded = (
                "before_transport"
                if item["state"] in ("offered", "before_transport") and state == "unknown"
                else state
            )
            if item["state"] in ("presented", "unknown", "before_transport"):
                require(
                    item["state"] == recorded and item["address"] == address, "qq_handoff_receipt_conflict"
                )
                return delivery.result(receipt)
            require(
                item["state"] == "sending" or item["state"] == "offered" and state == "unknown",
                "qq_handoff_receipt_invalid",
            )
            if address:
                require(
                    not db.execute(
                        "SELECT 1 FROM messages WHERE address=? UNION ALL SELECT 1 FROM quarantine WHERE address=?",
                        (address, address),
                    ).fetchone(),
                    "qq_handoff_address_reused",
                )
                db.execute(
                    "INSERT INTO messages VALUES(?,?,?,'out',?,NULL,'sent')",
                    (address, ticket.owner, ticket.generation, offer),
                )
            result = delivery.result(receipt)
            db.execute("UPDATE dispatch SET state=?,address=? WHERE offer=?", (recorded, address, offer))
            _log(db, row, recorded)
            return result

    def recall(self, ticket, active, mid, owners):
        from persona_runtime.channels.qq.qq_recall_notice import apply

        with self._db() as db:
            row = self._check(db, ticket, active, settle=True)
            addr = _key(row["route"], mid)
            entry = db.execute("SELECT owner,state FROM messages WHERE address=?", (addr,)).fetchone()
            if not entry:
                return self._hold(db, row, addr, "unproven_recall")
            if entry["state"] == "withdrawn":
                return "duplicate"
            if entry["state"] == "observed":
                db.execute("UPDATE messages SET state='withdrawn' WHERE address=?", (addr,))
                _log(db, row, "withdrawn_before_intake")
                return "withdrawn_before_intake"
            if entry["state"] not in ("sent", "accepted") or entry["owner"] not in owners:
                return self._hold(db, row, addr, "recall_pending")
            origin = owners[entry["owner"]]
            bound = origin.inspect()
            require(bound.owner == entry["owner"] and bound.route == row["route"])
            cfg = origin.bridge.config.load()
            result = apply(
                origin.store,
                origin.bridge.config,
                {"bot": cfg["bot_qq"], "peer": cfg["owner_qq"], "message_id": mid},
            )
            if result["state"] not in ("withdrawn", "transcript_withdrawn"):
                return self._hold(db, row, addr, "recall_pending")
            db.execute("UPDATE messages SET state='withdrawn' WHERE address=?", (addr,))
            _log(db, row, "late_recall" if entry["owner"] != ticket.owner else "recall")
            return result["state"]

    def report(self):
        with self._db(write=False) as db:
            require(
                db.execute("PRAGMA integrity_check").fetchone()[0] == "ok", "qq_handoff_database_invalid"
            )
            row = self._row(db)
            trail = [
                {
                    "generation": r["generation"],
                    "owner": r["owner"][:12],
                    "operation": r["operation"],
                    "counts": json.loads(r["counts"]),
                }
                for r in db.execute("SELECT * FROM history ORDER BY seq")
            ]
            return {
                "generation": row["generation"],
                "phase": row["phase"],
                "trail": trail,
                "messages": dict(db.execute("SELECT state,count(*) FROM messages GROUP BY state")),
                "dispatch": dict(db.execute("SELECT state,count(*) FROM dispatch GROUP BY state")),
                "held": dict(db.execute("SELECT reason,count(*) FROM quarantine GROUP BY reason")),
            }
