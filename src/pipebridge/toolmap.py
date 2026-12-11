"""Strict local tool-installation mappings, independent of translation.

Installation names are opaque, exact keys. Loading never resolves versions,
contacts Jenkins/vendors, executes commands, or installs anything. This module
does not perform CLI wiring, declaration resolution or runner eligibility.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from .errors import PipebridgeError

_MAX_BYTES = 64 * 1024
_MAX_DEPTH = 8
_VERSION_RE = re.compile(r"(?:17|21)\.0\.[0-9]{1,3}\+[0-9]{1,3}")
_RUNNER_VALUES = {
    "runs_on": "ubuntu-latest",
    "os": "linux",
    "architecture": "x64",
    "installation": "setup-action-download",
}
_TOOL_VALUES = {
    "type": "jdk",
    "adapter": "setup-java-temurin-jdk",
    "distribution": "temurin",
    "package": "jdk",
    "architecture": "x64",
    "maven_configuration": "accept-generated-toolchain-and-isolated-settings",
}

_MAVEN_VALUES = {
    "type": "maven",
    "adapter": "apache-maven-pinned-archive",
    "distribution": "apache",
    "package": "binary-tar-gz",
    "architecture": "x64",
    "integrity": "pinned-sha512",
}
MAVEN_VERSION = "3.9.11"
MAVEN_SHA512 = "bcfe4fe305c962ace56ac7b5fc7a08b87d5abd8b7e89027ab251069faebee516b0ded8961445d6d91ec1985dfe30f8153268843c89aa392733d1a3ec956c9978"

_GRADLE_VALUES = {
    "type": "gradle",
    "adapter": "gradle-pinned-archive",
    "distribution": "gradle",
    "package": "binary-zip",
    "architecture": "x64",
    "integrity": "pinned-sha256",
}
GRADLE_VERSION = "8.14.3"
GRADLE_SHA256 = "bd71102213493060956ec229d946beee57158dbd89d0e62b91bca0fa2c5f3531"


class ToolMapError(PipebridgeError):
    """A bounded, content-free error for an unreadable or invalid tool map."""


@dataclass(frozen=True)
class ToolRunnerContract:
    runs_on: Literal["ubuntu-latest"]
    os: Literal["linux"]
    architecture: Literal["x64"]
    installation: Literal["setup-action-download"]
    acknowledged: bool


@dataclass(frozen=True)
class ToolEntry:
    tool_type: Literal["jdk"]
    installation: str
    adapter: Literal["setup-java-temurin-jdk"]
    version: str
    distribution: Literal["temurin"]
    package: Literal["jdk"]
    architecture: Literal["x64"]
    maven_configuration: Literal["accept-generated-toolchain-and-isolated-settings"]


@dataclass(frozen=True)
class MavenToolEntry:
    tool_type: Literal["maven"]
    installation: str
    adapter: Literal["apache-maven-pinned-archive"]
    version: str
    distribution: Literal["apache"]
    package: Literal["binary-tar-gz"]
    architecture: Literal["x64"]
    integrity: Literal["pinned-sha512"]


def valid_maven_entry(entry: MavenToolEntry) -> bool:
    return (entry.tool_type == "maven" and entry.adapter == "apache-maven-pinned-archive"
            and entry.distribution == "apache" and entry.package == "binary-tar-gz"
            and entry.architecture == "x64" and entry.integrity == "pinned-sha512"
            and entry.version == MAVEN_VERSION and valid_tool_installation(entry.installation))


@dataclass(frozen=True)
class GradleToolEntry:
    tool_type: Literal["gradle"]
    installation: str
    adapter: Literal["gradle-pinned-archive"]
    version: str
    distribution: Literal["gradle"]
    package: Literal["binary-zip"]
    architecture: Literal["x64"]
    integrity: Literal["pinned-sha256"]


def valid_gradle_entry(entry: GradleToolEntry) -> bool:
    return (entry.tool_type == "gradle" and entry.adapter == "gradle-pinned-archive"
            and entry.distribution == "gradle" and entry.package == "binary-zip"
            and entry.architecture == "x64" and entry.integrity == "pinned-sha256"
            and entry.version == GRADLE_VERSION and valid_tool_installation(entry.installation))


MappedToolEntry = ToolEntry | MavenToolEntry | GradleToolEntry


@dataclass(frozen=True)
class ToolMap:
    schema_version: Literal[1]
    runner_contract: ToolRunnerContract
    entries: dict[tuple[str, str], MappedToolEntry]
    source_path: str | None = None
    source_sha256: str | None = None
    entry_pointers: dict[tuple[str, str], str] = field(default_factory=dict)


def _check_depth(text: str) -> None:
    """Count object/array containers (root = 1) before recursive JSON decoding.

    String delimiters and escapes are the only lexical state needed here;
    the standard decoder still owns all JSON syntax validation.
    """
    depth = 0
    in_string = False
    escaped = False
    for char in text:
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
        elif char == '"':
            in_string = True
        elif char in "[{":
            depth += 1
            if depth > _MAX_DEPTH:
                raise ToolMapError("tool map JSON nesting depth exceeds 8")
        elif char in "]}":
            depth -= 1


def _reject_duplicate_members(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ToolMapError("tool map contains a duplicate JSON member")
        result[key] = value
    return result


def _reject_nonfinite(_value):
    raise ToolMapError("tool map contains a nonfinite number")


def _finite_float(value: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        _reject_nonfinite(value)
    return number


def _object(value, fields: set[str], context: str) -> dict:
    if not isinstance(value, dict):
        raise ToolMapError(f"tool map {context} must be an object")
    if set(value) != fields:
        raise ToolMapError(f"tool map {context} has missing or unknown fields")
    return value


def _fixed_values(data: dict, expected: dict[str, str], context: str) -> None:
    for key, value in expected.items():
        if not isinstance(data[key], str) or data[key] != value:
            raise ToolMapError(f"tool map {context}.{key} has an unsupported value or type")


def valid_tool_installation(value: object) -> bool:
    """Exact decoded installation label, with no normalization or inference."""
    return (isinstance(value, str) and 1 <= len(value) <= 128
            and not any(unicodedata.category(char) == "Cc" for char in value)
            and "${{" not in value)


def valid_jdk_version(value: object) -> bool:
    """M1 exact patch/build syntax; not a runtime availability check."""
    return isinstance(value, str) and len(value) <= 32 and _VERSION_RE.fullmatch(value) is not None


def load_tool_map(path: Path) -> ToolMap:
    """Read at most 65537 bytes and validate the complete schema, including unused entries.

    False runner acknowledgement is structurally valid and retained. It does
    not grant eligibility, which is deliberately not implemented in this loader.
    Errors never include input values, member names or OS exception contents.
    """
    try:
        if not path.is_file():
            raise ToolMapError("tool map must be a local regular file")
        with path.open("rb") as stream:
            raw = stream.read(_MAX_BYTES + 1)
    except (OSError, ValueError):
        raise ToolMapError("cannot read tool map") from None
    if len(raw) > _MAX_BYTES:
        raise ToolMapError("tool map exceeds 65536 bytes")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise ToolMapError("tool map must be UTF-8") from None
    _check_depth(text)
    try:
        data = json.loads(
            text,
            object_pairs_hook=_reject_duplicate_members,
            parse_constant=_reject_nonfinite,
            parse_float=_finite_float,
        )
    except (ValueError, RecursionError):
        raise ToolMapError("tool map is not valid bounded JSON") from None

    data = _object(data, {"schema_version", "runner_contract", "tools"}, "root")
    if type(data["schema_version"]) is not int or data["schema_version"] != 1:
        raise ToolMapError("tool map schema_version must be the integer 1")
    runner = _object(data["runner_contract"], set(_RUNNER_VALUES) | {"acknowledged"}, "runner_contract")
    _fixed_values(runner, _RUNNER_VALUES, "runner_contract")
    if type(runner["acknowledged"]) is not bool:
        raise ToolMapError("tool map runner_contract.acknowledged must be a boolean")
    tools = data["tools"]
    if not isinstance(tools, list) or not 1 <= len(tools) <= 32:
        raise ToolMapError("tool map tools must be an array of 1..32 entries")
    entries: dict[tuple[str, str], MappedToolEntry] = {}
    pointers: dict[tuple[str, str], str] = {}
    for index, raw_entry in enumerate(tools):
        context = f"tools[{index}]"
        is_maven = isinstance(raw_entry, dict) and raw_entry.get("type") == "maven"
        is_gradle = isinstance(raw_entry, dict) and raw_entry.get("type") == "gradle"
        fixed = _GRADLE_VALUES if is_gradle else _MAVEN_VALUES if is_maven else _TOOL_VALUES
        entry = _object(raw_entry, set(fixed) | {"installation", "version"}, context)
        _fixed_values(entry, fixed, context)
        name = entry["installation"]
        if not valid_tool_installation(name):
            raise ToolMapError(f"tool map {context}.installation must be 1..128 characters without controls or expressions")
        version = entry["version"]
        if is_maven and version != MAVEN_VERSION:
            raise ToolMapError(f"tool map {context}.version must match a reviewed Maven release pin")
        if is_gradle and version != GRADLE_VERSION:
            raise ToolMapError(f"tool map {context}.version must match a reviewed Gradle release pin")
        if not (is_maven or is_gradle) and not valid_jdk_version(version):
            raise ToolMapError(f"tool map {context}.version must be an exact 17/21 patch+build version")
        identity = (entry["type"], name)
        if identity in entries:
            raise ToolMapError("tool map contains a duplicate tool identity")
        pointers[identity] = f"/tools/{index}"
        if is_maven or is_gradle:
            entry_type = GradleToolEntry if is_gradle else MavenToolEntry
            entries[identity] = entry_type(
                tool_type=entry["type"], installation=name, adapter=entry["adapter"],
                version=version, distribution=entry["distribution"], package=entry["package"],
                architecture=entry["architecture"], integrity=entry["integrity"],
            )
            continue
        entries[identity] = ToolEntry(
            tool_type=entry["type"], installation=name, adapter=entry["adapter"],
            version=version, distribution=entry["distribution"], package=entry["package"],
            architecture=entry["architecture"], maven_configuration=entry["maven_configuration"],
        )
    return ToolMap(
        1, ToolRunnerContract(**runner), dict(sorted(entries.items())),
        source_path=str(path), source_sha256=hashlib.sha256(raw).hexdigest(),
        entry_pointers=pointers,
    )
