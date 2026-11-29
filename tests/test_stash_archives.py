"""Cross-job transport: real emitted commands, isolated workspaces, opaque archive copies."""
import io
import json
import os
import re
import runpy
import shutil
import stat
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest
import yaml

from pipebridge.analysis import analyze_source
from pipebridge.cli import main
from pipebridge.model import Step, Stage, Span, Pipeline, JobNode, JobGraph
from pipebridge.stash import assign_artifact_names, validate_graph_stashes, STASH_HELPER_SOURCE, UNSTASH_HELPER_SOURCE
from pipebridge.stasharchive import with_archive_mode
from pipebridge.workspace import load_workspace_contract
from pipebridge.workflow import generate_workflow

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / 'examples/parallel-matrix/success'


def helpers(base):
    base.mkdir(parents=True, exist_ok=True)
    result = {}
    for mode, source in [('stash', STASH_HELPER_SOURCE), ('unstash', UNSTASH_HELPER_SOURCE)]:
        path = base / (mode + '.py')
        path.write_text(with_archive_mode(source, mode))
        result[mode] = path
    return result


def environment(base, job='test'):
    workspace = base / job / 'workspace'
    workspace.mkdir(parents=True, exist_ok=True)
    rt = base / 'runner-temp'
    rt.mkdir(exist_ok=True)
    return {**os.environ, 'GITHUB_WORKSPACE': str(workspace), 'RUNNER_TEMP': str(rt),
            'PIPEBRIDGE_STASH_ROOT': str(rt / ('pipebridge-1-1-' + job))}


def call(helper, env, *args):
    return subprocess.run([sys.executable, str(helper), *args], env=env, cwd=env['GITHUB_WORKSPACE'], capture_output=True, text=True, timeout=10)


def download(env, archive):
    staging = Path(env['PIPEBRIDGE_STASH_ROOT']) / 'unstash-archive/bundle'
    staging.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(archive, staging / 'stash.tar.gz')
    return staging


def make_tar(path, entries):
    with tarfile.open(path, 'w:gz') as tf:
        for name, kind, data in entries:
            info = tarfile.TarInfo(name)
            info.type = kind
            if kind == tarfile.REGTYPE:
                info.size = len(data)
            info.linkname = '/outside/sentinel' if kind in (tarfile.SYMTYPE, tarfile.LNKTYPE) else ''
            tf.addfile(info, io.BytesIO(data) if kind == tarfile.REGTYPE else None)


def test_archive_roundtrip_modes_paths_hidden_excludes_local_and_repeat(tmp_path):
    h = helpers(tmp_path / 'helpers')
    producer = environment(tmp_path, 'producer')
    ws = Path(producer['GITHUB_WORKSPACE'])
    (ws / 'dist/.hidden').mkdir(parents=True)
    (ws / 'dist/app.bin').write_bytes(b'#!/bin/sh\nprintf payload')
    (ws / 'dist/app.bin').chmod(0o6755)
    (ws / 'dist/.hidden/config').write_bytes(b'private-dotfile')
    (ws / 'dist/drop.tmp').mkdir()
    (ws / 'dist/drop.tmp/ignored').write_text('excluded')
    result = call(h['stash'], producer, '--archive', '--keep-local', 'bundle', 'dist/**', 'dist/drop.tmp/**')
    assert result.returncode == 0, result.stderr
    archive = Path(producer['PIPEBRIDGE_STASH_ROOT']) / 'stash-archive/bundle/stash.tar.gz'
    with tarfile.open(archive) as tf:
        assert tf.getnames() == ['dist/.hidden/config', 'dist/app.bin']
        assert tf.getmember('dist/app.bin').mode == 0o755
    shutil.rmtree(ws / 'dist')
    assert call(h['unstash'], producer, 'bundle').returncode == 0
    assert (ws / 'dist/app.bin').read_bytes().endswith(b'payload')
    for job in ['consumer-a', 'consumer-b']:
        consumer = environment(tmp_path, job)
        for _ in range(2):
            stage = download(consumer, archive)
            restored = call(h['unstash'], consumer, '--archive', 'bundle')
            assert restored.returncode == 0, restored.stderr
            assert not stage.exists()
            target = Path(consumer['GITHUB_WORKSPACE']) / 'dist/app.bin'
            assert target.stat().st_mode & 0o7777 == 0o755
            assert subprocess.check_output([str(target)]) == b'payload'
            assert not (target.parent / 'drop.tmp').exists()
            assert (target.parent / '.hidden/config').read_bytes() == b'private-dotfile'


