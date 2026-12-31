#!/usr/bin/env python3
"""Use a running app (run.sh) in a real browser, as a user would.

    pip install -r tests/requirements-browser.txt && playwright install --with-deps chromium
    python3 tests/browser_check.py http://127.0.0.1:8000 --out screenshots

Opens one arm of each brand in the 3D viewer, moves its joints, and builds an assembly
of a base, an arm and a gripper. Fails on errors in the page and on an empty 3D view.
With --hosted, it does the same with the website that rdsa.hosted writes.
"""
from __future__ import annotations

import argparse
import io
import json
import re
import sys
import time
import urllib.request
import zipfile
from pathlib import Path

from PIL import Image, ImageChops
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Page, expect, sync_playwright

ROBOTS = ["irb_120_3_0_6", "crx10ia_l", "kr_10_r1420", "gp7", "ur3"]
ASSEMBLY = {"Arm": "ur3", "End-effector": "robotiq_2f85", "Base": "pedestal_small"}
# The model of an assembly, from the app or from the website.
MODEL = re.compile(r"/api/assembly/urdf\?|/data/models/[^/]*\.urdf")
# The software renderer of a CI machine is slow.
TIMEOUT_MS = 90_000
# The same "random" pose every time, well away from the one the robot starts in.
FIXED_RANDOM = """() => {
  let n = 0;
  window.realRandom = Math.random;
  Math.random = () => [0.2, 0.75, 0.3, 0.8, 0.65][n++ % 5];
}"""


def picture(page: Page, out: Path, name: str) -> Image.Image:
    """Wait for the 3D view to finish loading, and return a picture of it."""
    canvas = page.locator(".viewer-canvas canvas")
    image = steady(page, lambda: canvas.screenshot())
    warnings = page.locator(".viewer-mesh-warning").all_inner_texts()
    assert not warnings, f"{name}: {warnings}"
    image.save(out / f"{name}.png")
    return image


def steady(page: Page, shoot, every_ms: int = 250, tries: int = 120) -> Image.Image:
    """The first picture of a loaded view that is the same as the one before it.

    A click may start a new model a moment later, with a new canvas: then it starts again.
    """
    before = None
    for _ in range(tries):
        page.locator(".viewer-canvas canvas").wait_for()
        page.locator(".viewer-loading-overlay").wait_for(state="detached")
        try:
            data = shoot()
        except PlaywrightError as error:
            if "not attached" not in str(error):
                raise
            before = None
            continue
        if data == before:
            return Image.open(io.BytesIO(data)).convert("RGB")
        before = data
        time.sleep(every_ms / 1000)
    raise AssertionError(f"the 3D view did not stop changing in {every_ms * tries} ms")


def settled(page: Page) -> None:
    """Wait until React has drawn what the last answer changed: two frames."""
    page.evaluate(
        "() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))")


def different(a: Image.Image, b: Image.Image) -> int:
    """Number of pixels that clearly differ."""
    return sum(value > 24 for value in ImageChops.difference(a, b).convert("L").tobytes())


def drawn(image: Image.Image) -> int:
    """Number of pixels that are not background, which is what the corner shows."""
    return different(image, Image.new("RGB", image.size, image.getpixel((2, 2))))


def changed(a: Image.Image, b: Image.Image) -> float:
    """How much of what is drawn differs. Small robots fill little of the picture."""
    assert min(drawn(a), drawn(b)) > 1000, "the 3D view is empty"
    return different(a, b) / drawn(b)


def check_download(page: Page, slow: str, failing: str, hosted: bool) -> None:
    """The download is for the model in view: not before it is there, not for a broken one."""
    link = page.get_by_role("link", name="Download ROS 2 package")
    href = link.get_attribute("href")
    page.get_by_role("tab", name="Arm").click()
    chosen = page.locator('.robot-card[aria-pressed="true"]')

    held = []
    if hosted:
        slow_url = f"**/data/models/{slow}_*.urdf"
        page.route(slow_url, lambda route: held.append(route))
        page.route(f"**/data/models/{failing}_*.urdf", lambda route: route.abort())
    else:
        slow_url = f"**/api/assembly/urdf?arm={slow}*"
        page.route(slow_url, lambda route: held.append(route))
        page.route(f"**/api/assembly/urdf?arm={failing}*", lambda route: route.fulfill(
            json={"urdf_xml": "", "mesh_base": "/meshes", "error": "a test"}))
    back = chosen.locator("img").get_attribute("src")
    # The page has asked for the model, which is held back, and drawn what it has meanwhile.
    with page.expect_request(slow_url):
        page.locator(f'.robot-card:has(img[src*="/robots/{slow}/image"])').click()
    settled(page)
    expect(link, "a download is offered before its model is there").to_have_count(0)
    page.locator(f'.robot-card:has(img[src*="/robots/{failing}/image"])').click()
    page.get_by_role("alert").wait_for()
    # The answer for the arm that is no longer chosen.
    with page.expect_response(slow_url):
        held.pop().continue_()
    settled(page)
    expect(link, "a download is offered for a broken model").to_have_count(0)
    page.unroute_all()
    page.locator(f'.robot-card:has(img[src="{back}"])').click()
    link.wait_for()
    assert link.get_attribute("href") == href, "the download is not the one of the model"
    with page.expect_download() as download:
        link.click()
    names = zipfile.ZipFile(download.value.path()).namelist()
    folder = download.value.suggested_filename.removesuffix(".zip")
    assert f"{folder}/package.xml" in names, f"the download holds {names}"
    print("download: only for the model in view, and it is a package")


