# Engineering tables and datasheets (#306)

A spreadsheet may give a motor torque, a datasheet a payload at a stated TCP offset, and the engineer a value
they measured on the bench. Written into a model as three bare numbers, they lose what is needed to read
them. RDSA takes each one as a **proposal** that keeps where it came from and under which conditions it
holds, and nothing reaches a [RobotDefinition](robot-definition.md) until a person approves it.

| | Where |
|---|---|
| Review contract | [`rdsa/rdsa/datasheet/review.py`](../rdsa/rdsa/datasheet/review.py): proposals, conflicts, decisions, `apply` |
| Importers | [`rdsa/rdsa/datasheet/importers.py`](../rdsa/rdsa/datasheet/importers.py): typed JSON or YAML, CSV with a column mapping, local locator checks |
| In a project | [`rdsa/rdsa/datasheet/project.py`](../rdsa/rdsa/datasheet/project.py): review events as append-only [project](projects.md) evidence |
| JSON Schema | [`schemas/datasheet-proposal-1.schema.json`](../schemas/datasheet-proposal-1.schema.json) |
| Examples | [`schemas/examples/datasheet/`](../schemas/examples/datasheet): an invented arm, joint table, two-page datasheet with one discrepancy, the agent's proposal, and the normalized proposal, decision and trace the tests produce |

```mermaid
flowchart TD
    A["CSV with a column mapping"] --> C["Proposals"]
    B["rdsa.datasheet-proposal (JSON or YAML, from an agent or a script)"] --> C
    C --> D["Units, digest and locator checks"]
    D --> E{"Do live proposals agree?"}
    E -->|No| F["Side by side"]
    F --> G["Engineer approves one, names what it supersedes"]
    E -->|Yes| G
    G --> H["apply: field + Trace in the RobotDefinition"]
```

## A proposal

```yaml
schema: rdsa.datasheet-proposal
version: "1.0"
document:
  id: rx2_datasheet
  kind: datasheet          # table, spreadsheet, datasheet, drawing, measurement, other
  name: Example RX2 datasheet (invented)
  sha256: 1406503a...      # of the file's bytes; RDSA computes it when it is given the file
extractor: {kind: agent, name: example-agent, version: "1"}   # table, structured, agent, person
proposals:
  - component: rx2
    property: joints.j1.limit.velocity
    value: 150
    unit: deg/s
    qualifier: maximum      # typical, nominal, rated, maximum, minimum, measured, calculated, unqualified
    original_text: "150 deg/s"
    locator: {page: 2, quote: "J1 max speed: 150 deg/s"}
```

The full file is [`agent-proposal.yaml`](../schemas/examples/datasheet/agent-proposal.yaml). Normalized, the
value is `2.6179938779914944 rad/s` and the original `150 deg/s` stays with it
([`normalized-proposal.json`](../schemas/examples/datasheet/normalized-proposal.json)). Each proposal records
the component, the property, the SI value and unit, the original value, unit and text, the qualifier, the
conditions, the locator (document id, digest, page or sheet, cell and row, a quote of at most 500 characters),
the extractor, and the result of the locator check. Its id is a digest of all that, so submitting the same
proposal twice adds it once (`DATASHEET_PROPOSAL_EXISTS`, info) and an agent can retry safely.

### Properties

| Property | Kind | Goes to |
|---|---|---|
| `joints.<id>.limit.lower`, `.upper` | rad or m, by joint type | the definition |
| `joints.<id>.limit.effort` | N m or N, joint side | the definition |
| `joints.<id>.limit.velocity` | rad/s or m/s, joint side | the definition |
| `links.<id>.inertial.mass_kg` | kg | the definition |
| `specs.payload` | kg, with conditions | approved specifications |
| `specs.payload_curve` | points of offset (m) against payload (kg) | approved specifications |
| `specs.reach`, `specs.repeatability` | m | approved specifications |
| `specs.mass` | kg | approved specifications |
| `joints.<id>.motor.rated_torque`, `.peak_torque` | N m, motor side | approved specifications |
| `joints.<id>.motor.rated_speed`, `.max_speed` | rad/s (rpm accepted), motor side | approved specifications |
| `joints.<id>.transmission.ratio` | no unit | approved specifications |
| `joints.<id>.datasheet_axis` | text: how the datasheet names, signs and zeroes the axis | approved specifications |

