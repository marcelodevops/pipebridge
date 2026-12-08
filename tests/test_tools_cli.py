"""CLI tools drafts stay disabled and participate in transactional output safety."""
import json
from pathlib import Path

import pytest
import yaml

from pipebridge.cli import main

ROOT = Path(__file__).resolve().parents[1]
MAP = ROOT / 'docs/tools-translation/maps/jdk.json'
SOURCE = "pipeline { agent any; tools { jdk 'Corporate Java' }; stages { stage('Build') { steps { checkout scm; sh 'java -version' } } } }"


def prepare(tmp_path, monkeypatch, source=SOURCE):
    monkeypatch.chdir(tmp_path)
    Path('Jenkinsfile').write_text(source)
    Path('tools.json').write_bytes(MAP.read_bytes())


def test_analyze_with_map_is_static_and_writes_nothing(tmp_path, monkeypatch, capsys):
    prepare(tmp_path, monkeypatch)
    assert main(['analyze', 'Jenkinsfile', '--tool-map', 'tools.json', '--format', 'json']) == 2
    report = json.loads(capsys.readouterr().out)
    assert report['tools']['static_eligible'] is True
    assert report['tools']['conversion_enabled'] is False
    assert 'PB-TOOLS' in report['blockers']
    assert set(p.name for p in tmp_path.iterdir()) == {'Jenkinsfile', 'tools.json'}


@pytest.mark.parametrize('command', ['analyze', 'convert'])
@pytest.mark.parametrize('bad', [b'{}', b'{"secret": "DONT_ECHO"}', b'\xff', b'[' * 9])
def test_bad_explicit_maps_fail_before_output_changes(tmp_path, monkeypatch, capsys, command, bad):
    prepare(tmp_path, monkeypatch)
    Path('tools.json').write_bytes(bad)
    Path('out').mkdir()
    Path('out/workflow.yml').write_text('original')
    args = [command, 'Jenkinsfile', '--tool-map', 'tools.json']
    if command == 'convert':
        args += ['--output', 'out', '--force']
    assert main(args) == 1
    result = capsys.readouterr()
    assert not result.out
    assert 'DONT_ECHO' not in result.err and 'Traceback' not in result.err
    assert Path('out/workflow.yml').read_text() == 'original'
    assert [p.name for p in Path('out').iterdir()] == ['workflow.yml']


def test_tools_conversion_emits_disabled_candidate_in_checkout_order(tmp_path, monkeypatch, capsys):
    prepare(tmp_path, monkeypatch)
    assert main(['convert', 'Jenkinsfile', '--tool-map', 'tools.json', '--output', 'out']) == 2
    capsys.readouterr()
    workflow = yaml.safe_load(Path('out/workflow.yml').read_text())
    assert all(job['if'] is False for job in workflow['jobs'].values())
    steps = workflow['jobs']['migrated-pipeline']['steps']
    checkouts = [i for i,s in enumerate(steps) if s.get('uses','').startswith('actions/checkout@')]
    setup = next(i for i,s in enumerate(steps) if s.get('uses','').startswith('actions/setup-java@'))
    assert len(checkouts) == 2 and checkouts[0] < setup < checkouts[1]
    assert steps[setup]['uses'] == 'actions/setup-java@dd06d9cba3e5552c54d9f8ea23572deb30010f7c'
    assert steps[setup]['with']['java-version'] == '21.0.5+11.0.LTS'
    assert Path('out/scripts/pipebridge_tools.py').is_file()
    report = json.loads(Path('out/migration-report.json').read_text())
    assert report['exit_code'] == 2 and report['tools']['runtime_verification'] == 'not_performed'
    finding = next(f for f in report['findings'] if f['code'] == 'PB-TOOLS')
    assert 'pending' in finding['message'] and 'runtime' in finding['message']


@pytest.mark.parametrize('source', [SOURCE.replace("'Corporate Java'", "'Missing'"), SOURCE.replace('tools {', 'tools { maven \'M\';'), SOURCE.replace("steps { checkout", "when { environment name: 'X', value: 'yes' }; steps { checkout")])
def test_unsupported_candidates_emit_no_verifier(tmp_path, monkeypatch, capsys, source):
    prepare(tmp_path, monkeypatch, source)
    assert main(['convert','Jenkinsfile','--tool-map','tools.json','--output','out']) == 2
    capsys.readouterr()
    assert not Path('out/scripts/pipebridge_tools.py').exists()
    workflow = yaml.safe_load(Path('out/workflow.yml').read_text())
    assert all(j['if'] is False for j in workflow['jobs'].values())
    assert 'actions/setup-java@' not in Path('out/workflow.yml').read_text()


