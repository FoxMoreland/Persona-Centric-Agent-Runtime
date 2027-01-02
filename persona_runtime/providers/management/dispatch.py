"""A task keeps its assignment. Permission and delivery eligibility remain live."""

import asyncio
import json
import time
from contextlib import contextmanager

from persona_runtime.foundation.models import RuntimeErrorBase

from . import profiles, usage
from .clients import Clients, Failure
from .resolution import BACKUP, check, wire_parameters
from .routing import routes
from .settings import Settings


class Manager(Settings):
    def __init__(self, work):
        super().__init__(work)
        self.clients = Clients()
        self.tasks = {}
        self.bindings = {}
        self.retired = {}
        self.blocked = set()

    def withdraw(self, cid, task):
        for key in self.retired:
            if key[0] == cid:
                self.blocked.add((*key, task))

    def replaced(self, previous, state, finish):
        super().replaced(previous, state, finish)
        for cid, old in previous["connections"].items():
            current = state["connections"].get(cid)
            if current and current["version"] == old["version"] and current["enabled"]:
                continue
            # A second replacement cannot extend an earlier grace period.
            for key in list(self.retired):
                if key[0] == cid:
                    del self.retired[key]
            if not finish or not current or not current["enabled"] or not old["enabled"]:
                continue
            if old["base_url"] != current["base_url"]:
                continue
            jobs = self.using(cid, old["version"])
            if jobs:
                self.retired[cid, old["version"]] = (old["encrypted_key"], jobs)

    def waiting(self, cid, version):
        jobs = set()
        if getattr(self.work, "first_run", False):
            return jobs
        with self.work.store.connection() as db:
            batches = db.execute("""SELECT id,policy_json FROM input_batches WHERE
                state IN ('collecting','sealed_waiting_capacity','interrupted_buffer')
                OR id IN (SELECT input_batch_id FROM turns WHERE
                    status IN ('queued','running') AND cancelled_at IS NULL)""")
            for bid, raw in batches:
                saved = json.loads(raw).get("community_tasks", {})
                if any(
                    isinstance(p, dict) and (p["connection"], p["version"]) == (cid, version)
                    for p in (saved.get("reply"), saved.get("reply_backup"))
                ):
                    jobs.add(bid)
        return jobs

    def using(self, cid, version):
        running = {job for job, bound in self.bindings.items() if (cid, version) in bound}
        return running | self.waiting(cid, version)

    @contextmanager
    def running(self, job, kind, selected=None):
        own = job not in self.tasks
        if own:
            if selected is None:
                routes = profiles.routes(self.state)
                selected = (routes.get(kind), routes.get(kind + "_backup"))
            self.bindings[job] = {(p["connection"], p["version"]) for p in selected if p}
            self.tasks[job] = kind
        try:
            yield
        finally:
            if own:
                del self.tasks[job]
                del self.bindings[job]
                for key, (_, jobs) in list(self.retired.items()):
                    jobs.discard(job)
                    if not jobs:
                        del self.retired[key]

    def check(self, plan, job, condition=None, *, probe=False):
        state = self.state
        cid = plan["connection"]
        live = state["connections"].get(cid)
        check(live and live["enabled"] and live["encrypted_key"], "connection_disabled")
        if condition is not None:
            condition()
        if probe:
            check(live["version"] == plan["version"], "settings_changed")
            return live["encrypted_key"]
        reason = profiles.authorization(state, plan)
        if reason == "credential_retired":
            old = self.retired.get((cid, plan["version"]))
            if (cid, plan["version"], plan["task"]) in self.blocked:
                raise RuntimeErrorBase("task_permission_required")
            if (
                old
                and job in old[1]
                and plan["grant_version"]
                and (state["grants"].get(plan["grant"]) == plan["grant_version"])
            ):
                return old[0]
        check(not reason, reason)
        return live["encrypted_key"]

    async def call(
        self, selection, task, job, make_payload, decode, *, step="", condition=None, probe=False
    ):
        first = selection[task]
        can_switch = not probe and task in BACKUP and first["profile"] == "advanced"
        backup = selection.get(task + "_backup") if can_switch else None
        deadline = time.monotonic() + first["timeout"]
        kind = "probe" if probe else task
        writer_slot = kind == "reply"
        last_error = None
        with self.running(job, kind, (first, backup)):
            for plan in (first, backup):
                if plan is None:
                    break
                primary = plan is first
                limit = min(deadline, time.monotonic() + plan["timeout"])
                paths = routes(plan)
                route = next(paths)
                index = 0
                while route:
                    mode = ("primary" if not index else "retry") if primary else "backup"
                    try:
                        return await self._attempt(
                            plan,
                            route,
                            mode,
                            job,
                            kind,
                            step,
                            make_payload,
                            decode,
                            condition,
                            selection.get("epoch"),
                            limit,
                            writer_slot,
                            bool(primary and backup),
                        )
                    except Failure as error:
                        if error.outcome not in ("unsent", "refused"):
                            raise
                        last_error = error
                        if error.outcome == "refused":
                            # A rate limit is an upstream decision, not a proxy failure.
                            writer_slot = False
                        if (
                            not index
                            and primary
                            and can_switch
                            and (route.name == "loopback" or error.outcome == "refused")
                        ):
                            await asyncio.sleep(0.15)
                        elif error.outcome == "unsent" and not index:
                            route = next(paths, None)
                        else:
                            break
                        index += 1
        raise last_error

    async def _attempt(
        self,
        plan,
        route,
        mode,
        job,
        kind,
        step,
        make_payload,
        decode,
        condition,
        action_epoch,
        deadline,
        writer_slot,
        has_backup,
    ):
        def guard():
            self.check_read()
            if kind == "action":
                check(action_epoch == self.state["action_epoch"], "world_control_changed")
            return self.check(plan, job, condition, probe=kind == "probe")

        key = guard()
        payload = wire_parameters(plan, make_payload(plan))
        started = time.monotonic()
        check(started < deadline, "model_deadline")
        attempt = usage.begin(self.work, job, plan, step, mode, kind, writer_slot=writer_slot)
        data, code, outcome = {}, None, "unknown"
        try:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise Failure("model_deadline", "blocked")
            result, body = await self.clients.request(
                plan | {"_route": route, "_has_backup": has_backup}, key, payload, guard, remaining
            )
            data = usage.counts(result)
            outcome = "invalid"
            try:
                value = decode(result, body, payload, plan)
            except RuntimeErrorBase:
                raise
            except (ValueError, TypeError, IndexError, KeyError, AttributeError, RecursionError):
                raise RuntimeErrorBase("invalid_model_response") from None
            outcome = "received"
            guard()
            return value, data
        except Failure as error:
            outcome, code = error.outcome, str(error)
            raise
        except RuntimeErrorBase as error:
            code = str(error)[:80]
            raise
        finally:
            usage.finish(
                self.work,
                attempt,
                outcome,
                data | {"_route": route.name},
                code,
                round(1000 * (time.monotonic() - started)),
            )
            await self.expire()

    async def expire(self):
        for key, (_, jobs) in list(self.retired.items()):
            if jobs - self.tasks.keys():
                jobs.intersection_update(self.tasks.keys() | self.waiting(*key))
            if not jobs:
                del self.retired[key]
        self.blocked = {item for item in self.blocked if item[:2] in self.retired}
        valid = {(cid, c["version"]) for cid, c in self.state["connections"].items() if c["enabled"]}
        await self.clients.expire(valid | self.retired.keys())

    async def close(self):
        self.retired.clear()
        self.pending.clear()
        self.blocked.clear()
        await self.clients.close()

    def usage(self, **filters):
        return usage.summary(self, **filters)

    async def probe(self, **options):
        from .probes import run

        return await run(self, **options)

    def rpc(self, method, args):
        self.check_read()
        operations = {
            "model_settings": self.view,
            "model_preview": self.preview,
            "model_cancel": self.discard,
            "model_apply": self.apply,
            "model_catalog": self.refresh,
            "model_check": self.probe,
            "model_usage": self.usage,
            "model_reminders": lambda: {"alerts": usage.reminders(self)},
        }
        check(method in operations, "local_operation_denied")
        return operations[method](**args)


def active_selection(manager):
    return profiles.plans(manager.state)


def admitted(db, tid, manager):
    """Recover the two independent tasks belonging to an accepted dialogue batch."""
    row = db.execute("SELECT model_snapshot,input_batch_id FROM turns WHERE id=?", (tid,)).fetchone()
    check(row, "private_reply_turn_inactive")
    saved = json.loads(row[0]).get("_community_tasks")
    return saved or active_selection(manager), row[1] or tid
