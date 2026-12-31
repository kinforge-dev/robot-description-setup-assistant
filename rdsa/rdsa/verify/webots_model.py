"""Verify an experimental Webots PROTO export in a fresh, headless Webots (#262).

The export folder is copied to a scratch folder, and a check world beside it opens the PROTO by
its relative EXTERNPROTO path: nothing of this computer's Webots projects is used. The world
holds the PROTO twice: as delivered (which must open without an error, as a Robot), and its body
as a plain node, its fields bound to their defaults, which the probe measures. Webots answers a
lookup inside a PROTO (getFromProtoDef) by searching all of it: three minutes for the 30 links
of the acceptance arm, against milliseconds for the same nodes outside a PROTO. Webots runs
under xvfb-run, in fast mode without rendering, in its own process group with a time limit.
A probe robot in the check world, whose controller is webots_runner.py, reads the robot under
test and moves its joints; the robot under test has no controller.

Levels:
- ``files``: ``wb_files``: webots.json, the PROTO and the world are there, and every mesh URL
  of the PROTO is a file inside the folder;
- ``load``: and ``wb_load`` (Webots opens the world with no error, and skips no node),
  ``wb_inventory`` (every Solid, joint and frame of webots.json is in the loaded robot; each
  joint's axis, anchor and limits and each Solid's mass are those the reference URDF gives,
  worked out here from the URDF, not from webots.json) and ``wb_scale`` (rays cast by a distance
  sensor at the collision geometry Webots uses, against the distances worked out here from the
  reference URDF and the mesh files);
- ``kinematics``: and ``wb_poses``: the world pose of every Solid and frame against the
  reference URDF over the joint vectors of #252 (rdsa.verify.parity);
- ``simulation``: and ``wb_simulation``: with gravity, the passive robot hangs for 250 steps;
  the root and the static links stay where they are, the state stays finite.

A mimic joint that the export made independent is a named limitation (MIMIC_NOT_SUPPORTED):
Webots does not couple joints. Without Webots every check is not_run, never a pass.
"""
from __future__ import annotations

import json
import math
import os
import re
import shutil
import signal
import subprocess
import tempfile
from pathlib import Path

from rdsa.contracts.diagnostics import Check, Diagnostic
from rdsa.contracts.evidence import Runtime
from rdsa.export.kinematics import Pose, quaternion

from .gazebo_model import _key, _vectors, digest

LEVELS: dict[str, tuple[str, ...]] = {
    "files": ("wb_files",),
    "load": ("wb_files", "wb_load", "wb_inventory", "wb_scale"),
    "kinematics": ("wb_files", "wb_load", "wb_inventory", "wb_scale", "wb_poses"),
    "simulation": ("wb_files", "wb_load", "wb_inventory", "wb_scale", "wb_poses",
                   "wb_simulation"),
}
RUNNER = Path(__file__).with_name("webots_runner.py")
TIMEOUT_S = 180.0
SETTLE_STEPS = 250
RAY_M = 1e-3  # distances of the rays: float32 in ODE, a wrong scale is off by far more
RANGE_M = 10.0  # of the probe's distance sensor
CLEAR_M = 0.25  # how far outside a body's box each ray starts
AXIS = 1e-9
MASS = 1e-9
HOME = Path("/usr/local/webots")
XVFB = Path("/usr/bin/xvfb-run")
URL = re.compile(r'url\s*\[\s*"([^"]*)"')
EXTERN = re.compile(r'EXTERNPROTO\s+"([^"]+)"')
# Lines Webots prints on any headless computer, which say nothing of the model.
QUIET = ("not recommended to run Webots as root", "added missing Viewpoint",
         "sound engine", "System below the minimal requirements", "USER or USERNAME",
         "GPU", "OpenGL", "rendering system",
         # The probe sets joints beyond their limits on purpose (the mirrored values of
         # #252) and gravity pulls a motor a hair past its limit: Webots says so each time.
         "requested position")


def home() -> Path | None:
    """Webots' folder: RDSA_WEBOTS_HOME, else /usr/local/webots of the Debian package. Only
    files are looked at: a probe starts no program."""
    wanted = os.environ.get("RDSA_WEBOTS_HOME")
    folder = Path(wanted) if wanted else HOME
    return folder if (folder / "webots").is_file() else None


def version() -> str | None:
    folder = home()
    try:
        return (folder / "resources" / "version.txt").read_text().strip() if folder else None
    except OSError:
        return None


def runtime() -> tuple[Runtime, ...]:
    return (Runtime(name="webots", version=version(),
                    detail="headless under xvfb-run, fast mode, no rendering"),)


def missing() -> list[Diagnostic]:
    problems = []
    if home() is None:
        problems.append(Diagnostic(
            code="RUNTIME_MISSING", entity="webots", category="environment",
            message="Webots is not installed here",
            next_action="Install webots_2025a_amd64.deb from github.com/cyberbotics/webots "
                        "releases, or set RDSA_WEBOTS_HOME"))
    if not XVFB.is_file() and not os.environ.get("DISPLAY"):
        problems.append(Diagnostic(
            code="RUNTIME_MISSING", entity="xvfb-run", category="environment",
            message="Webots needs a display, and there is neither one nor xvfb-run",
            next_action="apt-get install xvfb"))
    return problems


