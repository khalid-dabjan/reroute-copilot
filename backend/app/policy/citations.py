"""Check a policy citation in code: retrieved for this case, and the quote is really there."""

import re
from collections.abc import Iterable
from typing import Literal

from pydantic import BaseModel

from app.policy.retrieve import RetrievedSection

_WHITESPACE = re.compile(r"\s+")

CitationReason = Literal["ok", "not_retrieved", "quote_not_found", "empty_quote"]


class Citation(BaseModel):
    section_id: str
    quote: str


class CitationCheck(BaseModel):
    ok: bool
    reason: CitationReason


def normalise_whitespace(text: str) -> str:
    return _WHITESPACE.sub(" ", text).strip()


def check_citation(citation: Citation, retrieved: Iterable[RetrievedSection]) -> CitationCheck:
    """Pass only if the section was retrieved for this case and contains the quote.

    Matching ignores whitespace differences and nothing else: case and punctuation must match.
    """
    quote = normalise_whitespace(citation.quote)
    if not quote:
        return CitationCheck(ok=False, reason="empty_quote")
    section = next((s for s in retrieved if s.section_id == citation.section_id), None)
    if section is None:
        return CitationCheck(ok=False, reason="not_retrieved")
    if quote not in normalise_whitespace(section.text):
        return CitationCheck(ok=False, reason="quote_not_found")
    return CitationCheck(ok=True, reason="ok")
