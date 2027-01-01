"""Import two-sided history into the active archive, never into the live input queue."""

import json
from dataclasses import dataclass, field

from persona_runtime.dialogue import unified
from persona_runtime.persistence.archive import encoded, fingerprint
from persona_runtime.persistence.chat_record_ingest import MESSAGE_FIELDS
from persona_runtime.persistence.chat_record_metadata import decorate
from persona_runtime.channels.local.local_relay import require
from persona_runtime.dialogue.message_origin import binding, source_time
from persona_runtime.foundation.models import LOCAL_USER_ID, identifier, timestamp

CHANNEL = "deepseek"


def label(value):
    require(
        type(value) is str and value.isprintable() and 1 <= len(value.strip()) <= 64,
        "invalid_source_name",
    )
    return value.strip()


@dataclass
class Change:
    window: object
    lineage: tuple
    new: list = field(default_factory=list)
    duplicates: int = 0
    excluded: int = 0
    retire: list = field(default_factory=list)
    conflicts: list = field(default_factory=list)
    choice: str = ""
    archived: bool = False
    reconciled: list = field(default_factory=list)

    def view(self):
        win = self.window
        return {
            "id": win.ident,
            "title": win.title,
            "branch": str(win.branch),
            "new": len(self.new),
            "duplicates": self.duplicates,
            "excluded": self.excluded + win.excluded,
            "skipped": win.skipped,
            "fragments": win.omitted,
            "retire": len(self.retire),
            "conflicts": len(self.conflicts),
            "examples": self.conflicts[:4],
            "choice": self.choice,
            "archived": self.archived,
        }


def _conflict(row, reason, entry=None):
    return {
        "reason": reason,
        "old": row["body"][:230] if row else "",
        "new": entry.text[:230] if entry else "",
        "old_line": row["depth"] if row else None,
        "new_line": entry.depth if entry else None,
    }


def _match_transcription(path, old, change):
    """Only a matching prefix of this same window can identify a locally numbered line."""
    win = change.window
    if not any(n < 0 for n in path):
        return path
    prior = list(path)
    entries = {e.depth: e for e in win.items}
    for depth, (local, native) in enumerate(zip(path, win.path), 1):
        if local == native:
            continue
        if local >= 0 or native < 0 or native in old:
            break
        row, entry = old.get(local), entries.get(depth)
        if not (
            row and entry and row["depth"] == depth and row["role"] == entry.role
            and row["body"] == entry.text and row["platform_id"] is None
            and entry.parent == (prior[depth - 2] if depth > 1 else None)
        ):
            break
        prior[depth - 1] = native
        old[native] = dict(old.pop(local), body_hash=entry.digest, node_id=native)
        change.reconciled.append((local, row["event_id"], entry))
    return tuple(prior)


def compare(db, source, win, choice):
    require(choice in ("", "keep", "replace"), "invalid_resolution")
    change = Change(win, win.path, choice=choice)
    known = None
    if db is not None:
        known = db.execute(
            """SELECT * FROM chatlog.external_windows WHERE source_id=? AND native_id=?""",
            (source, win.ident),
        ).fetchone()
    if not known:
        change.new.extend(win.items)
        return change
    if not known["enabled"]:
        change.archived = True
        change.excluded = len(win.items)
        return change

    path = tuple(json.loads(known["lineage"]))
    old = {}
    excluded = set()
    for row in db.execute(
        """SELECT n.*,m.body,m.role,m.platform_id,w.withdrawn_at FROM chatlog.external_nodes n
                      JOIN chatlog.messages m USING(event_id)
                      LEFT JOIN chatlog.withdrawals w USING(event_id) WHERE window_id=?""",
        (known["id"],),
    ):
        if row["state"] == "excluded" or row["state"] == "current" and row["withdrawn_at"]:
            excluded.add(row["node_id"])
        elif row["state"] == "current":
            old[row["node_id"]] = row
    path = _match_transcription(path, old, change)
    same = 0
    for a, b in zip(path, win.path):
        if a != b:
            break
        same += 1
    branch_changed = same < min(len(path), len(win.path))
    if not branch_changed and len(path) > len(win.path):
        change.lineage = path
    if branch_changed:
        removed = [r for r in old.values() if r["depth"] > same]
        incoming = next((e for e in win.items if e.depth > same), None)
        if not incoming:
            # An overlap of the common prefix alone never discards the saved branch.
            change.lineage = path
        else:
            change.conflicts.append(_conflict(removed[0] if removed else None, "branch", incoming))
            change.retire.extend(r["event_id"] for r in removed)
    retiring = set(change.retire)
    for entry in win.items:
        prior = old.get(entry.node)
        if entry.node in excluded:
            change.excluded += 1
        elif not prior or prior["event_id"] in retiring:
            change.new.append(entry)
        elif prior["body_hash"] == entry.digest:
            change.duplicates += 1
        else:
            change.conflicts.append(_conflict(prior, "edited", entry))
            change.retire.append(prior["event_id"])
            change.new.append(entry)
    if change.conflicts and choice == "keep":
        change.excluded += len(change.new)
        change.new.clear()
        change.retire.clear()
        change.lineage = path
    return change


