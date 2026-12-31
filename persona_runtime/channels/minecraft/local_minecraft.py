"""Owner-only Minecraft channel for the isolated workbench.

The channel has its own stable session, source windows, and rendered receipts. The paired
archive keeps the sole body of each message. PCAR's local ingress is the transport shared by
the three entries, so one owner can continue an open turn without copying chat records.
"""

from dataclasses import dataclass

from persona_runtime.persistence.archive import fingerprint
from persona_runtime.channels.local.local_relay import Relay, Route, require, settle
from persona_runtime.foundation.models import RuntimeErrorBase, identifier, timestamp
from persona_runtime.dialogue.sessions.owner_timeline import read_pair
from persona_runtime.channels.minecraft.world_link import check_id, folder_ok

CHANNEL = "minecraft"
SCHEMA = (
    """CREATE TABLE local_mc_sessions(
        session_id TEXT PRIMARY KEY,channel TEXT NOT NULL CHECK(channel='minecraft'),
        stream TEXT NOT NULL UNIQUE,archive TEXT NOT NULL,persona TEXT NOT NULL,transport_session TEXT NOT NULL,
        binding TEXT NOT NULL UNIQUE,owner TEXT NOT NULL,maid TEXT NOT NULL,world TEXT NOT NULL,
        version INTEGER NOT NULL,opened_at TEXT NOT NULL)""",
    """CREATE TABLE local_mc_inputs(
        event_id TEXT PRIMARY KEY REFERENCES local_inputs(event_id),
        session_id TEXT NOT NULL REFERENCES local_mc_sessions(session_id),epoch TEXT NOT NULL,
        screen TEXT NOT NULL,game_time INTEGER NOT NULL,actor TEXT NOT NULL,received_at TEXT NOT NULL)""",
    """CREATE INDEX local_mc_window ON local_mc_inputs(session_id,epoch,received_at)""",
    """CREATE TABLE local_mc_claims(
        publication_id TEXT PRIMARY KEY REFERENCES local_returns(publication_id),
        session_id TEXT NOT NULL REFERENCES local_mc_sessions(session_id),
        epoch TEXT NOT NULL,screen TEXT NOT NULL,controller TEXT NOT NULL,
        source_event TEXT NOT NULL REFERENCES local_mc_inputs(event_id),offered_at TEXT NOT NULL)""",
    """CREATE TABLE local_mc_painted(
        publication_id TEXT PRIMARY KEY REFERENCES local_mc_claims(publication_id),
        proof TEXT NOT NULL,frames INTEGER NOT NULL CHECK(frames>=1),
        game_time INTEGER NOT NULL,confirmed_at TEXT NOT NULL)""",
    *(
        f"""CREATE TRIGGER {table}_fixed BEFORE UPDATE ON {table}
          BEGIN SELECT RAISE(ABORT,'immutable private channel record'); END"""
        for table in ("local_mc_sessions", "local_mc_inputs", "local_mc_claims", "local_mc_painted")
    ),
)


