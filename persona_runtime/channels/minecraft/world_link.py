"""Durable commands for one explicitly paired single-player world. No arbitrary command execution."""

import json
import math
import re
import secrets
import sqlite3
import time
from contextlib import closing, contextmanager
from pathlib import Path

from persona_runtime.persistence.archive import encoded, fingerprint
from persona_runtime.channels.local.local_relay import require
from persona_runtime.foundation.models import RuntimeErrorBase, identifier

ACTIONS = {
    "sit": ("sitting", True),
    "stand": ("sitting", False),
    "home": ("home", True),
    "follow": ("home", False),
    "day": ("schedule", "DAY"),
    "night": ("schedule", "NIGHT"),
    "all": ("schedule", "ALL"),
}
STATES = {
    "absent",
    "loading",
    "paused",
    "unloaded",
    "mismatch",
    "wrong_world",
    "multiplayer",
    "closed",
    "inactive",
    "unavailable",
    "running",
    "stalled",
    "owner_missing",
    "wrong_dimension",
    "dead",
    "rollback",
}
LIVE_SECONDS = 1.6
TIMEOUT_MS = 2000
PUBLIC = {
    "game_time",
    "daytime",
    "nearby",
    "server_tick",
    "maid_tick",
    "model",
    "ysm_model",
    "health",
    "hunger",
    "sitting",
    "ordered",
    "home",
    "schedule",
    "task",
    "position",
    "distance",
    "player_position",
    "area",
    "dimension",
    "main_hand",
    "off_hand",
    "activity",
    "mobile",
    "owner_present",
    "focus",
    "alive",
    "sleeping",
    "passenger",
    "paused",
}


def folder_ok(pair):
    path = Path(pair["root"])
    stamp = path / "winefox-instance.id"
    try:
        return (
            path.is_dir()
            and path.resolve() == path
            and not path.is_junction()
            and path.stat().st_ino == pair["directory_key"]
            and stamp.is_file()
            and not stamp.is_symlink()
            and stamp.read_text(encoding="ascii") == pair["world"]
        )
    except (OSError, ValueError):
        return False


def check_id(value):
    require(type(value) is str and re.fullmatch("[0-9a-zA-Z_-]{1,120}", value), "invalid_operation_id")


def clean_view(value):
    require(isinstance(value, dict) and len(encoded(value)) <= 6000, "invalid_world_observation")
    view = {k: v for k, v in value.items() if k in PUBLIC}
    for key in ("game_time", "server_tick", "maid_tick"):
        require(type(view.get(key)) is int and 0 <= view[key] < 2**63, "invalid_world_clock")
    for key in ("sitting", "ordered", "home", "alive", "owner_present", "paused"):
        require(type(view.get(key)) is bool, "invalid_world_state")
    require(
        view.get("schedule") in ("DAY", "NIGHT", "ALL")
        and isinstance(view.get("area"), dict)
        and isinstance(view.get("dimension"), str),
        "invalid_world_state",
    )
    for k in ("position", "player_position"):
        require(
            isinstance(view.get(k), list)
            and len(view[k]) == 3
            and all(type(n) in (int, float) and math.isfinite(n) for n in view[k]),
            "invalid_world_position",
        )
    return view


def matches(action, view):
    key, value = ACTIONS[action]
    return view.get(key) == value and (key != "sitting" or view.get("ordered") == value)


