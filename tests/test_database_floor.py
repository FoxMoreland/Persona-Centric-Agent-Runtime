"""Community database boundary. Keep release identifiers separate from DB schemas."""

import hashlib
import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from persona_runtime import community_launch as launch
from persona_runtime.dialogue.companion import companion_identity as identity
from persona_runtime.providers.community_models import AUTH, JOURNAL
from persona_runtime.foundation.models import RuntimeErrorBase
from persona_runtime.foundation.paths import RuntimePaths


def snapshot(folder):
    return {
        p.relative_to(folder): hashlib.sha256(p.read_bytes()).digest()
        for p in folder.rglob("*")
        if p.is_file()
    }


class DatabaseFloor(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        # launch() edits three keys. Isolate its mapping without clearing the
        # Windows process environment and dropping existing empty Git values.
        self.enterContext(patch("os.environ", dict(os.environ)))
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name).resolve()
        self.paths = RuntimePaths(self.folder / "profile")
        launch.initialize(self.paths, "700", "701", "7100", True)
        self.auth = self.paths.home / AUTH
        self.current = launch.read(self.auth)

    async def test_old_or_unknown_edition_never_enters_settings_repair_or_server(self):
        card = launch.private(self.paths.home / identity.CARD)
        prior = launch.own_texts(*card).previous
        older = self.current.copy()
        older.pop("community_revision")
        for auth in (
            older,
            dict(self.current, edition=prior),
            dict(self.current, edition="0" * 64),
        ):
            with self.subTest(
                revision=auth.get("community_revision"), edition=auth.get("edition")
            ):
                self.auth.write_text(json.dumps(auth), encoding="utf-8")
                before = snapshot(self.folder)
                with (
                    patch.object(launch, "recover_settings") as recovery,
                    patch.object(launch, "ConversationHost") as host,
                ):
                    with self.assertRaisesRegex(
                        RuntimeErrorBase,
                        "community_migration_required|community_edition_changed",
                    ):
                        await launch.launch(self.folder, headless=True)
                    with self.assertRaisesRegex(
                        RuntimeErrorBase,
                        "community_migration_required|community_edition_changed",
                    ):
                        launch.open_work(self.paths, None)
                    recovery.assert_not_called()
                    host.assert_not_called()
                self.assertEqual(snapshot(self.folder), before)

    async def test_current_reopens_with_no_automatic_conversion(self):
        with patch("persona_runtime.persistence.conversation_backup.backup") as backup:
            work = launch.open_work(self.paths, None)
            self.assertEqual(work.history()["messages"], [])
            await work.close()
            backup.assert_not_called()

    async def test_settings_journal_can_recover_a_partially_replaced_current_card(self):
        work = launch.open_work(self.paths, None)
        revision = work.pair["revision"]
        await work.close()
        identity._snapshot(self.paths.home, revision)
        launch.store_private(self.paths.home / identity.CARD, ["702", "703"])
        work = launch.open_work(self.paths, None)
        await work.close()
        self.assertFalse((self.paths.home / JOURNAL).exists())
        self.assertEqual(
            launch.private(self.paths.home / identity.CARD), ["700", "701"]
        )

    def test_error_describes_assisted_migration_without_raw_data(self):
        notice = launch.startup_error(RuntimeErrorBase("community_migration_required"))
        self.assertIn("2.2", notice)
        self.assertIn("联系项目开发者", notice)
        self.assertNotIn(str(self.paths.home), notice)
