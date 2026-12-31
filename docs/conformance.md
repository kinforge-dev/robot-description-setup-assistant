# Conformance across interfaces

RDSA answers through five interfaces: the Python API (`rdsa.api.Client`), the MCP server
(`rdsa-mcp`), the command line (`rdsa`), the web server's routes and the TypeScript that the
website and the offline Robot Designer run in the browser. Each one has its own tests. Those can
all pass while two interfaces disagree about the same input, so the conformance suite of #476
asks every interface the same engineering questions and compares the answers.

## What is compared

The cases are in [`rdsa/test/fixtures/conformance/cases-1.json`](../rdsa/test/fixtures/conformance/cases-1.json),
a versioned file. A case names an operation, its arguments, the steps before it (a draft, a
deleted frame, a finalized arm) and what the answer must hold:

- the status and the outcome (the CLI's exit code follows from the outcome), and the field a
  `needs_input` answer asks for;
- each diagnostic's code, category, path, entity and unit;
- facts: values at paths in the answer, such as `result.frames[name=arm.tcp].xyz_m` or
  `result.identity`;
- effects: whether the input and output folders changed, and with `then`, what one more call
  afterwards sees, such as the project's revision after a refused edit.

Wording and the values a diagnostic quotes are not compared: the MCP server's disclosure policy
may withhold them. Only incidental values are normalized: handles become `<handle:kind>`, and
the test's own folders `{inputs}` and `{outputs}`. A difference fails with the case, the
interface and the field, such as

    millimetres_to_metres through python differs from fixtures/conformance/cases-1.json:
    /facts/result.frames[name=arm.tcp].xyz_m[2]: expected 0.15, observed 150.0

The suite tests itself the same way: it makes one operation answer metres as millimetres, drop a
diagnostic and accept a stale edit, and checks that each fails with its interface and field.

## How each interface is run

| Interface | How | Test |
|---|---|---|
| python | `rdsa.api.Client` in the test's own process | `rdsa/test/test_conformance.py` |
| mcp | `python -m rdsa.mcp` over stdio through the MCP SDK's client, one server per case | `rdsa/test/test_conformance.py` |
| cli | `python -m rdsa.cli`, one process per call: its JSON and its exit code | `rdsa/test/test_conformance.py` |
| http | `rdsa.server.app` through FastAPI's test client | `rdsa/test/test_conformance.py` |
| browser | the page's own functions in vitest, with every network call failing | `frontend/src/__tests__/conformance.test.ts` |

The browser's cases are `frontend/src/__tests__/conformanceCases.json`, which the Python test
writes from the fixture with RDSA's own readers (the catalog as the website gets it, each draft
as the Designer opens it), so both sides read one source.

## The handoff from an agent to the Designer and back

`rdsa/test/test_conformance_handoff.py` and `frontend/src/__tests__/DesignerHandoff.test.tsx`
hand one draft across three interfaces:

1. The agent's project: the two-link arm at revision 2, then revision 3, in which the agent
   deleted the TCP frame. Both are exported as ZIPs (`handoffCases.json`).
2. The engineer, in the Designer page: opens revision 2 and moves the TCP in the inspector, and
   exports a change. Then opens revision 3, in which that frame is gone. Cancelling the choice
   keeps their work on revision 2. Keeping their frame over the deletion puts the whole frame
   back, and they export a second change (`handoffChange.json`).
3. The agent again, in a new `rdsa-mcp` process: the change made on revision 2 is refused with
   `PROJECT_REVISION_CONFLICT`, and nothing in the project changes. The change made on revision
   3 applies as revision 4. The finalized arm has the identity that RDSA's Python gives the
   definition the page ended with, and `resolve_assembly` places the TCP where the engineer
   typed it. The Python API, given the same file, gets the same identity.

## Running it

    cd rdsa && python -m pytest test/test_conformance.py test/test_conformance_handoff.py
    cd frontend && npx vitest run conformance DesignerHandoff

