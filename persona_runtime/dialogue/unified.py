"""A conversation belongs to an instance, an owner and a persona.

The private chat engine has one transport session. Device bindings, dates,
references and user-facing history segments are independent of that session.
"""

import json
from dataclasses import dataclass

from persona_runtime.persistence.archive import encoded, fingerprint
from persona_runtime.channels.local.local_relay import Route, require
from persona_runtime.dialogue.message_origin import source_time
from persona_runtime.foundation.models import LOCAL_USER_ID, identifier, timestamp


def create(db, record, owner=LOCAL_USER_ID):
    cid = record["stream"]
    now = timestamp()
    db.execute(
        "INSERT INTO conversations VALUES(?,?,?,?,?,?,?)",
        (cid, record["instance"], owner, record["persona"], record["archive"], record["desktop"], now),
    )
    db.execute("INSERT INTO conversation_settings(conversation_id) VALUES(?)", (cid,))
    segment(db, cid)
    for entry in ("desktop", "codex"):
        bind(db, cid, entry, entry, owner)
    record["conversation_id"] = cid
    record["owner_id"] = owner


def segment(db, cid):
    now, sid = timestamp(), identifier()
    db.execute(
        "UPDATE conversation_segments SET closed_at=? WHERE conversation_id=? AND closed_at IS NULL",
        (now, cid),
    )
    db.execute("INSERT INTO conversation_segments VALUES(?,?,?,NULL)", (sid, cid, now))
    return sid


def bind(db, cid, channel, recipient, subject):
    """Only the host pairs a device. Reconnection keeps the first trusted source date."""
    require(
        all(type(v) is str and v.strip() and len(v) <= 200 for v in (channel, recipient, subject)),
        "uc_invalid_binding",
    )
    tag = fingerprint([cid, channel, recipient, subject])
    db.execute(
        """INSERT INTO conversation_endpoints VALUES(?,?,?,?,?,?,1,1)
        ON CONFLICT(conversation_id,channel,recipient) DO NOTHING""",
        (identifier(), cid, channel, recipient, tag, source_time(timestamp())),
    )
    row = endpoint(db, cid, channel, recipient, active=False)
    require(row["subject"] == tag, "uc_identity_changed")
    if not row["enabled"]:
        db.execute(
            "UPDATE conversation_endpoints SET enabled=1,revision=revision+1 WHERE endpoint_id=?",
            (row["endpoint_id"],),
        )
        row = endpoint(db, cid, channel, recipient)
    return row


def endpoint(db, cid, channel, recipient, *, active=True):
    row = db.execute(
        """SELECT * FROM conversation_endpoints
        WHERE conversation_id=? AND channel=? AND recipient=?""",
        (cid, channel, recipient),
    ).fetchone()
    require(row and (not active or row["enabled"]), "uc_endpoint_unavailable")
    return row


def verify(db, record):
    cid = record["conversation_id"]
    require(
        cid == record["stream"]
        and db.execute(
            """SELECT 1 FROM conversations WHERE conversation_id=?
        AND instance_id=? AND owner_id=? AND persona_id=? AND archive_id=? AND transport_id=?""",
            (
                cid,
                record["instance"],
                record["owner_id"],
                record["persona"],
                record["archive"],
                record["desktop"],
            ),
        ).fetchone(),
        "uc_identity_changed",
    )


def actor(cid, role):
    return role + "." + fingerprint([cid, role])[:24]


def original(db, cid, eid):
    if not eid:
        return None
    if isinstance(eid, str) and eid.startswith("maid."):
        row = db.execute("""SELECT c.*,m.role,m.text,m.digest,m.turn_id,m.recorded_at,m.publication_id
            FROM chatlog.conversation_events c
            JOIN temp.chat_history_events m ON m.id=c.event_id AND m.archive_seq=c.seq
            JOIN chatlog.messages raw ON raw.event_id=m.id AND raw.phase='world_contact'
            JOIN conversations x ON x.conversation_id=c.conversation_id AND x.persona_id=m.persona_id
            JOIN conversation_receipts r ON r.publication_id=m.publication_id AND r.endpoint_id=c.endpoint_id
            WHERE c.conversation_id=? AND c.event_id=? AND c.platform_id=m.id AND m.publication_id=m.id
            AND m.role='persona' AND m.turn_id IS NULL AND r.result='presented'""",(cid,eid)).fetchone()
        if row:
            require(fingerprint(row["text"]) == row["digest"],"chat_record_digest_mismatch")
        return row
    row = db.execute(
        """SELECT c.*,m.role,m.text,m.digest,m.turn_id,m.recorded_at,m.publication_id
        FROM chatlog.conversation_events c JOIN temp.chat_history_events m ON m.id=c.event_id AND m.archive_seq=c.seq
        JOIN conversations x ON x.conversation_id=c.conversation_id AND x.persona_id=m.persona_id
        WHERE c.conversation_id=? AND c.event_id=? AND (m.role='user' OR
        (c.channel='deepseek' AND m.channel='deepseek' AND c.kind='offline' AND m.publication_id IS NULL) OR EXISTS(
        SELECT 1 FROM local_confirmed l JOIN conversation_receipts r USING(publication_id)
        WHERE l.publication_id=m.publication_id AND r.endpoint_id=c.endpoint_id AND r.result='presented'
        AND NOT EXISTS(SELECT 1 FROM owner_dialogue_groups g JOIN owner_dialogue_members link ON g.id=link.reply_group
            WHERE g.turn_id=m.turn_id AND NOT EXISTS(SELECT 1 FROM temp.chat_history_events v
            WHERE v.id=link.event_id AND v.digest=link.digest))))""",
        (cid, eid),
    ).fetchone()
    if row and row["channel"] == "deepseek":
        require(row["digest"] == fingerprint(row["text"]), "chat_record_digest_mismatch")
        return dict(row) | {"kind": "imported"}
    if row and row["role"] == "persona":
        from persona_runtime.channels.local.local_relay import result_state, verified

        if not verified(result_state(db, row["publication_id"])):
            return None
    return row


