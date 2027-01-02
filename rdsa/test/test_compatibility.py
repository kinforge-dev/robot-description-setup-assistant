"""Target compatibility in one place (#470): what each target can be written from, the one
preflight that capabilities, check_export, a recipe's dry run and export_model share, and the
operator's permission for each verification level. Needs no ROS."""
from __future__ import annotations

from dataclasses import replace

import pytest
from local_fixtures import single_expand
from rdsa.contracts.diagnostics import Check, Diagnostic, DiagnosticError
from rdsa.mcp import server
from rdsa.mcp.tools import TOOLS, Context
from rdsa.resolve import read_urdf
from rdsa.service import Service, mixed
from rdsa.targets import (
    ANY_SOURCE,
    SOURCE_KINDS,
    Probe,
    Registry,
    Verifier,
)
from rdsa.targets.builtin import default_registry
from test_authored import ZERO, added, local, spec
from test_authored import setup as setup
from test_local import cell, folders, imported  # noqa: F401 (fixture)
from test_targets import MIMIC, sketch

# What each target is written from, as service/mixed.py listed it before #470: a model with a
# part of the user's own only to a target that copies every mesh (LOCAL_TARGETS), a model of
# authored components only also to a package of their xacro source (AUTHORED_TARGETS). A new
# target must be added here, so its choice is made on purpose.
EVERY = {"catalog", "imported", "authored", "mixed"}
PACKAGE = {"catalog", "authored"}
EXPECTED = {
    "gltf_scene": EVERY, "mjcf": EVERY, "sdf": EVERY, "urdf_bundle": EVERY,
    "usd_stage": EVERY, "webots_proto": EVERY, "isaac_sim_usd": EVERY, "isaac_lab_cfg": EVERY,
    "moveit_config": PACKAGE, "ros2_control_mock": PACKAGE, "ros2_description": PACKAGE,
    "urdf": {"catalog"}, "xacro": {"catalog"},
}
CASES = [(target, kind) for target in sorted(EXPECTED) for kind in SOURCE_KINDS]


def call(context, name, **arguments):
    return server.call(context, TOOLS[name], arguments)


@pytest.fixture
def context(parts_catalog, folders):  # noqa: F811
    found = Context(load_catalog=lambda: parts_catalog, registry=default_registry(),
                    inputs=folders[0], outputs=folders[1])
    service = Service(parts_catalog, expand=single_expand, expand_fresh=single_expand,
                      targets=default_registry(), installed=lambda _p: None)
    found._service = service
    service.local, service.local_file = found.local_part, found.local.by_address
    yield found
    found.local.close()


def test_the_table_names_every_registered_target():
    assert sorted(EXPECTED) == default_registry().ids()


@pytest.mark.parametrize(("target", "kind"), CASES)
def test_each_target_declares_its_sources(target, kind):
    registry = default_registry()
    refused = registry.source_check(target, kind)
    assert (not refused) == (kind in EXPECTED[target])
    if refused:
        assert refused[0].code == "TARGET_LOCAL_PARTS"
        assert refused[0].expected == sorted(t for t, kinds in EXPECTED.items() if kind in kinds)
    found = next(t for t in registry.capabilities() if t["id"] == target)
    assert set(found["sources"]) == EXPECTED[target]


def test_no_service_list_names_targets():
    assert not hasattr(mixed, "LOCAL_TARGETS") and not hasattr(mixed, "AUTHORED_TARGETS")
    assert not hasattr(mixed, "target_allowed")


def test_a_new_target_is_catalog_only_until_it_says_otherwise():
    registry = Registry()
    registry.register(sketch())
    assert registry.source_check("sketch", "catalog") == ()
    for kind in ("imported", "authored", "mixed"):
        assert registry.source_check("sketch", kind)[0].code == "TARGET_LOCAL_PARTS"
    copies = Registry()
    copies.register(replace(sketch(), sources=ANY_SOURCE))
    assert all(copies.source_check("sketch", k) == () for k in SOURCE_KINDS)
    # A predicate: support that depends on the source, with no target name anywhere else.
    some = Registry()
    some.register(replace(sketch(), sources=lambda kind: kind != "mixed"))
    assert [k for k in SOURCE_KINDS if not some.source_check("sketch", k)] == \
        ["catalog", "imported", "authored"]
    with pytest.raises(DiagnosticError):
        registry.source_check("sketch", "elsewhere")


