"""Private mirrors of components: a static index, publish, staged sync, rollback, snapshots
(#323).

A mirror is a folder that any static file server can serve, read-only::

    index.json                 schema rdsa.component-index 1: namespaces, releases, serial
    index/000001.json ...      every index published before, for rollback
    releases/<ns>/<name>/<release>/component.json and its files
    audit.jsonl                one line per publish, sync, rollback or snapshot; no secrets

There is no RDSA service to run. Readers fetch ``index.json`` and then only the files of the
releases they need, so a request never carries the name of a component that the mirror does
not list. Each namespace is read through the sources configured for it and nothing else: when
a private source is down or refuses, the answer is a refusal here, never a lookup elsewhere.

Writing is staged: files are copied into ``.staging/``, checked against their hashes and the
manifest schema, moved into ``releases/`` and only then is a new ``index.json`` put in place
with one rename. Until that rename the previous index is what readers see, so an interrupted
transfer, a wrong hash or a release that already exists with other content leaves it as it
was. A published release is immutable.

Credentials are never in project data: a source names one as ``env:NAME`` or ``file:PATH``,
resolved only when a request is made, and redacted from every message and audit line.
Network access is off unless the caller turns it on.
"""
from __future__ import annotations

import json
import os
import shutil
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path, PurePosixPath
from typing import Any, Protocol

from rdsa.contracts.diagnostics import Diagnostic

from .manifest import (
    MANIFEST,
    Component,
    ComponentError,
    canonical,
    parse,
    problem,
    sha256_file,
)
from .version import newest_first

INDEX = "index.json"
INDEX_HISTORY = "index"
RELEASES = "releases"
STAGING = ".staging"
AUDIT = "audit.jsonl"
INDEX_SCHEMA = "rdsa.component-index"
SOURCES_SCHEMA = "rdsa.component-sources"
VERSION = "1.0"
REDACTED = "<secret>"
MAX_FILE = 256 * 1024 * 1024


# Transports --------------------------------------------------------------------------------

class Transport(Protocol):
    """Reads files of a mirror by their relative path. Never lists, never searches."""

    where: str  # for messages: a source name, never a URL with a credential

    def fetch(self, path: str) -> bytes: ...


class SourceError(ComponentError):
    pass


def _clean(path: str) -> str:
    pure = PurePosixPath(path)
    if not path or pure.is_absolute() or ".." in pure.parts or "\\" in path:
        raise SourceError([problem("COMPONENT_ASSET_PATH", "a mirror path is relative, with / "
                                   "and no ..", observed=path)])
    return path


class LocalTransport:
    """A mirror in a folder of this computer, or a disconnected snapshot."""

    def __init__(self, root: Path, where: str = "local") -> None:
        self.root = Path(root)
        self.where = where

    def fetch(self, path: str) -> bytes:
        target = self.root / _clean(path)
        root = self.root.resolve()
        try:
            real = target.resolve(strict=True)
        except (FileNotFoundError, OSError):
            raise SourceError([problem("COMPONENT_SOURCE_MISSING", f"{self.where} has no "
                                       f"{path}", "environment", entity=self.where)]) from None
        if root not in real.parents or target.is_symlink():
            raise SourceError([problem("COMPONENT_ASSET_LINK", f"{path} in {self.where} leads "
                                       "out of the mirror", "artifact", entity=self.where)])
        return real.read_bytes()


def credential(reference: str | None) -> str | None:
    """The secret a reference names: env:NAME or file:PATH. None for no credential."""
    if not reference:
        return None
    kind, _, value = reference.partition(":")
    if kind == "env":
        found = os.environ.get(value)
        if found is None:
            raise SourceError([problem("COMPONENT_CREDENTIAL_MISSING", f"the environment "
                                       f"variable {value} is not set", "environment")])
        return found.strip()
    if kind == "file":
        path = Path(value).expanduser()
        try:
            return path.read_text(encoding="utf-8").strip()
        except OSError:
            raise SourceError([problem("COMPONENT_CREDENTIAL_MISSING", "the credential file "
                                       "cannot be read", "environment")]) from None
    raise SourceError([problem("COMPONENT_CREDENTIAL_INVALID", "a credential is env:NAME or "
                               "file:PATH, never the secret itself", observed=kind)])


