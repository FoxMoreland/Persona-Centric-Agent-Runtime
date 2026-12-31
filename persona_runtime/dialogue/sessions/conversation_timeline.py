"""Keyset pages over the authoritative conversation. A reader has no delivery capability."""

import json
import sqlite3
from datetime import date, timedelta

from persona_runtime.persistence.archive import fingerprint
from persona_runtime.channels.local.local_relay import require
from persona_runtime.dialogue.sessions.owner_timeline import PAGE_BYTES, _cursor, _read_cursor, read_pair
from persona_runtime.dialogue.unified import original

_SELECT = """
SELECT c.*,m.role,m.recorded_at,m.turn_id,m.text,m.digest,m.publication_id,m.platform_id AS original_platform_id,
       p.state AS delivery,t.cancelled_at,r.result,r.parts,r.total,r.settled_at,
       target.entry AS destination
FROM chatlog.conversation_events c
JOIN temp.chat_history_events m ON m.archive_seq=c.seq AND m.id=c.event_id
LEFT JOIN conversation_receipts r ON r.publication_id=m.publication_id AND r.endpoint_id=c.endpoint_id
LEFT JOIN expression_speech_publications p ON p.id=m.publication_id
LEFT JOIN turns t ON t.id=m.turn_id
LEFT JOIN owner_dialogue_members b ON b.event_id=c.event_id
LEFT JOIN owner_dialogue_groups g ON g.id=b.reply_group
LEFT JOIN owner_dialogue_members d ON d.reply_group=g.id AND d.archive_seq=g.last_seq
LEFT JOIN local_inputs target ON target.event_id=d.event_id
WHERE c.conversation_id=? AND m.persona_id=? AND (m.role='user' OR
    (c.channel='deepseek' AND m.channel='deepseek' AND c.kind='offline' AND m.publication_id IS NULL) OR
    (m.id GLOB 'maid.*' AND m.platform_id=m.id AND m.publication_id=m.id AND m.turn_id IS NULL
     AND EXISTS (SELECT 1 FROM chatlog.messages raw WHERE raw.event_id=m.id AND raw.phase='world_contact')) OR
    (t.cancelled_at IS NULL AND p.id IS NOT NULL AND NOT EXISTS(
      SELECT 1 FROM owner_dialogue_groups a JOIN owner_dialogue_members x ON x.reply_group=a.id
      WHERE a.turn_id=m.turn_id AND NOT EXISTS(SELECT 1 FROM temp.chat_history_events h
          WHERE h.id=x.event_id AND h.digest=x.digest))))
"""


def project(db, row, cid, private):
    item = {
        "id": row["event_id"],
        "position": str(row["seq"]),
        "channel": row["channel"],
        "role": row["role"],
        "timestamp": row["source_time"],
        "time_source": row["time_source"],
        "recorded_at": row["recorded_at"],
        "segment_id": row["segment_id"],
        "speaker": row["speaker"],
        "kind": row["kind"],
    }
    if row["channel"] == "deepseek":
        item.update(kind="imported", state="archived")
        if row["original_platform_id"] is None:
            item["transcribed"] = True
        if row["time_source"]=="import_recorded":
            item["timestamp"] = ""
        source = db.execute("""SELECT w.title,n.depth FROM chatlog.external_nodes n
                               JOIN chatlog.external_windows w ON w.id=n.window_id WHERE n.event_id=?""",
                            (row["event_id"],)).fetchone()
        if source:
            item.update(window=source[0],line=source[1])
    elif row["event_id"].startswith("maid.") and row["role"]=="persona":
        state = "presented" if row["result"]=="presented" and original(db,cid,row["event_id"]) else "available"
        item.update(kind="contact", state=state, confirmed_at=row["settled_at"])
        if state=="available":
            item["contact_id"]=row["event_id"]
    elif row["role"] == "user":
        item.update(
            state="archived" if row["kind"] == "offline" else "accepted", reply_channel=row["destination"]
        )
    else:
        result = row["result"] or {"pending": "pending", "routed": "offered", "unknown": "unknown"}.get(
            row["delivery"], "not_delivered"
        )
        if result == "presented" and not original(db, cid, row["event_id"]):
            result = "unknown"
        item.update(
            state=result,
            shown=row["parts"] or 0,
            total=row["total"] or 1,
            confirmed_at=row["settled_at"] if result == "presented" else None,
        )
        if result != "presented":
            return item
    require(row["digest"] == fingerprint(row["text"]), "chat_record_digest_mismatch")
    item["text"] = row["text"]
    if row["quoted_id"] and not private:
        source = original(db, cid, row["quoted_id"])
        if source:
            item["quote"] = {
                "id": source["event_id"],
                "role": source["role"],
                "text": source["text"],
                "channel": source["channel"],
            }
    return item


