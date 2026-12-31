"""Offline checks at the ordinary decision, transcript and physical search boundaries."""
import json
import unittest
from unittest.mock import patch

from persona_runtime.dialogue.sessions import session_privacy
from persona_runtime.retrieval import single_retrieval, three_way_route as route
from persona_runtime.persistence.archive import fingerprint
from persona_runtime.foundation.config import atomic_json
from persona_runtime.foundation.models import RuntimeErrorBase, identifier
from tests import test_search_v2_knowledge as fixture


class RouteFlow(unittest.IsolatedAsyncioTestCase):
    reopen=fixture.KnowledgeFlow.reopen
    consent=fixture.KnowledgeFlow.consent
    grant=fixture.KnowledgeFlow.grant
    submit=fixture.KnowledgeFlow.submit
    paint=fixture.KnowledgeFlow.paint
    show=fixture.KnowledgeFlow.show
    continue_turn=fixture.KnowledgeFlow.continue_turn
    choose_candidate=fixture.KnowledgeFlow.choose_candidate
    configure_native_qq=fixture.KnowledgeFlow.configure_native_qq
    submit_native_qq=fixture.KnowledgeFlow.submit_native_qq

    def setUp(self):
        fixture.KnowledgeFlow.setUp(self)
        self.providers.three_way_retrieval=True
        feature=patch.object(route,'focus_enabled',return_value=True)
        feature.start()
        self.addCleanup(feature.stop)
        self.transport_bind=route.bind
        self.decisions=[]
        self.routes=['none']
        def bind(flow,base,state):
            async def choose(aid):
                self.decisions.append(state)
                if isinstance(self.routes,BaseException):
                    raise self.routes
                return self.routes,{}
            return choose,{'version':route.VERSION,'wire_digest':fingerprint(state)}
        binder=patch.object(route,'bind',side_effect=bind)
        binder.start()
        self.addCleanup(binder.stop)

    def saved(self,tid,name):
        with self.store.connection() as db:
            return single_retrieval.saved(db,tid,name)

    async def test_none_and_memory_without_public_or_specialist(self):
        self.grant(False)
        tid=await self.submit('703')
        self.show(tid,'main')
        self.assertIsNone(self.saved(tid,'memory'))
        self.assertNotIn('remembered_answers',self.providers.bodies[-1][1]['research'])
        self.routes=['memory']
        tid=await self.submit('704')
        self.show(tid,'main')
        self.assertEqual(self.saved(tid,'memory')[0]['state'],'specialist_unavailable')
        self.assertEqual(self.providers.bodies[-1][1]['research']['transcript_memory'],[{'state':'specialist_unavailable','items':[]}])
        self.assertIsNone(self.saved(tid,'queued'))
        self.assertEqual(self.requests,[])

    async def test_mixed_scopes_at_transport_and_restart(self):
        self.show(await self.submit('708-708-708'),'main')
        self.routes=['memory','web','none']
        packets=[]
        async def receive(stage,packet,*args,**kwargs):
            packets.append(packet)
            return await fixture.KnowledgeFlow.wire(self,stage,packet,*args,**kwargs)
        with patch('persona_runtime.retrieval.web.search_v2.official_json_post',side_effect=receive):
            tid=await self.submit('789-789-789，701，787-787-787')
            self.assertEqual(packets,[])
            self.show(tid,'search_notice')
            self.reopen()
            await self.continue_turn(tid)
            self.show(tid,'main')
        self.assertEqual(len(self.decisions),2)
        stored=self.saved(tid,'input')['packet']
        self.assertEqual([r['text'] for r in stored['current']],['701'])
        self.assertEqual([stored['history'],stored['references']],[[],[]])
        self.assertEqual(self.requests,[])
        self.assertIn('search',self.sent)
        for value in ['789-789-789','787-787-787','708-708-708']:
            self.assertNotIn(value,json.dumps(packets))
        ref=self.saved(tid,'memory')[0]
        from persona_runtime.memory.memory_recall import MemoryRecall
        with self.store.connection() as db:
            from persona_runtime.persistence.archive import scope
            binding=MemoryRecall._binding(db,ref['receipt'],scope(self.pid,'desktop'),self.sid)
            question=MemoryRecall._packet(db,binding)['question']
            self.assertEqual(question['text'],'789-789-789')
            self.assertEqual(question['memory_focus'],{'id':'s1','start':0,'end':11,'text':'789-789-789'})

    async def test_multiple_focus_spans_preserve_one_question_and_receipt(self):
        from persona_runtime.persistence.archive import scope
        from persona_runtime.memory.memory_recall import MemoryRecall
        self.routes=['none','memory','none','memory']
        text='900，901，902，903'
        tid=await self.submit(text)
        reference,=self.saved(tid,'memory')
        with self.store.connection() as db:
            binding=MemoryRecall._binding(db,reference['receipt'],scope(self.pid,'desktop'),self.sid)
            question=MemoryRecall._packet(db,binding)['question']
        self.assertEqual(question['text'],text)
        self.assertEqual(question['memory_focus'],[{'id':'s2','start':4,'end':7,'text':'901'},
                                                  {'id':'s4','start':12,'end':15,'text':'903'}])

    async def test_invalid_j4_never_opens_search(self):
        self.routes=['retrieve']
        tid=await self.submit('701')
        self.assertIsNone(self.saved(tid,'queued'))
        self.assertIsNone(self.saved(tid,'routing'))
        self.assertFalse(self.sent or self.requests)
        self.assertEqual(len(self.decisions),1)

    async def test_registered_decision_binds_exact_wire_and_account(self):
        from unittest.mock import AsyncMock,Mock
        from persona_runtime.retrieval.knowledge_routing import configured_model
        path=self.paths.home/'private/knowledge-router/config.json'
        model=json.loads(path.read_bytes())|{'name':'jev-1.14.0','base_url':'https://api.typesafe.ai/v1'}
        atomic_json(path,model)
        self.consent(True)
        model=configured_model(self.paths)
        preset={'instructions':'701','criteria':{'web':'702','memory':'703','none':'704'}}
        state=route.inputs([{'text':'705'}])
        body=route.request(model,state,preset)
        base={'instance':self.config.load()['instance_id'],'persona':self.pid,'session':self.sid,'turn':'706','phase':'main',
              'consent':session_privacy.status(self.store,self.config,self.pid,self.sid)}
        spec={'scope':[base['instance'],self.pid,self.sid],'version':route.VERSION,'preset':preset,
              'recipient':session_privacy.destination(self.config,model),'requests':[fingerprint(body)]}
        path=route.registration_path(self.config,base)
        path.parent.mkdir(parents=True)
        atomic_json(path,{'spec':spec,'reviewed_digest':fingerprint(spec)})
        raw=json.dumps({'answers':{'s1':{'type':'choice','choice':'memory','probabilities':{'none':0,'web':0,'memory':1}}}})
        transport=AsyncMock()
        transport.complete.return_value=(200,raw)
        flow=Mock()
        flow.store=self.store
        flow.entry.config=self.config
        flow.entry._binding.return_value=(None,base)
        flow.providers.connections={}
        flow.providers.jev_factory.return_value=transport
        choose,audit=self.transport_bind(flow,base,state)
        self.assertEqual((await choose('707'))[0],['memory'])
        self.assertEqual(audit['wire_digest'],fingerprint(body))
        self.assertEqual(transport.complete.await_args.args,(body,))
        with self.assertRaisesRegex(RuntimeErrorBase,'unreviewed'):
            self.transport_bind(flow,base,route.inputs([{'text':'708'}]))
        path.unlink()
        with self.assertRaisesRegex(RuntimeErrorBase,'review_required'):
            await choose('709')
        transport.complete.assert_awaited_once()

    async def test_memory_timeout_yields_no_claim_or_public_search(self):
        from persona_runtime.memory.memory_recall import MemoryRecall
        self.routes=['memory']
        with patch('persona_runtime.memory.memory_specialist.registered',return_value={'reviewed_digest':'701'}),patch.object(
                MemoryRecall,'select',side_effect=TimeoutError()):
            tid=await self.submit('710')
            self.show(tid,'main')
        self.assertEqual(self.saved(tid,'memory')[0]['reason'],'transport_unsettled')
        self.assertEqual(self.providers.bodies[-1][1]['research']['transcript_memory'],[{'state':'specialist_unavailable','items':[]}])
        self.assertFalse(self.sent or self.requests)

    async def test_unknown_j4_is_not_resent_on_restart(self):
        from persona_runtime.dialogue.chat import ModelError
        from persona_runtime.dialogue.replies.ordinary_reply import unconfirmed_dispatch
        self.routes=ModelError('jev_transport_unconfirmed',diagnostics={'request_headers_sent':True})
        tid=await self.submit('705')
        self.reopen()
        await self.continue_turn(tid)
        with self.store.connection() as db:
            self.assertTrue(unconfirmed_dispatch(db,tid))
        self.assertEqual(len(self.decisions),1)
        self.assertIsNone(self.saved(tid,'queued'))
        self.assertFalse(self.sent)

    async def test_web_decision_without_public_consent_stays_local(self):
        self.grant(False)
        self.routes=['web']
        tid=await self.submit('706')
        self.show(tid,'main')
        self.assertEqual(self.saved(tid,'routing')['tasks'][0]['route'],'web')
        self.assertIsNone(self.saved(tid,'queued'))
        self.assertFalse(self.sent or self.requests)

    def qq_window(self,*,public=False):
        from persona_runtime.channels.qq.qq_native_reply import FULL_LOCAL_FILE
        sid=self.configure_native_qq(consent=False)
        cfg=self.config.load()
        atomic_json(self.paths.home/FULL_LOCAL_FILE,{'state':'ready','scope':'bound_private_only','web_lookup':False,
            'knowledge_sync':False,'allow_pro_only':False,'instance':cfg['instance_id'],'persona':self.pid,
            'bot':'456','peer':'123','session':sid})
        if public:
            atomic_json(self.paths.home/'private/qq-public-lookup.json',{'instance':cfg['instance_id'],'persona':self.pid,
                'bot':'456','sender':'123','session':sid})
            with self.store.connection(write=True) as db:
                for key,data in [('policy.',{'enabled':True,'channels':['qq']}),('web.policy.',{'enabled':True})]:
                    db.execute('INSERT OR REPLACE INTO knowledge_control VALUES(?,?)',
                               ('knowledge.'+key+self.pid,json.dumps({'revision':1,'data':data})))
        grant=session_privacy.status(self.store,self.config,self.pid,sid)
        session_privacy.update(self.store,self.config,self.pid,sid,True,grant['revision'],grant['recipient_hash'],
                               identifier(),session_privacy.PROTOCOL)
        if public:
            grant=session_privacy.status(self.store,self.config,self.pid,sid)['public_lookup']
            session_privacy.update(self.store,self.config,self.pid,sid,True,grant['revision'],grant['recipient_hash'],
                                   identifier(),session_privacy.PUBLIC_QUESTION_SCOPE)
        return sid

    async def test_bound_qq_without_public_consent_routes_to_transcript(self):
        self.routes=['memory']
        sid=self.qq_window()
        tid=await self.submit_native_qq(sid)
        self.assertEqual(self.saved(tid,'routing')['scope'][-2:],[sid,tid])
        self.assertEqual(self.saved(tid,'memory')[0]['state'],'specialist_unavailable')
        self.assertEqual(len(self.providers.bodies),1)
        self.assertIsNone(self.saved(tid,'queued'))
        self.assertFalse(self.sent)

    async def test_qq_public_question_waits_for_platform_receipt(self):
        from persona_runtime.channels.qq.qq_native_reply import QQNativeDelivery
        self.providers.external_search_candidate=None
        self.providers.search_v2_enabled=True
        self.routes=['web']
        sid=self.qq_window(public=True)
        queue=QQNativeDelivery(self.store,self.config,self.out)
        requests=[]
        async def receive(stage,packet,*args,**kwargs):
            if stage=='search':
                requests.append(packet['query'])
            return await fixture.KnowledgeFlow.wire(self,stage,packet,*args,**kwargs)
        with patch('persona_runtime.retrieval.web.search_v2.official_json_post',side_effect=receive):
            tid=await self.submit_native_qq(sid)
            self.assertEqual(self.sent,[])
            offer=queue.next('301')
            self.assertEqual(offer['state'],'offered',self.chat.get(tid))
            ack={k:offer[k] for k in ('utterance_id','id','lease_id','body_hash')}
            self.assertFalse(requests)
            queue.result(ack|{'presenter':'301','state':'presented','platform_message_id':'709'})
            self.qq_ingress.schedule_committed()
            await self.chat.wait()
        self.assertEqual(requests,['707'],self.chat.get(tid))
        from datetime import datetime,timedelta
        with self.store.connection() as db:
            last=datetime.fromisoformat(db.execute('SELECT presented_at FROM expression_speech_visible ORDER BY rowid DESC LIMIT 1').fetchone()[0])
        with patch('persona_runtime.channels.qq.qq_native_reply.datetime',wraps=datetime) as clock:
            clock.now.return_value=last+timedelta(milliseconds=999)
            self.assertEqual(queue.next('302')['state'],'waiting')
            clock.now.return_value=last+timedelta(seconds=1)
            self.assertEqual(queue.next('302')['state'],'offered')
        self.assertEqual(len(self.decisions),1)

    async def test_resolved_excerpt_reaches_writer_with_speaker(self):
        from persona_runtime.persistence.archive import scope
        from persona_runtime.memory.memory_recall import MemoryRecall
        self.show(await self.submit('770-771'),'main')
        self.routes=['memory']
        record={'reviewed_digest':'701'}
        async def select(api,receipt,persona_id,session_id,**kwargs):
            key=scope(persona_id,**kwargs)
            with self.store.connection() as db:
                binding=api._binding(db,receipt,key,session_id)
                rows=api._packet(db,binding)['candidates']
            source=next(r for r in rows if r['role']=='persona')
            answer={'version':1,'state':'found','items':[{'message_id':source['id'],'quote':source['text']}]}
            return api._resolve(receipt,answer,key,session_id,'flash.701')
        with patch('persona_runtime.memory.memory_specialist.registered',return_value=record),patch.object(MemoryRecall,'select',new=select):
            tid=await self.submit('772')
            self.show(tid,'main')
        memory,=self.providers.bodies[-1][1]['research']['transcript_memory']
        item,=memory['items']
        self.assertEqual((memory['state'],item['role']),('found','persona'))
        self.assertTrue(item['quote'])
        self.assertFalse(self.sent)

    async def test_qq_reference_uses_parent_and_neighbors_as_whole_messages(self):
        import asyncio
        from persona_runtime.dialogue import quote_context
        from persona_runtime.channels.qq.qq_native_reply import QQNativeDelivery
        from persona_runtime.persistence.transcript import TranscriptService
        sid=self.qq_window()
        self.providers.body='730。\n\n731。'
        first=await self.submit_native_qq(sid)
        q=QQNativeDelivery(self.store,self.config,self.out)
        for mid in ('8101','8102'):
            for _ in range(60):
                offer=q.next('301')
                if offer['state']!='waiting':
                    break
                await asyncio.sleep(.05)
            self.assertEqual(offer['state'],'offered')
            ack={k:offer[k] for k in ('utterance_id','id','lease_id','body_hash')}
            q.result(ack|{'presenter':'301','state':'presented','platform_message_id':mid})
        source=self.providers.body
        self.providers.body='732。'
        self.routes=['memory']
        rid=identifier()
        self.qq_ingress.accept({'channel':'qq','persona_id':self.pid,'session_id':sid,'bot':'456','sender':'123',
            'text':'733','request_id':rid,'platform_message_id':'8103','reference':{'kind':'platform_message','message_id':'8102'}})
        self.qq_clock+=6
        self.qq_ingress.tick()
        await self.chat.wait()
        tid=self.qq_ingress.lookup('qq',rid)['turn_id']
        with self.store.connection() as db:
            turn=dict(db.execute('SELECT * FROM turns WHERE id=?',(tid,)).fetchone())
            frozen=quote_context.read(db,turn)
            self.assertEqual(turn['status'],'running',turn['error_code'])
        self.assertEqual(frozen['anchor']['text'],source)
        self.assertEqual([r['text'] for r in frozen['before']],['707'])
        self.assertEqual(frozen['after'],[])
        self.assertEqual(self.saved(tid,'memory')[0]['state'],'exact_message_window')
        api=TranscriptService(self.store)
        for mid in ('8101','8102'):
            w=api.around(self.pid,sid,{'kind':'platform_message','message_id':mid},'qq','456','123')
            self.assertEqual(w['anchor']['turn_id'],first)
            self.assertEqual(w['anchor']['text'],source)
            self.assertEqual([r['text'] for r in w['after']],['733',self.providers.body],self.chat.get(tid).get('error_code'))

    async def test_unknown_delivery_cannot_change_the_admitted_message(self):
        from persona_runtime.persistence.archive import read_exact,scope
        from persona_runtime.channels.qq.qq_native_reply import QQNativeDelivery
        from persona_runtime.persistence.transcript import TranscriptService
        sid=self.qq_window()
        self.providers.body='710。\r\n\r\n711。'
        tid=await self.submit_native_qq(sid)
        api=TranscriptService(self.store)
        args=(self.pid,sid,'qq','456','123')
        initial=api.read(*args)['messages']
        self.assertEqual([m['text'] for m in initial],['707',self.providers.body])
        queue=QQNativeDelivery(self.store,self.config,self.out)
        offer=queue.next('301')
        ack={k:offer[k] for k in ('utterance_id','id','lease_id','body_hash')}
        queue.result(ack|{'presenter':'301','state':'unknown'})
        self.reopen()
        self.assertEqual(api.read(*args)['messages'],initial)
        self.assertFalse(api.read(*args,message_id='speech:'+offer['id'])['messages'])
        with self.store.connection() as db:
            group=read_exact(db,scope(self.pid,'qq','456','123'),{'kind':'turn','id':tid})
            self.assertEqual([r['text'] for r in group['replies']],[self.providers.body])
            self.assertEqual(group['delivery'],[{'id':initial[-1]['event_id'],'state':'not_confirmed'}])
            from persona_runtime.dialogue.message_time import event_times
            stamp,=event_times(db,[initial[-1]['event_id']])[initial[-1]['event_id']]
            self.assertEqual(stamp['source'],'model_output')
            self.assertNotIn('fragment_id',stamp)
        from persona_runtime.foundation.models import LOCAL_USER_ID,timestamp
        with self.store.connection(write=True) as db:
            db.execute("""INSERT INTO events(id,session_id,persona_id,user_id,role,text,created_at)
                VALUES(?,?,?,?,'persona',?,?)""",('unverified-710',sid,self.pid,LOCAL_USER_ID,offer['body'],timestamp()))
        self.assertEqual(api.read(*args)['messages'],initial)


