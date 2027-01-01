# Export targets from other packages (#478)

An export target, such as `urdf_bundle` or `mjcf`, is a `rdsa.targets.Target`. Its parts are:

- an id and versions;
- an options model;
- what it does with each feature of a model;
- the sources it can be written from;
- an exporter, a probe, and an optional verifier.

The built-in targets are in `rdsa/rdsa/targets/`. A target can also come from another installed
Python package, an **adapter**. An adapter goes through the same registration, so MCP, the CLI,
the Python API, `check_export`, workflow plans and `verify_artifact` take it without a code
change. RDSA does not import an adapter's code unless the operator names it.

The reference adapter is [examples/target-adapter](../examples/target-adapter). It is a small
package outside `rdsa` with two targets: `fixture_text`, which writes a text listing of the
model, and `fixture_sdk`, whose runtime is never installed.

## Enable, disable, remove

```bash
pip install ./examples/target-adapter              # the operator installs it; RDSA never does
rdsa-mcp --target-plugin fixture_text ...          # and names each target to load
rdsa --target-plugin fixture_text capabilities
```

In Python: `Client(..., target_plugins=["fixture_text"])`. To check a target:
`python -m rdsa.targets.conformance --target-plugin fixture_text fixture_text`.

`get_capabilities` lists every installed adapter under `adapters`, with its state:

| State | Meaning |
|---|---|
| `enabled` | Named by the operator, loaded, and registered. Its targets are in `targets`. |
| `disabled` | Installed but not named. Only its metadata was read, and nothing of it was imported. |
| `refused` | Named, but not loaded. The diagnostics say why. |

To disable an adapter, leave out its `--target-plugin`. To remove it, `pip uninstall` it. A
flag that names an adapter which is no longer installed gives `refused` with
PLUGIN_NOT_INSTALLED, and the built-in targets stay as they are.

## Adapter protocol 1

An adapter declares two entry points for each target in its package metadata:

```toml
[project.entry-points."rdsa.targets"]
fixture_text = "rdsa_fixture_target:text_target"   # a callable that returns the Target

[project.entry-points."rdsa.target_protocols"]
fixture_text = "rdsa.targets.protocol:v1"           # the adapter protocol it implements
```

An entry point has to name an object, so the protocol is named as an attribute of
`rdsa.targets.protocol` (`v1` is protocol 1). RDSA reads that name from the metadata; it does
not import anything to learn the protocol.

RDSA reads both from metadata before it imports anything. It then refuses the adapter, and
registers none of its targets, in these cases, always in this order:

1. PLUGIN_NOT_INSTALLED: no installed package has the id.
2. PLUGIN_DUPLICATE_ID: two packages have the id, or it is a built-in target's id. An adapter
   never replaces a target.
3. PLUGIN_VERSION_MISMATCH: it declares no protocol, or one that this RDSA does not load (it
   loads `1`).
4. PLUGIN_LOAD_FAILED: importing it or calling its callable raised an exception. The server
   goes on.
5. PLUGIN_INVALID: the callable did not return a `Target` with the entry point's id.

If one adapter is refused, the built-in targets and the other adapters still work.

The `Target` an adapter returns is held to the contract of the built-in targets:

| Part | Contract |
|---|---|
| `id` | Lower case, digits and `_`. The same as the entry point's name. |
| `version` | Of what it writes. It changes whenever the output changes, because it is part of the producer identity and of the export's request key (#468). |
| `target_version` | The runtime or format version it writes for. |
| `options` | A pydantic model with a default for every field. `get_capabilities` with `detail` publishes its schema. |
| `support` | Feature pattern to `preserved`, `mapped`, `approximated`, `unsupported` or `unchecked`. The first pattern that matches decides, so put the specific patterns first. A feature that no pattern names is `unchecked`. An `unsupported` feature is refused in strict mode, and an `approximated` one needs the user's consent (TARGET_APPROXIMATION_NEEDS_CONSENT). Both are refused before anything is written. |
| `sources` | What it can be written from: `catalog`, `imported`, `authored`, `mixed`. The default is the catalog only (#470). |
| `probe` | What it needs in order to export here. For an adapter target, RDSA calls it before it writes. If it answers `available: false`, the export is refused with its diagnostics and nothing is published. |
| `export(job)` | Writes into `job.destination`, an empty folder, and returns an `ExportOutput`. Each file it lists must be in that folder and must exist, and so must its `entry`. Otherwise the export is refused with TARGET_OUTPUT_MALFORMED and nothing is published (this also holds for built-in targets). RDSA publishes the folder atomically and never replaces anything. |
| `verifier` | Optional. Its levels, their checks, and a probe for each level. A check's status is `pass`, `fail`, `unknown` or `not_run`. |

The producer identity of an artifact is the target, `target_version`, `version` and the
options. Two exports of the same model with the same options must give the same bytes.

## The conformance suite

`python -m rdsa.targets.conformance [--target-plugin ID ...] ID ...` checks targets with two
small models of its own, in a temporary folder. It needs no catalog, no ROS and no network. It
prints a JSON report and exits 0 only when no check fails:

| Check | Passes when |
|---|---|
| `metadata` | The versions and title are given, every support value is known, and the options have defaults and a JSON schema. |
| `probe` | The probe answers a `Probe`. |
| `refusal` | A mimic joint is refused in strict mode, if the target marks `joint.mimic` unsupported. Otherwise it is `not_run`. |
| `export` | The exporter writes a well-formed output that is published. It is `not_run` when the probe says the runtime is missing. |
| `reproducible` | Two exports of the same model have the same digest and the same producer. |
| `cancellation` | A stop after the exporter returns publishes nothing and leaves no staging folder. |
| `verifier` | Each available level answers checks with a known status. |

Built-in targets that write from the service's source model, such as `urdf_bundle`, get
`not_run` for `export`. Their own tests export them.

CI installs the reference adapter as a wheel in a new environment without ROS (job
`mcp-install`). There it checks that the adapter is disabled until named, enabled when named,
passes the suite, and is refused once uninstalled, with the same built-in targets as before.
`rdsa/test/test_target_plugins.py` covers the refusals, a missing runtime, an unsupported
feature, malformed output, and the use of the flag through MCP, the CLI and Python.

## Trust boundary

An adapter is trusted operator software, like any other package installed in the environment.
RDSA loads one only when the operator names it on the command line or in the API. It never
installs one, fetches one, or takes one from a project file, a recipe, a plan or a tool's
arguments. An enabled adapter runs in the server's process with the server's permissions.
The output checks above catch mistakes. They are not a sandbox.

## Compatibility policy

- The protocol version changes only when an adapter written for the old one could break: a
  required part of `Target`, `ExportJob` or `ExportOutput` is added or changes meaning. This
  RDSA loads protocol `1`.
- Additive changes keep protocol `1`: a new optional field with a default, a new feature name,
  a new source kind. A new feature name is `unchecked` for an adapter that does not name it,
  unless the adapter has a `*` pattern.
- An adapter that depends on `rdsa` should pin the major version of `rdsa` it was tested with.
