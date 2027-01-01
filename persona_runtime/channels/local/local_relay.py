"""Local owner endpoints. Sender identity, transport and presentation are separate."""

import json
from dataclasses import dataclass

from persona_runtime.dialogue.sessions import owner_dialogue as dialogue
from persona_runtime.persistence.archive import encoded, fingerprint, scope
from persona_runtime.foundation.models import (
    PRIVATE_CHAT,
    RuntimeErrorBase,
    identifier,
    persona_chat_mode,
    timestamp,
)

MODE = "local-owner-v1"
LOCAL_MODEL = "winefox-offline"
LOCAL_ENDPOINT = "http://127.0.0.1:1"
MARKER = "private/local-workbench.json"
ENTRY_POINTS = ("desktop", "codex")

SCHEMA = (
    """CREATE TABLE local_inputs(
        event_id TEXT PRIMARY KEY REFERENCES events(id),
        entry TEXT NOT NULL, recipient TEXT NOT NULL, seen_before INTEGER NOT NULL,
        request_id TEXT UNIQUE, submitted_at TEXT NOT NULL)""",
    """CREATE TABLE local_returns(
        publication_id TEXT PRIMARY KEY REFERENCES expression_speech_publications(id),
        revision INTEGER NOT NULL, recipient TEXT NOT NULL, entry TEXT NOT NULL,
        request_id TEXT NOT NULL, lease TEXT UNIQUE NOT NULL,
        digest TEXT NOT NULL, status TEXT NOT NULL CHECK(status IN ('offered','collected','relayed','unknown')),
        offered_at TEXT NOT NULL,collected_at TEXT, settled_at TEXT)""",
    """CREATE TABLE local_confirmed(
        seq INTEGER PRIMARY KEY AUTOINCREMENT,publication_id TEXT UNIQUE NOT NULL REFERENCES local_returns(publication_id),
        confirmed_at TEXT NOT NULL)""",
    """CREATE TRIGGER local_input_immutable BEFORE UPDATE ON local_inputs
        BEGIN SELECT RAISE(ABORT,'immutable local input'); END""",
    """CREATE TRIGGER local_return_immutable BEFORE UPDATE ON local_returns
        WHEN OLD.status IN ('relayed','unknown') OR OLD.publication_id IS NOT NEW.publication_id
        OR OLD.revision IS NOT NEW.revision OR OLD.entry IS NOT NEW.entry OR OLD.lease IS NOT NEW.lease
        OR OLD.recipient IS NOT NEW.recipient OR OLD.request_id IS NOT NEW.request_id OR OLD.digest IS NOT NEW.digest
        BEGIN SELECT RAISE(ABORT,'sealed local return'); END""",
)


def require(ok, code="local_binding_changed"):
    if not ok:
        raise RuntimeErrorBase(code)


class OfflineDecisions:
    """In-process numeric rehearsal provider. It has no model or network client."""

    research = True
    version = "offline-1"
    audience = "owner"
    requires_reviewed_role = False

    def __init__(self):
        self.retrieval_spec = {"phases": {}}
        self.calls = 0

    async def choose(self, node, attempt, state, choices):
        result = {
            "J1": "batch",
            "J2.action": "respond",
            "J2.stance": "neutral",
            "J2.task": "closed",
            "J3": "current",
            "J6.mode": "chat",
            "J6.ending": "stop",
        }[node]
        return result, {"offline": True}

    async def reply(self, attempt, packet):
        self.calls += 1
        return "801", {"offline": True}


def offline_config(cfg, *, unified=False):
    model = cfg["model"]
    require(
        (unified or not (cfg["bot_qq"] or cfg["owner_qq"] or cfg["runtime"]["qq_persona_id"]))
        and not any(v for k, v in cfg["runtime"]["components"].items() if k != "service")
        and not cfg["organization"]["daily_enabled"]
        and not cfg["character_selector"]["enabled"]
        and not cfg["organization"]["model"]["base_url"]
        and not any(cfg.get(k) for k in ("native_web_model", "lookup_target_model", "main_reply"))
        and (model["name"], model["base_url"], model["encrypted_key"]) == (LOCAL_MODEL, LOCAL_ENDPOINT, ""),
        "local_offline_profile_required",
    )


def is_local(record):
    return record.get("mode") == MODE


