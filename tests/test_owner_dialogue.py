"""P2 private owner dialogue tests. Numeric fixtures and in-process transports only."""

import asyncio
import sqlite3
import tempfile
import unittest
from copy import deepcopy
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from persona_runtime.persistence import chat_record_store
from persona_runtime.dialogue import conversation_actions
from persona_runtime.characters.disposition import decision_sources
from persona_runtime.dialogue import dialogue_continuity
from persona_runtime.dialogue.sessions import owner_dialogue, owner_window
from persona_runtime.dialogue.replies import reply_presentation
from persona_runtime.characters import role_authority
from persona_runtime.dialogue.sessions import session_privacy, sessions
from persona_runtime.dialogue.replies import writer_history
from persona_runtime.persistence.archive import fingerprint
from persona_runtime.dialogue.chat import ChatEngine
from persona_runtime.foundation.config import ConfigStore, atomic_json
from persona_runtime.learning.expression_utterance_publication import SpeechPublication
from persona_runtime.dialogue.ingress import IngressService
from persona_runtime.memory.memory_recall import MemoryRecall
from persona_runtime.foundation.models import PersonaSpec, RuntimeErrorBase, identifier
from persona_runtime.foundation.paths import RuntimePaths
from persona_runtime.channels.qq.qq_native_reply import FULL_LOCAL_FILE, QQNativeDelivery
from persona_runtime.dialogue.service import RuntimeService
from persona_runtime.persistence.storage import Store
from persona_runtime.persistence.transcript import TranscriptService
from persona_runtime.dialogue.turn_input import speaking_members


class NumericProvider:
    """Records only calls to this local fixture. No transport or model client."""

    version = "3"
    audience = "owner"
    research = True
    requires_reviewed_role = True
    selection = "current"
    body = "801"

    def __init__(self):
        self.retrieval_spec = {"phases": {}}
        self.calls = []
        self.packets = []
        self.pending = None

    async def choose(self, node, attempt, state, choices):
        self.calls.append((node, state))
        answer = {
            "J1": "batch",
            "J2.action": "respond",
            "J2.stance": "neutral",
            "J2.task": "closed",
            "J3": self.selection,
            "J6.mode": "chat",
            "J6.ending": "stop",
        }[node]
        return answer, {}

    async def reply(self, attempt, packet):
        self.packets.append(packet)
        if self.pending:
            started, release = self.pending
            self.pending = None
            started.set()
            await release.wait()
        role = packet.get("_reviewed_role")
        usage = (
            {"writer_identity": role.identity_receipt, "request_sha256": fingerprint(attempt)}
            if role
            else {}
        )
        return self.body, usage


