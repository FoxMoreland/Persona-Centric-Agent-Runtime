"""Synthetic contacts with no model transport or user-message forgery."""

import tempfile
import unittest
from pathlib import Path

from persona_runtime.dialogue import unified
from persona_runtime.persistence.chat_record_store import integrity
from persona_runtime.community_launch import initialize, open_work
from persona_runtime.channels.desktop.conversation_host import Desktop
from persona_runtime.channels.minecraft.maid_contact import publish, seen, _history
from persona_runtime.foundation.models import identifier, timestamp, RuntimeErrorBase
from persona_runtime.foundation.paths import RuntimePaths
from tests.test_community_200 import Recording


class Delivery(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        loc = tempfile.TemporaryDirectory()
        self.addCleanup(loc.cleanup)
        self.paths = RuntimePaths(Path(loc.name).resolve() / "profile")
        initialize(self.paths, "700", "701", "7100", True)
        self.transport = Recording()
        self.w = open_work(self.paths, None, self.transport)
        self.w.provider.attach(self.w)
        self.addAsyncCleanup(self.w.close)
        self.ui = Desktop(self.w, None)

    async def talk(self, text):
        c = self.w.client("desktop")
        a = c.submit(text, text)
        b = self.w.ingress.get(a["batch_id"])
        self.w.ingress.action(b["id"], "seal", b["revision"], identifier(), self.w.pid)
        await self.w.chat.wait()
        s = c.pending()
        self.assertEqual(s["state"], "pending")
        ticket = (text, s["publication_id"], s["revision"], identifier())
        o = c.take(*ticket)
        for status in ("collected", "relayed"):
            c.confirm(*ticket, o["digest"], status)

    async def test_contact_is_visible_once_then_recalled(self):
        await self.talk("100")
        p = ("desktop", "desktop")
        eid = publish(self.w, p, "900", "901", timestamp())
        self.assertEqual(eid, publish(self.w, p, "900", "902", timestamp()))
        rows = self.w.history()["messages"]
        self.assertEqual(len(rows), 3)
        self.assertEqual(
            (rows[-1]["role"], rows[-1]["state"], rows[-1]["text"]), ("persona", "available", "901")
        )
        self.assertEqual(len(_history(self.w)), 2)
        with self.assertRaises(RuntimeErrorBase):
            seen(self.w, rows[0]["id"])
        for _ in range(2):
            self.assertEqual(self.ui.rpc("notice_seen", dict(event_id=eid))["state"], "presented")
        self.assertEqual(self.w.history()["messages"][-1]["state"], "presented")
        self.assertEqual(_history(self.w)[-1]["text"], "901")
        with self.w.store.connection() as db:
            self.assertIsNotNone(unified.original(db, self.w.conversation.id, eid))
            self.assertEqual(integrity(db)["messages"], 3)
        await self.talk("200")
        self.assertIn("901", [m["text"] for m in self.transport.frames[-1]["recent"]])
        self.w.conversation.withdraw(eid)
        self.assertFalse(any(x["text"] == "901" for x in _history(self.w)))

    async def test_no_contact_for_unknown_endpoint(self):
        with self.assertRaises(RuntimeErrorBase):
            publish(self.w, ("minecraft", "missing"), "901", "902", timestamp())
        self.assertEqual(len(self.w.history()["messages"]), 0)
