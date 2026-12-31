"""PCAR 2.0 cross-entry contracts using the real scheduler and private MC viewport."""

import sqlite3
import tempfile
import unittest
from contextlib import closing
from itertools import permutations
from pathlib import Path
from unittest.mock import patch

from persona_runtime.persistence import chat_record_store
from persona_runtime.channels.desktop.local_workbench import Workbench, create
from persona_runtime.foundation.models import RuntimeErrorBase, identifier, timestamp
from persona_runtime.foundation.paths import RuntimePaths
from tests.test_local_minecraft import MC, GameCase

CHANNELS = ("desktop", "codex", MC, "qq")


class UnifiedCase(GameCase):
    def setUp(self):
        with patch("tests.test_local_relay.create", lambda p: create(p, unified=True)):
            super().setUp()
        self.times = {}

    def reopen(self):
        super().reopen()
        self.uc = self.w.conversation
        self.q = self.uc.private_text("100", "101")
        self.ports = {"qq": self.q, "desktop": self.uc.device("desktop"), "codex": self.uc.device("codex")}

    def integrity(self):
        with self.w.store.connection() as db:
            self.assertEqual(chat_record_store.integrity(db)["unresolved"], 0)
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 42)
            self.assertEqual(db.execute("PRAGMA chatlog.user_version").fetchone()[0], 7)
            self.assertIsNone(db.execute("PRAGMA foreign_key_check").fetchone())
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")

    def incoming(self, rid, text, **kwargs):
        return self.q.receive(
            bot="100",
            sender="101",
            platform_id=rid,
            platform_time=self.times.setdefault(rid, timestamp()),
            text=text,
            **kwargs,
        )

    def send(self, entry, rid, text):
        if entry == MC:
            return super().send(entry, rid, text)
        return self.incoming(rid, text) if entry == "qq" else self.ports[entry].submit(rid, text)

    def status(self, entry, rid):
        return super().status(entry, rid) if entry == MC else self.ports[entry].status(rid)

    def take(self, entry, rid, tid):
        if entry == MC:
            return super().take(entry, rid, tid)
        s = self.ports[entry].pending()
        self.assertEqual(s["request_id"], rid)
        args = {k: s[k] for k in ("request_id", "publication_id", "revision")} | {"lease": identifier()}
        reply = self.ports[entry].take(**args)
        self.assertEqual(reply["text"], self.provider.body)
        self.assertFalse(self.ports[entry].take(**args)["new_offer"])
        return args | {"digest": reply["digest"]}

    def acknowledge(self, entry, ticket):
        if entry == MC:
            return super().acknowledge(entry, ticket)
        if entry == "qq":
            return self.q.delivered(**ticket, platform_ids=["p" + ticket["request_id"]], total=1)
        self.ports[entry].confirm(**ticket, state="collected")
        self.ports[entry].confirm(**ticket, state="relayed")


class TwelveDirections(UnifiedCase):
    async def switch(self, a, b):
        first = self.send(a, "mc-1", "1501")
        self.assertEqual(self.send(a, "mc-1", "1501")["event_id"], first["event_id"])
        second = self.send(b, "mc-2", "1502")
        self.assertEqual(first["batch_id"], second["batch_id"])
        self.assertEqual(self.status(a, "mc-1")["state"], "continued")
        tid = await self.finish(second)
        before = self.snapshot()
        self.assertIsNone(self.texts()[-1])
        for name, port in self.ports.items():
            if name != b:
                self.assertEqual(port.pending()["state"], "none")
        self.assertEqual(before, self.snapshot())
        self.acknowledge(b, self.take(b, "mc-2", tid))
        self.check_answer(a, b)
        rows = self.w.history()["messages"]
        self.assertEqual(rows[0]["speaker"], rows[1]["speaker"])
        self.assertNotEqual(rows[0]["speaker"], rows[2]["speaker"])
        self.uc.new_segment()
        next_tid = await self.finish(self.send(a, "mc-3", "1503"))
        self.assertEqual(self.packet("dialogue"), ["1501", "1502", "801"])
        self.acknowledge(a, self.take(a, "mc-3", next_tid))
        self.assertNotEqual(self.w.history()["messages"][-1]["segment_id"], rows[0]["segment_id"])


def switch_test(a, b):
    async def run(self):
        await self.switch(a, b)

    return run


for a, b in permutations(CHANNELS, 2):
    setattr(TwelveDirections, f"test_{a}_to_{b}", switch_test(a, b))


