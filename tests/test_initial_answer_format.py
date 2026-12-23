from streamlit_app.initial_answer_format import answer_markdown


def test_answer_math():
    formula = "a\n=\nb"
    assert answer_markdown("\\[" + formula + "\\]") == "$$\n" + formula + "\n$$"
    assert answer_markdown(r"Use \(\bar X\) here.") == r"Use $\bar X$ here."
    code = "```python\nprint(r'\\(x\\)')\n```\n\n`\\[a\\]` and $2 or $3"
    assert answer_markdown(code) == code.replace("$", r"\$")
    assert answer_markdown("**Result**\n\n$$\nx=y\n$$") == "**Result**\n\n$$\nx=y\n$$"


from streamlit_app.initial_answer_format import guided_questions, lineage_preview, normalize_lists, visible_profile


def test_sequence_and_profile():
    for size in (3, 6, 9):
        questions = [f"What happens in step {i}?" for i in range(size)]
        assert guided_questions({"learner_steps": " | ".join(questions)}, size, []) == questions
        assert guided_questions({"learner_steps": "What is this?"}, size, questions) == questions
    assert visible_profile([("Full form", "Not applicable."), ("Subject", "History")]) == [("Subject", "History")]
    assert visible_profile([("Full form", "Central processing unit")]) == [("Full form", "Central processing unit")]


def test_different_subjects():
    for path in (
        "Biology > Cell biology > Membranes > Osmosis",
        "Economics > Monetary policy > Interest rates > Cost of borrowing",
        "Literature > Narrative technique > Point of view > Unreliable narrator",
    ):
        assert lineage_preview({}, {"concept_path": path}, "") == path.split(" > ")


def test_saved_question():
    profile = {"Broad field": "Statistics", "Subject": "Standard error"}
    data = {"categories": {"Foundations": [{"map_title": "Random sampling"}],
                           "Mechanisms": [{"map_title": "Sampling distribution"}]}}
    assert lineage_preview(profile, data, "") == [
        "Statistics", "Random sampling", "Sampling distribution", "Standard error"]


def test_bullets_and_code():
    text = "Examples:\n\n    - **One**\n        - Nested\n    - Two"
    assert normalize_lists(text) == "Examples:\n\n- **One**\n    - Nested\n- Two"
    code = "~~~python\n\n    - x\n    - y\n~~~"
    assert normalize_lists(code) == code
