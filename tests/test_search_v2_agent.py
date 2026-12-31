"""Offline contracts for Jev gating and the bounded Search V2 agent."""

import asyncio
import json
from pathlib import Path
import unittest
from unittest.mock import AsyncMock, patch

from persona_runtime.dialogue.chat import ModelError
from persona_runtime.retrieval.web.search_v2_agent import JevReceipt, PublicTask, S3_OUTPUT_TOKENS, retrieve
from persona_runtime.retrieval.web.search_v2_protocol import SearchV2Error
from persona_runtime.retrieval.web.search_v2_receipts import ReceiptLedger
from tests.test_m9r0_native_contract import local_temp
from tests.test_search_v2_tools import MODEL, call, completion, envelope


def decision(choice, task=None):
    return JevReceipt.from_received(json.dumps({'answers': {'route': {'choice': choice}}}), task)


class AgentTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        base = local_temp()
        self.addCleanup(base.cleanup)
        self.home = Path(base.name)
        self.task = PublicTask('701')

    def ledger(self, label='run'):
        return ReceiptLedger(self.home, self.home / label)

    def run_web(self, ledger, *, task=None, authorize=lambda *_: True, **limits):
        task = task or self.task
        return retrieve(decision=decision('web', task), public_task=task, model=MODEL,
                        ledger=ledger, authorize=authorize, **limits)

    async def test_jev_none_and_unbound_task_have_zero_network(self):
        with patch('persona_runtime.retrieval.web.search_v2.official_json_post', new=AsyncMock()) as post:
            none = await retrieve(decision=decision('none'), public_task=None, model=None, ledger=None, authorize=None)
            mismatch = await retrieve(decision=decision('web', self.task), public_task=PublicTask('702'),
                                      model=None, ledger=None, authorize=None)
            self.assertEqual((none.state, none.stop_reason), ('not_requested', 'jev_none'))
            self.assertEqual((mismatch.state, mismatch.stop_reason), ('denied', 'public_task_not_approved'))
            self.assertFalse(mismatch.materials)
            post.assert_not_awaited()
        with self.assertRaisesRegex(SearchV2Error, 'jev_receipt_required'):
            await retrieve(decision={'choice': 'web'}, public_task=self.task, model=None, ledger=None, authorize=None)

    async def test_preflight_dispatch_order_and_duplicate_recovery(self):
        actual=[]
        task=PublicTask('701\n702',queries=('701','702'))
        ledger=self.ledger()
        async def wire(stage,packet,*args,**kwargs):
            actual.append((stage,packet))
            if stage=='search':
                return envelope({'results':[{'url':'https://example.org/'+packet['query'],'summary':'703'}]})
            if len(packet['messages'])==1:
                self.assertEqual([m['arguments']['query'] for m in json.loads(packet['messages'][0]['content'])['materials']],['701','702'])
                return envelope(completion(call(1,'web_search',{'query':'701'})))
            return envelope(completion())
        with patch('persona_runtime.retrieval.web.search_v2.official_json_post',side_effect=wire):
            result=await self.run_web(ledger,task=task)
            self.assertEqual([stage for stage,_ in actual],['search','search','flash','flash'])
            self.assertEqual(result,await self.run_web(ledger,task=task))
        self.assertEqual(len(actual),4)
        self.assertEqual(len(result.materials),2)
        self.assertEqual(ledger.summary()[3]['diagnostics']['reused_from'],'initial:0')

    async def test_direct_fetch_precedes_model_stop(self):
        url='https://example.org/701'
        task=PublicTask('701',(url,),('701',))
        with patch('persona_runtime.retrieval.web.search_v2.official_json_post',side_effect=[
                envelope({'title':'702','content':'703'}), envelope(completion())]) as post:
            result=await self.run_web(self.ledger(),task=task)
        self.assertEqual([c.args[0] for c in post.await_args_list],['fetch','flash'])
        self.assertEqual(post.await_args_list[0].args[1],{'url':url})
        self.assertEqual(result.state,'complete')

    async def test_expanded_prefix_survives_planner_seed_and_continuation(self):
        context={'current':[{'ref':1,'text':'701'}], 'history':[{'messages':[{'ref':i+2,'text':'7'*8900}]} for i in range(25)],
                 'references':[],'as_of':'2026-11-29'}
        from persona_runtime.persistence.archive import encoded
        task=PublicTask('701',context=encoded(context))
        actual=[]
        async def wire(stage,packet,*args,**kwargs):
            actual.append(stage)
            if stage=='search':
                return envelope({'results':[{'url':'https://example.org/701','summary':'8'*210000}]})
            if stage=='fetch':
                return envelope({'content':'9'*210000})
            messages=packet['messages']
            if packet['tool_choice']=='required':
                self.assertEqual(messages[-1]['content'],encoded(context))
                return envelope(completion(call(1,'web_search',{'query':'701'})))
            self.assertEqual(json.loads(messages[1]['content'])['task'],context)
            if len(messages)==2:
                return envelope(completion(call(2,'web_fetch',{'url':'https://example.org/701'})))
            return envelope(completion())
        with patch('persona_runtime.retrieval.web.search_v2.official_json_post',side_effect=wire):
            result=await self.run_web(self.ledger(),task=task,planner_system='702',system_prompt='703')
        self.assertEqual(result.state,'complete')
        self.assertEqual(actual,['flash','search','flash','fetch','flash'])

    async def test_planner_failure_and_quota_have_distinct_outcomes(self):
        from persona_runtime.foundation.call_limits import CallLimitPending
        task=PublicTask('701',context='{}')
        with patch('persona_runtime.retrieval.web.search_v2.official_json_post',return_value=envelope(completion())) as post:
            result=await self.run_web(self.ledger(),task=task,planner_system='702')
            self.assertEqual(result.stop_reason,'search_v2_planner_invalid')
            self.assertEqual(post.await_count,1)
            def exhausted(stage):
                raise CallLimitPending('701','hourly',100)
            result=await self.run_web(self.ledger('quota'),task=PublicTask('701',queries=('701',)),admit=exhausted)
            self.assertEqual(result.stop_reason,'quota_hourly')
            self.assertEqual(post.await_count,1)

    async def test_agent_can_search_fetch_selected_page_search_again_and_stop(self):
        ledger = self.ledger()
        page = 'https://forum.example.org/711'
        other = 'https://example.org/712'
        flashes = iter((
            completion(call(0, 'web_search', {'query': '701'})),
            completion(call(1, 'web_fetch', {'url': page})),
            completion(call(2, 'web_search', {'query': '702'})),
            completion(),
        ))
        observed = []

        async def send(stage, payload, *_a, **_kw):
            observed.append((stage, payload))
            if stage == 'flash':
                return envelope(next(flashes))
            if stage == 'search':
                urls = (page, other) if payload['query'] == '701' else (other,)
                return envelope({'results': [{'url': url, 'summary': '711'} for url in urls]})
            self.assertEqual(payload, {'url': page})
            return envelope({'title': '711', 'content': '# 711\n\n712'})

        with patch('persona_runtime.retrieval.web.search_v2.official_json_post', side_effect=send):
            result = await self.run_web(ledger)
        self.assertEqual([stage for stage, _ in observed], ['flash', 'search', 'flash', 'fetch', 'flash', 'search', 'flash'])
        self.assertEqual((result.state, result.stop_reason, result.tool_rounds), ('complete', 'model_stop', 3))
        self.assertEqual(result.text, '701')
        self.assertEqual([ref.kind for ref in result.materials], ['search', 'fetch', 'search'])
        body = result.materials[1]
        self.assertEqual(ledger.material(body.operation, body.raw_sha256)['content'], '# 711\n\n712')
        last = observed[-1][1]
        self.assertEqual(last['thinking'], {'type': 'enabled'})
        self.assertEqual(last['tool_choice'], 'auto')
        self.assertTrue(all(args['max_tokens'] == 81920 for stage, args in observed if stage == 'flash'))
        self.assertEqual([m['tool_call_id'] for m in last['messages'] if m['role'] == 'tool'],
                         ['call_0', 'call_1', 'call_2'])

    async def test_search_only_with_exact_reuse_in_parallel_and_across_rounds(self):
        ledger = self.ledger()
        first = completion(call(0, 'web_search', {'query': '701'}), call(1, 'web_search', {'query': '701', 'count': 8}))
        next_calls = completion(call(2, 'web_search', {'query': '701'}))
        rounds = iter((first, next_calls, completion()))
        searches = []

        async def send(stage, payload, *_a, **_kw):
            if stage == 'flash':
                return envelope(next(rounds))
            self.assertEqual(stage, 'search')
            searches.append(payload)
            await asyncio.sleep(0)
            return envelope({'results': [{'url': 'https://forum.example.org/701'}]})

        with patch('persona_runtime.retrieval.web.search_v2.official_json_post', side_effect=send) as post:
            result = await self.run_web(ledger)
            self.assertEqual(post.await_count, 4)
            # Restart from the same receipts, including the aliased call IDs.
            self.assertEqual(await self.run_web(ledger), result)
            self.assertEqual(post.await_count, 4)
        self.assertEqual(result.state, 'complete')
        self.assertEqual(len(searches), 1)
        self.assertEqual(len(result.materials), 1)
        rows = [r for r in ledger.summary() if r['kind'] != 'model']
        self.assertEqual([r['usage']['estimated_amount_usd'] for r in rows], ['0.00075', '0', '0'])

    async def test_round_and_tool_action_budgets_return_existing_material_without_extra_search(self):
        for label, max_rounds, tool_limit, expected in (
            ('round', 1, 10, 'tool_round_limit'),
            ('action', 3, 1, 'search_v2_tool_budget_exhausted'),
        ):
            with self.subTest(label=label):
                ledger = self.ledger(label)
                flash = iter((completion(call(0, 'web_search', {'query': '701'})),
                              completion(call(1, 'web_search', {'query': '702'}))))

                async def send(stage, *_a, **_kw):
                    if stage == 'flash':
                        return envelope(next(flash))
                    return envelope({'results': [{'url': 'https://forum.example.org/701'}]})

                with patch('persona_runtime.retrieval.web.search_v2.official_json_post', side_effect=send) as post:
                    brief = await self.run_web(ledger, max_rounds=max_rounds, tool_limit=tool_limit)
                self.assertEqual((brief.state, brief.stop_reason), ('partial', expected))
                self.assertIsNone(brief.text)
                self.assertEqual((len(brief.materials), post.await_count), (1, 3))

    async def test_context_budget_falls_back_to_receipts_if_tool_block_cannot_fit(self):
        ledger = self.ledger()

        async def send(stage, *_a, **_kw):
            if stage == 'flash':
                return envelope(completion(call(0, 'web_search', {'query': '701'}), reasoning='7' * 500))
            return envelope({'results': [{'url': 'https://forum.example.org/701'}]})

        with patch('persona_runtime.retrieval.web.search_v2.official_json_post', side_effect=send) as post:
            result = await self.run_web(ledger, continuation_chars=240)
        self.assertEqual((result.state, result.stop_reason), ('partial', 'search_v2_model_input_too_large'))
        self.assertEqual(len(result.materials), 1)
        self.assertEqual(post.await_count, 2)

    async def test_saturated_history_rebalances_only_tool_data_and_preserves_receipts(self):
        ledger = self.ledger()
        url = 'https://forum.example.org/711'
        limit = 1500
        first = completion(call(0, 'web_search', {'query': '701'}), reasoning='710')
        second = completion(call(1, 'web_fetch', {'url': url}), reasoning='720')
        replies = iter((first, second, completion()))
        messages = []

        async def send(stage, packet, *_a, **_kw):
            if stage == 'flash':
                messages.append(packet['messages'])
                return envelope(next(replies))
            if stage == 'search':
                return envelope({'results': [{'url': url, 'title': '711', 'summary': '7' * 6000}]})
            return envelope({'title': '711', 'content': '8' * 2000})

        with patch('persona_runtime.retrieval.web.search_v2.official_json_post', side_effect=send) as post:
            result = await self.run_web(ledger, continuation_chars=limit)
        self.assertEqual((result.state, result.tool_rounds, post.await_count), ('complete', 2, 5))
        self.assertEqual(messages[-1][1], messages[1][1])
        self.assertEqual(messages[-1][3]['reasoning_content'], '720')
        self.assertEqual([m['tool_call_id'] for m in messages[-1] if m['role'] == 'tool'], ['call_0', 'call_1'])
        old, new = [json.loads(m['content']) for m in messages[-1] if m['role'] == 'tool']
        self.assertTrue(old['truncated'])
        self.assertEqual(old['total_results'], 1)
        self.assertTrue(new['truncated'])
        self.assertEqual(new['total_length'], 2000)
        for ref, field, size in ((result.materials[0], 'results', 6000), (result.materials[1], 'content', 2000)):
            full = ledger.material(ref.operation, ref.raw_sha256)[field]
            self.assertEqual(len(full[0]['summary'] if field == 'results' else full), size)

    async def test_fetch_only_uses_visible_or_explicit_public_urls(self):
        seed = 'https://forum.example.org/701'
        other = 'https://example.org/702'
        task = PublicTask('701', (seed,))
        ledger = self.ledger()
        flashes = iter((completion(call(0, 'web_fetch', {'url': other}), call(1, 'web_fetch', {'url': seed})),
                        completion()))
        seen = []

        async def send(stage, args, *_a, **_kw):
            if stage == 'flash':
                return envelope(next(flashes))
            seen.append(args['url'])
            return envelope({'title': '701', 'content': '702'})

        with patch('persona_runtime.retrieval.web.search_v2.official_json_post', side_effect=send):
            result = await self.run_web(ledger, task=task)
        self.assertEqual(seen, [seed])
        self.assertEqual(result.state, 'complete')
        self.assertEqual([(r['state'], r['error']) for r in ledger.summary() if r['kind'] == 'fetch'],
                         [('not_sent', 'search_v2_egress_denied'), ('complete', None)])

    async def test_scope_revoked_after_tool_receipt_does_not_continue_or_release_material(self):
        ledger = self.ledger()
        grant = True

        async def send(stage, *_a, **_kw):
            nonlocal grant
            if stage == 'flash':
                return envelope(completion(call(0, 'web_search', {'query': '701'})))
            grant = False
            return envelope({'results': [{'url': 'https://forum.example.org/701'}]})

        with patch('persona_runtime.retrieval.web.search_v2.official_json_post', side_effect=send) as post:
            result = await self.run_web(ledger, authorize=lambda *_: grant)
        self.assertEqual((result.state, result.stop_reason), ('denied', 'search_v2_egress_denied'))
        self.assertEqual(result.materials, ())
        self.assertEqual(post.await_count, 2)
        self.assertTrue(any(r['kind'] == 'search' and r['state'] == 'complete' for r in ledger.summary()))

    async def test_unknown_does_not_send_queued_search_or_replay(self):
        ledger = self.ledger()
        calls = [call(i, 'web_search', {'query': str(i)}) for i in (701, 702, 703)]
        two_started = asyncio.Event()
        observed = []

        async def send(stage, args, *_a, **_kw):
            if stage == 'flash':
                return envelope(completion(*calls))
            observed.append(args['query'])
            if args['query'] == '701':
                await two_started.wait()
                raise ModelError('web_transport_unconfirmed', diagnostics={'request_headers_sent': True})
            two_started.set()
            await asyncio.sleep(0)
            return envelope({'results': [{'url': 'https://forum.example.org/702'}]})

        with patch('persona_runtime.retrieval.web.search_v2.official_json_post', side_effect=send) as post:
            result = await self.run_web(ledger)
            self.assertEqual(result.state, 'blocked_unknown')
            self.assertEqual(len(result.materials), 1)
            self.assertEqual(await self.run_web(ledger), result)
        self.assertEqual(observed, ['701', '702'])
        self.assertEqual(post.await_count, 3)

    async def test_deadline_in_flight_records_unknown_not_success(self):
        ledger = self.ledger()

        async def send(stage, *_a, **_kw):
            if stage == 'flash':
                return envelope(completion(call(0, 'web_search', {'query': '701'})))
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError as e:
                e.diagnostics = {'request_headers_sent': True}
                raise

        with patch('persona_runtime.retrieval.web.search_v2.official_json_post', side_effect=send) as post:
            result = await self.run_web(ledger, total_timeout=.2)
        self.assertEqual((result.state, result.stop_reason), ('blocked_unknown', 'task_deadline'))
        self.assertEqual(post.await_count, 2)
        self.assertIsNone(ledger.summary()[-1]['usage']['estimated_amount_usd'])

    async def test_model_stops_without_material_does_not_export_unverified_brief(self):
        with patch('persona_runtime.retrieval.web.search_v2.official_json_post', new=AsyncMock(return_value=envelope(completion()))) as post:
            result = await self.run_web(self.ledger())
        self.assertEqual((result.state, result.stop_reason, result.text), ('unavailable', 'model_stop', None))
        self.assertEqual(post.await_count, 1)

    async def test_expansion_changes_only_output_budget_and_keeps_settled_receipts(self):
        ledger = self.ledger()
        truncated = completion()
        truncated['choices'][0]['finish_reason'] = 'length'
        truncated['usage'] = {'completion_tokens': 8192}
        first = completion(call(0, 'web_search', {'query': '701'}))
        flashes = iter((first, truncated))
        old_final = None

        async def send_old(stage, packet, *_a, **_kw):
            nonlocal old_final
            if stage == 'flash':
                if len(packet['messages']) > 1:
                    old_final = packet
                return envelope(next(flashes))
            return envelope({'results': [{'url': 'https://forum.example.org/701'}]})

        with patch('persona_runtime.retrieval.web.search_v2.official_json_post', side_effect=send_old):
            result = await self.run_web(ledger, output_tokens=None)
        self.assertEqual((result.state, result.stop_reason), ('partial', 'search_v2_model_length'))
        baseline = ledger.summary()
        with patch('persona_runtime.retrieval.web.search_v2.official_json_post',
                   new=AsyncMock(return_value=envelope(completion()))) as post:
            final = await self.run_web(ledger, resume_saved_length=True)
            self.assertEqual(await self.run_web(ledger, resume_saved_length=True), final)
            self.assertEqual(post.await_count, 1)
            stage, uploaded, _ = post.await_args.args
            self.assertEqual(stage, 'flash')
            self.assertEqual(uploaded, old_final | {'max_tokens': S3_OUTPUT_TOKENS})
        self.assertEqual((final.state, final.stop_reason), ('complete', 'model_stop'))
        self.assertEqual(result.materials, final.materials)
        self.assertEqual(ledger.summary()[:-1], baseline)
        self.assertEqual(ledger.summary()[-1]['operation'], 'model:1:expanded-output')

    async def test_expansion_refuses_unproven_length_and_does_not_fill_missing_history(self):
        truncated = completion()
        truncated['choices'][0]['finish_reason'] = 'length'
        truncated['usage'] = {'completion_tokens': 52}
        bad = self.ledger('unconfirmed_length')
        absent = self.ledger('never_dispatched')
        with patch('persona_runtime.retrieval.web.search_v2.official_json_post', new=AsyncMock(return_value=envelope(truncated))):
            await self.run_web(bad, output_tokens=None)
            await self.run_web(absent, output_tokens=None, authorize=lambda *_: False)
        with patch('persona_runtime.retrieval.web.search_v2.official_json_post', new=AsyncMock()) as post:
            with self.assertRaisesRegex(SearchV2Error, 'saved_length_required'):
                await self.run_web(bad, resume_saved_length=True)
            with self.assertRaisesRegex(SearchV2Error, 'saved_history_incomplete'):
                await self.run_web(absent, resume_saved_length=True)
            post.assert_not_awaited()

    async def test_unknown_expanded_output_is_not_resent(self):
        ledger = self.ledger()
        truncated = completion()
        truncated['choices'][0]['finish_reason'] = 'length'
        truncated['usage'] = {'completion_tokens': 8192}
        with patch('persona_runtime.retrieval.web.search_v2.official_json_post', new=AsyncMock(return_value=envelope(truncated))):
            await self.run_web(ledger, output_tokens=None)
        error = ModelError('web_transport_unconfirmed', diagnostics={'request_headers_sent': True})
        with patch('persona_runtime.retrieval.web.search_v2.official_json_post', new=AsyncMock(side_effect=error)) as post:
            first = await self.run_web(ledger, resume_saved_length=True)
            second = await self.run_web(ledger, resume_saved_length=True)
            self.assertEqual(first, second)
            self.assertEqual((second.state, second.stop_reason), ('blocked_unknown', 'search_v2_model_outcome_unknown'))
            self.assertEqual(post.await_count, 1)
