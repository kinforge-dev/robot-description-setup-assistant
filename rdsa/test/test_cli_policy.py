"""Build and runtime verification from the command line (#458): the rdsa process takes the
operator flags rdsa-mcp takes, validate and replay refuse what this process may not run before
anything is written, and a refusal names the process the user can configure. A recipe field
never grants a permission."""
from __future__ import annotations

import json
import socket
from pathlib import Path

import pytest
from test_spec import REQUEST

from rdsa import cli

ROOT = Path(__file__).resolve().parents[2]
CATALOG = ROOT / "rdsa_parts" / "catalog.yaml"


@pytest.fixture
def no_network(monkeypatch):
    """Every connection attempt is recorded and refused."""
    tried: list[object] = []

    def refuse(*args, **_kw):
        tried.append(args)
        raise OSError("network used in a test that must not use it")
    monkeypatch.setattr(socket.socket, "connect", lambda self, *a: refuse(*a))
    monkeypatch.setattr(socket, "create_connection", refuse)
    return tried


def write(tmp_path: Path, level: str, allow_network: bool = False) -> Path:
    recipe = {"schema": "rdsa.recipe", "version": "1.0", "name": "cell",
              "spec": json.loads(json.dumps(REQUEST)),
              "export": {"target": "ros2_description", "output_name": "pkg"},
              "verify": {"level": level, "allow_network": allow_network}}
    path = tmp_path / "cell.json"
    path.write_text(json.dumps(recipe))
    return path


def run(capfd, *argv: str) -> tuple[int, dict]:
    code = cli.main(list(argv))
    return code, json.loads(capfd.readouterr().out)


@pytest.fixture
def out(tmp_path):
    folder = tmp_path / "out"
    folder.mkdir()
    return folder


@pytest.mark.parametrize("command", ["validate", "replay"])
@pytest.mark.parametrize("level", ["build", "runtime"])
def test_by_default_build_and_runtime_are_refused_before_anything_is_written(
        tmp_path, out, capfd, no_network, command, level):
    recipe = write(tmp_path, level)
    code, found = run(capfd, "--catalog-file", str(CATALOG), "--output", str(out), command,
                      str(recipe))
    assert code == 5 and found["outcome"] == "policy_refused"
    (diagnostic,) = found["steps"][0]["diagnostics"]
    assert diagnostic["code"] == "OPERATION_NOT_ALLOWED"
    assert "run rdsa again with --allow-build" in diagnostic["next_action"]
    assert "rdsa-mcp" not in json.dumps(found["steps"][0])
    assert not any(out.iterdir())
    assert no_network == []


def test_a_recipe_asking_for_the_network_is_refused_without_the_flag(tmp_path, out, capfd,
                                                                    no_network):
    recipe = write(tmp_path, "build", allow_network=True)
    code, found = run(capfd, "--catalog-file", str(CATALOG), "--output", str(out),
                      "--allow-build", "validate", str(recipe))
    assert code == 5
    (diagnostic,) = found["steps"][0]["diagnostics"]
    assert diagnostic["code"] == "NETWORK_DISABLED"
    assert "run rdsa again with --allow-network" in diagnostic["next_action"]
    assert no_network == []


@pytest.mark.parametrize("flags, allow_network", [
    (["--allow-build"], False), (["--allow-build", "--allow-network"], True)])
def test_the_operators_flags_make_the_recipe_valid(tmp_path, out, capfd, no_network, flags,
                                                   allow_network):
    recipe = write(tmp_path, "build", allow_network)
    code, found = run(capfd, "--catalog-file", str(CATALOG), "--output", str(out), *flags,
                      "validate", str(recipe))
    assert code == 0, found
    assert found["steps"][0]["result"]["would_run"][-1] == "verify_artifact"
    assert not any(out.iterdir())
    assert no_network == []


def test_a_level_that_runs_nothing_needs_no_flag(tmp_path, out, capfd):
    # ros2_description lists generated, build and runtime.
    code, found = run(capfd, "--catalog-file", str(CATALOG), "--output", str(out), "validate",
                      str(write(tmp_path, "generated")))
    assert code == 0, found


def test_verify_names_the_process_to_configure(out, capfd, no_network):
    base = ["--catalog-file", str(CATALOG), "--output", str(out), "verify", "--set", "path=pkg",
            "--set", "target=ros2_description", "--set", "expected_digest=bogus",
            "--set", "level=build"]
    code, found = run(capfd, *base, "--set", "allow_network=true")
    assert code == 5 and found["diagnostics"][0]["code"] == "NETWORK_DISABLED"
    assert "run rdsa again with --allow-network" in found["diagnostics"][0]["next_action"]
    code, found = run(capfd, *base)
    assert code == 5 and found["diagnostics"][0]["code"] == "OPERATION_NOT_ALLOWED"
    assert "rdsa-mcp" not in found["diagnostics"][0]["next_action"]
    assert no_network == []


def test_help_lists_the_operator_flags(capfd):
    with pytest.raises(SystemExit):
        cli.main(["--help"])
    text = capfd.readouterr().out
    for flag in ("--allow-build", "--allow-network", "--offline-bundle"):
        assert flag in text


def test_an_offline_bundle_without_a_manifest_is_refused(tmp_path, out, capfd):
    code, found = run(capfd, "--offline-bundle", str(tmp_path), "--output", str(out),
                      "validate", str(write(tmp_path, "build")))
    assert code == 2 and found["diagnostics"][0]["code"] == "ARGUMENT_INVALID"


def test_rdsa_mcp_keeps_its_own_guidance():
    from rdsa.contracts.diagnostics import DiagnosticError
    from rdsa.privacy import DisclosurePolicy

    with pytest.raises(DiagnosticError) as error:
        DisclosurePolicy().authorize_verification("build", False)
    assert "restart rdsa-mcp with --allow-build" in error.value.diagnostics[0].next_action
    assert DisclosurePolicy().authorize_verification("static", True) is False
