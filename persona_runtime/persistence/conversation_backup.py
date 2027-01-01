"""Offline same-epoch backup and restore into a new local home on the same Windows account."""

import json
import os
import re
import shutil
import sqlite3
from contextlib import closing
from hashlib import file_digest
from pathlib import Path
from tempfile import TemporaryDirectory

from persona_runtime.persistence import chat_record_backup
from persona_runtime.persistence.archive import fingerprint
from persona_runtime.characters.character_embedding import safe_path
from persona_runtime.foundation.config import atomic_json
from persona_runtime.operations.instance import InstanceLock
from persona_runtime.channels.local.local_relay import MARKER, require
from persona_runtime.foundation.models import identifier, timestamp
from persona_runtime.foundation.paths import RuntimePaths
from persona_runtime.persistence.storage import Store


def digest(path):
    with path.open("rb") as file:
        return file_digest(file, "sha256").hexdigest()


def allowed(relative):
    if re.fullmatch(r"data/database/minecraft-[a-f0-9]{64}\.sqlite3", relative):
        return True
    if re.fullmatch(r"runtime/announcement-\d+\.\d+\.\d+\.json", relative):
        return True
    return relative in (
        "private/character.json",
        "data/database/runtime.sqlite3",
        "data/database/chat-transcript.sqlite3",
        "data/database/winefox-actions.sqlite3",
        "runtime/desktop-submission-continuity.json",
        "config/workbench.json",
        MARKER,
        "private/knowledge-router/config.json",
        "private/world-origin.json",
        "private/winefox-provider-pair.json",
    ) or (relative.startswith("private/session-privacy/") and relative.endswith(".json"))


def files(base):
    for directory in ("private", "runtime", "config", "data/database"):
        root = safe_path(base, base / directory)
        if root.is_dir():
            for file in root.rglob("*"):
                relative = file.relative_to(base).as_posix()
                if allowed(relative) and file.is_file():
                    yield relative, safe_path(base, file)


def verify(location):
    manifest = json.loads(safe_path(location, location / "snapshot.json").read_bytes())
    require(manifest.get("schema") == [42, 7], "uc_snapshot_incompatible")
    actual = {relative: digest(path) for relative, path in files(location)}
    require(
        actual == manifest.get("files") and MARKER in actual and "config/workbench.json" in actual,
        "uc_snapshot_incomplete",
    )
    source = location / "data/database/runtime.sqlite3"
    require(chat_record_backup.validate_pair(source), "uc_snapshot_incompatible")
    with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as db:
        Store._check(db)
        require(
            db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            and not db.execute("PRAGMA foreign_key_check").fetchone(),
            "uc_snapshot_invalid",
        )
        row = db.execute("SELECT instance_id,conversation_id,archive_id FROM conversations").fetchone()
        require(row and list(row) == manifest["identity"], "uc_identity_changed")
    return manifest


def _destination(home):
    return fingerprint(["community-restore", os.path.normcase(str(home.resolve()))])


def _isolate_game(stage):
    """A recovered copy keeps its history but never writes a link into the original game."""
    database = stage / "data/database/runtime.sqlite3"
    with closing(sqlite3.connect(database)) as db, db:
        if not db.execute(
            "SELECT 1 FROM sqlite_schema WHERE type='table' AND name='companion_worlds'"
        ).fetchone():
            return
        db.execute(
            "UPDATE companion_worlds SET active=0,control=0,changed=? WHERE active=1 OR control=1",
            (timestamp(),),
        )
        db.execute(
            """UPDATE conversation_endpoints SET enabled=0,revision=revision+1
               WHERE channel='minecraft' AND enabled=1"""
        )


def backup(paths, *, _held=False):
    home = paths.home
    paths.require_fresh_epoch()
    require((home / MARKER).is_file(), "uc_instance_not_found")
    lock = None if _held else InstanceLock(home / "runtime/local-workbench.lock")
    try:
        root = safe_path(home, home / "backups")
        name = "uc-" + identifier()
        with TemporaryDirectory(dir=root, prefix="staging-") as tmp:
            target = Path(tmp)
            store = Store(paths)
            with store.connection() as db:
                row = db.execute(
                    "SELECT instance_id,conversation_id,archive_id FROM conversations"
                ).fetchone()
                require(row, "uc_instance_not_found")
                identity = list(row)
            dbfile = target / "data/database/runtime.sqlite3"
            dbfile.parent.mkdir(parents=True)
            chat_record_backup.snapshot(store.path, dbfile)
            for relative, source in files(home):
                dest = target / relative
                if relative in ("data/database/runtime.sqlite3", "data/database/chat-transcript.sqlite3"):
                    continue
                dest.parent.mkdir(parents=True, exist_ok=True)
                if relative.endswith(".sqlite3"):
                    with (
                        closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as inp,
                        closing(sqlite3.connect(dest)) as out,
                    ):
                        inp.backup(out)
                else:
                    shutil.copyfile(source, dest)
            manifest = {
                "identity": identity,
                "schema": [42, 7],
                "home_fingerprint": _destination(home),
                "files": {k: digest(p) for k, p in files(target)},
            }
            atomic_json(target / "snapshot.json", manifest, durable=True)
            verify(target)
            os.rename(target, root / name)
        return name
    finally:
        if lock:
            lock.close()


def restore(snapshot, paths):
    snapshot = Path(snapshot)
    require(
        snapshot.is_absolute() and snapshot.resolve() == snapshot and not paths.home.exists(),
        "uc_new_destination_required",
    )
    verify(snapshot)
    require(paths.home.parent.is_dir(), "uc_new_destination_required")
    with TemporaryDirectory(dir=paths.home.parent, prefix="restore-") as tmp:
        stage = Path(tmp)
        for relative, src in files(snapshot):
            dest = stage / relative
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dest)
        shutil.copyfile(snapshot / "snapshot.json", stage / "snapshot.json")
        saved = verify(stage)
        if saved.get("home_fingerprint") != _destination(paths.home):
            _isolate_game(stage)
        from persona_runtime.persistence.model_settings import require_reconnect
        with closing(sqlite3.connect(stage / "data/database/runtime.sqlite3")) as db, db:
            require_reconnect(db)
        (stage / "snapshot.json").unlink()
        RuntimePaths(stage).initialize()
        os.rename(stage, paths.home)
    return paths.home
