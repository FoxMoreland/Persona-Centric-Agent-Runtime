"""Offline, numeric fixtures for the paired desktop reader. Never starts a server."""

import hashlib
import json
import sqlite3
from unittest.mock import patch

from persona_runtime.dialogue.sessions import owner_timeline as timeline
from persona_runtime.channels.desktop import workbench_timeline
from persona_runtime.persistence.chat_record_store import companion
from persona_runtime.foundation.config import atomic_json
from persona_runtime.foundation.models import RuntimeErrorBase, identifier
from persona_runtime.channels.qq.qq_native_reply import FULL_LOCAL_FILE
from tests.test_owner_dialogue import PairFixture


class OwnerTimeline(PairFixture):
    def read(self, **kwargs):
        return timeline.page(self.store, self.pid, self.desktop, **kwargs)

    def files(self):
        return [
            hashlib.sha256(p.read_bytes()).hexdigest()
            for p in (self.store.path, companion(self.store.path))
        ]

    def test_interleaved_history_keyset_round_trip(self):
        from time import perf_counter

        from persona_runtime.dialogue.sessions import owner_dialogue
        from persona_runtime.foundation.models import timestamp
        from tests.m71_fixtures import seed_turn

        expected = []
        with self.store.connection(write=True) as db:
            pair = owner_dialogue._record(db, self.pid)
            token = owner_dialogue.authority(db, self.config, self.config.load(), pair)
            for n in range(4097):
                key = str(141000 + n)
                sid, channel = (self.qq, "qq") if n % 2 else (self.desktop, "desktop")
                attrs = {"channel": "qq", "bot": "456", "peer": "123"} if n % 2 else {}
                eid = seed_turn(db, self.pid, sid, key, [key], day=timestamp(), **attrs)[0]
                expected.append("event:" + eid)
                owner_dialogue.intake(
                    db,
                    self.chat,
                    token,
                    pid=self.pid,
                    sid=sid,
                    channel=channel,
                    event=eid,
                    turn=key,
                    profile={},
                    character={},
                    combine=False,
                )
        files = self.files()
        with timeline.read_pair(self.store) as db:
            for sign, order, edge in (("<", "DESC", 2**63 - 1), (">", "ASC", 1)):
                plan = "EXPLAIN QUERY PLAN " + timeline._ROWS.format(relation=sign, order=order)
                details = [row[3] for row in db.execute(plan, (self.pid, self.qq, pair["stream"], edge))]
                self.assertTrue(any("messages_session" in line for line in details))
                self.assertFalse(any("TEMP B-TREE FOR ORDER BY" in line for line in details))
        elapsed = []

        def get(cursor=None):
            start = perf_counter()
            data = self.read(cursor=cursor)
            elapsed.append(1000 * (perf_counter() - start))
            self.assertLessEqual(len(data["messages"]), 40)
            return data

        data = get()
        backward = [m["id"] for m in data["messages"]]
        while data["older"]:
            data = get(data["older"])
            backward[:0] = [m["id"] for m in data["messages"]]
        self.assertEqual(backward, expected)
        forward = [m["id"] for m in data["messages"]]
        while data["newer"]:
            data = get(data["newer"])
            forward.extend(m["id"] for m in data["messages"])
        self.assertEqual(forward, expected)
        self.assertEqual(files, self.files())
        self.assertEqual(self.providers.calls, [])
        self.timeline_evidence = {
            "originals": len(expected),
            "read_operations": len(elapsed),
            "forward_exact": True,
            "backward_exact": True,
            "pair_unchanged": True,
            "first_ms": round(elapsed[0], 3),
            "median_ms": round(sorted(elapsed)[len(elapsed) // 2], 3),
            "p95_ms": round(sorted(elapsed)[int(len(elapsed) * 0.95)], 3),
        }

    def test_empty_pair_is_a_read_only_snapshot(self):
        start = self.files()
        with timeline.read_pair(self.store) as db:
            self.assertTrue(db.execute("PRAGMA query_only").fetchone()[0])
            for table in ("chat_archive_work", "chatlog.messages"):
                with self.assertRaises(sqlite3.OperationalError):
                    db.execute("DELETE FROM " + table)
        with patch.object(self.store, "connection", side_effect=AssertionError):
            result = self.read()
            self.assertEqual(result["messages"], [])
            self.assertIsNone(self.read(version=result["version"])["messages"])
        self.assertEqual(start, self.files())

    def test_read_does_not_flush_an_unresolved_archive_job(self):
        with sqlite3.connect(self.store.path) as db:
            db.execute("INSERT INTO chat_archive_work(kind,source_id) VALUES ('event','501')")
        db.close()
        before = self.files()
        with self.assertRaisesRegex(RuntimeErrorBase, "chat_record_recovery_required"):
            self.read()
        self.assertEqual(before, self.files())
        with sqlite3.connect(self.store.path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM chat_archive_work").fetchone()[0], 1)
            db.execute("DELETE FROM chat_archive_work WHERE source_id='501'")
        db.close()

    def test_unsealed_inputs_are_addressed_before_any_turn(self):
        payload = self.payload("qq", "11001", platform_message_id="99998")
        a = self.ingress.accept(payload)
        original = self.read()
        self.assertEqual(original["messages"][0]["channel"], "qq")
        self.assertEqual(original["messages"][0]["time_source"], "platform")
        b = self.send("desktop", "11001")
        self.assertEqual(self.ingress.accept(payload)["event_id"], a["event_id"])
        result = self.read(version=original["version"])
        self.assertEqual([r["id"] for r in result["messages"]], ["event:" + x["event_id"] for x in (a, b)])
        self.assertEqual([r["reply_channel"] for r in result["messages"]], ["desktop", "desktop"])
        self.assertNotIn("lease_id", json.dumps(result))
        self.assertNotIn("99998", json.dumps(result))
        self.assertNotIn("sender", json.dumps(result))
        with self.store.connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM turns").fetchone()[0], 0)

    async def test_pre_pair_history_and_unrelated_contacts_stay_out(self):
        from persona_runtime.dialogue.sessions import sessions
        from persona_runtime.foundation.models import timestamp
        from tests.m71_fixtures import seed_turn

        self.link(False, revision=1)
        self.present(await self.finish(self.send("desktop", "11141")))
        self.present(await self.finish(self.send("qq", "11142")))
        self.link(revision=2)
        with self.store.connection(write=True) as db:
            other = sessions.select(db, self.pid, "qq", origin={"bot": "456", "sender": "124"})
            seed_turn(
                db,
                self.pid,
                other,
                "14191",
                ["11143"],
                day=timestamp(),
                channel="qq",
                bot="456",
                peer="124",
            )
        self.api.authorize_history(self.pid, other, True, "qq", "456", "124")
        self.send("qq", "11144")
        self.assertEqual(self.text(self.read()["messages"]), ["11144"])

    async def test_missing_platform_proof_never_reveals_body(self):
        self.providers.body = "21150"
        self.present(await self.finish(self.send("qq", "11151")))
        page = self.read()
        self.assertEqual(self.text(page["messages"]), ["11151", "21150"])
        with self.store.connection(write=True) as db:
            db.execute("DELETE FROM knowledge_control WHERE key LIKE 'qq.platform.speech.%'")
        redacted = self.read(version=page["version"])["messages"][-1]
        self.assertEqual(redacted["state"], "unknown")
        self.assertNotIn("text", redacted)

    async def test_no_raw_or_fragment_text_fallback(self):
        self.present(await self.finish(self.send("desktop", "11161")))
        self.present(await self.finish(self.send("qq", "11162")))
        from contextlib import contextmanager

        actual = timeline.read_pair

        @contextmanager
        def guarded(store):
            with actual(store) as db:

                def reject(action, table, column, database, view):
                    if (
                        action == sqlite3.SQLITE_READ
                        and database == "main"
                        and (table, column)
                        in {
                            ("events", "text"),
                            ("raw_events", "payload_json"),
                            ("expression_speech_items", "text"),
                            ("expression_speech_units", "body"),
                            ("expression_speech_publications", "body"),
                            ("expression_speech_visible", "text"),
                            ("private_reply_attempts", "body"),
                        }
                    ):
                        return sqlite3.SQLITE_DENY
                    return sqlite3.SQLITE_OK

                db.set_authorizer(reject)
                yield db

        with patch.object(timeline, "read_pair", guarded):
            self.assertEqual(self.text(self.read()["messages"]), ["11161", "801", "11162", "801"])

    async def test_paging_both_directions_is_stable_across_new_intake(self):
        for n in range(3):
            self.providers.body = str(21001 + n)
            self.present(await self.finish(self.send("desktop" if n % 2 else "qq", str(11011 + n))))
        newest = self.read(limit=2)
        self.assertEqual(self.text(newest["messages"]), ["11013", "21003"])
        self.assertIsNone(newest["newer"])
        self.send("desktop", "11014")
        start = self.files()
        middle = self.read(cursor=newest["older"], limit=2)
        oldest = self.read(cursor=middle["older"], limit=2)
        self.assertEqual(self.text(middle["messages"]), ["11012", "21002"])
        self.assertEqual(self.text(oldest["messages"]), ["11011", "21001"])
        self.assertIsNone(oldest["older"])
        self.assertEqual(self.read(cursor=oldest["newer"], limit=2)["messages"], middle["messages"])
        self.assertEqual(self.read(cursor=middle["newer"], limit=2)["messages"], newest["messages"])
        self.assertEqual(
            self.text(self.read(limit=2, version=newest["version"])["messages"]), ["21003", "11014"]
        )
        pages = [oldest, middle, newest]
        seqs = [int(r["position"]) for page in pages for r in page["messages"]]
        self.assertEqual(seqs, sorted(set(seqs)))
        self.assertEqual(self.files(), start)
        self.assertEqual(len(self.providers.packets), 3)

    async def test_pending_offer_and_full_desktop_confirmation(self):
        self.providers.body = "21011"
        tid = await self.finish(self.send("desktop", "11021"))
        before = self.files()
        wait = self.read()
        self.assertEqual(wait["messages"][-1]["state"], "pending")
        self.assertNotIn("21011", json.dumps(wait))
        self.assertEqual(self.files(), before)
        offer = self.desktop_offer(tid)
        offered = self.read(version=wait["version"])
        self.assertEqual(offered["messages"][-1]["state"], "offered")
        self.assertNotIn("text", offered["messages"][-1])
        self.desktop_ack(tid, offer)
        done = self.read(version=offered["version"])
        self.assertEqual(self.text(done["messages"]), ["11021", "21011"])
        self.assertEqual(done["messages"][-1]["state"], "presented")
        self.assertEqual(done["messages"][-1]["id"], wait["messages"][-1]["id"])
        self.assertIsNone(self.read(version=done["version"])["messages"])

    async def test_partial_qq_has_counts_only_until_entire_message_is_confirmed(self):
        from datetime import datetime, timedelta

        class Later(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime.now(tz) + timedelta(seconds=2)

        body = self.providers.body = "21021。\n\n21022。"
        tid = await self.finish(self.send("qq", "11031"))
        first = self.queue.next("875")
        self.qq_ack(first, mid="201")
        before = self.files()
        partial = self.read()["messages"][-1]
        self.assertEqual((partial["state"], partial["shown"], partial["total"]), ("partial", 1, 2))
        self.assertNotIn("text", partial)
        self.assertEqual(before, self.files())
        with patch("persona_runtime.channels.qq.qq_native_reply.datetime", Later):
            second = self.queue.next("875")
        self.qq_ack(second, mid="202")
        final = self.read()["messages"]
        self.assertEqual(len(final), 2)
        self.assertEqual(final[-1]["id"], partial["id"])
        self.assertEqual(final[-1]["text"], body)
        self.assertEqual(final[-1]["shown"], 2)
        self.assertEqual(self.chat.get(tid)["status"], "completed")

    async def test_unknown_result_stays_unsettled_when_browsed(self):
        await self.finish(self.send("qq", "11041"))
        self.qq_ack(self.queue.next("875"), "unknown")
        before = self.files()
        for _ in range(3):
            row = self.read()["messages"][-1]
            self.assertEqual(row["state"], "unknown")
            self.assertNotIn("text", row)
        self.assertEqual(self.files(), before)
        self.assertEqual(self.queue.next("875")["state"], "unsettled")

    async def test_superseded_draft_does_not_form_a_timeline_entry(self):
        self.providers.body = "21051"
        old = await self.finish(self.send("qq", "11051"))
        oldid = self.read()["messages"][-1]["id"]
        self.providers.body = "21052"
        new = await self.finish(self.send("desktop", "11052"))
        self.present(new)
        page = self.read()
        self.assertEqual(self.text(page["messages"]), ["11051", "11052", "21052"])
        self.assertEqual([r["channel"] for r in page["messages"]], ["qq", "desktop", "desktop"])
        self.assertNotIn(oldid, {r["id"] for r in page["messages"]})
        self.assertEqual(self.published(old)["body"], "21051")

    async def test_explicitly_held_and_interrupted_batches_are_not_history(self):
        pol = self.ingress.current_policy(self.pid, "desktop")
        self.ingress.update_policy(
            self.pid, "desktop", "natural_batch", pol["id"], identifier(), manual_confirmation=True
        )
        held = self.send("desktop", "11061")
        self.assertFalse(self.read()["messages"])
        self.send("qq", "11062")
        self.reopen()
        self.ingress.recover()
        self.assertFalse(self.read()["messages"])
        self.present(await self.finish(held, "confirm"))
        self.assertEqual(self.text(self.read()["messages"]), ["11061", "801"])

    async def test_revocation_and_clears_recheck_both_physical_windows(self):
        original = self.send("qq", "11071")
        self.present(await self.finish(self.send("desktop", "11072")))
        saved = self.read(limit=1)
        self.api.withdraw(self.pid, self.qq, original["event_id"], "qq", "456", "123")
        self.assertEqual(self.text(self.read()["messages"]), ["11072"])
        self.api.clear(self.pid, self.desktop, 0)
        with self.assertRaisesRegex(RuntimeErrorBase, "cursor_expired"):
            self.read(cursor=saved["older"])
        self.assertEqual(self.read()["messages"], [])
        self.api.authorize_history(self.pid, self.qq, False, "qq", "456", "123")
        with self.assertRaisesRegex(RuntimeErrorBase, "history_disabled"):
            self.read()

    async def test_rights_and_new_pair_invalidate_old_cursor(self):
        self.send("qq", "11081")
        self.send("desktop", "11082")
        first = self.read(limit=1)
        self.privacy(self.qq, False)
        with self.assertRaisesRegex(RuntimeErrorBase, "history_disabled"):
            self.read(version=first["version"])
        self.api.authorize_history(self.pid, self.qq, True, "qq", "456", "123")
        with self.assertRaisesRegex(RuntimeErrorBase, "consent_required"):
            self.read(version=first["version"])
        self.privacy(self.qq, True)
        with self.assertRaisesRegex(RuntimeErrorBase, "cursor_expired"):
            self.read(cursor=first["older"])
        self.link(False, revision=1)
        with self.assertRaisesRegex(RuntimeErrorBase, "unavailable"):
            self.read()
        self.link(revision=2)
        self.assertEqual(self.read()["messages"], [])
        with self.assertRaisesRegex(RuntimeErrorBase, "cursor_expired"):
            self.read(cursor=first["older"])

    def test_malformed_cursors_and_wrong_sessions_are_rejected(self):
        for bad in (True, -1, 0, 81, "3"):
            with self.assertRaisesRegex(RuntimeErrorBase, "invalid_page_cursor"):
                self.read(limit=bad)
        for bad in (
            1,
            [],
            {"edge": -1},
            {"direction": "before", "edge": "9223372036854775808", "scope": "1"},
            {"direction": "after", "edge": "01", "scope": "1"},
        ):
            with self.assertRaisesRegex(RuntimeErrorBase, "invalid_page_cursor"):
                self.read(cursor=bad)
        for pid, sid in ((self.pid, self.qq), (identifier(), self.desktop), (self.pid, identifier())):
            with self.assertRaisesRegex(RuntimeErrorBase, "unavailable"):
                timeline.page(self.store, pid, sid)
        atomic_json(self.paths.home / FULL_LOCAL_FILE, self.marker | {"audience": "general"})
        with self.assertRaises(RuntimeErrorBase):
            self.read()

    def test_invalid_input_witness_fails_closed(self):
        submitted = self.send("desktop", "11091")
        with self.store.connection(write=True) as db:
            db.execute(
                "UPDATE owner_dialogue_members SET origin_hash=? WHERE event_id=?",
                ("0" * 64, submitted["event_id"]),
            )
        with self.assertRaisesRegex(RuntimeErrorBase, "source_changed"):
            self.read()

    def test_large_page_breaks_only_between_originals(self):
        self.send("desktop", "1" * 600)
        self.send("desktop", "2" * 600)
        with patch.object(timeline, "PAGE_BYTES", 700):
            latest = self.read()
            self.assertEqual(self.text(latest["messages"]), ["2" * 600])
            older = self.read(cursor=latest["older"])
            self.assertEqual(self.text(older["messages"]), ["1" * 600])
            self.assertIsNone(older["older"])

    def test_paired_history_is_separate_from_ordinary_desktop_presentation(self):
        self.assertTrue(workbench_timeline.page(self.store, self.pid, self.desktop)["owner_history"])
        self.send("qq", "11101")
        result = self.read()
        self.assertEqual(self.text(result["messages"]), ["11101"])
        self.assertFalse(workbench_timeline.page(self.store, self.pid, self.desktop)["turns"])
        self.assertFalse(self.api.read(self.pid, self.desktop)["messages"])
        self.link(False, revision=1)
        self.assertNotIn("owner_history", workbench_timeline.page(self.store, self.pid, self.desktop))

    async def test_local_admin_and_workbench_route_without_listener(self):
        from persona_runtime.dialogue.server import create_app
        from persona_runtime.channels.desktop.workbench_import import WorkbenchData

        app = create_app(self.paths, foreground_only=True, private_chat_providers=self.providers)
        handler = next(r.handler for r in app.router.routes() if r.resource.canonical == "/v1/manage")

        class Request(dict):
            remote = "127.0.0.1"
            method = "POST"
            path = "/v1/manage"

        async def fetch(token):
            request = Request(
                pcar_body={
                    "action": "desktop.timeline.owner",
                    "args": {"pid": self.pid, "sid": self.desktop},
                }
            )
            request.headers = {"Authorization": "Bearer " + token}
            return await app.middlewares[0](request, handler)

        try:
            self.send("qq", "11111")
            before = self.files()
            self.assertEqual((await fetch(self.config.token("bridge"))).status, 403)
            response = await fetch(self.config.token())
            self.assertEqual(response.status, 200)
            page = json.loads(response.body)
            self.assertEqual(self.text(page["messages"]), ["11111"])
            data = WorkbenchData(self.paths, lambda: None)
            with patch.object(data._client, "manage", return_value=page) as call:
                self.assertEqual(data.live_owner_timeline(self.pid, self.desktop), page)
                call.assert_called_once_with(
                    "desktop.timeline.owner", pid=self.pid, sid=self.desktop, cursor=None, version=None
                )
            self.assertEqual(before, self.files())
        finally:
            await app.on_cleanup[0](app)
