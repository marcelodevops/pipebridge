"""Tools reporting exercises canonical reports and both public renderers."""
import dataclasses
import json
from pathlib import Path

import pytest

from pipebridge.analysis import analyze_source
from pipebridge.reporting import build_report, render_json_report, render_markdown_report
from pipebridge.toolmap import load_tool_map
from pipebridge.toolresolver import resolve_tools


def analysis(tools="jdk 'Corporate Java'", before=''):
    return analyze_source(
        "pipeline {\n agent any\n" + before + "\n stages { stage('Build') { steps { echo 'ok' } } }\n"
        + f" tools {{ {tools} }}\n}}", source_path='source/Jenkinsfile')


def mapped(tmp_path, acknowledged=True):
    data = json.loads((Path(__file__).resolve().parents[1] / 'docs/tools-translation/maps/jdk.json').read_text())
    data['runner_contract']['acknowledged'] = acknowledged
    data['tools'].append(dict(data['tools'][0], installation='Unused Java'))
    path = tmp_path / 'tools.json'
    path.write_text(json.dumps(data))
    return load_tool_map(path)


def report(a):
    return build_report(a, 'source/Jenkinsfile', None)


@pytest.mark.parametrize('acknowledged', [True, False])
def test_requested_target_provenance_and_static_only(tmp_path, acknowledged):
    a = analysis()
    tool_map = mapped(tmp_path, acknowledged)
    a.tool_resolution = resolve_tools(a, tool_map)
    r = report(a)
    tools = json.loads(render_json_report(r))['tools']
    assert tools['static_eligible'] is acknowledged
    assert tools['conversion_enabled'] is False
    assert tools['runtime_verification'] == 'not_performed'
    assert tools['source_sha256'] == a.source_sha256
    assert tools['map_metadata']['source_sha256'] == tool_map.source_sha256
    assert tools['map_metadata']['source_path'] == str(tmp_path / 'tools.json')
    assert tools['map_metadata']['runner_contract']['acknowledged'] is acknowledged
    entry, = tools['entries']
    assert entry['declaration'] == json.loads(json.dumps(dataclasses.asdict(a.tool_inventory.entries[0])))
    assert entry['entry_pointer'] == '/tools/0'
    assert entry['requested']['version'] == tool_map.entries[('jdk', 'Corporate Java')].version
    assert tools['unused_mappings'][0]['requested']['installation'] == 'Unused Java'
    assert tools['action'] == {'uses': 'actions/setup-java@dd06d9cba3e5552c54d9f8ea23572deb30010f7c', 'tag': 'v6.0.0'}
    assert r['exit_code'] == 2
    md = render_markdown_report(r)
    for text in ('## Tools', 'Corporate Java', '/tools/0', 'Unused Java', 'v6.0.0', 'Maven', 'toolchain', 'settings', 'not_performed', 'Next action'):
        assert text in md


@pytest.mark.parametrize('declaration', ['', "jdk 'Unknown'", "maven 'Maven'"])
def test_empty_and_ineligible_inventory_survives_without_resolution(declaration):
    a = analysis(declaration)
    r = report(a)
    assert r['tools']['sections'] == [dataclasses.asdict(s) for s in a.tool_inventory.sections]
    assert 'issues' in r['tools']['sections'][0]
    assert not r['tools']['static_eligible']
    assert r['tools']['issues']
    assert len(r['tools']['entries']) == len(a.tool_inventory.entries)
    assert '## Tools' in render_markdown_report(r)


def test_collision_reports_names_and_provenance_without_values():
    a = analysis(before="environment { JAVA_HOME = 'DO_NOT_DISCLOSE' }")
    tools = report(a)['tools']
    assert tools['collisions']
    assert all(c['name'] == 'JAVA_HOME' for c in tools['collisions'])
    assert all(c['source_path'] == 'source/Jenkinsfile' for c in tools['collisions'])
    assert all(c['span']['line'] > 0 for c in tools['collisions'])
    assert tools['collisions'] == [dataclasses.asdict(c) for c in a.tool_resolution.collisions]
    assert 'DO_NOT_DISCLOSE' not in json.dumps(tools)


def test_hostile_decoded_values_exact_in_json_safe_in_markdown(tmp_path):
    a = analysis()
    hostile = '`|\n<script>x</script>\r```\x01\u202e'
    a.tool_inventory.entries[0] = dataclasses.replace(a.tool_inventory.entries[0], installation=hostile, source_path=hostile)
    a.tool_inventory.sections[0] = dataclasses.replace(a.tool_inventory.sections[0], source_path=hostile)
    a.tool_resolution = resolve_tools(a, None)
    r = report(a)
    assert json.loads(render_json_report(r))['tools']['entries'][0]['declaration']['installation'] == hostile
    md = render_markdown_report(r)
    assert '<script>' not in md
    assert '\x01' not in md and '\u202e' not in md
    assert '&#96;' in md and '&#124;' in md
    assert not any(line.startswith('```') for line in md.splitlines())


def test_no_inventory_omits_tools_even_if_map_resolution_present(tmp_path):
    a = analyze_source("pipeline { agent any; stages { stage('B') { steps { echo 'ok' } } } }")
    a.tool_resolution = resolve_tools(a, mapped(tmp_path))
    r = report(a)
    assert 'tools' not in r
    assert '## Tools' not in render_markdown_report(r)


def test_hostile_owner_source_and_findings_are_safe_everywhere():
    from pipebridge.model import ToolOwner, Span

    a = analysis()
    hostile = '<img src=x>`|\n```\x00\u202e'
    owner = ToolOwner(hostile, Span(4, 2), 'stage')
    a.tool_inventory.entries[0] = dataclasses.replace(
        a.tool_inventory.entries[0], owners=(owner,), scope='stage', source_path=hostile)
    a.pipeline.stages[0].name = hostile
    a.tool_resolution = resolve_tools(a, None)
    r = build_report(a, hostile, None)
    r['findings'][0]['message'] = hostile
    json_before = render_json_report(r)
    md = render_markdown_report(r)
    assert render_json_report(r) == json_before
    assert '<img' not in md
    assert '\x00' not in md and '\u202e' not in md
    assert not any(line.startswith('```') for line in md.splitlines())
    assert json.loads(render_json_report(r))['tools']['entries'][0]['declaration']['owners'][0]['name'] == hostile


def test_none_resolution_api_falls_back_without_mutation():
    a = analysis()
    a.tool_resolution = None
    before = list(a.findings)
    r = report(a)
    assert r['tools']['entries'][0]['status'] == 'missing_mapping'
    assert a.tool_resolution is None
    assert a.findings == before
