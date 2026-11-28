"""Search V2 goes through the normal desktop notice, grant and knowledge lifecycle."""

import json
import unittest
from unittest.mock import patch

from persona_runtime import knowledge_study, persona_world, private_lookup, semantic_knowledge, session_privacy
from persona_runtime.chat import ModelError
from persona_runtime.knowledge_service import KnowledgeService
from persona_runtime.models import RuntimeErrorBase
from persona_runtime.search_v2_knowledge import CandidateRun, handoff, read_brief
from persona_runtime.search_v2_receipts import ReceiptLedger
from tests import test_single_retrieval as fixture
from tests.test_search_v2_agent import decision
from tests.test_search_v2_tools import call, completion, envelope


URL = 'https://forum.example.org/701'
SUMMARY = '701 711'
BODY = '# 701\n\n701 712'


class KnowledgeFlow(unittest.IsolatedAsyncioTestCase):
    def reopen(self):
        if not getattr(self.providers,'retrieval_spec',None):
            self.providers.retrieval_spec={'phases':{'translate':{'system':''}}}
        fixture.SingleRetrieval.reopen(self)
    submit = fixture.SingleRetrieval.submit
    consent = fixture.SingleRetrieval.consent
    grant = fixture.SingleRetrieval.grant
    paint = fixture.SingleRetrieval.paint
    show = fixture.SingleRetrieval.show
    continue_turn = fixture.SingleRetrieval.continue_turn

    def setUp(self):
        fixture.SingleRetrieval.setUp(self)
        self.queries = ['701']
        self.providers.external_search_candidate = self.choose_candidate
        self.sent = []
        self.behavior = 'complete'
        self.ledgers = {}

    def choose_candidate(self, tid, task):
        self.assertEqual(task.text, '701')
        if tid not in self.ledgers:
            self.ledgers[tid] = ReceiptLedger(self.store.paths.home, self.store.paths.home/'private/search-v2'/tid)
        return CandidateRun(decision('web', task), self.ledgers[tid])

    async def wire(self, stage, packet, *_args, **_kwargs):
        self.sent.append(stage)
        if stage == 'flash':
            seen = [m['tool_call_id'] for m in packet['messages'] if m['role']=='tool']
            if not seen:
                return envelope(completion(call(0,'web_search',{'query':'701'})))
            if self.behavior in ('empty','failed'):
                return envelope(completion())
            if self.behavior=='partial':
                value = completion()
                value['choices'][0]['finish_reason'] = 'length'
                value['usage'] = {'completion_tokens':81920}
                return envelope(value)
            if seen==['call_0']:
                return envelope(completion(call(1,'web_fetch',{'url':URL})))
            return envelope(completion())
        if stage == 'search':
            if self.behavior=='empty':
                return envelope({'results':[]})
            if self.behavior=='failed':
                return envelope({'error':{'code':'404'}},404)
            if self.behavior=='revoked':
                self.grant(False)
            return envelope({'results':[{'url':URL,'title':'701','summary':SUMMARY,'site_name':'713','date':'2025-01-02'}]})
        if self.behavior=='unknown':
            raise ModelError('web_transport_unconfirmed', diagnostics={'request_headers_sent':True})
        return envelope({'title':'701','content':SUMMARY if self.behavior=='same_bytes' else BODY})

    async def before_search(self):
        tid=await self.submit('701')
        self.assertEqual(self.sent,[])
        self.show(tid,'search_notice')
        self.reopen()
        return tid

    async def completed(self):
        tid=await self.before_search()
        await self.continue_turn(tid)
        self.show(tid,'main')
        return tid

    def local(self, db, tid, sid=None):
        sid=sid or self.sid
        turn=dict(db.execute('SELECT * FROM turns WHERE id=?',(tid,)).fetchone())
        cfg=self.config.load()
        grant=session_privacy.current(db,self.config,cfg,self.pid,sid,session_privacy.recipients(self.config,cfg))
        return semantic_knowledge.materials(db,turn,{'instance':cfg['instance_id'],'consent':grant},'701')

    async def test_formal_backend_is_frozen_and_meters_each_physical_request(self):
        from persona_runtime.archive import fingerprint
        from persona_runtime.search_v2_protocol import RETRIEVAL_SYSTEM_PROMPT

        self.providers.external_search_candidate = None
        self.providers.search_v2_enabled = True
        original_wire = self.wire

        async def check_wire(stage, packet, *args, **kwargs):
            if stage == 'flash':
                self.assertEqual(packet['messages'][0],
                                 {'role':'system','content':RETRIEVAL_SYSTEM_PROMPT})
            return await original_wire(stage, packet, *args, **kwargs)

        with patch('persona_runtime.search_v2.official_json_post', side_effect=check_wire):
            tid = await self.before_search()
            self.providers.search_v2_enabled = False
            await self.continue_turn(tid)
            self.show(tid, 'main')

        self.assertEqual(self.sent, ['flash','search','flash','fetch','flash'])
        self.assertFalse(self.tools)
        with self.store.connection() as db:
            row = db.execute("""SELECT attempt_id,request_hash,result_json FROM private_reply_nodes
                WHERE turn_id=? AND draft=0 AND node='J4'""", (tid,)).fetchone()
            binding = json.loads(db.execute('SELECT value FROM knowledge_control WHERE key=?',
                                            ('private.search_v2.bound.'+tid,)).fetchone()[0])
            self.assertEqual(binding['jev'], fingerprint(dict(row)))
            self.assertEqual(binding['system_prompt'], fingerprint(RETRIEVAL_SYSTEM_PROMPT))
            self.assertEqual(handoff(db,tid)['state'], 'complete')
            self.assertEqual(db.execute("""SELECT count(*) FROM model_call_meter
                WHERE category='private_lookup'""").fetchone()[0], 5)

        self.queries = ['801']
        self.answers['801'] = '801 811'
        with patch('persona_runtime.search_v2.official_json_post', side_effect=self.wire):
            rolled_back = await self.submit('801')
            self.show(rolled_back, 'search_notice')
            await self.continue_turn(rolled_back)
            self.show(rolled_back, 'main')
        self.assertEqual(self.tools, [('native','801'),('search','801')])
        self.assertEqual(len(self.sent), 5)
        with self.store.connection() as db:
            self.assertIsNone(handoff(db, rolled_back))

    async def test_direct_material_reaches_writer_without_review_models(self):
        self.providers.no_message_review = True

        from persona_runtime import reply_provenance, retrieval_egress, single_retrieval
        self.assertFalse(hasattr(reply_provenance,'check'))
        self.assertFalse(hasattr(retrieval_egress,'review'))
        self.assertFalse(hasattr(single_retrieval,'assess'))
        with patch('persona_runtime.search_v2.official_json_post',side_effect=self.wire):
            tid=await self.completed()

        with self.store.connection() as db:
            nodes={r[0] for r in db.execute('SELECT node FROM private_reply_nodes WHERE turn_id=?',(tid,))}
            self.assertFalse(nodes & {'retrieval.local','retrieval.readback','retrieval.egress','lookup.attribution','J6.coverage','notice.J6.coverage'})
        _,packet=self.providers.bodies[-1]
        self.assertEqual(packet['research']['lookup_material']['notes'],'701')
        self.assertTrue(any(source['url']==URL for source in packet['research']['lookup_material']['sources']))

    async def test_scoped_storage_readback_cross_session_and_restart_without_cloud(self):
        with patch('persona_runtime.search_v2.official_json_post',side_effect=self.wire):
            first=await self.completed()
            with self.store.connection() as db:
                record=handoff(db,first)
                self.assertEqual(record['state'],'complete')
                self.assertEqual(record['owner']['session'],self.sid)
                self.assertEqual(record['owner']['persona'],self.pid)
                self.assertEqual(record['owner']['turn'],first)
                self.assertEqual(record['accounting']['tools']['estimated_usd_known'],'0.00150')
                self.assertEqual(record['accounting']['model']['known_tokens'],51)
                raw=db.execute('SELECT notes,sources_json FROM private_lookup_records WHERE turn_id=?',(first,)).fetchone()
                self.assertEqual(raw['notes'],'')
                source=json.loads(raw['sources_json'])
                self.assertEqual([r['kind'] for r in source],['search_summary','page_content'])
                self.assertEqual(source[0]['site_name'],'713')
                self.assertEqual({r['body'] for r in db.execute('SELECT body FROM local_knowledge_documents')},{SUMMARY,BODY})
                self.assertEqual(read_brief(db,self.config,self.pid,self.sid,first),{'kind':'model_synthesis','text':'701'})
                self.assertEqual(len(persona_world.inspect_turn(db,record['owner']['instance'],self.pid,first)),1)
            original=list(self.sent)
            self.reopen()
            next_turn=await self.submit('701')
            self.show(next_turn,'main')
            self.sid=self.chat.session(fresh=True)['session_id']
            self.consent(True)
            other_session=await self.submit('701')
            self.show(other_session,'main')
        self.assertEqual(self.sent,original)
        self.assertEqual(len(original),5)
        self.assertFalse(self.tools)
        for _, packet in self.providers.bodies[-2:]:
            self.assertTrue(packet['research']['facts'])
            self.assertEqual(packet['research']['retrieval']['tool'],'not_dispatched')

    async def test_partial_material_is_not_a_complete_brief(self):
        self.behavior='partial'
        with patch('persona_runtime.search_v2.official_json_post',side_effect=self.wire):
            first=await self.completed()
        with self.store.connection() as db:
            receipt=handoff(db,first)
            self.assertEqual((receipt['state'],receipt['stop_reason']),('partial','search_v2_model_length'))
            self.assertIsNone(read_brief(db,self.config,self.pid,self.sid,first))
            self.assertEqual(len(self.local(db,first)),1)

    async def test_empty_and_known_failure_have_distinct_receipts_and_no_documents(self):
        for behavior,state in (('empty','empty'),('failed','failed')):
            self.sent.clear()
            self.behavior=behavior
            with patch('persona_runtime.search_v2.official_json_post',side_effect=self.wire):
                tid=await self.completed()
            with self.store.connection() as db:
                receipt=handoff(db,tid)
                self.assertEqual(receipt['state'],'unavailable')
                search=next(r for r in receipt['calls'] if r['kind']=='search')
                self.assertEqual(search['state'],state)
                self.assertEqual(receipt['accounting']['tools']['estimated_usd_known'],'0')
                self.assertFalse(db.execute('SELECT 1 FROM local_knowledge_documents').fetchone())

    async def test_unknown_preserves_raw_receipts_but_does_not_commit_or_repeat(self):
        self.behavior='unknown'
        with patch('persona_runtime.search_v2.official_json_post',side_effect=self.wire):
            tid=await self.before_search()
            await self.continue_turn(tid)
            n=len(self.sent)
            with self.store.connection() as db:
                record=handoff(db,tid)
                self.assertEqual(record['state'],'blocked_unknown',self.chat.get(tid))
                self.assertEqual(record['accounting']['tools']['unknown_charges'],1)
                self.assertFalse(db.execute('SELECT 1 FROM private_lookup_records WHERE turn_id=?',(tid,)).fetchone())
                self.assertFalse(db.execute('SELECT 1 FROM local_knowledge_documents').fetchone())
            self.assertTrue(any(r['kind']=='search' and r['state']=='complete' for r in self.ledgers[tid].summary()))
            self.reopen()
            try:
                await self.continue_turn(tid)
            except RuntimeErrorBase:
                pass
            self.assertEqual(len(self.sent),n)

    async def test_crash_before_business_commit_reuses_independent_tool_receipts(self):
        with patch('persona_runtime.search_v2.official_json_post',side_effect=self.wire):
            tid=await self.before_search()
            with patch.object(knowledge_study,'_store_semantic',side_effect=RuntimeErrorBase('local_knowledge_storage_wait')):
                await self.continue_turn(tid)
            with self.store.connection() as db:
                self.assertIsNone(handoff(db,tid))
                self.assertFalse(db.execute('SELECT 1 FROM private_lookup_records WHERE turn_id=?',(tid,)).fetchone())
            old=self.ledgers[tid].summary()
            self.assertEqual(len(old),5)
            self.reopen()
            self.providers.external_search_candidate=None
            await self.continue_turn(tid)
            self.assertFalse(self.tools)
            self.assertEqual(len(self.sent),5)
            self.providers.external_search_candidate=self.choose_candidate
            # A bound turn cannot mistake an empty or missing receipt file for a fresh run.
            path=self.ledgers[tid].path
            parked=path.with_suffix('.saved.sqlite3')
            path.rename(parked)
            try:
                self.reopen()
                await self.continue_turn(tid)
                self.assertEqual(len(self.sent),5)
                with self.store.connection() as db:
                    self.assertIsNone(handoff(db,tid))
            finally:
                parked.rename(path)
            self.reopen()
            await self.continue_turn(tid)
            self.show(tid,'main')
        self.assertEqual(self.ledgers[tid].summary(),old)
        self.assertEqual(len(self.sent),5)
        with self.store.connection() as db:
            self.assertEqual(handoff(db,tid)['state'],'complete')

    async def test_correction_and_withdrawal_replace_recall_not_history(self):
        with patch('persona_runtime.search_v2.official_json_post',side_effect=self.wire):
            tid=await self.completed()
        with self.store.connection() as db:
            row=db.execute('SELECT sources_json FROM private_lookup_records WHERE turn_id=?',(tid,)).fetchone()
            sources=json.loads(row[0])
            history=db.execute('SELECT reply_event_id FROM turns WHERE id=?',(tid,)).fetchone()[0]
            raw_history=tuple(db.execute('SELECT * FROM events WHERE id=?',(history,)).fetchone())
        service=KnowledgeService(self.store)
        private_lookup.edit_source(service,self.pid,sources[1]['id'],'corrected',0,'801','701 714')
        with self.store.connection() as db:
            names={(r['source_kind'],r['text']) for r in self.local(db,tid)}
            self.assertEqual(names,{('user_correction','701 714')})
            self.assertIsNone(read_brief(db,self.config,self.pid,self.sid,tid))
        private_lookup.edit_source(service,self.pid,sources[1]['id'],'withdrawn',1,'802',None)
        self.reopen()
        with self.store.connection() as db:
            self.assertEqual(self.local(db,tid),[])
            self.assertEqual(tuple(db.execute('SELECT * FROM events WHERE id=?',(history,)).fetchone()),raw_history)
            self.assertEqual(db.execute('SELECT sources_json FROM private_lookup_records WHERE turn_id=?',(tid,)).fetchone()[0],row[0])

    async def test_consent_revocation_after_dispatch_blocks_storage(self):
        self.behavior='revoked'
        with patch('persona_runtime.search_v2.official_json_post',side_effect=self.wire):
            tid=await self.before_search()
            await self.continue_turn(tid)
        with self.store.connection() as db:
            self.assertFalse(db.execute('SELECT 1 FROM local_knowledge_documents').fetchone())
            self.assertIsNone(handoff(db,tid))
        self.assertEqual(self.sent,['flash','search'])

    async def test_existing_correction_does_not_certify_new_synthesis_of_old_bytes(self):
        KnowledgeService(self.store)._update('private.lookup.sources.'+self.pid+'.'+self.sid,
            {'801':{'state':'corrected','url':URL,'policy_revision':1,'replacement':'701 715'}},
            0,'802')
        with patch('persona_runtime.search_v2.official_json_post',side_effect=self.wire):
            tid=await self.completed()
        with self.store.connection() as db:
            self.assertIsNone(read_brief(db,self.config,self.pid,self.sid,tid))
            self.assertTrue(self.local(db,tid))
            self.assertEqual({r['text'] for r in self.local(db,tid)}, {'701 715'})

    async def test_identical_page_and_summary_do_not_collide_in_source_verification(self):
        self.behavior='same_bytes'
        with patch('persona_runtime.search_v2.official_json_post',side_effect=self.wire):
            tid=await self.completed()
        with self.store.connection() as db:
            data=self.local(db,tid)
            self.assertEqual({(row['source_kind'],row['text']) for row in data},
                             {('page_content',SUMMARY),('search_summary',SUMMARY)})