class WorldLink:
    def __init__(self, work, pair, *, clock=time.monotonic, wall=time.time, public=False):
        require(
            folder_ok(pair) and pair.get("version") == 1 and pair["owner"] != pair["maid"], "wrong_world"
        )
        self.work = work
        self.pair = dict(pair)
        self.clock = clock
        self.wall = wall
        self.instance = work.pair["stream"]
        self.binding = fingerprint([self.instance, pair])
        self.public = public
        self.allow_control = False
        dbname = f"minecraft-{self.binding}.sqlite3" if public else "winefox-actions.sqlite3"
        self.path = work.store.paths.home / "data/database" / dbname
        self.epoch = None
        self.controller = identifier()
        self.observed = None
        self.advanced = None
        self.received = None
        self.last_tick = None
        self.active = False
        self.mode = "absent"
        self.last_seq = -1
        self.generation = 0
        self.arm_on_first_join = False
        self.step_valid = None
        self.hunts = None
        self.orders = None
        self.private_screen = None
        self.private_mode = None
        self.rollback_epoch = None
        self.path.parent.mkdir(exist_ok=True, parents=True)
        with self.db() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS world(
                id INTEGER PRIMARY KEY CHECK(id=1), binding TEXT NOT NULL, high INTEGER NOT NULL,
                observed TEXT,seen_ms INTEGER)""")
            db.execute(
                """CREATE TABLE IF NOT EXISTS sessions(epoch TEXT PRIMARY KEY,retired INTEGER NOT NULL)"""
            )
            db.execute("""CREATE TABLE IF NOT EXISTS commands(
                id TEXT PRIMARY KEY,kind TEXT NOT NULL,entry TEXT NOT NULL,source TEXT UNIQUE,
                epoch TEXT NOT NULL,generation INTEGER NOT NULL,status TEXT NOT NULL,
                issued_key TEXT UNIQUE,created INTEGER NOT NULL,deadline INTEGER NOT NULL,
                issued INTEGER,finished INTEGER,reason TEXT,prior TEXT NOT NULL,observed TEXT,
                proof TEXT,attempts INTEGER NOT NULL DEFAULT 0 CHECK(attempts IN (0,1)))""")
            db.execute("INSERT OR IGNORE INTO world VALUES(1,?,?,NULL,NULL)", (self.binding, pair["floor"]))
            saved = db.execute("SELECT * FROM world WHERE id=1").fetchone()
            require(saved["binding"] == self.binding, "world_rebind_required")
            self.last_seen = saved["seen_ms"]
            self.observed = json.loads(saved["observed"]) if saved["observed"] else None
            self.high = saved["high"]
            self._invalidate(db, "service_restart")

    def now(self):
        return int(self.wall() * 1000)

    @contextmanager
    def db(self, write=True):
        with closing(
            sqlite3.connect(
                self.path.as_uri() + ("?mode=rwc" if write else "?mode=ro"),
                uri=True,
                timeout=3,
                isolation_level=None,
            )
        ) as db:
            db.row_factory = sqlite3.Row
            if write:
                db.execute("PRAGMA synchronous=FULL")
            with db:
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                yield db

    def _check(self):
        if getattr(self.work,"conversation",None):
            self.work.transport("desktop").check_read()
        else:
            self.work.client("desktop").check_read()
        require(folder_ok(self.pair), "wrong_world")

    def _invalidate(self, db, why):
        db.execute(
            """UPDATE commands SET status=CASE WHEN status='issued' THEN 'unknown' ELSE 'refused' END,
                    finished=?,reason=? WHERE status IN ('waiting','issued')""",
            (self.now(), why),
        )

    def _expire(self, db):
        db.execute(
            """UPDATE commands SET status=CASE WHEN status='issued' THEN 'unknown' ELSE 'expired' END,
                    finished=?,reason='deadline' WHERE status IN ('issued','waiting') AND deadline<=?""",
            (self.now(), self.now()),
        )

    def state(self):
        now = self.clock()
        if self.received is None:
            return "absent"
        # A clean integrated-server shutdown stays closed when the client exits too.
        if self.mode == "closed":
            return "closed"
        if now - self.received > LIVE_SECONDS:
            return "disconnected"
        if self.mode != "running":
            return self.mode
        if self.advanced is None or now - self.advanced > LIVE_SECONDS:
            return "stalled"
        return "running"

    def motion_status(self):
        notice = getattr(getattr(self.work, "provider", None), "motion_notice", None)
        return notice[2] if notice and notice[0] is self and self.clock() < notice[1] else None

    def commission(self, job=None):
        if self.orders and (job is None or str(job).startswith("m")):
            row=self.orders.public(job)
            if row and (row["active"] or not self.hunts or not (self.hunts.public() or {}).get("active")):
                return row
        return self.hunts.public(job) if self.hunts else None

    def summary(self):
        state = self.state()
        return {
            "state": state,
            "active": self.active,
            "controllable": bool(self.active and state == "running"),
            "generation": self.generation,
            "epoch": self.epoch,
            "binding": self.binding,
            "observed": self.observed,
            "seen_ms": self.last_seen,
            "current": state == "running",
            "motion": self.motion_status(),
            "commission":self.commission(),
            "work_version":1 if self.orders and self.orders.available else 0,
        }

    def status(self):
        self._check()
        return self.summary()

    def stop(self, why="operator_stop"):
        # A transport gap retires pending work. It does not revoke the player's
        # saved opt-in. Fresh, advancing samples are still required before rearming.
        rejoin = self.public and self.allow_control and why == "link_timeout"
        self.arm_on_first_join = rejoin
        self.allow_control = rejoin
        self.active = False
        self.generation += 1
        with self.db() as db:
            self._invalidate(db, why)
            if self.hunts:self.hunts.stop(db,why)
            if self.orders:self.orders.stop(db,why)
        return self.summary()

    def control(self, enabled, epoch=None):
        require(type(enabled) is bool, "invalid_control")
        if not enabled:
            return self.stop()
        self._check()
        require(not self.public or self.allow_control, "control_off")
        require(epoch and epoch == self.epoch and self.state() == "running", "world_not_ready")
        if not self.active:
            self.generation += 1
        self.active = True
        return self.summary()

    def _match(self, data):
        require(
            data.get("controller") == self.controller and data.get("binding") == self.binding,
            "world_controller_changed",
        )
        check_id(data.get("epoch"))
        self._check()

    def pulse(self, **data):
        self._match(data)
        epoch, seq, state = data["epoch"], data["seq"], data["state"]
        require(state in STATES and type(seq) is int and 0 <= seq < 2**63, "invalid_world_observation")
        now = self.clock()
        fresh = epoch != self.epoch
        require(fresh or seq > self.last_seq, "stale_world_pulse")
        if self.last_tick and self.last_tick[0] == epoch and self.state() == "disconnected":
            self.stop("link_timeout")
            self.last_tick = None
            self.advanced = None
        view = None
        if state == "running":
            view = clean_view(data.get("view"))
            if (data.get("world"), data.get("owner"), data.get("maid"), view["dimension"]) != (
                self.pair["world"],
                self.pair["owner"],
                self.pair["maid"],
                self.pair["dimension"],
            ):
                state = "mismatch"
            elif not view["owner_present"] or not view["alive"]:
                state = "unavailable"
            elif view["paused"]:
                state = "paused"
            elif epoch == self.rollback_epoch or view["game_time"] < self.high:
                state = "rollback"
        screen = mode = None
        if state == "running" and view.get("focus") is True and data.get("screen"):
            screen = data["screen"]
            mode = data.get("window", "private")
            check_id(screen)
            require(mode in ("private", "earlier", "owner"), "invalid_private_window")
        with self.db() as db:
            if fresh:
                prior = db.execute("SELECT retired FROM sessions WHERE epoch=?", (epoch,)).fetchone()
                require(not prior or not prior[0], "retired_world_session")
                db.execute("UPDATE sessions SET retired=1 WHERE epoch!=?", (epoch,))
                db.execute("INSERT OR IGNORE INTO sessions VALUES(?,0)", (epoch,))
                self._invalidate(db, "world_changed")
                self.epoch = epoch
                if self.public:
                    self.arm_on_first_join = self.allow_control
                self.active = False
                self.generation += 1
                self.advanced = self.last_tick = None
            self.last_seq = seq
            self.received = now
            self.mode = state
            self.private_screen, self.private_mode = screen, mode
            if state == "rollback":
                self.rollback_epoch = epoch
            if state == "running":
                ticks = (epoch, view["game_time"], view["server_tick"], view["maid_tick"])
                if self.last_tick and all(a > b for a, b in zip(ticks[1:], self.last_tick[1:])):
                    self.advanced = now
                self.last_tick = ticks
                self.observed = view
                self.high = view["game_time"]
                self.last_seen = self.now()
                db.execute(
                    "UPDATE world SET high=?,observed=?,seen_ms=? WHERE id=1",
                    (self.high, encoded(view), self.last_seen),
                )
            else:
                self.last_tick = self.advanced = None
                if state not in ("paused", "loading", "stalled", "unloaded"):
                    if self.active:
                        self.generation += 1
                    self.active = False
            if self.state() != "running":
                self._invalidate(db, self.state())
            self._expire(db)
            if self.arm_on_first_join and self.state()=="running":
                self.arm_on_first_join=False
                self.generation+=1
                self.active=True
            out = {
                "state": self.state(),
                "epoch": epoch,
                "active": self.active,
                "generation": self.generation,
            }
            if self.public and state == "running" and self.motion_status():
                out["motion"] = self.motion_status()
            if self.hunts:
                self.hunts.pulse(db,data,out)
            if self.orders:
                self.orders.pulse(db,data,out)
            if self.private_screen and self.state() == "running":
                out.update(screen=self.private_screen, window=self.private_mode)
            if self.active and self.state() == "running":
                candidate = db.execute(
                    "SELECT id FROM commands WHERE epoch=? AND generation=? AND status='waiting' ORDER BY rowid LIMIT 1",
                    (epoch, self.generation),
                ).fetchone()
                if candidate:
                    out["proposal"] = candidate[0]
            return out

    @staticmethod
    def _public(row, repeat=False):
        return {
            "id": row["id"],
            "action": row["kind"],
            "entry": row["entry"],
            "epoch": row["epoch"],
            "state": row["status"],
            "attempts": row["attempts"],
            "reason": row["reason"],
            "created_ms": row["created"],
            "finished_ms": row["finished"],
            "repeat": repeat,
            "before": json.loads(row["prior"]),
            "after": json.loads(row["observed"]) if row["observed"] else None,
        }

    def request(self, entry, op, action, source=None):
        check_id(op)
        require(entry in ("codex", "desktop") and action in ACTIONS, "invalid_world_action")
        self._check()
        if source is not None:
            port=self.work.conversation.device(entry) if self.work.pair.get("conversation_id") else self.work.client(entry)
            status = port.status(source)
            require(
                status["latest"]
                and status["state"] not in ("awaiting_confirmation", "cancelled", "interrupted_buffer"),
                "world_request_unavailable",
            )
            source = status["event_id"]
        if self.hunts and self.active and self.state()=="running":
            with self.db(False) as db:
                fresh=not db.execute("SELECT 1 FROM commands WHERE id=?",(op,)).fetchone()
            if fresh:
                self.hunts.before_motion({"steps":[action]})
                if self.orders:self.orders.before_motion({"steps":[action]})
        return self._enqueue(entry, op, action, source)

    def _enqueue(self,entry,op,action,source):
        check_id(op)
        require(action in ACTIONS and (entry in ("desktop","codex","minecraft") or
                self.work.pair.get("conversation_id") and source=="step."+op and self.step_valid),
                "invalid_world_action")
        with self.db() as db:
            prior = db.execute("SELECT * FROM commands WHERE id=?", (op,)).fetchone()
            if prior:
                require((prior["kind"], prior["source"]) == (action, source), "world_operation_conflict")
                return self._public(prior, True)
            if source:
                require(
                    not db.execute("SELECT 1 FROM commands WHERE source=?", (source,)).fetchone(),
                    "world_input_reused",
                )
            self._expire(db)
            require(self.active and self.state() == "running", "world_not_ready")
            require(
                not db.execute("SELECT 1 FROM commands WHERE status IN ('waiting','issued')").fetchone(),
                "world_command_busy",
            )
            now = self.now()
            unchanged = matches(action, self.observed)
            db.execute(
                """INSERT INTO commands(id,kind,entry,source,epoch,generation,status,created,deadline,
                finished,prior,observed) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    op,
                    action,
                    entry,
                    source,
                    self.epoch,
                    self.generation,
                    "unchanged" if unchanged else "waiting",
                    now,
                    now + TIMEOUT_MS,
                    now if unchanged else None,
                    encoded(self.observed),
                    encoded(self.observed) if unchanged else None,
                ),
            )
            return self._public(db.execute("SELECT * FROM commands WHERE id=?", (op,)).fetchone())

    def operation(self, op):
        self._check()
        check_id(op)
        with self.db(False) as db:
            row = db.execute("SELECT * FROM commands WHERE id=?", (op,)).fetchone()
            require(row, "world_operation_missing")
            result = self._public(row)
            if row["deadline"] <= self.now() and row["status"] in ("waiting", "issued"):
                result.update(
                    state="unknown" if row["status"] == "issued" else "expired", reason="deadline"
                )
            return result

    def permit(self, **data):
        self._match(data)
        require(
            self.active
            and self.state() == "running"
            and self.epoch == data["epoch"]
            and data.get("generation") == self.generation,
            "world_not_ready",
        )
        op = data["op"]
        check_id(op)
        with self.db() as db:
            now = self.now()
            row = db.execute(
                """SELECT * FROM commands WHERE id=? AND status='waiting' AND epoch=?
                            AND generation=? AND deadline>? AND attempts=0""",
                (op, self.epoch, self.generation, now),
            ).fetchone()
            require(row, "world_not_pending")
            if self.step_valid and not self.step_valid(db,op):
                db.execute("UPDATE commands SET status='refused',finished=?,reason='superseded' WHERE id=?",(now,op))
                return {"cancelled":True,"op":op}
            key = secrets.token_hex(24)
            db.execute(
                "UPDATE commands SET status='issued',issued_key=?,issued=?,attempts=1 WHERE id=?",
                (fingerprint(key), now, op),
            )
            return {
                "op": op,
                "receipt": key,
                "kind": row["kind"],
                "epoch": row["epoch"],
                "generation": row["generation"],
                "deadline": min(row["deadline"], now + 650),
                "expected": json.loads(row["prior"])[ACTIONS[row["kind"]][0]],
            }

    def result(self, **data):
        self._match(data)
        check_id(data["op"])
        proof = fingerprint(data)
        with self.db() as db:
            row = db.execute("SELECT * FROM commands WHERE id=?", (data["op"],)).fetchone()
            require(
                row
                and row["epoch"] == data["epoch"]
                and row["generation"] == data["generation"]
                and row["issued_key"] == fingerprint(data.get("receipt")),
                "world_receipt_mismatch",
            )
            if row["proof"]:
                require(proof == row["proof"], "world_receipt_conflict")
                return {"state": row["status"], "repeat": True}
            require(row["status"] in ("issued", "unknown"), "world_receipt_mismatch")
            if data.get("reason"):
                reason = data["reason"]
                require(
                    reason
                    in (
                        "stale",
                        "mismatch",
                        "unsafe",
                        "moved",
                        "cancelled",
                        "clock",
                        "changed",
                        "unloaded",
                        "area_mismatch",
                        "busy",
                        "exception",
                        "unverified",
                    ),
                    "invalid_world_receipt",
                )
                after = None
                status = "unknown" if reason in ("exception", "unverified") else "refused"
            else:
                reason = None
                after = clean_view(data["after"])
                before = clean_view(data["before"])
                require(
                    after["dimension"] == before["dimension"] == self.pair["dimension"]
                    and after["alive"]
                    and after["owner_present"]
                    and not after["paused"]
                    and after["game_time"] >= before["game_time"] >= json.loads(row["prior"])["game_time"]
                    and after["server_tick"] > before["server_tick"]
                    and matches(row["kind"], after),
                    "world_state_unverified",
                )
                if before["area"].get("configured"):
                    require(after["area"] == before["area"], "world_area_changed")
                status = "unchanged" if matches(row["kind"], before) else "verified"
            db.execute(
                """UPDATE commands SET status=?,observed=?,finished=?,reason=?,proof=? WHERE id=?""",
                (status, encoded(after) if after else None, self.now(), reason, proof, data["op"]),
            )
            return {"state": status, "repeat": False}

    def game(self, method, args):
        handlers = {"pulse": self.pulse, "permit": self.permit, "result": self.result}
        require(method in handlers and type(args) is dict, "local_operation_denied")
        return handlers[method](**args)

    def operator(self, entry, method, args):
        require(type(args) is dict)
        if method == "world":
            return self.status()
        if method=="task" and self.hunts:
            self._check()
            return {"task":self.commission(args.get("id"))}
        if method=="task_control" and self.hunts:
            require(args.get("action") in ("pause","resume","cancel") and args.get("id"),"invalid_hunt_command")
            book=self.orders if self.orders and self.orders.belongs(args["id"]) else self.hunts
            return book.order(args["op"],{"intent":args["action"]},expected=args["id"])
        if method == "act":
            return self.request(entry, **args)
        if method == "operation":
            return self.operation(**args)
        if method == "control" and entry == "desktop":
            return self.control(**args)
        raise RuntimeErrorBase("local_operation_denied")
