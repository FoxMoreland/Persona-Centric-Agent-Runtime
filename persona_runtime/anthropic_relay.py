"""Messages transport for the configured Claude private-reply writer."""
import json
import re
import time

import aiohttp

from .chat import ModelCompletion, ModelError, model_tls_context
from .main_reply import RELAY_CONTRACT, RELAY_MODELS, RELAY_URL
from .network_proxy import outbound_proxy
from .provider_policy import is_anthropic_relay_writer
from .security import unprotect


def build(model, messages):
    if (not is_anthropic_relay_writer(model) or len(messages)!=2
            or [message.get('role') for message in messages]!=['system','user']):
        raise ValueError('relay_messages_contract_invalid')
    system, prompt = (message['content'] for message in messages)
    if not isinstance(system,str) or not isinstance(prompt,str):
        raise ValueError('relay_messages_contract_invalid')
    payload = {'model':model['name'],'system':system,'messages':[{'role':'user','content':prompt}],
               'max_tokens':model['max_tokens'],'stream':False}
    return payload, {'profile':RELAY_CONTRACT,'response_format':'text'}


def parse(result, diagnostics, expected_model):
    if not isinstance(result,dict) or result.get('type')!='message' or result.get('role')!='assistant':
        raise ModelError('provider_invalid_response',diagnostics=diagnostics)
    usage = result.get('usage')
    usage = usage if isinstance(usage,dict) else {}
    counters = {k:usage[k] for k in ('input_tokens','output_tokens','cache_creation_input_tokens','cache_read_input_tokens')
                if type(usage.get(k)) is int and usage[k]>=0}
    if expected_model not in RELAY_MODELS or result.get('model')!=expected_model:
        raise ModelError('provider_unexpected_response_model',usage=counters,diagnostics=diagnostics)
    finish = result.get('stop_reason')
    if finish not in ('end_turn','stop_sequence'):
        code = {'max_tokens':'provider_output_truncated','refusal':'provider_content_filtered',
                'tool_use':'provider_tool_call_not_supported'}.get(finish,'provider_invalid_response')
        raise ModelError(code,usage=counters,diagnostics={**diagnostics,'provider_terminal_error':True})
    blocks = result.get('content')
    if not isinstance(blocks,list) or any(not isinstance(block,dict) for block in blocks):
        raise ModelError('provider_invalid_response',usage=counters,diagnostics=diagnostics)
    text = ''.join(b['text'] for b in blocks if b.get('type')=='text' and isinstance(b.get('text'),str))
    if not text.strip():
        raise ModelError('provider_empty_response',usage=counters,diagnostics=diagnostics)
    if 'input_tokens' in counters:
        counters['prompt_tokens'] = sum(counters.get(field,0) for field in
                                        ('input_tokens','cache_creation_input_tokens','cache_read_input_tokens'))
    if 'output_tokens' in counters:
        counters['completion_tokens'] = counters['output_tokens']
    return ModelCompletion(text,counters,{**diagnostics,'response_model':expected_model,'finish_reason':finish})


def error_metadata(raw):
    try:
        result=json.loads(raw)
        error=result.get('error',{})
        if not isinstance(error,dict):
            return {}
    except (ValueError,AttributeError):
        return {}
    info={}
    for field in ('type','code','param'):
        value=error.get(field)
        if isinstance(value,str) and re.fullmatch(r'[a-zA-Z_][a-zA-Z0-9_.-]{0,63}',value):
            info[field]=value
    message=error.get('message')
    if isinstance(message,str):
        categories={
            'max_tokens':r'max.?tokens|output.{0,16}limit',
            'context_limit':r'context.{0,16}(?:length|limit)|too many tokens',
            'stream':r'stream(?:ing)?',
            'messages':r'\bmessages?\b',
            'system':r'\bsystem\b',
            'model_or_channel':r'\b(?:model|channel)\b|模型|渠道',
            'authentication':r'access denied|unauthorized|authentication|invalid api key|鉴权',
            'quota':r'quota|balance|credits?|余额|额度',
            'unsupported':r'unsupported|not support|not allowed|不支持',
        }
        info['parameter_categories']=[name for name,pattern in categories.items() if re.search(pattern,message,re.I)]
    return info


async def complete(model, payload):
    if not is_anthropic_relay_writer(model) or payload.get('model')!=model['name']:
        raise ModelError('relay_messages_contract_invalid')
    return await complete_json(model,payload,RELAY_URL+'/messages','x-api-key',
                               {'anthropic-version':'2023-06-01'},RELAY_CONTRACT,
                               lambda data,diagnostics:parse(data,diagnostics,model['name']))


async def complete_json(model, payload, url, auth_header, headers, profile, parse_response, *, auth_prefix=''):
    from .desktop_activation import admit
    admit()
    started = time.monotonic()
    transport = {'transport_profile':profile,'request_headers_sent':False,'response_headers_received':False}
    trace = aiohttp.TraceConfig()

    async def sent(*_):
        transport['request_headers_sent']=True

    trace.on_request_headers_sent.append(sent)
    try:
        key = unprotect(model['encrypted_key'])
        headers = {**headers,auth_header:auth_prefix+key}
        async with aiohttp.ClientSession(trust_env=False,trace_configs=[trace],
                timeout=aiohttp.ClientTimeout(total=model['timeout']),
                connector=aiohttp.TCPConnector(ssl=model_tls_context())) as session:
            async with session.post(url,json=payload,headers=headers,proxy=outbound_proxy(url),allow_redirects=False) as response:
                transport.update(response_headers_received=True,http_status=response.status)
                if response.status!=200:
                    evidence=error_metadata(await response.content.read(65536))
                    raise ModelError(f'provider_http_{response.status}',usage={'provider_error':evidence},
                                     diagnostics=transport)
                raw = bytearray()
                async for chunk in response.content.iter_chunked(65536):
                    raw.extend(chunk)
                    if len(raw)>2*1024*1024:
                        raise ModelError('provider_response_too_large',diagnostics=transport)
                transport['elapsed_ms']=round((time.monotonic()-started)*1000,3)
                return parse_response(json.loads(raw),transport)
    except ModelError:
        raise
    except TimeoutError:
        raise ModelError('provider_timeout',diagnostics=transport) from None
    except (aiohttp.ClientError,OSError):
        raise ModelError('provider_network_error',diagnostics=transport) from None
    except (ValueError,TypeError):
        raise ModelError('provider_invalid_response',diagnostics=transport) from None
