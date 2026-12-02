"""Local, reviewed OpenRouter writer selection for the private desktop route."""
import json
import re

from .archive import fingerprint
from .models import RuntimeErrorBase
from .security import protect

DS = 'ds_pro'
HYDROGEN = 'openrouter_hydrogen'
ARGON = 'openrouter_gemini_4_argon'
GROK = 'openrouter_grok_420'
GROK_47 = 'openrouter_grok_47'
GEMINI_25_PRO = 'openrouter_gemini_25_pro'
GEMINI_38_FLASH = 'openrouter_gemini_38_flash'
RELAY_SONNET = 'relay_sonnet_55'
RELAY_OPUS = 'relay_opus_55'
RELAY_GEMINI = 'relay_gemini_38_flash'
RELAY_ARGON = 'relay_gemini_4_argon'
RELAY_KIMI = 'relay_kimi_31_pro'
URL = 'https://openrouter.ai/api/v1'
RELAY_URL = 'https://e-flowcode.cc/v1'
RELAY_GEMINI_URL = 'https://e-flowcode.cc/v1beta'
RELAY_MODEL = 'claude-sonnet-5-5'
RELAY_OPUS_MODEL = 'claude-opus-5-5'
RELAY_GEMINI_MODEL = 'gemini-3.8-flash'
RELAY_ARGON_MODEL = 'gemini-4-argon'
RELAY_KIMI_MODEL = 'kimi-k3.1-pro'
MODEL = 'google/gemini-4-hydrogen'
ARGON_MODEL = 'google/gemini-4-argon'
GROK_MODEL = 'x-ai/grok-4.20'
GROK_47_MODEL = 'x-ai/grok-4.7'
GEMINI_25_PRO_MODEL = 'google/gemini-2.5-pro'
GEMINI_38_FLASH_MODEL = 'google/gemini-3.8-flash'
WRITERS = {HYDROGEN: MODEL, ARGON: ARGON_MODEL, GROK: GROK_MODEL, GROK_47: GROK_47_MODEL,
           GEMINI_25_PRO: GEMINI_25_PRO_MODEL, GEMINI_38_FLASH: GEMINI_38_FLASH_MODEL,
           RELAY_SONNET: RELAY_MODEL, RELAY_OPUS: RELAY_OPUS_MODEL, RELAY_GEMINI: RELAY_GEMINI_MODEL,
           RELAY_ARGON: RELAY_ARGON_MODEL, RELAY_KIMI: RELAY_KIMI_MODEL}
RELAY_MODELS = (RELAY_MODEL, RELAY_OPUS_MODEL)
GEMINI_RELAY_MODELS = (RELAY_GEMINI_MODEL, RELAY_ARGON_MODEL)
CHAT_RELAY_MODELS = (RELAY_KIMI_MODEL,)
RESPONSE_MODELS = {
    MODEL: (MODEL,),
    ARGON_MODEL: (ARGON_MODEL,'google/gemini-4-argon-20261013'),
    GROK_MODEL: (GROK_MODEL, 'x-ai/grok-4.20-20260309'),
    GROK_47_MODEL: (GROK_47_MODEL, 'x-ai/grok-4.7-20260916'),
    GEMINI_25_PRO_MODEL: (GEMINI_25_PRO_MODEL,),
    GEMINI_38_FLASH_MODEL: (GEMINI_38_FLASH_MODEL, 'google/gemini-3.8-flash-20260902'),
}
DEFAULTS = {'active': DS, 'enabled': False, 'encrypted_key': '', 'review': None}
MARKER = '_main_reply'
CONTRACT = 'openrouter-hydrogen-v1'
GROK_CONTRACT = 'openrouter-grok-420-v1'
GROK_47_CONTRACT = 'openrouter-grok-47-v1'
GEMINI_25_PRO_CONTRACT = 'openrouter-gemini-25-pro-v1'
GEMINI_38_FLASH_CONTRACT = 'openrouter-gemini-38-flash-v1'
RELAY_CONTRACT = 'ef-anthropic-sonnet-55-v1'
RELAY_GEMINI_CONTRACT = 'ef-gemini-38-flash-v1'
RELAY_ARGON_CONTRACT = 'ef-gemini-4-argon-v1'
RELAY_KIMI_CONTRACT = 'ef-chat-kimi-31-pro-v1'
WRITER_CONTRACTS = {MODEL: CONTRACT, ARGON_MODEL: 'openrouter-gemini-4-argon-v1', GROK_MODEL: GROK_CONTRACT, GROK_47_MODEL: GROK_47_CONTRACT,
                    GEMINI_25_PRO_MODEL: GEMINI_25_PRO_CONTRACT,
                    GEMINI_38_FLASH_MODEL: GEMINI_38_FLASH_CONTRACT, RELAY_MODEL: RELAY_CONTRACT,
                    RELAY_OPUS_MODEL: RELAY_CONTRACT, RELAY_GEMINI_MODEL: RELAY_GEMINI_CONTRACT,
                    RELAY_ARGON_MODEL: RELAY_ARGON_CONTRACT, RELAY_KIMI_MODEL: RELAY_KIMI_CONTRACT}


