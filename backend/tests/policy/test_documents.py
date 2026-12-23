"""Parsing policy Markdown into sections. Pure: no database, no model."""

from datetime import date
from pathlib import Path

import pytest

from app.policy.documents import PolicyFormatError, load_corpus, parse_policy

DOC = """---
doc_id: HOTEL
title: Hotels and meals
version: 2
effective_from: 2027-01-01
---

# Hotels and meals

Intro text that belongs to no section.

## 1. Scope

Applies everywhere.

## 2. Meal vouchers

A voucher of AED 75
for each meal period.

## 10. Late section

Numbers can have two digits.
"""


def test_parses_front_matter() -> None:
    doc = parse_policy(DOC)
    assert doc.doc_id == "HOTEL"
    assert doc.title == "Hotels and meals"
    assert doc.version == 2
    assert doc.effective_from == date(2027, 1, 1)
    assert doc.effective_to is None


def test_splits_one_chunk_per_numbered_section() -> None:
    sections = parse_policy(DOC).sections
    assert [(s.number, s.title) for s in sections] == [
        (1, "Scope"),
        (2, "Meal vouchers"),
        (10, "Late section"),
    ]
    assert sections[1].text == "A voucher of AED 75\nfor each meal period."


def test_section_id_names_document_version_and_section() -> None:
    doc = parse_policy(DOC)
    assert [doc.section_id(s) for s in doc.sections] == ["HOTEL-v2#1", "HOTEL-v2#2", "HOTEL-v2#10"]


def test_text_before_the_first_section_is_not_a_section() -> None:
    assert all("Intro text" not in s.text for s in parse_policy(DOC).sections)


def test_reads_effective_to() -> None:
    doc = parse_policy(
        DOC.replace(
            "effective_from: 2027-01-01", "effective_from: 2026-01-01\neffective_to: 2026-12-31"
        )
    )
    assert doc.effective_to == date(2026, 12, 31)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda t: t.replace("doc_id: HOTEL\n", ""), "doc_id"),
        (lambda t: t.replace("version: 2", "version: two"), "version"),
        (lambda t: t.replace("2027-01-01", "1 Jan 2027"), "effective_from"),
        (lambda t: t.replace("---\ndoc_id", "doc_id", 1), "front matter"),
        (lambda t: t.replace("## 2. Meal vouchers", "## 1. Meal vouchers"), "twice"),
        (
            lambda t: t.replace(
                "## 2. Meal vouchers\n\nA voucher of AED 75\nfor each meal period.",
                "## 2. Meal vouchers\n",
            ),
            "empty",
        ),
        (lambda t: t.split("## 1.")[0], "no numbered sections"),
        (lambda t: t.replace("doc_id: HOTEL", "doc_id: hotel rules"), "doc_id"),
    ],
)
def test_rejects_malformed_documents(change: object, message: str) -> None:
    assert callable(change)
    with pytest.raises(PolicyFormatError, match=message):
        parse_policy(change(DOC))


def test_rejects_effective_to_before_effective_from() -> None:
    bad = DOC.replace(
        "effective_from: 2027-01-01", "effective_from: 2027-01-01\neffective_to: 2026-01-01"
    )
    with pytest.raises(PolicyFormatError, match="effective_to"):
        parse_policy(bad)


def _write(folder: Path, name: str, text: str) -> None:
    (folder / name).write_text(text, encoding="utf-8")


def test_load_corpus_rejects_overlapping_versions(tmp_path: Path) -> None:
    _write(tmp_path, "a.md", DOC.replace("version: 2", "version: 1"))
    _write(tmp_path, "b.md", DOC)
    with pytest.raises(PolicyFormatError, match="overlap"):
        load_corpus(tmp_path)


def test_load_corpus_accepts_consecutive_versions_and_skips_readme(tmp_path: Path) -> None:
    old = DOC.replace("version: 2", "version: 1").replace(
        "effective_from: 2027-01-01", "effective_from: 2026-01-01\neffective_to: 2026-12-31"
    )
    _write(tmp_path, "old.md", old)
    _write(tmp_path, "new.md", DOC)
    _write(tmp_path, "README.md", "# Not a policy\n")
    docs = load_corpus(tmp_path)
    assert sorted(d.version for d in docs) == [1, 2]


def test_real_policy_corpus_parses() -> None:
    from app.config import get_settings

    docs = load_corpus(get_settings().policies_dir)
    ids = {(d.doc_id, d.version) for d in docs}
    assert ids == {
        ("REBOOK", 3),
        ("HOTEL", 1),
        ("HOTEL", 2),
        ("ASSIST", 2),
        ("UMNR", 1),
        ("CONNECT", 2),
        ("LOYALTY", 1),
    }
