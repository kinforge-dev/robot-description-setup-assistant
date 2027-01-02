"""What RDSA may release across a data boundary, and what it refuses (#319).

RDSA runs on the user's machine. Everything it reads stays there unless a reply, a log or a link
carries it out. This module decides, in one place, what each of those may hold:

- Categories of data: ``path``, ``label``, ``source_text``, ``render``, ``diagnostic``, ``log``
  and ``artifact_body``. Every string in a reply is classified by the field that holds it.
- A level per category, set by the operator when RDSA starts (``--release``), never by a model.
  The agent can only narrow a level for the rest of the session (``revoke``), not widen it.
- Redaction that always applies, whatever the level: the private terms the operator named, text
  that looks like a secret, and the folders of this computer, which become ``<input>``,
  ``<output>``, ``<home>`` or ``<local>``.
- Transfers to anything outside the local process (a model provider, a registry, a runner) are
  refused unless a grant names the operation, the category and the destination.

Nothing is stored between runs: a restart starts from the defaults and the flags given again.
"""
from __future__ import annotations

import hashlib
import os
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from rdsa.contracts.diagnostics import Diagnostic, DiagnosticError
from rdsa.contracts.evidence import redact as redact_environment

DataCategory = Literal["path", "label", "source_text", "render", "diagnostic", "log",
                       "artifact_body"]
CATEGORIES: tuple[DataCategory, ...] = ("path", "label", "source_text", "render", "diagnostic",
                                        "log", "artifact_body")
# From the widest to the narrowest. release: as RDSA has it, after redaction. relative: paths
# only relative to a workspace root (others become placeholders). opaque: a name that is stable
# in this session and means nothing outside it. withhold: replaced by <withheld:category>.
Level = Literal["release", "relative", "opaque", "withhold"]
ORDER: dict[str, int] = {"release": 0, "relative": 1, "opaque": 2, "withhold": 3}
LEVELS: dict[DataCategory, tuple[Level, ...]] = {
    "path": ("release", "relative", "opaque", "withhold"),
    "label": ("release", "opaque", "withhold"),
    "source_text": ("release", "withhold"),
    "render": ("release", "withhold"),
    "diagnostic": ("release", "withhold"),
    "log": ("release", "withhold"),
    "artifact_body": ("release", "withhold"),
}
# Minimal by default: names of parts and links and the text of diagnostics go out, paths only
# relative to the workspace, and nothing of a file's text, a picture, a log or an artifact.
DEFAULTS: dict[DataCategory, Level] = {
    "path": "relative", "label": "release", "source_text": "withhold", "render": "withhold",
    "diagnostic": "release", "log": "withhold", "artifact_body": "withhold",
}
# Where data can go. RDSA controls only the first three; past the client it controls nothing.
Boundary = Literal["browser", "local_service", "stdio_client", "agent_provider", "registry",
                   "runner"]
