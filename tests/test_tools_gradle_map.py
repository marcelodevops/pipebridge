"""Gradle map evidence is exact, static and cannot enable workflow execution."""
import dataclasses
import json
from pathlib import Path
import runpy

import pytest
import yaml

from pipebridge.analysis import analyze_source
from pipebridge.toolmap import GRADLE_SHA256, GRADLE_VERSION, ToolMapError, load_tool_map
from pipebridge.toolreport import tools_section
from pipebridge.workflow import generate_workflow

ROOT = Path(__file__).resolve().parents[1]
JDK_MAP = json.loads((ROOT / "docs/tools-translation/maps/jdk.json").read_text())
GRADLE = {
    "type": "gradle", "installation": "Corporate Gradle",
    "adapter": "gradle-pinned-archive", "version": "8.14.3",
    "distribution": "gradle", "package": "binary-zip",
    "architecture": "x64", "integrity": "pinned-sha256",
}


def mapping(tmp_path, entries):
    path = tmp_path / "map.json"
    path.write_text(json.dumps(dict(JDK_MAP, tools=entries)))
    return load_tool_map(path)


def source(tools):
    return f"""pipeline {{
      agent any
      tools {{ {tools} }}
      stages {{ stage('Build') {{ steps {{ sh 'gradle --version' }} }} }}
    }}"""


@pytest.mark.parametrize("flags", [{}, {"enable_tools": True},
    {"enable_tools": True, "enable_stage_tools": True, "enable_maven_tools": True}])
def test_exact_gradle_map_cannot_enable(tmp_path, flags):
    tool_map = mapping(tmp_path, [GRADLE])
    analysis = analyze_source(source("gradle 'Corporate Gradle'"), tool_map=tool_map, **flags)
    evidence = tools_section(analysis)
    assert evidence["entries"][0]["requested"]["version"] == GRADLE_VERSION
    assert evidence["entries"][0]["entry_pointer"] == "/tools/0"
    assert evidence["gradle_adapter"]["archive_sha256"] == GRADLE_SHA256
    assert evidence["gradle_adapter"]["runtime_verification"] == "not_performed"
    assert any(i["reason"] == "gradle_runtime_integration_pending" for i in evidence["issues"])
    assert not evidence["conversion_enabled"]
    assert analysis.conversion_blocked
    assert all(job["if"] is False for job in yaml.safe_load(generate_workflow(analysis))["jobs"].values())


@pytest.mark.parametrize("value", ["latest", "8.14", "8.14.4", "8.14.3 ", 3, None, True, {}, []])
def test_unreviewed_version_rejected(tmp_path, value):
    with pytest.raises(ToolMapError):
        mapping(tmp_path, [dict(GRADLE, version=value)])


@pytest.mark.parametrize("field", ["url", "sha256", "run", "env", "credentials", "uses"])
def test_user_cannot_override_distribution_or_execution(tmp_path, field):
    with pytest.raises(ToolMapError):
        mapping(tmp_path, [dict(GRADLE, **{field: "untrusted"})])


@pytest.mark.parametrize("field", list(GRADLE))
def test_every_gradle_field_required(tmp_path, field):
    entry = dict(GRADLE)
    del entry[field]
    with pytest.raises(ToolMapError):
        mapping(tmp_path, [entry])


def test_exact_identity_and_mixed_tools(tmp_path):
    jdk = JDK_MAP["tools"][0]
    tool_map = mapping(tmp_path, [jdk, GRADLE])
    no_match = analyze_source(source("gradle 'corporate gradle'"), tool_map=tool_map, enable_tools=True)
    assert no_match.tool_resolution.entries[0].requested is None
    both = analyze_source(source("jdk 'Corporate Java'; gradle 'Corporate Gradle'"), tool_map=tool_map, enable_tools=True)
    assert both.conversion_blocked and not both.tools_enabled
    assert len(both.tool_resolution.entries) == 2
    jdk_only = analyze_source(source("jdk 'Corporate Java'"), tool_map=tool_map, enable_tools=True)
    assert jdk_only.tools_enabled
    assert jdk_only.tool_resolution.unused_mappings[0].requested.tool_type == "gradle"


def test_invalid_unused_gradle_cannot_bypass_validation(tmp_path):
    tool_map = mapping(tmp_path, [JDK_MAP["tools"][0], GRADLE])
    identity = ("gradle", "Corporate Gradle")
    tool_map.entries[identity] = dataclasses.replace(tool_map.entries[identity], version="latest")
    result = analyze_source(source("jdk 'Corporate Java'"), tool_map=tool_map, enable_tools=True)
    assert result.conversion_blocked and not result.tools_enabled
    assert any(i.reason == "unsupported_mapping_target" for i in result.tool_resolution.issues)


def test_pin_matches_verified_runtime_probe():
    probe = runpy.run_path(str(ROOT / "experiments/tools-gradle/install.py"))
    assert (probe["VERSION"], probe["SHA256"]) == (GRADLE_VERSION, GRADLE_SHA256)


def test_cli_gradle_map_stays_disabled_without_installation_script(tmp_path, monkeypatch, capsys):
    from pipebridge.cli import main
    mapping(tmp_path, [GRADLE])
    monkeypatch.chdir(tmp_path)
    Path("Jenkinsfile").write_text(source("gradle 'Corporate Gradle'"))
    assert main(["convert", "Jenkinsfile", "--tool-map", "map.json",
                 "--enable-tools", "--output", "migration"]) == 2
    capsys.readouterr()
    report = json.loads(Path("migration/migration-report.json").read_text())
    assert report["tools"]["gradle_adapter"]["archive_sha256"] == GRADLE_SHA256
    assert report["tools"]["conversion_enabled"] is False
    assert not Path("migration/scripts/pipebridge_tools.py").exists()
    assert all(job["if"] is False for job in yaml.safe_load(
        Path("migration/workflow.yml").read_text())["jobs"].values())


def test_maven_opt_in_cannot_enable_gradle_or_triple_pair(tmp_path):
    maven = json.loads((ROOT / "examples/tools-maven-opt-in/tools.json").read_text())["tools"][1]
    tool_map = mapping(tmp_path, [JDK_MAP["tools"][0], maven, GRADLE])
    flags = dict(enable_tools=True, enable_maven_tools=True, enable_stage_tools=True)
    for tools in ("jdk 'Corporate Java'; gradle 'Corporate Gradle'",
                  "jdk 'Corporate Java'; maven 'Corporate Maven'; gradle 'Corporate Gradle'"):
        a = analyze_source(source(tools), tool_map=tool_map, **flags)
        assert a.conversion_blocked and not a.tools_enabled
    maven_only = analyze_source(source("jdk 'Corporate Java'; maven 'Corporate Maven'"),
                               tool_map=tool_map, **flags)
    assert maven_only.tools_enabled
