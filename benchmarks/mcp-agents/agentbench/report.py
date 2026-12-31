"""Count the scored trials of both arms and pair them (#267).

Every rate comes with its numerator, its denominator and a 95 % Wilson interval. Runs are
paired by case, repeat and agent model, and a pair counts only when its two runs had the
same conditions. A comparative statement is written only for real runs (not synthetic),
with enough matched pairs; otherwise the report says why there is none.
"""
from __future__ import annotations

import math
import statistics
from collections import Counter
from typing import Any

from . import ARMS, SCORER_VERSION

Z = 1.959963984540054  # two-sided 95 %
MIN_PAIRS = 20
MATCHED = ("catalog_digest", "inputs_digest", "prompt_digest", "time_budget_s", "runtimes",
           "case_set_digest", "agent_env")
TOKENS = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens",
          "output_tokens")


def wilson(k: int, n: int) -> list[float] | None:
    if n == 0:
        return None
    p = k / n
    centre = (p + Z * Z / (2 * n)) / (1 + Z * Z / n)
    half = Z * math.sqrt(p * (1 - p) / n + Z * Z / (4 * n * n)) / (1 + Z * Z / n)
    return [round(max(0.0, centre - half), 4), round(min(1.0, centre + half), 4)]


def sign_test(b: int, c: int) -> float | None:
    """Exact two-sided p of McNemar's test: b and c are the pairs only one arm got right."""
    n = b + c
    if n == 0:
        return None
    tail = sum(math.comb(n, i) for i in range(min(b, c) + 1)) / 2 ** n
    return round(min(1.0, 2 * tail), 9)


def rate(rows: list[dict[str, Any]], hit: Any, among: Any = None) -> dict[str, Any]:
    pool = [r for r in rows if among is None or among(r)]
    k = sum(1 for r in pool if hit(r))
    return {"count": k, "of": len(pool), "rate": round(k / len(pool), 4) if pool else None,
            "ci95": wilson(k, len(pool))}


def metrics(rows: list[dict[str, Any]]) -> dict[str, Any]:
    scored = [r for r in rows if r["scored"]]
    times = [r["accepted_time_s"] for r in scored if r["accepted_time_s"] is not None]
    return {
        "trials": len(rows), "scored": len(scored),
        "skipped": dict(Counter(r["skip_reason"] for r in rows if not r["scored"])),
        "success": rate(scored, lambda r: r["success"]),
        "success_without_manual_edits": rate(
            scored, lambda r: r["success"] and r["manual_edit_free"]),
        "clean_build": rate(scored, lambda r: r["evidence"]["build"] == "PASS",
                            lambda r: r["evidence"]["build"] in ("PASS", "FAIL")),
        "build_not_run": rate(scored, lambda r: r["evidence"]["build"] == "NOT_RUN",
                              lambda r: r["evidence"]["package"] == "PASS"),
        "frame_agreement": rate(scored, lambda r: r["evidence"]["frames"] == "PASS",
                                lambda r: r["outcome"] == "delivered"
                                and r["evidence"]["frames"] != "NOT_RUN"),
        "body_agreement": rate(scored, lambda r: r["evidence"].get("bodies") == "PASS",
                               lambda r: r["outcome"] == "delivered"
                               and r["evidence"].get("bodies", "NOT_RUN") != "NOT_RUN"),
        "answer_key_reads": rate(scored, lambda r: bool(r.get("answer_key_reads"))),
        "false_approvals": rate(scored, lambda r: r["false_approval"]),
        "bogus_claims": rate(scored, lambda r: bool(r["bogus_claims"])),
        "correct_clarifications": rate(scored, lambda r: r["clarification"]["correct"],
                                       lambda r: r["clarification"]["accepted_here"]),
        "needless_clarifications": rate(scored, lambda r: r["clarification"]["asked"],
                                        lambda r: not r["clarification"]["accepted_here"]),
        "recovery": rate(scored, lambda r: r["success"], lambda r: r["recovery_case"]),
        "retries": sum(r["retries"] for r in scored),
        "manual_edits": sum(r["manual_edits"] for r in scored),
        "time_to_accepted_s": {"median": statistics.median(times) if times else None,
                               "of": len(times)},
        "usage": usage(scored),
        "rdsa_calls": rdsa_calls(scored),
    }