def check_provider(pair,provider):
    if pair.get("live"):
        from persona_runtime.dialogue.winefox_decisions import EmbodiedDecisions
        require(isinstance(provider,EmbodiedDecisions) and provider.auth==pair["live"],"winefox_binding_changed")
    else:
        require(isinstance(provider,OfflineDecisions),"external_calls_disabled")

def installed(db):
    return bool(
        db.execute("SELECT 1 FROM main.sqlite_schema WHERE name='local_inputs' AND type='table'").fetchone()
    )


def authority(db, config, cfg, record):
    from persona_runtime.characters import profile
    from persona_runtime.dialogue.sessions import session_privacy
    from persona_runtime.persistence import transcript
    from persona_runtime.characters.character import head
    from persona_runtime.persistence.chat_record_links import id_of
    from persona_runtime.dialogue.replies.private_reply_entry import RESEARCH, retired, selected
    from persona_runtime.persistence.storage import Store

    if record.get("live"):
        from persona_runtime.providers.winefox_models import check_profile
        check_profile(config,cfg,record["live"])
    else:
        offline_config(cfg, unified=bool(record.get("conversation_id")))
    if record.get("conversation_id"):
        from persona_runtime.dialogue.unified import verify
        verify(db, record)
    pid, sid, instance = record["persona"], record["desktop"], cfg["instance_id"]
    require(
        record["enabled"]
        and is_local(record)
        and record["instance"] == instance
        and record["archive"] == id_of(db)
        and Store.current(db) == pid
        and persona_chat_mode(db, pid) == PRIVATE_CHAT
        and selected(db, instance, pid) == RESEARCH
        and not retired(db, instance)
    )
    key = scope(pid, "desktop")
    session = session_privacy._owned_session(db, cfg, pid, sid)
    state = db.execute(
        """SELECT session_id FROM session_heads WHERE persona_id=? AND user_id=?
         AND channel=? AND bot=? AND peer=?""",
        tuple(key.values()),
    ).fetchone()
    require(
        session["state"] == "active"
        and state
        and state[0] == sid
        and not transcript._lineage(db, key, sid)[1]
    )
    grant = db.execute(
        "SELECT enabled,changed_at FROM chatlog.grants WHERE session_id=?", (sid,)
    ).fetchone()
    require(not grant or grant[0], "owner_dialogue_history_disabled")
    destinations = session_privacy.recipients(config, cfg)
    if record.get("live"):
        require(set(destinations)==({"main"} if record["live"].get("desktop_only") else {"main","jev"}))
    else:
        require(set(destinations)=={"main"} and destinations["main"]=={"endpoint":LOCAL_ENDPOINT,"account":None})
    consent = session_privacy.current(db, config, cfg, pid, sid, destinations)
    require(consent["enabled"], "owner_dialogue_consent_required")
    marker = json.loads((config.paths.home / MARKER).read_bytes())
    require(marker == {"mode": MODE, "binding": fingerprint(record)})
    identity = [profile.snapshot(db, pid), head(db, pid)["id"]]
    require(fingerprint(identity) == record["identity"], "local_persona_changed")
    if (record.get("live") or {}).get("community"):
        from persona_runtime.providers.management.settings import signing_view
        # The current pair and consent were checked above. Per-task grants are
        # checked again at dispatch. A settings edit must not invalidate a receipt.
        return fingerprint([signing_view(record), tuple(grant) if grant else None,
                            transcript.TranscriptService._boundary(db, key)])
    return fingerprint(
        [
            record,
            consent["revision"],
            consent["recipient_hash"],
            tuple(grant) if grant else None,
            transcript.TranscriptService._boundary(db, key),
        ]
    )


