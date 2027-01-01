"""The files of a handover bundle: handover.json, index.html and bom.csv (#317).

The page is one file with its styles inline and no script, image or font from elsewhere, so it
opens offline and prints. Every name in it comes from the model or a report and is escaped as
text; every CSV cell that a spreadsheet would read as a formula is quoted.
"""
from __future__ import annotations

import csv
import io
import json
from html import escape
from pathlib import Path
from typing import Any

from rdsa.handover import PRIVATE, Handover

FILES = ("handover.json", "index.html", "bom.csv")
WORDS = {"pass": "PASS", "fail": "FAIL", "unknown": "UNKNOWN", "not_run": "NOT RUN"}

STYLE = """
body{font:14px/1.45 system-ui,-apple-system,"Segoe UI",sans-serif;margin:2rem auto;max-width:72rem;
padding:0 1rem;color:#1d232b;background:#fff}
h1{font-size:1.6rem;margin:0 0 .25rem}
h2{font-size:1.15rem;margin:2rem 0 .5rem;border-bottom:1px solid #d0d7de;padding-bottom:.25rem}
table{border-collapse:collapse;width:100%;margin:.5rem 0;font-variant-numeric:tabular-nums}
th,td{border:1px solid #d0d7de;padding:.25rem .45rem;text-align:left;vertical-align:top}
th{background:#f3f5f7}code,.mono{font-family:ui-monospace,Menlo,Consolas,monospace;font-size:.85em;
word-break:break-all}
.status{font-weight:700;padding:0 .35rem;border:2px solid;border-radius:3px;white-space:nowrap}
.fail{color:#a40e26;border-color:#a40e26}.unknown{color:#7d4e00;border-color:#7d4e00;
border-style:dashed}.not_run{color:#57606a;border-color:#57606a;border-style:dotted}
.pass{color:#116329;border-color:#116329}
.open{border:3px solid #a40e26;padding:.5rem 1rem;margin:1rem 0}.open li{font-weight:600}
.meta{color:#57606a}svg{max-width:100%;height:auto}svg text{font:12px system-ui,sans-serif}
@media print{body{margin:0;max-width:none;font-size:11px}h2{break-after:avoid}
thead{display:table-header-group}caption{break-after:avoid}tr,.open,svg{break-inside:avoid}.open{border-width:4px}a{color:inherit;text-decoration:none}}
"""


def _status(value: str) -> str:
    return f'<span class="status {escape(value)}">{WORDS.get(value, escape(value))}</span>'


def _num(value: Any, digits: int = 6) -> str:
    if value is None:
        return '<span class="meta">not given</span>'
    if isinstance(value, (list, tuple)):
        return "(" + ", ".join(_num(v, digits) for v in value) + ")"
    if isinstance(value, float):  # display only: the JSON keeps every digit
        return escape(f"{0.0 if abs(value) < 1e-12 else value:.{digits}g}")
    return escape(str(value))


def _table(head: list[str], rows: list[list[str]], caption: str) -> str:
    if not rows:
        return f'<p class="meta">{escape(caption)}: none.</p>'
    th = "".join(f'<th scope="col">{escape(h)}</th>' for h in head)
    body = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in row) + "</tr>" for row in rows)
    return (f"<table><caption class=\"meta\">{escape(caption)}</caption><thead><tr>{th}</tr>"
            f"</thead><tbody>{body}</tbody></table>")