@pytest.mark.parametrize('target', ['workflow.yml','migration-report.md','migration-report.json','scripts/pipebridge_tools.py'])
def test_tool_map_symlink_alias_is_protected(tmp_path, monkeypatch, capsys, target):
    prepare(tmp_path, monkeypatch)
    output = Path('out') / target
    output.parent.mkdir(parents=True, exist_ok=True)
    output.symlink_to(Path('tools.json').resolve())
    original = Path('tools.json').read_bytes()
    assert main(['convert','Jenkinsfile','--tool-map','tools.json','--output','out','--force']) == 1
    error = capsys.readouterr().err
    assert 'protected' in error or 'escapes' in error
    assert Path('tools.json').read_bytes() == original
    assert output.is_symlink()


def test_verifier_overwrite_refusal_and_force_preserve_unrelated(tmp_path, monkeypatch, capsys):
    prepare(tmp_path, monkeypatch)
    Path('out/scripts').mkdir(parents=True)
    Path('out/scripts/pipebridge_tools.py').write_text('old')
    Path('out/keep.txt').write_text('keep')
    args = ['convert','Jenkinsfile','--tool-map','tools.json','--output','out']
    assert main(args) == 1
    assert Path('out/scripts/pipebridge_tools.py').read_text() == 'old'
    assert not Path('out/workflow.yml').exists()
    assert main(args+['--force']) == 2
    assert Path('out/scripts/pipebridge_tools.py').read_text() != 'old'
    assert Path('out/keep.txt').read_text() == 'keep'


@pytest.mark.parametrize('output', ['../escape', '/tmp/pipebridge-disallowed-tools-output'])
def test_candidate_scripts_require_contained_relative_output(tmp_path, monkeypatch, capsys, output):
    prepare(tmp_path, monkeypatch)
    assert main(['convert','Jenkinsfile','--tool-map','tools.json','--output',output]) == 1
    assert 'relative' in capsys.readouterr().err


def test_verifier_symlink_parent_escape_rejected(tmp_path, monkeypatch, capsys):
    prepare(tmp_path, monkeypatch)
    Path('outside').mkdir()
    Path('out').mkdir()
    Path('out/scripts').symlink_to(Path('outside').resolve(), target_is_directory=True)
    assert main(['convert','Jenkinsfile','--tool-map','tools.json','--output','out','--force']) == 1
    assert 'escapes' in capsys.readouterr().err
    assert not list(Path('outside').iterdir())


def test_valid_unused_cli_map_leaves_no_tools_bytes_identical(tmp_path, monkeypatch, capsys):
    from pipebridge import reporting
    from tests.test_tools_compatibility import FixedTime
    prepare(tmp_path, monkeypatch, SOURCE.replace("tools { jdk 'Corporate Java' };",''))
    monkeypatch.setattr(reporting.datetime,'datetime',FixedTime)
    args=['convert','Jenkinsfile','--output','out']
    assert main(args) == 0
    capsys.readouterr()
    before={p.relative_to('out'):p.read_bytes() for p in Path('out').rglob('*') if p.is_file()}
    assert main(args+['--tool-map','tools.json','--force']) == 0
    capsys.readouterr()
    after={p.relative_to('out'):p.read_bytes() for p in Path('out').rglob('*') if p.is_file()}
    assert before == after


def test_verifier_participates_in_complete_transaction_rollback(tmp_path, monkeypatch, capsys):
    import os
    prepare(tmp_path, monkeypatch)
    assert main(['convert','Jenkinsfile','--tool-map','tools.json','--output','out']) == 2
    capsys.readouterr()
    before={p:p.read_bytes() for p in Path('out').rglob('*') if p.is_file()}
    Path('out/keep').write_text('unrelated')
    real_replace=os.replace
    def fail_verifier_commit(src, dst):
        if str(dst).endswith('scripts/pipebridge_tools.py') and str(src).endswith('.tmp'):
            raise OSError('controlled verifier commit failure')
        return real_replace(src,dst)
    monkeypatch.setattr(os,'replace',fail_verifier_commit)
    assert main(['convert','Jenkinsfile','--tool-map','tools.json','--output','out','--force']) == 1
    assert 'rolled back completely' in capsys.readouterr().err
    assert all(p.read_bytes() == content for p,content in before.items())
    assert Path('out/keep').read_text() == 'unrelated'
    assert not [p for p in Path('out').rglob('*') if p.suffix in ('.tmp','.bak')]


