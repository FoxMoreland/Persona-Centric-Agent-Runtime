"""Owner-only dialogue. Pair grants and answer ownership are local to one runtime.

Only immutable addresses and delivery coordination live in main. Every body used
for a reply must be read back from the paired transcript in the same snapshot.
"""

import json

from persona_runtime.persistence.archive import encoded, fingerprint, scope
from persona_runtime.foundation.models import (
    PRIVATE_CHAT,
    RuntimeErrorBase,
    identifier,
    persona_chat_mode,
    timestamp,
)

KEY = "owner_dialogue_v1"
PREFIX = "owner.dialogue.v1."
CONTINUED = "owner_reply_continued"

# Installed transactionally by the local, admin-only pairing operation. No DDL on
# existing unpaired stores. An address belongs to one source and at most one reply.
_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS owner_dialogue_groups (
        id TEXT PRIMARY KEY,
        stream TEXT NOT NULL, authority TEXT NOT NULL, identity_hash TEXT NOT NULL,
        persona_id TEXT NOT NULL REFERENCES personas(id) ON DELETE CASCADE,
        session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
        channel TEXT NOT NULL CHECK(channel IN ('desktop','qq')),
        batch_id TEXT UNIQUE REFERENCES input_batches(id) ON DELETE CASCADE,
        turn_id TEXT UNIQUE REFERENCES turns(id) ON DELETE CASCADE,
        first_seq INTEGER NOT NULL, last_seq INTEGER NOT NULL,
        visible_before INTEGER NOT NULL, turn_before INTEGER NOT NULL,
        member_count INTEGER NOT NULL CHECK(member_count>0), combine INTEGER NOT NULL,
        successor TEXT, transferred_at TEXT)""",
    """CREATE INDEX IF NOT EXISTS owner_dialogue_latest
        ON owner_dialogue_groups(stream,last_seq DESC)""",
    """CREATE TABLE IF NOT EXISTS owner_dialogue_members (
        event_id TEXT PRIMARY KEY REFERENCES events(id) ON DELETE CASCADE,
        source_group TEXT NOT NULL REFERENCES owner_dialogue_groups(id) ON DELETE CASCADE,
        reply_group TEXT NOT NULL REFERENCES owner_dialogue_groups(id) ON DELETE CASCADE,
        archive_seq INTEGER NOT NULL, digest TEXT NOT NULL, origin_hash TEXT NOT NULL)""",
    """CREATE INDEX IF NOT EXISTS owner_dialogue_reply
        ON owner_dialogue_members(reply_group, archive_seq)""",
    # The existing message_links table promises same-session edges. Keep its
    # integrity rule intact and attach only typed, witnessed owner links here.
    """CREATE TABLE IF NOT EXISTS chatlog.owner_dialogue_links (
        event_id TEXT NOT NULL REFERENCES messages(event_id) ON DELETE CASCADE,
        parent_id TEXT NOT NULL REFERENCES messages(event_id) ON DELETE CASCADE,
        kind TEXT NOT NULL CHECK(kind IN ('decision_source','verified_quote')),
        digest TEXT NOT NULL,stream TEXT NOT NULL,authority TEXT NOT NULL,
        PRIMARY KEY(event_id,parent_id,kind))""",
    """CREATE INDEX IF NOT EXISTS chatlog.owner_dialogue_parents ON owner_dialogue_links(parent_id)""",
    """CREATE TRIGGER IF NOT EXISTS chatlog.owner_dialogue_clear AFTER UPDATE OF retired
        ON messages WHEN NEW.retired=1 BEGIN
        DELETE FROM owner_dialogue_links WHERE event_id=NEW.event_id OR parent_id=NEW.event_id;
        END""",
)


def _require(ok, reason="owner_dialogue_binding_changed"):
    if not ok:
        raise RuntimeErrorBase(reason)


def _record(db, pid):
    row = db.execute("SELECT value FROM knowledge_control WHERE key=?", (PREFIX + pid,)).fetchone()
    return json.loads(row[0]) if row else {"enabled": False, "revision": 0}


def _state(record):
    return {key: record[key] for key in ("enabled", "revision", "desktop", "qq") if key in record}


def status(store, config, persona_id):
    with store.connection() as db:
        _require(store.current(db) == persona_id)
        return _state(_record(db, persona_id))


def keeps_desktop_open(db, row):
    """An idle close would silently break the two session-specific permissions."""
    if row["channel"] != "desktop":
        return False
    pair = _record(db, row["persona_id"])
    return pair["enabled"] and pair["desktop"] == row["session_id"]


def _identity(db, cfg, pid, desktop, qq):
    from persona_runtime.persistence.chat_record_links import id_of

    return {
        "instance": cfg["instance_id"],
        "archive": id_of(db),
        "persona": pid,
        "desktop": desktop,
        "qq": qq,
        "bot": cfg["bot_qq"],
        "peer": cfg["owner_qq"],
    }


def endpoints(record):
    pid = record["persona"]
    if record.get("mode") == "local-owner-v1":
        return {record["desktop"]: scope(pid, "desktop")}
    return {
        record["desktop"]: scope(pid, "desktop"),
        record["qq"]: scope(pid, "qq", record["bot"], record["peer"]),
    }


def authority(db, config, cfg, record, *, destinations=None):
    from persona_runtime import main_reply
    from persona_runtime.dialogue.sessions import session_privacy
    from persona_runtime.persistence import transcript
    from persona_runtime.dialogue.replies.private_reply_entry import RESEARCH, retired, selected
    from persona_runtime.channels.qq.qq_native_reply import full_local_audience
    from persona_runtime.persistence.storage import Store

    pid = record["persona"]
    from persona_runtime.channels.local import local_relay

    if local_relay.is_local(record):
        return local_relay.authority(db, config, cfg, record)
    expected = _identity(db, cfg, pid, record["desktop"], record["qq"])
    _require(record["enabled"] and all(record[k] == v for k, v in expected.items()))
    _require(
        Store.current(db) == pid
        and persona_chat_mode(db, pid) == PRIVATE_CHAT
        and selected(db, cfg["instance_id"], pid) == RESEARCH
        and not retired(db, cfg["instance_id"])
    )
    _require(
        full_local_audience(config.paths, cfg, pid, record["qq"]) == "owner",
        "owner_dialogue_owner_required",
    )
    if destinations is None:
        destinations = session_privacy.recipients(config, cfg)
    writer = main_reply.admit(config, cfg, RESEARCH)
    grants = {}
    for sid, key in endpoints(record).items():
        row = session_privacy._owned_session(db, cfg, pid, sid)
        _require(row["state"] == "active" and all(row[k] == v for k, v in key.items()))
        head = db.execute(
            """SELECT session_id FROM session_heads
            WHERE persona_id=? AND user_id=? AND channel=? AND bot=? AND peer=?""",
            tuple(key.values()),
        ).fetchone()
        _require(head and head[0] == sid and not transcript._lineage(db, key, sid)[1])
        history = db.execute(
            "SELECT enabled,changed_at FROM chatlog.grants WHERE session_id=?", (sid,)
        ).fetchone()
        _require(not history or history[0], "owner_dialogue_history_disabled")
        grant = session_privacy.current(db, config, cfg, pid, sid, destinations)
        _require(grant["enabled"], "owner_dialogue_consent_required")
        extra = session_privacy.writer_consent(db, config, cfg, pid, sid, writer) if writer else None
        _require(not writer or extra["enabled"], "main_reply_session_authorization_required")
        grants[sid] = (
            grant["recipient_hash"],
            grant["revision"],
            extra,
            list(history) if history else None,
            transcript.TranscriptService._boundary(db, key),
        )
    _require(
        len(grants) == 2 and len({g[0] for g in grants.values()}) == 1, "owner_dialogue_recipient_mismatch"
    )
    return fingerprint([record, grants])


def configure(store, config, persona_id, desktop, qq, enabled, expected_revision, operation_id):
    """One explicit pair per persona. No historic import and no per-message grants."""
    from persona_runtime.persistence import chat_record_store
    from persona_runtime.foundation.models import require_text
    from persona_runtime.private_personas import guard_acceptance_write

    for value in (persona_id, desktop, qq, operation_id):
        require_text(value, "id")
        _require(len(value) <= 200, "invalid_owner_dialogue_id")
    _require(
        type(enabled) is bool
        and type(expected_revision) is int
        and expected_revision >= 0
        and desktop != qq,
        "invalid_owner_dialogue_operation",
    )
    guard_acceptance_write(store, persona_id)
    request = fingerprint([persona_id, desktop, qq, enabled, expected_revision])
    with store.connection(write=True) as db:
        _require(store.current(db) == persona_id)
        chat_record_store.ready(db)
        old = _record(db, persona_id)
        _require(not old.get("mode"), "local_offline_profile_required")
        if operation_id == old.get("operation"):
            _require(request == old["request"], "submission_conflict")
            return _state(old)
        _require(old["revision"] == expected_revision, "version_conflict")
        record = {
            "enabled": enabled,
            "revision": expected_revision + 1,
            "operation": operation_id,
            "request": request,
        }
        if enabled:
            cfg = config.load()
            identity = _identity(db, cfg, persona_id, desktop, qq)
            # Re-saving an unchanged pairing must not fork its history.
            retained = old.get("enabled") and all(old[k] == v for k, v in identity.items())
            record.update(identity, stream=old["stream"] if retained else identifier())
            authority(db, config, cfg, record)
            for statement in _SCHEMA:
                db.execute(statement)
        else:
            _require((desktop, qq) == (old.get("desktop"), old.get("qq")))
        db.execute(
            "INSERT OR REPLACE INTO knowledge_control(key,value) VALUES(?,?)",
            (PREFIX + persona_id, encoded(record)),
        )
        return _state(record)


def stamp(db, config, cfg, pid, sid, channel, route, provider):
    """Freeze a non-secret capability digest, never caller-provided channel metadata."""
    from persona_runtime.dialogue.replies.private_reply_entry import RESEARCH

    record = _record(db, pid)
    if record.get("mode"):
        from persona_runtime.channels.local.local_relay import check_provider
        check_provider(record,provider)
        _require(record.get(channel)==sid and channel=="desktop","local_binding_changed")
    if not record["enabled"] or record.get(channel) != sid:
        return None
    _require(
        route == RESEARCH and getattr(provider, "audience", None) == "owner",
        "owner_dialogue_owner_required",
    )
    return authority(db, config, cfg, record)


def marked(turn):
    return json.loads(dict(turn).get("context_policy_snapshot") or "{}").get(KEY)


def _pending(db, engine, group):
    """The common write lock arbitrates with SpeechPublication.offer."""
    from persona_runtime.channels.desktop import desktop_recovery
    from persona_runtime.foundation.call_limits import finish, turn_scope
    from persona_runtime.dialogue.replies.ordinary_reply import unconfirmed_dispatch
    from persona_runtime.operations.progress import record

    tid = group["turn_id"]
    now = timestamp()
    if tid is None:
        return bool(
            db.execute(
                """UPDATE input_batches
            SET state='cancelled',seal_reason=?,revision=revision+1,updated_at=?
            WHERE id=? AND state IN ('collecting','sealed_waiting_capacity')""",
                (CONTINUED, now, group["batch_id"]),
            ).rowcount
        )
    row = db.execute("SELECT * FROM turns WHERE id=?", (tid,)).fetchone()
    if not row or row["cancelled_at"] or row["status"] not in ("queued", "running"):
        return False
    if unconfirmed_dispatch(db, tid):
        return False
    # A confirmation, started lookup, leased bubble or earlier delivery belongs to
    # its original destination. Do not resend it, including after a lost receipt.
    if db.execute(
        """SELECT 1 FROM private_lookup_calls WHERE turn_id=?
        UNION ALL SELECT 1 FROM private_lookup_intents WHERE turn_id=? AND state='waiting'
        UNION ALL SELECT 1 FROM expression_speech_units u
          LEFT JOIN expression_speech_publications p ON p.utterance_id=u.id
          LEFT JOIN expression_speech_items i ON i.publication_id=p.id
          WHERE u.turn_id=? AND (u.phase!='main' OR p.id IS NULL OR p.state!='pending'
               OR i.lease_id IS NOT NULL OR i.receipt_id IS NOT NULL OR i.state!='pending'
               OR EXISTS(SELECT 1 FROM expression_speech_receipts r WHERE r.fragment_id=i.id))
        LIMIT 1""",
        (tid, tid, tid),
    ).fetchone():
        return False
    db.execute(
        """UPDATE turns SET cancelled_at=?,status='interrupted',error_code=?,updated_at=?
                  WHERE id=?""",
        (now, CONTINUED, now, tid),
    )
    units = db.execute("SELECT * FROM expression_speech_units WHERE turn_id=?", (tid,)).fetchall()
    for unit in units:
        pub = db.execute(
            "SELECT * FROM expression_speech_publications WHERE utterance_id=?", (unit["id"],)
        ).fetchone()
        engine.scene_publication.publisher._stop(db, dict(unit), pub, CONTINUED)
    desktop_recovery.finish(db, tid)
    finish(db, turn_scope(row))
    record(db, tid, "cancelled")
    return True


def _continue_unanswered(db, engine, binding, token, identity, channel, seq, gid, size, entry):
    """At a switch, include adjacent unclaimed batches up to the first delivery boundary."""
    candidates = db.execute(
        """SELECT * FROM owner_dialogue_groups
        WHERE stream=? AND successor IS NULL AND last_seq<?
        ORDER BY last_seq DESC LIMIT 19""",
        (binding["stream"], seq),
    ).fetchall()
    if not candidates:
        return
    # A follow-up in the new window can arrive after its first joint draft was
    # prepared. Preserve native batching for conversations which never switched.
    if binding.get("mode"):
        from persona_runtime.channels.local.local_relay import prior_endpoint

        if not binding.get("live") and not binding.get("conversation_id") and not prior_endpoint(db, candidates[0], entry):
            return
    elif (
        candidates[0]["channel"] == channel
        and not db.execute(
            """SELECT 1
            FROM owner_dialogue_members m JOIN owner_dialogue_groups g ON g.id=m.source_group
            WHERE m.reply_group=? AND g.channel<>? LIMIT 1""",
            (candidates[0]["id"], channel),
        ).fetchone()
    ):
        return
    count = 1
    first = seq
    def assignments(group_id):
        row = db.execute("""SELECT b.policy_json FROM input_batches b JOIN owner_dialogue_groups g
                           ON g.batch_id=b.id WHERE g.id=?""", (group_id,)).fetchone()
        return json.loads(row[0]).get("community_tasks") if row else None

    current_tasks = assignments(gid) if (binding.get("live") or {}).get("community") else None
    for prior in candidates:
        if (
            not prior["combine"]
            or (current_tasks is not None and assignments(prior["id"]) != current_tasks)
            or prior["authority"] != token
            or prior["identity_hash"] != identity
            or prior["session_id"] != binding[prior["channel"]]
            or prior["last_seq"] >= first
            or prior["member_count"] + count > 20
        ):
            break
        total, available, chars = db.execute(
            """SELECT count(*),count(e.id),sum(length(e.text))
            FROM owner_dialogue_members m LEFT JOIN temp.chat_history_events e
            ON e.id=m.event_id AND e.digest=m.digest WHERE m.reply_group=?""",
            (prior["id"],),
        ).fetchone()
        if (
            total != available
            or total != prior["member_count"]
            or size + chars > 12000
            or not _pending(db, engine, prior)
        ):
            break
        count += total
        size += chars
        first = prior["first_seq"]
        db.execute(
            """UPDATE owner_dialogue_groups SET first_seq=?,visible_before=?,
                    turn_before=?,member_count=? WHERE id=?""",
            (first, prior["visible_before"], prior["turn_before"], count, gid),
        )
        db.execute(
            "UPDATE owner_dialogue_members SET reply_group=? WHERE reply_group=?", (gid, prior["id"])
        )
        db.execute(
            "UPDATE owner_dialogue_groups SET successor=?,transferred_at=? WHERE id=?",
            (gid, timestamp(), prior["id"]),
        )


def intake(
    db,
    engine,
    token,
    *,
    pid,
    sid,
    channel,
    event,
    profile,
    character,
    batch=None,
    turn=None,
    combine=True,
    local_route=None,
):
    """Atomically accept an address, move unanswered inputs and retire their former owner."""
    from persona_runtime.persistence.chat_record_store import ready

    ready(db)
    binding = _record(db, pid)
    stream = binding["stream"]
    current = db.execute(
        """SELECT archive_seq,digest,origin_json,length(text) AS chars FROM temp.chat_history_events
        WHERE id=? AND session_id=? AND persona_id=? AND channel=? AND role='user'""",
        (event, sid, pid, channel),
    ).fetchone()
    _require(current, "owner_dialogue_original_missing")
    if binding.get("mode"):
        from persona_runtime.channels.local.local_relay import add_input

        add_input(db, event, local_route)
    seq = current["archive_seq"]
    gid = "batch." + batch if batch else "turn." + turn
    group = db.execute("SELECT * FROM owner_dialogue_groups WHERE id=?", (gid,)).fetchone()
    if group is None:
        identity = fingerprint([profile, character])
        visible, turn_before = db.execute("""SELECT
            (SELECT coalesce(max(rowid),0) FROM expression_speech_visible),
            (SELECT coalesce(max(rowid),0) FROM turns)""").fetchone()
        db.execute(
            """INSERT INTO owner_dialogue_groups
            (id,stream,authority,identity_hash,persona_id,session_id,channel,batch_id,turn_id,
            first_seq,last_seq,visible_before,turn_before,member_count,combine)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                gid,
                stream,
                token,
                identity,
                pid,
                sid,
                channel,
                batch,
                turn,
                seq,
                seq,
                visible,
                turn_before,
                1,
                int(combine),
            ),
        )
        if combine:
            _continue_unanswered(
                db,
                engine,
                binding,
                token,
                identity,
                channel,
                seq,
                gid,
                current["chars"],
                local_route.entry if local_route else channel,
            )
    else:
        _require(
            not group["successor"]
            and group["authority"] == token
            and group["session_id"] == sid
            and group["stream"] == stream
            and group["last_seq"] < seq
        )
        db.execute(
            """UPDATE owner_dialogue_groups SET last_seq=?,combine=min(combine,?),
                    member_count=member_count+1 WHERE id=?""",
            (seq, int(combine), gid),
        )
    db.execute(
        "INSERT INTO owner_dialogue_members VALUES(?,?,?,?,?,?)",
        (event, gid, gid, seq, current["digest"], fingerprint(json.loads(current["origin_json"]))),
    )


