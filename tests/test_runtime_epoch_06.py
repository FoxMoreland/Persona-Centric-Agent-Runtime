"""Fresh instance and refusal to resume the retired runtime generation."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from persona_runtime.foundation.config import ConfigStore
from persona_runtime.foundation.models import RuntimeErrorBase
from persona_runtime.ordinary_providers import registered
from persona_runtime.foundation.paths import RuntimePaths
from persona_runtime.memory.portable_memory import import_export
from persona_runtime.persistence.storage import SCHEMA_VERSION, Store


class RuntimeEpoch(unittest.TestCase):
    def setUp(self):
        scratch_root=RuntimePaths.from_environment().home/'tmp'
        scratch_root.mkdir(parents=True,exist_ok=True)
        scratch=TemporaryDirectory(prefix='pcar-06-',dir=scratch_root)
        self.addCleanup(scratch.cleanup)
        self.paths=RuntimePaths(Path(scratch.name))
        self.config=ConfigStore(self.paths)
        self.store=Store(self.paths)

    def test_fresh_instance_and_reopen(self):
        self.assertEqual(self.config.initialize()['version'],4)
        self.store.initialize()
        self.store.initialize()
        with self.store.connection() as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0],SCHEMA_VERSION)
        self.assertIsNone(registered(self.config))

    def test_schema_36_refused_without_modifying_database(self):
        path=self.store.path
        path.parent.mkdir(parents=True)
        with closing(sqlite3.connect(path)) as db:
            db.execute("PRAGMA user_version=36")
        before=path.read_bytes()
        with self.assertRaisesRegex(RuntimeErrorBase,'legacy_database_incompatible'):
            self.store.initialize()
        with self.assertRaisesRegex(RuntimeErrorBase,'legacy_database_incompatible'):
            self.config.initialize()
        self.assertEqual(path.read_bytes(),before)
        self.assertFalse(self.config.file.exists())

    def test_config_v3_and_legacy_payloads_are_not_admitted(self):
        self.config.file.parent.mkdir()
        raw=json.dumps({'version':3}).encode()
        self.config.file.write_bytes(raw)
        with self.assertRaisesRegex(RuntimeErrorBase,'legacy_configuration_incompatible'):
            self.config.initialize()
        self.assertEqual(self.config.file.read_bytes(),raw)
        marker=self.paths.home/'private/ordinary-reply/registration.json'
        marker.parent.mkdir(parents=True)
        marker.write_text('{}',encoding='utf-8')
        with self.assertRaisesRegex(RuntimeErrorBase,'legacy_private_assembly_incompatible'):
            registered(self.config)
        with self.assertRaisesRegex(RuntimeErrorBase,'legacy_business_export_incompatible'):
            import_export(self.store,{'format_version':23},None,'test')

    def test_owner_channel_and_general_channel_use_different_scopes(self):
        from types import SimpleNamespace
        from persona_runtime.ordinary_providers import ReviewedPrivateChatProviders
        check=ReviewedPrivateChatProviders.check_channel
        check(SimpleNamespace(audience='owner'),'desktop')
        for channel in ('group','unknown'):
            with self.subTest(channel=channel), self.assertRaisesRegex(RuntimeErrorBase,'owner_scope_required'):
                check(SimpleNamespace(audience='owner'),channel)
        for audience in ('owner','general'):
            with self.subTest(audience=audience), self.assertRaisesRegex(RuntimeErrorBase,'direct_qq_durable_ingress_required'):
                check(SimpleNamespace(audience=audience),'qq')

    def test_old_route_cannot_bind_or_resume(self):
        from persona_runtime.dialogue.replies.private_reply_entry import bind,selected
        self.config.initialize()
        self.store.initialize()
        with self.store.connection(write=True) as db:
            for route in ('maibot-private-v1','maibot-private-v2','maibot-private-v3'):
                with self.assertRaisesRegex(RuntimeErrorBase,'legacy_message_chain_incompatible'):
                    bind(db,'unbound','instance',route)
            db.execute('INSERT INTO private_reply_instances VALUES(?,?)',('instance','maibot-private-v3'))
            with self.assertRaisesRegex(RuntimeErrorBase,'legacy_message_chain_incompatible'):
                selected(db,'instance')
            self.assertFalse(db.execute("SELECT 1 FROM sqlite_master WHERE name='private_reply_reviews'").fetchone())
