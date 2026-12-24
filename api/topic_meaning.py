"""Resolve short terms before routing; keep the visible user message intact."""
import re


SENSES = {
    "radius": {
        "Radius in geometry": r"circle|circles|circumference|diameter|sphere|geometry|geometric|semicircle",
        "Radius bone in the forearm": r"forearm|ulna|wrist|elbow|anatomy|bone|bones",
        "RADIUS network protocol": r"wi-fi|wifi|authentication|networking|network protocol|802\.1x|aaa server",
    },
}


def resolve_term(text, context=""):
    raw = text.strip().rstrip("?.!").strip()
    senses = SENSES.get(raw.casefold())
    if not senses:
        return ""
    matches = [name for name, cues in senses.items()
               if re.search(rf"\b(?:{cues})\b", context or "", re.I)]
    return matches[0] if len(matches) == 1 else ""


def view_request(payload, profile):
    """Prefer the resolved request, retaining full questions rather than just titles."""
    raw = str(payload.get("prompt") or "").strip()
    topic = str(payload.get("profile_prompt") or raw).strip()
    if isinstance(profile, list):
        profile = dict(row for row in profile if isinstance(row, (list, tuple)) and len(row) == 2)
    context = {k: v for k, v in profile.items() if isinstance(k, str) and isinstance(v, str)} if isinstance(profile, dict) else {}
    meaning = resolve_term(raw, " ".join(context.get(k, "") for k in ("Subject", "Broad field", "Entity type")))
    if meaning:
        topic = meaning
    elif len(raw.split()) > 3:
        topic = raw
    return topic, context
