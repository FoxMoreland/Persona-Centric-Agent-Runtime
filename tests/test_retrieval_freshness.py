"""Check that chronological retrieval uses published dates on both wire paths."""

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from persona_runtime.retrieval.retrieval_freshness import chronology, moment, order, page_dates, probe_query
from persona_runtime.retrieval.web.search_v2_agent import JevReceipt, PublicTask, retrieve
from persona_runtime.retrieval.web.search_v2_receipts import ReceiptLedger
from persona_runtime.retrieval.single_retrieval import direct_public_material
from tests.test_search_v2_tools import MODEL, completion, envelope

NOW=moment('2026-11-29T10:00:00+00:00')
OLD='https://example.org/701'
NEW='https://example.org/702'


class Freshness(unittest.IsolatedAsyncioTestCase):
    def test_dates_and_decay_are_independent_from_cache_acquisition(self):
        old={'date':'2026-03-28','acquired_at':'2026-11-29T10:00:00Z'}
        recent={'date':'2026-11-27','acquired_at':'2026-11-27T10:00:00Z'}
        self.assertEqual(order([old,recent],NOW),[recent,old])
        self.assertEqual(order([old,recent],NOW,'截至2026年3月29日'),[old,recent])
        self.assertAlmostEqual(chronology(recent,NOW+86400*14),chronology(recent,NOW)/2)
        self.assertLess(chronology({'acquired_at':old['acquired_at']},NOW),chronology(recent,NOW))
        self.assertEqual(page_dates('公告2026.03.28 12:00\n# 701\n开放时间：2026-11-29')['date'],
                         '2026-03-28T12:00:00')
        self.assertFalse(page_dates('开放时间：2026-11-29'))
        self.assertFalse(probe_query('701 1.1版本 历史',[],NOW))
        self.assertFalse(probe_query('701 latest',[recent],NOW))

    def test_writer_prioritizes_dated_sources_and_keeps_other_sources(self):
        def item(url, date, content):
            return {'url':url,'kind':'page_content','title':url,'date':date,'content':content,
                    'acquired_at':'2026-11-29T10:00:00Z'}
        raw=[item(OLD,None,'公告2026.03.28 12:00\n# 701'),item(NEW,'2026-11-27','# 702')]
        with patch('persona_runtime.retrieval.private_lookup.evidence',return_value={'sources':raw}), patch(
                   'persona_runtime.retrieval.web.search_v2_knowledge.read_brief',return_value={'text':'701 '*1000}), patch(
                   'persona_runtime.retrieval.single_retrieval.saved',return_value={'filing_version':1,'queries':[{'text':'701 latest'}]}):
            packet=direct_public_material(None,None,{'id':'711','persona_id':'712','session_id':'713','created_at':'2026-11-29T10:00:00Z'})
        self.assertEqual([r['url'] for r in packet['sources']],[NEW,OLD])
        self.assertLess(packet['sources'][1]['time_priority'],packet['sources'][0]['time_priority'])
        self.assertEqual(packet['sources'][1]['acquired_at'],raw[0]['acquired_at'])
        self.assertEqual(packet['sources'][1]['date'],'2026-03-28T12:00:00')
        self.assertLess(len(packet['notes']),3000)

    async def test_real_transport_seam_supplements_a_stale_pool_once(self):
        base=self.enterContext(tempfile.TemporaryDirectory())
        home=Path(base)
        ledger=ReceiptLedger(home,home/'run')
        task=PublicTask('701 latest',queries=('701 latest',),as_of=NOW)
        decision=JevReceipt('web','ab'*32,task.digest())
        seen=[]
        async def send(stage,packet,*a,**kw):
            seen.append((stage,packet))
            if stage=='search':
                if 'after:' in packet['query']:
                    return envelope({'results':[{'url':NEW,'date':'2026-11-27','summary':'702'}]})
                return envelope({'results':[{'url':OLD,'date':'2026-03-28','summary':'701'}]})
            return envelope(completion())
        with patch('persona_runtime.retrieval.web.search_v2.official_json_post',side_effect=send):
            result=await retrieve(decision=decision,public_task=task,model=MODEL,ledger=ledger,
                                  authorize=lambda *_:True)
            self.assertEqual(result.state,'complete')
            self.assertEqual([kind for kind,_ in seen],['search','search','flash'])
            initial=json.loads(seen[2][1]['messages'][0]['content'])
            self.assertEqual([m['result']['results'][0]['url'] for m in initial['materials']],[NEW,OLD])
            again=await retrieve(decision=decision,public_task=task,model=MODEL,ledger=ledger,
                                  authorize=lambda *_:True)
        self.assertEqual(result,again)
        self.assertEqual(len(seen),3)
