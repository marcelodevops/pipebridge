"""Tools evidence survives clearing without treating diagnostic scopes as analyzed."""
from pathlib import Path
import json

import pytest

from pipebridge.analysis import analyze_source
from pipebridge.librarymap import load_library_map
from pipebridge.toolmap import load_tool_map
from pipebridge.toolresolver import resolve_tools


@pytest.fixture
def tool_map():
    return load_tool_map(Path(__file__).resolve().parents[1] / 'docs/tools-translation/maps/jdk.json')


def pipeline(stages, before="tools { jdk 'Corporate Java' }", after=''):
    return f"pipeline {{ agent any; {before}; stages {{ {stages} }}; {after} }}"


def resolve(text, tool_map, **kwargs):
    analysis = analyze_source(text, source_path='source/Jenkinsfile', **kwargs)
    return analysis, resolve_tools(analysis, tool_map)


def reasons(result):
    return {issue.reason for issue in result.issues}


def test_early_tools_keeps_normal_bounded_analysis(tool_map):
    analysis, result = resolve(pipeline("stage('Build') { steps { echo 'body' } }"), tool_map)
    assert result.static_eligible
    assert analysis.pipeline.stages[0].end_col is not None
    assert analysis.pipeline.stages[0].steps[0].text == 'body'
    assert analysis.conversion_blocked
    assert any(f.code == 'PB-TOOLS' for f in result.source_blockers)
    assert result.conversion_enabled is False


@pytest.mark.parametrize('position', ['early', 'late'])
def test_environment_evidence_survives_cleared_source(tool_map, position):
    stages = "stage('Build') { environment { JAVA_HOME = 'literal' }; steps { echo 'b' }; post { always { echo 'stop' } } }"
    tools = "tools { jdk 'Corporate Java' }"
    text = pipeline(stages, before=tools if position == 'early' else '', after=tools if position == 'late' else '')
    analysis, result = resolve(text, tool_map)
    assert analysis.pipeline.stages[0].steps == []
    collision, = result.collisions
    assert collision.name == 'JAVA_HOME'
    assert collision.source_path == 'source/Jenkinsfile'
    assert collision.owners[-1].span == analysis.pipeline.stages[0].span
    assert not result.static_eligible


def test_diagnostic_nested_environment_keeps_qualified_same_line_owners(tool_map):
    inner = "stage('Same') { environment { PATH = 'a' }; steps { echo 'b' } }"
    text = pipeline(f"stage('Outer') {{ stages {{ {inner}; {inner} }} }}")
    _, result = resolve(text, tool_map)
    a, b = result.collisions
    assert a.name == b.name == 'PATH'
    assert [o.name for o in a.owners] == ['Outer', 'Same']
    assert a.owners[-1].span.line == b.owners[-1].span.line
    assert a.owners[-1].span.col != b.owners[-1].span.col
    assert 'incomplete_analysis' in reasons(result)


@pytest.mark.parametrize('route', ['direct', 'postlude', 'library'])
def test_credential_collision_keeps_same_line_owner_after_clearing(tmp_path, tool_map, route):
    binding = "withCredentials([string(credentialsId: 'demo', variable: 'JAVA_HOME')]) { echo 'bound' }"
    kwargs = {}
    step = binding if route == 'direct' else 'buildIt()'
    text = pipeline(f"stage('Same') {{ steps {{ echo 'a' }} }}; stage('Same') {{ steps {{ {step} }} }}")
    if route == 'postlude':
        text += '\ndef buildIt() { ' + binding + ' }'
    elif route == 'library':
        (tmp_path / 'demo/vars').mkdir(parents=True)
        (tmp_path / 'demo/vars/buildIt.groovy').write_text('def call() { ' + binding + ' }')
        map_path = tmp_path / 'libraries.json'
        map_path.write_text(json.dumps({'schema_version': 1, 'libraries': {'demo': {'path': 'demo'}}}))
        kwargs['library_map'] = load_library_map(map_path)
        text = "@Library('demo') _\n" + text
    analysis, result = resolve(text, tool_map, **kwargs)
    collision, = result.collisions
    assert collision.kind == 'credential'
    assert collision.owners[-1].span == analysis.pipeline.stages[1].span
    assert collision.binding_id == analysis.credential_inventory.entries[0].binding_id
    assert bool(collision.call_chain) is (route != 'direct')
    assert collision.source_path
    assert not result.static_eligible


