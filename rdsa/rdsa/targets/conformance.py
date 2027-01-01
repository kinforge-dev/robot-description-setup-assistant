"""The conformance suite for export target adapters (#478, docs/target-adapters.md).

    python -m rdsa.targets.conformance --target-plugin fixture_text fixture_text

checks one target, built-in or from an adapter, against the contract every target is held to,
with two small models of its own (an arm of two links, and the same with a mimic joint), in a
temporary output folder. It needs no catalog, no ROS and no network. Each check passes, fails,
or is not_run with the reason; the exit code is 0 only when none fails.

- metadata: the id, versions, options schema and feature support are well formed;
- probe: the probe answers; a target whose runtime is missing is refused before anything is
  published;
- refusal: a feature the target marks unsupported is refused in strict mode before writing;
- export: the output is an ExportOutput whose files are in its folder, published atomically;
- reproducible: the same model gives the same bytes and the same producer twice;
- cancellation and cleanup: a stop after the exporter ran publishes nothing, and no staging
  folder is left;
- verifier: each level answers checks with a known status.
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from rdsa.contracts.diagnostics import DiagnosticError

ARM = """<robot name="conformance_arm">
  <link name="base"><inertial><mass value="2"/><origin xyz="0 0 0.05"/>
    <inertia ixx="0.01" ixy="0" ixz="0" iyy="0.01" iyz="0" izz="0.01"/></inertial>
    <visual><geometry><box size="0.1 0.1 0.1"/></geometry></visual>
    <collision><geometry><box size="0.1 0.1 0.1"/></geometry></collision></link>
  <link name="link_1"><inertial><mass value="1"/><origin xyz="0 0 0.1"/>
    <inertia ixx="0.005" ixy="0" ixz="0" iyy="0.005" iyz="0" izz="0.001"/></inertial>
    <visual><geometry><cylinder radius="0.03" length="0.2"/></geometry></visual>
    <collision><geometry><cylinder radius="0.03" length="0.2"/></geometry></collision></link>
  <joint name="joint_1" type="revolute"><parent link="base"/><child link="link_1"/>
    <origin xyz="0 0 0.1"/><axis xyz="0 0 1"/>
    <limit lower="-3.14" upper="3.14" effort="10" velocity="2"/></joint>
  {extra}
