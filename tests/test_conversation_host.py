"""Host and durable transcript tests. No HTTP listener, external adapter or account."""

from persona_runtime.persistence import chat_record_store
from persona_runtime.persistence.conversation_backup import backup, restore
from persona_runtime.channels.desktop.conversation_host import Desktop
from persona_runtime.retrieval.conversation_search import ConversationIndex
from persona_runtime.channels.desktop.local_workbench import Workbench, create
from persona_runtime.foundation.models import RuntimeErrorBase, identifier, timestamp
from persona_runtime.foundation.paths import RuntimePaths
from tests.test_unified_conversation import UnifiedCase


class Archive(UnifiedCase):
    async def complete(self, entry="desktop", text="120713"):
        rid = "mc-" + identifier()
        msg = self.send(entry, rid, text)
        tid = await self.finish(msg)
        self.acknowledge(entry, self.take(entry, rid, tid))
        return msg["event_id"]

    async def test_correction_then_recall(self):
        old = await self.complete("codex")
        idx = self.uc.recall = ConversationIndex(self.uc)
        idx.tick()
        self.assertEqual(idx.health["indexed"], 2)
        mem = self.uc.remember("fact", "106", [old])
        self.assertEqual(self.uc.memories([old])[0]["id"], mem)
        new = self.uc.correct(old, "3194")
        self.assertFalse(self.uc.memories([old]))
        self.assertEqual(len(self.provider.packets), 1)
        self.assertEqual(self.w.history(query="3194")["messages"][0]["id"], new)
        self.assertFalse(self.w.history(query="120713")["messages"])
        idx.tick()
        self.assertEqual(idx.health["indexed"], 1)
        self.assertEqual(idx.candidates("3194"), [new])
        self.assertNotIn(old, idx.candidates("120713"))
        with self.w.store.connection() as db:
            self.assertEqual(
                db.execute("SELECT body FROM chatlog.messages WHERE event_id=?", (old,)).fetchone()[0],
                "120713",
            )
        await self.complete()
        self.assertNotIn("120713", self.packet("dialogue"))

    async def test_permissions_drive_background_index(self):
        eid = await self.complete()
        idx = self.uc.recall = ConversationIndex(self.uc)
        idx.tick()
        with self.w.store.connection(write=True) as db:
            db.execute(
                "INSERT INTO source_exclusions SELECT id,persona_id,user_id,?,? FROM events WHERE id=?",
                ("test", timestamp(), eid),
            )
        self.assertFalse(self.uc.page()["messages"])
        idx.tick()
        self.assertEqual(idx.health["indexed"], 0)
        with self.w.store.connection(write=True) as db:
            db.execute("DELETE FROM source_exclusions WHERE event_id=?", (eid,))
        idx.tick()
        self.assertEqual(idx.health["indexed"], 2)
        self.assertEqual(self.uc.page(query="120713")["messages"][0]["id"], eid)

    async def test_revoke_offline_source(self):
        e = self.incoming("133", "8719", offline=True)["event_id"]
        idx = self.uc.recall = ConversationIndex(self.uc)
        idx.tick()
        with self.w.store.connection(write=True) as db:
            db.execute(
                "INSERT INTO chatlog.grants SELECT session_id,0,? FROM chatlog.messages WHERE event_id=?",
                (timestamp(), e),
            )
        self.assertFalse(self.uc.page()["messages"])
        idx.tick()
        self.assertEqual(idx.health["indexed"], 0)
        with self.w.store.connection(write=True) as db:
            db.execute(
                "DELETE FROM chatlog.grants WHERE session_id=(SELECT session_id FROM chatlog.messages WHERE event_id=?)",
                (e,),
            )
        idx.tick()
        self.assertEqual(idx.health["indexed"], 1)

    async def test_only_the_private_adapter_can_accept_qq(self):
        with self.assertRaises(RuntimeErrorBase):
            self.q.submit("155", "1")
        with self.assertRaises(RuntimeErrorBase):
            self.uc.pair("qq", "tester", "101")
        source = await self.complete("qq")
        with self.w.store.connection() as db:
            row = db.execute(
                "SELECT channel,time_source,speaker FROM chatlog.conversation_events WHERE event_id=?",
                (source,),
            ).fetchone()
            self.assertEqual(tuple(row)[:2], ("qq", "platform"))
            self.assertNotIn("101.", row["speaker"])

    async def test_native_offer_never_claims_uc(self):
        msg = self.w.client("desktop").submit("318", "280")
        tid = await self.finish(msg)
        self.assertEqual(self.desktop_offer(tid)[2]["state"], "stopped")
        self.assertEqual(self.uc.device("desktop").pending()["state"], "pending")
        self.acknowledge("desktop", self.take("desktop", "318", tid))

    async def test_draft_conflict_pause_and_agent(self):
        ui = self.app.desktop
        s = ui.rpc("open", {})
        ui.rpc("draft", {"text": "881", "revision": s["draft_revision"]})
        with self.assertRaises(RuntimeErrorBase):
            ui.rpc("draft", {"text": "44", "revision": s["draft_revision"]})
        ui.rpc("pause", {"paused": True})
        with self.assertRaises(RuntimeErrorBase):
            self.c.submit("58", "556")
        self.assertFalse(self.uc.page()["messages"])
        self.reopen()
        self.start()
        data = self.app.desktop.rpc("open", {})
        self.assertEqual(data["draft"], "881")
        self.assertEqual(data["state"], "paused")
        self.app.desktop.rpc("pause", {"paused": False})
        await self.complete("codex")

    async def test_ambiguous_offer_and_reopen(self):
        m = self.d.submit("144", "155")
        tid = await self.finish(m)
        self.take("desktop", "144", tid)
        self.reopen()
        self.start()
        self.assertEqual(self.w.history()["messages"][-1]["state"], "unknown")
        self.assertEqual(self.d.pending()["state"], "none")
        await self.complete("codex", "771")
        self.assertNotIn("801", self.packet("dialogue"))

    async def test_pending_is_still_available_after_reopen(self):
        msg = self.d.submit("324", "772")
        tid = await self.finish(msg)
        self.reopen()
        self.start()
        self.assertEqual(self.d.pending()["state"], "pending")
        self.acknowledge("desktop", self.take("desktop", "324", tid))
        self.assertEqual(self.uc.page()["messages"][-1]["state"], "presented")
        self.assertEqual(len(self.provider.packets), 1)

    async def test_backup_into_blank_directory_only(self):
        await self.complete("desktop")
        self.uc.new_segment()
        await self.complete("qq", "567")
        self.app.desktop.draft(text="558", revision=0)
        source = self.paths.home / "backups" / backup(self.paths)
        with self.assertRaises(RuntimeErrorBase):
            restore(source, self.paths)
        paths = RuntimePaths(self.paths.home.parent / "copy")
        restore(source, paths)
        recovered = Workbench(paths)
        self.assertEqual(self.w.history(), recovered.history())
        self.assertEqual(Desktop(recovered, None).rpc("open", {})["draft"], "558")
        with recovered.store.connection() as db:
            self.assertEqual(chat_record_store.integrity(db)["messages"], 4)
        self.assertFalse((paths.home / "indexes").exists())
        with (source / "data/database/chat-transcript.sqlite3").open("ab") as out:
            out.write(b"x")
        with self.assertRaises(RuntimeErrorBase):
            restore(source, RuntimePaths(paths.home.parent / "broken"))
        self.assertFalse((paths.home.parent / "broken").exists())

    async def test_broken_index_falls_back(self):
        await self.complete()
        idx = self.uc.recall = ConversationIndex(self.uc)
        idx.tick()
        idx.path.write_bytes(b"test-index")
        self.assertEqual(self.uc.page(query="120713")["messages"][0]["text"], "120713")
        idx.rebuild()
        idx.tick()
        self.assertEqual(idx.health["indexed"], 2)

    async def test_delayed_game_binding(self):
        paths = RuntimePaths(self.paths.home.parent / "another")
        create(paths, unified=True)
        work = Workbench(paths)
        port = work.client("desktop")
        s = port.submit("1", "245")
        from persona_runtime.channels.minecraft.local_minecraft import MinecraftChannel
        from persona_runtime.channels.minecraft.world_link import WorldLink

        w = WorldLink(work, self.binding)
        mc = MinecraftChannel(work, w)
        self.assertEqual(mc.identity["stream"], work.conversation.id)
        self.assertEqual(work.history()["messages"][0]["id"], s["event_id"])
        await work.close()

    async def test_offline_and_realtime_same_platform_key(self):
        msg = self.incoming("1001", "882")
        self.assertEqual(self.incoming("1001", "882", offline=True)["state"], "duplicate")
        self.assertEqual(self.incoming("1001", "882")["state"], "duplicate")
        await self.finish(msg)
        self.assertEqual(len(self.provider.packets), 1)
        self.assertEqual(len(self.uc.page()["messages"]), 2)

    async def test_expired_desktop_claim_is_not_replayed(self):
        message = self.d.submit("01", "0011")
        await self.finish(message)
        ui = self.app.desktop
        status = ui.rpc("pending", {})
        args = {key: status[key] for key in ("publication_id", "request_id", "revision")} | {
            "lease": identifier()
        }
        offer = ui.rpc("take", args)
        self.assertTrue(offer["new_offer"])
        ui.expire(args["publication_id"])
        self.assertEqual(self.d.pending()["state"], "none")
        self.assertEqual(self.d.status("01")["state"], "unknown")
        self.assertNotIn("text", self.uc.page()["messages"][-1])
        self.assertFalse(ui.expirations)

    async def test_platform_receipts_are_bound_to_the_original(self):
        msg = self.incoming("490", "09")
        tid = await self.finish(msg)
        proof = self.take("qq", "490", tid)
        result = self.q.delivered(platform_ids=["r"], total=2, **proof)
        self.assertEqual(result["state"], "partial")
        self.assertEqual(self.q.delivered(platform_ids=["r"], total=2, **proof)["state"], "partial")
        with self.assertRaises(RuntimeErrorBase):
            self.q.delivered(platform_ids=["r", "r2"], total=2, **proof)
        msg = self.incoming("491", "10")
        tid = await self.finish(msg)
        proof = self.take("qq", "491", tid)
        with self.assertRaises(RuntimeErrorBase):
            self.q.delivered(platform_ids=["r"], total=1, **proof)
        self.assertEqual(self.q.delivered(platform_ids=["r3"], total=1, **proof)["state"], "relayed")
        self.assertEqual(len(self.provider.packets), 2)

    async def test_reused_endpoint_ids_are_device_scoped(self):
        self.uc.pair("private-terminal", "device-5", "owner").submit("1", "2091")
        last = self.d.submit("1", "8711")
        tid = await self.finish(last)
        self.acknowledge("desktop", self.take("desktop", "1", tid))
        self.assertEqual(
            [r["channel"] for r in self.uc.page()["messages"]], ["private-terminal", "desktop", "desktop"]
        )
        self.assertEqual(self.packet("current"), ["2091", "8711"])
