# Engineering projects

A project keeps the components an engineer is authoring (RobotDefinition, #292), the assembly they chose
(AssemblySpec, #234) and the files those use, across restarts, moves, failed saves and handoffs between the page
and an agent (#294). The code is in [`rdsa/rdsa/project/`](../rdsa/rdsa/project) and, for the browser,
[`frontend/src/projectArchive.ts`](../frontend/src/projectArchive.ts). MCP (#298), the HTTP API, the CLI and the
Robot Designer (#301, #304) call these services; none of them writes a project by itself.

## Layout

A project is a folder in the output root of a [`Workspace`](workspace.md). Asset files are read from its input root.

```
<name>/
  project.json             schema rdsa.project 1.x, id, name; keys RDSA does not know are kept
  revisions/r000001/       one folder per revision, never changed after it is published
    revision.json          number, parent, op, created, message, content, digest, locations, files
    components/<id>.json   a RobotDefinition, as definition.to_json writes it
    assembly.json          an AssemblySpec, if one is chosen
  blobs/sha256/<hex>       bytes of embedded assets, named by their SHA-256, written once
  evidence/00000001.json   records of checks and their results, append-only (#314), and the
                           approvals of finalize_draft (kind approval, #466, authoring.md)
  local/                   bindings of this computer: never archived
  outputs/                 generated files: never archived
```

`revision.json` records `content`: the `identity()` of each component, the digest of the assembly and, for each
asset, its SHA-256, size and mode. `digest` is the digest of `content`; a comparison (#312) or an evidence record
(#314) binds to it. `locations` holds where a reference asset was found, relative to the input root. It is not
part of the digest, so moving a file does not change the revision's identity. `files` holds the SHA-256 of each
file of the revision folder, so damage is found on every read.

Assets have one of two modes. An embedded asset is copied into `blobs/` and travels with the project. A reference
asset stays where it is; the project keeps its digest and its relative path, and checks the file each time it
opens. No path of this computer is stored anywhere in a project, an archive or a description.

## Saving

| Call | Result |
|---|---|
| `ProjectStore.create(name, id, ...)` | A new project with revision 1. `OUTPUT_EXISTS` if the name is taken |
| `save(name, base, components=, remove=, assembly=)` | Revision base + 1 with these components replaced, added or removed |
| `add_asset(name, base, path, source, mode)` | The input-root file `source` as the asset `path`, embedded or referenced |
| `relink(name, base, path, source, refresh=False)` | Point an asset at a file at another place |
| `undo(name, base)`, `redo(name, base)` | A new revision with the content of the one before, or of the one undone |
| `open(name)` | The newest valid revision, its asset states and every finding. Never writes |
| `validate(name)` | What `open` finds, plus the warnings of each component as a draft |
| `append_evidence(name, record)`, `evidence(name)` | Evidence records by sequence |
| `export_archive(store, name, output, history=False)` | The project as a new ZIP in the output root |
| `import_archive(store, archive, name)` | A ZIP of the input root as the new project `name` |
| `migrate(store, name, new_name)` | The project in the current version, as a new project |
| `ProjectSession.open(name)` | The project and a handle for this session and workspace |

Every edit names the revision it started from. A revision is built in the private staging folder and published
with one rename to `revisions/r<N+1>` that fails if the name is taken. So:

- A failed save, a full disk or a killed process leaves revision N as it was. The staging folder is removed, or
  swept later by `sweep_stale()`.
- Of two editors who both started from N, one is accepted. The other gets `PROJECT_REVISION_CONFLICT` with the
  current head, what changed since N and which of those it also changed (see
  [the sample](../schemas/examples/project/stale-edit-response.json)). Nothing of it was written.
- A component whose mesh records a SHA-256 other than the project's asset is refused
  (`PROJECT_ASSET_DIGEST_MISMATCH`). A mesh that names a file the project does not hold yet is a warning: the
  draft stays saveable.

History only grows. Undo and redo are revisions too (`op` undo or redo), and replaying the ops gives the undo and
redo stacks, so they survive a restart. A new edit after an undo drops the redo stack. Undo, redo and migration
copy content exactly: units as given and their conversions (in `provenance`), sources and `extensions` stay.

Retention keeps the newest 200 revisions (`ProjectStore(retention=...)`) and the blobs they use. Older revisions
are moved to staging and removed; undo reaches back as far as the kept ones.

## Opening and recovery

`open` compares each revision's files with its `revision.json`. A damaged revision
(`PROJECT_REVISION_DAMAGED`, a warning) is skipped and kept on disk for inspection, and the newest undamaged one
opens (`PROJECT_RECOVERED`). The next save starts from that one with the next free number. A project with no
readable revision is refused (`PROJECT_NO_VALID_REVISION`).

Verifying a revision means hashing its files and validating its definitions, so it is done once per process and
then reused while the revision folder is unchanged (#403). With every result the process keeps a signature of the
folder: the path, mode, size, inode, modification time and change time (in ns) of each entry, as `lstat` gives
them. A rewritten file changes its change time even when its size stays and its modification time is set back; a
replaced one changes its inode; an added, removed or linked file changes the list. Any of these verifies the
revision again, so damage is found as before. A file changed less than 50 ms before it was verified (2 s on a file
system with whole-second times, such as FAT) is not trusted yet and is verified again next time, as git does with
"racy" files. History, undo and retention use only a short summary of each revision (its op and the blobs it
uses); a whole revision is read for the head and for the revision an undo, redo or conflict needs. The cache is
shared by every `ProjectStore` of the process and bounded (2,048 summaries, two whole revisions: the head and the one a save just wrote). An edit at
revision 105 of the #300 demo robot takes the same 0.04 s as one at revision 6; before, it took 0.97 s.

Each asset is `embedded`, `bound` (the referenced file has the recorded bytes), `missing`
(`PROJECT_ASSET_MISSING`) or `changed` (`PROJECT_ASSET_CHANGED`). A missing file is relinked: identical bytes at a
new path give a `relink` revision with the same digest, so every component and every result keeps its identity.
Other bytes are refused (`PROJECT_ASSET_CONTENT_CHANGED`) unless `refresh=True`. Then the meshes that use the asset
record the new SHA-256, their components get new identities, and `Saved.invalidated` lists them, so their
results are stale (#314).

A handle from `ProjectSession` lives only in its process. After a restart it is `HANDLE_UNKNOWN`; opening the
project again gives a fresh handle for the same revision digest. A moved project folder opens the same way: all
its paths are relative.

## Archives

The archive holds `project.json`, the head revision (all kept revisions with `history=True`), the blobs they use
and the evidence. It never holds `local/` or `outputs/`. Members are stored uncompressed, sorted and with one fixed
time, so the same project gives the same bytes. Importing unpacks with the checks of
[`archives.py`](../rdsa/rdsa/workspace/archives.py) (no links, no `..`, no member twice, also by case, bounded
sizes), refuses anything but a project at the top (`PROJECT_ARCHIVE_UNEXPECTED_MEMBER`), checks every revision and
blob by its hash and publishes the project with one rename under a free name.

The page reads the same archive with `openArchive()` in `frontend/src/projectArchive.ts`: the same member checks,
the version, every revision file and blob by SHA-256, and the fallback to the newest undamaged revision. It does
not recompute definition identities; it trusts them through the file hashes it checked. Its test opens an archive
that `rdsa/test/test_project.py` writes (`RDSA_WRITE_CASES=1` updates it).

## Versions

A reader takes every 1.x project and refuses another major version without writing (`PROJECT_UNSUPPORTED_VERSION`).
A minor version only adds optional keys. `migrate` writes a new project and never touches its source; keys of
`project.json` and `revision.json` that it does not know are kept, and `migrated_from` records the old version.
[`migration-result.json`](../schemas/examples/project/migration-result.json) and
[`project-inventory.json`](../schemas/examples/project/project-inventory.json) are samples.

## Not yet

- No MCP tool, HTTP route, CLI command or page uses projects yet: #298, #301 and #304 add them on these services.
- AssemblySpec 1.0 cannot name a component of the project as its source; #297 adds that kind.
- Two processes that save at the same moment are kept apart by the rename. Two that prune at the same moment are
  not coordinated beyond it; each only removes revisions older than the newest 200.
