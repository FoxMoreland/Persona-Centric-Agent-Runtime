"""Integrated community provider changes against an isolated simulated world."""

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from persona_runtime.channels.minecraft.maid_catalog import NATIVE
from persona_runtime.channels.minecraft.maid_contact import Outreach
from persona_runtime.channels.minecraft.world_link import WorldLink
from persona_runtime.community_launch import initialize, open_work
from persona_runtime.foundation.paths import RuntimePaths
from tests import test_maid_commissions as orders
from tests.test_world_link import TestWorld as _Fixture


class GameRouting(unittest.IsolatedAsyncioTestCase):
    binding = _Fixture.binding
    advance = _Fixture.advance
    pulse = _Fixture.pulse
    propose = _Fixture.propose
    issue = _Fixture.issue
    ack = _Fixture.ack
    step = orders.OrderTests.step
    order = orders.OrderTests.order
    proof = orders.OrderTests.proof

    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        paths = RuntimePaths(root / "home")
        initialize(
            paths,
            "700",
            "701",
            "7100",
            True,
            base_url="http://127.0.0.1:9911/v1",
            model="100",
            jev_enabled=True,
            jev_url="http://127.0.0.1:9912",
            jev_key="7101",
            jev_model="101",
        )
        self.work = open_work(paths, None)
        self.addAsyncCleanup(self.work.close)
        self.manager = self.work.models
        (root / "winefox-instance.id").write_text("11", encoding="ascii")
        pair = {
            "version": 1,
            "world": "11",
            "binding": "12",
            "root": str(root),
            "owner": "13",
            "maid": "14",
            "dimension": "15",
            "directory_key": root.stat().st_ino,
            "floor": 42,
        }
        self.clock, self.seq, self.i, self.epoch = 1000.0, 0, 0, "17"
        self.view = {
            "game_time": 42,
            "server_tick": 8,
            "maid_tick": 3,
            "dimension": "15",
            "sitting": False,
            "ordered": False,
            "home": False,
            "alive": True,
            "owner_present": True,
            "paused": False,
            "position": [1, 2, 3],
            "player_position": [1, 2, 4],
            "schedule": "ALL",
            "area": {"configured": True, "work": [2, 3, 4]},
            "model": "19",
            "task": "20",
        }
        self.cap = {"version": 1, "modes": list(NATIVE), "mode": "idle"}
        self.link = WorldLink(
            self.work, pair, clock=lambda: self.clock, wall=lambda: self.clock, public=True
        )
        self.work.provider.attach(self.work, self.link)
        self.link.arm_on_first_join = self.link.allow_control = True
        self.jobs = self.link.orders
        self.step()
        self.step()
        self.assertTrue(self.link.active)

    async def edit(self, **options):
        pending = self.manager.preview(revision=self.work.pair["revision"], change=options)
        await self.manager.apply(ticket=pending["ticket"], consent=True, limits=True)
        return pending

    async def test_unchanged_jev_keeps_progress_and_true_change_pauses(self):
        self.order(count=3)
        job = self.step()["work"]
        self.step(proof=self.proof(job))
        model = await self.edit(kind="model", connection="main", name="102")
        prompt = await self.edit(
            kind="profile",
            profile="advanced",
            activate=True,
            tasks={"reply": {"model": model["target"]}},
        )
        self.assertFalse(prompt["control_changed"])
        self.assertTrue(self.link.active)
        self.assertEqual(self.step()["work"]["done"], 1)
        prompt = await self.edit(kind="profile", profile="advanced", tasks={"action": {}})
        self.assertTrue(prompt["control_changed"])
        self.assertFalse(self.link.active)
        self.assertFalse(self.link.allow_control)
        self.assertEqual(self.link.summary()["commission"]["status"], "paused")
        self.assertEqual(self.link.summary()["commission"]["done"], 1)
        self.assertNotIn("work", self.step())

    async def test_issued_operation_settles_once_on_change(self):
        permit = self.issue()
        self.assertEqual(permit["op"], "201")
        await self.edit(kind="profile", profile="advanced", activate=True, tasks={"action": {}})
        self.assertEqual(self.link.operation("201")["state"], "unknown")
        ack = self.ack(permit)
        self.link.result(**ack)
        self.assertTrue(self.link.result(**ack)["repeat"])
        self.assertEqual(self.link.operation("201")["attempts"], 1)

    async def test_inflight_contact_survives_an_unrelated_change(self):
        model = await self.edit(kind="model", connection="main", name="103")
        await self.edit(
            kind="profile",
            profile="advanced",
            activate=True,
            tasks={"contact": {"model": model["target"]}},
        )
        self.order(count=1)
        job = self.step()["work"]
        self.step(proof=self.proof(job))
        for _ in range(12):
            self.step()
        host = SimpleNamespace(
            work=self.work, world=self.link, minecraft=None, desktop=SimpleNamespace(paused=False)
        )
        contact = Outreach(host)
        sent, release = asyncio.Event(), asyncio.Event()
        seen = []

        async def complete(plan, key, payload, guard, timeout):
            guard()
            seen.append((plan["task"], plan["name"]))
            sent.set()
            await asyncio.wait_for(release.wait(), 5)
            guard()
            data = {"choices": [{"message": {"content": "805"}}], "usage": {"total_tokens": 35}}
            return data, json.dumps(data)

        with patch.object(self.manager.clients, "request", complete):
            running = asyncio.create_task(contact.run(self.link))
            await asyncio.wait_for(sent.wait(), 4)
            try:
                await self.edit(
                    kind="profile",
                    profile="advanced",
                    tasks={"reply": {"model": "main", "params": {"temperature": 0.6}}},
                )
            finally:
                release.set()
            await running
            await contact.run(self.link)
        self.assertEqual(seen, [("contact", "103")])
        self.assertEqual(self.manager.usage(task="contact")["tokens"], 35)
        with self.link.db(False) as db:
            self.assertEqual(db.execute("SELECT state FROM maid_contact").fetchone()[0], "available")


del _Fixture
