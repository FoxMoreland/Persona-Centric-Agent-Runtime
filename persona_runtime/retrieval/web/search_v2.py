"""Opt-in Search V2 tool rounds. No default router, chat history, or knowledge writes."""

import asyncio
from copy import deepcopy
from dataclasses import dataclass
import json
import math

from persona_runtime.persistence.archive import fingerprint
from persona_runtime.providers.contracts import ModelError
from persona_runtime.providers.deepseek_native_contract import official_endpoint
from persona_runtime.retrieval.web.knowledge_web_transport import official_json_post
from persona_runtime.providers.provider_compat import usage_fields
from persona_runtime.retrieval.web.search_v2_protocol import (
    FUNCTIONS_SHA256, MAX_ACTIONS, MAX_TOOL_INPUT_CHARS, VERSION, SearchV2Error, checked_calls,
    _bounded_view, _content_size, flash_request, model_reply, rebalance_tool_history, tool_arguments, tool_projection, tool_transcript, wire_json,
)


@dataclass(frozen=True)
class FlashRound:
    finish: str
    calls: tuple
    content: str | None = None


def _error_state(diagnostics):
    status = diagnostics.get('http_status')
    if type(status) is int and status != 200:
        return 'failed'
    if status is None and diagnostics.get('request_headers_sent') is False:
        return 'not_sent'
    return 'unknown'


def _tool_usage(kind, billable):
    return {'tool': kind, 'currency': 'USD', 'billable': billable,
            'estimated_amount_usd': None if billable is None else '0.00075' if billable else '0',
            'price_version': 'deepseek-official-usd-2026-11-28',
            'pricing_source': 'https://api-docs.deepseek.com/guides/search/#billing',
            'amount_is_estimate': True}


def _model_usage(raw):
    try:
        data = json.loads(raw)
        if type(data) is dict:
            meter = usage_fields(data.get('usage'), deepseek=True) or {}
            meter.pop('server_tool_use', None)
            return meter or None
    except (ValueError, TypeError, RecursionError):
        pass


