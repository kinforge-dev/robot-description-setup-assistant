"""Read meshes and measure whether faces are missing. Needs only numpy."""
import gzip
import xml.etree.ElementTree as ET

import numpy as np

SIZE = 320  # pixels per side of each picture
WINDOW = 9  # a gap narrower than this many pixels counts as a hole
DEPTH = 0.03  # how much deeper than its surroundings, relative to the mesh size
VIEWS = ((1, .3, .2), (-1, .2, .3), (.2, 1, .3), (.3, -1, .2), (.2, .3, 1), (.3, .2, -1))


def read(path):
    """Return (vertices, triangles as vertex indices) of a .dae or .stl file."""
    data = path.read_bytes()
    if data[:2] == b"\x1f\x8b":
        data = gzip.decompress(data)
    return _read_stl(data) if path.suffix.lower() == ".stl" else _read_dae(data)


def _read_stl(data):
    count = int.from_bytes(data[80:84], "little")
    if len(data) == 84 + 50 * count:
        kind = np.dtype([("normal", "<f4", 3), ("corners", "<f4", (3, 3)), ("extra", "<u2")])
        points = np.frombuffer(data, kind, offset=84)["corners"].reshape(-1, 3)
    else:
        lines = (line.split() for line in data.decode().splitlines())
        points = np.array([w[1:4] for w in lines if w and w[0] == "vertex"], float)
    return points.astype(float), np.arange(len(points)).reshape(-1, 3)


def _placed(node, matrix):
    """Yield (geometry id, matrix) for every geometry the scene shows."""
    for kind in ("translate", "rotate", "scale", "lookat", "skew"):
        assert node.find("{*}" + kind) is None, f"<{kind}> is not supported"
    for own in node.findall("{*}matrix"):
        matrix = matrix @ np.array(own.text.split(), float).reshape(4, 4)
    for geometry in node.findall("{*}instance_geometry"):
        yield geometry.get("url")[1:], matrix
    for child in node.findall("{*}node"):
        yield from _placed(child, matrix)


def _read_dae(data):
    """Like RViz, apply the matrices of the scene and the unit, but not the up axis."""
    root = ET.fromstring(data)
    unit = root.find("{*}asset/{*}unit")
    scale = np.diag([float(unit.get("meter", 1)) if unit is not None else 1.0] * 3 + [1])
    meshes = {g.get("id"): g.find("{*}mesh") for g in root.findall(".//{*}geometry")}
    vertices, faces, offset = [], [], 0
    shown = [p for scene in root.findall(".//{*}visual_scene") for p in _placed(scene, scale)]
    for name, matrix in shown:
        mesh = meshes[name]
        arrays = {
            source.get("id"): np.array(source.find("{*}float_array").text.split(), float)
            for source in mesh.findall("{*}source")
            if source.find("{*}float_array") is not None
        }
        where = {
            v.get("id"): i.get("source")[1:]
            for v in mesh.findall("{*}vertices")
            for i in v.findall("{*}input")
            if i.get("semantic") == "POSITION"
        }
        for part in list(mesh.findall("{*}triangles")) + list(mesh.findall("{*}polylist")):
            inputs = part.findall("{*}input")
            vertex = next(i for i in inputs if i.get("semantic") == "VERTEX")
            stride = 1 + max(int(i.get("offset")) for i in inputs)
            index = np.array(" ".join(p.text or "" for p in part.findall("{*}p")).split(), int)
            index = index.reshape(-1, stride)[:, int(vertex.get("offset"))]
            if part.find("{*}vcount") is not None:
                sizes = np.array(part.find("{*}vcount").text.split(), int)
                assert (sizes == 3).all(), "polygons that are not triangles"
            points = arrays[where[vertex.get("source")[1:]]].reshape(-1, 3)
            vertices.append(points @ matrix[:3, :3].T + matrix[:3, 3])
            faces.append(index.reshape(-1, 3) + offset)
            offset += len(points)
    return np.concatenate(vertices), np.concatenate(faces)


def clean(vertices, faces):
    """Merge equal vertices; drop empty triangles and copies, flipped ones included."""
    span = np.ptp(vertices, axis=0).max() or 1.0
    _, first, index = np.unique(
        np.round(vertices / span, 6), axis=0, return_index=True, return_inverse=True
    )
    faces = np.sort(index.reshape(-1)[faces], axis=1)
    faces = faces[(faces[:, 0] != faces[:, 1]) & (faces[:, 1] != faces[:, 2])]
    return vertices[first], np.unique(faces, axis=0)


