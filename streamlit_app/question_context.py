"""Ground the question card in stored user text and the displayed structure."""
from html import escape
import re
from collections.abc import Mapping


def question_context(query: str, profile_rows=(), categories=None) -> dict[str, str]:
    query = str(query or "").strip()
    if not query:
        return {}
    is_question = query.endswith("?") or bool(re.match(
        r"^(?:what|why|how|when|where|which|who|can|could|does|do|is|are|"
        r"explain|compare|describe|define|show|tell)\b", query, re.I))
    rows = profile_rows.items() if isinstance(profile_rows, Mapping) else profile_rows
    coverage = next((str(value).strip() for label, value in rows
                     if str(label).casefold() == "related topics" and str(value).strip()), "")
    if not coverage and isinstance(categories, Mapping):
        coverage = "; ".join(str(label) for label, questions in categories.items() if questions)
    return {"Label": "Your question" if is_question else "Your topic", "Question": query,
            "Coverage": coverage}


def question_context_html(query: str, profile_rows=(), categories=None) -> str:
    context = question_context(query, profile_rows, categories)
    if not context:
        return ""
    rows = [(context["Label"], context["Question"])]
    if context["Coverage"]:
        rows.append(("What this Knowledge Structure covers", context["Coverage"]))
    content = "".join(
        '<div><div class="ini-nc-your-question__label">' + escape(label) + '</div>'
        '<div class="ini-nc-your-question__value">' + escape(value) + '</div></div>'
        for label, value in rows)
    return ('<div class="ini-topic-profile ini-nc-your-question">'
            '<div class="ini-topic-profile__title"><span>Your Question</span></div>'
            '<div class="ini-nc-your-question__insight">' + content + '</div></div>')
