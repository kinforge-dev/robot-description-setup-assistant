"""The result of rdsa-ci check (rdsa.ci-report/1) and its JUnit, Markdown and annotation forms."""
from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

Outcome = Literal["pass", "new_failures", "incomplete", "invalid_config",
                  "infrastructure_error"]
EXIT_CODES: dict[str, int] = {"pass": 0, "new_failures": 1, "invalid_config": 2,
                              "incomplete": 3, "infrastructure_error": 70}
Kind = Literal["finding", "change", "unrun", "config", "infrastructure"]


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Item(Model):
    kind: Kind
    model: str | None = None
    id: str | None = Field(default=None, description="dx_ finding id, or the change's entity")
    code: str
    severity: str = "error"
    message: str
    file: str | None = Field(default=None, description="Relative to the repository")
    entity: str | None = None
    detail: Any = None
    next_action: str | None = None


class ModelResult(Model):
    name: str
    entry: str
    doctor_status: str | None = None
    input_digest: str = ""
    diff_status: str | None = Field(default=None, description="equivalent, changed or "
                                    "unknown against the baseline; None if not compared")
    new_failures: tuple[Item, ...] = ()
    accepted_debt: tuple[Item, ...] = ()
    resolved_debt: tuple[Item, ...] = ()
    unrun_required: tuple[Item, ...] = ()
    changes: tuple[Item, ...] = Field(default=(), description="Mechanical changes against the "
                                      "baseline, failures or not by the policy")
    notices: tuple[Item, ...] = ()
    profiles: dict[str, str] = Field(default_factory=dict, description="Profile -> status, or "
                                     "reused when the baseline's pass applies to these bytes")


class CiReport(Model):
    schema_version: Literal["rdsa.ci-report/1"] = "rdsa.ci-report/1"
    outcome: Outcome
    exit_code: int
    summary: str
    mode: Literal["untrusted", "trusted"]
    policy_source: str = Field(description="Where policy and baseline were read: git:<rev> or "
                               "working-tree")
    policy_sha256: str = ""
    baseline_update: Literal["none", "proposed", "applied"] = Field(
        default="none", description="proposed: the change edits the baseline, which is not "
        "trusted until reviewed; applied: a trusted run took the edited baseline")
    models: tuple[ModelResult, ...] = ()
    errors: tuple[Item, ...] = Field(default=(), description="Invalid configuration and "
                                     "infrastructure errors")
    run: dict[str, Any] = Field(default_factory=dict, description="Run metadata: time, CI "
                                "provider, commit. Everything else is the same for the same "
                                "inputs, locally and in CI")


def normalized(report: CiReport) -> dict[str, Any]:
    """The report without its run metadata, to compare a local and a CI run."""
    data = report.model_dump(mode="json")
    data.pop("run")
    return data


def _all(report: CiReport) -> list[tuple[str, Item]]:
    out = [("error", item) for item in report.errors]
    for model in report.models:
        out += [("new", i) for i in model.new_failures]
        out += [("unrun", i) for i in model.unrun_required]
        out += [("debt", i) for i in model.accepted_debt]
        out += [("change", i) for i in model.changes if i not in model.new_failures]
    return out


