"""Pipeline tools inherit into every opted-in isolated graph job."""
import json
from pathlib import Path

import pytest
import yaml

from pipebridge.analysis import analyze_source
from pipebridge.cli import main
from pipebridge.toolmap import load_tool_map
from pipebridge.workspace import load_workspace_contract
from pipebridge.workflow import generate_workflow

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / 'examples/tools-graph-live/Jenkinsfile'
MAP = ROOT / 'docs/tools-translation/maps/jdk.json'
CONTRACT = ROOT / 'examples/tools-graph-live/workspace-contract.json'


def run(tmp_path, monkeypatch, source, *, opt_in=True, contract=True, mutate_contract=None):
    monkeypatch.chdir(tmp_path)
    Path('Jenkinsfile').write_text(source)
    args = ['convert', 'Jenkinsfile', '--tool-map', str(MAP), '--output', 'out']
    if opt_in:
        args.append('--enable-tools')
    if contract:
        expected = analyze_source(source).workspace_contract_report['expected_contract']
        if mutate_contract:
            mutate_contract(expected)
        Path('workspace.json').write_text(json.dumps(expected))
        args.extend(['--workspace-contract', 'workspace.json'])
    code = main(args)
    return code, yaml.safe_load(Path('out/workflow.yml').read_text())['jobs'], json.loads(Path('out/migration-report.json').read_text())


def test_pipeline_jdk_replicates_after_checkout_before_consumers(tmp_path, monkeypatch):
    code, jobs, report = run(tmp_path, monkeypatch, FIXTURE.read_text())
    assert code == 0 and report['tools']['conversion_enabled']
    assert list(jobs) == ['prepare', 'fanout-a', 'fanout-b', 'cells', 'finish']
    assert jobs['finish']['needs'] == 'cells'
    assert set(jobs['cells']['needs']) == {'fanout-a', 'fanout-b'}
    assert jobs['cells']['strategy']['matrix']['TARGET'] == ['a', 'b']
    assert sum(j['instances'] for j in report['tools']['job_replication']) == 6
    for name, j in jobs.items():
        assert 'if' not in j
        steps = j['steps']
        assert [s['name'] for s in steps[:4]] == ['Checkout source (implicit)', 'Verify tool runner contract', 'Set up Temurin JDK (v6.0.0)', 'Verify selected Temurin JDK']
        assert steps[2]['with']['verify-signature'] == 'true'
        assert steps[2]['with']['force-download'] == 'true'
        assert ('strategy.job-index' in steps[2]['with']['settings-path']) == (name == 'cells')
        assert len([s for s in steps if s.get('id') == 'pipebridge_setup_java']) == 1
    assert Path('out/scripts/pipebridge_tools.py').is_file()


@pytest.mark.parametrize('opt_in,contract', [(False, True), (True, False), (False, False)])
def test_opt_in_and_workspace_contract_both_required(tmp_path, monkeypatch, opt_in, contract):
    code, jobs, report = run(tmp_path, monkeypatch, FIXTURE.read_text(), opt_in=opt_in, contract=contract)
    assert code == 2 and not report['tools']['conversion_enabled']
    assert 'PB-TOOLS' in report['blockers']
    assert all(j['if'] is False for j in jobs.values())
    assert not any(s.get('id') == 'pipebridge_setup_java' for j in jobs.values() for s in j['steps'])


@pytest.mark.parametrize('change', [
    lambda s: s.replace("name 'TARGET'", "name 'JAVA_HOME'"),
    lambda s: s.replace("stage('A') {", "stage('A') { tools { jdk 'Corporate Java' };"),
    lambda s: s.replace("stage('A') {", "stage('A') { agent { label 'custom' };"),
    lambda s: s.replace("stage('A') {", "stage('A') { environment { PATH = 'bad' };"),
    lambda s: s.replace("stage('A') {", "stage('A') { when { branch 'main' };"),
])
def test_graph_unsupported_cases_remain_disabled(tmp_path, monkeypatch, change):
    code, jobs, report = run(tmp_path, monkeypatch, change(FIXTURE.read_text()))
    assert code == 2 and not report['tools']['conversion_enabled']
    assert all(j['if'] is False for j in jobs.values())


def test_mismatched_contract_stays_disabled(tmp_path, monkeypatch):
    code, jobs, report = run(tmp_path, monkeypatch, FIXTURE.read_text(), mutate_contract=lambda c: c['jobs'].pop('finish'))
    assert code == 2 and 'PB-WORKSPACE-TRANSFER' in report['blockers']
    assert all(j['if'] is False for j in jobs.values())


def test_live_workflow_matches_actual_generated_graph():
    path = Path('examples/tools-graph-live')
    live = yaml.safe_load(Path('.github/workflows/tools-graph-live.yml').read_text())
    cases = [
        (path/'Jenkinsfile', Path('docs/tools-translation/maps/jdk.json'), path/'workspace-contract.json', path/'migration'),
        (Path('docs/tools-translation/fixtures/negative/matrix-inheritance.Jenkinsfile'), Path('docs/tools-translation/maps/unavailable-version.json'), path/'unavailable/workspace-contract.json', path/'unavailable/migration'),
    ]
    for source, mapping, contract, dest in cases:
        a = analyze_source(source.read_text(), source_path=str(source), tool_map=load_tool_map(mapping),
                           workspace_contract=load_workspace_contract(contract), enable_tools=True)
        assert a.tools_enabled and not a.conversion_blocked
        workflow = generate_workflow(a, source_name=source.name, output_dir=dest)
        assert workflow == (dest/'workflow.yml').read_text()
        jobs = yaml.safe_load(workflow)['jobs']
        for name, job in jobs.items():
            assert live['jobs'][name if dest == path/'migration' else 'unavailable-cells'] == job
