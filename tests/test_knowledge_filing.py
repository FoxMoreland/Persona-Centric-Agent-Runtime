import asyncio
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from persona_runtime.retrieval import knowledge_filing as filing
from persona_runtime.retrieval import knowledge_filing_worker as worker
from persona_runtime.memory import recall_policy
from tests import test_search_v2_knowledge as flow
from tests.test_search_v2_knowledge import URL


class FilingFlow(unittest.IsolatedAsyncioTestCase):
    setUp = flow.KnowledgeFlow.setUp
    reopen = flow.KnowledgeFlow.reopen
    submit = flow.KnowledgeFlow.submit
    consent = flow.KnowledgeFlow.consent
    grant = flow.KnowledgeFlow.grant
    paint = flow.KnowledgeFlow.paint
    show = flow.KnowledgeFlow.show
    continue_turn = flow.KnowledgeFlow.continue_turn
    choose_candidate = flow.KnowledgeFlow.choose_candidate
    wire = flow.KnowledgeFlow.wire
    before_search = flow.KnowledgeFlow.before_search
    completed = flow.KnowledgeFlow.completed

    async def prepare(self):
        wire = patch.object(worker, "check_wire")
        wire.start()
        self.addCleanup(wire.stop)
        with patch(
            "persona_runtime.retrieval.web.search_v2.official_json_post", side_effect=self.wire
        ):
            tid = await self.completed()
        self.seed_legacy_passages(tid)
        with self.store.connection(write=True) as db:
            db.execute("UPDATE web_filing_settings SET last_request=0")
            self.assertEqual(filing.status(db)["pending"], 2)
        return tid

    def seed_legacy_passages(self,tid):
        # Exercise the old queue explicitly as migration/recovery fixture data.
        from persona_runtime.retrieval import knowledge_study, private_lookup
        from persona_runtime.retrieval.web import temporary_search
        from persona_runtime.retrieval.web.search_v2_knowledge import handoff, _live_base, verification_id
        with self.store.connection(write=True) as db:
            turn=dict(db.execute('SELECT * FROM turns WHERE id=?',(tid,)).fetchone())
            report=handoff(db,tid)
            base=_live_base(db,self.config,report['owner'])
            task=json.loads(private_lookup.intent(db,tid)['query_json'])
            knowledge_study._store_semantic(db,turn,base,task,report['binding'],None,{},
                verification_receipt=lambda source:verification_id(tid,source['id']))
            filing.observe(db,report,temporary_search.sources(self.store.paths.home,tid))

    async def test_job_clock_scope_receipt_and_restart(self):
        tid = await self.prepare()

        async def complete(model, messages):
            data = json.loads(messages[1]["content"])
            entries = []
            for i, row in enumerate(data["incoming"], 1):
                self.assertEqual(row["url"], URL)
                entries.append(
                    {
                        "i": i,
                        "parts": [
                            {
                                "quote": row["text"],
                                "family": "new:1",
                                "revision": "new:1",
                                "effective": None,
                                "updated": None,
                            }
                        ],
                    }
                )
            return json.dumps({"entries": entries}), {}

        client = AsyncMock()
        client.complete.side_effect = complete
        engine = SimpleNamespace(store=self.store, config=self.config, client=client)
        with patch.object(
            worker,
            "contract",
            return_value=("test", "", {"max_input_chars": 24000}, "web-filing-v2"),
        ):
            await worker.tick(engine)
            with self.store.connection(write=True) as db:
                self.assertEqual(
                    db.execute("SELECT state FROM web_filing_jobs").fetchone()[0],
                    "received",
                )
                db.execute(
                    "UPDATE web_filing_settings SET last_request=unixepoch(),generation=generation+1"
                )
                at = db.execute(
                    "SELECT last_request FROM web_filing_settings"
                ).fetchone()[0]
                self.assertIsNone(worker.idle(db, at + 1799))
                self.assertIsNotNone(worker.idle(db, at + 1800))
            await worker.tick(engine)
            with self.store.connection(write=True) as db:
                self.assertEqual(
                    db.execute("SELECT count(*) FROM web_filing_links").fetchone()[0], 0
                )
                db.execute("UPDATE web_filing_settings SET last_request=0")
            await worker.tick(engine)
            await worker.tick(engine)
            client.complete.assert_awaited_once()
        with self.store.connection(write=True) as db:
            self.assertEqual(
                db.execute(
                    "SELECT count(DISTINCT family) FROM web_filing_links"
                ).fetchone()[0],
                1,
            )
            items = flow.KnowledgeFlow.local(self, db, tid)
            self.assertEqual(len({r["_family"] for r in items}), 1)
            for row in items:
                self.assertIn("@", row["id"])
            filing.configure(db, False, 0)
            self.assertIsNone(worker.idle(db, at + 9999))
        from persona_runtime.retrieval import local_knowledge

        with patch.object(local_knowledge, "local_only", return_value=True):
            followup = await self.submit("701")
        self.show(followup, "main")
        facts = self.providers.bodies[-1][1]["research"]["facts"]
        self.assertTrue(facts)
        self.assertTrue(all("@" in r["id"] for r in facts))
        with self.store.connection() as db:
            uses = db.execute(
                "SELECT count(DISTINCT revision) FROM web_filing_uses WHERE turn_id=?",
                (followup,),
            ).fetchone()[0]
            self.assertEqual(uses, len({r["id"] for r in facts}))

    async def test_foreground_only_service_leaves_retired_page_queue_untouched(self):
        from persona_runtime.memory.organization import OrganizationEngine

        await self.prepare()
        client=AsyncMock()
        engine=OrganizationEngine(self.store,self.config,client,self.chat,foreground_only=True)
        task=asyncio.create_task(engine.worker())
        try:
            async with asyncio.timeout(15):
                while "answer_knowledge" not in engine.maintenance_status:
                    await asyncio.sleep(.05)
            client.complete.assert_not_awaited()
            with self.store.connection() as db:
                self.assertEqual(filing.status(db)['pending'],2)
        finally:
            engine.maintenance_stop.set()
            await task

    async def test_manual_request_exposes_missing_registration_immediately(self):
        await self.prepare()
        with self.store.connection(write=True) as db:
            db.execute("UPDATE web_filing_settings SET paused='部分区间保留原文'")
        with patch.object(worker,"contract",return_value=None):
            result=filing.request_now(self.store)
        self.assertTrue(result["manual_requested"])
        self.assertEqual(result["paused"],"等待整合模型输入登记")
        self.assertEqual(filing.manage(self.store)["progress"]["id"],result["progress"]["id"])

    async def test_manual_filing_skips_idle_delay_and_waits_for_active_search(self):
        tid = await self.prepare()

        async def complete(model, messages):
            data = json.loads(messages[1]["content"])
            return json.dumps(
                {
                    "entries": [
                        {
                            "i": i,
                            "parts": [
                                {
                                    "quote": row["text"],
                                    "family": "new:1",
                                    "revision": "new:1",
                                    "effective": None,
                                    "updated": None,
                                }
                            ],
                        }
                        for i, row in enumerate(data["incoming"], 1)
                    ]
                }
            ), {}

        client = AsyncMock()
        client.complete.side_effect = complete
        engine = SimpleNamespace(store=self.store, config=self.config, client=client)
        with patch.object(
            worker,
            "contract",
            return_value=("test", "", {"max_input_chars": 24000}, "web-filing-v2"),
        ):
            with self.store.connection(write=True) as db:
                db.execute(
                    "UPDATE web_filing_settings SET last_request=unixepoch()-7200"
                )
                db.execute(
                    "INSERT INTO knowledge_control VALUES (?, 'true')",
                    (filing.AWAITING_MANUAL,),
                )
            await worker.tick(engine)
            client.complete.assert_not_awaited()
            requested = filing.request_now(self.store)
            self.assertTrue(requested["manual_requested"])
            self.assertEqual(
                (requested["progress"]["processed"], requested["progress"]["total"]),
                (0, 2),
            )
            self.assertTrue(filing.request_now(self.store)["manual_requested"])
            with self.store.connection(write=True) as db:
                db.execute("UPDATE web_filing_settings SET last_request=unixepoch()")
                db.execute("UPDATE turns SET status='running' WHERE id=?", (tid,))
            await worker.tick(engine)
            client.complete.assert_not_awaited()
            with self.store.connection(write=True) as db:
                db.execute("UPDATE turns SET status='completed' WHERE id=?", (tid,))
            for _ in range(3):
                await worker.tick(engine)
            client.complete.assert_awaited_once()
            with self.store.connection() as db:
                result = filing.status(db)
                self.assertFalse(result["manual_requested"])
                self.assertFalse(result["awaiting_manual"])
                self.assertEqual(result["pending"], 0)
                progress = result["progress"]
                self.assertEqual(progress["id"], requested["progress"]["id"])
                self.assertEqual(
                    (
                        progress["state"],
                        progress["processed"],
                        progress["filed"],
                        progress["total"],
                    ),
                    ("complete", 2, 2, 2),
                )

    async def test_unfiled_passages_can_be_retried_once_per_click(self):
        await self.prepare()
        with self.store.connection(write=True) as db:
            db.execute("UPDATE web_filing_settings SET backfill_cursor=-1")
            ids = [
                row[0] for row in db.execute("SELECT fact_id FROM web_filing_passages")
            ]
            db.execute(
                "UPDATE web_filing_passages SET state='partial' WHERE fact_id=?",
                (ids[0],),
            )
            db.execute(
                "UPDATE web_filing_passages SET state='invalid' WHERE fact_id=?",
                (ids[1],),
            )
            status = filing.status(db)
            self.assertEqual(status["pending"], 0)
            self.assertEqual(status["retryable"], 2)
            self.assertTrue(status["can_run_now"])
        self.assertEqual(filing.request_now(self.store)["pending"], 2)
        self.assertEqual(filing.request_now(self.store)["pending"], 2)
        client = AsyncMock()
        client.complete.return_value = ('{"entries":[]}', {})
        engine = SimpleNamespace(store=self.store, config=self.config, client=client)
        with patch.object(
            worker,
            "contract",
            return_value=("test", "", {"max_input_chars": 24000}, "web-filing-v2"),
        ):
            for _ in range(5):
                await worker.tick(engine)
        client.complete.assert_awaited_once()
        with self.store.connection() as db:
            status = filing.status(db)
            self.assertEqual(status["pending"], 0)
            self.assertEqual(status["retryable"], 2)
            self.assertTrue(status["can_run_now"])
            progress = status["progress"]
            self.assertEqual(
                (
                    progress["state"],
                    progress["processed"],
                    progress["filed"],
                    progress["unfiled"],
                ),
                ("complete", 2, 0, 2),
            )

    def test_missing_index_uses_only_unambiguous_original_quote(self):
        shared = "712"
        data = {
            "incoming": [
                {"id": "801", "text": "711 712"},
                {"id": "802", "text": "713 712"},
            ],
            "candidates": [],
        }
        parts = [
            {"quote": quote, "family": "new:1", "revision": "new:2"}
            for quote in ("711", shared)
        ]
        raw = json.dumps({"entries": [{"parts": parts}]})
        issues = []
        links = worker.validated(raw, data, "job", "web-filing-v2", issues)
        self.assertEqual([link[:3] for link in links], [("801", 0, 3)])
        self.assertIn("filing_quote", issues)

    async def test_disabling_filing_discards_manual_request(self):
        await self.prepare()
        self.assertTrue(filing.request_now(self.store)["manual_requested"])
        with self.store.connection(write=True) as db:
            self.assertFalse(filing.configure(db, False, 0)["manual_requested"])
        self.assertFalse(filing.request_now(self.store)["can_run_now"])

    async def test_identical_recapture_reuses_links_before_a_model_claim(self):
        first = await self.prepare()
        with self.store.connection(write=True) as db:
            facts = db.execute(
                "SELECT fact_id,anchor FROM web_filing_passages ORDER BY rowid"
            ).fetchall()
            for index, (key, anchor) in enumerate(facts):
                family, revision = str(index), str(index)
                db.execute("INSERT INTO web_filing_families VALUES(?)", (family,))
                db.execute(
                    "INSERT INTO web_filing_revisions VALUES(?,?,?)",
                    (family, revision, anchor),
                )
                db.execute(
                    "INSERT INTO web_filing_links VALUES(?,0,1,?,?,NULL,NULL)",
                    (key, family, revision),
                )
            db.execute("UPDATE web_filing_passages SET state='done'")
        self.sent.clear()
        with patch(
            "persona_runtime.retrieval.web.search_v2.official_json_post", side_effect=self.wire
        ):
            again = await self.completed()
        self.assertNotEqual(first, again)
        self.seed_legacy_passages(again)
        with self.store.connection(write=True) as db:
            self.assertEqual(filing.status(db)["pending"], 2)
            filing.copy_exact(db)
            self.assertEqual(filing.status(db)["pending"], 0)
            self.assertEqual(
                db.execute("SELECT count(*) FROM web_filing_revisions").fetchone()[0], 2
            )
            self.assertEqual(
                db.execute("SELECT count(*) FROM web_observations").fetchone()[0], 4
            )

    async def test_revoked_scope_during_call_never_publishes_links(self):
        await self.prepare()

        async def received(_model, messages):
            self.grant(False)
            packet = json.loads(messages[1]["content"])
            return json.dumps(
                {
                    "entries": [
                        {"i": i, "parts": []}
                        for i in range(1, len(packet["incoming"]) + 1)
                    ]
                }
            ), {}

        client = AsyncMock()
        client.complete.side_effect = received
        engine = SimpleNamespace(store=self.store, config=self.config, client=client)
        with patch.object(
            worker,
            "contract",
            return_value=("test", "", {"max_input_chars": 12000}, "web-filing-v2"),
        ):
            await worker.tick(engine)
            await worker.tick(engine)
            await worker.tick(engine)
        client.complete.assert_awaited_once()
        with self.store.connection() as db:
            self.assertEqual(
                db.execute("SELECT state FROM web_filing_jobs").fetchone()[0], "stale"
            )
            self.assertEqual(
                db.execute("SELECT count(*) FROM web_filing_links").fetchone()[0], 0
            )

    async def test_unknown_call_is_not_replayed(self):
        await self.prepare()
        client = AsyncMock()
        client.complete.side_effect = TimeoutError()
        engine = SimpleNamespace(store=self.store, config=self.config, client=client)
        with patch.object(
            worker,
            "contract",
            return_value=("test", "", {"max_input_chars": 12000}, "web-filing-v2"),
        ):
            with self.assertRaises(TimeoutError):
                await worker.tick(engine)
            await worker.tick(engine)
        client.complete.assert_awaited_once()
        with self.store.connection() as db:
            self.assertEqual(
                db.execute("SELECT state FROM web_filing_jobs").fetchone()[0], "unknown"
            )

    async def test_hour_and_day_caps_preserve_pending_sources(self):
        import time

        tid = await self.prepare()
        client = AsyncMock()
        engine = SimpleNamespace(store=self.store, config=self.config, client=client)
        for amount, age in ((12, 0), (48, 7200)):
            with self.store.connection(write=True) as db:
                db.execute("DELETE FROM web_filing_jobs")
                db.executemany(
                    """INSERT INTO web_filing_jobs VALUES(?,?,?,0,'done','{}',NULL,NULL,?,?)""",
                    [
                        (str(i), "s", time.time() - age, "hash", tid)
                        for i in range(amount)
                    ],
                )
            with patch.object(
                worker,
                "contract",
                return_value=("test", "", {"max_input_chars": 20000}, "web-filing-v2"),
            ):
                await worker.tick(engine)
            with self.store.connection() as db:
                self.assertEqual(filing.status(db)["pending"], 2)
                self.assertEqual(filing.status(db)["paused"], "已达后台自动整合配额")
            client.complete.assert_not_awaited()

    async def test_manual_run_skips_saturated_auto_quota(self):
        import time

        tid = await self.prepare()
        with self.store.connection(write=True) as db:
            db.executemany(
                "INSERT INTO web_filing_jobs VALUES(?,?,?,0,'done','{}',NULL,NULL,?,?)",
                [(str(i), "s", time.time(), "hash", tid) for i in range(48)],
            )
        client = AsyncMock()
        client.complete.return_value = ('{"entries":[]}', {})
        engine = SimpleNamespace(store=self.store, config=self.config, client=client)
        with patch.object(
            worker,
            "contract",
            return_value=("test", "", {"max_input_chars": 24000}, "web-filing-v2"),
        ):
            await worker.tick(engine)
            client.complete.assert_not_awaited()
            self.assertTrue(filing.request_now(self.store)["manual_requested"])
            await worker.tick(engine)
        client.complete.assert_awaited_once()
        with self.store.connection() as db:
            trigger = db.execute("""SELECT json_extract(input_json,'$.trigger')
                FROM web_filing_jobs WHERE state='received'""").fetchone()[0]
            self.assertEqual(trigger, "manual")
            self.assertEqual(
                db.execute(
                    "SELECT category FROM model_call_meter ORDER BY id DESC LIMIT 1"
                ).fetchone()[0],
                "knowledge_filing_manual",
            )

    async def test_manual_receipts_do_not_consume_auto_quota(self):
        import time

        tid = await self.prepare()
        with self.store.connection(write=True) as db:
            db.executemany(
                "INSERT INTO web_filing_jobs VALUES(?,?,?,0,'done',?,NULL,NULL,?,?)",
                [
                    (str(i), "s", time.time(), '{"trigger":"manual"}', "hash", tid)
                    for i in range(48)
                ],
            )
        client = AsyncMock()
        client.complete.return_value = ('{"entries":[]}', {})
        engine = SimpleNamespace(store=self.store, config=self.config, client=client)
        with patch.object(
            worker,
            "contract",
            return_value=("test", "", {"max_input_chars": 24000}, "web-filing-v2"),
        ):
            await worker.tick(engine)
        client.complete.assert_awaited_once()
        with self.store.connection() as db:
            trigger = db.execute("""SELECT json_extract(input_json,'$.trigger')
                FROM web_filing_jobs WHERE state='received'""").fetchone()[0]
            self.assertEqual(trigger, "automatic")


