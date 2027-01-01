"""The matrix as plain text and Markdown (#331). Words, never colour, carry the state."""
from __future__ import annotations

from rdsa.readiness.matrix import Matrix

LABEL = {"pass": "PASS", "fail": "FAIL", "unknown": "UNKNOWN", "not_run": "NOT_RUN",
         "inapplicable": "N/A"}
FRESH = {"current": "current", "stale": "STALE", "unconfirmed": "UNCONFIRMED",
         "unchecked": "not checked", "none": "-"}


def text(matrix: Matrix) -> str:
    width = max(len(r.title) for r in matrix.rows)
    lines = [f"Readiness of {matrix.title} ({matrix.target}), profile v{matrix.version}",
             f"Reports: {', '.join(matrix.reports) or 'none'}", ""]
    for row in matrix.rows:
        lines.append(f"{row.title:<{width}}  {LABEL[row.status]:<8} {FRESH[row.freshness]:<12}"
                     f"{row.reason}")
        if row.status == "pass":
            lines.append(f"{'':<{width}}  means: {row.means}")
            lines.append(f"{'':<{width}}  not claimed: {row.not_claimed}")
            lines += [f"{'':<{width}}  evidence: {link}" for link in row.evidence]
        elif row.next_action:
            lines.append(f"{'':<{width}}  next: {row.next_action}")
    lines += ["", matrix.notice]
    return "\n".join(lines)


def _cell(value: str) -> str:
    return value.replace("|", "\\|").replace("\n", " ")


def markdown(matrix: Matrix) -> str:
    lines = [f"**Readiness of {matrix.title}** (`{matrix.target}`, profile v{matrix.version})",
             "", "| Capability | State | Evidence | Freshness | Why | Not claimed |",
             "|---|---|---|---|---|---|"]
    for row in matrix.rows:
        links = "<br>".join(f"`{link}`" for link in row.evidence) or "-"
        why = row.reason + (f". Next: {row.next_action}" if row.next_action else "")
        lines.append(f"| {row.title} | **{LABEL[row.status]}** | {links} | "
                     f"{FRESH[row.freshness]} | {_cell(why)} | "
                     f"{_cell(row.not_claimed) if row.status == 'pass' else '-'} |")
    lines += ["", f"_{matrix.notice}_"]
    return "\n".join(lines)
