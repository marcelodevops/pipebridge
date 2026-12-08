"""Tools inventory is bounded source evidence, never translated behavior."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from pipebridge.analysis import analyze_source
from pipebridge.cli import main
from pipebridge.errors import LexError
from pipebridge.model import Span
from pipebridge.parser import parse
from pipebridge.reporting import build_report
from pipebridge.workflow import generate_workflow


def pipeline(tools, stages="stage('Build') { steps { echo 'body' } }"):
    return f"pipeline {{\n agent any\n {tools}\n stages {{ {stages} }}\n}}"


def inventory(source):
    result = analyze_source(source, source_path="source/Jenkinsfile")
    assert result.conversion_blocked
    assert any(f.code == 'PB-TOOLS' for f in result.findings)
    assert all(job.get('if') is False for job in yaml.safe_load(generate_workflow(result))['jobs'].values())
    return result.tool_inventory


@pytest.mark.parametrize("literal,alias", [
    ("' Corporate Java '", " Corporate Java "), ('"Corporate Java"', 'Corporate Java'),
    ("'café'", 'café'), ('"caf\\u00e9"', 'café'), ("'café'", 'café'),
    ("'JAVA'", 'JAVA'), ("'java'", 'java'), ("'21.0.5+11'", '21.0.5+11'),
    (r"'a\\b\'c'", "a\\b'c"), (r'"\$literal"', '$literal'),
])
def test_exact_literal_aliases(literal, alias):
    data = inventory(pipeline(f'tools {{ jdk {literal} }}'))
    entry, = data.entries
    assert (entry.tool_type, entry.installation, entry.syntax, entry.status) == ('jdk', alias, 'literal', 'blocked')
    assert entry.issues == ()
    assert entry.source_path == 'source/Jenkinsfile'


def test_source_positions_and_pipeline_scope():
    source = "pipeline {\n agent any\n tools {\n  jdk 'Alias'\n }\n stages { stage('B') { steps { echo 'b' } } }\n}"
    entry, = inventory(source).entries
    assert entry.span == Span(4, 3)
    assert entry.name_span == Span(4, 7)
    assert entry.section_span == Span(3, 2)
    assert entry.scope == 'pipeline'
    assert entry.owners == ()


def test_same_line_repeated_stage_names_have_distinct_owners():
    source = pipeline('', "stage('Same') { tools { jdk 'A' }; steps { echo 'a' } }; stage('Same') { tools { jdk 'B' }; steps { echo 'b' } }")
    data = inventory(source)
    assert [e.installation for e in data.entries] == ['A', 'B']
    a, b = data.entries
    assert a.scope == b.scope == 'stage'
    assert a.owners[0].name == b.owners[0].name == 'Same'
    assert a.owners[0].span.line == b.owners[0].span.line
    assert a.owners[0].span.col != b.owners[0].span.col
    assert not any('duplicate_section' in e.issues for e in data.entries)


@pytest.mark.parametrize('blocked_first', [False, True])
def test_parallel_matrix_and_diagnostic_ownership(blocked_first):
    prefix = "tools { jdk 'Root' }" if blocked_first else ''
    stages = """stage('Fan') {
 parallel {
  stage('Same') { tools { maven 'M' }; steps { echo 'm' } }
  stage('Same') { tools { gradle 'G' }; steps { echo 'g' } }
 }
}
stage('Cells') {
 matrix {
  axes { axis { name 'TARGET'; values 'a', 'b' } }
  tools { jdk 'Cell' }
  stages { stage('Same') { tools { custom 'C' }; steps { echo 'c' } } }
 }
}"""
    data = inventory(pipeline(prefix, stages))
    entries = {e.installation: e for e in data.entries}
    assert set(entries) == ({'Root', 'M', 'G', 'Cell', 'C'} if blocked_first else {'M', 'G', 'Cell', 'C'})
    for alias in ['M', 'G']:
        entry = entries[alias]
        assert entry.scope == 'parallel-branch'
        assert [o.name for o in entry.owners] == ['Fan', 'Same']
        assert entry.owners[0].span.line < entry.owners[1].span.line
        assert 'unsupported_scope' in entry.issues
        assert 'unsupported_type' in entry.issues
    assert entries['M'].owners != entries['G'].owners
    assert entries['Cell'].scope == 'matrix'
    assert [o.name for o in entries['Cell'].owners] == ['Cells']
    assert entries['C'].scope == 'matrix-inner'
    assert [o.name for o in entries['C'].owners] == ['Cells', 'Same']


def test_duplicates_and_overrides_are_preserved_without_winners():
    data = inventory(pipeline("tools { jdk 'A'; jdk 'B'; JDK 'Case' }; tools { jdk 'C' }",
        "stage('B') { tools { jdk 'D' }; tools { jdk 'E' }; steps { echo 'body' } }"))
    assert [e.installation for e in data.entries] == ['A', 'B', 'Case', 'C', 'D', 'E']
    assert 'duplicate_type' in data.entries[1].issues
    assert 'unsupported_type' in data.entries[2].issues
    assert 'duplicate_section' in data.entries[3].issues
    assert 'duplicate_section' in data.entries[5].issues
    assert len(data.sections) == 4


@pytest.mark.parametrize('body,alias,issue', [
    ("jdk ''", '', 'empty_name'), ('jdk', None, 'missing_name'),
    ('jdk env.TOOL', None, 'unsupported_argument'), ('jdk "${env.TOOL}"', None, 'interpolation'),
    ('jdk "$TOOL"', None, 'interpolation'), ("jdk 'A' + suffix", None, 'trailing_tokens'),
    ("jdk 'A' 'B'", None, 'trailing_tokens'), ("jdk('A')", None, 'unsupported_argument'),
    ("jdk '''A'''", None, 'unsupported_string'), ("jdk { tools { jdk 'HIDDEN' } }", None, 'unsupported_argument'),
    ("jdk name: 'A'", None, 'unsupported_argument'), ("jdk 'A'.trim()", None, 'trailing_tokens'),
])
def test_unsupported_argument_inventory(body, alias, issue):
    data = inventory(pipeline('tools { ' + body + ' }'))
    entry, = data.entries
    assert entry.tool_type == 'jdk'
    assert entry.installation == alias
    assert issue in entry.issues
    assert entry.status == 'blocked'


def test_empty_section_remains_visible():
    data = inventory(pipeline('tools {}'))
    assert data.entries == []
    section, = data.sections
    assert 'empty_section' in section.issues


@pytest.mark.parametrize('body', [
    "jdk\n maven 'Later'", "jdk variable\n maven 'Later'", "jdk 'A' + value\n maven 'Later'",
    "jdk('A'\n maven 'Later'", "jdk 'A' )\n maven 'Later'",
])
def test_recoverable_bad_statement_keeps_next_declaration_and_stage(body):
    source = pipeline('tools { ' + body + ' }', "stage('Later') { tools { jdk 'StageLater' }; steps { echo 'b' } }")
    entries = inventory(source).entries
    assert [e.installation for e in entries][-2:] == ['Later', 'StageLater']


def test_statement_comments_and_delimiters():
    data = inventory(pipeline("""tools /* header */ {
 // fake tools { jdk 'not-a-declaration' }
 jdk /* alias */ 'A'; maven 'M' // tail
 gradle "G"
}"""))
    assert [(e.tool_type, e.installation) for e in data.entries] == [('jdk', 'A'), ('maven', 'M'), ('gradle', 'G')]


def test_missing_tools_brace_does_not_consume_stage_siblings():
    source = pipeline('', "stage('A') { tools { jdk 'A'\n steps { echo 'a' } }; stage('B') { tools { jdk 'B' }; steps { echo 'b' } }")
    data = inventory(source)
    assert [e.installation for e in data.entries] == ['A', 'B']
    assert 'unterminated_section' in data.sections[0].issues


@pytest.mark.parametrize('opaque', [
    "steps { script { tools { jdk 'HIDDEN' } } }",
    "steps { arbitrary { tools { jdk 'HIDDEN' } } }",
    "unknown { tools { jdk 'HIDDEN' } }",
    "post { always { tools { jdk 'HIDDEN' } } }",
    "when { expression { tools { jdk 'HIDDEN' } } }; steps { echo 'b' }",
])
def test_opaque_stage_regions_are_not_mined(opaque):
    source = pipeline("tools { jdk 'Visible' }", f"stage('A') {{ {opaque} }}")
    assert [e.installation for e in inventory(source).entries] == ['Visible']


def test_shared_library_and_postlude_bodies_not_mined(tmp_path):
    from pipebridge.librarymap import load_library_map
    (tmp_path / 'vars').mkdir()
    (tmp_path / 'vars/buildIt.groovy').write_text("def call() { tools { jdk 'HIDDEN_LIB' } }")
    mapping = tmp_path / 'map.json'
    mapping.write_text(json.dumps({'schema_version': 1, 'libraries': {'demo': {'path': 'lib'}}}))
    # Conventional map root layout.
    (tmp_path / 'lib').mkdir()
    (tmp_path / 'vars').rename(tmp_path / 'lib/vars')
    source = "@Library('demo') _\n" + pipeline('', "stage('A') { steps { buildIt() } }") + "\ndef helper() { tools { jdk 'HIDDEN_HELPER' } }"
    result = analyze_source(source, library_map=load_library_map(mapping))
    assert result.tool_inventory.entries == []


def test_survives_step_clearing_and_analysis_late_blockers():
    source = pipeline('', "stage('A') { steps { echo 'before' }; tools { jdk 'A' } }; stage('B') { tools { jdk 'B' }; steps { echo 'after' } }")
    parsed = parse(source)
    assert [e.installation for e in parsed.tool_inventory.entries] == ['A', 'B']
    assert all(not s.blocked and s.end_line is not None and s.steps for s in parsed.pipeline.stages)
    assert parsed.pipeline.blocked is False
    analyzed = analyze_source(source + "\ndef unused() { echo 'unused' }")
    # The unrelated unsupported postlude still blocks the pipeline.
    assert analyzed.pipeline.blocked
    assert all(not s.steps for s in analyzed.pipeline.stages)
    assert [e.installation for e in analyzed.tool_inventory.entries] == ['A', 'B']


@pytest.mark.parametrize('fragment', ["jdk 'unterminated", 'jdk "unterminated', 'jdk /* unterminated'])
def test_lexer_errors_are_preserved(fragment):
    with pytest.raises(LexError):
        parse(pipeline('tools { ' + fragment + ' }'))


def test_interpolation_diagnostic_uses_source_position():
    result = analyze_source(pipeline('tools { jdk "$JAVA" }'))
    finding, = [f for f in result.findings if f.code == 'PB-INTERP']
    assert (finding.line, finding.col) == (3, 15)
    assert result.tool_inventory.entries[0].name_span == Span(3, 14)


def test_no_report_fields_or_cli_resolution(tmp_path, capsys):
    source = pipeline("tools { jdk 'A' }")
    report = build_report(analyze_source(source), 'Jenkinsfile', None)
    assert report['tools']['entries'][0]['status'] == 'missing_mapping'
    assert 'tool_inventory' not in report
    path = tmp_path / 'Jenkinsfile'
    path.write_text(source)
    assert main(['analyze', str(path), '--format', 'json']) == 2
    assert 'PB-TOOLS' in capsys.readouterr().out
    assert main(['convert', str(path), '--output', str(tmp_path / 'out')]) == 2
    capsys.readouterr()
    workflow = yaml.safe_load((tmp_path / 'out/workflow.yml').read_text())
    assert all(j['if'] is False for j in workflow['jobs'].values())
    assert not any('setup-java' in s.get('uses', '') for j in workflow['jobs'].values() for s in j['steps'])
    assert main(['analyze', str(path), '--tool-map', str(Path(__file__).resolve().parents[1] / 'docs/tools-translation/maps/jdk.json'), '--format', 'json']) == 2
    result = json.loads(capsys.readouterr().out)
    assert result['tools']['runtime_verification'] == 'not_performed'
    assert result['tools']['conversion_enabled'] is False


def test_unrelated_tools_closures_stay_opaque_and_keep_siblings():
    data = inventory(pipeline("tools { { jdk 'HIDDEN' }; jdk 'Visible' }"))
    assert [e.installation for e in data.entries] == [None, 'Visible']


@pytest.mark.parametrize('blocked_first', [False, True])
def test_direct_parallel_tools_are_blocked_inventory(blocked_first):
    prefix = "tools { jdk 'Root' }" if blocked_first else ''
    data = inventory(pipeline(prefix, "stage('Fan') { parallel { tools { jdk 'Parallel' }; stage('A') { tools { jdk 'Branch' }; steps { echo 'b' } } } }"))
    entries = {e.installation: e for e in data.entries}
    assert entries['Parallel'].scope == 'parallel'
    assert [o.name for o in entries['Parallel'].owners] == ['Fan']
    assert entries['Branch'].scope == 'parallel-branch'


def test_nested_stages_have_position_qualified_owner_paths():
    data = inventory(pipeline("tools { jdk 'Root' }", "stage('Outer') { stages { stage('Same') { tools { jdk 'A' }; steps { echo 'a' } }; stage('Same') { tools { jdk 'B' }; steps { echo 'b' } } } }"))
    a, b = data.entries[1:]
    assert [o.name for o in a.owners] == ['Outer', 'Same']
    assert a.owners != b.owners
    assert a.scope == b.scope == 'nested-stage'


def test_multiline_rejected_calls_are_not_mined_for_declarations():
    data = inventory(pipeline("""tools {
 jdk factory(
    maven 'NOT_A_DECLARATION'
 )
 gradle 'Visible'
}"""))
    assert [(e.tool_type, e.installation) for e in data.entries] == [('jdk', None), ('gradle', 'Visible')]


@pytest.mark.parametrize('tools', ["tools", "tools 'not-a-block'", "tools(); { jdk 'HIDDEN' }", "tools; { jdk 'HIDDEN' }"])
def test_malformed_headers_are_sections_without_mining_detached_closures(tools):
    data = inventory(pipeline(tools, "stage('B') { tools { jdk 'Visible' }; steps { echo 'b' } }"))
    assert [e.installation for e in data.entries] == ['Visible']
    assert 'missing_block' in data.sections[0].issues


def test_syntax_error_before_tools_uses_diagnostic_inventory():
    data = inventory(pipeline('', "stage('B') { input 'approval'; tools { jdk 'Visible' }; steps { echo 'b' } }"))
    entry, = data.entries
    assert entry.scope == 'stage'
    assert entry.owners[0].name == 'B'
    assert entry.owners[0].span.col > 1


def test_opaque_scripted_pipeline_produces_no_inventory():
    result = parse("node { tools { jdk 'HIDDEN' } }")
    assert result.tool_inventory.entries == []
    assert result.tool_inventory.sections == []
    assert result.has_blockers


def test_no_tools_inventory_is_empty_and_source_path_is_optional():
    result = analyze_source(pipeline(''))
    assert result.tool_inventory.sections == []
    assert result.tool_inventory.entries == []
    entry, = parse(pipeline("tools { jdk 'A' }")).tool_inventory.entries
    assert entry.source_path is None


def test_parsing_and_analysis_cannot_resolve_maps_or_execute(monkeypatch):
    import socket
    import subprocess
    from pipebridge import toolmap

    def forbidden(*args, **kwargs):
        pytest.fail('tools parsing attempted map resolution, network, or process execution')

    monkeypatch.setattr(toolmap, 'load_tool_map', forbidden)
    monkeypatch.setattr(socket, 'socket', forbidden)
    monkeypatch.setattr(socket, 'getaddrinfo', forbidden)
    monkeypatch.setattr(subprocess, 'Popen', forbidden)
    entries = inventory(pipeline("tools { jdk '21.0.5+11'; maven 'M' }")).entries
    assert [e.installation for e in entries] == ['21.0.5+11', 'M']
    assert all(e.status == 'blocked' for e in entries)


def test_nested_tools_body_is_not_a_second_section():
    data = inventory(pipeline("tools { tools { jdk 'HIDDEN' }; jdk 'Visible' }"))
    assert len(data.sections) == 1
    assert [e.installation for e in data.entries] == [None, 'Visible']


@pytest.mark.parametrize('tool_type', ['jdk', 'maven', 'gradle', 'JDK', 'customTool', '工具'])
def test_tool_type_spelling_is_exact_and_unknown_types_stay_blocked(tool_type):
    entry, = inventory(pipeline(f"tools {{ {tool_type} 'Alias' }}")).entries
    assert entry.tool_type == tool_type
    assert entry.installation == 'Alias'
    assert ('unsupported_type' in entry.issues) is (tool_type != 'jdk')


def test_parenthesized_and_list_arguments_keep_braced_bodies_opaque():
    data = inventory(pipeline("""tools {
 jdk factory({ tools { jdk 'HIDDEN_ONE' } })
 maven [tools: { gradle 'HIDDEN_TWO' }]
 gradle 'Visible'
}"""))
    assert [(e.tool_type, e.installation) for e in data.entries] == [('jdk', None), ('maven', None), ('gradle', 'Visible')]


def test_empty_block_and_repeated_sections_preserve_section_spans():
    source = pipeline("tools {}; tools {}; tools { jdk 'Last' }")
    data = inventory(source)
    assert len(data.sections) == 3
    assert [s.span.col for s in data.sections] == [2, 12, 22]
    assert 'empty_section' in data.sections[0].issues
    assert data.sections[1].issues == ('duplicate_section', 'empty_section')
    assert 'duplicate_section' in data.entries[0].issues
    assert data.entries[0].section_span == data.sections[2].span
