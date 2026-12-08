"""Strict local tool maps: schema boundaries, exact identity, no execution."""

from __future__ import annotations

import copy
import importlib
import io
import json
import socket
import subprocess
import urllib.request
from pathlib import Path

import pytest

from pipebridge.errors import PipebridgeError

EXAMPLES = Path(__file__).resolve().parents[1] / "docs/tools-translation/maps"
VALID = json.loads((EXAMPLES / "jdk.json").read_text())


def write_map(tmp_path, data):
    path = tmp_path / "tools.json"
    path.write_text(json.dumps(data, ensure_ascii=True), encoding="utf-8")
    return path


def loader():
    return importlib.import_module("pipebridge.toolmap")


def test_valid_example(tmp_path):
    result = loader().load_tool_map(write_map(tmp_path, VALID))
    assert result.schema_version == 1
    assert result.runner_contract.runs_on == "ubuntu-latest"
    assert result.runner_contract.os == "linux"
    assert result.runner_contract.architecture == "x64"
    assert result.runner_contract.installation == "setup-action-download"
    assert result.runner_contract.acknowledged is True
    entry = result.entries[("jdk", "Corporate Java")]
    assert entry.tool_type == "jdk"
    assert entry.installation == "Corporate Java"
    assert entry.version == "21.0.5+11"
    assert entry.adapter == "setup-java-temurin-jdk"
    assert entry.distribution == "temurin"
    assert entry.package == "jdk"
    assert entry.architecture == "x64"
    assert entry.maven_configuration == "accept-generated-toolchain-and-isolated-settings"


@pytest.mark.parametrize("path", sorted(EXAMPLES.glob("*.json")), ids=lambda p: p.name)
def test_approved_examples(path):
    valid = path.name in {"jdk.json", "missing-installation.json", "unavailable-version.json",
                          "invalid-runner-ack.json"}
    if valid:
        result = loader().load_tool_map(path)
        if path.name == "invalid-runner-ack.json":
            assert result.runner_contract.acknowledged is False
    else:
        with pytest.raises(loader().ToolMapError):
            loader().load_tool_map(path)


REQUIRED = [("root", key) for key in VALID] + [
    ("runner_contract", key) for key in VALID["runner_contract"]
] + [("entry", key) for key in VALID["tools"][0]]


def section(data, where):
    return data if where == "root" else data["tools"][0] if where == "entry" else data[where]


@pytest.mark.parametrize("where,key", REQUIRED)
def test_every_field_is_required(tmp_path, where, key):
    data = copy.deepcopy(VALID)
    del section(data, where)[key]
    with pytest.raises(loader().ToolMapError, match="fields"):
        loader().load_tool_map(write_map(tmp_path, data))


@pytest.mark.parametrize("where", ["root", "runner_contract", "entry"])
@pytest.mark.parametrize("field", ["extra", "uses", "sha", "with", "env", "run", "url", "secrets"])
def test_no_unknown_or_executable_fields(tmp_path, where, field):
    data = copy.deepcopy(VALID)
    section(data, where)[field] = "PRIVATE_PAYLOAD"
    with pytest.raises(loader().ToolMapError, match="fields") as error:
        loader().load_tool_map(write_map(tmp_path, data))
    assert "PRIVATE_PAYLOAD" not in str(error.value)


@pytest.mark.parametrize("value", [True, False, 1.0, "1", None, 2, 0, [], {}])
def test_schema_version_is_integer_one_only(tmp_path, value):
    data = copy.deepcopy(VALID)
    data["schema_version"] = value
    with pytest.raises(loader().ToolMapError, match="schema_version"):
        loader().load_tool_map(write_map(tmp_path, data))


ENUMS = [("runner_contract", key) for key in VALID["runner_contract"] if key != "acknowledged"] + [
    ("entry", key) for key in VALID["tools"][0] if key not in {"installation", "version"}
]


@pytest.mark.parametrize("where,key", ENUMS)
@pytest.mark.parametrize("value", [None, True, 1, [], {}, "other", "${{ secrets.X }}"])
def test_fixed_enums_and_types(tmp_path, where, key, value):
    data = copy.deepcopy(VALID)
    section(data, where)[key] = value
    with pytest.raises(loader().ToolMapError):
        loader().load_tool_map(write_map(tmp_path, data))


