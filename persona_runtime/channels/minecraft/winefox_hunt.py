"""Single bounded, resumable cow/sheep commission for the paired integrated world."""

import json

from persona_runtime.persistence.archive import encoded, fingerprint
from persona_runtime.channels.local.local_relay import require
from persona_runtime.channels.minecraft.world_link import check_id

ANIMALS = ("cow", "sheep", "either")
OPEN = ("running", "waiting", "paused")
CHANGES = ("pause", "resume", "cancel", "modify")
PHASES = (
    "searching",
    "approaching",
    "attacking",
    "resting",
    "no_target",
    "out_of_reach",
    "no_weapon",
    "sitting",
    "sleeping",
    "in_menu",
    "occupied",
    "stuck",
    "unsafe",
    "waiting",
    "no_path",
)


class Hunts:
    def __init__(self, world):
        self.world = world
        with world.db() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS hunts(
              id TEXT PRIMARY KEY, animal TEXT NOT NULL CHECK(animal IN ('cow','sheep','either')),
              goal INTEGER NOT NULL CHECK(goal BETWEEN 1 AND 16),done INTEGER NOT NULL DEFAULT 0,
              revision INTEGER NOT NULL,status TEXT NOT NULL,phase TEXT NOT NULL,
              epoch TEXT,generation INTEGER,created INTEGER,changed INTEGER,tick INTEGER,source TEXT UNIQUE,
              CHECK(done>=0))""")
            db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS only_one_hunt ON hunts((1))
                      WHERE status IN ('running','waiting','paused')""")
            db.execute("""CREATE TABLE IF NOT EXISTS hunt_orders(
              id TEXT PRIMARY KEY,task TEXT,command TEXT,params TEXT,at INTEGER,result TEXT)""")
            db.execute("""CREATE TABLE IF NOT EXISTS hunt_steps(
              task TEXT,revision INTEGER,epoch TEXT,generation INTEGER,at INTEGER,tick INTEGER,
              PRIMARY KEY(task,revision))""")
            db.execute("""CREATE TABLE IF NOT EXISTS hunt_events(
              victim TEXT PRIMARY KEY, task TEXT NOT NULL,revision INTEGER,kind TEXT,tick INTEGER,
              received INTEGER,proof TEXT,damage_count INTEGER,travel REAL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS hunt_log(
              task TEXT,revision INTEGER,status TEXT,phase TEXT,done INTEGER,goal INTEGER,tick INTEGER,at INTEGER)""")
            self.stop(db, "service_restart")
        world.hunts = self

    def _get(self, db, task=None):
        if task is not None:
            return db.execute("SELECT * FROM hunts WHERE id=?", (task,)).fetchone()
        return db.execute("SELECT * FROM hunts ORDER BY rowid DESC LIMIT 1").fetchone()

    def _view(self, row):
        if not row:
            return None
        return {
            k: row[k]
            for k in ("id", "animal", "goal", "done", "revision", "status", "phase", "tick", "changed")
        } | {"active": row["status"] in OPEN, "remaining": max(0, row["goal"] - row["done"])}

    def public(self, task=None):
        with self.world.db(False) as db:
            result = self._view(self._get(db, task))
        if result and result["status"] in ("running", "waiting") and self.world.state() != "running":
            result.update(status="paused", phase=self.world.state())
        return result

    def _log(self, db, row):
        db.execute(
            "INSERT INTO hunt_log VALUES(?,?,?,?,?,?,?,?)",
            (
                row["id"],
                row["revision"],
                row["status"],
                row["phase"],
                row["done"],
                row["goal"],
                row["tick"],
                self.world.now(),
            ),
        )

    def _change(self, db, row, status, phase, *, goal=None, done=None, revise=False, tick=None):
        w = self.world
        total = goal if goal is not None else row["goal"]
        current = done if done is not None else row["done"]
        if status in OPEN and current >= total:
            status, phase = "completed", "goal"
        generation = w.generation if revise else row["generation"]
        epoch = w.epoch if revise else row["epoch"]
        revision = row["revision"] + int(revise)
        tick = row["tick"] if tick is None else tick
        db.execute(
            """UPDATE hunts SET status=?,phase=?,goal=?,done=?,revision=?,epoch=?,generation=?,changed=?,tick=? WHERE id=?""",
            (status, phase, total, current, revision, epoch, generation, w.now(), tick, row["id"]),
        )
        row = self._get(db, row["id"])
        self._log(db, row)
        if revise and status == "running":
            self._step(db, row)
        return row

    def _step(self, db, row):
        db.execute(
            "INSERT INTO hunt_steps VALUES(?,?,?,?,?,?)",
            (row["id"], row["revision"], row["epoch"], row["generation"], self.world.now(), row["tick"]),
        )

    def stop(self, db, reason):
        task = self._get(db)
        if task and task["status"] in ("running", "waiting"):
            self._change(db, task, "paused", reason, revise=True, tick=self.world.high)

    def before_motion(self, plan):
        if set(plan["steps"]) & {"sit", "home", "follow"}:
            with self.world.db() as db:
                self.stop(db, "motion")

    def order(self, op, plan, tid=None, expected=None):
        check_id(op)
        w = self.world
        intent = plan["intent"]
        count = plan.get("count")
        animal = plan.get("target")
        require(intent in ("delegate", *CHANGES), "unknown_hunt_order")
        w._check()
        signature = fingerprint([intent, count, animal, tid, expected])
        with w.db() as db:
            old = db.execute("SELECT * FROM hunt_orders WHERE id=?", (op,)).fetchone()
            if old:
                require(old["params"] == signature, "hunt_order_conflict")
                return json.loads(old["result"])
            row = self._get(db)
            if expected is not None:
                require(row and row["id"] == expected, "hunt_task_changed")

            def finish(state, reason=None):
                result = {"state": state, "task": self._view(row), "reason": reason}
                db.execute(
                    "INSERT INTO hunt_orders VALUES(?,?,?,?,?,?)",
                    (op, row["id"] if row else None, intent, signature, w.now(), encoded(result)),
                )
                return result

            if intent in ("delegate", "modify") and (type(count) is not int or not 1 <= count <= 16):
                return finish("incomplete", "count")
            if intent not in ("cancel", "pause") and (not w.active or w.state() != "running"):
                return finish("blocked", "world_not_ready")
            tick = w.high
            if intent == "delegate":
                if animal not in ANIMALS:
                    return finish("incomplete", "animal")
                if row and row["status"] in OPEN and row["animal"] != animal:
                    row = self._change(db, row, "cancelled", "replaced", revise=True, tick=tick)
                if not row or row["status"] not in OPEN:
                    job = "h" + fingerprint([w.binding, op])[:22]
                    db.execute(
                        """INSERT INTO hunts(id,animal,goal,revision,status,phase,epoch,generation,
                        created,changed,tick,source) VALUES(?,?,?,1,'running','searching',?,?,?,?,?,?)""",
                        (job, animal, count, w.epoch, w.generation, w.now(), w.now(), tick, tid),
                    )
                    row = self._get(db, job)
                    self._step(db, row)
                    self._log(db, row)
                    return finish("accepted")
                if row["status"] == "paused":
                    if count < row["done"]:
                        return finish("blocked", "already_beyond_goal")
                    row = self._change(db, row, "running", "searching", goal=count, revise=True, tick=tick)
                    return finish(row["status"])
                if count == row["goal"]:
                    return finish("unchanged")
                intent = "modify"
            if not row or row["status"] not in OPEN:
                return finish("unchanged", "no_active_task")
            if intent == "cancel":
                row = self._change(db, row, "cancelled", "owner", revise=True, tick=tick)
            elif intent == "pause":
                if row["status"] == "paused":
                    return finish("unchanged")
                row = self._change(db, row, "paused", "owner", revise=True, tick=tick)
            elif intent == "resume":
                if row["status"] != "paused":
                    return finish("unchanged")
                row = self._change(db, row, "running", "searching", revise=True, tick=tick)
            elif intent == "modify":
                if count < row["done"]:
                    return finish("blocked", "already_beyond_goal")
                if count == row["goal"]:
                    return finish("unchanged")
                status = "paused" if row["status"] == "paused" else "running"
                row = self._change(
                    db,
                    row,
                    status,
                    "owner" if status == "paused" else "searching",
                    goal=count,
                    revise=True,
                    tick=tick,
                )
            return finish(row["status"])

    def record(self, db, event):
        w = self.world
        if not isinstance(event, dict):
            return None
        key = event.get("victim")
        task = event.get("task")
        rev = event.get("revision")
        tick = event.get("tick")
        kind = event.get("kind")
        if not (
            type(key) is str
            and len(key) == 36
            and type(task) is str
            and type(rev) is int
            and type(tick) is int
            and kind in ANIMALS[:2]
            and event.get("binding") == w.binding
            and event.get("maid") == w.pair["maid"]
            and event.get("death") is True
        ):
            return None
        row = self._get(db, task)
        if not row or row["animal"] not in (kind, "either"):
            return None
        step = db.execute("SELECT * FROM hunt_steps WHERE task=? AND revision=?", (task, rev)).fetchone()
        if not step or (step["epoch"], step["generation"]) != (event.get("epoch"), event.get("generation")):
            return None
        if not step["tick"] <= tick <= w.high:
            return None
        duplicate = db.execute("SELECT proof FROM hunt_events WHERE victim=?", (key,)).fetchone()
        proof = fingerprint(event)
        if duplicate:
            return key if duplicate[0] == proof else None
        strikes = event.get("strikes")
        travel = event.get("travel")
        if (
            type(strikes) is not int
            or not 0 < strikes <= 10000
            or type(travel) not in (float, int)
            or not 0 <= travel < 100000
        ):
            return None
        # A lost receipt may be replayed after the owner paused or shortened the job.
        # The next revision records the last world tick covered by this one.
        end = db.execute(
            "SELECT tick FROM hunt_log WHERE task=? AND revision>? ORDER BY rowid LIMIT 1", (task, rev)
        ).fetchone()
        if (end and tick > end["tick"]) or row["done"] >= row["goal"]:
            return ("retired", key)
        db.execute(
            "INSERT INTO hunt_events VALUES(?,?,?,?,?,?,?,?,?)",
            (key, task, rev, kind, tick, w.now(), proof, strikes, travel),
        )
        updated = row["done"] + 1
        status = row["status"]
        phase = "resting" if status in ("running", "waiting") else row["phase"]
        if status == "waiting":
            status = "running"
        self._change(db, row, status, phase, done=updated, tick=max(tick, row["tick"]))
        return key

    def pulse(self, db, data, out):
        w = self.world
        if w.state() == "running" and data.get("kill"):
            key = self.record(db, data["kill"])
            if isinstance(key, tuple):
                out[key[0]] = key[1]
            elif key:
                out["counted"] = key
        row = self._get(db)
        if not row:
            return
        if row["status"] in ("running", "waiting"):
            if (
                not w.active
                or row["epoch"] != w.epoch
                or row["generation"] != w.generation
                or w.state() not in ("running", "paused", "stalled", "loading", "unloaded")
            ):
                self.stop(db, w.state() if w.state() != "running" else "new_connection")
                row = self._get(db)
            elif w.state() == "running":
                report = data.get("hunt_status")
                if (
                    type(report) is dict
                    and report.get("id") == row["id"]
                    and report.get("revision") == row["revision"]
                    and report.get("phase") in PHASES
                    and report["phase"] != row["phase"]
                ):
                    phase = report["phase"]
                    status = (
                        "running"
                        if phase in ("searching", "approaching", "attacking", "resting")
                        else "waiting"
                    )
                    row = self._change(db, row, status, phase, tick=w.high)
                out["hunt"] = {
                    "id": row["id"],
                    "revision": row["revision"],
                    "animal": row["animal"],
                    "goal": row["goal"],
                    "done": row["done"],
                    "generation": w.generation,
                }
        if w.state() == "running" and w.private_screen:
            out["progress"] = self._view(row)
