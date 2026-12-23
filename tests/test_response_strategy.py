import unittest
import importlib
from pathlib import Path
import re

import api.response_strategy as response_strategy

from api.response_strategy import (
    CONDITIONAL_KS,
    KS_EXPLICIT,
    KS_RECOMMENDED,
    NO_KS,
    assess_ks_suitability,
    extract_knowledge_structure_topic,
    fallback_learning_questions,
    contextualize_learning_question,
    learning_question_label,
    initial_answer_opening,
    knowledge_structure_bridge,
    knowledge_structure_action,
    knowledge_structure_map_for_action,
    no_knowledge_structure_notice,
    question_intelligence_limit,
    related_questions_bridge,
    select_lightweight_questions,
)


class ResponseStrategyTests(unittest.TestCase):
    def test_question_card_text_wraps_at_every_screen_size(self):
        source = (Path(__file__).parents[1] / "streamlit_app" / "app.py").read_text(encoding="utf-8")
        selector = 'div[class*="st-key-ini_qi_card_"] div[data-testid="stButton"] > button p'
        rules = re.findall(re.escape(selector) + r"\s*\{([^}]+)\}", source)
        self.assertTrue(rules)
        for rule in rules:
            self.assertNotIn("white-space: nowrap", rule)
            self.assertIn("white-space: normal", rule)
        self.assertIn("overflow-wrap: anywhere", rules[0])
        self.assertIn("response_strategy.learning_question_label(question, profile_source)", source)
        self.assertIn("contextualize_learning_question(question, profile_source)", source)

    def test_card_labels_hide_context_without_removing_request_context(self):
        topic = "What has to stay fixed for a model to count as the same system after fine-tuning?"
        question = "What metrics distinguish harmless adaptation from a material behavior change?"
        for parent in (topic, topic.rstrip("?"), "Biology", "Model identity: criteria and evidence"):
            contextual = contextualize_learning_question(question, parent)
            self.assertEqual(learning_question_label(contextual, parent), question)
            self.assertEqual(learning_question_label(contextual, parent + "?"), question)
            self.assertIn(parent, contextual)
        self.assertEqual(learning_question_label("How does Biology explain inheritance?", "Biology"),
                         "How does Biology explain inheritance?")
        self.assertEqual(learning_question_label("About another subject: why?", "Biology"),
                         "About another subject: why?")

    def test_generic_followups_are_bound_to_the_parent_subject(self):
        question = "What are the foundational ideas needed to understand this clearly?"
        git = contextualize_learning_question(question, "Git")
        biology = contextualize_learning_question(question, "Biology")
        self.assertEqual(git, f"About Git: {question}")
        self.assertNotEqual(git, biology)
        self.assertEqual(contextualize_learning_question(git, "Git"), git)
        self.assertEqual(contextualize_learning_question("How does Git work?", "Git"),
                         "How does Git work?")
        self.assertTrue(all("Git" in item for item in fallback_learning_questions("Git")))

    def test_streamlit_import_contract_survives_cached_old_module(self):
        # Streamlit keeps imports alive across hot reloads. The app must
        # recognize and refresh the previous strategy contract.
        self.assertGreaterEqual(response_strategy.RESPONSE_STRATEGY_VERSION, 8)
        old_helper = response_strategy.knowledge_structure_map_for_action
        try:
            del response_strategy.knowledge_structure_map_for_action
            if (
                getattr(response_strategy, "RESPONSE_STRATEGY_VERSION", 0) < 8
                or not hasattr(response_strategy, "knowledge_structure_map_for_action")
            ):
                importlib.reload(response_strategy)
            self.assertTrue(hasattr(response_strategy, "knowledge_structure_map_for_action"))
        finally:
            response_strategy.knowledge_structure_map_for_action = old_helper

    def test_human_guidance_copy_is_stable_and_contextual(self):
        query = "What is data science?"
        self.assertEqual(initial_answer_opening(query), initial_answer_opening(query))
        self.assertTrue(initial_answer_opening(query).strip())
        self.assertIn("questions", related_questions_bridge(query, 6).casefold())
        self.assertIn(
            "knowledge structure",
            knowledge_structure_bridge(query, CONDITIONAL_KS).casefold(),
        )

    def test_question_bridge_uses_the_real_available_count(self):
        seed_with_counted_variant = next(
            seed
            for seed in (f"topic-{index}" for index in range(100))
            if "six" in related_questions_bridge(seed, 6).casefold()
        )
        bridge = related_questions_bridge(seed_with_counted_variant, 6)
        self.assertIn("six", bridge.casefold())
        self.assertNotIn("three", bridge.casefold())

    def test_direct_current_query_explains_why_no_ks_was_created(self):
        notice = no_knowledge_structure_notice("What is today's gas price?")
        self.assertIn("knowledge structure", notice.casefold())
        self.assertTrue(
            any(term in notice.casefold() for term in ("direct", "current", "factual"))
        )

    def test_explicit_knowledge_structure_request(self):
        query = "Show me the complete Knowledge Structure for linear regression."
        self.assertEqual(assess_ks_suitability(query, {}), KS_EXPLICIT)
        self.assertEqual(extract_knowledge_structure_topic(query), "linear regression")

    def test_knowledge_structure_button_builds_typed_action(self):
        action = knowledge_structure_action("  Inflation: causes and effects  ")
        self.assertEqual(action["request_kind"], "knowledge_structure")
        self.assertEqual(action["semantic_topic"], "Inflation: causes and effects")
        self.assertIn("Knowledge Structure", action["prompt"])

    def test_knowledge_structure_button_does_not_nest_old_button_prompts(self):
        action = knowledge_structure_action(
            "Open the complete Knowledge Structure for "
            "Open the complete Knowledge Structure for artificial intelligence"
        )
        self.assertEqual(action["semantic_topic"], "artificial intelligence")
        self.assertEqual(
            action["prompt"],
            "Open the complete Knowledge Structure for artificial intelligence",
        )

    def test_knowledge_structure_button_reuses_original_map(self):
        saved = {
            "topic": "Artificial intelligence",
            "categories": {"Foundations": [{"question": "What is AI?"}]},
        }

        def should_not_generate(_topic):
            self.fail("A saved map should avoid another generation")

        self.assertEqual(
            knowledge_structure_map_for_action(
                "Artificial intelligence", saved, should_not_generate
            ),
            saved,
        )

    def test_knowledge_structure_button_regenerates_missing_or_wrong_map(self):
        generated = {"topic": "Biology", "categories": {"Foundations": ["Q"]}}
        calls = []

        def generate(topic):
            calls.append(topic)
            return generated

        self.assertEqual(
            knowledge_structure_map_for_action(
                "Biology", {"topic": "AI", "categories": {"Foundations": ["Q"]}}, generate
            ),
            generated,
        )
        self.assertEqual(calls, ["Biology"])

    def test_conversation_never_surfaces_knowledge_structure(self):
        self.assertEqual(
            assess_ks_suitability(
                "Thanks InI.",
                {"response_mode": "conversation", "intent": "thanks"},
            ),
            NO_KS,
        )

    def test_negated_knowledge_structure_request_is_not_explicit(self):
        self.assertEqual(
            assess_ks_suitability(
                "Don't open the Knowledge Structure; just answer me.",
                {"response_mode": "conversation", "intent": "smalltalk"},
            ),
            NO_KS,
        )

    def test_normal_learning_query_is_conditional(self):
        self.assertEqual(
            assess_ks_suitability(
                "What is Docker?",
                {"intent": "topic_explore", "categories": {"Foundations": ["Q"]}},
            ),
            CONDITIONAL_KS,
        )

    def test_broad_learning_query_recommends_knowledge_structure(self):
        self.assertEqual(
            assess_ks_suitability(
                "Teach me linear regression from scratch.",
                {"intent": "topic_explore", "categories": {"Foundations": ["Q"]}},
            ),
            KS_RECOMMENDED,
        )

    def test_lightweight_questions_are_intellectually_diverse(self):
        for query in ("Why does ice float?", "How does ice float?", "Compare ice and water"):
            categories = {c: [c + "?"] for c in ("Pitfalls", "Applications", "Mechanisms", "Foundations")}
            self.assertEqual(select_lightweight_questions(query, categories),
                             ["Foundations?", "Mechanisms?", "Applications?"])
        categories = {
            "Foundations": [{"question": "What problem does Docker solve?"}],
            "Mechanisms": [{"question": "What happens when a container starts?"}],
            "Applications": [{"question": "Where does Kubernetes enter the picture?"}],
            "Pitfalls": [{"question": "Where can containers fail operationally?"}],
        }
        self.assertEqual(
            select_lightweight_questions("What is Docker?", categories),
            [
                "What problem does Docker solve?",
                "What happens when a container starts?",
                "Where does Kubernetes enter the picture?",
            ],
        )

    def test_compound_ethics_query_preserves_named_dimensions(self):
        categories = {
            "Mechanisms": [{"question": "How does Cas9 cut a DNA target?"}],
            "Methods & Tools": [{"question": "How are guide RNAs designed?"}],
            "Pitfalls": [
                {"question": "Which off-target and delivery risks limit CRISPR?"},
                {"question": "What ethical and consent concerns affect germline editing?"},
            ],
            "Applications": [{"question": "Which diseases could CRISPR treat?"}],
        }
        selected = select_lightweight_questions(
            "How does CRISPR edit DNA, and what scientific and ethical limitations affect its use?",
            categories,
        )
        joined = " ".join(selected).lower()
        self.assertEqual(len(selected), 3)
        self.assertIn("ethical", joined)
        self.assertTrue("risk" in joined or "off-target" in joined)
        self.assertTrue("cas9" in joined or "mechanism" in joined)

    def test_learning_fallback_still_supplies_three_directions(self):
        questions = fallback_learning_questions(
            "Why does inflation occur, and how do interest-rate increases attempt to control it?",
            limit=6,
        )
        self.assertEqual(len(questions), 6)
        self.assertIn("foundational", questions[0])
        self.assertIn("mechanisms", questions[1])
        self.assertIn("apply", questions[2])

    def test_question_intelligence_uses_three_six_nine_model(self):
        self.assertEqual(question_intelligence_limit("What is Docker?"), 3)
        self.assertEqual(
            question_intelligence_limit(
                "Why does inflation occur, and how do interest rates control it?"
            ),
            6,
        )
        self.assertEqual(
            question_intelligence_limit(
                "How does CRISPR edit DNA, and what scientific and ethical limitations affect its use?"
            ),
            9,
        )

    def test_deep_map_can_supply_nine_diverse_questions(self):
        categories = {
            category: [
                {"question": f"{category} question {index}?"}
                for index in range(1, 4)
            ]
            for category in (
                "Orientation", "Foundations", "Mechanisms", "Methods & Tools",
                "Applications", "Pitfalls", "Advanced / Future",
            )
        }
        selected = select_lightweight_questions(
            "Teach me this topic in depth, step by step.", categories, limit=9
        )
        self.assertEqual(len(selected), 9)
        self.assertEqual(len(set(selected)), 9)


if __name__ == "__main__":
    unittest.main()