@pytest.mark.parametrize("value", [None, 0, 1, "true", "false", [], {}])
def test_acknowledgement_requires_boolean(tmp_path, value):
    data = copy.deepcopy(VALID)
    data["runner_contract"]["acknowledged"] = value
    with pytest.raises(loader().ToolMapError, match="acknowledged"):
        loader().load_tool_map(write_map(tmp_path, data))


@pytest.mark.parametrize("value", [None, True, 1, [], "map"])
def test_root_requires_object(tmp_path, value):
    with pytest.raises(loader().ToolMapError, match="object"):
        loader().load_tool_map(write_map(tmp_path, value))


@pytest.mark.parametrize("key", ["runner_contract", "tools"])
@pytest.mark.parametrize("value", [None, True, "x", 1])
def test_container_types(tmp_path, key, value):
    data = copy.deepcopy(VALID)
    data[key] = value
    with pytest.raises(loader().ToolMapError):
        loader().load_tool_map(write_map(tmp_path, data))


@pytest.mark.parametrize("value", [None, True, "x", 1, []])
def test_entry_requires_object(tmp_path, value):
    data = copy.deepcopy(VALID)
    data["tools"] = [value]
    with pytest.raises(loader().ToolMapError, match="object"):
        loader().load_tool_map(write_map(tmp_path, data))


@pytest.mark.parametrize("count", [0, 1, 32, 33])
def test_entry_count_boundary(tmp_path, count):
    data = copy.deepcopy(VALID)
    data["tools"] = [dict(VALID["tools"][0], installation=f"JDK {i}") for i in range(count)]
    if count in {1, 32}:
        assert len(loader().load_tool_map(write_map(tmp_path, data)).entries) == count
    else:
        with pytest.raises(loader().ToolMapError, match="1.*32"):
            loader().load_tool_map(write_map(tmp_path, data))


@pytest.mark.parametrize("version", ["17.0.0+1", "21.0.5+11", "21.0.999+999", "17.0.001+000"])
def test_exact_version_grammar_accepts_without_probing(tmp_path, version):
    data = copy.deepcopy(VALID)
    data["tools"][0]["version"] = version
    result = loader().load_tool_map(write_map(tmp_path, data))
    assert result.entries[("jdk", "Corporate Java")].version == version


@pytest.mark.parametrize("version", [None, True, 21, [], {}, "21", "21.0.5", "21.0.5+",
    "21.0.5+11\n", " 21.0.5+11", "21.0.5+11 ", "21.0.5+11\n17.0.1+2", "latest", "[17,21]",
    ">=21.0.0", "21.*", "25.0.1+1", "21.1.5+11", "21.0.1000+1", "21.0.1+1000",
    "２１.0.5+11", "21.0.٥+11", "21.0.5+11-ea", "${{ secrets.VERSION }}", "x" * 33])
def test_invalid_version_grammar(tmp_path, version):
    data = copy.deepcopy(VALID)
    data["tools"][0]["version"] = version
    with pytest.raises(loader().ToolMapError, match="version"):
        loader().load_tool_map(write_map(tmp_path, data))


def test_aliases_preserve_exact_decoded_names_and_lookup(tmp_path):
    names = [" Java ", "Java", "java", "café", "cafe\u0301", "21.0.5+11", "JDK \\\"[]{}", "🦉" * 128]
    data = copy.deepcopy(VALID)
    data["tools"] = [dict(VALID["tools"][0], installation=n) for n in names]
    result = loader().load_tool_map(write_map(tmp_path, data))
    assert set(result.entries) == {("jdk", n) for n in names}
    for name in names:
        assert result.entries[("jdk", name)].installation == name
    assert ("JDK", "Java") not in result.entries
    assert ("jdk", "Corporate Java") not in result.entries
    # JSON escape spelling does not create a distinct decoded identity.
    raw = json.dumps(VALID).replace("Corporate Java", "Corporate \\u004aava")
    path = tmp_path / "escaped.json"
    path.write_text(raw)
    assert ("jdk", "Corporate Java") in loader().load_tool_map(path).entries