def _tree(h: Handover) -> str:
    """The links as boxes and the joints between them, left to right by depth."""
    children: dict[str, list[Any]] = {}
    childs = set()
    for j in h.joints:
        children.setdefault(j.parent, []).append(j)
        childs.add(j.child)
    links = [m.link for m in h.masses]
    roots = [x for x in links if x not in childs] or links[:1]
    place: dict[str, tuple[int, int]] = {}
    row = 0

    def walk(link: str, depth: int, seen: set[str]) -> None:
        nonlocal row
        if link in seen:
            return
        seen.add(link)
        place[link] = (depth, row)
        kids = sorted(children.get(link, []), key=lambda j: j.child)
        if not kids:
            row += 1
        for j in kids:
            walk(j.child, depth + 1, seen)

    for r in roots:
        walk(r, 0, set())
    for link in links:  # not reached from a root: drawn apart
        if link not in place:
            place[link] = (0, row)
            row += 1
    w, hgt, dx, dy = 150, 26, 170, 56  # top to bottom by depth, side by side by branch
    width = max(row, 1) * dx + 20
    height = (max((d for d, _ in place.values()), default=0) + 1) * dy + 20
    parts = [f'<svg role="img" aria-labelledby="tree-title" width="{width}" height="{height}" '
             f'viewBox="0 0 {width} {height}" xmlns="http://www.w3.org/2000/svg">'
             '<title id="tree-title">Kinematic tree: each link, and the joint to its parent '
             '(the table below has the same)</title>']

    def box(link: str) -> tuple[float, float]:
        d, k = place[link]
        return 10 + k * dx, 10 + d * dy

    for j in h.joints:
        if j.parent in place and j.child in place:
            (px, py), (cx, cy) = box(j.parent), box(j.child)
            dash = "" if j.type != "fixed" else ' stroke-dasharray="4 3"'
            mid = py + hgt + 8  # an elbow: down, across, down to the child
            parts.append(f'<path d="M{px + w / 2} {py + hgt} V{mid} H{cx + w / 2} V{cy}" '
                         f'fill="none" stroke="#57606a"{dash}/><text x="{cx + w / 2 + 6}" '
                         f'y="{cy - 6}" fill="#57606a">{escape(j.type[0].upper())} '
                         f'{escape(j.name if len(j.name) <= 18 else j.name[:17] + "…")}</text>')
    for link in sorted(place):
        x, y = box(link)
        label = link if len(link) <= 22 else link[:21] + "…"
        parts.append(f'<rect x="{x}" y="{y}" width="{w}" height="{hgt}" rx="3" fill="#f3f5f7" '
                     f'stroke="#1d232b"/><text x="{x + 6}" y="{y + 17}">{escape(label)}</text>')
    parts.append("</svg>")
    return ('<figure>' + "".join(parts) + '<figcaption class="meta">Each line is a joint, with its '
            'type (R revolute, C continuous, P prismatic, F fixed, dashed) and name.</figcaption>'
            '</figure>')


