"""Stage scope research never changes production enablement."""
from pathlib import Path

import yaml

from pipebridge.analysis import analyze_source
from pipebridge.toolmap import load_tool_map


def test_stage_scope_probes_keep_strict_action_and_failure_order():
    wf = yaml.safe_load(Path('.github/workflows/tools-stage-scope-live.yml').read_text())
    jobs = wf['jobs']
    assert set(jobs) == {'stage-only', 'pipeline-override', 'unavailable-override'}
    for job in jobs.values():
        steps = job['steps']
        scope = next(i for i, s in enumerate(steps) if s.get('id') == 'scoped_jdk')
        setup = steps[scope]
        assert setup['with']['set-default'] == 'false'
        assert setup['with']['verify-signature'] == 'true'
        assert setup['with']['force-download'] == 'true'
        assert not any(s.get('continue-on-error') for s in steps)
        verify = next(i for i, s in enumerate(steps) if s['name'] == 'Verify stage JDK with step-local activation')
        consumer = next(i for i, s in enumerate(steps) if s['name'] == 'Scoped consumer')
        assert scope < verify < consumer
        assert steps[verify]['env']['JAVA_HOME'] == '${{ steps.scoped_jdk.outputs.path }}'


def test_stage_only_and_override_stay_blocked_with_explicit_opt_in():
    base = Path('docs/tools-translation')
    mapping = load_tool_map(base/'maps/jdk.json')
    for filename in ('stage-override.Jenkinsfile', 'stage-leak.Jenkinsfile'):
        source = base/'fixtures/negative'/filename
        a = analyze_source(source.read_text(), tool_map=mapping, enable_tools=True)
        assert a.conversion_blocked and not a.tools_enabled
        assert any(f.code == 'PB-TOOLS' and f.is_blocker for f in a.findings)
