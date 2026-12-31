"""Explicit, offline maintenance of a 0.6-generation knowledge database."""

import argparse
import json
import sqlite3
from contextlib import closing
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from persona_runtime.characters.character_embedding import private_directory, safe_path
from persona_runtime.foundation.config import ConfigStore, atomic_json
from persona_runtime.providers.deepseek_native_contract import official_endpoint, private_research_model
from persona_runtime.retrieval.knowledge_filing import AWAITING_MANUAL, MANUAL_REQUEST, SCHEMA
from persona_runtime.persistence.migration import _offline, _snapshot
from persona_runtime.foundation.models import RuntimeErrorBase
from persona_runtime.foundation.paths import RuntimePaths
from persona_runtime.persistence.storage import Store, execute_schema


def upgrade(paths, instance_id):
    home = paths.home
    dbpath = safe_path(home, Store(paths).path)
    config = json.loads(
        safe_path(home, home / "config/workbench.json").read_text(encoding="utf-8")
    )
    if (
        config.get("version") != 4
        or config.get("instance_id") != instance_id
        or not instance_id
    ):
        raise RuntimeErrorBase("filing_instance_mismatch")
    for marker in (
        "private/ordinary-reply/registration.json",
        "private/ordinary-reply/retired.json",
        "runtime/en5-experience.json",
    ):
        if (home / marker).exists():
            raise RuntimeErrorBase("pcar_legacy_private_assembly_incompatible")
    registration = safe_path(home, home / "private/direct-reply-06/registration.json")
    if registration.is_file():
        from persona_runtime.ordinary_providers import ASSEMBLY_FORMAT

        record = json.loads(registration.read_bytes())
        if (
            record.get("format") != ASSEMBLY_FORMAT
            or record.get("instance") != instance_id
        ):
            raise RuntimeErrorBase("filing_instance_mismatch")
    with (
        _offline(paths),
        closing(sqlite3.connect(dbpath.as_uri() + "?mode=rw", uri=True)) as db,
    ):
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version == 38:
            Store._check(db, expected=38)
            return None
        if version != 37:
            raise RuntimeErrorBase("pcar_legacy_database_incompatible")
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("BEGIN IMMEDIATE")
        owners = {
            r[0]
            for r in db.execute("SELECT DISTINCT instance_id FROM private_reply_turns")
        }
        if (
            owners - {instance_id}
            or db.execute("PRAGMA quick_check").fetchone()[0] != "ok"
        ):
            raise RuntimeErrorBase("filing_instance_mismatch")
        target = private_directory(
            home, home / "backups" / ("before-web-filing-" + uuid4().hex)
        )
        receipts = safe_path(home, home / "private/search-v2")
        files = [dbpath, *sorted(receipts.rglob("search-v2-receipts.sqlite3"))]
        inventory = {}
        saved_calls = []
        for source in files:
            source = safe_path(home, source)
            dest = target / source.relative_to(home)
            dest.parent.mkdir(parents=True, exist_ok=True)
            _snapshot(source, dest)
            with closing(
                sqlite3.connect(dest.as_uri() + "?mode=ro", uri=True)
            ) as saved:
                if saved.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    raise RuntimeErrorBase("filing_backup_invalid")
                if source != dbpath:
                    calls = set()
                    for op, kind, digest, raw in saved.execute(
                        "SELECT operation,kind,raw_sha256,raw FROM receipts"
                    ):
                        if (
                            sha256(raw).hexdigest() if raw is not None else None
                        ) != digest:
                            raise RuntimeErrorBase("filing_backup_receipt_changed")
                        calls.add((op, kind, digest))
                    saved_calls.append(calls)
            with dest.open("rb") as stream:
                from hashlib import file_digest

                inventory[source.relative_to(home).as_posix()] = file_digest(
                    stream, "sha256"
                ).hexdigest()
        for (record,) in db.execute(
            "SELECT value FROM knowledge_control WHERE key GLOB 'private.search_v2.handoff.*'"
        ):
            report = json.loads(record)
            expected = {
                (c["operation"], c["kind"], c["raw_sha256"])
                for c in report["calls"]
                if c["raw_sha256"]
            }
            if expected and not any(expected <= ledger for ledger in saved_calls):
                raise RuntimeErrorBase("filing_backup_receipt_missing")
        atomic_json(
            target / "manifest.json",
            {"instance_id": instance_id, "schema": 37, "files": inventory},
        )
        execute_schema(db, SCHEMA)
        db.execute("UPDATE web_filing_settings SET last_request=unixepoch()")
        db.execute("""INSERT OR IGNORE INTO web_search_activity
            SELECT t.id FROM turns t JOIN knowledge_control k
            ON k.key='private.single_retrieval.'||t.id||'.batch'
            WHERE t.status IN ('queued','running') AND json_array_length(k.value,'$.items')>0""")
        db.execute("PRAGMA user_version=38")
        Store._check(db, expected=38)
        if db.execute("PRAGMA foreign_key_check").fetchone():
            raise RuntimeErrorBase("filing_upgrade_invalid")
        db.commit()
        return target


