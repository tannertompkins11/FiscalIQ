"""Fictional enacted paragraphs, including unsafe partial monetary matches."""
from unittest import TestCase

from fiscaliq.appropriations import provisions


class AdversarialParserTests(TestCase):
    def parse(self, clause):
        raw = f"""<pre>
[118th Congress Public Law 9901]

[[Page 118 STAT. 9001]]

    Sums for the fiscal year ending September 30, 2024, namely:

                     fictional account

    For grants, {clause}.
</pre>"""
        (row,), skipped = provisions(raw, "118-9901")
        self.assertFalse(skipped)
        return row

    def test_scaled_or_malformed_amount_never_becomes_a_literal_total(self):
        for clause in ("$5 Million", "$2.5 billion", "$5 thousand", "$5M", "$1,00", "$10.123",
                       "$0", "$0 and $4", "$10000000000000000", "$ 50, including $4 for supplies", "$5 and $ 10"):
            with self.subTest(clause=clause):
                row = self.parse(clause)
                self.assertEqual((row["held"], row["amount"], row["first_year"]), ("several_amounts", None, None))

    def test_punctuation_and_exact_cents_survive(self):
        for clause in ("$1,234.50", "$1234.5, including $10 for supplies", "$1,234.50, of which $10 is for grants"):
            with self.subTest(clause=clause):
                row = self.parse(clause)
                self.assertEqual((row["held"], row["amount"]), (None, "1234.50"))

    def test_partial_or_unrecognized_availability_never_defaults_to_one_year(self):
        for clause in ("$500, available until expended", "$500, available through fiscal year 2026",
                       "$500, including $50 to remain available until expended",
                       "$500, OF WHICH $50 shall remain available until expended"):
            with self.subTest(clause=clause):
                row = self.parse(clause)
                self.assertEqual((row["held"], row["amount"], row["last_year"]), ("several_periods", None, None))
