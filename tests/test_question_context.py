import ast
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from streamlit_app.question_context import question_context, question_context_html
from streamlit_app.topic_profile import extract_your_question


class QuestionContextTests(unittest.TestCase):
    def test_bare_topic_has_no_invented_intent(self):
        card = question_context("Quantum computing", [("Related topics", "Qubits; gates; algorithms")])
        self.assertEqual(card, {"Label": "Your topic", "Question": "Quantum computing",
                                "Coverage": "Qubits; gates; algorithms"})

    def test_specific_question_is_preserved_verbatim(self):
        query = "How does quantum computing differ from classical computing?"
        card = question_context(query, categories={"Foundations": ["a"], "Mechanisms": ["b"]})
        self.assertEqual(card["Label"], "Your question")
        self.assertEqual(card["Question"], query)
        self.assertEqual(card["Coverage"], "Foundations; Mechanisms")

    def test_legacy_inferred_intent_is_removed_not_displayed(self):
        old = '<YOUR_QUESTION>{"Question":"invented", "Intent":"You want guided study", "Learning goal":"Become a programmer"}</YOUR_QUESTION>\nIntroduction'
        _, body = extract_your_question(old)
        self.assertEqual(body, "Introduction")
        html = question_context_html("Quantum computing", [("Related topics", "Qubits; gates")])
        self.assertNotIn("guided study", html)
        self.assertNotIn("programmer", html)
        self.assertNotIn("What you are asking", html)
        self.assertNotIn("What clarity looks like", html)
        self.assertIn("What this Knowledge Structure covers", html)

    def test_html_is_escaped_and_missing_coverage_is_omitted(self):
        html = question_context_html('<script>alert("x")</script>')
        self.assertNotIn("<script>", html)
        self.assertIn("&lt;script&gt;", html)
        self.assertNotIn("What this Knowledge Structure covers", html)
        self.assertEqual(question_context_html(""), "")

    def test_new_coverage_schema_is_parsed(self):
        card, _ = extract_your_question('<YOUR_QUESTION>{"Question":"Physics", "Coverage":"Motion and energy"}</YOUR_QUESTION>')
        self.assertEqual(card["Coverage"], "Motion and energy")

    def test_actual_renderer_and_both_ks_paths_use_stored_source(self):
        source = (Path(__file__).parents[1] / "streamlit_app/app.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        renderer = next(node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name == "render_nc_your_question")
        st = SimpleNamespace(markdown=Mock())
        scope = dict(st=st, question_context_html=question_context_html)
        exec(compile(ast.Module(body=[renderer], type_ignores=[]), "actual-renderer", "exec"), scope)
        scope[renderer.name]("Quantum computing", [("Related topics", "Qubits and gates")], {})
        self.assertIn("Quantum computing", st.markdown.call_args.args[0])
        self.assertIn('data.get("source_query") or branch_map_topic', source)
        self.assertIn('data.get("source_query") or intro_topic', source)
        self.assertIn('data.setdefault("source_query", forced_ks_topic or display_topic_text)', source)


if __name__ == "__main__":
    unittest.main()