def html(h: Handover) -> str:
    e = escape
    ident = h.identity
    sections = [
        f"<h1>{e(h.title)}</h1>",
        f'<p class="meta">Engineering handover of the model <strong>{e(h.model)}</strong>. '
        f"Overall verification: {_status(h.status)}. Mode: {e(h.mode)}. Bundle digest "
        f"<code>{e(h.digest)}</code>"
        + (f", generated {e(h.generated_at)}" if h.generated_at else "") + ".</p>",
        '<section class="open" aria-labelledby="open"><h2 id="open">Open items</h2>'
        + ("<ul>" + "".join(f"<li>{e(x)}</li>" for x in h.open_items) + "</ul>"
           if h.open_items else "<p>None.</p>") + "</section>",
        '<h2 id="revision">Revision</h2>' + _table(["Field", "Value"], [
            [e(k), f"<code>{e(str(v))}</code>" if v else '<span class="meta">not known</span>']
            for k, v in (("model revision", ident.model_revision),
                         ("recipe sha256", ident.recipe_sha256),
                         ("URDF sha256", ident.urdf_sha256),
                         ("assets sha256", ident.assets_sha256), ("resolver", ident.resolver))],
            "Identities of the approved revision"),
        '<h2 id="counts">Counts</h2>' + _table(["What", "Number"], [
            [e(k.replace("_", " ")), e(str(v))] for k, v in h.counts.items()], "Counts"),
    ]
    if h.engineering is not None:
        sections.append(_engineering(h))
    checks = [[_status(c.status) + ("" if c.applies else '<br><span class="meta">not '
                                    "applicable</span>"),
               f"<code>{e(c.check)}</code>", "yes" if c.required else "no",
               e(c.level), e(f"{c.target} {c.target_version}"), e(c.summary),
               e(c.first_problem or ""), e(", ".join(c.runtimes)), e(c.recorded_at or ""),
               f"<code>{e(c.artifact)}</code><br><span class=\"meta\">report "
               f"<code>{e(c.binding)}</code>{(' at ' + e(c.location)) if c.location else ''}"
               "</span>"] for c in h.checks]
    sections.append('<h2 id="checks">Checks</h2><p>Copied from the reports as they are: failed '
                    "first, then unknown, not run and passed.</p>" + _table(
                        ["Status", "Check", "Required", "Level", "Target", "Summary",
                         "First problem", "Runtimes", "Recorded", "Evidence"], checks,
                        "Every check of every report"))
    sections.append('<h2 id="targets">Targets</h2><p>"Declared" is what the target says it '
                    "does with these features before export. It is not a verification; "
                    "\"verified\" is the status of the reports of that target here.</p>"
                    + _table(["Target", "Declared", "Verified", "Approximations and losses",
                              "Blocked by"],
                             [[e(t.target), e(t.declared), _status(t.verified),
                               e("; ".join(t.losses)), e("; ".join(t.blocked))]
                              for t in h.targets], "Targets"))
    if h.doctor:
        d = h.doctor
        sections.append('<h2 id="doctor">Robot Doctor</h2>'
                        f"<p>{_status(str(d.get('status')))} {e(str(d.get('summary') or ''))}"
                        "</p>" + _table(["Group", "Status", "Errors", "Warnings"], [
                            [e(str(g["id"])), _status(str(g["status"])), e(str(g["errors"])),
                             e(str(g["warnings"]))] for g in d["groups"]], "Groups")
                        + _table(["Code", "Severity", "Entity", "Message", "Next action"], [
                            [f"<code>{e(str(f['code']))}</code>", e(str(f['severity'])),
                             e(str(f['entity'] or "")), e(str(f['message'])),
                             e(str(f['next_action'] or ""))] for f in d["findings"]],
                            "Findings"))
    if h.changes:
        c = h.changes
        sections.append('<h2 id="changes">Changes from the baseline</h2>'
                        f"<p>Status <strong>{e(c['status'])}</strong>"
                        f"{'' if c['complete'] else ', not everything could be compared'}. "
                        f"Baseline URDF <code>{e(str(c['baseline'].get('urdf_sha256')))}</code>."
                        "</p>" + _table(["Code", "Category", "Entity", "Field", "Change",
                                         "Message"], [
                            [f"<code>{e(x['code'])}</code>", e(x['category']), e(x['entity']),
                             e(x['field'] or ""), _num(x['delta']) + (f" {e(x['unit'])}"
                                                                      if x['unit'] else ""),
                             e(x['message'])] for x in c["changes"]], "Changes")
                        + _table(["Configuration", "Frame", "Status", "Distance (m)",
                                  "Turn (rad)", "Relative change (m)", "First differing joint"],
                                 [[e(p["configuration"]), e(p["frame"]), e(p["status"]),
                                   _num(p["distance_m"]), _num(p["angle_rad"]),
                                   _num(p["relative_delta_xyz_m"]) + (
                                       f" in {e(p['relative_to'])}" if p["relative_to"] else ""),
                                   e(p["attributed_to"] or "")] for p in c["poses"]],
                                 "Tool and frame poses"))
    sections.append('<h2 id="graph">Kinematic graph</h2>' + _tree(h))

    def joint_rows(rows: Any) -> list[list[str]]:
        return [[f"<code>{e(j.name)}</code>", e(j.type), e(j.parent), e(j.child),
                 _num(j.xyz_m), _num(j.rpy_rad), _num(j.axis),
                 f"{_num(j.lower)} to {_num(j.upper)} {e(j.unit)}" if j.type != "fixed" else "",
                 _num(j.effort), _num(j.velocity), e(j.mimic or ""),
                 e(j.provenance) + (f"<br><span class=\"meta\">{e(j.source)}</span>"
                                    if j.source else "")] for j in rows]

    head = ["Joint", "Type", "Parent", "Child", "xyz (m)", "rpy (rad)", "Axis", "Limits",
            "Effort (N m or N)", "Velocity (rad/s or m/s)", "Mimics", "Source"]
    sections.append('<h2 id="mounts">Mounting transforms</h2>'
                    + _table(head, joint_rows(h.mounts), "Fixed joints from the root or "
                             "between instances"))
    sections.append('<h2 id="joints">Joints and limits</h2>'
                    + _table(head, joint_rows(h.joints), "Every joint"))
    sections.append('<h2 id="masses">Masses</h2>' + _table(
        ["Link", "Mass (kg)", "Centre of mass (m)", "Inertia ixx ixy ixz iyy iyz izz (kg m²)",
         "Provenance", "Source"],
        [[e(m.link), _num(m.mass_kg), _num(m.com_m), _num(m.inertia_kg_m2),
          e(m.provenance + (f", {m.confidence}" if m.confidence else "")
            + (", the user's value" if m.user_value else "")), e(m.source or "")]
         for m in h.masses], "Mass properties as an exporter uses them"))
    sections.append('<h2 id="collision">Collision strategy</h2>' + _table(
        ["Link", "Collision shapes", "Visual shapes"],
        [[e(c.link), e(", ".join(c.collision)) or '<span class="status unknown">none</span>',
          e(str(c.visual))] for c in h.collision], "Collision and visual geometry per link"))
    sections.append('<h2 id="frames">Frames</h2>' + _table(
        ["Frame", "Link", "xyz (m), joints at zero", "rpy (rad)", "Provenance"],
        [[f"<code>{e(f.name)}</code>", e(f.link), _num(f.xyz_m), _num(f.rpy_rad),
          e(f.provenance)] for f in h.frames], "Named frames"))
    sections.append('<h2 id="sources">Sources and terms</h2>' + _table(
        ["Instance", "Part", "Kind", "Package", "Repository", "Commit", "License"],
        [[e(x.instance), e(x.part or ""), e(x.kind or ""), e(x.package or ""),
          e(x.repository or ""), f"<code>{e(x.commit or '')}</code>", e(x.license or "")]
         for x in h.sources], "Components") + _table(
        ["Address", "sha256", "Roles", "Links", "License"],
        [[f"<code>{e(a.address)}</code>", f"<code>{e(a.sha256 or 'not read')}</code>",
          e(", ".join(a.roles)), e(", ".join(a.links)), e(a.license or "")]
         for a in h.assets], "Assets" + (f" ({h.withheld_assets} withheld)"
                                         if h.withheld_assets else "")))
    sections.append('<h2 id="assumptions">Assumptions and unknowns</h2>' + _table(
        ["Code", "Entity", "Message", "Next action"],
        [[f"<code>{e(d.code)}</code>", e(d.entity or ""), e(d.message), e(d.next_action or "")]
         for d in h.assumptions], "What the model does not know or does not convert"))
    sections.append('<h2 id="reproduce">Reproduce</h2>' + (
        "<ol>" + "".join(f"<li><code>{e(x)}</code></li>" for x in h.reproduce) + "</ol>"
        if h.reproduce else '<p class="status not_run">No steps were given.</p>'))
    sections.append('<p class="meta">The same data is in <a href="handover.json">handover.json'
                    '</a>, and the parts list in <a href="bom.csv">bom.csv</a>.</p>')
    return ('<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            f"<title>{e(h.title)}: handover</title><style>{STYLE}</style></head><body>"
            + "\n".join(sections) + "</body></html>\n")


