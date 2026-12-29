#!/usr/bin/env python3
"""Draw the start screen animation: a video for each theme in frontend/resources
(start-robots-light.mp4, start-robots-dark.mp4) and its last frame, start-robots.webp,
which shows when motion is reduced. Needs ffmpeg.

The scene loads the models and meshes of the website. Copy them into a folder, then serve
the scene and draw it:

    cd frontend
    python3 start-animation/render.py --fetch /tmp/start-animation
    START_ANIMATION_FILES=/tmp/start-animation npx vite --config start-animation/vite.config.ts &
    python3 start-animation/render.py http://localhost:5199

The robots, their poses, the letters and the timing are in timeline.ts.
"""
from __future__ import annotations

import argparse
import io
import json
import re
import subprocess
import tempfile
import urllib.request
from pathlib import Path

from PIL import Image
from playwright.sync_api import sync_playwright

HERE = Path(__file__).resolve().parent
RESOURCES = HERE.parent / "resources"
WEBSITE = "https://sshaizkhan.github.io/robot-description-setup-assistant/"
VIEW = 1200  # pixels, square, before cutting to the robots and letters
FPS = 20
WIDTH = 900  # of the pictures
# The color of the page (--paper in src/index.css) and of the letters, for each theme.
THEMES = {
    "light": ("#f5f6f6", (34, 160, 90, 0.4)),
    "dark": ("#101315", (60, 196, 122, 0.4)),
}
STILL_LETTERS = (40, 170, 100, 0.42)  # the still picture is for both themes


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base", nargs="?", help="address of the served scene")
    parser.add_argument("--fetch", type=Path, help="copy the models of the scene into this folder")
    parser.add_argument("--chromium", help="path of a browser to use instead of Playwright's")
    parser.add_argument(
        "--crf", type=int, default=24, help="quality of the videos, lower is better"
    )
    parser.add_argument("--frames", type=Path, help="keep the frames here, or use the ones there")
    args = parser.parse_args()
    if args.fetch:
        fetch(args.fetch)
        return

    if args.frames and any(args.frames.glob("r*.png")):
        frames = [
            (
                Image.open(r).convert("RGBA"),
                Image.open(r.with_name("l" + r.name[1:])).convert("RGBA"),
            )
            for r in sorted(args.frames.glob("r*.png"))
        ]
    else:
        frames = draw(args.base, args.chromium)
        if args.frames:
            args.frames.mkdir(parents=True, exist_ok=True)
            for i, (robots, letters) in enumerate(frames):
                robots.save(args.frames / f"r{i:04}.png")
                letters.save(args.frames / f"l{i:04}.png")
    write(frames, args.crf)


def fetch(folder: Path) -> None:
    """The models of timeline.ts and their visual meshes, as the website has them."""
    def get(path: str) -> bytes:
        target = folder / path
        if not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            with urllib.request.urlopen(WEBSITE + path) as response:
                target.write_bytes(response.read())
        return target.read_bytes()

    optimized = json.loads(get("meshes-opt/manifest.json"))["meshes"]
    for name in ("draco_decoder.js", "draco_decoder.wasm", "draco_wasm_wrapper.js"):
        get(f"draco/{name}")
    for model in re.findall(r'model: "([^"]+)"', (HERE / "timeline.ts").read_text()):
        urdf = get(f"data/models/{model}.urdf").decode()
        visuals = "".join(re.findall(r"<visual.*?</visual>", urdf, re.DOTALL))
        for mesh in sorted(set(re.findall(r'filename="package://([^"]+)"', visuals))):
            get(f"meshes-opt/{optimized[mesh]}" if mesh in optimized else f"meshes/{mesh}")
        print(model)


Frame = tuple[Image.Image, Image.Image]  # the robots and the letters


def draw(base: str, chromium: str | None) -> list[Frame]:
    """Every frame of the animation, at VIEW pixels."""
    frames: list[Frame] = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            executable_path=chromium,
            args=["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"],
        )
        page = browser.new_page(viewport={"width": VIEW, "height": VIEW})
        page.goto(base)
        page.evaluate("window.ready")
        duration = page.evaluate("import('/timeline.ts').then((m) => m.DURATION)")
        count = round(duration * FPS) + 1
        for i in range(count):
            layers = []
            for layer in ("robots", "letters"):
                page.evaluate("([s, layer]) => window.drawFrame(s, layer)", [i / FPS, layer])
                png = page.screenshot(omit_background=True)
                layers.append(Image.open(io.BytesIO(png)).convert("RGBA"))
            frames.append((layers[0], layers[1]))
            print(f"\rframe {i + 1}/{count}", end="", flush=True)
        print()
        browser.close()
    return frames


def paint(letters: Image.Image, color: tuple[int, int, int, float]) -> Image.Image:
    """The letters, drawn in black, in a color."""
    r, g, b, opacity = color
    painted = Image.new("RGBA", letters.size, (r, g, b, 0))
    painted.putalpha(letters.getchannel("A").point(lambda a: round(a * opacity)))
    return painted


def write(layers: list[Frame], crf: int) -> None:
    # Everything that is drawn in any frame, with room around it for the soft edge of the video.
    box = None
    for robots, letters in layers:
        for image in (robots, letters):
            b = image.getchannel("A").point(lambda a: 255 * (a > 8)).getbbox()
            if b:
                box = b if box is None else (
                    min(box[0], b[0]), min(box[1], b[1]), max(box[2], b[2]), max(box[3], b[3]))
    margin = 60
    box = (max(0, box[0] - margin), max(0, box[1] - margin),
           min(VIEW, box[2] + margin), min(VIEW, box[3] + margin))
    height = round(WIDTH * (box[3] - box[1]) / (box[2] - box[0]) / 2) * 2

    def frame(robots: Image.Image, letters: Image.Image, color, paper=None) -> Image.Image:
        image = Image.new("RGBA", robots.size, paper or (0, 0, 0, 0))
        image.alpha_composite(paint(letters, color))
        image.alpha_composite(robots)
        return image.crop(box).resize((WIDTH, height), Image.LANCZOS)

    # The still picture is the last frame, on no background, for both themes.
    frame(*layers[-1], STILL_LETTERS).save(RESOURCES / "start-robots.webp", quality=85, method=6)
    # A video is much smaller than an animated picture, but has no transparent background:
    # one for each theme, on the color of its page.
    for theme, (paper, color) in THEMES.items():
        with tempfile.TemporaryDirectory() as folder:
            for i, (robots, letters) in enumerate(layers):
                frame(robots, letters, color, paper).convert("RGB").save(f"{folder}/{i:04}.png")
            subprocess.run(
                ["ffmpeg", "-loglevel", "error", "-y", "-framerate", str(FPS),
                 "-i", f"{folder}/%04d.png",
                 "-vf", "scale=out_color_matrix=bt709:out_range=tv",
                 "-c:v", "libx264", "-preset", "veryslow", "-crf", str(crf),
                 "-pix_fmt", "yuv420p", "-colorspace", "bt709", "-color_primaries", "bt709",
                 "-color_trc", "bt709", "-color_range", "tv", "-movflags", "+faststart", "-an",
                 str(RESOURCES / f"start-robots-{theme}.mp4")],
                check=True,
            )
    for path in sorted(RESOURCES.glob("start-robots*")):
        print(path.name, path.stat().st_size // 1024, "KiB")
    print("size", WIDTH, height)


if __name__ == "__main__":
    main()
