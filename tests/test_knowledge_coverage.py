"""The retired coverage classifier cannot be imported by a 0.6 runtime."""
from importlib.util import find_spec
import unittest


class CoverageRetirement(unittest.TestCase):
    def test_old_classifiers_are_absent(self):
        for module in ('knowledge_coverage','public_lookup_study'):
            with self.subTest(module=module):
                self.assertIsNone(find_spec('persona_runtime.'+module))
