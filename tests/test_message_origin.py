import unittest
from datetime import datetime

from persona_runtime.dialogue import message_origin
from persona_runtime.retrieval import three_way_route
from persona_runtime.dialogue.history_context import origin_block
from persona_runtime.foundation.models import RuntimeErrorBase,timestamp
from persona_runtime.dialogue.sessions.sessions import select
from persona_runtime.persistence.transcript import read_messages
from persona_runtime.dialogue.turn_input import speaking_members
from tests import test_transcript as fixtures
from tests.m71_fixtures import seed_turn


class MessageOriginTests(unittest.TestCase):
    setUp=fixtures.TranscriptTests.setUp

    def test_actual_sender_and_platform_clock_survive_batch_and_splitting(self):
        when='2026-11-30T23:00:01+00:00'
        with self.store.connection(write=True) as db:
            group={'bot':'186','sender':'203'}
            sid=select(db,self.pid,'qq',origin=group)
            seed_turn(db,self.pid,sid,'m',['171，172','181'],day=when,channel='qq',bot='186',peer='203')
            # seed_turn uses raw events independently for the two source messages.
            db.execute("UPDATE raw_events SET platform_time=? WHERE event_id=?",('1796079600','m-e1'))
            turn=dict(db.execute("SELECT * FROM turns WHERE id='m'").fetchone())
            events=speaking_members(db,turn)
            for row in events:
                self.assertEqual(row['message_origin']['role'],'user')
                self.assertTrue(row['message_origin']['sender'])
            first=events[0]['message_origin']
            self.assertEqual(first['sender'],events[1]['message_origin']['sender'])
            self.assertEqual(first['time_source'],'platform')
            self.assertEqual(first['timestamp'],message_origin.source_time('1796079600'))
            self.assertNotEqual(first['timestamp'],events[1]['message_origin']['timestamp'])
            self.assertRegex(first['sender'],r'^user\.[0-9a-f]{24}$')
            state=three_way_route.inputs(events)
            self.assertEqual([u['message_origin'] for u in state['units']],[first,first,events[1]['message_origin']])
            self.assertEqual(state['current'][0]['text'],'171，172')
            wrong=dict(events[0],role='persona')
            with self.assertRaisesRegex(RuntimeErrorBase,'role_invalid'):
                three_way_route.inputs([wrong])
            own=read_messages(db,self.pid,sid,'qq','186','203',turn_id='m')['messages']
            self.assertEqual(own[0]['message_origin'],first)
            for item in own:
                self.assertTrue(message_origin.valid(item['message_origin'],item['role']))
            other_id=select(db,self.pid,'qq',origin={'bot':'186','sender':'299'})
            seed_turn(db,self.pid,other_id,'n',['171，172'],day=when,channel='qq',bot='186',peer='299')
            seen=message_origin.event_origins(db,['m-e1','n-e1'])
            self.assertNotEqual(seen['m-e1']['sender'],seen['n-e1']['sender'])
            self.assertFalse(read_messages(db,self.pid,other_id,'qq','186','299',message_id='event:m-e1')['messages'])

    def test_clock_precision_and_unknown_sources(self):
        from datetime import timezone
        t=message_origin.source_time('1700000000123')
        self.assertEqual(datetime.fromisoformat(t).astimezone(timezone.utc).microsecond,123000)
        for raw in ('yesterday','2026-11-30','2026-11-30T12:11:10',None):
            self.assertIsNone(message_origin.source_time(raw))
        entry=message_origin.spoken({'role':'assistant','text':'123'})
        self.assertEqual(entry['message_origin'],{'role':'persona','sender':None,'timestamp':None,'time_source':'unknown'})
        self.assertFalse(message_origin.valid({'role':'user'},'user'))
        with self.assertRaisesRegex(RuntimeErrorBase,'source_changed'):
            message_origin.spoken({'role':'user','text':'123','message_origin':entry['message_origin']})

    def test_recall_keeps_the_archived_clock_when_operational_metadata_changes(self):
        from persona_runtime.persistence.archive import scope
        from persona_runtime.memory.memory_recall import MemoryRecall
        api=MemoryRecall(self.store)
        with self.store.connection(write=True) as db:
            args={'persona_id':self.pid,'session_id':self.sid,'channel':'desktop'}
            seed_turn(db,self.pid,self.sid,'a',['501'],day=timestamp(),normalized=True)
            seed_turn(db,self.pid,self.sid,'b',['502'],day=timestamp(),normalized=True)
        prepared=api.prepare(question_id='event:b-e1',**args)
        src=next(r for r in prepared['packet']['candidates'] if r['id']=='event:a-e1')
        selected={'version':1,'state':'found','items':[{'message_id':src['id'],'quote':'501'}]}
        result=api.resolve(prepared['receipt'],selected,**args)
        self.assertEqual(result['items'][0]['message_origin'],src['message_origin'])
        with self.store.connection(write=True) as db:
            same=api.read_result(db,prepared['receipt'],scope(self.pid,'desktop'),self.sid,'local')
            self.assertEqual(same,result)
            db.execute("UPDATE ingress_receipts SET received_at='2026-11-30T03:59:55+00:00' WHERE event_id='a-e1'")
            self.assertEqual(api.read_result(db,prepared['receipt'],scope(self.pid,'desktop'),self.sid,'local'),result)
            import sqlite3
            with self.assertRaisesRegex(sqlite3.IntegrityError,'immutable'):
                db.execute("UPDATE chatlog.messages SET origin_json='{}' WHERE event_id='a-e1'")

    def test_native_history_indices_follow_whole_messages_and_individual_batch_members(self):
        import json
        sources={k:{'sender':k} for k in ('01','02','03','04','05','06')}
        ids=lambda *ns:[{'id':n} for n in ns]
        historical={'group':{'members':ids('01','02'),'replies':ids('03','04')}}
        block=origin_block([historical],ids('05','06'),None,sources)
        self.assertEqual(json.loads(block.content)['message_origins'],{
            'history':[{'message_index':1,'members':[sources['01'],sources['02']]},
                       {'message_index':2,'members':[sources['03']]},{'message_index':3,'members':[sources['04']]}],
            'current':[sources['05'],sources['06']]})

    def test_each_local_encoder_chunk_has_its_own_sender_and_original_clock(self):
        import json
        from types import SimpleNamespace
        from persona_runtime.characters.character_embedding import CharacterEmbeddingProvider
        seen=[]
        encoder=SimpleNamespace(chunks=lambda s:[{'text':s[:1],'start':0,'end':1},{'text':s[1:],'start':1,'end':len(s)}],
                                embed_documents=lambda data:seen.extend(data))
        at='2026-12-01T06:05:00Z'
        scope={'persona_id':'p','channel':'qq','bot':'176','peer':'209'}
        inputs=[{'text':'313','message_origin':message_origin.binding(scope,role,('event_recorded',at))}
                for role in ('user','persona')]
        parts,_=CharacterEmbeddingProvider.embed_query(encoder,inputs)
        self.assertEqual([p['member_index'] for p in parts],[0,0,1,1])
        for part,wire in zip(parts,seen,strict=True):
            prefix,body=wire.split('\n',1)
            self.assertEqual(json.loads(prefix),inputs[part['member_index']]['message_origin'])
            self.assertEqual(body,inputs[part['member_index']]['text'][part['start']:part['end']])
