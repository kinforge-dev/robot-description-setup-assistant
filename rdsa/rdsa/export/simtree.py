"""The link tree of a ResolvedModel, as the simulator exporters need it (#253, #255).

Plain Python, as rdsa.export.kinematics: a transform is (R, p), a rotation matrix by rows and a
translation in metres. Nothing here rounds.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

from rdsa.contracts.diagnostics import Diagnostic, DiagnosticError
from rdsa.contracts.model import Joint, Link, Origin, ResolvedModel
from rdsa.export.kinematics import IDENTITY, Matrix, Vector, axis_matrix, quaternion, rpy_matrix

Transform = tuple[Matrix, Vector]
ONE: Transform = (IDENTITY, (0.0, 0.0, 0.0))
MOVING = ("revolute", "continuous", "prismatic")


def mul(a: Transform, b: Transform) -> Transform:
    (ra, pa), (rb, pb) = a, b
    rotation = tuple(tuple(sum(ra[i][k] * rb[k][j] for k in range(3)) for j in range(3))
                     for i in range(3))
    moved = tuple(sum(ra[i][k] * pb[k] for k in range(3)) + pa[i] for i in range(3))
    return rotation, moved  # type: ignore[return-value]


def inverse(a: Transform) -> Transform:
    r, p = a
    rt = tuple(tuple(r[j][i] for j in range(3)) for i in range(3))
    return rt, tuple(-sum(rt[i][k] * p[k] for k in range(3)) for i in range(3))  # type: ignore


def of_origin(origin: Origin) -> Transform:
    return rpy_matrix(*origin.rpy), tuple(origin.xyz)  # type: ignore[return-value]


def wxyz(r: Matrix) -> tuple[float, float, float, float]:
    x, y, z, w = quaternion(r)
    return w, x, y, z


def motion(joint: Joint, q: float) -> Transform:
    """Of a joint at position q, in its child frame."""
    if joint.type in ("revolute", "continuous"):
        return axis_matrix(joint.axis or (1.0, 0.0, 0.0), q), (0.0, 0.0, 0.0)
    if joint.type == "prismatic":
        axis = joint.axis or (1.0, 0.0, 0.0)
        norm = math.sqrt(sum(v * v for v in axis))
        return IDENTITY, tuple(v / norm * q for v in axis)  # type: ignore[return-value]
    return ONE


def fmt(values, digits: int = 12) -> str:
    """Numbers for XML: full precision, no -0."""
    out = []
    for value in values:
        text = f"{float(value):.{digits}g}"
        out.append("0" if text in ("-0", "0") else text)
    return " ".join(out)


@dataclass(frozen=True)
class Tree:
    model: ResolvedModel
    root: str
    parent_joint: dict[str, Joint]  # by child link
    children: dict[str, list[Joint]]  # by parent link, in model order
    links: dict[str, Link]

    def order(self) -> list[str]:
        """The links from the root down, parents first."""
        found, todo = [], [self.root]
        while todo:
            link = todo.pop(0)
            found.append(link)
            todo.extend(joint.child for joint in self.children.get(link, ()))
        return found

    def world_at(self, values: dict[str, float] | None = None) -> dict[str, Transform]:
        """Every link in the root frame; mimic joints follow their joint."""
        values = values or {}
        poses = {self.root: ONE}
        for link in self.order()[1:]:
            joint = self.parent_joint[link]
            q = position(joint, values)
            poses[link] = mul(mul(poses[joint.parent], of_origin(joint.origin)),
                              motion(joint, q))
        return poses


def position(joint: Joint, values: dict[str, float]) -> float:
    if joint.mimic is not None:
        return values.get(joint.mimic.joint, 0.0) * joint.mimic.multiplier + joint.mimic.offset
    return values.get(joint.name, 0.0)


def tree(model: ResolvedModel) -> Tree:
    joints = model.tree_joints()  # a joint that closes a loop is not an edge (#471)
    parent_joint = {joint.child: joint for joint in joints}
    children: dict[str, list[Joint]] = {}
    for joint in joints:
        children.setdefault(joint.parent, []).append(joint)
    links = {link.name: link for link in model.links}
    roots = [name for name in links if name not in parent_joint]
    if len(roots) != 1:
        raise DiagnosticError([Diagnostic(
            code="KINEMATIC_TREE_INVALID", category="input", observed=roots,
            message=f"the model has {len(roots)} root links, not one",
            next_action="Export a model whose links form one tree.")])
    return Tree(model=model, root=roots[0], parent_joint=parent_joint, children=children,
                links=links)


def inertia_matrix(values: tuple[float, ...]) -> Matrix:
    ixx, ixy, ixz, iyy, iyz, izz = values
    return ((ixx, ixy, ixz), (ixy, iyy, iyz), (ixz, iyz, izz))


def rotate_inertia(r: Matrix, inertia: Matrix) -> Matrix:
    """R I R^T: a tensor given in the axes of R, in the parent's axes."""
    ri = tuple(tuple(sum(r[i][k] * inertia[k][j] for k in range(3)) for j in range(3))
               for i in range(3))
    return tuple(tuple(sum(ri[i][k] * r[j][k] for k in range(3)) for j in range(3))
                 for i in range(3))  # type: ignore[return-value]


def align(axis: Vector) -> tuple[str, Matrix]:
    """The token (X, Y or Z) and a rotation A with A @ token = axis, for runtimes that only
    turn about the axes of a joint frame (USD). The nearest token is chosen."""
    norm = math.sqrt(sum(v * v for v in axis))
    a = tuple(v / norm for v in axis)
    index = max(range(3), key=lambda i: abs(a[i]))
    token = "XYZ"[index]
    unit = tuple(1.0 if i == index else 0.0 for i in range(3))
    # Rotation taking unit to a: about unit x a by the angle between them.
    cross = (unit[1] * a[2] - unit[2] * a[1], unit[2] * a[0] - unit[0] * a[2],
             unit[0] * a[1] - unit[1] * a[0])
    dot = sum(u * v for u, v in zip(unit, a, strict=True))
    sin = math.sqrt(sum(c * c for c in cross))
    if sin < 1e-12:
        if dot > 0:
            return token, IDENTITY
        other = (0.0, 1.0, 0.0) if index != 1 else (1.0, 0.0, 0.0)  # 180 deg about another
        return token, axis_matrix(other, math.pi)
    return token, axis_matrix(cross, math.atan2(sin, dot))  # type: ignore[arg-type]