BOUNDARIES: dict[str, str] = {
    "browser": "The web page. Keeps the user's own parts in this browser (IndexedDB) and the "
               "view in this tab (sessionStorage); share links name catalog parts only.",
    "local_service": "rdsa.server on 127.0.0.1 by default. Serves the page and the catalog; "
                     "sends nothing anywhere.",
    "stdio_client": "The MCP client that started rdsa-mcp. Receives every reply, after this "
                    "policy.",
    "agent_provider": "The model behind the client, local or in a cloud. RDSA cannot see or "
                      "control what the client forwards to it.",
    "registry": "A component registry or mirror. None is used yet; any transfer is refused "
                "without a grant.",
    "runner": "Where a verification runs. Only the local runner is approved by default.",
}
# The field names whose strings belong to a category. Any other string is a label.
FIELDS: dict[str, DataCategory] = {
    **dict.fromkeys(("path", "paths", "relative", "file", "files", "entry", "entry_points",
                     "inputs", "outputs", "source", "uri", "filename", "folder", "root",
                     "artifact_path", "readable_from"), "path"),
    # What was read from a file: observed holds it in diagnostics. expected is RDSA's.
    **dict.fromkeys(("observed", "excerpt", "text", "content", "snippet", "line"),
                    "source_text"),
    # A datasheet value's citation and wording, as the document prints them (#420).
    **dict.fromkeys(("quote", "original", "conditions"), "source_text"),
    # The pictures themselves. A preview's "image" holds only its digest, size and URI; the
    # PNG goes as image content and a resource, which the server sends only when render is
    # released.
    **dict.fromkeys(("png", "render", "picture", "screenshot"), "render"),
    **dict.fromkeys(("message", "summary", "next_action", "question"), "diagnostic"),
    **dict.fromkeys(("log", "stdout", "stderr", "output_log"), "log"),
    **dict.fromkeys(("body", "bytes", "data", "data_base64", "artifact_body", "urdf"),
                    "artifact_body"),
}
# Fields that hold RDSA's own vocabulary (statuses, codes, units, digests, handles): never made
# opaque or withheld, so a reply stays readable at every level. Redaction still applies, and so
# to everything inside them.
STRUCTURAL = frozenset({
    "status", "code", "severity", "category", "unit", "kind", "role", "level", "levels",
    "digest", "sha256", "model_revision", "revision", "handle", "version", "schema",
    "schema_version", "session", "field", "required", "type", "network", "runners", "tools",
    "choices", "destination", "operation", "grants", "revoked", "boundaries", "privacy",
    "execution", "external_endpoints", "server",
})
# Handles in these fields, but an object with paths in other places: a string here is RDSA's.
HANDLES = frozenset({"model", "artifact", "target"})
# Text that looks like a credential. Replaced in every reply and log line, whatever the level.
SECRETS: tuple[re.Pattern[str], ...] = (
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(-----END [A-Z ]*PRIVATE KEY-----|$)",
               re.S),
    re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bsk-[A-Za-z0-9_\-]{20,}\b"),
    re.compile(r"\bxox[abprs]-[A-Za-z0-9\-]{10,}\b"),
    re.compile(r"(?i)\b(password|passwd|secret|token|api[_-]?key)\b(\s*[:=]\s*)[^\s,;\"'<>]+"),
)
SECRET = "<secret>"
PRIVATE = "<private>"


def _error(code: str, message: str, next_action: str, **extra: Any) -> DiagnosticError:
    return DiagnosticError([Diagnostic(code=code, category="policy", message=message,
                                       next_action=next_action, **extra)])


@dataclass(frozen=True)
class Grant:
    """Permission to send one category, from one operation, to one destination outside."""

    operation: str  # a tool name, or * for any
    category: DataCategory
    destination: Boundary

    def covers(self, operation: str, category: str, destination: str) -> bool:
        return (self.operation in ("*", operation) and self.category == category
                and self.destination == destination)

    @classmethod
    def parse(cls, text: str) -> Grant:
        """operation:category:destination, such as render_preview:render:agent_provider."""
        parts = text.split(":")
        if len(parts) != 3 or parts[1] not in CATEGORIES or parts[2] not in BOUNDARIES:
            raise ValueError(f"a grant is operation:category:destination, with a category of "
                             f"{', '.join(CATEGORIES)} and a destination of "
                             f"{', '.join(BOUNDARIES)}: {text!r}")
        return cls(parts[0], parts[1], parts[2])  # type: ignore[arg-type]


