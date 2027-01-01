"""Reviewed guidance text (#325): what a code means and how to recover, in RDSA's own words.

Only this file and examples.py hold curated text, and only a reviewed change to them changes
it. Nothing from a user's files, a project's instructions or a tool's answer is ever copied in.
Each code names the modules that report it; tests fail when a code is no longer reported there,
so guidance for a code that is gone cannot stay behind unnoticed.

To add a code: add an entry with a version of 1, the modules that report it, recovery steps
and, where there is one, a next call; raise version when the meaning changes.
"""
from __future__ import annotations

from typing import Any

INSPECT = {"tool": "inspect_description", "fill": {"path": "the URDF, package folder or ZIP, "
           "relative to the input folder"}, "sample": {"path": "my_robot_description"}}
DOCTOR = {"tool": "diagnose_description", "fill": {"path": "the URDF, package folder or ZIP, "
          "relative to the input folder"}, "sample": {"path": "my_robot_description"}}
RESOLVE = {"tool": "resolve_assembly", "fill": {"spec": "the AssemblySpec you resolved before"},
           "sample": {"spec": {"instances": []}}}
EXPORT = {"tool": "export_model", "fill": {"model": "the handle resolve_assembly returned",
          "target": "a target id from get_capabilities"},
          "sample": {"model": "mdl_0123", "target": "urdf"}}


OPEN_DRAFT = {"tool": "open_draft", "fill": {"project": "the draft's project"},
              "sample": {"project": "robot"}}
EDIT_DRAFT = {"tool": "edit_draft", "fill": {
    "project": "the draft's project",
    "expected_revision": "result.revision of the last draft call",
    "edits": "the batch, such as set <component>/links/<link>/geometry"},
    "sample": {"project": "robot", "expected_revision": 2, "edits": [
        {"op": "set", "path": "arm/links/link_1/inertial", "value": {"mass_kg": 1.0}}]}}
DRAFT_GENERATE = {"tool": "draft_generate", "fill": {
    "project": "the draft's project", "expected_revision": "result.revision of the last call",
    "id": "the new component's id", "file": "the DH table, relative to the input folder"},
    "sample": {"project": "robot", "expected_revision": 1, "id": "arm", "file": "arm/dh.csv"}}


def call(base: dict[str, Any], why: str, **arguments: Any) -> dict[str, Any]:
    fill = {k: v for k, v in base.get("fill", {}).items() if k not in arguments}
    sample = {k: v for k, v in base.get("sample", {}).items() if k in fill}
    return {"tool": base["tool"], "arguments": arguments, "fill": fill, "sample": sample,
            "why": why}


DOCTOR_CLI = "rdsa-doctor <path>  (exit 0 when every required check passes)"

