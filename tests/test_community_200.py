"""No real provider, private role, game or browser is needed for these tests."""

import tempfile
import unittest
from pathlib import Path

from persona_runtime.chat_record_store import integrity
from persona_runtime.community_launch import (
    initialize,
    open_work,
)
from persona_runtime.conversation_host import Desktop
from persona_runtime.models import RuntimeErrorBase, identifier
from persona_runtime.paths import RuntimePaths


class Recording:
    def __init__(self):
        self.frames = []

    async def speak(self, tid, frame):
        self.frames.append(frame)
        return "801", {}

    async def decide(self, tid, frame):
        raise AssertionError("unexpected action provider")

    async def close(self):
        pass


class Community(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.paths = RuntimePaths(Path(tmp.name).resolve() / "profile")

    async def test_community(self):
        initialize(self.paths, "700", "701", "7100", True)
        fake = Recording()
        work = open_work(self.paths, None, fake)
        work.provider.attach(work)
        with self.assertRaises(RuntimeErrorBase):
            initialize(self.paths, "702", "703", "7101", True)
        ui = Desktop(work, None)
        self.assertTrue(ui.rpc("open", {})["public_desktop"])
        self.assertEqual(work.history()["messages"], [])
        for i in ("1", "2"):
            client = work.client("desktop")
            accepted = client.submit(i, i + "00")
            batch = work.ingress.get(accepted["batch_id"])
            work.ingress.action(batch["id"], "seal", batch["revision"], identifier(), work.pid)
            await work.chat.wait()
            s = client.pending()
            self.assertEqual(s["state"], "pending")
            args = (i, s["publication_id"], s["revision"], identifier())
            offer = client.take(*args)
            self.assertEqual(offer["text"], "801")
            client.confirm(*args, offer["digest"], "collected")
            client.confirm(*args, offer["digest"], "relayed")
        self.assertEqual([m["text"] for m in fake.frames[1]["recent"]], ["100", "801"])
        self.assertEqual(len(fake.frames), 2)
        await work.close()
        reopened = open_work(self.paths, None, fake)
        self.assertEqual(len(reopened.history()["messages"]), 4)
        with reopened.store.connection() as db:
            self.assertEqual(integrity(db)["messages"], 4)
            self.assertEqual(db.execute("SELECT count(*) FROM winefox_motion").fetchone()[0], 0)
        await reopened.close()

    def test_consent(self):
        with self.assertRaises(RuntimeErrorBase):
            initialize(self.paths, "700", "701", "7100", False)
        self.assertFalse(self.paths.home.exists())
