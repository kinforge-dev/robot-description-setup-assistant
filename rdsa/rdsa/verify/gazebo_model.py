"""Verify a Gazebo model directory in a fresh, headless Gazebo Harmonic world (#254).

The directory is copied to a scratch folder that holds nothing else, and Gazebo finds it only
through GZ_SIM_RESOURCE_PATH as model://<name>: no ROS overlay, package path or developer folder
is in the environment of the run. Gazebo runs in its own process (gazebo_runner.py, in the
Python that has Gazebo's bindings), with a time limit; on a timeout the process group is killed
and the scratch folder removed.

Levels:
- ``files``: ``sdf_files``: every URI of model.sdf is a file inside the directory, and
  model.config names model.sdf;
- ``load``: and ``gz_load`` (libsdformat and Gazebo load it with no error; a mesh Gazebo cannot
  use is an error), ``gz_inventory`` (every link, frame, joint, mimic, mount and mass of
  gazebo.json is in the loaded model, as the reference URDF has it) and ``gz_scale`` (each
  link's collision bounding box in Gazebo against the one worked out here from the reference
  URDF's geometry and the mesh files);
- ``kinematics``: and ``gz_poses``: the world pose of every link and frame in Gazebo against the
  reference URDF over the joint vectors of #252 (rdsa.verify.parity);
- ``simulation``: and ``gz_simulation``: with gravity, one joint driven at a constant speed for
  500 steps of 1 ms; the mount stays where it is, the driven joint moves, the state stays
  finite. A numerical check only: nothing is calibrated.

Without Gazebo every check is not_run, never a pass.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import signal
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

from rdsa.contracts.diagnostics import Check, Diagnostic
from rdsa.contracts.evidence import Runtime
from rdsa.export.kinematics import Pose

LEVELS: dict[str, tuple[str, ...]] = {
    "files": ("sdf_files",),
    "load": ("sdf_files", "gz_load", "gz_inventory", "gz_scale"),
    "kinematics": ("sdf_files", "gz_load", "gz_inventory", "gz_scale", "gz_poses"),
    "simulation": ("sdf_files", "gz_load", "gz_inventory", "gz_scale", "gz_poses",
                   "gz_simulation"),
}
RUNNER = Path(__file__).with_name("gazebo_runner.py")
TIMEOUT_S = 180.0
STEPS = 500
SCALE_M = 1e-3  # bounding boxes: DART pads nothing, a wrong scale is off by far more
AXIS = 1e-9
ANSI = re.compile(r"\x1b\[[0-9;]*m")
# Log lines of Gazebo that mean a file or a mesh was not used.
MESH_ERRORS = ("Unable to find", "Unable to load mesh", "does not have a normal count",
               "Failed to load mesh", "Unable to find uri", "Unable to read")


BINDINGS = ("gz/math7", "gz/sim8", "sdformat14")
DIST = Path("/usr/lib/python3/dist-packages")


def python() -> str | None:
    """The Python that has Gazebo's bindings: RDSA_GAZEBO_PYTHON, else the system Python of
    Ubuntu 24.04 when the bindings are installed for it. Only files are looked at: a probe
    starts no program (a disconnected server lists its capabilities without one)."""
    wanted = os.environ.get("RDSA_GAZEBO_PYTHON")
    if wanted:
        return wanted if Path(wanted).is_file() else None
    if not all(list(DIST.glob(f"{name}.cpython-*.so")) for name in BINDINGS):
        return None
    # The bindings name the Python they are for, such as sim8.cpython-312-x86_64-linux-gnu.so.
    version = next(DIST.glob("gz/sim8.cpython-*.so")).name.split(".")[1].split("-")[1]
    executable = Path(f"/usr/bin/python{version[0]}.{version[1:]}")
    return str(executable) if executable.is_file() else None


def _dpkg(package: str) -> str | None:
    """The installed version of a Debian package, read from dpkg's status file."""
    try:
        status = Path("/var/lib/dpkg/status").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    for block in status.split("\n\n"):
        if f"Package: {package}\n" in block + "\n" and "Status: install ok installed" in block:
            found = re.search(r"^Version: (.+)$", block, flags=re.M)
            return found.group(1) if found else None
    return None


