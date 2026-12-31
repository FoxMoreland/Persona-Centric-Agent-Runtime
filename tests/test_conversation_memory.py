"""Exercise the real private writer assembly with in-process recording transports."""

import sys
from pathlib import Path
from unittest.mock import patch

from persona_runtime.retrieval.conversation_search import ConversationIndex
from persona_runtime.foundation.models import identifier, timestamp
from persona_runtime.foundation.paths import RuntimePaths
from tests.test_local_minecraft import GameCase
from tests.test_winefox_live import Fake


class Memory(GameCase):
    def setUp(self):
        folder = Path(__file__).resolve().parents[2] / "WineFox-Dev/UC"
        if folder.is_dir() and str(folder) not in sys.path:
            sys.path.insert(0, str(folder))
        import winefox_profile as setup

        super().setUp()
        self.paths = RuntimePaths(self.paths.home.parent / "voice")
        self.provider = Fake()
        self.provider.body = "801"
        texts = setup.edition()
        self.pair = setup.create_live(self.paths, texts, {"ds": "1101", "jev": "1102"}, unified=True)
        self.w = setup.open_live(self.paths, texts, self.provider)
        self.uc = self.w.conversation
        self.d = self.uc.device("desktop")
        self.c = self.uc.device("codex")
        self.start()
        self.w.provider.attach(self.w, self.world)
        self.index = ConversationIndex(self.uc)
        self.uc.recall = self.index
        self.addAsyncCleanup(self.w.close)

    def integrity(self):
        from persona_runtime.persistence.chat_record_store import integrity

        with self.w.store.connection() as db:
            self.assertEqual(integrity(db)["unresolved"], 0)

    async def say(self, port, text, **meta):
        rid = identifier()
        s = port.submit(rid, text, **meta)
        await self.finish(s)
        p = port.status(rid)
        key = rid, p["publication_id"], p["revision"], identifier()
        reply = port.take(*key)
        self.assertEqual(reply["text"], self.provider.body)
        port.confirm(*key, reply["digest"], "collected")
        port.confirm(*key, reply["digest"], "relayed")
        return s["event_id"]

    async def test_from_outside_fifty_turns(self):
        first = await self.say(self.c, "470016829")
        for i in range(52):
            await self.say(self.d if i % 2 == 0 else self.c, str(90000 + i))
        self.uc.new_segment()
        self.assertTrue(self.index.tick())
        self.assertEqual(self.index.health["indexed"], 106)
        self.uc.remember("experience", "776655", [first])
        await self.say(self.d, "470016829")
        body = self.provider.texts[-1]
        self.assertEqual(len(body["recent"]), 100)
        self.assertNotIn("470016829", [m["text"] for m in body["recent"]])
        self.assertIn("470016829", [m["text"] for m in body["earlier"]])
        self.assertIn("801", [m["text"] for m in body["earlier"]])
        self.assertEqual(body["memories"][0]["body"], "776655")
        self.assertEqual(len(self.provider.decisions), 54)
        self.assertEqual(len(self.provider.texts), 54)
        self.assertEqual(len(self.provider.decisions[-1]["recent"]), 2)
        self.assertNotIn("earlier", self.provider.decisions[-1])
        self.uc.withdraw(first)
        self.index.tick()
        self.assertEqual(len(self.uc.page(query="470016829")["messages"]), 1)
        self.index.rebuild()
        self.index.tick()
        self.assertEqual(self.index.health["indexed"], 106)

    async def test_offline_quote_never_enters_action_worker(self):
        first = await self.say(self.d, "210")
        q = self.uc.private_text("10", "11")
        old = q.receive(
            bot="10", sender="11", platform_id="12", platform_time=timestamp(), text="320", offline=True
        )
        self.assertEqual(len(self.provider.decisions), 1)
        self.uc.remember("summary", "560", [first, old["event_id"]])
        await self.say(self.c, "420", quote=old["event_id"])
        body, action = self.provider.texts[-1], self.provider.decisions[-1]
        self.assertEqual(body["earlier"][0]["text"], "320")
        self.assertEqual(body["references"], [[0, 0]])
        self.assertEqual(body["earlier"][0]["sender"], body["current"][0]["sender"])
        self.assertEqual(body["memories"][0]["body"], "560")
        self.assertEqual([m["text"] for m in action["current"]], ["420"])
        self.assertNotIn("320", [m["text"] for m in action["recent"]])
        self.index.tick()
        self.assertEqual(len(self.uc.page(query="320")["messages"]), 1)
        self.uc.withdraw(old["event_id"])
        self.assertFalse(self.uc.page(query="320")["messages"])
        self.index.tick()
        self.assertNotIn(old["event_id"], self.index.candidates("320"))

    async def test_recall_timeout_does_not_block_speech(self):
        self.provider.body = "（♪）\n\n…！！～ 🦊"
        with patch.object(self.index, "candidates", side_effect=TimeoutError):
            await self.say(self.d, "110")
        self.assertEqual(self.w.history()["messages"][-1]["text"], self.provider.body)
        self.assertEqual(len(self.provider.texts), 1)
        self.assertEqual(len(self.provider.decisions), 1)

    async def test_live_role_can_chat_before_game_binding(self):
        self.w.provider.attach(self.w, None)
        self.provider.answer = "sit"
        await self.say(self.d, "107")
        self.assertEqual(self.provider.texts[-1]["scene"], {"world": "absent"})
        await self.w.provider.close()
        with self.w.store.connection() as db:
            self.assertEqual(db.execute("SELECT state FROM winefox_motion").fetchone()[0], "unavailable")
        self.w.provider.attach(self.w, self.world)
        self.provider.answer = "idle"
        await self.say(self.c, "208")
        self.assertEqual([m["text"] for m in self.provider.texts[-1]["recent"]], ["107", "801"])
        self.assertEqual(self.provider.texts[-1]["scene"]["world"], "running")
        with self.world.db(False) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM commands").fetchone()[0], 0)

    async def test_corrected_message_is_reference_only(self):
        source = await self.say(self.c, "305")
        updated = self.uc.correct(source, "406")
        self.index.tick()
        await self.say(self.d, "507", quote=updated)
        self.assertEqual([m["text"] for m in self.provider.texts[-1]["earlier"]], ["406"])
        self.assertEqual([m["text"] for m in self.provider.decisions[-1]["current"]], ["507"])
        self.assertFalse(self.provider.decisions[-1]["recent"])
        self.assertEqual(len(self.provider.decisions), 2)
        self.assertEqual(len(self.provider.texts), 2)
