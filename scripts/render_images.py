#!/usr/bin/env python3
"""Draw the catalog images with the 3D viewer of a running app (run.sh).

    pip install playwright pillow && playwright install --with-deps chromium
    python3 scripts/render_images.py http://127.0.0.1:8000 [id ...]

Without ids it draws every entry that has no image yet.
"""
from __future__ import annotations

import argparse
import io
import json
import re
import urllib.request
from pathlib import Path

from PIL import Image
from playwright.sync_api import Page, sync_playwright

OUT = (Path(__file__).resolve().parent.parent / "robot_description_setup_assistant"
       / "resources" / "graphics" / "robots")
SIZE = (360, 270)
# Only the robot and its shadow, on a transparent background.
STYLE = """html, body, .modal, .viewer3d, .viewer-stage { background: none !important }
.app > :not(.modal), .modal-bar, .viewer-panel, .viewer-tools { display: none !important }"""


def draw(page: Page, robot: dict) -> Image.Image:
    """Open one robot and return a picture of it, cut to its size."""
    page.locator(".filter-panel input").first.fill(robot["display_name"])
    page.locator(f'.robot-card:has(img[src="/api/robots/{robot["id"]}/image"])').click()
    page.locator(".viewer-canvas canvas").wait_for()
    page.locator(".viewer-loading-overlay").wait_for(state="detached")
    assert not page.locator(".viewer-mesh-warning").count(), robot["id"]
    page.get_by_role("button", name="Grid").click()
    style = page.add_style_tag(content=STYLE)
    page.wait_for_timeout(300)
    image = Image.open(io.BytesIO(page.screenshot(omit_background=True)))
    style.evaluate("node => node.remove()")
    page.keyboard.press("Escape")
    page.locator(".viewer-canvas").wait_for(state="detached")
    return image.crop(image.getchannel("A").point(lambda a: 255 * (a > 8)).getbbox())


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base", help="address of the running app")
    parser.add_argument("ids", nargs="*", help="draw these entries, again if they have an image")
    parser.add_argument("--out", type=Path, default=OUT)
    parser.add_argument("--chromium", help="path of a browser to use instead of Playwright's")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    with urllib.request.urlopen(f"{args.base}/api/robots") as response:
        robots = json.load(response)
    robots = [r for r in robots if r["id"] in args.ids
              or not args.ids and not (args.out / f"{r['id']}.webp").exists()]

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=args.chromium)
        page = browser.new_page(viewport={"width": 1000, "height": 750})
        page.add_init_script("sessionStorage.setItem('rdsa-skip-intro', '1')")
        page.goto(args.base)
        page.get_by_role("button", name=re.compile("Browse")).click()
        for robot in robots:
            image = draw(page, robot)
            image.thumbnail(SIZE, Image.Resampling.LANCZOS)
            image.save(args.out / f"{robot['id']}.webp", quality=70, method=6)
            print(robot["id"], flush=True)
        browser.close()


if __name__ == "__main__":
    main()
