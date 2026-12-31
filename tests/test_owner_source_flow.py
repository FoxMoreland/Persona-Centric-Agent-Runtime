"""Directed owner route, source decision, revocation and authorization coverage, all in-process."""

import json
from types import SimpleNamespace
from unittest.mock import patch

from persona_runtime.persistence import chat_record_links
from persona_runtime.characters.disposition import decision_sources
from persona_runtime.dialogue.sessions import owner_window, session_privacy
from persona_runtime.retrieval import single_retrieval, three_way_route
from persona_runtime.dialogue.replies import writer_history
from persona_runtime.persistence.archive import fingerprint
from persona_runtime.foundation.config import atomic_json
from persona_runtime.retrieval.knowledge_routing import configured_model
from persona_runtime.foundation.models import RuntimeErrorBase, identifier
from tests.test_owner_dialogue import PairFixture


class DecisionPath(PairFixture):
    router = ("https://api.typesafe.ai/v1", "jev-1.14.0")

    def setUp(self):
        super().setUp()
        model = configured_model(self.paths)
        self.wires = []
        self.attempts = []
        for sid in (self.desktop, self.qq):
            base = {"persona": self.pid, "session": sid}
            route = three_way_route.registration_path(self.config, base)
            scope = [self.config.load()["instance_id"], self.pid, sid]
            prior = {
                "version": three_way_route.VERSION,
                "scope": scope,
                "recipient": session_privacy.destination(self.config, model),
                "preset": {"instructions": "01", "criteria": {"web": "02", "memory": "03", "none": "04"}},
                "requests": ["0" * 64],
            }
            atomic_json(route, {"spec": prior, "reviewed_digest": fingerprint(prior)})
            spec = {
                "version": decision_sources.VERSION,
                "scope": scope,
                "model": model["name"],
                "recipient": prior["recipient"],
                "prior": fingerprint(prior),
                "source": {"instructions": "11", "omit": "12", "target": "13"},
                "pointer": {"instructions": "21", "current": "22", "missing": "23", "record": "24"},
                "operation": {
                    "instructions": "31",
                    "criteria": {"answer": "32", "act": "33", "express": "34"},
                },
            }
            atomic_json(route.with_name("source-plan.json"), {"spec": spec, "digest": fingerprint(spec)})
        self.providers.three_way_retrieval = True
        self.providers.connections = {}
        self.providers.jev_factory = lambda model: SimpleNamespace(complete=self.local_decide)
        self.values = {"01": "none", "31": "express", "11": "s1", "21": "r1"}
        pass_rank = patch("persona_runtime.retrieval.semantic_knowledge.rank", return_value=[])
        pass_rank.start()
        self.addCleanup(pass_rank.stop)

    async def local_decide(self, wire, **kwargs):
        self.wires.append(wire)
        answers = {}
        for key, question in wire["questions"].items():
            op = question["instructions"].split()[0]
            winner = self.values[op]
            self.assertIn(winner, question["criteria"])
            answers[key] = {
                "type": "choice",
                "choice": winner,
                "probabilities": {k: float(k == winner) for k in question["criteria"]},
            }
        return 200, json.dumps({"model": wire["model"], "answers": answers})

    async def test_private_source_selection_and_citation_bidirectional(self):
        source = self.send("desktop", "10101")
        self.present(await self.finish(source))
        self.values.update({"01": "memory", "31": "answer"})
        request = self.send("qq", "10102")
        tid = await self.finish(request)
        packet = self.providers.packets[-1]
        self.assertEqual(packet["research"]["transcript_memory"][0]["items"][0]["quote"], "10101")
        self.assertEqual(packet["research"]["transcript_memory"][0]["items"][1]["quote"], "801")
        self.assertIn(source["event_id"], packet["_history_sources"])
        self.present(tid)
        with self.store.connection() as db:
            event = db.execute(
                "SELECT event_id FROM chatlog.messages WHERE turn_id=? AND role='persona'", (tid,)
            ).fetchone()[0]
            view = owner_window.for_turn(db, self.select_turn(db, tid))
            self.assertFalse(chat_record_links.carried(db, event))
            self.assertIn(
                ("event:" + source["event_id"], None), chat_record_links.carried(db, event, window=view)
            )
            self.assertFalse(
                db.execute("SELECT 1 FROM chatlog.message_links WHERE event_id=?", (event,)).fetchone()
            )
            self.assertTrue(single_retrieval.saved(db, tid, "source_index")["owner_dialogue"])
        next_tid = await self.finish(self.send("desktop", "10103"))
        next_packet = self.providers.packets[-1]
        items = next_packet["research"]["transcript_memory"][0]["items"]
        self.assertIn("event:" + request["event_id"], {i["message_id"] for i in items})
        self.present(next_tid)
        self.assertTrue(any("records" in wire["state"] for wire in self.wires))
        self.api.clear(self.pid, self.desktop, 0)
        with self.store.connection() as db:
            self.assertFalse(
                db.execute(
                    "SELECT 1 FROM chatlog.owner_dialogue_links WHERE event_id=?", (event,)
                ).fetchone()
            )

    async def test_owner_link_integrity_refuses_mismatched_scope(self):
        from persona_runtime.memory.chat_record_memory import integrity

        self.present(await self.finish(self.send("desktop", "10111")))
        self.values.update({"01": "memory", "31": "answer"})
        self.present(await self.finish(self.send("qq", "10112")))
        with self.store.connection(write=True) as db:
            integrity(db)
            db.execute("SAVEPOINT altered")
            try:
                db.execute("UPDATE chatlog.owner_dialogue_links SET stream='009'")
                with self.assertRaisesRegex(RuntimeErrorBase, "chat_record_owner_link_invalid"):
                    integrity(db)
            finally:
                db.execute("ROLLBACK TO altered")
                db.execute("RELEASE altered")

    async def test_merged_source_order_and_current_sender_survive_jev(self):
        a = self.send("desktop", "10201")
        b = self.send("qq", "10202")
        tid = await self.finish(b)
        packet = self.providers.packets[-1]
        self.assertEqual([m["id"] for m in packet["current"]], [a["event_id"], b["event_id"]])
        self.assertEqual([m["text"] for m in self.wires[0]["state"]["current"]], ["10201", "10202"])
        self.assertEqual(
            [m["message_origin"] for m in self.wires[0]["state"]["current"]],
            [m["message_origin"] for m in packet["current"]],
        )
        self.present(tid)

    async def test_quoted_memory_source_revoked_before_first_lease(self):
        original = self.send("qq", "10301")
        self.present(await self.finish(original))
        self.values.update({"01": "memory", "31": "answer"})
        tid = await self.finish(self.send("desktop", "10302"))
        self.api.withdraw(self.pid, self.qq, original["event_id"], "qq", "456", "123")
        self.assertFalse(self.desktop_offer(tid)["new_offer"])
        self.assertEqual(self.published(tid)["state"], "closed")


