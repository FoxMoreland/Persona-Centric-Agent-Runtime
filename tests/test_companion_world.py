"""Isolated community pairing. The host and test client use only loopback and temporary saves."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import aiohttp

from persona_runtime.community_launch import initialize, open_work
from persona_runtime.dialogue.companion.companion_identity import current
from persona_runtime.channels.minecraft.companion_world import GUARD, LINK, STAMP, Pairing
from persona_runtime.channels.local.conversation_runtime import ConversationHost
from persona_runtime.foundation.models import RuntimeErrorBase, identifier
from persona_runtime.foundation.paths import RuntimePaths
from tests.test_community_200 import Recording


class CommunityWorld(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.game = self.root / "game"
        self.world = self.game / "saves" / "001"
        self.world.mkdir(parents=True)
        (self.world / "level.dat").write_bytes(b"0")
        (self.game / "config").mkdir()
        self.paths = RuntimePaths(self.root / "profile")
        initialize(self.paths, "700", "701", "7100", True)
        self.owner = identifier()
        self.mid = identifier()
        self.clock = 1000
        await self.launch()
        self.addAsyncCleanup(self.close)

    async def launch(self):
        w = self.w = open_work(self.paths, None, Recording())
        w.provider.attach(w)
        self.host = ConversationHost(w)
        self.pair = self.host.pairing = self.host.desktop.pairing = Pairing(
            self.host, bridge=self.root / "bridge", clock=lambda: self.clock
        )
        with patch("persona_runtime.channels.local.conversation_runtime.provider_for", return_value=None):
            await self.host.start()
        self.file = self.game / "config" / LINK

    async def close(self):
        await self.host.close()

    def select(self):
        state = self.pair.begin()
        offer = json.loads(self.pair.offer_file.read_bytes())
        self.assertEqual(state["code"], offer["code"])
        self.data = dict(
            id=offer["id"],
            owner=self.owner,
            maid=self.mid,
            root=str(self.world),
            dimension="minecraft:overworld",
            time=4,
            label="012",
            model="210.ysm",
        )
        return offer

    def connect(self, enabled=True):
        self.select()
        self.pair.propose("select", self.data)
        return self.pair.confirm(match=self.pair.status()["candidate"]["match"], control=enabled)

    async def test_attach_rename_restore_detach_and_repair(self):
        offer = self.select()
        async with aiohttp.ClientSession() as client:
            headers = {"Authorization": "Bearer " + offer["key"]}
            async with client.post(
                self.host.origin + "/pairing",
                json={"method": "select", "args": self.data},
                headers=headers,
            ) as res:
                self.assertEqual(res.status, 200)
                self.assertEqual((await res.json())["code"], offer["code"])
            self.assertFalse(self.file.exists())
            candidate = self.pair.status()["candidate"]
            self.assertEqual(candidate["model"], "210.ysm")
            with self.assertRaises(RuntimeErrorBase):
                self.pair.confirm(match="wrong", control=True)
            self.pair.confirm(match=candidate["match"], control=True)
            self.assertFalse(self.pair.offer_file.exists())
            async with client.post(
                self.host.origin + "/pairing",
                json={"method": "select", "args": self.data},
                headers=headers,
            ) as res:
                self.assertEqual(res.status, 403)
        pair = json.loads(self.file.read_bytes())
        self.assertEqual(pair["name"], "700")
        self.assertTrue(self.host.world.allow_control)
        self.assertTrue(self.host.minecraft)
        sid = self.host.minecraft.sid
        cid = self.w.conversation.id
        self.host.desktop.rpc(
            "save_card",
            dict(revision=current(self.w)["revision"], name="705", character="707", owner="702"),
        )
        self.assertEqual(json.loads(self.file.read_bytes())["name"], "705")
        self.pair.control(enabled=False)
        await self.close()
        self.assertFalse(self.file.exists())
        await self.launch()
        self.assertEqual(self.host.minecraft.sid, sid)
        self.assertFalse(self.host.world.allow_control)
        self.assertNotEqual(json.loads(self.file.read_bytes())["key"], pair["key"])
        self.pair.detach()
        self.assertFalse(self.file.exists())
        self.assertFalse((self.world / GUARD).exists())
        self.assertNotIn("minecraft", self.host.keys)
        self.assertFalse(self.w.provider.plans)
        self.connect()
        self.assertEqual(self.host.minecraft.sid, sid)
        self.pair.detach()
        self.mid = identifier()
        self.connect(False)
        self.assertNotEqual(self.host.minecraft.sid, sid)
        self.assertEqual(self.w.conversation.id, cid)
        self.assertNotEqual(self.host.world.binding, pair["binding"])

    async def test_expired_replaced_and_private_world(self):
        self.select()
        self.clock += 181
        with self.assertRaises(RuntimeErrorBase):
            self.pair.propose("select", self.data)
        self.select()
        with self.assertRaises(RuntimeErrorBase):
            self.pair.propose("select", self.data | {"owner": self.mid})
        self.pair.propose("select", self.data)
        previous = self.pair.status()["candidate"]
        self.world.rename(self.world.with_name("old"))
        self.world.mkdir()
        (self.world / "level.dat").write_bytes(b"0")
        with self.assertRaises(RuntimeErrorBase):
            self.pair.confirm(match=previous["match"], control=True)
        self.assertFalse((self.world / STAMP).exists())
        self.pair.rpc("pair_cancel", {})
        self.select()
        (self.world / "winefox-private.json").write_text("{}")
        with self.assertRaises(RuntimeErrorBase):
            self.pair.propose("select", self.data)

    async def test_transcribed_message_keeps_unknown_time_in_game_history(self):
        from persona_runtime.imports.companion_export import transcribe
        from persona_runtime.imports.companion_history import Plan, commit

        self.connect()
        link = self.host.world
        w = self.w
        win = transcribe("203", "203", [("user", "301"), ("persona", "302")])
        with w.store.connection(write=True) as db:
            preview = Plan(db, w.conversation.id, "20", [win])
            commit(db, w.pid, w.conversation.id, "20", [win], {}, preview.key)
        args = dict(
            binding=link.binding, controller=link.controller, epoch=identifier(), screen=identifier(),
            world=link.pair["world"], owner=self.owner, maid=self.mid,
        )
        for tick in (12, 13):
            view = dict(
                game_time=tick, server_tick=tick, maid_tick=tick, sitting=False, ordered=False,
                home=False, alive=True, owner_present=True, paused=False, schedule="ALL",
                area={}, dimension=self.data["dimension"], focus=True,
                position=[1, 2, 3], player_position=[1, 2, 4],
            )
            link.pulse(**args, state="running", seq=tick, view=view, window="owner")
        rows = self.host.minecraft.rpc("history", dict(args, scope="owner"))["messages"]
        self.assertEqual([m["text"] for m in rows], ["301", "302"])
        self.assertTrue(all(m["transcribed"] and m["timestamp"] == "" for m in rows))
        self.assertTrue(all("window" not in m for m in rows))
        link.pulse(**args, state="running", seq=14, view=view, window="private")
        self.assertFalse(self.host.minecraft.rpc("history", args)["messages"])

    async def test_isolated_restore_never_claims_original_game_or_changes_its_guard(self):
        from persona_runtime.persistence.conversation_backup import backup, restore, verify

        self.connect()
        lock_file = self.world / GUARD
        guard = lock_file.read_bytes()
        expected = self.w.conversation.id
        await self.close()
        self.assertFalse(self.file.exists())
        primary = self.paths
        source = primary.home / "backups" / backup(primary)
        self.paths = RuntimePaths(self.root / "other-home")
        restore(source, self.paths)
        await self.launch()
        self.assertEqual(self.w.conversation.id, expected)
        self.assertFalse(self.pair.status()["paired"])
        self.assertIsNone(self.host.world)
        self.assertFalse(self.file.exists())
        self.assertEqual(lock_file.read_bytes(), guard)
        self.assertEqual(verify(source)["identity"][1], expected)
        with self.w.store.connection() as db:
            self.assertFalse(db.execute("SELECT 1 FROM companion_worlds WHERE active OR control").fetchone())
            self.assertFalse(db.execute(
                "SELECT 1 FROM conversation_endpoints WHERE enabled=1 AND channel='minecraft'"
            ).fetchone())
        await self.close()
        self.paths = primary
        await self.launch()
        self.assertTrue(self.pair.status()["paired"])
        self.assertTrue(self.file.exists())
        self.assertEqual(lock_file.read_bytes(), guard)

    async def test_lost_world_does_not_block_desktop(self):
        self.connect()
        await self.close()
        self.world.rename(self.world.with_name("elsewhere"))
        await self.launch()
        self.assertTrue(self.pair.status()["problem"])
        self.assertFalse(self.host.world)
        self.assertEqual(self.w.history()["messages"], [])
        self.pair.detach()
        self.assertFalse(self.pair.status()["paired"])