def junit(report: CiReport) -> str:
    """One test suite per model, one test case per check, a failure per new failure."""
    suites = ET.Element("testsuites", name="rdsa-ci", tests="0", failures="0", errors="0")
    total = failures = errors = 0
    if report.errors:
        suite = ET.SubElement(suites, "testsuite", name="configuration")
        for item in report.errors:
            case = ET.SubElement(suite, "testcase", classname="rdsa-ci", name=item.code)
            ET.SubElement(case, "error", message=item.message, type=item.code).text = \
                json.dumps(item.model_dump(mode="json"), indent=2)
            total, errors = total + 1, errors + 1
        suite.set("tests", str(len(report.errors)))
        suite.set("errors", str(len(report.errors)))
    for model in report.models:
        suite = ET.SubElement(suites, "testsuite", name=model.name)
        cases = [("doctor", [i for i in model.new_failures if i.kind == "finding"]),
                 ("baseline", [i for i in model.new_failures if i.kind == "change"]),
                 ("required checks", model.unrun_required)]
        count = fail = 0
        for name, items in cases:
            case = ET.SubElement(suite, "testcase", classname=f"rdsa-ci.{model.name}",
                                 name=name)
            count += 1
            for item in items:
                node = ET.SubElement(case, "failure", message=f"{item.code}: {item.message}",
                                     type=item.code)
                node.text = json.dumps(item.model_dump(mode="json"), indent=2)
            if items:
                fail += 1
        for item in model.accepted_debt:
            out = ET.SubElement(suite, "system-out")
            out.text = f"accepted debt {item.code} {item.id}: {item.detail}"
        suite.set("tests", str(count))
        suite.set("failures", str(fail))
        total, failures = total + count, failures + fail
    suites.set("tests", str(total))
    suites.set("failures", str(failures))
    suites.set("errors", str(errors))
    ET.indent(suites)
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(suites, "unicode") + "\n"


LABEL = {"pass": "PASS", "new_failures": "FAIL", "incomplete": "INCOMPLETE",
         "invalid_config": "INVALID CONFIGURATION", "infrastructure_error": "INFRASTRUCTURE ERROR"}


def _row(item: Item) -> str:
    where = " ".join(f"`{x}`" for x in (item.entity, item.file) if x)
    text = item.message.replace("|", "\\|")
    return f"| `{item.code}` | {where} | {text} | {item.next_action or ''} |"


def markdown(report: CiReport) -> str:
    """The job summary: outcome, then per model what fails, what is known and what did not run."""
    lines = [f"## Robot regression checks: {LABEL[report.outcome]}", "", report.summary, "",
             f"Mode `{report.mode}`, policy and baseline from `{report.policy_source}`."]
    if report.baseline_update == "proposed":
        lines += ["", "**This change edits the baseline.** The edit is not used until it is "
                      "reviewed and merged; the checks ran against the trusted baseline."]
    for item in report.errors:
        lines += ["", f"**{item.code}**: {item.message}" +
                  (f" {item.next_action}" if item.next_action else "")]
    for model in report.models:
        lines += ["", f"### {model.name}: Doctor {model.doctor_status}, "
                      f"baseline {model.diff_status or 'not compared'}"]
        for title, items in (("New failures", model.new_failures),
                             ("Required checks not run", model.unrun_required),
                             ("Mechanical changes (not failing under this policy)",
                              tuple(i for i in model.changes if i not in model.new_failures)),
                             ("Accepted baseline debt", model.accepted_debt),
                             ("Debt that is gone (remove it from the baseline)",
                              model.resolved_debt)):
            if items:
                lines += ["", f"**{title}**", "", "| Code | Where | What | Next |",
                          "|---|---|---|---|", *(_row(i) for i in items)]
        if model.profiles:
            lines += ["", "Profiles: " + ", ".join(f"{k} {v}" for k, v in
                                                    sorted(model.profiles.items()))]
    return "\n".join(lines) + "\n"


def _escape(text: str) -> str:
    return text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def workflow_commands(report: CiReport, style: str) -> list[str]:
    """GitHub workflow commands for each new failure and unrun required check."""
    if style != "github":
        return []
    out = []
    for kind, item in _all(report):
        if kind not in ("error", "new", "unrun"):
            continue
        level = "error" if kind != "unrun" else "warning"
        title = f"{item.model or 'rdsa-ci'} {item.code}"
        params = ",".join([*([f"file={item.file}"] if item.file else []),
                           f"title={_escape(title).replace(',', '%2C')}"])
        text = item.message + (f" {item.next_action}" if item.next_action else "")
        out.append(f"::{level} {params}::{_escape(text)}")
    return out
