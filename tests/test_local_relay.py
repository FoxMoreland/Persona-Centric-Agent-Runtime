"""P3.5 numeric isolation and cross-entry tests."""

import asyncio
import hashlib
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from unittest.mock import patch

from persona_runtime.persistence import chat_record_store
from persona_runtime.dialogue.sessions import owner_dialogue
from persona_runtime.channels.desktop import workbench_timeline
from persona_runtime.foundation.config import atomic_json
from persona_runtime.channels.local.local_relay import OfflineDecisions, Relay, Route
from persona_runtime.channels.local.local_service import Desktop, Loopback
from persona_runtime.channels.desktop.local_workbench import Workbench, create
from persona_runtime.foundation.models import PersonaSpec, RuntimeErrorBase, identifier
from persona_runtime.foundation.paths import RuntimePaths
from persona_runtime.persistence.transcript import TranscriptService


class Recording(OfflineDecisions):
    def __init__(self):
        super().__init__()
        self.packets = []
        self.pending = None
        self.body = "801"

    async def reply(self, attempt, packet):
        self.packets.append(packet)
        if self.pending:
            begin, end = self.pending
            self.pending = None
            begin.set()
            await end.wait()
        return self.body, {"offline": True}


class RelayCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.paths = RuntimePaths(Path(temp.name) / "owner")
        self.pair = create(self.paths)
        self.provider = Recording()
        self.reopen()
        self.addCleanup(self.integrity)

    def reopen(self):
        w = self.w = Workbench(self.paths, provider=self.provider)
        self.c = w.client("codex")
        self.d = w.client("desktop")
        self.ui = Desktop(w)
        self.api = TranscriptService(w.store)

    def integrity(self):
        with self.w.store.connection() as db:
            self.assertEqual(chat_record_store.integrity(db)["unresolved"], 0)
            self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertFalse(db.execute("SELECT 1 FROM chatlog.messages WHERE channel='qq'").fetchone())

    def seal(self, x):
        b = self.w.ingress.get(x["batch_id"])
        if not b["turn_id"]:
            b = self.w.ingress.action(b["id"], "seal", b["revision"], identifier(), self.w.pid)
        return b["turn_id"]

    async def finish(self, x):
        tid = self.seal(x)
        await self.w.chat.wait()
        t = self.w.chat.get(tid)
        self.assertEqual((t["status"], t["error_code"]), ("running", None))
        return tid

    def lease(self, rid):
        s = self.c.status(rid)
        return (rid, s["publication_id"], s["revision"], identifier())

    def deliver(self, rid):
        args = self.lease(rid)
        reply = self.c.take(*args)
        ack = (*args, reply["digest"])
        self.c.confirm(*ack, "collected")
        self.c.confirm(*ack, "relayed")
        return reply

    def desktop_offer(self, tid):
        with self.w.store.connection() as db:
            row = db.execute(
                """SELECT u.id,p.id,p.revision FROM expression_speech_units u
                JOIN expression_speech_publications p ON u.id=p.utterance_id WHERE u.turn_id=?""",
                (tid,),
            ).fetchone()
        scope = (self.w.pid, self.w.sid, *row)
        ack = identifier()
        offer = self.w.out.offer(*scope, 0, "webview-v2." + ack)
        return scope, ack, offer

    def desktop_ack(self, receipt):
        (pid, sid, uid, pub, rev), rid, offer = receipt
        self.assertEqual(offer["state"], "offered")
        self.w.out.acknowledge(
            pid,
            sid,
            uid,
            offer["id"],
            offer["lease_id"],
            "webview-v2." + rid,
            rid,
            offer["body_hash"],
            "presented",
            webview=True,
            publication_id=pub,
            revision=rev,
            ordinal=0,
        )

    def snapshot(self):
        return [
            hashlib.sha256(p.read_bytes()).hexdigest()
            for p in (self.w.store.path, chat_record_store.companion(self.w.store.path))
        ]

    def packet(self, field):
        return [m["text"] for m in self.provider.packets[-1][field]]


