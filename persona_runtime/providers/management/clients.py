"""HTTP framing for community services. Never replay an uncertain request."""

import json
import time
from types import SimpleNamespace

import aiohttp

from persona_runtime.foundation.models import RuntimeErrorBase
from persona_runtime.foundation.security import unprotect
from persona_runtime.providers.client import model_tls_context

from .resolution import OFFICIAL, check
from .routing import routes


def target(plan):
    base = plan["base_url"]
    if plan["protocol"] == "jev":
        return base + "/systemone"
    if plan["protocol"] == "deepseek" and plan["task"] == "action":
        base = OFFICIAL + "/beta"
    return base + "/chat/completions"


async def read_bounded(response):
    raw = bytearray()
    async for part in response.content.iter_chunked(65536):
        raw.extend(part)
        check(len(raw) <= 8 * 1024 * 1024, "model_response_too_large")
    return raw


async def directory(conn, guard):
    """Only the catalog endpoint of the selected connection receives a GET."""
    check(conn["protocol"] != "jev" and conn["enabled"], "catalog_manual")
    base = conn["base_url"]
    url = (OFFICIAL if base == OFFICIAL + "/beta" else base) + "/models"
    try:
        secret = unprotect(conn["encrypted_key"])
        trace = aiohttp.TraceConfig()
        trace.on_request_headers_sent.append(_sending)
        deadline = time.monotonic() + 8
        async with aiohttp.ClientSession(
            trust_env=False,
            cookie_jar=aiohttp.DummyCookieJar(),
            trace_configs=[trace],
        ) as session:
            for route in routes(conn):
                guard()
                attempt = SimpleNamespace(guard=guard, sent=False)
                remaining = deadline - time.monotonic()
                check(remaining > 0, "catalog_connection_failed")
                try:
                    async with session.get(
                        url,
                        ssl=model_tls_context(),
                        proxy=route.proxy,
                        timeout=aiohttp.ClientTimeout(
                            total=remaining, connect=min(5, route.connect_timeout(remaining))
                        ),
                        allow_redirects=False,
                        trace_request_ctx=attempt,
                        headers={"Authorization": "Bearer " + secret},
                    ) as response:
                        check(response.status == 200, "catalog_http_" + str(response.status))
                        value = json.loads(await read_bounded(response))
                    break
                except (aiohttp.ClientError, TimeoutError, OSError) as exc:
                    if not connection_failed(exc, attempt):
                        raise
            else:
                raise RuntimeErrorBase("catalog_connection_failed")
        check(isinstance(value, dict) and isinstance(value.get("data"), list), "invalid_catalog")
        names = set()
        for item in value["data"]:
            name = item.get("id") if isinstance(item, dict) else None
            if (
                isinstance(name, str)
                and 0 < len(name.strip()) <= 200
                and name.isprintable()
                and name == name.strip()
                and secret not in name
            ):
                names.add(name)
        return sorted(names)[:4096]
    except RuntimeErrorBase:
        raise
    except (aiohttp.ClientError, TimeoutError, ValueError, OSError, RecursionError):
        raise RuntimeErrorBase("catalog_unavailable") from None


class Failure(RuntimeErrorBase):
    def __init__(self, code, outcome):
        super().__init__(code)
        self.outcome = outcome


def connection_failed(error, trace):
    """A failed proxy CONNECT precedes the origin request. A lost reply does not."""
    if trace.sent or isinstance(error, (aiohttp.ClientSSLError, aiohttp.ServerFingerprintMismatch)):
        return False
    return isinstance(error, (aiohttp.ClientConnectionError, aiohttp.ClientHttpProxyError, TimeoutError))


async def _sending(_session, context, _params):
    # Recheck after DNS, TLS and connector waits, before writing request headers.
    context.trace_request_ctx.guard()
    context.trace_request_ctx.sent = True


class Clients:
    """A pool belongs to one connection and credential version, never to a UI tab."""

    def __init__(self):
        self.sessions = {}
        self.counts = {}

    def _pool(self, key):
        session = self.sessions.get(key)
        if session is None or session.closed:
            trace = aiohttp.TraceConfig()
            trace.on_request_headers_sent.append(_sending)
            session = aiohttp.ClientSession(
                connector=aiohttp.TCPConnector(ssl=model_tls_context(), keepalive_timeout=24),
                trust_env=False,
                cookie_jar=aiohttp.DummyCookieJar(),
                trace_configs=[trace],
            )
            self.sessions[key] = session
        return session

    async def expire(self, valid):
        for key in list(self.sessions):
            if key not in valid and not self.counts.get(key):
                await self.sessions.pop(key).close()

    async def close(self):
        for session in list(self.sessions.values()):
            await session.close()
        self.sessions.clear()

    async def request(self, plan, encrypted_key, payload, guard, timeout):
        from persona_runtime.channels.desktop.desktop_activation import admit

        admit()
        url = target(plan)
        route = plan["_route"]
        key = (plan["connection"], plan["version"])
        session = self._pool(key)
        trace = SimpleNamespace(sent=False, guard=guard)
        self.counts[key] = self.counts.get(key, 0) + 1
        try:
            secret = unprotect(encrypted_key)
            guard()
            async with session.post(
                url,
                json=payload,
                proxy=route.proxy,
                allow_redirects=False,
                trace_request_ctx=trace,
                headers={"Authorization": "Bearer " + secret},
                timeout=aiohttp.ClientTimeout(
                    total=timeout, connect=route.connect_timeout(timeout, plan["_has_backup"])
                ),
            ) as response:
                raw = await read_bounded(response)
                code = response.status
            try:
                body = raw.decode("utf-8")
                if secret in body and len(secret) >= 12:
                    raise Failure("invalid_model_response", "invalid")
                result = json.loads(body)
            except Failure:
                raise
            except (ValueError, RecursionError):
                result = None
            if code != 200:
                # No gateway is assumed to have rejected a job just from its status code.
                err = result.get("error") if isinstance(result, dict) else None
                if (
                    code in (400, 422)
                    and isinstance(err, dict)
                    and err.get("code") in ("unsupported_parameter", "unsupported_feature")
                    and err.get("param") in ("response_format", "tools", "tool_choice")
                    and err["param"] in payload
                ):
                    raise Failure("model_capability_unsupported", "blocked")
                refused = (
                    plan["protocol"] == "deepseek"
                    and code == 429
                    and isinstance(err, dict)
                    and err.get("code") == "rate_limit_exceeded"
                    and not result.get("usage")
                    and not result.get("choices")
                )
                outcome = "refused" if refused else "blocked" if code in (401, 403) else "unknown"
                raise Failure("model_http_" + str(code), outcome)
            if not isinstance(result, dict):
                raise Failure("invalid_model_response", "invalid")
            return result, body
        except (aiohttp.ClientSSLError, aiohttp.ServerFingerprintMismatch, aiohttp.InvalidURL):
            raise Failure("model_connection_blocked", "blocked") from None
        except (TimeoutError, aiohttp.ClientError, OSError) as exc:
            if connection_failed(exc, trace):
                raise Failure("model_not_sent", "unsent") from None
            raise Failure("model_unconfirmed", "unknown") from None
        finally:
            self.counts[key] -= 1
            if not self.counts[key]:
                del self.counts[key]
