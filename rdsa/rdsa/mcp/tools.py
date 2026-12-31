"""The MCP tools of RDSA, without the MCP SDK: the names of rdsa.operations (#467).

Every operation lives in rdsa.operations now, and every interface calls it there. This module
keeps the names that callers imported from here before, as the same objects, and loads every
operation in the order of the tool list.

Every tool answers with the same envelope: a ``status``, a one-line ``summary``, the
``diagnostics`` and the tool's own ``result``:

- ``ok``: done; ``result`` holds the answer.
- ``needs_input``: the request is ambiguous; ``needs`` names the one field to give next and why.
  Not a failure: nothing was refused.
- ``blocked``: the request is understood and refused, such as a gripper too weak for the
  workpiece; the diagnostics say why and what to do. No artifact was made.
- ``error``: the arguments are wrong, a runtime is missing or RDSA broke.

A tool that does not exist or a request that is not MCP is a protocol error, which the SDK
answers; the envelope is for everything a well-formed call can lead to.
"""
from __future__ import annotations

import logging

# Names this module imported before #467, which callers may still take from here.
from rdsa.applications.pick_place import Screen  # noqa: F401
from rdsa.applications.pose_study import Box, PoseStudy, Settings  # noqa: F401
from rdsa.cancel import run_with_stop, stop_requested  # noqa: F401  (re-exported)
from rdsa.contracts.diagnostics import Diagnostic, DiagnosticError  # noqa: F401
from rdsa.contracts.evidence import VerificationReport  # noqa: F401
from rdsa.contracts.scene import SceneReport  # noqa: F401
from rdsa.doctor import DoctorInput, DoctorReport  # noqa: F401
from rdsa.guidance.model import Entry, Page  # noqa: F401
from rdsa.inspection.report import InspectionReport  # noqa: F401
from rdsa.operations import (  # noqa: F401  (re-exported: their home before #467)
    OPERATIONS,
    SUMMARY,
    VERSION,
    Envelope,
    Model,
    Needs,
    Operation,
    Status,
    T,
    call,
    failure,
    register,
    short,
)
from rdsa.operations.applications import (  # noqa: F401
    SceneInput,
    ScreenInput,
    StudyInput,
    compose_scene,
    screen_pick_place,
    study_pick_place,
)
from rdsa.operations.artifacts import (  # noqa: F401
    _incomplete,
    _offline_ready,
    _pins_of,
    artifact_of,
    export_model,
    resolve_assembly,
    verify_artifact,
)
from rdsa.operations.capabilities import (  # noqa: F401
    Capabilities,
    CapabilitiesInput,
    CatalogState,
    ExecutionState,
    RosState,
    WorkspaceState,
    _short_target,
    _target_runtimes,
    _works_here,
    get_capabilities,
)
from rdsa.operations.catalog import (  # noqa: F401
    describe_part,
    search_parts,
)
from rdsa.operations.components import (  # noqa: F401
    ComponentList,
    ComponentOut,
    ComponentSearch,
    ExplainInput,
    ExplainOut,
    LockInput,
    LockOut,
    UpdateInput,
    WorkcellInput,
    _component_registry,
    _lock_out,
    _workcell,
    explain_component,
    lock_components,
    search_components,
    update_component,
)
from rdsa.operations.doctor import (  # noqa: F401
    diagnose_description,
)
from rdsa.operations.guidance import (  # noqa: F401
    GuidanceGet,
    GuidanceSearch,
    _guidance,
    get_guidance,
    search_guidance,
)
from rdsa.operations.inspection import (  # noqa: F401
    InspectInput,
    inspect_description,
)
from rdsa.operations.local import (  # noqa: F401
    Disposed,
    DisposeInput,
    FrameOut,
    ImportOut,
    ListLocalInput,
    LocalList,
    LocalPartOut,
    PlanOut,
    _import_input,
    _part_out,
    _repair_models,
    apply_repair,
    dispose_local_part,
    import_part,
    list_local_parts,
    plan_repair,
)
from rdsa.operations.offline import (  # noqa: F401
    PreflightInput,
    PreflightItem,
    PreflightOut,
    preflight_offline,
)
from rdsa.operations.policy import (  # noqa: F401
    DisclosureState,
    PolicyInput,
    RevokeInput,
    get_disclosure_policy,
    revoke_disclosure,
)
from rdsa.operations.preview import (  # noqa: F401
    _preview_tool,
    read_preview,
    render_preview,
)
from rdsa.operations.readiness import (  # noqa: F401
    ReadinessInput,
    readiness_matrix,
)
from rdsa.operations.session import (  # noqa: F401  (re-exported: their home before #467)
    HANDLE_TTL_S,
    Config,
    Context,
    Session,
    _names_catalog,
    _quiet,
    load_catalog,
    with_payload,
)
from rdsa.readiness.matrix import Matrix  # noqa: F401
from rdsa.service.artifacts import ArtifactOut, ExportInput, VerifyInput  # noqa: F401
from rdsa.service.resolved import ResolveInput, Summary  # noqa: F401
from rdsa.service.resolved import summary as summarize  # noqa: F401

log = logging.getLogger("rdsa.mcp")
SERVER = "rdsa"
Tool = Operation  # the old name of the descriptor
TOOLS: dict[str, Operation] = OPERATIONS  # the same registry

# Every operation, in the order of the tool list: the imports above load most of them, in the
# order of their names; load() adds the rest and puts the registry in the order of the list.
from rdsa.operations.everything import load as _load  # noqa: E402

_load()
