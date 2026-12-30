"""Inspect an existing URDF or ROS package without changing or running anything (#248).

inspect_description() reads files under the input root of a Workspace, and nothing else: no
xacro, launch file, script or build step of the package runs, no URI is fetched, and the files
stay as they were. Each check runs on its own, so one broken part does not hide another, and
reports pass, fail, unknown or not_run. A finding that rests on a rule of thumb is a warning
whose evidence says "heuristic"; an error is a proven defect.
"""
from __future__ import annotations

from rdsa.inspection.inspect import inspect_description
from rdsa.inspection.report import SCHEMA, InputFile, InspectionReport, PackageInfo

__all__ = ["SCHEMA", "InputFile", "InspectionReport", "PackageInfo", "inspect_description"]
