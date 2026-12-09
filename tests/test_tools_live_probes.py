"""Static trust-boundary regression checks; hosted run evidence is separate."""
from pathlib import Path

import yaml


def test_library_credential_draft_remains_disabled_and_binding_scoped():
    root = Path('examples/tools-live/library-credentials/migration')
    job = yaml.safe_load((root / 'workflow.yml').read_text())['jobs']['migrated-pipeline']
    assert job['if'] is False
    assert 'PB-TOOLS' in (root / 'workflow.yml').read_text()
    bound = [s for s in job['steps'] if 'PB_SYNTHETIC_TOKEN' in s.get('env', {})]
    assert len(bound) == 1
    assert bound[0]['env']['PB_SYNTHETIC_TOKEN'] == '${{ secrets.PB_SYNTHETIC_TOKEN }}'
    assert any('tools-live-lib/checkJava/' in s.get('run', '') for s in job['steps'])


def test_disposable_fault_probes_preserve_signature_verification_and_consumers():
    wf = yaml.safe_load(Path('.github/workflows/tools-slice5-live.yml').read_text())
    assert wf['permissions'] == {'contents': 'read'}
    jobs = wf['jobs']
    assert set(jobs) >= {'postlude', 'jdk17', 'unavailable', 'library-credentials', 'invalid-signature', 'network-failure'}
    assert jobs['observe']['if'] == '${{ always() }}'
    for name, job in jobs.items():
        if name == 'observe':
            continue
        steps = job['steps']
        setup = next(s for s in steps if s.get('id') == 'pipebridge_setup_java')
        assert setup['with']['verify-signature'] == 'true'
        assert setup['with']['force-download'] == 'true'
        assert not setup.get('continue-on-error')
        assert all(not s.get('continue-on-error') for s in steps)
        assert [s['name'] for s in steps].index('Verify selected Temurin JDK') < [s['name'] for s in steps].index('Build')
    bound = [s for s in jobs['library-credentials']['steps'] if 'PB_SYNTHETIC_TOKEN' in s.get('env', {})]
    assert len(bound) == 1 and bound[0]['name'] == 'Build (step 2)'
    assert bound[0]['env']['PB_SYNTHETIC_TOKEN'] == 'pipebridge-synthetic-fixture-not-a-secret'
