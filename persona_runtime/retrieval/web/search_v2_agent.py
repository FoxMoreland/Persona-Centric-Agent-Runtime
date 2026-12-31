"""Bounded client-tool loop, adapted from Kelivo; detached from formal reply routing.

See docs/licenses/Kelivo-Search-V2.md for the pinned source and license.
"""

import asyncio
from dataclasses import dataclass
import hashlib
from functools import partial
import math
import re

from persona_runtime.persistence.archive import fingerprint
from persona_runtime.foundation.call_limits import CallLimitPending
from persona_runtime.providers.deepseek_native_contract import OUTPUT_TOKENS
from persona_runtime.retrieval.web.knowledge_web_decision import parse as parse_jev
from persona_runtime.foundation.models import RuntimeErrorBase
from persona_runtime.retrieval.web.search_v2 import ExternalSearchSession
from persona_runtime.retrieval.web.search_v2_protocol import MAX_ACTIONS, MAX_TOOL_INPUT_CHARS, SearchV2Error, public_page, wire_json


VERSION = 'search-v2-agent-v1'
MAX_TOOL_ROUNDS = 10
S3_OUTPUT_TOKENS = 10 * OUTPUT_TOKENS['deep']
_SHA = re.compile(r'[0-9a-f]{64}')


@dataclass(frozen=True)
class PublicTask:
    """A minimal public projection furnished by the caller's egress authority."""

    text: str
    urls: tuple[str, ...] = ()

    queries: tuple[str, ...] = ()
    context: str | None = None
    as_of: float | None = None

    def __post_init__(self):
        if type(self.text) is not str or not self.text.strip() or type(self.urls) is not tuple:
            raise SearchV2Error('search_v2_public_task_required')
        object.__setattr__(self, 'urls', tuple(dict.fromkeys(map(public_page, self.urls))))

    def digest(self):
        fields = [self.text, self.urls]
        if self.queries or self.context is not None:
            fields.extend([self.queries,self.context])
        if self.as_of is not None:
            fields.append({"freshness":1,"as_of":self.as_of})
        return fingerprint(fields)


@dataclass(frozen=True)
class JevReceipt:
    """Binds the caller's received Jev decision to its frozen approved projection."""

    choice: str
    response_sha256: str
    approved_task_sha256: str | None

    @classmethod
    def from_received(cls, raw, task=None):
        decision = parse_jev(raw)
        data = raw.encode('utf-8') if isinstance(raw, str) else bytes(raw)
        return cls(decision['choice'], hashlib.sha256(data).hexdigest(), task.digest() if task is not None else None)


@dataclass(frozen=True)
class MaterialRef:
    kind: str
    operation: str
    raw_sha256: str


@dataclass(frozen=True)
class RetrievalBrief:
    state: str
    stop_reason: str
    text: str | None = None
    materials: tuple[MaterialRef, ...] = ()
    tool_rounds: int = 0


def _brief(ledger, reason, tool_rounds, *, text=None, settle_model_unknown=False):
    rows = ledger.summary()
    materials = tuple(MaterialRef(row['kind'], row['operation'], row['raw_sha256']) for row in rows
                      if row['kind'] in ('search', 'fetch') and row['state'] == 'complete'
                      and not (row['diagnostics'] or {}).get('reused_from'))
    if reason == 'search_v2_egress_denied':
        return RetrievalBrief('denied', reason, tool_rounds=tool_rounds)
    if any(row['state'] == 'unknown' and (not settle_model_unknown or row['kind']!='model') for row in rows):
        return RetrievalBrief('blocked_unknown', reason, materials=materials, tool_rounds=tool_rounds)
    if reason == 'model_stop':
        state = 'complete' if materials else 'unavailable'
        return RetrievalBrief(state, reason, text if materials else None, materials, tool_rounds)
    return RetrievalBrief('partial' if materials else 'unavailable', reason,
                          materials=materials, tool_rounds=tool_rounds)


