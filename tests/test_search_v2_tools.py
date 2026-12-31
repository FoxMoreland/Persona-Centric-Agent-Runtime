"""Offline wire, pairing, and receipt checks for the opt-in external tool path."""

import asyncio
import hashlib
import json
from pathlib import Path
import unittest
from unittest.mock import AsyncMock, patch

from persona_runtime.persistence.archive import fingerprint
from persona_runtime.dialogue.chat import ModelError
from persona_runtime.retrieval.web.knowledge_web_transport import official_json_post
from persona_runtime.retrieval.web.search_v2 import ExternalSearchSession
from persona_runtime.retrieval.web.search_v2_protocol import (
    FUNCTIONS_SHA256, MAX_TOOL_INPUT_CHARS, RETRIEVAL_SYSTEM_PROMPT, SearchV2Error, flash_request, function_tools, model_reply,
    tool_transcript, wire_json, with_retrieval_system_prompt,
)
from persona_runtime.retrieval.web.search_v2_receipts import ReceiptLedger
from tests.test_m9r0_native_contract import local_temp


MODEL = {'name': 'deepseek-flash', 'base_url': 'https://api.deepseek.com/v1',
         'encrypted_key': '000-protected-481930', 'timeout': 10, 'max_tokens': 8192, 'max_input_chars': 64000}
BEARER = '001-secret-381950'


def call(index, name, args):
    return {'id': 'call_' + str(index), 'type': 'function', 'index': index,
            'function': {'name': name, 'arguments': args if isinstance(args, str) else json.dumps(args)}}


def completion(*calls, reasoning=None, extras=None):
    message = {'role': 'assistant', 'content': None if calls else '701'}
    if calls:
        message['tool_calls'] = list(calls)
    if reasoning is not None:
        message['reasoning_content'] = reasoning
    if extras:
        message.update(extras)
    return {'model': 'deepseek-flash', 'choices': [{'index': 0, 'message': message,
                                                  'finish_reason': 'tool_calls' if calls else 'stop'}],
            'usage': {'total_tokens': 17}}


def envelope(value, status=200):
    return wire_json(value).encode(), {'http_status': status, 'request_headers_sent': True,
                                      'response_headers_received': True}