def runtime() -> tuple[Runtime, ...]:
    if python() is None:
        return (Runtime(name="gazebo", version=None,
                        detail="Gazebo Harmonic with python3-gz-sim8 and python3-sdformat14"),)
    return (Runtime(name="gazebo", version=_dpkg("libgz-sim8") or "harmonic"),
            Runtime(name="sdformat", version=_dpkg("libsdformat14")))


def missing() -> list[Diagnostic]:
    if python() is None:
        return [Diagnostic(
            code="RUNTIME_MISSING", entity="gazebo", category="environment",
            message="Gazebo Harmonic's Python bindings are not here",
            next_action="apt-get install gz-sim8-cli python3-gz-sim8 python3-sdformat14 "
                        "libgz-physics7-dartsim (packages.osrfoundation.org), or set "
                        "RDSA_GAZEBO_PYTHON")]
    return []


def folder_of(path: Path) -> Path:
    if (path / "gazebo.json").is_file():
        return path
    found = [c for c in path.iterdir() if (c / "gazebo.json").is_file()] if path.is_dir() \
        else []
    return found[0] if len(found) == 1 else path


def digest(folder: Path) -> str:
    """sha256 over every file of the directory, by relative path: the artifact verified."""
    total = hashlib.sha256()
    for path in sorted(p for p in folder.rglob("*") if p.is_file()):
        total.update(path.relative_to(folder).as_posix().encode() + b"\0")
        total.update(hashlib.sha256(path.read_bytes()).digest())
    return "sha256:" + total.hexdigest()


# Files ---------------------------------------------------------------------------------------


def check_files(folder: Path) -> Check:
    problems: list[Diagnostic] = []
    sdf_file, config_file = folder / "model.sdf", folder / "model.config"
    if not config_file.is_file():
        problems.append(Diagnostic(code="MODEL_CONFIG_MISSING", category="artifact",
                                   entity="model.config", message="model.config is missing",
                                   next_action="Export the model again."))
    else:
        named = ET.parse(config_file).getroot().findtext("sdf")
        if (named or "").strip() != "model.sdf":
            problems.append(Diagnostic(code="MODEL_CONFIG_INVALID", category="artifact",
                                       entity="model.config", observed=named,
                                       message="model.config does not name model.sdf"))
    if not sdf_file.is_file():
        problems.append(Diagnostic(code="ARTIFACT_NOT_FOUND", category="artifact",
                                   entity="model.sdf", message="model.sdf is missing"))
        return Check(id="sdf_files", status="fail", diagnostics=tuple(problems))
    uris = [node.text.strip() for node in ET.parse(sdf_file).getroot().iter("uri")
            if node.text]
    inside = folder.resolve()
    for uri in uris:
        if "://" in uri or uri.startswith("/"):
            problems.append(Diagnostic(
                code="ASSET_PATH_NOT_RELATIVE", category="artifact", entity=uri,
                message=f"model.sdf names {uri}, which is not a file beside it",
                next_action="Write mesh URIs relative to model.sdf."))
            continue
        target = (folder / uri).resolve()
        if inside not in target.parents:
            problems.append(Diagnostic(code="ASSET_OUTSIDE_ARTIFACT", category="artifact",
                                       entity=uri, message=f"{uri} is outside the model"))
        elif not target.is_file():
            problems.append(Diagnostic(
                code="MESH_MISSING", category="artifact", entity=uri,
                message=f"model.sdf names {uri}, which is not in the model directory",
                next_action="Export the model again, or put the file back."))
    return Check(id="sdf_files", status="fail" if problems else "pass", summary=(
        f"{len(uris)} URIs, each a file inside the model directory" if not problems else
        f"{len(problems)} problems with the files of the model"), diagnostics=tuple(problems))


# The run -------------------------------------------------------------------------------------


