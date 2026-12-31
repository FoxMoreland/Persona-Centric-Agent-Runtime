import json
import unittest
from types import SimpleNamespace

from persona_runtime.dialogue.replies import reply_presentation as presentation
from persona_runtime.characters import role_authority
from persona_runtime import main_reply
from persona_runtime.foundation.models import RuntimeErrorBase
from persona_runtime.ordinary_providers import ReviewedPrivateChatProviders


class InputPresentationTests(unittest.TestCase):
    def test_clock_uses_recorded_input_and_preserves_day_rollover(self):
        self.assertEqual(presentation.local_clock('2026-11-30T00:01:08.359590+00:00'),'2026-11-30T08:01:08+08:00')
        self.assertEqual(presentation.local_clock('2026-11-30T16:05:00Z'),'2026-12-01T00:05:00+08:00')
        self.assertEqual(presentation.local_clock('2026-11-30T17:20:30+08:00'),'2026-11-30T17:20:30+08:00')
        with self.assertRaisesRegex(RuntimeErrorBase,'timezone_required'):
            presentation.local_clock('2026-11-30T00:01:08')
        with self.assertRaisesRegex(RuntimeErrorBase,'time_invalid'):
            presentation.local_clock('799')

    def test_current_is_the_final_verbatim_user_content_and_complete_text_stays_in_its_channel(self):
        role=role_authority.Projection('01','02','03',layout='current_last')
        incoming=[{'id':'11','role':'user','text':'711\n\n712','time':'2026-11-30T00:02:00+00:00'},
                  {'id':'12','role':'user','text':'713'}]
        history=[{'id':'14','role':'assistant','text':'799','role_binding_at_output':'no_registered_role'}]
        packet={'phase':'main','mode':'chat','current':incoming,'targets':[incoming[-1]],'style':'03','dialogue':history}
        messages=presentation.messages(packet,role)
        self.assertEqual(messages[-2:],[{'role':'user','content':r['text']} for r in incoming])
        data=json.loads(messages[1]['content'])
        self.assertNotIn('style',data)
        self.assertNotIn('711',messages[1]['content'])
        self.assertEqual(data['targets'],[{'current_message':2}])
        self.assertEqual(data['dialogue'],[{'id':'14','role':'assistant','text':'799'}])
        self.assertIn('role_binding_at_output',history[0])
        self.assertEqual(packet['current'],incoming)
        self.assertEqual(json.loads(presentation.messages(packet|{'style':'717'},role)[1]['content'])['style'],'717')
        with self.assertRaisesRegex(RuntimeErrorBase,'scope_changed'):
            presentation.messages(packet|{'targets':[incoming[-1]|{'text':'718'}]},role)
        with self.assertRaisesRegex(RuntimeErrorBase,'scope_changed'):
            presentation.messages(packet|{'current':incoming+incoming},role)

    def test_trusted_controls_accept_only_finite_values_and_do_not_include_raw_text(self):
        doc={'zone':presentation.ZONE,'inputs':[{'message':1,'source':'received','local_time':'2026-11-30T08:01:08+08:00','input':'9988811'}],
             'units':[{'message':1,'unit':1,'start':0,'end':3,'purpose':'answer','route':'memory','extra':'9988811'}]}
        text=json.dumps(presentation.control(doc,'current_last'))
        self.assertNotIn('9988811',text)
        self.assertIn('current_message_tasks',text)
        self.assertNotIn('current_message_tasks',presentation.control(doc,'packet_with_clock'))
        with self.assertRaisesRegex(RuntimeErrorBase,'scope_changed'):
            presentation.control(doc|{'units':[doc['units'][0]|{'route':'9988811'}]},'current_last')

    def test_memory_owners_bind_only_their_own_current_spans(self):
        proof={'units':[{'unit':1,'message':1,'route':'web'},{'unit':2,'message':1,'route':'memory'},{'unit':3,'message':2,'route':'memory'}]}
        research={'transcript_memory':[{'state':'found','items':[]}]}
        refs=[{'state':'exact_message_window','event':'41'},{'state':'exchange_sources','event':'42'}]
        presentation.link_memory(research,refs,proof,{'current':['41','42']})
        self.assertEqual(research['transcript_memory'][0]['for_current_units'],[3])

    def test_budget_uses_the_actual_native_wire(self):
        p=SimpleNamespace(output_contract_version=None,conversation_systems={'reply_system':'901'},phase_scoped_search=False,
                          plain_speech_output=False,compatible_writer=False)
        role=role_authority.Projection('11','12','13'*300,layout='current_last')
        current=[{'id':'20','role':'user','text':'21'*200}]
        packet={'phase':'main','mode':'chat','style':role.audience_text,'current':current,'targets':current,
                'dialogue':[{'id':'22','role':'assistant','text':'23'*15}],'evidence':[],'_bounded_dialogue':True,'_reviewed_role':role}
        model={'name':main_reply.ARGON_MODEL,'base_url':main_reply.URL,'_openrouter_stream':True,'max_tokens':8192,'max_input_chars':1400}
        prepared=ReviewedPrivateChatProviders._prepare_reply(p,model,packet)
        self.assertEqual(prepared[1]['dialogue'],packet['dialogue'])
        self.assertEqual(prepared[2][-1]['content'],current[0]['text'])
        self.assertLessEqual(sum(len(m['content']) for m in prepared[2]),model['max_input_chars'])
