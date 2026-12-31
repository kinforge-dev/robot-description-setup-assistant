"""rdsa-components: search, add, lock, restore, explain, update, roll back and bundle the
components of a workcell (#320). A thin layer over rdsa.components.workcell.

Every answer is JSON on stdout. Exit 0: done. 1: refused, with the diagnostics. 2: bad usage.
Nothing from a component is ever run.
"""
from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from .manifest import ComponentError, problem, seal
from .providers import CatalogProvider, DirectoryProvider, Registry, describe
from .workcell import Plan, Workcell


def registry_of(registries: Sequence[str], catalog_files: Sequence[Path],
                catalog: bool = True, sources: Path | None = None,
                allow_network: bool = False, snapshots: Sequence[str] = ()) -> Registry:
    from .mirror import providers_of, read_sources, snapshot_provider

    providers: list[Any] = []
    if catalog:
        if catalog_files:
            from rdsa.mcp.server import load_catalog

            providers.append(CatalogProvider(load_catalog(list(catalog_files))))
        else:
            try:
                from rdsa.catalog import Catalog

                providers.append(CatalogProvider(Catalog.installed()))
            except Exception:  # no sourced ROS: no catalog, which is said in "providers"
                pass
    for entry in registries:
        name, _, path = entry.partition("=")
        if not name or not path:
            raise SystemExit(f"--registry takes NAME=FOLDER, not {entry!r}")
        providers.append(DirectoryProvider(name, Path(path)))
    if sources is not None:
        providers += providers_of(read_sources(sources), allow_network, sources.parent)
    for entry in snapshots:
        name, _, path = entry.partition("=")
        if not name or not path:
            raise SystemExit(f"--snapshot takes NAME=FOLDER, not {entry!r}")
        providers.append(snapshot_provider(Path(path), name))
    return Registry(providers)


def _plan(plan: Plan) -> dict[str, Any]:
    return {"applied": plan.applied, "digest": plan.lock["digest"], "changes": plan.changes,
            "affected_assemblies": plan.affected_assemblies,
            "review_required": plan.review_required,
            "packages": {p["id"]: p["release"] for p in plan.lock["packages"]},
            "notes": [d.model_dump(mode="json", exclude_none=True) for d in plan.notes]}


def parser() -> argparse.ArgumentParser:
    top = argparse.ArgumentParser(prog="rdsa-components", description=__doc__.splitlines()[0])
    top.add_argument("--workcell", type=Path, default=Path("."),
                     help="folder with rdsa-components.json (default: here)")
    top.add_argument("--registry", action="append", default=[], metavar="NAME=FOLDER",
                     help="a directory registry; NAME is what the lock records")
    top.add_argument("--catalog-file", type=Path, action="append", default=[],
                     help="read the catalog from this catalog.yaml instead of ROS")
    top.add_argument("--no-catalog", action="store_true", help="leave the catalog out")
    top.add_argument("--sources", type=Path, help="mirror sources file (rdsa.component-sources),"
                     " kept outside project data; credentials only as env:NAME or file:PATH")
    top.add_argument("--snapshot", action="append", default=[], metavar="NAME=FOLDER",
                     help="a disconnected snapshot of a mirror")
    top.add_argument("--allow-network", action="store_true",
                     help="let https sources be read; off by default")
    commands = top.add_subparsers(dest="command", required=True)
    search = commands.add_parser("search", help="components whose id or description has TEXT")
    search.add_argument("text", nargs="?", default="")
    search.add_argument("--type", choices=("arm", "end_effector", "base", "adapter", "tool"))
    add = commands.add_parser("add", help="ask for a component explicitly")
    add.add_argument("component")
    add.add_argument("constraint", nargs="?", default="*")
    add.add_argument("--assembly", help="also list it in this assembly")
    lock = commands.add_parser("lock", help="resolve and write the lock")
    lock.add_argument("--accept-review", action="store_true",
                      help="write although a locked release changed content, after review")
    commands.add_parser("restore", help="frozen: check the locked releases; never pick another")
    explain = commands.add_parser("explain", help="why a component is in the lock")
    explain.add_argument("component")
    update = commands.add_parser("update", help="let one component move; staged unless --apply")
    update.add_argument("component")
    update.add_argument("--to", help="new constraint, for a component the workcell asks for")
    update.add_argument("--apply", action="store_true")
    update.add_argument("--accept-review", action="store_true",
                        help="apply even though an identity changes, after reviewing it")
    commands.add_parser("history", help="the locks written before")
    rollback = commands.add_parser("rollback", help="make an earlier lock current again")
    rollback.add_argument("--entry", type=int, help="history entry (default: the one before)")
    bundle = commands.add_parser("bundle", help="copy redistributable components to a folder")
    bundle.add_argument("destination", type=Path)
    sealing = commands.add_parser("seal", help="for an author: list assets, write the revision")
    sealing.add_argument("folder", type=Path)
    mirror = commands.add_parser("mirror", help="create, publish to, sync, roll back or "
                                 "snapshot a mirror folder (#323)")
    actions = mirror.add_subparsers(dest="action", required=True)
    init = actions.add_parser("init", help="make an empty mirror folder")
    init.add_argument("folder", type=Path)
    init.add_argument("--namespace", action="append", required=True)
    for name, text in (("publish", "publish sealed release folders"),
                       ("sync", "copy what another source has, checked, or nothing"),
                       ("rollback", "serve an earlier index again")):
        action = actions.add_parser(name, help=text)
        action.add_argument("--to", required=True, help="the source, from --sources, to write; "
                            "it needs access publish")
        if name == "publish":
            action.add_argument("releases", nargs="+", type=Path)
        if name == "sync":
            action.add_argument("--from", dest="upstream", required=True,
                                help="the source to copy from")
        if name == "rollback":
            action.add_argument("serial", type=int)
    snap = actions.add_parser("snapshot", help="copy the releases this workcell's lock names")
    snap.add_argument("folder", type=Path, help="the mirror folder")
    snap.add_argument("destination", type=Path)
    snap.add_argument("--expires", help="YYYY-MM-DD after which readers refuse it")
    return top


