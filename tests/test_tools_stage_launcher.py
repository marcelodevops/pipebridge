"""Executable stage scope prototype: preserve presence, argv, and exit status."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

FILE = Path(__file__).resolve().parents[1] / "experiments/tools-stage-scope/launcher.py"
SPEC = importlib.util.spec_from_file_location("stage_launcher", FILE)
launcher = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(launcher)


def test_snapshot_restores_absence_empty_and_values_without_serializing_other_env(tmp_path):
    path = tmp_path / "state"
    source = {"PATH": "/usr/bin", "JAVA_HOME": "", "JAVA_HOME_17_X64": "/jdk17", "TOKEN": "no-persist"}
    launcher.snapshot(path, source)
    assert path.stat().st_mode & 0o777 == 0o600
    assert "TOKEN" not in path.read_text() and "no-persist" not in path.read_text()
    original = launcher.load(path)
    env = launcher.restored_environment(original, {"PATH": "/other", "JAVA_HOME": "leak",
        "JAVA_HOME_21_X64": "/jdk21", "TOKEN": "keep", "PB_SCOPE_HOME": "remove"})
    assert env == {"PATH": "/usr/bin", "JAVA_HOME": "", "JAVA_HOME_17_X64": "/jdk17", "TOKEN": "keep"}


def test_snapshot_no_overwrite_or_symlink(tmp_path):
    path = tmp_path / "state"
    launcher.snapshot(path, {"PATH": "/usr/bin"})
    with pytest.raises(FileExistsError):
        launcher.snapshot(path, {"PATH": "/other"})
    link = tmp_path / "link"
    link.symlink_to(path)
    with pytest.raises(OSError):
        launcher.load(link)


@pytest.mark.parametrize("data", [b"{}", b'{"PATH":"a","PATH":"b"}', b"not json", b"x"*65537])
def test_corrupted_snapshot_is_rejected(tmp_path, data):
    path = tmp_path / "state"
    path.write_bytes(data)
    path.chmod(0o600)
    with pytest.raises(ValueError):
        launcher.load(path)


def test_insecure_snapshot_is_rejected(tmp_path):
    path = tmp_path / "state"
    launcher.snapshot(path, {"PATH": "/usr/bin"})
    path.chmod(0o644)
    with pytest.raises(ValueError):
        launcher.load(path)


def test_child_argv_workspace_and_status(tmp_path):
    env = dict(os.environ, RUNNER_TEMP=str(tmp_path), JAVA_HOME="", PATH="/usr/bin:/bin")
    env.pop("JAVA_HOME_21_X64", None)
    subprocess.run([sys.executable, str(FILE), "snapshot"], env=env, check=True)
    script = tmp_path / "consumer.sh"
    script.write_text('test "${JAVA_HOME+x}" = x && test -z "$JAVA_HOME" && test -z "${JAVA_HOME_21_X64+x}" && test "$TOKEN" = "scope" && printf "%s" "$1" > marker\nexit 23\n')
    changed = dict(env, JAVA_HOME_21_X64="/leak", JAVA_HOME="/leak", TOKEN="scope")
    result = subprocess.run([sys.executable, str(FILE), "baseline", "--", str(script), "x; touch PWNED"], cwd=tmp_path, env=changed)
    assert result.returncode == 23
    assert (tmp_path / "marker").read_text() == "x; touch PWNED"
    assert not (tmp_path / "PWNED").exists()


def test_selected_verifier_failure_prevents_consumer(tmp_path):
    env = dict(os.environ, RUNNER_TEMP=str(tmp_path))
    subprocess.run([sys.executable, str(FILE), "snapshot"], env=env, check=True)
    script = tmp_path / "consumer.sh"
    script.write_text("touch marker")
    changed = dict(env, PB_SCOPE_HOME=str(tmp_path), PB_SCOPE_VERSION="21.0.5+11", PB_SCOPE_EXPECTED="21.0.5+11")
    result = subprocess.run([sys.executable, str(FILE), "selected", "--", str(script)], cwd=tmp_path, env=changed)
    assert result.returncode == 1 and not (tmp_path / "marker").exists()


def test_selected_environment_exact_activation_and_verifier_inputs(tmp_path, monkeypatch):
    incoming = {"PB_SCOPE_HOME": str(tmp_path), "PB_SCOPE_VERSION": "21.0.5+11.0.LTS",
                "PB_SCOPE_EXPECTED": "21.0.5+11", "TOKEN": "scope", "JAVA_HOME_21_X64": "/leak"}
    baseline = {"JAVA_HOME": "/jdk17", "PATH": "/jdk17/bin:/usr/bin",
                "JAVA_HOME_17_X64": "/jdk17", "JAVA_HOME_21_X64": None}
    calls = []
    monkeypatch.setattr(launcher.subprocess, "run", lambda args, **kw: calls.append((args,kw)))
    result = launcher.selected_environment(baseline, incoming)
    assert result["JAVA_HOME"] == str(tmp_path.resolve())
    assert result["PATH"] == str(tmp_path.resolve() / "bin") + ":/jdk17/bin:/usr/bin"
    assert result["TOKEN"] == "scope" and "JAVA_HOME_21_X64" not in result
    assert not any(k.startswith("PB_SCOPE_") for k in result)
    assert calls[0][1]["check"] is True
    assert "TOKEN" not in calls[0][1]["env"]
    assert calls[0][1]["env"]["PIPEBRIDGE_EXPECTED_JAVA"] == "21.0.5+11"
