"""rdsa-ci: robot regression checks for the CI of a robot description repository (#315).

check() runs Robot Doctor (#311) on every model a versioned policy names and compares each with
its approved baseline by mechanics (#312), then sorts what it found: new failures, accepted
baseline debt, debt that is gone, required checks that did not run, invalid configuration and
infrastructure errors. The same report goes to JSON, JUnit, a job summary and source
annotations, locally and in GitHub Actions or GitLab CI. See docs/ci.md.
"""
from __future__ import annotations

from rdsa.ci.check import CheckOptions, check
from rdsa.ci.policy import Baseline, Policy, load_policy
from rdsa.ci.report import CiReport

__all__ = ["Baseline", "CheckOptions", "CiReport", "Policy", "check", "load_policy"]
