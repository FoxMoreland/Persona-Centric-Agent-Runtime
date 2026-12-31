"""Two independent SQLite pairs, one simulated private route, no external transport."""

import asyncio
import json
import tempfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from threading import Barrier
from unittest.mock import patch

from persona_runtime.dialogue.sessions import owner_timeline
from persona_runtime.characters import role_authority
from persona_runtime.persistence.archive import fingerprint
from persona_runtime.foundation.config import atomic_json
from persona_runtime.foundation.models import PersonaSpec, RuntimeErrorBase
from persona_runtime.channels.qq.qq_handoff import Ledger
from tests.owner_platform import Event, Loopback
from tests.test_owner_dialogue import PairFixture


class Handoff(PairFixture):
    def setUp(self):
        super().setUp()
        # Give the retired instance its own synthetic identity, registration and empty databases.
        old = PairFixture()
        self.addCleanup(old.doCleanups)
        with patch(
            "tests.test_owner_dialogue.PersonaSpec",
            return_value=PersonaSpec(1, "600", "601", [], "603", [], ""),
        ):
            old.setUp()
        old.link(False, revision=1)
        registration = role_authority.registration_path(old.config, {"persona": old.pid, "session": old.qq})
        spec = json.loads(registration.read_text(encoding="utf8"))["spec"]
        spec.update(shared=role_authority.digest("601"), audience_text=role_authority.digest("603"))
        atomic_json(registration, {"spec": spec, "digest": fingerprint(spec)})
        self.original = old
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.path = Path(work.name) / "switch.sqlite3"
        self.ledger = Ledger(self.path)
        self.sent = []
        self.a = Loopback(old, self.ledger, self.sent)
        self.b = Loopback(self, self.ledger, self.sent)
        self.a.ticket = self.ledger.bootstrap(self.a.endpoint)
        self.owners = {self.a.bound.owner: self.a.endpoint, self.b.bound.owner: self.b.endpoint}
        self.assertNotEqual(self.a.bound.owner, self.b.bound.owner)
        self.assertNotEqual(self.a.bound.archive, self.b.bound.archive)
        self.assertNotEqual(self.a.bound.instance, self.b.bound.instance)
        self.assertEqual(self.a.bound.route, self.b.bound.route)

    def tearDown(self):
        report = self.ledger.report()
        report.update(
            distinct_instances=True,
            distinct_archives=True,
            original_messages=self.counts(self.original),
            candidate_messages=self.counts(self),
            send_generations=[s[0] for s in self.sent],
            unique_send_fragments=len({s[-1] for s in self.sent}),
        )
        self.assertEqual(len(self.sent), report["unique_send_fragments"])
        self.handoff_evidence = report

    @staticmethod
    def counts(home):
        with owner_timeline.read_pair(home.store) as db:
            return {
                name: db.execute(sql).fetchone()[0]
                for name, sql in (
                    ("input", "SELECT count(*) FROM chatlog.messages WHERE role='user'"),
                    ("output", "SELECT count(*) FROM chatlog.messages WHERE role='persona'"),
                    ("withdrawn", "SELECT count(*) FROM chatlog.withdrawals"),
                    ("visible_fragments", "SELECT count(*) FROM expression_speech_visible"),
                    ("memory", "SELECT count(*) FROM memories"),
                )
            }

    def switch(self, source, target):
        self.assertFalse(self.ledger.freeze(source.ticket, source.endpoint))
        ticket, wait = self.ledger.transfer(source.ticket, source.endpoint, target.endpoint)
        self.assertFalse(wait)
        target.ticket = ticket
        return ticket

    def restart(self, old):
        # Re-read the ledger and create fresh backend and bridge objects on the same files.
        home = old.home
        home.reopen()
        home.chat.recover()
        home.ingress.recover()
        self.ledger = Ledger(self.path)
        new = Loopback(home, self.ledger, self.sent)
        new.ticket = self.ledger.restart(old.ticket, old.endpoint, new.endpoint)
        self.owners[new.bound.owner] = new.endpoint
        return new

    async def offer_ready(self, side, mid, digits):
        event = side.created(mid, digits)
        self.assertEqual(await side.receive(event), "accepted")
        return event, await side.home.finish(side.accepted)

    async def test_round_trip_fresh_start_reverse_replay_and_non_monotone_ids(self):
        a, b = self.a, self.b
        old_late = a.created("44004", "770000004", stamp=1900000000)
        old, tid = await self.offer_ready(a, "99111", "770000001")
        self.assertTrue(await a.deliver("991120123456"))
        self.assertEqual(a.home.chat.get(tid)["status"], "completed")
        a.home.service.add_memory("user_fact", "770000003", a.accepted["event_id"])
        self.assertEqual(self.counts(self)["input"], 0)
        self.switch(a, b)
        self.assertEqual(await b.receive(old), "previous_owner")
        self.assertEqual(await b.receive(old_late), "previous_owner")
        self.assertEqual(await b.receive(Event("50000", "770000005", None)), "unproven")
        self.assertEqual(
            await b.receive(b.created("50001", "770000006", "991120123456")), "foreign_reference"
        )
        self.assertFalse(self.providers.packets)
        self.assertEqual(owner_timeline.page(self.store, self.pid, self.desktop)["messages"], [])
        first = b.created("31", "770000002", stamp=1200000000)
        self.assertEqual(await b.receive(first), "accepted")
        self.assertEqual(await b.receive(first), "duplicate")
        dest = await self.finish(b.accepted)
        self.assertEqual(self.text(self.providers.packets[-1]["current"]), ["770000002"])
        self.assertFalse(self.providers.packets[-1]["dialogue"])
        self.assertEqual(self.providers.packets[-1]["person"], "700")
        self.assertTrue(await b.deliver("32"))
        self.assertEqual(self.chat.get(dest)["status"], "completed")
        self.assertEqual(
            self.text(owner_timeline.page(self.store, self.pid, self.desktop)["messages"]),
            ["770000002", "801"],
        )
        self.assertEqual(self.counts(self)["memory"], 0)
        self.assertEqual(self.counts(self.original)["memory"], 1)
        next_a = Loopback(self.original, self.ledger, self.sent)
        self.switch(b, next_a)
        self.assertEqual(await next_a.receive(first), "previous_owner")
        self.assertEqual(await next_a.receive(old), "previous_owner")
        self.assertEqual(await next_a.receive(next_a.created("22", "770000009", "31")), "foreign_reference")
        with self.assertRaisesRegex(RuntimeErrorBase, "stale_owner"):
            await a.receive(old)
        with self.assertRaisesRegex(RuntimeErrorBase, "stale_owner"):
            await b.deliver("33")
        await self.offer_ready(next_a, "11", "770000007")
        self.assertTrue(await next_a.deliver("12"))
        self.assertEqual(self.original.providers.packets[-1]["person"], "600")
        self.assertNotIn("770000002", self.text(self.original.providers.packets[-1]["dialogue"]))
        self.assertEqual([s[0] for s in self.sent], [1, 2, 3])
        self.assertEqual([self.counts(h)["input"] for h in (self.original, self)], [2, 1])
        self.assertEqual(self.ledger.report()["generation"], 3)
        for raw in (
            b"770000001",
            b"770000002",
            b"770000003",
            b"770000004",
            b"991120123456",
            a.ticket.nonce.encode(),
        ):
            self.assertNotIn(raw, self.path.read_bytes())

    async def test_late_input_withdrawal_and_outbound_recall_only_reach_origin(self):
        await self.offer_ready(self.a, "501", "88001")
        self.assertTrue(await self.a.deliver("502"))
        self.switch(self.a, self.b)
        await self.offer_ready(self.b, "503", "88002")
        self.assertTrue(await self.b.deliver("504"))
        before = self.counts(self)
        for mid, state in (("501", "transcript_withdrawn"), ("502", "withdrawn")):
            self.assertEqual(self.ledger.recall(self.b.ticket, self.b.endpoint, mid, self.owners), state)
            self.assertEqual(
                self.ledger.recall(self.b.ticket, self.b.endpoint, mid, self.owners), "duplicate"
            )
        self.assertEqual(self.counts(self), before)
        self.assertEqual(self.counts(self.original)["withdrawn"], 1)
        self.assertEqual(
            self.ledger.recall(self.b.ticket, self.b.endpoint, "555", self.owners), "unproven_recall"
        )
        self.switch(self.b, self.a)
        self.assertEqual(
            self.ledger.recall(self.a.ticket, self.a.endpoint, "503", self.owners), "transcript_withdrawn"
        )
        self.assertFalse(owner_timeline.page(self.store, self.pid, self.desktop)["messages"])
        self.assertEqual(self.counts(self)["withdrawn"], 1)

    async def test_partial_delivery_blocks_handoff_and_drain_only_sends_suffix(self):
        a, b = self.a, self.b
        a.home.providers.body = "88011。\n\n88012。"
        ev, tid = await self.offer_ready(a, "511", "88013")
        self.assertTrue(await a.deliver("512"))
        self.assertEqual(a.home.published(tid)["state"], "partial")
        counts = self.ledger.freeze(a.ticket, a.endpoint)
        self.assertEqual(counts["native_offer"], 1)
        self.assertEqual(counts["native_draft"], 1)
        ticket, blocked = self.ledger.transfer(a.ticket, a.endpoint, b.endpoint)
        self.assertIsNone(ticket)
        self.assertEqual(blocked, counts)
        self.assertEqual(self.ledger.report()["phase"], "frozen")
        with self.assertRaisesRegex(RuntimeErrorBase, "frozen"):
            await a.receive(ev)
        with self.assertRaisesRegex(RuntimeErrorBase, "frozen"):
            await a.deliver("513")
        self.assertTrue(await a.deliver("513", drain=True))
        self.assertEqual(a.home.chat.get(tid)["status"], "completed")
        self.switch(a, b)
        self.assertEqual([r[2] for r in self.sent], ["512", "513"])
        self.assertFalse(await b.deliver("514"))
        self.assertEqual(self.counts(self)["input"], 0)

    async def test_unknown_platform_result_keeps_frozen_owner_through_restart(self):
        await self.offer_ready(self.a, "521", "88021")
        self.assertFalse(await self.a.deliver(None))
        counts = self.ledger.freeze(self.a.ticket, self.a.endpoint)
        self.assertTrue({"delivery_halt", "dispatch", "native_draft", "native_offer"} <= counts.keys())
        new = self.restart(self.a)
        result, blocked = self.ledger.transfer(new.ticket, new.endpoint, self.b.endpoint)
        self.assertIsNone(result)
        self.assertTrue(blocked)
        self.assertIsNone(self.b.ticket)
        self.assertFalse(await new.deliver("522", drain=True))
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.ledger.report()["phase"], "frozen")
        self.assertEqual(self.ledger.report()["dispatch"], {"unknown": 1})

    async def test_lost_ack_file_can_only_settle_at_original_instance(self):
        _, tid = await self.offer_ready(self.a, "531", "88031")
        self.a.lose_ack = True
        with self.assertRaises(TimeoutError):
            await self.a.deliver("532")
        self.a.lose_ack = False
        self.assertTrue(self.a.native_ack_path.exists())
        self.assertIn("bridge_ack", self.ledger.freeze(self.a.ticket, self.a.endpoint))
        self.assertIsNone(self.ledger.transfer(self.a.ticket, self.a.endpoint, self.b.endpoint)[0])
        with self.assertRaises(RuntimeErrorBase):
            self.ledger.confirm_output(self.a.ticket, self.b.endpoint, self.b.home.queue, self.a.last_ack)
        new = self.restart(self.a)
        with self.assertRaisesRegex(RuntimeErrorBase, "stale_owner"):
            await self.a.flush_native_ack()
        await new.flush_native_ack()
        self.assertEqual(self.original.chat.get(tid)["status"], "completed")
        self.assertFalse(new.native_ack_path.exists())
        replay = self.ledger.confirm_output(new.ticket, new.endpoint, new.home.queue, new.last_ack)
        self.assertTrue(replay["already_applied"])
        self.switch(new, self.b)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.counts(self)["visible_fragments"], 0)

    async def test_crash_after_inbox_commit_recovers_by_lookup_no_replay(self):
        self.a.lose_admission = True
        event = self.a.created("541", "88041")
        self.assertEqual(await self.a.receive(event), "unconfirmed")
        self.assertEqual(self.counts(self.original)["input"], 1)
        counts = self.ledger.freeze(self.a.ticket, self.a.endpoint)
        self.assertTrue({"admission", "inbox", "buffer"} <= counts.keys())
        self.a.lose_admission = False
        await self.a.reconcile_inbox()
        self.a.settle_lost_admission(event.mid)
        self.assertEqual(self.a.journal.pending(), [])
        await self.original.finish(self.a.accepted)
        self.assertTrue(await self.a.deliver("542", drain=True))
        self.switch(self.a, self.b)
        self.assertEqual(await self.b.receive(event), "previous_owner")
        self.assertEqual(self.counts(self.original)["input"], 1)
        self.assertEqual(self.counts(self)["input"], 0)

    async def test_forged_duplicate_unverified_or_foreign_events_have_no_effect(self):
        a = self.a
        ev = a.created("551", "88051")
        for changed in (replace(ev, bot="777"), replace(ev, peer="789"), replace(ev, kind="group")):
            self.assertEqual(await a.receive(changed), "foreign")
        self.assertEqual(await a.receive(replace(ev, creation="1")), "unproven")
        self.assertEqual(await a.receive(ev), "held")
        unknown = Event("552", "88052", None)
        self.assertEqual(await a.receive(unknown), "unproven")
        with self.assertRaisesRegex(RuntimeErrorBase, "address_reused"):
            a.created("552", "88053")
        before = a.created("553", "88054")
        self.assertEqual(
            self.ledger.recall(a.ticket, a.endpoint, "553", self.owners), "withdrawn_before_intake"
        )
        self.assertEqual(await a.receive(before), "duplicate")
        self.assertFalse(self.sent)
        self.assertEqual(self.counts(self.original)["input"], 0)
        self.assertEqual(self.counts(self)["input"], 0)

    async def test_concurrent_receivers_have_one_reservation(self):
        ev = self.a.created("561", "88061")
        gate = Barrier(2)

        def reserve():
            gate.wait(timeout=10)
            return Ledger(self.path).reserve(self.a.ticket, self.a.endpoint, ev.mid, ev.creation)

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: reserve(), [1, 2]))
        self.assertCountEqual(results, ["reserved", "held"])
        with self.assertRaisesRegex(RuntimeErrorBase, "input_unconfirmed"):
            self.a.settle_lost_admission(ev.mid)
        self.assertIn("admission", self.ledger.freeze(self.a.ticket, self.a.endpoint))
        self.assertIsNone(self.ledger.transfer(self.a.ticket, self.a.endpoint, self.b.endpoint)[0])

    def test_two_switching_processes_and_stale_restart(self):
        a, b = self.a, self.b
        with self.assertRaisesRegex(RuntimeErrorBase, "freeze_required"):
            self.ledger.transfer(a.ticket, a.endpoint, b.endpoint)
        self.ledger.freeze(a.ticket, a.endpoint)
        gate = Barrier(2)

        def take():
            gate.wait(timeout=10)
            try:
                ticket, _ = Ledger(self.path).transfer(a.ticket, a.endpoint, b.endpoint)
                return ticket
            except RuntimeErrorBase as e:
                self.assertIn("stale_owner", str(e))
                return None

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(lambda _: take(), [1, 2]))
        self.assertEqual(sum(bool(t) for t in outcomes), 1)
        b.ticket = next(t for t in outcomes if t)
        with self.assertRaisesRegex(RuntimeErrorBase, "stale_owner"):
            self.ledger.restart(
                a.ticket, a.endpoint, Loopback(self.original, self.ledger, self.sent).endpoint
            )
        with self.assertRaises(FileExistsError):
            Ledger(self.path).bootstrap(a.endpoint)
        new = self.restart(b)
        self.assertEqual(new.ticket.generation, 2)
        with self.assertRaisesRegex(RuntimeErrorBase, "stale_owner"):
            b.created("571", "88071")

    async def test_issuer_rotation_and_process_restart_leave_delivery_exclusive(self):
        a = self.a
        ev, tid = await self.offer_ready(a, "581", "88081")
        new = self.restart(a)
        self.assertEqual(await new.receive(ev), "duplicate")
        with self.assertRaisesRegex(RuntimeErrorBase, "stale_owner"):
            await a.deliver("582")
        self.assertTrue(await new.deliver("582"))
        self.assertEqual(self.original.chat.get(tid)["status"], "completed")
        self.assertFalse(await new.deliver("583"))
        self.assertEqual(len(self.sent), 1)
        self.switch(new, self.b)

    async def test_registered_platform_id_conflict_never_auto_replays_a_send(self):
        await self.offer_ready(self.a, "591", "88091")
        with self.assertRaisesRegex(RuntimeErrorBase, "address_reused"):
            await self.a.deliver("591")
        self.assertIn("bridge_ack", self.ledger.freeze(self.a.ticket, self.a.endpoint))
        self.assertEqual(len(self.sent), 1)
        self.assertIsNone(self.ledger.transfer(self.a.ticket, self.a.endpoint, self.b.endpoint)[0])
        self.assertFalse(self.providers.packets)

    def test_shared_routes_halt_and_wrong_registration_refuse_activation(self):
        self.ledger.freeze(self.a.ticket, self.a.endpoint)
        manifest = self.paths.home / "private/qq-ordinary-routes.json"
        atomic_json(manifest, {"routes": [{}]})
        ticket, blocked = self.ledger.transfer(self.a.ticket, self.a.endpoint, self.b.endpoint)
        self.assertIsNone(ticket)
        self.assertIn("target_shared_routes", blocked)
        self.privacy(self.qq, False)
        with self.assertRaisesRegex(RuntimeErrorBase, "consent_required"):
            self.ledger.transfer(self.a.ticket, self.a.endpoint, self.b.endpoint)
        self.assertEqual(self.ledger.report()["phase"], "frozen")

    def test_isolation_checks_and_pending_target_prevent_transfer(self):
        self.ledger.freeze(self.a.ticket, self.a.endpoint)
        with self.assertRaisesRegex(RuntimeErrorBase, "isolation_required"):
            self.ledger.transfer(self.a.ticket, self.a.endpoint, self.a.endpoint)
        self.send("qq", "88101")
        result, blocked = self.ledger.transfer(self.a.ticket, self.a.endpoint, self.b.endpoint)
        self.assertIsNone(result)
        self.assertIn("target_buffer", blocked)
        self.assertEqual(self.ledger.report()["generation"], 1)

    async def test_bridge_preflight_never_reaches_the_mock_platform(self):
        await self.offer_ready(self.a, "601", "88111")
        with patch("persona_runtime.channels.qq.qq_bridge.assert_transport", side_effect=RuntimeErrorBase("88112")):
            self.assertFalse(await self.a.deliver("602"))
        self.assertFalse(self.sent)
        self.assertEqual(self.ledger.report()["dispatch"], {"before_transport": 1})
        counts = self.ledger.freeze(self.a.ticket, self.a.endpoint)
        self.assertIn("before_transport", counts)
        self.assertNotIn("dispatch", counts)
        self.assertIsNone(self.ledger.transfer(self.a.ticket, self.a.endpoint, self.b.endpoint)[0])

    async def test_sender_may_only_begin_once_and_cannot_switch_in_flight(self):
        await self.offer_ready(self.a, "611", "88121")
        a = self.a
        presenter = a.sender["generation"]
        offer = self.ledger.offer(a.ticket, a.endpoint, a.home.queue, presenter)
        self.ledger.begin_send(a.ticket, a.endpoint, offer)
        with self.assertRaisesRegex(RuntimeErrorBase, "send_not_owned"):
            self.ledger.begin_send(a.ticket, a.endpoint, offer)
        self.assertEqual(
            self.ledger.offer(a.ticket, a.endpoint, a.home.queue, presenter)["state"], "unsettled"
        )
        self.assertIn("dispatch", self.ledger.freeze(a.ticket, a.endpoint))
        self.assertIsNone(self.ledger.transfer(a.ticket, a.endpoint, self.b.endpoint)[0])
        ack = {k: offer[k] for k in ("id", "utterance_id", "body_hash", "lease_id")}
        ack.update(state="presented", presenter=presenter, platform_message_id="612")
        self.sent.append((a.ticket.generation, a.bound.owner, "612", offer["id"]))
        self.ledger.confirm_output(a.ticket, a.endpoint, a.home.queue, ack)
        with self.assertRaisesRegex(RuntimeErrorBase, "receipt_conflict"):
            self.ledger.confirm_output(
                a.ticket, a.endpoint, a.home.queue, ack | {"platform_message_id": "613"}
            )
        self.switch(a, self.b)
        with self.assertRaisesRegex(RuntimeErrorBase, "stale_owner"):
            self.ledger.confirm_output(a.ticket, a.endpoint, a.home.queue, ack)
        self.assertEqual(self.counts(self)["visible_fragments"], 0)

    async def test_model_inflight_and_unpublished_output_both_block_transfer(self):
        a = self.a
        self.assertEqual(await a.receive(a.created("621", "88131")), "accepted")
        start, release = asyncio.Event(), asyncio.Event()
        a.home.providers.pending = start, release
        tid = a.home.seal(a.accepted)
        try:
            await asyncio.wait_for(start.wait(), timeout=16)
            blocked = self.ledger.freeze(a.ticket, a.endpoint)
            self.assertIn("writer", blocked)
            self.assertIsNone(self.ledger.transfer(a.ticket, a.endpoint, self.b.endpoint)[0])
        finally:
            release.set()
            await a.home.chat.wait()
        pending = self.ledger.freeze(a.ticket, a.endpoint)
        self.assertNotIn("writer", pending)
        self.assertIn("native_draft", pending)
        self.assertEqual(a.home.published(tid)["state"], "pending")
        self.assertTrue(await a.deliver("622", drain=True))
        self.switch(a, self.b)
        self.assertFalse(self.providers.packets)

    async def test_restart_between_reservation_and_admission_fences_old_call(self):
        from persona_runtime.channels.qq.qq_bridge import allowed_message

        a = self.a
        created = a.created("631", "88141")
        self.ledger.reserve(a.ticket, a.endpoint, created.mid, created.creation)
        payload = allowed_message(created.envelope(), a.config.load()) | {"persona_id": a.home.pid}
        new = self.restart(a)
        with self.assertRaisesRegex(RuntimeErrorBase, "stale_owner"):
            self.ledger.admit(a.ticket, a.endpoint, a.home.ingress, payload)
        self.assertEqual(self.counts(self.original)["input"], 0)
        self.assertIn("admission", self.ledger.freeze(new.ticket, new.endpoint))
        with self.assertRaisesRegex(RuntimeErrorBase, "input_unconfirmed"):
            new.settle_lost_admission(created.mid)
        self.assertIsNone(self.ledger.transfer(new.ticket, new.endpoint, self.b.endpoint)[0])

    def test_pending_scheduled_notice_legacy_queue_and_halt_are_counted(self):
        from persona_runtime.foundation.models import LOCAL_USER_ID, timestamp

        a = self.a
        pid = a.home.pid
        with a.home.store.connection(write=True) as db:
            db.execute(
                "INSERT INTO proactive_rules VALUES(?,?,?,1,'{}',?)", ("641", "642", pid, timestamp())
            )
            db.execute(
                """INSERT INTO proactive_occurrences VALUES(?,?,?,?,?,?,1,2,
                       'queued',NULL,NULL,'{}',1)""",
                (
                    "643",
                    "642",
                    "641",
                    pid,
                    LOCAL_USER_ID,
                    json.dumps({"channel": "qq", "bot": "456", "peer": "123"}),
                ),
            )
            db.execute(
                """INSERT INTO reply_delivery_streams VALUES(?,?,?,'qq',?,'blocked',1,
                       'uncertain',NULL,?,?)""",
                (
                    "644",
                    pid,
                    LOCAL_USER_ID,
                    json.dumps({"bot": "456", "sender": "123"}),
                    timestamp(),
                    timestamp(),
                ),
            )
        a.halt_delivery(None, "uncertain", "645")
        a.receipts.mkdir(exist_ok=True, parents=True)
        atomic_json(a.receipts / "646.json", {"kind": "claim"})
        self.assertEqual(
            self.ledger.freeze(a.ticket, a.endpoint),
            {"legacy_stream": 1, "legacy_ack": 1, "notification": 1, "delivery_halt": 1},
        )
        self.assertIsNone(self.ledger.transfer(a.ticket, a.endpoint, self.b.endpoint)[0])
        self.assertFalse(self.sent)

    def test_unrelated_local_desktop_work_does_not_block_private_route(self):
        self.send("desktop", "88151")
        self.switch(self.a, self.b)
        self.assertEqual(self.ledger.report()["generation"], 2)
        self.assertEqual(
            self.text(owner_timeline.page(self.store, self.pid, self.desktop)["messages"]), ["88151"]
        )