RobotDefinition 1.0 has no field for payload, motor data, ratios, load curves or datasheet axis conventions,
so their approved values stay in the review (`specifications(review, component)`), each with its whole trace.
They are separate properties on purpose: a motor speed is not a joint speed, a ratio derives nothing, and a
datasheet's axis convention never changes a joint's `axis`. A field nobody supplied stays unknown, and the
[readiness](robot-definition.md#a-draft-and-its-readiness) checks keep asking for it.

### Units and values

Units are those of RobotDefinition, plus `rpm` for motor speeds. A dimensional value without a unit
(`DATASHEET_UNIT_MISSING`), a unit of the wrong kind such as `mm` for a velocity (`DATASHEET_UNIT_MISMATCH`), an
unknown unit, a value that is not a finite number, and a string where a number belongs are refused for that
proposal; the others are added. When a value is applied, its kind is checked against the joint type: a value
in m/s on a revolute joint is `DATASHEET_DIMENSION_MISMATCH`.

### Conditions

`conditions` maps a name to a text or a `{value, unit}`, such as `tcp_offset: {value: 100, unit: mm}`. A
payload, payload curve or repeatability without conditions is accepted with `DATASHEET_CONDITIONS_MISSING`
(warning), so the reviewer sees that the document gave none.

## Reading tables

```python
from rdsa.datasheet import importers, Review

mapping = {"component_column": "component", "property_column": "property", "value_column": "value",
           "unit_column": "unit", "qualifier_column": "qualifier", "text_column": "printed",
           "conditions": {"tcp_offset": {"column": "offset", "unit": "mm"}}}
review, added, found = importers.table(Review(), csv_bytes, mapping, id="rx2_table",
                                       name="RX2 joint table")
```

Each field is a column or a constant (`component: rx2`). Each row's locator is its row number and the cell of
its value, such as `C2`. A cell that would run as a spreadsheet formula (it starts with `=`, `@`, a tab, or
`+` or `-` without being a number) is `DATASHEET_FORMULA_REJECTED` and its row is left out. A row that
repeats an earlier one is `DATASHEET_DUPLICATE_ROW`. Rows of the same property with other values are kept:
they go to review. Tables of other formats are exported to CSV with computed values first; RDSA never
evaluates a formula.

Typed JSON or YAML proposals go through `importers.propose_text(review, text, "yaml")`. YAML is read with the
safe loader: a tag that builds an object (`!!python/object`) is `DATASHEET_YAML_UNSAFE`, and a key given twice,
`NaN` or `Infinity` is refused.

## Documents, digests and pages

`importers.propose(review, payload, document_bytes=...)` takes the engineer's local file. RDSA computes its
SHA-256 and page count there, refuses a payload whose digest differs (`DATASHEET_DOCUMENT_DIGEST_MISMATCH`)
and looks for each quote on its cited page. Text documents separate pages with form feeds; PDF pages are read
with `pypdf` when it is installed. The result is in `checks.locator`:

| Status | Meaning |
|---|---|
| `pass` | the quote is on the cited page |
| `fail` | it is not; `DATASHEET_LOCATOR_QUOTE_NOT_FOUND` names the pages where it is. Approval is refused (`DATASHEET_LOCATOR_FAILED`) |
| `unknown` | no quote or page to look for |
| `not_run` | the pages could not be read here: no file given, or a PDF without `pypdf` |

Document interpretation is optional and stays outside the core: RDSA does no OCR and calls no service. An
agent reads the document on the engineer's computer and submits only the digest, the locators and the short
quotes. Without the file, `propose(review, payload)` takes the payload's digest as given and every locator
check is `not_run`. The review never holds the document's text beyond those quotes.

## Review

| Status | Meaning |
|---|---|
| `pending` | not decided |
| `approved` | approved on the document version that is current |
| `needs_reconfirmation` | approved on an older version of its document |
| `rejected` | a person rejected it |
| `superseded` | another approval named it in `supersedes` |

Proposals compete for a **slot**. A definition field is one slot whatever the conditions. A specification is
one slot per qualifier and conditions, so a typical and a measured payload, or the payload at two TCP offsets,
can both be approved and stay apart. Two live proposals **disagree** when they hold one slot with other
values (`DATASHEET_VALUES_DISAGREE`), or when they give the same value of one property and qualifier under
other conditions (`DATASHEET_CONDITIONS_DISAGREE`). The example datasheet does this on purpose: page 1 gives
the payload at 100 mm TCP offset and page 2 at 150 mm. `conflicts(review)` reports each group with every value
side by side: value, original, qualifier, conditions, document, page or cell, quote and extractor.

`decide(review, proposal, action, by=..., note=..., supersedes=[...], base=sequence)` records a person's
decision. Nothing is decided by arrival order:

- `approve` is refused with `DATASHEET_REVIEW_CONFLICT` while a live proposal disagrees with it or already
  holds its slot, unless `supersedes` names it. The refusal lists them side by side and the ids to name.
  Superseded values stay on record.
- `reject` records a rejection. A rejected proposal never changes the model.
- `reconfirm` renews an approval on a new version of its document. It needs the page where the value was read
  again.
- `base` is the review's `sequence` the person saw; if the review moved on, `DATASHEET_REVIEW_STALE`.

A new digest for a known document (`register`, or `propose` with a changed file) gives
`DATASHEET_DOCUMENT_CHANGED` and turns every approval read from the old version into `needs_reconfirmation`. A
proposal read from the old version cannot be approved again (`DATASHEET_APPROVAL_STALE`); it is reconfirmed or
read again.

`trace(review, proposal)` gives the whole record of one value: the proposal, its status, the current document,
every version of it, and every decision that approved, rejected, reconfirmed or superseded it
([`trace.json`](../schemas/examples/datasheet/trace.json)).

## Applying approved values

`apply(definition, review)` returns the definition with each approved definition value set, and for each a
`Trace` in `provenance`:

| Field | Value |
|---|---|
| `provenance` | `user` for a measured value or one a person extracted, else `sourced` |
| `confidence` | `measured` for a measured value; `datasheet` from a datasheet or drawing; else `unqualified` |
| `source` | `source:<document id>`; the document is added to `sources` with its SHA-256 |
| `formula` | the conversion, such as `150 deg/s as rad/s` |
| `note` | `datasheet-review:<proposal id>`, the qualifier, the locator and the conditions |

A field whose value came from an approval that no longer stands (rejected, superseded without a replacement, or
made on an older document version) is reset to unknown and listed in `cleared` with
`DATASHEET_APPROVAL_WITHDRAWN`, so the readiness checks ask for it again. Fields from other sources are only
replaced by an approval for the same field. A value the definition refuses, such as a lower limit above the
upper one, raises the definition's diagnostics.

## In a project

```python
from rdsa.datasheet import ProjectReview

reviewed = ProjectReview(store, "rx2")
reviewed.change(lambda review: importers.propose(review, payload, document_bytes=data))
reviewed.change(lambda review: decide(review, pid, "approve", by="Shah", base=review.sequence))
saved, applied = reviewed.apply("rx2", base=opened.revision)
```

Each review event is one evidence record of kind `rdsa.datasheet-review` in the project's append-only
`evidence/` folder, so the review is archived with the project, and nothing is rewritten. `change` refuses an
operation if the review changed while it ran. `apply` is an ordinary project edit: a new revision, checked
against the revision the caller read (`PROJECT_REVISION_CONFLICT`).

## Through MCP, Python and the Robot Designer (#420)

| Tool | What it does |
|---|---|
| `import_datasheet` | `project`, `file` (an `rdsa.datasheet-proposal` under `--input`), `document` (optional: the local source file, for its digest and the quote checks). Writes evidence records only |
| `import_engineering_table` | `project`, `file` (CSV), `mapping`, `id`, `name`, `kind`. Writes evidence records only |
| `datasheet_review` | `project`, `component`. Reads only: every proposal with its status, citation and conflicts, each conflict side by side, the `open_claims` and the review's `sequence` |
| `decide_datasheet_values` | `project`, `component`, `expected_revision`, `review_sequence`, `by`, `decisions` (`proposal`, `action`, `note`, `supersedes`, `page`). All decisions or none; one new revision with the approved values, then the decision records |
| `apply_datasheet_decisions` | `project`, `file`: the same from the Robot Designer's `rdsa.datasheet-decision` file |

`rdsa.api.Client` and the CLI call the same tools. `open_claims(review, component)` lists what still needs a person, with a
reason: `undecided`, `in_conflict`, `locator_failed`, `document_changed` (an approval on an older version, or a proposal read
from one), `conditions_missing`, and `not_measured` for an approved value that is a document's claim rather than a
measurement. A decision on a review that moved on is `DATASHEET_REVIEW_STALE`, on a draft that moved on
`PROJECT_REVISION_CONFLICT`; the same request again answers `reused`. Quotes, printed values and conditions are file
text in a reply (`FIELDS` of [`privacy/policy.py`](../rdsa/rdsa/privacy/policy.py)): withheld unless the server
releases `source_text`.

In the Robot Designer, a project ZIP with a review shows **Datasheet** in the toolbar. The panel lists every value of the
component by property, puts disagreeing values side by side with their document, page or cell, quote and quote check,
and lists the open claims. Approving a value names the ones it sets aside, as `decide` requires. **Write decisions**
saves an `rdsa.datasheet-decision` file (`frontend/src/datasheetReview.ts`) with the revision and review step it was made
on; the agent applies it with `apply_datasheet_decisions`, which checks every decision again. The page sends nothing
and changes nothing in the model by itself. Its replay of the review is tested against cases the Python review writes
(`frontend/src/__tests__/datasheetCases.json`, `RDSA_WRITE_CASES=1`).

## Not yet

- Spreadsheet files other than CSV are not read; export them with computed values.
- RobotDefinition 1.0 has no fields for payload, motor data, ratios, load curves or axis conventions, so those
  stay in the review. Whether a later RobotDefinition minor version takes some of them is for the
  RobotDefinition contract to decide.
- Two values that differ only by a datasheet's rounding (150 deg/s and 2.62 rad/s) disagree: RDSA does not
  decide that they mean the same.

## End to end with an imported assembly (#288)

`rdsa/test/test_epic_288.py` runs the epic's acceptance in one go. It imports
`rdsa/test/fixtures/cad/gripper.step`, where the two fingers are two occurrences of one part. It
confirms each finger's fixed mount from the geometry suggestions; a sliding finger is refused,
because mount evidence does not support it. It then imports two mass tables that disagree on
the finger (supplier 50 g, CAD export 62 g) and approves the supplier's value for both
occurrences, superseding the CAD values. The review then lists exactly what is still open: the
palm's mass is undecided, and both finger masses are `not_measured`, since they are a document's
claim. It needs the optional STEP reader. The CI step that installs the reader sets
`RDSA_REQUIRE_STEP=1`, so there the test fails instead of skipping when the reader is missing.

```bash
pip install -r rdsa/requirements-step.txt
cd rdsa && RDSA_REQUIRE_STEP=1 python3 -m pytest test/test_epic_288.py
```
