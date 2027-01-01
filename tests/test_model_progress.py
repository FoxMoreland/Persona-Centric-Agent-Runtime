"""Encrypted first-run and existing-instance analysis with synthetic IDs."""

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from persona_runtime.community_launch import initialize, open_work
from persona_runtime.dialogue.companion import companion_card as cards
from persona_runtime.dialogue.companion.companion_identity import current
from persona_runtime.foundation.models import RuntimeErrorBase
from persona_runtime.foundation.paths import RuntimePaths
from persona_runtime.imports.analysis_progress import TTL, Progress
from persona_runtime.imports.companion_intake import Intake
from persona_runtime.persistence.conversation_backup import backup, restore
from tests.test_companion_history import batch, pack


class Checkpoints(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.paths = RuntimePaths(self.root / "home")
        self.pending = self.root / "pending"
        self.options = {"key": "793114115", "base_url": "http://127.0.0.1:9811/v1", "model": "800"}

    async def initial(self, intake, n=3):
        doc = await intake.dispatch("upload", {"bytes": pack({"1": batch(n)})})
        preview = await intake.dispatch(
            "preview", {"ticket": doc["ticket"], "source": "90", "choices": [{"id": "1"}]}
        )
        return {"ticket": doc["ticket"], "plan": preview["plan"], "consent": True}

    async def test_8_segments_interrupted_resume_or_restart(self):
        rows = [{"id": i, "text": str(i) * 12000} for i in range(1, 9)]
        self.assertEqual(len(list(cards.pack(rows))), 8)
        model = cards.setup_model(self.options["base_url"], self.options["model"], self.options["key"])
        first = Intake(pending_dir=self.pending)
        calls = []

        async def response(_, stage, data):
            calls.append(stage)
            if len(calls) == 5:
                raise RuntimeErrorBase("card_call_unconfirmed")
            if stage == "observe":
                return {"notes": "81111444", "sources": []}, {}
            return {"name": "700", "character": "701"}, {}

        with patch.object(cards, "call", response):
            with self.assertRaisesRegex(RuntimeErrorBase, "card_call_unconfirmed"):
                await first._analyse(model, rows, batch="101")
            (record,) = first.progress.listing()
            self.assertEqual(record["pending"]["index"], 5)
            self.assertEqual(record["done"], 4)
            self.assertNotIn("81111444", first.progress.path(record["id"]).read_text())
            doc = first.progress.read(record["id"])
            self.assertNotIn("793114115", json.dumps(doc))
            self.assertNotIn("111111111111111111111111", json.dumps(doc))
            second = Intake(pending_dir=self.pending)
            with self.assertRaisesRegex(RuntimeErrorBase, "progress_choice_required"):
                await second._analyse(model, rows, batch="101")
            with self.assertRaisesRegex(RuntimeErrorBase, "progress_unconfirmed"):
                await second._analyse(model, rows, batch="101", options={"choice": "resume"})
            changed = dict(model, name="801")
            result = await second._analyse(
                changed, rows, batch="101", options={"choice": "resume", "confirm_unknown": True}
            )
            self.assertEqual(result["name"], "700")
            self.assertEqual(calls.count("observe"), 9)
            self.assertEqual(second.progress.listing(), [])

    def test_expiry_dependency_and_late_result(self):
        now = [10]
        store = Progress(self.pending, clock=lambda: now[0])
        rec = store.start(source="1", batch="2", ids=["21", "22"], card="3", service={})
        a, b = {"notes": "04"}, {"notes": "05"}
        for n, result in enumerate((a, b), 1):
            data = {"lines": [{"id": n}]}
            rec.before("observe", data, 4)
            rec.after("observe", data, result)
        data = {"notes": [a, b]}
        rec.before("observe", data, 4)
        rec.after("observe", data, {"notes": "06"})
        store.invalidate({"21"})
        self.assertEqual(store.listing()[0]["done"], 1)
        self.assertNotIn("06", [i["result"]["notes"] for i in store.read(rec.id)["completed"].values()])
        with self.assertRaisesRegex(RuntimeErrorBase, "card_cancelled"):
            rec.after("observe", data, a)
        now[0] += TTL - 1
        self.assertEqual(store.listing()[0]["expires"], 10 + TTL)
        now[0] += 1
        self.assertFalse(store.listing())
        self.assertFalse(store.path(rec.id).exists())

    async def test_first_run_draft_transfers_without_extra_account(self):
        intake = Intake(pending_dir=self.pending)
        view = await intake.dispatch("model_begin", self.options)
        self.assertFalse(self.paths.home.exists())
        pending = await intake.dispatch(
            "model_preview",
            {
                "revision": view["revision"],
                "change": {"kind": "model", "connection": "main", "name": "911"},
            },
        )
        await intake.dispatch("model_apply", {"ticket": pending["ticket"]})
        select = await intake.dispatch(
            "model_preview",
            {
                "revision": 2,
                "change": {
                    "kind": "profile",
                    "profile": "advanced",
                    "activate": True,
                    "tasks": {"analysis": {"model": pending["target"]}},
                },
            },
        )
        await intake.dispatch("model_apply", {"ticket": select["ticket"], "consent": True})
        sent = []

        async def complete(plan, key, payload, guard, timeout):
            guard()
            sent.append(plan["name"])
            data = {
                "choices": [{"message": {"content": json.dumps({"name": "21", "character": "22"})}}],
                "usage": {"total_tokens": 25},
            }
            return data, json.dumps(data)

        with patch.object(intake.manager.clients, "request", complete):
            selected = await self.initial(intake)
            await intake.dispatch("create", selected | self.options | {"profile_revision": 3})
        self.assertEqual(sent, ["911"])
        self.assertFalse(self.paths.home.exists())
        initialize(self.paths, "21", "22", consent=True, _draft=intake.manager.work, **self.options)
        await intake.manager.close()
        w = open_work(self.paths, None)
        self.addAsyncCleanup(w.close)
        w.provider.attach(w)
        view = w.models.view()
        self.assertEqual(view["effective"]["advanced"]["analysis"][0]["name"], "911")
        self.assertEqual(w.models.usage()["tokens"], 25)
        self.assertTrue(view["effective"]["advanced"]["analysis"][0]["authorized"])

    async def test_switch_does_not_prevent_adoption(self):
        initialize(self.paths, "700", "701", consent=True, **self.options)
        w = open_work(self.paths, None)
        self.addAsyncCleanup(w.close)
        w.provider.attach(w)
        intake = Intake(w)
        pick = await self.initial(intake)
        result = await intake.dispatch("commit", pick | {"revision": 1})
        active, release = asyncio.Event(), asyncio.Event()

        async def complete(plan, key, payload, guard, timeout):
            active.set()
            await asyncio.wait_for(release.wait(), 5)
            guard()
            value = {"suggestions": [{"before": "701", "after": "702", "sources": [1]}]}
            data = {"choices": [{"message": {"content": json.dumps(value)}}]}
            return data, json.dumps(data)

        with patch.object(w.models.clients, "request", complete):
            pending = asyncio.create_task(
                intake.dispatch("changes", {"consent": True, "batch": result["batch"], "revision": 1})
            )
            await asyncio.wait_for(active.wait(), 5)
            diff = w.models.preview(
                revision=1, change={"kind": "profile", "profile": "advanced", "activate": True}
            )
            await w.models.apply(ticket=diff["ticket"])
            release.set()
            suggestions = await pending
        await intake.dispatch("adopt", {"key": suggestions["key"], "selected": [{"index": 0}]})
        self.assertEqual(current(w)["character"], "702")
        self.assertEqual(w.models.usage()["attempts"], 1)
        self.assertEqual(intake.progress.listing(), [])

    async def test_snapshot_is_not_authorization(self):
        initialize(self.paths, "700", "701", consent=True, **self.options)
        dest = self.root / "restored"
        restore(self.paths.home / "backups" / backup(self.paths), RuntimePaths(dest))
        work = open_work(RuntimePaths(dest), None)
        self.addAsyncCleanup(work.close)
        work.provider.attach(work)
        self.assertFalse(work.models.view()["connections"]["main"]["has_key"])
        with self.assertRaisesRegex(RuntimeErrorBase, "new_key_required"):
            work.models.preview(revision=1, change={"kind": "enabled", "id": "main", "enabled": True})
        with self.assertRaisesRegex(RuntimeErrorBase, "connection_disabled"):
            await work.provider.client.speak("820", {"current": [], "recent": []})
