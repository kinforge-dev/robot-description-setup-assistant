"""Reading proposals from typed files, CSV tables and agent submissions (#306).

Everything here runs on the engineer's machine and reads only what it is given. A document's
digest and page count are computed locally; its text is read only to check that a cited quote
is on the cited page, and none of it is kept beyond the quote the proposal carries. PDF pages are
read with pypdf when it is installed; without it that check is not_run, never pass.
"""
from __future__ import annotations

import csv
import hashlib
import io
import math
import re
import unicodedata
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal

from pydantic import Field, ValidationError

from ..contracts import definition as rd
from ..contracts.diagnostics import Diagnostic, errors
from ..contracts.spec import ID_PATTERN, Spec
from .review import (
    MAJOR,
    PROPOSAL_SCHEMA,
    Document,
    DocumentKind,
    Extractor,
    Proposal,
    Review,
    find_property,
    problem,
    register,
    submit,
)

MEDIA_TYPES = {".pdf": "application/pdf", ".txt": "text/plain", ".md": "text/markdown",
               ".csv": "text/csv", ".json": "application/json", ".yaml": "application/yaml",
               ".yml": "application/yaml"}
MAX_TABLE_ROWS = 10_000


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def pages_of(data: bytes, media_type: str | None) -> list[str] | None:
    """The text of each page, or None if it cannot be read here. A text document separates its
    pages with form feeds; a PDF needs pypdf."""
    if media_type in ("text/plain", "text/markdown"):
        return data.decode("utf-8", errors="replace").split("\f")
    if media_type == "application/pdf":
        try:
            from pypdf import PdfReader  # optional: not a dependency of RDSA
        except ImportError:
            return None
        try:
            reader = PdfReader(io.BytesIO(data))
            return [page.extract_text() or "" for page in reader.pages]
        except Exception:  # a damaged PDF is unknown, not a crash
            return None
    return None


def document(data: bytes, id: str, kind: DocumentKind, name: str, *,
             media_type: str | None = None, filename: str | None = None,
             license: str | None = None) -> Document:
    """A Document for these bytes: digest and, where readable, page count computed here."""
    if media_type is None and filename:
        media_type = MEDIA_TYPES.get(Path(filename).suffix.lower())
    pages = pages_of(data, media_type)
    return Document(id=id, kind=kind, name=name, sha256=sha256(data),
                    pages=len(pages) if pages else None, media_type=media_type,
                    license=license)


def _squash(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).casefold()
    return " ".join(text.split())


def check_locator(quote: str | None, page: int | None, pages: list[str] | None
                  ) -> tuple[Literal["pass", "fail", "unknown", "not_run"], Diagnostic | None]:
    """Is the quote on the cited page? not_run when the pages cannot be read here, unknown when
    the proposal gives no quote or page to look for."""
    if pages is None:
        return "not_run", None
    if not quote or page is None:
        return "unknown", None
    wanted = _squash(quote)
    if page <= len(pages) and wanted in _squash(pages[page - 1]):
        return "pass", None
    elsewhere = [i + 1 for i, text in enumerate(pages) if wanted in _squash(text)]
    return "fail", problem(
        "DATASHEET_LOCATOR_QUOTE_NOT_FOUND", f"the quote is not on page {page}",
        severity="warning", path="locator.page", observed=page,
        expected=elsewhere or None, evidence="page text read locally",
        next_action=(f"The quote is on page {', '.join(map(str, elsewhere))}: submit the "
                     "proposal with that page.") if elsewhere else
                    "Check the quote and the page.")


# The typed proposal file --------------------------------------------------------------------


class DocumentInput(Spec):
    id: str = Field(pattern=ID_PATTERN)
    kind: DocumentKind
    name: str = Field(min_length=1, max_length=200)
    sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    pages: int | None = Field(default=None, ge=1)
    media_type: str | None = None
    license: str | None = None


class ProposalFile(Spec):
    """rdsa.datasheet-proposal: what an agent, a script or a person submits."""

    schema_: Literal["rdsa.datasheet-proposal"] = Field(alias="schema")
    version: str = Field(pattern=r"^1\.\d+$")
    document: DocumentInput
    extractor: Extractor
    proposals: list[dict[str, Any]] = Field(min_length=1, max_length=MAX_TABLE_ROWS)


