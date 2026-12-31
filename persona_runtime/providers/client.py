"""Chat Completions transport. Scheduling and persistence belong to the conversation."""

import asyncio
import json
import math
import time

import aiohttp

from persona_runtime.foundation.security import unprotect
from persona_runtime.providers.contracts import ModelCompletion, ModelError


def model_tls_context():
    import ssl
    import certifi

    context = ssl.create_default_context()
    context.load_verify_locations(cafile=certifi.where())
    return context


class ChatCompletionsClient:
    def __init__(
        self,
        *,
        ssl_context=None,
        allow_loopback_fixture=False,
        allow_private_compatible_writer=False,
        allow_openrouter_writer=False,
    ):
        self.ssl_context = ssl_context
        self.allow_loopback_fixture = allow_loopback_fixture
        self.allow_private_compatible_writer = allow_private_compatible_writer
        self.allow_openrouter_writer = allow_openrouter_writer

    async def route_reachable(self, model):
        """Check the configured route without sending headers, credentials or messages."""
        from urllib.parse import urlsplit
        from persona_runtime.providers.network_proxy import outbound_proxy
        from persona_runtime.providers.provider_policy import (
            require_generation_provider,
        )

        require_generation_provider(
            model,
            allow_loopback_fixture=self.allow_loopback_fixture,
            allow_private_compatible_writer=self.allow_private_compatible_writer,
            allow_openrouter_writer=self.allow_openrouter_writer,
        )
        try:
            route = urlsplit(outbound_proxy(model["base_url"]) or model["base_url"])
        except ModelError as error:
            if str(error) == "system_proxy_required":
                return False
            raise
        try:
            async with asyncio.timeout(2):
                _, writer = await asyncio.open_connection(
                    route.hostname,
                    route.port or (443 if route.scheme == "https" else 80),
                )
                writer.close()
                await writer.wait_closed()
            return True
        except (OSError, TimeoutError):
            return False

    async def complete(self, model, messages):
        from persona_runtime.channels.desktop.desktop_activation import (
            admit,
            unauthorized,
        )

        admit()
        if "_native_web_profile" in model:
            from persona_runtime.providers.deepseek_native_transport import (
                DeepSeekNativeClient,
            )

            return await DeepSeekNativeClient(ssl_context=self.ssl_context).complete(
                model, messages
            )
        if not model["base_url"] or not model["name"]:
            raise ModelError("model_not_configured")
        from persona_runtime.providers.provider_policy import (
            is_openrouter_writer,
            is_private_compatible_writer,
            require_generation_provider,
        )

        try:
            require_generation_provider(
                model,
                allow_loopback_fixture=self.allow_loopback_fixture,
                allow_private_compatible_writer=self.allow_private_compatible_writer,
                allow_openrouter_writer=self.allow_openrouter_writer,
            )
        except ValueError as error:
            raise ModelError(
                str(error),
                diagnostics={
                    "request_headers_sent": False,
                    "response_headers_received": False,
                },
            ) from None
        hydrogen = is_openrouter_writer(model)
        headers = {"Content-Type": "application/json"}
        if hydrogen and not model["encrypted_key"]:
            raise ModelError("model_not_configured")
        if model["encrypted_key"]:
            try:
                headers["Authorization"] = "Bearer " + unprotect(model["encrypted_key"])
            except (OSError, ValueError):
                if not hydrogen:
                    raise
                raise ModelError(
                    "model_not_configured", diagnostics={"request_headers_sent": False}
                ) from None
        from persona_runtime.providers.provider_compat import (
            build_request,
            endpoint,
            usage_fields,
            response_metadata,
            is_grok47,
            request_timeout,
        )

        try:
            payload, wire = build_request(model, messages)
            url = endpoint(model)
        except ValueError as error:
            raise ModelError(str(error)) from None
        if "_qq_writer_system_sha256" in model:
            from persona_runtime.characters.role_authority import check_system

            check_system(payload.get("messages"), model["_qq_writer_system_sha256"])
        # One configured end-to-end budget. A hidden shorter connection cap
        # used to fail 60-second requests after five seconds of DNS/TLS work.
        budget = request_timeout(model)
        timeout = (
            aiohttp.ClientTimeout(
                total=budget,
                connect=budget,
                sock_connect=budget,
                sock_read=budget,
                ceil_threshold=math.inf,
            )
            if payload["stream"]
            else aiohttp.ClientTimeout(
                total=budget, connect=budget, ceil_threshold=math.inf
            )
        )
        started = time.monotonic()
        transport = {
            "phase": "request_setup",
            "request_headers_sent": False,
            "response_headers_received": False,
        }
        trace = aiohttp.TraceConfig()

        async def connecting(*_):
            transport["phase"] = "connecting"

        async def connected(*_):
            transport["phase"] = "awaiting_headers"
            if hydrogen:
                transport["connection_ms"] = round(
                    (time.monotonic() - started) * 1000, 3
                )

        async def sent(*_):
            transport["request_headers_sent"] = True
            transport["phase"] = "awaiting_headers"

        trace.on_connection_create_start.append(connecting)
        trace.on_connection_create_end.append(connected)
        trace.on_request_headers_sent.append(sent)

        def diagnostic():
            result = {
                **transport,
                "timeout_seconds": budget,
                "elapsed_ms": round((time.monotonic() - started) * 1000, 3),
                "transport_profile": wire["profile"],
                "response_format": wire["response_format"],
                "thinking": wire["thinking"],
            }
            if wire.get("reasoning_effort"):
                result["reasoning_effort"] = wire["reasoning_effort"]
            if hydrogen:
                result.update(stream=payload["stream"], requested_model=model["name"])
            if wire.get("generation_version"):
                result.update(
                    generation_version=wire["generation_version"],
                    timeout_policy="none",
                    output_limit="omitted",
                    stream=True,
                    reasoning_effort=wire.get("reasoning_effort", "provider_default"),
                )
            return result

        # Keep the OS trust store and add the project's pinned public CA bundle
        # for every model purpose. Isolated probes and production use one path.
        from persona_runtime.providers.network_proxy import outbound_proxy

        proxy = outbound_proxy(url)
        transport["network_route"] = "system_proxy" if proxy else "local"
        connector = aiohttp.TCPConnector(ssl=self.ssl_context or model_tls_context())
        if budget is not None and model.get("_request_deadline") is not None:
            budget = min(
                budget, max(0.01, model["_request_deadline"] - time.monotonic() - 0.1)
            )
            timeout = aiohttp.ClientTimeout(
                total=budget, connect=budget, ceil_threshold=math.inf
            )
        try:
            async with aiohttp.ClientSession(
                timeout=timeout,
                trust_env=False,
                trace_configs=[trace],
                connector=connector,
            ) as client:
                async with client.post(
                    url,
                    headers=headers,
                    json=payload,
                    allow_redirects=False,
                    proxy=proxy,
                ) as response:
                    transport.update(
                        phase="reading_body", response_headers_received=True
                    )
                    if response.status != 200:
                        if response.status == 401:
                            unauthorized(model)
                        details = {**diagnostic(), "http_status": response.status}
                        if hydrogen and response.status == 429:
                            from persona_runtime.main_reply import retry_not_before

                            if until := retry_not_before(
                                response.headers.get("Retry-After")
                            ):
                                details["retry_not_before_epoch"] = until
                        raise ModelError(
                            f"provider_http_{response.status}", diagnostics=details
                        )
                    if payload["stream"]:
                        from persona_runtime.providers.chat_stream import read_stream

                        return await read_stream(
                            response, model, diagnostic, started=started
                        )
                    raw = bytearray()
                    async for chunk in response.content.iter_chunked(65536):
                        raw.extend(chunk)
                        if len(raw) > 2 * 1024 * 1024:
                            raise ModelError("provider_response_too_large")
                    transport["phase"] = "parsing_response"
                    data = json.loads(raw)
                    if isinstance(data, dict) and data.get("error") is not None:
                        usage = usage_fields(
                            data.get("usage"),
                            deepseek=wire["profile"] == "deepseek-chat-v1",
                            grok=is_grok47(model),
                            openrouter=hydrogen,
                        )
                        raise ModelError(
                            "provider_aborted",
                            usage=usage,
                            diagnostics={
                                **diagnostic(),
                                "http_status": response.status,
                                "provider_terminal_error": True,
                            },
                        )
                    choice = data["choices"][0]
                    if hydrogen and (
                        len(data["choices"]) != 1 or choice.get("index", 0) != 0
                    ):
                        raise ModelError(
                            "provider_invalid_response", diagnostics=diagnostic()
                        )
                    text = choice["message"]["content"]
                    finish = choice.get("finish_reason")
                    diagnostics = {
                        **diagnostic(),
                        "http_status": response.status,
                        "finish_reason": finish
                        if finish
                        in (
                            "stop",
                            "length",
                            "content_filter",
                            "tool_calls",
                            "function_call",
                            "insufficient_system_resource",
                            "aborted",
                        )
                        else "unknown",
                        "output_characters": len(text) if isinstance(text, str) else 0,
                    }
                    if (
                        self.allow_private_compatible_writer
                        and is_private_compatible_writer(model)
                    ):
                        diagnostics["requested_model_echoed"] = (
                            data.get("model") == model["name"]
                        )
                    deepseek = wire["profile"] == "deepseek-chat-v1"
                    grok = is_grok47(model)
                    usage = usage_fields(
                        data.get("usage"),
                        deepseek=deepseek,
                        grok=grok,
                        openrouter=hydrogen,
                    )
                    if hydrogen:
                        message = choice["message"]
                        diagnostics.update(
                            response_metadata(data, openrouter=True),
                            reasoning_present=any(
                                bool(message.get(k))
                                for k in (
                                    "reasoning",
                                    "reasoning_details",
                                    "reasoning_content",
                                )
                            ),
                        )
                        from persona_runtime.main_reply import RESPONSE_MODELS

                        if data.get("model") not in RESPONSE_MODELS[model["name"]]:
                            from persona_runtime.providers.provider_compat import (
                                unexpected_model_metadata,
                            )

                            diagnostics.update(
                                unexpected_model_metadata(data.get("model"))
                            )
                        code = (
                            "provider_unexpected_response_model"
                            if data.get("model") not in RESPONSE_MODELS[model["name"]]
                            else "provider_tool_call_not_supported"
                            if message.get("tool_calls")
                            or message.get("function_call")
                            or finish in ("tool_calls", "function_call")
                            else {
                                "length": "provider_output_truncated",
                                "content_filter": "provider_content_filtered",
                                "aborted": "provider_aborted",
                                "insufficient_system_resource": "provider_insufficient_system_resource",
                            }.get(finish)
                        )
                        if code or finish != "stop":
                            raise ModelError(
                                code or "provider_invalid_response",
                                usage=usage,
                                diagnostics=diagnostics,
                            )
                    if deepseek or grok:
                        diagnostics.update(
                            response_metadata(data, grok=grok),
                            reasoning_present=bool(
                                choice["message"].get("reasoning_content")
                            ),
                        )
                        if grok:
                            diagnostics.update(
                                content_kind=(
                                    "null"
                                    if text is None
                                    else "non_string"
                                    if not isinstance(text, str)
                                    else "empty_string"
                                    if not text
                                    else "ascii_spaces_only"
                                    if text == " " * len(text)
                                    else "whitespace_only"
                                    if not text.strip()
                                    else "text"
                                ),
                                http_status=response.status,
                                reasoning_effort=wire.get(
                                    "reasoning_effort", "provider_default"
                                ),
                            )
                        if finish == "content_filter":
                            raise ModelError(
                                "provider_content_filtered",
                                usage=usage,
                                diagnostics=diagnostics,
                            )
                        if finish in (
                            "length",
                            "insufficient_system_resource",
                            "aborted",
                        ):
                            code = (
                                "provider_output_truncated"
                                if finish == "length"
                                else "provider_" + finish
                            )
                            raise ModelError(code, usage=usage, diagnostics=diagnostics)
                        if finish == "tool_calls" or choice["message"].get(
                            "tool_calls"
                        ):
                            raise ModelError(
                                "provider_tool_call_not_supported",
                                usage=usage,
                                diagnostics=diagnostics,
                            )
                    if not isinstance(text, str) or not text.strip():
                        raise ModelError(
                            "provider_content_filtered"
                            if finish == "content_filter"
                            else "provider_empty_response",
                            usage=usage,
                            diagnostics=diagnostics,
                        )
                    if hydrogen:
                        diagnostics["first_content_delta_ms"] = diagnostics[
                            "elapsed_ms"
                        ]
                    return ModelCompletion(text, usage, diagnostics)
        except ModelError:
            raise
        except (TimeoutError, asyncio.TimeoutError):
            code = (
                "provider_connection_timeout"
                if transport["phase"] == "connecting"
                else "provider_timeout"
            )
            raise ModelError(code, diagnostics=diagnostic()) from None
        except aiohttp.ClientError:
            raise ModelError(
                "provider_network_error", diagnostics=diagnostic()
            ) from None
        except (ValueError, KeyError, IndexError, TypeError):
            raise ModelError(
                "provider_invalid_response", diagnostics=diagnostic()
            ) from None
