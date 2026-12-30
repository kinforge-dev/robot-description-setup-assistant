"""Refusals of the workspace as diagnostics of #236, so that a caller can act on their code."""
from __future__ import annotations

from typing import Any

from rdsa.contracts.diagnostics import Diagnostic, DiagnosticError


def diagnostic(code: str, message: str, **fields: Any) -> Diagnostic:
    return Diagnostic(code=code, message=message, **fields)


class WorkspaceError(DiagnosticError):
    """An operation that was refused. It has written nothing outside its staging folder."""

    def __init__(self, code: str, message: str, **fields: Any) -> None:
        super().__init__([Diagnostic(code=code, message=message, **fields)])

    @property
    def code(self) -> str:
        return self.diagnostics[0].code
