#!/usr/bin/env python3
"""Build and check each downloaded package alone, as a user with only ROS 2 would (#246).

    python3 tests/clean_workspace.py --reports REPORTS irb_120_3_0_6_bringup.zip ...

or rdsa.verify.ros2_package from Python, as the verifier of the target ros2_description does.

Each ZIP gets a workspace and a process of its own: a new folder, an environment with nothing but
the ROS base sourced, and a ROS_DOMAIN_ID of its own on localhost. So a package can never build
with the sources, the installed packages or the TF of another one. Run it as root in a container
that has ROS 2 with vcstool, rosdep and colcon, and none of the description packages.

The steps of a package, each a result of its own in REPORTS/<package>.json:

- base: none of the packages that it needs are in the ROS base already;
- pins: assembly.json names a source for each of them, dependencies.repos has that repository
  at that commit, and package.xml declares them. Read from the files, nothing is run. A package
  of authored components (provenance.json, no assembly.json, #501) has no catalog part, so it
  has nothing to pin, fetch or fetch again;
- acquire: vcs import of dependencies.repos, and the commit of each repository. Offline (#322,
  --sources BUNDLE): copied from a prepared bundle instead, after its digests are checked;
- rosdep: the system dependencies. The description packages themselves are skipped, so that
  apt cannot stand in for a missing pin;
- build: colcon build --packages-up-to the package, with one worker;
- resolved: ros2 pkg prefix finds each needed package in this workspace, not elsewhere;
- check: check_package.py beside this file, with the frames, the pose and the meshes;
- rviz: a picture of RViz, if Xvfb and a screenshot script are there;
- again: vcs import once more, in the same workspace, gives the same commits. Offline: the
  bundle gives the same files again.

Offline, rosdep checks (rosdep check) instead of installing, and with --isolate every command
runs in a network namespace of its own (unshare -rn) with only loopback.

The commands are the ones the README of the package gives, written here and not taken from the
README: a package from elsewhere is data, and its README is never run. The README is checked to
name the same commands. Exits 1 if any package failed. Needs only the standard library, so that
it runs with the Python of any ROS 2; rdsa.verify turns its results into Check objects.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

HERE = Path(__file__).resolve().parent
# For a ZIP whose sources keep their meshes compressed (filter daegz), as the README says.
UNPACK = {"GIT_CONFIG_COUNT": "2",
          "GIT_CONFIG_KEY_0": "filter.daegz.smudge", "GIT_CONFIG_VALUE_0": "gzip -d",
          "GIT_CONFIG_KEY_1": "filter.daegz.clean", "GIT_CONFIG_VALUE_1": "gzip -n -9"}
# Passed on from the caller: where to fetch from, and nothing of ROS.
KEPT = ("HOME", "USER", "LANG", "LC_ALL", "TERM", "TMPDIR", "http_proxy", "https_proxy",
        "HTTP_PROXY", "HTTPS_PROXY", "no_proxy", "NO_PROXY", "SSL_CERT_FILE",
        "REQUESTS_CA_BUNDLE", "GIT_SSL_CAINFO", "CURL_CA_BUNDLE")
SECONDS = {"acquire": 600, "rosdep": 900, "build": 1800, "check": 600, "rviz": 120, "again": 600}
LOG_TAIL = 4000  # characters of a log in the report


class Stopped(Exception):
    """The caller asked to stop: a cancelled MCP call or a client that went away."""


@dataclass
class Settings:
    skip_rosdep: bool = False
    expect: list[str] = field(default_factory=list)  # poses, for the package each file names
    screenshots: str | None = None
    rviz_script: str | None = None  # tools/robot_check/rviz_screenshot.sh of this repository
    stop: threading.Event | None = None
    sources: str | None = None  # an offline bundle (rdsa.offline) instead of vcs import (#322)
    isolate: bool = False  # each command in a network namespace with loopback only


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def result(step: str, status: str, summary: str = "", diagnostics: list | None = None,
           **more) -> dict:
    """In the shape of rdsa.contracts.diagnostics.Check, which the report of #236 reads."""
    return {"id": step, "status": status, "required": step != "rviz", "summary": summary,
            "diagnostics": diagnostics or [], **more}


