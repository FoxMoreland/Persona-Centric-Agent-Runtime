import json
from contextlib import closing
import sqlite3
import time
import unittest
from unittest.mock import patch

from persona_runtime import answer_knowledge, search_v2_knowledge, temporary_search
from tests import test_search_v2_knowledge as flow
from tests.test_search_v2_tools import completion, envelope


class AnswerKnowledgeFlow(unittest.IsolatedAsyncioTestCase):
    setUp=flow.KnowledgeFlow.setUp
    reopen=flow.KnowledgeFlow.reopen
    submit=flow.KnowledgeFlow.submit
    consent=flow.KnowledgeFlow.consent
    grant=flow.KnowledgeFlow.grant
    paint=flow.KnowledgeFlow.paint
    show=flow.KnowledgeFlow.show
    continue_turn=flow.KnowledgeFlow.continue_turn
    choose_candidate=flow.KnowledgeFlow.choose_candidate
    wire=flow.KnowledgeFlow.wire

    async def test_thousand_sources_carry_through_without_per_source_jobs(self):
        async def wire(stage,packet,*a,**kw):
            self.sent.append(stage)
            if stage=='search':
                offset=len(self.sent)*100
                return envelope({'results':[{'url':'https://example.org/'+str(offset+i),'summary':'707711'} for i in range(50)]})
            count=sum('tool'==m['role'] for m in packet['messages'])
            if count<20:
                from tests.test_search_v2_tools import call
                return envelope(completion(*[call(i,'web_search',{'query':str(891+count+i),'count':50}) for i in range(3 if not count else 2)]))
            return envelope(completion())
        with patch('persona_runtime.search_v2.official_json_post',side_effect=wire):
            tid=await self.submit('701')
            self.assertFalse(self.requests)
            self.show(tid,'search_notice')
            await self.continue_turn(tid)
            with self.store.connection() as db:
                self.assertEqual(db.execute('SELECT count(*) FROM answer_knowledge_jobs').fetchone()[0],0)
                self.assertEqual(db.execute('SELECT count(*) FROM local_knowledge_documents').fetchone()[0],0)
            self.show(tid,'main')
        with self.store.connection() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM answer_knowledge_jobs').fetchone()[0],1)
            self.assertEqual(db.execute('SELECT count(*) FROM web_filing_passages').fetchone()[0],0)
            report=search_v2_knowledge.handoff(db,tid)
            self.assertEqual(report['retention'],'temporary-search-v1')
            self.assertNotIn('707711',''.join(r[0] for r in db.execute('SELECT contract_json FROM private_reply_decisions')))
        with closing(sqlite3.connect(self.store.path)) as db:
            self.assertNotIn('707711',''.join(db.iterdump()))
        with temporary_search.connect(self.store.paths.home) as db:
            total=db.execute("""SELECT sum(json_array_length(CAST(raw AS TEXT),'$.results')) FROM payloads
                WHERE json_type(CAST(raw AS TEXT),'$.results')='array'""").fetchone()[0]
        self.assertEqual(total,1000)
        self.assertGreaterEqual(len(temporary_search.sources(self.store.paths.home,tid)),500)
        ledger=self.ledgers[tid]
        with closing(sqlite3.connect(ledger.path)) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM receipts WHERE raw IS NOT NULL').fetchone()[0],0)
        self.assertEqual(temporary_search.sources(self.store.paths.home,tid,now=time.time()+86401),[])
        while temporary_search.sweep(self.store.paths.home,now=time.time()+86401):
            pass
        self.assertEqual(temporary_search.sources(self.store.paths.home,tid),[])
        self.assertTrue(ledger.summary())


    async def test_presentation_extraction_and_recall_after_50_turns(self):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock
        async def extract(model,messages):
            packet=json.loads(messages[1]['content'])
            body=packet['body']
            value=body.strip()[:3]
            self.assertTrue(packet['sources'])
            return json.dumps({'entries':[{'action':'new','prior':None,'facet':'701','conditions':'',
                      'value':value,'quote':body}]}),{}
        client=AsyncMock()
        client.complete.side_effect=extract
        engine=SimpleNamespace(store=self.store,config=self.config,client=client)
        self.providers.can_recall_answer=lambda:True
        async def recall(attempt,packet):
            self.assertTrue(packet['answers'])
            return '790。',{}
        self.providers.bind_phase_reply=lambda phase:recall if phase=='search_recall' else self.providers.reply
        with patch('persona_runtime.search_v2.official_json_post',side_effect=self.wire):
            tid=await self.submit('701')
            self.show(tid,'search_notice')
            await self.continue_turn(tid)
            shown=self.show(tid,'main')
            with self.store.connection() as db:
                raw=db.execute("SELECT body FROM private_reply_attempts WHERE turn_id=? AND phase='main'",(tid,)).fetchone()[0]
                self.assertTrue(raw.endswith('。'))
                self.assertEqual(shown,raw[:-1])
                saved=db.execute("SELECT e.text FROM turns t JOIN events e ON e.id=t.reply_event_id WHERE t.id=?",(tid,)).fetchone()[0]
                self.assertEqual(saved,self.providers.body)
            with patch.object(answer_knowledge,'asset',return_value=('JSON',{'name':'deepseek-flash',
               'base_url':'https://api.deepseek.com','max_tokens':8192,'max_input_chars':24000})):
                await answer_knowledge.tick(engine)
                await answer_knowledge.tick(engine)
                await answer_knowledge.tick(engine)
            client.complete.assert_awaited_once()
            with self.store.connection() as db:
                owner=search_v2_knowledge.handoff(db,tid)['owner']
                self.assertEqual([r['text'] for r in answer_knowledge.rows(db,self.config,owner)],[self.providers.body])
            self.sent.clear()
            followup=await self.submit('701')
            self.show(followup,'search_notice')
            await self.continue_turn(followup)
            self.assertIn('search',self.sent)
            self.show(followup,'main')
            from tests.test_workbench_continuity import ContinuityTests
            ContinuityTests.seed(self,48)

            at_limit=await self.submit('701')
            self.show(at_limit,'search_notice')
            self.sent.clear()
            await self.continue_turn(at_limit)
            self.assertIn('search',self.sent)
            self.show(at_limit,'main')

            next_turn=await self.submit('701')
            self.show(next_turn,'search_notice')
            self.sent.clear()
            await self.continue_turn(next_turn)
            self.assertEqual(self.sent,[])
            self.assertEqual(self.show(next_turn,'search_recall'),'790')
            await self.continue_turn(next_turn)
            self.assertIn('search',self.sent)
            self.show(next_turn,'main')
            with self.store.connection() as db:
                self.assertEqual(db.execute('SELECT count(*) FROM answer_knowledge_jobs').fetchone()[0],4)

    async def test_clock_boundary_and_metadata_receipt_survives(self):
        from hashlib import sha256
        from persona_runtime.search_v2_receipts import ReceiptLedger
        home=self.store.paths.home
        ledger=ReceiptLedger(home,home/'private/clock-fixture').use_temporary()
        ledger.bind('701')
        self.assertTrue(ledger.reserve('tool:0','search','702',total_tool_limit=2))
        at='2026-11-29T00:00:00+00:00'
        with patch('persona_runtime.search_v2_receipts.timestamp',return_value=at):
            ledger.finish('tool:0','702','complete',raw=b'{"results":[]}',result={'results':[]})
        boundary=temporary_search.epoch(at)+86400
        digest=sha256(b'{"results":[]}').hexdigest()
        with patch('time.time',return_value=boundary-1):
            self.assertEqual(ledger.material('tool:0',digest),{'results':[]})
        with patch('time.time',return_value=boundary):
            with self.assertRaisesRegex(Exception,'payload_expired'):
                ledger.material('tool:0',digest)
            self.assertGreater(temporary_search.sweep(home),0)
        self.assertFalse(ledger.reserve('tool:0','search','702',total_tool_limit=2))
        self.assertEqual(ledger.summary()[0]['raw_sha256'],digest)


    async def test_cross_session_page_reuse_requires_both_current_grants(self):
        from persona_runtime import session_privacy
        with patch('persona_runtime.search_v2.official_json_post',side_effect=self.wire):
            old=await self.submit('701')
            self.show(old,'search_notice')
            await self.continue_turn(old)
            self.show(old,'main')
        origin_session=self.sid
        with self.store.connection() as db:
            owner=search_v2_knowledge.handoff(db,old)['owner']
        self.sid=self.chat.session(fresh=True)['session_id']
        self.consent(True)
        cfg=self.config.load()
        def target(db):
            consent=session_privacy.current(db,self.config,cfg,self.pid,self.sid,session_privacy.recipients(self.config,cfg))
            scope=session_privacy.public_scope(db,self.config,cfg['instance_id'],self.pid,self.sid,consent)
            return owner|{'turn':'796','session':self.sid,'public_scope':scope,
                          'consent_revision':consent['revision'],'recipient_hash':consent['recipient_hash']}
        def view(db,request,query='701'):
            return answer_knowledge.recent_sources(db,self.config,request,query,self.store.paths.home)
        with self.store.connection() as db:
            self.assertFalse(view(db,target(db)))
        self.grant()
        with self.store.connection() as db:
            request=target(db)
            self.assertTrue(view(db,request))
            self.assertFalse(view(db,request,'799'))
            self.assertFalse(view(db,request|{'audience':'owner'}))
        self.sid=origin_session
        self.grant(False)
        with self.store.connection() as db:
            self.assertFalse(view(db,request))


    async def test_current_revision_and_historical_answer_are_both_readable(self):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock
        origin=[]
        client=AsyncMock()
        async def extract(model,messages):
            packet=json.loads(messages[1]['content'])
            prior=packet['previous']
            return json.dumps({'entries':[{'quote':packet['body'],'facet':'994','conditions':'',
                'value':packet['body'],'action':'new' if not prior else 'revise',
                'prior':prior[0]['id'] if prior else None}]}),{}
        client.complete.side_effect=extract
        engine=SimpleNamespace(store=self.store,config=self.config,client=client)
        signed=('JSON',{'name':'deepseek-flash','base_url':'https://api.deepseek.com',
               'max_tokens':8192,'max_input_chars':24000})
        with patch.object(answer_knowledge,'asset',return_value=signed), patch(
             'persona_runtime.search_v2.official_json_post',side_effect=self.wire):
            for number in ('801','802'):
                self.providers.body=number+'。'
                turn=await self.submit('701')
                self.show(turn,'search_notice')
                await self.continue_turn(turn)
                self.show(turn,'main')
                await answer_knowledge.tick(engine)
                await answer_knowledge.tick(engine)
                with self.store.connection() as db:
                    owner=search_v2_knowledge.handoff(db,turn)['owner']
                    state=answer_knowledge.rows(db,self.config,owner)
                self.assertEqual(len(state),1)
                self.assertEqual(state[0]['text'],number+'。')
                origin.append(state[0])
        with self.store.connection() as db:
            self.assertEqual([row['text'] for row in answer_knowledge.rows(
                db,self.config,owner,as_of=origin[0]['date'])],['801。'])
            self.assertEqual(db.execute('SELECT count(DISTINCT family) FROM answer_knowledge_revisions').fetchone()[0],1)


    async def test_inline_recovery_uses_the_emitted_text_and_receipt_hash(self):
        from persona_runtime import private_lookup
        self.providers.route='none'
        self.providers.body='701。'
        tid=await self.submit('701')
        unit,=[u for u in self.out.list(self.pid,self.sid,tid) if u['phase']=='main']
        plan=self.out.plan(self.pid,self.sid,unit['id'])
        self.assertEqual(self.paint(unit['id'],plan,0,state='unknown'),'701')
        self.reopen()
        with self.store.connection() as db:
            turn=dict(db.execute('SELECT * FROM turns WHERE id=?',(tid,)).fetchone())
            original=private_lookup.recovered_main(db,self.store,turn)
            self.assertEqual(original['body'],'701。')
            recovered=private_lookup.recovered_main(db,self.store,turn,fragments=True)
            self.assertEqual([entry['text'] for entry in recovered['items']],['701'])
        self.assertEqual(self.out.confirm_inline_main(self.pid,self.sid,tid,recovered['publication'],
            recovered['revision'],[[i['id'],i['body_hash']] for i in recovered['items']]),{'confirmed':True})
        with self.store.connection() as db:
            saved=db.execute("SELECT e.text FROM turns t JOIN events e ON e.id=t.reply_event_id WHERE t.id=?",(tid,)).fetchone()
            self.assertEqual(saved[0],'701。')

    async def test_a_single_period_does_not_create_an_empty_bubble(self):
        self.providers.route='none'
        self.providers.body='。'
        tid=await self.submit('701')
        unit,=[u for u in self.out.list(self.pid,self.sid,tid) if u['phase']=='main']
        plan=self.out.plan(self.pid,self.sid,unit['id'])
        self.assertEqual(plan['state'],'complete')
        self.assertEqual(plan['items'],[])
        with self.store.connection() as db:
            self.assertEqual(tuple(db.execute('SELECT status,reply_event_id FROM turns WHERE id=?',(tid,)).fetchone()),
                             ('completed',None))

    async def test_outbound_blank_lines_do_not_erase_history_boundaries(self):
        from persona_runtime.ordinary_materials import _confirmed
        self.providers.route='none'
        self.providers.conversation_systems=True
        self.providers.body='701。\r\n\r\n702？\n'
        tid=await self.submit('701')
        unit,=[u for u in self.out.list(self.pid,self.sid,tid) if u['phase']=='main']
        plan=self.out.plan(self.pid,self.sid,unit['id'])
        self.assertEqual([self.paint(unit['id'],plan,i) for i in range(len(plan['items']))],['701','702？'])
        with self.store.connection() as db:
            event=dict(db.execute("SELECT e.id,e.text FROM turns t JOIN events e ON e.id=t.reply_event_id WHERE t.id=?",(tid,)).fetchone())
            self.assertEqual(event['text'],'701\n702？')
            self.assertTrue(_confirmed(db,tid,event))
            self.assertEqual(db.execute("SELECT body FROM expression_speech_units WHERE id=?",(unit['id'],)).fetchone()[0],
                             self.providers.body)


    async def test_manual_cleanup_only_can_run_and_preserves_live_records(self):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock
        home=self.store.paths.home
        now=time.time()
        temporary_search.store_attachment(home,'700','extraction',{'value':700})
        with temporary_search.connect(home) as db:
            db.executemany("INSERT INTO attachments VALUES(?,'extraction',?,'{}')",
                           [(str(i),now-1) for i in range(257)])
        with self.store.connection(write=True) as db:
            db.executemany("INSERT INTO answer_knowledge_revisions VALUES(?,?,?,?,?,?,?,?,?,?)",
                           [(str(i),'701','702',self.pid,'general','["701","702",""]','700','',now,now)
                            for i in range(33)])
        self.assertTrue(answer_knowledge.manage(self.store)['can_run_now'])
        client=AsyncMock()
        engine=SimpleNamespace(store=self.store,config=self.config,client=client)
        run=answer_knowledge.manage(self.store,manual=True)['progress']
        self.assertEqual(run['phase'],'temporary_cleanup')
        self.assertEqual(answer_knowledge.manage(self.store,manual=True)['progress']['id'],run['id'])
        await answer_knowledge.tick(engine)
        self.assertEqual(answer_knowledge.manage(self.store)['progress']['cleanup']['removed'],256)
        self.reopen()
        for _ in range(3):
            await answer_knowledge.tick(engine)
        self.assertEqual(answer_knowledge.manage(self.store)['progress']['phase'],'reconciliation')
        await answer_knowledge.tick(engine)
        status=answer_knowledge.manage(self.store)
        self.assertEqual(status['progress']['id'],run['id'])
        self.assertEqual(status['progress']['phase'],'complete')
        self.assertEqual(status['progress']['cleanup']['removed'],257)
        self.assertEqual(status['progress']['filed'],0)
        with self.store.connection() as db:
            self.assertEqual(db.execute(
                "SELECT count(*) FROM answer_knowledge_control WHERE key GLOB 'alias.*'").fetchone()[0],32)
        self.assertEqual(temporary_search.attachment(home,'700','extraction'),{'value':700})
        client.complete.assert_not_awaited()
        second=answer_knowledge.manage(self.store,manual=True)['progress']
        self.assertNotEqual(second['id'],run['id'])
        self.assertEqual(second['phase'],'temporary_cleanup')

    async def test_manual_workflow_cleans_first_then_writes_answer_knowledge(self):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock
        with patch('persona_runtime.search_v2.official_json_post',side_effect=self.wire):
            tid=await self.submit('701')
            self.show(tid,'search_notice')
            await self.continue_turn(tid)
            shown=self.show(tid,'main')
        temporary_search.store_attachment(self.store.paths.home,'711','extraction',{})
        with temporary_search.connect(self.store.paths.home) as db:
            db.execute("UPDATE attachments SET expires=? WHERE turn='711'",(time.time()-1,))
        client=AsyncMock()
        async def extract(model,messages):
            self.assertIsNone(temporary_search.attachment(self.store.paths.home,'711','extraction'))
            self.assertEqual(answer_knowledge.manage(self.store)['progress']['phase'],'answer_knowledge')
            return json.dumps({'entries':[{'action':'new','prior':None,'facet':'701','conditions':'',
                'value':shown,'quote':shown}]}),{}
        client.complete.side_effect=extract
        engine=SimpleNamespace(store=self.store,config=self.config,client=client)
        signed=('JSON',{'name':'deepseek-flash','base_url':'https://api.deepseek.com',
                        'max_tokens':8192,'max_input_chars':24000})
        with patch.object(answer_knowledge,'asset',return_value=signed):
            with self.store.connection(write=True) as db:
                db.execute("UPDATE turns SET status='running' WHERE id=?",(tid,))
            run=answer_knowledge.manage(self.store,manual=True)['progress']
            await answer_knowledge.tick(engine)
            await answer_knowledge.tick(engine)
            await answer_knowledge.tick(engine)
            self.assertTrue(answer_knowledge.manage(self.store)['waiting_for_search'])
            client.complete.assert_not_awaited()
            with self.store.connection(write=True) as db:
                db.execute("UPDATE turns SET status='completed' WHERE id=?",(tid,))
            await answer_knowledge.tick(engine)
            await answer_knowledge.tick(engine)
            interim=answer_knowledge.manage(self.store)['progress']
            self.assertEqual(interim['phase'],'reconciliation')
            await answer_knowledge.tick(engine)
        status=answer_knowledge.manage(self.store)
        self.assertEqual(status['progress']['id'],run['id'])
        self.assertEqual(status['progress']['phase'],'complete')
        self.assertEqual(status['progress']['filed'],1)
        self.assertEqual(status['progress']['cleanup']['removed'],1)
        self.assertEqual(status['answer_facts'],1)
        with self.store.connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM model_call_meter WHERE category='knowledge_filing_manual'").fetchone()[0],1)


    async def test_contextual_notice_uses_visible_messages_and_current_batch_before_search(self):
        from unittest.mock import AsyncMock
        self.providers.route='none'
        self.providers.body='730。'
        for i in range(6):
            self.show(await self.submit(str(710+i)),'main')
        self.providers.route='retrieve'
        self.providers.recent_notice_model=lambda:('1',{})
        self.providers.contextual_notice=AsyncMock(return_value=('731。',{}))
        with patch('persona_runtime.search_v2.official_json_post',side_effect=self.wire):
            tid=await self.submit('701')
            self.providers.contextual_notice.assert_awaited_once()
            request,_=self.providers.contextual_notice.await_args.args
            current,=request['current']
            self.assertEqual((current['role'],current['text']),('user','701'))
            self.assertEqual(current['message_origin']['role'],'user')
            self.assertTrue(current['message_origin']['sender'])
            self.assertTrue(current['message_origin']['timestamp'])
            self.assertEqual({r['message_origin']['role'] for r in request['history']},{'user','persona'})
            self.assertTrue(all(r['message_origin']['timestamp'] for r in request['history']))
            self.assertEqual([x['text'] for x in request['history']],
                             [v for i in range(711,716) for v in (str(i),'730。')])
            self.assertFalse(self.sent)
            self.assertEqual(self.show(tid,'search_notice'),'731')
            await self.continue_turn(tid)
            self.assertIn('search',self.sent)
            self.show(tid,'main')


