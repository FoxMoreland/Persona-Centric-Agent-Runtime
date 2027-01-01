"""Keep the active card, visible identity and bound model materials on the same revision."""

import json

from persona_runtime.characters import character
from persona_runtime.persistence.schema import companion_schema
from persona_runtime.dialogue.sessions import owner_dialogue
from persona_runtime.characters import profile
from persona_runtime.persistence.archive import encoded, fingerprint
from persona_runtime.providers.community_models import AUTH, JOURNAL, recover_settings
from persona_runtime.foundation.config import atomic_json
from persona_runtime.channels.local.local_relay import MARKER, MODE, authority, require
from persona_runtime.foundation.security import protect

CARD = "private/character.json"


def _snapshot(home, revision):
    old = {"revision": revision, "files": {}}
    for name in (AUTH, CARD, MARKER):
        path = home / name
        require(path.resolve() == path and path.is_file(), "profile_mismatch")
        old["files"][name] = json.loads(path.read_bytes())
    atomic_json(home / JOURNAL, {"protected": protect(encoded(old))}, durable=True)


def _persist(db, config, pid, pair, auth, texts):
    from persona_runtime.community_launch import store_private

    auth = dict(auth, edition=texts.digest, community_revision=companion_schema.VERSION)
    pair.update(
        revision=pair["revision"] + 1,
        live=auth,
        identity=fingerprint([profile.snapshot(db, pid), character.head(db, pid)["id"]]),
    )
    home = config.paths.home
    store_private(home / CARD, [texts.rules["writer"], texts.character])
    atomic_json(home / AUTH, auth, durable=True)
    db.execute(
        "UPDATE knowledge_control SET value=? WHERE key=?", (encoded(pair), owner_dialogue.PREFIX + pid)
    )
    atomic_json(home / MARKER, {"mode": MODE, "binding": fingerprint(pair)}, durable=True)
    authority(db, config, config.load(), pair)
    return auth


def check_edition(home, auth, *, saved=None):
    """Check the bound community identity before touching an older database."""
    from persona_runtime.community_launch import own_texts, private

    require(auth.get("community_revision") == companion_schema.VERSION, "community_migration_required")
    if saved is None:
        saved = private(home / CARD)
    texts = own_texts(*saved)
    edition = auth.get("edition")
    require(edition != texts.previous, "community_migration_required")
    require(
        bool(edition) and edition in (texts.digest, texts.first_220, texts.prior_220),
        "community_edition_changed",
    )
    return saved, texts


def prepare(store, config, auth, held=False):
    from persona_runtime.persistence.conversation_backup import backup

    home = config.paths.home
    saved, texts = check_edition(home, auth)
    cfg = config.load()
    with store.connection() as db:
        pid = store.current(db)
        pair = owner_dialogue._record(db, pid)
        require(pair.get("live") == auth, "profile_mismatch")
        authority(db, config, cfg, pair)
        current = profile.head(db, pid, "core")["data"]
        require([current["name"], current["introduction"]] == saved, "profile_mismatch")
        companion_schema.validate(db)
        if auth["edition"] == texts.digest:
            return auth, texts

    # Refresh only previously recognized 2.2 materials, preserving a rollback copy.
    recovery = backup(store.paths, _held=held)
    try:
        with store.connection(write=True) as db:
            require(owner_dialogue._record(db, pid) == pair, "settings_changed")
            authority(db, config, cfg, pair)
            _snapshot(home, pair["revision"])
            db.execute("UPDATE companion_edition SET recovery=? WHERE slot=1", (recovery,))
            auth = _persist(db, config, pid, pair, auth, texts)
    except Exception:
        recover_settings(store)
        raise
    (home / JOURNAL).unlink(missing_ok=True)
    return auth, texts


def _user(work):
    require(work.pair.get("live", {}).get("community"), "managed_profile")
    work.transport("desktop").check_read()


