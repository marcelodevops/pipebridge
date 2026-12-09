"""Pure static resolution never enables conversion or executes mapped tools."""
from __future__ import annotations

import copy
import dataclasses
import importlib
import json
from pathlib import Path

import pytest
import yaml

from pipebridge.analysis import analyze_source
from pipebridge.model import EnvVar, JobNode, Span
from pipebridge.toolmap import load_tool_map
from pipebridge.workflow import generate_workflow

EXAMPLES = Path(__file__).resolve().parents[1] / 'docs/tools-translation/maps'
VALID = json.loads((EXAMPLES / 'jdk.json').read_text())


def module():
    return importlib.import_module('pipebridge.toolresolver')


def mapped(tmp_path, aliases=('Corporate Java',), version='21.0.5+11', acknowledged=True):
    data = copy.deepcopy(VALID)
    data['tools'] = [dict(data['tools'][0], installation=alias, version=version) for alias in aliases]
    data['runner_contract']['acknowledged'] = acknowledged
    path = tmp_path / 'tools.json'
    path.write_text(json.dumps(data, ensure_ascii=False))
    return load_tool_map(path)


def source(alias="'Corporate Java'", stages="stage('Build') { steps { echo 'body' } }", before='', after='', agent='any', tools_first=False):
    tools = f'tools {{ jdk {alias} }}'
    body = f'{before}\n{tools}\nstages {{ {stages} }}' if tools_first else f'{before}\nstages {{ {stages} }}\n{tools}'
    return f'pipeline {{\n agent {agent}\n{body}\n{after}\n}}'


def analyze(text):
    return analyze_source(text, source_path='source/Jenkinsfile')


def resolve(analysis, tool_map):
    return module().resolve_tools(analysis, tool_map)


def reasons(result):
    return {i.reason for i in result.issues}


def test_mapped_literal_is_only_statically_eligible(tmp_path):
    analysis = analyze(source())
    original = copy.deepcopy(analysis)
    result = resolve(analysis, mapped(tmp_path))
    assert result.static_eligible
    assert result.conversion_enabled is False
    entry, = result.entries
    assert entry.status == 'mapped'
    assert entry.declaration is analysis.tool_inventory.entries[0]
    assert entry.requested.version == '21.0.5+11'
    assert entry.requested.distribution == 'temurin'
    assert entry.requested.package == 'jdk'
    assert entry.requested.architecture == 'x64'
    assert entry.requested.adapter == 'setup-java-temurin-jdk'
    assert entry.runtime_verification == 'not_performed'
    assert result.source_sha256 == analysis.source_sha256
    assert analysis.tool_inventory == original.tool_inventory
    assert analysis.findings == original.findings
    assert analysis.pipeline == original.pipeline
    assert analysis.job_graph == original.job_graph
    assert analysis.conversion_blocked
    assert all(j['if'] is False for j in yaml.safe_load(generate_workflow(analysis))['jobs'].values())


@pytest.mark.parametrize('alias,literal', [
    (' Corporate Java ', "' Corporate Java '"), ('café', '"caf\\u00e9"'),
    ('café', "'café'"), ('JAVA', "'JAVA'"), ('java', "'java'"),
    ('21.0.5+11', "'21.0.5+11'"), ('   ', "'   '"),
])
def test_exact_decoded_names(tmp_path, alias, literal):
    result = resolve(analyze(source(literal)), mapped(tmp_path, (alias,)))
    assert result.static_eligible
    assert result.entries[0].requested.installation == alias


@pytest.mark.parametrize('alias', ["'corporate java'", "' Corporate Java'", "'Corporate Java '", "'21.0.5+11'", "'café'"])
def test_missing_pairs_have_no_fallback(tmp_path, alias):
    result = resolve(analyze(source(alias)), mapped(tmp_path))
    assert result.entries[0].status == 'missing_mapping'
    assert result.entries[0].requested is None
    assert not result.static_eligible


def test_absent_map_is_missing_mapping(tmp_path):
    result = resolve(analyze(source()), None)
    assert result.entries[0].status == 'missing_mapping'


