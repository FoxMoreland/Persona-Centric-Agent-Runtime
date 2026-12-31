"""Authority, recovery and original-message boundaries of the dedicated chat database."""
import json
import sqlite3
import unittest
from contextlib import closing
from unittest.mock import patch

from persona_runtime.persistence import chat_record_backup, chat_record_store
from persona_runtime.dialogue import message_time
from persona_runtime.persistence.archive import scope
from persona_runtime.foundation.models import RuntimeErrorBase
from persona_runtime.persistence.transcript import TranscriptService
from tests import test_desktop_quote_branch as desktop_quote
from tests import test_history_continuation as history
from tests import test_import_history_memory as imported


class OriginalClockTest(unittest.IsolatedAsyncioTestCase):
    setUp=desktop_quote.DesktopQuoteBranch.setUp
    asyncTearDown=desktop_quote.DesktopQuoteBranch.asyncTearDown
    reopen=desktop_quote.DesktopQuoteBranch.reopen
    accept=desktop_quote.DesktopQuoteBranch.accept
    anchor=staticmethod(desktop_quote.DesktopQuoteBranch.anchor)

    def seed(self,count):
        with patch('tests.test_workbench_continuity.timestamp',side_effect=[
                '2026-01-01T01:25:00+00:00','2026-01-01T02:00:00+00:00',
                '2026-01-01T04:00:00+00:00','2026-01-01T02:00:00+00:00']):
            desktop_quote.DesktopQuoteBranch.seed(self,count)

    def test_recency_uses_real_ingress_clock(self):
        desktop_quote.DesktopQuoteBranch.test_quote_promotes_only_eligible_automatically_organized_events_near_anchor(self)


class ImportedSourceTests(unittest.IsolatedAsyncioTestCase):
    setUp=history.DesktopHistory.setUp
    new_role=history.DesktopHistory.new_role
    restore=history.DesktopHistory.restore

    def test_imported_user_and_unsigned_role_sources_keep_their_originals(self):
        pid=self.new_role()
        sid=self.restore(pid,b'## X [2017-03-04 19:11]\n701\n## Y [2017-03-04 19:12]\n801')
        archive=TranscriptService(self.store)
        rows=archive.read(pid,sid)['messages']
        self.assertEqual([(r['role'],r['text']) for r in rows],[('user','701')])
        with self.store.connection() as db:
            user=rows[0]
            actor=db.execute('SELECT native_id FROM chatlog.participants WHERE sender=?',(user['message_origin']['sender'],)).fetchone()[0]
            self.assertEqual(json.loads(actor.removeprefix('import:'))[1],'X')
            stamp,=message_time.event_times(db,[user['event_id']])[user['event_id']]
            self.assertEqual((stamp['precision'],stamp['source']),('minute','imported'))
            held=db.execute("""SELECT u.event_id,u.body,i.reason FROM chatlog.unresolved_originals u
                JOIN chatlog.intake_issues i USING(event_id) WHERE u.session_id=?""",(sid,)).fetchone()
            self.assertEqual(tuple(held)[1:],('801','unverified_imported_output'))
        self.assertEqual(archive.read(pid,sid,message_id='event:'+held[0])['messages'],[])
        archive.clear(pid,sid,0)
        with self.store.connection() as db:
            self.assertFalse(db.execute('SELECT 1 FROM chatlog.unresolved_originals WHERE session_id=?',(sid,)).fetchone())


class OfflineArchiveCopyTests(unittest.IsolatedAsyncioTestCase):
    setUp=imported.HistoryMemoryTests.setUp
    asyncTearDown=imported.HistoryMemoryTests.asyncTearDown
    restore=imported.HistoryMemoryTests.restore

    def test_withdrawing_import_removes_its_derived_memory_from_model_history(self):
        from persona_runtime.imports.import_history_service import HistoryService
        sid=self.restore()
        archive=TranscriptService(self.store)
        inputs=archive.read(self.pid,sid)['messages']
        self.assertEqual(len(inputs),2)
        self.assertTrue(inputs[0]['turn_id'])
        self.assertEqual(inputs[0]['turn_id'],inputs[1]['turn_id'])
        first=inputs[0]
        memory=self.service.add_memory('shared_experience',first['text'],first['event_id'])
        self.assertEqual(self.service.show_memory(memory['id'])['source']['text'],first['text'])
        HistoryService(self.store,None,None).update(self.pid,sid,1,'withdraw',confirmed=True)
        self.assertEqual(archive.read(self.pid,sid)['messages'],[])
        self.assertEqual(self.service.search_memories(first['text']),[])
        with self.store.connection() as db:
            self.assertEqual(db.execute('SELECT body FROM chatlog.messages WHERE event_id=?',(first['event_id'],)).fetchone()[0],first['text'])

    def test_migration_requires_pair_and_pauses_imported_grants(self):
        from persona_runtime.imports import import_history
        from persona_runtime.persistence.migration import _sanitize_database
        sid=self.restore()
        missing=self.paths.home/'single.sqlite3'
        with self.store.connection() as db,closing(sqlite3.connect(missing)) as copy:db.backup(copy)
        with self.assertRaisesRegex(RuntimeErrorBase,'chat_record_database_missing'):_sanitize_database(missing)
        dest=self.paths.home/'joined.sqlite3'
        chat_record_backup.snapshot(self.store.path,dest)
        changes,_,_=_sanitize_database(dest)
        self.assertEqual(changes['imported_history_grants_paused'],1)
        with closing(sqlite3.connect(dest.as_uri()+'?mode=ro',uri=True)) as copy:
            copy.row_factory=sqlite3.Row
            chat_record_store.attach(copy);chat_record_store.check(copy)
            self.assertFalse(import_history.history_allowed(copy,sid,'memory',providers=self.org.model()))
            self.assertEqual(chat_record_store.integrity(copy)['messages'],2)
        with self.store.connection() as db:
            self.assertTrue(import_history.history_allowed(db,sid,'memory',providers=self.org.model()))