def problem(code: str, message: str, **more) -> dict:
    return {"code": code, "severity": "error", "message": message, **more}


class Package:
    """One ZIP in its own workspace."""

    def __init__(self, archive: Path, root: Path, domain: int, distro: str,
                 options: Settings | argparse.Namespace) -> None:
        self.archive = archive  # a ZIP, or the folder of an unpacked package
        self.name = archive.name.removesuffix(".zip")
        self.workspace = root / self.name
        self.domain = domain
        self.distro = distro
        self.options = options
        self.results: list[dict] = []
        self.needed: list[str] = []

    def env(self) -> dict[str, str]:
        env = {key: os.environ[key] for key in KEPT if key in os.environ}
        env.update(PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
                   ROS_DOMAIN_ID=str(self.domain), ROS_LOCALHOST_ONLY="1",
                   ROS_AUTOMATIC_DISCOVERY_RANGE="LOCALHOST", PYTHONDONTWRITEBYTECODE="1")
        return env

    def run(self, step: str, command: str, *, workspace: bool = False,
            extra: dict[str, str] | None = None) -> tuple[bool, str, float]:
        """A command in bash with the ROS base, and this workspace if asked, sourced."""
        sources = [f"source {ros_root()}/{self.distro}/setup.bash"]
        if workspace:
            sources.append("source install/setup.bash")
        start = time.monotonic()
        stop = getattr(self.options, "stop", None)
        argv = ["bash", "-c", " && ".join([*sources, command])]
        if getattr(self.options, "isolate", False):
            # No route out, loopback up for ROS; the bundle and this folder only.
            argv = ["unshare", "-rn", "bash", "-c",
                    '(ip link set lo up 2>/dev/null || true) && exec "$@"', "isolated", *argv]
        process = subprocess.Popen(
            argv, cwd=self.workspace,
            env={**self.env(), **(extra or {})}, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, start_new_session=True)
        limit = SECONDS.get(step, 300)
        output, ended = "", ""
        try:
            while True:
                try:
                    output, _ = process.communicate(timeout=0.5)
                    break
                except subprocess.TimeoutExpired:
                    if stop is not None and stop.is_set():
                        ended = "stopped: the caller asked to stop"
                    elif time.monotonic() - start > limit:
                        ended = f"stopped after {limit} s"
                    if ended:
                        os.killpg(process.pid, signal.SIGKILL)
                        output, _ = process.communicate()
                        break
        finally:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait()
        ok = process.returncode == 0 and not ended
        output = f"{output or ''}{chr(10) + ended if ended else ''}"
        logs = self.workspace / "logs"
        logs.mkdir(exist_ok=True)
        (logs / f"{step}.log").write_text(f"$ {command}\n{output}")
        if ended.startswith("stopped: the caller"):
            raise Stopped(step)
        return ok, output, time.monotonic() - start

    def add(self, step: str, ok: bool, output: str, seconds: float, summary: str = "",
            diagnostics: list | None = None, **more) -> bool:
        status = "pass" if ok and not diagnostics else "fail"
        self.results.append(result(step, status, summary, diagnostics, seconds=round(seconds, 1),
                                   log=output[-LOG_TAIL:], **more))
        return status == "pass"

    def skip(self, step: str, why: str) -> None:
        self.results.append(result(step, "not_run", why))

    # The steps.

    def unpack(self) -> bool:
        self.workspace.mkdir(parents=True)
        src = self.workspace / "src"
        if self.archive.is_dir():
            links = [p for p in self.archive.rglob("*") if p.is_symlink()]
            if links:
                self.results.append(result("unpack", "fail", diagnostics=[problem(
                    "ARCHIVE_ENTRY_OUTSIDE", f"{links[0]} is a link")]))
                return False
            shutil.copytree(self.archive, src / self.name)
            self.results.append(result("unpack", "pass", f"{self.name} in {self.workspace}"))
            return True
        with zipfile.ZipFile(self.archive) as archive:
            for member in archive.namelist():
                target = os.path.normpath(src / member)
                if not target.startswith(f"{src}{os.sep}") or not member.startswith(
                        f"{self.name}/"):
                    self.results.append(result("unpack", "fail", diagnostics=[problem(
                        "ARCHIVE_ENTRY_OUTSIDE", f"{member} is not in {self.name}/")]))
                    return False
            archive.extractall(src)
        self.results.append(result("unpack", "pass", f"{self.name} in {self.workspace}"))
        return True

    @property
    def authored(self) -> bool:
        """Written from robot definitions alone (#299): provenance.json, no assembly.json."""
        folder = self.workspace / "src" / self.name
        return not (folder / "assembly.json").exists() and (folder / "provenance.json").is_file()

    def recipe(self) -> dict:
        if self.authored:
            return {"packages": {}}
        return json.loads((self.workspace / "src" / self.name / "assembly.json").read_text())

    def check_base(self) -> bool:
        found = []
        for package in self.needed:
            ok, output, _ = self.run("base", f"ros2 pkg prefix {package}")
            if ok:
                found.append(problem("BASE_NOT_CLEAN", f"{package} is in the ROS base already, "
                                     f"at {output.strip()}", entity=package,
                                     next_action="Use a ROS image without this package"))
        status = "fail" if found else "pass"
        self.results.append(result("base", status, f"{len(self.needed)} packages looked for",
                                   found))
        return not found

    def check_pins(self) -> bool:
        folder = self.workspace / "src" / self.name
        if self.authored:
            return self.check_provenance(folder)
        recipe = self.recipe()
        text = (folder / "dependencies.repos").read_text()
        pins = repositories(text)
        declared = {node.text for node in ET.parse(folder / "package.xml").getroot()
                    if node.tag.endswith("depend")}
        found = []
        for package, source in recipe["packages"].items():
            if package not in declared:
                found.append(problem("DEPENDENCY_NOT_DECLARED",
                                     f"package.xml does not depend on {package}", entity=package))
            if source is None:
                found.append(problem(
                    "DEPENDENCY_SOURCE_UNKNOWN", f"nobody knows where {package} comes from",
                    entity=package,
                    next_action=f"Install {package} in the workspace yourself"))
                continue
            pin = pins.get(plain(source["repository"]))
            if pin is None:
                found.append(problem(
                    "DEPENDENCY_PIN_MISSING",
                    f"dependencies.repos has no entry for {package}", entity=package,
                    expected=f"{source['repository']} at {source['commit']}", observed=None,
                    next_action=f"Add {source['repository']} at {source['commit']} to "
                                "dependencies.repos, or export the package again"))
            elif pin != source["commit"]:
                found.append(problem(
                    "DEPENDENCY_PIN_CHANGED", f"dependencies.repos has another commit of "
                    f"{package}", entity=package, expected=source["commit"], observed=pin,
                    next_action="Export the package again"))
            elif not source.get("published", True) or source.get("changed"):
                found.append(problem(
                    "DEPENDENCY_NOT_REPRODUCIBLE", f"{package}: the commit of its source had "
                    "local changes or is not published", entity=package, severity="warning"))
        errors = [d for d in found if d["severity"] == "error"]
        self.results.append(result(
            "pins", "fail" if errors else "pass",
            f"{len(recipe['packages'])} packages, {len(pins)} pinned repositories", found,
            pins=pins))
        return not errors

    def check_provenance(self, folder: Path) -> bool:
        """An authored package: every component has its identity, and nothing is to be pinned."""
        found = []
        try:
            components = json.loads((folder / "provenance.json").read_text())["components"]
        except (ValueError, KeyError, TypeError) as error:
            components = []
            found.append(problem("PROVENANCE_INVALID", f"provenance.json cannot be read: "
                                 f"{type(error).__name__}", next_action="Export the package again"))
        if not found and not components:
            found.append(problem("PROVENANCE_INVALID", "provenance.json names no component",
                                 next_action="Export the package again"))
        if (folder / "dependencies.repos").exists():
            found.append(problem("DEPENDENCY_PIN_UNEXPECTED", "a package of authored components "
                                 "has dependencies.repos", next_action="Export the package again"))
        self.results.append(result(
            "pins", "fail" if found else "pass",
            f"{len(components)} authored components, no catalog part: nothing to pin", found,
            pins={}))
        return not found

    def check_readme(self) -> bool:
        """The README tells users exactly the commands that RDSA writes, and those that this
        test runs (readme_commands.py beside this file)."""
        path = self.workspace / "src" / self.name / "README.md"
        found = []
        try:
            lines = _readme_commands().commands(
                path.read_text() if path.is_file() else "", self.name)
        except ValueError as error:
            lines = []
            found.append(problem("README_COMMAND_UNKNOWN", str(error),
                                 next_action="Export the package again"))
        text = "\n".join(lines)
        wanted = [f"vcs import src < src/{self.name}/dependencies.repos", "rosdep install",
                  f"colcon build --packages-up-to {self.name} --parallel-workers 1"]
        if self.authored:
            wanted = wanted[1:]
        found += [problem("README_COMMAND_MISSING", f"the README has no {c!r}")
                  for c in wanted if not found and c not in text]
        self.results.append(result("readme", "fail" if found else "pass",
                                   "the README names exactly the commands of this test", found))
        return not found

    def acquire(self) -> bool:
        if self.authored:
            self.results.append(result("acquire", "pass", "no catalog part: nothing to fetch",
                                       commits={}))
            return True
        if getattr(self.options, "sources", None):
            return self.stage_offline("acquire")
        ok, output, seconds = self.run(
            "acquire", f"vcs import src < src/{self.name}/dependencies.repos", extra=UNPACK)
        commits = self.commits()
        return self.add("acquire", ok, output, seconds, f"{len(commits)} repositories",
                        commits=commits)

    def stage_offline(self, step: str, into: Path | None = None) -> bool:
        """Copy each pinned repository from the bundle; nothing is run or fetched."""
        start = time.monotonic()
        bundle = Path(str(self.options.sources))
        try:
            manifest = json.loads((bundle / "manifest.json").read_text())
        except (OSError, ValueError) as error:
            return self.add(step, False, "", 0, "no bundle", [problem(
                "BUNDLE_MANIFEST_MISSING", f"the bundle cannot be read: {type(error).__name__}",
                next_action="Run rdsa-offline preflight on the bundle.")])
        held = {plain(s["url"]): s for s in manifest.get("sources", [])}
        text = (self.workspace / "src" / self.name / "dependencies.repos").read_text()
        found, commits = [], {}
        for name, fields in _pins(text).items():
            source = held.get(plain(fields.get("url", "")))
            if source is None or source["commit"] != fields["version"]:
                found.append(problem(
                    "OFFLINE_SOURCE_MISSING", f"the bundle has no {name} at {fields['version']}",
                    entity=name, expected=fields["version"],
                    observed=source["commit"] if source else None,
                    next_action="Prepare a bundle with this pin on a connected machine; nothing "
                                "was fetched."))
                continue
            prefix = source["path"] + "/"
            files = {k[len(prefix):]: v for k, v in manifest["files"].items()
                     if k.startswith(prefix)}
            bad = [k for k, v in files.items() if not (bundle / prefix / k).is_file()
                   or sha256(bundle / prefix / k) != v]
            if bad:
                found.append(problem("ASSET_DAMAGED", f"{len(bad)} files of {name} differ from "
                                     "the bundle's manifest", entity=name, observed=bad[:5],
                                     next_action="Copy the bundle again."))
                continue
            target = (into or self.workspace / "src") / name
            shutil.copytree(bundle / source["path"], target, symlinks=True)
            (target / ".rdsa-source.json").write_text(json.dumps(
                {"url": source["url"], "commit": source["commit"],
                 "tree_sha256": source.get("tree_sha256")}))
            commits[name] = source["commit"]
        return self.add(step, not found, "", time.monotonic() - start,
                        f"{len(commits)} repositories from the offline bundle", found,
                        commits=commits)

    def commits(self) -> dict[str, str | None]:
        found: dict[str, str | None] = {}
        for name in repositories(
                (self.workspace / "src" / self.name / "dependencies.repos").read_text(), keys=True):
            folder = self.workspace / "src" / name
            marker = folder / ".rdsa-source.json"
            if marker.is_file():
                found[name] = json.loads(marker.read_text()).get("commit")
                continue
            done = subprocess.run(["git", "-C", str(folder), "rev-parse", "HEAD"],
                                  capture_output=True, text=True, check=False)
            found[name] = done.stdout.strip() if done.returncode == 0 else None
        return found

    def rosdep(self) -> bool:
        if self.options.skip_rosdep:
            self.skip("rosdep", "SKIP_ROSDEP is set: the dependencies are there already")
            return True
        skip = " ".join(self.needed)
        if getattr(self.options, "sources", None):  # offline: check, never install
            ok, output, seconds = self.run(
                "rosdep", "rosdep check -r --ignore-src --from-paths "
                f"$(colcon list --packages-up-to {self.name} --paths-only) --skip-keys \"{skip}\"")
            return self.add("rosdep", ok, output, seconds, "checked offline, nothing installed")
        ok, output, seconds = self.run(
            "rosdep", "rosdep update > /dev/null && rosdep install -r -y --ignore-src --from-paths "
            f"$(colcon list --packages-up-to {self.name} --paths-only) --skip-keys \"{skip}\"")
        return self.add("rosdep", ok, output, seconds)

    def build(self) -> bool:
        ok, output, seconds = self.run(
            "build", f"colcon build --packages-up-to {self.name} --parallel-workers 1 "
            "--event-handlers console_direct-")
        return self.add("build", ok, output, seconds)

    def resolved(self) -> bool:
        found = []
        install = self.workspace / "install"
        where = {}
        for package in [self.name, *self.needed]:
            ok, output, _ = self.run("resolved", f"ros2 pkg prefix {package}", workspace=True)
            prefix = output.strip().splitlines()[-1] if ok and output.strip() else ""
            where[package] = prefix or None
            if not ok:
                found.append(problem(
                    "DEPENDENCY_MISSING", f"{package} is not installed in the workspace",
                    entity=package, next_action=f"Pin the repository of {package} in "
                    "dependencies.repos and build again"))
            elif not Path(prefix).resolve().is_relative_to(install.resolve()):
                found.append(problem(
                    "DEPENDENCY_NOT_FROM_PIN", f"{package} comes from {prefix}, not from this "
                    "workspace", entity=package, observed=prefix))
        return self.add("resolved", not found, "", 0, f"{len(where)} packages", found,
                        prefixes=where)

    def check(self) -> bool:
        report = self.workspace / "check.json"
        expect = [f"--expect {path}" for path in self.options.expect
                  if json.loads(Path(path).read_text()).get("package") == self.name]
        ok, output, seconds = self.run(
            "check", f"python3 {HERE / 'check_package.py'} {self.name} --report {report} "
            + " ".join(expect), workspace=True)
        checks = json.loads(report.read_text())["checks"] if report.exists() else []
        failed = [c for c in checks if c["status"] == "fail"]
        status = "pass" if ok and not failed else "fail"
        self.results.append(result(
            "check", status, f"{len(checks)} checks, {len(failed)} failed",
            [d for c in failed for d in c["diagnostics"]], seconds=round(seconds, 1),
            checks=checks, log=output[-LOG_TAIL:]))
        return status == "pass"

    def rviz(self) -> None:
        script = getattr(self.options, "rviz_script", None)
        if not shutil.which("Xvfb") or not script:
            self.skip("rviz", "Xvfb or the screenshot script is not there")
            return
        pictures = Path(self.options.screenshots or self.workspace)
        ok, output, seconds = self.run(
            "rviz", f"LAUNCH_FILE=view.launch.py {script}"
            f" {self.name} {pictures.resolve()}/clean_{self.name}.png", workspace=True)
        self.add("rviz", ok, output, seconds)

    def again(self) -> bool:
        if self.authored:
            self.results.append(result("again", "pass", "no catalog part: nothing fetched"))
            return True
        if getattr(self.options, "sources", None):
            return self.again_offline()
        before = self.commits()
        ok, output, seconds = self.run(
            "again", f"vcs import src < src/{self.name}/dependencies.repos", extra=UNPACK)
        pins = repositories(
            (self.workspace / "src" / self.name / "dependencies.repos").read_text(), keys=True)
        after = self.commits()
        found = [problem("COMMIT_NOT_REPRODUCED", f"{name} is at {after.get(name)}, not {pin}",
                         entity=name, expected=pin, observed=after.get(name))
                 for name, pin in pins.items() if after.get(name) != pin]
        if before != after:
            found.append(problem("COMMIT_CHANGED", "a second import moved a repository",
                                 expected=before, observed=after))
        return self.add("again", ok, output, seconds, f"{len(pins)} repositories", found)

    def again_offline(self) -> bool:
        """The bundle gives the same files a second time, and the build did not change them."""
        import tempfile

        def tree(folder: Path) -> dict[str, str]:
            return {p.relative_to(folder).as_posix(): sha256(p) for p in folder.rglob("*")
                    if p.is_file() and not p.is_symlink()}

        with tempfile.TemporaryDirectory(dir=self.workspace) as scratch:
            index = len(self.results)
            if not self.stage_offline("again", Path(scratch)):
                return False
            changed = [name for name in self.results[index].get("commits", {})
                       if tree(Path(scratch) / name) != tree(self.workspace / "src" / name)]
        if changed:
            self.results[index]["status"] = "fail"
            self.results[index]["diagnostics"].append(problem(
                "COMMIT_CHANGED", f"{', '.join(changed)} differ from a second copy of the bundle",
                observed=changed))
            return False
        return True

    def go(self, level: str = "runtime") -> dict:
        """The steps up to level: generated (files only), build, or runtime (all)."""
        started = time.time()
        try:
            self.steps(level)
        except Stopped as stopped:
            self.results.append(result(str(stopped), "not_run", "the caller asked to stop",
                                       [problem("VERIFICATION_CANCELLED",
                                                "stopped before this step ended")]))
        return self.report(started)

    def steps(self, level: str) -> None:
        if not self.unpack():
            return
        folder = self.workspace / "src" / self.name
        if not self.authored and not (folder / "assembly.json").is_file():
            self.results.append(result("pins", "fail", "", [problem(
                "PACKAGE_RECIPE_MISSING", "the package has neither assembly.json nor "
                "provenance.json, so RDSA did not write it", next_action="Export it again")]))
            return
        self.needed = list(self.recipe()["packages"])
        fine = [self.check_base() if level != "generated" else True,
                self.check_pins(), self.check_readme()]
        if level == "generated":
            return
        # On, even after a missing pin: what a user would see is the evidence.
        later = [self.acquire, self.rosdep, self.build, self.resolved]
        if level == "runtime":
            later.append(self.check)
        stopped = ""
        for step in later:
            name = step.__name__
            if stopped:
                self.skip(name, f"{stopped} failed")
            elif not step() and name in ("acquire", "build"):
                stopped = name
        if level != "runtime":
            return
        if stopped or not all(fine):
            self.skip("rviz", "an earlier step failed")
            self.skip("again", "an earlier step failed")
        else:
            self.rviz()
            self.again()

    def report(self, started: float) -> dict:
        required = [r["status"] for r in self.results if r["required"]]
        status = next((s for s in ("fail", "unknown", "not_run") if s in required), "pass")
        return {
            "format": 1,
            "package": self.name,
            "zip": {"file": self.archive.name,
                    "sha256": sha256(self.archive) if self.archive.is_file() else None},
            "ros_distro": self.distro,
            "ros_domain_id": self.domain,
            "sources": "offline bundle" if getattr(self.options, "sources", None) else "network",
            "network_isolation": "unshare -rn" if getattr(self.options, "isolate", False)
            else "as the system has it",
            "workspace": str(self.workspace),
            "started": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(started)),
            "seconds": round(time.time() - started, 1),
            "status": status,
            "checks": self.results,
        }


