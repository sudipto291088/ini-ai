import os
import re
import tempfile
import unittest
from unittest.mock import Mock, patch

from api import subject_curriculum as qc
from streamlit_app import storage_sqlite
from streamlit_app import qc_ui


class SubjectIntentTests(unittest.TestCase):
    def test_bare_subjects_and_narrow_requests_stay_in_normal_chat(self):
        for prompt in (
            "Machine learning",
            "Artificial Intelligence",
            "Quantum computing",
            "What is machine learning?",
            "I want to learn how to install Python",
            "I want to learn the basics of solar energy in one week",
            "I want to study Operating Systems in two weeks",
        ):
            with self.subTest(prompt=prompt):
                self.assertEqual(qc.learning_subject_candidate(prompt), "")

    def test_explicit_whole_subject_learning_is_a_candidate(self):
        examples = {
            "I want to learn Machine Learning.": "Machine Learning",
            "I want to study Operating Systems.": "Operating Systems",
            "Teach me Data Science.": "Data Science",
            "I want to understand Quantum Computing as a subject.": "Quantum Computing",
        }
        for prompt, subject in examples.items():
            with self.subTest(prompt=prompt):
                self.assertEqual(qc.learning_subject_candidate(prompt), subject)

    def test_new_chat_can_pass_the_chat_attachment_callback_to_qc(self):
        class Session(dict):
            def __getattr__(self, name):
                return self[name]

            def __setattr__(self, name, value):
                self[name] = value

        session = Session()
        attach_to_chat = Mock()
        with patch.object(qc_ui.st, "session_state", session), \
             patch.object(qc_ui.st, "rerun"):
            self.assertTrue(qc_ui.maybe_start_qc(
                "teach me kubernetes as a subject", "interrogate", "v",
                "http://api", attach_to_chat,
            ))
        self.assertEqual(session.qc_pending_request["candidate"], "kubernetes")

    def test_qc_clears_the_composer_when_the_request_is_queued(self):
        class Session(dict):
            def __getattr__(self, name):
                return self[name]

            def __setattr__(self, name, value):
                self[name] = value

        session = Session()
        clear_composer = Mock()
        with patch.object(qc_ui.st, "session_state", session), \
             patch.object(qc_ui.st, "rerun"):
            self.assertTrue(qc_ui.maybe_start_qc(
                "teach me biology as a subject", "interrogate", "v",
                "http://api", on_queued=clear_composer,
            ))

        clear_composer.assert_called_once_with()

    def test_narrow_topic_is_sent_back_to_normal_chat(self):
        class Session(dict):
            def __getattr__(self, name):
                return self[name]

            def __setattr__(self, name, value):
                self[name] = value

        session = Session()
        with patch.object(qc_ui.st, "session_state", session), \
             patch.object(qc_ui.st, "rerun"), \
             patch.object(qc_ui, "_post", return_value={"decision": "topic"}) as post:
            self.assertTrue(qc_ui.maybe_start_qc("I want to learn gradient descent", "interrogate", "v", "http://api"))
            post.assert_not_called()  # The landing page is exited before assessment begins.
            self.assertEqual(session.qc_pending_request["candidate"], "gradient descent")
            self.assertEqual(session.qc_pending_request["phase"], "thinking")
            self.assertTrue(session.nc_started)
            self.assertFalse(qc_ui.process_pending_qc("v", "http://api"))
            self.assertIsNone(session.qc_pending_request)
        with patch.object(qc_ui, "_post", side_effect=AssertionError("QC must not run")):
            self.assertFalse(qc_ui.maybe_start_qc("Machine learning", "interrogate", "v", "http://api"))
            self.assertFalse(qc_ui.maybe_start_qc("Teach me Data Science", "illustrate", "v", "http://api"))

    def test_subject_assessment_runs_only_after_request_is_queued(self):
        class Session(dict):
            def __getattr__(self, name):
                return self[name]

            def __setattr__(self, name, value):
                self[name] = value

        session = Session()
        with patch.object(qc_ui.st, "session_state", session), \
             patch.object(qc_ui.st, "rerun"), \
             patch.object(qc_ui, "_post", return_value={"decision": "subject", "subject": "Data Science"}) as post, \
             patch.object(qc_ui, "_begin") as begin:
            qc_ui.maybe_start_qc("Teach me Data Science", "interrogate", "v", "http://api")
            post.assert_not_called()
            self.assertTrue(qc_ui.process_pending_qc("v", "http://api"))
            post.assert_called_once_with("http://api", "/qc/assess", {"topic": "Data Science"})
            self.assertEqual(session.qc_pending_request["phase"], "building")
            begin.assert_not_called()
            self.assertTrue(qc_ui.process_pending_qc("v", "http://api"))
            begin.assert_called_once_with(
                "Data Science", "v", "http://api", None,
                request_prompt="Teach me Data Science",
            )