@dataclass(frozen=True)
class MinecraftRoute(Route):
    channel: object
    epoch: str
    screen: str
    proof: int | None = None

    def check(self, db, config, provider):
        self.channel.live(self.epoch, self.screen)
        require(self.entry == CHANNEL and self.recipient == self.channel.sid, "minecraft_session_changed")
        token = self.binding(db, config, provider)
        self.channel.check_session(db)
        return token

    def record(self, db, event):
        actor = self.channel.identity["owner"]
        now = self.channel.world.observed["game_time"]
        db.execute(
            """INSERT INTO local_mc_inputs
            SELECT ?,?,?,?,?,?,received_at FROM ingress_receipts WHERE event_id=?""",
            (event, self.recipient, self.epoch, self.screen, now, actor, event),
        )
        self.source(db, event)

    def source(self, db, event):
        row = db.execute(
            """SELECT i.*,s.owner FROM local_mc_inputs i
            JOIN local_mc_sessions s USING(session_id) JOIN ingress_receipts r USING(event_id)
            WHERE i.event_id=? AND i.session_id=? AND i.received_at=r.received_at""",
            (event, self.recipient),
        ).fetchone()
        require(row and row["owner"] == row["actor"], "minecraft_source_changed")
        return row

    def claim(self, db, event, publication, now):
        self.source(db, event)
        db.execute(
            "INSERT INTO local_mc_claims VALUES(?,?,?,?,?,?,?)",
            (publication, self.recipient, self.epoch, self.screen, self.channel.controller, event, now),
        )

    def receipt(self, db, publication, state):
        row = db.execute(
            """SELECT * FROM local_mc_claims WHERE publication_id=?
            AND session_id=? AND epoch=? AND screen=? AND controller=?""",
            (publication, self.recipient, self.epoch, self.screen, self.channel.controller),
        ).fetchone()
        require(row, "minecraft_window_changed")
        if state != "relayed":
            return
        minimum=1 if self.channel.work.pair.get("live") else 2
        require(type(self.proof) is int and minimum<=self.proof<=2**31-1,"minecraft_paint_required")
        signature = fingerprint([dict(row), self.proof])
        known = db.execute(
            "SELECT proof FROM local_mc_painted WHERE publication_id=?", (publication,)
        ).fetchone()
        if known:
            require(known[0] == signature, "minecraft_paint_conflict")
        else:
            db.execute(
                "INSERT INTO local_mc_painted VALUES(?,?,?,?,?)",
                (publication, signature, self.proof, self.channel.world.observed["game_time"], timestamp()),
            )


def check_source(db, event, recipient):
    row = db.execute(
        """SELECT s.session_id FROM local_mc_inputs i JOIN local_mc_sessions s USING(session_id)
         JOIN local_inputs l USING(event_id) JOIN ingress_receipts r USING(event_id)
         WHERE i.event_id=? AND l.entry='minecraft' AND l.recipient=s.session_id AND i.actor=s.owner
         AND i.received_at=r.received_at AND s.session_id=?""",
        (event, recipient),
    ).fetchone()
    require(row, "minecraft_source_changed")


def painted(db, publication):
    r = db.execute(
        """SELECT p.frames,p.proof,c.* FROM local_mc_painted p
         JOIN local_mc_claims c USING(publication_id) JOIN local_returns r USING(publication_id)
         JOIN local_mc_inputs i ON i.event_id=c.source_event AND i.session_id=c.session_id
         JOIN local_inputs l ON l.event_id=i.event_id AND l.recipient=c.session_id
         JOIN local_mc_sessions s ON s.session_id=c.session_id AND s.owner=i.actor
         WHERE p.publication_id=? AND l.request_id=r.request_id AND r.recipient=c.session_id
         AND l.entry='minecraft' AND r.entry='minecraft'""",
        (publication,),
    ).fetchone()
    if not r:
        return False
    row = dict(r)
    proof, frames = row.pop("proof"), row.pop("frames")
    return proof == fingerprint([row, frames])