def test_safe_credentials_only_reach_original_consumers(tmp_path, monkeypatch, capsys):
    prepare(tmp_path, monkeypatch, SOURCE.replace("checkout scm; sh 'java -version'", "withCredentials([string(credentialsId: 'demo', variable: 'TOKEN')]) { sh 'java -version' }"))
    Path('credentials.json').write_text(json.dumps({'schema_version':1,'credentials':{'demo':{'secret':'DEMO_TOKEN'}}}))
    assert main(['convert','Jenkinsfile','--tool-map','tools.json','--credential-map','credentials.json','--secrets-ready','--output','out']) == 2
    capsys.readouterr()
    job=yaml.safe_load(Path('out/workflow.yml').read_text())['jobs']['migrated-pipeline']
    setup=next(i for i,s in enumerate(job['steps']) if s.get('uses','').startswith('actions/setup-java@'))
    assert all('TOKEN' not in s.get('env',{}) for s in job['steps'][:setup+2])
    consumer=next(s for s in job['steps'] if 'java -version' in s.get('run',''))
    assert consumer['env']['TOKEN'] == '${{ secrets.DEMO_TOKEN }}'


def test_source_alias_is_never_workflow_code(tmp_path, monkeypatch, capsys):
    alias='evil` | <script> & ; $(touch PWNED)'
    prepare(tmp_path, monkeypatch, SOURCE.replace('Corporate Java',alias))
    data=json.loads(Path('tools.json').read_text());data['tools'][0]['installation']=alias
    Path('tools.json').write_text(json.dumps(data))
    assert main(['convert','Jenkinsfile','--tool-map','tools.json','--output','out']) == 2
    capsys.readouterr()
    workflow=Path('out/workflow.yml').read_text()
    assert alias not in workflow and not Path('PWNED').exists()
    assert json.loads(Path('out/migration-report.json').read_text())['tools']['entries'][0]['declaration']['installation'] == alias


@pytest.mark.parametrize('command', ['analyze','convert'])
def test_invalid_map_is_rejected_even_without_tools(tmp_path, monkeypatch, capsys, command):
    prepare(tmp_path, monkeypatch, SOURCE.replace("tools { jdk 'Corporate Java' };",''))
    Path('tools.json').write_text('{"schema_version":true}')
    args=[command,'Jenkinsfile','--tool-map','tools.json']
    if command=='convert':
        args+=['--output','out']
    assert main(args) == 1
    assert not Path('out').exists()
    assert 'tool map' in capsys.readouterr().err


def test_no_map_reports_missing_mapping_and_emits_no_adapter(tmp_path, monkeypatch, capsys):
    prepare(tmp_path, monkeypatch)
    assert main(['convert','Jenkinsfile','--output','out']) == 2
    capsys.readouterr()
    tools=json.loads(Path('out/migration-report.json').read_text())['tools']
    assert tools['entries'][0]['status']=='missing_mapping'
    assert not Path('out/scripts/pipebridge_tools.py').exists()


def test_output_directory_expression_is_inert_data(tmp_path, monkeypatch, capsys):
    prepare(tmp_path, monkeypatch)
    output='draft ${{ inputs.untrusted }}'
    assert main(['convert','Jenkinsfile','--tool-map','tools.json','--output',output]) == 2
    capsys.readouterr()
    steps=yaml.safe_load((Path(output)/'workflow.yml').read_text())['jobs']['migrated-pipeline']['steps']
    for step in steps:
        if 'PIPEBRIDGE_TOOL_SCRIPT' in step.get('env',{}):
            assert step['env']['PIPEBRIDGE_TOOL_SCRIPT']=="draft ${{ '${{' }} inputs.untrusted }}/scripts/pipebridge_tools.py"
            assert 'inputs.untrusted' not in step['run']