class Continuity(UnifiedCase):
    async def test_generation(self):
        await self.generating("desktop", "qq")

    async def test_unclaimed(self):
        await self.unclaimed("desktop", "qq")

    async def test_claimed(self):
        await self.claimed("qq", MC)

    async def test_reboot(self):
        await self.reboot("codex", "qq")

    async def test_ambiguous_partial(self):
        for index, ids in enumerate([[], ["p1"]]):
            rid = "a" + str(index)
            tid = await self.finish(self.incoming(rid, "1520"))
            ticket = self.take("qq", rid, tid)
            expected = "partial" if ids else "unknown"
            self.assertEqual(self.q.delivered(**ticket, total=2, platform_ids=ids)["state"], expected)
            self.assertEqual(self.q.pending()["state"], "none")
            row = self.w.history()["messages"][-1]
            self.assertEqual(row["state"], expected)
            self.assertNotIn("text", row)
            self.assertEqual(row["shown"], len(ids))
            self.reopen()
            self.assertEqual(self.q.pending()["state"], "none")
            self.assertEqual(self.status("qq", rid)["state"], expected)

    async def test_rebind_and_history_only(self):
        bound = self.q.bound_at
        old = self.q
        old.disconnect()
        self.reopen()
        self.assertEqual(self.q.bound_at, bound)
        with self.assertRaises(RuntimeErrorBase):
            old.pending()
        for k, v in (
            ("kind", "group"),
            ("sender", "102"),
            ("bot", "103"),
            ("text", ["12"]),
            ("platform_time", "1000000000"),
        ):
            with self.assertRaises(RuntimeErrorBase):
                self.q.receive(
                    **(
                        {
                            "bot": "100",
                            "sender": "101",
                            "platform_id": "20",
                            "text": "120",
                            "platform_time": timestamp(),
                            "offline": True,
                        }
                        | {k: v}
                    )
                )
        a = self.incoming("20", "120", offline=True)
        self.assertEqual(self.incoming("20", "120")["state"], "duplicate")
        self.assertFalse(self.provider.packets)
        with self.w.store.connection() as db:
            for table in ("ingress_receipts", "input_batches", "turns"):
                self.assertEqual(db.execute("SELECT count(*) FROM " + table).fetchone()[0], 0)
        b = self.ports["desktop"].submit("20", "130", quote=self.q.resolve("20"))
        self.assertNotEqual(a["event_id"], b["event_id"])
        with self.assertRaises(RuntimeErrorBase):
            self.ports["desktop"].submit("20", "130")
        await self.finish(b)
        self.assertEqual(self.packet("current"), ["130"])
        self.assertEqual(self.w.history(channel="desktop")["messages"][0]["quote"]["text"], "120")
        self.assertEqual(self.w.history(query="12")["messages"][0]["channel"], "qq")
        self.assertEqual(self.texts("private"), [])
        mem = self.uc.remember("fact", "500", [a["event_id"], b["event_id"]])
        self.assertEqual(self.uc.memories([a["event_id"]])[0]["id"], mem)
        self.uc.withdraw(a["event_id"])
        self.assertFalse(self.uc.memories([b["event_id"]]))
        self.assertFalse(self.w.history(channel="qq")["messages"])
        self.assertNotIn("quote", self.w.history()["messages"][0])
        self.assertEqual(self.incoming("20", "120", offline=True)["state"], "duplicate")

    async def test_scope_and_cursor(self):
        port = self.uc.pair("desktop", "other", "owner")
        x = port.submit("1", "151")
        y = self.ports["desktop"].submit("1", "152")
        self.assertNotEqual(x["event_id"], y["event_id"])
        with self.assertRaises(RuntimeErrorBase):
            self.uc.pair("desktop", "other", "different")
        p = self.uc.page(limit=1)
        page = self.uc.page(limit=1, cursor=p["older"])
        self.assertEqual(page["messages"][0]["text"], "151")
        with self.assertRaises(RuntimeErrorBase):
            self.uc.page(limit=1, cursor=p["older"], channel="desktop")
        with self.assertRaises(RuntimeErrorBase):
            self.ports["desktop"].submit("2", "153", quote=identifier())
        self.assertEqual(len(self.uc.page()["messages"]), 2)


class Fresh(unittest.TestCase):
    def test_fresh_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = RuntimePaths(Path(tmp) / "new")
            pair = create(paths, unified=True)
            w = Workbench(paths)
            self.assertEqual(w.conversation.id, pair["stream"])
            self.assertEqual(w.history()["messages"], [])
            with closing(sqlite3.connect(w.store.path)) as db:
                db.execute("PRAGMA user_version=41")
            before = w.store.path.read_bytes()
            with self.assertRaises(RuntimeErrorBase):
                w.store.initialize()
            self.assertEqual(before, w.store.path.read_bytes())
