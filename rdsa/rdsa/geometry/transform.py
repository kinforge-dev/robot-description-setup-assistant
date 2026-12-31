"""4x4 rigid transforms for geometry placement, as URDF reads them (R = Rz Ry Rx)."""
from __future__ import annotations

import math

from rdsa.contracts.spec import Transform, quaternion, rpy

Matrix4 = tuple[tuple[float, float, float, float], ...]
IDENTITY: Matrix4 = tuple(tuple(1.0 if i == j else 0.0 for j in range(4))  # type: ignore
                          for i in range(4))


def _rotation(q: tuple[float, float, float, float]) -> tuple[tuple[float, ...], ...]:
    x, y, z, w = q
    return ((1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)),
            (2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)),
            (2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)))


def from_transform(t: Transform) -> Matrix4:
    q = t.quaternion_xyzw if t.quaternion_xyzw is not None else quaternion(t.rpy())
    r = _rotation(q)
    return tuple((*r[i], float(t.translation_m[i])) for i in range(3)) + (  # type: ignore
        (0.0, 0.0, 0.0, 1.0),)


def multiply(a: Matrix4, b: Matrix4) -> Matrix4:
    return tuple(tuple(sum(a[i][k] * b[k][j] for k in range(4)) for j in range(4))  # type: ignore
                 for i in range(4))


def invert(m: Matrix4) -> Matrix4:
    """Of a rigid transform: R^T and -R^T t."""
    r = [[m[j][i] for j in range(3)] for i in range(3)]
    t = [-sum(r[i][k] * m[k][3] for k in range(3)) for i in range(3)]
    return tuple((*r[i], t[i]) for i in range(3)) + ((0.0, 0.0, 0.0, 1.0),)  # type: ignore


def apply(m: Matrix4, p: tuple[float, float, float]) -> tuple[float, float, float]:
    return tuple(m[i][0] * p[0] + m[i][1] * p[1] + m[i][2] * p[2] + m[i][3]  # type: ignore
                 for i in range(3))


def _quaternion(m: Matrix4) -> tuple[float, float, float, float]:
    trace = m[0][0] + m[1][1] + m[2][2]
    if trace > 0:
        s = 2 * math.sqrt(trace + 1)
        q = ((m[2][1] - m[1][2]) / s, (m[0][2] - m[2][0]) / s, (m[1][0] - m[0][1]) / s, s / 4)
    elif m[0][0] > m[1][1] and m[0][0] > m[2][2]:
        s = 2 * math.sqrt(1 + m[0][0] - m[1][1] - m[2][2])
        q = (s / 4, (m[0][1] + m[1][0]) / s, (m[0][2] + m[2][0]) / s, (m[2][1] - m[1][2]) / s)
    elif m[1][1] > m[2][2]:
        s = 2 * math.sqrt(1 + m[1][1] - m[0][0] - m[2][2])
        q = ((m[0][1] + m[1][0]) / s, s / 4, (m[1][2] + m[2][1]) / s, (m[0][2] - m[2][0]) / s)
    else:
        s = 2 * math.sqrt(1 + m[2][2] - m[0][0] - m[1][1])
        q = ((m[0][2] + m[2][0]) / s, (m[1][2] + m[2][1]) / s, s / 4, (m[1][0] - m[0][1]) / s)
    norm = math.sqrt(sum(v * v for v in q))
    q = tuple(v / norm for v in q)  # type: ignore[assignment]
    return q if q[3] >= 0 else tuple(-v for v in q)  # type: ignore[return-value]


def to_transform(m: Matrix4) -> Transform:
    q = _quaternion(m)
    return Transform(translation_m=(m[0][3], m[1][3], m[2][3]), rpy_rad=rpy(q),
                     quaternion_xyzw=q)
