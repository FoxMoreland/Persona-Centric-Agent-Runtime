"""Count physical model calls, independently of messages and game receipts."""

import json
import math
import re
import time
from collections import defaultdict
from datetime import datetime
from decimal import Decimal

from persona_runtime.foundation import call_limits
from persona_runtime.foundation.models import identifier
from persona_runtime.persistence.archive import encoded

from .resolution import check


def counts(obj):
    value = obj.get("usage")
    if not isinstance(value, dict):
        return {}
    fields = (
        "prompt_tokens",
        "completion_tokens",
        "total_tokens",
        "prompt_cache_hit_tokens",
        "prompt_cache_miss_tokens",
    )
    data = {k: v for k in fields if type(v := value.get(k)) is int and 0 <= v <= 2**53 - 1}
    for outer, key in (
        ("prompt_tokens_details", "cached_tokens"),
        ("completion_tokens_details", "reasoning_tokens"),
    ):
        sub = value.get(outer)
        if isinstance(sub, dict) and type(n := sub.get(key)) is int and 0 <= n <= 2**53 - 1:
            data[key] = n
    # Never guess the currency of a gateway-provided amount.
    currency, cost = value.get("currency"), value.get("cost")
    if (
        isinstance(currency, str)
        and re.fullmatch("[A-Z]{3}", currency)
        and type(cost) in (float, int)
        and 0 <= cost <= 10**12
        and math.isfinite(cost)
    ):
        data.update(cost=str(cost), currency=currency)
    return data


def charge(data, price):
    if "cost" in data and data.get("currency"):
        return "reported", data["currency"], data["cost"]
    if not (
        {"currency", "input", "output"} <= price.keys()
        and {"prompt_tokens", "completion_tokens"} <= data.keys()
    ):
        return "unknown", None, None
    incoming, outgoing = data["prompt_tokens"], data["completion_tokens"]
    cached = data.get("prompt_cache_hit_tokens", data.get("cached_tokens"))
    if cached is None and "prompt_cache_miss_tokens" in data:
        cached = incoming - data["prompt_cache_miss_tokens"]
    if "cached" in price and price["input"] != price["cached"] and cached is None:
        return "unknown", None, None
    cached = cached or 0
    if not 0 <= cached <= incoming:
        return "unknown", None, None
    total = data.get("total_tokens", incoming + outgoing)
    # Some gateways bill extra reasoning separately. Count it only if evidenced.
    if total != incoming + outgoing:
        if total != incoming + outgoing + data.get("reasoning_tokens", 0):
            return "unknown", None, None
        outgoing += data["reasoning_tokens"]
    amount = (
        (incoming - cached) * Decimal(price["input"])
        + outgoing * Decimal(price["output"])
        + cached * Decimal(price.get("cached", price["input"]))
    ) / 1_000_000
    return "estimated", price["currency"], format(amount, "f")


def install(db):
    db.execute("""CREATE TABLE IF NOT EXISTS model_attempts(
        attempt TEXT PRIMARY KEY, job TEXT NOT NULL, kind TEXT NOT NULL, step TEXT NOT NULL,
        connection TEXT NOT NULL, model TEXT NOT NULL, model_id TEXT NOT NULL,
        started REAL NOT NULL, mode TEXT NOT NULL, outcome TEXT NOT NULL,
        duration INTEGER, detail TEXT NOT NULL, code TEXT, price TEXT NOT NULL)""")
    db.execute("CREATE INDEX IF NOT EXISTS model_attempt_time ON model_attempts(started,connection)")


def begin(work, job, plan, step, mode, kind, *, writer_slot=False):
    aid = identifier()
    with work.store.connection(write=True) as db:
        install(db)
        # An unsent connection did not consume the writer's reserved request.
        meter = None
        if not writer_slot and not getattr(work, "first_run", False):
            meter = call_limits.take(db, work.config, "models/" + aid, "community_" + kind)
        db.execute(
            """INSERT INTO model_attempts VALUES(?,?,?,?,?,?,?,?,?,'unknown',NULL,'{}',NULL,?)""",
            (
                aid,
                job,
                kind,
                step,
                plan["connection"],
                plan["name"],
                plan["model"],
                time.time(),
                mode,
                encoded(plan["price"]),
            ),
        )
    return aid, meter


def finish(work, attempt, outcome, usage, reason, duration):
    aid, meter = attempt
    with work.store.connection(write=True) as db:
        changed = db.execute(
            """UPDATE model_attempts SET duration=?,outcome=?,detail=?,code=?
            WHERE attempt=? AND duration IS NULL""",
            (duration, outcome, encoded(usage), reason, aid),
        ).rowcount
        if changed and outcome == "unsent" and meter:
            db.execute("DELETE FROM model_call_meter WHERE id=? AND started=?", meter)


