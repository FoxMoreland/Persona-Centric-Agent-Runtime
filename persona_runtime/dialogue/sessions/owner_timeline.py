"""Read a paired owner's original messages. This view has no presenter or delivery client."""

import json
import sqlite3
from contextlib import closing, contextmanager
from heapq import merge
from itertools import islice

from persona_runtime.persistence import chat_record_store
from persona_runtime.dialogue import message_origin
from persona_runtime.dialogue.sessions import owner_dialogue
from persona_runtime.persistence import transcript
from persona_runtime.persistence.archive import fingerprint
from persona_runtime.foundation.config import ConfigStore
from persona_runtime.foundation.models import RuntimeErrorBase
from persona_runtime.dialogue.replies.output_history import delivery_state
from persona_runtime.channels.desktop.workbench_timeline import PAGE_BYTES


@contextmanager
def read_pair(store):
    """Both files are read-only, including while an earlier write still needs recovery."""
    with closing(
        sqlite3.connect(
            store.path.as_uri() + "?mode=ro", uri=True, isolation_level=None, timeout=store.timeout
        )
    ) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA temp_store=MEMORY")
        chat_record_store.attach(db)
        db.execute("BEGIN")
        store._check(db)
        chat_record_store.check(db)
        db.execute("PRAGMA query_only=ON")
        if db.execute("SELECT 1 FROM chat_archive_work LIMIT 1").fetchone():
            raise RuntimeErrorBase("chat_record_recovery_required")
        yield db


def available(db, pid, sid):
    pair = owner_dialogue._record(db, pid)
    return bool(pair["enabled"] and pair["desktop"] == sid)


def _validate(ok, reason="owner_timeline_source_changed"):
    if not ok:
        raise RuntimeErrorBase(reason)


def _cursor(token, direction, position):
    # Text preserves 64-bit SQLite positions through the desktop's JS bridge.
    return {"direction": direction, "edge": str(position), "scope": token}


def _read_cursor(token, cursor):
    if cursor is None:
        return "before", 2**63 - 1
    _validate(
        isinstance(cursor, dict)
        and set(cursor) == {"direction", "edge", "scope"}
        and cursor["direction"] in ("before", "after")
        and isinstance(cursor["edge"], str)
        and cursor["edge"].isascii()
        and cursor["edge"].isdecimal()
        and len(cursor["edge"]) <= 19
        and 0 < int(cursor["edge"]) < 2**63
        and str(int(cursor["edge"])) == cursor["edge"],
        "invalid_page_cursor",
    )
    _validate(cursor["scope"] == token, "owner_timeline_cursor_expired")
    return cursor["direction"], int(cursor["edge"])


def _delivery(db, source):
    """Return only receipt metadata until the entire registered output was confirmed."""
    pid = source["publication_id"]
    from persona_runtime.channels.local.local_relay import local_output

    if (receipt := local_output(db, pid)) is not None:
        return receipt
    row = db.execute(
        """SELECT p.state,p.reason,p.canonical_event_id,
          count(i.id) AS total,
          sum(i.state='presented' AND r.state='presented' AND v.fragment_id IS NOT NULL
              AND (t.channel='desktop' OR coalesce(json_extract(k.value,'$'),'')<>'')) AS shown,
          max(i.state='unknown') AS uncertain,max(i.state='offered') AS leased,
          max(v.presented_at) AS confirmed_at
        FROM expression_speech_publications p
        JOIN expression_speech_units u ON u.id=p.utterance_id
        JOIN turns t ON t.id=u.turn_id AND t.persona_id=u.persona_id AND t.session_id=u.session_id
        JOIN expression_speech_items i ON i.publication_id=p.id AND i.revision=p.revision
        LEFT JOIN expression_speech_receipts r ON r.id=i.receipt_id AND r.fragment_id=i.id
        LEFT JOIN expression_speech_visible v ON v.fragment_id=i.id AND v.receipt_id=r.id AND v.publication_id=p.id
        LEFT JOIN knowledge_control k ON k.key='qq.platform.speech.'||r.id
        WHERE p.id=? AND u.turn_id=? AND u.session_id=? AND u.persona_id=? AND t.channel=?
          AND u.source_kind='maibot_private_reply' AND u.phase='main'
          AND coalesce(p.canonical_event_id,'model.output.'||p.id)=? GROUP BY p.id""",
        (
            pid,
            source["turn_id"],
            source["session_id"],
            source["persona_id"],
            source["channel"],
            source["event_id"],
        ),
    ).fetchone()
    _validate(row and row["total"])
    total, shown = row["total"], row["shown"] or 0
    if row["state"] == "complete" and shown == total and delivery_state(db, pid) == "presented":
        status = "presented"
    elif (
        row["uncertain"]
        or row["state"] in ("unknown", "complete")
        or row["reason"] in ("qq_delivery_unknown", "desktop_presentation_unknown")
    ):
        status = "unknown"
    elif shown:
        status = "partial"
    elif row["leased"]:
        status = "offered"
    elif row["state"] == "pending":
        status = "pending"
    else:
        status = "not_delivered"
    return {
        "state": status,
        "shown": shown,
        "total": total,
        "confirmed_at": row["confirmed_at"] if status == "presented" else None,
    }


