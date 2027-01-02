"""Adversarial recipient captures. All records come from the fictional transport."""
import json
from unittest import TestCase

from fiscaliq import recipients
from fiscaliq.transport import SourceError
from .test_recipients import LEAD, UNIT, families, profiles


class RecipientPrivacyTests(TestCase):
    def test_person_classification_overrides_corporate_form(self):
        for marker in ("individual", "Category Individuals", "Foreign Individual", "SOLE-PROPRIETORSHIP",
                       "sole_proprietor", "natural person"):
            with self.subTest(marker=marker):
                def change(url, page, body):
                    if "parents" in page:
                        page.update(name="PRIVATE", business_types=["corporate_entity_tax_exempt", marker])
                capture = profiles(change=change)
                self.assertEqual(capture["records"], [])
                self.assertEqual(capture["excluded"], {"organization_status_unresolved": 1})
                self.assertNotIn("PRIVATE", json.dumps(capture))

    def test_an_unscreened_level_cannot_supply_names(self):
        def change(url, page, body):
            if url == recipients.SEARCH:
                page["results"].append(dict(page["results"][0], recipient_level="P", id="sim-101-P"))
            elif "-C/" in url:
                page.update(name="PRIVATE", alternate_names=["PRIVATE ALIAS"], business_types=None)
        capture = profiles(change=change)
        record, = capture["records"]
        self.assertIn("-P/", capture["pages"][record["page"]]["public_url"])
        self.assertNotIn("PRIVATE", json.dumps(capture))

    def test_a_conflicting_level_vetoes_the_entire_profile(self):
        def change(url, page, body):
            if url == recipients.SEARCH:
                page["results"].append(dict(page["results"][0], recipient_level="R", id="sim-101-R"))
            elif "-R/" in url:
                page.update(business_types=["category_individual"])
        self.assertEqual(profiles(change=change)["records"], [])

    def test_invalid_search_identity_is_rejected_before_followup(self):
        for fields in (dict(recipient_level=""), dict(recipient_level="CR"), dict(id="sim-101-C?name=PRIVATE")):
            with self.subTest(fields=fields), self.assertRaises(SourceError):
                profiles(change=lambda url, page, body: page["results"][0].update(fields) if body else self.fail())

    def test_detail_must_match_search_identity(self):
        for fields in (dict(uei=LEAD), dict(recipient_level="P"), dict(alternate_names="PRIVATE"),
                       dict(business_types={"nonprofit": False})):
            with self.subTest(fields=fields), self.assertRaises(SourceError):
                profiles(change=lambda url, page, body: page.update(fields) if "parents" in page else None)

    def test_generic_business_alone_is_insufficient(self):
        def change(url, page, body):
            if "parents" in page:
                page.update(business_types=["category_business"])
        self.assertEqual(profiles(change=change)["records"], [])

    def test_incidental_names_are_discarded_but_links_and_amounts_survive(self):
        def change(url, page, body):
            if "parents" in page:
                for parent in page["parents"]:
                    parent.update(parent_name="PRIVATE PARENT")
            if url == recipients.MEMBERS:
                for member in page["results"]:
                    member.update(name="PRIVATE MEMBER")
        profile, family = profiles(change=change), families(change=change)
        self.assertNotIn("PRIVATE", json.dumps([profile, family]))
        parent, = profile["records"][0]["fields"]["parents"]
        self.assertEqual(parent, dict(parent_uei=LEAD, parent_name=LEAD))
        members = family["records"][0]["fields"]["members"]
        self.assertIn(dict(member_uei=UNIT, name=UNIT, obligation="40000000.00"), members)
