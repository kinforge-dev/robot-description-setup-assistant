# Compatibility records and badges

Issue #324. This page describes how a component goes from a submission to a badge on a catalog
card, and how a badge can be checked. The code is in
[rdsa/rdsa/components/compat.py](../rdsa/rdsa/components/compat.py).

> Badges report the checks named, on the revision and target version named. They are not
> vendor approval and not a physical or safety certification.

```
submission ─> static review ─ rejected ─> findings for the contributor
                    │
                 accepted ─> maintainer approval ─> independent checks ─> records per profile ─> badges
revision changed ─> results that read the changed aspect turn stale ─> run again
```

## Submitting

A submission is a release folder (see [components.md](components.md)) with a
`submission.json` beside `component.json`. An example is in
[examples/submission.json](examples/submission.json), and the issue form is
**Submit a component**.

| Field | Meaning |
| --- | --- |
| `component`, `release` | Must match `component.json`. |
| `origin.url` | The https address of the source. |
| `terms.license` | The license of every file. |
| `required_files` | The files without which the component does not work. |
| `frames` | The stable frame names: `mount`, plus `flange` (arm, adapter, base) or `tcp` (gripper, tool). They must match `component.json`. |
| `neutral_pose` | Joint values in rad or m. |
| `source_pins` | An https repository and a full 40-character commit. |
| `redistribution` | `bundle`, when the geometry may be copied and the policy is `allowed`. Otherwise `metadata-only`: the manifest lists hashes, and no geometry files are included. |

## Static review

`review(folder)` reads the bytes of the submission. It never parses anything as code, imports
it, expands it, runs it or makes a network request. It rejects a submission with these
findings:

- `SUBMISSION_LINK`: a link.
- `SUBMISSION_EXECUTABLE`: an executable file.
- `SUBMISSION_FILE_TYPE`: a file type outside the allowed list. Scripts such as `.py` and `.sh` are never accepted.
- `SUBMISSION_TOO_LARGE`: a file over 50 MiB, or more than 200 MiB in all.
- `SUBMISSION_XML_ENTITY`: an XML `DOCTYPE` or `ENTITY`.
- `SUBMISSION_XACRO_EXPRESSION`: a xacro `$(env)`, `$(optenv)` or `$(eval)`.
- `SUBMISSION_PIN_INVALID`: a missing pin, or a pin that is not a full commit.
- `SUBMISSION_FRAME_MISSING`: a missing frame, or frames that differ between the two files.
- `SUBMISSION_GEOMETRY_INCLUDED`: geometry included in a metadata-only submission.
- `SUBMISSION_TERMS_CONFLICT`: a bundle whose policy is not `allowed`.
- `COMPONENT_ASSET_*`: any changed or missing hash.

Only an accepted review can be approved, with `approve(review, reviewer, promote=...)`. The
approval names the exact revision that was reviewed.

## Records and the matrix

A record is one result of one scenario on one profile, for an exact component revision. It
holds:
- the target version, the date and the verifier with its version
- `pass`, `fail`, `unknown` or `not_run`
- whether it is `independent` or an `author_claim`
- the evidence file and its sha256
- the digests of the aspects it read: `geometry` (meshes, URDF, xacro, definitions, textures),
  `interface` (type, frames, interfaces, units) and `policy`

Records are stored as `rdsa.compatibility-records`.

`matrix(components, records, profiles, evidence)` gives each component and profile one badge:

| Badge | When |
| --- | --- |
| `pass`, `fail`, `unknown`, `not_run` | The newest independent result for this revision and target version, with its evidence file present and matching its hash. |
| `unknown` | That result's evidence is missing or changed. **Missing evidence never shows as pass.** |
| `stale` | Only results from an earlier revision whose read aspects changed since. For example, a new collision mesh makes geometry results stale. A change to the license text does not. |
| `claimed` | Only an author's claim. It is never shown as pass. |
| `not_run` | No result for this revision and target version. |

The profiles are ROS 2 Jazzy, ROS 2 Humble, MuJoCo and Isaac Sim (`DEFAULT_PROFILES`, which
match `frontend/src/compat.ts`).

### Reproducing a badge

A badge carries its profile, target version, scenario, verifier, date, evidence file and the
revision it is for. That revision is the `revision` of the component's entry in an
`rdsa-components.lock`. To reproduce a badge, restore the lock frozen, run the named scenario
with the named verifier on the named target version, and compare the result with the evidence
file. The matrix and the index are deterministic: the same records, in any order, give the same
bytes.

## Catalog badges and the filter

Start the server or build the website with `--compatibility records.json --evidence <folder>`.
Only catalog parts that have at least one record get badges, so an untested part shows none
rather than a row of `not_run`. Each badge says its status in words and in a border style, not
by colour alone. Its full details (target version, scenario, date, verifier and revision, or
why it is stale or a claim) are in the tooltip and in text for screen readers. The **Verified
on** filter appears only when some part has a result, and it keeps only the parts that passed
on that profile.

## Public index, promotion and withdrawal

`public_index(...)` (schema `rdsa.public-component-index`) lists only releases that were
approved and explicitly promoted. Parts from a provider named in `local_only` are never listed,
even if approved. Each entry has allow-listed fields: id, release, revision, type, interfaces,
frames, license, redistribution, https origins with their commits, asset hashes and sizes, the
badges and the reviewer. It never holds file bytes, `file://` or internal origins, local paths
or private notes.

`withdraw(registry, id, release, reason, date)` records a withdrawal in the registry's
`withdrawals.json`, and nothing is deleted. A withdrawn release keeps its files, evidence and
history, and the index marks it `withdrawn` with the reason. Resolving a new lock skips it,
with the warning `COMPONENT_RELEASE_WITHDRAWN`. A project whose lock pins it keeps it, and
`restore` reports the withdrawal with the release, without silently changing anything.

## Maintainer runbook

1. Run `review` on the submitted folder, in a checkout without network access. Send the
   findings back if it is rejected.
2. Check by hand that the terms allow what `redistribution` says. RoboDK-derived meshes are
   never bundled.
3. Approve the reviewed revision. Promote it only after independent results exist.
4. Run the scenarios on each profile, and add a record per result with its evidence file. The
   author's own results go in as `author_claim`.
5. Publish the index, and start the website with the records and evidence.
6. When a release turns out to be wrong, withdraw it with a reason. Never delete or replace it:
   publish a fixed release instead.
7. After a change, results that read the changed aspect show `stale`. Run those scenarios again
   (see [rerun-plan.md](rerun-plan.md) for planning which ones).

## Tests

`rdsa/test/test_compat.py` covers:
- A sample arm whose matrix is Jazzy pass, MuJoCo fail and Isaac Sim not_run, each with its
  own evidence. A new collision mesh makes both results stale.
- Missing or edited evidence shows `unknown`, and an author claim shows `claimed`.
- Rejected submissions, one for each kind of finding, and an accepted one.
- A metadata-only submission, and the public index without bytes, private origins or local-only
  parts.
- A badge reproduced from the lock and the scenario.
- A withdrawal: the pinned project keeps its release, and a new lock skips it.
- The server filter.

Vitest covers the badges and the filter in `frontend/src/__tests__/compat.test.tsx`.
