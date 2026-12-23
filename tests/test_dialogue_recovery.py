import unittest
from unittest.mock import patch

from api.conversation_engine import conversational_followup
from api.intent_layer import detect_intent
from api.study_ai import study_ai
from streamlit_app.learning_trail import trail_actions


class DialogueRecoveryTests(unittest.TestCase):
    def route(self, message, branches=()):
        root = {"prompt": "whats going on", "text": "I'm here with you. What's going on?"}
        return conversational_followup(message, root, branches, detect_intent(message)["intent"])

    def test_replay(self):
        branches = []
        for message, answer in [
            ("nothing just chilling", "Nice, just taking it easy."),
            ("what else is going on these days", "I don't have a live news feed today."),
            ("not the response i was looking for", "I took that too literally."),
        ]:
            data = self.route(message, branches)
            self.assertEqual(data["response_mode"], "conversation")
            self.assertFalse(data.get("suppress_profile"))
            self.assertEqual(trail_actions(message, answer * 20, data), [])
            branches.append({"direct_answer": {"prompt": message, "text": answer}})
        self.assertEqual(data["context_intent"], "repair")
        prompt = data["direct_answer_prompt"]
        for entry in branches[:-1]:
            for value in entry["direct_answer"].values():
                self.assertIn(value, prompt)
        with patch("api.study_ai.llm_enabled", return_value=True), patch(
            "api.study_ai.generate_dynamic_answer_result", return_value={"answer": answer}
        ) as model, patch("api.study_ai.detect_intent", side_effect=AssertionError):
            study_ai({"mode": "conversation", "topic": prompt})
            self.assertIn(prompt, model.call_args.kwargs["question"])
            self.assertNotEqual(model.call_args.kwargs["archetype"], "CURRENT")

    def test_boundaries(self):
        for text in ("Why is the sky blue?", "Statistics", "What's new in physics?",
                     "What else is going on in the news?", "Explain sample variance"):
            self.assertIsNone(self.route(text), text)
        for text in ("That's not what I meant", "You missed my point", "What's new with you?"):
            self.assertIsNotNone(self.route(text), text)
        self.assertIsNone(conversational_followup("try again", None, [], "topic_explore"))
        self.assertNotIn("here with you", self.route("What's up?", [{"kind": "other"}])["direct_answer_prompt"])
