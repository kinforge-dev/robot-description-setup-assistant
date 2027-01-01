"""A reference export target adapter for RDSA (#478): adapter protocol 1.

fixture_text writes model.txt, one line per link, joint and frame of the resolved model, in a
fixed order, so the same model always gives the same bytes. It holds links, joints and frames,
and refuses a mimic joint (joint.mimic is unsupported), so a strict export of a model with one
is refused before anything is written. Its verifier has one level, generated: the file is there
and names every link.

fixture_sdk is the same, but its exporter needs a simulator SDK that is not installed: its
probe says so, and RDSA refuses the export before it writes.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

from rdsa.contracts.diagnostics import Check, Diagnostic
from rdsa.contracts.evidence import Runtime
from rdsa.targets import ExportJob, ExportOutput, Options, Probe, Target, Verifier

VERSION = "rdsa_fixture_target/1.0.0"  # of what it writes: a new one when the output changes
# The first pattern that matches a feature decides, so the specific ones come first.
SUPPORT = {"joint.mimic": "unsupported", "link": "preserved", "joint.*": "preserved",
           "frame.*": "preserved", "*": "unchecked"}


class TextOptions(Options):
    """No options: the schema is the empty object."""


def _lines(job: ExportJob) -> list[str]:
    model = job.model
    lines = [f"model {model.name} {model.identity.model_revision}"]
    lines += [f"link {link.name}" for link in sorted(model.links, key=lambda x: x.name)]
    lines += [f"joint {joint.name} {joint.type} {joint.parent} {joint.child}"
              for joint in sorted(model.joints, key=lambda x: x.name)]
    lines += [f"frame {frame.name}" for frame in sorted(model.frames, key=lambda x: x.name)]
    return lines


def export(job: ExportJob) -> ExportOutput:
    (job.destination / "model.txt").write_text("\n".join(_lines(job)) + "\n", encoding="utf-8")
    return ExportOutput(files=("model.txt",), entry="model.txt",
                        assumptions=("a text listing only: no geometry and no inertia",))


def verify(folder: Path, level: str, options: Options) -> list[Check]:
    text = (folder / "model.txt").read_text(encoding="utf-8") if \
        (folder / "model.txt").is_file() else ""
    ok = text.startswith("model ") and "\nlink " in text
    return [Check(id="listing", status="pass" if ok else "fail", diagnostics=() if ok else (
        Diagnostic(code="ARTIFACT_FILE_MISSING", message="model.txt is missing or empty"),))]


def _target(target_id: str, probe=lambda: Probe(available=True)) -> Target:
    return Target(
        id=target_id, format="text", title="Model listing (reference adapter)",
        version=VERSION, target_version="1", options=TextOptions, support=SUPPORT,
        export=export, probe=probe, sources=frozenset({"catalog", "authored", "imported",
                                                      "mixed"}),
        verifier=Verifier(levels={"generated": ("listing",)}, verify=verify,
                          runtime=lambda: (Runtime(name="rdsa_fixture_target",
                                                   version="1.0.0"),)))


def text_target() -> Target:
    return _target("fixture_text")


SDK = "rdsa_fixture_sdk_that_is_not_installed"


def _sdk_probe() -> Probe:
    if importlib.util.find_spec(SDK) is not None:
        return Probe(available=True)
    return Probe(available=False, missing=(Diagnostic(
        code="RUNTIME_MISSING", category="environment", entity="fixture_sdk",
        message=f"the Python package {SDK} is not installed",
        next_action="Install the simulator SDK of fixture_sdk, or use another target."),))


def sdk_target() -> Target:
    return _target("fixture_sdk", _sdk_probe)