class LocalContinuity(RelayCase):
    async def test_no_account_no_real_model_and_one_receipt(self):
        cfg = self.w.config.load()
        self.assertFalse(
            cfg["bot_qq"]
            or cfg["owner_qq"]
            or cfg["runtime"]["qq_persona_id"]
            or cfg["model"]["encrypted_key"]
        )
        self.assertFalse(list((self.paths.home / "private").glob("qq*")))
        self.assertNotIn("qq", self.pair)
        with patch("persona_runtime.channels.qq.qq_native_reply.full_local_audience", side_effect=AssertionError):
            a = self.c.submit("010", "1101")
            self.assertEqual(self.c.submit("010", "1101"), a)
            self.assertEqual(a["state"], "collecting")
            self.assertIsNone(a["turn_id"])
            tid = await self.finish(a)
            self.assertEqual(self.deliver("010")["text"], "801")
            self.assertEqual(self.w.chat.get(tid)["status"], "completed")
            self.assertEqual(len(self.provider.packets), 1)
            with self.w.store.connection() as db:
                for table in ("expression_speech_visible", "expression_speech_receipts", "deliveries"):
                    self.assertFalse(db.execute("SELECT 1 FROM " + table).fetchone())
                self.assertEqual(db.execute("SELECT count(*) FROM chatlog.messages").fetchone()[0], 2)

    async def test_old_desktop_displays_its_own_registered_persona(self):
        with self.w.store.connection() as db:
            name = db.execute("SELECT name FROM personas WHERE id=?", (self.w.pid,)).fetchone()[0]
        people = self.ui.rpc("live_people", [])
        self.assertEqual(people["people"], [{"id": self.w.pid, "name": name + " · 演练", "selected": True}])
        selection = self.ui.rpc("live_select", [self.w.pid, False])
        self.assertEqual(selection["person"]["spec"]["name"], name + " · 演练")

    async def test_codex_to_native_desktop_in_same_open_batch(self):
        p, s = self.w.pid, self.w.sid
        first = self.c.submit("021", "1102")
        second = self.ui.rpc("live_submit", [p, s, "1103", "022"])
        self.assertEqual(first["batch_id"], second["batch_id"])
        self.assertEqual(self.c.status("021")["state"], "continued")
        self.assertEqual(self.c.status("021")["reply_to"], "desktop")
        tid = await self.finish(first)
        self.assertEqual(self.packet("current"), ["1102", "1103"])
        self.assertEqual(self.packet("targets"), ["1102", "1103"])
        self.desktop_ack(self.desktop_offer(tid))
        page = self.w.history()["messages"]
        self.assertEqual([r["channel"] for r in page], ["codex", "desktop", "desktop"])
        self.assertEqual([r["text"] for r in page], ["1102", "1103", "801"])
        await self.finish(self.c.submit("023", "1104"))
        self.assertEqual(self.packet("dialogue"), ["1102", "1103", "801"])

    async def test_desktop_to_codex_and_no_paint_claim(self):
        self.d.submit("031", "1105")
        tid = await self.finish(self.c.submit("032", "1106"))
        view = workbench_timeline.page(self.w.store, self.w.pid, self.w.sid)
        self.assertFalse(view["turns"][-1]["desktop_publications"])
        self.assertEqual(self.desktop_offer(tid)[2]["state"], "stopped")
        self.assertEqual(self.packet("current"), ["1105", "1106"])
        self.deliver("032")
        self.assertFalse(
            workbench_timeline.page(self.w.store, self.w.pid, self.w.sid)["turns"][-1].get("reply")
        )
        self.assertEqual(self.w.history()["messages"][-1]["state"], "relayed")
        dest = await self.finish(self.d.submit("033", "1107"))
        self.assertEqual(self.packet("dialogue"), ["1105", "1106", "801"])
        self.desktop_ack(self.desktop_offer(dest))

    async def test_supersede_unclaimed_whole_draft_both_ways(self):
        old = await self.finish(self.c.submit("041", "1111"))
        pinned = self.lease("041")
        next_id = await self.finish(self.d.submit("042", "1112"))
        with self.assertRaisesRegex(RuntimeErrorBase, "not_recipient"):
            self.c.take(*pinned)
        self.assertEqual(self.w.chat.get(old)["error_code"], owner_dialogue.CONTINUED)
        await self.finish(self.c.submit("043", "1113"))
        self.assertEqual(self.w.chat.get(next_id)["error_code"], owner_dialogue.CONTINUED)
        self.assertEqual(self.packet("current"), ["1111", "1112", "1113"])
        self.deliver("043")
        self.assertEqual(
            [r.get("text") for r in self.w.history()["messages"]], ["1111", "1112", "1113", "801"]
        )

    async def test_switch_during_writer_preserves_one_answer(self):
        begin, end = asyncio.Event(), asyncio.Event()
        self.provider.pending = (begin, end)
        old = self.seal(self.c.submit("051", "1121"))
        try:
            await asyncio.wait_for(begin.wait(), timeout=18)
            current = self.d.submit("052", "1122")
        finally:
            end.set()
        tid = await self.finish(current)
        self.assertEqual(self.w.chat.get(old)["error_code"], owner_dialogue.CONTINUED)
        self.assertEqual(self.packet("current"), ["1121", "1122"])
        self.desktop_ack(self.desktop_offer(tid))
        with self.w.store.connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM private_reply_attempts").fetchone()[0], 2)
            self.assertEqual(db.execute("SELECT count(*) FROM expression_speech_units").fetchone()[0], 1)

    async def test_first_lease_wins_over_new_entry(self):
        await self.finish(self.c.submit("061", "1131"))
        args = self.lease("061")
        result = self.c.take(*args)
        incoming = self.d.submit("062", "1132")
        self.c.confirm(*args, result["digest"], "collected")
        self.c.confirm(*args, result["digest"], "relayed")
        tid = await self.finish(incoming)
        self.assertEqual(self.packet("current"), ["1132"])
        self.assertEqual(self.packet("dialogue"), ["1131"])
        self.desktop_ack(self.desktop_offer(tid))
        await self.finish(self.c.submit("063", "1133"))
        self.assertEqual(self.packet("dialogue"), ["1131", "801", "1132", "801"])

    async def test_concurrent_take_one_body(self):
        await self.finish(self.c.submit("071", "1141"))
        args = self.lease("071")
        barrier = Barrier(2)

        def run():
            barrier.wait(timeout=10)
            return self.c.take(*args[:-1], identifier())

        with ThreadPoolExecutor(max_workers=2) as pool:
            replies = list(pool.map(lambda _: run(), [0, 1]))
        self.assertEqual(sum("text" in r for r in replies), 1)
        self.assertEqual(sum(r["new_offer"] for r in replies), 1)

    async def test_multiline_delivery_receipt_and_reboot(self):
        self.provider.body = "804。\n\n805。"
        await self.finish(self.c.submit("081", "1151"))
        args = self.lease("081")
        delivered = self.c.take(*args)
        self.assertEqual(delivered["text"], self.provider.body)
        self.assertNotIn("text", self.c.take(*args))
        self.reopen()
        self.assertEqual(self.c.status("081")["state"], "offered")
        self.assertNotIn("text", self.c.take(*args))
        self.c.confirm(*args, delivered["digest"], "collected")
        self.assertNotIn("text", self.w.history()["messages"][-1])
        self.reopen()
        self.assertTrue(self.c.confirm(*args, delivered["digest"], "collected")["already_applied"])
        self.c.confirm(*args, delivered["digest"], "relayed")
        self.assertTrue(self.c.confirm(*args, delivered["digest"], "relayed")["already_applied"])
        self.assertEqual([r["text"] for r in self.w.history()["messages"]], ["1151", self.provider.body])
        self.assertEqual(len(self.provider.packets), 1)

    async def test_unsettled_pickup_does_not_stop_workbench(self):
        await self.finish(self.c.submit("091", "1161"))
        args = self.lease("091")
        old = self.c.take(*args)
        self.reopen()
        tid = await self.finish(self.d.submit("092", "1162"))
        self.assertEqual(self.packet("current"), ["1162"])
        self.assertEqual(self.packet("dialogue"), ["1161"])
        self.desktop_ack(self.desktop_offer(tid))
        self.c.confirm(*args, old["digest"], "unknown")
        self.assertNotIn("text", self.c.take(*args))
        with self.assertRaisesRegex(RuntimeErrorBase, "receipt_conflict"):
            self.c.confirm(*args, old["digest"], "relayed")
        self.assertEqual(self.c.status("091")["state"], "unknown")

    async def test_lease_and_handoff_race(self):
        await self.finish(self.c.submit("101", "1171"))
        args = self.lease("101")
        gate = Barrier(2)

        def take():
            gate.wait(timeout=10)
            try:
                return self.c.take(*args)
            except RuntimeErrorBase as e:
                self.assertIn("not_recipient", str(e))
                return {}

        with ThreadPoolExecutor(max_workers=1) as pool:
            job = pool.submit(take)
            gate.wait(timeout=10)
            next_item = self.d.submit("102", "1172")
            old = job.result(timeout=15)
        tid = await self.finish(next_item)
        self.assertEqual(self.packet("current"), ["1172"] if "text" in old else ["1171", "1172"])
        self.desktop_ack(self.desktop_offer(tid))
        self.assertEqual(self.c.status("101")["state"], "offered" if "text" in old else "continued")