@pytest.mark.parametrize('tools', [
    "tools {}", "tools { jdk '' }", "tools { jdk }", 'tools { jdk "$DYNAMIC" }',
    "tools { jdk 'Corporate Java' + suffix }", "tools { jdk 'Corporate Java'; jdk 'Corporate Java' }",
    "tools {}; tools { jdk 'Corporate Java' }", "tools { jdk 'Corporate Java' }; tools {}",
    "tools { maven 'Corporate Java' }", "tools { gradle 'Corporate Java' }", "tools { unknown 'Corporate Java' }",
])
def test_unsupported_or_duplicate_declarations_cannot_succeed(tmp_path, tools):
    text = source().replace("tools { jdk 'Corporate Java' }", tools)
    result = resolve(analyze(text), mapped(tmp_path))
    assert not result.static_eligible
    assert any(i.status == 'unsupported_declaration' for i in result.issues)
    assert all(e.status != 'mapped' for e in result.entries)


@pytest.mark.parametrize('stages', [
    "stage('A') { tools { jdk 'Corporate Java' }; steps { echo 'a' } }",
    "stage('A') { parallel { stage('B') { tools { jdk 'Corporate Java' }; steps { echo 'b' } } } }",
    "stage('A') { matrix { axes { axis { name 'X'; values 'a' } }; stages { stage('B') { steps { echo 'b' } } } } }",
])
def test_non_m1_scopes_and_shapes(tmp_path, stages):
    result = resolve(analyze(source(stages=stages)), mapped(tmp_path))
    assert not result.static_eligible


def test_a_single_parallel_job_is_not_legacy(tmp_path):
    analysis = analyze(source(stages="stage('Fan') { parallel { stage('Only') { steps { echo 'b' } } } }"))
    assert len(analysis.job_graph.jobs) == 1
    assert not analysis.job_graph.is_legacy_sequential
    result = resolve(analysis, mapped(tmp_path))
    assert 'non_legacy_execution' in reasons(result)
    assert not result.static_eligible


@pytest.mark.parametrize('agent', ['none', "{ label 'builder' }", "{ docker 'java:21' }"])
def test_unsupported_agents_do_not_fall_back_to_hosted(tmp_path, agent):
    result = resolve(analyze(source(agent=agent)), mapped(tmp_path))
    assert any(i.status == 'unsupported_runner' for i in result.issues)
    assert not result.static_eligible


@pytest.mark.parametrize('runs_on', ['ubuntu-24.04', ['self-hosted', 'ubuntu-latest'], ['ubuntu-latest']])
def test_actual_job_runner_must_match_exactly(tmp_path, runs_on):
    analysis = analyze(source())
    analysis.job_graph.jobs[0].runs_on = runs_on
    result = resolve(analysis, mapped(tmp_path))
    assert result.entries[0].status == 'unsupported_runner'


def test_false_acknowledgement_is_not_static_eligibility(tmp_path):
    result = resolve(analyze(source()), mapped(tmp_path, acknowledged=False))
    assert result.entries[0].status == 'unacknowledged_contract'
    assert not result.static_eligible


@pytest.mark.parametrize('field,value', [('os','windows'), ('architecture','aarch64'), ('installation','preinstalled'), ('runs_on','ubuntu-24.04')])
def test_in_memory_runner_contract_cannot_substitute(tmp_path, field, value):
    tool_map = mapped(tmp_path)
    tool_map = dataclasses.replace(tool_map, runner_contract=dataclasses.replace(tool_map.runner_contract, **{field:value}))
    assert resolve(analyze(source()), tool_map).entries[0].status == 'unsupported_runner'


def test_maven_side_effect_acknowledgement_is_required(tmp_path):
    tool_map = mapped(tmp_path)
    key = ('jdk', 'Corporate Java')
    tool_map.entries[key] = dataclasses.replace(tool_map.entries[key], maven_configuration='preserve-all-files')
    result = resolve(analyze(source()), tool_map)
    assert result.entries[0].status == 'unacknowledged_contract'


