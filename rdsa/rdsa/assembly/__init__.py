"""Join a base, an arm and an end-effector into one robot description.

The result is a xacro file that calls the macro of each part. The 3D view shows it and the
downloaded package contains it, so both are the same robot.
"""
from __future__ import annotations

import hashlib
import math
import re
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from xml.sax.saxutils import quoteattr

from rdsa.catalog import Part

from .meshes import mesh_contents, mesh_problems, package_paths
from .tree import tree_problems

ORDER = ("base", "arm", "end_effector")


class AssemblyError(ValueError):
    """Parts that do not go together, or a description that is not a robot."""


@dataclass(frozen=True)
class Assembly:
    parts: tuple[Part, ...]  # from the floor up
    # Degrees by part id: how far a part is turned about the z axis of the flange below it.
    turns: tuple[tuple[str, float], ...] = ()

    @classmethod
    def of(cls, *parts: Part, turns: dict[str, float] | None = None) -> "Assembly":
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
        return cls(tuple(sorted(parts, key=lambda part: ORDER.index(part.type))),
                   tuple(sorted(kept)))

    @property
    def id(self) -> str:
        """The arm comes first, such as ur3_robotiq_2f85_pedestal_small."""
        first = sorted(self.parts, key=lambda p: ("arm", "end_effector", "base").index(p.type))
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
        turns = dict(self.turns)
        for part in self.parts:
            if part.id in turns:
                # A link of its own, so that the turn is about the flange whatever the part's
                # own origin. As frontend/src/custom.ts joinWithFrames does.
                turned = f"$(arg prefix){part.id}_turn"
                yaw = f"0 0 {math.radians(turns[part.id]):.6g}"
                lines += [
                    "",
                    f"  <link name={quoteattr(turned)}/>",
                    f"  <joint name={quoteattr(f'{turned}_joint')} type=\"fixed\">",
                    f"    <parent link={quoteattr(parent)}/>",
                    f"    <child link={quoteattr(turned)}/>",
                    f"    <origin xyz=\"0 0 0\" rpy={quoteattr(yaw)}/>",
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

    def urdf(self) -> str:
        """The description after xacro, as robot_state_publisher gets it."""
        return expand(self.xacro())


def revision(urdf: str) -> str:
    """Names this model and its meshes: a mesh changed in its file gives a new revision.

    Comments, white space and the order of attributes do not count.
    """
    digest = hashlib.sha256(ET.canonicalize(urdf, strip_text=True).encode())
    for address, content in mesh_contents(urdf):
        digest.update(f"\0{address}\0{content}".encode())
    return digest.hexdigest()[:16]


def expand(text: str) -> str:
    """Run xacro. The result is one tree that starts at the link "world", and has all meshes.

    Not kept in memory: the text says nothing about the files it includes, which can change.
    """
    with tempfile.TemporaryDirectory() as folder:
        name = "robot.urdf.xacro"
        Path(folder, name).write_text(text, encoding="utf-8")
        try:
            # In the folder, because xacro writes the path it gets into the result.
            result = subprocess.run(["xacro", name], cwd=folder, capture_output=True, text=True,
                                    timeout=30, stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired as error:
            raise AssemblyError("xacro took longer than 30 seconds") from error
    if result.returncode != 0:
        raise AssemblyError(f"xacro failed: {result.stderr.strip()}")
    problems = tree_problems(result.stdout)
    if problems:
        raise AssemblyError(f"the parts do not form one robot: {'; '.join(problems)}")
    urdf = package_paths(result.stdout)
    problems = mesh_problems(urdf)
    if problems:
        raise AssemblyError(f"meshes are missing: {'; '.join(problems)}")
    return urdf
