"""Presentation helpers for Initial Answer. Never mutate saved responses."""
import re
from textwrap import dedent


def visible_profile(rows):
    return [(label, value) for label, value in rows
            if str(value or "").strip(" .").casefold() not in {
                "", "not applicable", "n/a", "none", "not relevant", "unknown",
                "include only when applicable", "-", "—"
            } and label not in {"concept_path", "learner_steps"}]


def guided_questions(data, limit, fallback):
    """Keep a connected sequence together. Never mix partial generations."""
    raw = data.get("learner_steps") or ""
    steps = [re.sub(r"^\s*(?:Q?\d+[.):]\s*)?", "", item).strip()
             for item in str(raw).split("|") if item.strip()]
    if (len(steps) >= limit and len({q.casefold() for q in steps}) == len(steps)
            and all(q.endswith("?") and len(q.split()) >= 3 for q in steps)):
        return steps[:limit]
    return fallback


_MARKUP = re.compile(
    r"(?P<code>^ {0,3}(?P<fence>~{3,}|`{3,})[^\n]*\n.*?(?:^ {0,3}(?P=fence)[ \t]*$|\Z)|(?P<ticks>`+)[^\n]*?(?P=ticks))"
    r"|(?P<math>(?<!\\)\$\$.*?(?<!\\)\$\$|(?<!\\)\$(?![\s$])(?:\\.|[^$\n\\])+?(?<![\s\\])\$(?!\d))"
    r"|(?P<money>(?<![\\$])\$(?=\d))"
    r"|(?<!\\)\\\[(?P<display>.*?)\\\]"
    r"|(?<!\\)\\\((?P<inline>[^\n]+?)\\\)",
    re.MULTILINE | re.DOTALL,
)


def answer_markdown(text):
    """Translate model TeX delimiters before Markdown can parse equation lines."""
    def convert(match):
        if match["money"]:
            return r"\$"
        if match["code"] is not None or match["math"]:
            return match[0]
        if match["inline"] is not None:
            return "$" + match["inline"].strip() + "$"
        return "\n\n$$\n" + match["display"].strip() + "\n$$\n\n"

    return _MARKUP.sub(convert, normalize_lists(text)).strip()


def normalize_lists(text):
    """Remove accidental block indentation without flattening nested lists."""
    parts = re.split(r"(\n[ \t]*\n+)", text)
    fence = None
    for i in range(0, len(parts), 2):
        block = parts[i]
        protected = bool(fence)
        for line in block.splitlines():
            match = re.match(r"^\s*([~]{3,}|[\x60]{3,})", line)
            if match:
                protected = True
                marker = match[1]
                if not fence:
                    fence = marker
                elif marker.startswith(fence) and not line[match.end():].strip():
                    fence = None
        if protected or not re.match(r"^(?: {4,}|\t)(?:[-+*]|\d+[.)])\s+", block):
            continue
        if i and re.search(r"(?m)^ {0,3}(?:[-+*]|\d+[.)])\s+", parts[i-2]):
            continue
        parts[i] = dedent(block)
    return "".join(parts)


def lineage_preview(profile, data, answer):
    """Prefer the authored prerequisite order. Older chats have only topic maps."""
    def unique(labels):
        result = {}
        for label in labels:
            value = " ".join(str(label or "").split())
            if value and len(value) <= 100 and value.casefold() not in {
                "not applicable", "general knowledge", "n/a", "unknown"
            }:
                result.setdefault(value.casefold(), value)
        return list(result.values())

    path = unique(re.split(r"\s*(?:->|>|→)\s*", str(data.get("concept_path") or "")))
    if 4 <= len(path) <= 6:
        return path

    def first_title(category):
        categories = data.get("categories") or {}
        return next((item["map_title"] for item in categories.get(category, [])
                     if isinstance(item, dict) and item.get("map_title")), "")

    steps = [profile.get("Broad field"), profile.get("Research area"),
             first_title("Foundations"), first_title("Mechanisms")]
    subject = profile.get("Subject")
    if len(unique(steps)) < 3:
        # Use the answer's own emphasized concepts when no question map survived.
        for term in re.findall(r"\*\*([^*\n]{2,60})\*\*", answer):
            if term.casefold() not in str(subject).casefold():
                steps.append(term)
            if len(unique(steps)) >= 4:
                break
    return unique([*steps, subject])