class ToolContract(unittest.TestCase):
    def test_frozen_definitions_and_parallel_reasoning_history(self):
        tools = function_tools()
        self.assertEqual(hashlib.sha256(wire_json(tools).encode()).hexdigest(), FUNCTIONS_SHA256)
        tools.clear()
        self.assertEqual([t['function']['name'] for t in function_tools()], ['web_search', 'web_fetch'])
        saved = [call(0, 'web_search', {'query': '701'}), call(1, 'web_fetch', {'url': 'https://example.org/702'})]
        _, assistant = model_reply(envelope(completion(*saved))[0])
        self.assertEqual(assistant['reasoning_content'], '')
        self.assertEqual(assistant['tool_calls'], saved)
        history = [{'role': 'user', 'content': '701'}, assistant,
                   {'role': 'tool', 'tool_call_id': 'call_0', 'content': '{}'},
                   {'role': 'tool', 'tool_call_id': 'call_1', 'content': '{}'}]
        actual = flash_request(MODEL, history)
        self.assertEqual(actual['messages'], history)
        reviewed=flash_request(MODEL,history,system_prompt=RETRIEVAL_SYSTEM_PROMPT)
        self.assertEqual(reviewed['messages'][0],{'role':'system','content':RETRIEVAL_SYSTEM_PROMPT})
        self.assertEqual(reviewed['messages'][1:],history)
        native=[{'role':'system','content':'old'},{'role':'user','content':'701'}]
        replaced=with_retrieval_system_prompt(native,replace_existing=True)
        self.assertEqual(replaced[0]['content'],RETRIEVAL_SYSTEM_PROMPT)
        self.assertEqual(native[0]['content'],'old')
        self.assertEqual(with_retrieval_system_prompt([{'role':'user','content':'701'}])[0],
                         {'role':'system','content':RETRIEVAL_SYSTEM_PROMPT})
        self.assertEqual(actual['thinking'], {'type': 'enabled'})
        self.assertEqual(actual['reasoning_effort'], 'high')
        self.assertEqual(actual['tool_choice'], 'auto')
        self.assertNotIn('encrypted_key', actual)
        with self.assertRaisesRegex(SearchV2Error, 'tool_results_unpaired'):
            flash_request(MODEL, history[:2] + list(reversed(history[2:])))

    def test_native_and_duplicate_ids_cannot_enter_client_transcript(self):
        c = call(0, 'web_search', {'query': '701'})
        for extra in ({'server_tool_calls': []}, {'function_call': None}, {'annotations': []}):
            with self.subTest(extra=extra), self.assertRaisesRegex(SearchV2Error, 'incompatible_protocol'):
                model_reply(envelope(completion(c, extras=extra))[0])
        with self.assertRaisesRegex(SearchV2Error, 'tool_calls_invalid'):
            model_reply(envelope(completion(c, c))[0])
        self.assertEqual(model_reply(envelope(completion(extras={'tool_calls': []}))[0])[0], 'stop')

    def test_oversized_parallel_results_keep_metadata_and_fit_the_actual_wire_budget(self):
        history = [{'role': 'user', 'content': '701'}]
        calls = [call(0, 'web_search', {'query': '702'}), call(1, 'web_fetch', {'url': 'https://example.org/703'})]
        _, assistant = model_reply(envelope(completion(*calls, reasoning='704'))[0])
        noisy = '"\\💚\n' * 1200
        results = {'call_0': {'results': [
            {'url': 'https://forum.example.org/701', 'title': '701', 'site_name': '702',
             'date': '2026-11-28', 'snippet': noisy, 'summary': noisy}
        ]}, 'call_1': {'url': 'https://example.org/703', 'title': '703', 'content': noisy}}
        projected = tool_transcript(history, assistant, results, 1600)
        packet = flash_request(MODEL | {'max_input_chars': 1600}, history + projected)
        self.assertLessEqual(len(wire_json(packet['messages'])), 1600)
        first, second = [json.loads(m['content']) for m in projected[1:]]
        self.assertTrue(first['truncated'])
        self.assertTrue(second['truncated'])
        self.assertEqual(second['total_length'], len(noisy))
        self.assertTrue(second['content'] and noisy.startswith(second['content']))
        self.assertTrue(first['results'][0]['summary'] and noisy.startswith(first['results'][0]['summary']))
        for key in ('url', 'title', 'site_name', 'date'):
            self.assertEqual(first['results'][0][key], results['call_0']['results'][0][key])
        self.assertEqual(results['call_1']['content'], noisy)

    def test_continuation_prefers_full_data_without_widening_the_initial_task(self):
        initial = [{'role': 'user', 'content': '701'}]
        c = call(0, 'web_fetch', {'url': 'https://example.org/702'})
        _, assistant = model_reply(envelope(completion(c))[0])
        model = MODEL | {'max_input_chars': 24_000}
        with self.assertRaisesRegex(SearchV2Error, 'model_input_too_large'):
            flash_request(model, [{'role': 'user', 'content': '7' * 24_000}], continuation_chars=MAX_TOOL_INPUT_CHARS)
        system={'role':'system','content':RETRIEVAL_SYSTEM_PROMPT}
        overhead=len(wire_json([system,initial[0]]))-len(wire_json([initial[0]]))
        history_limit=MAX_TOOL_INPUT_CHARS-overhead
        for count in (43_000, history_limit + 1):
            original = {'url': 'https://example.org/702', 'title': '702', 'content': '7' * count}
            messages = initial + tool_transcript(initial, assistant, {'call_0': original}, history_limit)
            rendered = flash_request(model, messages, continuation_chars=MAX_TOOL_INPUT_CHARS,system_prompt=RETRIEVAL_SYSTEM_PROMPT)
            self.assertGreater(len(wire_json(rendered['messages'])), 24_000)
            self.assertLessEqual(len(wire_json(rendered['messages'])), MAX_TOOL_INPUT_CHARS)
            data = json.loads(messages[-1]['content'])
            if count < history_limit:
                self.assertEqual(data, original)
            else:
                self.assertTrue(data['truncated'])
                self.assertEqual(data['total_length'], count)
                self.assertLess(len(data['content']), count)
                self.assertTrue(original['content'].startswith(data['content']))


