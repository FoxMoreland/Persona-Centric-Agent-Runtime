"""Host-side entrance adapters. Only the host constructs an authenticated endpoint."""

from dataclasses import replace
from datetime import datetime

from persona_runtime.dialogue import unified
from persona_runtime.persistence.archive import encoded, fingerprint
from persona_runtime.channels.local.local_relay import Relay, require
from persona_runtime.dialogue.message_origin import binding, source_time
from persona_runtime.foundation.models import LOCAL_USER_ID, identifier, timestamp
from persona_runtime.dialogue.sessions.owner_timeline import read_pair


class Endpoint:
    def __init__(self, work, data):
        self.work = work
        self.cid = work.pair["conversation_id"]
        require(data["conversation_id"] == self.cid)
        self.route = unified.BoundRoute(
            data["channel"],
            data["recipient"],
            self.cid,
            work.pid,
            work.sid,
            data["endpoint_id"],
            data["revision"],
        )
        self.client = Relay(work.ingress, self.route)
        self.bound_at = data["bound_at"]

    def check(self, db):
        return self.client.check(db)

    def check_read(self):
        return self.client.check_read()

    def _key(self, request_id):
        require(
            type(request_id) is str and 0 < len(request_id) <= 160 and request_id.strip() == request_id,
            "invalid_request_id",
        )
        return "uc-" + fingerprint([self.route.endpoint_id, request_id])

    def submit(self, request_id, text, quote=None):
        require(self.route.entry != "qq", "uc_private_owner_required")
        return self._submit(request_id, text, quote)

    def _submit(self, request_id, text, quote=None, *, clock=None):
        require(isinstance(text, str) and text.strip() and len(text) <= 24000, "invalid_message")
        relay = Relay(
            self.work.ingress, replace(self.route, source_id=request_id, source_clock=clock, quote=quote)
        )
        result = relay.submit(self._key(request_id), text)
        return result | {"request_id": request_id}

    def status(self, request_id):
        result = self.client.status(self._key(request_id))
        if result.get("state") == "unknown":
            with read_pair(self.work.store) as db:
                r = db.execute(
                    """SELECT result FROM conversation_receipts c JOIN chatlog.messages m USING(publication_id)
                    WHERE m.turn_id=? AND c.endpoint_id=?""",
                    (result["turn_id"], self.route.endpoint_id),
                ).fetchone()
                if r:
                    result["state"] = r[0]
        return result | {"request_id": request_id}

    def pending(self):
        with read_pair(self.work.store) as db:
            self.client.check(db)
            item = db.execute(
                """SELECT c.platform_id FROM owner_dialogue_groups g
                JOIN chatlog.conversation_events c ON c.seq=g.last_seq AND c.conversation_id=g.stream
                JOIN expression_speech_units u ON u.turn_id=g.turn_id AND u.phase='main'
                JOIN expression_speech_publications p ON p.utterance_id=u.id AND p.state='pending'
                JOIN temp.chat_history_events h ON h.id=c.event_id
                WHERE g.stream=? AND g.successor IS NULL AND c.endpoint_id=?
                ORDER BY g.last_seq LIMIT 1""",
                (self.cid, self.route.endpoint_id),
            ).fetchone()
        return self.status(item[0]) if item else {"state": "none"}

    def take(self, request_id, publication_id, revision, lease):
        return self.client.take(self._key(request_id), publication_id, revision, lease)

    def confirm(self, request_id, publication_id, revision, lease, digest, state, *, proof=None):
        return self.client.confirm(
            self._key(request_id), publication_id, revision, lease, digest, state, proof=proof
        )

    def disconnect(self):
        with self.work.store.connection(write=True) as db:
            self.client.check(db)
            db.execute(
                "UPDATE conversation_endpoints SET enabled=0,revision=revision+1 WHERE endpoint_id=?",
                (self.route.endpoint_id,),
            )