class LocalBoundaries(RelayCase):
    def test_query_does_not_change_any_database_or_draft(self):
        p, s = self.w.pid, self.w.sid
        reader = self.ui.data
        old = reader.live_draft(p, s)
        draft = reader.live_draft(
            p, s, {"text": "1201", "previous": old["revision"], "revision": identifier(), "reference": None}
        )
        self.c.submit("201", "1202")
        files = self.snapshot()
        for _ in range(3):
            self.assertEqual(self.c.status("201")["state"], "collecting")
            self.assertEqual(self.w.history()["messages"][0]["channel"], "codex")
        self.assertEqual(self.snapshot(), files)
        self.assertEqual(reader.live_draft(p, s), draft)
        self.assertFalse(self.provider.packets)

    def test_foreign_client_and_changed_request_rejected(self):
        self.c.submit("211", "1211")
        for client, text in (
            (self.d, "1211"),
            (self.c, "1212"),
            (self.w.client("codex", "another"), "1211"),
        ):
            with self.assertRaisesRegex(RuntimeErrorBase, "submission_conflict"):
                client.submit("211", text)
        with self.assertRaisesRegex(RuntimeErrorBase, "unavailable"):
            self.d.status("211")
        with self.assertRaisesRegex(RuntimeErrorBase, "unknown_ingress_field"):
            self.w.ingress.accept(
                {"request_id": "212", "channel": "desktop", "entry": "codex", "text": "1211"}
            )
        with self.assertRaises(RuntimeErrorBase):
            self.w.client("qq")

    def test_manual_confirmation_and_cancel_remain_desktop_only(self):
        pol = self.w.ingress.current_policy(self.w.pid, "desktop")
        self.w.ingress.update_policy(
            self.w.pid, "desktop", "natural_batch", pol["id"], identifier(), manual_confirmation=True
        )
        held = self.d.submit("221", "1221")
        with self.assertRaisesRegex(RuntimeErrorBase, "manual_confirmation"):
            self.c.submit("222", "1222")
        self.assertEqual(self.w.ingress.get(held["batch_id"])["status"], "awaiting_confirmation")
        self.assertFalse(self.w.history()["messages"])

    def test_reject_wrong_persona_before_implicit_activation(self):
        other = self.w.chat.service.create_persona(PersonaSpec(1, "600", "601", [], "603", [], ""))["id"]
        self.w.chat.service.use_persona(other)
        with self.assertRaises(RuntimeErrorBase):
            self.c.submit("231", "1231")
        with self.w.store.connection() as db:
            self.assertEqual(self.w.store.current(db), other)
            self.assertFalse(db.execute("SELECT 1 FROM ingress_receipts").fetchone())

    def test_changed_stream_and_nonlocal_bindings_refused(self):
        wrong = Relay(self.w.ingress, Route("codex", "codex", "333", self.w.pid, self.w.sid))
        with self.assertRaisesRegex(RuntimeErrorBase, "binding_changed"):
            wrong.submit("241", "1241")
        with self.assertRaises(RuntimeErrorBase):
            owner_dialogue.configure(
                self.w.store, self.w.config, self.w.pid, self.w.sid, "123", True, 1, identifier()
            )
        with self.assertRaisesRegex(RuntimeErrorBase, "external_calls_disabled"):
            Workbench(self.paths, provider=object())
        with self.assertRaisesRegex(RuntimeErrorBase, "empty_instance"):
            create(self.paths)

    async def test_wrong_receipt_or_revocation_cannot_access_draft(self):
        await self.finish(self.c.submit("251", "1251"))
        args = self.lease("251")
        offer = self.c.take(*args)
        with self.assertRaisesRegex(RuntimeErrorBase, "receipt_invalid"):
            self.c.confirm(*args, "0" * 64, "collected")
        with self.assertRaisesRegex(RuntimeErrorBase, "receipt_invalid"):
            self.c.confirm(*args[:-1], identifier(), offer["digest"], "collected")
        self.api.authorize_history(self.w.pid, self.w.sid, False)
        with self.assertRaisesRegex(RuntimeErrorBase, "history_disabled"):
            self.c.confirm(*args, offer["digest"], "collected")
        with self.assertRaisesRegex(RuntimeErrorBase, "history_disabled"):
            self.w.history()

    async def test_withdraw_one_member_blocks_joint_return(self):
        original = self.d.submit("261", "1261")
        await self.finish(self.c.submit("262", "1262"))
        args = self.lease("262")
        self.api.withdraw(self.w.pid, self.w.sid, original["event_id"])
        with self.assertRaises(RuntimeErrorBase):
            self.c.take(*args)
        self.assertFalse(self.w.history()["messages"])

    def test_offline_guard_prevents_qq_and_models(self):
        original = self.w.config.load()
        self.w.config.update({"owner_qq": "123", "bot_qq": "456"})
        with self.assertRaisesRegex(RuntimeErrorBase, "offline_profile"):
            self.c.submit("271", "1271")
        atomic_json(self.w.config.file, original)
        self.w.config.update({"model": {"base_url": "https://example.invalid"}})
        with self.assertRaisesRegex(RuntimeErrorBase, "offline_profile"):
            self.c.submit("272", "1272")
        atomic_json(self.w.config.file, original)

    def test_unauthorized_http_roles_cannot_select_or_submit(self):
        app = Loopback(self.w)
        for role, method in (
            ("qq", "submit"),
            ("codex", "live_submit"),
            ("codex", "live_draft"),
            ("codex", "history"),
        ):
            with self.assertRaisesRegex(RuntimeErrorBase, "operation_denied"):
                app.dispatch(role, method, {})
        for method in ("live_connection_change", "live_create", "live_privacy", "start"):
            with self.assertRaisesRegex(RuntimeErrorBase, "operation_denied"):
                app.desktop.rpc(method, [])
