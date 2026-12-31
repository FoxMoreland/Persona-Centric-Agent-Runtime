"""A sender grant and both frozen author assets determine the QQ writer's identity."""
import asyncio
import json
import sqlite3
import unittest
from contextlib import closing
from functools import partial
from types import SimpleNamespace
from unittest.mock import AsyncMock,Mock,patch

from persona_runtime import main_reply
from persona_runtime.characters import role_authority
from persona_runtime.persistence.archive import fingerprint
from persona_runtime.dialogue.chat import ChatCompletionsClient,ModelError
from persona_runtime.providers.chat_stream import ChatStream
from persona_runtime.foundation.config import atomic_json
from persona_runtime.foundation.models import RuntimeErrorBase
from persona_runtime.ordinary_providers import ReviewedPrivateChatProviders
from persona_runtime.providers.provider_compat import build_request
from persona_runtime.dialogue.replies.private_reply_output import limits
from persona_runtime.channels.qq.qq_native_reply import FULL_LOCAL_FILE
from tests.test_openrouter_main_reply import event
from tests import test_runtime_epoch_06 as epoch


class RoleTests(unittest.TestCase):
    setUp=epoch.RuntimeEpoch.setUp

    def set_scope(self,audience):
        cfg={'instance_id':'700','qq_backend':'snowluma','runtime':{'qq_persona_id':'701'},'bot_qq':'702','owner_qq':'703'}
        config=Mock(paths=self.paths)
        config.load.return_value=cfg
        self.paths.home.joinpath('private').mkdir(parents=True,exist_ok=True)
        mark={'state':'ready','scope':'bound_private_only','web_lookup':False,'knowledge_sync':False,'allow_pro_only':False,
              'instance':'700','persona':'701','session':'704','bot':'702','peer':'703'}
        if audience=='owner':mark['audience']='owner'
        atomic_json(self.paths.home/FULL_LOCAL_FILE,mark)
        atomic_json(self.paths.home/'private/qq-native-reply.json',{k:mark[k] for k in ('instance','persona','bot','peer')})
        base={'instance':'700','persona':'701','session':'704','qq_origin':{'bot':'702','sender':'703'},'consent':{'enabled':True}}
        provider=SimpleNamespace(audience=audience,config=config,version='705',requires_reviewed_role=True)
        spec={'version':1,'scope':['700','701','704','702','703'],'bundle':'705','audience':audience,
              'shared':role_authority.digest('706'),'audience_text':role_authority.digest('707')}
        path=role_authority.registration_path(config,base);path.parent.mkdir(exist_ok=True)
        atomic_json(path,{'spec':spec,'digest':fingerprint(spec)})
        turn={'profile_snapshot':json.dumps({'core':{'data':{'introduction':'706'}},'expression':{'data':{'style':'707'}}})}
        return config,base,provider,spec,turn,path

    def test_same_audience_sources_required_at_write_time(self):
        config,base,provider,spec,turn,path=self.set_scope('owner')
        ident=fingerprint(spec)
        projection=role_authority.project(config,base,provider,turn,ident)
        self.assertEqual(projection.system,'706\n\n707')
        check=ReviewedPrivateChatProviders.check_channel
        check(provider,'qq',qq_scope=('701','704',base['qq_origin']))
        for changed in (base|{'qq_origin':{'bot':'702','sender':'708'}},base|{'consent':{'enabled':False}}):
            with self.assertRaisesRegex(RuntimeErrorBase,'scope_changed'):
                role_authority.registration(config,changed,provider)
        provider.audience='general'
        with self.assertRaisesRegex(RuntimeErrorBase,'owner_scope'):
            check(provider,'qq',qq_scope=('701','704',base['qq_origin']))
        with self.assertRaisesRegex(RuntimeErrorBase,'scope_changed'):
            role_authority.project(config,base,provider,turn,ident)
        provider.audience='owner'
        changed=json.loads(turn['profile_snapshot']);changed['core']['data']['introduction']='710'
        with self.assertRaisesRegex(RuntimeErrorBase,'snapshot_changed'):
            role_authority.project(config,base,provider,{'profile_snapshot':json.dumps(changed)},ident)
        path.unlink()
        with self.assertRaisesRegex(RuntimeErrorBase,'review_required'):
            role_authority.project(config,base,provider,turn,ident)

    def test_reviewed_system_survives_all_six_template_paths_and_input_limits(self):
        config,base,provider,spec,turn,_=self.set_scope('general')
        role=role_authority.project(config,base,provider,turn,fingerprint(spec))
        provider.output_contract_version='v4'
        provider.conversation_systems={'reply_system':'901'}
        provider.phase_scoped_search=provider.plain_speech_output=True
        provider.compatible_writer=False;provider.notice_context_profiles=None
        model={'name':main_reply.ARGON_MODEL,'base_url':main_reply.URL,'_openrouter_stream':True,'max_tokens':8192,'max_input_chars':3000}
        for phase,mode,lookup in [('main','chat',False),('main','short_answer',False),('main','long_detail',False),
                                  ('search_notice','short_answer',False),('main','chat',True),('main','long_detail',True)]:
            packet={'phase':phase,'mode':mode,'output_constraints':limits(phase,mode,compact_notice=True,conversation=True),'_reviewed_role':role}
            if lookup:packet['search_notice_presented']=True
            prepared=ReviewedPrivateChatProviders._prepare_reply(provider,model,packet)
            self.assertEqual(prepared[2][0],{'role':'system','content':'706\n\n707'})
            self.assertNotIn('_reviewed_role',prepared[2][1]['content'])
            self.assertEqual(prepared[3]['model'],main_reply.ARGON_MODEL)
        with self.assertRaisesRegex(RuntimeErrorBase,'input_budget_exceeded'):
            ReviewedPrivateChatProviders._prepare_reply(provider,model|{'max_input_chars':4},packet)

    def test_general_qq_cannot_fall_back_without_its_local_binding(self):
        config,base,provider,_,turn,_=self.set_scope('general')
        scope=(base['persona'],base['session'],base['qq_origin'])
        check=ReviewedPrivateChatProviders.check_channel
        check(provider,'qq',qq_scope=scope)
        binding=config.paths.home/FULL_LOCAL_FILE
        atomic_json(binding,None)
        with self.assertRaisesRegex(RuntimeErrorBase,'qq_full_local_binding_changed'):
            check(provider,'qq',qq_scope=scope)
        binding.unlink()
        self.assertTrue(role_authority.required(base,provider))
        with self.assertRaisesRegex(RuntimeErrorBase,'qq_full_local_route_not_ready'):
            check(provider,'qq',qq_scope=scope)
        with self.assertRaisesRegex(RuntimeErrorBase,'private_writer_role_scope_changed'):
            role_authority.project(config,base,provider,turn)
        check(provider,'desktop')

    def test_reviewed_qq_snapshot_requires_the_chat_record_store(self):
        from persona_runtime.dialogue.replies.ordinary_reply import OrdinaryReply
        config,base,provider,_,turn,_=self.set_scope('general')
        entry=SimpleNamespace(config=config,store=self.store,_binding=Mock(return_value=(turn,base)))
        with closing(sqlite3.connect(':memory:')) as db:
            db.execute('PRAGMA user_version=39')
            with self.assertRaisesRegex(RuntimeErrorBase,'chat_record_upgrade_required'):
                OrdinaryReply(entry,provider)._snapshot(db,'709')

    def test_bound_writer_proves_identity_even_for_two_messages(self):
        config,base,p,_,turn,_=self.set_scope('general')
        role=role_authority.project(config,base,p,turn)
        p.output_contract_version='v4'
        p.conversation_systems={'reply_system':'901','notice_system':'902'}
        p.phase_scoped_search=p.plain_speech_output=True
        p.compatible_writer=False; p.notice_context_profiles=None
        p._prepare_reply=partial(ReviewedPrivateChatProviders._prepare_reply,p)
        p.hydrogen_writer=SimpleNamespace(complete=AsyncMock(return_value=('901',{})))
        model={'name':main_reply.ARGON_MODEL,'base_url':main_reply.URL,'_openrouter_stream':True,'max_tokens':8192,'max_input_chars':3000}
        packet={'phase':'search_notice','mode':'short_answer',
                'output_constraints':limits('search_notice','short_answer',compact_notice=True,conversation=True)}
        send=partial(ReviewedPrivateChatProviders._reply,p,model,'903',reviewed_role=role)
        for bad in (packet,packet|{'_reviewed_role':role_authority.Projection(role.registration,'708',role.audience_text)}):
            with self.assertRaisesRegex(RuntimeErrorBase,'private_writer_role_review_required'):
                asyncio.run(send(bad))
        p.hydrogen_writer.complete.assert_not_awaited()
        _,receipt=asyncio.run(send(packet|{'_reviewed_role':role}))
        selected,messages=p.hydrogen_writer.complete.await_args.args
        self.assertEqual(len(messages),2)
        self.assertEqual(messages[0],{'role':'system','content':role.system})
        self.assertEqual(receipt['request_sha256'],fingerprint(build_request(selected,messages)[0]))
        self.assertEqual(receipt['writer_identity'],{'registration':role.registration,
            'system_sha256':role_authority.digest(role.system),'shared_sha256':role_authority.digest('706'),
            'audience_sha256':role_authority.digest('707')})
        self.assertEqual(selected['_qq_writer_system_sha256'],receipt['writer_identity']['system_sha256'])

    def test_qq_publication_requires_the_identity_receipt_from_generation(self):
        from persona_runtime.learning.expression_contract import text_hash
        from persona_runtime.dialogue.replies.ordinary_reply import OrdinaryReply
        config,base,provider,_,turn,_=self.set_scope('general')
        role=role_authority.project(config,base,provider,turn)
        proof={'provider_version':provider.version}
        bound=base|{'ordinary':proof}
        usage={'writer_identity':role.identity_receipt,'request_sha256':fingerprint('712')}
        body='713'; body_hash=text_hash(body)
        turn={'id':'714'}
        unit={'source_id':'715','phase':'main','body':body,'source_hash':body_hash}
        entry=SimpleNamespace(config=config,store=self.store,_binding=Mock(return_value=(turn,base)))
        flow=OrdinaryReply(entry,provider)
        flow.extend_contract=Mock(return_value=bound)
        flow.writer_authority=Mock(return_value={'_reviewed_role':role})
        with closing(sqlite3.connect(':memory:')) as db:
            db.row_factory=sqlite3.Row
            db.execute("CREATE TABLE private_reply_decisions(id,contract_json,decision_json)")
            db.execute("CREATE TABLE private_reply_attempts(id,turn_id,phase,draft,state,decision_id,body,body_sha256,usage_json)")
            db.execute("INSERT INTO private_reply_decisions VALUES('716',?,'{}')",(json.dumps(bound),))
            db.execute("INSERT INTO private_reply_attempts VALUES('715','714','main',0,'received','716',?,?,?)",
                       (body,body_hash,json.dumps(usage)))
            self.assertEqual(flow.validate_publication(db,turn,unit),turn)
            altered=role.identity_receipt|{'audience_sha256':role_authority.digest('717')}
            for receipt in ({}, usage|{'writer_identity':altered}, usage|{'request_sha256':''}):
                db.execute('UPDATE private_reply_attempts SET usage_json=?',(json.dumps(receipt),))
                with self.assertRaisesRegex(RuntimeErrorBase,'private_writer_identity_receipt_changed'):
                    flow.validate_publication(db,turn,unit)

    def test_final_transport_rejects_a_removed_or_overridden_system_before_http(self):
        model={'name':'deepseek-v4-pro','base_url':'https://api.deepseek.com/v1','encrypted_key':'','max_tokens':256,
               '_qq_writer_system_sha256':role_authority.digest('706')}
        messages=[{'role':'system','content':'706'},{'role':'user','content':'711'}]
        for altered in (messages[1:], [messages[0]|{'content':'708'},messages[1]],
                        [*messages,{'role':'system','content':'708'}]):
            with (patch('persona_runtime.channels.desktop.desktop_activation.admit'),patch('persona_runtime.providers.client.aiohttp.ClientSession') as http,
                  patch('persona_runtime.providers.provider_compat.build_request',return_value=({'messages':altered},{}))):
                with self.assertRaisesRegex(RuntimeErrorBase,'private_writer_system_changed'):
                    asyncio.run(ChatCompletionsClient().complete(model,messages))
                http.assert_not_called()

    def test_dated_sibling_can_only_identify_its_own_requested_model(self):
        def stream(name):
            return ChatStream({'name':name,'base_url':main_reply.URL,'max_tokens':8192,'_openrouter_stream':True})
        labeled=main_reply.RESPONSE_MODELS[main_reply.ARGON_MODEL][-1]
        good=stream(main_reply.ARGON_MODEL)
        good.feed(event({'content':'711'},finish='stop',model=labeled)+b'data: [DONE]\n\n')
        self.assertEqual(good.finish()[0],'711')
        other=stream(main_reply.MODEL)
        with self.assertRaisesRegex(ModelError,'unexpected_response_model'):
            other.feed(event({'content':'711'},model=labeled))
        self.assertEqual(other.diagnostics()['observed_response_model'],labeled)
        self.assertEqual(other.diagnostics()['openrouter_generation_id'],'gen-701')
        from persona_runtime.dialogue.replies.generation_retry import safe_diagnostics
        saved=safe_diagnostics(other.diagnostics()|{'transport_profile':main_reply.CONTRACT})
        self.assertEqual(saved['observed_response_model'],labeled)
        self.assertEqual(saved['observed_model_digest'],fingerprint(labeled))

    def test_context_budget_evicts_complete_exchanges_and_keeps_required_evidence(self):
        config,base,p,spec,turn,_=self.set_scope('general')
        role=role_authority.project(config,base,p,turn,fingerprint(spec))
        p.output_contract_version=None
        p.phase_scoped_search=p.plain_speech_output=p.compatible_writer=False
        p.conversation_systems={'reply_system':'901'}
        rows=[{'id':str(i),'text':'7'*(800 if i==0 else 9)} for i in range(4)]
        packet={'phase':'main','mode':'chat','_reviewed_role':role,'dialogue':rows,'evidence':[{'text':'819'}],
                '_bounded_dialogue':True,'_dialogue_groups':[['0','1'],['2','3']]}
        model={'name':main_reply.ARGON_MODEL,'base_url':main_reply.URL,'_openrouter_stream':True,'max_tokens':8192,'max_input_chars':300}
        fitted=ReviewedPrivateChatProviders._prepare_reply(p,model,packet)[1]
        self.assertEqual(fitted['dialogue'],rows[2:])
        self.assertEqual(fitted['evidence'],packet['evidence'])

    def test_capability_assessment_addresses_only_action_spans(self):
        from persona_runtime.dialogue import conversation_actions as acts
        from persona_runtime.retrieval import three_way_route
        state=three_way_route.inputs([{'text':'811，812，813'}])
        operations=['express','act','answer']
        preset={'instructions':'821','criteria':{opt:'822' for opt in acts.OPTIONS}}
        wire=acts.request({'name':'jev-1.14.0','max_input_chars':4096},state,operations,preset)
        self.assertEqual(list(wire['questions']),['s2'])
        self.assertEqual(wire['state']['execution']['background_jobs'],[])
        item,=acts.handoff(state,operations,{'s2':'unavailable'})
        self.assertEqual((item['request'],item['available'],item['external_action_performed']),('812',False,False))
        self.assertEqual(acts.forced_action([item],operations),'respond_with_capability_limit')
        self.assertEqual(acts.forced_action([item],['express','act']),'explain_capability_limit')
        self.assertEqual(acts.forced_action([{'selected_effect':'end_exchange'}],['act']),'close')
        with self.assertRaisesRegex(RuntimeErrorBase,'receipt_required'):
            acts.handoff(state,operations,{'s1':'reply_text'})

    def test_upstream_error_and_identity_mismatch_keep_the_generation_id(self):
        model={'name':main_reply.ARGON_MODEL,'base_url':main_reply.URL}
        stream=ChatStream(model)
        block={'id':'gen-701','provider':'701','model':'not a model slug','error':{'code':502}}
        with self.assertRaisesRegex(ModelError,'provider_aborted'):
            stream.feed(('data: '+json.dumps(block)+'\n\n').encode())
        info=stream.diagnostics()
        self.assertEqual(info['openrouter_generation_id'],'gen-701')
        self.assertEqual(info['observed_model_digest'],fingerprint(block['model']))
        self.assertNotIn('observed_response_model',info)
        self.assertTrue(info['provider_terminal_error'])

    def test_authority_projection_keeps_user_quotes_out_of_system_controls(self):
        config,base,provider,spec,turn,path=self.set_scope('general')
        digest=fingerprint(spec)
        row={'version':1,'phase':'main','role':digest,'actions':'831','system':'832','text_sha256':role_authority.digest('832')}
        record={'spec':row,'digest':fingerprint(row)}
        atomic_json(path.with_suffix('.render.json'),record)
        self.assertEqual(role_authority.render_registration(config,base,digest,'831'),record)
        with self.assertRaisesRegex(RuntimeErrorBase,'render_contract_changed'):
            role_authority.render_registration(config,base,digest,'835')
        role=role_authority.project(config,base,provider,turn,digest)
        decision={'action':'respond_with_capability_limit'}
        proof={'decision_hash':fingerprint(decision),'requested_actions':[{'unit':'s2','request':'899899899',
            'selected_effect':'unavailable','external_action_performed':False}],
            'research':{'transcript_receipts':[{'state':'exchange_sources','result':'ambiguous','sources':[]}]}}
        rendered=role_authority.attach_controls(role,record,decision,proof)
        self.assertTrue(rendered.system.startswith(role.system+'\n\n832\n\n'))
        self.assertNotIn('899899899',rendered.system)
        status=json.loads(rendered.rendering[-1])
        self.assertEqual(status['requests'][0]['available'],False)
        self.assertEqual(status['conversation_recall'],[{'state':'ambiguous'}])
        self.assertEqual(status['external_effect_receipts'],[])
        with self.assertRaisesRegex(RuntimeErrorBase,'render_contract_changed'):
            role_authority.attach_controls(role,record,{'action':'836'},proof)
