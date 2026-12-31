"""No Cloud calls; use numeric fixtures to check the S5 preparation gates."""

import hashlib
from pathlib import Path
import random
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from experiments import search_v2_blind as blind
from persona_runtime.persistence.archive import fingerprint
from persona_runtime.foundation.models import RuntimeErrorBase
from tests.test_m9r0_native_contract import local_temp


def bank():
    return '\n\n'.join(f'### {case} · 701\n\n**首轮原文**\n\n> 701\n'
                       + ('\n**第二轮追问**\n\n> 702\n' if case in blind.FOLLOWUPS else '')
                       for case in blind.CASE_IDS)


def origin(instance):
    return dict.fromkeys(('approved_manifest_sha256','persona_sha256','history_sha256','knowledge_sha256',
                          'main_reply_assembly_sha256','jev_assembly_sha256','presentation_sha256',
                          'recipient_sha256'), 'f'*64) | {
              'instance_id':instance, 'database_id':instance, 'tool_cache_namespace':instance,
              'history_namespace':instance,'cold':True,'retrieval_model':'deepseek-flash','effort':'high',
              'output_tokens':81920
            }


class BlindPreflight(unittest.TestCase):
    def test_freeze_never_exposes_or_regenerates_mapping(self):
        with local_temp() as name:
            home=Path(name)
            questions=home/'bank.md'
            source=bank().replace('\n','\r\n').encode('utf-8')
            questions.write_bytes(source)
            plan=home/'plan.md'
            plan.write_bytes(b'701')
            target=home/'proof'
            with patch.object(blind,'BANK_SHA256',hashlib.sha256(source).hexdigest()), \
                    patch.object(blind,'PLAN_SHA256',hashlib.sha256(b'701').hexdigest()):
                proof=blind.prepare(home,target,questions,plan)
                self.assertEqual(proof,blind.prepare(home,target,questions,plan))
                self.assertEqual((proof['pairs'],proof['total_turns_per_arm']),(16,23))
                self.assertFalse(proof['cloud_dispatch_enabled'])
                published=(target/'preflight.json').read_text(encoding='utf-8')
                private=target/'operator/schedule.private.json'
                self.assertNotIn('native_server_search',published)
                self.assertEqual(proof['schedule_commitment'],hashlib.sha256(private.read_bytes()).hexdigest())
                private.write_text('{}',encoding='utf-8')
                with self.assertRaisesRegex(RuntimeErrorBase,'schedule_changed'):
                    blind.prepare(home,target,questions,plan)

    def test_equal_origin_and_shared_jev_record_required(self):
        one,two=origin('701'),origin('702')
        blind.verify_origin_pair(one,two)
        for value in (two | {'history_sha256':'a'*64},two | {'database_id':'701'},two | {'output_tokens':8192}):
            with self.assertRaises(RuntimeErrorBase):
                blind.verify_origin_pair(one,value)
        base={'user_text_sha256':'a'*64,'jev_request_sha256':'b'*64,'jev_receipt_sha256':'c'*64,
              'choice':'none','jev_operation_id':'701','notice_sha256':None,'retrieval_physical_calls':0}
        blind.verify_common_turn('Q15',base,base.copy())
        with self.assertRaisesRegex(RuntimeErrorBase,'shared_jev_required'):
            blind.verify_common_turn('Q15',base,base | {'jev_operation_id':'702'})
        with self.assertRaisesRegex(RuntimeErrorBase,'none_dispatched'):
            blind.verify_common_turn('Q15',base,base | {'retrieval_physical_calls':1})
        web=base | {'choice':'web','notice_sha256':'d'*64}
        blind.verify_common_turn('Q01',web,web.copy())
        with self.assertRaisesRegex(RuntimeErrorBase,'shared_notice_required'):
            blind.verify_common_turn('Q15',web,web)

    def test_native_uses_matched_cap_without_mutating_config(self):
        original={'max_tokens':8192}
        sent=[]
        def bind(step, attempt, query, model):
            sent.append(model)
            return None, '701', {'max_tokens':model['max_tokens'],'reasoning_effort':'high'}
        adapter=SimpleNamespace(bind_retrieve=bind)
        blind.bind_native_for_s5(adapter,'native','701',{},original)
        blind.bind_native_for_s5(adapter,'fetch','702',{},original)
        self.assertEqual([value['max_tokens'] for value in sent],[81920,8192])
        self.assertEqual(original['max_tokens'],8192)

    def test_review_preserves_bubbles_and_omits_transport_metadata(self):
        cases=blind._parse_cases(bank())
        schedule={'execution':blind._balanced(random.Random(4)), 'labels':blind._balanced(random.Random(5)), 'salt':'d'*64}
        children={}
        for case, questions in cases.items():
            children[case] = {}
            for name in blind.BACKENDS:
                bubbles=['<701>']
                children[case][name]=[{
                    'state':'completed','user_sha256':hashlib.sha256(q.encode()).hexdigest(),
                    'visible_bubbles':bubbles,'visible_sha256':fingerprint(bubbles),
                    'tool_backend':name,'total_tokens':871,'raw_reasoning':'701-secret'
                } for q in questions]
        view=blind.review_html(cases,schedule,children,reviewed_safe=True)
        self.assertIn('&lt;701&gt;',view)
        self.assertNotIn('<701>',view)
        self.assertNotIn('701-secret',view)
        self.assertNotIn('total_tokens',view)
        self.assertTrue(all(name not in view for name in blind.BACKENDS))
        children['Q01'][blind.BACKENDS[0]][0]['state']='unknown'
        with self.assertRaisesRegex(RuntimeErrorBase,'unconfirmed_or_changed_output'):
            blind.review_html(cases,schedule,children,reviewed_safe=True)