def attach_turn(db, batch, tid):
    _require(
        db.execute(
            """UPDATE owner_dialogue_groups SET turn_id=? WHERE batch_id=?
        AND turn_id IS NULL AND successor IS NULL""",
            (tid, batch),
        ).rowcount
        == 1
    )


def holds_up(db, batch):
    """Never auto-confirm or expose a manual/recovery batch just to unblock the other endpoint."""
    token = json.loads(batch["policy_json"]).get("context", {}).get(KEY)
    for prior in db.execute(
        """SELECT channel,policy_json,state,session_id FROM input_batches
            WHERE persona_id=? AND first_seq<? AND state IN ('collecting','interrupted_buffer')
            AND coalesce(seal_reason,'')!='recovery_unverified'""",
        (batch["persona_id"], batch["first_seq"]),
    ):
        if (
            token
            and prior["channel"] != batch["channel"]
            and prior["state"] == "interrupted_buffer"
            and json.loads(prior["policy_json"]).get("context", {}).get(KEY) == token
        ):
            continue
        return True
    return False


def needs_new_batch(db, bid, text):
    """Keep the combined input within the native batch limits even after repeated switches."""
    count, size = db.execute(
        """SELECT count(*),coalesce(sum(length(e.text)),0)
         FROM owner_dialogue_groups g JOIN owner_dialogue_members m ON m.reply_group=g.id
         JOIN temp.chat_history_events e ON e.id=m.event_id WHERE g.batch_id=?""",
        (bid,),
    ).fetchone()
    return count >= 20 or size + len(text) > 12000


def recover(db):
    # In-flight calls are still auditable even if the process stopped after a handoff.
    if not db.execute(
        "SELECT 1 FROM main.sqlite_schema WHERE type='table' AND name='owner_dialogue_groups'"
    ).fetchone():
        return
    for table in ("private_reply_attempts", "private_reply_nodes", "private_lookup_calls"):
        db.execute(
            f"""UPDATE {table} SET state='unknown' WHERE state='sending' AND turn_id IN
            (SELECT id FROM turns WHERE cancelled_at IS NOT NULL AND error_code=?)""",
            (CONTINUED,),
        )
