# Components and the lock of a workcell

Issue #320. A workcell names the components it needs, such as a catalog arm, a gripper of your
own, an adapter plate and a pedestal, each by namespace and a version constraint. RDSA chooses one
release of each and of everything they depend on, and writes the choice to a lock. Commit the
lock: another computer restores exactly the same releases from it, or refuses with the reason.

```
Catalog ─────────┐
                 ├─> solver ─> conflict? ── yes ─> every requester and its chain
Directory        │                  │
registries ──────┘                  no
                                    └─> rdsa-components.lock ─> frozen restore ─> checked files
```

## A release of a component

A directory registry is a folder of `<namespace>/<name>/<release>/component.json` with the
release's files beside it. The sample registry of the tests is
[rdsa/test/fixtures/components/registry](../rdsa/test/fixtures/components/registry).

| Field | What it holds |
| --- | --- |
| `namespace`, `name` | The id `namespace/name`. Lower case, digits, `_` and `-`. |
| `release` | `MAJOR.MINOR.PATCH`, optionally `-prerelease`. |
| `revision` | `sha256:` of the manifest without this field, which holds every asset's hash. It changes whenever a file or a field changes. |
| `type` | `arm`, `end_effector`, `base`, `adapter` or `tool`. |
| `interfaces`, `frames` | What it mounts on or carries, and its named frames (`mount`, `flange`, `tcp`). |
| `units` | `length` m or mm, `angle` rad or deg, `mass` kg or g. |
| `requires_schema` | The schemas it needs, such as `{"rdsa.robot-definition": "^1.0"}`. A release this RDSA cannot read is skipped, with `COMPONENT_SCHEMA_INCOMPATIBLE`. |
| `assets` | Every file: relative `path`, `sha256`, `size`, `role`. |
| `origins` | Where it came from, such as a git URL and commit. |
| `dependencies` | `{"acme/adapter": "^1.0"}`. |
| `redistribution` | `policy` `allowed`, `blocked` or `unknown`, and the license. |

Authors write the manifest without `assets` and `revision`, then run
`rdsa-components seal <folder>`, which lists the files and writes the revision. Reading a release
checks every file's size and hash. Links, absolute paths, `..` and changed files are refused,
and that release is never chosen.

**Nothing in a component is run.** Keys such as `scripts`, `hooks` or `postinstall` give the
warning `COMPONENT_SCRIPTS_IGNORED`, and nothing else happens.

### Catalog parts

The catalog is the namespace `catalog`. A part is `catalog/<part id>`, and a bare id such as
`ur5e` means `catalog/ur5e`, so the catalog's ids work as before. Catalog parts have no releases
(`unversioned`) and take only the constraint `*`. Their revision is the digest of the catalog
record, so a change in the catalog shows up as a changed revision. Their geometry comes from
their ROS packages, so their policy is `unknown`.

### Namespaces

Each namespace belongs to one provider. If two registries both offer `acme`, or a registry
offers `catalog`, the result is `COMPONENT_NAMESPACE_COLLISION`, naming both providers. RDSA
never lets one provider silently hide the other.

## The workcell

`rdsa-components.json`:

```json
{"schema": "rdsa.workcell", "version": "1.0",
 "requires": {"catalog/ur5e": "*", "acme/gripper": "^1.0", "acme/pedestal": "^1.0"},
 "assemblies": {"cell_a": ["catalog/ur5e", "acme/gripper", "acme/pedestal"]}}
```

Constraints are `*`, `1.2.0` or `=1.2.0`, `^1.2`, `~1.2.3`, or comparators joined by commas such
as `>=1.1.0,<2.0.0`. A prerelease is chosen only when a constraint names it exactly.

`rdsa-components.lock` holds the requirements and, for each package, its id, release,
revision, provider name, type and identity (interfaces, frames, units), the releases it
depends on, who asked for it, its terms, origins and assets. It holds no folder of this computer
and no token. The `--registry NAME=FOLDER` flag binds a provider name to a folder on each
computer. The lock carries its own digest, so a lock edited by hand is refused with
`COMPONENT_LOCK_INVALID`. Every lock written is also kept in `.rdsa-components/history/`.

## Commands

`rdsa-components [--workcell DIR] [--registry NAME=FOLDER]... [--catalog-file catalog.yaml |
--no-catalog] <command>`. Each command writes JSON on stdout. The exit code is 0 when the
command is done, 1 when it is refused (with the diagnostics), and 2 for bad usage.