# The four sources, from real specs ------------------------------------------------------------

def test_catalog_imported_and_mixed_specs(context):
    service = context.service()
    arm, tool = imported(context)
    pedestal = {"id": "pedestal", "source": {"kind": "catalog", "part": "pedestal_large"},
                "transform": ZERO}
    catalog = service.spec(spec(pedestal))
    alone = service.spec(spec(local("arm", arm)))
    assert mixed.source_kind(service, catalog) == "catalog"
    assert mixed.source_kind(service, alone) == "imported"
    assert mixed.source_kind(service, service.spec(cell(arm, tool))) == "mixed"


def test_authored_specs(setup):
    _workspace, _context, service, _inputs = setup
    arm, tool = added(setup)
    authored = service.spec(spec(local("arm", arm), local("tool", tool, "arm")))
    assert mixed.source_kind(service, authored) == "authored"
    on_pedestal = service.spec(spec(
        {"id": "pedestal", "source": {"kind": "catalog", "part": "pedestal_large"},
         "transform": ZERO}, local("arm", arm, "pedestal")))
    assert mixed.source_kind(service, on_pedestal) == "mixed"
    # A draft component of a recipe stands in for a handle and is not looked up.
    stand_in = service.spec(spec(local("arm", "draft:arm")))
    assert mixed.source_kind(service, stand_in, frozenset({"draft:arm"})) == "authored"


# check_export, the dry run and export_model agree ---------------------------------------------

@pytest.mark.parametrize("target", sorted(EXPECTED))
def test_check_export_and_export_model_agree_on_a_mixed_model(context, target):
    arm, tool = imported(context)
    resolved = call(context, "resolve_assembly", spec=cell(arm, tool))
    assert resolved.status == "ok", resolved.diagnostics
    before = sorted(p.name for p in context.outputs.iterdir())
    checked = call(context, "check_export", model=resolved.result.handle, target=target)
    assert checked.status == "ok", checked.diagnostics
    assert checked.result.source == "mixed"
    assert sorted(p.name for p in context.outputs.iterdir()) == before  # nothing written
    if "mixed" not in EXPECTED[target]:
        assert not checked.result.exportable
        assert checked.result.blocked[0]["code"] == "TARGET_LOCAL_PARTS"
        exported = call(context, "export_model", model=resolved.result.handle, target=target)
        assert exported.status == "blocked"
        assert [d.code for d in exported.diagnostics] == \
            [d["code"] for d in checked.result.blocked]
    elif target == "urdf_bundle":
        assert checked.result.exportable, checked.result.blocked
        exported = call(context, "export_model", model=resolved.result.handle, target=target)
        assert exported.status == "ok", exported.diagnostics


def test_authored_components_export_as_a_package(setup):
    _workspace, context, _service, _inputs = setup
    arm, tool = added(setup)
    resolved = call(context, "resolve_assembly",
                    spec=spec(local("arm", arm), local("tool", tool, "arm")))
    assert resolved.status == "ok", resolved.diagnostics
    package = call(context, "check_export", model=resolved.result.handle,
                   target="ros2_description")
    assert (package.result.source, package.result.exportable) == ("authored", True)
    plain = call(context, "check_export", model=resolved.result.handle, target="urdf")
    assert plain.result.blocked[0]["code"] == "TARGET_LOCAL_PARTS"


# The preflight: features, strict mode, runtimes and the operator's permission -----------------

def registry_with(verifier=None, probe=None) -> Registry:
    registry = Registry()
    registry.register(sketch(verifier=verifier, probe=probe))
    return registry


