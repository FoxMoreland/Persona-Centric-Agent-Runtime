"""Time-aware source observations and scoped filing of Search V2 passages."""

import json
import time
from datetime import UTC, datetime

from persona_runtime.memory import recall_policy
from persona_runtime.persistence.archive import encoded, fingerprint
from persona_runtime.foundation.models import RuntimeErrorBase, identifier

SCHEMA = """
CREATE TABLE web_filing_settings(
    id INTEGER PRIMARY KEY CHECK(id=1), enabled INTEGER NOT NULL DEFAULT 1,
    revision INTEGER NOT NULL DEFAULT 0, generation INTEGER NOT NULL DEFAULT 0,
    last_request REAL NOT NULL DEFAULT 0, backfill_cursor INTEGER NOT NULL DEFAULT 0,
    last_success REAL, paused TEXT, raw_recall INTEGER NOT NULL DEFAULT 0);
INSERT INTO web_filing_settings(id) VALUES(1);
CREATE TABLE web_search_activity(turn_id TEXT PRIMARY KEY REFERENCES turns(id) ON DELETE CASCADE);
CREATE TABLE web_observations(
    id TEXT PRIMARY KEY, turn_id TEXT NOT NULL REFERENCES turns(id) ON DELETE CASCADE,
    source_id TEXT NOT NULL, operation TEXT NOT NULL, raw_sha256 TEXT NOT NULL,
    acquired REAL, published TEXT, updated TEXT, scope TEXT NOT NULL);
CREATE INDEX web_observation_turn ON web_observations(turn_id,source_id);
CREATE TABLE web_filing_passages(
    fact_id TEXT PRIMARY KEY REFERENCES local_knowledge_facts(id) ON DELETE CASCADE,
    observation TEXT NOT NULL REFERENCES web_observations(id) ON DELETE CASCADE,
    scope TEXT NOT NULL, content_key TEXT NOT NULL, anchor REAL, priority REAL NOT NULL DEFAULT 0.65,
    state TEXT NOT NULL, backfill INTEGER NOT NULL);
CREATE INDEX web_filing_duplicates ON web_filing_passages(scope,content_key,state);
CREATE INDEX web_filing_pending ON web_filing_passages(state,backfill,scope);
CREATE TABLE web_filing_families(id TEXT PRIMARY KEY);
CREATE TABLE web_filing_revisions(
    family TEXT NOT NULL REFERENCES web_filing_families(id), id TEXT NOT NULL, first_acquired REAL,
    PRIMARY KEY(family,id));
CREATE TABLE web_filing_links(
    fact_id TEXT NOT NULL REFERENCES web_filing_passages(fact_id) ON DELETE CASCADE,
    start INTEGER NOT NULL, end INTEGER NOT NULL, family TEXT NOT NULL, revision TEXT NOT NULL,
    effective TEXT, updated TEXT, PRIMARY KEY(fact_id,start,end),
    FOREIGN KEY(family,revision) REFERENCES web_filing_revisions(family,id));
CREATE INDEX web_filing_family ON web_filing_links(family,revision);
CREATE TABLE web_filing_uses(
    turn_id TEXT NOT NULL REFERENCES turns(id) ON DELETE CASCADE, revision TEXT NOT NULL, adopted REAL NOT NULL,
    PRIMARY KEY(turn_id,revision));
CREATE INDEX web_filing_use_lookup ON web_filing_uses(revision);
CREATE TABLE web_filing_jobs(
    id TEXT PRIMARY KEY, scope TEXT NOT NULL, started REAL NOT NULL, generation INTEGER NOT NULL,
    state TEXT NOT NULL, input_json TEXT NOT NULL, response TEXT, usage TEXT, contract TEXT NOT NULL,
    owner_turn TEXT NOT NULL REFERENCES turns(id) ON DELETE CASCADE);
CREATE INDEX web_filing_jobs_state ON web_filing_jobs(state, started);
"""


def new_search(db, tid, now=None):
    if db.execute(
        "INSERT OR IGNORE INTO web_search_activity VALUES(?)", (tid,)
    ).rowcount:
        db.execute(
            "UPDATE web_filing_settings SET generation=generation+1,last_request=max(last_request,?)",
            (time.time() if now is None else now,),
        )