class Plan:
    def __init__(self, db, cid, source, windows, decisions=None):
        self.label = label(source)
        self.source = fingerprint([cid, "deepseek", self.label])
        self.cid = cid
        decisions = decisions or {}
        require(type(decisions) is dict, "invalid_resolution")
        self.changes = [compare(db, self.source, win, decisions.get(win.ident, "")) for win in windows]
        self.ready = all(not item.conflicts or item.choice for item in self.changes)
        self.rows = sorted(
            ((item.window, entry) for item in self.changes for entry in item.new),
            key=lambda pair: (pair[1].effective, pair[1].tie),
        )
        self.key = fingerprint(
            [
                self.source,
                [
                    [
                        x.window.ident,
                        x.window.branch,
                        x.choice,
                        x.archived,
                        list(x.lineage),
                        x.retire,
                        x.duplicates,
                        [[eid, e.node, e.digest] for _, eid, e in x.reconciled],
                        [[e.node, e.digest] for e in x.new],
                    ]
                    for x in self.changes
                ],
            ]
        )
        self.events = []

    def page(self, start=0, count=12):
        require(
            type(start) is int
            and 0 <= start <= len(self.rows)
            and type(count) is int
            and 1 <= count <= 100,
            "invalid_export_range",
        )
        return [self.line(i) for i in range(start, min(len(self.rows), start + count))]

    def line(self, i):
        win, entry = self.rows[i]
        return {
            "id": i + 1,
            "window": win.title,
            "role": "user" if entry.role == "user" else "assistant",
            "time": entry.raw_time,
            "text": entry.text,
        }

    def summary(self):
        views = [item.view() for item in self.changes]
        return {
            "source": self.label,
            "windows": views,
            "new": len(self.rows),
            "ready": self.ready,
            "plan": self.key,
            "characters": sum(len(entry.text) for _, entry in self.rows),
            **{
                k: sum(v[k] for v in views)
                for k in ("duplicates", "excluded", "skipped", "fragments", "retire", "conflicts")
            },
            "first": self.page(0, 3),
            "last": self.page(max(0, len(self.rows) - 2), 2) if len(self.rows) > 3 else [],
        }


def _install_window(db, pid, cid, plan, change, now):
    win = change.window
    saved = db.execute(
        "SELECT id FROM chatlog.external_windows WHERE source_id=? AND native_id=?",
        (plan.source, win.ident),
    ).fetchone()
    if saved:
        sid = saved[0]
        # Keep the archived message, its time provenance, event ID and all quotes intact.
        # Link only the mutable source index with the identifiers in the later ZIP.
        for local, eid, entry in change.reconciled:
            db.execute(
                """UPDATE chatlog.external_nodes SET node_id=?,parent=?,body_hash=?
                   WHERE event_id=? AND window_id=? AND node_id=?""",
                (entry.node, entry.parent, entry.digest, eid, sid, local),
            )
            db.execute(
                """UPDATE chatlog.external_nodes SET parent=?
                   WHERE window_id=? AND parent=? AND state='current'""",
                (entry.node, sid, local),
            )
        db.execute(
            "UPDATE chatlog.external_windows SET title=?,branch=?,lineage=? WHERE id=?",
            (win.title, change.lineage[-1], encoded(change.lineage), sid),
        )
    else:
        sid = identifier()
        db.execute(
            """INSERT INTO chatlog.sessions VALUES(?,?,?,?,?,?,'archived',?,?,NULL,NULL)""",
            (sid, pid, LOCAL_USER_ID, CHANNEL, "", win.ident, now, now),
        )
        db.execute(
            "INSERT INTO chatlog.external_windows VALUES(?,?,?,?,?,?,1)",
            (sid, plan.source, win.ident, win.title, change.lineage[-1], encoded(change.lineage)),
        )
    for eid in change.retire:
        db.execute("UPDATE chatlog.external_nodes SET state='superseded' WHERE event_id=?", (eid,))
        db.execute("INSERT OR IGNORE INTO chatlog.withdrawals VALUES(?,?)", (eid, now))
    # These source-only endpoints can never be passed to Conversation.device().
    port = unified.bind(db, cid, CHANNEL, sid, plan.source)
    return sid, port