</robot>
"""
MIMIC = """<link name="link_2"><inertial><mass value="0.5"/>
    <inertia ixx="0.001" ixy="0" ixz="0" iyy="0.001" iyz="0" izz="0.001"/></inertial></link>
  <joint name="joint_2" type="revolute"><parent link="link_1"/><child link="link_2"/>
    <origin xyz="0 0 0.2"/><axis xyz="0 0 1"/>
    <limit lower="-1" upper="1" effort="5" velocity="2"/><mimic joint="joint_1"/></joint>"""


class Outcome(BaseModel):
    id: str
    status: str  # pass, fail or not_run
    detail: str = ""


class Report(BaseModel):
    target: str
    status: str
    checks: list[Outcome]


def sample(mimic: bool = False) -> Any:
    from rdsa.resolve import read_urdf

    text = ARM.replace("{extra}", MIMIC if mimic else "")
    return read_urdf(text, name="conformance_arm", model_revision="conformance-1")


def _options_schema(target: Any) -> dict[str, Any]:
    return target.options.model_json_schema()


def run(registry: Any, target_id: str, workdir: Path | None = None) -> Report:
    """Every check of one target of registry."""
    from rdsa.contracts.evidence import producer
    from rdsa.service.artifacts import output_problems
    from rdsa.targets import SUPPORTS, ExportJob, Probe
    from rdsa.workspace.roots import Workspace
    from rdsa.workspace.staging import STAGING, publish_directory

    checks: list[Outcome] = []

    def add(check: str, ok: bool | None, detail: str = "") -> None:
        checks.append(Outcome(id=check, status="not_run" if ok is None else
                              "pass" if ok else "fail", detail=detail[:300]))

    try:
        target = registry.get(target_id)
    except DiagnosticError as error:
        return Report(target=target_id, status="fail", checks=[Outcome(
            id="registered", status="fail", detail=str(error))])
    problems = []
    if not target.version or not target.target_version or not target.title:
        problems.append("version, target_version and title must be given")
    bad = {k: v for k, v in target.support.items() if v not in SUPPORTS}
    if bad:
        problems.append(f"unknown support values {bad}")
    try:
        json.dumps(_options_schema(target))
        target.options.model_validate({})
    except Exception as error:  # an adapter's options must have defaults for every field
        problems.append(f"options: {type(error).__name__}: {error}")
    add("metadata", not problems, "; ".join(problems))

    try:
        probe = target.probe()
        ok = isinstance(probe, Probe)
        add("probe", ok, "" if ok else f"the probe answered {type(probe).__name__}")
    except Exception as error:
        probe = None
        add("probe", False, f"{type(error).__name__}: {error}")

    model = sample()
    with tempfile.TemporaryDirectory(prefix="rdsa-conformance-", dir=workdir) as scratch:
        root = Path(scratch)
        (root / "in").mkdir()
        (root / "out").mkdir()
        workspace = Workspace(root / "in", root / "out")
        options = registry.options(target_id, {})

        mimic = sample(mimic=True)
        refused = registry.preflight(mimic, target_id, strict=True)
        marked = target.support_of("joint.mimic")[0]
        if marked == "unsupported":
            add("refusal", not refused.ok and any(d.code == "TARGET_FEATURE_UNSUPPORTED"
                                                  for d in refused.blocked),
                "a mimic joint is refused in strict mode")
        else:
            add("refusal", None, f"joint.mimic is {marked}; nothing to refuse")

        def export_to(name: str) -> tuple[Any, Any]:
            holder: dict[str, Any] = {}

            def build(folder: Path) -> None:
                folder.mkdir()
                holder["output"] = target.export(ExportJob(model=model, options=options,
                                                           destination=folder))
                found = output_problems(target_id, holder["output"], folder)
                if found:
                    raise DiagnosticError(found)

            return publish_directory(workspace, name, build), holder["output"]

        if probe is not None and not probe.available:
            add("export", None, "the probe says the runtime is missing: "
                + "; ".join(d.message for d in probe.missing))
            add("reproducible", None, "not exported")
        else:
            try:
                first, output = export_to("first")
                second, _ = export_to("second")
                add("export", True, f"{len(output.files)} files, entry {output.entry}")
                made = [producer(target.id, target.target_version, target.version,
                                 options.model_dump(mode="json")) for _ in range(2)]
                add("reproducible", first.digest == second.digest and made[0] == made[1],
                    f"{first.digest} and {second.digest}")
            except DiagnosticError as error:
                needs = [d for d in error.diagnostics if d.code == "TARGET_SOURCE_MISSING"]
                add("export", None if needs else False, str(error) if not needs else
                    "the target writes from the service's source model, not the model alone; "
                    "its own tests export it")
                add("reproducible", None, "not exported")
            except Exception as error:
                add("export", False, f"{type(error).__name__}: {error}")
                add("reproducible", None, "not exported")

        stopped = False
        try:
            def cancelled(folder: Path) -> None:
                folder.mkdir()
                target.export(ExportJob(model=model, options=options, destination=folder))
                raise DiagnosticError([])  # as a stop after the exporter returned

            publish_directory(workspace, "cancelled", cancelled)
        except DiagnosticError:
            stopped = True
        except Exception:
            stopped = True  # a runtime that is not here: the export failed, nothing published
        staging = root / "out" / STAGING
        left = [p.name for p in staging.iterdir()] if staging.is_dir() else []
        add("cancellation", stopped and not (root / "out" / "cancelled").exists() and not left,
            f"left in staging: {left}" if left else "nothing published, staging empty")

        if target.verifier is None:
            add("verifier", None, "the target has no verifier")
        elif not (root / "out" / "first").exists():
            add("verifier", None, "not exported")
        else:
            statuses = set()
            try:
                for level in target.verifier.levels:
                    if not target.verifier.probe(level).available:
                        continue
                    found = target.verifier.verify(root / "out" / "first", level, options)
                    statuses |= {c.status for c in found}
                add("verifier", statuses <= {"pass", "fail", "unknown", "not_run"},
                    f"statuses {sorted(statuses)}")
            except Exception as error:
                add("verifier", False, f"{type(error).__name__}: {error}")
    status = "fail" if any(c.status == "fail" for c in checks) else "pass"
    return Report(target=target_id, status=status, checks=checks)


def main(argv: Sequence[str] | None = None) -> int:
    from rdsa.targets.builtin import default_registry

    parser = argparse.ArgumentParser(prog="python -m rdsa.targets.conformance",
                                     description="Check an export target against the target "
                                     "contract (docs/target-adapters.md).")
    parser.add_argument("target", nargs="+", help="target ids")
    parser.add_argument("--target-plugin", action="append", default=[], metavar="ID",
                        help="enable this adapter target first, as rdsa-mcp does")
    options = parser.parse_args(argv)
    registry = default_registry(plugins=options.target_plugin)
    reports = [run(registry, t) for t in options.target]
    adapters = [a.summary() for a in registry.adapters]
    print(json.dumps({"reports": [r.model_dump() for r in reports], "adapters": adapters},
                     indent=2))
    return 0 if all(r.status == "pass" for r in reports) else 1


if __name__ == "__main__":
    sys.exit(main())
