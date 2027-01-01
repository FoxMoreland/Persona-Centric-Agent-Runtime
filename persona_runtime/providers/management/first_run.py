"""Draft model choices before a community instance exists."""

import secrets
import sqlite3
from contextlib import closing, contextmanager
from copy import deepcopy

from persona_runtime.dialogue.sessions.session_privacy import account
from persona_runtime.foundation.security import unprotect
from persona_runtime.providers.community_models import models

from . import catalog, usage
from .dispatch import Manager
from .profiles import authorization, routes
from .resolution import check, permission, permission_variants
from .settings import projection


class Draft:
    """Keep settings in memory. Only non-content metering survives an interrupted setup."""

    first_run = True

    def __init__(self, folder, values):
        self.folder = folder
        self.pair = {"revision": 1}
        self.store = self.config = self
        self._token = secrets.token_urlsafe(32)
        settings = {
            k: v
            for k, v in values.items()
            if k in ("base_url", "key", "model", "jev_enabled", "jev_url", "jev_model", "jev_key")
        }
        self.initial = catalog.seed(self, *models(**settings))
        self.manager = Manager(self)
        del self.initial

    def token(self):
        return self._token

    @contextmanager
    def connection(self, *, write=False):
        self.folder.mkdir(parents=True, exist_ok=True)
        file = self.folder / "usage.sqlite3"
        check(file.resolve() == file, "invalid_progress")
        with closing(sqlite3.connect(file)) as db, db:
            db.row_factory = sqlite3.Row
            yield db

    def summary(self, revision):
        check(revision == self.pair["revision"] and not self.manager.tasks, "settings_changed")
        state = self.manager.state
        check(
            not authorization(state, routes(state)["reply"]),
            "task_permission_required",
        )
        return projection(state)

    def materialize(self, config, db):
        """Bind the chosen services to the new instance's account witness."""
        state = deepcopy(self.manager.state)
        granted, revoked = {}, {}
        for cid, conn in state["connections"].items():
            new = dict(conn, account=account(config, unprotect(conn["encrypted_key"])))
            for model in state["models"].values():
                if model["connection"] != cid:
                    continue
                for task in catalog.TASKS:
                    for old_id, scopes in permission_variants(conn, model["name"], task):
                        new_id = permission(new, model["name"], task, scopes)
                        if old_id in state["grants"]:
                            granted[new_id] = state["grants"][old_id]
                        if old_id in state["revoked"]:
                            revoked[new_id] = True
            state["connections"][cid] = new
        state["grants"] = granted
        state["revoked"] = revoked
        transfer_usage(self.folder, db)
        return state


def transfer_usage(folder, db):
    file = folder / "usage.sqlite3"
    if file.exists():
        check(file.resolve() == file, "invalid_progress")
        usage.install(db)
        with closing(sqlite3.connect(file.as_uri() + "?mode=ro", uri=True)) as source:
            if source.execute("SELECT 1 FROM sqlite_schema WHERE name='model_attempts'").fetchone():
                entries = source.execute("SELECT * FROM model_attempts")
                db.executemany(
                    "INSERT OR IGNORE INTO model_attempts VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)", entries
                )