def folder_of(path: Path) -> Path:
    if (path / "webots.json").is_file():
        return path
    found = [c for c in path.iterdir() if (c / "webots.json").is_file()] if path.is_dir() \
        else []
    return found[0] if len(found) == 1 else path


# Files ---------------------------------------------------------------------------------------


def check_files(folder: Path) -> Check:
    manifest_file = folder / "webots.json"
    if not manifest_file.is_file():
        return Check(id="wb_files", status="fail", diagnostics=(Diagnostic(
            code="ARTIFACT_NOT_FOUND", entity=folder.name, category="artifact",
            message="no webots.json here", next_action="Give the folder of the export."),))
    manifest = json.loads(manifest_file.read_text())
    problems: list[Diagnostic] = []
    proto, world = folder / manifest["proto"], folder / manifest["world"]
    for path in (proto, world):
        if not path.is_file():
            problems.append(Diagnostic(code="ARTIFACT_NOT_FOUND", category="artifact",
                                       entity=path.relative_to(folder).as_posix(),
                                       message=f"{path.name} is missing",
                                       next_action="Export the model again."))
    if problems:
        return Check(id="wb_files", status="fail", diagnostics=tuple(problems))
    for named in EXTERN.findall(world.read_text(encoding="utf-8")):
        if (world.parent / named).resolve() != proto.resolve():
            problems.append(Diagnostic(code="WORLD_PROTO_MISMATCH", category="artifact",
                                       entity=manifest["world"], observed=named,
                                       message=f"the world opens {named}, not the PROTO"))
    urls = URL.findall(proto.read_text(encoding="utf-8"))
    inside = folder.resolve()
    for url in urls:
        if "://" in url or url.startswith("/"):
            problems.append(Diagnostic(
                code="ASSET_PATH_NOT_RELATIVE", category="artifact", entity=url,
                message=f"the PROTO names {url}, which is not a file beside it",
                next_action="Write mesh URLs relative to the PROTO."))
            continue
        target = (proto.parent / url).resolve()
        if inside not in target.parents:
            problems.append(Diagnostic(code="ASSET_OUTSIDE_ARTIFACT", category="artifact",
                                       entity=url, message=f"{url} is outside the export"))
        elif not target.is_file():
            problems.append(Diagnostic(
                code="MESH_MISSING", category="artifact", entity=url,
                message=f"the PROTO names {url}, which is not in the export",
                next_action="Export the model again, or put the file back."))
    return Check(id="wb_files", status="fail" if problems else "pass", summary=(
        f"{len(urls)} mesh URLs, each a file inside the export; the world opens the PROTO"
        if not problems else f"{len(problems)} problems with the files of the export"),
        diagnostics=tuple(problems))


# What the reference says ---------------------------------------------------------------------


def _bodies(urdf: str, folder: Path, manifest: dict):
    """Each collision geometry at zero, in the root frame: (link, kind, data, transform)."""
    from rdsa.export.simtree import mul, of_origin, tree
    from rdsa.resolve import read_urdf

    model = read_urdf(urdf)
    world = tree(model).world_at()
    meshes = {m["source"]: m["file"] for m in manifest.get("meshes", []) if "scale" not in m}
    found: list[tuple] = []
    for link in model.links:
        for geometry in link.geometry:
            if geometry.role != "collision" or geometry.shape == "none":
                continue
            placed = mul(world[link.name], of_origin(geometry.origin))
            if geometry.shape == "mesh":
                from rdsa.export import meshload

                relative = (geometry.uri or "").removeprefix("file://")
                file = meshes.get(relative, relative)
                mesh = meshload.load(folder, file)
                scale = geometry.scale or (1.0, 1.0, 1.0)
                triangles = [[tuple(part.points[i][k] * scale[k] for k in range(3))
                              for i in face] for part in mesh.parts for face in part.faces]
                found.append((link.name, "mesh", triangles, placed))
            else:
                found.append((link.name, geometry.shape, geometry.size, placed))
    return found


def _apply(transform, point):
    r, p = transform
    return tuple(sum(r[i][k] * point[k] for k in range(3)) + p[i] for i in range(3))


def _into(transform, origin, direction):
    """A ray in the frame of transform."""
    r, p = transform
    o = [origin[i] - p[i] for i in range(3)]
    return ([sum(r[k][i] * o[k] for k in range(3)) for i in range(3)],
            [sum(r[k][i] * direction[k] for k in range(3)) for i in range(3)])


