"""Select actual prior words. Recheck access after local search, before composing a frame."""

import asyncio
import sqlite3

from .archive import encoded
from .conversation import memories
from .models import RuntimeErrorBase
from .owner_timeline import read_pair
from .unified import original

MAX_SOURCES = 6
MAX_CHARS = 3600


def message(row):
    return {
        "role": row["role"],
        "text": row["text"],
        "entry": row["channel"],
        "sender": row["speaker"],
        "timestamp": row["source_time"],
        "time_source": row["time_source"],
    }


def nearby(db, row):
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
            or (row["seq"] >= earliest and row["kind"] not in ("offline", "correction") and not explicit)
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
        WHERE conversation_id=? AND seq>=? AND seq<? AND kind IN ('offline','correction') ORDER BY seq DESC LIMIT 3""",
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
        frame.update(select(db, conversation.id, ids, previous, hits))
