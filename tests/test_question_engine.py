import os
import unittest
from unittest.mock import patch

from api import question_engine as engine
from api.subject_curriculum import generate_chapter_questions


@patch.dict(os.environ, INI_EXTENDED_CURRICULUM="1")
@patch.object(engine, "_ask")
class Questions(unittest.TestCase):
    def setUp(self):
        engine._steps.cache_clear()
        engine._write.cache_clear()
        self.course = {"subject": "History", "chapters": [
            {"id": "c", "title": "Evidence", "objectives": ["Interpret", "Compare"]}]}

    def test_long(self, ask):
        def respond(prompt, data):
            if prompt == engine.PLAN:
                return {"1": [str(i) for i in range(30)], "2": ["Compare sources"]}
            return {k: [f"Why {k}-{i}?" for i in range(5)] + ["Why 1-0?"]
                    for k in data["requested"]}
        ask.side_effect = respond
        questions = generate_chapter_questions(self.course, "c")
        self.assertEqual(questions[-1], {"id": "c-q155", "text": "Why 31-4?"})

    def test_resume(self, ask):
        ask.side_effect = [{"1": ["Read"], "2": ["Compare"]}, {},
                           {"1": ["What is evidence?"], "2": ["Compare the accounts."]}]
        with self.assertRaises(ValueError):
            generate_chapter_questions(self.course, "c")
        result = generate_chapter_questions(self.course, "c")
        self.assertEqual(result[-1]["text"], "How would you compare the accounts?")

    def test_split(self, ask):
        ask.side_effect = [{"1": ["Read"], "2": ["Compare"]}, engine.TruncatedResponse(),
                           {"1": ["Who wrote it?"]}, {"2": ["Why do accounts differ?"]}]
        self.assertEqual(len(generate_chapter_questions(self.course, "c")), 2)