# A box of 40 x 40 x 80 mm that stands on z = 0: a gripper as simple as it gets.
BOX_STL = "\n".join([
    "solid box", "facet normal 0 0 1", "outer loop",
    "vertex -20 -20 0", "vertex 20 20 80", "vertex -20 20 0",
    "endloop", "endfacet", "endsolid box", ""])


def check_own_gripper(page: Page, out: Path) -> None:
    """A gripper from a mesh file joins the assembly, and the download holds it (#205)."""
    before = picture(page, out, "own_gripper_before")
    stl = out / "own_gripper.stl"
    stl.write_text(BOX_STL)
    page.get_by_role("tab", name="End-effector").click()
    page.get_by_role("button", name=re.compile("Add your own gripper")).click()
    form = page.get_by_role("form", name=re.compile("Add your own gripper"))
    form.get_by_label("Mesh file").set_input_files(str(stl))
    form.get_by_label("Name").fill("Test gripper")
    add = form.get_by_role("button", name=re.compile("Add gripper"))
    expect(add).to_be_disabled()  # an STL file does not say its unit, and none is assumed (#293)
    form.get_by_label("Unit of the file").select_option("mm")
    expect(add).to_be_enabled()
    add.click()
    chosen = page.locator('.robot-card[aria-pressed="true"]', has_text="Test gripper")
    expect(chosen).to_have_count(1)
    # The model before stays in view until the browser has joined the new one: no loading picture.
    end = time.monotonic() + 30
    while True:
        share = changed(before, picture(page, out, "own_gripper"))
        if share > 0.01 or time.monotonic() > end:
            break
        page.wait_for_timeout(500)
    assert share > 0.01, f"the own gripper does not show ({share:.0%} changed)"
    with page.expect_download() as download:
        page.get_by_text("Download ROS 2 package").click()
    names = zipfile.ZipFile(download.value.path()).namelist()
    assert any(name.endswith("/package.xml") for name in names), names
    assert any(name.endswith("own_gripper.stl") for name in names), f"no mesh in {names}"
    print("own gripper: shown, and in the download")


def joint_values(page: Page) -> list[str]:
    """What the number field of each joint shows, in degrees or mm."""
    return page.locator(".joint-row .joint-value").evaluate_all("all => all.map((e) => e.value)")


def check_draft(page: Page, out: Path, others: str) -> None:
    """The assembly and its pose are still there after a look at the catalog."""
    href = page.get_by_role("link", name="Download ROS 2 package").get_attribute("href")
    page.evaluate(FIXED_RANDOM)
    page.get_by_role("button", name="Randomize pose").click()
    page.evaluate("Math.random = window.realRandom")
    picture(page, out, "assembly_moved")
    joints = joint_values(page)
    page.get_by_role("button", name="Catalog").click()
    page.locator(".filter-panel input").first.fill(others)
    assert not page.locator("canvas").count(), "a hidden 3D view is still there"
    page.get_by_role("button", name="Assembly Builder").click()
    picture(page, out, "assembly_again")
    link = page.get_by_role("link", name="Download ROS 2 package")
    assert link.get_attribute("href") == href, "the assembly has changed"
    assert joint_values(page) == joints, "the pose is lost"
    print("assembly: still there, in its pose, after a look at the catalog")


def check_filters(page: Page) -> None:
    """A filter for arms does not hide the grippers and bases."""
    page.locator(".filter-panel input").first.fill("")
    page.get_by_role("button", name="7", exact=True).click()
    for tab, robot in {"End-effectors": "robotiq_2f85", "Bases": "table_mount"}.items():
        page.get_by_role("tab", name=tab).click()
        page.locator(f'.robot-card:has(img[src*="/robots/{robot}/image"])').wait_for()
    page.get_by_role("tab", name="All").click()
    page.get_by_role("button", name="Clear filters").click()
    print("filters: those for arms do not hide grippers and bases")


