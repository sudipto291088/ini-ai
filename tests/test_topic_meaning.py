import unittest
from api.topic_meaning import resolve_term, view_request
from api.abbreviation_clarification import clarification_choices
from api.intent_layer import detect_intent


class MeaningTests(unittest.TestCase):
    def test_circle(self):
        topic = resolve_term("radius", "Why does doubling a circle’s radius quadruple its area?")
        self.assertEqual(topic, "Radius in geometry")
        self.assertNotEqual(detect_intent(topic)["intent"], "abbreviation_clarification")

    def test_uncertain(self):
        for context in ("", "Python", "compare geometry and anatomy"):
            self.assertFalse(resolve_term("radius?", context))
        self.assertEqual(detect_intent("radius")["intent"], "abbreviation_clarification")
        self.assertEqual(len(clarification_choices("radius")), 3)
        for choice in clarification_choices("radius"):
            self.assertFalse(clarification_choices(choice))

    def test_other_domains(self):
        self.assertIn("bone", resolve_term("radius", "How does the wrist connect to the ulna?"))
        self.assertIn("protocol", resolve_term("RADIUS", "Wi-Fi authentication"))
        self.assertFalse(resolve_term("radius of a sphere", "networking"))

    def test_saved_geometry(self):
        topic, profile = view_request({"prompt": "radius"}, [("Subject", "Radius in geometry")])
        self.assertEqual(topic, "Radius in geometry")
        self.assertEqual(profile["Subject"], topic)

    def test_full_question(self):
        question = "Why does doubling the radius quadruple the area?"
        self.assertEqual(view_request({"prompt": question, "profile_prompt": "Geometry"}, {})[0], question)