CONTRACTS = {name: WRITER_CONTRACTS[name] for name in RESPONSE_MODELS}


def settings(cfg):
    return cfg.get('main_reply', DEFAULTS)


def validate(value):
    review = value.get('review') if isinstance(value, dict) else None
    if (not isinstance(value, dict) or set(value) not in (set(DEFAULTS),set(DEFAULTS)|{'writer'})
            or value.get('writer',HYDROGEN) not in tuple(WRITERS)
            or value['active'] not in (DS,value.get('writer',HYDROGEN)) or type(value['enabled']) is not bool
            or not isinstance(value['encrypted_key'], str)
            or review is not None and not re.fullmatch('[a-f0-9]{64}', review if isinstance(review,str) else '')):
        raise RuntimeErrorBase('main_reply_configuration_invalid')


def registered_bundle(config, cfg):
    path = config.paths.home/'private/direct-reply-06/registration.json'
    if (path.parent/'retired.json').exists() or not path.is_file():
        return None
    try:
        record = json.loads(path.read_bytes())
    except (OSError, ValueError):
        return None
    if not isinstance(record, dict):
        return None
    digest = record.get('sha256')
    if (record.get('instance') == cfg['instance_id'] and isinstance(digest,str)
            and re.fullmatch('[a-f0-9]{64}',digest) and path.with_name(digest+'.json').is_file()):
        return digest
    return None


def writer(cfg, *, stream=True):
    name = WRITERS[settings(cfg).get('writer',HYDROGEN)]
    base_url = RELAY_URL if name in RELAY_MODELS+CHAT_RELAY_MODELS else RELAY_GEMINI_URL if name in GEMINI_RELAY_MODELS else URL
    model = dict(base_url=base_url,name=name,encrypted_key=settings(cfg)['encrypted_key'],
                timeout=180, max_tokens=8192, max_input_chars=cfg['model']['max_input_chars'],
                hourly_limit=cfg['model']['hourly_limit'])
    if base_url==URL:
        model['_openrouter_stream']=stream
    return model


def review_binding(cfg, digest):
    limits = {key:value for key,value in writer(cfg).items() if key!='hourly_limit'}
    return fingerprint([cfg['instance_id'], digest, writer_contract(limits), limits])


def writer_contract(model):
    return WRITER_CONTRACTS[model['name']]


def available(config, cfg):
    from .provider_policy import is_official_deepseek
    if not is_official_deepseek(cfg['model']):
        return None
    relay_models = RELAY_MODELS + GEMINI_RELAY_MODELS + CHAT_RELAY_MODELS
    allowed = ('deepseek-v4-pro','deepseek-flash') if writer(cfg)['name'] in relay_models else ('deepseek-v4-pro',)
    if cfg['model']['name'] not in allowed:
        return None
    value = settings(cfg)
    digest = registered_bundle(config, cfg) if value['enabled'] and value['encrypted_key'] else None
    return digest if digest and value['review'] == review_binding(cfg, digest) else None


def validate_assembly(config, cfg, digest):
    from .ordinary_providers import registered
    adapter=registered(config)
    if (adapter is None or adapter.version!=digest
            or adapter.bundle.get('main')!={key:cfg['model'][key] for key in ('base_url','name')}
            or adapter.bundle.get('scope',{}).get('instance')!=cfg['instance_id']
            or not adapter.notice_model()):
        raise RuntimeErrorBase('main_reply_assembly_unavailable')