@pytest.mark.parametrize('bad', [
    ('../outside', tarfile.REGTYPE, b'x'), ('/absolute', tarfile.REGTYPE, b'x'),
    ('a//b', tarfile.REGTYPE, b'x'), ('a/./b', tarfile.REGTYPE, b'x'),
    ('a\\b', tarfile.REGTYPE, b'x'), ('link', tarfile.SYMTYPE, b''),
    ('hard', tarfile.LNKTYPE, b''), ('fifo', tarfile.FIFOTYPE, b''),
    ('device', tarfile.CHRTYPE, b''), ('directory', tarfile.DIRTYPE, b''),
    ('aaa', tarfile.REGTYPE, b'duplicate'), ('aaa/child', tarfile.REGTYPE, b'collision'),
])
def test_archive_rejects_all_invalid_members_before_writes(tmp_path, bad):
    h = helpers(tmp_path / 'helpers')
    env = environment(tmp_path)
    ws = Path(env['GITHUB_WORKSPACE'])
    (ws / 'aaa').write_bytes(b'original')
    path = tmp_path / 'bad.tar.gz'
    make_tar(path, [('aaa', tarfile.REGTYPE, b'changed'), bad])
    download(env, path)
    proc = call(h['unstash'], env, '--archive', 'bundle')
    assert proc.returncode == 2, proc.stderr
    assert list(ws.iterdir()) == [ws / 'aaa']
    assert (ws / 'aaa').read_bytes() == b'original'


@pytest.mark.parametrize('dest', ['symlink-parent', 'symlink-leaf', 'file-parent', 'directory-leaf', 'fifo-leaf'])
def test_archive_destination_prevalidation_preserves_valid_sibling(tmp_path, dest):
    h = helpers(tmp_path / 'helpers')
    env = environment(tmp_path)
    ws = Path(env['GITHUB_WORKSPACE'])
    outside = tmp_path / 'outside'
    outside.mkdir()
    (outside / 'sentinel').write_text('untouched')
    (ws / 'aaa').write_text('original')
    if dest == 'symlink-parent':
        (ws / 'zzz').symlink_to(outside, target_is_directory=True)
        bad_path = 'zzz/sentinel'
    elif dest == 'symlink-leaf':
        (ws / 'zzz').symlink_to(outside / 'sentinel')
        bad_path = 'zzz'
    elif dest == 'file-parent':
        (ws / 'zzz').write_text('file')
        bad_path = 'zzz/sentinel'
    elif dest == 'directory-leaf':
        (ws / 'zzz').mkdir()
        bad_path = 'zzz'
    else:
        os.mkfifo(ws / 'zzz')
        bad_path = 'zzz'
    archive = tmp_path / 'bad.tar.gz'
    make_tar(archive, [('aaa', tarfile.REGTYPE, b'changed'), (bad_path, tarfile.REGTYPE, b'bad')])
    download(env, archive)
    result = call(h['unstash'], env, '--archive', 'bundle')
    assert result.returncode == 2
    assert (ws / 'aaa').read_text() == 'original'
    assert (outside / 'sentinel').read_text() == 'untouched'


@pytest.mark.parametrize('case', ['symlink-file', 'symlink-dir', 'fifo', 'empty'])
def test_archive_selection_failure_creates_no_archive(tmp_path, case):
    h = helpers(tmp_path / 'helpers')
    env = environment(tmp_path)
    ws = Path(env['GITHUB_WORKSPACE'])
    (ws / 'dist').mkdir()
    if case == 'symlink-file':
        (ws / 'dist/link').symlink_to(tmp_path / 'missing')
    elif case == 'symlink-dir':
        outside = tmp_path / 'outside'
        outside.mkdir()
        (outside / 'file').write_text('sentinel')
        (ws / 'dist/link').symlink_to(outside, target_is_directory=True)
    elif case == 'fifo':
        os.mkfifo(ws / 'dist/fifo')
    result = call(h['stash'], env, '--archive', 'bundle', 'dist/**')
    assert result.returncode == (1 if case == 'empty' else 2), result.stderr
    assert not (Path(env['PIPEBRIDGE_STASH_ROOT']) / 'stash-archive/bundle').exists()