def enable(store, config, pid, sid, *, live=None, unified=False):
    """Bootstrap a dedicated, empty offline development home exactly once."""
    from persona_runtime.characters import profile
    from persona_runtime.characters.character import head
    from persona_runtime.persistence.chat_record_links import id_of
    from persona_runtime.foundation.config import atomic_json

    cfg = config.load()
    if live is None:
        offline_config(cfg, unified=unified)
    else:
        from persona_runtime.providers.winefox_models import check_profile
        check_profile(config,cfg,live)
    marker = config.paths.home / MARKER
    with store.connection(write=True) as db:
        require(
            not installed(db)
            and not marker.exists()
            and not dialogue._record(db, pid)["revision"]
            and not db.execute("SELECT 1 FROM events LIMIT 1").fetchone()
            and not db.execute("SELECT 1 FROM chatlog.messages LIMIT 1").fetchone(),
            "local_empty_instance_required",
        )
        record = {
            "mode": MODE,
            "instance": cfg["instance_id"],
            "archive": id_of(db),
            "persona": pid,
            "desktop": sid,
            "stream": identifier(),
            "revision": 1,
            "enabled": True,
            "identity": fingerprint([profile.snapshot(db, pid), head(db, pid)["id"]]),
        }
        if unified:
            from persona_runtime.dialogue.unified import create
            create(db,record)
        if live is not None:
            record["live"]=live
        from persona_runtime.channels.minecraft.local_minecraft import SCHEMA as minecraft_schema

        for sql in (*dialogue._SCHEMA, *SCHEMA, *minecraft_schema):
            db.execute(sql)
        db.execute("INSERT INTO knowledge_control VALUES(?,?)", (dialogue.PREFIX + pid, encoded(record)))
        atomic_json(marker, {"mode": MODE, "binding": fingerprint(record)}, durable=True)
        authority(db, config, cfg, record)
        return record


@dataclass(frozen=True)
class Route:
    entry: str
    recipient: str
    stream: str
    persona: str
    session: str

    def check(self, db, config, provider):
        require(self.entry in ENTRY_POINTS)
        return self.binding(db, config, provider)

    def binding(self, db, config, provider):
        pair = dialogue._record(db, self.persona)
        check_provider(pair,provider)
        require(is_local(pair) and (pair["stream"], pair["desktop"]) == (self.stream, self.session))
        return authority(db, config, config.load(), pair)


def verify_input(db, event):
    row = db.execute("SELECT entry,recipient FROM local_inputs WHERE event_id=?", (event,)).fetchone()
    require(row, "local_source_missing")
    if row["entry"] not in (*ENTRY_POINTS,"minecraft"):
        require(db.execute("""SELECT 1 FROM chatlog.conversation_events c
            JOIN conversation_endpoints e USING(endpoint_id,conversation_id,channel)
            WHERE c.event_id=? AND c.channel=? AND e.recipient=?""",(event,row["entry"],row["recipient"])).fetchone(),
            "local_source_missing")
    if row["entry"] == "minecraft":
        from persona_runtime.channels.minecraft.local_minecraft import check_source

        check_source(db, event, row["recipient"])


def label(db, gid):
    row = db.execute(
        """SELECT i.entry,i.recipient,i.request_id,m.event_id FROM owner_dialogue_members m
      JOIN local_inputs i ON i.event_id=m.event_id WHERE m.reply_group=? ORDER BY m.archive_seq DESC LIMIT 1""",
        (gid,),
    ).fetchone()
    require(row, "local_source_missing")
    if row["entry"] == "minecraft":
        from persona_runtime.channels.minecraft.local_minecraft import check_source

        check_source(db, row["event_id"], row["recipient"])
    return row


def target(db, tid):
    if not installed(db):
        return "desktop"
    row = db.execute("SELECT id,successor FROM owner_dialogue_groups WHERE turn_id=?", (tid,)).fetchone()
    if not row:
        raise RuntimeErrorBase("local_source_missing")
    if row["successor"]:
        return "continued"
    return label(db, row["id"])["entry"]


def add_input(db, event, route):
    seen = db.execute("SELECT coalesce(max(seq),0) FROM local_confirmed").fetchone()[0]
    receipt = db.execute("SELECT request_id FROM ingress_receipts WHERE event_id=?", (event,)).fetchone()
    db.execute(
        "INSERT INTO local_inputs VALUES(?,?,?,?,?,?)",
        (
            event,
            route.entry if route else "desktop",
            route.recipient if route else "desktop",
            seen,
            receipt[0] if receipt else None,
            timestamp(),
        ),
    )
    if route and route.entry == "minecraft":
        route.record(db, event)
    from persona_runtime.dialogue.unified import record_input
    record_input(db,event,route)


def prior_endpoint(db, group, entry):
    first = label(db, group["id"])
    return first["entry"] != entry or bool(
        db.execute(
            """SELECT 1 FROM local_inputs i
        JOIN owner_dialogue_members m ON m.event_id=i.event_id WHERE m.reply_group=? AND i.entry!=? LIMIT 1""",
            (group["id"], entry),
        ).fetchone()
    )


