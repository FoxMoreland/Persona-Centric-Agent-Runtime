"""Chat Completions transport for the configured Kimi relay writer."""
from .anthropic_relay import complete_json
from .chat import ModelCompletion, ModelError
from .main_reply import RELAY_KIMI_CONTRACT, RELAY_KIMI_MODEL, RELAY_URL
from .provider_policy import is_chat_relay_writer

ENDPOINT = RELAY_URL+'/chat/completions'


def build(model,messages):
    if (not is_chat_relay_writer(model) or len(messages)!=2
            or [m.get('role') for m in messages]!=['system','user']
            or any(not isinstance(m.get('content'),str) for m in messages)):
        raise ValueError('relay_chat_contract_invalid')
    return {'model':model['name'],'messages':messages,'max_tokens':model['max_tokens'],'stream':False}, {
        'profile':RELAY_KIMI_CONTRACT,'response_format':'text'}


def parse(data,diagnostics):
    if not isinstance(data,dict):
        raise ModelError('provider_invalid_response',diagnostics=diagnostics)
    version=data.get('model')
    if version not in (None,'',RELAY_KIMI_MODEL):
        raise ModelError('provider_unexpected_response_model',diagnostics=diagnostics)
    if data.get('error'):
        raise ModelError('provider_aborted',diagnostics={**diagnostics,'provider_terminal_error':True})
    choices=data.get('choices')
    if not isinstance(choices,list) or len(choices)!=1 or not isinstance(choices[0],dict):
        raise ModelError('provider_invalid_response',diagnostics=diagnostics)
    choice=choices[0]
    finish=choice.get('finish_reason')
    if finish!='stop':
        code={'length':'provider_output_truncated','content_filter':'provider_content_filtered',
              'tool_calls':'provider_tool_call_not_supported'}.get(finish,'provider_invalid_response')
        raise ModelError(code,diagnostics={**diagnostics,'provider_terminal_error':True})
    message=choice.get('message')
    if not isinstance(message,dict) or message.get('tool_calls') or message.get('function_call'):
        raise ModelError('provider_invalid_response',diagnostics=diagnostics)
    body=message.get('content')
    if not isinstance(body,str) or not body.strip():
        raise ModelError('provider_empty_response',diagnostics=diagnostics)
    usage=data.get('usage')
    counters={k:usage[k] for k in ('prompt_tokens','completion_tokens','total_tokens')
              if isinstance(usage,dict) and type(usage.get(k)) is int and usage[k]>=0}
    details=usage.get('completion_tokens_details') if isinstance(usage,dict) else None
    if isinstance(details,dict) and type(details.get('reasoning_tokens')) is int and details['reasoning_tokens']>=0:
        counters['reasoning_tokens']=details['reasoning_tokens']
    return ModelCompletion(body,counters,{**diagnostics,'response_model':version or None,'finish_reason':'stop'})


async def complete(model,payload):
    if not is_chat_relay_writer(model) or payload.get('model')!=model['name']:
        raise ModelError('relay_chat_contract_invalid')
    return await complete_json(model,payload,ENDPOINT,'Authorization',{},RELAY_KIMI_CONTRACT,parse,auth_prefix='Bearer ')
