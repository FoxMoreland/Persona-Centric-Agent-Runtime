"""Whole-body delivery and action independence, on an isolated archive and an in-process wire."""

import asyncio
import sys
from pathlib import Path
from unittest.mock import patch

from persona_runtime.channels.local.local_service import Desktop
from persona_runtime.foundation.paths import RuntimePaths
from persona_runtime.persistence.transcript import TranscriptService
from persona_runtime.providers.winefox_models import Transport
from tests.test_local_minecraft import MC, GameCase


class Fake:
    def __init__(self):
        self.answer = "idle"
        self.body = "（♪）\n\n…！！～ 🦊"
        self.wait = None
        self.texts = []
        self.decisions = []
        self.error = False

    async def decide(self, tid, ctx):
        self.decisions.append(ctx)
        if self.wait:
            await self.wait.wait()
        if self.error:
            raise TimeoutError()
        return {"action": self.answer}, {}

    async def speak(self, tid, ctx):
        self.texts.append(ctx)
        return self.body, {}

    async def close(self):
        pass


class Live(GameCase):
    def setUp(self):
        if (
            "winefox_profile" not in sys.modules
            and (Path(__file__).resolve().parents[2] / "WineFox-Dev/Live").is_dir()
        ):
            sys.path.append(str(Path(__file__).resolve().parents[2] / "WineFox-Dev/Live"))
        super().setUp()
        import winefox_profile as setup

        self.paths = RuntimePaths(self.paths.home.parent / "voice")
        self.provider = Fake()
        texts = setup.edition()
        self.pair = setup.create_live(self.paths, texts, {"ds": "1101", "jev": "1102"})
        self.w = setup.open_live(self.paths, texts, self.provider)
        self.c = self.w.client("codex")
        self.d = self.w.client("desktop")
        self.ui = Desktop(self.w)
        self.api = TranscriptService(self.w.store)
        self.start()
        self.w.provider.attach(self.w, self.world)
        self.world.control(True, self.epoch)
        self.addAsyncCleanup(self.w.close)

    async def test_writer_reaches_desktop_before_decision_returns(self):
        hold = self.provider.wait = asyncio.Event()
        try:
            tid = await asyncio.wait_for(self.finish(self.d.submit("11", "1")), 10)
            lease = self.desktop_offer(tid)
            self.assertEqual(lease[2]["body"], self.provider.body)
            self.desktop_ack(lease)
            self.assertTrue(self.w.provider.jobs)
            self.assertEqual(self.w.history()["messages"][-1]["text"], self.provider.body)
        finally:
            hold.set()

    async def test_jev_failure_does_not_change_writer(self):
        self.provider.error = True
        self.provider.body = "  …？！\n\n（・ω・）  "
        await self.finish(self.c.submit("12", "2"))
        self.assertEqual(self.deliver("12")["text"], self.provider.body)
        self.assertEqual(len(self.provider.texts), 1)
        self.assertEqual(len(self.provider.decisions), 1)

    async def test_minecraft_long_text_needs_no_scroll_ack(self):
        self.provider.body = ("01！\n\n（02）🦊" * 180) + "\n...  "
        tid = await self.finish(self.send(MC, "mc-3", "3"))
        ticket = self.take(MC, "mc-3", tid)
        self.assertEqual(self.rpc("presented", **ticket, frames=1)["state"], "presented")
        self.assertEqual(self.texts("private")[-1], self.provider.body)
        self.assertTrue(self.rpc("presented", **ticket, frames=1)["already_applied"])

    async def test_late_action_cannot_override_a_new_message(self):
        self.provider.answer = "sit"
        hold = self.provider.wait = asyncio.Event()
        try:
            await self.finish(self.c.submit("14", "4"))
            self.deliver("14")
            self.d.submit("15", "5")
            self.assertTrue(self.w.provider.jobs)
        finally:
            hold.set()
        await asyncio.gather(*self.w.provider.jobs)
        with self.world.db(False) as db:
            self.assertFalse(db.execute("SELECT * FROM commands").fetchall())

    async def test_unsupported_action_isolated_from_text(self):
        self.provider.answer = "601"
        await self.finish(self.c.submit("16", "6"))
        self.assertEqual(self.deliver("16")["text"], self.provider.body)
        with self.world.db(False) as db:
            self.assertFalse(db.execute("SELECT * FROM commands").fetchall())

    async def test_closed_world_keeps_dialogue(self):
        self.pulse("closed")
        self.provider.answer = "follow"
        await self.finish(self.c.submit("17", "7"))
        self.assertEqual(self.deliver("17")["text"], self.provider.body)
        with self.world.db(False) as db:
            self.assertFalse(db.execute("SELECT * FROM commands").fetchall())
            self.assertEqual(db.execute("SELECT status FROM body_plans").fetchone()[0], "blocked")

    async def test_no_output_limits_no_style_packet_or_repair(self):
        t = object.__new__(Transport)
        import winefox_profile

        t.texts = winefox_profile.edition()

        async def send(kind, tid, payload):
            self.assertNotIn("max_tokens", payload)
            self.assertNotIn("response_format", payload)
            self.assertEqual(payload["messages"][-1]["content"], "8")
            return self.provider.body, {}

        with patch.object(t, "request", send):
            out = await t.speak("18", {"current": [{"text": "8"}], "recent": []})
            self.assertEqual(out[0], self.provider.body)

    async def test_cross_entry_preserves_latest_answer_and_role(self):
        self.c.submit("20", "10")
        tid = await self.finish(self.send(MC, "mc-21", "11"))
        ticket = self.take(MC, "mc-21", tid)
        self.rpc("presented", **ticket, frames=1)
        self.assertEqual([r["entry"] for r in self.provider.texts[0]["current"]], ["codex", MC])
        self.assertEqual(self.c.status("20")["state"], "continued")
        await self.finish(self.c.submit("22", "12"))
        self.assertEqual(
            [r["text"] for r in self.provider.texts[-1]["recent"]], ["10", "11", self.provider.body]
        )
        self.assertEqual(self.deliver("22")["text"], self.provider.body)

    async def test_pure_whitespace_is_also_her_text(self):
        for i, body in enumerate((" \t\n　 ", "\n", "")):
            self.provider.body = body
            key = "space-" + str(i)
            await self.finish(self.c.submit(key, str(i + 1)))
            self.assertEqual(self.deliver(key)["text"], body)
        self.assertEqual(len(self.provider.texts), 3)

    async def test_entire_desktop_paragraph_bypasses_splitters(self):
        self.provider.body = ("  …！？　\n\n 🦊\t" * 2000) + "  "
        with (
            patch("persona_runtime.learning.expression_sources.protected", side_effect=AssertionError),
            patch("persona_runtime.dialogue.replies.im_punctuation.outbound_bubbles", side_effect=AssertionError),
            patch("persona_runtime.dialogue.replies.scene_style.short_frames", side_effect=AssertionError),
            patch("persona_runtime.learning.expression_utterance_publication.MAX_BUBBLE_CHARS", object()),
            patch("persona_runtime.retrieval.private_lookup.waiting_for_notice_display", side_effect=AssertionError),
        ):
            tid = await self.finish(self.d.submit("no-split", "2"))
            lease = self.desktop_offer(tid)
            self.assertEqual(lease[2]["body"], self.provider.body)
            self.desktop_ack(lease)
            self.assertEqual(self.w.history()["messages"][-1]["text"], self.provider.body)

    async def test_scene_read_failure_does_not_prevent_chat(self):
        import sqlite3

        with patch.object(self.w.provider, "game_context", side_effect=sqlite3.OperationalError):
            await self.finish(self.c.submit("no-scene", "2"))
            self.assertEqual(self.deliver("no-scene")["text"], self.provider.body)
            self.assertEqual(self.provider.texts[0]["scene"], {})
        self.assertEqual(len(self.provider.texts), 1)

    async def test_opening_latest_window_can_receive_a_reply_left_unclaimed(self):
        from persona_runtime.foundation.models import identifier

        tid = await self.finish(self.send(MC, "mc-left-early", "21"))
        self.pulse(screen=None)
        self.game.reconcile()
        self.screen = identifier()
        self.pulse()
        private = self.rpc("history", scope="private")["messages"]
        self.assertTrue(any(m["state"] == "pending" and m["channel"] == MC for m in private))
        pending = self.rpc("pending")
        self.assertEqual(pending["request_id"], "mc-left-early")
        ticket = self.take(MC, pending["request_id"], tid)
        self.rpc("presented", **ticket, frames=1)
        self.assertEqual(self.rpc("pending")["state"], "none")
        self.assertEqual(len(self.provider.texts), 1)

    async def test_writer_transports_unusual_complete_content_without_editorial_checks(self):
        import json
        from unittest.mock import Mock

        from persona_runtime.providers import winefox_models as models

        t = object.__new__(Transport)
        import winefox_profile

        t.texts = winefox_profile.edition()
        t.config = self.w.config
        t.binding = self.w.provider.auth["providers"]
        t.path = Mock()
        t.path.open.side_effect = OSError("timing unavailable")
        sentence = (" 🦊 \n\n" * 140000) + "  …\t"

        class Response:
            status = 200

            async def __aenter__(inner):
                return inner

            async def __aexit__(inner, *args):
                return False

            async def read(inner):
                return json.dumps(
                    {
                        "model": "alternate_echo",
                        "usage": "unknown",
                        "choices": [{"message": {"content": sentence}, "finish_reason": "length"}],
                    }
                ).encode()

        t.ds = Mock(closed=False)
        t.ds.post.return_value = Response()
        with patch.object(models, "outbound_proxy", return_value="http://127.0.0.1:9100"):
            body, usage = await t.request("writer", "23", {})
        self.assertEqual(body, sentence)
        self.assertEqual(usage, {})
        t.ds.post.assert_called_once()

    def test_scene_observes_game_time_and_progress_without_machine_ids(self):
        import winefox_profile

        words = winefox_profile.edition()
        view = {
            "world": "running",
            "control": True,
            "distance": 2.6,
            "daytime": 14000,
            "sitting": False,
            "main_hand": "minecraft:netherite_sword",
            "nearby": {"cow": 0, "sheep": 2},
        }
        text = words.surroundings(MC, view)
        self.assertIn(words.scene["times"][3], text)
        self.assertIn(words.scene["only_sheep"].format(sheep=2), text)
        self.assertNotIn("minecraft:netherite_sword", text)
        view["world"] = "closed"
        self.assertNotIn(words.scene["times"][3], words.surroundings("desktop", view))

    def test_resuming_same_animal_without_new_total_keeps_previous_count(self):
        from persona_runtime.foundation.models import identifier

        h = self.w.provider.plans.tasks
        h.order(identifier(), {"intent": "delegate", "target": "sheep", "count": 3})
        h.order(identifier(), {"intent": "pause"})
        act = self.w.provider.select({"action": "sheep", "count": "none"})
        self.assertEqual(act["intent"], "resume")
        self.assertEqual(h.order(identifier(), act)["task"]["goal"], 3)
        self.assertEqual(self.w.provider.select({"action": "cow", "count": "none"})["count"], None)

    async def test_incremental_workbench_receives_voice_without_reloading(self):
        from persona_runtime.channels.desktop.workbench_timeline import page

        ready = asyncio.Event()
        release = asyncio.Event()
        original = self.provider.speak

        async def hold(tid, frame):
            ready.set()
            await release.wait()
            return await original(tid, frame)

        args = (self.w.store, self.w.pid, self.w.sid)
        with patch.object(self.provider, "speak", hold):
            self.c.submit("delta-c", "1")
            tid = self.seal(self.d.submit("delta-d", "2"))
            try:
                await asyncio.wait_for(ready.wait(), 10)
                prior = page(*args)
                self.assertFalse(prior["turns"][-1]["desktop_publications"])
            finally:
                release.set()
            await self.w.chat.wait()
        updated = page(*args, version=prior["version"])
        self.assertGreater(updated["version"], prior["version"])
        self.assertFalse(updated["reset"])
        self.assertEqual(updated["turns"][-1]["desktop_publications"][0]["state"], "pending")
        self.assertEqual(self.c.status("delta-c")["state"], "continued")
        lease = self.desktop_offer(tid)
        self.assertEqual(lease[2]["body"], self.provider.body)
        self.desktop_ack(lease)
        self.assertEqual(len(self.provider.texts), 1)

    async def test_jev_gets_owner_references_without_the_fictional_action(self):
        for number in ("31", "32", "33", "34"):
            await self.finish(self.c.submit("m" + number, number))
            self.deliver("m" + number)
        short = self.provider.decisions[-1]
        self.assertEqual([m["text"] for m in short["recent"]], ["32", "33"])
        self.assertEqual([m["text"] for m in short["current"]], ["34"])
        self.assertTrue(all(m["sender"] and m["timestamp"] for m in short["recent"]))
        self.assertEqual(
            [m["text"] for m in self.provider.texts[-1]["recent"]],
            ["31", self.provider.body, "32", self.provider.body, "33", self.provider.body],
        )

    async def test_writer_keeps_sender_clock_and_verbatim_body_for_every_origin(self):
        import json

        import winefox_profile

        self.c.submit("mix-1", "31")
        tid = await self.finish(self.send(MC, "mc-mix-2", "32"))
        self.rpc("presented", **self.take(MC, "mc-mix-2", tid), frames=1)
        await self.finish(self.d.submit("mix-3", "33"))
        t = object.__new__(Transport)
        t.texts = winefox_profile.edition()
        frame = self.provider.texts[-1]
        lines = frame["recent"] + frame["current"]

        async def send(kind, tid, payload):
            messages = payload["messages"]
            rows = [m for m in messages if m["role"] != "system"]
            self.assertEqual([m["content"] for m in rows], ["31", "32", self.provider.body, "33"])
            self.assertEqual([m["name"] for m in rows], [m["sender"].replace(".", "_") for m in lines])
            self.assertEqual([m["role"] for m in rows], ["user", "user", "assistant", "user"])
            self.assertEqual(
                json.loads(messages[1 + len(frame["recent"])]["content"])["message_times"],
                [[m["entry"], m["timestamp"], m["time_source"]] for m in lines],
            )
            return self.provider.body, {}

        with patch.object(t, "request", send):
            await t.speak("mix", frame)

    def test_cancelled_job_stays_available_in_the_panel_without_following_her_into_chat(self):
        from persona_runtime.foundation.models import identifier

        h = self.w.provider.plans.tasks
        h.order(identifier(), {"intent": "delegate", "target": "cow", "count": 2})
        self.assertEqual(self.w.provider.game_context([])["task"]["status"], "running")
        h.order(identifier(), {"intent": "cancel"})
        self.assertNotIn("task", self.w.provider.game_context([]))
        self.assertEqual(h.public()["status"], "cancelled")

    def test_last_success_is_current_only_until_the_next_exchange(self):
        from persona_runtime.dialogue.winefox_decisions import current_commission

        task = {
            "animal": "sheep",
            "goal": 2,
            "done": 2,
            "remaining": 0,
            "status": "completed",
            "phase": "goal",
            "changed": 1001000,
        }
        previous = [{"role": "user", "timestamp": "1970-01-01T08:16:40.000+08:00"}]
        self.assertEqual(current_commission(task, previous)["done"], 2)
        previous.append({"role": "user", "timestamp": "1970-01-01T08:16:44.000+08:00"})
        self.assertIsNone(current_commission(task, previous))
        self.assertEqual(current_commission(task | {"status": "paused"}, previous)["status"], "paused")

    async def test_earlier_game_message_survives_a_longer_desktop_exchange_and_restart(self):
        import winefox_profile as setup

        tid = await self.finish(self.send(MC, "mc-early", "5000"))
        self.rpc("presented", **self.take(MC, "mc-early", tid), frames=1)
        for i in range(1, 7):
            key = f"exchange-{i}"
            tid = await self.finish(self.d.submit(key, str(5000 + i)))
            self.desktop_ack(self.desktop_offer(tid))
        await self.w.close()
        self.w = setup.open_live(self.paths, setup.edition(), self.provider)
        self.c = self.w.client("codex")
        self.start()
        self.w.provider.attach(self.w, self.world)
        self.addAsyncCleanup(self.w.close)
        await self.finish(self.c.submit("exchange-again", "5010"))
        self.deliver("exchange-again")
        recent = self.provider.texts[-1]["recent"]
        self.assertEqual(
            [item["text"] for item in recent if item["role"] == "user"], [str(5000 + i) for i in range(7)]
        )
        self.assertEqual(recent[0]["entry"], MC)
        self.assertEqual([m["text"] for m in self.provider.decisions[-1]["recent"]], ["5005", "5006"])