def _append(db, pid, win, entry, sid, port, batch, now):
    eid = "deepseek." + identifier()
    scope = {
        "persona_id": pid,
        "user_id": LOCAL_USER_ID,
        "channel": CHANNEL,
        "bot": "",
        "peer": win.ident,
    }
    clock = source_time(entry.raw_time)
    origin = binding(scope, entry.role, ("imported", clock), ("import_recorded", now))
    row = dict(
        scope,
        event_id=eid,
        session_id=sid,
        turn_id=None,
        turn_created=None,
        event_seq=entry.depth,
        event_created=clock or now,
        member_order=None,
        role=entry.role,
        phase="external",
        publication_id=None,
        recorded_at=now,
        platform_id=str(entry.node) if entry.node >= 0 else None,
        platform_time=entry.raw_time,
        origin_json=encoded(origin),
        body=entry.text,
        digest=fingerprint(entry.text),
    )
    cursor = db.execute(
        "INSERT INTO chatlog.messages("
        + ",".join(MESSAGE_FIELDS)
        + ") VALUES("
        + ",".join("?" for _ in MESSAGE_FIELDS)
        + ")",
        [row[k] for k in MESSAGE_FIELDS],
    )
    seq = cursor.lastrowid
    decorate(db, row, origin)
    # 42/7 has an offline event class. The separate source relation supplies its import provenance.
    unified.record(db, eid, port, source_id=eid, kind="offline")
    db.execute(
        "INSERT INTO chatlog.external_nodes VALUES(?,?,?,?,?,?,?,?,'current')",
        (eid, sid, batch, entry.node, entry.parent, entry.depth, entry.raw_time, entry.digest),
    )
    db.execute(
        "UPDATE chatlog.companion_order SET effective=?,tie=? WHERE seq=?",
        (entry.effective, entry.tie, seq),
    )
    return eid


def commit(db, pid, cid, source, windows, decisions, expected, *, card_lines=()):
    plan = Plan(db, cid, source, windows, decisions)
    require(plan.key == expected and plan.ready, "export_preview_changed")
    if not plan.rows and not any(x.retire for x in plan.changes):
        return {"added": 0, "withdrawn": 0, "batch": None}
    now = timestamp()
    batch = identifier()
    db.execute(
        "INSERT OR IGNORE INTO chatlog.external_sources VALUES(?,?,?,?)",
        (plan.source, cid, plan.label, now),
    )
    db.execute(
        "INSERT INTO chatlog.external_batches VALUES(?,?,?,?,?)",
        (batch, plan.source, now, plan.key, len(plan.rows)),
    )
    ports = {
        item.window.ident: _install_window(db, pid, cid, plan, item, now)
        for item in plan.changes
        if item.new or item.retire
    }
    for win, entry in plan.rows:
        plan.events.append(_append(db, pid, win, entry, *ports[win.ident], batch, now))
    if card_lines:
        from persona_runtime.characters.profile import head

        version = head(db, pid, "core")["id"]
        db.executemany(
            "INSERT OR IGNORE INTO companion_card_sources VALUES(?,?)",
            [
                (version, plan.events[i - 1])
                for i in set(card_lines)
                if type(i) is int and 1 <= i <= len(plan.events)
            ],
        )
    return {
        "added": len(plan.events),
        "withdrawn": sum(len(x.retire) for x in plan.changes),
        "batch": batch,
    }


