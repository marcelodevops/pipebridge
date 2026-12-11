"""Bounded Maven opt-in and generated workflow/runtime provenance."""
import json
from pathlib import Path
import runpy

import pytest
import yaml

from pipebridge.analysis import analyze_source
from pipebridge.cli import main
from pipebridge.tooladapter import adapter_scripts
from pipebridge.toolmap import load_tool_map, MAVEN_SHA512, MAVEN_VERSION
from pipebridge.workflow import generate_workflow

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "examples/tools-maven-opt-in"
SOURCE = (EXAMPLE / "Jenkinsfile").read_text()
MAP = load_tool_map(EXAMPLE / "tools.json")


def test_pair_requires_both_flags():
    for flags in ({}, {"enable_tools": True}, {"enable_maven_tools": True}):
        a = analyze_source(SOURCE, tool_map=MAP, **flags)
        assert a.conversion_blocked and not a.tools_enabled
        assert not adapter_scripts(a.tool_resolution)


def enabled(source=SOURCE):
    return analyze_source(source, tool_map=MAP, enable_tools=True, enable_maven_tools=True)


def test_pair_enabled_and_ordered():
    a = enabled()
    assert a.tools_enabled and not a.conversion_blocked
    steps = yaml.safe_load(generate_workflow(a))["jobs"]["migrated-pipeline"]["steps"]
    names = [s["name"] for s in steps]
    assert names == ["Checkout source (implicit)", "Verify tool runner contract",
                     "Set up Temurin JDK (v6.0.0)", "Verify selected Temurin JDK",
                     "Install pinned Apache Maven", "Verify selected Maven before consumer",
                     "Build", "Verify selected Maven before consumer", "Build (step 2)"]
    assert set(adapter_scripts(a.tool_resolution)) == {
        "scripts/pipebridge_tools.py", "scripts/pipebridge_maven.py"}


@pytest.mark.parametrize("source", [
    SOURCE.replace("jdk 'Corporate Java'", ""),
    SOURCE.replace("maven 'Corporate Maven'", "maven 'Wrong'"),
    SOURCE.replace("maven 'Corporate Maven'", "maven 'Corporate Maven'\n maven 'Corporate Maven'"),
    SOURCE.replace("agent any", "agent { label 'custom' }"),
    SOURCE.replace("agent any", "agent any\n environment { MAVEN_OPTS = '-x' }"),
    SOURCE.replace("stage('Build') {", "stage('Build') { when { branch 'main' }"),
    SOURCE.replace("sh 'mvn --version'", "sh 'echo x >> $GITHUB_PATH'"),
    SOURCE.replace("sh 'mvn --version'", "checkout scm"),
    SOURCE.replace("maven 'Corporate Maven'", "").replace("stage('Build') {", "stage('Build') { tools { maven 'Corporate Maven' }"),
    SOURCE.replace("sh 'mvn --version'", "withCredentials([string(credentialsId: 'token', variable: 'TOKEN')]) { sh 'mvn --version' }"),
])
def test_outside_bounded_scope_remains_blocked(source):
    a = enabled(source)
    assert a.conversion_blocked and not a.tools_enabled
    assert all(j["if"] is False for j in yaml.safe_load(generate_workflow(a))["jobs"].values())


def test_generated_runtime_matches_pin_and_example(tmp_path, monkeypatch):
    monkeypatch.chdir(ROOT)
    # Compare the actual CLI emission with the committed fixture, using its
    # exact relative output location but no write to the fixture itself.
    a = enabled()
    scripts = adapter_scripts(a.tool_resolution)
    runtime = scripts["scripts/pipebridge_maven.py"]
    assert runtime == (EXAMPLE / "migration/scripts/pipebridge_maven.py").read_text()
    path = tmp_path / "runtime.py"
    path.write_text(runtime)
    values = runpy.run_path(str(path))
    assert (values["VERSION"], values["SHA512"]) == (MAVEN_VERSION, MAVEN_SHA512)
    workflow = (EXAMPLE / "migration/workflow.yml").read_text()
    live = (ROOT / ".github/workflows/tools-maven-generated-live.yml").read_text()
    assert live.split("  expected-path-drift:")[0] == workflow.replace("name: Migrated Jenkins pipeline", "name: Generated Maven opt-in runtime").replace(
        "  workflow_dispatch:", "  push:\n    branches:\n      - feat/tools-maven-generated")
    negative = yaml.safe_load(live)["jobs"]["expected-path-drift"]["steps"]
    assert [x["name"] for x in negative][5:8] == ["Inject competing Maven into PATH (negative control)", "Verify selected Maven before consumer", "Build"]


def test_cli_emits_actual_runtime_and_report(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    Path("Jenkinsfile").write_text(SOURCE)
    Path("tools.json").write_bytes((EXAMPLE / "tools.json").read_bytes())
    assert main(["convert", "Jenkinsfile", "--tool-map", "tools.json", "--enable-tools",
                 "--enable-maven-tools", "--output", "out"]) == 0
    capsys.readouterr()
    report = json.loads(Path("out/migration-report.json").read_text())
    assert report["tools"]["maven_adapter"]["conversion_enabled"] is True
    assert report["tools"]["maven_adapter"]["runtime_verification"] == "not_performed"
    assert Path("out/scripts/pipebridge_maven.py").is_file()
