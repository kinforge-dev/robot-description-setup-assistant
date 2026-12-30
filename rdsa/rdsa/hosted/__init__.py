"""Write the app as files, for a website without a server.

Every answer of the server that the page needs is made ahead, by the same code. So the website
shows and downloads the same as the app on a computer.
"""
from __future__ import annotations

import html
import json
import shutil
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from itertools import product
from pathlib import Path

from rdsa.assembly import Assembly
from rdsa.catalog import Catalog, Part
from rdsa.catalog.answers import brands_json, part_json, source_json
from rdsa.export import package_name, package_zip
from rdsa.packages import in_package


def meshes_of(urdf: str) -> set[str]:
    """The meshes of a robot, as <package>/<path>. Not those that only a comment names."""
    return {mesh.get("filename", "").removeprefix("package://")
            for mesh in ET.fromstring(urdf).iter("mesh")}


def assemblies(catalog: Catalog) -> list[Assembly]:
    """Every part alone, and every arm with every end-effector and base."""
    of = {kind: [part for part in catalog.parts if part.type == kind]
          for kind in ("arm", "end_effector", "base")}
    alone = [(part,) for part in of["end_effector"] + of["base"]]
    combined = product(of["arm"], [None, *of["end_effector"]], [None, *of["base"]])
    return [Assembly.of(*filter(None, parts)) for parts in [*alone, *combined]]


def write_model(assembly: Assembly, folder: Path) -> set[str]:
    """Write the URDF and the package. Returns the meshes it needs, as <package>/<path>."""
    urdf = assembly.urdf()
    (folder / f"{assembly.id}.urdf").write_text(urdf, encoding="utf-8")
    (folder / f"{package_name(assembly)}.zip").write_bytes(package_zip(assembly, urdf))
    return meshes_of(urdf)


def own_terms(part: Part, licenses: Path) -> bool:
    """Whether a folder of its meshes has a license file of its own.

    The license of a whole package is at its top. Universal Robots has other terms for a few
    robots, which do not allow every website.
    """
    for mesh in meshes_of(Assembly.of(part).urdf()):
        package, *folders = Path(mesh).parent.parts
        for count in range(1, len(folders) + 1):
            if any((licenses / package).joinpath(*folders[:count]).glob("LICENSE*")):
                return True
    return False


STYLE = """body { max-width: 60rem; margin: 2em auto; padding: 0 1em; color: #1d2326;
  font: 15px/1.5 system-ui, sans-serif }
a { color: #127a4a } table { border-collapse: collapse; margin: 1em 0 2em }
th, td { padding: 4px 12px 4px 0; border-bottom: 1px solid #dfe3e4; text-align: left }
pre { padding: 1em; overflow-x: auto; background: #f4f6f6; white-space: pre-wrap }
@media (prefers-color-scheme: dark) { body { background: #15191b; color: #e6eaeb }
  a { color: #4cc38a } pre { background: #1f2528 } th, td { border-color: #2f363b } }"""


def source_link(source: dict) -> str:
    """The repository at its commit, as a link, or what is known of it."""
    repository, commit = source["repository"], source["commit"]
    if not repository:
        return "not known"
    plain = repository.removeprefix("https://").removesuffix(".git")
    shown = html.escape(f"{plain} @ {commit[:7]}" if commit else plain)
    target = f"{repository.removesuffix('.git')}/tree/{commit}" if commit and \
        repository.startswith("https://github.com/") else repository
    return f'<a href="{html.escape(target)}">{shown}</a>'


def write_sources(used: set[str], out: Path) -> dict[str, dict]:
    """data/sources.json: where each package of a mesh comes from, as /api/sources says."""
    sources = {package: source_json(package) for package in sorted({m.split("/")[0] for m in used})}
    found = {package: source for package, source in sources.items() if source}
    (out / "data/sources.json").write_text(json.dumps(found), encoding="utf-8")
    return found


