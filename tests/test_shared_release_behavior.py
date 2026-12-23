import unittest
from streamlit_app.subject_choice import recognised_subject
from streamlit_app.learning_trail import trail_actions
from streamlit_app.initial_answer_format import answer_markdown


class SharedBehavior(unittest.TestCase):
    def test_fields(self):
        self.assertEqual(recognised_subject("actuarial science", self.fail), "Actuarial Science")
        for query in ("ML", "What is actuarial science?", "explain marine science"):
            self.assertFalse(recognised_subject(query, self.fail))
        assess = lambda name: {"decision": "subject", "subject": name}
        self.assertEqual(recognised_subject("marine science", assess), "Marine Science")

    def test_topic(self):
        actions = trail_actions("Why does entropy increase?", "**distributed inside** " * 10,
                                {"should_answer_direct": True, "topic_profile": {"Subject": "Entropy"}})
        self.assertIn("A worked example: Entropy", actions[0].values())

    def test_money(self):
        line = "A $4,000 claim; **expected cost** is $200 per driver. Use $x$."
        self.assertEqual(answer_markdown(line), line.replace("$4", r"\$4").replace("$2", r"\$2"))
