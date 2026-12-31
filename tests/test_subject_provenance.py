"""Publication and readback of the existing specialist's subject declarations in an isolated QQ scope."""
import json
import unittest
from types import SimpleNamespace

from persona_runtime.memory import automatic_memory_output, memory_evidence
from persona_runtime.persistence.archive import binding,encoded,scope
from persona_runtime.memory.automatic_memory import AutomaticMemory
from persona_runtime.dialogue.context_builders import summary_usable
from persona_runtime.imports.import_memory_scope import source_group
from persona_runtime.foundation.models import LOCAL_USER_ID,timestamp
from persona_runtime.dialogue.sessions.sessions import select
from persona_runtime.persistence.storage import Store
from persona_runtime.persistence.transcript import read_messages
from tests import test_transcript as fixtures
from tests.m71_fixtures import seed_turn


class SubjectPublicationTests(unittest.TestCase):
    setUp=fixtures.TranscriptTests.setUp

    def publish_batch(self):
        with self.store.connection(write=True) as db:
            origin={'bot':'701','sender':'702'}
            sid=select(db,self.pid,'qq',origin=origin)
            selected=scope(self.pid,'qq',origin['bot'],origin['sender'])
            day=timestamp()
            events=[];locators={};bindings=[];times={}
            for tid,body in [('s1','🦊01234341'),('s2','56778')]:
                seed_turn(db,self.pid,sid,tid,[body],day=day,channel='qq',bot='701',peer='702')
                turn=dict(db.execute('SELECT rowid ordinal,* FROM turns WHERE id=?',(tid,)).fetchone())
                group=source_group(db,selected,turn)
                self.assertEqual(group['status'],'found')
                batch,refs=memory_evidence.extraction_turn(db,selected,sid,turn)
                events.extend(batch);locators.update(refs)
                bindings.append({'turn_id':tid,'binding':binding(group)})
                times[tid]=group['recorded_at']
            info={'stage':'extract','purpose':'extract','batch_id':'b1','previous_fragment':None,
                  'specialist':{'sources':locators,'system':'801'}}
            payload={'scope':selected,'persona_id':self.pid,'session_id':sid,'events':events,
                     'bindings':bindings,'recorded_times':times,
                     'automatic_memory':info}
            db.execute("""INSERT INTO organization_tasks
                (id,request_id,persona_id,user_id,session_id,channel,mode,fingerprint,payload_json,model_snapshot,status,created_at,updated_at)
                VALUES('task1','req1',?,?,?,'qq','both','802',?,'{}','completed',?,?)""",
                (self.pid,LOCAL_USER_ID,sid,encoded(payload),day,day))
            db.execute("""INSERT INTO memory_batches
                (id,persona_id,user_id,session_id,scope_json,work_key,purpose,state,extract_task_id,data_json,created_at,updated_at)
                VALUES('b1',?,?,?,?,'803','extract','extracting','task1',?, ?,?)""",
                (self.pid,LOCAL_USER_ID,sid,encoded(selected),encoded({'payload':payload}),day,day))
            def fact(eid,quote,kind,subject):
                return {'category':'user_fact','message_id':'event:'+eid,'quote':quote,'subject_type':kind,'subject_quote':subject}
            output={'version':1,'facts':[fact('s1-e1','123434','mentioned','34'),fact('s1-e1','0123','uncertain',''),
                                         fact('s1-e1','234','mentioned','3'),fact('s2-e1','567','speaker','5')],
                    'moments':[{'message_id':'event:s1-e1','quote':'4341'}]}
            proposed=automatic_memory_output.parse(payload,encoded(output))
            actor=AutomaticMemory(SimpleNamespace(store=self.store,model=lambda:{}))
            task={'id':'task1'}
            actor.published(db,task,payload,proposed)
            actor.published(db,task,payload,proposed)
            self.assertEqual(db.execute('SELECT count(*) FROM memory_facts').fetchone()[0],1)
            self.assertEqual(db.execute('SELECT count(*) FROM memory_fragments').fetchone()[0],1)
            self.assertEqual(db.execute("SELECT count(*) FROM summaries WHERE status='active'").fetchone()[0],1)
            self.assertFalse(db.execute('PRAGMA foreign_key_check').fetchall())
        return turn,sid,selected

    def test_subjects_survive_restart_without_promoting_descriptions_to_facts(self):
        turn,sid,selected=self.publish_batch()
        reopened=Store(self.paths)
        with reopened.connection() as db:
            summary=dict(db.execute("SELECT * FROM summaries WHERE status='active'").fetchone())
            fact=db.execute('SELECT * FROM memory_facts').fetchone()
            fragment=json.loads(db.execute("SELECT data_json FROM memory_fragments WHERE state='active'").fetchone()[0])
            self.assertTrue(memory_evidence.fact_visible(db,fact,selected,sid))
            self.assertTrue(summary_usable(db,turn,summary))
            self.assertEqual(sorted(x['attribution']['subject_type'] for x in fragment['items'] if 'attribution' in x),
                             ['mentioned','mentioned','uncertain'])
            view=json.loads(summary['items_json'])
            self.assertEqual({x['text'] for x in view},{'123434','0123','234','4341'})
            self.assertTrue(all(set(x)=={'text','sources'} for x in view))
            self.assertTrue(all(set(s)=={'event_id','quote'} for x in view for s in x['sources']))
            source,=json.loads(summary['source_refs_json'])
            by_quote={x['declared_subject']['subject_quote']:x for x in source['subject_citations']}
            self.assertEqual(by_quote['34']['declared_subject'],{'subject_type':'mentioned','subject_quote':'34','location':'multiple','span':None})
            self.assertEqual(by_quote['']['declared_subject'],{'subject_type':'uncertain','subject_quote':'','location':'unstated','span':None})
            self.assertEqual(by_quote['3']['declared_subject']['span'],[4,5])
            self.assertTrue(all(x['speaker_role']=='user' and x['session_id']==sid and x['turn_id']=='s1'
                                for x in source['subject_citations']))
            src,=read_messages(db,self.pid,sid,'qq','701','702',message_id='event:s1-e1')['messages']
            for loc in source['subject_citations']:
                self.assertTrue(memory_evidence.citation_matches(src,loc))
                self.assertFalse(memory_evidence.citation_matches(src,dict(loc,turn_id='804')))
            self.assertEqual(json.loads(fact['data_json'])['transcript_sources'][0]['declared_subject']['span'],[0,1])
            old_ref={k:v for k,v in source.items() if k!='subject_citations'}
            self.assertTrue(summary_usable(db,turn,summary|{'source_refs_json':encoded([old_ref])}))

    def test_tamper_withdrawal_clear_and_other_window(self):
        turn,sid,selected=self.publish_batch()
        with self.store.connection(write=True) as db:
            summary=dict(db.execute('SELECT * FROM summaries WHERE status=?',('active',)).fetchone())
            refs=json.loads(summary['source_refs_json'])
            cited=next(x for x in refs[0]['subject_citations'] if x['declared_subject']['location']=='unique')
            cited['declared_subject']['span']=[0,1]
            self.assertFalse(summary_usable(db,turn,summary|{'source_refs_json':encoded(refs)}))
            other=select(db,self.pid,'qq',origin={'bot':'701','sender':'703'})
            foreign={'persona_id':self.pid,'session_id':other,'channel':'qq','input_batch_id':None,
                     'origin_json':encoded({'bot':'701','sender':'703'})}
            self.assertFalse(summary_usable(db,foreign,summary))
            db.execute('INSERT INTO chatlog.withdrawals VALUES(?,?)',('s1-e1',timestamp()))
            self.assertFalse(summary_usable(db,turn,summary))
            fact=db.execute('SELECT * FROM memory_facts').fetchone()
            self.assertTrue(memory_evidence.fact_visible(db,fact,selected,sid))
        self.api.clear(self.pid,sid,0,'qq','701','702')
        with self.store.connection() as db:
            self.assertFalse(memory_evidence.fact_visible(db,fact,selected,sid))
            self.assertFalse(summary_usable(db,turn,summary))

    def test_copy_of_subject_tag_must_agree_with_published_item(self):
        turn,sid,selected=self.publish_batch()
        with self.store.connection() as db:
            summary=dict(db.execute("SELECT * FROM summaries WHERE status='active'").fetchone())
            refs=json.loads(summary['source_refs_json'])
            declared=next(x['declared_subject'] for x in refs[0]['subject_citations']
                          if x['declared_subject']['location']=='unique')
            declared['subject_type']='speaker'
            self.assertFalse(summary_usable(db,turn,summary|{'source_refs_json':encoded(refs)}))
            fact=dict(db.execute('SELECT * FROM memory_facts').fetchone())
            meta=json.loads(fact['data_json'])
            meta['transcript_sources'][0]['declared_subject']['subject_type']='mentioned'
            self.assertFalse(memory_evidence.fact_visible(db,fact|{'data_json':encoded(meta)},selected,sid))