@dataclass
class DisclosurePolicy:
    """The levels, redactions and grants of one run of RDSA. Lives in memory only."""

    levels: dict[DataCategory, Level] = field(default_factory=lambda: dict(DEFAULTS))
    private_terms: tuple[str, ...] = ()
    roots: Mapping[str, Path] = field(default_factory=dict)  # placeholder -> folder
    grants: tuple[Grant, ...] = ()
    network: bool = False  # may RDSA's own operations reach the network (--allow-network)
    execution: bool = False  # may RDSA build and launch exports locally (--allow-build, #322)
    runners: frozenset[str] = frozenset({"local"})
    salt: str = ""  # opaque names are stable within one session only
    revoked: list[str] = field(default_factory=list)  # what the session narrowed, for the record
    redactions: int = 0  # how many replacements were made, for capabilities
    #: The process whose flags set this policy, for the next action of a refusal: rdsa-mcp, or
    #: the rdsa command line, which takes the same operator flags (#458).
    program: str = "rdsa-mcp"

    def __post_init__(self) -> None:
        for category, level in self.levels.items():
            if category not in LEVELS or level not in LEVELS[category]:
                raise ValueError(f"{category} has no level {level}")
        terms = sorted({t for t in self.private_terms if t.strip()}, key=len, reverse=True)
        self.private_terms = tuple(terms)
        self._terms = re.compile("|".join(re.escape(t) for t in terms), re.I) if terms else None
        folders: list[tuple[str, str]] = []
        for label, folder in self.roots.items():
            text = str(folder).rstrip("/")
            if len(text) > 1:
                folders.append((text, label))
        self._folders = sorted(folders, key=lambda f: len(f[0]), reverse=True)

    @classmethod
    def configured(cls, release: Sequence[str] = (), private_terms: Iterable[str] = (),
                   grants: Sequence[str] = (), network: bool = False, execution: bool = False,
                   runners: Iterable[str] = (), roots: Mapping[str, Path] | None = None,
                   salt: str = "", program: str = "rdsa-mcp") -> DisclosurePolicy:
        """From the operator's flags. release items are category=level."""
        levels = dict(DEFAULTS)
        for item in release:
            category, equals, level = item.partition("=")
            if not equals or category not in LEVELS or level not in LEVELS[category]:  # type: ignore[comparison-overlap]
                raise ValueError(f"--release is category=level, such as path=release; "
                                 f"categories {', '.join(CATEGORIES)}: {item!r}")
            levels[category] = level  # type: ignore[index]
        return cls(levels=levels, private_terms=tuple(private_terms),
                   grants=tuple(Grant.parse(g) for g in grants), network=network,
                   execution=execution,
                   runners=frozenset({"local", *runners}), roots=dict(roots or {}), salt=salt,
                   program=program)

    # Narrowing, by the agent or the user, for this session ------------------------------------

    def revoke(self, category: str, level: str) -> Level:
        """Narrow category to level for the rest of this session. Widening is refused."""
        if category not in LEVELS:
            raise _error("ARGUMENT_INVALID", f"there is no category {category}",
                         "Use one of the categories get_disclosure_policy lists.",
                         expected=list(CATEGORIES), observed=category)
        if level not in LEVELS[category]:  # type: ignore[index]
            raise _error("ARGUMENT_INVALID", f"{category} has no level {level}",
                         "Use one of the levels get_disclosure_policy lists for it.",
                         expected=list(LEVELS[category]), observed=level)  # type: ignore[index]
        current = self.levels[category]  # type: ignore[index]
        if ORDER[level] < ORDER[current]:
            raise _error("DISCLOSURE_WIDEN_REFUSED",
                         f"{category} is {current} here; a session can only narrow it",
                         "Only the user can widen it, by restarting rdsa-mcp with "
                         f"--release {category}={level}.",
                         expected=current, observed=level)
        self.levels[category] = level  # type: ignore[index]
        self.revoked.append(f"{category}={level}")
        return level  # type: ignore[return-value]

    def revoke_grant(self, text: str) -> bool:
        grant = Grant.parse(text)
        before = len(self.grants)
        self.grants = tuple(g for g in self.grants if g != grant)
        if len(self.grants) != before:
            self.revoked.append(f"grant {text}")
        return len(self.grants) != before

    # Decisions --------------------------------------------------------------------------------

    def authorize_transfer(self, operation: str, category: str, destination: str) -> None:
        """Before RDSA itself sends data out of this process: a grant must name all three."""
        if destination in ("stdio_client", "browser", "local_service"):
            return  # replies are filtered by disclose(), not refused here
        if any(g.covers(operation, category, destination) for g in self.grants):
            return
        raise _error("TRANSFER_NOT_AUTHORIZED",
                     f"{operation} would send {category} data to {destination}, and no grant "
                     "allows it", "Ask the user. They can allow exactly this by restarting "
                     f"rdsa-mcp with --grant {operation}:{category}:{destination}; nothing was "
                     "sent.", entity=operation)

    def _again(self, flag: str) -> str:
        if self.program == "rdsa-mcp":
            return f"ask the user to restart rdsa-mcp with {flag}"
        return f"run {self.program} again with {flag} before the command"

    def authorize_network(self, operation: str) -> None:
        """Before an operation of RDSA that reaches the network, such as fetching sources."""
        if not self.network:
            raise _error("NETWORK_DISABLED", f"{operation} needs the network, and {self.program} "
                         "was started without it", "Run the level generated or static, which "
                         f"need no network; or {self._again('--allow-network')}. A request's "
                         "allow_network alone is not enough.", entity=operation)

    def authorize_execution(self, operation: str) -> None:
        """Before RDSA builds or launches anything (#322). Separate from the network: allowing
        a build never allows a download, and allowing downloads never allows a build."""
        if not self.execution:
            raise _error("OPERATION_NOT_ALLOWED", f"{operation} builds and runs the package, "
                         f"and {self.program} was started without --allow-build",
                         "Run the level generated or static, which run nothing; or "
                         f"{self._again('--allow-build')}.", entity=operation)

    def authorize_verification(self, level: str, allow_network: bool,
                               network_levels: Iterable[str] = ("build", "runtime")) -> bool:
        """The operator's permission for one verification level, checked without running
        anything: by verify_artifact before it runs, and by a recipe's dry run and replay before
        they write (#458). True when the level builds or launches. A request's allow_network
        only asks for the network; the operator's flags grant it."""
        if level not in network_levels:
            return False
        operation = f"verify_artifact {level}"
        if allow_network:
            self.authorize_network(operation)
        self.authorize_execution(operation)
        return True

    def authorize_runner(self, runner: str) -> None:
        if runner not in self.runners:
            raise _error("OPERATION_RUNNER_NOT_APPROVED", f"the runner {runner} is not approved "
                         "here", f"Use the local runner, or ask the user to restart rdsa-mcp "
                         f"with --runner {runner}.", entity=runner,
                         expected=sorted(self.runners))

    def authorize_fetch(self, uri: str) -> None:
        """RDSA never downloads what a description names, such as a remote texture or mesh."""
        raise _error("NETWORK_FETCH_REFUSED", "RDSA does not download files a description "
                     "names", "Put the file in a package next to the description and refer to "
                     "it with package://; nothing was fetched.", entity=self.text(uri))

    # Redaction --------------------------------------------------------------------------------

    def text(self, value: str) -> str:
        """Always applied: local folders, private terms and secrets. An absolute path that is
        under none of the folders RDSA was given becomes <local> too (#514): before, only a
        field of category path was, and a diagnostic's message kept it."""
        original = value
        for folder, label in self._folders:
            value = value.replace(folder, label)
        value = LOCAL_PATH.sub(lambda m: m.group(1) + "<local>", value)
        value = redact_environment(value)
        for pattern in SECRETS:
            value = pattern.sub(_secret, value)
        if self._terms is not None:
            value = self._terms.sub(PRIVATE, value)
        if value != original:
            self.redactions += 1
        return value

    def _opaque(self, kind: str, value: str) -> str:
        digest = hashlib.sha256(f"{self.salt}\0{kind}\0{value}".encode()).hexdigest()[:10]
        return f"{kind}_{digest}"

    def value(self, category: DataCategory, value: str) -> str:
        level = self.levels[category]
        if level == "withhold":
            return f"<withheld:{category}>" if value else value
        if level == "opaque":
            return self._opaque(category, value)
        cleaned = self.text(value)
        if category == "path" and level == "relative" and _absolute(cleaned):
            return "<local>"  # an absolute path outside any root RDSA was given
        return cleaned

    def disclose(self, data: Any, category: DataCategory | None = "label") -> Any:
        """A copy of JSON data as it may leave: every string by the category of its field.

        Keys are redacted but keep their level, since a schema names them. Fields in STRUCTURAL
        (category None) are redacted only.
        """
        if isinstance(data, str):
            return self.text(data) if category is None else self.value(category, data)
        if isinstance(data, Mapping):
            out: dict[Any, Any] = {}
            for key, item in data.items():
                name = str(key)
                if category is None or name in STRUCTURAL or (
                        name in HANDLES and isinstance(item, str)):
                    inner = None
                else:
                    inner = FIELDS.get(name, category)
                out[self.text(key) if isinstance(key, str) else key] = self.disclose(item, inner)
            return out
        if isinstance(data, (list, tuple)):
            return [self.disclose(item, category) for item in data]
        return data

    def state(self) -> dict[str, Any]:
        """What get_capabilities and get_disclosure_policy show."""
        return {
            "levels": dict(self.levels),
            "choices": {c: list(v) for c, v in LEVELS.items()},
            "private_terms": len(self.private_terms),
            "redactions": self.redactions,
            "grants": [f"{g.operation}:{g.category}:{g.destination}" for g in self.grants],
            "revoked": list(self.revoked),
            "network": "allowed by the operator" if self.network else "disabled",
            "execution": "allowed by the operator" if self.execution else "disabled",
            "runners": sorted(self.runners),
            "account_required": False,
            "telemetry": False,
            "external_endpoints": [],
            "boundaries": dict(BOUNDARIES),
        }


