# Guidance for agents

RDSA ships its own reviewed guidance (#325, epic #290): what a diagnostic code means, how to
recover, which next call is valid, what each target does with a model feature, and example calls
with the answer they must give. An agent looks it up instead of guessing tool arguments. The
guidance is built from this installation's own tools, targets and runtimes, so it says what is
missing here instead of suggesting a call that fails.

| Interface | How |
|---|---|
| MCP | `search_guidance` (pages) and `get_guidance` (one entry) |
| Command line | `rdsa-guide show MESH_MISSING`, `rdsa-guide search collision mesh`, `rdsa-guide check --run` |
| Web app | "What this means" under each Robot Doctor finding, from `GET /api/guidance/<id>` |

Everything works offline. The index reads no user files, no network and no model API, and it
starts nothing: an installed runtime is only asked for its version.

## Entries

Each entry has a stable id `<kind>:<name>`:

| Kind | Example | Comes from |
|---|---|---|
| `diagnostic` | `diagnostic:MESH_MISSING` | Curated text in `rdsa/rdsa/guidance/curated.py`, one entry per code |
| `question` | `question:payload_meaning` | Curated: a `needs_input` question that a tool asks, and the calls for each answer |
| `feature` | `feature:joint.mimic` | Declared: what every registered target does with it (preserved, mapped, approximated, unsupported) |
| `target` | `target:urdf_bundle` | Declared: format, version, runtime version, verification levels, whether it can export here |
| `profile` | `profile:mujoco` | Doctor's execution profiles, with the runtime range they were reviewed for |
| `frame` | `frame:tcp` | `FRAME_CONVENTIONS` of `rdsa.service.parts`, the same text `describe_part` gives |
| `example` | `example:payload-meaning-question` | Reviewed calls in `rdsa/rdsa/guidance/examples.py` |

An entry holds:

- `version`: the version of the curated text. A new meaning gets a new version.
- `source`: `curated` or `declared`.
- `source_revision`: the RDSA version and a digest of the curated text.
- `units`, `recovery` steps and `verify` commands.
- `next_calls`: calls that fit the tools' schemas here. `fill` names the fields that the agent
  takes from an earlier answer or from the user.
- `related` entries and `examples`.
- `emitted_by`: the modules that report the code.
- `applies`: the tools, targets, profiles and runtime ranges it needs.
- `availability`: `available` or `unavailable`, with reasons.

The reasons an entry is unavailable:

| Code | Meaning |
|---|---|
| `GUIDANCE_TOOL_ABSENT` | A tool it needs is not on this server; its calls are left out |
| `GUIDANCE_TARGET_ABSENT`, `GUIDANCE_PROFILE_ABSENT` | A target or profile it needs is not registered |
| `GUIDANCE_RUNTIME_MISSING` | A runtime it needs is not installed: nothing was run, nothing is claimed |
| `GUIDANCE_RUNTIME_MISMATCH` | The installed runtime is outside the range it was reviewed for |
| `GUIDANCE_GPU_UNVERIFIED` | It needs a GPU. RDSA detects none, so it is never available and never claims a run |
| `GUIDANCE_EXAMPLE_STALE` | The tool's input schema changed since the example was reviewed, or its arguments no longer fit |
| `GUIDANCE_CALL_STALE` | A suggested call no longer fits its tool's schema |

A code that RDSA reports but has no curated text yet gets `GUIDANCE_NOT_FOUND`, with the nearest
ids. Nothing is generated for it.

## Trust

The curated text exists only in two Python modules of the package, and it changes only through a
reviewed change to them. Text from a user's files, a project's `AGENTS.md` or `CLAUDE.md`, a URDF
comment or a tool's answer never enters the index, and a search cannot return it. A test plants
instructions in all of these and checks that the answers stay the same.

## Examples and CI

An example names a tool, its arguments, the folder it reads (`input_root`, in this repository),
and the answer it must give (`expect`: status, codes, the field of a question). It also holds the
`schema_digest` of the tool's input when it was reviewed: a digest of the field names, types,
required fields, enums and bounds, without descriptions. When a schema changes, the example is
`unavailable` and `rdsa-guide check` fails, until someone reviews it again, updates the digest
and raises its version.

| Example | Call | Must answer |
|---|---|---|
| `inspect-missing-collision-mesh` v1 | `inspect_description` on `doctor_broken_arm` | `ok` with `MESH_MISSING` |
| `payload-meaning-question` v1 | `resolve_assembly` with `payload_kg` and no meaning | `needs_input` for `payload_meaning` |
| `doctor-mujoco-profile` v1 | `diagnose_description` with `profiles: ["mujoco"]` | `ok`, report `pass`; `not_run` without MuJoCo 4.2 |

`rdsa-guide check --run --repo .` checks every example and every suggested call against the
installed tools, and runs the examples through the same call path as an MCP client. Exit codes:
0 ok, 1 an example is stale or gives another answer, 2 no such entry. CI runs it in the
`mcp-install` step from a pip-installed rdsa. `rdsa/test/test_guidance.py` adds a deliberately
stale example, a changed schema, a removed target and tool, a missing and a mismatched MuJoCo, a
GPU example, pagination, unknown ids and the real stdio exchange below.

## A compact MCP exchange

From `test_guidance_over_a_real_stdio_client`, shortened:

```text
→ search_guidance {"query": "collision mesh", "kind": "diagnostic", "limit": 2}
← ok "2 entries, 2 shown"
  entries: diagnostic:MESH_MISSING "A mesh file does not exist" (available),
           diagnostic:MESH_URI_EMPTY "A mesh has no file name" (available)

→ get_guidance {"id": "MESH_MISSING"}
← ok "diagnostic:MESH_MISSING v1 (available): A mesh file does not exist"
  category: artifact
  recovery: find the file the URI meant; correct the filename or add the file; ...
  next_calls: diagnose_description {} fill path ("Diagnose again after the fix")
  verify: rdsa-doctor <path>
  examples: example:inspect-missing-collision-mesh

→ get_guidance {"id": "MESH_MISING"}
← error GUIDANCE_NOT_FOUND, expected: diagnostic:MESH_MISSING, diagnostic:INERTIAL_MISSING, ...
```

For a coupled joint, `get_guidance {"id": "feature:joint.mimic"}` lists every target with its
support. A target that only approximates it gets the call `export_model` with
`allow_approximations: ["joint.mimic"]`, to make only after the user agrees.

## Adding guidance

- A code: add an entry to `DIAGNOSTICS` in `curated.py`, with version 1, the modules that report
  it, recovery steps and, where there is one, a next call. The tests check that the code is still
  reported in those modules, and that every related id exists.
- An example: add it to `examples.py` with the digest that `rdsa.guidance.schema_digest` gives
  for its tool's input. Then run `rdsa-guide check --run`.
- After a change, `RDSA_WRITE_CASES=1 pytest rdsa/test/test_guidance.py` writes the web app's
  fixture `frontend/src/__tests__/guidanceEntry.json` again.