def _hit_mesh(numpy, triangles, origin, direction) -> float:
    """The nearest hit of a ray on triangles, either side (Moller-Trumbore)."""
    t = numpy.asarray(triangles, dtype=float)
    o, d = numpy.asarray(origin, dtype=float), numpy.asarray(direction, dtype=float)
    e1, e2 = t[:, 1] - t[:, 0], t[:, 2] - t[:, 0]
    p = numpy.cross(d, e2)
    det = numpy.einsum("ij,ij->i", e1, p)
    ok = numpy.abs(det) > 1e-15
    inv = numpy.where(ok, 1.0 / numpy.where(ok, det, 1.0), 0.0)
    s = o - t[:, 0]
    u = numpy.einsum("ij,ij->i", s, p) * inv
    q = numpy.cross(s, e1)
    v = (q @ d) * inv
    dist = numpy.einsum("ij,ij->i", e2, q) * inv
    hit = ok & (u >= 0) & (v >= 0) & (u + v <= 1) & (dist > 1e-9)
    return float(dist[hit].min()) if hit.any() else math.inf


def _hit_box(half, o, d) -> float:
    low, high = -math.inf, math.inf
    for i in range(3):
        if abs(d[i]) < 1e-15:
            if abs(o[i]) > half[i]:
                return math.inf
            continue
        a, b = (-half[i] - o[i]) / d[i], (half[i] - o[i]) / d[i]
        low, high = max(low, min(a, b)), min(high, max(a, b))
    if high < max(low, 0.0):
        return math.inf
    return low if low > 1e-9 else (high if high > 1e-9 else math.inf)


def _hit_sphere(radius, o, d, center=(0.0, 0.0, 0.0)) -> float:
    oc = [o[i] - center[i] for i in range(3)]
    b = sum(oc[i] * d[i] for i in range(3))
    c = sum(v * v for v in oc) - radius * radius
    disc = b * b - c
    if disc < 0:
        return math.inf
    for t in (-b - math.sqrt(disc), -b + math.sqrt(disc)):
        if t > 1e-9:
            return t
    return math.inf


def _hit_cylinder(radius, half, o, d) -> float:
    best = math.inf
    a = d[0] ** 2 + d[1] ** 2
    if a > 1e-15:
        b = o[0] * d[0] + o[1] * d[1]
        c = o[0] ** 2 + o[1] ** 2 - radius ** 2
        disc = b * b - a * c
        if disc >= 0:
            for t in ((-b - math.sqrt(disc)) / a, (-b + math.sqrt(disc)) / a):
                if t > 1e-9 and abs(o[2] + t * d[2]) <= half:
                    best = min(best, t)
    if abs(d[2]) > 1e-15:
        for z in (-half, half):
            t = (z - o[2]) / d[2]
            x, y = o[0] + t * d[0], o[1] + t * d[1]
            if t > 1e-9 and x * x + y * y <= radius * radius:
                best = min(best, t)
    return best


def _hit(numpy, body, origin, direction) -> float:
    _link, kind, data, transform = body
    o, d = _into(transform, origin, direction)
    if kind == "mesh":
        return _hit_mesh(numpy, data, o, d)
    if kind == "box":
        return _hit_box([v / 2 for v in data["size"]], o, d)
    if kind == "sphere":
        return _hit_sphere(data["radius"][0], o, d)
    if kind == "cylinder":
        return _hit_cylinder(data["radius"][0], data["length"][0] / 2, o, d)
    if kind == "capsule":
        r, h = data["radius"][0], data["length"][0] / 2
        return min(_hit_cylinder(r, h, o, d), _hit_sphere(r, o, d, (0, 0, h)),
                   _hit_sphere(r, o, d, (0, 0, -h)))
    return math.inf


def _box_of(body) -> tuple[list[float], list[float]]:
    _link, kind, data, transform = body
    if kind == "mesh":
        points = [_apply(transform, c) for triangle in data for c in triangle]
    else:
        if kind == "box":
            h = [v / 2 for v in data["size"]]
        elif kind == "sphere":
            h = [data["radius"][0]] * 3
        else:
            r = data["radius"][0]
            z = data["length"][0] / 2 + (r if kind == "capsule" else 0.0)
            h = [r, r, z]
        points = [_apply(transform, (x, y, z)) for x in (-h[0], h[0]) for y in (-h[1], h[1])
                  for z in (-h[2], h[2])]
    return ([min(p[i] for p in points) for i in range(3)],
            [max(p[i] for p in points) for i in range(3)])


