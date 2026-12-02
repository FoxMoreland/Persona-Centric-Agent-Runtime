"""Opt-in transports for an externally reviewed private-chat assembly."""
import json
import math
import os
from contextlib import closing
from tempfile import NamedTemporaryFile
from hashlib import sha256
from functools import partial
from pathlib import Path
import re

from .archive import encoded
from .chat import ChatCompletionsClient
from .knowledge_routing import configured_model, binding as jev_binding
from .knowledge_web_decision import usage
from .models import RuntimeErrorBase
from .provider_compat import build_request
from .scene_jev import JevTransport
from .provider_policy import DEEPSEEK_TEXT_RELAY, is_official_deepseek, is_official_typesafe_jev


OFFICIAL_DEEPSEEK_ROUTE = 'deepseek-official-jev-ef-v1'


ASSEMBLY_FORMAT = 'pcar-private-direct-06'
DECISION_NODES = frozenset(('J1','J2.action','J2.stance','J2.style','J2.task','J3','J4','J6.mode','J6.ending'))
SPEECH_SYSTEMS = frozenset(('reply_system','short_answer_system','notice_system','post_search_system',
                            'long_system','post_search_long_system'))


class ReviewedPrivateChatProviders:
    """Load only per-instance direct reply assets supplied for this generation."""

    requires_reviewed_role=True

    def three_way_retrieval(self,base):
        from .three_way_route import registration_path
        return registration_path(self.config,base).is_file()

    no_message_review = True
    research = local_first = semantic_lookup = grounded_search = True
    study_enabled = phase_scoped_search = plain_speech_output = True
    compatible_writer = knowledge_revisions = background_lookup = False
    text_flash_account = 'organization'
    generation_route = 'official-direct-06'
    output_contract_version = 'private-reply-output-v4'
    notice_context_profiles = None

    def __init__(self,config,path,reviewed_sha256,*,writer=None,jev_factory=JevTransport,organizer=None,target_client=None):
        from .archive import fingerprint
        from . import session_privacy
        raw=Path(path).read_bytes()
        self.version=sha256(raw).hexdigest()
        if self.version!=reviewed_sha256:
            raise RuntimeErrorBase('private_chat_review_version_changed')
        doc=json.loads(raw)
        if not isinstance(doc,dict) or doc.get('format')!=ASSEMBLY_FORMAT:
            raise RuntimeErrorBase('pcar_legacy_private_assembly_incompatible')
        fields={'format','scope','recipients_sha256','nodes','systems','translation','audience'}
        if set(doc) not in (fields,fields|{'context_search'}) or doc['audience'] not in ('owner','general'):
            raise RuntimeErrorBase('private_chat_review_incomplete')
        cfg=config.load()
        scope=doc['scope']
        recipients=session_privacy.recipients(config,cfg)
        if (not isinstance(scope,dict) or set(scope)!={'instance','personas'}
                or scope['instance']!=cfg['instance_id'] or not isinstance(scope['personas'],list)
                or len(scope['personas'])!=1 or not isinstance(scope['personas'][0],str) or not scope['personas'][0]
                or doc['recipients_sha256']!=fingerprint(recipients)):
            raise RuntimeErrorBase('private_chat_review_scope_changed')
        systems=doc['systems']
        if not isinstance(systems,dict) or set(systems)!=SPEECH_SYSTEMS or not all(isinstance(v,str) and v.strip() for v in systems.values()):
            raise RuntimeErrorBase('private_chat_review_incomplete')
        if not isinstance(doc['nodes'],dict) or set(doc['nodes'])!=DECISION_NODES:
            raise RuntimeErrorBase('private_chat_review_incomplete')
        for node in doc['nodes'].values():
            if (not isinstance(node,dict) or not isinstance(node.get('criteria'),dict)
                    or not isinstance(node.get('instructions'),str) or not node['instructions'].strip()):
                raise RuntimeErrorBase('private_chat_review_incomplete')
        translate=doc['translation']
        if (not isinstance(translate,dict) or set(translate)!={'system','user_fields','returns'}
                or not isinstance(translate['system'],str) or not translate['system'].strip()
                or not isinstance(translate['user_fields'],dict)):
            raise RuntimeErrorBase('private_chat_review_incomplete')
        self.context_search = doc.get('context_search')
        if 'context_search' in doc:
            from .single_retrieval import CONTEXT_VERSION, INPUT_CHARS
            policy = self.context_search
            if (not isinstance(policy,dict) or set(policy)!={'version','translate_chars','search_chars','planner','synthesis'}
                    or policy['version']!=CONTEXT_VERSION
                    or any(type(policy[k]) is not int or policy[k]!=INPUT_CHARS for k in ('translate_chars','search_chars'))
                    or any(not isinstance(policy[k],str) or not policy[k].strip() for k in ('planner','synthesis'))
                    or translate['returns']!={'queries':[{'text':'string','refs':['integer']}]}
                    or set(translate['user_fields'])!={'current','history','references','as_of'}):
                raise RuntimeErrorBase('private_chat_review_incomplete')
        models=session_privacy.configured_models(config,cfg)
        from . import main_reply
        relay_routes = (main_reply.RELAY_SONNET,main_reply.RELAY_OPUS,main_reply.RELAY_GEMINI,
                        main_reply.RELAY_ARGON,main_reply.RELAY_KIMI)
        allowed_main = ('deepseek-v4-pro','deepseek-flash') if (
            doc['audience']=='owner' and main_reply.settings(cfg)['active'] in relay_routes) else ('deepseek-v4-pro',)
        if (not is_official_typesafe_jev(models.get('jev')) or not is_official_deepseek(models.get('main'))
                or models['main']['name'] not in allowed_main or cfg['organization']['reuse_chat']
                or not all(is_official_deepseek(models.get(role)) and models[role]['name']=='deepseek-flash'
                           for role in ('organization','native_web'))):
            raise RuntimeErrorBase('private_chat_review_recipient_changed')
        endpoint=lambda role:{k:models[role][k] for k in ('name','base_url')}
        self.config=config
        self.audience=doc['audience']
        self.bundle={'scope':scope,'nodes':doc['nodes'],'main':endpoint('main'),'jev':endpoint('jev'),
                     'search':endpoint('native_web'),'notice':endpoint('organization'),'search_account':'native_web'}
        self.conversation_systems=systems
        self.conversation_mode=None
        self.styles={}
        self.retrieval_spec={'instance_id':scope['instance'],'persona_ids':scope['personas'],
                             'phases':{'translate':translate},'recipient':endpoint('organization') | {
            'model':models['organization']['name'],'recipient_set_at_review':doc['recipients_sha256'],
            'receipt_account_fingerprint':recipients['organization']['account'],
            'max_input_chars_at_review':models['organization']['max_input_chars'],
            'max_output_tokens_at_review':models['organization']['max_tokens']}}
        self.writer=writer or ChatCompletionsClient()
        self.hydrogen_writer=writer or ChatCompletionsClient(allow_openrouter_writer=True)
        self.organizer=organizer or ChatCompletionsClient()
        self.jev_factory=jev_factory
        self.connections={}

    async def close(self):
        for transport in self.connections.values():
            await transport.close()
        self.connections.clear()

    def check_channel(self, channel, *, qq_scope=None):
        if channel=='qq':
            from .qq_native_reply import full_local_audience
            if not qq_scope:
                raise RuntimeErrorBase('direct_qq_durable_ingress_required')
            cfg=self.config.load()
            pid,sid,origin=qq_scope
            if not sid or origin!={'bot':cfg['bot_qq'],'sender':cfg['owner_qq']}:
                raise RuntimeErrorBase('qq_native_binding_changed')
            expected=full_local_audience(self.config.paths,cfg,pid,sid)
            if expected is None:
                raise RuntimeErrorBase('qq_full_local_route_not_ready')
            if expected!=self.audience:
                raise RuntimeErrorBase('private_chat_owner_scope_required')
            return
        if self.audience=='owner' and channel!='desktop':
            raise RuntimeErrorBase('private_chat_owner_scope_required')

    def check_scope(self,base):
        if base['instance']!=self.bundle['scope']['instance'] or base['persona'] not in self.bundle['scope']['personas']:
            raise RuntimeErrorBase('private_chat_review_scope_changed')
        from .archive import fingerprint
        from .session_privacy import recipients
        if fingerprint(recipients(self.config,self.config.load()))!=self.retrieval_spec['recipient']['recipient_set_at_review']:
            raise RuntimeErrorBase('private_chat_review_recipient_changed')
        if base.get('qq_origin') is not None:
            self.check_channel('qq',qq_scope=(base['persona'],base['session'],base['qq_origin']))
        if self.compatible_writer and not base['consent']['enabled']:
            raise RuntimeErrorBase('private_cloud_provider_not_authorized')
        if self.generation_route:
            self._check_selector(self.config.load())
        self._model('jev')
        self._model('main')

    def _model(self,role):
        current=configured_model(self.config.paths) if role=='jev' else self.config.load()['model']
        expected=self.bundle.get(role)
        if expected!={k:current[k] for k in ('base_url','name')}:
            raise RuntimeErrorBase('private_chat_review_recipient_changed')
        return current

    def _check_selector(self, settings):
        selector=settings['character_selector']
        if selector['enabled'] and not is_official_deepseek(selector):
            raise RuntimeErrorBase('private_chat_review_recipient_changed')

    def bind_choose(self):
        return partial(self._choose,self._model('jev'))

    def bind_retrieval(self,base,state,phase):
        from .single_retrieval import check_recipient,validate_packet
        if not self.context_search:
            raise RuntimeErrorBase('context_search_review_required')
        if phase!='translate':
            raise RuntimeErrorBase('pcar_legacy_message_chain_incompatible')
        spec=self.retrieval_spec
        validate_packet(spec,phase,state)
        system=spec['phases'][phase]['system']
        model=check_recipient(self.config,spec,base)|{'_json_output':True}
        messages=[{'role':'system','content':system},
                  {'role':'user','content':encoded(state)}]
        # Only this signed role expands to the size of a complete conversation packet.
        model['max_input_chars']=max(self.context_search['translate_chars'],len(encoded(messages)))
        packet,_=build_request(model,messages)
        from .archive import fingerprint
        if packet.get('tools') or packet.get('tool_choice') or packet.get('response_format')!={'type':'json_object'}:
            raise RuntimeErrorBase('private_chat_review_recipient_changed')
        return partial(self._structured_reply,self.organizer,model,messages),{
            'model':model['name'],'endpoint':model['base_url'],'purpose':phase,'request_sha256':fingerprint(packet)}

    async def _structured_reply(self,client,model,messages,attempt):
        response = await client.complete(model, messages)
        raw,usage = response
        audit = {'usage':usage,'raw_response':raw,'raw_sha256':sha256(raw.encode('utf-8','surrogatepass')).hexdigest()}
        def unique(fields):
            if len(dict(fields))!=len(fields):
                raise ValueError('duplicate_field')
            return dict(fields)
        try:
            result = json.loads(raw,object_pairs_hook=unique,parse_constant=lambda _: None)
        except (ValueError,RecursionError):
            result = None
        if (getattr(response,'diagnostics',None) or {}).get('finish_reason') not in (None,'stop'):
            result = None
        return result,audit

    async def choose(self,node,attempt,state,options):
        return await self.bind_choose()(node,attempt,state,options)

    async def _choose(self,model,node,attempt,state,options):
        if node not in DECISION_NODES:
            raise RuntimeErrorBase('pcar_legacy_message_chain_incompatible')
        preset=self.bundle['nodes'].get(node)
        if preset is None:
            raise RuntimeErrorBase('private_reply_decision_unavailable')
        fixed=preset['criteria']
        criteria={k:fixed.get(k,preset.get('source_criterion')) for k in options}
        if (not isinstance(preset.get('instructions'),str) or not preset['instructions'].strip()
                or not all(isinstance(v,str) and v.strip() for v in criteria.values())):
            raise RuntimeErrorBase('private_chat_review_incomplete')
        body={'model':model['name'],'state':state,
              'questions':{node:{'type':'choice','instructions':preset['instructions'],'criteria':criteria}}}
        if len(encoded(body))>model['max_input_chars']:
            raise RuntimeErrorBase('jev_input_budget_exceeded')
        key=jev_binding(model)
        if key not in self.connections:
            self.connections[key]=self.jev_factory(model)
        timing={}
        status,raw=await self.connections[key].complete(body,on_dispatch=lambda _:None,on_receipt=lambda _:None,
                                                        diagnostics=timing.update)
        audit={'model':model['name'],'status':status,'timing':timing,'raw_sha256':sha256(raw.encode()).hexdigest(),
               'options':list(options),'preset_version':self.version}
        try:
            result=json.loads(raw)
        except ValueError:
            return None,audit
        answers=result.get('answers') if isinstance(result,dict) else None
        if status!=200 or not isinstance(answers,dict) or set(answers)!={node} or not isinstance(answers[node],dict):
            return None,audit
        answer=answers[node]
        choice=answer.get('choice')
        weights=answer.get('probabilities',{})
        if (answer.get('type')!='choice' or choice not in options or not isinstance(weights,dict) or set(weights)!=set(options)
                or any(type(v) not in (int,float) or not math.isfinite(v) or not 0<=v<=1 for v in weights.values())
                or not math.isclose(sum(weights.values()),1,abs_tol=.001)):
            return None,audit
        return choice,audit|{'usage':usage(result),'probabilities':weights,'confidence':answer.get('confidence')}

    def notice_model(self):
        if 'notice' not in self.bundle:
            return None
        return self.study_model()

    def study_model(self):
        if not self.text_flash_account:
            return self.search_model()
        settings=self.config.load()
        model=settings['organization']['model']
        from .provider_policy import is_deepseek_text_relay
        allowed=is_official_deepseek(model) if self.generation_route else is_deepseek_text_relay(model)
        if (settings['organization']['reuse_chat'] or model['name']!='deepseek-flash' or not allowed
                or self.bundle.get('notice')!={k:model[k] for k in ('base_url','name')}):
            raise RuntimeErrorBase('private_chat_review_recipient_changed')
        return model

    @property
    def search_v2_enabled(self):
        return bool(self.retrieval_spec and self.config.load().get('private_search_backend')=='external')

    def search_model(self):
        from .deepseek_native_contract import official_endpoint,private_research_model
        model=private_research_model(self.config)
        if self.bundle.get('search_account','main')!=self.config.load().get('private_research_account','main'):
            raise RuntimeErrorBase('private_chat_review_recipient_changed')
        if self.bundle.get('search')!={k:model[k] for k in ('base_url','name')}:
            raise RuntimeErrorBase('private_chat_review_recipient_changed')
        official_endpoint(model)
        return model

    def can_recall_answer(self):
        from .answer_knowledge import asset
        try:
            return asset(self.config,'notice') is not None
        except (OSError,KeyError,TypeError,ValueError,RuntimeErrorBase):
            return False

    async def _recall_answer(self,attempt,packet):
        from .answer_knowledge import asset
        signed=asset(self.config,'notice')
        if signed is None:
            raise RuntimeErrorBase('answer_recall_input_unregistered')
        system,model=signed
        messages=[{'role':'system','content':system},{'role':'user','content':encoded(packet)}]
        if sum(len(m['content']) for m in messages)>model['max_input_chars']:
            raise RuntimeErrorBase('answer_recall_input_budget')
        return await self.organizer.complete(model,messages)

    def recent_notice_model(self):
        from .answer_knowledge import asset
        from .recent_search_notice import ROLE,MAX_TOKENS,approved_system
        signed=asset(self.config,ROLE)
        if signed is None:
            return None
        system,model=signed
        if not approved_system(system) or model!=self.notice_model():
            raise RuntimeErrorBase('search_notice_input_unreviewed')
        return system,model|{'max_tokens':MAX_TOKENS}

    async def contextual_notice(self,packet,signed):
        system,model=signed
        messages=[{'role':'system','content':system},{'role':'user','content':encoded(packet)}]
        if sum(len(row['content']) for row in messages)>model['max_input_chars']:
            raise RuntimeErrorBase('private_reply_input_budget_exceeded')
        request,_=build_request(model,messages)
        raw,usage=await self.writer.complete(model,messages)
        from .archive import fingerprint
        return raw,dict(usage or {},requested_model=model['name'],request_sha256=fingerprint(request))

    def bind_phase_reply(self,phase,*,reviewed_role=None):
        if phase=='search_recall':
            if reviewed_role is not None:
                raise RuntimeErrorBase('private_writer_role_review_required')
            return self._recall_answer
        model=(self.notice_model() if phase=='search_notice' else None) or self._model('main')
        return partial(self._reply,model,reviewed_role=reviewed_role)

    def bind_reply(self):
        return self.bind_phase_reply('main')

    def bind_hydrogen_reply(self, accepted, *, reviewed_role=None):
        return partial(self._reply, self._hydrogen_model(accepted), reviewed_role=reviewed_role)

    def _hydrogen_model(self, accepted):
        from . import main_reply
        if accepted['bundle'] != self.version or self.notice_model() is None:
            raise RuntimeErrorBase('main_reply_assembly_unavailable')
        return main_reply.resolve(self.config,self.config.load(),accepted)

    async def reply(self,attempt,packet):
        return await self.bind_phase_reply(packet.get('phase','main'))(attempt,packet)

    def preflight_quote(self, packet, accepted_writer):
        model = self._hydrogen_model(accepted_writer) if accepted_writer else self._model('main')
        self._prepare_reply(model, packet)

    def _prepare_reply(self,model,packet):
        packet = dict(packet)
        role=packet.pop('_reviewed_role',None)
        history_sources=packet.pop('_history_sources',None)
        if history_sources is not None:
            from . import writer_history
            packet=writer_history.materialize(packet,history_sources)
        quote = packet.pop('_accepted_quote_window', None)
        bounded_dialogue = packet.pop('_bounded_dialogue', False)
        dialogue_groups=packet.pop('_dialogue_groups',None)
        if self.output_contract_version:
            from .private_reply_output import limits
            if packet.get('output_constraints') != limits(packet['phase'], packet['mode'],
                                                          compact_notice=self.phase_scoped_search,conversation=bool(self.conversation_systems)):
                raise RuntimeErrorBase('private_reply_output_contract_missing')
        long=packet.get('mode')=='long_detail'
        template='reply_system'
        research=packet.get('research') or {}
        lookup_finished=(packet.get('phase')=='main' and
                         research.get('retrieval',{}).get('tool') in ('acquired','empty','failed'))
        if self.phase_scoped_search and packet.get('phase')=='search_notice':
            from .search_notice_context import valid_packet
            valid=valid_packet(packet) if self.notice_context_profiles else (
                set(packet)=={'phase','mode','output_constraints'} and packet['mode']=='short_answer')
            if not valid:
                raise RuntimeErrorBase('private_search_notice_input_invalid')
        if packet.get('phase')=='search_notice' and not long:
            template='notice_system'
        elif self.phase_scoped_search and (packet.get('search_notice_presented') is True or lookup_finished):
            template='post_search_long_system' if long else 'post_search_system'
        elif long:
            template='long_system'
        elif self.output_contract_version and packet.get('mode')=='short_answer':
            template='short_answer_system'
        if self.plain_speech_output and not long:
            # Plain text already has a single output slot. Field names are only needed for the JSON form.
            packet=packet|{'output_constraints':{key:value for key,value in packet['output_constraints'].items()
                                                if key!='output_fields'}}
        if role is not None:
            from .role_authority import Projection
            if not isinstance(role,Projection):
                raise RuntimeErrorBase('private_writer_role_review_required')
            system=role.system
        else:
            system=self.conversation_systems.get(template) or self.bundle[template]
        def visible(data):
            from . import reply_presentation
            if role is not None and role.layout in reply_presentation.CURRENT_USER_LAYOUTS:
                return reply_presentation.messages(data,role,history_sources)
            return [{'role':'system','content':system},{'role':'user','content':encoded(data)}]
        def size(data):
            return sum(len(row['content']) for row in visible(data))
        quote_receipt = None
        if quote:
            from .quote_context import fit_packet
            packet, quote_receipt = fit_packet(packet, quote, system, model['max_input_chars'],measure=size)
        elif bounded_dialogue:
            packet = {**packet, 'dialogue': list(packet['dialogue'])}
            groups=iter(dialogue_groups if dialogue_groups is not None else [[row['id']] for row in packet['dialogue']])
            for group in groups:
                if size(packet)<=model['max_input_chars']:
                    break
                omitted=set(group)
                packet['dialogue']=[row for row in packet['dialogue'] if row['id'] not in omitted]
        messages=visible(packet)
        if sum(len(m['content']) for m in messages)>model['max_input_chars']:
            raise RuntimeErrorBase('private_reply_input_budget_exceeded')
        from .provider_policy import is_private_compatible_writer
        if self.compatible_writer and is_private_compatible_writer(model):
            model=model|{'_private_writer_stream':True}
        request,_=build_request(model,messages)
        if request.get('tools') or request.get('tool_choice'):
            raise RuntimeErrorBase('private_reply_tools_forbidden')
        if role is not None:
            from .role_authority import check_system,digest
            from .provider_policy import is_anthropic_relay_writer, is_gemini_relay_writer
            wire_messages = request.get('messages')
            if is_anthropic_relay_writer(model):
                wire_messages = [{'role':'system','content':request['system']},*wire_messages]
            elif is_gemini_relay_writer(model):
                parts = request['systemInstruction']['parts']
                wire_messages = [{'role':'system','content':parts[0]['text']}] if len(parts)==1 else None
            check_system(wire_messages,digest(role.system))
        return model, packet, messages, request, long, quote_receipt, bounded_dialogue

    async def _reply(self,model,attempt,packet,*,reviewed_role=None):
        role=packet.get('_reviewed_role')
        if reviewed_role is not None and role!=reviewed_role:
            raise RuntimeErrorBase('private_writer_role_review_required')
        if role is not None and packet.get('phase')=='main' and packet.get('_history_sources') is None:
            raise RuntimeErrorBase('writer_history_binding_required')
        model, packet, messages, request, long, quote_receipt, bounded_dialogue = self._prepare_reply(model, packet)
        identity=None
        if role is not None:
            identity=role.identity_receipt
            model=model|{'_qq_writer_system_sha256':identity['system_sha256']}
        from .provider_policy import is_openrouter_writer,is_anthropic_relay_writer,is_gemini_relay_writer,is_chat_relay_writer
        hydrogen = is_openrouter_writer(model)
        relay = is_anthropic_relay_writer(model)
        gemini = is_gemini_relay_writer(model)
        chat_relay = is_chat_relay_writer(model)
        if chat_relay:
            from .chat_relay import complete
            response=await complete(model,request)
        elif gemini:
            from .gemini_relay import complete
            response=await complete(model,request)
        elif relay:
            from .anthropic_relay import complete
            response=await complete(model,request)
        else:
            response=await (self.hydrogen_writer if hydrogen else self.writer).complete(model,messages)
        raw,usage=response
        usage=dict(usage or {},requested_model=model['name'])
        if quote_receipt:
            usage['quote_window'] = quote_receipt
        elif bounded_dialogue:
            usage['dialogue_message_ids'] = [row['id'] for row in packet['dialogue']]
        if hydrogen:
            from .generation_retry import safe_diagnostics
            usage['writer_transport'] = safe_diagnostics(getattr(response,'diagnostics',None))
        elif relay or gemini or chat_relay:
            usage['writer_transport'] = response.diagnostics
        if identity is not None:
            usage['writer_identity']=identity
        if identity is not None or len(messages)>2 or self.notice_context_profiles and packet.get('phase')=='search_notice':
            from .archive import fingerprint
            usage['request_sha256']=fingerprint(request)
        echoed=(getattr(response,'diagnostics',None) or {}).get('requested_model_echoed')
        if self.compatible_writer and type(echoed) is bool:
            usage['requested_model_echoed']=echoed
        result=raw,usage
        if not long:return result
        raw,usage=result
        def unique(items):
            obj=dict(items)
            if len(obj)!=len(items):raise ValueError('duplicate_long_reply_field')
            return obj
        try:slots=json.loads(raw,object_pairs_hook=unique)
        except ValueError:slots=raw
        return slots,dict(usage or {},long_receipt_sha256=sha256(raw.encode()).hexdigest())

