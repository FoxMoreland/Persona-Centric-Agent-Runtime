"""Contracts for signed stance, complete-message identity, and inherited context."""
from dataclasses import replace
import json
import sqlite3
import unittest

from persona_runtime.dialogue import dialogue_continuity as context, dialogue_stance as stance
from persona_runtime.characters import role_authority
from persona_runtime.persistence.archive import fingerprint
from persona_runtime.foundation.config import atomic_json
from persona_runtime.foundation.models import RuntimeErrorBase
from tests import test_qq_writer_role as role_fixture


class DialogueStanceTests(unittest.TestCase):
    setUp=role_fixture.RoleTests.setUp
    set_scope=role_fixture.RoleTests.set_scope

    def test_card_addresses_keep_exact_unicode_and_skip_examples(self):
        raw='## 700\r\n\r\n- 701🙂\r\n  702\r\n\r\n> 703\r\n\r\n~~~\r\n704\r\n~~~\r\n\r\n### 705\r\n706'
        ranges=stance.passages(raw)
        self.assertEqual([raw[a:b] for a,b in ranges],['- 701🙂\r\n  702','706'])
        role=role_authority.Projection('700',raw,'708')
        start,end=ranges[0]
        pin={'asset':'shared','start':start,'end':end,'digest':role_authority.digest(raw[start:end])}
        self.assertEqual(stance.resolve_passage(role,pin),raw[start:end])
        for invalid in [pin|{'end':end-1},pin|{'asset':'incoming'},pin|{'digest':'0'*64}]:
            with self.assertRaisesRegex(RuntimeErrorBase,'source_changed'):
                stance.resolve_passage(role,invalid)
        with self.assertRaisesRegex(RuntimeErrorBase,'source_changed'):
            stance.resolve_passage(replace(role,shared='709'),pin)

    def test_enrollment_requires_the_same_renderer_source_and_audience(self):
        cfg,base,provider,signed,turn,path=self.set_scope('general')
        spec={'version':2,'continuity':1,'scope':[base[k] for k in ('instance','persona','session')],
              'source':'711','role':fingerprint(signed),'renderer':'712',
              'preset':{key:{'instructions':'713','record':'714','none':'715'} for key in ('anchor','guide')}}
        reg={'spec':spec,'digest':fingerprint(spec)}
        atomic_json(path.with_suffix('.stance.json'),reg)
        self.assertEqual(stance.registration(cfg,base,'711',fingerprint(signed),'712'),reg)
        for changed in [('700',fingerprint(signed),'712'),('711','700','712'),('711',fingerprint(signed),'700')]:
            with self.assertRaisesRegex(RuntimeErrorBase,'registration_changed'):
                stance.registration(cfg,base,*changed)
        with self.assertRaisesRegex(RuntimeErrorBase,'registration_changed'):
            stance.registration(cfg,base|{'consent':{'enabled':False}},'711',fingerprint(signed),'712')

    def test_renderer_accepts_only_exact_author_passage(self):
        role=role_authority.Projection('700','711','712')
        decision={'action':'support','stance':'711'}
        pin={'asset':'shared','start':0,'end':3,'digest':role_authority.digest('711')}
        proof={'decision_hash':fingerprint(decision),'dialogue_stance':{'passage':pin}}
        marked=role_authority.attach_controls(role,{'spec':{'system':'713'}},decision,proof)
        self.assertEqual(json.loads(marked.rendering[-1])['applicable_role_passage'],'711')
        changed={'action':'support','stance':'untrusted'}
        with self.assertRaisesRegex(RuntimeErrorBase,'source_changed'):
            role_authority.attach_controls(role,{'spec':{'system':'713'}},changed,proof|{'decision_hash':fingerprint(changed)})


class ContextLinks(unittest.TestCase):
    def test_only_a_grounded_discourse_link_can_use_the_prior_sources(self):
        self.assertTrue(context.accepts_link('support',False))
        self.assertTrue(context.accepts_link('clarify',False))
        self.assertTrue(context.accepts_link('respond',True))
        for action in ('respond','share'):
            self.assertFalse(context.accepts_link(action,False))
        for action in ('change_topic','close',None):
            self.assertFalse(context.accepts_link(action,True))

    def test_only_bound_optional_attempt_can_degrade_without_resending(self):
        from persona_runtime.dialogue.replies import ordinary_reply
        from persona_runtime.retrieval import single_retrieval
        db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.executescript("""
            CREATE TABLE knowledge_control(key TEXT PRIMARY KEY,value TEXT);
            CREATE TABLE private_reply_nodes(turn_id,draft,node,attempt_id,request_hash,state,result_json);
            CREATE TABLE private_reply_attempts(turn_id,state,phase);
            CREATE TABLE private_reply_source_sets(turn_id,source_json);
        """)
        tid='711'
        db.execute('INSERT INTO private_reply_source_sets VALUES(?,?)',(tid,json.dumps({'dialogue_continuity_version':1})))
        single_retrieval.freeze(db,tid,'context_parent',{'mode':'retrospective','parent':'712'})
        db.execute("INSERT INTO private_reply_nodes VALUES(?,0,'continuity.J4','713','714','unknown',NULL)",(tid,))
        self.assertTrue(ordinary_reply.unconfirmed_dispatch(db,tid))
        saved=context.unavailable_receipt(db,tid,seal=True)
        self.assertEqual(saved['attempt'],'713')
        self.assertEqual(context.unavailable_receipt(db,tid),saved)
        self.assertFalse(ordinary_reply.unconfirmed_dispatch(db,tid))
        db.execute("INSERT INTO private_reply_nodes VALUES(?,0,'J2.action','715','716','unknown',NULL)",(tid,))
        self.assertTrue(ordinary_reply.unconfirmed_dispatch(db,tid))
        db.execute("DELETE FROM private_reply_nodes WHERE node='J2.action'")
        db.execute("UPDATE private_reply_nodes SET request_hash='717' WHERE node='continuity.J4'")
        self.assertTrue(ordinary_reply.unconfirmed_dispatch(db,tid))

    def test_reference_has_to_resolve_unambiguously_to_the_actual_speaker(self):
        recent=[{'id':'1','role':'assistant','text':'781 782'},{'id':'2','role':'assistant','text':'781 783'},
                {'id':'3','role':'user','text':'784'}]
        for text in ['“782”','「782」','"782"','『782』','‘782’']:
            self.assertTrue(context.explicit_reference([{'text':text}],recent,'1'))
        for text in ['“781”','“784”','“783”','782','“ ”']:
            self.assertFalse(context.explicit_reference([{'text':text}],recent,'1'))

    def test_published_origins_use_only_witnessed_whole_message_anchors(self):
        pins=[{'id':'event:1','digest':'791','role':'user','parent':'10','kind':'anchor'},
              {'id':'event:2','digest':'792','role':'persona','parent':'10','kind':'anchor'},
              {'id':'event:3','digest':'793','role':'user','parent':'10','kind':'adjacent'}]
        good={'state':'exchange_sources','result':'found','sources':pins}
        ambiguous={'state':'exchange_sources','result':'ambiguous','sources':[pins[0]|{'parent':'20'}]}
        prop={'research':{'transcript_receipts':[good,ambiguous,{'state':'no_match'}]}}
        self.assertEqual(context.origin_ids(prop),{'10':[['event:1','791','user'],['event:2','792','persona']]})