class ReceiptFlow(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = local_temp()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)

    def session(self, *, folder='run', public_task='701', authorize=None, limit=20,system_prompt=None):
        ledger = ReceiptLedger(self.home, self.home / folder)
        run = ExternalSearchSession(public_task=public_task, model=MODEL, ledger=ledger,
                                    authorize=authorize or (lambda *_: True), tool_limit=limit,system_prompt=system_prompt)
        return run, ledger

    async def test_parallel_dispatch_persists_then_returns_in_provider_order(self):
        run, ledger = self.session(system_prompt=RETRIEVAL_SYSTEM_PROMPT)
        fetch_started = asyncio.Event()
        data = [{'url': 'https://forum.example.org/701', 'title': '701', 'snippet': '711',
                 'summary': ' ', 'site_name': '712', 'date': '2026-11-28',
                 'content': '999', 'authority': -1, 'rerank_score': 0}]

        async def send(stage, packet, model, *, external):
            self.assertTrue(external)
            if stage == 'flash':
                self.assertEqual(packet['messages'][0],{'role':'system','content':RETRIEVAL_SYSTEM_PROMPT})
                if len(packet['messages']) == 2:
                    return envelope(completion(call(0, 'web_search', {'query': '701'}),
                                               call(1, 'web_fetch', {'url': 'https://example.com/702#703'}),
                                               reasoning='704'))
                messages = packet['messages']
                self.assertEqual(messages[2]['reasoning_content'], '704')
                self.assertEqual([m['tool_call_id'] for m in messages[3:]], ['call_0', 'call_1'])
                first, second = (json.loads(m['content']) for m in messages[3:])
                self.assertEqual(first, {'results': [{'url': data[0]['url'], 'title': '701', 'snippet': '711',
                                                    'summary': '711', 'site_name': '712', 'date': '2026-11-28'}]})
                self.assertEqual(second['content'], '# 702\n\n703')
                self.assertEqual([r['state'] for r in ledger.summary() if r['kind'] != 'model'], ['complete'] * 2)
                return envelope(completion())
            if stage == 'search':
                self.assertEqual(packet, {'query': '701', 'count': 8, 'need_content': False})
                await asyncio.wait_for(fetch_started.wait(), timeout=1)
                return envelope({'results': data})
            self.assertEqual(packet, {'url': 'https://example.com/702'})
            fetch_started.set()
            return envelope({'title': '702', 'content': '# 702\n\n703'})

        with patch('persona_runtime.retrieval.web.search_v2.official_json_post', side_effect=send) as transport:
            self.assertEqual((await run.complete()).finish, 'tool_calls')
            rows = await run.dispatch()
            self.assertEqual([r['tool_call_id'] for r in rows], ['call_0', 'call_1'])
            self.assertTrue(all(r['raw_sha256'] for r in rows))
            self.assertEqual(await run.dispatch(), rows)
            await run.advance()
            self.assertEqual((await run.complete()).finish, 'stop')
            reopened, _ = self.session(system_prompt=RETRIEVAL_SYSTEM_PROMPT)
            self.assertEqual((await reopened.complete()).finish, 'tool_calls')
            self.assertEqual(await reopened.dispatch(), rows)
            await reopened.advance()
            self.assertEqual((await reopened.complete()).finish, 'stop')
            self.assertEqual(transport.await_count, 4)
        self.assertEqual([r['usage']['estimated_amount_usd'] for r in ledger.summary()
                          if r['kind'] in ('search', 'fetch')], ['0.00075', '0.00075'])
        with self.assertRaisesRegex(SearchV2Error, 'receipt_scope_changed'):
            self.session(public_task='702')

    async def test_invalid_arguments_and_withdrawn_egress_never_send_tools(self):
        run, ledger = self.session(authorize=lambda stage, _: stage == 'flash')
        calls = (
            call(0, 'web_search', {'query': '7' * 129}),
            call(1, 'web_search', {'query': '701', 'count': True}),
            call(2, 'web_search', '{"query":"701","query":"702"}'),
            call(3, 'web_search', {'query': '701', 'need_content': True}),
            call(4, 'web_fetch', {'url': 'http://127.0.0.1/701'}),
            call(5, 'web_fetch', {'url': 'https://example.com/701'}),
            call(6, 'other_tool', {}),
        )
        sent = AsyncMock(return_value=envelope(completion(*calls)))
        with patch('persona_runtime.retrieval.web.search_v2.official_json_post', sent):
            await run.complete()
            self.assertEqual([r['state'] for r in await run.dispatch()], ['not_sent'] * len(calls))
            await run.advance()
            self.assertEqual(sent.await_count, 1)
        self.assertEqual({r['error'] for r in ledger.summary() if r['kind'] != 'model'},
                         {'search_v2_invalid_arguments', 'search_v2_public_url_required', 'search_v2_egress_denied',
                          'search_v2_tool_not_registered'})

    async def test_known_statuses_and_empty_success_are_not_billed(self):
        statuses = (400, 401, 402, 403, 404, 408, 429, 500, 504, 200)
        calls = [call(i, 'web_search', {'query': str(status)}) for i, status in enumerate(statuses)]
        run, ledger = self.session()

        async def send(stage, args, *_a, **_kw):
            if stage == 'flash':
                return envelope(completion(*calls))
            status = int(args['query'])
            return envelope({'results': []} if status == 200 else {'error': {'code': str(status)}}, status)

        with patch('persona_runtime.retrieval.web.search_v2.official_json_post', side_effect=send) as mock:
            await run.complete()
            replies = await run.dispatch()
            self.assertEqual([r['state'] for r in replies], ['failed'] * (len(statuses) - 1) + ['empty'])
            await run.advance()
            self.assertEqual(mock.await_count, 1 + len(statuses))
        tools = [r for r in ledger.summary() if r['kind'] == 'search']
        self.assertTrue(all(r['raw_sha256'] and r['usage']['estimated_amount_usd'] == '0' for r in tools))

    async def test_unknown_tool_does_not_repeat_or_lose_successful_sibling(self):
        run, ledger = self.session()
        raw = completion(call(0, 'web_search', {'query': '701'}),
                         call(1, 'web_fetch', {'url': 'https://example.org/702'}))

        async def send(stage, packet, *_a, **_kw):
            if stage == 'flash':
                return envelope(raw)
            if stage == 'search':
                raise ModelError('web_transport_unconfirmed', diagnostics={'request_headers_sent': True})
            return envelope({'title': '702', 'content': '703'})

        with patch('persona_runtime.retrieval.web.search_v2.official_json_post', side_effect=send) as physical:
            await run.complete()
            for step in (run.dispatch, run.dispatch, run.advance):
                with self.assertRaisesRegex(SearchV2Error, 'tool_outcome_unknown'):
                    await step()
            self.assertEqual(physical.await_count, 3)
        rows = {r['kind']: r for r in ledger.summary()}
        self.assertIsNone(rows['search']['usage']['estimated_amount_usd'])
        self.assertEqual(rows['fetch']['state'], 'complete')
        self.assertIsNotNone(rows['fetch']['raw_sha256'])

    async def test_cancelled_batch_retains_completed_sibling_and_never_redispatches(self):
        run, ledger = self.session()
        pending_fetch = asyncio.Event()
        raw = completion(call(0, 'web_search', {'query': '701'}),
                         call(1, 'web_fetch', {'url': 'https://example.org/702'}))

        async def send(stage, packet, *_a, **_kw):
            if stage == 'flash':
                return envelope(raw)
            if stage == 'search':
                return envelope({'results': [{'url': 'https://example.org/701'}]})
            pending_fetch.set()
            await asyncio.Event().wait()

        with patch('persona_runtime.retrieval.web.search_v2.official_json_post', side_effect=send) as physical:
            await run.complete()
            task = asyncio.create_task(run.dispatch())
            await asyncio.wait_for(pending_fetch.wait(), timeout=1)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            with self.assertRaisesRegex(SearchV2Error, 'tool_outcome_unknown'):
                await run.dispatch()
            self.assertEqual(physical.await_count, 3)
        states = {r['kind']: r['state'] for r in ledger.summary()}
        self.assertEqual(states, {'model': 'complete', 'search': 'complete', 'fetch': 'unknown'})

    async def test_independent_concurrency_caps(self):
        run, _ = self.session()
        calls = [call(i, 'web_search', {'query': str(i)}) for i in range(4)]
        calls += [call(i, 'web_fetch', {'url': 'https://example.org/' + str(i)}) for i in range(4, 9)]
        active = {'search': 0, 'fetch': 0}
        peak = dict(active)
        barrier = asyncio.Event()

        async def send(stage, packet, *_args, **_kwargs):
            if stage == 'flash':
                return envelope(completion(*calls))
            active[stage] += 1
            peak[stage] = max(peak[stage], active[stage])
            if active == {'search': 2, 'fetch': 3}:
                barrier.set()
            await asyncio.wait_for(barrier.wait(), timeout=2)
            await asyncio.sleep(0)
            active[stage] -= 1
            return envelope({'results': []} if stage == 'search' else {'title': '702', 'content': '703'})

        with patch('persona_runtime.retrieval.web.search_v2.official_json_post', side_effect=send):
            await run.complete()
            self.assertEqual(len(await run.dispatch()), len(calls))
        self.assertEqual(peak, {'search': 2, 'fetch': 3})

    async def test_budget_and_crash_reservation_fail_closed(self):
        two = completion(call(0, 'web_search', {'query': '701'}),
                         call(1, 'web_fetch', {'url': 'https://example.org/702'}))
        run, _ = self.session(limit=1)
        with patch('persona_runtime.retrieval.web.search_v2.official_json_post', new=AsyncMock(return_value=envelope(two))) as post:
            await run.complete()
            with self.assertRaisesRegex(SearchV2Error, 'tool_budget_exhausted'):
                await run.dispatch()
            self.assertEqual(post.await_count, 1)
        crashed, ledger = self.session(folder='crashed')
        payload = flash_request(MODEL, [{'role': 'user', 'content': '701'}])
        ledger.reserve('model:0', 'model', fingerprint(payload), total_tool_limit=20)
        with patch('persona_runtime.retrieval.web.search_v2.official_json_post', new=AsyncMock()) as post:
            with self.assertRaisesRegex(SearchV2Error, 'model_outcome_unknown'):
                await crashed.complete()
            post.assert_not_awaited()