DIAGNOSTICS: list[dict[str, Any]] = [
    # Meshes and packages ------------------------------------------------------------------
    {"code": "MESH_MISSING", "version": 1, "title": "A mesh file does not exist",
     "summary": "A <mesh filename> of a visual or collision points to a file that is not there: "
     "in the inspected folder, or, with ros_lookup, in the installed package. role says which "
     "one (collision mesh or visual mesh). A missing collision mesh makes collision checking "
     "and planning wrong even where the robot looks right in RViz.",
     "recovery": ["Find the file the URI meant: the same name in another folder of the package, "
                  "or another extension (.STL, .dae).",
                  "Correct the filename in the URDF, or add the file at that path.",
                  "With Robot Doctor, finding.repair names plan_repair inputs (set_mesh) where "
                  "that tool is installed."],
     "next_calls": [call(DOCTOR, "Diagnose again after the fix; the finding id stays the same "
                         "while the fault does.")],
     "verify": [DOCTOR_CLI],
     "related": ["diagnostic:MESH_URI_EMPTY", "diagnostic:PACKAGE_NOT_IN_WORKSPACE",
                 "diagnostic:MESH_NOT_RESOLVED"],
     "emitted_by": ["rdsa.inspection.inspect", "rdsa.service.resolved"]},
    {"code": "MESH_URI_EMPTY", "version": 1, "title": "A mesh has no file name",
     "summary": "A <mesh> element of a visual or collision has an empty or missing filename, so "
     "there is no geometry to load.",
     "recovery": ["Set filename on the <mesh> to package://<package>/<path> of the file.",
                  "If the link has no geometry, remove the empty <visual> or <collision>."],
     "next_calls": [call(INSPECT, "Inspect again to see the mesh resolve.")],
     "verify": [DOCTOR_CLI], "related": ["diagnostic:MESH_MISSING"],
     "emitted_by": ["rdsa.inspection.inspect"]},
    {"code": "MESH_URI_ABSOLUTE", "version": 1, "title": "A mesh is named by a file:// path",
     "summary": "file:// names a folder of one computer, so the description works only there. "
     "A file:// path outside the input folder is not read, and that check is unknown.",
     "recovery": ["Put the mesh in a package and use package://<package>/<path>."],
     "next_calls": [call(INSPECT, "Inspect again after changing the URI.")],
     "verify": [DOCTOR_CLI], "related": ["diagnostic:MESH_MISSING"],
     "emitted_by": ["rdsa.inspection.inspect"]},
    {"code": "MESH_REMOTE_NOT_FETCHED", "version": 1,
     "title": "An http(s) mesh was not downloaded",
     "summary": "RDSA never downloads during inspection, so a mesh named by http:// or "
     "https:// was not checked. The check is unknown, not passed.",
     "recovery": ["Download the file yourself from a source you trust, add it to a package and "
                  "use package://."],
     "verify": [DOCTOR_CLI], "related": ["diagnostic:MESH_MISSING"],
     "emitted_by": ["rdsa.inspection.inspect"]},
    {"code": "MESH_UNREADABLE", "version": 1, "title": "A mesh file cannot be read",
     "summary": "The file exists, but its STL content could not be read, so its size and "
     "bounds are unknown.",
     "recovery": ["Export the mesh again from the CAD tool as binary or ASCII STL."],
     "verify": [DOCTOR_CLI], "emitted_by": ["rdsa.inspection.inspect"]},
    {"code": "PACKAGE_NOT_IN_WORKSPACE", "version": 1,
     "title": "A package:// mesh names a package outside the folder",
     "summary": "The package of a package:// URI is not in the inspected folder, so the mesh "
     "was not looked for. The check is unknown.",
     "recovery": ["Inspect a folder that also holds that package.",
                  "Or allow the lookup of installed ROS packages (ros_lookup: true) where ROS "
                  "is sourced."],
     "next_calls": [call(INSPECT, "Look in the installed ROS packages as well.",
                         ros_lookup=True)],
     "verify": [DOCTOR_CLI],
     "related": ["diagnostic:PACKAGE_NOT_FOUND", "diagnostic:ROS_LOOKUP_UNAVAILABLE"],
     "emitted_by": ["rdsa.inspection.inspect"]},
    {"code": "PACKAGE_NOT_FOUND", "version": 1, "title": "A package is not installed",
     "summary": "With ros_lookup, the package of a package:// URI is not in the sourced ROS "
     "workspace.",
     "recovery": ["Install the package or add it to the inspected folder."],
     "verify": [DOCTOR_CLI], "related": ["diagnostic:PACKAGE_NOT_IN_WORKSPACE"],
     "emitted_by": ["rdsa.inspection.inspect"]},
    {"code": "ROS_LOOKUP_UNAVAILABLE", "version": 1, "title": "ROS is not available for lookup",
     "summary": "ros_lookup was asked for, but no ROS installation is sourced here, so the "
     "package was not looked for. The check is unknown.",
     "recovery": ["Source a ROS 2 installation before starting rdsa-mcp, or add the package "
                  "to the inspected folder."],
     "verify": [DOCTOR_CLI], "emitted_by": ["rdsa.inspection.inspect"]},
    # Structure ------------------------------------------------------------------------------
    {"code": "JOINT_LINK_MISSING", "version": 1, "title": "A joint names a link that does not "
     "exist", "summary": "The parent or child of a joint is not a <link> of the description, "
     "so the kinematic tree is broken there.",
     "recovery": ["Name an existing link as parent or child, or add the link."],
     "verify": [DOCTOR_CLI], "related": ["diagnostic:URDF_NOT_ONE_TREE"],
     "emitted_by": ["rdsa.inspection.inspect"]},
    {"code": "JOINT_AXIS_ZERO", "version": 1, "title": "A joint has the axis 0 0 0",
     "summary": "A moving joint needs a direction to turn about or slide along; 0 0 0 has "
     "none, so its motion is undefined. RDSA does not pick an axis for it.",
     "recovery": ["Give the joint the unit axis of the mechanism, in the joint frame, from the "
                  "drawing or CAD (such as 0 0 1)."],
     "verify": [DOCTOR_CLI], "emitted_by": ["rdsa.inspection.inspect"]},
    {"code": "URDF_NOT_ONE_TREE", "version": 1, "title": "The URDF is not one tree",
     "summary": "The links form more than one root (or none), so poses relative to the base "
     "are undefined for some links.",
     "recovery": ["Join every link to one root link with joints."],
     "verify": [DOCTOR_CLI], "related": ["diagnostic:KINEMATIC_LOOP_UNSUPPORTED"],
     "emitted_by": ["rdsa.resolve", "rdsa.contracts.evidence"]},
    {"code": "KINEMATIC_LOOP_UNSUPPORTED", "version": 1, "title": "A closed kinematic chain",
     "summary": "A link has more than one parent joint. URDF is a tree, and no target of RDSA "
     "converts a closed chain.",
     "recovery": ["Keep the loop in the source and model it in a target that supports closed "
                  "chains, or cut it by hand and say which joint is cut."],
     "related": ["feature:kinematic.closed_loop"], "emitted_by": ["rdsa.resolve"]},
    {"code": "INERTIAL_MISSING", "version": 1, "title": "A link with geometry has no inertial",
     "summary": "RViz does not need mass and inertia, simulators do. It is a warning for a "
     "visual description and an error once a simulator target is named. RDSA never fills in a "
     "mass by itself.",
     "units": ["kg", "kg m^2"],
     "recovery": ["Add mass, centre of mass and inertia from the manufacturer or CAD, with "
                  "their source."],
     "verify": [DOCTOR_CLI + " --target mujoco"],
     "related": ["profile:mujoco", "diagnostic:MUJOCO_COMPILE_FAILED"],
     "emitted_by": ["rdsa.inspection.inspect"]},
    # Payload ------------------------------------------------------------------------------
    {"code": "PAYLOAD_TERMS_MISSING", "version": 1,
     "title": "Payload check incomplete: masses not known",
     "summary": "The arm carries the tool, the adapters and the workpiece. Some of these masses "
     "are not known, so the arm's payload is only a lower bound and the check is unknown. "
     "observed is the known lower bound, evidence lists what is missing.",
     "units": ["kg"],
     "recovery": ["Ask the user for each missing mass and give it in the spec (task."
                  "workpiece_mass_kg, adapter mass) or as payload_kg with its meaning.",
                  "Do not guess a mass: an unknown stays unknown."],
     "next_calls": [call(RESOLVE, "Give the workpiece mass the user named.",
                         payload_kg=2.5, payload_meaning="workpiece_mass")],
     "related": ["question:payload_meaning", "diagnostic:ARM_PAYLOAD_EXCEEDED"],
     "emitted_by": ["rdsa.rules.payload"]},
    {"code": "ARM_PAYLOAD_EXCEEDED", "version": 1, "title": "The arm would carry too much",
     "summary": "Tool, adapters and workpiece together are more than the arm's rated payload. "
     "observed is the carried mass, expected the limit.",
     "units": ["kg"],
     "recovery": ["Choose an arm with a higher rated payload (search_parts with "
                  "min_rated_payload_kg), or a lighter tool or workpiece."],
     "next_calls": [{"tool": "search_parts", "arguments": {"type": "arm"},
                     "fill": {"min_rated_payload_kg": "the carried mass, observed"},
                     "sample": {"min_rated_payload_kg": 12.0},
                     "why": "Find arms rated for the load."}],
     "related": ["diagnostic:PAYLOAD_TERMS_MISSING"], "emitted_by": ["rdsa.rules.payload"]},
    {"code": "GRIPPER_PAYLOAD_EXCEEDED", "version": 1,
     "title": "The workpiece is heavier than the gripper's rating",
     "summary": "The workpiece mass is more than the gripper's rated payload. RDSA does not "
     "change the gripper or the load by itself.",
     "units": ["kg"],
     "recovery": ["Choose a gripper rated for the workpiece."],
     "next_calls": [{"tool": "search_parts", "arguments": {"type": "end_effector"},
                     "fill": {"min_rated_payload_kg": "the workpiece mass"},
                     "sample": {"min_rated_payload_kg": 5.0},
                     "why": "Find grippers rated for the workpiece."}],
     "emitted_by": ["rdsa.rules.payload"]},
    {"code": "ARM_PAYLOAD_UNKNOWN", "version": 1, "title": "The arm's rated payload is unknown",
     "summary": "The catalog has no rated payload for the arm, so the payload check is unknown.",
     "units": ["kg"], "recovery": ["Give its rated payload from the data sheet."],
     "emitted_by": ["rdsa.rules.payload"]},
    {"code": "GRIPPER_PAYLOAD_UNKNOWN", "version": 1,
     "title": "The gripper's rated payload is unknown",
     "summary": "The catalog has no rated payload for the gripper, so it cannot be compared "
     "with the workpiece.",
     "units": ["kg"], "recovery": ["Give its rated payload from the data sheet."],
     "emitted_by": ["rdsa.rules.payload"]},
    {"code": "ATTACHMENT_EVIDENCE_MISSING", "version": 1,
     "title": "A mounting is checked as frames only",
     "summary": "Two parts are joined at frames; whether they bolt on directly or need an "
     "adapter plate is not documented. The mounting check is unknown, never passed.",
     "recovery": ["Compare both bolt patterns (such as ISO 9409-1-50-4-M6) on the data sheets, "
                  "and add an adapter instance if they differ."],
     "emitted_by": ["rdsa.rules.payload"]},
    {"code": "TASK_CONFLICT", "version": 1, "title": "payload_kg contradicts the spec's task",
     "summary": "payload_kg with its meaning sets a task field that the spec's task already "
     "sets to another value.",
     "units": ["kg"], "recovery": ["Keep one of them: remove payload_kg or the task field."],
     "related": ["question:payload_meaning"], "emitted_by": ["rdsa.operations.session"]},
    # Targets ------------------------------------------------------------------------------
    {"code": "TARGET_FEATURE_UNSUPPORTED", "version": 1,
     "title": "The target cannot hold a feature of the model",
     "summary": "observed names the feature, such as joint.mimic or kinematic.closed_loop. In "
     "strict mode the export stops before writing; non-strict drops the feature and lists it "
     "in the loss report.",
     "recovery": ["Look up feature:<observed> to see which targets here hold it.",
                  "Choose such a target, change the model, or export with strict false and "
                  "accept the loss."],
     "next_calls": [call(EXPORT, "Export to a target that holds the feature.")],
     "related": ["diagnostic:TARGET_APPROXIMATION_NEEDS_CONSENT"],
     "emitted_by": ["rdsa.targets"]},
    {"code": "TARGET_APPROXIMATION_NEEDS_CONSENT", "version": 1,
     "title": "The target approximates a feature, and the user has not agreed",
     "summary": "The target can only approximate the feature in observed, such as a coupled "
     "(mimic) joint written as an equality constraint. An approximation is never made silently.",
     "recovery": ["Tell the user what the approximation is (the message and "
                  "feature:<observed>) and ask.",
                  "If they agree, export again with the feature in allow_approximations; "
                  "otherwise choose a target that preserves it."],
     "next_calls": [call(EXPORT, "Export with the approximation the user agreed to.",
                         allow_approximations=["joint.mimic"])],
     "related": ["diagnostic:TARGET_FEATURE_UNSUPPORTED"], "emitted_by": ["rdsa.targets"]},
    {"code": "TARGET_UNKNOWN", "version": 1, "title": "There is no such target",
     "summary": "The target id is not registered here. expected lists the ones that are.",
     "recovery": ["Use a target id from get_capabilities."],
     "next_calls": [{"tool": "get_capabilities", "why": "List the targets of this server."}],
     "emitted_by": ["rdsa.targets"]},
    {"code": "TARGET_OPTIONS_INVALID", "version": 1, "title": "A target option is wrong",
     "summary": "path names the option; the target's options schema is in get_capabilities "
                "with detail true.",
     "recovery": ["Correct the option, such as ros_distro jazzy or humble."],
     "emitted_by": ["rdsa.targets"]},
    # Workspace, handles, revisions --------------------------------------------------------
    {"code": "WORKSPACE_NO_INPUT", "version": 1, "title": "The server reads no files",
     "summary": "rdsa-mcp was started without an input folder, so it reads no files of yours.",
     "recovery": ["The user restarts rdsa-mcp with --input <folder>. An agent cannot widen "
                  "this itself."], "emitted_by": ["rdsa.operations.session"]},
    {"code": "WORKSPACE_READ_ONLY", "version": 1, "title": "The server writes nothing",
     "summary": "rdsa-mcp was started without an output folder, so nothing can be exported.",
     "recovery": ["The user restarts rdsa-mcp with --output <folder>."],
     "emitted_by": ["rdsa.operations.session"]},
    {"code": "HANDLE_STALE", "version": 1, "title": "The model changed since it was resolved",
     "summary": "A mesh or a source commit of the resolved model is no longer what it was, so "
     "the handle was dropped. Nothing was exported from the old state.",
     "recovery": ["Resolve the assembly again and use the new handle."],
     "next_calls": [call(RESOLVE, "Resolve again to get a fresh handle.")],
     "emitted_by": ["rdsa.service.resolved"]},
    {"code": "HANDLE_EXPIRED", "version": 1, "title": "The handle has expired",
     "summary": "Handles live an hour in one server process.",
     "recovery": ["Create a new handle (resolve_assembly or export_model again)."],
     "next_calls": [call(RESOLVE, "Resolve again to get a fresh handle.")],
     "emitted_by": ["rdsa.workspace.handles"]},
    {"code": "HANDLE_UNKNOWN", "version": 1, "title": "No such handle in this server",
     "summary": "The handle is not one of this server; it may come from before a restart.",
     "recovery": ["Create a new handle. After a restart, verify_artifact accepts the path and "
                  "digest export_model reported."],
     "emitted_by": ["rdsa.workspace.handles"]},
    {"code": "REVISION_CONFLICT", "version": 1, "title": "The model changed since it was shown",
     "summary": "expected is the revision you reviewed, observed the current one. RDSA refuses "
     "to act on a revision you did not see.",
     "recovery": ["Show the user the current state and ask again; then pass the new revision."],
     "emitted_by": ["rdsa.service"]},
    {"code": "ARTIFACT_CHANGED", "version": 1, "title": "The exported bytes were changed",
     "summary": "The artifact's digest is not the one exported, so earlier reports do not hold "
     "for these bytes.",
     "recovery": ["Export again, then verify the new artifact."],
     "next_calls": [call(EXPORT, "Export again.")],
     "emitted_by": ["rdsa.service.artifacts", "rdsa.operations.artifacts"]},
    {"code": "NETWORK_NOT_ALLOWED", "version": 1, "title": "The network is needed and not "
     "allowed", "summary": "The build and runtime levels of verify_artifact fetch the pinned "
     "sources. The user must allow it.",
     "recovery": ["Ask the user. Only with their consent pass allow_network: true, or provide "
                  "the sources locally."],
     "emitted_by": ["rdsa.service.artifacts", "rdsa.workspace.runner"]},
    {"code": "OPERATION_NOT_ALLOWED", "version": 1, "title": "This operation may not run here",
     "summary": "The execution profile or runner operation is not one this server allows. "
     "expected lists those that are.",
     "recovery": ["Use a listed profile, or none for static checks."],
     "emitted_by": ["rdsa.doctor.profiles", "rdsa.workspace.runner"]},
    {"code": "ARGUMENT_INVALID", "version": 1, "title": "An argument does not fit the schema",
     "summary": "path names the argument. tools/list has the schema of every tool.",
     "recovery": ["Correct the argument. Do not invent fields: a reviewed example shows a "
                  "valid call (search_guidance with kind example)."],
     "next_calls": [{"tool": "search_guidance", "arguments": {"kind": "example"},
                     "why": "Find a reviewed, valid call of the tool."}],
     "emitted_by": ["rdsa.operations", "rdsa.cli"]},
    # Runtimes -----------------------------------------------------------------------------
    {"code": "RUNTIME_MUJOCO_UNAVAILABLE", "version": 1, "title": "MuJoCo is not installed",
     "summary": "The mujoco profile was asked for, but MuJoCo is not installed, so the model "
     "was not compiled. The check is not_run and the report cannot pass.",
     "recovery": ["pip install mujoco (RDSA tests 4.2), or run Doctor where it is installed."],
     "verify": [DOCTOR_CLI + " --profile mujoco"],
     "applies": {"runtimes": {"mujoco": ">=4.2,<5"}},
     "related": ["profile:mujoco"], "emitted_by": ["rdsa.doctor.profiles"]},
    {"code": "MUJOCO_COMPILE_FAILED", "version": 1, "title": "MuJoCo did not compile the model",
     "summary": "MuJoCo refused the URDF; observed holds its message, which names the element. "
     "Masses come from the file only, so a moving link without mass or inertia fails here.",
     "recovery": ["Read observed. A moving link needs a positive mass and inertia."],
     "verify": [DOCTOR_CLI + " --profile mujoco"],
     "applies": {"runtimes": {"mujoco": ">=4.2,<5"}},
     "related": ["diagnostic:INERTIAL_MISSING", "profile:mujoco"],
     "emitted_by": ["rdsa.doctor.profiles"]},
    {"code": "MESH_FORMAT_UNSUPPORTED_BY_TARGET", "version": 1,
     "title": "MuJoCo does not read this mesh format",
     "summary": "MuJoCo reads STL and OBJ meshes; observed is the mesh it cannot read.",
     "recovery": ["Convert the mesh to STL or OBJ for MuJoCo."],
     "related": ["profile:mujoco"], "emitted_by": ["rdsa.doctor.profiles"]},
    {"code": "MESH_NOT_RESOLVED", "version": 1, "title": "A mesh could not be found for MuJoCo",
     "summary": "The profile could not find a mesh; the static resource findings say why.",
     "recovery": ["Fix the static mesh findings first."],
     "related": ["diagnostic:MESH_MISSING"], "emitted_by": ["rdsa.doctor.profiles"]},
    {"code": "RUNTIME_XACRO_UNAVAILABLE", "version": 1, "title": "xacro is not on the PATH",
     "summary": "Catalog parts are xacro files, so they cannot be expanded here. Inspection "
     "of URDF files still works.",
     "recovery": ["Source ROS 2 (Jazzy or Humble) and the robot packages before starting "
                  "rdsa-mcp."], "emitted_by": ["rdsa.operations.capabilities", "rdsa.service"]},
    {"code": "RUNTIME_CATALOG_UNAVAILABLE", "version": 1, "title": "The catalog could not be "
     "loaded", "summary": "Catalog tools need the ROS robot packages or a --catalog-file. "
     "Inspection and Doctor work without them.",
     "recovery": ["Source a ROS 2 workspace with the robot packages, or start rdsa-mcp with "
                  "--catalog-file.",
                  "An assembly of your own components (source.kind local) needs no catalog."],
     "related": ["example:author-robot-from-dh-table"], "emitted_by": ["rdsa.operations.session"]},
    # Workflow plans (#473, #474, #477) ----------------------------------------------------------
    {"code": "SPEC_DUPLICATE_INSTANCE", "version": 1, "title": "Two instances have one id",
     "summary": "Each instance of an AssemblySpec needs its own id, because parents and frames "
     "name instances by id. A workflow plan with such a spec is refused before any step runs.",
     "recovery": ["Give each instance its own id, and name the right one as the parent."],
     "related": ["example:plan-and-resume-a-workflow"],
     "emitted_by": ["rdsa.contracts.spec"]},
    {"code": "APPROVAL_NOT_CURRENT", "version": 1,
     "title": "The draft changed a component after it was approved",
     "summary": "run_workflow took up an approval from an earlier run, but the draft changed "
     "that component since. The plan does not approve the new revision on its own: approving is "
     "the user's decision.",
     "recovery": ["Show the user what changed (open_draft, list_approvals).",
                  "If the user approves the newest revision, call run_workflow again with "
                  "confirm naming the finalize step. The model and the exports after it run "
                  "again."],
     "related": ["example:plan-and-resume-a-workflow"], "emitted_by": ["rdsa.workflow"]},
    {"code": "WORKFLOW_UNCERTAIN_WRITE", "version": 1,
     "title": "A step was running when the last run stopped",
     "summary": "The process stopped during a step that writes, so it may have written. "
     "Edits, drafts, approvals and exports are checked and taken up without a second write. "
     "Other steps wait, so they never run twice without you knowing.",
     "recovery": ["Look at what the step writes in the output folder.",
                  "Call run_workflow again with confirm naming the step to run it once more."],
     "related": ["example:plan-and-resume-a-workflow"], "emitted_by": ["rdsa.workflow"]},
    {"code": "WORKFLOW_PREFLIGHT_REFUSED", "version": 1,
     "title": "A target was refused before anything was exported",
     "summary": "Under the policy all, every target's check_export must pass before any export "
     "is written. The diagnostics after this one name each refusal: a loss the user did not "
     "agree to, an exporter that is not installed, or an output name that is taken.",
     "recovery": ["Fix each refusal: ask the user about a loss and add it to "
                  "allow_approximations, choose another output_name, or drop the target.",
                  "Or plan again with the policy subset, to export the targets that pass."],
     "related": ["example:plan-and-resume-a-workflow"], "emitted_by": ["rdsa.workflow"]},
    # Drafts and the authoring route (#492) ---------------------------------------------------
    {"code": "DH_MISSING_BASE", "version": 1, "title": "A DH table does not say where frame 0 "
     "is", "summary": "draft_generate with generator dh_table needs the base transform: where "
     "DH frame 0 sits on the arm's mount. RDSA does not assume the identity, because a wrong "
     "base moves every frame of the arm.",
     "recovery": ["Pass base with translation_m and rpy_rad, also when it is the identity: "
                  "{\"translation_m\": [0, 0, 0], \"rpy_rad\": [0, 0, 0]}.",
                  "Ask the user where frame 0 is if the datasheet does not say."],
     "next_calls": [{**call(DRAFT_GENERATE, "The same call with base given.",
                            generator="dh_table"),
                     "arguments": {"generator": "dh_table", "base": {
                         "translation_m": [0, 0, 0], "rpy_rad": [0, 0, 0]}}}],
     "related": ["example:author-robot-from-dh-table"], "emitted_by": ["rdsa.authoring.dh"]},
    {"code": "PROJECT_REVISION_CONFLICT", "version": 1, "title": "The draft is at another "
     "revision than the call expected", "summary": "Every call that writes a draft, and "
     "finalize_draft or draft_questions with expected_revision, names the revision it starts "
     "from. Each successful edit_draft or draft_generate makes a new one, so the next call must "
     "pass the revision the last answer gave. observed.head is the current revision. Nothing "
     "was written.",
     "recovery": ["Pass result.revision of the last successful draft call as "
                  "expected_revision.",
                  "If someone else changed the draft, open it and review the change before "
                  "editing again."],
     "next_calls": [call(OPEN_DRAFT, "The current revision and components.")],
     "related": ["example:author-robot-from-dh-table"],
     "emitted_by": ["rdsa.project.store", "rdsa.authoring.drafts"]},
    {"code": "DRAFT_INVALID_PATH", "version": 1, "title": "An edit path does not lead to a "
     "field", "summary": "An edit_draft path is <component>/<field>/<id or field>/...: items "
     "of lists by their id, fields by name. The path goes outside the component, or on below "
     "a value such as a name or a number. path says which edit (edits[n]); no edit of the "
     "batch was written.",
     "recovery": ["Set the value at the path in expected instead of below it.",
                  "Bind a mesh with set <component>/links/<link>/geometry and a list of "
                  "geometry items; set mass properties with set "
                  "<component>/links/<link>/inertial."],
     "next_calls": [call(EDIT_DRAFT, "The corrected batch, at the same expected_revision.")],
     "related": ["example:author-robot-from-dh-table", "diagnostic:DRAFT_UNKNOWN_ENTITY"],
     "emitted_by": ["rdsa.authoring.drafts"]},
    {"code": "DRAFT_UNKNOWN_ENTITY", "version": 1, "title": "An edit names an id the draft "
     "does not have", "summary": "A path segment inside a list is an item's id, such as "
     "arm/links/link_1, not its position. The component or item named is not in the draft.",
     "recovery": ["open_draft lists the components; draft_questions names fields by their "
                  "full path.",
                  "Add the item first, with op add and a value that has an id."],
     "next_calls": [call(OPEN_DRAFT, "The draft's components.")],
     "related": ["diagnostic:DRAFT_INVALID_PATH"], "emitted_by": ["rdsa.authoring.drafts"]},
]