def _engineering(h: Handover) -> str:
    """The binding of #475: approval, workflow, artifacts, stages, findings, conventions."""
    e = escape
    g = h.engineering
    assert g is not None
    approvals = [[e(f"approval of {a.component or 'a component'}"),
                  f"<code>{e(a.id)}</code>" + (
                      f" revision {a.revision}" if a.revision else "") + (
                      "" if a.current is not False else
                      f' <span class="status fail">not current: {e(a.reason or "")}</span>')]
                 for a in g.approvals] or [["approval", '<span class="status not_run">none '
                                                        "recorded</span>"]]
    head = (f"<p>Engineering status {_status(g.status)}. {e(g.notice)}</p>"
            + _table(["Field", "Value"], [
                *approvals,
                ["workflow", e(f"{g.workflow.kind} {g.workflow.id}") if g.workflow else
                 '<span class="meta">not given</span>'],
                ["workflow plan", f"<code>{e(g.workflow.plan_sha256)}</code>"
                 if g.workflow and g.workflow.plan_sha256 else ""]], "What this handover is of"))
    artifacts = _table(["Target", "Artifact", "Files", "Producer", "Where"], [
        [e(m.target), f"<code>{e(m.artifact.digest)}</code>", e(str(m.artifact.files)),
         e(f"{m.producer.exporter} {m.producer.target_version}, options "
           f"{m.producer.options_sha256[:19]}…") if m.producer else
         '<span class="meta">not known: only bytes matched</span>', e(m.location or "")]
        for m in g.artifacts], "The exported artifacts; reports are kept outside them")
    stages = _table(["Stage", "Status", "Means", "Does not mean", "Why"], [
        [e(s.title), _status(s.status), e(s.means), e(s.not_claimed), e(s.reason)]
        for s in g.stages], "Stages, kept apart")
    findings = _table(["Where", "Code", "Joint or frame", "Sample", "Expected", "Measured",
                       "Deviation", "Tolerance", "Evidence"], [
        [e(f"{f.runtime or f.target}: {f.check}"), f"<code>{e(f.code)}</code>",
         e(f.entity or ""), e(f.sample or ""), _num(f.expected), _num(f.observed),
         _num(f.deviation) + (f" {e(f.unit)}" if f.unit and f.deviation is not None else ""),
         _num(f.tolerance), f'<a href="evidence/{e(f.report)}">{e(f.report)}</a>']
        for f in g.findings], "Every failed measured check")
    applies = _table(["Report", "Runtime or target", "Level", "Status", "Applies", "Why not"], [
        [f'<a href="evidence/{e(r.report)}">{e(r.report)}</a>', e(r.runtime or r.target or ""),
         e(r.level or ""), _status(r.status), "yes" if r.applies else
         '<span class="status fail">no</span>',
         e("; ".join(f"{d.code}: {d.message}" for d in r.why_not))] for r in g.evidence],
        "Which report applies to these artifacts")
    conventions = "".join(
        _table(["Field", "Value"], [
            ["oracle", f"<code>{e(str(c.get('oracle')))}</code>"],
            ["fixture", e(str(c.get("fixture")))],
            ["units", e("; ".join(f"{k}: {v}" for k, v in (c.get("units") or {}).items()))],
            ["root", e(f"{c.get('root')} in {c.get('root_frame')}")],
            ["tolerances", e("; ".join(f"{k}: {v['position_m']} m, {v['angle_rad']} rad"
                                       for k, v in (c.get("tolerance") or {}).items()))],
            ["coupled joints", e(", ".join(f"{j} follows {c['joints'][j]['follows']}"
                                           for j in c.get("coupled") or ()))],
            ["samples", e(f"{len(c.get('samples') or ())} vectors, asymmetric: "
                          + ", ".join(c.get("asymmetric") or ()))],
            ["frames", e(", ".join(f"{k} ({', '.join(f'{r} {n}' for r, n in v.items())})"
                                   for k, v in (c.get("frames") or {}).items()))]],
            "How the comparison was set up, fixed by the frozen oracle")
        for c in g.conventions)
    lists = _table(["Kind", "Item"], [
        *[["outstanding", e(x)] for x in g.outstanding],
        *[["approved loss", e(x)] for x in g.approved_losses],
        *[['<span class="status fail">loss not approved</span>', e(x)]
          for x in g.unapproved_losses]], "Outstanding facts and losses")
    return ('<h2 id="engineering">Engineering evidence</h2>' + head + artifacts + stages
            + findings + applies + conventions + lists)


