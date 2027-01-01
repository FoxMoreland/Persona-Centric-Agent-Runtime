"""Offline model management contracts. Use numeric stand-ins and no real providers."""

import json
import tempfile
import unittest
from pathlib import Path

from persona_runtime.foundation.config import ConfigStore
from persona_runtime.foundation.models import RuntimeErrorBase
from persona_runtime.foundation.paths import RuntimePaths
from persona_runtime.providers.community_models import models
from persona_runtime.providers.management import catalog, profiles
from persona_runtime.providers.management.resolution import (
    parameters,
    resolve,
    wire_parameters,
)


class CatalogTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.config = ConfigStore(RuntimePaths(Path(temp.name).resolve()))
        self.config.initialize()
        self.state = catalog.seed(
            self.config, *models(key="7123456", jev_enabled=True, jev_key="7123457")
        )

    def edit(self, kind, **args):
        new, target = catalog.edit(self.config, self.state, dict(kind=kind, **args))
        diff = profiles.difference(
            self.state, new, grant=target if kind == "grant" else None, activating=args.get("activate")
        )
        self.state = new
        return target, diff

    def test_profiles_and_parameter_sources(self):
        med = {
            "temperature": 0.25,
            "top_p": 0.6,
            "thinking": True,
            "reasoning_effort": "high",
            "max_tokens": 1000,
            "timeout": 25,
        }
        self.edit("model", connection="main", name="deepseek-flash", params=med)
        self.edit(
            "profile",
            profile="advanced",
            tasks={
                "reply": {"model": "main", "params": {"max_tokens": 1200}},
                "contact": {"params": {"max_tokens": 200}},
            },
        )
        self.assertEqual(resolve(self.state, "reply")["values"], {"thinking": False})
        self.edit("profile", profile="advanced", activate=True)
        main = resolve(self.state, "reply")
        self.assertEqual(main["values"]["max_tokens"], 1200)
        self.assertNotIn("temperature", main["values"])
        self.assertEqual(main["values"]["top_p"], 0.95)
        self.assertEqual(resolve(self.state, "contact")["values"]["max_tokens"], 200)
        self.edit("profile", profile="advanced", tasks={"contact": {"params": {"thinking": False}}})
        notice = resolve(self.state, "contact")
        self.assertEqual(notice["values"]["temperature"], 0.25)
        self.assertEqual(notice["values"]["max_tokens"], 1000)
        self.assertNotIn("reasoning_effort", wire_parameters(notice, {}))
        self.assertEqual(self.state["models"]["main"]["params"], med)
        self.assertEqual(resolve(self.state, "action")["protocol"], "jev")

    def test_permission_and_control_differences(self):
        mid, _ = self.edit("model", connection="main", name="deepseek-v4-pro")
        _, diff = self.edit(
            "profile", profile="advanced", activate=True, tasks={"reply": {"model": mid}}
        )
        self.assertFalse(diff["control_changed"])
        self.assertFalse(diff["permissions"])
        _, diff = self.edit("profile", profile="advanced", tasks={"action": {}})
        self.assertTrue(diff["control_changed"])
        self.assertEqual([x["task"] for x in diff["permissions"]], ["action"])
        _, diff = self.edit("profile", profile="advanced", tasks={"reply": {"model": "main"}})
        self.assertTrue(diff["control_changed"])
        self.assertFalse(diff["permissions"])
        _, diff = self.edit("profile", profile="advanced", tasks={"action": {"params": {"timeout": 40}}})
        self.assertFalse(diff["control_changed"])
        self.assertEqual(resolve(self.state, "action")["timeout"], 12)
        grant, _ = self.edit("revoke", task="action")
        self.assertNotIn(grant, self.state["grants"])
        self.edit("profile", profile="advanced", activate=True)
        self.assertIsNone(resolve(self.state, "action")["grant_version"])
        self.edit("grant", task="action")
        self.assertTrue(resolve(self.state, "action")["grant_version"])

    def test_accounts_compatibility_and_privacy(self):
        cid, _ = self.edit(
            "connection",
            label="101",
            protocol="compatible",
            base_url="http://127.0.0.1:8020/v1/chat/completions",
            key="7123458",
        )
        mid, _ = self.edit(
            "model",
            name="202",
            connection=cid,
            output_field="max_completion_tokens",
            params={"max_tokens": 65},
        )
        _, diff = self.edit(
            "profile", profile="advanced", activate=True, tasks={"reply": {"model": mid}}
        )
        self.assertEqual(len(diff["permissions"]), 3)
        self.assertEqual(wire_parameters(resolve(self.state, "reply"), {})["max_completion_tokens"], 65)
        mid2, _ = self.edit("model", name="203", connection=cid)
        _, diff = self.edit("profile", profile="advanced", tasks={"reply": {"model": mid2}})
        self.assertEqual(len(diff["permissions"]), 3)
        grant = resolve(self.state, "reply")
        _, diff = self.edit(
            "connection",
            id=cid,
            label="101",
            protocol="compatible",
            base_url="http://127.0.0.1:8020/v1",
            key="7123459",
        )
        self.assertEqual(profiles.authorization(self.state, grant), "credential_retired")
        data = json.dumps(diff)
        for token in ("712345", "encrypted_key", self.state["connections"][cid]["account"]):
            self.assertNotIn(token, data)

    def test_reject_bad_inputs(self):
        for data in (
            {"timeout": True},
            {"temperature": -1},
            {"top_p": 0},
            {"max_tokens": 0},
            {"thinking": "on"},
            {"reasoning_effort": "other"},
            {"stream": True},
        ):
            with self.assertRaises(RuntimeErrorBase):
                parameters(data)
        with self.assertRaisesRegex(RuntimeErrorBase, "duplicate_backup"):
            self.edit(
                "profile", profile="advanced", tasks={"reply": {"model": "main", "backup": "main"}}
            )
        with self.assertRaisesRegex(RuntimeErrorBase, "model_in_use"):
            self.edit("remove_connection", id="jev")

    def test_stale_wire_fields_do_not_leak_between_profiles(self):
        self.edit(
            "model",
            connection="main",
            name="deepseek-flash",
            params={
                "max_tokens": 1224,
                "reasoning_effort": "max",
                "thinking": True,
                "timeout": 180,
            },
        )
        self.edit("profile", profile="advanced", activate=True, tasks={"action": {}})
        plan = resolve(self.state, "action")
        body = wire_parameters(plan, {"max_tokens": 256})
        self.assertEqual(body["thinking"], {"type": "disabled"})
        self.assertNotIn("reasoning_effort", body)
        self.assertEqual(plan["timeout"], 12)
        self.edit("profile", profile="simple", activate=True)
        self.assertEqual(resolve(self.state, "analysis")["timeout"], 120)
        self.assertNotIn("max_tokens", resolve(self.state, "reply")["values"])
