"""A small software rasterizer: triangles and lines to an RGB image, with numpy and no GPU.

It runs where the MCP server runs, headless, with no display, OpenGL or browser. Triangles are
drawn with a depth buffer and flat, two-sided shading; they are bucketed by their size on the
screen, so that every bucket is drawn with array operations instead of a loop over triangles.
The image is drawn at twice its size and averaged down, which smooths the edges.
"""
from __future__ import annotations

import math
import struct
import zlib
from dataclasses import dataclass
from typing import Any

import numpy as np

BACKGROUND = (0.97, 0.97, 0.98)
SUPERSAMPLE = 2
BATCH = 4_000_000  # candidate pixels in one array operation, to bound memory


@dataclass(frozen=True)
class Camera:
    eye: tuple[float, float, float]
    target: tuple[float, float, float]
    up: tuple[float, float, float]
    fov_deg: float
    width: int
    height: int

    def axes(self) -> tuple[Any, Any, Any]:
        """Right, up and forward unit vectors of the view."""
        forward = np.subtract(self.target, self.eye)
        forward = forward / np.linalg.norm(forward)
        right = np.cross(forward, self.up)
        if np.linalg.norm(right) < 1e-9:  # looking along up: any right will do
            right = np.cross(forward, (0.0, 1.0, 0.0))
        right = right / np.linalg.norm(right)
        return right, np.cross(right, forward), forward


def look_at(target: Any, azimuth_deg: float, elevation_deg: float, distance: float,
            fov_deg: float, width: int, height: int) -> Camera:
    """A camera on a sphere round target: azimuth from +X towards +Y, elevation above XY."""
    az, el = math.radians(azimuth_deg), math.radians(elevation_deg)
    direction = (math.cos(el) * math.cos(az), math.cos(el) * math.sin(az), math.sin(el))
    eye = tuple(float(t + distance * d) for t, d in zip(target, direction, strict=True))
    up = (0.0, 0.0, 1.0) if abs(elevation_deg) < 89.9 else (-math.cos(az), -math.sin(az), 0.0)
    return Camera(eye=eye, target=tuple(float(t) for t in target), up=up,  # type: ignore[arg-type]
                  fov_deg=fov_deg, width=width, height=height)


def fit_distance(points: Any, target: Any, fov_deg: float, width: int, height: int) -> float:
    """How far the camera must be for a sphere round target through every point to fit."""
    radius = float(np.max(np.linalg.norm(points - np.asarray(target), axis=1))) if len(points) \
        else 0.5
    narrow = math.radians(fov_deg) * min(1.0, width / height)
    return max(radius, 0.05) / math.sin(narrow / 2) * 1.05


