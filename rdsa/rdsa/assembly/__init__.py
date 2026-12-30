"""Join a base, an arm and an end-effector into one robot description.

The result is a xacro file that calls the macro of each part. The 3D view shows it and the
downloaded package contains it, so both are the same robot.
"""
from __future__ import annotations

import hashlib
import math
import os
import re
import subprocess
import tempfile
import threading
import time
import xml.etree.ElementTree as ET
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from xml.sax.saxutils import quoteattr

from rdsa.catalog import Part

from .meshes import mesh_contents, mesh_problems, package_paths
from .tree import tree_problems

# From the floor up. frontend/src/parts.ts has the same (FLOOR_UP).
ORDER = ("base", "arm", "end_effector")
# The order of the ids in the id of an assembly: the arm first. parts.ts has it too (ID_ORDER).
ID_ORDER = ("arm", "end_effector", "base")
# At most this many xacro programs run at once; more requests wait (#199). Each takes memory.
XACRO_JOBS = 4
XACRO_SECONDS = 30
# An offset is at most this far from the flange, in mm (#218).
REACH_MM = 10_000
# One number as text, as frontend/src/parts.ts reads it too: no "nan", "inf" or "1_0".
_NUMBER = re.compile(r"\s*[-+]?(\d+\.?\d*|\.\d+)([eE][-+]?\d+)?\s*")


def offset_fits(values: tuple[float, ...]) -> bool:
    """Five finite numbers, x, y and z in mm up to REACH_MM away."""
    return (len(values) == 5 and all(map(math.isfinite, values))
            and all(abs(v) <= REACH_MM for v in values[:3]))


def parse_offset(text: str) -> tuple[float, ...] | None:
    """ "x,y,z,roll,pitch" in mm and degrees, or None if it is not one. semanticsCases.json
    keeps frontend/src/parts.ts parseOffset the same."""
    words = text.split(",")
    if not all(_NUMBER.fullmatch(word) for word in words):
        return None
    values = tuple(float(word) for word in words)
    return values if offset_fits(values) else None
# The results of this many models are kept, as long as the files they include do not change.
KEEP = 64

_jobs = threading.BoundedSemaphore(XACRO_JOBS)
_kept: OrderedDict[tuple[str, str], tuple[tuple, str]] = OrderedDict()
_kept_lock = threading.Lock()


class AssemblyError(ValueError):
    """Parts that do not go together, or a description that is not a robot."""


