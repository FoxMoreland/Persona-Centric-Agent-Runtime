"""Persist one execution lane per paired world, independently of language-model turns."""

from __future__ import annotations

import json
from persona_runtime.persistence.archive import encoded, fingerprint
from persona_runtime.channels.local.local_relay import require
from persona_runtime.channels.minecraft.maid_catalog import COMBAT, HUNT, MAX_COUNT, VERSION, WORK, observation
from persona_runtime.channels.minecraft.world_link import check_id

LIVE = ("running", "waiting")
OPEN = (*LIVE, "paused", "suspended")
HELP = frozenset(
    {
        "missing",
        "no_path",
        "full",
        "unavailable",
        "disabled",
        "approval",
        "restricted",
        "absent",
        "tool",
        "ammo",
        "bottle",
        "bucket",
        "torch",
        "rod",
        "shears",
        "food",
        "extinguisher",
        "blade",
        "locked",
        "unavailable_target",
        "breakage",
        "seat",
        "water",
        "no_board",
        "too_far",
        "no_target",
        "no_hive",
        "no_animal",
        "no_block",
        "unknown",
        "no_permission",
        "unsupported",
    }
)
PHASES = HELP | frozenset(
    {
        "starting",
        "working",
        "waiting",
        "finished",
        "paused",
        "manual",
        "interrupted",
        "cancelled",
        "lost",
        "light",
        "schedule",
        "battle",
        "safe",
        "not_mine",
        "cold",
        "gear",
        "fishing",
        "playing",
        "sitting",
        "sleeping",
        "in_menu",
        "idle",
        "seated",
        "line",
        "no_crop",
        "no_fire",
        "pending",
        "missed",
        "no_weapon",
        "board_left",
        "board_reset",
        "board_sleep",
        "draw",
        "attacking",
        "searching",
        "approaching",
        "resting",
        "occupied",
        "stuck",
        "out_of_reach",
        "unsafe",
    }
)
ONE = frozenset({"equip", "rest", "board_games"})
ORDER_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS maid_jobs(
         id TEXT PRIMARY KEY, parent TEXT, mode TEXT NOT NULL, spec TEXT NOT NULL,
         status TEXT NOT NULL, phase TEXT NOT NULL, goal INTEGER, done INTEGER NOT NULL,
         revision INTEGER NOT NULL, created INTEGER NOT NULL, changed INTEGER NOT NULL,
         tick INTEGER NOT NULL, since INTEGER NOT NULL, CHECK(goal IS NULL OR goal>0), CHECK(done>=0))""",
    """CREATE UNIQUE INDEX IF NOT EXISTS maid_single_executor ON maid_jobs((1))
       WHERE status IN ('running','waiting')""",
    """CREATE TABLE IF NOT EXISTS maid_intents(
         op TEXT PRIMARY KEY, signature TEXT NOT NULL, result TEXT NOT NULL, created INTEGER NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS maid_results(
         event TEXT PRIMARY KEY, job TEXT NOT NULL, revision INTEGER NOT NULL, tick INTEGER NOT NULL,
         amount INTEGER NOT NULL, kind TEXT NOT NULL, recorded INTEGER NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS maid_history(
         job TEXT, revision INTEGER, tick INTEGER, changed INTEGER, status TEXT, phase TEXT, done INTEGER, goal INTEGER)""",
    """CREATE TABLE IF NOT EXISTS maid_contact(
         event TEXT PRIMARY KEY, job TEXT NOT NULL, revision INTEGER NOT NULL, kind TEXT NOT NULL,
         phase TEXT NOT NULL, state TEXT NOT NULL, created INTEGER NOT NULL, updated INTEGER NOT NULL,
         turn TEXT, evidence TEXT NOT NULL)""",
)


class Commissions:
    def __init__(self, world):
        self.world = world
        self.field = {}
        self.alert = None
        self.alert_due = False
        self.available = False
        self.epoch = None
        with world.db() as db:
            for statement in ORDER_SCHEMA:
                db.execute(statement)
            db.execute("UPDATE maid_contact SET state='uncertain' WHERE state='sending'")
            self.alert_due = bool(db.execute("SELECT 1 FROM maid_contact WHERE state='pending'").fetchone())
        world.orders = self

    def _get(self, db, job=None):
        if job is not None:
            return db.execute("SELECT * FROM maid_jobs WHERE id=?", (job,)).fetchone()
        return db.execute("""SELECT * FROM maid_jobs ORDER BY
            CASE status WHEN 'running' THEN 0 WHEN 'waiting' THEN 0 WHEN 'paused' THEN 1
            WHEN 'suspended' THEN 2 ELSE 3 END, changed DESC,rowid DESC LIMIT 1""").fetchone()

    def _view(self, db, row):
        if row is None:
            return None
        job = json.loads(row["spec"])
        job.update(
            {
                key: row[key]
                for key in ("id", "mode", "status", "phase", "done", "goal", "revision", "changed", "tick")
            }
        )
        job.update(
            active=row["status"] in OPEN,
            remaining=None if not row["goal"] else max(0, row["goal"] - row["done"]),
        )
        if row["parent"]:
            parent = self._get(db, row["parent"])
            if parent and parent["status"] in OPEN:
                job["previous"] = {k: parent[k] for k in ("mode", "done", "goal", "status")} | {
                    "remaining": max(0, parent["goal"] - parent["done"]) if parent["goal"] else None,
                    "result": json.loads(parent["spec"]).get("result", "any"),
                }
        from persona_runtime.channels.minecraft.maid_display import label

        job["label"] = label(job)
        if job["mode"] == "board_games" and job["done"]:
            won = db.execute(
                """SELECT kind FROM maid_results WHERE job=? AND
                kind IN ('gomoku_player','gomoku_maid','board_player','board_maid') ORDER BY rowid DESC LIMIT 1""",
                (job["id"],),
            ).fetchone()
            if won:
                job["winner"] = won[0].split("_")[-1]
                job["label"] = label(job)
        return job

    def public(self, job=None):
        with self.world.db(False) as db:
            row = self._get(db, job)
            current = self._view(db, row)
        if current and current["status"] in LIVE:
            if self.world.state() != "running":
                current.update(status="paused", phase=self.world.state())
            elif not self.available:
                current.update(status="paused", phase="unsupported")
        if current:
            from persona_runtime.channels.minecraft.maid_display import label

            current["label"] = label(current)
        return current

    def belongs(self, job):
        return isinstance(job, str) and job.startswith("m") and self.public(job) is not None

    def _log(self, db, row):
        db.execute(
            "INSERT INTO maid_history VALUES(?,?,?,?,?,?,?,?)",
            tuple(row[k] for k in ("id", "revision", "tick", "changed", "status", "phase", "done", "goal")),
        )

    def _notify(self, db, row, kind):
        if row["mode"] in ("rest", "equip") and kind == "finished":
            return
        last = db.execute(
            "SELECT rowid,* FROM maid_contact WHERE job=? ORDER BY rowid DESC LIMIT 1", (row["id"],)
        ).fetchone()
        if (
            last
            and last["kind"] == kind
            and (
                kind == "finished"
                or (
                    last["phase"] == row["phase"]
                    and last["revision"] == row["revision"]
                    and not db.execute(
                        """SELECT 1 FROM maid_history WHERE job=? AND changed>?
                 AND (status='running' OR done>?)""",
                        (row["id"], last["created"], json.loads(last["evidence"])["done"]),
                    ).fetchone()
                )
            )
        ):
            return
        now = self.world.now()
        self.alert_due = True
        key = (
            "e"
            + fingerprint([row["id"], row["revision"], kind, row["phase"], row["since"], row["done"]])[:30]
        )
        db.execute(
            """INSERT OR IGNORE INTO maid_contact VALUES(?,?,?,?,?,'pending',?,?,NULL,?)""",
            (key, row["id"], row["revision"], kind, row["phase"], now, now, encoded(self._view(db, row))),
        )

    def handled(self, task, at):
        """A direct question about these same facts was answered in this dialogue turn."""
        if not task or task.get("status") not in ("completed", "waiting"):
            return
        with self.world.db() as db:
            row = self._get(db)
            if (
                row
                and row["mode"] == task.get("mode")
                and row["done"] == task["done"]
                and row["status"] == task["status"]
            ):
                db.execute(
                    """UPDATE maid_contact SET state='in_reply',updated=? WHERE job=?
                               AND revision=? AND phase=? AND created<=? AND state='pending'""",
                    (self.world.now(), row["id"], row["revision"], row["phase"], at),
                )

    def _change(self, db, row, status, phase, *, done=None, goal=None, revise=False, spec=None):
        n = row["done"] if done is None else done
        g = row["goal"] if goal is None else goal
        old = row["status"], row["phase"]
        if not revise and (status, phase) == old and n == row["done"] and g == row["goal"] and spec is None:
            return row
        now = self.world.now()
        newphase = revise or old != (status, phase)
        db.execute(
            """UPDATE maid_jobs SET status=?,phase=?,done=?,goal=?,revision=revision+?,
                 changed=?,tick=?,since=?,spec=? WHERE id=?""",
            (
                status,
                phase,
                n,
                g,
                int(revise),
                now,
                self.world.high,
                now if newphase else row["since"],
                encoded(spec) if spec is not None else row["spec"],
                row["id"],
            ),
        )
        row = self._get(db, row["id"])
        self._log(db, row)
        if newphase:
            db.execute(
                """UPDATE maid_contact SET state='resolved',updated=? WHERE job=?
                     AND state='pending' AND kind!='finished'""",
                (now, row["id"]),
            )
        if status == "completed":
            self._notify(db, row, "finished")
        if status in ("completed", "cancelled") and row["parent"]:
            parent = self._get(db, row["parent"])
            if parent and parent["status"] == "suspended":
                self._change(db, parent, "running", "starting", revise=True)
        return row

    def _cancel_all(self, db, phase="cancelled"):
        for r in db.execute("""SELECT * FROM maid_jobs WHERE status IN
              ('running','waiting','paused','suspended') ORDER BY rowid ASC""").fetchall():
            self._change(db, r, "cancelled", phase, revise=True)

    def stop(self, db, reason):
        if reason in ("link_timeout", "closing", "shutdown", "service_restart", "service_stop"):
            return
        row = self._get(db)
        if row and row["status"] in LIVE:
            self._change(db, row, "paused", "manual" if reason == "manual" else "paused", revise=True)

    def before_motion(self, plan):
        if set(plan.get("steps", ())) & {"sit", "home", "follow"}:
            with self.world.db() as db:
                self.stop(db, "motion")

    def order(self, op, plan, tid=None, expected=None):
        check_id(op)
        w = self.world
        w._check()
        intent = plan["intent"]
        signature = fingerprint([plan, tid, expected])
        with w.db() as db:
            prior = db.execute("SELECT * FROM maid_intents WHERE op=?", (op,)).fetchone()
            if prior:
                require(prior["signature"] == signature, "maid_order_conflict")
                return json.loads(prior["result"])
            row = self._get(db)
            if expected is not None:
                require(row and row["id"] == expected, "maid_task_changed")

            def answer(state, reason=None):
                result = {"state": state, "task": self._view(db, row), "reason": reason}
                db.execute(
                    "INSERT INTO maid_intents VALUES(?,?,?,?)", (op, signature, encoded(result), w.now())
                )
                return result

            if intent not in ("pause", "cancel"):
                if not self.available or w.state() != "running" or not w.active:
                    return answer("blocked", "world_not_ready")
            new = plan.get("spec", {})
            n = new.get("count", plan.get("count"))
            if n is not None and (type(n) is not int or not 1 <= n <= MAX_COUNT):
                return answer("incomplete", "count")
            active = row and row["status"] in OPEN
            if intent == "work":
                mode = new["mode"]
                require(mode in WORK, "unknown_work")
                span = new.get("span", "normal")
                if mode == "rest":
                    self._cancel_all(db)
                    active = False
                if mode in HUNT and (n is None or n > 16):
                    return answer("incomplete", "count")
                if span == "add" and active and row["mode"] == mode:
                    intent = "modify"
                elif (
                    active
                    and row["mode"] == mode
                    and span == "normal"
                    and row["status"] == "paused"
                    and n is None
                    and all(
                        new.get(k) in (None, "auto", "any", json.loads(row["spec"]).get(k))
                        for k in ("gear", "result", "target")
                    )
                ):
                    intent = "resume"
                else:
                    parent = None
                    taking_seat = (
                        active
                        and mode == row["mode"] == "board_games"
                        and (
                            json.loads(row["spec"]).get("result") == "seat"
                            or (row["phase"] == "seated" and row["done"] == 0)
                        )
                    )
                    if taking_seat:
                        # The waiting and the game use the same seat. Keep any work from before the invitation.
                        if span != "instead":
                            parent = row["parent"]
                            db.execute("UPDATE maid_jobs SET parent=NULL WHERE id=?", (row["id"],))
                            self._change(
                                db, self._get(db, row["id"]), "cancelled", "cancelled", revise=True
                            )
                        else:
                            self._cancel_all(db)
                    elif active and (span == "brief" or (span == "once" and row["mode"] != mode)):
                        if row["status"] in LIVE:
                            self._change(db, row, "suspended", "interrupted", revise=True)
                        parent = row["id"]
                    else:
                        self._cancel_all(db)
                    if w.hunts:
                        previous = w.hunts._get(db)
                        if previous and previous["status"] in LIVE:
                            w.hunts.stop(db, "motion")
                    goal = n
                    if mode == "board_games" and new.get("result") == "seat":
                        # A request to wait at the board keeps the seat until dismissal or bedtime.
                        goal = None
                    elif mode in ONE or new.get("result") in ("sa", "arts", "round"):
                        goal = n or 1
                    elif mode == "feed" and span != "ongoing":
                        goal = n or 1
                    elif span in ("once", "brief") or (
                        mode in COMBAT
                        and new.get("target", "auto") not in ("auto", "hostile")
                        and span != "ongoing"
                    ):
                        goal = n or 1
                    job = "m" + fingerprint([w.binding, op])[:24]
                    params = {k: v for k, v in new.items() if k not in ("mode", "count")}
                    now = w.now()
                    db.execute(
                        """INSERT INTO maid_jobs VALUES(?,?,?,?,'running','starting',?,0,1,?,?,?,?)""",
                        (job, parent, mode, encoded(params), goal, now, now, w.high, now),
                    )
                    row = self._get(db, job)
                    self._log(db, row)
                    return answer("running")
            if not active:
                return answer("unchanged", "no_active_task")
            if intent == "pause":
                if row["status"] == "paused":
                    return answer("unchanged")
                row = self._change(db, row, "paused", "paused", revise=True)
            elif intent == "cancel":
                row = self._change(db, row, "cancelled", "cancelled", revise=True)
            elif intent in ("resume", "approve", "decline"):
                if intent in ("approve", "decline"):
                    if row["phase"] != "approval":
                        return answer("unchanged", "no_proposal")
                    if intent == "decline":
                        row = self._change(db, row, "paused", "paused", revise=True)
                        return answer("paused")
                    spec = json.loads(row["spec"]) | {"permission": True}
                else:
                    if row["status"] not in ("paused", "waiting"):
                        return answer("unchanged")
                    spec = None
                row = self._change(db, row, "running", "starting", revise=True, spec=spec)
            elif intent == "modify":
                if n is None:
                    return answer("incomplete", "count")
                if new.get("span") == "add":
                    n += row["goal"] or row["done"]
                if n > (16 if row["mode"] in HUNT else MAX_COUNT):
                    return answer("incomplete", "count")
                status = "paused" if row["status"] == "paused" else "running"
                if n <= row["done"]:
                    status = "completed"
                phase = (
                    "finished"
                    if status == "completed"
                    else row["phase"]
                    if status == "paused"
                    else "starting"
                )
                row = self._change(db, row, status, phase, goal=n, revise=True)
            else:
                return answer("blocked", "unknown_work_command")
            return answer(row["status"])

    def _result(self, db, proof):
        """Account for one completed action, including a receipt delayed by a world save."""
        if not isinstance(proof, dict):
            return None
        w = self.world
        key, job, revision = (proof.get(k) for k in ("event", "job", "revision"))
        tick, n = proof.get("tick"), proof.get("amount")
        if not (
            isinstance(key, str)
            and 1 <= len(key) <= 100
            and isinstance(job, str)
            and len(job) <= 64
            and type(revision) is int
            and 1 <= revision < 2**31
            and type(tick) is int
            and 0 <= tick <= w.high
            and type(n) is int
            and 0 <= n <= 65536
            and proof.get("binding") == w.binding
        ):
            return None
        row = self._get(db, job)
        if not row or revision > row["revision"]:
            return None
        if db.execute("SELECT 1 FROM maid_results WHERE event=?", (key,)).fetchone():
            return key
        phase = proof.get("kind")
        if not isinstance(phase, str) or len(phase) > 60 or proof.get("mode") != row["mode"]:
            return None
        if not db.execute(
            "SELECT 1 FROM maid_history WHERE job=? AND revision=? AND tick<=? LIMIT 1",
            (job, revision, tick),
        ).fetchone():
            return None
        db.execute(
            "INSERT INTO maid_results VALUES(?,?,?,?,?,?,?)", (key, job, revision, tick, n, phase, w.now())
        )
        done = row["done"] + n
        status, state = row["status"], row["phase"]
        if status in LIVE and (row["goal"] is not None and done >= row["goal"]):
            status, state = "completed", "finished"
        elif status in LIVE and revision == row["revision"] and proof.get("terminal") is True:
            status, state = "completed", "finished"
        elif status in LIVE and n > 0 and revision == row["revision"]:
            status, state = "running", "working"
        if status in ("suspended", "paused") and row["goal"] and done >= row["goal"]:
            # Record the late outcome without reactivating a paused or superseded request.
            if status == "suspended":
                db.execute("UPDATE maid_jobs SET parent=? WHERE parent=?", (row["parent"], job))
            db.execute("UPDATE maid_jobs SET parent=NULL WHERE id=?", (job,))
            row = self._get(db, job)
            status, state = "completed", "finished"
        spec = self._board(db, row, proof)
        self._change(db, row, status, state, done=done, spec=spec)
        return key

    @staticmethod
    def _board(db, row, report):
        if row["mode"] == "attack" and isinstance(report.get("actual"), str):
            spec = json.loads(row["spec"])
            actual = report["actual"][:90]
            return spec | {"actual": actual} if actual and spec.get("actual") != actual else None
        if row["mode"] != "board_games":
            return None
        moves = report.get("moves")
        if type(moves) is not int or not 0 <= moves <= 225:
            return None
        spec = json.loads(row["spec"])
        if spec.get("moves") == moves:
            return None
        spec["moves"] = moves
        return spec

    def _read_phase(self, db, report):
        if type(report) is not dict or not isinstance(report.get("id"), str):
            return
        row = self._get(db, report["id"])
        if not row or row["status"] not in LIVE or row["revision"] != report.get("revision"):
            return
        phase = report.get("phase")
        if not isinstance(phase, str) or phase not in PHASES:
            return
        spec = self._board(db, row, report)
        if phase in ("manual", "board_sleep", "board_left", "board_reset", "draw"):
            paused = self._change(db, row, "paused", phase, revise=True, spec=spec)
            if phase == "board_sleep":
                self._notify(db, paused, "help")
            return
        if phase in ("finished", "cancelled", "pending", "paused", "interrupted"):
            return
        if phase == "lost" or phase == "not_mine":
            if row["parent"] and json.loads(row["spec"])["span"] == "brief":
                self._change(db, row, "cancelled", phase, revise=True)
            else:
                self._change(db, row, "paused", phase, revise=True)
            return
        if phase == "no_weapon":
            phase = "tool"
        status = (
            "waiting"
            if (
                phase in HELP
                or phase
                in (
                    "schedule",
                    "cold",
                    "light",
                    "no_crop",
                    "no_fire",
                    "sitting",
                    "sleeping",
                    "in_menu",
                    "waiting",
                    "occupied",
                    "stuck",
                )
            )
            else "running"
        )
        row = self._change(db, row, status, phase, spec=spec)
        if phase in HELP:
            dwell = (
                15000
                if phase in ("no_target", "no_path", "no_block", "no_animal", "no_hive", "water", "seat")
                else 1800
            )
            if self.world.now() - row["since"] >= dwell:
                self._notify(db, row, "help")

    def pulse(self, db, data, out):
        w = self.world
        online = w.state() == "running"
        if w.epoch != self.epoch:
            self.epoch = w.epoch
            self.available = False
            self.field = {}
        payload = data.get("orders")
        if online:
            self.field = observation(payload)
            self.available = bool(self.field)
        if not (online and self.available):
            return
        out["work_version"] = VERSION
        if self.alert and w.active:
            out["work_alert"] = self.alert
        result = self._result(db, payload.get("proof"))
        if result:
            out["work_received"] = result
        kill = data.get("kill")
        if (
            type(kill) is dict
            and str(kill.get("task", "")).startswith("m")
            and kill.get("binding") == w.binding
            and kill.get("maid") == w.pair["maid"]
            and kill.get("death") is True
            and kill.get("kind") in ("cow", "sheep")
        ):
            row = self._get(db, kill["task"])
            if row and row["mode"] in (kill["kind"], "either"):
                key = self._result(
                    db,
                    dict(
                        event=kill.get("victim"),
                        job=row["id"],
                        mode=row["mode"],
                        binding=w.binding,
                        tick=kill.get("tick"),
                        revision=kill.get("revision"),
                        amount=1,
                        kind=kill["kind"],
                    ),
                )
                if key:
                    out["counted"] = key
        if w.active:
            self._read_phase(db, data.get("hunt_status"))
            self._read_phase(db, payload.get("report"))
        row = self._get(db)
        if not row:
            return
        if row["status"] in LIVE and w.active:
            job = json.loads(row["spec"])
            job.update(
                id=row["id"],
                mode=row["mode"],
                goal=row["goal"] or 0,
                done=row["done"],
                generation=w.generation,
                revision=row["revision"],
            )
            out["work"] = job
            if row["mode"] in HUNT:
                out["hunt"] = job | {"animal": row["mode"]}
            else:
                out.pop("hunt", None)
        if w.private_screen and ("hunt" not in out or "work" in out):
            out["work_progress"] = self._view(db, row)
            out.pop("progress", None)
