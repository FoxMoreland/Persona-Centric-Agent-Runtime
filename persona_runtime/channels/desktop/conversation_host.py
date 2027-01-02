"""Private host operations shared by the tray and the browser workbench."""

import asyncio
from pathlib import Path

from persona_runtime.channels.local.local_relay import require, settle
from persona_runtime.foundation.models import RuntimeErrorBase, identifier, timestamp
from persona_runtime.dialogue.sessions.owner_timeline import read_pair


def model_panel():
    root = Path(__file__).resolve().parents[2] / "workbench_web"
    return (root / "model_manager.html").read_text(encoding="utf8").replace(
        "/* model-manager */", (root / "model_manager.js").read_text(encoding="utf8")
    )


def document():
    root = (Path(__file__).resolve().parents[2] / "workbench_web")
    page = (root / "conversation.html").read_text(encoding="utf8")
    from persona_runtime.imports.companion_intake import panel
    page = page.replace("<!-- companion -->", (root / "companion_panel.html").read_text(encoding="utf8"))
    return page.replace("<!-- intake -->", panel()).replace("<!-- model manager -->", model_panel())


class Desktop:
    def __init__(self, work, world):
        self.work = work
        self.uc = work.conversation
        self.client = self.uc.device("desktop")
        self.world = world
        self.generation = identifier()
        self.rebuilding = None
        self.paused = bool(self._settings()["paused"])
        self.startup = None
        self.announcements = None
        self.expirations = {}
        self.pairing = None
        self._recover()

    def _recover(self, publication=None):
        # Unclaimed work survives. Leased output has an uncertain fate after a host failure.
        with self.work.store.connection(write=True) as db:
            self.client.check(db)
            rows = db.execute(
                """SELECT p.id,u.turn_id,u.id FROM local_returns r
                JOIN expression_speech_publications p ON r.publication_id=p.id
                JOIN expression_speech_units u ON u.id=p.utterance_id
                JOIN owner_dialogue_groups g ON g.turn_id=u.turn_id AND g.stream=?
                WHERE r.status IN ('offered','collected') AND p.state='routed'
                AND r.entry<>'minecraft' AND (? IS NULL OR p.id=?)""",
                (self.uc.id, publication, publication),
            ).fetchall()
            for pub, tid, unit in rows:
                settle(db, tid, pub, unit, "unknown", timestamp())

    def expire(self, publication):
        handle = self.expirations.pop(publication, None)
        if handle:
            handle.cancel()
        self._recover(publication)

    def take(self, **args):
        result = self.client.take(**args)
        if result.get("new_offer"):
            pub = result["publication_id"]
            self.expirations[pub] = asyncio.get_running_loop().call_later(60, self.expire, pub)
        return result

    def confirm(self, **args):
        result = self.client.confirm(**args)
        if result["state"] in ("relayed", "unknown"):
            handle = self.expirations.pop(args["publication_id"], None)
            if handle:
                handle.cancel()
        return result

    def close(self):
        for handle in self.expirations.values():
            handle.cancel()
        self.expirations.clear()

    def _settings(self):
        with read_pair(self.work.store) as db:
            self.client.check(db)
            return dict(
                db.execute(
                    "SELECT * FROM conversation_settings WHERE conversation_id=?", (self.uc.id,)
                ).fetchone()
            )

    def draft(self, *, text, revision):
        require(type(text) is str and len(text) <= 24000 and type(revision) is int, "invalid_draft")
        with self.work.store.connection(write=True) as db:
            self.client.check(db)
            touched = db.execute(
                """UPDATE conversation_settings SET draft=?,draft_revision=draft_revision+1
                WHERE conversation_id=? AND draft_revision=?""",
                (text, self.uc.id, revision),
            ).rowcount
            require(touched, "uc_draft_changed")
        return {"revision": revision + 1}

    def pause(self, *, paused):
        require(type(paused) is bool, "invalid_control")
        with self.work.store.connection(write=True) as db:
            self.client.check(db)
            db.execute(
                "UPDATE conversation_settings SET paused=? WHERE conversation_id=?",
                (int(paused), self.uc.id),
            )
        self.paused = paused
        if paused and self.world:
            self.world.stop("operator_stop")
        return {"paused": paused}

    def status(self):
        with read_pair(self.work.store) as db:
            self.client.check(db)
            latest = db.execute(
                """SELECT coalesce(max(revision),0) FROM chatlog.conversation_changes
                WHERE conversation_id=?""",
                (self.uc.id,),
            ).fetchone()[0]
            batch = db.execute(
                """SELECT b.state,t.status,t.error_code,g.turn_id,g.batch_id FROM owner_dialogue_groups g
                LEFT JOIN turns t ON t.id=g.turn_id LEFT JOIN input_batches b ON b.id=g.batch_id
                WHERE g.stream=? AND g.successor IS NULL ORDER BY g.last_seq DESC LIMIT 1""",
                (self.uc.id,),
            ).fetchone()
            failed_to_connect = False
            if (batch and batch[1] in ("failed", "interrupted") and
                    db.execute("SELECT 1 FROM sqlite_schema WHERE name='model_attempts'").fetchone()):
                attempt = db.execute(
                    """SELECT outcome FROM model_attempts WHERE job=? AND kind='reply'
                       ORDER BY rowid DESC LIMIT 1""", (batch[4] or batch[3],)
                ).fetchone()
                failed_to_connect = bool(attempt and attempt[0] == "unsent")
            name = db.execute("SELECT name FROM personas WHERE id=?", (self.work.pid,)).fetchone()[0]
        game = self.world.summary() if self.world else {}
        index = self.uc.recall
        return {
            "generation": self.generation,
            "conversation": self.uc.id,
            "revision": str(latest),
            "state": "paused" if self.paused else "online",
            "name": name,
            "model": self.work.config.load()["model"]["name"],
            "live": bool(self.work.pair.get("live")),
            "response": (batch[1] or batch[0]) if batch else None,
            "model_connection_failed": failed_to_connect,
            "world": {k: game.get(k) for k in ("state", "active", "epoch", "commission", "current", "motion")},
            "paired": bool(self.pairing and self.pairing.selected),
            "search": index.health if index else {"state": "unavailable"},
            "startup": self.startup.enabled() if self.startup else None,
        }

    async def rebuild(self):
        require(self.uc.recall, "uc_index_unavailable")
        require(not self.rebuilding or self.rebuilding.done(), "uc_rebuilding")
        self.rebuilding = asyncio.create_task(asyncio.to_thread(self.uc.recall.rebuild))
        await self.rebuilding
        return {"rebuilding": True}

    def rpc(self, method, args):
        require(type(method) is str and type(args) is dict, "local_operation_denied")
        if self.announcements is not None and method in ("announcements", "read_announcement"):
            import json

            from persona_runtime.foundation.config import atomic_json

            self.client.check_read()
            from persona_runtime.community_launch import VERSION
            path = self.work.store.paths.home / "runtime" / ("announcement-" + VERSION + ".json")
            if method == "read_announcement":
                atomic_json(path, {"read": True})
                return {"read": True}
            return {
                "unread": not path.exists(),
                "entries": json.loads(self.announcements.read_bytes())["entries"],
            }
        if method.startswith("pair_") and self.pairing:
            return self.pairing.rpc(method, args)
        if method in ("card", "save_card"):
            from persona_runtime.dialogue.companion.companion_identity import current, revise

            if method == "card":
                return current(self.work, **args)
            require(set(args) <= {"name", "character", "owner", "revision", "restore"}, "invalid_fields")
            result = revise(self.work, **args)
            if self.pairing and self.world:
                self.pairing._publish()
            return result
        if method in ("models", "save_models"):
            from persona_runtime.providers.community_models import change_settings, describe

            self.client.check_read()
            return describe(self.work) if method == "models" else change_settings(self.work, **args)
        if method.startswith("model_") and self.work.models:
            self.client.check_read()
            return self.work.models.rpc(method, args)
        if method == "open":
            s = self._settings()
            return self.status() | {
                "draft": s["draft"],
                "draft_revision": s["draft_revision"],
                "public_desktop": bool(self.work.pair.get("live", {}).get("community")),
                "announcements": self.announcements is not None,
            }
        if method == "startup":
            require(self.startup and type(args.get("enabled")) is bool, "uc_startup_unavailable")
            return {"enabled": self.startup.set_enabled(args["enabled"])}
        if method == "notice_seen" and set(args)=={"event_id"}:
            from persona_runtime.channels.minecraft.maid_contact import seen
            return seen(self.work,args["event_id"])
        if method == "history":
            require("private_window" not in args, "local_operation_denied")
            return asyncio.to_thread(self.uc.page, **args)
        actions = {
            "withdraw": self.uc.withdraw,
            "correct": self.uc.correct,
            "health": self.status,
            "submit": self.client.submit,
            "pending": self.client.pending,
            "status": self.client.status,
            "take": self.take,
            "confirm": self.confirm,
            "draft": self.draft,
            "pause": self.pause,
            "new_segment": self.uc.new_segment,
            "rebuild": self.rebuild,
        }
        if method not in actions or ("clock" in args or "proof" in args):
            raise RuntimeErrorBase("local_operation_denied")
        return actions[method](**args)