def visible_before(db, publication, first):
    return not db.execute(
        """SELECT 1 FROM local_confirmed c WHERE c.publication_id=?
        AND c.seq>coalesce((SELECT i.seen_before FROM local_inputs i JOIN owner_dialogue_members m
        ON m.event_id=i.event_id WHERE m.archive_seq=?),-1)""",
        (publication, first),
    ).fetchone()


def result_state(db, pub):
    """A local receipt never invents a desktop fragment or a QQ identifier."""
    if not installed(db):
        return None
    row = db.execute(
        """SELECT r.status,r.entry,r.settled_at,c.seq,m.digest AS original,r.digest
            FROM local_returns r JOIN expression_speech_publications p ON p.id=r.publication_id
            AND p.revision=r.revision JOIN chatlog.messages m ON m.publication_id=p.id AND m.retired=0
            LEFT JOIN local_confirmed c ON c.publication_id=r.publication_id
            WHERE r.publication_id=?""",
        (pub,),
    ).fetchone()
    if row and row["entry"] == "minecraft" and row["status"] == "relayed":
        from persona_runtime.channels.minecraft.local_minecraft import painted

        if not painted(db, pub):
            return dict(row) | {"seq": None}
    return row


def verified(state):
    return (
        state
        and state["status"] == "relayed"
        and state["seq"] is not None
        and state["digest"] == state["original"]
    )


def local_output(db, pub):
    state = result_state(db, pub)
    if not state:
        return None
    confirmed = bool(verified(state))
    code = state["status"] if state["status"] != "relayed" or confirmed else "unknown"
    if confirmed and state["entry"] == "minecraft":
        code = "presented"
    return {
        "state": code,
        "shown": int(confirmed),
        "total": 1,
        "confirmed_at": state["settled_at"] if confirmed else None,
    }


def settle(db, tid, publication_id, unit_id, state, now, event=None, *, proof=None):
    from persona_runtime.dialogue.unified import receipt
    receipt(db,publication_id,state,now,proof)
    from persona_runtime.channels.desktop import desktop_recovery
    from persona_runtime.foundation.call_limits import finish, turn_scope
    from persona_runtime.operations.progress import record

    require((state == "relayed" and event) or (state == "unknown" and not event), "local_receipt_conflict")
    if not event:
        db.execute(
            """UPDATE turns SET status='interrupted',error_code='local_delivery_unknown',
            updated_at=? WHERE id=?""",
            (now, tid),
        )
    db.execute(
        "UPDATE local_returns SET status=?,settled_at=? WHERE publication_id=?",
        (state, now, publication_id),
    )
    db.execute(
        """UPDATE expression_speech_publications SET state=?,reason=?,canonical_event_id=?
          WHERE id=?""",
        ("complete" if event else "closed", "local_" + state, event, publication_id),
    )
    db.execute("UPDATE expression_speech_units SET closed_at=? WHERE id=?", (now, unit_id))
    record(db, tid, "persisted" if event else "interrupted")
    desktop_recovery.finish(db, tid)
    finish(
        db,
        turn_scope(db.execute("SELECT id,execution_revision FROM turns WHERE id=?", (tid,)).fetchone()),
    )


