import os
import unittest
from unittest.mock import patch

from api.openstax_knowledge import retrieve_openstax_context, format_openstax_prompt_context


class OpenStaxTests(unittest.TestCase):
    def test_biology_pointer_is_bounded_and_explicit(self):
        context = retrieve_openstax_context("Teach me biology as a subject")
        self.assertEqual(context["source"], "OpenStax")
        self.assertEqual(len(context["works"]), 1)
        self.assertIn("CC BY-NC-SA", context["license"])
        self.assertIn("not retrieved", context["content_scope"])
        self.assertEqual(set(context["works"][0]), {"title", "source_url", "license_url"})

    def test_no_unrelated_subject_matching(self):
        self.assertEqual(retrieve_openstax_context("quantum computing"), {})
        self.assertEqual(retrieve_openstax_context("biological-looking design"), {})

    def test_disabled_source(self):
        with patch.dict(os.environ, {"INI_OPENSTAX_ENABLED": "0"}):
            self.assertEqual(retrieve_openstax_context("biology"), {})

    def test_prompt_does_not_claim_grounding(self):
        text = format_openstax_prompt_context(retrieve_openstax_context("genetics"))
        self.assertIn("No textbook content was retrieved", text)
        self.assertIn("Do not cite this pointer as evidence", text)
        self.assertIn("never add extra fields", text)
        self.assertEqual(format_openstax_prompt_context({}), "")
