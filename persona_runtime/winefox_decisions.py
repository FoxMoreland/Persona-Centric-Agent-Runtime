"""One decision and one durable plan per PCAR owner turn. Only the local game link can execute."""

import asyncio
import json
import sqlite3

from .archive import encoded, fingerprint
from .local_relay import authority, label, require
from .models import RuntimeErrorBase
from .owner_timeline import read_pair
from .winefox_models import CAPABILITIES, Transport


def frame_message(db, item):
    origin = item["message_origin"]
    eid = item["id"]
    role = item["role"]
    record = db.execute(
        "SELECT id,digest,role,origin_json,turn_id FROM temp.chat_history_events WHERE id=?", (eid,)
    ).fetchone()
    require(
        record
        and record["digest"] == fingerprint(item["text"])
        and json.loads(record["origin_json"]) == origin,
        "winefox_source_changed",
    )
    if mapped:=db.execute("""SELECT speaker,channel,source_time,time_source FROM chatlog.conversation_events
            WHERE event_id=?""",(eid,)).fetchone():
        return {"role":role,"text":item["text"],"entry":mapped["channel"],"sender":mapped["speaker"],
                "timestamp":mapped["source_time"],"time_source":mapped["time_source"]}
    if role == "user":
        channel = db.execute("SELECT entry FROM local_inputs WHERE event_id=?", (eid,)).fetchone()[0]
    else:
        group = db.execute(
            "SELECT id FROM owner_dialogue_groups WHERE turn_id=?", (record["turn_id"],)
        ).fetchone()
        require(group, "winefox_history_changed")
        channel = label(db, group[0])["entry"]
    return {
        "role": role,
        "text": item["text"],
        "entry": channel,
        "sender": origin["sender"],
        "timestamp": origin["timestamp"],
        "time_source": origin["time_source"],
    }