@pytest.mark.parametrize('name', ['PATH','path','Java_Home','JAVA_HOME_21_X64','java_home_other','HOME','MAVEN_ARGS','M2_HOME','MAVEN_HOME','RUNNER_TEMP','runner_tool_cache'])
@pytest.mark.parametrize('scope', ['pipeline','stage'])
def test_environment_collision_names_are_case_insensitive(tmp_path, name, scope):
    before = f"environment {{ {name} = 'literal' }}" if scope == 'pipeline' else ''
    stages = f"stage('Build') {{ environment {{ {name} = 'literal' }}; steps {{ echo 'b' }} }}" if scope == 'stage' else "stage('Build') { steps { echo 'b' } }"
    result = resolve(analyze(source(before=before, stages=stages)), mapped(tmp_path))
    assert result.entries[0].status == 'environment_collision'
    collision, = result.collisions
    assert collision.name == name
    assert collision.kind == 'environment'
    assert collision.source_path == 'source/Jenkinsfile'
    assert bool(collision.owners) is (scope == 'stage')


def test_nonreserved_names_and_shell_text_are_not_inferred(tmp_path):
    result = resolve(analyze(source(before="environment { JAVA_HOMEISH = 'safe' }", stages="stage('B') { steps { sh 'export JAVA_HOME=/custom; echo hi' } }")), mapped(tmp_path))
    assert result.static_eligible
    assert result.collisions == ()


def test_direct_credential_inventory_survives_clearing(tmp_path):
    body = "stage('Build') { steps { withCredentials([string(credentialsId: 'demo', variable: 'java_home')]) { echo 'b' } } }"
    analysis = analyze(source(stages=body))
    assert not analysis.pipeline.stages[0].steps
    assert analysis.credential_inventory.entries
    result = resolve(analysis, mapped(tmp_path))
    assert result.entries[0].status == 'environment_collision'
    collision, = result.collisions
    assert collision.name == 'java_home'
    assert collision.kind == 'credential'
    assert collision.binding_id
    assert [o.name for o in collision.owners] == ['Build']
    assert any(f.code.startswith('PB-CRED') for f in result.source_blockers)


@pytest.mark.parametrize('route', ['postlude','library'])
def test_helper_credentials_use_persistent_provenance(tmp_path, route):
    from pipebridge.librarymap import load_library_map
    helper = "def call() { withCredentials([string(credentialsId: 'demo', variable: 'JAVA_HOME')]) { echo 'bound' } }"
    text = source(stages="stage('Same') { steps { echo 'a' } }; stage('Same') { steps { buildIt() } }")
    kwargs = {}
    if route == 'postlude':
        text += '\n' + helper.replace('def call()', 'def buildIt()')
    else:
        (tmp_path/'demo/vars').mkdir(parents=True)
        (tmp_path/'demo/vars/buildIt.groovy').write_text(helper)
        map_file=tmp_path/'library.json'
        map_file.write_text(json.dumps({'schema_version':1,'libraries':{'demo':{'path':'demo'}}}))
        kwargs['library_map']=load_library_map(map_file)
        text="@Library('demo') _\n"+text
    analysis=analyze_source(text,source_path='source/Jenkinsfile',**kwargs)
    result=resolve(analysis,mapped(tmp_path))
    assert result.entries[0].status == 'environment_collision'
    collision,=result.collisions
    assert collision.call_chain
    assert collision.owners[-1].span == analysis.pipeline.stages[1].span
    assert collision.source_path


def test_diagnostic_scopes_are_not_assumed_collision_free(tmp_path):
    analysis=analyze(source(tools_first=True, before="post { always { echo 'unsupported' } }", stages="stage('B') { environment { JAVA_HOME = '/custom' }; steps { echo 'b' } }"))
    result=resolve(analysis,mapped(tmp_path))
    collision, = result.collisions
    assert collision.name == 'JAVA_HOME'
    assert collision.kind == 'environment'
    assert collision.owners[-1].span == analysis.pipeline.stages[0].span
    assert 'incomplete_analysis' in reasons(result)
    assert not result.static_eligible


def test_known_collision_is_kept_even_when_remaining_analysis_is_incomplete(tmp_path):
    analysis=analyze(source(tools_first=True, before="parameters { string(name: 'MODE', defaultValue: 'x') }", stages="stage('B') { steps { withCredentials([string(credentialsId: 'demo', variable: 'JAVA_HOME')]) { echo 'b' } } }"))
    result=resolve(analysis,mapped(tmp_path))
    assert [c.name for c in result.collisions] == ['JAVA_HOME']
    assert 'incomplete_analysis' in reasons(result)


