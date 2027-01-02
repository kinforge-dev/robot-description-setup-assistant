# Privacy and local operation

RDSA runs on your computer. It needs no account, sends no telemetry, uses no credit service and
calls no external endpoint to browse, assemble, inspect or export a robot. This page says where
your data can go, what RDSA controls and what it cannot, and how to check it yourself
([#319](https://github.com/sshaizkhan/robot-description-setup-assistant/issues/319)).

## Data boundaries

| Boundary | What crosses it | Who controls it |
|---|---|---|
| Browser (the web page) | Your own parts stay in this browser (IndexedDB). The view stays in this tab (sessionStorage). The theme is in localStorage. A share link names catalog parts, filters and turns only, never your own parts. | RDSA |
| Local service (`rdsa.server`) | Serves the page and the catalog on 127.0.0.1 by default. It makes no outbound request. | RDSA |
| stdio client (the MCP client that started `rdsa-mcp`) | Every tool reply, after the disclosure policy below. | RDSA, up to the reply |
| Agent provider (the model behind the client) | Whatever the client forwards. A cloud client can send every reply it receives to its provider. | **The client, not RDSA** |
| Registry or mirror | Nothing yet. A future transfer is refused without a grant. | RDSA |
| Runner (where a verification runs) | Only the local runner is approved. Another runner needs `--runner`. | RDSA |

RDSA cannot control what an MCP client does with a reply. Choose a local model, or a client and
provider whose terms you accept. Then narrow what the replies hold: the replies are all that
crosses the boundary.

## Modes

| Mode | Outbound traffic | Account | What the client receives |
|---|---|---|---|
| Web page with `rdsa.server` | None. The page loads only from its own origin. | None | Not applicable |
| Website (GitHub Pages) | The page and its files from the site. Your own parts stay in the browser. | None | Not applicable |
| `rdsa-mcp`, no flags (disconnected workstation) | None. Enforced in the process, see below. | None | The default levels below |
| `rdsa-mcp` with a cloud client | None from RDSA. The client sends its own traffic. | None for RDSA | The default levels, or what you narrowed |
| `rdsa-mcp --allow-network` | Only verification levels `build` and `runtime`, which fetch the pinned sources of `dependencies.repos` | None | The default levels |
| CLI or web page with no model | None | None | Not applicable |

## What a reply may hold

Every string in a tool reply is classified by the field that holds it, then released at the
level of its category.

| Category | Fields | Default | Choices |
|---|---|---|---|
| `path` | `path`, `files`, `entry_points`, `inputs`, `outputs`, `source`, `uri`, … | `relative`: relative to the input or output folder. Any other absolute path becomes `<local>`. | `release`, `relative`, `opaque`, `withhold` |
| `label` | names of parts, links, joints and frames, and anything not classified otherwise | `release` | `release`, `opaque`, `withhold` |
| `source_text` | `observed`, `excerpt`, `text`, `content`: what was read from a file | `withhold` | `release`, `withhold` |
| `render` | `png`, `picture`, `screenshot`; the image content and `rdsa://preview/` resources of `render_preview` | `withhold` | `release`, `withhold` |
| `diagnostic` | `message`, `summary`, `next_action`, `question` | `release` | `release`, `withhold` |
| `log` | `log`, `stdout`, `stderr` | `withhold` | `release`, `withhold` |
| `artifact_body` | `body`, `bytes`, `data` | `withhold` | `release`, `withhold` |

RDSA's own words (statuses, codes, units, digests, handles, target ids) are never made opaque, so
a reply stays usable at every level. `opaque` names are stable within one session and mean
nothing outside it. Handles of models and artifacts are opaque and scoped to their session
already.

These redactions always apply, at every level, to replies and to log lines:

- The folders of this computer become `<input>`, `<output>`, `<home>` or `<local>`. Any other
  absolute path in any text, such as a diagnostic's message, becomes `<local>` too (#514): a
  POSIX path of two segments or more (`/home/x`), a drive path (`C:\x`), a UNC path or a
  `file://` URI. Relative paths, `package://` and web addresses, and `m/s`, stay as they are.
- Each `--private-term` (or line of `--private-terms-file`), in any case, becomes `<private>`.
- Text that looks like a credential becomes `<secret>`: private keys, GitHub, AWS, Slack and
  `sk-` tokens, `password=`, `token:` and similar, and the values of environment variables whose
  names contain TOKEN, SECRET, KEY, PASSWORD or CREDENTIAL.

## Setting the policy

Only you set it, when you start the server. Nothing is stored: each start uses only the flags
given then, so a restart never enables broader disclosure by itself.

```bash
rdsa-mcp --input ~/cell --output ~/rdsa-out \
  --private-term "Acme" --private-terms-file ~/cell/private-terms.txt \
  --release label=opaque \
  --record-replies ~/rdsa-out/replies.jsonl
```

| Flag | Effect |
|---|---|
| `--release CATEGORY=LEVEL` | Set a category wider or narrower than the default, such as `path=release`. |
| `--private-term TEXT`, `--private-terms-file FILE` | Redact these words everywhere. |
| `--grant OPERATION:CATEGORY:DESTINATION` | Allow one operation to send one category to one destination outside, such as `render_preview:render:agent_provider`. Nothing uses a grant yet; every transfer out is refused without one (`TRANSFER_NOT_AUTHORIZED`). |
| `--allow-network` | Let `verify_artifact` levels `build` and `runtime` fetch sources. Without it they are refused with `NETWORK_DISABLED`, even when the agent passes `allow_network: true`. |
| `--allow-build` | Let `verify_artifact` `build` and `runtime` build and launch an export here (`OPERATION_NOT_ALLOWED` otherwise). It never allows a download. |
| `--offline-bundle FOLDER` | Build from a prepared bundle instead of the network ([offline.md](offline.md)). |
| `--runner NAME` | Approve a runner besides `local` (`OPERATION_RUNNER_NOT_APPROVED` otherwise). |
| `--record-replies FILE` | Append every reply, exactly as sent, to a JSON-lines file. |

During a session the agent can call `get_disclosure_policy` to see the levels, and
`revoke_disclosure` to narrow a category or drop a grant. Widening is refused with
`DISCLOSURE_WIDEN_REFUSED`: only a restart with the flag can widen it.

## Egress is enforced, not only promised

Without `--allow-network`, `rdsa-mcp` installs a Python audit hook when it starts. Any connection,
name lookup or datagram to another computer raises `PermissionError` before a packet leaves, and is
counted. Loopback and local IPC (Unix sockets, the event loop's socketpair) stay allowed.
`get_capabilities` shows the result under `execution.egress`: `enforced`, `external_attempts` and
`refused`.

The hook covers the RDSA process. Programs RDSA starts are covered by the runner instead: only
operations declared in code run, with no general shell, and the operations that fetch need
`--allow-network`. To also stop programs at the system level, run the container with
`--network none` (see [mcp.md](mcp.md)).

RDSA never downloads a file a robot description names. A remote mesh is `MESH_REMOTE_NOT_FETCHED`
and a remote texture is `NETWORK_FETCH_REFUSED`. Both tell you to put the file in a package.

## Reviewing outbound data

1. Start the server with `--record-replies FILE` and use it. Every line of the file is one reply
   as the client received it. Search it for names you consider private.
2. Call `get_capabilities` and check `execution.egress.external_attempts` is 0.
3. Run the test that does this with a canary:
   `cd rdsa && python -m pytest test/test_privacy.py`. It starts `rdsa-mcp` over real stdio with
   an audit hook of its own, inspects a synthetic URDF whose file name, link names and text hold a
   canary, a private part name and a token, and checks stdout, stderr and the recorded replies
   for each, and that no socket reached another computer.

## Costs

RDSA is free and open source (BSD 3-Clause). Everything on this page works without paying anyone.
Costs come only from what you choose to add:

| You add | Who charges, and for what |
|---|---|
| An MCP client with a cloud model | The provider of that model, under its terms |
| Isaac Sim or another simulator | Its license and the hardware it needs (Isaac Sim needs an RTX GPU) |
| A robot model of a manufacturer | Nothing from RDSA. The model's license is in its package |

## Limitations

- The classification goes by field name. A new field that holds file text must be listed in
  `rdsa/rdsa/privacy/policy.py` (`FIELDS`), or it is released as a label.
- Keys of objects are redacted but not made opaque, because a schema names them.
- In-process callers of `rdsa.mcp.server.call` (tests, a future CLI) get unfiltered results. The
  policy applies where a reply leaves the process.
- The browser's local storage is as private as the browser profile. RDSA does not encrypt it.
