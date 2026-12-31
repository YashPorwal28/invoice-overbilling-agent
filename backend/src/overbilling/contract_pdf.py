"""Splits a contract PDF into its numbered clauses."""

import re
from collections import Counter
from datetime import date
from pathlib import Path
from typing import Any, Literal

import pdfplumber

from overbilling.models import Clause, Strict

SECTION = re.compile(r"(\d{1,3}(?:\.\d{1,3})*)\.?\s+(\S.*)")
PAGE_NUMBER = re.compile(r"\bpage\s+\d+\b|^\d+(\s*(of|/)\s*\d+)?$", re.IGNORECASE)
BULLET = re.compile(r"[-•*\u2013]\s|\([a-z0-9]{1,3}\)\s")
MARGIN = 0.08


class ContractDocument(Strict):
    id: str
    contract_id: str
    supplier_id: str
    title: str
    document_kind: Literal["base", "amendment"]
    amendment_no: int = 0
    effective_from: date
    effective_to: date | None = None
    pdf: str


def _body_lines(pdf: Path) -> list[dict[str, Any]]:
    """Text lines in reading order, without running headers and footers."""
    with pdfplumber.open(pdf) as document:
        pages = [(page.height, page.extract_text_lines()) for page in document.pages]

    def in_margin(line: dict[str, Any], height: float) -> bool:
        return bool(line["top"] < height * MARGIN or line["bottom"] > height * (1 - MARGIN))

    def shape(text: str) -> str:
        return re.sub(r"\d+", "#", text)

    repeats = Counter(
        text
        for height, lines in pages
        for text in {shape(line["text"]) for line in lines if in_margin(line, height)}
    )
    return [
        line
        for height, lines in pages
        for line in lines
        if not (
            in_margin(line, height)
            and (repeats[shape(line["text"])] > 1 or PAGE_NUMBER.search(line["text"]))
        )
    ]


def _style(line: dict[str, Any]) -> tuple[bool, float]:
    first = line["chars"][0]
    return "bold" in first["fontname"].lower(), round(first["size"], 1)


def _join(lines: list[str]) -> str:
    text = ""
    for line in lines:
        if text:
            text += "\n" if BULLET.match(line) or text.endswith(":") else " "
        text += line
    return text


def read_clauses(pdf: Path, document: ContractDocument) -> list[Clause]:
    lines = _body_lines(pdf)
    if not lines:
        return []
    sizes = Counter[float]()
    for line in lines:
        sizes[_style(line)[1]] += len(line["text"])
    body_size = sizes.most_common(1)[0][0]

    sections: list[tuple[str, list[str], list[str]]] = []  # number, heading lines, body lines
    heading_style = None
    for line in lines:
        text = line["text"].strip()
        bold, size = _style(line)
        emphasised = bold or size > body_size
        match = SECTION.fullmatch(text)
        # A document with no emphasised headings still numbers them with at least one dot.
        if match and (emphasised or ("." in match[1] and match[2][0].isupper() and len(text) < 60)):
            sections.append((match[1], [match[2]], []))
            heading_style = (bold, size) if emphasised else None
        elif sections and not sections[-1][2] and (bold, size) == heading_style:
            sections[-1][1].append(text)
        elif sections:
            sections[-1][2].append(text)

    return [
        Clause(
            id=f"{document.id}#{number}",
            document_id=document.id,
            contract_id=document.contract_id,
            supplier_id=document.supplier_id,
            document_kind=document.document_kind,
            amendment_no=document.amendment_no,
            section=number,
            heading=" ".join(heading),
            text=_join(body),
            effective_from=document.effective_from,
            effective_to=document.effective_to,
        )
        for number, heading, body in sections
        if body
    ]
