"""A game outcome can start a message without a synthetic owner turn."""

import asyncio
import logging
import sqlite3
import time

from persona_runtime.dialogue import unified
from persona_runtime.persistence.archive import encoded, fingerprint
from persona_runtime.persistence.chat_record_ingest import MESSAGE_FIELDS
from persona_runtime.persistence.chat_record_metadata import decorate
from persona_runtime.dialogue.conversation_context import message
from persona_runtime.channels.local.local_relay import require
from persona_runtime.channels.minecraft.maid_catalog import job_view
from persona_runtime.dialogue.message_origin import binding
from persona_runtime.foundation.models import timestamp
from persona_runtime.dialogue.sessions.owner_timeline import read_pair

log = logging.getLogger(__name__)
PREFIX = "maid."


def _seen(db, cid, eid):
    return db.execute(
        """SELECT 1 FROM chatlog.conversation_events c
                  JOIN conversation_receipts p ON p.publication_id=c.event_id
                  AND p.endpoint_id=c.endpoint_id AND p.result='presented'
                  WHERE c.conversation_id=? AND c.event_id=?""",
        (cid, eid),
    ).fetchone()


def seen(work, event_id, client=None):
    """Only the workbench or the live private screen may acknowledge its painted copy."""
    require(type(event_id) is str and event_id.startswith(PREFIX), "uc_invalid_receipt")
    cid = work.conversation.id
    with work.store.connection(write=True) as db:
        work.transport("desktop").check(db)
        row = db.execute(
            """SELECT c.endpoint_id,c.channel FROM chatlog.conversation_events c
            JOIN temp.chat_history_events m ON m.id=c.event_id AND m.archive_seq=c.seq
            WHERE c.conversation_id=? AND c.event_id=? AND c.platform_id=m.id
            AND m.role='persona' AND m.publication_id=m.id AND m.turn_id IS NULL""",
            (cid, event_id),
        ).fetchone()
        require(row, "uc_original_unavailable")
        if client is not None:
            client.route.check(db, work.config, work.provider)
            port = unified.endpoint(db, cid, "minecraft", client.route.recipient)
            require(row["endpoint_id"] == port["endpoint_id"], "minecraft_session_changed")
        if not _seen(db, cid, event_id):
            unified.receipt(db, event_id, "relayed", timestamp())
        return {"state": "presented"}


def publish(work, port, event, text, now):
    """Create one attributed original in the same transaction as the timeline entry."""
    w = work
    eid = PREFIX + event
    cid = w.conversation.id
    with w.store.connection(write=True) as db:
        w.transport("desktop").check(db)
        destination = unified.endpoint(db, cid, port[0], port[1])
        if db.execute("SELECT 1 FROM chatlog.messages WHERE event_id=?", (eid,)).fetchone():
            return eid
        scope = dict(
            db.execute(
                "SELECT persona_id,user_id,channel,bot,peer FROM chatlog.sessions WHERE session_id=?",
                (w.sid,),
            ).fetchone()
        )
        require(scope["persona_id"] == w.pid, "uc_endpoint_unavailable")
        origin = binding(scope, "persona", ("model_output", now))
        row = dict(
            scope,
            event_id=eid,
            session_id=w.sid,
            turn_id=None,
            turn_created=None,
            event_seq=0,
            event_created=now,
            member_order=None,
            role="persona",
            phase="world_contact",
            publication_id=eid,
            recorded_at=now,
            platform_id=eid,
            platform_time=None,
            origin_json=encoded(origin),
            body=text,
            digest=fingerprint(text),
        )
        db.execute(
            "INSERT INTO chatlog.messages("
            + ",".join(MESSAGE_FIELDS)
            + ") VALUES("
            + ",".join("?" for _ in MESSAGE_FIELDS)
            + ")",
            [row[k] for k in MESSAGE_FIELDS],
        )
        decorate(db, row, origin)
        unified.record(db, eid, destination, source_id=eid)
        return eid


def _history(work):
    with read_pair(work.store) as db:
        work.transport("desktop").check(db)
        cid = work.conversation.id
        items = db.execute(
            """SELECT event_id FROM chatlog.conversation_events
                WHERE conversation_id=? AND channel IN ('desktop','minecraft')
                ORDER BY seq DESC LIMIT 18""",
            (cid,),
        ).fetchall()
        rows = [row for entry in reversed(items) if (row := unified.original(db, cid, entry[0]))]
        return [message(row) for row in rows]


