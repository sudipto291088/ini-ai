"""Curated OpenStax resource discovery, not textbook-content grounding.

No requests, textbook text, exercises, images, or private instructor material.
The pilot covers Biology 2e only. Its NC-SA licence is not permission to ingest
the textbook into a potentially commercial product.
"""

import os
import re


SOURCE_URL = "https://openstax.org/books/biology-2e/pages/preface"
LICENSE_URL = "https://creativecommons.org/licenses/by-nc-sa/4.0/"


def retrieve_openstax_context(topic: str) -> dict:
    if os.getenv("INI_OPENSTAX_ENABLED", "1").lower().strip() in {"0", "false", "no", "off"}:
        return {}
    if not re.search(r"\b(?:biology|genetics|ecology|cell biology|molecular biology)\b", str(topic), re.I):
        return {}
    return {
        "source": "OpenStax",
        "content_scope": "Curated resource link only; textbook content not retrieved",
        "license": "CC BY-NC-SA 4.0 (linked textbook, not InI-generated answers)",
        "terms_url": SOURCE_URL,
        "attribution": "OpenStax, Rice University; Biology 2e",
        "works": [{
            "title": "Biology 2e",
            "source_url": SOURCE_URL,
            "license_url": LICENSE_URL,
        }],
    }


def format_openstax_prompt_context(context: dict) -> str:
    if not context:
        return ""
    return (
        "BEGIN OPENSTAX RESOURCE POINTER\n"
        "An optional further-reading resource is OpenStax Biology 2e (Rice University): "
        + SOURCE_URL + "\n"
        "Scope: link discovery only. No textbook content was retrieved. "
        "Do not cite this pointer as evidence for factual claims, imply you read the book, "
        "copy its material, or claim that this answer/curriculum follows its chapters. "
        "If relevant, offer the official link as optional further reading in prose answers; "
        "never add extra fields or text to a requested structured output. "
        "The textbook states CC BY-NC-SA 4.0; reuse needs licence review.\n"
        "END OPENSTAX RESOURCE POINTER"
    )
