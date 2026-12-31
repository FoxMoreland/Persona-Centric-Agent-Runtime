"""Select actual prior words. Recheck access after local search, before composing a frame."""

import asyncio
import sqlite3

from persona_runtime.persistence.archive import encoded
from persona_runtime.conversation import memories
from persona_runtime.foundation.models import RuntimeErrorBase
from persona_runtime.dialogue.sessions.owner_timeline import read_pair
from persona_runtime.dialogue.unified import original

MAX_SOURCES = 6
MAX_CHARS = 3600


def message(row):
    return {
        "role": row["role"],
        "text": row["text"],
        "entry": row["channel"],
        "sender": row["speaker"],
        "timestamp": None if row["time_source"] == "import_recorded" else row["source_time"],
        "time_source": row["time_source"],
    }


def nearby(db, row):
    if row["channel"] == "deepseek":
        return [r[0] for r in db.execute(
            """SELECT b.event_id FROM chatlog.external_nodes a
               JOIN chatlog.external_nodes b ON b.window_id=a.window_id
               WHERE a.event_id=? AND b.state='current'
               AND (b.node_id=a.parent OR b.parent=a.node_id) ORDER BY b.depth LIMIT 2""", (row["event_id"],))]
    if row["turn_id"] is None:
        return []
    return [
        r[0]
        for r in db.execute(
            """SELECT event_id FROM chatlog.messages
        WHERE turn_id=? AND role<>? AND retired=0 ORDER BY seq LIMIT 2""",
            (row["turn_id"], row["role"]),
        )
    ]


def active_memories(db, cid, ids):
    items = [{"kind": m["kind"], "body": m["body"]} for m in memories(db, cid, ids)]
    for row in db.execute(
        """SELECT DISTINCT d.owner,d.content,d.sources_json FROM temp.chat_readable_memory_items d
        JOIN chatlog.memory_citations c ON c.owner=d.owner
        LEFT JOIN main.memories f ON d.owner='fact:'||f.id
        LEFT JOIN main.summaries s ON d.owner='summary:'||s.id
        WHERE c.event_id IN (SELECT value FROM json_each(?))
        AND (f.status='active' OR s.status='active') LIMIT 6""",
        (encoded(list(ids)),),
    ):
        import json

        if all(original(db, cid, eid) for eid in json.loads(row["sources_json"])):
            items.append({"kind": row["owner"].split(":")[0], "body": row["content"]})
    return items


def select(db, cid, current, recent, hits):
    used = set(current) | set(recent)
    anchors = [original(db, cid, eid) for eid in current]
    if not anchors or not all(anchors):
        return {}
    end = min(a["seq"] for a in anchors)
    earliest = min(
        (
            r[0]
            for r in db.execute(
                """SELECT seq FROM chatlog.conversation_events
              WHERE event_id IN (SELECT value FROM json_each(?)) AND conversation_id=?""",
                (encoded(list(recent)), cid),
            )
        ),
        default=end,
    )
    chosen = {}
    quotes = []
    size = 0

    def take(eid, explicit=False):
        nonlocal size
        if eid in used or eid in chosen or len(chosen) >= MAX_SOURCES:
            return None
        row = original(db, cid, eid)
        if (
            not row
            or row["seq"] >= end
            or (row["seq"] >= earliest and row["kind"] not in ("offline", "correction", "imported") and not explicit)
        ):
            return None
        if size + len(row["text"]) > MAX_CHARS and not explicit:
            return None
        chosen[eid] = row
        size += len(row["text"])
        return row

    for n, anchor in enumerate(anchors):
        ref = anchor["quoted_id"]
        if ref and (ref in recent or take(ref, True) or ref in chosen):
            quotes.append([n, ref])
    # Offline arrivals do not enter current, targets, or the action worker.
    for (eid,) in db.execute(
        """SELECT event_id FROM chatlog.conversation_events
        WHERE conversation_id=? AND seq>=? AND seq<? AND channel<>'deepseek' AND kind IN ('offline','correction') ORDER BY seq DESC LIMIT 3""",
        (cid, earliest if recent else 0, end),
    ):
        take(eid)
    neighbors = []
    for eid in hits:
        if len(chosen) >= MAX_SOURCES - 1:
            break
        if row := take(eid):
            neighbors.extend(nearby(db, row))
    for eid in [*neighbors, *hits]:
        if len(chosen) >= MAX_SOURCES:
            break
        take(eid)
    ordered = sorted(chosen, key=lambda eid: chosen[eid]["seq"])
    if any(chosen[eid]["channel"] == "deepseek" for eid in ordered):
        ordered = [r[0] for r in db.execute("""SELECT c.event_id FROM chatlog.conversation_events c
            JOIN chatlog.companion_order o ON c.seq=o.seq
            WHERE c.event_id IN (SELECT value FROM json_each(?)) ORDER BY o.effective,o.tie,o.seq""",
            (encoded(ordered),))]
    positions = ordered + list(recent)
    context = {}
    if ordered:
        context["earlier"] = [message(chosen[eid]) for eid in ordered]
    if quotes:
        context["references"] = [[n, positions.index(ref)] for n, ref in quotes]
    facts = []
    for item in active_memories(db, cid, ordered + list(recent)[-6:] + list(current)):
        if size + len(item["body"]) <= MAX_CHARS and len(facts) < 3:
            facts.append(item)
            size += len(item["body"])
    if facts:
        context["memories"] = facts
    return context


