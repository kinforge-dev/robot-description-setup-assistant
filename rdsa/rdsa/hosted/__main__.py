"""python3 -m rdsa.hosted OUT --page frontend/dist-hosted --meshes meshes-opt"""
import argparse
import logging
import sys
from pathlib import Path

from rdsa.assembly import AssemblyError
from rdsa.catalog import Catalog

from . import JOBS, write_site


def main() -> None:
    parser = argparse.ArgumentParser(description="Write the app as files, for a website.")
    parser.add_argument("out", type=Path, help="new or empty folder")
    parser.add_argument("--page", type=Path, required=True,
                        help="folder of the web page, made with: npm run build:hosted")
    parser.add_argument("--meshes", type=Path, required=True,
                        help="folder of the meshes for the browser")
    parser.add_argument("--jobs", type=int, default=JOBS,
                        help=f"xacro programs at the same time (default {JOBS}: little memory)")
    parser.add_argument("--only", nargs="+", metavar="ID", help="only these models, for a test")
    parser.add_argument("--compatibility", type=Path, help="compatibility records for badges")
    parser.add_argument("--evidence", type=Path, help="folder of the evidence files they name")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="[%(name)s] %(message)s")
    catalog = Catalog.installed()
    if args.only:
        parts = [part for part in catalog.parts if part.id in args.only]
        if len(parts) < len(set(args.only)):
            sys.exit(f"unknown: {', '.join(set(args.only) - {part.id for part in parts})}")
        used = {part.brand for part in parts}
        catalog = Catalog([brand for brand in catalog.brands if brand.id in used], parts)
    try:
        from rdsa.components.compat import catalog_compatibility

        count = write_site(catalog, args.out, args.page, args.meshes, args.jobs,
                           catalog_compatibility(catalog, args.compatibility, args.evidence))
    except (AssemblyError, ValueError) as error:
        sys.exit(f"ERROR: {error}")
    logging.info("%d models in %s", count, args.out)


if __name__ == "__main__":
    main()