class Outreach:
    def __init__(self, host):
        self.host = host
        self.task = None
        self.due = 0
        self.closed = False

    def route(self):
        w = self.host.world
        mc = self.host.minecraft
        if w and mc and w.state() == "running" and w.observed and w.observed.get("focus"):
            return "minecraft", mc.sid
        return "desktop", "desktop"

    def eligible(self, w):
        return (
            not self.closed
            and w is not None
            and w is self.host.world
            and w.orders is not None
            and not self.host.desktop.paused
            and w.allow_control
            and w.state()
            not in ("wrong_world", "mismatch", "rollback", "wrong_dimension", "multiplayer", "dead")
        )

    def tick(self):
        if self.closed or self.task or time.monotonic() < self.due:
            return
        self.due = time.monotonic() + 0.85
        w = self.host.world
        if not self.eligible(w) or not w.orders.alert_due:
            return
        try:
            with w.db(False) as db:
                next_contact = db.execute(
                    "SELECT created FROM maid_contact WHERE state='pending' ORDER BY rowid LIMIT 1"
                ).fetchone()
                if not next_contact:
                    w.orders.alert_due = False
                    return
                if next_contact[0] > w.now() - 2400:
                    return
            self.task = asyncio.create_task(self.run(w))
            self.task.add_done_callback(self._done)
        except (sqlite3.Error, OSError) as exc:
            log.warning("Pending game contacts unavailable: %s", type(exc).__name__)

    def _done(self, task):
        self.task = None
        if not task.cancelled() and task.exception():
            log.warning("Game contact failed: %s", type(task.exception()).__name__)

    async def close(self):
        self.closed = True
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)

    async def run(self, w):
        from persona_runtime.dialogue.companion.companion_identity import idle
        from persona_runtime.foundation.models import RuntimeErrorBase

        work = self.host.work
        if not self.eligible(w):
            return
        try:
            with read_pair(work.store) as db:
                idle(work, db)
                work.transport("desktop").check(db)
        except RuntimeErrorBase:
            return
        client = work.provider.client
        if not getattr(client, "community", False) or not getattr(client.texts, "maid", None):
            return
        with w.db() as db:
            row = db.execute(
                """SELECT * FROM maid_contact WHERE state='pending' AND created<=?
                                      ORDER BY rowid LIMIT 1""",
                (w.now() - 2400,),
            ).fetchone()
            if not row:
                w.orders.alert_due = False
                return
            event = row["event"]
            current = w.orders._get(db, row["job"])
            if (
                not current
                or current["revision"] != row["revision"]
                or current["phase"] != row["phase"]
                or row["kind"] == "help"
                and w.state() != "running"
            ):
                if row["kind"] != "help" or w.state() == "running":
                    db.execute(
                        "UPDATE maid_contact SET state='resolved',updated=? WHERE event=?", (w.now(), event)
                    )
                return
            claim = PREFIX + event
            db.execute(
                "UPDATE maid_contact SET state='sending',turn=?,updated=? WHERE event=? AND state='pending'",
                (claim, w.now(), event),
            )
            snapshot = job_view(w.orders._view(db, current))
        status = "uncertain"
        try:
            active = work.pair["revision"]
            recent = _history(work)
            scene = work.provider.game_context(recent)
            scene.update(task=snapshot, contact=True)
            channel = self.route()[0]
            frame = {"current": [], "recent": recent, "scene": scene, "contact_entry": channel}
            managed = getattr(client, "manager", None)
            if managed:
                def still_valid():
                    require(self.eligible(w), "world_control_changed")
                    with w.db(False) as db:
                        record = w.orders._get(db, row["job"])
                        live = db.execute("SELECT state FROM maid_contact WHERE event=?", (event,)).fetchone()
                        require(live and live[0] == "sending" and record
                                and record["revision"] == row["revision"] and record["phase"] == row["phase"]
                                and (row["kind"] != "help" or w.state() == "running"), "contact_expired")

                text, _ = await client.speak(claim, frame, task="contact", condition=still_valid)
            else:
                text, _ = await client.speak(claim, frame)
            if (
                not self.eligible(w)
                or (not managed and (client is not work.provider.client or active != work.pair["revision"]))
            ):
                status = "detached"
                return
            with w.db(False) as db:
                state = db.execute("SELECT state FROM maid_contact WHERE event=?", (event,)).fetchone()
            if not state or state[0] != "sending":
                return
            eid = publish(work, self.route(), event, text, timestamp())
            if self.route()[0] == "minecraft":
                w.orders.alert = eid
            status = "available"
        finally:
            with w.db() as db:
                db.execute(
                    "UPDATE maid_contact SET state=?,updated=? WHERE event=? AND state='sending'",
                    (status, w.now(), event),
                )