class ExternalSearchSession:
    """The caller supplies one approved public task and an egress callback.

    complete(), dispatch(), advance() are separate operations. The caller owns
    stop policy; this session owns DeepSeek messages and durable tool work.
    """

    def __init__(self, *, public_task, model, ledger, authorize, tool_limit=MAX_ACTIONS,
                 continuation_chars=MAX_TOOL_INPUT_CHARS, run_scope=None, replay_only=False, system_prompt=None, admit=None, as_of=None, question=""):
        endpoint = official_endpoint(model)
        if ('_native_web_profile' in model or not callable(authorize) or type(tool_limit) is not int
                or not 1 <= tool_limit <= MAX_ACTIONS or type(continuation_chars) is not int
                or not 1 <= continuation_chars <= max(MAX_TOOL_INPUT_CHARS,model['max_input_chars'])
                or run_scope is not None and (type(run_scope) is not str or not run_scope)
                or system_prompt is not None and (type(system_prompt) is not str or not system_prompt.strip())
                or type(replay_only) is not bool):
            raise SearchV2Error('search_v2_session_contract_invalid')
        fields = ('base_url', 'name', 'encrypted_key', 'max_tokens', 'max_input_chars', 'timeout')
        try:
            self._model = {key: model[key] for key in fields}
            timeout = self._model['timeout']
            if (type(timeout) not in (int, float) or not math.isfinite(timeout) or timeout <= 0
                    or not isinstance(self._model['encrypted_key'], str) or not self._model['encrypted_key']):
                raise ValueError()
        except (KeyError, ValueError):
            raise SearchV2Error('search_v2_model_config_invalid') from None
        self._as_of=as_of
        self._question=question
        self._search_dates={}
        self._history = [{'role': 'user', 'content': public_task}]
        self._round = 0
        self._ledger = ledger
        if admit is not None and not callable(admit):
            raise SearchV2Error('search_v2_session_contract_invalid')
        self._authorize = authorize
        self._admit = admit
        self._limit = tool_limit
        self._continuation_chars = continuation_chars
        self._system_prompt=system_prompt
        overhead=0
        if system_prompt is not None:
            system={'role':'system','content':system_prompt};user={'role':'user','content':public_task}
            overhead=len(wire_json([system,user]))-len(wire_json([user]))
        self._history_budget=continuation_chars-overhead
        if self._history_budget<1:raise SearchV2Error('search_v2_model_limits_invalid')
        self._replay_only = replay_only
        self._expanded_round = None
        self._lock = asyncio.Lock()
        self._slots = {'search': asyncio.Semaphore(2), 'fetch': asyncio.Semaphore(3)}
        self._scoped_agent = run_scope is not None
        self._by_input = {}
        self._input_locks = {}
        self._tool_unknown = False
        initial = flash_request(self._model, self._history, system_prompt=self._system_prompt)
        binding = [VERSION, FUNCTIONS_SHA256, endpoint, self._model, initial, tool_limit]
        # A legacy 24k ledger remains readable by explicitly selecting its prior limit.
        if continuation_chars != self._model['max_input_chars']:
            binding.append({'continuation_chars': continuation_chars})
        if run_scope is not None:
            binding.append({'agent_scope': run_scope})
        ledger.bind(fingerprint(binding))

    def _model_work(self):
        packet = flash_request(self._model, self._history, continuation_chars=self._continuation_chars,system_prompt=self._system_prompt)
        suffix = ':expanded-output' if self._round == self._expanded_round else ''
        return f'model:{self._round}{suffix}', fingerprint(packet), packet

    def _reserve(self, operation, kind, binding):
        if self._replay_only:
            if self._ledger.read(operation, kind, binding) is None:
                raise SearchV2Error('search_v2_saved_history_incomplete')
            return False
        return self._ledger.reserve(operation, kind, binding, total_tool_limit=self._limit)

    async def expand_saved_output(self, output_tokens):
        """Allow one distinct request only after a received, exhausted length stop."""
        async with self._lock:
            if not self._replay_only or self._expanded_round is not None:
                raise SearchV2Error('search_v2_saved_length_required')
            operation, binding, old_packet = self._model_work()
            row = self._ledger.read(operation, 'model', binding)
            if (not row or row['state'] != 'failed' or row['error'] != 'search_v2_model_length'
                    or (json.loads(row['diagnostics'] or 'null') or {}).get('http_status') != 200
                    or (_model_usage(row['raw']) or {}).get('completion_tokens') != old_packet['max_tokens']
                    or type(output_tokens) is not int or output_tokens <= old_packet['max_tokens']):
                raise SearchV2Error('search_v2_saved_length_required')
            model = self._model | {'max_tokens': output_tokens}
            flash_request(model, self._history, continuation_chars=self._continuation_chars,system_prompt=self._system_prompt)
            self._model = model
            self._expanded_round = self._round
            self._replay_only = False

    def _allow(self, stage, args):
        return self._authorize(stage, deepcopy(args)) is True

    def _save_exception(self, operation, binding, kind, error):
        diag = getattr(error, 'diagnostics', None) or {}
        state = _error_state(diag)
        code = str(error) if isinstance(error, ModelError) else 'search_v2_request_cancelled'
        if kind == 'model':
            usage = None
        else:
            usage = _tool_usage(kind, None if state == 'unknown' else False)
        self._ledger.finish(operation, binding, state, diagnostics=diag, usage=usage, error=code)

    def _saved_model(self, operation, binding):
        row = self._ledger.read(operation, 'model', binding)
        if row is None:
            raise SearchV2Error('search_v2_model_round_missing')
        if row['state'] in ('sending', 'unknown'):
            raise SearchV2Error('search_v2_model_outcome_unknown')
        if row['state'] != 'complete':
            raise SearchV2Error(row['error'] or 'search_v2_model_failed')
        return model_reply(row['raw'])

    async def complete(self):
        async with self._lock:
            operation, binding, packet = self._model_work()
            finish, assistant = await self._request_model(operation,binding,packet)
            calls = tuple((c['id'], c['function']['name']) for c in checked_calls(assistant))
            return FlashRound(finish, calls, assistant.get('content') if finish == 'stop' else None)

    async def _request_model(self, operation, binding, packet):
        if not self._allow('flash', packet):
            raise SearchV2Error('search_v2_egress_denied')
        if self._admit is not None and not self._replay_only:
            if self._ledger.read(operation, 'model', binding) is None:
                self._admit('flash')
        if self._reserve(operation, 'model', binding):
            try:
                raw, diag = await official_json_post('flash', packet, self._model, external=True)
            except (ModelError, asyncio.CancelledError) as error:
                self._save_exception(operation, binding, 'model', error)
                if isinstance(error, asyncio.CancelledError):
                    raise
            else:
                self._save_model(operation, binding, raw, diag)
        return self._saved_model(operation, binding)

    def _dated_view(self, stage, data):
        from persona_runtime.retrieval.retrieval_freshness import moment, order, page_dates
        if self._as_of is None:
            return data
        if stage=='search' and 'results' in data:
            for row in data['results']:
                if moment(row.get('date')) is not None:
                    self._search_dates[row['url']]=row['date']
            return {**data,'results':order(data['results'],self._as_of,self._question)}
        if stage=='fetch' and 'content' in data:
            view=data|page_dates(data['content'])
            if not view.get('date') and data['url'] in self._search_dates:
                view['date']=self._search_dates[data['url']]
            return view
        return data

    async def initial_tools(self, queries, urls, context, planner_system):
        """Claim the first physical operations in order, then attach their settled material."""
        prefix = context if context is not None else self._history[0]['content']
        if context is not None:
            packet = flash_request(self._model, [{'role':'user','content':context}],system_prompt=planner_system)
            packet.update(thinking={'type':'disabled'},tool_choice='required')
            packet.pop('reasoning_effort')
            packet['max_tokens'] = min(packet['max_tokens'],8192)
            binding = fingerprint(packet)
            finish, assistant = await self._request_model('planner:0',binding,packet)
            operations = []
            for call in checked_calls(assistant):
                try:
                    kind,args=tool_arguments(call)
                except SearchV2Error:
                    continue
                if kind=='search' or args['url'] in urls:
                    operations.append((kind,args))
                    break
            if finish!='tool_calls' or not operations:
                raise SearchV2Error('search_v2_planner_invalid')
        elif urls:
            operations = [('fetch',{'url':url}) for url in urls]
        else:
            operations = [tool_arguments({'function':{'name':'web_search','arguments':wire_json({'query':q})}})
                          for q in queries]
        materials=[]
        visible=set()
        async def dispatch_seed(operation,kind,args):
            binding=fingerprint([prefix,kind,args])
            self._ledger.pending_tools([(operation,kind,binding)],total_tool_limit=self._limit)
            await self._dispatch_one((operation,operation,kind,binding,args,None))
            row=self._saved_tool(operation,kind,binding)
            if row['error']=='search_v2_egress_denied':
                raise SearchV2Error(row['error'])
            data=row['result'] if row['state'] in ('complete','empty') else {'error':row['error']}
            return {'operation':operation,'kind':kind,'arguments':args,'state':row['state'],
                    'raw_sha256':row['raw_sha256'],'result':self._dated_view(kind,data)}

        for index,(kind,args) in enumerate(operations):
            materials.append(await dispatch_seed(f'initial:{index}',kind,args))
        if self._as_of is not None and len(operations)<self._limit:
            from persona_runtime.retrieval.retrieval_freshness import probe_query
            for item in materials:
                if item['kind']!='search' or 'results' not in item['result']:
                    continue
                if query:=probe_query(item['arguments']['query'],item['result']['results'],self._as_of):
                    # An independent receipt prevents the supplement from being dispatched twice.
                    supplement=await dispatch_seed('initial:recent','search',item['arguments']|{'query':query})
                    materials.insert(0,supplement)
                    break
        # Share the seed window between results. The frozen question/context remains whole.
        share=min(48000, self._continuation_chars//4)//len(materials)
        for item in materials:
            data=item['result']
            if _content_size(data)>share:
                item['result']=_bounded_view(data,share)
            visible.update(r['url'] for r in item['result'].get('results',[]))
        task=json.loads(context) if context is not None else list(queries)
        packet={'task':task,'materials':materials}
        if self._as_of is not None:
            from datetime import datetime,timezone
            packet['as_of']=datetime.fromtimestamp(self._as_of,timezone.utc).date().isoformat()
        self._history=[{'role':'user','content':wire_json(packet)}]
        return visible

    def _save_model(self, operation, binding, raw, diag):
        meter = _model_usage(raw)
        if diag['http_status'] != 200:
            self._ledger.finish(operation, binding, 'failed', raw=raw, usage=meter, diagnostics=diag,
                                error='search_v2_model_http_' + str(diag['http_status']))
            return
        try:
            model_reply(raw)
        except SearchV2Error as error:
            self._ledger.finish(operation, binding, 'failed', raw=raw, usage=meter, diagnostics=diag, error=str(error))
        else:
            self._ledger.finish(operation, binding, 'complete', raw=raw, usage=meter, diagnostics=diag)

    def _tool_work(self):
        operation, binding, _ = self._model_work()
        finish, assistant = self._saved_model(operation, binding)
        if finish != 'tool_calls':
            raise SearchV2Error('search_v2_no_pending_tool_calls')
        work = []
        for call in checked_calls(assistant):
            try:
                stage, args = tool_arguments(call)
                error = None
            except SearchV2Error as exc:
                stage, args, error = 'rejected', None, str(exc)
            work.append((call['id'], f'tool:{self._round}:' + call['id'], stage,
                         fingerprint([binding, call]), args, error))
        return assistant, work

    async def dispatch(self):
        async with self._lock:
            _, work = self._tool_work()
            self._ledger.pending_tools([item[1:4] for item in work], total_tool_limit=self._limit)
            replies = await asyncio.gather(*(self._dispatch_one(item) for item in work), return_exceptions=True)
            for reply in replies:
                if isinstance(reply, BaseException):
                    raise reply
            return tuple(replies)

    async def _dispatch_one(self, item):
        call_id, operation, stage, binding, args, error = item
        if stage == 'rejected':
            if self._reserve(operation, stage, binding):
                self._not_sent(operation, binding, stage, error)
        elif self._scoped_agent:
            # Like Kelivo's pending Fetch map, but scoped to this public task.
            key = fingerprint([stage, args])
            async with self._input_locks.setdefault(key, asyncio.Lock()):
                await self._authorized_tool(operation, stage, binding, args, key=key)
                settled = self._saved_tool(operation, stage, binding)
                if settled['error'] != 'search_v2_egress_denied':
                    self._by_input.setdefault(key, (operation, stage, binding))
        else:
            await self._authorized_tool(operation, stage, binding, args)
        row = self._saved_tool(operation, stage, binding)
        return {'tool_call_id': call_id, 'state': row['state'], 'raw_sha256': row['raw_sha256']}

    async def _authorized_tool(self, operation, stage, binding, args, *, key=None):
        async with self._slots[stage]:
            if self._tool_unknown:
                raise SearchV2Error('search_v2_tool_outcome_unknown')
            allowed = None
            if self._admit is not None and not self._replay_only:
                if self._ledger.read(operation, stage, binding) is not None:
                    return
                allowed = self._allow(stage, args)
                if allowed and self._by_input.get(key) is None:
                    self._admit(stage)
            if not self._reserve(operation, stage, binding):
                return
            if allowed is False or not self._allow(stage, args):
                self._not_sent(operation, binding, stage, 'search_v2_egress_denied')
                return
            prior = self._by_input.get(key)
            if prior is None:
                await self._send_tool(operation, binding, stage, args)
            else:
                row = self._saved_tool(*prior)
                self._ledger.finish(operation, binding, row['state'], raw=row['raw'], result=row['result'],
                                    error=row['error'], usage=_tool_usage(stage, False),
                                    diagnostics={'request_headers_sent': False, 'response_headers_received': False,
                                                 'reused_from': prior[0]})
            # Observe an unknown result before releasing the concurrency slot.
            if self._scoped_agent:
                self._saved_tool(operation, stage, binding)

    def _not_sent(self, operation, binding, stage, error):
        self._ledger.finish(operation, binding, 'not_sent', error=error, usage=_tool_usage(stage, False),
                            diagnostics={'request_headers_sent': False, 'response_headers_received': False})

    async def _send_tool(self, operation, binding, stage, args):
        try:
            raw, diag = await official_json_post(stage, args, self._model, external=True)
        except (ModelError, asyncio.CancelledError) as error:
            self._save_exception(operation, binding, stage, error)
            if isinstance(error, asyncio.CancelledError):
                raise
            return
        if diag['http_status'] != 200:
            self._ledger.finish(operation, binding, 'failed', raw=raw, diagnostics=diag, usage=_tool_usage(stage, False),
                                error='search_v2_tool_http_' + str(diag['http_status']))
            return
        try:
            data, readable, billable = tool_projection(stage, args, raw)
        except SearchV2Error as error:
            self._ledger.finish(operation, binding, 'unknown', raw=raw, diagnostics=diag,
                                usage=_tool_usage(stage, None), error=str(error))
        else:
            self._ledger.finish(operation, binding, 'complete' if readable else 'empty', raw=raw,
                                diagnostics=diag, usage=_tool_usage(stage, billable), result=data)

    def _saved_tool(self, operation, stage, binding):
        row = self._ledger.read(operation, stage, binding)
        if row is None:
            raise SearchV2Error('search_v2_tool_result_missing')
        if row['state'] in ('sending', 'unknown'):
            if self._scoped_agent:
                self._tool_unknown = True
            raise SearchV2Error('search_v2_tool_outcome_unknown')
        return row

    async def advance(self):
        """Compose the next block and return newly visible Search URLs, without I/O to DeepSeek."""
        async with self._lock:
            assistant, work = self._tool_work()
            results = {}
            for call_id, operation, stage, binding, args, _ in work:
                row = self._saved_tool(operation, stage, binding)
                if row['state'] in ('complete', 'empty'):
                    data, _, _ = tool_projection(stage, args, row['raw'])
                    if data != row['result']:
                        raise SearchV2Error('search_v2_tool_result_changed')
                    results[call_id] = self._dated_view(stage,data)
                else:
                    results[call_id] = {'error': row['error'] or 'search_v2_tool_failed'}
            try:
                block = tool_transcript(self._history, assistant, results, self._history_budget)
                history = self._history + block
            except SearchV2Error as exc:
                if not self._scoped_agent or self._round == 0 or str(exc) != 'search_v2_model_input_too_large':
                    raise
                # Prior receipts and wire hashes remain untouched. Only the upcoming
                # request gets a smaller view of the material already seen.
                history = rebalance_tool_history(self._history, assistant, results, self._history_budget)
                block = history
            flash_request(self._model, history, continuation_chars=self._continuation_chars,system_prompt=self._system_prompt)
            self._history = history
            self._round += 1
            return tuple(row['url'] for message in block if message['role'] == 'tool'
                         for row in json.loads(message['content']).get('results', []))
