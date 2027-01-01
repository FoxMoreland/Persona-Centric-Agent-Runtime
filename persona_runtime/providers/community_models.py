"""Windows model settings and the compatibility entry point for the simple profile."""

import json
from urllib.parse import urlsplit

from persona_runtime.dialogue.sessions import owner_dialogue, session_privacy
from persona_runtime.persistence.archive import encoded, fingerprint
from persona_runtime.foundation.config import atomic_json
from persona_runtime.channels.local.local_relay import MARKER, MODE, authority, require
from persona_runtime.foundation.models import identifier
from persona_runtime.foundation.security import protect, unprotect
from persona_runtime.providers.winefox_models import (
    DS_NAME,
    DS_URL,
    JEV,
    JEV_URL,
    PROFILE,
    Transport,
    session_pins,
)

ROUTER = "private/knowledge-router/config.json"
AUTH = "private/winefox-provider-pair.json"
JOURNAL = "private/provider-update.json"


def endpoint(value, suffix):
    require(type(value) is str and 0 < len(value) <= 2048, "invalid_provider_url")
    raw = value.strip().rstrip("/")
    require(not any(c.isspace() or ord(c) < 32 for c in raw) and "\\" not in raw, "invalid_provider_url")
    parsed = urlsplit(raw)
    require(
        parsed.hostname
        and parsed.username is None
        and parsed.password is None
        and not parsed.query
        and not parsed.fragment
        and "?" not in raw
        and "#" not in raw
        and parsed.port != 0
        and (
            parsed.scheme == "https"
            or (parsed.scheme == "http" and parsed.hostname in ("localhost", "127.0.0.1", "::1"))
        ),
        "invalid_provider_url",
    )
    return raw.removesuffix(suffix)


def service(url, name, key, suffix, previous=None):
    base = endpoint(url, suffix)
    require(
        type(name) is str and 0 < len(name.strip()) <= 200 and name.isprintable(), "invalid_model_name"
    )
    require(type(key) is str, "invalid_model_key")
    secret = key.strip()
    if secret:
        require(
            len(secret) <= 2048
            and secret.isascii()
            and secret.isprintable()
            and not any(c.isspace() for c in secret),
            "invalid_model_key",
        )
        ciphertext = protect(secret)
    else:
        require(
            previous and previous["base_url"] == base and previous["encrypted_key"], "new_key_required"
        )
        ciphertext = previous["encrypted_key"]
    return dict(base_url=base, name=name.strip(), encrypted_key=ciphertext)


def models(
    *,
    key,
    base_url=DS_URL,
    model=DS_NAME,
    jev_enabled=False,
    jev_url=JEV_URL,
    jev_model=JEV,
    jev_key="",
    old=None,
    router=None,
):
    require(type(jev_enabled) is bool, "invalid_model_options")
    main = service(base_url, model, key, "/chat/completions", old)
    auxiliary = service(jev_url, jev_model, jev_key, "/systemone", router) if jev_enabled else None
    return main, auxiliary


def save_services(config, main, jev, texts):
    cfg = config.load()
    cfg["model"].update(main, timeout=40)
    cfg["organization"].update(daily_enabled=False, reuse_chat=False)
    config.validate(cfg)
    atomic_json(config.file, cfg, durable=True)
    router = config.paths.home / ROUTER
    if jev:
        atomic_json(
            router, jev | {"community_local": jev["base_url"].startswith("http://")}, durable=True
        )
    else:
        router.unlink(missing_ok=True)
    auth = {
        "type": PROFILE,
        "unified": True,
        "community": True,
        "community_revision": 1,
        "desktop_only": not jev,
        "edition": texts.digest,
        "providers": session_pins(config, cfg, desktop_only=not jev, community=True),
    }
    atomic_json(config.paths.home / AUTH, auth, durable=True)
    return auth


def describe(work):
    require(work.pair["live"].get("community"), "managed_profile")
    cfg = work.config.load()["model"]
    file = work.store.paths.home / ROUTER
    router = json.loads(file.read_bytes()) if file.exists() else None
    with work.store.connection() as db:
        row = db.execute(
            "SELECT action,state,created FROM winefox_motion ORDER BY rowid DESC LIMIT 1"
        ).fetchone()
    return {
        "base_url": cfg["base_url"],
        "model": cfg["name"],
        "jev_enabled": bool(router),
        "jev_url": router["base_url"] if router else JEV_URL,
        "jev_model": router["name"] if router else JEV,
        "revision": work.pair["revision"],
        "last_decision": dict(row) if row else None,
    }


