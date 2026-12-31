"""Idle-time filing of public Search V2 observations."""

import asyncio
import json
import time
from datetime import UTC
from hashlib import sha256

from persona_runtime.retrieval import knowledge_filing as filing
from persona_runtime.retrieval import semantic_knowledge as semantic
from persona_runtime.persistence.archive import encoded, fingerprint
from persona_runtime.foundation.call_limits import CallLimitPending, take
from persona_runtime.characters.character_embedding import safe_path
from persona_runtime.providers.deepseek_native_contract import official_endpoint, private_research_model
from persona_runtime.operations.instance import current_process_identity, process_identity_alive
from persona_runtime.foundation.models import RuntimeErrorBase, identifier
from persona_runtime.retrieval.web.search_v2_knowledge import _live_base, handoff


def idle(db, now, *, manual_only=False):
    settings = db.execute(
        "SELECT enabled,raw_recall,last_request,generation FROM web_filing_settings"
    ).fetchone()
    if not settings[0] or settings[1]:
        return None
    manual, awaiting = filing.manual_state(db)
    if awaiting or (not manual and (manual_only or now - settings[2] < 1800)):
        return None
    return None if filing.search_in_progress(db) else settings[3]



def contract(store, config):
    path = safe_path(
        store.paths.home,
        store.paths.home / "private/knowledge-filing/registration.json",
    )
    if not path.is_file():
        return None
    record = json.loads(path.read_text(encoding="utf-8"))
    model = private_research_model(config)
    digest = sha256(record["document"].encode()).hexdigest()
    if (
        record["instance"] != config.load()["instance_id"]
        or record["sha256"] != digest
        or record.get("account")
        != config.load().get("private_research_account", "main")
        or record["endpoint"] != official_endpoint(model)
    ):
        raise RuntimeErrorBase("filing_contract_changed")
    spec = json.loads(record["document"])
    return digest, spec["system"], model | {"_json_output": True}, spec["version"]


def check_wire(model, messages):
    from persona_runtime.providers.provider_compat import build_request

    wire, _ = build_request(model, messages)
    if (
        wire.get("messages") != messages
        or wire.get("tools")
        or wire.get("response_format") != {"type": "json_object"}
    ):
        raise RuntimeErrorBase("filing_contract_changed")


def available(db, config, tid, ids=None):
    receipt = handoff(db, tid)
    if not receipt:
        return {}
    owner = receipt["owner"]
    base = _live_base(db, config, owner)
    if not base:
        return {}
    turn = db.execute("SELECT * FROM turns WHERE id=?", (tid,)).fetchone()
    rows = semantic.recall_rows(db, dict(turn), base, ids=ids, filing=False)
    public = {
        r["id"]: r
        for r in rows
        if "_age" in r and r["source_kind"] in ("page_content", "search_summary")
    }
    origins = db.execute(
        """SELECT p.fact_id,o.turn_id FROM web_filing_passages p
        JOIN web_observations o ON o.id=p.observation
        WHERE p.fact_id IN (SELECT value FROM json_each(?))""",
        (encoded(list(public)),),
    )
    permissions = {tid: True}
    allowed = {}
    for key, origin in origins:
        if origin not in permissions:
            source = handoff(db, origin)
            permissions[origin] = bool(
                source and _live_base(db, config, source["owner"])
            )
        if permissions[origin]:
            allowed[key] = public[key]
    return allowed


def packet(rows, inputs, candidates):
    def source(key):
        row = rows[key]
        return {
            "id": key,
            "text": row["text"],
            "title": row["title"],
            "url": row["url"],
            "published": row["date"],
            "acquired": row["verified_at"],
            "links": [
                {
                    "start": l[0],
                    "end": l[1],
                    "family": l[2],
                    "revision": l[3],
                    "effective": l[4],
                    "updated": l[5],
                }
                for l in row.get("_links", [])
            ],
        }

    return {
        "incoming": [source(k) for k in inputs],
        "candidates": [source(k) for k in candidates],
    }