def parse(text: str, fmt: Literal["json", "yaml"]) -> tuple[Any, list[Diagnostic]]:
    """JSON or YAML, read safely: a tag that builds an object, a key given twice, NaN or
    Infinity is refused."""
    data, found = rd.parse(text, fmt)
    if found:
        message = found[0].message
        code = "DATASHEET_YAML_UNSAFE" if "constructor" in message and "!" in message \
            else "DATASHEET_PARSE_ERROR"
        return None, [problem(code, message[:300], next_action="Give plain JSON or YAML "
                              "data without tags.")]
    return data, []


def propose(review: Review, payload: Any, *, document_bytes: bytes | None = None
            ) -> tuple[Review, list[Proposal], list[Diagnostic]]:
    """Add the proposals of an rdsa.datasheet-proposal payload. With document_bytes (the
    engineer's local file) the digest and page count are computed here, the payload's digest
    must match them, and every quote is looked for on its page. Without, the payload's digest is
    taken as given and the locator check is not_run."""
    if isinstance(payload, Mapping):
        version = payload.get("version")
        if isinstance(version, str) and version.split(".")[0].isdigit() \
                and int(version.split(".")[0]) != MAJOR:
            return review, [], [problem("DATASHEET_UNSUPPORTED_VERSION",
                                        f"this reader takes {MAJOR}.x", path="version",
                                        observed=version)]
    try:
        given = ProposalFile.model_validate(payload)
    except ValidationError as error:
        first = error.errors(include_url=False)[0]
        return review, [], [problem("DATASHEET_INVALID", first["msg"],
                                    path=".".join(str(p) for p in first["loc"]),
                                    expected=PROPOSAL_SCHEMA)]
    meta = given.document
    pages = None
    if document_bytes is not None:
        local = document(document_bytes, meta.id, meta.kind, meta.name,
                         media_type=meta.media_type, license=meta.license)
        if meta.sha256 is not None and meta.sha256 != local.sha256:
            return review, [], [problem(
                "DATASHEET_DOCUMENT_DIGEST_MISMATCH", "the proposal was read from other bytes "
                "than this file", path="document.sha256", observed=meta.sha256,
                expected=local.sha256, next_action="Read the values again from this file.")]
        if meta.pages is not None and local.pages is not None and meta.pages != local.pages:
            return review, [], [problem("DATASHEET_INVALID", "the page count does not match the "
                                        "file", path="document.pages", observed=meta.pages,
                                        expected=local.pages)]
        doc = local.model_copy(update={"pages": local.pages or meta.pages})
        pages = pages_of(document_bytes, doc.media_type)
    elif meta.sha256 is None:
        return review, [], [problem("DATASHEET_DOCUMENT_DIGEST_MISSING", "give the document's "
                                    "SHA-256, or the file to compute it from",
                                    path="document.sha256")]
    else:
        doc = Document(**meta.model_dump(exclude_none=True))  # type: ignore[arg-type]
    review, found = register(review, doc)
    checks: dict[int, dict[str, str]] = {}
    for i, item in enumerate(given.proposals):
        locator = item.get("locator") if isinstance(item, Mapping) else None
        if not isinstance(locator, Mapping) or locator.get("page") is None:
            continue
        status, bad = check_locator(locator.get("quote"), locator.get("page"), pages)
        checks[i] = {"locator": status}
        if bad is not None:
            found.append(bad.model_copy(update={"path": f"proposals[{i}].locator.page"}))
    review, added, more = submit(review, doc.id, given.extractor, given.proposals, checks)
    return review, added, found + more


def propose_text(review: Review, text: str, fmt: Literal["json", "yaml"], *,
                 document_bytes: bytes | None = None
                 ) -> tuple[Review, list[Proposal], list[Diagnostic]]:
    data, found = parse(text, fmt)
    if found:
        return review, [], found
    return propose(review, data, document_bytes=document_bytes)


# CSV tables ---------------------------------------------------------------------------------