def page_updated(body):
    """Read a page's explicitly zoned modification timestamp, if present."""
    import re
    from datetime import timedelta, timezone

    match = re.search(
        r"(?im)^[ \t]*(?:最后更新|更新时间|last updated|last modified|dateModified)[：: \t]+"
        r"(\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2})?)\s*"
        r"(Z|[+-]\d{2}:\d{2}|[（(]?UTC([+-])(\d{1,2})(?::([0-5]\d))?[）)]?)(?![:\d])",
        (body or "")[:8192],
    )
    if not match:
        return None
    try:
        value = datetime.fromisoformat(match[1])
        zone = (
            timezone(
                (1 if match[3] == "+" else -1)
                * timedelta(hours=int(match[4]), minutes=int(match[5] or 0))
            )
            if match[3]
            else datetime.fromisoformat(match[1] + match[2]).tzinfo
        )
        return value.replace(tzinfo=zone).astimezone(UTC).isoformat()
    except ValueError:
        return None


def observe(db, report, sources, *, historical=False):
    owner = report["owner"]
    tid = owner["turn"]
    scope = fingerprint(
        [
            owner[k]
            for k in (
                "instance",
                "persona",
                "session",
                "consent_revision",
                "recipient_hash",
                "public_scope",
            )
        ]
    )
    calls = {c["operation"]: c for c in report["calls"] if c["state"] == "complete"}
    row = db.execute(
        "SELECT fact_ids FROM knowledge_study_commits WHERE turn_id=?", (tid,)
    ).fetchone()
    if not row:
        return
    facts = {}
    for ident, spec, url, digest in db.execute(
        """SELECT f.id,f.spec_json,d.url,d.sha256 FROM local_knowledge_facts f
            JOIN local_knowledge_documents d ON d.id=f.document_id
            WHERE f.id IN (SELECT value FROM json_each(?)) AND f.withdrawn=0""",
        (row[0],),
    ):
        parsed = json.loads(spec)
        binding = parsed.get("turn_source")
        if binding and binding[0] == tid:
            facts.setdefault(binding[1], []).append(
                (ident, fingerprint([url, digest, parsed["start"], parsed["end"]]))
            )
    if not historical and facts:
        # A new batch can supply a missing neighbour for observations not assigned previously.
        db.execute(
            """UPDATE web_filing_passages SET state='pending',backfill=1
            WHERE scope=? AND state IN ('invalid','partial') AND NOT EXISTS
            (SELECT 1 FROM web_filing_links l WHERE l.fact_id=web_filing_passages.fact_id)""",
            (scope,),
        )
    for source in sources:
        key = source["id"]
        for ref in report["source_refs"].get(key, []):
            call = calls.get(ref["operation"])
            if not call or call["raw_sha256"] != ref["raw_sha256"]:
                continue
            acquired = (
                datetime.fromisoformat(call["finished"]).timestamp()
                if call["finished"]
                else None
            )
            ident = fingerprint([tid, key, ref])
            db.execute(
                "INSERT OR IGNORE INTO web_observations VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    ident,
                    tid,
                    key,
                    ref["operation"],
                    ref["raw_sha256"],
                    acquired,
                    source.get("date"),
                    source.get("updated_at") or page_updated(source.get("content")),
                    scope,
                ),
            )
            db.executemany(
                """INSERT OR IGNORE INTO web_filing_passages
                (fact_id,observation,scope,content_key,anchor,state,backfill) VALUES(?,?,?,?,?,'pending',?)""",
                [
                    (fact, ident, scope, content_key, acquired, int(historical))
                    for fact, content_key in facts.get(key, ())
                ],
            )


def copy_exact(db):
    pairs = db.execute("""WITH pending AS (SELECT fact_id,scope,content_key FROM web_filing_passages
        WHERE state='pending' ORDER BY backfill,rowid LIMIT 32)
        SELECT p.fact_id,(SELECT d.fact_id FROM web_filing_passages d
        WHERE d.scope=p.scope AND d.content_key=p.content_key AND d.state='done' LIMIT 1) original
        FROM pending p WHERE original IS NOT NULL""").fetchall()
    for current, original in pairs:
        db.execute(
            """INSERT INTO web_filing_links SELECT ?,start,end,family,revision,effective,updated
            FROM web_filing_links WHERE fact_id=?""",
            (current, original),
        )
        db.execute(
            "UPDATE web_filing_passages SET state='done' WHERE fact_id=?", (current,)
        )


