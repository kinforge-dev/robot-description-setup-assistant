#!/usr/bin/env python3
"""Generate the RDSA arm catalog YAML from vendor robot-description submodules.

Re-runnable. For each vendor, enumerates standalone urdf/<type>.urdf.xacro that
have a matching config/<type>/ dir, and writes
config/catalog/arms/<vendor>.yml (overwriting). Run from anywhere; paths are
resolved relative to this file.
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
DEPS = REPO_ROOT / "deps"
ARMS_OUT = (
    REPO_ROOT / "robot_description_setup_assistant" / "config" / "catalog" / "arms"
)
PLACEHOLDER_IMAGE = "resources/graphics/placeholder.png"
IMAGES = "resources/graphics/robots"  # made by render_images.py

# vendor key -> metadata. "label" is the human prefix used in display names.
VENDORS = {
    "kuka": {
        "package": "kuka_robot_descriptions",
        "display_name": "KUKA Robots",
        "manufacturer": "KUKA Robotics",
        "website": "https://www.kuka.com",
        "label": "KUKA",
    },
    "abb": {
        "package": "abb_robot_descriptions",
        "display_name": "ABB Robots",
        "manufacturer": "ABB",
        "website": "https://new.abb.com/products/robotics",
        "label": "ABB",
    },
    "fanuc": {
        "package": "fanuc_robot_descriptions",
        "display_name": "FANUC Robots",
        "manufacturer": "FANUC",
        "website": "https://www.fanuc.com",
        "label": "FANUC",
    },
    "yaskawa": {
        "package": "yaskawa_robot_descriptions",
        "display_name": "Yaskawa Motoman",
        "manufacturer": "Yaskawa",
        "website": "https://www.motoman.com",
        "label": "Yaskawa",
    },
}


def vendor_dir(vendor: str) -> Path:
    return DEPS / VENDORS[vendor]["package"]


def discover_types(vendor: str) -> list[str]:
    """Robot types with a standalone urdf/<type>.urdf.xacro AND a config/<type>/ dir.

    The config-dir requirement naturally excludes a vendor dispatch file such as
    kuka.urdf.xacro (no config/kuka), keeping output to per-robot descriptions.
    """
    vdir = vendor_dir(vendor)
    urdf = vdir / "urdf"
    config = vdir / "config"
    types: list[str] = []
    suffix = ".urdf.xacro"
    for f in sorted(urdf.glob("*.urdf.xacro")):
        t = f.name[: -len(suffix)]
        if (config / t).is_dir():
            types.append(t)
    return types


def scrape_dof(vendor: str, type_: str) -> int:
    """Count joints in config/<type>/joint_limits.yaml; 0 if unavailable."""
    jl = vendor_dir(vendor) / "config" / type_ / "joint_limits.yaml"
    if not jl.is_file():
        return 0
    text = jl.read_text()
    try:
        data = yaml.safe_load(text) or {}
    except yaml.YAMLError:
        data = {}
    limits = data.get("joint_limits") if isinstance(data, dict) else None
    if isinstance(limits, dict):
        return len(limits)
    return len(set(re.findall(r"joint_\d+", text)))


# Words that KUKA does not write in capitals.
KUKA_WORDS = {"comp", "cybertech", "exclusive", "extra", "iisy", "iiwa", "nano", "press",
              "prime", "pro", "sixx", "ultra"}


def abb_name(type_: str) -> str:
    """irb_120_3_0_6 -> 'IRB 120-3/0.6' (payload in kg / reach in m)."""
    m = re.fullmatch(r"(.*[ic]rb_[^_]+)_(\d+(?:_\d)?)_(\d)_(\d+)(.*)", type_)
    if m and "6400" not in type_:  # there the reach comes before the payload
        model, payload, meters, rest, variant = m.groups()
        type_ = f"{model}-{payload.replace('_', '.')}/{meters}.{rest}{variant}"
    name = type_.replace("_", " ").upper()
    for word in ("GoFa", "LeanID", "PoWa", "SpotPack", "YuMi"):
        name = name.replace(word.upper(), word)
    return name


def fanuc_name(type_: str) -> str:
    """m_10ia_7l -> 'M-10iA/7L'."""
    family, digits, rest = re.fullmatch(r"([a-z_]+?)_(\d+)(.*)", type_).groups()
    words = {"mate": "Mate", "paint": "Paint"}
    family = " ".join(words.get(w, w.upper()) for w in family.split("_"))
    generation, *variants = rest.split("_")
    if re.fullmatch(r"i[a-z]", generation):
        generation = f"i{generation[1:].upper()}"
    variant = "-".join(variants).upper().replace("0-5", "0.5").replace("IA", "iA")
    name = f"{family}{' ' if 'Mate' in family else '-'}{digits}{generation}"
    return f"{name}/{variant}" if variant else name


def kuka_name(type_: str) -> str:
    """kr_210_r2700_2 -> 'KR 210 R2700-2'."""
    type_ = re.sub(r"^kr(?=\d)", "kr_", type_)
    name = " ".join(w if w in KUKA_WORDS else w.upper() for w in type_.split("_"))
    # A single digit at the end of the model is its generation.
    return re.sub(r"(^KR \d+| [RL]\d+) ([234])\b", r"\1-\2", name)


def yaskawa_name(type_: str) -> str:
    """gp25_12 -> 'GP25-12'."""
    return "MotoMini" if type_ == "motomini" else type_.replace("_", "-").upper()


MODEL_NAMES = {"abb": abb_name, "fanuc": fanuc_name, "kuka": kuka_name, "yaskawa": yaskawa_name}


def image_path(type_: str) -> str:
    path = f"{IMAGES}/{type_}.webp"
    exists = (REPO_ROOT / "robot_description_setup_assistant" / path).is_file()
    return path if exists else PLACEHOLDER_IMAGE


def build_entry(vendor: str, type_: str) -> dict:
    meta = VENDORS[vendor]
    return {
        "type": "arm",
        "display_name": f"{meta['label']} {MODEL_NAMES[vendor](type_)}",
        "description": f"{meta['label']} industrial robot",
        "image_path": image_path(type_),
        "urdf_package": meta["package"],
        "urdf_path": f"urdf/{type_}.urdf.xacro",
        "xacro_args": "",
        "category": vendor,
        "attach": {"tool_frame": "tool0"},
        "specifications": {"degrees_of_freedom": scrape_dof(vendor, type_)},
        "required_packages": [meta["package"]],
        "tags": ["industrial"],
    }


def build_vendor_doc(vendor: str, types: list[str]) -> dict:
    meta = VENDORS[vendor]
    return {
        "categories": {
            vendor: {
                "display_name": meta["display_name"],
                "description": f"Industrial robots from {meta['manufacturer']}",
                "manufacturer": meta["manufacturer"],
                "website": meta["website"],
            }
        },
        "robots": {t: build_entry(vendor, t) for t in types},
    }


def write_doc(vendor: str, doc: dict) -> Path:
    out = ARMS_OUT / f"{vendor}.yml"
    header = (
        f"# {VENDORS[vendor]['display_name']} — AUTO-GENERATED by "
        f"scripts/generate_catalog.py.\n# Do not edit by hand; re-run the "
        f"generator instead.\n"
    )
    with out.open("w", encoding="utf-8") as fh:
        fh.write(header)
        yaml.safe_dump(doc, fh, default_flow_style=False, sort_keys=False)
    return out


def generate(check: bool = False) -> int:
    """Build all vendor docs. Returns 0 on success, 1 on a validation error.

    When check=True, validate only (no files written).
    """
    all_ids: dict[str, str] = {}
    docs: dict[str, dict] = {}
    counts: list[tuple[str, int]] = []
    for vendor in VENDORS:
        types = discover_types(vendor)
        for t in types:
            prev = all_ids.get(t)
            if prev is not None:
                print(
                    f"ERROR: duplicate robot id '{t}' in '{vendor}' and '{prev}'",
                    file=sys.stderr,
                )
                return 1
            all_ids[t] = vendor
            urdf = vendor_dir(vendor) / "urdf" / f"{t}.urdf.xacro"
            # Defensive: discover_types only yields existing files, but guard in case
            # a future caller supplies types from elsewhere.
            if not urdf.is_file():
                print(f"ERROR: missing urdf file {urdf}", file=sys.stderr)
                return 1
        docs[vendor] = build_vendor_doc(vendor, types)
        counts.append((vendor, len(types)))

    if not check:
        ARMS_OUT.mkdir(parents=True, exist_ok=True)
        for vendor, doc in docs.items():
            write_doc(vendor, doc)

    for vendor, n in counts:
        print(f"{vendor}: {n}")
    print(f"total: {sum(n for _, n in counts)}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument(
        "--check",
        action="store_true",
        help="validate only; do not write catalog files",
    )
    args = ap.parse_args()
    return generate(check=args.check)


if __name__ == "__main__":
    raise SystemExit(main())
