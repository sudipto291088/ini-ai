import json
import os
import unittest
from unittest.mock import patch

from api import curriculum_engine as engine
from api.subject_curriculum import generate_subject_outline


def reply(data):
    return {"http_status": 200, "status": "completed", "answer": json.dumps(data)}


@patch.dict(os.environ, INI_EXTENDED_CURRICULUM="1")
@patch.object(engine.llm_answers, "generate_dynamic_answer_result")
class EngineTests(unittest.TestCase):
    def setUp(self):
        engine._plan.cache_clear()
        engine._expand.cache_clear()
        self.plan = {"discipline": "Arts", "branches": [
            {"name": "Composition", "requires": ["Theory"], "topics": ["Counterpoint"]},
            {"name": "Theory", "topics": [f"Scale {i}" for i in range(12)]}]}
        self.first = reply({str(i): ["Identify", "Apply"] for i in range(1, 13)})

    def test_resume(self, call):
        call.side_effect = [reply(self.plan), self.first, {"http_status":429}, reply({"13": ["Write", "Analyze"]})]
        with self.assertRaisesRegex(ValueError, "quota"):
            generate_subject_outline("Music")
        chapters = generate_subject_outline("Music")["chapters"]
        self.assertEqual(len(chapters), 13)
        self.assertEqual(chapters[-1]["title"], "Counterpoint")
        self.assertEqual(call.call_count, 4)

    def test_missing(self, call):
        call.side_effect = [reply(self.plan), reply({})]
        with self.assertRaisesRegex(ValueError, "coverage"):
            generate_subject_outline("Music")

    def test_cycle(self, call):
        self.plan["branches"][1]["requires"] = ["Composition"]
        call.return_value = reply(self.plan)
        with self.assertRaises(ValueError):
            generate_subject_outline("Music")