def expected_rays(urdf: str, folder: Path, manifest: dict) -> list[dict] | None:
    """Six rays at each link with collision geometry, from outside its box towards its
    centre, with the distance worked out here; None without numpy and the mesh reader."""
    from rdsa.contracts.diagnostics import DiagnosticError

    try:
        import numpy
        bodies = _bodies(urdf, folder, manifest)
    except (ImportError, DiagnosticError):  # no mesh reader, or a mesh wb_files names
        return None
    by_link: dict[str, tuple[list[float], list[float]]] = {}
    for body in bodies:
        low, high = _box_of(body)
        if body[0] in by_link:
            a, b = by_link[body[0]]
            low = [min(a[i], low[i]) for i in range(3)]
            high = [max(b[i], high[i]) for i in range(3)]
        by_link[body[0]] = (low, high)
    rays = []
    for link, (low, high) in sorted(by_link.items()):
        center = [(low[i] + high[i]) / 2 for i in range(3)]
        for axis in range(3):
            for sign in (1.0, -1.0):
                origin = list(center)
                origin[axis] = (high[axis] if sign > 0 else low[axis]) + sign * CLEAR_M
                direction = [0.0, 0.0, 0.0]
                direction[axis] = -sign
                # A ray that starts inside another body is not measured: ODE and this
                # calculation need not agree on hits from inside.
                if any(all(b[0][i] - 1e-3 <= origin[i] <= b[1][i] + 1e-3 for i in range(3))
                       for other, b in by_link.items() if other != link):
                    continue
                best, struck = math.inf, None
                for body in bodies:
                    t = _hit(numpy, body, origin, direction)
                    if t < best:
                        best, struck = t, body[0]
                rays.append({"link": link, "origin": origin, "direction": direction,
                             "expected": min(best, RANGE_M),
                             "struck": struck if best < RANGE_M else None})
    return rays


# The run -------------------------------------------------------------------------------------


FAR = 100.0  # m along y: where the PROTO instance stands, out of the way of the rays
BOUND = {"translation": None, "rotation": None, "name": '"rdsa_under_test"',
         "controller": '"<none>"', "controllerArgs": "[]", "supervisor": "FALSE",
         "selfCollision": "FALSE"}


def inline(proto_text: str, prefix: str) -> str:
    """The body of the PROTO as a plain node, its fields bound to their defaults and its mesh
    URLs made relative to the check world. Webots answers getFromProtoDef by searching the
    whole PROTO, minutes for a 30-link arm, so the probe reads this copy, by getFromDef."""
    header = proto_text.index("]\n{")
    body = proto_text[header + 3:proto_text.rindex("}")]
    lines = []
    for line in body.splitlines():
        found = re.match(r"\s*(\w+) IS (\w+)\s*$", line)
        if found:
            value = BOUND.get(found.group(2))
            if value is not None:
                lines.append(f"{line[:line.index(found.group(1))]}{found.group(1)} {value}")
            continue
        lines.append(URL.sub(lambda m: f'url [ "{prefix}{m.group(1)}"', line))
    return "\n".join(lines).strip()


def _world(manifest: dict, name: str, proto_text: str) -> str:
    proto = manifest["proto_name"]
    return "\n".join([
        "#VRML_SIM R2025a utf8",
        f'EXTERNPROTO "../../{name}/{manifest["proto"]}"',
        "DEF RDSA_WORLD_INFO WorldInfo { basicTimeStep 2 gravity 0 }",
        "Viewpoint { position -3 0 1.2 }",
        # The PROTO as delivered, which Webots must open without an error, and its body as a
        # plain node at the origin, which the probe measures.
        f"DEF RDSA_PROTO {proto} {{ translation 0 {FAR:g} 0 }}",
        inline(proto_text, f"../../{name}/{Path(manifest['proto']).parent.as_posix()}/"
               ).replace(f"DEF {manifest['robot_def']} Robot",
                         "DEF RDSA_UNDER_TEST Robot", 1),
        'Robot { name "rdsa_probe" controller "rdsa_probe" supervisor TRUE '
        "translation 0 0 -50 children [ DistanceSensor { name \"rdsa_ray\" type \"generic\" "
        f"numberOfRays 1 aperture 0 lookupTable [ 0 0 0, {RANGE_M:g} {RANGE_M:g} 0 ] }} ] }}",
    ]) + "\n"