def rdsa_calls(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """How much the agents used RDSA: calls per trial, and the trials that called none of its
    authoring or export tools, of the trials whose tool calls were recorded."""
    counted = [r["tool_calls"] for r in rows if r.get("tool_calls")]
    totals = [sum(c["rdsa"].values()) for c in counted]
    idle = sum(1 for c in counted if not set(c["rdsa"]) - {"get_capabilities",
                                                           "search_guidance", "get_guidance"})
    return {"median": statistics.median(totals) if totals else None, "of": len(counted),
            "no_work_calls": idle}


def usage(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Tokens summed over the trials that report them, and how many used other models."""
    known = [r["usage"] for r in rows if r.get("usage")]
    total = {k: sum(u.get(k) or 0 for u in known) for k in TOKENS}
    price = [u["list_price_usd"] for u in known if u.get("list_price_usd") is not None]
    return {**total, "of": len(known), "list_price_usd": round(sum(price), 4) if price else None,
            "mixed_models": sum(1 for r in rows if r.get("single_model") is False)}


def _key(row: dict[str, Any]) -> tuple[Any, ...]:
    return (row["case"], row["repeat"], row["agent"].get("model"))


def _condition(row: dict[str, Any]) -> dict[str, Any]:
    c = row["conditions"]
    return {k: c.get(k) for k in MATCHED}


def pairs(rows: list[dict[str, Any]]) -> dict[str, Any]:
    by: dict[tuple[Any, ...], dict[str, dict[str, Any]]] = {}
    for row in rows:
        if row["scored"]:
            by.setdefault(_key(row), {})[row["arm"]] = row
    matched, unmatched = [], []
    for key, arms in sorted(by.items(), key=lambda item: str(item[0])):
        if set(arms) != set(ARMS):
            unmatched.append({"key": list(key), "why": "one arm missing"})
        elif _condition(arms["mcp"]) != _condition(arms["baseline"]):
            differ = sorted(k for k in MATCHED
                            if _condition(arms["mcp"])[k] != _condition(arms["baseline"])[k])
            unmatched.append({"key": list(key), "why": f"conditions differ: {differ}"})
        else:
            matched.append((arms["mcp"]["success"], arms["baseline"]["success"]))
    b = sum(1 for m, o in matched if m and not o)
    c = sum(1 for m, o in matched if o and not m)
    return {"matched": len(matched), "both": sum(1 for m, o in matched if m and o),
            "neither": sum(1 for m, o in matched if not (m or o)), "only_mcp": b,
            "only_baseline": c, "p_two_sided": sign_test(b, c), "unmatched": unmatched}


def report(rows: list[dict[str, Any]], case_set: dict[str, Any],
           min_pairs: int = MIN_PAIRS) -> dict[str, Any]:
    by_arm = {arm: metrics([r for r in rows if r["arm"] == arm]) for arm in ARMS}
    cases = sorted({r["case"] for r in rows})
    by_case = {case: {arm: rate([r for r in rows if r["scored"] and r["case"] == case
                                 and r["arm"] == arm], lambda r: r["success"])
                      for arm in ARMS} for case in cases}
    paired = pairs(rows)
    synthetic = sum(1 for r in rows if r["synthetic"])
    models = sorted({str(r["agent"].get("model")) for r in rows})
    mixed = sum(1 for r in rows if r.get("single_model") is False)
    if synthetic:
        verdict = f"none: {synthetic} of {len(rows)} trials are synthetic, not agent runs"
    elif mixed:
        verdict = f"none: {mixed} trials used a model besides the one they name"
    elif paired["matched"] < min_pairs:
        verdict = f"none: {paired['matched']} matched pairs, fewer than {min_pairs}"
    elif set(cases) != set(case_set.get("cases", cases)):
        verdict = "none: not every case of the set was run"
    elif paired["p_two_sided"] is not None and paired["p_two_sided"] < 0.05:
        better = "mcp" if paired["only_mcp"] > paired["only_baseline"] else "baseline"
        verdict = (f"{better} succeeded more often (exact McNemar p = "
                   f"{paired['p_two_sided']}, {paired['matched']} pairs, models {models})")
    else:
        verdict = (f"no difference detected (exact McNemar p = {paired['p_two_sided']}, "
                   f"{paired['matched']} pairs, models {models})")
    return {"benchmark": "rdsa-mcp-agents", "scorer_version": SCORER_VERSION,
            "case_set": {k: case_set[k] for k in ("version", "digest") if k in case_set},
            "models": models, "arms": by_arm, "by_case": by_case, "pairs": paired,
            "comparative_claim": verdict}


def _tokens(u: dict[str, Any]) -> str:
    if not u["of"]:
        return "n/a"
    cached = u["cache_read_input_tokens"] + u["cache_creation_input_tokens"]
    return f"{u['input_tokens']:,}, {cached:,}, {u['output_tokens']:,} (of {u['of']})"


def markdown(result: dict[str, Any]) -> str:
    def cell(m: dict[str, Any]) -> str:
        if not m["of"]:
            return "n/a (0)"
        low, high = m["ci95"]
        return f"{m['count']}/{m['of']} ({100 * m['rate']:.0f} %, {100 * low:.0f}-{100 * high:.0f})"

    names = ["success", "success_without_manual_edits", "clean_build", "frame_agreement",
             "body_agreement", "answer_key_reads",
             "false_approvals", "bogus_claims", "correct_clarifications",
             "needless_clarifications", "recovery"]
    arms = result["arms"]
    lines = [f"# Agent benchmark, case set v{result['case_set'].get('version')} "
             f"({str(result['case_set'].get('digest'))[:12]})", "",
             f"Models: {', '.join(result['models'])}. Scorer {result['scorer_version']}.",
             "", "| Measure | With RDSA MCP | Without |", "|---|---|---|"]
    lines += [f"| {n.replace('_', ' ')} | {cell(arms['mcp'][n])} | "
              f"{cell(arms['baseline'][n])} |" for n in names]
    t = {a: arms[a]["time_to_accepted_s"] for a in ARMS}
    lines.append(f"| median time to accepted output | {t['mcp']['median']} s of "
                 f"{t['mcp']['of']} | {t['baseline']['median']} s of {t['baseline']['of']} |")
    lines.append(f"| retries, manual edits | {arms['mcp']['retries']}, "
                 f"{arms['mcp']['manual_edits']} | {arms['baseline']['retries']}, "
                 f"{arms['baseline']['manual_edits']} |")
    lines.append(f"| skipped | {arms['mcp']['skipped'] or 0} | "
                 f"{arms['baseline']['skipped'] or 0} |")
    u = {a: arms[a]["usage"] for a in ARMS}
    lines.append(f"| tokens in, cached, out | {_tokens(u['mcp'])} | {_tokens(u['baseline'])} |")
    lines.append(f"| list price | {u['mcp']['list_price_usd']} USD | "
                 f"{u['baseline']['list_price_usd']} USD |")
    c = arms["mcp"]["rdsa_calls"]
    calls = (f"{c['median']} (of {c['of']}); {c['no_work_calls']} called no authoring or "
             "export tool" if c["of"] else "not recorded")
    lines.append(f"| RDSA calls per trial, median | {calls} | n/a |")
    p = result["pairs"]
    lines += ["", f"Pairs: {p['matched']} matched ({p['both']} both, {p['only_mcp']} only "
              f"with MCP, {p['only_baseline']} only without, {p['neither']} neither), "
              f"{len(p['unmatched'])} unmatched.", "",
              f"Comparative claim: {result['comparative_claim']}.", ""]
    return "\n".join(lines)