def redact(text: str, secrets: Iterable[str | None]) -> str:
    for secret in secrets:
        if secret:
            text = text.replace(secret, REDACTED)
    return text


class HttpTransport:
    """A mirror behind HTTPS (or HTTP on loopback), with an optional bearer token. Refuses
    to send anything unless ``allow_network`` is set."""

    def __init__(self, base: str, where: str, token_ref: str | None = None,
                 allow_network: bool = False, timeout_s: float = 30.0,
                 opener: Callable[..., Any] | None = None) -> None:
        parsed = urllib.parse.urlsplit(base)
        if parsed.username or parsed.password or parsed.query:
            raise SourceError([problem("COMPONENT_CREDENTIAL_INVALID", f"the URL of {where} "
                                       "holds a credential or query; use a credential "
                                       "reference", "policy", entity=where)])
        loopback = parsed.hostname in ("127.0.0.1", "localhost", "::1")
        if parsed.scheme != "https" and not (parsed.scheme == "http" and loopback):
            raise SourceError([problem("COMPONENT_SOURCE_INSECURE", f"{where} must use https",
                                       "policy", entity=where, observed=parsed.scheme)])
        self.base = base.rstrip("/") + "/"
        self.where = where
        self.token_ref = token_ref
        self.allow_network = allow_network
        self.timeout_s = timeout_s
        self.opener = opener or urllib.request.urlopen

    def fetch(self, path: str) -> bytes:
        if not self.allow_network:
            raise SourceError([problem(
                "COMPONENT_NETWORK_DISABLED", f"{self.where} is on the network, and network "
                "access is off", "policy", entity=self.where,
                next_action="Allow network access for this run, or use a snapshot.")])
        token = credential(self.token_ref)
        request = urllib.request.Request(self.base + urllib.parse.quote(_clean(path)))
        if token:
            request.add_header("Authorization", f"Bearer {token}")
        try:
            with self.opener(request, timeout=self.timeout_s) as answer:
                data = answer.read(MAX_FILE + 1)
        except urllib.error.HTTPError as error:
            code = "COMPONENT_SOURCE_DENIED" if error.code in (401, 403) else \
                "COMPONENT_SOURCE_MISSING" if error.code == 404 else "COMPONENT_SOURCE_UNAVAILABLE"
            raise SourceError([problem(code, f"{self.where} answered HTTP {error.code}",
                                       "policy" if error.code in (401, 403) else "environment",
                                       entity=self.where)]) from None
        except (urllib.error.URLError, OSError) as error:
            raise SourceError([problem(
                "COMPONENT_SOURCE_UNAVAILABLE", f"{self.where} cannot be reached: "
                + redact(str(error)[:160], [token]), "environment", entity=self.where)]) from None
        if len(data) > MAX_FILE:
            raise SourceError([problem("COMPONENT_SOURCE_TOO_LARGE", f"a file of {self.where} "
                                       "is too large", "artifact", entity=self.where)])
        return data


# Sources -----------------------------------------------------------------------------------

