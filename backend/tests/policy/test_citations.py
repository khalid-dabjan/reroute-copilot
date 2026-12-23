"""Citation checks: the section was retrieved for this case, and the quote is in it."""

from app.policy.citations import Citation, check_citation
from app.policy.retrieve import RetrievedSection


def _section(section_id: str, text: str) -> RetrievedSection:
    doc_id, rest = section_id.split("-v")
    version, number = rest.split("#")
    return RetrievedSection(
        section_id=section_id,
        doc_id=doc_id,
        version=int(version),
        section_number=int(number),
        doc_title="Doc",
        section_title="Section",
        text=text,
    )


RETRIEVED = [
    _section(
        "UMNR-v1#4", "A child travelling alone must never stay in a hotel\nwithout supervision."
    ),
    _section("HOTEL-v2#2", "A passenger receives a meal voucher of AED 75 for each meal period."),
]


def test_accepts_exact_quote_from_retrieved_section() -> None:
    result = check_citation(
        Citation(section_id="HOTEL-v2#2", quote="a meal voucher of AED 75"), RETRIEVED
    )
    assert result.ok
    assert result.reason == "ok"


def test_whitespace_differences_are_ignored() -> None:
    quote = "must never  stay in a hotel without\tsupervision"
    result = check_citation(Citation(section_id="UMNR-v1#4", quote=f"  {quote} "), RETRIEVED)
    assert result.ok


def test_rejects_section_that_was_not_retrieved_for_this_case() -> None:
    result = check_citation(Citation(section_id="REBOOK-v3#2", quote="next available"), RETRIEVED)
    assert not result.ok
    assert result.reason == "not_retrieved"


def test_rejects_superseded_section_even_if_quote_is_real() -> None:
    # HOTEL-v1#2 says AED 60. It was filtered out by date, so it was never retrieved.
    result = check_citation(Citation(section_id="HOTEL-v1#2", quote="AED 60"), RETRIEVED)
    assert result.reason == "not_retrieved"


def test_rejects_altered_quote() -> None:
    result = check_citation(
        Citation(section_id="HOTEL-v2#2", quote="a meal voucher of AED 95"), RETRIEVED
    )
    assert not result.ok
    assert result.reason == "quote_not_found"


def test_rejects_quote_from_a_different_retrieved_section() -> None:
    result = check_citation(
        Citation(section_id="HOTEL-v2#2", quote="without supervision"), RETRIEVED
    )
    assert result.reason == "quote_not_found"


def test_quote_match_is_case_sensitive() -> None:
    result = check_citation(Citation(section_id="HOTEL-v2#2", quote="aed 75"), RETRIEVED)
    assert result.reason == "quote_not_found"


def test_rejects_empty_quote() -> None:
    result = check_citation(Citation(section_id="HOTEL-v2#2", quote=" \n "), RETRIEVED)
    assert not result.ok
    assert result.reason == "empty_quote"
