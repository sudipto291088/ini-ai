"""Run from the developer checkout with the public checkout path as argument."""
from pathlib import Path
import sys


def sources(root):
    return {p.relative_to(root) for folder in ("api", "streamlit_app")
            for p in (root / folder).rglob("*") if p.suffix in {".py", ".css", ".js"}}


def private(path):
    return path.name.startswith(("owner_", "companion_", "codex_bridge", "repair_intent",
                                 "gemini_trial", "document_learning", "structured_response"))


if __name__ == "__main__":
    local = Path(__file__).resolve().parents[1]
    release = Path(sys.argv[1]).resolve(strict=True)
    expected = {p for p in sources(local) if not private(p)}
    actual = sources(release)
    errors = expected ^ actual
    for p in expected & actual:
        if (local / p).read_text("utf-8-sig") != (release / p).read_text("utf-8-sig"):
            errors.add(p)
    if errors or not expected:
        sys.exit("Release mismatch: " + ", ".join(map(str, sorted(errors))))
    print(len(expected), "shared files match; no private modules")
