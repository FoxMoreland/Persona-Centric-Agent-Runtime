"""Search V2 goes through the normal desktop notice, grant and knowledge lifecycle."""

import json
import unittest
from unittest.mock import AsyncMock, patch

from persona_runtime import persona_world, private_lookup, semantic_knowledge, session_privacy, temporary_search
from persona_runtime.chat import ModelError
from persona_runtime.knowledge_service import KnowledgeService
from persona_runtime.models import RuntimeErrorBase
from persona_runtime.search_v2_knowledge import CandidateRun, handoff, read_brief
from persona_runtime.search_v2_receipts import ReceiptLedger
from tests import test_private_reply_stage2 as qq_fixture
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
        self.providers.context_search={'synthesis':'701','planner':'702','translate_chars':200000,'search_chars':200000}
        async def translate(attempt,state):
            self.requests.append(('translate',state))
            return {'queries':[{'text':q,'refs':[1]} for q in self.queries]},{}
        self.providers.bind_retrieval=lambda base,state,phase:(lambda attempt:translate(attempt,state),{})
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
            if self.behavior in ('empty','failed'):
                return envelope(completion())
            if self.behavior=='partial':
                value = completion()
                value['choices'][0]['finish_reason'] = 'length'
                value['usage'] = {'completion_tokens':81920}
                return envelope(value)
            if not seen:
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

    async def test_history_window_and_turn_boundaries(self):
        from persona_runtime import single_retrieval as retrieval
        from persona_runtime.models import LOCAL_USER_ID
        self.providers.route='none'
        texts=[]
        shown=[]
        for i in range(27):
            text=str(700+i)+' '+('8'*1000)
            tid=await self.submit(text)
            answer=self.show(tid,'main')
            if i in (0,24,25,26):
                with self.store.connection() as db:
                    turn=db.execute('SELECT * FROM turns WHERE id=?',(tid,)).fetchone()
                    packet=retrieval.translation_input(db,turn,{'references':[]},24000)
                self.assertEqual([g['messages'][0]['text'] for g in packet['history']],texts[-25:])
                self.assertEqual([''.join(m['text'] for m in g['messages'][1:]) for g in packet['history']],shown[-25:])
                self.assertEqual(packet['current'][0]['text'],text)
            texts.append(text)
            shown.append(self.providers.body)
        with self.store.connection(write=True) as db:
            prior=db.execute('SELECT user_event_id FROM turns ORDER BY rowid DESC LIMIT 1 OFFSET 1').fetchone()[0]
            db.execute('INSERT INTO source_exclusions VALUES(?,?,?,?,?)',(prior,self.pid,LOCAL_USER_ID,'901',turn['created_at']))
            after=retrieval.translation_input(db,turn,{'references':[]},24000)
            self.assertEqual([g['messages'][0]['text'] for g in after['history']],texts[:25])
        self.sid=self.chat.session(fresh=True)['session_id']
        self.consent(True)
        self.providers.route='retrieve'
        await self.submit('799')
        self.assertEqual(self.requests[-1][1]['history'],[])

    async def test_batched_explicit_quote_uses_same_packet(self):
        from persona_runtime.ingress import IngressService
        from persona_runtime.models import identifier
        self.providers.route='none'
        prior=await self.submit('741')
        shown=self.show(prior,'main')
        self.show(await self.submit('742'),'main')
        with self.store.connection() as db:
            eid=db.execute('''SELECT v.fragment_id FROM expression_speech_visible v JOIN expression_speech_publications p ON p.id=v.publication_id JOIN expression_speech_units u ON u.id=p.utterance_id WHERE u.turn_id=? AND u.phase='main' ORDER BY v.ordinal''',(prior,)).fetchone()[0]
        self.providers.route='retrieve'
        ingress=IngressService(self.chat)
        batch=None
        for n in ('743','744'):
            payload={'channel':'desktop','session_id':self.sid,'persona_id':self.pid,'request_id':identifier(),'text':n}
            if batch is None:
                payload['reference']={'kind':'desktop_message','id':eid,'index':0}
            receipt=ingress.accept(payload)
            batch=ingress.get(receipt['batch_id'])
        if batch['state']=='collecting':
            ingress.action(batch['id'],'seal',batch['revision'],identifier(),self.pid,self.sid)
        await self.chat.wait()
        tid=ingress.lookup('desktop',payload['request_id'])['turn_id']
        self.show(tid,'search_notice')
        with patch('persona_runtime.search_v2.official_json_post',side_effect=self.wire):
            await self.continue_turn(tid)
        packet=self.requests[-1][1]
        self.assertEqual([m['text'] for m in packet['current']],['743','744'])
        self.assertEqual([g['messages'][0]['text'] for g in packet['history']],['741','742'])
        quote,=packet['references']
        self.assertEqual(quote['text'],self.providers.body)
        self.assertIn(quote['ref'],[m['ref'] for m in packet['history'][0]['messages']])
        self.show(tid,'main')

    async def test_translation_failure_continues_without_resending_translation(self):
        from persona_runtime.archive import encoded
        from persona_runtime import single_retrieval as retrieval
        from persona_runtime.ordinary_reply import unconfirmed_dispatch
        self.providers.external_search_candidate=None
        self.providers.search_v2_enabled=True
        failures=[{'status':'clarify','queries':[],'refs':[1]}, {'queries':[]}, TimeoutError()]
        translation_calls=[]
        async def translate(aid,state):
            translation_calls.append(state)
            if isinstance(failure,Exception):
                raise failure
            return failure,{}
        self.providers.bind_retrieval=lambda base,state,phase:(lambda aid:translate(aid,state),{})
        for n,failure in enumerate(failures):
            sent=[]
            async def receive(stage,packet,*args,**kwargs):
                sent.append(stage)
                if stage=='search':
                    self.assertEqual(packet,{'query':'751','count':8,'need_content':False})
                    return envelope({'results':[{'url':URL,'summary':SUMMARY}]})
                if packet['tool_choice']=='required':
                    self.assertEqual(packet['thinking'],{'type':'disabled'})
                    self.assertEqual(packet['messages'][1]['content'],encoded(translation_calls[-1]))
                    self.assertNotIn('reasoning_effort',packet)
                    return envelope(completion(call(1,'web_search',{'query':'751'})))
                self.assertEqual([m['role'] for m in packet['messages']],['system','user'])
                content=json.loads(packet['messages'][1]['content'])
                self.assertEqual(content['task'],translation_calls[-1])
                self.assertEqual(content['materials'][0]['result']['results'][0]['summary'],SUMMARY)
                return envelope(completion())
            with patch('persona_runtime.search_v2.official_json_post',side_effect=receive):
                tid=await self.submit('701')
                self.assertEqual(sent,[])
                self.show(tid,'search_notice')
                self.reopen()
                await self.continue_turn(tid)
                self.show(tid,'main')
            with self.store.connection() as db:
                plan=retrieval.saved(db,tid,'plan')
                self.assertEqual(plan['status'],'translation_unavailable')
                self.assertEqual(handoff(db,tid)['state'],'complete')
                self.assertFalse(unconfirmed_dispatch(db,tid))
                state=db.execute("SELECT state FROM private_reply_nodes WHERE turn_id=? AND node='retrieval.translate'",(tid,)).fetchone()[0]
                self.assertEqual(state,'unknown' if isinstance(failure,Exception) else 'received')
            self.assertEqual(len(translation_calls),n+1)
            self.assertEqual(sent,['flash','search','flash'])
            self.assertEqual(self.providers.bodies[-1][1]['research']['retrieval']['tool'],'acquired')

    async def test_restart_between_unknown_translation_and_plan_never_retranslates(self):
        from persona_runtime import single_retrieval as retrieval
        self.providers.external_search_candidate=None
        self.providers.search_v2_enabled=True
        translate=AsyncMock(side_effect=TimeoutError())
        self.providers.bind_retrieval=lambda *args:(translate,{})
        original=retrieval.freeze
        def interrupted(db,tid,part,value):
            if part=='plan':
                raise RuntimeErrorBase('local_knowledge_storage_wait')
            return original(db,tid,part,value)
        tid=await self.submit('701')
        self.show(tid,'search_notice')
        with patch.object(retrieval,'freeze',side_effect=interrupted):
            await self.continue_turn(tid)
        with self.store.connection() as db:
            self.assertIsNone(retrieval.saved(db,tid,'plan'))
            self.assertIsNotNone(retrieval.saved(db,tid,'translation_attempt'))
        self.reopen()
        with patch('persona_runtime.search_v2.official_json_post',side_effect=[
                envelope(completion(call(1,'web_search',{'query':'701'}))),envelope({'results':[]}),envelope(completion())]) as post:
            await self.continue_turn(tid)
        self.show(tid,'main')
        translate.assert_awaited_once()
        self.assertEqual(post.await_count,3)

    async def test_revoked_before_first_dispatch_sends_nothing(self):
        tid=await self.submit('701')
        self.show(tid,'search_notice')
        self.grant(False)
        with patch('persona_runtime.search_v2.official_json_post',new_callable=AsyncMock) as post:
            await self.continue_turn(tid)
        post.assert_not_awaited()

    async def test_natural_clarify_and_closed_task_can_publish(self):
        self.providers.route='none'
        choose=self.providers.choose
        async def choices(node,aid,state,options):
            if node in ('J2.action','J6.ending'):
                self.assertIn('clarify',options)
                if node=='J2.action':
                    self.assertGreater(len(options),1)
                return 'clarify',{}
            return await choose(node,aid,state,options)
        self.providers.choose=choices
        with patch('persona_runtime.search_v2.official_json_post',new_callable=AsyncMock) as post:
            tid=await self.submit('721')
            self.show(tid,'main')
        post.assert_not_awaited()

    def test_partial_query_and_refs_are_recovered_independently(self):
        from persona_runtime.single_retrieval import translation
        result=translation({'queries':[{'text':'','refs':[1]},{'text':'1'*129,'refs':[]},
                                      {'text':'702','refs':[1,99,True]},{'text':'702','refs':None},
                                      {'text':'703','refs':[]}]},
                           {'current':[{'ref':1}], 'history':[],'references':[]})
        self.assertEqual(result['queries'],[{'id':1,'text':'702','refs':[1]},{'id':2,'text':'703','refs':[]}])
        self.assertEqual(len(result['issues']),4)

        damaged=translation({'status':'ready','queries':[{'text':None},{'text':'732','refs':[]}]},
                            {'current':[], 'history':[], 'references':[]})
        self.assertEqual([q['text'] for q in damaged['queries']],['732'])
        self.assertIn('translation_protocol',damaged['issues'])

    async def test_formal_backend_is_frozen_and_meters_each_physical_request(self):
        from persona_runtime.archive import fingerprint
        synthesis=self.providers.context_search['synthesis']

        self.providers.external_search_candidate = None
        self.providers.search_v2_enabled = True
        original_wire = self.wire

        async def check_wire(stage, packet, *args, **kwargs):
            if stage == 'flash':
                self.assertEqual(packet['messages'][0],
                                 {'role':'system','content':synthesis})
            return await original_wire(stage, packet, *args, **kwargs)

        with patch('persona_runtime.search_v2.official_json_post', side_effect=check_wire):
            tid = await self.before_search()
            self.providers.search_v2_enabled = False
            await self.continue_turn(tid)
            self.show(tid, 'main')

        self.assertEqual(self.sent, ['search','flash','fetch','flash'])
        self.assertFalse(self.tools)
        with self.store.connection() as db:
            row = db.execute("""SELECT attempt_id,request_hash,result_json FROM private_reply_nodes
                WHERE turn_id=? AND draft=0 AND node='J4'""", (tid,)).fetchone()
            binding = json.loads(db.execute('SELECT value FROM knowledge_control WHERE key=?',
                                            ('private.search_v2.bound.'+tid,)).fetchone()[0])
            self.assertEqual(binding['jev'], fingerprint(dict(row)))
            self.assertEqual(binding['system_prompt'], fingerprint(synthesis))
            self.assertEqual(handoff(db,tid)['state'], 'complete')
            self.assertEqual(db.execute("""SELECT count(*) FROM model_call_meter
                WHERE category='private_lookup'""").fetchone()[0], 4)

        self.queries = ['801']
        self.answers['801'] = '801 811'
        with patch('persona_runtime.search_v2.official_json_post', side_effect=self.wire):
            rolled_back = await self.submit('801')
            self.show(rolled_back, 'search_notice')
            await self.continue_turn(rolled_back)
        self.assertEqual(self.chat.get(rolled_back)['error_code'],'pcar_legacy_message_chain_incompatible')
        self.assertFalse(self.tools)
        self.assertEqual(len(self.sent), 4)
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
                self.assertEqual(record['accounting']['model']['known_tokens'],34)
                raw=db.execute('SELECT notes,sources_json FROM private_lookup_records WHERE turn_id=?',(first,)).fetchone()
                self.assertEqual(raw['notes'],'')
                self.assertEqual(json.loads(raw['sources_json']),[])
                source=temporary_search.sources(self.store.paths.home,first)
                self.assertEqual([r['kind'] for r in source],['search_summary','page_content'])
                self.assertEqual(source[0]['site_name'],'713')
                self.assertEqual(db.execute('SELECT count(*) FROM local_knowledge_documents').fetchone()[0],0)
                self.assertEqual(read_brief(db,self.config,self.pid,self.sid,first),{'kind':'model_synthesis','text':'701'})
                witnesses=persona_world.inspect_turn(db,record['owner']['instance'],self.pid,first)
                self.assertEqual(witnesses,[])
            original=list(self.sent)
            self.reopen()
            from persona_runtime import local_knowledge
            with patch.object(local_knowledge,'local_only',return_value=True):
                next_turn=await self.submit('701')
            self.show(next_turn,'main')
            self.sid=self.chat.session(fresh=True)['session_id']
            self.consent(True)
            with patch.object(local_knowledge,'local_only',return_value=True):
                other_session=await self.submit('701')
            self.show(other_session,'main')
        self.assertEqual(self.sent,original)
        self.assertEqual(len(original),4)
        self.assertFalse(self.tools)
        for _, packet in self.providers.bodies[-2:]:
            self.assertFalse(packet['research']['facts'])
            self.assertEqual(packet['research']['retrieval']['tool'],'not_dispatched')

    configure_native_qq = qq_fixture.OrdinaryTests.configure_native_qq
    submit_native_qq = qq_fixture.OrdinaryTests.submit_native_qq

    async def test_qq_unconfirmed_delivery_stays_unsettled_on_restart(self):
        await qq_fixture.OrdinaryTests.test_native_qq_lost_offer_is_never_replayed(self)

    async def test_transcript_partial_qq_delivery_and_repeated_ack(self):
        from persona_runtime.qq_native_reply import QQNativeDelivery
        from persona_runtime.qq_recall_notice import apply
        from persona_runtime.transcript import TranscriptService
        sid=self.configure_native_qq()
        self.providers.body='801。\n\n802。'
        tid=await self.submit_native_qq(sid)
        api=TranscriptService(self.store)
        args=(self.pid,sid,'qq','456','123')
        queue=QQNativeDelivery(self.store,self.config,self.out)
        offer=queue.next('301')
        initial=api.read(*args)['messages']
        self.assertEqual([m['role'] for m in initial],['user','persona'])
        self.assertEqual(initial[1]['text'],self.providers.body)
        from persona_runtime.archive import read_exact,scope
        def delivery():
            with self.store.connection() as db:
                return read_exact(db,scope(self.pid,'qq','456','123'),{'kind':'turn','id':tid})['delivery']
        message_id=initial[1]['event_id']
        self.assertEqual(delivery(),[{'id':message_id,'state':'not_confirmed'}])
        ack={k:offer[k] for k in ('utterance_id','id','lease_id','body_hash')}
        ack.update(presenter='301',state='presented',platform_message_id='801')
        queue.result(ack)
        self.assertTrue(queue.result(ack)['already_applied'])
        visible=api.read(*args)['messages']
        self.assertEqual(visible,initial)
        self.assertEqual(delivery(),[{'id':message_id,'state':'not_confirmed'}])
        self.assertEqual(offer['body'],'801')
        import asyncio
        for _ in range(40):
            second=queue.next('301')
            if second['state']!='waiting':
                break
            await asyncio.sleep(.05)
        self.assertEqual(second['body'],'802')
        ack={k:second[k] for k in ('utterance_id','id','lease_id','body_hash')}
        ack.update(presenter='301',state='presented',platform_message_id='802')
        queue.result(ack)
        self.assertTrue(queue.result(ack)['already_applied'])
        visible=api.read(*args)['messages']
        self.assertEqual(delivery(),[{'id':message_id,'state':'presented'}])
        self.assertEqual(visible,initial)
        for mid in ('801','802'):
            window=api.around(self.pid,sid,{'kind':'platform_message','message_id':mid},'qq','456','123')
            self.assertEqual(window['anchor'],visible[1])
            self.assertEqual(window['before'],[visible[0]])
            self.assertFalse(window['after'])
        self.assertEqual([m['text'] for m in visible],[initial[0]['text'],self.providers.body])
        self.assertEqual(api.read(*args,message_id=visible[-1]['id'])['messages'],[visible[-1]])
        with self.store.connection() as db:
            self.assertGreater(db.execute('SELECT count(*) FROM delivery_speech_audit WHERE turn_id=?',(tid,)).fetchone()[0],1)
            self.assertIsNone(db.execute("SELECT name FROM main.sqlite_schema WHERE name='transcript_entries'").fetchone())
            saved=db.execute('SELECT role,body FROM chatlog.messages WHERE turn_id=? ORDER BY seq',(tid,)).fetchall()
            self.assertEqual([tuple(r) for r in saved],[('user',initial[0]['text']),('persona',self.providers.body)])
        self.reopen()
        self.assertEqual(TranscriptService(self.store).read(*args)['messages'],visible)
        result=apply(self.store,self.config,{'bot':'456','peer':'123','message_id':initial[0]['platform_message_id']})
        self.assertEqual(result['state'],'transcript_withdrawn')
        self.assertFalse(api.read(*args)['messages'])

    async def test_qq_without_session_consent_creates_no_delivery(self):
        await qq_fixture.OrdinaryTests.test_native_qq_without_session_consent_never_calls_provider(self)

    def configure_owner_qq(self):
        from types import MethodType
        from persona_runtime.ordinary_providers import ReviewedPrivateChatProviders

        self.chat.requires_direct_route = True
        self.providers.audience = 'owner'
        self.providers.config = self.config
        self.providers.bundle = {'scope':{'personas':[self.pid]}}
        self.providers.check_channel = MethodType(ReviewedPrivateChatProviders.check_channel, self.providers)
        sid = self.configure_native_qq(consent=False)
        cfg = self.config.load()
        binding = {'state':'ready', 'audience':'owner', 'scope':'bound_private_only',
                   'web_lookup':False, 'knowledge_sync':False, 'allow_pro_only':False,
                   'instance':cfg['instance_id'], 'persona':self.pid, 'bot':'456', 'peer':'123', 'session':sid}
        return sid, binding

    async def test_owner_qq_requires_the_bound_peer_and_keeps_that_scope_at_delivery(self):
        from persona_runtime.config import atomic_json
        from persona_runtime.models import identifier
        from persona_runtime.qq_native_reply import FULL_LOCAL_FILE, QQNativeDelivery

        sid, binding = self.configure_owner_qq()
        marker = self.paths.home / FULL_LOCAL_FILE
        payload = {'channel':'qq', 'persona_id':self.pid, 'session_id':sid, 'bot':'456', 'sender':'123',
                   'text':'707', 'request_id':identifier(), 'platform_message_id':identifier()}
        with self.assertRaisesRegex(RuntimeErrorBase, 'private_chat_owner_scope_required'):
            self.qq_ingress.accept(payload)
        atomic_json(marker, binding)
        for channel in ('group', 'unknown'):
            with self.assertRaisesRegex(RuntimeErrorBase, 'private_chat_owner_scope_required'):
                self.qq_ingress.accept(payload | {'channel':channel})
        with self.assertRaisesRegex(RuntimeErrorBase, 'qq_identity_conflict'):
            self.qq_ingress.accept(payload | {'sender':'789'})
        with self.assertRaisesRegex(RuntimeErrorBase, 'session_not_current'):
            self.qq_ingress.accept(payload | {'session_id':self.sid})
        with self.assertRaisesRegex(RuntimeErrorBase, 'private_cloud_provider_not_authorized'):
            self.qq_ingress.accept(payload)
        self.assertIsNone(self.qq_ingress.lookup('qq', payload['request_id']))
        state = session_privacy.status(self.store, self.config, self.pid, sid)
        session_privacy.update(self.store, self.config, self.pid, sid, True, state['revision'],
                               state['recipient_hash'], identifier(), session_privacy.PROTOCOL)
        tid = await self.submit_native_qq(sid)
        self.assertEqual(len(self.providers.bodies), 1)
        with self.store.connection() as db:
            _, contract = self.chat.private_reply._binding(db, tid, 'main')
            self.assertTrue(contract['knowledge_disabled'])
        atomic_json(marker, {k:v for k,v in binding.items() if k != 'audience'})
        queue = QQNativeDelivery(self.store, self.config, self.out)
        with self.assertRaisesRegex(RuntimeErrorBase, 'qq_native_binding_changed'):
            queue.next(identifier())
        atomic_json(marker, binding)
        self.assertEqual(queue.next(identifier())['state'], 'offered')

    async def test_owner_qq_freezes_the_authorized_grok_writer(self):
        from persona_runtime import main_reply
        await self._check_owner_qq_writer(main_reply.GROK,main_reply.GROK_MODEL)

    async def test_owner_qq_freezes_the_authorized_grok_47_writer(self):
        from persona_runtime import main_reply
        await self._check_owner_qq_writer(main_reply.GROK_47,main_reply.GROK_47_MODEL)

    async def test_owner_qq_freezes_the_authorized_gemini_25_pro_writer(self):
        from persona_runtime import main_reply
        await self._check_owner_qq_writer(main_reply.GEMINI_25_PRO,main_reply.GEMINI_25_PRO_MODEL)

    async def test_owner_qq_freezes_the_authorized_gemini_38_flash_writer(self):
        from persona_runtime import main_reply
        await self._check_owner_qq_writer(main_reply.GEMINI_38_FLASH,main_reply.GEMINI_38_FLASH_MODEL)

    async def _check_owner_qq_writer(self, selected_writer, expected_model):
        from hashlib import sha256
        from persona_runtime import main_reply
        from persona_runtime.config import atomic_json
        from persona_runtime.models import identifier
        from persona_runtime.qq_native_reply import FULL_LOCAL_FILE

        sid, binding = self.configure_owner_qq()
        atomic_json(self.paths.home / FULL_LOCAL_FILE, binding)
        cfg = self.config.load()
        mark = self.paths.home / 'private/direct-reply-06/registration.json'
        digest = sha256(b'{}').hexdigest()
        mark.with_name(digest + '.json').write_bytes(b'{}')
        atomic_json(mark, {'instance':cfg['instance_id'], 'format':'pcar-private-direct-06', 'sha256':digest})
        with patch.object(main_reply,'validate_assembly'):
            self.config.update({'main_reply':{'api_key':'881702', 'enabled':True,
                                'reviewed_bundle':digest, 'active':selected_writer}})
        state = session_privacy.status(self.store, self.config, self.pid, sid)
        session_privacy.update(self.store, self.config, self.pid, sid, True, state['revision'],
                               state['recipient_hash'], identifier(), session_privacy.PROTOCOL)
        payload = {'channel':'qq', 'persona_id':self.pid, 'session_id':sid, 'bot':'456', 'sender':'123',
                   'text':'707', 'request_id':identifier(), 'platform_message_id':identifier()}
        with self.assertRaisesRegex(RuntimeErrorBase, 'main_reply_session_authorization_required'):
            self.qq_ingress.accept(payload)
        state = session_privacy.status(self.store, self.config, self.pid, sid)['main_reply_writer']
        session_privacy.update_writer_consent(self.store, self.config, self.pid, sid, True,
                                              state['revision'], state['recipient_hash'])
        write = AsyncMock(return_value=('801',{}))
        with patch.object(self.providers,'bind_hydrogen_reply',return_value=write,create=True) as bind:
            self.qq_ingress.accept(payload)
            self.config.update({'main_reply':{'active':main_reply.DS}})
            self.qq_clock += 6
            self.qq_ingress.tick()
            await self.chat.wait()
        write.assert_awaited_once()
        result = self.qq_ingress.lookup('qq', payload['request_id'])
        with self.store.connection() as db:
            turn, contract = self.chat.private_reply._binding(db, result['turn_id'], 'main')
            self.assertTrue(contract['writer_consent']['enabled'])
            self.assertEqual(json.loads(turn['model_snapshot'])[main_reply.MARKER], bind.call_args.args[0])
        self.assertEqual(main_reply.resolve(self.config, self.config.load(), bind.call_args.args[0])['name'],
                         expected_model)
        self.assertEqual(self.sent, [])

    async def test_qq_does_not_project_temporary_search_pages(self):
        from persona_runtime.archive import encoded
        from persona_runtime.models import identifier

        with patch("persona_runtime.search_v2.official_json_post", side_effect=self.wire):
            source_turn = await self.completed()
        calls = self.sent.copy()
        sid = self.configure_native_qq()
        cfg = self.config.load()
        origin = {"bot": cfg["bot_qq"], "sender": cfg["owner_qq"]}
        consent = session_privacy.status(self.store, self.config, self.pid, sid)
        with self.store.connection() as db:
            self.assertEqual(len(persona_world.inspect_turn(db, cfg["instance_id"], self.pid, source_turn)), 0)
        with patch.object(self.chat, "_schedule"):
            tid = await self.submit_native_qq(sid)
        self.assertTrue(tid)
        base = {"instance": cfg["instance_id"], "consent": consent, "qq_origin": origin}
        with self.store.connection(write=True) as db:
            turn = dict(db.execute("SELECT * FROM turns WHERE id=?", (tid,)).fetchone())
            _, runtime = self.chat.private_reply._binding(db, tid, "main")
            self.assertTrue(runtime["knowledge_disabled"])
            self.assertEqual(semantic_knowledge.recall_rows(db, turn, runtime), [])
            db.execute("INSERT INTO private_reply_source_sets VALUES (?,?,?)",
                       (tid, encoded({"persona_world_version": persona_world.VERSION}), "offline-scope"))
            self.assertEqual(semantic_knowledge.recall_rows(db, turn, base),[])
            wrong = dict(base, qq_origin={"bot": "456", "sender": "789"})
            self.assertEqual(semantic_knowledge.recall_rows(db, turn, wrong), [])
        session_privacy.update(
            self.store, self.config, self.pid, sid, False, consent["revision"],
            consent["recipient_hash"], identifier(), session_privacy.PROTOCOL,
        )
        with self.store.connection() as db:
            self.assertEqual(semantic_knowledge.recall_rows(db, turn, base), [])
        self.assertEqual(self.sent, calls)

    async def test_partial_material_is_not_a_complete_brief(self):
        self.behavior='partial'
        with patch('persona_runtime.search_v2.official_json_post',side_effect=self.wire):
            first=await self.completed()
        with self.store.connection() as db:
            receipt=handoff(db,first)
            self.assertEqual((receipt['state'],receipt['stop_reason']),('partial','search_v2_model_length'))
            self.assertIsNone(read_brief(db,self.config,self.pid,self.sid,first))
            self.assertEqual(len(temporary_search.sources(self.store.paths.home,first)),1)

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
            with patch.object(temporary_search,'save_material',side_effect=RuntimeErrorBase('local_knowledge_storage_wait')):
                await self.continue_turn(tid)
            with self.store.connection() as db:
                self.assertIsNone(handoff(db,tid))
                self.assertFalse(db.execute('SELECT 1 FROM private_lookup_records WHERE turn_id=?',(tid,)).fetchone())
            old=self.ledgers[tid].summary()
            self.assertEqual(len(old),4)
            self.reopen()
            self.providers.external_search_candidate=None
            await self.continue_turn(tid)
            self.assertFalse(self.tools)
            self.assertEqual(len(self.sent),4)
            self.providers.external_search_candidate=self.choose_candidate
            # A bound turn cannot mistake an empty or missing receipt file for a fresh run.
            path=self.ledgers[tid].path
            parked=path.with_suffix('.saved.sqlite3')
            path.rename(parked)
            try:
                self.reopen()
                await self.continue_turn(tid)
                self.assertEqual(len(self.sent),4)
                with self.store.connection() as db:
                    self.assertIsNone(handoff(db,tid))
            finally:
                parked.rename(path)
            self.reopen()
            await self.continue_turn(tid)
            self.show(tid,'main')
        self.assertEqual(self.ledgers[tid].summary(),old)
        self.assertEqual(len(self.sent),4)
        with self.store.connection() as db:
            self.assertEqual(handoff(db,tid)['state'],'complete')

    async def test_correction_and_withdrawal_replace_recall_not_history(self):
        with patch('persona_runtime.search_v2.official_json_post',side_effect=self.wire):
            tid=await self.completed()
        with self.store.connection() as db:
            row=db.execute('SELECT sources_json FROM private_lookup_records WHERE turn_id=?',(tid,)).fetchone()
            sources=temporary_search.sources(self.store.paths.home,tid)
            history=db.execute('SELECT reply_event_id FROM turns WHERE id=?',(tid,)).fetchone()[0]
            raw_history=tuple(db.execute('SELECT * FROM events WHERE id=?',(history,)).fetchone())
        service=KnowledgeService(self.store)
        private_lookup.edit_source(service,self.pid,sources[1]['id'],'corrected',0,'801','701 714')
        with self.store.connection() as db:
            view=private_lookup.evidence(db,self.pid,self.sid,tid)
            names={(r['kind'],r.get('content') or r.get('summary')) for r in view['sources']}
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
        self.assertEqual(self.sent,['search'])

    async def test_existing_correction_does_not_certify_new_synthesis_of_old_bytes(self):
        KnowledgeService(self.store)._update('private.lookup.sources.'+self.pid+'.'+self.sid,
            {'801':{'state':'corrected','url':URL,'policy_revision':1,'replacement':'701 715'}},
            0,'802')
        with patch('persona_runtime.search_v2.official_json_post',side_effect=self.wire):
            tid=await self.completed()
        with self.store.connection() as db:
            self.assertIsNone(read_brief(db,self.config,self.pid,self.sid,tid))
            view=private_lookup.evidence(db,self.pid,self.sid,tid)
            self.assertEqual({r.get('content') or r.get('summary') for r in view['sources']},{'701 715'})

    async def test_identical_page_and_summary_do_not_collide_in_source_verification(self):
        self.behavior='same_bytes'
        with patch('persona_runtime.search_v2.official_json_post',side_effect=self.wire):
            tid=await self.completed()
        with self.store.connection() as db:
            data=temporary_search.sources(self.store.paths.home,tid)
            self.assertEqual({(row['kind'],row.get('content') or row.get('summary')) for row in data},
                             {('page_content',SUMMARY),('search_summary',SUMMARY)})
