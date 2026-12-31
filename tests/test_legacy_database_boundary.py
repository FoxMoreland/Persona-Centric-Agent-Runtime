"""DATA-004. Old executables must remain reproducible without upgrading their databases."""

from contextlib import closing
import hashlib
from pathlib import Path
import shutil
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from persona_runtime.foundation.models import RuntimeErrorBase
from persona_runtime.foundation.paths import RuntimePaths
from persona_runtime.persistence.storage import Store
from tests import test_dialogue_schema_migration as legacy


def contents(root):
    return {
        p.relative_to(root): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in root.rglob("*")
        if p.is_file()
    }


class LegacyDatabaseBoundary(unittest.TestCase):
    def setUp(self):
        if (
            not shutil.which("git")
            or not (Path(__file__).resolve().parents[1] / ".git").exists()
        ):
            self.skipTest(
                "This check requires a full Git checkout including historical branches"
            )
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def check_old_version(self, version, commit):
        paths = RuntimePaths(self.root / str(version))
        store = Store(paths)
        actual, *events = legacy.DialogueMigration.old_program(self, commit, paths.home)
        self.assertEqual(actual, version)
        self.assertEqual(len(events), 2)
        before = contents(paths.home)
        with self.assertRaisesRegex(
            RuntimeErrorBase, "pcar_legacy_configuration_incompatible"
        ):
            store.initialize()
        self.assertEqual(contents(paths.home), before)
        with closing(
            sqlite3.connect(store.path.as_uri() + "?mode=ro&immutable=1", uri=True)
        ) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], version)
            self.assertEqual(
                db.execute(
                    "SELECT count(*) FROM events WHERE id IN (?, ?)", events
                ).fetchone()[0],
                2,
            )
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")

    def test_schema_27_is_untouched(self):
        self.check_old_version(27, "5c3509ee17fba66240b1c0409a8f0f2b40883c98")

    def test_schema_32_is_untouched(self):
        self.check_old_version(32, "8834d037bf449f014114a93566b976b260ed32e3")

    def test_schema_33_is_untouched(self):
        self.check_old_version(33, "d866e3dc7f8e6debae6563b0a6bd31ecf649fd82")