class ConditionColumn(Spec):
    column: str
    unit: str | None = None
    unit_column: str | None = None


class TableMapping(Spec):
    """Which column holds what. A field is either a column or a constant for every row."""

    component: str | None = Field(default=None, pattern=ID_PATTERN)
    component_column: str | None = None
    property: str | None = None
    property_column: str | None = None
    value_column: str
    unit: str | None = None
    unit_column: str | None = None
    qualifier: str | None = None
    qualifier_column: str | None = None
    conditions: dict[str, ConditionColumn] = Field(default_factory=dict)
    text_column: str | None = Field(default=None, description="The value as printed")
    sheet: str | None = None
    delimiter: str = Field(default=",", min_length=1, max_length=1)


FORMULA_START = ("=", "@", "\t", "\r")


def _cell(text: str) -> tuple[str, bool]:
    """The stripped cell text, and whether it would run as a spreadsheet formula."""
    raw = text
    text = text.strip()
    if raw[:1] in FORMULA_START or text[:1] in ("=", "@"):
        return text, True
    if text[:1] in ("+", "-"):
        try:
            float(text)
        except ValueError:
            return text, True
    return text, False


def _letters(index: int) -> str:
    out = ""
    index += 1
    while index:
        index, rest = divmod(index - 1, 26)
        out = chr(65 + rest) + out
    return out