def validated(raw, data, job, version="web-filing-v1", issues=None):
    from datetime import datetime

    entries = json.loads(raw)["entries"]
    if not isinstance(entries, list):
        raise TypeError("filing_entries")
    incoming = data["incoming"]
    wanted = {r["id"]: r["text"] for r in incoming}
    families = {l["family"] for r in data["candidates"] for l in r["links"]}
    revisions = {
        (l["family"], l["revision"]) for r in data["candidates"] for l in r["links"]
    }
    source_text = dict(wanted)
    occupied = {key: [] for key in wanted}
    links = []
    rejected = issues if issues is not None else []
    for entry in entries:
        try:
            if version == "web-filing-v2":
                i = entry.get("i")
                ident = (
                    incoming[i - 1]["id"]
                    if type(i) is int and 1 <= i <= len(incoming)
                    else None
                )
            else:
                ident = entry["id"]
            if version != "web-filing-v2" and ident not in source_text:
                raise ValueError("filing_input_ref")
            parts = entry["parts"]
            if not isinstance(parts, list):
                raise TypeError("filing_parts")
        except (KeyError, TypeError, ValueError) as exc:
            rejected.append(type(exc).__name__)
            continue
        for p in parts:
            key_id = ident
            text = source_text.get(key_id, "")
            try:
                if version == "web-filing-v2":
                    quote = p["quote"]
                    if not isinstance(quote, str) or not quote.strip():
                        raise ValueError("filing_quote")
                    if quote not in text:
                        hits = [
                            key for key, body in source_text.items() if quote in body
                        ]
                        if len(hits) != 1:
                            raise ValueError("filing_quote")
                        key_id = hits[0]
                        text = source_text[key_id]
                    start = text.find(quote)
                    if start < 0 or text.find(quote, start + 1) >= 0:
                        raise ValueError("filing_quote")
                    stop = start + len(quote)
                else:
                    start, stop = p["start"], p["end"]
                if (
                    type(start) != int
                    or type(stop) != int
                    or not 0 <= start < stop <= len(text)
                ):
                    raise ValueError("filing_span")
                accepted = occupied[key_id]
                if any(start < end and stop > beg for beg, end in accepted):
                    raise ValueError("filing_overlap")
                family, revision = p["family"], p["revision"]
                if (
                    isinstance(family, str)
                    and family.startswith("new:")
                    and 4 < len(family) <= 80
                ):
                    family = fingerprint([job, "family", family])
                elif family not in families:
                    raise ValueError("filing_family")
                if version == "web-filing-v2" and (
                    revision is None
                    or type(revision) is int
                    or isinstance(revision, str)
                    and revision.isdecimal()
                    and len(revision) <= 10
                ):
                    revision = fingerprint(
                        [family, "unversioned"]
                        if revision is None
                        else [job, family, str(revision)]
                    )
                elif (
                    isinstance(revision, str)
                    and revision.startswith("new:")
                    and 4 < len(revision) <= 80
                ):
                    revision = fingerprint([job, family, revision])
                elif (family, revision) not in revisions:
                    raise ValueError("filing_revision")
                dates = []
                for key in ("effective", "updated"):
                    value = p.get(key)
                    if value is not None:
                        parsed = datetime.fromisoformat(value)
                        if parsed.tzinfo is None:
                            raise ValueError("filing_timezone")
                        value = parsed.astimezone(UTC).isoformat()
                    dates.append(value)
                accepted.append((start, stop))
                wanted.pop(key_id, None)
                links.append((key_id, start, stop, family, revision, *dates))
            except (KeyError, TypeError, ValueError, OverflowError) as exc:
                rejected.append(str(exc)[:100])
    if wanted:
        rejected.append("filing_incomplete")
    if rejected and not links:
        raise ValueError("filing_no_valid_anchors")
    return links


def apply_received(db, job, scoped, data):
    details = json.loads(job["input_json"])
    ids = details["incoming"]
    if data is None or fingerprint(data) != details["digest"]:
        db.execute("UPDATE web_filing_jobs SET state='stale' WHERE id=?", (job["id"],))
        db.executemany(
            "UPDATE web_filing_passages SET state='pending' WHERE fact_id=?",
            [(k,) for k in ids],
        )
        return
    try:
        issues = []
        links = validated(job["response"], data, job["id"], details["version"], issues)
    except (KeyError, ValueError, TypeError, AttributeError, IndexError):
        db.execute(
            "UPDATE web_filing_jobs SET state='invalid' WHERE id=?", (job["id"],)
        )
        db.executemany(
            "UPDATE web_filing_passages SET state='invalid' WHERE fact_id=?",
            [(k,) for k in ids],
        )
        db.execute("UPDATE web_filing_settings SET paused='归并输出结构有误，原文可读'")
        return
    for ident, _, _, family, revision, _, _ in links:
        captured = scoped[ident]["_age"][0]
        db.execute("INSERT OR IGNORE INTO web_filing_families VALUES(?)", (family,))
        db.execute(
            """INSERT INTO web_filing_revisions VALUES(?,?,?)
            ON CONFLICT(family,id) DO UPDATE SET first_acquired=CASE
            WHEN excluded.first_acquired IS NULL THEN first_acquired
            WHEN first_acquired IS NULL THEN excluded.first_acquired
            ELSE min(first_acquired,excluded.first_acquired) END""",
            (family, revision, captured),
        )
    db.executemany("INSERT INTO web_filing_links VALUES(?,?,?,?,?,?,?)", links)
    covered = {link[0] for link in links}
    db.executemany(
        "UPDATE web_filing_passages SET state=? WHERE fact_id=?",
        [("done" if k in covered else "partial", k) for k in ids],
    )
    db.execute(
        "UPDATE web_filing_jobs SET state=? WHERE id=?",
        ("partial" if issues else "done", job["id"]),
    )
    db.execute(
        "UPDATE web_filing_settings SET last_success=?,paused=?",
        (time.time(), "部分区间保留原文" if issues else None),
    )