def _readme_commands():
    """readme_commands.py beside this file, loaded by its path as this file may be."""
    import importlib.util

    spec = importlib.util.spec_from_file_location("rdsa_readme_commands",
                                                  HERE / "readme_commands.py")
    module = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


def ros_root() -> str:
    """Where the ROS distributions are: /opt/ros, or RDSA_ROS_ROOT for tests."""
    return os.environ.get("RDSA_ROS_ROOT", "/opt/ros")


def plain(address: str) -> str:
    return address.removesuffix(".git").removesuffix("/").lower()


def _pins(text: str) -> dict[str, dict[str, str]]:
    found: dict[str, dict[str, str]] = {}
    for match in re.finditer(r"^  (\S[^\n]*):\n((?:    [^\n]*\n?)+)", text, re.M):
        fields = dict(re.findall(r"^    (\w+): *(\S+)", match[2], re.M))
        if "version" in fields:
            found[match[1]] = fields
    return found


def repositories(text: str, keys: bool = False) -> dict[str, str]:
    """url -> version of a dependencies.repos, or name -> version with keys. No YAML library,
    so that this runs with any Python."""
    found: dict[str, str] = {}
    for match in re.finditer(r"^  (\S[^\n]*):\n((?:    [^\n]*\n?)+)", text, re.M):
        fields = dict(re.findall(r"^    (\w+): *(\S+)", match[2], re.M))
        if "version" in fields:
            found[match[1] if keys else plain(fields.get("url", ""))] = fields["version"]
    return found


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("zips", nargs="+", type=Path)
    parser.add_argument("--workspace", type=Path, default=os.environ.get("WORKSPACE"),
                        help="an empty folder for the workspaces; a new temporary one if not set")
    parser.add_argument("--reports", type=Path, default=os.environ.get("REPORTS"),
                        help="a folder for <package>.json; the workspace if not set")
    parser.add_argument("--screenshots", default=os.environ.get("SCREENSHOTS"))
    parser.add_argument("--skip-rosdep", action="store_true",
                        default=bool(os.environ.get("SKIP_ROSDEP")))
    parser.add_argument("--expect", action="append", default=[],
                        help="poses to check, for the package that the file names")
    parser.add_argument("--rviz-script", default=os.environ.get("RVIZ_SCRIPT"),
                        help="tools/robot_check/rviz_screenshot.sh, for a picture of RViz")
    parser.add_argument("--sources", default=os.environ.get("OFFLINE_SOURCES"),
                        help="an offline bundle (rdsa-offline prepare) instead of vcs import")
    parser.add_argument("--isolate", action="store_true",
                        help="run each command in a network namespace with loopback only")
    parser.add_argument("--domain", type=int, default=int(os.environ.get("DOMAIN", "40")),
                        help="the ROS_DOMAIN_ID of the first package; each next one adds 1")
    options = parser.parse_args()
    distro = os.environ.get("ROS_DISTRO") or next(
        (p.name for p in sorted(Path(ros_root()).glob("*")) if (p / "setup.bash").exists()), "")
    if not distro or not Path(ros_root(), distro, "setup.bash").is_file():
        sys.exit(f"no ROS 2 {distro} in {ros_root()}")
    root = options.workspace
    if root:
        root.mkdir(parents=True, exist_ok=True)
        if any(root.iterdir()):
            sys.exit(f"{root} is not empty")
    else:
        import tempfile
        root = Path(tempfile.mkdtemp(prefix="clean-"))
    reports = options.reports or root
    reports.mkdir(parents=True, exist_ok=True)
    if options.screenshots:
        Path(options.screenshots).mkdir(parents=True, exist_ok=True)
    failed = 0
    names = [zip_.name.removesuffix(".zip") for zip_ in options.zips]
    if len(set(names)) < len(names):
        sys.exit("two ZIPs of the same name: put them in runs of their own")
    for index, archive in enumerate(options.zips):
        package = Package(archive.resolve(), root.resolve(), options.domain + index, distro,
                          options)
        print(f"== {package.name}, ROS_DOMAIN_ID {package.domain}", flush=True)
        report = package.go()
        (reports / f"{package.name}.json").write_text(json.dumps(report, indent=2) + "\n")
        for check in report["checks"]:
            print(f"{check['status']:>8}  {check['id']}: {check['summary']}")
            for diagnostic in check["diagnostics"]:
                print(f"          {diagnostic['code']}: {diagnostic['message']}")
        print(f"{package.name}: {report['status']}", flush=True)
        failed += report["status"] != "pass"
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