# Keyset traversal is over originals, not turns or bubble receipts. The source
# group is immutable even when the right to answer moved before turn creation.
_SELECT_ROWS = """SELECT m.seq,m.event_id,m.session_id,m.channel,m.persona_id,m.turn_id,m.role,m.publication_id,
         s.session_id AS source_session,s.channel AS source_channel,s.turn_id AS source_turn,
         s.stream AS source_stream,s.persona_id AS source_persona,
         link.digest AS input_digest,link.origin_hash,link.archive_seq,
         g.id AS reply_group,g.channel AS reply_channel,g.session_id AS reply_session,
         g.turn_id AS answer,g.first_seq,g.last_seq
    FROM chatlog.messages m INDEXED BY messages_session
    LEFT JOIN owner_dialogue_members link ON link.event_id=m.event_id
    LEFT JOIN owner_dialogue_groups s ON s.id=link.source_group
    LEFT JOIN owner_dialogue_groups a ON m.role='persona' AND a.turn_id=m.turn_id
    JOIN owner_dialogue_groups g ON g.id=CASE m.role WHEN 'user' THEN link.reply_group ELSE a.id END
    LEFT JOIN input_batches b ON b.id=g.batch_id
    LEFT JOIN turns t ON t.id=g.turn_id
    WHERE m.persona_id=? AND m.session_id=? AND g.persona_id=m.persona_id
      AND m.retired=0 AND g.stream=? AND g.successor IS NULL
      AND (g.turn_id IS NOT NULL AND t.persona_id=g.persona_id AND t.session_id=g.session_id AND t.channel=g.channel
           OR g.turn_id IS NULL AND b.state IN ('collecting','sealed_waiting_capacity'))
      AND (m.role='user' OR (m.role='persona' AND m.phase='main' AND m.session_id=g.session_id
           AND m.seq>g.last_seq AND t.cancelled_at IS NULL))
      """
_ORDER_ROWS = " AND m.seq {relation} ? ORDER BY m.seq {order}"
_ROWS = _SELECT_ROWS + _ORDER_ROWS


def _dependencies_visible(db, source, pair):
    # A withdrawn carried input may belong to the *other* physical session.
    expected, actual = db.execute(
        """SELECT g.member_count,count(e.id)
        FROM owner_dialogue_groups g LEFT JOIN owner_dialogue_members x ON x.reply_group=g.id
        LEFT JOIN owner_dialogue_groups s ON s.id=x.source_group AND s.stream=g.stream
        LEFT JOIN temp.chat_history_events e ON e.id=x.event_id AND e.session_id=s.session_id
         AND e.persona_id=g.persona_id AND e.digest=x.digest AND e.role='user' AND e.archive_seq=x.archive_seq
         AND e.session_id IN (SELECT value FROM json_each(?)) AND e.channel=s.channel
        WHERE g.id=? GROUP BY g.id""",
        (json.dumps(list(owner_dialogue.endpoints(pair))), source["reply_group"]),
    ).fetchone()
    return actual == expected


def _entry(db, pair, scopes, source, original):
    sid = source["session_id"]
    role = source["role"]
    scope = scopes[sid]
    origin = original["message_origin"]
    _validate(
        original["archive_id"] == pair["archive"]
        and original["seq"] == source["seq"]
        and original["session_id"] == sid
        and original["role"] == role
        and scope["channel"] == source["channel"]
        and message_origin.valid(origin, role)
        and origin["sender"] == message_origin.sender_key(scope, role)
        and pair.get(source["reply_channel"]) == source["reply_session"]
    )
    row = {
        "id": original["id"],
        "position": str(original["seq"]),
        "channel": source["channel"],
        "role": role,
        "recorded_at": original["recorded_at"],
        "timestamp": origin["timestamp"],
        "time_source": origin["time_source"],
    }
    if role == "user":
        _validate(
            source["source_stream"] == pair["stream"]
            and source["source_session"] == sid
            and source["source_channel"] == scope["channel"]
            and source["source_persona"] == pair["persona"]
            and source["source_turn"] == original["turn_id"]
            and source["archive_seq"] == source["seq"]
            and source["first_seq"] <= source["seq"] <= source["last_seq"]
            and source["input_digest"] == original["digest"]
            and source["origin_hash"] == fingerprint(origin)
        )
        row.update(text=original["text"], state="accepted", reply_channel=source["reply_channel"])
    else:
        _validate(source["answer"] == original["turn_id"] and original["phase"] == "main")
        if not _dependencies_visible(db, source, pair):
            return None
        row.update(_delivery(db, source))
        if row["state"] in ("presented", "relayed"):
            row["text"] = original["text"]
    if pair.get("mode"):
        from persona_runtime.channels.local.local_relay import label

        dest = label(db, source["reply_group"])["entry"]
        if role == "user":
            via = db.execute(
                "SELECT entry,recipient FROM local_inputs WHERE event_id=?", (source["event_id"],)
            ).fetchone()
            _validate(via)
            if via[0] == "minecraft":
                from persona_runtime.channels.minecraft.local_minecraft import check_source

                check_source(db, source["event_id"], via[1])
            row.update(channel=via[0], reply_channel=dest)
        else:
            row.update(channel=dest)
    return row


