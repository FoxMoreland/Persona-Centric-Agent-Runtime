"""Community traffic against loopback endpoints. Numeric fixtures only."""

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from aiohttp import web

from persona_runtime.community_launch import initialize, open_work
from persona_runtime.foundation.models import RuntimeErrorBase, identifier
from persona_runtime.foundation.paths import RuntimePaths
from persona_runtime.providers.management import usage
from persona_runtime.providers.management.clients import Failure
from persona_runtime.providers.management.dispatch import active_selection


class Loopback(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.paths = RuntimePaths(Path(root.name).resolve() / "home")
        self.seen = []
        self.payloads = []
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.release.set()
        self.mode = "ok"
        self.url = await self.server()
        initialize(self.paths, "700", "701", "7123456", True, base_url=self.url, model="100")
        self.open()
        self.addAsyncCleanup(self.shutdown)

    async def shutdown(self):
        self.release.set()
        await self.work.close()

    async def server(self):
        app = web.Application()
        app.router.add_get("/v1/models", self.directory)
        app.router.add_post("/v1/chat/completions", self.complete)
        runner = web.AppRunner(app, access_log=None)
        await runner.setup()
        self.addAsyncCleanup(runner.cleanup)
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        return "http://127.0.0.1:" + str(runner.addresses[0][1]) + "/v1"

    def open(self):
        self.work = open_work(self.paths, None)
        self.work.provider.attach(self.work)
        self.manager = self.work.models

    async def directory(self, request):
        self.seen.append((request.path, request.headers.get("Authorization"), None))
        return web.json_response({"data": [{"id": "201"}, {"id": "202"}, {"id": "201"}]})

    async def complete(self, request):
        body = await request.json()
        self.payloads.append(body)
        self.seen.append((request.path, request.headers.get("Authorization"), body["model"]))
        self.started.set()
        await asyncio.wait_for(self.release.wait(), 10)
        if self.mode == "lost":
            request.transport.close()
            return web.Response()
        data = {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12}
        if self.mode == "unsupported":
            return web.json_response(
                {"error": {"code": "unsupported_parameter", "param": "tools"}}, status=400
            )
        if self.mode == "tool":
            fn = {"name": "record_action", "arguments": json.dumps({"action": "sit", "count": "none"})}
            return web.json_response(
                {
                    "choices": [
                        {
                            "finish_reason": "tool_calls",
                            "message": {"tool_calls": [{"type": "function", "function": fn}]},
                        }
                    ]
                }
            )
        if self.mode == "malformed":
            return web.json_response({"usage": data, "choices": []})
        return web.json_response(
            {"model": body["model"], "usage": data, "choices": [{"message": {"content": body["model"]}}]}
        )

    def preview(self, **change):
        return self.manager.preview(revision=self.work.pair["revision"], change=change)

    async def edit(self, **change):
        view = self.preview(**change)
        await self.manager.apply(ticket=view["ticket"], consent=True, limits=True)
        return view["target"]

    async def second(self):
        self.alt = await self.server()
        cid = await self.edit(
            kind="connection", label="200", protocol="compatible", base_url=self.alt, key="7123457"
        )
        return await self.edit(
            kind="model", connection=cid, name="201", price={"currency": "CNY", "input": 1, "output": 2}
        )

    def submit(self, n, seal=True):
        req = self.work.client("desktop").submit(n, n)
        batch = self.work.ingress.get(req["batch_id"])
        if seal:
            self.seal(batch)
        return batch

    def seal(self, batch):
        self.work.ingress.action(batch["id"], "seal", batch["revision"], identifier(), self.work.pid)

    async def receive(self, n):
        await asyncio.wait_for(self.work.chat.wait(), 15)
        client = self.work.client("desktop")
        status = client.status(n)
        self.assertEqual(status["state"], "pending", status)
        args = (n, status["publication_id"], status["revision"], identifier())
        result = client.take(*args)
        for state in ("collected", "relayed"):
            client.confirm(*args, result["digest"], state)
        return result["text"]

    async def test_live_profile_change_and_credential_isolation(self):
        mid = await self.second()
        self.assertEqual(self.seen, [("/v1/models", "Bearer 7123457", None)])
        self.release.clear()
        self.submit("801")
        await asyncio.wait_for(self.started.wait(), 7)
        try:
            diff = self.preview(
                kind="profile", profile="advanced", activate=True, tasks={"reply": {"model": mid}}
            )
            with self.assertRaisesRegex(RuntimeErrorBase, "model_consent_required"):
                await self.manager.apply(ticket=diff["ticket"])
            result = await self.manager.apply(ticket=diff["ticket"], consent=True)
            self.assertEqual(result["active"], "advanced")
            self.assertNotIn("712345", json.dumps(result))
        finally:
            self.release.set()
        self.assertEqual(await self.receive("801"), "100")
        self.submit("802")
        self.assertEqual(await self.receive("802"), "201")
        self.assertEqual(
            self.seen[-2:],
            [
                ("/v1/chat/completions", "Bearer 7123456", "100"),
                ("/v1/chat/completions", "Bearer 7123457", "201"),
            ],
        )
        with self.work.store.connection() as db:
            for (snap,) in db.execute("SELECT model_snapshot FROM turns"):
                self.assertFalse(json.loads(snap)["encrypted_key"])
        await self.work.close()
        self.open()
        self.assertEqual(self.manager.view()["active"], "advanced")
        self.assertEqual(self.manager.usage()["tokens"], 24)
        self.assertEqual(self.manager.usage()["amounts"]["CNY"]["estimated"], "0.000014")
        await self.edit(kind="profile", profile="simple", activate=True)
        self.submit("803")
        self.assertEqual(await self.receive("803"), "100")

    async def test_collecting_batch_keeps_original_choice(self):
        mid = await self.second()
        batch = self.submit("812", seal=False)
        await self.edit(
            kind="profile", profile="advanced", activate=True, tasks={"reply": {"model": mid}}
        )
        self.seal(batch)
        self.assertEqual(await self.receive("812"), "100")

    async def test_new_task_finishes_while_original_response_is_pending(self):
        mid = await self.second()
        data = {"current": [], "recent": []}
        original = self.manager.clients.request
        busy, release = asyncio.Event(), asyncio.Event()

        async def delayed(plan, *args):
            result = await original(plan, *args)
            if plan["name"] == "100":
                busy.set()
                await asyncio.wait_for(release.wait(), 6)
            return result

        with patch.object(self.manager.clients, "request", delayed):
            older = asyncio.create_task(self.work.provider.client.speak("882", data))
            await asyncio.wait_for(busy.wait(), 5)
            try:
                await self.edit(
                    kind="profile", profile="advanced", activate=True, tasks={"reply": {"model": mid}}
                )
                fresh = await self.work.provider.client.speak("883", data)
                self.assertEqual(fresh[0], "201")
                self.assertFalse(older.done())
            finally:
                release.set()
            self.assertEqual((await older)[0], "100")

    async def test_output_limit_warning_is_blocking_and_reversible(self):
        await self.edit(kind="model", connection="main", name="100", output_field="off")
        change = self.preview(
            kind="profile",
            profile="advanced",
            activate=True,
            tasks={"contact": {"params": {"max_tokens": 29}}},
        )
        self.assertEqual(change["warnings"], [{"role": "contact", "fields": ["max_tokens"]}])
        with self.assertRaisesRegex(RuntimeErrorBase, "limit_confirmation_required"):
            await self.manager.apply(ticket=change["ticket"])
        self.assertEqual(self.manager.state["active"], "simple")
        await self.manager.apply(ticket=change["ticket"], limits=True)
        await self.work.provider.client.speak("884", {"current": [], "recent": []}, task="contact")
        self.assertNotIn("max_tokens", self.payloads[-1])
        await self.edit(
            kind="model", connection="main", name="100", output_field="max_completion_tokens"
        )
        await self.work.provider.client.speak("885", {"current": [], "recent": []}, task="contact")
        self.assertEqual(self.payloads[-1]["max_completion_tokens"], 29)

    async def test_old_key_pending_reply_uses_explicit_grace_only(self):
        batch = self.submit("886", seal=False)
        change = self.preview(
            kind="connection",
            id="main",
            label="102",
            protocol="compatible",
            key="7123987",
            base_url=self.url,
        )
        self.assertEqual(change["shared"][0]["running"], 1)
        await self.manager.apply(ticket=change["ticket"], consent=True, finish=True)
        self.seal(batch)
        self.assertEqual(await self.receive("886"), "100")
        self.assertFalse(self.manager.retired)
        self.submit("887")
        self.assertEqual(await self.receive("887"), "100")
        self.assertEqual(
            [key for url, key, _ in self.seen if url.endswith("completions")],
            ["Bearer 7123456", "Bearer 7123987"],
        )

    async def test_registered_credential_never_in_plaintext_or_statistics(self):
        await self.second()
        self.submit("888")
        await self.receive("888")
        for path in self.paths.home.rglob("*"):
            if path.is_file():
                data = path.read_bytes()
                for secret in (b"7123456", b"7123457"):
                    self.assertFalse(secret in data, path.name)
        self.assertNotIn("Bearer", json.dumps(self.manager.usage()))

    async def test_scopes_change_actual_payload_and_widening_needs_consent(self):
        narrow = {
            "reply": {"model": "main", "exclude": ["scene", "memories"]},
            "action": {"exclude": ["recent_two"]},
            "contact": {"exclude": ["recent_eighteen"]},
        }
        pending = self.preview(kind="profile", profile="advanced", activate=True, tasks=narrow)
        self.assertFalse(pending["permissions"])
        self.assertFalse(pending["control_changed"])
        await self.manager.apply(ticket=pending["ticket"])
        frame = {
            "current": [{"text": "909", "timestamp": "1000"}],
            "recent": [{"text": "90512345", "role": "user"}],
            "memories": [{"body": "90123455"}],
            "scene": {"world": "absent"},
        }
        client = self.work.provider.client
        with patch.object(type(client.texts), "surroundings", return_value="90544411"):
            await client.speak("910", frame)
            raw = json.dumps(self.payloads[-1])
            self.assertNotIn("90123455", raw)
            self.assertNotIn("90544411", raw)
            self.assertIn("90512345", raw)
            await client.speak("911", frame | {"current": []}, task="contact")
            self.assertNotIn("90512345", json.dumps(self.payloads[-1]))
        self.mode = "tool"
        await client.decide("912", frame)
        self.assertNotIn("90512345", json.dumps(self.payloads[-1]))
        pending = self.preview(
            kind="profile", profile="advanced", activate=True, tasks={"reply": {"model": "main"}}
        )
        self.assertEqual([item["task"] for item in pending["permissions"]], ["reply"])
        with self.assertRaisesRegex(RuntimeErrorBase, "model_consent_required"):
            await self.manager.apply(ticket=pending["ticket"])

    async def test_capability_probe_isolated_and_metered(self):
        manager = self.manager
        with self.assertRaisesRegex(RuntimeErrorBase, "model_consent_required"):
            await manager.probe(revision=1, model="main", task="reply", consent=False)
        self.assertFalse(self.payloads)
        answer = await manager.probe(revision=1, model="main", task="reply", consent=True)
        self.assertEqual(answer["status"], "passed")
        self.assertEqual(len(self.payloads), 1)
        self.assertNotIn("701", json.dumps(self.payloads))
        self.assertEqual(manager.usage(task="probe")["attempts"], 1)
        self.mode = "unsupported"
        answer = await manager.probe(revision=2, model="main", task="action", consent=True)
        self.assertEqual(answer["status"], "unsupported")
        self.assertIn("pcar_probe", json.dumps(self.payloads[-1]))
        self.mode = "ok"
        await self.work.provider.client.speak("914", {"current": [], "recent": []})
        with self.assertRaisesRegex(RuntimeErrorBase, "model_task_incompatible"):
            await self.work.provider.client.decide("915", {"current": [], "recent": []})
        self.assertEqual(len(self.payloads), 3)

    async def test_usage_reminder_keeps_old_price_and_never_blocks(self):
        await self.edit(
            kind="connection",
            id="main",
            label="501",
            protocol="compatible",
            base_url=self.url,
            budget={"monthly": "0.00001", "currency": "CNY"},
        )
        await self.edit(
            kind="model",
            connection="main",
            name="100",
            price={"currency": "CNY", "input": 1, "output": 2},
        )
        await self.work.provider.client.speak("916", {"current": [], "recent": []})
        self.assertEqual(len(self.manager.usage()["alerts"]), 1)
        await self.edit(
            kind="model",
            connection="main",
            name="100",
            price={"currency": "USD", "input": 2, "output": 4},
        )
        await self.work.provider.client.speak("917", {"current": [], "recent": []})
        totals = self.manager.usage()
        self.assertEqual(totals["received"], 2)
        self.assertEqual(totals["amounts"]["CNY"]["estimated"], "0.000014")
        self.assertEqual(totals["amounts"]["USD"]["estimated"], "0.000028")
        self.assertNotIn("messages", json.dumps(totals))

    async def test_revoke_blocks_queued_task_and_survives_restart(self):
        batch = self.submit("813", seal=False)
        await self.edit(kind="revoke", task="reply")
        self.seal(batch)
        await self.work.chat.wait()
        self.assertEqual(self.seen, [])
        await self.work.close()
        self.open()
        self.assertFalse(self.manager.view()["effective"]["simple"]["reply"][0]["authorized"])
        await self.edit(kind="grant", task="reply")
        self.assertTrue(self.manager.view()["effective"]["simple"]["reply"][0]["authorized"])

    async def test_fallback_only_on_conclusive_failure(self):
        mid = await self.second()
        await self.edit(
            kind="profile",
            profile="advanced",
            activate=True,
            tasks={"reply": {"model": "main", "backup": mid}},
        )
        client = self.manager.clients
        original = client.request
        attempts = []

        async def simulate(plan, *args):
            attempts.append(plan["name"])
            if plan["name"] == "100":
                raise Failure("model_not_sent", "unsent")
            return await original(plan, *args)

        with patch.object(client, "request", simulate):
            self.submit("821")
            self.assertEqual(await self.receive("821"), "201")
        self.assertEqual(attempts, ["100", "100", "201"])
        report = self.manager.usage()
        self.assertEqual(
            [report[k] for k in ("attempts", "unsent", "backup_success", "tokens")], [3, 2, 1, 12]
        )
        for mode in ("malformed", "lost"):
            self.mode = mode
            count = len(self.seen)
            with self.assertRaises(RuntimeErrorBase):
                await self.work.provider.client.speak("822", {"current": [], "recent": []})
            self.assertEqual(len(self.seen), count + 1)
        report = self.manager.usage()
        self.assertEqual(report["tokens"], 24)
        self.assertEqual(report["unknown"], 1)

    async def test_key_rotation_and_stale_preview(self):
        settings = {
            "kind": "connection",
            "id": "main",
            "label": "100",
            "base_url": self.url,
            "protocol": "compatible",
            "key": "7123458",
        }
        pending = self.preview(**settings)
        another = self.preview(**settings)
        before = active_selection(self.manager)
        with self.manager.running("920", "analysis"):
            await self.manager.apply(ticket=pending["ticket"], consent=True, finish=True)
            self.assertTrue(self.manager.check(before["analysis"], "920"))
            with self.assertRaisesRegex(RuntimeErrorBase, "credential_retired"):
                self.manager.check(before["analysis"], "921")
        self.assertFalse(self.manager.retired)
        with self.assertRaisesRegex(RuntimeErrorBase, "settings_changed"):
            await self.manager.apply(ticket=another["ticket"], consent=True)
        with self.assertRaisesRegex(RuntimeErrorBase, "credential_retired"):
            self.manager.check(before["analysis"], "920")
        before = active_selection(self.manager)
        with self.manager.running("922", "analysis"):
            await self.edit(**(settings | {"key": "7123459"}))
            with self.assertRaisesRegex(RuntimeErrorBase, "credential_retired"):
                self.manager.check(before["analysis"], "922")

    async def test_explicit_withdrawal_overrides_grace_and_profile_change(self):
        selection = active_selection(self.manager)
        with self.manager.running("923", "analysis"):
            change = self.preview(
                kind="connection",
                id="main",
                label="903",
                protocol="compatible",
                base_url=self.url,
                key="7123459",
            )
            await self.manager.apply(ticket=change["ticket"], consent=True, finish=True)
            self.assertTrue(self.manager.check(selection["analysis"], "923"))
            await self.edit(kind="revoke_service", model="main", task="analysis")
            with self.assertRaisesRegex(RuntimeErrorBase, "task_permission_required"):
                self.manager.check(selection["analysis"], "923")
        await self.edit(kind="profile", profile="advanced", activate=True)
        self.assertFalse(self.manager.view()["effective"]["advanced"]["analysis"][0]["authorized"])
        self.assertTrue(self.manager.view()["effective"]["simple"]["reply"][0]["authorized"])

    async def test_grace_preview_only_counts_users_of_this_key(self):
        mid = await self.second()
        cid = self.manager.state["models"][mid]["connection"]
        with self.manager.running("953", "analysis"):
            other = self.preview(
                kind="connection",
                id=cid,
                label="202",
                protocol="compatible",
                base_url=self.alt,
                key="7132109",
            )
            primary = self.preview(
                kind="connection",
                id="main",
                label="100",
                protocol="compatible",
                base_url=self.url,
                key="7132109",
            )
            self.assertEqual(other["shared"][0]["running"], 0)
            self.assertEqual(primary["shared"][0]["running"], 1)

    async def test_defer_new_purposes_without_changing_reply(self):
        model = await self.second()
        preview = self.preview(
            kind="profile", profile="advanced", activate=True, tasks={"reply": {"model": model}}
        )
        self.assertFalse(preview["has_control"])
        with self.assertRaisesRegex(RuntimeErrorBase, "model_consent_required"):
            await self.manager.apply(ticket=preview["ticket"], consent=True, defer=[0])
        deferred = [
            index for index, item in enumerate(preview["permissions"]) if item["task"] != "reply"
        ]
        saved = await self.manager.apply(ticket=preview["ticket"], consent=True, defer=deferred)
        self.assertTrue(saved["effective"]["advanced"]["reply"][0]["authorized"])
        self.assertFalse(saved["effective"]["advanced"]["analysis"][0]["authorized"])
        count = len(self.seen)
        with self.assertRaisesRegex(RuntimeErrorBase, "task_permission_required"):
            await self.work.provider.client.speak("899", {"current": [], "recent": []}, task="contact")
        self.assertEqual(count, len(self.seen))
        await self.edit(kind="grant", task="contact")
        await self.work.provider.client.speak("900", {"current": [], "recent": []}, task="contact")
        self.assertEqual(len(self.seen), count + 1)

    async def test_missing_catalog_manual_entry_and_no_overwrite(self):
        cid = await self.edit(
            kind="connection",
            label="301",
            protocol="compatible",
            base_url=self.url + "/missing",
            key="71111",
        )
        self.assertEqual(self.manager.directories[cid]["status"], "catalog_http_404")
        mid = await self.edit(kind="model", connection=cid, name="402")
        await self.manager.refresh(connection=cid)
        self.assertIn(mid, self.manager.view()["models"])

    async def test_older_catalog_cannot_overwrite_new_response(self):
        ready, release = asyncio.Event(), asyncio.Event()
        count = 0

        async def out_of_order(conn, guard):
            nonlocal count
            count += 1
            guard()
            if count == 1:
                ready.set()
                await release.wait()
                return ["812"]
            return ["813"]

        with patch("persona_runtime.providers.management.clients.directory", out_of_order):
            first = asyncio.create_task(self.manager.refresh(connection="main"))
            await asyncio.wait_for(ready.wait(), 3)
            try:
                await self.manager.refresh(connection="main")
            finally:
                release.set()
            with self.assertRaisesRegex(RuntimeErrorBase, "settings_changed"):
                await first
        self.assertEqual(self.manager.directories["main"]["models"], ["813"])

    async def test_previously_used_gateway_still_needs_confirmation(self):
        second = await self.second()
        await self.edit(
            kind="profile", profile="advanced", activate=True, tasks={"reply": {"model": second}}
        )
        preview = self.preview(kind="profile", profile="simple", activate=True)
        self.assertEqual(len(preview["permissions"]), 4)
        with self.assertRaisesRegex(RuntimeErrorBase, "model_consent_required"):
            await self.manager.apply(ticket=preview["ticket"])
        self.manager.discard(ticket=preview["ticket"])
        self.assertEqual(self.manager.state["active"], "advanced")

    async def test_registry_failure_rolls_back_files_and_database(self):
        old = self.manager.view()
        item = self.preview(kind="profile", profile="advanced", activate=True)
        with (
            patch("persona_runtime.persistence.model_settings.write", side_effect=OSError),
            self.assertRaises(OSError),
        ):
            await self.manager.apply(ticket=item["ticket"])
        self.assertEqual(self.manager.view(), old)
        await self.work.close()
        self.open()
        self.assertEqual(self.manager.view(), old)
        self.assertFalse((self.paths.home / "private/provider-update.json").exists())


class Accounting(unittest.TestCase):
    def test_estimates_missing_and_reported(self):
        price = {"input": "1", "output": "2", "cached": "0.1", "currency": "CNY"}
        data = {"prompt_tokens": 12, "completion_tokens": 4, "total_tokens": 16}
        self.assertEqual(usage.charge(data, price)[0], "unknown")
        data["prompt_cache_hit_tokens"] = 10
        self.assertEqual(usage.charge(data, price), ("estimated", "CNY", "0.000011"))
        data.update(cost="0.002", currency="USD")
        self.assertEqual(usage.charge(data, price), ("reported", "USD", "0.002"))
        self.assertEqual(usage.charge({}, price)[0], "unknown")