def boundary(value, default):
    if not value:
        return default
    return datetime.strptime(value, "%Y-%m-%d").timestamp()


def rows(work, start, end, connection=None, model=None, task=None, job=None):
    with work.store.connection() as db:
        if not db.execute("SELECT 1 FROM sqlite_schema WHERE name='model_attempts'").fetchone():
            return []
        clauses, args = ["started>=?", "started<?"], [start, end]
        for col, value in (
            ("connection", connection),
            ("model_id", model),
            ("kind", task),
            ("job", job),
        ):
            if value:
                clauses.append(col + "=?")
                args.append(value)
        return [
            dict(r)
            for r in db.execute(
                "SELECT * FROM model_attempts WHERE " + " AND ".join(clauses) + " ORDER BY started DESC",
                args,
            )
        ]


def summarize(records, *, offset=0, limit=100):
    total = {
        k: 0
        for k in (
            "attempts",
            "received",
            "unsent",
            "unknown",
            "tokens",
            "unknown_tokens",
            "unknown_cost",
            "retry",
            "backup",
            "backup_success",
            "errors",
        )
    }
    amounts = defaultdict(lambda: {"reported": Decimal(0), "estimated": Decimal(0)})
    display = []
    breakdown = defaultdict(int)
    durations = []
    for index, row in enumerate(records):
        item = dict(row)
        data = json.loads(item.pop("detail"))
        item["network"] = data.pop("_route", None)
        price = json.loads(item.pop("price"))
        outcome = item["outcome"]
        total["attempts"] += 1
        total["received"] += outcome == "received"
        total["retry"] += item["mode"] == "retry"
        total["backup"] += item["mode"] == "backup"
        total["backup_success"] += item["mode"] == "backup" and outcome == "received"
        total["errors"] += outcome not in ("received", "unknown")
        total["unknown"] += outcome == "unknown"
        if item["duration"] is not None:
            durations.append(item["duration"])
        for field in ("prompt_tokens", "completion_tokens", "reasoning_tokens"):
            if field in data:
                breakdown[field] += data[field]
        cached = data.get("prompt_cache_hit_tokens", data.get("cached_tokens"))
        if cached is not None:
            breakdown["cached_tokens"] += cached
        if outcome == "unsent":
            total["unsent"] += 1
            method, currency, amount = "unsent", None, None
        else:
            if "total_tokens" in data:
                total["tokens"] += data["total_tokens"]
            elif (
                "prompt_tokens" in data
                and "completion_tokens" in data
                and not data.get("reasoning_tokens")
            ):
                total["tokens"] += data["prompt_tokens"] + data["completion_tokens"]
            else:
                total["unknown_tokens"] += 1
            method, currency, amount = charge(data, price)
            if amount is None:
                total["unknown_cost"] += 1
            else:
                amounts[currency][method] += Decimal(amount)
        if offset <= index < offset + limit:
            item.update(usage=data, method=method, currency=currency, amount=amount, price=price)
            display.append(item)
    return total | {
        "amounts": {
            cur: {key: format(value, "f") for key, value in entries.items()}
            for cur, entries in amounts.items()
        },
        "rows": display,
        "counts": dict(breakdown),
        "mean_ms": round(sum(durations) / len(durations)) if durations else None,
        "success_rate": round(total["received"] * 100 / total["attempts"], 2)
        if total["attempts"]
        else None,
    }


def summary(manager, *, start="", end="", connection="", model="", task="", job="", offset=0):
    from datetime import timedelta

    work = manager.work
    manager.check_read()
    month = datetime.now().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    first = boundary(start, 0 if job else month.timestamp())
    stop = (
        (datetime.strptime(end, "%Y-%m-%d") + timedelta(days=1)).timestamp() if end else time.time() + 1
    )
    check(type(offset) is int and offset >= 0 and first < stop, "invalid_usage_filter")
    result = summarize(rows(work, first, stop, connection, model, task, job), offset=offset)
    return result | {"alerts": reminders(manager)}


def reminders(manager):
    work = manager.work
    month = datetime.now().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    alerts = []
    for cid, conn in manager.state["connections"].items():
        budget = conn.get("budget")
        if not budget:
            continue
        totals = summarize(rows(work, month.timestamp(), time.time() + 1, cid), limit=0)
        values = totals["amounts"].get(budget["currency"], {})
        amount = sum(Decimal(n) for n in values.values())
        if amount >= Decimal(budget["monthly"]):
            alerts.append(
                {
                    "id": cid,
                    "month": month.strftime("%Y-%m"),
                    "label": conn["label"],
                    **budget,
                    **values,
                    "unknown": totals["unknown_cost"],
                }
            )
    return alerts