def table(review: Review, data: bytes, mapping: TableMapping | Mapping[str, Any], *,
          id: str, kind: DocumentKind = "table", name: str,
          extractor: Extractor | None = None
          ) -> tuple[Review, list[Proposal], list[Diagnostic]]:
    """Proposals from the rows of a CSV table. Each row is located by its row number and the cell
    of its value. A formula, a value that is not a finite number, a missing unit or a row given
    twice is reported with its cell and left out; the other rows are added."""
    try:
        mapping = TableMapping.model_validate(mapping)
    except ValidationError as error:
        first = error.errors(include_url=False)[0]
        return review, [], [problem("DATASHEET_INVALID", first["msg"], path="mapping." +
                                    ".".join(str(p) for p in first["loc"]))]
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return review, [], [problem("DATASHEET_PARSE_ERROR", "the table is not UTF-8 text")]
    rows = list(csv.reader(io.StringIO(text, newline=""), delimiter=mapping.delimiter))
    if not rows:
        return review, [], [problem("DATASHEET_PARSE_ERROR", "the table is empty")]
    if len(rows) > MAX_TABLE_ROWS:
        return review, [], [problem("DATASHEET_TABLE_TOO_LARGE", "the table has too many rows",
                                    expected=MAX_TABLE_ROWS, observed=len(rows))]
    header = [h.strip() for h in rows[0]]
    named = [mapping.component_column, mapping.property_column, mapping.value_column,
             mapping.unit_column, mapping.qualifier_column, mapping.text_column,
             *(c.column for c in mapping.conditions.values()),
             *(c.unit_column for c in mapping.conditions.values())]
    missing = [n for n in named if n is not None and n not in header]
    if missing:
        return review, [], [problem("DATASHEET_COLUMN_MISSING", f"the table has no column "
                                    f"{missing[0]!r}", path="mapping", expected=header,
                                    observed=missing)]
    if (mapping.component is None) == (mapping.component_column is None) or \
            (mapping.property is None) == (mapping.property_column is None):
        return review, [], [problem("DATASHEET_INVALID", "give component and property each as "
                                    "a constant or a column, not both", path="mapping")]
    doc = document(data, id, kind, name, media_type="text/csv")
    review, found = register(review, doc)
    column = {h: i for i, h in enumerate(header)}
    items: list[dict[str, Any]] = []
    seen: dict[tuple[Any, ...], int] = {}
    for number, row in enumerate(rows[1:], start=2):
        if not any(cell.strip() for cell in row):
            continue

        def get(name: str | None, row: list[str] = row, number: int = number
                ) -> tuple[str | None, str | None]:
            if name is None:
                return None, None
            index = column[name]
            return (row[index] if index < len(row) else ""), f"{_letters(index)}{number}"

        bad = False
        cells: dict[str, str | None] = {}
        for key in {n for n in named if n is not None}:
            text_cell, where = get(key)
            cell, formula = _cell(text_cell or "")
            if formula:
                found.append(problem("DATASHEET_FORMULA_REJECTED", "the cell holds a formula; "
                                     "RDSA reads values, never formulas", path=f"row {number}",
                                     entity=where, observed=cell[:40],
                                     next_action="Export the table with computed values."))
                bad = True
            cells[key] = cell
        if bad:
            continue
        prop = mapping.property or cells.get(mapping.property_column or "")
        raw_value = cells[mapping.value_column]
        _, value_cell = get(mapping.value_column)
        kind_of = find_property(prop or "")
        value: Any = raw_value
        if kind_of is not None and kind_of[0].kind != "text":
            try:
                value = float(raw_value or "")
            except ValueError:
                found.append(problem("DATASHEET_VALUE_NOT_NUMBER" if raw_value else
                                     "DATASHEET_VALUE_MISSING", "the value is not a number",
                                     path=f"row {number}", entity=value_cell,
                                     observed=(raw_value or "")[:40]))
                continue
            if not math.isfinite(value):
                found.append(problem("DATASHEET_VALUE_NOT_FINITE", "the value is not finite",
                                     path=f"row {number}", entity=value_cell,
                                     observed=raw_value))
                continue
        conditions: dict[str, Any] = {}
        for cname, spec in mapping.conditions.items():
            text_value = cells.get(spec.column) or ""
            if not text_value:
                continue
            unit = spec.unit or (cells.get(spec.unit_column) if spec.unit_column else None)
            try:
                conditions[cname] = {"value": float(text_value), "unit": unit} if unit \
                    else text_value
            except ValueError:
                conditions[cname] = text_value
        item = {"component": mapping.component or cells.get(mapping.component_column or ""),
                "property": prop, "value": value,
                "unit": mapping.unit or (cells.get(mapping.unit_column)
                                         if mapping.unit_column else None) or None,
                "qualifier": mapping.qualifier or (cells.get(mapping.qualifier_column)
                                                   if mapping.qualifier_column else None)
                or "unqualified",
                "conditions": conditions,
                "locator": {"row": number, "cell": value_cell, "column": mapping.value_column,
                            **({"sheet": mapping.sheet} if mapping.sheet else {}),
                            **({"quote": ",".join(row)[:200]})},
                **({"original_text": cells[mapping.text_column]}
                   if mapping.text_column and cells.get(mapping.text_column) else {})}
        same = (item["component"], item["property"], item["qualifier"], item["value"],
                item["unit"], repr(sorted(conditions.items())))
        if same in seen:
            found.append(problem("DATASHEET_DUPLICATE_ROW", f"row {number} repeats row "
                                 f"{seen[same]}; it is left out", severity="warning",
                                 path=f"row {number}", entity=value_cell, observed=seen[same]))
            continue
        seen[same] = number
        items.append(item)
    if not items:
        return review, [], found + [problem("DATASHEET_NOTHING_TO_ADD", "no row could be read",
                                            severity="warning")]
    review, added, more = submit(review, doc.id, extractor or Extractor(
        kind="table", name="rdsa.datasheet.table"), items)
    rows_of = [item["locator"]["row"] for item in items]

    def by_row(d: Diagnostic) -> Diagnostic:  # proposals[i].x -> row N.x
        found_index = re.match(r"^proposals\[(\d+)\](.*)$", d.path or "")
        if found_index is None:
            return d
        return d.model_copy(update={"path": f"row {rows_of[int(found_index[1])]}"
                                            f"{found_index[2]}"})
    return review, added, found + [by_row(d) for d in more]


def summary(diagnostics: list[Diagnostic]) -> dict[str, Any]:
    return {"errors": len(errors(diagnostics)),
            "codes": sorted({d.code for d in diagnostics})}


__all__ = ["ConditionColumn", "DocumentInput", "ProposalFile", "TableMapping", "check_locator",
           "document", "pages_of", "parse", "propose", "propose_text", "sha256", "summary",
           "table"]