@dataclass(frozen=True)
class Source:
    name: str
    url: str  # a folder, file:<folder> or https://...
    namespaces: tuple[str, ...]
    credential: str | None = None  # env:NAME or file:PATH
    access: str = "read"  # read or publish

    def transport(self, allow_network: bool = False, base: Path | None = None) -> Transport:
        if self.url.startswith(("https://", "http://")):
            return HttpTransport(self.url, self.name, self.credential, allow_network)
        folder = Path(self.url.removeprefix("file:")).expanduser()
        if not folder.is_absolute() and base is not None:
            folder = base / folder
        return LocalTransport(folder, self.name)

    def folder(self, base: Path | None = None) -> Path:
        if self.url.startswith(("https://", "http://")):
            raise SourceError([problem("COMPONENT_PUBLISH_DENIED", f"{self.name} is served "
                                       "over the network; publish into its folder on the "
                                       "server", "policy", entity=self.name)])
        folder = Path(self.url.removeprefix("file:")).expanduser()
        return folder if folder.is_absolute() or base is None else base / folder


def read_sources(path: Path) -> list[Source]:
    """Sources from a file kept outside project data. A secret written in it is refused."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("schema") != SOURCES_SCHEMA:
        raise ComponentError([problem("COMPONENT_SOURCES_INVALID", f"the sources file has "
                                      f"schema {SOURCES_SCHEMA}", path="schema")])
    found = []
    for index, entry in enumerate(data.get("sources", [])):
        where = f"sources[{index}]"
        if not isinstance(entry, dict) or not entry.get("name") or not entry.get("url"):
            raise ComponentError([problem("COMPONENT_SOURCES_INVALID", "a source has a name "
                                          "and a url", path=where)])
        unknown = set(entry) - {"name", "url", "namespaces", "credential", "access"}
        if unknown & {"token", "password", "secret", "authorization"}:
            raise ComponentError([problem(
                "COMPONENT_CREDENTIAL_INVALID", f"{entry['name']} holds a secret; name it as "
                "credential: env:NAME or file:PATH instead", "policy", path=where)])
        reference = entry.get("credential")
        if reference is not None and str(reference).partition(":")[0] not in ("env", "file"):
            raise ComponentError([problem("COMPONENT_CREDENTIAL_INVALID", "a credential is "
                                          "env:NAME or file:PATH", "policy",
                                          path=f"{where}.credential")])
        access = entry.get("access", "read")
        if access not in ("read", "publish"):
            raise ComponentError([problem("COMPONENT_SOURCES_INVALID", "access is read or "
                                          "publish", path=f"{where}.access")])
        namespaces = tuple(str(n) for n in entry.get("namespaces", []))
        if not namespaces:
            raise ComponentError([problem("COMPONENT_SOURCES_INVALID", f"{entry['name']} "
                                          "names no namespace", path=f"{where}.namespaces")])
        found.append(Source(str(entry["name"]), str(entry["url"]), namespaces,
                            reference, access))
    return found


# Index -------------------------------------------------------------------------------------

def _index_digest(data: Mapping[str, Any]) -> str:
    import hashlib

    return "sha256:" + hashlib.sha256(canonical(
        {k: v for k, v in data.items() if k != "digest"})).hexdigest()


def read_index(raw: bytes, where: str) -> dict[str, Any]:
    """An index fetched from a source, checked; its contents are data, never commands."""
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise ComponentError([problem("COMPONENT_INDEX_INVALID", f"the index of {where} is "
                                      "not JSON", "artifact", entity=where)]) from None
    if not isinstance(data, dict) or data.get("schema") != INDEX_SCHEMA \
            or str(data.get("version", "")).split(".")[0] != "1":
        raise ComponentError([problem("COMPONENT_INDEX_INVALID", f"the index of {where} is not "
                                      f"{INDEX_SCHEMA} 1.x", "artifact", entity=where)])
    if data.get("digest") != _index_digest(data):
        raise ComponentError([problem("COMPONENT_INDEX_INVALID", f"the index of {where} does "
                                      "not match its digest", "artifact", entity=where)])
    return data


def empty_index(namespaces: Iterable[str]) -> dict[str, Any]:
    data = {"schema": INDEX_SCHEMA, "version": VERSION, "serial": 0,
            "namespaces": sorted(set(namespaces)), "releases": []}
    return data | {"digest": _index_digest(data)}


class MirrorProvider:
    """The releases of one source, for the namespaces configured for it, and no others."""

    def __init__(self, source: Source, transport: Transport, cache: Path | None = None) -> None:
        self.name = source.name
        self.source = source
        self.transport = transport
        self.problems: list[Diagnostic] = []
        self._index: dict[str, Any] | None = None
        self._failed: Diagnostic | None = None
        self._cache = cache
        self._read: dict[tuple[str, str], Component | None] = {}

    def namespaces(self) -> set[str]:
        return set(self.source.namespaces)  # from the configuration, so that a mirror that
        # is down still owns its names, and none of them is looked up elsewhere

    def unavailable(self) -> Diagnostic | None:
        self._load()
        return self._failed

    def _load(self) -> dict[str, Any]:
        if self._index is None and self._failed is None:
            try:
                data = read_index(self.transport.fetch(INDEX), self.name)
            except ComponentError as error:
                self._failed = error.diagnostics[0]
                self.problems.append(self._failed)
                data = empty_index(())
            foreign = sorted({r["id"] for r in data["releases"]
                              if r["id"].split("/")[0] not in self.source.namespaces})
            if foreign:
                self.problems.append(problem(
                    "COMPONENT_INDEX_FOREIGN", f"{self.name} lists components of namespaces "
                    "it is not configured for; they are ignored", "input", entity=self.name,
                    observed=foreign[:20]))
            data["releases"] = [r for r in data["releases"]
                                if r["id"].split("/")[0] in self.source.namespaces]
            self._index = data
        return self._index or {"releases": []}

    def components(self) -> list[str]:
        return sorted({r["id"] for r in self._load()["releases"]})

    def releases(self, component: str) -> list[str]:
        return newest_first([r["release"] for r in self._load()["releases"]
                             if r["id"] == component])

    def get(self, component: str, release: str) -> Component | None:
        key = (component, release)
        if key in self._read:
            return self._read[key]
        entry = next((r for r in self._load()["releases"]
                      if r["id"] == component and r["release"] == release), None)
        found = None
        if entry is not None:
            try:
                found = self._fetch(entry)
            except ComponentError as error:
                self.problems.extend(error.diagnostics)
        self._read[key] = found
        return found

    def _fetch(self, entry: Mapping[str, Any]) -> Component:
        base = _clean(str(entry["path"]))
        manifest = json.loads(self.transport.fetch(f"{base}/{MANIFEST}").decode("utf-8"))
        if isinstance(self.transport, LocalTransport):
            folder = self.transport.root / base
        else:
            if self._cache is None:
                self._cache = Path(tempfile.mkdtemp(prefix="rdsa-mirror-"))
            folder = self._cache / self.name / base
            for asset in manifest.get("assets", []):
                target = folder / _clean(str(asset.get("path", "")))
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(self.transport.fetch(f"{base}/{asset['path']}"))
            (folder / MANIFEST).write_text(json.dumps(manifest), encoding="utf-8")
        found = parse(manifest, self.name, folder)
        if found.revision != entry.get("revision") or found.id != entry["id"] \
                or found.release != entry["release"]:
            raise ComponentError([problem(
                "COMPONENT_INDEX_MISMATCH", f"{entry['id']} {entry['release']} in {self.name} "
                "is not the release its index lists", "artifact", entity=entry["id"],
                expected=entry.get("revision"), observed=found.revision)])
        return found


def providers_of(sources: Iterable[Source], allow_network: bool = False,
                 base: Path | None = None) -> list[MirrorProvider]:
    return [MirrorProvider(s, s.transport(allow_network, base)) for s in sources]


# Writing a mirror --------------------------------------------------------------------------

@dataclass
class Published:
    serial: int
    added: list[dict[str, str]] = field(default_factory=list)
    unchanged: list[dict[str, str]] = field(default_factory=list)


class Mirror:
    """A mirror folder this process may write, given publish access to its source."""

    def __init__(self, folder: Path, source: Source | None = None,
                 clock: Callable[[], float] = time.time) -> None:
        self.folder = Path(folder)
        self.source = source
        self.clock = clock

    @classmethod
    def create(cls, folder: Path, namespaces: Iterable[str]) -> Mirror:
        folder = Path(folder)
        if (folder / INDEX).exists():
            raise ComponentError([problem("OUTPUT_EXISTS", "this folder holds a mirror "
                                          "already", "policy")])
        folder.mkdir(parents=True, exist_ok=True)
        mirror = cls(folder)
        mirror._put_index(empty_index(namespaces))
        mirror._audit({"op": "create", "namespaces": sorted(set(namespaces))})
        return mirror

    def index(self) -> dict[str, Any]:
        return read_index((self.folder / INDEX).read_bytes(), str(self.folder.name))

    def _allowed(self) -> None:
        if self.source is None or self.source.access != "publish":
            raise ComponentError([problem(
                "COMPONENT_PUBLISH_DENIED", "this source is configured for reading only",
                "policy", entity=self.source.name if self.source else None,
                next_action="Publish with a sources file that grants publish access to this "
                            "mirror; reading needs no such grant.")])

    def _put_index(self, data: Mapping[str, Any]) -> None:
        history = self.folder / INDEX_HISTORY
        history.mkdir(parents=True, exist_ok=True)
        text = json.dumps(data, indent=2, sort_keys=True) + "\n"
        kept = history / f"{int(data['serial']):06d}.json"
        if not kept.exists():
            _atomic(kept, text)
        _atomic(self.folder / INDEX, text)  # the one moment readers see the change

    def _audit(self, record: Mapping[str, Any]) -> None:
        line = json.dumps({"time": int(self.clock())} | dict(record), sort_keys=True)
        with (self.folder / AUDIT).open("a", encoding="utf-8") as out:
            out.write(line + "\n")

    def _stage(self) -> Path:
        staging = self.folder / STAGING
        staging.mkdir(exist_ok=True)
        return Path(tempfile.mkdtemp(prefix="txn-", dir=staging))

    def _admit(self, index: Mapping[str, Any], component: Component,
               staged: dict[str, Any]) -> bool:
        """True to add, False if it is there already; refuses an immutable conflict."""
        if component.namespace not in index["namespaces"]:
            raise ComponentError([problem(
                "COMPONENT_NAMESPACE_NOT_MIRRORED", f"this mirror holds "
                f"{', '.join(index['namespaces'])}, not {component.namespace}", "policy",
                entity=component.id)])
        for entry in list(index["releases"]) + list(staged.values()):
            if entry["id"] == component.id and entry["release"] == component.release:
                if entry["revision"] == component.revision:
                    return False
                raise ComponentError([problem(
                    "COMPONENT_VERSION_EXISTS", f"{component.id} {component.release} is "
                    "published already with other content; a release never changes",
                    "artifact", entity=component.id, expected=entry["revision"],
                    observed=component.revision,
                    next_action="Publish it under a new release number.")])
        return True

    def _commit(self, index: Mapping[str, Any], staged: Mapping[str, dict[str, Any]],
                work: Path, op: str, extra: Mapping[str, Any] | None = None) -> Published:
        moved: list[Path] = []
        try:
            for relative in sorted(staged):
                target = self.folder / relative
                if target.exists():
                    raise ComponentError([problem("COMPONENT_VERSION_EXISTS", f"{relative} "
                                                  "exists without an index entry", "artifact")])
                target.parent.mkdir(parents=True, exist_ok=True)
                os.rename(work / relative, target)
                moved.append(target)
            serial = int(index["serial"]) + 1
            releases = sorted(list(index["releases"]) + list(staged.values()),
                              key=lambda r: (r["id"], r["release"]))
            data = {"schema": INDEX_SCHEMA, "version": VERSION, "serial": serial,
                    "namespaces": index["namespaces"], "releases": releases}
            self._put_index(data | {"digest": _index_digest(data)})
        except BaseException:
            for target in moved:  # not in any index: take them back out
                shutil.rmtree(target, ignore_errors=True)
            raise
        finally:
            shutil.rmtree(work, ignore_errors=True)
        added = [{"id": r["id"], "release": r["release"]} for r in staged.values()]
        self._audit({"op": op, "serial": serial, "added": added} | dict(extra or {}))
        return Published(serial, added)

    def publish(self, folders: Iterable[Path]) -> Published:
        """Publish release folders (sealed with rdsa-components seal)."""
        self._allowed()
        index = self.index()
        work = self._stage()
        staged: dict[str, dict[str, Any]] = {}
        unchanged = []
        try:
            for folder in folders:
                component = parse(json.loads((Path(folder) / MANIFEST).read_text("utf-8")),
                                  "publish", Path(folder))
                if not self._admit(index, component, staged):
                    unchanged.append({"id": component.id, "release": component.release})
                    continue
                relative = f"{RELEASES}/{component.namespace}/{component.name}/" \
                           f"{component.release}"
                _copy_release(component, work / relative)
                staged[relative] = {"id": component.id, "release": component.release,
                                    "revision": component.revision, "path": relative}
        except BaseException:
            shutil.rmtree(work, ignore_errors=True)
            raise
        if not staged:
            shutil.rmtree(work, ignore_errors=True)
            return Published(int(index["serial"]), [], unchanged)
        found = self._commit(index, staged, work, "publish")
        found.unchanged = unchanged
        return found

    def sync(self, upstream: Transport, namespaces: Iterable[str] | None = None) -> Published:
        """Copy what an upstream mirror has and this one lacks: all of it, checked, or
        nothing. The upstream's index and manifests are data; nothing in them is run."""
        self._allowed()
        index = self.index()
        wanted = set(namespaces or index["namespaces"]) & set(index["namespaces"])
        remote = read_index(upstream.fetch(INDEX), upstream.where)
        work = self._stage()
        staged: dict[str, dict[str, Any]] = {}
        try:
            for entry in remote["releases"]:
                if entry["id"].split("/")[0] not in wanted:
                    continue
                relative = f"{RELEASES}/{entry['id']}/{entry['release']}"
                into = work / relative
                manifest_raw = upstream.fetch(f"{_clean(entry['path'])}/{MANIFEST}")
                manifest = json.loads(manifest_raw.decode("utf-8"))
                into.mkdir(parents=True)
                for asset in manifest.get("assets", []):
                    target = into / _clean(str(asset.get("path", "")))
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(upstream.fetch(f"{entry['path']}/{asset['path']}"))
                (into / MANIFEST).write_bytes(manifest_raw)
                component = parse(manifest, upstream.where, into)  # hashes and schema
                if component.revision != entry["revision"] or component.id != entry["id"]:
                    raise ComponentError([problem(
                        "COMPONENT_INDEX_MISMATCH", f"{entry['id']} {entry['release']} of "
                        f"{upstream.where} is not what its index lists", "artifact",
                        entity=entry["id"], expected=entry["revision"],
                        observed=component.revision)])
                if not self._admit(index, component, staged):
                    shutil.rmtree(into)
                    continue
                staged[relative] = {"id": component.id, "release": component.release,
                                    "revision": component.revision, "path": relative}
        except BaseException:
            shutil.rmtree(work, ignore_errors=True)
            raise
        if not staged:
            shutil.rmtree(work, ignore_errors=True)
            return Published(int(index["serial"]))
        return self._commit(index, staged, work, "sync", {"from": upstream.where})

    def history(self) -> list[int]:
        return sorted(int(p.stem) for p in (self.folder / INDEX_HISTORY).glob("*.json")
                      if p.stem.isdigit())

    def rollback(self, serial: int) -> dict[str, Any]:
        """Serve an earlier index again. Release folders stay: a later index may list them,
        and a release never changes."""
        self._allowed()
        path = self.folder / INDEX_HISTORY / f"{serial:06d}.json"
        if not path.is_file():
            raise ComponentError([problem("COMPONENT_NO_EARLIER_INDEX", f"there is no index "
                                          f"{serial}", observed=self.history())])
        earlier = read_index(path.read_bytes(), self.folder.name)
        current = self.index()
        data = {k: v for k, v in earlier.items() if k != "digest"} | {
            "serial": int(current["serial"]) + 1, "rolled_back_to": serial}
        data = data | {"digest": _index_digest(data)}
        self._put_index(data)
        self._audit({"op": "rollback", "serial": data["serial"], "to": serial})
        return data

    def snapshot(self, destination: Path, lock: Mapping[str, Any],
                 expires: str | None = None) -> dict[str, Any]:
        """A disconnected copy holding only the releases a lock names that this mirror has:
        no sources file, no credential, no other component. ``expires`` (YYYY-MM-DD) is the
        removal policy: after it, readers refuse the snapshot."""
        index = self.index()
        destination = Path(destination)
        if destination.exists() and any(destination.iterdir()):
            raise ComponentError([problem("OUTPUT_EXISTS", "the snapshot folder is not empty",
                                          "policy")])
        if expires is not None:
            date.fromisoformat(expires)
        wanted = {(p["id"], p["release"]) for p in lock.get("packages", [])}
        chosen = [r for r in index["releases"] if (r["id"], r["release"]) in wanted]
        destination.mkdir(parents=True, exist_ok=True)
        for entry in chosen:
            shutil.copytree(self.folder / entry["path"], destination / entry["path"])
        namespaces = sorted({r["id"].split("/")[0] for r in chosen})
        data = {"schema": INDEX_SCHEMA, "version": VERSION, "serial": 1,
                "namespaces": namespaces, "releases": chosen, "snapshot": {
                    "of": int(index["serial"]), "expires": expires,
                    "lock": lock.get("digest")}}
        snap = Mirror(destination, clock=self.clock)
        snap._put_index(data | {"digest": _index_digest(data)})
        self._audit({"op": "snapshot", "serial": index["serial"], "releases": len(chosen),
                     "expires": expires})
        return {"releases": [{"id": r["id"], "release": r["release"]} for r in chosen],
                "namespaces": namespaces, "expires": expires}


