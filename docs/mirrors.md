# Private mirrors of components

Issue #323. Distribute your own grippers, tools and pinned arms inside your own infrastructure,
with no RDSA service. A mirror is a folder of static files. Serve it with any web server that
can check a bearer token, or share it as a folder. See [components.md](components.md) for
components and locks.

```
private namespace ─> source configured for it ─ allowed ─> staged transfer ─> hashes and schema ok? ─ yes ─> new index
                                               └ denied ─> refusal here, no other source asked          └ no ──> prior index stays
```

## The mirror folder

```
index.json                  rdsa.component-index 1: serial, namespaces, releases, digest
index/000001.json …         every index published before
releases/<ns>/<name>/<release>/component.json and its files
audit.jsonl                 one line per create, publish, sync, rollback and snapshot
```

Readers fetch `index.json`, then only the files of the releases they need. RDSA never asks a
source for a name it does not list, and never searches or lists folders. The index and
manifests are data. Nothing in them is run, and keys such as `scripts` are ignored with a
warning.

## Sources

Keep the sources file outside project data, for example in `~/.config/rdsa/`. Never commit it
next to a workcell. A sample with inert credentials is in
[examples/component-sources.json](examples/component-sources.json).

| Field | Meaning |
| --- | --- |
| `name` | What locks and messages call the source. |
| `url` | A folder, `file:<folder>` or `https://…`. A relative folder is relative to the sources file. Plain `http` is accepted only on loopback. |
| `namespaces` | The only namespaces read through this source. A namespace is never looked up anywhere else, even while this source is down. |
| `credential` | `env:NAME` or `file:PATH`. A secret written in the file, or a URL with a user and password, is refused with `COMPONENT_CREDENTIAL_INVALID`. |
| `access` | `read` (the default) or `publish`. |

Each namespace still belongs to one provider. Two sources of `acme` give
`COMPONENT_NAMESPACE_COLLISION`, which keeps the publish entry and the read entry of the same
mirror apart: use one sources file for reading and another, on the publishing host, for
writing. Two teams can both have a `gripper`, as `acme/gripper` and `tooling/gripper`.

A source that is down or refuses gives `COMPONENT_SOURCE_UNAVAILABLE`,
`COMPONENT_SOURCE_DENIED` or `COMPONENT_SOURCE_MISSING` for each component of its namespaces.
No other source is asked, so a private name never reaches a public endpoint. Network sources
are read only with `--allow-network`. Without it they give `COMPONENT_NETWORK_DISABLED` before
any request is sent.

## Publish, sync, roll back

```console
$ rdsa-components mirror init /srv/rdsa-mirror --namespace acme
$ rdsa-components seal releases/acme/gripper/1.2.0
$ rdsa-components --sources ~/.config/rdsa/publish.json mirror publish --to acme-publish releases/acme/gripper/1.2.0
$ rdsa-components --sources ~/.config/rdsa/publish.json --allow-network mirror sync --to acme-publish --from upstream
$ rdsa-components --sources ~/.config/rdsa/publish.json mirror rollback --to acme-publish 4
```

- **Permissions.** Publish, sync and rollback need `access: publish`. A read-only source gets
  `COMPONENT_PUBLISH_DENIED` and nothing is written.
- **Staging.** Files go to `.staging/` first and are checked against their hashes and the
  manifest schema. Only after that do they move into `releases/`, and a new `index.json` is put
  in place with one rename. An interrupted transfer, a wrong hash (`COMPONENT_ASSET_CHANGED`) or
  an index that does not match its files (`COMPONENT_INDEX_MISMATCH`) leaves the previous index
  as it was, and readers keep reading it.
- **Immutable releases.** Publishing a release that exists with other content gives
  `COMPONENT_VERSION_EXISTS`. Publishing the same content again changes nothing.
- **Rollback.** A rollback publishes an earlier index again under a new serial. Release folders
  stay, because a release never changes.
- **Audit.** `audit.jsonl` records the time, operation, serial and the releases added. It never
  records credentials.

## Serving it

Any static server works. Requests are read-only `GET`s of `index.json` and
`releases/…`. Put the bearer-token check in the server, such as nginx `auth_request` or your
reverse proxy. RDSA sends `Authorization: Bearer <token>` with the token from the source's
`credential`, and removes the token from any message.

## Disconnected workstations

```console
$ rdsa-components --workcell cell mirror snapshot /srv/rdsa-mirror /media/usb/acme --expires 2027-06-30
$ rdsa-components --workcell cell --no-catalog --snapshot acme-internal=/media/usb/acme restore
```

A snapshot holds only the releases that the workcell's lock names. It has no sources file, no
credential and no other component. With `--expires`, readers refuse it after that date with
`COMPONENT_SNAPSHOT_EXPIRED`, which is the removal policy. Delete the snapshot then and take a
new one. The second workstation runs a frozen restore from it, with no network access and no
credentials.

## Tests

`rdsa/test/test_mirrors.py` covers each acceptance criterion of #323:
- Two mirrors share the short name `gripper` without ambiguity.
- A source that refuses after access is revoked gives a refusal. The public source's request
  log holds only its own index and files.
- A loopback HTTP mirror that checks a bearer token: reads are refused while the network is
  off, refused with a wrong token, and pass with the right one.
- A read-only source cannot publish, sync or roll back.
- An interrupted sync, a tampered file and a republished release all leave the prior index
  readable.
- Rollback, with its audit trail.
- A snapshot restores frozen on a second workstation with no credential, and is refused after it
  expires.
- The CLI, including a namespace collision between two sources.

Not tested: a real reverse proxy, and network shares.
