"""mvbench command line.

    python3 -m mvbench generate --level L3 --instance 0 (--key-file FILE | --test-key) \
        --inputs DIR --spec FILE

generate writes an instance's inputs (what the agent gets) and its specification (hidden:
the evaluator's ground truth, with L5's defects). Keep the key file and the specification
away from the agents.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import inputs, spec


def _key(args: argparse.Namespace) -> bytes:
    if args.test_key:
        return spec.PUBLIC_TEST_KEY
    key = Path(args.key_file).read_bytes().strip()
    if len(key) < 32:
        raise SystemExit("the key file must hold at least 32 bytes")
    return key


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="mvbench")
    sub = p.add_subparsers(dest="cmd", required=True)
    gen = sub.add_parser("generate", help="write one instance's inputs and specification")
    gen.add_argument("--level", required=True, choices=spec.LEVELS)
    gen.add_argument("--instance", type=int, required=True)
    keys = gen.add_mutually_exclusive_group(required=True)
    keys.add_argument("--key-file")
    keys.add_argument("--test-key", action="store_true",
                      help="the public test key: for tests only, never for trials")
    gen.add_argument("--inputs", required=True, help="folder to create for the agent")
    gen.add_argument("--spec", required=True, help="file for the hidden specification")
    ref = sub.add_parser("reference", help="write the evaluator's own submission (L2-L4)")
    ref.add_argument("--spec", required=True)
    ref.add_argument("--inputs", required=True)
    ref.add_argument("--out", required=True, help="output/ folder to create")
    ev = sub.add_parser("evaluate", help="freeze, observe in Jazzy and judge a submission")
    ev.add_argument("--spec", required=True)
    ev.add_argument("--submission", required=True, help="the output/ folder")
    ev.add_argument("--out", required=True)
    ev.add_argument("--image", default="mvbench-eval:local")
    ev.add_argument("--stages", default="build,init")
    args = p.parse_args(argv)
    if args.cmd == "reference":
        from . import reference
        s = json.loads(Path(args.spec).read_text())
        print(reference.write(s, Path(args.inputs), Path(args.out)))
        return 0
    if args.cmd == "evaluate":
        from . import evaluate
        s = json.loads(Path(args.spec).read_text())
        v = evaluate.evaluate(s, Path(args.submission), Path(args.out), args.image,
                              tuple(args.stages.split(",")))
        for k, gate in sorted(v.get("gates", {}).items()):
            print(f"gate {k}: {gate['status']}")
            for c in gate["checks"]:
                print(f"  {c['status']:7} {c['id']}: {c['summary'][:150]}")
        if "infrastructure_error" in v:
            print(v["infrastructure_error"])
        return 0
    if args.cmd == "generate":
        s = spec.generate(args.level, args.instance, _key(args))
        files = inputs.write(s, Path(args.inputs))
        Path(args.spec).write_text(json.dumps(s, indent=1, sort_keys=True) + "\n")
        print(f"{args.level}/{args.instance}: {len(files)} input files, robot {s['robot_name']}, "
              f"key {s['key_id']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