class PairFixture(unittest.IsolatedAsyncioTestCase):
    router = ("https://example.invalid/v1", "jev-1.14")

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.paths = RuntimePaths(Path(temp.name))
        self.config = ConfigStore(self.paths)
        self.config.initialize()
        self.store = Store(self.paths)
        self.store.initialize()
        self.service = RuntimeService(self.store)
        self.pid = self.service.create_persona(PersonaSpec(1, "700", "701", [], "703", [], ""))["id"]
        self.service.use_persona(self.pid)
        self.config.update(
            {
                "model": {
                    "base_url": "https://api.deepseek.com",
                    "name": "deepseek-v4-pro",
                    "api_key": "702",
                },
                "qq_backend": "snowluma",
                "bot_qq": "456",
                "owner_qq": "123",
            }
        )
        args = (self.store, self.config, "jev", *self.router, "706")
        preview = session_privacy.connection(*args)
        session_privacy.connection(*args, confirm=preview["confirmation"])
        cfg = self.config.load()
        cfg["runtime"]["qq_persona_id"] = self.pid
        atomic_json(self.config.file, cfg)
        self.providers = NumericProvider()
        self.clock = 100.0
        self.reopen()
        self.desktop = self.chat.session()["session_id"]
        with self.store.connection(write=True) as db:
            self.qq = sessions.select(db, self.pid, "qq", origin={"bot": "456", "sender": "123"})
        self.marker = {
            "state": "ready",
            "scope": "bound_private_only",
            "allow_pro_only": False,
            "knowledge_sync": False,
            "web_lookup": False,
            "instance": cfg["instance_id"],
            "persona": self.pid,
            "bot": "456",
            "peer": "123",
            "session": self.qq,
            "audience": "owner",
        }
        atomic_json(self.paths.home / FULL_LOCAL_FILE, self.marker)
        atomic_json(
            self.paths.home / "private/qq-native-reply.json",
            {k: self.marker[k] for k in ("instance", "persona", "bot", "peer")},
        )
        registration = role_authority.registration_path(
            self.config, {"persona": self.pid, "session": self.qq}
        )
        spec = {
            "version": 1,
            "scope": [cfg["instance_id"], self.pid, self.qq, "456", "123"],
            "bundle": self.providers.version,
            "audience": "owner",
            "shared": role_authority.digest("701"),
            "audience_text": role_authority.digest("703"),
        }
        atomic_json(registration, {"spec": spec, "digest": fingerprint(spec)})
        self.api = TranscriptService(self.store)
        self.privacy(self.desktop, True)
        self.privacy(self.qq, True)
        self.initial_op = identifier()
        self.link(op=self.initial_op)
        self.addCleanup(self.check_integrity)

    def check_integrity(self):
        with self.store.connection() as db:
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())
            self.assertEqual(chat_record_store.integrity(db)["unresolved"], 0)

    def privacy(self, sid, enabled):
        state = session_privacy.status(self.store, self.config, self.pid, sid)
        return session_privacy.update(
            self.store,
            self.config,
            self.pid,
            sid,
            enabled,
            state["revision"],
            state["recipient_hash"],
            identifier(),
            state["protocol"],
        )

    def link(self, enabled=True, *, revision=0, op=None, desktop=None, qq=None):
        return owner_dialogue.configure(
            self.store,
            self.config,
            self.pid,
            desktop or self.desktop,
            qq or self.qq,
            enabled,
            revision,
            op or identifier(),
        )

    def reopen(self):
        self.chat = ChatEngine(self.store, self.config, private_chat_providers=self.providers)
        self.ingress = IngressService(self.chat, monotonic=lambda: self.clock)
        self.out = SpeechPublication(self.chat.expression.outlet)
        self.queue = QQNativeDelivery(self.store, self.config, self.out)

    def payload(self, channel, token, **changes):
        value = {
            "channel": channel,
            "text": token,
            "request_id": identifier(),
            "persona_id": self.pid,
            "session_id": self.qq if channel == "qq" else self.desktop,
        }
        if channel == "qq":
            value.update(
                bot="456", sender="123", platform_message_id=identifier(), platform_time="1700000000"
            )
        return value | changes

    def send(self, channel, token, **changes):
        return self.ingress.accept(self.payload(channel, token, **changes))

    def seal(self, receipt, action="seal"):
        batch = self.ingress.get(receipt["batch_id"])
        if not batch["turn_id"]:
            batch = self.ingress.action(
                batch["id"],
                action,
                batch["revision"],
                identifier(),
                self.pid,
                self.desktop if action == "confirm" else None,
            )
        return batch["turn_id"]

    async def finish(self, receipt, action="seal"):
        tid = self.seal(receipt, action)
        self.assertIsNotNone(tid)
        await self.chat.wait()
        turn = self.chat.get(tid)
        self.assertIsNone(turn["error_code"], (tid, turn["status"], turn["error_code"]))
        self.assertEqual(turn["status"], "running")
        return tid

    def select_turn(self, db, tid):
        return dict(db.execute("SELECT * FROM turns WHERE id=?", (tid,)).fetchone())

    def published(self, tid):
        with self.store.connection() as db:
            return dict(
                db.execute(
                    """SELECT p.*,u.id AS uid,u.session_id FROM expression_speech_publications p
                JOIN expression_speech_units u ON u.id=p.utterance_id WHERE u.turn_id=? AND u.phase='main'""",
                    (tid,),
                ).fetchone()
            )

    def desktop_offer(self, tid):
        p = self.published(tid)
        rid = identifier()
        return self.out.offer(
            self.pid, self.desktop, p["uid"], p["id"], p["revision"], 0, "webview-v2." + rid
        ) | {"ack_id": rid}

    def desktop_ack(self, tid, offer, state="presented"):
        p = self.published(tid)
        self.out.acknowledge(
            self.pid,
            self.desktop,
            p["uid"],
            offer["id"],
            offer["lease_id"],
            "webview-v2." + offer["ack_id"],
            offer["ack_id"],
            offer["body_hash"],
            state,
            webview=True,
            publication_id=p["id"],
            revision=p["revision"],
            ordinal=0,
        )

    def qq_ack(self, offer, state="presented", mid="822"):
        proof = {k: offer[k] for k in ("utterance_id", "id", "lease_id", "body_hash")}
        if state == "presented":
            proof["platform_message_id"] = mid
        proof.update(presenter="875", state=state)
        self.queue.result(proof)
        return proof

    def present(self, tid):
        p = self.published(tid)
        if p["session_id"] == self.desktop:
            offer = self.desktop_offer(tid)
            self.assertEqual(offer["state"], "offered")
            self.desktop_ack(tid, offer)
        else:
            offer = self.queue.next("875")
            if offer["state"] == "waiting":
                # Advance only the native queue's one-second inter-message clock.
                class Later(datetime):
                    @classmethod
                    def now(cls, tz=None):
                        return datetime.now(tz) + timedelta(seconds=2)

                with patch("persona_runtime.channels.qq.qq_native_reply.datetime", Later):
                    offer = self.queue.next("875")
            self.assertEqual(offer["state"], "offered")
            self.qq_ack(offer, mid=identifier())
        self.assertEqual(self.chat.get(tid)["status"], "completed")

    @staticmethod
    def text(rows):
        return [row["text"] for row in rows]