def add_history(db, cid, frame, ids, previous):
    """Use imported originals as prior dialogue, preserving every current live input."""
    if not db.execute("""SELECT 1 FROM chatlog.conversation_events
                        WHERE conversation_id=? AND (channel='deepseek' OR event_id GLOB 'maid.*') LIMIT 1""", (cid,)).fetchone():
        return previous
    end = db.execute("SELECT min(seq) FROM chatlog.conversation_events WHERE event_id IN (SELECT value FROM json_each(?))",
                     (encoded(ids),)).fetchone()[0]
    live = dict(zip(previous, frame["recent"], strict=True))
    count, space = max(0, 100-len(previous)), 18000
    if not count or end is None:
        return previous
    rows = db.execute("""SELECT c.event_id,c.channel FROM chatlog.companion_order o
        JOIN chatlog.conversation_events c ON c.seq=o.seq
        WHERE o.conversation_id=? AND o.seq<? AND (c.channel='deepseek' OR c.event_id GLOB 'maid.*'
        OR c.event_id IN (SELECT value FROM json_each(?)))
        ORDER BY o.effective DESC,o.tie DESC,o.seq DESC LIMIT 200""",(cid,end,encoded(previous)))
    merged = []
    for eid, channel in rows:
        if eid in live:
            merged.append((eid,live[eid]))
        elif count and (channel=="deepseek" or eid.startswith("maid.")):
            row = original(db,cid,eid)
            if row and len(row["text"])<=space:
                merged.append((eid,message(row)))
                count -= 1
                space -= len(row["text"])
    if not set(live).issubset(eid for eid,_ in merged):
        return previous
    merged.reverse()
    frame["recent"] = [item for _,item in merged]
    return [eid for eid,_ in merged]


async def enrich(work, frame, packet):
    conversation = work.conversation
    hits = []
    recent_count = len(packet["dialogue"])
    if conversation.recall and conversation.recall.health["indexed"] > recent_count:
        try:
            text = " ".join(m["text"] for m in frame["current"])
            seen = [m["id"] for m in (*packet["current"], *packet["dialogue"])]
            hits = await asyncio.wait_for(
                asyncio.to_thread(conversation.recall.candidates, text, seen), 0.22
            )
        except (OSError, RuntimeErrorBase, ValueError, TimeoutError, sqlite3.Error, ImportError):
            pass
    with read_pair(work.store) as db:
        work.transport("desktop").check(db)
        ids = [m["id"] for m in packet["current"]]
        previous = [m["id"] for m in packet["dialogue"]]
        previous = add_history(db, conversation.id, frame, ids, previous)
        frame.update(select(db, conversation.id, ids, previous, hits))