# An absolute path in free text (#514): POSIX with two segments or more, such as /home/x (one
# segment, such as /2 or /s, is too often not a path), a drive path such as C:\x, a UNC path
# \\host\share, or a file:// URI. It starts the text, or follows a space, a quote, a bracket,
# = or a comma, so that package://, https://host/path, a/b, m/s and <output>/x stay as they are.
LOCAL_PATH = re.compile(
    r"""(^|[\s"'(\[{=,;]|file://)"""
    r"""((?:/[^\s/"'`<>|;,)\]}]+){2,}/?"""
    r"""|[A-Za-z]:[\\/][^\s"'`<>|;,)\]}]*"""
    r"""|\\\\[^\s\\"'`<>|]+\\[^\s"'`<>|;,)\]}]*)""")


def _secret(match: re.Match[str]) -> str:
    if match.lastindex and match.lastindex >= 2 and match.re.pattern.startswith("(?i)"):
        return f"{match.group(1)}{match.group(2)}{SECRET}"
    return SECRET


def _absolute(value: str) -> bool:
    return value.startswith("/") or bool(re.match(r"^[A-Za-z]:[\\/]", value)) or \
        value.startswith("\\\\")


def local_roots(inputs: Path | None, outputs: Path | None,
                extra: Iterable[Path] = ()) -> dict[str, Path]:
    """The folders of this computer that a reply names only by placeholder."""
    roots: dict[str, Path] = {}
    if outputs is not None:
        roots["<output>"] = outputs
    if inputs is not None:
        roots["<input>"] = inputs
    for index, folder in enumerate(extra):
        roots[f"<local{index or ''}>"] = folder
    home = os.environ.get("HOME")
    if home and len(home) > 1:
        roots["<home>"] = Path(home)
    return roots