class MinecraftChannel:
    """A distinct RPC capability. No controls, arbitrary player selection or chat model API."""

    def __init__(self, work, world):
        self.work = work
        self.world = world
        self.controller = world.controller
        pair = world.pair
        self.identity = {
            "channel": CHANNEL,
            "stream": work.pair["stream"],
            "archive": work.pair["archive"],
            "persona": work.pid,
            "transport_session": work.sid,
            "binding": world.binding,
            **{k: fingerprint([world.binding, k, pair[k]]) for k in ("owner", "maid", "world")},
            "version": pair["version"],
        }
        with work.store.connection(write=True) as db:
            work.transport("desktop").check(db)
            require(
                db.execute("SELECT 1 FROM sqlite_schema WHERE name='local_mc_sessions'").fetchone(),
                "minecraft_fresh_profile_required",
            )
            if getattr(world, "public", False):
                # Each binding owns a transport. Its originals still belong to the one conversation.
                self.identity["stream"] = fingerprint([work.pair["stream"], world.binding])
                saved = db.execute("SELECT session_id FROM local_mc_sessions WHERE binding=?",
                                   (world.binding,)).fetchall()
            else:
                saved = db.execute("SELECT session_id FROM local_mc_sessions").fetchall()
            if not saved:
                require(
                    work.pair.get("conversation_id") or not db.execute("SELECT 1 FROM local_inputs LIMIT 1").fetchone(),
                    "minecraft_fresh_profile_required",
                )
                self.sid = identifier()
                db.execute(
                    "INSERT INTO local_mc_sessions VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                    (self.sid, *self.identity.values(), timestamp()),
                )
            else:
                require(len(saved) == 1, "minecraft_session_changed")
                self.sid = saved[0][0]
            self.check_session(db)
            if work.pair.get("conversation_id"):
                from persona_runtime.dialogue.unified import bind
                bind(db,work.pair["conversation_id"],CHANNEL,self.sid,self.identity["owner"])
        self.outstanding = True
        self.reconcile()

    def reconcile(self, closing=False):
        # The service pump retires only a lost, already-issued MC lease. Pending originals stay transferable.
        if not self.outstanding:
            return
        w = self.world
        window = (
            (self.controller, w.epoch, w.private_screen)
            if not closing and w.state() == "running" and w.private_mode == "private"
            else None
        )
        if self.outstanding == window:
            return
        current = None
        with self.work.store.connection(write=True) as db:
            self.check_session(db)
            rows = db.execute(
                """SELECT c.controller,c.epoch,c.screen,c.publication_id,u.id AS unit_id,u.turn_id
               FROM local_mc_claims c JOIN local_returns r USING(publication_id)
               JOIN expression_speech_publications p ON p.id=c.publication_id
               JOIN expression_speech_units u ON u.id=p.utterance_id JOIN turns t ON t.id=u.turn_id
               WHERE r.entry='minecraft' AND r.recipient=? AND c.session_id=? AND p.state='routed'
               AND r.status IN ('offered','collected') AND p.revision=r.revision
               AND u.closed_at IS NULL AND t.cancelled_at IS NULL AND t.status IN ('queued','running')""",
                (self.sid, self.sid),
            ).fetchall()
            for row in rows:
                if window == (row["controller"], row["epoch"], row["screen"]):
                    current = window
                else:
                    settle(
                        db, row["turn_id"], row["publication_id"], row["unit_id"], "unknown", timestamp()
                    )
        self.outstanding = current

    def check_session(self, db):
        row = db.execute("SELECT * FROM local_mc_sessions WHERE session_id=?", (self.sid,)).fetchone()
        require(row and all(row[k] == v for k, v in self.identity.items()), "minecraft_session_changed")

    def live(self, epoch, screen):
        w = self.world
        require(
            w.controller == self.controller
            and w.epoch == epoch
            and w.binding == self.identity["binding"]
            and w.state() == "running"
            and w.observed
            and w.observed.get("focus") is True
            and w.private_screen
            and w.private_screen == screen
            and folder_ok(w.pair),
            "minecraft_not_live",
        )

    def client(self, epoch, screen, proof=None):
        check_id(screen)
        route = MinecraftRoute(
            CHANNEL,
            self.sid,
            self.work.pair["stream"],
            self.work.pid,
            self.work.sid,
            self,
            epoch,
            screen,
            proof,
        )
        return Relay(self.work.ingress, route)

    @staticmethod
    def state(result):
        return result | {"state": "presented" if result["state"] == "relayed" else result["state"]}

    def next_request(self, client):
        # Only an explicit request by the current private screen may recover an unclaimed answer.
        with read_pair(self.work.store) as db:
            client.check(db)
            row = db.execute(
                """SELECT i.request_id FROM local_mc_inputs m
                JOIN local_inputs i ON i.event_id=m.event_id JOIN owner_dialogue_members b ON b.event_id=i.event_id
                JOIN owner_dialogue_groups g ON g.id=b.reply_group AND g.successor IS NULL
                JOIN expression_speech_units u ON u.turn_id=g.turn_id AND u.phase='main'
                JOIN expression_speech_publications p ON p.utterance_id=u.id AND p.state='pending'
                JOIN temp.chat_history_events h ON h.id=i.event_id
                WHERE m.session_id=? AND b.archive_seq=g.last_seq AND g.stream=?
                ORDER BY b.archive_seq LIMIT 1""",
                (self.sid, self.work.pair["stream"]),
            ).fetchone()
        return self.state(client.status(row[0])) if row else {"state": "none"}

    def history(self, client, scope="private", limit=12, cursor=None, version=None):
        require(
            scope in ("private", "owner") and type(limit) is int and 1 <= limit <= 30, "invalid_page_cursor"
        )
        result = self.work.history(
            cursor=cursor, limit=limit, version=version, private_window=(client.route, scope)
        )
        if result["messages"] is not None:
            keys = {
                "channel",
                "role",
                "text",
                "timestamp",
                "recorded_at",
                "transcribed",
                "contact_id",
                "state",
                "reply_channel",
                "position",
            }
            result["messages"] = [{k: v for k, v in r.items() if k in keys} for r in result["messages"]]
        return result

    def validate(self, client, request_id, publication_id, revision, lease, digest):
        # Keep a long, scrollable delivery visible only while its whole input set remains readable.
        with read_pair(self.work.store) as db:
            row = client._own(db, request_id, publication_id, revision)
            require(row["delivery"] == "routed", "local_publication_changed")
            require(
                db.execute(
                    """SELECT 1 FROM local_returns r JOIN local_mc_claims c USING(publication_id)
                WHERE r.publication_id=? AND r.status='collected' AND r.lease=? AND r.digest=?
                AND c.screen=? AND c.epoch=? AND c.controller=? AND c.session_id=? AND c.source_event=?""",
                    (
                        publication_id,
                        fingerprint([self.sid, lease]),
                        digest,
                        client.route.screen,
                        client.route.epoch,
                        self.controller,
                        self.sid,
                        row["event_id"],
                    ),
                ).fetchone(),
                "local_receipt_invalid",
            )
            outlet = client.engine.expression.outlet
            outlet.validate(db, outlet.unit(db, row["utterance_id"]))
            return {"state": "collected"}

    def rpc(self, method, args):
        require(type(args) is dict and type(method) is str, "local_operation_denied")
        data = dict(args)
        w = self.world
        w._match(data)
        epoch = data.pop("epoch")
        self.live(epoch, data.get("screen"))
        for k in ("controller", "binding"):
            data.pop(k)
        for k in ("owner", "world", "maid"):
            require(data.pop(k, None) == w.pair[k], "minecraft_not_owner")
        screen = data.pop("screen", None)
        frames = data.pop("frames", None) if method == "presented" else None
        client = self.client(epoch, screen, frames)
        if method == "history":
            scope = data.get("scope", "private")
            require((scope == "owner") == (w.private_mode == "owner"), "minecraft_view_changed")
            return self.history(client, **data)
        require(w.private_mode == "private", "minecraft_read_only")
        if method == "notice_seen" and set(data)=={"event_id"}:
            from persona_runtime.channels.minecraft.maid_contact import seen
            return seen(self.work,data["event_id"],client)
        if method == "pending" and not data:
            return self.next_request(client)
        if method == "submit":
            require(
                type(data.get("text")) is str and 1 <= len(data["text"]) <= 1024 and data["text"].strip(),
                "invalid_message",
            )
            check_id(data.get("request_id"))
            require(data["request_id"].startswith("mc-"), "invalid_request_id")
            return self.state(client.submit(**data))
        if method == "status":
            return self.state(client.status(**data))
        if method == "take":
            result = self.state(client.take(**data))
            if result["new_offer"]:
                self.outstanding = (self.controller, epoch, screen)
            return result
        if method == "validate":
            return self.validate(client, **data)
        if method in ("collected", "presented", "unknown"):
            require("state" not in data, "local_operation_denied")
            return self.state(client.confirm(**data, state="relayed" if method == "presented" else method))
        raise RuntimeErrorBase("local_operation_denied")