def backfill(db):
    cursor = db.execute("SELECT backfill_cursor FROM web_filing_settings").fetchone()[0]
    if cursor < 0:
        return
    rows = db.execute(
        """SELECT k.rowid,k.value,r.sources_json FROM knowledge_control k
        JOIN private_lookup_records r ON k.key='private.search_v2.handoff.'||r.turn_id
        WHERE k.rowid>? ORDER BY k.rowid LIMIT 8""",
        (cursor,),
    ).fetchall()
    if not rows:
        db.execute("UPDATE web_filing_settings SET backfill_cursor=-1")
    for pos, raw, sources in rows:
        report = json.loads(raw)
        bound = db.execute(
            "SELECT value FROM knowledge_control WHERE key=?",
            ("private.search_v2.bound." + report["owner"]["turn"],),
        ).fetchone()
        if (
            bound
            and fingerprint(json.loads(bound[0])) == report["binding"]
            and report["state"] in ("complete", "partial")
            and fingerprint(json.loads(sources)) == report["sources_sha256"]
        ):
            observe(db, report, json.loads(sources), historical=True)
        db.execute("UPDATE web_filing_settings SET backfill_cursor=?", (pos,))


RETRYABLE_PASSAGES = """state IN ('invalid','partial') AND NOT EXISTS
    (SELECT 1 FROM web_filing_links WHERE fact_id=web_filing_passages.fact_id)"""

MANUAL_REQUEST = "private.web_filing.manual_request"
AWAITING_MANUAL = "private.web_filing.awaiting_manual"
FILING_PROGRESS = "private.web_filing.progress"


def manual_state(db):
    flags = {
        row[0]
        for row in db.execute(
            "SELECT key FROM knowledge_control WHERE key IN (?,?)",
            (MANUAL_REQUEST, AWAITING_MANUAL),
        )
    }
    return MANUAL_REQUEST in flags, AWAITING_MANUAL in flags


def search_in_progress(db):
    return bool(db.execute("""SELECT 1 FROM web_search_activity a JOIN turns t ON t.id=a.turn_id
        WHERE t.status IN ('queued','running') AND t.cancelled_at IS NULL LIMIT 1""").fetchone())


def has_work(db):
    return bool(
        db.execute("""SELECT 1 FROM web_filing_settings WHERE backfill_cursor>=0
        UNION ALL SELECT 1 FROM web_filing_passages WHERE state='pending'
        UNION ALL SELECT 1 FROM web_filing_jobs WHERE state IN ('sending','received') LIMIT 1""").fetchone()
    )


def filing_counts(db):
    counts = dict(
        db.execute("SELECT state,count(*) FROM web_filing_passages GROUP BY state")
    )
    in_progress = db.execute("""SELECT coalesce(sum(json_array_length(input_json,'$.incoming')),0)
        FROM web_filing_jobs WHERE state IN ('sending','received')""").fetchone()[0]
    remaining = counts.get("pending", 0) + in_progress
    return counts, in_progress, max(0, sum(counts.values()) - remaining)


def progress_record(db):
    row = db.execute(
        "SELECT value FROM knowledge_control WHERE key=?", (FILING_PROGRESS,)
    ).fetchone()
    return json.loads(row[0]) if row else None


def progress_view(record, counts, in_progress, settled):
    if not record or record["state"] == "complete":
        return record
    processed = max(0, settled - record["initial_settled"])
    filed = max(0, counts.get("done", 0) - record["initial_done"])
    return {
        **record,
        "processed": processed,
        "filed": filed,
        "total": processed + counts.get("pending", 0) + in_progress,
        "unfiled": max(0, processed - filed),
    }


def start_progress(db, *, restart=False):
    record = progress_record(db)
    if not restart and record and record["state"] == "running":
        return
    counts, _, settled = filing_counts(db)
    record = {
        "id": identifier(),
        "state": "running",
        "initial_settled": settled,
        "initial_done": counts.get("done", 0),
    }
    db.execute(
        "INSERT OR REPLACE INTO knowledge_control VALUES (?,?)",
        (FILING_PROGRESS, encoded(record)),
    )


def finish_progress_if_settled(db):
    record = progress_record(db)
    if (not record or record["state"] != "running") and not manual_state(db)[0]:
        return
    if has_work(db):
        return
    db.execute("DELETE FROM knowledge_control WHERE key=?", (MANUAL_REQUEST,))
    if record and record["state"] == "running":
        view = progress_view(record, *filing_counts(db))
        if view["processed"]:
            view["state"] = "complete"
            db.execute(
                "UPDATE knowledge_control SET value=? WHERE key=?",
                (encoded(view), FILING_PROGRESS),
            )
        else:
            db.execute("DELETE FROM knowledge_control WHERE key=?", (FILING_PROGRESS,))