def _scan(db, pair, scopes, direction, edge, chunk, private_only=False):
    backwards = direction == "before"
    private_filter = ""
    if private_only:
        private_filter = """
        AND ((m.role='user' AND EXISTS(SELECT 1 FROM local_mc_inputs i WHERE i.event_id=m.event_id))
        OR (m.role='persona' AND EXISTS(SELECT 1 FROM owner_dialogue_members b
          JOIN local_mc_inputs i ON i.event_id=b.event_id WHERE b.reply_group=g.id AND b.archive_seq=g.last_seq)))
        """
    template = _SELECT_ROWS + private_filter + _ORDER_ROWS if private_only else _ROWS
    sql = template.format(relation="<" if backwards else ">", order="DESC" if backwards else "ASC")
    # One seek in each session index. An IN query would sort both complete
    # histories in a temporary B-tree before returning the first message.
    windows = [db.execute(sql, (pair["persona"], sid, pair["stream"], edge)) for sid in scopes]
    rows = merge(*windows, key=lambda r: r["seq"], reverse=backwards)
    while batch := list(islice(rows, chunk)):
        originals = {}
        for sid, key in scopes.items():
            ids = [r["event_id"] for r in batch if r["session_id"] == sid]
            if ids:
                page = transcript.read_messages(
                    db,
                    pair["persona"],
                    sid,
                    key["channel"],
                    key["bot"],
                    key["peer"],
                    limit=len(ids),
                    _event_ids=ids,
                )
                originals.update({r["event_id"]: r for r in page["messages"]})
        for source in batch:
            original = originals.get(source["event_id"])
            if original is not None and (row := _entry(db, pair, scopes, source, original)) is not None:
                if not private_only or row["channel"] == "minecraft":
                    yield row


def page(store, pid, sid, *, cursor=None, limit=40, version=None, private_window=None):
    """Read one current, consent-checked page. No writes, scheduling, leasing or ACKs."""
    _validate(
        type(limit) is int
        and 1 <= limit <= 80
        and (version is None or isinstance(version, str) and len(version) == 64),
        "invalid_page_cursor",
    )
    with read_pair(store) as db:
        pair = owner_dialogue._record(db, pid)
        _validate(
            pair["enabled"] and pair["desktop"] == sid and pair["persona"] == pid,
            "owner_timeline_unavailable",
        )
        config = ConfigStore(store.paths)
        token = fingerprint(
            ["desktop.timeline.owner", owner_dialogue.authority(db, config, config.load(), pair)]
        )
        private_only = False
        if private_window:
            route, scope = private_window
            route.check(db, config, route.channel.work.provider)
            private_only = scope == "private"
            token = fingerprint([token, route.recipient, route.epoch, route.screen, scope])
        direction, edge = _read_cursor(token, cursor)
        scopes = owner_dialogue.endpoints(pair)
        items = []
        size = 0
        for item in _scan(db, pair, scopes, direction, edge, limit + 1, private_only):
            cost = len(json.dumps(item).encode())
            if len(items) >= limit or items and size + cost > PAGE_BYTES:
                break
            items.append(item)
            size += cost
        if direction == "before":
            items.reverse()
        older = newer = None
        if items:
            low, high = int(items[0]["position"]), int(items[-1]["position"])
            if next(_scan(db, pair, scopes, "before", low, 1, private_only), None):
                older = _cursor(token, "before", low)
            if next(_scan(db, pair, scopes, "after", high, 1, private_only), None):
                newer = _cursor(token, "after", high)
        elif cursor is not None:
            # An entire page can disappear after a withdrawal. The client must discard its cache.
            raise RuntimeErrorBase("owner_timeline_cursor_expired")
        snapshot = fingerprint([token, cursor, limit, older, newer, items])
        return {
            "version": snapshot,
            "older": older,
            "newer": newer,
            "messages": None if version == snapshot else items,
        }
