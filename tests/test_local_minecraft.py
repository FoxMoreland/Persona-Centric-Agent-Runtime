"""Six ordered pairs, one local owner, real PCAR ingress and the isolated numeric provider."""

import asyncio
from itertools import permutations
from concurrent.futures import ThreadPoolExecutor

from persona_runtime.dialogue.sessions import owner_dialogue
from persona_runtime.channels.local.local_service import Loopback
from persona_runtime.foundation.models import RuntimeErrorBase, identifier
from persona_runtime.channels.minecraft.world_link import WorldLink
from tests.test_local_relay import RelayCase

MC = "minecraft"
ENTRIES = ("codex", "desktop", MC)


class GameCase(RelayCase):
    def setUp(self):
        super().setUp()
        root = self.paths.home.resolve().parent / "singleplayer"
        root.mkdir()
        (root / "winefox-instance.id").write_text("11")
        self.binding = {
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
        self.view = {
            "game_time": 42,
            "server_tick": 5,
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
            "focus": True,
        }
        self.time = 1000
        self.start()

    def start(self):
        self.world = WorldLink(self.w, self.binding, clock=lambda: self.time, wall=lambda: self.time)
        self.app = Loopback(self.w, self.world)
        self.game = self.app.minecraft
        self.screen = identifier()
        self.epoch = identifier()
        self.seq = 0
        self.pulse()
        self.pulse()

    def pulse(self, state="running", **changes):
        self.seq += 1
        for k in ("game_time", "server_tick", "maid_tick"):
            self.view[k] += 1
        self.world.pulse(
            **(self.header() | dict(view=dict(self.view), seq=self.seq, state=state) | changes)
        )

    def header(self):
        return dict(
            controller=self.world.controller,
            binding=self.world.binding,
            epoch=self.epoch,
            screen=self.screen,
            owner="13",
            maid="14",
            world="11",
        )

    def rpc(self, method, **args):
        if method == "history" and args.get("scope") == "owner":
            self.pulse(window="owner")
            try:
                return self.game.rpc(method, self.header() | args)
            finally:
                self.pulse()
        return self.game.rpc(method, self.header() | args)

    def send(self, entry, rid, text):
        if entry == MC:
            return self.rpc("submit", request_id=rid, text=text)
        return self.w.client(entry).submit(rid, text)

    def status(self, entry, rid):
        if entry == MC:
            return self.rpc("status", request_id=rid)
        return self.w.client(entry).status(rid)

    def take(self, entry, rid, tid):
        if entry == "desktop":
            return self.desktop_offer(tid)
        if entry == "codex":
            args = self.lease(rid)
            offer = self.c.take(*args)
            return (*args, offer["digest"])
        state = self.rpc("status", request_id=rid)
        args = {k: state[k] for k in ("request_id", "publication_id", "revision")} | {"lease": identifier()}
        offer = self.rpc("take", **args)
        self.assertEqual(offer["text"], self.provider.body)
        self.assertNotIn("text", self.rpc("take", **args))
        return dict(args, digest=offer["digest"])

    def acknowledge(self, entry, ticket):
        if entry == "desktop":
            return self.desktop_ack(ticket)
        if entry == "codex":
            self.c.confirm(*ticket, "collected")
            self.c.confirm(*ticket, "relayed")
            return
        self.assertEqual(self.rpc("collected", **ticket)["state"], "collected")
        self.assertEqual(self.rpc("presented", **ticket, frames=2)["state"], "presented")
        self.assertTrue(self.rpc("presented", **ticket, frames=2)["already_applied"])

    def texts(self, scope="owner"):
        return [r.get("text") for r in self.rpc("history", scope=scope)["messages"]]

    def check_answer(self, a, b):
        rows = self.w.history()["messages"]
        self.assertEqual([m["channel"] for m in rows], [a, b, b])
        self.assertEqual([m.get("text") for m in rows], ["1501", "1502", "801"])
        self.assertEqual([m["role"] for m in rows], ["user", "user", "persona"])
        self.assertTrue(all(m["timestamp"] for m in rows))
        self.assertEqual(rows[0]["reply_channel"], b)
        self.assertEqual(self.texts("private"), [m["text"] for m in rows if m["channel"] == MC])
        self.assertEqual(self.texts(), ["1501", "1502", "801"])
        self.assertEqual(self.packet("current"), ["1501", "1502"])
        self.assertEqual(self.packet("targets"), ["1501", "1502"])

    async def joint(self, a, b):
        first = self.send(a, "mc-1", "1501")
        self.assertEqual(first["event_id"], self.send(a, "mc-1", "1501")["event_id"])
        before = self.snapshot()
        self.texts()
        self.texts("private")
        self.assertEqual(before, self.snapshot())
        self.assertFalse(self.provider.packets)
        self.assertTrue(self.status(a, "mc-1")["latest"])
        second = self.send(b, "mc-2", "1502")
        self.assertEqual(first["batch_id"], second["batch_id"])
        self.assertEqual(second["event_id"], self.send(b, "mc-2", "1502")["event_id"])
        self.assertEqual(self.status(a, "mc-1")["state"], "continued")
        self.assertEqual(self.status(a, "mc-1")["reply_to"], b)
        tid = await self.finish(second)
        if b != "desktop":
            self.assertEqual(self.desktop_offer(tid)[2]["state"], "stopped")
        self.acknowledge(b, self.take(b, "mc-2", tid))
        self.check_answer(a, b)
        self.assertEqual(len(self.provider.packets), 1)
        nxt = await self.finish(self.send(a, "mc-3", "1503"))
        self.assertEqual(self.packet("dialogue"), ["1501", "1502", "801"])
        self.acknowledge(a, self.take(a, "mc-3", nxt))

    async def generating(self, a, b):
        begin, end = asyncio.Event(), asyncio.Event()
        self.provider.pending = begin, end
        prior = self.seal(self.send(a, "mc-1", "1501"))
        try:
            await asyncio.wait_for(begin.wait(), timeout=25)
            second = self.send(b, "mc-2", "1502")
        finally:
            end.set()
        tid = await self.finish(second)
        self.assertEqual(self.w.chat.get(prior)["error_code"], owner_dialogue.CONTINUED)
        self.acknowledge(b, self.take(b, "mc-2", tid))
        self.check_answer(a, b)
        with self.w.store.connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM expression_speech_units").fetchone()[0], 1)

    async def unclaimed(self, a, b):
        prior = await self.finish(self.send(a, "mc-1", "1501"))
        prev = self.status(a, "mc-1")
        self.assertFalse(prev["state"] == "continued")
        if a == MC:
            self.assertEqual(self.rpc("pending")["request_id"], "mc-1")
        self.assertIsNone(self.texts()[-1])
        tid = await self.finish(self.send(b, "mc-2", "1502"))
        if a == "desktop":
            self.assertEqual(self.desktop_offer(prior)[2]["state"], "stopped")
        else:
            args = {k: prev[k] for k in ("request_id", "publication_id", "revision")} | {
                "lease": identifier()
            }
            with self.assertRaises(RuntimeErrorBase):
                if a == MC:
                    self.rpc("take", **args)
                else:
                    self.c.take(**args)
        self.assertEqual(self.w.chat.get(prior)["error_code"], owner_dialogue.CONTINUED)
        self.acknowledge(b, self.take(b, "mc-2", tid))
        self.check_answer(a, b)

    async def claimed(self, a, b):
        tid = await self.finish(self.send(a, "mc-1", "1501"))
        ticket = self.take(a, "mc-1", tid)
        second = self.send(b, "mc-2", "1502")
        self.acknowledge(a, ticket)
        other = await self.finish(second)
        self.assertEqual(self.packet("current"), ["1502"])
        self.assertEqual(self.packet("dialogue"), ["1501"])
        self.acknowledge(b, self.take(b, "mc-2", other))
        self.assertEqual(self.texts(), ["1501", "801", "1502", "801"])

    async def reboot(self, a, b):
        self.send(a, "mc-1", "1501")
        tid = await self.finish(self.send(b, "mc-2", "1502"))
        self.acknowledge(b, self.take(b, "mc-2", tid))
        sid = self.game.sid
        old = self.header()
        self.reopen()
        self.start()
        self.assertEqual(self.game.sid, sid)
        with self.assertRaises(RuntimeErrorBase):
            self.game.rpc("history", old)
        self.assertEqual(self.rpc("pending")["state"], "none")
        self.check_answer(a, b)
        self.assertEqual(self.status(a, "mc-1")["state"], "continued")
        self.assertEqual(len(self.provider.packets), 1)

    async def erase(self, a, b):
        msg = self.send(a, "mc-1", "1501")
        await self.finish(self.send(b, "mc-2", "1502"))
        self.api.withdraw(self.w.pid, self.w.sid, msg["event_id"])
        self.assertFalse(self.texts())
        self.assertFalse(self.texts("private"))
        self.assertFalse(self.w.history()["messages"])

    async def clear_history(self, a, b):
        self.send(a, "mc-1", "1501")
        tid = await self.finish(self.send(b, "mc-2", "1502"))
        self.acknowledge(b, self.take(b, "mc-2", tid))
        cursor = self.rpc("history", scope="owner", limit=1)["older"]
        self.api.clear(self.w.pid, self.w.sid, 0)
        with self.assertRaises(RuntimeErrorBase):
            self.rpc("history", scope="owner", cursor=cursor)
        self.assertFalse(self.texts())
        self.assertFalse(self.texts("private"))
        self.assertFalse(self.w.history()["messages"])


class SixDirections(GameCase):
    pass


def check(method, start, end):
    async def run(self):
        await getattr(self, method)(start, end)

    return run


for scenario in ("joint", "generating", "unclaimed", "claimed", "reboot", "erase", "clear_history"):
    for a, b in permutations(ENTRIES, 2):
        setattr(SixDirections, f"test_{scenario}_{a}_to_{b}", check(scenario, a, b))


class PrivateChannel(GameCase):
    async def test_lease_requires_actual_current_screen_and_two_frames(self):
        msg = self.send(MC, "mc-1", "1701")
        tid = await self.finish(msg)
        ticket = self.take(MC, "mc-1", tid)
        self.assertNotIn("text", self.rpc("history")["messages"][-1])
        self.rpc("collected", **ticket)
        self.assertEqual(self.w.history()["messages"][-1]["state"], "collected")
        for changed in (
            {"screen": identifier()},
            {"epoch": identifier()},
            {"owner": "19"},
            {"controller": "33"},
            {"maid": "19"},
            {"world": "22"},
            {"digest": "34"},
            {"frames": 1},
            {"frames": False},
        ):
            with self.assertRaises(RuntimeErrorBase):
                self.rpc("presented", **(ticket | {"frames": 2} | changed))
        self.assertNotIn("text", self.w.history()["messages"][-1])
        self.rpc("presented", **ticket, frames=2)
        self.assertEqual(self.w.history()["messages"][-1]["state"], "presented")
        with self.w.store.connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM local_mc_painted").fetchone()[0], 1)
            self.assertFalse(db.execute("SELECT 1 FROM expression_speech_visible").fetchone())
            row = db.execute("SELECT * FROM local_mc_inputs").fetchone()
            self.assertEqual(row["event_id"], msg["event_id"])
            self.assertEqual(row["received_at"], msg["received_at"])
            self.assertNotEqual(row["session_id"], self.w.sid)

    async def test_unknown_after_restart_no_replay(self):
        tid = await self.finish(self.send(MC, "mc-1", "1702"))
        ticket = self.take(MC, "mc-1", tid)
        self.rpc("collected", **ticket)
        self.reopen()
        self.start()
        self.assertEqual(self.status(MC, "mc-1")["state"], "unknown")
        self.assertEqual(self.rpc("pending")["state"], "none")
        with self.assertRaises(RuntimeErrorBase):
            self.rpc("presented", **ticket, frames=3)
        self.assertIsNone(self.texts()[-1])
        self.assertNotIn("text", self.rpc("take", **{k: v for k, v in ticket.items() if k != "digest"}))
        tid = await self.finish(self.c.submit("2", "1703"))
        self.assertEqual(self.packet("dialogue"), ["1702"])
        self.deliver("2")

    def test_foreign_owner_unloaded_focus_and_consent(self):
        for key in ("controller", "binding", "epoch", "world", "owner", "maid"):
            with self.assertRaises(RuntimeErrorBase):
                self.rpc("history", **{key: "wrong"})
        self.view["focus"] = False
        self.pulse()
        with self.assertRaises(RuntimeErrorBase):
            self.rpc("submit", request_id="mc-1", text="1704")
        self.view["focus"] = True
        self.pulse("paused")
        with self.assertRaises(RuntimeErrorBase):
            self.rpc("history")
        self.pulse()
        self.pulse()
        self.api.authorize_history(self.w.pid, self.w.sid, False)
        with self.assertRaises(RuntimeErrorBase):
            self.rpc("history", scope="owner")

    def test_scoped_cursor_no_side_effects(self):
        for n in range(8):
            self.send(ENTRIES[n % 3], "mc-" + str(n), str(1800 + n))
        before = self.snapshot()
        page = self.rpc("history", scope="private", limit=1)
        self.assertEqual(page["messages"][0]["text"], "1805")
        self.assertIsNone(
            self.rpc("history", scope="private", limit=1, version=page["version"])["messages"]
        )
        older = page["older"]
        self.assertEqual(self.rpc("history", cursor=older)["messages"][0]["text"], "1802")
        with self.assertRaises(RuntimeErrorBase):
            self.rpc("history", scope="owner", cursor=older)
        with self.assertRaises(RuntimeErrorBase):
            self.rpc("history", screen=identifier(), cursor=older)
        self.assertEqual(self.snapshot(), before)
        self.assertFalse(self.provider.packets)
        with self.world.db(False) as db:
            self.assertFalse(db.execute("SELECT 1 FROM commands").fetchone())

    def test_restricted_methods_and_real_recipient(self):
        self.assertEqual(len(set(self.app.keys.values())), 4)
        for method in ("world", "act", "control", "confirm", "pulse", "live_submit", "presentation_begin"):
            with self.assertRaises(RuntimeErrorBase):
                self.rpc(method)
        with self.assertRaises(RuntimeErrorBase):
            self.w.client(MC)
        self.send(MC, "mc-1", "1705")
        for client in (self.c, self.d):
            with self.assertRaises(RuntimeErrorBase):
                client.status("mc-1")
            with self.assertRaises(RuntimeErrorBase):
                client.submit("mc-1", "1705")
        with self.assertRaises(RuntimeErrorBase):
            self.send(MC, "mc-1", "1706")
        self.assertEqual(self.texts(), ["1705"])

    async def test_exit_then_codex_continues_and_no_replay_on_return(self):
        self.send(MC, "mc-1", "1707")
        self.pulse("closed")
        with self.assertRaises(RuntimeErrorBase):
            self.rpc("status", request_id="mc-1")
        await self.finish(self.c.submit("2", "1708"))
        self.assertEqual(self.packet("current"), ["1707", "1708"])
        self.deliver("2")
        self.epoch = identifier()
        self.pulse()
        self.pulse()
        self.assertEqual(self.texts(), ["1707", "1708", "801"])
        self.assertEqual(self.texts("private"), ["1707"])
        self.assertEqual(self.rpc("pending")["state"], "none")

    async def test_window_pin_for_claim_send_history_and_permission_loss(self):
        self.provider.body = "2801\n2802"
        original = self.send("codex", "1", "2803")
        msg = self.send(MC, "mc-1", "2804")
        tid = await self.finish(msg)
        self.assertEqual(self.rpc("pending")["request_id"], "mc-1")
        previous = self.header()
        self.screen = identifier()
        self.pulse()
        with self.assertRaises(RuntimeErrorBase):
            self.game.rpc("pending", previous)
        ticket = self.take(MC, "mc-1", tid)
        self.rpc("collected", **ticket)
        before = self.snapshot()
        self.assertEqual(self.rpc("validate", **ticket), {"state": "collected"})
        self.assertEqual(before, self.snapshot())
        self.pulse(window="owner")
        with self.assertRaisesRegex(RuntimeErrorBase, "read_only"):
            self.rpc("presented", **ticket, frames=4)
        self.pulse()
        self.api.withdraw(self.w.pid, self.w.sid, original["event_id"])
        for method, payload in (("validate", ticket), ("presented", ticket | dict(frames=5))):
            with self.assertRaises(RuntimeErrorBase):
                self.rpc(method, **payload)
        self.assertFalse(self.texts())

    def test_read_only_and_invisible_screens_cannot_claim_or_post(self):
        with self.assertRaisesRegex(RuntimeErrorBase, "view_changed"):
            self.game.rpc("history", self.header() | dict(scope="owner"))
        for panel in ("earlier", "owner"):
            self.pulse(window=panel)
            for method in ("submit", "take", "collected", "presented", "pending"):
                with self.assertRaisesRegex(RuntimeErrorBase, "read_only"):
                    self.rpc(method)
        self.pulse(screen=None)
        with self.assertRaisesRegex(RuntimeErrorBase, "not_live"):
            self.rpc("history")

    def test_late_epoch_and_progress_rollback_never_reenable_by_waiting(self):
        self.view["game_time"] = 1
        self.pulse()
        self.view["game_time"] = 105
        self.pulse()
        self.pulse()
        self.assertEqual(self.world.state(), "rollback")
        with self.assertRaises(RuntimeErrorBase):
            self.rpc("history")

    async def test_closed_window_after_claim_never_replays(self):
        tid = await self.finish(self.send(MC, "mc-1", "2870"))
        ticket = self.take(MC, "mc-1", tid)
        self.game.reconcile()
        self.assertEqual(self.status(MC, "mc-1")["state"], "offered")
        self.screen = identifier()
        self.pulse()
        self.game.reconcile()
        self.assertEqual(self.status(MC, "mc-1")["state"], "unknown")
        self.assertNotIn("text", self.w.history()["messages"][-1])
        self.assertEqual(self.rpc("pending")["state"], "none")
        with self.assertRaises(RuntimeErrorBase):
            self.rpc("presented", **ticket, frames=2)

    async def test_explicit_recovery_of_unclaimed_draft_on_new_screen(self):
        await self.finish(self.send(MC, "mc-1", "2871"))
        self.pulse(screen=None)
        self.game.reconcile()
        self.screen = identifier()
        self.pulse()
        pending = self.rpc("pending")
        self.assertEqual(pending["request_id"], "mc-1")
        self.acknowledge(MC, self.take(MC, "mc-1", pending["turn_id"]))
        self.assertEqual(self.texts("private"), ["2871", "801"])

    async def test_competing_leases_for_whole_body(self):
        self.provider.body = "1801\n1802"
        await self.finish(self.send(MC, "mc-1", "1709"))
        s = self.status(MC, "mc-1")

        def claim(i):
            return self.rpc(
                "take",
                request_id="mc-1",
                publication_id=s["publication_id"],
                revision=s["revision"],
                lease=identifier(),
                screen=self.screen,
            )

        with ThreadPoolExecutor(max_workers=2) as pool:
            r = list(pool.map(claim, range(2)))
        self.assertEqual([v["text"] for v in r if "text" in v], [self.provider.body])
        self.assertFalse(self.rpc("pending").get("text"))

    async def test_no_direct_payload_to_workbench_or_native_agent(self):
        self.send("desktop", "1", "1710")
        old = self.rpc("history")
        self.assertEqual(old["messages"], [])
        self.assertTrue(self.d.status("1")["latest"])
        self.assertEqual(self.rpc("pending")["state"], "none")
        await self.finish(self.send(MC, "mc-2", "1711"))
        before = self.snapshot()
        self.assertIsNone(self.texts()[-1])
        self.assertEqual(before, self.snapshot())
        self.assertEqual(len(self.provider.packets), 1)
