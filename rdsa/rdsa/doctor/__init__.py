"""Robot Doctor: one diagnosis of a URDF, a package folder or a package ZIP for every caller (#311).

diagnose() composes the static inspection of #248 with the execution profiles the caller
selects, sorts the findings into structure, resources, kinematics, physical and target, marks
the probable primary faults and the findings that follow from them, and names the repair of #250
that can address a finding. The CLI (rdsa-doctor), the MCP tool diagnose_description and the web
app's POST /api/doctor return the same DoctorReport with the same finding ids.

Static by default: nothing of the package runs and no URI is fetched. See docs/doctor.md.
"""
from __future__ import annotations

from rdsa.doctor.diagnose import DoctorFilter, DoctorInput, compare, diagnose, finding_id
from rdsa.doctor.report import SCHEMA, Comparison, DoctorReport, Finding, GroupSummary

__all__ = ["SCHEMA", "Comparison", "DoctorFilter", "DoctorInput", "DoctorReport", "Finding",
           "GroupSummary", "compare", "diagnose", "finding_id"]