def sources(work):
    with work.store.connection() as db:
        work.transport("desktop").check(db)
        return [
            dict(row)
            for row in db.execute(
                """
            SELECT s.label,w.title,w.id,w.enabled, count(n.event_id) AS total,
                coalesce(sum(CASE WHEN n.state='current' AND r.event_id IS NULL THEN 1 ELSE 0 END),0) AS readable,
                max(b.created) AS updated
            FROM chatlog.external_sources s JOIN chatlog.external_windows w ON s.id=w.source_id
            LEFT JOIN chatlog.external_nodes n ON n.window_id=w.id
            LEFT JOIN chatlog.withdrawals r ON r.event_id=n.event_id
            LEFT JOIN chatlog.external_batches b ON b.id=n.batch_id
            WHERE s.conversation_id=? GROUP BY w.id ORDER BY updated DESC,w.id""",
                (work.conversation.id,),
            )
        ]


def batches(work):
    with work.store.connection() as db:
        work.transport("desktop").check(db)
        return [
            dict(r)
            for r in db.execute(
                """
           SELECT b.id,b.created,s.label,COUNT(*) AS total
             FROM chatlog.external_batches b JOIN chatlog.external_sources s ON s.id=b.source_id
             JOIN chatlog.external_nodes n ON n.batch_id=b.id
             JOIN temp.chat_history_events m ON m.id=n.event_id
            WHERE s.conversation_id=? AND n.state='current'
            GROUP BY b.id ORDER BY b.created DESC
        """,
                (work.conversation.id,),
            )
        ]


def revoke(work, *, window):
    with work.store.connection(write=True) as db:
        work.transport("desktop").check(db)
        from persona_runtime.dialogue.companion.companion_identity import idle

        idle(work, db, allow_analysis=True)
        item = db.execute(
            """SELECT w.* FROM chatlog.external_windows w JOIN chatlog.external_sources s
                     ON w.source_id=s.id WHERE w.id=? AND s.conversation_id=?""",
            (window, work.conversation.id),
        ).fetchone()
        require(item and item["enabled"], "window_not_found")
        db.execute("UPDATE chatlog.external_windows SET enabled=0 WHERE id=?", (window,))
        db.execute("INSERT INTO chatlog.grants VALUES(?,0,?)", (window, timestamp()))
        db.execute(
            "UPDATE conversation_endpoints SET enabled=0,revision=revision+1 WHERE channel=? AND recipient=?",
            (CHANNEL, window),
        )
        affected = db.execute(
            """SELECT DISTINCT c.version_id FROM companion_card_sources c
              JOIN chatlog.external_nodes n USING(event_id) WHERE n.window_id=?""",
            (window,),
        ).fetchall()
        removed = [r[0] for r in db.execute(
            "SELECT event_id FROM chatlog.external_nodes WHERE window_id=?", (window,)
        )]
    if progress := getattr(work, "analysis_progress", None):
        progress.invalidate(removed)
    return {"revoked": True, "versions": [x[0] for x in affected]}


def batch_material(work, batch):
    from persona_runtime.dialogue.companion.companion_identity import current

    card = current(work)
    with work.store.connection() as db:
        work.transport("desktop").check(db)
        selected = db.execute(
            """SELECT n.event_id,w.title,m.role,m.text,n.raw_time
            FROM chatlog.external_nodes n JOIN chatlog.external_windows w ON w.id=n.window_id
            JOIN chatlog.external_sources s ON s.id=w.source_id
            JOIN temp.chat_history_events m ON m.id=n.event_id
            WHERE n.batch_id=? AND s.conversation_id=? AND w.enabled=1 AND n.state='current'
            ORDER BY m.archive_seq""",
            (batch, work.conversation.id),
        ).fetchall()
    require(selected, "no_importable_messages")
    ids = [r["event_id"] for r in selected]
    lines = [
        {
            "id": i + 1,
            "role": "user" if r["role"] == "user" else "assistant",
            "window": r["title"],
            "time": r["raw_time"],
            "text": r["text"],
        }
        for i, r in enumerate(selected)
    ]
    return card, ids, lines