def snapshot_provider(folder: Path, name: str, today: date | None = None) -> MirrorProvider:
    """Read a disconnected snapshot, refusing it once its removal date has passed."""
    raw = (Path(folder) / INDEX).read_bytes()
    data = read_index(raw, name)
    expires = (data.get("snapshot") or {}).get("expires")
    if expires and (today or date.today()) > date.fromisoformat(expires):
        raise ComponentError([problem(
            "COMPONENT_SNAPSHOT_EXPIRED", f"the snapshot expired on {expires} and must be "
            "removed", "policy", entity=name, observed=expires,
            next_action="Delete it and take a new snapshot from the mirror.")])
    source = Source(name, str(folder), tuple(data["namespaces"]))
    return MirrorProvider(source, LocalTransport(Path(folder), name))


def _copy_release(component: Component, into: Path) -> None:
    assert component.folder is not None
    into.mkdir(parents=True)
    for asset in component.assets:
        (into / asset.path).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(component.folder / asset.path, into / asset.path)
        if sha256_file(into / asset.path) != asset.sha256:
            raise ComponentError([problem("COMPONENT_ASSET_CHANGED", f"{asset.path} changed "
                                          "while it was copied", "artifact",
                                          entity=component.id)])
    shutil.copyfile(component.folder / MANIFEST, into / MANIFEST)


def _atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            out.write(text)
            out.flush()
            os.fsync(out.fileno())
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
