"""Unit tests for the opt-in disposable Jenkins reference harness cleanup."""

from __future__ import annotations

import importlib.util
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

import pytest


def _load_harness_module():
    path = (
        Path(__file__).resolve().parent.parent
        / "scripts"
        / "jenkins-when-live"
        / "run_reference_harness.py"
    )
    spec = importlib.util.spec_from_file_location("run_reference_harness_test", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_container_cleanup_runs_when_runtime_run_times_out(tmp_path: Path, monkeypatch):
    mod = _load_harness_module()
    fake_tmp = tmp_path / "pb-when-ref-mock"
    fake_tmp.mkdir()
    calls: list[list[str]] = []

    monkeypatch.setattr(shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(tempfile, "mkdtemp", lambda prefix="": str(fake_tmp))

    def fake_wheel_venv(root: Path):
        return root / "venv" / "bin" / "pipebridge", root / "venv" / "bin" / "python"

    monkeypatch.setattr(mod, "_build_fresh_wheel_venv", fake_wheel_venv)

    def fake_run(cmd, **kwargs):
        cmd_list = [str(c) for c in cmd]
        calls.append(cmd_list)
        if len(cmd_list) >= 2 and cmd_list[1] == "convert":
            cwd = Path(kwargs["cwd"])
            out_dir = cwd / "out" / "scripts"
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / "pipebridge_when.py").write_text("# mock\n", encoding="utf-8")
        if len(cmd_list) >= 2 and cmd_list[1] == "run":
            raise subprocess.TimeoutExpired(cmd=cmd_list, timeout=60)
        return subprocess.CompletedProcess(cmd_list, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(sys, "argv", ["run_reference_harness.py", "--runtime", "podman", "--skip-build"])

    with pytest.raises(subprocess.TimeoutExpired):
        mod.main()

    rm_calls = [c for c in calls if len(c) >= 3 and c[1] == "rm" and c[2] == "-f"]
    ps_calls = [c for c in calls if len(c) >= 3 and c[1] == "ps" and c[2] == "-a"]
    assert len(rm_calls) == 1, f"expected 1 rm -f call, got {calls}"
    assert len(ps_calls) == 1, f"expected 1 ps -a call, got {calls}"
    assert not fake_tmp.exists(), "temporary root directory was not removed"
