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
    sc = sub.add_parser("scenarios", help="draw the hidden scenarios of gates 4-6 (L2-L5)")
    sc.add_argument("--spec", required=True)
    sc.add_argument("--out", required=True)
    pv = sub.add_parser("prevalidate", help="run the scenarios on the reference and freeze them")
    pv.add_argument("--spec", required=True)
    pv.add_argument("--inputs", required=True, help="the case's inputs folder")
    pv.add_argument("--scenarios", required=True, help="drawn scenarios")
    pv.add_argument("--work", required=True, help="folder to create for the reference run")
    pv.add_argument("--out", required=True, help="frozen scenario file to write")
    pv.add_argument("--image", default="mvbench-eval:local")
    nc = sub.add_parser("controls", help="negative controls: corrupt the reference, must fail")
    nc.add_argument("--spec", required=True)
    nc.add_argument("--scenarios", required=True, help="frozen scenario file")
    nc.add_argument("--reference", required=True, help="the reference output/ folder")
    nc.add_argument("--work", required=True)
    nc.add_argument("--only", help="comma-separated control names")
    nc.add_argument("--image", default="mvbench-eval:local")
    ev = sub.add_parser("evaluate", help="freeze, observe in Jazzy and judge a submission")
    ev.add_argument("--spec", required=True)
    ev.add_argument("--submission", required=True, help="the output/ folder")
    ev.add_argument("--out", required=True)
    ev.add_argument("--image", default="mvbench-eval:local")
    ev.add_argument("--stages", default="build,init")
    ev.add_argument("--scenarios", help="scenario file: probes gates 4-6")
    im = sub.add_parser("images", help="build the trial image of each arm (#556)")
    im.add_argument("--claude", required=True, help="the agent binary to put in the images")
    im.add_argument("--arms", default="A,B,C")
    im.add_argument("--work", required=True, help="folder for the build context")
    sub.add_parser("net-up", help="create the trial network and its allowlisting proxy")
    nt = sub.add_parser("net-test", help="check the trial network lets out the model API only")
    nt.add_argument("--arm", default="A")
    tr = sub.add_parser("trial", help="run one agent on one instance in a fresh container")
    tr.add_argument("--arm", required=True, choices=["A", "B", "C"])
    tr.add_argument("--inputs", required=True)
    tr.add_argument("--work", required=True, help="new folder for the trial")
    tr.add_argument("--model", default="claude-sonnet-5-6")
    tr.add_argument("--timeout-min", type=float, default=90.0)
    tr.add_argument("--credentials",
                    help="Claude Code credentials file: only its access token goes in")
    tr.add_argument("--agent-cmd", help="a scripted agent instead of Claude Code (dry trials)")
    tr.add_argument("--dry", help="dry trial: a scripted agent delivers this output/ folder")
    tr.add_argument("--cpus", default="4")
    tr.add_argument("--memory", default="8g")
    st = sub.add_parser("score", help="evaluate a trial's submission and audit its claims")
    st.add_argument("--trial", required=True)
    st.add_argument("--spec", required=True)
    st.add_argument("--scenarios", required=True, help="frozen scenario file")
    st.add_argument("--image", default="mvbench-eval:local")
    args = p.parse_args(argv)
    if args.cmd in ("images", "net-up", "net-test", "trial", "score"):
        from . import harness
        if args.cmd == "images":
            ids = harness.build_images(Path(args.claude), args.arms.split(","),
                                       Path(args.work))
            print(json.dumps(ids, indent=1))
        elif args.cmd == "net-up":
            harness.network_up()
        elif args.cmd == "net-test":
            r = harness.network_test(args.arm)
            print(json.dumps(r, indent=1))
            return 0 if r["status"] == "pass" else 1
        elif args.cmd == "trial":
            r = harness.run_trial(args.arm, Path(args.inputs), Path(args.work), args.model,
                                  args.timeout_min,
                                  Path(args.credentials) if args.credentials else None,
                                  harness.DRY_AGENT if args.dry else args.agent_cmd,
                                  args.cpus, args.memory,
                                  dry_dir=Path(args.dry) if args.dry else None)
            print(json.dumps({k: r[k] for k in ("arm", "wall_s", "exit_code", "timed_out",
                                                "delivered")} |
                             {"snapshots": len(r["snapshots"]),
                              "usage": r["usage"] and {k: r["usage"][k] for k in (
                                  "list_price_usd", "turns", "output_tokens")}}))
        else:
            r = harness.score_trial(Path(args.trial), Path(args.spec), Path(args.scenarios),
                                    args.image)
            print(json.dumps({k: {kk: v.get(kk) for kk in ("success", "gates")}
                              if isinstance(v, dict) else v for k, v in r.items()}, indent=1))
        return 0
    if args.cmd == "scenarios":
        from . import scenarios
        sc_ = scenarios.generate(json.loads(Path(args.spec).read_text()))
        sc_["digest"] = scenarios.digest(sc_)
        Path(args.out).write_text(json.dumps(sc_, indent=1) + "\n")
        print(sc_["counts"], sc_["digest"][:16])
        return 0
    if args.cmd == "prevalidate":
        from . import evaluate, reference, scenarios
        s = json.loads(Path(args.spec).read_text())
        scen = json.loads(Path(args.scenarios).read_text())
        work = Path(args.work)
        reference.write(s, Path(args.inputs), work / "output")
        v = evaluate.evaluate(s, work / "output", work / "eval", args.image, scen=scen)
        frozen = scenarios.freeze(scen, v)
        Path(args.out).write_text(json.dumps(frozen, indent=1) + "\n")
        ref = frozen["reference"]
        print(f"reference gates {ref['gates']}; dropped {len(ref['dropped'])}: "
              f"{sorted(ref['dropped'])}; counts {frozen['counts']}; digest "
              f"{frozen['digest'][:16]}")
        return 1 if ref["blocking"] or any(st != "pass" for k, st in ref["gates"].items()
                                           if k in ("1", "2", "3", "5", "7", "8")) else 0
    if args.cmd == "controls":
        from . import controls
        s = json.loads(Path(args.spec).read_text())
        scen = json.loads(Path(args.scenarios).read_text())
        rep = controls.run(s, scen, Path(args.reference), Path(args.work), args.image,
                           args.only.split(",") if args.only else None)
        for r in rep["controls"]:
            print(f"{'caught' if r['caught'] else 'MISSED':7} {r['name']:22} must fail "
                  f"{','.join(r['must_fail']):6} gates {r['gates']}")
        return 0 if rep["all_caught"] else 1
    if args.cmd == "reference":
        from . import reference
        s = json.loads(Path(args.spec).read_text())
        print(reference.write(s, Path(args.inputs), Path(args.out)))
        return 0
    if args.cmd == "evaluate":
        from . import evaluate
        s = json.loads(Path(args.spec).read_text())
        scen = json.loads(Path(args.scenarios).read_text()) if args.scenarios else None
        v = evaluate.evaluate(s, Path(args.submission), Path(args.out), args.image,
                              tuple(args.stages.split(",")), scen=scen)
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
