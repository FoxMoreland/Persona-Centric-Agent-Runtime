"""Bind a QQ writer's system text to the two author-reviewed assets for its actual audience."""
import hashlib
import json
import re
from dataclasses import dataclass

from persona_runtime.persistence.archive import encoded,fingerprint
from persona_runtime.foundation.models import RuntimeErrorBase
from persona_runtime.channels.qq.qq_native_reply import full_local_audience


def digest(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def required(base,provider):
    return bool(base.get('qq_origin') and getattr(provider,'requires_reviewed_role',False))


def registration_path(config,base):
    from persona_runtime.characters.character_embedding import safe_path
    home=config.paths.home
    return safe_path(home,home/'private/writer-role'/(fingerprint([base['persona'],base['session']])+'.json'))


def registration(config,base,provider):
    path=registration_path(config,base)
    if not path.is_file():
        return None
    cfg=config.load()
    origin=base.get('qq_origin')
    if origin!={'bot':cfg['bot_qq'],'sender':cfg['owner_qq']} or not base['consent']['enabled']:
        raise RuntimeErrorBase('private_writer_role_scope_changed')
    audience=full_local_audience(config.paths,cfg,base['persona'],base['session'])
    if not audience or audience!=provider.audience or cfg['instance_id']!=base['instance']:
        raise RuntimeErrorBase('private_writer_role_scope_changed')
    try:
        record=json.loads(path.read_bytes())
        spec=record['spec']
        expected={'version':1,'scope':[base['instance'],base['persona'],base['session'],origin['bot'],origin['sender']],
                  'bundle':provider.version,'audience':audience,'shared':spec['shared'],'audience_text':spec['audience_text']}
        if spec!=expected or fingerprint(spec)!=record['digest']:
            raise ValueError()
        return record
    except (KeyError,TypeError,ValueError,OSError):
        raise RuntimeErrorBase('private_writer_role_scope_changed') from None


@dataclass(frozen=True)
class Projection:
    registration: str
    shared: str
    audience_text: str
    rendering: tuple = ()
    layout: str = ''

    @property
    def system(self):
        return '\n\n'.join((self.shared,self.audience_text,*self.rendering))

    @property
    def identity_receipt(self):
        return {'registration':self.registration,'system_sha256':digest(self.system),
                'shared_sha256':digest(self.shared),'audience_sha256':digest(self.audience_text)}


def project(config,base,provider,turn,expected=None):
    record=registration(config,base,provider)
    if not record or (expected is not None and expected!=record['digest']):
        raise RuntimeErrorBase('private_writer_role_review_required')
    try:
        profile=json.loads(turn['profile_snapshot'])
        shared=profile['core']['data']['introduction']
        audience=profile['expression']['data']['style']
        if (not isinstance(shared,str) or not isinstance(audience,str)
                or digest(shared)!=record['spec']['shared'] or digest(audience)!=record['spec']['audience_text']):
            raise ValueError()
    except (KeyError,TypeError,ValueError):
        raise RuntimeErrorBase('private_writer_role_snapshot_changed') from None
    return Projection(record['digest'],shared,audience)


def check_system(messages,expected):
    """Require the registered system message at the only privileged position."""
    if (not isinstance(messages,list) or not messages
            or not isinstance(messages[0],dict)
            or messages[0].get('role')!='system'
            or not isinstance(messages[0].get('content'),str) or digest(messages[0]['content'])!=expected
            or any(not isinstance(row,dict) or row.get('role') not in ('user','assistant') for row in messages[1:])):
        raise RuntimeErrorBase('private_writer_system_changed')


def require_receipt(role,usage):
    request_hash=usage.get('request_sha256') if isinstance(usage,dict) else None
    if (not isinstance(request_hash,str) or not re.fullmatch('[0-9a-f]{64}',request_hash)
            or usage.get('writer_identity')!=role.identity_receipt):
        raise RuntimeErrorBase('private_writer_identity_receipt_changed')


def render_registration(config,base,role,actions):
    from persona_runtime.characters.character_embedding import safe_path
    path=safe_path(config.paths.home,registration_path(config,base).with_suffix('.render.json'))
    if not path.is_file():
        return None
    try:
        record=json.loads(path.read_bytes())
        spec=record['spec']
        from persona_runtime.dialogue.replies.reply_presentation import LAYOUTS,ZONE
        keys={'version','role','actions','phase','system','text_sha256'}
        version=spec['version']
        if type(version) is not int or version not in (1,2):
            raise ValueError()
        if version==2:
            keys|={'layout','time_zone'}
            if spec['layout'] not in LAYOUTS or spec['time_zone']!=ZONE:
                raise ValueError()
        if (set(spec)!=keys or
                spec['phase']!='main' or spec['role']!=role or spec['actions']!=actions or not role or not actions
                or not isinstance(spec['system'],str) or not spec['system'].strip()
                or digest(spec['system'])!=spec['text_sha256'] or fingerprint(spec)!=record['digest']):
            raise ValueError()
        return record
    except (KeyError,TypeError,ValueError,OSError):
        raise RuntimeErrorBase('writer_render_contract_changed') from None


def attach_controls(role,registration,decision,proof):
    from dataclasses import replace
    from persona_runtime.dialogue.conversation_actions import OPTIONS,COMPILED
    from persona_runtime.dialogue.replies.private_reply_entry import ACTIONS
    if decision['action'] not in ACTIONS|COMPILED or proof['decision_hash']!=fingerprint(decision):
        raise RuntimeErrorBase('writer_render_contract_changed')
    requests=[]
    for i,item in enumerate(proof.get('requested_actions',()),1):
        if item['selected_effect'] not in OPTIONS or item['external_action_performed'] is not False:
            raise RuntimeErrorBase('writer_render_contract_changed')
        requests.append({'request_index':i,'available':item['selected_effect']!='unavailable','effect':item['selected_effect'],
                         'external_action_performed':False})
    # Only finite, service-verified states may enter the system role. Quotes and dialogue stay in the user packet.
    sources=[]
    for ref in (proof.get('research') or {}).get('transcript_receipts',()):
        state=ref.get('result',ref['state'])
        states={'found','ambiguous','no_match','exact_message_window','specialist_unavailable'}
        sources.append({'state':state if state in states else 'unverified'})
    control={'reply_action':decision['action'],'requests':requests,'conversation_recall':sources,
             'external_effect_receipts':[]}
    if (stance:=proof.get('dialogue_stance')) and stance['passage'] is not None:
        from persona_runtime.dialogue.dialogue_stance import resolve_passage
        passage=resolve_passage(role,stance['passage'])
        if passage!=decision['stance']:
            raise RuntimeErrorBase('dialogue_stance_source_changed')
        control['applicable_role_passage']=passage
    layout=registration['spec'].get('layout','')
    if layout:
        from persona_runtime.dialogue.replies import reply_presentation
        control.update(reply_presentation.control(proof['presentation_input'],layout))
    return replace(role,rendering=(registration['spec']['system'],encoded(control)),layout=layout)