def main(argv: Sequence[str] | None = None) -> int:
    try:
        options = parser().parse_args(argv)
    except SystemExit as error:
        return 0 if error.code == 0 else 2
    answer: Any
    try:
        if options.command == "mirror":
            try:
                answer = mirror_command(options)
            except SystemExit as error:
                print(error, file=sys.stderr)
                return 2
        elif options.command == "seal":
            data = seal(options.folder)
            answer = {"id": f"{data['namespace']}/{data['name']}",
                           "release": data["release"], "revision": data["revision"],
                           "assets": len(data["assets"])}
        else:
            try:
                registry = registry_of(options.registry, options.catalog_file,
                                       not options.no_catalog, options.sources,
                                       options.allow_network, options.snapshot)
            except SystemExit as error:
                print(error, file=sys.stderr)
                return 2
            cell = Workcell(options.workcell, registry)
            answer = run(cell, options)
    except ComponentError as error:
        print(json.dumps({"status": "refused", "diagnostics": [
            d.model_dump(mode="json", exclude_none=True) for d in error.diagnostics]},
            indent=2, sort_keys=True))
        return 1
    except (OSError, ValueError) as error:
        print(json.dumps({"status": "error", "message": f"{type(error).__name__}: {error}"},
                         indent=2))
        return 1
    print(json.dumps({"status": "ok", "result": answer}, indent=2, sort_keys=True))
    return 0


def run(cell: Workcell, options: argparse.Namespace) -> Any:
    command = options.command
    if command == "search":
        return [describe(c) for c in cell.search(options.text, options.type)]
    if command == "add":
        return cell.add(options.component, options.constraint, options.assembly)
    if command == "lock":
        return _plan(cell.resolve(accept_review=options.accept_review))
    if command == "restore":
        return cell.restore()
    if command == "explain":
        return cell.explain(options.component)
    if command == "update":
        return _plan(cell.update(options.component, options.to, options.apply,
                                 options.accept_review))
    if command == "history":
        return cell.history()
    if command == "rollback":
        return _plan(cell.rollback(options.entry))
    if command == "bundle":
        return cell.bundle(options.destination)
    raise AssertionError(command)


def mirror_command(options: argparse.Namespace) -> Any:
    from .mirror import Mirror, read_sources

    if options.action == "init":
        Mirror.create(options.folder, options.namespace)
        return {"created": options.folder.name, "namespaces": sorted(options.namespace)}
    if options.action == "snapshot":
        lock = Workcell(options.workcell, Registry([])).lock()
        if lock is None:
            raise ComponentError([problem("COMPONENT_LOCK_MISSING", "the workcell has no lock")])
        return Mirror(options.folder).snapshot(options.destination, lock, options.expires)
    if options.sources is None:
        raise SystemExit("mirror publish, sync and rollback need --sources")
    sources = {s.name: s for s in read_sources(options.sources)}
    if options.to not in sources:
        raise SystemExit(f"--to {options.to!r} is not in the sources file")
    target = sources[options.to]
    mirror = Mirror(target.folder(options.sources.parent), target)
    if options.action == "publish":
        found = mirror.publish(options.releases)
        return {"serial": found.serial, "added": found.added, "unchanged": found.unchanged}
    if options.action == "sync":
        if options.upstream not in sources:
            raise SystemExit(f"--from {options.upstream!r} is not in the sources file")
        upstream = sources[options.upstream].transport(options.allow_network,
                                                       options.sources.parent)
        found = mirror.sync(upstream)
        return {"serial": found.serial, "added": found.added}
    data = mirror.rollback(options.serial)
    return {"serial": data["serial"], "rolled_back_to": options.serial}


def entry() -> None:
    sys.exit(main())


if __name__ == "__main__":
    entry()