class Protocol(unittest.TestCase):
    def test_sentence_spacing_and_carriage_return_preserve_private_boundaries(self):
        rows=[{'id':'7','text':'700？   701\rhttps://example.org/x?q=702'}]
        state=route.inputs(rows)
        tasks=route.project(rows,state,['memory','web','none'])
        self.assertEqual([t['text'] for t in tasks],['700？','701','https://example.org/x?q=702'])
        self.assertEqual(route.public_queries(tasks),['701'])
        for t in tasks:
            self.assertEqual(rows[0]['text'][t['start']:t['end']],t['text'])

    def test_offsets_and_malformed_response(self):
        rows=[{'id':'7','text':'🦊，703；https://example.org/711?x=3'}]
        state=route.inputs(rows)
        tasks=route.project(rows,state,['none','memory','web'])
        self.assertEqual(route.public_queries(tasks),['https://example.org/711?x=3'])
        for t in tasks:
            self.assertEqual(t['text'],rows[0]['text'][t['start']:t['end']])
        with self.assertRaises(RuntimeErrorBase):
            route.project([{'id':'7','text':'701'}],state,['web'])
        with self.assertRaises(RuntimeErrorBase):
            route.parse('{"answers":{}}',state)
        with self.assertRaises(RuntimeErrorBase):
            route.parse('{"answers":{},"answers":{}}',state)
