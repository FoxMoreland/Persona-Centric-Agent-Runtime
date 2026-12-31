"""A turn-scoped union of verified originals for an explicitly paired owner.

The original event, source window and participant never move. A model may see
several original events as one current request, with a separate answer turn.
"""

from persona_runtime.persistence import chat_record_store, transcript
from persona_runtime.persistence.archive import encoded, fingerprint, turn_scope
from persona_runtime.dialogue.message_origin import sender_key
from persona_runtime.foundation.models import RuntimeErrorBase
from persona_runtime.dialogue.sessions.owner_dialogue import _record, _require, authority, endpoints, marked


def for_turn(db, turn, config=None, *, cfg=None, destinations=None):
    token = marked(turn)
    if not token:
        return None
    if config is None:
        from persona_runtime.foundation.config import ConfigStore
        from persona_runtime.foundation.paths import RuntimePaths

        home = chat_record_store.primary_path(db).parents[2]
        config = ConfigStore(RuntimePaths(home))
    return Window(db, dict(turn), token, config, cfg or config.load(), destinations)


def for_receipt(db, binding):
    if "owner_dialogue" not in binding:
        return None
    pin = binding["owner_dialogue"]
    turn = db.execute("SELECT * FROM turns WHERE id=?", (pin["turn"],)).fetchone()
    window = for_turn(db, turn) if turn else None
    _require(
        window
        and window.pin == pin
        and binding["scope"] == window.scope
        and binding["session"] == window.group["session_id"],
        "memory_recall_scope_changed",
    )
    return window


def for_question(db, key, sid, mid):
    """Only questions admitted to this responding window can widen a recall."""
    if not isinstance(mid, str) or not mid.startswith("event:"):
        return None
    if not _record(db, key["persona_id"])["enabled"]:
        return None
    row = db.execute(
        """SELECT t.* FROM owner_dialogue_members m
        JOIN owner_dialogue_groups g ON g.id=m.reply_group JOIN turns t ON t.id=g.turn_id
        WHERE m.event_id=? AND g.session_id=? AND g.persona_id=? AND g.successor IS NULL""",
        (mid[6:], sid, key["persona_id"]),
    ).fetchone()
    if not row:
        return None
    window = for_turn(db, row)
    _require(window and window.scope == key, "memory_recall_question_scope")
    return window


def linked_parent(db, frame, row, parent):
    """Inside chat_record_ingest.flush: do not recursively flush or widen scope here."""
    pin = frame.get("owner_dialogue")
    if not pin or pin["turn"] != row["turn_id"]:
        return False
    record = _record(db, row["persona_id"])
    if not record["enabled"]:
        return False
    return bool(
        db.execute(
            """SELECT 1 FROM owner_dialogue_groups dest
        JOIN temp.chat_history_events e ON e.id=? AND e.persona_id=dest.persona_id
        LEFT JOIN owner_dialogue_members m ON m.event_id=e.id
        JOIN owner_dialogue_groups donor ON donor.stream=dest.stream AND donor.persona_id=dest.persona_id
          AND ((e.role='user' AND m.reply_group=donor.id) OR (e.role='persona' AND e.turn_id=donor.turn_id))
        WHERE dest.turn_id=? AND dest.session_id=? AND dest.persona_id=? AND dest.stream=?
          AND dest.authority=? AND e.archive_seq<dest.first_seq AND donor.last_seq<dest.first_seq
          AND donor.successor IS NULL AND e.session_id IN (SELECT value FROM json_each(?))""",
            (
                parent,
                pin["turn"],
                row["session_id"],
                row["persona_id"],
                record["stream"],
                pin["token"],
                encoded(list(endpoints(record))),
            ),
        ).fetchone()
    )