def bind(paths, file, digest, *, wait_for_manual=False):
    paths.require_fresh_epoch()
    with Store(paths).connection():
        pass
    data = file.read_bytes()
    if sha256(data).hexdigest() != digest:
        raise RuntimeErrorBase("filing_contract_changed")
    spec = json.loads(data)
    config = ConfigStore(paths)
    model = private_research_model(config)
    endpoint = official_endpoint(model)
    if (
        spec["version"] not in ("web-filing-v1", "web-filing-v2")
        or spec["model"] != model["name"]
        or spec["response_format"] != "json_object"
    ):
        raise RuntimeErrorBase("filing_contract_changed")
    dest = private_directory(paths.home, paths.home / "private/knowledge-filing")
    target = dest / "registration.json"
    previous = json.loads(target.read_text(encoding="utf-8")) if target.exists() else {}
    if wait_for_manual:
        with Store(paths).connection(write=True) as db:
            db.execute("DELETE FROM knowledge_control WHERE key=?", (MANUAL_REQUEST,))
            db.execute(
                "INSERT OR REPLACE INTO knowledge_control VALUES (?, 'true')",
                (AWAITING_MANUAL,),
            )
    atomic_json(
        target,
        {
            "instance": config.load()["instance_id"],
            "endpoint": endpoint,
            "account": config.load().get("private_research_account", "main"),
            "sha256": digest,
            "document": data.decode("utf-8"),
        },
    )
    with Store(paths).connection(write=True) as db:
        db.execute(
            "UPDATE web_filing_passages SET state='pending' WHERE state='failed'"
        )
        if previous.get("sha256") != digest:
            db.execute(
                "UPDATE web_filing_passages SET state='pending' WHERE state IN ('invalid','partial') AND NOT EXISTS (SELECT 1 FROM web_filing_links l WHERE l.fact_id=web_filing_passages.fact_id)"
            )
        db.execute("UPDATE web_filing_settings SET generation=generation+1,paused=NULL")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--home", required=True, type=Path)
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("upgrade").add_argument("--instance-id", required=True)
    register = actions.add_parser("bind")
    register.add_argument("--file", type=Path, required=True)
    register.add_argument("--sha256", required=True)
    register.add_argument("--wait-for-manual", action="store_true")
    actions.add_parser("raw-recall")
    actions.add_parser("grouped-recall")
    args = parser.parse_args()
    paths = RuntimePaths(args.home.resolve())
    if args.action == "upgrade":
        print(upgrade(paths, args.instance_id) or "already upgraded")
    elif args.action == "bind":
        bind(paths, args.file, args.sha256, wait_for_manual=args.wait_for_manual)
    else:
        with Store(paths).connection(write=True) as db:
            if args.action == "raw-recall":
                db.execute(
                    "DELETE FROM knowledge_control WHERE key=?", (MANUAL_REQUEST,)
                )
            db.execute(
                "UPDATE web_filing_settings SET raw_recall=?,generation=generation+1",
                (int(args.action == "raw-recall"),),
            )


if __name__ == "__main__":
    main()
