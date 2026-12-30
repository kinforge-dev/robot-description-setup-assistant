# Workspace and execution policy

What RDSA may read, write and run when an agent or a script drives it (#239). The code is in
[`rdsa/rdsa/workspace/`](../rdsa/rdsa/workspace). The MCP server, the CLI and the web API use the same rules.

## Roots

A `Workspace` has an input root, which RDSA only reads, and a separate output root, where it only adds new
entries. The two may not be the same folder or lie inside each other. Every path from a caller is relative and is
checked twice: as written, so that `..` cannot climb out, and after the file system has resolved its symlinks, so
that a link cannot lead out either. A link that leaves the root is listed in reports but never read. Messages show
paths relative to a root, never a folder of this computer.

| Code | Meaning |
|---|---|
| `WORKSPACE_OUTSIDE_ROOT` | The path climbs out of its root |
| `WORKSPACE_LINK_ESCAPES` | A symlink leads out of the root |
| `WORKSPACE_PATH_ABSOLUTE`, `WORKSPACE_PATH_INVALID`, `WORKSPACE_PATH_MISSING` | The path is absolute, malformed or names nothing |
| `WORKSPACE_ROOTS_OVERLAP` | The input and output roots overlap |
| `OUTPUT_EXISTS` | Something is already at the output name. RDSA never replaces it |

## Writing

`publish_directory()` and `publish_file()` build an artifact in `<output root>/.rdsa-staging/job-*`, list its
inventory (sorted relative paths, sizes and SHA-256, digest `sha256:` of the lines `<sha256> <size> <path>`) and
compare it with the planned files. Only then one rename moves it to its name. On Linux that rename is
`renameat2(RENAME_NOREPLACE)`; elsewhere the name is claimed first with `mkdir` or `link`, which also fail if the
name is taken. Of two simultaneous exports to one name exactly one succeeds; the other gets `OUTPUT_EXISTS`.

An error, a full disk (`STAGING_FAILED`), a cancellation or a wrong inventory (`INVENTORY_MISMATCH`,
`INVENTORY_INVALID` for a link or special file) removes the staging folder and leaves the output root as it was. A
staging folder lives only as long as its call. `sweep_stale()` removes those of killed processes after an hour.

## Reading files of unknown origin

- XML is parsed without a document type declaration, so no entity, external or internal, is ever expanded
  (`XML_DOCTYPE_FORBIDDEN`). Size, depth and element count are bounded (`XML_TOO_LARGE`, `XML_TOO_DEEP`).
- A ZIP is checked as a whole before anything is written: no absolute paths or `..`, no links or special files, no
  two members on one file (also when only their case differs), no file that is also a folder, a bounded number of
  members. Sizes are counted while unpacking, since those in the archive can lie. A refused archive leaves nothing.
- Folders are walked with a bound on the number of files (`INPUT_TOO_LARGE`).

The bounds are in [`limits.py`](../rdsa/rdsa/workspace/limits.py).

## Running programs

There is no shell tool. `Runner` runs only an `Operation` declared in code: a fixed program whose argument list is
built from typed parameters (a plain name, a whole number in a range, a choice, or a relative path inside the job
folder). The default `ExecutionPolicy` allows nothing, so reading and inspecting cannot start a process. An
operation that needs the network also needs `allow_network`. Text from a package, the catalog or a log never
becomes a command or an argument, and a digest only says which bytes these are, never that they may run.

A job runs in a staging folder with a small environment (ROS limited to this computer), in its own process group.
On a time-out (`JOB_TIMEOUT`) or cancellation (`JOB_CANCELLED`), and after every job, the whole group is killed,
children included. The log keeps the first and last 32 KB and says how much was left out; the paths of the roots
are replaced by `<input>` and `<output>`. Every attempt, refused ones included, is recorded in
`Runner.invocations`. Processes that leave their group on purpose (`setsid`) and network access of an allowed
operation are not contained: that needs a container, as in #269.

## Handles

`HandleRegistry` gives out random tokens such as `model_…` for results of this process. A token is bound to the
session and the workspace it was made for (`HANDLE_FOREIGN` elsewhere), expires (`HANDLE_EXPIRED`), and is
unknown after a restart (`HANDLE_UNKNOWN`). The value behind it is opaque; #243 keeps the model revision there.

## The README check of downloaded packages

`tests/test_clean_workspace.sh` runs the build commands of a package README, as a user would. It does so only
through [`tests/readme_commands.py`](../tests/readme_commands.py), which accepts exactly the commands that the
package writer emits for that package name and refuses the README otherwise. It is a check of generated
documentation on trusted fixtures, not a way to run what a package says.