async def retrieve(*, decision, public_task, model, ledger, authorize, tool_limit=MAX_ACTIONS,
                   max_rounds=MAX_TOOL_ROUNDS, continuation_chars=MAX_TOOL_INPUT_CHARS, total_timeout=None,
                   output_tokens=S3_OUTPUT_TOKENS, resume_saved_length=False, turn_binding=None, system_prompt=None, admit=None, planner_system=None, on_bound=None):
    """Execute → append settled tool receipts → continue, until the model or a limit stops.

    The trusted caller revalidates its consent/recipient/turn binding in authorize.
    This candidate never runs Jev itself, publishes speech, or writes the knowledge library.
    Explicit length continuation reconstructs the old packet without dispatch, then opens
    a separate model receipt only when the old output token limit was demonstrably exhausted.
    """
    if (not isinstance(decision, JevReceipt) or decision.choice not in ('web', 'none')
            or type(decision.response_sha256) is not str or not _SHA.fullmatch(decision.response_sha256)):
        raise SearchV2Error('search_v2_jev_receipt_required')
    if decision.choice == 'none':
        return RetrievalBrief('not_requested', 'jev_none')
    if not isinstance(public_task, PublicTask) or decision.approved_task_sha256 != public_task.digest():
        return RetrievalBrief('denied', 'public_task_not_approved')
    if (not callable(authorize) or type(max_rounds) is not int or not 1 <= max_rounds <= MAX_TOOL_ROUNDS
            or type(resume_saved_length) is not bool
            or system_prompt is not None and (type(system_prompt) is not str or not system_prompt.strip())
            or turn_binding is not None and (type(turn_binding) is not str or not _SHA.fullmatch(turn_binding))
            or output_tokens is not None and (type(output_tokens) is not int
                                               or not OUTPUT_TOKENS['deep'] <= output_tokens <= 393216)
            or total_timeout is not None and (type(total_timeout) not in (int, float)
                                              or not math.isfinite(total_timeout) or total_timeout <= 0)):
        raise SearchV2Error('search_v2_agent_budget_invalid')
    if resume_saved_length and (output_tokens is None or not ledger.path.is_file()):
        raise SearchV2Error('search_v2_saved_length_required')
    from persona_runtime.retrieval.retrieval_egress import PROTECTED
    contextual = bool(public_task.queries or public_task.context is not None)
    if not contextual and PROTECTED.search(public_task.text):
        return RetrievalBrief('denied', 'protected_public_task')
    seen_urls = set(public_task.urls)

    def permit(stage, payload):
        if stage == 'fetch' and payload['url'] not in seen_urls:
            return False
        if not contextual and stage in ('search', 'fetch') and PROTECTED.search(payload.get('query') or payload.get('url') or ''):
            return False
        try:
            return authorize(stage, payload) is True
        except RuntimeErrorBase:
            return False

    scope_fields = [VERSION, decision.response_sha256, public_task.digest(), max_rounds, total_timeout]
    if public_task.context is not None:
        if not isinstance(planner_system,str) or not planner_system.strip():
            raise SearchV2Error('search_v2_planner_contract_required')
        scope_fields.append(fingerprint(planner_system))
    if turn_binding is not None:
        scope_fields.append({'turn_binding': turn_binding})
    scope = fingerprint(scope_fields)
    starting_model = model if resume_saved_length or output_tokens is None else model | {'max_tokens': output_tokens}
    prefix = public_task.context if public_task.context is not None else public_task.text
    if contextual:
        envelope_size=len(wire_json([{'role':'user','content':prefix}]))
        room = max(continuation_chars, envelope_size+max(len(system_prompt or ''),len(planner_system or ''))+96000)
        starting_model=starting_model | {'max_input_chars':room}
        continuation_chars=room
    session = ExternalSearchSession(public_task=prefix, model=starting_model, ledger=ledger, authorize=permit,
                                    tool_limit=tool_limit, continuation_chars=continuation_chars, run_scope=scope,
                                    replay_only=resume_saved_length, system_prompt=system_prompt, admit=admit,
                                    as_of=public_task.as_of, question=public_task.text)
    if on_bound is not None:
        on_bound()
    finish=partial(_brief,ledger,settle_model_unknown=contextual)
    expand_once = resume_saved_length
    rounds = 0
    loop = asyncio.get_running_loop()
    deadline = None if total_timeout is None else loop.time() + total_timeout
    stops = {'search_v2_tool_budget_exhausted', 'search_v2_model_input_too_large',
             'search_v2_tool_outcome_unknown', 'search_v2_model_outcome_unknown', 'search_v2_egress_denied',
             'search_v2_payload_expired', 'search_v2_planner_invalid', 'search_v2_model_length', 'search_v2_model_content_filter', 'search_v2_model_insufficient_system_resource',
             'search_v2_invalid_model_response', 'search_v2_incompatible_protocol', 'search_v2_tool_calls_invalid',
             'search_v2_assistant_message_invalid', 'provider_network_error', 'system_proxy_required',
             'web_credential_unavailable'}
    try:
        async with asyncio.timeout_at(deadline):
            if contextual:
                seen_urls.update(await session.initial_tools(public_task.queries,public_task.urls,
                                                            public_task.context,planner_system))
                rounds+=1
            while True:
                if deadline is not None and loop.time() >= deadline:
                    raise TimeoutError()
                try:
                    reply = await session.complete()
                except SearchV2Error as exc:
                    if not expand_once or str(exc) != 'search_v2_model_length':
                        raise
                    expand_once = False
                    await session.expand_saved_output(output_tokens)
                    continue
                if reply.finish == 'stop':
                    return finish('model_stop', rounds, text=reply.content)
                if rounds >= max_rounds:
                    return finish('tool_round_limit', rounds)
                if deadline is not None and loop.time() >= deadline:
                    raise TimeoutError()
                await session.dispatch()
                rounds += 1
                seen_urls.update(await session.advance())
    except CallLimitPending as exc:
        if not contextual:
            raise
        return finish('quota_'+exc.reason,rounds)
    except TimeoutError:
        return finish('task_deadline', rounds)
    except SearchV2Error as exc:
        reason = str(exc)
        if reason not in stops and not re.fullmatch(r'search_v2_model_http_\d{3}', reason):
            raise
        return finish(reason, rounds)