@pytest.mark.parametrize("name", [None, True, 1, [], {}, "", "x" * 129, "a\x00b", "a\nb", "a\x7fb", "a\x85b", "${{ env.JDK }}"])
def test_invalid_installation_name(tmp_path, name):
    data = copy.deepcopy(VALID)
    data["tools"][0]["installation"] = name
    with pytest.raises(loader().ToolMapError, match="installation"):
        loader().load_tool_map(write_map(tmp_path, data))


@pytest.mark.parametrize("changed_version", [False, True])
def test_duplicate_tool_identity_rejected(tmp_path, changed_version):
    data = copy.deepcopy(VALID)
    duplicate = dict(data["tools"][0])
    if changed_version:
        duplicate["version"] = "17.0.1+1"
    data["tools"].append(duplicate)
    with pytest.raises(loader().ToolMapError, match="duplicate.*identity"):
        loader().load_tool_map(write_map(tmp_path, data))


def test_unused_invalid_entry_is_not_ignored(tmp_path):
    data = copy.deepcopy(VALID)
    data["tools"].append(dict(data["tools"][0], installation="Unused", version="latest"))
    with pytest.raises(loader().ToolMapError, match="version"):
        loader().load_tool_map(write_map(tmp_path, data))


@pytest.mark.parametrize("raw", [
    '{"schema_version":1,"schema_version":1}',
    '{"runner_contract":{"os":"linux","os":"linux"}}',
    '{"tools":[{"version":"21.0.5+11","version":"17.0.1+1"}]}',
    '{"a":1,"\\u0061":2}',
])
def test_duplicate_json_members_at_every_scope(tmp_path, raw):
    path = tmp_path / "tools.json"
    path.write_text(raw)
    with pytest.raises(loader().ToolMapError, match="duplicate.*member"):
        loader().load_tool_map(path)


@pytest.mark.parametrize("raw", ["NaN", "Infinity", "-Infinity", "1e9999"])
def test_nonfinite_numbers_rejected(tmp_path, raw):
    path = tmp_path / "tools.json"
    path.write_text('{"extra":' + raw + '}')
    with pytest.raises(loader().ToolMapError, match="nonfinite"):
        loader().load_tool_map(path)


@pytest.mark.parametrize("raw", [b'\xff', b'{"schema_version":1,}', b'\xef\xbb\xbf{}', b'', b'{}{}', b'"PRIVATE_PAYLOAD'])
def test_malformed_content_has_safe_bounded_error(tmp_path, raw):
    path = tmp_path / "tools.json"
    path.write_bytes(raw)
    with pytest.raises(loader().ToolMapError) as error:
        loader().load_tool_map(path)
    assert isinstance(error.value, PipebridgeError)
    assert len(str(error.value)) < 200
    assert "PRIVATE_PAYLOAD" not in str(error.value)
    assert error.value.__suppress_context__


@pytest.mark.parametrize("size", [65535, 65536, 65537])
def test_byte_read_bound(tmp_path, size):
    raw = json.dumps(VALID).encode()
    path = tmp_path / "tools.json"
    path.write_bytes(raw + b' ' * (size - len(raw)))
    if size <= 65536:
        assert loader().load_tool_map(path).entries
    else:
        with pytest.raises(loader().ToolMapError, match="65536"):
            loader().load_tool_map(path)


def test_only_limit_plus_one_bytes_are_read(tmp_path, monkeypatch):
    path = write_map(tmp_path, VALID)
    original = Path.open
    reads = []

    class ReadSpy(io.BytesIO):
        def read(self, size=-1):
            reads.append(size)
            assert size == 65537
            return super().read(size)

    def open_spy(self, *args, **kwargs):
        if self == path:
            return ReadSpy(json.dumps(VALID).encode())
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", open_spy)
    assert loader().load_tool_map(path).entries
    assert reads == [65537]


@pytest.mark.parametrize("depth", [8, 9, 2000])
@pytest.mark.parametrize("container", ["array", "object"])
def test_depth_limit_before_schema_validation(tmp_path, depth, container):
    raw = '[' * depth + '0' + ']' * depth if container == 'array' else '{"a":' * depth + '0' + '}' * depth
    path = tmp_path / "tools.json"
    path.write_text(raw)
    with pytest.raises(loader().ToolMapError) as error:
        loader().load_tool_map(path)
    assert ("depth" in str(error.value)) is (depth > 8)