def page(
    conversation,
    *,
    cursor=None,
    limit=40,
    version=None,
    private_window=None,
    channel=None,
    day=None,
    query="",
    segment=None,
):
    require(
        type(limit) is int and 1 <= limit <= 80 and isinstance(query, str) and len(query) <= 256,
        "invalid_page_cursor",
    )
    work, cid = conversation.work, conversation.id
    with read_pair(work.store) as db:
        auth = work.transport("desktop").check(db)
        private = False
        key = [cid, auth, channel, day, query, segment]
        if private_window:
            route, scope = private_window
            route.check(db, work.config, work.provider)
            require(scope in ("owner", "private"), "minecraft_view_changed")
            private = scope == "private"
            if private:
                channel = "minecraft"
            key.extend([route.recipient, route.epoch, route.screen, scope])
        token = fingerprint(key)
        direction, edge = _read_cursor(token, cursor)
        chronological = db.execute(
            "SELECT 1 FROM chatlog.conversation_events WHERE conversation_id=? AND channel='deepseek' LIMIT 1",
            (cid,),
        ).fetchone()
        where = _SELECT
        params = [cid, work.pid]
        if chronological:
            where = where.replace("FROM chatlog.conversation_events c",
                "FROM chatlog.companion_order o JOIN chatlog.conversation_events c ON c.seq=o.seq")
            where += " AND o.conversation_id=?"
            params.append(cid)
        if channel:
            where += " AND c.channel=?"
            params.append(channel)
        if segment:
            where += " AND c.segment_id=?"
            params.append(segment)
        if day:
            start = date.fromisoformat(day)
            where += " AND c.time_source<>'import_recorded' AND c.source_time>=? AND c.source_time<?"
            params.extend([start.isoformat(), (start + timedelta(days=1)).isoformat()])
        if query:
            if conversation.recall:
                try:
                    clause, values = conversation.recall.filter(db, query)
                    where += clause
                    params += values
                except (OSError, sqlite3.Error, ValueError):
                    pass
            where += " AND (m.role='user' OR c.channel='deepseek' OR r.result='presented') AND instr(lower(m.text),lower(?))>0"
            params.append(query)

        def scan(direction, edge, take):
            if chronological:
                args = [*params]
                condition = ""
                op, order = ("<","DESC") if direction=="before" else (">","ASC")
                if edge != 2**63 - 1:
                    anchor = db.execute(
                        "SELECT effective,tie,seq FROM chatlog.companion_order WHERE seq=? AND conversation_id=?",
                        (edge,cid)).fetchone()
                    require(anchor, "owner_timeline_cursor_expired")
                    condition = f" AND (o.effective,o.tie,o.seq) {op} (?,?,?)"
                    args.extend(anchor)
                query = where + condition + f" ORDER BY o.effective {order},o.tie {order},o.seq {order} LIMIT ?"
                return db.execute(query, (*args,take))
            order = "< ? ORDER BY c.seq DESC" if direction == "before" else "> ? ORDER BY c.seq ASC"
            return db.execute(where + " AND c.seq " + order + " LIMIT ?", (*params, edge, take))

        items = []
        size = 0
        for row in scan(direction, edge, limit):
            item = project(db, row, cid, private)
            cost = len(json.dumps(item).encode())
            if items and size + cost > PAGE_BYTES:
                break
            size += cost
            items.append(item)
        if direction == "before":
            items.reverse()
        older = newer = None
        if items:
            lo, hi = int(items[0]["position"]), int(items[-1]["position"])
            if scan("before", lo, 1).fetchone():
                older = _cursor(token, "before", lo)
            if scan("after", hi, 1).fetchone():
                newer = _cursor(token, "after", hi)
        snapshot = fingerprint([token, items, older, newer])
        return {
            "messages": None if snapshot == version else items,
            "version": snapshot,
            "older": older,
            "newer": newer,
        }
