# 2. Filter replies where they leave the process, and let only the operator widen them

| | |
|---|---|
| Status | Accepted |
| Issue | [319](https://github.com/sshaizkhan/robot-description-setup-assistant/issues/319) |
| Code | [`rdsa/rdsa/privacy/`](../../rdsa/rdsa/privacy) |

## The question

`rdsa-mcp` runs locally, but its replies go to a client that may forward them to a cloud model.
Replies held absolute folder names, file text in `observed`, and every name of the user's files.
An agent could pass `allow_network: true` and so open the network by itself. Where should the
decision about what leaves be made, and who may change it?

## Options

| | A. Each tool decides | B. One policy at the wire | C. A policy service the tools ask |
|---|---|---|---|
| A new tool that forgets | Leaks | Is filtered anyway | Leaks |
| Where to read the rules | Every tool | `privacy/policy.py` | The service and every caller |
| In-process callers | Same as wire | Unfiltered | Same as wire |
| Cost | Repeated code | A field-name table to keep up | A second layer |

## Decision

**B**, with explicit checks for actions. Every reply is classified by field name and filtered in
`rdsa.mcp.server._result`, the only place a reply leaves. Actions that would send data out
(network, runners, transfers to a provider or registry) call `authorize_*` on the same policy
before they start. Levels are set only by start flags. The session can narrow them and cannot
widen them. Nothing is persisted, so a restart cannot widen them silently. Without
`--allow-network`, a Python audit hook refuses connections to other computers in the process.

## Consequences

- A tool that adds a field holding file text must add its name to `FIELDS`. A test inspects a
  canary fixture over real stdio to catch a leak.
- Default replies withhold `observed` strings. Agents see codes, entities and next actions.
  `--release source_text=release` restores the old replies.
- `verify_artifact` `build` and `runtime` need `--allow-network` on the server as well as
  `allow_network` in the call.
- The CLI (#264) and HTTP API should send their output through the same `disclose()` when
  they reach a remote party.
