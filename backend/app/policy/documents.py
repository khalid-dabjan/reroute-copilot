"""Parse policy Markdown into one chunk per numbered section. Pure apart from load_corpus."""

import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path

_FRONT_MATTER = re.compile(r"\A---\n(?P<body>.*?)\n---\n", re.DOTALL)
_SECTION_HEADING = re.compile(r"^## (?P<number>\d+)\. (?P<title>.+?)\s*$", re.MULTILINE)
_DOC_ID = re.compile(r"^[A-Z][A-Z0-9]*$")
_REQUIRED = ("doc_id", "title", "version", "effective_from")


class PolicyFormatError(ValueError):
    pass


@dataclass(frozen=True)
class Section:
    number: int
    title: str
    text: str


@dataclass(frozen=True)
class PolicyDocument:
    doc_id: str
    title: str
    version: int
    effective_from: date
    effective_to: date | None
    sections: tuple[Section, ...]

    def section_id(self, section: Section) -> str:
        return f"{self.doc_id}-v{self.version}#{section.number}"

    def in_effect(self, on: date) -> bool:
        return self.effective_from <= on and (self.effective_to is None or on <= self.effective_to)


def _front_matter(text: str) -> tuple[dict[str, str], str]:
    match = _FRONT_MATTER.match(text)
    if match is None:
        raise PolicyFormatError("missing front matter between --- lines")
    fields: dict[str, str] = {}
    for line in match["body"].splitlines():
        key, sep, value = line.partition(":")
        if not sep:
            raise PolicyFormatError(f"front matter line is not key: value: {line!r}")
        fields[key.strip()] = value.strip()
    missing = [key for key in _REQUIRED if not fields.get(key)]
    if missing:
        raise PolicyFormatError(f"front matter is missing {', '.join(missing)}")
    return fields, text[match.end() :]


def _parse_date(fields: dict[str, str], key: str) -> date:
    try:
        return date.fromisoformat(fields[key])
    except ValueError as exc:
        raise PolicyFormatError(f"{key} is not an ISO date: {fields[key]!r}") from exc


def _sections(body: str) -> tuple[Section, ...]:
    headings = list(_SECTION_HEADING.finditer(body))
    if not headings:
        raise PolicyFormatError("document has no numbered sections (## N. Title)")
    sections: list[Section] = []
    for i, heading in enumerate(headings):
        end = headings[i + 1].start() if i + 1 < len(headings) else len(body)
        number = int(heading["number"])
        text = body[heading.end() : end].strip()
        if not text:
            raise PolicyFormatError(f"section {number} is empty")
        if any(s.number == number for s in sections):
            raise PolicyFormatError(f"section {number} appears twice")
        sections.append(Section(number=number, title=heading["title"], text=text))
    return tuple(sections)


def parse_policy(text: str) -> PolicyDocument:
    fields, body = _front_matter(text)
    if not _DOC_ID.match(fields["doc_id"]):
        raise PolicyFormatError(
            f"doc_id must be upper-case letters and digits: {fields['doc_id']!r}"
        )
    if not fields["version"].isdigit():
        raise PolicyFormatError(f"version must be a whole number: {fields['version']!r}")
    effective_from = _parse_date(fields, "effective_from")
    effective_to = _parse_date(fields, "effective_to") if fields.get("effective_to") else None
    if effective_to is not None and effective_to < effective_from:
        raise PolicyFormatError("effective_to is before effective_from")
    return PolicyDocument(
        doc_id=fields["doc_id"],
        title=fields["title"],
        version=int(fields["version"]),
        effective_from=effective_from,
        effective_to=effective_to,
        sections=_sections(body),
    )


def _overlaps(a: PolicyDocument, b: PolicyDocument) -> bool:
    a_end = a.effective_to or date.max
    b_end = b.effective_to or date.max
    return a.effective_from <= b_end and b.effective_from <= a_end


def load_corpus(folder: Path) -> list[PolicyDocument]:
    """Every policy in the folder. README.md is documentation, not policy."""
    docs = [
        parse_policy(path.read_text(encoding="utf-8"))
        for path in sorted(folder.glob("*.md"))
        if path.name != "README.md"
    ]
    for i, a in enumerate(docs):
        for b in docs[i + 1 :]:
            if a.doc_id != b.doc_id:
                continue
            if a.version == b.version:
                raise PolicyFormatError(f"{a.doc_id} version {a.version} appears twice")
            if _overlaps(a, b):
                raise PolicyFormatError(
                    f"{a.doc_id} versions {a.version} and {b.version} overlap in effective dates"
                )
    return docs