def recover_settings(store):
    home = store.paths.home
    journal = home / JOURNAL
    if not journal.is_file():
        return
    data = json.loads(unprotect(json.loads(journal.read_bytes())["protected"]))
    with store.connection() as db:
        record = owner_dialogue._record(db, store.current(db))
        if record["revision"] == data["revision"]:
            for rel, value in data["files"].items():
                path = home / rel
                require(
                    path.resolve() == path and path.is_relative_to(home)
                    and (rel in (AUTH, ROUTER, MARKER, "config/workbench.json", "private/character.json")
                         or path.parent == home / "private/session-privacy"),
                    "invalid_settings_snapshot",
                )
                if value is None:
                    path.unlink(missing_ok=True)
                else:
                    atomic_json(path, value, durable=True)
    journal.unlink()


async def change_settings(work, *, revision, consent, **options):
    from .management.profiles import service_for
    from .management.resolution import resolve

    require(consent is True and work.pair["live"].get("community"), "model_consent_required")
    manager = work.models
    state = manager.state
    require(state["active"] == "simple", "settings_changed")
    require(revision == work.pair["revision"], "settings_changed")
    require(
        set(options) <= set("key base_url model jev_enabled jev_url jev_model jev_key".split())
        and all(k in options for k in ("key", "base_url", "model", "jev_enabled")),
        "invalid_model_options",
    )
    previous = resolve(state, "action")
    require(not state["connections"][resolve(state, "reply")["connection"]].get("reconnect")
            or options["key"], "new_key_required")
    if options["jev_enabled"] and previous["protocol"] == "jev":
        require(not state["connections"][previous["connection"]].get("reconnect") or options.get("jev_key"),
                "new_key_required")
    main, jev = models(**options, old=service_for(state, resolve(state, "reply")),
                       router=service_for(state, previous) if previous["protocol"] == "jev" else None)
    pending = manager.legacy(revision, main, jev)
    await manager.apply(ticket=pending["ticket"], consent=True)
    return describe(work)


async def commit(work, manager, revision, state, diff, *, finish):
    from persona_runtime.persistence import model_settings
    from .management.settings import projection

    config = work.config
    cfg = config.load()
    home = config.paths.home
    router = home / ROUTER
    main, jev = projection(state)
    require(main["encrypted_key"] and (not jev or jev["encrypted_key"]), "new_key_required")
    witness = session_privacy._witness(config, cfg, work.sid)
    files = [config.file, router, home / AUTH, home / MARKER, witness]
    previous = {
        "revision": work.pair["revision"],
        "files": {
            path.relative_to(home).as_posix(): json.loads(path.read_bytes()) if path.exists() else None
            for path in files
        },
    }
    journal = home / JOURNAL
    old_client = work.provider.client
    try:
        with work.store.connection(write=True) as db:
            pair = owner_dialogue._record(db, work.pid)
            require(pair["revision"] == revision and pair == work.pair, "settings_changed")
            authority(db, config, cfg, pair)
            atomic_json(journal, {"protected": protect(encoded(previous))}, durable=True)
            auth = save_services(config, main, jev, old_client.texts)
            auth["model_registry"] = model_settings.write(db, manager.instance, state)
            model_settings.reconnected(db)
            atomic_json(home / AUTH, auth, durable=True)
            cfg = config.load()
            recipients = session_privacy.recipients(config, cfg)
            permission = session_privacy.current(db, config, cfg, work.pid, work.sid, recipients)
            operation = identifier()
            session_privacy._record(
                db,
                config,
                cfg,
                work.pid,
                work.sid,
                permission["revision"] + 1,
                True,
                recipients,
                operation,
                fingerprint([operation, permission["recipient_hash"], auth]),
            )
            if diff["stop_action"] and db.execute(
                "SELECT 1 FROM sqlite_schema WHERE name='companion_worlds'"
            ).fetchone():
                db.execute("UPDATE companion_worlds SET control=0 WHERE active=1")
            pair.update(live=auth, revision=revision + 1)
            db.execute(
                "UPDATE knowledge_control SET value=? WHERE key=?",
                (encoded(pair), owner_dialogue.PREFIX + work.pid),
            )
            atomic_json(home / MARKER, {"mode": MODE, "binding": fingerprint(pair)}, durable=True)
            authority(db, config, cfg, pair)
            client = Transport(config, old_client.texts, desktop_only=not jev, community=True)
    except Exception:
        recover_settings(work.store)
        raise
    client.manager = manager
    manager.replaced(manager.state, state, finish)
    if revoke := diff.get("withdraw"):
        manager.withdraw(revoke["connection"], revoke["task"])
    work.pair = pair
    work.provider.auth = auth
    work.provider.client = client
    journal.unlink(missing_ok=True)
    if diff["stop_action"] and work.provider.plans and getattr(work.provider.plans.w, "public", False):
        work.provider.plans.w.stop("provider_changed")
    await old_client.close()
    await manager.expire()