def _vectors(reference: str):
    from .parity import joint_vectors

    vectors = joint_vectors(reference)
    extra = []
    neutral = vectors[0].values if vectors else {}
    for vector in vectors[1:]:
        if vector.label.startswith("only "):
            name = vector.label[5:]
            extra.append({"label": f"mirror {name}", "values": {
                **vector.values, name: 2 * neutral[name] - vector.values[name]}})
    return vectors, [{"label": v.label, "values": v.values} for v in vectors] + extra


def run(folder: Path, name: str, vectors: list[dict], drive: str | None,
        timeout_s: float = TIMEOUT_S, steps: int = STEPS) -> tuple[dict | None, str, str]:
    """Run gazebo_runner.py on a copy of folder: (result or None, log, what went wrong)."""
    executable = python()
    if executable is None:
        return None, "", "Gazebo is not installed"
    with tempfile.TemporaryDirectory(prefix="rdsa-gazebo-") as scratch:
        models = Path(scratch) / "models"
        shutil.copytree(folder, models / name)
        (Path(scratch) / "world").mkdir()
        (Path(scratch) / "home").mkdir()
        request = {"models": str(models), "name": name, "world": str(Path(scratch) / "world"),
                   "vectors": vectors, "drive": drive, "steps": steps}
        (Path(scratch) / "request.json").write_text(json.dumps(request))
        out = Path(scratch) / "result.json"
        # A clean environment: no ROS overlay, no resource path of this computer.
        env = {"PATH": "/usr/bin:/bin", "HOME": str(Path(scratch) / "home"),
               "GZ_IP": "127.0.0.1", "GZ_PARTITION": f"rdsa-{os.getpid()}-{id(request)}",
               "LANG": "C.UTF-8"}
        process = subprocess.Popen([executable, str(RUNNER), str(Path(scratch) /
                                                                  "request.json"), str(out)],
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env,
                                   cwd=scratch, start_new_session=True, text=True)
        try:
            log, _ = process.communicate(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            log, _ = process.communicate()
            return None, ANSI.sub("", log or ""), f"Gazebo did not finish in {timeout_s:g} s"
        log = ANSI.sub("", log or "")
        if not out.is_file():
            return None, log, f"Gazebo stopped with exit code {process.returncode}"
        return json.loads(out.read_text()), log, ""


# Checks --------------------------------------------------------------------------------------


def _load_check(result: dict | None, log: str, problem: str) -> Check:
    if result is None:
        tail = "\n".join(log.strip().splitlines()[-15:])
        return Check(id="gz_load", status="fail", diagnostics=(Diagnostic(
            code="GAZEBO_RUN_FAILED", category="environment" if "installed" in problem
            else "artifact", entity="gazebo", message=problem, observed=tail[-2000:],
            next_action="Read the log: a mesh Gazebo cannot read can stop its physics."),))
    problems: list[Diagnostic] = []
    for text in result.get("inventory", {}).get("errors", []):
        problems.append(Diagnostic(code="SDF_INVALID", category="artifact", entity="model.sdf",
                                   message=text.strip()[:400],
                                   next_action="Fix the element libsdformat names."))
    if result.get("error"):
        problems.append(Diagnostic(code="GAZEBO_RUN_FAILED", category="artifact",
                                   entity="gazebo", message=result["error"][:400]))
    for line in log.splitlines():
        if "[Err]" in line and any(word in line for word in MESH_ERRORS):
            problems.append(Diagnostic(code="MESH_NOT_LOADED", category="artifact",
                                       entity="gazebo", message=line.strip()[:400],
                                       next_action="Give the mesh normals, or export it as "
                                                   "STL; check that the file is there."))
        elif "mimic constraint" in line and "does not support" in line:
            named = re.search(r"joint \[([^\]]+)\]", line)
            problems.append(Diagnostic(
                code="MIMIC_NOT_ENFORCED", severity="warning", category="artifact",
                entity=named.group(1) if named else "gazebo",
                message="Gazebo's physics engine does not hold this mimic joint: "
                        + line.split("]", 2)[-1].strip()[:300],
                next_action="Drive the coupled joint from a controller, or accept the "
                            "approximation (joint.mimic)."))
    errors = [p for p in problems if p.severity == "error"]
    versions = result.get("versions", {})
    return Check(id="gz_load", status="fail" if errors else "pass", summary=(
        f"Gazebo {versions.get('gz-sim')} with SDFormat {versions.get('sdformat')} and "
        f"{versions.get('physics_engine')} loaded it from model:// in a fresh world"
        + (f"; {len(problems) - len(errors)} warnings" if len(problems) > len(errors) else "")),
        diagnostics=tuple(problems[:50]))


def _inventory_check(result: dict, manifest: dict, folder: Path, reference) -> Check:
    found = result.get("inventory", {})
    links, frames, joints = found.get("links", {}), found.get("frames", {}), found.get(
        "joints", {})
    problems: list[Diagnostic] = []
    sdf_root = ET.parse(folder / "model.sdf").getroot()
    declared_inertial = {node.get("name") for node in sdf_root.iter("link")
                         if node.find("inertial") is not None}
    by_link = {link.name: link for link in reference.links} if reference is not None else {}
    for link, entry in manifest["links"].items():
        kind = entry["kind"]
        if kind == "world":
            continue
        if kind == "link":
            if link not in links:
                problems.append(Diagnostic(code="LINK_MISSING", category="artifact",
                                           entity=link, message=f"{link} is not a link in "
                                           "Gazebo"))
                continue
            source = by_link.get(link)
            mass = links[link]["mass_kg"]
            if source is not None and source.inertial is not None:
                if link not in declared_inertial:
                    problems.append(Diagnostic(
                        code="INERTIAL_MISSING", category="artifact", entity=link,
                        expected=source.inertial.mass_kg, observed=mass, unit="kg",
                        message=f"{link} has no inertial in model.sdf, so Gazebo gives it "
                                f"{mass} kg instead of {source.inertial.mass_kg} kg",
                        next_action="Export the model again: the inertial was dropped."))
                elif abs(mass - source.inertial.mass_kg) > 1e-9 * max(1.0, mass):
                    problems.append(Diagnostic(
                        code="INERTIAL_MISMATCH", category="artifact", entity=link,
                        expected=source.inertial.mass_kg, observed=mass, unit="kg",
                        message=f"{link} weighs {mass} kg in Gazebo, "
                                f"{source.inertial.mass_kg} kg in the URDF"))
            elif not entry.get("welded"):
                problems.append(Diagnostic(
                    code="INERTIAL_MISSING", category="artifact", entity=link, observed=mass,
                    unit="kg", message=f"{link} can move but has no inertial; Gazebo gives "
                                       f"it {mass} kg that nobody chose",
                    next_action="Add the link's mass properties to the robot definition."))
        elif kind == "frame":
            frame = frames.get(link)
            if frame is None or "error" in frame:
                problems.append(Diagnostic(
                    code="FRAME_MISSING", category="artifact", entity=link,
                    message=f"the frame {link} is not in the loaded model",
                    next_action="A reduced link must stay as an SDF frame on its body."))
            elif frame["attached_to"] != entry["attached_to"]:
                problems.append(Diagnostic(
                    code="FRAME_ATTACHMENT_MISMATCH", category="artifact", entity=link,
                    expected=entry["attached_to"], observed=frame["attached_to"],
                    message=f"{link} is on {frame['attached_to']}, not "
                            f"{entry['attached_to']}"))
    for name in manifest.get("frames", {}):
        if name not in frames:
            problems.append(Diagnostic(code="FRAME_MISSING", category="artifact", entity=name,
                                       message=f"the frame {name} is not in the loaded model",
                                       next_action="Keep the TCP frame in model.sdf."))
    for name, entry in manifest["joints"].items():
        sdf_name = entry.get("sdf")
        if not sdf_name:
            continue
        joint = joints.get(sdf_name)
        if joint is None:
            problems.append(Diagnostic(code="JOINT_MISSING", category="artifact", entity=name,
                                       message=f"the joint {name} is not in Gazebo"))
            continue
        if joint["type"] != entry["type"]:
            problems.append(Diagnostic(code="JOINT_TYPE_MISMATCH", category="artifact",
                                       entity=name, expected=entry["type"],
                                       observed=joint["type"],
                                       message=f"{name} is {joint['type']} in Gazebo"))
        if entry.get("mount") and (joint["parent"] != "world" or joint["type"] != "fixed"):
            problems.append(Diagnostic(code="MOUNT_NOT_FIXED", category="artifact",
                                       entity=name, observed=joint["parent"],
                                       message=f"the mount {name} is not fixed to the world"))
        if "axis" in entry and joint.get("axis") is not None and any(
                abs(a - b) > AXIS for a, b in zip(entry["axis"], joint["axis"], strict=True)):
            problems.append(Diagnostic(code="JOINT_AXIS_MISMATCH", category="artifact",
                                       entity=name, expected=entry["axis"],
                                       observed=joint["axis"],
                                       message=f"the axis of {name} is {joint['axis']}"))
        for key in ("lower", "upper"):
            want = entry.get(key)
            if want is not None and abs(joint.get(key, math.inf) - want) > 1e-12:
                problems.append(Diagnostic(code="JOINT_LIMIT_MISMATCH", category="artifact",
                                           entity=name, expected=want, observed=joint.get(key),
                                           message=f"the {key} limit of {name} differs"))
        if entry.get("mimic") and joint.get("mimic", {}).get("joint") != entry["mimic"]["joint"]:
            problems.append(Diagnostic(code="MIMIC_MISSING", category="artifact", entity=name,
                                       message=f"the coupling of {name} is not in the model"))
    mounts = [n for n, e in manifest["joints"].items() if e.get("mount")]
    if manifest.get("root") == "fixed" and not mounts:
        problems.append(Diagnostic(code="MOUNT_MISSING", category="artifact",
                                   entity=manifest.get("name"),
                                   message="the root is fixed but no joint fixes it to world"))
    reduced = sum(1 for e in manifest["links"].values() if e["kind"] == "frame")
    return Check(id="gz_inventory", status="fail" if problems else "pass", summary=(
        f"{len(links)} links, {reduced} reduced links kept as frames, {len(joints)} joints, "
        f"mount {', '.join(mounts) or 'none'} ({manifest.get('root')} root)"),
        diagnostics=tuple(problems[:50]))


def expected_boxes(reference_urdf: str, folder: Path, manifest: dict) -> dict[str, list] | None:
    """Each body's collision bounding box, in the body's frame, worked out here from the
    reference URDF's geometry and the mesh files of the export; None without the mesh reader."""
    from rdsa.export.simtree import inverse, mul, of_origin, tree
    from rdsa.resolve import read_urdf

    model = read_urdf(reference_urdf)
    shape = tree(model)
    world = shape.world_at()
    meshes = {m["source"]: m["file"] for m in manifest.get("meshes", [])}
    boxes: dict[str, list] = {}
    for link in model.links:
        entry = manifest["links"].get(link.name, {})
        body = link.name if entry.get("kind") == "link" else entry.get("attached_to")
        if body is None:
            continue
        for geometry in link.geometry:
            if geometry.role != "collision":
                continue
            local = _local_box(geometry, folder, meshes)
            if local is None:
                return None
            # In the body's own frame, as Gazebo gives it.
            placed = mul(mul(inverse(world[body]), world[link.name]),
                         of_origin(geometry.origin))
            low, high = local
            corners = [(x, y, z) for x in (low[0], high[0]) for y in (low[1], high[1])
                       for z in (low[2], high[2])]
            r, p = placed
            points = [tuple(sum(r[i][k] * c[k] for k in range(3)) + p[i] for i in range(3))
                      for c in corners]
            box = boxes.setdefault(body, [[math.inf] * 3, [-math.inf] * 3])
            for point in points:
                for i in range(3):
                    box[0][i] = min(box[0][i], point[i])
                    box[1][i] = max(box[1][i], point[i])
    return boxes


def _local_box(geometry, folder: Path, meshes: dict[str, str]):
    size = geometry.size
    if geometry.shape == "box":
        h = [v / 2 for v in size["size"]]
        return [-h[0], -h[1], -h[2]], h
    if geometry.shape == "cylinder":
        r, h = size["radius"][0], size["length"][0] / 2
        return [-r, -r, -h], [r, r, h]
    if geometry.shape == "capsule":
        r, h = size["radius"][0], size["length"][0] / 2 + size["radius"][0]
        return [-r, -r, -h], [r, r, h]
    if geometry.shape == "sphere":
        r = size["radius"][0]
        return [-r] * 3, [r] * 3
    if geometry.shape != "mesh":
        return [0.0] * 3, [0.0] * 3
    try:
        from rdsa.export import meshload
    except ImportError:  # pragma: no cover - meshload imports nothing at module level
        return None
    relative = (geometry.uri or "").removeprefix("file://")
    file = meshes.get(relative, relative)
    try:
        mesh = meshload.load(folder, file)
    except ImportError:
        return None
    low, high = mesh.bounds()
    scale = geometry.scale or (1.0, 1.0, 1.0)
    a = [low[i] * scale[i] for i in range(3)]
    b = [high[i] * scale[i] for i in range(3)]
    return [min(a[i], b[i]) for i in range(3)], [max(a[i], b[i]) for i in range(3)]


def _scale_check(result: dict, expected: dict[str, list] | None) -> Check:
    if expected is None:
        return Check(id="gz_scale", status="not_run", summary=(
            "the mesh reader (trimesh, pycollada) is not installed, so no bounding box was "
            "worked out to compare with"))
    found = result.get("kinematics", {}).get("boxes", {})
    problems = []
    largest = 0.0
    for body, want in sorted(expected.items()):
        have = found.get(body)
        if have is None or not all(math.isfinite(v) for corner in have for v in corner):
            problems.append(Diagnostic(
                code="COLLISION_MISSING", category="artifact", entity=body,
                message=f"{body} has collision geometry in the URDF but none in Gazebo",
                next_action="Check the collision meshes of the link: Gazebo did not use them."))
            continue
        off = max(abs(a - b) for wc, hc in zip(want, have, strict=True)
                  for a, b in zip(wc, hc, strict=True))
        largest = max(largest, off)
        if off > SCALE_M:
            extent_want = [want[1][i] - want[0][i] for i in range(3)]
            extent_have = [have[1][i] - have[0][i] for i in range(3)]
            ratio = [h / w if w > 1e-9 else None for h, w in zip(extent_have, extent_want,
                                                                    strict=True)]
            problems.append(Diagnostic(
                code="GEOMETRY_SCALE_MISMATCH" if any(
                    r is not None and abs(r - 1) > 0.05 for r in ratio)
                else "COLLISION_BOUNDS_MISMATCH", category="artifact", entity=body,
                expected=want, observed=have, unit="m",
                message=f"the collision box of {body} in Gazebo is {off:.4g} m from the "
                        f"URDF's (extents x{', x'.join(f'{r:.3g}' for r in ratio if r)})",
                next_action="Check the mesh scale and the unit of the mesh file."))
    return Check(id="gz_scale", status="fail" if problems else "pass", summary=(
        f"{len(expected)} bodies with collision geometry, largest bounding box difference "
        f"{largest:.2e} m (tolerance {SCALE_M} m)"), diagnostics=tuple(problems[:50]))


def pose_function(result: dict):
    """values -> {link or frame: Pose}, from the rows Gazebo gave for the requested vectors."""
    rows = result.get("kinematics", {}).get("rows", [])
    frames = result.get("inventory", {}).get("frames", {})
    by_values = {}
    for row in rows:
        by_values[row["label"]] = row

    def poses(values: dict[str, float]) -> dict[str, Pose]:
        key = _key(values)
        row = next((r for r in rows if _key(r.get("values", {})) == key), None)
        if row is None:
            raise LookupError("Gazebo was not run at these joint values")
        found: dict[str, Pose] = {}
        for name, pose in row["links"].items():
            if pose is not None:
                found[name] = Pose(tuple(pose[:3]), tuple(pose[3:]))
        for name, frame in frames.items():
            body = found.get(frame.get("attached_to"))
            if body is None or "pose" not in frame:
                continue
            from .parity import compose

            local = frame["pose"]
            found[name] = compose(body, Pose(tuple(local[:3]), tuple(local[3:])))
        return found

    return poses


def _key(values: dict[str, float]) -> tuple:
    return tuple(sorted((k, round(float(v), 12)) for k, v in values.items()))


def _held(check: Check, result: dict, manifest: dict) -> Check:
    """Name each joint Gazebo did not keep at the value it was given, such as a mimic joint
    whose coupling puts it beyond its own limits: the physics pushes it back."""
    extra = []
    for row in result.get("kinematics", {}).get("rows", []):
        if row["label"].startswith("mirror "):  # only asked for when a direction is in doubt
            continue
        for name, want in (row.get("commanded") or {}).items():
            have = (row["positions"].get(name) or [None])[0]
            if have is None or abs(have - want) <= 1e-6:
                continue
            entry = manifest["joints"].get(name, {})
            low, high = entry.get("lower"), entry.get("upper")
            outside = low is not None and high is not None and not low <= want <= high
            extra.append(Diagnostic(
                code="JOINT_VALUE_OUTSIDE_LIMITS" if outside else "JOINT_NOT_AT_VALUE",
                category="artifact", entity=name, expected=want, observed=have,
                path=row["label"],
                message=f"at {row['label']}, {name} was set to {want:.6g} but Gazebo holds it "
                        f"at {have:.6g}" + (f": outside its limits [{low:g}, {high:g}]"
                                            if outside else ""),
                next_action="Check the mimic multiplier and offset against the limits of the "
                            "joint." if entry.get("mimic") else "Check the joint's limits."))
            if len(extra) >= 10:
                break
    if not extra:
        return check
    return check.model_copy(update={"status": "fail",
                                    "diagnostics": tuple(extra) + check.diagnostics})


def _simulation_check(result: dict, manifest: dict) -> Check:
    sim = result.get("simulation")
    if not sim:
        return Check(id="gz_simulation", status="fail", diagnostics=(Diagnostic(
            code="GAZEBO_RUN_FAILED", category="artifact", entity="gazebo",
            message="Gazebo gave no simulation result"),))
    problems = []
    if not sim["finite"]:
        problems.append(Diagnostic(code="SIMULATION_NOT_FINITE", category="artifact",
                                   message="the state of the model is not finite",
                                   next_action="Check the inertials and the joint limits."))
    start, end = sim["start"], sim["trace"][-1] if sim["trace"] else None
    mounted = [e["child"] for e in manifest["joints"].values() if e.get("mount")]
    moved_root = 0.0
    if end is not None:
        for link in mounted:
            a, b = start["links"].get(link), end["links"].get(link)
            if a and b:
                moved_root = max(moved_root, math.dist(a[:3], b[:3]))
    if manifest.get("root") == "fixed" and moved_root > 1e-6:
        problems.append(Diagnostic(code="MOUNT_MOVED", category="artifact", unit="m",
                                   observed=moved_root, entity=", ".join(mounted),
                                   message=f"the mount moved {moved_root:.3g} m while a joint "
                                           "moved", next_action="The mount must be a fixed "
                                                                "joint to the world."))
    driven = sim.get("drive")
    travel = 0.0
    if driven and end is not None:
        a = (start["positions"].get(driven) or [0.0])[0]
        b = (end["positions"].get(driven) or [0.0])[0]
        travel = abs(b - a)
        if travel < 0.01:
            problems.append(Diagnostic(code="JOINT_DID_NOT_MOVE", category="artifact",
                                       entity=driven, observed=travel,
                                       message=f"{driven} moved only {travel:.3g} when driven"))
    return Check(id="gz_simulation", status="fail" if problems else "pass", summary=(
        f"{sim['steps']} steps of {sim['step_s']} s with gravity, {driven or 'no joint'} "
        f"driven at {sim['speed']} per s: it moved {travel:.3g}, the mount "
        f"{', '.join(mounted) or '(none)'} moved {moved_root:.2e} m. A numerical check only: "
        "nothing is calibrated."), diagnostics=tuple(problems))


def verify(path: Path, level: str = "simulation", *, position_m: float | None = None,
           angle_rad: float | None = None, timeout_s: float = TIMEOUT_S,
           report: dict | None = None, extra_vectors: list[dict] | None = None) -> list[Check]:
    """The checks of a level. report, a dict, receives the run's versions, digest, inventory,
    pose rows and log, and the raw result for pose_function, for a caller that keeps evidence.
    extra_vectors, [{"label", "values"}], are run beside the vectors of #252, for a caller that
    compares Gazebo with poses of its own."""
    if level not in LEVELS:
        raise ValueError(f"a Gazebo model has the levels {', '.join(LEVELS)}")
    wanted = LEVELS[level]
    folder = folder_of(path)
    manifest_file = folder / "gazebo.json"
    if not manifest_file.is_file():
        return [Check(id="sdf_files", status="fail", diagnostics=(Diagnostic(
            code="ARTIFACT_NOT_FOUND", entity=folder.name, category="artifact",
            message="no gazebo.json here", next_action="Give the folder of the export."),))]
    manifest = json.loads(manifest_file.read_text())
    checks = [check_files(folder)]
    if report is not None:
        report["digest"] = digest(folder)
    if len(wanted) == 1:
        return checks
    absent = missing()
    if absent:
        return checks + [Check(id=c, status="not_run", summary="Gazebo is not installed",
                               diagnostics=tuple(absent)) for c in wanted[1:]]
    reference_file = folder / (manifest.get("reference") or "")
    urdf = reference_file.read_text(encoding="utf-8") if manifest.get("reference") and \
        reference_file.is_file() else None
    from rdsa.resolve import read_urdf

    reference = read_urdf(urdf) if urdf else None
    vectors, requested = _vectors(urdf) if urdf else ([], [{"label": "zero", "values": {}}])
    requested += list(extra_vectors or [])
    moving = [n for n, e in manifest["joints"].items()
              if e.get("type") in ("revolute", "continuous", "prismatic") and not e.get("mimic")]
    result, log, problem = run(folder, manifest["name"], requested,
                               moving[0] if moving else None, timeout_s=timeout_s)
    if report is not None:
        report |= {"versions": (result or {}).get("versions"), "log": log[-20000:],
                   "inventory": (result or {}).get("inventory"),
                   "boxes": (result or {}).get("kinematics", {}).get("boxes"),
                   "simulation": (result or {}).get("simulation"), "result": result}
    loaded = _load_check(result, log, problem)
    checks.append(loaded)
    if result is None or loaded.status == "fail" and not result.get("inventory", {}).get(
            "links"):
        return checks + [Check(id=c, status="not_run", summary="Gazebo did not load the model")
                         for c in wanted if c not in ("sdf_files", "gz_load")]
    for row, asked in zip(result.get("kinematics", {}).get("rows", []), requested,
                          strict=False):
        row["values"] = asked["values"]
    checks.append(_inventory_check(result, manifest, folder, reference))
    boxes = expected_boxes(urdf, folder, manifest) if urdf else None
    checks.append(_scale_check(result, boxes))
    if "gz_poses" in wanted:
        if urdf is None:
            checks.append(Check(id="gz_poses", status="fail", diagnostics=(Diagnostic(
                code="REFERENCE_MISSING", category="artifact", entity="reference",
                message="the reference URDF is not in the export"),)))
        else:
            from .parity import compare_runtime

            parity = compare_runtime(urdf, "gazebo", pose_function(result), vectors=vectors,
                                     position_m=position_m, angle_rad=angle_rad,
                                     check_id="gz_poses")
            checks.append(_held(parity.check, result, manifest))
            if report is not None:
                report["parity"] = parity.as_dict()
    if "gz_simulation" in wanted:
        checks.append(_simulation_check(result, manifest))
    return checks