QUESTIONS: list[dict[str, Any]] = [
    {"name": "payload_meaning", "version": 1,
     "title": "Is this load a rated payload or a workpiece mass?",
     "summary": "resolve_assembly answers needs_input when payload_kg is given without "
     "payload_meaning. A rated payload is what the arm must be rated for; a workpiece mass "
     "counts against the gripper's rating, and with the gripper's own mass against the arm's. "
     "The same number means different checks, so RDSA asks instead of choosing.",
     "units": ["kg"],
     "recovery": ["Ask the user the question in needs.question, with needs.options.",
                  "Call resolve_assembly again with payload_meaning set to their answer."],
     "next_calls": [call(RESOLVE, "The user said it is the mass of the workpiece.",
                         payload_kg=2.5, payload_meaning="workpiece_mass"),
                    call(RESOLVE, "The user said it is the rating the arm must have.",
                         payload_kg=10.0, payload_meaning="rated_payload")],
     "related": ["diagnostic:PAYLOAD_TERMS_MISSING", "diagnostic:TASK_CONFLICT"],
     "emitted_by": ["rdsa.rules.payload"]},
    {"name": "mesh_frame", "version": 2,
     "title": "Which frame are my meshes and masses drawn in?",
     "summary": "A mesh file or a centre of mass carries no frame, and RDSA does not guess one. "
     "Every geometry origin and centre of mass in a draft is given in its link's frame, and "
     "draft_generate lists where each link frame is. From a standard DH table, link_i's frame "
     "is DH frame i-1 turned by joint i (its z is joint i's axis), and DH frame i is the named "
     "frame dh_i on link_i; from a modified table, link_i's frame is DH frame i itself. "
     "base_link is the mount, with DH frame 0, the named frame dh_0, at the table's base "
     "transform. From "
     "parallel_jaws, palm is the mount turned by the adapter, and each finger frame is "
     "pad_height_m up and half the closed gap out from the palm, with the pads facing.",
     "units": ["m", "rad"],
     "recovery": ["If the files or the user say which frame the data is in, and it is a frame "
                  "of the same link (such as dh_3, flange or pad_left), add in_frame with that "
                  "frame to the geometry entry or the inertial: RDSA writes the origin in the "
                  "link frame.",
                  "If it is a frame or link of another link of the same component, such as "
                  "fingers drawn in the palm frame with the jaws closed, add at_zero: true as "
                  "well: the data was drawn with every joint at zero.",
                  "If the data is in the link frame, give the origin as it is, or leave it at "
                  "zero.",
                  "If nothing says which frame it is, ask the user; do not search for the "
                  "program that wrote the files."],
     "next_calls": [call(EDIT_DRAFT, "The mesh of link_3 is drawn in DH frame 3.",
                         project="robot", expected_revision=3, edits=[
                             {"op": "set", "path": "arm/links/link_3/geometry", "value": [
                                 {"id": "body", "role": "both", "shape": "mesh",
                                  "mesh": {"path": "meshes/link_3.stl", "unit": "mm"},
                                  "in_frame": "dh_3"}]}])],
     "related": ["example:author-robot-from-dh-table", "diagnostic:DH_MISSING_BASE"],
     "emitted_by": ["rdsa.authoring.dh", "rdsa.authoring.gripper"]},
]

