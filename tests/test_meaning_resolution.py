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
    def test_skipped_choices_are_independent_turns(self):
        source = (Path(__file__).parents[1] / "streamlit_app/app.py").read_text("utf-8")
        start = source.index('    submitted_text = ""\n\n    def _submitted_text')
        end = source.index("    def _render_new_chat_bottom_uib", start)
        script = """
import streamlit as st
from types import SimpleNamespace
from streamlit_app.learning_trail import render_trail_rows
s = st.session_state
s.setdefault("chat", {})
s.setdefault("chat_root_direct_answer", None)
s.setdefault("chat_branch_answers", [])
s.setdefault("log", [])
s.api_base = s.visitor_id = "test"
qc_ui = SimpleNamespace(learning_subject_candidate=lambda x: "", maybe_start_qc=lambda *a: False)
def now_label(): return "now"
def _render_nc_user_bubble(prompt, *args, **kwargs): s.visible = prompt
def _record_chat_query(prompt, action): s.log.append(prompt)
def _persist_new_chat_session(): s.saved = list(s.log)
def _session_has_existing_timeline(): return bool(s.chat_root_direct_answer)
def _append_nc_message(prompt, turn): s.chat_branch_answers.append(dict(direct_answer=turn))
def _advance_new_chat_composer(): pass
def _local_conversation_answer(*args): return None
def _latest_meaningful_chat_topic(): return "last"
def _attach_curriculum_to_new_chat(): pass
def _queue_new_chat_request(prompt, action): s.result = (prompt, action)
def inspect_query(base, prompt, previous):
    assert s.visible == s.saved[-1] == prompt
    return [dict(label=i, query=prompt + i) for i in (" A", " B")]
def run():
""" + source[start:end] + """
    for name in ("bass", "bond"):
        if st.button(name): _submit_learning_query(name, "illustrate")
    turns = [s.chat_root_direct_answer] + [b["direct_answer"] for b in s.chat_branch_answers]
    for i, turn in enumerate(turns):
        if turn: _render_saved_choices(turn, str(i))
run()
"""
        app = AppTest.from_string(script).run()
        app.button[0].click().run()
        app.button[1].click().run()
        self.assertFalse(app.exception)
        self.assertEqual(app.session_state.saved, ["bass", "bond"])
        self.assertEqual(app.session_state.chat_root_direct_answer["prompt"], "bass")
        self.assertEqual(app.session_state.chat_branch_answers[0]["direct_answer"]["prompt"], "bond")
        app.button[3].click().run()
        self.assertEqual(app.session_state.result, ("bass B", "illustrate"))