class PrivateText(Endpoint):
    """QQ private text adapter. No network, account login, protocol probes or history mirroring."""

    def __init__(self, work, bot, peer):
        require(
            all(type(x) is str and 0 < len(x) <= 100 for x in (bot, peer)) and bot != peer,
            "uc_private_pair",
        )
        self.bot, self.peer = bot, peer
        cid = work.pair["conversation_id"]
        with work.store.connection(write=True) as db:
            work.transport("desktop").check(db)
            data = unified.bind(
                db, cid, "qq", fingerprint([bot, peer]), fingerprint([bot, peer, work.pair["owner_id"]])
            )
        super().__init__(work, data)

    def receive(
        self, *, bot, sender, platform_id, platform_time, text, quote=None, offline=False, kind="private"
    ):
        require(kind == "private" and (bot, sender) == (self.bot, self.peer), "uc_private_owner_required")
        require(
            type(offline) is bool and type(text) is str and text.strip() and len(text) <= 24000,
            "invalid_message",
        )
        self._key(platform_id)
        clock = source_time(str(platform_time))
        require(
            clock and datetime.fromisoformat(clock) >= datetime.fromisoformat(self.bound_at),
            "uc_before_binding",
        )
        with read_pair(self.work.store) as db:
            self.client.check(db)
            known = self._known(db, platform_id, text, clock, quote)
            if known:
                return known
        if offline:
            return self._archive(platform_id, text, clock, quote)
        return self._submit(platform_id, text, quote, clock=clock)

    def _known(self, db, mid, text, clock, quote):
        row = db.execute(
            """SELECT c.event_id,c.source_time,c.quoted_id,m.digest,c.kind,m.retired FROM
            chatlog.conversation_events c JOIN chatlog.messages m USING(event_id)
            WHERE c.endpoint_id=? AND c.platform_id=?""",
            (self.route.endpoint_id, mid),
        ).fetchone()
        if row:
            require(
                row[1] == clock and row[2] == quote and (row[5] or row[3] == fingerprint(text)),
                "submission_conflict",
            )
            return {"event_id": row[0], "state": "duplicate", "mode": row["kind"], "request_id": mid}

    def _archive(self, mid, text, clock, quote):
        from persona_runtime.persistence.chat_record_ingest import MESSAGE_FIELDS
        from persona_runtime.persistence.chat_record_metadata import decorate

        with self.work.store.connection(write=True) as db:
            self.client.check(db)
            known = self._known(db, mid, text, clock, quote)
            if known:
                return known
            data = unified.endpoint(db, self.cid, self.route.entry, self.route.recipient)
            now = timestamp()
            sid = "offline." + data["endpoint_id"]
            scope = {
                "persona_id": self.work.pid,
                "user_id": LOCAL_USER_ID,
                "channel": "qq",
                "bot": self.bot,
                "peer": self.peer,
            }
            db.execute(
                """INSERT OR IGNORE INTO chatlog.sessions
                VALUES(?,?,?,?,?,?,'active',?,NULL,NULL,NULL)""",
                (sid, *scope.values(), now),
            )
            eid = "offline." + fingerprint([data["endpoint_id"], mid])
            origin = binding(scope, "user", ("platform", clock))
            row = dict(
                scope,
                event_id=eid,
                session_id=sid,
                turn_id=None,
                turn_created=None,
                event_seq=0,
                event_created=now,
                member_order=None,
                role="user",
                phase="input",
                publication_id=None,
                recorded_at=now,
                platform_id=mid,
                platform_time=clock,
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
            unified.record(db, eid, data, source_id=mid, clock=clock, quote=quote, kind="offline")
            return {"event_id": eid, "state": "archived", "request_id": mid}

    def resolve(self, platform_id):
        with read_pair(self.work.store) as db:
            self.client.check(db)
            row = db.execute(
                """SELECT event_id FROM chatlog.conversation_events WHERE endpoint_id=? AND platform_id=?
                UNION ALL SELECT m.event_id FROM conversation_receipts r JOIN chatlog.messages m USING(publication_id)
                WHERE r.endpoint_id=? AND r.result='presented' AND EXISTS(
                    SELECT 1 FROM json_each(r.platform_ids) WHERE value=?)""",
                (self.route.endpoint_id, platform_id, self.route.endpoint_id, platform_id),
            ).fetchall()
            require(
                len(row) == 1 and unified.original(db, self.cid, row[0][0]), "uc_reference_unavailable"
            )
            return row[0][0]

    def delivered(self, *, platform_ids, total, **proof):
        require(
            type(platform_ids) is list
            and type(total) is int
            and total > 0
            and len(platform_ids) <= total
            and all(type(v) is str and v for v in platform_ids)
            and len(set(platform_ids)) == len(platform_ids),
            "uc_invalid_receipt",
        )
        state = "relayed" if len(platform_ids) == total else "unknown"
        with read_pair(self.work.store) as db:
            prior = db.execute(
                "SELECT total,platform_ids FROM conversation_receipts WHERE publication_id=? AND endpoint_id=?",
                (proof["publication_id"], self.route.endpoint_id),
            ).fetchone()
        if prior:
            require(tuple(prior) == (total, encoded(platform_ids)), "uc_receipt_changed")
        else:
            self.confirm(**proof, state="collected")
        self.confirm(**proof, state=state, proof={"platform_ids": platform_ids, "total": total})
        return self.status(proof["request_id"])


class Conversation:
    def __init__(self, work):
        self.work = work
        self.id = work.pair["conversation_id"]
        self.recall = None

    def device(self, channel, recipient=None):
        require(channel in ("desktop", "codex"), "uc_endpoint_unavailable")
        with read_pair(self.work.store) as db:
            self.work.transport("desktop").check(db)
            return Endpoint(self.work, unified.endpoint(db, self.id, channel, recipient or channel))

    def pair(self, channel, recipient, subject):
        require(channel not in ("qq", "minecraft", "deepseek"), "uc_native_adapter_required")
        with self.work.store.connection(write=True) as db:
            self.work.transport("desktop").check(db)
            return Endpoint(self.work, unified.bind(db, self.id, channel, recipient, subject))

    def private_text(self, bot, peer):
        return PrivateText(self.work, bot, peer)

    def new_segment(self):
        with self.work.store.connection(write=True) as db:
            self.work.transport("desktop").check(db)
            return unified.segment(db, self.id)

    def page(self, **options):
        from persona_runtime.dialogue.sessions.conversation_timeline import page

        return page(self, **options)

    def withdraw(self, event_id):
        with self.work.store.connection(write=True) as db:
            self.work.transport("desktop").check(db)
            require(unified.original(db, self.id, event_id), "uc_original_unavailable")
            db.execute("INSERT INTO chatlog.withdrawals VALUES(?,?)", (event_id, timestamp()))

    def correct(self, event_id, text):
        """Append an owner correction. It changes future recall without issuing an instruction."""
        from persona_runtime.persistence.chat_record_ingest import MESSAGE_FIELDS
        from persona_runtime.persistence.chat_record_metadata import decorate

        require(type(text) is str and text.strip() and len(text) <= 24000, "invalid_message")
        with self.work.store.connection(write=True) as db:
            self.work.transport("desktop").check(db)
            old = unified.original(db, self.id, event_id)
            require(old and old["role"] == "user", "uc_original_unavailable")
            data = unified.endpoint(db, self.id, "desktop", "desktop")
            now = timestamp()
            eid = "correction." + identifier()
            scope = {
                "persona_id": self.work.pid,
                "user_id": LOCAL_USER_ID,
                "channel": "desktop",
                "bot": "",
                "peer": "",
            }
            origin = binding(scope, "user", ("received", now))
            row = dict(
                scope,
                event_id=eid,
                session_id=self.work.sid,
                turn_id=None,
                turn_created=None,
                event_seq=0,
                event_created=now,
                member_order=None,
                role="user",
                phase="input",
                publication_id=None,
                recorded_at=now,
                platform_id=None,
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
            unified.record(db, eid, data, quote=event_id, kind="correction")
            db.execute("INSERT INTO chatlog.withdrawals VALUES(?,?)", (event_id, now))
            return eid

    def remember(self, kind, text, events):
        require(
            kind in ("fact", "summary", "experience")
            and type(text) is str
            and text.strip()
            and 1 <= len(events) <= 100,
            "uc_memory_invalid",
        )
        with self.work.store.connection(write=True) as db:
            self.work.transport("desktop").check(db)
            memory = identifier()
            db.execute(
                "INSERT INTO chatlog.conversation_memories VALUES(?,?,?,?,?)",
                (memory, self.id, kind, text, timestamp()),
            )
            for eid in dict.fromkeys(events):
                original = unified.original(db, self.id, eid)
                require(original, "uc_original_unavailable")
                db.execute(
                    "INSERT INTO chatlog.conversation_sources VALUES(?,?,?)",
                    (memory, eid, original["digest"]),
                )
            return memory

    def memories(self, events):
        with read_pair(self.work.store) as db:
            self.work.transport("desktop").check(db)
            return memories(db, self.id, events)


def memories(db, cid, events):
    found = []
    for row in db.execute(
        """SELECT * FROM chatlog.conversation_memories m WHERE conversation_id=? AND m.id IN
            (SELECT memory_id FROM chatlog.conversation_sources WHERE event_id IN (SELECT value FROM json_each(?)))
            ORDER BY created_at DESC LIMIT 6""",
        (cid, encoded(list(events))),
    ):
        sources = db.execute(
            "SELECT event_id,digest FROM chatlog.conversation_sources WHERE memory_id=?", (row["id"],)
        ).fetchall()
        if all((o := unified.original(db, cid, s[0])) and o["digest"] == s[1] for s in sources):
            found.append(dict(row) | {"sources": [s[0] for s in sources]})
    return found