def test_source_blockers_do_not_become_tools_findings(tmp_path):
    analysis=analyze(source(after="parameters { string(name: 'MODE', defaultValue: 'x') }"))
    original=tuple(analysis.findings)
    result=resolve(analysis,mapped(tmp_path))
    assert result.static_eligible
    assert any(f.code == 'PB-PARAM' for f in result.source_blockers)
    assert result.conversion_enabled is False
    assert tuple(analysis.findings)==original
    assert analysis.conversion_blocked


def test_tools_when_contract_remains_a_gate(tmp_path):
    result=resolve(analyze(source(stages="stage('B') { when { environment name: 'MODE', value: 'x' }; steps { echo 'b' } }")),mapped(tmp_path))
    assert 'tools_when_integration_pending' in reasons(result)
    assert not result.static_eligible


def test_unused_mappings_are_stable_and_references_are_not_usage_success(tmp_path):
    tool_map=mapped(tmp_path,('Z','Corporate Java','A'))
    analysis=analyze(source())
    first=resolve(analysis,tool_map)
    second=resolve(analysis,tool_map)
    assert first==second
    assert [u.requested.installation for u in first.unused_mappings]==['A','Z']
    assert [u.entry_pointer for u in first.unused_mappings]==['/tools/2','/tools/0']
    assert first.entries[0].entry_pointer=='/tools/1'
    assert first.map_metadata.source_path==str(tmp_path/'tools.json')
    import hashlib
    assert first.map_metadata.source_sha256==hashlib.sha256((tmp_path/'tools.json').read_bytes()).hexdigest()


def test_unavailable_exact_version_is_runtime_unverified_without_io(tmp_path,monkeypatch):
    import socket,subprocess,os
    analysis=analyze(source())
    tool_map=mapped(tmp_path,version='21.0.999+999')
    def forbidden(*args,**kwargs):
        pytest.fail('resolver attempted IO, network or execution')
    monkeypatch.setattr(Path,'open',forbidden)
    monkeypatch.setattr(socket,'socket',forbidden)
    monkeypatch.setattr(socket,'getaddrinfo',forbidden)
    monkeypatch.setattr(subprocess,'Popen',forbidden)
    monkeypatch.setattr(os,'system',forbidden)
    result=resolve(analysis,tool_map)
    assert result.static_eligible
    assert result.entries[0].requested.version=='21.0.999+999'
    assert result.entries[0].runtime_verification=='not_performed'


def test_no_tools_resolution_does_not_touch_reports(tmp_path):
    from pipebridge.reporting import build_report
    analysis=analyze("pipeline { agent any; stages { stage('B') { steps { echo 'b' } } } }")
    before=build_report(analysis,'Jenkinsfile',None)
    result=resolve(analysis,mapped(tmp_path))
    after=build_report(analysis,'Jenkinsfile',None)
    before.pop('generated_at');after.pop('generated_at')
    assert before==after
    assert result.entries==()
    assert not result.static_eligible
    assert len(result.unused_mappings)==1


def test_map_loader_retains_raw_file_provenance_and_original_array_pointers(tmp_path):
    tool_map = mapped(tmp_path, ('Z', 'Corporate Java', 'A'))
    assert tool_map.source_path == str(tmp_path / 'tools.json')
    import hashlib
    assert tool_map.source_sha256 == hashlib.sha256((tmp_path / 'tools.json').read_bytes()).hexdigest()
    assert list(tool_map.entries) == [('jdk', 'A'), ('jdk', 'Corporate Java'), ('jdk', 'Z')]
    assert tool_map.entry_pointers[('jdk', 'Z')] == '/tools/0'


@pytest.mark.parametrize('version', ['21', 'latest', '21.0.5', '25.0.1+1', '21.0.5+11\n', True])
def test_in_memory_entry_cannot_bypass_exact_version_contract(tmp_path, version):
    tool_map=mapped(tmp_path)
    key=('jdk','Corporate Java')
    tool_map.entries[key]=dataclasses.replace(tool_map.entries[key],version=version)
    result=resolve(analyze(source()),tool_map)
    assert not result.static_eligible
    assert result.entries[0].status=='unsupported_declaration'