class AdditionalCases(PairFixture):
    async def test_final_wire_has_one_copy_of_each_message_and_no_transport(self):
        from dataclasses import replace

        from persona_runtime.ordinary_providers import ReviewedPrivateChatProviders

        self.present(await self.finish(self.send("desktop", "10341")))
        first = self.send("desktop", "10342")
        second = self.send("qq", "10343")
        tid = await self.finish(second)
        original = self.providers.packets[-1]
        writer = SimpleNamespace(
            output_contract_version=None,
            phase_scoped_search=False,
            plain_speech_output=False,
            compatible_writer=False,
        )
        role = replace(original["_reviewed_role"], layout="conversation_history")
        packet = original | {"_reviewed_role": role}
        _, _, messages, request, *_ = ReviewedPrivateChatProviders._prepare_reply(
            writer, self.config.load()["model"], packet
        )
        self.assertEqual(request["messages"], messages)
        self.assertEqual(
            [row["role"] for row in messages], ["system", "user", "user", "assistant", "user", "user"]
        )
        self.assertEqual([row["content"] for row in messages[2:]], ["10341", "801", "10342", "10343"])
        metadata = json.loads(messages[1]["content"])
        self.assertEqual(
            [m["id"] for m in metadata["current_message_refs"]], [first["event_id"], second["event_id"]]
        )
        self.assertEqual(
            [m["message_origin"] for m in metadata["current_message_refs"]],
            [m["message_origin"] for m in original["current"]],
        )
        self.assertEqual(metadata["targets"], [{"current_message": 1}, {"current_message": 2}])
        self.assertNotIn("owner_dialogue", metadata)
        self.assertNotIn("_history_sources", metadata)
        self.present(tid)

    async def test_rollback_restores_original_publication_receipt_and_both_files(self):
        import sqlite3

        original = await self.finish(self.send("qq", "10351"))
        publication = self.published(original)
        newer = self.payload("desktop", "10352")
        with self.store.connection(write=True) as db:
            db.execute("""CREATE TRIGGER p2_test_rollback BEFORE INSERT ON owner_dialogue_members
                        BEGIN SELECT RAISE(ABORT,'p2_rollback'); END""")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "p2_rollback"):
            self.ingress.accept(newer)
        with self.store.connection(write=True) as db:
            db.execute("DROP TRIGGER p2_test_rollback")
            self.assertIsNone(
                db.execute(
                    "SELECT id FROM ingress_receipts WHERE request_id=?", (newer["request_id"],)
                ).fetchone()
            )
            self.assertEqual(
                db.execute("SELECT count(*) FROM owner_dialogue_groups WHERE successor IS NULL").fetchone()[
                    0
                ],
                1,
            )
            self.assertEqual(
                db.execute("SELECT count(*) FROM chatlog.messages WHERE role='user'").fetchone()[0], 1
            )
            self.assertFalse(
                db.execute("SELECT 1 FROM owner_dialogue_groups WHERE successor IS NOT NULL").fetchone()
            )
        self.assertEqual(self.published(original), publication)
        self.assertEqual(self.chat.get(original)["status"], "running")
        self.present(original)
        accepted = self.ingress.accept(newer)
        self.assertEqual(self.ingress.accept(newer)["event_id"], accepted["event_id"])
        tid = await self.finish(accepted)
        self.assertEqual(self.text(self.providers.packets[-1]["current"]), ["10352"])
        self.assertEqual(self.text(self.providers.packets[-1]["dialogue"]), ["10351", "801"])
        self.present(tid)

    async def test_recovery_between_handoff_and_late_writer_receipt(self):
        import asyncio

        start, release = asyncio.Event(), asyncio.Event()
        self.providers.pending = start, release
        old = self.seal(self.send("qq", "10361"))
        original_engine = self.chat
        try:
            await asyncio.wait_for(start.wait(), 10)
            latest = self.send("desktop", "10362")
            self.reopen()
            self.chat.recover()
            self.ingress.recover()
            with self.store.connection() as db:
                self.assertEqual(
                    db.execute(
                        "SELECT state FROM private_reply_attempts WHERE turn_id=?", (old,)
                    ).fetchone()[0],
                    "unknown",
                )
        finally:
            release.set()
            await original_engine.wait()
        tid = await self.finish(latest)
        self.assertEqual(self.text(self.providers.packets[-1]["current"]), ["10361", "10362"])
        self.assertEqual(self.queue.next("875")["state"], "empty")
        with self.store.connection() as db:
            self.assertEqual(
                db.execute("SELECT state FROM private_reply_attempts WHERE turn_id=?", (old,)).fetchone()[
                    0
                ],
                "received",
            )
            self.assertFalse(
                db.execute("SELECT 1 FROM expression_speech_units WHERE turn_id=?", (old,)).fetchone()
            )
        self.present(tid)

    async def test_qq_reference_and_desktop_reference_keep_physical_neighbors(self):
        from persona_runtime.dialogue.quote_context import fit_packet

        qq = self.send("qq", "10311", platform_message_id="10310")
        self.present(await self.finish(qq))
        desk = self.send("desktop", "10312")
        self.present(await self.finish(desk))
        follow = await self.finish(
            self.send("qq", "10313", reference={"kind": "platform_message", "message_id": "10310"})
        )
        packet = self.providers.packets[-1]
        window = packet["_accepted_quote_window"]
        self.assertEqual(window["anchor"]["id"], qq["event_id"])
        self.assertNotIn(desk["event_id"], [r["id"] for r in window["before"] + window["after"]])
        self.assertIn(desk["event_id"], packet["_history_sources"])
        bound = writer_history.materialize(packet, packet["_history_sources"])
        fitted, _ = fit_packet(
            {"evidence": bound["evidence"]}, bound["_accepted_quote_window"], "101", 20000
        )
        self.assertIn(desk["event_id"], [r["id"] for r in fitted["dialogue"]])
        self.present(follow)
        quoted = await self.finish(
            self.send("desktop", "10314", reference={"kind": "desktop_message", "id": desk["event_id"]})
        )
        packet = self.providers.packets[-1]
        window = packet["_accepted_quote_window"]
        self.assertEqual(window["anchor"]["id"], desk["event_id"])
        self.assertNotIn(qq["event_id"], [r["id"] for r in window["before"] + window["after"]])
        fitted, _ = fit_packet({"evidence": packet["evidence"]}, window, "101", 20000)
        self.assertIn(qq["event_id"], [r["id"] for r in fitted["dialogue"]])
        self.assertEqual(len(fitted["dialogue"]), len({r["id"] for r in fitted["dialogue"]}))
        self.present(quoted)

    async def test_qq_quote_does_not_resurrect_a_replaced_whole_draft(self):
        self.providers.body = "10390"
        pending = await self.finish(self.send("qq", "10331", platform_message_id="10330"))
        self.providers.body = "10391"
        self.present(await self.finish(self.send("desktop", "10332")))
        self.assertEqual(self.published(pending)["state"], "closed")
        quoted = await self.finish(
            self.send("qq", "10333", reference={"kind": "platform_message", "message_id": "10330"})
        )
        packet = self.providers.packets[-1]
        window = packet["_accepted_quote_window"]
        self.assertEqual(window["anchor"]["text"], "10331")
        self.assertEqual(window["after"], [])
        self.assertNotIn("10390", self.text(packet["dialogue"]))
        self.assertIn("10391", self.text(packet["dialogue"]))
        self.present(quoted)

    async def test_reopening_the_actual_database_keeps_pair_and_sources(self):
        from persona_runtime.foundation.config import ConfigStore
        from persona_runtime.dialogue.service import RuntimeService
        from persona_runtime.persistence.storage import Store
        from persona_runtime.persistence.transcript import TranscriptService

        first = self.send("desktop", "10321")
        target = self.send("qq", "10322")
        self.present(await self.finish(target))
        self.store = Store(self.paths)
        self.store.initialize()
        self.config = ConfigStore(self.paths)
        self.service = RuntimeService(self.store)
        self.api = TranscriptService(self.store)
        self.reopen()
        self.chat.recover()
        self.ingress.recover()
        dest = await self.finish(self.send("desktop", "10323"))
        packet = self.providers.packets[-1]
        self.assertEqual(self.text(packet["dialogue"]), ["10321", "10322", "801"])
        with self.store.connection() as db:
            src = owner_window.for_turn(db, self.select_turn(db, dest)).prior("event:" + first["event_id"])
            self.assertEqual(src["session_id"], self.desktop)
            self.assertIsNone(src["source_turn_id"])
            self.assertEqual(src["turn_id"], self.ingress.get(target["batch_id"])["turn_id"])
        self.present(dest)

    async def test_full_admin_route_in_process_no_http_listener(self):
        from persona_runtime.dialogue.server import create_app

        app = create_app(self.paths, foreground_only=True, private_chat_providers=self.providers)
        handler = next(r.handler for r in app.router.routes() if r.resource.canonical == "/v1/manage")

        class Request(dict):
            remote = "127.0.0.1"
            method = "POST"
            path = "/v1/manage"

        async def call(token, action, args):
            request = Request(pcar_body={"action": action, "args": args})
            request.headers = {"Authorization": "Bearer " + token}
            return await app.middlewares[0](request, handler)

        try:
            args = {"persona_id": self.pid}
            self.assertEqual(
                (await call(self.config.token("bridge"), "owner.dialogue.status", args)).status, 403
            )
            response = await call(self.config.token(), "owner.dialogue.status", args)
            self.assertTrue(json.loads(response.body)["enabled"])
            disable = args | {
                "enabled": False,
                "expected_revision": 1,
                "operation_id": identifier(),
                "qq": self.qq,
                "desktop": self.desktop,
            }
            self.assertEqual(
                (await call(self.config.token("bridge"), "owner.dialogue.configure", disable)).status, 403
            )
            result = await call(self.config.token(), "owner.dialogue.configure", disable)
            self.assertFalse(json.loads(result.body)["enabled"])
            self.assertNotIn("bot", json.loads(result.body))
        finally:
            await app.on_cleanup[0](app)

    async def test_replay_and_scope_changes_do_not_widen_history(self):
        one = self.send("qq", "10401")
        self.present(await self.finish(one))
        self.link(revision=1)
        tid = await self.finish(self.send("desktop", "10402"))
        self.assertEqual(self.text(self.providers.packets[-1]["dialogue"]), ["10401", "801"])
        with self.store.connection() as db:
            turn = self.select_turn(db, tid)
            window = owner_window.for_turn(db, turn)
            current = window.current[0]
            self.assertEqual(window.prior("event:" + one["event_id"])["session_id"], self.qq)
            with self.assertRaises(RuntimeErrorBase):
                window.prior(current["id"])
        self.present(tid)

    async def test_early_cancel_does_not_erase_existing_platform_ack(self):
        first = await self.finish(self.send("qq", "10501"))
        offer = self.queue.next("875")
        proof = self.qq_ack(offer)
        second = self.send("desktop", "10502")
        self.assertTrue(self.queue.result(proof)["already_applied"])
        self.present(await self.finish(second))
        self.assertEqual(self.chat.get(first)["status"], "completed")
        self.assertEqual(self.queue.next("875")["state"], "empty")

    async def test_withdrawn_before_merge_not_read_by_next_window(self):
        first = self.send("qq", "10601")
        self.api.withdraw(self.pid, self.qq, first["event_id"], "qq", "456", "123")
        other = self.send("desktop", "10602")
        self.clock += 6
        self.ingress.tick()
        await self.chat.wait()
        dest = self.ingress.get(other["batch_id"])["turn_id"]
        self.assertIsNotNone(dest)
        self.assertEqual(self.text(self.providers.packets[-1]["current"]), ["10602"])
        self.assertFalse(self.providers.packets[-1]["dialogue"])
        self.present(dest)

    async def test_stopped_early_turn_keeps_exact_physical_writer_receipts(self):
        one = await self.finish(self.send("qq", "10701"))
        p = self.published(one)
        two = await self.finish(self.send("desktop", "10702"))
        self.present(two)
        with self.store.connection() as db:
            self.assertEqual(
                db.execute(
                    "SELECT count(*) FROM chatlog.messages WHERE publication_id=?", (p["id"],)
                ).fetchone()[0],
                1,
            )
            self.assertFalse(
                db.execute(
                    "SELECT 1 FROM expression_speech_visible WHERE publication_id=?", (p["id"],)
                ).fetchone()
            )
            self.assertEqual(
                db.execute("SELECT state FROM private_reply_attempts WHERE turn_id=?", (one,)).fetchone()[
                    0
                ],
                "received",
            )
        third = await self.finish(self.send("qq", "10703"))
        packet = self.providers.packets[-1]
        hydrated = writer_history.materialize(packet, packet["_history_sources"])
        self.assertEqual(self.text(hydrated["dialogue"]), ["10701", "10702", "801"])
        self.present(third)
