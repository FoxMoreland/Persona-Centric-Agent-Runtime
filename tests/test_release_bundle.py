"""Publication guards for a complete, data-free desktop release."""
from pathlib import Path
import tempfile
import unittest
from persona_runtime.foundation.paths import RuntimePaths
from scripts.build_desktop_bundle import build

class ReleaseBundleTests(unittest.TestCase):
    def setUp(self):
        root=RuntimePaths.from_environment().home/'tmp';root.mkdir(parents=True,exist_ok=True)
        self.temp=tempfile.TemporaryDirectory(prefix='release-',dir=root);self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)

    def test_desktop_kit_includes_the_same_frozen_prompt_for_runtime_and_picker(self):
        import json
        from zipfile import ZipFile
        from persona_runtime.imports.import_prompts import BUNDLE_PATH, BUNDLE_SHA256
        target = self.root / "desktop.zip"
        build(target, profile="scene-desktop")
        with ZipFile(target) as kit:
            manifest = json.loads(kit.read("desktop-kit.json"))
            asset = manifest["import_prompt_bundle"]
            self.assertEqual(kit.read(asset["file"]), BUNDLE_PATH.read_bytes())
            self.assertEqual(kit.read(asset["file"]), kit.read("persona_runtime/import_prompt_assets/" + BUNDLE_PATH.name))
            self.assertEqual(manifest["files"][asset["file"]]["sha256"], BUNDLE_SHA256)
            self.assertEqual(asset["sha256"], BUNDLE_SHA256)

    def test_revisioned_workbench_includes_readme_links_and_artwork(self):
        import json
        import re
        from zipfile import ZipFile

        target = self.root / "workbench.zip"
        revision = "a" * 40
        build(target, profile="scene-desktop", source_revision=revision)
        with ZipFile(target) as kit:
            manifest = json.loads(kit.read("desktop-kit.json"))
            self.assertEqual(manifest["source_revision"], revision)
            for verifier in ("scripts/verify_m8d_migration.py", "scripts/verify_m761_migration.py"):
                self.assertIn(verifier, manifest["files"])
            workbench = kit.read("persona_runtime/workbench_web/conversation.html").decode("utf-8")
            self.assertIn('<div class="brand">PCAR</div>', workbench)
            from persona_runtime.community_launch import VERSION
            self.assertIn(f"PCAR {VERSION} · 本机工作台", workbench)
            setup = kit.read("persona_runtime/workbench_web/first_run.html").decode("utf8")
            self.assertIn(f"PCAR {VERSION}</title>", setup)
            self.assertIn(f"PCAR　/　{VERSION}", setup)
            self.assertIn('id="person"', workbench)
            self.assertNotIn('id="fox"', workbench)
            self.assertNotIn('href="#fox"', workbench)
            readme = kit.read("README.md").decode("utf-8")
            links = re.findall(r'\]\(([^)]+)\)|(?:src|href)="([^"]+)"', readme)
            for link, asset in links:
                path = (link or asset).partition("#")[0]
                if path and "://" not in path:
                    self.assertIn(path, manifest["files"])

    def test_guide_and_addon_ship_with_the_revisioned_sources(self):
        import hashlib
        import json
        import posixpath
        import re
        from zipfile import ZipFile
        from scripts.build_desktop_bundle import MINECRAFT_SOURCES
        from persona_runtime.community_launch import VERSION

        target = self.root / "game.zip"
        build(target, profile="scene-desktop", source_revision="a" * 40)
        with ZipFile(target) as kit:
            manifest = json.loads(kit.read("desktop-kit.json"))
            names = set(kit.namelist())
            for required in (
                "persona_runtime/workbench_web/model_manager.html",
                "persona_runtime/workbench_web/model_manager.js",
                "persona_runtime/providers/management/dispatch.py",
                "persona_runtime/persistence/model_settings.py",
                "persona_runtime/imports/analysis_progress.py",
                "tests/test_model_management.py", "tests/test_model_dispatch.py",
                "tests/test_model_game.py", "tests/test_model_progress.py",
                "docs/development/model-management.md",
            ):
                self.assertIn(required, names)
            config = json.loads(kit.read("source-delivery.json"))
            release = config["community_build"]
            self.assertEqual(release["release"], VERSION)
            self.assertEqual(config["public_release_tags"]["windows"], "pcar-v" + VERSION)
            self.assertEqual(config["release_tag"], "pcar-v" + VERSION)
            self.assertEqual(config["schema_version"], manifest["schema_version"])
            self.assertEqual(json.loads(kit.read("docs/public/announcements.json"))["entries"][0]["id"],
                             release["announcement"])
            self.assertIn("/blob/pcar-v" + VERSION + "/docs/user/minecraft.md",
                          kit.read("docs/user/社区版.md").decode())
            self.assertIn(release["builder"], names)
            self.assertIn(release["minecraft_builder"], names)
            self.assertIn("integrations/minecraft/src/main/resources/META-INF/neoforge.mods.toml", names)
            self.assertEqual({n for n in names if n.startswith("integrations/minecraft/")}, set(MINECRAFT_SOURCES))
            self.assertFalse(any(n.lower().endswith((".ysm", ".jar", ".db", ".sqlite", ".sqlite3", ".key"))
                                 or "/saves/" in n or "/build/" in n for n in names))
            for origin in ("README.md", "docs/user/minecraft.md", "docs/product/build-2.1.md",
                           "integrations/minecraft/README.md", "assets/readme/ATTRIBUTION.md"):
                text = kit.read(origin).decode()
                for url in re.findall(r"\]\(([^)]+)\)", text):
                    local = url.partition("#")[0]
                    if local and "://" not in local:
                        self.assertIn(posixpath.normpath(posixpath.join(posixpath.dirname(origin), local)), names)
            topics = json.loads(kit.read("docs/development/topics.json"))["topics"]
            for topic in topics:
                for path in topic.get("current", []):
                    self.assertIn(path, names)
                for record in topic["records"]:
                    self.assertIn(record["path"], names)
            self.assertIn("docs/development/module-map.json", names)
            self.assertIn("scripts/topic_index.py", names)
            self.assertIn("tests/test_database_floor.py", names)
            album = json.loads(kit.read("assets/readme/provenance.json"))["files"]
            photos = [i for i in album if i["file"].startswith("2.1/")]
            self.assertEqual(len(photos), 15)
            for image in photos:
                path = "assets/readme/" + image["file"]
                self.assertEqual(hashlib.sha256(kit.read(path)).hexdigest(), image["sha256"])
                self.assertEqual(manifest["files"][path]["sha256"], image["sha256"])

    def test_trimmed_kit_can_resolve_speakers_without_experimental_modules(self):
        import subprocess
        import sys
        from zipfile import ZipFile
        target = self.root / "minimal.zip"
        build(target, profile="scene-desktop", source_revision="b" * 40)
        with ZipFile(target) as kit:
            self.assertNotIn("persona_runtime/dialogue/research/communication_consumption.py", kit.namelist())
            kit.extractall(self.root / "isolated")
        check = (
            "import sys; sys.path.insert(0,sys.argv[1]);"
            "from persona_runtime.dialogue.dialogue_context import _authorities;"
            "assert _authorities({'kind':'current','authority':'user'},'42') == ['user']"
        )
        subprocess.run([sys.executable, "-I", "-B", "-c", check, str(self.root / "isolated")],
                       cwd=self.root / "isolated", check=True)

    def test_community_model_center_cold_start_from_unpacked_sources(self):
        import os
        import subprocess
        import sys
        from zipfile import ZipFile
        archive = self.root / "models-source.zip"
        source = self.root / "extracted"
        home = self.root / "clean-instance"
        build(archive, profile="scene-desktop", source_revision="c" * 40)
        with ZipFile(archive) as kit:
            kit.extractall(source)
        program = """
import asyncio
from pathlib import Path
import sys
sys.path.insert(0, str(Path.cwd()))
from persona_runtime.channels.desktop.conversation_host import document, model_panel
from persona_runtime.community_launch import initialize, open_work
from persona_runtime.foundation.paths import RuntimePaths

async def check():
    home = RuntimePaths(Path(sys.argv[1]))
    initialize(home, "700", "701", "7100", True)
    work = open_work(home, None)
    try:
        work.provider.attach(work)
        settings = work.models.view()
        assert settings["active"] == "simple"
        assert "7100" not in str(settings)
        assert "model_preview" in model_panel()
        assert 'id="mcConfirm"' in document()
        assert "<!-- model manager -->" not in document()
    finally:
        await work.close()

asyncio.run(check())
"""
        subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", "-c", program, str(home)],
                       cwd=source, env={**os.environ, "PERSONA_RUNTIME_HOME": str(home)}, check=True)

    def test_candidate_binds_the_tree_and_includes_the_desktop_evidence_tool(self):
        import json
        from zipfile import ZipFile
        target=self.root/"candidate.zip"
        build(target,candidate_base_revision="b"*40)
        with ZipFile(target) as kit:
            manifest=json.loads(kit.read("desktop-kit.json"))
            self.assertIsNone(manifest["source_revision"])
            self.assertFalse(manifest["candidate_source"]["published"])
            self.assertIn("assets/readme/superfish-vision.webp",manifest["files"])
            self.assertIn("scripts/pcar_desktop_turn_evidence.py",manifest["files"])
            self.assertIn("scripts/private_copy_workbench.py",manifest["files"])

    def test_release_requires_revision_models_and_public_fixture_before_writing(self):
        target=self.root/'release.zip'
        with self.assertRaisesRegex(ValueError,'提交编号'):build(target,release_tag='v0.1')
        self.assertFalse(target.exists())

    def test_prepared_release_requires_frozen_tree_and_matching_tag(self):
        from scripts.build_desktop_bundle import PUBLIC_FIXTURE_SHA256
        target=self.root/'pending.zip'
        with self.assertRaisesRegex(ValueError,'冻结源码树'):
            build(target, prepared_tag='v0.3', candidate_base_revision='a'*40)
        with self.assertRaisesRegex(ValueError,'标签与交付清单'):
            build(target,self.root,prepared_tag='v0.2',prepared_tree='b'*40,
                  candidate_base_revision='a'*40,artificial_fixture=self.root/'unused.zip')
        self.assertNotEqual(PUBLIC_FIXTURE_SHA256['v0.2'],PUBLIC_FIXTURE_SHA256['v0.3'])
        self.assertFalse(target.exists())

    def test_build_refuses_a_changed_prompt_bundle_before_creating_the_zip(self):
        from unittest.mock import patch
        prompt = self.root / "edited.json"
        prompt.write_bytes(b"{}")
        output = self.root / "rejected.zip"
        with patch("persona_runtime.imports.import_prompts.BUNDLE_PATH", prompt), self.assertRaisesRegex(ValueError, "提示词"):
            build(output, profile="scene-desktop")
        self.assertFalse(output.exists())

    def test_unapproved_migration_package_cannot_become_a_public_sample(self):
        fixture=self.root/'user-business.zip';fixture.write_bytes(b'artificial secret-bearing package used only for this rejection test')
        target=self.root/'release.zip'
        with self.assertRaisesRegex(ValueError,'不能发布用户业务包'):build(target,artificial_fixture=fixture)
        self.assertFalse(target.exists())

    def test_release_fixture_is_pinned_to_the_target_release(self):
        import hashlib
        from unittest.mock import patch

        legacy = self.root/'legacy.zip'
        legacy.write_bytes(b'ID-PUBLIC-SAMPLE-27')
        digest = hashlib.sha256(legacy.read_bytes()).hexdigest()
        approved = {'v0.1':digest, 'v0.2':'0'*64}
        target = self.root/'release.zip'
        with patch('scripts.build_desktop_bundle.PUBLIC_FIXTURE_SHA256',approved):
            with self.assertRaisesRegex(ValueError,'本版本核准'):
                build(target,self.root,release_tag='v0.2',source_revision='1'*40,artificial_fixture=legacy)
        self.assertFalse(target.exists())


if __name__=='__main__':unittest.main()