@pytest.mark.parametrize('name', ['RUNNER_TEMP', 'RUNNER_TOOL_CACHE', 'PATH'])
def test_rejected_literal_header_preserves_collision_without_changing_credentials(tool_map, name):
    text = pipeline(f"stage('B') {{ steps {{ withCredentials([string(credentialsId: 'bad ', variable: '{name}')]) {{ echo 'b' }} }} }}")
    analysis, result = resolve(text, tool_map)
    collision, = result.collisions
    assert collision.name == name
    assert collision.kind == 'credential'
    assert analysis.credential_inventory.entries[0].variable is None
    assert analysis.credential_inventory.entries[0].status == 'unsupported'
    assert 'incomplete_analysis' in reasons(result)


@pytest.mark.parametrize('body', [
    "script { environment { JAVA_HOME = 'hidden' }; tools { jdk 'hidden' } }",
    "unknown { withCredentials([string(credentialsId: 'demo', variable: 'PATH')]) { echo 'hidden' } }",
])
def test_opaque_bodies_are_not_mined_and_remain_incomplete(tool_map, body):
    _, result = resolve(pipeline(f"stage('B') {{ steps {{ {body} }} }}"), tool_map)
    assert result.collisions == ()
    assert len(result.entries) == 1
    assert 'incomplete_analysis' in reasons(result)
    assert not result.static_eligible


def test_unretained_environment_value_still_has_name_and_incomplete_gate(tool_map):
    _, result = resolve(pipeline("stage('B') { steps { echo 'b' } }", after="environment { JAVA_HOME = credentials('demo') }"), tool_map)
    collision, = result.collisions
    assert collision.name == 'JAVA_HOME'
    assert collision.owners == ()
    assert 'incomplete_analysis' in reasons(result)


def test_stage_tools_continue_helper_analysis(tool_map):
    text = pipeline("stage('B') { tools { jdk 'Corporate Java' }; steps { buildIt() } }", before='')
    text += "\ndef buildIt() { withCredentials([string(credentialsId: 'demo', variable: 'PATH')]) { echo 'b' } }"
    _, result = resolve(text, tool_map)
    assert [c.name for c in result.collisions] == ['PATH']
    assert result.collisions[0].call_chain
    assert not result.static_eligible


@pytest.mark.parametrize('route', ['direct', 'postlude', 'library'])
@pytest.mark.parametrize('binding', [
    "string(credentialsId: 'demo', variable: 'RUNNER_TEMP')",
    "file(credentialsId: 'demo', variable: 'RUNNER_TOOL_CACHE')",
    "usernamePassword(credentialsId: 'bad ', usernameVariable: 'PATH', passwordVariable: 'JAVA_HOME')",
])
def test_rejected_known_headers_keep_literal_variables_in_every_route(tmp_path, tool_map, route, binding):
    body = f"withCredentials([{binding}]) {{ echo 'bound' }}"
    text = pipeline("stage('B') { steps { " + (body if route == 'direct' else 'buildIt()') + ' } }')
    kwargs = {}
    if route == 'postlude':
        text += '\ndef buildIt() { ' + body + ' }'
    elif route == 'library':
        (tmp_path / 'demo/vars').mkdir(parents=True)
        (tmp_path / 'demo/vars/buildIt.groovy').write_text('def call() { ' + body + ' }')
        map_path = tmp_path / 'libraries.json'
        map_path.write_text(json.dumps({'schema_version': 1, 'libraries': {'demo': {'path': 'demo'}}}))
        kwargs['library_map'] = load_library_map(map_path)
        text = "@Library('demo') _\n" + text
    analysis, result = resolve(text, tool_map, **kwargs)
    expected = {'PATH', 'JAVA_HOME'} if binding.startswith('usernamePassword') else {
        'RUNNER_TOOL_CACHE' if binding.startswith('file') else 'RUNNER_TEMP'}
    assert {c.name for c in result.collisions} == expected
    assert all(c.binding_id == analysis.credential_inventory.entries[0].binding_id for c in result.collisions)
    assert all(c.owners[-1].name == 'B' for c in result.collisions)
    assert all(bool(c.call_chain) is (route != 'direct') for c in result.collisions)
    assert 'incomplete_analysis' in reasons(result)