class Relay:
    """One scoped client; route is resolved by the host, never parsed from a message."""

    def __init__(self, ingress, route):
        self.ingress = ingress
        self.engine = ingress.engine
        self.store = ingress.store
        self.config = ingress.config
        self.route = route

    def check(self, db):
        return self.route.check(db, self.config, self.engine.private_reply.ordinary.providers)

    def check_read(self):
        from persona_runtime.dialogue.sessions.owner_timeline import read_pair

        with read_pair(self.store) as db:
            return self.check(db)

    def submit(self, request_id, text):
        from persona_runtime.channels.desktop.desktop_recovery import issue_intent
        from persona_runtime.dialogue.sessions.owner_timeline import read_pair
        from persona_runtime.channels.desktop.tk_notice import CONTRACT

        route = self.route
        require(
            type(request_id) is str and 1 <= len(request_id) <= 160 and request_id.strip() == request_id,
            "invalid_request_id",
        )
        with read_pair(self.store) as db:
            self.check(db)
        payload = {
            "channel": "desktop",
            "persona_id": route.persona,
            "session_id": route.session,
            "request_id": request_id,
            "text": text,
            "desktop_presentation": CONTRACT,
        }
        ticket = issue_intent(self.store, self.config, payload, activate=False)
        self.ingress.accept(payload, desktop_ticket=ticket, local_route=route)
        return self.status(request_id)

    def _locate(self, db, rid):
        token = self.check(db)
        row = db.execute(
            """SELECT i.entry,i.recipient,r.event_id,r.batch_id,r.id AS receipt_id,
          r.received_at,m.reply_group,g.authority,g.turn_id,b.state AS batch_state,b.policy_json,
          t.status,t.error_code,p.id AS pub,p.state AS delivery,p.revision,p.utterance_id
          FROM local_inputs i JOIN ingress_receipts r ON r.event_id=i.event_id
          JOIN owner_dialogue_members m ON m.event_id=i.event_id
          JOIN owner_dialogue_groups g ON g.id=m.reply_group
          LEFT JOIN input_batches b ON b.id=g.batch_id
          LEFT JOIN turns t ON t.id=g.turn_id
          LEFT JOIN expression_speech_units u ON u.turn_id=t.id AND u.phase='main'
          LEFT JOIN expression_speech_publications p ON p.utterance_id=u.id
          WHERE i.request_id=? AND g.stream=? AND g.persona_id=? AND g.session_id=? AND g.successor IS NULL""",
            (rid, self.route.stream, self.route.persona, self.route.session),
        ).fetchone()
        require(
            row and (row["entry"], row["recipient"]) == (self.route.entry, self.route.recipient),
            "local_request_unavailable",
        )
        require(row["authority"] == token, "local_authority_changed")
        require(
            db.execute("SELECT 1 FROM temp.chat_history_events WHERE id=?", (row["event_id"],)).fetchone(),
            "local_request_unavailable",
        )
        if self.route.entry == "minecraft":
            self.route.source(db, row["event_id"])
        dest = label(db, row["reply_group"])
        return row, dest

    def status(self, request_id):
        from persona_runtime.dialogue.sessions.owner_timeline import read_pair

        with read_pair(self.store) as db:
            row, dest = self._locate(db, request_id)
            latest = dest["event_id"] == row["event_id"]
            result = {
                "request_id": request_id,
                "entry": row["entry"],
                "reply_to": dest["entry"],
                "latest": latest,
                **{k: row[k] for k in ("receipt_id", "received_at", "event_id", "batch_id", "turn_id")},
            }
            state = row["delivery"] or row["status"] or row["batch_state"]
            if row["batch_state"] == "interrupted_buffer" and json.loads(row["policy_json"]).get(
                "manual_confirmation"
            ):
                state = "awaiting_confirmation"
            if row["pub"]:
                local = result_state(db, row["pub"])
                if local:
                    state = local["status"]
                    if state == "relayed" and not verified(local):
                        state = "unknown"
                if latest and row["delivery"] == "pending":
                    result.update(publication_id=row["pub"], revision=row["revision"])
            if not latest:
                state = "continued"
            return result | {"state": state}

    def _own(self, db, rid, publication_id, revision):
        row, dest = self._locate(db, rid)
        require(
            (self.route.entry != "desktop" or db.execute(
                "SELECT 1 FROM conversations WHERE conversation_id=?", (self.route.stream,)).fetchone())
            and dest["event_id"] == row["event_id"]
            and (dest["entry"], dest["recipient"]) == (self.route.entry, self.route.recipient),
            "local_not_recipient",
        )
        require(
            type(revision) is int
            and row["pub"]
            and (row["pub"], row["revision"]) == (publication_id, revision),
            "local_publication_changed",
        )
        return row

    def take(self, request_id, publication_id, revision, lease):
        """A lease is chosen by the client before transport. A lost response is never auto-replayed."""
        require(type(lease) is str and 16 <= len(lease) <= 128, "local_lease_invalid")
        with self.store.connection(write=True) as db:
            row = self._own(db, request_id, publication_id, revision)
            known = result_state(db, publication_id)
            if known:
                return {"state": known["status"], "new_offer": False}
            require(
                row["delivery"] == "pending" and row["status"] in ("running", "queued"),
                "local_publication_changed",
            )
            unit = self.engine.expression.outlet.unit(db, row["utterance_id"])
            self.engine.expression.outlet.validate(db, unit)
            original = db.execute(
                """SELECT text,digest FROM temp.chat_history_events WHERE publication_id=?
                    AND turn_id=? AND role='persona'""",
                (publication_id, row["turn_id"]),
            ).fetchone()
            require(
                original and fingerprint(original[0]) == original[1] and original[0] == unit["body"],
                "local_original_unavailable",
            )
            now = timestamp()
            key = fingerprint([self.route.recipient, lease])
            require(
                not db.execute("SELECT 1 FROM local_returns WHERE lease=?", (key,)).fetchone(),
                "local_lease_reused",
            )
            db.execute(
                """INSERT INTO local_returns VALUES(?,?,?,?,?,?,?,'offered',?,NULL,NULL)""",
                (
                    publication_id,
                    revision,
                    self.route.recipient,
                    self.route.entry,
                    request_id,
                    key,
                    original[1],
                    now,
                ),
            )
            if self.route.entry == "minecraft":
                self.route.claim(db, row["event_id"], publication_id, now)
            items = db.execute(
                """SELECT id,state FROM expression_speech_items
              WHERE publication_id=? AND revision=?""",
                (publication_id, revision),
            ).fetchall()
            require(items and all(i["state"] == "pending" for i in items), "local_publication_changed")
            db.execute(
                """UPDATE expression_speech_items SET state='routed',lease_id=?||'.'||ordinal,
                    presenter_id=?,offered_at=? WHERE publication_id=? AND revision=?""",
                (key, self.route.entry, now, publication_id, revision),
            )
            db.execute(
                "UPDATE expression_speech_publications SET state='routed' WHERE id=?", (publication_id,)
            )
            return {
                "state": "offered",
                "new_offer": True,
                "text": original[0],
                "digest": original[1],
                "publication_id": publication_id,
                "revision": revision,
            }

    def confirm(self, request_id, publication_id, revision, lease, digest, state, *, proof=None):
        from persona_runtime.learning.expression_utterance_publication import project_notice

        require(state in ("collected", "relayed", "unknown"), "local_receipt_invalid")
        with self.store.connection(write=True) as db:
            row = self._own(db, request_id, publication_id, revision)
            receipt = db.execute(
                "SELECT * FROM local_returns WHERE publication_id=?", (publication_id,)
            ).fetchone()
            require(
                receipt
                and receipt["lease"] == fingerprint([self.route.recipient, lease])
                and receipt["digest"] == digest
                and receipt["request_id"] == request_id,
                "local_receipt_invalid",
            )
            if self.route.entry == "minecraft":
                self.route.receipt(db, publication_id, state)
            if (self.route.entry=="minecraft" and self.route.channel.work.pair.get("live")
                and receipt["status"]=="offered" and state=="relayed"):
                db.execute("UPDATE local_returns SET status='collected',collected_at=? WHERE publication_id=?",
                    (timestamp(),publication_id))
                receipt=dict(receipt)|{"status":"collected"}
            if receipt["status"] == state or (receipt["status"] == "relayed" and state == "collected"):
                return {"state": receipt["status"], "already_applied": True}
            require(
                state
                in {"offered": ("collected", "unknown"), "collected": ("relayed", "unknown")}.get(
                    receipt["status"], ()
                ),
                "local_receipt_conflict",
            )
            outlet = self.engine.expression.outlet
            unit = outlet.unit(db, row["utterance_id"])
            require(row["delivery"] == "routed" and not unit["cancelled_at"], "local_publication_changed")
            now = timestamp()
            if state == "collected":
                db.execute(
                    "UPDATE local_returns SET status=?,collected_at=? WHERE publication_id=?",
                    (state, now, publication_id),
                )
            else:
                tid = row["turn_id"]
                event = None
                if state == "relayed":
                    outlet.validate(db, unit)
                    msg = db.execute(
                        """SELECT id,text,digest FROM temp.chat_history_events
                         WHERE publication_id=? AND turn_id=? AND role='persona'""",
                        (publication_id, tid),
                    ).fetchone()
                    require(
                        msg and msg["digest"] == digest == fingerprint(msg["text"]),
                        "local_original_unavailable",
                    )
                    event = project_notice(db, unit, msg["text"], True, message_event=msg["id"])
                    db.execute(
                        "INSERT INTO local_confirmed(publication_id,confirmed_at) VALUES(?,?)",
                        (publication_id, now),
                    )
                settle(db, tid, publication_id, unit["id"], state, now, event, proof=proof)
            return {"state": state, "already_applied": False}