def request_now(store):
    with store.connection(write=True) as db:
        settings = status(db)
        if settings["can_run_now"]:
            # A click creates one retry pass. Results from this pass can only be retried by a later request.
            released = db.execute(
                "UPDATE web_filing_passages SET state='pending' WHERE "
                + RETRYABLE_PASSAGES
            ).rowcount
            from persona_runtime.foundation.config import ConfigStore
            from persona_runtime.retrieval.knowledge_filing_worker import contract
            try:
                paused = None if contract(store, ConfigStore(store.paths)) else "等待整合模型输入登记"
            except (OSError, ValueError, KeyError, TypeError, RuntimeErrorBase):
                paused = "请核对整合模型登记与接收方设置"
            db.execute("UPDATE web_filing_settings SET paused=?", (paused,))
            start_progress(db, restart=bool(released))
            db.execute(
                "INSERT OR IGNORE INTO knowledge_control VALUES (?, 'true')",
                (MANUAL_REQUEST,),
            )
            db.execute("DELETE FROM knowledge_control WHERE key=?", (AWAITING_MANUAL,))
        return status(db)


def status(db):
    row = dict(db.execute("SELECT * FROM web_filing_settings WHERE id=1").fetchone())
    manual, awaiting = manual_state(db)
    retryable = db.execute(
        "SELECT count(*) FROM web_filing_passages WHERE " + RETRYABLE_PASSAGES
    ).fetchone()[0]
    counts, in_progress, settled = filing_counts(db)
    pending = counts.get("pending", 0)
    return {
        **row,
        "manual_requested": manual,
        "waiting_for_search": manual and search_in_progress(db),
        "awaiting_manual": awaiting,
        "can_run_now": bool(
            row["enabled"]
            and not row["raw_recall"]
            and not manual
            and (retryable or has_work(db))
        ),
        "enabled": bool(row["enabled"]),
        "unknown": db.execute(
            "SELECT count(*) FROM web_filing_jobs WHERE state='unknown'"
        ).fetchone()[0],
        "pending": pending,
        "in_progress": in_progress,
        "retryable": retryable,
        "failed": counts.get("failed", 0),
        "filed": counts.get("done", 0),
        "progress": progress_view(progress_record(db), counts, in_progress, settled),
    }


def manage(store, enabled=None, expected_revision=None):
    with store.connection(write=enabled is not None) as db:
        return (
            status(db) if enabled is None else configure(db, enabled, expected_revision)
        )


def configure(db, enabled, expected_revision):
    if type(enabled) is not bool or type(expected_revision) is not int:
        raise RuntimeErrorBase("invalid_filing_settings")
    if not db.execute(
        """UPDATE web_filing_settings SET enabled=?,revision=revision+1,
        generation=generation+1 WHERE revision=?""",
        (enabled, expected_revision),
    ).rowcount:
        live = status(db)
        if live["revision"] == expected_revision + 1 and live["enabled"] == enabled:
            return live
        raise RuntimeErrorBase("version_conflict")
    if not enabled:
        db.execute("DELETE FROM knowledge_control WHERE key=?", (MANUAL_REQUEST,))
        db.execute(
            """DELETE FROM knowledge_control
            WHERE key=? AND json_extract(value,'$.state')='running'""",
            (FILING_PROGRESS,),
        )
    return status(db)


def decorate(db, rows, *, pins=False):
    if (
        not rows
        or not pins
        and db.execute("SELECT raw_recall FROM web_filing_settings").fetchone()[0]
    ):
        return
    by_id = {r["id"]: r for r in rows}
    sql = """SELECT p.fact_id,p.anchor,p.priority,l.start,l.end,l.family,l.revision,l.effective,l.updated,
        o.acquired,o.updated FROM web_filing_passages p JOIN web_observations o ON o.id=p.observation
        LEFT JOIN web_filing_links l ON l.fact_id=p.fact_id
        WHERE p.fact_id IN (SELECT value FROM json_each(?))"""
    for (
        ident,
        anchor,
        strength,
        start,
        end,
        family,
        rev,
        effective,
        updated,
        acquired,
        page_time,
    ) in db.execute(sql, (encoded(list(by_id)),)):
        r = by_id[ident]
        r["_age"] = (anchor, strength)
        r["_observed"] = acquired
        r["_page_time"] = page_time
        if family:
            r.setdefault("_links", []).append(
                (start, end, family, rev, effective, updated, acquired)
            )


