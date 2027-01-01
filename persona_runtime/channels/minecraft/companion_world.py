"""A short pairing offer connects one community profile to its owner's local maid."""

import json
import os
import re
import secrets
import time
from pathlib import Path
from uuid import UUID

from persona_runtime.persistence.archive import encoded, fingerprint
from persona_runtime.dialogue.companion.companion_identity import current, idle
from persona_runtime.foundation.config import atomic_json
from persona_runtime.operations.instance import InstanceLock
from persona_runtime.channels.minecraft.local_minecraft import MinecraftChannel
from persona_runtime.channels.local.local_relay import require
from persona_runtime.foundation.models import RuntimeErrorBase, identifier, timestamp
from persona_runtime.channels.minecraft.world_link import WorldLink, folder_ok

OFFER_SECONDS = 180
LINK = "pcar-local-link.json"
GUARD = "pcar-companion.json"
STAMP = "winefox-instance.id"


def _file(path):
    require(
        path.is_file()
        and not path.is_symlink()
        and path.resolve() == path
        and path.stat().st_size < 16384,
        "invalid_game_file",
    )
    value = json.loads(path.read_bytes())
    require(isinstance(value, dict), "invalid_game_file")
    return value


def _world(value):
    require(
        type(value) is str
        and 0 < len(value) < 2048
        and "\x00" not in value
        and not value.startswith(("\\\\", "//")),
        "wrong_world",
    )
    root = Path(value)
    require(
        root.is_absolute()
        and root.parent.name == "saves"
        and root.is_dir()
        and root.resolve() == root
        and not root.is_junction()
        and (root / "level.dat").is_file(),
        "wrong_world",
    )
    config = root.parents[1] / "config"
    require(
        config.is_dir() and config.resolve() == config and not config.is_junction(), "invalid_game_file"
    )
    require(not (root / "winefox-private.json").exists(), "private_world_reserved")
    return root


def _slug(value):
    require(type(value) is str and str(UUID(value)) == value, "invalid_game_identity")
    return value


def _labels(work):
    data = current(work)
    return {"name": data["name"], "player": data["owner"] or "我"}


