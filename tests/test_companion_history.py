"""Test export v3 with synthetic numeric material and no external services."""

import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from persona_runtime.imports import companion_history as history
from persona_runtime.dialogue import unified
from persona_runtime.persistence.chat_record_store import integrity
from persona_runtime.community_launch import initialize, open_work
from persona_runtime.imports.companion_export import Export, transcribe
from persona_runtime.retrieval.conversation_search import ConversationIndex
from persona_runtime.foundation.models import RuntimeErrorBase, identifier
from persona_runtime.foundation.paths import RuntimePaths
from tests.test_community_200 import Recording


def pack(windows):
    file = io.BytesIO()
    with zipfile.ZipFile(file, "w") as z:
        z.writestr("manifest.json", json.dumps({"export_format_version": 3}))
        index = []
        for name, rows in windows.items():
            index.append(dict(id=name, title=name, message_count=len(rows)))
            z.writestr(
                "chat_sessions/" + name + ".json",
                json.dumps({"id": name, "current_message_id": rows[-1]["id"], "messages": rows}),
            )
        z.writestr("chat_session_index.json", json.dumps(index))
    return file.getvalue()


def node(i, text=None, **override):
    role = "USER" if i % 2 else "ASSISTANT"
    clock = "2024-09-08T10:00:%02d.%03dZ" % ((i // 2) % 60, 100 + i % 2)
    return (
        dict(
            id=i,
            parent_id=(i - 1 if i > 1 else None),
            role=role,
            inserted_at=clock,
            status="FINISHED",
            fragments=[
                dict(type="REQUEST" if i % 2 else "RESPONSE", content=text or str(11000 + i)),
                dict(type="THINK", content="999999"),
            ],
        )
        | override
    )


def batch(n):
    return [node(i) for i in range(1, n + 1)]


class History(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.paths = RuntimePaths(Path(self.temp.name).resolve() / "test")
        initialize(self.paths, "700", "701", "7100", True)
        self.transport = Recording()
        self.w = open_work(self.paths, None, self.transport)
        self.w.provider.attach(self.w)
        self.cid = self.w.conversation.id
        self.addAsyncCleanup(self.w.close)

    def plan(self, windows, choices=None, source="A", decisions=None):
        selections = Export(pack(windows)).selection(choices or [{"id": k} for k in windows])
        with self.w.store.connection() as db:
            return history.Plan(db, self.cid, source, selections, decisions)

    def commit(self, p):
        with self.w.store.connection(write=True) as db:
            return history.commit(
                db,
                self.w.pid,
                self.cid,
                p.label,
                tuple(c.window for c in p.changes),
                {c.window.ident: c.choice for c in p.changes},
                p.key,
            )

    async def send(self, rid, channel="desktop", quote=None):
        client = self.w.client(channel)
        row = client.submit(rid, rid, quote=quote)
        b = self.w.ingress.get(row["batch_id"])
        self.w.ingress.action(b["id"], "seal", b["revision"], identifier(), self.w.pid)
        await self.w.chat.wait()
        s = client.pending()
        self.assertEqual(s["state"], "pending")
        args = rid, s["publication_id"], s["revision"], identifier()
        reply = client.take(*args)
        client.confirm(*args, reply["digest"], "collected")
        client.confirm(*args, reply["digest"], "relayed")

    def page(self, n=13):
        p = self.w.history(limit=n)
        allrows = p["messages"]
        while p["older"]:
            p = self.w.history(cursor=p["older"], limit=n)
            allrows = p["messages"] + allrows
        self.assertEqual(len(set(r["id"] for r in allrows)), len(allrows))
        return allrows

    async def test_D1_D2_cross_window_append_quote_and_repeat(self):
        data = {"10": batch(80), "11": batch(20), "12": [node(1, "99818")]}
        initial = self.plan(data, [{"id": "10"}, {"id": "11"}])
        self.assertEqual(self.commit(initial)["added"], 100)
        self.assertFalse(self.w.history(query="99818")["messages"])
        self.assertFalse(self.w.history(query="999999")["messages"])
        self.assertEqual(len(self.w.history(query="11002")["messages"]), 2)
        rows = self.page()
        for m in rows:
            self.assertEqual((m["state"], m["kind"]), ("archived", "imported"))
            self.assertNotIn("confirmed_at", m)
        with self.w.store.connection() as db:
            for table in (
                "local_inputs",
                "local_confirmed",
                "conversation_receipts",
                "turns",
                "winefox_motion",
            ):
                self.assertEqual(db.execute("SELECT count(*) FROM " + table).fetchone()[0], 0)
        for i in range(3):
            await self.send(
                str(820 + i), "codex" if i == 1 else "desktop", rows[1]["id"] if i == 0 else None
            )
        self.assertEqual(len(self.page()), 106)
        latest = self.w.history(limit=6)["messages"]
        self.assertEqual(latest[0]["quote"]["id"], rows[1]["id"])
        data = {"10": batch(83), "11": batch(20), "13": batch(4)}
        p = self.plan(data)
        self.assertEqual((p.summary()["new"], p.summary()["duplicates"]), (7, 100))
        self.assertEqual(self.commit(p)["added"], 7)
        self.assertEqual(self.commit(self.plan(data))["added"], 0)
        self.assertEqual(len(self.page()), 113)
        self.assertEqual(self.w.history(limit=6)["messages"], latest)
        self.assertEqual(len(self.transport.frames), 3)
        with self.w.store.connection() as db:
            self.assertEqual(integrity(db)["messages"], 113)
            self.assertEqual(db.execute("SELECT count(*) FROM chatlog.external_batches").fetchone()[0], 2)

    async def test_D3_shared_ancestor_and_edited_child(self):
        data = {"20": [node(1, "111"), node(2, "222"), node(4, "444", parent_id=1)]}
        branches = Export(pack(data)).branches("20")["branches"]
        self.assertEqual({r["id"] for r in branches}, {"2", "4"})
        self.commit(self.plan(data, [{"id": "20", "branch": "2"}]))
        original = self.page()
        p = self.plan(data)
        self.assertFalse(p.ready)
        with self.assertRaises(RuntimeErrorBase):
            self.commit(p)
        self.commit(self.plan(data, decisions={"20": "keep"}))
        self.assertEqual(self.page(), original)
        self.commit(self.plan(data, decisions={"20": "replace"}))
        current = self.page()
        self.assertEqual(current[0]["id"], original[0]["id"])
        self.assertEqual([m["text"] for m in current], ["111", "444"])
        data["20"][-1] = node(4, "555", parent_id=1)
        self.assertFalse(self.plan(data).ready)
        self.commit(self.plan(data, decisions={"20": "replace"}))
        self.assertEqual([m["text"] for m in self.page()], ["111", "555"])
        with self.w.store.connection() as db:
            self.assertIsNone(unified.original(db, self.cid, original[1]["id"]))

    def transcript(self, start=1, tail=4):
        previous = None
        if start > 1:
            previous = Export(pack({"33": batch(start - 1)})).selection([{"id":"33"}])[0]
        lines = [
            ("user" if i % 2 else "persona", str(11000 + i))
            for i in range(start, tail + 1)
        ]
        win = transcribe("33", "33", lines, previous=previous)
        with self.w.store.connection() as db:
            return history.Plan(db, self.cid, "A", (win,))

    async def test_transcribed_tail_and_official_appended_reply_keep_quotes(self):
        self.commit(self.plan({"33": batch(2)}))
        self.assertEqual(self.commit(self.transcript(3))["added"], 2)
        self.assertEqual(self.commit(self.transcript(3))["added"], 0)
        initial = self.page()
        self.assertEqual([r["text"] for r in initial], [str(11000+i) for i in range(1, 5)])
        self.assertTrue(all(r.get("transcribed") and not r["timestamp"] for r in initial[-2:]))
        self.assertNotIn("transcribed", initial[0])
        await self.send("816", quote=initial[-1]["id"])
        self.assertEqual(self.commit(self.plan({"33": batch(4)}))["added"], 0)
        data = batch(6)
        data[2].update(id=7)
        data[3].update(id=8, parent_id=7)
        data[4].update(parent_id=8)
        preview = self.plan({"33": data})
        self.assertTrue(preview.ready)
        self.assertEqual(preview.summary()["duplicates"], 4)
        self.assertEqual(self.commit(preview)["added"], 2)
        self.assertEqual(self.commit(self.plan({"33": data}))["added"], 0)
        complete = self.page(1)
        self.assertEqual(complete[:4], initial)
        self.assertEqual(complete[-2]["quote"]["id"], initial[-1]["id"])
        self.assertEqual(len(complete), 8)
        with self.w.store.connection() as db:
            self.assertEqual(integrity(db)["messages"], 8)
            self.assertEqual([r[0] for r in db.execute(
                "SELECT node_id FROM chatlog.external_nodes ORDER BY depth"
            )], [1, 2, 7, 8, 5, 6])

    async def test_transcription_needs_the_same_speaker_window_and_prefix(self):
        self.commit(self.transcript())
        known = self.page()
        edited = batch(6)
        edited[1] = node(2, "44000")
        self.assertFalse(self.plan({"33": edited}).ready)
        wrong = batch(5)
        wrong[0] = node(2, "11001", id=1, parent_id=None)
        self.assertFalse(self.plan({"33": wrong}).ready)
        part = self.plan({"33": batch(5)}, [{"id": "33", "start": 4}])
        self.assertFalse(part.ready)
        self.assertEqual(self.commit(self.plan({"33": edited}, decisions={"33":"keep"}))["added"], 0)
        self.assertEqual(self.page(), known)
        self.assertEqual(self.commit(self.plan({"34": batch(4)}))["added"], 4)
        self.assertEqual(self.commit(self.plan({"33": batch(5)}))["added"], 1)
        self.assertEqual(self.commit(self.plan({"33": batch(6)}))["added"], 1)
        self.assertEqual(len(self.page()), 10)
        self.assertEqual(len(self.transport.frames), 0)

    async def test_D4_time_inversion_unknown_and_late_insertion(self):
        a = [
            node(1, inserted_at="2025-01-01T12:00:00.452Z"),
            node(2, inserted_at="2025-01-01T12:00:00.443Z"),
            node(3, inserted_at=None),
        ]
        self.commit(self.plan({"30": a}, [{"id": "30", "start": 2}]))
        anchor = self.w.history(limit=1)
        self.commit(self.plan({"30": a, "31": [node(1, "880", inserted_at="2023-05-01T14:05:07-03:00")]}))
        self.assertEqual([v["text"] for v in self.page(1)], ["880", "11001", "11002", "11003"])
        tail = self.w.history(cursor=anchor["older"], limit=5)
        self.assertEqual([v["text"] for v in tail["messages"]], ["880", "11001", "11002"])
        self.assertEqual(self.page()[-1]["timestamp"], "")
        self.assertEqual(len(self.w.history(day="2025-01-01")["messages"]), 2)
        self.assertEqual(len(self.w.history(day="2023-05-02")["messages"]), 1)
        self.assertEqual(self.commit(self.plan({"30": a[:2]}))["added"], 0)
        self.assertEqual(len(self.page()), 4)

    async def test_D5_missing_answer_reboot_and_recall(self):
        data = {"40": [node(1), node(2, status="INCOMPLETE")]}
        p = self.plan(data)
        self.assertEqual(p.summary()["skipped"], 1)
        self.commit(p)
        self.assertEqual(self.commit(self.plan({"40": batch(2)}))["added"], 1)
        await self.w.close()
        w = open_work(self.paths, None, self.transport)
        self.addAsyncCleanup(w.close)
        w.provider.attach(w)
        self.w = w
        self.assertFalse(self.transport.frames)
        self.assertEqual(w.client("desktop").pending()["state"], "none")
        with w.store.connection() as db:
            self.assertFalse(db.execute("SELECT 1 FROM turns").fetchone())
            self.assertFalse(db.execute("SELECT 1 FROM winefox_motion").fetchone())
        await self.send("554")
        f = self.transport.frames[-1]
        self.assertEqual([r["text"] for r in f["recent"]], ["11001", "11002"])
        self.assertEqual([r["text"] for r in f["current"]], ["554"])
        from persona_runtime.dialogue.winefox_decisions import decision_context

        self.assertEqual(decision_context(f, f["current"])["recent"], [])

    async def test_D6_withdrawal_and_atomic_recovery(self):
        windows = {"50": batch(4)}
        p = self.plan(windows)
        original = history._append

        def broken(*a):
            original(*a)
            raise OSError()

        with patch.object(history, "_append", side_effect=broken):
            with self.assertRaises(OSError):
                self.commit(p)
        self.assertFalse(self.page())
        self.commit(p)
        with self.assertRaisesRegex(RuntimeErrorBase, "export_preview_changed"):
            self.commit(p)
        before = self.page()
        self.w.conversation.withdraw(before[0]["id"])
        self.assertEqual(self.commit(self.plan(windows))["added"], 0)
        self.assertEqual(len(self.page()), 3)
        index = ConversationIndex(self.w.conversation, None)
        self.w.conversation.recall = index
        index.tick()
        self.assertTrue(self.w.history(query="11002")["messages"])
        sid = history.sources(self.w)[0]["id"]
        history.revoke(self.w, window=sid)
        self.assertEqual(self.page(), [])
        index.tick()
        self.assertEqual(self.w.history(query="11002")["messages"], [])
        self.assertEqual(self.commit(self.plan(windows))["added"], 0)
        self.assertEqual(self.commit(self.plan(windows, source="B"))["added"], 4)

    async def test_corrupt_and_unselected_data(self):
        for data in (
            b"0",
            b"",
            pack({"90": [node(1, parent_id=1)]}),
            pack({"90": [node(1, parent_id=2)]}),
        ):
            with self.assertRaises(RuntimeErrorBase):
                Export(data).selection([{"id": "90"}])
        self.assertEqual(self.page(), [])