def remember_consumption(db, turn, research):
    if not research:
        return
    ids = {r["id"] for r in research.get("facts", ())}
    sources = (research.get("lookup_material") or {}).get("sources", ())
    for url, text, ident in db.execute(
        """SELECT d.url,json_extract(f.spec_json,'$.quote'),p.fact_id
        FROM web_observations o JOIN web_filing_passages p ON p.observation=o.id
        JOIN local_knowledge_facts f ON f.id=p.fact_id JOIN local_knowledge_documents d ON f.document_id=d.id
        WHERE o.turn_id=?""",
        (turn["id"],),
    ):
        if any(s["url"] == url and text in s["text"] for s in sources):
            ids.add(ident)
    db.executemany(
        "INSERT OR IGNORE INTO web_filing_uses VALUES(?,?,?)",
        [
            (turn["id"], key, datetime.fromisoformat(turn["created_at"]).timestamp())
            for key in ids
        ],
    )


def weights(db, rows):
    identifiers = [r["id"] for r in rows]
    events = {}
    for key, tid, at in db.execute(
        """SELECT u.revision,u.turn_id,u.adopted FROM web_filing_uses u
        JOIN turns t ON t.id=u.turn_id WHERE t.status='completed' AND t.error_code IS NULL
        AND (u.revision IN (SELECT value FROM json_each(?))
        OR substr(u.revision,1,instr(u.revision,'@')-1) IN (SELECT value FROM json_each(?)))""",
        (encoded(identifiers), encoded(identifiers)),
    ):
        events.setdefault(key, {})[tid] = at
    last = db.execute(
        "SELECT effective_epoch FROM recall_support_clock WHERE singleton=1"
    ).fetchone()
    now, _ = recall_policy.clock(last[0] if last else None, time.time())
    for r in rows:
        r["_now"] = now
    return events


def segments(rows, requested=None, events=None):
    wanted = set(requested or ())
    out = []
    for row in rows:
        if row["id"] in wanted:
            out.append(row)
        links = sorted(row.get("_links", []))
        if not links:
            if not wanted:
                out.append(row)
            continue
        cursor = 0
        parts = []
        for start, end, family, revision, effective, updated, acquired in links:
            if cursor < start:
                parts.append((cursor, start, None, None, None, None, None))
            parts.append((start, end, family, revision, effective, updated, acquired))
            cursor = end
        if cursor < len(row["text"]):
            parts.append((cursor, len(row["text"]), None, None, None, None, None))
        for start, end, family, revision, effective, updated, acquired in parts:
            key = f"{row['id']}@{start}-{end}"
            text = row["text"][start:end]
            if (
                not text.strip()
                or (family is None and not any(ch.isalnum() for ch in text))
                or wanted
                and key not in wanted
            ):
                continue
            piece = dict(
                row,
                id=key,
                text=text,
                value=text,
                span=[row["span"][0] + start, row["span"][0] + end],
            )
            piece["_context"] = (row["text"], row["span"])
            if family:
                piece.update(
                    _family=family,
                    _revision=revision,
                    _observed=acquired,
                    _source_time=updated or row.get("_page_time") or row.get("date"),
                )
            out.append(piece)
    # Replayed copies share their first capture and adoption clock inside the readable scope.
    groups = {}
    for r in out:
        if "_age" not in r:
            continue
        group = r.get("_revision") or fingerprint([r["url"], r["text"]])
        groups.setdefault(group, []).append(r)
    for members in groups.values():
        anchors = [r["_age"][0] for r in members if r["_age"][0] is not None]
        if not anchors:
            continue
        first_capture = min(anchors)
        anchor = first_capture
        uses = {}
        for r in members:
            for key in (r["id"], r["id"].split("@")[0]):
                uses.update((events or {}).get(key, {}))
        strength = recall_policy.INITIAL_PRIORITY
        for at in sorted(uses.values()):
            strength, anchor = recall_policy.reinforce(
                "native",
                strength,
                anchor,
                max(at, anchor),
                recall_policy.ALPHAS["context_adopted"],
            )
        for r in members:
            r["_age"] = (anchor, strength)
            r["_first_capture"] = first_capture
    return out


def moment(text):
    if not text:
        return None
    try:
        value = text if isinstance(text, datetime) else datetime.fromisoformat(text)
        return (value if value.tzinfo else value.replace(tzinfo=UTC)).timestamp()
    except (ValueError, TypeError):
        return None


