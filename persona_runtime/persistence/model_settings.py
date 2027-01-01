"""Versioned settings kept in the same transaction as the community pairing."""

import json

from persona_runtime.foundation.models import RuntimeErrorBase
from persona_runtime.foundation.security import protect, unprotect
from persona_runtime.persistence.archive import encoded, fingerprint

FORMAT = 1


def read(db, instance, auth):
    expected = auth.get("model_registry")
    installed = db.execute(
        "SELECT 1 FROM sqlite_schema WHERE type='table' AND name='model_registry'"
    ).fetchone()
    if not installed and not expected:
        return None
    if not installed or not expected:
        raise RuntimeErrorBase("model_registry_mismatch")
    row = db.execute(
        "SELECT format, document FROM model_registry WHERE slot=1 AND instance=?", (instance,)
    ).fetchone()
    if not row or row[0] != FORMAT or fingerprint(row[1]) != expected:
        raise RuntimeErrorBase("model_registry_mismatch")
    try:
        stored = json.loads(unprotect(row[1]))
        if stored["instance"] != instance or stored["state"]["format"] != FORMAT:
            raise RuntimeErrorBase("model_registry_mismatch")
        return stored["state"]
    except (ValueError, KeyError, TypeError, OSError) as exc:
        raise RuntimeErrorBase("model_registry_unreadable") from exc


def write(db, instance, state):
    db.execute("""CREATE TABLE IF NOT EXISTS model_registry(
        slot INTEGER PRIMARY KEY CHECK(slot=1), format INTEGER NOT NULL,
        instance TEXT NOT NULL, document TEXT NOT NULL)""")
    value = protect(encoded({"instance": instance, "state": state}))
    db.execute(
        """INSERT INTO model_registry VALUES(1,?,?,?)
        ON CONFLICT(slot) DO UPDATE SET format=excluded.format, document=excluded.document,
        instance=excluded.instance""",
        (FORMAT, instance, value),
    )
    return fingerprint(value)


def require_reconnect(db):
    """A snapshot is historical. Never authorize network access from its old settings."""
    db.execute("""CREATE TABLE IF NOT EXISTS model_reconnect(
        slot INTEGER PRIMARY KEY CHECK(slot=1))""")
    db.execute("INSERT OR IGNORE INTO model_reconnect VALUES(1)")
    if db.execute("SELECT 1 FROM sqlite_schema WHERE name='companion_worlds'").fetchone():
        db.execute("UPDATE companion_worlds SET control=0 WHERE control=1")


def reconnect_required(db):
    return bool(
        db.execute(
            "SELECT 1 FROM sqlite_schema WHERE type='table' AND name='model_reconnect'"
        ).fetchone()
        and db.execute("SELECT 1 FROM model_reconnect WHERE slot=1").fetchone()
    )


def reconnected(db):
    if reconnect_required(db):
        db.execute("DELETE FROM model_reconnect")