def test_brackets_and_escaped_quotes_in_strings_are_not_nesting(tmp_path):
    data = copy.deepcopy(VALID)
    data["tools"][0]["installation"] = '"\\' + ('[]{}' * 25)
    assert loader().load_tool_map(write_map(tmp_path, data)).entries


@pytest.mark.parametrize("kind", ["missing", "directory", "fifo"])
def test_only_local_regular_files(tmp_path, kind):
    path = tmp_path / "input"
    if kind == "directory":
        path.mkdir()
    elif kind == "fifo":
        import os
        os.mkfifo(path)
    with pytest.raises(loader().ToolMapError):
        loader().load_tool_map(path)


def test_read_errors_do_not_echo_os_payload(tmp_path, monkeypatch):
    path = write_map(tmp_path, VALID)

    def denied(*args, **kwargs):
        raise PermissionError("PRIVATE_PAYLOAD")

    monkeypatch.setattr(Path, "open", denied)
    with pytest.raises(loader().ToolMapError) as error:
        loader().load_tool_map(path)
    assert "PRIVATE_PAYLOAD" not in str(error.value)
    assert error.value.__suppress_context__


def test_loading_never_uses_network_processes_or_installs(tmp_path, monkeypatch):
    path = write_map(tmp_path, VALID)

    def forbidden(*args, **kwargs):
        pytest.fail("tool-map loading attempted network/process execution")

    monkeypatch.setattr(socket, "socket", forbidden)
    monkeypatch.setattr(socket, "getaddrinfo", forbidden)
    monkeypatch.setattr(urllib.request, "urlopen", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    import os
    monkeypatch.setattr(os, "system", forbidden)
    for example in EXAMPLES.glob("*.json"):
        try:
            loader().load_tool_map(example)
        except loader().ToolMapError:
            pass
    assert loader().load_tool_map(path).entries[("jdk", "Corporate Java")].version == "21.0.5+11"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["tools.json"]


def test_multibyte_input_limit_counts_bytes_not_characters(tmp_path):
    data = copy.deepcopy(VALID)
    data["tools"][0]["installation"] = "🦉" * 128
    raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
    path = tmp_path / "tools.json"
    path.write_bytes(raw + b" " * (65536 - len(raw)))
    assert len(loader().load_tool_map(path).entries) == 1
    with path.open("ab") as stream:
        stream.write(b" ")
    with pytest.raises(loader().ToolMapError, match="65536"):
        loader().load_tool_map(path)


@pytest.mark.parametrize("raw", [
    '{"PRIVATE_PAYLOAD": 1, "PRIVATE_PAYLOAD": 2}',
    '{"PRIVATE_PAYLOAD": "x"}',
    '{"PRIVATE_PAYLOAD": NaN}',
    '[' * 9 + '"PRIVATE_PAYLOAD"' + ']' * 9,
])
def test_diagnostics_never_echo_user_keys_or_values(tmp_path, raw, capsys):
    path = tmp_path / "tools.json"
    path.write_text(raw)
    with pytest.raises(loader().ToolMapError) as error:
        loader().load_tool_map(path)
    assert len(str(error.value)) < 200
    assert "PRIVATE_PAYLOAD" not in str(error.value)
    assert capsys.readouterr() == ("", "")


def test_tools_stays_blocked_with_static_cli_map_review(tmp_path, capsys):
    from pipebridge.analysis import analyze_source
    from pipebridge.cli import main

    source = Path(__file__).resolve().parents[1] / "docs/tools-translation/fixtures/positive/pipeline-jdk.Jenkinsfile"
    loader().load_tool_map(EXAMPLES / "jdk.json")
    analysis = analyze_source(source.read_text())
    assert analysis.conversion_blocked
    assert any(f.code == "PB-TOOLS" for f in analysis.findings)
    assert main(["analyze", str(source), "--tool-map", str(EXAMPLES / "jdk.json"), "--format", "json"]) == 2
    report = json.loads(capsys.readouterr().out)
    assert report["tools"]["static_eligible"]
    assert not any(issue["reason"] == "incomplete_analysis" for issue in report["tools"]["issues"])
    assert report["tools"]["runtime_verification"] == "not_performed"
    assert report["tools"]["conversion_enabled"] is False
