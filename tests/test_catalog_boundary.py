"""Exercise catalog ordering and literal parsing without the retired search service."""

import unittest

from persona_runtime.retrieval.catalog import catalog_order, outline_groups
from persona_runtime.retrieval.research_contract import _clock_literal


def facts():
    entries = ["第1章 801", "第2章 802", "第3章 803"]
    return [
        {
            "id": i,
            "subject": "甲",
            "qualifications": [],
            "kind": "fact",
            "predicate": "目录",
            "value": value,
            "revision_id": i,
            "evidence": [{"document_id": 1}] + ([{"document_id": 2}] if i == 2 else []),
        }
        for i, value in enumerate(entries, start=1)
    ]


class CatalogBoundary(unittest.TestCase):
    def test_corroborating_source_does_not_split_the_outline(self):
        a, b, c = facts()
        groups = outline_groups([c, b, a, dict(b, id=4)])
        self.assertEqual(
            [[f["id"] for f in group] for group in groups.values()], [[1, 2, 3]]
        )
        self.assertEqual(b["evidence"], [{"document_id": 1}, {"document_id": 2}])

    def test_conflict_and_mixed_subjects_do_not_silently_merge(self):
        a, b, c = facts()
        self.assertIsNone(catalog_order([a, dict(a, id=4, value=a["value"] + "0")]))
        self.assertIsNone(catalog_order([a, dict(b, subject="乙"), c]))

    def test_lazy_number_parser_in_clock_literals(self):
        for value in (
            "00:00",
            "23:59:59",
            "１２：３０",
            "二十三点五十九分",
            "十一点半",
        ):
            self.assertTrue(_clock_literal(value), value)
        for value in ("24:00", "12:60", "23:59:60", "二十四点", "十一点六十分"):
            self.assertFalse(_clock_literal(value), value)