class GenerationTests(unittest.TestCase):
    def test_structured_curriculum_generation_retries_one_transient_failure(self):
        failed = {"answer": "", "error": "temporary", "incomplete": False}
        recovered = {"answer": '{"chapters": []}', "error": None, "incomplete": False}
        with patch.object(
            qc,
            "generate_dynamic_answer_result",
            side_effect=[failed, recovered],
        ) as generate, patch.object(qc.time, "sleep") as pause:
            result = qc._json_result("Biology", "Return JSON", "qc_outline")

        self.assertEqual(result, {"chapters": []})
        self.assertEqual(generate.call_count, 2)
        pause.assert_called_once_with(0.35)

    def test_stream_follower_only_mounts_for_new_curriculum_content(self):
        chapter = {
            "id": "chapter-1", "questions": [{"id": "chapter-1-q1"}],
            "questions_revealed": False,
        }
        state = {
            "outline": {"chapters": [chapter]}, "selected_chapter": None,
            "selected_question": None, "intro_revealed": False, "answers": {},
        }
        self.assertTrue(qc_ui._should_follow_qc_stream(state))
        state["intro_revealed"] = True
        self.assertFalse(qc_ui._should_follow_qc_stream(state))
        state["selected_chapter"] = "chapter-1"
        self.assertTrue(qc_ui._should_follow_qc_stream(state))
        chapter["questions_revealed"] = True
        self.assertFalse(qc_ui._should_follow_qc_stream(state))
        state["selected_question"] = "chapter-1-q1"
        self.assertTrue(qc_ui._should_follow_qc_stream(state))
        state["answers"]["chapter-1-q1"] = "An answer."
        self.assertFalse(qc_ui._should_follow_qc_stream(state))

    def test_chapter_navigation_respects_first_middle_and_last_chapter(self):
        chapters = [{"id": f"chapter-{index}"} for index in range(1, 4)]
        self.assertEqual(qc_ui._chapter_neighbors(chapters, 0), (None, "chapter-2"))
        self.assertEqual(qc_ui._chapter_neighbors(chapters, 1), ("chapter-1", "chapter-3"))
        self.assertEqual(qc_ui._chapter_neighbors(chapters, 2), ("chapter-2", None))
        self.assertEqual(qc_ui._chapter_neighbors(chapters[:1], 0), (None, None))

    def test_chapter_controls_show_only_reachable_directions(self):
        chapters = [
            {
                "id": f"chapter-{index}",
                "title": f"Chapter {index}",
                "questions": [{"id": f"chapter-{index}-q1", "text": "A question?"}],
                "questions_revealed": True,
            }
            for index in range(1, 4)
        ]
        expected = [
            {"Back to Subject Map", "Next chapter"},
            {"Back to Subject Map", "Previous chapter", "Next chapter"},
            {"Back to Subject Map", "Previous chapter"},
        ]
        for index, labels in enumerate(expected):
            state = {
                "subject": "Biology", "outline": {"chapters": chapters},
                "selected_chapter": chapters[index]["id"], "selected_question": None,
                "completed": [],
            }
            with self.subTest(chapter=index + 1), \
                 patch.object(qc_ui.st, "session_state", {"qc_active_id": "qc-1", "qc_state": state}), \
                 patch.object(qc_ui.st, "container") as container, \
                 patch.object(qc_ui.st, "button", return_value=False) as button, \
                 patch.object(qc_ui.st, "markdown"), \
                 patch.object(qc_ui.st, "caption"), \
                 patch.object(qc_ui.st, "subheader"), \
                 patch.object(qc_ui.st, "write"), \
                 patch.object(qc_ui, "render_stream_cards", return_value=None):
                qc_ui._render_qc_body("visitor", "http://api")
                self.assertEqual({call.args[0] for call in button.call_args_list}, labels)
                self.assertTrue(any(
                    call.kwargs.get("key") == "qc_chapter_arrows_qc-1"
                    and call.kwargs.get("width") == "content"
                    for call in container.call_args_list
                ))

    def test_subject_map_uses_the_knowledge_atlas_artwork(self):
        from urllib.parse import unquote
        from xml.etree import ElementTree

        icon_uri = qc_ui._KNOWLEDGE_ATLAS_ICON
        self.assertTrue(icon_uri.startswith("data:image/svg+xml,"))
        svg = unquote(icon_uri.split(",", 1)[1])
        ElementTree.fromstring(svg)
        self.assertIn('stroke="#e33250"', svg)

    def test_subject_icons_match_the_field_and_fall_back_gracefully(self):
        self.assertEqual(qc_ui._subject_icon("Biology"), "biotech")
        self.assertEqual(qc_ui._subject_icon("Mathematics"), "functions")
        self.assertEqual(qc_ui._subject_icon("Quantum Computing"), "hub")
        self.assertEqual(qc_ui._subject_icon("Unfamiliar field"), "menu_book")

    def test_subject_request_uses_normal_chat_bubble_with_saved_date(self):
        prompt = "Teach me Chemistry as a subject"
        session = {
            "qc_active_id": "qc-1",
            "qc_state": {"subject": "Chemistry", "request_prompt": prompt},
            "chat_query_log": [
                {"text": prompt, "action": "interrogate", "ts": "Thu, Sep 17 • 09:30 AM"},
            ],
        }
        render_user_bubble = Mock()
        with patch.object(qc_ui.st, "session_state", session), \
             patch.object(qc_ui.st, "markdown"), \
             patch.object(qc_ui.st, "container"), \
             patch.object(qc_ui, "follow_qc_stream") as follow_stream, \
             patch.object(qc_ui, "finish_qc_stream") as finish_stream, \
             patch.object(qc_ui, "_render_qc_body"):
            qc_ui.render_qc("visitor", "http://api", None, render_user_bubble)
            follow_stream.assert_called_once_with("qc-1_map_overview", selector=".st-key-qc_primary_response_qc-1_map_overview")
            finish_stream.assert_called_once_with("qc-1_map_overview", selector=".st-key-qc_primary_response_qc-1_map_overview")

        render_user_bubble.assert_called_once_with(
            prompt, "Thu, Sep 17 • 09:30 AM", query_mode="interrogate",
        )

    def test_each_timeline_curriculum_loads_its_own_state_and_keys(self):
        first = {"subject": "Biology", "intro_revealed": True}
        second = {"subject": "Machine Learning", "intro_revealed": True}
        session = {"qc_active_id": "qc-second", "qc_state": second}
        with patch.object(qc_ui.st, "session_state", session), \
             patch.object(qc_ui.st, "markdown"), \
             patch.object(qc_ui.st, "container") as container, \
             patch.object(qc_ui, "load_curriculum", side_effect=[first, second]) as load, \
             patch.object(qc_ui, "_render_qc_body") as body:
            qc_ui.render_qc("visitor", "http://api", None, Mock(),
                            include_user_bubble=False, curriculum_id="qc-first")
            self.assertIs(session["qc_state"], first)
            qc_ui.render_qc("visitor", "http://api", None, Mock(),
                            include_user_bubble=False, curriculum_id="qc-second")
            self.assertIs(session["qc_state"], second)
            self.assertEqual(body.call_count, 2)
            self.assertEqual([call.kwargs["key"] for call in container.call_args_list],
                             ["qc_primary_response_qc-first_map_overview", "qc_primary_response_qc-second_map_overview"])
            self.assertEqual(load.call_count, 2)

    def test_return_to_map_focuses_a_fresh_view_without_restreaming(self):
        state = {"subject": "Statistics", "intro_revealed": True,
                 "selected_chapter": None, "selected_question": None}
        session = {"qc_active_id": "qc-stat", "qc_state": state,
                   "qc_last_view_qc-stat": "chapter-1_overview"}
        with patch.object(qc_ui.st, "session_state", session), \
             patch.object(qc_ui.st, "markdown"), \
             patch.object(qc_ui.st, "container") as container, \
             patch.object(qc_ui, "_render_qc_body"), \
             patch.object(qc_ui, "focus_qc_view") as focus, \
             patch.object(qc_ui, "follow_qc_stream") as follow:
            qc_ui.render_qc("visitor", "http://api", None, Mock(), include_user_bubble=False)
            focus.assert_called_once_with("qc-stat_map_overview",
                                          ".st-key-qc_primary_response_qc-stat_map_overview")
            follow.assert_not_called()
            self.assertEqual(container.call_args.kwargs["key"],
                             "qc_primary_response_qc-stat_map_overview")

    def test_timeline_curriculum_does_not_duplicate_the_user_bubble(self):
        session = {
            "qc_active_id": "qc-1",
            "qc_state": {
                "subject": "Chemistry",
                "request_prompt": "Teach me Chemistry as a subject",
            },
            "chat_query_log": [],
        }
        render_user_bubble = Mock()
        with patch.object(qc_ui.st, "session_state", session), \
             patch.object(qc_ui.st, "markdown"), \
             patch.object(qc_ui.st, "container"), \
             patch.object(qc_ui, "follow_qc_stream"), \
             patch.object(qc_ui, "finish_qc_stream"), \
             patch.object(qc_ui, "_render_qc_body"):
            qc_ui.render_qc(
                "visitor",
                "http://api",
                None,
                render_user_bubble,
                include_user_bubble=False,
                curriculum_id="qc-1",
            )

        render_user_bubble.assert_not_called()

    def test_subject_stream_has_no_trailing_cursor(self):
        with patch.object(qc_ui.st, "write_stream") as write_stream, \
             patch.object(qc_ui.time, "sleep"):
            qc_ui._stream_text("Hello", max_seconds=0)
            args, kwargs = write_stream.call_args
            self.assertEqual(kwargs, {})
            self.assertEqual("".join(args[0]), "Hello")

    def test_outline_and_chapter_questions_have_stable_ids_and_no_fixed_count(self):
        outline_data = {
            "chapters": [
                {"title": "Foundations", "objectives": ["Define the field", "Understand prerequisites"]},
                {"title": "Methods", "objectives": ["Compare methods", "Evaluate predictions"]},
            ]
        }
        with patch.object(qc, "_json_result", side_effect=[outline_data, {"gaps": []}]):
            outline = qc.generate_subject_outline("Machine Learning")
        self.assertEqual([chapter["id"] for chapter in outline["chapters"]], ["chapter-1", "chapter-2"])
        self.assertIsNone(outline["chapters"][0]["questions"])
        question_data = {"questions": [f"What is concept {index}?" for index in range(17)]}
        with patch.object(qc, "_json_result", return_value=question_data):
            questions = qc.generate_chapter_questions(outline, "chapter-1")
        self.assertEqual(len(questions), 17)
        self.assertEqual(questions[-1]["id"], "chapter-1-q17")

    def test_generated_map_is_svg_with_the_chapter_structure(self):
        from xml.etree import ElementTree

        chapters = [
            {"title": "Foundations & Data"}, {"title": "Models"},
        ]
        svg = qc_ui._subject_map_svg("Machine Learning", chapters)
        ElementTree.fromstring(svg)
        self.assertIn("<svg", svg)
        self.assertIn("Foundations &amp; Data", svg)
        self.assertIn("Models", svg)
        self.assertIn('aria-label="Chapter 1: Foundations &amp; Data"', svg)
        self.assertIn('aria-label="Chapter 2: Models"', svg)
        self.assertIn('stroke="#e5e9ee"', svg)
        self.assertNotIn('stroke="#e33250"', svg)
        self.assertEqual(svg.count("<line "), 2)
        first_frame = qc_ui._subject_map_svg("Machine Learning", chapters, 1)
        self.assertIn('aria-label="Chapter 1: Foundations &amp; Data"', first_frame)
        self.assertNotIn('aria-label="Chapter 2: Models"', first_frame)
        self.assertEqual(first_frame.count("<line "), 1)

    def test_subject_map_wraps_long_root_label_inside_its_card(self):
        svg = qc_ui._subject_map_svg(
            "Natural Language Processing",
            [{"title": "Foundations"}],
        )

        self.assertIn(">Natural Language</text>", svg)
        self.assertIn(">Processing</text>", svg)
        self.assertNotIn(">Natural Language Processing</text>", svg)
        self.assertIn('aria-label="Subject: Natural Language Processing"', svg)
        self.assertIn('clip-path="url(#qc-root-label-clip)"', svg)

    def test_subject_map_contains_unbroken_root_label_of_any_length(self):
        subject = "Pneumonoultramicroscopicsilicovolcanoconiosis" * 4
        svg = qc_ui._subject_map_svg(subject, [{"title": "Foundations"}])
        subject_group = svg.split('aria-label="Subject: ', 1)[1].split("</g>", 1)[0]
        rendered_subject = "".join(re.findall(r"<text[^>]*>(.*?)</text>", subject_group))

        self.assertIn('clipPath id="qc-root-label-clip"', svg)
        self.assertIn('clip-path="url(#qc-root-label-clip)"', svg)
        self.assertIn(f'aria-label="Subject: {subject}"', svg)
        self.assertNotIn(f'>{subject}</text>', svg)
        self.assertEqual(rendered_subject, subject)
        self.assertNotIn("…", subject_group)

    def test_subject_map_grows_root_card_to_show_every_line(self):
        svg = qc_ui._subject_map_svg(
            "Environmental Science and Sustainable Development",
            [{"title": "Foundations"}],
        )

        self.assertIn('width="224" height="122"', svg)
        self.assertIn(">Environmental</text>", svg)
        self.assertIn(">Science and</text>", svg)
        self.assertIn(">Sustainable</text>", svg)
        self.assertIn(">Development</text>", svg)
        self.assertNotIn("…", svg.split('aria-label="Subject: ', 1)[1].split("</g>", 1)[0])

    def test_qc_text_streams_one_character_at_a_time(self):
        chunks = []

        def capture(stream, **_kwargs):
            chunks.extend(stream)

        with patch.object(qc_ui.st, "write_stream", side_effect=capture), patch.object(qc_ui.time, "sleep"):
            qc_ui._stream_text("Learn.")
        self.assertEqual(chunks, list("Learn."))

    def test_saved_plain_text_answer_gets_readable_sections_without_changing_content(self):
        answer = (
            "Definition\nMachine learning learns from data.\n\n"
            "Why this matters\n- It can generalize.\n- It can fail.\n\n"
            "```python\nresult = model.predict(data)\n```"
        )
        formatted = qc_ui._format_curriculum_answer(answer)
        self.assertIn("**Definition**\n\nMachine learning learns from data.", formatted)
        self.assertIn("**Why this matters**\n\n- It can generalize.", formatted)
        self.assertIn("```python\nresult = model.predict(data)\n```", formatted)

    def test_chapter_sequence_keeps_valid_questions_when_one_is_duplicate_or_malformed(self):
        outline = {
            "subject": "Machine Learning",
            "chapters": [{"id": "chapter-1", "title": "Introduction", "objectives": ["Define ML"], "questions": None}],
        }
        generated = {"questions": [
            "1. What is machine learning?",
            {"question": "What is machine learning?"},
            "How does it differ from ordinary programming.",
            "A concluding summary",
            "Why does data quality matter?",
        ]}
        with patch.object(qc, "_json_result", return_value=generated):
            questions = qc.generate_chapter_questions(outline, "chapter-1")
        self.assertEqual([item["text"] for item in questions], [
            "What is machine learning?",
            "How does it differ from ordinary programming?",
            "Why does data quality matter?",
        ])
        self.assertEqual([item["id"] for item in questions], [
            "chapter-1-q1", "chapter-1-q2", "chapter-1-q3",
        ])

    def test_chapter_sequence_still_rejects_an_entirely_invalid_result(self):
        outline = {
            "subject": "Machine Learning",
            "chapters": [{"id": "chapter-1", "title": "Introduction", "objectives": ["Define ML"], "questions": None}],
        }
        with patch.object(qc, "_json_result", return_value={"questions": ["Summary only", "No questions"]}):
            with self.assertRaisesRegex(ValueError, "No valid questions"):
                qc.generate_chapter_questions(outline, "chapter-1")

    def test_answer_rejects_missing_question_without_an_llm_call(self):
        with patch.object(qc, "generate_dynamic_answer_result", side_effect=AssertionError("No LLM call expected")):
            with self.assertRaises(ValueError):
                qc.answer_curriculum_question("Machine Learning", {"title": "Foundations"}, [], 0)

    def test_answer_reports_incomplete_and_service_failures_separately(self):
        chapter = {"title": "Foundations"}
        questions = [{"id": "chapter-1-q1", "text": "What is this subject?"}]
        with patch.object(qc, "generate_dynamic_answer_result", return_value={
            "answer": "A partial lesson.", "incomplete": True, "stop_reason": "max_output_tokens",
        }):
            with self.assertRaisesRegex(RuntimeError, "stopped before completion.*max_output_tokens"):
                qc.answer_curriculum_question("Machine Learning", chapter, questions, 0)
        with patch.object(qc, "generate_dynamic_answer_result", return_value={
            "answer": "", "error": "rate_limited", "http_status": 429,
        }):
            with self.assertRaisesRegex(RuntimeError, "HTTP 429"):
                qc.answer_curriculum_question("Machine Learning", chapter, questions, 0)


class PersistenceTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.original_db_path = storage_sqlite.DB_PATH
        storage_sqlite.DB_PATH = os.path.join(self.temp_dir.name, "qc.db")
        storage_sqlite.init_db()

    def tearDown(self):
        storage_sqlite.DB_PATH = self.original_db_path
        self.temp_dir.cleanup()

    def test_curriculum_progress_survives_and_is_visitor_scoped(self):
        state = {
            "subject": "Machine Learning",
            "outline": {"chapters": [{"id": "chapter-1", "title": "Foundations", "questions": []}]},
            "completed": ["chapter-1-q1"],
        }
        storage_sqlite.save_curriculum("visitor-A", "qc-1", state)
        self.assertEqual(storage_sqlite.load_curriculum("visitor-A", "qc-1"), state)
        self.assertEqual(storage_sqlite.list_curricula("visitor-A")[0][1], "Machine Learning")
        self.assertIsNone(storage_sqlite.load_curriculum("visitor-B", "qc-1"))
        self.assertEqual(storage_sqlite.list_curricula("visitor-B"), [])
        storage_sqlite.save_curriculum("visitor-B", "qc-1", {"subject": "Hijacked"})
        self.assertEqual(storage_sqlite.load_curriculum("visitor-A", "qc-1"), state)

    def test_curriculum_can_be_reopened_from_a_new_chat_session(self):
        state = {"subject": "Computer Networks", "selected_chapter": "chapter-2", "visited_questions": ["chapter-2-q1"]}
        storage_sqlite.save_curriculum("visitor-A", "qc-1", state)
        storage_sqlite.save_session(
            "visitor-A", "chat-1", "Computer Networks", "Sep 16.2026",
            {"topic": "Computer Networks", "qc_curricula_ids": ["qc-1"], "qc_active_id": "qc-1"},
        )
        self.assertEqual(storage_sqlite.list_sessions("visitor-A")[0][0], "chat-1")
        saved_chat = storage_sqlite.load_session("visitor-A", "chat-1")
        self.assertEqual(saved_chat["messages"]["qc_active_id"], "qc-1")
        self.assertEqual(storage_sqlite.load_curriculum("visitor-A", saved_chat["messages"]["qc_active_id"]), state)
        self.assertIsNone(storage_sqlite.load_session("visitor-B", "chat-1"))


if __name__ == "__main__":
    unittest.main()