def current(work, *, version=None):
    _user(work)
    with work.store.connection() as db:
        active = profile.head(db, work.pid, "core")
        chosen = active
        if version:
            source = db.execute(
                "SELECT id,revision,data_json FROM profile_versions WHERE id=? AND persona_id=? AND kind='core'",
                (version, work.pid),
            ).fetchone()
            require(source, "unknown_character_revision")
            chosen = {"id": source[0], "revision": source[1], "data": json.loads(source[2])}
        versions = db.execute(
            "SELECT id,revision,created_at FROM profile_versions WHERE persona_id=? AND kind='core' ORDER BY revision DESC",
            (work.pid,),
        )
        label, recovery = db.execute("SELECT owner_label,recovery FROM companion_edition").fetchone()
        return {
            "name": chosen["data"]["name"],
            "character": chosen["data"]["introduction"],
            "revision": work.pair["revision"],
            "version": chosen["id"],
            "current": active["id"],
            "versions": [dict(row) for row in versions],
            "owner": label,
            "recovery": recovery,
        }


def idle(work, db, *, allow_analysis=False):
    require(
        not work.provider.jobs and not work.chat.tasks and (allow_analysis or not getattr(work, "card_jobs", set())),
        "models_busy",
    )
    require(
        not db.execute("""
        SELECT 1 FROM input_batches WHERE state IN ('collecting','sealed_waiting_capacity','interrupted_buffer')
        UNION ALL SELECT 1 FROM turns WHERE status IN ('running','queued') AND cancelled_at IS NULL
        UNION ALL SELECT 1 FROM local_returns WHERE status IN ('offered','collected')
        LIMIT 1""").fetchone(),
        "models_busy",
    )


def revise(work, *, revision, name, character, owner="", restore=None, evidence=()):
    from persona_runtime.community_launch import own_texts

    _user(work)
    require(type(revision) is int and revision == work.pair["revision"], "settings_changed")
    require(all(type(v) is str and "\x00" not in v for v in (name, character, owner)), "invalid_fields")
    name, character, owner = name.strip(), character.strip(), owner.strip()
    require(0 < len(name) <= 60 and 0 < len(character) <= 12000 and len(owner) <= 40, "invalid_fields")
    require(name.isprintable() and owner.isprintable(), "invalid_fields")
    texts = own_texts(name, character)
    config = work.config
    home = config.paths.home
    try:
        with work.store.connection(write=True) as db:
            pair = owner_dialogue._record(db, work.pid)
            require(pair == work.pair, "settings_changed")
            authority(db, config, config.load(), pair)
            idle(work, db)
            data = profile.head(db, work.pid, "core")["data"]
            if restore:
                row = db.execute(
                    "SELECT data_json FROM profile_versions WHERE id=? AND persona_id=? AND kind='core'",
                    (restore, work.pid),
                ).fetchone()
                require(
                    row and json.loads(row[0]) == dict(data, name=name, introduction=character),
                    "invalid_character_restore",
                )
            _snapshot(home, revision)
            updated = profile.append_version(
                db, work.pid, "core", dict(data, name=name, introduction=character), restored_from=restore
            )
            db.execute("UPDATE companion_edition SET owner_label=? WHERE slot=1", (owner,))
            if restore:
                db.execute(
                    """INSERT INTO companion_card_sources SELECT ?,event_id FROM companion_card_sources
                     WHERE version_id=?""",
                    (updated["id"], restore),
                )
            for eid in set(evidence):
                from persona_runtime.dialogue.unified import original

                require(original(db, work.conversation.id, eid), "uc_reference_unavailable")
                db.execute("INSERT INTO companion_card_sources VALUES(?,?)", (updated["id"], eid))
            auth = _persist(db, config, work.pid, pair, pair["live"], texts)
    except Exception:
        recover_settings(work.store)
        raise
    work.pair = pair
    work.provider.auth = auth
    work.provider.version = texts.digest
    work.provider.client.texts = texts
    (home / JOURNAL).unlink(missing_ok=True)
    return current(work)