def test_diagnostic_one_job_parallel_is_still_nonlegacy_source(tmp_path):
    analysis=analyze(source(tools_first=True, stages="stage('F') { parallel { stage('Only') { steps { echo 'b' } } } }"))
    assert len(analysis.job_graph.jobs)==1
    assert not resolve(analysis,mapped(tmp_path)).static_eligible
    assert 'non_legacy_execution' in reasons(resolve(analysis,mapped(tmp_path)))


@pytest.mark.parametrize('position', ['before', 'after'])
def test_unretained_unsupported_environment_value_is_not_safe(tmp_path, position):
    analysis=analyze(source(**{position: "environment { JAVA_HOME = credentials('demo') }"}))
    assert analysis.pipeline.env==[]
    result=resolve(analysis,mapped(tmp_path))
    assert 'incomplete_analysis' in reasons(result)
    assert not result.static_eligible


@pytest.mark.parametrize('agent', ['any', "{ label 'builder' }"])
def test_stage_agent_is_not_silently_replaced(tmp_path,agent):
    result=resolve(analyze(source(stages=f"stage('B') {{ agent {agent}; steps {{ echo 'b' }} }}")),mapped(tmp_path))
    assert not result.static_eligible
    assert any(i.status=='unsupported_runner' for i in result.issues)


def test_single_stage_declaration_has_explicit_scope_status(tmp_path):
    text=source(stages="stage('B') { tools { jdk 'Corporate Java' }; steps { echo 'b' } }").replace("\ntools { jdk 'Corporate Java' }",'')
    result=resolve(analyze(text),mapped(tmp_path))
    assert result.entries[0].status=='unsupported_scope'


@pytest.mark.parametrize('schema', [True,2])
def test_in_memory_schema_must_still_be_supported(tmp_path,schema):
    tool_map=dataclasses.replace(mapped(tmp_path),schema_version=schema)
    assert not resolve(analyze(source()),tool_map).static_eligible


def test_repeated_same_line_stages_retain_distinct_env_owners(tmp_path):
    body="stage('Same') { environment { JAVA_HOME = 'a' }; steps { echo 'a' } }; stage('Same') { environment { java_home = 'b' }; steps { echo 'b' } }"
    analysis=analyze(source(stages=body))
    result=resolve(analysis,mapped(tmp_path))
    a,b=result.collisions
    assert a.owners[-1].span==analysis.pipeline.stages[0].span
    assert b.owners[-1].span==analysis.pipeline.stages[1].span
    assert a.owners!=b.owners
    assert a.owners[-1].name==b.owners[-1].name=='Same'


@pytest.mark.parametrize('name',['PATH','HOME','MAVEN_ARGS','M2_HOME','MAVEN_HOME','RUNNER_TEMP','RUNNER_TOOL_CACHE','JAVA_HOME_21_X64'])
def test_all_credential_reserved_names_are_checked_even_for_rejected_bindings(tmp_path,name):
    text=source(stages=f"stage('B') {{ steps {{ withCredentials([string(credentialsId: 'demo', variable: '{name}')]) {{ echo 'b' }} }} }}")
    result=resolve(analyze(text),mapped(tmp_path))
    if name.startswith('RUNNER_'):
        # Rejected headers do not currently retain the variable. Do not reparse
        # them or pretend that absent evidence proves no collision.
        assert 'incomplete_analysis' in reasons(result)
        assert not result.static_eligible
    else:
        assert name in [c.name for c in result.collisions]


def test_matrix_axes_are_reserved_environment_even_though_graph_is_unsupported(tmp_path):
    analysis=analyze(source(stages="stage('M') { matrix { axes { axis { name 'JAVA_HOME'; values 'a' } }; stages { stage('B') { steps { echo 'b' } } } } }"))
    result=resolve(analysis,mapped(tmp_path))
    assert 'non_legacy_execution' in reasons(result)
    assert any(c.kind=='matrix_axis' and c.name=='JAVA_HOME' for c in result.collisions)


