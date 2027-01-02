"""Offline route changes with protected numeric fixtures and a loopback-only HTTP server."""

import asyncio
import json
import socket
import tempfile
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import patch

import aiohttp
from aiohttp import web

from persona_runtime.channels.desktop.conversation_host import Desktop
from persona_runtime.community_launch import initialize, open_work
from persona_runtime.foundation.models import RuntimeErrorBase, identifier
from persona_runtime.foundation.paths import RuntimePaths
from persona_runtime.providers import network_proxy
from persona_runtime.providers.management import catalog, profiles
from persona_runtime.providers.management.clients import Failure
from persona_runtime.providers.management.first_run import Draft
from persona_runtime.providers.management.resolution import OFFICIAL
from persona_runtime.providers.management.routing import routes

PROXY = "http://127.0.0.1:18471"


class Response:
    def __init__(self, status, body):
        self.status = status
        self.content = self
        self.body = body

    async def iter_chunked(self, size):
        yield json.dumps(self.body).encode()


class ModelRoutes(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.manager = Draft(self.root, {"key": "71000001"}).manager
        self.addAsyncCleanup(self.manager.close)
        self.calls = []
        self.outcomes = []
        self.proxy = self.enterContext(
            patch.object(network_proxy, "configured_proxy", return_value=PROXY)
        )

        @asynccontextmanager
        async def mock_request(session, url, **kwargs):
            trace = kwargs["trace_request_ctx"]
            trace.guard()
            self.calls.append((url, kwargs["proxy"], kwargs["headers"]["Authorization"]))
            outcome = self.outcomes.pop(0)
            if outcome == "unsent":
                raise aiohttp.ConnectionTimeoutError()
            if outcome == "tunnel":
                raise aiohttp.ClientHttpProxyError(None, (), status=502)
            if outcome == "tls":
                raise aiohttp.ServerFingerprintMismatch(b"1", b"2", "127.0.0.1", 443)
            trace.sent = True
            if outcome == "lost":
                raise aiohttp.ServerDisconnectedError()
            if outcome == "invalid":
                yield Response(200, {"usage": {"total_tokens": 2}})
            elif type(outcome) is int:
                yield Response(outcome, {"error": {}})
            elif url.endswith("/models"):
                yield Response(200, {"data": [{"id": "104"}]})
            else:
                yield Response(
                    200, {"choices": [{"message": {"content": "903"}}], "usage": {"total_tokens": 8}}
                )

        self.enterContext(patch.object(aiohttp.ClientSession, "post", mock_request))
        self.enterContext(patch.object(aiohttp.ClientSession, "get", mock_request))

    def configure(self, task="reply", *, backup=True):
        old = self.manager.state
        state, cid = catalog.edit(
            self.manager.work.config,
            old,
            {
                "kind": "connection",
                "label": "300",
                "protocol": "compatible",
                "key": "71000002",
                "base_url": "https://example.invalid/v1",
            },
        )
        mid = catalog.upsert_model(state, {"connection": cid, "name": "105"})
        spec = {"model": "main"}
        if backup:
            spec["backup"] = mid
        catalog.assign(state, "advanced", {task: spec})
        state["active"] = "advanced"
        profiles.difference(old, state, activating=True)
        self.manager.state = state
        return profiles.plans(state)

    async def request(self, task="reply", selection=None):
        return await self.manager.call(
            selection or profiles.plans(self.manager.state),
            task,
            "123",
            lambda p: {},
            lambda result, raw, payload, plan: result["choices"][0]["message"]["content"],
        )

    async def test_simple_direct_success_does_not_read_proxy(self):
        self.outcomes = ["ok"]
        self.assertEqual((await self.request())[0], "903")
        self.proxy.assert_not_called()
        self.assertIsNone(self.calls[0][1])

    async def test_simple_detects_proxy_only_after_unsent(self):
        self.outcomes = ["unsent", "ok"]
        self.proxy.side_effect = lambda _: (
            PROXY if len(self.calls) == 1 else self.fail("premature lookup")
        )
        await self.request("analysis")
        self.assertEqual([x[1] for x in self.calls], [None, PROXY])
        self.assertEqual(self.manager.usage()["tokens"], 8)

    async def test_no_proxy_single_key_connection_failure(self):
        self.proxy.return_value = None
        self.outcomes = ["unsent"]
        with self.assertRaisesRegex(Failure, "model_not_sent"):
            await self.request()
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.manager.usage()["unsent"], 1)

    async def test_two_models_two_routes_distinct_credentials(self):
        for task in ("reply", "contact"):
            self.calls.clear()
            self.configure(task)
            self.outcomes = ["tunnel", "unsent", "unsent", "ok"]
            await self.request(task)
            self.assertEqual([x[1] for x in self.calls], [PROXY, None, PROXY, None])
            self.assertEqual(
                [x[2] for x in self.calls], ["Bearer 71000001"] * 2 + ["Bearer 71000002"] * 2
            )
            self.assertIn("example.invalid", self.calls[-1][0])
            report = self.manager.usage(task=task)
            self.assertEqual((report["unsent"], report["tokens"], report["backup_success"]), (3, 8, 1))
            self.assertEqual([v["network"] for v in reversed(report["rows"])], ["proxy", "direct"] * 2)
            self.assertNotIn(PROXY, json.dumps(report))
            self.outcomes = ["ok"]
            await self.request(task)
            self.assertEqual(self.calls[-1][2], "Bearer 71000001")

    async def test_advanced_without_proxy_does_not_duplicate_direct(self):
        self.configure()
        self.proxy.return_value = None
        self.outcomes = ["unsent", "ok"]
        await self.request()
        self.assertEqual([x[1] for x in self.calls], [None, None])
        self.assertNotEqual(self.calls[0][0], self.calls[1][0])

    async def test_direct_success_keeps_primary_and_rechecks_current_authorization(self):
        selection = self.configure()
        self.outcomes = ["unsent", "ok"]
        await self.request()
        self.assertEqual([x[1] for x in self.calls], [PROXY, None])
        self.assertEqual(self.calls[0][0], self.calls[1][0])
        self.outcomes = ["unsent", "unsent"]
        self.manager.state["grants"].pop(selection["reply_backup"]["grant"])
        with self.assertRaisesRegex(RuntimeErrorBase, "task_permission_required"):
            await self.request(selection=selection)
        self.assertEqual(len(self.calls), 4)

    async def test_lost_answer_auth_tls_or_bad_schema_never_replayed(self):
        self.configure()
        for outcome in ("lost", 401, 403, 429, 500, "invalid", "tls"):
            with self.subTest(outcome=outcome):
                self.calls.clear()
                self.outcomes = [outcome]
                with self.assertRaises(RuntimeErrorBase):
                    await self.request()
                self.assertEqual(len(self.calls), 1)

    async def test_action_and_analysis_keep_same_model(self):
        for task in ("action", "analysis"):
            self.calls.clear()
            self.configure(task, backup=False)
            self.outcomes = ["unsent", "unsent"]
            with self.assertRaisesRegex(Failure, "model_not_sent"):
                await self.request(task)
            self.assertEqual([x[1] for x in self.calls], [PROXY, None])
            self.assertEqual(self.calls[0][0], self.calls[1][0])

    async def test_catalog_and_probes_follow_active_profile(self):
        self.outcomes = ["ok", "ok"]
        result = await self.manager.refresh(connection="main")
        self.assertEqual(result["models"], ["104"])
        await self.manager.probe(revision=1, model="main", task="reply", consent=True)
        self.proxy.assert_not_called()
        self.configure()
        self.outcomes = ["unsent", "ok", "unsent", "ok"]
        await self.manager.refresh(connection="main")
        await self.manager.probe(revision=2, model="main", task="reply", consent=True)
        self.assertEqual([row[1] for row in self.calls], [None, None, PROXY, None, PROXY, None])
        self.assertEqual(self.calls[2][0], OFFICIAL + "/models")
        self.assertEqual({v[2] for v in self.calls}, {"Bearer 71000001"})

    async def test_jev_and_custom_simple_prefer_proxy_loopback_is_local(self):
        for protocol in ("jev", "compatible"):
            plan = {"base_url": "https://example.invalid", "profile": "simple", "protocol": protocol}
            self.assertEqual([item.proxy for item in routes(plan)], [PROXY, None])
        self.proxy.reset_mock()
        for url in ("http://127.0.0.1", "http://[::1]", "http://localhost:9901"):
            self.assertEqual([r.name for r in routes(dict(plan, base_url=url))], ["loopback"])
        self.proxy.assert_not_called()


