#!/usr/bin/env python3
"""Build and check each downloaded package alone: rdsa/rdsa/verify/clean_workspace.py (#246).

    python3 tests/clean_workspace.py --reports REPORTS irb_120_3_0_6_bringup.zip ...

Runs with the Python of ROS alone: the file is loaded by its path, without rdsa or pydantic.
Adds the screenshot script of this repository for RViz.
"""
import importlib.util
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
os.environ.setdefault("RVIZ_SCRIPT", str(ROOT / "tools/robot_check/rviz_screenshot.sh"))
_spec = importlib.util.spec_from_file_location(
    "clean_workspace_runner", ROOT / "rdsa/rdsa/verify/clean_workspace.py")
_runner = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = _runner
_spec.loader.exec_module(_runner)
Package, Settings, main, plain, repositories = (
    _runner.Package, _runner.Settings, _runner.main, _runner.plain, _runner.repositories)

if __name__ == "__main__":
    sys.exit(main())
