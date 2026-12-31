"""Profile review, consent, model routing, rollback and recovery for the Windows host."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from persona_runtime.dialogue.companion import companion_card as cards
from persona_runtime.dialogue.companion.community_action_tool import choices, wire
from persona_runtime.community_launch import initialize, open_work, own_texts, private
from persona_runtime.dialogue.companion.companion_identity import current, revise
from persona_runtime.imports.companion_intake import Intake
from persona_runtime.persistence.conversation_backup import backup, restore
from persona_runtime.foundation.models import RuntimeErrorBase
from persona_runtime.foundation.paths import RuntimePaths
from tests.test_community_200 import Recording
from tests.test_companion_history import batch, pack


class Drafts(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.paths = RuntimePaths(self.root / "home")

    def open(self, paths=None):
        host = open_work(paths or self.paths, None, Recording())
        host.provider.attach(host)
        self.addAsyncCleanup(host.close)
        return host

    async def preview(self, intake, n):
        index = await intake.dispatch(
            "upload", {"bytes": pack({"1": batch(n), "2": batch(2), "3": batch(20)})}
        )
        t = dict(ticket=index["ticket"])
        p = await intake.dispatch("preview", t | dict(choices=[{"id": "1"}, {"id": "2"}], source="123"))
        return dict(t, plan=p["plan"])

    async def test_create_add_adopt_restore_preserves_context(self):
        intake = Intake()
        base = await self.preview(intake, 4)
        options = dict(key="730", model="800", base_url="http://127.0.0.1:9811")
        with self.assertRaisesRegex(RuntimeErrorBase, "model_consent_required"):
            await intake.dispatch("create", base | options)
        result = {"name": "706", "character": "700\\n800", "questions": [], "sources": [1, 2, 9]}
        with patch.object(cards, "call", AsyncMock(return_value=(result, {"total_tokens": 23}))) as call:
            first = await intake.dispatch("create", base | options | {"consent": True})
            await intake.dispatch("create", base | options | {"consent": True})
            self.assertEqual(call.await_count, 1)
            self.assertEqual(len(call.await_args.args[2]["lines"]), 6)
            self.assertEqual(first["sources"], [1, 2])
        self.assertFalse(self.paths.home.exists())
        initialize(
            self.paths,
            first["name"],
            first["character"],
            "713",
            True,
            _history=intake.setup_choice(**base),
        )
        w = self.open()
        old = current(w)
        ui = Intake(w)
        self.assertEqual(len(w.history()["messages"]), 6)
        p = await self.preview(ui, 6)
        selection = p | dict(consent=True, revision=old["revision"])
        with patch.object(cards, "call", AsyncMock()) as mock:
            done = await ui.dispatch("commit", selection)
            self.assertEqual(done["added"], 2)
            self.assertEqual(await ui.dispatch("commit", selection), done)
            self.assertFalse(mock.await_count)
        response = {
            "suggestions": [
                {"before": "700", "after": "707", "sources": [1]},
                {"before": "800", "after": "808", "sources": [2]},
            ]
        }
        with patch.object(cards, "call", AsyncMock(return_value=(response, {}))) as call:
            r = await ui.dispatch(
                "changes", dict(consent=True, batch=done["batch"], revision=old["revision"])
            )
            self.assertEqual(len(call.await_args.args[2]["lines"]), 2)
        self.assertEqual(current(w), old)
        s = await ui.dispatch("adopt", {"key": r["key"], "selected": [{"index": 1, "after": "809"}]})
        self.assertEqual(s["character"], "700\\n809")
        self.assertEqual(w.provider.client.texts.character, s["character"])
        before = w.history()["messages"]
        await w.close()
        location = self.paths.home / "backups" / backup(self.paths)
        second = RuntimePaths(self.root / "second")
        restore(location, second)
        recovered = self.open(second)
        self.assertEqual(current(recovered), s)
        self.assertEqual(recovered.history()["messages"], before)
        self.assertEqual(w.conversation.id, recovered.conversation.id)
        restored = revise(
            recovered,
            revision=s["revision"],
            restore=old["version"],
            name=old["name"],
            character=old["character"],
        )
        self.assertEqual(restored["character"], old["character"])
        self.assertEqual(len(restored["versions"]), 3)
        self.assertEqual(recovered.history()["messages"], before)

    async def test_interrupted_settings_and_concurrent_edits(self):
        initialize(self.paths, "700", "701", "702", True)
        w = self.open()
        old = current(w)
        with patch(
            "persona_runtime.dialogue.companion.companion_identity.authority",
            side_effect=[True, RuntimeErrorBase("failure")],
        ):
            with self.assertRaisesRegex(RuntimeErrorBase, "failure"):
                revise(w, revision=old["revision"], name="710", character="712")
        self.assertEqual(current(w), old)
        self.assertEqual(private(self.paths.home / "private/character.json"), ["700", "701"])
        revise(w, revision=old["revision"], name="710", character="712")
        with self.assertRaisesRegex(RuntimeErrorBase, "settings_changed"):
            revise(w, revision=old["revision"], name="711", character="713")

    async def test_cancelled_batch_resumes_without_repeating_completed_parts(self):
        job = cards.DraftJob()
        calls = []

        async def call(model, kind, data):
            calls.append(kind)
            if len(calls) == 1:
                job.cancelled = True
            if kind == "observe":
                return {"notes": "12", "sources": [1]}, {}
            return {"name": "34", "character": "56"}, {}

        with patch.object(cards, "call", call):
            data = [{"id": i, "text": str(i) * 11000} for i in range(5)]
            with self.assertRaisesRegex(RuntimeErrorBase, "card_cancelled"):
                await job.run({"base_url": "000", "name": "100"}, data)
            self.assertEqual(len(job.done), 1)
            result = await job.run({"base_url": "000", "name": "100"}, data)
            self.assertEqual(result["name"], "34")
            self.assertEqual(len(calls), job.total)

    async def test_single_key_parameters_are_not_reply_constraints(self):
        cfg = own_texts("700", "701")
        questions = {k: dict(v, type="choice") for k, v in cfg.rules.items() if k != "writer"}
        req = wire({"base_url": "https://api.deepseek.com", "name": "deepseek-flash"}, {}, questions)
        self.assertTrue(req["tools"][0]["function"]["strict"])
        self.assertNotIn("701", req["messages"][0]["content"])
        args = {"action": "sheep", "count": "2"}
        fn = {"name": "record_action", "arguments": json.dumps(args)}
        call = {"type": "function", "function": fn}
        result = {"choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [call]}}]}
        self.assertEqual(choices(result, cfg.rules), args)
        for bad in (
            "{}",
            '{"action":"sit","action":"stand","count":"none"}',
            '{"action":"sheep","count":"53"}',
            '{"action":"other","count":"none"}',
        ):
            fn["arguments"] = bad
            with self.assertRaises(RuntimeErrorBase):
                choices(result, cfg.rules)
        variant = wire({"base_url": "http://127.0.0.1:8010", "name": "700"}, {}, questions)
        self.assertNotIn("strict", variant["tools"][0]["function"])
        self.assertNotIn("thinking", variant)