def run(folder: Path, manifest: dict, vectors: list[dict], rays: list[dict],
        timeout_s: float = TIMEOUT_S, settle_steps: int = SETTLE_STEPS
        ) -> tuple[dict | None, str, str]:
    """Run Webots on a copy of folder: (result or None, log, what went wrong)."""
    where = home()
    if where is None:
        return None, "", "Webots is not installed"
    name = manifest["name"]
    with tempfile.TemporaryDirectory(prefix="rdsa-webots-") as scratch:
        root = Path(scratch)
        shutil.copytree(folder, root / name)
        check = root / "check"
        (check / "worlds").mkdir(parents=True)
        (check / "controllers" / "rdsa_probe").mkdir(parents=True)
        shutil.copyfile(RUNNER, check / "controllers" / "rdsa_probe" / "rdsa_probe.py")
        world = check / "worlds" / "rdsa_check.wbt"
        world.write_text(_world(manifest, name, (folder / manifest["proto"]).read_text(
            encoding="utf-8")), encoding="utf-8")
        (root / "home").mkdir()
        out = root / "result.json"
        request = {"robot": "RDSA_UNDER_TEST", "proto": "RDSA_PROTO",
                   "robot_def": manifest["robot_def"],
                   "links": {n: e["def"] for n, e in manifest["links"].items()},
                   "joints": {n: e["def"] for n, e in manifest["joints"].items()
                              if e.get("def")},
                   "frames": {n: e["def"] for n, e in manifest["frames"].items()},
                   "vectors": vectors, "rays": [{k: r[k] for k in ("origin", "direction")}
                                                for r in rays],
                   "settle_steps": settle_steps, "out": str(out)}
        (root / "request.json").write_text(json.dumps(request))
        # A clean environment: no project of this computer, no ROS overlay.
        env = {"PATH": "/usr/bin:/bin", "HOME": str(root / "home"), "USER": "rdsa",
               "LANG": "C.UTF-8", "RDSA_WEBOTS_REQUEST": str(root / "request.json"),
               "TMPDIR": scratch}
        command = [str(where / "webots"), "--batch", "--mode=fast", "--no-rendering",
                   "--stdout", "--stderr", "--minimize", str(world)]
        if XVFB.is_file():
            command = [str(XVFB), "-a", "-s", "-screen 0 1024x768x24"] + command
        elif os.environ.get("DISPLAY"):
            env["DISPLAY"] = os.environ["DISPLAY"]
        process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                   env=env, cwd=scratch, start_new_session=True, text=True)
        try:
            log, _ = process.communicate(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            log, _ = process.communicate()
            return None, log or "", f"Webots did not finish in {timeout_s:g} s"
        log = (log or "").replace(scratch, "<scratch>")
        if not out.is_file():
            return None, log, f"Webots stopped with exit code {process.returncode}"
        return json.loads(out.read_text()), log, ""


# Checks --------------------------------------------------------------------------------------


def _load_check(result: dict | None, log: str, problem: str) -> Check:
    if result is None:
        tail = "\n".join(log.strip().splitlines()[-15:])
        return Check(id="wb_load", status="fail", diagnostics=(Diagnostic(
            code="WEBOTS_RUN_FAILED", category="environment" if "installed" in problem
            else "artifact", entity="webots", message=problem, observed=tail[-2000:],
            next_action="Read the log of the run."),))
    problems: list[Diagnostic] = []
    if result.get("error"):
        problems.append(Diagnostic(code="WEBOTS_RUN_FAILED", category="artifact",
                                   entity="webots", message=result["error"][-400:]))
    for line in log.splitlines():
        text = line.strip()
        if not text.startswith(("ERROR", "WARNING")) or any(q in text for q in QUIET):
            continue
        lowered = text.lower()
        if "mesh" in lowered or "url" in lowered or "file" in lowered:
            code = "MESH_NOT_LOADED"
        elif "skipped" in lowered or "cannot" in lowered or text.startswith("ERROR"):
            code = "WEBOTS_NODE_REFUSED"
        else:
            problems.append(Diagnostic(code="WEBOTS_WARNING", severity="warning",
                                       category="artifact", entity="webots",
                                       message=text[:400]))
            continue
        problems.append(Diagnostic(code=code, category="artifact", entity="webots",
                                   message=text[:400],
                                   next_action="Webots did not use part of the PROTO: read "
                                               "the line and the PROTO."))
    failed = [p for p in problems if p.severity != "warning"]
    return Check(id="wb_load", status="fail" if failed else "pass", summary=(
        f"Webots {result.get('version') or version() or ''} opened the PROTO headless"
        + (f" with {len(problems)} warnings" if problems and not failed else "")
        if not failed else f"{len(failed)} problems loading the PROTO"),
        diagnostics=tuple(problems[:50]))


def _close(a, b, tolerance: float) -> bool:
    return a is not None and b is not None and len(a) == len(b) and all(
        abs(x - y) <= tolerance for x, y in zip(a, b, strict=True))


def _inventory_check(result: dict, manifest: dict, reference) -> Check:
    from rdsa.export.simtree import of_origin, tree

    found = result.get("inventory", {})
    links, joints, frames = found.get("links", {}), found.get("joints", {}), found.get(
        "frames", {})
    problems: list[Diagnostic] = []
    instance = found.get("proto") or {}
    if instance.get("type") != manifest["proto_name"] or instance.get("base") != "Robot":
        problems.append(Diagnostic(
            code="PROTO_NOT_LOADED", category="artifact", entity=manifest["proto_name"],
            observed=instance or None,
            message=f"Webots did not make a Robot of the PROTO {manifest['proto_name']}",
            next_action="Read the log of the run: the PROTO did not open."))
    shape = tree(reference) if reference is not None else None
    by_link = shape.links if shape is not None else {}
    for link, entry in manifest["links"].items():
        have = links.get(link)
        if have is None:
            problems.append(Diagnostic(code="LINK_MISSING", category="artifact", entity=link,
                                       message=f"{link} ({entry.get('def')}) is not in the "
                                               "loaded robot"))
            continue
        source = by_link.get(link)
        physics = have.get("physics")
        if source is None or entry["static"]:
            continue
        if source.inertial is not None and physics is None:
            problems.append(Diagnostic(
                code="INERTIAL_MISSING", category="artifact", entity=link,
                expected=source.inertial.mass_kg, unit="kg",
                message=f"{link} can move but has no Physics in Webots",
                next_action="Export the model again: the inertial was dropped."))
        elif source.inertial is not None and abs(
                (physics.get("mass") or 0.0) - source.inertial.mass_kg) > MASS * max(
                1.0, source.inertial.mass_kg):
            problems.append(Diagnostic(
                code="INERTIAL_MISMATCH", category="artifact", entity=link,
                expected=source.inertial.mass_kg, observed=physics.get("mass"), unit="kg",
                message=f"{link} weighs {physics.get('mass')} kg in Webots, "
                        f"{source.inertial.mass_kg} kg in the URDF"))
    mimics = []
    for name, entry in manifest["joints"].items():
        if not entry.get("webots"):
            continue
        have = joints.get(name)
        if have is None:
            problems.append(Diagnostic(code="JOINT_MISSING", category="artifact", entity=name,
                                       message=f"{name} is not in the loaded robot"))
            continue
        if have["type"] != entry["webots"]:
            problems.append(Diagnostic(code="JOINT_TYPE_MISMATCH", category="artifact",
                                       entity=name, expected=entry["webots"],
                                       observed=have["type"],
                                       message=f"{name} is a {have['type']}"))
        joint = shape.parent_joint.get(entry["child"]) if shape is not None else None
        if joint is not None:
            # The axis and anchor in the parent's frame, from the URDF itself.
            r, p = of_origin(joint.origin)
            axis = joint.axis or (1.0, 0.0, 0.0)
            norm = math.sqrt(sum(v * v for v in axis))
            want = [sum(r[i][k] * axis[k] / norm for k in range(3)) for i in range(3)]
            have_axis = have.get("axis")
            if have_axis is not None:
                n = math.sqrt(sum(v * v for v in have_axis)) or 1.0
                have_axis = [v / n for v in have_axis]
            if not _close(have_axis, want, AXIS * 1e3):
                problems.append(Diagnostic(
                    code="JOINT_AXIS_MISMATCH", category="artifact", entity=name,
                    expected=want, observed=have.get("axis"),
                    message=f"{name} turns about {have.get('axis')} in Webots, about "
                            f"{[round(v, 9) for v in want]} of its parent in the URDF"))
            if entry["webots"] == "HingeJoint" and not _close(have.get("anchor"), list(p),
                                                               1e-9):
                problems.append(Diagnostic(
                    code="JOINT_ANCHOR_MISMATCH", category="artifact", entity=name,
                    expected=list(p), observed=have.get("anchor"),
                    message=f"{name} turns about a point at {have.get('anchor')}, not at the "
                            f"joint origin {list(p)}"))
            motor = have.get("motor") or {}
            limit = joint.limit
            if joint.type != "continuous" and limit is not None and limit.lower is not None \
                    and limit.upper is not None and not _close(
                        [motor.get("min"), motor.get("max")], [limit.lower, limit.upper],
                        1e-9):
                problems.append(Diagnostic(
                    code="JOINT_LIMIT_MISMATCH", category="artifact", entity=name,
                    expected=[limit.lower, limit.upper],
                    observed=[motor.get("min"), motor.get("max")],
                    message=f"the motor of {name} is limited to "
                            f"[{motor.get('min')}, {motor.get('max')}]"))
            if joint.mimic is not None:
                mimics.append(name)
    for name in manifest.get("frames", {}):
        if not frames.get(name):
            problems.append(Diagnostic(code="FRAME_MISSING", category="artifact", entity=name,
                                       message=f"the frame {name} is not in the loaded robot",
                                       next_action="Keep the TCP frame in the PROTO."))
    for name in mimics:
        problems.append(Diagnostic(
            code="MIMIC_NOT_SUPPORTED", severity="warning", category="artifact", entity=name,
            message=f"{name} follows a joint in the URDF; in Webots it is an independent joint "
                    "with its own motor, so nothing holds the coupling",
            next_action="A controller must command both joints; this is a limitation of the "
                        "target, recorded as a loss."))
    failed = [p for p in problems if p.severity != "warning"]
    static = [n for n, e in manifest["links"].items() if e["static"]]
    poses = sum(1 for e in manifest["links"].values() if e["kind"] == "pose")
    moving = sum(1 for e in manifest["joints"].values() if e.get("webots"))
    return Check(id="wb_inventory", status="fail" if failed else "pass", summary=(
        f"{len(links) - poses} Solids ({len(static)} static with the root) and {poses} links "
        f"as Poses in their bodies, {moving} joints, "
        f"{len(frames)} frames; mount: the Robot node, fixed"
        + (f"; {len(mimics)} mimic joints made independent" if mimics else "")),
        diagnostics=tuple(problems[:50]))


def _scale_check(result: dict, rays: list[dict] | None) -> Check:
    if rays is None:
        return Check(id="wb_scale", status="not_run", summary=(
            "numpy or the mesh reader (trimesh, pycollada) is not installed, so no distance "
            "was worked out to compare with"))
    measured = result.get("rays", [])
    problems = []
    largest, informative = 0.0, 0
    for want, have in zip(rays, measured, strict=False):
        distance = have.get("distance")
        if distance is None or not math.isfinite(distance):
            continue
        off = abs(distance - want["expected"])
        if want["expected"] < RANGE_M:
            informative += 1
        largest = max(largest, off)
        if off > RAY_M:
            short = distance < want["expected"]
            problems.append(Diagnostic(
                code="GEOMETRY_SCALE_MISMATCH" if off > 0.05 * max(
                    1e-3, abs(want["expected"])) or want["expected"] >= RANGE_M or
                distance >= RANGE_M else "COLLISION_BOUNDS_MISMATCH",
                category="artifact", entity=want.get("struck") or want["link"], unit="m",
                expected=round(want["expected"], 6), observed=round(distance, 6),
                path=f"ray at {want['link']} along {want['direction']}",
                message=f"a ray towards {want['link']} hits collision geometry at "
                        f"{distance:.6f} m in Webots, {want['expected']:.6f} m from the URDF: "
                        f"the geometry is {'larger' if short else 'smaller'} or moved",
                next_action="Check the scale and the origin of the collision geometry."))
    if len(measured) < len(rays):
        problems.append(Diagnostic(code="RAYS_NOT_MEASURED", category="artifact",
                                   entity="webots", expected=len(rays), observed=len(measured),
                                   message="Webots measured fewer rays than were asked for"))
    return Check(id="wb_scale", status="fail" if problems else "pass", summary=(
        f"{len(measured)} rays at the collision geometry ({informative} hits), largest "
        f"difference {largest:.2e} m against the reference URDF and the mesh files"),
        diagnostics=tuple(problems[:50]))


def _pose_of(values: list[float]) -> Pose:
    m = ((values[3], values[4], values[5]), (values[6], values[7], values[8]),
         (values[9], values[10], values[11]))
    return Pose(tuple(values[:3]), quaternion(m))  # type: ignore[arg-type]


def pose_function(result: dict):
    """values -> {link or frame: Pose}, from the rows Webots gave for the requested vectors."""
    rows = result.get("kinematics", {}).get("rows", [])

    def poses(values: dict[str, float]) -> dict[str, Pose]:
        key = _key(values)
        row = next((r for r in rows if _key(r.get("values", {})) == key), None)
        if row is None:
            raise LookupError("Webots was not run at these joint values")
        return {name: _pose_of(pose) for name, pose in row["poses"].items()
                if pose is not None}

    return poses


DETACHED_M = 1e-3  # joints of ODE give a little under gravity; a body that falls goes far


def _in_frame(parent: list[float] | None, child: list[float] | None) -> list[float] | None:
    """The origin of child in the frame of parent, both as the runner gives poses."""
    if parent is None or child is None:
        return None
    d = [child[i] - parent[i] for i in range(3)]
    r = [parent[3:6], parent[6:9], parent[9:12]]
    return [sum(r[k][i] * d[k] for k in range(3)) for i in range(3)]


def _simulation_check(result: dict, manifest: dict) -> Check:
    sim = result.get("simulation")
    if not sim:
        return Check(id="wb_simulation", status="fail", diagnostics=(Diagnostic(
            code="WEBOTS_RUN_FAILED", category="artifact", entity="webots",
            message="Webots gave no simulation result"),))
    problems = []
    if not sim["finite"]:
        problems.append(Diagnostic(code="SIMULATION_NOT_FINITE", category="artifact",
                                   message="the state of the robot is not finite",
                                   next_action="Check the inertials."))
    static = [n for n, e in manifest["links"].items() if e["static"]]
    moved_root = 0.0
    for link in static:
        a, b = sim["start"].get(link), sim["end"].get(link)
        if a and b:
            moved_root = max(moved_root, math.dist(a[:3], b[:3]))
    if moved_root > 1e-6:
        problems.append(Diagnostic(code="MOUNT_MOVED", category="artifact", unit="m",
                                   observed=moved_root, entity=", ".join(static),
                                   message=f"a static link moved {moved_root:.3g} m"))
    # A child of a fixed joint or a hinge keeps its origin where its parent holds it: a body
    # that drifts from there came loose (a Solid with Physics under one without is a body of
    # its own in Webots, and falls).
    for name, entry in manifest["joints"].items():
        if entry.get("webots") == "SliderJoint":
            continue
        parent = _in_frame(sim["start"].get(entry["parent"]), sim["start"].get(entry["child"]))
        after = _in_frame(sim["end"].get(entry["parent"]), sim["end"].get(entry["child"]))
        if parent is None or after is None:
            continue
        drift = math.dist(parent, after)
        if drift > DETACHED_M:
            problems.append(Diagnostic(
                code="LINK_DETACHED", category="artifact", entity=entry["child"], unit="m",
                observed=round(drift, 6), path=name,
                message=f"{entry['child']} moved {drift:.3g} m away from where {name} holds it "
                        f"on {entry['parent']}: Webots does not join them",
                next_action="A Solid with Physics must hang from a Solid with Physics, or "
                            "from a static one."))
    moved = 0.0
    for link, entry in manifest["links"].items():
        a, b = sim["start"].get(link), sim["end"].get(link)
        if not entry["static"] and a and b:
            moved = max(moved, math.dist(a[:3], b[:3]))
    return Check(id="wb_simulation", status="fail" if problems else "pass", summary=(
        f"{sim['steps']} steps of {sim['step_s']} s with gravity, no controller: the moving "
        f"links moved up to {moved:.3g} m, the static ones moved {moved_root:.2e} m. A "
        "numerical check only: nothing is calibrated."), diagnostics=tuple(problems))


def verify(path: Path, level: str = "kinematics", *, position_m: float | None = None,
           angle_rad: float | None = None, timeout_s: float = TIMEOUT_S,
           report: dict | None = None, extra_vectors: list[dict] | None = None) -> list[Check]:
    """The checks of a level. report, a dict, receives the digest, version, inventory, rays,
    pose rows and log of the run. extra_vectors, [{"label", "values"}], are run beside the
    vectors of #252, for a caller that compares Webots with poses of its own."""
    if level not in LEVELS:
        raise ValueError(f"a Webots export has the levels {', '.join(LEVELS)}")
    wanted = LEVELS[level]
    folder = folder_of(path)
    checks = [check_files(folder)]
    if checks[0].status == "fail" and not (folder / "webots.json").is_file():
        return checks
    manifest = json.loads((folder / "webots.json").read_text())
    if report is not None:
        report["digest"] = digest(folder)
    if len(wanted) == 1:
        return checks
    absent = missing()
    if absent:
        return checks + [Check(id=c, status="not_run", summary="Webots is not installed",
                               diagnostics=tuple(absent)) for c in wanted[1:]]
    reference_file = folder / (manifest.get("reference") or "")
    urdf = reference_file.read_text(encoding="utf-8") if manifest.get("reference") and \
        reference_file.is_file() else None
    from rdsa.resolve import read_urdf

    reference = read_urdf(urdf) if urdf else None
    vectors, requested = _vectors(urdf) if urdf else ([], [{"label": "zero", "values": {}}])
    requested += list(extra_vectors or [])
    rays = expected_rays(urdf, folder, manifest) if urdf else None
    # Webots does not couple joints: the probe commands each joint the export made independent
    # as its URDF mimic would (wb_inventory names the limitation).
    followers = {n: e["mimic_dropped"] for n, e in manifest["joints"].items()
                 if e.get("mimic_dropped")}
    commanded: list[dict] = []
    for vector in requested:
        values: dict = dict(vector["values"])  # type: ignore[arg-type]
        values |= {n: values.get(m["joint"], 0.0) * m["multiplier"] + m["offset"]
                   for n, m in followers.items()}
        commanded.append({"label": vector["label"], "values": values})
    result, log, problem = run(folder, manifest, commanded, rays or [], timeout_s=timeout_s,
                               settle_steps=SETTLE_STEPS if "wb_simulation" in wanted else 0)
    if result is not None:
        result["version"] = version()
        for row, asked in zip(result.get("kinematics", {}).get("rows", []), requested,
                              strict=False):
            row["values"] = asked["values"]
    if report is not None:
        report |= {"version": version(), "log": log[-20000:],
                   "inventory": (result or {}).get("inventory"),
                   "rays": [{**want, "measured": have.get("distance")} for want, have in
                            zip(rays or [], (result or {}).get("rays", []), strict=False)],
                   "simulation": (result or {}).get("simulation"), "result": result}
    loaded = _load_check(result, log, problem)
    checks.append(loaded)
    if result is None or not result.get("inventory", {}).get("links"):
        return checks + [Check(id=c, status="not_run", summary="Webots did not load the model")
                         for c in wanted if c not in ("wb_files", "wb_load")]
    checks.append(_inventory_check(result, manifest, reference))
    checks.append(_scale_check(result, rays))
    if "wb_poses" in wanted:
        if urdf is None:
            checks.append(Check(id="wb_poses", status="fail", diagnostics=(Diagnostic(
                code="REFERENCE_MISSING", category="artifact", entity="reference",
                message="the reference URDF is not in the export"),)))
        else:
            from .parity import compare_runtime

            parity = compare_runtime(urdf, "webots", pose_function(result), vectors=vectors,
                                     position_m=position_m, angle_rad=angle_rad,
                                     check_id="wb_poses")
            check = parity.check
            if followers:
                check = check.model_copy(update={"summary": (check.summary or "") + (
                    f"; {len(followers)} mimic joints commanded by the probe, not by Webots")})
            checks.append(check)
            if report is not None:
                report["parity"] = parity.as_dict()
    if "wb_simulation" in wanted:
        checks.append(_simulation_check(result, manifest))
    return checks