@pytest.mark.parametrize('route', ['postlude', 'library'])
def test_early_tools_expands_collision_free_helpers(tmp_path, tool_map, route):
    text = pipeline("stage('B') { steps { buildIt() } }")
    kwargs = {}
    if route == 'postlude':
        text += "\ndef buildIt() { sh 'export JAVA_HOME=/user; echo body' }"
    else:
        (tmp_path / 'demo/vars').mkdir(parents=True)
        (tmp_path / 'demo/vars/buildIt.groovy').write_text("def call() { sh 'export JAVA_HOME=/user; echo body' }")
        map_path = tmp_path / 'libraries.json'
        map_path.write_text(json.dumps({'schema_version': 1, 'libraries': {'demo': {'path': 'demo'}}}))
        kwargs['library_map'] = load_library_map(map_path)
        text = "@Library('demo') _\n" + text
    analysis, result = resolve(text, tool_map, **kwargs)
    assert result.static_eligible
    assert result.collisions == ()
    assert analysis.library_inventory.calls[0].status == 'resolved'
    assert analysis.pipeline.stages[0].steps


def test_collisions_do_not_depend_on_retained_stage_objects(tool_map):
    text = pipeline("stage('Same') { environment { JAVA_HOME = 'a' }; steps { withCredentials([string(credentialsId: 'demo', variable: 'PATH')]) { echo 'b' } } }")
    analysis = analyze_source(text, source_path='source/Jenkinsfile')
    owner_span = analysis.pipeline.stages[0].span
    analysis.pipeline.stages.clear()
    result = resolve_tools(analysis, tool_map)
    assert {c.name for c in result.collisions} == {'JAVA_HOME', 'PATH'}
    assert all(c.owners[-1].span == owner_span for c in result.collisions)
    assert all(c.source_path == 'source/Jenkinsfile' for c in result.collisions)


def test_opaque_steps_cannot_qualify_even_with_a_normal_stage_closing_span(tool_map):
    text = pipeline("stage('B') { failFast true; steps { script { unknownHelper() } } }")
    analysis, result = resolve(text, tool_map)
    assert analysis.pipeline.stages[0].end_line is not None
    assert 'incomplete_analysis' in reasons(result)
    assert not result.static_eligible


@pytest.mark.parametrize('binding', [
    "string(credentialsId: 'demo', variable: 'PATH' + suffix)",
    "string(credentialsId: 'demo', variable: \"$PATH\")",
    "unknown(credentialsId: 'demo', variable: 'PATH')",
    "string(credentialsId: 'demo', variable: 'PATH'), string(credentialsId: 'other', variable: 'JAVA_HOME')",
])
def test_rejected_nonliteral_or_unknown_headers_are_not_mined(tool_map, binding):
    _, result = resolve(pipeline(f"stage('B') {{ steps {{ withCredentials([{binding}]) {{ echo 'b' }} }} }}"), tool_map)
    assert result.collisions == ()
    assert 'incomplete_analysis' in reasons(result)
    assert not result.static_eligible