def registered(config):
    legacy=config.paths.home/'private/ordinary-reply'
    if (legacy/'registration.json').exists() or (legacy/'retired.json').exists():
        raise RuntimeErrorBase('pcar_legacy_private_assembly_incompatible')
    root=config.paths.home/'private/direct-reply-06'
    marker=root/'registration.json'
    if not marker.is_file():
        return None
    grant=json.loads(marker.read_bytes())
    digest=grant.get('sha256')
    if (grant.get('format')!=ASSEMBLY_FORMAT or not isinstance(digest,str)
            or not re.fullmatch('[0-9a-f]{64}',digest)):
        raise RuntimeErrorBase('private_chat_review_version_changed')
    return ReviewedPrivateChatProviders(config,root/(digest+'.json'),digest)


def _registration_lock(config):
    from .instance import InstanceLock
    return closing(InstanceLock(config.paths.home/'runtime/private-reply-registration.lock'))


def retire(config):
    from .migration import _offline
    with _registration_lock(config),_offline(config.paths):
        (config.paths.home/'private/direct-reply-06/registration.json').unlink(missing_ok=True)


def register(config,path,reviewed_sha256):
    from .character_embedding import private_directory
    from .config import atomic_json
    with _registration_lock(config):
        raw=Path(path).read_bytes()
        if sha256(raw).hexdigest()!=reviewed_sha256:
            raise RuntimeErrorBase('private_chat_review_version_changed')
        if json.loads(raw).get('format')!=ASSEMBLY_FORMAT:
            raise RuntimeErrorBase('pcar_legacy_private_assembly_incompatible')
        root=private_directory(config.paths.home,config.paths.home/'private/direct-reply-06')
        target=root/(reviewed_sha256+'.json')
        if not target.exists():
            with NamedTemporaryFile(dir=root,delete=False) as output:
                output.write(raw)
                output.flush()
                os.fsync(output.fileno())
            os.replace(output.name,target)
        provider=ReviewedPrivateChatProviders(config,target,reviewed_sha256)
        from contextlib import nullcontext
        from .migration import _offline
        from .storage import Store
        with _offline(config.paths) if provider.context_search else nullcontext():
            store=Store(config.paths)
            if provider.context_search and store.path.is_file():
                with store.connection() as db:
                    if db.execute("SELECT 1 FROM turns WHERE status IN ('queued','running') AND cancelled_at IS NULL LIMIT 1").fetchone():
                        raise RuntimeErrorBase('context_search_drain_required')
                    for table in ('private_reply_nodes','private_reply_attempts','private_lookup_calls'):
                        if db.execute(f"SELECT 1 FROM {table} WHERE state='sending' LIMIT 1").fetchone():
                            raise RuntimeErrorBase('context_search_drain_required')
            atomic_json(root/'registration.json',{'format':ASSEMBLY_FORMAT,'sha256':provider.version,
                       'instance':config.load()['instance_id'],'conversation_bubble_personas':provider.bundle['scope']['personas']},durable=True)


if __name__=='__main__':
    import argparse
    from .config import ConfigStore
    from .paths import RuntimePaths
    parser=argparse.ArgumentParser()
    parser.add_argument('--home',required=True,type=Path)
    action=parser.add_mutually_exclusive_group(required=True)
    action.add_argument('--bundle',type=Path)
    action.add_argument('--retire',action='store_true')
    parser.add_argument('--reviewed-sha256')
    args=parser.parse_args()
    config=ConfigStore(RuntimePaths(args.home.resolve()))
    if args.retire:
        retire(config)
    elif args.reviewed_sha256:
        register(config,args.bundle,args.reviewed_sha256)
    else:
        parser.error('--bundle requires --reviewed-sha256')
