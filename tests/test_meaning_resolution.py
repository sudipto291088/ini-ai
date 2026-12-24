import json
from pathlib import Path
import unittest
from unittest.mock import patch

from api.meaning_resolution import alternatives, inspect_query, classify
from streamlit.testing.v1 import AppTest


def decision(term, *labels):
    return {"term": term, "decision": "ask" if len(labels) > 1 else "resolved",
            "meanings": list(labels)}


class MeaningTests(unittest.TestCase):
    def test_disciplines_and_phrases(self):
        for term, first, second in (
            ("pitch", "sound frequency", "sports pitch"),
            ("Mercury", "Mercury the planet", "Mercury the element"),
            ("normal form", "database normal form", "normal form in game theory"),
            ("जड़", "पौधे की जड़", "गणितीय मूल"),
        ):
            query = f"How does {term} work?"
            self.assertEqual([x["query"] for x in alternatives(query, decision(term, first, second))],
                             [f"How does {name} work?" for name in (first, second)])

    def test_bad_data(self):
        for item in (None, {}, decision("pear", "fruit"), decision("apple", "fruit", "Fruit"),
                     decision("apple", "<b>fruit</b>"), decision("apple", "apple"),
                     decision("app", "application")):
            self.assertEqual(alternatives("apple", item), [])

    @patch("api.meaning_resolution.requests.post")
    def test_previous_is_scoped_and_selection_preserves_task(self, post):
        post.return_value.json.return_value = decision("kernel", "operating system kernel")
        self.assertFalse(inspect_query("http://localhost", "kernel", ""))
        self.assertEqual(inspect_query("http://localhost", "Explain kernel", "Linux")[0]["query"],
                         "Explain operating system kernel")
        self.assertEqual(post.call_args.kwargs["json"]["previous"], "Linux")
        post.side_effect = __import__("requests").Timeout()
        self.assertEqual(inspect_query("http://localhost", "Explain kernel", "Linux"), [])

    @patch("api.llm_answers.OPENAI_API_KEY", "test")
    @patch("api.meaning_resolution.requests.post")
    def test_provider_format(self, post):
        result = decision("bond", "financial bond", "chemical bond")
        post.return_value.json.return_value = {"status":"completed", "output":[
            {"type":"message", "content":[{"type":"output_text", "text":json.dumps(result)}]}]}
        self.assertEqual(classify("bond", ""), result)
        self.assertFalse(post.call_args.kwargs["json"]["store"])


class MeaningUI(unittest.TestCase):
    def app(self, owner="A"):
        source = (Path(__file__).parents[1] / "streamlit_app/app.py").read_text("utf-8")
        start = source.index("    meaning_choice = st.session_state.get(")
        end = source.index("    subject_choice = st.session_state.get(", start)
        script = """
import streamlit as st
from streamlit_app.learning_trail import render_trail_rows
def _render_new_chat_bottom_uib(): pass
def _session_has_existing_timeline(): return False
def _submit_learning_query(query, action, chosen):
    st.session_state.result = (query, action, chosen)
if "ready" not in st.session_state:
    st.session_state.ready = True
    st.session_state.visitor_id = "A"
    st.session_state.chat_active_id = "one"
    st.session_state._ini_meaning_choice = dict(owner=OWNER, chat="one", prompt="Explain bass",
        action="illustrate", choices=[dict(label="Bass fish",query="Explain bass fish"),
                                     dict(label="Bass guitar",query="Explain bass guitar")])
def run():
""".replace("OWNER", repr(owner)) + source[start:end] + "\nrun()"
        return AppTest.from_string(script).run()

    def test_select(self):
        app = self.app()
        app.button[1].click().run()
        self.assertEqual(app.session_state.result, ("Explain bass guitar", "illustrate", True))

    def test_wrong_owner_and_cancel(self):
        self.assertFalse(self.app("B").button)
        app = self.app()
        app.button[-1].click().run()
        self.assertFalse(app.exception)
        self.assertNotIn("_ini_meaning_choice", app.session_state)
