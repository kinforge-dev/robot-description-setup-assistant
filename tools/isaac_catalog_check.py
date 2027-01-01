"""Isaac Sim check of a catalog assembly from its URDF bundle, as JSON on stdout (#256).

    python tools/isaac_catalog_check.py <bundle folder> <out folder> [stage|runtime]

The bundle is what export_model writes for urdf_bundle, as in the CI artifact packages-app-jazzy
(acceptance/bundle/ur10e_robotiq_2f85_pedestal_large): a URDF whose meshes sit under
meshes/<package>/ and whose license texts sit under licenses/<package>/. Exports it through
usd_stage and isaac_sim_usd into <out>, with one position drive over every moving joint that no
mimic drives, then verifies at the level given (runtime by default). Test branch only.
"""
from __future__ import annotations

import json
import re
import sys
import types
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parents[1] / "rdsa")]

from rdsa.export import portable  # noqa: E402
from rdsa.resolve import read_urdf  # noqa: E402
from rdsa.targets import ExportJob, isaac  # noqa: E402
from rdsa.targets.builtin import default_registry  # noqa: E402


def main(bundle: Path, out: Path, level: str = "runtime") -> None:
    urdf_file = next(bundle.glob("*.urdf"))
    text = re.sub(r'filename="meshes/([^/"]+)/', r'filename="package://\1/',
                  urdf_file.read_text(encoding="utf-8"))

    def resolve(package: str, relative: str) -> Path | None:
        file = bundle / "meshes" / package / relative
        return file if file.is_file() else None

    def licenses(package: str, file: Path) -> portable.License:
        texts = sorted((bundle / "licenses" / package).glob("*"))
        return portable.License(True, f"the bundled licenses of {package}",
                                tuple((f"licenses/{package}/{t.name}", t) for t in texts))

    model = read_urdf(text, name=urdf_file.stem)
    moving = [j.name for j in model.joints
              if j.type in ("revolute", "continuous", "prismatic") and not j.mimic]
    registry = default_registry()
    options = registry.options("isaac_sim_usd", {"root": "fixed", "drives": {"all": {
        "joints": moving, "mode": "position", "stiffness": 1000.0, "damping": 50.0,
        "max_force": 1000.0}}})
    out.mkdir(parents=True, exist_ok=True)
    source = types.SimpleNamespace(urdf=text, assembly=None, resolve=resolve, licenses=licenses)
    output = registry.get("isaac_sim_usd").export(ExportJob(
        model=model, options=options, destination=out, source=source))
    checks = isaac.isaac_verify(out, level, options)
    print(json.dumps({"target": "isaac_sim_usd", "robot": model.name, "root": "fixed",
                      "entry": output.entry, "drives": moving,
                      "checks": [c.model_dump(mode="json") for c in checks]}, indent=1))


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]), *(sys.argv[3:4] or ["runtime"]))