def levels() -> Verifier:
    return Verifier(levels={"generated": ("files",), "build": ("files", "build")},
                    verify=lambda _p, _l, _o: [Check(id="files", status="pass")],
                    probe=lambda level: Probe(available=level == "generated", missing=() if
                                              level == "generated" else (Diagnostic(
                                                  code="RUNTIME_COLCON_UNAVAILABLE",
                                                  category="environment",
                                                  message="no colcon"),)))


def test_compatibility_matches_the_preflight_and_keeps_its_parts_apart():
    registry = registry_with()
    model = read_urdf(MIMIC)
    found = registry.compatibility(model, "sketch", options={"scael": 1})
    pre = registry.preflight(model, "sketch")
    assert found.preflight() == pre
    assert [d.code for d in found.blocked] == ["TARGET_OPTIONS_INVALID",
                                               "TARGET_APPROXIMATION_NEEDS_CONSENT"]
    assert found.approximations and not found.unsupported and not found.source_refused
    assert found.export is None and found.verify is None  # not probed unless asked
    allowed = registry.compatibility(model, "sketch", allow=("joint.mimic",))
    assert allowed.exportable and allowed.allowed == ("joint.mimic",)
    unknown = registry.compatibility(model, "sketch", options={})
    assert unknown.features_checked
    # Without a model the features are not known yet, and that is said.
    assert not registry.compatibility(None, "sketch").features_checked


def test_strict_mode_and_unknown_features_are_kept():
    registry = Registry()
    registry.register(sketch(support={"joint.mimic": "unsupported"}))
    model = read_urdf(MIMIC)
    strict = registry.compatibility(model, "sketch")
    assert [d.code for d in strict.unsupported] == ["TARGET_FEATURE_UNSUPPORTED"]
    loose = registry.compatibility(model, "sketch", strict=False)
    assert loose.exportable
    kinds = {loss.feature: loss.kind for loss in loose.losses}
    assert kinds["joint.mimic"] == "unsupported"
    assert kinds["joint.prismatic"] == "unchecked"  # the target says nothing: never preserved


def test_a_missing_runtime_or_a_refused_level_does_not_hide_the_export():
    registry = registry_with(verifier=levels())
    model = read_urdf(MIMIC)

    def operator(level: str) -> None:
        if level == "build":
            raise DiagnosticError([Diagnostic(code="OPERATION_EXECUTION_DISABLED",
                                              category="policy", message="not here")])

    found = registry.compatibility(model, "sketch", allow=("joint.mimic",), probe=True,
                                   authorize=operator)
    assert found.exportable and found.export is not None and found.export.available
    state = {r.level: (r.available, r.permitted) for r in found.verify or ()}
    assert state == {"generated": (True, True), "build": (False, False)}
    build = next(r for r in found.verify or () if r.level == "build")
    assert build.missing[0].code == "RUNTIME_COLCON_UNAVAILABLE"
    assert build.refused[0].code == "OPERATION_EXECUTION_DISABLED"
    # No policy given: nothing is permitted, rather than everything.
    unknown = registry.compatibility(model, "sketch", probe=True)
    assert not any(r.permitted for r in unknown.verify or ())


def test_a_broken_export_probe_is_a_missing_runtime():
    def broken() -> Probe:
        raise RuntimeError("no library")

    found = registry_with(probe=broken).compatibility(None, "sketch", probe=True)
    assert found.exportable and found.export is not None and not found.export.available
    assert found.export.missing[0].code == "RUNTIME_PROBE_FAILED"
    assert found.next_actions


def test_check_export_cannot_grant_a_level(context):
    arm, tool = imported(context)
    resolved = call(context, "resolve_assembly", spec=cell(arm, tool))
    checked = call(context, "check_export", model=resolved.result.handle, target="urdf_bundle")
    state = {r.level: r.permitted for r in checked.result.verify}
    assert state["static"] is True
    asked = call(context, "check_export", model=resolved.result.handle, target="urdf_bundle",
                 allow_network=True)
    assert asked.status != "ok"  # no such argument: the operator's flags grant levels