def check_brands(page: Page, base: str, out: Path, hosted: bool) -> None:
    """Without the brands, the robots are still there, and the brands can be loaded again."""
    address = "**/data/categories.json" if hosted else "**/api/categories"
    page.route(address, lambda route: route.fulfill(status=503))
    page.goto(f"{base}/")
    page.get_by_role("button", name="Browse robots").click()
    page.get_by_role("alert").get_by_text("brands could not be loaded").wait_for()
    page.locator(".robot-card").first.wait_for()
    page.screenshot(path=out / "brands_missing.png")
    page.unroute_all()
    page.get_by_role("button", name="Load the brands again").click()
    page.get_by_role("group", name="Brand").get_by_role("button", name="ABB").click()
    page.locator('.robot-card img[src*="/robots/ur3/image"]').wait_for(state="detached")
    page.locator('.robot-card img[src*="/robots/irb_120_3_0_6/image"]').wait_for()
    assert not page.get_by_role("alert").count(), "the brands are there, but the warning is too"
    print("brands: the robots show without them, and they can be loaded again")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base", help="address of the running app")
    parser.add_argument("--out", type=Path, default=Path("screenshots"))
    parser.add_argument("--bundle", action="store_true",
                        help="fail if the viewer does not use the mesh bundle")
    parser.add_argument("--hosted", action="store_true",
                        help="this is the website without a server (rdsa.hosted)")
    parser.add_argument("--chromium", help="path of a browser to use instead of Playwright's")
    args = parser.parse_args()
    base = args.base.rstrip("/")
    args.out.mkdir(parents=True, exist_ok=True)
    catalog = "data/robots.json" if args.hosted else "api/robots"
    with urllib.request.urlopen(f"{base}/{catalog}") as response:
        names = {robot["id"]: robot["display_name"] for robot in json.load(response)}

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=args.chromium)
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        page.set_default_timeout(TIMEOUT_MS)
        problems: list[str] = []
        page.on("pageerror", lambda error: problems.append(f"page error: {error}"))
        asked: list[str] = []
        page.on("request", lambda r: asked.append(r.url) if r.url.startswith("http") else None)
        web_meshes: list[str] = []
        page.on("response", lambda r: web_meshes.append(r.url)
                if r.ok and r.url.endswith(".glb") else None)
        # Without the mesh bundle the app looks for it once and gets a 404.
        page.on("response", lambda r: problems.append(f"{r.status} {r.url}")
                if r.status >= 400 and (args.bundle or "/meshes-opt/" not in r.url)
                and not r.url.endswith("/image") else None)
        page.goto(f"{base}/")
        page.get_by_role("button", name="Browse robots").click()

        for robot in ROBOTS:
            page.locator(".filter-panel input").first.fill(names[robot])
            card = page.locator(f'.robot-card:has(img[src*="/robots/{robot}/image"])')
            card.click()
            before = picture(page, args.out, robot)
            still = changed(before, picture(page, args.out, robot))
            assert still < 0.01, f"{robot}: the 3D view changes by itself ({still:.0%})"
            page.evaluate(FIXED_RANDOM)
            page.get_by_role("button", name="Randomize pose").click()
            page.evaluate("Math.random = window.realRandom")
            note = page.locator(".pose-note").inner_text()
            assert "estimate" in note, f"{robot}: the random pose says {note!r}"
            after = picture(page, args.out, f"{robot}_moved")
            share = changed(before, after)
            assert share > 0.2, f"{robot}: the joints did not move ({share:.0%} changed)"
            print(f"{robot}: shown and moved, {share:.0%} of the view changed")
            page.get_by_role("button", name="Collision shapes").click()
            shapes = picture(page, args.out, f"{robot}_collision")
            assert different(after, shapes) > 1000, f"{robot}: the collision shapes do not show"
            assert page.locator(".pose-note").inner_text() == note, f"{robot}: the note is gone"
            page.keyboard.press("Escape")
            page.locator(".viewer-canvas").wait_for(state="detached")

        check_filters(page)
        page.get_by_role("button", name="Assembly Builder").click()
        last = None
        for part, robot in ASSEMBLY.items():
            page.get_by_role("tab", name=part).click()
            # The new model has come before the picture is waited for.
            with page.expect_response(MODEL):
                page.locator(f'.robot-card:has(img[src*="/robots/{robot}/image"])').click()
            view = picture(page, args.out, f"assembly_{part}")
            if last is not None:
                share = changed(last, view)
                assert share > 0.02, f"{robot} does not show in the assembly ({share:.0%} changed)"
                print(f"assembly: {part} {robot} added, {share:.0%} of the view changed")
            last = view
        check_draft(page, args.out, names["ur5"])
        live = page.get_by_role("checkbox", name="Live (ROS)").count()
        assert live == (0 if args.hosted else 1), f"{live} switches for Live (ROS)"
        check_download(page, "ur5", "ur10", args.hosted)
        check_own_gripper(page, args.out)
        # The website can be in a folder of its host, and must not ask for anything outside.
        problems += [f"outside of the page: {url}" for url in asked
                     if not url.startswith(f"{base}/")]
        page.close()  # before the next one, which gets errors on purpose
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        page.set_default_timeout(TIMEOUT_MS)
        check_brands(page, base, args.out, args.hosted)
        browser.close()
    assert not problems, "\n".join(problems)
    assert web_meshes or not args.bundle, "the viewer did not load any mesh of the bundle"
    return 0


if __name__ == "__main__":
    sys.exit(main())