@dataclass(frozen=True)
class Assembly:
    parts: tuple[Part, ...]  # from the floor up
    # Degrees by part id: how far a part is turned about the z axis of the flange below it.
    turns: tuple[tuple[str, float], ...] = ()
    # By part id: x, y, z in mm and roll, pitch in degrees, from the flange below it (#218).
    offsets: tuple[tuple[str, tuple[float, ...]], ...] = ()

    @classmethod
    def of(cls, *parts: Part, turns: dict[str, float] | None = None,
           offsets: dict[str, tuple[float, ...]] | None = None) -> Assembly:
        kinds = [part.type for part in parts]
        if not parts:
            raise AssemblyError("choose at least one part")
        if len(set(kinds)) < len(kinds):
            raise AssemblyError("an assembly has one part of each kind")
        if len(parts) > 1 and "arm" not in kinds:
            raise AssemblyError("an assembly needs an arm")
        ids = {part.id for part in parts}
        kept = []
        for part_id, degrees in (turns or {}).items():
            if part_id not in ids:
                raise AssemblyError(f"{part_id} is not a part of the assembly")
            if not math.isfinite(degrees):
                raise AssemblyError(f"the turn of {part_id} is not a number")
            degrees = (degrees + 180) % 360 - 180  # as the page shows it
            if degrees:
                kept.append((part_id, degrees))
        moved = []
        for part_id, offset in (offsets or {}).items():
            if part_id not in ids:
                raise AssemblyError(f"{part_id} is not a part of the assembly")
            values = tuple(float(v) for v in offset)
            if not offset_fits(values):
                raise AssemblyError(f"the offset of {part_id} must be x, y, z in mm up to "
                                    f"{REACH_MM} and roll and pitch in degrees")
            values = (*values[:3], *((v + 180) % 360 - 180 for v in values[3:]))
            values = tuple(v + 0.0 for v in values)  # no -0
            if any(values):
                moved.append((part_id, values))
        return cls(tuple(sorted(parts, key=lambda part: ORDER.index(part.type))),
                   tuple(sorted(kept)), tuple(sorted(moved)))

    @property
    def id(self) -> str:
        """The arm comes first, such as ur3_robotiq_2f85_pedestal_small."""
        first = sorted(self.parts, key=lambda p: ID_ORDER.index(p.type))
        return "_".join(part.id for part in first)

    @property
    def title(self) -> str:
        *lower, top = self.parts
        if top.type == "end_effector" and lower:
            top_name = f"{lower.pop().name} with {top.name}"
        else:
            top_name = top.name
        return " on ".join([top_name, *(part.name for part in lower)])

    @property
    def packages(self) -> list[str]:
        """The ROS packages that hold the parts."""
        return list(dict.fromkeys(part.package for part in self.parts))

    def xacro(self) -> str:
        """The description, as a xacro file."""
        # A comment holds no "--", which a name such as "Arm---X" has more than once.
        title = re.sub(r"-(?=-)", "- ", self.title)
        lines = [
            '<?xml version="1.0"?>',
            f"<!-- {title}. Written by the Robot Description Setup Assistant. -->",
            f'<robot xmlns:xacro="http://www.ros.org/wiki/xacro" name={quoteattr(self.id)}>',
            '  <xacro:arg name="prefix" default=""/>',
            "",
            *(f"  <xacro:include filename={quoteattr(f'$(find {p.package})/{p.xacro}')}/>"
              for p in self.parts),
            "",
            '  <link name="world"/>',
        ]
        parent = "world"
        turns, offsets = dict(self.turns), dict(self.offsets)
        for part in self.parts:
            if part.id in turns or part.id in offsets:
                # A link of its own, so that the turn is about the flange whatever the part's
                # own origin. As frontend/src/custom.ts joinWithFrames does.
                turned = f"$(arg prefix){part.id}_turn"
                x, y, z, roll, pitch = offsets.get(part.id, (0.0,) * 5)
                xyz = " ".join(f"{v / 1000:.6g}" for v in (x, y, z))
                rpy = " ".join(f"{math.radians(v):.6g}"
                               for v in (roll, pitch, turns.get(part.id, 0.0)))
                lines += [
                    "",
                    f"  <link name={quoteattr(turned)}/>",
                    f"  <joint name={quoteattr(f'{turned}_joint')} type=\"fixed\">",
                    f"    <parent link={quoteattr(parent)}/>",
                    f"    <child link={quoteattr(turned)}/>",
                    f"    <origin xyz={quoteattr(xyz)} rpy={quoteattr(rpy)}/>",
                    "  </joint>",
                ]
                parent = turned
            values = {**part.args, part.prefix: "$(arg prefix)"}
            origin = '<origin xyz="0 0 0" rpy="0 0 0"/>'
            if not part.root:
                values["parent"] = parent
            if part.child:
                values[part.child] = end = f"$(arg prefix){part.id}_end"
                lines += ["", f"  <link name={quoteattr(end)}/>"]
            attributes = "".join(f"\n      {key}={quoteattr(v)}" for key, v in values.items())
            if part.root:
                lines += [
                    "",
                    f"  <xacro:{part.macro}{attributes}/>",
                    f'  <joint name="$(arg prefix){part.id}_mount" type="fixed">',
                    f"    <parent link={quoteattr(parent)}/>",
                    f"    <child link={quoteattr(f'$(arg prefix){part.root}')}/>",
                    f"    {origin}",
                    "  </joint>",
                ]
            else:
                lines += [
                    "",
                    f"  <xacro:{part.macro}{attributes}>",
                    f"    {origin}",
                    f"  </xacro:{part.macro}>",
                ]
            if part.tcp:
                # The tool point, on the flange that holds the gripper: the gripper's own
                # origin is where it is mounted. As frontend/src/custom.ts joinWithFrames.
                tcp = f"$(arg prefix){part.id}_tcp"
                lines += [
                    "",
                    f"  <link name={quoteattr(tcp)}/>",
                    f"  <joint name={quoteattr(f'{tcp}_joint')} type=\"fixed\">",
                    f"    <parent link={quoteattr(parent)}/>",
                    f"    <child link={quoteattr(tcp)}/>",
                    f'    <origin xyz={quoteattr(part.tcp)} rpy="0 0 0"/>',
                    "  </joint>",
                ]
            parent = f"$(arg prefix){part.flange}"
            if part.flange_rpy != "0 0 0" and part is not self.parts[-1]:
                # Not as the origin of the next macro. That of the Robotiq 2F-140 turns the
                # gripper by 90 degrees first, so the turn would be about another axis.
                turned = f"$(arg prefix){part.id}_flange"
                lines += [
                    "",
                    f"  <link name={quoteattr(turned)}/>",
                    f"  <joint name={quoteattr(f'{turned}_joint')} type=\"fixed\">",
                    f"    <parent link={quoteattr(parent)}/>",
                    f"    <child link={quoteattr(turned)}/>",
                    f'    <origin xyz="0 0 0" rpy={quoteattr(part.flange_rpy)}/>',
                    "  </joint>",
                ]
                parent = turned
        return "\n".join([*lines, "</robot>", ""])

    def urdf(self, fresh: bool = False) -> str:
        """The description after xacro, as robot_state_publisher gets it. fresh: run xacro even
        if no included file seems changed by size and time, as an export does (#245)."""
        return expand(self.xacro(), fresh=fresh)


