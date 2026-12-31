"""Exercise source-addressed decisions through ordinary private intake, readback and restart."""
import json
import unittest
from unittest.mock import patch

from persona_runtime.characters.disposition import decision_sources
from persona_runtime.dialogue.sessions import session_privacy
from persona_runtime.retrieval import source_plan, three_way_route as route, single_retrieval
from persona_runtime.persistence.archive import fingerprint
from persona_runtime.foundation.config import atomic_json
from persona_runtime.retrieval.knowledge_routing import configured_model
from persona_runtime.foundation.models import RuntimeErrorBase
from tests import test_search_v2_knowledge as fixtures


class EvidenceBudgetTests(unittest.TestCase):
    def test_literal_parent_is_one_earlier_readable_message_in_the_same_session(self):
        from persona_runtime.dialogue.message_window import quoted_parents
        def original(seq,body,session='1'):
            return {'seq':seq,'id':'event:'+str(seq),'event_id':str(seq),'text':body,'session_id':session,
                    'digest':fingerprint(body),'recorded_at':'2026-12-01T09:00:00+08:00'}
        prior=original(1,'1256');child=original(3,'“25”')
        history=[prior,original(2,'325','2'),child,original(4,'25')]
        pins=quoted_parents(history,['3'])
        self.assertEqual(pins,[{'quoted_by':['event:3',child['digest'],1,3],'source':['event:1',prior['digest'],1,3]}])
        self.assertFalse(quoted_parents(history,['1','3']))
        self.assertFalse(quoted_parents(history+[original(2,'25')],['3']))
        self.assertFalse(quoted_parents([original(1,'2525'),child],['3']))
        self.assertFalse(quoted_parents([prior,original(3,'25')],['3']))

    def test_disconnected_evidence_can_fill_a_spare_slot_without_changing_the_route(self):
        state={'units':[{'id':'s1','message':1}]}
        groups=[{'turn':'1','previous':None},{'turn':'3','previous':'2'},{'turn':'4','previous':'3'},
                {'turn':'6','previous':'5'}]
        picks=[{'record':r,'unit':'s1','weight':weight,'support':{'s1':weight}}
               for r,weight in [('r1',.4),('r2',.8),('r3',.7)]]
        effective,sets=decision_sources.resolve_sources(state,groups,['memory'],['answer'],picks,{})
        self.assertEqual(effective,['memory'])
        self.assertEqual(sets[0]['records'],['r2','r3','r1'])
        _,frozen=decision_sources.resolve_sources(state,groups,['memory'],['answer'],picks,{},fill_spare_slots=False)
        self.assertEqual(frozen[0]['records'],['r2','r3'])
        self.assertNotIn('r4',sets[0]['records'])
        # A disconnected suggestion for a prior direct answer still needs its reciprocal pointer.
        _,direct=decision_sources.resolve_sources(state,groups,['none'],['answer'],picks,{})
        self.assertEqual(direct[0]['records'],['r2','r3'])
        self.assertFalse(decision_sources.resolve_sources(state,groups,['web'],['answer'],picks,{})[1])