def write_licenses(used: set[str], licenses: Path, out: Path,
                   sources: dict[str, dict] | None = None) -> None:
    """One page with the license texts of all packages whose meshes are used, and a table first."""
    text = ["<!doctype html><html lang=en><meta charset=utf-8>",
            '<meta name="viewport" content="width=device-width, initial-scale=1">',
            f"<title>Licenses</title><style>{STYLE}</style>",
            '<p><a href="./">Back to the Robot Description Setup Assistant</a></p>',
            "<h1>Licenses of the robot models and of this page</h1>",
            "<table><tr><th>Package</th><th>License</th><th>Source</th></tr>"]
    for package, source in (sources or {}).items():
        text.append(f'<tr><td><a href="#{html.escape(package)}">{html.escape(package)}</a></td>'
                    f"<td>{html.escape(source['license'] or 'see below')}</td>"
                    f"<td>{source_link(source)}</td></tr>")
    text.append("</table><h2>The texts</h2>")
    packages_with: dict[tuple[str, str], list[str]] = {}  # (file name, text) -> packages
    for package in ["rdsa", *sorted({mesh.split("/")[0] for mesh in used})]:
        # A deeper LICENSE is about robots that are left out.
        files = [path for pattern in ("THIRD_PARTY.md", "NOTICE*", "LICENSE*", "LICENSES/*")
                 for path in sorted((licenses / package).glob(pattern)) if path.is_file()]
        if not files:
            raise ValueError(f"the bundle has no license of {package}")
        for path in files:
            key = path.name, path.read_text(encoding="utf-8")
            packages_with.setdefault(key, []).append(package)
    text += ["".join(f'<a id="{html.escape(package)}"></a>' for package in packages)
             + f"<h3>{html.escape(', '.join(packages))}: {html.escape(name)}</h3>"
             f"<pre>{html.escape(content)}</pre>"
             for (name, content), packages in packages_with.items()]
    (out / "licenses.html").write_text("\n".join(text), encoding="utf-8")


def write_meshes(used: set[str], out: Path, bundle: Path) -> None:
    """The small meshes of the bundle, and the originals of those that are not in it."""
    small = json.loads((bundle / "manifest.json").read_text(encoding="utf-8"))["meshes"]
    small = {mesh: small[mesh] for mesh in sorted(used & small.keys())}
    # They are slow to load and many times as large, so somebody forgot the bundle.
    slow = sorted(mesh for mesh in used - small.keys()
                  if mesh.lower().endswith(".dae") or "/visual/" in mesh)
    if slow:
        raise ValueError(f"{len(slow)} meshes are not in the bundle, such as {slow[0]}")
    for path in small.values():
        copy(bundle / path, out / "meshes-opt" / path)
    (out / "meshes-opt").mkdir(exist_ok=True)
    (out / "meshes-opt/manifest.json").write_text(json.dumps({"meshes": small}))
    for mesh in sorted(used - small.keys()):
        source = in_package(*mesh.split("/", 1))
        if source is None:
            raise ValueError(f"there is no mesh {mesh}")
        copy(source, out / "meshes" / mesh)


def copy(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, target)  # not a link, and readable for everyone


def write_picture(part: Part, folder: Path) -> None:
    if part.image.is_file():
        copy(part.image, folder / part.id / f"image{part.image.suffix}")


JOBS = 2  # xacro programs at the same time: each takes memory, and some computers have little


def write_site(catalog: Catalog, out: Path, page: Path, bundle: Path, jobs: int = JOBS,
               compatibility: dict[str, list[dict]] | None = None) -> int:
    """Fill the empty folder "out". Returns the number of models."""
    if jobs < 1:
        raise ValueError("jobs must be at least 1")
    if out.exists() and any(out.iterdir()):
        raise ValueError(f"{out} is not empty")
    parts = [part for part in catalog.parts if not own_terms(part, bundle / "licenses")]
    # Without the brands that have nothing left, as the server does.
    catalog = Catalog([brand for brand in catalog.brands
                       if any(part.brand == brand.id for part in parts)], parts)
    models = assemblies(catalog)
    if len({model.id for model in models}) < len(models):
        raise ValueError("two assemblies have the same id")
    shutil.copytree(page, out, dirs_exist_ok=True, copy_function=shutil.copyfile)
    folder = out / "data/models"
    folder.mkdir(parents=True)
    badges = compatibility or {}
    for name, content in (("robots", [part_json(part, badges.get(part.id))
                                      for part in catalog.parts]),
                          ("categories", brands_json(catalog))):
        (out / f"data/{name}.json").write_text(json.dumps(content), encoding="utf-8")
    for part in catalog.parts:
        write_picture(part, out / "data/robots")
    # Threads are enough, because xacro is a program of its own.
    with ThreadPoolExecutor(jobs) as pool:
        used = set().union(*pool.map(write_model, models, [folder] * len(models)))
    write_licenses(used, bundle / "licenses", out, write_sources(used, out))
    write_meshes(used, out, bundle)
    return len(models)