def update(config, cfg, change):
    from .config import same_credential
    keys = {'active', 'enabled', 'api_key', 'reviewed_bundle'}
    if not isinstance(change,dict) or not set(change) <= keys:
        raise RuntimeErrorBase('main_reply_configuration_invalid')
    value = dict(settings(cfg))
    cfg['main_reply'] = value
    if 'api_key' in change:
        secret = change['api_key']
        if not isinstance(secret,str) or any(c.isspace() for c in secret):
            raise RuntimeErrorBase('main_reply_key_invalid')
        new_key = protect(secret) if secret else ''
        if not same_credential(value['encrypted_key'], new_key):
            value.update(encrypted_key=new_key, review=None)
    value.update({k:change[k] for k in ('active','enabled') if k in change})
    select_writer = change.get('active') in tuple(WRITERS)
    if select_writer and change['active'] != value.get('writer',HYDROGEN):
        value.update(writer=change['active'],review=None)
    if 'reviewed_bundle' in change:
        digest = registered_bundle(config,cfg)
        if not digest or change['reviewed_bundle'] != digest or not value['encrypted_key']:
            raise RuntimeErrorBase('main_reply_assembly_unavailable')
        validate_assembly(config,cfg,digest)
        value['review'] = review_binding(cfg,digest)
    validate(value)
    if select_writer:
        digest=available(config,cfg)
        if not digest:
            raise RuntimeErrorBase('main_reply_assembly_unavailable')
        if 'reviewed_bundle' not in change:
            validate_assembly(config,cfg,digest)


def admit(config, cfg, route):
    if settings(cfg)['active']==DS:
        return None
    if route != 'pcar-direct-private-06':
        raise RuntimeErrorBase('main_reply_private_route_required')
    return binding(config,cfg)


def binding(config, cfg):
    digest = available(config,cfg)
    if not digest:
        raise RuntimeErrorBase('main_reply_assembly_unavailable')
    model = writer(cfg)
    return {'bundle':digest,'writer':fingerprint([writer_contract(model),model])}


def resolve(config, cfg, accepted):
    if accepted != binding(config,cfg):
        raise RuntimeErrorBase('private_reply_model_changed')
    return writer(cfg)


def status(config, cfg):
    value = settings(cfg)
    model = writer(cfg)
    return {'active':value['active'], 'enabled':value['enabled'],
            'has_key':bool(value['encrypted_key']), 'ready':bool(available(config,cfg)),
            'bundle':registered_bundle(config,cfg), 'endpoint':model['base_url'], 'model':model['name']}


def retry_not_before(value):
    import time
    from email.utils import parsedate_to_datetime
    if not value:
        return None
    try:
        if re.fullmatch('[0-9]{1,12}',value):
            return time.time()+int(value)
        date=parsedate_to_datetime(value)
        return date.timestamp() if date.tzinfo else None
    except (ValueError,TypeError,OverflowError,OSError):
        return None


def cli():
    import argparse
    import getpass
    import warnings
    from pathlib import Path
    from .config import ConfigStore
    from .paths import RuntimePaths
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--home',required=True,type=Path)
    parser.add_argument('--key',action='store_true',help='Read the candidate key from a masked local prompt.')
    parser.add_argument('--reviewed-bundle',help='Approve this exact existing bundle for the candidate writer.')
    parser.add_argument('--select',choices=(DS,*WRITERS))
    parser.add_argument('--authorize-persona',help='Record the selected protected persona’s approved writer recipient.')
    args = parser.parse_args()
    config = ConfigStore(RuntimePaths(args.home.resolve()))
    changes = {}
    if args.key:
        with warnings.catch_warnings():
            warnings.simplefilter('error',getpass.GetPassWarning)
            secret = getpass.getpass('OpenRouter API Key: ')
        if not secret:
            parser.error('A nonempty key is required.')
        changes.update(api_key=secret,enabled=True)
    if args.reviewed_bundle:
        changes['reviewed_bundle'] = args.reviewed_bundle
    if args.select:
        changes['active'] = args.select
    public = config.update({'main_reply':changes})['main_reply'] if changes else status(config,config.load())
    if args.authorize_persona:
        from .private_personas import PrivatePersonas, OPENROUTER_WRITER_PERMISSION, provider_identity
        from .storage import Store
        from .models import identifier
        cfg=config.load()
        binding(config,cfg)
        PrivatePersonas(config.paths).authorize_model(Store(config.paths),args.authorize_persona,
            OPENROUTER_WRITER_PERMISSION,provider_identity(writer(cfg)),identifier())
    print(json.dumps(public))


if __name__ == '__main__':
    cli()
