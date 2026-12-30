#!/usr/bin/env python3
"""Make the README pictures of the start screen: docs/images/01-start-light.gif and -dark.gif.

Run render.py first, then serve the web page and run this:

    cd frontend
    npx vite --mode hosted --port 5300 &
    python3 start-animation/readme_gif.py http://localhost:5300

It takes a picture of the start screen without its video, then puts each frame of the video
in its place, with the same soft edges. Needs ffmpeg.
"""
from __future__ import annotations

import argparse
import subprocess
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image
from playwright.sync_api import sync_playwright

REPO = Path(__file__).resolve().parents[2]
VIEW = (1600, 853)
WIDTH = 800  # of the GIF
FPS = 12
HOLD = 3  # seconds on the last frame before it starts again


def soft_edges(width: int, height: int) -> Image.Image:
    """The mask of .start-robots-video in src/index.css: 10 % fades on each side."""
    def ramp(n: int) -> np.ndarray:
        t = np.arange(n) / n
        return np.clip(np.minimum(t, 1 - t) / 0.1, 0, 1)

    return Image.fromarray((np.outer(ramp(height), ramp(width)) * 255).astype("uint8"))


def page(base: str, theme: str, chromium: str | None) -> tuple[Image.Image, list[float]]:
    """The start screen without its video, and where the video is."""
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chromium)
        tab = browser.new_page(viewport={"width": VIEW[0], "height": VIEW[1]})
        tab.add_init_script(f"localStorage.setItem('rdsa-theme', '{theme}')")
        tab.goto(base)
        tab.wait_for_selector("video")
        tab.add_style_tag(content="video { visibility: hidden !important }")
        tab.wait_for_timeout(300)
        picture = tab.screenshot()
        box = tab.evaluate(
            "() => { const r = document.querySelector('video').getBoundingClientRect();"
            " return [r.x, r.y, r.width, r.height]; }"
        )
        browser.close()
    with tempfile.NamedTemporaryFile(suffix=".png") as file:
        file.write(picture)
        file.flush()
        return Image.open(file.name).convert("RGB"), box


def frames(video: Path, folder: str) -> list[Path]:
    subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-i", str(video),
         "-vf", f"fps={FPS},scale=in_color_matrix=bt709:in_range=tv,format=rgb24",
         f"{folder}/%04d.png"],
        check=True,
    )
    return sorted(Path(folder).glob("*.png"))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base", help="address of the served web page")
    parser.add_argument("--chromium", help="path of a browser to use instead of Playwright's")
    args = parser.parse_args()

    for theme in ("light", "dark"):
        screen, (x, y, w, h) = page(args.base, theme, args.chromium)
        x, y, w, h = round(x), round(y), round(w), round(h)
        paper = np.asarray(screen.getpixel((5, 5)), dtype=np.int16)
        mask = soft_edges(w, h)
        with tempfile.TemporaryDirectory() as raw, tempfile.TemporaryDirectory() as done:
            video = REPO / "frontend" / "resources" / f"start-robots-{theme}.mp4"
            for i, path in enumerate(frames(video, raw)):
                pixels = np.asarray(Image.open(path).convert("RGB")).astype(np.int16)
                # The decoder's page color differs a little from the page: move it onto the page.
                corner = pixels[:8, :8].reshape(-1, 3).mean(0).round().astype(np.int16)
                pixels = np.clip(pixels + paper - corner, 0, 255).astype("uint8")
                frame = Image.fromarray(pixels)
                # object-fit: contain
                scale = min(w / frame.width, h / frame.height)
                size = (round(frame.width * scale), round(frame.height * scale))
                layer = screen.crop((x, y, x + w, y + h))
                layer.paste(frame.resize(size, Image.LANCZOS),
                            ((w - size[0]) // 2, (h - size[1]) // 2))
                image = screen.copy()
                image.paste(layer, (x, y), mask)
                height = round(VIEW[1] * WIDTH / VIEW[0])
                image.resize((WIDTH, height), Image.LANCZOS).save(f"{done}/{i:04}.png")
            out = REPO / "docs" / "images" / f"01-start-{theme}.gif"
            subprocess.run(
                ["ffmpeg", "-loglevel", "error", "-y", "-framerate", str(FPS),
                 "-i", f"{done}/%04d.png",
                 "-vf", f"tpad=stop_mode=clone:stop_duration={HOLD},split[a][b];"
                        "[a]palettegen=max_colors=128:stats_mode=diff[p];"
                        "[b][p]paletteuse=dither=bayer:bayer_scale=5:diff_mode=rectangle",
                 "-loop", "0", str(out)],
                check=True,
            )
            print(out.name, out.stat().st_size // 1024, "KiB")


if __name__ == "__main__":
    main()