# What each execution profile of Robot Doctor proves, and what it does not.
PROFILES: dict[str, dict[str, Any]] = {
    "mujoco": {"version": 1, "summary": "Compiles the URDF with MuJoCo, masses from the file "
               "only. Proves that MuJoCo accepts the model; simulates nothing and compares no "
               "poses. Runs only when asked for, on a staged copy, through the workspace "
               "runner; nothing of the package runs.",
               "applies": {"runtimes": {"mujoco": ">=4.2,<5"}},
               "recovery": ["Without MuJoCo the check is not_run: install it, or accept that "
                            "the report cannot pass."],
               "verify": [DOCTOR_CLI + " --profile mujoco"]},
}

# Features of a resolved model (rdsa.targets.features), in the words of a user.
FEATURES: dict[str, str] = {
    "joint.revolute": "A revolute joint, with limits.",
    "joint.continuous": "A revolute joint without limits.",
    "joint.prismatic": "A sliding joint.",
    "joint.fixed": "A rigid connection.",
    "joint.floating": "A free six-degree-of-freedom joint.",
    "joint.planar": "A joint that moves in a plane.",
    "joint.mimic": "A coupled joint that follows another with a multiplier and an offset, such "
                   "as the second finger of a parallel gripper.",
    "inertial": "Mass, centre of mass and inertia of a link.",
    "geometry.mesh.visual": "A visual mesh.",
    "geometry.mesh.collision": "A collision mesh.",
    "material": "A colour or texture of a visual.",
    "frame.tcp": "A named tool centre point frame.",
    "kinematic.closed_loop": "A closed kinematic chain: a link with two parents.",
}
