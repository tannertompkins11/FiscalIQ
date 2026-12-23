import unittest
from pathlib import Path
import json
from connectors import Source, collect
from pipeline import generate, validate


class Fake:
    def __init__(self, *items):
        self.items = items

    def rows(self, source, year):
        return self.items


base = dict(source_id="SIM-01", date="2024-12-31")
pac = dict(base, pac_id="SIM-A", recipient_committee_id="SIM-B", contribution="100.00")
contract = dict(base, award_id="SIM-C", recipient_uei="SIM-D", obligation="-25.01")


class Tests(unittest.TestCase):
    def test_static_snapshot(self):
        rows = validate(list(generate()))
        self.assertEqual(rows, json.loads(Path(__file__).with_name("demo.json").read_text()))
        self.assertEqual(len(rows), 24)
        self.assertEqual(sum(r["obligations"] for r in rows if r["year"] == 2025), 2023000000)

    def test_duplicate_demo(self):
        rows = list(generate())
        with self.assertRaises(ValueError):
            validate(rows + rows[:1])

    def test_contract_deobligation(self):
        row, = collect(Fake(contract), Source.SPENDING, 2024)
        self.assertEqual(dict(row.fields)["obligation"], "-25.01")

    def test_pac_duplicate(self):
        self.assertEqual(len(collect(Fake(pac, pac), Source.FEC, 2024)), 1)

    def test_legislation(self):
        bill = dict(base, bill_id="DEMO", title="Synthetic Bill")
        self.assertEqual(collect(Fake(bill), Source.CONGRESS, 2024)[0].source_id, "SIM-01")

    def test_lobbying(self):
        item = dict(base, client_id="SIM", topic="Grid", expenses="10")
        self.assertEqual(len(collect(Fake(item), Source.LDA, 2024)), 1)

    def test_reject_unknown_fields(self):
        with self.assertRaises(ValueError):
            collect(Fake(dict(pac, donor_name="forbidden")), Source.FEC, 2024)

    def test_conflicting_revisions(self):
        with self.assertRaises(ValueError):
            collect(Fake(pac,dict(pac, contribution="5")), Source.FEC, 2024)

    def test_invalid_amounts(self):
        for value in ("NaN","1.001","Infinity","oops"):
            with self.assertRaises(ValueError):
                collect(Fake(dict(pac, contribution=value)), Source.FEC, 2024)

    def test_year_bounds(self):
        for year in (2023, 2026):
            with self.assertRaises(ValueError):
                collect(Fake(pac), Source.FEC, year)