class ExtractionAnchors(unittest.TestCase):
    def test_exact_quote_can_preserve_original_when_model_rephrases_other_fields(self):
        body='701 702 703'
        raw=json.dumps({'entries':[{'quote':'702 703','facet':'701','conditions':'711',
                                    'value':'713','action':'new','prior':None}]})
        result=answer_knowledge.proposal(body,raw,candidates=set(),topic='701')
        self.assertEqual(result,[('new',None,['701','701',''],'702 703',4,11)])


    def test_terminal_period_projection_preserves_other_punctuation(self):
        from persona_runtime.im_punctuation import terminal_period_bubbles,trim_terminal_period
        cases=(('701。702。','701。702'),('701.  ','701  '),('701？','701？'),
               ('701！','701！'),('701……','701……'),('701...','701...'),('701～','701～'))
        for raw,expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(trim_terminal_period(raw),expected)
        self.assertEqual(list(terminal_period_bubbles('。',[{'start':0,'end':1}])),[])

    def test_new_edge_projection_preserves_internal_breaks_and_legacy_output(self):
        from persona_runtime.im_punctuation import outbound_bubbles,terminal_period_bubbles
        for raw,expected in ((' \r\n  701\r\n\n  702。\r\n\t','  701\r\n\n  702'),
                             (' 701  ',' 701  '),('701...','701...'),('701\r','701')):
            with self.subTest(raw=raw):
                piece={'start':0,'end':len(raw)}
                self.assertEqual(list(outbound_bubbles(raw,[piece])),[(piece,expected)])
        raw='701。\n'
        piece={'start':0,'end':len(raw)}
        self.assertEqual(list(terminal_period_bubbles(raw,[piece])),[(piece,'701\n')])
