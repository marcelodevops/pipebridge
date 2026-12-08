"""Byte baselines captured on main before the standalone tool-map loader.

Only the clock, disposable absolute root, and optional actionlint availability
are controlled. Workflow/report/script bytes and CLI exits are otherwise exact.
These fixtures never execute their generated shell commands.
"""

from __future__ import annotations

import datetime
import contextlib
import io
import json
import shutil
from pathlib import Path

import pytest

from pipebridge import reporting, validation
from pipebridge.cli import main

ROOT = Path(__file__).resolve().parents[1]
BASELINES = Path(__file__).parent / "baselines" / "tools-slice1"
CASES = {
    "sequential": ("tests/fixtures/build-and-test/Jenkinsfile", None, 0),
    "parallel": ("examples/parallel-matrix/success/parallel-no-transfer.Jenkinsfile",
                 "examples/parallel-matrix/success/parallel-no-transfer.workspace-contract.json", 0),
    "matrix": ("examples/parallel-matrix/success/matrix-two-axis.Jenkinsfile",
               "examples/parallel-matrix/success/matrix-two-axis.workspace-contract.json", 0),
    "stash": ("examples/parallel-matrix/success/build-parallel-package.Jenkinsfile",
              "examples/parallel-matrix/success/build-parallel-package.workspace-contract.json", 0),
    "credential-helper": (None, None, 0),
    "library-helper": (None, None, 0),
    "blocked": ("tests/fixtures/terraform-approval/Jenkinsfile", None, 2),
}


class FixedTime(datetime.datetime):
    @classmethod
    def now(cls, tz=None):
        return cls(2026, 12, 7, 0, 0, 0, tzinfo=datetime.timezone.utc)


def capture_case(name, tmp_path, monkeypatch, tool_map=None):
    """Run the real CLI in a disposable workspace and collect every artifact."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(reporting.datetime, "datetime", FixedTime)
    # Exercise the supported tool-absent branch; tool-present lint runs separately.
    monkeypatch.setattr(validation.shutil, "which", lambda _: None)
    source, contract, expected_exit = CASES[name]
    args = ["convert", "Jenkinsfile", "--output", "migration"]
    if tool_map is not None:
        args += ["--tool-map", str(tool_map)]
    if source:
        shutil.copyfile(ROOT / source, "Jenkinsfile")
    if contract:
        shutil.copyfile(ROOT / contract, "workspace.json")
        args += ["--workspace-contract", "workspace.json"]
    if name == "credential-helper":
        Path("Jenkinsfile").write_text("""pipeline {
    agent any
    stages {
        stage('Publish') {
            steps { publish() }
        }
        stage('After') {
            steps { echo 'unbound' }
        }
    }
}
def publish() {
    withCredentials([string(credentialsId: 'demo', variable: 'TOKEN')]) {
        sh 'printf "%s" "$TOKEN"'
    }
}
""", encoding="utf-8")
        Path("credentials.json").write_text(json.dumps({
            "schema_version": 1, "credentials": {"demo": {"secret": "DEMO_TOKEN"}},
        }), encoding="utf-8")
        args += ["--credential-map", "credentials.json", "--secrets-ready"]
    if name == "library-helper":
        Path("Jenkinsfile").write_text("""@Library('demo') _
pipeline {
    agent any
    stages {
        stage('Build') {
            steps { buildIt('literal') }
        }
    }
}
""", encoding="utf-8")
        Path("demo/vars").mkdir(parents=True)
        Path("demo/vars/buildIt.groovy").write_text("""def call(String message) {
    echo "building ${message}"
    sh 'printf done'
}
""", encoding="utf-8")
        Path("libraries.json").write_text(json.dumps({
            "schema_version": 1, "libraries": {"demo": {"path": "demo"}},
        }), encoding="utf-8")
        args += ["--library-map", "libraries.json"]
    stdout = io.StringIO()
    with contextlib.redirect_stdout(stdout):
        code = main(args)
    assert code == expected_exit
    artifacts = {
        p.relative_to("migration").as_posix(): p.read_bytes().replace(
            str(tmp_path.resolve()).encode(), b"/fixture"
        )
        for p in Path("migration").rglob("*") if p.is_file()
    }
    artifacts["cli.stdout.txt"] = stdout.getvalue().encode()
    analysis_args = ["analyze", "Jenkinsfile", "--format", "json", *args[4:]]
    stdout = io.StringIO()
    with contextlib.redirect_stdout(stdout):
        assert main(analysis_args) == expected_exit
    artifacts["analysis.json"] = stdout.getvalue().encode().replace(
        str(tmp_path.resolve()).encode(), b"/fixture"
    )
    return code, artifacts


@pytest.mark.parametrize("name", CASES)
@pytest.mark.parametrize("load_unused_map", [False, True])
def test_no_tools_conversion_bytes(name, load_unused_map, tmp_path, monkeypatch):
    if load_unused_map:
        from pipebridge.toolmap import load_tool_map

        load_tool_map(ROOT / "docs/tools-translation/maps/jdk.json")
    code, artifacts = capture_case(
        name, tmp_path, monkeypatch,
        tool_map=ROOT / "docs/tools-translation/maps/jdk.json" if load_unused_map else None,
    )
    baseline = BASELINES / name
    expected = {
        p.relative_to(baseline).as_posix(): p.read_bytes()
        for p in baseline.rglob("*") if p.is_file() and p.name != "exit-code.txt"
    }
    assert set(artifacts) == set(expected)
    for path, content in artifacts.items():
        assert content == expected[path], path
    assert str(code) + "\n" == (baseline / "exit-code.txt").read_text()