class Plans:
    def __init__(self, work, world):
        self.work = work
        self.w = world
        self.tasks = None
        with world.db() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS body_plans(
                id TEXT PRIMARY KEY,turn TEXT UNIQUE NOT NULL,epoch TEXT,generation INTEGER NOT NULL,
                entry TEXT NOT NULL,latest TEXT NOT NULL,created INTEGER NOT NULL,deadline INTEGER NOT NULL,
                decision TEXT NOT NULL,status TEXT NOT NULL,result TEXT)""")
            db.execute("""CREATE TABLE IF NOT EXISTS body_sources(
                event TEXT PRIMARY KEY,plan TEXT NOT NULL REFERENCES body_plans(id),ordinal INTEGER NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS body_steps(
                op TEXT PRIMARY KEY,plan TEXT NOT NULL REFERENCES body_plans(id),ordinal INTEGER NOT NULL,
                action TEXT NOT NULL,UNIQUE(plan,ordinal))""")
            db.execute("UPDATE body_plans SET status='unknown' WHERE status='running'")
        world.step_valid = self.permit_current

    def describe(self):
        w = self.w
        state = w.state()
        out = {
            "state": state,
            "control": w.active and state == "running",
            "observation": "current" if state == "running" else "unknown",
        }
        if state == "running":
            v = w.observed
            for name in (
                "sitting",
                "home",
                "health",
                "hunger",
                "mobile",
                "sleeping",
                "main_hand",
                "off_hand",
                "schedule",
                "task",
                "activity",
            ):
                if name in v:
                    out[name] = v[name]
            if "distance" in v:
                out["distance"] = round(v["distance"], 1)
            if "nearby" in v:
                out["nearby"] = v["nearby"]
            if "daytime" in v:
                out["daytime"] = v["daytime"]
        return out

    def task(self):
        return self.tasks.public() if self.tasks else None

    def current(self, tid):
        with read_pair(self.work.store) as db:
            pair = self.work.pair
            group = db.execute(
                """SELECT g.*,t.status,t.cancelled_at FROM owner_dialogue_groups g
                JOIN turns t ON t.id=g.turn_id WHERE g.turn_id=? AND g.successor IS NULL AND g.stream=?""",
                (tid, pair["stream"]),
            ).fetchone()
            require(
                group
                and group["status"] in ("running", "queued", "completed")
                and not group["cancelled_at"],
                "winefox_turn_superseded",
            )
            token = authority(db, self.work.config, self.work.config.load(), pair)
            require(token == group["authority"], "winefox_authority_changed")
            rows = db.execute(
                """SELECT m.event_id FROM owner_dialogue_members m
                JOIN temp.chat_history_events e ON e.id=m.event_id AND e.digest=m.digest
                WHERE m.reply_group=? ORDER BY m.archive_seq""",
                (group["id"],),
            ).fetchall()
            require(len(rows) == group["member_count"], "winefox_input_withdrawn")
            ids = [m[0] for m in rows]
            last = label(db, group["id"])
            require(last["event_id"] == ids[-1], "winefox_turn_superseded")
            latest = db.execute(
                """SELECT m.event_id FROM owner_dialogue_members m JOIN owner_dialogue_groups g
                ON g.id=m.reply_group WHERE g.stream=? ORDER BY m.archive_seq DESC LIMIT 1""",
                (pair["stream"],),
            ).fetchone()
            return ids, last["entry"], bool(latest and latest[0] == ids[-1])

    def permit_current(self, db, op):
        row = db.execute(
            """SELECT p.* FROM body_steps s JOIN body_plans p ON p.id=s.plan WHERE s.op=?""", (op,)
        ).fetchone()
        if not row:
            return True
        try:
            ids, _, latest = self.current(row["turn"])
            return (
                row["status"] == "running"
                and row["deadline"] > self.w.now()
                and row["latest"] == ids[-1]
                and latest
                and row["generation"] == self.w.generation
                and row["epoch"] == self.w.epoch
            )
        except RuntimeErrorBase:
            return False

    def prior(self, events):
        with self.w.db(False) as db:
            rows = db.execute(
                """SELECT s.event,p.id,p.result,p.status FROM body_sources s
               JOIN body_plans p ON p.id=s.plan WHERE s.event IN (SELECT value FROM json_each(?))""",
                (encoded(events),),
            ).fetchall()
        return {
            r["event"]: json.loads(r["result"]) if r["result"] else {"state": r["status"]} for r in rows
        }

    def attach(self, tid, ids, entry, plan, stamp):
        w = self.w
        plan_id = "p" + fingerprint([self.work.pair["stream"], ids])[:32]
        epoch, generation, deadline = stamp
        with w.db() as db:
            existing = db.execute(
                "SELECT * FROM body_plans WHERE id=? OR turn=?", (plan_id, tid)
            ).fetchone()
            if existing:
                return existing["id"], json.loads(existing["result"]) if existing["result"] else {
                    "state": existing["status"]
                }
            db.execute(
                "INSERT INTO body_plans VALUES(?,?,?,?,?,?,?,?,?,'running',NULL)",
                (plan_id, tid, epoch, generation, entry, ids[-1], w.now(), deadline, encoded(plan)),
            )
            for i, event in enumerate(ids):
                db.execute("INSERT INTO body_sources VALUES(?,?,?)", (event, plan_id, i))
            for i, action in enumerate(plan["steps"]):
                db.execute(
                    "INSERT INTO body_steps VALUES(?,?,?,?)", (plan_id + "-" + str(i), plan_id, i, action)
                )
        return plan_id, None

    def finish(self, pid, result):
        with self.w.db() as db:
            db.execute(
                "UPDATE body_plans SET status=?,result=? WHERE id=? AND status='running'",
                (result["state"], encoded(result), pid),
            )
        return result

    async def step(self, pid, i, entry, action):
        op = pid + "-" + str(i)
        w = self.w
        with w.db(False) as db:
            if not self.permit_current(db, op):
                return {"action": action, "state": "superseded"}
        try:
            row = w._enqueue(entry, op, action, "step." + op)
        except RuntimeErrorBase as exc:
            return {"action": action, "state": "refused", "reason": str(exc)}
        while row["state"] in ("issued", "waiting"):
            await asyncio.sleep(0.065)
            row = w.operation(op)
        return {
            "action": action,
            "state": row["state"],
            "reason": row["reason"],
            "readback": {k: row["after"][k] for k in ("home", "sitting", "schedule")}
            if row["after"]
            else None,
        }

    async def execute(self, tid, plan, stamp):
        require(all(action in CAPABILITIES for action in plan["steps"]), "invalid_body_step")
        ids, entry, latest = self.current(tid)
        prior = self.prior(ids)
        fresh = [x for x in ids if x not in prior]
        kind = plan["intent"]
        basic = {"intent": kind}
        if not fresh:
            return basic | {"state": "already_processed", "prior": list(prior.values())[-1:]}
        if kind in ("chat", "progress"):
            return basic | {"state": "read_only"}
        pid, old = self.attach(tid, fresh, entry, plan, stamp)
        if old is not None:
            return old
        w = self.w
        if not latest or stamp[:2] != (w.epoch, w.generation) or stamp[2] <= w.now():
            return self.finish(pid, basic | {"state": "superseded"})
        if self.tasks and kind in ("cancel", "pause"):
            return self.finish(pid, basic | self.tasks.order(pid, plan, tid))
        if w.state() != "running" or not w.active:
            return self.finish(
                pid,
                basic
                | {"state": "blocked", "reason": w.state() if w.state() != "running" else "control_off"},
            )
        if kind == "execute" and self.tasks:
            self.tasks.before_motion(plan)
        done = []
        for i, action in enumerate(plan["steps"]):
            step = await self.step(pid, i, entry, action)
            done.append(step)
            if step["state"] not in ("verified", "unchanged"):
                return self.finish(pid, basic | {"state": step["state"], "steps": done})
        if kind != "execute":
            if not self.tasks:
                return self.finish(pid, basic | {"state": "unavailable"})
            if not self.current(tid)[2] or stamp[:2] != (w.epoch, w.generation):
                return self.finish(pid, basic | {"state": "superseded"})
            return self.finish(pid, basic | {"steps": done} | self.tasks.order(pid, plan, tid))
        return self.finish(pid, basic | {"state": "verified", "steps": done})


def current_commission(task, history):
    """Leave old jobs in the task panel. A new result belongs to the first exchange after it happened."""
    if not task or task["status"] == "cancelled":
        return None
    if task["status"] == "completed":
        from datetime import datetime

        last = next((m.get("timestamp") for m in reversed(history) if m["role"] == "user"), None)
        if not last or int(datetime.fromisoformat(last).timestamp() * 1000) >= task["changed"]:
            return None
    return {k: task[k] for k in ("animal", "goal", "done", "remaining", "status", "phase")}


def decision_context(frame, fresh):
    """Use the owner's words and the current commission, leaving the companion free to tell her story."""
    scene = frame.get("scene", {})
    body = {key: scene[key] for key in ("world", "sitting") if key in scene}
    if task := scene.get("task"):
        body["task"] = {key: task[key] for key in ("status", "goal", "animal", "done")}
    previous = [message for message in frame["recent"] if message["role"] == "user"
                and message.get("entry") != "deepseek"]
    return {"scene": body, "recent": previous[-2:], "current": fresh}


class EmbodiedDecisions:
    """Jev drives the body. PCAR publishes the writer's original message independently."""

    research = True
    audience = "owner"
    requires_reviewed_role = False
    live_voice = True

    def __init__(self, config, texts, auth, transport=None):
        self.auth = auth
        require(texts.digest == auth["edition"], "winefox_edition_changed")
        self.version = texts.digest
        self.retrieval_spec = {"phases": {}}
        self.client = transport or Transport(config, texts, desktop_only=auth.get("desktop_only",False),community=auth.get("community",False))
        self.plans = None
        self.jobs = set()
        self.motion_notice = None

    def attach(self, work, world=None):
        self.work = work
        if world is not None:
            from .winefox_hunt import Hunts
            self.plans = Plans(work, world)
            self.plans.tasks = Hunts(world)
        else:
            self.plans=None
        with work.store.connection(write=True) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS winefox_motion(
                 turn_id TEXT PRIMARY KEY,action TEXT,state TEXT NOT NULL,details TEXT,created TEXT NOT NULL)""")

    def frame(self, db, current, recent):
        items = [frame_message(db, m) for m in current]
        previous = [frame_message(db, m) for m in recent]
        return {"current": items, "recent": previous}

    def game_context(self, history):
        if not self.plans:
            return {"world":"absent"}
        ctx = self.plans.describe()
        scene = {"world": ctx.pop("state")}
        if scene["world"] == "running":
            scene.update(
                {
                    k: ctx[k]
                    for k in (
                        "sitting",
                        "home",
                        "main_hand",
                        "distance",
                        "schedule",
                        "health",
                        "nearby",
                        "daytime",
                        "control",
                    )
                    if k in ctx
                }
            )
        task = current_commission(self.plans.task(), history)
        if task:
            scene["task"] = task
            if self.plans.w.observed and scene["world"] in ("closed", "paused", "absent"):
                scene["last_nearby"] = self.plans.w.observed.get("nearby")
        return scene

    def select(self, answer):
        action = answer["action"]
        ctx = self.plans.describe()
        if action in CAPABILITIES:
            steps = ["stand", "follow"] if action == "follow" and ctx.get("sitting") else [action]
            return {"intent": "execute", "steps": steps}
        from .winefox_hunt import ANIMALS, CHANGES

        if action in ANIMALS or action in CHANGES:
            count = answer.get("count")
            n = int(count) if type(count) is str and count in {str(x) for x in range(1, 17)} else None
            task = self.plans.task()
            prep = []
            if (
                action in ANIMALS
                and not n
                and task
                and task["status"] == "paused"
                and task["animal"] == action
            ):
                action = "resume"
            if (
                action in ANIMALS
                and n
                and (
                    not task or not task["active"] or task["status"] == "paused" or task["animal"] != action
                )
            ) or (action == "resume" and task and task["status"] == "paused"):
                if ctx.get("sitting"):
                    prep.append("stand")
                if ctx.get("home"):
                    prep.append("follow")
            if action in ANIMALS:
                return {"intent": "delegate", "target": action, "count": n, "steps": prep}
            return {"intent": action, "count": n if action == "modify" else None, "steps": prep}
        if action == "progress":
            return {"intent": "progress", "steps": []}
        return {"intent": "chat", "steps": []}

    async def move(self, tid, frame, ids, stamp):
        from .models import timestamp

        code = "pending"
        action = None
        data = {}
        try:
            with self.work.store.connection(write=True) as db:
                if not db.execute(
                    "INSERT OR IGNORE INTO winefox_motion VALUES(?,NULL,'pending',NULL,?)",
                    (tid, timestamp()),
                ).rowcount:
                    return
            prior = self.plans.prior(ids) if self.plans else {}
            fresh = [m for i, m in zip(ids, frame["current"], strict=True) if i not in prior]
            if not fresh:
                code = "already_processed"
            else:
                context = decision_context(frame, fresh)
                target = self.plans
                if target and (not stamp or stamp[:2] != (target.w.epoch, target.w.generation)):
                    code = "superseded"
                    return
                if target and self.auth.get("community"):
                    # A result after this world's lease expires cannot be used by the server.
                    async with asyncio.timeout(max(0, (stamp[2] - target.w.now()) / 1000)):
                        answer, usage = await self.client.decide(tid, context)
                else:
                    answer, usage = await self.client.decide(tid, context)
                if target is not self.plans:
                    code = "superseded"
                    return
                action = answer["action"]
                plan = self.select(answer) if self.plans else None
                data = {"choice": answer, "usage": usage, "plan": plan}
                if not self.plans:
                    code=("classified" if self.auth.get("community") else "idle" if action=="idle" else "unavailable")
                elif plan["intent"] == "chat":
                    code = "idle"
                else:
                    result = await self.plans.execute(tid, plan, stamp)
                    code = result["state"]
                    data["result"] = result
        except Exception as exc:  # noqa: BLE001 - A body worker failure must stay local to that job.
            code = "unavailable"
            data["error"] = str(exc)[:90] if isinstance(exc, RuntimeErrorBase) else type(exc).__name__
        finally:
            if (stamp and self.plans and self.auth.get("community")
                    and stamp[:2] == (self.plans.w.epoch, self.plans.w.generation)):
                world = self.plans.w
                if code in ("unavailable", "unknown", "expired", "refused", "blocked"):
                    self.motion_notice = (world, world.clock() + 22, code)
                elif code not in ("pending", "superseded"):
                    self.motion_notice = None
            with self.work.store.connection(write=True) as db:
                db.execute(
                    "UPDATE winefox_motion SET state=?,action=?,details=? WHERE turn_id=? AND state='pending'",
                    (code, action, encoded(data), tid),
                )

    def _done(self, job):
        self.jobs.discard(job)
        if not job.cancelled() and job.exception():
            import logging

            logging.getLogger(__name__).warning("Body worker ended with %s", type(job.exception()).__name__)

    async def reply(self, attempt, packet):
        with read_pair(self.work.store) as db:
            tid = db.execute(
                "SELECT turn_id FROM private_reply_attempts WHERE id=?", (attempt,)
            ).fetchone()[0]
            frame = self.frame(db, packet["current"], packet["dialogue"])
        world = self.plans.w if self.plans else None
        stamp = (world.epoch, world.generation, world.now() + 12000) if world else None
        ids = [m["id"] for m in packet["current"]]
        try:
            frame["scene"] = self.game_context(frame["recent"])
        except (RuntimeErrorBase, OSError, ValueError, KeyError, TypeError, sqlite3.Error):
            frame["scene"] = {}
        # Official single-Key and Jev decisions are mutually exclusive. A disconnected
        # community body never turns a conversation into a deferred order.
        decide = not self.auth.get("desktop_only")
        if self.auth.get("community"):
            decide = bool(world and world.active and world.state() == "running")
            if world is None:
                frame.pop("scene", None)
        if decide:
            job = asyncio.create_task(self.move(tid, dict(frame), ids, stamp))
            self.jobs.add(job)
            job.add_done_callback(self._done)
        if self.work.conversation:
            from .conversation_context import enrich
            try:
                await enrich(self.work,frame,packet)
            except (OSError,ValueError,sqlite3.Error,ImportError):
                # An unavailable local index leaves the original dialogue intact.
                pass
        return await self.client.speak(tid, frame)

    async def close(self):
        if self.jobs:
            await asyncio.gather(*list(self.jobs), return_exceptions=True)
        await self.client.close()
