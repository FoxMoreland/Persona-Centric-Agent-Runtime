"""Behavioral checks for the supported module and dispatch boundaries."""

import importlib
import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from persona_runtime.dialogue import chat, management
from persona_runtime.foundation.models import RuntimeErrorBase
from persona_runtime.providers import client, contracts
from persona_runtime.retrieval import lexical


class ModuleBoundaryTests(unittest.TestCase):
    def test_legacy_imports_share_canonical_objects(self):
        path = Path(__file__).resolve().parents[1] / "docs/development/module-map.json"
        records = json.loads(path.read_bytes())
        for name, row in records.items():
            if row["compatibility"] in {"transition", "cli", "bridge"}:
                with self.subTest(module=name):
                    original = importlib.import_module("persona_runtime." + name)
                    current = importlib.import_module(row["module"])
                    self.assertIs(original, current)

    def test_chat_reexports_use_the_same_error_client_and_tokenizer(self):
        self.assertIs(chat.ChatCompletionsClient, client.ChatCompletionsClient)
        self.assertIs(chat.ModelError, contracts.ModelError)
        self.assertIs(chat.ModelCompletion, contracts.ModelCompletion)
        self.assertIs(chat.model_tls_context, client.model_tls_context)
        self.assertIs(chat.terms, lexical.terms)
        value = contracts.ModelCompletion("701", None, {"n": 0}, native={"i": 1})
        self.assertEqual(tuple(value), ("701", None))
        self.assertEqual(value.diagnostics["n"], 0)
        self.assertEqual(value.native["i"], 1)

    def test_workbench_shutdown_and_memory_belong_to_the_same_instance(self):
        from persona_runtime.channels.desktop.desktop import Workbench
        from persona_runtime.channels.desktop.desktop_memory import MemoryUI
        from persona_runtime.channels.desktop.desktop_shutdown import ShutdownUI

        self.assertIs(Workbench.source_dialog, MemoryUI.source_dialog)
        self.assertIs(Workbench.close_window, ShutdownUI.close_window)


class ManagementTests(unittest.IsolatedAsyncioTestCase):
    async def test_knowledge_request_dispatch_is_bound_to_its_engine(self):
        a, b = MagicMock(), MagicMock()
        a.search.return_value = {"i": 1}
        b.search.return_value = {"i": 2}
        for index, kb in enumerate((a, b), 1):
            response = await management.knowledge_action(
                "knowledge.search", {}, SimpleNamespace(knowledge=kb), MagicMock(), None
            )
            self.assertEqual(json.loads(response.text), {"i": index})
            kb.search.assert_called_once_with(timeout=0)
        with self.assertRaisesRegex(RuntimeErrorBase, "unknown_knowledge_action"):
            await management.knowledge_action(
                "knowledge.invalid", {}, SimpleNamespace(knowledge=a), MagicMock(), None
            )

    async def test_evaluation_receives_only_the_selected_arguments(self):
        with patch(
            "persona_runtime.learning.evaluation.evaluation.EvaluationStore"
        ) as store:
            store.return_value.status.return_value = {"n": 3}
            response = await management.evaluation_action(
                "evaluation.status", {"i": 7}, "isolated"
            )
            store.assert_called_once_with("isolated")
            store.return_value.status.assert_called_once_with(i=7)
            self.assertEqual(json.loads(response.text), {"n": 3})
