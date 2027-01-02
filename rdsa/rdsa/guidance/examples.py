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
    {"id": "payload-meaning-question", "version": 2,
     "title": "A load without its meaning gets the one question that decides it",
     "tool": "resolve_assembly",
     "arguments": {"spec": {"instances": [
         {"id": "arm", "source": {"kind": "catalog", "part": "ur10e"},
          "transform": {"translation_m": [0, 0, 0], "rpy_rad": [0, 0, 0]}}]},
         "payload_kg": 10.0},
     "expect": {"status": "needs_input", "needs_field": "payload_meaning"},
     "shows": ["question:payload_meaning"],
     "requires": {"tools": ["resolve_assembly"]},
     "schema_digest":
         "sha256:58431c2f28020e592e9b310f4897ba1ba8da7aefb1e4b5993ad869fad8ae4fda"},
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
    {"id": "plan-and-resume-a-workflow", "version": 1,
     "title": "Plan a robot workflow that pauses at a question and resumes after a restart",
     "summary": "plan_workflow builds or checks a plan of the granular tools and writes "
                "nothing: here it refuses a spec with two instances of one id before any step "
                "runs. run_workflow then runs the plan, stops at a missing fact (needs.field) "
                "and goes on, in a later call or a new server, with answers. A plan that "
                "exports one approved model to several targets is plan_workflow with exports.",
     "tool": "plan_workflow", "arguments": {"name": "cell", "plan": {"steps": [
         {"id": "resolve", "operation": "resolve_assembly", "arguments": {"spec": {
             "instances": [
                 {"id": "arm", "source": {"kind": "catalog", "part": "ur10e"},
                  "transform": {"translation_m": [0, 0, 0], "rpy_rad": [0, 0, 0]}},
                 {"id": "arm", "source": {"kind": "catalog", "part": "ur10e"},
                  "transform": {"translation_m": [1, 0, 0], "rpy_rad": [0, 0, 0]}}]}}}]}},
     "expect": {"status": "blocked", "codes": ["SPEC_DUPLICATE_INSTANCE"]},
     "shows": ["diagnostic:SPEC_DUPLICATE_INSTANCE"],
     "requires": {"tools": ["plan_workflow", "run_workflow", "workflow_status"]},
     "schema_digest":
         "sha256:5ca422177dc4a84ed4117048320942a1e07a9164da9cbb48e3dcdc51756d964b"},
    {"id": "author-robot-from-dh-table", "version": 2,
     "title": "Build a custom robot arm and gripper from a DH table and meshes",
     "summary": "The authoring route for a robot without an existing URDF: inspect_geometry of "
                "the meshes, create_draft, draft_generate of the arm from a DH table (dh_table) "
                "and of a gripper from its parameters (parallel_jaws), edit_draft to add "
                "meshes (geometry) and mass properties (inertial, mass, inertia), "
                "draft_questions for what is missing, finalize_draft, then "
                "resolve_assembly with source.kind local, export_model to a URDF bundle or ROS "
                "2 description package, and verify_artifact. Needs no catalog and no ROS. "
                "build_robot runs all of it in one call with the same checks, and stops at "
                "the first question; its bodies, masses_file and deliver bind every mesh, "
                "read the masses from their file and copy the exports where asked. "
                "plan_workflow with build (the same arguments) plans the same route as a "
                "workflow, and run_workflow runs it, resumable by name.",
     "tool": "create_draft", "arguments": {"project": "robot", "id": "robot"},
     "expect": {"status": "ok"},
     "shows": ["target:urdf_bundle", "target:ros2_description"],
     "requires": {"tools": ["create_draft", "draft_generate", "edit_draft", "draft_questions",
                            "finalize_draft", "resolve_assembly", "export_model",
                            "verify_artifact"]},
     "schema_digest":
         "sha256:4968cc0b4232ca66864597d94931e4c9ebfabdcc6c4a07656ca7eea048eba5cc",
     "then": (
         {"tool": "inspect_geometry", "arguments": {"folder": "arm"},
          "why": "List the meshes and their sizes; units are never guessed."},
         {"tool": "draft_generate", "arguments": {
             "project": "robot", "id": "arm", "generator": "dh_table", "file": "arm/dh.csv"},
          "fill": {"expected_revision": "result.revision of create_draft"},
          "sample": {"expected_revision": 1},
          "why": "The arm's links and joints from a DH table of the input folder."},
         {"tool": "draft_generate", "arguments": {
             "project": "robot", "id": "jaws", "generator": "parallel_jaws",
             "file": "gripper/jaws.yaml"},
          "fill": {"expected_revision": "result.revision of the call before"},
          "sample": {"expected_revision": 2},
          "why": "A parallel gripper from its parameters."},
         {"tool": "edit_draft", "arguments": {"project": "robot", "edits": [
             {"op": "set", "path": "arm/links/link_1/geometry", "value": [
                 {"id": "body", "role": "both", "shape": "mesh",
                  "mesh": {"path": "meshes/link_1.stl", "unit": "mm"},
                  "origin": {"translation_m": [0, 0, 0], "rpy_rad": [0, 0, 0]}}]},
             {"op": "set", "path": "arm/links/link_1/inertial", "value": {
                 "mass_kg": 2.0,
                 "center_of_mass": {"translation_m": [0, 0, 0.1], "rpy_rad": [0, 0, 0]},
                 "inertia": {"ixx": 0.01, "ixy": 0, "ixz": 0, "iyy": 0.01, "iyz": 0,
                             "izz": 0.005}}}]},
          "fill": {"expected_revision": "result.revision of the call before"},
          "sample": {"expected_revision": 3},
          "why": "Bind each mesh (path relative to the finalize_draft folder, with its unit) "
                 "and set the mass properties the user gave; one edit per link and field."},
         {"tool": "draft_questions", "arguments": {"project": "robot", "component": "arm"},
          "why": "needs_input names the next missing fact; answer it with edit_draft."},
         {"tool": "finalize_draft", "arguments": {"project": "robot", "component": "arm",
                                                  "folder": "arm"},
          "why": "Approve the component; gives a local handle. Repeat for the gripper."},
         {"tool": "resolve_assembly", "arguments": {},
          "fill": {"spec": "instances with source {kind: local, handle: <finalize_draft "
                           "handle>} and a transform; the gripper's parent is {instance: arm, "
                           "frame: flange}"},
          "sample": {"spec": {"instances": [
              {"id": "arm", "source": {"kind": "local", "handle": "local_arm"},
               "transform": {"translation_m": [0, 0, 0], "rpy_rad": [0, 0, 0]}},
              {"id": "jaws", "source": {"kind": "local", "handle": "local_jaws"},
               "parent": {"instance": "arm", "frame": "flange"},
               "transform": {"translation_m": [0, 0, 0], "rpy_rad": [0, 0, 0]}}]}},
          "why": "One model with its TCP; a handle for export_model. Every instance needs its "
                 "transform written out, even when it is zero: translation_m in metres and "
                 "rpy_rad or quaternion_xyzw. The arm's is its pose in world, the gripper's "
                 "its pose in the arm's flange."},
         {"tool": "export_model", "arguments": {"target": "urdf_bundle"},
          "fill": {"model": "result.handle of resolve_assembly",
                   "expected_revision": "result.model_revision of resolve_assembly"},
          "sample": {"model": "model_x"},
          "why": "Or target ros2_description for a ROS 2 package."},
         {"tool": "verify_artifact", "arguments": {"level": "static"},
          "fill": {"artifact": "result.artifact of export_model"},
          "sample": {"artifact": "artifact_x"},
          "why": "generated for ros2_description; build needs ROS and the user's permission."},
     )},
]
