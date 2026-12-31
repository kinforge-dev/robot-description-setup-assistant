"""python3 -m rdsa.server. run.sh prepares everything it needs and starts it."""
import argparse
import logging
from pathlib import Path

import uvicorn

from rdsa.catalog import Catalog
from rdsa.components.compat import catalog_compatibility

from .app import create_app


class QuietPaths(logging.Filter):
    """Leave meshes and pictures out of the log: a robot alone asks for about 14."""

    def filter(self, record: logging.LogRecord) -> bool:
        path = str(record.args[2]) if isinstance(record.args, tuple) else ""
        return not (path.startswith("/meshes") or path.endswith("/image"))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--page", type=Path, help="folder of the web page (frontend/dist)")
    parser.add_argument("--meshes", type=Path, help="folder of the meshes for the browser")
    parser.add_argument("--compatibility", type=Path, help="compatibility records "
                        "(rdsa.compatibility-records) for the badges of catalog parts (#324)")
    parser.add_argument("--evidence", type=Path, help="folder of the evidence files those "
                        "records name; without it, no result shows as pass")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="[%(name)s] %(message)s")
    logging.getLogger("uvicorn.access").addFilter(QuietPaths())
    catalog = Catalog.installed()
    logging.info("%d models of %d brands", len(catalog.parts), len(catalog.brands))
    badges = catalog_compatibility(catalog, args.compatibility, args.evidence)
    app = create_app(catalog, page=args.page, meshes=args.meshes, compatibility=badges)
    uvicorn.run(app, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