def open_edges(vertices, faces):
    """Share of the edge length that belongs to one triangle only."""
    edges = np.concatenate([faces[:, [0, 1]], faces[:, [1, 2]], faces[:, [0, 2]]])
    edges, count = np.unique(edges, axis=0, return_counts=True)
    length = np.linalg.norm(vertices[edges[:, 0]] - vertices[edges[:, 1]], axis=1)
    return length[count == 1].sum() / length.sum()


def _depth_picture(points, faces):
    """Distance to the surface per pixel; inf where there is none."""
    corners = points[faces]
    sides = np.linalg.norm(np.roll(corners, -1, axis=1)[..., :2] - corners[..., :2], axis=2)
    # Put the longest side between a and b, then cover each triangle with rows of points
    # along it. Points and rows are 0.7 pixels apart, so that no pixel is missed.
    order = (sides.argmax(axis=1)[:, None] + np.arange(3)) % 3
    a, b, c = np.moveaxis(np.take_along_axis(corners, order[..., None], axis=1), 1, 0)
    longest = sides.max(axis=1)
    (ux, uy), (vx, vy) = (b - a)[:, :2].T, (c - a)[:, :2].T
    double_area = np.abs(ux * vy - uy * vx)
    columns, rows = (
        2 ** np.ceil(np.log2(np.maximum(length / 0.7, 1))).astype(int)
        for length in (longest, double_area / np.maximum(longest, 1e-9))
    )
    picture = np.full(SIZE * SIZE, np.inf)
    for n, k in np.unique(np.stack([columns, rows], axis=1), axis=0):
        t, s = (g.reshape(-1, 1) for g in np.meshgrid(np.linspace(0, 1, n + 1),
                                                      np.linspace(0, 1, k + 1)))
        weights = np.hstack([(1 - s) * (1 - t), (1 - s) * t, s])
        chosen = np.flatnonzero((columns == n) & (rows == k))
        for part in np.array_split(chosen, len(chosen) * len(t) // 1_000_000 + 1):
            p = np.einsum("pc,tcx->tpx", weights, np.stack([a[part], b[part], c[part]], 1))
            p = p.reshape(-1, 3)
            p = p[np.argsort(-p[:, 2])]  # nearest last, so that it stays
            pixel = p[:, 1].astype(int) * SIZE + p[:, 0].astype(int)
            nearest = np.full(SIZE * SIZE, np.inf)
            nearest[pixel] = p[:, 2]
            picture = np.minimum(picture, nearest)
    return picture.reshape(SIZE, SIZE)


def _slide(picture, pick):
    """Smallest or largest value in the window around each pixel."""
    for axis in (0, 1):
        pad = [(0, 0), (0, 0)]
        pad[axis] = (WINDOW // 2, WINDOW // 2)
        padded = np.pad(picture, pad, mode="edge")
        windows = np.lib.stride_tricks.sliding_window_view(padded, WINDOW, axis=axis)
        picture = pick(windows, axis=-1)
    return picture


def hole_share(vertices, faces):
    """Share of the visible surface that is small holes, over six views."""
    points = vertices[np.unique(faces)]
    centre = (points.min(axis=0) + points.max(axis=0)) / 2
    diagonal = np.linalg.norm(np.ptp(points, axis=0))
    holes = surface = 0
    for view in VIEWS:
        z = -np.array(view) / np.linalg.norm(view)
        x = np.cross(z, (0, 0, 1) if abs(z[2]) < .8 else (0, 1, 0))
        x /= np.linalg.norm(x)
        turned = (vertices - centre) @ np.stack([x, np.cross(z, x), z]).T
        used = turned[np.unique(faces)]
        low, size = used.min(axis=0), np.ptp(used, axis=0)[:2].max()
        scale = (SIZE - 2 * WINDOW - 1) / size
        turned = (turned - low) * scale + (WINDOW, WINDOW, 0)
        picture = np.minimum(_depth_picture(turned, faces), 1e9)
        closed = _slide(_slide(picture, np.min), np.max)
        holes += (picture - closed > DEPTH * diagonal * scale).sum()
        surface += (closed < 1e8).sum()
    return holes / surface