| Command | What it does |
| --- | --- |
| `search [TEXT] [--type T]` | The newest release of each component that matches. |
| `add ID [CONSTRAINT] [--assembly A]` | Adds an explicit requirement, after checking that some release meets it. |
| `lock [--accept-review]` | Resolves the workcell and writes the lock. Entries that are already locked keep their release while it still fits. |
| `restore` | Frozen mode. Checks each locked release and its files, and never picks another release. |
| `explain ID` | Who asked for the component, with which constraint, the chain from the workcell, and which assemblies use it. |
| `update ID [--to C] [--apply] [--accept-review]` | Stages a move of one component. Shows what is added, removed and changed, and the affected assemblies. |
| `history`, `rollback [--entry N]` | The locks written before. Rollback makes an earlier lock current again, along with its requirements. |
| `bundle DEST` | Copies the redistributable components into a new folder. |
| `seal FOLDER` | For an author: lists the release's files and writes its revision. |

Private mirrors, sources, snapshots and the `mirror` commands are in [mirrors.md](mirrors.md).

MCP has the same operations as tools: `search_components`, `lock_components` (with `frozen`),
`explain_component` and `update_component`. A workcell's path is relative to `--output`, and
registries are bound with `--component-registry NAME=FOLDER`.

### Frozen restore

`restore` refuses with these codes, and never chooses the latest release instead:

| Code | When |
| --- | --- |
| `COMPONENT_LOCK_MISSING` | No provider here has the locked release. |
| `COMPONENT_LOCK_CHANGED` | The release is there, but its revision or a file differs from the lock. |
| `COMPONENT_LOCK_STALE` | `rdsa-components.json` asks for other components than the lock. |

### Updates and review

`update` lets only the named component move off its lock. Every other entry keeps its locked
release unless the move needs it changed. The plan lists each change and the assemblies whose
components (or their dependencies) moved. Nothing is written without `--apply`. An update that
fails leaves the lock byte for byte as it was.

A change of identity needs `--accept-review` on top of `--apply`. That covers the same release
number with other content, and also another type, other frames, other interfaces or another
provider. Without it, `COMPONENT_REVIEW_REQUIRED` lists those entries.

### Conflicts and cycles

When no release satisfies every constraint on a component, `COMPONENT_VERSION_CONFLICT` lists
each requester, its constraint and its chain from the workcell. `COMPONENT_DEPENDENCY_CYCLE`
names the loop, for example `x/a -> x/b -> x/c -> x/a`. `COMPONENT_NOT_FOUND` lists the
requesters of an id that no provider has.

### Redistribution

`bundle` copies a component only when its policy is `allowed`. A `blocked` or `unknown`
component, which includes every catalog part, goes to `requirements.json` with its id, release,
revision, origins and the hash of each asset, but none of its files. Whoever receives the bundle
fetches those components from their origins and checks them against the hashes.

## Transcript

This run uses the sample registry, without the 1.1.0 releases at first. Output is shortened.

```console
$ rdsa-components --workcell cell --registry acme=registry --catalog-file rdsa_parts/catalog.yaml lock
{"status": "ok", "result": {"applied": true, "digest": "sha256:b4ac465c…",
 "packages": {"acme/adapter": "1.0.0", "acme/gripper": "1.0.0", "acme/pedestal": "1.0.0",
              "acme/screwdriver": "2.0.0", "catalog/ur10e": "unversioned",
              "catalog/ur5e": "unversioned"}, …}}

# acme/gripper 1.1.0 and acme/adapter 1.1.0 are published
$ rdsa-components … update acme/gripper
{"status": "ok", "result": {"applied": false, "affected_assemblies": ["cell_a"],
 "changes": {"added": [], "removed": [], "changed": [
   {"id": "acme/adapter", "from": "1.0.0", "to": "1.1.0", "identity_changed": false, …},
   {"id": "acme/gripper", "from": "1.0.0", "to": "1.1.0", "identity_changed": false, …}]}, …}}

# the workcell pins acme/gripper =1.1.0 and acme/adapter =1.0.0
$ rdsa-components … lock
{"status": "refused", "diagnostics": [{"code": "COMPONENT_VERSION_CONFLICT",
  "entity": "acme/adapter", "expected": ["=1.0.0", ">=1.1.0,<2.0.0"],
  "message": "acme/gripper@1.1.0 needs acme/adapter >=1.1.0,<2.0.0, but 1.0.0 was chosen for another requester",
  "observed": [
    {"requested_by": "acme/gripper@1.1.0", "constraint": ">=1.1.0,<2.0.0", "chain": ["workcell", "acme/gripper@1.1.0"]},
    {"requested_by": "workcell", "constraint": "=1.0.0", "chain": ["workcell"]}], …}]}
```

`rdsa/test/test_components.py` covers each acceptance criterion of #320:

- Two copies at different roots, with folders and requirements in random order, write the same
  lock bytes, and a relocated copy restores it.
- Frozen mode refuses a missing, changed or stale entry.
- Namespaces coexist, and collisions, conflicts and cycles are reported.
- An update changes only the gripper and the adapter, and only `cell_a`. A failed update
  changes nothing, and a rollback gives back the earlier lock.
- A blocked tool is listed as a requirement and none of its files are in the bundle.
- Manifest scripts never run.