async def tick(engine, *, manual_only=False):
    now = time.time()
    store = engine.store
    with store.connection(write=True) as db:
        filing.finish_progress_if_settled(db)
        generation = idle(db, now, manual_only=manual_only)
        if generation is None:
            return
        filing.backfill(db)
        if filing.has_work(db):
            filing.start_progress(db)
        filing.copy_exact(db)
        filing.finish_progress_if_settled(db)
        active = db.execute(
            "SELECT * FROM web_filing_jobs WHERE state='sending' LIMIT 1"
        ).fetchone()
        if active:
            if not process_identity_alive(json.loads(active["input_json"])["process"]):
                db.execute(
                    "UPDATE web_filing_jobs SET state='unknown' WHERE id=?",
                    (active["id"],),
                )
                db.execute(
                    "UPDATE web_filing_settings SET paused='有调用回执未知，等待对账'"
                )
            return
        if (
            not db.execute(
                "SELECT 1 FROM web_filing_passages WHERE state='pending' LIMIT 1"
            ).fetchone()
            and not db.execute(
                "SELECT 1 FROM web_filing_jobs WHERE state='received' LIMIT 1"
            ).fetchone()
        ):
            return
        try:
            signed = contract(store, engine.config)
        except (OSError, ValueError, KeyError, RuntimeErrorBase):
            db.execute(
                "UPDATE web_filing_settings SET paused='请核对整合模型登记与接收方设置'"
            )
            return
        if not signed:
            db.execute(
                "UPDATE web_filing_settings SET paused='等待整合模型输入登记'"
            )
            return
        previous = db.execute(
            "SELECT * FROM web_filing_jobs WHERE state='received' ORDER BY started LIMIT 1"
        ).fetchone()
        if previous:
            details = json.loads(previous["input_json"])
            rows = available(
                db,
                engine.config,
                details["turn"],
                details["incoming"] + details["candidates"],
            )
            keys = details["incoming"] + details["candidates"]
            data = (
                packet(rows, details["incoming"], details["candidates"])
                if all(k in rows for k in keys)
                else None
            )
            if previous["contract"] == signed[0]:
                apply_received(db, previous, rows, data)
            else:
                db.execute(
                    "UPDATE web_filing_jobs SET state='contract_changed' WHERE id=?",
                    (previous["id"],),
                )
                db.executemany(
                    "UPDATE web_filing_passages SET state='pending' WHERE fact_id=? AND state='claimed'",
                    [(key,) for key in details["incoming"]],
                )
            filing.finish_progress_if_settled(db)
            return
        batch = db.execute("""SELECT p.fact_id,p.scope,o.turn_id FROM web_filing_passages p
            JOIN web_observations o ON o.id=p.observation WHERE p.state='pending'
            ORDER BY p.backfill,p.rowid LIMIT 1""").fetchone()
        if not batch:
            return
        tid, scope = batch["turn_id"], batch["scope"]
        keys = [
            r[0]
            for r in db.execute(
                """SELECT fact_id FROM web_filing_passages
            WHERE state='pending' AND scope=? ORDER BY backfill,rowid LIMIT 8""",
                (scope,),
            )
        ]
    with store.connection() as db:
        rows = available(db, engine.config, tid)
    with store.connection(write=True) as db:
        inputs = [k for k in keys if k in rows]
        db.executemany(
            "UPDATE web_filing_passages SET state='unavailable' WHERE fact_id=?",
            [(k,) for k in keys if k not in rows],
        )
        if not inputs:
            return
    candidates = [r for k, r in rows.items() if r.get("_links") and k not in inputs]

    # Embedding and the cloud call both run outside database transactions.
    class ForegroundSearchStarted(Exception):
        pass

    def checkpoint():
        with store.connection() as db:
            if idle(db, time.time(), manual_only=manual_only) != generation:
                raise ForegroundSearchStarted

    try:
        ranked = await asyncio.to_thread(
            semantic.rank,
            store.paths,
            "\n".join(rows[k]["text"] for k in inputs),
            candidates,
            limit=8,
            minimum_score=-1.0,
            checkpoint=checkpoint,
        )
    except ForegroundSearchStarted:
        return
    except RuntimeErrorBase as exc:
        with store.connection(write=True) as db:
            db.execute("UPDATE web_filing_settings SET paused=?", (str(exc),))
        return
    old = [r["id"] for r in ranked]
    while inputs:
        data = packet(rows, inputs, old)
        messages = [
            {"role": "system", "content": signed[1]},
            {"role": "user", "content": encoded(data)},
        ]
        if sum(len(m["content"]) for m in messages) <= signed[2]["max_input_chars"]:
            break
        if old:
            old.pop()
        else:
            inputs.pop()
    if not inputs:
        with store.connection(write=True) as db:
            db.execute("UPDATE web_filing_settings SET paused='模型输入预算不足'")
        return
    check_wire(signed[2], messages)
    job = identifier()
    with store.connection(write=True) as db:
        now = time.time()
        if idle(db, now, manual_only=manual_only) != generation or contract(store, engine.config) != signed:
            return
        current = available(db, engine.config, tid, inputs + old)
        if (
            any(k not in current for k in inputs + old)
            or packet(current, inputs, old) != data
        ):
            return
        manual, _ = filing.manual_state(db)
        recent = db.execute(
            "SELECT started FROM web_filing_jobs WHERE state IN ('not_sent','retryable') ORDER BY started DESC LIMIT 1"
        ).fetchone()
        if recent and now - recent[0] < 60:
            return
        if not manual:
            daily, hourly = db.execute(
                """SELECT count(*),count(CASE WHEN started>? THEN 1 END)
                FROM web_filing_jobs WHERE started>?
                AND json_extract(input_json,'$.trigger') IS NOT 'manual'""",
                (now - 3600, now - 86400),
            ).fetchone()
            if daily >= 48 or hourly >= 12:
                db.execute(
                    "UPDATE web_filing_settings SET paused='已达后台自动整合配额'"
                )
                return
        if db.execute(
            "SELECT 1 FROM web_filing_jobs WHERE state IN ('sending','received') LIMIT 1"
        ).fetchone():
            return
        if db.execute(
            "SELECT count(*) FROM web_filing_passages WHERE state='pending' AND fact_id IN (SELECT value FROM json_each(?))",
            (encoded(inputs),),
        ).fetchone()[0] != len(inputs):
            return
        try:
            category = "knowledge_filing_manual" if manual else "knowledge_filing"
            take(db, engine.config, "filing/" + job, category, now=now)
        except CallLimitPending:
            db.execute("UPDATE web_filing_settings SET paused='等待实例调用配额'")
            return
        details = {
            "trigger": "manual" if manual else "automatic",
            "version": signed[3],
            "process": current_process_identity(),
            "turn": tid,
            "incoming": inputs,
            "candidates": old,
            "digest": fingerprint(data),
        }
        db.execute(
            "INSERT INTO web_filing_jobs VALUES(?,?,?,?,'sending',?,NULL,NULL,?,?)",
            (job, scope, now, generation, encoded(details), signed[0], tid),
        )
        db.execute("UPDATE web_filing_settings SET paused=NULL")
        db.executemany(
            "UPDATE web_filing_passages SET state='claimed' WHERE fact_id=?",
            [(k,) for k in inputs],
        )
    try:
        raw, usage = await engine.client.complete(signed[2], messages)
    except (Exception, asyncio.CancelledError) as exc:
        diagnostics = getattr(exc, "diagnostics", None) or {}
        code = diagnostics.get("http_status")
        if diagnostics.get("request_headers_sent") is False:
            state, passage_state, reason = (
                "not_sent",
                "pending",
                "后台请求尚未发出，等待重试",
            )
        elif type(code) is int and code >= 400:
            retry = code in (408, 429) or code >= 500
            state = "retryable" if retry else "failed"
            passage_state = "pending" if retry else "failed"
            reason = f"后台模型返回 HTTP {code}"
        else:
            state, passage_state, reason = (
                "unknown",
                "claimed",
                "后台调用回执未知，等待对账",
            )
        with store.connection(write=True) as db:
            db.execute(
                "UPDATE web_filing_jobs SET state=?,usage=? WHERE id=?",
                (state, encoded(getattr(exc, "usage", None)), job),
            )
            db.executemany(
                "UPDATE web_filing_passages SET state=? WHERE fact_id=?",
                [(passage_state, k) for k in inputs],
            )
            db.execute("UPDATE web_filing_settings SET paused=?", (reason,))
        raise
    with store.connection(write=True) as db:
        db.execute(
            "UPDATE web_filing_jobs SET state='received',response=?,usage=? WHERE id=?",
            (raw, encoded(usage), job),
        )
