"""Transactional edits and preview for one local workbench."""

import json
import time
from copy import deepcopy

from persona_runtime.foundation.models import RuntimeErrorBase, identifier
from persona_runtime.persistence import model_settings

from . import catalog, profiles
from .resolution import DEEPSEEK_URLS, check, resolve


class Settings:
    def __init__(self, work):
        from persona_runtime.providers.community_models import ROUTER

        self.work = work
        self.pending = {}
        self.applied = {}
        self.directories = {}
        self.queries = {}
        if getattr(work, "first_run", False):
            self.state = work.initial
            return
        cfg = work.config.load()
        self.instance = cfg["instance_id"]
        with work.store.connection() as db:
            state = model_settings.read(db, self.instance, work.pair["live"])
            restored = model_settings.reconnect_required(db)
        if state is None:
            path = work.store.paths.home / ROUTER
            router = json.loads(path.read_bytes()) if path.is_file() else None
            state = catalog.seed(work.config, cfg["model"], router)
        catalog.validate(state)
        if restored:
            self.lock_restored(state)
        self.state = state

    @staticmethod
    def lock_restored(state):
        # Restored copies have no current witness for the validity of saved keys.
        for conn in state["connections"].values():
            conn.update(enabled=False, reconnect=True, version=identifier(), account=None)
        state["grants"].clear()
        state["action_epoch"] += 1

    def check_read(self):
        if not getattr(self.work, "first_run", False):
            self.work.transport("desktop").check_read()

    def view(self):
        self.check_read()
        return catalog.public(self.state) | {
            "revision": self.work.pair["revision"],
            "directories": self.directories,
        }

    def discard(self, *, ticket):
        self.pending.pop(ticket, None)
        return {"cancelled": True}

    def preview(self, *, revision, change):
        self.check_read()
        check(revision == self.work.pair["revision"], "settings_changed")
        check(isinstance(change, dict))
        try:
            state, target = catalog.edit(self.work.config, self.state, change)
            kind = change["kind"]
            diff = profiles.difference(
                self.state,
                state,
                grant=target if kind == "grant" else None,
                activating=bool(change.get("activate")),
            )
            if kind in ("revoke", "revoke_service"):
                if kind == "revoke":
                    current = resolve(
                        self.state,
                        change["task"],
                        profile=change.get("profile"),
                        backup=bool(change.get("backup")),
                    )
                    cid = current["connection"]
                else:
                    cid = self.state["models"][change["model"]]["connection"]
                diff["withdraw"] = {"connection": cid, "task": change["task"]}
            if kind == "connection":
                check(
                    not self.state["connections"].get(target)
                    or self.state["connections"][target]["protocol"]
                    == state["connections"][target]["protocol"],
                    "connection_protocol_changed",
                )
        except RuntimeErrorBase:
            raise
        except (KeyError, AttributeError, TypeError, ValueError, OverflowError) as exc:
            raise RuntimeErrorBase("invalid_model_options") from exc
        return self.stage(revision, state, diff, kind, target)

    def stage(self, revision, state, diff, kind, target):
        now = time.monotonic()
        self.pending = {k: v for k, v in self.pending.items() if v[0] > now}
        if len(self.pending) >= 8:
            self.pending.pop(next(iter(self.pending)))
        for shared in diff["shared"]:
            cid = shared["connection"]
            old = self.state["connections"][cid]
            shared["running"] = 0
            if (
                shared["replacement"]
                and old["enabled"]
                and old["base_url"] == state["connections"][cid]["base_url"]
            ):
                shared["running"] = len(self.using(cid, old["version"]))
        world = getattr(getattr(self.work, "provider", None), "plans", None)
        diff["has_control"] = bool(world and getattr(world.w, "allow_control", False))
        ticket = identifier()
        self.pending[ticket] = (now + 300, revision, state, diff, kind, target)
        return diff | {
            "ticket": ticket,
            "target": None if kind in ("revoke", "grant") else target,
            "in_progress": self.in_progress(),
        }

    def in_progress(self):
        if getattr(self.work, "first_run", False):
            return {"analysis": len(self.tasks)}
        with self.work.store.connection() as db:
            queued = db.execute("""SELECT count(*) FROM input_batches WHERE state IN
                ('collecting','sealed_waiting_capacity','interrupted_buffer')""").fetchone()[0]
            queued += db.execute("""SELECT count(*) FROM turns WHERE status IN ('running','queued')
                AND cancelled_at IS NULL""").fetchone()[0]
        return {
            "reply": queued,
            "analysis": len(getattr(self.work, "card_jobs", [])),
            "action": len(self.work.provider.jobs),
            "contact": sum(1 for role in getattr(self, "tasks", {}).values() if role == "contact"),
        }

    async def apply(self, *, ticket, consent=False, limits=False, finish=False, defer=None):
        from persona_runtime.providers.community_models import commit

        self.check_read()
        check(isinstance(ticket, str))
        if ticket in self.applied:
            return self.view() | {"applied": self.applied[ticket]}
        item = self.pending.get(ticket)
        check(item and item[0] > time.monotonic(), "preview_expired")
        _, revision, state, diff, kind, target = item
        check(self.work.pair["revision"] == revision, "settings_changed")
        check(not diff["permissions"] or consent is True, "model_consent_required")
        check(not diff["warnings"] or limits is True, "limit_confirmation_required")
        check(type(finish) is bool)
        if defer:
            check(type(defer) is list and kind != "grant")
            state, diff = deepcopy(state), dict(diff)
            for i in defer:
                check(type(i) is int and 0 <= i < len(diff["permissions"]))
                item = diff["permissions"][i]
                check(item["task"] != "reply" or item["backup"], "model_consent_required")
                plan = resolve(state, item["task"], backup=item["backup"])
                check(plan and plan["model"] == item["model"], "settings_changed")
                state["grants"].pop(plan["grant"], None)
                state["revoked"][plan["grant"]] = True
                if item["task"] == "action" and not diff["stop_action"]:
                    diff["stop_action"] = True
                    state["action_epoch"] += 1
        if getattr(self.work, "first_run", False):
            check(not self.tasks, "card_busy")
            self.work.pair["revision"] += 1
            Settings.replaced(self, self.state, state, False)
            await self.expire()
        else:
            await commit(self.work, self, revision, state, diff, finish=finish)
        self.applied[ticket] = self.work.pair["revision"]
        if len(self.applied) > 32:
            self.applied.pop(next(iter(self.applied)))
        self.pending.pop(ticket, None)
        for pending, (expiry, old_revision, *_) in list(self.pending.items()):
            if old_revision < self.work.pair["revision"]:
                # Preserve the reason for the conflict, release the superseded draft and secret.
                self.pending[pending] = (expiry, old_revision, None, None, None, None)
        if kind == "connection":
            try:
                await self.refresh(connection=target)
            except RuntimeErrorBase as exc:
                if str(exc) not in ("settings_changed", "unknown_connection"):
                    raise
        return self.view() | {"applied": self.applied[ticket]}

    async def refresh(self, *, connection):
        from .clients import directory

        self.check_read()
        conn = self.state["connections"].get(connection)
        check(conn, "unknown_connection")
        version = conn["version"]
        query = self.queries[connection] = identifier()

        def guard():
            current = self.state["connections"].get(connection)
            check(
                current
                and current["version"] == version
                and current["enabled"] == conn["enabled"]
                and self.queries.get(connection) == query,
                "settings_changed",
            )

        result = {
            "status": "unavailable",
            "models": self.directories.get(connection, {}).get("models", []),
        }
        if not conn["enabled"]:
            result["status"] = "disabled"
        elif conn["protocol"] == "jev":
            result["status"] = "manual"
        else:
            try:
                result = {
                    "status": "ok",
                    "models": await directory(conn | {"profile": self.state["active"]}, guard),
                }
            except RuntimeErrorBase as exc:
                result["status"] = str(exc)
        guard()
        self.directories[connection] = result
        return result

    def legacy(self, revision, main, jev):
        state = deepcopy(self.state)
        simple = state["profiles"]["simple"]
        for task, src in (("reply", main), ("action", jev)):
            if not src:
                simple[task] = {}
                continue
            cid = None
            previous = simple[task].get("model")
            mode = (
                "jev"
                if task == "action"
                else ("deepseek" if src["base_url"] in DEEPSEEK_URLS else "compatible")
            )
            conn = catalog.connect(
                self.work.config, "Jev" if task == "action" else "正文服务", mode, src
            )
            if previous:
                prev_id = state["models"][previous]["connection"]
                old = state["connections"][prev_id]
                if old["base_url"] == src["base_url"]:
                    cid = prev_id
                    conn.update(label=old["label"], budget=old["budget"])
                    if old["account"] == conn["account"]:
                        conn.update(version=old["version"], encrypted_key=old["encrypted_key"])
            cid = cid or identifier()
            state["connections"][cid] = conn
            mid = catalog.upsert_model(state, {"connection": cid, "name": src["name"]})
            simple[task] = {"model": mid}
        state["active"] = "simple"
        catalog.validate(state)
        diff = profiles.difference(self.state, state, activating=True)
        return self.stage(revision, state, diff, "legacy", None)

    def replaced(self, previous, state, finish):
        self.state = state
        for cid in list(self.directories):
            if state["connections"].get(cid) != previous["connections"].get(cid):
                del self.directories[cid]


def projection(state):
    reply, action = (resolve(state, k) for k in ("reply", "action"))
    return profiles.service_for(state, reply), (
        profiles.service_for(state, action) if action["protocol"] == "jev" else None
    )


def snapshot(manager):
    data = profiles.plans(manager.state)
    return {k: data[k] for k in ("reply", "reply_backup", "action", "epoch") if k in data}


def signing_view(record):
    """The dialogue binding is stable across model edits, including changes made mid-turn."""
    return {k: v for k, v in record.items() if k not in ("revision", "live")} | {
        "community": record["live"]["edition"]
    }