class Pairing:
    def __init__(self, server, *, bridge=None, clock=time.time):
        self.server, self.work = server, server.work
        self.clock = clock
        self.bridge = Path(bridge) if bridge else Path(os.environ["LOCALAPPDATA"]) / "PCAR" / "bridge"
        self.offer_file = self.bridge / "offer.json"
        self.offer = self.candidate = self.selected = None
        self.lock = self.game_lock = self.link_file = None
        self.problem = None
        self.last_labels = None

    def _read(self, db):
        return db.execute(
            "SELECT * FROM companion_worlds WHERE conversation_id=? AND active=1",
            (self.work.conversation.id,),
        ).fetchone()

    def start(self):
        with self.work.store.connection() as db:
            row = self._read(db)
            if not row:
                return
            self.selected = json.loads(row["details"])
            control = bool(row["control"])
        try:
            self._connect(self.selected, control)
        except (OSError, ValueError, KeyError, RuntimeErrorBase) as exc:
            self.problem = str(exc) if isinstance(exc, RuntimeErrorBase) else "invalid_game_file"

    def _cleanup_offer(self):
        self.server.keys.pop("pairing", None)
        try:
            if (
                self.offer
                and self.offer_file.is_file()
                and _file(self.offer_file).get("id") == self.offer["id"]
            ):
                self.offer_file.unlink()
        finally:
            self.offer = self.candidate = None
            if self.lock:
                self.lock.close()
                self.lock = None

    def expire(self):
        if self.offer and self.offer["expires"] <= self.clock():
            self._cleanup_offer()

    def status(self):
        self.expire()
        w = self.server.world
        out = {
            "paired": bool(self.selected),
            "problem": self.problem,
            "bridge": "2.1",
            "service": "main" if self.work.pair["live"]["desktop_only"] else "jev",
        }
        if manager := getattr(self.work, "models", None):
            from persona_runtime.providers.management.resolution import resolve
            plan = resolve(manager.state, "action")
            contact = resolve(manager.state, "contact")
            out.update(service="jev" if plan["protocol"] == "jev" else "main", decision=plan["name"],
                       decision_service=manager.state["connections"][plan["connection"]]["label"],
                       share_scene="scene" in resolve(manager.state, "reply")["scopes"],
                       share_recent="recent_eighteen" in contact["scopes"],
                       share_commands="recent_two" in plan["scopes"],
                       contact_model=manager.state["connections"][contact["connection"]]["label"]+" / "+contact["name"],
                       decision_epoch=manager.state["action_epoch"])
        if self.offer:
            out.update(expires=self.offer["expires"], code=self.offer["code"])
        if self.candidate:
            out["candidate"] = {
                k: self.candidate[k] for k in ("label", "model", "match", "world_name", "dimension")
            }
        if self.selected:
            out["world_name"] = Path(self.selected["root"]).name
        if w:
            summary = w.summary()
            out.update({k: summary[k] for k in ("state", "active", "controllable", "commission")})
            view = summary.get("observed") or {}
            out.update(
                allowed=w.allow_control,
                work_version=summary["work_version"],
                model=view.get("ysm_model") or view.get("model"),
                sitting=view.get("sitting"),
                current=summary["current"],
            )
        return out

    def begin(self):
        require(not self.selected and not self.offer, "already_paired")
        self.work.transport("desktop").check_read()
        self.bridge.mkdir(parents=True, exist_ok=True)
        require(self.bridge.resolve() == self.bridge, "invalid_game_file")
        self.lock = InstanceLock(self.bridge / "offer.lock")
        try:
            self.offer = {
                "kind": "pcar-offer-v1",
                "id": identifier(),
                "expires": int(self.clock()) + OFFER_SECONDS,
                "code": f"{secrets.randbelow(1000000):06d}",
                "name": _labels(self.work)["name"],
                "port": int(self.server.origin.rsplit(":", 1)[1]),
            }
            key = self.server.keys["pairing"] = secrets.token_urlsafe(32)
            atomic_json(self.offer_file, self.offer | {"key": key}, durable=True)
            return self.status()
        except Exception:
            self._cleanup_offer()
            raise

    def propose(self, method, args):
        self.expire()
        require(
            self.offer
            and not self.selected
            and method == "select"
            and type(args) is dict
            and args.get("id") == self.offer["id"],
            "pairing_expired",
        )
        root = _world(args["root"])
        dim = args["dimension"]
        require(
            type(dim) is str and len(dim) <= 200 and re.fullmatch(r"[a-z0-9._-]+:[a-z0-9_./-]+", dim),
            "invalid_game_identity",
        )
        owner, maid = _slug(args["owner"]), _slug(args["maid"])
        require(
            maid != owner and type(args["time"]) is int and 0 <= args["time"] < 2**63,
            "invalid_game_identity",
        )
        require(
            all(type(args[k]) is str and len(args[k]) <= 256 for k in ("label", "model")),
            "invalid_game_identity",
        )
        require(
            not self.candidate
            or all(args[k] == self.candidate[k] for k in ("root", "owner", "maid", "dimension")),
            "different_pair_requested",
        )
        self.candidate = {
            "root": str(root),
            "world_name": root.name,
            "maid": maid,
            "owner": owner,
            "dimension": dim,
            "floor": args["time"],
            "directory_key": root.stat().st_ino,
            "version": 1,
            "model": args["model"],
            "label": args["label"],
            "match": fingerprint([self.offer["id"], str(root), owner, maid, dim]),
        }
        return {"code": self.offer["code"], "name": self.offer["name"], "accepted": True}

    def _guard(self, pair):
        return {
            "kind": "pcar-companion-v1",
            **{k: pair[k] for k in ("owner", "maid", "world", "binding")},
        }

    def _publish(self):
        w, s = self.server.world, self.server
        labels = _labels(self.work)
        if not w:
            return
        path = self.link_file
        if path.exists():
            require(_file(path).get("binding") == w.binding, "game_link_exists")
        atomic_json(
            path,
            {
                "kind": "pcar-local-v1",
                "maid_orders": 1,
                "live": True,
                "controller": w.controller,
                "binding": w.binding,
                "port": int(s.origin.rsplit(":", 1)[1]),
                "key": s.keys["game"],
                "chat_key": s.keys["minecraft"],
                **{k: w.pair[k] for k in ("world", "owner", "maid", "root", "dimension")},
                **labels,
            },
            durable=True,
        )
        self.last_labels = labels

    def _connect(self, pair, control):
        s = self.server
        root = _world(pair["root"])
        require(folder_ok(pair) and _file(root / GUARD) == self._guard(pair), "world_binding_changed")
        path = root.parents[1] / "config" / LINK
        lock = InstanceLock(self.bridge / ("game-" + fingerprint(str(path).casefold()) + ".lock"))
        try:
            require(not (path.parent / "winefox-local-link.json").exists(), "game_link_exists")
            w = WorldLink(self.work, pair, public=True)
            if path.exists():
                require(_file(path).get("binding") == w.binding, "game_link_exists")
            w.arm_on_first_join = w.allow_control = control and not s.desktop.paused
            self.work.provider.attach(self.work, w)
            s.minecraft = MinecraftChannel(self.work, w)
            s.keys.update(game=secrets.token_urlsafe(32), minecraft=secrets.token_urlsafe(32))
            s.world = s.desktop.world = w
            self.link_file, self.game_lock = path, lock
            self._publish()
            self.problem = None
        except Exception:
            self._disconnect()
            lock.close()
            raise

    def _disconnect(self, why="detached"):
        s = self.server
        w = s.world
        try:
            if w:
                w.stop(why)
                if s.minecraft:
                    s.minecraft.reconcile(closing=True)
                if (
                    self.link_file
                    and self.link_file.is_file()
                    and _file(self.link_file).get("controller") == w.controller
                ):
                    self.link_file.unlink()
        finally:
            s.keys.pop("game", None)
            s.keys.pop("minecraft", None)
            s.world = s.desktop.world = s.minecraft = self.link_file = None
            self.work.provider.plans = None
            if self.game_lock:
                self.game_lock.close()
                self.game_lock = None

    def _check_control(self, decision_epoch):
        if manager := getattr(self.work, "models", None):
            from persona_runtime.providers.management.resolution import resolve
            require(decision_epoch == manager.state["action_epoch"] or
                    decision_epoch is None and manager.state["action_epoch"] == 1, "world_control_changed")
            manager.check(resolve(manager.state, "action"), "control")

    def confirm(self, *, match, control, decision_epoch=None):
        if control:
            self._check_control(decision_epoch)
        self.expire()
        c = self.candidate
        require(c and match == c["match"] and type(control) is bool, "pairing_expired")
        root = _world(c["root"])
        require(root.stat().st_ino == c["directory_key"], "world_binding_changed")
        stamp, guard = root / STAMP, root / GUARD
        require(not guard.exists() and not guard.is_symlink(), "world_already_paired")
        saved = None
        with self.work.store.connection() as db:
            require(not self._read(db), "already_paired")
            idle(self.work, db)
            if stamp.exists():
                require(
                    stamp.is_file() and stamp.resolve() == stamp and stamp.stat().st_size < 80,
                    "world_binding_changed",
                )
                world = _slug(stamp.read_text("ascii"))
                for row in db.execute(
                    "SELECT details FROM companion_worlds WHERE world=? AND conversation_id=?",
                    (world, self.work.conversation.id),
                ):
                    old = json.loads(row[0])
                    require(path_matches(old, root), "world_copy_needs_review")
                    if all(c[k] == old[k] for k in ("maid", "owner", "dimension")):
                        saved = old
            else:
                world = identifier()
                with stamp.open("x", encoding="ascii") as file:
                    file.write(world)
        pair = saved or {
            k: c[k] for k in ("root", "owner", "maid", "directory_key", "dimension", "floor", "version")
        }
        if not saved:
            pair.update(world=world, binding=identifier())
        record = self._guard(pair)
        with guard.open("x", encoding="utf8") as file:
            file.write(encoded(record))
        try:
            self._connect(pair, control)
            with self.work.store.connection(write=True) as db:
                db.execute(
                    """INSERT INTO companion_worlds VALUES(?,?,?,?,?,1,?,?)
                    ON CONFLICT(binding) DO UPDATE SET active=1,control=excluded.control,changed=excluded.changed""",
                    (
                        pair["binding"],
                        self.work.conversation.id,
                        str(root),
                        world,
                        encoded(pair),
                        int(control),
                        timestamp(),
                    ),
                )
        except Exception:
            self._disconnect()
            if guard.is_file() and _file(guard) == record:
                guard.unlink()
            raise
        self.selected = pair
        self._cleanup_offer()
        return self.status()

    def detach(self):
        pair = self.selected
        require(pair, "not_paired")
        self._disconnect()
        with self.work.store.connection(write=True) as db:
            row = self._read(db)
            require(row and row["binding"] == pair["binding"], "world_binding_changed")
            db.execute(
                "UPDATE companion_worlds SET active=0,control=0,changed=? WHERE binding=?",
                (timestamp(), pair["binding"]),
            )
            db.execute(
                """UPDATE conversation_endpoints SET enabled=0, revision=revision+1
                       WHERE conversation_id=? AND channel='minecraft' AND enabled=1""",
                (self.work.conversation.id,),
            )
        self.selected = self.problem = None
        root = Path(pair["root"])
        guard = root / GUARD
        if folder_ok(pair) and guard.is_file() and _file(guard) == self._guard(pair):
            guard.unlink()
        return self.status()

    def control(self, *, enabled, decision_epoch=None):
        w = self.server.world
        require(w and type(enabled) is bool, "not_paired")
        if enabled:
            self._check_control(decision_epoch)
            require(not self.server.desktop.paused, "uc_paused")
        with self.work.store.connection(write=True) as db:
            db.execute(
                "UPDATE companion_worlds SET control=?,changed=? WHERE binding=? AND active=1",
                (int(enabled), timestamp(), self.selected["binding"]),
            )
        w.allow_control = enabled
        if enabled and w.state() == "running":
            w.control(True, w.epoch)
        elif enabled:
            w.arm_on_first_join = True
        else:
            w.stop("control_off")
        return self.status()

    def rpc(self, method, args):
        self.work.transport("desktop").check_read()
        self.expire()
        if method == "pair_cancel":
            self._cleanup_offer()
            return self.status()
        if method == "pair_retry":
            require(self.selected and not self.server.world, "not_paired")
            self.start()
            return self.status()
        routes = {
            "pair_status": self.status,
            "pair_begin": self.begin,
            "pair_confirm": self.confirm,
            "pair_detach": self.detach,
            "pair_control": self.control,
        }
        require(method in routes and type(args) is dict, "local_operation_denied")
        return routes[method](**args)

    def close(self):
        self._cleanup_offer()
        if self.link_file:
            self._disconnect("service_stop")


def path_matches(old, root):
    return Path(old["root"]) == root and old["directory_key"] == root.stat().st_ino
