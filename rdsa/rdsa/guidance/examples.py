"""Reviewed examples (#325): one valid call and the answer it must give.

schema_digest is rdsa.guidance.index.schema_digest of the tool's input when the example was
reviewed. When a schema changes, the digest no longer matches and the example is unavailable
until someone reviews it again and raises its version. CI runs every example whose input_root
is in the repository and compares the answer with expect.
"""
from __future__ import annotations

from typing import Any

EXAMPLES: list[dict[str, Any]] = [
    {"id": "inspect-missing-collision-mesh", "version": 1,
     "title": "Inspect a package whose collision mesh is missing",
     "tool": "inspect_description", "arguments": {"path": "doctor_broken_arm"},
     "input_root": "rdsa/test/fixtures/doctor",
     "expect": {"status": "ok", "codes": ["MESH_MISSING"]},
     "shows": ["diagnostic:MESH_MISSING"],
     "requires": {"tools": ["inspect_description"]},
     "schema_digest":
         "sha256:d05bee8e5fa3177afd8fc9d01c23b3725f087e10ac6e4383977be15a13056dcc"},
    {"id": "payload-meaning-question", "version": 1,
     "title": "A load without its meaning gets the one question that decides it",
     "tool": "resolve_assembly",
     "arguments": {"spec": {"instances": []}, "payload_kg": 10.0},
     "expect": {"status": "needs_input", "needs_field": "payload_meaning"},
     "shows": ["question:payload_meaning"],
     "requires": {"tools": ["resolve_assembly"]},
     "schema_digest":
         "sha256:778478e4f967b97306d73ea16f5b61b91dd7a79aa2125cfbbacd8fe383d7f841"},
    {"id": "doctor-mujoco-profile", "version": 1,
     "title": "Diagnose a clean package and compile it with MuJoCo",
     "tool": "diagnose_description",
     "arguments": {"path": "doctor_clean_arm", "profiles": ["mujoco"]},
     "input_root": "rdsa/test/fixtures/doctor",
     "expect": {"status": "ok", "codes": []},
     "shows": ["profile:mujoco", "diagnostic:RUNTIME_MUJOCO_UNAVAILABLE"],
     "requires": {"tools": ["diagnose_description"], "profiles": ["mujoco"],
                  "runtimes": {"mujoco": ">=4.2,<5"}},
     "schema_digest":
         "sha256:f4b10049ddcf404b6cf656a769fc2541f842a34eaf89e554744abc8ff049c772"},
]