def query_cutoff(question):
    import re
    from datetime import timedelta

    explicit = re.search(
        r"(\d{4})[-年](\d{1,2})[-月](\d{1,2})(?:日)?(?:[ T](\d{1,2}):(\d{2}))?",
        question,
    )
    cutoff = None
    if explicit and re.search(
        r"截至|当时|那时|那天.*知道|as[ -]of|at the time", question, re.IGNORECASE
    ):
        from datetime import timezone

        year, month, day, hour, minute = explicit.groups()
        try:
            end = datetime(
                int(year),
                int(month),
                int(day),
                int(hour or 23),
                int(minute or 59),
                59,
                tzinfo=timezone(timedelta(hours=8)),
            )
            cutoff = end.timestamp()
        except ValueError:
            pass
    return cutoff


def requested_urls(question):
    import re

    from persona_runtime.retrieval.knowledge_revisions import canonical_url

    result = set()
    for link in re.findall(r"https?://[^\s<>，。；！？）)]+", question):
        try:
            result.add(canonical_url(link.rstrip(".,;!?")))
        except (ValueError, AttributeError):
            continue
    return result


def revisions_for_query(rows, question, *, as_of=None):
    cutoff = as_of if as_of is not None else query_cutoff(question)
    urls = requested_urls(question)
    visible = []
    heads = {}
    page_times = {}
    for row in rows:
        seen = row.get("_observed") or moment(row.get("verified_at"))
        if cutoff is not None and seen and seen > cutoff:
            continue
        visible.append(row)
        if (
            row.get("source_kind") == "page_content"
            and row.get("_age")
            and seen is not None
        ):
            page = (row["url"], row.get("_permission"), row.get("_body"))
            date = moment(row.get("_page_time")) or seen
            stamp = (date, seen)
            page_times[page] = min(page_times.get(page, stamp), stamp)
        if "_family" in row and row["url"] not in urls:
            date = moment(row.get("_source_time")) or seen or 0
            key = (row["_family"], row["_revision"])
            heads[key] = min(heads.get(key, date), date)
    latest = {}
    for (family, revision), stamp in heads.items():
        latest[family] = max(latest.get(family, stamp), stamp)
    newest = {}
    for (url, scope, digest), observed in page_times.items():
        newest[url, scope] = max(newest.get((url, scope), observed), observed)
    newest_families = set()
    for row in visible:
        pair = (row["url"], row.get("_permission"))
        page = (*pair, row.get("_body"))
        if (
            row.get("_family")
            and page in page_times
            and page_times[page] == newest[pair]
        ):
            newest_families.add((*pair, row["_family"]))
    visible = [
        r
        for r in visible
        if r.get("source_kind") != "page_content"
        or (
            "_family" in r
            and (r["url"], r.get("_permission"), r["_family"]) not in newest_families
        )
        or (r["url"], r.get("_permission"), r.get("_body")) not in page_times
        or page_times[r["url"], r.get("_permission"), r.get("_body")]
        == newest[r["url"], r.get("_permission")]
    ]
    selected = [
        r
        for r in visible
        if "_family" not in r
        or r["url"] in urls
        or heads.get((r["_family"], r["_revision"])) == latest.get(r["_family"])
    ]
    return selected


def priority(row, now):
    anchor, strength = row.get("_age", (None, 0))
    return (
        recall_policy.priority("native", strength, anchor, row.get("_now", now))
        if anchor is not None
        else 0
    )


def recent_material(ranked, limit):
    """Keep recent independent pages represented within the nearest semantic neighbours."""
    if not ranked or not any(row.get("_family") for _, row in ranked):
        return ranked
    near = sorted(ranked, key=lambda item: -item[0])[: max(1, 3 * limit)]

    def source_time(row):
        return (
            moment(row.get("_page_time") or row.get("date"))
            or row.get("_first_capture")
            or row.get("_observed")
            or 0
        )

    choices = sorted(
        near,
        key=lambda item: (source_time(item[1]), bool(item[1].get("_family")), item[0]),
        reverse=True,
    )
    chosen = []
    sources = set()
    for item in choices:
        url = item[1]["url"]
        if url not in sources:
            chosen.append(item)
            sources.add(url)
            if len(chosen) >= min(2, limit):
                break
    identifiers = {row["id"] for _, row in chosen}
    return chosen + [item for item in ranked if item[1]["id"] not in identifiers]


def order(scored, now=None):
    now = time.time() if now is None else now

    def key(item):
        score, row = item
        weight = priority(row, now)
        return (
            -int(score / 0.03),
            -(weight >= recall_policy.ACTIVE_THRESHOLD),
            -weight,
            -score,
            row["id"],
        )

    return sorted(scored, key=key)
