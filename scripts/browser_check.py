#!/usr/bin/env python3
"""Use a running app (run.sh) in a real browser, as a user would.

    pip install playwright pillow && playwright install --with-deps chromium
    python3 scripts/browser_check.py http://127.0.0.1:8000 --out screenshots

Opens one arm of each brand in the 3D viewer, moves its joints, and builds an assembly
of a base, an arm and a gripper. Fails on errors in the page and on an empty 3D view.
"""
from __future__ import annotations

import argparse
import io
import json
import sys
import urllib.request
from pathlib import Path

from PIL import Image, ImageChops
from playwright.sync_api import Page, sync_playwright

ROBOTS = ["irb_120_3_0_6", "m_10ia", "kr_10_r1420", "ar1440", "ur3"]
ASSEMBLY = {"Arm": "ur3", "End-effector": "robotiq_2f85", "Base": "pedestal_small"}
# The software renderer of a CI machine is slow.
TIMEOUT_MS = 90_000


def picture(page: Page, out: Path, name: str) -> Image.Image:
    """Wait for the 3D view to finish loading, and return a picture of it."""
    canvas = page.locator(".viewer-canvas canvas")
    canvas.wait_for()
    page.locator(".viewer-loading-overlay").wait_for(state="detached")
    warnings = page.locator(".viewer-mesh-warning").all_inner_texts()
    assert not warnings, f"{name}: {warnings}"
    page.wait_for_timeout(1000)
    image = Image.open(io.BytesIO(canvas.screenshot())).convert("RGB")
    image.save(out / f"{name}.png")
    return image


def changed(a: Image.Image, b: Image.Image) -> float:
    """Share of the pixels that clearly differ."""
    pixels = ImageChops.difference(a, b).convert("L").tobytes()
    return sum(value > 24 for value in pixels) / len(pixels)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base", help="address of the running app")
    parser.add_argument("--out", type=Path, default=Path("screenshots"))
    parser.add_argument("--chromium", help="path of a browser to use instead of Playwright's")
    args = parser.parse_args()
    base = args.base.rstrip("/")
    args.out.mkdir(parents=True, exist_ok=True)
    with urllib.request.urlopen(f"{base}/api/robots") as response:
        names = {robot["id"]: robot["display_name"] for robot in json.load(response)}

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=args.chromium)
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        page.set_default_timeout(TIMEOUT_MS)
        problems: list[str] = []
        page.on("pageerror", lambda error: problems.append(f"page error: {error}"))
        # Without the mesh bundle the app looks for it once and gets a 404.
        page.on("response", lambda r: problems.append(f"{r.status} {r.url}")
                if r.status >= 400 and "/meshes-opt/" not in r.url
                and not r.url.endswith("/image") else None)
        page.goto(base)
        page.get_by_role("button", name="Browse robots").click()

        for robot in ROBOTS:
            page.locator(".filter-panel input").first.fill(names[robot])
            card = page.locator(f'.robot-card:has(img[src="/api/robots/{robot}/image"])')
            card.click()
            before = picture(page, args.out, robot)
            page.get_by_role("button", name="Randomize pose").click()
            after = picture(page, args.out, f"{robot}_moved")
            share = changed(before, after)
            assert share > 0.005, f"{robot}: the 3D view did not change ({share:.2%})"
            print(f"{robot}: shown and moved, {share:.0%} of the picture changed")
            page.keyboard.press("Escape")
            page.locator(".viewer-canvas").wait_for(state="detached")

        page.get_by_role("button", name="Assembly Builder").click()
        last = None
        for part, robot in ASSEMBLY.items():
            page.get_by_role("tab", name=part).click()
            page.locator(f'.robot-card:has(img[src="/api/robots/{robot}/image"])').click()
            view = picture(page, args.out, f"assembly_{part}")
            if last is not None:
                share = changed(last, view)
                assert share > 0.001, f"{robot} does not show in the assembly ({share:.2%})"
            last = view
            print(f"assembly: {part} {robot} shown")
        browser.close()
    assert not problems, "\n".join(problems)
    return 0


if __name__ == "__main__":
    sys.exit(main())