class TimeProjection(unittest.TestCase):
    def test_active_pool_changes_at_wall_clock_threshold(self):
        import math
        import tempfile
        from pathlib import Path

        from persona_runtime.retrieval import semantic_knowledge as semantic
        from persona_runtime.characters.character_embedding import DIMENSION, numpy_module
        from persona_runtime.foundation.paths import RuntimePaths

        np = numpy_module()

        class Encoder:
            def identity(self):
                return {"fingerprint": "time-projection-test"}

            def chunks(self, text):
                return [{"text": text}]

            def embed_query(self, parts):
                vector = np.zeros((1, DIMENSION), dtype="<f4")
                vector[0, 0] = 1
                return None, vector

            def embed_documents(self, parts):
                vectors = np.zeros((len(parts), DIMENSION), dtype="<f4")
                for idx, text in enumerate(parts):
                    score = 0.99 if text.endswith("100") else 0.86
                    vectors[idx, :2] = [score, math.sqrt(1 - score**2)]
                return vectors

        rows = [
            {
                "id": str(i),
                "title": str(i),
                "text": "100" if i < 3 else "200",
                "url": URL + str(i),
                "index_labels": [],
                "_age": (0 if i < 3 else 5 * 86400, 0.65),
                "_now": 20 * 86400,
            }
            for i in range(5)
        ]
        with tempfile.TemporaryDirectory() as directory:
            paths = RuntimePaths(Path(directory))

            def ids(question):
                return [
                    r["id"]
                    for r in semantic.rank(
                        paths, question, rows, encoder=Encoder(), limit=3
                    )
                ]

            self.assertEqual(ids("100"), ["0", "1", "2"])
            for row in rows:
                row["_now"] = 27 * 86400
            self.assertEqual(ids("100"), ["0", "3", "4"])
            self.assertEqual(ids(URL + "1"), ["1", "0", "2"])

    def test_page_timestamps_and_late_duplicate(self):
        self.assertEqual(
            filing.page_updated("最后更新：2026-11-25 20:10（UTC+8）"),
            "2026-11-25T12:10:00+00:00",
        )
        self.assertIsNone(filing.page_updated("2026-11-25 20:10"))

        def snap(body, at):
            return {
                "id": str(at),
                "url": URL,
                "source_kind": "page_content",
                "_body": body,
                "_observed": at,
                "_permission": "s",
                "_age": (at, 0.65),
            }

        first, latest, repeat = snap("111", 100), snap("222", 200), snap("111", 300)
        self.assertEqual(
            filing.revisions_for_query([first, latest, repeat], ""), [latest]
        )
        self.assertEqual(
            filing.revisions_for_query([first, latest, repeat], "", as_of=150), [first]
        )

    def test_distinct_conditions_and_offsets_survive_a_partial_merge(self):
        raw = {
            "id": "a",
            "url": URL,
            "text": "123456",
            "span": [10, 16],
            "_age": (10, 0.65),
            "_links": [
                (0, 2, "family-a", "revision-a", None, None, 10),
                (4, 6, "family-b", "revision-b", None, None, 10),
            ],
        }
        pieces = filing.segments([raw])
        self.assertEqual([p["text"] for p in pieces], ["12", "34", "56"])
        self.assertEqual([p["span"] for p in pieces], [[10, 12], [12, 14], [14, 16]])
        self.assertEqual(filing.segments([raw], [pieces[1]["id"]])[0]["text"], "34")
        self.assertEqual(filing.segments([raw], ["a"])[0]["text"], "123456")

    def test_clock_anchor_and_historical_snapshot(self):
        old = {
            "id": "a",
            "text": "1",
            "url": URL,
            "_observed": 100,
            "_source_time": None,
            "_family": "family",
            "_revision": "1",
        }
        new = dict(old, id="b", text="2", _observed=200, _revision="2")
        self.assertEqual(filing.revisions_for_query([old, new], ""), [new])
        self.assertAlmostEqual(
            recall_policy.priority("native", 0.65, 0, 14 * 86400), 0.325
        )
        self.assertEqual(
            filing.order(
                [
                    (0.91, dict(old, _age=(0, 0.65))),
                    (0.91, dict(new, _age=(86400, 0.65))),
                ],
                86400,
            )[0][1]["id"],
            "b",
        )
