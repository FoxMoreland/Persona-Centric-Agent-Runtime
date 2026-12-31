import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from persona_runtime.retrieval.knowledge_general import IndependentWebTools
from persona_runtime.foundation.models import RuntimeErrorBase


def payload(stage, **args):
    return {'knowledge_processing': {'stage': 'conversation_' + stage, 'input': args}}


class SearchV2SourcePolicy(unittest.IsolatedAsyncioTestCase):
    def test_search_keeps_provider_order_without_authority_or_score_gate(self):
        community = 'https://forum.example.org/701'
        publication = 'https://www.example.net/702'
        unscored = 'https://community.example.com/703'
        raw = {'results': [
            {'url': community, 'title': '701', 'snippet': '711', 'authority': 0, 'rerank_score': 0.01},
            {'url': publication, 'title': '702', 'summary': '712', 'authority': 5, 'rerank_score': 9},
            {'url': unscored, 'title': '703', 'summary': '713'},
            {'url': 'http://localhost/704', 'title': '704', 'authority': 5, 'rerank_score': 9},
        ]}
        result = IndependentWebTools.accept(payload('search'), json.dumps(raw))
        self.assertEqual([s['url'] for s in result['sources']], [community, publication, unscored])
        self.assertEqual([s['kind'] for s in result['sources']], ['search_summary'] * 3)
        self.assertEqual(result['sources'][0]['summary'], '711')
        self.assertIsNone(result['sources'][0]['date'])

    async def test_community_fetch_does_not_require_authority_or_second_source(self):
        tools = IndependentWebTools(SimpleNamespace(store=None, service=None))
        url = 'https://forum.example.org/701'
        model = {'base_url': 'https://api.deepseek.com/v1'}
        work = payload('fetch', url=url)
        with patch('persona_runtime.retrieval.web.knowledge_web_transport.request',
                   new=AsyncMock(return_value=json.dumps({'title': '701', 'content': '711'}))) as send:
            raw = await tools.execute(model, work)
            send.assert_awaited_once_with('fetch', {'url': url}, model)
        self.assertEqual(IndependentWebTools.accept(work, raw), {
            'readable': True,
            'sources': [{'url': url, 'title': '701', 'content': '711', 'kind': 'page_content'}],
        })

    async def test_nonpublic_fetch_is_still_blocked_before_transport(self):
        tools = IndependentWebTools(SimpleNamespace(store=None, service=None))
        model = {'base_url': 'https://api.deepseek.com/v1'}
        with patch('persona_runtime.retrieval.web.knowledge_web_transport.request', new=AsyncMock()) as send:
            for url in ('http://localhost/701', 'http://127.0.0.1/702', 'http://10.0.0.1/703'):
                with self.subTest(url=url), self.assertRaisesRegex(RuntimeErrorBase, 'public_web_address_required'):
                    await tools.execute(model, payload('fetch', url=url))
            send.assert_not_awaited()