def test_all_persisted_credential_variables_are_checked(tmp_path):
    text=source(stages="stage('B') { steps { withCredentials([string(credentialsId: 'demo', variable: 'TOKEN')]) { echo 'b' } } }")
    analysis=analyze(text)
    original=analysis.credential_inventory.entries[0]
    # Exercise the API's persistent multi-variable contract, without parsing
    # unsupported bindings or guessing names discarded by diagnostic traversal.
    analysis.credential_inventory.entries[0]=dataclasses.replace(
        original,variable=None,variables=('TOKEN','RUNNER_TEMP','java_home'),
    )
    result=resolve(analysis,mapped(tmp_path))
    assert {c.name for c in result.collisions}=={'RUNNER_TEMP','java_home'}
    assert all(c.stage_name=='B' and c.binding_id==original.binding_id for c in result.collisions)


def test_unused_means_unreferenced_even_when_contract_is_not_acknowledged(tmp_path):
    result=resolve(analyze(source()),mapped(tmp_path,('Z','Corporate Java','A'),acknowledged=False))
    assert not result.static_eligible
    assert [u.requested.installation for u in result.unused_mappings]==['A','Z']
    assert result.entries[0].requested.installation=='Corporate Java'


def test_unicode_normalization_is_never_a_lookup_fallback(tmp_path):
    result=resolve(analyze(source("'café'")),mapped(tmp_path,('café',)))
    assert result.entries[0].status=='missing_mapping'
    assert len(result.unused_mappings)==1


def test_declaration_order_and_ownership_survive_repeated_resolution(tmp_path):
    analysis=analyze(source(stages="stage('Same') { tools { jdk 'Z' }; steps { echo 'a' } }; stage('Same') { tools { jdk 'A' }; steps { echo 'b' } }"))
    tool_map=mapped(tmp_path,('Z','A','Corporate Java'))
    first=resolve(analysis,tool_map)
    assert [e.declaration.installation for e in first.entries]==['Z','A','Corporate Java']
    assert first.entries[0].declaration.owners!=first.entries[1].declaration.owners
    assert first==resolve(analysis,tool_map)
    assert all(e.status!='mapped' for e in first.entries)


def test_in_memory_invalid_unused_mapping_cannot_hide_behind_an_exact_match(tmp_path):
    tool_map=mapped(tmp_path,('Corporate Java','Unused'))
    key=('jdk','Unused')
    tool_map.entries[key]=dataclasses.replace(tool_map.entries[key],version='latest')
    result=resolve(analyze(source()),tool_map)
    assert not result.static_eligible
    assert any(i.reason=='unsupported_mapping_target' for i in result.issues)
    assert not result.unused_mappings


@pytest.mark.parametrize('alias',['bad\nname','x'*129,'${{ secrets.NAME }}'])
def test_python_map_cannot_bypass_installation_name_bounds(tmp_path,alias):
    tool_map=mapped(tmp_path)
    entry=tool_map.entries.pop(('jdk','Corporate Java'))
    tool_map.entries[('jdk',alias)]=dataclasses.replace(entry,installation=alias)
    # A single-quoted expression-looking name is literal source data, not Groovy.
    literal="'${{ secrets.NAME }}'" if alias.startswith('${{') else json.dumps(alias)
    assert not resolve(analyze(source(literal)),tool_map).static_eligible


@pytest.mark.parametrize('name', [
    'JAVA_TOOL_OPTIONS', 'jdk_java_options', '_JAVA_OPTIONS', 'CLASSPATH',
    'BASH_ENV', 'ENV', 'PYTHONPATH', 'pythonhome', 'LD_PRELOAD',
    'GNUPGHOME', 'NODE_OPTIONS', 'NODE_TLS_REJECT_UNAUTHORIZED',
    'HTTPS_PROXY', 'SSL_CERT_FILE', 'GITHUB_WORKSPACE', 'PIPEBRIDGE_EXPECTED_JAVA',
])
@pytest.mark.parametrize('scope', ['pipeline', 'stage'])
def test_adapter_interference_is_blocked_before_enablement(tmp_path, name, scope):
    before = f"environment {{ {name} = 'literal' }}" if scope == 'pipeline' else ''
    stages = (f"stage('Build') {{ environment {{ {name} = 'literal' }}; steps {{ echo 'b' }} }}"
              if scope == 'stage' else "stage('Build') { steps { echo 'b' } }")
    result = resolve(analyze(source(before=before, stages=stages)), mapped(tmp_path))
    assert not result.static_eligible
    assert 'reserved_environment_name' in reasons(result)
    assert any(c.name == name for c in result.collisions)
