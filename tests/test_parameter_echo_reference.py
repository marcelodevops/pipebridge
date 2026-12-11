"""Bounded, typed direct params references never become executable shell."""
import os
import re
import subprocess

import pytest
import yaml

from pipebridge.analysis import analyze_source
from pipebridge.reporting import build_report
from pipebridge.workflow import generate_workflow
from tests.test_parameter_runtime import SOURCE


def source(expr):
    return SOURCE.replace('sh \'printf "%s" "$TEXT"\'', expr)


@pytest.mark.parametrize("expr,name", [("echo params.TEXT", "TEXT"),
                                      ("echo(params.TEXT)", "TEXT"),
                                      ("echo params.MODE", "MODE")])
def test_typed_direct_echo(expr, name):
    result = analyze_source(source(expr), enable_parameters=True)
    assert result.parameters_enabled and not result.conversion_blocked
    step = result.pipeline.stages[0].steps[0]
    assert step.parameter_reference == name
    assert step.text == ""
    report = build_report(result, "Jenkinsfile", None)
    assert report["translated"][0]["steps"][0]["parameter_reference"] == name
    workflow = yaml.safe_load(generate_workflow(result))
    consumer = workflow["jobs"]["migrated-pipeline"]["steps"][-1]
    assert consumer["env"][name] == "${{ inputs." + name + " }}"
    assert "${{" not in consumer["run"]


@pytest.mark.parametrize("value", ["", " 雪 ", "$(touch pb-marker)", "::error::not an error", "::stop-commands::fake", "${{ secrets.FAKE }}"])
def test_echo_preserves_value_and_frames_runner_commands(value, tmp_path):
    result = analyze_source(source("echo params.TEXT"), enable_parameters=True)
    step = yaml.safe_load(generate_workflow(result))["jobs"]["migrated-pipeline"]["steps"][-1]
    run = subprocess.run(["bash", "-eo", "pipefail", "-c", step["run"]], cwd=tmp_path,
                         env={**os.environ, "TEXT": value}, capture_output=True, text=True)
    assert run.returncode == 0, run.stderr
    start, data, end = run.stdout.splitlines()
    token = start.removeprefix("::stop-commands::")
    assert re.fullmatch("[0-9a-f]{64}", token)
    assert data == value and end == "::" + token + "::"
    assert not (tmp_path / "pb-marker").exists()


@pytest.mark.parametrize("expr", [
    "echo params.FLAG", "echo params.UNKNOWN", "echo params.text",
    "echo params.TEXT.toString()", "echo params.TEXT + 'x'",
    "echo(params.TEXT, params.MODE)", "echo(params['TEXT'])",
    'echo "${params.TEXT}"', "sh params.TEXT", "echo(params.TEXT) { echo 'x' }",
    "echo(params.TEXT); sh params.TEXT",
])
def test_unbounded_or_untyped_references_stay_blocked(expr):
    text = source(expr)
    result = analyze_source(text, enable_parameters=True)
    assert result.conversion_blocked and not result.parameters_enabled
    assert generate_workflow(result) == generate_workflow(analyze_source(text))


def test_reference_requires_explicit_opt_in():
    result = analyze_source(source("echo params.TEXT"))
    assert result.conversion_blocked and not result.parameters_enabled


def test_reference_without_declarations_is_blocked():
    text = "pipeline { agent any; stages { stage('Build') { steps { echo params.TEXT } } } }"
    result = analyze_source(text, enable_parameters=True)
    assert not result.parameters_enabled and result.conversion_blocked
    assert "stop-commands" not in generate_workflow(result)


def test_live_fixture_is_exact_cli_output():
    from pathlib import Path
    import runpy
    root = Path(__file__).resolve().parents[1]
    generator = runpy.run_path(str(root / "scripts/generate-parameter-echo-live.py"))
    actual = (root / ".github/workflows/parameter-echo-generated-live.yml").read_text()
    assert actual == generator["generate"]()
    job = yaml.safe_load(actual)["jobs"]["migrated-pipeline"]
    assert all("continue-on-error" not in step for step in job["steps"])
    assert sum("::stop-commands::" in step.get("run", "") for step in job["steps"]) == 3