class SourcePlanFlow(unittest.IsolatedAsyncioTestCase):
    reopen=fixtures.KnowledgeFlow.reopen
    consent=fixtures.KnowledgeFlow.consent
    grant=fixtures.KnowledgeFlow.grant
    submit=fixtures.KnowledgeFlow.submit
    paint=fixtures.KnowledgeFlow.paint
    show=fixtures.KnowledgeFlow.show
    continue_turn=fixtures.KnowledgeFlow.continue_turn
    choose_candidate=fixtures.KnowledgeFlow.choose_candidate

    def setUp(self):
        fixtures.KnowledgeFlow.setUp(self)
        path=self.paths.home/'private/knowledge-router/config.json'
        atomic_json(path,json.loads(path.read_bytes())|{'name':'jev-1.14.0','base_url':'https://api.typesafe.ai/v1'})
        self.consent(True)
        self.grant()
        cfg=self.config.load()
        model=configured_model(self.paths)
        with self.store.connection() as db:
            self.scope={'instance':cfg['instance_id'],'persona':self.pid,'session':self.sid,'phase':'main',
                'consent':session_privacy.current(db,self.config,cfg,self.pid,self.sid,session_privacy.recipients(self.config,cfg))}
        scope=[self.scope[k] for k in ('instance','persona','session')]
        prior={'version':route.VERSION,'scope':scope,'recipient':session_privacy.destination(self.config,model),
            'preset':{'instructions':'01','criteria':{'web':'02','memory':'03','none':'04'}},'requests':['0'*64]}
        path=route.registration_path(self.config,self.scope);path.parent.mkdir(parents=True)
        atomic_json(path,{'spec':prior,'reviewed_digest':fingerprint(prior)})
        spec={'version':decision_sources.VERSION,'scope':scope,'model':model['name'],'recipient':prior['recipient'],
              'prior':fingerprint(prior),'source':{'instructions':'11','omit':'12','target':'13'},
              'pointer':{'instructions':'21','current':'22','missing':'23','record':'24'},
              'operation':{'instructions':'31','criteria':{'answer':'32','act':'33','express':'34'}}}
        self.marker=path.with_name('source-plan.json')
        self.record={'spec':spec,'digest':fingerprint(spec)}
        atomic_json(self.marker,self.record)
        self.providers.three_way_retrieval=True
        self.providers.connections={}
        self.wires=[]
        self.choices={'01':{'s1':'none'},'31':{'s1':'express'},'11':{},'21':{}}
        async def complete(wire,**kwargs):
            self.wires.append(wire)
            answers={}
            for key,obj in wire['questions'].items():
                group=obj['instructions'].split()[0]
                outcome=self.choices[group]
                if isinstance(outcome,Exception):
                    raise outcome
                winner=outcome.get(key,'omit')
                answers[key]={'type':'choice','choice':winner,'probabilities':{k:float(k==winner) for k in obj['criteria']}}
            return 200,json.dumps({'model':wire['model'],'answers':answers})
        from types import SimpleNamespace
        self.providers.jev_factory=lambda _:SimpleNamespace(complete=complete)

    def context(self,db,tid):
        turn=dict(db.execute('SELECT * FROM turns WHERE id=?',(tid,)).fetchone())
        return turn,self.scope|{'turn':tid,'revision':turn['execution_revision']}

    async def test_recent_history_uses_first_intake_even_after_a_previous_answer_arrives(self):
        from datetime import datetime, timedelta
        from persona_runtime.dialogue.replies import ordinary_materials, writer_history
        from persona_runtime.persistence.transcript import intake_boundary, read_messages
        from persona_runtime.dialogue.turn_input import speaking_members
        from tests.m71_fixtures import seed_turn

        previous = await self.submit('811')
        self.show(previous,'main')
        with self.store.connection(write=True) as db:
            first, answer = read_messages(db,self.pid,self.sid,turn_id=previous)['messages']
            entered = datetime.fromisoformat(first['recorded_at'])
            published = datetime.fromisoformat(answer['recorded_at'])
            overlap = entered + (published-entered)/2
            self.assertLess(entered,overlap)
            self.assertLess(overlap,published)
            waiting, = seed_turn(db,self.pid,self.sid,'waiting',['812'],normalized=True,
                                 day=(overlap-timedelta(microseconds=1)).isoformat(),status='queued')
            current_ids = seed_turn(db,self.pid,self.sid,'overlap',['813','814'],normalized=True,
                                    day=overlap.isoformat(),status='queued')
            turn, base = self.context(db,'overlap')
            boundary = intake_boundary(db,turn,list(reversed(current_ids)))
            self.assertEqual(boundary['event_id'],current_ids[0])
            groups, rows = ordinary_materials._recent_dialogue(db,turn,{},True,boundary,None)
            self.assertEqual(groups,['waiting',previous])
            self.assertEqual([r['event_id'] for r in rows],[first['event_id'],waiting])
            members = speaking_members(db,turn)
            packet = {'current':members,'dialogue':[ordinary_materials._dialogue_item(r) for r in rows]}
            refs = writer_history.bind(db,turn,base,packet)
            self.assertNotIn(answer['event_id'],refs)
            packet['dialogue'].append(ordinary_materials._dialogue_item(answer))
            with self.assertRaisesRegex(RuntimeErrorBase,'writer_history_source_changed'):
                writer_history.bind(db,turn,base,packet)

            following, = seed_turn(db,self.pid,self.sid,'after',['815'],normalized=True,
                                   day=(published+timedelta(microseconds=1)).isoformat())
            later, _ = self.context(db,'after')
            end = intake_boundary(db,later,[following])
            _, visible = ordinary_materials._recent_dialogue(db,later,{},True,end,None)
            self.assertEqual([r['event_id'] for r in visible],
                             [first['event_id'],waiting,*current_ids,answer['event_id']])

    async def test_whole_records_no_duplicate_decisions_and_withdrawal(self):
        tid1=await self.submit('811')
        self.show(tid1,'main')
        self.choices['01']={'s1':'memory'}
        self.choices['31']={'s1':'answer'}
        self.choices['11']={'r1':'s1'}
        tid=await self.submit('812')
        self.show(tid,'main')
        packet=self.providers.bodies[-1][1]
        record,=packet['research']['transcript_memory']
        self.assertEqual([(x['role'],x['quote']) for x in record['items']],[('user','811'),('persona',self.providers.body)])
        lookup=[w for w in self.wires if 'records' in w['state']]
        self.assertEqual(len(lookup),1)
        self.assertEqual(set(lookup[0]['state']['records']),{'r1'})
        self.assertFalse(self.sent or self.requests)
        with self.store.connection() as db:
            turn,base=self.context(db,tid)
            plan=single_retrieval.saved(db,tid,'routing')
            refs=single_retrieval.saved(db,tid,'memory')
            self.assertEqual(route.checked(db,turn,base),plan['tasks'])
            self.assertEqual(route.memory_material(db,self.config,turn,base,refs),[record])
            with self.assertRaisesRegex(RuntimeErrorBase,'binding_changed'):
                source_plan.compose(db,turn,base,'919')
            with self.assertRaisesRegex(RuntimeErrorBase,'scope|binding'):
                route.checked(db,turn,base|{'consent':dict(base['consent'],revision=999)})
        from persona_runtime.persistence.transcript import TranscriptService
        TranscriptService(self.store).clear(self.pid,self.sid,0)
        with self.store.connection() as db,self.assertRaisesRegex(RuntimeErrorBase,'generation_changed'):
            route.memory_material(db,self.config,turn,base,refs)

    async def test_public_projection_and_no_private_source_on_egress(self):
        self.show(await self.submit('821-821-821'),'main')
        self.choices.update({'01':{'s1':'memory','s2':'web','s3':'none'},
            '31':{'s1':'answer','s2':'answer','s3':'act'},'11':{'r1':'s1'}})
        packets=[]
        async def receive(stage,packet,*args,**kwargs):
            packets.append(packet)
            return await fixtures.KnowledgeFlow.wire(self,stage,packet,*args,**kwargs)
        with patch('persona_runtime.retrieval.web.search_v2.official_json_post',side_effect=receive):
            tid=await self.submit('822-822-822，701，823-823-823')
            self.show(tid,'search_notice')
            self.reopen()
            await self.continue_turn(tid)
            self.show(tid,'main')
        with self.store.connection() as db:
            self.assertEqual([x['text'] for x in single_retrieval.saved(db,tid,'input')['packet']['current']],['701'])
            plan=single_retrieval.saved(db,tid,'routing')
            self.assertEqual([r['route'] for r in plan['tasks']],['memory','web','none'])
        self.assertIn('search',self.sent)
        for text in ('821-821-821','822-822-822','823-823-823'):
            self.assertNotIn(text,json.dumps(packets))

    async def test_unknown_private_decision_survives_restart_without_search(self):
        from persona_runtime.dialogue.chat import ModelError
        from persona_runtime.dialogue.replies.ordinary_reply import unconfirmed_dispatch
        self.choices['31']=ModelError('jev_transport_unconfirmed',diagnostics={'request_headers_sent':True})
        tid=await self.submit('831')
        count=len(self.wires)
        self.reopen()
        await self.continue_turn(tid)
        self.assertEqual(count,len(self.wires))
        self.assertFalse(self.sent or self.requests)
        with self.store.connection() as db:
            self.assertTrue(unconfirmed_dispatch(db,tid))
            self.assertIsNone(single_retrieval.saved(db,tid,'routing'))

    def test_misaligned_scope_account_or_preset_rejects_registration(self):
        self.assertEqual(source_plan.registration(self.config,self.scope)[0],self.record)
        for change in ({'recipient':{}},{'prior':'0'*64},{'scope':['1','2','3']},{'operation':{'instructions':'1','criteria':{}}}):
            spec=self.record['spec']|change
            atomic_json(self.marker,{'spec':spec,'digest':fingerprint(spec)})
            with self.assertRaisesRegex(RuntimeErrorBase,'registration_changed'):
                source_plan.registration(self.config,self.scope)
