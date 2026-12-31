"""Target readiness: what the verification reports support, per capability (#331).

See docs/readiness.md.
"""
from rdsa.readiness.evidence import Evidence, physical_report, read, read_all
from rdsa.readiness.matrix import NOTICE, Current, Matrix, Row, from_reports, project
from rdsa.readiness.profiles import CAPABILITIES, PROFILES, VERSION

__all__ = ["CAPABILITIES", "NOTICE", "PROFILES", "VERSION", "Current", "Evidence", "Matrix",
           "Row", "from_reports", "physical_report", "project", "read", "read_all"]
