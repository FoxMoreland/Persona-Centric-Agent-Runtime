"""Offline integration of the standard Community search route."""
import asyncio
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from aiohttp.test_utils import TestServer

from persona_runtime.chat import ModelCompletion, ModelError
from persona_runtime.community import BASE, PRO
from persona_runtime.community_lookup import AUTOMATIC, PROTOCOL
from persona_runtime.config import ConfigStore
from persona_runtime.diagnostic_export import _operations
from persona_runtime.models import generic_persona, identifier, RuntimeErrorBase
from persona_runtime.paths import RuntimePaths
from persona_runtime.server import create_app
from persona_runtime.service import RuntimeService
from persona_runtime.session_privacy import status, update
from persona_runtime.sessions import select
from tests.test_search_v2_tools import completion, envelope


class CommunitySearchTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        edition = patch.dict("os.environ", {"PCAR_EDITION": "community"})
        edition.start()
        self.addCleanup(edition.stop)
        paths = self.paths = RuntimePaths(Path(directory.name))
        self.config = ConfigStore(paths)
        self.config.initialize()
        self.config.update({"model": {"name":PRO, "base_url":BASE, "api_key":"001", "timeout":4}})
        self.calls = []
        self.reply_inputs = []
        self.result = "found"
        self.decisions = []
        self.choice = "none"
        self.revoke_during_decision = False
        flash = patch("persona_runtime.community_decision.Transport", self.flash_transport)
        flash.start()
        self.addCleanup(flash.stop)
        app = create_app(paths, client=self, foreground_only=True)
        self.chat = app["engine"]
        self.store = app["store"]
        self.pid = RuntimeService(self.store).create_persona(generic_persona())["id"]
        with self.store.connection(write=True) as db:
            self.sid = select(db, self.pid, "desktop")
        search = patch("persona_runtime.search_v2.official_json_post", self.tools)
        search.start()
        self.addCleanup(search.stop)
        self.server = TestServer(app)
        await self.server.start_server()
        self.addAsyncCleanup(self.server.close)

    async def complete(self, model, messages):
        self.reply_inputs.append(messages)
        return ModelCompletion("405", {"total_tokens": 1}, {"finish_reason": "stop"})

    async def tools(self, stage, values, *args, **kwargs):
        if stage == "flash":
            return envelope(completion())
        self.calls.append((stage, values))
        if self.result == "failed":
            return envelope({}, 403)
        if self.result == "network":
            raise ModelError("provider_network_error", diagnostics={"request_headers_sent":False})
        rows = [{"url":"https://example.com/001","title":"103","summary":"904"}] if self.result == "found" else []
        return envelope({"results": rows})

    def flash_transport(self, model):
        test = self

        class Flash:
            async def complete(self, payload, *, on_dispatch, on_receipt, diagnostics):
                from persona_runtime.community_decision import PROFILE

                test.decisions.append(payload["state"])
                on_dispatch(1)
                if test.revoke_during_decision:
                    test.grant(False, AUTOMATIC)
                on_receipt(2)
                return 200, json.dumps({"decision_source": PROFILE, "answers": {"route": {"choice": test.choice}}})

            async def close(self):
                pass

        return Flash()

    def grant(self, enabled=True, protocol=PROTOCOL):
        field = "community_auto_search" if protocol == AUTOMATIC else "community_search"
        current = status(self.store, self.config, self.pid, self.sid)[field]
        self.assertTrue(current["available"])
        return update(self.store, self.config, self.pid, self.sid, enabled, current["revision"],
                      current["recipient_hash"], identifier(), protocol)

    async def submit(self, grant=None):
        task = ({"question":"102", "request_search":True, "community_consent":{
            "revision":grant["revision"], "recipient_hash":grant["recipient_hash"]}} if grant else None)
        turn = await self.chat.submit("desktop", "101 102 103", identifier(),
                                      session_id=self.sid, persona_id=self.pid, public_task=task)
        await asyncio.wait_for(self.chat.wait(), 14)
        return self.chat.get(turn["id"])

    async def test_plain_chat_and_explicit_search_are_separate(self):
        grant = self.grant()
        self.assertEqual((await self.submit())["status"], "completed")
        self.assertEqual(self.calls, [])
        turn = await self.submit(grant)
        self.assertEqual(turn["status"], "completed", turn.get("error_code"))
        self.assertEqual([(stage, args["query"]) for stage, args in self.calls], [("search", "102")])
        self.assertIn("904", self.reply_inputs[-1][0]["content"])
        receipts = _operations(self.paths)["public_search"]
        self.assertEqual([row["outcome"] for row in receipts], ["found"])
        self.assertNotIn("904", json.dumps(receipts))
        self.assertEqual(self.decisions, [])

    async def test_automatic_search_requires_a_positive_decision_and_live_consent(self):
        self.choice = "web"
        self.assertEqual((await self.submit())["status"], "completed")
        self.assertEqual(self.decisions, [])
        self.grant(protocol=AUTOMATIC)
        self.choice = "none"
        self.assertEqual((await self.submit())["status"], "completed")
        self.assertEqual(self.calls, [])
        self.choice = "web"
        turn = await self.submit()
        self.assertEqual(turn["status"], "completed", turn.get("error_code"))
        self.assertEqual([(stage, args["query"]) for stage, args in self.calls], [("search", "101 102 103")])
        self.assertIn("904", self.reply_inputs[-1][0]["content"])
        self.assertEqual(len(self.decisions), 2)
        self.assertEqual(self.decisions[-1]["recent_context"], [])
        self.assertFalse(self.decisions[-1]["explicit_public_query_requested"])
        self.assertEqual(_operations(self.paths)["public_search"][0]["outcome"], "found")

    async def test_revoke_while_automatic_decision_is_in_flight(self):
        self.grant(protocol=AUTOMATIC)
        self.choice = "web"
        self.revoke_during_decision = True
        self.assertEqual((await self.submit())["status"], "completed")
        self.assertEqual(len(self.decisions), 1)
        self.assertEqual(self.calls, [])

    async def test_automatic_search_uses_authorized_jev_and_preserves_unknown_dispatch(self):
        from persona_runtime.community_jev import Settings
        from tests.test_community_jev import Endpoint

        jev_calls, replies = [], []
        def endpoint(model):
            return Endpoint(model, jev_calls, replies)

        self.chat.decision_providers.transport = endpoint
        settings = Settings(self.store, self.config, transport=endpoint)
        checked = await settings.check("https://example.test/api", "jev-1.14", "202", 0)
        self.assertTrue(checked["choice_verified"])
        settings.activate(checked["token"], 0)
        grant = settings.status(self.pid, self.sid)["session"]
        self.assertTrue(settings.grant(self.pid, self.sid, True, grant["revision"], grant["recipient"])["authorized"])
        self.grant(protocol=AUTOMATIC)
        jev_calls.clear()
        self.assertEqual((await self.submit())["status"], "completed")
        self.assertEqual(len(self.calls), 1)
        replies.append("unknown")
        await self.submit()
        self.assertEqual(len(jev_calls), 2)
        self.assertEqual(self.decisions, [])
        self.assertEqual(len(self.calls), 1)

    async def test_workbench_normal_send_routes_to_automatic_search(self):
        from persona_runtime.workbench_import import WorkbenchData

        self.config.update({"service_port": self.server.port})
        self.grant(protocol=AUTOMATIC)
        self.choice = "web"
        workbench = WorkbenchData(self.paths, lambda: None)
        accepted = await asyncio.to_thread(workbench.live_submit, self.pid, self.sid, "101 102 103", identifier())
        self.assertEqual(accepted["state"], "accepted", accepted)

        async def wait_for_search():
            while not _operations(self.paths)["public_search"]:
                await asyncio.sleep(.15)
        await asyncio.wait_for(wait_for_search(), 15)
        self.assertEqual([(stage, args["query"]) for stage, args in self.calls], [("search", "101 102 103")])

    async def test_empty_and_http_failure_are_distinct(self):
        grant = self.grant()
        for result in ("empty", "failed", "network"):
            self.result = result
            await self.submit(grant)
        self.assertEqual(len(self.calls),3)
        receipts = _operations(self.paths)["public_search"]
        self.assertEqual([(r["outcome"],r["http_status"]) for r in receipts],
                         [("not_dispatched",None),("failed",403),("empty",None)])

    async def test_revocation_and_key_change_invalidate_queued_permission(self):
        grant = self.grant()
        self.grant(False)
        with self.assertRaisesRegex(RuntimeErrorBase,"community_search_consent_required"):
            await self.submit(grant)
        grant = self.grant()
        self.config.update({"model":{"api_key":"002"}})
        with self.assertRaisesRegex(RuntimeErrorBase,"community_search_consent_required"):
            await self.submit(grant)
        self.assertEqual(self.calls, [])

    async def test_workbench_submission_uses_bound_public_excerpt(self):
        from persona_runtime.workbench_import import WorkbenchData

        self.config.update({"service_port": self.server.port})
        grant = self.grant()
        workbench = WorkbenchData(self.paths, lambda: None)
        accepted = await asyncio.to_thread(workbench.live_submit, self.pid, self.sid, "101 102 103", identifier(),
            None, None, {"question":"102", "community_consent":{
                "revision":grant["revision"], "recipient_hash":grant["recipient_hash"]}})
        self.assertEqual(accepted["state"], "accepted", accepted)
        async def result():
            while not _operations(self.paths)["public_search"]:
                await asyncio.sleep(.15)
        await asyncio.wait_for(result(), 15)
        self.assertEqual([(stage, args["query"]) for stage, args in self.calls], [("search", "102")])

    async def test_search_notice_and_final_publication_bind_extraction(self):
        from persona_runtime import answer_knowledge, temporary_search
        from persona_runtime.community_search_runtime import system_asset
        from persona_runtime.workbench_import import WorkbenchData

        self.config.update({"service_port": self.server.port})
        self.grant(protocol=AUTOMATIC)
        self.choice = "none"
        self.assertEqual((await self.submit())["status"], "completed")
        self.choice = "web"
        workbench = WorkbenchData(self.paths, lambda: None)
        accepted = await asyncio.to_thread(workbench.live_submit, self.pid, self.sid, "101 102 103", identifier())
        self.assertEqual(accepted["state"], "accepted")
        publisher = self.chat.scene_publication.publisher

        async def wait_for_plans():
            while True:
                units = publisher.list(self.pid, self.sid)
                if {u['phase'] for u in units} >= {'search_notice','main'}:
                    return {u['phase']:u for u in units}
                await asyncio.sleep(.08)

        units = await asyncio.wait_for(wait_for_plans(), 16)
        tid = units['main']['turn_id']
        with self.store.connection() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM answer_knowledge_jobs').fetchone()[0],0)
        self.assertTrue(temporary_search.sources(self.paths.home, tid))
        payload = next(messages for messages in self.reply_inputs if messages[0]['content'] == system_asset('notice'))
        packet = json.loads(payload[1]['content'])
        current,=packet['current']
        self.assertEqual((current['role'],current['text']),('user','101 102 103'))
        self.assertTrue(current['message_origin']['sender'])
        self.assertTrue(current['message_origin']['timestamp'])
        self.assertTrue(any(row['role'] in ('persona','assistant') and row['text']=='405'
                            for row in packet['history']),packet['history'])

        for phase in ('search_notice','main'):
            uid = units[phase]['id']
            plan = publisher.plan(self.pid,self.sid,uid)
            for item in plan['items']:
                rid = identifier()
                presenter = 'webview-v2.' + rid
                offer = publisher.offer(self.pid,self.sid,uid,plan['id'],plan['revision'],item['ordinal'],presenter)
                self.assertEqual(offer['state'],'offered',offer)
                receipt = publisher.acknowledge(self.pid,self.sid,uid,offer['id'],offer['lease_id'],presenter,
                    rid,offer['body_hash'],webview=True,publication_id=plan['id'],revision=plan['revision'],ordinal=item['ordinal'])
                self.assertEqual(receipt['state'],'presented',receipt)
            with self.store.connection() as db:
                count = db.execute('SELECT count(*) FROM answer_knowledge_jobs').fetchone()[0]
                self.assertEqual(count,int(phase=='main'))

        async def extract(model, messages):
            self.assertEqual(messages[0]['content'], system_asset('answer_knowledge'))
            packet = json.loads(messages[1]['content'])
            self.assertEqual(packet['body'], '405')
            self.assertNotIn('904', json.dumps(packet,ensure_ascii=False))
            return ModelCompletion('{"entries":[{"quote":"405","value":"405","facet":"102","conditions":"","action":"new","prior":null}]}',
                {"total_tokens":1},{"finish_reason":"stop"})

        # Run the asynchronous worker against the exact public input.
        engine = self.server.app["organization"]
        with patch.object(engine,'client') as client:
            client.complete.side_effect = extract
            await answer_knowledge.tick(engine)
            await answer_knowledge.tick(engine)
        with self.store.connection() as db:
            rows = db.execute('SELECT value FROM answer_knowledge_revisions').fetchall()
            self.assertEqual([row[0] for row in rows],['405'])