def revision(urdf: str) -> str:
    """Names this model and its meshes: a mesh changed in its file gives a new revision.

    Comments, white space and the order of attributes do not count.
    """
    digest = hashlib.sha256(ET.canonicalize(urdf, strip_text=True).encode())
    for address, content in mesh_contents(urdf):
        digest.update(f"\0{address}\0{content}".encode())
    return digest.hexdigest()[:16]


def expand(text: str, fresh: bool = False) -> str:
    """Run xacro. The result is one tree that starts at the link "world", and has all meshes.

    The output of xacro is kept for the same text until a file it includes changes (#199).
    The checks of the tree and the meshes run each time.
    """
    output = _xacro(text, fresh)
    problems = tree_problems(output)
    if problems:
        raise AssemblyError(f"the parts do not form one robot: {'; '.join(problems)}")
    urdf = package_paths(output)
    problems = mesh_problems(urdf)
    if problems:
        raise AssemblyError(f"meshes are missing: {'; '.join(problems)}")
    return urdf


def _stamps(paths: list[str]) -> tuple:
    """What tells whether these files have changed."""
    stamps: list[tuple[str, int | None, int | None]] = []
    for path in paths:
        try:
            info = os.stat(path)
            stamps.append((path, info.st_mtime_ns, info.st_size))
        except OSError:
            stamps.append((path, None, None))
    return tuple(stamps)


def _xacro(text: str, fresh: bool = False) -> str:
    """The output of xacro for this text, from memory if no file it includes has changed by
    size and time. fresh: run it anyway; a file can change and keep both."""
    # The same text finds other files in another workspace.
    key = (os.environ.get("AMENT_PREFIX_PATH", ""), text)
    with _kept_lock:
        kept = _kept.get(key)
    if not fresh and kept is not None and _stamps([path for path, *_ in kept[0]]) == kept[0]:
        with _kept_lock:
            if key in _kept:
                _kept.move_to_end(key)
        return kept[1]
    with _jobs, tempfile.TemporaryDirectory() as folder:
        name = "robot.urdf.xacro"
        Path(folder, name).write_text(text, encoding="utf-8")
        # In the folder, because xacro writes the path it gets into the result. --deps names
        # the included files, at the same time.
        runs = [subprocess.Popen(["xacro", *option, name], cwd=folder, text=True,
                                 stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE)
                for option in ([], ["--deps"])]
        deadline = time.monotonic() + XACRO_SECONDS
        try:
            (output, errors), (deps, _) = (
                run.communicate(timeout=max(deadline - time.monotonic(), 0)) for run in runs)
        except subprocess.TimeoutExpired as error:
            for run in runs:
                run.kill()
                run.communicate()
            raise AssemblyError(f"xacro took longer than {XACRO_SECONDS} seconds") from error
        if runs[0].returncode != 0:
            raise AssemblyError(f"xacro failed: {errors.strip()}")
    if runs[1].returncode == 0:
        stamps = _stamps(deps.split())
        with _kept_lock:
            _kept[key] = (stamps, output)
            _kept.move_to_end(key)
            while len(_kept) > KEEP:
                _kept.popitem(last=False)
    return output
