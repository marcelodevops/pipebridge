"""Maven map evidence is exact, static and cannot enable workflow execution."""
import dataclasses
import json
from pathlib import Path
import runpy

import pytest
import yaml

from pipebridge.analysis import analyze_source
from pipebridge.toolmap import MAVEN_SHA512, MAVEN_VERSION, ToolMapError, load_tool_map
from pipebridge.toolreport import tools_section
from pipebridge.workflow import generate_workflow

ROOT = Path(__file__).resolve().parents[1]
JDK_MAP = json.loads((ROOT / "docs/tools-translation/maps/jdk.json").read_text())
MAVEN = {
    "type": "maven", "installation": "Corporate Maven",
    "adapter": "apache-maven-pinned-archive", "version": "3.9.11",
    "distribution": "apache", "package": "binary-tar-gz",
    "architecture": "x64", "integrity": "pinned-sha512",
}


def mapping(tmp_path, entries):
    path = tmp_path / "map.json"
    path.write_text(json.dumps(dict(JDK_MAP, tools=entries)))
    return load_tool_map(path)


def source(tools):
    return f"""pipeline {{
      agent any
      tools {{ {tools} }}
      stages {{ stage('Build') {{ steps {{ sh 'mvn --version' }} }} }}
    }}"""


@pytest.mark.parametrize("flags", [{}, {"enable_tools": True},
    {"enable_tools": True, "enable_stage_tools": True}])
def test_exact_maven_map_cannot_enable(tmp_path, flags):
    tool_map = mapping(tmp_path, [MAVEN])
    analysis = analyze_source(source("maven 'Corporate Maven'"), tool_map=tool_map, **flags)
    evidence = tools_section(analysis)
    assert evidence["entries"][0]["requested"]["version"] == MAVEN_VERSION
    assert evidence["entries"][0]["entry_pointer"] == "/tools/0"
    assert evidence["maven_adapter"]["archive_sha512"] == MAVEN_SHA512
    assert evidence["maven_adapter"]["runtime_verification"] == "not_performed"
    assert any(i["reason"] == "maven_runtime_integration_pending" for i in evidence["issues"])
    assert not evidence["conversion_enabled"]
    assert analysis.conversion_blocked
    assert all(job["if"] is False for job in yaml.safe_load(generate_workflow(analysis))["jobs"].values())


@pytest.mark.parametrize("value", ["latest", "3.9", "3.9.12", "3.9.11 ", 3, None, True, {}, []])
def test_unreviewed_version_rejected(tmp_path, value):
    with pytest.raises(ToolMapError):
        mapping(tmp_path, [dict(MAVEN, version=value)])


@pytest.mark.parametrize("field", ["url", "sha512", "run", "env", "credentials", "uses"])
def test_user_cannot_override_distribution_or_execution(tmp_path, field):
    with pytest.raises(ToolMapError):
        mapping(tmp_path, [dict(MAVEN, **{field: "untrusted"})])


@pytest.mark.parametrize("field", list(MAVEN))
def test_every_maven_field_required(tmp_path, field):
    entry = dict(MAVEN)
    del entry[field]
    with pytest.raises(ToolMapError):
        mapping(tmp_path, [entry])


def test_exact_identity_and_mixed_tools(tmp_path):
    jdk = JDK_MAP["tools"][0]
    tool_map = mapping(tmp_path, [jdk, MAVEN])
    no_match = analyze_source(source("maven 'corporate maven'"), tool_map=tool_map, enable_tools=True)
    assert no_match.tool_resolution.entries[0].requested is None
    both = analyze_source(source("jdk 'Corporate Java'; maven 'Corporate Maven'"), tool_map=tool_map, enable_tools=True)
    assert both.conversion_blocked and not both.tools_enabled
    assert len(both.tool_resolution.entries) == 2
    jdk_only = analyze_source(source("jdk 'Corporate Java'"), tool_map=tool_map, enable_tools=True)
    assert jdk_only.tools_enabled
    assert jdk_only.tool_resolution.unused_mappings[0].requested.tool_type == "maven"


def test_invalid_unused_maven_cannot_bypass_validation(tmp_path):
    tool_map = mapping(tmp_path, [JDK_MAP["tools"][0], MAVEN])
    identity = ("maven", "Corporate Maven")
    tool_map.entries[identity] = dataclasses.replace(tool_map.entries[identity], version="latest")
    result = analyze_source(source("jdk 'Corporate Java'"), tool_map=tool_map, enable_tools=True)
    assert result.conversion_blocked and not result.tools_enabled
    assert any(i.reason == "unsupported_mapping_target" for i in result.tool_resolution.issues)


def test_pin_matches_verified_runtime_probe():
    probe = runpy.run_path(str(ROOT / "experiments/tools-maven/install.py"))
    assert (probe["VERSION"], probe["SHA512"]) == (MAVEN_VERSION, MAVEN_SHA512)


def test_cli_maven_map_stays_disabled_without_installation_script(tmp_path, monkeypatch, capsys):
    from pipebridge.cli import main
    mapping(tmp_path, [MAVEN])
    monkeypatch.chdir(tmp_path)
    Path("Jenkinsfile").write_text(source("maven 'Corporate Maven'"))
    assert main(["convert", "Jenkinsfile", "--tool-map", "map.json",
                 "--enable-tools", "--output", "migration"]) == 2
    capsys.readouterr()
    report = json.loads(Path("migration/migration-report.json").read_text())
    assert report["tools"]["maven_adapter"]["archive_sha512"] == MAVEN_SHA512
    assert report["tools"]["conversion_enabled"] is False
    assert not Path("migration/scripts/pipebridge_tools.py").exists()
    assert all(job["if"] is False for job in yaml.safe_load(
        Path("migration/workflow.yml").read_text())["jobs"].values())