class LocalWire(unittest.IsolatedAsyncioTestCase):
    async def test_no_proxy_desktop_error_is_visible_and_settings_still_work(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        paths = RuntimePaths(Path(temp.name).resolve() / "test")
        initialize(paths, "700", "701", "7100", True)
        work = open_work(paths, None)
        self.addAsyncCleanup(work.close)
        work.provider.attach(work)
        desktop = Desktop(work, None)
        with (
            patch.object(network_proxy, "configured_proxy", return_value=None) as proxy,
            patch.object(
                aiohttp.ClientSession, "post", side_effect=aiohttp.ConnectionTimeoutError()
            ) as post,
        ):
            receipt = work.client("desktop").submit("119", "201")
            batch = work.ingress.get(receipt["batch_id"])
            work.ingress.action(batch["id"], "seal", batch["revision"], identifier(), work.pid)
            await asyncio.wait_for(work.chat.wait(), 10)
        self.assertEqual(post.call_count, 1)
        self.assertIsNone(post.call_args.kwargs["proxy"])
        proxy.assert_called_once_with("https")
        self.assertTrue(desktop.status()["model_connection_failed"])
        self.assertEqual(work.models.view()["active"], "simple")
        self.assertEqual(work.models.usage()["unsent"], 1)

    async def test_failed_connect_tunnel_then_direct_no_key_at_proxy(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        handshakes = []

        async def refuse(reader, writer):
            header = await reader.readuntil(b"\r\n\r\n")
            handshakes.append((header.startswith(b"CONNECT "), b"71000001" in header))
            writer.write(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
            await writer.drain()
            writer.close()
            await writer.wait_closed()

        async with await asyncio.start_server(refuse, "127.0.0.1", 0) as server:
            proxy = "http://127.0.0.1:" + str(server.sockets[0].getsockname()[1])
            with socket.socket() as unavailable:
                unavailable.bind(("127.0.0.1", 0))
                base = "https://127.0.0.1:" + str(unavailable.getsockname()[1])
                manager = Draft(
                    Path(temp.name).resolve(), {"key": "71000001", "base_url": base, "model": "204"}
                ).manager
                self.addAsyncCleanup(manager.close)
                manager.state["active"] = "advanced"
                with (
                    patch.object(network_proxy, "is_loopback", return_value=False),
                    patch.object(network_proxy, "configured_proxy", return_value=proxy),
                    self.assertRaisesRegex(Failure, "model_not_sent"),
                ):
                    await manager.call(
                        profiles.plans(manager.state), "reply", "012", lambda p: {}, lambda *args: True
                    )
        self.assertEqual(handshakes, [(True, False)])
        self.assertEqual(
            [(v["network"], v["outcome"]) for v in reversed(manager.usage()["rows"])],
            [("proxy", "unsent"), ("direct", "unsent")],
        )

    async def test_real_connector_failure_before_local_post(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        calls = []

        async def handler(request):
            calls.append(request.path)
            return web.json_response({"usage": {"total_tokens": 13}})

        app = web.Application()
        app.router.add_post("/chat/completions", handler)
        runner = web.AppRunner(app, access_log=None)
        await runner.setup()
        self.addAsyncCleanup(runner.cleanup)
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        base = "http://127.0.0.1:" + str(runner.addresses[0][1])
        manager = Draft(
            Path(temp.name).resolve(), {"key": "700001", "base_url": base, "model": "201"}
        ).manager
        self.addAsyncCleanup(manager.close)
        manager.state["active"] = "advanced"
        with socket.socket() as stopped:
            stopped.bind(("127.0.0.1", 0))
            proxy = "http://127.0.0.1:" + str(stopped.getsockname()[1])
            with (
                patch.object(network_proxy, "is_loopback", return_value=False),
                patch.object(network_proxy, "configured_proxy", return_value=proxy),
            ):
                await manager.call(
                    profiles.plans(manager.state), "reply", "012", lambda p: {}, lambda *args: True
                )
        self.assertEqual(calls, ["/chat/completions"])
        self.assertEqual([v["outcome"] for v in manager.usage()["rows"]], ["received", "unsent"])