class Canvas:
    """Colour and depth at SUPERSAMPLE times the size of the image."""

    def __init__(self, camera: Camera) -> None:
        self.camera = camera
        self.w, self.h = camera.width * SUPERSAMPLE, camera.height * SUPERSAMPLE
        self.colour = np.empty((self.h, self.w, 3))
        self.colour[:] = BACKGROUND
        self.right, self.up, self.forward = camera.axes()
        self.eye = np.asarray(camera.eye)
        self.focal = (self.h / 2) / math.tan(math.radians(camera.fov_deg) / 2)

    def project(self, points: Any) -> tuple[Any, Any, Any]:
        """Screen x, y (pixels of the canvas) and depth along the view of world points."""
        rel = points - self.eye
        x, y, z = rel @ self.right, rel @ self.up, rel @ self.forward
        safe = np.where(z > 1e-6, z, 1e-6)
        return self.w / 2 + self.focal * x / safe, self.h / 2 - self.focal * y / safe, z

    # Triangles --------------------------------------------------------------------------

    def triangles(self, tris: Any) -> tuple[Any, Any]:
        """The front-most triangle of each pixel: (depth, index), index -1 where none."""
        depth = np.full(self.h * self.w, np.inf)
        index = np.full(self.h * self.w, -1, dtype=np.int64)
        if len(tris) == 0:
            return depth.reshape(self.h, self.w), index.reshape(self.h, self.w)
        sx, sy, sz = self.project(tris.reshape(-1, 3))
        sx, sy, sz = sx.reshape(-1, 3), sy.reshape(-1, 3), sz.reshape(-1, 3)
        keep = np.all(sz > 1e-3, axis=1)
        x0 = np.clip(np.floor(sx.min(axis=1) - 0.5), 0, self.w - 1).astype(np.int64)
        x1 = np.clip(np.ceil(sx.max(axis=1) - 0.5), 0, self.w - 1).astype(np.int64)
        y0 = np.clip(np.floor(sy.min(axis=1) - 0.5), 0, self.h - 1).astype(np.int64)
        y1 = np.clip(np.ceil(sy.max(axis=1) - 0.5), 0, self.h - 1).astype(np.int64)
        keep &= (sx.max(axis=1) >= 0) & (sx.min(axis=1) < self.w)
        keep &= (sy.max(axis=1) >= 0) & (sy.min(axis=1) < self.h)
        size = np.maximum(x1 - x0, y1 - y0) + 1
        area = (sx[:, 1] - sx[:, 0]) * (sy[:, 2] - sy[:, 0]) - \
            (sx[:, 2] - sx[:, 0]) * (sy[:, 1] - sy[:, 0])
        keep &= np.abs(area) > 1e-12
        bucket = 1
        while True:
            chosen = np.nonzero(keep & (size <= bucket) & (size > bucket // 2))[0]
            per = max(1, BATCH // (bucket * bucket))
            for start in range(0, len(chosen), per):
                self._draw(chosen[start:start + per], bucket, sx, sy, sz, area, x0, y0,
                           depth, index)
            if bucket >= max(self.w, self.h):
                break
            bucket *= 2
        return depth.reshape(self.h, self.w), index.reshape(self.h, self.w)

    def _draw(self, which: Any, k: int, sx: Any, sy: Any, sz: Any, area: Any, x0: Any, y0: Any,
              depth: Any, index: Any) -> None:
        dx, dy = np.meshgrid(np.arange(k), np.arange(k))
        px = x0[which, None] + dx.ravel()[None, :]
        py = y0[which, None] + dy.ravel()[None, :]
        cx, cy = px + 0.5, py + 0.5
        ax, ay = sx[which], sy[which]
        a = area[which, None]
        w0 = ((ax[:, 1, None] - cx) * (ay[:, 2, None] - cy) -
              (ax[:, 2, None] - cx) * (ay[:, 1, None] - cy)) / a
        w1 = ((ax[:, 2, None] - cx) * (ay[:, 0, None] - cy) -
              (ax[:, 0, None] - cx) * (ay[:, 2, None] - cy)) / a
        w2 = 1 - w0 - w1
        inside = (w0 >= 0) & (w1 >= 0) & (w2 >= 0) & (px < self.w) & (py < self.h)
        if not inside.any():
            return
        z = sz[which]
        inverse = w0 / z[:, 0, None] + w1 / z[:, 1, None] + w2 / z[:, 2, None]
        rows, cols = np.nonzero(inside)
        pixel = py[rows, cols] * self.w + px[rows, cols]
        d = 1 / inverse[rows, cols]
        tri = which[rows]
        order = np.lexsort((d, pixel))
        pixel, d, tri = pixel[order], d[order], tri[order]
        first = np.ones(len(pixel), dtype=bool)
        first[1:] = pixel[1:] != pixel[:-1]
        pixel, d, tri = pixel[first], d[first], tri[first]
        nearer = d < depth[pixel]
        depth[pixel[nearer]] = d[nearer]
        index[pixel[nearer]] = tri[nearer]

    def shade(self, tris: Any, colours: Any, index: Any, alpha: float = 1.0) -> None:
        """Paint each pixel with the colour of its triangle, lit from near the eye."""
        if len(tris) == 0:
            return
        normal = np.cross(tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0])
        normal /= np.maximum(np.linalg.norm(normal, axis=1, keepdims=True), 1e-18)
        light = -(self.forward * 0.8 + self.up * 0.45 - self.right * 0.25)
        light /= np.linalg.norm(light)
        lit = 0.38 + 0.62 * np.abs(normal @ light)
        rgb = np.clip(colours * lit[:, None], 0, 1)
        hit = index >= 0
        if alpha >= 1:
            self.colour[hit] = rgb[index[hit]]
        else:
            self.colour[hit] = (1 - alpha) * self.colour[hit] + alpha * rgb[index[hit]]

    # Lines ------------------------------------------------------------------------------

    def line(self, a: Any, b: Any, colour: Any, width_px: float = 2.0,
             depth: Any | None = None) -> None:
        """A segment in world coordinates; with depth, hidden where a surface is nearer."""
        (ax, bx), (ay, by), (az, bz) = self.project(np.array([a, b]))
        if az <= 1e-3 or bz <= 1e-3:
            return
        steps = int(max(abs(bx - ax), abs(by - ay))) + 2
        t = np.linspace(0, 1, steps)
        xs, ys = ax + (bx - ax) * t, ay + (by - ay) * t
        zs = 1 / ((1 - t) / az + t / bz)
        r = max(1, int(round(width_px * SUPERSAMPLE / 2)))
        for ox in range(-r + 1, r):
            for oy in range(-r + 1, r):
                px, py = (xs + ox).astype(np.int64), (ys + oy).astype(np.int64)
                ok = (px >= 0) & (px < self.w) & (py >= 0) & (py < self.h)
                if depth is not None:
                    ok[ok] &= zs[ok] <= depth[py[ok], px[ok]] + 1e-3
                self.colour[py[ok], px[ok]] = colour

    def border(self, colour: Any, thickness_px: int = 6) -> None:
        """A frame round the image, as the mark of a partial preview."""
        t = thickness_px * SUPERSAMPLE
        self.colour[:t], self.colour[-t:] = colour, colour
        self.colour[:, :t], self.colour[:, -t:] = colour, colour

    def image(self) -> Any:
        """The canvas averaged down to the camera's size, as uint8 RGB."""
        s = SUPERSAMPLE
        small = self.colour.reshape(self.camera.height, s, self.camera.width, s, 3).mean(
            axis=(1, 3))
        return np.round(np.clip(small, 0, 1) * 255).astype(np.uint8)


def png(rgb: Any) -> bytes:
    """An 8-bit RGB PNG, with only the standard library: the same pixels give the same bytes."""
    height, width, _ = rgb.shape
    raw = b"".join(b"\x00" + rgb[row].tobytes() for row in range(height))

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + \
            struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    return (b"\x89PNG\r\n\x1a\n" +
            chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)) +
            chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))