def record(db, eid, binding, *, source_id=None, clock=None, quote=None, kind="live", segment_id=None):
    cid = binding["conversation_id"]
    row = db.execute(
        """SELECT m.seq,m.role,m.origin_json FROM chatlog.messages m
        JOIN conversations x ON x.persona_id=m.persona_id WHERE x.conversation_id=? AND m.event_id=? AND m.retired=0""",
        (cid, eid),
    ).fetchone()
    require(row, "uc_original_unavailable")
    if quote is not None:
        require(isinstance(quote, str) and original(db, cid, quote), "uc_reference_unavailable")
    if segment_id is None:
        segment_id = db.execute(
            "SELECT segment_id FROM conversation_segments WHERE conversation_id=? AND closed_at IS NULL",
            (cid,),
        ).fetchone()[0]
    origin = json.loads(row["origin_json"])
    db.execute(
        """INSERT INTO chatlog.conversation_events
        VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            eid,
            row["seq"],
            cid,
            segment_id,
            binding["endpoint_id"],
            binding["channel"],
            actor(cid, row["role"]),
            clock or origin["timestamp"],
            "platform" if clock else origin["time_source"],
            source_id,
            quote,
            kind,
        ),
    )


def record_input(db, eid, route):
    row = db.execute(
        """SELECT conversation_id FROM conversations WHERE transport_id=(
         SELECT session_id FROM chatlog.messages WHERE event_id=?)""",
        (eid,),
    ).fetchone()
    if not row:
        return
    require(route is not None, "uc_endpoint_required")
    data = endpoint(db, row[0], route.entry, route.recipient)
    require(
        not db.execute(
            "SELECT paused FROM conversation_settings WHERE conversation_id=?", (row[0],)
        ).fetchone()[0],
        "uc_paused",
    )
    record(
        db,
        eid,
        data,
        source_id=getattr(route, "source_id", None),
        clock=getattr(route, "source_clock", None),
        quote=getattr(route, "quote", None),
    )


def record_reply(db, row):
    # The last member owns the destination even when earlier inputs came from other devices.
    last = db.execute(
        """SELECT c.segment_id,e.* FROM owner_dialogue_groups g
        JOIN chatlog.conversation_events c ON c.seq=g.last_seq AND c.conversation_id=g.stream
        JOIN conversation_endpoints e ON e.endpoint_id=c.endpoint_id AND e.conversation_id=g.stream
        WHERE g.turn_id=? AND g.session_id=?""",
        (row["turn_id"], row["session_id"]),
    ).fetchone()
    if last and row["phase"] == "main":
        record(db, row["event_id"], last, segment_id=last["segment_id"])


def receipt(db, pub, state, now, proof=None):
    link = db.execute(
        """SELECT c.* FROM chatlog.messages m JOIN chatlog.conversation_events c USING(event_id)
        WHERE m.publication_id=?""",
        (pub,),
    ).fetchone()
    if not link:
        return
    result = "presented" if state == "relayed" else "unknown"
    ids, total = [], 1
    if proof is not None:
        require(link["channel"] == "qq" and type(proof) is dict, "uc_invalid_receipt")
        ids, total = proof["platform_ids"], proof["total"]
        require(
            isinstance(ids, list)
            and type(total) is int
            and 0 < total <= 1000
            and len(ids) <= total
            and all(type(x) is str and 0 < len(x) <= 200 for x in ids)
            and len(set(ids)) == len(ids)
            and (len(ids) == total) == (state == "relayed"),
            "uc_invalid_receipt",
        )
        if ids:
            require(
                not db.execute(
                    """SELECT 1 FROM conversation_receipts r,json_each(r.platform_ids) i
                WHERE r.endpoint_id=? AND i.value IN (SELECT value FROM json_each(?)) LIMIT 1""",
                    (link["endpoint_id"], encoded(ids)),
                ).fetchone(),
                "uc_duplicate_platform_receipt",
            )
        if 0 < len(ids) < total:
            result = "partial"
    elif link["channel"] == "qq":
        require(state == "unknown", "uc_receipt_required")
    db.execute(
        "INSERT INTO conversation_receipts VALUES(?,?,?,?,?,?,?)",
        (pub, link["endpoint_id"], result, len(ids) or int(state == "relayed"), total, encoded(ids), now),
    )
    db.execute(
        "INSERT INTO chatlog.conversation_changes(conversation_id,event_id,kind) VALUES(?,?,'receipt')",
        (link["conversation_id"], link["event_id"]),
    )


@dataclass(frozen=True)
class BoundRoute(Route):
    endpoint_id: str
    revision: int
    source_id: str | None = None
    source_clock: str | None = None
    quote: str | None = None

    def check(self, db, config, provider):
        data = endpoint(db, self.stream, self.entry, self.recipient)
        require(
            (data["endpoint_id"], data["revision"]) == (self.endpoint_id, self.revision),
            "uc_endpoint_changed",
        )
        return self.binding(db, config, provider)

    def duplicate(self, db, eid):
        row = db.execute(
            "SELECT endpoint_id,platform_id,source_time,quoted_id FROM chatlog.conversation_events WHERE event_id=?",
            (eid,),
        ).fetchone()
        require(
            row
            and row[0] == self.endpoint_id
            and row[1] == self.source_id
            and (self.source_clock is None or row[2] == self.source_clock)
            and row[3] == self.quote,
            "submission_conflict",
        )