The MCP cases need `pip install './rdsa[mcp]'` and the HTTP cases `'./rdsa[web]'` and `httpx`.
Neither needs ROS. With `RDSA_CONFORMANCE_REPORT=<file>`, the Python run writes a report: one
row per case and interface, pass, fail or unsupported, with the difference or the reason. CI's
`conformance` job runs both sides on each pull request and keeps the report as an artifact.

After a change to the cases, write the browser's cases and the matrix below again:

    cd rdsa && RDSA_WRITE_CASES=1 python -m pytest test/test_conformance.py test/test_conformance_handoff.py
    cd frontend && RDSA_WRITE_CASES=1 npx vitest run DesignerHandoff

## The matrix

"unsupported" means the interface does not offer the operation, and the case says why. It is a
gap, not a failure. "with a difference" means the interface offers it, but the case states one
way in which its answer is meant to differ. Runtime checks (ROS builds, simulators) are not part
of this suite; they stay in their own CI jobs.

<!-- conformance matrix: written by rdsa/test/test_conformance.py -->

| Case | What it checks | python | mcp | cli | http | browser |
|---|---|---|---|---|---|---|
| `catalog_search` | A valid read: arms that carry 10 kg or more, from a catalog file | yes | yes | yes | yes | yes |
| `catalog_unknown_part` | A part that is not in the catalog is bad input, named by its id | yes | yes | yes | yes, with a difference | unsupported |
| `catalog_unreadable` | An explicit environment failure: the catalog file cannot be read | yes | yes | yes | unsupported | unsupported |
| `assembly_unknown_parent` | An invalid assembly graph: an instance hangs from an instance that is not there | yes | yes | yes | unsupported | yes |
| `assembly_duplicate_instance` | An invalid assembly graph: two instances with one id | yes | yes | yes | unsupported | yes |
| `missing_unit` | A missing engineering fact: link1.stl has no length unit, so the draft asks for it | yes | yes | unsupported | unsupported | yes |
| `incomplete_mass` | Incomplete mass facts: for a dynamic model link1 needs a mass, a centre of mass and an inertia | yes | yes | unsupported | unsupported | yes |
| `stale_revision` | An edit from a revision that is no longer the newest is refused and writes nothing | yes | yes | unsupported | unsupported | unsupported |
| `deleted_frame_questions` | A deleted frame: without its flange the arm cannot be finalized, and the draft says which frame is missing | yes | yes | unsupported | unsupported | yes |
| `edit_deleted_frame` | An edit of a frame that was deleted is refused, names the frame and writes nothing | yes | yes | unsupported | unsupported | yes, with a difference |
| `stale_edit_of_deleted_frame` | An edit made on an older revision, of a frame a newer revision deleted, is a revision conflict, not an unknown frame | yes | yes | unsupported | unsupported | unsupported |
| `finalized_identity` | Millimetres are given and the arm is finalized: the same component identity through every interface | yes | yes | unsupported | unsupported | unsupported |
| `millimetres_to_metres` | A joint 100 mm above the mount and a mesh in millimetres: every frame is placed in metres | yes | yes | unsupported | unsupported | yes |
| `target_refuses_source` | An unsupported target: the urdf target writes catalog parts only, so an authored arm is refused before anything is written | yes | yes | unsupported | unsupported | unsupported |
| `target_unknown` | A target that no exporter declares is bad input | yes | yes | unsupported | unsupported | unsupported |
| `policy_denied` | Execution policy, denied: a session without an output folder may not start a draft | yes | yes | unsupported | unsupported | unsupported |
| `policy_permitted` | Execution policy, permitted: with an output folder the same request starts the project, and only there | yes | yes | unsupported | unsupported | unsupported |
| `recipe_dry_run` | A dry run checks a recipe and leaves the output folder untouched | yes | unsupported | yes | unsupported | unsupported |
| `recipe_dry_run_read_only` | Execution policy, denied, for a dry run: a recipe that exports needs an output folder, and says so before anything runs | yes | unsupported | yes | unsupported | unsupported |

Gaps and differences, as the cases state them:

- `catalog_unknown_part`, http (difference): The page's route answers 404 with a message and no diagnostic code: it is an address for the page, not an operation envelope.
- `catalog_unknown_part`, browser: the website and the Designer list parts; neither describes one by id
- `catalog_unreadable`, http: the web server reads its catalog when it starts and does not start without one
- `catalog_unreadable`, browser: the website ships its catalog as files
- `assembly_unknown_parent`, http: the page's assembly routes take one arm, gripper and base by kind, not a graph
- `assembly_duplicate_instance`, http: the page's assembly routes take one arm, gripper and base by kind, not a graph
- `missing_unit`, cli: drafts reach the CLI only as the draft steps of a recipe (rdsa replay)
- `missing_unit`, http: the web server has no drafts; the Designer works on files
- `incomplete_mass`, cli: drafts reach the CLI only as the draft steps of a recipe (rdsa replay)
- `incomplete_mass`, http: the web server has no drafts; the Designer works on files
- `stale_revision`, cli: drafts reach the CLI only as the draft steps of a recipe (rdsa replay)
- `stale_revision`, http: the web server has no drafts; the Designer works on files
- `stale_revision`, browser: the Designer keeps no project store; an older file is caught when it is opened and when its change is applied (test_conformance_handoff.py)
- `deleted_frame_questions`, cli: drafts reach the CLI only as the draft steps of a recipe (rdsa replay)
- `deleted_frame_questions`, http: the web server has no drafts; the Designer works on files
- `edit_deleted_frame`, cli: drafts reach the CLI only as the draft steps of a recipe (rdsa replay)
- `edit_deleted_frame`, http: the web server has no drafts; the Designer works on files
- `edit_deleted_frame`, browser (difference): The page names the edit by its entity path (two_link_arm/frames/flange/name), the server by its place in the request (edits[0]); both name the code.
- `stale_edit_of_deleted_frame`, cli: drafts reach the CLI only as the draft steps of a recipe (rdsa replay)
- `stale_edit_of_deleted_frame`, http: the web server has no drafts; the Designer works on files
- `stale_edit_of_deleted_frame`, browser: the Designer keeps no project store; an older file is caught when it is opened and when its change is applied (test_conformance_handoff.py)
- `finalized_identity`, cli: drafts reach the CLI only as the draft steps of a recipe (rdsa replay)
- `finalized_identity`, http: the web server has no drafts; the Designer works on files
- `finalized_identity`, browser: the page has no identity function; the handoff test checks that the identity survives the Designer (test_conformance_handoff.py)
- `millimetres_to_metres`, cli: a part's handle lives as long as its process, so the CLI resolves only catalog parts and recipes
- `millimetres_to_metres`, http: the web server has no drafts; the Designer works on files
- `target_refuses_source`, cli: a part's handle lives as long as its process, so the CLI resolves only catalog parts and recipes
- `target_refuses_source`, http: the web server's export routes take catalog parts only
- `target_refuses_source`, browser: the website downloads packages the server or the release built
- `target_unknown`, cli: a part's handle lives as long as its process, so the CLI resolves only catalog parts and recipes
- `target_unknown`, http: the web server's export routes take catalog parts only
- `target_unknown`, browser: the website downloads packages the server or the release built
- `policy_denied`, cli: drafts reach the CLI only as the draft steps of a recipe (rdsa replay)
- `policy_denied`, http: the web server has no drafts; the Designer works on files
- `policy_denied`, browser: the Designer writes only the files the engineer downloads
- `policy_permitted`, cli: drafts reach the CLI only as the draft steps of a recipe (rdsa replay)
- `policy_permitted`, http: the web server has no drafts; the Designer works on files
- `policy_permitted`, browser: the Designer writes only the files the engineer downloads
- `recipe_dry_run`, mcp: an agent's calls are recorded as a recipe; the recipe is replayed by the Python API and the CLI
- `recipe_dry_run`, http: the web server does not replay recipes
- `recipe_dry_run`, browser: the website does not replay recipes
- `recipe_dry_run_read_only`, mcp: an agent's calls are recorded as a recipe; the recipe is replayed by the Python API and the CLI
- `recipe_dry_run_read_only`, http: the web server does not replay recipes
- `recipe_dry_run_read_only`, browser: the website does not replay recipes

<!-- end of the conformance matrix -->
