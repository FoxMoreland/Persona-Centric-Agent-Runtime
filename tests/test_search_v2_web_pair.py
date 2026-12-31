"""An isolated common v8 presentation contract, without real model calls."""

import sqlite3
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from experiments.search_v2_web_pair import install_notice, external_material
from persona_runtime.persistence.archive import fingerprint
from persona_runtime.retrieval.knowledge_handoff import VERSION, v8_material_contract
from persona_runtime.retrieval.web.knowledge_translation import context
from persona_runtime.foundation.models import RuntimeErrorBase
from persona_runtime.retrieval.web.search_v2_protocol import VERSION as EXTERNAL


class PairedV8(unittest.TestCase):
    def test_material_rendering_equal_only_for_an_explicit_external_projection(self):
        source={'id':'701','url':'https://example.org/701','title':'701','content':'702','kind':'page_content'}
        result={'sources':[source], 'organized':{'notes':'703','source_ids':['701']},
                'retrieval':{'executor':'deepseek-native-web-v1','search_outcome':'completed','material_acquired':True}}
        old=context(result,8000,completed_handoff=True)
        window=result['retrieval']|{'executor':EXTERNAL,'presentation_contract':VERSION}
        self.assertEqual(context(result|{'retrieval':window},8000,completed_handoff=True),old)
        self.assertFalse(v8_material_contract({'executor':EXTERNAL}))
        self.assertFalse(v8_material_contract({'executor':'701','presentation_contract':VERSION}))


    def test_unknown_synthesis_hands_off_only_settled_tool_receipts_when_explicit(self):
        ref=SimpleNamespace(kind='search',operation='tool:0:call_00',raw_sha256='a'*64)
        brief=SimpleNamespace(state='blocked_unknown',materials=(ref,),text=None)
        ledger=SimpleNamespace(summary=lambda:[{'operation':ref.operation,'state':'complete','kind':'search'}])
        turn={'id':'turn'}
        expected=([{'id':'source'}],{'source':[{'operation':ref.operation}]},[])
        with self.assertRaisesRegex(RuntimeErrorBase,'external_unsettled'):
            external_material(ledger,brief,turn)
        with patch('experiments.search_v2_web_pair._rows',return_value={}), patch(
                'experiments.search_v2_web_pair._sources',return_value=expected) as extract:
            got=external_material(ledger,brief,turn,allow_settled_partial=True)
        self.assertEqual(got,(expected[0],'',expected[1],expected[2]))
        self.assertEqual(extract.call_args.args[2],(ref,))

    def test_notice_does_not_publish_unrendered_or_duplicate_receipt(self):
        with sqlite3.connect(':memory:') as db:
            db.execute('CREATE TABLE knowledge_control (key TEXT PRIMARY KEY,value TEXT)')
            db.execute('CREATE TABLE events (id TEXT,session_id TEXT,persona_id TEXT,user_id TEXT,role TEXT,text TEXT,created_at TEXT)')
            turn={'id':'701','session_id':'702','persona_id':'703','channel':'desktop','status':'queued','cancelled_at':None}
            with self.assertRaisesRegex(RuntimeErrorBase,'receipt_required'):
                install_notice(db,turn,'704',receipt_sha256=fingerprint('704'),display_sha256=fingerprint('705'))
            self.assertIsNone(db.execute('SELECT 1 FROM events').fetchone())
            seal=fingerprint('704')
            install_notice(db,turn,'704',receipt_sha256=seal,display_sha256=seal)
            with self.assertRaisesRegex(RuntimeErrorBase,'already_bound'):
                install_notice(db,turn,'704',receipt_sha256=seal,display_sha256=seal)
            self.assertEqual(db.execute('SELECT count(*) FROM events').fetchone()[0],1)
