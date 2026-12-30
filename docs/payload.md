# Payload rules

`rdsa/rdsa/rules/payload.py` (#242), mirrored for the browser by `frontend/src/payload.ts`.
Both run the cases of `rdsa/test/test_payload.py`, which are written to
`frontend/src/__tests__/payloadCases.json`.

## Five numbers, kept apart

| Number | Counts against |
| --- | --- |
| The arm's rated payload | — (it is the limit at the flange) |
| The gripper's rated payload | — (it is the limit of the grip) |
| The tool's own mass | the arm |
| Each adapter's mass | the arm |
| The workpiece mass | the gripper, and the arm |

"An arm of 10 kg" asks for a rating: a search with `min_rated_payload_kg` 10, which says
nothing about any object. "A 10 kg workpiece" asks the gripper to hold 10 kg and the arm to
carry 10 kg plus the gripper and adapters. When a request does not say which, the answer is a
question (`payload_meaning`: `rated_payload` or `workpiece_mass`), never a guess.

## Checks

| Check | Pass | Fail | Unknown |
| --- | --- | --- | --- |
| `rated_payload` | the arm's rating is at least what the task asks | `ARM_RATED_PAYLOAD_BELOW_TASK` | the rating is not known |
| `gripper_payload` | the workpiece is within the gripper's rating | `GRIPPER_PAYLOAD_EXCEEDED` | `GRIPPER_PAYLOAD_UNKNOWN`; `not_run` without a workpiece |
| `arm_payload` | every carried mass is known and their sum is within the rating | `ARM_PAYLOAD_EXCEEDED`, already by the known masses | `PAYLOAD_TERMS_MISSING` lists the unknown masses; `ARM_PAYLOAD_UNKNOWN` |

Equal passes; a gram over fails. The known masses add up to `carried_lower_bound_kg`, so a
fail is certain even while a term is missing. RDSA never changes the gripper or lowers the load
to make a check pass, and a failed check stops an export with no artifact.

Example: a 10 kg workpiece with a Robotiq 2F-85 (5 kg rated, 0.9 kg mass) on a UR10 (10 kg):
`GRIPPER_PAYLOAD_EXCEEDED` (10 kg over 5 kg) and `ARM_PAYLOAD_EXCEEDED` (at least 10.9 kg,
before any adapter). On a UR10e (12.5 kg) the arm passes and the gripper still fails.

## Not checked

Masses against ratings only. The centre of mass offset, moments at the flange, speed and
acceleration, the grip on the workpiece and the bolt pattern of each mounting decide too, and
the catalog has no data for them: they are listed as `unchecked`, never as passed. Each
mounting is a check of its own, `unknown` with `ATTACHMENT_EVIDENCE_MISSING`: frames that
connect do not show that the parts bolt together or that no adapter plate is needed. A
generated model proves neither payload nor reach.
