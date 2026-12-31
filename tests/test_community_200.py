"""No real provider, private role, game or browser is needed for these tests."""

import tempfile
import unittest
from pathlib import Path

from persona_runtime.persistence.chat_record_store import integrity
from persona_runtime.community_launch import (
    initialize,
    open_work,
)
from persona_runtime.channels.desktop.conversation_host import Desktop
from persona_runtime.foundation.models import RuntimeErrorBase, identifier
from persona_runtime.foundation.paths import RuntimePaths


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

    async def test_scope_and_reconfiguration(self):
        from unittest.mock import patch

        from persona_runtime.providers.community_models import change_settings, describe

        initialize(self.paths, "700", "701", "7100", True)
        work = open_work(self.paths, None)
        work.provider.attach(work)
        old = describe(work)
        base = dict(
            revision=old["revision"],
            consent=True,
            key="",
            base_url="https://example.org/v1",
            model="custom",
            jev_enabled=False,
        )
        with self.assertRaisesRegex(RuntimeErrorBase, "new_key_required"):
            await change_settings(work, **base)
        self.assertEqual(describe(work), old)
        with self.assertRaises(RuntimeErrorBase):
            await change_settings(work, **(base | {"consent": False, "key": "3100"}))
        with self.assertRaises(RuntimeErrorBase):
            await change_settings(work, **(base | {"base_url": "http://example.org", "key": "3100"}))
        with patch("persona_runtime.providers.community_models.Transport", side_effect=ValueError):
            with self.assertRaises(ValueError):
                await change_settings(work, **(base | {"key": "3100"}))
        self.assertEqual(describe(work), old)
        work.client("desktop").check_read()
        data = await change_settings(work, **(base | {"key": "3100"}))
        self.assertEqual(data["model"], "custom")
        self.assertNotIn("3100", str(data))
        with self.assertRaisesRegex(RuntimeErrorBase, "settings_changed"):
            await change_settings(work, **base)
        await work.close()
        reopened = open_work(self.paths, None)
        self.assertEqual(describe(reopened), data)
        await reopened.close()

    async def test_two_independent_transports(self):
        import asyncio

        from aiohttp import web

        from persona_runtime.providers.community_models import change_settings, describe

        calls = []

        async def writer(request):
            data = await request.json()
            calls.append(("w", request.path, request.headers["Authorization"], data))
            return web.json_response(
                {"model": data["model"], "choices": [{"message": {"content": " 801\n… "}}]}
            )

        async def route(request):
            data = await request.json()
            calls.append(("j", request.path, request.headers["Authorization"], data))
            answers = {}
            for name, question in data["questions"].items():
                selection = "sit" if name == "action" else "none"
                answers[name] = {
                    "choice": selection,
                    "type": "choice",
                    "probabilities": {x: int(x == selection) for x in question["criteria"]},
                }
            return web.json_response({"model": data["model"], "answers": answers})

        urls = []
        for path, fn in (("/compat/chat/completions", writer), ("/jev/systemone", route)):
            app = web.Application()
            app.router.add_post(path, fn)
            runner = web.AppRunner(app, access_log=None)
            await runner.setup()
            self.addAsyncCleanup(runner.cleanup)
            await web.TCPSite(runner, "127.0.0.1", 0).start()
            urls.append("http://127.0.0.1:" + str(runner.addresses[0][1]) + path)
        initialize(
            self.paths,
            "700",
            "701",
            "7100",
            True,
            base_url=urls[0],
            model="custom-a",
            jev_enabled=True,
            jev_url=urls[1],
            jev_key="7101",
            jev_model="custom-jev",
        )
        work = open_work(self.paths, None)
        self.addAsyncCleanup(work.close)
        work.provider.attach(work)

        async def speak(n):
            client = work.client("desktop")
            receipt = client.submit(n, n)
            batch = work.ingress.get(receipt["batch_id"])
            work.ingress.action(batch["id"], "seal", batch["revision"], identifier(), work.pid)
            await work.chat.wait()
            if work.provider.jobs:
                await asyncio.gather(*work.provider.jobs)
            status = client.status(n)
            self.assertEqual(status["state"], "pending")
            args = (n, status["publication_id"], status["revision"], identifier())
            result = client.take(*args)
            self.assertEqual(result["text"], " 801\n… ")
            for state in ("collected", "relayed"):
                client.confirm(*args, result["digest"], state)

        await speak("100")
        self.assertEqual([r[0] for r in calls], ["w"])
        self.assertIsNone(describe(work)["last_decision"])
        # Exercise the configured route independently. With no world the writer is the only caller.
        decision, _ = await work.provider.client.decide(
            "10", {"scene": {}, "current": [{"text": "100"}], "recent": []}
        )
        self.assertEqual(len(calls), 2)
        self.assertEqual(decision["action"], "sit")
        j, w = sorted(calls)
        self.assertEqual(w[:3], ("w", "/compat/chat/completions", "Bearer 7100"))
        self.assertEqual(j[:3], ("j", "/jev/systemone", "Bearer 7101"))
        self.assertEqual(w[3]["model"], "custom-a")
        self.assertEqual(j[3]["model"], "custom-jev")
        self.assertNotIn("thinking", w[3])
        self.assertNotIn("messages", j[3])
        self.assertEqual(set(j[3]["state"]), {"scene", "recent", "current"})
        await change_settings(
            work, revision=1, consent=True, key="", base_url=urls[0], model="custom-b", jev_enabled=False
        )
        await speak("101")
        self.assertEqual(len(calls), 3)
        self.assertEqual(calls[-1][3]["model"], "custom-b")
        self.assertIn("100", [m["content"] for m in calls[-1][3]["messages"]])
        self.assertEqual(len(work.history()["messages"]), 4)
