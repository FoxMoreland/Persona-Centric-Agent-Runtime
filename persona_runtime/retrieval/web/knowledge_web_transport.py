"""Shared official JSON transport for read-only DeepSeek tools."""
import asyncio
from decimal import Decimal
import json
import time
import aiohttp
from persona_runtime.providers.contracts import ModelError
from persona_runtime.providers.client import model_tls_context
from persona_runtime.providers.contracts import ModelCompletion
from persona_runtime.foundation.security import unprotect


async def official_json_post(stage,args,model,*,external=False):
    """One attempt, no redirects or replay. The target is never a Fetch URL."""
    from persona_runtime.channels.desktop.desktop_activation import admit, unauthorized
    admit()
    if external:
        from persona_runtime.providers.deepseek_native_contract import official_endpoint
        try:
            completion_endpoint=official_endpoint(model)
        except ValueError:
            raise ModelError('web_official_account_required',diagnostics={'request_headers_sent':False}) from None
    if stage in ('search','fetch'):
        endpoint='https://api.deepseek.com/v1/tools/'+stage
    elif stage=='flash' and external:
        endpoint=completion_endpoint
    else:
        raise ModelError('web_tool_stage_invalid',diagnostics={'request_headers_sent':False})
    from persona_runtime.providers.network_proxy import outbound_proxy
    proxy=outbound_proxy(endpoint)
    sent=False;status=None;started=time.monotonic()
    if stage=='fetch':
        from persona_runtime.retrieval.knowledge_general import public_url
        args=dict(args,url=public_url(args['url']))
    # The client connects only to the fixed provider endpoint above. Public
    # hostname resolution and remote-fetch isolation are handled by that service.
    async def headers_sent(*_):
        nonlocal sent
        sent=True
    trace=aiohttp.TraceConfig();trace.on_request_headers_sent.append(headers_sent)
    def timing():
        return round((time.monotonic()-started)*1000,3)
    def diagnostics():
        return {'request_headers_sent':sent,'response_headers_received':status is not None,
                'http_status':status,'read_only_tool':stage!='flash',
                'network_route':'system_proxy','elapsed_ms':timing()}
    try:
        try:
            key=unprotect(model['encrypted_key'])
        except (OSError,ValueError,TypeError):
            if not external:
                raise
            raise ModelError('web_credential_unavailable') from None
        if external:
            values=(key, model['encrypted_key'])
            if not key:
                raise ModelError('web_credential_unavailable')
            serialized=json.dumps(args,ensure_ascii=False)
            if any(value and value in serialized for value in values):
                raise ModelError('web_credential_in_payload')
        timeout=aiohttp.ClientTimeout(total=max(.001,model['timeout']-(time.monotonic()-started)))
        async with aiohttp.ClientSession(timeout=timeout,connector=aiohttp.TCPConnector(ssl=model_tls_context()),trust_env=False,trace_configs=[trace]) as client:
            async with client.post(endpoint,json=args,headers={'Authorization':'Bearer '+key,
                    'Content-Type':'application/json'},allow_redirects=False,proxy=proxy) as response:
                status=response.status
                if status == 401:
                    unauthorized(model)
                raw=bytearray()
                async for piece in response.content.iter_chunked(65536):
                    raw.extend(piece)
                    if len(raw)>8*1024**2:raise ModelError('web_response_too_large')
                if external and any(value and value.encode('utf-8') in raw for value in values):
                    raise ModelError('web_credential_in_response')
                return bytes(raw),diagnostics()
    except ModelError as error:
        error.diagnostics={**diagnostics(),**(error.diagnostics or {})}
        raise
    except (aiohttp.ClientError,TimeoutError):
        code='provider_network_error' if not sent and status is None else 'web_transport_unconfirmed'
        raise ModelError(code,diagnostics=diagnostics()) from None
    except asyncio.CancelledError as error:
        error.diagnostics=diagnostics()
        raise
    except (ValueError,UnicodeError):
        raise ModelError('web_transport_unconfirmed',diagnostics=diagnostics()) from None


async def request(stage,args,model):
    raw,diagnostics=await official_json_post(stage,args,model)
    status=diagnostics['http_status']
    try:
        body=raw.decode('utf-8')
        if status!=200:
            error=ModelError('web_http_'+str(status),usage={'tool':stage,'http_status':status,'billable':False,
                'estimated_amount_cny':'0','currency':'CNY','price_version':'deepseek-cny-2026-11-15','network_route':'system_proxy'},
                diagnostics=diagnostics)
            error.tool_response=body
            raise error
        data=json.loads(body)
    except ModelError:
        raise
    except (ValueError,UnicodeError):
        raise ModelError('web_transport_unconfirmed',diagnostics=diagnostics) from None
    billable=bool(data.get('results')) if stage=='search' else bool(data.get('content'))
    usage={'tool':stage,'http_status':200,'billable':billable,
        'estimated_amount_cny':str(Decimal('0.005') if billable else Decimal('0')),
        'currency':'CNY','price_version':'deepseek-cny-2026-11-15',
        'network_route':'system_proxy','pricing_source':'https://api-docs.deepseek.com/zh-cn/quick_start/pricing/',
        'amount_is_estimate':True,'elapsed_ms':diagnostics['elapsed_ms']}
    return ModelCompletion(body,usage,diagnostics)
