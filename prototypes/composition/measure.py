"""Measure two websites in a browser: first preview, download and what they fetch.

    python3 prototypes/composition/measure.py BASELINE COMPOSED [--out FOLDER]

Serves each folder at /robots/app/, so nothing may be outside of it. Every run starts with an empty
cache, at 10 Mbit/s with 40 ms delay. Needs tests/requirements-browser.txt.
"""
from __future__ import annotations

import argparse
import functools
import http.server
import json
import statistics
import tempfile
import threading
import time
import zipfile
from pathlib import Path

from playwright.sync_api import Browser, sync_playwright

MODELS = {"ur3": ["ur3"], "crx10ia_l": ["crx10ia_l"],
          "ur3 + robotiq_2f85 + pedestal_small": ["ur3", "robotiq_2f85", "pedestal_small"]}
TABS = ("Arm", "End-effector", "Base")


class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args) -> None:
        pass


def serve(site: Path) -> str:
    root = Path(tempfile.mkdtemp())
    (root / "robots").mkdir()
    (root / "robots/app").symlink_to(site.resolve())
    server = http.server.ThreadingHTTPServer(
        ("127.0.0.1", 0), functools.partial(Quiet, directory=root))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{server.server_port}/robots/app/"


def run(browser: Browser, base: str, ids: list[str], picture: Path | None, query: str = "") -> dict:
    context = browser.new_context(viewport={"width": 1280, "height": 900})
    page = context.new_page()
    page.set_default_timeout(60_000)
    problems: list[str] = []
    page.on("pageerror", lambda error: problems.append(str(error)))
    page.on("response", lambda r: problems.append(f"{r.status} {r.url}")
            if r.status >= 400 else None)
    page.goto(base + query)
    page.get_by_role("button", name="Browse robots").click()
    page.get_by_role("button", name="Assembly Builder").click()
    tab = dict(zip(("ur3", "crx10ia_l", "robotiq_2f85", "pedestal_small", "table_mount"),
                   (TABS[0], *TABS, TABS[2])))
    # Choose the arm last, because the page shows a model as soon as there is an arm.
    for part in ids[:0:-1]:
        page.get_by_role("tab", name=tab[part]).click()
        page.locator(f'.robot-card:has(img[src*="/robots/{part}/image"])').click()
    page.get_by_role("tab", name="Arm").click()
    card = page.locator(f'.robot-card:has(img[src*="/robots/{ids[0]}/image"])')
    card.scroll_into_view_if_needed()
    page.wait_for_load_state("networkidle")
    network = context.new_cdp_session(page)
    network.send("Network.enable")
    network.send("Network.emulateNetworkConditions", {
        "offline": False, "latency": 40, "downloadThroughput": 1.25e6, "uploadThroughput": 1.25e6})
    asked: list[tuple[str, int]] = []
    page.on("response", lambda r: asked.append((r.url, int(r.headers.get("content-length", 0)))))
    started = time.perf_counter()
    card.click()
    link = page.get_by_role("link", name="Download ROS 2 package")
    link.wait_for()
    described = time.perf_counter() - started
    page.locator(".viewer-canvas canvas").wait_for()
    page.locator(".viewer-loading-overlay").wait_for(state="detached")
    shown = time.perf_counter() - started
    assert not page.locator(".viewer-mesh-warning").count()
    data = [size for url, size in asked if "/data/models/" in url or "/data/parts/" in url]
    if picture:
        page.wait_for_timeout(1000)
        page.screenshot(path=picture)
    before = len(asked)
    started = time.perf_counter()
    with page.expect_download() as download:
        link.click()
    path = download.value.path()
    downloaded = time.perf_counter() - started
    folder = download.value.suggested_filename.removesuffix(".zip")
    archive = zipfile.ZipFile(path)
    assert archive.testzip() is None and f"{folder}/package.xml" in archive.namelist()
    outside = [url for url, _ in asked if url.startswith("http") and not url.startswith(base)]
    assert not problems and not outside, problems + outside
    context.close()
    return {"description_ms": described * 1000, "preview_ms": shown * 1000,
            "download_ms": downloaded * 1000, "description_kB": sum(data) / 1000,
            "description_files": len(data), "zip_kB": path.stat().st_size / 1000 if path.exists()
            else archive.fp.seek(0, 2) / 1000, "download_requests": len(asked) - before}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("baseline", type=Path)
    parser.add_argument("composed", type=Path)
    parser.add_argument("--out", type=Path, default=Path("measured"))
    parser.add_argument("--runs", type=int, default=5)
    parser.add_argument("--chromium")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    sites = {"baseline": args.baseline, "composed": args.composed}
    result: dict = {}
    for name, site in sites.items():
        files = [path for path in site.rglob("*") if path.is_file()]
        models = [path for path in files if path.parent.name in ("models", "parts")
                  or path.name == "templates.json"]
        result[name] = {"files": len(files), "MB": sum(p.stat().st_size for p in files) / 1e6,
                        "model_files": len(models),
                        "model_MB": sum(p.stat().st_size for p in models) / 1e6}
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=args.chromium)
        bases = {name: serve(site) for name, site in sites.items()}
        for model, ids in MODELS.items():
            runs: dict[str, list[dict]] = {name: [] for name in sites}
            for i in range(args.runs):  # in turn, so that both meet the same load
                for name, base in bases.items():
                    picture = args.out / f"{name}_{'_'.join(ids)}.png" if i == 0 else None
                    runs[name].append(run(browser, base, ids, picture))
            for name, values in runs.items():
                result[name][model] = {key: round(statistics.median(v[key] for v in values), 1)
                                       for key in values[0]}
        # The arm in the middle of the table, and then near a corner and turned.
        on_table = ["ur3", "robotiq_2f85", "table_mount"]
        for name, query in (("middle", ""), ("moved", "?mount=ur3:-0.18,0.15,0:0,0,-0.6")):
            run(browser, bases["composed"], on_table, args.out / f"composed_{name}.png", query)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
