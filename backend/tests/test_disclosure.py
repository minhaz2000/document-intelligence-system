"""AI_DISCLOSURE.md must contain the runtime extraction prompt exactly as the code sends it."""

from __future__ import annotations

import json

from app.config import REPO_ROOT
from app.extraction.prompts import RESPONSE_SCHEMA, SYSTEM_PROMPT, USER_PROMPT_TEMPLATE


def test_disclosure_contains_current_prompt_and_schema() -> None:
    disclosure = (REPO_ROOT / "AI_DISCLOSURE.md").read_text(encoding="utf-8")
    assert SYSTEM_PROMPT in disclosure
    assert USER_PROMPT_TEMPLATE in disclosure
    assert json.dumps(RESPONSE_SCHEMA, indent=2) in disclosure