def _cell(value: Any) -> str:
    text = "" if value is None else str(value)
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


def bom(h: Handover) -> str:
    """One row per component and per asset."""
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(["kind", "id", "part or roles", "package or links", "repository",
                     "commit or sha256", "license"])
    for s in h.sources:
        writer.writerow([_cell(x) for x in ("component", s.instance, s.part, s.package,
                                            s.repository, s.commit, s.license)])
    for a in h.assets:
        writer.writerow([_cell(x) for x in ("asset", a.address, " ".join(a.roles),
                                            " ".join(a.links), "", a.sha256, a.license)])
    if h.withheld_assets:
        writer.writerow(["asset", PRIVATE, "", "", "", "", f"{h.withheld_assets} withheld"])
    return out.getvalue()


def write(h: Handover, folder: Path, *, private: tuple[str, ...] = ()) -> list[Path]:
    """Write the bundle. In redacted mode, refuse if a private string is in any file."""
    texts = {"handover.json": json.dumps(h.model_dump(mode="json", by_alias=True), indent=2,
                                         ensure_ascii=False) + "\n",
             "index.html": html(h), "bom.csv": bom(h)}
    if h.mode == "redacted":
        for name, text in texts.items():
            leaked = [p for p in private if p and p in text]
            if leaked:
                raise ValueError(f"{name} would contain a private value; nothing was written")
    folder.mkdir(parents=True, exist_ok=True)
    written = []
    for name in FILES:
        path = folder / name
        path.write_text(texts[name], encoding="utf-8")
        written.append(path)
    return written
