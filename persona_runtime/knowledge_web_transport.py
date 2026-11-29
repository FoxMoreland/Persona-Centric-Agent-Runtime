"""Official read-only tool transport. Never receives a separate credential."""
import asyncio
from decimal import Decimal
import ipaddress
import json
import time
from urllib.parse import urlsplit
import aiohttp
from .chat import ModelError,model_tls_context,ModelCompletion
from .security import unprotect


async def request(stage,args,model):
    from .community import public_search_enabled
    if not public_search_enabled():
        raise ModelError('community_search_unavailable',diagnostics={'request_headers_sent':False})
    from .desktop_activation import admit, unauthorized
    admit()
    endpoint='https://api.deepseek.com/v1/tools/'+stage
    from .network_proxy import outbound_proxy, route_name
    proxy=outbound_proxy(endpoint)
    route=route_name(endpoint, proxy)
    sent=False;status=None;body=None;started=time.monotonic()
    if stage=='fetch':
        from .knowledge_general import public_url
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
        return {'request_headers_sent':sent,'http_status':status,'read_only_tool':True,
                'network_route':route,'elapsed_ms':timing()}
    try:
        timeout=aiohttp.ClientTimeout(total=max(.001,model['timeout']-(time.monotonic()-started)))
        async with aiohttp.ClientSession(timeout=timeout,connector=aiohttp.TCPConnector(ssl=model_tls_context()),trust_env=False,trace_configs=[trace]) as client:
            async with client.post(endpoint,json=args,headers={'Authorization':'Bearer '+unprotect(model['encrypted_key']),
                    'Content-Type':'application/json'},allow_redirects=False,proxy=proxy) as response:
                status=response.status
                if status == 401:
                    unauthorized(model)
                raw=bytearray()
                async for piece in response.content.iter_chunked(65536):
                    raw.extend(piece)
                    if len(raw)>8*1024**2:raise ModelError('web_response_too_large')
                body=raw.decode('utf-8')
                if status!=200:
                    error=ModelError('web_http_'+str(status),usage={'tool':stage,'http_status':status,'billable':False,
                        'estimated_amount_cny':'0','currency':'CNY','price_version':'deepseek-cny-2026-11-15','network_route':route},
                        diagnostics=diagnostics())
                    error.tool_response=body
                    raise error
                data=json.loads(body)
                billable=bool(data.get('results')) if stage=='search' else bool(data.get('content'))
                usage={'tool':stage,'http_status':200,'billable':billable,
                    'estimated_amount_cny':str(Decimal('0.005') if billable else Decimal('0')),
                    'currency':'CNY','price_version':'deepseek-cny-2026-11-15',
                    'network_route':route,'pricing_source':'https://api-docs.deepseek.com/zh-cn/quick_start/pricing/',
                    'amount_is_estimate':True,'elapsed_ms':timing()}
                return ModelCompletion(body,usage,diagnostics())
    except ModelError:raise
    except (aiohttp.ClientError,TimeoutError):
        if not sent and status is None:
            raise ModelError('provider_network_error',diagnostics={'request_headers_sent':False,
                             'response_headers_received':False,'network_route':route,'elapsed_ms':timing()}) from None
        raise ModelError('web_transport_unconfirmed',diagnostics=diagnostics()) from None
    except (ValueError,UnicodeError):
        raise ModelError('web_transport_unconfirmed',diagnostics=diagnostics()) from None