class Switching(PairFixture):
    async def test_new_window_followup_before_first_joint_delivery(self):
        self.send("qq", "70101")
        old = await self.finish(self.send("desktop", "70102"))
        new = await self.finish(self.send("desktop", "70103"))
        self.assertEqual(self.published(old)["reason"], owner_dialogue.CONTINUED)
        self.assertEqual(self.text(self.providers.packets[-1]["current"]), ["70101", "70102", "70103"])
        self.present(new)
        self.assertEqual(self.queue.next("875")["state"], "empty")

    async def test_qq_to_v1_desktop_reads_unsealed_original(self):
        old = self.send("qq", "70111")
        result = await self.chat.submit("desktop", "70112", identifier(), self.desktop, persona_id=self.pid)
        await self.chat.wait()
        self.assertEqual(self.ingress.get(old["batch_id"])["seal_reason"], owner_dialogue.CONTINUED)
        self.assertEqual(self.text(self.providers.packets[-1]["current"]), ["70111", "70112"])
        self.assertEqual(self.queue.next("875")["state"], "empty")
        self.present(result["id"])

    async def test_platform_replay_on_a_different_request_does_not_duplicate(self):
        a = self.send("qq", "70121", platform_message_id="70120")
        b = self.send("desktop", "70122")
        with self.assertRaisesRegex(RuntimeErrorBase, "submission_conflict"):
            self.send("qq", "70121", platform_message_id="70120")
        tid = await self.finish(b)
        self.assertEqual(
            [m["id"] for m in self.providers.packets[-1]["current"]], [a["event_id"], b["event_id"]]
        )
        self.present(tid)
        with self.store.connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM owner_dialogue_members").fetchone()[0], 2)

    async def test_overlapping_arrivals_follow_the_actual_archive_commit_order(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier

        start = Barrier(2)

        def receive():
            start.wait(timeout=10)
            return self.send("qq", "70001")

        with ThreadPoolExecutor(max_workers=1) as pool:
            qq = pool.submit(receive)
            start.wait(timeout=10)
            desktop = self.send("desktop", "70002")
            received = {r["event_id"]: r for r in (desktop, qq.result(timeout=20))}
        with self.store.connection() as db:
            ordered = [
                r[0]
                for r in db.execute("SELECT event_id FROM chatlog.messages WHERE role='user' ORDER BY seq")
            ]
        self.assertEqual(set(ordered), set(received))
        self.assertEqual(
            self.ingress.get(received[ordered[0]]["batch_id"])["seal_reason"], owner_dialogue.CONTINUED
        )
        tid = await self.finish(received[ordered[1]])
        self.assertEqual(len(self.providers.packets), 1)
        self.assertEqual([m["id"] for m in self.providers.packets[0]["current"]], ordered)
        self.assertEqual(
            self.published(tid)["session_id"],
            self.desktop if ordered[-1] == desktop["event_id"] else self.qq,
        )
        self.present(tid)

    async def test_adjacent_unclaimed_batches_move_together_on_switch(self):
        first = await self.finish(self.send("qq", "70011"))
        pending = self.send("qq", "70012")
        dest = await self.finish(self.send("desktop", "70013"))
        self.assertEqual(self.chat.get(first)["error_code"], owner_dialogue.CONTINUED)
        self.assertEqual(self.ingress.get(pending["batch_id"])["seal_reason"], owner_dialogue.CONTINUED)
        self.assertEqual(self.text(self.providers.packets[-1]["current"]), ["70011", "70012", "70013"])
        self.assertFalse(self.providers.packets[-1]["dialogue"])
        self.assertEqual(self.queue.next("875")["state"], "empty")
        self.present(dest)

    async def test_qq_collecting_to_desktop_before_turn_without_copy(self):
        payload = self.payload("qq", "711")
        one = self.ingress.accept(payload)
        self.assertIsNone(one["turn_id"])
        two = self.send("desktop", "712")
        self.assertEqual(self.ingress.accept(payload)["event_id"], one["event_id"])
        self.assertEqual(self.ingress.get(one["batch_id"])["seal_reason"], owner_dialogue.CONTINUED)
        tid = await self.finish(two)
        self.assertEqual(len(self.providers.packets), 1)
        packet = self.providers.packets[0]
        self.assertEqual(self.text(packet["current"]), ["711", "712"])
        self.assertEqual(self.text(packet["targets"]), ["711", "712"])
        self.assertEqual(self.text(self.providers.calls[0][1]["current"]), ["711", "712"])
        self.assertEqual(packet["current"][0]["message_origin"]["time_source"], "platform")
        self.assertNotEqual(*[r["message_origin"]["sender"] for r in packet["current"]])
        self.assertEqual(self.queue.next("875")["state"], "empty")
        self.present(tid)
        with self.store.connection() as db:
            rows = db.execute(
                "SELECT event_id,channel,turn_id FROM chatlog.messages WHERE role='user' ORDER BY seq"
            )
            self.assertEqual(
                [tuple(row) for row in rows],
                [(one["event_id"], "qq", None), (two["event_id"], "desktop", tid)],
            )
            self.assertEqual(db.execute("SELECT count(*) FROM turns").fetchone()[0], 1)
        self.assertFalse(
            self.api.read(self.pid, self.desktop, message_id="event:" + one["event_id"])["messages"]
        )

    async def test_desktop_to_qq_combines_real_groups_and_rechecks_clocks(self):
        one = self.send("desktop", "721")
        self.send("desktop", "722")
        two = self.send("qq", "723")
        tid = await self.finish(two)
        packet = self.providers.packets[-1]
        self.assertEqual(self.text(packet["current"]), ["721", "722", "723"])
        with self.store.connection() as db:
            turn, base, material = self.chat.private_reply.ordinary._snapshot(db, tid)
            self.assertEqual(material["current"][0], one["event_id"])
            with patch.object(reply_presentation.three_way_route, "checked", return_value=[]):
                witness = reply_presentation.capture(db, turn, base, material)
            self.assertEqual(len(witness["inputs"]), 3)
            self.assertEqual(witness["witnesses"][0]["event"], one["event_id"])
            self.assertEqual(self.text(speaking_members(db, turn)), ["721", "722", "723"])
            self.assertEqual(self.text(chat_record_store.turn_inputs(db, turn)), ["723"])
        self.assertEqual(packet["_history_sources"][one["event_id"]]["source"]["session_id"], self.desktop)
        self.present(tid)
        self.assertEqual(self.queue.next("875")["state"], "empty")

    async def test_three_switches_and_v1_desktop_preserve_original_order(self):
        a = self.send("desktop", "731")
        b = self.send("qq", "732")
        c = self.send("desktop", "733")
        d = self.send("qq", "734")
        tid = await self.finish(d)
        self.assertEqual(
            [r["id"] for r in self.providers.packets[-1]["current"]], [r["event_id"] for r in (a, b, c, d)]
        )
        self.present(tid)
        result = await self.chat.submit("desktop", "735", identifier(), self.desktop, persona_id=self.pid)
        await self.chat.wait()
        self.assertEqual(
            self.text(self.providers.packets[-1]["dialogue"]), ["731", "732", "733", "734", "801"]
        )
        self.present(result["id"])

    async def test_pending_registered_draft_kept_but_never_projected_as_spoken(self):
        old = await self.finish(self.send("desktop", "741"))
        draft = self.published(old)
        self.providers.body = "804"
        dest = await self.finish(self.send("qq", "742"))
        self.assertEqual(self.chat.get(old)["error_code"], owner_dialogue.CONTINUED)
        self.assertEqual(self.published(old)["body"], draft["body"])
        self.assertEqual(self.desktop_offer(old)["state"], "stopped")
        self.assertEqual(self.text(self.providers.packets[-1]["current"]), ["741", "742"])
        self.assertEqual(self.providers.packets[-1]["dialogue"], [])
        self.present(dest)
        follow = await self.finish(self.send("desktop", "743"))
        self.assertEqual(self.text(self.providers.packets[-1]["dialogue"]), ["741", "742", "804"])
        self.present(follow)
        count = len(self.providers.packets)
        await self.chat.retry(old)
        self.assertEqual(len(self.providers.packets), count)

    async def test_queued_v1_desktop_to_qq(self):
        old = await self.chat.submit("desktop", "751", identifier(), self.desktop, persona_id=self.pid)
        dest = await self.finish(self.send("qq", "752"))
        self.assertEqual(self.chat.get(old["id"])["error_code"], owner_dialogue.CONTINUED)
        self.assertEqual(len(self.providers.packets), 1)
        self.assertEqual(self.text(self.providers.packets[-1]["current"]), ["751", "752"])
        self.present(dest)

    async def test_late_writer_keeps_receipt_but_loses_answer_right(self):
        start, release = asyncio.Event(), asyncio.Event()
        self.providers.pending = start, release
        old = self.seal(self.send("qq", "761"))
        try:
            await asyncio.wait_for(start.wait(), 10)
            new = self.send("desktop", "762")
        finally:
            release.set()
        dest = await self.finish(new)
        self.assertEqual(self.queue.next("875")["state"], "empty")
        self.assertEqual(self.chat.get(old)["error_code"], owner_dialogue.CONTINUED)
        self.assertEqual(self.text(self.providers.packets[-1]["current"]), ["761", "762"])
        with self.store.connection() as db:
            self.assertEqual(
                db.execute("SELECT state FROM private_reply_attempts WHERE turn_id=?", (old,)).fetchone()[
                    0
                ],
                "received",
            )
            self.assertFalse(
                db.execute("SELECT 1 FROM expression_speech_units WHERE turn_id=?", (old,)).fetchone()
            )
        self.present(dest)


class DeliveryBoundaries(PairFixture):
    async def test_released_webview_lease_is_still_a_delivery_boundary(self):
        first = await self.finish(self.send("desktop", "80021"))
        offered = self.desktop_offer(first)
        self.desktop_ack(first, offered, state="not_presented")
        self.assertEqual(self.published(first)["state"], "pending")
        dest = await self.finish(self.send("qq", "80022"))
        self.assertEqual(self.text(self.providers.packets[-1]["current"]), ["80022"])
        self.assertEqual(self.text(self.providers.packets[-1]["dialogue"]), ["80021"])
        self.assertEqual(self.published(first)["state"], "pending")
        self.present(first)
        self.present(dest)

    async def test_qq_claim_or_desktop_handoff_can_win_but_never_both(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier

        first = await self.finish(self.send("qq", "80031"))
        race = Barrier(2)

        def claim():
            race.wait(timeout=10)
            return self.queue.next("875")

        with ThreadPoolExecutor(max_workers=1) as pool:
            job = pool.submit(claim)
            race.wait(timeout=10)
            latest = self.send("desktop", "80032")
            taken = job.result(timeout=20)
        continued = self.chat.get(first)["error_code"] == owner_dialogue.CONTINUED
        self.assertNotEqual(continued, "body" in taken)
        if "body" in taken:
            self.qq_ack(taken)
        tid = await self.finish(latest)
        self.assertEqual(
            self.text(self.providers.packets[-1]["current"]), ["80031", "80032"] if continued else ["80032"]
        )
        self.assertEqual(self.queue.next("875")["state"], "empty")
        self.present(tid)

    async def test_idle_and_restart_leave_only_paired_desktop_open(self):
        self.present(await self.finish(self.send("desktop", "80001")))
        lifecycle = sessions.SessionService(self.store, monotonic=lambda: self.clock)
        lifecycle.tick()
        self.clock += sessions.IDLE_SECONDS + 5
        self.assertEqual(lifecycle.tick(), [])
        self.assertEqual(lifecycle.current(self.pid)["session_id"], self.desktop)
        self.reopen()
        self.chat.recover()
        self.ingress.recover()
        tid = await self.finish(self.send("qq", "80002"))
        self.assertEqual(self.text(self.providers.packets[-1]["dialogue"]), ["80001", "801"])
        self.present(tid)
        self.link(False, revision=1)
        self.assertEqual(lifecycle.tick(_session_ids={self.desktop})[0]["state"], "sealed")

    async def test_manual_seal_never_authorizes_a_different_session(self):
        lifecycle = sessions.SessionService(self.store)
        policy = lifecycle.current(self.pid)
        result = lifecycle.seal(self.desktop, self.pid, policy["revision"], identifier())
        self.assertEqual(result["state"], "sealed")
        other = self.chat.session()["session_id"]
        self.assertNotEqual(other, self.desktop)
        with self.assertRaisesRegex(RuntimeErrorBase, "owner_dialogue_binding_changed"):
            self.send("qq", "80003")
        self.assertEqual(owner_dialogue.status(self.store, self.config, self.pid)["desktop"], self.desktop)

    async def test_late_manual_confirmation_does_not_enter_the_earlier_snapshot(self):
        pol = self.ingress.current_policy(self.pid, "desktop")
        self.ingress.update_policy(
            self.pid, "desktop", "natural_batch", pol["id"], identifier(), manual_confirmation=True
        )
        held = self.send("desktop", "80011")
        target = self.send("qq", "80012")
        original = await self.finish(held, action="confirm")
        self.present(original)
        tid = await self.finish(target)
        self.assertEqual(self.text(self.providers.packets[-1]["current"]), ["80012"])
        self.assertFalse(self.providers.packets[-1]["dialogue"])
        self.present(tid)
        follow = await self.finish(self.send("qq", "80013"))
        self.assertEqual(
            self.text(self.providers.packets[-1]["dialogue"]), ["80011", "80012", "801", "801"]
        )
        self.present(follow)

    async def test_competing_claim_and_handoff_have_one_winner(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier

        first = await self.finish(self.send("desktop", "8011"))
        race = Barrier(2)

        def claim():
            race.wait(timeout=5)
            return self.desktop_offer(first)

        with ThreadPoolExecutor(max_workers=1) as pool:
            job = pool.submit(claim)
            race.wait(timeout=5)
            next_input = self.send("qq", "8012")
            taken = job.result(timeout=15)
        handed_over = self.chat.get(first)["error_code"] == owner_dialogue.CONTINUED
        self.assertNotEqual(handed_over, "body" in taken)
        if "body" in taken:
            self.desktop_ack(first, taken)
        tid = await self.finish(next_input)
        self.assertEqual(
            self.text(self.providers.packets[-1]["current"]), ["8011", "8012"] if handed_over else ["8012"]
        )
        self.present(tid)

    async def test_restart_after_loss_of_first_qq_offer_does_not_duplicate(self):
        first = await self.finish(self.send("qq", "8013"))
        offer = self.queue.next("875")
        self.assertEqual(offer["state"], "offered")
        self.assertIn("body", offer)
        self.reopen()
        self.chat.recover()
        self.ingress.recover()
        self.assertEqual(self.queue.next("875")["state"], "unsettled")
        second = await self.finish(self.send("desktop", "8014"))
        self.assertEqual(self.text(self.providers.packets[-1]["current"]), ["8014"])
        self.assertEqual(self.text(self.providers.packets[-1]["dialogue"]), ["8013"])
        self.assertNotEqual(self.chat.get(first)["error_code"], owner_dialogue.CONTINUED)
        self.present(second)

    async def test_qq_offer_wins_and_late_ack_cannot_enter_frozen_read(self):
        one = await self.finish(self.send("qq", "811"))
        offer = self.queue.next("875")
        self.assertEqual(offer["state"], "offered")
        two = self.send("desktop", "812")
        proof = self.qq_ack(offer)
        self.assertTrue(self.queue.result(proof)["already_applied"])
        tid = await self.finish(two)
        packet = self.providers.packets[-1]
        self.assertEqual(self.text(packet["current"]), ["812"])
        self.assertEqual(self.text(packet["dialogue"]), ["811"])
        self.assertEqual(self.chat.get(one)["status"], "completed")
        self.present(tid)
        follow = await self.finish(self.send("desktop", "813"))
        self.assertEqual(self.text(self.providers.packets[-1]["dialogue"]), ["811", "801", "812", "801"])
        self.present(follow)

    async def test_qq_partial_unknown_never_repeats_or_exposes_draft(self):
        self.providers.body = "881。\n\n882。"
        first = await self.finish(self.send("qq", "821"))
        offered = self.queue.next("875")
        self.qq_ack(offered)
        self.assertEqual(self.published(first)["state"], "partial")
        self.providers.body = "883"
        next_turn = await self.finish(self.send("desktop", "822"))
        self.assertEqual(self.text(self.providers.packets[-1]["dialogue"]), ["821"])
        self.assertEqual(self.text(self.providers.packets[-1]["current"]), ["822"])
        self.present(next_turn)
        with self.store.connection() as db:
            self.assertEqual(
                db.execute(
                    "SELECT count(*) FROM expression_speech_visible v JOIN expression_speech_units u ON u.id=v.utterance_id WHERE u.turn_id=?",
                    (first,),
                ).fetchone()[0],
                1,
            )
        self.assertEqual(self.published(first)["state"], "partial")

    async def test_unknown_remains_owned_after_recovery(self):
        tid = await self.finish(self.send("qq", "831"))
        offer = self.queue.next("875")
        self.qq_ack(offer, "unknown")
        self.reopen()
        self.chat.recover()
        self.ingress.recover()
        self.assertEqual(self.queue.next("875")["state"], "unsettled")
        next_turn = await self.finish(self.send("desktop", "832"))
        self.assertEqual(self.text(self.providers.packets[-1]["current"]), ["832"])
        self.assertEqual(self.text(self.providers.packets[-1]["dialogue"]), ["831"])
        self.present(next_turn)
        self.assertEqual(self.queue.next("875")["state"], "unsettled")
        self.assertEqual(self.published(tid)["reason"], "qq_delivery_unknown")

    async def test_pending_qq_is_retired_even_if_a_consumer_already_saw_the_queue(self):
        old = await self.finish(self.send("qq", "841"))
        p = self.published(old)
        follow = self.send("desktop", "842")
        stale = self.out.offer(
            self.pid,
            self.qq,
            p["uid"],
            p["id"],
            p["revision"],
            0,
            "875",
            qq_origin={"bot": "456", "sender": "123"},
        )
        self.assertFalse(stale["new_offer"])
        self.assertNotIn("body", stale)
        self.assertEqual(self.queue.next("875")["state"], "empty")
        new = await self.finish(follow)
        self.present(new)
        self.reopen()
        self.chat.recover()
        self.ingress.recover()
        self.ingress.schedule_committed()
        await self.chat.wait()
        self.assertEqual(self.queue.next("875")["state"], "empty")
        self.assertEqual(len(self.providers.packets), 2)

    async def test_started_desktop_presentation_never_redirected(self):
        first = await self.finish(self.send("desktop", "851"))
        offered = self.desktop_offer(first)
        new = self.send("qq", "852")
        self.desktop_ack(first, offered)
        dest = await self.finish(new)
        self.assertEqual(self.text(self.providers.packets[-1]["current"]), ["852"])
        self.assertEqual(self.text(self.providers.packets[-1]["dialogue"]), ["851"])
        self.present(dest)

    async def test_manual_hold_is_not_admitted_to_other_window(self):
        pol = self.ingress.current_policy(self.pid, "desktop")
        self.ingress.update_policy(
            self.pid, "desktop", "natural_batch", pol["id"], identifier(), manual_confirmation=True
        )
        held = self.send("desktop", "861")
        self.assertEqual(self.ingress.get(held["batch_id"])["status"], "awaiting_confirmation")
        dest = await self.finish(self.send("qq", "862"))
        self.assertEqual(self.text(self.providers.packets[-1]["current"]), ["862"])
        self.assertEqual(self.providers.packets[-1]["dialogue"], [])
        self.present(dest)
        self.assertEqual(self.ingress.get(held["batch_id"])["status"], "awaiting_confirmation")
        old = await self.finish(held, action="confirm")
        self.assertEqual(self.providers.packets[-1]["dialogue"], [])
        self.present(old)

    async def test_interrupted_qq_batch_kept_pending_without_blocking_desktop(self):
        held = self.send("qq", "871")
        self.reopen()
        self.ingress.recover()
        dest = await self.finish(self.send("desktop", "872"))
        self.assertEqual(self.ingress.get(held["batch_id"])["state"], "interrupted_buffer")
        self.assertEqual(self.text(self.providers.packets[-1]["current"]), ["872"])
        self.assertFalse(self.providers.packets[-1]["dialogue"])
        self.present(dest)

    async def test_recovered_desktop_owns_transferred_inputs(self):
        self.send("qq", "881")
        dest = self.send("desktop", "882")
        self.reopen()
        self.ingress.recover()
        tid = await self.finish(dest)
        self.assertEqual(self.text(self.providers.packets[-1]["current"]), ["881", "882"])
        self.assertEqual(len(self.providers.packets), 1)
        self.present(tid)


class OwnerConsent(PairFixture):
    async def test_missing_middle_address_cannot_silently_shrink_a_group(self):
        self.send("desktop", "88001")
        mid = self.send("qq", "88002")
        final = self.send("desktop", "88003")
        with self.store.connection(write=True) as db:
            db.execute("DELETE FROM owner_dialogue_members WHERE event_id=?", (mid["event_id"],))
        tid = self.seal(final)
        await self.chat.wait()
        self.assertEqual(self.chat.get(tid)["error_code"], "owner_dialogue_original_unavailable")
        self.assertFalse(self.providers.packets)

    async def test_only_current_persona_and_matching_stable_owner(self):
        outsider = self.service.create_persona(PersonaSpec(1, "710", "711", [], "712", [], ""))["id"]
        with self.assertRaises(RuntimeErrorBase):
            owner_dialogue.configure(
                self.store, self.config, outsider, self.desktop, self.qq, True, 0, identifier()
            )
        first = await self.finish(self.send("qq", "8811"))
        self.present(first)
        self.service.use_persona(outsider)
        with self.assertRaisesRegex(RuntimeErrorBase, "binding_changed"):
            self.send("desktop", "8812")
        self.assertEqual(len(self.providers.packets), 1)

    async def test_unrelated_qq_history_and_same_text_do_not_share_a_source(self):
        from persona_runtime.foundation.models import timestamp
        from tests.m71_fixtures import seed_turn

        with self.store.connection(write=True) as db:
            other = sessions.select(db, self.pid, "qq", origin={"bot": "456", "sender": "124"})
            ids = seed_turn(
                db, self.pid, other, "other", ["8877"], day=timestamp(), channel="qq", bot="456", peer="124"
            )
        self.api.authorize_history(self.pid, other, True, "qq", "456", "124")
        a = self.send("qq", "8877")
        b = self.send("desktop", "8877")
        tid = await self.finish(b)
        with self.store.connection() as db:
            window = owner_window.for_turn(db, self.select_turn(db, tid))
            self.assertEqual([r["event_id"] for r in window.current], [a["event_id"], b["event_id"]])
            with self.assertRaisesRegex(RuntimeErrorBase, "source_unavailable"):
                window.prior("event:" + ids[0])
        self.assertEqual(self.providers.packets[-1]["dialogue"], [])
        self.present(tid)

    async def test_authorization_revoked_before_construction(self):
        self.send("qq", "8881")
        self.privacy(self.qq, False)
        with self.assertRaisesRegex(RuntimeErrorBase, "owner_dialogue_"):
            self.send("desktop", "8882")
        self.assertFalse(self.providers.packets)

    async def test_explicit_binding_revision_validation(self):
        self.assertEqual(self.link(op=self.initial_op)["revision"], 1)
        with self.assertRaisesRegex(RuntimeErrorBase, "version_conflict"):
            self.link()
        with self.assertRaisesRegex(RuntimeErrorBase, "submission_conflict"):
            self.link(False, op=self.initial_op)
        with self.assertRaisesRegex(RuntimeErrorBase, "owner_dialogue|session_unavailable"):
            self.link(revision=1, desktop=identifier())
        self.assertEqual(owner_dialogue.status(self.store, self.config, self.pid)["revision"], 1)

    async def test_no_binding_keeps_per_window_history(self):
        self.link(False, revision=1)
        first = await self.finish(self.send("qq", "891"))
        self.present(first)
        second = await self.finish(self.send("desktop", "892"))
        self.assertFalse(self.providers.packets[-1]["dialogue"])
        self.present(second)
        self.link(revision=2)
        third = await self.finish(self.send("desktop", "893"))
        self.assertFalse(self.providers.packets[-1]["dialogue"])
        self.present(third)

    async def test_reject_foreign_sender_audience_and_session(self):
        with self.assertRaisesRegex(RuntimeErrorBase, "qq_identity_conflict"):
            self.send("qq", "901", sender="888")
        with self.assertRaisesRegex(RuntimeErrorBase, "session_not_current|session_unavailable"):
            self.send("desktop", "902", session_id=self.qq)
        reduced = dict(self.marker)
        reduced.pop("audience")
        atomic_json(self.paths.home / FULL_LOCAL_FILE, reduced)
        with self.assertRaisesRegex(RuntimeErrorBase, "owner_dialogue_owner_required"):
            self.send("desktop", "903")
        with self.store.connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM ingress_receipts").fetchone()[0], 0)

    async def test_disabling_or_replacing_pair_invalidates_unoffered_reply(self):
        self.send("qq", "904")
        pending = await self.finish(self.send("desktop", "905"))
        self.link(False, revision=1)
        self.link(revision=2)
        result = self.desktop_offer(pending)
        self.assertFalse(result["new_offer"])
        self.assertNotIn("body", result)
        following = await self.finish(self.send("desktop", "906"))
        self.assertFalse(self.providers.packets[-1]["dialogue"])
        self.present(following)

    async def test_source_revoke_and_regrant_invalidates_old_dispatch(self):
        first = await self.finish(self.send("qq", "911"))
        self.present(first)
        second = await self.finish(self.send("desktop", "912"))
        self.privacy(self.qq, False)
        self.privacy(self.qq, True)
        result = self.desktop_offer(second)
        self.assertFalse(result["new_offer"])
        self.assertNotIn("body", result)

    async def test_source_clear_before_delivery_keeps_only_new_content(self):
        a = self.send("qq", "921")
        pending = await self.finish(self.send("desktop", "922"))
        self.api.clear(self.pid, self.qq, 0, "qq", "456", "123")
        self.assertFalse(self.desktop_offer(pending)["new_offer"])
        follow = await self.finish(self.send("desktop", "923"))
        self.assertNotIn(a["event_id"], [r["id"] for r in self.providers.packets[-1]["dialogue"]])
        self.present(follow)

    async def test_withdrawn_carried_input_blocks_both_reply_and_recall(self):
        a = self.send("desktop", "931")
        pending = await self.finish(self.send("qq", "932"))
        self.api.withdraw(self.pid, self.desktop, a["event_id"])
        reply = self.queue.next("875")
        self.assertNotIn("body", reply)
        self.assertEqual(self.published(pending)["state"], "closed")
        follow = await self.finish(self.send("desktop", "933"))
        self.assertFalse(self.providers.packets[-1]["dialogue"])
        self.present(follow)

    async def test_tampered_origin_fails_even_if_message_body_matches(self):
        a = self.send("qq", "941")
        self.send("desktop", "942")
        with self.store.connection(write=True) as db:
            db.execute(
                "UPDATE owner_dialogue_members SET origin_hash=? WHERE event_id=?",
                ("0" * 64, a["event_id"]),
            )
        dest = self.send("desktop", "943")
        tid = self.seal(dest)
        await self.chat.wait()
        self.assertEqual(self.chat.get(tid)["error_code"], "owner_dialogue_original_changed")
        self.assertEqual(self.providers.packets, [])


class History(PairFixture):
    async def test_published_fact_on_unsealed_qq_original_and_withdrawal(self):
        self.providers.requires_reviewed_role = False
        self.providers.selection = "memory"
        first = self.send("qq", "95001")
        self.present(await self.finish(self.send("desktop", "95002")))
        self.service.add_memory("user_fact", "95003", first["event_id"])
        tid = await self.finish(self.send("desktop", "95004"))
        self.assertIn("95003", self.text(self.providers.packets[-1]["evidence"]))
        self.present(tid)
        self.api.withdraw(self.pid, self.qq, first["event_id"], "qq", "456", "123")
        final = await self.finish(self.send("desktop", "95005"))
        self.assertNotIn("95003", self.text(self.providers.packets[-1]["evidence"]))
        self.assertNotIn("95001", self.text(self.providers.packets[-1]["dialogue"]))
        self.present(final)

    async def test_recall_uses_source_grant_and_rechecks_after_withdrawal(self):
        past = self.send("qq", "951")
        self.present(await self.finish(past))
        q = self.send("desktop", "952")
        tid = await self.finish(q)
        recall = MemoryRecall(self.store)
        mid = "event:" + past["event_id"]
        with patch("persona_runtime.retrieval.semantic_knowledge.rank", return_value=[]):
            plan = recall.prepare(self.pid, self.desktop, "event:" + q["event_id"])
        self.assertIn(mid, {r["id"] for r in plan["packet"]["candidates"]})
        self.assertNotIn("event:" + q["event_id"], {r["id"] for r in plan["packet"]["candidates"]})
        out = {"version": 1, "state": "found", "items": [{"message_id": mid, "quote": "951"}]}
        result = recall.resolve(plan["receipt"], out, self.pid, self.desktop)
        self.assertEqual(result["items"][0]["message_id"], mid)
        with self.assertRaisesRegex(RuntimeErrorBase, "scope_changed"):
            recall.resolve(plan["receipt"], out, self.pid, self.qq, "qq", "456", "123")
        self.api.withdraw(self.pid, self.qq, mid, "qq", "456", "123")
        with self.assertRaisesRegex(RuntimeErrorBase, "source_unavailable|scope_changed"):
            recall.resolve(plan["receipt"], out, self.pid, self.desktop)
        self.assertFalse(self.desktop_offer(tid)["new_offer"])

    async def test_merged_recall_subject_and_first_intake_cutoff(self):
        prior = self.send("desktop", "961")
        self.present(await self.finish(prior))
        held = self.send("qq", "962")
        q = self.send("desktop", "963")
        tid = await self.finish(q)
        recall = MemoryRecall(self.store)
        with patch("persona_runtime.retrieval.semantic_knowledge.rank", return_value=[]):
            for ask in (held, q):
                plan = recall.prepare(self.pid, self.desktop, "event:" + ask["event_id"])
                expected = {"event:" + prior["event_id"]}
                received = {r["id"] for r in plan["packet"]["candidates"]}
                self.assertTrue(expected <= received)
                self.assertNotIn("event:" + held["event_id"], received)
                self.assertNotIn("event:" + q["event_id"], received)
        self.present(tid)

    async def test_long_history_recall_beyond_recent_and_revoke(self):
        item = self.send("qq", "971")
        self.present(await self.finish(item))
        for n in range(5):
            self.present(await self.finish(self.send("desktop", str(972 + n))))
        q = self.send("desktop", "977")
        tid = await self.finish(q)
        self.assertNotIn("971", self.text(self.providers.packets[-1]["dialogue"]))
        with (
            self.store.connection() as db,
            patch("persona_runtime.retrieval.semantic_knowledge.rank", return_value=[]),
        ):
            turn, base, mat = self.chat.private_reply.ordinary._snapshot(db, tid)
            members = speaking_members(db, turn)
            index = decision_sources.history_index(db, self.paths, turn, base, members)
            candidate = "event:" + item["event_id"]
            self.assertIn(candidate, index["origin_hashes"])
            original = decision_sources.read_source(db, turn, base, index, candidate, fingerprint("971"))
            self.assertEqual(original["session_id"], self.qq)
            self.assertNotIn(candidate, mat["recent"])
            self.assertTrue(decision_sources.material(db, turn, base, index, members)["records"])
        self.api.authorize_history(self.pid, self.qq, False, "qq", "456", "123")
        with (
            self.store.connection() as db,
            self.assertRaisesRegex(RuntimeErrorBase, "disabled|authority_changed"),
        ):
            decision_sources.read_source(db, turn, base, index, candidate, fingerprint("971"))

    async def test_cross_channel_source_evidence_and_writer_reread(self):
        a = self.send("desktop", "981")
        answered = await self.finish(a)
        self.present(answered)
        q = self.send("qq", "982")
        tid = await self.finish(q)
        from persona_runtime.retrieval import single_retrieval
        from persona_runtime.dialogue import source_evidence

        with (
            self.store.connection(write=True) as db,
            patch("persona_runtime.retrieval.semantic_knowledge.rank", return_value=[]),
        ):
            turn, base, material = self.chat.private_reply.ordinary._snapshot(db, tid)
            members = speaking_members(db, turn)
            index = decision_sources.history_index(db, self.paths, turn, base, members)
            single_retrieval.freeze(db, tid, "source_index", index)
            plan = {
                "target": "batch",
                "index_digest": fingerprint(index),
                "selections": [{"message": 1, "records": ["r1"], "uncovered": [], "state": "found"}],
            }
            evidence = source_evidence.resolve(db, turn, base, q["event_id"], plan)
            handoff = source_evidence.handoff(db, turn, base, evidence, plan)
            rows = handoff["items"]
            self.assertEqual([r["quote"] for r in rows], ["981", "801"])
            self.assertEqual(
                conversation_actions.recent_exchanges(db, turn, base, material)[0][0], a["event_id"]
            )
            self.assertEqual(
                dialogue_continuity._at(db, turn, base, members)["before_seq"], index["before_seq"]
            )
            packet = self.providers.packets[-1] | {"research": {"transcript_memory": [handoff]}}
            with self.assertRaisesRegex(RuntimeErrorBase, "writer_history_source_changed"):
                writer_history.bind(db, turn, base, packet)
            refs = writer_history.bind(
                db, turn, base, packet, authorized_recall={(r["message_id"], r["digest"]) for r in rows}
            )
            read = writer_history.materialize(packet, refs)
            self.assertEqual(read["research"]["transcript_memory"][0]["items"], rows)
            self.assertEqual(refs[a["event_id"]]["source"]["session_id"], self.desktop)
            spoof = deepcopy(packet)
            spoof["dialogue"][0]["message_origin"] = spoof["current"][0]["message_origin"]
            with self.assertRaisesRegex(RuntimeErrorBase, "writer_history_source_changed"):
                writer_history.bind(db, turn, base, spoof)
        self.present(tid)

    async def test_local_published_memory_crosses_both_ways(self):
        self.providers.requires_reviewed_role = False
        self.providers.selection = "memory"
        a = self.send("desktop", "991")
        self.present(await self.finish(a))
        self.service.add_memory("user_fact", "91101", a["event_id"])
        q = self.send("qq", "992")
        other = await self.finish(q)
        self.assertIn("91101", self.text(self.providers.packets[-1]["evidence"]))
        self.present(other)
        self.service.add_memory("user_fact", "91102", q["event_id"])
        final = await self.finish(self.send("desktop", "993"))
        self.assertIn("91102", self.text(self.providers.packets[-1]["evidence"]))
        self.present(final)

    async def test_conversation_reads_never_use_display_or_raw_text_as_fallback(self):
        first = self.send("qq", "9411")
        self.present(await self.finish(first))
        tid = await self.finish(self.send("desktop", "9412"))
        with self.store.connection() as db:
            turn = self.select_turn(db, tid)

            def deny(action, table, col, db_name, view):
                if (
                    action == sqlite3.SQLITE_READ
                    and db_name == "main"
                    and (table, col)
                    in {
                        ("events", "text"),
                        ("raw_events", "payload_json"),
                        ("expression_speech_visible", "text"),
                        ("expression_speech_items", "text"),
                        ("private_reply_attempts", "body"),
                    }
                ):
                    return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK

            db.set_authorizer(deny)
            try:
                window = owner_window.for_turn(db, turn)
                self.assertEqual(self.text(window.current), ["9412"])
                self.assertEqual(self.text(window.history()), ["9411", "801"])
            finally:
                db.set_authorizer(None)
        self.present(tid)


if __name__ == "__main__":
    unittest.main()
