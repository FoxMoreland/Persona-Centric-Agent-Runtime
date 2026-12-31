import json
import time
import unittest
from unittest.mock import patch

from persona_runtime.memory import memory_specialist as specialist
from persona_runtime.persistence.archive import fingerprint,scope
from persona_runtime.memory.memory_evidence import source_link
from persona_runtime.memory.memory_recall import MemoryRecall
from persona_runtime.foundation.models import RuntimeErrorBase
from tests import test_transcript as fixture


class MemoryEvidenceTests(unittest.TestCase):
    setUp=fixture.TranscriptTests.setUp
    add=fixture.TranscriptTests.add

    def test_focus_positions_are_relative_to_the_question_received_by_flash(self):
        question={'text':'701，🦊702，703，704'}
        spans=[{'id':'s2','start':4,'end':8},{'id':'s4','start':13,'end':16}]
        fields=MemoryRecall._question_fields(question,{'memory_focus':spans,'question_ranges':[[4,8],[13,16]]})
        self.assertEqual(fields['text'],'🦊702\n704')
        self.assertEqual(fields['memory_focus'],[{'id':'s2','start':0,'end':4,'text':'🦊702'},
                                                 {'id':'s4','start':5,'end':8,'text':'704'}])
        for bad in ([],spans[::-1],[spans[0],spans[1]|{'id':'s2'}],[spans[0]|{'end':99}]):
            with self.subTest(bad=bad),self.assertRaisesRegex(RuntimeErrorBase,'question_scope'):
                MemoryRecall._question_fields(question,{'memory_focus':bad})
        with self.assertRaisesRegex(RuntimeErrorBase,'question_scope'):
            MemoryRecall._question_fields(question,{'memory_focus':spans,'question_ranges':[[0,3],[13,16]]})
        self.assertNotIn('memory_focus',MemoryRecall._question_fields(question,{}))

    def test_multiple_recall_targets_keep_the_ranked_turn_and_its_reply(self):
        from persona_runtime.memory.memory_recall import _paired_exchanges
        rows=[{'turn_id':str(i),'role':role,'id':str(i)+role,'recorded_at':'1','text':str(i)}
              for i in range(26) for role in ('user','persona')]
        ranked=[rows[0],*rows[-23:]]
        paired=_paired_exchanges(rows,ranked)
        self.assertEqual(len(paired),24)
        self.assertEqual(len({r['id'] for r in paired}),24)
        self.assertTrue(all(r in paired for r in (rows[0],rows[1],*rows[-4:])))
        self.assertEqual(_paired_exchanges(rows,paired),paired)

    def test_shared_store_keeps_qq_peer_receipts_and_candidates_separate(self):
        from persona_runtime.foundation.models import timestamp
        from persona_runtime.dialogue.sessions.sessions import select
        from tests.m71_fixtures import seed_turn
        peers=('701','702')
        with self.store.connection(write=True) as db:
            windows={peer:select(db,self.pid,'qq',origin={'bot':'700','sender':peer}) for peer in peers}
        for peer,sid in windows.items():
            self.api.authorize_history(self.pid,sid,True,'qq','700',peer)
        with self.store.connection(write=True) as db:
            for i in (1,2):
                for peer,sid in windows.items():
                    seed_turn(db,self.pid,sid,f'{peer}-{i}',[peer],day=timestamp(),channel='qq',bot='700',peer=peer)
        service=MemoryRecall(self.store)
        for peer,other in (peers,peers[::-1]):
            args=(self.pid,windows[peer],'qq','700',peer)
            foreign=(self.pid,windows[other],'qq','700',other)
            with patch('persona_runtime.retrieval.semantic_knowledge.rank',return_value=[]):
                plan=service.prepare(self.pid,windows[peer],f'event:{peer}-2-e1','qq','700',peer)
            self.assertEqual([r['id'] for r in plan['packet']['candidates']],[f'event:{peer}-1-e1'])
            output={'version':1,'state':'found','items':[{'message_id':f'event:{other}-1-e1','quote':other}]}
            with self.assertRaisesRegex(RuntimeErrorBase,'source_unknown'):
                service.resolve(plan['receipt'],output,*args)
            with self.assertRaisesRegex(RuntimeErrorBase,'scope_changed'):
                service.resolve(plan['receipt'],output,*foreign)
            self.assertFalse(self.api.read(*args,message_id=f'event:{other}-1-e1')['messages'])

    def test_candidate_sources_come_from_transcript_and_are_rechecked(self):
        self.add(self.sid,'a')
        self.add(self.sid,'b')
        service=MemoryRecall(self.store)
        args={'persona_id':self.pid,'session_id':self.sid}
        with patch('persona_runtime.retrieval.semantic_knowledge.rank',return_value=[]):
            plan=service.prepare(**args,question_id='event:b-e1')
        candidates=plan['packet']['candidates']
        self.assertEqual({r['id'] for r in candidates},{'event:a-e1','event:a-e2'})
        good={'version':1,'state':'found','items':[{'message_id':'event:a-e1','quote':'23'}]}
        with self.assertRaisesRegex(RuntimeErrorBase,'source_unknown'):
            service.resolve(plan['receipt'],good|{'items':[{'message_id':'event:b-e2','quote':'456'}]},**args)
        found=service.resolve(plan['receipt'],good,**args)
        self.assertEqual((found['items'][0]['start'],found['items'][0]['end']),(1,3))
        self.assertEqual(found,service.resolve(plan['receipt'],good,**args))
        with self.assertRaisesRegex(RuntimeErrorBase,'result_conflict'):
            service.resolve(plan['receipt'],{'version':1,'state':'no_match','items':[]},**args)
        with self.assertRaisesRegex(RuntimeErrorBase,'scope_changed'):
            service.resolve(plan['receipt'],good,**(args|{'session_id':'0'}))
        self.api.clear(self.pid,self.sid,0)
        with self.assertRaisesRegex(RuntimeErrorBase,'generation_changed'):
            service.resolve(plan['receipt'],good,**args)

    def test_recent_bubbles_retain_both_speakers_and_older_distinct_turns(self):
        from persona_runtime.memory.memory_recall import _recent_speakers
        def row(n,role,i):
            return {'id':str(i),'turn_id':n,'role':role,'recorded_at':'1','text':str(i)}
        history=[row(str(i),'user',i) for i in range(20)]
        history.extend([row('20','user',20),row('20','persona',21),row('21','user',22)])
        history.extend(row('21','persona',i) for i in range(23,30))
        # Late bubbles already fill the budget. Both triggering questions were displaced.
        ranked=history[:17]+history[-7:]
        kept=_recent_speakers(history,ranked)
        self.assertEqual(len(kept),24)
        self.assertEqual(len({r['id'] for r in kept}),24)
        self.assertTrue(all(r in kept for r in history[:17]))
        self.assertTrue({('20','user'),('20','persona'),('21','user'),('21','persona')}
                        <= {(r['turn_id'],r['role']) for r in kept})
        self.assertEqual(_recent_speakers(history,kept),kept)

    def test_publication_rejects_wrong_turn_or_withdrawn_source(self):
        self.add(self.sid,'a')
        key=scope(self.pid,'desktop')
        e={'id':'a-e1','role':'user','kind':'event','turn_id':'a','text':'123'}
        with self.store.connection(write=True) as db:
            link=source_link(db,key,self.sid,e,'23')
            self.assertEqual(link['message_id'],'event:a-e1')
            with self.assertRaisesRegex(RuntimeErrorBase,'source_changed'):
                source_link(db,key,self.sid,e|{'turn_id':'b'},'23')
            db.execute("INSERT INTO chatlog.withdrawals VALUES('a-e1','2026-11-30')")
            with self.assertRaisesRegex(RuntimeErrorBase,'unavailable'):
                source_link(db,key,self.sid,e,'23')

    def test_input_contract_uses_extracts_and_separates_speaker(self):
        data={'messages':[{'id':'event:101','role':'user','text':'12345','recorded_at':'1'},
                          {'id':'speech:102','role':'persona','text':'678','recorded_at':'2'}]}
        src={'message_id':'event:101','quote':'234','category':'user_fact','subject_type':'mentioned','subject_quote':'3'}
        result=specialist.extract(data,{'version':1,'facts':[src],'moments':[]})
        self.assertEqual(result['facts'][0]['start'],1)
        meta={'sources':{'101':{'id':'event:101','recorded_at':'1'},'102':{'id':'speech:102','recorded_at':'2'}}}
        payload={'automatic_memory':{'specialist':meta},'events':[{'id':'101','text':'12345','role':'user'},{'id':'102','text':'678','role':'assistant'}]}
        published=specialist.publication(payload,{'version':1,'facts':[src],'moments':[]})
        self.assertFalse(published['candidates'])
        self.assertEqual(published['summary'][0]['text'],'234')
        for change in ({'quote':'876'},{'subject_quote':'7'},{'message_id':'speech:102','quote':'678','subject_quote':'6'}):
            with self.assertRaises(RuntimeErrorBase):
                specialist.extract(data,{'version':1,'facts':[src|change],'moments':[]})

    def test_publication_settles_whole_columns_and_preserves_the_strict_result(self):
        sources={'101':{'id':'event:101','recorded_at':'1'},'102':{'id':'event:102','recorded_at':'2'}}
        payload={'automatic_memory':{'specialist':{'sources':sources}},
                 'events':[{'id':'101','text':'12345','role':'user'},{'id':'102','text':'678','role':'assistant'}]}
        fact={'message_id':'event:101','quote':'234','category':'user_fact','subject_type':'speaker','subject_quote':'3'}
        moment={'message_id':'event:102','quote':'678'}
        other=moment|{'quote':'789'}
        invalid=fact|{'subject_quote':'9'}
        for bad,items,expected in (('facts',{'facts':[fact,invalid],'moments':[moment]},([],['678'])),
                                   ('moments',{'facts':[fact],'moments':[moment,other]},(['234'],[]))):
            response={'version':1,**items}
            audit={}
            with self.subTest(column=bad):
                with self.assertRaises(RuntimeErrorBase):
                    specialist.extract(specialist.extraction_data(payload),response)
                result=specialist.publication(payload,response,audit)
                self.assertEqual(([r['text'] for r in result['candidates']],[r['text'] for r in result['summary']]),expected)
                self.assertEqual(audit['memory_extraction']['outcome'],'partial')
                self.assertEqual(audit['memory_extraction']['columns'][bad]['state'],'rejected')
        for items in ({'facts':[invalid],'moments':[other]}, {'facts':[invalid],'moments':[]}):
            audit={}
            with self.assertRaises(RuntimeErrorBase):
                specialist.publication(payload,{'version':1,**items},audit)
            self.assertEqual(audit['memory_extraction']['outcome'],'rejected')

    def test_daily_role_budgets_and_reviewed_request_digest(self):
        rec={'spec':{'role':'extract','limits':{'hourly_calls':2,'daily_calls':2},'allowed_requests':[]}}
        with self.store.connection(write=True) as db:
            now=time.time()
            for role in ('recall','extract','extract'):
                db.execute('insert into model_call_meter(started,category) values(?,?)',(now,'memory_specialist_'+role))
            self.assertIsNotNone(specialist.budget_wait(db,rec,now))
            rec['spec']['role']='recall'
            self.assertIsNone(specialist.budget_wait(db,rec,now))
        model={'name':specialist.MODEL,'base_url':specialist.ENDPOINT,'max_tokens':64,'max_input_chars':24000}
        msgs=[{'role':'system','content':'JSON'},{'role':'user','content':'102'}]
        with self.assertRaisesRegex(RuntimeErrorBase,'unreviewed_request'):
            specialist.check_wire(rec,model,msgs)
        from persona_runtime.providers.provider_compat import build_request
        wire,_=build_request(model|{'_json_output':True},msgs)
        rec['spec']['allowed_requests']=[fingerprint(wire)]
        specialist.check_wire(rec,model,msgs)

    def test_physical_selector_is_scoped_and_recovers_only_received_response(self):
        import asyncio
        from unittest.mock import AsyncMock
        from persona_runtime.dialogue.sessions import session_privacy
        from persona_runtime.foundation.config import ConfigStore,atomic_json
        from persona_runtime.foundation.models import identifier
        from persona_runtime.providers.provider_compat import build_request

        self.add(self.sid,'a')
        self.add(self.sid,'b')
        config=ConfigStore(self.paths)
        config.update({'organization':{'reuse_chat':False,'model':{'base_url':specialist.ENDPOINT,
                       'name':specialist.MODEL,'api_key':'701'}}})
        cfg=config.load()
        state=session_privacy.status(self.store,config,self.pid,self.sid)
        session_privacy.update(self.store,config,self.pid,self.sid,True,state['revision'],
                               state['recipient_hash'],identifier(),session_privacy.PROTOCOL)
        reply={'version':1,'state':'found','items':[{'message_id':'event:a-e1','quote':'123'}]}
        client=AsyncMock()
        client.complete.return_value=json.dumps(reply),{'total_tokens':2}
        api=MemoryRecall(self.store,client=client)
        with patch('persona_runtime.retrieval.semantic_knowledge.rank',return_value=[]):
            plan=api.prepare(self.pid,self.sid,'event:b-e1')
        args=(plan['receipt'],self.pid,self.sid)
        with self.assertRaisesRegex(RuntimeErrorBase,'review_required'):
            asyncio.run(api.select(*args))
        limits={'max_tokens':64,'max_input_chars':8000,'timeout':20,'hourly_calls':1,'daily_calls':1}
        spec={'role':'recall','version':1,'model':specialist.MODEL,'limits':limits,'system':'JSON',
              'recipient':session_privacy.destination(config,cfg['organization']['model']),
              'scope':[cfg['instance_id'],self.pid,self.sid],'allowed_requests':[]}
        model=specialist.model_snapshot(config,{'spec':spec})
        wire,_=build_request(model|{'_json_output':True},specialist.messages('recall','JSON',plan['packet']))
        spec['allowed_requests']=[fingerprint(wire)]
        file=self.paths.home/'private/memory-specialist'/fingerprint([self.pid,self.sid])/'recall.json'
        file.parent.mkdir(parents=True)
        atomic_json(file,{'spec':spec,'reviewed_digest':fingerprint(spec)})
        first=asyncio.run(api.select(*args))
        self.assertEqual(first['items'][0]['quote'],'123')
        self.assertEqual(first,asyncio.run(api.select(*args)))
        client.complete.assert_awaited_once()
        focused=api.prepare(self.pid,self.sid,'event:b-e1',memory_focus=[{'id':'s1','start':0,'end':1}])
        self.assertNotEqual(focused['receipt'],plan['receipt'])
        self.assertIn('memory_focus',focused['packet']['question'])
        focused_wire,_=build_request(model|{'_json_output':True},specialist.messages('recall','JSON',focused['packet']))
        spec['allowed_requests'].append(fingerprint(focused_wire))
        atomic_json(file,{'spec':spec,'reviewed_digest':fingerprint(spec)})
        with self.assertRaisesRegex(RuntimeErrorBase,'archived_selection'):
            asyncio.run(api.select(focused['receipt'],self.pid,self.sid))
        client.complete.assert_awaited_once()
        with self.store.connection() as db:
            self.assertEqual(db.execute("select count(*) from model_call_meter where category='memory_specialist_recall'").fetchone()[0],1)
        with patch('persona_runtime.retrieval.semantic_knowledge.rank',return_value=[]):
            other=api.prepare(self.pid,self.sid,'event:b-e2')
        second_wire,_=build_request(model|{'_json_output':True},specialist.messages('recall','JSON',other['packet']))
        spec['allowed_requests'].append(fingerprint(second_wire))
        spec['limits'].update(hourly_calls=2,daily_calls=2)
        atomic_json(file,{'spec':spec,'reviewed_digest':fingerprint(spec)})
        client.complete.side_effect=TimeoutError()
        with self.assertRaises(TimeoutError):
            asyncio.run(api.select(other['receipt'],self.pid,self.sid))
        spec['limits']['daily_calls']=3
        atomic_json(file,{'spec':spec,'reviewed_digest':fingerprint(spec)})
        with self.assertRaisesRegex(RuntimeErrorBase,'dispatch_unsettled'):
            asyncio.run(api.select(other['receipt'],self.pid,self.sid))
        self.assertEqual(client.complete.await_count,2)
        with patch('persona_runtime.memory.memory_recall._shortlist',return_value=([],'changed')):
            self.assertEqual(api.prepare(self.pid,self.sid,'event:b-e1'),plan)
            self.assertEqual(api.prepare(self.pid,self.sid,'event:b-e2'),other)
        self.api.authorize_history(self.pid,self.sid,False)
        with self.assertRaisesRegex(RuntimeErrorBase,'source_unavailable'):
            asyncio.run(api.select(*args))
        self.assertEqual(client.complete.await_count,2)
