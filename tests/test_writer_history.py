import asyncio
import json
import sqlite3
import unittest
from copy import deepcopy

from persona_runtime.dialogue.replies import reply_presentation
from persona_runtime.characters import role_authority
from persona_runtime.dialogue.replies import writer_history
from persona_runtime.persistence.archive import fingerprint
from persona_runtime.dialogue.message_origin import binding
from persona_runtime.foundation.models import RuntimeErrorBase,identifier,timestamp
from persona_runtime.dialogue.sessions.sessions import select
from persona_runtime.dialogue.turn_input import speaking_members
from tests import test_transcript as fixtures
from tests.m71_fixtures import seed_turn


class WriterHistoryTests(unittest.TestCase):
    setUp=fixtures.TranscriptTests.setUp

    def test_packet_rebuilds_messages_and_clocks_without_historical_decision_records(self):
        from persona_runtime.dialogue import quote_context
        with self.store.connection(write=True) as db:
            origin={'bot':'81','sender':'93'}
            sid=select(db,self.pid,'qq',origin=origin)
            for k,body in [('h','no_registered_role\n\n900'),('c','901')]:
                seed_turn(db,self.pid,sid,k,[body],day=timestamp(),channel='qq',bot='81',peer='93')
            def turn(k):
                return dict(db.execute('SELECT * FROM turns WHERE id=?',(k,)).fetchone())
            t=turn('c')
            current=speaking_members(db,t)[0]
            prior=speaking_members(db,turn('h'))[0]
            scope={'consent':{'enabled':True},'qq_origin':origin}
            historical=db.execute('SELECT recorded_at FROM chatlog.messages WHERE event_id=?',(prior['id'],)).fetchone()[0]
            stale=prior|{'role_binding_at_output':'other_registration','time':'2099-01-01','internal_receipt':'91',
                         'literal_line_labels':[{'label':'91'}],'message_times':[{'source':'91'}]}
            ref={'id':'event:'+prior['id'],'digest':fingerprint(prior['text'])}
            quotation={'message_id':ref['id'],'digest':ref['digest'],'quote':'900','start':len(prior['text'])-3,
                       'end':len(prior['text']),'role':'user','message_origin':prior['message_origin'],
                       'role_binding_at_output':'no_registered_role'}
            packet={'current':[current],'targets':[stale],'dialogue':[stale],'evidence':[stale,{'role':'character','text':'905'}],
                    '_accepted_quote_window':{'input_event_id':current['id'],'anchor':stale,'before':[],'after':[],'latest':[]},
                    'research':{'transcript_memory':[{'items':[quotation]}]}}
            def deny(action,table,col,database,view):
                if action==sqlite3.SQLITE_READ and database=='main' and table in (
                        'private_reply_source_sets','private_reply_attempts','events','raw_events','context_uses','ingress_receipts'):
                    return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK
            db.set_authorizer(deny)
            try:
                refs=writer_history.bind(db,t,scope,packet)
                material=writer_history.materialize(packet,refs)
            finally:
                db.set_authorizer(None)
            for row in (material['targets'][0],material['dialogue'][0],material['evidence'][0],material['_accepted_quote_window']['anchor']):
                self.assertEqual((row['id'],row['text'],row['time'],row['message_origin']),
                                 (prior['id'],prior['text'],historical,prior['message_origin']))
                self.assertNotIn('role_binding_at_output',row)
                self.assertNotIn('internal_receipt',row)
                self.assertNotIn('literal_line_labels',row)
                self.assertNotEqual(row['message_times'],stale['message_times'])
            item=material['research']['transcript_memory'][0]['items'][0]
            self.assertEqual(item, {k:v for k,v in quotation.items() if k!='role_binding_at_output'})
            self.assertEqual(material['evidence'][1],{'role':'character','text':'905'})
            self.assertNotIn('role_binding_at_output',quote_context.projection(stale))
            self.assertIn('role_binding_at_output',stale)
            role=role_authority.Projection('1','2','3',layout='current_last')
            public={k:v for k,v in packet.items() if not k.startswith('_')}
            wire=reply_presentation.messages(public,role,refs)
            displayed=json.loads(wire[1]['content'])['dialogue'][0]
            self.assertEqual(displayed,material['dialogue'][0])
            with self.assertRaisesRegex(RuntimeErrorBase,'source_changed'):
                writer_history.materialize(packet|{'dialogue':[stale|{'text':'909'}]},refs)

    def test_cross_session_recall_requires_both_read_access_and_the_authorized_citation(self):
        with self.store.connection(write=True) as db:
            seed_turn(db,self.pid,self.sid,'old',['811'],day=timestamp())
        row=self.sessions.current(self.pid)
        self.sessions.seal(self.sid,self.pid,row['revision'],identifier())
        self.api.authorize_history(self.pid,self.sid,True)
        with self.store.connection(write=True) as db:
            sid=select(db,self.pid,'desktop')
            seed_turn(db,self.pid,sid,'now',['812'],day=timestamp())
            t=dict(db.execute("SELECT * FROM turns WHERE id='now'").fetchone())
            current=speaking_members(db,t)[0]
            prior=speaking_members(db,dict(db.execute("SELECT * FROM turns WHERE id='old'").fetchone()))[0]
            quote={'message_id':'event:'+prior['id'],'role':'user','start':0,'end':3,'quote':'811',
                   'digest':fingerprint('811'),'message_origin':prior['message_origin']}
            p={'current':[current],'research':{'transcript_memory':[{'items':[quote]}]}}
            b={'consent':{'enabled':True}};approved={(quote['message_id'],quote['digest'])}
            with self.assertRaisesRegex(RuntimeErrorBase,'source_changed'):writer_history.bind(db,t,b,p)
            refs=writer_history.bind(db,t,b,p,authorized_recall=approved)
            self.assertEqual(writer_history.materialize(p,refs)['research'],p['research'])
            with self.assertRaisesRegex(RuntimeErrorBase,'source_changed'):
                writer_history.bind(db,t,b,p|{'dialogue':[prior]},authorized_recall=approved)
        self.api.authorize_history(self.pid,self.sid,False)
        with self.store.connection() as db,self.assertRaisesRegex(RuntimeErrorBase,'source_changed'):
            writer_history.bind(db,t,b,p,authorized_recall=approved)

    def test_signed_writer_refuses_unbound_material_before_transport(self):
        from persona_runtime.ordinary_providers import ReviewedPrivateChatProviders
        packet={'_reviewed_role':role_authority.Projection('01','02','03'),'phase':'main','dialogue':[]}
        with self.assertRaisesRegex(RuntimeErrorBase,'writer_history_binding_required'):
            asyncio.run(ReviewedPrivateChatProviders._reply(None,None,None,packet))

    def test_binding_rejects_foreign_window_future_withdrawal_and_forged_role(self):
        with self.store.connection(write=True) as db:
            p={'bot':'81','sender':'93'}
            sid=select(db,self.pid,'qq',origin=p)
            other=select(db,self.pid,'qq',origin={'bot':'81','sender':'94'})
            for name,body,session,peer in [('h','123',sid,'93'),('k','123',other,'94'),('c','456',sid,'93'),('l','789',sid,'93')]:
                seed_turn(db,self.pid,session,name,[body],day=timestamp(),channel='qq',bot='81',peer=peer)
            def turn(k):return dict(db.execute('SELECT * FROM turns WHERE id=?',(k,)).fetchone())
            def member(k):return speaking_members(db,turn(k))[0]
            current=member('c'); history=member('h')
            base={'consent':{'enabled':True},'qq_origin':p}
            packet={'current':[current],'targets':[current],'dialogue':[history]}
            pinned=writer_history.bind(db,turn('c'),base,packet)
            role=role_authority.Projection('1','2','3',layout='conversation_history')
            old=deepcopy(packet)
            wire=reply_presentation.messages(packet,role,pinned)
            self.assertEqual(wire[2:],[{'role':'user','content':'123'},{'role':'user','content':'456'}])
            self.assertEqual(json.loads(wire[1]['content'])['dialogue'][0]['history_message'],1)
            self.assertEqual(packet,old)
            for invalid in (member('k'),member('l'),history|{'role':'assistant'},history|{'text':'12'},
                            history|{'message_origin':current['message_origin']|{'timestamp':None}}):
                with self.assertRaisesRegex(RuntimeErrorBase,'source_changed'):
                    writer_history.bind(db,turn('c'),base,packet|{'dialogue':[invalid]})
            db.execute('INSERT INTO chatlog.withdrawals VALUES(?,?)',(history['id'],timestamp()))
            with self.assertRaisesRegex(RuntimeErrorBase,'source_changed'):
                writer_history.bind(db,turn('c'),base,packet)

    def test_projection_preserves_native_role_unique_message_order_and_partial_evidence(self):
        key={'persona_id':'1','channel':'qq','bot':'20','peer':'30'}
        def original(eid,role,seq,body):
            when='2026-12-01T00:00:00+00:00'
            return {'id':'event:'+eid,'text':body,'role':role,'digest':fingerprint(body),'seq':seq,'recorded_at':when,
                    'message_origin':binding(key,role,('event_recorded',when))}
        user=original('1','user',11,'101\n\n102');actor=original('2','persona',12,'201\n\n202')
        repeat=original('3','persona',13,'201\n\n202')
        def entry(row):
            return {'id':row['id'][6:],'role':'assistant' if row['role']=='persona' else 'user',
                    'text':row['text'],'message_origin':row['message_origin']}
        def citation(row,left,right):
            return {'message_id':row['id'],'role':row['role'],'quote':row['text'][left:right],'start':left,'end':right,
                    'digest':row['digest'],'message_origin':row['message_origin']}
        pinned={s['id'][6:]:{'source':s,'current':None,'ranges':{(0,len(s['text']))}} for s in (user,actor,repeat)}
        pinned['2']['ranges'].add((0,3))
        data={'dialogue':[entry(repeat),entry(user)],'evidence':[entry(actor),{'role':'memory','text':'900'}],
              'research':{'transcript_memory':[{'items':[citation(actor,0,8),citation(actor,0,3)]}]}}
        material,history=writer_history.project(data,pinned)
        self.assertEqual(history,[{'role':'user','content':user['text']},{'role':'assistant','content':actor['text']},
                                  {'role':'assistant','content':repeat['text']}])
        self.assertEqual([r['history_message'] for r in material['dialogue']],[3,1])
        self.assertEqual(material['evidence'][0]['history_message'],2)
        whole,part=material['research']['transcript_memory'][0]['items']
        self.assertEqual(whole['history_message'],2)
        self.assertNotIn('quote',whole)
        self.assertEqual(part,citation(actor,0,3))
        self.assertEqual(material['evidence'][1],data['evidence'][1])
        # Removing earlier messages to meet a budget cannot emit them through an old pin.
        pruned,history=writer_history.project({'dialogue':[entry(repeat)]},pinned)
        self.assertEqual(len(history),1)
        self.assertEqual(pruned['dialogue'][0]['history_message'],1)
        with self.assertRaisesRegex(RuntimeErrorBase,'source_changed'):
            writer_history.project({'research':{'transcript_memory':[{'items':[citation(actor,1,3)]}]}},pinned)
        role=role_authority.Projection('1','2','3',layout='current_last')
        packet={'current':[entry(user)],'targets':[entry(user)],'dialogue':[entry(actor)]}
        wire=reply_presentation.messages(packet,role)
        self.assertEqual(len(wire),3)
        self.assertEqual(json.loads(wire[1]['content'])['dialogue'],[entry(actor)])