@pytest.mark.parametrize('kind', ['not-gzip', 'truncated', 'crc'])
def test_corrupt_archives_leave_workspace_untouched(tmp_path, kind):
    h = helpers(tmp_path / 'helpers')
    env = environment(tmp_path)
    ws = Path(env['GITHUB_WORKSPACE'])
    (ws / 'aaa').write_bytes(b'original')
    path = tmp_path / 'archive'
    make_tar(path, [('aaa', tarfile.REGTYPE, b'changed')])
    data = bytearray(path.read_bytes())
    if kind == 'not-gzip': data = b'invalid gzip'
    elif kind == 'truncated': data = data[:len(data)//2]
    else: data[-8] ^= 0xff
    path.write_bytes(data)
    stage = download(env, path)
    result = call(h['unstash'], env, '--archive', 'bundle')
    assert result.returncode == 2, result.stderr
    assert 'corrupt or unreadable' in result.stderr
    assert (ws / 'aaa').read_bytes() == b'original'
    assert not stage.exists()
    assert not list(ws.rglob('.pipebridge-unstash-*.tmp'))


def test_injected_payload_error_keeps_prior_commits_and_failing_original(tmp_path, monkeypatch, capsys):
    h = helpers(tmp_path / 'helpers')
    env = environment(tmp_path)
    for key in ['GITHUB_WORKSPACE', 'RUNNER_TEMP', 'PIPEBRIDGE_STASH_ROOT']:
        monkeypatch.setenv(key, env[key])
    ws = Path(env['GITHUB_WORKSPACE'])
    (ws / 'bbb').write_bytes(b'original-b')
    archive = tmp_path / 'archive'
    make_tar(archive, [('aaa', tarfile.REGTYPE, b'new-a'), ('bbb', tarfile.REGTYPE, b'new-b'), ('ccc', tarfile.REGTYPE, b'new-c')])
    staging = download(env, archive)
    module = runpy.run_path(str(h['unstash']))
    original = tarfile.TarFile.extractfile
    class BrokenStream(io.BytesIO):
        def read(self, *args):
            raise EOFError('injected truncated payload')
    def failing(self, member):
        if member.name == 'bbb': return BrokenStream()
        return original(self, member)
    monkeypatch.setattr(tarfile.TarFile, 'extractfile', failing)
    assert module['archive_main'](['--archive', 'bundle'], 'unstash') == 1
    assert (ws / 'aaa').read_bytes() == b'new-a'
    assert (ws / 'bbb').read_bytes() == b'original-b'
    assert not (ws / 'ccc').exists()
    assert not list(ws.rglob('.pipebridge-unstash-*.tmp'))
    assert not staging.exists()
    assert 'failed restoring' in capsys.readouterr().err


def test_artifact_names_detect_prefix_and_full_collisions():
    names = ['app.bin', 'app_bin']
    allocated = assign_artifact_names(names)
    assert len(set(allocated.values())) == 2
    prefixes = lambda s: 'a'*12 + ('bbbb' if s == names[0] else 'cccc') + 'd'*48
    extended = assign_artifact_names(names, digest=prefixes)
    assert all(len(v.rsplit('-', 1)[1]) == 16 for v in extended.values())
    fallback = assign_artifact_names(names, digest=lambda s: 'a'*64)
    assert len(set(fallback.values())) == 2
    assert fallback[names[1]].endswith('-2')
    assert max(map(len, fallback.values())) <= 128


def test_graph_validation_reaches_fixed_point_when_producer_stage_is_cleared():
    # Consumer appears before the upstream producer in graph storage: order must not authorize a cleared producer.
    a = Stage('A', Span(1,1), steps=[Step('stash', 'x', Span(2,1)), Step('unstash', 'missing', Span(3,1))])
    b = Stage('B', Span(4,1), steps=[Step('unstash','x',Span(5,1)), Step('stash','y',Span(6,1))])
    c = Stage('C', Span(7,1), steps=[Step('unstash','y',Span(8,1))])
    graph = JobGraph([JobNode('c','C','sequential',needs=['b'],stages=[c]), JobNode('b','B','sequential',needs=['a'],stages=[b]), JobNode('a','A','sequential',stages=[a])],False)
    findings = validate_graph_stashes(Pipeline(Span(1,1), has_parallel=True), graph)
    assert sum(f.code == 'PB-STASH-MISSING' for f in findings) == 3
    assert all(st.blocked and not st.steps for st in [a,b,c])


def test_generated_workflow_transports_only_archives_across_isolated_jobs(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    jf = EXAMPLE / 'build-parallel-package.Jenkinsfile'
    contract = EXAMPLE / 'build-parallel-package.workspace-contract.json'
    assert main(['convert',str(jf),'--workspace-contract',str(contract),'--output','migration']) == 0
    workflow_text = (tmp_path / 'migration/workflow.yml').read_text()
    jobs = yaml.safe_load(workflow_text)['jobs']
    artifacts = {}
    results = {}
    for job_id, job in jobs.items():
        env = environment(tmp_path, job_id)
        workspace = Path(env['GITHUB_WORKSPACE'])
        shutil.copytree(tmp_path / 'migration', workspace / 'migration')
        stale = Path(env['RUNNER_TEMP']) / 'pipebridge-old-attempt'
        stale.mkdir(exist_ok=True)
        (stale / 'sentinel').write_text('stale')
        context = {'runner.temp':env['RUNNER_TEMP'], 'github.run_id':'1', 'github.run_attempt':'1', 'github.job':job_id}
        def expand(value):
            return re.sub(r'\$\{\{\s*([a-z_.]+)\s*\}\}', lambda m: context[m[1]], value)
        job_env = {**env, **job.get('env',{})}
        for step in job['steps']:
            if step.get('uses','').startswith('actions/checkout@'): continue
            if step.get('uses','').startswith('actions/upload-artifact@'):
                assert step['with']['retention-days'] == 1
                artifact = tmp_path / (step['with']['name'] + '.tar.gz')
                shutil.copyfile(expand(step['with']['path']), artifact)
                artifacts[step['with']['name']] = artifact
                continue
            if step.get('uses','').startswith('actions/download-artifact@'):
                dest = Path(expand(step['with']['path']))
                dest.mkdir(parents=True)
                shutil.copyfile(artifacts[step['with']['name']], dest/'stash.tar.gz')
                continue
            step_env = {**job_env, **{k:expand(v) for k,v in step.get('env',{}).items()}}
            result = subprocess.run(['bash','--noprofile','--norc','-eo','pipefail','-c',step['run']],env=step_env,cwd=workspace,capture_output=True,text=True,timeout=10)
            assert result.returncode == 0, result.stderr
        assert (stale/'sentinel').read_text() == 'stale'
        assert not Path(env['PIPEBRIDGE_STASH_ROOT']).exists()
        results[job_id] = workspace
    assert len(artifacts) == 1
    assert (results['verify-unit-tests']/'dist/app.bin').read_bytes() == (results['build']/'dist/app.bin').read_bytes()
    assert (results['package']/'dist/app.tar.gz').is_file()
    analysis = analyze_source(jf.read_text(),workspace_contract=load_workspace_contract(contract))
    assert not analysis.has_blockers
    assert sum(f.code == 'PB-ASSUME-ARTIFACT-STASH' for f in analysis.findings) == 1


def test_helpers_credentials_and_stash_provenance_survive_lowering(tmp_path, monkeypatch):
    from pipebridge.credentials import load_credential_map
    monkeypatch.chdir(tmp_path)
    source = '''pipeline {
 agent any
 stages {
  stage('Build') { steps { packageIt('v1') } }
  stage('Verify') { parallel {
   stage('Unit') { steps { unstash 'bundle'; echo 'ok' } }
   stage('Lint') { steps { echo 'lint' } }
  } }
 }
}
def packageIt(String version) {
 withCredentials([string(credentialsId: 'token', variable: 'TOKEN')]) {
  sh "mkdir -p dist && test -n \\$TOKEN && printf '%s' '${version}' > dist/file"
 }
 stash name: 'bundle', includes: 'dist/**'
}
'''
    jf = tmp_path / 'Jenkinsfile'
    jf.write_text(source)
    mapping = tmp_path / 'credentials.json'
    mapping.write_text(json.dumps({'schema_version':1,'credentials':{'token':{'secret':'TOKEN_GH'}}}))
    initial = analyze_source(source, source_path=str(jf), credential_map=load_credential_map(mapping), secrets_ready=True)
    contract = tmp_path/'contract.json'
    contract.write_text(json.dumps(initial.workspace_contract_report['expected_contract']))
    assert main(['convert',str(jf),'--credential-map',str(mapping),'--workspace-contract',str(contract),'--output','migration']) == 2
    disabled = yaml.safe_load(Path('migration/workflow.yml').read_text())
    assert all(j['if'] is False for j in disabled['jobs'].values())
    assert main(['convert',str(jf),'--credential-map',str(mapping),'--workspace-contract',str(contract),'--secrets-ready','--force','--output','migration']) == 0
    workflow = yaml.safe_load(Path('migration/workflow.yml').read_text())
    bound = [step for job in workflow['jobs'].values() for step in job['steps'] if 'TOKEN' in step.get('env',{})]
    assert len(bound) == 1 and bound[0]['env']['TOKEN'] == '${{ secrets.TOKEN_GH }}'
    assert not any('TOKEN' in job.get('env',{}) for job in workflow['jobs'].values())
    a = analyze_source(source,source_path=str(jf),credential_map=load_credential_map(mapping),secrets_ready=True,workspace_contract=load_workspace_contract(contract))
    finding = next(f for f in a.findings if f.code == 'PB-ASSUME-ARTIFACT-STASH')
    assert finding.source_path == str(jf)
    assert finding.call_chain and 'packageIt' in finding.call_chain[0]
    assert finding.line == 15


def test_cross_job_artifacts_do_not_enable_without_workspace_contract():
    source = (EXAMPLE / 'build-parallel-package.Jenkinsfile').read_text()
    a = analyze_source(source)
    assert a.has_blockers
    assert 'PB-WORKSPACE-TRANSFER' in [f.code for f in a.findings]
    jobs = yaml.safe_load(generate_workflow(a))['jobs']
    assert all(j['if'] is False for j in jobs.values())
    assert any('actions/upload-artifact@' in s.get('uses','') for j in jobs.values() for s in j['steps'])


def test_non_ancestor_producer_is_rejected():
    producer = Stage('Producer',Span(1,1),steps=[Step('stash','bundle',Span(2,1))])
    consumer = Stage('Consumer',Span(3,1),steps=[Step('unstash','bundle',Span(4,1))])
    graph = JobGraph([JobNode('a','A','parallel-branch',stages=[producer]),JobNode('b','B','parallel-branch',stages=[consumer])],False)
    findings = validate_graph_stashes(Pipeline(Span(1,1),has_parallel=True),graph)
    assert any(f.code == 'PB-STASH-MISSING' for f in findings)
    assert consumer.blocked and not consumer.steps


def test_archive_outputs_force_and_transaction_rollback(tmp_path, monkeypatch):
    import pipebridge.cli as cli
    monkeypatch.chdir(tmp_path)
    args = ['convert',str(EXAMPLE/'build-parallel-package.Jenkinsfile'),'--workspace-contract',str(EXAMPLE/'build-parallel-package.workspace-contract.json'),'--output','migration']
    assert main(args) == 0
    out = Path('migration')
    unrelated = out/'scripts/unrelated.txt'
    unrelated.write_text('keep')
    before = {p:p.read_bytes() for p in out.rglob('*') if p.is_file()}
    assert main(args) == 1
    assert all(p.read_bytes() == content for p,content in before.items())
    assert main(args + ['--force']) == 0
    assert unrelated.read_text() == 'keep'
    before = {p:p.read_bytes() for p in out.rglob('*') if p.is_file()}
    real_replace = cli.os.replace
    failed = False
    def fail_once(src, dest):
        nonlocal failed
        if Path(dest) == out/'scripts/pipebridge_unstash.py' and not failed:
            failed = True
            raise OSError('injected commit failure')
        return real_replace(src,dest)
    monkeypatch.setattr(cli.os,'replace',fail_once)
    assert main(args + ['--force']) == 1
    assert failed
    assert all(p.read_bytes() == content for p,content in before.items())
    assert set(p for p in out.rglob('*') if p.is_file()) == set(before)


def test_archive_creation_failure_removes_partial_archive(tmp_path, monkeypatch):
    h = helpers(tmp_path/'helpers')
    env = environment(tmp_path)
    for key in ['GITHUB_WORKSPACE','RUNNER_TEMP','PIPEBRIDGE_STASH_ROOT']:
        monkeypatch.setenv(key,env[key])
    ws = Path(env['GITHUB_WORKSPACE'])
    (ws/'file').write_text('payload')
    mod = runpy.run_path(str(h['stash']))
    def fail(*args):
        raise OSError('injected read failure')
    monkeypatch.setattr(tarfile.TarFile,'addfile',fail)
    assert mod['archive_main'](['--archive','bundle','*'],'stash') == 1
    assert not (Path(env['PIPEBRIDGE_STASH_ROOT'])/'stash-archive/bundle').exists()