class Wire(unittest.IsolatedAsyncioTestCase):
    async def test_official_transport_keeps_key_only_in_header_and_blocks_payload_echo(self):
        sent = []

        class Body:
            async def iter_chunked(self, size):
                yield b'{"results":[]}'

        class Response:
            status = 200
            content = Body()

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_):
                pass

        class Session:
            def __init__(self, **kwargs):
                self.options = kwargs

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_):
                pass

            def post(self, url, **kwargs):
                sent.append((url, kwargs, self.options))
                return Response()

        with patch('persona_runtime.retrieval.web.knowledge_web_transport.unprotect', return_value=BEARER), \
             patch('persona_runtime.providers.network_proxy.configured_proxy', return_value='http://127.0.0.1:7890'), \
             patch('persona_runtime.retrieval.web.knowledge_web_transport.aiohttp.ClientSession', Session):
            data = flash_request(MODEL, [{'role': 'user', 'content': '701'}])
            await official_json_post('flash', data, MODEL, external=True)
            await official_json_post('search', {'query': '701', 'count': 8, 'need_content': False}, MODEL, external=True)
            await official_json_post('fetch', {'url': 'https://forum.example.org/702'}, MODEL, external=True)
            with self.assertRaisesRegex(ModelError, 'credential_in_payload'):
                await official_json_post('flash', data | {'messages': [{'role': 'user', 'content': BEARER}]},
                                         MODEL, external=True)
            with self.assertRaisesRegex(ModelError, 'web_official_account_required'):
                await official_json_post('search', {'query': '701'}, MODEL | {'base_url': 'https://example.org'},
                                         external=True)
        self.assertEqual([url for url, _, _ in sent], ['https://api.deepseek.com/v1/chat/completions',
                           'https://api.deepseek.com/v1/tools/search', 'https://api.deepseek.com/v1/tools/fetch'])
        for _, request, options in sent:
            self.assertFalse(options['trust_env'])
            self.assertFalse(request['allow_redirects'])
            self.assertEqual(request['proxy'], 'http://127.0.0.1:7890')
            self.assertEqual(request['headers']['Authorization'], 'Bearer ' + BEARER)
            self.assertNotIn(BEARER, wire_json(request['json']))
            self.assertNotIn(MODEL['encrypted_key'], wire_json(request['json']))