class Window:
    def __init__(self, db, turn, token, config, cfg, destinations):
        chat_record_store.ready(db)
        self.db = db
        self.pid = turn["persona_id"]
        self.pair = _record(db, self.pid)
        # Live companions use the workbench's 50-turn writing window across all paired entries.
        self.recent_turns = 50 if self.pair.get("live") or self.pair.get("conversation_id") else 4
        _require(self.pair["enabled"] and self.pair.get(turn["channel"]) == turn["session_id"])
        self.scopes = endpoints(self.pair)
        self.scope = self.scopes[turn["session_id"]]
        group = db.execute("SELECT * FROM owner_dialogue_groups WHERE turn_id=?", (turn["id"],)).fetchone()
        _require(
            group
            and group["authority"] == token
            and group["stream"] == self.pair["stream"]
            and group["session_id"] == turn["session_id"]
            and group["channel"] == turn["channel"]
            and group["persona_id"] == self.pid
            and not group["successor"]
            and not turn["cancelled_at"]
            and self.scope == turn_scope(db, turn)
        )
        _require(
            authority(db, config, cfg, self.pair, destinations=destinations) == token,
            "owner_dialogue_authority_changed",
        )
        self.group = dict(group)
        self.pin = {
            "turn": turn["id"],
            "token": token,
            "first": group["first_seq"],
            "last": group["last_seq"],
            "visible": group["visible_before"],
            "turn_before": group["turn_before"],
            "members": group["member_count"],
        }
        self._current = None

    def _groups(self, *, tids=None, limit=None, earlier_than=None):
        sql = """SELECT g.* FROM owner_dialogue_groups g JOIN turns t ON t.id=g.turn_id
            WHERE g.stream=? AND g.persona_id=? AND g.last_seq<? AND g.successor IS NULL
            AND g.session_id=t.session_id AND t.channel=g.channel AND t.persona_id=g.persona_id
            AND t.cancelled_at IS NULL AND t.rowid<=?"""
        args = [
            self.pair["stream"],
            self.pid,
            min(earlier_than or self.group["first_seq"], self.group["first_seq"]),
            self.group["turn_before"],
        ]
        if tids is not None:
            sql += " AND g.turn_id IN (SELECT value FROM json_each(?))"
            args.append(encoded(list(tids)))
        return [
            dict(r)
            for r in self.db.execute(sql + " ORDER BY g.last_seq DESC LIMIT ?", (*args, limit or 20001))
        ]

    def _load(self, groups, *, current=False, until=None):
        if not groups:
            return []
        from persona_runtime.dialogue.replies.output_history import delivery_state

        by_id = {g["id"]: g for g in groups}
        db = self.db
        sql = """SELECT m.*,s.session_id AS origin_sid,s.channel AS origin_channel,s.turn_id AS origin_tid
            FROM owner_dialogue_members m JOIN owner_dialogue_groups s ON s.id=m.source_group
            WHERE m.reply_group IN (SELECT value FROM json_each(?)) AND s.stream=? AND s.persona_id=?
            ORDER BY m.archive_seq"""
        addresses = {}
        counts = dict.fromkeys(by_id, 0)
        for m in db.execute(sql, (encoded(list(by_id)), self.pair["stream"], self.pid)):
            g = by_id[m["reply_group"]]
            _require(
                m["origin_sid"] in self.scopes
                and self.scopes[m["origin_sid"]]["channel"] == m["origin_channel"]
                and g["first_seq"] <= m["archive_seq"] <= g["last_seq"]
            )
            if self.pair.get("mode"):
                from persona_runtime.channels.local.local_relay import verify_input

                verify_input(db,m["event_id"])
            addresses[m["event_id"]] = (m["origin_sid"], m["reply_group"], m)
            counts[m["reply_group"]] += 1
        _require(
            all(counts[k] == g["member_count"] for k, g in by_id.items()),
            "owner_dialogue_original_unavailable",
        )
        if not current:
            outputs = db.execute(
                """SELECT m.event_id,m.session_id,m.turn_id,m.publication_id
                FROM chatlog.messages m WHERE m.turn_id IN (SELECT value FROM json_each(?))
                AND m.role='persona' AND m.phase='main' AND m.retired=0 AND m.seq<?
                AND NOT EXISTS(SELECT 1 FROM expression_speech_visible v
                    WHERE v.publication_id=m.publication_id AND v.rowid>?)""",
                (
                    encoded([g["turn_id"] for g in groups]),
                    self.group["first_seq"],
                    self.group["visible_before"],
                ),
            )
            by_turn = {g["turn_id"]: g for g in groups}
            for out in outputs:
                group = by_turn[out["turn_id"]]
                _require(group["session_id"] == out["session_id"])
                if self.pair.get("mode"):
                    from persona_runtime.channels.local.local_relay import visible_before

                    if not visible_before(db, out["publication_id"], self.group["first_seq"]):
                        continue
                if delivery_state(db, out["publication_id"]) == "presented":
                    addresses[out["event_id"]] = (out["session_id"], group["id"], None)
        # Intersect each address set with the ordinary per-session read. This also
        # enforces source exclusions, withdrawals, visibility boundaries and digests.
        found = {}
        for sid, key in self.scopes.items():
            ids = [eid for eid, (source, _, _) in addresses.items() if source == sid]
            for i in range(0, len(ids), 500):
                rows = transcript.read_messages(
                    db,
                    self.pid,
                    sid,
                    key["channel"],
                    key["bot"],
                    key["peer"],
                    as_of=until,
                    limit=500,
                    _event_ids=ids[i : i + 500],
                )["messages"]
                for row in rows:
                    eid = row["event_id"]
                    if eid is None:
                        continue
                    _, gid, witness = addresses[eid]
                    _require(
                        row["session_id"] == sid
                        and row["archive_id"] == self.pair["archive"]
                        and row["message_origin"]["sender"] == sender_key(key, row["role"])
                        and row["message_origin"]["role"] == row["role"]
                    )
                    if witness is not None:
                        _require(
                            row["role"] == "user"
                            and row["digest"] == witness["digest"]
                            and fingerprint(row["message_origin"]) == witness["origin_hash"]
                            and row["seq"] == witness["archive_seq"]
                            and row["turn_id"] == witness["origin_tid"],
                            "owner_dialogue_original_changed",
                        )
                    else:
                        _require(row["role"] == "persona")
                    # Keep the physical turn for audit. The logical turn groups the
                    # transferred question and the single visible answer.
                    found[eid] = dict(row, source_turn_id=row["turn_id"], turn_id=by_id[gid]["turn_id"])
        unavailable = {gid for eid, (_, gid, m) in addresses.items() if m is not None and eid not in found}
        if current:
            _require(
                not unavailable
                and found
                and min(r["seq"] for r in found.values()) == self.group["first_seq"]
                and max(r["seq"] for r in found.values()) == self.group["last_seq"],
                "owner_dialogue_original_unavailable",
            )
        return sorted(
            (r for eid, r in found.items() if addresses[eid][1] not in unavailable), key=lambda r: r["seq"]
        )

    @property
    def current(self):
        if self._current is None:
            self._current = self._load([self.group], current=True)
        return self._current

    def inputs(self):
        ids = [r["event_id"] for r in self.current]
        originals = chat_record_store.originals(self.db, ids)
        clocks = dict(
            self.db.execute(
                """SELECT id,created_at FROM temp.chat_history_events
            WHERE id IN (SELECT value FROM json_each(?))""",
                (encoded(ids),),
            )
        )
        _require(set(ids) == set(originals) == set(clocks), "owner_dialogue_original_unavailable")
        return [
            {"id": eid, "role": "user", "text": originals[eid]["text"], "created_at": clocks[eid]}
            for eid in ids
        ]

    def history(self, *, tids=None, recent=False, until=None):
        first = self.current[0]
        if until is None or transcript._instant(until) > transcript._instant(first["recorded_at"]):
            until = first["recorded_at"]
        rows = []
        cursor = None
        while True:
            page_size = max(8, self.recent_turns) if recent else 256
            groups = self._groups(tids=tids, limit=page_size, earlier_than=cursor)
            if not groups:
                break
            rows.extend(self._load(groups, until=until))
            cursor = groups[-1]["last_seq"]
            if len(rows) > 20000:
                raise RuntimeErrorBase("memory_recall_scan_budget")
            if len(groups) < page_size or (recent and len({r["turn_id"] for r in rows}) >= self.recent_turns):
                break
        return sorted(rows, key=lambda r: r["seq"])

    def priors(self, mids, *, until=None, require_all=True):
        """Resolve a set of exact pointers in one read, including every group's other inputs."""
        requested = set(mids)
        if not requested:
            return {}
        if any(not isinstance(mid, str) or not mid.startswith("event:") for mid in requested):
            raise RuntimeErrorBase("memory_recall_source_unavailable")
        ids = encoded([mid[6:] for mid in requested])
        turns = [
            r[0]
            for r in self.db.execute(
                """SELECT g.turn_id FROM owner_dialogue_groups g
           JOIN owner_dialogue_members m ON m.reply_group=g.id WHERE g.stream=?
              AND m.event_id IN (SELECT value FROM json_each(?))
           UNION SELECT turn_id FROM chatlog.messages WHERE role='persona' AND persona_id=?
              AND event_id IN (SELECT value FROM json_each(?))""",
                (self.pair["stream"], ids, self.pid, ids),
            )
        ]
        rows = {r["id"]: r for r in self.history(tids=turns, until=until) if r["id"] in requested}
        if require_all:
            _require(rows.keys() == requested, "memory_recall_source_unavailable")
        return rows

    def quote(self, quoted):
        """Keep the native, same-window anchor and only readable, delivered neighbors."""
        rows = [quoted["anchor"], *quoted["before"], *quoted["after"], *quoted["latest"]]
        available = self.priors(("event:" + r["event_id"] for r in rows), require_all=False)

        def verified(item):
            original = available.get("event:" + item["event_id"])
            if not original:
                return False
            _require(
                original["session_id"] == self.group["session_id"]
                and original["text"] == item["text"]
                and original["message_origin"] == item["message_origin"],
                "reference_source_changed",
            )
            return True

        _require(verified(quoted["anchor"]), "reference_source_changed")
        native = {key: [item for item in quoted[key] if verified(item)] for key in ("before", "after")}
        # The approved quote formatter replaces normal dialogue with these fields.
        # Neighbors stay in the quoted window. Latest is the shared recent conversation.
        from persona_runtime.dialogue.replies.ordinary_materials import _dialogue_item
        from persona_runtime.dialogue.quote_context import LATEST

        occupied = {item["event_id"] for item in [quoted["anchor"], *native["before"], *native["after"]]}
        _, recent = self.recent()
        latest = [
            _dialogue_item(r)
            | {"event_id": r["event_id"], "target": {"kind": "event", "id": r["event_id"]}}
            for r in recent
            if r["event_id"] not in occupied
        ]
        return quoted | native | {"latest": latest[-LATEST:]}

    def prior(self, mid, *, digest=None, until=None):
        row = self.priors([mid], until=until)[mid]
        _require(digest is None or row["digest"] == digest, "memory_recall_source_unavailable")
        return row

    def resolve(self, mid, digest=None):
        for r in self.current:
            if r["id"] == mid:
                _require(digest is None or digest == r["digest"], "memory_recall_source_unavailable")
                return r
        return self.prior(mid, digest=digest)

    def recent(self, frozen=None):
        if frozen is not None:
            rows = self.history(tids=frozen["history"])
            tids = frozen["history"]
        else:
            rows = self.history(recent=True)
            tids = list(dict.fromkeys(r["turn_id"] for r in reversed(rows)))[: self.recent_turns]
        return tids, [r for r in rows if r["turn_id"] in tids]

    def memory_allowed(self, memory):
        from persona_runtime.persistence.archive import find_turn
        from persona_runtime.memory.automatic_memory import usable_fact
        from persona_runtime.dialogue.context_builders import memory_usable, portable_memory_sessions
        from persona_runtime.imports.import_memory_scope import memory_source_ids

        allowed = portable_memory_sessions(self.db, memory["id"])
        if allowed and self.group["session_id"] not in allowed:
            return False
        ids = memory_source_ids(self.db, memory["id"])
        try:
            rows = self.priors("event:" + eid for eid in ids)
        except RuntimeErrorBase as exc:
            if str(exc) == "memory_recall_source_unavailable":
                return False
            raise
        first = rows.get("event:" + memory["source_event_id"])
        if not first or any(r["session_id"] != first["session_id"] for r in rows.values()):
            return False
        if first["source_turn_id"] == first["turn_id"]:
            source = find_turn(self.db, "event", memory["source_event_id"])
            return bool(
                source
                and source["session_id"] == first["session_id"]
                and memory_usable(self.db, source, memory)
            )
        # A manually published fact may cite an input which was transferred before
        # it had a physical turn. Require its completed answer and exact, single
        # user citation. Other kinds of memory keep their normal fact policy.
        if (
            len(rows) != 1
            or first["role"] != "user"
            or not usable_fact(self.db, memory)
            or self.db.execute("SELECT 1 FROM memory_facts WHERE memory_id=?", (memory["id"],)).fetchone()
        ):
            return False
        return bool(
            self.db.execute(
                """SELECT 1 FROM owner_dialogue_members m
            JOIN owner_dialogue_groups src ON src.id=m.source_group
            JOIN owner_dialogue_groups dest ON dest.id=m.reply_group
            JOIN turns t ON t.id=dest.turn_id
            JOIN chatlog.memory_citations c ON c.event_id=m.event_id AND c.digest=m.digest
                AND c.origin_hash=m.origin_hash AND c.role='user'
            WHERE m.event_id=? AND t.id=? AND t.status='completed' AND t.cancelled_at IS NULL
              AND src.successor IS NOT NULL AND src.stream=dest.stream AND src.session_id=?
              AND c.owner=?""",
                (first["event_id"], first["turn_id"], first["session_id"], "fact:" + memory["id"]),
            ).fetchone()
        )

    def anchors(self):
        return {
            "event:" + r[0]
            for r in self.db.execute(
                """SELECT m.source_event_id
            FROM temp.chat_memory_facts m JOIN temp.chat_history_events e ON e.id=m.source_event_id
            WHERE m.persona_id=? AND m.status='active' AND m.created_at<=?
            AND e.archive_seq<? AND e.session_id IN (SELECT value FROM json_each(?))""",
                (self.pid, self.current[0]["recorded_at"], self.pin["first"], encoded(list(self.scopes))),
            )
        }
