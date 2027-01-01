"""The adapter protocols an export target adapter can declare (#478, docs/target-adapters.md).

An adapter names one of these in its ``rdsa.target_protocols`` entry point, such as
``fixture_text = "rdsa.targets.protocol:v1"``. An entry point must name an object, so the
protocol is an attribute of this module; RDSA reads the name from the package metadata and
never imports anything to learn it.
"""
from __future__ import annotations

v1 = "1"  # a Target (rdsa.targets) and the ExportOutput it returns
